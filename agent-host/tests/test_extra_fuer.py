"""Extra-Credits nur für ein bestimmtes Abo-Limit (26.11.): Einstellung beide | five_hour | seven_day | keine.
Läuft ein Claude-Agent auf Extra-Credits für ein nicht freigegebenes Limit, wird er beendet und wartet bis zum Reset."""
import json, os, stat, sys, time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import hostlib
hostlib.Ado = lambda: None
import dispatcher as D

D.journal = lambda *a, **k: None
einstellung = {"fuer": "beide"}
D.load_config = lambda: {"extra_credits": dict(einstellung), "waechter_min": {}}
RESET5, RESET7 = int(time.time()) + 3000, int(time.time()) + 4 * 86400


def ereignis(typ, ueber=True):
    return json.dumps({"type": "rate_limit_event", "rate_limit_info": {
        "status": "rejected", "rateLimitType": typ, "resetsAt": RESET5 if typ == "five_hour" else RESET7,
        "isUsingOverage": ueber, "overageInUse": ueber, "overageStatus": "allowed",
        "unifiedWindows": {"five_hour": {"utilization": 1 if typ == "five_hour" else 0.2, "resetsAt": RESET5,
                                         "status": "rejected" if typ == "five_hour" else "allowed"},
                           "seven_day": {"utilization": 1 if typ == "seven_day" else 0.5, "resetsAt": RESET7,
                                         "status": "rejected" if typ == "seven_day" else "allowed"}}}}, separators=(",", ":"))


# Einstellung und Erlaubnis
for w, erlaubt5, erlaubt7 in (("beide", True, True), ("five_hour", True, False), ("seven_day", False, True), ("keine", False, False)):
    einstellung["fuer"] = w
    assert D.extra_erlaubt("five_hour") is erlaubt5 and D.extra_erlaubt("seven_day") is erlaubt7, w
einstellung["fuer"] = "quatsch"
assert D.extra_fuer() == "beide", "unbekannter Wert → Standard"

# limit_text: Extra-Credits beim 5-Stunden-Limit, freigegeben nur fürs Wochenlimit → Limit mit Reset des Fensters
einstellung["fuer"] = "seven_day"
t = D.limit_text(ereignis("five_hour"))
assert D.LIMIT_RE.search(t) and "5-Stunden-Limit" in t, t
assert abs(D.parse_reset(t) - RESET5) < 1, "Freigabezeit = Reset des 5-Stunden-Fensters"
assert not D.LIMIT_RE.search(D.limit_text(ereignis("seven_day"))), "Wochenlimit ist freigegeben"
einstellung["fuer"] = "beide"
assert not D.LIMIT_RE.search(D.limit_text(ereignis("five_hour"))), "wie bisher: Extra-Credits laufen weiter"
assert D.LIMIT_RE.search(D.limit_text(ereignis("five_hour", ueber=False))), "ohne Extra-Credits bleibt es ein Limit"
print("LIMIT-TEXT OK")

# Laufender Claude-Agent auf nicht freigegebenen Extra-Credits wird beendet
einstellung["fuer"] = "keine"
bin_dir = Path(os.environ["HOME"]) / "bin"
bin_dir.mkdir()
claude = bin_dir / "claude"
claude.write_text("#!/bin/sh\necho '" + ereignis("five_hour") + "'\nsleep 120\n")
claude.chmod(claude.stat().st_mode | stat.S_IEXEC)
os.environ["PATH"] = f"{bin_dir}:{os.environ['PATH']}"
D.agenten_python_umgebung = lambda env, lauf: env
lp = Path(os.environ["HOME"]) / "logs" / "lauf.log"
t0 = time.time()
rc, reason = D.run_logged(["claude", "-p", "x"], os.environ["HOME"], lp, 300, env=dict(os.environ))
assert time.time() - t0 < 40, f"nicht rechtzeitig beendet ({time.time() - t0:.0f} s)"
assert rc not in (0, None) and reason is None, (rc, reason)
schwanz = D.limit_text(D.log_tail(lp, 15))
assert D.LIMIT_RE.search(schwanz) and "Abbruch" in D.log_tail(lp, 3), D.log_tail(lp, 5)
assert abs(D.parse_reset(schwanz) - RESET5) < 1
print("ABBRUCH OK")

# Freigegeben → läuft weiter (Abbruch nur durch Zeitlimit des Tests)
einstellung["fuer"] = "five_hour"
lp2 = lp.with_name("lauf2.log")
claude.write_text("#!/bin/sh\necho '" + ereignis("five_hour") + "'\nsleep 15\necho fertig\n")
rc, reason = D.run_logged(["claude", "-p", "x"], os.environ["HOME"], lp2, 300, env=dict(os.environ))
assert rc == 0 and "fertig" in lp2.read_text() and "Abbruch" not in lp2.read_text()
print("FREIGEGEBEN OK")

# Limit nicht aufheben, solange das gesperrte Fenster ausgeschöpft ist (Probe liefe über Extra-Credits)
einstellung["fuer"] = "seven_day"
D.usage = lambda: {"claude": {"fenster": {"five_hour": (100, RESET5), "seven_day": (40, RESET7)}}}
cfg = D.load_config()
assert D.gesperrtes_fenster(cfg) == ("five_hour", RESET5)
with hostlib.locked_json("limits") as l:
    l["claude"] = {"since": time.time() - 60, "until": time.time() - 1, "reset_bekannt": False}
D.probe = lambda kind: (_ for _ in ()).throw(AssertionError("Probe trotz gesperrtem Fenster"))
D.check_limits(cfg)
assert hostlib.read_json("limits")["claude"]["until"] >= RESET5
einstellung["fuer"] = "five_hour"
assert D.gesperrtes_fenster(D.load_config()) is None
print("ALLE TESTS OK")
