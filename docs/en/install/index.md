# Installation

QuietBoard runs as a Docker Compose stack on a Linux server: a small VPS, a VM or a mini PC in your homelab.

## Requirements

| | Minimum | Recommended |
| --- | --- | --- |
| System | Debian 12/13 or Ubuntu 22.04+ (other Linux systems with Docker work too) | Debian 13 |
| CPU / RAM | 1 vCPU / 1 GB | 2 vCPU / 2 GB |
| Disk | 10 GB free | 20 GB |
| Software | Docker Engine with the Compose plugin (2.24 or newer), `openssl` to create the secrets | – |

Measured on a 2 GB VM without swap: the whole stack needs about 350 MB (Healthchecks ≈ 270 MB, app ≈ 50–70 MB, Beszel ≈ 15 MB); Signal adds ≈ 180 MB.

Install Docker if it is missing: [docs.docker.com/engine/install](https://docs.docker.com/engine/install/). Then add your user to the `docker` group (`sudo usermod -aG docker $USER`, log in again).

## What gets installed

`compose.yaml` contains five services – each one set up the way its own documentation describes:

| Service | Purpose | runs |
| --- | --- | --- |
| `status` | the app: interface, notifications, host installer; connects and sets up the others | always |
| `healthchecks` | jobs and pings ([Healthchecks](https://healthchecks.io)) | always |
| `beszel` | hosts and metrics ([Beszel](https://beszel.dev)) | always |
| `signal-api` | sending via Signal | only with `--profile signal` |
| `cloudflared` | Cloudflare Tunnel | only with `--profile tunnel` |

Three secrets are required in `.env`. Everything else – your account, the logins for Healthchecks and Beszel, the keys –
is set up by the **setup assistant** in the app.

## Installation

```bash
mkdir ~/quietboard && cd ~/quietboard
wget https://github.com/A13nka/quietboard/releases/latest/download/compose.yaml
wget -O .env https://github.com/A13nka/quietboard/releases/latest/download/env.example
chmod 600 .env
```

Put the three secrets into `.env`. The template shows the command that creates each one:

| Value | Purpose | Create with |
| --- | --- | --- |
| `HC_SECRET_KEY` | Healthchecks (signs sessions and API keys) | `openssl rand -hex 32` |
| `BESZEL_ADMIN_PASSWORD` | superuser that Beszel creates on its first start; the app sets up Beszel with it | `openssl rand -hex 24` |
| `VAPID_PRIVATE_KEY` | push to your phone | `docker compose run --rm --no-deps status python -m app.push genkey` |

It also works without `openssl`: leave the fields empty, start, create the account – the setup assistant then shows
freshly generated lines to copy into `.env`. Then `docker compose up -d`.

Then start and fetch the setup code:

```bash
docker compose up -d
docker compose logs status | grep Einrichtungscode
```

If a secret is missing, the app starts anyway and says in the log and in the browser which value is missing and how to
create it. An e-mail address or an SMTP server is not needed for the installation; you can enter the mail server later in the interface.

## The setup assistant

Open `http://<server>:8088` and create the admin account with the setup code (e-mail and password). Then
**System → Setup** guides you step by step; every step is checked before it turns green:

1. **Account** – created.
2. **Basics** – are all secrets there, are the data folders writable? If a secret is missing, the assistant shows a freshly generated line to copy into `.env`; for other problems the cause and the command that fixes it.
3. **Healthchecks** – set up by the app when you create the first account: your login (e-mail and password of your account), a project and the keys. If a secret was still missing then, the “Set up” button does it later. Until then Healthchecks waits (`docker compose ps` shows it as “starting”). If Healthchecks runs elsewhere: enter its address, API key and ping key.
4. **Beszel** – connects with the superuser from `.env`; your own login (e-mail and password of your account) is created with the first account, otherwise by the “Set up” button. If Beszel runs elsewhere: enter its address and superuser.
5. **Notifications** (optional) – mail server right in the interface, push, Signal.
6. **First host** – run the command from **System → Add host** on every machine.

!!! tip "The server is a host, too"
    The compose stack only runs QuietBoard itself. To see the server in the host list (CPU, RAM, disk, updates), run the command from **System → Add host** on it once – exactly like on any other machine.

More settings are commented in `.env`, for example `TZ`, `SITE_NAME`, `LANGUAGE` (language of notifications),
`BIND_ADDR` (listen on one address only, see [Network](network.md)), the addresses for hosts and SMTP for mail. A
specific version instead of the newest: download the `compose.yaml` of that release (`…/releases/download/v0.9.5/compose.yaml`)
or set `QB_VERSION=v0.9.5` in `.env`. Data in folders instead of Docker volumes: [Data in your own folders](storage.md).

## Alternative: with the installer

If you prefer it automated, use the installer. It does the same as the steps above and additionally takes care of what
a container cannot see; the rest is done by the setup assistant here, too:

```bash
curl -fsSL https://github.com/A13nka/quietboard/releases/latest/download/install.sh | bash
```

| | By hand (`docker compose up`) | Installer |
| --- | --- | --- |
| Secrets | create them yourself (commands in `.env`) | creates them |
| Addresses for hosts and links | taken from the address you open the app with – with a name, set `HC_PUBLIC_URL` yourself | writes the server's IP into `.env` (or `PUBLIC_HOST=…`) and limits `HC_ALLOWED_HOSTS` to it |
| Server with a public IP without `BIND_ADDR` | check yourself ([Network](network.md)) | warns |
| Data in your own folders | commands from [Data in your own folders](storage.md) | `QB_DATA_DIR=/srv/quietboard` |
| Output | `docker compose logs status` | addresses and setup code |
| Updating | download the new `compose.yaml`, `pull`, `up` | run it again |
| Trust | you see every step | a script from the internet runs with your permissions – read it first or take it from the [release bundle](#from-the-release-bundle) |

More options as environment variables before `bash`: `QB_VERSION=v0.9.5`, `QB_DIR=/opt/quietboard` (must be writable
for your user), `TZ`, `SITE_NAME`, `LANGUAGE=en|de` (language of the output and of notifications) and `SMTP_*`.

## After the setup

1. **On your phone:** open the app in the browser, add it to the home screen, enable notifications under System (needs HTTPS, see [Network](network.md)).
2. **Monitor jobs** (backups, scripts): [Jobs and checks](../jobs.md).
3. **Backup:** `.env` holds all secrets – back it up together with the data ([Backup](backup.md)).

## From the release bundle

If you want to verify the files: download `quietboard-vX.Y.Z.tar.gz` and `SHA256SUMS` from [Releases](https://github.com/A13nka/quietboard/releases), verify, unpack and start:

```bash
sha256sum -c SHA256SUMS --ignore-missing
tar xzf quietboard-v*.tar.gz && cd quietboard-v*/
cp .env.example .env && chmod 600 .env && nano .env    # put in the three secrets
docker compose up -d
```

Or run the installer in the unpacked folder: `./install.sh`.

## Next

- [Network and HTTPS](network.md) · [Updates and versions](update.md) · [Backup and uninstall](backup.md)
