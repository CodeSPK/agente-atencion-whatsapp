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
    assert nombres == {"consultar_disponibilidad", "verificar_horario", "reservar_cita",
                       "mis_citas", "reprogramar_cita", "cancelar_cita", "confirmar_asistencia"}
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
             nombre="Mateo", modalidad="Virtual", es_menor=True, representante="Rosa Pérez",
             acepta_recordatorios=False)
    assert r["ok"] and r["cita"]["estado"] == "Pendiente" and "Pendiente" in r["nota"]
    assert "psicóloga" not in r["nota"]          # la nota es genérica (sirve a cualquier negocio)
    assert agenda.obtener_cita(r["cita"]["codigo"])["representante"] == "Rosa Pérez"



@pytest.mark.parametrize("representante,pista", [
    ("mamá", "nombre y apellido"), ("Representante", "nombre y apellido"),
    ("Rosa", "nombre y apellido"), ("mateo  cando", "mismo menor"),
])
def test_representante_invalido_se_rechaza(agenda, representante, pista):
    r = usar(agenda, "reservar_cita", servicio_id=INDIVIDUAL, fecha="2026-12-09", hora="10:00",
             nombre="Mateo Cando", modalidad="Virtual", es_menor=True,
             representante=representante, acepta_recordatorios=False)
    assert not r["ok"] and pista in r["explicacion"]
    assert agenda.buscar_citas(TEL_ANA) == []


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
    assert len(cliente.llamadas[0]["tools"]) == 7
    # el historial guarda el turno completo: pedido, herramienta, resultado y respuesta
    h = sofia.historial
    assert [m["role"] for m in h] == ["user", "assistant", "user", "assistant"]
    assert h[1]["content"][0]["name"] == "reservar_cita" and h[-1]["content"] == texto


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


def test_el_system_prompt_no_cambia_dentro_de_un_mismo_mensaje(agenda):
    """Regresión: la hora del contexto cambiaba entre vueltas del ciclo de herramientas
    y la API rechazaba los bloques 'thinking' firmados (error 400 en producción)."""
    from datetime import datetime, timedelta
    minutos = iter(range(100))
    agenda.reloj = lambda: datetime(2026, 12, 7, 10, 30) + timedelta(minutes=next(minutos))
    cliente = ClienteFalso([
        respuesta("tool_use", bloque_herramienta("t1", "mis_citas", {})),
        respuesta("tool_use", bloque_herramienta("t2", "mis_citas", {})),
        respuesta("end_turn", bloque_texto("Listo")),
    ])
    Agente(CONFIG, client=cliente, agenda=agenda, telefono=TEL_ANA).responder("hola")
    sistemas = {llamada["system"] for llamada in cliente.llamadas}
    assert len(cliente.llamadas) == 3 and len(sistemas) == 1


def test_max_tokens_deja_espacio_para_el_razonamiento(agenda):
    cliente = ClienteFalso([respuesta("end_turn", bloque_texto("Hola"))])
    Agente(CONFIG, client=cliente, agenda=agenda, telefono=TEL_ANA).responder("hola")
    assert cliente.llamadas[0]["max_tokens"] >= 2000


def test_prompt_prohibe_promesas_y_horarios_sin_consultar(agenda):
    prompt = construir_system_prompt(CONFIG, agenda.listar_servicios())
    assert "Nunca afirmes que un horario está libre sin el resultado" in prompt
    assert "usa verificar_horario" in prompt
    assert "No prometas envíos" in prompt


# ---------------------------------------------------------------- verificar_horario
def test_verificar_horario_libre(agenda):
    r = usar(agenda, "verificar_horario", servicio_id=INDIVIDUAL, fecha="2026-12-10", hora="15:00")
    assert r == {"ok": True, "disponible": True, "fecha": "jueves 10 de diciembre de 2026",
                 "hora": "15:00"}


