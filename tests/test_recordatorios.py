"""Fase 4 — Recordatorios automáticos por WhatsApp.

Reloj controlable: cada test mueve 'reloj.ahora' para simular el paso del tiempo.
Cita base: miércoles 9 de diciembre a las 10:00 → el aviso de 24 h corresponde
desde el martes 8 a las 10:00.
"""
import hashlib
import hmac
import json
from datetime import timedelta

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agenda import Agenda, crear_motor_memoria
from app.agenda.modelos import Recordatorio
from app.recordatorios import ServicioRecordatorios, recordatorios_recientes
from app.web.main import crear_app
from app.whatsapp.cliente import ClienteWhatsApp, ResultadoEnvio
from app.whatsapp.webhook import ConfigWhatsApp, extraer_estados, extraer_mensajes
from tests.utilidades import AHORA, JUEVES, MARTES, MIERCOLES, TEL_ANA, en, reservar

CITA = en(MIERCOLES, "10:00")


class Reloj:
    def __init__(self):
        self.ahora = AHORA

    def __call__(self):
        return self.ahora


class EnviadorFalso:
    """Simula a Meta: registra lo enviado y responde lo que el test indique."""
    def __init__(self):
        self.enviados = []
        self.respuestas = []        # ResultadoEnvio a devolver en orden; vacío = éxito

    def __call__(self, destino, parametros):
        self.enviados.append((destino, parametros))
        if self.respuestas:
            return self.respuestas.pop(0)
        return ResultadoEnvio(ok=True, wa_message_id=f"wamid.rec{len(self.enviados)}")


@pytest.fixture
def entorno():
    motor = crear_motor_memoria()
    reloj = Reloj()
    ag = Agenda(motor, reloj=reloj)
    ag.actualizar_config("prefijo_codigo", "EQ")
    ag.crear_servicio("Psicoterapia individual para adultos", 50, 30.00)
    for dia in range(6):
        ag.configurar_horario(dia, [("09:00", "13:00"), ("15:00", "19:00")])
    enviador = EnviadorFalso()
    servicio = ServicioRecordatorios(motor, ag, enviador)
    yield ag, servicio, enviador, reloj
    motor.dispose()


def filas(ag):
    with Session(ag.motor) as s:
        return [(r.tipo, r.estado, r.intentos) for r in
                s.scalars(select(Recordatorio).order_by(Recordatorio.id))]


def reservar_con_permiso(ag, inicio=CITA, **extra):
    r = reservar(ag, inicio, acepta_recordatorios=True, **extra)
    assert r.ok, r.motivo
    return r.codigo


# ---------------------------------------------------------------- ventana de envío

def test_no_se_envia_antes_de_tiempo(entorno):
    ag, servicio, enviador, reloj = entorno
    reservar_con_permiso(ag)
    reloj.ahora = CITA - timedelta(hours=24, minutes=1)
    assert servicio.procesar()["enviados"] == 0
    assert enviador.enviados == []


def test_se_envia_24h_antes_con_los_datos_de_la_plantilla(entorno):
    ag, servicio, enviador, reloj = entorno
    reservar_con_permiso(ag)
    reloj.ahora = CITA - timedelta(hours=23, minutes=55)
    assert servicio.procesar()["enviados"] == 1
    destino, parametros = enviador.enviados[0]
    assert destino == TEL_ANA.lstrip("+")
    assert parametros == ["Ana", "Psicoterapia individual para adultos",
                          "miércoles 9 de diciembre", "10:00", "presencial"]
    assert filas(ag) == [("24h", "enviado", 1)]


def test_nunca_se_envia_dos_veces(entorno):
    ag, servicio, enviador, reloj = entorno
    reservar_con_permiso(ag)
    reloj.ahora = CITA - timedelta(hours=23)
    servicio.procesar()
    reloj.ahora += timedelta(minutes=5)
    servicio.procesar()
    reloj.ahora += timedelta(hours=10)
    servicio.procesar()
    assert len(enviador.enviados) == 1


