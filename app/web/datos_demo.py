"""Carga datos FICTICIOS para ver el panel funcionando en desarrollo.

Uso:  python -m app.web.datos_demo
Crea los servicios del YAML, el horario de ejemplo y algunas citas de prueba.
Se niega a ejecutarse en producción y si ya hay citas registradas.
"""
import os
import sys
from datetime import datetime, time, timedelta

from dotenv import load_dotenv
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.agenda import Agenda, crear_motor
from app.agenda.modelos import Cita
from app.config import cargar_config

SEP = "=" * 55
PACIENTES = [  # nombres y teléfonos inventados
    ("Andrea Vásquez", "+593990000101", False), ("Carlos Peñafiel", "+593990000102", False),
    ("Lucía Ordóñez", "+593990000103", False), ("Mateo Cárdenas", "+593990000104", True),
    ("Gabriela Ríos", "+593990000105", False), ("Diego Salazar", "+593990000106", False),
    ("Valeria Tapia", "+593990000107", False),
]


def main() -> None:
    load_dotenv()
    if os.getenv("ENTORNO") == "produccion":
        sys.exit(" ⛔ No se cargan datos de prueba en producción.")
    motor = crear_motor()
    agenda = Agenda(motor)
    with Session(motor) as s:
        if s.scalar(select(func.count()).select_from(Cita)):
            sys.exit(" ⛔ Ya hay citas en la base de datos. No se cargó nada.")

    print(f"\n{SEP}\n 🧪 CARGANDO DATOS DE PRUEBA (ficticios)\n{SEP}")
    if not agenda.listar_servicios():
        for item in cargar_config()["catalogo"]:
            agenda.crear_servicio(item["nombre"], item["duracion_min"], item["precio"])
    servicios = agenda.listar_servicios()
    print(f" ✅ {len(servicios)} servicios")

    for dia in range(5):
        agenda.configurar_horario(dia, [("09:00", "13:00"), ("15:00", "19:00")])
    agenda.configurar_horario(5, [("09:00", "13:00")])
    agenda.configurar_horario(6, [])
    print(" ✅ Horario: lun-vie 09-13 y 15-19, sábado 09-13")

    # Reparte citas desde hoy en adelante (la profesional puede crear citas sin 24 h de anticipación)
    hoy = datetime.combine(datetime.now().date(), time.min)
    creadas, i = [], 0
    for dias in range(0, 10):
        for hora in (9, 11, 15, 17):
            if i >= len(PACIENTES):
                break
            nombre, telefono, menor = PACIENTES[i]
            r = agenda.reservar(
                nombre=nombre, telefono=telefono, servicio_id=servicios[i % len(servicios)]["id"],
                modalidad="Virtual" if i % 3 == 0 else "Presencial",
                inicio=hoy + timedelta(days=dias, hours=hora), es_menor=menor,
                representante="Representante de prueba" if menor else None,
                acepta_recordatorios=True, actor="profesional")
            if r.ok:
                creadas.append(r.codigo)
                i += 1
    if creadas:
        agenda.cancelar(creadas[-1], actor="profesional", motivo_cancelacion="Prueba de cancelación")
    print(f" ✅ {len(creadas)} citas de prueba (1 cancelada, 1 de menor pendiente)\n{SEP}")


if __name__ == "__main__":
    main()
