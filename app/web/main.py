"""Panel web de la psicóloga (FastAPI + plantillas Jinja2 + HTMX).

Ejecutar en desarrollo:
    uvicorn app.web.main:app --reload
y abrir http://localhost:8000
"""
import asyncio
import logging
import os
from contextlib import asynccontextmanager
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Callable

from dotenv import load_dotenv
from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import Engine, text
from starlette.middleware.sessions import SessionMiddleware

from app.agenda import Agenda, crear_motor
from app.agenda.servicio import MODALIDADES, _hora_actual_local
from app.agenda.telefonos import normalizar_telefono
from app.web import calendario as cal
from app.web.seguridad import LimitadorIntentos, autenticar, csrf_valido, token_csrf
from app.recordatorios import ServicioRecordatorios
from app.whatsapp.cliente import ClienteWhatsApp
from app.whatsapp.webhook import ConfigWhatsApp, crear_router

logging.basicConfig(level=logging.INFO, format="%(levelname)s:     %(name)s - %(message)s")

CARPETA = Path(__file__).parent
DIAS = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]
MESES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto",
         "septiembre", "octubre", "noviembre", "diciembre"]
DURACION_SESION_SEG = 8 * 60 * 60          # la sesión del panel expira a las 8 horas

# Motivos de la agenda traducidos para la psicóloga
MENSAJES = {
    "fuera_de_horario": "Ese horario está fuera del horario de atención.",
    "anticipacion_insuficiente": "Ese horario no cumple la anticipación mínima.",
    "bloqueado": "Ese horario está bloqueado (personal, vacaciones o feriado).",
    "ocupado": "Ese horario ya está ocupado por otra cita.",
    "servicio_no_disponible": "El servicio elegido no está disponible.",
    "no_encontrada": "No se encontró la cita.",
    "cita_cancelada": "La cita ya estaba cancelada.",
    "fuera_de_plazo": "La cita está demasiado cerca para modificarla.",
    "mismo_horario": "Elegiste el mismo horario que ya tiene la cita.",
}
ESTADOS_RECORDATORIO = {"enviando": "Enviando", "enviado": "Enviado", "entregado": "Entregado",
                        "leido": "Leído", "fallido": "Falló", "omitido": "Omitido"}
ACCIONES = {"creada": "Creada", "reprogramada": "Reprogramada", "cancelada": "Cancelada",
            "modificada": "Modificada"}


def _a_datetime(valor) -> datetime:
    if isinstance(valor, datetime):
        return valor
    if isinstance(valor, date):
        return datetime.combine(valor, time.min)
    return datetime.strptime(valor, "%Y-%m-%d %H:%M")


def fecha_larga(valor) -> str:
    """'2026-12-09 10:00', date o datetime -> 'miércoles 9 de diciembre'."""
    dt = _a_datetime(valor)
    return f"{DIAS[dt.weekday()]} {dt.day} de {MESES[dt.month - 1]}"


def mes_anio(valor) -> str:
    dt = _a_datetime(valor)
    return f"{MESES[dt.month - 1]} {dt.year}"


def solo_hora(valor) -> str:
    return valor.strftime("%H:%M") if isinstance(valor, (datetime, time)) else valor[11:16]


def _nombre_negocio() -> str:
    try:
        from app.config import cargar_config
        return cargar_config()["negocio"]["nombre"]
    except Exception:  # el panel funciona aunque falte el YAML
        return "Panel de agenda"


def _leer_fecha(texto: str | None, por_defecto: date) -> date:
    try:
        return date.fromisoformat(texto) if texto else por_defecto
    except ValueError:
        return por_defecto


def _fabrica_de_sofia(agenda: Agenda) -> Callable[[str], object]:
    """Crea un agente Sofía por número de WhatsApp. La configuración y el cliente de
    Anthropic se preparan con el primer mensaje y se comparten entre conversaciones."""
    compartido: dict = {}

    def fabricar(telefono: str):
        if not compartido:
            import anthropic

            from app.agent import Agente
            from app.config import cargar_config
            compartido.update(config=cargar_config(), cliente=anthropic.Anthropic(), clase=Agente)
        return compartido["clase"](compartido["config"], client=compartido["cliente"],
                                   agenda=agenda, telefono=telefono)
    return fabricar


async def _revisar_recordatorios(servicio: ServicioRecordatorios, intervalo: int) -> None:
    """Bucle que corre junto al servidor: revisa y envía recordatorios cada 'intervalo' s."""
    log = logging.getLogger("recordatorios")
    await asyncio.sleep(min(30, intervalo))          # deja terminar el arranque
    while True:
        try:
            await asyncio.to_thread(servicio.procesar)   # en un hilo: no bloquea el servidor
        except Exception:
            log.exception("Error revisando recordatorios")
        await asyncio.sleep(intervalo)


