"""Modellwahl über beide Anbieter (27.11.): Codex setzt kleine Typen um, solange sein Kontingent Luft hat, und Claude
prüft dann; Eskalation höchstens eine Opus-Nacharbeit; Engpass hebt nicht mehr auf Opus; Codex-Ergebnis wird gelesen."""
import json
import sys
from contextlib import contextmanager
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import hostlib
TAGS, KOMM, STATUS = {}, [], []
class FakeAdo:
    def item(s, proj, wid): return {"id": wid, "fields": {"System.State": "In Review", "System.Tags": "; ".join(TAGS.get(wid, []))}}
    def update_item(s, *a): pass
    def comments(s, proj, wid, top=20): return KOMM
    def set_tags(s, *a, **k): pass
    def add_comment(s, *a): pass
    def post_status(s, proj, repo, pid, name, state, desc, it): STATUS.append((pid, state, desc))
    def pr_threads(s, *a): return []
hostlib.Ado = FakeAdo
import dispatcher as D
D.notify = lambda *a, **k: {}
D.push_recent = lambda *a, **k: None
P = {"project": "SHOP", "repo_id": "r", "repo": "beispiel"}
TYP = {}
D.plan_type = lambda p, wid: TYP.get(wid)
NUTZUNG = {"codex": {"fenster": {"five_hour": (10, None), "seven_day": (20, None)}}}
D.usage = lambda: NUTZUNG
LIMITS = set()
D.is_limited = lambda k: k in LIMITS
cfg = {}

# 1) Kleine Typen → Codex, solange Luft; nie bei Opus, Modell-Tag, Eskalation oder anderen Typen
TYP.update({1: "small-fix", 2: "feature", 3: "docs", 4: "test", 5: "config"})
assert D.umsetzer_wahl(cfg, P, 1, "UMSETZUNG", "sonnet") == "codex"
assert D.umsetzer_wahl(cfg, P, 2, "UMSETZUNG", "sonnet") is None, "feature bleibt bei Sonnet"
assert D.umsetzer_wahl(cfg, P, 3, "UMSETZUNG", "opus") is None, "Opus (Plan/Eskalation) wird nie ersetzt"
assert D.umsetzer_wahl(cfg, P, 1, "PLAN", "sonnet") is None
TAGS[4] = ["model:sonnet"]
assert D.umsetzer_wahl(cfg, P, 4, "UMSETZUNG", "sonnet") is None, "Modell-Tag des Menschen hat Vorrang"
D.set_mem(P, 5, escalated=True)
assert D.umsetzer_wahl(cfg, P, 5, "UMSETZUNG", "sonnet") is None
assert D.umsetzer_wahl({"codex_umsetzung": {"aktiv": False}}, P, 1, "UMSETZUNG", "sonnet") is None
assert D.umsetzer_wahl({"codex_umsetzung": {"typen": ["docs"]}}, P, 1, "UMSETZUNG", "sonnet") is None

# 2) Kontingent: Reviews haben Vorrang – über den Schwellen oder im Limit setzt Sonnet um
NUTZUNG["codex"]["fenster"]["seven_day"] = (55, None)
assert D.umsetzer_wahl(cfg, P, 1, "UMSETZUNG", "sonnet") is None
assert D.umsetzer_wahl({"codex_umsetzung": {"max_woche_pct": 80}}, P, 1, "UMSETZUNG", "sonnet") == "codex"
NUTZUNG["codex"]["fenster"].update(seven_day=(20, None), five_hour=(70, None))
assert D.umsetzer_wahl(cfg, P, 1, "UMSETZUNG", "sonnet") is None
NUTZUNG["codex"]["fenster"]["five_hour"] = (10, None)
LIMITS.add("codex")
assert D.umsetzer_wahl(cfg, P, 1, "UMSETZUNG", "sonnet") is None
LIMITS.clear()
NUTZUNG.clear()                                   # noch keine Angaben → Luft, solange kein Limit
assert D.umsetzer_wahl(cfg, P, 1, "UMSETZUNG", "sonnet") == "codex"

# 3) Nacharbeit: Codex bessert eigenes nach, Claude-Umsetzungen bleiben bei Claude
D.set_mem(P, 1, last_model="codex")
assert D.umsetzer_wahl(cfg, P, 1, "NACHARBEIT", "sonnet") == "codex"
D.set_mem(P, 3, last_model="sonnet")
assert D.umsetzer_wahl(cfg, P, 3, "NACHARBEIT", "sonnet") is None

