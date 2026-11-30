# Healthchecks einrichten – Daten aus dem Einrichtungsassistenten von QuietBoard.
# Läuft im Healthchecks-Container per `manage.py shell` (Django-Kontext), gestartet von start.sh, wenn die App
# /quietboard/setup.json bereitgelegt hat. Fließt nichts zurück: Alle Werte erzeugt die App selbst.
#
# setup.json: project (UUID), site_name, email, password_hash (Django-Format), api_key_hash (wie Healthchecks ihn
# speichert: 8 Zeichen + "." + HMAC-SHA256 mit SECRET_KEY), ping_key.
#
# Idempotent: Ein zweiter Lauf mit denselben Daten ändert nichts Sichtbares. Hat Healthchecks schon Projekte, die
# nicht von QuietBoard stammen (bestehende Installation), wird nichts angelegt – dann gehören die vorhandenen Keys
# als HC_API_KEY und HC_PING_KEY in .env (Doku: Bestehende Installation übernehmen).
import json
import sys
import uuid

from django.contrib.auth.models import User
from hc.accounts.models import Profile, Project

with open("/quietboard/setup.json", encoding="utf-8") as fh:
    d = json.load(fh)

email = d["email"].strip().lower()
code = uuid.UUID(d["project"])
project = Project.objects.filter(code=code).first()

if project is None and Project.objects.exists():
    print(
        "quietboard: Healthchecks hat schon Projekte, die nicht von QuietBoard eingerichtet wurden – nichts geändert.\n"
        "  Bestehende Installation übernehmen: API-Key (Schreibrecht) und Ping-Key des Projekts als HC_API_KEY und\n"
        "  HC_PING_KEY in .env eintragen, dann docker compose up -d. Neu anfangen: Volume healthchecks-data löschen.",
        file=sys.stderr,
    )
    sys.exit(1)

user = User.objects.filter(email=email).first()
if user is None:
    user = User(username=str(uuid.uuid4())[:30], email=email)
user.is_staff = True
user.is_superuser = True
user.is_active = True
user.password = d["password_hash"]  # fertiger Hash aus der App – das Passwort selbst kommt hier nie an
user.save()
Profile.objects.for_user(user)

if project is None:
    project = Project(code=code, owner=user, name=d.get("site_name") or "Homelab", badge_key=user.username)
project.owner = user
project.show_slugs = True
project.api_key = d["api_key_hash"]
project.ping_key = d["ping_key"]
project.save()
print(f"quietboard: Healthchecks eingerichtet – Projekt '{project.name}', Login {email}")
