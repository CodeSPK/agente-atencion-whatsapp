"""Tests de la Fase 3b: webhook de WhatsApp.

Simulan lo que envía Meta (con su firma) y reemplazan a Sofía y al envío real por
objetos falsos: así se prueba todo el recorrido sin gastar saldo ni enviar mensajes.
"""
import hashlib
import hmac
import json

import pytest
from fastapi.testclient import TestClient

from app.agenda import crear_motor_memoria
from app.web.main import crear_app
from app.whatsapp.cliente import _partir
from app.whatsapp.webhook import (
    SOLO_TEXTO, ConfigWhatsApp, Conversaciones, MensajesVistos, extraer_mensajes, firma_valida,
)
from tests.utilidades import AHORA

SECRETO_APP = "secreto-de-la-app-de-meta"
CFG = ConfigWhatsApp(token="token-falso", phone_number_id="123", verify_token="verificar-123",
                     app_secret=SECRETO_APP)


class AgenteFalso:
    def __init__(self, telefono):
        self.telefono = telefono
        self.recibidos = []

    def responder(self, texto):
        self.recibidos.append(texto)
        return f"Respuesta {len(self.recibidos)} para {self.telefono}"


class ClienteFalso:
    def __init__(self):
        self.enviados = []

    def enviar_texto(self, destino, texto):
        self.enviados.append((destino, texto))
        return True


@pytest.fixture
def entorno():
    motor = crear_motor_memoria()
    agentes, cliente = {}, ClienteFalso()

    def fabrica(telefono):
        agentes[telefono] = AgenteFalso(telefono)
        return agentes[telefono]

    app = crear_app(motor=motor, reloj=lambda: AHORA, clave_secreta="x" * 40, solo_https=False,
                    whatsapp=CFG, fabrica_agente=fabrica, cliente_whatsapp=cliente)
    with TestClient(app) as c:
        yield c, agentes, cliente
    motor.dispose()


def mensaje_de_meta(texto="Hola", de="593968839519", id_="wamid.1", tipo="text"):
    m = {"from": de, "id": id_, "timestamp": "1765400000", "type": tipo}
    if tipo == "text":
        m["text"] = {"body": texto}
    return {"object": "whatsapp_business_account",
            "entry": [{"id": "WABA", "changes": [{"field": "messages", "value": {
                "messaging_product": "whatsapp", "metadata": {"phone_number_id": "123"},
                "contacts": [{"wa_id": de}], "messages": [m]}}]}]}


def enviar(cliente_http, datos, secreto=SECRETO_APP):
    cuerpo = json.dumps(datos).encode()
    firma = "sha256=" + hmac.new(secreto.encode(), cuerpo, hashlib.sha256).hexdigest()
    return cliente_http.post("/webhook", content=cuerpo, headers={
        "X-Hub-Signature-256": firma, "Content-Type": "application/json"})


# ---------------------------------------------------------------- verificación de Meta
def test_verificacion_correcta(entorno):
    c, _, _ = entorno
    r = c.get("/webhook", params={"hub.mode": "subscribe", "hub.verify_token": "verificar-123",
                                  "hub.challenge": "987654"})
    assert r.status_code == 200 and r.text == "987654"


def test_verificacion_con_token_incorrecto(entorno):
    c, _, _ = entorno
    r = c.get("/webhook", params={"hub.mode": "subscribe", "hub.verify_token": "otro",
                                  "hub.challenge": "987654"})
    assert r.status_code == 403


# ---------------------------------------------------------------- mensajes
def test_mensaje_de_texto_recibe_respuesta(entorno):
    c, agentes, cliente = entorno
    r = enviar(c, mensaje_de_meta("Quiero una cita"))
    assert r.status_code == 200
    assert agentes["+593968839519"].recibidos == ["Quiero una cita"]      # teléfono normalizado
    assert cliente.enviados == [("593968839519", "Respuesta 1 para +593968839519")]


def test_firma_invalida_es_rechazada(entorno):
    c, agentes, cliente = entorno
    r = enviar(c, mensaje_de_meta(), secreto="secreto-de-un-impostor")
    assert r.status_code == 403 and agentes == {} and cliente.enviados == []


def test_sin_firma_es_rechazado(entorno):
    c, _, cliente = entorno
    r = c.post("/webhook", json=mensaje_de_meta())
    assert r.status_code == 403 and cliente.enviados == []


def test_mensaje_repetido_se_responde_una_sola_vez(entorno):
    c, agentes, cliente = entorno
    enviar(c, mensaje_de_meta(id_="wamid.X"))
    enviar(c, mensaje_de_meta(id_="wamid.X"))          # Meta reintenta el mismo mensaje
    assert len(cliente.enviados) == 1


def test_la_conversacion_mantiene_su_agente(entorno):
    c, agentes, cliente = entorno
    enviar(c, mensaje_de_meta("Hola", id_="wamid.1"))
    enviar(c, mensaje_de_meta("Para el lunes", id_="wamid.2"))
    assert agentes["+593968839519"].recibidos == ["Hola", "Para el lunes"]
    assert cliente.enviados[-1][1] == "Respuesta 2 para +593968839519"


