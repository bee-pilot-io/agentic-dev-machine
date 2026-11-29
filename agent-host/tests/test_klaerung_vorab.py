"""Klärung vorab: Fragen nur in der Planung → Backlog mit Label „klaerung“; nach Entfernen des Labels automatisch zurück
in die Planung. Dazu: Bereiche bis zum Merge belegt (konfliktfreie Spuren) und gebündeltes Lernen."""
import sys
sys.path.insert(0, sys.argv[1])
import hostlib

LOG = []
ITEMS = []


def it(wid, st, tags=""):
    return {"id": wid, "fields": {"System.State": st, "System.Title": f"T{wid}", "System.Tags": tags,
                                  "Custom.Agent": "dev-agent/host-test"}, "relations": []}


class FakeAdo(hostlib.AdoFachlich):
    def __init__(s): s.tags, s.state = {}, {}
    def me(s): return {"id": "x"}
    def wiql(s, *a, **k): return [i["id"] for i in ITEMS]
    def offene_item_ids(s, proj): return [i["id"] for i in ITEMS]
    def items(s, proj, ids): return ITEMS
    def active_prs(s, *a): return []
    def comments(s, *a, **k): return []
    def set_tags(s, proj, wid, add=(), remove=()):
        t = s.tags.setdefault(wid, set()); t |= set(add); t -= set(remove); LOG.append(("tags", wid, tuple(add), tuple(remove)))
    def update_item(s, proj, wid, f): s.state[wid] = f.get("System.State"); LOG.append(("state", wid, f.get("System.State")))
    def add_comment(s, proj, wid, t): LOG.append(("kommentar", wid, t))
    def item(s, proj, wid):
        return {"id": wid, "fields": {"System.State": s.state.get(wid, "New"), "System.Title": f"T{wid}",
                                      "System.Tags": "; ".join(sorted(s.tags.get(wid, set())))}}


hostlib.Ado = FakeAdo
import dispatcher as D

# Dieser Test prüft den alten Ablauf (vor Flow v3); er bleibt per Schalter flow: alt erreichbar.
D.sitzung.aktiv = lambda cfg: False
ado = D.ado
D.notify = lambda *a, **k: LOG.append(("notify", a[0][:30]))
D.board_spalte = lambda *a: None
P = {"project": "SHOP", "repo_id": "r", "path": "/nicht-da", "repo": "shop"}

# 1) Planung mit offenen Fragen → Backlog (New) + Label klaerung, needs-human weg, Telegram-Hinweis
ado.tags[7] = {"needs-human"}
D.zur_klaerung(P, 7, "T7")
assert ado.state[7] == "New" and ado.tags[7] == {"klaerung"}, (ado.state, ado.tags)
assert D.mem(P, 7)["klaerung"] is True
assert any(e[0] == "notify" for e in LOG) and any(e[0] == "kommentar" and "klaerung" in e[2] for e in LOG)

# 2) Solange das Label da ist, passiert nichts
cfg = {"projects": [P]}
ITEMS[:] = [it(7, "New", "klaerung")]
LOG.clear()
D.collect(cfg)
assert not any(e[0] == "state" for e in LOG), LOG

# 3) Label entfernt → automatisch zurück auf Ready for Agent, Planungsläufe zurückgesetzt
ITEMS[:] = [it(7, "New", "")]
D.set_mem(P, 7, runs_PLAN=3)
D.collect(cfg)
assert ado.state[7] == "Ready for Agent" and D.mem(P, 7)["klaerung"] is False and D.mem(P, 7)["runs_PLAN"] == 0
# Ein normales Backlog-Ticket (nie in Klärung) bleibt unberührt
ITEMS[:] = [it(8, "New", "")]
LOG.clear()
D.collect(cfg)
assert not any(e[0] == "state" and e[1] == 8 for e in LOG)

# 4) Konfliktfreie Spuren: Bereiche bleiben bis zum Merge belegt (Standard), abschaltbar
D.eigene_prs = lambda p, i: [{"pullRequestId": 1}]
assert D.bereich_belegt({}, P, it(9, "In Review"), set()) is True
assert D.bereich_belegt({"bereich_bis_merge": False}, P, it(9, "In Review"), set()) is False

# 5) Lernen gebündelt: nicht während gearbeitet wird, wohl aber im Leerlauf bzw. zur Lernstunde; „sofort“ wie früher
arbeit = [{"phase": "UMSETZUNG"}]
assert D.lernen_jetzt({"lern_stunde": 99}, arbeit) is False
assert D.lernen_jetzt({"lern_stunde": 99}, []) is True
assert D.lernen_jetzt({"lern_stunde": 99, "lernen_takt": "sofort"}, arbeit) is True
from datetime import datetime
assert D.lernen_jetzt({"lern_stunde": datetime.now().hour}, arbeit) is True

# 6) Umsetzung bekommt den Hinweis „keine Rückfragen“, die Planung den Hinweis „alle Fragen jetzt“
quelle = open(D.__file__, encoding="utf-8").read()
assert "## Keine Rückfragen (Hinweis des Dispatchers)" in quelle and "Alle Fragen jetzt – danach keine mehr" in D.PLAN_HINWEIS

# 7) Antwort über „Braucht dich“ (Wizard) bzw. Telegram: Kommentar ins Ticket, Label klaerung weg → Host plant neu
D.zur_klaerung(P, 21, "T21")
sys.argv = ["bot.py", "SHOP"]
import bot
bot.ado = ado
bot.load_config = lambda: {"projects": [P]}
GESENDET = []
class TG:
    def send(s, t, chat_id=None, buttons=None): GESENDET.append(t)
LOG.clear()
assert bot.answer_item(TG(), 1, "Alex", "SHOP", 21, "F1: A\nF2: Empfehlung ok", quelle="VS Code") is True
assert "klaerung" not in ado.tags[21] and any(e[0] == "kommentar" and "F1: A" in e[2] for e in LOG)
ITEMS[:] = [it(21, "New", "")]
D.collect(cfg)
assert ado.state[21] == "Ready for Agent", ado.state
# Ein Ticket ohne needs-human/klaerung nimmt keine Antwort an (abgelaufen)
assert bot.answer_item(TG(), 1, "Alex", "SHOP", 22, "F1: A") is False
print("ALLE TESTS OK")