def test_verificar_horario_ocupado_ofrece_las_3_mas_cercanas(agenda):
    reservar(agenda, en(MIERCOLES, "15:00"), nombre="Luis", telefono=TEL_LUIS)
    r = usar(agenda, "verificar_horario", servicio_id=INDIVIDUAL, fecha="2026-12-09", hora="15:00")
    assert r["disponible"] is False and r["motivo"] == "ocupado"
    assert [a["hora"] for a in r["alternativas"]] == ["12:00", "16:00", "17:00"]


def test_verificar_horario_fuera_de_horario_busca_otros_dias(agenda):
    r = usar(agenda, "verificar_horario", servicio_id=INDIVIDUAL, fecha="2026-12-13", hora="10:00")
    assert r["disponible"] is False and r["motivo"] == "fuera_de_horario"    # domingo
    assert r["alternativas"][0]["fecha"] == "2026-12-14"                     # el lunes siguiente


# ---------------------------------------------------------------- memoria entre turnos
def bloque_razonamiento():
    return SimpleNamespace(type="thinking", thinking="pienso…", signature="firma")


def test_sofia_recuerda_lo_que_consulto_en_el_turno_anterior(agenda):
    cliente = ClienteFalso([
        respuesta("tool_use", bloque_razonamiento(), bloque_herramienta(
            "t1", "verificar_horario", {"servicio_id": INDIVIDUAL, "fecha": "2026-12-10", "hora": "15:00"})),
        respuesta("end_turn", bloque_texto("El jueves 10 a las 15:00 está libre. ¿Tu nombre?")),
        respuesta("end_turn", bloque_texto("Gracias, Ana.")),
    ])
    sofia = Agente(CONFIG, client=cliente, agenda=agenda, telefono=TEL_ANA)
    sofia.responder("¿El jueves 10 a las 3 pm?")
    sofia.responder("Ana Pérez")
    enviados = cliente.llamadas[2]["messages"]          # lo que vio Claude en el 2º mensaje
    contenido = str(enviados)
    assert '"disponible": true' in contenido            # el resultado de la verificación previa
    assert "thinking" not in contenido                  # sin bloques de razonamiento viejos


def test_el_razonamiento_si_se_envia_dentro_del_mismo_turno(agenda):
    cliente = ClienteFalso([
        respuesta("tool_use", bloque_razonamiento(), bloque_herramienta("t1", "mis_citas", {})),
        respuesta("end_turn", bloque_texto("No tienes citas.")),
    ])
    Agente(CONFIG, client=cliente, agenda=agenda, telefono=TEL_ANA).responder("¿Qué citas tengo?")
    tipos = [b.type for b in cliente.llamadas[1]["messages"][-2]["content"]]
    assert tipos == ["thinking", "tool_use"]


def test_el_historial_se_recorta_por_turnos_completos(agenda):
    cliente = ClienteFalso(
        [respuesta("tool_use", bloque_herramienta(f"t{i}", "mis_citas", {})) if i % 2 == 0
         else respuesta("end_turn", bloque_texto("ok")) for i in range(30)])
    sofia = Agente(CONFIG, client=cliente, agenda=agenda, telefono=TEL_ANA)
    for _ in range(15):
        sofia.responder("hola")
    h = sofia.historial
    assert h[0]["role"] == "user" and isinstance(h[0]["content"], str)   # empieza con texto del paciente
    assert len(h) == 10 * 4                                              # 10 turnos de 4 mensajes


def test_si_la_api_falla_el_turno_no_se_guarda(agenda):
    class ClienteQueFalla:
        def __init__(self):
            self.messages = self

        def create(self, **kwargs):
            import anthropic, httpx
            raise anthropic.APIConnectionError(request=httpx.Request("POST", "https://x"))
    sofia = Agente(CONFIG, client=ClienteQueFalla(), agenda=agenda, telefono=TEL_ANA)
    with pytest.raises(Exception):
        sofia.responder("hola")
    assert sofia.historial == []
