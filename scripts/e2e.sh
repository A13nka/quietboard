#!/usr/bin/env bash
# End-to-End: frische Installation wie bei Nutzern – eigener Ordner mit compose.yaml und .env (zwei Secrets),
# docker compose up, dann der Einrichtungsassistent per API. Eigenes Compose-Projekt, eigene Volumes und Ports.
# Prüft u. a.:
#   1. Healthchecks wartet bis zur Einrichtung im Assistenten, danach Login mit Mail/Passwort des Kontos
#   2. Beszel richtet die App mit dem Superuser aus .env ein; persönlicher Login aus dem Assistenten
#   3. Checks aus checks.yaml per hc_sync, Beszel-Agent nur mit dem Universal-Token aus der App
#   4. ein zweiter Start ändert keine Zugänge; Keys in .env (Übernahme); fehlendes Secret wird gemeldet
# Läuft lokal (make e2e) und in der CI. Räumt am Ende alles ab.
set -euo pipefail
cd "$(dirname "$0")/.."
export COMPOSE_PROJECT_NAME=quietboard-e2e
STATUS_PORT=18088 HC_PORT=18000 BESZEL_PORT=18090 MAILPIT_PORT=18025
STATUS_IMAGE=${STATUS_IMAGE:-quietboard:e2e}
W=$(mktemp -d)
cp compose.yaml dev/compose.test.yaml "$W/"
mkdir -p "$W/config" && cp config/checks.example.yaml "$W/config/"
INGEST_TOKEN=$(openssl rand -hex 24)
cat > "$W/.env" <<EOF
HC_SECRET_KEY=$(openssl rand -hex 32)
BESZEL_ADMIN_PASSWORD=$(openssl rand -hex 16)
INGEST_TOKEN=$INGEST_TOKEN
STATUS_IMAGE=$STATUS_IMAGE
STATUS_PORT=$STATUS_PORT
HC_PORT=$HC_PORT
BESZEL_PORT=$BESZEL_PORT
MAILPIT_PORT=$MAILPIT_PORT
BIND_ADDR=127.0.0.1
HC_ALLOWED_HOSTS=healthchecks,localhost,127.0.0.1
TZ=UTC
POLL_SECONDS=5
CHECKS_FILE=/config/checks.example.yaml
EOF
C=(docker compose --project-directory "$W" -f "$W/compose.yaml" -f "$W/compose.test.yaml")
JAR=$(mktemp)
PW=e2e-admin-passwort-123
S="http://127.0.0.1:$STATUS_PORT"
AGENT=quietboard-e2e-agent

cleanup() {
  docker rm -f "$AGENT" >/dev/null 2>&1 || true
  "${C[@]}" down -v --remove-orphans >/dev/null 2>&1 || true
  rm -rf "$JAR" "$W"
}
trap cleanup EXIT
fail() { echo "FEHLER: $*" >&2; "${C[@]}" logs --tail 40 >&2 || true; exit 1; }
# Prüft den App-Zustand mit einem Python-Ausdruck über d (= /api/state); Exitcode 0, wenn wahr
state_ok() { curl -fsS -b "$JAR" "$S/api/state" | python3 -c "import json,sys; d=json.load(sys.stdin); sys.exit(0 if ($1) else 1)"; }
# Wie state_ok, aber über die Schritte des Assistenten: s = {id: schritt}
setup_ok() { curl -fsS -b "$JAR" "$S/api/setup" | python3 -c "import json,sys; s={x['id']: x for x in json.load(sys.stdin)['steps']}; sys.exit(0 if ($1) else 1)"; }
wait_until() { # <beschreibung> <sekunden> <befehl...>
  local what=$1 secs=$2; shift 2
  for _ in $(seq 1 "$secs"); do "$@" >/dev/null 2>&1 && { echo "ok   $what"; return 0; }; sleep 1; done
  fail "$what (nach ${secs}s)"
}
expect() { # <beschreibung> <befehl...>  – einmalige Prüfung
  local what=$1; shift
  if "$@" >/dev/null 2>&1; then echo "ok   $what"; else fail "$what"; fi
}
secrets_sum() {
  "${C[@]}" exec -T status sh -c 'cat /data/healthchecks.json /data/beszel.json /data/vapid.key' | sha256sum | cut -c1-16
}
hckey() { "${C[@]}" exec -T status python -c "import json; print(json.load(open('/data/healthchecks.json'))['$1'])"; }

