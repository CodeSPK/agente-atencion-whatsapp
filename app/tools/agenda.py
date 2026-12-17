"""Herramientas de agenda que el agente puede usar (tool calling de Claude).

Reglas de diseño:
- Claude decide CUÁNDO usar una herramienta; este código decide QUÉ pasa. Toda
  regla de negocio (horarios, 24 h, duplicados, permisos) vive en app.agenda.
- El teléfono del paciente NUNCA lo envía el modelo: lo pone el código a partir del
  número de WhatsApp. Así un paciente no puede consultar ni cancelar citas ajenas,
  aunque intente engañar al modelo ("cancela la cita del 0991111111").
- Las respuestas incluyen solo los datos necesarios (minimización de datos).
"""
from datetime import date, datetime, timedelta

from app.agenda import Agenda
from app.agenda.servicio import MODALIDADES
from app.fechas import fecha_larga

MAX_DIAS_CONSULTA = 7

# Explicación de cada motivo de rechazo, para que el agente se lo cuente al paciente.
EXPLICACIONES = {
    "fuera_de_horario": "Ese horario no está dentro del horario de atención.",
    "anticipacion_insuficiente": "Las citas se reservan con al menos 24 horas de anticipación.",
    "bloqueado": "La psicóloga no atiende en ese horario.",
    "ocupado": "Ese horario acaba de ser ocupado por otra persona. Consulta de nuevo la disponibilidad.",
    "servicio_no_disponible": "Ese servicio no existe o no está disponible.",
    "no_encontrada": "No hay una cita con ese código registrada con este número de WhatsApp.",
    "cita_cancelada": "Esa cita ya estaba cancelada.",
    "fuera_de_plazo": ("Faltan menos de 24 horas para la cita: ya no se puede modificar por "
                       "este medio. El paciente debe comunicarse directamente con el consultorio."),
    "mismo_horario": "La cita ya está en ese horario.",
}

DEFINICIONES = [
    {
        "name": "consultar_disponibilidad",
        "description": ("Devuelve los horarios libres para un servicio desde una fecha, durante "
                        "1 a 7 días. Úsala SIEMPRE antes de ofrecer horarios; nunca los inventes."),
        "input_schema": {
            "type": "object",
            "properties": {
                "servicio_id": {"type": "integer", "description": "id del servicio (ver SERVICIOS)"},
                "fecha": {"type": "string", "description": "Fecha inicial, formato YYYY-MM-DD"},
                "dias": {"type": "integer", "minimum": 1, "maximum": MAX_DIAS_CONSULTA,
                         "description": "Cuántos días consultar desde la fecha (por defecto 1)"},
            },
            "required": ["servicio_id", "fecha"],
        },
    },
    {
        "name": "verificar_horario",
        "description": ("Úsala cuando el paciente pide un día Y una hora concretos. Dice si ese "
                        "horario está libre; si no lo está, devuelve hasta 3 alternativas cercanas."),
        "input_schema": {
            "type": "object",
            "properties": {
                "servicio_id": {"type": "integer"},
                "fecha": {"type": "string", "description": "YYYY-MM-DD"},
                "hora": {"type": "string", "description": "HH:MM en formato 24 h (3 pm = 15:00)"},
            },
            "required": ["servicio_id", "fecha", "hora"],
        },
    },
    {
        "name": "reservar_cita",
        "description": ("Registra una cita. Úsala solo cuando el paciente ya CONFIRMÓ servicio, "
                        "modalidad, fecha, hora y nombre. La cita existe únicamente si la "
                        "respuesta trae ok=true."),
        "input_schema": {
            "type": "object",
            "properties": {
                "servicio_id": {"type": "integer"},
                "fecha": {"type": "string", "description": "YYYY-MM-DD"},
                "hora": {"type": "string", "description": "HH:MM, uno de los horarios libres"},
                "nombre": {"type": "string", "description": "Nombre completo de quien asistirá"},
                "modalidad": {"type": "string", "enum": list(MODALIDADES)},
                "es_menor": {"type": "boolean", "description": "true si quien asistirá es menor de 18"},
                "representante": {"type": "string",
                                  "description": ("Nombre y apellido del representante legal, "
                                                  "EXACTAMENTE como lo escribió el usuario "
                                                  "(obligatorio si es_menor). Nunca lo deduzcas.")},
                "acepta_recordatorios": {"type": "boolean",
                                         "description": "true solo si el paciente aceptó explícitamente recibir recordatorios por WhatsApp"},
            },
            "required": ["servicio_id", "fecha", "hora", "nombre", "modalidad", "es_menor",
                         "acepta_recordatorios"],
        },
    },
    {
        "name": "mis_citas",
        "description": "Lista las citas activas y futuras registradas con el número de WhatsApp de este chat.",
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "reprogramar_cita",
        "description": ("Mueve una cita del paciente a otro horario libre. Antes consulta la "
                        "disponibilidad y confirma el nuevo horario con el paciente."),
        "input_schema": {
            "type": "object",
            "properties": {
                "codigo": {"type": "string", "description": "Código de la cita, ej. CITA-0007"},
                "fecha": {"type": "string", "description": "Nueva fecha YYYY-MM-DD"},
                "hora": {"type": "string", "description": "Nueva hora HH:MM"},
            },
            "required": ["codigo", "fecha", "hora"],
        },
    },
    {
        "name": "cancelar_cita",
        "description": "Cancela una cita del paciente. Antes confirma con el paciente qué cita cancelar.",
        "input_schema": {
            "type": "object",
            "properties": {
                "codigo": {"type": "string"},
                "motivo": {"type": "string",
                           "description": ("Solo si el paciente dijo el motivo; si no lo dijo, "
                                           "omite este campo. Nunca lo inventes ni incluyas "
                                           "detalles clínicos.")},
            },
            "required": ["codigo"],
        },
    },
    {
        "name": "confirmar_asistencia",
        "description": "Registra que el paciente confirmó que asistirá a su cita.",
        "input_schema": {
            "type": "object",
            "properties": {"codigo": {"type": "string"}},
            "required": ["codigo"],
        },
    },
]