# 4) Eskalation: genau eine Opus-Nacharbeit, danach Sonnet; übersteuerbar
D.set_mem(P, 7, escalated=True)
assert D.choose_model(cfg, P, 7, "NACHARBEIT") == "opus"
D.set_mem(P, 7, opus_nacharbeiten=1)
assert D.choose_model(cfg, P, 7, "NACHARBEIT") == "sonnet"
assert D.choose_model({"max_opus_nacharbeit": 2}, P, 7, "NACHARBEIT") == "opus"
TAGS[7] = ["model:opus"]
assert D.choose_model(cfg, P, 7, "NACHARBEIT") == "opus", "Tag hat Vorrang"

# 5) Codex-Ergebnis aus der letzten Nachricht
f = Path.home() / "antwort.txt"
f.write_text("PR 12 erstellt.\n\n**HANDED_OVER**\n")
assert D.parse_codex_result(f)[0] == "HANDED_OVER"
assert D.parse_codex_result(Path.home() / "fehlt.txt")[0] is None

# 6) Review: Hat Codex umgesetzt, prüft Claude (auch wenn Codex frei ist); im Claude-Limit wartet es
@contextmanager
def fake_wt(p, ref, name, branch=None):
    wt = Path.home() / f"wt-{name}"
    (wt / ".agent-rules" / "prompts").mkdir(parents=True, exist_ok=True)
    (wt / ".agent-rules" / "prompts" / "review-agent.md").write_text("Runde $ROUND PR $PR_ID")
    yield wt
D.worktree = fake_wt
D.set_running = lambda *a, **k: None
D.backend = lambda cfg, kind: "abo"
D.review_fehlrunden = lambda *a: 0
D.tidy_threads = lambda *a: None
JOURNAL, AUFRUFE = [], []
D.journal = lambda e, **k: JOURNAL.append((e, k))
def claude_abo_lauf(cfg, wt, lp, prompt, t, modell, effort):
    AUFRUFE.append(("claude", modell, effort, prompt))
    (wt / "review-result.json").write_text(json.dumps({"verdict": "fail"}))
    return 0, None
def codex_lauf(cfg, phase, cmd, wt, lp, t, prompt, **k):
    AUFRUFE.append(("codex",))
    (wt / "review-result.json").write_text(json.dumps({"verdict": "fail"}))
    return 0, None, "gpt-6.2-sol"
D.claude_abo_lauf, D.codex_lauf = claude_abo_lauf, codex_lauf
D.queue_lernen = lambda *a: None
D.board_spalte = lambda *a: None
pr = {"pullRequestId": 9, "sourceRefName": "refs/heads/feature/1-x"}
job = {"project": P, "pr": pr, "iteration": 1, "wid": 1, "title": "T1", "phase": "REVIEW"}
rcfg = {"timeouts_min": {"REVIEW": 1}, "max_review_rounds": 2}
D.job_review(rcfg, job)
art, modell, effort, prompt = AUFRUFE[-1]
assert (art, modell, effort) == ("claude", "sonnet", "high"), AUFRUFE[-1]
assert "Umsetzung durch" in prompt and "jede geänderte Datei ganz" in prompt
assert [k["pruefer"] for e, k in JOURNAL if e == "review"] == ["Claude·sonnet/high"]
# Review nicht bestanden → Eskalation auch nach Codex-Umsetzung
assert D.mem(P, 1).get("escalated") is True
# Claude-Umsetzung → Codex prüft wie bisher
AUFRUFE.clear()
D.set_mem(P, 2, last_model="sonnet")
D.job_review(rcfg, dict(job, wid=2, pr=dict(pr, pullRequestId=10)))
assert AUFRUFE == [("codex",)], AUFRUFE
# Claude im Limit → Codex prüft nicht seine eigene Arbeit, sondern es wird gewartet
AUFRUFE.clear(); LIMITS.add("claude")
D.set_mem(P, 4, last_model="codex")
D.job_review(rcfg, dict(job, wid=4, pr=dict(pr, pullRequestId=11)))
assert AUFRUFE == [] and STATUS[-1][1] == "notSet" and "Claude-Limit" in STATUS[-1][2]
print("ALLE TESTS OK")
