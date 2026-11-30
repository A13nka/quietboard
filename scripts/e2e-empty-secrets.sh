#!/usr/bin/env bash
# End-to-End ohne Secrets: leere .env → Seite für das erste Konto nennt, was fehlt → Konto → der Assistent zeigt fertige
# Zeilen → in .env übernehmen → docker compose up -d → Beszel (erster Start ohne Passwort: Ersteinrichtung über die App)
# und Healthchecks einrichten. Läuft lokal (make e2e-empty) und in der CI. Räumt am Ende alles ab.
set -euo pipefail
cd "$(dirname "$0")/.."
REPO=$PWD
STATUS_IMAGE=${STATUS_IMAGE:-quietboard:e2e}
[ "$STATUS_IMAGE" = "quietboard:e2e" ] && docker build -q -t quietboard:e2e . >/dev/null
W=$(mktemp -d)
export COMPOSE_PROJECT_NAME=qb-empty
C=(docker compose --project-directory "$W")
S=http://127.0.0.1:28288
JAR=$W/jar
PW=leere-secrets-passwort
ok() { echo "ok   $*"; }
fail() { echo "FEHLER: $*"; "${C[@]}" logs --tail 20 2>&1 | tail -30; exit 1; }
cleanup() { "${C[@]}" down -v >/dev/null 2>&1 || true; rm -rf "$W"; }
trap cleanup EXIT
cp "$REPO/compose.yaml" "$REPO/.env.example" "$W/"
cp "$W/.env.example" "$W/.env"
printf 'STATUS_IMAGE=%s\nSTATUS_PORT=28288\nHC_PORT=28200\nBESZEL_PORT=28290\nBIND_ADDR=127.0.0.1\n' "$STATUS_IMAGE" >> "$W/.env"
"${C[@]}" up -d --quiet-pull >/dev/null 2>&1 || fail "up"
for _ in $(seq 1 60); do curl -fs -o /dev/null $S/healthz && break; sleep 2; done
n=$(curl -fsS $S/api/auth/state | python3 -c 'import json,sys; print(len(json.load(sys.stdin)["problems"]))')
if [ "$n" = 2 ]; then ok "Seite für das erste Konto nennt 2 fehlende Secrets (Push-Schlüssel erzeugt die App)"; else fail "problems=$n"; fi
code=$("${C[@]}" logs status 2>&1 | grep -o 'Einrichtungscode: [A-Z0-9]\{4\}-[A-Z0-9]\{4\}' | tail -1 | cut -d' ' -f2)
curl -fsS -o /dev/null -c "$JAR" -H 'Content-Type: application/json' -d '{"code":"'"$code"'","email":"admin@example.org","password":"'"$PW"'"}' $S/api/auth/setup || fail "Konto angelegt"
ok "Konto angelegt"
lines=$(curl -fsS -b "$JAR" $S/api/setup | python3 -c 'import json,sys; s={x["id"]: x for x in json.load(sys.stdin)["steps"]}; print("\n".join(p["line"] for p in s["basics"]["problems"] if p.get("line")))')
if [ "$(echo "$lines" | wc -l | tr -d ' ')" = 2 ]; then ok "Assistent zeigt 2 fertige Zeilen"; else fail "Zeilen: $lines"; fi
# wie ein Nutzer: leere Einträge in .env durch die Zeilen ersetzen
while IFS= read -r l; do k=${l%%=*}; grep -v "^$k=$" "$W/.env" > "$W/.env.tmp"; echo "$l" >> "$W/.env.tmp"; mv "$W/.env.tmp" "$W/.env"; done <<< "$lines"
"${C[@]}" up -d >/dev/null 2>&1 || fail "up nach dem Eintragen"
for _ in $(seq 1 60); do curl -fs -o /dev/null $S/healthz && break; sleep 2; done
curl -fsS -o /dev/null -b "$JAR" $S/api/state || fail "Sitzung übersteht den Neustart"
ok "Sitzung übersteht den Neustart"
st() { curl -fsS -b "$JAR" $S/api/setup | python3 -c "import json,sys; s={x['id']: x for x in json.load(sys.stdin)['steps']}; sys.exit(0 if ($1) else 1)"; }
for _ in $(seq 1 60); do st 's["basics"]["ok"] and s["beszel"]["ok"]' && break; sleep 2; done
if st 's["basics"]["ok"]'; then ok "Grundlagen jetzt ok"; else fail "Grundlagen"; fi
if st 's["beszel"]["ok"]'; then ok "Beszel verbunden (Ersteinrichtung über die App, da beim ersten Start ohne Passwort)"; else fail "Beszel: $(curl -fsS -b "$JAR" $S/api/setup)"; fi
curl -fsS -o /dev/null -b "$JAR" -H "Origin: $S" -H 'Content-Type: application/json' -d '{"mode":"local","password":"'"$PW"'"}' $S/api/setup/healthchecks || fail "Healthchecks einrichten angestoßen"
ok "Healthchecks einrichten angestoßen"
for _ in $(seq 1 90); do st 's["healthchecks"]["ok"]' && break; sleep 2; done
if st 's["healthchecks"]["ok"]'; then ok "Healthchecks eingerichtet"; else fail "Healthchecks"; fi
curl -fsS -o /dev/null -b "$JAR" -H "Origin: $S" -H 'Content-Type: application/json' -d '{"mode":"local","password":"'"$PW"'"}' $S/api/setup/beszel || fail "eigener Beszel-Login"
ok "eigener Beszel-Login"
curl -fsS -o /dev/null -X POST http://127.0.0.1:28290/api/collections/users/auth-with-password -H 'Content-Type: application/json' -d '{"identity":"admin@example.org","password":"'"$PW"'"}' || fail "Login in Beszel mit Konto-Daten"
ok "Login in Beszel mit Konto-Daten"
echo "E2E OHNE SECRETS BESTANDEN"
