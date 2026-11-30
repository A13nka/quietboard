#!/bin/sh
# Start von Healthchecks unter QuietBoard. Die App legt diese Datei ins Volume healthchecks-setup; die compose.yaml
# startet sie im Healthchecks-Container (läuft dort als Benutzer hc, UID 999):
#   command: ["sh", "-c", "until [ -f /quietboard/start.sh ]; do sleep 2; done; exec sh /quietboard/start.sh"]
#
# 1. Prüft SECRET_KEY und ob /data beschreibbar ist – sonst klare Meldung im Log und warten (keine Neustart-Schleife).
# 2. Liegen Einrichtungsdaten der App bereit (/quietboard/setup.json, aus dem Einrichtungsassistenten): Datenbank
#    anlegen, Admin und Projekt mit den Keys der App einrichten (/quietboard/setup.py), Marke in /data setzen.
# 3. Mit Marke (eingerichtet) oder ADOPT-Marke (Keys der bestehenden Installation in .env): normal starten (run.sh).
#    Sonst warten, bis der Assistent die Einrichtung anstößt.
cd /opt/healthchecks || exit 1
SETUP=/quietboard
MARK=/data/.quietboard-eingerichtet
say() { echo "quietboard: $*"; }

if [ -z "${SECRET_KEY:-}" ]; then
  say "HC_SECRET_KEY fehlt in .env – erzeugen mit: openssl rand -hex 32, in .env eintragen, dann: docker compose up -d"
  exec sleep infinity
fi
if ! touch /data/.quietboard-schreibtest 2>/dev/null; then
  say "Datenordner /data ist für UID $(id -u) nicht beschreibbar. Eigener Pfad (HC_DATA)? Dann einmal:"
  say "  docker run --rm -v <pfad>:/d alpine:3.22 chown -R 999:999 /d"
  exec sleep infinity
fi
rm -f /data/.quietboard-schreibtest

tried=""
waiting=""
while :; do
  if [ -f "$SETUP/setup.json" ]; then
    now=$(stat -c %Y "$SETUP/setup.json" 2>/dev/null || echo 0)
    if [ "$now" != "$tried" ]; then
      tried=$now
      say "Einrichtung aus dem Assistenten"
      if ./manage.py migrate --no-input -v 0 && ./manage.py shell -v 0 < "$SETUP/setup.py"; then
        touch "$MARK"
      else
        say "Einrichtung fehlgeschlagen (siehe oben) – im Assistenten erneut versuchen"
      fi
    fi
  fi
  if [ -f "$MARK" ] || [ -f "$SETUP/adopt" ]; then
    break
  fi
  if [ -z "$waiting" ]; then
    say "warte auf die Einrichtung im Assistenten von QuietBoard (System → Einrichtung)"
    waiting=1
  fi
  sleep 3
done
exec ./run.sh