def test_cada_numero_tiene_su_propia_conversacion(entorno):
    c, agentes, _ = entorno
    enviar(c, mensaje_de_meta("Hola", de="593968839519", id_="wamid.1"))
    enviar(c, mensaje_de_meta("Hola", de="593990000102", id_="wamid.2"))
    assert set(agentes) == {"+593968839519", "+593990000102"}


def test_audio_o_imagen_responde_solo_texto(entorno):
    c, agentes, cliente = entorno
    enviar(c, mensaje_de_meta(tipo="audio"))
    assert agentes == {} and cliente.enviados == [("593968839519", SOLO_TEXTO)]


def test_reaccion_con_emoji_se_ignora(entorno):
    c, agentes, cliente = entorno
    enviar(c, mensaje_de_meta(tipo="reaction"))
    assert agentes == {} and cliente.enviados == []     # una reacción no se responde


def test_estados_de_entrega_se_ignoran(entorno):
    c, agentes, cliente = entorno
    estado = {"entry": [{"changes": [{"value": {"statuses": [{"id": "wamid.1",
                                                               "status": "delivered"}]}}]}]}
    assert enviar(c, estado).status_code == 200
    assert cliente.enviados == []


def test_si_sofia_falla_el_paciente_recibe_un_aviso(entorno, monkeypatch):
    c, _, cliente = entorno
    monkeypatch.setattr(AgenteFalso, "responder", lambda self, t: 1 / 0)
    assert enviar(c, mensaje_de_meta()).status_code == 200
    assert "problema técnico" in cliente.enviados[0][1]


def test_sin_configuracion_el_webhook_responde_503(monkeypatch):
    # Aislado del .env real: en el PC de desarrollo WhatsApp sí está configurado
    monkeypatch.setattr("app.web.main.load_dotenv", lambda: None)
    for variable in ("WHATSAPP_TOKEN", "WHATSAPP_PHONE_NUMBER_ID", "WHATSAPP_VERIFY_TOKEN",
                     "WHATSAPP_APP_SECRET"):
        monkeypatch.delenv(variable, raising=False)
    motor = crear_motor_memoria()
    app = crear_app(motor=motor, clave_secreta="x" * 40, solo_https=False)
    with TestClient(app) as c:
        assert c.get("/webhook").status_code == 503
    motor.dispose()


# ---------------------------------------------------------------- piezas sueltas
def test_firma_valida():
    cuerpo = b'{"a": 1}'
    firma = "sha256=" + hmac.new(b"s", cuerpo, hashlib.sha256).hexdigest()
    assert firma_valida("s", cuerpo, firma)
    assert not firma_valida("s", cuerpo + b" ", firma)          # cuerpo alterado
    assert not firma_valida("s", cuerpo, None)


def test_extraer_mensajes():
    assert extraer_mensajes(mensaje_de_meta("Hola")) == [
        {"id": "wamid.1", "de": "593968839519", "tipo": "text", "texto": "Hola"}]
    assert extraer_mensajes({}) == []


def test_mensajes_vistos_olvida_los_mas_antiguos():
    vistos = MensajesVistos(maximo=2)
    assert vistos.es_nuevo("a") and vistos.es_nuevo("b") and not vistos.es_nuevo("a")
    vistos.es_nuevo("c")                       # "a" sale de la memoria
    assert vistos.es_nuevo("a")


def test_conversacion_inactiva_empieza_de_cero(monkeypatch):
    creados = []
    conv = Conversaciones(lambda tel: creados.append(tel) or AgenteFalso(tel), minutos_inactividad=1)
    reloj = iter([0, 30, 200])                 # segundos: 0, 30 (activa), 200 (expiró)
    monkeypatch.setattr("app.whatsapp.webhook.time.monotonic", lambda: next(reloj))
    conv.responder("+1", "a")
    conv.responder("+1", "b")
    conv.responder("+1", "c")
    assert len(creados) == 2


def test_partir_mensajes_largos():
    partes = _partir("linea\n" * 1000, limite=100)
    assert all(len(p) <= 100 for p in partes) and len(partes) > 1


def test_configurar_reemplaza_sin_tocar_lo_demas(tmp_path, monkeypatch):
    from app.whatsapp import configurar
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(configurar, "ENV", tmp_path / ".env")
    (tmp_path / ".env").write_text("ANTHROPIC_API_KEY=abc\nWHATSAPP_TOKEN=viejo\n", encoding="utf-8")
    configurar.guardar({"WHATSAPP_TOKEN": "nuevo", "WHATSAPP_VERIFY_TOKEN": "v"})
    assert (tmp_path / ".env").read_text(encoding="utf-8").splitlines() == [
        "ANTHROPIC_API_KEY=abc", "WHATSAPP_TOKEN=nuevo", "WHATSAPP_VERIFY_TOKEN=v"]


def test_revisar_token_detecta_errores_al_pegar():
    from app.whatsapp.configurar import revisar_token
    bueno = "EAA" + "x7Kq2" * 40
    assert revisar_token(bueno) is None
    assert "dos veces" in revisar_token(bueno + bueno)
    assert "caracteres" in revisar_token(bueno + " ")  or revisar_token(bueno + " ") is None
    assert "caracteres" in revisar_token(bueno[:100] + " x" + bueno[100:])
    assert "EAA" in revisar_token("abc")
