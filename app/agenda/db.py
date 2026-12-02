"""Conexión y esquema de la base de datos de la agenda (SQLite).

Convención de fechas: todas las fechas y horas se guardan como texto
'YYYY-MM-DD HH:MM' en hora local de America/Guayaquil (Ecuador no tiene
horario de verano, así que no hay horas ambiguas). Este formato se ordena
correctamente como texto, lo que permite comparar fechas directamente en SQL.
"""
import sqlite3
from pathlib import Path

ESQUEMA = """
CREATE TABLE IF NOT EXISTS horarios_laborales (
    id           INTEGER PRIMARY KEY,
    dia_semana   INTEGER NOT NULL CHECK (dia_semana BETWEEN 0 AND 6),  -- 0 = lunes
    hora_inicio  TEXT    NOT NULL,                                     -- 'HH:MM'
    hora_fin     TEXT    NOT NULL,
    CHECK (hora_inicio < hora_fin)
);

CREATE TABLE IF NOT EXISTS bloqueos (
    id         INTEGER PRIMARY KEY,
    inicio     TEXT NOT NULL,
    fin        TEXT NOT NULL,
    tipo       TEXT NOT NULL CHECK (tipo IN ('personal', 'vacaciones', 'feriado')),
    motivo     TEXT,
    origen     TEXT NOT NULL DEFAULT 'manual' CHECK (origen IN ('manual', 'google')),
    creado_en  TEXT NOT NULL,
    CHECK (inicio < fin)
);

CREATE TABLE IF NOT EXISTS citas (
    id               INTEGER PRIMARY KEY,
    codigo           TEXT UNIQUE,
    nombre           TEXT    NOT NULL,
    telefono         TEXT    NOT NULL,
    servicio         TEXT    NOT NULL,
    modalidad        TEXT    NOT NULL CHECK (modalidad IN ('Presencial', 'Virtual')),
    inicio           TEXT    NOT NULL,
    fin              TEXT    NOT NULL,
    estado           TEXT    NOT NULL
                     CHECK (estado IN ('Pendiente', 'Confirmada', 'Reprogramada', 'Cancelada')),
    es_menor         INTEGER NOT NULL DEFAULT 0,
    google_event_id  TEXT,
    creado_en        TEXT    NOT NULL,
    actualizado_en   TEXT    NOT NULL
);

-- Regla anti doble reserva: no puede haber dos citas ACTIVAS con la misma
-- hora de inicio. Las canceladas no cuentan, así su turno vuelve a quedar libre.
-- La garantiza la base de datos, aunque el código tuviera un error.
CREATE UNIQUE INDEX IF NOT EXISTS ux_citas_inicio_activas
    ON citas (inicio) WHERE estado <> 'Cancelada';

-- Historial de cambios: cada creación, reprogramación o cancelación deja un registro.
CREATE TABLE IF NOT EXISTS cita_eventos (
    id       INTEGER PRIMARY KEY,
    cita_id  INTEGER NOT NULL REFERENCES citas (id),
    accion   TEXT    NOT NULL
             CHECK (accion IN ('creada', 'reprogramada', 'cancelada', 'modificada')),
    antes    TEXT,
    despues  TEXT,
    actor    TEXT    NOT NULL CHECK (actor IN ('paciente', 'profesional', 'sistema')),
    fecha    TEXT    NOT NULL
);
"""


def conectar(ruta: str = "data/agenda.db") -> sqlite3.Connection:
    """Abre (o crea) la base de datos y asegura que el esquema exista.

    Usa ruta=':memory:' para una base temporal en memoria (tests).
    """
    if ruta != ":memory:":
        Path(ruta).parent.mkdir(parents=True, exist_ok=True)  # crea data/ si no existe
    conn = sqlite3.connect(ruta)
    conn.row_factory = sqlite3.Row          # filas accesibles por nombre de columna
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(ESQUEMA)
    return conn
