"""Fechas en español, para mensajes al paciente y para el prompt del agente."""
from datetime import date, datetime

DIAS = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]
MESES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto",
         "septiembre", "octubre", "noviembre", "diciembre"]


def fecha_larga(valor: date | datetime) -> str:
    """date(2026, 12, 9) -> 'miércoles 9 de diciembre de 2026'."""
    return f"{DIAS[valor.weekday()]} {valor.day} de {MESES[valor.month - 1]} de {valor.year}"
