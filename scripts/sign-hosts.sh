#!/usr/bin/env bash
# Signiert die Host-Skripte, damit Hosts sie über die App aktualisieren können (nur der Maintainer, eigener Rechner).
#   scripts/sign-hosts.sh --new-key          einmalig: Schlüssel anlegen (Passphrase vergeben!) und öffentlichen Teil eintragen
#   scripts/sign-hosts.sh 0.10.2             Manifest für diese Version schreiben und signieren (make sign-hosts VERSION=…)
#   scripts/sign-hosts.sh --check            passen Manifest, Dateien und Signatur zusammen? (release.sh ruft das auf)
# Nötig nur, wenn sich eine der Dateien unten geändert hat. Schlüssel: $QB_SIGN_KEY oder ~/.config/quietboard/host-signing-key
# Der private Schlüssel gehört nicht ins Repo und nicht zu GitHub; eine Kopie in den Passwortmanager.
set -euo pipefail
cd "$(dirname "$0")/../hosts"
KEY=${QB_SIGN_KEY:-$HOME/.config/quietboard/host-signing-key}
FILES=(hc qb-remote qb-remote.service qb-remote.timer release-signers updates-report)
NS=quietboard-hosts
sha() { if command -v sha256sum >/dev/null; then sha256sum "$@"; else shasum -a 256 "$@"; fi; }
check() {
  [ -s scripts.manifest ] && [ -s scripts.manifest.sig ] || { echo "Host-Skripte sind nicht signiert: make sign-hosts VERSION=X.Y.Z" >&2; return 1; }
  [ "$(grep -E '^[0-9a-f]{64}  ' scripts.manifest)" = "$(sha "${FILES[@]}")" ] \
    || { echo "Host-Skripte sind seit der letzten Signatur geändert: make sign-hosts VERSION=X.Y.Z" >&2; return 1; }
  ssh-keygen -Y verify -f release-signers -I $NS -n $NS -s scripts.manifest.sig < scripts.manifest >/dev/null 2>&1 \
    || { echo "Signatur der Host-Skripte ungültig" >&2; return 1; }
  echo "Host-Skripte: $(sed -n 's/^version //p' scripts.manifest), Signatur gültig"
}
PP=""
ask() { # <frage> – Passphrase in $PP lesen, je Zeichen ein Sternchen (ssh-keygen selbst zeigt beim Tippen gar nichts)
  local c tty; PP=""
  # Echo durchgehend aus, schon vor der Frage: Sonst wäre schnell eingefügter Text zwischen zwei Zeichen sichtbar
  tty=$(stty -g 2>/dev/null) || { echo "Bitte in einem Terminal ausführen" >&2; exit 1; }
  # shellcheck disable=SC2064  # jetzt auswerten
  trap "stty '$tty'" EXIT
  stty -echo
  printf '%s: ' "$1"
  while IFS= read -rsn1 c; do
    case $c in
      "") break ;;
      $'\177' | $'\b') [ -z "$PP" ] || { PP=${PP%?}; printf '\b \b'; } ;;
      *) PP+=$c; printf '*' ;;
    esac
  done
  stty "$tty"; trap - EXIT
  echo
}
keygen() { # ssh-keygen mit $PP: über SSH_ASKPASS, damit die Passphrase nicht in der Prozessliste steht
  local h rc=0; h=$(mktemp -d)
  # shellcheck disable=SC2016  # $QB_PP wertet das Hilfsskript aus
  printf '#!/bin/sh\nprintf "%%s\\n" "$QB_PP"\n' > "$h/ask"; chmod 700 "$h/ask"
  QB_PP=$PP SSH_ASKPASS=$h/ask SSH_ASKPASS_REQUIRE=force DISPLAY=${DISPLAY:-:0} ssh-keygen "$@" || rc=$?
  rm -rf "$h"; return "$rc"
}
case ${1:-} in
  --check) check ;;
  --new-key)
    [ ! -e "$KEY" ] || { echo "$KEY gibt es schon" >&2; exit 1; }
    mkdir -p "$(dirname "$KEY")"; chmod 700 "$(dirname "$KEY")"
    echo "Denk dir eine Passphrase aus (mindestens 8 Zeichen). Ohne sie wäre die Schlüsseldatei allein der Zugang zu allen"
    echo "freigegebenen Hosts. Beim Tippen erscheint je Zeichen ein Sternchen."
    for try in 1 2 3 4 5; do
      ask "Neue Passphrase"; first=$PP
      if [ ${#first} -lt 8 ]; then echo "Zu kurz (${#first} Zeichen) – bitte noch einmal."; first=""; continue; fi
      ask "Noch einmal dieselbe"
      [ "$PP" != "$first" ] || break
      echo "Die beiden Eingaben sind verschieden – bitte noch einmal."; first=""
    done
    [ -n "$first" ] || { echo "Abgebrochen nach $try Versuchen, nichts angelegt." >&2; exit 1; }
    keygen -q -t ed25519 -C "QuietBoard Host-Skripte" -f "$KEY" </dev/null
    if ssh-keygen -y -P "" -f "$KEY" >/dev/null 2>&1; then
      rm -f "$KEY" "$KEY.pub"; echo "Schlüssel ohne Passphrase – nichts angelegt." >&2; exit 1
    fi
    {
      echo "# Öffentliche Schlüssel, mit denen Hosts signierte QuietBoard-Skripte prüfen (docs/hosts/remote-updates.md)"
      echo "$NS namespaces=\"$NS\" $(cut -d' ' -f1,2 "$KEY.pub")"
    } > release-signers
    echo "Öffentlicher Schlüssel steht in hosts/release-signers. Jetzt: make sign-hosts VERSION=X.Y.Z" ;;
  "" | -*) sed -n '2,7p' "../scripts/$(basename "$0")"; exit 2 ;;
  *)
    v=${1#v}
    [[ "$v" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || { echo "Version muss X.Y.Z sein" >&2; exit 1; }
    [ -s release-signers ] || { echo "hosts/release-signers fehlt: zuerst scripts/sign-hosts.sh --new-key" >&2; exit 1; }
    old=$(sed -n 's/^version //p' scripts.manifest 2>/dev/null || true)
    if [ -n "$old" ] && [ "$(printf '%s\n%s\n' "$old" "$v" | sort -V | tail -n 1)" != "$v" ]; then
      echo "Version $v ist älter als die zuletzt signierte ($old) – Hosts würden sie ablehnen" >&2; exit 1
    fi
    [ -r "$KEY" ] || { echo "Schlüssel fehlt: $KEY (anlegen mit --new-key)" >&2; exit 1; }
    for f in hc updates-report qb-remote; do bash -n "$f"; done
    { echo "# QuietBoard Host-Skripte: Version und SHA-256, signiert in scripts.manifest.sig"; echo "version $v"; sha "${FILES[@]}"; } > scripts.manifest
    rm -f scripts.manifest.sig
    if ssh-keygen -y -P "" -f "$KEY" >/dev/null 2>&1; then PP=""; else ask "Passphrase des Signierschlüssels"; fi
    keygen -q -Y sign -n $NS -f "$KEY" scripts.manifest </dev/null 2>/dev/null \
      || { echo "Signieren fehlgeschlagen – Passphrase falsch? Einfach noch einmal ausführen." >&2; exit 1; }
    check ;;
esac
