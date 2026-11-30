# Konten und Anmeldung

Kein Dienst ohne Login: QuietBoard zeigt ohne Anmeldung nichts an.

## Erster Start

Beim ersten Start gibt es noch kein Konto. Die App schreibt einen **Einrichtungscode** ins Log (`docker compose logs status | grep Einrichtungscode`). Wer ihn kennt, legt unter `http://<server>:8088` das erste Admin-Konto an:

```bash
docker compose logs status | grep Einrichtungscode
```

Der Code gilt, bis das erste Konto existiert; nach einem Neustart gibt es einen neuen.

## Rollen

| Rolle | Darf |
| --- | --- |
| **Admin** | alles: Hosts anbinden, Benutzer, Einstellungen, Checks pausieren, Morgenmeldung testen |
| **Betrachter** | alles sehen, eigenes Passwort ändern, Push auf eigenen Geräten |

**System → Benutzer** zeigt alle Konten mit Rolle und letzter Anmeldung. Ein Klick auf ein Konto öffnet es: Name und
Rolle ändern, **Passwort zurücksetzen** (erzeugt ein Einmal-Passwort, das nur in diesem Moment sichtbar ist; alle
Sitzungen des Kontos enden) oder löschen. Der letzte Admin bleibt geschützt.

**Neue Benutzer einladen:** *+ Benutzer hinzufügen* → Mail, optional Name, Rolle → *Einladen*. Mit eingerichtetem
Mailserver bekommt die Person eine Mail mit einem Link und wählt ihr Passwort selbst; ohne Mailserver zeigt QuietBoard
den Link zum Weitergeben. Der Link gilt einmal und 7 Tage; offene Einladungen stehen in der Liste und lassen sich neu
senden oder zurückziehen. Alternativ *Oder direkt mit Passwort anlegen*.

Passwörter: mindestens 10 Zeichen, gespeichert mit scrypt. Nach 10 Fehlversuchen von einer Adresse (bzw. 20 für ein Konto insgesamt) ist die Anmeldung für 15 Minuten gesperrt. Wer sein Passwort ändert, wird auf allen anderen Geräten abgemeldet. Sitzungen gelten 30 Tage.

In Healthchecks und Beszel meldest du dich mit derselben Mail und demselben Passwort an: Beim Anlegen des ersten Kontos richtet die App beide Logins gleich mit ein (sofern `HC_SECRET_KEY` und `BESZEL_ADMIN_PASSWORD` schon in `.env` stehen); sonst geht es später über System → Einrichtung. Den internen Superuser von Beszel (`BESZEL_ADMIN_PASSWORD` in `.env`) braucht nur die App. Bestehende Installationen nutzen weiter `ADMIN_EMAIL`/`ADMIN_PASSWORD` aus `.env`.

## Sprache

Die Oberfläche gibt es auf Deutsch und Englisch. Sie folgt der Sprache des Browsers; umstellen lässt sie sich unter **System → Konto → Sprache** (gilt für diesen Browser).

Meldungen, die der Server erzeugt – Morgenmeldung, Push, Mail, Signal und „Braucht Aufmerksamkeit“ –, haben eine eigene Einstellung: **System → Benachrichtigungen → Sprache der Meldungen** (Admins; Standard Deutsch, vorbelegbar mit `LANGUAGE=en` in `.env`).

## API-Tokens für eigene Skripte

Unter **System → API-Tokens** legt jeder Benutzer Tokens für eigene Skripte an (z. B. für Home Assistant oder ein Dashboard). Ein Token hat dieselben Rechte wie das Konto – ein Token eines Betrachters kann also nur lesen.

```bash
curl -H "Authorization: Bearer qb_…" http://<server>:8088/api/state
```

Der Token wird nur einmal angezeigt; gespeichert ist nur eine Prüfsumme. Die Liste zeigt, wann ein Token zuletzt benutzt wurde. *Widerrufen* sperrt ihn sofort. Admins sehen und widerrufen auch die Tokens anderer Benutzer. Wird ein Benutzer gelöscht, gelten seine Tokens nicht mehr.

Nicht zu verwechseln mit dem Zugangsschlüssel für Hosts (`INGEST_TOKEN`), mit dem Hosts ihre Berichte schicken.

## Passwort vergessen, Admin ausgesperrt

Die Notfall-CLI im Container hilft:

```bash
cd ~/quietboard
docker compose exec status python -m tools.cli users
docker compose exec status python -m tools.cli passwd du@example.org     # neues Passwort wird erzeugt
docker compose exec status python -m tools.cli role du@example.org admin
docker compose exec status python -m tools.cli add neu@example.org --role admin
```

## Cloudflare Access (optional)

Steht QuietBoard hinter Cloudflare Access, kann Access die Anmeldung übernehmen: `ACCESS_TEAM` (Team-Name) und `ACCESS_AUD` (Application Audience Tag) in `.env` setzen. Wer durch Access kommt, ist Admin. Lokale Konten funktionieren weiterhin.
