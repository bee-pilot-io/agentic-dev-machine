"""Fertig machen vor neu planen (2026-11-23: 15 Items „Active“ bei 2 Umsetzungsplätzen, 3 h nichts auf Done):
- Planung nur, solange geplante, nicht begonnene Items + laufende Planungen < max_geplant (expedite ausgenommen);
- ein Engpass bekommt für die Umsetzung einen Platz über max_impl_per_repo hinaus."""
import sys
from datetime import datetime
sys.path.insert(0, sys.argv[1])
import hostlib
def it(wid, st, tags="", agent="dev-agent/host-1", rels=()):
    return {"id": wid, "fields": {"System.State": st, "System.Title": f"T{wid}", "System.Tags": tags, "Custom.Agent": agent},
            "relations": list(rels)}
ITEMS = []
class FakeAdo(hostlib.AdoFachlich):
    def wiql(s, *a, **k): return [i["id"] for i in ITEMS]
    def items(s, proj, ids): return ITEMS
    def me(s): return {"id": "x"}
    def active_prs(s, *a): return []
    def pr(s, *a): raise RuntimeError("kein PR")
    def comments(s, *a, **k): return []
hostlib.Ado = FakeAdo
import dispatcher as D

# Dieser Test prüft den alten Ablauf (vor Flow v3); er bleibt per Schalter flow: alt erreichbar.
D.sitzung.aktiv = lambda cfg: False
D.is_limited = lambda k: False
D.notify = lambda *a, **k: None
cfg = {"projects": [{"project": "SHOP", "repo_id": "r", "path": "/nicht-da"}], "plan_pruefung": False}
plan = lambda: [j["wid"] for j in D.collect(cfg)[0] if j["phase"] == "PLAN"]

# 4 geplante, nicht begonnene Items → keine neue Planung
ITEMS[:] = [it(n, "Active") for n in (1, 2, 3, 4)] + [it(10, "Ready for Agent", agent=None)]
assert plan() == [], plan()
# Items, die auf einen offenen Vorgänger warten, zählen nicht (sie blockierten sonst die Planung im Leerlauf)
ITEMS[:] = [it(n, "Active", rels=[{"rel": "System.LinkTypes.Dependency-Reverse", "url": "x/99"}]) for n in (1, 2, 3, 4)] \
    + [it(99, "Active"), it(10, "Ready for Agent", agent=None)]
ITEMS[4]["relations"] = [{"rel": "ArtifactLink", "url": "vstfs:///Git/PullRequestId/p%2Fr%2F7", "attributes": {"name": "Pull Request"}}]
assert plan() == [10], plan()
ITEMS[:] = [it(n, "Active") for n in (1, 2, 3, 4)] + [it(10, "Ready for Agent", agent=None)]
# eines davon hat einen PR (begonnen) → wieder Platz
ITEMS[0]["relations"] = [{"rel": "ArtifactLink", "url": "vstfs:///Git/PullRequestId/p%2Fr%2F77", "attributes": {"name": "Pull Request"}}]
assert plan() == [10], plan()
# expedite plant trotzdem
ITEMS[0]["relations"] = []
ITEMS.append(it(11, "Ready for Agent", "expedite", agent=None))
assert plan() == [11], plan()

# Engpass-Platz: 2 Nacharbeiten laufen; normale Umsetzung wartet, Engpass-Umsetzung startet
D.running.clear()
P = {"project": "SHOP"}
for w in (1, 2):
    D.running[f"SHOP#{w}"] = {"job": {"phase": "NACHARBEIT", "project": P, "wid": w}, "kind": "claude",
                            "started": datetime.now().isoformat()}
c = {"slots": {"claude": 5}, "max_impl_per_repo": 2}
D.steht = lambda cfg, k: False
D.port_belegt = lambda *a: False
assert not D.can_start(c, {"phase": "UMSETZUNG", "project": P, "wid": 5, "engpass": 0})
assert D.can_start(c, {"phase": "UMSETZUNG", "project": P, "wid": 6, "engpass": 6})
D.running["SHOP#6"] = {"job": {"phase": "UMSETZUNG", "project": P, "wid": 6}, "kind": "claude", "started": datetime.now().isoformat()}
assert not D.can_start(c, {"phase": "UMSETZUNG", "project": P, "wid": 7, "engpass": 6}), "nur ein Extra-Platz"
# Fastlane: expedite bekommt ebenfalls einen Platz extra (Umsetzung und Nacharbeit)
D.running.pop("SHOP#6")
assert D.can_start(c, {"phase": "NACHARBEIT", "project": P, "wid": 8, "engpass": 0, "expedite": 1})
assert not D.can_start(c, {"phase": "NACHARBEIT", "project": P, "wid": 9, "engpass": 0, "expedite": 0})

