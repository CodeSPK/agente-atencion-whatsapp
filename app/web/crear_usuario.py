"""Crea un usuario para el panel web.

Uso:  python -m app.web.crear_usuario
La contraseña se escribe sin mostrarse en pantalla y se guarda solo como hash argon2.
"""
import getpass
import sys

from dotenv import load_dotenv

from app.agenda import crear_motor
from app.web.seguridad import LONGITUD_MINIMA_CLAVE, crear_usuario

SEP = "=" * 55


def main() -> None:
    load_dotenv()
    print(f"\n{SEP}\n 👤 CREAR USUARIO DEL PANEL\n{SEP}")
    usuario = input(" Usuario (sin espacios, ej. mandrade): ").strip()
    nombre = input(" Nombre para mostrar (ej. María): ").strip()
    clave = getpass.getpass(f" Contraseña (mínimo {LONGITUD_MINIMA_CLAVE} caracteres, no se ve al escribir): ")
    if clave != getpass.getpass(" Repite la contraseña: "):
        sys.exit(" ❌ Las contraseñas no coinciden. No se creó el usuario.")
    try:
        crear_usuario(crear_motor(), usuario, nombre, clave)
    except ValueError as e:
        sys.exit(f" ❌ {e}")
    print(f" ✅ Usuario '{usuario.lower()}' creado.\n{SEP}")


if __name__ == "__main__":
    main()
