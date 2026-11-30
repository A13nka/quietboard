# Daten in eigenen Ordnern

Standardmäßig liegen die Daten in Docker-Volumes (`quietboard_status-data` usw.). Das ist der einfachste Weg: Docker
übernimmt beim ersten Start den Besitzer aus dem Image, es gibt keine Rechte-Probleme. Wer die Daten lieber in normalen
Ordnern hat – etwa auf einer eigenen Platte, für ein Backup-Programm, das Ordner sichert, oder um sie zu sehen –,
setzt je Dienst einen Pfad in `.env`.

## Wer schreibt wohin

| Dienst | läuft als | Wert in `.env` | Ordner muss gehören |
| --- | --- | --- | --- |
| App (`status`) | UID 10001 | `STATUS_DATA` | 10001 |
| Healthchecks | UID 999 | `HC_DATA` | 999:999 |
| Beszel | root | `BESZEL_DATA` | egal (root schreibt überall) |
| Signal (`signal-api`, Profil `signal`) | UID 1000 | `SIGNAL_DATA` | 1000:1000 |

Bei einem eigenen Pfad kopiert Docker **weder Inhalt noch Besitzer**, und einen fehlenden Ordner legt es als root an.
Dann können App, Healthchecks und Signal dort nicht schreiben. Deshalb die Ordner vorher mit den passenden Rechten
anlegen.

## Neue Installation

Vor dem ersten `docker compose up -d` (Schritte aus der [Installation](index.md)) die Ordner anlegen – ohne `sudo`, über
einen kurzen Hilfscontainer:

```bash
docker run --rm -v /srv/quietboard:/d alpine:3.22 sh -c \
  'mkdir -p /d/status /d/healthchecks /d/beszel /d/signal && chown 10001 /d/status && chown 999:999 /d/healthchecks && chown 1000:1000 /d/signal'
```

Dann in `.env`:

```bash
STATUS_DATA=/srv/quietboard/status
HC_DATA=/srv/quietboard/healthchecks
BESZEL_DATA=/srv/quietboard/beszel
SIGNAL_DATA=/srv/quietboard/signal
```

Mit dem [Installer](index.md#alternativ-mit-dem-installer) reicht `QB_DATA_DIR=/srv/quietboard` beim ersten Aufruf – er
erledigt beide Schritte.

Das kleine Volume `healthchecks-setup` (Startskript der App für Healthchecks) bleibt ein Docker-Volume. Es enthält nur
Dateien, die die App bei jedem Start neu schreibt.

## Wenn die Rechte nicht stimmen

QuietBoard meldet das verständlich:

- **App:** Ist ihr Ordner nicht beschreibbar, zeigt sie im Browser und im Log „Datenordner … nicht beschreibbar (UID 10001)“ mit dem Befehl zur Behebung.
- **Healthchecks:** `docker compose logs healthchecks` zeigt „Datenordner /data ist für UID 999 nicht beschreibbar“ mit Befehl; der Container wartet, statt ständig neu zu starten. Der Einrichtungsassistent weist darauf hin.
- **Signal:** Die Prüfung unter System → Benachrichtigungen schlägt fehl; das Log von `signal-api` nennt den Schreibfehler.

Beheben (Pfad anpassen), dann `docker compose up -d`:

```bash
docker run --rm -v /srv/quietboard/status:/d alpine:3.22 chown -R 10001 /d
docker run --rm -v /srv/quietboard/healthchecks:/d alpine:3.22 chown -R 999:999 /d
docker run --rm -v /srv/quietboard/signal:/d alpine:3.22 chown -R 1000:1000 /d
```

## Was man sonst wissen muss

- **Netzlaufwerke (NFS/SMB):** App, Healthchecks und Beszel speichern in SQLite. Auf Netzlaufwerken drohen Sperrprobleme und beschädigte Datenbanken – nur lokale Platten verwenden. NFS mit `root_squash` verhindert außerdem `chown` und blockiert Beszel (root).
- **SELinux** (Fedora, RHEL, Rocky, Alma): Eigene Pfade brauchen eine Kennzeichnung, sonst kommt „permission denied“ trotz richtiger UID. In einer `compose.override.yaml` die Volume-Zeile mit `:Z` wiederholen, z. B. `- /srv/quietboard/status:/data:Z` beim Dienst `status`.
- **Rootless Docker oder Podman:** Die UIDs im Container sind auf andere UIDs des Hosts abgebildet. Der Hilfscontainer oben setzt trotzdem die richtigen Rechte – `sudo chown` auf dem Host dagegen nicht (bei Podman alternativ `podman unshare chown`).
- **Synology und andere NAS:** Ordner auf einem lokalen Volume (z. B. `/volume1/docker/quietboard`) funktionieren, mit dem Hilfscontainer für die Rechte.
- **`docker compose down -v`** löscht bei eigenen Pfaden nur die Docker-Volumes, nicht die Ordner.

## Von Docker-Volumes umziehen

!!! warning "Vorher sichern"
    Einmal nach [Sicherung](backup.md) sichern. Der Umzug kopiert erst; die alten Volumes bleiben, bis du sie löschst.

```bash
cd ~/quietboard
D=/srv/quietboard
docker compose --profile signal --profile tunnel down          # stoppt alles, Daten bleiben
docker run --rm -v "$D:/d" alpine:3.22 sh -c 'mkdir -p /d/status /d/healthchecks /d/beszel /d/signal'
for v in status:status-data healthchecks:healthchecks-data beszel:beszel-data signal:signal-data; do
  docker volume inspect "quietboard_${v#*:}" >/dev/null 2>&1 || continue   # z. B. signal-data ohne Profil signal
  docker run --rm -v "quietboard_${v#*:}:/from:ro" -v "$D/${v%%:*}:/to" alpine:3.22 cp -a /from/. /to/ \
    || { echo "Kopieren von ${v#*:} fehlgeschlagen – alte Volumes NICHT löschen"; break; }
done
docker run --rm -v "$D:/d" alpine:3.22 sh -c 'chown -R 10001 /d/status && chown -R 999:999 /d/healthchecks && chown -R 1000:1000 /d/signal'
```

Prüfen, dass die Daten angekommen sind (`ls -l $D/*`), dann die vier Pfade in `.env` eintragen (siehe oben) und
`docker compose up -d`. In der App unter *System* prüfen, dass Healthchecks und Beszel verbunden sind und die Hosts
wieder erscheinen. Erst danach die alten Volumes entfernen:

```bash
docker volume rm quietboard_status-data quietboard_healthchecks-data quietboard_beszel-data quietboard_signal-data
```

Ältere Installationen (bis v0.9.4) hatten die Ordner über eine `compose.override.yaml` eingebunden. Die gilt weiter;
umstellen ist nicht nötig.

## Sichern

Mit Ordnern reicht es, den Stack kurz anzuhalten und die Ordner zu kopieren:

```bash
cd ~/quietboard && docker compose stop
sudo tar czf ~/quietboard-backup.tgz -C /srv quietboard ~/quietboard/.env ~/quietboard/config
docker compose start
```

Die SQLite-Dateien nicht im laufenden Betrieb kopieren – die Kopie kann sonst unvollständig sein. Das Archiv enthält
Zugangsdaten (`.env`): nur verschlüsselt außer Haus lagern.
