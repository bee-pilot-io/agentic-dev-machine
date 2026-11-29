"""Gleichmäßiger Flow (2026-11-23: 11 Items in „In Development“, keines bearbeitbar):
1. Engpass: Items mit vielen (transitiven) Nachfolgern werden bei gleicher Priorität zuerst bedient.
2. Vorab-Tor: CI/Review erst nach befundfreiem Vorab-Review des aktuellen Commits; nach bestandenem Review nicht mehr.
3. Vorab-Befunde → Nacharbeit ohne Review-Runde; CI-Status „failed“ verhindert Endlosschleifen.
4. Review-Runden: Runde = nicht bestandene Reviews + 1 (Re-Review nach „bestanden“ ist keine neue Runde).
5. Vorausplanung begrenzt: ab max_vorausgeplant wartenden Items keine weiteren Ketten-Items planen.
6. Leerlauf-Meldung mit Engpass und Freigabe-Kandidaten, gleiche Lage nur einmal."""
import json
import sys
from contextlib import contextmanager, nullcontext
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import hostlib


def rel(art, wid):
    return {"rel": f"System.LinkTypes.Dependency-{art}", "url": f"https://x/_apis/wit/workItems/{wid}"}


def it(wid, st, tags="", vor=(), nach=()):
    return {"id": wid, "fields": {"System.State": st, "System.Title": f"T{wid}", "System.Tags": tags,
                                  "Custom.Agent": "dev-agent/host-1", "Custom.AutonomyLevel": "Autonomous"},
            "relations": [rel("Reverse", v) for v in vor] + [rel("Forward", n) for n in nach]}


# Kette: 1 (In Review) → 2 → 3 → 4 ; 5 Ready ohne Vorgänger ; 6 Ready mit offenem Vorgänger 1 ; 7 New ohne Vorgänger
ITEMS = [it(1, "In Review", nach=[2]), it(2, "Active", vor=[1], nach=[3]), it(3, "Active", vor=[2], nach=[4]),
         it(4, "Active", vor=[3]), it(5, "Ready for Agent"), it(6, "Ready for Agent", vor=[1]), it(7, "New")]


def pr(pid, wid, head="c1", ref=None):
    return {"pullRequestId": pid, "createdBy": {"id": "me"}, "title": f"PR AB#{wid}", "mergeStatus": "succeeded",
            "sourceRefName": ref or f"refs/heads/feature/{wid}-x", "status": "active", "autoCompleteSetBy": None,
            "lastMergeSourceCommit": {"commitId": head}}


PRS = [pr(101, 1)]
STATUS = []
POSTED, KOMMENTARE, TAGS, UPDATES = [], [], [], []


class FakeAdo:
    def wiql(s, *a, **k): return [i["id"] for i in ITEMS]
    def items(s, proj, ids): return [i for i in ITEMS if i["id"] in ids]
    def item(s, proj, wid): return next(i for i in ITEMS if i["id"] == wid)
    def me(s): return {"id": "me"}
    def active_prs(s, *a): return PRS
    def pr_work_items(s, proj, repo, pid): return [1]
    def last_iteration(s, *a): return 1
    def pr_statuses(s, *a): return STATUS
    def post_status(s, proj, repo, pid, name, state, desc, it_id): POSTED.append((name, state, desc))
    def add_comment(s, proj, wid, text): KOMMENTARE.append((wid, text))
    def set_tags(s, proj, wid, add=(), remove=()): TAGS.append((wid, tuple(add)))
    def update_item(s, proj, wid, felder): UPDATES.append((wid, felder))


hostlib.Ado = FakeAdo
import dispatcher as D

# Dieser Test prüft den alten Ablauf (vor Flow v3); er bleibt per Schalter flow: alt erreichbar.
D.sitzung.aktiv = lambda cfg: False

# Die Szenarien hier verwenden dieselbe PR-Iteration mehrfach. Im Betrieb bringt jede Nacharbeit einen neuen Commit
# (neue Iteration); der Wettlauf-Schutz (schon bewertete Iteration) wird deshalb vor jedem Szenario zurückgesetzt.
_job_review = D.job_review
def _job_review_frisch(cfg, job):
    if job.get("wid") and job.get("pr"):
        D.set_mem(job["project"], job["wid"], **{f"review_iter_pr_{job['pr']['pullRequestId']}": None})
    return _job_review(cfg, job)
