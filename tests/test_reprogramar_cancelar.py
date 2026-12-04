"""Tests de buscar, reprogramar, cancelar, asistencia e historial."""
from datetime import datetime

from app.agenda.servicio import (
    ANTICIPACION_INSUFICIENTE, CITA_CANCELADA, FUERA_DE_PLAZO, MISMO_HORARIO,
    NO_ENCONTRADA, OCUPADO,
)
from tests.utilidades import (
    INDIVIDUAL, JUEVES, MARTES, MIERCOLES, PAREJA, TEL_ANA, TEL_LUIS, cita_en_bd, en, reservar,
)


def cita_de_ana(ag, hora="10:00", **extra):
    r = reservar(ag, en(MIERCOLES, hora), **extra)
    assert r.ok
    return r.codigo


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
    assert cita_en_bd(agenda, codigo).inicio == en(JUEVES, "16:00")
    assert en(MIERCOLES, "10:00") in agenda.turnos_disponibles(MIERCOLES, INDIVIDUAL)
    assert en(JUEVES, "16:00") not in agenda.turnos_disponibles(JUEVES, INDIVIDUAL)


def test_reprogramar_a_turno_ocupado_no_cambia_nada(agenda):
    codigo = cita_de_ana(agenda, "10:00")
    reservar(agenda, en(MIERCOLES, "11:00"), nombre="Luis", telefono=TEL_LUIS)
    r = agenda.reprogramar(codigo, en(MIERCOLES, "11:00"), telefono=TEL_ANA)
    assert not r.ok and r.motivo == OCUPADO
    assert cita_en_bd(agenda, codigo).inicio == en(MIERCOLES, "10:00")


def test_si_la_reprogramacion_falla_la_original_queda_intacta(agenda, monkeypatch):
    """Simula que otro paciente toma el horario justo antes de guardar: la BD
    rechaza el cambio, la transacción se deshace y la cita sigue donde estaba."""
    codigo = cita_de_ana(agenda, "10:00")
    reservar(agenda, en(MIERCOLES, "11:00"), nombre="Luis", telefono=TEL_LUIS)
    monkeypatch.setattr(agenda, "_motivo", lambda *a, **k: None)   # salta la verificación
    r = agenda.reprogramar(codigo, en(MIERCOLES, "11:00"), telefono=TEL_ANA)
    assert not r.ok and r.motivo == OCUPADO
    monkeypatch.undo()
    cita = cita_en_bd(agenda, codigo)
    assert cita.inicio == en(MIERCOLES, "10:00") and cita.estado == "Confirmada"
    assert en(MIERCOLES, "10:00") not in agenda.turnos_disponibles(MIERCOLES, INDIVIDUAL)


def test_reprogramar_cita_larga_solapando_su_propio_horario(agenda):
    """Pareja 10:00 (ocupa 10:00-11:30) movida a 11:00: se cruza consigo misma, debe permitirse."""
    codigo = cita_de_ana(agenda, "10:00", servicio_id=PAREJA)
    assert agenda.reprogramar(codigo, en(MIERCOLES, "11:00"), telefono=TEL_ANA).ok


def test_paciente_no_puede_reprogramar_cita_ajena(agenda):
    codigo = cita_de_ana(agenda)
    r = agenda.reprogramar(codigo, en(JUEVES, "16:00"), telefono=TEL_LUIS)
    assert not r.ok and r.motivo == NO_ENCONTRADA        # igual que si no existiera
    assert cita_en_bd(agenda, codigo).inicio == en(MIERCOLES, "10:00")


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
    r = agenda.reprogramar(codigo, en(MARTES, "09:00"), telefono=TEL_ANA)
    assert not r.ok and r.motivo == ANTICIPACION_INSUFICIENTE


def test_profesional_puede_reprogramar_dentro_de_24h(agenda):
    codigo = cita_de_ana(agenda)
    agenda.reloj = lambda: datetime(2026, 12, 8, 12, 0)
    assert agenda.reprogramar(codigo, en(MARTES, "16:00"), actor="profesional").ok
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
    assert cita_en_bd(agenda, codigo).estado == "Cancelada"        # sigue registrada
    assert en(MIERCOLES, "10:00") in agenda.turnos_disponibles(MIERCOLES, INDIVIDUAL)


def test_cancelar_dos_veces(agenda):
    codigo = cita_de_ana(agenda)
    agenda.cancelar(codigo, telefono=TEL_ANA)
    assert agenda.cancelar(codigo, telefono=TEL_ANA).motivo == CITA_CANCELADA


def test_paciente_no_puede_cancelar_cita_ajena(agenda):
    codigo = cita_de_ana(agenda)
    r = agenda.cancelar(codigo, telefono=TEL_LUIS)
    assert not r.ok and r.motivo == NO_ENCONTRADA
    assert cita_en_bd(agenda, codigo).estado == "Confirmada"


def test_cancelacion_tardia_paciente_vs_profesional(agenda):
    codigo = cita_de_ana(agenda)
    agenda.reloj = lambda: datetime(2026, 12, 8, 12, 0)        # faltan 22 h
    assert agenda.cancelar(codigo, telefono=TEL_ANA).motivo == FUERA_DE_PLAZO
    assert agenda.cancelar(codigo, actor="profesional").ok


def test_codigo_inexistente(agenda):
    assert agenda.cancelar("EQ-9999", telefono=TEL_ANA).motivo == NO_ENCONTRADA


# ---------------------------------------------------------------- asistencia
def test_confirmar_asistencia_incluso_2h_antes(agenda):
    codigo = cita_de_ana(agenda)
    agenda.reloj = lambda: datetime(2026, 12, 9, 8, 0)         # miércoles 8:00, faltan 2 h
    assert agenda.confirmar_asistencia(codigo, telefono=TEL_ANA).ok
    assert cita_en_bd(agenda, codigo).asistencia_confirmada is True


def test_confirmar_asistencia_ajena(agenda):
    codigo = cita_de_ana(agenda)
    assert agenda.confirmar_asistencia(codigo, telefono=TEL_LUIS).motivo == NO_ENCONTRADA


def test_reprogramar_reinicia_la_confirmacion_de_asistencia(agenda):
    codigo = cita_de_ana(agenda)
    agenda.confirmar_asistencia(codigo, telefono=TEL_ANA)
    agenda.reprogramar(codigo, en(JUEVES, "16:00"), telefono=TEL_ANA)
    assert cita_en_bd(agenda, codigo).asistencia_confirmada is False


# ---------------------------------------------------------------- historial
def test_historial_completo_de_una_cita(agenda):
    codigo = cita_de_ana(agenda)
    agenda.reprogramar(codigo, en(JUEVES, "16:00"), telefono=TEL_ANA)
    agenda.cancelar(codigo, actor="profesional", motivo_cancelacion="Emergencia de la psicóloga")
    h = agenda.historial(codigo)
    assert [(e["accion"], e["actor"]) for e in h] == [
        ("creada", "paciente"), ("reprogramada", "paciente"), ("cancelada", "profesional")]
    assert h[1]["antes"]["inicio"] == "2026-12-09 10:00"
    assert h[1]["despues"]["inicio"] == "2026-12-10 16:00"
    assert h[2]["despues"]["motivo"] == "Emergencia de la psicóloga"
