# Adopting an existing installation

If you already run Healthchecks and Beszel, you can put QuietBoard on top without starting over: checks, history, hosts and agents stay, nothing changes on the hosts. Requirement: the same versions as in QuietBoard's `compose.yaml` (currently Healthchecks **v5.1**, Beszel **0.21.2**) – otherwise bring the old installation to these versions first. Healthchecks v5.0.x works too: Healthchecks upgrades its database on the first start. Going back to the old version is then only possible from the backup.

## 1. Create `.env`

Fetch the files, but do **not** start yet – prepare `.env` first:

```bash
mkdir -p ~/quietboard/config && cd ~/quietboard
wget https://github.com/A13nka/quietboard/releases/latest/download/compose.yaml
wget -O .env https://github.com/A13nka/quietboard/releases/latest/download/env.example
chmod 600 .env
```

Put the values of the old installation into `.env`:

| Variable | Value |
| --- | --- |
| `HC_SECRET_KEY` | `SECRET_KEY` of the old Healthchecks installation – **must be the same**, otherwise sessions and signatures become invalid |
| `HC_API_KEY`, `HC_PING_KEY` | API key (write access) and ping key of the project. If both are set, QuietBoard changes **nothing** in Healthchecks (no new keys, no new password) |
| `INGEST_TOKEN` | the token hosts used to send update reports (if any) – otherwise new |
| `HC_PUBLIC_URL`, `HC_PING_ENDPOINT`, `BESZEL_PUBLIC_URL` | the previous addresses (`SITE_ROOT`, `PING_ENDPOINT`, `APP_URL`) |
| `HC_ALLOWED_HOSTS` | the old `ALLOWED_HOSTS` plus `healthchecks` (or leave empty: all names) |
| `SMTP_*` | the old `EMAIL_*` values of Healthchecks |
| `ADMIN_EMAIL`, `ADMIN_PASSWORD` | your existing Beszel superuser (recommended) **or** a new one – then set `BESZEL_ADMIN_PASSWORD` instead of these two. QuietBoard uses this Beszel admin for its read-only login, the agent token for new hosts and the default alerts. With your existing address, `ADMIN_PASSWORD` becomes the Beszel password – put your current password there and nothing changes. QuietBoard takes over Beszel mails of this account (mail channel) |
| `BESZEL_APP_USER`, `BESZEL_APP_PASS` | **leave empty** – QuietBoard sets up its own access |
| `SIGNAL_*`, `TUNNEL_TOKEN`, `ACCESS_*`, `VAPID_PRIVATE_KEY`, `PBS_TARGETS` | as before, if used (same VAPID key = existing push subscriptions keep working) |

Keep the existing `VAPID_PRIVATE_KEY` so push subscriptions keep working; without it the app creates a new one (then turn push on again on each device). `INGEST_TOKEN` only if hosts use it so far.

## 2. Adopt the data

With a `compose.override.yaml`, QuietBoard points to the existing folders (adjust the paths):

```yaml
volumes:
  healthchecks-data: { driver: local, driver_opts: { type: none, o: bind, device: /path/old/data/healthchecks } }
  beszel-data:       { driver: local, driver_opts: { type: none, o: bind, device: /path/old/data/beszel } }
  signal-data:       { driver: local, driver_opts: { type: none, o: bind, device: /path/old/data/signal } }
```

Folders of a previous status app with `updates.json`, `events.json` etc. can be adopted as `status-data` the same way. Permissions must match: Healthchecks UID 999, QuietBoard UID 10001.

Copy `checks.yaml` (if any) to `~/quietboard/config/`.

## 3. Switch over

```bash
cd /path/old && docker compose stop          # stop the old containers (ports free, data stays)
cd ~/quietboard && docker compose up -d
docker compose ps                            # healthchecks runs right away (keys from .env)
```

Check: all checks and hosts appear in the app, *System* shows Healthchecks and Beszel connected. Hosts, `hc` pings and agents keep running unchanged.

The setup assistant shows Healthchecks and Beszel as connected “from `.env`”.

## Alias `status-app`

If the app used to be called `status-app` (tunnel targets, Beszel webhooks), add that name via a `compose.override.yaml`
in `~/quietboard` – updates leave the file alone:

```yaml
services:
  status:
    networks:
      default:
        aliases: [status-app]
```

QuietBoard then does not create a second webhook to the app.

**Back:** `docker compose down` in `~/quietboard`, then start the old installation again – the data stays compatible. Still make a [backup](backup.md) first.
