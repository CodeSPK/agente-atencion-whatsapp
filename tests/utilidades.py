"""Datos y atajos comunes para los tests."""
from datetime import date, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agenda.modelos import Cita

AHORA = datetime(2026, 12, 7, 10, 30)        # lunes 7 de diciembre, 10:30
MARTES = date(2026, 12, 8)
MIERCOLES = date(2026, 12, 9)
JUEVES = date(2026, 12, 10)
INDIVIDUAL, PAREJA, EXTENDIDA = 1, 2, 3
TEL_ANA = "+593990000001"
TEL_LUIS = "+593990000002"


def en(dia: date, hora: str) -> datetime:
    """Atajo: en(MIERCOLES, '10:00') -> datetime(2026, 12, 9, 10, 0)."""
    return datetime.combine(dia, datetime.strptime(hora, "%H:%M").time())


def horas(turnos: list[datetime]) -> list[str]:
    return [t.strftime("%H:%M") for t in turnos]


def reservar(ag, inicio: datetime, **extra):
    datos = dict(nombre="Ana Pérez", telefono=TEL_ANA, servicio_id=INDIVIDUAL,
                 modalidad="Presencial")
    datos.update(extra)
    return ag.reservar(inicio=inicio, **datos)


def cita_en_bd(ag, codigo: str) -> Cita:
    with Session(ag.motor, expire_on_commit=False) as s:
        return s.scalar(select(Cita).where(Cita.codigo == codigo))
