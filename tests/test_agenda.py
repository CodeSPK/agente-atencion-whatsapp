"""Tests de la agenda (Fase 2a.1). Se ejecutan con: pytest -v

Todas las pruebas usan una base de datos en memoria y un reloj fijo, así
los resultados no dependen del día en que se ejecuten.

Calendario usado en las pruebas (diciembre 2026):
    lun 07 (hoy, 10:30) · mar 08 · mié 09 · jue 10 · vie 11 · sáb 12 · dom 13
"""
import sqlite3
from datetime import date, datetime

import pytest

from app.agenda import Agenda, conectar
from app.agenda.servicio import (
    ANTICIPACION_INSUFICIENTE, BLOQUEADO, FUERA_DE_HORARIO, OCUPADO,
)

AHORA = datetime(2026, 12, 7, 10, 30)          # lunes 7 de diciembre, 10:30
MIERCOLES = date(2026, 12, 9)


def en(dia: date, hora: str) -> datetime:
    """Atajo: en(MIERCOLES, '10:00') -> datetime(2026, 12, 9, 10, 0)."""
    return datetime.combine(dia, datetime.strptime(hora, "%H:%M").time())


@pytest.fixture
def agenda():
    """Agenda nueva en memoria con el horario de la consulta de ejemplo."""
    ag = Agenda(conectar(":memory:"), prefijo_codigo="EQ", reloj=lambda: AHORA)
    for dia in range(5):                                    # lunes a viernes
        ag.configurar_horario(dia, [("09:00", "13:00"), ("15:00", "19:00")])
    ag.configurar_horario(5, [("09:00", "13:00")])          # sábado
    return ag


def reservar(ag: Agenda, inicio: datetime, **extra):
    datos = dict(nombre="Ana Pérez", telefono="+593990000001",
                 servicio="Psicoterapia individual para adultos", modalidad="Presencial")
    datos.update(extra)
    return ag.reservar(inicio=inicio, **datos)


# ---------------------------------------------------------------- disponibilidad
def test_turnos_de_un_dia_laboral(agenda):
    horas = [t.strftime("%H:%M") for t in agenda.turnos_disponibles(MIERCOLES)]
    assert horas == ["09:00", "10:00", "11:00", "12:00", "15:00", "16:00", "17:00", "18:00"]


def test_sabado_solo_manana(agenda):
    horas = [t.strftime("%H:%M") for t in agenda.turnos_disponibles(date(2026, 12, 12))]
    assert horas == ["09:00", "10:00", "11:00", "12:00"]


def test_domingo_sin_turnos(agenda):
    assert agenda.turnos_disponibles(date(2026, 12, 13)) == []


def test_anticipacion_minima_24_horas(agenda):
    # Ahora es lunes 10:30 -> lo primero reservable es martes 10:30 en adelante.
    assert agenda.turnos_disponibles(date(2026, 12, 7)) == []          # hoy: nada
    martes = [t.strftime("%H:%M") for t in agenda.turnos_disponibles(date(2026, 12, 8))]
    assert martes[0] == "11:00"
    assert "09:00" not in martes and "10:00" not in martes


# ---------------------------------------------------------------- reservas
def test_reserva_exitosa(agenda):
    r = reservar(agenda, en(MIERCOLES, "10:00"))
    assert r.ok and r.codigo == "EQ-0001" and r.estado == "Confirmada"
    assert en(MIERCOLES, "10:00") not in agenda.turnos_disponibles(MIERCOLES)


def test_no_permite_doble_reserva(agenda):
    assert reservar(agenda, en(MIERCOLES, "10:00")).ok
    segunda = reservar(agenda, en(MIERCOLES, "10:00"), nombre="Luis Mora", telefono="+593990000002")
    assert not segunda.ok and segunda.motivo == OCUPADO


def test_indice_unico_de_la_bd_bloquea_duplicados(agenda):
    """Aunque el código fallara, la base de datos rechaza dos citas activas a la misma hora."""
    sql = ("INSERT INTO citas (nombre, telefono, servicio, modalidad, inicio, fin, estado, "
           "creado_en, actualizado_en) VALUES ('X', '1', 'S', 'Virtual', "
           "'2026-12-09 10:00', '2026-12-09 11:00', 'Confirmada', 'x', 'x')")
    agenda.conn.execute(sql)
    with pytest.raises(sqlite3.IntegrityError):
        agenda.conn.execute(sql)


