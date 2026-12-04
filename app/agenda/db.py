"""Conexión a la base de datos.

Desarrollo:  sqlite:///data/agenda.db            (archivo local, ignorado por Git)
Producción:  postgresql+psycopg://usuario:clave@host/agenda   (vía variable DATABASE_URL)
Tests:       sqlite en memoria (ver crear_motor_memoria)
"""
import os
from pathlib import Path

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.pool import StaticPool

from app.agenda.modelos import Base

URL_POR_DEFECTO = "sqlite:///data/agenda.db"


def _activar_claves_foraneas_sqlite(motor: Engine) -> None:
    """SQLite no valida claves foráneas salvo que se active en cada conexión."""
    if motor.dialect.name == "sqlite":
        @event.listens_for(motor, "connect")
        def _fk(conexion, _):
            conexion.execute("PRAGMA foreign_keys = ON")


def crear_motor(url: str | None = None) -> Engine:
    """Crea el motor de base de datos y las tablas que falten."""
    url = url or os.getenv("DATABASE_URL", URL_POR_DEFECTO)
    if url.startswith("sqlite:///") and ":memory:" not in url:
        Path(url.removeprefix("sqlite:///")).parent.mkdir(parents=True, exist_ok=True)
    motor = create_engine(url)
    _activar_claves_foraneas_sqlite(motor)
    Base.metadata.create_all(motor)
    return motor


def crear_motor_memoria() -> Engine:
    """Base de datos temporal en memoria para los tests (se borra al terminar)."""
    motor = create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    _activar_claves_foraneas_sqlite(motor)
    Base.metadata.create_all(motor)
    return motor
