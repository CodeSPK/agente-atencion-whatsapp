"""Lógica de la agenda: horarios laborales, bloqueos, disponibilidad y reservas.

Este módulo NO sabe nada de IA ni de WhatsApp. Recibe datos, aplica las reglas
del negocio y responde. Por eso se puede probar con pytest sin gastar saldo.
"""
import json
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Callable
from zoneinfo import ZoneInfo

ZONA_HORARIA = ZoneInfo("America/Guayaquil")
FORMATO = "%Y-%m-%d %H:%M"
MODALIDADES = ("Presencial", "Virtual")
TIPOS_BLOQUEO = ("personal", "vacaciones", "feriado")

# Motivos por los que un turno no se puede reservar (los lee el agente en la Fase 2a.4)
FUERA_DE_HORARIO = "fuera_de_horario"
ANTICIPACION_INSUFICIENTE = "anticipacion_insuficiente"
BLOQUEADO = "bloqueado"
OCUPADO = "ocupado"


@dataclass
class ResultadoReserva:
    ok: bool
    codigo: str | None = None
    estado: str | None = None
    motivo: str | None = None


def _fmt(dt: datetime) -> str:
    return dt.strftime(FORMATO)


def _hora_actual_local() -> datetime:
    """Hora actual de Ecuador, sin información de zona (así se guarda en la BD)."""
    return datetime.now(ZONA_HORARIA).replace(tzinfo=None, second=0, microsecond=0)


