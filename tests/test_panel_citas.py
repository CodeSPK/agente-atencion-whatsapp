"""Tests de la Fase 2A.4b: calendario, gestión de citas desde el panel y teléfonos."""
import re
from datetime import date, datetime, time

import pytest
from fastapi.testclient import TestClient

from app.agenda import crear_motor_memoria
from app.agenda.telefonos import normalizar_telefono
from app.web import calendario as cal
from app.web.main import crear_app
from app.web.seguridad import crear_usuario
from tests.utilidades import AHORA, MIERCOLES, en

CLAVE = "clave-segura-123"


@pytest.fixture
def cliente():
    motor = crear_motor_memoria()
    crear_usuario(motor, "mandrade", "María", CLAVE)
    app = crear_app(motor=motor, reloj=lambda: AHORA, clave_secreta="x" * 40, solo_https=False)
    ag = app.state.agenda
    ag.actualizar_config("prefijo_codigo", "EQ")
    ag.crear_servicio("Psicoterapia individual para adultos", 50, 30.00)   # id 1
    ag.crear_servicio("Terapia de pareja", 60, 40.00)                      # id 2
    for dia in range(5):
        ag.configurar_horario(dia, [("09:00", "13:00"), ("15:00", "19:00")])
    with TestClient(app) as c:
        token = csrf_de(c.get("/login").text)
        c.post("/login", data={"usuario": "mandrade", "clave": CLAVE, "csrf": token})
        yield c
    motor.dispose()


def csrf_de(html: str) -> str:
    return re.search(r'name="csrf" value="([^"]+)"', html).group(1)


def agenda_de(cliente):
    return cliente.app.state.agenda


def crear_por_panel(cliente, **cambios):
    datos = {"nombre": "Andrea Vásquez", "telefono": "099 000 0101", "servicio_id": "1",
             "modalidad": "Presencial", "fecha": "2026-12-09", "hora": "10:00"}
    datos.update(cambios)
    datos["csrf"] = csrf_de(cliente.get("/citas/nueva").text)
    return cliente.post("/citas/nueva", data=datos, follow_redirects=False)


