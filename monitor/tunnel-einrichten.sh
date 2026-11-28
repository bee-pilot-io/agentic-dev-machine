#!/usr/bin/env bash
# Richtet den privaten Dev Tunnel für den Web-Zugang zur Autonomic Agent Overview (früher „Claude Monitor“) ein (einmalig, als admin ausführen).
#
#   ~/claude-monitor/tunnel-einrichten.sh            # Anmeldung mit GitHub (wie meist beim VS-Code-Tunnel)
#   ~/claude-monitor/tunnel-einrichten.sh microsoft  # Anmeldung mit Microsoft-Konto
#   ~/claude-monitor/tunnel-einrichten.sh --org bee-pilot-io      # zusätzlich: Mitglieder dieser GitHub-Organisation
#   ~/claude-monitor/tunnel-einrichten.sh --nur-zugang --org ORG  # nur die Freigabe ändern (leer = nur Besitzer)
#
# Ergebnis: Dienst claude-monitor-tunnel (systemd, Benutzer admin) leitet https://…devtunnels.ms auf 127.0.0.1:8790.
# Der Tunnel ist privat: Nur wer mit demselben Konto angemeldet ist – und mit --org jedes Mitglied der GitHub-
# Organisation –, kommt durch. Danach verlangt die Seite ein Zugangs-Token: das Admin-Token
# (~/claude-monitor/chat-host/daten/web-token) oder das eigene Token eines Benutzers (Dashboard → Einstellungen →
# Benutzer & Rechte), das festlegt, welche Reiter und Projekte er sieht.
# Die Organisation steht in ~/.config/claude-monitor/tunnel-org und gilt auch für spätere Läufe (z. B. neuer Tunnel
# nach Ablauf). Die Freigaben des Tunnels verwaltet dieses Skript allein: Es setzt sie bei jedem Lauf neu.
set -euo pipefail
BIN="$HOME/.local/bin/devtunnel"
KONFIG="$HOME/.config/claude-monitor"
ID_DATEI="$KONFIG/tunnel-id"
ORG_DATEI="$KONFIG/tunnel-org"
PORT=8790

ANMELDUNG=github; ORG_NEU=""; ORG_GESETZT=nein; NUR_ZUGANG=nein
while [ $# -gt 0 ]; do
  case "$1" in
    github|microsoft) ANMELDUNG="$1"; shift ;;
    --org) ORG_NEU="${2:-}"; ORG_GESETZT=ja; shift 2 || shift ;;
    --nur-zugang) NUR_ZUGANG=ja; shift ;;
    -h|--help) sed -n '2,19p' "$0"; exit 0 ;;
    *) echo "Unbekannt: $1" >&2; exit 2 ;;
  esac
done
if [ -n "$ORG_NEU" ] && ! [[ "$ORG_NEU" =~ ^[A-Za-z0-9]([A-Za-z0-9-]{0,37}[A-Za-z0-9])?$ ]]; then
  echo "Ungültiger Name der GitHub-Organisation: $ORG_NEU (Login wie in github.com/<organisation>)" >&2; exit 2
fi
mkdir -p "$KONFIG"
if [ "$ORG_GESETZT" = ja ]; then
  if [ -n "$ORG_NEU" ]; then echo "$ORG_NEU" > "$ORG_DATEI"; else rm -f "$ORG_DATEI"; fi
fi
ORG=$(cat "$ORG_DATEI" 2>/dev/null || true)

# Freigaben setzen: zurück auf „nur Besitzer“, dann ggf. die Organisation erlauben
zugang_setzen() {  # <tunnel-id>
  "$BIN" access reset "$1" >/dev/null
  if [ -n "$ORG" ]; then
    if ! "$BIN" access create "$1" --org "$ORG" >/dev/null; then
      echo "✗ Freigabe für die GitHub-Organisation $ORG fehlgeschlagen (Name richtig? Ist das angemeldete Konto Mitglied?)." >&2
      return 1
    fi
    echo "→ Zugang: Besitzer und Mitglieder der GitHub-Organisation $ORG"
  else
    echo "→ Zugang: nur der Besitzer des Tunnels"
  fi
}

if [ "$NUR_ZUGANG" = ja ]; then
  [ -x "$BIN" ] || { echo "devtunnel fehlt ($BIN) – erst ohne --nur-zugang einrichten" >&2; exit 1; }
  [ -s "$ID_DATEI" ] || { echo "Noch kein Tunnel – erst ohne --nur-zugang einrichten" >&2; exit 1; }
  zugang_setzen "$(cat "$ID_DATEI")"
  exit 0
fi

if [ ! -x "$BIN" ]; then
  echo "→ Lade devtunnel (Microsoft Dev Tunnels CLI) nach $BIN"
  mkdir -p "$(dirname "$BIN")"
  curl -fsSL -o "$BIN.tmp" https://aka.ms/TunnelsCliDownload/linux-x64
  chmod 755 "$BIN.tmp" && mv "$BIN.tmp" "$BIN"
fi
"$BIN" --version | head -1

if ! "$BIN" user show >/dev/null 2>&1 || "$BIN" user show 2>&1 | grep -qi "not logged in"; then
  echo "→ Anmeldung: Code im Browser bestätigen"
  if [ "$ANMELDUNG" = microsoft ]; then "$BIN" user login -d; else "$BIN" user login -g -d; fi
fi
"$BIN" user show

mkdir -p "$(dirname "$ID_DATEI")"
if [ -s "$ID_DATEI" ] && "$BIN" show "$(cat "$ID_DATEI")" >/dev/null 2>&1; then
  ID=$(cat "$ID_DATEI")
  echo "→ Vorhandener Tunnel: $ID"
else
  echo "→ Lege privaten Tunnel an"
  ID=$("$BIN" create --expiration 30d --json | python3 -c 'import json,sys; d=json.load(sys.stdin); t=d.get("tunnel", d); print(t.get("tunnelId") or t.get("TunnelId"))')
  echo "$ID" > "$ID_DATEI"
  "$BIN" port create "$ID" -p "$PORT" --protocol http >/dev/null
fi
zugang_setzen "$ID" || echo "   Später erneut: $0 --nur-zugang --org <organisation>"

mkdir -p "$HOME/.config/systemd/user"
cat > "$HOME/.config/systemd/user/claude-monitor-tunnel.service" <<EOF
[Unit]
Description=Autonomic Agent Overview: privater Dev Tunnel auf 127.0.0.1:$PORT
After=network-online.target claude-monitor-chat.service

[Service]
ExecStart=$BIN host $ID
Restart=always
RestartSec=10

[Install]
WantedBy=default.target
EOF
systemctl --user daemon-reload
systemctl --user enable --now claude-monitor-chat.service claude-monitor-tunnel.service
sleep 4
systemctl --user --no-pager --lines=0 status claude-monitor-tunnel.service | head -3

URL=$("$BIN" show "$ID" --json 2>/dev/null | python3 -c '
import json,sys
d=json.load(sys.stdin); t=d.get("tunnel", d)
for p in t.get("ports", []):
    for u in (p.get("portUri"), *(p.get("portForwardingUris") or [])):
        if u: print(u); raise SystemExit
' || true)
echo
echo "Web-Zugang:     ${URL:-(siehe: $BIN show $ID)}"
echo "Admin-Token:    cat ~/claude-monitor/chat-host/daten/web-token"
[ -n "$ORG" ] && echo "Weitere Benutzer: Dashboard → Einstellungen → Benutzer & Rechte (Mitglieder von $ORG, eigenes Token)"
true
