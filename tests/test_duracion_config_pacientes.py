"""Tests de la Fase 2A.3: duración por servicio, configuración, bloqueos con
citas existentes y registro de pacientes con consentimiento."""
from datetime import datetime

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.agenda.modelos import Paciente
from app.agenda.servicio import OCUPADO, SERVICIO_NO_DISPONIBLE
from tests.utilidades import (
    AHORA, EXTENDIDA, INDIVIDUAL, MARTES, MIERCOLES, PAREJA, TEL_ANA, TEL_LUIS, en, horas,
    reservar,
)


# ---------------------------------------------------------------- duración por servicio
def test_turnos_de_pareja_respetan_su_duracion(agenda):
    """Pareja = 60 min + 10 de margen -> ocupa 90 min. A las 12:00 no cabe antes de las 13:00."""
    assert horas(agenda.turnos_disponibles(MIERCOLES, PAREJA)) == [
        "09:00", "10:00", "11:00", "15:00", "16:00", "17:00"]


def test_sesion_extendida_ocupa_dos_horas(agenda):
    """Extendida = 90 + 10 -> 4 bloques (120 min)."""
    assert horas(agenda.turnos_disponibles(MIERCOLES, EXTENDIDA)) == [
        "09:00", "10:00", "11:00", "15:00", "16:00", "17:00"]
    assert reservar(agenda, en(MIERCOLES, "09:00"), servicio_id=EXTENDIDA).ok
    # 09:00-11:00 ocupado: 10:00 ya no está libre para nadie, 11:00 sí
    libres = horas(agenda.turnos_disponibles(MIERCOLES, INDIVIDUAL))
    assert "09:00" not in libres and "10:00" not in libres and "11:00" in libres


def test_citas_de_distinta_duracion_no_se_solapan(agenda):
    """Pareja 10:00 ocupa 10:00-11:30: una individual a las 11:00 chocaría."""
    assert reservar(agenda, en(MIERCOLES, "10:00"), servicio_id=PAREJA).ok
    r = reservar(agenda, en(MIERCOLES, "11:00"), nombre="Luis", telefono=TEL_LUIS)
    assert not r.ok and r.motivo == OCUPADO
    assert reservar(agenda, en(MIERCOLES, "09:00"), nombre="Luis", telefono=TEL_LUIS).ok
    assert reservar(agenda, en(MIERCOLES, "12:00"), nombre="Eva", telefono="+593990000003").ok


def test_fin_de_la_cita_usa_la_duracion_real(agenda):
    reservar(agenda, en(MIERCOLES, "10:00"), servicio_id=PAREJA)
    cita = agenda.buscar_citas(TEL_ANA)[0]
    assert cita["fin"] == "2026-12-09 11:00"        # 60 min de sesión (el margen no se muestra)


def test_servicio_inexistente_o_inactivo(agenda):
    assert reservar(agenda, en(MIERCOLES, "10:00"), servicio_id=99).motivo == SERVICIO_NO_DISPONIBLE
    assert agenda.turnos_disponibles(MIERCOLES, 99) == []


# ---------------------------------------------------------------- configuración
def test_configuracion_por_defecto(agenda):
    cfg = agenda.obtener_config()
    assert cfg["anticipacion_horas"] == 24 and cfg["margen_min"] == 10
    assert cfg["intervalo_inicio_min"] == 60 and cfg["prefijo_codigo"] == "EQ"


def test_cambiar_intervalo_a_30_minutos(agenda):
    agenda.actualizar_config("intervalo_inicio_min", 30)
    turnos = horas(agenda.turnos_disponibles(MIERCOLES, INDIVIDUAL))
    assert turnos[:3] == ["09:00", "09:30", "10:00"] and len(turnos) == 14


def test_cambiar_anticipacion_a_48_horas(agenda):
    agenda.actualizar_config("anticipacion_horas", 48)      # ahora + 48 h = miércoles 10:30
    assert agenda.turnos_disponibles(MARTES, INDIVIDUAL) == []
    assert horas(agenda.turnos_disponibles(MIERCOLES, INDIVIDUAL))[0] == "11:00"


