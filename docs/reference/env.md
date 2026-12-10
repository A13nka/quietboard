# Referenz: `.env`

`.env` entsteht als Kopie von `.env.example` (im Release: `env.example`). Pflicht sind zwei Secrets; alles Weitere richtet der Einrichtungsassistent ein (System → Einrichtung). Fehlt ein Pflichtwert, startet die App trotzdem und nennt ihn im Log und im Assistenten. Nach Änderungen: `docker compose up -d`.

## Pflicht: Secrets

| Variable | Bedeutung | Erzeugen |
| --- | --- | --- |
| `HC_SECRET_KEY` | Django-Secret von Healthchecks (signiert u. a. die API-Keys) | `openssl rand -hex 32` |
| `BESZEL_ADMIN_PASSWORD` | Superuser, den Beszel beim ersten Start anlegt; nur die App nutzt ihn | `openssl rand -hex 24` |

## Grundeinstellungen

| Variable | Standard | Bedeutung |
| --- | --- | --- |
| `TZ` | `Europe/Berlin` | Zeitzone für Morgenmeldung und Anzeige |
| `SITE_NAME` | `Homelab` | Name in Oberfläche und Meldungen |
| `HC_PUBLIC_URL` | leer: Adresse, unter der die App geöffnet wurde, Port 8000 | Adresse der Healthchecks-Oberfläche |
| `HC_PING_ENDPOINT` | wie `HC_PUBLIC_URL` + `/ping/` | Ping-Adresse, die Hosts verwenden |
| `BESZEL_PUBLIC_URL` | leer: wie oben, Port 8090 | Hub-Adresse für Agents und Browser |
| `HOST_URL` | leer: Adresse aus dem Browser | Adresse der App für Hosts, z. B. `http://10.20.0.1:8088`; die Einstellung unter System hat Vorrang |
| `HC_ALLOWED_HOSTS` | `*` | Namen, unter denen Healthchecks Anfragen annimmt; enger: `healthchecks,<IP>,<Name>` |
| `QB_VERSION` | Version der `compose.yaml` | App-Version: `latest`, `v0`, `v0.9`, `v0.9.5`, `edge` |

## Daten

| Variable | Standard | Bedeutung |
| --- | --- | --- |
| `STATUS_DATA`, `HC_DATA`, `BESZEL_DATA`, `SIGNAL_DATA` | Docker-Volumes | eigener Ordner je Dienst; Besitzer: 10001, 999, root, 1000 ([Daten in eigenen Ordnern](../install/storage.md)) |

## Bestehende Installationen und Dienste woanders

| Variable | Bedeutung |
| --- | --- |
| `HC_API_KEY`, `HC_PING_KEY` | Keys eines vorhandenen Healthchecks-Projekts – dann richtet die App Healthchecks nicht ein |
| `ADMIN_EMAIL`, `ADMIN_PASSWORD` | Superuser eines vorhandenen Beszel (bis v0.9.4 auch der Login für Healthchecks und Beszel) |
| `BESZEL_ADMIN_EMAIL` | Mail des Beszel-Superusers (Standard `quietboard@admin.local`) |
| `BESZEL_APP_USER`, `BESZEL_APP_PASS` | vorhandener Nur-Lese-Zugang der App zu Beszel |
| `HC_URL`, `BESZEL_URL`, `SIGNAL_URL` | Adressen der Dienste aus Sicht der App (Standard: die Container); Dienste woanders lassen sich auch im Assistenten eintragen |
| `INGEST_TOKEN` | gemeinsames Token älterer Hosts (neue Hosts bekommen ein eigenes) |

## Optional

| Variable | Bedeutung |
| --- | --- |
| `BIND_ADDR` | nur auf dieser Adresse lauschen (z. B. VPN-IP) |
| `STATUS_PORT`, `HC_PORT`, `BESZEL_PORT` | andere Host-Ports (Standard 8088, 8000, 8090) |
| `LANGUAGE` | Sprache der Meldungen (`de` oder `en`, Standard `de`), solange sie nicht in der App umgestellt wurde |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_TLS`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_FROM` | Mail für QuietBoard und Healthchecks. Optional: für QuietBoard geht es auch in der Oberfläche (System → Benachrichtigungen); steht `SMTP_HOST` hier, gilt `.env` |
| `VAPID_SUBJECT` | Kontakt für Push-Dienste (`mailto:…`) |
| `VAPID_PRIVATE_KEY` | Schlüssel für Web Push. Leer lassen: Die App erzeugt ihn beim ersten Start selbst und legt ihn bei ihren Daten ab (`/data/vapid.key`). Nur setzen, um einen vorhandenen zu übernehmen – ein anderer Schlüssel macht bestehende Push-Abos ungültig (dann auf jedem Gerät Push neu einschalten). Erzeugen: `docker compose run --rm --no-deps status python -m app.push genkey` |
| `BESZEL_ALERT_DOWN_MIN` | Minuten bis zum Offline-Alarm neuer Hosts (Standard 5) |
| `POLL_SECONDS` | Abrufintervall der Motoren (Standard 60) |
| `PBS_TARGETS` | Proxmox-Backup-Server: `name\|url\|tokenid\|secret[\|prüfung]`, mehrere mit `;`. Prüfung des Zertifikats (empfohlen): SHA-256-Fingerprint aus dem PBS-Dashboard („Fingerprint anzeigen“), `ca:/pfad/ca.pem` oder `verify` (öffentliche CA). Ohne Angabe wird das Zertifikat nicht geprüft (Warnung im Log; ab v0.7 voraussichtlich standardmäßig an) |
| `SIGNAL_NUMBER`, `SIGNAL_RECIPIENT` | Signal (Profil `signal`) |
| `TUNNEL_TOKEN` | Cloudflare Tunnel (Profil `tunnel`) |
| `ACCESS_TEAM`, `ACCESS_AUD` | Cloudflare Access als Anmeldung |
| `TRUSTED_PROXIES` | Proxys, deren weitergeleitete Header (`X-Forwarded-For`, `X-Forwarded-Proto`, `CF-Connecting-IP`) gelten: Containernamen und/oder Netze, Komma-getrennt (Standard `cloudflared`). Von allen anderen werden diese Header ignoriert |
| `CLOUDFLARE_PROXIES` | Proxys, deren `CF-Connecting-IP` gilt (Standard `cloudflared`). Andere vertraute Proxys liefern die Adresse nur über `X-Forwarded-For` |
| `HEARTBEAT` | `0` schaltet das Lebenszeichen `quietboard/app` in Healthchecks ab (Standard an; fehlt es, wird es neu angelegt) |
| `PUBLIC_URL` | Adresse der Oberfläche, z. B. `https://status.example.org` – für Links in Signal- und Mail-Meldungen (optional) |
| `PUBLIC_ORIGINS` | nur nötig, wenn ein Proxy den `Host`-Header ändert: Adressen der Oberfläche, z. B. `https://status.example.org` |
| `STATUS_IMAGE` | ganz anderes Image (z. B. lokal gebaut) |
| `DEMO` | Beispieldaten statt echter Motoren |
| `ALLOW_NO_AUTH` | **nur für Tests:** App ohne Anmeldung |
