#!/usr/bin/env bash
# Eine neue agentic-dev-machine einrichten – ein Befehl, geführt, auf deinem Laptop ausführen (im Klon dieses Repos):
#
#   ./einrichtung/neue-maschine.sh
#
# Wahlweise
#   1) neuer Droplet auf DigitalOcean (legt Droplet, SSH-Schlüssel und Firewall an),
#   2) vorhandener Rechner per SSH (Ubuntu 24.04+, Benutzer mit sudo),
#   3) dieser Rechner.
# Danach immer derselbe Ablauf auf der Maschine: System → Anmeldungen (GitHub, ADO, Claude, Codex, Telegram, optional
# Web-Zugang per Dev Tunnel – auf Wunsch für alle Mitglieder einer GitHub-Organisation) →
# Verbinden (Konfiguration, Selbst-Update, Dienste, erste Version) → Checkliste.
#
# Optionen: --version vX.Y.Z (Standard: neueste stabile)  --repo-url URL  --name NAME  --typ do|ssh|lokal
set -euo pipefail
HIER=$(cd "$(dirname "$(readlink -f "$0")")" && pwd)
REPO=$(cd "$HIER/.." && pwd)
. "$REPO/agent-host/bin/fortschritt.sh"               # laeuft "Text" befehl… – Live-Zeile statt stiller Wartezeit
REPO_URL="https://github.com/bee-pilot-io/agentic-dev-machine.git"
VERSION=""; NAME=""; TYP=""
while [ $# -gt 0 ]; do
  case "$1" in
    --version) VERSION="$2"; shift 2 ;;
    --repo-url) REPO_URL="$2"; shift 2 ;;
    --name) NAME="$2"; shift 2 ;;
    --typ) TYP="$2"; shift 2 ;;
    -h|--help) sed -n '2,15p' "$0"; exit 0 ;;
    *) echo "Unbekannt: $1"; exit 2 ;;
  esac
done

fett() { printf '\n\033[1m━━ %s\033[0m\n' "$*"; }
frage() { local a; read -r -p "   $1${2:+ [$2]} " a; echo "${a:-${2:-}}"; }
ja() { local a; read -r -p "   $1 [J/n] " a; [ -z "$a" ] || [[ "$a" =~ ^[JjYy] ]]; }
fehlt() { ! command -v "$1" >/dev/null 2>&1; }
for t in git ssh ssh-keygen scp curl python3 tar; do fehlt "$t" && { echo "Benötigt: $t"; exit 1; }; done

fett "agentic-dev-machine – neue Maschine einrichten"
echo "   Das dauert etwa 20–30 Minuten. Zwischendurch fragt das Skript nach Anmeldungen (Browser/Handy bereithalten:"
echo "   GitHub, Azure DevOps, Claude, ChatGPT, Telegram)."

# ───────────────────────────────────────────────────────────── Version
git -C "$REPO" fetch -q --tags 2>/dev/null || true
if [ -z "$VERSION" ]; then
  VERSION=$(git -C "$REPO" tag -l 'v*' | python3 "$REPO/agent-host/bin/versionen.py" neueste stabil)
fi
if [ -z "$VERSION" ]; then
  echo "   Noch keine Version (Tag vX.Y.Z) im Repo – erst ./einrichtung/version-freigeben.sh ausführen."; exit 1
fi
git -C "$REPO" rev-parse -q --verify "refs/tags/$VERSION" >/dev/null || { echo "Tag $VERSION fehlt lokal (git fetch --tags)"; exit 1; }
echo "   Version: $VERSION"

# ───────────────────────────────────────────────────────────── Art der Maschine
if [ -z "$TYP" ]; then
  echo; echo "   Welche Maschine?"; echo "     1) neuer Droplet auf DigitalOcean"; echo "     2) vorhandener Rechner per SSH"; echo "     3) dieser Rechner"
  case "$(frage "Auswahl:" 1)" in 1) TYP=do ;; 2) TYP=ssh ;; 3) TYP=lokal ;; *) echo "Unbekannt"; exit 2 ;; esac
