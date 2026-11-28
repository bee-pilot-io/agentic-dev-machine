"""Fortsetzen statt neu beginnen (2026-11-23, ein Item: 2 h Umsetzung ins Zeitlimit, Neuversuch hätte bei main begonnen),
neueste Erkenntnisse in jeder Arbeitskopie, automatischer Anstoß bei Zeitgrenze, Herzschlag für den Wächter."""
import subprocess, sys
from datetime import datetime, timedelta
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import hostlib
hostlib.Ado = lambda: None
import dispatcher as D
EV = []
D.journal = lambda e, **k: EV.append((e, k))
D.push_recent = lambda *a: None

def sh(cwd, *a):
    return subprocess.run(a, cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()

tmp = Path.home() / "g"; tmp.mkdir()
remote, base = tmp / "remote.git", tmp / "base"
sh(tmp, "git", "init", "-q", "--bare", "-b", "main", str(remote))
sh(tmp, "git", "clone", "-q", str(remote), str(base))
for k, v in (("user.name", "T"), ("user.email", "t@x")):
    sh(base, "git", "config", k, v)
(base / "docs/agenten").mkdir(parents=True)
(base / "docs/agenten/erkenntnisse.md").write_text("# Lehren main\n")
(base / "a.txt").write_text("a\n")
sh(base, "git", "add", "-A"); sh(base, "git", "commit", "-qm", "init"); sh(base, "git", "push", "-q", "origin", "main")
P = {"project": "SHOP", "path": str(base)}

# 1) Kein Feature-Branch → nichts fortzusetzen
assert D.arbeits_branch(P, 77) == (None, None)

# 2) Zwischenstand sichern: geänderte versionierte Datei wird committet und gepusht, neue (ungeprüfte) Datei nicht
wt = tmp / "wt"
sh(base, "git", "worktree", "add", "-q", "-b", "feature/77-x", str(wt), "origin/main")
(wt / "a.txt").write_text("a\nhalb fertig\n")
(wt / "geheim.env").write_text("TOKEN=1\n")
assert D.zwischenstand_sichern(P, 77, wt, "Zeitlimit") == "feature/77-x"
assert "Zwischenstand" in sh(wt, "git", "log", "-1", "--format=%s")
assert "geheim.env" not in sh(wt, "git", "show", "--stat", "HEAD")
assert sh(base, "git", "ls-remote", "origin", "refs/heads/feature/77-x")
assert D.mem(P, 77)["fortsetzen"]["gepusht"] is True
# Detached/main → nichts sichern
assert D.zwischenstand_sichern(P, 78, base, "Zeitlimit") is None

# 3) Neuer Lauf findet den Branch (nicht gemergt) – auch wenn nur lokal
name, sha = D.arbeits_branch(P, 77)
assert name == "feature/77-x" and sha == sh(wt, "git", "rev-parse", "HEAD"), (name, sha)
sh(base, "git", "worktree", "remove", "--force", str(wt))
sh(base, "git", "branch", "feature/79-nur-lokal", sha)
assert D.arbeits_branch(P, 79)[0] == "feature/79-nur-lokal"
# schon gemergter Branch zählt nicht
sh(base, "git", "branch", "feature/80-alt", "origin/main")
assert D.arbeits_branch(P, 80) == (None, None)

# 4) Erkenntnisse: Branch agenten/erkenntnisse hat Vorrang vor main
blob_main = D.erkenntnis_quelle(base)[1]
assert blob_main
wt2 = tmp / "wt2"
sh(base, "git", "worktree", "add", "-q", "-b", "agenten/erkenntnisse", str(wt2), "origin/main")
(wt2 / "docs/agenten/erkenntnisse.md").write_text("# Lehren neu\n- Code-Namen englisch\n")
sh(wt2, "git", "commit", "-qam", "neu"); sh(wt2, "git", "push", "-q", "origin", "agenten/erkenntnisse")
sh(base, "git", "fetch", "-q", "origin")
ref, blob = D.erkenntnis_quelle(base)
assert ref == "origin/agenten/erkenntnisse" and blob != blob_main
ziel = tmp / "ziel"; ziel.mkdir()
D.erkenntnisse_einsetzen(base, ziel)
assert "Code-Namen englisch" in (ziel / ".agent-rules/erkenntnisse-aktuell.md").read_text()

# 5) Zeitbudget nennt Uhrzeiten
h = D.zeitbudget_hinweis({"timeouts_min": {"UMSETZUNG": 120}}, "UMSETZUNG")
assert f"{datetime.now() + timedelta(minutes=120):%H:%M}" in h and "nicht lokal" in h

# 6) Zeitgrenze: erst zweimal automatisch anstoßen, dann Meldung
GEMELDET = []
D.notify = lambda *a, **k: GEMELDET.append(a)
alt = (datetime.now().astimezone() - timedelta(hours=7)).isoformat()
item = {"id": 90, "fields": {"System.State": "Active", "System.Title": "t", "System.Tags": "",
        "Custom.Agent": "dev-agent/host-1", "Microsoft.VSTS.Common.StateChangeDate": alt}}
cfg = {"projects": [P]}
D.set_mem(P, 90, runs_UMSETZUNG=4)
D.time_limits(cfg, {"SHOP": [item]}, gestartet={("SHOP", 90)})
assert not GEMELDET and D.mem(P, 90)["runs_UMSETZUNG"] == 4
assert "auto_anstoss" not in D.mem(P, 90), "bereits gestartet, auch wenn der kurze Job schon fertig ist"
D.time_limits(cfg, {"SHOP": [item]})
assert not GEMELDET and D.mem(P, 90)["runs_UMSETZUNG"] == 0 and D.mem(P, 90)["auto_anstoss"]["n"] == 1
D.time_limits(cfg, {"SHOP": [item]})
assert not GEMELDET, "zweiter Anstoß erst nach weiterer Grenzzeit (7 h < 2 × 6 h)"
item["fields"]["Microsoft.VSTS.Common.StateChangeDate"] = (datetime.now().astimezone() - timedelta(hours=13)).isoformat()
D.time_limits(cfg, {"SHOP": [item]})          # neuer Statuswechsel-Zeitpunkt → neue Zählung, n = 1
D.time_limits(cfg, {"SHOP": [item]})   # 13 h ≥ 2 × 6 h → n = 2
assert D.mem(P, 90)["auto_anstoss"]["n"] == 2 and not GEMELDET
LOTSE = []
D.lotse_anfordern = lambda p, wid, titel, grund, art: LOTSE.append((wid, art)) or True
D.time_limits(cfg, {"SHOP": [item]})
assert LOTSE == [(90, "haenger")] and not GEMELDET, "nach zwei Anstößen zuerst der Ticket-Lotse"
# Lotse ausgeschöpft → Mensch (neuer Statuswechsel, wieder zwei Anstöße)
D.lotse_anfordern = lambda *a: False
item["fields"]["Microsoft.VSTS.Common.StateChangeDate"] = (datetime.now().astimezone() - timedelta(hours=25)).isoformat()
for _ in range(3):
    D.time_limits(cfg, {"SHOP": [item]})
assert len(GEMELDET) == 1, "nach zwei automatischen Anstößen und ohne Lotse den Menschen fragen"

# ein Item: Ein grüner PR mit ausstehender Pflichtfreigabe ist kein Hänger.
P["repo_id"] = "r"
cfg = {"projects": [P], "menschliche_freigabe": True, "mensch_reviewer_id": "mensch"}
seit = (datetime.now().astimezone() - timedelta(hours=9)).isoformat()
ticket = {"id": 55997, "fields": dict(item["fields"], **{
    "System.State": "In Review", "Custom.AutonomyLevel": "Agent + Review",
    "Microsoft.VSTS.Common.StateChangeDate": seit,
})}
pr = {"pullRequestId": 10964, "status": "active", "mergeStatus": "succeeded",
      "autoCompleteSetBy": {"id": "agent"}, "reviewers": [{"id": "mensch", "isRequired": True, "vote": 0}]}
D.eigene_prs = lambda p, it: [pr]


class FreigabeAdo:
    iteration = 1

    def last_iteration(self, *args):
        return self.iteration

    def pr_statuses(self, *args):
        return [{"id": n, "context": {"genre": "bee-agent", "name": name},
                 "state": "succeeded", "iterationId": 1} for n, name in enumerate(("ci", "review"))]


D.ado = FreigabeAdo()
GEMELDET.clear()
D.set_mem(P, 55997, runs_NACHARBEIT=4)
D.time_limits(cfg, {"SHOP": [ticket]})
assert D.mem(P, 55997)["runs_NACHARBEIT"] == 4 and "auto_anstoss" not in D.mem(P, 55997)
D.set_mem(P, 55997, auto_anstoss={"schluessel": f"In Review:{seit}", "n": 2})
D.time_limits(cfg, {"SHOP": [ticket]})
assert not GEMELDET and "zeitgrenze_gemeldet" not in D.mem(P, 55997)
# Alter Prüfstand, Konflikt oder erteilte Freigabe: Die normale Zeitprüfung greift wieder.
D.ado.iteration = 2
assert not D.wartet_auf_pr_freigabe(cfg, P, ticket)
D.ado.iteration = 1
pr["mergeStatus"] = "conflicts"
assert not D.wartet_auf_pr_freigabe(cfg, P, ticket)
pr["mergeStatus"] = "succeeded"
pr["reviewers"][0]["vote"] = 10
D.time_limits(cfg, {"SHOP": [ticket]})
assert len(GEMELDET) == 1 and D.mem(P, 55997)["zeitgrenze_gemeldet"] == f"In Review:{seit}"

# 7) Herzschlag-Alter für den Wächter im Host-Bot
bot_src = Path(sys.argv[1]) / "bot.py"
ns = {}
code = bot_src.read_text()
start = code.index("HERZSCHLAG_GRENZE_MIN"); ende = code.index("def waechter_schleife")
exec("from datetime import datetime\n" + code[start:ende], ns)
jetzt = datetime(2026, 11, 23, 12, 0)
assert ns["herzschlag_alter_min"]({}, jetzt) == (None, None)
alter, grenze = ns["herzschlag_alter_min"]({"herzschlag": "2026-11-23T11:30:00", "herzschlag_grund": "abfrage"}, jetzt)
assert round(alter) == 30 and grenze == 20
assert ns["herzschlag_alter_min"]({"herzschlag": "2026-11-23T11:30:00", "herzschlag_grund": "ausrollen"}, jetzt)[1] == 150
print("ALLE TESTS OK")
