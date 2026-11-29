#!/usr/bin/env python3
"""Autonomic Agent Overview (früher „Claude Monitor“) – zeigt live, woran Claude gerade arbeitet.

Zwei Quellen:
  * Chat-Sessions:  ~/.claude/projects/*/<session>.jsonl (+ Subagents)
  * Agentic Flow:   /home/agent/agent-host/state/status.json (laufende Jobs,
                    Queue, Verlauf) und die Job-Logs unter /home/agent/logs/

Streamt per Server-Sent Events an ein kleines Web-Frontend.
Nur Python-Standardbibliothek.

Start:  python3 server.py [--port 8787]
"""
import benutzer_api
import einstellungen_api
import extra_api
import rechte
import rollout_api
import argparse
import base64
import subprocess
import threading
import json
import os
import re
import time
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

PROJECTS = Path.home() / ".claude" / "projects"
FLOW_HOME = Path(os.environ.get("FLOW_HOME", "/home/agent"))
FLOW_STATE = FLOW_HOME / "agent-host" / "state"
FLOW_LOGS = FLOW_HOME / "logs"
HERE = Path(__file__).resolve().parent
MAX_RESULT = 4000   # Zeichen pro Tool-Ergebnis
MAX_INPUT = 3000    # Zeichen pro Tool-Input
REMINDER_RE = re.compile(r"<system-reminder>.*?</system-reminder>", re.S)
LOG_NAME_RE = re.compile(r"^(?P<project>.+?)-AB(?P<wid>\d+)-(?P<phase>[a-z]+)-(?P<time>\d{6})\.log$")


def trunc(s, n):
    s = s if isinstance(s, str) else json.dumps(s, ensure_ascii=False, indent=1)
    return s if len(s) <= n else s[:n] + f"\n… ({len(s) - n} Zeichen gekürzt)"


def tool_summary(name, inp):
    if not isinstance(inp, dict):
        return ""
    for key in ("description", "command", "file_path", "pattern", "url",
                "query", "prompt", "skill", "action"):
        v = inp.get(key)
        if isinstance(v, str) and v.strip():
            return v.strip().splitlines()[0][:200]
    return ""