# Fastlane: expedite steht bei gleicher Priorität vor Engpass und Rang
D.running.clear()
ITEMS[:] = [it(40, "Active"), it(41, "Active", "expedite"), it(42, "Active")]
jobs = [j for j in D.collect(dict(cfg, max_geplant=99))[0] if j["phase"] == "UMSETZUNG"]
assert [j["wid"] for j in jobs][0] == 41, [j["wid"] for j in jobs]

# Vorrang-Vererbung: wer ein expedite-Item über einen Bereich aufhält, bekommt ebenfalls Vorrang
# (über einen offenen Vorgänger: 41 = expedite wartet auf 42)
class FA2(FakeAdo):
    def items(s, proj, ids): return [i for i in ITEMS if i["id"] in ids] if len(ids) < len(ITEMS) else ITEMS
D.ado = FA2()
ITEMS[:] = [it(40, "Active"), it(41, "Active", "expedite", rels=[{"rel": "System.LinkTypes.Dependency-Reverse", "url": "x/42"}]),
            it(42, "Active")]
jobs = [j for j in D.collect(dict(cfg, max_geplant=99))[0] if j["phase"] == "UMSETZUNG"]
assert [j["wid"] for j in jobs] == [42, 40], [(j["wid"], j["expedite"]) for j in jobs]
assert jobs[0]["expedite"] == 1 and jobs[1]["expedite"] == 0

# Nah an Done: PR mit schon bestandenem Review geht in der CI-Schlange vor expedite
D.ado = FakeAdo()
D.set_mem(P, 51, bestanden_pr_501=True)
k = [{"prio": 1, "wid": 50, "expedite": 1, "engpass": 9}, {"prio": 1, "wid": 51, "fast_fertig": 1}]
k.sort(key=lambda j: D.job_schluessel(j, cfg))
assert [j["wid"] for j in k] == [51, 50]

# Wartezeit-Vorrang (2026-11-23: ein PR über 2 h ohne CI): wer ≥ 45 Min. wartet, geht vor fast_fertig,
# expedite und Engpass; unter den lange Wartenden der älteste zuerst; kurz Wartende behalten die alte Reihenfolge
jetzt = 1_000_000.0
k = [{"prio": 1, "wid": 60, "fast_fertig": 1, "wartet_seit": jetzt - 600},
     {"prio": 1, "wid": 61, "expedite": 1, "engpass": 9, "wartet_seit": jetzt - 1200},
     {"prio": 1, "wid": 62, "wartet_seit": jetzt - 3000},
     {"prio": 1, "wid": 63, "wartet_seit": jetzt - 9000},
     {"prio": 2, "wid": 64, "wartet_seit": jetzt - 99999}]
k.sort(key=lambda j: D.job_schluessel(j, cfg, jetzt))
assert [j["wid"] for j in k] == [63, 62, 60, 61, 64], [j["wid"] for j in k]
k.sort(key=lambda j: D.job_schluessel(j, dict(cfg, ci_warte_vorrang_min=999), jetzt))
assert [j["wid"] for j in k][:2] == [60, 61] and k[-1]["wid"] == 64, [j["wid"] for j in k]

# Die Warte-Uhr läuft je PR-Stand: gleicher Stand behält die Startzeit, neuer Stand (Nacharbeit) startet neu
assert D.ci_wartet_seit(P, 701, 3, jetzt=100.0) == 100.0
assert D.ci_wartet_seit(P, 701, 3, jetzt=500.0) == 100.0
assert D.ci_wartet_seit(P, 701, 4, jetzt=600.0) == 600.0
assert D.ci_wartet_seit(P, 702, 1, jetzt=600.0 + 4 * 86400) == 600.0 + 4 * 86400
assert "SHOP#701" not in hostlib.read_json("ci_warten") and "SHOP#702" in hostlib.read_json("ci_warten")

# Nacht-CI: nur in der eingestellten Stunde und einmal je Tag
class Uhr(datetime):
    @classmethod
    def now(cls, tz=None): return datetime(2026, 11, 24, 2, 5)
D.datetime = Uhr
pc = {"projects": [{"project": "SHOP", "ci": "scripts/ci.sh"}], "nacht_ci_stunde": 2}
assert [j["phase"] for j in D.nacht_ci_faellig(pc)] == ["NACHTCI"]
with hostlib.locked_json("nacht_ci") as n:
    n["SHOP"] = "2026-11-24"
assert D.nacht_ci_faellig(pc) == []
assert D.nacht_ci_faellig(dict(pc, nacht_ci_stunde=3)) == []
D.datetime = datetime
print("ALLE TESTS OK")
