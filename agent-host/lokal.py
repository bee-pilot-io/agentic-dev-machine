"""Lokaler Start eines Projekts auf dem Host (hosting.yaml → lokal), gesteuert aus dem Dashboard.

* Das Repo bestimmt den Start: `lokal.befehl` (z. B. `scripts/start-local.sh --tunnel {url:4200}` oder
  `docker compose up`). Der Host führt nur aus, was dort steht – direkt oder per Docker entscheidet das Projekt.
* Eigene, dauerhafte Arbeitskopie je Projekt: ~/work/.lokal/<projekt> (git worktree, nie die Haupt-Arbeitskopie der
  Agenten). Vor jedem Start auf den gewählten Stand (Standard origin/main), Abhängigkeiten bei geändertem Lockfile neu.
* Umgebungsvariablen liegen nur beim Agenten: ~/.config/agent-host/lokal/<projekt>.json (600), Dateien daneben in
  <projekt>.dateien/. Vor dem Start schreibt der Host daraus `lokal.env_datei` (z. B. .env.local, git-ignoriert).
  Werte verlassen den Host nie: Liste und Dashboard zeigen nur Namen, „gesetzt“ und Kommentare aus der Vorlage.
* Ausgabe in ~/logs/lokal/<projekt>.log (je Start neu) – das Dashboard zeigt sie live als Konsole.
* Der Prozess läuft in eigener Sitzung (überlebt Neustarts von Dispatcher und Dashboard), Stopp beendet die ganze
  Prozessgruppe und danach `lokal.stopp_befehl` (z. B. Container anhalten).

hosting.yaml:
  lokal:
    befehl: scripts/start-local.sh --tunnel {url:4200}
    env_datei: .env.local
    env_vorlage: .env.example
    ports: [4200, 4201, 3300, 3337]
    oeffnen: 4200
    stopp_befehl: docker stop beepilot-rabbit
"""
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import time
from datetime import datetime
from pathlib import Path

import yaml

from hostlib import HOME, load_config, locked_json, log, read_json

LOKAL_DIR = HOME / "work" / ".lokal"
ENV_DIR = HOME / ".config" / "agent-host" / "lokal"
LOG_DIR = HOME / "logs" / "lokal"
NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,99}$")
REF_RE = re.compile(r"^[A-Za-z0-9._/-]{1,120}$")
MAX_WERT = 200_000            # z. B. Dienstkonto-JSON als Datei


def _projekt(name, cfg=None):
    p = next((x for x in (cfg or load_config()).get("projects", []) if x["project"] == name), None)
    if not p:
        raise ValueError(f"Unbekanntes Projekt {name}")
    return p


def _repo(p):
    return Path(os.path.expanduser(p["path"]))


def _git(cwd, *args, check=True):
    return subprocess.run(["git", "--no-pager", "-C", str(cwd), *args], capture_output=True, text=True, check=check)


def lokal_cfg(p, ref="origin/main"):
    """Abschnitt lokal aus der hosting.yaml des Stands ref → dict oder None."""
    r = _git(_repo(p), "show", f"{ref}:hosting.yaml", check=False)
    if r.returncode != 0:
        return None
    try:
        lc = (yaml.safe_load(r.stdout) or {}).get("lokal") or {}
    except yaml.YAMLError:
        return None
    return lc if lc.get("befehl") else None


def tunnel_url(cfg, port):
    """host.yaml lokal_tunnel: https://abc-{port}.region.devtunnels.ms/ → Adresse eines Ports über den Tunnel."""
    muster = (cfg or {}).get("lokal_tunnel") or ""
    return muster.replace("{port}", str(port)) if "{port}" in muster else None


# ---------------------------------------------------------------- Umgebungsvariablen

def _env_datei(projekt):
    return ENV_DIR / f"{projekt}.json"


def _dateien_dir(projekt):
    return ENV_DIR / f"{projekt}.dateien"


def env_lesen(projekt):
    try:
        return json.loads(_env_datei(projekt).read_text())
    except (OSError, ValueError):
        return {}


def _env_schreiben(projekt, werte):
    ENV_DIR.mkdir(parents=True, exist_ok=True)
    os.chmod(ENV_DIR, 0o700)
    tmp = _env_datei(projekt).with_suffix(".neu")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(werte, f, indent=1, sort_keys=True)
    os.replace(tmp, _env_datei(projekt))


