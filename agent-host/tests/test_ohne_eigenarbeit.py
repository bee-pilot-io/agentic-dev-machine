"""Keine selbst erzeugte Arbeit, keine doppelten Reviews:
- Review prüft vor dem Start den frischen Status: schon bewertet bzw. Item ruht → kein zweites Review (28.11.: Runde 3
  startete 9 s nach der Eskalation von Runde 2 mit einem veralteten Schnappschuss der Abfrage).
- Volle CI auf main rot → Bug ohne Vorrang (Standard), mit voll_ci_bug_vorrang wie früher (expedite, ganz oben).
- Lernen legt standardmäßig keine „Mechanische Prüfung“-Tickets an."""
import sys
from contextlib import contextmanager
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import hostlib

NEU, UPDATES = [], []


class FakeAdo(hostlib.AdoFachlich):
    tags = ""
    def me(s): return {"id": "x"}
    def item(s, proj, wid): return {"id": wid, "fields": {"System.State": "In Review", "System.Tags": FakeAdo.tags}}
    def offenes_item_mit_titel(s, *a): return None
    def create_item(s, proj, typ, f): NEU.append(f); return {"id": 50}
    def update_item(s, proj, wid, f): UPDATES.append(f)
    def post_status(s, *a): raise AssertionError("Review darf nicht starten")


hostlib.Ado = FakeAdo
import dispatcher as D

# Dieser Test prüft den alten Ablauf (vor Flow v3); er bleibt per Schalter flow: alt erreichbar.
D.sitzung.aktiv = lambda cfg: False
JOURNAL = []
D.journal = lambda ereignis, **k: JOURNAL.append((ereignis, k.get("grund")))
D.notify = lambda *a, **k: None
D.review_fehlrunden = lambda p, wid, pr: 1


@contextmanager
def kein_worktree(*a, **k):
    raise AssertionError("Review darf nicht starten")
    yield


D.worktree = kein_worktree
P = {"project": "SHOP", "repo_id": "r", "repo": "shop", "path": "/nicht-da", "ci": "scripts/ci.sh"}
job = {"project": P, "pr": {"pullRequestId": 21, "sourceRefName": "refs/heads/feature/x"}, "iteration": 3, "wid": 31,
       "title": "T31"}

# 1) Stand schon bewertet (nicht bestanden bzw. bestanden) → kein zweites Review
D.set_mem(P, 31, review_iter_pr_21=3)          # Iteration 3 wurde gerade bewertet (Runde 2 eskaliert)
JOURNAL.clear()
D.job_review({}, job)
assert ("review_uebersprungen", "schon bewertet") in JOURNAL, JOURNAL
D.set_mem(P, 31, review_iter_pr_21=2)          # nur eine ältere Iteration bewertet → das Review dürfte laufen

# 2) Item ruht beim Lotsen → kein Review
for tag in ("lotse", "needs-human", "blocked"):
    JOURNAL.clear()
    FakeAdo.tags = tag
    D.job_review({}, job)
    assert ("review_uebersprungen", "Item ruht") in JOURNAL, (tag, JOURNAL)
FakeAdo.tags = ""

# 3) Volle CI auf main rot → Bug ohne Vorrang, nicht ganz oben
@contextmanager
def wt(*a, **k):
    yield Path("/tmp")


D.worktree = wt
D.run_logged = lambda *a, **k: (1, None)
D.log_tail = lambda *a, **k: "rot"
D.set_running = lambda *a, **k: None
D.main_stand = lambda p: "abc"
cfg = {"timeouts_min": {"CI": 1}}
D.job_nachtci(cfg, {"project": P, "art": "integration", "sha": "abc"})
assert "expedite" not in NEU[-1]["System.Tags"] and "Microsoft.VSTS.Common.StackRank" not in UPDATES[-1], (NEU, UPDATES)
D.job_nachtci(dict(cfg, voll_ci_bug_vorrang=True), {"project": P})
assert "expedite" in NEU[-1]["System.Tags"] and UPDATES[-1].get("Microsoft.VSTS.Common.StackRank") == 5

# 3b) Zeitlimit der vollen CI ist kein Testfehler → kein Bug-Ticket, eigenes Zeitlimit
ZEIT = []
D.run_logged = lambda cmd, wt, lp, timeout, **k: ZEIT.append(timeout) or (-15, "timeout")
vorher = len(NEU)
D.job_nachtci(cfg, {"project": P, "art": "integration", "sha": "abc"})
assert len(NEU) == vorher and ZEIT[-1] == 180 * 60, (NEU, ZEIT)
D.job_nachtci(dict(cfg, voll_ci_timeout_min=240), {"project": P, "art": "integration", "sha": "abc"})
assert ZEIT[-1] == 240 * 60

# 3c) „In Review“ mit changes-requested → Nacharbeit (vorher passte das Item zu keinem Job und hing)
class FakeAdo2(FakeAdo):
    def offene_item_ids(s, proj): return [10]
    def items(s, proj, ids):
        return [{"id": 10, "fields": {"System.State": "In Review", "System.Title": "T10",
                                      "System.Tags": "changes-requested", "Custom.Agent": "dev-agent/host-test"},
                 "relations": []}]
    def active_prs(s, *a): return []
    def comments(s, *a, **k): return []
D.ado = FakeAdo2()
D.is_host_owned = lambda it: True
jobs, _ = D.collect({"projects": [P]})
assert [(j["phase"], j["wid"]) for j in jobs if j["phase"] == "NACHARBEIT"] == [("NACHARBEIT", 10)], jobs

# 4) Keine Leitplanken-Tickets ohne ausdrücklichen Schalter
quelle = open(D.__file__, encoding="utf-8").read()
assert 'if cfg.get("pruef_tickets", False):' in quelle
print("ALLE TESTS OK")
