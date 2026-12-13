"""Modelos de la base de datos (SQLAlchemy 2.0).

El mismo código funciona con SQLite (desarrollo y tests) y PostgreSQL (producción).

Convención de fechas: todas las fechas son hora local de America/Guayaquil sin
zona horaria (Ecuador no tiene horario de verano, así que no hay horas ambiguas).
"""
from datetime import datetime, time

from sqlalchemy import (
    Boolean, CheckConstraint, DateTime, ForeignKey, Integer, Numeric, String, Text, Time,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


class Configuracion(Base):
    """Parámetros que la psicóloga puede cambiar desde el panel (clave -> valor)."""
    __tablename__ = "configuracion"
    clave: Mapped[str] = mapped_column(String(50), primary_key=True)
    valor: Mapped[str] = mapped_column(String(200))


class Servicio(Base):
    __tablename__ = "servicios"
    id: Mapped[int] = mapped_column(primary_key=True)
    nombre: Mapped[str] = mapped_column(String(120), unique=True)
    duracion_min: Mapped[int] = mapped_column(Integer)
    precio: Mapped[float] = mapped_column(Numeric(8, 2))
    activo: Mapped[bool] = mapped_column(Boolean, default=True)
    __table_args__ = (CheckConstraint("duracion_min > 0", name="ck_servicio_duracion"),)


class HorarioLaboral(Base):
    __tablename__ = "horarios_laborales"
    id: Mapped[int] = mapped_column(primary_key=True)
    dia_semana: Mapped[int] = mapped_column(Integer)          # 0 = lunes … 6 = domingo
    hora_inicio: Mapped[time] = mapped_column(Time)
    hora_fin: Mapped[time] = mapped_column(Time)
    __table_args__ = (
        CheckConstraint("dia_semana BETWEEN 0 AND 6", name="ck_horario_dia"),
        CheckConstraint("hora_inicio < hora_fin", name="ck_horario_orden"),
    )


class Bloqueo(Base):
    __tablename__ = "bloqueos"
    id: Mapped[int] = mapped_column(primary_key=True)
    inicio: Mapped[datetime] = mapped_column(DateTime, index=True)
    fin: Mapped[datetime] = mapped_column(DateTime)
    tipo: Mapped[str] = mapped_column(String(20))             # personal | vacaciones | feriado
    motivo: Mapped[str | None] = mapped_column(String(200))
    origen: Mapped[str] = mapped_column(String(10), default="manual")   # manual | google
    creado_en: Mapped[datetime] = mapped_column(DateTime)
    __table_args__ = (
        CheckConstraint("inicio < fin", name="ck_bloqueo_orden"),
        CheckConstraint("tipo IN ('personal', 'vacaciones', 'feriado')", name="ck_bloqueo_tipo"),
    )


class Paciente(Base):
    """Datos administrativos mínimos. Nunca información clínica.

    El teléfono NO es único: un representante puede gestionar citas de varios
    hijos desde el mismo número.
    """
    __tablename__ = "pacientes"
    id: Mapped[int] = mapped_column(primary_key=True)
    nombre: Mapped[str] = mapped_column(String(120))
    telefono: Mapped[str] = mapped_column(String(20), index=True)
    es_menor: Mapped[bool] = mapped_column(Boolean, default=False)
    representante: Mapped[str | None] = mapped_column(String(120))
    acepta_recordatorios: Mapped[bool] = mapped_column(Boolean, default=False)
    consentimiento_en: Mapped[datetime | None] = mapped_column(DateTime)   # cuándo aceptó
    creado_en: Mapped[datetime] = mapped_column(DateTime)


class Cita(Base):
    __tablename__ = "citas"
    id: Mapped[int] = mapped_column(primary_key=True)
    codigo: Mapped[str | None] = mapped_column(String(20), unique=True)
    paciente_id: Mapped[int] = mapped_column(ForeignKey("pacientes.id"))
    servicio_id: Mapped[int] = mapped_column(ForeignKey("servicios.id"))
    modalidad: Mapped[str] = mapped_column(String(12))
    inicio: Mapped[datetime] = mapped_column(DateTime, index=True)
    fin: Mapped[datetime] = mapped_column(DateTime)          # inicio + duración del servicio
    estado: Mapped[str] = mapped_column(String(15))
    asistencia_confirmada: Mapped[bool] = mapped_column(Boolean, default=False)
    google_event_id: Mapped[str | None] = mapped_column(String(200))
    creado_en: Mapped[datetime] = mapped_column(DateTime)
    actualizado_en: Mapped[datetime] = mapped_column(DateTime)

    paciente: Mapped[Paciente] = relationship()
    servicio: Mapped[Servicio] = relationship()
    bloques: Mapped[list["CitaBloque"]] = relationship(
        back_populates="cita", cascade="all, delete-orphan")

    __table_args__ = (
        CheckConstraint("modalidad IN ('Presencial', 'Virtual')", name="ck_cita_modalidad"),
        CheckConstraint(
            "estado IN ('Pendiente', 'Confirmada', 'Reprogramada', 'Cancelada')",
            name="ck_cita_estado"),
    )


class CitaBloque(Base):
    """Bloques de 30 min que ocupa cada cita ACTIVA.

    Esta tabla es la garantía anti doble reserva: 'inicio' es único, así que dos
    citas no pueden compartir ni un solo bloque, sin importar su duración.
    Al cancelar una cita se borran sus bloques y el horario queda libre.
    """
    __tablename__ = "citas_bloques"
    id: Mapped[int] = mapped_column(primary_key=True)
    cita_id: Mapped[int] = mapped_column(ForeignKey("citas.id"))
    inicio: Mapped[datetime] = mapped_column(DateTime)
    cita: Mapped[Cita] = relationship(back_populates="bloques")
    __table_args__ = (UniqueConstraint("inicio", name="ux_bloque_inicio"),)


class CitaEvento(Base):
    """Historial: cada creación, reprogramación o cancelación deja un registro."""
    __tablename__ = "cita_eventos"
    id: Mapped[int] = mapped_column(primary_key=True)
    cita_id: Mapped[int] = mapped_column(ForeignKey("citas.id"), index=True)
    accion: Mapped[str] = mapped_column(String(15))
    antes: Mapped[str | None] = mapped_column(Text)          # JSON
    despues: Mapped[str | None] = mapped_column(Text)        # JSON
    actor: Mapped[str] = mapped_column(String(12))           # paciente | profesional | sistema
    fecha: Mapped[datetime] = mapped_column(DateTime)


class Usuario(Base):
    """Usuarios del panel web. La contraseña NUNCA se guarda: solo su hash argon2."""
    __tablename__ = "usuarios"
    id: Mapped[int] = mapped_column(primary_key=True)
    usuario: Mapped[str] = mapped_column(String(50), unique=True)
    nombre: Mapped[str] = mapped_column(String(120))
    hash_clave: Mapped[str] = mapped_column(String(255))
    rol: Mapped[str] = mapped_column(String(20), default="admin")
    activo: Mapped[bool] = mapped_column(Boolean, default=True)
    creado_en: Mapped[datetime] = mapped_column(DateTime)
    ultimo_acceso: Mapped[datetime | None] = mapped_column(DateTime)


class Recordatorio(Base):
    """Un recordatorio por WhatsApp para una cita.

    La clave única (cita, tipo, hora de la cita) garantiza dos reglas:
    - Nunca se envía dos veces el mismo recordatorio.
    - Si la cita se reprograma, cambia la hora: el recordatorio viejo deja de aplicar
      y se crea uno nuevo para la hora nueva (nunca se envían horarios desactualizados).
    """
    __tablename__ = "recordatorios"
    id: Mapped[int] = mapped_column(primary_key=True)
    cita_id: Mapped[int] = mapped_column(ForeignKey("citas.id"), index=True)
    tipo: Mapped[str] = mapped_column(String(5))                 # '24h' | '2h'
    inicio_cita: Mapped[datetime] = mapped_column(DateTime)       # hora de la cita al programarlo
    estado: Mapped[str] = mapped_column(String(12))
    # enviando | enviado | entregado | leido | fallido | omitido
    intentos: Mapped[int] = mapped_column(Integer, default=0)
    reintentable: Mapped[bool] = mapped_column(Boolean, default=False)
    wa_message_id: Mapped[str | None] = mapped_column(String(120), index=True)
    ultimo_error: Mapped[str | None] = mapped_column(String(300))
    creado_en: Mapped[datetime] = mapped_column(DateTime)
    enviado_en: Mapped[datetime | None] = mapped_column(DateTime)
    entregado_en: Mapped[datetime | None] = mapped_column(DateTime)
    leido_en: Mapped[datetime | None] = mapped_column(DateTime)

    cita: Mapped[Cita] = relationship()
    __table_args__ = (UniqueConstraint("cita_id", "tipo", "inicio_cita", name="ux_recordatorio"),)