def vorlage(p, lc, ref="origin/main"):
    """Variablen aus der Vorlage (z. B. .env.example): [{name, kommentar, beispiel}] in Dateireihenfolge."""
    datei = (lc or {}).get("env_vorlage")
    if not datei:
        return []
    r = _git(_repo(p), "show", f"{ref}:{datei}", check=False)
    if r.returncode != 0:
        return []
    aus, kommentar = [], []
    for zeile in r.stdout.splitlines():
        z = zeile.strip()
        if z.startswith("#"):
            kommentar.append(z.lstrip("#").strip())
            continue
        m = re.match(r"^(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$", z)
        if m:
            beispiel = m.group(2).strip().strip('"').strip("'")
            aus.append({"name": m.group(1), "kommentar": " ".join(k for k in kommentar if k)[:300],
                        "beispiel": beispiel if beispiel and len(beispiel) < 80 else ""})
        if not z or m:
            kommentar = []
    return aus


def env_liste(projekt, cfg=None):
    """Für das Dashboard: Namen aus Vorlage und Gespeichertem, gesetzt ja/nein, Art – nie die Werte."""
    p = _projekt(projekt, cfg)
    lc = lokal_cfg(p)
    werte = env_lesen(projekt)
    gesehen, aus = set(), []
    for v in vorlage(p, lc):
        if v["name"] in gesehen:
            continue
        gesehen.add(v["name"])
        w = werte.get(v["name"])
        aus.append({**v, "gesetzt": w is not None, "art": (w or {}).get("art", "datei" if v["name"].endswith("_PATH") else "wert")
                    if isinstance(w, dict) else ("datei" if v["name"].endswith("_PATH") else "wert"),
                    "geaendert": (w or {}).get("geaendert") if isinstance(w, dict) else None, "vorlage": True})
    for name in sorted(werte):
        if name not in gesehen:
            w = werte[name]
            aus.append({"name": name, "kommentar": "", "beispiel": "", "gesetzt": True, "art": w.get("art", "wert"),
                        "geaendert": w.get("geaendert"), "vorlage": False})
    return {"lokal": bool(lc), "variablen": aus}


