#!/bin/sh
# Refresh the broker's public instrument master (ScripMaster) once a day before
# the app starts. Strikes, lot sizes and expiries all come from it.
set -e
SM="${ITB_SCRIPMASTER_PATH:-/data/ScripMaster.csv}"
URL="${SCRIPMASTER_URL:-https://developers.stocknote.com/doc/ScripMaster.csv}"
mkdir -p "$(dirname "$SM")"
if [ ! -s "$SM" ] || [ "$(date -r "$SM" +%F 2>/dev/null)" != "$(date +%F)" ]; then
  echo "[entrypoint] downloading ScripMaster from $URL"
  if curl -fsSL --retry 3 -o "$SM.tmp" "$URL"; then mv "$SM.tmp" "$SM"; else
    echo "[entrypoint] WARN: ScripMaster download failed; using the previous copy if any"; rm -f "$SM.tmp"; fi
fi
exec "$@"