fi
[ -n "$NAME" ] || NAME=$(frage "Name der Maschine (klein, ohne Leerzeichen, z. B. agent-02):")
[[ "$NAME" =~ ^[a-z0-9][a-z0-9-]{1,40}$ ]] || { echo "Ungültiger Name: $NAME"; exit 2; }
echo "   Steuerung der Entwicklung:"; echo "     1) Azure DevOps (Boards + Repos; das Board wird auf den agentic Flow eingerichtet)"
echo "     2) Linear + GitHub (Issues in Linear, Code und Pull Requests auf GitHub)"
case "$(frage "Auswahl:" 1)" in 2) TRACKER=linear ;; *) TRACKER=ado ;; esac
KANAL=$(frage "Update-Kanal (stabil = nur Versionen, vorab = auch Vorabversionen):" stabil)
OPTS_SYSTEM=""; OPTS_VERBINDEN="--kanal $KANAL --repo-url $REPO_URL --version $VERSION --tracker $TRACKER"
ja "Claude Monitor (Dashboard + Chat) installieren?" || OPTS_VERBINDEN="$OPTS_VERBINDEN --ohne-monitor"
ja "Sprachnachrichten in Telegram (lokale Spracherkennung, ~1 GB)?" || OPTS_SYSTEM="$OPTS_SYSTEM --ohne-sprache"
EXTRAS=$(frage "Extras, kommagetrennt (gcloud,tofu,postgres) oder leer:" "")
[ -n "$EXTRAS" ] && OPTS_SYSTEM="$OPTS_SYSTEM --extras $EXTRAS"

