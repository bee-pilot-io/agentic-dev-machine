"""Fremde verknüpfte PRs (z. B. Einrichtungs-PR eines Menschen) blockieren die Umsetzung eines Items nicht."""
import sys
sys.path.insert(0, sys.argv[1])
import hostlib
PRS = {10875: {"pullRequestId": 10875, "status": "active", "sourceRefName": "refs/heads/rules/ohne-pipelines", "title": "Pipeline-Dateien entfernen"},
       10879: {"pullRequestId": 10879, "status": "active", "sourceRefName": "refs/heads/agenten/erkenntnisse", "title": "Erkenntnisse"},
       10900: {"pullRequestId": 10900, "status": "abandoned", "sourceRefName": "refs/heads/feature/55847-pruefskript", "title": "x"},
       10901: {"pullRequestId": 10901, "status": "completed", "sourceRefName": "refs/heads/feature/55847-pruefskript", "title": "x"}}
class FakeAdo:
    def pr(s, proj, repo, x): return PRS[x]
hostlib.Ado = FakeAdo
import dispatcher as D
def item(*prs):
    return {"id": 55847, "fields": {"System.State": "Active"},
            "relations": [{"rel": "ArtifactLink", "url": f"vstfs:///Git/PullRequestId/a%2Fb%2F{x}", "attributes": {"name": "Pull Request"}} for x in prs]}
P = {"project": "SHOP", "repo_id": "b"}
assert D.linked_pr_ids(item(10875)) == [10875], D.linked_pr_ids(item(10875))
assert D.eigene_prs(P, item(10875, 10879)) == []
assert D.eigene_prs(P, item(10875, 10900)) == [], "verworfener eigener PR zählt nicht"
assert [x["pullRequestId"] for x in D.eigene_prs(P, item(10875, 10901))] == [10901]
print("ALLE TESTS OK")
