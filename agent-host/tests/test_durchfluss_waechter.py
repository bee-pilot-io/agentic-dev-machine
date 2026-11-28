"""Durchfluss-Wächter: main rot erkennen, Stau vor dem Merge lösen, needs-human abräumen, Kennzahlen."""
import json
import sys
import time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import hostlib
hostlib.KENNZEICHNUNG = "Info von Agent:"
LOG = {"comments": [], "tags": [], "state": [], "status": [], "auto": [], "threads": [], "created": []}
ITEMS = {}
COMMENTS = {}
PRS = {}
THREADS = {}
REGEL = []
AEND = {}
MERGED = []
STATUS = {}
HEAD = {"main": "aaa"}
def item(wid, st, tags):
    ITEMS[wid] = {"id": wid, "fields": {"System.State": st, "System.Title": f"T{wid}", "System.Tags": tags,
                  "Custom.Agent": "dev-agent/host-1"}, "relations": []}
class FakeAdo(hostlib.AdoFachlich):
    def me(s): return {"id": "me"}
    def item(s, proj, wid): return ITEMS[wid]
    def update_item(s, proj, wid, f):
        LOG["state"].append((wid, f.get("System.State")))
        if "System.State" in f and wid in ITEMS: ITEMS[wid]["fields"]["System.State"] = f["System.State"]
    def set_tags(s, proj, wid, add=(), remove=()):
        LOG["tags"].append((wid, tuple(add), tuple(remove)))
        if wid in ITEMS:
            t = [x.strip() for x in ITEMS[wid]["fields"]["System.Tags"].split(";") if x.strip()]
            t = [x for x in t if x not in remove] + list(add)
            ITEMS[wid]["fields"]["System.Tags"] = "; ".join(t)
    def add_comment(s, proj, wid, text): LOG["comments"].append((wid, text))
    def comments(s, proj, wid, top=20): return [{"text": t} for t in COMMENTS.get(wid, [])]
    def create_item(s, proj, typ, f):
        LOG["created"].append(f["System.Title"]); return {"id": 900}
    def req(s, method, url, body=None, ctype=None):
        if "refs?filter=heads/main" in url: return {"value": [{"objectId": HEAD["main"]}]}
        if "/agentic-flow/pullrequests/" in url and "/iterations/" in url and url.split("?")[0].endswith("/changes"):
            pid = int(url.split("/pullrequests/")[1].split("/")[0]); return {"changeEntries": [{"item": {"path": x}} for x in AEND[pid]]}
        if "/agentic-flow/pullrequests/" in url and url.split("?")[0].endswith("/iterations"):
            return {"value": [{"id": 1}]}
        if "/agentic-flow/pullrequests/" in url and method == "PATCH":
            MERGED.append(int(url.split("/pullrequests/")[1].split("?")[0])); return {}
        if "/agentic-flow/pullrequests" in url:
            return {"value": REGEL}
        if "/_apis/git/pullrequests/" in url:
            pid = int(url.split("/pullrequests/")[1].split("?")[0]); return {"status": PRS.get(pid, {}).get("status", "active")}
        return {}
    def active_prs(s, *a): return [x for x in PRS.values() if x["status"] == "active"]
    def last_iteration(s, *a): return 1
    def pr_statuses(s, proj, repo, pid):
        return [{"id": n, "context": {"genre": "bee-agent", "name": k}, "state": v, "iterationId": 1}
                for n, (k, v) in enumerate(STATUS.get(pid, {}).items())]
    def post_status(s, proj, repo, pid, name, state, desc, it):
        LOG["status"].append((pid, name, state)); STATUS.setdefault(pid, {})[name] = state
    def pr_threads(s, proj, repo, pid): return THREADS.get(pid, [])
    def set_thread_status(s, proj, repo, pid, tid, st): LOG["threads"].append((pid, tid, st))
    def set_autocomplete(s, proj, repo, pid): LOG["auto"].append(pid)
    def pr_work_items(s, proj, repo, pid): return [pid - 100]
