"""Cálculos de las vistas del calendario (día, semana, mes).

Son funciones puras: reciben datos de la agenda y devuelven estructuras listas para
las plantillas. Así la lógica se prueba sin navegador y las plantillas quedan simples.
"""
import calendar
from datetime import date, datetime, time, timedelta

from app.agenda.servicio import BLOQUE

FORMATO = "%Y-%m-%d %H:%M"


def _dt(texto: str) -> datetime:
    return datetime.strptime(texto, FORMATO)


def inicio_de_semana(dia: date) -> date:
    """Lunes de la semana de 'dia'."""
    return dia - timedelta(days=dia.weekday())


def rango_vista(vista: str, dia: date) -> tuple[date, date]:
    """Primer día incluido y primer día excluido de la vista."""
    if vista == "semana":
        lunes = inicio_de_semana(dia)
        return lunes, lunes + timedelta(days=7)
    if vista == "mes":
        primero = dia.replace(day=1)
        ultimo = calendar.monthrange(dia.year, dia.month)[1]
        return primero, primero + timedelta(days=ultimo)
    return dia, dia + timedelta(days=1)


def navegacion(vista: str, dia: date) -> tuple[date, date]:
    """Fechas para los botones 'anterior' y 'siguiente'."""
    if vista == "semana":
        return dia - timedelta(days=7), dia + timedelta(days=7)
    if vista == "mes":
        anterior = (dia.replace(day=1) - timedelta(days=1)).replace(day=1)
        siguiente = (dia.replace(day=28) + timedelta(days=4)).replace(day=1)
        return anterior, siguiente
    return dia - timedelta(days=1), dia + timedelta(days=1)


def filas_del_dia(dia: date, franjas: list[tuple[time, time]], citas: list[dict],
                  bloqueos: list[dict]) -> list[dict]:
    """Una fila por bloque de 30 min entre el inicio y el fin de la jornada.

    Estado de cada fila: 'cita' | 'bloqueado' | 'libre' | 'fuera' (entre franjas,
    por ejemplo el almuerzo). Las citas solo se muestran en su primera fila.
    """
    if not franjas:
        return []
    actual = datetime.combine(dia, min(f[0] for f in franjas))
    fin_jornada = datetime.combine(dia, max(f[1] for f in franjas))
    filas = []
    while actual < fin_jornada:
        siguiente = actual + BLOQUE
        cita = next((c for c in citas if _dt(c["inicio"]) <= actual < _dt(c["fin"])), None)
        bloqueo = next((b for b in bloqueos
                        if _dt(b["inicio"]) < siguiente and _dt(b["fin"]) > actual), None)
        en_horario = any(datetime.combine(dia, i) <= actual < datetime.combine(dia, f)
                         for i, f in franjas)
        if cita:
            estado = "cita"
        elif bloqueo:
            estado = "bloqueado"
        elif en_horario:
            estado = "libre"
        else:
            estado = "fuera"
        filas.append({
            "hora": actual.strftime("%H:%M"),
            "estado": estado,
            "cita": cita if cita and _dt(cita["inicio"]) == actual else None,
            "continua": bool(cita) and _dt(cita["inicio"]) != actual,
            "bloqueo": bloqueo,
        })
        actual = siguiente
    return filas


def dias_de_la_semana(lunes: date, horarios: dict, citas: list[dict],
                      bloqueos: list[dict]) -> list[dict]:
    dias = []
    for i in range(7):
        dia = lunes + timedelta(days=i)
        inicio_dia, fin_dia = datetime.combine(dia, time.min), datetime.combine(dia, time.max)
        dias.append({
            "fecha": dia,
            "franjas": horarios.get(dia.weekday(), []),
            "citas": [c for c in citas if _dt(c["inicio"]).date() == dia],
            "bloqueos": [b for b in bloqueos
                         if _dt(b["inicio"]) <= fin_dia and _dt(b["fin"]) > inicio_dia],
        })
    return dias


def semanas_del_mes(dia: date, citas: list[dict], bloqueos: list[dict],
                    horarios: dict) -> list[list[dict | None]]:
    """Cuadrícula del mes: semanas de lunes a domingo. None = celda vacía."""
    semanas = []
    for semana in calendar.Calendar(firstweekday=0).monthdatescalendar(dia.year, dia.month):
        fila = []
        for d in semana:
            if d.month != dia.month:
                fila.append(None)
                continue
            inicio_dia, fin_dia = datetime.combine(d, time.min), datetime.combine(d, time.max)
            fila.append({
                "fecha": d,
                "citas": sum(1 for c in citas if _dt(c["inicio"]).date() == d),
                "bloqueado": any(_dt(b["inicio"]) <= fin_dia and _dt(b["fin"]) > inicio_dia
                                 for b in bloqueos),
                "atiende": bool(horarios.get(d.weekday())),
            })
        semanas.append(fila)
    return semanas
