"""Webhook de WhatsApp: Meta envía aquí cada mensaje que escribe un paciente.

Flujo:
    1. GET  /webhook  -> Meta verifica que el servidor es nuestro (verify token).
    2. POST /webhook  -> llega un mensaje. Se valida la FIRMA (que venga de Meta),
       se responde 200 de inmediato y el agente contesta en segundo plano. Meta reintenta
       si no recibe 200 rápido, y una respuesta de Claude puede tardar varios segundos.

Seguridad y privacidad:
    - Sin firma válida (HMAC-SHA256 con el App Secret) el mensaje se rechaza: nadie
      puede hacerse pasar por Meta para agendar o cancelar citas.
    - Los mensajes repetidos (Meta a veces reenvía) se ignoran por su id.
    - Los registros (logs) nunca guardan el contenido de los mensajes ni el teléfono
      completo: solo los últimos 4 dígitos.
"""
import hashlib
import hmac
import json
import logging
import os
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Callable

from fastapi import APIRouter, BackgroundTasks, Request
from fastapi.responses import JSONResponse, PlainTextResponse

from app.agenda.telefonos import normalizar_telefono
from app.whatsapp.cliente import ClienteWhatsApp

log = logging.getLogger("whatsapp")
MINUTOS_INACTIVIDAD = 120        # tras 2 h sin mensajes, la conversación empieza de cero
# Mensajes enviados seguidos ("quiero" / "una cita" / "para el viernes") se responden juntos:
# se espera a que el paciente deje de escribir SEGUNDOS_AGRUPAR (cada mensaje nuevo reinicia
# la espera), pero nunca más de SEGUNDOS_AGRUPAR_MAX desde el primer mensaje.
SEGUNDOS_AGRUPAR = float(os.getenv("WHATSAPP_AGRUPAR_SEGUNDOS", "6"))
SEGUNDOS_AGRUPAR_MAX = float(os.getenv("WHATSAPP_AGRUPAR_MAX_SEGUNDOS", "20"))
# Solo estos tipos reciben "solo puedo leer texto". El resto (reacciones con emoji,
# eventos del sistema, mensajes no soportados) se ignora en silencio.
TIPOS_MULTIMEDIA = {"audio", "image", "video", "document", "sticker", "location", "contacts"}
SOLO_TEXTO = ("Por ahora solo puedo leer mensajes de texto 🙏. "
              "¿Me escribes tu consulta, por favor?")
ERROR_TEMPORAL = ("Disculpa, tuve un problema técnico. Intenta de nuevo en unos minutos "
                  "o comunícate directamente con el consultorio.")


@dataclass
class ConfigWhatsApp:
    token: str
    phone_number_id: str
    verify_token: str
    app_secret: str
    version: str = "v25.0"

    @classmethod
    def desde_entorno(cls) -> "ConfigWhatsApp | None":
        """Lee la configuración del .env. Devuelve None si falta algún dato."""
        valores = {
            "token": os.getenv("WHATSAPP_TOKEN", ""),
            "phone_number_id": os.getenv("WHATSAPP_PHONE_NUMBER_ID", ""),
            "verify_token": os.getenv("WHATSAPP_VERIFY_TOKEN", ""),
            "app_secret": os.getenv("WHATSAPP_APP_SECRET", ""),
        }
        if not all(valores.values()):
            return None
        return cls(**valores, version=os.getenv("GRAPH_API_VERSION", "v25.0"))


def firma_valida(app_secret: str, cuerpo: bytes, cabecera: str | None) -> bool:
    """Comprueba la cabecera X-Hub-Signature-256 que Meta agrega a cada envío."""
    if not cabecera or not cabecera.startswith("sha256="):
        return False
    esperada = hmac.new(app_secret.encode(), cuerpo, hashlib.sha256).hexdigest()
    return hmac.compare_digest(esperada, cabecera.removeprefix("sha256="))


