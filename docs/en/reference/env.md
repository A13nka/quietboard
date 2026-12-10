# Reference: `.env`

`.env` is a copy of `.env.example` (in the release: `env.example`). Two secrets are required; the setup assistant sets up everything else (System → Setup). If a required value is missing, the app starts anyway and names it in the log and in the assistant. After changes: `docker compose up -d`.

## Required: secrets

| Variable | Meaning | Create with |
| --- | --- | --- |
| `HC_SECRET_KEY` | Django secret of Healthchecks (signs e.g. the API keys) | `openssl rand -hex 32` |
| `BESZEL_ADMIN_PASSWORD` | superuser that Beszel creates on its first start; only the app uses it | `openssl rand -hex 24` |

## Basic settings

| Variable | Default | Meaning |
| --- | --- | --- |
| `TZ` | `Europe/Berlin` | time zone for the morning digest and display |
| `SITE_NAME` | `Homelab` | name in the interface and messages |
| `HC_PUBLIC_URL` | empty: the address the app was opened with, port 8000 | address of the Healthchecks interface |
| `HC_PING_ENDPOINT` | like `HC_PUBLIC_URL` + `/ping/` | ping address the hosts use |
| `BESZEL_PUBLIC_URL` | empty: as above, port 8090 | hub address for agents and browser |
| `HOST_URL` | empty: address from the browser | address of the app for hosts, e.g. `http://10.20.0.1:8088`; the setting under System takes precedence |
| `HC_ALLOWED_HOSTS` | `*` | names under which Healthchecks accepts requests; stricter: `healthchecks,<IP>,<name>` |
| `QB_VERSION` | version of the `compose.yaml` | app version: `latest`, `v0`, `v0.9`, `v0.9.5`, `edge` |

## Data

| Variable | Default | Meaning |
| --- | --- | --- |
| `STATUS_DATA`, `HC_DATA`, `BESZEL_DATA`, `SIGNAL_DATA` | Docker volumes | own folder per service; owners: 10001, 999, root, 1000 ([Data in your own folders](../install/storage.md)) |

## Existing installations and services elsewhere

| Variable | Meaning |
| --- | --- |
| `HC_API_KEY`, `HC_PING_KEY` | keys of an existing Healthchecks project – then the app does not set up Healthchecks |
| `ADMIN_EMAIL`, `ADMIN_PASSWORD` | superuser of an existing Beszel (up to v0.9.4 also the login for Healthchecks and Beszel) |
| `BESZEL_ADMIN_EMAIL` | e-mail of the Beszel superuser (default `quietboard@admin.local`) |
| `BESZEL_APP_USER`, `BESZEL_APP_PASS` | existing read-only access of the app to Beszel |
| `HC_URL`, `BESZEL_URL`, `SIGNAL_URL` | addresses of the services as the app sees them (default: the containers); services elsewhere can also be entered in the assistant |
| `INGEST_TOKEN` | shared token of older hosts (new hosts get their own) |

## Optional

| Variable | Meaning |
| --- | --- |
| `BIND_ADDR` | only listen on this address (e.g. a VPN IP) |
| `STATUS_PORT`, `HC_PORT`, `BESZEL_PORT` | other host ports (default 8088, 8000, 8090) |
| `LANGUAGE` | language of messages (`de` or `en`, default `de`) as long as it was not changed in the app |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_TLS`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_FROM` | mail for QuietBoard and Healthchecks. Optional: for QuietBoard it can also be set in the interface (System → Notifications); if `SMTP_HOST` is set here, `.env` wins |
| `VAPID_SUBJECT` | contact for push services (`mailto:…`) |
| `VAPID_PRIVATE_KEY` | key for Web Push. Leave it empty: the app creates it on its first start and keeps it with its data (`/data/vapid.key`). Only set it to keep an existing key – a different key invalidates existing push subscriptions (then turn push on again on each device). Create with: `docker compose run --rm --no-deps status python -m app.push genkey` |
| `BESZEL_ALERT_DOWN_MIN` | minutes until the offline alert of new hosts (default 5) |
| `POLL_SECONDS` | polling interval of the engines (default 60) |
| `PBS_TARGETS` | Proxmox Backup Server: `name\|url\|tokenid\|secret[\|check]`, several separated by `;`. Certificate check (recommended): SHA-256 fingerprint from the PBS dashboard ("Show Fingerprint"), `ca:/path/ca.pem` or `verify` (public CA). Without it the certificate is not checked (warning in the log; probably on by default from v0.7) |
| `SIGNAL_NUMBER`, `SIGNAL_RECIPIENT` | Signal (profile `signal`) |
| `TUNNEL_TOKEN` | Cloudflare Tunnel (profile `tunnel`) |
| `ACCESS_TEAM`, `ACCESS_AUD` | Cloudflare Access as sign-in |
| `TRUSTED_PROXIES` | proxies whose forwarded headers (`X-Forwarded-For`, `X-Forwarded-Proto`, `CF-Connecting-IP`) are honoured: container names and/or networks, comma-separated (default `cloudflared`). These headers are ignored from everyone else |
| `CLOUDFLARE_PROXIES` | proxies whose `CF-Connecting-IP` is honoured (default `cloudflared`). Other trusted proxies provide the address only via `X-Forwarded-For` |
| `HEARTBEAT` | `0` turns off the heartbeat check `quietboard/app` in Healthchecks (on by default; recreated when missing) |
| `PUBLIC_URL` | address of the web UI, e.g. `https://status.example.org` – for links in Signal and mail messages (optional) |
| `PUBLIC_ORIGINS` | only needed if a proxy rewrites the `Host` header: addresses of the web UI, e.g. `https://status.example.org` |
| `STATUS_IMAGE` | a completely different image (e.g. built locally) |
| `DEMO` | sample data instead of real engines |
| `ALLOW_NO_AUTH` | **for tests only:** app without sign-in |