def test_sin_consentimiento_no_se_envia(entorno):
    ag, servicio, enviador, reloj = entorno
    assert reservar(ag, CITA).ok                     # acepta_recordatorios=False
    reloj.ahora = CITA - timedelta(hours=23)
    servicio.procesar()
    assert enviador.enviados == []


def test_cita_cancelada_no_recibe_recordatorio(entorno):
    ag, servicio, enviador, reloj = entorno
    codigo = reservar_con_permiso(ag)
    assert ag.cancelar(codigo, telefono=TEL_ANA).ok
    reloj.ahora = CITA - timedelta(hours=23)
    servicio.procesar()
    assert enviador.enviados == []


def test_cita_pendiente_de_menor_no_recibe_recordatorio(entorno):
    ag, servicio, enviador, reloj = entorno
    reservar_con_permiso(ag, es_menor=True, representante="Rosa Pérez")
    reloj.ahora = CITA - timedelta(hours=23)
    servicio.procesar()
    assert enviador.enviados == []


def test_asistencia_ya_confirmada_no_recibe_el_de_24h(entorno):
    ag, servicio, enviador, reloj = entorno
    codigo = reservar_con_permiso(ag)
    assert ag.confirmar_asistencia(codigo, telefono=TEL_ANA).ok
    reloj.ahora = CITA - timedelta(hours=23)
    servicio.procesar()
    assert enviador.enviados == []


def test_cita_reservada_con_menos_de_24h_no_recibe_el_de_24h(entorno):
    ag, servicio, enviador, reloj = entorno
    inicio = en(MARTES, "09:00")                     # 22,5 h después de AHORA
    assert reservar(ag, inicio, acepta_recordatorios=True, actor="profesional").ok
    reloj.ahora = inicio - timedelta(hours=20)
    servicio.procesar()
    assert enviador.enviados == []


def test_interruptor_general_apagado(entorno):
    ag, servicio, enviador, reloj = entorno
    reservar_con_permiso(ag)
    ag.actualizar_config("recordatorios_activos", "0")
    reloj.ahora = CITA - timedelta(hours=23)
    servicio.procesar()
    assert enviador.enviados == []


# ---------------------------------------------------------------- reprogramación

def test_reprogramada_antes_del_aviso_solo_recibe_el_de_la_nueva_hora(entorno):
    ag, servicio, enviador, reloj = entorno
    codigo = reservar_con_permiso(ag)
    nueva = en(JUEVES, "10:00")
    assert ag.reprogramar(codigo, nueva, telefono=TEL_ANA).ok
    reloj.ahora = CITA - timedelta(hours=23)             # la hora vieja ya no aplica
    servicio.procesar()
    assert enviador.enviados == []
    reloj.ahora = nueva - timedelta(hours=23)
    servicio.procesar()
    assert enviador.enviados[0][1][2:4] == ["jueves 10 de diciembre", "10:00"]


def test_reprogramada_despues_del_aviso_recibe_uno_nuevo(entorno):
    ag, servicio, enviador, reloj = entorno
    codigo = reservar_con_permiso(ag)
    reloj.ahora = CITA - timedelta(hours=23)             # martes 11:00
    servicio.procesar()
    nueva = en(JUEVES, "12:00")
    # dentro de las 24 h solo la psicóloga puede reprogramar
    assert ag.reprogramar(codigo, nueva, actor="profesional").ok
    reloj.ahora = nueva - timedelta(hours=23)
    servicio.procesar()
    assert len(enviador.enviados) == 2
    assert enviador.enviados[1][1][3] == "12:00"


def test_si_la_cita_cambia_justo_antes_de_enviar_se_omite(entorno):
    ag, servicio, enviador, reloj = entorno
    codigo = reservar_con_permiso(ag)
    reloj.ahora = CITA - timedelta(hours=23)
    pendientes = servicio.pendientes()
    assert ag.cancelar(codigo, actor="profesional").ok   # se cancela entre la revisión y el envío
    assert servicio._enviar(*pendientes[0]) == "omitidos"
    assert enviador.enviados == []
    assert filas(ag) == [("24h", "omitido", 0)]


