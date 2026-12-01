#!/usr/bin/env bash
# Registro local de cada corrida del pipeline + (opcional) notificación
# inmediata por Telegram. Pensado para ser `source`ado, no ejecutado.
#
# Por defecto NO manda los OK por Telegram: cada evento queda en una línea de
# logs/publish_events.log y el resumen sale una sola vez por día a las 21:00
# ART vía scripts/send_daily_digest.py (caudalguru-digest.timer).
# Excepción: los eventos FAIL se mandan al instante (y además quedan en el
# resumen de la noche).
#
# Para volver al aviso inmediato de todo (p. ej. mientras se depura algo):
#   CAUDAL_NOTIFY_IMMEDIATE=1 systemctl start aic-caudales.service
# o exportar CAUDAL_NOTIFY_IMMEDIATE=1 en deploy/.env.
#
# Formato de cada línea (TSV, una por corrida):
#   <ISO8601 con offset ART>\t<OK|NOCHANGES|FAIL|INFO>\t<detalle en una línea>

CAUDAL_REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CAUDAL_LOG_DIR="${CAUDAL_LOG_DIR:-$CAUDAL_REPO_DIR/logs}"
CAUDAL_EVENTS_LOG="$CAUDAL_LOG_DIR/publish_events.log"

# record_event <STATUS> <mensaje...>
# Deja el evento en disco. No hace fallar la corrida si no puede loguear.
record_event() {
    local status="$1"
    shift
    local detail="$*"
    mkdir -p "$CAUDAL_LOG_DIR" 2>/dev/null || true
    # Una línea por evento: colapsar saltos de línea y tabs.
    detail="$(printf '%s' "$detail" | tr '\n\t' '  ' | sed -e 's/  */ /g' -e 's/^ //' -e 's/ $//')"
    printf '%s\t%s\t%s\n' \
        "$(TZ=America/Argentina/Salta date +%Y-%m-%dT%H:%M:%S%z)" \
        "$status" \
        "$detail" >>"$CAUDAL_EVENTS_LOG" 2>/dev/null || true
}

# notify_telegram <mensaje> [STATUS]
# Loguea siempre. Manda por Telegram al instante sólo si STATUS=FAIL (los
# fallos no pueden esperar al resumen de la noche) o si CAUDAL_NOTIFY_IMMEDIATE=1.
notify_telegram() {
    local message="$1"
    local status="${2:-INFO}"

    record_event "$status" "$message"

    if [ "${CAUDAL_NOTIFY_IMMEDIATE:-0}" != "1" ] && [ "$status" != "FAIL" ]; then
        return 0
    fi
    if [ -z "${TELEGRAM_BOT_TOKEN:-}" ] || [ -z "${TELEGRAM_CHAT_ID:-}" ]; then
        return 0
    fi
    # Título fijo para distinguir de otros proyectos que notifican al mismo chat.
    local text
    text=$'🌊 caudalguru.com.ar\n\n'"${message}"
    curl -s -m 10 \
        -X POST "https://api.telegram.org/bot${TELEGRAM_BOT_TOKEN}/sendMessage" \
        -d "chat_id=${TELEGRAM_CHAT_ID}" \
        --data-urlencode "text=${text}" \
        > /dev/null || echo "WARN: no se pudo enviar la notificación de Telegram" >&2
}
