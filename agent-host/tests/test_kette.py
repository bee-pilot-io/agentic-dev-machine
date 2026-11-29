"""Ketten-Analyse: fällig bei geänderten offenen Items (Abstand), Links nur ergänzen ohne Zyklen, Rang mit expedite
vorn, Ketten-Kommentar nur bei Änderung."""
import sys, time
sys.path.insert(0, sys.argv[1])
import hostlib
REQ, UPD, KOMM = [], [], []
class FakeAdo:
    def req(s, method, url, body=None, ctype=None): REQ.append((url, body))
    def update_item(s, proj, wid, f): UPD.append((wid, f))
    def add_comment(s, proj, wid, t): KOMM.append((wid, t))
hostlib.Ado = FakeAdo
import dispatcher as D

# Dieser Test prüft den alten Ablauf (vor Flow v3); er bleibt per Schalter flow: alt erreichbar.
D.sitzung.aktiv = lambda cfg: False
D.push_recent = lambda *a: None
P = {"project": "SHOP"}
def it(wid, st="Ready for Agent", tags="", vor=(), rev=1):
    return {"id": wid, "rev": rev, "fields": {"System.State": st, "System.Tags": tags, "System.Title": f"T{wid}"},
            "relations": [{"rel": "System.LinkTypes.Dependency-Reverse", "url": f"x/{v}"} for v in vor]}
items = [it(1), it(2, vor=[1]), it(3, tags="expedite"), it(4, st="In Review")]
cfg = {}
# Fällig für offene, nicht umgesetzte Items. Item 4 ist nur als möglicher Vorgänger dabei.
j = D.kette_faellig(cfg, P, items)
assert j and j["phase"] == "KETTE" and sorted(j["ids"]) == [1, 2, 3, 4]
assert D.kette_faellig(cfg, P, items[3:]) is None
assert "AB#4 · In Review · T4 · Nur als Vorgänger" in D._kette_kontext(P, items)
with hostlib.locked_json("kette") as k:
    k["SHOP"] = {"stand": j["stand"], "zeit": time.time() - 3 * 3600}   # Standardabstand seit 2.2: 120 Min.
assert D.kette_faellig(cfg, P, items) is None, "gleicher Stand → nicht erneut"
assert D.kette_faellig(cfg, P, items[:3]) is not None, "Vorgänger ist aus Review verschwunden"
items[0]["rev"] = 2
assert D.kette_faellig(cfg, P, items) is None, "nur rev geändert (eigene Rang-/Kommentar-Änderung) → nicht erneut"
items[0]["fields"]["System.State"] = "Planning"
with hostlib.locked_json("kette") as k:
    k["SHOP"]["zeit"] = time.time()
assert D.kette_faellig(cfg, P, items) is None, "geändert, aber Mindestabstand"
with hostlib.locked_json("kette") as k:
    k["SHOP"]["zeit"] = time.time() - 3 * 3600
assert D.kette_faellig(cfg, P, items) is not None
items[0]["fields"]["System.State"] = "Ready for Agent"

# ausführen
erg = {"links": [{"vor": 2, "nach": 3, "grund": "nutzt X"}, {"vor": 3, "nach": 1, "grund": "Zyklus 1→2→3→1"},
                 {"vor": 1, "nach": 2}, {"vor": 9, "nach": 99}],
       "reihenfolge": [1, 2, 3],
       "schnittstellen": [{"item": 2, "text": "Nutzt Endpunkt /accounts von 1"}],
       "zu_gross": [{"item": 1, "vorschlag": "teilen"}]}
D.kette_ausfuehren(P, erg, items[:3])
assert [u for u, _ in REQ] == ["/SHOP/_apis/wit/workitems/3?api-version=7.1"], REQ          # nur 2→3; Zyklus/Doppelt/fremd nicht
assert [w for w, f in UPD] == [3, 1, 2], UPD                                               # expedite (3) vorn
assert {w for w, _ in KOMM} == {1, 2, 3} and "Endpunkt" in D.mem(P, 2)["kette_text"]
KOMM.clear()
D.kette_ausfuehren(P, {"reihenfolge": [1, 2, 3], "schnittstellen": [{"item": 2, "text": "Nutzt Endpunkt /accounts von 1"}],
                       "zu_gross": [{"item": 1, "vorschlag": "teilen"}]}, items[:3])
assert KOMM == [], "unverändert → kein neuer Kommentar"
D.kette_ausfuehren(P, {"reihenfolge": [1, 2, 3], "schnittstellen": [{"item": 2, "text": "Anders formuliert: nutzt /accounts"}]},
                   items[:3])
assert KOMM == [], "nur neu formuliert → kein neuer Kommentar (Kommentarflut 25.11.)"
UPD.clear()
for i, r in zip(items[:3], (1020, 1030, 1010)):
    i["fields"]["Microsoft.VSTS.Common.StackRank"] = r
D.kette_ausfuehren(P, {"reihenfolge": [1, 2, 3]}, items[:3])
assert UPD == [], "Rang unverändert → kein Update"

# ein Item/ein Item: Änderungen aus einem offenen PR als Grundlage für das nächste Item einplanen.
nacharbeit = it(5, st="Active", vor=[1])
nacharbeit["relations"].append({"rel": "ArtifactLink", "url": "vstfs:///Git/PullRequestId/p/r/10961"})
assert "AB#5 · Active · T5 · Nur als Vorgänger" in D._kette_kontext(P, [nacharbeit])
REQ.clear()
KOMM.clear()
D.kette_ausfuehren(P, {"links": [{"vor": 4, "nach": 2}, {"vor": 1, "nach": 4}, {"vor": 5, "nach": 1},
                                {"vor": 99, "nach": 3}],
                       "reihenfolge": [4, 5, 1, 2, 3],
                       "schnittstellen": [{"item": 4, "text": "Änderung am Vorgänger"}]}, items + [nacharbeit])
assert [(url, body[0]["value"]["url"].rsplit("/", 1)[-1]) for url, body in REQ] == [
    ("/SHOP/_apis/wit/workitems/2?api-version=7.1", "4")], REQ
assert not UPD and [wid for wid, _ in KOMM] == [2], (UPD, KOMM)
D.ado.items = lambda projekt, ids: [i for i in items if i["id"] in ids]
nachfolger = it(2, vor=[4])
assert not D.vorgaenger_fertig(P, nachfolger)
items[3]["fields"]["System.State"] = "Closed"
assert D.vorgaenger_fertig(P, nachfolger)
print("ALLE TESTS OK")