# ---------------------------------------------------------------- recordatorio de 2 h

def test_recordatorio_de_2h_cuando_esta_activo(entorno):
    ag, servicio, enviador, reloj = entorno
    ag.actualizar_config("recordatorio_2h_activo", "1")
    reservar_con_permiso(ag)
    reloj.ahora = CITA - timedelta(hours=23)
    servicio.procesar()
    reloj.ahora = CITA - timedelta(hours=1, minutes=55)
    servicio.procesar()
    assert [f[0] for f in filas(ag)] == ["24h", "2h"]


def test_de_2h_desactivado_por_defecto(entorno):
    ag, servicio, enviador, reloj = entorno
    reservar_con_permiso(ag)
    reloj.ahora = CITA - timedelta(hours=23)
    servicio.procesar()
    reloj.ahora = CITA - timedelta(hours=1)
    servicio.procesar()
    assert [f[0] for f in filas(ag)] == ["24h"]


def test_si_el_servidor_estuvo_apagado_no_manda_los_dos_juntos(entorno):
    ag, servicio, enviador, reloj = entorno
    ag.actualizar_config("recordatorio_2h_activo", "1")
    reservar_con_permiso(ag)
    reloj.ahora = CITA - timedelta(hours=1)              # se perdió la ventana de 24 h
    servicio.procesar()
    assert [f[0] for f in filas(ag)] == ["2h"]


def test_reservada_con_menos_de_24h_si_recibe_el_de_2h(entorno):
    ag, servicio, enviador, reloj = entorno
    ag.actualizar_config("recordatorio_2h_activo", "1")
    inicio = en(MARTES, "09:00")
    assert reservar(ag, inicio, acepta_recordatorios=True, actor="profesional").ok
    reloj.ahora = inicio - timedelta(hours=1, minutes=30)
    servicio.procesar()
    assert [f[0] for f in filas(ag)] == ["2h"]


# ---------------------------------------------------------------- fallos y reintentos

def test_fallo_temporal_se_reintenta_hasta_3_veces(entorno):
    ag, servicio, enviador, reloj = entorno
    reservar_con_permiso(ag)
    enviador.respuestas = [ResultadoEnvio(ok=False, error="timeout", reintentable=True)] * 5
    reloj.ahora = CITA - timedelta(hours=23)
    for _ in range(5):
        servicio.procesar()
        reloj.ahora += timedelta(minutes=5)
    assert len(enviador.enviados) == 3
    assert filas(ag) == [("24h", "fallido", 3)]


def test_fallo_temporal_y_luego_exito(entorno):
    ag, servicio, enviador, reloj = entorno
    reservar_con_permiso(ag)
    enviador.respuestas = [ResultadoEnvio(ok=False, error="500", reintentable=True)]
    reloj.ahora = CITA - timedelta(hours=23)
    assert servicio.procesar()["fallidos"] == 1
    assert servicio.procesar()["enviados"] == 1
    assert filas(ag) == [("24h", "enviado", 2)]


def test_error_definitivo_no_se_reintenta(entorno):
    ag, servicio, enviador, reloj = entorno
    reservar_con_permiso(ag)
    enviador.respuestas = [ResultadoEnvio(ok=False, error="131030 no permitido")]
    reloj.ahora = CITA - timedelta(hours=23)
    servicio.procesar()
    servicio.procesar()
    assert len(enviador.enviados) == 1
    assert filas(ag) == [("24h", "fallido", 1)]


# ---------------------------------------------------------------- estados de Meta

def test_estados_de_meta_actualizan_el_recordatorio_sin_retroceder(entorno):
    ag, servicio, enviador, reloj = entorno
    reservar_con_permiso(ag)
    reloj.ahora = CITA - timedelta(hours=23)
    servicio.procesar()
    servicio.registrar_estado({"id": "wamid.rec1", "status": "read"})
    servicio.registrar_estado({"id": "wamid.rec1", "status": "delivered"})   # llega tarde
    assert filas(ag)[0][1] == "leido"


