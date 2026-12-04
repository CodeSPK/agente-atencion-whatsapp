"""Seguridad del panel: contraseñas, usuarios, límite de intentos y protección CSRF.

Decisiones:
- Contraseñas con argon2 (algoritmo recomendado por OWASP). Nunca se guardan en texto.
- Tras 5 intentos fallidos, el usuario queda bloqueado 15 minutos (frena ataques
  de fuerza bruta). El contador vive en memoria: se reinicia si el servidor se reinicia,
  lo cual es aceptable para un solo servidor; con varios habría que usar Redis.
- Cada formulario lleva un token CSRF guardado en la sesión: evita que otra página
  web envíe formularios al panel aprovechando la sesión abierta de la psicóloga.
"""
import secrets
import time
from collections import defaultdict, deque
from datetime import datetime

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from app.agenda.modelos import Usuario

_hasher = PasswordHasher()
LONGITUD_MINIMA_CLAVE = 10

# Hash de una clave cualquiera: se verifica contra él cuando el usuario NO existe,
# para que la respuesta tarde lo mismo y no revele qué usuarios existen.
_HASH_SEÑUELO = _hasher.hash("clave-que-nadie-usa-123")


def hashear_clave(clave: str) -> str:
    return _hasher.hash(clave)


def crear_usuario(motor: Engine, usuario: str, nombre: str, clave: str) -> int:
    if len(clave) < LONGITUD_MINIMA_CLAVE:
        raise ValueError(f"La contraseña debe tener al menos {LONGITUD_MINIMA_CLAVE} caracteres")
    with Session(motor) as s, s.begin():
        if s.scalar(select(Usuario).where(Usuario.usuario == usuario.strip().lower())):
            raise ValueError(f"El usuario '{usuario}' ya existe")
        nuevo = Usuario(usuario=usuario.strip().lower(), nombre=nombre.strip(),
                        hash_clave=hashear_clave(clave), creado_en=datetime.now())
        s.add(nuevo)
        s.flush()
        return nuevo.id


def autenticar(motor: Engine, usuario: str, clave: str) -> dict | None:
    """Devuelve {'id', 'usuario', 'nombre'} si las credenciales son correctas; si no, None."""
    with Session(motor) as s, s.begin():
        u = s.scalar(select(Usuario).where(Usuario.usuario == usuario.strip().lower(),
                                           Usuario.activo.is_(True)))
        try:
            _hasher.verify(u.hash_clave if u else _HASH_SEÑUELO, clave)
        except (VerificationError, InvalidHashError):
            return None
        if u is None:
            return None
        u.ultimo_acceso = datetime.now()
        return {"id": u.id, "usuario": u.usuario, "nombre": u.nombre}


class LimitadorIntentos:
    """Bloquea temporalmente una clave (usuario o IP) tras demasiados fallos."""

    def __init__(self, maximo: int = 5, ventana_seg: int = 15 * 60):
        self.maximo = maximo
        self.ventana = ventana_seg
        self._fallos: dict[str, deque] = defaultdict(deque)

    def _limpiar(self, clave: str, ahora: float) -> deque:
        fallos = self._fallos[clave]
        while fallos and ahora - fallos[0] > self.ventana:
            fallos.popleft()
        return fallos

    def bloqueado(self, clave: str) -> bool:
        return len(self._limpiar(clave, time.monotonic())) >= self.maximo

    def registrar_fallo(self, clave: str) -> None:
        self._limpiar(clave, time.monotonic()).append(time.monotonic())

    def reiniciar(self, clave: str) -> None:
        self._fallos.pop(clave, None)


def token_csrf(sesion: dict) -> str:
    """Devuelve el token CSRF de la sesión (lo crea si no existe)."""
    if "csrf" not in sesion:
        sesion["csrf"] = secrets.token_urlsafe(32)
    return sesion["csrf"]


def csrf_valido(sesion: dict, token: str | None) -> bool:
    esperado = sesion.get("csrf")
    return bool(esperado and token and secrets.compare_digest(esperado, token))
