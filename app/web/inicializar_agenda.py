"""Prepara la agenda de un negocio NUEVO: servicios y horario semanal. Apto para producción.

Uso (servidor):  docker compose exec app python -m app.web.inicializar_agenda
Uso (local):     python -m app.web.inicializar_agenda

- Servicios: se crean desde la sección "catalogo" del business.yaml, solo si la base
  todavía no tiene ninguno (nunca duplica ni modifica servicios existentes).
- Horario: se toma de "horario_semanal" del business.yaml si existe; si no, se usa el
  horario por defecto. Solo se carga si no hay ningún horario configurado.
- Nunca crea, modifica ni borra citas. Se puede ejecutar varias veces sin riesgo.

Formato opcional en business.yaml:
    horario_semanal:
      lunes: ["09:00-13:00", "15:00-19:00"]
      sabado: ["09:00-13:00"]
      domingo: []
"""
from dotenv import load_dotenv

from app.agenda import Agenda, crear_motor
from app.config import cargar_config

SEP = "=" * 55
DIAS = ["lunes", "martes", "miercoles", "jueves", "viernes", "sabado", "domingo"]
HORARIO_POR_DEFECTO = {
    "lunes": ["09:00-13:00", "15:00-19:00"], "martes": ["09:00-13:00", "15:00-19:00"],
    "miercoles": ["09:00-13:00", "15:00-19:00"], "jueves": ["09:00-13:00", "15:00-19:00"],
    "viernes": ["09:00-13:00", "15:00-19:00"], "sabado": ["09:00-13:00"], "domingo": [],
}


def _normalizar_dia(nombre: str) -> str:
    return (nombre.strip().lower().replace("é", "e").replace("á", "a"))


def _leer_horario(config: dict) -> tuple[dict[int, list[tuple[str, str]]], str]:
    """Devuelve ({0: [("09:00","13:00"), …], …}, origen)."""
    origen = "business.yaml" if config.get("horario_semanal") else "horario por defecto"
    datos = {_normalizar_dia(k): v for k, v in (config.get("horario_semanal")
                                                 or HORARIO_POR_DEFECTO).items()}
    desconocidos = set(datos) - set(DIAS)
    if desconocidos:
        raise ValueError(f"Días no reconocidos en horario_semanal: {', '.join(sorted(desconocidos))}")
    horario = {}
    for i, dia in enumerate(DIAS):
        franjas = []
        for franja in datos.get(dia) or []:
            inicio, _, fin = str(franja).replace(" ", "").partition("-")
            if not inicio or not fin:
                raise ValueError(f"Franja inválida para {dia}: '{franja}' (usa '09:00-13:00')")
            franjas.append((inicio, fin))
        horario[i] = franjas
    return horario, origen


def inicializar(agenda: Agenda, config: dict) -> dict:
    """Carga servicios y horario si faltan. Devuelve un resumen de lo que hizo."""
    resumen = {"servicios_creados": 0, "servicios_existentes": 0,
               "horario": "sin cambios", "origen_horario": None}
    horario, origen = _leer_horario(config)        # se valida ANTES de escribir nada

    existentes = agenda.listar_servicios(solo_activos=False)
    if existentes:
        resumen["servicios_existentes"] = len(existentes)
    else:
        for item in config.get("catalogo") or []:
            agenda.crear_servicio(item["nombre"], int(item["duracion_min"]), float(item["precio"]))
            resumen["servicios_creados"] += 1

    if not any(agenda.obtener_horarios().values()):
        for dia, franjas in horario.items():
            agenda.configurar_horario(dia, franjas)
        resumen["horario"], resumen["origen_horario"] = "cargado", origen
    return resumen


def main() -> None:
    load_dotenv()
    agenda = Agenda(crear_motor())
    config = cargar_config()
    print(f"\n{SEP}\n 🗓️  INICIALIZAR AGENDA · {config.get('negocio', {}).get('nombre', '')}\n{SEP}")
    r = inicializar(agenda, config)
    if r["servicios_creados"]:
        print(f" ✅ {r['servicios_creados']} servicios creados desde business.yaml")
    else:
        print(f" ℹ️  Ya había {r['servicios_existentes']} servicios: no se tocaron")
    if r["horario"] == "cargado":
        print(f" ✅ Horario semanal cargado ({r['origen_horario']})")
    else:
        print(" ℹ️  Ya había un horario configurado: no se tocó")
    print(" 📋 Servicios activos:")
    for s in agenda.listar_servicios():
        print(f"    · {s['nombre']} — {s['duracion_min']} min — USD {s['precio']:.2f}")
    print(" 🕘 Horario:")
    for dia, franjas in agenda.obtener_horarios().items():
        texto = " y ".join(f"{i:%H:%M}-{f:%H:%M}" for i, f in franjas) or "sin atención"
        print(f"    · {DIAS[dia].capitalize():<10} {texto}")
    print(SEP)


if __name__ == "__main__":
    main()
