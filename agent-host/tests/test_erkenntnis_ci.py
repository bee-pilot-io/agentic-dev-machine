"""Erkenntnisse-PRs, die nur docs/agenten/ ändern, brauchen keine volle CI (2026-11-23: bis zu 20 Min. CI-Platz je
Lern-Commit). Code-Änderungen auf agenten/-Branches laufen weiter durch die CI."""
import subprocess, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import hostlib
hostlib.Ado = lambda: None
import dispatcher as D

def sh(cwd, *a):
    return subprocess.run(a, cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()

tmp = Path.home() / "g"; tmp.mkdir()
remote, base = tmp / "r.git", tmp / "b"
sh(tmp, "git", "init", "-q", "--bare", "-b", "main", str(remote)); sh(tmp, "git", "clone", "-q", str(remote), str(base))
for k, v in (("user.name", "T"), ("user.email", "t@x")):
    sh(base, "git", "config", k, v)
(base / "docs/agenten").mkdir(parents=True); (base / "docs/agenten/erkenntnisse.md").write_text("a\n"); (base / "x.ts").write_text("1\n")
sh(base, "git", "add", "-A"); sh(base, "git", "commit", "-qm", "init"); sh(base, "git", "push", "-q", "origin", "main")

def branch(name, datei):
    sh(base, "git", "checkout", "-q", "-b", name, "origin/main")
    (base / datei).write_text("neu\n"); sh(base, "git", "commit", "-qam", name); sh(base, "git", "push", "-q", "origin", name)
    head = sh(base, "git", "rev-parse", "HEAD"); sh(base, "git", "checkout", "-q", "--detach", "origin/main")
    return {"sourceRefName": f"refs/heads/{name}", "lastMergeSourceCommit": {"commitId": head}}

P = {"project": "SHOP", "path": str(base)}
doku = branch("agenten/erkenntnisse", "docs/agenten/erkenntnisse.md")
code = branch("agenten/mit-code", "x.ts")
feature = branch("feature/1-x", "docs/agenten/erkenntnisse.md")
assert D.nur_erkenntnisse(P, doku) is True
assert D.nur_erkenntnisse(P, code) is False, "Code auf agenten/-Branch → CI"
assert D.nur_erkenntnisse(P, feature) is False, "nur agenten/-Branches"
assert D.nur_erkenntnisse(P, doku) is True     # aus dem Zwischenspeicher
print("ALLE TESTS OK")
