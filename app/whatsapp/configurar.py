"""Guarda las credenciales de WhatsApp en .env sin mostrarlas en pantalla.

Uso:  python -m app.whatsapp.configurar
- El token y el App Secret se escriben ocultos (getpass): no quedan en el historial.
- El verify token se genera al azar; se muestra una vez para pegarlo en Meta.
- Si una variable ya existe en .env, se reemplaza; el resto del archivo no se toca.
"""
import getpass
import re
import secrets
import sys
from pathlib import Path

SEP = "=" * 60
ENV = Path(".env")


def revisar_token(token: str) -> str | None:
    """Detecta los errores típicos al pegar un campo que no se ve en pantalla."""
    if not token.startswith("EAA") or len(token) < 50:
        return "Ese no parece un token de Meta (debe empezar con EAA)."
    if token.count("EAA") > 1:
        return "El token parece pegado dos veces (aparece 'EAA' más de una vez)."
    if not token.isalnum():
        return "El token tiene espacios u otros caracteres extra."
    return None


def guardar(valores: dict[str, str]) -> None:
    lineas = ENV.read_text(encoding="utf-8").splitlines() if ENV.exists() else []
    pendientes = dict(valores)
    for i, linea in enumerate(lineas):
        clave = linea.split("=", 1)[0].strip()
        if clave in pendientes:
            lineas[i] = f"{clave}={pendientes.pop(clave)}"
    lineas += [f"{c}={v}" for c, v in pendientes.items()]
    ENV.write_text("\n".join(lineas) + "\n", encoding="utf-8")


def main() -> None:
    if not ENV.exists():
        sys.exit(" ❌ No encuentro .env. Ejecuta este comando en la carpeta del proyecto.")
    print(f"\n{SEP}\n 📱 CONFIGURAR WHATSAPP (los valores secretos no se ven al escribir)\n{SEP}")
    phone_id = input(" Phone Number ID (solo números): ").strip()
    if not re.fullmatch(r"\d{10,20}", phone_id):
        sys.exit(" ❌ El Phone Number ID debe tener solo números.")
    token = getpass.getpass(" Token de acceso (empieza con EAA, pégalo UNA sola vez): ").strip()
    error = revisar_token(token)
    if error:
        sys.exit(f" ❌ {error} No se guardó nada.")
    secreto = getpass.getpass(" Clave secreta de la app (App Secret): ").strip()
    if not re.fullmatch(r"[0-9a-f]{32}", secreto):
        sys.exit(" ❌ La clave secreta tiene 32 caracteres (0-9, a-f). No se guardó nada.")
    verify = secrets.token_urlsafe(24)
    guardar({"WHATSAPP_PHONE_NUMBER_ID": phone_id, "WHATSAPP_TOKEN": token,
             "WHATSAPP_APP_SECRET": secreto, "WHATSAPP_VERIFY_TOKEN": verify})
    print(f" ✅ Credenciales guardadas en .env")
    print(f"\n 🔑 Identificador de verificación para pegar en Meta (Webhook → Verify token):")
    print(f"    {verify}\n{SEP}")


if __name__ == "__main__":
    main()
