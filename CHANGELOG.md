# Changelog

Alle nennenswerten Änderungen. Versionen folgen [Semantic Versioning](https://semver.org/lang/de/);
Releases entstehen mit `make release VERSION=X.Y.Z`: Image-Tags `vX.Y.Z`, `vX.Y`, `vX`, `latest` und ein GitHub-Release
mit Quellcode, Installationspaket, `compose.yaml`, `env.example`, `install.sh`, SBOM und Prüfsummen.

## Unveröffentlicht

## 0.10.4 – 2026-12-24

### Behoben
- Beschreibung eines Jobs wurde beim Bearbeiten und beim YAML-Import still auf 500 Zeichen gekürzt. Jetzt bleibt sie
  vollständig; über 10 000 Zeichen gibt es eine Fehlermeldung.
- Synology (`dsm-report`): Eine Antwort wie „No update available“ galt als verfügbares DSM-Update.

### Verbessert
- Passwort ändern oder zurücksetzen kann auf Wunsch auch alle API-Tokens des Kontos widerrufen (Häkchen in
  System → Konto, Rückfrage beim Zurücksetzen durch einen Admin, `tools.cli passwd --revoke-tokens`).

### Abhängigkeiten
- **Healthchecks v5.0.3 → v5.1:** u. a. Sicherheitskorrekturen (Webhook-Header ohne Zeilenumbrüche, besserer Schutz
  gegen wiederverwendete TOTP-Codes), Mails mit Anhängen im Ping-Inhalt. Healthchecks hebt seine Datenbank beim ersten
  Start selbst an (drei Migrationen); zurück auf v5.0.3 geht es danach nur mit einer Sicherung.
- `cloudflared` (Profil `tunnel`) 2026.11.1 → 2026.12.2: Verbindung zur Cloudflare-Edge nur noch mit TLS 1.3, Tunnel
  holt beim Start seine Einstellungen vorab (Bootstrap), Go 1.27.5 mit Korrekturen in crypto/tls.
- Dependabot schlägt jetzt auch Updates für die Images in `compose.yaml` vor (Healthchecks, Beszel, Signal, cloudflared).
- Signal-Dienst 0.101 → 0.102.
- Python im Image 3.13.18 → 3.15.3.
- FastAPI 0.168.4, Uvicorn 0.58.0, HTTPX 0.29.0, PyYAML 6.0.5, webauthn 3.1.0 (Passkeys: strengere Prüfung, ES384).

## 0.10.3 – 2026-12-12

### Verbessert
- **Passkey hinzufügen in zwei klaren Schritten** (System → Sicherheit): erst mit einem vorhandenen Faktor bestätigen, der
  Dialog nennt ihn beim Namen, dann den neuen anlegen. Vorher stand „Passkey hinzufügen“ über der Bestätigung, und der neue
  Sicherheitsschlüssel wurde dort abgewiesen. Klappt das Anlegen nicht, geht es ohne neue Bestätigung noch einmal (10 min).
- Meldungen sagen, woran es lag, statt „abgebrochen oder nicht verfügbar“.

## 0.10.2 – 2026-12-11

### Neu
- **Host-Skripte aus der App aktualisieren** (Updates → Host-Skripte): Die App zeigt, welcher Host ältere QuietBoard-Skripte
  hat, und erneuert sie per Knopf, auch alle auf einmal, bestätigt mit dem zweiten Faktor. Der Host muss es erlauben
  (`qb-remote --scripts`) und tauscht nur, wenn die **Signatur** des Projekts stimmt und die Version nicht älter ist. Besteht
  die neue Fassung ihren Selbsttest nicht, kommt die alte zurück. Doku: Hosts → Updates aus der App.
- `qb-remote --version` und `--status` zeigen die Version der Skripte.

### Behoben
- **Nach einem Neustart der App dauerte die erste Seite bis zu 10 s**, wenn kein Cloudflare Tunnel läuft und das DNS im
  Netz träge antwortet: Die App suchte erst den Container `cloudflared`. Direkte Zugriffe warten darauf nicht mehr.

### Hinweis zum Update
- Bestehende Hosts brauchen einmal noch den Weg von Hand: `upgrade-host.sh --apply --remote-scripts`. Den Befehl zeigt die
  App beim Host an.

## 0.10.1 – 2026-12-10

### Behoben
- **„Neustart nötig“ blieb nach einem Neustart von Hand stehen**, bis zum nächsten Tagesbericht. Der Host schickt jetzt
  nach jedem Neustart einen frischen Update-Bericht (`qb-remote`, etwa 2 min nach dem Start).
- **„Host entfernen“ löschte in Beszel alle Einträge mit demselben Namen**, bei einem doppelten Host also auch den
  richtigen samt Verlauf. Jetzt geht nur der gewählte Eintrag weg, der andere behält Verlauf, Jobs und Freigaben.
- **„Host hinzufügen“ ersetzte einen vorhandenen Beszel-Agent**, den QuietBoard nicht angelegt hat. Zusatzlaufwerke gingen
  verloren, und der Host stand doppelt in Beszel. Er bleibt jetzt unverändert; `QB_AGENT_REPLACE=1` ersetzt ihn und
  übernimmt Zusatzlaufwerke und Token, `QB_AGENT_MODE=keep` fasst den Agent nie an.

### Neu
- **Adresse für Hosts** (System → Host hinzufügen, oder `HOST_URL`): für Server, die Hosts unter einer anderen Adresse
  erreichen als der Browser. Hinter Cloudflare Access bekam der Host bisher die Anmeldeseite statt des Skripts.

### Hinweis zum Update
- Auf schon angebundenen Hosts den Befehl aus „Host hinzufügen“ noch einmal ausführen oder `upgrade-host.sh --apply`, damit
  der Bericht nach dem Neustart kommt. Der Server geht ohne weitere Schritte.

## 0.10.0 – 2026-12-10

### Neu
- **Updates aus der App** (Doku: Hosts → Updates aus der App): Unter Updates je Host „Sicherheitsupdates einspielen“,
  „Alle Updates einspielen“ und „Neu starten“. Die App schickt keine Befehle: Der Host fragt alle 5 min mit seinem
  eigenen Melde-Token nach (`qb-remote`, Timer `qb-remote.timer`) und führt nur fest eingebaute Aktionen aus, die
  in `/etc/hc.conf` freigegeben sind (`QB_REMOTE_UPDATE=no|security|all`, `QB_REMOTE_REBOOT`, `QB_REMOTE_DOCKER`;
  Standard: nichts). Docker-Pakete bleiben bei „alle Updates“ unverändert, Mailcow wird nie angefasst. Jede
  Anforderung landet mit Ergebnis und Protokoll unter Updates und als Meldung; nicht abgeholte verfallen nach 1 h.
- **Fortschritt der Updates:** Oben unter Updates und in der Übersicht steht, wann der Host die Anforderung etwa abholt,
  wie weit er ist (Herunterladen 26/48, Installieren 57 % mit Paketname), ob ein Neustart läuft, und das Ergebnis.
- **Rechte auf dem Host festlegen:** `qb-remote --allow security|all|no`, `--reboot`, `--docker` (zurück: `--no-reboot`,
  `--no-docker`), auch kombiniert. Kein Paket und kein Bearbeiten von `/etc/hc.conf` nötig. Die App zeigt unter Hosts und
  Updates je Host, was erlaubt ist, mit den Befehlen zum Kopieren.
- **Zweiter Faktor** zum Bestätigen heikler Aktionen (System → Sicherheit): Passkey (WebAuthn, mit
  Benutzer-Verifikation) und Authenticator-App (TOTP). Gilt auch bei Anmeldung über Cloudflare Access. Der erste
  Faktor braucht einen Einrichtungscode aus dem Server-Log (wird vor dem QR-Code abgefragt); weitere nur mit einem
  vorhandenen. Notfall:
  `python -m app.mfa reset <email>` im Container.
- `upgrade-host.sh`: tauscht auch `qb-remote` und legt den Timer an; neue Optionen `--remote=security|all|no`,
  `--remote-reboot`, `--remote-docker`. `install-host.sh` versteht `QB_REMOTE_UPDATE`,
  `QB_REMOTE_REBOOT` und `QB_REMOTE_DOCKER`.

### Hinweis zum Update
- Nur das Image wechselt (`QB_VERSION`), die `compose.yaml` bleibt. Auf den Hosts ändert sich nichts, bis du
  Fernupdates dort freigibst: Befehl aus „Host hinzufügen“ noch einmal ausführen, dann `qb-remote --allow security`.

### Abhängigkeiten
- Neu: `webauthn` (py_webauthn, BSD-3-Clause) mit `cbor2`, `pyOpenSSL`, `pyasn1`, `pyasn1-modules`; `segno`
  (QR-Code, BSD-3-Clause).

## 0.9.8 – 2026-12-04

### Oberfläche
- **Behoben: Vorlage beim Job anlegen griff nur halb.** Wer nach dem ersten Tippen die Vorlage wechselte (z. B. auf
  „Proxmox VE“), behielt die alten Werte der vorigen Vorlage in den Feldern – vor allem „Wie meldet er sich?“ blieb auf
  „Helfer hc“. Der Job entstand dann als Skript-Job, und der Proxmox-Webhook traf ihn nie. Jetzt übernimmt der Wechsel
  die Werte der Vorlage; Host und Name bleiben.
- **Proxmox-Jobs:** Das Formular und die Anleitung sagen, wo die Job-ID steht (PVE: Backup-Job → Erweitert) und dass
  „Jetzt ausführen“ in PVE keine Job-ID mitschickt – ein Job mit Job-ID meldet sich dann erst beim geplanten Lauf.
- **Cron-Hilfe:** Bei „an bestimmten Wochentagen“ ist kein Tag mehr vorab angehakt (vorher Mo–Fr; wer nur So
  anklickte, bekam So–Fr).

## 0.9.7 – 2026-11-30

### Installation
- **Push-Schlüssel entfällt in `.env`:** Ist `VAPID_PRIVATE_KEY` leer, erzeugt die App den Schlüssel beim ersten Start
  selbst und legt ihn neben den Push-Abos ab (`/data/vapid.key`, nur für die App lesbar). Pflicht sind damit nur noch
  `HC_SECRET_KEY` und `BESZEL_ADMIN_PASSWORD`; `install.sh` erzeugt den Schlüssel nicht mehr. Ein Wert in `.env` geht
  weiter vor – bestehende Installationen ändern sich nicht.

## 0.9.6 – 2026-11-30

### Oberfläche
- **Mailserver in der Oberfläche** (System → Benachrichtigungen): Server, Verschlüsselung, Benutzer, Passwort, Absender.
  Gespeichert wird erst nach erfolgreicher Anmeldung am Server, danach geht eine Testmail raus; das Passwort zeigt die
  Oberfläche nie wieder an. Steht `SMTP_HOST` in `.env`, gilt `.env` (nur Anzeige). Gilt nur für QuietBoard.
- **Benutzerverwaltung:** Liste mit Rolle und letzter Anmeldung; je Konto Name und Rolle ändern, Passwort zurücksetzen
  (Einmal-Passwort, Sitzungen enden), löschen. **Einladungen** per Mail oder Link: die Person wählt ihr Passwort selbst,
  der Link gilt einmal und 7 Tage (Token nur als Hash gespeichert, im Fragment der Adresse – nicht im Log).
- **Cron-Prüfung beim Tippen** mit Beschreibung in Worten und den nächsten drei Läufen; **Hilfe-Fenster** zum Erstellen
  (alle x Minuten, stündlich, täglich, an Wochentagen, monatlich). Der Server prüft mit denselben Regeln.
- **Job-Anleitung:** Befehle lassen sich teilweise markieren; optionaler **Pfad zum Skript** (beim Job gespeichert oder
  direkt in der Anleitung) liefert fertige Befehle: Test mit `sudo hc run`, Cronjob mit dem Zeitplan des Jobs in einem
  Befehl, wahlweise systemd-Service und -Timer.
- **Host hinzufügen** schließt sich, sobald der neue Host sich angemeldet hat, und meldet ihn; dazu ein Knopf „Schließen“.

### Einrichtung
- Beim Anlegen des ersten Kontos legt die App die Logins in **Healthchecks und Beszel** gleich mit an (Mail und
  Passwort des Kontos), sofern `HC_SECRET_KEY` und `BESZEL_ADMIN_PASSWORD` schon in `.env` stehen. Nicht, wenn `.env`
  einen eigenen Login vorgibt (`ADMIN_EMAIL`/`ADMIN_PASSWORD`). Sonst bleibt der Knopf im Assistenten.

### Behoben
- Alte `.env` mit `ADMIN_EMAIL`/`ADMIN_PASSWORD` und frisch aufgesetztes Beszel: Beszel legte seinen Superuser mit
  `BESZEL_ADMIN_*` an, die App meldete sich mit `ADMIN_*` an und blieb bei „Quelle gestört: beszel“. Die App probiert
  jetzt beide.

## 0.9.5 – 2026-11-30

### Fünf Dienste, Einrichtung über den Assistenten
- `compose.yaml` enthält genau fünf Dienste: `status`, `healthchecks`, `beszel`, `signal-api` (Profil `signal`),
  `cloudflared` (Profil `tunnel`). `healthchecks-init`, `beszel-init` und die eingebetteten Skripte entfallen; jeder
  Dienst ist so eingerichtet, wie seine eigene Doku es vorsieht.
- Pflicht in `.env` sind drei Secrets: `HC_SECRET_KEY`, `BESZEL_ADMIN_PASSWORD`, `VAPID_PRIVATE_KEY` (`.env.example`
  nennt zu jedem den Befehl). Eine Mail-Adresse ist nicht mehr nötig. Fehlt ein Wert, startet die App trotzdem und
  sagt im Log, auf der Seite für das erste Konto und im Assistenten, welcher fehlt und wie man ihn erzeugt. Nach dem
  Anmelden zeigt der Assistent fertig erzeugte Zeilen zum Kopieren in `.env` – `openssl` ist dafür nicht nötig.
- **Einrichtungsassistent** (System → Einrichtung): Konto · Grundlagen (.env, Rechte) · Healthchecks · Beszel ·
  Benachrichtigungen · erster Host, jeder Schritt geprüft. Healthchecks legt die App über ein Startskript an (Admin mit
  Mail und Passwort des Kontos, Projekt, Keys – Healthchecks bekommt nur Hashes); bis dahin wartet Healthchecks.
  Beszel legt seinen Superuser selbst an (`USER_EMAIL`/`USER_PASSWORD`); dein persönlicher Login kommt aus dem
  Assistenten. Laufen Healthchecks oder Beszel woanders, trägt man Adresse und Zugang im Assistenten ein.
- Daten wahlweise in eigenen Ordnern: `STATUS_DATA`, `HC_DATA`, `BESZEL_DATA`, `SIGNAL_DATA` in `.env`. Ist der Ordner
  der App nicht beschreibbar, zeigt sie Ursache und Befehl statt abzubrechen; Healthchecks meldet falsche Rechte im Log.
- `install.sh` bleibt als optionaler Weg: erzeugt die Secrets, trägt die Server-IP und `HC_ALLOWED_HOSTS` ein, warnt
  bei öffentlicher IP ohne `BIND_ADDR`, legt mit `QB_DATA_DIR` die Ordner mit den richtigen Rechten an. `generate-env.sh`
  entfällt.
- Fehlt `config/checks.yaml`, gilt eine leere Konfiguration statt einer Fehlermeldung. Links zu Healthchecks und
  Beszel nutzen ohne eingetragene Adresse die, unter der die App geöffnet wurde.

### Behoben
- Mit `QB_DATA_DIR` legten Installer und Doku den Signal-Ordner als root an; `signal-api` 0.101 läuft als UID 1000 und
  konnte dort nicht schreiben.

### Hinweis zum Update
- Neue `compose.yaml` laden. `.env` bleibt gültig (`ADMIN_EMAIL`, `ADMIN_PASSWORD`, `HC_SECRET_KEY` gelten weiter).
  Die Healthchecks-Keys müssen jetzt in `.env` stehen: `install.sh` übernimmt sie aus dem Volume `bootstrap`, von Hand
  ein Befehl aus der Doku (Aktualisieren). Dann `docker compose pull && docker compose up -d --remove-orphans`.
- `HC_EXTRA_HOSTS` entfällt; `HC_ALLOWED_HOSTS` (Standard `*`) ersetzt es. Der Zweitname `status-app` kommt bei Bedarf
  über `compose.override.yaml` (Doku: Übernahme).

## 0.9.2 – 2026-11-27

### Hinweis zum Update
- `compose.yaml` neu herunterladen: Der App-Container läuft jetzt gehärtet (Dateisystem nur lesbar, keine
  Linux-Capabilities, `no-new-privileges`). Geschrieben wird weiterhin nur nach `/data`.
- Fehlt `HC_PING_ENDPOINT` in der `.env`, bekommen Hosts jetzt die Adresse der App mit Port 8000 statt
  `localhost` (dort gingen alle Pings ins Leere).

### Behoben
- Meldungen werden außerhalb des Abrufs zugestellt: Ein hängender Mailserver oder ein langsamer Push-Dienst hält
  weder den nächsten Abruf noch die Oberfläche auf. Push an mehrere Geräte geht gleichzeitig hinaus.
- Nach dem Anlegen, Ändern, Pausieren oder Löschen eines Jobs zeigt die Oberfläche sofort den neuen Stand (vorher
  manchmal den von vor der Änderung).
- Namen vertrauter Proxys (`TRUSTED_PROXIES`, Beszel) werden im Hintergrund aufgelöst. Ein gestörter DNS-Server legt
  die App nicht mehr lahm.
- PBS mit Fingerprint: Das Zertifikat wird schon im TLS-Handshake geprüft. Das PBS-Token geht nie über eine
  ungeprüfte Verbindung hinaus.
- Update-Berichte: `kind` wird geprüft (a–z, 0–9, `-`, `_`, höchstens 20 Zeichen). Obergrenzen: 10 Berichtsarten je
  Host, 500 Hosts. Ein fehlerhaftes Skript kann `updates.json` nicht mehr unbegrenzt wachsen lassen.
- Nach einem Neuaufsetzen von Healthchecks liest die App die neuen Keys nach der ersten Ablehnung selbst ein.
- Morgenmeldung: Scheitert die Zustellung, folgen die Versuche nach 5, 15 und 30 min statt alle 30 s. Ohne
  eingerichteten Kanal wird es gar nicht erst versucht.
- Ereignisse der letzten 24 h werden um die Zeitumstellung herum richtig erkannt. „Zuletzt gesehen“ von Hosts steht
  in der eigenen Zeitzone.
- Beszel: Die App meldet sich nicht mehr bei jedem Abruf neu an.
- YAML-Import: höchstens 200 000 Zeichen, ohne Aliase (`*name`), ausgewertet außerhalb der Event-Loop.
- Synology: Werte in `quietboard.conf` sind quotiert. Scheitert `synopkg`, meldet `dsm-report` einen Fehler statt
  eines leeren Berichts, der das NAS „aktuell“ aussehen ließ.
- Zugangsdaten (`beszel.json`) entstehen von Anfang an nur für die App lesbar und werden dauerhaft geschrieben.
- Der Einrichtungscode steht höchstens einmal pro Minute im Log.

### Geändert
- Abhängigkeiten der CI aktualisiert (GitHub Actions, pytest 9, pre-commit 4.7).

## 0.9.1 – 2026-11-27

### Behoben
- Die Liste „Zuletzt mit dem gemeinsamen Token“ (System → Melde-Tokens) zeigt jetzt auch Absender über den
  Signal-Weg (`/api/ingest/signal/<Token>`, z. B. Dockhand-Bridge). Vorher fehlten sie dort, und nach dem Abschalten
  des gemeinsamen Tokens wären ihre Meldungen unbemerkt ausgeblieben.

## 0.9.0 – 2026-11-27

### Hinweis zur Anbindung der Hosts
Abwärtskompatibel: Hosts mit älteren Skripten und das gemeinsame `INGEST_TOKEN` funktionieren unverändert weiter.

- **Neu angebundene Hosts** bekommen bei der Installation ein **eigenes Melde-Token**. Es gilt nur für ihren
  eigenen Namen und lädt keinen Installer.
- **Bestehende Hosts** holen es sich mit `upgrade-host.sh --apply --register`. Dabei ändert sich nur der Wert von
  `STATUS_INGEST_TOKEN` in `/etc/hc.conf`.
- Unter *System → Melde-Tokens der Hosts* stehen alle Tokens. Dort lässt sich das gemeinsame Token abschalten,
  sobald es niemand mehr nutzt (die Liste zeigt, wer es zuletzt benutzt hat).

### Neu
- Tokens je Host:
  - Ein übernommener Host kann keine Berichte mehr für andere Hosts schicken und den Installer mit allen Zugangsdaten
    nicht laden.
  - Ist das gemeinsame Token abgeschaltet, enthält der Befehl aus „Host hinzufügen“ ein Installer-Token, das nach
    1 h abläuft.
- Warnung (Log und System), wenn ein Proxy vor der App sitzt, der nicht in `TRUSTED_PROXIES` steht.
- CI prüft die festgelegten Pakete mit `pip-audit`.

### Behoben
- Sicherheit:
  - FastAPI/starlette, uvicorn, PyJWT und PyYAML auf aktuelle Versionen mit bekannten Lücken-Behebungen.
  - Enge Größengrenzen für Anfragen: Ein großer JSON-Körper an die Anmeldung konnte die App ohne Konto zum Absturz
    bringen. Das Speicherlimit der App steigt auf 192 MB.
  - `CF-Connecting-IP` gilt nur noch von `cloudflared` (`CLOUDFLARE_PROXIES`). Hinter Nginx Proxy Manager & Co.
    konnte ein Client seine Adresse sonst selbst wählen.
  - Viele Fehlversuche auf ein Konto bremsen es (ein Versuch je 30 s), statt es zu sperren – sonst ließe es sich von
    außen dauerhaft blockieren.
  - Push-Geräte werden beim Abmelden und beim Löschen eines Kontos entfernt.
  - Auch ohne Anmeldung (`ALLOW_NO_AUTH`, nur für Tests) werden schreibende Anfragen fremder Seiten abgewiesen.
- Alarme:
  - Nach dem Zurückschalten der Job-Alarme auf Healthchecks bekommen Jobs, die im Modus „QuietBoard“ angelegt
    wurden, wieder Integrationen.
  - „Security-Update überfällig“ wird wiederholt, bis die Meldung zugestellt ist.
  - Ein nie zugestellter, von selbst behobener Ausfall führt später nicht mehr zu „War 3 d ausgefallen“.
  - Ein gelöschtes Lebenszeichen `quietboard/app` wird neu angelegt (`HEARTBEAT=0` schaltet es ab).
- Hosts:
  - Der Synology-Installer funktioniert auch über sudo.
  - Den Host-Befehl erneut ausführen, während `unattended-upgrades` läuft, bricht nicht mehr ab (apt wartet bis 5 min auf die Sperre).
  - `updates-report` erkennt Security-Updates auch, wenn apt hinter der Quelle noch Abhängigkeiten anhängt.
- Ein Fehler von Docker Hub (z. B. 429) löscht keine bekannten Image-Updates mehr.
- Doku: Ein Proxy direkt auf dem Server braucht das Gateway des Docker-Netzes in `TRUSTED_PROXIES`.

## 0.8.0 – 2026-11-26

Nur der Server ändert sich; Hosts brauchen nichts.

### Behoben
- Oberfläche: Aufgeklappte Abschnitte und noch nicht gespeicherte Eingaben bleiben beim automatischen Neuladen (alle 30 s) erhalten.
- Ist der Server nicht erreichbar, zeigt die App den letzten Stand deutlich als „offline – Stand vom …“ (mit Datum, wenn nicht von heute) statt ihn als aktuell auszugeben.
- Datendateien werden dauerhaft gespeichert (fsync, atomar). Eine unlesbare Datei wird als `*.kaputt-<Zeit>` beiseitegelegt statt beim nächsten Speichern überschrieben.
- Fehlerhafte Eingaben an Ingest- und Push-Routen ergeben 400 statt 500; Meldungen mit ungewöhnlichem Inhalt (Liste, reiner Text) kommen trotzdem an.
- Der letzte lokale Admin kann nicht mehr herabgestuft werden (auch nicht von Admins über Cloudflare Access); unbekannte Konten ergeben 404.
- Höchstens 10 Push-Geräte pro Konto.
- Fehlermeldungen wie „Job … gibt es schon“ erscheinen jetzt auch auf Englisch.
- `install.sh` schreibt sein Log in eine eigene Temp-Datei.

### Intern
- Lieferkette:
  - GitHub Actions auf Commit-Hashes, Basis-Image `python:3.13.18-slim` per Digest; Dependabot hält sie aktuell.
  - Alle Python-Abhängigkeiten mit Prüfsummen in `requirements.lock` (`make lock`); das Image installiert nur diese Datei.
- CI: gitleaks prüft die ganze Git-Historie; Images werden erst nach bestandener CI gebaut.
- `app/sources.py`: PBS-Abruf und Versionsvergleich aus `main.py` herausgelöst.

## 0.7.0 – 2026-11-26

### Hinweis zur Anbindung der Hosts
Der Server lässt sich allein aktualisieren – Hosts mit älteren Skripten melden weiter wie bisher. Die neuen Fassungen
von `hc` und `updates-report` bekommen Hosts auf zwei Wegen:

- **Mit QuietBoard eingerichtet:** den Befehl aus *System → Host hinzufügen* erneut ausführen.
- **Von Hand oder mit älteren Skripten eingerichtet:** `hosts/upgrade-host.sh` aus dem Release-Paket. Es tauscht nur
  diese zwei Dateien, prüft vorher und zeigt, was sich ändert, und kann alles zurückdrehen (siehe
  [Aktualisieren → Hosts von Hand](docs/install/update.md)).

Zwei Änderungen im Verhalten:

- `hc ping` liest Text von stdin nur noch mit `-` am Ende (`… | hc ping <slug> log -`). Das Umstellungsskript
  findet solche Stellen und ergänzt das `-` auf Wunsch.
- `hc` und `updates-report` brauchen `HC_PING_BASE` und `STATUS_INGEST_URL` in `/etc/hc.conf`. Ältere Fassungen hatten
  dafür einen eingebauten Standard.

### Behoben
- **`hc run` führt den Befehl immer aus,** auch wenn die Konfiguration fehlt oder nicht lesbar ist (vorher brach es ab, und z. B. das Backup lief gar nicht). Der Start-Ping wartet nur noch 20 s statt bis zu 2 min. Für Jobs ohne root: `/etc/hc-ping.conf` (nur Ping-Daten).
- **`updates-report`:** Scheitert `apt`, meldet der Host einen Fehler statt „alles aktuell“, die App behält den letzten Stand und zeigt den Fehler. „Security“ nur noch aus der Paketquelle, nicht aus dem Paketnamen. Berichte älter als 3 Tage erscheinen als „veraltet“.
- **Host-Installer:** behält eigene Zeilen in `/etc/hc.conf` (z. B. `MAILCOW_DIR`) und den bisherigen Host-Namen; neue Hosts heißen `hostname -s` in Kleinbuchstaben. Werte werden gequotet, das Agent-Programm gegen seine Prüfsumme geprüft, und beim sudo-Weg stehen die Zugangsdaten nicht mehr in der Prozessliste. Vor dem Ersetzen eines fremden `beszel-agent`-Containers kommt ein Hinweis.
- `generate-env.sh`: Fehlte der Zeilenumbruch am Ende der `.env`, wurde der erste neue Wert an den letzten angehängt (Secret unbrauchbar).
- `install.sh` aus `main` installiert die neueste Release-Version (Dateien und Image passen zusammen); `QB_VERSION=v0` oder `latest` funktionieren, gleitende Tags in `.env` bleiben beim erneuten Ausführen. Warnung bei öffentlicher Adresse ohne `BIND_ADDR`.
- `healthchecks-init` bricht mit Erklärung ab, wenn `ADMIN_EMAIL` geändert wurde, statt ein zweites Konto mit neuen Keys anzulegen; die Schlüsseldatei bleibt nicht im Init-Container liegen.
- Ping-Key von Healthchecks und Push-Adressen stehen nicht mehr im Klartext im Log.

### Neu
- PBS: Zertifikat per Fingerprint, eigener CA oder öffentlicher CA prüfen (5. Feld in `PBS_TARGETS`). Ohne Angabe wie bisher ungeprüft, mit Warnung im Log.

### Doku
- Netzwerk: Docker umgeht ufw – Beispiel mit `DOCKER-USER`; Host-Befehl nur im LAN, per VPN oder über HTTPS.
- Sicherung und Umzug brechen bei Fehlern ab, prüfen die Archive und sichern `compose.override.yaml` mit.
- Aktualisieren bei fester Version in `.env`; Agent-Benutzer und Gruppe `docker`.

## 0.6.0 – 2026-11-26

### Neu
- **Job-Alarme über QuietBoard:** kurze, einheitliche Meldungen über alle Kanäle (Push, Mail, Signal) – „fehlgeschlagen“ mit Exitcode und letzten Logzeilen, „überfällig“ mit letzter Meldung und Zeitplan, „wieder OK“ mit Ausfalldauer. Mehrere Ausfälle eines Abrufs kommen in einer Nachricht. Umschaltbar unter System → Job-Alarme; übernommene Installationen bleiben bei Healthchecks, bis du umstellst (Integrationen werden dabei gesichert und lassen sich wiederherstellen).
- **Lebenszeichen `quietboard/app`:** QuietBoard meldet sich bei jedem Abruf in Healthchecks; steht die App, meldet Healthchecks das selbst.
- Meldung, wenn Healthchecks oder Beszel länger als 15 Minuten nicht erreichbar sind; „Braucht Aufmerksamkeit“ und Morgenmeldung zeigen fehlende Quellen statt „alles grün“.
- `hc run` hängt Exitcode und Dauer ans Log an (für die Meldung). Hosts bekommen die neue Fassung mit dem Befehl aus „Host hinzufügen“.
- `PUBLIC_URL` für Links in Meldungen.

### Behoben
- Bearbeiten eines Jobs, Prioritätsänderung und YAML-Import setzten die Integrationen des Jobs in Healthchecks auf „E-Mail“ zurück; eigene Tags ohne Doppelpunkt gingen verloren. Jetzt bleiben sie; bei einer Prioritätsänderung werden nur die von QuietBoard verwalteten Integrationen getauscht. `hc_sync` setzt Kanäle nur noch, wenn `checks.yaml` sie festlegt.
- Gleiche Meldungen wurden nur nach Titel zusammengefasst: „down → up → down“ innerhalb von 30 Minuten verschluckte den zweiten Ausfall, und gleiche Titel verschiedener Hosts gingen verloren. Fehlgeschlagener Versand blockierte die Wiederholung. Unterdrückung jetzt nach Quelle und Zustand, erst nach erfolgreicher Zustellung, und übersteht Neustarts.
- Proxmox-Webhook: Nahm Healthchecks den Ping nicht an (Job gelöscht, Slug doppelt), ging die Meldung still verloren – jetzt meldet QuietBoard sie selbst.
- Meldungen aus eigenen Quellen (`source=nas`, `synology`, `dockhand` …) erscheinen unter „Braucht Aufmerksamkeit“.
- Neue Jobs, die gleich beim ersten Lauf ausfallen, werden gemeldet.
- Zwei Jobs mit derselben Ping-Adresse (z. B. `nightly.db` und `nightly-db`) werden abgelehnt.
- YAML-Import prüft erst alles und schreibt bei einem Fehler nichts; vorhandene Checks mit ungewöhnlichen Namen und OnCalendar-Zeitplänen lassen sich aktualisieren.
- `checks.yaml`: einzelne fehlerhafte Einträge (`digest_time: 10:30` ohne Anführungszeichen, leerer Host-Eintrag, `watch_images` ohne Image) werden übersprungen und gemeldet, statt Oberfläche oder Morgenmeldung lahmzulegen.
- Abrufe laufen nicht mehr gleichzeitig (konnte Beszel-Alarme doppelt anlegen).
- Beszel: ein ungültig gewordener App-Zugang wird neu eingerichtet; mit `BESZEL_APP_USER` funktioniert „Host hinzufügen“.
- Web Push: zu lange Nachrichten (Emojis) werden nach Bytes gekürzt.

## 0.5.3 – 2026-11-26

### Sicherheit
- Zugriffsschutz und Anmeldung gehärtet. Allen Installationen wird das Update empfohlen; Details folgen nach dem Release (siehe `SECURITY.md`).
- Weitergeleitete Header (`X-Forwarded-For`, `X-Forwarded-Proto`) gelten nur noch von vertrauten Proxys (`TRUSTED_PROXIES`, Standard `cloudflared`). Wer einen anderen Reverse-Proxy vor der App betreibt, trägt dessen Containernamen oder Netz dort ein.
- Schreibende Anfragen aus dem Browser müssen von der eigenen Seite kommen und JSON senden – jetzt auch bei Anmeldung über Cloudflare Access.
- Login-Sperre zusätzlich je Konto; Passwortänderung meldet alle anderen Sitzungen ab; Test-Mitteilungen nur für Admins.
- Antworten mit Sicherheits-Headern (kein Einbetten in fremde Seiten); Ingest-Token erscheint nicht mehr im Zugriffslog.

### Behoben
- Proxmox-Webhook: War `checks.yaml` fehlerhaft oder fehlte sie, antwortete die App mit Fehler 500 und das Ereignis ging verloren. Sehr lange Meldungen werden gekürzt statt abgelehnt; ein gekürzter Fehler bleibt ein Fehler.
- Die Warnung zu `checks.yaml` verschwindet, sobald die Datei wieder lesbar ist (vorher erst nach einem Neustart).
- Docker meldet den Container beim Start nicht mehr kurz als „unhealthy“.

## 0.5.2 – 2026-11-26

### Behoben
- `hc`, `updates-report`, `dsm-report`: wiederholen jetzt auch bei „Verbindung abgelehnt“ (bis zu 2 Minuten). Startete Healthchecks gerade neu – etwa durch ein nächtliches Volume-Backup –, ging die Abschlussmeldung eines Jobs verloren und der Job wurde rot. Hosts bekommen die neue Fassung mit dem Befehl aus „Host hinzufügen“.
- iOS-App: Die Leiste unten verrutschte auf kurzen Seiten (z. B. Updates) nach oben.
- Updates: Mehrere Docker-Berichte eines Hosts zeigten das Schild „docker“ mehrfach.

## 0.5.1 – 2026-11-25

### Behoben
- Beszel: Gibt es schon einen Webhook zur App (z. B. einer Vorgänger-App unter `status-app`), legt QuietBoard keinen zweiten an – sonst kam jeder Alarm doppelt.

### Geändert
- Übernahme: Der bisherige Beszel-Login kann als `ADMIN_EMAIL` weiterverwendet werden (Doku).

## 0.5.0 – 2026-11-25

### Neu
- **Bestehende Healthchecks/Beszel-Installation übernehmen** (Doku DE/EN): Sind `HC_API_KEY` und `HC_PING_KEY` gesetzt, ändert `healthchecks-init` nichts mehr (vorher wurden API-Key und Admin-Passwort neu gesetzt). Der App-Container ist zusätzlich als `status-app` erreichbar. e2e prüft beides.

## 0.4.1 – 2026-11-25

### Neu
- **Installer auf Englisch:** `install.sh` spricht Deutsch bei deutscher Server-Locale, sonst Englisch; `LANGUAGE=de|en` erzwingt eine Sprache.
- **Weitere NAS** (UGREEN, QNAP, TrueNAS SCALE, Unraid, OMV): Doku-Seite mit Wegen für Agent, Update-Berichte und Jobs – ausdrücklich ungetestet.
- **Englische Dokumentation** unter `/en/` mit Sprachumschalter; das englische README verlinkt dorthin.

### Geändert
- Doku: Zeitfenster-NAS über die Oberfläche statt `checks.yaml`, FAQ zu Chrome/macOS („Lokales Netzwerk“) und zum Server als eigenem Host, aktuelle Speicherangaben.

## 0.4.0 – 2026-11-25

### Neu
- **Englische Oberfläche:** Anmeldung und App auf Deutsch und Englisch; Sprache nach Browser, umstellbar unter System → Konto. Ein Test stellt sicher, dass jeder Text eine Übersetzung hat.
- **Sprache der Meldungen** (Morgenmeldung, Push, Mail, Signal, „Braucht Aufmerksamkeit“) unter System → Benachrichtigungen; Vorbelegung mit `LANGUAGE` in `.env`.

## 0.3.0 – 2026-11-25

### Neu
- **Host-Einstellungen in der Oberfläche:** „läuft dauerhaft“ (sonst Zeitfenster, z. B. NAS nachts) und Weblinks je Host; haben Vorrang vor `checks.yaml`. **Host entfernen** löscht ihn in Beszel samt Verlauf, Update-Berichten und Einstellungen.
- **API-Tokens** für eigene Skripte (System → API-Tokens): Rechte wie das Konto, nur einmal sichtbar, „zuletzt benutzt“, widerrufbar.
- **YAML-Export/-Import** (System → Konfiguration): Jobs inkl. Proxmox-Zuordnung und Host-Einstellungen im `checks.yaml`-Format; Import mit Vorschau, löscht nie.

## 0.2.4 – 2026-11-25

### Geändert
- `install.sh` zeigt, welche Images geladen werden, mit dem Docker-Fortschritt (statt still im Hintergrund).

## 0.2.3 – 2026-11-25

### Behoben
- Anmeldeseite zeigte nach der Einrichtung weiterhin die Felder „Einrichtungscode“ und „Name“ (CSS überstimmte `hidden`).

## 0.2.2 – 2026-11-25

### Geändert
- `install.sh` zeigt den Einrichtungscode nur noch, solange kein Konto existiert (beim Update erschien sonst der alte Code).
- `install.sh` nennt den Installationsordner (`QB_DIR`, Standard `~/quietboard`) und zeigt am Ende nummerierte nächste Schritte – inklusive „diesen Server selbst als Host anbinden“.

### Behoben
- Beszel-Agent als Binary: eigenes beschreibbares `/tmp` (`PrivateTmp`), damit die Health-Datei angelegt werden kann (vorher „read-only file system“ im Journal).

## 0.2.1 – 2026-11-25

### Behoben
- Listen auf schmalen Bildschirmen: Host- und Job-Namen werden nicht mehr abgeschnitten („docke…“). Bei Platzmangel werden zuerst die kleinen Schilder ausgeblendet, dann bricht die Zusatzinfo rechts um; nur sehr lange Titel werden gekürzt.

## 0.2.0 – 2026-11-25

### Neu
- **Jobs in der Oberfläche anlegen, bearbeiten und löschen** – mit Vorlagen (Backup-Skript, Cronjob, Zertifikat, Proxmox VE, Proxmox Backup Server, Software mit Ping-URL). Nach dem Anlegen und in jeder Job-Zeile steht eine fertig ausgefüllte Anleitung (hc-Befehl, Cron-Zeile, Ping-Adresse oder Proxmox-Webhook) mit Kopieren-Knöpfen. `checks.yaml` bleibt als Alternative.
- Proxmox-Webhooks treffen auch Jobs, die in der Oberfläche angelegt wurden.
- `QB_DATA_DIR=/pfad` beim Installieren: Daten in Ordnern statt Docker-Volumes; Doku „Daten in eigenen Ordnern“ inkl. Umzug bestehender Installationen.
- Knopf ↻ holt die Daten sofort neu; neue Hosts erscheinen direkt nach ihrem ersten Bericht.

### Behoben
- Übersicht zeigte „0/0 Hosts“, solange Hosts nicht in `checks.yaml` eingetragen waren – jetzt zählen alle Hosts (außer solchen mit Zeitfenster).
- „Kopieren“ funktionierte ohne HTTPS (Zugriff über `http://<IP>`) nicht.
- Prioritätswechsel stellt jetzt auch die Benachrichtigungswege in Healthchecks passend ein.

## 0.1.2 – 2026-11-25

### Geändert
- Name in der Oberfläche, in Meldungen und in der Doku: **QuietBoard** (technische Namen wie Image, Ordner und Volumes bleiben `quietboard`).
- Neues Repository mit frischer Historie; README auf Englisch und Deutsch neu gestaltet (Screenshots, Schnellstart, Diagramm), Logo in der Doku.

### Neu
- `AGENTS.md` mit Regeln für Mitwirkende und Coding-Agents; `make screenshots` erzeugt die README-Bilder aus dem Demo-Modus.

### Behoben
- `install.sh`: Der Hinweis „Host-Installer noch nicht bereit“ zeigte den Einrichtungscode statt des HTTP-Status.
- `generate-env.sh` brach auf macOS ohne Meldung ab (`hostname -I` fehlt dort).
- Release-Workflow: Image-Name für die SBOM wird aus dem Repository abgeleitet statt fest eingetragen.

## 0.1.1 – 2026-11-25

### Neu
- Dokumentation (MkDocs): Installation, Netzwerk (LAN, VPN, Tailscale/NetBird, Reverse Proxy, Cloudflare Tunnel), Update, Sicherung, Hosts, Proxmox, Synology, Jobs, Benachrichtigungen, Konten, Referenz, FAQ. README auf Englisch und Deutsch, CONTRIBUTING, SECURITY.
- Synology: Host-Installer erkennt DSM, installiert `hc` und `dsm-report`, behält einen vorhandenen Binary-Agent.
- „Host hinzufügen“ zeigt auch die Agent-Werte für manuelle Einrichtung (Docker-Stack, NAS, vorhandener Agent).
- `HC_EXTRA_HOSTS`: weitere Namen, unter denen Healthchecks erreichbar ist.

### Behoben
- Release: SBOM wurde wegen Großbuchstaben im Image-Namen nicht erzeugt.

## 0.1.0 – 2026-11-24

### Neu
- Selbsteinrichtung: Healthchecks (Admin, Projekt, Keys, Mail-Integration) und Beszel (Benutzer, Agent-Token) ohne Klicks in deren Oberflächen.
- Installation mit einem Befehl (`install.sh`), jeder Host mit einem Befehl (`/api/install/host.sh`); Beszel-Agent als Docker-Container oder Binary.
- Lokale Konten (Admin, Betrachter) mit Einrichtungscode beim ersten Start, Login-Sperre nach Fehlversuchen, Notfall-CLI (`python -m tools.cli`).
- Tab „System“: Konto, Host hinzufügen, Benachrichtigungen (Mail, Web Push, Signal) mit „Test senden“, Morgenmeldung, Benutzer, Zustand der Motoren.
- Mail als Kanal (SMTP aus `.env`), Checks in der Oberfläche pausieren und priorisieren.
- Releases für Code und Images; Version wählbar mit `QB_VERSION` (z. B. `v0.1.0`, `v0`, `latest`, `edge`).
- Beszel-Alarme werden automatisch eingerichtet: Webhook an die App, je Host Status (5 min), Disk > 90 %, RAM > 95 %. Ausfall → Push, Mail, Signal.

### Behoben
- Morgenmeldung nur noch im Zeitfenster nach der eingestellten Uhrzeit (kam nach einer Installation am Abend sofort).
- `hc ping` hing bei offener Standardeingabe; Text jetzt nur mit `-`.
- Installer funktioniert auch ohne `sudo` (root-only-Systeme) und bricht nicht mehr still ab.

### Sicherheit
- Beszel-Webhook nimmt nur noch Meldungen vom Beszel-Container oder mit Token an.
- Healthchecks `ALLOWED_HOSTS` aus den öffentlichen Adressen statt `*`.
