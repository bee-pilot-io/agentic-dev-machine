"""CI und Review parallel: Ein PR in Review bekommt CI- und Review-Job zugleich; Auto-Complete setzt, wer als
Zweiter grün wird. Erkenntnisse-PRs bleiben nacheinander. Zwei CI-Plätze laufen gleichzeitig."""
import json
import sys
from contextlib import contextmanager
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import hostlib
AUTO, POST, SPALTE, STATUS = [], [], [], {}
def it(wid, st):
    return {"id": wid, "fields": {"System.State": st, "System.Title": f"T{wid}", "System.Tags": "agentic",
            "Custom.Agent": "dev-agent/host-1", "Custom.AutonomyLevel": "Autonomous"}, "relations": []}
ITEMS = [it(1, "In Review"), it(2, "In Review")]
def pr(pid, wid, branch=None):
    return {"pullRequestId": pid, "createdBy": {"id": "me"}, "title": f"PR AB#{wid}",
            "sourceRefName": branch or f"refs/heads/feature/{wid}-x", "status": "active", "mergeStatus": "succeeded",
            "autoCompleteSetBy": None, "lastMergeSourceCommit": {"commitId": "c"}}
PRS = [pr(101, 1), pr(102, 2, "refs/heads/agenten/erkenntnisse")]
class FakeAdo:
    def wiql(s, *a, **k): return [i["id"] for i in ITEMS]
    def items(s, proj, ids): return [i for i in ITEMS if i["id"] in ids]
    def item(s, proj, wid): return next(i for i in ITEMS if i["id"] == wid)
    def me(s): return {"id": "me"}
    def active_prs(s, *a): return PRS
    def pr_work_items(s, proj, repo, pid): return [pid - 100]
    def last_iteration(s, *a): return 1
    def pr_statuses(s, proj, repo, pid):
        return [{"id": n, "context": {"genre": "bee-agent", "name": k}, "state": v, "iterationId": 1}
                for n, (k, v) in enumerate(STATUS.get(pid, {}).items())]
    def post_status(s, proj, repo, pid, name, state, desc, it):
        POST.append((pid, name, state)); STATUS.setdefault(pid, {})[name] = state
    def set_autocomplete(s, proj, repo, pid): AUTO.append(pid)
    def comments(s, *a, **k): return []
    def set_tags(s, *a, **k): pass
    def add_comment(s, *a): pass
    def update_item(s, *a): pass
    def pr_threads(s, *a): return []
hostlib.Ado = FakeAdo
import dispatcher as D

# Die Szenarien hier verwenden dieselbe PR-Iteration mehrfach. Im Betrieb bringt jede Nacharbeit einen neuen Commit
# (neue Iteration); der Wettlauf-Schutz (schon bewertete Iteration) wird deshalb vor jedem Szenario zurückgesetzt.
_job_review = D.job_review
def _job_review_frisch(cfg, job):
    if job.get("wid") and job.get("pr"):
        D.set_mem(job["project"], job["wid"], **{f"review_iter_pr_{job['pr']['pullRequestId']}": None})
    return _job_review(cfg, job)
D.job_review = _job_review_frisch
D.is_limited = lambda k: False
D.notify = lambda *a, **k: None
D.board_spalte = lambda p, wid, name: SPALTE.append((wid, name))
D.flow_waechter = lambda *a, **k: None
P = {"project": "SHOP", "repo_id": "r", "repo": "beispiel", "path": "/nicht-da", "ci": "scripts/ci.sh"}
cfg = {"projects": [P], "timeouts_min": {"CI": 1, "REVIEW": 1}}

# 1. Neuer Stand: CI und Review zugleich; Erkenntnisse-PR nur CI
jobs = D.collect(cfg)[0]
phasen = {(j["phase"], j["pr"]["pullRequestId"]) for j in jobs if j.get("pr")}
assert ("CI", 101) in phasen and ("REVIEW", 101) in phasen, phasen
assert ("REVIEW", 102) not in phasen, phasen
# Schalter aus → wie früher nacheinander
jobs = D.collect(dict(cfg, review_parallel_zur_ci=False))[0]
assert ("REVIEW", 101) not in {(j["phase"], j["pr"]["pullRequestId"]) for j in jobs if j.get("pr")}

# 2. CI wird zuerst grün, Review noch offen → kein Auto-Complete; danach Review bestanden → Auto-Complete
@contextmanager
def fake_wt(p, ref, name, branch=None):
    wt = Path.home() / f"wt-{name}"
    (wt / ".agent-rules" / "prompts").mkdir(parents=True, exist_ok=True)
    (wt / ".agent-rules" / "prompts" / "review-agent.md").write_text("Runde $ROUND PR $PR_ID")
    yield wt
