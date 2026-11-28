"""Der Ersatz für den Python-Aufruf gilt nur für Agenten-Sitzungen ohne vorhandenen Befehl."""
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, sys.argv[1])
import hostlib

hostlib.Ado = lambda: None
import dispatcher as D

D.load_config = lambda: {}
ordner = Path.home() / "bin"
ordner.mkdir()
(ordner / "python3").symlink_to(sys.executable)
umgebung = {"PATH": str(ordner)}
log = Path.home() / "lauf.log"
start_umgebungen = []
echter_start = D.subprocess.Popen


def prozess_starten(befehl, *a, **kw):
    if befehl[0] not in ("codex", "claude", "bash"):
        return echter_start(befehl, *a, **kw)
    start_umgebungen.append(kw["env"])
    if befehl[0] in ("codex", "claude"):
        assert subprocess.check_output(
            ["python", "-c", "import sys; print(sys.version_info.major)"], env=kw["env"], text=True
        ).strip() == "3"
    return SimpleNamespace(poll=lambda: 0, returncode=0)


D.subprocess.Popen = prozess_starten
assert D.run_logged(["codex"], Path.home(), log, 1, env=umgebung) == (0, None)
shim_pfad = start_umgebungen[-1]["PATH"].split(os.pathsep)[-1]
assert start_umgebungen[-1] != umgebung and not Path(shim_pfad).exists()
assert D.run_logged(["claude"], Path.home(), log, 1, env=umgebung) == (0, None)
assert start_umgebungen[-1] != umgebung
assert D.run_logged(["bash"], Path.home(), log, 1, env=umgebung) == (0, None)
assert start_umgebungen[-1] == umgebung
(ordner / "python").symlink_to(sys.executable)
assert D.run_logged(["codex"], Path.home(), log, 1, env=umgebung) == (0, None)
assert start_umgebungen[-1] == umgebung
print("ALLE TESTS OK")
