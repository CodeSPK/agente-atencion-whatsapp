"""Correcciones tras la prueba real en WhatsApp (dic 2026):
reacciones ignoradas, mensajes seguidos agrupados, proceso de menores configurable,
y representante/estado visibles en el panel."""
import threading
import time

from app.prompts import construir_system_prompt
from app.whatsapp.webhook import Conversaciones

# ---------------------------------------------------------------- mensajes seguidos


class AgenteEco:
    def __init__(self):
        self.recibidos = []

    def responder(self, texto):
        self.recibidos.append(texto)
        return f"respuesta a: {texto}"


def test_mensajes_seguidos_se_responden_una_sola_vez():
    agente = AgenteEco()
    conv = Conversaciones(lambda tel: agente)
    resultados = []

    def enviar(texto, retraso):
        time.sleep(retraso)
        resultados.append(conv.recibir("+593990000001", texto, espera=0.3))

    hilos = [threading.Thread(target=enviar, args=(t, r))
             for t, r in (("su", 0), ("si", 0.05), ("si", 0.1))]
    for h in hilos:
        h.start()
    for h in hilos:
        h.join()
    respuestas = [r for r in resultados if r is not None]
    assert len(respuestas) == 1                      # una sola respuesta
    assert agente.recibidos == ["su\nsi\nsi"]         # con los tres mensajes juntos


def test_mensaje_aislado_se_responde_normal():
    agente = AgenteEco()
    conv = Conversaciones(lambda tel: agente)
    assert conv.recibir("+593990000001", "Hola") == "respuesta a: Hola"
    assert conv.recibir("+593990000001", "Gracias") == "respuesta a: Gracias"
    assert agente.recibidos == ["Hola", "Gracias"]


def test_numeros_distintos_no_se_mezclan():
    agentes = {}
    conv = Conversaciones(lambda tel: agentes.setdefault(tel, AgenteEco()))
    conv.recibir("+593990000001", "A")
    conv.recibir("+593990000002", "B")
    assert agentes["+593990000001"].recibidos == ["A"]
    assert agentes["+593990000002"].recibidos == ["B"]


# ---------------------------------------------------------------- proceso de menores

BASE = {
    "negocio": {"nombre": "Prueba", "tipo": "consultorio", "ciudad": "Cuenca"},
    "agente": {"nombre": "Nora", "rol": "asistente", "tono": "amable", "idioma": "español",
               "mensaje_fuera_de_alcance": "Llama al 099 000 0000."},
}
SERVICIOS = [{"id": 1, "nombre": "Consulta", "duracion_min": 50, "precio": 30.0}]


def test_sin_proceso_configurado_no_promete_contacto():
    config = {**BASE, "agendamiento": {"menores_de_edad": "La solicita su representante."}}
    prompt = construir_system_prompt(config, SERVICIOS)
    assert "no lo inventes ni prometas que alguien se comunicará" in prompt
    assert "Llama al 099 000 0000." in prompt
    assert "psicóloga" not in prompt


def test_con_proceso_configurado_lo_usa_tal_cual():
    proceso = "La profesional confirma por WhatsApp en un máximo de 24 horas hábiles."
    config = {**BASE, "agendamiento": {"menores_de_edad": "La solicita su representante.",
                                       "confirmacion_menores": proceso}}
    prompt = construir_system_prompt(config, SERVICIOS)
    assert proceso in prompt


def test_reglas_nuevas_en_el_prompt():
    prompt = construir_system_prompt(BASE, SERVICIOS)
    assert "Eres Nora" in prompt
    assert "No ofrezcas hacer cosas para las que no tienes herramienta" in prompt
    assert "nunca digas que la cita o el horario están 'registrados'" in prompt
    assert "llegan juntos en un solo mensaje" in prompt
