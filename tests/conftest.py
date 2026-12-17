"""Configuración compartida de los tests: agenda en memoria con un reloj fijo.

Calendario usado en las pruebas (diciembre 2026):
    lun 07 (hoy, 10:30) · mar 08 · mié 09 · jue 10 · vie 11 · sáb 12 · dom 13

Servicios de prueba (los ids son fijos porque cada test parte de una BD vacía):
    1 = individual (50 min) · 2 = pareja (60 min) · 3 = extendida (90 min)
"""
import os

import pytest

# En los tests no se espera para agrupar mensajes (en producción: 2,5 s)
os.environ.setdefault("WHATSAPP_AGRUPAR_SEGUNDOS", "0")

from app.agenda import Agenda, crear_motor_memoria
from tests.utilidades import AHORA


@pytest.fixture
def agenda():
    motor = crear_motor_memoria()
    ag = Agenda(motor, reloj=lambda: AHORA)
    ag.actualizar_config("prefijo_codigo", "EQ")
    ag.crear_servicio("Psicoterapia individual para adultos", 50, 30.00)   # id 1
    ag.crear_servicio("Terapia de pareja", 60, 40.00)                      # id 2
    ag.crear_servicio("Sesión extendida", 90, 55.00)                       # id 3
    for dia in range(5):                                                   # lunes a viernes
        ag.configurar_horario(dia, [("09:00", "13:00"), ("15:00", "19:00")])
    ag.configurar_horario(5, [("09:00", "13:00")])                         # sábado
    yield ag
    motor.dispose()   # cierra la conexión al terminar cada test
