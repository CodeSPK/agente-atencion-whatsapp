"""Chat por consola para probar el agente sin WhatsApp."""
import sys

import anthropic
from dotenv import load_dotenv

from app.agent import Agente
from app.config import cargar_config

SEP = "=" * 55


def main() -> None:
    load_dotenv()
    try:
        config = cargar_config()
    except (FileNotFoundError, ValueError) as e:
        sys.exit(f" ❌ {e}")

    agente = Agente(config)
    nombre = config["agente"]["nombre"]

    print(f"\n{SEP}")
    print(f" 🤖 {nombre} — {config['negocio']['nombre']}")
    print(f" 📄 Config: {config['_archivo']} | 🧠 Modelo: {agente.modelo}")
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
            print(f"\n🤖 {nombre}: {agente.responder(texto)}")
        except anthropic.APIError as e:
            print(f" ❌ Error de la API: {e}")

    print(f"\n{SEP}\n 👋 Conversación terminada\n{SEP}")


if __name__ == "__main__":
    main()