def _resumen(cita: dict) -> dict:
    inicio = datetime.strptime(cita["inicio"], "%Y-%m-%d %H:%M")
    return {"codigo": cita["codigo"], "paciente": cita["paciente"], "servicio": cita["servicio"],
            "modalidad": cita["modalidad"], "fecha": fecha_larga(inicio),
            "hora": f"{inicio:%H:%M}", "estado": cita["estado"]}


def _alternativas(agenda: Agenda, servicio_id: int, pedido: datetime, cantidad: int = 3) -> list[dict]:
    """Los horarios libres más cercanos al pedido: primero el mismo día, luego los siguientes."""
    candidatos = sorted(agenda.turnos_disponibles(pedido.date(), servicio_id),
                        key=lambda t: abs(t - pedido))[:cantidad]
    dia = pedido.date()
    for _ in range(MAX_DIAS_CONSULTA):
        if len(candidatos) >= cantidad:
            break
        dia += timedelta(days=1)
        candidatos += agenda.turnos_disponibles(dia, servicio_id)[:cantidad - len(candidatos)]
    return [{"fecha": t.date().isoformat(), "dia": fecha_larga(t), "hora": f"{t:%H:%M}"}
            for t in sorted(candidatos)]


def _fallo(motivo: str) -> dict:
    return {"ok": False, "motivo": motivo, "explicacion": EXPLICACIONES.get(motivo, motivo)}


def _fecha_hora(fecha: str, hora: str) -> datetime:
    return datetime.strptime(f"{fecha} {hora}", "%Y-%m-%d %H:%M")


GENERICOS_REPRESENTANTE = {"mama", "mamá", "papa", "papá", "madre", "padre", "representante",
                           "yo", "la mama", "la mamá", "el papa", "el papá", "tutor", "tutora"}


def _problema_representante(nombre: str, representante: str) -> str | None:
    """Devuelve el motivo si el representante no es un nombre válido para registrar."""
    rep = " ".join(representante.split()).lower()
    if not rep:
        return "Falta el nombre del representante legal del menor. Pídeselo al usuario."
    if rep in GENERICOS_REPRESENTANTE or len(rep.split()) < 2:
        return ("El representante debe registrarse con nombre y apellido. "
                "Pídeselo al usuario; no lo deduzcas.")
    if rep == " ".join(nombre.split()).lower():
        return ("El representante no puede ser el mismo menor. Pide el nombre y apellido "
                "del adulto responsable.")
    return None


