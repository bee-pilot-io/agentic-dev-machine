"""Wizard „Braucht dich“ im VS-Code-Monitor (25.11.): Entscheidungen gehen über den Bot – Antworten auf
Fragen ins Ticket (via VS Code), Eskalation/Blocker/Freigabe als Knopf-Aktion, Freitext als Anweisung, Budget."""
import sys
sys.argv = [sys.argv[0], "Beispiel", *sys.argv[1:]]
repo = sys.argv[2]
sys.path.insert(0, repo)
import hostlib
KOMM, TAGS, GESENDET = [], [], []
class FakeAdo:
    def item(self, p, w): return {"id": w, "fields": {"System.State": "Active", "System.Tags": "agentic; needs-human"}, "relations": []}
    def add_comment(self, p, w, t): KOMM.append((w, t))
    def set_tags(self, p, w, add=(), remove=()): TAGS.append((w, tuple(add), tuple(remove)))
    def update_item(self, *a): pass
hostlib.Ado = FakeAdo
import bot
class TG:
    chats = [42]
    def send(self, text, chat_id=None, **k): GESENDET.append(text); return {42: 1}
CALLBACKS = []
bot.handle_callback = lambda tg, cb: CALLBACKS.append(cb["data"])
bot.load_config = lambda: {"projects": [{"project": "Beispiel"}]}
bot.projekt_cfg = lambda cfg, p: None
tg = TG()
# Frage: Option mit Empfehlung + eigene Antwort + Hinweis → ein Kommentar „via VS Code“, needs-human weg
bot.entscheidung_ausfuehren(tg, 42, "Alex", {"typ": "frage", "projekt": "Beispiel", "wid": 7,
    "antworten": [{"nr": "F1", "k": "A", "name": "Drei Teile", "empfohlen": True}, {"nr": "F2", "text": "Nur über den Bus"}],
    "text": "Bitte klein halten."})
w, t = KOMM[-1]
assert w == 7 and "via VS Code" in t and "F1: A – Drei Teile (Empfehlung)" in t and "F2: eigene Antwort – Nur über den Bus" in t \
    and "Bitte klein halten." in t, t
assert (7, (), ("needs-human", "klaerung")) in TAGS   # Antwort beendet auch eine Klärung (Backlog)
# Eskalation mit Aktion → Knopf-Logik des Bots
bot.entscheidung_ausfuehren(tg, 42, "Alex", {"typ": "eskalation", "projekt": "Beispiel", "wid": 8, "aktion": "esc_accept", "label": "Übernehmen"})
assert CALLBACKS[-1] == "esc_accept|Beispiel|8"
# Eskalation nur mit Freitext → Anweisung als Kommentar + noch eine Runde
bot.entscheidung_ausfuehren(tg, 42, "Alex", {"typ": "eskalation", "projekt": "Beispiel", "wid": 9, "text": "Port 443 weglassen"})
assert KOMM[-1] == (9, "**Anweisung von Alex via VS Code:**\n\nPort 443 weglassen") and CALLBACKS[-1] == "esc_retry|Beispiel|9"
# Freigabe + vorziehen
bot.entscheidung_ausfuehren(tg, 42, "Alex", {"typ": "freigabe", "projekt": "Beispiel", "wid": 10, "aktion": "ready_exp"})
assert CALLBACKS[-1] == "ready|Beispiel|10|expedite"
# Unbekannte Aktion ohne Text → Fehler
try:
    bot.entscheidung_ausfuehren(tg, 42, "Alex", {"typ": "eskalation", "projekt": "Beispiel", "wid": 9, "aktion": "rm_rf"})
    raise AssertionError("unbekannte Aktion")
except ValueError:
    pass
# Budget
bot.entscheidung_ausfuehren(tg, 42, "Alex", {"typ": "budget", "wert": 300})
assert hostlib.json.loads(hostlib.LOCAL_FILE.read_text())["api_fallback"]["tagesbudget_usd"] == 300
print("ALLE TESTS OK")
