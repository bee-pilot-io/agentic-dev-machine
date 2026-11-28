"""Chat-Mitschnitt für den VS-Code-Monitor: alles, was über Telegram geht, wird mitgeschrieben; Eingaben aus dem
Monitor werden nach Telegram gespiegelt und wie Telegram-Nachrichten verarbeitet."""
import io, json, sys, time
repo = sys.argv[1]
sys.path.insert(0, repo)
import hostlib
hostlib.Ado = lambda: None

# Telegram-API simulieren
gesendet = []
class Antwort(io.BytesIO):
    def __enter__(self): return self
    def __exit__(self, *a): return False
def urlopen(req, timeout=0):
    p = json.loads(req.data)
    gesendet.append((req.full_url.rsplit("/", 1)[-1], p))
    return Antwort(json.dumps({"ok": True, "result": {"message_id": 100 + len(gesendet)}}).encode())
hostlib.urllib.request.urlopen = urlopen

tg = hostlib.Telegram.__new__(hostlib.Telegram)
tg.name, tg.token, tg.chats = "Testbot", "x", [42]

def log():
    return [json.loads(l) for l in (hostlib.CHAT_DIR / "Testbot.jsonl").read_text().splitlines()]

# Ausgehend: Text mit Knöpfen landet im Mitschnitt; Steuerfeld geht nicht an Telegram
tg.send("<b>Frage</b>", buttons=[[{"text": "✅ Ja", "callback_data": "accept|P|1"}]])
e = log()[-1]
assert e["art"] == "aus" and e["id"] == 101 and e["text"] == "<b>Frage</b>" and e["html"]
assert e["knoepfe"][0][0]["callback_data"] == "accept|P|1"
tg.send("x", chat_id=42, mitschnitt={"art": "ein", "quelle": "vscode", "text": "x"})
assert "_mitschnitt" not in gesendet[-1][1] and log()[-1]["quelle"] == "vscode" and log()[-1]["art"] == "ein"
tg.call("sendChatAction", {"chat_id": 42, "action": "typing"})
assert len(log()) == 2                                        # nur echte Nachrichten
assert hostlib.chat_eintrag("Testbot", 101)["text"] == "<b>Frage</b>"

# Bot: Monitor-Eingaben
sys.argv = ["bot.py", "Testbot"]
import bot
bot.load_config = lambda: {"projects": []}
aufrufe = []
bot.handle_message = lambda t, m: aufrufe.append(("msg", m))
bot.handle_callback = lambda t, cb: aufrufe.append(("cb", cb))
bot.bot_journal = lambda *a, **k: None

# eingehende Telegram-Nachricht wird mitgeschrieben (mit Name für spätere Spiegelungen)
bot.eingang_mitschreiben({"message": {"message_id": 7, "chat": {"id": 42}, "from": {"first_name": "Alex"}, "text": "Hallo"}})
assert log()[-1]["art"] == "ein" and log()[-1]["quelle"] == "telegram" and log()[-1]["von"] == "Alex"

# Text aus VS Code als Antwort auf die Frage
bot.monitor_eingabe(tg, {"art": "text", "text": "F1: A", "antwort_auf": 101})
methode, p = gesendet[-1]
assert methode == "sendMessage" and p["reply_to_message_id"] == 101 and "VS Code" in p["text"] and "F1: A" in p["text"]
art, m = aufrufe[-1]
assert art == "msg" and m["text"] == "F1: A" and m["reply_to_message"]["message_id"] == 101
assert m["from"]["first_name"] == "Alex" and m["chat"]["id"] == 42
e = log()[-1]
assert e["art"] == "ein" and e["quelle"] == "vscode" and e["text"] == "F1: A" and e["antwort_auf"] == 101

# Knopf aus VS Code: Spiegel mit Knopftext, dann Verarbeitung wie ein Telegram-Knopf (ohne answerCallbackQuery)
bot.monitor_eingabe(tg, {"art": "knopf", "bezug": 101, "data": "accept|P|1"})
assert "„✅ Ja“" in gesendet[-1][1]["text"]
art, cb = aufrufe[-1]
assert art == "cb" and cb["id"] == "vscode" and cb["data"] == "accept|P|1" and cb["message"]["message_id"] == 101
assert log()[-1]["art"] == "knopf" and log()[-1]["label"] == "✅ Ja"

# Eingangsdatei wird übernommen und abgearbeitet
bot.Telegram = lambda cfg, name=None: tg
(hostlib.CHAT_DIR / "Testbot.eingang.jsonl").write_text(json.dumps({"art": "text", "text": "/status"}) + "\n")
import threading
threading.Thread(target=bot.eingang_schleife, daemon=True).start()
for _ in range(50):
    if aufrufe[-1][1].get("text") == "/status":
        break
    time.sleep(0.1)
assert aufrufe[-1][1]["text"] == "/status" and not (hostlib.CHAT_DIR / "Testbot.eingang.jsonl").exists()

# Entschieden: Knöpfe werden durch „✅ Auswahl · Wer · Wann“ ersetzt (Telegram und Mitschnitt)
gesendet.clear()
cb = {"id": "x1", "data": "esc_hold|P|1", "from": {"first_name": "Alex"},
      "message": {"chat": {"id": 42}, "message_id": 555, "reply_markup": {"inline_keyboard": [
          [{"text": "🔁 Noch eine Runde", "callback_data": "esc_retry|P|1"}], [{"text": "✋ Ich schaue selbst", "callback_data": "esc_hold|P|1"}]]}}}
bot.entschieden_markieren(tg, cb, "Alex")
meth, p = gesendet[-1]
assert meth == "editMessageReplyMarkup" and p["message_id"] == 555
kn = p["reply_markup"]["inline_keyboard"]
assert len(kn) == 1 and kn[0][0]["callback_data"] == "noop" and "✋ Ich schaue selbst · Alex" in kn[0][0]["text"]
assert log()[-1]["art"] == "entschieden" and log()[-1]["bezug"] == 555 and log()[-1]["knoepfe_neu"] == kn
# Fragen: nur die Knöpfe der beantworteten Frage verschwinden
cb = {"id": "x2", "data": "qa|P|1|F1|A", "from": {"first_name": "Alex"},
      "message": {"chat": {"id": 42}, "message_id": 556, "reply_markup": {"inline_keyboard": [
          [{"text": "F1: A ⭐", "callback_data": "qa|P|1|F1|A"}, {"text": "F1: B", "callback_data": "qa|P|1|F1|B"}],
          [{"text": "F2: A ⭐", "callback_data": "qa|P|1|F2|A"}]]}}}
bot.entschieden_markieren(tg, cb, "Alex")
kn = gesendet[-1][1]["reply_markup"]["inline_keyboard"]
assert [k["callback_data"] for r in kn for k in r] == ["qa|P|1|F2|A", "noop"], kn
print("ALLE TESTS OK")
