"""Flow v3: eine Sitzung je Ticket – Analyse → Planung → Umsetzung → Review/Nachbessern → Bericht, Fragen halten die
Sitzung an (Antwort im Ticket oder über „Braucht dich“), dieselbe Claude-Sitzung wird fortgesetzt (--resume)."""
import json
import sys
from contextlib import contextmanager
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import hostlib

LOG, KOMMENTARE, ITEMS = [], {}, {}
UHR = {"n": 0}


def zeit():
    UHR["n"] += 1
    return f"2026-11-29T08:00:{UHR['n']:02d}.000Z"


def it(wid, st, tags=""):
    return {"id": wid, "fields": {"System.State": st, "System.Title": f"T{wid}", "System.Tags": tags,
                                  "Custom.Agent": "dev-agent/host-test", "System.Description": "Beschreibung",
                                  "Microsoft.VSTS.Common.AcceptanceCriteria": "- AC1"}, "relations": []}


class FakeAdo(hostlib.AdoFachlich):
    def me(s): return {"id": "agent"}
    def item(s, proj, wid): return ITEMS[wid]
    def update_item(s, proj, wid, f):
        LOG.append(("update", wid, dict(f)))
        if "System.State" in f:
            ITEMS[wid]["fields"]["System.State"] = f["System.State"]
    def set_tags(s, proj, wid, add=(), remove=()):
        t = {x for x in ITEMS[wid]["fields"]["System.Tags"].split("; ") if x} | set(add)
        ITEMS[wid]["fields"]["System.Tags"] = "; ".join(sorted(t - set(remove)))
    def add_comment(s, proj, wid, text):
        c = {"id": f"c{UHR['n'] + 1}", "text": text, "createdBy": {"id": "agent"}, "createdDate": zeit()}
        KOMMENTARE.setdefault(wid, []).insert(0, c)
        return c
    def comments(s, proj, wid, top=20): return KOMMENTARE.get(wid, [])[:top]
    def pr_anlegen(s, *a, **k): LOG.append(("pr", a[2], a[4])); return 77
    def offene_item_ids(s, proj): return [w for w, i in ITEMS.items() if i["fields"]["System.State"] not in ("Closed", "Removed")]
    def items(s, proj, ids): return [ITEMS[w] for w in ids if w in ITEMS]
    def vorgaenger_link(s, proj, nach, vor, grund=""):
        LOG.append(("vorgaenger", nach, vor))
        ITEMS[nach]["relations"].append({"rel": "System.LinkTypes.Dependency-Reverse", "url": f"x/{vor}"})
    def board_spalte(s, *a): pass


hostlib.Ado = FakeAdo
import dispatcher as D
import sitzung as S
D.notify = lambda *a, **k: LOG.append(("notify", a[0][:40]))
SPALTEN = []
D.board_spalte = lambda p, wid, name: SPALTEN.append((wid, name))
D.agent_id = lambda r: "dev-agent/host-test"
P = {"project": "SHOP", "repo_id": "r", "repo": "acme/shop", "path": "/nicht-da"}
cfg = {"timeouts_min": {"PLAN": 5, "UMSETZUNG": 5, "NACHARBEIT": 5}, "max_review_rounds": 2}

# 1) Ready for Agent → Sitzung startet mit der Analyse; Spalte „Analyse“, Agent zugewiesen
ITEMS[1] = it(1, "Ready for Agent")
jobs = S.jobs(D, cfg, P, [ITEMS[1]], set())
assert [(j["phase"], j["schritt"]) for j in jobs] == [("SITZUNG", "ANALYSE")], jobs
assert ITEMS[1]["fields"]["System.State"] == "Analyse"
assert ("update", 1, {"Custom.Agent": "dev-agent/host-test"}) in LOG

# 2) Ein Schritt: Claude-Aufruf, beim ersten Mal ohne --resume, danach mit derselben Sitzung
WT = Path.home() / "wt-1"
(WT / ".git").mkdir(parents=True, exist_ok=True)
S.setzen(D, P, 1, wt=str(WT), branch="feature/AB1-t1")
D.backend = lambda cfg, kind: "abo"
D.main_einmischen = lambda wt: True
D.set_running = lambda *a, **k: None
D.journal_usage = lambda *a, **k: None
AUFRUFE = []


