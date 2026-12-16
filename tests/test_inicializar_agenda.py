"""Inicialización de un negocio nuevo en producción: servicios y horario, sin tocar citas."""
import pytest

from app.agenda import Agenda, crear_motor_memoria
from app.web.inicializar_agenda import inicializar
from tests.utilidades import AHORA

CONFIG = {
    "negocio": {"nombre": "Prueba"},
    "catalogo": [
        {"nombre": "Limpieza facial", "duracion_min": 60, "precio": 25},
        {"nombre": "Hidratación", "duracion_min": 45, "precio": 20.5},
    ],
}


@pytest.fixture
def agenda():
    motor = crear_motor_memoria()
    yield Agenda(motor, reloj=lambda: AHORA)
    motor.dispose()


def test_base_vacia_carga_servicios_y_horario_por_defecto(agenda):
    r = inicializar(agenda, CONFIG)
    assert r["servicios_creados"] == 2 and r["horario"] == "cargado"
    assert r["origen_horario"] == "horario por defecto"
    assert [s["nombre"] for s in agenda.listar_servicios()] == ["Limpieza facial", "Hidratación"]
    horario = agenda.obtener_horarios()
    assert len(horario[0]) == 2 and len(horario[5]) == 1 and horario[6] == []


def test_ejecutarlo_dos_veces_no_duplica_nada(agenda):
    inicializar(agenda, CONFIG)
    r = inicializar(agenda, CONFIG)
    assert r["servicios_creados"] == 0 and r["servicios_existentes"] == 2
    assert r["horario"] == "sin cambios"
    assert len(agenda.listar_servicios()) == 2


def test_no_toca_un_horario_ya_configurado(agenda):
    agenda.configurar_horario(2, [("10:00", "12:00")])
    inicializar(agenda, CONFIG)
    horario = agenda.obtener_horarios()
    assert horario[0] == [] and len(horario[2]) == 1


def test_horario_desde_el_yaml(agenda):
    config = {**CONFIG, "horario_semanal": {"Lunes": ["08:00-12:00"], "sábado": ["09:00 - 11:00"]}}
    r = inicializar(agenda, config)
    assert r["origen_horario"] == "business.yaml"
    horario = agenda.obtener_horarios()
    assert [(f"{i:%H:%M}", f"{f:%H:%M}") for i, f in horario[0]] == [("08:00", "12:00")]
    assert [(f"{i:%H:%M}", f"{f:%H:%M}") for i, f in horario[5]] == [("09:00", "11:00")]
    assert horario[1] == [] and horario[6] == []


@pytest.mark.parametrize("horario", [{"lunez": ["09:00-13:00"]}, {"lunes": ["09:00"]}])
def test_horario_mal_escrito_avisa_y_no_carga_nada(agenda, horario):
    with pytest.raises(ValueError):
        inicializar(agenda, {**CONFIG, "horario_semanal": horario})
    assert not any(agenda.obtener_horarios().values())
    assert agenda.listar_servicios() == []        # tampoco creó servicios a medias


def test_las_reservas_funcionan_despues_de_inicializar(agenda):
    from datetime import datetime
    inicializar(agenda, CONFIG)
    servicio = agenda.listar_servicios()[0]["id"]
    r = agenda.reservar(nombre="Ana", telefono="+593990000001", servicio_id=servicio,
                        modalidad="Presencial", inicio=datetime(2026, 12, 9, 10, 0))
    assert r.ok, r.motivo
