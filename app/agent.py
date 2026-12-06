"""Núcleo del agente: historial de la conversación, llamadas a Claude y herramientas.

Ciclo de una respuesta con herramientas (tool calling):
    1. Se envía a Claude el historial + las herramientas disponibles.
    2. Si Claude responde stop_reason='tool_use', el código ejecuta esas herramientas
       contra la agenda y le devuelve los resultados.
    3. Se repite hasta que Claude responde con texto (máximo MAX_PASOS vueltas).

En el historial solo se guardan los textos (paciente y Sofía), no los pasos
intermedios de herramientas: así se puede recortar sin romper pares
tool_use/tool_result, y el texto de Sofía ya contiene lo importante
(horarios ofrecidos, códigos de cita).
"""
import json
import os
from datetime import datetime
from typing import Callable

import anthropic

from app.fechas import fecha_larga
from app.prompts import construir_system_prompt

MODELO_POR_DEFECTO = "claude-haiku-5-5"
MAX_MENSAJES_HISTORIAL = 20     # ~10 intercambios: limita costo y tamaño del contexto
MAX_PASOS = 6                   # vueltas máximas de herramientas por mensaje
RESPUESTA_DE_RESPALDO = ("Disculpa, tuve un problema al procesar tu solicitud. "
                         "¿Podrías intentarlo de nuevo en un momento?")


class Agente:
    def __init__(self, config: dict, client: anthropic.Anthropic | None = None,
                 agenda=None, telefono: str | None = None,
                 al_usar_herramienta: Callable[[str, dict, dict], None] | None = None):
        """agenda + telefono: Sofía puede agendar. Sin agenda: modo solo informativo."""
        if agenda is not None and not telefono:
            raise ValueError("Con agenda, el teléfono del paciente es obligatorio")
        self.config = config
        self.agenda = agenda
        self.telefono = telefono
        self.al_usar_herramienta = al_usar_herramienta
        servicios = agenda.listar_servicios() if agenda is not None else None
        self.system_prompt = construir_system_prompt(config, servicios)
        self.modelo = os.getenv("ANTHROPIC_MODEL", MODELO_POR_DEFECTO)
        self.client = client or anthropic.Anthropic()  # lee ANTHROPIC_API_KEY del entorno
        self.historial: list[dict] = []

    def _system(self) -> str:
        if self.agenda is None:
            return self.system_prompt
        ahora: datetime = self.agenda.reloj()
        return (self.system_prompt + "\n\n## CONTEXTO ACTUAL\n"
                f"- Fecha actual: {fecha_larga(ahora)} ({ahora:%Y-%m-%d}), hora {ahora:%H:%M} (Ecuador).")

    def responder(self, mensaje_usuario: str) -> str:
        self.historial.append({"role": "user", "content": mensaje_usuario})
        # Se recorta por pares (usuario + asistente) para que el historial
        # siempre empiece con un mensaje del usuario, como exige la API.
        while len(self.historial) > MAX_MENSAJES_HISTORIAL:
            del self.historial[:2]

        mensajes = list(self.historial)
        extra = {}
        if self.agenda is not None:
            from app.tools.agenda import DEFINICIONES
            extra["tools"] = DEFINICIONES
        try:
            for _ in range(MAX_PASOS):
                respuesta = self.client.messages.create(
                    model=self.modelo, max_tokens=800, system=self._system(),
                    messages=mensajes, **extra)
                if respuesta.stop_reason != "tool_use":
                    texto = "".join(b.text for b in respuesta.content if b.type == "text").strip()
                    break
                mensajes.append({"role": "assistant", "content": respuesta.content})
                mensajes.append({"role": "user", "content": self._ejecutar_herramientas(respuesta)})
            else:
                texto = ""   # se agotaron las vueltas sin respuesta final
        except anthropic.APIError:
            self.historial.pop()  # no dejar un mensaje del usuario sin respuesta
            raise

        texto = texto or RESPUESTA_DE_RESPALDO
        self.historial.append({"role": "assistant", "content": texto})
        return texto

    def _ejecutar_herramientas(self, respuesta) -> list[dict]:
        from app.tools.agenda import ejecutar
        resultados = []
        for bloque in respuesta.content:
            if bloque.type != "tool_use":
                continue
            resultado = ejecutar(self.agenda, self.telefono, bloque.name, dict(bloque.input))
            if self.al_usar_herramienta:
                self.al_usar_herramienta(bloque.name, dict(bloque.input), resultado)
            resultados.append({"type": "tool_result", "tool_use_id": bloque.id,
                               "content": json.dumps(resultado, ensure_ascii=False)})
        return resultados

    def reiniciar(self) -> None:
        self.historial.clear()