class Agenda:
    def __init__(
        self,
        conn: sqlite3.Connection,
        duracion_turno_min: int = 60,
        anticipacion_min_horas: int = 24,
        prefijo_codigo: str = "CITA",
        reloj: Callable[[], datetime] = _hora_actual_local,
    ):
        # 'reloj' se puede reemplazar en los tests para fijar "ahora" en una fecha conocida
        self.conn = conn
        self.turno = timedelta(minutes=duracion_turno_min)
        self.anticipacion = timedelta(hours=anticipacion_min_horas)
        self.prefijo = prefijo_codigo
        self.reloj = reloj

    # ------------------------------------------------------------------
    # Configuración (la usa la psicóloga desde el panel, Fase 2a.3)
    # ------------------------------------------------------------------
    def configurar_horario(self, dia_semana: int, franjas: list[tuple[str, str]]) -> None:
        """Reemplaza el horario de un día. dia_semana: 0=lunes … 6=domingo.

        Ejemplo: configurar_horario(0, [("09:00", "13:00"), ("15:00", "19:00")])
        Una lista vacía deja el día sin atención.
        """
        if not 0 <= dia_semana <= 6:
            raise ValueError("dia_semana debe estar entre 0 (lunes) y 6 (domingo)")
        for inicio, fin in franjas:
            if time.fromisoformat(inicio) >= time.fromisoformat(fin):
                raise ValueError(f"Franja inválida {inicio}-{fin}: el inicio debe ser antes del fin")
        with self.conn:  # transacción: o se aplica todo o nada
            self.conn.execute("DELETE FROM horarios_laborales WHERE dia_semana = ?", (dia_semana,))
            self.conn.executemany(
                "INSERT INTO horarios_laborales (dia_semana, hora_inicio, hora_fin) VALUES (?, ?, ?)",
                [(dia_semana, i, f) for i, f in franjas],
            )

    def agregar_bloqueo(
        self,
        inicio: datetime,
        fin: datetime,
        tipo: str,
        motivo: str | None = None,
        origen: str = "manual",
    ) -> int:
        """Bloquea un intervalo (horario personal, vacaciones o feriado). Devuelve su id."""
        if tipo not in TIPOS_BLOQUEO:
            raise ValueError(f"tipo debe ser uno de {TIPOS_BLOQUEO}")
        if inicio >= fin:
            raise ValueError("El inicio del bloqueo debe ser antes del fin")
        with self.conn:
            cur = self.conn.execute(
                "INSERT INTO bloqueos (inicio, fin, tipo, motivo, origen, creado_en) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (_fmt(inicio), _fmt(fin), tipo, motivo, origen, _fmt(self.reloj())),
            )
        return cur.lastrowid

    # ------------------------------------------------------------------
    # Disponibilidad
    # ------------------------------------------------------------------
    def _turnos_del_horario(self, fecha: date) -> list[datetime]:
        """Todos los turnos que caben en el horario laboral del día, sin filtrar."""
        franjas = self.conn.execute(
            "SELECT hora_inicio, hora_fin FROM horarios_laborales "
            "WHERE dia_semana = ? ORDER BY hora_inicio",
            (fecha.weekday(),),
        ).fetchall()
        turnos = []
        for franja in franjas:
            actual = datetime.combine(fecha, time.fromisoformat(franja["hora_inicio"]))
            limite = datetime.combine(fecha, time.fromisoformat(franja["hora_fin"]))
            while actual + self.turno <= limite:
                turnos.append(actual)
                actual += self.turno
        return turnos

    def _hay_cruce(self, tabla: str, inicio: datetime, filtro_extra: str = "") -> bool:
        """True si algún registro de la tabla se cruza con [inicio, inicio + turno)."""
        fin = inicio + self.turno
        fila = self.conn.execute(
            f"SELECT 1 FROM {tabla} WHERE inicio < ? AND fin > ? {filtro_extra} LIMIT 1",
            (_fmt(fin), _fmt(inicio)),
        ).fetchone()
        return fila is not None

    def motivo_no_disponible(self, inicio: datetime) -> str | None:
        """Devuelve por qué un turno no se puede reservar, o None si está libre."""
        if inicio not in self._turnos_del_horario(inicio.date()):
            return FUERA_DE_HORARIO
        if inicio < self.reloj() + self.anticipacion:
            return ANTICIPACION_INSUFICIENTE
        if self._hay_cruce("bloqueos", inicio):
            return BLOQUEADO
        if self._hay_cruce("citas", inicio, "AND estado <> 'Cancelada'"):
            return OCUPADO
        return None

    def turnos_disponibles(self, fecha: date) -> list[datetime]:
        """Turnos libres de un día: horario laboral − anticipación − bloqueos − citas activas."""
        return [t for t in self._turnos_del_horario(fecha) if self.motivo_no_disponible(t) is None]

    # ------------------------------------------------------------------
    # Reservas
    # ------------------------------------------------------------------
    def reservar(
        self,
        nombre: str,
        telefono: str,
        servicio: str,
        modalidad: str,
        inicio: datetime,
        es_menor: bool = False,
        actor: str = "paciente",
    ) -> ResultadoReserva:
        """Registra una cita. Solo devuelve ok=True si quedó guardada en la BD."""
        if modalidad not in MODALIDADES:
            raise ValueError(f"modalidad debe ser una de {MODALIDADES}")
        if not nombre.strip() or not telefono.strip() or not servicio.strip():
            raise ValueError("nombre, telefono y servicio son obligatorios")

        motivo = self.motivo_no_disponible(inicio)
        if motivo:
            return ResultadoReserva(ok=False, motivo=motivo)

        # Los menores quedan Pendiente: la psicóloga los revisa con el representante.
        estado = "Pendiente" if es_menor else "Confirmada"
        ahora = _fmt(self.reloj())
        try:
            with self.conn:  # cita + evento de historial en una sola transacción
                cur = self.conn.execute(
                    "INSERT INTO citas (nombre, telefono, servicio, modalidad, inicio, fin, "
                    "estado, es_menor, creado_en, actualizado_en) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (nombre.strip(), telefono.strip(), servicio.strip(), modalidad,
                     _fmt(inicio), _fmt(inicio + self.turno), estado, int(es_menor), ahora, ahora),
                )
                cita_id = cur.lastrowid
                codigo = f"{self.prefijo}-{cita_id:04d}"
                self.conn.execute("UPDATE citas SET codigo = ? WHERE id = ?", (codigo, cita_id))
                self._registrar_evento(cita_id, "creada", None,
                                       {"inicio": _fmt(inicio), "estado": estado}, actor, ahora)
        except sqlite3.IntegrityError:
            # Otro paciente reservó el mismo turno entre la verificación y el INSERT.
            # El índice único lo impidió: informamos "ocupado" en vez de duplicar.
            return ResultadoReserva(ok=False, motivo=OCUPADO)

        return ResultadoReserva(ok=True, codigo=codigo, estado=estado)

    def _registrar_evento(self, cita_id: int, accion: str, antes: dict | None,
                          despues: dict | None, actor: str, fecha: str) -> None:
        self.conn.execute(
            "INSERT INTO cita_eventos (cita_id, accion, antes, despues, actor, fecha) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (cita_id, accion,
             json.dumps(antes, ensure_ascii=False) if antes else None,
             json.dumps(despues, ensure_ascii=False) if despues else None,
             actor, fecha),
        )
