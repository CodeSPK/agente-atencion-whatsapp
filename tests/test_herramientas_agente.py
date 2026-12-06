"""Tests de la Fase 3a: herramientas de agenda y ciclo de tool calling del agente.

No llaman a la API de Anthropic: un 'cliente falso' devuelve respuestas guionadas,
así se prueba el ciclo completo sin gastar saldo y con resultados repetibles.
"""
from types import SimpleNamespace

import pytest

from app.agent import RESPUESTA_DE_RESPALDO, Agente
from app.prompts import construir_system_prompt
from app.tools.agenda import DEFINICIONES, ejecutar
from tests.utilidades import INDIVIDUAL, MIERCOLES, PAREJA, TEL_ANA, TEL_LUIS, en, reservar

CONFIG = {
    "negocio": {"nombre": "Consulta Psicológica Equilibrio", "tipo": "consulta psicológica",
                "ciudad": "Cuenca, Ecuador", "moneda": "USD"},
    "agente": {"nombre": "Sofía", "rol": "asistente", "tono": "amable", "idioma": "español",
               "mensaje_fuera_de_alcance": "Comunícate con el consultorio."},
    "catalogo": [{"nombre": "Terapia de pareja", "duracion_min": 60, "precio": 40.0,
                  "modalidad": ["Presencial"]}],
    "preguntas_frecuentes": [],
    "agendamiento": {"habilitado": False, "menores_de_edad": "La solicita el representante."},
}


def usar(agenda, herramienta, telefono=TEL_ANA, **datos):
    return ejecutar(agenda, telefono, herramienta, datos)


# ---------------------------------------------------------------- herramientas
def test_definiciones_validas():
    nombres = {d["name"] for d in DEFINICIONES}
    assert nombres == {"consultar_disponibilidad", "reservar_cita", "mis_citas",
                       "reprogramar_cita", "cancelar_cita", "confirmar_asistencia"}
    for d in DEFINICIONES:      # el teléfono nunca es un parámetro que el modelo pueda enviar
        assert "telefono" not in d["input_schema"]["properties"]


def test_consultar_disponibilidad_varios_dias(agenda):
    r = usar(agenda, "consultar_disponibilidad", servicio_id=INDIVIDUAL, fecha="2026-12-09", dias=2)
    assert r["ok"]
    claves = list(r["horarios_libres"])
    assert claves[0].startswith("2026-12-09 (miércoles 9 de diciembre")
    assert r["horarios_libres"][claves[0]][0] == "09:00" and len(claves) == 2


def test_consultar_fecha_pasada(agenda):
    r = usar(agenda, "consultar_disponibilidad", servicio_id=INDIVIDUAL, fecha="2026-12-01")
    assert not r["ok"] and "pasó" in r["explicacion"]


def test_reservar_usa_el_telefono_del_chat_no_del_modelo(agenda):
    r = usar(agenda, "reservar_cita", servicio_id=INDIVIDUAL, fecha="2026-12-09", hora="10:00",
             nombre="Ana Pérez", modalidad="Presencial", es_menor=False,
             acepta_recordatorios=True, telefono_falso="+593999999999")
    assert r["ok"] and r["cita"]["codigo"] == "EQ-0001"
    assert r["cita"]["fecha"] == "miércoles 9 de diciembre de 2026" and r["cita"]["hora"] == "10:00"
    assert agenda.obtener_cita("EQ-0001")["telefono"] == TEL_ANA


def test_reservar_horario_ocupado_explica_el_motivo(agenda):
    reservar(agenda, en(MIERCOLES, "10:00"), nombre="Luis", telefono=TEL_LUIS)
    r = usar(agenda, "reservar_cita", servicio_id=INDIVIDUAL, fecha="2026-12-09", hora="10:00",
             nombre="Ana", modalidad="Presencial", es_menor=False, acepta_recordatorios=False)
    assert not r["ok"] and r["motivo"] == "ocupado" and "disponibilidad" in r["explicacion"]


def test_reservar_menor_sin_representante(agenda):
    r = usar(agenda, "reservar_cita", servicio_id=INDIVIDUAL, fecha="2026-12-09", hora="10:00",
             nombre="Mateo", modalidad="Virtual", es_menor=True, acepta_recordatorios=False)
    assert not r["ok"] and "representante" in r["explicacion"]


def test_reservar_menor_queda_pendiente_con_nota(agenda):
    r = usar(agenda, "reservar_cita", servicio_id=INDIVIDUAL, fecha="2026-12-09", hora="10:00",
             nombre="Mateo", modalidad="Virtual", es_menor=True, representante="Rosa",
             acepta_recordatorios=False)
    assert r["ok"] and r["cita"]["estado"] == "Pendiente" and "Pendiente" in r["nota"]


def test_datos_invalidos_no_rompen_la_conversacion(agenda):
    r = usar(agenda, "reservar_cita", servicio_id=INDIVIDUAL, fecha="9 de diciembre", hora="diez",
             nombre="Ana", modalidad="Presencial", es_menor=False, acepta_recordatorios=False)
    assert not r["ok"] and "Datos inválidos" in r["explicacion"]
    assert not usar(agenda, "reservar_cita", servicio_id=INDIVIDUAL)["ok"]   # faltan campos
    assert not usar(agenda, "herramienta_inventada")["ok"]


