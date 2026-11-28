"""Rollout-Verwaltung im Monitor: reicht Anfragen des Dashboards an die Rollout-CLI des Agent-Hosts weiter.

Zustand und Zugangsdaten gehören dem Benutzer agent; die CLI läuft deshalb über `sudo -n -u agent` (wie die übrigen
Schreibzugriffe des Monitors). Zugangsdaten gehen nur über stdin an die CLI und werden hier nie protokolliert.
Erlaubt ist nur eine feste Liste von Befehlen.
"""
import json
import os
import re
import subprocess
import threading
import time
from pathlib import Path

CLI = os.environ.get("ROLLOUT_CLI") or "/home/agent/agent-host/rollout_cli.py"   # Übersteuerung nur für Tests
LOG_WURZEL = Path("/home/agent/logs")
NAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,61}$")

# Befehl → (Anzahl Positionsargumente, stdin erlaubt, Optionen)
ERLAUBT = {
    "projekt-setzen": (1, True, ()),
    "projekt-loeschen": (1, False, ()),
    "stage-setzen": (2, True, ("position",)),
    "stage-loeschen": (2, False, ()),
    "kette-setzen": (2, False, ()),
    "sperren": (3, False, ("grund",)),
    "ziel-setzen": (2, True, ()),
    "ziel-loeschen": (3, False, ()),
    "geheimnis-setzen": (0, True, ()),
    "geheimnis-loeschen": (1, False, ()),
    "geheimnis-anfordern": (2, False, ("zweck",)),
    "auftrag": (1, False, ("projekt", "stage", "version", "ziel", "zugang")),
    "hosting-auftrag": (2, False, ("version",)),
    "lokal-start": (1, False, ("ref",)),
    "lokal-stop": (1, False, ()),
    "lokal-env-setzen": (1, True, ()),   # deploy|preview|test|teststop|testlaenger, Projekt
}

_CACHE = {"zeit": 0.0, "daten": None, "fehler": None}
_SPERRE = threading.Lock()
_WERKZEUGE = {"zeit": 0.0, "daten": None}


def _cli(args, eingabe=None, zeitlimit=60):
    vorne = ["/usr/bin/python3"] if os.environ.get("ROLLOUT_CLI") else ["sudo", "-n", "-u", "agent", "-H", "/usr/bin/python3"]
    res = subprocess.run([*vorne, CLI, *args],
                         input=(eingabe or "").encode(), capture_output=True, timeout=zeitlimit)
    try:
        out = json.loads(res.stdout.decode() or "{}")
    except ValueError:
        out = {"ok": False, "fehler": (res.stderr.decode(errors="replace") or res.stdout.decode(errors="replace"))[-400:]
               or "keine Antwort der Rollout-CLI"}
    if not Path(CLI).exists():
        out = {"ok": False, "fehler": "Rollout-CLI ist auf diesem Host noch nicht ausgerollt (agent-host aktualisieren)"}
    return out


def uebersicht(frisch=False):
    with _SPERRE:
        if not frisch and _CACHE["daten"] and time.time() - _CACHE["zeit"] < 4:
            return _CACHE["daten"]
        try:
            d = _cli(["uebersicht"], zeitlimit=60)
        except Exception as e:
            d = {"ok": False, "fehler": str(e)[:300]}
        _CACHE.update(zeit=time.time(), daten=d)
        return d


def werkzeuge(frisch=False):
    if frisch or not _WERKZEUGE["daten"] or time.time() - _WERKZEUGE["zeit"] > 300:
        _WERKZEUGE.update(zeit=time.time(), daten=_cli(["werkzeuge"], zeitlimit=60))
    return _WERKZEUGE["daten"]


def werkzeuge_laden():
    def lauf():
        _cli(["werkzeuge-laden"], zeitlimit=1800)
        werkzeuge(frisch=True)
    threading.Thread(target=lauf, daemon=True).start()
    return {"ok": True, "hinweis": "Images werden geladen (einige Minuten)"}


def befehl(d):
    """POST /api/rollout: {befehl, args: [...], optionen: {...}, eingabe: {...}, wer: "Name"}"""
    b = str(d.get("befehl") or "")
    if b == "werkzeuge-laden":
        return werkzeuge_laden()
    if b not in ERLAUBT:
        raise ValueError(f"Befehl {b} ist nicht erlaubt")
    n, mit_eingabe, optionen = ERLAUBT[b]
    args = [str(a) for a in (d.get("args") or [])]
    if len(args) != n:
        raise ValueError(f"{b}: {n} Argument(e) erwartet")
    for i, a in enumerate(args):
        if b == "kette-setzen" and i == 1:
            if not re.match(r"^[a-z0-9,-]{1,200}$", a):
                raise ValueError("Kette ungültig")
        elif not NAME_RE.match(a):
            raise ValueError(f"Ungültiges Argument: {a[:40]}")
    cli = [b, *args]
    for k, v in (d.get("optionen") or {}).items():
        if k in optionen and v not in (None, ""):
            cli += [f"--{k}", str(v)[:300]]
    wer = re.sub(r"[^\w .@-]", "", str(d.get("wer") or "").strip())[:40] or "unbekannt"
    cli += ["--wer", f"{wer} (Dashboard)", "--quelle", "Dashboard"]
    eingabe = json.dumps(d.get("eingabe")) if mit_eingabe and d.get("eingabe") is not None else None
    if mit_eingabe and eingabe is None:
        raise ValueError(f"{b}: Eingabe fehlt")
    out = _cli(cli, eingabe=eingabe)
    with _SPERRE:
        _CACHE["zeit"] = 0.0
    return out


def lokal_status():
    return _cli(["lokal-status"], zeitlimit=30)


def lokal_env(projekt):
    if not NAME_RE.match(projekt or ""):
        return {"ok": False, "fehler": "ungültiges Projekt"}
    return _cli(["lokal-env", projekt], zeitlimit=30)


LOKAL_LOGS = Path("/home/agent/logs/lokal")


def lokal_log(projekt):
    """Pfad der Konsole eines lokal gestarteten Projekts (nur unter /home/agent/logs/lokal)."""
    if not NAME_RE.match(projekt or ""):
        return None
    p = (LOKAL_LOGS / f"{projekt}.log").resolve()
    try:
        p.relative_to(LOKAL_LOGS)
    except ValueError:
        return None
    return p


def log_lesen(auftrag_id):
    """Protokoll eines Auftrags (die CLI hat Zugangsdaten schon maskiert)."""
    if not re.match(r"^[0-9a-f]{10}$", auftrag_id or ""):
        return {"ok": False, "fehler": "ungültige ID"}
    d = uebersicht()
    a = next((x for x in d.get("auftraege") or [] if x.get("id") == auftrag_id), None)
    if not a or not a.get("log"):
        return {"ok": False, "fehler": "kein Protokoll"}
    p = Path(a["log"]).resolve()
    try:
        p.relative_to(LOG_WURZEL)
    except ValueError:
        return {"ok": False, "fehler": "Pfad außerhalb der Logs"}
    try:
        text = p.read_text(errors="replace")
    except OSError as e:
        return {"ok": False, "fehler": str(e)[:200]}
    return {"ok": True, "text": text[-20000:]}