def test_estado_fallido_de_meta(entorno):
    ag, servicio, enviador, reloj = entorno
    reservar_con_permiso(ag)
    reloj.ahora = CITA - timedelta(hours=23)
    servicio.procesar()
    servicio.registrar_estado({"id": "wamid.rec1", "status": "failed",
                               "errors": [{"title": "Número no disponible"}]})
    assert filas(ag) == [("24h", "fallido", 1)]
    assert servicio.recientes()[0]["error"] == "Número no disponible"


def test_estado_de_un_mensaje_que_no_es_recordatorio_se_ignora(entorno):
    ag, servicio, *_ = entorno
    servicio.registrar_estado({"id": "wamid.otro", "status": "read"})        # no falla


# ---------------------------------------------------------------- contexto para Sofía

def test_sofia_sabe_que_recordatorio_se_envio(entorno):
    ag, servicio, enviador, reloj = entorno
    codigo = reservar_con_permiso(ag)
    reloj.ahora = CITA - timedelta(hours=23)
    servicio.procesar()
    avisos = recordatorios_recientes(ag.motor, TEL_ANA, reloj.ahora)
    assert avisos == [{"codigo": codigo, "cuando": "miércoles 9 de diciembre a las 10:00"}]
    assert recordatorios_recientes(ag.motor, "+593990000099", reloj.ahora) == []


def test_contexto_del_agente_incluye_el_recordatorio(entorno):
    from app.agent import Agente
    ag, servicio, enviador, reloj = entorno
    codigo = reservar_con_permiso(ag)
    reloj.ahora = CITA - timedelta(hours=23)
    servicio.procesar()
    agente = Agente.__new__(Agente)          # solo probamos _system, sin cliente de Anthropic
    agente.agenda, agente.telefono, agente.system_prompt = ag, TEL_ANA, "BASE"
    texto = agente._system()
    assert codigo in texto and "confirmar_asistencia" in texto


# ---------------------------------------------------------------- webhook y cliente

def test_extraer_respuesta_de_boton_de_plantilla():
    datos = {"entry": [{"changes": [{"value": {"messages": [
        {"id": "w1", "from": "593", "type": "button",
         "button": {"text": "Confirmo mi asistencia", "payload": "x"}}]}}]}]}
    assert extraer_mensajes(datos) == [{"id": "w1", "de": "593", "tipo": "text",
                                        "texto": "Confirmo mi asistencia"}]


def test_extraer_respuesta_interactiva():
    datos = {"entry": [{"changes": [{"value": {"messages": [
        {"id": "w2", "from": "593", "type": "interactive",
         "interactive": {"type": "button_reply", "button_reply": {"title": "Quiero reprogramar"}}}
    ]}}]}]}
    assert extraer_mensajes(datos)[0]["texto"] == "Quiero reprogramar"


def test_extraer_estados():
    datos = {"entry": [{"changes": [{"value": {"statuses": [{"id": "w", "status": "sent"}]}}]}]}
    assert extraer_estados(datos) == [{"id": "w", "status": "sent"}]


def test_enviar_plantilla_arma_el_cuerpo_correcto(monkeypatch):
    capturado = {}

    def post_falso(url, json, headers, timeout):
        capturado.update(url=url, json=json)
        return httpx.Response(200, json={"messages": [{"id": "wamid.ABC"}]},
                              request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx, "post", post_falso)
    r = ClienteWhatsApp("tok", "123", "v25.0").enviar_plantilla(
        "593990000001", "recordatorio_cita", "es", ["Ana", "Consulta", "lunes 7", "10:00", "virtual"])
    assert r.ok and r.wa_message_id == "wamid.ABC"
    plantilla = capturado["json"]["template"]
    assert plantilla["name"] == "recordatorio_cita" and plantilla["language"] == {"code": "es"}
    assert [p["text"] for p in plantilla["components"][0]["parameters"]][0] == "Ana"


