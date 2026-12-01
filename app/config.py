
from pathlib import Path

import yaml


def cargar_config(ruta: str | Path | None = None) -> dict:
    """
    Carga la configuración YAML del negocio.

    Por defecto utiliza config/business.yaml.
    """

    if ruta is None:
        ruta = (
            Path(__file__).resolve().parent.parent
            / "config"
            / "business.yaml"
        )
    else:
        ruta = Path(ruta)

    if not ruta.exists():
        raise FileNotFoundError(
            f"No se encontró el archivo de configuración: {ruta}"
        )

    with ruta.open("r", encoding="utf-8") as archivo:
        config = yaml.safe_load(archivo)

    if not isinstance(config, dict):
        raise ValueError("El archivo YAML no contiene una configuración válida.")

    secciones_obligatorias = ("negocio", "agente")

    for seccion in secciones_obligatorias:
        if seccion not in config:
            raise ValueError(
                f"Falta la sección obligatoria '{seccion}' en el YAML."
            )

    config["_archivo"] = str(ruta.resolve())

    return config
