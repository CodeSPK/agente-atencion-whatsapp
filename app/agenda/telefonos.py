"""Normalización de teléfonos al formato internacional E.164 (+593991234567).

Todos los teléfonos se guardan en el mismo formato. Si no, '0991234567' (escrito en el
panel) y '593991234567' (lo que envía WhatsApp) serían dos pacientes distintos y el
paciente no podría ver ni cancelar las citas que la psicóloga registró por él.
"""
import re

CODIGO_PAIS = "593"   # Ecuador


def normalizar_telefono(texto: str) -> str:
    """'099 123 4567' -> '+593991234567' · '593991234567' -> '+593991234567'."""
    limpio = re.sub(r"[\s\-().]", "", texto or "")
    if re.fullmatch(r"0\d{9}", limpio):                  # celular local: 09XXXXXXXX
        limpio = "+" + CODIGO_PAIS + limpio[1:]
    elif re.fullmatch(r"\d{11,15}", limpio):             # ya trae código de país, sin '+'
        limpio = "+" + limpio
    if not re.fullmatch(r"\+\d{8,15}", limpio):
        raise ValueError("Teléfono inválido. Usa el formato 0991234567 o +593991234567.")
    return limpio
