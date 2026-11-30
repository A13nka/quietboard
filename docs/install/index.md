# Installation

QuietBoard läuft als Docker-Compose-Stack auf einem Linux-Server: einem kleinen VPS, einer VM oder einem Mini-PC im Homelab.

## Voraussetzungen

| | Minimum | Empfohlen |
| --- | --- | --- |
| System | Debian 12/13 oder Ubuntu 22.04+ (andere Linux-Systeme mit Docker gehen auch) | Debian 13 |
| CPU / RAM | 1 vCPU / 1 GB | 2 vCPU / 2 GB |
| Disk | 10 GB frei | 20 GB |
| Software | Docker Engine mit Compose-Plugin (ab 2.24), `openssl` zum Erzeugen der Secrets | – |

Gemessen auf einer 2-GB-VM ohne Swap: Der ganze Stack braucht etwa 350 MB (Healthchecks ≈ 270 MB, App ≈ 50–70 MB, Beszel ≈ 15 MB); mit Signal kommen ≈ 180 MB dazu.

Docker installieren (falls noch nicht vorhanden): [docs.docker.com/engine/install](https://docs.docker.com/engine/install/). Danach den eigenen Benutzer in die Gruppe `docker` aufnehmen (`sudo usermod -aG docker $USER`, neu anmelden).

## Was installiert wird

Die `compose.yaml` enthält fünf Dienste – jeder ist so eingerichtet, wie es seine eigene Doku vorsieht:

| Dienst | Aufgabe | läuft |
| --- | --- | --- |
| `status` | die App: Oberfläche, Meldungen, Host-Installer; verbindet und richtet die anderen ein | immer |
| `healthchecks` | Jobs und Pings ([Healthchecks](https://healthchecks.io)) | immer |
| `beszel` | Hosts und Metriken ([Beszel](https://beszel.dev)) | immer |
| `signal-api` | Versand über Signal | nur mit `--profile signal` |
| `cloudflared` | Cloudflare Tunnel | nur mit `--profile tunnel` |

Pflicht in `.env` sind drei Secrets. Alles Weitere – dein Konto, die Logins für Healthchecks und Beszel, die Keys –
richtet der **Einrichtungsassistent** in der App ein.

## Installation

```bash
mkdir ~/quietboard && cd ~/quietboard
wget https://github.com/A13nka/quietboard/releases/latest/download/compose.yaml
wget -O .env https://github.com/A13nka/quietboard/releases/latest/download/env.example
chmod 600 .env
```

In `.env` die drei Secrets eintragen. Die Vorlage nennt zu jedem den Befehl, mit dem du ihn erzeugst:

| Wert | Wofür | Erzeugen |
| --- | --- | --- |
| `HC_SECRET_KEY` | Healthchecks (signiert Sitzungen und API-Keys) | `openssl rand -hex 32` |
| `BESZEL_ADMIN_PASSWORD` | Superuser, den Beszel beim ersten Start anlegt; die App richtet Beszel damit ein | `openssl rand -hex 24` |
| `VAPID_PRIVATE_KEY` | Push aufs Handy | `docker compose run --rm --no-deps status python -m app.push genkey` |

Ohne `openssl` geht es auch: Felder leer lassen, starten, Konto anlegen – der Einrichtungsassistent zeigt dann fertig
erzeugte Zeilen zum Kopieren in `.env`. Danach `docker compose up -d`.

Dann starten und den Einrichtungscode holen:

```bash
docker compose up -d
docker compose logs status | grep Einrichtungscode
```

Fehlt ein Secret, startet die App trotzdem und sagt im Log und im Browser, welcher Wert fehlt und wie du ihn erzeugst.
Eine Mail-Adresse oder ein SMTP-Server sind für die Installation nicht nötig; den Mailserver kannst du später in der Oberfläche eintragen.

## Der Einrichtungsassistent

`http://<server>:8088` öffnen und mit dem Einrichtungscode das Admin-Konto anlegen (Mail und Passwort). Danach führt
**System → Einrichtung** Schritt für Schritt weiter; jeder Schritt wird geprüft, bevor er grün wird:

1. **Konto** – angelegt.
2. **Grundlagen** – sind alle Secrets da, sind die Datenordner beschreibbar? Fehlt ein Secret, zeigt der Assistent eine fertig erzeugte Zeile zum Kopieren in `.env`; bei anderen Problemen Ursache und Befehl zur Behebung.
3. **Healthchecks** – richtet die App beim Anlegen des ersten Kontos selbst ein: deinen Login (Mail und Passwort deines Kontos), ein Projekt und die Keys. Fehlte da noch ein Secret, macht es später der Knopf „Einrichten“. Bis dahin wartet Healthchecks (`docker compose ps` zeigt ihn als „starting“). Läuft Healthchecks woanders: Adresse, API-Key und Ping-Key eintragen.
4. **Beszel** – verbindet sich mit dem Superuser aus `.env`; deinen eigenen Login (Mail und Passwort deines Kontos) legt die App beim ersten Konto mit an, sonst der Knopf „Einrichten“. Läuft Beszel woanders: Adresse und Superuser eintragen.
5. **Benachrichtigungen** (optional) – Mailserver direkt in der Oberfläche, Push, Signal.
6. **Erster Host** – den Befehl aus **System → Host hinzufügen** auf jedem Rechner ausführen.

!!! tip "Der Server ist auch ein Host"
    Die Compose startet nur QuietBoard selbst. Damit der Server in der Host-Liste erscheint (CPU, RAM, Disk, Updates), auf ihm einmal den Befehl aus **System → Host hinzufügen** ausführen – genau wie auf jedem anderen Rechner.

Weitere Einstellungen stehen kommentiert in `.env`, zum Beispiel `TZ`, `SITE_NAME`, `BIND_ADDR` (nur an eine Adresse
binden, siehe [Netzwerk](network.md)), die Adressen für Hosts und SMTP für Mails. Eine bestimmte Version statt der
neuesten: die `compose.yaml` aus diesem Release laden (`…/releases/download/v0.9.5/compose.yaml`) oder
`QB_VERSION=v0.9.5` in `.env`. Daten in Ordnern statt Docker-Volumes: [Daten in eigenen Ordnern](storage.md).

## Alternativ: mit dem Installer

Wer es lieber automatisch mag, nimmt den Installer. Er macht dasselbe wie die Schritte oben und erledigt zusätzlich,
was ein Container nicht sehen kann; den Rest macht auch hier der Einrichtungsassistent:

```bash
curl -fsSL https://github.com/A13nka/quietboard/releases/latest/download/install.sh | bash
```

| | Von Hand (`docker compose up`) | Installer |
| --- | --- | --- |
| Secrets | selbst erzeugen (Befehle in `.env`) | erzeugt sie |
| Adressen für Hosts und Links | aus der Adresse, unter der du die App öffnest – bei einem Namen `HC_PUBLIC_URL` selbst eintragen | trägt die IP des Servers fest in `.env` ein (oder `PUBLIC_HOST=…`) und schränkt `HC_ALLOWED_HOSTS` darauf ein |
| Server mit öffentlicher IP ohne `BIND_ADDR` | selbst prüfen ([Netzwerk](network.md)) | warnt |
| Daten in eigenen Ordnern | Befehle aus [Daten in eigenen Ordnern](storage.md) | `QB_DATA_DIR=/srv/quietboard` |
| Ausgabe | `docker compose logs status` | Adressen und Einrichtungscode |
| Aktualisieren | neue `compose.yaml` laden, `pull`, `up` | erneut ausführen |
| Vertrauen | du siehst jeden Schritt | ein Skript aus dem Netz läuft mit deinen Rechten – vorher lesen oder aus dem [Release-Paket](#aus-dem-release-paket) nehmen |

Weitere Optionen per Umgebung vor `bash`: `QB_VERSION=v0.9.5`, `QB_DIR=/opt/quietboard` (Ordner muss für deinen Benutzer
beschreibbar sein), `TZ`, `SITE_NAME`, `LANGUAGE=de|en` (Sprache der Ausgabe und der Meldungen) sowie `SMTP_*`.

## Nach der Einrichtung

1. **Auf dem Handy:** App im Browser öffnen, zum Home-Bildschirm hinzufügen, unter System „Mitteilungen aktivieren“ (braucht HTTPS, siehe [Netzwerk](network.md)).
2. **Jobs** (Backups, Skripte) überwachen: [Jobs und Checks](../jobs.md).
3. **Sicherung:** `.env` enthält alle Secrets – mit den Daten zusammen sichern ([Sicherung](backup.md)).

## Aus dem Release-Paket

Wer die Dateien prüfen möchte: unter [Releases](https://github.com/A13nka/quietboard/releases) `quietboard-vX.Y.Z.tar.gz` und `SHA256SUMS` laden, prüfen, entpacken, starten:

```bash
sha256sum -c SHA256SUMS --ignore-missing
tar xzf quietboard-v*.tar.gz && cd quietboard-v*/
cp .env.example .env && chmod 600 .env && nano .env    # die drei Secrets eintragen
docker compose up -d
```

Oder im entpackten Ordner den Installer starten: `./install.sh`.

## Weiter

- [Netzwerk und HTTPS](network.md) · [Aktualisieren und Versionen](update.md) · [Sicherung und Deinstallation](backup.md)
