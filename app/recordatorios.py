"""Recordatorios automáticos de citas por WhatsApp.

Cada pocos minutos, procesar() busca las citas que necesitan recordatorio y lo envía.
No se "programa" una tarea por cita: el estado se calcula en cada revisión a partir de
la base de datos. Por eso, si una cita se cancela o se mueve, no hay nada que
"actualizar": la siguiente revisión ya ve la situación nueva.

Reglas:
- Solo citas Confirmadas o Reprogramadas (las Pendientes de menores esperan a la psicóloga).
- Solo pacientes que ACEPTARON recibir recordatorios (consentimiento registrado).
- 24 h antes: se omite si la cita se reservó/reprogramó con menos de 24 h, o si el
  paciente ya confirmó su asistencia.
- 2 h antes (opcional, configurable): se omite si la cita se reservó con menos de 2 h.
- Antes de enviar se vuelve a leer la cita: si cambió o se canceló, el aviso se omite.
- Los fallos temporales (sin red, error 5xx o 429) se reintentan hasta MAX_INTENTOS.
"""
import logging
from datetime import datetime, timedelta
from typing import Callable

from sqlalchemy import Engine, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.agenda.modelos import Cita, CitaEvento, Paciente, Recordatorio
from app.fechas import DIAS, MESES
from app.whatsapp.cliente import ResultadoEnvio

log = logging.getLogger("recordatorios")
ESTADOS_DE_CITA = ("Confirmada", "Reprogramada")
MAX_INTENTOS = 3
ORDEN_DE_ESTADOS = {"enviando": 0, "enviado": 1, "entregado": 2, "leido": 3}

# enviar(destino_whatsapp, parametros) -> ResultadoEnvio
Enviador = Callable[[str, list[str]], ResultadoEnvio]


def _dia_y_mes(dt: datetime) -> str:
    return f"{DIAS[dt.weekday()]} {dt.day} de {MESES[dt.month - 1]}"


