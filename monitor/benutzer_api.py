"""Benutzer & Rechte für den Web-Zugang (Einstellungen → Benutzer & Rechte, nur Admins) und Zugang zum Dev Tunnel.

Die Liste liegt in chat-host/daten/benutzer.json (Modus 600, nicht im Repo). web.mjs liest sie bei jeder Anmeldung
und Anfrage; gespeichert wird je Benutzer nur der SHA-256 seines Tokens – das Token selbst zeigt die Oberfläche genau
einmal (beim Anlegen bzw. „Neues Token“). Das bisherige Token (chat-host/daten/web-token) bleibt der Admin-Zugang.

  {"benutzer": [{"id": "b_…", "name": "Anna", "token_sha256": "…", "admin": false,
                 "bereiche": ["flow", "rollout"], "einstellungen": false, "projekte": ["blog"] | ["*"],
                 "angelegt": "2026-11-28T10:00:00"}]}

Tunnel: Mitglieder einer GitHub-Organisation dürfen durch den privaten Dev Tunnel (devtunnel access … --org).
Gesetzt wird das über tunnel-einrichten.sh --nur-zugang --org ORG (dieselbe Stelle wie bei der Einrichtung).
"""
import hashlib
import json
import os
import re
import secrets
import subprocess
import threading
from datetime import datetime
from pathlib import Path

import rechte

HERE = Path(__file__).resolve().parent
_SPERRE = threading.Lock()
NAME_RE = re.compile(r"^[\w .@'-]{1,60}$")
ORG_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?$")    # GitHub: Login der Organisation
PROJEKT_RE = re.compile(r"^[A-Za-z0-9._-]{1,80}$")


def datei():
    return Path(os.environ.get("MONITOR_BENUTZER_DATEI") or HERE / "chat-host" / "daten" / "benutzer.json")


def tunnel_konfig():
    return Path(os.environ.get("MONITOR_TUNNEL_KONFIG") or Path.home() / ".config" / "claude-monitor")


def _lesen():
    try:
        d = json.loads(datei().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [b for b in (d.get("benutzer") or []) if isinstance(b, dict) and b.get("id")]


def _schreiben(liste):
    p = datei()
    p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = p.with_suffix(".neu")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({"benutzer": liste}, f, ensure_ascii=False, indent=1)
    os.replace(tmp, p)


def _ohne_geheimnis(b):
    return {k: v for k, v in b.items() if k != "token_sha256"}


def _neues_token():
    t = secrets.token_urlsafe(24)
    return t, hashlib.sha256(t.encode()).hexdigest()


def _rechte_pruefen(d, alt=None):
    """Rechte aus der Anfrage übernehmen (nur bekannte Werte)."""
    alt = alt or {}
    bereiche = d.get("bereiche", alt.get("bereiche") or [])
    if not isinstance(bereiche, list) or any(b not in rechte.BEREICHE for b in bereiche):
        raise ValueError("unbekannter Bereich")
    projekte = d.get("projekte", alt.get("projekte") or [])
    if not isinstance(projekte, list) or any(not isinstance(p, str) or not (p == "*" or PROJEKT_RE.match(p)) for p in projekte):
        raise ValueError("ungültige Projektliste")
    if "*" in projekte:
        projekte = ["*"]
    return {"admin": bool(d.get("admin", alt.get("admin", False))),
            "bereiche": [b for b in rechte.BEREICHE if b in bereiche],
            "einstellungen": bool(d.get("einstellungen", alt.get("einstellungen", False))),
            "projekte": sorted(set(projekte))}


def _name(d):
    name = str(d.get("name") or "").strip()
    if not NAME_RE.match(name):
        raise ValueError("Name fehlt oder enthält ungültige Zeichen")
    return name


def uebersicht(projekte):
    return {"ok": True, "benutzer": [_ohne_geheimnis(b) for b in _lesen()], "bereiche": list(rechte.BEREICHE),
            "projekte": projekte, "tunnel": tunnel_status()}


def aendern(d):
    """POST /api/einstellungen/benutzer {aktion: anlegen|aendern|token|loeschen, id?, name?, admin?, bereiche?,
    einstellungen?, projekte?} → beim Anlegen und bei „token“ kommt das neue Token einmalig zurück."""
    aktion = d.get("aktion")
    with _SPERRE:
        liste = _lesen()
        if aktion == "anlegen":
            name = _name(d)
            if any(b["name"].lower() == name.lower() for b in liste):
                raise ValueError("Diesen Namen gibt es schon")
            token, h = _neues_token()
            b = {"id": "b_" + secrets.token_hex(5), "name": name, "token_sha256": h, **_rechte_pruefen(d),
                 "angelegt": datetime.now().isoformat(timespec="seconds")}
            liste.append(b)
            _schreiben(liste)
            return {"ok": True, "benutzer": _ohne_geheimnis(b), "token": token}
        b = next((x for x in liste if x["id"] == d.get("id")), None)
        if not b:
            raise ValueError("Benutzer nicht gefunden")
        if aktion == "aendern":
            if "name" in d:
                name = _name(d)
                if any(x is not b and x["name"].lower() == name.lower() for x in liste):
                    raise ValueError("Diesen Namen gibt es schon")
                b["name"] = name
            b.update(_rechte_pruefen(d, b))
            _schreiben(liste)
            return {"ok": True, "benutzer": _ohne_geheimnis(b)}
        if aktion == "token":
            token, b["token_sha256"] = _neues_token()
            _schreiben(liste)
            return {"ok": True, "benutzer": _ohne_geheimnis(b), "token": token}
        if aktion == "loeschen":
            _schreiben([x for x in liste if x is not b])
            return {"ok": True}
    raise ValueError("unbekannte Aktion")


# ---------------------------------------------------------------- Dev Tunnel: Zugang für eine GitHub-Organisation

def _devtunnel():
    return os.environ.get("MONITOR_DEVTUNNEL") or str(Path.home() / ".local" / "bin" / "devtunnel")


def _lies(p):
    try:
        return p.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def tunnel_status():
    k = tunnel_konfig()
    tid, org = _lies(k / "tunnel-id"), _lies(k / "tunnel-org")
    out = {"id": tid or None, "org": org or None, "cli": Path(_devtunnel()).is_file(), "eintraege": None}
    if tid and out["cli"]:
        try:
            res = subprocess.run([_devtunnel(), "access", "list", tid, "--json"], capture_output=True, text=True, timeout=20)
            out["eintraege"] = [{"art": e.get("type"), "subjekte": e.get("subjects") or [], "verweigern": bool(e.get("isDeny"))}
                                for e in (json.loads(res.stdout or "{}").get("accessControlEntries") or [])]
        except Exception:
            pass
    return out


def tunnel_setzen(d):
    """POST /api/einstellungen/tunnel {org: "bee-pilot-io" | ""} – leer = nur der Besitzer des Tunnels."""
    org = str(d.get("org") or "").strip()
    if org and not ORG_RE.match(org):
        raise ValueError("Ungültiger Name der GitHub-Organisation (Login, z. B. bee-pilot-io)")
    skript = os.environ.get("MONITOR_TUNNEL_SKRIPT") or str(HERE / "tunnel-einrichten.sh")
    res = subprocess.run(["bash", skript, "--nur-zugang", "--org", org], capture_output=True, text=True, timeout=90)
    if res.returncode:
        raise RuntimeError((res.stderr or res.stdout).strip()[-400:] or "tunnel-einrichten.sh fehlgeschlagen")
    return {"ok": True, "tunnel": tunnel_status()}
