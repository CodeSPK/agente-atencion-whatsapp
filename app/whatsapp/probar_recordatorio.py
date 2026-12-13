"""Envía AHORA el recordatorio de una cita, para comprobar que la plantilla funciona.

Uso:  python -m app.whatsapp.probar_recordatorio CITA-0016

No guarda nada en la base de datos: el recordatorio automático se enviará igual
cuando corresponda. Solo sirve para probar la plantilla aprobada por Meta.
"""
import os
import sys

from dotenv import load_dotenv

from app.agenda import Agenda, crear_motor
from app.recordatorios import _dia_y_mes
from app.whatsapp.cliente import ClienteWhatsApp
from app.whatsapp.webhook import ConfigWhatsApp

LINEA = "═" * 56


def main() -> int:
    load_dotenv()
    print(f"{LINEA}\n📨  Prueba de recordatorio por WhatsApp\n{LINEA}")
    if len(sys.argv) != 2:
        print("❌ Indica el código de la cita.  Ej.: python -m app.whatsapp.probar_recordatorio CITA-0016")
        return 1
    cfg = ConfigWhatsApp.desde_entorno()
    if not cfg:
        print("❌ WhatsApp no está configurado en .env")
        return 1
    agenda = Agenda(crear_motor())
    cita = agenda.obtener_cita(sys.argv[1].strip().upper())
    if not cita:
        print(f"❌ No existe la cita {sys.argv[1]}")
        return 1

    from datetime import datetime
    inicio = datetime.strptime(cita["inicio"], "%Y-%m-%d %H:%M")
    parametros = [cita["paciente"].split()[0], cita["servicio"], _dia_y_mes(inicio),
                  f"{inicio:%H:%M}", cita["modalidad"].lower()]
    plantilla = os.getenv("WHATSAPP_PLANTILLA_RECORDATORIO", "recordatorio_cita")
    idioma = os.getenv("WHATSAPP_PLANTILLA_IDIOMA", "es")
    print(f"🗓️  Cita:       {cita['codigo']} · {cita['estado']}")
    print(f"📄 Plantilla:  {plantilla} ({idioma})")
    print(f"🔢 Parámetros: {parametros}")
    print(f"📱 Destino:    ...{cita['telefono'][-4:]}")
    print("─" * 56)

    r = ClienteWhatsApp(cfg.token, cfg.phone_number_id, cfg.version).enviar_plantilla(
        cita["telefono"].lstrip("+"), plantilla, idioma, parametros)
    if r.ok:
        print(f"✅ Meta aceptó el mensaje (id {r.wa_message_id[-12:] if r.wa_message_id else '?'})")
        print("   Revisa el teléfono: debería llegar en unos segundos.")
        return 0
    print(f"❌ Meta rechazó el envío: {r.error}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
