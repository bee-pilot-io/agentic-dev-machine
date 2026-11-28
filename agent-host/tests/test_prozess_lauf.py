"""Prozess-Lern-Job mit nachgebautem Codex: Patch nur für erlaubte Dateien, Regelwerk-Patch (kein Push, kein PR von der
Maschine – der Update-Timer des Admins legt nach der Freigabe den PR auf GitHub an), Vorschlag im Zustand."""
import sys, json, subprocess
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import hostlib
prs = []
class FakeAdo:
    def req(s, m, url, body=None):
        prs.append((url, body)); return {"pullRequestId": 4711}
hostlib.Ado = FakeAdo
import dispatcher as D, prozess
home = hostlib.HOME
D.REGELWERK_DIR = home / "agent-host" / "regelwerk"
(D.REGELWERK_DIR / "flow").mkdir(parents=True)
(D.REGELWERK_DIR / "flow" / "06.md").write_text("Regel\n")
(D.REGELWERK_DIR / ".stand").write_text("v1.0.0\n")
seed = home / "seed"; seed.mkdir()
D.LOG_DIR = home / "logs"
def fake_codex(cmd, cwd, lp, timeout, env=None, input_text=None, aendern="dispatcher.py"):
    arbeit = Path(cwd)
    assert "$AH" not in input_text and "Signale" in input_text
    with open(arbeit / "agent-host" / aendern, "a") as f:
        f.write("\n# Prozess-Korrektur\n")
    (arbeit / "regelwerk" / "flow" / "06.md").write_text("Regel\nNeu: Vorab-Review prüfen\n")
    (arbeit / "prozess.json").write_text(json.dumps({"titel": "Vorab blind", "problem": "p", "ursache": "u",
                                                     "korrektur": "k", "risiko": "gering"}))
    return 0, None
D.run_logged = fake_codex
cfg = {"projects": [{"project": "SHOP", "path": str(seed)}], "agent_konto": {"name": "A", "email": "a@a"}}
auswahl = {"vorab:1": {"art": "vorab_blind", "beleg": "PR 1", "zeit": "x", "status": "in_arbeit"}}
with hostlib.locked_json("prozess") as st:
    st["signale"] = dict(auswahl)
prozess.lauf(D, cfg, auswahl)
st = hostlib.read_json("prozess")
(vid, v), = st["vorschlaege"].items()
assert v["status"] == "wartet" and v["dateien"] == ["dispatcher.py"] and Path(v["patch"]).read_text().count("Prozess-Korrektur") == 1
rw = Path(v["patch_regelwerk"]).read_text()
assert "+Neu: Vorab-Review prüfen" in rw and "a/flow/06.md" in rw and ".stand" not in rw, rw
assert prs == [], "die Maschine legt selbst keinen PR an"
assert (D.REGELWERK_DIR / "flow" / "06.md").read_text() == "Regel\n", "installiertes Regelwerk bleibt unverändert"
assert st["signale"]["vorab:1"]["status"] == "bearbeitet"
# Verbotene Datei (z. B. Rechner-Konfiguration) → kein Vorschlag
D.run_logged = lambda *a, **k: fake_codex(*a, aendern="../evil.txt", **k) if False else None
def boese(cmd, cwd, lp, timeout, env=None, input_text=None):
    arbeit = Path(cwd); (arbeit / "agent-host" / "host").mkdir(); (arbeit / "agent-host" / "host" / "host.yaml").write_text("x")
    (arbeit / "prozess.json").write_text(json.dumps({"titel": "t"})); return 0, None
D.run_logged = boese
try:
    prozess.lauf(D, cfg, auswahl); raise SystemExit("verbotene Datei nicht erkannt")
except RuntimeError as e:
    assert "nicht erlaubte" in str(e)
print("ALLE TESTS OK")
