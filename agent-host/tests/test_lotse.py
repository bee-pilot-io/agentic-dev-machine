"""Ticket-Lotse: wird statt des Menschen gerufen (höchstens lotse_max-mal je Item), Entscheidungen werden regelbasiert
ausgeführt; akzeptieren ist bei Security/Datenverlust/Code-Namen/Kriterium gesperrt."""
import json
import sys
from contextlib import nullcontext
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import hostlib
LOG = []
class FakeAdo:
    def __init__(s): s.tags = {}; s.state = {}
    def set_tags(s, proj, wid, add=(), remove=()):
        t = s.tags.setdefault(wid, set()); t |= set(add); t -= set(remove); LOG.append(("tags", wid, tuple(add), tuple(remove)))
    def update_item(s, proj, wid, f): s.state[wid] = f.get("System.State", s.state.get(wid)); LOG.append(("update", wid, f))
    def add_comment(s, proj, wid, t): LOG.append(("kommentar", wid, t))
    def create_item(s, proj, typ, f): LOG.append(("neu", f["System.Title"])); return {"id": 999}
    def req(s, *a, **k): LOG.append(("req",)); return {}
    def set_thread_status(s, *a): LOG.append(("thread",) + a[-2:])
    def last_iteration(s, *a): return 3
    def post_status(s, proj, repo, pr, name, state, desc, it): LOG.append(("status", pr, name, state))
    def set_autocomplete(s, *a): LOG.append(("autocomplete",))
    def comments(s, *a, **k): return []
    def me(s): return {"id": "agent"}
    def item(s, proj, wid):
        return {"id": wid, "fields": {"System.State": s.state.get(wid, "In Review"),
                                     "System.Tags": "; ".join(s.tags.get(wid, set())), "Custom.Agent": "dev-agent/host-test"}}
    def pr_statuses(s, *a):
        return [{"id": 1, "iterationId": 3, "context": {"genre": "bee-agent", "name": "review"}, "state": "failed"}]
hostlib.Ado = FakeAdo
import dispatcher as D
ado = D.ado
D.notify = lambda *a, **k: LOG.append(("notify", a[0][:40]))
D.board_spalte = lambda *a: None
D.load_config = lambda: {"lotse_max": 2}
D.open_findings = lambda p, wid: ([], None)
P = {"project": "SHOP", "repo_id": "r", "repo": "beispiel"}
cfg = {"max_review_rounds": 2}

# 1) Eskalation geht zuerst an den Lotsen, nicht an den Menschen
D.escalate_to_human(P, 5, "T5", "2 Review-Runden ohne Bestehen")
q = hostlib.read_json("lotse")["queue"]
assert [x["wid"] for x in q] == [5] and "lotse" in ado.tags[5] and not any(e[0] == "notify" for e in LOG)
D.escalate_to_human(P, 5, "T5", "nochmal")                       # schon in der Warteschlange → kein Duplikat
assert len(hostlib.read_json("lotse")["queue"]) == 1

# 2) fortsetzen: Anleitung gespeichert, eine Runde mehr, Nacharbeit, Tags weg
D.lotse_ausfuehren(cfg, P, 5, "T5", {"aktion": "fortsetzen", "ursache": "u", "begruendung": "b", "anleitung": "Nur X fixen"},
                   [], 77, "review")
m = D.mem(P, 5)
assert m["lotse_anleitung"] == "Nur X fixen" and m["review_round"] == 1 and m["fehlrunden_pr_77"] == 1 and m["lotse_n"] == 1
assert ado.state[5] == "Active" and "changes-requested" in ado.tags[5] and "lotse" not in ado.tags[5]

# 3) akzeptieren mit reinen Hinweisen: Folge-Ticket, Review grün, Auto-Complete, In Review
LOG.clear()
bef = [("BLOCKER", "a.sh", "Sperrdatei bei fremder umask", 11)]
D.lotse_ausfuehren(cfg, P, 6, "T6", {"aktion": "akzeptieren", "befunde": [{"einstufung": "hinweis", "kategorie": "sonstiges"}],
                                      "folge_ticket": {"titel": "Skript härten"}}, bef, 88, "review")
assert ("neu", "Skript härten") in LOG and ("status", 88, "review", "succeeded") in LOG and ("autocomplete",) in LOG
assert ado.state[6] == "In Review" and D.mem(P, 6)["bestanden_pr_88"] is True

# 4) Schutzregel: Security-BLOCKER → nie akzeptieren (mit Anleitung → fortsetzen)
LOG.clear()
bef = [("BLOCKER", "x.cs", "Security: Secret im Log", 12)]
D.lotse_ausfuehren(cfg, P, 7, "T7", {"aktion": "akzeptieren", "anleitung": "Secret entfernen", "befunde": []}, bef, 89, "review")
assert not any(e[0] == "neu" for e in LOG) and ado.state[7] == "Active", LOG
# … und auch, wenn der Lotse selbst eine Sperr-Kategorie nennt
LOG.clear()
D.lotse_ausfuehren(cfg, P, 8, "T8", {"aktion": "akzeptieren", "befunde": [{"einstufung": "hinweis", "kategorie": "code-namen"}]},
                   [], 90, "review")
assert not any(e[0] == "neu" for e in LOG)
assert any(e[0] == "notify" and "Entscheidung" in e[1] for e in LOG), "ohne Anleitung → Mensch"

