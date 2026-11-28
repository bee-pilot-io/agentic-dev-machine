#!/usr/bin/env bash
# Tests des Chat-Hosts, jeder mit eigenem leeren Datenordner (kein Zugriff auf echte Einstellungen, Kosten oder Telegram).
set -euo pipefail
cd "$(dirname "$0")"
D=$(mktemp -d); trap 'rm -rf "$D"' EXIT
mkdir -p "$D/t1" "$D/t2"
echo "sk-ant-test-ungueltig" > "$D/key"; chmod 600 "$D/key"
echo "{\"keyDatei\": \"$D/key\"}" > "$D/t2/einstellungen.json"
CHAT_HOST_DATEN="$D/t1" CHAT_HOST_FLOW_CHAT="$D/flow" node test-telegram.mjs
CHAT_HOST_DATEN="$D/t2" CHAT_HOST_FLOW_CHAT="$D/flow" node test-umschalten.mjs | tail -1
node test-web.mjs | tail -1
