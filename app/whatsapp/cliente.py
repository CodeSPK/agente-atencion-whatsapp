"""Envío de mensajes por la Cloud API de WhatsApp (Graph API de Meta)."""
import logging

import httpx

log = logging.getLogger("whatsapp")
LIMITE_CARACTERES = 4096          # máximo de un mensaje de texto en WhatsApp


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