class ServicioRecordatorios:
    def __init__(self, motor: Engine, agenda, enviar: Enviador,
                 reloj: Callable[[], datetime] | None = None):
        self.motor = motor
        self.agenda = agenda
        self.enviar = enviar
        self.reloj = reloj or (lambda: agenda.reloj())

    # ------------------------------------------------------------------ selección
    def _tipos_activos(self, cfg: dict) -> list[tuple[str, int]]:
        return [("24h", 24)] + ([("2h", 2)] if cfg["recordatorio_2h_activo"] else [])

    @staticmethod
    def _momentos_de_reserva(s: Session, ids: list[int]) -> dict[int, datetime]:
        """Cuándo se fijó la hora ACTUAL de cada cita (creación o última reprogramación).
        Se usa el historial porque confirmar asistencia también cambia 'actualizado_en'."""
        filas = s.execute(select(CitaEvento.cita_id, func.max(CitaEvento.fecha))
                          .where(CitaEvento.cita_id.in_(ids),
                                 CitaEvento.accion.in_(("creada", "reprogramada")))
                          .group_by(CitaEvento.cita_id))
        return dict(filas.all())

    def _corresponde(self, cita: Cita, reservada_en: datetime, tipo: str, horas: int,
                     ahora: datetime, cfg: dict) -> bool:
        if ahora < cita.inicio - timedelta(hours=horas) or ahora >= cita.inicio:
            return False                                   # todavía no es momento / ya pasó
        if reservada_en > cita.inicio - timedelta(hours=horas):
            return False                                   # la reservó hace poco: ya lo sabe
        if tipo == "24h":
            if cita.asistencia_confirmada:
                return False
            if cfg["recordatorio_2h_activo"] and ahora >= cita.inicio - timedelta(hours=2):
                return False                               # ya le toca el de 2 h
        return True

    def pendientes(self) -> list[tuple[int, str, datetime]]:
        """(cita_id, tipo, inicio) de los recordatorios que corresponde enviar ahora."""
        cfg = self.agenda.obtener_config()
        if not cfg["recordatorios_activos"]:
            return []
        ahora = self.reloj()
        with Session(self.motor) as s:
            citas = s.scalars(
                select(Cita).join(Paciente)
                .where(Cita.estado.in_(ESTADOS_DE_CITA),
                       Paciente.acepta_recordatorios.is_(True),
                       Cita.inicio > ahora, Cita.inicio <= ahora + timedelta(hours=24))
                .order_by(Cita.inicio)).all()
            ya_hechos = {
                (r.cita_id, r.tipo, r.inicio_cita) for r in s.scalars(
                    select(Recordatorio).where(Recordatorio.cita_id.in_([c.id for c in citas])))
                if not (r.estado == "fallido" and r.reintentable and r.intentos < MAX_INTENTOS)}
            reservas = self._momentos_de_reserva(s, [c.id for c in citas])
            return [(c.id, tipo, c.inicio) for c in citas
                    for tipo, horas in self._tipos_activos(cfg)
                    if (c.id, tipo, c.inicio) not in ya_hechos
                    and self._corresponde(c, reservas.get(c.id, c.creado_en), tipo, horas,
                                          ahora, cfg)]

    # ------------------------------------------------------------------ envío
    def procesar(self) -> dict:
        """Envía todos los recordatorios que correspondan. Devuelve un resumen."""
        resumen = {"enviados": 0, "fallidos": 0, "omitidos": 0}
        for cita_id, tipo, inicio in self.pendientes():
            resultado = self._enviar(cita_id, tipo, inicio)
            if resultado:
                resumen[resultado] += 1
        if any(resumen.values()):
            log.info("Recordatorios: %s", resumen)
        return resumen

    def _reservar(self, cita_id: int, tipo: str, inicio: datetime) -> int | None:
        """Crea (o retoma para reintentar) la fila del recordatorio en estado 'enviando'.
        Devuelve su id, o None si ya lo está procesando/enviado otro."""
        ahora = self.reloj()
        with Session(self.motor) as s:
            existente = s.scalar(select(Recordatorio).where(
                Recordatorio.cita_id == cita_id, Recordatorio.tipo == tipo,
                Recordatorio.inicio_cita == inicio))
            if existente is None:
                nuevo = Recordatorio(cita_id=cita_id, tipo=tipo, inicio_cita=inicio,
                                     estado="enviando", intentos=0, creado_en=ahora)
                s.add(nuevo)
                try:
                    s.commit()          # la clave única impide duplicados
                except IntegrityError:
                    return None
                return nuevo.id
            # Reintento: solo si sigue 'fallido' y reintentable (actualización atómica)
            tomado = s.execute(
                update(Recordatorio)
                .where(Recordatorio.id == existente.id, Recordatorio.estado == "fallido",
                       Recordatorio.reintentable.is_(True),
                       Recordatorio.intentos < MAX_INTENTOS)
                .values(estado="enviando")).rowcount
            s.commit()
            return existente.id if tomado else None

    def _enviar(self, cita_id: int, tipo: str, inicio: datetime) -> str | None:
        rec_id = self._reservar(cita_id, tipo, inicio)
        if rec_id is None:
            return None
        with Session(self.motor) as s:
            rec = s.get(Recordatorio, rec_id)
            cita = s.get(Cita, cita_id)
            # Se vuelve a leer la cita justo antes de enviar
            if (cita is None or cita.estado not in ESTADOS_DE_CITA or cita.inicio != inicio
                    or not cita.paciente.acepta_recordatorios):
                rec.estado = "omitido"
                s.commit()
                return "omitidos"
            parametros = [cita.paciente.nombre.split()[0], cita.servicio.nombre,
                          _dia_y_mes(cita.inicio), f"{cita.inicio:%H:%M}", cita.modalidad.lower()]
            destino = cita.paciente.telefono.lstrip("+")
        resultado = self.enviar(destino, parametros)       # fuera de la sesión: puede tardar
        with Session(self.motor) as s:
            rec = s.get(Recordatorio, rec_id)
            rec.intentos += 1
            if resultado.ok:
                rec.estado, rec.enviado_en = "enviado", self.reloj()
                rec.wa_message_id, rec.ultimo_error, rec.reintentable = resultado.wa_message_id, None, False
            else:
                rec.estado, rec.ultimo_error = "fallido", (resultado.error or "")[:300]
                rec.reintentable = resultado.reintentable
            s.commit()
        return "enviados" if resultado.ok else "fallidos"

    # ------------------------------------------------------------------ estados de Meta
    def registrar_estado(self, evento: dict) -> None:
        """Actualiza el recordatorio con el estado que informa Meta (sent/delivered/read/failed)."""
        wamid, estado = evento.get("id"), evento.get("status")
        if not wamid or not estado:
            return
        with Session(self.motor) as s:
            rec = s.scalar(select(Recordatorio).where(Recordatorio.wa_message_id == wamid))
            if rec is None:
                return              # no es un recordatorio (p. ej. una respuesta del agente)
            ahora = self.reloj()
            if estado == "failed":
                errores = evento.get("errors") or [{}]
                rec.estado, rec.reintentable = "fallido", False
                rec.ultimo_error = str(errores[0].get("title") or errores[0].get("message") or
                                       "Falló la entrega")[:300]
            elif estado in ("delivered", "read"):
                nuevo = "entregado" if estado == "delivered" else "leido"
                if ORDEN_DE_ESTADOS.get(nuevo, 0) > ORDEN_DE_ESTADOS.get(rec.estado, -1):
                    rec.estado = nuevo          # nunca retrocede (los avisos pueden llegar desordenados)
                rec.entregado_en = rec.entregado_en or ahora
                if estado == "read":
                    rec.leido_en = rec.leido_en or ahora
            s.commit()

    # ------------------------------------------------------------------ consultas
    def recientes(self, limite: int = 20) -> list[dict]:
        """Para el panel: últimos recordatorios con su estado."""
        with Session(self.motor) as s:
            filas = s.scalars(select(Recordatorio).order_by(Recordatorio.id.desc()).limit(limite))
            return [{"codigo": r.cita.codigo, "paciente": r.cita.paciente.nombre, "tipo": r.tipo,
                     "inicio_cita": r.inicio_cita.strftime("%Y-%m-%d %H:%M"), "estado": r.estado,
                     "intentos": r.intentos, "error": r.ultimo_error} for r in filas]


def recordatorios_recientes(motor: Engine, telefono: str, ahora: datetime,
                            horas: int = 48) -> list[dict]:
    """Recordatorios enviados a un teléfono en las últimas horas (contexto para el agente)."""
    with Session(motor) as s:
        filas = s.scalars(
            select(Recordatorio).join(Cita).join(Paciente)
            .where(Paciente.telefono == telefono, Recordatorio.enviado_en.is_not(None),
                   Recordatorio.enviado_en >= ahora - timedelta(hours=horas),
                   Cita.estado != "Cancelada")
            .order_by(Recordatorio.enviado_en))
        return [{"codigo": r.cita.codigo, "cuando": f"{_dia_y_mes(r.inicio_cita)} a las "
                 f"{r.inicio_cita:%H:%M}"} for r in filas]