@pytest.mark.parametrize("codigo,reintentable", [(500, True), (429, True), (400, False), (401, False)])
def test_enviar_plantilla_clasifica_errores(monkeypatch, codigo, reintentable):
    monkeypatch.setattr(httpx, "post", lambda url, **k: httpx.Response(
        codigo, text="error", request=httpx.Request("POST", url)))
    r = ClienteWhatsApp("tok", "123", "v25.0").enviar_plantilla("593", "p", "es", [])
    assert not r.ok and r.reintentable is reintentable


def test_enviar_plantilla_sin_conexion_es_reintentable(monkeypatch):
    def sin_red(url, **k):
        raise httpx.ConnectError("sin red")
    monkeypatch.setattr(httpx, "post", sin_red)
    r = ClienteWhatsApp("tok", "123", "v25.0").enviar_plantilla("593", "p", "es", [])
    assert not r.ok and r.reintentable


@pytest.fixture
def app_con_whatsapp():
    """App real con WhatsApp configurado, un recordatorio ya enviado y una usuaria del panel."""
    from app.web.seguridad import crear_usuario
    motor = crear_motor_memoria()
    cfg = ConfigWhatsApp(token="t", phone_number_id="123", verify_token="v", app_secret="secreto")
    app = crear_app(motor=motor, reloj=lambda: AHORA, clave_secreta="x" * 40, solo_https=False,
                    whatsapp=cfg, fabrica_agente=lambda t: None, intervalo_recordatorios=0)
    ag = app.state.agenda
    ag.crear_servicio("Primera consulta", 50, 30.00)
    for dia in range(6):
        ag.configurar_horario(dia, [("09:00", "13:00")])
    codigo = reservar_con_permiso(ag, servicio_id=1)
    with Session(motor) as s:
        from app.agenda.modelos import Cita
        cita = s.scalar(select(Cita).where(Cita.codigo == codigo))
        s.add(Recordatorio(cita_id=cita.id, tipo="24h", inicio_cita=cita.inicio, estado="enviado",
                           intentos=1, wa_message_id="wamid.R1", creado_en=AHORA, enviado_en=AHORA))
        s.commit()
    crear_usuario(motor, "mandrade", "María", "clave-larga-de-prueba-123")
    yield app, motor
    motor.dispose()


def test_webhook_actualiza_el_estado_del_recordatorio(app_con_whatsapp):
    app, motor = app_con_whatsapp
    cuerpo = json.dumps({"entry": [{"changes": [{"value": {"statuses": [
        {"id": "wamid.R1", "status": "read"}]}}]}]}).encode()
    firma = "sha256=" + hmac.new(b"secreto", cuerpo, hashlib.sha256).hexdigest()
    with TestClient(app) as c:
        r = c.post("/webhook", content=cuerpo, headers={"X-Hub-Signature-256": firma,
                                                        "Content-Type": "application/json"})
    assert r.status_code == 200
    with Session(motor) as s:
        assert s.scalar(select(Recordatorio.estado)) == "leido"


def test_panel_muestra_los_recordatorios(app_con_whatsapp):
    import re
    app, _ = app_con_whatsapp
    with TestClient(app) as c:
        token = re.search(r'name="csrf" value="([^"]+)"', c.get("/login").text).group(1)
        c.post("/login", data={"usuario": "mandrade", "clave": "clave-larga-de-prueba-123",
                               "csrf": token})
        html = c.get("/").text
    assert "Recordatorios por WhatsApp" in html
    assert "Ana Pérez" in html and "Aviso 24h antes" in html and "Enviado" in html


def test_sin_whatsapp_no_hay_servicio_de_recordatorios(monkeypatch):
    for v in ("WHATSAPP_TOKEN", "WHATSAPP_PHONE_NUMBER_ID", "WHATSAPP_VERIFY_TOKEN",
              "WHATSAPP_APP_SECRET"):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setattr("app.web.main.load_dotenv", lambda *a, **k: None, raising=False)
    motor = crear_motor_memoria()
    app = crear_app(motor=motor, reloj=lambda: AHORA, clave_secreta="x" * 40, solo_https=False,
                    intervalo_recordatorios=0)
    assert app.state.recordatorios is None
    motor.dispose()
