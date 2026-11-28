#!/usr/bin/env bash
# Tests des Agent-Hosts: jeder Test mit eigenem, leerem HOME (kein Zugriff auf echten Zustand, ADO oder Telegram).
set -euo pipefail
REPO=$(cd "$(dirname "$0")/.." && pwd)
rc=0
for t in "$REPO"/tests/test_*.py; do
  H=$(mktemp -d); mkdir -p "$H/agent-host/state"
  # Zeitlimit je Test: ein hängender Test erscheint als ✗ mit Namen, statt alles (z. B. ein Update) zu blockieren
  if HOME="$H" timeout "${TEST_ZEITLIMIT:-180}" python3 -I "$t" "$REPO" >"$H/out.txt" 2>&1; then echo "✓ $(basename "$t")"
  else echo "✗ $(basename "$t")$([ $? = 124 ] && echo " (Zeitlimit ${TEST_ZEITLIMIT:-180} s)")"; tail -15 "$H/out.txt"; rc=1; fi
  rm -rf "$H"
done
exit $rc