hostlib.Ado = FakeAdo
import dispatcher as D
NOTES = []
D.notify = lambda text, buttons=None, **k: NOTES.append((text, buttons))
P = {"project": "SHOP", "repo_id": "r", "repo": "beispiel", "mensch_reviewer_id": "human"}
cfg = {"projects": [P]}

# --- Signatur aus dem CI-Protokoll
lp = Path.home() / "ci.log"
lp.write_text("x\nfailed Beispiel.Tests.DocTests.AC1_Table(purpose: \"Build\") (10ms)\n✗ Step failed: Backend: tests (exit 2)\n")
sig = D.ci_signatur(lp)
assert sig == "Backend: tests :: Beispiel.Tests.DocTests.AC1_Table", sig
lp2 = Path.home() / "ci2.log"; lp2.write_text("✗ Step failed: Frontend: E2E (exit 1)\n")
assert D.ci_signatur(lp2) is None, "ohne Testnamen kein Schluss auf main"

# --- A: main rot – erster PR normal, zweiter PR mit gleichem Fehler → main rot, erster PR aus der Nacharbeit zurück
item(1, "Active", "agentic; changes-requested"); D.set_mem(P, 1, ci_failures=1)
item(2, "In Review", "agentic")
assert D.main_rot_pruefen(cfg, P, {"pullRequestId": 101}, 1, sig, lp) is False
assert D.main_rot_pruefen(cfg, P, {"pullRequestId": 102}, 2, sig, lp) is True
assert LOG["created"] and LOG["created"][0].startswith("main rot:"), LOG["created"]
assert ITEMS[1]["fields"]["System.State"] == "In Review" and "changes-requested" not in ITEMS[1]["fields"]["System.Tags"]
assert D.mem(P, 1)["ci_failures"] == 0
assert any("main ist rot" in n[0] for n in NOTES)
# dritter PR: offener Eintrag greift sofort
assert D.main_rot_pruefen(cfg, P, {"pullRequestId": 103}, 3, sig, lp) is True
# main ändert sich → CI der wartenden PRs neu (notSet), nicht doppelt beim selben Stand
HEAD["main"] = "bbb"
D.main_rot_neu_anstossen(cfg, P)
neu = {x[0] for x in LOG["status"] if x[1:] == ("ci", "notSet")}
assert neu == {101, 102, 103}, neu
LOG["status"].clear(); D.main_rot_neu_anstossen(cfg, P)
assert not LOG["status"], "gleicher main-Stand → kein erneutes Anstoßen"
# grün → Eintrag schrumpft, am Ende erledigt
item(900, "Active", "agentic; expedite; main-rot")
for pid in (101, 102, 103):
    D.main_rot_gruen(P, pid)
assert not D.read_json("main_rot")["offen"]
assert ITEMS[900]["fields"]["System.State"] == "Removed", "Bug ohne PR wird zurückgezogen, wenn main wieder grün ist"

# --- B: Stau vor dem Merge
PRS.clear(); STATUS.clear(); LOG["auto"].clear(); NOTES.clear()
PRS[110] = {"pullRequestId": 110, "status": "active", "createdBy": {"id": "me"}, "title": "PR AB#10", "mergeStatus": "succeeded",
            "autoCompleteSetBy": None, "reviewers": [{"id": "human", "vote": 0, "isRequired": True}]}
STATUS[110] = {"ci": "succeeded", "review": "succeeded"}
THREADS[110] = [{"id": 7, "status": "active", "comments": [{"commentType": "text", "author": {"id": "me"},
                 "content": "**Info von Agent:**\n\n## 🔍 Agent-Review: NICHT BESTANDEN – Runde 1"}]}]
TIDY = []
D.tidy_threads = lambda p, pid, v: TIDY.append((pid, v))
# Pflicht-Freigabe aus (Standard seit 24.11.): Pflicht-Reviewer wird optional, keine Anfrage an den Menschen
REQ = []
alt_req = FakeAdo.req
def req_mit_log(self, method, url, body=None, ctype=None):
    if "/reviewers/" in url: REQ.append((method, body))
    return alt_req(self, method, url, body, ctype)
