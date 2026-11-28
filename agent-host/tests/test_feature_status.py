"""Feature-Status (24.11.): Item gestartet → Feature Active; letztes Item Done → Resolved mit Abschlusskommentar;
neues offenes Item unter einem Resolved-Feature → wieder Active."""
import sys
sys.path.insert(0, sys.argv[1])
import hostlib
ITEMS, KOMMENTARE, PAARE, STATES = {}, [], [], []
def it(wid, typ, st, titel="T", prs=()):
    ITEMS[wid] = {"id": wid, "fields": {"System.WorkItemType": typ, "System.State": st, "System.Title": titel},
                  "relations": [{"rel": "ArtifactLink", "url": f"vstfs:///Git/PullRequestId/x%2Fy%2F{n}"} for n in prs]}
class FakeAdo:
    def req(self, method, url, body=None, ctype=None):
        return {"workItemRelations": [{"source": None, "target": {"id": f}} for f, _ in PAARE]
                + [{"source": {"id": f}, "target": {"id": k}} for f, k in PAARE]}
    def items(self, proj, ids): return [ITEMS[i] for i in ids if i in ITEMS]
    def update_item(self, proj, wid, f):
        STATES.append((wid, f["System.State"])); ITEMS[wid]["fields"]["System.State"] = f["System.State"]
    def add_comment(self, proj, wid, text): KOMMENTARE.append((wid, text))
hostlib.Ado = FakeAdo
import dispatcher as D
D.notify = lambda *a, **k: None
P = {"project": "SHOP"}
# Feature 1: ein Item in Arbeit → Active
it(1, "Feature", "New", "Konto"); it(11, "User Story", "Active"); it(12, "User Story", "New")
# Feature 2: alle Items Closed (eines Removed) → Resolved mit Kommentar und PR-Nummern
it(2, "Feature", "New", "Branding"); it(21, "User Story", "Closed", "Logo", prs=[10950]); it(22, "Bug", "Closed", "Farbe")
it(23, "User Story", "Removed")
# Feature 3: nur New/Ready → bleibt New
it(3, "Feature", "New"); it(31, "User Story", "Ready for Agent")
# Feature 4: Resolved, neues offenes Item → wieder Active
it(4, "Feature", "Resolved"); it(41, "User Story", "Closed"); it(42, "User Story", "New")
# Feature 5: schon Active, alle Closed → Resolved (ohne Zwischenschritt)
it(5, "Feature", "Active"); it(51, "User Story", "Closed")
PAARE[:] = [(1, 11), (1, 12), (2, 21), (2, 22), (2, 23), (3, 31), (4, 41), (4, 42), (5, 51)]
D.feature_status({}, P)
st = {w: ITEMS[w]["fields"]["System.State"] for w in (1, 2, 3, 4, 5)}
assert st == {1: "Active", 2: "Resolved", 3: "New", 4: "Active", 5: "Resolved"}, st
assert (2, "Active") in STATES and STATES.index((2, "Active")) < STATES.index((2, "Resolved")), STATES
abschluss = [t for w, t in KOMMENTARE if w == 2][0]
assert "Feature abgeschlossen" in abschluss and "AB#21 Logo (PR 10950)" in abschluss and "AB#22 Farbe" in abschluss \
    and "AB#23" not in abschluss, abschluss
# zweiter Lauf: nichts mehr zu tun
STATES.clear(); KOMMENTARE.clear()
D.feature_status({}, P)
assert not STATES and not KOMMENTARE, (STATES, KOMMENTARE)
# Schalter aus
ITEMS[3]["fields"]["System.State"] = "New"; ITEMS[31]["fields"]["System.State"] = "Active"
D.feature_status({"feature_status": False}, P)
assert ITEMS[3]["fields"]["System.State"] == "New"
print("ALLE TESTS OK")
