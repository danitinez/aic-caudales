# Deploy en la Raspberry Pi

La Pi es el runner primario del scraping y del publish de datos. GitHub Pages
sigue sirviendo el sitio estático desde `docs/` en la rama `caudales`; el
workflow de Actions queda solo como fallback manual (`workflow_dispatch`).

## Topología

Un único clon en `/home/danitinez/dm/personal/aic-caudales`, compartido entre
desarrollo y automatización. El push usa la clave SSH ya configurada de la Pi
(`~/.ssh/id_ssh_github_pi`, remote `origin` en SSH).

Como el clon es compartido, `scripts/run_publish_on_pi.sh` es deliberadamente
conservador: si el repo quedó parado en otra rama, o `git pull --ff-only` no
puede avanzar (commits locales sin pushear, divergencia), la corrida falla y
queda visible en `journalctl` en lugar de tocar el árbol de trabajo.

## Setup one-time

### 1. Locale (imprescindible: el scraper parsea fechas en castellano)

```bash
sudo sed -i 's/^# *es_ES.UTF-8/es_ES.UTF-8/' /etc/locale.gen
sudo locale-gen
locale -a | grep -i es_ES   # debe listar es_ES.utf8
```

### 2. Notificaciones: log local + resumen diario

Cada corrida horaria **no** manda los OK: `scripts/notify_telegram.sh`
registra una línea por corrida en `logs/publish_events.log` (TSV:
`timestamp ART`, `OK|NOCHANGES|FAIL|INFO`, detalle). Los **fallos sí se mandan
al instante** por Telegram. Una sola vez por día, a las **21:00 ART**,
`scripts/send_daily_digest.py` manda el balance del período (corridas,
publicadas, sin cambios, fallos y avisos del journal) y rota el log a
`logs/archive/`.

```bash
cp deploy/.env.example deploy/.env
$EDITOR deploy/.env   # completar TELEGRAM_BOT_TOKEN y TELEGRAM_CHAT_ID
```

`deploy/.env` no se commitea (cubierto por el `.env` de `.gitignore`). Para
probar el resumen a mano:

```bash
python3 scripts/send_daily_digest.py --dry-run   # imprime, no manda
sudo systemctl start caudalguru-digest.service   # manda de verdad
```

Para volver al aviso inmediato en cada corrida (útil al depurar):
`CAUDAL_NOTIFY_IMMEDIATE=1` en `deploy/.env`.

### 3. Unidades systemd

```bash
sudo cp deploy/systemd/aic-caudales.{service,timer} \
        deploy/systemd/caudalguru-digest.{service,timer} /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now aic-caudales.timer caudalguru-digest.timer
```

## Operación

```bash
sudo systemctl start aic-caudales.service   # corrida manual
systemctl list-timers aic-caudales.timer caudalguru-digest.timer
journalctl -u aic-caudales.service -e       # logs de la última corrida
tail -20 logs/publish_events.log            # eventos desde el último resumen
ls logs/digest_*.log                        # resúmenes ya enviados
```

Verificación post-corrida en producción (deben responder 200 y con fecha
fresca): `index.html`, `latest.json`, `lakes.json`, `station_flows.json`, `weather.json`,
`min_max_levels.json` bajo https://caudalguru.com.ar/.

`station_flows.json` se actualiza junto a los embalses. El scraper toma los
enlaces `estaciones-detalle?a=…&z=…` del listado de la AIC y obtiene el caudal
de la tabla de mediciones de cada estación configurada en `sections_config.json`.
Cada lectura conserva el tipo de caudal y la fecha de actualización que indica la AIC.

Si se cambian las unidades en `deploy/systemd/`, repetir el paso 2 del setup
para reinstalarlas.

## Fallback de emergencia

Si la Pi está caída, el workflow `Python Application` se puede disparar a mano
desde la pestaña Actions de GitHub (`workflow_dispatch`). Corre exactamente el
mismo pipeline de datos.

## Frontend

El build del frontend queda **fuera** de la rutina de datos. Cuando cambia la
UI: `cd front && npm run build`, y copiar el dist a `docs/` sin pisar los JSON
de datos:

```bash
rsync -a --exclude='*.json' front/dist/ docs/
```

(el `--exclude='*.json'` protege los datos publicados: el dist trae un
`weather.json` de desarrollo horneado).