def lauf(ergebnis):
    def run_logged(cmd, cwd, lp, timeout, env=None):
        AUFRUFE.append(cmd)
        Path(lp).parent.mkdir(parents=True, exist_ok=True)
        Path(lp).write_text(json.dumps({"type": "system", "subtype": "init", "session_id": "sid-1"}) + "\n")
        S.ergebnis_datei(D, P, 1).write_text(json.dumps(ergebnis))
        return 0, None
    D.run_logged = run_logged


frage = {"titel": "Datenquelle", "frage": "Welche Quelle?", "optionen": [{"k": "A", "name": "API", "text": "über die API"},
                                                                       {"k": "B", "name": "Datei", "text": "per Import"}],
         "empfehlung": "A", "begruendung": "aktuell"}
lauf({"status": "frage", "text": "Leitfaden-Entwurf", "bereiche": ["src/import"], "fragen": [frage]})
S.job_sitzung(D, cfg, {"project": P, "wid": 1, "schritt": "ANALYSE", "title": "T1"})
assert "--resume" not in AUFRUFE[-1] and "Ticket" in AUFRUFE[-1][2]
s = S.lesen(D, P, 1)
assert s["wartet"] and s["id"] == "sid-1" and "needs-human" in ITEMS[1]["fields"]["System.Tags"]
# Die Fragen stehen im F1/F2-Format → „Braucht dich“ und Telegram erkennen sie
fragen = hostlib.parse_fragen(KOMMENTARE[1][0]["text"])
assert fragen and fragen[0]["nr"] == "F1" and len(fragen[0]["optionen"]) == 2

# 3) Solange niemand antwortet: kein Job. Antwort im Ticket (Mensch) → weiter in derselben Sitzung
assert S.jobs(D, cfg, P, [ITEMS[1]], set()) == []
KOMMENTARE[1].insert(0, {"id": "m1", "text": "F1: A", "createdBy": {"id": "mensch"}, "createdDate": zeit()})
jobs = S.jobs(D, cfg, P, [ITEMS[1]], set())
assert [(j["phase"], j["schritt"]) for j in jobs] == [("SITZUNG", "ANALYSE")]
assert S.lesen(D, P, 1)["antwort"] == "F1: A" and "needs-human" not in ITEMS[1]["fields"]["System.Tags"]
lauf({"status": "weiter", "text": "Leitfaden", "bereiche": ["src/import"]})
S.job_sitzung(D, cfg, {"project": P, "wid": 1, "schritt": "ANALYSE", "title": "T1"})
assert AUFRUFE[-1][-2:] == ["--resume", "sid-1"] and "Antwort des Menschen" in AUFRUFE[-1][2]
assert S.lesen(D, P, 1)["schritt"] == "PLANUNG" and ITEMS[1]["fields"]["System.State"] == "Planning"
assert KOMMENTARE[1][0]["text"].startswith("## 🧭 Integrationsleitfaden")

# 4) Planung → Umsetzung (Plan mit BEREICHE-Zeile)
lauf({"status": "weiter", "text": "Plan", "bereiche": ["src/import"]})
S.job_sitzung(D, cfg, {"project": P, "wid": 1, "schritt": "PLANUNG", "title": "T1"})
assert S.lesen(D, P, 1)["schritt"] == "UMSETZUNG" and "BEREICHE: src/import" in KOMMENTARE[1][0]["text"]
assert SPALTEN[-1] == (1, "Planned")               # geplant, Umsetzung noch nicht gestartet (z. B. wartet auf Vorgänger)

