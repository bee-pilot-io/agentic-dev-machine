"""CI kann main nicht einmischen (24.11.: ein Item bei jeder main-Änderung nach 6 s rot):
Doku-/Listen-Konflikt → selbst lösen, pushen, CI für den neuen Stand; Code-Konflikt → Konflikt-Nacharbeit, keine CI."""
import subprocess, sys
from contextlib import contextmanager
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import hostlib
def sh(cwd, *a): return subprocess.run(a, cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()
tmp = Path.home() / "g"; tmp.mkdir()
remote, base = tmp / "r.git", tmp / "b"
sh(tmp, "git", "init", "-q", "--bare", "-b", "main", str(remote)); sh(tmp, "git", "clone", "-q", str(remote), str(base))
for k, v in (("user.name", "T"), ("user.email", "t@x")): sh(base, "git", "config", k, v)
(base / "CLAUDE.md").write_text("| a |\n"); (base / "x.cs").write_text("1\n")
sh(base, "git", "add", "-A"); sh(base, "git", "commit", "-qm", "init"); sh(base, "git", "push", "-q", "origin", "main")
def zweig(name, datei, pr_text, main_text):
    sh(base, "git", "checkout", "-q", "-B", name, "origin/main")
    (base / datei).write_text(pr_text); sh(base, "git", "commit", "-qam", "pr"); sh(base, "git", "push", "-q", "origin", name)
    sh(base, "git", "checkout", "-q", "--detach", "origin/main")
    (base / datei).write_text(main_text); sh(base, "git", "commit", "-qam", "main"); sh(base, "git", "push", "-q", "origin", "HEAD:main")
    sh(base, "git", "fetch", "-q", "origin")
zweig("feature/doku", "CLAUDE.md", "| a |\n| b |\n", "| a |\n| c |\n")
zweig("feature/code", "x.cs", "2\n", "3\n")
STATUS, TAGS, STATE, KOMM = [], [], [], []
class FakeAdo:
    def post_status(s, proj, repo, pid, name, state, desc, it): STATUS.append((pid, name, state))
    def set_tags(s, proj, wid, add=(), remove=()): TAGS.append((wid, tuple(add)))
    def update_item(s, proj, wid, f): STATE.append((wid, f.get("System.State")))
    def add_comment(s, proj, wid, t): KOMM.append((wid, t))
hostlib.Ado = FakeAdo
import dispatcher as D
LAUF = []
D.run_logged = lambda *a, **k: LAUF.append(a) or (0, None)
D.set_running = lambda *a, **k: None
D.notify = lambda *a, **k: None
@contextmanager
def fake_wt(p, ref, name, branch=None):
    wt = tmp / f"wt-{name}"; sh(base, "git", "worktree", "add", "-q", "-f", "--detach", str(wt), ref)
    for k, v in (("user.name", "T"), ("user.email", "t@x")): sh(wt, "git", "config", k, v)
    yield wt
D.worktree = fake_wt
P = {"project": "SHOP", "repo_id": "r", "repo": "beispiel", "path": str(base), "ci": "x"}
cfg = {"timeouts_min": {"CI": 1}}
def ci(branch, pid, wid):
    D.ci_ref = lambda p, pr, b: f"origin/{b}"
    pr = {"pullRequestId": pid, "sourceRefName": f"refs/heads/{branch}", "lastMergeSourceCommit": {"commitId": "k"}}
    D.job_ci(cfg, {"project": P, "pr": pr, "iteration": 1, "wid": wid, "title": "t", "phase": "CI"})
# Doku-Konflikt: selbst gelöst und gepusht, keine CI auf altem Stand, Status notSet (CI läuft für neuen Stand)
ci("feature/doku", 1, 10)
assert not LAUF and (1, "ci", "notSet") in STATUS, (LAUF, STATUS)
sh(base, "git", "fetch", "-q", "origin")
inhalt = sh(base, "git", "show", "origin/feature/doku:CLAUDE.md")
assert "| b |" in inhalt and "| c |" in inhalt, inhalt
# Code-Konflikt: keine CI, failed + Konflikt-Nacharbeit
ci("feature/code", 2, 20)
assert not LAUF and (2, "ci", "failed") in STATUS, STATUS
assert (20, ("changes-requested",)) in TAGS and (20, "Active") in STATE and any("Merge-Konflikt" in t for _, t in KOMM)
print("ALLE TESTS OK")
