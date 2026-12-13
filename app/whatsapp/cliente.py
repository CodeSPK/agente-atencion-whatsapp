"""Envío de mensajes por la Cloud API de WhatsApp (Graph API de Meta)."""
import logging
from dataclasses import dataclass

import httpx

log = logging.getLogger("whatsapp")
LIMITE_CARACTERES = 4096          # máximo de un mensaje de texto en WhatsApp


@dataclass
class ResultadoEnvio:
    ok: bool
    wa_message_id: str | None = None
    error: str | None = None
    reintentable: bool = False      # True si vale la pena reintentar (red caída, 5xx, 429)


def _partir(texto: str, limite: int = LIMITE_CARACTERES) -> list[str]:
    """Divide textos muy largos en varios mensajes, cortando en saltos de línea."""
    partes = []
    while len(texto) > limite:
        corte = texto.rfind("\n", 0, limite)
        corte = corte if corte > 0 else limite
        partes.append(texto[:corte].rstrip())
        texto = texto[corte:].lstrip()
    return partes + ([texto] if texto else [])


class ClienteWhatsApp:
    def __init__(self, token: str, phone_number_id: str, version: str = "v25.0"):
        self.url = f"https://graph.facebook.com/{version}/{phone_number_id}/messages"
        self.cabeceras = {"Authorization": f"Bearer {token}"}

    def enviar_texto(self, destino: str, texto: str) -> bool:
        """Envía un texto. 'destino' es el wa_id que llegó en el webhook (ej. 593991234567)."""
        exito = True
        for parte in _partir(texto):
            cuerpo = {"messaging_product": "whatsapp", "to": destino, "type": "text",
                      "text": {"body": parte, "preview_url": False}}
            try:
                r = httpx.post(self.url, json=cuerpo, headers=self.cabeceras, timeout=15)
            except httpx.HTTPError as e:
                log.error("No se pudo conectar con WhatsApp: %s", type(e).__name__)
                return False
            if r.status_code >= 400:
                # El cuerpo del error de Meta no incluye el token ni el mensaje: es seguro registrarlo
                log.error("WhatsApp rechazó el envío (%s): %s", r.status_code, r.text[:300])
                exito = False
        return exito

    def enviar_plantilla(self, destino: str, nombre: str, idioma: str,
                         parametros: list[str]) -> ResultadoEnvio:
        """Envía una plantilla aprobada (necesaria para escribir fuera de la ventana de 24 h)."""
        cuerpo = {
            "messaging_product": "whatsapp", "to": destino, "type": "template",
            "template": {
                "name": nombre, "language": {"code": idioma},
                "components": [{"type": "body",
                                "parameters": [{"type": "text", "text": p} for p in parametros]}],
            },
        }
        try:
            r = httpx.post(self.url, json=cuerpo, headers=self.cabeceras, timeout=15)
        except httpx.HTTPError as e:
            return ResultadoEnvio(ok=False, error=f"Sin conexión: {type(e).__name__}", reintentable=True)
        if r.status_code >= 400:
            log.error("WhatsApp rechazó la plantilla (%s): %s", r.status_code, r.text[:300])
            return ResultadoEnvio(ok=False, error=r.text[:300],
                                  reintentable=r.status_code >= 500 or r.status_code == 429)
        try:
            wamid = r.json()["messages"][0]["id"]
        except (ValueError, KeyError, IndexError):
            wamid = None
        return ResultadoEnvio(ok=True, wa_message_id=wamid)
