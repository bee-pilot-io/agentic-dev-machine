"""Mehrere Host-Projekte in einem ADO-Projekt (je Team ein Board): Schlüssel → ADO-Projekt, Bereichsfilter, Items im Bereich."""
import json
import sys
sys.path.insert(0, sys.argv[1])
import hostlib as H

# Registrierung wie load_config
H.ADO_ALIAS.clear(); H.BEREICH.clear()
H.ADO_ALIAS["bee-pilot-website"] = "bee-pilot.io"
H.BEREICH["bee-pilot-website"] = ("bee-pilot.io\\Website Team", True)
H.BEREICH["bee-pilot.io"] = ("bee-pilot.io", False)

# 1 Pfade: Schlüssel wird zum ADO-Projekt, andere Pfade bleiben
assert H._ado_pfad("/bee-pilot-website/_apis/wit/wiql?api-version=7.1") == "/bee-pilot.io/_apis/wit/wiql?api-version=7.1"
assert H._ado_pfad("/_apis/projects/bee-pilot-website?api-version=7.1") == "/_apis/projects/bee-pilot.io?api-version=7.1"
assert H._ado_pfad("/webshop.example/_apis/wit/workitems/1") == "/webshop.example/_apis/wit/workitems/1"
assert H._ado_pfad("/_apis/connectionData") == "/_apis/connectionData"
assert H.ado_projekt("bee-pilot-website") == "bee-pilot.io" and H.ado_projekt("webshop.example") == "webshop.example"

# 2 WIQL: Website-Team UNDER seinem Bereich, Haupt-Team exakt auf dem Wurzelbereich, fremde Projekte unverändert
w = H.wiql_bereich("bee-pilot-website", "SELECT [System.Id] FROM WorkItems WHERE [System.TeamProject] = 'bee-pilot-website' AND [System.State] = 'New'")
assert "[System.TeamProject] = 'bee-pilot.io' AND [System.AreaPath] UNDER 'bee-pilot.io\\Website Team'" in w, w
w = H.wiql_bereich("bee-pilot.io", "SELECT [System.Id] FROM WorkItems WHERE [System.TeamProject]='bee-pilot.io'")
assert "[System.AreaPath] = 'bee-pilot.io'" in w, w
w = H.wiql_bereich("bee-pilot-website", "SELECT [System.Id] FROM WorkItemLinks WHERE ([Source].[System.TeamProject] = 'bee-pilot-website' AND x)")
assert "[Source].[System.AreaPath] UNDER" in w and "[Source].[System.TeamProject] = 'bee-pilot.io'" in w, w
t = "SELECT [System.Id] FROM WorkItems WHERE [System.TeamProject] = 'webshop.example'"
assert H.wiql_bereich("webshop.example", t) == t

# 3 Ado-Client: Anfragen gehen an das echte Projekt, neue Items landen im Bereich des Teams
gesendet = []
class FakeAdo(H.Ado):
    def __init__(self):
        self.auth, self._me = "x", None
H.urllib.request.urlopen = None
def fake_req(self, method, url, body=None, ctype="application/json"):
    gesendet.append((method, H.ORG_URL + H._ado_pfad(url) if not url.startswith("http") else url, body))
    return {"workItems": [{"id": 7}]} if "wiql" in url else {"id": 8}
FakeAdo.req_roh = H.Ado.req
a = FakeAdo()
# echten req mit gefälschtem urlopen prüfen
class Resp:
    def __init__(self, d): self.d = d
    def __enter__(self): return self
    def __exit__(self, *a): pass
    def read(self): return json.dumps(self.d).encode()
def urlopen(r, timeout=60):
    gesendet.append((r.get_method(), r.full_url, json.loads(r.data) if r.data else None))
    return Resp({"workItems": [{"id": 7}]} if "wiql" in r.full_url else {"id": 8})
H.urllib.request.urlopen = urlopen
assert a.wiql("bee-pilot-website", "SELECT [System.Id] FROM WorkItems WHERE [System.TeamProject] = 'bee-pilot-website'") == [7]
m, url, body = gesendet[-1]
assert "/bee-pilot.io/_apis/wit/wiql" in url and "UNDER 'bee-pilot.io\\Website Team'" in body["query"], (url, body)
a.create_item("bee-pilot-website", "Bug", {"System.Title": "t"})
m, url, body = gesendet[-1]
assert "/bee-pilot.io/_apis/wit/workitems/$Bug" in url, url
assert {"op": "add", "path": "/fields/System.AreaPath", "value": "bee-pilot.io\\Website Team"} in body, body
a.create_item("webshop.example", "Bug", {"System.Title": "t"})
assert not any(o["path"] == "/fields/System.AreaPath" for o in gesendet[-1][2])

# 4 Links zeigen auf das echte Projekt
assert "/bee-pilot.io/_workitems/edit/5" in H.item_link("bee-pilot-website", 5)
assert "/bee-pilot.io/_git/website/pullrequest/3" in H.pr_link("bee-pilot-website", "website", 3)
print("ALLE TESTS OK")
