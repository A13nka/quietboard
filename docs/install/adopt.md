# Bestehende Installation übernehmen

Wer Healthchecks und Beszel schon betreibt, kann QuietBoard darüber setzen, ohne neu anzufangen: Checks, Verlauf, Hosts und Agents bleiben, auf den Hosts ändert sich nichts. Voraussetzung: dieselben Versionen wie in QuietBoards `compose.yaml` (derzeit Healthchecks **v5.1**, Beszel **0.21.2**) – sonst zuerst die alte Installation auf diese Versionen bringen. Healthchecks v5.0.x geht auch: Healthchecks hebt seine Datenbank beim ersten Start selbst an. Zurück auf die alte Version geht es danach nur mit der Sicherung.

## 1. `.env` anlegen

Die Dateien holen, aber noch **nicht** starten – erst `.env` vorbereiten:

```bash
mkdir -p ~/quietboard/config && cd ~/quietboard
wget https://github.com/A13nka/quietboard/releases/latest/download/compose.yaml
wget -O .env https://github.com/A13nka/quietboard/releases/latest/download/env.example
chmod 600 .env
```

In `.env` die Werte der alten Installation eintragen:

| Variable | Wert |
| --- | --- |
| `HC_SECRET_KEY` | `SECRET_KEY` der alten Healthchecks-Installation – **unbedingt gleich**, sonst gelten Sitzungen und Signaturen nicht mehr |
| `HC_API_KEY`, `HC_PING_KEY` | API-Key (Schreibrecht) und Ping-Key des Projekts. Sind beide gesetzt, ändert QuietBoard an Healthchecks **nichts** (keine neuen Keys, kein neues Passwort) |
| `INGEST_TOKEN` | Token, mit dem Hosts bisher Update-Berichte schicken (falls vorhanden) – sonst neu |
| `HC_PUBLIC_URL`, `HC_PING_ENDPOINT`, `BESZEL_PUBLIC_URL` | die bisherigen Adressen (`SITE_ROOT`, `PING_ENDPOINT`, `APP_URL`) |
| `HC_ALLOWED_HOSTS` | das alte `ALLOWED_HOSTS` plus `healthchecks` (oder leer lassen: alle Namen) |
| `SMTP_*` | die alten `EMAIL_*`-Werte von Healthchecks |
| `ADMIN_EMAIL`, `ADMIN_PASSWORD` | Dein bisheriger Beszel-Superuser (empfohlen) **oder** ein neuer – dann `BESZEL_ADMIN_PASSWORD` statt dieser beiden setzen. QuietBoard nutzt diesen Beszel-Admin für den Nur-Lesen-Zugang, den Agent-Token neuer Hosts und die Standard-Alarme. Bei der bisherigen Adresse gilt danach `ADMIN_PASSWORD` als Beszel-Passwort – trägst du dort dein jetziges Passwort ein, ändert sich nichts. Beszel-Mails dieses Kontos übernimmt QuietBoard (Mail-Kanal) |
| `BESZEL_APP_USER`, `BESZEL_APP_PASS` | **leer lassen** – QuietBoard richtet seinen Zugang selbst ein |
| `SIGNAL_*`, `TUNNEL_TOKEN`, `ACCESS_*`, `VAPID_PRIVATE_KEY`, `PBS_TARGETS` | wie bisher, falls genutzt (gleicher VAPID-Schlüssel = vorhandene Push-Abos bleiben) |

`VAPID_PRIVATE_KEY` vorhandenen übernehmen, damit die Push-Abos bleiben; ohne erzeugt die App einen neuen (Push dann auf jedem Gerät neu einschalten). `INGEST_TOKEN` nur, wenn Hosts es bisher nutzen.

## 2. Daten übernehmen

Mit einer `compose.override.yaml` zeigt QuietBoard auf die vorhandenen Ordner (Pfade anpassen):

```yaml
volumes:
  healthchecks-data: { driver: local, driver_opts: { type: none, o: bind, device: /pfad/alt/data/healthchecks } }
  beszel-data:       { driver: local, driver_opts: { type: none, o: bind, device: /pfad/alt/data/beszel } }
  signal-data:       { driver: local, driver_opts: { type: none, o: bind, device: /pfad/alt/data/signal } }
```

Ordner einer früheren Status-App mit `updates.json`, `events.json` usw. lassen sich als `status-data` genauso übernehmen. Die Rechte müssen passen: Healthchecks UID 999, QuietBoard UID 10001.

`checks.yaml` (falls vorhanden) nach `~/quietboard/config/` kopieren.

## 3. Umschalten

```bash
cd /pfad/alt && docker compose stop          # alte Container anhalten (Ports frei, Daten bleiben)
cd ~/quietboard && docker compose up -d
docker compose ps                            # healthchecks läuft sofort (Keys aus .env)
```

Prüfen: In der App erscheinen alle Checks und Hosts, *System* zeigt Healthchecks und Beszel verbunden. Hosts, `hc`-Pings und Agents laufen unverändert weiter.

Der Einrichtungsassistent zeigt Healthchecks und Beszel als „aus `.env`“ verbunden.

## Zweitname `status-app`

Hieß die App bisher `status-app` (Tunnel-Ziele, Beszel-Webhooks), diesen Namen über eine `compose.override.yaml` im
Ordner `~/quietboard` dazugeben – Updates lassen die Datei unverändert:

```yaml
services:
  status:
    networks:
      default:
        aliases: [status-app]
```

Einen zweiten Webhook zur App legt QuietBoard dann nicht an.

**Zurück:** `docker compose down` in `~/quietboard`, dann die alte Installation wieder starten – die Daten bleiben kompatibel. Vorher trotzdem [sichern](backup.md).
