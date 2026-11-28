"""Live-Stand im Tracker: Bei Linear meldet der Dispatcher Phase, Schritt und Restzeit an das Issue – nur bei Änderung,
höchstens einmal je Minute, und nach Jobende „kein Agent aktiv“ (geht auch bei langsamem Linear nicht verloren).
Bei ADO keine Meldung. Linear-Prompts bekommen die Zuordnung ADO → Linear/GitHub."""
import sys
import threading
import time
from datetime import datetime
sys.path.insert(0, sys.argv[1])
import hostlib
MELDUNGEN = []
BREMSE = threading.Event()


class Fake(hostlib.AdoFachlich):
    def fortschritt_melden(s, projekt, wid, text):
        BREMSE.wait(2)                                   # langsames Linear
        MELDUNGEN.append((projekt, wid, text))


hostlib.Ado = Fake
import dispatcher as D
D.ado = Fake()
(hostlib.HOST_DIR).mkdir(parents=True, exist_ok=True)
HY = hostlib.HOST_DIR / "host.yaml"


def warten(n):
    for _ in range(100):
        if len(MELDUNGEN) >= n and not D._TRACKER_FS["laeuft"]:
            return
        time.sleep(0.05)


x = dict(project="SHOP", wid=7, phase="Umsetzung", model="sonnet/medium", pr=12, ende_ts=time.time() + 600,
         started=datetime.now().isoformat(timespec="seconds"), fortschritt={"schritt": 3, "von": 7, "text": "Tests"})

# ADO: keine Meldung, kein Hinweis im Prompt
HY.write_text("tracker: ado\n")
D.tracker_fortschritt([x])
time.sleep(0.2)
assert MELDUNGEN == [] and D.tracker_hinweis({"project": "SHOP"}) == ""

# Linear: erste Meldung, dann bei gleichem Stand nichts, Jobende trotz laufendem Versand nicht verloren
HY.write_text("tracker: linear\n")
D.tracker_fortschritt([x])
D.tracker_fortschritt([x])                                # unverändert
D.tracker_fortschritt([])                                 # beendet, während die erste Meldung noch hängt
BREMSE.set()
warten(2)
assert [m[1] for m in MELDUNGEN] == [7, 7], MELDUNGEN
assert "Schritt 3/7: Tests" in MELDUNGEN[0][2] and "Pull Request #12" in MELDUNGEN[0][2]
assert "kein Agent aktiv" in MELDUNGEN[1][2] and all("<!-- agentic-fortschritt -->" in m[2] for m in MELDUNGEN)

# Neuer Schritt erst nach einer Minute erneut gemeldet
D.tracker_fortschritt([x])
warten(3)
x2 = dict(x, fortschritt={"schritt": 4, "von": 7, "text": "PR"})
D.tracker_fortschritt([x2])
time.sleep(0.2)
assert len(MELDUNGEN) == 3, "innerhalb einer Minute keine zweite Meldung"
D._TRACKER_FS["gemeldet"][("SHOP", 7)]["zeit"] -= 61
D.tracker_fortschritt([x2])
warten(4)
assert "Schritt 4/7" in MELDUNGEN[-1][2]

# Prompt-Zuordnung für Linear-Projekte
h = D.tracker_hinweis({"project": "SHOP", "linear_team": "WEB", "repo": "bee/web"})
assert "WEB-<n>" in h and "bee/web" in h and "flow pr anlegen" in h
assert D.fill("Projekt $PROJECT", {"project": "SHOP", "linear_team": "WEB"}).count("Linear + GitHub") == 1

# Linear-PRs: Ticket aus Branch feature/WEB-12-… bzw. Titel „WEB-12 …“; ADO-Muster bleiben gültig
LP = {"project": "SHOP", "linear_team": "WEB"}
assert D.pr_item_aus_namen({"sourceRefName": "refs/heads/feature/WEB-12-warenkorb", "title": "x"}, LP) == 12
assert D.pr_item_aus_namen({"sourceRefName": "refs/heads/bug/web-7", "title": "x"}, LP) == 7
assert D.pr_item_aus_namen({"sourceRefName": "refs/heads/x", "title": "WEB-31 Ergebnis speichern"}, LP) == 31
assert D.pr_item_aus_namen({"sourceRefName": "refs/heads/x", "title": "XTEN-31"}, LP) is None
assert D.pr_item_aus_namen({"sourceRefName": "refs/heads/feature/2727-x", "title": ""}) == 2727
assert D.pr_item_aus_namen({"sourceRefName": "refs/heads/feature/WEB-12-x", "title": ""}) is None
assert D._regelwerk_prs(LP) == [], "kein ADO-Regelwerk-Repo bei Linear"

# Beziehungen: Nummer am Ende der URL – ADO …/workItems/123, Linear …/TEAM/2 und (ältere Form) …/TEAM-2
assert D._rel_ids({"relations": [{"rel": "System.LinkTypes.Dependency-Forward", "url": "https://linear.app/_/issue/BLOG/2"},
                                 {"rel": "System.LinkTypes.Dependency-Forward", "url": "https://linear.app/_/issue/BLOG-3"},
                                 {"rel": "System.LinkTypes.Dependency-Forward", "url": "x/_apis/wit/workItems/123"}]},
                  "System.LinkTypes.Dependency-Forward") == [2, 3, 123]
print("ALLE TESTS OK")
