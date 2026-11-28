"""Stillstand-Vorfall 2026-11-23:
1. Die Nacharbeit berücksichtigt nur PRs aus dem Produkt-Repo und überspringt dort verwaiste Verknüpfungen.
2. Review bestanden + Merge-Konflikt mit main → Nacharbeit im Modus Konflikt (sonst bleibt der PR ewig offen).
3. Board-Stand („In Review“ als Spalte) und PR-Lage landen im Status für den Koordinator.
4. ein Item: Der Job Erkenntnisse überspringt einen gelöschten PR, statt an dessen Threads (404) zu scheitern."""
import sys
from contextlib import nullcontext
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import hostlib


def it(wid, st, tags=""):
    return {"id": wid, "fields": {"System.State": st, "System.Title": f"T{wid}", "System.Tags": tags,
                                  "Custom.Agent": "dev-agent/host-1"},
            "relations": [{"rel": "ArtifactLink", "url": f"vstfs:///Git/PullRequestId/a%2f{repo}%2f{pid}",
                           "attributes": {"name": "Pull Request"}} for repo, pid in
                           (("R", 900), ("r", 404), ("regelwerk", 10892))]}


ITEMS = [it(1, "In Review"), it(2, "In Review", "needs-human"), it(3, "In Review")]


def pr(pid, wid, merge, auto=True):
    return {"pullRequestId": pid, "createdBy": {"id": "me"}, "title": f"PR AB#{wid}", "mergeStatus": merge,
            "sourceRefName": f"refs/heads/feature/{wid}-x", "status": "active",
            "autoCompleteSetBy": {"id": "me"} if auto else None}


PRS = {101: pr(101, 1, "conflicts"), 102: pr(102, 2, "conflicts"), 103: pr(103, 3, "succeeded"),
       900: pr(900, 1, "conflicts")}
PR_WID = {101: 1, 102: 2, 103: 3}
PR_ABRUFE = []


class FakeAdo:
    def wiql(s, *a, **k): return [i["id"] for i in ITEMS]
    def items(s, proj, ids): return ITEMS
    def item(s, proj, wid): return next(i for i in ITEMS if i["id"] == wid)
    def me(s): return {"id": "me"}
    def active_prs(s, *a): return [PRS[x] for x in (101, 102, 103)]
    def pr_work_items(s, proj, repo, pid): return [PR_WID[pid]]
    def last_iteration(s, *a): return 1
    def pr_statuses(s, *a): return [{"id": 1, "context": {"genre": "bee-agent", "name": "ci"}, "state": "succeeded", "iterationId": 1},
                                    {"id": 2, "context": {"genre": "bee-agent", "name": "review"}, "state": "succeeded", "iterationId": 1}]
    def pr(s, proj, repo, pid):
        PR_ABRUFE.append(pid)
        if pid == 404:
            raise RuntimeError("ADO GET …/pullrequests/404 → 404: TF401180")
        return PRS[pid]


hostlib.Ado = FakeAdo
import dispatcher as D
D.is_limited = lambda k: False
P = {"project": "SHOP", "repo_id": "r"}

# 1. Wie bei ein Item steht der Regelwerk-PR hinter dem Produkt-PR. Seine ID darf nie an dessen Endpunkt gehen.
assert D.linked_pr_ids(ITEMS[0]) == [900, 404, 10892]
assert D.nacharbeit_branch(P, 1) == "feature/1-x", D.nacharbeit_branch(P, 1)
assert PR_ABRUFE == [404, 900], PR_ABRUFE
assert D.pr_oder_none(P, 404, 1) is None

# 2. Konflikt nach bestandenem Review → Nacharbeit (Konflikt); needs-human und konfliktfreie PRs nicht
cfg = {"projects": [dict(P, mode="live")]}
jobs, _ = D.collect(cfg)
# zuerst der Versuch, einen reinen Doku-Konflikt selbst zu lösen …
k = [j for j in jobs if j["phase"] == "KONFLIKT"]
assert [j["wid"] for j in k] == [1], [(j["phase"], j.get("wid")) for j in jobs]
# … ist er für diesen Stand schon gelaufen (Code-Konflikt), folgt die Konflikt-Nacharbeit
D.set_mem(P, 1, dokukonflikt_pr_101=k[0]["pr"]["lastMergeSourceCommit"]["commitId"] if k[0]["pr"].get("lastMergeSourceCommit") else "")
jobs, _ = D.collect(cfg)
k = [j for j in jobs if j.get("konflikt")]
assert [j["wid"] for j in k] == [1], [(j["phase"], j.get("wid")) for j in jobs]
assert k[0]["phase"] == "NACHARBEIT" and k[0]["pr"]["pullRequestId"] == 101

# 3. Status enthält Board-Spalten und PR-Lage
st = D.read_json("status")
assert [x["id"] for x in st["board"]["SHOP"]["In Review"]] == [1, 2, 3], st["board"]
assert {x["pr"]: x["merge"] for x in st["prs"]} == {101: "conflicts", 102: "conflicts", 103: "succeeded"}
# 4. Erkenntnisse-Job: gelöschter PR 404 wird übersprungen, Befunde behalten Volltext und Thread-ID
gelesen = []
befund_runde_eins = "**Befund 1**\n\n" + ("Langer Befund. " * 50) + "\n\nErwartete Lösung der ersten Runde."
befund_runde_zwei = "**Befund 1**\n\nErwartete Lösung der zweiten Runde."


def pr_threads(s, proj, repo, pid):
    gelesen.append(pid)
    if pid == 404:
        raise RuntimeError("ADO GET …/pullrequests/404/threads → 404: TF401180")
    return [{"id": nummer, "status": "active", "comments": [
        {"commentType": "text", "content": befund, "author": {"id": "me"}}]}
            for nummer, befund in ((1, befund_runde_eins), (2, befund_runde_zwei))]


FakeAdo.pr_threads = pr_threads
PR_ABRUFE.clear()
befunde, pid = D.open_findings(P, 1)
assert pid == 900 and len(befunde) == 2
assert PR_ABRUFE == [404, 900], PR_ABRUFE
gelesen.clear()
PR_ABRUFE.clear()


class Weiter(Exception):
    pass


def lernprompt(cfg, phase, cmd, cwd, lp, timeout, prompt, **kw):
    assert f"PR 900, Thread 1 (active)\n\n{befund_runde_eins}" in prompt
    assert f"PR 900, Thread 2 (active)\n\n{befund_runde_zwei}" in prompt
    raise Weiter


D.git = lambda *a, **k: type("R", (), {"stdout": ""})()
D.worktree = lambda *a, **k: nullcontext(Path.home())
D.codex_lauf = lernprompt
D.set_running, D.item_context, D.journal_week = lambda *a, **k: None, lambda *a: "", lambda *a: []
try:
    D.job_lernen({}, {"project": dict(P, path="/tmp"), "wid": 1, "title": "T1"})
except Weiter:
    pass
else:
    raise AssertionError("Lern-Prompt wurde nicht geprüft")
assert gelesen == [900], gelesen
assert PR_ABRUFE == [900, 404], PR_ABRUFE
print("ALLE TESTS OK")