# ───────────────────────────────────────────────────────────── Ziel bereitstellen
SSH_ROOT=""; SSH_ADMIN=""; ADMIN=""
case "$TYP" in
  do)
    fett "DigitalOcean: Droplet $NAME"
    if fehlt doctl; then
      echo "   doctl (DigitalOcean-CLI) fehlt – installiere nach ~/.local/bin …"
      V=$(curl -fsSL https://api.github.com/repos/digitalocean/doctl/releases/latest | python3 -c 'import json,sys;print(json.load(sys.stdin)["tag_name"].lstrip("v"))')
      mkdir -p ~/.local/bin
      laeuft "doctl laden" bash -c "T=\$(mktemp -d); curl -fSL -o \$T/d.tgz https://github.com/digitalocean/doctl/releases/download/v$V/doctl-$V-linux-amd64.tar.gz && tar -xzf \$T/d.tgz -C $HOME/.local/bin doctl; rm -rf \$T" || exit 1
      export PATH="$HOME/.local/bin:$PATH"
    fi
    if ! doctl account get >/dev/null 2>&1; then
      echo "   Anmeldung bei DigitalOcean: API-Token anlegen unter https://cloud.digitalocean.com/account/api/tokens"
      echo "   (Scopes: droplet, ssh_key, firewall, tag – Lesen und Schreiben)"
      doctl auth init
    fi
    echo "   Konto: $(doctl account get --format Email --no-header)"
    REGION=$(frage "Region:" fra1)
    echo "   Größen: s-8vcpu-16gb (empfohlen: pnpm-Builds, Docker mit PostgreSQL, 2 Agenten parallel) · s-4vcpu-8gb (knapp)"
    GROESSE=$(frage "Größe:" s-8vcpu-16gb)
    ADMIN=$(frage "Admin-Benutzer auf der Maschine:" admin)
    KEY=~/.ssh/id_ed25519_$NAME
    [ -f "$KEY" ] || ssh-keygen -q -t ed25519 -N "" -C "agentic-dev-machine $NAME" -f "$KEY"
    FP=$(ssh-keygen -l -E md5 -f "$KEY.pub" | awk '{print $2}' | sed 's/^MD5://')
    doctl compute ssh-key get "$FP" >/dev/null 2>&1 || doctl compute ssh-key import "adm-$NAME" --public-key-file "$KEY.pub" >/dev/null
    if doctl compute droplet list --format Name --no-header | grep -qx "$NAME"; then
      echo "   Droplet $NAME existiert bereits – wird weiterverwendet."
    else
      laeuft "Droplet anlegen (Ubuntu 24.04, $GROESSE, $REGION; 1–2 Min.)" doctl compute droplet create "$NAME" --region "$REGION" \
        --size "$GROESSE" --image ubuntu-24-04-x64 --ssh-keys "$FP" --tag-name agentic-dev-machine --enable-monitoring --wait || exit 1
    fi
    IP=$(doctl compute droplet get "$NAME" --format PublicIPv4 --no-header)
    if ! doctl compute firewall list --format Name --no-header | grep -qx agentic-dev-machine; then
      doctl compute firewall create --name agentic-dev-machine --tag-names agentic-dev-machine \
        --inbound-rules "protocol:tcp,ports:22,address:0.0.0.0/0,address:::/0" \
        --outbound-rules "protocol:tcp,ports:all,address:0.0.0.0/0,address:::/0 protocol:udp,ports:all,address:0.0.0.0/0,address:::/0 protocol:icmp,address:0.0.0.0/0,address:::/0" >/dev/null
      echo "   Firewall agentic-dev-machine: eingehend nur SSH (gilt für alle Maschinen mit dem Tag)"
    fi
    echo "   IP: $IP – warte auf SSH …"
    ssh-keygen -R "$IP" >/dev/null 2>&1 || true          # DigitalOcean vergibt IPs neu: alter Host-Schlüssel stört
    BEREIT=""
    warte_ssh() { for _ in $(seq 40); do
        ssh -o BatchMode=yes -o StrictHostKeyChecking=accept-new -o ConnectTimeout=5 -i "$KEY" "root@$IP" true 2>/dev/null && return 0
        echo "SSH noch nicht bereit – neuer Versuch"; sleep 5
      done; return 1; }
    laeuft "Warten, bis der Droplet per SSH erreichbar ist (bis 3 Min.)" warte_ssh && BEREIT=1
    [ -n "$BEREIT" ] || { echo "   ✗ SSH zu root@$IP nicht erreichbar (3 Min.). Droplet in der DigitalOcean-Konsole prüfen."; exit 1; }
    python3 - "$NAME" "$IP" "$ADMIN" "$KEY" <<'PY'
import re, sys
from pathlib import Path
name, ip, admin, key = sys.argv[1:]
f = Path.home() / ".ssh" / "config"
alt = f.read_text() if f.exists() else ""
block = f"Host {name}\n  HostName {ip}\n  User {admin}\n  IdentityFile {key}\n  IdentitiesOnly yes\n"
muster = re.compile(rf"^Host {re.escape(name)}\n(?:[ \t]+.*\n?)*", re.M)
neu = muster.sub(block, alt) if muster.search(alt) else alt.rstrip("\n") + ("\n\n" if alt else "") + block
f.parent.mkdir(mode=0o700, exist_ok=True); f.write_text(neu)
PY
    echo "   SSH-Kurzname: ssh $NAME"
    SSH_ROOT="ssh -t -i $KEY -o StrictHostKeyChecking=accept-new root@$IP"
    SSH_ADMIN="ssh -t $NAME"
    ;;
  ssh)
    fett "Vorhandener Rechner per SSH"
    ZIEL=$(frage "SSH-Ziel (Kurzname aus ~/.ssh/config oder benutzer@host; Benutzer mit sudo):")
    ADMIN=$(frage "Admin-Benutzer auf der Maschine:" "$(ssh -o BatchMode=yes "$ZIEL" whoami 2>/dev/null || echo admin)")
    SSH_ROOT="ssh -t $ZIEL sudo"
    SSH_ADMIN="ssh -t $ZIEL"; [ "$ADMIN" = "$(ssh -o BatchMode=yes "$ZIEL" whoami 2>/dev/null)" ] || SSH_ADMIN="ssh -t $ZIEL sudo -iu $ADMIN"
    ;;
  lokal)
    fett "Dieser Rechner"
    ADMIN=$(frage "Admin-Benutzer:" "$(id -un)")
    SSH_ROOT="sudo"; SSH_ADMIN=""
    ;;
esac
if [ "$TYP" != do ]; then
  echo "   Ist das ein Server (Firewall nur SSH, automatische Systemupdates, Swap) oder ein Arbeitsrechner (bleibt, wie er ist)?"
  ja "Arbeitsrechner?" && OPTS_SYSTEM="$OPTS_SYSTEM --arbeitsplatz"
