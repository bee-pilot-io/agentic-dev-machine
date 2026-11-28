"""CI und Aspire-Ports (2026-11-23: ein PR rot, weil der Dev-Agent eines Items Aspire auf Port 20000 offen hatte):
1. Die Nacht-CI startet nicht, solange ein Port aus ci_freie_ports belegt ist – sie wartet, statt ohne Bezug zum PR rot zu werden.
2. Nach dem Job beendet der Host Restprozesse aus der Arbeitskopie; fremde Prozesse bleiben unberührt."""
import socket
import subprocess
import sys
import time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import hostlib
hostlib.Ado = lambda: None
import dispatcher as D

D.is_limited = lambda k: False
P = {"project": "SHOP"}
nacht = {"phase": "NACHTCI", "project": P, "wid": None, "pr": None}
ci = {"phase": "CI", "project": P, "wid": 1, "pr": {"pullRequestId": 5}}
plan = {"phase": "PLAN", "project": P, "wid": 2}

# 1. Port belegt → Nacht-CI (startet Aspire) wartet; PR-CI startet seit 2026-11-24 kein Aspire mehr und wartet nicht
srv = socket.socket()
srv.bind(("127.0.0.1", 0))
srv.listen()
port = srv.getsockname()[1]
cfg = {"ci_freie_ports": [port]}
assert D.port_belegt(port)
assert not D.can_start(cfg, nacht)
assert D.can_start(cfg, ci)
assert D.can_start(cfg, plan)
srv.close()
assert not D.port_belegt(port)
assert D.can_start(cfg, nacht)

# 2. Restprozesse: einer läuft in der Arbeitskopie, einer daneben
wt = Path.home() / "wt-test"
anders = Path.home() / "anders"
wt.mkdir()
anders.mkdir()
rest = subprocess.Popen(["sleep", "60"], cwd=wt, start_new_session=True)
fremd = subprocess.Popen(["sleep", "60"], cwd=anders, start_new_session=True)
time.sleep(0.2)
assert D.reste_beenden(wt, warten_s=2) == 1
assert rest.wait(timeout=5) is not None
assert fremd.poll() is None, "fremder Prozess darf nicht beendet werden"
fremd.kill()
print("ALLE TESTS OK")