def env_setzen(projekt, aenderungen, cfg=None):
    """{name: {"wert": "…"} | {"datei": "<Inhalt>", "dateiname": "x.json"} | None (löschen)} → Anzahl geändert."""
    _projekt(projekt, cfg)
    werte = env_lesen(projekt)
    n = 0
    for name, neu in (aenderungen or {}).items():
        if not NAME_RE.match(str(name)):
            raise ValueError(f"Ungültiger Variablenname: {str(name)[:40]}")
        if neu is None:
            alt = werte.pop(name, None)
            if isinstance(alt, dict) and alt.get("pfad"):
                Path(alt["pfad"]).unlink(missing_ok=True)
            n += 1
            continue
        jetzt = datetime.now().isoformat(timespec="seconds")
        if "datei" in neu:
            inhalt = str(neu["datei"])
            if len(inhalt) > MAX_WERT:
                raise ValueError(f"{name}: Datei zu groß")
            d = _dateien_dir(projekt)
            d.mkdir(parents=True, exist_ok=True)
            os.chmod(d, 0o700)
            endung = re.sub(r"[^A-Za-z0-9.]", "", Path(str(neu.get("dateiname") or "")).suffix)[:10]
            ziel = d / f"{name}{endung}"
            fd = os.open(ziel, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as f:
                f.write(inhalt)
            werte[name] = {"art": "datei", "pfad": str(ziel), "geaendert": jetzt}
        else:
            wert = str(neu.get("wert", ""))
            if len(wert) > MAX_WERT or "\n" in wert:
                raise ValueError(f"{name}: Wert zu lang oder mehrzeilig (für Mehrzeiliges: als Datei hochladen)")
            werte[name] = {"art": "wert", "wert": wert, "geaendert": jetzt}
        n += 1
    _env_schreiben(projekt, werte)
    return n


def _env_zeilen(projekt):
    zeilen = ["# Vom Agent-Host geschrieben (Dashboard → Lokal) – Änderungen hier gehen beim nächsten Start verloren."]
    for name, w in sorted(env_lesen(projekt).items()):
        wert = w.get("pfad") if w.get("art") == "datei" else w.get("wert", "")
        zeilen.append(f"{name}='{wert}'" if "'" not in wert else f'{name}="{wert}"')
    return "\n".join(zeilen) + "\n"


# ---------------------------------------------------------------- Prozess

def _laeuft(pid):
    try:
        os.kill(int(pid), 0)
    except (OSError, TypeError, ValueError):
        return False
    try:   # Zombie zählt nicht
        return Path(f"/proc/{int(pid)}/stat").read_text().split()[2] != "Z"
    except OSError:
        return False


def _port_offen(port):
    try:
        with socket.create_connection(("127.0.0.1", int(port)), timeout=0.3):
            return True
    except OSError:
        return False


def status(cfg=None):
    """{projekt: {...}} für alle Projekte mit lokal-Abschnitt (und laufende ohne, falls die Datei verschwand)."""
    cfg = cfg or load_config()
    st = read_json("lokal") or {}
    aus = {}
    for p in cfg.get("projects", []):
        name = p["project"]
        try:
            lc = lokal_cfg(p)
        except Exception:
            lc = None
        s = st.get(name) or {}
        laeuft = bool(s.get("pid")) and _laeuft(s["pid"])
        if not lc and not laeuft:
            continue
        ports = [int(x) for x in ((lc or {}).get("ports") or [])]
        werte = env_lesen(name)
        fehlend = [v["name"] for v in vorlage(p, lc) if v["name"] not in werte] if lc else []
        aus[name] = {
            "konfiguriert": bool(lc), "befehl": (lc or {}).get("befehl"), "laeuft": laeuft,
            "seit": s.get("seit") if laeuft else None, "ref": s.get("ref") or "origin/main",
            "beendet": None if laeuft else s.get("beendet"), "exit": None if laeuft else s.get("exit"),
            "ports": [{"port": x, "offen": laeuft and _port_offen(x), "url": tunnel_url(cfg, x)} for x in ports],
            "oeffnen": (lc or {}).get("oeffnen"), "log": str(LOG_DIR / f"{name}.log"),
            "variablen_gesetzt": len(werte), "variablen_fehlend": len(fehlend),
        }
    return aus


def _arbeitskopie(p, ref):
    """Dauerhafte Arbeitskopie ~/work/.lokal/<projekt> auf ref (frisch geholt). → Pfad"""
    repo = _repo(p)
    wt = LOKAL_DIR / p["project"]
    _git(repo, "fetch", "-q", "--prune", "origin")
    if not (wt / ".git").exists():
        LOKAL_DIR.mkdir(parents=True, exist_ok=True)
        _git(repo, "worktree", "prune", check=False)
        _git(repo, "worktree", "add", "-f", "--detach", str(wt), ref)
    else:
        _git(wt, "checkout", "-q", "-f", "--detach", ref)
    _git(wt, "clean", "-q", "-fd", "-e", "node_modules", "-e", ".env*", check=False)
    return wt


def starten(projekt, ref="origin/main", cfg=None):
    cfg = cfg or load_config()
    p = _projekt(projekt, cfg)
    if not REF_RE.match(ref or "") or ".." in ref:
        raise ValueError("Ungültiger Stand (Branch/Commit)")
    if not ref.startswith("origin/") and not re.fullmatch(r"[0-9a-f]{7,40}", ref):
        ref = "origin/" + ref
    st = (read_json("lokal") or {}).get(projekt) or {}
    if st.get("pid") and _laeuft(st["pid"]):
        raise ValueError(f"{projekt} läuft schon lokal – erst stoppen oder neu starten")
    wt = _arbeitskopie(p, ref)
    lc = lokal_cfg(p, ref)
    if not lc:
        raise ValueError(f"hosting.yaml von {projekt} ({ref}) hat keinen Abschnitt lokal.befehl")
    # Variablen schreiben (nur beim Agenten lesbar, git-ignoriert laut Repo)
    if lc.get("env_datei"):
        ziel = (wt / lc["env_datei"]).resolve()
        if not str(ziel).startswith(str(wt.resolve()) + os.sep):
            raise ValueError("lokal.env_datei liegt außerhalb des Repos")
        fd = os.open(ziel, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(_env_zeilen(projekt))
    befehl = str(lc["befehl"])
    for port in re.findall(r"\{url:(\d+)\}", befehl):
        befehl = befehl.replace(f"{{url:{port}}}", (tunnel_url(cfg, port) or f"http://localhost:{port}").rstrip("/"))
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    lp = LOG_DIR / f"{projekt}.log"
    umgebung = dict(os.environ)
    for name, w in env_lesen(projekt).items():          # zusätzlich direkt als Umgebung (für Befehle ohne env_datei)
        umgebung[name] = w.get("pfad") if w.get("art") == "datei" else w.get("wert", "")
    umgebung.pop("ANTHROPIC_API_KEY", None)
    with open(lp, "w") as out:
        out.write(f"── {datetime.now():%d.%m.%Y %H:%M:%S} · {projekt} · {ref} · {befehl}\n")
        out.flush()
        # Abhängigkeiten nur bei geändertem Lockfile neu (spart Minuten bei jedem Start)
        vorb = lc.get("vorbereitung")
        if not vorb:
            if (wt / "package-lock.json").exists():
                vorb = "npm ci --no-audit --no-fund"
            elif (wt / "pnpm-lock.yaml").exists():
                vorb = "pnpm install --frozen-lockfile"
        stempel = wt / "node_modules" / ".lokal-lock"
        lock = next((wt / n for n in ("package-lock.json", "pnpm-lock.yaml") if (wt / n).exists()), None)
        lock_hash = _git(wt, "hash-object", str(lock)).stdout.strip() if lock else ""
        if vorb and (not stempel.exists() or stempel.read_text().strip() != lock_hash):
            out.write(f"▶ {vorb}\n")
            out.flush()
            r = subprocess.run(["bash", "-lc", vorb], cwd=wt, stdout=out, stderr=subprocess.STDOUT, env=umgebung)
            if r.returncode != 0:
                out.write(f"✗ Vorbereitung fehlgeschlagen (Exit {r.returncode}) – nicht gestartet\n")
                with locked_json("lokal") as s:
                    s[projekt] = {"pid": None, "ref": ref, "beendet": datetime.now().isoformat(timespec="seconds"),
                                  "exit": r.returncode}
                raise ValueError(f"Vorbereitung ({vorb}) fehlgeschlagen – siehe Konsole")
            stempel.parent.mkdir(parents=True, exist_ok=True)
            stempel.write_text(lock_hash)
        out.write(f"▶ {befehl}\n")
        out.flush()
        proc = subprocess.Popen(["bash", "-lc", f"exec {befehl}"], cwd=wt, stdout=out, stderr=subprocess.STDOUT,
                                stdin=subprocess.DEVNULL, env=umgebung, start_new_session=True)
    with locked_json("lokal") as s:
        s[projekt] = {"pid": proc.pid, "ref": ref, "seit": datetime.now().isoformat(timespec="seconds"),
                      "verzeichnis": str(wt)}
    log(f"Lokal gestartet: {projekt} ({ref}) pid {proc.pid}")
    return {"pid": proc.pid, "ref": ref}


def stoppen(projekt, cfg=None, warten_s=15):
    cfg = cfg or load_config()
    p = _projekt(projekt, cfg)
    st = (read_json("lokal") or {}).get(projekt) or {}
    pid = st.get("pid")
    if pid and _laeuft(pid):
        try:
            os.killpg(int(pid), signal.SIGTERM)
        except OSError:
            pass
        ende = time.time() + warten_s
        while time.time() < ende and _laeuft(pid):
            time.sleep(0.3)
        if _laeuft(pid):
            try:
                os.killpg(int(pid), signal.SIGKILL)
            except OSError:
                pass
    lc = lokal_cfg(p, st.get("ref") or "origin/main") or {}
    if lc.get("stopp_befehl") and (LOKAL_DIR / projekt).is_dir():
        subprocess.run(["bash", "-lc", str(lc["stopp_befehl"])], cwd=LOKAL_DIR / projekt, capture_output=True, timeout=120)
    lp = LOG_DIR / f"{projekt}.log"
    try:
        with open(lp, "a") as out:
            out.write(f"── {datetime.now():%H:%M:%S} gestoppt\n")
    except OSError:
        pass
    with locked_json("lokal") as s:
        s[projekt] = {**(s.get(projekt) or {}), "pid": None, "beendet": datetime.now().isoformat(timespec="seconds"),
                      "exit": "gestoppt"}
    log(f"Lokal gestoppt: {projekt}")
    return {"gestoppt": bool(pid)}
