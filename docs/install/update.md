# Aktualisieren und Versionen

## Versionen

| Tag | Bedeutung |
| --- | --- |
| `latest` | neueste stabile Version |
| `v0` / `v0.1` | neueste Version innerhalb von 0.x bzw. 0.1.x – automatisch Fehlerkorrekturen, keine großen Sprünge |
| `v0.1.0` | genau diese Version |
| `edge` | aktueller Entwicklungsstand (`main`), nur zum Testen |

Die `compose.yaml` aus einem Release ist auf dessen Version festgelegt. Mit `QB_VERSION` in `.env` lässt sich das
überstimmen: eine feste Version (`v0.9.5`) oder ein gleitender Tag (`v0`, `v0.9`), der automatisch Fehlerkorrekturen
bringt.

## Aktualisieren

Die neue `compose.yaml` in den Ordner legen, dann Images laden und neu starten. `.env`, Secrets und alle Daten bleiben:

```bash
cd ~/quietboard
wget -O compose.yaml https://github.com/A13nka/quietboard/releases/latest/download/compose.yaml
docker compose pull && docker compose up -d --remove-orphans
```

Mit gleitendem Tag in `.env` (z. B. `QB_VERSION=v0`) reicht für Fehlerkorrekturen `docker compose pull && docker compose up -d`.
Die neue `compose.yaml` braucht es trotzdem, wenn ein Release neue Dienste oder neue Versionen von Healthchecks/Beszel bringt –
das steht im [Changelog](https://github.com/A13nka/quietboard/blob/main/CHANGELOG.md).

Mit dem [Installer](index.md#alternativ-mit-dem-installer) geht dasselbe in einem Schritt – er lädt die neue
`compose.yaml`, stellt eine feste `QB_VERSION` auf die neueste um und startet neu:

```bash
curl -fsSL https://github.com/A13nka/quietboard/releases/latest/download/install.sh | bash
```

!!! note "Von v0.9.4 oder älter auf v0.9.5"
    Die `compose.yaml` hat jetzt genau fünf Dienste; `healthchecks-init` und `beszel-init` entfallen (`--remove-orphans`
    räumt sie ab). Deine `.env` bleibt gültig – `ADMIN_EMAIL`, `ADMIN_PASSWORD` und `HC_SECRET_KEY` gelten weiter.
    Neu ist nur: Die Keys für Healthchecks müssen in `.env` stehen. Der Installer übernimmt sie automatisch; von Hand
    vor `docker compose up -d` einmal im Ordner `~/quietboard`:

    ```bash
    keys=$(docker run --rm -v quietboard_bootstrap:/b:ro alpine:3.22 cat /b/healthchecks.json)
    echo "HC_API_KEY=$(echo "$keys" | grep -o '"api_key": *"[^"]*"' | cut -d'"' -f4)" >> .env
    echo "HC_PING_KEY=$(echo "$keys" | grep -o '"ping_key": *"[^"]*"' | cut -d'"' -f4)" >> .env
    ```

    Wer `HC_EXTRA_HOSTS` gesetzt hatte: Healthchecks nimmt jetzt standardmäßig Anfragen unter jedem Namen an
    (`HC_ALLOWED_HOSTS`, Standard `*`). Wer es enger möchte, trägt dort die vollständige Liste ein – mit `healthchecks`
    für die App. Der Zweitname `status-app` (Tunnel-Ziele einer Vorgänger-App) steht nicht mehr in der Compose –
    siehe [Übernahme](adopt.md#zweitname-status-app).

Vor größeren Versionssprüngen: [Sicherung](backup.md) und [Changelog](https://github.com/A13nka/quietboard/blob/main/CHANGELOG.md) lesen.

## Hosts aktualisieren

Ab v0.10.2 geht das in der App: **Updates → Host-Skripte** ([Doku](../hosts/remote-updates.md#host-skripte-aktualisieren)). Ohne Freigabe dafür:

Den Befehl aus **System → Host hinzufügen** erneut ausführen – er ersetzt Agent, `hc` und Update-Bericht durch die aktuelle Fassung und lässt die Anmeldung beim Hub bestehen.

### Hosts von Hand (ohne Installer)

Für Hosts, die von Hand oder mit älteren Skripten eingerichtet wurden, oder wenn nur die Host-Skripte erneuert
werden sollen: Das Release-Paket enthält `hosts/upgrade-host.sh`. Es tauscht **nur** `hc`, `updates-report` und
`qb-remote` und legt den Timer `qb-remote.timer` an, der ohne Freigabe nichts tut
([Updates aus der App](../hosts/remote-updates.md)). Agent, apt-Hook und Sicherheitsupdates bleiben unberührt, kein
Dienst wird neu gestartet.

```bash
V=v0.7.0                                   # gewünschte Version
W=$(mktemp -d) && cd "$W"
curl -fsSLO "https://github.com/A13nka/quietboard/releases/download/$V/quietboard-$V.tar.gz"
curl -fsSLO "https://github.com/A13nka/quietboard/releases/download/$V/SHA256SUMS"
sha256sum -c --ignore-missing SHA256SUMS   # muss „OK“ zeigen
tar -xzf "quietboard-$V.tar.gz"
sudo bash "quietboard-$V/hosts/upgrade-host.sh"            # 1. prüfen – ändert nichts
sudo bash "quietboard-$V/hosts/upgrade-host.sh" --apply    # 2. austauschen
```

Die Prüfung zeigt:

- welche Dateien sich ändern;
- welche Schlüssel in `/etc/hc.conf` stehen (ohne Werte) und welche fehlen;
- welche Skripte oder Cron-Einträge Text in `hc ping` pipen. Sie brauchen künftig ein `-` am Ende; mit `--apply --fix-stdin` ergänzt das Skript es.

Fehlen `HC_PING_BASE` oder `STATUS_INGEST_URL`, die Werte mitgeben:

```bash
sudo QB_PING_BASE=http://<server>:8000/ping QB_INGEST_URL=http://<server>:8088/api/ingest/updates \
  bash "quietboard-$V/hosts/upgrade-host.sh" --apply
```

Die alten Fassungen bleiben als `*.bak-qb` liegen. Zurück geht es mit `sudo bash …/upgrade-host.sh --rollback`.

**Eigenes Melde-Token (ab Server v0.9):** `--register` zusätzlich zu `--apply` holt ein Token nur für diesen Host und
trägt es in `/etc/hc.conf` ein. Ohne weitere Angabe meldet sich das Skript mit dem bisherigen Token an. Ist das
gemeinsame Token schon abgeschaltet, ein Installer-Token aus der App mitgeben: `sudo QB_INSTALL_TOKEN=qbi_… bash …`.
