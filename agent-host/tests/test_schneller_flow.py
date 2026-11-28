"""Gleichmäßiger Fluss: PR-CI im Schnellmodus (CI_SCHNELL=1), volle CI nachgelagert auf main nach Merges
(integration_ci_min) – höchstens so oft und nur, wenn sich main seit dem letzten Lauf geändert hat."""
import sys
from datetime import datetime, timedelta
sys.path.insert(0, sys.argv[1])
import hostlib
class FakeAdo(hostlib.AdoFachlich):
    def me(s): return {"id": "x"}
hostlib.Ado = FakeAdo
import dispatcher as D


def setze(daten):
    with hostlib.locked_json("integration_ci") as n:
        n.clear()
        n.update(daten)

P = {"project": "SHOP", "repo_id": "r", "path": "/nicht-da", "ci": "scripts/ci.sh"}
STAND = {"sha": "aaa"}
D.main_stand = lambda p: STAND["sha"]
cfg = {"projects": [P], "nacht_ci_stunde": None, "integration_ci_min": 60}
faellig = lambda c=cfg: [(j["title"], j.get("art"), j.get("sha")) for j in D.nacht_ci_faellig(c)]

# 1) Noch nie gelaufen → volle CI nach Merges fällig (niedrigste Priorität)
jobs = D.nacht_ci_faellig(cfg)
assert faellig() == [("Volle CI auf main (nach Merges)", "integration", "aaa")], faellig()
assert jobs[0]["prio"] == D.PRIO["NACHTCI"] == max(D.PRIO.values())

# 2) Gerade gelaufen → nicht fällig, auch wenn main sich geändert hat (Abstand integration_ci_min)
setze({"SHOP": {"zeit": datetime.now().isoformat(timespec="seconds"), "sha": "aaa"}})
STAND["sha"] = "bbb"
assert faellig() == [], faellig()

# 3) Abstand vorbei, main unverändert → nicht fällig (keine Läufe ohne neue Merges)
alt = (datetime.now() - timedelta(minutes=90)).isoformat(timespec="seconds")
setze({"SHOP": {"zeit": alt, "sha": "bbb"}})
assert faellig() == [], faellig()

# 4) Abstand vorbei und main geändert → fällig
STAND["sha"] = "ccc"
assert faellig() == [("Volle CI auf main (nach Merges)", "integration", "ccc")], faellig()

# 5) Abschaltbar: integration_ci_min 0 bzw. Projekt mit voller PR-CI
assert faellig(dict(cfg, integration_ci_min=0)) == []
assert faellig(dict(cfg, pr_ci="voll")) == []

# 6) Nachts nur der Nachtlauf (kein zusätzlicher Integrationslauf desselben Projekts)
nacht = dict(cfg, nacht_ci_stunde=datetime.now().hour)
assert [t for t, _, _ in faellig(nacht)] == ["Nächtliche Voll-CI auf main"], faellig(nacht)

# 7) PR-CI: Schnellmodus per Umgebungsvariable (Standard), „voll“ ohne
quelle = open(D.__file__, encoding="utf-8").read()
assert 'env["CI_SCHNELL"] = "1"' in quelle and 'p.get("pr_ci", cfg.get("pr_ci", "schnell")) == "schnell"' in quelle
print("ALLE TESTS OK")
