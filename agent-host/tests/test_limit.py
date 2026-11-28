"""Freigabezeit aus Limit-Meldungen lesen (Codex: „try again at 10:04 PM“) – auch bei Testanfragen."""
import sys, time
from datetime import datetime
sys.path.insert(0, sys.argv[1])
import hostlib
hostlib.Ado = lambda: None
import dispatcher as D
def uhr(ts): return datetime.fromtimestamp(ts).strftime("%H:%M")
codex = "ERROR: You’ve hit your usage limit. Upgrade to Pro (...) or try again at 10:04 PM."
assert uhr(D.parse_reset(codex)) == "22:04", uhr(D.parse_reset(codex))
assert uhr(D.parse_reset("Claude usage limit reached. Your limit resets at 5pm")) == "17:00"
assert uhr(D.parse_reset("try again at 9:30 AM")) == "09:30"
assert D.parse_reset("try again in 20 minutes") - time.time() > 19 * 60
w = "ERROR: You’ve hit your usage limit. Upgrade to Pro (https://chatgpt.com/explore/pro), visit https://chatgpt.com/settings/usage to purchase more credits or try again at Nov 27th, 2026 11:56 PM."
from datetime import datetime as _dt
assert _dt.fromtimestamp(D.parse_reset(w)) == _dt(2026, 11, 27, 23, 56), D.parse_reset(w)
assert _dt.fromtimestamp(D.parse_reset("try again at Jan 2nd, 2027 9:05 AM")) == _dt(2027, 1, 2, 9, 5)
assert D.parse_reset("irgendein Fehler") is None
# Testanfrage scheitert mit Freigabezeit → nächster Versuch genau dann
D.notify = lambda *a, **k: {}
with hostlib.locked_json("limits") as l:
    l["codex"] = {"since": time.time() - 3600, "until": time.time() - 1, "reset_bekannt": False}
D.probe = lambda kind: (False, codex)
D.check_limits({})
l = hostlib.read_json("limits")["codex"]
assert l["reset_bekannt"] and uhr(l["until"]) in ("22:04", "22:05"), (uhr(l["until"]), l)

# Gesperrtes Codex-Kontingent entfernt nur den Aufruf, die Ersatzprüfung bleibt.
for phase in ("UMSETZUNG", "NACHARBEIT"):
    hinweis = D.vorab_hinweis({"vorab_in_sitzung": True}, 123, phase)
    assert "Kontingentsperre" in hinweis and "vorab-review.py" not in hinweis
    assert "Claude-Subagenten" in hinweis and "Maßstab C" in hinweis
assert D.vorab_hinweis({}, 123, "PLAN") == ""
with hostlib.locked_json("limits") as l:
    l.pop("codex")
hinweis = D.vorab_hinweis({"codex_model": "testmodell", "vorab_in_sitzung": True}, 123, "NACHARBEIT")
assert 'vorab-review.py" "testmodell" "123"' in hinweis
assert "kein gültiges Ergebnis" in hinweis and "Claude-Subagenten" in hinweis
print("ALLE TESTS OK")
assert D.vorab_hinweis({}, 123, "UMSETZUNG") == "", "Flow v2: ohne vorab_in_sitzung kein Vorab-Review"
