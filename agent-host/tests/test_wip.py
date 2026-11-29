"""Jedes „Ready for Agent“ wird geplant: Der WIP „In Review“ bremst Planungen nicht mehr (Planen erzeugt keine PRs, und
die konfliktfreie Reihenfolge braucht die Bereiche aller Pläne). Begrenzt bleiben gleichzeitige Planungen (wip_planning)."""
import sys
sys.path.insert(0, sys.argv[1])
import hostlib
def it(wid, st):
    return {"id": wid, "fields": {"System.State": st, "System.Title": f"T{wid}", "System.Tags": "", "Custom.Agent": "dev-agent/host-1"}, "relations": []}
ITEMS = [it(1, "In Review"), it(2, "In Review"), it(3, "In Review"), it(4, "In Review"), it(10, "Ready for Agent")]
class FakeAdo:
    def wiql(s, *a, **k): return [i["id"] for i in ITEMS]
    def items(s, proj, ids): return ITEMS
    def me(s): return {"id": "x"}
    def active_prs(s, *a): return []
    def pr(s, *a): return {}
    def comments(s, *a, **k): return []
hostlib.Ado = FakeAdo
import dispatcher as D

# Dieser Test prüft den alten Ablauf (vor Flow v3); er bleibt per Schalter flow: alt erreichbar.
D.sitzung.aktiv = lambda cfg: False
cfg = {"projects": [{"project": "SHOP", "repo_id": "r"}], "wip_in_review": 3}
D.is_limited = lambda k: False
assert [j["wid"] for j in D.collect(cfg)[0] if j["phase"] == "PLAN"] == [10], "WIP In Review voll → trotzdem planen"
# Expedite zuerst
ITEMS.append({"id": 11, "fields": {"System.State": "Ready for Agent", "System.Title": "Bug", "System.Tags": "agentic; expedite",
              "Custom.Agent": None}, "relations": []})
plan = [j for j in D.collect(cfg)[0] if j["phase"] == "PLAN"]
assert [j["wid"] for j in plan] == [11, 10] and plan[0]["prio"] == D.PRIO["PLAN_EXPEDITE"], plan
# gleichzeitige Planungen bleiben begrenzt
ITEMS[:] = [it(20 + n, "Planning") for n in range(3)] + [it(30, "Ready for Agent")]
for n in range(3):
    ITEMS[n]["fields"]["Custom.Agent"] = "jemand-anders"
assert not [j for j in D.collect(cfg)[0] if j["phase"] == "PLAN"], "3 Items in Planung → keine weitere"
print("ALLE TESTS OK")
