#!/usr/bin/env bash
# Neue Version der agentic-dev-machine freigeben (auf deinem Laptop, im Klon des Repos, Branch main):
#
#   ./einrichtung/version-freigeben.sh [patch|minor|major|final|vX.Y.Z|vX.Y.Z-rc.N]
#   (final: aus der letzten Vorabversion vX.Y.Z-rc.N die Endversion vX.Y.Z machen)
#
# Prüft: sauberer Stand auf main, aktuell mit origin, Tests grün. Schreibt den Abschnitt in CHANGELOG.md (aus den
# Commits seit der letzten Version, vor dem Commit im Editor anpassbar) und VERSION, committet, setzt das Tag und pusht.
# Danach fragt jede laufende Maschine per Telegram, ob sie die Version installieren soll (Vorabversionen -rc.N nur
# Maschinen im Kanal „vorab“).
set -euo pipefail
REPO=$(cd "$(dirname "$(readlink -f "$0")")/.." && pwd)
cd "$REPO"
V=python3; VP="$REPO/agent-host/bin/versionen.py"
ART="${1:-}"

[ "$(git rev-parse --abbrev-ref HEAD)" = main ] || { echo "Bitte auf main ausführen."; exit 1; }
[ -z "$(git status --porcelain)" ] || { echo "Arbeitskopie nicht sauber – erst committen oder verwerfen."; git status -s; exit 1; }
git fetch -q --tags origin
[ "$(git rev-parse HEAD)" = "$(git rev-parse origin/main)" ] || { echo "main ist nicht auf dem Stand von origin/main (git pull / git push?)."; exit 1; }

LETZTE=$(git tag -l 'v*' | $V "$VP" neueste vorab)
if [ -z "$ART" ]; then
  echo "Letzte Version: ${LETZTE:-keine}"
  STANDARD=minor; case "$LETZTE" in *-*) STANDARD=final ;; esac
  read -r -p "Art? patch (Fehlerbehebung) / minor (neue Funktion) / major (inkompatibel) / final (Vorab → Endversion) [$STANDARD]: " ART
  ART=${ART:-$STANDARD}
fi
case "$ART" in
  patch|minor|major) NEU=$($V "$VP" naechste "$(git tag -l 'v*' | $V "$VP" neueste stabil)" "$ART") ;;
  final) case "$LETZTE" in *-*) NEU="${LETZTE%%-*}" ;; *) echo "Letzte Version $LETZTE ist keine Vorabversion."; exit 1 ;; esac ;;
  v*) NEU="$ART" ;;
  *) echo "Unbekannt: $ART"; exit 2 ;;
esac
$V -c "import sys; sys.path.insert(0, '$REPO/agent-host/bin'); import versionen; sys.exit(0 if versionen.schluessel('$NEU') else 1)" \
  || { echo "Keine gültige Version: $NEU"; exit 2; }
git rev-parse -q --verify "refs/tags/$NEU" >/dev/null && { echo "$NEU gibt es schon."; exit 1; }
[ -z "$LETZTE" ] || $V "$VP" neuer "$NEU" "$LETZTE" || { echo "$NEU ist nicht neuer als $LETZTE."; exit 1; }

echo "━━ Tests"
bash agent-host/tests/run.sh | tail -3 || { echo "Tests rot – keine Freigabe."; exit 1; }

echo "━━ CHANGELOG"
BEREICH=${LETZTE:+$LETZTE..}HEAD
EINTRAG=$(mktemp)
{ echo "## ${NEU#v} – $(date +%Y-%m-%d)"; git log --no-merges --format='- %s' $BEREICH | grep -v '^- Version v' || echo "- Wartung"; } > "$EINTRAG"
if [ -t 0 ] && read -r -p "Einträge im Editor bearbeiten? [J/n] " a && [[ -z "$a" || "$a" =~ ^[JjYy] ]]; then
  "${EDITOR:-nano}" "$EINTRAG"
fi
python3 - "$EINTRAG" <<'PY'
import sys
from pathlib import Path
neu = Path(sys.argv[1]).read_text().strip() + "\n"
cl = Path("CHANGELOG.md")
alt = cl.read_text() if cl.exists() else "# Änderungen\n"
kopf, _, rest = alt.partition("\n## ")
cl.write_text(kopf.rstrip() + "\n\n" + neu + ("\n## " + rest if rest else ""))
PY
echo "${NEU#v}" > VERSION
git add CHANGELOG.md VERSION
git commit -q -m "Version $NEU"
git tag -a "$NEU" -m "Version $NEU"
echo "━━ Freigabe $NEU"
sed -n '1,25p' "$EINTRAG"
read -r -p "Jetzt pushen (main + Tag $NEU)? Danach fragen die Maschinen per Telegram. [J/n] " a
if [[ -z "$a" || "$a" =~ ^[JjYy] ]]; then
  # atomar: entweder main und Tag oder nichts (sonst zeigt ein Tag auf einen Commit, der nicht auf main liegt)
  git push -q --atomic origin main "refs/tags/$NEU" || { echo "Push abgelehnt (Bypass für Repository admin im Ruleset?). Lokal rückgängig: git tag -d $NEU && git reset --hard HEAD~1"; exit 1; }
  echo "✓ $NEU veröffentlicht. Die Maschinen fragen innerhalb von 5 Minuten per Telegram."
else
  echo "Nicht gepusht. Rückgängig: git tag -d $NEU && git reset --hard HEAD~1"
fi
rm -f "$EINTRAG"