fi
case "$TYP" in
  *) ;;
esac

# ───────────────────────────────────────────────────────────── Code der Version auf die Maschine
fett "Einrichtungsdateien ($VERSION) übertragen"
PAKET=$(mktemp --suffix=.tar.gz); git -C "$REPO" archive --format=tar.gz -o "$PAKET" "$VERSION"
auf_maschine() {  # <als: root|admin> <befehl>
  local als="$1"; shift
  case "$TYP" in
    lokal) if [ "$als" = root ]; then sudo bash -c "$*"; elif [ "$ADMIN" = "$(id -un)" ]; then bash -c "$*"; else sudo -iu "$ADMIN" bash -c "$*"; fi ;;
    *) if [ "$als" = root ]; then $SSH_ROOT bash -c "'$*'"; else $SSH_ADMIN bash -c "'$*'"; fi ;;
  esac
}
# Setup-Verzeichnis: von root angelegt (mktemp, unvorhersagbar), nur root darf schreiben – der Agent-Benutzer einer
# bestehenden Maschine kann die Skripte nicht austauschen, bevor root sie ausführt.
AUSPACKEN='S=$(mktemp -d /tmp/agentic-dev-machine-setup.XXXXXX) && tar -xzf "$1" -C "$S" && rm -f "$1" && chown -R root:root "$S" && chmod -R u=rwX,go=rX "$S" && echo "$S"'
case "$TYP" in
  lokal) SETUP=$(sudo bash -c "$AUSPACKEN" _ "$PAKET") ;;
  do) scp -q -i "$KEY" "$PAKET" "root@$IP:/root/adm.tar.gz"
      SETUP=$(ssh -i "$KEY" "root@$IP" bash -c "'$AUSPACKEN'" _ /root/adm.tar.gz | tr -d '\r') ;;
  ssh) T=$(ssh "$ZIEL" mktemp); scp -q "$PAKET" "$ZIEL:$T"
       SETUP=$(ssh -t "$ZIEL" sudo bash -c "'$AUSPACKEN'" _ "$T" | tr -d '\r' | tail -1) ;;
esac
[ -n "$SETUP" ] || { echo "   ✗ Einrichtungsdateien nicht übertragen"; exit 1; }
rm -f "$PAKET"
RE="$SETUP/agent-host/bin/rechner-einrichten"

fett "1/4 System: Pakete, Firewall, Benutzer $ADMIN und agent, Werkzeuge (dauert 5–15 Min.)"
auf_maschine root "bash $RE system --admin $ADMIN $OPTS_SYSTEM"

fett "2/4 Anmeldungen (geführt)"
auf_maschine admin "bash $RE anmelden --repo-url $REPO_URL --tracker $TRACKER"

fett "3/4 Verbinden: Konfiguration, Selbst-Update, Dienste, Version $VERSION"
auf_maschine admin "bash $RE verbinden --rechner $NAME $OPTS_VERBINDEN"

fett "4/4 Checkliste"
auf_maschine admin "bash $RE pruefen" || true

fett "Fertig: $NAME"
[ "$TYP" = do ] && echo "   Anmelden:          ssh $NAME"
if [ "$TRACKER" = linear ]; then
  echo "   Projekt anschließen: im Dashboard (Einstellungen → Projekte) oder auf der Maschine"
  echo "                      projekt-einrichten --projekt <name> --linear-team <KEY> --github-repo <owner/name>"
else
  echo "   Projekt anschließen: im Dashboard (Einstellungen → Projekte) oder auf der Maschine"
  echo "                      projekt-einrichten --projekt <name> [--neu]   (richtet das ADO-Board auf den agentic Flow ein)"
fi
echo "   Monitor:           ssh -L 8787:127.0.0.1:8787 ${NAME} → http://localhost:8787"
echo "   Web-Zugang:        Adresse und Admin-Token zeigt der Schritt „Verbinden“ (Dev Tunnel). Weitere Personen mit"
echo "                      eigenen Rechten (Reiter, Projekte): Dashboard → Einstellungen → Benutzer & Rechte."
echo "   Updates:           kommen automatisch als Telegram-Frage, sobald du eine neue Version freigibst"
echo "                      (./einrichtung/version-freigeben.sh)."