def ejecutar(agenda: Agenda, telefono: str, nombre: str, datos: dict) -> dict:
    """Ejecuta una herramienta y devuelve un resultado serializable a JSON.

    Nunca lanza excepciones: cualquier error se devuelve como {"ok": false, ...}
    para que el agente pueda explicarlo en vez de que la conversación se rompa.
    """
    try:
        if nombre == "consultar_disponibilidad":
            desde = date.fromisoformat(datos["fecha"])
            dias = max(1, min(int(datos.get("dias", 1)), MAX_DIAS_CONSULTA))
            if desde < agenda.reloj().date():
                return {"ok": False, "explicacion": "Esa fecha ya pasó."}
            libres = {}
            for i in range(dias):
                dia = desde + timedelta(days=i)
                horas = [f"{t:%H:%M}" for t in agenda.turnos_disponibles(dia, int(datos["servicio_id"]))]
                libres[f"{dia.isoformat()} ({fecha_larga(dia)})"] = horas
            return {"ok": True, "horarios_libres": libres}

        if nombre == "verificar_horario":
            servicio_id = int(datos["servicio_id"])
            pedido = _fecha_hora(datos["fecha"], datos["hora"])
            motivo = agenda.motivo_no_disponible(pedido, servicio_id)
            if motivo is None:
                return {"ok": True, "disponible": True, "fecha": fecha_larga(pedido),
                        "hora": f"{pedido:%H:%M}"}
            if motivo == "servicio_no_disponible":
                return _fallo(motivo)
            return {"ok": True, "disponible": False, "motivo": motivo,
                    "explicacion": EXPLICACIONES.get(motivo, motivo),
                    "alternativas": _alternativas(agenda, servicio_id, pedido)}

        if nombre == "reservar_cita":
            if datos.get("es_menor"):
                problema = _problema_representante(datos.get("nombre", ""),
                                                   datos.get("representante") or "")
                if problema:
                    return {"ok": False, "explicacion": problema}
            r = agenda.reservar(
                nombre=datos["nombre"], telefono=telefono, servicio_id=int(datos["servicio_id"]),
                modalidad=datos["modalidad"], inicio=_fecha_hora(datos["fecha"], datos["hora"]),
                es_menor=bool(datos.get("es_menor")), representante=datos.get("representante"),
                acepta_recordatorios=bool(datos.get("acepta_recordatorios")), actor="paciente")
            if not r.ok:
                return _fallo(r.motivo)
            resultado = {"ok": True, "cita": _resumen(agenda.obtener_cita(r.codigo))}
            if r.estado == "Pendiente":
                resultado["nota"] = ("Cita de menor de edad: queda Pendiente hasta que el negocio "
                                     "la revise. Explica cómo se confirma SOLO con lo que dicen "
                                     "las reglas de Citas; no prometas llamadas ni mensajes.")
            return resultado

        if nombre == "mis_citas":
            return {"ok": True, "citas": [_resumen(c) for c in agenda.buscar_citas(telefono)]}

        if nombre == "reprogramar_cita":
            r = agenda.reprogramar(datos["codigo"].strip().upper(),
                                   _fecha_hora(datos["fecha"], datos["hora"]),
                                   telefono=telefono, actor="paciente")
            if not r.ok:
                return _fallo(r.motivo)
            return {"ok": True, "cita": _resumen(agenda.obtener_cita(r.codigo))}

        if nombre == "cancelar_cita":
            r = agenda.cancelar(datos["codigo"].strip().upper(), telefono=telefono,
                                actor="paciente", motivo_cancelacion=datos.get("motivo"))
            return {"ok": True, "codigo": r.codigo, "estado": "Cancelada"} if r.ok else _fallo(r.motivo)

        if nombre == "confirmar_asistencia":
            r = agenda.confirmar_asistencia(datos["codigo"].strip().upper(), telefono=telefono)
            return {"ok": True, "codigo": r.codigo} if r.ok else _fallo(r.motivo)

        return {"ok": False, "explicacion": f"Herramienta desconocida: {nombre}"}
    except (KeyError, ValueError, TypeError) as e:
        return {"ok": False, "explicacion": f"Datos inválidos para {nombre}: {e}"}
