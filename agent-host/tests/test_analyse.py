"""Analyse-Tickets (Label „Analyse“): eigener Job statt Plan/Umsetzung – Ergebnis als Kommentar, Ticket auf Done,
kurze Meldung; Schreibwerkzeuge und Git-Schreibbefehle gesperrt; bei offenen Fragen needs-human statt Done."""
import json
import sys
from contextlib import contextmanager
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import hostlib
UPD, KOMM, TAGS, MELD, CMD = [], [], [], [], []
ITEM = {"id": 7, "rev": 1, "fields": {"System.State": "Ready for Agent", "System.Title": "Wie skaliert der Import?",
                                     "System.Tags": "Analyse", "System.WorkItemType": "User Story",
                                     "System.Description": "Bitte prüfen, ob der CSV-Import 1 Mio. Zeilen schafft."},
        "relations": []}


class FakeAdo(hostlib.AdoFachlich):
    def item(s, proj, wid): return ITEM
    def items(s, proj, ids): return [ITEM] if 7 in ids else []
    def comments(s, proj, wid, top=20): return []
    def update_item(s, proj, wid, f, revision=None): UPD.append(f); ITEM["fields"].update(f)
    def add_comment(s, proj, wid, t): KOMM.append(t)
    def set_tags(s, proj, wid, add=(), remove=()): TAGS.append((tuple(add), tuple(remove)))


hostlib.Ado = FakeAdo
import dispatcher as D
import analyse
D.ado = FakeAdo()
D.notify = lambda t, b=None, projekt=None: MELD.append(t) or {}
D.notify_questions = lambda p, it, force=False: MELD.append("FRAGEN") or {}
D.set_running = lambda *a, **k: None
P = {"project": "SHOP", "path": "/nicht-da"}


@contextmanager
def fake_wt(p, ref, name, branch=None):
    assert branch is None, "Analyse legt keinen Branch an"
    wt = Path.home() / f"wt-{name}"
    wt.mkdir(parents=True, exist_ok=True)
    yield wt


D.worktree = fake_wt
D.git = lambda *a, **k: type("R", (), {"stdout": "", "returncode": 0})()
ANTWORT = {"text": "**Ja**, mit Streaming. Fundstelle `src/import.ts:42`.\nANALYSE_FERTIG"}


def lauf(cmd, cwd, lp, timeout, env=None, input_text=None):
    CMD.append(cmd)
    Path(lp).parent.mkdir(parents=True, exist_ok=True)
    Path(lp).write_text(json.dumps({"type": "result", "result": ANTWORT["text"], "is_error": False}) + "\n")
    return 0, None


D.run_logged = lauf

# 1) Erkennung über das Label (Groß-/Kleinschreibung egal, auch englisch/spanisch)
assert analyse.ist_analyse(ITEM, hostlib.has_tag)
assert analyse.ist_analyse({"fields": {"System.Tags": "analysis"}}, hostlib.has_tag)
assert not analyse.ist_analyse({"fields": {"System.Tags": "expedite"}}, hostlib.has_tag)

# 2) Analyse: Planning → Kommentar „🔎 Analyse“ ohne Marker → Done, Meldung; Sperren an Claude übergeben
analyse.job_analyse(D, {}, {"project": P, "wid": 7, "title": "T", "phase": "ANALYSE"})
assert UPD[0] == {"System.State": "Planning"} and UPD[-1] == {"System.State": "Closed"}, UPD
assert KOMM[-1].startswith("## 🔎 Analyse") and "ANALYSE_FERTIG" not in KOMM[-1] and "import.ts:42" in KOMM[-1]
assert any("Analyse fertig" in m for m in MELD)
gesperrt = CMD[-1][CMD[-1].index("--disallowedTools") + 1]
for w in ("Edit", "Write", "git push", "git commit", "git checkout"):
    assert w in gesperrt, w
assert "Label „Analyse“" in CMD[-1][CMD[-1].index("-p") + 1]

# 3) Offene Fragen: Kommentar mit Fragen, needs-human, Frage-Meldung – Ticket bleibt offen
ITEM["fields"]["System.State"] = "Ready for Agent"
UPD.clear(); KOMM.clear(); MELD.clear()
ANTWORT["text"] = ("## ❓ Offene Fragen\n\n### F1 – Datenquelle\n**Frage:** Welche Datei?\n**Optionen:**\n"
                   "- **A)** Export → Folge: schnell\n- **B)** API → Folge: aktuell\n\n**Empfehlung des Agenten:** A\n"
                   "WAITING_FOR_HUMAN")
analyse.job_analyse(D, {}, {"project": P, "wid": 7, "title": "T", "phase": "ANALYSE"})
assert {"System.State": "Closed"} not in UPD and TAGS[-1][0] == ("needs-human",) and MELD == ["FRAGEN"]
assert "WAITING_FOR_HUMAN" not in KOMM[-1] and "Offene Fragen" in KOMM[-1]

# 4) Dispatcher: Ready-for-Agent-Item mit Label „Analyse“ wird ein ANALYSE-Job, kein Plan; ohne Label: Plan
assert D.KIND.get("ANALYSE") == "claude" and "ANALYSE" in D.PHASE_LABEL and "ANALYSE" in D.PRIO
FakeAdo.offene_item_ids = lambda s, proj: [7]
FakeAdo.active_prs = lambda s, proj, repo: []
FakeAdo.me = lambda s: {"id": "me"}
ITEM["fields"].update({"System.State": "Ready for Agent", "System.Tags": "Analyse"})
cfg = {"projects": [dict(P, repo_id="r", repo="x")]}
jobs = D.collect(cfg)[0]
assert [(j["phase"], j["wid"]) for j in jobs if j.get("wid") == 7] == [("ANALYSE", 7)], jobs
ITEM["fields"]["System.State"] = "Planning"               # nach Antworten auf Rückfragen: Analyse läuft erneut
assert [j["phase"] for j in D.collect(cfg)[0] if j.get("wid") == 7] == ["ANALYSE"]
ITEM["fields"].update({"System.State": "Ready for Agent", "System.Tags": ""})
assert "ANALYSE" not in [j["phase"] for j in D.collect(cfg)[0] if j.get("wid") == 7]
print("ALLE TESTS OK")
