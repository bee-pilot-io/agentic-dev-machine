"""CI prüft das Merge-Ergebnis (refs/pull/<id>/merge), ohne Merge-Ref den Branch."""
import subprocess, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import hostlib
hostlib.Ado = lambda: None
import dispatcher as D
def sh(cwd, *a): return subprocess.run(a, cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()
tmp = Path.home() / "g"; tmp.mkdir()
remote, base = tmp / "r.git", tmp / "b"
sh(tmp, "git", "init", "-q", "--bare", "-b", "main", str(remote)); sh(tmp, "git", "clone", "-q", str(remote), str(base))
for k, v in (("user.name", "T"), ("user.email", "t@x")): sh(base, "git", "config", k, v)
(base / "a").write_text("1"); sh(base, "git", "add", "-A"); sh(base, "git", "commit", "-qm", "x"); sh(base, "git", "push", "-q", "origin", "main")
sh(base, "git", "push", "-q", "origin", "HEAD:refs/pull/5/merge")
P = {"project": "SHOP", "path": str(base)}
assert D.ci_ref(P, {"pullRequestId": 5, "mergeStatus": "succeeded"}, "feature/1-x") == "refs/pr-merge/5"
assert sh(base, "git", "rev-parse", "refs/pr-merge/5")
assert D.ci_ref(P, {"pullRequestId": 6, "mergeStatus": "succeeded"}, "feature/1-x") == "origin/feature/1-x", "Ref fehlt → Branch"
assert D.ci_ref(P, {"pullRequestId": 5, "mergeStatus": "conflicts"}, "feature/1-x") == "origin/feature/1-x"
# origin/main wird mitgeholt (24.11.: veraltetes origin/main ließ fremde Änderungen als eigene zählen)
andere = tmp / "c"; sh(tmp, "git", "clone", "-q", str(remote), str(andere))
for k, v in (("user.name", "T"), ("user.email", "t@x")): sh(andere, "git", "config", k, v)
(andere / "b").write_text("2"); sh(andere, "git", "add", "-A"); sh(andere, "git", "commit", "-qm", "neu auf main")
sh(andere, "git", "push", "-q", "origin", "main")
neu = sh(andere, "git", "rev-parse", "HEAD")
assert D.ci_ref(P, {"pullRequestId": 5, "mergeStatus": "succeeded"}, "feature/1-x") == "origin/feature/1-x", \
    "Merge-Ref ohne aktuelles main ist veraltet → Branch, main wird lokal eingemischt"
assert sh(base, "git", "rev-parse", "origin/main") == neu, "Merge-Ref-Weg holt origin/main"
# main_einmischen: Branch-Stand + aktuelles main in der Arbeitskopie; Konflikt → abbrechen, Branch bleibt
wt = tmp / "wt"; sh(tmp, "git", "clone", "-q", str(remote), str(wt))
for k, v in (("user.name", "T"), ("user.email", "t@x")): sh(wt, "git", "config", k, v)
sh(wt, "git", "checkout", "-q", "-b", "feature/2", "HEAD~1")
(wt / "c").write_text("pr"); sh(wt, "git", "add", "-A"); sh(wt, "git", "commit", "-qm", "pr")
assert D.main_einmischen(wt) is True and (wt / "b").read_text() == "2" and (wt / "c").read_text() == "pr"
sh(wt, "git", "checkout", "-q", "-b", "feature/3", "HEAD~2")
(wt / "b").write_text("anders"); sh(wt, "git", "add", "-A"); sh(wt, "git", "commit", "-qm", "konflikt")
assert D.main_einmischen(wt) is False and sh(wt, "git", "status", "--porcelain") == ""
(andere / "b").write_text("3"); sh(andere, "git", "commit", "-qam", "noch neuer"); sh(andere, "git", "push", "-q", "origin", "main")
D.ci_ref(P, {"pullRequestId": 5, "mergeStatus": "conflicts"}, "feature/1-x")
assert sh(base, "git", "rev-parse", "origin/main") == sh(andere, "git", "rev-parse", "HEAD"), "Branch-Weg holt origin/main"
print("ALLE TESTS OK")
