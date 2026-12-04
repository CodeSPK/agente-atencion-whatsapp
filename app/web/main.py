"""Panel web de la psicóloga (FastAPI + plantillas Jinja2).

Ejecutar en desarrollo:
    uvicorn app.web.main:app --reload
y abrir http://localhost:8000
"""
import os
from datetime import datetime, time, timedelta
from pathlib import Path
from typing import Callable

from dotenv import load_dotenv
from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import Engine
from starlette.middleware.sessions import SessionMiddleware

from app.agenda import Agenda, crear_motor
from app.agenda.servicio import _hora_actual_local
from app.web.seguridad import LimitadorIntentos, autenticar, csrf_valido, token_csrf

CARPETA = Path(__file__).parent
DIAS = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]
MESES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto",
         "septiembre", "octubre", "noviembre", "diciembre"]
DURACION_SESION_SEG = 8 * 60 * 60          # la sesión del panel expira a las 8 horas


def fecha_larga(valor) -> str:
    """'2026-12-09 10:00' o datetime -> 'miércoles 9 de diciembre'."""
    dt = datetime.strptime(valor, "%Y-%m-%d %H:%M") if isinstance(valor, str) else valor
    return f"{DIAS[dt.weekday()]} {dt.day} de {MESES[dt.month - 1]}"


def solo_hora(valor: str) -> str:
    return valor[11:16]


def _nombre_negocio() -> str:
    try:
        from app.config import cargar_config
        return cargar_config()["negocio"]["nombre"]
    except Exception:  # el panel funciona aunque falte el YAML
        return "Panel de agenda"


def crear_app(motor: Engine | None = None, reloj: Callable[[], datetime] = _hora_actual_local,
              clave_secreta: str | None = None, solo_https: bool | None = None) -> FastAPI:
    """Fábrica de la aplicación. Los tests le pasan una BD en memoria y un reloj fijo."""
    load_dotenv()
    clave_secreta = clave_secreta or os.getenv("SECRET_KEY")
    if not clave_secreta or len(clave_secreta) < 32:
        raise RuntimeError(
            "Falta SECRET_KEY en .env (mínimo 32 caracteres). Genera una con:\n"
            "  python -c \"import secrets; print(secrets.token_urlsafe(32))\"")
    if solo_https is None:                       # en producción la cookie solo viaja por HTTPS
        solo_https = os.getenv("ENTORNO", "desarrollo") == "produccion"

    motor = motor or crear_motor()
    agenda = Agenda(motor, reloj=reloj)
    limitador = LimitadorIntentos()

    app = FastAPI(title="Panel de agenda", docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(SessionMiddleware, secret_key=clave_secreta, max_age=DURACION_SESION_SEG,
                       same_site="strict", https_only=solo_https, session_cookie="sesion_panel")
    app.mount("/estaticos", StaticFiles(directory=CARPETA / "estaticos"), name="estaticos")

    plantillas = Jinja2Templates(directory=CARPETA / "plantillas")
    plantillas.env.filters["fecha_larga"] = fecha_larga
    plantillas.env.filters["hora"] = solo_hora
    plantillas.env.globals["negocio"] = _nombre_negocio()

    @app.middleware("http")
    async def cabeceras_de_seguridad(request: Request, call_next) -> Response:
        respuesta = await call_next(request)
        respuesta.headers["X-Frame-Options"] = "DENY"                # nadie puede incrustar el panel
        respuesta.headers["X-Content-Type-Options"] = "nosniff"
        respuesta.headers["Referrer-Policy"] = "same-origin"
        respuesta.headers["Content-Security-Policy"] = (
            "default-src 'self'; style-src 'self'; script-src 'self'; frame-ancestors 'none'")
        respuesta.headers["Cache-Control"] = "no-store"              # no guardar datos de pacientes en caché
        return respuesta

    def render(request: Request, plantilla: str, estado: int = 200, **contexto) -> HTMLResponse:
        contexto.update(usuario=request.session.get("usuario"),
                        csrf=token_csrf(request.session))
        return plantillas.TemplateResponse(request, plantilla, contexto, status_code=estado)

    def ir_a(ruta: str) -> RedirectResponse:
        return RedirectResponse(ruta, status_code=303)

    # ------------------------------------------------------------------ autenticación
    @app.get("/login", response_class=HTMLResponse)
    def ver_login(request: Request):
        if request.session.get("usuario"):
            return ir_a("/")
        return render(request, "login.html")

    @app.post("/login", response_class=HTMLResponse)
    def hacer_login(request: Request, usuario: str = Form(""), clave: str = Form(""),
                    csrf: str = Form("")):
        if not csrf_valido(request.session, csrf):
            return render(request, "login.html", 403, error="La página expiró. Intenta de nuevo.")
        ip = request.client.host if request.client else "desconocida"
        claves_limite = [f"usuario:{usuario.strip().lower()}", f"ip:{ip}"]
        if any(limitador.bloqueado(c) for c in claves_limite):
            return render(request, "login.html", 429,
                          error="Demasiados intentos fallidos. Espera 15 minutos.")
        datos = autenticar(motor, usuario, clave)
        if datos is None:
            for c in claves_limite:
                limitador.registrar_fallo(c)
            return render(request, "login.html", 401, error="Usuario o contraseña incorrectos.")
        limitador.reiniciar(claves_limite[0])
        request.session.clear()                  # sesión nueva: evita la fijación de sesión
        request.session["usuario"] = datos
        return ir_a("/")

    @app.post("/logout")
    def cerrar_sesion(request: Request, csrf: str = Form("")):
        if csrf_valido(request.session, csrf):
            request.session.clear()
        return ir_a("/login")

    # ------------------------------------------------------------------ inicio
    @app.get("/", response_class=HTMLResponse)
    def inicio(request: Request):
        if not request.session.get("usuario"):
            return ir_a("/login")
        ahora = reloj()
        hoy = datetime.combine(ahora.date(), time.min)
        manana = hoy + timedelta(days=1)
        futuro = hoy + timedelta(days=60)
        citas_hoy = agenda.citas_entre(hoy, manana)
        proximas = agenda.citas_entre(manana, hoy + timedelta(days=8))
        pendientes = [c for c in agenda.citas_entre(ahora, futuro) if c["estado"] == "Pendiente"]
        canceladas = [c for c in agenda.citas_entre(hoy - timedelta(days=7), futuro,
                                                    incluir_canceladas=True)
                      if c["estado"] == "Cancelada"]
        return render(request, "inicio.html", seccion="inicio", hoy=ahora, citas_hoy=citas_hoy,
                      proximas=proximas, pendientes=pendientes, canceladas=canceladas)

    app.state.agenda = agenda          # accesible para los tests y las próximas fases
    return app


def __getattr__(nombre: str):
    """Crea 'app' solo cuando uvicorn la pide (así importar el módulo en los tests no
    exige SECRET_KEY ni crea la base de datos de desarrollo)."""
    if nombre == "app":
        return crear_app()
    raise AttributeError(nombre)
