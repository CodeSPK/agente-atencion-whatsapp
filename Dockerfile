# Imagen de producción del agente Sofía (FastAPI + WhatsApp + recordatorios)
FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    TZ=America/Guayaquil

WORKDIR /app

# Dependencias primero: si solo cambia el código, Docker reutiliza esta capa
COPY requirements.txt .
RUN pip install -r requirements.txt

COPY app ./app
COPY config/business.example.yaml ./config/business.example.yaml

# Nunca ejecutar como root dentro del contenedor
RUN useradd --create-home --uid 10001 sofia && chown -R sofia:sofia /app
USER sofia

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/salud', timeout=4).status == 200 else 1)"

# UN solo proceso: la memoria de conversaciones, el filtro de mensajes repetidos
# y el bucle de recordatorios viven en este proceso (con 2 se duplicarían avisos).
# --proxy-headers: la IP real del visitante llega desde Caddy (para el límite de intentos).
CMD ["uvicorn", "app.web.main:app", "--host", "0.0.0.0", "--port", "8000", \
     "--workers", "1", "--proxy-headers", "--forwarded-allow-ips", "*"]