D.job_review = _job_review_frisch
D.is_limited = lambda k: False
MELDUNGEN = []
D.notify = lambda text, buttons=None, projekt=None: MELDUNGEN.append((text, buttons))
P = {"project": "SHOP", "repo_id": "r", "repo": "beispiel", "path": "/tmp"}
cfg = {"projects": [P], "wip_in_review": 9, "vorab_tor": True, "ketten_analyse": False}   # Vorab-Tor optional; Kette eigener Test

# 1. Engpass transitiv
e = D.engpass_zaehlen(ITEMS)
assert e[1] == 4 and e[2] == 2 and e[3] == 1 and e[4] == 0 and e[5] == 0, e

# 2. Vorab-Tor: neuer PR ohne Vorab → VORAB, nicht CI
jobs, _ = D.collect(cfg)
pr_jobs = [j for j in jobs if j.get("pr")]
assert [j["phase"] for j in pr_jobs] == ["VORAB"], pr_jobs
assert pr_jobs[0]["engpass"] == 4
# Vorab ok für genau diesen Commit → CI und (seit 2026-11-24 parallel) Review
D.set_mem(P, 1, vorab_ok_pr_101="c1")
assert [j["phase"] for j in D.collect(cfg)[0] if j.get("pr")] == ["CI", "REVIEW"]
# neuer Commit → wieder Vorab
PRS[0] = pr(101, 1, head="c2")
assert [j["phase"] for j in D.collect(cfg)[0] if j.get("pr")] == ["VORAB"]
# Review war schon bestanden (nur Konflikt-Merge) → direkt CI (ohne Vorab), Review parallel dazu
D.set_mem(P, 1, bestanden_pr_101=True)
assert [j["phase"] for j in D.collect(cfg)[0] if j.get("pr")] == ["CI", "REVIEW"]
D.set_mem(P, 1, bestanden_pr_101=False)
# Erkenntnisse-PR braucht kein Vorab
assert not D.vorab_noetig(cfg, P, 1, pr(102, 1, ref="refs/heads/agenten/erkenntnisse"))

# 3. job_vorab: Befunde → Kommentar, Active + changes-requested, CI-Status failed
@contextmanager
def fake_wt(*a, **k):
    yield Path("/tmp")


AUSGABE = {"text": "Befund: X fehlt\nVORAB: 1 BLOCKER, 0 MAJOR\n"}


def fake_run(cmd, cwd, lp, timeout, env=None, input_text=None):
    assert env["VORAB_ENGINE"] == "codex"
    lp.parent.mkdir(parents=True, exist_ok=True)
    with open(lp, "a") as f:
        f.write("\n===== 10:00:00 $ python3 vorab\n" + AUSGABE["text"])
    return 0, None


D.worktree, D.run_logged, D.set_running = fake_wt, fake_run, lambda *a, **k: None
job = {"project": P, "pr": PRS[0], "iteration": 1, "wid": 1, "title": "T1"}
D.job_vorab(cfg, job)
assert POSTED[-1][0] == "ci" and POSTED[-1][1] == "failed", POSTED
assert KOMMENTARE and "Vorab-Review (Agent-Host)" in KOMMENTARE[-1][1] and "X fehlt" in KOMMENTARE[-1][1]
assert (1, ("changes-requested",)) in TAGS and (1, {"System.State": "Active"}) in UPDATES
assert D.mem(P, 1).get("vorab_ok_pr_101") != "c2"
# befundfrei → vorab_ok für den Commit, Status notSet (CI folgt)
AUSGABE["text"] = "Keine Befunde.\nVORAB: 0 BLOCKER, 0 MAJOR\n"
D.job_vorab(cfg, job)
assert D.mem(P, 1)["vorab_ok_pr_101"] == "c2" and POSTED[-1][1] == "notSet"
# zweimal ohne gültiges Ergebnis → durchlassen statt Stillstand
PRS[0] = pr(101, 1, head="c3")
job["pr"] = PRS[0]
AUSGABE["text"] = "Fehler: kaputt\n"
D.job_vorab(cfg, job)
assert D.mem(P, 1).get("vorab_ok_pr_101") == "c2"
D.job_vorab(cfg, job)
assert D.mem(P, 1)["vorab_ok_pr_101"] == "c3"
# beide Anbieter im Limit → warten (nichts gepostet)
n = len(POSTED)
D.is_limited = lambda k: True
D.job_vorab(cfg, job)
assert len(POSTED) == n
D.is_limited = lambda k: False

