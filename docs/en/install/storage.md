# Data in your own folders

By default the data lives in Docker volumes (`quietboard_status-data` etc.). That is the simplest way: on the first start
Docker takes the owner from the image, so there are no permission problems. If you prefer plain folders – e.g. on a
separate disk, for a backup tool that backs up folders, or simply to see them – set a path per service in `.env`.

## Who writes where

| Service | runs as | Value in `.env` | Folder must belong to |
| --- | --- | --- | --- |
| App (`status`) | UID 10001 | `STATUS_DATA` | 10001 |
| Healthchecks | UID 999 | `HC_DATA` | 999:999 |
| Beszel | root | `BESZEL_DATA` | anyone (root writes everywhere) |
| Signal (`signal-api`, profile `signal`) | UID 1000 | `SIGNAL_DATA` | 1000:1000 |

With your own path Docker copies **neither content nor owner**, and it creates a missing folder as root. Then the app,
Healthchecks and Signal cannot write there. So create the folders with the right owners first.

## New installation

Before the first `docker compose up -d` (steps from the [installation](index.md)), create the folders – without `sudo`,
via a short helper container:

```bash
docker run --rm -v /srv/quietboard:/d alpine:3.22 sh -c \
  'mkdir -p /d/status /d/healthchecks /d/beszel /d/signal && chown 10001 /d/status && chown 999:999 /d/healthchecks && chown 1000:1000 /d/signal'
```

Then in `.env`:

```bash
STATUS_DATA=/srv/quietboard/status
HC_DATA=/srv/quietboard/healthchecks
BESZEL_DATA=/srv/quietboard/beszel
SIGNAL_DATA=/srv/quietboard/signal
```

With the [installer](index.md#alternative-with-the-installer), `QB_DATA_DIR=/srv/quietboard` on the first run is enough
– it does both steps.

The small volume `healthchecks-setup` (the app's start script for Healthchecks) stays a Docker volume. It only holds
files that the app rewrites on every start.

## When the permissions are wrong

QuietBoard says so clearly:

- **App:** if its folder is not writable, the browser and the log show “Datenordner … nicht beschreibbar (UID 10001)” with the command that fixes it.
- **Healthchecks:** `docker compose logs healthchecks` shows that `/data` is not writable for UID 999, with the command; the container waits instead of restarting over and over. The setup assistant points to it.
- **Signal:** the check under System → Notifications fails; the `signal-api` log names the write error.

Fix it (adjust the path), then `docker compose up -d`:

```bash
docker run --rm -v /srv/quietboard/status:/d alpine:3.22 chown -R 10001 /d
docker run --rm -v /srv/quietboard/healthchecks:/d alpine:3.22 chown -R 999:999 /d
docker run --rm -v /srv/quietboard/signal:/d alpine:3.22 chown -R 1000:1000 /d
```

## Good to know

- **Network drives (NFS/SMB):** the app, Healthchecks and Beszel store their data in SQLite. On network drives you risk locking problems and broken databases – use local disks only. NFS with `root_squash` also prevents `chown` and blocks Beszel (root).
- **SELinux** (Fedora, RHEL, Rocky, Alma): your own paths need a label, otherwise you get “permission denied” despite the right UID. Repeat the volume line with `:Z` in a `compose.override.yaml`, e.g. `- /srv/quietboard/status:/data:Z` for the `status` service.
- **Rootless Docker or Podman:** UIDs inside the container map to other UIDs on the host. The helper container above still sets the right owners – `sudo chown` on the host does not (with Podman, `podman unshare chown` also works).
- **Synology and other NAS:** folders on a local volume (e.g. `/volume1/docker/quietboard`) work, with the helper container for the owners.
- **`docker compose down -v`** only removes Docker volumes, not your folders.

## Moving from Docker volumes

!!! warning "Back up first"
    Make a [backup](backup.md) first. The move copies first; the old volumes stay until you delete them.

```bash
cd ~/quietboard
D=/srv/quietboard
docker compose --profile signal --profile tunnel down          # stops everything, data stays
docker run --rm -v "$D:/d" alpine:3.22 sh -c 'mkdir -p /d/status /d/healthchecks /d/beszel /d/signal'
for v in status:status-data healthchecks:healthchecks-data beszel:beszel-data signal:signal-data; do
  docker volume inspect "quietboard_${v#*:}" >/dev/null 2>&1 || continue   # e.g. signal-data without the signal profile
  docker run --rm -v "quietboard_${v#*:}:/from:ro" -v "$D/${v%%:*}:/to" alpine:3.22 cp -a /from/. /to/ \
    || { echo "Copying ${v#*:} failed – do NOT delete the old volumes"; break; }
done
docker run --rm -v "$D:/d" alpine:3.22 sh -c 'chown -R 10001 /d/status && chown -R 999:999 /d/healthchecks && chown -R 1000:1000 /d/signal'
```

Check that the data arrived (`ls -l $D/*`), then put the four paths into `.env` (see above) and run
`docker compose up -d`. In the app under *System*, check that Healthchecks and Beszel are connected and the hosts are
back. Only then remove the old volumes:

```bash
docker volume rm quietboard_status-data quietboard_healthchecks-data quietboard_beszel-data quietboard_signal-data
```

Older installations (up to v0.9.4) mounted folders via a `compose.override.yaml`. That keeps working; no need to change
it.

## Backing up

With folders, stopping the stack briefly and copying the folders is enough:

```bash
cd ~/quietboard && docker compose stop
sudo tar czf ~/quietboard-backup.tgz -C /srv quietboard ~/quietboard/.env ~/quietboard/config
docker compose start
```

Do not copy the SQLite files while the stack is running – the copy may be incomplete. The archive contains credentials
(`.env`): store it off-site only encrypted.