D.worktree = fake_wt
D.ci_ref = lambda p, pr, branch: "x"
D.run_logged = lambda *a, **k: (0, None)
D.set_running = lambda *a, **k: None
D.backend = lambda cfg, kind: "abo"
def review_pass(cfg, phase, cmd, wt, lp, t, prompt, **k):
    (wt / "review-result.json").write_text(json.dumps({"verdict": "pass"}))
    return 0, None, ""
D.codex_lauf = review_pass
job = {"project": P, "pr": PRS[0], "iteration": 1, "wid": 1, "title": "T1", "phase": "CI"}
D.job_ci(cfg, job)
assert STATUS[101]["ci"] == "succeeded" and AUTO == [], AUTO
D.job_review(cfg, dict(job, phase="REVIEW"))
assert AUTO == [101] and (1, "Pull Request") in SPALTE, (AUTO, SPALTE)

# 3. Review zuerst bestanden, CI läuft noch → kein Auto-Complete; CI grün danach → Auto-Complete
AUTO.clear(); SPALTE.clear(); STATUS.clear()
D.job_review(cfg, dict(job, phase="REVIEW"))
assert STATUS[101]["review"] == "succeeded" and AUTO == [] and not SPALTE, (AUTO, SPALTE)
D.job_ci(cfg, job)
assert AUTO == [101] and (1, "Pull Request") in SPALTE, (AUTO, SPALTE)

# 4. Zwei CI-Plätze: zweiter PR-CI-Lauf startet neben dem ersten, ein dritter nicht
D.running.clear()
D.running["SHOP-CI-a"] = {"kind": "ci", "job": job}
c2 = dict(job, pr=dict(PRS[0], pullRequestId=103), wid=3)
assert D.can_start({"slots": {"ci": 2}}, c2)
D.running["SHOP-CI-b"] = {"kind": "ci", "job": c2}
assert not D.can_start({"slots": {"ci": 2}}, dict(job, pr=dict(PRS[0], pullRequestId=104), wid=4))
# 5. Listen-Konflikt selbst vereinigt: Review des Stands davor gilt, nur die CI läuft erneut
D.running.clear(); STATUS.clear(); POST.clear()
D.set_mem(P, 1, listenkonflikt_ok_pr_101=D._head(PRS[0]))
jobs = D.collect(cfg)[0]
phasen = {(j["phase"], j["pr"]["pullRequestId"]) for j in jobs if j.get("pr")}
assert ("CI", 101) in phasen and ("REVIEW", 101) not in phasen, phasen
assert (101, "review", "succeeded") in POST and (101, "ci", "succeeded") not in POST, POST
# 6. Review startet, während die CI desselben Items läuft; Nacharbeit wartet, solange das Review läuft
D.running.clear()
ci_job = {"project": P, "pr": PRS[0], "iteration": 1, "wid": 1, "title": "T1", "phase": "CI"}
rv_job = dict(ci_job, phase="REVIEW")
D.running[D.run_key(ci_job)] = {"kind": "ci", "job": ci_job}
assert D.run_key(rv_job) != D.run_key(ci_job)
assert D.can_start({"slots": {"ci": 2, "codex": 2}}, rv_job), "Review muss neben der CI desselben Items starten"
D.running[D.run_key(rv_job)] = {"kind": "codex", "job": rv_job}
assert not D.can_start({"slots": {"ci": 2, "codex": 2}}, rv_job), "kein zweites Review desselben Items"
na = {"project": P, "wid": 1, "title": "T1", "phase": "NACHARBEIT"}
assert not D.can_start({"slots": {"claude": 5}}, na), "Nacharbeit wartet auf das laufende Review"
del D.running[D.run_key(rv_job)]
D.running.pop(D.run_key(ci_job))
assert D.can_start({"slots": {"claude": 5}}, na)

# 7. Das Journal übernimmt den tatsächlich gestarteten Prüfer, auch bei einem Wechsel nach der Startmeldung.
protokoll = []
D.journal = lambda ereignis, **daten: protokoll.append((ereignis, daten))


def review_api(cfg, phase, cmd, wt, lp, t, prompt, **kw):
    assert "ursprüngliche Runde" in prompt and "PR-Thread" in prompt
    review_pass(cfg, phase, cmd, wt, lp, t, prompt)
    return 0, None, "API·opus/medium"


D.codex_lauf = review_api
D.job_review(cfg, rv_job)
assert [daten["pruefer"] for ereignis, daten in protokoll if ereignis == "review"] == ["API·opus/medium"]
# Lern-Jobs teilen einen Schlüssel je Projekt (ein Branch agenten/erkenntnisse)
l1 = {"project": P, "wid": 1, "phase": "LERNEN"}; l2 = {"project": P, "wid": 2, "phase": "LERNEN"}
assert D.run_key(l1) == D.run_key(l2)
print("ALLE TESTS OK")
