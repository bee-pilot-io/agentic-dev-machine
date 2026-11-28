"""ADO kann zwischen Board-Abfrage und Zustandsprüfung ein Ticket selbst schließen."""
import sys

sys.path.insert(0, sys.argv[1])
import hostlib


class FakeAdo(hostlib.Ado):
    def __init__(self):
        self.revisionen = {1: 11, 2: 10, 3: 11}
        self.zustaende = {1: "Closed", 2: "In Review", 3: "Active"}
        self.kommentare = []

    def me(self):
        return {"id": "me"}

    def item(self, projekt, wid):
        return {"rev": self.revisionen[wid], "fields": {"System.State": self.zustaende[wid]}}

    def req(self, methode, url, body, ctype):
        wid = int(url.split("/workitems/")[1].split("?")[0])
        assert methode == "PATCH" and ctype == "application/json-patch+json"
        assert body[0] == {"op": "test", "path": "/rev", "value": 10}, body
        if self.revisionen[wid] != body[0]["value"]:
            raise RuntimeError("ADO: Revision geändert")
        self.zustaende[wid] = body[1]["value"]
        self.revisionen[wid] += 1

    def add_comment(self, projekt, wid, text):
        self.kommentare.append(wid)


hostlib.Ado = FakeAdo
import dispatcher as D

P = {"project": "SHOP"}
protokoll = []
meldungen = []
D.journal = lambda ereignis, **daten: protokoll.append((ereignis, daten["item"]))
D.notify = lambda text, **kw: meldungen.append(text)
D.eigene_prs = lambda p, it: [{"status": "completed"}]

items = [{"id": wid, "rev": 10,
          "fields": {"System.State": "In Review", "Custom.Agent": "dev-agent/host-1"}}
         for wid in (1, 2, 3)]
D.state_check({"projects": [P]}, {"SHOP": items})

assert D.ado.zustaende == {1: "Closed", 2: "Closed", 3: "Active"}
assert D.ado.kommentare == [2]
assert protokoll == [("reparatur", 2)]
assert len(meldungen) == 1 and "AB#2" in meldungen[0]

# Linear: Agent-Ticket in fremdem Status („In Progress“ durch Linears GitHub-Automatik) → zurück in den Flow
D.ado.zustaende.update({4: "Active", 5: "Active", 6: "Active"})
D.ado.revisionen.update({4: 10, 5: 10, 6: 10})
D.ado.update_item = lambda proj, wid, f, revision=None: D.ado.zustaende.__setitem__(wid, f["System.State"])
PRS = {4: [{"status": "active"}], 5: [], 6: [{"status": "active"}]}
D.eigene_prs = lambda p, it: PRS[it["id"]]
protokoll.clear(); meldungen.clear()
fremd = [{"id": w, "rev": 10, "fields": {"System.State": "Active", "Custom.Agent": "dev-agent/host-1",
                                       "Linear.State": ls}} for w, ls in ((4, "In Progress"), (5, "In Progress"), (6, "Planned"))]
D.state_check({"projects": [P]}, {"SHOP": fremd})
assert D.ado.zustaende[4] == "In Review" and D.ado.zustaende[5] == "Active" and D.ado.zustaende[6] == "Active"
assert [w for _, w in protokoll] == [4, 5], protokoll
print("ALLE TESTS OK")