def crear_app(motor: Engine | None = None, reloj: Callable[[], datetime] = _hora_actual_local,
              clave_secreta: str | None = None, solo_https: bool | None = None,
              whatsapp: ConfigWhatsApp | None = None,
              fabrica_agente: Callable[[str], object] | None = None,
              cliente_whatsapp=None, intervalo_recordatorios: int | None = None) -> FastAPI:
    """Fábrica de la aplicación. Los tests le pasan una BD en memoria, un reloj fijo y,
    para WhatsApp, una configuración, un agente y un cliente falsos."""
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

    # ------------------------------------------------------------------ WhatsApp y recordatorios
    cfg_whatsapp = whatsapp or ConfigWhatsApp.desde_entorno()
    recordatorios = None
    if cfg_whatsapp:
        cliente_whatsapp = cliente_whatsapp or ClienteWhatsApp(
            cfg_whatsapp.token, cfg_whatsapp.phone_number_id, cfg_whatsapp.version)
        plantilla = os.getenv("WHATSAPP_PLANTILLA_RECORDATORIO", "recordatorio_cita")
        idioma = os.getenv("WHATSAPP_PLANTILLA_IDIOMA", "es")
        recordatorios = ServicioRecordatorios(
            motor, agenda,
            enviar=lambda destino, params: cliente_whatsapp.enviar_plantilla(
                destino, plantilla, idioma, params))
    if intervalo_recordatorios is None:
        intervalo_recordatorios = int(os.getenv("RECORDATORIOS_INTERVALO_SEG", "300"))

    @asynccontextmanager
    async def ciclo_de_vida(_app):
        """Al arrancar el servidor, inicia la revisión periódica de recordatorios."""
        tarea = None
        if recordatorios and intervalo_recordatorios > 0:
            tarea = asyncio.create_task(_revisar_recordatorios(recordatorios, intervalo_recordatorios))
            logging.getLogger("recordatorios").info(
                "Recordatorios activos: revisión cada %s s", intervalo_recordatorios)
        yield
        if tarea:
            tarea.cancel()

    app = FastAPI(title="Panel de agenda", docs_url=None, redoc_url=None, openapi_url=None,
                  lifespan=ciclo_de_vida)
    app.add_middleware(SessionMiddleware, secret_key=clave_secreta, max_age=DURACION_SESION_SEG,
                       same_site="strict", https_only=solo_https, session_cookie="sesion_panel")
    app.mount("/estaticos", StaticFiles(directory=CARPETA / "estaticos"), name="estaticos")

    plantillas = Jinja2Templates(directory=CARPETA / "plantillas")
    plantillas.env.filters.update(fecha_larga=fecha_larga, hora=solo_hora, mes_anio=mes_anio)
    plantillas.env.globals.update(negocio=_nombre_negocio(), DIAS=DIAS, ACCIONES=ACCIONES,
                                  ESTADOS_REC=ESTADOS_RECORDATORIO)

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
                        csrf=token_csrf(request.session),
                        aviso=request.session.pop("aviso", None))
        return plantillas.TemplateResponse(request, plantilla, contexto, status_code=estado)

    def ir_a(ruta: str) -> RedirectResponse:
        return RedirectResponse(ruta, status_code=303)

    def avisar(request: Request, texto: str, tipo: str = "ok") -> None:
        """Mensaje que se muestra una sola vez en la siguiente página."""
        request.session["aviso"] = {"tipo": tipo, "texto": texto}

    def sin_sesion(request: Request) -> bool:
        return not request.session.get("usuario")

    # ------------------------------------------------------------------ salud
    @app.get("/salud", response_class=PlainTextResponse)
    def salud():
        """Para Docker y el monitoreo: comprueba que la app y la base de datos responden.
        No revela datos: solo 'ok' o un 503."""
        try:
            with motor.connect() as conexion:
                conexion.execute(text("SELECT 1"))
        except Exception:
            return PlainTextResponse("base de datos no disponible", status_code=503)
        return "ok"

    # ------------------------------------------------------------------ autenticación
    @app.get("/login", response_class=HTMLResponse)
    def ver_login(request: Request):
        if not sin_sesion(request):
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
        if sin_sesion(request):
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
                      proximas=proximas, pendientes=pendientes, canceladas=canceladas,
                      recordatorios=recordatorios.recientes(10) if recordatorios else None)

    # ------------------------------------------------------------------ calendario
    @app.get("/calendario", response_class=HTMLResponse)
    def ver_calendario(request: Request, vista: str = "dia", fecha: str | None = None):
        if sin_sesion(request):
            return ir_a("/login")
        vista = vista if vista in ("dia", "semana", "mes") else "dia"
        dia = _leer_fecha(fecha, reloj().date())
        desde, hasta = cal.rango_vista(vista, dia)
        inicio_rango = datetime.combine(desde, time.min)
        fin_rango = datetime.combine(hasta, time.min)
        citas = agenda.citas_entre(inicio_rango, fin_rango)
        bloqueos = [b for b in agenda.listar_bloqueos(desde=inicio_rango)
                    if cal._dt(b["inicio"]) < fin_rango]
        horarios = agenda.obtener_horarios()
        anterior, siguiente = cal.navegacion(vista, dia)
        contexto = dict(seccion="calendario", vista=vista, dia=dia, hoy=reloj().date(),
                        anterior=anterior, siguiente=siguiente)
        if vista == "dia":
            contexto["filas"] = cal.filas_del_dia(dia, horarios[dia.weekday()], citas, bloqueos)
        elif vista == "semana":
            contexto["dias"] = cal.dias_de_la_semana(desde, horarios, citas, bloqueos)
        else:
            contexto["semanas"] = cal.semanas_del_mes(dia, citas, bloqueos, horarios)
        return render(request, "calendario.html", **contexto)

    # ------------------------------------------------------------------ citas
    @app.get("/citas", response_class=HTMLResponse)
    def lista_citas(request: Request, ver: str = "proximas"):
        if sin_sesion(request):
            return ir_a("/login")
        hoy = datetime.combine(reloj().date(), time.min)
        citas = agenda.citas_entre(hoy, hoy + timedelta(days=90),
                                   incluir_canceladas=(ver == "todas"))
        return render(request, "citas.html", seccion="citas", citas=citas, ver=ver)

    @app.get("/citas/horarios", response_class=HTMLResponse)
    def opciones_de_horario(request: Request, servicio_id: int = 0, fecha: str = "",
                            excluir: str = ""):
        """Fragmento HTML con los horarios libres. Lo pide HTMX al cambiar servicio o fecha."""
        if sin_sesion(request):
            return HTMLResponse("", status_code=401)
        turnos = []
        dia = _leer_fecha(fecha, None) if fecha else None
        if servicio_id and dia:
            cita = agenda.obtener_cita(excluir) if excluir else None
            turnos = agenda.turnos_disponibles(dia, servicio_id, validar_anticipacion=False,
                                               excluir_cita_id=cita["id"] if cita else None)
        return render(request, "_opciones_horas.html", turnos=turnos,
                      elegido_fecha=bool(servicio_id and dia))

    def form_nueva(request: Request, estado: int = 200, error: str | None = None, **valores):
        return render(request, "cita_nueva.html", estado, seccion="citas", error=error,
                      servicios=agenda.listar_servicios(), modalidades=MODALIDADES,
                      hoy=reloj().date(), valores=valores)

    @app.get("/citas/nueva", response_class=HTMLResponse)
    def nueva_cita(request: Request):
        if sin_sesion(request):
            return ir_a("/login")
        return form_nueva(request)

    @app.post("/citas/nueva", response_class=HTMLResponse)
    def crear_cita(request: Request, csrf: str = Form(""), nombre: str = Form(""),
                   telefono: str = Form(""), servicio_id: int = Form(0),
                   modalidad: str = Form(""), fecha: str = Form(""), hora: str = Form(""),
                   es_menor: bool = Form(False), representante: str = Form(""),
                   acepta_recordatorios: bool = Form(False)):
        if sin_sesion(request):
            return ir_a("/login")
        valores = dict(nombre=nombre, telefono=telefono, servicio_id=servicio_id,
                       modalidad=modalidad, fecha=fecha, es_menor=es_menor,
                       representante=representante, acepta_recordatorios=acepta_recordatorios)
        if not csrf_valido(request.session, csrf):
            return form_nueva(request, 403, "La página expiró. Vuelve a intentarlo.", **valores)
        try:
            tel = normalizar_telefono(telefono)
            if not nombre.strip():
                raise ValueError("Escribe el nombre del paciente.")
            if es_menor and not representante.strip():
                raise ValueError("Para un menor de edad, indica el nombre del representante.")
            if modalidad not in MODALIDADES:
                raise ValueError("Elige la modalidad.")
            inicio = datetime.strptime(f"{fecha} {hora}", "%Y-%m-%d %H:%M")
        except ValueError as e:
            texto = str(e) if "time data" not in str(e) else "Elige la fecha y el horario."
            return form_nueva(request, 400, texto, **valores)
        r = agenda.reservar(nombre=nombre, telefono=tel, servicio_id=servicio_id,
                            modalidad=modalidad, inicio=inicio, es_menor=es_menor,
                            representante=representante.strip() or None,
                            acepta_recordatorios=acepta_recordatorios, actor="profesional")
        if not r.ok:
            return form_nueva(request, 409, MENSAJES.get(r.motivo, r.motivo), **valores)
        avisar(request, f"Cita {r.codigo} registrada para el {fecha_larga(inicio)} a las "
                        f"{inicio:%H:%M}.")
        return ir_a(f"/citas/{r.codigo}")

    def pagina_cita(request: Request, codigo: str, estado: int = 200, error: str | None = None):
        cita = agenda.obtener_cita(codigo)
        if cita is None:
            return render(request, "no_encontrado.html", 404, seccion="citas")
        servicio = next((s for s in agenda.listar_servicios(solo_activos=False)
                         if s["nombre"] == cita["servicio"]), None)
        return render(request, "cita_detalle.html", estado, seccion="citas", cita=cita,
                      servicio=servicio, historial=agenda.historial(codigo),
                      hoy=reloj().date(), error=error)

    @app.get("/citas/{codigo}", response_class=HTMLResponse)
    def detalle_cita(request: Request, codigo: str):
        if sin_sesion(request):
            return ir_a("/login")
        return pagina_cita(request, codigo)

    @app.post("/citas/{codigo}/reprogramar", response_class=HTMLResponse)
    def reprogramar_cita(request: Request, codigo: str, csrf: str = Form(""),
                         fecha: str = Form(""), hora: str = Form("")):
        if sin_sesion(request):
            return ir_a("/login")
        if not csrf_valido(request.session, csrf):
            return pagina_cita(request, codigo, 403, "La página expiró. Vuelve a intentarlo.")
        try:
            nuevo = datetime.strptime(f"{fecha} {hora}", "%Y-%m-%d %H:%M")
        except ValueError:
            return pagina_cita(request, codigo, 400, "Elige la nueva fecha y el horario.")
        r = agenda.reprogramar(codigo, nuevo, actor="profesional")
        if not r.ok:
            return pagina_cita(request, codigo, 409, MENSAJES.get(r.motivo, r.motivo))
        avisar(request, f"Cita reprogramada para el {fecha_larga(nuevo)} a las {nuevo:%H:%M}.")
        return ir_a(f"/citas/{codigo}")

    @app.post("/citas/{codigo}/cancelar", response_class=HTMLResponse)
    def cancelar_cita(request: Request, codigo: str, csrf: str = Form(""),
                      motivo: str = Form(""), confirmo: bool = Form(False)):
        if sin_sesion(request):
            return ir_a("/login")
        if not csrf_valido(request.session, csrf):
            return pagina_cita(request, codigo, 403, "La página expiró. Vuelve a intentarlo.")
        if not confirmo:
            return pagina_cita(request, codigo, 400,
                               "Marca la casilla de confirmación para cancelar la cita.")
        r = agenda.cancelar(codigo, actor="profesional", motivo_cancelacion=motivo.strip() or None)
        if not r.ok:
            return pagina_cita(request, codigo, 409, MENSAJES.get(r.motivo, r.motivo))
        avisar(request, "Cita cancelada. El horario quedó libre.")
        return ir_a(f"/citas/{codigo}")

    # ------------------------------------------------------------------ webhook
    if cfg_whatsapp:
        app.include_router(crear_router(cfg_whatsapp, fabrica_agente or _fabrica_de_sofia(agenda),
                                        cliente_whatsapp, recordatorios.registrar_estado))
        logging.getLogger("whatsapp").info("Webhook de WhatsApp activo en /webhook")
    else:
        @app.api_route("/webhook", methods=["GET", "POST"])
        def webhook_desactivado():
            return PlainTextResponse("WhatsApp no está configurado en .env", status_code=503)

    app.state.agenda = agenda          # accesible para los tests y las próximas fases
    app.state.recordatorios = recordatorios
    return app


def __getattr__(nombre: str):
    """Crea 'app' solo cuando uvicorn la pide (así importar el módulo en los tests no
    exige SECRET_KEY ni crea la base de datos de desarrollo)."""
    if nombre == "app":
        return crear_app()
    raise AttributeError(nombre)
