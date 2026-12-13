"""Tests del panel web (Fase 2A.4a): login, seguridad e inicio.

Usan TestClient, que simula un navegador sin levantar un servidor real.
"""
import re

import pytest
from fastapi.testclient import TestClient

from app.agenda import crear_motor_memoria
from app.web.main import crear_app
from app.web.seguridad import crear_usuario, hashear_clave
from tests.utilidades import AHORA, en

CLAVE = "clave-segura-123"
SECRETO = "x" * 40


@pytest.fixture
def motor():
    m = crear_motor_memoria()
    crear_usuario(m, "mandrade", "María", CLAVE)
    yield m
    m.dispose()


@pytest.fixture
def cliente(motor):
    app = crear_app(motor=motor, reloj=lambda: AHORA, clave_secreta=SECRETO, solo_https=False)
    with TestClient(app) as c:
        yield c


def csrf_de(html: str) -> str:
    return re.search(r'name="csrf" value="([^"]+)"', html).group(1)


def login(cliente, usuario="mandrade", clave=CLAVE):
    token = csrf_de(cliente.get("/login").text)
    return cliente.post("/login", data={"usuario": usuario, "clave": clave, "csrf": token},
                        follow_redirects=False)


# ---------------------------------------------------------------- acceso
def test_sin_sesion_redirige_al_login(cliente):
    r = cliente.get("/", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"


def test_login_correcto_muestra_el_inicio(cliente):
    r = login(cliente)
    assert r.status_code == 303 and r.headers["location"] == "/"
    inicio = cliente.get("/")
    assert inicio.status_code == 200 and "Hola, María" in inicio.text


def test_login_con_clave_incorrecta(cliente):
    r = login(cliente, clave="otra-clave-xyz")
    assert r.status_code == 401 and "incorrectos" in r.text
    assert cliente.get("/", follow_redirects=False).status_code == 303


def test_usuario_inexistente_da_el_mismo_mensaje(cliente):
    """No revela si el usuario existe o no."""
    r = login(cliente, usuario="nadie")
    assert r.status_code == 401 and "Usuario o contraseña incorrectos" in r.text


def test_login_sin_token_csrf_es_rechazado(cliente):
    cliente.get("/login")
    r = cliente.post("/login", data={"usuario": "mandrade", "clave": CLAVE, "csrf": "falso"})
    assert r.status_code == 403
    assert cliente.get("/", follow_redirects=False).status_code == 303


def test_bloqueo_tras_5_intentos_fallidos(cliente):
    for _ in range(5):
        assert login(cliente, clave="mala-clave-000").status_code == 401
    r = login(cliente)                       # ¡incluso con la clave correcta!
    assert r.status_code == 429 and "15 minutos" in r.text


def test_cerrar_sesion(cliente):
    login(cliente)
    token = csrf_de(cliente.get("/").text)
    cliente.post("/logout", data={"csrf": token})
    assert cliente.get("/", follow_redirects=False).status_code == 303


# ---------------------------------------------------------------- seguridad
def test_cabeceras_de_seguridad(cliente):
    r = cliente.get("/login")
    assert r.headers["X-Frame-Options"] == "DENY"
    assert r.headers["X-Content-Type-Options"] == "nosniff"
    assert "default-src 'self'" in r.headers["Content-Security-Policy"]
    assert r.headers["Cache-Control"] == "no-store"


def test_la_clave_se_guarda_como_hash():
    h = hashear_clave(CLAVE)
    assert h.startswith("$argon2") and CLAVE not in h


def test_clave_corta_rechazada(motor):
    with pytest.raises(ValueError):
        crear_usuario(motor, "otro", "Otro", "corta")


def test_usuario_duplicado_rechazado(motor):
    with pytest.raises(ValueError):
        crear_usuario(motor, "MANDRADE", "Otra María", "otra-clave-larga")


def test_sin_secret_key_no_arranca(motor, monkeypatch):
    monkeypatch.delenv("SECRET_KEY", raising=False)
    monkeypatch.setattr("app.web.main.load_dotenv", lambda: None)
    with pytest.raises(RuntimeError, match="SECRET_KEY"):
        crear_app(motor=motor)


def test_documentacion_automatica_desactivada(cliente):
    assert cliente.get("/docs").status_code == 404     # no exponer la API en producción


# ---------------------------------------------------------------- inicio con datos
def test_inicio_muestra_las_citas(cliente):
    agenda = cliente.app.state.agenda
    agenda.crear_servicio("Psicoterapia individual para adultos", 50, 30.00)
    for dia in range(5):
        agenda.configurar_horario(dia, [("09:00", "13:00"), ("15:00", "19:00")])
    # hoy (lunes 7) a las 15:00, creada por la profesional
    agenda.reservar(nombre="Andrea Vásquez", telefono="+593990000101", servicio_id=1,
                    modalidad="Presencial", inicio=en(AHORA.date(), "15:00"), actor="profesional")
    # menor de edad el miércoles -> pendiente
    agenda.reservar(nombre="Mateo Cárdenas", telefono="+593990000104", servicio_id=1,
                    modalidad="Virtual", inicio=en(AHORA.date().replace(day=9), "10:00"),
                    es_menor=True)
    login(cliente)
    html = cliente.get("/").text
    assert "Andrea Vásquez" in html and "15:00 – 15:50" in html
    assert "Mateo Cárdenas" in html and "Pendiente" in html
    assert "miércoles 9 de diciembre" in html


def test_salud_responde_sin_sesion(cliente):
    r = cliente.get("/salud")
    assert r.status_code == 200 and r.text == "ok"