def test_mis_citas_solo_muestra_las_propias(agenda):
    reservar(agenda, en(MIERCOLES, "10:00"))
    reservar(agenda, en(MIERCOLES, "11:00"), nombre="Luis", telefono=TEL_LUIS)
    citas = usar(agenda, "mis_citas")["citas"]
    assert [c["codigo"] for c in citas] == ["EQ-0001"] and "telefono" not in citas[0]


def test_no_puede_cancelar_cita_ajena(agenda):
    reservar(agenda, en(MIERCOLES, "10:00"), nombre="Luis", telefono=TEL_LUIS)
    r = usar(agenda, "cancelar_cita", codigo="EQ-0001")             # chat de Ana
    assert not r["ok"] and r["motivo"] == "no_encontrada"
    assert agenda.obtener_cita("EQ-0001")["estado"] == "Confirmada"


def test_reprogramar_cancelar_y_confirmar(agenda):
    reservar(agenda, en(MIERCOLES, "10:00"))
    r = usar(agenda, "reprogramar_cita", codigo="eq-0001", fecha="2026-12-10", hora="16:00")
    assert r["ok"] and r["cita"]["hora"] == "16:00"
    assert usar(agenda, "confirmar_asistencia", codigo="EQ-0001")["ok"]
    assert usar(agenda, "cancelar_cita", codigo="EQ-0001", motivo="Viaje")["ok"]


# ---------------------------------------------------------------- prompt
def test_prompt_con_herramientas_usa_servicios_de_la_bd(agenda):
    prompt = construir_system_prompt(CONFIG, agenda.listar_servicios())
    assert "servicio_id: 2" in prompt and "Terapia de pareja" in prompt
    assert "- Presencial" in prompt                 # modalidad tomada del YAML
    assert "Gestiona citas SOLO con las herramientas" in prompt
    assert "Todavía NO tienes acceso a la agenda" not in prompt
    assert "UNA sola pregunta por mensaje" in prompt       # corrección tras la prueba real


def test_prompt_sin_herramientas_sigue_igual():
    prompt = construir_system_prompt(CONFIG)
    assert "Todavía NO tienes acceso a la agenda" in prompt


# ---------------------------------------------------------------- ciclo del agente
def bloque_texto(texto):
    return SimpleNamespace(type="text", text=texto)


def bloque_herramienta(id_, nombre, datos):
    return SimpleNamespace(type="tool_use", id=id_, name=nombre, input=datos)


class ClienteFalso:
    """Imita client.messages.create devolviendo respuestas guionadas."""

    def __init__(self, respuestas):
        self.respuestas = list(respuestas)
        self.llamadas = []
        self.messages = self

    def create(self, **kwargs):
        self.llamadas.append(kwargs)
        return self.respuestas.pop(0)


def respuesta(stop, *bloques):
    return SimpleNamespace(stop_reason=stop, content=list(bloques))


def test_ciclo_completo_de_reserva(agenda):
    usadas = []
    cliente = ClienteFalso([
        respuesta("tool_use", bloque_herramienta("t1", "reservar_cita", {
            "servicio_id": PAREJA, "fecha": "2026-12-09", "hora": "10:00", "nombre": "Ana Pérez",
            "modalidad": "Presencial", "es_menor": False, "acepta_recordatorios": True})),
        respuesta("end_turn", bloque_texto("¡Listo! Tu cita *EQ-0001* quedó registrada.")),
    ])
    sofia = Agente(CONFIG, client=cliente, agenda=agenda, telefono=TEL_ANA,
                   al_usar_herramienta=lambda n, d, r: usadas.append((n, r["ok"])))
    texto = sofia.responder("Sí, confirmo la cita")
    assert texto == "¡Listo! Tu cita *EQ-0001* quedó registrada."
    assert usadas == [("reservar_cita", True)]
    assert agenda.obtener_cita("EQ-0001")["paciente"] == "Ana Pérez"
    # la 2ª llamada recibió el resultado de la herramienta
    segunda = cliente.llamadas[1]["messages"]
    assert segunda[-1]["content"][0]["type"] == "tool_result"
    assert '"ok": true' in segunda[-1]["content"][0]["content"]
    # el contexto incluye la fecha actual y las herramientas
    assert "Fecha actual: lunes 7 de diciembre de 2026" in cliente.llamadas[0]["system"]
    assert len(cliente.llamadas[0]["tools"]) == 6
    # en el historial solo quedan textos
    assert sofia.historial == [{"role": "user", "content": "Sí, confirmo la cita"},
                               {"role": "assistant", "content": texto}]


def test_si_se_agotan_las_vueltas_responde_con_respaldo(agenda):
    bucle = [respuesta("tool_use", bloque_herramienta(f"t{i}", "mis_citas", {}))
             for i in range(10)]
    sofia = Agente(CONFIG, client=ClienteFalso(bucle), agenda=agenda, telefono=TEL_ANA)
    assert sofia.responder("hola") == RESPUESTA_DE_RESPALDO


def test_sin_agenda_no_envia_herramientas():
    cliente = ClienteFalso([respuesta("end_turn", bloque_texto("Hola"))])
    sofia = Agente(CONFIG, client=cliente)
    assert sofia.responder("hola") == "Hola" and "tools" not in cliente.llamadas[0]


def test_con_agenda_exige_telefono(agenda):
    with pytest.raises(ValueError):
        Agente(CONFIG, client=ClienteFalso([]), agenda=agenda)