# 5) neu_planen: zurück auf Ready for Agent mit Anleitung für den Plan
D.lotse_ausfuehren(cfg, P, 9, "T9", {"aktion": "neu_planen", "anleitung": "kleiner schneiden"}, [], None, "blocker")
assert ado.state[9] == "Ready for Agent" and D.mem(P, 9)["lotse_anleitung"] == "kleiner schneiden"

# 6) Höchstens lotse_max Einsätze, danach der Mensch
D.set_mem(P, 5, lotse_n=2)
LOG.clear()
D.escalate_to_human(P, 5, "T5", "wieder fest")
assert any(e[0] == "notify" and "Entscheidung" in e[1] for e in LOG), LOG

# 7) Entscheidungen für den Monitor protokolliert
ent = hostlib.read_json("lotse")["entscheidungen"]
assert ent[0]["wid"] in (8, 9) and {e["aktion"] for e in ent} >= {"fortsetzen", "akzeptieren", "neu_planen", "mensch"}

# 8) Der Dispatcher steuert den Review-Übergang auch mit einem alten Prompt im PR.
wt = Path.home() / "review"
regeln = wt / ".agent-rules" / "prompts"
regeln.mkdir(parents=True)
(regeln / "review-agent.md").write_text("Runde $ROUND: Setze bei Eskalation needs-human.")
D.worktree = lambda *a: nullcontext(wt)
D.backend = lambda *a: "abo"
D.set_running = lambda *a, **k: None
D.tidy_threads = lambda *a: None


def review_lauf(wid, urteil, fehlrunden):
    pr = {"pullRequestId": wid + 100, "sourceRefName": f"refs/heads/feature/{wid}-test", "status": "active",
          "createdBy": {"id": "agent"}}
    D.set_mem(P, wid, **{f"fehlrunden_pr_{pr['pullRequestId']}": fehlrunden})

    def pruefen(cfg, phase, cmd, cwd, lp, timeout, prompt, **kw):
        assert "Ändere weder seinen State noch seine Tags" in prompt
        (cwd / "review-result.json").write_text(json.dumps({"verdict": urteil, "blocker": 1}))
        return 0, None, "Codex"

    D.codex_lauf = pruefen
    D.job_review(dict(cfg, notify_job_start=False, timeouts_min={"REVIEW": 1}),
                 {"project": P, "wid": wid, "pr": pr, "iteration": 3, "title": f"T{wid}"})
    assert ("status", pr["pullRequestId"], "review", "failed") in LOG
    return pr


review_lauf(10, "fail", 0)
assert ado.state[10] == "Active" and {"changes-requested", "review-round-2"} <= ado.tags[10]
LOG.clear()
vor_review = ado.item("SHOP", 11)
pr = review_lauf(11, "fail", 1)
review_lauf(12, "escalate", 0)
assert {11, 12} <= {x["wid"] for x in hostlib.read_json("lotse")["queue"]}
assert ado.tags[11] == ado.tags[12] == {"lotse"}
assert not any(e[0] in ("update", "notify", "autocomplete") for e in LOG)

# 9) Die Zustandsprüfung lässt die Eskalation beim Lotsen und hilft weiterhin bei hängender Nacharbeit.
D.eigene_prs = lambda p, it: [pr]
D.state_check({"projects": [P]}, {"SHOP": [vor_review, ado.item("SHOP", 12), ado.item("SHOP", 13)]})
assert ado.item("SHOP", 11)["fields"]["System.State"] == "In Review" and ado.tags[11] == {"lotse"}
assert ado.item("SHOP", 12)["fields"]["System.State"] == "In Review" and ado.tags[12] == {"lotse"}
assert ado.state[13] == "Active" and "changes-requested" in ado.tags[13]

# 10) Ursache an der Maschine: blockiert ohne automatischen Neuversuch, Telegram ohne „Noch eine Runde“
KN = []
D.notify = lambda text, buttons=None, **k: KN.append((text, buttons))
ado.tags[20] = {"lotse", "changes-requested"}
D.set_mem(P, 20, ci_failures=4, runs_NACHARBEIT=3)
D.lotse_ausfuehren(cfg, P, 20, "T20", {"aktion": "umgebung", "ursache": "Chromium startet nicht",
                                       "behebung": "sudo npx playwright install-deps chromium"}, [], 90, "ci")
m = D.mem(P, 20)
assert m["blocked_art"] == "umgebung" and m["ci_failures"] == 0 and m["runs_NACHARBEIT"] == 0, m
assert ado.tags[20] == {"blocked"}, ado.tags[20]
text, knoepfe = KN[-1]
daten = [b["callback_data"] for reihe in knoepfe for b in reihe]
assert "Maschine" in text and "playwright install-deps" in text
assert daten == ["blk_retry|SHOP|20", "esc_hold|SHOP|20"] and not any(d.startswith("esc_retry") for d in daten), daten
assert D.wartet_auf_mensch(P, ado.item("SHOP", 20))
# Die Blocker-Prüfung nimmt es nicht von selbst wieder auf (auch nach langer Zeit)
D.set_mem(P, 20, blocked_seit="2026-01-01T00:00:00+00:00", blocker_eskaliert=False)
vorher = set(ado.tags[20])
D.offene_vorgaenger = lambda p, it: []
D.blocker_pruefung({"projects": [P]}, {"SHOP": [ado.item("SHOP", 20)]})
assert ado.tags[20] == vorher and not hostlib.read_json("lotse")["queue"] or 20 not in {x["wid"] for x in hostlib.read_json("lotse")["queue"]}
assert "blocked" in ado.tags[20]
print("ALLE TESTS OK")
