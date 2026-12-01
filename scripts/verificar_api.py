"""Verifica que la API key de Anthropic funciona (llamada mínima, costo ~0)."""
import os
import sys

import anthropic
from dotenv import load_dotenv

SEP = "=" * 55
MODELO = "claude-haiku-5-5"  # el modelo más económico, suficiente para la prueba

print(f"\n{SEP}\n 🔌 VERIFICACIÓN DE CONEXIÓN CON ANTHROPIC\n{SEP}")

load_dotenv()  # lee .env de la carpeta actual
key = os.getenv("ANTHROPIC_API_KEY")

if not key:
    sys.exit(" ❌ No se encontró ANTHROPIC_API_KEY en .env")
print(f" ✅ Key cargada: {key[:10]}...{key[-4:]} ({len(key)} caracteres)")

try:
    client = anthropic.Anthropic(api_key=key)
    resp = client.messages.create(
        model=MODELO,
        max_tokens=30,
        messages=[{"role": "user", "content": "Responde solo: Conexión exitosa"}],
    )
    print(f" ✅ Respuesta de {MODELO}: {resp.content[0].text}")
    print(f" 📊 Tokens usados: entrada={resp.usage.input_tokens}, salida={resp.usage.output_tokens}")
    print(f"{SEP}\n 🎉 TODO LISTO PARA LA FASE 1C\n{SEP}")
except anthropic.AuthenticationError:
    print(" ❌ Key inválida o revocada. Crea una nueva en la consola.")
except anthropic.PermissionDeniedError:
    print(" ❌ La key no tiene permisos. Revisa la consola de Anthropic.")
except anthropic.BadRequestError as e:
    print(f" ❌ Solicitud rechazada (¿saldo insuficiente?): {e.message}")
except anthropic.NotFoundError:
    print(f" ❌ Modelo '{MODELO}' no encontrado.")
except anthropic.APIConnectionError:
    print(" ❌ Sin conexión a internet o bloqueada por firewall.")