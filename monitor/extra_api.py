"""Extra-Credits: Für welches Abo-Limit dürfen sie einspringen? (26.11.: im Dashboard umstellbar)

Wert in config.local.json des Agent-Hosts (extra_credits.fuer), Standard aus host.yaml. Der Dispatcher liest ihn bei
jeder Prüfung neu – die Änderung gilt sofort, auch für laufende Agenten (Prüfung alle ~10 s).
Schreiben über sudo als agent (Zustand gehört agent), wie beim Tagesbudget.
"""
import json
import os
import re
import subprocess
from pathlib import Path

TEST_DIR = os.environ.get("EXTRA_TEST_DIR")      # nur für Tests: Kopie statt des echten Host-Zustands, ohne sudo
HOST = Path(TEST_DIR) if TEST_DIR else Path("/home/agent/agent-host")
LOCAL_CFG = HOST / "config.local.json"
OPTIONEN = {"beide": "Bei beiden Limits (5 Std. und Woche)", "five_hour": "Nur beim 5-Stunden-Limit",
            "seven_day": "Nur beim Wochenlimit", "keine": "Nie – bei Limit warten"}


def aktuell():
    wert = None
    try:
        wert = ((json.loads(LOCAL_CFG.read_text()) or {}).get("extra_credits") or {}).get("fuer")
    except (OSError, ValueError):
        pass
    if not wert:
        try:
            m = re.search(r"^extra_credits:\s*\n\s+fuer:\s*(\w+)", (HOST / "host" / "host.yaml").read_text(), re.M)
            wert = m.group(1) if m else None
        except OSError:
            pass
    wert = wert if wert in OPTIONEN else "beide"
    return {"ok": True, "wert": wert, "text": OPTIONEN[wert], "optionen": OPTIONEN}


def setzen(wert):
    if wert not in OPTIONEN:
        raise ValueError("Erlaubt: " + ", ".join(OPTIONEN))
    skript = ("import json,os,sys\n"
              f"p={str(LOCAL_CFG)!r}\n"
              "d=json.load(open(p)) if os.path.exists(p) else {}\n"
              "d.setdefault('extra_credits',{})['fuer']=sys.argv[1]\n"
              "t=p+'.neu'; json.dump(d,open(t,'w'),indent=2,ensure_ascii=False); os.replace(t,p)\n")
    vorne = ["/usr/bin/python3"] if TEST_DIR else ["sudo", "-n", "-u", "agent", "/usr/bin/python3"]
    res = subprocess.run([*vorne, "-c", skript, wert],
                         stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=10)
    if res.returncode:
        raise RuntimeError(res.stderr.decode(errors="replace")[-200:] or "sudo fehlgeschlagen")
    return aktuell()