def extraer_mensajes(datos: dict) -> list[dict]:
    """Saca los mensajes entrantes del JSON de Meta (ignora estados de entrega, etc.)."""
    mensajes = []
    for entrada in datos.get("entry", []):
        for cambio in entrada.get("changes", []):
            for m in cambio.get("value", {}).get("messages", []):
                tipo, texto = m.get("type"), (m.get("text") or {}).get("body", "")
                if tipo == "button":                       # respuesta rápida de una plantilla
                    tipo, texto = "text", (m.get("button") or {}).get("text", "")
                elif tipo == "interactive":                # botón o lista interactiva
                    i = m.get("interactive") or {}
                    respuesta = i.get("button_reply") or i.get("list_reply") or {}
                    tipo, texto = "text", respuesta.get("title", "")
                mensajes.append({"id": m.get("id"), "de": m.get("from"),
                                 "tipo": tipo, "texto": texto})
    return mensajes


def extraer_estados(datos: dict) -> list[dict]:
    """Avisos de entrega de Meta: enviado, entregado, leído o fallido."""
    return [e for entrada in datos.get("entry", []) for cambio in entrada.get("changes", [])
            for e in cambio.get("value", {}).get("statuses", [])]


def _enmascarar(telefono: str) -> str:
    return "…" + telefono[-4:]


class MensajesVistos:
    """Recuerda los últimos ids procesados para no responder dos veces al mismo mensaje."""

    def __init__(self, maximo: int = 2000):
        self.maximo = maximo
        self._ids: OrderedDict[str, None] = OrderedDict()
        self._candado = threading.Lock()

    def es_nuevo(self, id_mensaje: str) -> bool:
        with self._candado:
            if id_mensaje in self._ids:
                return False
            self._ids[id_mensaje] = None
            if len(self._ids) > self.maximo:
                self._ids.popitem(last=False)
            return True


class Conversaciones:
    """Un agente (con su historial) por cada número de WhatsApp.

    Cada número tiene su propio candado: si un paciente envía dos mensajes seguidos,
    se responden en orden y no al mismo tiempo. Las conversaciones inactivas se borran.
    Viven en memoria: si el servidor se reinicia, las conversaciones empiezan de cero
    (las citas no se pierden, están en la base de datos).
    """

    def __init__(self, fabrica_agente: Callable[[str], object],
                 minutos_inactividad: int = MINUTOS_INACTIVIDAD):
        self.fabrica = fabrica_agente
        self.vida = minutos_inactividad * 60
        self._agentes: dict[str, tuple[object, float]] = {}
        self._candados: dict[str, threading.Lock] = {}
        self._pendientes: dict[str, list[str]] = {}
        self._ultimo: dict[str, float] = {}       # hora del último mensaje pendiente
        self._primero: dict[str, float] = {}      # hora del primer mensaje pendiente
        self._candado_general = threading.Lock()

    def _limpiar(self, ahora: float) -> None:
        for tel in [t for t, (_, uso) in self._agentes.items() if ahora - uso > self.vida]:
            del self._agentes[tel]

    def _candado(self, telefono: str) -> threading.Lock:
        with self._candado_general:
            return self._candados.setdefault(telefono, threading.Lock())

    def _responder_con_candado_tomado(self, telefono: str, texto: str) -> str:
        ahora = time.monotonic()
        with self._candado_general:
            self._limpiar(ahora)
            agente = self._agentes.get(telefono, (None, 0))[0] or self.fabrica(telefono)
            self._agentes[telefono] = (agente, ahora)
        return agente.responder(texto)

    def responder(self, telefono: str, texto: str) -> str:
        with self._candado(telefono):
            return self._responder_con_candado_tomado(telefono, texto)

    def recibir(self, telefono: str, texto: str, espera: float = 0,
                espera_maxima: float | None = None) -> str | None:
        """Junta los mensajes que un paciente envía seguidos y los responde UNA vez.

        Cada mensaje se anota como pendiente y reinicia la espera: se responde cuando el
        paciente lleva 'espera' segundos sin escribir, o al cumplirse 'espera_maxima' desde
        su primer mensaje pendiente. La primera tarea que toma el candado responde a todos
        los pendientes juntos (uno por línea); las demás devuelven None (sin respuesta).
        """
        maxima = espera * 3 if espera_maxima is None else espera_maxima
        ahora = time.monotonic()
        with self._candado_general:
            self._pendientes.setdefault(telefono, []).append(texto)
            self._ultimo[telefono] = ahora
            self._primero.setdefault(telefono, ahora)
        while espera > 0:
            with self._candado_general:
                if telefono not in self._primero:      # otra tarea ya respondió todo
                    break
                objetivo = min(self._ultimo[telefono] + espera, self._primero[telefono] + maxima)
            restante = objetivo - time.monotonic()
            if restante <= 0:
                break
            time.sleep(min(restante, 0.5))
        with self._candado(telefono):
            with self._candado_general:
                textos = self._pendientes.pop(telefono, [])
                self._primero.pop(telefono, None)
            if not textos:
                return None
            return self._responder_con_candado_tomado(telefono, "\n".join(textos))


