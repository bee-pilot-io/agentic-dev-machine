"""Teile einer vom Menschen bestätigten Aufteilung gehen direkt auf „Ready for Agent“ (2026-11-23: sieben Teil-Stories
lagen nach „F1 = A“ in New und brauchten eine zweite Freigabe; Nachfolger standen still)."""
import sys
sys.path.insert(0, sys.argv[1])
import hostlib
UPD, KOMM = [], []
class FakeAdo:
    def me(s): return {"id": "me"}
    def update_item(s, proj, wid, fields): UPD.append((wid, fields))
    def add_comment(s, proj, wid, t): KOMM.append((wid, t))
hostlib.Ado = FakeAdo
import dispatcher as D
D.journal = lambda *a, **k: None
D.notify = lambda *a, **k: None
def it(wid, st, tags):
    return {"id": wid, "fields": {"System.State": st, "System.Tags": tags, "System.Title": f"T{wid}", "Custom.Agent": None}}
P = {"project": "SHOP", "repo_id": "r"}
items = [it(1, "New", "agentic; aus-aufteilung"), it(2, "New", "agentic"), it(3, "Ready for Agent", "aus-aufteilung")]
D.state_check({"projects": [P]}, {"SHOP": items})
assert UPD == [(1, {"System.State": "Ready for Agent"})], UPD
assert KOMM and KOMM[0][0] == 1 and "Aufteilung" in KOMM[0][1]
assert "Ready for Agent" in D.PLAN_HINWEIS and "aus-aufteilung" in D.PLAN_HINWEIS
print("ALLE TESTS OK")
