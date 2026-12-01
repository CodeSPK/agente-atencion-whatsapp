"""Núcleo del agente: mantiene el historial de la conversación y llama a Claude."""
import os

import anthropic

from app.prompts import construir_system_prompt

MODELO_POR_DEFECTO = "claude-haiku-5-5"
MAX_MENSAJES_HISTORIAL = 20  # ~10 intercambios: limita costo y tamaño del contexto


class Agente:
    def __init__(self, config: dict, client: anthropic.Anthropic | None = None):
        self.config = config
        self.system_prompt = construir_system_prompt(config)
        self.modelo = os.getenv("ANTHROPIC_MODEL", MODELO_POR_DEFECTO)
        self.client = client or anthropic.Anthropic()  # lee ANTHROPIC_API_KEY del entorno
        self.historial: list[dict] = []

    def responder(self, mensaje_usuario: str) -> str:
        self.historial.append({"role": "user", "content": mensaje_usuario})
        # Se recorta por pares (usuario + asistente) para que el historial
        # siempre empiece con un mensaje del usuario, como exige la API.
        while len(self.historial) > MAX_MENSAJES_HISTORIAL:
            del self.historial[:2]

        try:
            respuesta = self.client.messages.create(
                model=self.modelo,
                max_tokens=500,
                system=self.system_prompt,
                messages=self.historial,
            )
        except anthropic.APIError:
            self.historial.pop()  # no dejar un mensaje del usuario sin respuesta
            raise

        texto = "".join(b.text for b in respuesta.content if b.type == "text").strip()
        self.historial.append({"role": "assistant", "content": texto})
        return texto

    def reiniciar(self) -> None:
        self.historial.clear()