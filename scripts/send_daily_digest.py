#!/usr/bin/env python3
"""Resumen diario del pipeline de caudalguru.

Lee los eventos que dejó cada corrida horaria en logs/publish_events.log
(escritos por scripts/notify_telegram.sh) y manda UN solo mensaje por Telegram
con el balance del período: corridas, publicaciones, sin cambios, fallos y
avisos del journal.

Lo corre caudalguru-digest.timer todos los días a las 21:00 ART. Cubre desde el
resumen anterior (logs/.last_digest_ts) hasta ahora, así que no hay huecos ni
eventos contados dos veces entre las 21:00 y la medianoche.

Uso:
    python3 scripts/send_daily_digest.py            # manda y rota
    python3 scripts/send_daily_digest.py --dry-run  # imprime, no manda ni rota
    python3 scripts/send_daily_digest.py --since "2026-12-01 00:00"  # forzar ventana
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import urllib.parse
import urllib.request
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

TZ = ZoneInfo("America/Argentina/Salta")
TZ_LABEL = "ART"
REPO_DIR = Path(__file__).resolve().parent.parent
LOG_DIR = Path(os.environ.get("CAUDAL_LOG_DIR", REPO_DIR / "logs"))
EVENTS_LOG = LOG_DIR / "publish_events.log"
LAST_DIGEST = LOG_DIR / ".last_digest_ts"
ARCHIVE_DIR = LOG_DIR / "archive"
SERVICE = "aic-caudales.service"
STATUS_LABEL = {
    "OK": "publicadas",
    "NOCHANGES": "sin cambios",
    "FAIL": "fallos",
    "INFO": "avisos",
}


def load_env(path: Path) -> dict[str, str]:
    """Parser mínimo de deploy/.env (KEY=VALUE, comillas opcionales)."""
    env: dict[str, str] = {}
    if not path.is_file():
        return env
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        env[key.strip()] = value
    return env


def parse_events(path: Path) -> list[tuple[datetime, str, str]]:
    events: list[tuple[datetime, str, str]] = []
    if not path.is_file():
        return events
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        parts = raw.split("\t", 2)
        if len(parts) < 3:
            continue
        try:
            ts = datetime.fromisoformat(parts[0])
        except ValueError:
            continue
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=TZ)
        events.append((ts.astimezone(TZ), parts[1].strip(), parts[2].strip()))
    return events


def journal_lines(since: datetime) -> list[str]:
    try:
        out = subprocess.run(
            [
                "journalctl",
                "-u",
                SERVICE,
                "--since",
                since.strftime("%Y-%m-%d %H:%M:%S"),
                "--no-pager",
                "-o",
                "cat",
            ],
            capture_output=True,
            text=True,
            timeout=60,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if out.returncode != 0:
        return []
    return out.stdout.splitlines()


def fmt_duration(delta: timedelta) -> str:
    minutes = int(delta.total_seconds() // 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}h {minutes:02d}m"
    return f"{minutes}m"


def build_message(events, since: datetime, until: datetime, journal: list[str]) -> str:
    counts = Counter(status for _, status, _ in events)
    runs = len(events)
    published = counts.get("OK", 0)
    unchanged = counts.get("NOCHANGES", 0)
    failed = counts.get("FAIL", 0)

    lines = [
        f"🌊 caudalguru.com.ar — resumen del día {until.strftime('%d/%m')}",
        "",
        f"Corridas: {runs} · Publicadas: {published} · Sin cambios: {unchanged} · Fallos: {failed}",
    ]

    # Ventana cubierta, útil cuando el timer arranca tarde o la Pi estuvo apagada.
    lines.append(
        f"Período: {since.strftime('%d/%m %H:%M')} → {until.strftime('%d/%m %H:%M')} {TZ_LABEL}"
    )

    oks = [e for e in events if e[1] == "OK"]
    if oks:
        last = oks[-1]
        lines.append(f"Última publicación: {last[0].strftime('%H:%M')} — {last[2][:220]}")

    if not events:
        lines.append("⚠️ No hay ninguna corrida registrada en el período.")

    fails = [e for e in events if e[1] == "FAIL"]
    if fails:
        lines += ["", f"❌ Fallos ({len(fails)}):"]
        for ts, _, detail in fails[-5:]:
            lines.append(f"• {ts.strftime('%d/%m %H:%M')} — {detail[:200]}")
        if len(fails) > 5:
            lines.append(f"• …y {len(fails) - 5} más")

    # Arranques del servicio que no dejaron evento (cortes, timeouts, reboot).
    starts = sum(1 for line in journal if "Starting Scraping y publish" in line)
    if starts > runs:
        lines.append(
            f"⚠️ {starts - runs} corrida(s) arrancaron sin dejar registro (ver journalctl -u {SERVICE})."
        )

    warns = sorted({line.strip() for line in journal if "WARN:" in line})
    if warns:
        lines += ["", f"⚠️ Avisos ({len(warns)}):"]
        for warn in warns[:4]:
            lines.append(f"• {warn[:200]}")
        if len(warns) > 4:
            lines.append(f"• …y {len(warns) - 4} más")

    return "\n".join(lines)


def send_telegram(text: str, token: str, chat_id: str) -> None:
    data = urllib.parse.urlencode(
        {"chat_id": chat_id, "text": text, "disable_web_page_preview": "true"}
    ).encode()
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/sendMessage", data=data, method="POST"
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        body = resp.read().decode("utf-8", "replace")
    if '"ok":true' not in body:
        raise RuntimeError(f"Telegram respondió: {body[:300]}")


def rotate(events_path: Path, keep: list[str], stamp: str) -> None:
    """Mueve a logs/archive/ las líneas ya incluidas en el resumen."""
    if not events_path.is_file():
        return
    lines = events_path.read_text(encoding="utf-8", errors="replace").splitlines(keepends=True)
    archived = [line for line in lines if line not in keep]
    ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)
    archive = ARCHIVE_DIR / f"publish_events_{stamp}.log"
    with archive.open("a", encoding="utf-8") as fh:
        fh.writelines(archived)
    events_path.write_text("".join(keep), encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser(description="Resumen diario de caudalguru por Telegram")
    ap.add_argument("--dry-run", action="store_true", help="imprime el mensaje sin enviarlo")
    ap.add_argument("--since", help="forzar inicio de ventana (YYYY-MM-DD HH:MM, hora ART)")
    ap.add_argument("--always", action="store_true", help="mandar aunque no haya eventos")
    args = ap.parse_args()

    now = datetime.now(TZ)
    if args.since:
        since = datetime.strptime(args.since, "%Y-%m-%d %H:%M").replace(tzinfo=TZ)
    elif LAST_DIGEST.is_file():
        try:
            since = datetime.fromtimestamp(float(LAST_DIGEST.read_text().strip()), TZ)
        except (ValueError, OSError):
            since = now.replace(hour=0, minute=0, second=0, microsecond=0)
    else:
        since = now.replace(hour=0, minute=0, second=0, microsecond=0)

    events = [e for e in parse_events(EVENTS_LOG) if since <= e[0] <= now]
    journal = journal_lines(since)
    starts = sum(1 for line in journal if "Starting Scraping y publish" in line)
    # Sin eventos y sin corridas en el journal = la Pi estuvo apagada: no hay
    # nada que contar. Si hubo corridas pero ningún evento, se manda igual
    # (es justamente la señal de que el pipeline no está registrando).
    if not events and not starts and not args.always and not args.dry_run:
        print(f"[digest] sin eventos ni corridas desde {since.isoformat()}; no se manda nada")
        LAST_DIGEST.write_text(str(now.timestamp()))
        return 0

    message = build_message(events, since, now, journal)

    if args.dry_run:
        print(message)
        print(f"\n--- dry-run: {len(events)} evento(s), ventana desde {since.isoformat()}")
        return 0

    env = {**load_env(REPO_DIR / "deploy" / ".env"), **os.environ}
    token = env.get("TELEGRAM_BOT_TOKEN", "")
    chat_id = env.get("TELEGRAM_CHAT_ID", "")
    if not token or not chat_id:
        print("[digest] falta TELEGRAM_BOT_TOKEN/TELEGRAM_CHAT_ID en deploy/.env", file=sys.stderr)
        return 2

    send_telegram(message, token, chat_id)

    LOG_DIR.mkdir(parents=True, exist_ok=True)
    (LOG_DIR / f"digest_{now.strftime('%Y-%m-%d')}.log").write_text(message + "\n", encoding="utf-8")

    # Rotar: sólo se archivan los eventos del período ya informado.
    if EVENTS_LOG.is_file():
        raw = EVENTS_LOG.read_text(encoding="utf-8", errors="replace").splitlines(keepends=True)
        keep = [line for line in raw if line.strip() and _outside(line, since, now)]
        rotate(EVENTS_LOG, keep, now.strftime("%Y-%m-%d_%H%M"))
    LAST_DIGEST.write_text(str(now.timestamp()))
    print(f"[digest] enviado ({len(events)} evento(s), {len(message)} chars)")
    return 0


def _outside(line: str, since: datetime, until: datetime) -> bool:
    """True si la línea del log cae FUERA de la ventana (o sea, se conserva)."""
    try:
        ts = datetime.fromisoformat(line.split("\t", 1)[0])
    except ValueError:
        return False
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=TZ)
    ts = ts.astimezone(TZ)
    return not (since <= ts <= until)


if __name__ == "__main__":
    sys.exit(main())