FakeAdo.req = req_mit_log
D.ado = FakeAdo()
D.stau_vor_merge(cfg, P)
assert REQ == [("PUT", {"vote": 0, "isRequired": False})] and not NOTES and LOG["auto"] == [110], (REQ, NOTES)
assert TIDY == [(110, "pass")]
# Pflicht-Freigabe an: Anfrage mit Knopf
TIDY.clear(); LOG["auto"].clear(); D.read_json  # noqa
cfg = {"projects": [P], "menschliche_freigabe": True}
D.stau_vor_merge(cfg, P)
assert TIDY == [(110, "pass")] and LOG["auto"] == [110], (TIDY, LOG["auto"])
assert NOTES and NOTES[0][1][0][0]["callback_data"] == "pr_ok|SHOP|110", NOTES
NOTES.clear(); D.stau_vor_merge(cfg, P)
assert not NOTES, "gleicher Stand: keine zweite Erinnerung binnen 4 h"
cfg = {"projects": [P]}
# Thread eines Menschen → Meldung ohne Freigabe-Knopf
PRS[111] = dict(PRS[110], pullRequestId=111, reviewers=[]); STATUS[111] = dict(STATUS[110])
THREADS[111] = [{"id": 8, "status": "active", "comments": [{"commentType": "text", "author": {"id": "me"}, "content": "Bitte X ändern"}]}]
D.stau_vor_merge(cfg, P)
assert any("offene Kommentare von Menschen" in n[0] and n[1] is None for n in NOTES), NOTES

# --- C: needs-human abräumen
item(20, "Active", "agentic; needs-human")
COMMENTS[20] = ["**Info von Agent:**\n\n— im Auftrag von Alex via Telegram: 4 Minuten", "**Info von Agent:**\n\nFrage: …"]
item(21, "Active", "agentic; needs-human; blocked")
COMMENTS[21] = ["**Info von Agent:**\n\nWie weiter? 1. Ich merge PR 10969 …"]
PRS[10969] = {"status": "completed", "pullRequestId": 10969, "createdBy": {"id": "x"}}
item(22, "Planning", "agentic; needs-human")
COMMENTS[22] = ["**Info von Agent:**\n\nFragen F1 …"]
item(23, "Active", "agentic; needs-human")
COMMENTS[23] = ["Nimm Variante B.", "**Info von Agent:**\n\nFrage …"]
item(24, "Active", "agentic; needs-human; blocked")
COMMENTS[24] = ["**Info von Agent:**\n\nTicket-Lotse: Der Vertrag wartet im Regelwerk auf deine Freigabe (Regelwerk-PR) …"]
item(25, "Active", "agentic; blocked")
item(26, "Active", "agentic; blocked")
REGEL[:] = [{"pullRequestId": 994, "title": "Vertrag Teil 2 (AB#24)", "status": "completed"},
            {"pullRequestId": 992, "title": "AsyncAPI Teil 1 (AB#25)", "status": "completed"},
            {"pullRequestId": 993, "title": "Vertrag (AB#26)", "status": "active"}]
D.needs_human_abraeumen(cfg, P, [ITEMS[w] for w in (20, 21, 22, 23, 24, 25, 26)])
assert "needs-human" not in ITEMS[24]["fields"]["System.Tags"] and "blocked" not in ITEMS[24]["fields"]["System.Tags"]
assert "blocked" not in ITEMS[25]["fields"]["System.Tags"], "blocked wegen gemergtem Regelwerk-PR"
assert "blocked" in ITEMS[26]["fields"]["System.Tags"], "Regelwerk-PR noch offen → bleibt blocked"
tags = {w: ITEMS[w]["fields"]["System.Tags"] for w in (20, 21, 22, 23)}
assert "needs-human" not in tags[20], tags
assert "needs-human" in tags[23], "Kommentar eines Menschen ist keine Antwort: needs-human ist auch sein Stopp-Signal"
assert "needs-human" not in tags[21] and "blocked" not in tags[21], tags
assert "needs-human" in tags[22], "offene Frage ohne Antwort bleibt"