def test_cita_cancelada_libera_el_turno(agenda):
    reservar(agenda, en(MIERCOLES, "10:00"))
    agenda.conn.execute("UPDATE citas SET estado = 'Cancelada'")
    assert en(MIERCOLES, "10:00") in agenda.turnos_disponibles(MIERCOLES)
    assert reservar(agenda, en(MIERCOLES, "10:00"), nombre="Luis Mora").ok


def test_reserva_fuera_de_horario(agenda):
    assert reservar(agenda, en(MIERCOLES, "14:00")).motivo == FUERA_DE_HORARIO   # almuerzo
    assert reservar(agenda, en(MIERCOLES, "09:30")).motivo == FUERA_DE_HORARIO   # no es inicio de turno
    assert reservar(agenda, en(date(2026, 12, 13), "10:00")).motivo == FUERA_DE_HORARIO  # domingo


def test_reserva_sin_anticipacion(agenda):
    r = reservar(agenda, en(date(2026, 12, 8), "09:00"))   # martes 9:00 = faltan 22.5 h
    assert not r.ok and r.motivo == ANTICIPACION_INSUFICIENTE


def test_menor_de_edad_queda_pendiente(agenda):
    r = reservar(agenda, en(MIERCOLES, "16:00"), es_menor=True)
    assert r.ok and r.estado == "Pendiente"


def test_modalidad_invalida(agenda):
    with pytest.raises(ValueError):
        reservar(agenda, en(MIERCOLES, "10:00"), modalidad="Telepatía")


# ---------------------------------------------------------------- bloqueos
def test_bloqueo_personal(agenda):
    agenda.agregar_bloqueo(en(MIERCOLES, "15:00"), en(MIERCOLES, "17:00"), "personal", "Médico")
    horas = [t.strftime("%H:%M") for t in agenda.turnos_disponibles(MIERCOLES)]
    assert "15:00" not in horas and "16:00" not in horas and "17:00" in horas
    assert reservar(agenda, en(MIERCOLES, "15:00")).motivo == BLOQUEADO


def test_vacaciones_de_varios_dias(agenda):
    agenda.agregar_bloqueo(datetime(2026, 12, 10, 0, 0), datetime(2026, 12, 12, 0, 0), "vacaciones")
    assert agenda.turnos_disponibles(date(2026, 12, 10)) == []     # jueves
    assert agenda.turnos_disponibles(date(2026, 12, 11)) == []     # viernes
    assert agenda.turnos_disponibles(date(2026, 12, 12)) != []     # sábado vuelve a atender


def test_bloqueo_tipo_invalido(agenda):
    with pytest.raises(ValueError):
        agenda.agregar_bloqueo(en(MIERCOLES, "15:00"), en(MIERCOLES, "16:00"), "siesta")


# ---------------------------------------------------------------- horarios e historial
def test_horario_invalido(agenda):
    with pytest.raises(ValueError):
        agenda.configurar_horario(0, [("13:00", "09:00")])


def test_cambiar_horario_de_un_dia(agenda):
    agenda.configurar_horario(2, [("10:00", "12:00")])     # miércoles más corto
    horas = [t.strftime("%H:%M") for t in agenda.turnos_disponibles(MIERCOLES)]
    assert horas == ["10:00", "11:00"]


def test_historial_registra_la_creacion(agenda):
    reservar(agenda, en(MIERCOLES, "10:00"))
    eventos = agenda.conn.execute("SELECT accion, actor FROM cita_eventos").fetchall()
    assert [(e["accion"], e["actor"]) for e in eventos] == [("creada", "paciente")]


def test_carrera_entre_dos_pacientes(agenda, monkeypatch):
    """Simula que dos pacientes pasan la verificación al mismo tiempo: el segundo
    INSERT choca con el índice único y la reserva responde 'ocupado' sin duplicar."""
    assert reservar(agenda, en(MIERCOLES, "10:00")).ok
    monkeypatch.setattr(agenda, "motivo_no_disponible", lambda inicio: None)  # salta la verificación
    r = reservar(agenda, en(MIERCOLES, "10:00"), nombre="Luis Mora", telefono="+593990000002")
    assert not r.ok and r.motivo == OCUPADO
    total = agenda.conn.execute("SELECT COUNT(*) FROM citas").fetchone()[0]
    assert total == 1
