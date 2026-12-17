"""Chat por consola para probar al agente sin WhatsApp.

Uso:
    python -m app.cli                          # simula el WhatsApp +593990000999
    python -m app.cli --telefono 0991234567    # simula otro número
    python -m app.cli --sin-agenda             # modo solo informativo (Fase 1)

Las citas se guardan en la misma base de datos que usa el panel (data/agenda.db):
lo que el agente agende aquí aparece en http://localhost:8000.
"""
import argparse
import json
import sys

import anthropic
from dotenv import load_dotenv

from app.agent import Agente
from app.config import cargar_config

SEP = "=" * 60


def mostrar_herramienta(nombre: str, datos: dict, resultado: dict) -> None:
    """Muestra en gris qué herramienta usó el agente (útil para aprender y depurar)."""
    estado = "✅" if resultado.get("ok") else "⚠️"
    entrada = json.dumps(datos, ensure_ascii=False)
    salida = json.dumps(resultado, ensure_ascii=False)
    if len(salida) > 220:
        salida = salida[:220] + "…"
    print(f"\033[90m   🔧 {nombre}({entrada})\n   {estado} {salida}\033[0m")


def main() -> None:
    parser = argparse.ArgumentParser(description="Chat de prueba con el agente")
    parser.add_argument("--telefono", default="+593990000999",
                        help="Número de WhatsApp simulado del paciente")
    parser.add_argument("--sin-agenda", action="store_true",
                        help="Modo informativo, sin acceso a la agenda")
    args = parser.parse_args()

    load_dotenv()
    try:
        config = cargar_config()
    except (FileNotFoundError, ValueError) as e:
        sys.exit(f" ❌ {e}")

    agenda, telefono = None, None
    if not args.sin_agenda:
        from app.agenda import Agenda, crear_motor
        from app.agenda.telefonos import normalizar_telefono
        try:
            telefono = normalizar_telefono(args.telefono)
        except ValueError as e:
            sys.exit(f" ❌ {e}")
        agenda = Agenda(crear_motor())
        if not agenda.listar_servicios():
            sys.exit(" ❌ La agenda no tiene servicios. Ejecuta primero: python -m app.web.datos_demo")

    agente = Agente(config, agenda=agenda, telefono=telefono,
                    al_usar_herramienta=mostrar_herramienta)
    nombre = config["agente"]["nombre"]

    print(f"\n{SEP}")
    print(f" 🤖 {nombre} — {config['negocio']['nombre']}")
    print(f" 🧠 Modelo: {agente.modelo}")
    if agenda is not None:
        print(f" 📱 WhatsApp simulado: {telefono} | 🗓️ Agenda: data/agenda.db")
    else:
        print(" ℹ️  Modo informativo (sin agenda)")
    print(" 💡 'salir' para terminar · 'reiniciar' para borrar el historial")
    print(SEP)

    while True:
        try:
            texto = input("\n👤 Tú: ").strip()
        except (KeyboardInterrupt, EOFError):
            break
        if not texto:
            continue
        if texto.lower() == "salir":
            break
        if texto.lower() == "reiniciar":
            agente.reiniciar()
            print(" 🔄 Historial borrado")
            continue
        try:
            respuesta = agente.responder(texto)
            print(f"\n🤖 {nombre}: {respuesta}")
        except anthropic.APIError as e:
            print(f" ❌ Error de la API: {e}")

    print(f"\n{SEP}\n 👋 Conversación terminada\n{SEP}")


if __name__ == "__main__":
    main()
