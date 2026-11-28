"""Neuladen ohne Stillstand: Jobs sind eigene Prozesse. Der Dispatcher lädt neuen Code sofort und übernimmt laufende
Job-Prozesse danach wieder (2026-11-23: vorher bis zu 2 h gedrosselter Flow je Ausrollen)."""
import json, subprocess, sys, time
from datetime import datetime, timedelta
sys.path.insert(0, sys.argv[1])
import hostlib
hostlib.Ado = lambda: None
import dispatcher as D, prozess

ereignisse = []
echt_journal = D.journal
D.journal = lambda e, **k: ereignisse.append((e, k)) or echt_journal(e, **k)
D.publish_status = lambda **kw: None
P = {"project": "SHOP", "mode": "live"}
job = lambda ph, wid: {"phase": ph, "project": P, "wid": wid, "title": ph}

# 1) Info-Datei des Job-Prozesses: Modell und Log kommen im Dispatcher an
D.info_schreiben("SHOP#1", model="opus/high", log="/x.log")
D.info_schreiben("SHOP#1", fortschritt="/f.json")
assert D.info_lesen("SHOP#1") == {"model": "opus/high", "log": "/x.log", "fortschritt": "/f.json"}

# 2) Übernahme nach dem Neuladen: lebender Job-Prozess wird beobachtet, seine Arbeitskopie bleibt
D.LAUFEND_DIR.mkdir(parents=True, exist_ok=True)
lebend = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(4)", "--job", "x"])
tot = subprocess.Popen([sys.executable, "-c", "pass", "--job", "y"]); tot.wait()
for k, j, pid in (("SHOP#2", job("UMSETZUNG", 2), lebend.pid), ("SHOP#3", job("NACHARBEIT", 3), tot.pid)):
    (D.LAUFEND_DIR / (D._laufend_name(k) + ".json")).write_text(json.dumps(
        {"job": j, "kind": "claude", "model": "–", "log": "", "pid": pid,
         "started": datetime.now().isoformat(timespec="seconds")}))
D.info_schreiben("SHOP#2", worktrees=["/wt/a"], model="opus/medium")
in_gebrauch = D.laufende_uebernehmen()
assert in_gebrauch == {"/wt/a"}, in_gebrauch
assert "SHOP#2" in D.running
time.sleep(1.5)
assert D.running["SHOP#2"]["model"] == "opus/medium", D.running["SHOP#2"]
# toter Prozess ohne Abschluss → als abgebrochen im Journal, aufgeräumt
assert "SHOP#3" not in D.running
assert any(e == "job_ende" and k.get("item") == 3 and "ohne Abschluss" in (k.get("fehler") or "") for e, k in ereignisse)
assert not (D.LAUFEND_DIR / "KP_3.json").exists()
# lebender Prozess endet sauber (Abschluss in der Info) → kein Abbruch-Eintrag
D.info_schreiben("SHOP#2", fertig=True)
lebend.wait()
for _ in range(30):
    if "SHOP#2" not in D.running:
        break
    time.sleep(0.3)
assert "SHOP#2" not in D.running
assert not any(e == "job_ende" and k.get("item") == 2 for e, k in ereignisse)

# 3) PID 0 heißt nie „irgendein Kind“
assert D._pid_lebt(0) is False

# 4) Neuladen wartet nicht auf laufende Jobs, nur auf Hintergrund-Threads
geladen = []
D.code_changed = lambda: True
D.os.execv = lambda *a: geladen.append(a)
D.running["SHOP#9"] = {"job": job("UMSETZUNG", 9), "kind": "claude", "started": datetime.now().isoformat()}
D.reload_if_changed()
assert len(geladen) == 1, "trotz laufendem Job sofort neu laden"
D.running["H"] = {"job": {"phase": "PROZESS", "project": {"project": "Agent-Host"}, "wid": None, "title": "p"},
                  "kind": "hintergrund", "started": datetime.now().isoformat()}
D.reload_if_changed()
assert len(geladen) == 1, "Hintergrund-Thread läuft im Dispatcher selbst → warten"
D.running.clear()

# 5) Fehler-Pause gilt über Prozesse hinweg (Datei)
with hostlib.locked_json("fehler_pause") as fp:
    fp["SHOP#5"] = {"n": 1, "bis": time.time() + 60, "text": "x"}
assert D.fehler_pause("SHOP#5")["n"] == 1

# 6) Signal fürs Prozess-Lernen bleibt: lange gewartet
with hostlib.locked_json("prozess") as st:
    st["cursor"] = (datetime.now() - timedelta(minutes=1)).isoformat()
echt_journal("update_neu_geladen", wartezeit_min=45, blockierte_jobs=2, blockiert=["Umsetzung · SHOP · AB#4"])
echt_journal("update_neu_geladen", wartezeit_min=5, blockierte_jobs=1, blockiert=["x"])
prozess.signale(D, {"projects": []})
sig = [v for v in hostlib.read_json("prozess")["signale"].values() if v["art"] == "update_stillstand"]
assert len(sig) == 1 and "45 Min." in sig[0]["beleg"], sig

# 7) Kindprozess-Seite: Job meldet Modell über die Info-Datei, Abschluss wird vermerkt, Status bleibt unberührt
D.mark_blocked = lambda *a, **k: None
def fake_claude(cfg, j):
    D.set_running(j, model="opus/low", log="/l.log")
D.job_claude = fake_claude
D.load_config = lambda: {}
pfad = D.LAUFEND_DIR / "KP_7.json"
pfad.write_text(json.dumps({"job": job("PLAN", 7), "kind": "claude", "model": "–", "log": "", "started": "2026-11-23T10:00:00"}))
hostlib.status_vorher = hostlib.read_json("status")
D.job_prozess(str(pfad))
info = D.info_lesen("SHOP#7")
assert info["model"] == "opus/low" and info["fertig"] is True and info["fehler"] is None, info
assert "running" not in hostlib.read_json("status"), "Kindprozess darf die Liste laufender Jobs nicht überschreiben"
print("ALLE TESTS OK")