# 5) Reihenfolge der Umsetzung: überlappende Bereiche → Board-Rang entscheidet (keine gegenseitige Blockade, kein Zufall);
#    eine belegte Spur (Umsetzung bis Merge) hält höher eingeordnete Tickets ebenfalls zurück; offene Vorgänger halten an
ITEMS[2] = it(2, "Active")
S.setzen(D, P, 2, schritt="UMSETZUNG", bereiche=["src/import/csv"])
jobs = S.jobs(D, cfg, P, [ITEMS[1], ITEMS[2]], set())
assert [j["wid"] for j in jobs] == [1] and S.lesen(D, P, 2)["wartet_auf_spur"] == 1, jobs
jobs = S.jobs(D, cfg, P, [ITEMS[2], ITEMS[1]], set())            # Rang umgekehrt → Ticket 2 zuerst
assert [j["wid"] for j in jobs] == [2] and S.lesen(D, P, 1)["wartet_auf_spur"] == 2, jobs
S.setzen(D, P, 2, spur=True, schritt="REVIEW")                     # Ticket 2 im Review: Spur bis zum Merge belegt
jobs = S.jobs(D, cfg, P, [ITEMS[1], ITEMS[2]], set())
assert jobs == [] and S.lesen(D, P, 1)["wartet_auf_spur"] == 2, jobs
S.setzen(D, P, 2, spur=False, schritt="UMSETZUNG", bereiche=["docs"])
ITEMS[9] = it(9, "In Review")
ITEMS[2]["relations"].append({"rel": "System.LinkTypes.Dependency-Reverse", "url": "x/9"})
jobs = S.jobs(D, cfg, P, [ITEMS[1], ITEMS[2]], set())
assert [j["wid"] for j in jobs] == [1] and S.lesen(D, P, 2)["wartet_auf"] == [9], jobs   # Vorgänger 9 nicht gemergt
ITEMS[9]["fields"]["System.State"] = "Closed"
jobs = S.jobs(D, cfg, P, [ITEMS[1], ITEMS[2]], set())
assert sorted(j["wid"] for j in jobs) == [1, 2] and S.lesen(D, P, 2)["wartet_auf"] == [], jobs
S.setzen(D, P, 2, schritt="PLANUNG")

# 5b) Analyse plant die Reihenfolge: Vorgänger werden eingetragen – nur offene, ohne Duplikat und ohne Zyklus
ITEMS[7] = it(7, "Ready for Agent")
ITEMS[8] = it(8, "Planning")
ITEMS[8]["relations"].append({"rel": "System.LinkTypes.Dependency-Reverse", "url": "x/7"})   # 8 wartet auf 7
assert S.vorgaenger_eintragen(D, P, 7, ["AB#8", "AB#9", "AB#7", "3"]) == [], LOG[-3:]          # Zyklus/erledigt/selbst
assert S.vorgaenger_eintragen(D, P, 8, ["AB#2"]) == [2] and ("vorgaenger", 8, 2) in LOG
assert S.vorgaenger_eintragen(D, P, 8, ["AB#2"]) == []                                          # schon verknüpft
assert "AB#2 · Active · T2" in S.andere_tickets(D, P, 7)

# 6) Umsetzung → Push, PR, In Review
GIT = []
def git(path, *args, check=True, timeout=600):
    GIT.append(args)
    class R:
        returncode = 0
        stdout = "2" if args[:2] == ("rev-list", "--count") else ""
    return R()
D.git = git
lauf({"status": "weiter", "text": "Umgesetzt", "pr_titel": "Import", "annahmen": ["CSV mit Semikolon"]})
S.job_sitzung(D, cfg, {"project": P, "wid": 1, "schritt": "UMSETZUNG", "title": "T1"})
assert (1, "In Development") in SPALTEN, SPALTEN   # Karte wandert beim Start der Umsetzung aus „Planned“
s = S.lesen(D, P, 1)
assert s["schritt"] == "REVIEW" and s["pr"] == 77 and ITEMS[1]["fields"]["System.State"] == "In Review"
assert any(a[0] == "push" for a in GIT) and ("pr", "feature/AB1-t1", "AB#1 Import") in LOG

# 7) Review nicht bestanden → Befunde zurück an dieselbe Sitzung; nach max. Runden fragt sie den Menschen
D.open_findings = lambda p, wid: ([("BLOCKER", "src/a.py", "Fehler X", 1)], 77)
assert S.review_ergebnis(D, cfg, P, 1, {"pullRequestId": 77}, "fail", 1)
s = S.lesen(D, P, 1)
assert s["schritt"] == "NACHBESSERN" and "Fehler X" in s["befunde"] and not s.get("wartet")
S.setzen(D, P, 1, schritt="REVIEW")
assert S.review_ergebnis(D, cfg, P, 1, {"pullRequestId": 77}, "fail", 2)
assert S.lesen(D, P, 1)["wartet"] and "needs-human" in ITEMS[1]["fields"]["System.Tags"]
# CI rot → Nachbessern mit Protokoll
S.setzen(D, P, 1, schritt="REVIEW", wartet=False)
assert S.ci_ergebnis(D, P, 1, "Prüfungen fehlgeschlagen\nFAILED test_x")
assert S.lesen(D, P, 1)["schritt"] == "NACHBESSERN" and "FAILED test_x" in S.lesen(D, P, 1)["befunde"]