# ---------------------------------------------------------------- acceso
@pytest.mark.parametrize("ruta", ["/calendario", "/citas", "/citas/nueva", "/citas/EQ-0001"])
def test_las_paginas_exigen_sesion(ruta):
    motor = crear_motor_memoria()
    app = crear_app(motor=motor, reloj=lambda: AHORA, clave_secreta="x" * 40, solo_https=False)
    with TestClient(app) as c:
        r = c.get(ruta, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/login"
    motor.dispose()


# ---------------------------------------------------------------- crear cita
def test_crear_cita_desde_el_panel(cliente):
    r = crear_por_panel(cliente)
    assert r.status_code == 303 and r.headers["location"] == "/citas/EQ-0001"
    detalle = cliente.get("/citas/EQ-0001").text
    assert "Andrea Vásquez" in detalle and "Cita EQ-0001 registrada" in detalle
    cita = agenda_de(cliente).obtener_cita("EQ-0001")
    assert cita["telefono"] == "+593990000101"          # teléfono normalizado
    assert agenda_de(cliente).historial("EQ-0001")[0]["actor"] == "profesional"


def test_la_profesional_puede_agendar_con_menos_de_24h(cliente):
    assert crear_por_panel(cliente, fecha="2026-12-08", hora="09:00").status_code == 303


def test_crear_cita_en_horario_ocupado_muestra_error(cliente):
    crear_por_panel(cliente)
    r = crear_por_panel(cliente, nombre="Luis Mora", telefono="0990000102")
    assert r.status_code == 409 and "ya está ocupado" in r.text
    assert 'value="Luis Mora"' in r.text                # no se pierde lo que escribió


def test_crear_cita_con_telefono_invalido(cliente):
    r = crear_por_panel(cliente, telefono="12345")
    assert r.status_code == 400 and "Teléfono inválido" in r.text


def test_menor_sin_representante_es_rechazado(cliente):
    r = crear_por_panel(cliente, es_menor="true")
    assert r.status_code == 400 and "representante" in r.text


def test_crear_cita_sin_csrf(cliente):
    r = cliente.post("/citas/nueva", data={"nombre": "X", "telefono": "0990000101",
                                           "servicio_id": "1", "modalidad": "Presencial",
                                           "fecha": "2026-12-09", "hora": "10:00", "csrf": "falso"})
    assert r.status_code == 403
    assert agenda_de(cliente).obtener_cita("EQ-0001") is None


# ---------------------------------------------------------------- horarios (HTMX)
def test_horarios_libres_para_la_profesional(cliente):
    html = cliente.get("/citas/horarios?servicio_id=1&fecha=2026-12-07").text   # hoy, 10:30
    assert "09:00" not in html and "10:00" not in html     # ya pasaron
    assert '<option value="11:00">' in html               # menos de 24 h: permitido para ella


def test_horarios_sin_fecha(cliente):
    assert "Primero elige servicio y fecha" in cliente.get("/citas/horarios?servicio_id=1").text


def test_horarios_al_reprogramar_excluyen_la_propia_cita(cliente):
    crear_por_panel(cliente, servicio_id="2")              # pareja 10:00 (ocupa 10:00-11:30)
    sin = cliente.get("/citas/horarios?servicio_id=2&fecha=2026-12-09").text
    con = cliente.get("/citas/horarios?servicio_id=2&fecha=2026-12-09&excluir=EQ-0001").text
    assert '<option value="11:00">' not in sin and '<option value="11:00">' in con


# ---------------------------------------------------------------- detalle, reprogramar, cancelar
def test_cita_inexistente(cliente):
    assert cliente.get("/citas/EQ-9999").status_code == 404


def test_reprogramar_desde_el_panel(cliente):
    crear_por_panel(cliente)
    token = csrf_de(cliente.get("/citas/EQ-0001").text)
    r = cliente.post("/citas/EQ-0001/reprogramar",
                     data={"csrf": token, "fecha": "2026-12-10", "hora": "16:00"})
    assert r.status_code == 200 and "Cita reprogramada" in r.text
    assert agenda_de(cliente).obtener_cita("EQ-0001")["inicio"] == "2026-12-10 16:00"
    assert "Reprogramada</strong> por profesional" in r.text


def test_reprogramar_a_horario_ocupado(cliente):
    crear_por_panel(cliente)
    crear_por_panel(cliente, nombre="Luis", telefono="0990000102", hora="11:00")
    token = csrf_de(cliente.get("/citas/EQ-0001").text)
    r = cliente.post("/citas/EQ-0001/reprogramar",
                     data={"csrf": token, "fecha": "2026-12-09", "hora": "11:00"})
    assert r.status_code == 409 and "ya está ocupado" in r.text


def test_cancelar_exige_confirmacion(cliente):
    crear_por_panel(cliente)
    token = csrf_de(cliente.get("/citas/EQ-0001").text)
    r = cliente.post("/citas/EQ-0001/cancelar", data={"csrf": token, "motivo": "Viaje"})
    assert r.status_code == 400 and "confirmación" in r.text
    assert agenda_de(cliente).obtener_cita("EQ-0001")["estado"] == "Confirmada"
    r = cliente.post("/citas/EQ-0001/cancelar",
                     data={"csrf": token, "motivo": "Viaje", "confirmo": "true"})
    assert "Cita cancelada" in r.text and "Motivo: Viaje" in r.text
    assert agenda_de(cliente).obtener_cita("EQ-0001")["estado"] == "Cancelada"


# ---------------------------------------------------------------- calendario
def test_vista_dia_muestra_citas_bloqueos_y_libres(cliente):
    crear_por_panel(cliente)
    agenda_de(cliente).agregar_bloqueo(en(MIERCOLES, "15:00"), en(MIERCOLES, "16:00"),
                                       "personal", "Médico")
    html = cliente.get("/calendario?vista=dia&fecha=2026-12-09").text
    assert "Miércoles 9 de diciembre" in html
    assert "Andrea Vásquez" in html and "Bloqueado: Médico" in html and "Libre" in html


def test_vista_semana_y_mes(cliente):
    crear_por_panel(cliente)
    semana = cliente.get("/calendario?vista=semana&fecha=2026-12-09").text
    assert "Semana del lunes 7 de diciembre" in semana and "Andrea Vásquez" in semana
    mes = cliente.get("/calendario?vista=mes&fecha=2026-12-09").text
    assert "Diciembre 2026" in mes and "1 cita" in mes


def test_fecha_invalida_usa_hoy(cliente):
    assert "Lunes 7 de diciembre" in cliente.get("/calendario?fecha=no-es-fecha").text


def test_filas_del_dia():
    citas = [{"inicio": "2026-12-09 10:00", "fin": "2026-12-09 11:00", "codigo": "EQ-1"}]
    filas = cal.filas_del_dia(MIERCOLES, [(time(9), time(13)), (time(15), time(19))], citas, [])
    estados = {f["hora"]: f["estado"] for f in filas}
    assert estados["09:00"] == "libre" and estados["10:00"] == "cita"
    assert estados["10:30"] == "cita" and estados["13:00"] == "fuera"
    assert filas[2]["cita"] is not None and filas[3]["continua"]


def test_navegacion_del_mes():
    assert cal.navegacion("mes", date(2026, 1, 31)) == (date(2025, 12, 1), date(2026, 2, 1))
    assert cal.rango_vista("semana", date(2026, 12, 9)) == (date(2026, 12, 7), date(2026, 12, 14))


# ---------------------------------------------------------------- teléfonos
@pytest.mark.parametrize("entrada,esperado", [
    ("0991234567", "+593991234567"),
    ("099 123 4567", "+593991234567"),
    ("593991234567", "+593991234567"),        # formato que envía WhatsApp
    ("+593 99-123-4567", "+593991234567"),
])
def test_normalizar_telefono(entrada, esperado):
    assert normalizar_telefono(entrada) == esperado


@pytest.mark.parametrize("entrada", ["", "12345", "abc0991234567", "+59399"])
def test_telefono_invalido(entrada):
    with pytest.raises(ValueError):
        normalizar_telefono(entrada)


def test_detalle_muestra_estado_y_representante(cliente):
    r = agenda_de(cliente).reservar(
        nombre="Carolina Cando", telefono="+593990000009", servicio_id=1, modalidad="Virtual",
        inicio=en(MIERCOLES, "10:00"), es_menor=True, representante="María Cando Pérez",
        actor="profesional")
    html = cliente.get(f"/citas/{r.codigo}").text
    assert "Representante" in html and "María Cando Pérez" in html
    assert "revisar y confirmar con el representante" in html


def test_detalle_de_adulto_no_muestra_representante(cliente):
    r = agenda_de(cliente).reservar(
        nombre="Andrea Vásquez", telefono="+593990000010", servicio_id=1, modalidad="Virtual",
        inicio=en(MIERCOLES, "11:00"), actor="profesional")
    html = cliente.get(f"/citas/{r.codigo}").text
    assert "Representante" not in html
