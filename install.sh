#!/usr/bin/env bash
# QuietBoard – Installer (optional). Nötig ist er nicht: compose.yaml und env.example in einen Ordner legen,
# env.example nach .env kopieren, die drei Secrets eintragen, docker compose up -d. Der Installer macht dasselbe
# automatisch und erledigt zusätzlich, was ein Container nicht sehen kann:
#   - erzeugt die Secrets (HC_SECRET_KEY, BESZEL_ADMIN_PASSWORD, VAPID_PRIVATE_KEY),
#   - trägt die IP des Servers als Adresse für Hosts und Links in .env ein (HC_PUBLIC_URL, BESZEL_PUBLIC_URL …),
#   - warnt bei öffentlicher IP ohne BIND_ADDR,
#   - legt mit QB_DATA_DIR Datenordner mit den Rechten der Dienste an (Pfade in .env),
#   - übernimmt bei Installationen bis v0.9.4 die Healthchecks-Keys aus dem Volume bootstrap in .env,
#   - wartet, bis alles läuft, und zeigt Adressen, Einrichtungscode und Host-Befehl.
#
#   curl -fsSL https://github.com/A13nka/quietboard/releases/latest/download/install.sh | bash
#
# Erneut ausführen = aktualisieren (neue compose.yaml, pull, up). Vorhandene .env und Daten bleiben erhalten.
# Optional per Umgebung: QB_VERSION, PUBLIC_HOST, TZ, SITE_NAME, STATUS_IMAGE, BIND_ADDR, QB_DIR, QB_BASE_URL,
# QB_DATA_DIR (nur bei der Erstinstallation) sowie SMTP_* und weitere Einstellungen, die in .env übernommen werden.
set -euo pipefail
QB_DIR=${QB_DIR:-$HOME/quietboard}
QB_RELEASE=""   # make-dist trägt hier die Release-Version ein (vX.Y.Z)
# Liegt das Skript in einem Ordner mit den übrigen Dateien (Repo, Test-VM), werden diese genommen.
src=""
if [ -n "${BASH_SOURCE[0]:-}" ] && [ -f "$(dirname "${BASH_SOURCE[0]}")/compose.yaml" ]; then
  src=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
fi
# Image-Tag (QB_VERSION) und Stand der Dateien (ref) sind getrennt: v0, v0.6 oder latest gibt es nur als Image-Tag.
want=${QB_VERSION:-}
if [ -z "$want" ] && [ -f "$QB_DIR/.env" ]; then
  # Gleitende Tags (v0, v0.6, latest, edge) aus der vorhandenen .env behalten; eine feste Version wird aktualisiert.
  cur=$(grep -E '^QB_VERSION=' "$QB_DIR/.env" | tail -1 | cut -d= -f2- | sed 's/[[:space:]]*#.*//' || true)
  case $cur in v[0-9]*.*.*|"") ;; *) want=$cur ;; esac
fi
case $want in
  v[0-9]*.*.*) ref=$want ;;
  edge) ref=main ;;
  *) ref=$QB_RELEASE ;;
esac
if [ -z "$ref" ] && [ -z "${QB_BASE_URL:-}" ] && [ -z "$src" ]; then
  # neueste Release-Version: github.com/…/releases/latest leitet auf …/releases/tag/vX.Y.Z weiter
  ref=$(curl -fsSLI -o /dev/null -w '%{url_effective}' https://github.com/A13nka/quietboard/releases/latest 2>/dev/null \
    | sed -n 's#.*/releases/tag/\(v[0-9][^/]*\)$#\1#p' || true)
  [ -n "$ref" ] || { echo "QuietBoard: neueste Version nicht ermittelbar – mit QB_VERSION=vX.Y.Z erneut aufrufen" >&2; exit 1; }