# 8) Merge erkannt → Abschlussbericht, auch wenn das Ticket nicht mehr offen ist; danach fertig, Arbeitskopie weg
S.setzen(D, P, 1, schritt="REVIEW")
assert S.gemerged(D, P, 1, "T1")
jobs = S.jobs(D, cfg, P, [], set())
assert [(j["wid"], j["schritt"]) for j in jobs] == [(1, "BERICHT")], jobs
D.reste_beenden = lambda wt: 0
D.remove_tree = lambda wt: None
lauf({"status": "weiter", "text": "Fertig: Import umgesetzt"})
S.job_sitzung(D, cfg, {"project": P, "wid": 1, "schritt": "BERICHT", "title": "T1"})
assert S.lesen(D, P, 1)["schritt"] == "FERTIG" and KOMMENTARE[1][0]["text"].startswith("## ✅ Abschlussbericht")
assert not S.lesen(D, P, 1).get("spur"), "Spur nach dem Merge frei"

# 9) Ohne Claude-Abo (Limit) wartet die Sitzung, ohne den Schritt zu verlieren
D.backend = lambda cfg, kind: None
S.setzen(D, P, 2, schritt="PLANUNG")
n = len(AUFRUFE)
S.job_sitzung(D, cfg, {"project": P, "wid": 2, "schritt": "PLANUNG", "title": "T2"})
assert len(AUFRUFE) == n and S.lesen(D, P, 2)["schritt"] == "PLANUNG"

# 10) Analyse-Tickets (Label „Analyse“) bleiben codefreie Analyse-Jobs
ITEMS[3] = it(3, "Ready for Agent", "Analyse")
D.analyse.ist_analyse = lambda i, has_tag: i["id"] == 3
assert [(j["phase"], j["wid"]) for j in S.jobs(D, cfg, P, [ITEMS[3]], set())] == [("ANALYSE", 3)]
# 11) Übernahme aus dem alten Ablauf: offener PR mit abgelehntem Review → Nachbessern; ohne PR → Analyse
D.analyse.ist_analyse = lambda i, has_tag: False
D.backend = lambda cfg, kind: "abo"
ITEMS[4] = it(4, "In Review")
ITEMS[5] = it(5, "Active")
D.linked_pr_ids = lambda item, repo=None: [40] if item["id"] == 4 else []
D.ado.pr = lambda proj, repo, pid: {"pullRequestId": pid, "status": "active", "sourceRefName": "refs/heads/feature/AB4-x",
                                    "mergeStatus": "succeeded"}
D.ado.last_iteration = lambda *a: 2
D.pr_stand = lambda p, pid, it_id: {"ci": "succeeded", "review": "failed"}
D.open_findings = lambda p, wid: ([("BLOCKER", "", "Befund alt", 1)], 40)
jobs = S.jobs(D, cfg, P, [ITEMS[4], ITEMS[5]], set())
s4, s5 = S.lesen(D, P, 4), S.lesen(D, P, 5)
assert s4["schritt"] == "NACHBESSERN" and s4["pr"] == 40 and s4["branch"] == "feature/AB4-x" and s4["spur"]
assert "Befund alt" in s4["befunde"] and s5["schritt"] == "ANALYSE" and ITEMS[5]["fields"]["System.State"] == "Analyse"
assert sorted((j["wid"], j["schritt"]) for j in jobs) == [(4, "NACHBESSERN"), (5, "ANALYSE")], jobs
# Ruhende Tickets (needs-human aus dem alten Ablauf) werden nicht übernommen, bis ein Mensch sie freigibt
ITEMS[6] = it(6, "In Review", "needs-human")
assert S.jobs(D, cfg, P, [ITEMS[6]], set()) == [] and not S.lesen(D, P, 6)
print("ALLE TESTS OK")
