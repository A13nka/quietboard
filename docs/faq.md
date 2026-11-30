# FAQ und Fehlersuche

**Die App zeigt „Quelle gestört: healthchecks“ oder „beszel“.**
`docker compose ps` – laufen alle Dienste? `docker compose logs healthchecks status` zeigt die Einrichtung; den Stand jedes Schritts zeigt System → Einrichtung. Kurz nach einem Neustart ist die Meldung normal, sie verschwindet mit dem nächsten Abruf.

**Wo finde ich den Einrichtungscode?**
`docker compose logs status | grep Einrichtungscode`. Ist schon ein Konto angelegt, gibt es keinen Code mehr – dann [Notfall-CLI](accounts.md#passwort-vergessen-admin-ausgesperrt).

**Ein Host erscheint nicht.**
Auf dem Host: `systemctl status beszel-agent` bzw. `docker logs beszel-agent`. Erreicht er `BESZEL_PUBLIC_URL` (Port 8090)? Stimmt die Adresse (VPN, Firewall)? Nach einer Adressänderung den Installer-Befehl erneut ausführen. Und: Der QuietBoard-Server selbst erscheint erst, wenn der Host-Befehl auch auf ihm ausgeführt wurde.

**Chrome auf macOS zeigt `ERR_ADDRESS_UNREACHABLE` für die App.**
macOS verlangt für Apps, die Geräte im eigenen Netz erreichen, die Berechtigung „Lokales Netzwerk“: *Systemeinstellungen → Datenschutz & Sicherheit → Lokales Netzwerk → Google Chrome* einschalten, Chrome neu starten.

**Healthchecks antwortet mit „Bad Request (400)“.**
Die aufgerufene Adresse steht nicht in `HC_PUBLIC_URL`/`HC_PING_ENDPOINT`. Die Namen in `HC_ALLOWED_HOSTS` in `.env` ergänzen (oder `*`) – oder die Adressen anpassen – und `docker compose up -d`.

**Push-Mitteilungen lassen sich nicht aktivieren.**
Web Push braucht HTTPS. Auf dem iPhone zusätzlich die installierte App (Zum Home-Bildschirm) – im normalen Safari-Tab geht es nicht.

**Ich bekomme keine Mails.**
`SMTP_*` in `.env` gesetzt und `docker compose up -d`? Unter System → Benachrichtigungen „Test senden“; Fehler stehen in `docker compose logs status`.

**Wie viel Speicher braucht QuietBoard?**
Etwa 350 MB für den ganzen Stack, mit Signal etwa 530 MB. 1 GB RAM reicht, 2 GB sind bequem.

**Kann ich meine bestehenden Healthchecks/Beszel weiterverwenden?**
Ja – siehe [Bestehende Installation übernehmen](install/adopt.md). Checks, Verlauf, Hosts und Agents bleiben, auf den Hosts ändert sich nichts.

**Ist QuietBoard ein Ersatz für Uptime Kuma?**
Nein, eher eine Ergänzung: Uptime Kuma prüft Erreichbarkeit von Diensten. QuietBoard kümmert sich um Hosts, Jobs (Backups!) und Updates – und bündelt alles in einer ruhigen Meldung.