# 4. Runden aus dem Journal: fail, pass, escalate → 2 Fehlrunden → nächste Runde 3
jd = Path.home() / "agent-host" / "journal"
jd.mkdir(parents=True, exist_ok=True)
with open(jd / "2026-11.jsonl", "a") as f:
    for u in ("fail", "pass", "escalate"):
        f.write(json.dumps({"ereignis": "review", "pr": 555, "urteil": u}) + "\n")
assert D.review_fehlrunden(P, 9, 555) == 2
assert D.review_fehlrunden(P, 9, 777) == 0

# 5. Vorausplanung: 3 wartende Items → Item 6 (offener Vorgänger) wird nicht geplant, Item 5 schon
cfg["max_vorausgeplant"] = 3
for w in (2, 3, 4):
    D.set_mem(P, w, wartet_auf=[w - 1])
plan = [j["wid"] for j in D.collect(cfg)[0] if j["phase"] == "PLAN"]
assert 5 in plan and 6 not in plan, plan
cfg["max_vorausgeplant"] = 9
cfg["max_geplant"] = 99
assert 6 in [j["wid"] for j in D.collect(cfg)[0] if j["phase"] == "PLAN"]
cfg["max_vorausgeplant"] = 3

# 6. Leerlauf: keine Claude-Jobs → eine Meldung mit Engpass und Kandidat 7 (New, ohne Vorgänger)
ITEMS[:] = [i for i in ITEMS if i["id"] not in (5, 6)]
MELDUNGEN.clear()
D.collect(cfg)
assert len(MELDUNGEN) == 1, MELDUNGEN
text, knoepfe = MELDUNGEN[0]
assert "Leerlauf" in text and "AB#1" in text or "1" in text
assert knoepfe and knoepfe[0][0]["callback_data"] == "ready|SHOP|7", knoepfe
D.collect(cfg)
assert len(MELDUNGEN) == 1, "gleiche Lage nicht erneut melden"

# Beim Altdaten-Widerspruch muss der Pflicht-Reviewer eingetragen sein, bevor der Status grün wird.
wt = Path.home() / "review"
vorlage = wt / ".agent-rules" / "prompts" / "review-agent.md"
vorlage.parent.mkdir(parents=True)
vorlage.write_text("$ROUND")
(wt / "review-result.json").write_text('{"verdict": "pass"}')
D.worktree = lambda *a: nullcontext(wt)
D.codex_lauf = lambda *a, **k: (0, None, "Codex")
D.tidy_threads = D.board_spalte = lambda *a: None
ITEMS[0]["fields"]["System.Tags"] = "agentic; autonomy-agent-review"
assert ITEMS[0]["fields"]["Custom.AutonomyLevel"] == "Autonomous"
D.ado.req = lambda methode, _, daten=None: POSTED.append((methode, daten))
D.ado.set_autocomplete = lambda *a: POSTED.append(("Auto-Complete",))
D.request_human_approval = lambda *a: POSTED.append(("Freigabe angefragt",))
cfg["mensch_reviewer_id"] = "mensch"
cfg["menschliche_freigabe"] = True        # Pflicht-Freigabe ist seit 24.11. aus; hier der Pfad hinter dem Schalter
cfg["timeouts_min"] = {"REVIEW": 15}
POSTED.clear()
D.job_review(cfg, job)
assert POSTED[1:3] == [("DELETE", None), ("PUT", {"vote": 0, "isRequired": True})], POSTED
assert POSTED[3][:2] == ("review", "succeeded") and POSTED[-1] == ("Freigabe angefragt",), POSTED
cfg.pop("mensch_reviewer_id")
POSTED.clear()
try:
    D.job_review(cfg, job)
except RuntimeError as ex:
    assert "Pflicht-Reviewer" in str(ex)
else:
    raise AssertionError("Fehlender Pflicht-Reviewer muss die Freigabe verhindern.")
assert not any(e[:2] == ("review", "succeeded") for e in POSTED)
ITEMS[0]["fields"]["System.Tags"] = "agentic"
AN = {"menschliche_freigabe": True}
assert not D.menschliche_freigabe_noetig(ITEMS[0], AN)
ITEMS[0]["fields"]["Custom.AutonomyLevel"] = "Agent + Review"
assert D.menschliche_freigabe_noetig(ITEMS[0], AN)
assert not D.menschliche_freigabe_noetig(ITEMS[0], {}), "Standard: keine Pflicht-Freigabe (nur Autonomous und Human Only)"
print("ALLE TESTS OK")
