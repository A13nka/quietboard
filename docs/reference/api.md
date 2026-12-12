# Referenz: API

Alle Funktionen der Oberfläche laufen über diese API. Basis: `http://<server>:8088`.

## Anmeldung

| Art | Für | Wie |
| --- | --- | --- |
| Sitzung | Browser, eigene Skripte | `POST /api/auth/login` `{"email","password"}` → Cookie `qb_session`. Schreibende Aufrufe brauchen einen passenden `Origin`-Header. |
| API-Token | eigene Skripte | `Authorization: Bearer qb_…` – angelegt unter System → API-Tokens, Rechte wie das Konto, kein `Origin` nötig |
| Ingest-Token | Hosts, Webhooks | `Authorization: Bearer <INGEST_TOKEN>` (alternativ `X-Token` oder `?token=`) |

## Für Hosts und Webhooks (Ingest-Token)

| Methode, Pfad | Body | Zweck |
| --- | --- | --- |
| `POST /api/ingest/updates` | `{"host","kind":"apt\|dsm\|docker\|…","items":[{"pkg","from","to","security"}],"reboot":bool}` | Update-Bericht eines Hosts (leere Liste = keine Updates) |
| `POST /api/ingest/notify` | `{"title","message","prio":"kritisch\|normal\|info","source"}` oder nur `{"message"}` | generische Meldung; ohne `prio` entscheiden Fehlerwörter |
| `POST /api/ingest/pve?source=pve\|pbs&host=<name>` | PVE/PBS-Webhook | Ereignis → passender Check oder Meldung |
| `POST /api/ingest/beszel` | Beszel-Webhook | nur vom Beszel-Container oder mit Token |
| `GET /api/install/host.sh` | – | fertig ausgefüllter Host-Installer |
| `GET /api/ingest/remote/next` | – | nur Host-Token: nächste Update-Anforderung für diesen Host (`204` = nichts) |
| `GET /api/ingest/remote/scripts/{name}` | – | nur Host-Token: signierte Host-Skripte |
| `POST /api/ingest/remote/{id}/start` · `…/result` | `{"status":"done\|failed\|refused","rc","log","note"}` | nur Host-Token des eigenen Hosts: Start und Ergebnis |
| `POST /api/ingest/remote/{id}/progress` | `{"phase":"download\|install","pct":0–100,"item"}` | host token of the own host only: progress for display |

## Für angemeldete Benutzer

| Methode, Pfad | Rolle | Zweck |
| --- | --- | --- |
| `GET /api/state` | alle | Gesamtzustand: Zusammenfassung, Aufmerksamkeit, Checks, Hosts, Updates, Meldungen (`?fresh=1`: vorher neu abfragen, höchstens alle 10 s) |
| `GET /api/check/{uuid}/log` | alle | letzter Lauf eines Checks mit Log |
| `GET /api/settings` · `PUT /api/settings` | alle · Admin | `mail_to`, `digest_time`, `language` (`de`/`en`) |
| `POST /api/notify/test` | Admin (Push: alle) | `{"channel":"mail\|push\|signal"}` |
| `POST /api/digest/test` | Admin | Morgenmeldung jetzt senden |
| `POST /api/checks` | Admin | Job anlegen: `{"host","job","mode":"cron\|period","schedule"\|"period","grace","prio","typ","src":"hc\|url\|pve\|pbs","ev","job_id","ds","desc"}` |
| `GET` · `PUT` · `DELETE /api/checks/{uuid}` | Admin | Job lesen (Formularwerte) · ändern · löschen |
| `GET /api/config/export` | Admin | Jobs und Host-Einstellungen als YAML (`checks.yaml`-Format) |
| `POST /api/config/import` | Admin | `{"yaml": "...", "dry": true}` – Vorschau bzw. anlegen/aktualisieren, löscht nie |
| `PUT /api/hosts/{name}/settings` · `DELETE /api/hosts/{name}` | Admin | `{"always_on": bool, "links": [{"label","url"}]}` · Host entfernen (Beszel, Updates, Einstellungen); `?id=` wählt den Eintrag, wenn der Name in Beszel mehrfach steht (sonst 409) |
| `GET/POST /api/tokens` · `DELETE /api/tokens/{id}` | alle | eigene API-Tokens (Admins sehen alle) |
| `GET /api/jobs/help` | Admin | Ping-Adresse, Webhook-Adresse, Token, bekannte Hosts (für Anleitungen) |
| `POST /api/checks/{uuid}/pause\|resume` | Admin | Check pausieren/fortsetzen |
| `POST /api/checks/{uuid}/prio` | Admin | `{"prio":"kritisch\|normal\|info"}` |
| `GET /api/hosts/install-command` · `GET /api/agent` | Admin | Host-Befehl · Agent-Werte (KEY, TOKEN, HUB_URL) |
| `GET/POST /api/users` · `PATCH/DELETE /api/users/{id}` | Admin | Benutzer verwalten |
| `GET /api/system` | alle | Version, Zustand der Motoren |
| `GET /api/mfa` · `POST /api/mfa/enroll-code` | alle (nicht per API-Token) | eigene Faktoren · Einrichtungscode für den ersten Faktor ins Log |
| `POST /api/mfa/challenge` · `POST /api/mfa/confirm` | alle (nicht per API-Token) | Bestätigen: `{"passkey": …}`, `{"totp":"123456"}` oder `{"code":"ABCD-EFGH"}` → `{"grant"}` (gilt 2 min für genau eine Aktion) |
| `POST /api/mfa/passkey/options` · `POST /api/mfa/passkey` · `POST /api/mfa/totp/begin` · `POST /api/mfa/totp` · `POST /api/mfa/{id}/delete` | alle (nicht per API-Token) | Faktoren verwalten, jeweils mit `grant` (bei TOTP schon bei `begin`, beim Passkey schon bei `options`, oder erst beim Abschluss). `options` mit `grant` liefert ein neues `grant` zurück: gilt 10 min und nur zum Anlegen eines Passkeys |
| `POST /api/hosts/{name}/remote` | Admin (nicht per API-Token) | `{"action":"security\|all\|reboot\|scripts","grant"}` – Update-Anforderung |
| `POST /api/remote/scripts` | Admin (nicht per API-Token) | `{"grant"}` – Host-Skripte auf allen freigegebenen Hosts mit alter Fassung aktualisieren |
| `GET /api/remote` · `GET /api/remote/{id}` · `POST /api/remote/{id}/cancel` | alle (Protokoll nur Admin) · Admin · Admin | Anforderungen und Protokoll · zurückziehen |
| `POST /api/auth/password` · `POST /api/auth/logout` | alle | eigenes Passwort · abmelden |
| `GET /healthz` | ohne Anmeldung | 200, solange die App Daten abruft (für externe Wächter) |

## Beispiel: Meldung aus einem Skript

```bash
curl -fsS -H "Authorization: Bearer $INGEST_TOKEN" -H 'Content-Type: application/json' \
  -d '{"title":"Backup fehlgeschlagen","message":"rc=2","prio":"kritisch","source":"nas"}' \
  http://<server>:8088/api/ingest/notify
```
