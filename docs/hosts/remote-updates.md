# Updates aus der App

Ab v0.10 kannst du ausstehende Updates direkt in QuietBoard einspielen lassen: unter **Updates** beim Host auf
„Sicherheitsupdates einspielen“, „Alle Updates einspielen“ oder „Neu starten“ tippen und mit Passkey oder
Authenticator-App bestätigen.

## So funktioniert es

QuietBoard schickt **keine Befehle** an deine Hosts.

1. Du legst in der App eine Anforderung an. Bestätigt wird sie mit einem zweiten Faktor (siehe
   [Konten](../accounts.md#zweiter-faktor)).
2. Der Host fragt alle 5 Minuten mit seinem eigenen Melde-Token nach, ob für ihn etwas ansteht (`qb-remote.timer`).
3. Er führt nur eine von vier fest eingebauten Aktionen aus, und nur, wenn sie in seiner `/etc/hc.conf` freigegeben
   ist.
4. Solange er arbeitet, steht der Fortschritt oben unter **Updates** und in der Übersicht: erst wie viele Pakete
   geladen sind, dann wie weit die Installation ist und welches Paket gerade dran ist.
5. Das Ergebnis mit Protokoll erscheint unter **Updates**. Zusätzlich kommt eine Meldung über deine Kanäle.

Wird QuietBoard selbst übernommen, kann ein Angreifer höchstens Updates aus deinen eingetragenen Paketquellen
anstoßen, einen Neustart, wo du ihn erlaubt hast, und den Tausch der QuietBoard-Skripte gegen eine echte, signierte
Fassung. Eigenen Code ausführen oder Hosts freischalten kann er nicht.

| Aktion | Was der Host macht |
| --- | --- |
| Sicherheitsupdates | Er installiert genau die Pakete, die unter Updates als „Security“ stehen (`apt-get install --only-upgrade`). |
| Alle Updates | `apt-get dist-upgrade`. Docker-Pakete bleiben dabei unverändert, außer du erlaubst sie (siehe unten). Mailcow wird nie angefasst. |
| Neustart | Er meldet „fertig“ und startet eine Minute später neu. Nach dem Hochfahren schickt er gleich einen neuen Update-Bericht. Der Knopf erscheint, wenn der Host „Neustart nötig“ meldet (z. B. nach einem Kernel-Update). |
| Host-Skripte | Er ersetzt `hc`, `updates-report` und `qb-remote` durch die Fassung aus deinem QuietBoard, aber nur mit gültiger Signatur (siehe [unten](#host-skripte-aktualisieren)). |

Konfigurationsdateien bleiben, wie sie sind (bei Konflikten gilt die bisherige Fassung). Dienste startet
`needrestart` nicht automatisch neu.

Eine Anforderung, die der Host nicht innerhalb einer Stunde abholt, verfällt. Ein ausgeschalteter Host soll nicht
Tage später überraschend aktualisieren. Je Host ist höchstens eine Anforderung offen. Solange der Host sie noch nicht
gestartet hat, kannst du sie zurückziehen.

## Auf dem Host freigeben

Standardmäßig ist nichts freigegeben: Der Host fragt dann gar nicht erst nach. Freigeben musst du auf dem Host
selbst.

**Host ist mit v0.10 oder neuer angebunden** (als root oder mit sudo):

```bash
qb-remote --allow security
```

| Befehl | Wirkung |
| --- | --- |
| `qb-remote --allow security` | nur Sicherheitsupdates |
| `qb-remote --allow all` | alle Updates |
| `qb-remote --allow no` | Updates wieder abschalten |
| `qb-remote --reboot` / `--no-reboot` | Neustart aus der App erlauben oder nicht. Der Befehl selbst startet nichts neu. |
| `qb-remote --docker` / `--no-docker` | Docker-Pakete bei „Alle Updates“ mitnehmen oder nicht. Dabei starten alle Container neu. |
| `qb-remote --scripts` / `--no-scripts` | Host-Skripte aus der App aktualisieren oder nicht |
| `qb-remote --status` | zeigt, was erlaubt ist, und die letzten Läufe |

Alles lässt sich kombinieren, z. B. `qb-remote --allow all --reboot --docker`. Die App erfährt die Änderung sofort. Was
gerade gilt und die passenden Befehle zum Kopieren stehen dort unter **Hosts** (Host antippen) und **Updates** bei
„Rechte der App auf diesem Host“.

**Älterer Host:** den Befehl aus „Host hinzufügen“ auf dem Host noch einmal ausführen (siehe „Neuer Host“), oder mit dem
Paket wie beim Umstellen auf v0.9, als root:

```bash
bash upgrade-host.sh --apply --register --remote=security
```

| Option | Wirkung |
| --- | --- |
| `--remote=security` | nur Sicherheitsupdates |
| `--remote=all` | Sicherheitsupdates und alle Updates |
| `--remote=no` | wieder abschalten |
| `--remote-reboot` | zusätzlich Neustart erlauben |
| `--remote-scripts` | Host-Skripte künftig aus der App aktualisieren |
| `--remote-docker` | Docker-Pakete bei „alle Updates“ mitnehmen (startet alle Container neu) |

**Neuer Host:** Die Werte vor `bash` in den Befehl aus „Host hinzufügen“ setzen:
`… /api/install/host.sh | QB_REMOTE_UPDATE=security bash`

**Von Hand** in `/etc/hc.conf`, danach einmal `updates-report` ausführen, damit die App die Freigabe kennt:

```ini
QB_REMOTE_UPDATE=security   # no | security | all
QB_REMOTE_REBOOT=no         # no | yes
QB_REMOTE_DOCKER=no         # no | yes
QB_REMOTE_SCRIPTS=no        # no | yes
```

Fernupdates brauchen das **eigene Melde-Token** des Hosts (`qbh_…`, ab v0.9). Mit dem gemeinsamen Ingest-Token holt
der Host keine Anforderungen ab.

## Host-Skripte aktualisieren

Ab v0.10.2 meldet jeder Host die Version seiner QuietBoard-Skripte. Bringt dein Server neuere mit, steht der Host unter
**Updates → Host-Skripte**. Dort aktualisierst du ihn per Knopf, auch alle auf einmal mit einer Bestätigung. Agent,
apt-Hook und Sicherheitsupdates bleiben unberührt.

**Einmal von Hand:** Hosts mit älteren Skripten kennen die Aktion noch nicht. Den Befehl dafür zeigt die App beim Host an
(`upgrade-host.sh --apply --remote-scripts`). Auf neueren Hosts genügt `qb-remote --scripts`.

**Warum eine Signatur?** Die Skripte laufen als root. Deshalb vertraut der Host nicht dem Server, der sie ausliefert,
sondern der Signatur des QuietBoard-Projekts:

1. Er lädt die Liste der Skripte mit Version und Prüfsummen und prüft ihre Signatur mit dem öffentlichen Schlüssel in
   `/usr/local/share/quietboard/release-signers`. Der liegt seit der Einrichtung auf dem Host.
2. Er prüft jede Datei gegen ihre Prüfsumme. Eine ältere Version als die installierte lehnt er ab.
3. Er tauscht die Dateien aus und testet die neue Fassung. Schlägt der Test fehl, stellt er die alte wieder her.

Die vorige Fassung liegt danach in `/var/lib/quietboard-remote/scripts-alt/`. Eigene Änderungen an den Skripten gehen beim
Tausch verloren, wie bei `upgrade-host.sh`. Der Host braucht `ssh-keygen` (Paket `openssh-client`).

## Empfehlung

- **Proxmox VE und PBS:** nur `security`. Größere Updates lieber von Hand im Wartungsfenster.
- **Docker-Hosts:** `all` ohne `--docker`. Docker-Updates startet man besser bewusst. Läuft QuietBoard selbst auf dem Host,
  ist die App dabei kurz weg; das Ergebnis meldet der Host nach, sobald sie wieder da ist.
- **Neustart** nur dort erlauben, wo ein kurzer Ausfall nicht stört.

## Prüfen und Fehlersuche

```bash
qb-remote --status                      # Freigabe und letzte Läufe
systemctl list-timers qb-remote.timer   # wann der Host das nächste Mal fragt
tail -50 /var/log/quietboard-remote.log
```

| In der App | Bedeutung |
| --- | --- |
| nicht abgeholt | Der Host hat innerhalb einer Stunde nicht nachgefragt: ausgeschaltet, Timer aus, Freigabe `no` oder gemeinsames Token. |
| abgelehnt | Der Host erlaubt die Aktion nicht (mehr). Die App kennt die Freigabe aus dem letzten Update-Bericht. |
| fehlgeschlagen: Signatur ungültig | Die Skripte auf dem Server stammen nicht aus einem echten Release. Der Host hat nichts geändert. Prüfe, woher dein QuietBoard-Image kommt. |
| fehlgeschlagen | apt endete mit einem Fehler. Das Protokoll steht beim Eintrag unter Updates → Protokoll. |
