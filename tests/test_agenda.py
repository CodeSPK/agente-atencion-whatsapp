"""Tests base de la agenda: disponibilidad, reservas, bloqueos y horarios.

Se ejecutan con: pytest -v   (BD en memoria y reloj fijo: ver conftest.py)
"""
from datetime import date, datetime

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.agenda.modelos import Cita, CitaBloque
from app.agenda.servicio import (
    ANTICIPACION_INSUFICIENTE, BLOQUEADO, FUERA_DE_HORARIO, OCUPADO,
)
from tests.utilidades import INDIVIDUAL, MIERCOLES, TEL_LUIS, en, horas, reservar


# ---------------------------------------------------------------- disponibilidad
def test_turnos_de_un_dia_laboral(agenda):
    assert horas(agenda.turnos_disponibles(MIERCOLES, INDIVIDUAL)) == [
        "09:00", "10:00", "11:00", "12:00", "15:00", "16:00", "17:00", "18:00"]


def test_sabado_solo_manana(agenda):
    assert horas(agenda.turnos_disponibles(date(2026, 12, 12), INDIVIDUAL)) == [
        "09:00", "10:00", "11:00", "12:00"]


def test_domingo_sin_turnos(agenda):
    assert agenda.turnos_disponibles(date(2026, 12, 13), INDIVIDUAL) == []


def test_anticipacion_minima_24_horas(agenda):
    # Ahora es lunes 10:30 -> lo primero reservable es martes 10:30 en adelante.
    assert agenda.turnos_disponibles(date(2026, 12, 7), INDIVIDUAL) == []
    martes = horas(agenda.turnos_disponibles(date(2026, 12, 8), INDIVIDUAL))
    assert martes[0] == "11:00" and "10:00" not in martes


# ---------------------------------------------------------------- reservas
def test_reserva_exitosa(agenda):
    r = reservar(agenda, en(MIERCOLES, "10:00"))
    assert r.ok and r.codigo == "EQ-0001" and r.estado == "Confirmada"
    assert en(MIERCOLES, "10:00") not in agenda.turnos_disponibles(MIERCOLES, INDIVIDUAL)


def test_no_permite_doble_reserva(agenda):
    assert reservar(agenda, en(MIERCOLES, "10:00")).ok
    segunda = reservar(agenda, en(MIERCOLES, "10:00"), nombre="Luis Mora", telefono=TEL_LUIS)
    assert not segunda.ok and segunda.motivo == OCUPADO


def test_la_bd_rechaza_bloques_duplicados(agenda):
    """Aunque el código fallara, la BD no permite dos citas en el mismo bloque."""
    reservar(agenda, en(MIERCOLES, "10:00"))
    with Session(agenda.motor) as s:
        s.add(CitaBloque(cita_id=1, inicio=en(MIERCOLES, "10:00")))
        with pytest.raises(IntegrityError):
            s.flush()


def test_cita_cancelada_libera_el_turno(agenda):
    codigo = reservar(agenda, en(MIERCOLES, "10:00")).codigo
    agenda.cancelar(codigo, actor="profesional")
    assert en(MIERCOLES, "10:00") in agenda.turnos_disponibles(MIERCOLES, INDIVIDUAL)
    assert reservar(agenda, en(MIERCOLES, "10:00"), nombre="Luis Mora").ok


def test_reserva_fuera_de_horario(agenda):
    assert reservar(agenda, en(MIERCOLES, "14:00")).motivo == FUERA_DE_HORARIO   # almuerzo
    assert reservar(agenda, en(MIERCOLES, "09:30")).motivo == FUERA_DE_HORARIO   # no es inicio ofrecido
    assert reservar(agenda, en(date(2026, 12, 13), "10:00")).motivo == FUERA_DE_HORARIO  # domingo


def test_reserva_sin_anticipacion(agenda):
    r = reservar(agenda, en(date(2026, 12, 8), "09:00"))   # martes 9:00 = faltan 22.5 h
    assert not r.ok and r.motivo == ANTICIPACION_INSUFICIENTE


def test_profesional_puede_crear_cita_con_menos_de_24h(agenda):
    r = reservar(agenda, en(date(2026, 12, 8), "09:00"), actor="profesional")
    assert r.ok


def test_menor_de_edad_queda_pendiente(agenda):
    r = reservar(agenda, en(MIERCOLES, "16:00"), es_menor=True, representante="Rosa Pérez")
    assert r.ok and r.estado == "Pendiente"


def test_modalidad_invalida(agenda):
    with pytest.raises(ValueError):
        reservar(agenda, en(MIERCOLES, "10:00"), modalidad="Telepatía")


def test_carrera_entre_dos_pacientes(agenda, monkeypatch):
    """Dos pacientes pasan la verificación a la vez: el segundo choca con la BD."""
    assert reservar(agenda, en(MIERCOLES, "10:00")).ok
    monkeypatch.setattr(agenda, "motivo_no_disponible", lambda *a, **k: None)  # salta la verificación
    r = reservar(agenda, en(MIERCOLES, "10:00"), nombre="Luis Mora", telefono=TEL_LUIS)
    assert not r.ok and r.motivo == OCUPADO
    with Session(agenda.motor) as s:
        assert s.scalar(select(func.count()).select_from(Cita)) == 1


# ---------------------------------------------------------------- bloqueos
def test_bloqueo_personal(agenda):
    r = agenda.agregar_bloqueo(en(MIERCOLES, "15:00"), en(MIERCOLES, "17:00"), "personal", "Médico")
    assert r.ok
    disponibles = horas(agenda.turnos_disponibles(MIERCOLES, INDIVIDUAL))
    assert "15:00" not in disponibles and "16:00" not in disponibles and "17:00" in disponibles
    assert reservar(agenda, en(MIERCOLES, "15:00")).motivo == BLOQUEADO


def test_vacaciones_de_varios_dias(agenda):
    agenda.agregar_bloqueo(datetime(2026, 12, 10, 0, 0), datetime(2026, 12, 12, 0, 0), "vacaciones")
    assert agenda.turnos_disponibles(date(2026, 12, 10), INDIVIDUAL) == []     # jueves
    assert agenda.turnos_disponibles(date(2026, 12, 11), INDIVIDUAL) == []     # viernes
    assert agenda.turnos_disponibles(date(2026, 12, 12), INDIVIDUAL) != []     # sábado


def test_bloqueo_tipo_invalido(agenda):
    with pytest.raises(ValueError):
        agenda.agregar_bloqueo(en(MIERCOLES, "15:00"), en(MIERCOLES, "16:00"), "siesta")


# ---------------------------------------------------------------- horarios e historial
def test_horario_invalido(agenda):
    with pytest.raises(ValueError):
        agenda.configurar_horario(0, [("13:00", "09:00")])


def test_cambiar_horario_de_un_dia(agenda):
    agenda.configurar_horario(2, [("10:00", "12:00")])     # miércoles más corto
    assert horas(agenda.turnos_disponibles(MIERCOLES, INDIVIDUAL)) == ["10:00", "11:00"]


def test_historial_registra_la_creacion(agenda):
    codigo = reservar(agenda, en(MIERCOLES, "10:00")).codigo
    assert [(e["accion"], e["actor"]) for e in agenda.historial(codigo)] == [("creada", "paciente")]
