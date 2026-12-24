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

Passwörter: mindestens 10 Zeichen, gespeichert mit scrypt. Nach 10 Fehlversuchen von einer Adresse ist die Anmeldung von dort für 15 Minuten gesperrt; nach 20 Fehlversuchen auf ein Konto (egal von wo) ist nur noch ein Versuch je 30 Sekunden möglich. Wer sein Passwort ändert, wird auf allen anderen Geräten abgemeldet. API-Tokens gelten weiter, außer man hakt beim Ändern „Auch alle API-Tokens dieses Kontos widerrufen“ an (beim Zurücksetzen durch einen Admin fragt die Oberfläche danach, in der CLI `passwd --revoke-tokens`). Sitzungen gelten 30 Tage.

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

## Zweiter Faktor

Heikle Aktionen bestätigst du mit einem zweiten Faktor: Updates auf Hosts auslösen
([Updates aus der App](hosts/remote-updates.md)) und Faktoren hinzufügen oder entfernen. Das gilt auch, wenn du dich
über Cloudflare Access anmeldest. Einrichten unter **System → Sicherheit**:

- **Passkey** (Face ID, Touch ID, Windows Hello, Sicherheitsschlüssel): am sichersten, nichts abzutippen. Geht nur
  über HTTPS, z. B. über Cloudflare oder einen Proxy mit Zertifikat. Gebunden ist der Passkey an die Adresse, unter
  der du ihn eingerichtet hast.
- **Authenticator-App** (z. B. 2FAS, Aegis, 1Password): 6-stelliger Code, geht auch ohne HTTPS. Jeder Code gilt nur
  einmal.

Richte am besten zwei ein, etwa einen Passkey auf dem Handy und die App als Reserve.

**Erster Faktor:** Dafür brauchst du einen Einrichtungscode, der auf Anforderung im Server-Log steht. Eine
übernommene Sitzung allein kann so keinen eigenen Faktor eintragen. Die App fragt ihn zuerst ab, danach kommt der
QR-Code oder der Passkey:

```bash
docker compose logs status | grep "zweiten Faktor" | tail -1
```

**Zweiter Passkey, z. B. ein Sicherheitsschlüssel:** Die App fragt in zwei Schritten. Zuerst bestätigst du mit einem
Faktor, den es **schon gibt** (der Dialog nennt ihn). Erst danach meldest du das neue Gerät an. Klappt das nicht gleich,
kannst du es 10 Minuten lang wiederholen. Ein Sicherheitsschlüssel (FIDO2) braucht eine PIN; sie wird mit dem Programm
des Herstellers oder im Browser festgelegt. Meldet sich stattdessen dein Passwortmanager, wähl dort „Gerät oder
Hardware-Schlüssel verwenden“.

Weitere Faktoren hinzufügen oder einen entfernen geht nur mit einem vorhandenen. Jede Änderung meldet QuietBoard
über deine Kanäle. Nach fünf Fehlversuchen ist die Bestätigung für 15 Minuten gesperrt.

**Alle Geräte verloren:** Faktoren im Container entfernen, danach wie beim ersten Mal neu einrichten:

```bash
docker compose exec status python -m app.mfa reset du@example.org
```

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
