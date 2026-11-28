"""Claude-Chat im VS-Code-Monitor (25.11.): Rückfragen einer Chat-Sitzung per Telegram melden, gedrückte Knöpfe
für den Chat-Host ablegen. Der Bot führt nichts aus und nimmt nur Knöpfe im festen Format an."""
import sys
sys.argv = [sys.argv[0], "Beispielportal", *sys.argv[1:]]
repo = sys.argv[2]
sys.path.insert(0, repo)
import json
import hostlib
class FakeAdo:
    pass
hostlib.Ado = FakeAdo
import bot
GESENDET = []
class TG:
    chats = [42]
    def send(self, text, buttons=None, chat_id=None, **k): GESENDET.append((text, buttons, chat_id)); return {42: 1}
    def call(self, *a, **k): return {}
bot.entschieden_markieren = lambda *a: None
hostlib.CHAT_DIR.mkdir(parents=True, exist_ok=True)
bot.CHAT_DIR = hostlib.CHAT_DIR
tg = TG()

# Meldung mit gültigen Knöpfen; ungültige Knöpfe (fremdes Format) fallen weg
bot.monitor_eingabe(tg, {"art": "claude_chat", "text": "💬 <b>Claude-Chat wartet</b>\nBash: rm tmp",
                         "knoepfe": [[{"text": "✅ Erlauben", "data": "cc|0123456789|ja"}, {"text": "böse", "data": "deploy|Beispielportal|x"}],
                                     [{"text": "✖️ Ablehnen", "data": "cc|0123456789|nein"}]]})
text, knoepfe, chat = GESENDET[-1]
assert chat == 42 and "Claude-Chat wartet" in text and "VS-Code-Chat" in text, text
assert knoepfe == [[{"text": "✅ Erlauben", "callback_data": "cc|0123456789|ja"}], [{"text": "✖️ Ablehnen", "callback_data": "cc|0123456789|nein"}]], knoepfe
assert not any("💻" in t for t, _, _ in GESENDET), "nicht als VS-Code-Eingabe spiegeln"

# Knopfdruck → Antwortdatei für den Chat-Host
bot.handle_callback(tg, {"id": "x1", "data": "cc|0123456789|ja", "from": {"first_name": "Alex"}, "message": {"chat": {"id": 42}, "message_id": 5}})
zeilen = (hostlib.CHAT_DIR / bot.CC_ANTWORTEN).read_text().splitlines()
a = json.loads(zeilen[-1])
assert a["token"] == "0123456789" and a["wahl"] == "ja" and a["von"] == "Alex", a
assert oct((hostlib.CHAT_DIR / bot.CC_ANTWORTEN).stat().st_mode & 0o777) == "0o644"

# Falsches Format wird ignoriert
bot.handle_callback(tg, {"id": "x2", "data": "cc|../../etc|ja", "from": {"first_name": "Alex"}, "message": {"chat": {"id": 42}, "message_id": 6}})
assert len((hostlib.CHAT_DIR / bot.CC_ANTWORTEN).read_text().splitlines()) == 1

# Leere Meldung → nichts senden
n = len(GESENDET)
bot.monitor_eingabe(tg, {"art": "claude_chat", "text": "  "})
assert len(GESENDET) == n
print("ALLE TESTS OK")
