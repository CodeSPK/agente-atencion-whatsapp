"""Lógica de la agenda: configuración, servicios, horarios, bloqueos, disponibilidad y citas.

Este módulo NO sabe nada de IA, WhatsApp ni del panel web. Recibe datos, aplica las
reglas del negocio y responde. Por eso se prueba con pytest sin gastar saldo.

Cómo se evita la doble reserva con duraciones distintas:
    La agenda se divide en bloques de BLOQUE_MIN minutos. Cada cita activa ocupa
    los bloques que necesita (duración del servicio + margen) en la tabla
    citas_bloques, cuyo 'inicio' es único. Si dos citas comparten un solo bloque,
    la base de datos rechaza la segunda, aunque el código tuviera un error.
"""
import json
import math
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Callable
from zoneinfo import ZoneInfo

from sqlalchemy import Engine, delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.agenda.modelos import (
    Bloqueo, Cita, CitaBloque, CitaEvento, Configuracion, HorarioLaboral, Paciente, Servicio,
)

ZONA_HORARIA = ZoneInfo("America/Guayaquil")
FORMATO = "%Y-%m-%d %H:%M"
BLOQUE_MIN = 30          # tamaño del bloque de agenda. NO se edita desde el panel:
BLOQUE = timedelta(minutes=BLOQUE_MIN)   # cambiarlo con citas existentes las invalidaría.

MODALIDADES = ("Presencial", "Virtual")
TIPOS_BLOQUEO = ("personal", "vacaciones", "feriado")
ACTORES = ("paciente", "profesional", "sistema")

# Configuración editable desde el panel (se guarda como texto en la tabla configuracion)
CONFIG_POR_DEFECTO = {
    "anticipacion_horas": "24",     # anticipación mínima para que el PACIENTE reserve/modifique
    "margen_min": "10",             # descanso entre sesiones
    "intervalo_inicio_min": "60",   # cada cuánto se ofrecen horarios (múltiplo de BLOQUE_MIN)
    "prefijo_codigo": "CITA",       # códigos tipo CITA-0001
    "recordatorios_activos": "1",   # interruptor general de recordatorios por WhatsApp
    "recordatorio_2h_activo": "0",  # segundo recordatorio 2 h antes (opcional)
}
CLAVES_SI_NO = ("recordatorios_activos", "recordatorio_2h_activo")

# Motivos de rechazo (los usa el agente para explicar al paciente qué pasó)
FUERA_DE_HORARIO = "fuera_de_horario"
ANTICIPACION_INSUFICIENTE = "anticipacion_insuficiente"
BLOQUEADO = "bloqueado"
OCUPADO = "ocupado"
SERVICIO_NO_DISPONIBLE = "servicio_no_disponible"
NO_ENCONTRADA = "no_encontrada"      # no existe, o no pertenece a ese teléfono
CITA_CANCELADA = "cita_cancelada"
FUERA_DE_PLAZO = "fuera_de_plazo"    # faltan menos horas que la anticipación mínima
MISMO_HORARIO = "mismo_horario"


@dataclass
class ResultadoReserva:
    ok: bool
    codigo: str | None = None
    estado: str | None = None
    motivo: str | None = None


@dataclass
class ResultadoBloqueo:
    ok: bool
    id: int | None = None
    citas_afectadas: list[dict] = field(default_factory=list)


def _fmt(dt: datetime) -> str:
    return dt.strftime(FORMATO)


def _hora_actual_local() -> datetime:
    """Hora actual de Ecuador, sin zona horaria (así se guarda en la BD)."""
    return datetime.now(ZONA_HORARIA).replace(tzinfo=None, second=0, microsecond=0)


def _cita_a_dict(c: Cita) -> dict:
    return {
        "id": c.id,
        "codigo": c.codigo,
        "paciente": c.paciente.nombre,
        "telefono": c.paciente.telefono,
        "es_menor": c.paciente.es_menor,
        "representante": c.paciente.representante,
        "servicio": c.servicio.nombre,
        "modalidad": c.modalidad,
        "inicio": _fmt(c.inicio),
        "fin": _fmt(c.fin),
        "estado": c.estado,
        "asistencia_confirmada": c.asistencia_confirmada,
    }


