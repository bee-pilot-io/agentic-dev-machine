"""Durchfluss-Wächter: Ein PR-Branch mit ÄLTEREM Submodul-Zeiger .agent-rules als main wird auf den Zeiger von main
gesetzt; ein neuerer Zeiger (bewusste Anhebung) bleibt (24.11.: ein PR)."""
import subprocess, sys
from contextlib import contextmanager
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import hostlib
def sh(cwd, *a): return subprocess.run(a, cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()
tmp = Path.home() / "g"; tmp.mkdir()
cfgs = ("-c", "user.name=T", "-c", "user.email=t@x", "-c", "protocol.file.allow=always")
# Regelwerk-Repo mit drei Ständen r1 < r2 < r3
regel = tmp / "regel.git"; sh(tmp, "git", "init", "-q", "--bare", "-b", "main", str(regel))
rw = tmp / "rw"; sh(tmp, "git", "clone", "-q", str(regel), str(rw))
staende = []
for n in (1, 2, 3):
    (rw / "v").write_text(str(n)); sh(rw, "git", *cfgs, "add", "-A"); sh(rw, "git", *cfgs, "commit", "-qm", f"r{n}")
    staende.append(sh(rw, "git", "rev-parse", "HEAD"))
sh(rw, "git", "push", "-q", "origin", "main")
r1, r2, r3 = staende
# Produkt-Repo: main zeigt auf r2
remote = tmp / "p.git"; sh(tmp, "git", "init", "-q", "--bare", "-b", "main", str(remote))
base = tmp / "base"; sh(tmp, "git", "clone", "-q", str(remote), str(base))
sh(base, "git", *cfgs, "submodule", "add", "-q", str(regel), ".agent-rules")
def zeiger(repo, commit):
    sh(repo, "git", "update-index", "--cacheinfo", f"160000,{commit},.agent-rules")
zeiger(base, r2); (base / "a").write_text("1"); sh(base, "git", "add", "a", ".gitmodules")
sh(base, "git", *cfgs, "commit", "-qm", "main r2"); sh(base, "git", "push", "-q", "origin", "HEAD:main")
for name, ptr in (("feature/alt", r1), ("feature/neu", r3)):
    sh(base, "git", "checkout", "-q", "-B", name, "origin/main" if False else "HEAD")
    zeiger(base, ptr); sh(base, "git", *cfgs, "commit", "-qm", name); sh(base, "git", "push", "-q", "origin", f"HEAD:refs/heads/{name}")
    sh(base, "git", "checkout", "-q", "main"); sh(base, "git", "reset", "-q", "--hard", "origin/main" if False else "HEAD~0")
sh(base, "git", "checkout", "-q", "--detach"); sh(base, "git", "fetch", "-q", "origin")
sh(base / ".agent-rules", "git", "fetch", "-q", "origin")
PRS = [{"pullRequestId": 1, "createdBy": {"id": "me"}, "sourceRefName": "refs/heads/feature/alt", "lastMergeSourceCommit": {"commitId": "a"}},
       {"pullRequestId": 2, "createdBy": {"id": "me"}, "sourceRefName": "refs/heads/feature/neu", "lastMergeSourceCommit": {"commitId": "b"}}]
class FakeAdo:
    def me(s): return {"id": "me"}
    def active_prs(s, *a): return PRS
hostlib.Ado = FakeAdo
import dispatcher as D
@contextmanager
def fake_wt(p, ref, name, branch=None):
    wt = tmp / f"wt-{name}"; sh(base, "git", "worktree", "add", "-q", "-f", "-B", branch, str(wt), ref)
    for k, v in (("user.name", "T"), ("user.email", "t@x")): sh(wt, "git", "config", k, v)
    yield wt
D.worktree = fake_wt
P = {"project": "SHOP", "path": str(base), "repo_id": "r"}
D.submodul_zeiger_pruefen({}, P)
sh(base, "git", "fetch", "-q", "origin")
assert D._gitlink(base, "refs/remotes/origin/feature/alt") == r2, "älterer Zeiger → wie main"
assert D._gitlink(base, "refs/remotes/origin/feature/neu") == r3, "neuerer Zeiger bleibt"
assert "Submodul-Zeiger" in sh(base, "git", "log", "-1", "--format=%s", "refs/remotes/origin/feature/alt")
print("ALLE TESTS OK")
