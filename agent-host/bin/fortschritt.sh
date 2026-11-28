# Fortschrittsanzeige für lange Schritte der Einrichtung (wird von rechner-einrichten und neue-maschine.sh geladen).
#
#   laeuft "Beschreibung" befehl args…
#
# Zeigt eine Live-Zeile mit Drehsymbol, Laufzeit und der letzten Ausgabezeile des Befehls (was gerade passiert),
# am Ende „✓ Beschreibung (42 s)“. Bei einem Fehler: die letzten Zeilen der Ausgabe und der Exit-Code des Befehls.
# Ohne Terminal (Protokoll, Pipe): alle 15 s eine kurze Zeile statt der Live-Zeile.
laeuft() {
  local text="$1"; shift
  local log start pid i=0 rc=0 letzte zeichen='-\|/'
  log=$(mktemp); start=$SECONDS
  "$@" >"$log" 2>&1 < /dev/null &
  pid=$!
  if [ -t 1 ]; then
    while kill -0 "$pid" 2>/dev/null; do
      letzte=$(tail -c 3000 "$log" 2>/dev/null | tr '\r' '\n' | sed 's/\x1b\[[0-9;]*[A-Za-z]//g' | grep -v '^[[:space:]]*$' \
               | tail -1 | cut -c1-70)
      printf '\r   %s %s · %ds%s\033[K' "${zeichen:$((i++ % 4)):1}" "$text" $((SECONDS - start)) "${letzte:+ · $letzte}"
      sleep 0.25
    done
    printf '\r\033[K'
  else
    local naechste=15
    while kill -0 "$pid" 2>/dev/null; do
      sleep 1
      if [ $((SECONDS - start)) -ge "$naechste" ]; then echo "   … $text läuft seit $((SECONDS - start)) s"; naechste=$((naechste + 15)); fi
    done
  fi
  wait "$pid" || rc=$?
  if [ "$rc" = 0 ]; then
    echo "   ✓ $text ($((SECONDS - start)) s)"
  else
    echo "   ✗ $text – fehlgeschlagen (Exit $rc). Letzte Ausgabe:"
    tail -15 "$log" | sed 's/^/     /'
  fi
  rm -f "$log"
  return "$rc"
}