class Agenda:
    def __init__(self, motor: Engine, reloj: Callable[[], datetime] = _hora_actual_local):
        # 'reloj' se reemplaza en los tests para fijar "ahora" en una fecha conocida
        self.motor = motor
        self.reloj = reloj

    # ==================================================================
    # Configuración
    # ==================================================================
    def obtener_config(self) -> dict:
        with Session(self.motor) as s:
            guardada = {c.clave: c.valor for c in s.scalars(select(Configuracion))}
        datos = {**CONFIG_POR_DEFECTO, **guardada}
        return {
            "anticipacion_horas": int(datos["anticipacion_horas"]),
            "margen_min": int(datos["margen_min"]),
            "intervalo_inicio_min": int(datos["intervalo_inicio_min"]),
            "prefijo_codigo": datos["prefijo_codigo"],
            "recordatorios_activos": datos["recordatorios_activos"] == "1",
            "recordatorio_2h_activo": datos["recordatorio_2h_activo"] == "1",
        }

    def actualizar_config(self, clave: str, valor) -> None:
        if clave not in CONFIG_POR_DEFECTO:
            raise ValueError(f"Clave desconocida: {clave}")
        if clave in CLAVES_SI_NO:
            valor = "1" if valor in (True, 1, "1", "si", "sí", "true") else "0"
        elif clave != "prefijo_codigo":
            numero = int(valor)
            if numero < 0 or (clave != "margen_min" and numero == 0):
                raise ValueError(f"{clave} debe ser un número positivo")
            if clave == "intervalo_inicio_min" and numero % BLOQUE_MIN:
                raise ValueError(f"intervalo_inicio_min debe ser múltiplo de {BLOQUE_MIN}")
        with Session(self.motor) as s, s.begin():
            s.merge(Configuracion(clave=clave, valor=str(valor)))

    # ==================================================================
    # Servicios
    # ==================================================================
    def crear_servicio(self, nombre: str, duracion_min: int, precio: float) -> int:
        if duracion_min <= 0:
            raise ValueError("La duración debe ser mayor a 0")
        with Session(self.motor) as s, s.begin():
            servicio = Servicio(nombre=nombre.strip(), duracion_min=duracion_min, precio=precio)
            s.add(servicio)
            s.flush()
            return servicio.id

    def listar_servicios(self, solo_activos: bool = True) -> list[dict]:
        with Session(self.motor) as s:
            consulta = select(Servicio).order_by(Servicio.id)
            if solo_activos:
                consulta = consulta.where(Servicio.activo.is_(True))
            return [{"id": x.id, "nombre": x.nombre, "duracion_min": x.duracion_min,
                     "precio": float(x.precio), "activo": x.activo} for x in s.scalars(consulta)]

    # ==================================================================
    # Horarios laborales
    # ==================================================================
    def configurar_horario(self, dia_semana: int, franjas: list[tuple[str, str]]) -> None:
        """Reemplaza el horario de un día. dia_semana: 0=lunes … 6=domingo.
        Una lista vacía deja el día sin atención."""
        if not 0 <= dia_semana <= 6:
            raise ValueError("dia_semana debe estar entre 0 (lunes) y 6 (domingo)")
        convertidas = [(time.fromisoformat(i), time.fromisoformat(f)) for i, f in franjas]
        for inicio, fin in convertidas:
            if inicio >= fin:
                raise ValueError(f"Franja inválida {inicio}-{fin}: el inicio debe ser antes del fin")
        with Session(self.motor) as s, s.begin():
            s.execute(delete(HorarioLaboral).where(HorarioLaboral.dia_semana == dia_semana))
            s.add_all(HorarioLaboral(dia_semana=dia_semana, hora_inicio=i, hora_fin=f)
                      for i, f in convertidas)

    # ==================================================================
    # Bloqueos (horario personal, descansos, vacaciones, feriados)
    # ==================================================================
    def citas_entre(self, desde: datetime, hasta: datetime,
                    incluir_canceladas: bool = False) -> list[dict]:
        """Citas que se cruzan con [desde, hasta). La usa el panel (vista día/semana/mes)."""
        with Session(self.motor) as s:
            consulta = (select(Cita).where(Cita.inicio < hasta, Cita.fin > desde)
                        .order_by(Cita.inicio))
            if not incluir_canceladas:
                consulta = consulta.where(Cita.estado != "Cancelada")
            return [_cita_a_dict(c) for c in s.scalars(consulta)]

    def agregar_bloqueo(self, inicio: datetime, fin: datetime, tipo: str,
                        motivo: str | None = None, origen: str = "manual") -> ResultadoBloqueo:
        """Bloquea un intervalo. Si hay citas activas dentro, NO guarda nada y devuelve
        la lista para que la psicóloga decida (reprogramar o cancelar cada una)."""
        if tipo not in TIPOS_BLOQUEO:
            raise ValueError(f"tipo debe ser uno de {TIPOS_BLOQUEO}")
        if inicio >= fin:
            raise ValueError("El inicio del bloqueo debe ser antes del fin")
        afectadas = self.citas_entre(inicio, fin)
        if afectadas:
            return ResultadoBloqueo(ok=False, citas_afectadas=afectadas)
        with Session(self.motor) as s, s.begin():
            bloqueo = Bloqueo(inicio=inicio, fin=fin, tipo=tipo, motivo=motivo,
                              origen=origen, creado_en=self.reloj())
            s.add(bloqueo)
            s.flush()
            return ResultadoBloqueo(ok=True, id=bloqueo.id)

    def listar_bloqueos(self, desde: datetime | None = None) -> list[dict]:
        with Session(self.motor) as s:
            consulta = select(Bloqueo).order_by(Bloqueo.inicio)
            if desde:
                consulta = consulta.where(Bloqueo.fin > desde)
            return [{"id": b.id, "inicio": _fmt(b.inicio), "fin": _fmt(b.fin), "tipo": b.tipo,
                     "motivo": b.motivo, "origen": b.origen} for b in s.scalars(consulta)]

    def eliminar_bloqueo(self, bloqueo_id: int) -> bool:
        with Session(self.motor) as s, s.begin():
            return s.execute(delete(Bloqueo).where(Bloqueo.id == bloqueo_id)).rowcount > 0

    # ==================================================================
    # Disponibilidad
    # ==================================================================
    @staticmethod
    def _bloques_de(inicio: datetime, servicio: Servicio, margen_min: int) -> list[datetime]:
        """Bloques que ocupa una cita: duración del servicio + margen, redondeado hacia arriba."""
        cantidad = math.ceil((servicio.duracion_min + margen_min) / BLOQUE_MIN)
        return [inicio + BLOQUE * i for i in range(cantidad)]

    def _inicios_del_horario(self, s: Session, fecha: date, servicio: Servicio,
                             cfg: dict) -> list[datetime]:
        """Horarios de inicio posibles en el día, según el horario laboral y la duración."""
        franjas = s.scalars(select(HorarioLaboral)
                            .where(HorarioLaboral.dia_semana == fecha.weekday())
                            .order_by(HorarioLaboral.hora_inicio))
        ocupacion = BLOQUE * len(self._bloques_de(datetime.min, servicio, cfg["margen_min"]))
        paso = timedelta(minutes=cfg["intervalo_inicio_min"])
        inicios = []
        for franja in franjas:
            actual = datetime.combine(fecha, franja.hora_inicio)
            limite = datetime.combine(fecha, franja.hora_fin)
            while actual + ocupacion <= limite:
                inicios.append(actual)
                actual += paso
        return inicios

    def _motivo(self, s: Session, inicio: datetime, servicio: Servicio, cfg: dict,
                validar_anticipacion: bool, excluir_cita_id: int | None = None) -> str | None:
        if inicio not in self._inicios_del_horario(s, inicio.date(), servicio, cfg):
            return FUERA_DE_HORARIO
        if validar_anticipacion and inicio < self.reloj() + timedelta(hours=cfg["anticipacion_horas"]):
            return ANTICIPACION_INSUFICIENTE
        bloques = self._bloques_de(inicio, servicio, cfg["margen_min"])
        fin_ocupacion = bloques[-1] + BLOQUE
        if s.scalar(select(Bloqueo.id).where(Bloqueo.inicio < fin_ocupacion,
                                             Bloqueo.fin > inicio).limit(1)):
            return BLOQUEADO
        ocupados = select(CitaBloque.id).where(CitaBloque.inicio.in_(bloques))
        if excluir_cita_id is not None:
            ocupados = ocupados.where(CitaBloque.cita_id != excluir_cita_id)
        if s.scalar(ocupados.limit(1)):
            return OCUPADO
        return None

    def motivo_no_disponible(self, inicio: datetime, servicio_id: int,
                             validar_anticipacion: bool = True) -> str | None:
        """Por qué no se puede reservar ese horario para ese servicio, o None si está libre."""
        with Session(self.motor) as s:
            servicio = s.get(Servicio, servicio_id)
            if servicio is None or not servicio.activo:
                return SERVICIO_NO_DISPONIBLE
            return self._motivo(s, inicio, servicio, self.obtener_config(), validar_anticipacion)

    def turnos_disponibles(self, fecha: date, servicio_id: int, validar_anticipacion: bool = True,
                           excluir_cita_id: int | None = None) -> list[datetime]:
        """Horarios libres de un día para un servicio (respeta su duración).

        validar_anticipacion=False: vista de la profesional (puede agendar con menos de
        24 h, pero nunca en el pasado). excluir_cita_id: al reprogramar, los bloques de
        la propia cita no cuentan como ocupados.
        """
        cfg = self.obtener_config()
        ahora = self.reloj()
        with Session(self.motor) as s:
            servicio = s.get(Servicio, servicio_id)
            if servicio is None or not servicio.activo:
                return []
            return [t for t in self._inicios_del_horario(s, fecha, servicio, cfg)
                    if t >= ahora
                    and self._motivo(s, t, servicio, cfg, validar_anticipacion,
                                     excluir_cita_id) is None]

    def obtener_horarios(self) -> dict[int, list[tuple[time, time]]]:
        """Horario laboral de toda la semana: {0: [(09:00, 13:00), (15:00, 19:00)], …}."""
        horarios: dict[int, list[tuple[time, time]]] = {d: [] for d in range(7)}
        with Session(self.motor) as s:
            for h in s.scalars(select(HorarioLaboral).order_by(HorarioLaboral.hora_inicio)):
                horarios[h.dia_semana].append((h.hora_inicio, h.hora_fin))
        return horarios

    def obtener_cita(self, codigo: str) -> dict | None:
        """Detalle de una cita (vista de la profesional, sin validar teléfono)."""
        with Session(self.motor) as s:
            cita = s.scalar(select(Cita).where(Cita.codigo == codigo))
            return _cita_a_dict(cita) if cita else None

    # ==================================================================
    # Reservas
    # ==================================================================
    def reservar(self, nombre: str, telefono: str, servicio_id: int, modalidad: str,
                 inicio: datetime, es_menor: bool = False, representante: str | None = None,
                 acepta_recordatorios: bool = False, actor: str = "paciente") -> ResultadoReserva:
        """Registra una cita. Solo devuelve ok=True si quedó guardada en la BD.
        La profesional (actor='profesional') puede crear citas con menos anticipación."""
        if modalidad not in MODALIDADES:
            raise ValueError(f"modalidad debe ser una de {MODALIDADES}")
        if actor not in ACTORES:
            raise ValueError(f"actor debe ser uno de {ACTORES}")
        if not nombre.strip() or not telefono.strip():
            raise ValueError("nombre y telefono son obligatorios")

        motivo = self.motivo_no_disponible(inicio, servicio_id,
                                           validar_anticipacion=(actor == "paciente"))
        if motivo:
            return ResultadoReserva(ok=False, motivo=motivo)

        cfg = self.obtener_config()
        ahora = self.reloj()
        estado = "Pendiente" if es_menor else "Confirmada"   # menores: los revisa la psicóloga
        with Session(self.motor) as s:
            try:
                servicio = s.get(Servicio, servicio_id)
                paciente = self._buscar_o_crear_paciente(
                    s, nombre, telefono, es_menor, representante, acepta_recordatorios, ahora)
                cita = Cita(paciente=paciente, servicio=servicio, modalidad=modalidad,
                            inicio=inicio, fin=inicio + timedelta(minutes=servicio.duracion_min),
                            estado=estado, creado_en=ahora, actualizado_en=ahora)
                cita.bloques = [CitaBloque(inicio=b)
                                for b in self._bloques_de(inicio, servicio, cfg["margen_min"])]
                s.add(cita)
                s.flush()   # aquí la BD valida los bloques únicos y asigna el id
                cita.codigo = f"{cfg['prefijo_codigo']}-{cita.id:04d}"
                self._evento(s, cita, "creada", None, {"inicio": _fmt(inicio), "estado": estado},
                             actor, ahora)
                s.commit()
                return ResultadoReserva(ok=True, codigo=cita.codigo, estado=estado)
            except IntegrityError:
                # Otra reserva tomó el horario entre la verificación y el guardado.
                s.rollback()
                return ResultadoReserva(ok=False, motivo=OCUPADO)

    @staticmethod
    def _buscar_o_crear_paciente(s: Session, nombre: str, telefono: str, es_menor: bool,
                                 representante: str | None, acepta: bool,
                                 ahora: datetime) -> Paciente:
        paciente = s.scalar(select(Paciente).where(
            Paciente.telefono == telefono.strip(),
            func.lower(Paciente.nombre) == nombre.strip().lower()))
        if paciente is None:
            paciente = Paciente(nombre=nombre.strip(), telefono=telefono.strip(),
                                es_menor=es_menor, representante=representante, creado_en=ahora)
            s.add(paciente)
        if acepta and not paciente.acepta_recordatorios:
            paciente.acepta_recordatorios = True
            paciente.consentimiento_en = ahora      # se registra CUÁNDO aceptó
        return paciente

    # ==================================================================
    # Consultas, reprogramación, cancelación y asistencia
    # ==================================================================
    def buscar_citas(self, telefono: str) -> list[dict]:
        """Citas activas y futuras asociadas a un teléfono."""
        with Session(self.motor) as s:
            citas = s.scalars(
                select(Cita).join(Paciente)
                .where(Paciente.telefono == telefono.strip(), Cita.estado != "Cancelada",
                       Cita.inicio >= self.reloj())
                .order_by(Cita.inicio))
            return [_cita_a_dict(c) for c in citas]

    def _cita_gestionable(self, s: Session, codigo: str, telefono: str | None, actor: str,
                          validar_plazo: bool = True):
        """Busca la cita y valida permisos. Devuelve (cita, motivo_de_rechazo)."""
        if actor not in ACTORES:
            raise ValueError(f"actor debe ser uno de {ACTORES}")
        cita = s.scalar(select(Cita).where(Cita.codigo == codigo))
        # Si el teléfono no coincide respondemos igual que si no existiera:
        # así nadie puede descubrir citas ajenas probando códigos.
        if cita is None or (actor == "paciente" and cita.paciente.telefono != (telefono or "").strip()):
            return None, NO_ENCONTRADA
        if cita.estado == "Cancelada":
            return cita, CITA_CANCELADA
        horas = self.obtener_config()["anticipacion_horas"]
        if validar_plazo and actor == "paciente" and cita.inicio < self.reloj() + timedelta(hours=horas):
            return cita, FUERA_DE_PLAZO
        return cita, None

    def reprogramar(self, codigo: str, nuevo_inicio: datetime, telefono: str | None = None,
                    actor: str = "paciente") -> ResultadoReserva:
        """Mueve una cita. Si algo falla, la reserva original queda intacta (transacción)."""
        cfg = self.obtener_config()
        with Session(self.motor) as s:
            cita, motivo = self._cita_gestionable(s, codigo, telefono, actor)
            if motivo:
                return ResultadoReserva(ok=False, codigo=codigo, motivo=motivo)
            if nuevo_inicio == cita.inicio:
                return ResultadoReserva(ok=False, codigo=codigo, motivo=MISMO_HORARIO)
            motivo = self._motivo(s, nuevo_inicio, cita.servicio, cfg,
                                  validar_anticipacion=(actor == "paciente"),
                                  excluir_cita_id=cita.id)
            if motivo:
                return ResultadoReserva(ok=False, codigo=codigo, motivo=motivo)

            antes = {"inicio": _fmt(cita.inicio), "estado": cita.estado}
            estado = "Pendiente" if cita.estado == "Pendiente" else "Reprogramada"
            ahora = self.reloj()
            try:
                cita.bloques.clear()
                s.flush()       # libera los bloques anteriores antes de tomar los nuevos
                cita.bloques = [CitaBloque(inicio=b) for b in
                                self._bloques_de(nuevo_inicio, cita.servicio, cfg["margen_min"])]
                cita.inicio = nuevo_inicio
                cita.fin = nuevo_inicio + timedelta(minutes=cita.servicio.duracion_min)
                cita.estado = estado
                cita.asistencia_confirmada = False   # nueva hora: debe confirmar de nuevo
                cita.actualizado_en = ahora
                s.flush()
                self._evento(s, cita, "reprogramada", antes,
                             {"inicio": _fmt(nuevo_inicio), "estado": estado}, actor, ahora)
                s.commit()
                return ResultadoReserva(ok=True, codigo=codigo, estado=estado)
            except IntegrityError:
                s.rollback()    # deshace TODO: la cita vuelve a su horario original
                return ResultadoReserva(ok=False, codigo=codigo, motivo=OCUPADO)

    def cancelar(self, codigo: str, telefono: str | None = None, actor: str = "paciente",
                 motivo_cancelacion: str | None = None) -> ResultadoReserva:
        """Cancela una cita. NO la borra: queda registrada como 'Cancelada' y libera el horario."""
        with Session(self.motor) as s:
            cita, motivo = self._cita_gestionable(s, codigo, telefono, actor)
            if motivo:
                return ResultadoReserva(ok=False, codigo=codigo, motivo=motivo)
            ahora = self.reloj()
            antes = {"inicio": _fmt(cita.inicio), "estado": cita.estado}
            cita.estado = "Cancelada"
            cita.bloques.clear()     # libera el horario
            cita.actualizado_en = ahora
            despues = {"estado": "Cancelada"}
            if motivo_cancelacion:
                despues["motivo"] = motivo_cancelacion
            self._evento(s, cita, "cancelada", antes, despues, actor, ahora)
            s.commit()
            return ResultadoReserva(ok=True, codigo=codigo, estado="Cancelada")

    def confirmar_asistencia(self, codigo: str, telefono: str | None = None,
                             actor: str = "paciente") -> ResultadoReserva:
        """El paciente confirma que asistirá (p. ej. al responder un recordatorio).
        No aplica el plazo de 24 h: el recordatorio puede llegar 2 h antes."""
        with Session(self.motor) as s:
            cita, motivo = self._cita_gestionable(s, codigo, telefono, actor, validar_plazo=False)
            if motivo:
                return ResultadoReserva(ok=False, codigo=codigo, motivo=motivo)
            ahora = self.reloj()
            cita.asistencia_confirmada = True
            cita.actualizado_en = ahora
            self._evento(s, cita, "modificada", {"asistencia_confirmada": False},
                         {"asistencia_confirmada": True}, actor, ahora)
            s.commit()
            return ResultadoReserva(ok=True, codigo=codigo, estado=cita.estado)

    def historial(self, codigo: str) -> list[dict]:
        """Todos los cambios de una cita, del más antiguo al más reciente."""
        with Session(self.motor) as s:
            eventos = s.scalars(select(CitaEvento).join(Cita, Cita.id == CitaEvento.cita_id)
                                .where(Cita.codigo == codigo).order_by(CitaEvento.id))
            return [{"fecha": _fmt(e.fecha), "accion": e.accion, "actor": e.actor,
                     "antes": json.loads(e.antes) if e.antes else None,
                     "despues": json.loads(e.despues) if e.despues else None}
                    for e in eventos]

    @staticmethod
    def _evento(s: Session, cita: Cita, accion: str, antes: dict | None,
                despues: dict | None, actor: str, fecha: datetime) -> None:
        s.add(CitaEvento(
            cita_id=cita.id, accion=accion, actor=actor, fecha=fecha,
            antes=json.dumps(antes, ensure_ascii=False) if antes else None,
            despues=json.dumps(despues, ensure_ascii=False) if despues else None))
