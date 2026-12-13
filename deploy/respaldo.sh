#!/usr/bin/env bash
# Respaldo diario de PostgreSQL. Conserva los últimos 14 días.
# Cron (como fernando):  15 3 * * *  /home/fernando/agente-atencion-whatsapp/deploy/respaldo.sh
set -euo pipefail

PROYECTO="$(cd "$(dirname "$0")/.." && pwd)"
DESTINO="$HOME/respaldos"
ARCHIVO="$DESTINO/agenda_$(date +%Y-%m-%d_%H%M).sql.gz"

mkdir -p "$DESTINO"
chmod 700 "$DESTINO"
cd "$PROYECTO"
docker compose exec -T db pg_dump -U sofia -d agenda --no-owner | gzip > "$ARCHIVO"
chmod 600 "$ARCHIVO"

# Un respaldo dañado o vacío es peor que ninguno: se verifica antes de borrar los viejos
if ! gzip -t "$ARCHIVO" || ! zgrep -q "CREATE TABLE" "$ARCHIVO"; then
    echo "❌ Respaldo inválido: $ARCHIVO" >&2
    exit 1
fi
find "$DESTINO" -name 'agenda_*.sql.gz' -mtime +14 -delete
echo "✅ $(date '+%F %T') respaldo: $ARCHIVO ($(du -h "$ARCHIVO" | cut -f1))"