fi
QB_VERSION=${want:-$ref}
export QB_VERSION
QB_BASE_URL=${QB_BASE_URL:-https://raw.githubusercontent.com/A13nka/quietboard/${ref:-main}}

# Sprache der Ausgabe: LANGUAGE=de|en, sonst nach der Server-Locale (de_* → Deutsch, sonst Englisch)
case "${LANGUAGE:-${LC_ALL:-${LANG:-}}}" in de*) QL=de ;; *) QL=en ;; esac
m() { if [ "$QL" = de ]; then printf '%s' "$1"; else printf '%s' "$2"; fi; }   # m "deutsch" "english"
die() { echo "QuietBoard: $*" >&2; exit 1; }
command -v docker >/dev/null || die "$(m "Docker fehlt – Anleitung" "Docker is missing – see"): https://docs.docker.com/engine/install/"
docker compose version >/dev/null 2>&1 || die "$(m "Docker Compose (Plugin) fehlt" "Docker Compose (plugin) is missing")"
command -v openssl >/dev/null || die "$(m "openssl fehlt" "openssl is missing") (apt-get install openssl)"
docker info >/dev/null 2>&1 || die "$(m "Kein Zugriff auf Docker – Benutzer in die Gruppe docker aufnehmen oder mit sudo ausführen" "No access to Docker – add your user to the docker group or run with sudo")"

echo "QuietBoard: $(m "installiere nach $QB_DIR (andere Stelle: QB_DIR=/pfad vor bash)" "installing to $QB_DIR (other location: QB_DIR=/path before bash)")"
mkdir -p "$QB_DIR/config" || die "$(m "Kann $QB_DIR nicht anlegen – Ordner mit Schreibrecht wählen" "Cannot create $QB_DIR – choose a writable folder"), QB_DIR=\$HOME/quietboard"
cd "$QB_DIR"
fetch() { # <datei> [ziel]
  local target=${2:-$1}
  if [ -n "$src" ] && [ "$src" != "$PWD" ]; then cp "$src/$1" "$target"
  elif [ -z "$src" ]; then curl -fsSL "$QB_BASE_URL/$1" -o "$target"; fi
}
fetch compose.yaml
fetch .env.example
[ -f config/checks.example.yaml ] || fetch config/checks.example.yaml config/checks.example.yaml
rm -f generate-env.sh   # aus älteren Versionen
proj=${COMPOSE_PROJECT_NAME:-quietboard}

# .env anlegen und Einstellungen aus der Umgebung übernehmen
( umask 077; [ -f .env ] || cp .env.example .env )
if [ -s .env ] && [ -n "$(tail -c1 .env)" ]; then echo >> .env; fi
setenv() { # <name> <wert>
  { grep -v "^$1=" .env || true; } > .env.tmp && echo "$1=$2" >> .env.tmp && cat .env.tmp > .env && rm -f .env.tmp
}
get() { grep -E "^$1=" .env | head -1 | cut -d= -f2- || true; }   # fehlender Eintrag = leer, kein Abbruch
fill() { [ -n "$(get "$1")" ] || setenv "$1" "$2"; }               # nur setzen, wo noch nichts steht
for v in TZ SITE_NAME STATUS_IMAGE ALLOW_NO_AUTH POLL_SECONDS DEMO BIND_ADDR SMTP_HOST SMTP_PORT SMTP_TLS SMTP_USER SMTP_FROM BESZEL_ALERT_DOWN_MIN QB_VERSION LANGUAGE; do
  if [ -n "${!v:-}" ]; then setenv "$v" "${!v}"; fi
done

# Pflicht-Secrets erzeugen (nur leere; vorhandene bleiben)
fill HC_SECRET_KEY "$(openssl rand -hex 32)"
[ -n "$(get ADMIN_PASSWORD)" ] || fill BESZEL_ADMIN_PASSWORD "$(openssl rand -base64 24 | tr -dc 'A-Za-z0-9' | head -c 24)"
# VAPID: privater EC-Schlüssel P-256, roh (32 Byte) als base64url. SEC1-DER beginnt mit 30 77 02 01 01 04 20, danach die 32 Byte.
vapid=$(openssl ecparam -name prime256v1 -genkey -noout -outform DER 2>/dev/null | tail -c +8 | head -c 32 | base64 | tr '+/' '-_' | tr -d '=\n')
[ "${#vapid}" = 43 ] && fill VAPID_PRIVATE_KEY "$vapid"

