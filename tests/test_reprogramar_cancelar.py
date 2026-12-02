"""Tests de la Fase 2a.2: buscar, reprogramar, cancelar e historial.

Reutiliza el reloj fijo (lunes 7-dic-2026 10:30) y la agenda de test_agenda.py.
"""
from datetime import date, datetime

from app.agenda.servicio import (
    ANTICIPACION_INSUFICIENTE, CITA_CANCELADA, FUERA_DE_PLAZO, MISMO_HORARIO,
    NO_ENCONTRADA, OCUPADO,
)
from tests.test_agenda import MIERCOLES, agenda, en, reservar  # noqa: F401  (agenda = fixture)

TEL_ANA = "+593990000001"
TEL_LUIS = "+593990000002"
JUEVES = date(2026, 12, 10)


def cita_de_ana(ag, hora="10:00", **extra):
    r = reservar(ag, en(MIERCOLES, hora), telefono=TEL_ANA, **extra)
    assert r.ok
    return r.codigo


def estado_e_inicio(ag, codigo):
    fila = ag.conn.execute("SELECT estado, inicio FROM citas WHERE codigo = ?", (codigo,)).fetchone()
    return fila["estado"], fila["inicio"]


# ---------------------------------------------------------------- buscar
def test_buscar_citas_solo_del_telefono_y_activas(agenda):
    c1 = cita_de_ana(agenda, "10:00")
    c2 = cita_de_ana(agenda, "11:00")
    reservar(agenda, en(MIERCOLES, "12:00"), nombre="Luis", telefono=TEL_LUIS)
    agenda.cancelar(c2, telefono=TEL_ANA)
    assert [c["codigo"] for c in agenda.buscar_citas(TEL_ANA)] == [c1]


# ---------------------------------------------------------------- reprogramar
def test_reprogramar_exitoso_libera_el_turno_anterior(agenda):
    codigo = cita_de_ana(agenda)
    r = agenda.reprogramar(codigo, en(JUEVES, "16:00"), telefono=TEL_ANA)
    assert r.ok and r.estado == "Reprogramada"
    assert estado_e_inicio(agenda, codigo) == ("Reprogramada", "2026-12-10 16:00")
    assert en(MIERCOLES, "10:00") in agenda.turnos_disponibles(MIERCOLES)
    assert en(JUEVES, "16:00") not in agenda.turnos_disponibles(JUEVES)


def test_reprogramar_a_turno_ocupado_no_cambia_nada(agenda):
    codigo = cita_de_ana(agenda, "10:00")
    reservar(agenda, en(MIERCOLES, "11:00"), nombre="Luis", telefono=TEL_LUIS)
    r = agenda.reprogramar(codigo, en(MIERCOLES, "11:00"), telefono=TEL_ANA)
    assert not r.ok and r.motivo == OCUPADO
    assert estado_e_inicio(agenda, codigo) == ("Confirmada", "2026-12-09 10:00")


def test_paciente_no_puede_reprogramar_cita_ajena(agenda):
    codigo = cita_de_ana(agenda)
    r = agenda.reprogramar(codigo, en(JUEVES, "16:00"), telefono=TEL_LUIS)
    assert not r.ok and r.motivo == NO_ENCONTRADA        # igual que si no existiera
    assert estado_e_inicio(agenda, codigo) == ("Confirmada", "2026-12-09 10:00")


def test_reprogramar_al_mismo_horario(agenda):
    codigo = cita_de_ana(agenda)
    assert agenda.reprogramar(codigo, en(MIERCOLES, "10:00"), telefono=TEL_ANA).motivo == MISMO_HORARIO


def test_paciente_no_reprograma_con_menos_de_24h(agenda):
    codigo = cita_de_ana(agenda)                               # miércoles 10:00
    agenda.reloj = lambda: datetime(2026, 12, 8, 12, 0)        # martes 12:00 -> faltan 22 h
    r = agenda.reprogramar(codigo, en(JUEVES, "16:00"), telefono=TEL_ANA)
    assert not r.ok and r.motivo == FUERA_DE_PLAZO


def test_paciente_no_reprograma_a_turno_sin_anticipacion(agenda):
    codigo = cita_de_ana(agenda)
    r = agenda.reprogramar(codigo, en(date(2026, 12, 8), "09:00"), telefono=TEL_ANA)  # martes 9:00
    assert not r.ok and r.motivo == ANTICIPACION_INSUFICIENTE


def test_profesional_puede_reprogramar_dentro_de_24h(agenda):
    codigo = cita_de_ana(agenda)
    agenda.reloj = lambda: datetime(2026, 12, 8, 12, 0)        # martes 12:00
    r = agenda.reprogramar(codigo, en(date(2026, 12, 8), "16:00"), actor="profesional")
    assert r.ok
    assert agenda.historial(codigo)[-1]["actor"] == "profesional"


def test_menor_sigue_pendiente_al_reprogramar(agenda):
    codigo = cita_de_ana(agenda, es_menor=True)
    r = agenda.reprogramar(codigo, en(JUEVES, "16:00"), telefono=TEL_ANA)
    assert r.ok and r.estado == "Pendiente"


# ---------------------------------------------------------------- cancelar
def test_cancelar_no_borra_la_cita_y_libera_turno(agenda):
    codigo = cita_de_ana(agenda)
    r = agenda.cancelar(codigo, telefono=TEL_ANA, motivo_cancelacion="Viaje")
    assert r.ok and r.estado == "Cancelada"
    assert estado_e_inicio(agenda, codigo)[0] == "Cancelada"                  # sigue registrada
    assert en(MIERCOLES, "10:00") in agenda.turnos_disponibles(MIERCOLES)


def test_cancelar_dos_veces(agenda):
    codigo = cita_de_ana(agenda)
    agenda.cancelar(codigo, telefono=TEL_ANA)
    assert agenda.cancelar(codigo, telefono=TEL_ANA).motivo == CITA_CANCELADA


def test_paciente_no_puede_cancelar_cita_ajena(agenda):
    codigo = cita_de_ana(agenda)
    r = agenda.cancelar(codigo, telefono=TEL_LUIS)
    assert not r.ok and r.motivo == NO_ENCONTRADA
    assert estado_e_inicio(agenda, codigo)[0] == "Confirmada"


def test_cancelacion_tardia_paciente_vs_profesional(agenda):
    codigo = cita_de_ana(agenda)
    agenda.reloj = lambda: datetime(2026, 12, 8, 12, 0)        # faltan 22 h
    assert agenda.cancelar(codigo, telefono=TEL_ANA).motivo == FUERA_DE_PLAZO
    assert agenda.cancelar(codigo, actor="profesional").ok


def test_codigo_inexistente(agenda):
    assert agenda.cancelar("EQ-9999", telefono=TEL_ANA).motivo == NO_ENCONTRADA


# ---------------------------------------------------------------- historial
def test_historial_completo_de_una_cita(agenda):
    codigo = cita_de_ana(agenda)
    agenda.reprogramar(codigo, en(JUEVES, "16:00"), telefono=TEL_ANA)
    agenda.cancelar(codigo, actor="profesional", motivo_cancelacion="Emergencia de la psicóloga")
    h = agenda.historial(codigo)
    assert [(e["accion"], e["actor"]) for e in h] == [
        ("creada", "paciente"), ("reprogramada", "paciente"), ("cancelada", "profesional"),
    ]
    assert h[1]["antes"]["inicio"] == "2026-12-09 10:00"
    assert h[1]["despues"]["inicio"] == "2026-12-10 16:00"
    assert h[2]["despues"]["motivo"] == "Emergencia de la psicóloga"