def result_text(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for c in content:
            if c.get("type") == "text":
                parts.append(c.get("text", ""))
            elif c.get("type") == "image":
                parts.append("[Bild]")
        return "\n".join(parts)
    return ""


def normalize(d, agent):
    """Wandelt eine JSON-Zeile (Session-Transcript oder stream-json) in Events um."""
    t = d.get("type")
    ts = d.get("timestamp")
    if d.get("parent_tool_use_id") and agent == "main":
        agent = "sub"
    base = {"ts": ts, "agent": agent}
    out = []
    if t == "ai-title":
        out.append({**base, "kind": "title", "text": d.get("aiTitle", "")})
    elif t == "result":
        cost = d.get("total_cost_usd")
        dur = d.get("duration_ms")
        parts = [d.get("subtype") or "fertig"]
        if dur:
            parts.append(f"{dur / 60000:.1f} min")
        if d.get("num_turns"):
            parts.append(f"{d['num_turns']} Züge")
        if cost:
            parts.append(f"≈ {cost:.2f} USD")
        out.append({**base, "kind": "done", "error": bool(d.get("is_error")),
                    "text": " · ".join(parts), "result": trunc(d.get("result") or "", 6000)})
    elif t in ("user", "assistant"):
        content = d.get("message", {}).get("content")
        if isinstance(content, str):
            content = [{"type": "text", "text": content}]
        for b in content or []:
            bt = b.get("type")
            if bt == "text":
                text = REMINDER_RE.sub("", b.get("text", "")).strip()
                if not text or (t == "user" and d.get("isMeta")):
                    continue
                out.append({**base, "kind": "prompt" if t == "user" else "text",
                            "text": trunc(text, 20000)})
            elif bt == "thinking" and b.get("thinking", "").strip():
                out.append({**base, "kind": "thinking", "text": trunc(b["thinking"], 8000)})
            elif bt == "tool_use":
                out.append({**base, "kind": "tool", "id": b.get("id"),
                            "name": b.get("name"),
                            "summary": tool_summary(b.get("name"), b.get("input")),
                            "input": trunc(b.get("input"), MAX_INPUT)})
            elif bt == "tool_result":
                out.append({**base, "kind": "result", "id": b.get("tool_use_id"),
                            "error": bool(b.get("is_error")),
                            "text": trunc(result_text(b.get("content")), MAX_RESULT)})
    return out


def parse_session_line(line, agent):
    try:
        return normalize(json.loads(line), agent)
    except ValueError:
        return []


CODEX_SECTIONS = {"user": "prompt", "codex": "text", "exec": "exec", "thinking": "thinking",
                  "tokens used": "raw"}


class FlowParser:
    """Job-Logs: stream-json von `claude -p` plus Klartext (Kopfzeilen, Codex, CI).

    Zustandsbehaftet, weil Codex seine Ausgabe in Abschnitte gliedert
    (Zeilen `user`, `codex`, `exec`, `thinking`, `tokens used`)."""

    def __init__(self):
        self.section = None   # aktueller Codex-Abschnitt

    def __call__(self, line, agent):
        s = line.decode("utf-8", "replace") if isinstance(line, bytes) else line
        st = s.strip()
        if st.startswith("{"):
            try:
                return normalize(json.loads(st), agent)
            except ValueError:
                pass
        m = re.match(r"^=====\s+(\d\d:\d\d:\d\d)\s+\$\s+(.*)$", st)
        if m:
            self.section = None
            cmd = m.group(2)
            return [{"ts": None, "agent": agent, "kind": "run", "time": m.group(1),
                     "text": cmd.split(" # ")[0][:120], "detail": cmd}]
        if st in CODEX_SECTIONS and s.rstrip("\r") == st:
            self.section = st
            return [{"kind": "_brk"}]   # trennt Abschnitte beim Zusammenfassen
        if not st and self.section is None:
            return []
        kind = CODEX_SECTIONS.get(self.section, "raw")
        return [{"ts": None, "agent": agent, "kind": kind, "codex": self.section is not None,
                 "text": s.rstrip("\n")[:2000]}]


def merge_raw(events):
    """Fasst aufeinanderfolgende Klartext-Zeilen (gleiche Art) zu einem Block zusammen."""
    out = []
    for e in events:
        if e["kind"] == "_brk":
            out.append(e)
            continue
        prev = out[-1] if out else None
        textual = e["kind"] == "raw" or e.get("codex")
        if (textual and prev and prev["kind"] == e["kind"]
                and bool(prev.get("codex")) == bool(e.get("codex"))):
            if len(prev["text"]) < 20000:
                prev["text"] += "\n" + e["text"]
        else:
            out.append(dict(e))
    for e in out:
        if e.get("codex") or e["kind"] == "raw":
            e["text"] = e["text"].strip("\n")
    return [e for e in out if e["kind"] != "_brk" and (e.get("text") != "" or e["kind"] not in ("raw", "text", "prompt", "exec", "thinking"))]


# ---------------------------------------------------------------- Chat-Sessions

def session_files(path):
    """Haupt-Log plus Subagent-Logs (<session>/**/*.jsonl)."""
    files = [(path, "main")]
    sub = path.with_suffix("")
    if sub.is_dir():
        for f in sorted(sub.rglob("*.jsonl")):
            files.append((f, f.stem))
    return files


def find_session(sid):
    if not re.fullmatch(r"[A-Za-z0-9-]+", sid or ""):
        return None
    for p in PROJECTS.glob(f"*/{sid}.jsonl"):
        return p
    return None


def read_title(path):
    title, first = None, None
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if '"ai-title"' in line:
                    try:
                        title = json.loads(line).get("aiTitle") or title
                    except ValueError:
                        pass
                elif first is None and '"last-prompt"' in line:
                    try:
                        first = json.loads(line).get("lastPrompt")
                    except ValueError:
                        pass
    except OSError:
        pass
    return title or (first or "")[:80] or "(ohne Titel)"


def list_sessions():
    now = time.time()
    res = []
    for p in PROJECTS.glob("*/*.jsonl"):
        mtime = max(f.stat().st_mtime for f, _ in session_files(p))
        res.append({"id": p.stem, "project": p.parent.name, "mtime": mtime,
                    "active": now - mtime < 30, "title": read_title(p)})
    res.sort(key=lambda s: s["mtime"], reverse=True)
    return res[:50]


# ---------------------------------------------------------------- Agentic Flow

def read_json(path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def flow_log_path(rel):
    """Prüft, dass der Pfad wirklich unter FLOW_LOGS liegt."""
    if not rel:
        return None
    p = (FLOW_LOGS / rel).resolve() if not rel.startswith("/") else Path(rel).resolve()
    try:
        p.relative_to(FLOW_LOGS.resolve())
    except ValueError:
        return None
    return p if p.is_file() else None


def last_activity(path, limit=300_000):
    """Liest das Ende eines Job-Logs und liefert die letzte Aktion."""
    try:
        size = path.stat().st_size
        with open(path, "rb") as fh:
            fh.seek(max(0, size - limit))
            data = fh.read()
    except OSError:
        return None
    # CI-Protokolle (Prüfskript, kein Agent): aktuellen Schritt („▶ …“) und Zeit seit der letzten Ausgabe zeigen statt der
    # letzten Zeile – sonst stand dort z. B. minutenlang „webpack.Progress 9%“, während der Volltest still arbeitete.
    if "-ci-" in path.name or "nachtci" in path.name:
        schritte = [z for z in data.decode("utf-8", "replace").splitlines() if z.startswith("▶")]
        if schritte:
            still = int((time.time() - path.stat().st_mtime) // 60)
            return {"kind": "tool", "name": "CI", "running": True, "sub": False,
                    "summary": schritte[-1][2:].strip() + (f" · letzte Ausgabe vor {still} Min." if still >= 1 else "")}
    pending = {}
    last = None
    parse = FlowParser()
    events = []
    for line in data.split(b"\n"):
        events.extend(parse(line, "main"))
    for e in merge_raw(events):
        if e.get("codex"):
            first = (e["text"].strip().splitlines() or [""])[0][:200]
            if e["kind"] == "exec":
                last = {"kind": "tool", "name": "Codex exec", "summary": first, "sub": False}
            elif e["kind"] == "text":
                last = {"kind": "text", "summary": "Codex: " + first, "sub": False}
            elif e["kind"] == "thinking":
                last = {"kind": "text", "summary": "Codex überlegt: " + first, "sub": False}
            continue
        if e["kind"] == "tool":
            pending[e["id"]] = e
            last = {"kind": "tool", "name": e["name"], "summary": e["summary"],
                    "sub": e["agent"] != "main"}
        elif e["kind"] == "result":
            pending.pop(e.get("id"), None)
        elif e["kind"] == "text":
            last = {"kind": "text", "summary": e["text"].strip().splitlines()[0][:200],
                    "sub": e["agent"] != "main"}
        elif e["kind"] == "done":
            last = {"kind": "done", "summary": e["text"]}
        elif e["kind"] == "run":
            pending.clear()
            last = None
    if pending:
        e = list(pending.values())[-1]
        return {"kind": "tool", "name": e["name"], "summary": e["summary"],
                "sub": e["agent"] != "main", "running": True}
    return last


def list_flow_logs(running_logs, days=2):
    now = time.time()
    res = []
    dirs = sorted((d for d in FLOW_LOGS.glob("*") if d.is_dir()), reverse=True)[:days]
    for d in dirs:
        for f in d.glob("*.log"):
            try:
                st = f.stat()
            except OSError:
                continue
            m = LOG_NAME_RE.match(f.name)
            info = m.groupdict() if m else {"project": "", "wid": "", "phase": f.stem, "time": ""}
            res.append({"log": str(f.relative_to(FLOW_LOGS)), "name": f.name, "mtime": st.st_mtime,
                        "size": st.st_size, "date": d.name, **info,
                        "active": str(f) in running_logs or now - st.st_mtime < 20})
    res.sort(key=lambda x: x["mtime"], reverse=True)
    return res[:60]


def journal_results():
    """Ergebnis je Log-Datei aus dem Journal (job_ende)."""
    out = {}
    for j in sorted((FLOW_HOME / "agent-host" / "journal").glob("*.jsonl"))[-1:]:
        try:
            with open(j, encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    if '"job_ende"' not in line:
                        continue
                    try:
                        d = json.loads(line)
                    except ValueError:
                        continue
                    if d.get("log"):
                        out[d["log"]] = {"ergebnis": d.get("ergebnis"), "fehler": d.get("fehler"),
                                         "dauer_s": d.get("dauer_s"), "modell": d.get("modell")}
        except OSError:
            pass
    return out


LOCAL_CFG = FLOW_HOME / "agent-host" / "config.local.json"
BUDGET_STUFEN = (25, 50, 100, 200, 300, 500)   # 25.11.: Stufen bis 500 $


def budget_aktuell(status_budget):
    lokal = (read_json(LOCAL_CFG, {}) or {}).get("api_fallback") or {}
    return lokal.get("tagesbudget_usd") or status_budget


def budget_setzen(usd):
    """Tagesbudget als lokale Übersteuerung (config.local.json des Agent-Hosts) – nur die erlaubten Stufen."""
    usd = int(usd)
    if usd not in BUDGET_STUFEN:
        raise ValueError("Budget nur " + ", ".join(map(str, BUDGET_STUFEN)))
    skript = ("import json,os,sys\n"
              f"p={str(LOCAL_CFG)!r}\n"
              "d=json.load(open(p)) if os.path.exists(p) else {}\n"
              "d.setdefault('api_fallback',{})['tagesbudget_usd']=int(sys.argv[1])\n"
              "t=p+'.neu'; json.dump(d,open(t,'w'),indent=2,ensure_ascii=False); os.replace(t,p)\n")
    res = subprocess.run(["sudo", "-n", "-u", "agent", "/usr/bin/python3", "-c", skript, str(usd)],
                         stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=10)
    if res.returncode:
        raise RuntimeError(res.stderr.decode(errors="replace")[-200:] or "sudo fehlgeschlagen")


QUALITAET_AB = os.environ.get("FLOW_QUALITAET_AB", "2026-11-23T04:44:00")   # Messbeginn Qualitätskennzahlen


def journal_events(tage=14):
    ab = (datetime.now() - timedelta(days=tage)).strftime("%Y-%m-%d")
    out = []
    for j in sorted((FLOW_HOME / "agent-host" / "journal").glob("*.jsonl"))[-2:]:
        try:
            with open(j, encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    if line.startswith('{"zeit": "') and line[10:20] < ab:
                        continue
                    try:
                        e = json.loads(line)
                    except ValueError:
                        continue
                    if (e.get("zeit") or "")[:10] >= ab:
                        out.append(e)
        except OSError:
            pass
    return out


ADO_BOARD = {"daten": None, "stand": None, "fehler": None, "lauf": 0, "laeuft": False}
ADO_JETZT = threading.Event()          # weckt die Schleife sofort (Refresh-Knopf im Dashboard)


def tracker_art():
    """„linear“ oder „ado“ laut installierter Rechner-Konfiguration des Agenten."""
    try:
        t = (FLOW_HOME / "agent-host" / "host" / "host.yaml").read_text(encoding="utf-8")
        m = re.search(r"^tracker:\s*['\"]?(\w+)", t, re.M)
        return "linear" if m and m.group(1).lower() == "linear" else "ado"
    except OSError:
        return "ado"


# ---------------------------------------------------------------- Sprache (i18n)
# Katalog monitor/i18n.json: {"<deutscher Text>": {"en": "…", "es": "…"}} – Deutsch ist die Quelle.
# Die Sprache der Maschine steht in host.yaml (sprache: de | en | es); wirksam ist die installierte Kopie.
I18N_DATEI = HERE / "i18n.json"
SPRACHEN = ("de", "en", "es")
_I18N = {"mtime": None, "katalog": {}}


def sprache():
    """„de“, „en“ oder „es“ laut installierter Rechner-Konfiguration des Agenten (Standard de)."""
    try:
        t = (FLOW_HOME / "agent-host" / "host" / "host.yaml").read_text(encoding="utf-8")
        m = re.search(r"^sprache:\s*['\"]?(\w+)", t, re.M)
        s = m.group(1).lower() if m else "de"
    except OSError:
        s = "de"
    return s if s in SPRACHEN else "de"


def katalog():
    """Übersetzungskatalog (neu gelesen, sobald sich die Datei ändert)."""
    try:
        mt = I18N_DATEI.stat().st_mtime
    except OSError:
        return {}
    if _I18N["mtime"] != mt:
        try:
            _I18N.update(katalog=json.loads(I18N_DATEI.read_text(encoding="utf-8")), mtime=mt)
        except (OSError, ValueError):
            pass
    return _I18N["katalog"]


def i18n(sp=None):
    """GET /api/i18n: Sprache und Übersetzungen deutscher Text → Zielsprache (für Deutsch leer)."""
    sp = sp if sp in SPRACHEN else sprache()
    if sp == "de":
        return {"sprache": sp, "t": {}}
    return {"sprache": sp, "t": {k: v[sp] for k, v in katalog().items() if isinstance(v, dict) and v.get(sp)}}


def tr(de, sp=None, **p):
    """Text für Menschen in der Sprache der Maschine; Platzhalter {name} aus p."""
    sp = sp or sprache()
    s = ((katalog().get(de) or {}).get(sp) if sp != "de" else None) or de
    return re.sub(r"\{(\w+)\}", lambda m: str(p[m.group(1)]) if m.group(1) in p else m.group(0), s)


def ado_board_schleife(intervall=60):
    """Board direkt aus dem Tracker (ADO: Spalten, WIP-Limits; Linear: Status-Spalten des Teams), jede Minute –
    unabhängig vom Dispatcher."""
    while True:
        ADO_JETZT.clear()
        ADO_BOARD["laeuft"] = True
        try:
            linear = tracker_art() == "linear"
            ADO_BOARD["quelle"] = "Linear" if linear else "Azure DevOps"
            res = subprocess.run(["sudo", "-n", "-u", "agent", "-H", "/usr/bin/python3", "-"],
                                 stdin=open(HERE / ("linear_board.py" if linear else "ado_board.py"), "rb"),
                                 capture_output=True, timeout=90, cwd="/")
            if res.returncode:
                raise RuntimeError(res.stderr.decode(errors="replace")[-300:])
            roh = json.loads(res.stdout)
            board = roh["board"] if isinstance(roh, dict) and "board" in roh else roh
            ADO_BOARD.update(daten=board, fuellung=(roh.get("fuellung") if isinstance(roh, dict) else None) or {},
                             stand=datetime.now().isoformat(timespec="seconds"), fehler=None)
        except Exception as e:
            ADO_BOARD["fehler"] = str(e)[:300]
        ADO_BOARD["laeuft"] = False
        ADO_BOARD["lauf"] += 1
        ADO_JETZT.wait(intervall)


# ---------------------------------------------------------------- Extra-Credits-Guthaben (25.11.)
# Stand aus dem Nutzungs-Endpunkt, den auch /usage in Claude Code nutzt (OAuth-Token des Benutzers agent). Alle 5 Min.
EXTRA = {"daten": None, "stand": None, "fehler": None}
EXTRA_SKRIPT = r"""
import json, os, urllib.request
tok = json.load(open(os.path.expanduser("~/.claude/.credentials.json")))["claudeAiOauth"]["accessToken"]
r = urllib.request.Request("https://api.anthropic.com/api/oauth/usage", headers={
    "Authorization": "Bearer " + tok, "anthropic-beta": "oauth-2025-04-20", "User-Agent": "claude-code"})
x = json.loads(urllib.request.urlopen(r, timeout=20).read()).get("extra_usage") or {}
print(json.dumps(x))
"""


def extra_schleife(intervall=300):
    while True:
        try:
            res = subprocess.run(["sudo", "-n", "-u", "agent", "-H", "/usr/bin/python3", "-c", EXTRA_SKRIPT],
                                 capture_output=True, timeout=40)
            if res.returncode:
                raise RuntimeError(res.stderr.decode(errors="replace").strip().splitlines()[-1][:200])
            x = json.loads(res.stdout)
            teiler = 10 ** int(x.get("decimal_places") or 2)
            limit = x.get("monthly_limit")
            verbraucht = round(float(x.get("used_credits") or 0) / teiler, 2)
            EXTRA.update(daten={
                "aktiv": bool(x.get("is_enabled")) and not x.get("user_disabled"),
                "limit": round(limit / teiler, 2) if limit is not None else None,
                "verbraucht": verbraucht,
                "rest": round(limit / teiler - verbraucht, 2) if limit is not None else None,
                "prozent": round(float(x.get("utilization") or 0), 1),
                "erschoepft": bool(x.get("spend_limit_reached")),
                "grund": x.get("disabled_reason"), "waehrung": x.get("currency") or "USD"},
                stand=datetime.now().isoformat(timespec="seconds"), fehler=None)
        except Exception as e:
            EXTRA["fehler"] = str(e)[:200]
        time.sleep(intervall)


# ---------------------------------------------------------------- Wizard „Braucht dich“ (25.11.)
ENTSCHEIDUNGEN = {"daten": [], "stand": None, "zeit": 0.0, "fehler": None}
ENTSCHEIDUNGEN_LOCK = threading.Lock()
WIZARD_TYPEN = ("frage", "eskalation", "blockiert", "freigabe", "budget")
ERLEDIGT = HERE / "entscheidungen-erledigt.json"     # {schluessel: zeit} – schon getroffene Entscheidungen (7 Tage)


def erledigt_lesen():
    try:
        d = json.loads(ERLEDIGT.read_text())
    except (OSError, ValueError):
        return {}
    grenze = time.time() - 7 * 86400
    return {k: v for k, v in d.items() if v > grenze}


def erledigt_merken(schluessel):
    """Getroffene Entscheidung merken: Der Bot braucht bis zu einer Minute, bis Ticket und Tag umgestellt sind – bis
    dahin (und bei „Später“ dauerhaft) soll der Wizard sie nicht noch einmal anbieten (25.11.). Eine neue Frage
    des Agenten hat einen neuen Kommentar und damit einen neuen Schlüssel."""
    if not schluessel:
        return
    d = erledigt_lesen()
    d[str(schluessel)[:200]] = time.time()
    tmp = ERLEDIGT.with_suffix(".neu")
    tmp.write_text(json.dumps(d, ensure_ascii=False))
    os.replace(tmp, ERLEDIGT)


def entscheidungen(frisch=False):
    """Offene Entscheidungen (entscheidungen.py als Benutzer agent), höchstens alle 30 s neu."""
    with ENTSCHEIDUNGEN_LOCK:
        if not frisch and time.time() - ENTSCHEIDUNGEN["zeit"] < 30:
            return ENTSCHEIDUNGEN
        try:
            res = subprocess.run(["sudo", "-n", "-u", "agent", "-H", "/usr/bin/python3", "-"],
                                 stdin=open(HERE / "entscheidungen.py", "rb"), capture_output=True, timeout=120)
            if res.returncode:
                raise RuntimeError(res.stderr.decode(errors="replace")[-300:])
            ENTSCHEIDUNGEN.update(daten=json.loads(res.stdout), stand=datetime.now().isoformat(timespec="seconds"), fehler=None)
        except Exception as e:
            ENTSCHEIDUNGEN["fehler"] = str(e)[:300]
        ENTSCHEIDUNGEN["zeit"] = time.time()
        return ENTSCHEIDUNGEN


def entscheidung_senden(d):
    """Antwort aus dem Wizard an den Bot des Projekts (Eingabe „entscheidung“) – gleiche Wirkung wie Telegram."""
    typ = d.get("typ")
    if typ not in WIZARD_TYPEN:
        raise ValueError("unbekannte Art")
    if typ == "freigabe" and d.get("aktion") == "spaeter":        # nur merken, nichts an den Bot
        erledigt_merken(d.get("schluessel"))
        return
    e = {"art": "entscheidung", "typ": typ, "projekt": d.get("projekt"), "wid": int(d.get("wid") or 0),
         "aktion": str(d.get("aktion") or "")[:20], "label": str(d.get("label") or "")[:100],
         "text": str(d.get("text") or "")[:4000], "wert": int(d.get("wert") or 0)}
    if typ == "frage":
        e["antworten"] = [{"nr": str(a.get("nr", ""))[:5], "k": str(a.get("k") or "")[:2], "name": str(a.get("name") or "")[:200],
                           "empfohlen": bool(a.get("empfohlen")), "text": str(a.get("text") or "")[:2000]}
                          for a in (d.get("antworten") or [])[:20]]
    if typ == "budget" and e["wert"] not in BUDGET_STUFEN:
        raise ValueError("unbekannte Budget-Stufe")
    # Bot des Projekts, sonst der Host-Bot (Projekte ohne eigenen Bot; er führt Entscheidungen für jedes Projekt aus)
    bots = telegram_bots()
    bot = e["projekt"] if e["projekt"] in bots else ("_host" if "_host" in bots else next(iter(bots), None))
    telegram_eingabe(bot, e)
    erledigt_merken(d.get("schluessel"))
    with ENTSCHEIDUNGEN_LOCK:
        ENTSCHEIDUNGEN["zeit"] = 0.0           # nächster Abruf frisch (der Bot braucht ~1–5 s)


def aktualisieren(kachel):
    """Refresh-Knopf einer Kachel: zwischengespeicherte Quellen sofort neu anstoßen (alles andere liest /api/flow ohnehin frisch).
    Wartet nicht – der ADO-Abruf kann länger dauern; das Dashboard pollt, bis ado_board_lauf >= ziel ist."""
    if kachel == "board":
        # läuft gerade ein Abruf, zählt erst der nächste (der beginnt nach dem Klick)
        ziel = ADO_BOARD["lauf"] + (2 if ADO_BOARD["laeuft"] else 1)
        ADO_JETZT.set()
        return {"ziel": ziel}
    return {}


def ado_info():
    """Organisation und Projekte/Repos für Links ins Azure DevOps (aus der Host-Konfiguration)."""
    host = FLOW_HOME / "agent-host" / "host"
    def feld(text, k):
        m = re.search(rf"^{k}:\s*['\"]?([^'\"\n#]+)", text, re.M)
        return m.group(1).strip() if m else None
    try:
        org = feld((host / "host.yaml").read_text(encoding="utf-8"), "org") or ""
    except OSError:
        org = ""
    try:
        ws = feld((host / "host.yaml").read_text(encoding="utf-8"), "linear_workspace")
    except OSError:
        ws = None
    projekte = {}
    for p in sorted(host.glob("projekte/*.yaml")):
        t = p.read_text(encoding="utf-8")
        name = feld(t, "project")
        if name:
            projekte[name] = {"org": feld(t, "org") or org, "repo": feld(t, "repo") or name,
                              "ado_projekt": feld(t, "ado_projekt") or name, "linear_team": feld(t, "linear_team")}
    return {"org": org, "projekte": projekte, "standard": next(iter(projekte), None), "tracker": tracker_art(),
            "linear_workspace": ws}


def wip_limits():
    text = ""
    try:
        text = (FLOW_HOME / "agent-host" / "host" / "host.yaml").read_text(encoding="utf-8")
    except OSError:
        pass
    def wert(k, std):
        m = re.search(rf"^{k}:\s*(\d+)", text, re.M)
        return int(m.group(1)) if m else std
    return {"Planning": wert("wip_planning", 3), "In Review": wert("wip_in_review", 3)}


LAYOUT = HERE / "layout.json"
STEUERUNG = {  # Aktion → Felder in control.json (wie /pause, /weiter, /stopp, /rueckschau in Telegram)
    "pause": {"paused": True},
    "weiter": {"paused": False, "stop_requested": False},
    "stopp": {"paused": True, "stop_requested": True},
    "rueckschau": {"rueckschau_jetzt": True},
}


def steuern(aktion, projekt=None):
    """Ohne Projekt: ganzer Dispatcher (wie /pause in Telegram). Mit Projekt: nur dieses Projekt pausieren/fortsetzen
    (control.json pausiert_projekte – wie /pause im Telegram-Bot des Projekts; laufende Jobs laufen zu Ende)."""
    if projekt:
        if aktion not in ("pause", "weiter"):
            raise ValueError("je Projekt gibt es nur Pause und Weiter")
        if projekt not in {p["name"] for p in projekte_info() if p["art"] == "projekt"}:
            raise ValueError("unbekanntes Projekt")
        skript = ("import json,sys\nfrom hostlib import locked_json\n"
                  "p, an = sys.argv[1], sys.argv[2] == '1'\n"
                  "with locked_json('control') as c:\n"
                  "    s = set(c.get('pausiert_projekte') or [])\n"
                  "    c['pausiert_projekte'] = sorted(s | {p} if an else s - {p})\n")
        args = [projekt, "1" if aktion == "pause" else "0"]
    else:
        if aktion not in STEUERUNG:
            raise ValueError("unbekannte Aktion")
        skript = ("import json,sys\nfrom hostlib import locked_json\n"
                  "with locked_json('control') as c:\n    c.update(json.loads(sys.argv[1]))\n")
        args = [json.dumps(STEUERUNG[aktion])]
    res = subprocess.run(["sudo", "-n", "-u", "agent", "-H", "bash", "-c", 'cd ~/agent-host && python3 -c "$0" "$@"',
                          skript, *args],
                         stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=15)
    if res.returncode:
        raise RuntimeError(res.stderr.decode(errors="replace")[-200:] or "sudo fehlgeschlagen")


# ---------------------------------------------------------------- Projekte (mehrere Repos/Boards parallel)

HOST_PROJEKT = "Agent-Host"     # Jobs des Hosts selbst (Prozess-Lernen, Rückschau) – kein Board, kein Repo
PROJEKT_FARBEN = ["#4e79a7", "#e0803a", "#59a14f", "#b07aa1", "#d1495b", "#3fa7a3", "#c9a227", "#9c755f"]


def projekt_von(x):
    """Projektname eines Status-/Journal-Eintrags (running: project, Journal/PRs: projekt; Host-Jobs: dict)."""
    p = (x.get("project") or x.get("projekt")) if isinstance(x, dict) else None
    if isinstance(p, dict):
        p = p.get("project")
    return p or None


def nennt(text, projekt):
    """Freitext-Einträge (Warteschlange, Zuletzt passiert) enthalten den Projektnamen als eigenes Wort."""
    return bool(re.search(rf"(?<![\w-]){re.escape(projekt)}(?![\w-])", str(text)))


def passt(x, projekt):
    """Gehört ein Eintrag (dict oder Freitext) zum Projekt?"""
    return projekt_von(x) == projekt if isinstance(x, dict) else nennt(x, projekt)


def projekte_info(status=None, control=None):
    """Alle Projekte aus host/projekte/*.yaml mit ADO-Org, Projekt, Board (Team), Repo, Farbe, Pause und Zählern.
    Optional in der YAML: farbe: '#rrggbb' (sonst feste Farbe nach Reihenfolge), aktiv: false."""
    from urllib.parse import quote
    host = FLOW_HOME / "agent-host" / "host"
    status = status if status is not None else (read_json(FLOW_STATE / "status.json", {}) or {})
    control = control if control is not None else (read_json(FLOW_STATE / "control.json", {}) or {})
    pausiert = set(control.get("pausiert_projekte") or [])
    def feld(text, k):
        m = re.search(rf"^{k}:\s*['\"]?([^'\"\n#]+)", text, re.M)
        return m.group(1).strip() if m else None
    try:
        host_text = (host / "host.yaml").read_text(encoding="utf-8")
    except OSError:
        host_text = ""
    org_std = feld(host_text, "org") or ""
    ws = feld(host_text, "linear_workspace")
    liste = []
    for i, pfad in enumerate(sorted(host.glob("projekte/*.yaml"))):
        try:
            t = pfad.read_text(encoding="utf-8")
        except OSError:
            continue
        name = feld(t, "project")
        if not name:
            continue
        org, team, repo = feld(t, "org") or org_std, feld(t, "team") or f"{name} Team", feld(t, "repo") or name
        linear_team = feld(t, "linear_team")
        if linear_team:      # Linear-Maschine: Board in Linear, Repo und PRs in GitHub (repo = owner/name)
            team_url = (f"https://linear.app/{quote(ws)}/team/{quote(linear_team)}/all" if ws
                        else f"https://linear.app/team/{quote(linear_team)}/all")
            gh = f"https://github.com/{quote(repo, safe='/')}"
            links = {"projekt": team_url, "board": team_url, "repo": gh, "prs": f"{gh}/pulls"}
        else:
            basis = f"https://dev.azure.com/{quote(org)}/{quote(feld(t, 'ado_projekt') or name)}"
            links = {"projekt": basis, "board": f"{basis}/_boards/board/t/{quote(team)}",
                     "repo": f"{basis}/_git/{quote(repo)}", "prs": f"{basis}/_git/{quote(repo)}/pullrequests"}
        farbe = feld(t, "farbe")
        liste.append({"name": name, "art": "projekt", "org": org, "team": team, "repo": repo,
                      "aktiv": (feld(t, "aktiv") or "true").lower() not in ("false", "no", "nein", "0"),
                      "farbe": farbe if farbe and re.fullmatch(r"#[0-9a-fA-F]{6}", farbe) else PROJEKT_FARBEN[i % len(PROJEKT_FARBEN)],
                      "pausiert": name in pausiert,
                      "links": links})
    liste.append({"name": HOST_PROJEKT, "art": "host", "farbe": "#8a8a85", "aktiv": True, "pausiert": False, "links": {}})

    running, queue = status.get("running") or [], status.get("queue") or []
    board, prs = status.get("board") or {}, status.get("prs") or []
    for p in liste:
        n = p["name"]
        p["laufend"] = sum(1 for r in running if projekt_von(r) == n)
        p["warteschlange"] = sum(1 for q in queue if passt(q, n))
        its = [i for sp in (board.get(n) or {}).values() for i in sp]
        p["braucht"] = (sum(1 for i in its if {"needs-human", "blocked"} & set(i.get("tags") or []))
                        + sum(1 for x in prs if x.get("projekt") == n and x.get("merge") == "conflicts"))
        p["offene_prs"] = sum(1 for x in prs if x.get("projekt") == n)
    return liste


def item_titel(board):
    t = {}
    for spalten in (board or {}).values():
        for its in spalten.values():
            for i in its:
                t[i["id"]] = i.get("titel", "")
    return t


def ideen(ev, board, prs, status, control, menge=None, eingeschraenkt=False):
    """Zusatzkacheln: Braucht dich, Durchlaufzeit, Kosten je Item, Review-Befunde, Abhängigkeiten."""
    titel = item_titel(board)
    alle = [dict(i, spalte=sp, projekt=p) for p, spalten in (board or {}).items() for sp, its in spalten.items() for i in its]
    braucht = []
    sp = sprache()
    teams = {n: v.get("linear_team") for n, v in ado_info()["projekte"].items()}
    kenn = lambda wid, pj: f"{teams[pj]}-{wid}" if teams.get(pj) else f"AB#{wid}"   # Linear: TEAM-123, ADO: AB#123
    for i in alle:
        if "needs-human" in (i.get("tags") or []):
            braucht.append({"art": "mensch", "text": f"{kenn(i['id'], i['projekt'])} {i['titel']}", "projekt": i["projekt"], "wid": i["id"],
                            "detail": tr("{spalte} · wartet auf deine Entscheidung", sp, spalte=i["spalte"])})
        elif "blocked" in (i.get("tags") or []):
            braucht.append({"art": "blockiert", "text": f"{kenn(i['id'], i['projekt'])} {i['titel']}", "projekt": i["projekt"], "wid": i["id"],
                            "detail": tr("{spalte} · blockiert", sp, spalte=i["spalte"])})
    for p in prs:
        if p.get("merge") == "conflicts":
            braucht.append({"art": "konflikt", "text": f"PR {p['pr']} {p.get('titel', '')}", "detail": tr("Merge-Konflikt mit main", sp), "projekt": p.get("projekt")})
    if control.get("paused"):
        braucht.append({"art": "pause", "text": tr("Dispatcher ist pausiert", sp), "detail": tr("Es starten keine neuen Jobs", sp)})
    for pp in control.get("pausiert_projekte") or []:
        if menge is None or pp in menge:
            braucht.append({"art": "pause", "text": tr("Projekt {projekt} ist pausiert", sp, projekt=pp),
                            "detail": tr("Für dieses Projekt starten keine neuen Jobs", sp), "projekt": pp})
    if status.get("last_error") and not eingeschraenkt:     # kann andere Projekte nennen
        braucht.append({"art": "fehler", "text": tr("Letzter Fehler", sp), "detail": str(status["last_error"])[:160]})

    start, ende = {}, {}
    for e in ev:
        if e.get("ereignis") == "job_start" and e.get("item") and e.get("phase") == "PLAN":
            start.setdefault(e["item"], e["zeit"])
        if e.get("ereignis") == "gemerged" and e.get("item"):
            ende[e["item"]] = (e["zeit"], e.get("runden"), e.get("projekt"))
    durchlauf = []
    for wid, (zeit, runden, proj) in ende.items():
        if wid in start:
            h = (datetime.fromisoformat(zeit) - datetime.fromisoformat(start[wid])).total_seconds() / 3600
            durchlauf.append({"item": wid, "titel": titel.get(wid, ""), "stunden": round(h, 1), "runden": runden, "zeit": zeit, "projekt": proj})
    durchlauf.sort(key=lambda x: x["zeit"], reverse=True)

    kosten = {}
    for e in ev:
        if e.get("item") and e.get("ereignis") in ("verbrauch", "api_verbrauch"):
            k = kosten.setdefault(e["item"], {"item": e["item"], "titel": titel.get(e["item"], ""), "abo": 0.0, "api": 0.0, "laeufe": 0, "projekt": e.get("projekt")})
            if e["ereignis"] == "verbrauch":
                k["abo"] += float(e.get("api_gegenwert_usd") or 0); k["laeufe"] += 1
            else:
                k["api"] += float(e.get("usd") or 0)
    kosten = sorted(({**k, "abo": round(k["abo"], 2), "api": round(k["api"], 2)} for k in kosten.values()),
                    key=lambda k: k["abo"] + k["api"], reverse=True)[:12]

    seit7 = (datetime.now() - timedelta(days=7)).strftime("%Y-%m-%d")
    rv = [e for e in ev if e.get("ereignis") == "review" and e["zeit"][:10] >= seit7]
    befunde = {"blocker": sum(int(e.get("blocker") or 0) for e in rv), "major": sum(int(e.get("major") or 0) for e in rv),
               "minor": sum(int(e.get("minor") or 0) for e in rv), "reviews": len(rv),
               "bestanden": sum(1 for e in rv if e.get("urteil") == "pass"),
               "api_reviews": sum(1 for e in rv if str(e.get("pruefer", "")).startswith("API"))}

    blockt = {}
    for i in alle:
        for v in i.get("wartet_auf") or []:
            blockt.setdefault((v, i["projekt"]), []).append({"id": i["id"], "titel": i["titel"]})
    abhaengig = sorted(({"item": v, "projekt": pj, "titel": titel.get(v, ""), "wartende": w} for (v, pj), w in blockt.items()),
                       key=lambda x: len(x["wartende"]), reverse=True)
    return {"braucht": braucht, "durchlauf": durchlauf[:12], "kosten_items": kosten, "befunde": befunde,
            "abhaengig": abhaengig, "steuerung": {"paused": bool(control.get("paused")),
                                                   "stop_requested": bool(control.get("stop_requested"))}}


def dashboard(projekt=None, erlaubt=None):
    """Kennzahlen für das Entwicklerboard (Tab Agentic Flow). Mit projekt: nur Journal, Board, PRs und Wartende dieses Projekts;
    Kontingente, Budget-Quelle und Extra-Credits gelten immer für den ganzen Host.
    erlaubt (Rechte im Web-Zugang): Menge der Projekte, die der Benutzer sehen darf; None = alle."""
    status = read_json(FLOW_STATE / "status.json", {}) or {}
    control = read_json(FLOW_STATE / "control.json", {}) or {}
    menge = {projekt} if projekt else (set(erlaubt) if erlaubt is not None else None)
    ev_alle = journal_events(45)
    ev = [e for e in ev_alle if e.get("projekt") in menge] if menge is not None else ev_alle
    nur = (lambda d: {k: v for k, v in (d or {}).items() if k in menge}) if menge is not None else (lambda d: d or {})
    board = nur(status.get("board"))
    prs = [p for p in status.get("prs") or [] if menge is None or p.get("projekt") in menge]
    ado = ado_info()
    if erlaubt is not None:
        ado["projekte"] = {k: v for k, v in ado["projekte"].items() if k in erlaubt}
        ado["standard"] = next(iter(ado["projekte"]), None)
    heute = datetime.now().date()
    tage = [(heute - timedelta(days=i)).isoformat() for i in range(13, -1, -1)]
    seit7 = tage[-7]
    proTag = lambda pred, wert=lambda e: 1: [round(sum(wert(e) for e in ev if e["zeit"][:10] == t and pred(e)), 2) for t in tage]
    merges = proTag(lambda e: e["ereignis"] == "gemerged")
    # Qualitätskennzahlen erst ab dem Stand, in dem Vorab-Tor, Rundenzählung und Limit-Ersatz wirken (davor Einführungsphase)
    ab_q = max(seit7, QUALITAET_AB)
    r1 = [e for e in ev if e["ereignis"] == "review" and e.get("runde") == 1 and e["zeit"] >= ab_q]
    gm7 = [e for e in ev if e["ereignis"] == "gemerged" and e["zeit"] >= ab_q]
    buch = read_json(FLOW_STATE / "api_kosten.json", {}) or {}
    return {
        "tage": tage,
        "merges": merges,
        "jobs": proTag(lambda e: e["ereignis"] == "job_ende"),
        "fehler_heute": sum(1 for e in ev if e["ereignis"] == "job_ende" and e.get("fehler") and e["zeit"][:10] == tage[-1]),
        "abo_wert": proTag(lambda e: e["ereignis"] == "verbrauch", lambda e: float(e.get("api_gegenwert_usd") or 0)),
        # je Projekt aus dem Journal (api_verbrauch), sonst das Kassenbuch des Hosts
        "api_kosten": proTag(lambda e: e["ereignis"] == "api_verbrauch", lambda e: float(e.get("usd") or 0)) if menge is not None
                      else [round(float(buch.get(t, 0)), 2) for t in tage],
        "review_r1": {"bestanden": sum(1 for e in r1 if e.get("urteil") == "pass"), "gesamt": len(r1)},
        "runden_merge": round(sum(e.get("runden") or 0 for e in gm7) / len(gm7), 1) if gm7 else None,
        "eskalationen7": sum(1 for e in ev if e["ereignis"] in ("eskaliert", "blocker_eskaliert") and e["zeit"] >= ab_q),
        "messung_ab": ab_q,
        "board": board,
        "board_stand": status.get("board_stand"),
        "ado_board": nur(ADO_BOARD["daten"]) if ADO_BOARD["daten"] is not None else None, "ado_board_quelle": ADO_BOARD.get("quelle"), "fuellung": nur(ADO_BOARD.get("fuellung")), "ado_board_stand": ADO_BOARD["stand"], "ado_board_fehler": ADO_BOARD["fehler"], "ado_board_lauf": ADO_BOARD["lauf"],
        "wartet": {int(k.split("#")[1]): v.get("wartet_auf") or [] for k, v in (read_json(FLOW_STATE / "items.json", {}) or {}).items()
                   if "#" in k and v.get("wartet_auf") and (menge is None or k.split("#")[0] in menge)},
        "prs": prs,
        "wip": wip_limits(),
        "ado": ado,
        "kontingente": status.get("kontingente") or {},
        "limits": status.get("limits") or {},
        # Budget-Quelle (Abo → Extra-Credits → API-Key → Stillstand) und die letzten Wechsel aus dem Journal
        "budget_quelle": status.get("budget_quelle") or {},
        "budget_verlauf": [{"zeit": e["zeit"], "von": e.get("von"), "nach": e.get("nach"), "grund": e.get("grund")}
                           for e in ev_alle if e.get("ereignis") == "budget_quelle"][-8:][::-1],
        "budget_stufen": list(BUDGET_STUFEN),
        "extra_guthaben": dict(EXTRA),
        "projekt": projekt,
        **ideen(ev, board, prs, status, control, menge, eingeschraenkt=erlaubt is not None),
    }


def api_costs():
    """Kosten über den Claude-API-Key (nur Fallback bei Abo-Limit): Tag, Monat, Jahr aus state/api_kosten.json."""
    buch = read_json(FLOW_STATE / "api_kosten.json", {}) or {}
    status = (read_json(FLOW_STATE / "status.json", {}) or {}).get("api_fallback") or {}
    heute = datetime.now().strftime("%Y-%m-%d")

    def summe(prefix):
        return round(sum(float(v or 0) for k, v in buch.items() if k.startswith(prefix)), 2)
    return {"heute": summe(heute), "monat": summe(heute[:7]), "jahr": summe(heute[:4]),
            "budget": budget_aktuell(status.get("budget_usd")), "bereit": status.get("bereit"), "grund": status.get("grund") or ""}


def extra_in_verwendung(lp, max_bytes=2_000_000):
    """Läuft ein Abo-Job gerade über die Extra-Credits? Letztes rate_limit_event im Log: isUsingOverage."""
    try:
        with open(lp, "rb") as fh:
            fh.seek(0, 2)
            fh.seek(max(0, fh.tell() - max_bytes))
            data = fh.read().decode(errors="replace")
    except OSError:
        return False
    pos = data.rfind('"type":"rate_limit_event"')
    if pos < 0:
        return False
    zeile = data[pos:data.find("\n", pos) if data.find("\n", pos) >= 0 else None]
    return '"isUsingOverage":true' in zeile or '"overageInUse":true' in zeile


def job_weg(lp, model):
    """Abo oder API-Fallback und Modell eines laufenden Jobs – aus der Startzeile im Job-Log (=====  $ <Befehl>).
    API-Fallback: `claude -p --model X --effort Y` (Prompt über stdin). Abo: `claude -p <Prompt> …` bzw. `codex exec …`."""
    model = model or ""
    cmd = ""
    if lp:
        try:
            with open(lp, encoding="utf-8", errors="replace") as fh:
                for _ in range(200):
                    line = fh.readline()
                    if not line:
                        break
                    m = re.match(r"^=====\s+\d\d:\d\d:\d\d\s+\$\s+(.*)$", line.strip())
                    if m:
                        cmd = m.group(1)
        except OSError:
            pass
    m = re.match(r"claude -p --model (\S+) --effort (\S+)", cmd)
    if m:
        return {"weg": "api", "modell": f"{m.group(1)}/{m.group(2)}"}
    if model.startswith("API"):
        return {"weg": "api", "modell": model.split("·", 1)[-1]}
    if cmd.startswith("claude") and extra_in_verwendung(lp):
        return {"weg": "extra", "modell": model if model not in ("", "–") else ""}
    if cmd.startswith("codex"):
        m = re.search(r"\s-m\s+(\S+)", cmd)
        return {"weg": "abo", "modell": "Codex" + (f" · {m.group(1)}" if m else "")}
    return {"weg": "abo" if cmd or model not in ("", "–") else "", "modell": model if model not in ("", "–") else ""}


def flow_overview(projekt=None, erlaubt=None):
    """Alles für den Tab Agentic Flow. projekt filtert Agenten, Warteschlange, Verlauf, Logs, Lotse und Kennzahlen;
    die Projektliste mit Zählern kommt ungefiltert mit (für die Projekt-Leiste).
    erlaubt (Rechte im Web-Zugang): nur diese Projekte, auch in der Projekt-Leiste; None = alle (mit Agent-Host)."""
    status = read_json(FLOW_STATE / "status.json", {}) or {}
    control = read_json(FLOW_STATE / "control.json", {}) or {}
    projekte = projekte_info(status, control)
    if erlaubt is not None:
        erlaubt = set(erlaubt) - {HOST_PROJEKT}
        projekte = [p for p in projekte if p["name"] in erlaubt]
    if projekt and projekt not in {p["name"] for p in projekte}:
        projekt = None
    if projekt:
        gehoert = lambda x: passt(x, projekt)
    elif erlaubt is not None:
        gehoert = lambda x: any(passt(x, p) for p in erlaubt)
    else:
        gehoert = lambda x: True
    menge = {projekt} if projekt else erlaubt
    running = []
    for r in status.get("running") or []:
        if not gehoert(r):
            continue
        r = dict(r)
        lp = flow_log_path(r.get("log") or "")
        if not lp and r.get("wid"):       # Log noch nicht im Status: neuestes Log des Items seit Jobstart
            try:
                start = datetime.fromisoformat(r.get("started") or "").timestamp() - 30
            except ValueError:
                start = 0
            kandidaten = [p for p in FLOW_LOGS.glob(f"*/{r.get('project', '')}-AB{r['wid']}-*.log")
                          if p.stat().st_mtime >= start]
            lp = max(kandidaten, key=lambda p: p.stat().st_mtime) if kandidaten else None
        if lp:
            r["log"] = str(lp.relative_to(FLOW_LOGS))
            r["activity"] = last_activity(lp)
            r["log_mtime"] = lp.stat().st_mtime
        r.update(job_weg(lp, r.get("model")))
        running.append(r)
    running_logs = {str(FLOW_LOGS / r["log"]) for r in running if r.get("log")}
    results = journal_results()
    logs = [l for l in list_flow_logs(running_logs) if menge is None or (l.get("project") or HOST_PROJEKT) in menge]
    for l in logs:
        l["result"] = results.get(str(FLOW_LOGS / l["log"]))
    return {
        "available": FLOW_STATE.is_dir(),
        "mode": status.get("mode"),
        "last_poll": status.get("last_poll"),
        "last_error": status.get("last_error") if erlaubt is None else None,     # kann andere Projekte nennen
        "paused": control.get("paused"),
        "stop_requested": control.get("stop_requested"),
        "running": running,
        "queue": [q for q in status.get("queue") or [] if gehoert(q)],
        "recent": [x for x in status.get("recent") or [] if gehoert(x)],
        # Ticket-Lotse: Warteschlange und letzte Entscheidungen
        "lotse": {k: [x for x in v if gehoert(x)] if isinstance(v, list) else v for k, v in (status.get("lotse") or {}).items()},
        "projekte": projekte,
        "projekt": projekt,
        "logs": logs,
        "api": api_costs(),
        "dash": dashboard(projekt, erlaubt),
        "version": versionsinfo(status),
        "sprache": sprache(),
        "now": datetime.now().isoformat(timespec="seconds"),
    }


def versionsinfo(status):
    """Laufende Version (laut Dispatcher bzw. Installation) und Stand eines anstehenden Updates (state/update.json)."""
    inst = status.get("version")
    if not inst:
        try:
            inst = (FLOW_HOME / "agent-host" / ".version").read_text().strip()
        except OSError:
            inst = None
    upd = read_json(FLOW_STATE / "update.json", {}) or {}
    return {"installiert": inst, "update": {k: upd.get(k) for k in ("version", "status", "fehler")} if upd.get("version") else None}


# ---------------------------------------------------------------- Telegram-Chat

CHAT_DIR = FLOW_STATE / "chat"
ARTEFAKTE = FLOW_HOME / "artefakte"
BOT_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}$")   # Punkt erlaubt (Bot webshop.example), kein Pfad: kein / und kein führender Punkt


def telegram_bots():
    dateien = [p for p in CHAT_DIR.glob("*.jsonl") if not p.name.endswith(".eingang.jsonl")]
    return [p.stem for p in sorted(dateien, key=lambda p: p.stat().st_mtime, reverse=True)]   # jüngster Chat zuerst


def telegram_chat(bot, seit=0, max_n=400):
    if not BOT_RE.match(bot or ""):
        return {"bots": telegram_bots(), "nachrichten": [], "gesamt": 0}
    try:
        zeilen = (CHAT_DIR / f"{bot}.jsonl").read_text(encoding="utf-8").splitlines()
    except OSError:
        zeilen = []
    start = max(seit, len(zeilen) - max_n) if seit < len(zeilen) else len(zeilen)
    out = []
    for i in range(start, len(zeilen)):
        try:
            e = json.loads(zeilen[i])
        except ValueError:
            continue
        e["n"] = i
        out.append(e)
    wartet = (CHAT_DIR / f"{bot}.eingang.jsonl").exists() or (CHAT_DIR / f"{bot}.eingang.jsonl.arbeit").exists()
    return {"bots": telegram_bots(), "bot": bot, "nachrichten": out, "gesamt": len(zeilen), "wartet": wartet}


def telegram_eingabe(bot, eintrag):
    """Eingabe an den Bot übergeben. Der Zustand gehört dem Benutzer agent – Schreiben daher über sudo (wie der Updater)."""
    if not BOT_RE.match(bot or "") or not (CHAT_DIR / f"{bot}.jsonl").exists():
        raise ValueError("unbekannter Bot")
    zeile = json.dumps(eintrag, ensure_ascii=False) + "\n"
    res = subprocess.run(["sudo", "-n", "-u", "agent", "/usr/bin/tee", "-a", str(CHAT_DIR / f"{bot}.eingang.jsonl")],
                         input=zeile.encode(), stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=10)
    if res.returncode:
        raise RuntimeError(res.stderr.decode(errors="replace")[:200] or "sudo fehlgeschlagen")


def telegram_bild(pfad):
    p = Path(pfad or "").resolve()
    try:
        p.relative_to(ARTEFAKTE.resolve())
    except ValueError:
        return None
    if p.suffix.lower() not in (".png", ".jpg", ".jpeg", ".webp") or not p.is_file() or p.stat().st_size > 8_000_000:
        return None
    typ = {".jpg": "jpeg", ".jpeg": "jpeg", ".webp": "webp"}.get(p.suffix.lower(), "png")
    return f"data:image/{typ};base64," + base64.b64encode(p.read_bytes()).decode()


# ---------------------------------------------------------------- HTTP

LOKALE_HOSTS = ("localhost", "127.0.0.1", "::1")


def einstellungen_sperre(headers, post):
    """Einstellungen ändern Maschine und Zugänge: nur über localhost (direkt, VS Code oder den Web-Zugang web.mjs, der
    Token und Herkunft prüft und als 127.0.0.1 weiterleitet). Host-Prüfung gegen DNS-Rebinding; Schreiben nur mit
    Content-Type application/json (fremde Seiten können das nicht ohne CORS-Vorabfrage senden, die hier scheitert)."""
    try:
        host = urlparse("//" + (headers.get("Host") or "")).hostname
    except ValueError:
        host = None
    if host not in LOKALE_HOSTS:
        return "nur über localhost erreichbar"
    if post:
        herkunft = headers.get("Origin")
        if herkunft and urlparse(herkunft).hostname not in LOKALE_HOSTS:
            return "fremde Herkunft"
        if "application/json" not in (headers.get("Content-Type") or "").lower():
            return "Content-Type application/json erwartet"
    return None


# ---------------------------------------------------------------- Firmenlogo (oben links im Kopf)
# Liegt außerhalb des Programmverzeichnisses, damit Updates es nie überschreiben. Ausgeliefert nur als Bild mit strenger
# CSP (ein SVG kann nichts ausführen, auch nicht bei direktem Aufruf), hochgeladen nur über die Einstellungs-Sperre.
LOGO_DIR = Path(os.environ.get("MONITOR_LOGO_DIR") or Path.home() / ".config/claude-monitor")
LOGO_TYPEN = {"png": "image/png", "jpg": "image/jpeg", "webp": "image/webp", "svg": "image/svg+xml"}
LOGO_MAX = 400_000


def logo_datei():
    for ext, typ in LOGO_TYPEN.items():
        f = LOGO_DIR / f"logo.{ext}"
        if f.is_file():
            return f, typ
    return None, None


def logo_art(roh):
    """Bildart an den ersten Bytes erkennen (nicht am Dateinamen) → Endung oder Fehler."""
    if roh.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if roh.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if roh[:4] == b"RIFF" and roh[8:12] == b"WEBP":
        return "webp"
    try:
        text = roh.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError("Nur PNG, JPG, WebP oder SVG")
    kopf = text.lstrip()[:500].lower()
    if (kopf.startswith("<svg") or kopf.startswith("<?xml")) and "<svg" in text.lower():
        if re.search(r"<script|javascript:|\son\w+\s*=|<foreignobject", text, re.I):
            raise ValueError("SVG mit Skript oder Ereignissen ist nicht erlaubt")
        return "svg"
    raise ValueError("Nur PNG, JPG, WebP oder SVG")


def logo_setzen(d):
    """POST /api/einstellungen/logo {daten: "data:image/…;base64,…"} oder {loeschen: true}."""
    LOGO_DIR.mkdir(parents=True, exist_ok=True)
    if d.get("loeschen"):
        for ext in LOGO_TYPEN:
            (LOGO_DIR / f"logo.{ext}").unlink(missing_ok=True)
        return {"ok": True, "logo": False}
    m = re.match(r"^data:[\w/+.-]*;base64,([A-Za-z0-9+/=\s]+)$", str(d.get("daten") or ""))
    if not m:
        raise ValueError("Bilddaten fehlen")
    roh = base64.b64decode(m.group(1), validate=False)
    if not roh or len(roh) > LOGO_MAX:
        raise ValueError(f"Logo zu groß (höchstens {LOGO_MAX // 1000} KB)")
    ext = logo_art(roh)
    tmp = LOGO_DIR / f".logo-neu.{ext}"
    tmp.write_bytes(roh)
    for alt in LOGO_TYPEN:
        if alt != ext:
            (LOGO_DIR / f"logo.{alt}").unlink(missing_ok=True)
    tmp.replace(LOGO_DIR / f"logo.{ext}")
    return {"ok": True, "logo": True, "art": ext}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send_json(self, obj):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def verweigert(self, fehler):
        body = json.dumps({"ok": False, "fehler": fehler, "verweigert": True}, ensure_ascii=False).encode()
        self.send_response(403)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        url = urlparse(self.path)
        q = parse_qs(url.query)
        r = rechte.aus_kopf(self.headers)       # None = direkt über localhost (alles erlaubt)
        erlaubt = r.erlaubt if r else None
        if r and not r.admin and erlaubt is None:   # „alle Projekte“: alle echten, ohne die Jobs des Agent-Hosts
            erlaubt = {p["name"] for p in projekte_info() if p["art"] == "projekt"}
        if url.path.startswith("/api/") and url.path != "/api/rechte":
            fehler = rechte.pruefe_get(r, url.path, q)
            if fehler:
                self.verweigert(fehler)
                return
        if url.path == "/api/rechte":
            self.send_json(rechte.oeffentlich(r))
        elif url.path in ("/", "/index.html"):
            body = (HERE / "index.html").read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif url.path == "/api/logo.json":
            # Als data:-URL – so zeigt auch die VS-Code-Ansicht das Logo (dort sind nur eingebettete Bilder erlaubt)
            f, typ = logo_datei()
            self.send_json({"ok": True, "daten": f"data:{typ};base64," + base64.b64encode(f.read_bytes()).decode()} if f
                           else {"ok": True, "daten": None})
        elif url.path == "/api/logo":
            f, typ = logo_datei()
            if not f:
                self.send_error(404)
                return
            body = f.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", typ)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-cache")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; sandbox")
            self.end_headers()
            self.wfile.write(body)
        elif url.path == "/api/sessions":
            self.send_json(list_sessions())
        elif url.path == "/api/entscheidungen":
            e = entscheidungen(frisch=parse_qs(url.query).get("frisch") == ["1"])
            schon = erledigt_lesen()
            liste = rechte.entscheidungen(r, [x for x in e["daten"] if x.get("schluessel") not in schon])
            self.send_json({"ok": e["fehler"] is None, "liste": liste, "stand": e["stand"], "fehler": e["fehler"],
                            "ausgeblendet": len(e["daten"]) - len(liste)})
        elif url.path == "/api/i18n":
            self.send_json(i18n((q.get("sprache") or [""])[0] or None))
        elif url.path == "/api/flow":
            self.send_json(flow_overview((q.get("projekt") or [""])[0] or None, erlaubt))
        elif url.path == "/api/rollout":
            self.send_json(rechte.rollout(r, rollout_api.uebersicht(frisch=q.get("frisch") == ["1"])))
        elif url.path == "/api/lokal":
            self.send_json(rechte.lokal(r, rollout_api.lokal_status()))
        elif url.path == "/api/lokal/env":
            self.send_json(rollout_api.lokal_env((q.get("projekt") or [""])[0]))
        elif url.path == "/api/lokal/stream":
            pfad = rollout_api.lokal_log((q.get("projekt") or [""])[0])
            if not pfad:
                self.send_error(404)
                return
            self.konsole(pfad)
        elif url.path == "/api/rollout/werkzeuge":
            self.send_json(rollout_api.werkzeuge(frisch=q.get("frisch") == ["1"]))
        elif url.path == "/api/rollout/log":
            aid = q.get("id", [""])[0]
            if r and not r.admin and aid not in {a.get("id") for a in rechte.rollout(r, rollout_api.uebersicht()).get("auftraege") or []}:
                self.verweigert(rechte.KEIN_PROJEKT)
                return
            self.send_json(rollout_api.log_lesen(aid))
        elif url.path == "/api/extra":
            self.send_json(extra_api.aktuell())
        elif url.path == "/api/einstellungen" or url.path.startswith("/api/einstellungen/"):
            sperre = einstellungen_sperre(self.headers, post=False)
            if sperre:
                self.send_json({"ok": False, "fehler": sperre})
                return
            try:
                if url.path == "/api/einstellungen/benutzer":
                    antwort = benutzer_api.uebersicht([p["name"] for p in projekte_info() if p["art"] == "projekt"])
                elif url.path == "/api/einstellungen/tunnel":
                    antwort = {"ok": True, "tunnel": benutzer_api.tunnel_status()}
                else:
                    antwort = rechte.einstellungen(r, einstellungen_api.get(url.path, q))
            except Exception as e:
                antwort = {"ok": False, "fehler": str(e)[:300]}
            if antwort is None:
                self.send_error(404)
            else:
                self.send_json(antwort)
        elif url.path == "/api/telegram":
            bots = rechte.telegram_bots(r, telegram_bots())
            bot = q.get("bot", [bots[0] if bots else ""])[0]
            if r and bot not in bots:
                bot = bots[0] if bots else ""
            antwort = telegram_chat(bot, int(q.get("seit", ["0"])[0] or 0)) if bot else {"nachrichten": [], "gesamt": 0}
            antwort["bots"] = bots
            self.send_json(antwort)
        elif url.path == "/api/layout":
            self.send_json(read_json(LAYOUT, {}) or {})
        elif url.path == "/api/telegram/bild":
            self.send_json({"data": telegram_bild(q.get("pfad", [""])[0])})
        elif url.path == "/api/stream":
            if "log" in q:
                path = flow_log_path(q["log"][0])
                if not path:
                    self.send_error(404, "Log nicht gefunden")
                    return
                m = LOG_NAME_RE.match(path.name)
                if r and not r.projekt_ok(m.group("project") if m else HOST_PROJEKT):
                    self.verweigert(rechte.KEIN_PROJEKT)
                    return
                self.stream(lambda: [(path, "main")], FlowParser())
            else:
                path = find_session(q.get("session", [""])[0])
                if not path:
                    self.send_error(404, "Session nicht gefunden")
                    return
                self.stream(lambda: session_files(path), parse_session_line)
        else:
            self.send_error(404)

    def do_POST(self):
        url = urlparse(self.path)
        try:
            einst = url.path.startswith("/api/einstellungen/")
            if einst:
                sperre = einstellungen_sperre(self.headers, post=True)
                if sperre:
                    self.send_json({"ok": False, "fehler": sperre})
                    return
            laenge = min(int(self.headers.get("Content-Length") or 0), 600_000 if einst else 100_000)
            d = json.loads(self.rfile.read(laenge) or b"{}")
            if not isinstance(d, dict):
                raise ValueError("JSON-Objekt erwartet")
            r = rechte.aus_kopf(self.headers)
            fehler = rechte.pruefe_post(r, url.path, d) or self.post_projekt_pruefen(r, url.path, d)
            if fehler:
                self.verweigert(fehler)
                return
            if r and not r.admin:
                d["wer"] = r.name                  # im Verlauf steht der angemeldete Benutzer, nicht eine Eingabe
            if url.path == "/api/einstellungen/benutzer":
                self.send_json(benutzer_api.aendern(d))
                return
            if url.path == "/api/einstellungen/tunnel":
                self.send_json(benutzer_api.tunnel_setzen(d))
                return
            if url.path == "/api/einstellungen/logo":
                self.send_json(logo_setzen(d))
                return
            if einst:
                antwort = einstellungen_api.post(url.path, d)
                if antwort is None:
                    self.send_error(404)
                else:
                    self.send_json(antwort)
                return
            if url.path == "/api/telegram/senden":
                text = str(d.get("text") or "").strip()[:4000]
                if not text:
                    raise ValueError("leer")
                e = {"art": "text", "text": text}
                if d.get("antwort_auf"):
                    e["antwort_auf"] = int(d["antwort_auf"])
                telegram_eingabe(d.get("bot"), e)
            elif url.path == "/api/entscheidung":
                entscheidung_senden(d)
            elif url.path == "/api/rollout":
                self.send_json(rollout_api.befehl(d))     # Antwort der CLI unverändert (ok/fehler)
                return
            elif url.path == "/api/extra":
                self.send_json(extra_api.setzen(str(d.get("wert") or "")))
                return
            elif url.path == "/api/budget":
                budget_setzen(d.get("usd"))
            elif url.path == "/api/steuerung":
                steuern(d.get("aktion"), d.get("projekt") or None)
            elif url.path == "/api/aktualisieren":
                self.send_json({"ok": True, **aktualisieren(str(d.get("kachel") or ""))})
                return
            elif url.path == "/api/layout":
                ok = lambda l: [str(x)[:40] for x in (l or [])][:60]
                LAYOUT.write_text(json.dumps({"reihenfolge": ok(d.get("reihenfolge")), "aus": ok(d.get("aus"))}))
            elif url.path == "/api/telegram/knopf":
                telegram_eingabe(d.get("bot"), {"art": "knopf", "bezug": int(d["bezug"]), "data": str(d["data"])[:64],
                                                "label": str(d.get("label") or "")[:100]})
            else:
                self.send_error(404)
                return
            self.send_json({"ok": True})
        except Exception as e:
            self.send_json({"ok": False, "fehler": str(e)[:200]})

    @staticmethod
    def post_projekt_pruefen(r, pfad, d):
        """Projektbezogene Prüfungen, für die Daten dieses Servers nötig sind (Rest: rechte.pruefe_post)."""
        if r is None or r.admin:
            return None
        if pfad in ("/api/telegram/senden", "/api/telegram/knopf"):
            return None if d.get("bot") in rechte.telegram_bots(r, telegram_bots()) else rechte.KEIN_PROJEKT
        if pfad == "/api/einstellungen/projekt":
            stem = str(d.get("projekt") or "")
            if not re.fullmatch(r"[A-Za-z0-9._-]{1,80}", stem):
                return rechte.KEIN_PROJEKT
            try:
                name = (einstellungen_api._yaml_lesen(einstellungen_api.rechner_dir() / "projekte" / f"{stem}.yaml")
                        .get("project") or stem)
            except Exception:
                name = stem
            return None if r.projekt_ok(name) else rechte.KEIN_PROJEKT
        return None

    def konsole(self, pfad, anfang=200_000):
        """Live-Konsole eines lokal gestarteten Projekts: Zeilen als SSE (ANSI-Farben entfernt). Legt ein Neustart die
        Datei neu an, kommt {"neu": true} und es geht von vorn los."""
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        ansi = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07]*\x07|\r")
        off, rest, letzter_ping, ino = None, b"", time.time(), None
        try:
            while True:
                try:
                    st = pfad.stat()
                except OSError:
                    st = None
                zeilen, neu = [], False
                if st:
                    if off is None or st.st_ino != ino or st.st_size < off:
                        neu = off is not None
                        off, rest, ino = max(0, st.st_size - anfang) if off is None else 0, b"", st.st_ino
                    if st.st_size > off:
                        with open(pfad, "rb") as fh:
                            fh.seek(off)
                            gelesen = fh.read(min(st.st_size - off, 2_000_000))
                        off += len(gelesen)
                        teile = (rest + gelesen).split(b"\n")
                        rest = teile.pop()
                        zeilen = [ansi.sub("", t.decode(errors="replace"))[:4000] for t in teile]
                if neu:
                    self.wfile.write(b'data: {"neu": true}\n\n')
                if zeilen:
                    for i in range(0, len(zeilen), 300):
                        self.wfile.write(f"data: {json.dumps({'zeilen': zeilen[i:i + 300]}, ensure_ascii=False)}\n\n".encode())
                if neu or zeilen:
                    self.wfile.flush()
                elif time.time() - letzter_ping > 15:
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
                    letzter_ping = time.time()
                time.sleep(0.5)
        except (BrokenPipeError, ConnectionResetError, OSError):
            return

    def stream(self, files_fn, parse):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        offsets, partial = {}, {}
        last_ping = time.time()
        try:
            while True:
                events = []
                for f, agent in files_fn():
                    try:
                        size = f.stat().st_size
                    except OSError:
                        continue
                    off = offsets.get(f, 0)
                    if size <= off:
                        continue
                    with open(f, "rb") as fh:
                        fh.seek(off)
                        chunk = fh.read(size - off)
                    offsets[f] = size
                    data = partial.pop(f, b"") + chunk
                    lines = data.split(b"\n")
                    if lines[-1]:
                        partial[f] = lines[-1]
                    for line in lines[:-1]:
                        events.extend(parse(line, agent))
                if events:
                    if any(e.get("ts") for e in events) and all(e.get("ts") for e in events):
                        events.sort(key=lambda e: e["ts"])
                    events = merge_raw(events)
                    # große Logs in Häppchen senden
                    for i in range(0, len(events), 200):
                        msg = json.dumps(events[i:i + 200], ensure_ascii=False)
                        self.wfile.write(f"data: {msg}\n\n".encode())
                    self.wfile.flush()
                elif time.time() - last_ping > 15:
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
                    last_ping = time.time()
                time.sleep(0.5)
        except (BrokenPipeError, ConnectionResetError):
            pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8787)
    ap.add_argument("--host", default="127.0.0.1")
    a = ap.parse_args()
    threading.Thread(target=ado_board_schleife, daemon=True).start()
    threading.Thread(target=extra_schleife, daemon=True).start()
    srv = ThreadingHTTPServer((a.host, a.port), Handler)
    srv.daemon_threads = True
    print(f"Autonomic Agent Overview läuft auf http://localhost:{a.port}", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
