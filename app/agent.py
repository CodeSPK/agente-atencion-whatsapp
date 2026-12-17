"""Núcleo del agente: historial de la conversación, llamadas a Claude y herramientas.

Ciclo de una respuesta con herramientas (tool calling):
    1. Se envía a Claude el historial + las herramientas disponibles.
    2. Si Claude responde stop_reason='tool_use', el código ejecuta esas herramientas
       contra la agenda y le devuelve los resultados.
    3. Se repite hasta que Claude responde con texto (máximo MAX_PASOS vueltas).

El historial se guarda por TURNOS (mensaje del paciente + herramientas usadas +
respuesta del agente), así el agente recuerda qué consultó antes y no vuelve a verificar
lo mismo ni "se corrige". Se recorta por turnos completos para no romper los pares
tool_use/tool_result. Los bloques de razonamiento interno ('thinking') no se
guardan: van firmados para un system prompt exacto y el contexto cambia entre turnos.
"""
import json
import logging
import os
from datetime import datetime
from typing import Callable

import anthropic

from app.fechas import fecha_larga
from app.prompts import construir_system_prompt

log = logging.getLogger("agente")
MODELO_POR_DEFECTO = "claude-haiku-5-5"
MAX_TURNOS_HISTORIAL = 10       # limita costo y tamaño del contexto
MAX_PASOS = 6                   # vueltas máximas de herramientas por mensaje
MAX_TOKENS = 2000               # incluye el razonamiento interno del modelo: 800 se quedaba corto
RESPUESTA_DE_RESPALDO = ("Disculpa, tuve un problema al procesar tu solicitud. "
                         "¿Podrías intentarlo de nuevo en un momento?")


class Agente:
    def __init__(self, config: dict, client: anthropic.Anthropic | None = None,
                 agenda=None, telefono: str | None = None,
                 al_usar_herramienta: Callable[[str, dict, dict], None] | None = None):
        """agenda + telefono: el agente puede agendar. Sin agenda: modo solo informativo."""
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
        self._turnos: list[list[dict]] = []

    @property
    def historial(self) -> list[dict]:
        """Todos los mensajes guardados, en orden (para la API y los tests)."""
        return [m for turno in self._turnos for m in turno]

    def _system(self) -> str:
        if self.agenda is None:
            return self.system_prompt
        ahora: datetime = self.agenda.reloj()
        contexto = (self.system_prompt + "\n\n## CONTEXTO ACTUAL\n"
                    f"- Fecha actual: {fecha_larga(ahora)} ({ahora:%Y-%m-%d}), hora {ahora:%H:%M} (Ecuador).")
        from app.recordatorios import recordatorios_recientes
        avisos = recordatorios_recientes(self.agenda.motor, self.telefono, ahora)
        if avisos:
            lista = "; ".join(f"{a['codigo']} ({a['cuando']})" for a in avisos)
            contexto += (f"\n- Recordatorios enviados a este paciente en las últimas 48 h: {lista}. "
                         "Si responde 'Confirmo mi asistencia', usa confirmar_asistencia con ese "
                         "código. Si dice 'Quiero reprogramar', ayúdalo a elegir un nuevo horario.")
        return contexto

    def responder(self, mensaje_usuario: str) -> str:
        turno = [{"role": "user", "content": mensaje_usuario}]
        mensajes = self.historial + turno
        # El contexto (con la hora actual) se calcula UNA vez por mensaje. Si cambiara
        # entre vueltas del ciclo de herramientas, la API rechaza los bloques de
        # razonamiento firmados ('thinking'), porque quedan atados al system prompt exacto.
        system = self._system()
        extra = {}
        if self.agenda is not None:
            from app.tools.agenda import DEFINICIONES
            extra["tools"] = DEFINICIONES

        texto = ""
        for _ in range(MAX_PASOS):
            respuesta = self.client.messages.create(   # si falla, el turno no se guarda
                model=self.modelo, max_tokens=MAX_TOKENS, system=system,
                messages=mensajes, **extra)
            if respuesta.stop_reason == "max_tokens":
                log.warning("Respuesta cortada por max_tokens (%s)", MAX_TOKENS)
            if respuesta.stop_reason != "tool_use":
                texto = "".join(b.text for b in respuesta.content if b.type == "text").strip()
                break
            resultados = {"role": "user", "content": self._ejecutar_herramientas(respuesta)}
            # A la API, dentro de este turno, se le devuelve todo (incluido el razonamiento);
            # en el historial se guarda sin razonamiento.
            mensajes += [{"role": "assistant", "content": respuesta.content}, resultados]
            turno += [{"role": "assistant", "content": _sin_razonamiento(respuesta.content)},
                      resultados]

        texto = texto or RESPUESTA_DE_RESPALDO
        turno.append({"role": "assistant", "content": texto})
        self._turnos.append(turno)
        del self._turnos[:-MAX_TURNOS_HISTORIAL]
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
        self._turnos.clear()


def _sin_razonamiento(bloques) -> list[dict]:
    """Copia de los bloques sin 'thinking': solo texto y llamadas a herramientas."""
    limpios = []
    for b in bloques:
        if b.type == "text" and b.text:
            limpios.append({"type": "text", "text": b.text})
        elif b.type == "tool_use":
            limpios.append({"type": "tool_use", "id": b.id, "name": b.name, "input": dict(b.input)})
    return limpios
