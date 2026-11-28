"""Nach Nacharbeit: CI bekommt CI_SINCE = Commit des letzten grünen Laufs dieses PRs (teure Schritte nur bei Änderungen
in ihren Pfaden seitdem). Erster Lauf und unveränderter Stand: kein CI_SINCE."""
import sys
from contextlib import contextmanager
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import hostlib
STATUS = []
class FakeAdo:
    def post_status(s, proj, repo, pr, name, state, desc, it): STATUS.append((pr, name, state))
    def pr_statuses(s, *a): return []
hostlib.Ado = FakeAdo
import dispatcher as D
ENVS, RC = [], [0]
@contextmanager
def wt(*a, **k):
    yield Path.home()
D.worktree = wt
REFS = []
D.ci_ref = lambda p, pr, branch: REFS.append(branch) or f"refs/pr-merge/{pr['pullRequestId']}"
D.run_logged = lambda cmd, cwd, lp, t, env=None, **k: (ENVS.append(dict(env)), (RC[0], None))[1]
D.push_recent = lambda *a: None
D.notify = lambda *a, **k: None
P = {"project": "SHOP", "repo_id": "r", "repo": "beispiel", "ci": "scripts/ci.sh"}
cfg = {"timeouts_min": {"CI": 45}}
job = lambda head: {"project": P, "wid": 7, "iteration": 1, "title": "t", "phase": "CI",
                    "pr": {"pullRequestId": 50, "sourceRefName": "refs/heads/feature/7-x", "lastMergeSourceCommit": {"commitId": head}}}
D.job_ci(cfg, job("aaa"))                         # erster Lauf: kein CI_SINCE, grün → merken
assert "CI_SINCE" not in ENVS[-1] and D.mem(P, 7)["ci_gruen_pr_50"] == "aaa"
D.job_ci(cfg, job("bbb"))                         # nach Nacharbeit: seit aaa
assert ENVS[-1]["CI_SINCE"] == "aaa" and D.mem(P, 7)["ci_gruen_pr_50"] == "bbb"
D.job_ci(cfg, job("bbb"))                         # gleicher Stand erneut: voller Lauf
assert "CI_SINCE" not in ENVS[-1]
assert REFS and all(r == "feature/7-x" for r in REFS)
print("ALLE TESTS OK")
