# Updates and versions

## Versions

| Tag | Meaning |
| --- | --- |
| `latest` | newest stable version |
| `v0` / `v0.4` | newest version within 0.x or 0.4.x – bug fixes automatically, no big jumps |
| `v0.4.0` | exactly this version |
| `edge` | current development state (`main`), for testing only |

The `compose.yaml` of a release is pinned to that release's version. `QB_VERSION` in `.env` overrides it: a fixed
version (`v0.9.5`) or a floating tag (`v0`, `v0.9`) that brings bug fixes automatically.

## Updating

Put the new `compose.yaml` into the folder, then pull the images and restart. `.env`, secrets and all data stay:

```bash
cd ~/quietboard
wget -O compose.yaml https://github.com/A13nka/quietboard/releases/latest/download/compose.yaml
docker compose pull && docker compose up -d --remove-orphans
```

With a floating tag in `.env` (e.g. `QB_VERSION=v0`), `docker compose pull && docker compose up -d` is enough for bug
fixes. You still need the new `compose.yaml` when a release brings new services or new versions of Healthchecks/Beszel –
the [changelog](https://github.com/A13nka/quietboard/blob/main/CHANGELOG.md) says so.

The [installer](index.md#alternative-with-the-installer) does the same in one step – it downloads the new
`compose.yaml`, moves a pinned `QB_VERSION` to the newest one and restarts:

```bash
curl -fsSL https://github.com/A13nka/quietboard/releases/latest/download/install.sh | bash
```

!!! note "From v0.9.4 or older to v0.9.5"
    `compose.yaml` now has exactly five services; `healthchecks-init` and `beszel-init` are gone (`--remove-orphans`
    cleans them up). Your `.env` stays valid – `ADMIN_EMAIL`, `ADMIN_PASSWORD` and `HC_SECRET_KEY` keep working.
    The only new thing: the Healthchecks keys must be in `.env`. The installer moves them automatically; by hand, run
    this once in `~/quietboard` before `docker compose up -d`:

    ```bash
    keys=$(docker run --rm -v quietboard_bootstrap:/b:ro alpine:3.22 cat /b/healthchecks.json)
    echo "HC_API_KEY=$(echo "$keys" | grep -o '"api_key": *"[^"]*"' | cut -d'"' -f4)" >> .env
    echo "HC_PING_KEY=$(echo "$keys" | grep -o '"ping_key": *"[^"]*"' | cut -d'"' -f4)" >> .env
    ```

    If you had set `HC_EXTRA_HOSTS`: Healthchecks now accepts requests under any name by default (`HC_ALLOWED_HOSTS`,
    default `*`). If you want it stricter, put the complete list there – including `healthchecks` for the app. The
    alias `status-app` (tunnel targets of a predecessor app) is no longer in the compose file – see
    [Adoption](adopt.md#alias-status-app).

Before bigger version jumps: make a [backup](backup.md) and read the [changelog](https://github.com/A13nka/quietboard/blob/main/CHANGELOG.md).

## Updating hosts

From v0.10.2 this works in the app: **Updates → Host scripts** ([docs](../hosts/remote-updates.md#updating-the-host-scripts)). Without permission for it:

Run the command from **System → Add host** again – it replaces agent, `hc` and update report with the current version and keeps the registration at the hub.

### Hosts by hand (without the installer)

For hosts that were set up by hand or with older scripts, or if only the host scripts should be renewed: the release
package contains `hosts/upgrade-host.sh`. It replaces **only** `hc`, `updates-report` and `qb-remote` and creates the
timer `qb-remote.timer`, which does nothing until you allow it ([Updates from the app](../hosts/remote-updates.md)).
Agent, apt hook and security updates stay untouched, and no service is restarted.

```bash
V=v0.7.0                                   # desired version
W=$(mktemp -d) && cd "$W"
curl -fsSLO "https://github.com/A13nka/quietboard/releases/download/$V/quietboard-$V.tar.gz"
curl -fsSLO "https://github.com/A13nka/quietboard/releases/download/$V/SHA256SUMS"
sha256sum -c --ignore-missing SHA256SUMS   # must show "OK"
tar -xzf "quietboard-$V.tar.gz"
sudo bash "quietboard-$V/hosts/upgrade-host.sh"            # 1. check – changes nothing
sudo bash "quietboard-$V/hosts/upgrade-host.sh" --apply    # 2. replace
```

The check shows:

- which files change;
- which keys `/etc/hc.conf` contains (without values) and which are missing;
- which scripts or cron entries pipe text into `hc ping`. They now need a `-` at the end; with `--apply --fix-stdin` the script adds it.

If `HC_PING_BASE` or `STATUS_INGEST_URL` are missing, pass the values:

```bash
sudo QB_PING_BASE=http://<server>:8000/ping QB_INGEST_URL=http://<server>:8088/api/ingest/updates \
  bash "quietboard-$V/hosts/upgrade-host.sh" --apply
```

The old versions stay as `*.bak-qb`. To go back: `sudo bash …/upgrade-host.sh --rollback`.

**Own report token (server v0.9 or newer):** `--register` in addition to `--apply` fetches a token for this host only
and writes it to `/etc/hc.conf`. By default the script signs in with the current token. If the shared token is
already turned off, pass an installer token from the app: `sudo QB_INSTALL_TOKEN=qbi_… bash …`.
