"""Direkt-Merge (Tag direkt-merge, nur von Menschen): nach Übergabe CI und Review grün, Auto-Complete, Spalte
„Pull Request“ – kein CI-/Review-Job. Abgeschlossene Items werden nie blockiert."""
import sys
sys.path.insert(0, sys.argv[1])
import hostlib
POST, AUTO, TAGS = [], [], []
def it(wid, st, tags):
    return {"id": wid, "fields": {"System.State": st, "System.Title": f"T{wid}", "System.Tags": tags,
            "Custom.Agent": "dev-agent/host-1"}, "relations": []}
ITEMS = [it(1, "In Review", "agentic; direkt-merge"), it(2, "In Review", "agentic")]
def pr(pid, wid):
    return {"pullRequestId": pid, "createdBy": {"id": "me"}, "title": f"PR AB#{wid}", "sourceRefName": f"refs/heads/feature/{wid}-x",
            "status": "active", "mergeStatus": "succeeded", "autoCompleteSetBy": None, "lastMergeSourceCommit": {"commitId": "c"}}
class FakeAdo:
    def wiql(s, *a, **k): return [i["id"] for i in ITEMS]
    def items(s, proj, ids): return [i for i in ITEMS if i["id"] in ids]
    def item(s, proj, wid): return next(i for i in ITEMS if i["id"] == wid)
    def me(s): return {"id": "me"}
    def active_prs(s, *a): return [pr(101, 1), pr(102, 2)]
    def pr_work_items(s, proj, repo, pid): return [pid - 100]
    def last_iteration(s, *a): return 1
    def pr_statuses(s, *a): return []
    def post_status(s, proj, repo, pid, name, state, desc, it): POST.append((pid, name, state))
    def set_autocomplete(s, proj, repo, pid): AUTO.append(pid)
    def comments(s, *a, **k): return []
    def set_tags(s, proj, wid, add=(), remove=()): TAGS.append((wid, tuple(add)))
    def add_comment(s, *a): pass
hostlib.Ado = FakeAdo
import dispatcher as D
D.is_limited = lambda k: False
D.notify = lambda *a, **k: None
D.board_spalte = lambda p, wid, name: TAGS.append(("spalte", wid, name))
D.flow_waechter = lambda *a, **k: None
cfg = {"projects": [{"project": "SHOP", "repo_id": "r", "repo": "beispiel", "path": "/nicht-da"}]}
jobs = D.collect(cfg)[0]
assert (101, "ci", "succeeded") in POST and (101, "review", "succeeded") in POST and AUTO == [101], (POST, AUTO)
assert ("spalte", 1, "Pull Request") in TAGS
assert not any(j.get("pr", {}).get("pullRequestId") == 101 for j in jobs if j.get("pr")), "kein CI-/Review-Job für Direkt-Merge"
assert any(j["phase"] in ("CI", "VORAB") and j["pr"]["pullRequestId"] == 102 for j in jobs), "normales Item: CI wie bisher"
# Abgeschlossenes Item wird nicht blockiert
ITEMS.append(it(3, "Closed", "agentic"))
D.mark_blocked({"project": "SHOP"}, 3, "Fehler im Dispatcher: Status abgelehnt")
assert not any(t[0] == 3 for t in TAGS), TAGS
print("ALLE TESTS OK")