[ "$STATUS_IMAGE" = "quietboard:e2e" ] && docker build -q -t quietboard:e2e . >/dev/null
"${C[@]}" up -d --quiet-pull >/dev/null 2>&1 || fail "docker compose up"

wait_until "App erreichbar"                90 curl -fsS -o /dev/null "$S/healthz"
wait_until "Beszel erreichbar"             90 curl -fsS -o /dev/null "http://127.0.0.1:$BESZEL_PORT/api/health"
wait_until "Healthchecks wartet auf die Einrichtung" 60 sh -c "${C[*]} logs healthchecks 2>&1 | grep -q 'warte auf die Einrichtung'"
expect "Healthchecks antwortet vor der Einrichtung noch nicht" sh -c "! curl -fsS -m 3 -o /dev/null http://127.0.0.1:$HC_PORT/api/v3/status/"
expect "Keine fehlenden Pflichtwerte" sh -c "curl -fsS $S/api/auth/state | python3 -c \"import json,sys; sys.exit(json.load(sys.stdin)['problems'] != [])\""
# shellcheck disable=SC2016  # $(stat) läuft im Container
expect "Push-Schlüssel von der App erzeugt (/data/vapid.key, nur für die App)" "${C[@]}" exec -T status sh -c 'test -s /data/vapid.key && test "$(stat -c %a /data/vapid.key)" = 600'

# Konten: ohne Anmeldung nichts sehen, Einrichtungscode aus dem Log, Admin anlegen
expect "Ohne Anmeldung: /api/state 401" test "$(curl -s -o /dev/null -w '%{http_code}' "$S/api/state")" = 401
expect "Ohne Anmeldung: Startseite leitet zur Einrichtung" sh -c "curl -s -o /dev/null -w '%{redirect_url}' $S/ | grep -q '/setup$'"
code=$("${C[@]}" logs status 2>&1 | grep -o 'Einrichtungscode: [A-Z0-9]\{4\}-[A-Z0-9]\{4\}' | tail -1 | cut -d' ' -f2)
expect "Einrichtungscode im Log" test -n "$code"
expect "Falscher Code abgelehnt" test "$(curl -s -o /dev/null -w '%{http_code}' -H 'Content-Type: application/json' -d '{"code":"AAAA-AAAA","email":"admin@example.org","password":"'"$PW"'"}' "$S/api/auth/setup")" = 400
expect "Admin-Konto mit Code angelegt" curl -fsS -c "$JAR" -H 'Content-Type: application/json' -d '{"code":"'"$code"'","email":"admin@example.org","password":"'"$PW"'"}' "$S/api/auth/setup"
expect "Mit Sitzung: /api/state 200" curl -fsS -o /dev/null -b "$JAR" "$S/api/state"
H=(-b "$JAR" -H "Origin: $S" -H 'Content-Type: application/json')