def test_configuracion_invalida(agenda):
    with pytest.raises(ValueError):
        agenda.actualizar_config("intervalo_inicio_min", 45)     # no es múltiplo de 30
    with pytest.raises(ValueError):
        agenda.actualizar_config("color_favorito", "azul")
    with pytest.raises(ValueError):
        agenda.actualizar_config("anticipacion_horas", -5)


# ---------------------------------------------------------------- bloqueos con citas existentes
def test_bloqueo_sobre_cita_existente_no_se_guarda(agenda):
    codigo = reservar(agenda, en(MIERCOLES, "16:00")).codigo
    r = agenda.agregar_bloqueo(en(MIERCOLES, "15:00"), en(MIERCOLES, "18:00"), "personal")
    assert not r.ok
    assert [c["codigo"] for c in r.citas_afectadas] == [codigo]
    assert agenda.listar_bloqueos() == []                      # no se guardó nada
    # La psicóloga cancela (o reprograma) la cita y ahora sí puede bloquear
    agenda.cancelar(codigo, actor="profesional", motivo_cancelacion="Bloqueo de agenda")
    assert agenda.agregar_bloqueo(en(MIERCOLES, "15:00"), en(MIERCOLES, "18:00"), "personal").ok


def test_eliminar_bloqueo_libera_horario(agenda):
    r = agenda.agregar_bloqueo(en(MIERCOLES, "15:00"), en(MIERCOLES, "16:00"), "personal")
    assert en(MIERCOLES, "15:00") not in agenda.turnos_disponibles(MIERCOLES, INDIVIDUAL)
    assert agenda.eliminar_bloqueo(r.id)
    assert en(MIERCOLES, "15:00") in agenda.turnos_disponibles(MIERCOLES, INDIVIDUAL)


def test_citas_entre_para_el_panel(agenda):
    c1 = reservar(agenda, en(MIERCOLES, "10:00")).codigo
    reservar(agenda, en(MIERCOLES, "15:00"), nombre="Luis", telefono=TEL_LUIS)
    agenda.cancelar(c1, actor="profesional")
    dia = (en(MIERCOLES, "00:00"), en(MIERCOLES, "23:59"))
    assert len(agenda.citas_entre(*dia)) == 1
    assert len(agenda.citas_entre(*dia, incluir_canceladas=True)) == 2


# ---------------------------------------------------------------- pacientes y consentimiento
def contar_pacientes(agenda) -> int:
    with Session(agenda.motor) as s:
        return s.scalar(select(func.count()).select_from(Paciente))


def test_el_mismo_paciente_no_se_duplica(agenda):
    reservar(agenda, en(MIERCOLES, "10:00"))
    reservar(agenda, en(MIERCOLES, "15:00"), nombre="ana pérez")     # mayúsculas distintas
    assert contar_pacientes(agenda) == 1


def test_consentimiento_se_registra_con_fecha_y_no_se_revoca_solo(agenda):
    reservar(agenda, en(MIERCOLES, "10:00"), acepta_recordatorios=True)
    reservar(agenda, en(MIERCOLES, "15:00"), acepta_recordatorios=False)
    with Session(agenda.motor) as s:
        paciente = s.scalar(select(Paciente))
        assert paciente.acepta_recordatorios is True
        assert paciente.consentimiento_en == AHORA


def test_representante_con_dos_hijos_en_el_mismo_telefono(agenda):
    reservar(agenda, en(MIERCOLES, "10:00"), nombre="Sofía Mora", es_menor=True,
             representante="Luis Mora", telefono=TEL_LUIS)
    reservar(agenda, en(MIERCOLES, "15:00"), nombre="Mateo Mora", es_menor=True,
             representante="Luis Mora", telefono=TEL_LUIS)
    assert contar_pacientes(agenda) == 2
    assert {c["paciente"] for c in agenda.buscar_citas(TEL_LUIS)} == {"Sofía Mora", "Mateo Mora"}
    assert all(c["estado"] == "Pendiente" for c in agenda.buscar_citas(TEL_LUIS))


def test_buscar_citas_no_muestra_citas_pasadas(agenda):
    reservar(agenda, en(MIERCOLES, "10:00"))
    agenda.reloj = lambda: datetime(2026, 12, 10, 9, 0)      # jueves: la cita ya pasó
    assert agenda.buscar_citas(TEL_ANA) == []