# Installationen bis v0.9.4: Die Healthchecks-Keys lagen im Volume bootstrap – einmal in .env übernehmen
if [ -z "$(get HC_API_KEY)" ] && docker volume inspect "${proj}_bootstrap" >/dev/null 2>&1; then
  keys=$(docker run --rm -v "${proj}_bootstrap:/b:ro" alpine:3.22 cat /b/healthchecks.json 2>/dev/null || true)
  api=$(printf '%s' "$keys" | sed -n 's/.*"api_key": *"\([^"]*\)".*/\1/p')
  ping=$(printf '%s' "$keys" | sed -n 's/.*"ping_key": *"\([^"]*\)".*/\1/p')
  if [ -n "$api" ] && [ -n "$ping" ]; then
    setenv HC_API_KEY "$api"; setenv HC_PING_KEY "$ping"
    echo "QuietBoard: $(m "Healthchecks-Keys der bisherigen Installation in .env übernommen" "Healthchecks keys of the existing installation moved to .env")"
  fi
fi

# Daten in eigenen Ordnern (nur bei der Erstinstallation): Ordner mit den Rechten der Dienste anlegen, Pfade in .env
if [ -n "${QB_DATA_DIR:-}" ] && [ ! -f compose.override.yaml ] && [ -z "$(get STATUS_DATA)" ]; then
  case $QB_DATA_DIR in /*) ;; *) die "$(m "QB_DATA_DIR muss ein absoluter Pfad sein" "QB_DATA_DIR must be an absolute path"), /srv/quietboard" ;; esac
  if docker volume inspect "${proj}_status-data" >/dev/null 2>&1; then
    die "$(m "Es gibt schon Docker-Volumes dieser Installation – Umzug in Ordner: siehe Doku, Daten in eigenen Ordnern" "Docker volumes of this installation already exist – moving to folders: see the docs, Data in your own folders")"
  fi
  # über einen Container, damit kein sudo nötig ist: App UID 10001, Healthchecks 999, Signal 1000, Beszel root
  docker run --rm -v "$QB_DATA_DIR:/d" alpine:3.22 sh -c \
    'mkdir -p /d/status /d/healthchecks /d/beszel /d/signal && chown 10001 /d/status && chown 999:999 /d/healthchecks && chown 1000:1000 /d/signal' \
    || die "$(m "Konnte $QB_DATA_DIR nicht anlegen" "Could not create $QB_DATA_DIR")"
  setenv STATUS_DATA "$QB_DATA_DIR/status"; setenv HC_DATA "$QB_DATA_DIR/healthchecks"
  setenv BESZEL_DATA "$QB_DATA_DIR/beszel"; setenv SIGNAL_DATA "$QB_DATA_DIR/signal"
  echo "QuietBoard: $(m "Daten liegen in $QB_DATA_DIR (Pfade in .env)" "data is stored in $QB_DATA_DIR (paths in .env)")"
fi

# Adressen, unter denen Hosts den Server erreichen: PUBLIC_HOST oder erste IP – nur, wo .env noch nichts hat
first_ip=$(hostname -I 2>/dev/null | awk '{print $1}' || true)
public=${PUBLIC_HOST:-$first_ip}
hcport=$(get HC_PORT); hcport=${hcport:-8000}
bzport=$(get BESZEL_PORT); bzport=${bzport:-8090}
if [ -n "$public" ]; then
  fill HC_PUBLIC_URL "http://$public:$hcport"; fill HC_PING_ENDPOINT "http://$public:$hcport/ping/"
  fill BESZEL_PUBLIC_URL "http://$public:$bzport"
  # Healthchecks nur unter bekannten Namen: der interne Name für die App, localhost, die Adresse(n) des Servers
  names="healthchecks,localhost,127.0.0.1,$public"
  [ -n "$first_ip" ] && [ "$first_ip" != "$public" ] && names="$names,$first_ip"
  fill HC_ALLOWED_HOSTS "$names"
fi
# Öffentliche Adresse ohne BIND_ADDR: Die Ports sind dann aus dem Internet erreichbar – Docker umgeht ufw/iptables-INPUT.
bind=$(get BIND_ADDR)
if [ -z "$bind" ] || [ "$bind" = 0.0.0.0 ]; then
  for ip in $(hostname -I 2>/dev/null || true); do
    case $ip in 10.*|192.168.*|127.*|172.1[6-9].*|172.2[0-9].*|172.3[01].*|100.6[4-9].*|100.[7-9][0-9].*|100.1[01][0-9].*|100.12[0-7].*|169.254.*|f[cd]*|fe80*|::1) continue ;; esac
    echo "QuietBoard: $(m "WARNUNG – öffentliche Adresse $ip und kein BIND_ADDR: Die Ports 8088/8000/8090 sind aus dem Internet erreichbar (Docker umgeht ufw). BIND_ADDR=<LAN/VPN-IP> in .env setzen oder Firewall-Regeln in DOCKER-USER – siehe Doku Netzwerk." "WARNING – public address $ip and no BIND_ADDR: ports 8088/8000/8090 are reachable from the internet (Docker bypasses ufw). Set BIND_ADDR=<LAN/VPN IP> in .env or add DOCKER-USER firewall rules – see the network docs.")" >&2
    break
  done
fi

# Images sichtbar laden (beim Update: neue Versionen); lokal gebaute Images (STATUS_IMAGE) dürfen fehlen
echo "QuietBoard: $(m "lade Images (erstes Mal ~1–3 Minuten):" "pulling images (first time ~1–3 minutes):")"
docker compose config --images 2>/dev/null | sort -u | sed 's/^/  - /'
docker compose pull --ignore-pull-failures || die "$(m "Images konnten nicht geladen werden – Internetverbindung prüfen" "Could not pull images – check the internet connection")"
echo "QuietBoard: $(m "starte Dienste …" "starting services …")"
uplog=$(mktemp)   # eigene Temp-Datei (ein fester Pfad in /tmp kann einem anderen Benutzer gehören)
docker compose up -d --remove-orphans >"$uplog" 2>&1 \
  || { tail -20 "$uplog" >&2; rm -f "$uplog"; die "docker compose up $(m "fehlgeschlagen" "failed")"; }
rm -f "$uplog"

port=$(get STATUS_PORT); port=${port:-8088}
for _ in $(seq 1 90); do
  curl -fs -o /dev/null "http://127.0.0.1:$port/healthz" && break
  sleep 2
done
curl -fsS -o /dev/null "http://127.0.0.1:$port/healthz" || die "$(m "App antwortet nicht" "App does not respond") – docker compose logs status"

host=${public:-localhost}
# Einrichtungscode nur zeigen, solange noch kein Konto existiert (beim Update steht im Log noch der alte)
if curl -fsS -m 5 "http://127.0.0.1:$port/api/auth/state" 2>/dev/null | grep -q '"setup_needed":true'; then
  code=$(docker compose logs status 2>/dev/null | grep -o 'Einrichtungscode: [A-Z0-9]\{4\}-[A-Z0-9]\{4\}' | tail -1 | cut -d' ' -f2 || true)
  if [ "$QL" = de ]; then
    next="  1. http://$host:$port öffnen und das Admin-Konto anlegen${code:+ – Einrichtungscode: $code}
  2. Der Einrichtungsassistent (System → Einrichtung) richtet Healthchecks und Beszel ein
     und zeigt den Befehl, mit dem du jeden Host anbindest – auch diesen Server."
  else
    next="  1. Open http://$host:$port and create the admin account${code:+ – setup code: $code}
  2. The setup assistant (System → Setup) sets up Healthchecks and Beszel
     and shows the command to connect every host – including this server."
  fi
else
  next="  $(m "Anmelden unter http://$host:$port – Hosts: System → Host hinzufügen" "Sign in at http://$host:$port – hosts: System → Add host")"
fi
cat <<EOF

QuietBoard $(m "läuft – installiert in" "is running – installed in") $QB_DIR
  App           http://$host:$port
  Healthchecks  $(u=$(get HC_PUBLIC_URL); echo "${u:-http://$host:$hcport}")
  Beszel        $(u=$(get BESZEL_PUBLIC_URL); echo "${u:-http://$host:$bzport}")

$(m "Nächste Schritte:" "Next steps:")
$next

EOF