# --- D: Kennzahlen aus dem Journal
jd = Path.home() / "agent-host" / "journal"; jd.mkdir(parents=True, exist_ok=True)
jetzt = D.datetime.now().isoformat(timespec="seconds")
with open(jd / f"{D.datetime.now():%Y-%m}.jsonl", "a") as f:
    for e in ({"ereignis": "gemerged"}, {"ereignis": "job_ende", "phase": "CI", "dauer_s": 300},
              {"ereignis": "job_ende", "phase": "CI", "dauer_s": 500, "fehler": "x"}, {"ereignis": "review", "urteil": "pass"},
              {"ereignis": "doku_konflikt", "ergebnis": "listen"}):
        f.write(json.dumps(dict(e, zeit=jetzt)) + "\n")
rot = Path.home() / "rot.log"; rot.write_text("✗ Step failed: X (exit 1)\n")
gruen = Path.home() / "gruen.log"; gruen.write_text("✓ All checks passed.\n")
with open(jd / f"{D.datetime.now():%Y-%m}.jsonl", "a") as f:
    f.write(json.dumps({"zeit": jetzt, "ereignis": "job_ende", "phase": "CI", "dauer_s": 100, "log": str(rot)}) + "\n")
    f.write(json.dumps({"zeit": jetzt, "ereignis": "job_ende", "phase": "CI", "dauer_s": 100, "log": str(gruen)}) + "\n")
k = D.durchfluss_kennzahlen(1)
assert k["done"] == 1 and k["ci_laeufe"] == 4 and k["ci_rot"] == 1 and k["review_pass"] == 1 and k["konflikte_geloest"] == 1, k
# CI-Schlange: alte ci_warten-Einträge ohne Platz in der Schlange lösen keinen Alarm aus
NOTES.clear()
with D.locked_json("ci_warten", default={}) as w:
    w["SHOP#500"] = {"iteration": 1, "seit": time.time() - 3 * 3600}
D.status_update(queue=[])
D.kennzahlen_pruefen({"projects": [P]}, {"SHOP": []})
assert not any("wartet seit" in n[0] for n in NOTES), NOTES
D.status_update(queue=["CI · SHOP · PR 500 · Titel"])
D.kennzahlen_pruefen({"projects": [P]}, {"SHOP": []})
assert any("wartet seit" in n[0] for n in NOTES), NOTES
# --- Vertrags-PRs des Agenten (nur specs/api/) ohne Freigabe mergen, sonst nicht
NOTES.clear()
basis = {"status": "active", "createdBy": {"id": "me"}, "mergeStatus": "succeeded", "lastMergeSourceCommit": {"commitId": "x"}}
REGEL[:] = [dict(basis, pullRequestId=1, title="Info von Agent: OpenAPI-Vertrag Teil 3 "),
            dict(basis, pullRequestId=2, title="Info von Agent: Spec-Änderung (AB#1)"),
            dict(basis, pullRequestId=3, title="Vertrag von Hand (AB#2)", description="Bitte mergen"),
            dict(basis, pullRequestId=4, title="Info von Agent: Vertrag mit Konflikt (AB#3)", mergeStatus="conflicts"),
            dict(basis, pullRequestId=5, title="Regel: Submodul-Zeiger", description="**Info von Agent:**\n\nRegeltext"),
            dict(basis, pullRequestId=6, title="Regel: von Hand", description="Alex’ eigene Regel")]
AEND.update({1: ["/specs/api/openapi.yaml"], 2: ["/specs/api/openapi.yaml", "/specs/partner-api/api-v1.md"],
             3: ["/specs/api/openapi.yaml"], 4: ["/specs/api/asyncapi.yaml"],
             5: ["/flow/03-dev-agent.md", "/prompts/dev-agent.md"], 6: ["/flow/00-grundsaetze.md"]})
D.vertrag_prs_mergen({}, P)
assert MERGED == [1, 5], MERGED
assert any("Vertrag gemergt" in n[0] for n in NOTES) and any("Regel gemergt" in n[0] for n in NOTES)
MERGED.clear(); D.vertrag_prs_mergen({"regel_automerge": False}, P)
assert MERGED == [1], "Schalter regel_automerge aus: nur Verträge"
MERGED.clear(); D.vertrag_prs_mergen({"vertrag_automerge": False}, P)
assert not MERGED
print("ALLE TESTS OK")