echo "== Einrichtungsassistent"
expect "Assistent: Grundlagen ok, Healthchecks lokal gefunden" setup_ok 's["basics"]["ok"] and s["healthchecks"]["found"]'
wait_until "Assistent: Beszel mit dem Superuser aus .env verbunden" 60 setup_ok 's["beszel"]["ok"]'
# Beim ersten Konto legt die App die Logins in Healthchecks und Beszel selbst an (Mail und Passwort des Kontos)
wait_until "Healthchecks beim ersten Konto automatisch eingerichtet" 150 setup_ok 's["healthchecks"]["ok"]'
expect "Einrichtungsdaten wieder entfernt" sh -c "! ${C[*]} exec -T status test -e /healthchecks-setup/setup.json"
# Anmelden wie im Browser (Formular mit CSRF-Token) – kein manage.py im Container: ein zweiter Django-Prozess
# sprengt dort das Speicherlimit (384 MB) und wird vom Kernel beendet.
hc_login() { # <mail> <passwort> → Exitcode 0, wenn Healthchecks nach der Anmeldung zu den Checks weiterleitet
  local jar to tok
  jar=$(mktemp)
  curl -fsS -c "$jar" -o /dev/null "http://127.0.0.1:$HC_PORT/accounts/login/" || { rm -f "$jar"; return 1; }
  tok=$(awk '/csrftoken/{print $7}' "$jar")
  to=$(curl -sS -b "$jar" -o /dev/null -w '%{redirect_url}' -H "Referer: http://127.0.0.1:$HC_PORT/accounts/login/" \
    --data-urlencode "csrfmiddlewaretoken=$tok" --data-urlencode action=login --data-urlencode "email=$1" \
    --data-urlencode "password=$2" "http://127.0.0.1:$HC_PORT/accounts/login/")
  rm -f "$jar"
  [[ $to == */projects/* ]]
}
expect "Login in Healthchecks mit Mail und Passwort des Kontos" hc_login admin@example.org "$PW"
if hc_login admin@example.org falsch-falsch-123; then fail "Healthchecks nimmt ein falsches Passwort an"; else echo "ok   Falsches Passwort in Healthchecks abgelehnt"; fi
wait_until "Beszel-Login beim ersten Konto automatisch angelegt" 60 setup_ok 's["beszel"].get("login") == "admin@example.org"'
expect "Login in Beszel mit Mail und Passwort des Kontos" curl -fsS -o /dev/null -X POST "http://127.0.0.1:$BESZEL_PORT/api/collections/users/auth-with-password" \
  -H 'Content-Type: application/json' -d '{"identity":"admin@example.org","password":"'"$PW"'"}'
expect "Knopf im Assistenten: falsches Passwort abgelehnt" test "$(curl -s -o /dev/null -w '%{http_code}' "${H[@]}" -d '{"mode":"local","password":"falsch-falsch-falsch"}' "$S/api/setup/beszel")" = 400
expect "Knopf im Assistenten: Beszel-Login erneut anlegen geht" curl -fsS -o /dev/null "${H[@]}" -d '{"mode":"local","password":"'"$PW"'"}' "$S/api/setup/beszel"
wait_until "Motoren ohne GUI eingerichtet" 90 state_ok 'not ({"healthchecks", "beszel"} & set(d["errors"]))'
code=$(curl -s -o /dev/null -w '%{http_code}' -H 'Host: evil.example' "http://127.0.0.1:$HC_PORT/api/v3/status/")
expect "Healthchecks lehnt fremde Host-Header ab ($code)" test "$code" = 400

expect "Healthchecks: 200 API-Aufrufe ohne Verbindungsfehler" "${C[@]}" exec -T status python -m tools.keepalive_test 200

# Checks aus der Beispielkonfiguration anlegen
"${C[@]}" exec -T status python -m tools.hc_sync >/dev/null || fail "hc_sync"
want=$(grep -c '^  - name:' config/checks.example.yaml)
wait_until "$want Checks in der App" 30 state_ok "len(d['checks']) == $want"

# Agent nur mit Token aus der App anmelden
agent=$(curl -fsS -b "$JAR" "$S/api/agent") || fail "/api/agent"
key=$(echo "$agent" | python3 -c 'import json,sys; print(json.load(sys.stdin)["key"])')
token=$(echo "$agent" | python3 -c 'import json,sys; print(json.load(sys.stdin)["token"])')
docker run -d --name "$AGENT" --hostname e2e-agent --network "${COMPOSE_PROJECT_NAME}_default" \
  -e KEY="$key" -e TOKEN="$token" -e HUB_URL=http://beszel:8090 -e LISTEN=45876 henrygd/beszel-agent:0.21.2 >/dev/null
wait_until "Agent per Token angemeldet und in der App sichtbar" 90 \
  state_ok 'any(h["name"] == "e2e-agent" and h["status"] == "up" for h in d["hosts"])'

# Update-Bericht eines Hosts einspielen und in der Ansicht wiederfinden
curl -fsS -o /dev/null -H "Authorization: Bearer $INGEST_TOKEN" -H 'Content-Type: application/json' \
  --data-binary '{"host":"e2e-host","kind":"apt","reboot":true,"items":[{"pkg":"openssl","from":"1","to":"2","security":true}]}' \
  "$S/api/ingest/updates"
expect "Update-Bericht sichtbar" state_ok 'any(h["host"] == "e2e-host" for h in d["host_updates"])'
code=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$S/api/ingest/updates")
expect "Ingest ohne Token abgelehnt ($code)" test "$code" = 401

# Host-Befehl aus der Oberfläche und Installer dahinter
cmd=$(curl -fsS -b "$JAR" "$S/api/hosts/install-command" | python3 -c 'import json,sys; print(json.load(sys.stdin)["command"])')
expect "Host-Befehl abrufbar und Installer dahinter gültig" sh -c "echo '$cmd' | grep -q '/api/install/host.sh | bash' && curl -fsS -H 'Authorization: Bearer $INGEST_TOKEN' $S/api/install/host.sh | bash -n"

# Check pausieren und Priorität ändern (über Healthchecks)
uuid=$(curl -fsS -b "$JAR" "$S/api/state" | python3 -c "import json,sys; print([c['uuid'] for c in json.load(sys.stdin)['checks'] if c['name']=='docker01/certbot'][0])")
expect "Check pausieren" curl -fsS -o /dev/null "${H[@]}" -X POST "$S/api/checks/$uuid/pause"
expect "Check ist pausiert" state_ok "any(c['uuid']=='$uuid' and c['status']=='paused' for c in d['checks'])"
expect "Priorität auf kritisch" curl -fsS -o /dev/null "${H[@]}" -d '{"prio":"kritisch"}' "$S/api/checks/$uuid/prio"
expect "Priorität übernommen" state_ok "any(c['uuid']=='$uuid' and c['prio']=='kritisch' for c in d['checks'])"
expect "Check fortsetzen" curl -fsS -o /dev/null "${H[@]}" -X POST "$S/api/checks/$uuid/resume"

echo "== Jobs in der Oberfläche: anlegen, Proxmox-Webhook, bearbeiten, löschen"
expect "Job anlegen (PVE-Backup)" curl -fsS -o /dev/null "${H[@]}" \
  -d '{"host":"pve","job":"backup","mode":"cron","schedule":"0 1 * * *","grace":"3h","prio":"kritisch","typ":"backup","src":"pve","ev":"vzdump"}' "$S/api/checks"
expect "Doppelter Job abgelehnt (409)" test "$(curl -s -o /dev/null -w '%{http_code}' "${H[@]}" -d '{"host":"pve","job":"backup","schedule":"0 1 * * *"}' "$S/api/checks")" = 409
expect "Ungültiger Cron abgelehnt (400)" test "$(curl -s -o /dev/null -w '%{http_code}' "${H[@]}" -d '{"host":"x","job":"y","schedule":"99 1 * * *"}' "$S/api/checks")" = 400
curl -fsS -o /dev/null -H "Authorization: Bearer $INGEST_TOKEN" -H 'Content-Type: application/json' \
  -d '{"severity":"info","title":"vzdump backup status: successful","message":"ok","fields":{"type":"vzdump"}}' "$S/api/ingest/pve?source=pve&host=pve"
wait_until "PVE-Webhook meldet den Job grün" 20 state_ok "any(c['name']=='pve/backup' and c['status']=='up' for c in d['checks'])"
juuid=$(curl -fsS -b "$JAR" "$S/api/state" | python3 -c "import json,sys; print([c['uuid'] for c in json.load(sys.stdin)['checks'] if c['name']=='pve/backup'][0])")
expect "Job bearbeiten (Intervall, info)" curl -fsS -o /dev/null "${H[@]}" -X PUT -d '{"mode":"period","period":"1d","grace":"2h","prio":"info","typ":"backup","src":"pve","ev":"vzdump"}' "$S/api/checks/$juuid"
expect "Änderung übernommen" sh -c "curl -fsS -b '$JAR' '$S/api/checks/$juuid' | grep -q '\"period\":\"1d\"'"
expect "Job löschen" curl -fsS -o /dev/null "${H[@]}" -X DELETE "$S/api/checks/$juuid"
expect "Job ist weg" state_ok "not any(c['name']=='pve/backup' for c in d['checks'])"

echo "== API-Token, YAML-Export/-Import, Host-Einstellungen"
tok=$(curl -fsS "${H[@]}" -d '{"name":"e2e"}' "$S/api/tokens" | python3 -c 'import json,sys; print(json.load(sys.stdin)["token"])')
expect "API-Token liest den Zustand" curl -fsS -o /dev/null -H "Authorization: Bearer $tok" "$S/api/state"
expect "Export enthält die Jobs aus checks.yaml" sh -c "curl -fsS -b '$JAR' '$S/api/config/export' | grep -q 'name: docker01/certbot'"
expect "Import per API-Token legt neuen Job an" sh -c "curl -fsS -H 'Authorization: Bearer $tok' -H 'Content-Type: application/json' \
  -d '{\"yaml\":\"checks:\\n  - name: e2e/import\\n    period: 1d\\n    grace: 1h\\n\",\"dry\":false}' '$S/api/config/import' | grep -q anlegen"
expect "Importierter Job sichtbar" state_ok "any(c['name']=='e2e/import' for c in d['checks'])"
expect "Host-Einstellung speichern" curl -fsS -o /dev/null "${H[@]}" -X PUT -d '{"always_on":false,"links":[{"label":"Web","url":"https://e2e.example.org"}]}' "$S/api/hosts/e2e-host/settings"
tid=$(curl -fsS -b "$JAR" "$S/api/tokens" | python3 -c 'import json,sys; print(json.load(sys.stdin)["tokens"][0]["id"])')
expect "API-Token widerrufen" curl -fsS -o /dev/null "${H[@]}" -X DELETE "$S/api/tokens/$tid"
expect "Widerrufener Token abgelehnt (401)" test "$(curl -s -o /dev/null -w '%{http_code}' -H "Authorization: Bearer $tok" "$S/api/state")" = 401

# Mail über Mailpit: Empfänger setzen, Test senden, Morgenmeldung
expect "Mail-Empfänger speichern" curl -fsS -o /dev/null "${H[@]}" -X PUT -d '{"mail_to":"ops@example.org","digest_time":"06:45"}' "$S/api/settings"
expect "Test-Mail senden" curl -fsS -o /dev/null "${H[@]}" -d '{"channel":"mail"}' "$S/api/notify/test"
expect "Morgenmeldung senden" curl -fsS -o /dev/null "${H[@]}" -X POST "$S/api/digest/test"
wait_until "Beide Mails bei ops@example.org angekommen" 45 sh -c "curl -fsS http://127.0.0.1:$MAILPIT_PORT/api/v1/messages | python3 -c \"import json,sys; m=json.load(sys.stdin)['messages']; sys.exit(not (len(m) >= 2 and all(x['To'][0]['Address']=='ops@example.org' for x in m)))\""

echo "== Mailserver, Einladungen, Cron, Pfad zum Skript (v0.9.6)"
mails() { curl -fsS "http://127.0.0.1:$MAILPIT_PORT/api/v1/messages" | python3 -c "import json,sys; m=json.load(sys.stdin)['messages']; sys.exit(not any(\"$1\" in x['Subject'] and \"$2\" in x['Snippet'] for x in m))"; }
expect "Mailserver aus .env: Oberfläche zeigt nur an" sh -c "curl -fsS -b '$JAR' '$S/api/smtp' | grep -q '\"source\":\"env\"'"
expect "Mailserver aus .env: Speichern in der Oberfläche abgelehnt (409)" test "$(curl -s -o /dev/null -w '%{http_code}' "${H[@]}" -X PUT -d '{"host":"smtp.example.org"}' "$S/api/smtp")" = 409
inv=$(curl -fsS "${H[@]}" -d '{"email":"gast@example.org","name":"Gast","role":"viewer","send":true}' "$S/api/invites")
expect "Einladung angelegt und per Mail verschickt" sh -c "echo '$inv' | grep -q '\"sent\":true'"
wait_until "Einladungsmail bei gast@example.org" 20 mails "Einladung zu QuietBoard" ""
itok=$(echo "$inv" | python3 -c 'import json,sys; print(json.load(sys.stdin)["link"].split("#",1)[1])')
GJAR=$(mktemp)
expect "Einladung annehmen: Passwort selbst wählen, angemeldet" curl -fsS -o /dev/null -c "$GJAR" -H "Origin: $S" -H 'Content-Type: application/json' -d '{"token":"'"$itok"'","password":"'"$PW"'"}' "$S/api/auth/invite"
expect "Eingeladener sieht den Zustand" curl -fsS -o /dev/null -b "$GJAR" "$S/api/state"
expect "Einladungslink gilt nur einmal (400)" test "$(curl -s -o /dev/null -w '%{http_code}' -H "Origin: $S" -H 'Content-Type: application/json' -d '{"token":"'"$itok"'","password":"'"$PW"'"}' "$S/api/auth/invite")" = 400
expect "Token der Einladung nicht im Log" sh -c "! ${C[*]} logs status 2>&1 | grep -q '$itok'"
rm -f "$GJAR"
expect "Cron mit Minute 61 abgelehnt (400)" test "$(curl -s -o /dev/null -w '%{http_code}' "${H[@]}" -d '{"host":"x","job":"y","schedule":"61 1 * * 1-5"}' "$S/api/checks")" = 400
expect "Job mit Pfad zum Skript anlegen" curl -fsS -o /dev/null "${H[@]}" -d '{"host":"e2e","job":"skript","schedule":"0 4 * * mon-fri","grace":"1h","script":"/usr/local/bin/backup.sh --full"}' "$S/api/checks"
expect "Pfad zum Skript steht am Job" state_ok "any(c['name']=='e2e/skript' and c['script']=='/usr/local/bin/backup.sh --full' for c in d['checks'])"
expect "Pfad mit ' abgelehnt (400)" test "$(curl -s -o /dev/null -w '%{http_code}' "${H[@]}" -d "{\"host\":\"e2e\",\"job\":\"q\",\"schedule\":\"0 4 * * *\",\"script\":\"/a'b\"}" "$S/api/checks")" = 400

echo "== Job-Alarme über QuietBoard: Lebenszeichen, Ausfall und Entwarnung per Mail"
expect "Neue Installation: Job-Alarme über QuietBoard" sh -c "curl -fsS -b '$JAR' '$S/api/settings' | grep -q '\"job_alerts\":\"app\"'"
wait_until "Lebenszeichen quietboard/app angelegt und grün" 30 sh -c "curl -fsS -b '$JAR' '$S/api/system' | python3 -c \"import json,sys; h=json.load(sys.stdin)['heartbeat']; sys.exit(not (h and h['status']=='up'))\""
expect "Lebenszeichen nicht unter den Jobs" state_ok "not any(c['name']=='quietboard/app' for c in d['checks'])"
expect "Job e2e/fail anlegen" curl -fsS -o /dev/null "${H[@]}" -d '{"host":"e2e","job":"fail","mode":"period","period":"1d","grace":"1h","prio":"normal"}' "$S/api/checks"
pk=$(hckey ping_key)
curl -fsS -o /dev/null --data-binary $'sichern …\nFatal: Ziel nicht erreichbar\n[hc] exit 3, 2s' "http://127.0.0.1:$HC_PORT/ping/$pk/e2e-fail/fail"
wait_until "Ausfall-Mail mit Exitcode und Logzeile" 30 mails "e2e/fail fehlgeschlagen" "Exitcode 3"
curl -fsS -o /dev/null "http://127.0.0.1:$HC_PORT/ping/$pk/e2e-fail"
wait_until "Entwarnungs-Mail" 30 mails "e2e/fail wieder OK" ""
expect "Export ohne Lebenszeichen" sh -c "! curl -fsS -b '$JAR' '$S/api/config/export' | grep -q 'quietboard/app'"

echo "== Updates aus der App: zweiter Faktor (Authenticator-App), Anforderung, Abruf mit Host-Token"
totp() { python3 -c "import base64,hmac,struct,sys,time;s=sys.argv[1];k=base64.b32decode(s+'='*(-len(s)%8));d=hmac.new(k,struct.pack('>Q',int(time.time()//30)+int(sys.argv[2])),'sha1').digest();o=d[-1]&15;print('%06d'%((struct.unpack('>I',d[o:o+4])[0]&0x7fffffff)%10**6))" "$1" "$2"; }
jget() { python3 -c "import json,sys; print(json.load(sys.stdin)$1)"; }
htok=$(curl -fsS -H "Authorization: Bearer $INGEST_TOKEN" -H 'Content-Type: application/json' -d '{"host":"e2e-host"}' "$S/api/install/register" | jget '["token"]')
HT=(-H "Authorization: Bearer $htok" -H 'Content-Type: application/json')
expect "Host meldet Freigabe (security)" curl -fsS -o /dev/null "${HT[@]}" \
  --data-binary '{"host":"e2e-host","kind":"apt","remote":{"update":"security","reboot":false},"items":[{"pkg":"openssl","from":"1","to":"2","security":true}]}' "$S/api/ingest/updates"
expect "Freigabe in der Ansicht" state_ok 'd["remote"]["e2e-host"]["perm"]["update"] == "security"'
expect "Ohne zweiten Faktor abgelehnt (400)" test "$(curl -s -o /dev/null -w '%{http_code}' "${H[@]}" -d '{"action":"security"}' "$S/api/hosts/e2e-host/remote")" = 400
expect "Einrichtungscode anfordern" curl -fsS -o /dev/null "${H[@]}" -X POST "$S/api/mfa/enroll-code"
ecode=$("${C[@]}" logs status 2>&1 | grep 'Einrichtungscode für den zweiten Faktor' | tail -1 | sed 's/.*): \([A-Z0-9-]*\) .*/\1/')
g=$(curl -fsS "${H[@]}" -d '{"code":"'"$ecode"'"}' "$S/api/mfa/confirm" | jget '["grant"]') || fail "Einrichtungscode bestätigen"
sec=$(curl -fsS "${H[@]}" -d '{"grant":"'"$g"'"}' "$S/api/mfa/totp/begin" | jget '["secret"]')
expect "Authenticator-App eingerichtet" curl -fsS -o /dev/null "${H[@]}" -d '{"code":"'"$(totp "$sec" 0)"'","name":"e2e"}' "$S/api/mfa/totp"
g=$(curl -fsS "${H[@]}" -d '{"totp":"'"$(totp "$sec" 1)"'"}' "$S/api/mfa/confirm" | jget '["grant"]') || fail "TOTP bestätigen"
expect "Alle Updates: vom Host nicht erlaubt (400)" test "$(curl -s -o /dev/null -w '%{http_code}' "${H[@]}" -d '{"action":"all","grant":"'"$g"'"}' "$S/api/hosts/e2e-host/remote")" = 400
expect "Gleicher Code nicht noch einmal" test "$(curl -s -o /dev/null -w '%{http_code}' "${H[@]}" -d '{"totp":"'"$(totp "$sec" 1)"'"}' "$S/api/mfa/confirm")" = 400
sleep 31   # nächster Zeitschritt, damit ein neuer Code gilt
g=$(curl -fsS "${H[@]}" -d '{"totp":"'"$(totp "$sec" 1)"'"}' "$S/api/mfa/confirm" | jget '["grant"]') || fail "TOTP bestätigen (2)"
jid=$(curl -fsS "${H[@]}" -d '{"action":"security","grant":"'"$g"'"}' "$S/api/hosts/e2e-host/remote" | jget '["id"]') || fail "Anforderung"
expect "Gemeinsames Token bekommt keine Anforderung (403)" test "$(curl -s -o /dev/null -w '%{http_code}' -H "Authorization: Bearer $INGEST_TOKEN" "$S/api/ingest/remote/next")" = 403
expect "Host holt die Anforderung ab" sh -c "curl -fsS -H 'Authorization: Bearer $htok' '$S/api/ingest/remote/next' | grep -q '$jid'"
expect "Host startet" curl -fsS -o /dev/null "${HT[@]}" -X POST "$S/api/ingest/remote/$jid/start"
expect "Host meldet Ergebnis" curl -fsS -o /dev/null "${HT[@]}" -d '{"status":"done","rc":0,"log":"Pakete: openssl"}' "$S/api/ingest/remote/$jid/result"
expect "Ergebnis in der Ansicht" state_ok 'd["remote"]["e2e-host"]["last"]["status"] == "done"'
expect "Protokoll mit Log für Admins" sh -c "curl -fsS -b '$JAR' '$S/api/remote' | grep -q 'Pakete: openssl'"
expect "Notfall-Befehl entfernt den Faktor" sh -c "${C[*]} exec -T status python -m app.mfa reset admin@example.org | grep -q '1 Faktor'"

# Betrachter: sieht alles, darf nichts verwalten
expect "Betrachter anlegen" curl -fsS -o /dev/null "${H[@]}" -d '{"email":"viewer@example.org","password":"'"$PW"'","role":"viewer"}' "$S/api/users"
VJAR=$(mktemp)
expect "Betrachter meldet sich an" curl -fsS -o /dev/null -c "$VJAR" -H 'Content-Type: application/json' -d '{"email":"viewer@example.org","password":"'"$PW"'"}' "$S/api/auth/login"
expect "Betrachter sieht den Zustand" curl -fsS -o /dev/null -b "$VJAR" "$S/api/state"
expect "Betrachter bekommt keinen Host-Befehl (403)" test "$(curl -s -o /dev/null -w '%{http_code}' -b "$VJAR" "$S/api/hosts/install-command")" = 403
expect "Betrachter darf keine Jobs anlegen (403)" test "$(curl -s -o /dev/null -w '%{http_code}' -b "$VJAR" -H "Origin: $S" -H 'Content-Type: application/json' -d '{"host":"a","job":"b","schedule":"0 1 * * *"}' "$S/api/checks")" = 403
expect "Fremde Seite darf nicht schreiben (403)" test "$(curl -s -o /dev/null -w '%{http_code}' -b "$JAR" -H 'Origin: https://evil.example' -H 'Content-Type: application/json' -X PUT -d '{}' "$S/api/settings")" = 403
rm -f "$VJAR"

# Zweiter Start: Zugänge bleiben gleich, alles läuft weiter
before=$(secrets_sum)
"${C[@]}" up -d --force-recreate >/dev/null 2>&1
wait_until "App nach Neustart erreichbar" 90 curl -fsS -o /dev/null "$S/healthz"
expect "Zweiter Start ändert keine Zugänge" test "$(secrets_sum)" = "$before"
wait_until "Healthchecks startet nach Neustart ohne Warten" 90 curl -fsS -o /dev/null "http://127.0.0.1:$HC_PORT/api/v3/status/"
wait_until "Nach Neustart beide Motoren verbunden" 60 state_ok 'not d["errors"] and d["checks"] and d["hosts"]'
expect "Sitzung übersteht den Neustart" curl -fsS -o /dev/null -b "$JAR" "$S/api/state"
expect "Notfall-CLI listet die Konten" sh -c "${C[*]} exec -T status python -m tools.cli users | grep -q viewer@example.org"

echo "== Übernahme: Keys in .env – die App richtet Healthchecks nicht neu ein"
key=$(hckey api_key)
ping=$(hckey ping_key)
printf 'HC_API_KEY=%s\nHC_PING_KEY=%s\n' "$key" "$ping" >> "$W/.env"
"${C[@]}" up -d >/dev/null 2>&1 || fail "up mit Keys in .env"
wait_until "App mit Keys aus .env erreichbar" 90 curl -fsS -o /dev/null "$S/healthz"
expect "Marke für die Übernahme gesetzt" "${C[@]}" exec -T status test -f /healthchecks-setup/adopt
wait_until "Assistent: Healthchecks über .env angebunden" 60 setup_ok 's["healthchecks"]["ok"] and s["healthchecks"]["mode"] == "env"'
expect "Einrichten im Assistenten dann abgelehnt (409)" test "$(curl -s -o /dev/null -w '%{http_code}' "${H[@]}" -d '{"mode":"local","password":"'"$PW"'"}' "$S/api/setup/healthchecks")" = 409

echo "== Push-Schlüssel aus .env geht vor (Übernahme)"
VAPID=$(openssl ecparam -name prime256v1 -genkey -noout -outform DER 2>/dev/null | tail -c +8 | head -c 32 | base64 | tr '+/' '-_' | tr -d '=\n')
pubkey() { curl -fsS -b "$JAR" "$S/api/push/key" | python3 -c "import json,sys; print(json.load(sys.stdin)['key'])"; }
own=$(pubkey)
echo "VAPID_PRIVATE_KEY=$VAPID" >> "$W/.env"
"${C[@]}" up -d status >/dev/null 2>&1 || fail "up mit VAPID_PRIVATE_KEY"
wait_until "App mit VAPID_PRIVATE_KEY erreichbar" 90 curl -fsS -o /dev/null "$S/healthz"
want=$("${C[@]}" exec -T status python -c "from app import push; print(push.Vapid('$VAPID', 'mailto:a@example.org').public_b64)")
expect "Öffentlicher Schlüssel kommt aus .env" test "$(pubkey)" = "$want"
expect "Vorher galt der von der App erzeugte Schlüssel" test "$own" != "$want"
expect "Erzeugter Schlüssel bleibt liegen" "${C[@]}" exec -T status test -s /data/vapid.key

echo "== Fehlendes Secret: App läuft weiter und sagt, was fehlt"
sed -i.bak '/^BESZEL_ADMIN_PASSWORD=/d' "$W/.env" && rm -f "$W/.env.bak"
"${C[@]}" up -d status >/dev/null 2>&1 || fail "up ohne BESZEL_ADMIN_PASSWORD"
wait_until "App läuft ohne BESZEL_ADMIN_PASSWORD" 90 curl -fsS -o /dev/null "$S/healthz"
expect "Log nennt das fehlende Secret und den Befehl" sh -c "${C[*]} logs status 2>&1 | grep 'BESZEL_ADMIN_PASSWORD fehlt in .env' | grep -q 'openssl rand'"
wait_until "Assistent zeigt das fehlende Secret" 30 setup_ok 'not s["basics"]["ok"] and any(p["key"] == "BESZEL_ADMIN_PASSWORD" for p in s["basics"]["problems"])'

docker stats --no-stream --format '{{.Name}}\t{{.MemUsage}}' | grep -E "quietboard-e2e" || true
echo "E2E bestanden"
