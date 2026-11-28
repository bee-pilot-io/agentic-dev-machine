import sys, os, json
from datetime import datetime, timedelta
sys.path.insert(0, sys.argv[1])
import hostlib
class FakeAdo:
    def __init__(s): s.items_={}; s.comments_=[]; s.tagops=[]
    def __getattr__(s, n): raise AttributeError(n)
    def items(s, proj, ids): return [s.items_[i] for i in ids]
    def item(s, proj, wid): return s.items_[wid]
    def comments(s, proj, wid, top=5): return [{"text": "⛔ Agent-Host: Job abgebrochen – Zeitlimit"}]
    def add_comment(s, proj, wid, t): s.comments_.append((wid, t))
    def set_tags(s, proj, wid, add=(), remove=()):
        s.tagops.append((wid, tuple(add), tuple(remove)))
        f = s.items_[wid]["fields"]; tags = [t for t in (f.get("System.Tags") or "").split("; ") if t]
        tags = [t for t in tags if t not in remove] + list(add); f["System.Tags"] = "; ".join(tags)
hostlib.Ado = FakeAdo
import dispatcher as D
ado = D.ado
sent = []
D.notify = lambda text, buttons=None, projekt=None: sent.append(text) or {}
D.journal = lambda *a, **k: None
D.push_recent = lambda *a: None
D.lotse_anfordern = lambda *a, **k: False   # Lotse: eigener Test (test_lotse.py)
P = {"project": "SHOP"}
def it(wid, state, tags, vor=()):
    return {"id": wid, "fields": {"System.State": state, "System.Tags": tags, "System.Title": f"T{wid}",
            "Custom.Agent": "dev-agent/host-1"},
            "relations": [{"rel": "System.LinkTypes.Dependency-Reverse", "url": f"x/{v}"} for v in vor]}
ado.items_ = {1: it(1, "Active", ""), 2: it(2, "Planning", "agentic; blocked", vor=[1]),
              3: it(3, "Active", "blocked"), 4: it(4, "Active", "blocked"), 5: it(5, "Active", "blocked")}
cfg = {"projects": [P]}
items = lambda: {"SHOP": list(ado.items_.values())}
D.set_mem(P, 4, blocked_art="mensch")
alt = (datetime.now().astimezone() - timedelta(hours=3)).isoformat()
D.set_mem(P, 5, blocked_art="dispatcher", blocked_seit=alt)

# Runde 1: Vorgänger 1 offen → 2 bleibt blockiert, still; 3 neu gesehen (Frist 1 h) bleibt; 4 Mensch bleibt; 5 nach 3 h → neu
D.blocker_pruefung(cfg, items())
assert "blocked" in ado.items_[2]["fields"]["System.Tags"], "2 sollte warten"
assert D.mem(P, 2)["wartet_auf"] == [1]
assert "blocked" in ado.items_[3]["fields"]["System.Tags"]
assert "blocked" in ado.items_[4]["fields"]["System.Tags"]
assert "blocked" not in ado.items_[5]["fields"]["System.Tags"] and D.mem(P, 5)["blocker_versuche"] == 1
assert not sent, sent
# Runde 2: Vorgänger geschlossen → 2 sofort frei, kein Fehlversuch
ado.items_[1]["fields"]["System.State"] = "Closed"
D.blocker_pruefung(cfg, items())
assert "blocked" not in ado.items_[2]["fields"]["System.Tags"] and D.mem(P, 2)["blocker_versuche"] == 0
assert any(w == 2 and "Vorgänger #1 abgeschlossen" in t for w, t in ado.comments_)
# 5 erneut blockiert (dispatcher), 2. Versuch nach 2 h, danach Eskalation
for runde, stunden in ((2, 2.1), (3, 4.1)):
    ado.items_[5]["fields"]["System.Tags"] = "blocked"
    D.set_mem(P, 5, blocked_art="dispatcher", blocked_seit=(datetime.now().astimezone() - timedelta(hours=stunden)).isoformat())
    D.blocker_pruefung(cfg, items())
    if runde == 2:
        assert "blocked" not in ado.items_[5]["fields"]["System.Tags"] and D.mem(P, 5)["blocker_versuche"] == 2
assert "blocked" in ado.items_[5]["fields"]["System.Tags"] and D.mem(P, 5)["blocker_eskaliert"]
assert len(sent) == 1 and "braucht dich" in sent[0]
D.blocker_pruefung(cfg, items()); assert len(sent) == 1, "nur einmal melden"
assert D.wartet_auf_mensch(P, ado.items_[5]) and D.wartet_auf_mensch(P, ado.items_[4]) and not D.wartet_auf_mensch(P, ado.items_[3])
print("ALLE TESTS OK")