def crear_router(cfg: ConfigWhatsApp, fabrica_agente: Callable[[str], object],
                 cliente: ClienteWhatsApp | None = None,
                 al_recibir_estado: Callable[[dict], None] | None = None,
                 espera_agrupar: float | None = None) -> APIRouter:
    router = APIRouter()
    espera = SEGUNDOS_AGRUPAR if espera_agrupar is None else espera_agrupar
    espera_maxima = max(SEGUNDOS_AGRUPAR_MAX, espera)
    cliente = cliente or ClienteWhatsApp(cfg.token, cfg.phone_number_id, cfg.version)
    conversaciones = Conversaciones(fabrica_agente)
    vistos = MensajesVistos()

    def atender(mensaje: dict) -> None:
        """Se ejecuta en segundo plano, después de responder 200 a Meta."""
        destino, tipo = mensaje["de"], mensaje["tipo"]
        try:
            telefono = normalizar_telefono(destino)
            if tipo == "text":
                if not mensaje["texto"].strip():
                    return
                respuesta = conversaciones.recibir(telefono, mensaje["texto"], espera,
                                                   espera_maxima)
                if respuesta is None:          # se respondió junto con el mensaje anterior
                    return
            elif tipo in TIPOS_MULTIMEDIA:
                respuesta = SOLO_TEXTO
            else:                              # reacción, evento del sistema, etc.
                log.info("Evento '%s' de %s ignorado", tipo, _enmascarar(destino))
                return
            cliente.enviar_texto(destino, respuesta)
            log.info("Respondido a %s", _enmascarar(destino))
        except Exception:
            log.exception("Error atendiendo a %s", _enmascarar(destino or "????"))
            cliente.enviar_texto(destino, ERROR_TEMPORAL)

    @router.get("/webhook")
    def verificar(request: Request):
        p = request.query_params
        if (p.get("hub.mode") == "subscribe"
                and hmac.compare_digest(p.get("hub.verify_token", ""), cfg.verify_token)):
            return PlainTextResponse(p.get("hub.challenge", ""))
        return PlainTextResponse("Verificación fallida", status_code=403)

    @router.post("/webhook")
    async def recibir(request: Request, tareas: BackgroundTasks):
        cuerpo = await request.body()
        if not firma_valida(cfg.app_secret, cuerpo, request.headers.get("X-Hub-Signature-256")):
            log.warning("Webhook rechazado: firma inválida")
            return JSONResponse({"ok": False}, status_code=403)
        try:
            datos = json.loads(cuerpo)
        except ValueError:
            return JSONResponse({"ok": False}, status_code=400)
        for mensaje in extraer_mensajes(datos):
            if mensaje["id"] and mensaje["de"] and vistos.es_nuevo(mensaje["id"]):
                tareas.add_task(atender, mensaje)
        if al_recibir_estado:
            for estado in extraer_estados(datos):
                tareas.add_task(al_recibir_estado, estado)
        return {"ok": True}       # siempre 200 rápido: Meta no debe reintentar

    return router
