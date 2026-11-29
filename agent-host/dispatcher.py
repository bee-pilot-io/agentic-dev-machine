#!/usr/bin/env python3
"""Dispatcher des Agent-Hosts (flow/08-lokaler-betrieb.md).

Fragt die Boards ab und führt Jobs **parallel in Plätzen** aus, jeder in einer eigenen Arbeitskopie (git worktree):
  claude: PLAN / UMSETZUNG / NACHARBEIT   codex: REVIEW   ci: CI (Prüfskript des Repos)
Ausrollen (Aufträge per Telegram) läuft exklusiv. Abo-Limits: Meldung per Telegram, automatische Fortsetzung,
sobald eine kleine Testanfrage wieder durchgeht.
Modus "observe": meldet nur, was er tun würde. Modus "live": führt aus.
"""
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import hostlib
import analyse
import sitzung
from i18n import N_, tr
import time
import traceback
from collections import defaultdict
from contextlib import ExitStack, contextmanager
from datetime import datetime, timedelta
from pathlib import Path

import release
import prozess
import rollout_motor
from hostlib import (kurz_fuer_handy, parse_fragen, fragen_nachricht,
                     HOME, ORG, ORG_URL, ado_projekt, kennzeichnungs_regel, LOG_DIR, REGELWERK_DIR, HOST_DIR, AKTUELLES_PROJEKT, projekt_kontext, notify_bot_name,
                     Ado, tracker_client, q, esc, md_to_html, has_tag, html_to_text, item_link, item_ref, linked_pr_ids, load_config,
                     locked_json, log, notify, pr_link, read_json, send_album, tags_of, usage, Telegram,
                     api_key, claude_env, api_kosten_heute, api_tagesbudget, api_kosten_buchen, api_kosten_aus_ausgabe)

PRIO = {"VORAB": 1, "CI": 1, "REVIEW": 1, "NACHARBEIT": 2, "PLAN_RESUME": 3, "PLANCHECK": 3, "UMSETZUNG": 3, "PLAN_EXPEDITE": 4, "PLAN": 5, "LERNEN": 3, "LOTSE": 2, "NACHTCI": 6, "KETTE": 4, "KONFLIKT": 1, "ANALYSE": 4, "SITZUNG": 2}
# Deutsch (Prompts, Kommentare, Log); in Telegram-Texten tr(PHASE_LABEL[phase])
PHASE_LABEL = {"VORAB": N_("Vorab-Review"), "ANALYSE": N_("Analyse"), "PLAN": N_("Planung"), "PLANCHECK": N_("Plan-Prüfung"), "UMSETZUNG": N_("Umsetzung"),
               "NACHARBEIT": N_("Nacharbeit"), "CI": "CI", "REVIEW": "Review", "LERNEN": N_("Erkenntnisse"),
               "PROZESS": N_("Prozess-Lernen"), "RUECKSCHAU": N_("Rückschau"), "LOTSE": N_("Ticket-Lotse"),
               "NACHTCI": N_("Nacht-CI"), "KETTE": N_("Ketten-Analyse"), "KONFLIKT": N_("Doku-Konflikt"),
               "SITZUNG": N_("Sitzung")}
KIND = {"VORAB": "codex", "ANALYSE": "claude", "PLAN": "claude", "UMSETZUNG": "claude", "NACHARBEIT": "claude", "REVIEW": "codex", "PLANCHECK": "codex",
        "LERNEN": "codex", "CI": "ci", "LOTSE": "claude", "NACHTCI": "ci", "KETTE": "claude", "KONFLIKT": "git", "SITZUNG": "claude"}
KIND_LABEL = {"claude": "Claude", "codex": "ChatGPT (Codex)", "api": N_("Claude-API (Fallback)")}
OUTCOMES = ("NO_WORK", "PLANNED", "WAITING_FOR_HUMAN", "BLOCKED", "HANDED_OVER")
LIMIT_RE = re.compile(r"usage limit|limit reached|rate.?limit|quota|too many requests|5-hour limit|weekly limit|"
                      r"out of (extra )?usage|hit your limit", re.I)
API_STOP_RE = re.compile(r"credit balance|insufficient.?(credit|funds|quota)|billing|invalid.?api.?key|"
                         r"authentication.?error|rate.?limit|overloaded", re.I)
WORKTREES = HOME / "work" / ".worktrees"
ARTEFAKTE = HOME / "artefakte"
BILD_ENDUNGEN = (".png", ".jpg", ".jpeg", ".webp")

ado = tracker_client()
running = {}                      # item_key -> {"job", "kind", "started", "model", "log"}
running_lock = threading.Lock()
wake = threading.Event()


# Jobs laufen als eigene Prozesse (dispatcher.py --job <datei>). Der Dispatcher kann dadurch neuen Code sofort laden,
# ohne auf laufende Jobs zu warten; nach dem Neuladen (oder einem Neustart) übernimmt er sie wieder. Vorher wartete
# jedes Ausrollen bis zu 2 h auf den längsten Job und drosselte in der Zeit den Flow (2026-11-23).
# Sperren deshalb über Dateien (fcntl) statt threading.Lock – sie gelten auch zwischen Prozessen.
class _DateiSperre:
    def __init__(self, schluessel):
        import hashlib
        self.pfad = hostlib_state_dir() / "sperren" / (hashlib.sha1(schluessel.encode()).hexdigest()[:16] + ".lock")
        self._fds = []

    def acquire(self):
        import fcntl
        self.pfad.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.pfad, os.O_RDWR | os.O_CREAT, 0o644)
        fcntl.flock(fd, fcntl.LOCK_EX)
        self._fds.append(fd)

    def release(self):
        import fcntl
        fd = self._fds.pop()
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self, *a):
        self.release()


class _Sperren:
    def __getitem__(self, schluessel):
        return _DateiSperre(str(schluessel))


def hostlib_state_dir():
    import hostlib
    return hostlib.STATE_DIR


REPO_LOCKS = _Sperren()
IM_JOB_PROZESS = False            # True im Kindprozess eines Jobs
JOB_SCHLUESSEL = None             # run_key des Jobs im Kindprozess


# ================================================================ Hilfen

def node_env(extra=None):
    env = dict(os.environ)
    dn = HOME / ".dotnet"
    if dn.is_dir() and str(dn) not in env.get("PATH", ""):
        env.update(DOTNET_ROOT=str(dn), DOTNET_CLI_TELEMETRY_OPTOUT="1", PATH=f"{dn}:{dn}/tools:{env.get('PATH', '')}")
    # MSBuild-Knoten mit nodeReuse ueberleben den Job und sammelten sich (25.11.: 94 Stueck, 12 GB RAM+Swap -> CI exit 137)
    env.update(MSBUILDDISABLENODEREUSE="1", DOTNET_CLI_USE_MSBUILD_SERVER="0")
    env.update(extra or {})
    return claude_env(env)              # nie einen API-Schlüssel vererben – den setzt nur der API-Fallback gezielt


STILL_MIN = {"VORAB": 15, "PLAN": 25, "UMSETZUNG": 25, "NACHARBEIT": 25, "CI": 35, "REVIEW": 15, "PLANCHECK": 15, "LERNEN": 15}
JOB_CTX = threading.local()


def agenten_python_umgebung(env, lauf):
    """Ergänzt bei fehlendem Python-Aufruf einen Verweis auf Python 3."""
    env = os.environ if env is None else env
    suchpfad = env.get("PATH", os.defpath)
    if shutil.which("python", path=suchpfad):
        return env
    python3 = shutil.which("python3", path=suchpfad)
    if not python3:
        return env
    verzeichnis = lauf.enter_context(tempfile.TemporaryDirectory(prefix="agent-python-"))
    (Path(verzeichnis) / "python").symlink_to(Path(python3).resolve())
    return dict(env, PATH=os.pathsep.join(filter(None, (suchpfad, verzeichnis))))


def run_logged(cmd, cwd, logfile, timeout_s, env=None, input_text=None):
    """Startet einen Prozess, schreibt stdout/stderr ins Log, beachtet Zeitlimit, /stopp und den Wächter
    (kein neuer Protokolleintrag seit STILL_MIN Minuten → Abbruch mit reason="stalled")."""
    phase = getattr(JOB_CTX, "phase", None)
    still_s = load_config().get("waechter_min", {}).get(phase, STILL_MIN.get(phase, 25)) * 60
    logfile.parent.mkdir(parents=True, exist_ok=True)
    with ExitStack() as lauf, open(logfile, "ab") as out:
        if cmd[0] in ("claude", "codex"):
            env = agenten_python_umgebung(env, lauf)
        out.write(f"\n===== {datetime.now():%H:%M:%S} $ {' '.join(map(str, cmd))[:300]}\n".encode())
        out.flush()
        proc = subprocess.Popen(cmd, cwd=cwd, stdout=out, stderr=subprocess.STDOUT, env=env,
                                stdin=subprocess.PIPE if input_text else subprocess.DEVNULL, start_new_session=True)
        if input_text:
            proc.stdin.write(input_text.encode())
            proc.stdin.close()
        start, reason = time.time(), None
        pruef = {"groesse": 0, "zeit": 0.0}
        while proc.poll() is None:
            time.sleep(3)
            if cmd[0] == "claude" and time.time() - pruef["zeit"] > 10:
                pruef["zeit"] = time.time()
                v = extra_im_log(logfile, pruef)
                if v:
                    # Extra-Credits für ein nicht freigegebenes Limit: beenden; die Zeile im Log löst danach die
                    # normale Limit-Behandlung aus (Zwischenstand sichern, warten bis zum Reset des Fensters)
                    os.killpg(proc.pid, signal.SIGTERM)
                    try:
                        proc.wait(20)
                    except subprocess.TimeoutExpired:
                        os.killpg(proc.pid, signal.SIGKILL)
                    out.write(f"\n===== {datetime.now():%H:%M:%S} Abbruch: {extra_abbruch_text(*v)}\n".encode())
                    out.flush()
                    journal("extra_gesperrt", fenster=v[0], einstellung=extra_fuer(), log=str(logfile))
                    break
            if time.time() - start > timeout_s:
                reason = "timeout"
            elif read_json("control").get("stop_requested"):
                reason = "stopped"
            elif time.time() - max(start, logfile.stat().st_mtime) > still_s:
                reason = "stalled"
            if reason:
                os.killpg(proc.pid, signal.SIGTERM)
                try:
                    proc.wait(20)
                except subprocess.TimeoutExpired:
                    os.killpg(proc.pid, signal.SIGKILL)
                break
        return proc.returncode, reason


def extra_im_log(logfile, pruef):
    """Neue rate_limit_event-Zeilen seit der letzten Prüfung lesen (höchstens 256 KB) → extra_verstoss oder None."""
    try:
        groesse = logfile.stat().st_size
    except OSError:
        return None
    if groesse <= pruef["groesse"]:
        return None
    with open(logfile, "rb") as f:
        f.seek(max(pruef["groesse"], groesse - 262144))
        neu = f.read(groesse - f.tell()).decode(errors="replace")
    pruef["groesse"] = groesse
    if '"rate_limit_event"' not in neu:
        return None
    cfg = load_config()
    for z in reversed(neu.splitlines()):
        if '"type":"rate_limit_event"' in z:
            return extra_verstoss(z, cfg)
    return None


GIT_ENV = {"GIT_HTTP_LOW_SPEED_LIMIT": "1000", "GIT_HTTP_LOW_SPEED_TIME": "60", "GIT_TERMINAL_PROMPT": "0"}


def git(path, *args, check=True, timeout=600):
    """Git mit Zeitlimit: hängende Verbindungen (< 1 KB/s über 60 s) brechen ab, statt den Dispatcher zu blockieren."""
    try:
        res = subprocess.run(["git", "--no-pager", "-C", str(path), *args], capture_output=True, text=True,
                             timeout=timeout, env=node_env(GIT_ENV))
    except subprocess.TimeoutExpired:
        journal("git_timeout", befehl=" ".join(args[:3]), pfad=str(path))
        raise RuntimeError(f"git {' '.join(args[:3])} nach {timeout} s abgebrochen")
    if check and res.returncode != 0:
        journal("git_fehler", befehl=" ".join(args[:4]), code=res.returncode, meldung=res.stderr.strip()[-400:])
        raise RuntimeError(f"git {' '.join(args[:4])} → {res.returncode}: {res.stderr.strip()[-300:]}")
    return res


def journal(ereignis, **daten):
    """Dauerhaftes Job-Journal (JSON Lines, ein Eintrag je Ereignis) – Grundlage für Auswertung und Wissen."""
    try:
        d = HOME / "agent-host" / "journal"
        d.mkdir(parents=True, exist_ok=True)
        rec = {"zeit": datetime.now().isoformat(timespec="seconds"), "ereignis": ereignis, **daten}
        with open(d / f"{datetime.now():%Y-%m}.jsonl", "a") as f:
            f.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
    except Exception as e:
        log(f"Journal: {e!r}")


def auftrag_prozess_laeuft(verzeichnis):
    """Läuft noch ein Prozess mit diesem Arbeitsverzeichnis (z. B. ein Ausroll-Skript, das einen Neustart überlebt hat)?"""
    ziel = str(Path(verzeichnis).resolve())
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            cwd = os.readlink(f"/proc/{pid}/cwd")
        except OSError:
            continue
        if cwd == ziel or cwd.startswith(ziel + os.sep):
            return True
    return False


@contextmanager
def worktree(p, ref, name, branch=None):
    """Eigene Arbeitskopie je Job. ref z. B. origin/main; branch: lokalen Branch darauf anlegen (Nacharbeit)."""
    base = Path(os.path.expanduser(p["path"]))
    wt = WORKTREES / f"{p['project']}-{name}-{datetime.now():%m%d%H%M%S}"
    with REPO_LOCKS[str(base)]:
        git(base, "fetch", "-q", "--prune", "--tags", "origin")
        # Die Haupt-Arbeitskopie hält nie einen Branch fest (sonst scheitert "worktree add -B" für diesen Branch)
        git(base, "checkout", "-q", "-f", "--detach", check=False)
        git(base, "worktree", "prune", check=False)
        git(base, "config", "submodule..agent-rules.ignore", "all")
        WORKTREES.mkdir(parents=True, exist_ok=True)
        if branch:
            git(base, "worktree", "add", "-f", "-B", branch, str(wt), ref)
        else:
            git(base, "worktree", "add", "-f", "--detach", str(wt), ref)
    if IM_JOB_PROZESS:
        info_schreiben(JOB_SCHLUESSEL, worktrees=(info_lesen(JOB_SCHLUESSEL).get("worktrees") or []) + [str(wt)])
    git(wt, "submodule", "update", "--init", "--remote", ".agent-rules", check=False)
    regelwerk_einsetzen(p, wt)
    try:
        erkenntnisse_einsetzen(base, wt)
    except Exception as e:                # Lehren sind Hilfe, kein Grund für einen Jobabbruch
        log(f"Erkenntnisse einsetzen: {e!r}")
    try:
        yield wt
    finally:
        reste_beenden(wt)
        with REPO_LOCKS[str(base)]:
            git(base, "worktree", "remove", "--force", str(wt), check=False)
            remove_tree(wt)
            git(base, "worktree", "prune", check=False)


def reste_beenden(wt, warten_s=5):
    """Prozesse beenden, die nach dem Job noch aus der Arbeitskopie laufen (Arbeitsverzeichnis oder Programm darin),
    z. B. eine vom Agenten gestartete Aspire-Instanz. Sonst hält sie Ports wie 20000 fest und jede spätere CI wird rot.
    Gibt die Zahl der angesprochenen Prozesse zurück."""
    pfad = str(Path(wt).resolve()) + os.sep
    treffer = []
    for d in Path("/proc").iterdir():
        if not d.name.isdigit() or int(d.name) == os.getpid():
            continue
        for link in ("cwd", "exe"):
            try:
                if (os.readlink(d / link) + os.sep).startswith(pfad):
                    treffer.append(int(d.name))
                    break
            except OSError:
                pass

    def senden(pids, sig):
        ok = []
        for pid in pids:
            try:
                os.kill(pid, sig)
                ok.append(pid)
            except (ProcessLookupError, PermissionError):
                pass
        return ok

    def lebt(pid):                    # Zombies zählen als beendet
        try:
            return Path(f"/proc/{pid}/stat").read_text().split(") ", 1)[1][0] != "Z"
        except (OSError, IndexError):
            return False

    offen = senden(treffer, signal.SIGTERM)
    ende = time.time() + warten_s
    while time.time() < ende and any(lebt(pid) for pid in offen):
        time.sleep(0.2)
    senden([pid for pid in offen if lebt(pid)], signal.SIGKILL)
    if offen:
        log(f"Aufräumen {Path(wt).name}: {len(offen)} Restprozess(e) beendet")
    return len(offen)


def port_belegt(port, host="127.0.0.1"):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex((host, port)) == 0


def remove_tree(path):
    """Löscht auch schreibgeschützte Dateien (z. B. aus .terraform oder Paket-Caches)."""
    if not Path(path).exists():
        return
    subprocess.run(["chmod", "-R", "u+rwX", str(path)], capture_output=True)
    shutil.rmtree(path, ignore_errors=True)
    if Path(path).exists():
        # Reste, die Docker-Container als root angelegt haben: über einen Container löschen (Agent ist in der Docker-Gruppe)
        p = Path(path).resolve()
        subprocess.run(["docker", "run", "--rm", "-v", f"{p.parent}:/aufraeumen", "alpine:3.20", "rm", "-rf", f"/aufraeumen/{p.name}"],
                       capture_output=True, timeout=300)
    if Path(path).exists():
        journal("aufraeumen_fehlgeschlagen", pfad=str(path))


GESCHUETZT = {"flow/00-grundsaetze.md"}


def _stand(d):
    f = Path(d) / ".stand"
    return f.read_text().strip() if f.exists() else "unbekannt"


def regelwerk_einsetzen(p, wt):
    """Regel 10: wirksames Regelwerk = zentral (Kanal des Rechners) + Rechner-Regeln; geschützte Grundsätze nur ergänzbar.
    Ohne installiertes zentrales Regelwerk bleibt das Submodul des Produkt-Repos (Übergang)."""
    ziel = Path(wt) / ".agent-rules"
    if p.get("regelwerk", "zentral") != "zentral" or not (REGELWERK_DIR / "flow").is_dir():
        return
    for f in ziel.iterdir() if ziel.exists() else []:
        if f.name == ".git":
            continue
        shutil.rmtree(f) if f.is_dir() and not f.is_symlink() else f.unlink()
    ziel.mkdir(exist_ok=True)
    shutil.copytree(REGELWERK_DIR, ziel, dirs_exist_ok=True, ignore=shutil.ignore_patterns(".git", ".stand"))
    hr = HOST_DIR / "regeln"
    ergaenzt = []
    if hr.is_dir():
        for f in hr.rglob("*"):
            if f.is_file() and f.name != ".stand":
                rel = f.relative_to(hr).as_posix()
                if rel == "README.md":
                    continue  # Beschreibung der Rechner-Regeln, kein Teil des Regelwerks
                if rel in GESCHUETZT:
                    journal("regel_geschuetzt", datei=rel)  # Grundsätze nicht ersetzbar – nur *.ergaenzung.md
                    continue
                (ziel / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(f, ziel / rel)
                ergaenzt.append(rel)
    (ziel / "STAND.md").write_text(
        f"# Wirksamer Regelstand\n\n- Zentral (agentic-flow): `{_stand(REGELWERK_DIR)}`\n"
        f"- Rechner-Regeln: `{_stand(hr) if hr.is_dir() else 'keine'}`"
        + (f" ({', '.join(ergaenzt)})" if ergaenzt else "") + "\n")


# Lehren wirken sofort: Der Lern-Job schreibt auf den Branch agenten/erkenntnisse, gemerged wird erst nach Freigabe
# durch einen Menschen. Bis dahin sahen neue Planungen (Arbeitskopie von main) die neuen Lehren nicht, und dieselben
# Fehler kamen in Runde 1 wieder (2026-11-23: 1 von 11 Erstprüfungen bestanden). Deshalb legt der Dispatcher den
# neuesten Stand außerhalb von Git in .agent-rules/ ab (dort wird nie committet).
ERKENNTNISSE_DATEI = "docs/agenten/erkenntnisse.md"
ERKENNTNISSE_AKTUELL = "erkenntnisse-aktuell.md"


def erkenntnis_quelle(base):
    """(ref, blob) des neuesten Stands der Erkenntnisse: Branch agenten/erkenntnisse, sonst main; (None, None) ohne."""
    for ref in ("origin/agenten/erkenntnisse", "origin/main"):
        r = git(base, "rev-parse", "-q", "--verify", f"{ref}:{ERKENNTNISSE_DATEI}", check=False)
        if r.returncode == 0 and r.stdout.strip():
            return ref, r.stdout.strip()
    return None, None


def erkenntnisse_einsetzen(base, wt):
    ref, blob = erkenntnis_quelle(base)
    if not ref:
        return None
    text = git(base, "show", f"{ref}:{ERKENNTNISSE_DATEI}").stdout
    ziel = Path(wt) / ".agent-rules"
    ziel.mkdir(exist_ok=True)
    (ziel / ERKENNTNISSE_AKTUELL).write_text(
        f"<!-- Neuester Stand der Erkenntnisse ({ref}, {blob[:10]}), vom Dispatcher eingesetzt – auch Lehren, die noch "
        f"nicht auf main sind. Nicht committen. -->\n\n" + text)
    return blob


ERKENNTNISSE_HINWEIS = """
## Neueste Erkenntnisse (Hinweis des Dispatchers, Regel 11)
`.agent-rules/erkenntnisse-aktuell.md` ist der **neueste** Stand von `docs/agenten/erkenntnisse.md`, einschließlich
Lehren, die noch nicht auf `main` gemerged sind. Lies diese Datei statt der Fassung im Repo. Die Lehren sind **Hinweise**:
Berücksichtige sie, wo sie deine Änderung betreffen; sie erweitern nicht den Umfang der Story.
Ändere `docs/agenten/erkenntnisse.md` nie selbst.
"""


def fill(text, p):
    """Platzhalter der zentralen Prompts mit den Werten des Projekts füllen."""
    konto = p.get("agent_konto") or {}
    # Werte nie None: auf Linear-Maschinen gibt es keine ADO-Organisation (27.11.: Planung scheiterte an replace(None))
    werte = {"$PROJECT": ado_projekt(p["project"]), "$TEAM": p.get("team") or p.get("linear_team") or f"{p['project']} Team",
             "$ORG": p.get("org") or ORG or "", "$AGENT_KONTO": konto.get("email") or "das Agent-Konto",
             "$AGENT_NAME": konto.get("name") or "Agent"}
    for k, v in werte.items():
        text = text.replace(k, str(v))
    return text + kennzeichnungs_regel() + tracker_hinweis(p) + figma_hinweis() + SCHREIBREGELN + sprach_hinweis()


FIGMA_TOKEN = Path.home() / ".config/figma/token"


def figma_hinweis():
    """Figma-Screens für Plan, Umsetzung und Review: Werkzeug `figma` (nur Lesen), Token in ~/.config/figma/token."""
    if FIGMA_TOKEN.is_file() and FIGMA_TOKEN.stat().st_size > 0:
        return ("\n\n## Figma\nVerweist das Ticket (Beschreibung, Akzeptanzkriterien, Kommentare, Anhänge) auf Figma "
                "(`figma.com/design/…`, `/file/…`, `/proto/…`), lies die Screens selbst – nur lesend:\n"
                "- `figma seiten <link>` – Seiten und Frames der Datei\n"
                "- `figma info <link>` – Aufbau: Ebenen, Größen, Auto-Layout, Abstände, Farben, Texte, Schriften\n"
                "- `figma stile <link>` – Farben, Schriften, Radien, Komponenten gesammelt (für Theme/Tokens)\n"
                "- `figma bild <link>` – Frame als PNG; ansehen mit dem Read-Werkzeug. Bilder nie ins Repo.\n"
                "Maße, Abstände, Farben und Texte kommen aus `info`/`stile`, nicht aus dem Bild geschätzt. Weicht die "
                "Umsetzung bewusst von Figma ab, begründe es im PR.\n")
    return ("\n\n## Figma\nAuf dieser Maschine ist kein Figma-Zugang eingerichtet. Braucht das Ticket Screens aus Figma, "
            "stelle dazu eine Frage (Zugang: Dashboard → Einstellungen → Zugänge → Figma) statt zu raten.\n")


# Kurzfassung von Regel 12 (Schreibregeln) für jeden Prompt, dessen Ergebnis Menschen lesen (Telegram, Tickets, PRs).
SCHREIBREGELN = """

## Schreibregeln für Texte an Menschen (Regel 12, Kurzfassung – gilt für Fragen, Kommentare, PR-Texte, Tickets)
- Das Wichtigste zuerst: erste Zeile = was passiert ist bzw. was entschieden werden muss; danach genau **eine**
  nächste Aktion mit zuständiger Rolle, falls ein Mensch gebraucht wird. Details, Belege, Optionen danach.
- Ein Gedanke pro Satz, kurz, aktiv mit Handelndem; Bedingung vor Handlung; kein Fülltext, keine Wiederholung.
- „muss/darf nicht/sollte“ behalten ihre Stärke; Vermutung bleibt Vermutung (Symptom, mögliche Ursache, Handlung
  getrennt); nur Belegtes als geschehen melden; Bezeichner exakt in `Code-Schrift`.
- Begriffe: Ticket, PR, Freigabe, Review, Nacharbeit, CI, Ausrollen, Version – immer dieselben Wörter.
- Fragen: je Frage Titel, Frage in einem Satz, Empfehlung; Folgen je Option in einem Halbsatz; Begründung danach.
- Logs nie vollständig: Fundstelle und höchstens die entscheidenden Zeilen.
Vollständig: `.agent-rules/flow/12-schreibregeln.md`.
"""


LINEAR_HINWEIS = """

## Tracker dieses Projekts: Linear + GitHub (Hinweis des Dispatchers – gilt vor jeder ADO-Angabe oben)
Regelwerk und Auftrag sprechen von Azure DevOps. Für dieses Projekt gilt die Zuordnung:

| Im Text | Hier |
|---|---|
| Work Item `AB#<n>` | Linear-Issue `{team}-<n>` – in Commits, Branch-Namen und PR-Titeln immer `{team}-<n>` |
| State New / Ready for Agent / Planning / Active / In Review / Closed | Linear-Status Backlog / Ready for Agent / Planning / Planned bzw. In Development / In Review bzw. Pull Request / Done |
| Tags | Labels (gleiche Namen, z. B. `needs-human`, `expedite`) |
| Feld Akzeptanzkriterien | Abschnitt `## Akzeptanzkriterien` der Issue-Beschreibung |
| ADO-MCP (Work Items, Kommentare, PRs, Threads) | Kommando `flow` (`flow --help`): `flow item <n>`, `flow kommentar <n> -`, `flow status <n> "<Status>"`, `flow label <n> +a -b`, `flow pr anlegen --branch <b> --titel <t> --text -`, `flow pr <nr>`, `flow pr threads <nr>`, `flow pr antworten <nr> <thread> -` |
| Pull Request in ADO Repos | Pull Request auf GitHub `{repo}` (Branch pushen, dann `flow pr anlegen`) |

Branch-Namen: `feature/{team}-<n>-<kurz>` (Linear ordnet PR und Issue darüber zu). Das ADO-MCP gibt es hier nicht.
Wo die Regeln verlangen, `Custom.Agent` zu setzen (Item übernehmen): `flow status <n> Planning` – das weist das Issue
dem Agenten zu und setzt den Status in einem Schritt.
"""


SPRACH_HINWEIS = """

## Sprache der Texte (Hinweis des Dispatchers – Einstellung dieser Maschine, gilt vor allen Beispielen oben)
Schreibe alle Texte für Menschen auf **{sprache}**: Pläne, Fragen, Kommentare, PR-Titel und -Beschreibungen, neue Tickets,
Akzeptanzkriterien, Commit-Nachrichten, Berichte. Code und Bezeichner bleiben englisch (Grundsatz 13).
Diese Markierungen liest der Dispatcher maschinell – übernimm sie **wörtlich auf Deutsch**, nur der Inhalt dahinter ist
{sprache}: `## ❓ Offene Fragen`, `### F1 – <Titel>`, `**Frage:**`, `**Warum relevant:**`, `**Optionen:**`,
`- **A)** …`, `→ Folge:`, `**Empfehlung des Agenten:**`, `Entwicklungsplan v<n>`, `Modellplan` samt ```modellplan-Block```
(Schlüssel aufgabentyp/umsetzung/begruendung), `VORAB:`-Zeile, `🔗 Ketten-Analyse`, Antworten wie `F1: A` und die
Ergebniswörter (HANDED_OVER, PLANNED, …).
"""


def sprach_hinweis():
    """Sprachvorgabe für Agenten-Prompts (leer bei Deutsch – Regelwerk und Vorlagen sind deutsch)."""
    s = hostlib.sprache()
    return "" if s == "de" else SPRACH_HINWEIS.replace("{sprache}", hostlib.SPRACHEN[s])


def tracker_hinweis(p):
    """Zuordnung ADO-Begriffe → Linear/GitHub für Prompts von Linear-Projekten (sonst leer)."""
    if hostlib.tracker_art() != "linear" and not p.get("linear_team"):
        return ""
    return LINEAR_HINWEIS.replace("{team}", str(p.get("linear_team") or "TEAM")).replace("{repo}", str(p.get("repo") or ""))


def item_key(p, wid):
    return f"{p['project']}#{wid}"


def mem(p, wid):
    return read_json("items").get(item_key(p, wid), {})


def set_mem(p, wid, **kw):
    with locked_json("items") as d:
        d.setdefault(item_key(p, wid), {}).update(kw)


def ci_wartet_seit(p, pr_id, iteration, jetzt=None):
    """Seit wann der PR im Stand `iteration` auf seine CI wartet (erster Blick des Dispatchers; neuer Stand = neue Uhr).
    Grundlage für den Wartezeit-Vorrang in job_schluessel. Einträge älter als 3 Tage werden aufgeräumt."""
    jetzt = time.time() if jetzt is None else jetzt
    key = f"{p['project']}#{pr_id}"
    with locked_json("ci_warten", default={}) as d:
        for k in [k for k, e in d.items() if jetzt - e.get("seit", jetzt) > 3 * 86400]:
            del d[k]
        e = d.get(key)
        if not e or e.get("iteration") != iteration:
            e = d[key] = {"iteration": iteration, "seit": jetzt}
        return e["seit"]


def job_schluessel(j, cfg, jetzt=None):
    """Reihenfolge der Jobs. Vor allem anderen gleicher Priorität: Jobs, die länger als ci_warte_vorrang_min warten
    (älteste zuerst) – sonst verhungern normale PRs hinter fast_fertig/expedite/Engpass (2026-11-23: zwei PRs
    über 2 h ohne einen einzigen CI-Lauf). Danach wie bisher: fast fertig, expedite, Engpass."""
    jetzt = time.time() if jetzt is None else jetzt
    seit = j.get("wartet_seit")
    lang = 1 if seit is not None and jetzt - seit >= cfg.get("ci_warte_vorrang_min", 45) * 60 else 0
    return (j["prio"], -lang, seit if lang else 0, -j.get("fast_fertig", 0), -j.get("expedite", 0), -j.get("engpass", 0))


def status_update(**kw):
    with locked_json("status") as s:
        s.update(kw)


def push_recent(text):
    with locked_json("status") as s:
        s.setdefault("recent", []).insert(0, f"{datetime.now():%d.%m. %H:%M} {text}")
        s["recent"] = s["recent"][:30]


def is_host_owned(item):
    return (item["fields"].get("Custom.Agent") or "").startswith(("dev-agent/host-", "review-agent/host-"))


def title(item):
    return item["fields"]["System.Title"]


# ================================================================ Abo-Limits

def parse_reset(text):
    """Versucht, die Freigabezeit aus der Fehlermeldung zu lesen; sonst None."""
    m = re.search(r"\|(\d{10})\b", text)
    if m:
        return float(m.group(1))
    m = re.search(r"(?:try again|retry|resets?)\s+in\s+(\d+)\s*(min|minute|hour|stunde|h)\w*", text, re.I)
    if m:
        n = int(m.group(1))
        return time.time() + n * (3600 if m.group(2).lower().startswith(("h", "s")) else 60)
    # Wochenlimit Codex: „try again at Nov 27th, 2026 11:56 PM“ – mit Datum, sonst hielte die Uhrzeit-Regel unten
    # nichts davon und es würde alle 15 Min. umsonst geprobt
    m = re.search(r"(?:try again|retry|resets?)\s+(?:at|on)\s+([A-Z][a-z]{2})[a-z]*\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4}),?"
                  r"\s+(?:at\s+)?(\d{1,2}):(\d{2})\s*(am|pm)?", text, re.I)
    if m:
        mon = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
        if m.group(1).lower() in mon:
            h, ap = int(m.group(4)), (m.group(6) or "").lower()
            h = h + 12 if ap == "pm" and h < 12 else (0 if ap == "am" and h == 12 else h)
            try:
                return datetime(int(m.group(3)), mon.index(m.group(1).lower()) + 1, int(m.group(2)), h % 24,
                                int(m.group(5))).timestamp()
            except ValueError:
                pass
    # „resets at 5pm“, „try again at 10:04 PM“ (Codex), „wieder verfügbar um 22:04“
    m = re.search(r"(?:resets?|try again|retry|verfügbar)\s+(?:at|um)\s+(\d{1,2})(?::(\d{2}))?\s*(am|pm)?", text, re.I) \
        or re.search(r"resets?\s+(\d{1,2})(?::(\d{2}))?\s*(am|pm)?", text, re.I)
    if m:
        h, mi, ap = int(m.group(1)), int(m.group(2) or 0), (m.group(3) or "").lower()
        if ap == "pm" and h < 12:
            h += 12
        if ap == "am" and h == 12:
            h = 0
        t = datetime.now().replace(hour=h % 24, minute=mi, second=0, microsecond=0)
        if t <= datetime.now():
            t += timedelta(days=1)
        return t.timestamp()
    return None


def limit_hit(kind, text, cfg):
    reset = parse_reset(text)
    until = max(reset or time.time() + cfg.get("limit_pause_min", 30) * 60, time.time() + 5 * 60)
    first = False
    with locked_json("limits") as lim:
        if not lim.get(kind):
            first = True
            lim[kind] = {"since": time.time(), "until": until, "reset_bekannt": bool(reset)}
        else:
            lim[kind]["until"] = max(lim[kind]["until"], until)
    if first:
        when = datetime.fromtimestamp(until).strftime("%H:%M")
        if kind == "api":
            other = (tr("Die Abo-Jobs im Limit warten jetzt, bis das Abo wieder geht.") + "\n"
                     + tr("Grund: <code>{grund}</code>", grund=esc(text.strip()[-300:])))
        elif kind == "codex" and not api_moeglich(cfg) and codex_ersatz_aktiv(cfg) and not is_limited("claude"):
            m = "/".join(ersatz_wahl(cfg, "REVIEW"))
            other = tr("<b>Ersatz:</b> Reviews, Plan-Prüfungen und Lern-Jobs übernimmt bis dahin Claude über das Abo "
                       "(Review mit {modell}, ohne Zusatzkosten).", modell=m)
        elif api_moeglich(cfg):
            other = ((tr("Auch die Extra-Credits sind erschöpft.") + " " if kind == "claude" else "") +
                     tr("<b>Fallback:</b> Diese Jobs laufen ab jetzt über den Claude-API-Key weiter (Modell je Aufgabe "
                        "kostenbewusst, Tagesbudget ${budget}, heute ${heute}). "
                        "Sobald das Abo wieder geht, arbeite ich wieder mit dem Abo.",
                        budget=f"{api_tagesbudget(cfg):.0f}", heute=f"{api_kosten_heute():.2f}"))
        else:
            other = (tr("Reviews laufen weiter.") if kind == "claude" else tr("Planung und Umsetzung laufen weiter.")) + \
                (" " + api_grund(cfg, None) if (cfg.get("api_fallback") or {}).get("aktiv", True) else "")
        notify(tr("⏳ <b>{art}-Limit erreicht.</b>", art=tr(KIND_LABEL[kind])) + "\n"
               + (tr("Freigabe laut Anbieter um {zeit}.", zeit=when) if reset else tr("Nächster Versuch um {zeit}.", zeit=when))
               + f" {other}\n" + tr("Ich mache automatisch weiter, sobald es wieder geht, und melde mich dann."))
        push_recent(f"⏳ {KIND_LABEL[kind]}-Limit erreicht")
        log(f"Limit {kind} bis {when}")


def is_limited(kind):
    return bool(read_json("limits").get(kind))


# ================================================================ API-Fallback

# Kosteneffiziente Modellwahl für API-Läufe (Preise je 1 Mio. Tokens Ein-/Ausgabe: Opus $4/$20, Sonnet $2/$10,
# Haiku $0,10/$0,50). Grundsatz: so günstig wie möglich, so stark wie nötig. Übersteuerbar in host.yaml unter
# api_fallback.modelle (z. B. REVIEW: "opus/high").
API_MODELLE = {
    "PLAN": "opus/medium",              # Plan prägt alles Weitere – starkes Modell, aber nicht „high“
    "UMSETZUNG": "sonnet/medium",       # Standard; Opus nur, wenn Plan, Tag oder Eskalation es verlangt
    "UMSETZUNG_OPUS": "opus/medium",
    "UMSETZUNG_KLEIN": "sonnet/low",    # small-fix, test
    "UMSETZUNG_MINI": "haiku/low",      # docs, config
    "NACHARBEIT": "sonnet/medium",
    "NACHARBEIT_OPUS": "opus/medium",
    "REVIEW": "opus/medium",            # Merge-Gate: Prüfer mindestens so stark wie der Entwickler
    "REVIEW_KLEIN": "sonnet/medium",    # kleine Aufgabe, von Sonnet/Haiku entwickelt
    "PLANCHECK": "sonnet/low",
    "LERNEN": "haiku/low",              # Vorschlag, den ohnehin ein Review und ein Mensch sehen
    "RUECKSCHAU": "sonnet/low",
    "PROZESS": "sonnet/medium",         # Patch am Agent-Host mit Tests
}
MINI_TYPEN = ("docs", "config")


def api_grund(cfg, sprache="de"):
    """Warum der API-Fallback gerade nicht greift (leer, wenn er greift). sprache=None: Sprache der Maschine (Telegram);
    Standard Deutsch (Dashboard, Journal)."""
    a = cfg.get("api_fallback") or {}
    if not a.get("aktiv", True):
        return tr("API-Fallback ist ausgeschaltet.", sprache=sprache)
    if not api_key(cfg):
        return tr("Kein API-Fallback: Schlüsseldatei fehlt (api_fallback.key_datei).", sprache=sprache)
    if is_limited("api"):
        return tr("API-Fallback pausiert (Fehler oder Limit der API).", sprache=sprache)
    if api_kosten_heute() >= api_tagesbudget(cfg):
        return tr("API-Tagesbudget ${budget} ist aufgebraucht.", sprache=sprache, budget=f"{api_tagesbudget(cfg):.0f}")
    return ""


def api_moeglich(cfg):
    return not api_grund(cfg)


def backend(cfg, kind):
    """Womit läuft ein Job dieser Art jetzt? "abo", "api" (Fallback, solange das Abo im Limit ist), "claude" (Codex im
    Limit: Claude-Abo mit günstigem Modell springt ein, ohne Zusatzkosten) oder None (warten).
    Geht das Abo wieder, liefert das sofort wieder "abo" – laufende Ersatz-Jobs arbeiten zu Ende."""
    if kind not in ("claude", "codex") or not is_limited(kind):
        return "abo"
    if api_moeglich(cfg):
        return "api"
    if kind == "codex" and codex_ersatz_aktiv(cfg) and not is_limited("claude"):
        return "claude"
    return None


# Codex-Ersatz über das Claude-Abo (25.11.: Codex-Wochenlimit legte alle Reviews für Tage lahm). Günstige
# Modelle, damit das Claude-Kontingent für Planung und Umsetzung bleibt. Übersteuerbar in host.yaml unter
# codex_ersatz.modelle; abschalten mit codex_ersatz.aktiv: false.
ERSATZ_MODELLE = {
    "REVIEW": "sonnet/high",            # Merge-Gate: Haiku zu schwach, Opus zu teuer fürs Kontingent; „medium“ winkte
                                        # am 25.11. ein PR nach 38 s ohne Befund durch (Codex: 2–5 Min., meist Befunde)
    "PLANCHECK": "sonnet/low",
    "LERNEN": "haiku/low",
    "RUECKSCHAU": "sonnet/low",
}


def codex_ersatz_aktiv(cfg):
    return bool((cfg.get("codex_ersatz") or {}).get("aktiv", True))


def ersatz_wahl(cfg, phase):
    tabelle = dict(ERSATZ_MODELLE, **((cfg.get("codex_ersatz") or {}).get("modelle") or {}))
    modell, _, effort = tabelle.get(phase, "sonnet/low").partition("/")
    return modell, effort or "low"


def steht(cfg, kind):
    return backend(cfg, kind) is None


# ================================================================ Budget-Quelle (25.11.)
# Reihenfolge: 1. Abo, 2. Extra-Credits (Zusatzguthaben zum Abo), 3. API-Key mit Tagesbudget. Die Stufen 1 → 2 schaltet
# Claude Code selbst (im Abo-Limit laufen die Extra-Credits weiter, sichtbar im rate_limit_event). Sind auch die
# Extra-Credits erschöpft, scheitert der Lauf mit Limit → limit_hit → API-Key. Geht nichts mehr: Stillstand.
BUDGET_STUFEN_TEXT = {"abo": N_("Abo"), "extra": "Extra-Credits", "api": "API-Key", "stillstand": N_("Stillstand")}
EXTRA_GRUND = {"out_of_credits": N_("aufgebraucht"), "org_level_disabled": N_("nicht freigeschaltet"),
               "member_level_disabled": N_("für dieses Konto nicht freigeschaltet")}


def extra_text(ex, sprache="de"):
    if not ex or not ex.get("status"):
        return "noch keine Angabe"
    if ex.get("status") == "allowed":
        return tr("in Verwendung", sprache=sprache) if ex.get("in_verwendung") else tr("verfügbar", sprache=sprache)
    if ex.get("grund") in EXTRA_GRUND:
        return tr(EXTRA_GRUND[ex["grund"]], sprache=sprache)
    return tr("nicht verfügbar", sprache=sprache) + (f" ({ex['grund']})" if ex.get("grund") else "")


def budget_quelle(cfg, u=None):
    """Womit arbeitet Claude gerade? {stufe: abo|extra|api|stillstand, text, grund, extra, api, codex}."""
    u = usage() if u is None else u
    ex = (u.get("claude") or {}).get("extra") or {}
    weg = backend(cfg, "claude")
    lim = read_json("limits").get("claude") or {}
    bis = datetime.fromtimestamp(lim["until"]).strftime("%H:%M") if lim.get("until") else ""
    api = api_grund(cfg) or f"bereit (heute ${api_kosten_heute():.2f} von ${api_tagesbudget(cfg):.0f})"
    if weg == "abo":
        stufe = "extra" if ex.get("in_verwendung") else "abo"
    else:
        stufe = "api" if weg == "api" else "stillstand"
    texte = {"abo": "Claude arbeitet mit dem Abo.",
             "extra": "Abo-Kontingent erschöpft – Claude arbeitet mit den Extra-Credits.",
             "api": "Abo und Extra-Credits erschöpft – Claude arbeitet über den API-Key.",
             "stillstand": "Kein Budget mehr: Abo, Extra-Credits und API-Key sind erschöpft."}
    grund = grund_mensch = ""
    gesperrt = gesperrtes_fenster(cfg, u)
    if stufe == "stillstand":
        grund = stillstand_grund(cfg, ex, bis, gesperrt)                 # Deutsch: Dashboard und Journal
        grund_mensch = stillstand_grund(cfg, ex, bis, gesperrt, None)    # Sprache der Maschine: Telegram
    codex = backend(cfg, "codex")
    return {"stufe": stufe, "name": BUDGET_STUFEN_TEXT[stufe], "text": texte[stufe], "grund": grund, "grund_mensch": grund_mensch,
            "extra": extra_text(ex), "api": api, "abo_bis": bis,
            "extra_fuer": extra_fuer(cfg), "extra_fuer_text": EXTRA_FUER[extra_fuer(cfg)],
            # „claude“ = Codex im Limit, Claude-Abo springt ein (Codex-Ersatz) – fehlte, KeyError jede Minute
            "codex": {"abo": "Abo", "api": "API-Key", "claude": "Claude-Ersatz", None: "steht"}.get(codex, str(codex))}


def stillstand_grund(cfg, ex, bis, gesperrt, sprache="de"):
    abo = tr("Abo im Limit (nächster Versuch {zeit})", sprache=sprache, zeit=bis) if bis else tr("Abo im Limit", sprache=sprache)
    extra = tr("für das {fenster} nicht freigegeben", sprache=sprache,
               fenster=tr(FENSTER_NAME.get(gesperrt[0], gesperrt[0]), sprache=sprache)) if gesperrt else extra_text(ex, sprache)
    return tr("{abo} · Extra-Credits: {extra} · API-Key: {api}", sprache=sprache, abo=abo, extra=extra,
              api=api_grund(cfg, sprache) or tr("nicht nutzbar", sprache=sprache))


def budget_wechsel_melden(q):
    """Wechsel der Budget-Quelle einmal melden (Dispatcher und Bot rufen das beide auf – der Zustand liegt in control)."""
    with locked_json("control") as c:
        alt = c.get("budget_stufe")
        if alt == q["stufe"]:
            return
        c["budget_stufe"] = q["stufe"]
        c["budget_stufe_seit"] = jetzt_iso()
    if alt is None:
        return
    journal("budget_quelle", von=alt, nach=q["stufe"], grund=q.get("grund") or q["text"])
    push_recent(f"{BUDGET_ICON[q['stufe']]} Budget: {BUDGET_STUFEN_TEXT.get(alt, alt)} → {q['name']}")
    log(f"Budget-Quelle {alt} → {q['stufe']}")
    if q["stufe"] == "stillstand":
        notify(tr("🛑 <b>Stillstand: kein Budget mehr.</b>") + "\n" + esc(q.get("grund_mensch") or q["grund"]) + "\n"
               + tr("Ich mache automatisch weiter, sobald das Abo wieder geht oder Budget da ist.\n"
                    "Abhilfe: Tagesbudget mit /budget erhöhen oder Extra-Credits aufladen."))
    elif alt == "stillstand":
        notify(tr("✅ <b>Es geht weiter</b> – mit {name}.", name=tr(q['name'])))
    elif q["stufe"] == "extra":
        notify(tr("💳 <b>Abo-Kontingent erschöpft – jetzt laufen die Extra-Credits.</b>")
               + ("\n" + tr("Abo wieder ab {zeit}.", zeit=esc(q['abo_bis'])) if q.get("abo_bis") else ""))
    elif alt == "extra" and q["stufe"] == "abo":
        notify(tr("✅ <b>Wieder Abo</b> – die Extra-Credits werden nicht mehr verwendet."))
    # → api meldet limit_hit, api → abo meldet check_limits


BUDGET_ICON = {"abo": "🟢", "extra": "💳", "api": "🔑", "stillstand": "🛑"}


# Für welches Abo-Limit dürfen die Extra-Credits einspringen? (26.11.: im Dashboard einstellbar)
# Einstellung: extra_credits.fuer in config.local.json (Monitor) bzw. host.yaml. Standard: beide (wie bisher).
EXTRA_FUER = {"beide": "bei beiden Limits (5 Std. und Woche)", "five_hour": "nur beim 5-Stunden-Limit",
              "seven_day": "nur beim Wochenlimit", "keine": "nie – bei Limit warten"}
FENSTER_NAME = {"five_hour": N_("5-Stunden-Limit"), "seven_day": N_("Wochenlimit")}


def extra_fuer(cfg=None):
    if cfg is None:
        try:
            cfg = load_config()
        except Exception:
            cfg = {}          # ohne lesbare Konfiguration gilt der Standard – die Limit-Erkennung darf nie scheitern
    w = ((cfg or {}).get("extra_credits") or {}).get("fuer") or "beide"
    return w if w in EXTRA_FUER else "beide"


def extra_erlaubt(fenster, cfg=None):
    """Dürfen die Extra-Credits für dieses ausgeschöpfte Abo-Fenster laufen?"""
    w = extra_fuer(cfg)
    return w == "beide" or w == fenster


def extra_verstoss(zeile, cfg=None):
    """rate_limit_event-Zeile: Läuft der Agent auf Extra-Credits für ein Limit, für das sie nicht freigegeben sind?
    Rückgabe (fenster, reset_ts) oder None."""
    if '"type":"rate_limit_event"' not in zeile:
        return None
    try:
        info = _rl_info(json.loads(zeile))
    except ValueError:
        return None
    if not (info.get("isUsingOverage") or info.get("overageInUse")):
        return None
    win = info.get("unifiedWindows") or {}
    abgelehnt = {k: v.get("resetsAt") for k, v in win.items() if (v or {}).get("status") == "rejected"}
    if info.get("status") == "rejected" and info.get("rateLimitType"):
        abgelehnt.setdefault(info["rateLimitType"], info.get("resetsAt"))
    verboten = {k: r for k, r in abgelehnt.items() if not extra_erlaubt(k, cfg)}
    if not verboten:
        return None
    fenster = max(verboten, key=lambda k: verboten[k] or 0)
    return fenster, verboten[fenster]


def _rl_info(ev):
    if isinstance(ev, dict):
        if "rate_limit_info" in ev:
            return ev["rate_limit_info"] or {}
        for v in ev.values():
            r = _rl_info(v)
            if r:
                return r
    return {}


def extra_abbruch_text(fenster, reset):
    """Zeile fürs Log und für die Limit-Erkennung (|<epoch> liest parse_reset als Freigabezeit)."""
    return (f"rate limit rejected ({FENSTER_NAME.get(fenster, fenster)}) – Extra-Credits sind dafür nicht freigegeben "
            f"(Einstellung: {EXTRA_FUER[extra_fuer()]})" + (f" |{int(reset)}" if reset else ""))


def limit_text(text):
    """Text für die Limit-Erkennung: rate_limit_event-Zeilen sind Kontingent-Infos, kein Abbruch. Mit Extra-Credits
    steht dort "status":"rejected", obwohl der Lauf weitergeht. Es zählt eine echte Ablehnung ohne Extra-Credits –
    oder Extra-Credits für ein Limit, für das sie laut Einstellung nicht gelten sollen."""
    out = []
    for z in str(text or "").splitlines():
        if '"type":"rate_limit_event"' in z:
            kopf = z.split('"unifiedWindows"')[0]
            if '"status":"rejected"' in kopf and '"isUsingOverage":true' not in z and '"overageInUse":true' not in z:
                out.append("rate limit rejected")
            else:
                v = extra_verstoss(z)
                if v:
                    out.append(extra_abbruch_text(*v))
            continue
        out.append(z)
    return "\n".join(out)


def api_wahl(cfg, p, wid, phase):
    """(Modell, Effort) für einen API-Lauf."""
    tabelle = dict(API_MODELLE, **((cfg.get("api_fallback") or {}).get("modelle") or {}))
    schluessel = phase
    if phase in ("UMSETZUNG", "NACHARBEIT", "REVIEW") and p and wid:
        typ = plan_type(p, wid) if phase != "NACHARBEIT" else None
        opus = mem(p, wid).get("escalated") or any(t.lower() == "model:opus" for t in tags_of(ado.item(p["project"], wid)))
        if phase == "UMSETZUNG":
            if not opus:
                for c in ado.comments(p["project"], wid, top=20):
                    hit = re.search(r"umsetzung:\s*(sonnet|opus)", html_to_text(c.get("text", "")), re.I)
                    if hit:
                        opus = hit.group(1).lower() == "opus"
                        break
            schluessel = ("UMSETZUNG_OPUS" if opus else "UMSETZUNG_MINI" if typ in MINI_TYPEN
                          else "UMSETZUNG_KLEIN" if typ in KLEINE_TYPEN else "UMSETZUNG")
        elif phase == "NACHARBEIT":
            schluessel = "NACHARBEIT_OPUS" if opus else "NACHARBEIT"
        else:
            schluessel = "REVIEW_KLEIN" if typ in KLEINE_TYPEN and not opus and mem(p, wid).get("last_model") != "opus" \
                else "REVIEW"
    modell, _, effort = tabelle.get(schluessel, tabelle.get(phase, "sonnet/medium")).partition("/")
    return modell, effort or "medium"


def api_buchen(cfg, phase, modell, lp, p=None, wid=None):
    """Kosten eines API-Laufs buchen, ins Journal schreiben und einmal am Tag warnen, wenn das Budget erreicht ist."""
    try:
        usd = api_kosten_aus_ausgabe(Path(lp).read_text(errors="replace"))
    except OSError:
        usd = 0.0
    stand = api_kosten_buchen(usd)
    journal("api_verbrauch", projekt=(p or {}).get("project"), item=wid, phase=phase, modell=modell,
            usd=round(usd, 2), heute_usd=round(stand, 2))
    budget = api_tagesbudget(cfg)
    if stand >= budget:
        heute = datetime.now().strftime("%Y-%m-%d")
        with locked_json("control") as c:
            neu = c.get("api_budget_gemeldet") != heute
            c["api_budget_gemeldet"] = heute
        if neu:
            notify(tr("💸 <b>API-Tagesbudget erreicht</b> (${stand} von ${budget}).\n"
                      "Keine weiteren API-Jobs heute. Jobs im Abo-Limit warten, bis das Abo wieder geht.",
                      stand=f"{stand:.2f}", budget=f"{budget:.0f}"))
            push_recent(f"💸 API-Tagesbudget erreicht (${stand:.2f})")
    return usd


API_STATT_CODEX = """

## Hinweis des Dispatchers: API-Fallback
Das Codex-Kontingent ist erschöpft. Du läufst deshalb als Claude über den API-Key. Aufgabe, Regeln, Maßstab und
Ausgabedateien sind unverändert. Wo der Text von „Codex“ spricht, bist du gemeint. Arbeite sparsam: Lies nur, was du
für das Ergebnis brauchst, und starte keine Subagenten.
"""
ABO_STATT_CODEX = """

## Hinweis des Dispatchers: Codex-Ersatz
Das Codex-Kontingent ist erschöpft. Du springst deshalb als Claude (Abo, günstiges Modell) ein. Aufgabe, Regeln,
Maßstab und Ausgabedateien sind unverändert. Wo der Text von „Codex“ spricht, bist du gemeint. Arbeite sparsam: Lies
nur, was du für das Ergebnis brauchst, und starte keine Subagenten.
"""
UNABHAENGIG_REVIEW_ZUSATZ = """

## Hinweis des Dispatchers: Review durch Claude
Dieser PR wurde von Codex umgesetzt. Damit nicht derselbe Hersteller prüft, der entwickelt hat (Grundsatz 6), prüfst du
als Claude. Aufgabe, Regeln, Maßstab und Ausgabedateien sind unverändert; wo der Text von „Codex“ als Prüfer spricht,
bist du gemeint. Ergänze die Reviewer-Zeile im veröffentlichten Bericht um „Claude ({modell}/{effort}), Umsetzung durch
Codex“.
"""
ERSATZ_REVIEW_ZUSATZ = """
Für dieses Review gilt „sparsam“ nicht: Du bist das einzige Prüftor vor dem Merge. Lies jede geänderte Datei ganz
(nicht nur den Diff) und die Dateien, die sie aufrufen. Arbeite die Review-Kriterien Punkt für Punkt ab und gleiche jedes
Akzeptanzkriterium mit Code und Test ab. Prüfe Randfälle, Fehlerpfade, Sicherheit und fehlende Tests aktiv. Ein Review
ohne einen einzigen Befund ist die Ausnahme: Begründe es dann im Bericht je Kriterium.
Füge keine Reviewer hinzu und ändere keine Abstimmungen am PR – die Freigabe steuert der Dispatcher.
"""
API_REVIEW_ZUSATZ = """Du hast diesen Code nicht geschrieben und kennst die Sitzung des Dev-Agenten nicht. Prüfe genauso
streng wie ein Review eines anderen Herstellers. Gleiche Modellherkunft ist kein Grund für Nachsicht.
"""


def claude_api_lauf(cfg, phase, cwd, lp, prompt, timeout_s, modell, effort, max_turns=None, p=None, wid=None):
    """Ein Lauf über den API-Key (Prompt über stdin). Liefert (rc, reason); reason "api_limit", wenn die API streikt."""
    cmd = ["claude", "-p", "--model", modell, "--effort", effort, "--dangerously-skip-permissions",
           "--output-format", "stream-json", "--verbose"]
    if max_turns:
        cmd += ["--max-turns", str(max_turns)]
    rc, reason = run_logged(cmd, cwd, lp, timeout_s, env=claude_env(node_env(), api_key(cfg)), input_text=prompt)
    api_buchen(cfg, phase, modell, lp, p, wid)
    outcome, result, is_error = parse_claude_result(lp)
    if reason is None and (is_error or rc != 0) and API_STOP_RE.search(result + "\n" + log_tail(lp, 15)):
        limit_hit("api", result + "\n" + log_tail(lp, 15), cfg)
        return rc, "api_limit"
    return rc, reason


def claude_abo_lauf(cfg, cwd, lp, prompt, timeout_s, modell, effort):
    """Codex-Ersatz über das Claude-Abo (ohne API-Key). Liefert (rc, reason); reason "ersatz_limit", wenn auch das
    Claude-Abo im Limit ist – dann wartet der Job, bis Codex oder Claude wieder gehen."""
    cmd = ["claude", "-p", "--model", modell, "--effort", effort, "--dangerously-skip-permissions",
           "--output-format", "stream-json", "--verbose"]
    rc, reason = run_logged(cmd, cwd, lp, timeout_s, env=claude_env(node_env(), None), input_text=prompt)
    outcome, result, is_error = parse_claude_result(lp)
    if reason is None and (is_error or rc != 0) and LIMIT_RE.search(result + "\n" + log_tail(lp, 15)):
        limit_hit("claude", result + "\n" + log_tail(lp, 15), cfg)
        return rc, "ersatz_limit"
    return rc, reason


def codex_lauf(cfg, phase, codex_cmd, cwd, lp, timeout_s, prompt, p=None, wid=None, zusatz=""):
    """Codex-Job ausführen: im Abo mit Codex, im Codex-Limit über den Claude-API-Key oder – ohne API – über das
    Claude-Abo mit günstigem Modell. Liefert (rc, reason, label)."""
    weg = backend(cfg, "codex")
    if weg == "claude":
        modell, effort = ersatz_wahl(cfg, phase)
        prompt += ABO_STATT_CODEX + zusatz
        if phase == "REVIEW":
            prompt += ERSATZ_REVIEW_ZUSATZ
            prompt += (f"\nErgänze die Reviewer-Zeile im veröffentlichten Bericht um „Claude-Ersatz für Codex ({modell}/{effort})“. "
                       "Verwende diese Angabe überall, wo du das Prüfsystem nennst.\n")
        rc, reason = claude_abo_lauf(cfg, cwd, lp, prompt, timeout_s, modell, effort)
        return rc, reason, f"Claude·{modell}/{effort}"
    if weg == "api":
        modell, effort = api_wahl(cfg, p, wid, phase)
        prompt += API_STATT_CODEX + zusatz
        if phase == "REVIEW":
            prompt += (f"\nErgänze die Reviewer-Zeile im veröffentlichten Bericht um „Claude-API-Fallback ({modell}/{effort})“. "
                       "Verwende diese Angabe überall, wo du das Prüfsystem nennst.\n")
        rc, reason = claude_api_lauf(cfg, phase, cwd, lp, prompt,
                                     timeout_s, modell, effort, p=p, wid=wid)
        return rc, reason, f"API·{modell}/{effort}"
    rc, reason = run_logged(codex_cmd, cwd, lp, timeout_s, env=node_env(), input_text=prompt)
    return rc, reason, cfg.get("codex_model") or "Codex"


def probe(kind):
    """Kleine Testanfrage: geht es wieder? Liefert (ok, Ausgabe) – die Ausgabe nennt oft die Freigabezeit."""
    try:
        if kind == "claude":
            res = subprocess.run(["claude", "-p", "Antworte nur mit: OK", "--model", "haiku", "--max-turns", "1",
                                  "--output-format", "json"], cwd=HOME, capture_output=True, text=True, timeout=180,
                                 env=node_env())
            out = json.loads(res.stdout or "{}")
            return res.returncode == 0 and not out.get("is_error"), str(out.get("result") or res.stderr)
        res = subprocess.run(["codex", "exec", "--skip-git-repo-check", "--dangerously-bypass-approvals-and-sandbox",
                              "Antworte nur mit: OK"], cwd=HOME, capture_output=True, text=True, timeout=300,
                             env=node_env())
        return res.returncode == 0 and not LIMIT_RE.search(res.stdout + res.stderr), res.stdout + res.stderr
    except Exception as e:
        log(f"Probe {kind}: {e!r}")
        return False, ""


def usage_warnings(cfg):
    """Warnt einmal je Fenster und Zeitraum, wenn ein Kontingent 80 % bzw. 95 % erreicht."""
    vorlagen = {"five_hour": N_("⚠️ <b>{art}: 5-Stunden-Fenster bei {pct} %</b> (Schwelle {schwelle} %).\n"
                                "Zurückgesetzt: {wann}. Bei 100 % pausiert der Anbieter, ich mache danach automatisch weiter."),
                "seven_day": N_("⚠️ <b>{art}: Wochenkontingent bei {pct} %</b> (Schwelle {schwelle} %).\n"
                                "Zurückgesetzt: {wann}. Bei 100 % pausiert der Anbieter, ich mache danach automatisch weiter.")}
    for kind, u in usage().items():
        for win, (pct, reset) in u["fenster"].items():
            for schwelle in sorted(cfg.get("usage_warn_percent", [80, 95]), reverse=True):
                if pct < schwelle:
                    continue
                key = f"{kind}:{win}:{schwelle}:{reset}"
                with locked_json("usage_warned") as w:
                    if w.get(key):
                        break
                    w[key] = time.time()
                when = datetime.fromtimestamp(reset).strftime("%a %d.%m. %H:%M") if reset else "?"
                werte = {"art": tr(KIND_LABEL[kind]), "pct": pct, "schwelle": schwelle, "wann": when}
                notify(tr(vorlagen[win], **werte) if win in vorlagen else tr(
                    "⚠️ <b>{art}: {fenster} bei {pct} %</b> (Schwelle {schwelle} %).\n"
                    "Zurückgesetzt: {wann}. Bei 100 % pausiert der Anbieter, ich mache danach automatisch weiter.", fenster=win, **werte))
                break


def gesperrtes_fenster(cfg, u=None):
    """(fenster, reset_ts), wenn ein Abo-Fenster ausgeschöpft ist, für das die Extra-Credits nicht gelten sollen."""
    if extra_fuer(cfg) == "beide":
        return None
    fenster = ((u if u is not None else usage()).get("claude") or {}).get("fenster") or {}
    for name, (pct, reset) in fenster.items():
        if pct >= 100 and reset and reset > time.time() and not extra_erlaubt(name, cfg):
            return name, reset
    return None


def check_limits(cfg):
    for kind, info in list(read_json("limits").items()):
        if not info or info["until"] > time.time():
            continue
        if kind == "api":                 # API-Pause ist eine Wartezeit, kein Abo: einfach wieder freigeben
            with locked_json("limits") as lim:
                lim.pop("api", None)
            push_recent("✅ API-Fallback wieder bereit")
            log("API-Fallback wieder bereit")
            continue
        if kind == "claude":
            gesperrt = gesperrtes_fenster(cfg)
            if gesperrt:      # Probe liefe über Extra-Credits – die sind für dieses Limit nicht freigegeben
                with locked_json("limits") as lim:
                    if lim.get(kind):
                        lim[kind]["until"] = max(gesperrt[1] + 30, time.time() + 60)
                        lim[kind]["reset_bekannt"] = True
                continue
        ok, ausgabe = probe(kind)
        if ok:
            with locked_json("limits") as lim:
                lim.pop(kind, None)
            dauer = int((time.time() - info["since"]) / 60)
            if api_key(cfg):
                notify(tr("✅ <b>{art} geht wieder</b> (nach {min} Min.). Ich mache automatisch weiter – wieder mit dem Abo, "
                          "nicht mehr über den API-Key.", art=tr(KIND_LABEL[kind]), min=dauer))
            else:
                notify(tr("✅ <b>{art} geht wieder</b> (nach {min} Min.). Ich mache automatisch weiter.",
                          art=tr(KIND_LABEL[kind]), min=dauer))
            push_recent(f"✅ {KIND_LABEL[kind]}-Limit vorbei")
            log(f"Limit {kind} aufgehoben")
        else:
            reset = parse_reset(ausgabe)          # nennt der Anbieter die Freigabezeit, genau dann wieder probieren
            with locked_json("limits") as lim:
                if lim.get(kind):
                    lim[kind]["until"] = max(reset + 30, time.time() + 60) if reset else \
                        time.time() + cfg.get("limit_probe_min", 15) * 60
                    lim[kind]["reset_bekannt"] = bool(reset)
            if reset:
                log(f"Limit {kind}: Freigabe laut Anbieter {datetime.fromtimestamp(reset):%H:%M}")


# ================================================================ Abfrage der Boards

def pr_item_aus_namen(pr, p=None):
    """Ticket-Nummer aus Branch (feature/<id>-…, bug/<id>-…) oder Titel (AB#<id>); bei Linear-Projekten auch
    feature/<TEAM>-<n>-… bzw. <TEAM>-<n> im Titel (so benennen die Agenten dort Branches und PRs)."""
    branch, titel = pr.get("sourceRefName", ""), pr.get("title", "")
    team = (p or {}).get("linear_team")
    if team:
        t = re.escape(team)
        m = re.match(rf"refs/heads/(?:feature|bug)/{t}-(\d+)(?:-|$)", branch, re.I) or re.search(rf"\b{t}-(\d+)\b", titel, re.I)
        if m:
            return int(m.group(1))
    m = re.match(r"refs/heads/(?:feature|bug)/(\d+)-", branch) or re.search(r"AB#(\d+)", titel)
    return int(m.group(1)) if m else None


def eigene_prs(p, it):
    """Verknüpfte PRs, die wirklich zu diesem Item gehören (Branch feature/<id>-…, bug/<id>-… oder AB#<id> im Titel).
    Fremde Verknüpfungen – z. B. ein Einrichtungs-PR eines Menschen oder der Erkenntnisse-PR – zählen nicht,
    sonst gilt das Item als „hat schon einen PR“ und wird nie umgesetzt. Verworfene PRs zählen auch nicht."""
    out = []
    for x in linked_pr_ids(it, p["repo_id"]):
        try:
            pr = ado.pr(p["project"], p["repo_id"], x)
        except RuntimeError:
            continue
        if pr_item_aus_namen(pr, p) == it["id"] and pr.get("status") != "abandoned":
            out.append(pr)
    return out


def verknuepfe_pr(p, pr):
    """Agent-PR ohne verknüpftes Ticket: Ticket aus Branch/Titel ableiten und verknüpfen (Policy und Zuordnung)."""
    wid = pr_item_aus_namen(pr, p)
    if not wid:
        return []
    try:
        ado.pr_verknuepfen(p["project"], wid, p["repo_id"], pr["pullRequestId"])
        journal("reparatur", projekt=p["project"], item=wid, was=f"PR {pr['pullRequestId']} war nicht verknüpft → verknüpft")
        log(f"PR {pr['pullRequestId']} mit AB#{wid} verknüpft")
        return [wid]
    except RuntimeError as e:
        log(f"Verknüpfen PR {pr['pullRequestId']}: {str(e)[:150]}")
        return [wid]


ERKENNTNISSE_REF = "refs/heads/agenten/erkenntnisse"


def freigabe_aktiv(cfg):
    """Menschliche Pflicht-Freigabe vor dem Merge (Autonomie „Agent + Review“, Erkenntnisse-PRs). Seit 24.11. aus:
    Der Mensch soll nicht der Engpass sein – jede Freigabe hielt ganze Ketten an. Schalter menschliche_freigabe."""
    return bool((cfg or {}).get("menschliche_freigabe", False))


def lern_review_uebernehmen(p, wid, pr, cfg=None):
    """Erkenntnisse-PR mit bereits bestandenem Agenten-Review und menschlichem Pflicht-Prüfer: neue Commits des
    Lern-Jobs (nur docs/agenten/erkenntnisse.md) brauchen kein weiteres Agenten-Review – der Mensch gibt frei."""
    return (pr.get("sourceRefName") == ERKENNTNISSE_REF and bool(wid)
            and bool(mem(p, wid).get(f"bestanden_pr_{pr['pullRequestId']}"))
            and (any(r.get("isRequired") for r in pr.get("reviewers") or []) or not freigabe_aktiv(cfg)))


ERKENNTNIS_DATEIEN = ("docs/agenten/",)


def nur_erkenntnisse(p, pr):
    """Agenten-PR (Branch agenten/…), dessen Änderungen gegenüber main nur unter docs/agenten/ liegen.
    Ergebnis je Commit zwischengespeichert (ein git fetch je neuem Stand)."""
    if not pr.get("sourceRefName", "").startswith("refs/heads/agenten/"):
        return False
    head = _head(pr)
    if not head:
        return False
    with locked_json("erkenntnis_prs", default={}) as c:
        if head in c:
            return c[head]
    base = Path(os.path.expanduser(p["path"]))
    with REPO_LOCKS[str(base)]:
        git(base, "fetch", "-q", "origin", pr["sourceRefName"], check=False)
    r = git(base, "diff", "--name-only", f"origin/main...{head}", check=False)
    dateien = [x for x in r.stdout.split() if x]
    ok = r.returncode == 0 and bool(dateien) and all(d.startswith(ERKENNTNIS_DATEIEN) for d in dateien)
    with locked_json("erkenntnis_prs", default={}) as c:
        c[head] = ok
        for k in list(c)[:-200]:
            c.pop(k)
    return ok


_BOARD = {}


def board_spalte(p, wid, name):
    """Karte in eine Board-Spalte schieben – nur, wenn das Board die Spalte hat. „Planned“ und „In Development“
    teilen sich den Zustand Active; ADO legt neu aktive Items in „Planned“ ab, der Host schiebt sie beim Arbeitsstart
    weiter. Fehler hier stören den Job nie."""
    try:
        b = _BOARD.get(p["project"])
        if not b or b["zeit"] < time.time() - 3600:
            feld, spalten = ado.board_spalten(p["project"], p.get("team") or p["project"] + " Team", p.get("board", "Stories"))
            b = _BOARD[p["project"]] = {"zeit": time.time(), "feld": feld, "spalten": spalten}
        if name in b["spalten"]:
            ado.board_spalte_setzen(p["project"], wid, b["feld"], name)
    except Exception as e:
        log(f"Board-Spalte AB#{wid} → {name}: {e!r}")


def collect(cfg):
    """Liefert (jobs, items_by_project). Ein Job: dict(prio, phase, project-cfg, wid, title, pr?)."""
    jobs, all_items, pr_lage = [], {}, []
    only = set(cfg.get("only_items") or [])
    for p in cfg["projects"]:
        ids = ado.offene_item_ids(p["project"])
        items = ado.items(p["project"], ids) if ids else []
        all_items[p["project"]] = items
        in_review = sum(1 for i in items if i["fields"]["System.State"] == "In Review")
        in_planning = sum(1 for i in items if i["fields"]["System.State"] == "Planning")
        # Gleichmäßiger Flow: Engpass = Item mit vielen offenen (transitiven) Nachfolgern → zuerst bedienen
        engpass = engpass_zaehlen(items)
        # Geplante Items, die nur auf Vorgänger warten (Spalte „In Development“, aber nicht bearbeitbar)
        wartend_geplant = sum(1 for i in items if i["fields"]["System.State"] == "Active"
                              and mem(p, i["id"]).get("wartet_auf"))
        # Fertig machen vor neu planen: geplante, noch nicht begonnene Items (Active ohne PR, ohne Nacharbeit) plus laufende
        # Planungen höchstens max_geplant. Ohne diese Grenze plante der Host alles vor (15 Items „Active“ bei 2
        # Umsetzungsplätzen, 2026-11-23) – viel Planung, wachsende Abhängigkeiten, nichts kam auf Done.
        # Gezählt werden nur SOFORT STARTBARE geplante Items (keine offenen Vorgänger, kein belegter Bereich). Items, die
        # warten, blockierten sonst die Planung, obwohl niemand arbeiten konnte (2026-11-23 13:40: Leerlauf bei 5 Plätzen).
        geplant_offen = sum(1 for i in items if i["fields"]["System.State"] == "Active" and is_host_owned(i)
                            and not has_tag(i, "changes-requested") and not linked_pr_ids(i)
                            and not mem(p, i["id"]).get("wartet_auf_bereich")
                            and not offene_vorgaenger(p, i, VORG_UMSETZUNG)) + in_planning
        jobs_vorher = len(jobs)
        try:
            erk_stand = erkenntnis_quelle(Path(os.path.expanduser(p["path"])))[1]
        except Exception:
            erk_stand = None

        def allowed(it):
            f = it["fields"]
            return (f.get("Custom.AutonomyLevel") != "Human Only"
                    and not has_tag(it, "needs-human") and not has_tag(it, "blocked") and not has_tag(it, "lotse")
                    and (not only or it["id"] in only))

        me = ado.me()["id"]
        for pr in ado.active_prs(p["project"], p["repo_id"]):
            if pr["createdBy"]["id"] != me or pr.get("isDraft"):
                continue
            wids = ado.pr_work_items(p["project"], p["repo_id"], pr["pullRequestId"])
            if not wids:
                wids = verknuepfe_pr(p, pr)
            if only and not (set(wids) & only):
                continue
            it_id = ado.last_iteration(p["project"], p["repo_id"], pr["pullRequestId"])
            sts = [s for s in ado.pr_statuses(p["project"], p["repo_id"], pr["pullRequestId"])
                   if s.get("context", {}).get("genre") == "bee-agent" and s.get("iterationId") == it_id]
            latest = {}
            for s in sorted(sts, key=lambda s: s["id"]):
                latest[s["context"]["name"]] = s.get("state", "notSet")   # ADO lässt state bei notSet weg
            wid = wids[0] if wids else None
            # Flow v2: CI und Review nur für Items in „In Review“. PRs zurückgesetzter oder noch in Arbeit befindlicher
            # Items liefen sonst im Hintergrund weiter und hätten gemergt werden können (2026-11-23, Neustart).
            it_status = next((i["fields"]["System.State"] for i in items if i["id"] == wid), None)
            if wid and not pr["sourceRefName"].startswith("refs/heads/agenten/") and it_status != "In Review":
                continue
            base = dict(project=p, wid=wid, pr=pr, iteration=it_id, title=pr["title"])
            pr_lage.append(dict(projekt=p["project"], pr=pr["pullRequestId"], item=wid, ci=latest.get("ci"),
                                review=latest.get("review"), auto_complete=bool(pr.get("autoCompleteSetBy")),
                                merge=pr.get("mergeStatus"), titel=pr["title"][:70]))
            if wid and mem(p, wid).get(f"dokukonflikt_ok_pr_{pr['pullRequestId']}") == _head(pr) \
                    and not (latest.get("ci") == "succeeded" and latest.get("review") == "succeeded"):
                for name in ("ci", "review"):
                    ado.post_status(p["project"], p["repo_id"], pr["pullRequestId"], name, "succeeded",
                                    "Nur Doku-Konflikt mit main automatisch zusammengeführt – Prüfung des Stands davor gilt", it_id)
                if not pr.get("autoCompleteSetBy"):
                    ado.set_autocomplete(p["project"], p["repo_id"], pr["pullRequestId"])
                journal("doku_konflikt_uebernommen", projekt=p["project"], item=wid, pr=pr["pullRequestId"])
                continue
            if wid and mem(p, wid).get(f"listenkonflikt_ok_pr_{pr['pullRequestId']}") == _head(pr) \
                    and latest.get("review") != "succeeded":
                # Sammeldatei-Konflikt selbst vereinigt: Review des Stands davor gilt, die CI läuft normal (unten)
                ado.post_status(p["project"], p["repo_id"], pr["pullRequestId"], "review", "succeeded",
                                "Nur Listen-Konflikt mit main automatisch zusammengeführt – Review des Stands davor gilt", it_id)
                latest["review"] = "succeeded"
                journal("listen_konflikt_uebernommen", projekt=p["project"], item=wid, pr=pr["pullRequestId"])
            it_dm = next((i for i in items if i["id"] == wid), None)
            if it_dm is not None and has_tag(it_dm, "direkt-merge") and it_status == "In Review" \
                    and not (latest.get("ci") == "succeeded" and latest.get("review") == "succeeded"):
                # Direkt-Merge auf Anweisung eines Menschen (Tag nur von Menschen gesetzt): ohne CI und Review mergen
                # (CI-Stories: entwickeln und direkt mergen).
                for name in ("ci", "review"):
                    ado.post_status(p["project"], p["repo_id"], pr["pullRequestId"], name, "succeeded",
                                    "Direkt-Merge auf Anweisung eines Menschen (ohne Tests)", it_id)
                if not pr.get("autoCompleteSetBy"):
                    ado.set_autocomplete(p["project"], p["repo_id"], pr["pullRequestId"])
                board_spalte(p, wid, "Pull Request")
                journal("direkt_merge", projekt=p["project"], item=wid, pr=pr["pullRequestId"])
                push_recent(f"⏩ {p['project']} AB#{wid}: Direkt-Merge (ohne Tests)")
                continue
            if latest.get("ci") in (None, "pending", "notSet"):
                # Vorab-Tor (Regel 03, 5a): CI und Review erst nach befundfreiem Vorab-Review des aktuellen Stands
                it_pr = next((i for i in items if i["id"] == wid), None)
                if it_pr is not None and not allowed(it_pr) and not pr["sourceRefName"].startswith("refs/heads/agenten/"):
                    # Item ruht (needs-human/blocked/Human Only): weder Vorab noch CI. Ausnahme Erkenntnisse-PRs: Sie
                    # hängen am Wissens-Item (meist „Human Only“), ein Mensch gibt ohnehin frei – ohne CI blieben sie
                    # trotz Zustimmung offen (2026-11-23: ein PR).
                    pass
                elif vorab_noetig(cfg, p, wid, pr):
                    jobs.append(dict(base, prio=PRIO["VORAB"], phase="VORAB"))
                elif nur_erkenntnisse(p, pr):
                    # Nur Erkenntnis-Dateien geändert: das Prüfskript prüft davon nichts. Eine volle CI belegte den
                    # einzigen CI-Platz bis zu 20 Min. je Lern-Commit (2026-11-23: ein PR).
                    ado.post_status(p["project"], p["repo_id"], pr["pullRequestId"], "ci", "succeeded",
                                    "Nur Erkenntnisse geändert – keine CI nötig", it_id)
                    journal("ci_uebersprungen", projekt=p["project"], item=wid, pr=pr["pullRequestId"],
                            grund="nur Erkenntnisse")
                else:
                    jobs.append(dict(base, prio=PRIO["CI"], phase="CI",
                                     wartet_seit=ci_wartet_seit(p, pr["pullRequestId"], it_id)))
                    # CI und Review parallel (2026-11-24): Das Review braucht kein grünes CI-Ergebnis.
                    # Nacheinander lag die Review-Dauer voll auf der Durchlaufzeit jedes PRs. Gemergt wird erst, wenn
                    # beide grün sind (Auto-Complete setzt, wer als Zweiter fertig wird). Erkenntnisse-PRs bleiben
                    # nacheinander (Review-Übernahme nach grüner CI).
                    if cfg.get("review_parallel_zur_ci", True) and latest.get("review") in (None, "pending", "notSet") \
                            and not pr["sourceRefName"].startswith("refs/heads/agenten/"):
                        jobs.append(dict(base, prio=PRIO["REVIEW"], phase="REVIEW"))
            elif latest.get("ci") == "succeeded" and latest.get("review") in (None, "notSet") \
                    and lern_review_uebernehmen(p, wid, pr, cfg):
                # Erkenntnisse-PR: Nach jedem Lern-Job kommt ein Commit dazu. Ein volles Agenten-Review je Commit
                # kostete bis zu 9 Runden je PR ; der Mensch ist ohnehin Pflicht-Prüfer.
                ado.post_status(p["project"], p["repo_id"], pr["pullRequestId"], "review", "succeeded",
                                "Nur Erkenntnisse ergänzt; Agenten-Review war bestanden, Mensch prüft", it_id)
                journal("review", projekt=p["project"], item=wid, pr=pr["pullRequestId"], urteil="pass",
                        pruefer="übernommen (Erkenntnisse)")
            elif latest.get("ci") == "succeeded" and latest.get("review") in (None, "pending", "notSet"):
                jobs.append(dict(base, prio=PRIO["REVIEW"], phase="REVIEW"))
            elif latest.get("ci") == "succeeded" and latest.get("review") == "succeeded" and not pr.get("autoCompleteSetBy"):
                if p.get("mode") == "live":
                    try:
                        ado.set_autocomplete(p["project"], p["repo_id"], pr["pullRequestId"])
                    except RuntimeError as e:  # PR inzwischen abgeschlossen o. Ä.
                        log(f"Auto-Complete PR {pr['pullRequestId']}: {str(e)[:120]}")
            if pr["sourceRefName"] == ERKENNTNISSE_REF and pr.get("mergeStatus") == "conflicts" and wid \
                    and mem(p, wid).get(f"lern_konflikt_pr_{pr['pullRequestId']}") != _head(pr):
                # Lern-Job mischt main ein und löst den Konflikt – höchstens einmal je PR-Stand (kein Dauerlauf)
                set_mem(p, wid, **{f"lern_konflikt_pr_{pr['pullRequestId']}": _head(pr)})
                queue_lernen(p["project"], wid, pr["title"])
            # Review bestanden, aber Auto-Complete kann wegen Merge-Konflikt mit main nicht mergen: ohne Eingriff
            # bliebe der PR für immer offen und alle Nachfolger warteten. Regel 05: Konflikte löst der Dev-Agent
            # in der Nacharbeit – also Nacharbeit (Modus Konflikt) einplanen, ohne eine Review-Runde zu verbrauchen.
            # Auch bei roter oder ausstehender CI: Mit Konflikt kann die CI ohnehin nicht den Stand nach dem Merge prüfen
            # (28.11.: zwei PRs mit bestandenem Review, Konflikt und alter roter CI standen über eine Stunde still).
            if (latest.get("review") == "succeeded"
                    and pr.get("mergeStatus") == "conflicts" and wid
                    and not pr["sourceRefName"].startswith("refs/heads/agenten/")):
                it = next((i for i in items if i["id"] == wid), None)
                if sitzung.aktiv(cfg) and sitzung.lesen(sys.modules[__name__], p, wid).get("schritt") == "REVIEW":
                    sitzung.nachbessern(sys.modules[__name__], p, wid, "## Merge-Konflikt mit main\nDas Review ist bestanden, "
                                        "aber der Branch steht mit `main` in Konflikt. `main` ist eingemischt – Konflikte "
                                        "fachlich korrekt lösen (beide Seiten erhalten), betroffene Tests, committen.")
                elif it and allowed(it) and is_host_owned(it):
                    if cfg.get("doku_konflikt_auto", True) and mem(p, wid).get(f"dokukonflikt_pr_{pr['pullRequestId']}") != _head(pr):
                        jobs.append(dict(base, prio=PRIO["KONFLIKT"], phase="KONFLIKT"))   # nur Doku? → selbst lösen
                    else:
                        jobs.append(dict(base, prio=PRIO["NACHARBEIT"], phase="NACHARBEIT", konflikt=True))

        # Flow v3: eine Sitzung je Ticket (sitzung.py) ersetzt die Item-Schleife des alten Ablaufs (Plan, Umsetzung,
        # Nacharbeit, Lotse …). PRs, CI, Review und Merge laufen weiter über die PR-Schleife oben.
        items_alt = items
        if sitzung.aktiv(cfg):
            items_alt = []
            with running_lock:
                laufend = {r["job"].get("wid") for r in running.values() if r["job"]["project"]["project"] == p["project"]}
            try:
                jobs.extend(sitzung.jobs(sys.modules[__name__], cfg, p, items, laufend))
            except Exception as e:
                log(f"Sitzungen {p['project']}: {e!r}")
        for it in items_alt:
            if (it["fields"]["System.State"] == "New" and cfg.get("klaerung_backlog", True)
                    and mem(p, it["id"]).get("klaerung") and not has_tag(it, KLAERUNG_TAG)):
                try:
                    klaerung_beantwortet(p, it)
                except Exception as e:
                    log(f"Klärung AB#{it['id']}: {e!r}")
                continue
            if not allowed(it):
                continue
            st = it["fields"]["System.State"]
            # Analyse-Tickets (Label „Analyse“): nur Frage beantworten bzw. Anforderung analysieren – kein Plan, kein
            # Branch, kein Code (analyse.py). Nach Antworten auf Rückfragen (needs-human weg) läuft die Analyse erneut.
            if analyse.ist_analyse(it, has_tag):
                if st in ("Ready for Agent", "Planning"):
                    jobs.append(dict(project=p, wid=it["id"], title=title(it), prio=PRIO["ANALYSE"], phase="ANALYSE"))
                continue
            prs = [x["pullRequestId"] for x in eigene_prs(p, it)] if it["fields"]["System.State"] == "Active" else linked_pr_ids(it)
            # Auch „In Review“ mit changes-requested (Review nicht bestanden, Nacharbeit danach blockiert und per „Erneut
            # versuchen“ freigegeben): sonst passte das Item zu keinem Job und hing (28.11.: zwei Tickets über eine Stunde).
            if st in ("Active", "In Review") and is_host_owned(it) and has_tag(it, "changes-requested"):
                jobs.append(dict(project=p, wid=it["id"], title=title(it), prio=PRIO["NACHARBEIT"], phase="NACHARBEIT"))
            elif st == "Planning" and is_host_owned(it):
                jobs.append(dict(project=p, wid=it["id"], title=title(it), prio=PRIO["PLAN_RESUME"], phase="PLAN"))
            # Active ohne changes-requested = Umsetzung fällig – auch mit vorhandenem PR (z. B. nach einem Neustart des
            # Flows): dann setzt die Umsetzung auf dessen Branch fort und übergibt denselben PR (Flow v2, 2026-11-23).
            elif st == "Active" and is_host_owned(it) and vorgaenger_fertig(p, it, VORG_UMSETZUNG):
                phase = "UMSETZUNG"
                if cfg.get("plan_pruefung", False) and not steht(cfg, "codex"):
                    plan_id, plan_txt = latest_plan_comment(p, it["id"])
                    typ = (re.search(r"aufgabentyp:\s*([a-z-]+)", plan_txt, re.I) or [None, ""])[1]
                    m_it = mem(p, it["id"])
                    if plan_id and typ.lower() not in KLEINE_TYPEN and (
                            m_it.get("plan_checked") != plan_id
                            or (erk_stand and m_it.get("plan_erkenntnisse") not in (None, erk_stand)
                                and not m_it.get("fortsetzungen"))):
                        phase = "PLANCHECK"     # neuer Plan – oder neue Lehren seit der Prüfung
                jobs.append(dict(project=p, wid=it["id"], title=title(it), prio=PRIO[phase], phase=phase))
            # WIP „In Review“ bremst neue Planungen – außer Codex ist am Limit: dann staut sich die Review ohnehin,
            # und Planen erzeugt keine PRs. So sind Items bereit, sobald Reviews wieder laufen.
            # expedite (Expedite-Lane) ist vom WIP-Limit „In Review“ ausgenommen.
            elif st == "Ready for Agent" \
                    and (geplant_offen < cfg.get("max_geplant", 4) or has_tag(it, "expedite")) \
                    and (in_planning < cfg.get("wip_planning", 3) or has_tag(it, "expedite")) \
                    and vorgaenger_fertig(p, it, VORG_PLANUNG) \
                    and vorausplanung_ok(cfg, p, it, wartend_geplant):
                in_planning += 1
                geplant_offen += 1
                prio = PRIO["PLAN_EXPEDITE"] if has_tag(it, "expedite") else PRIO["PLAN"]
                jobs.append(dict(project=p, wid=it["id"], title=title(it), prio=prio, phase="PLAN"))
        try:
            rang = {i["id"]: n for n, i in enumerate(items)}           # Board-Reihenfolge (StackRank)
            with running_lock:
                laufend = {r["job"].get("wid") for r in running.values()
                           if r["job"].get("phase") in ("UMSETZUNG", "NACHARBEIT")
                           and r["job"]["project"]["project"] == p["project"]}
            # Geparkte Items (blocked, needs-human, beim Lotsen) belegen keine Bereiche – sonst blockiert ein bewusst
            # zurückgestelltes Item die Fastlane (2026-11-23: ein Item wartete auf das geparkte ein Item)
            geparkt = {i["id"] for i in items if has_tag(i, "blocked") or has_tag(i, "needs-human") or has_tag(i, "lotse")}
            in_arbeit = {i["id"] for i in items if i["id"] not in geparkt and bereich_belegt(cfg, p, i, laufend)}
            belegt = {w: item_bereiche(p, w) for w in in_arbeit}
            neu = [j for j in jobs[jobs_vorher:] if j["phase"] in ("UMSETZUNG", "PLANCHECK") and j.get("wid") not in in_arbeit]
            for j in neu:
                j["expedite"] = 1 if any(i["id"] == j["wid"] and has_tag(i, "expedite") for i in items) else 0
            frei = {id(j) for j in reihenfolge_filtern(p, neu, belegt, engpass, rang)}
            jobs[jobs_vorher:] = [j for j in jobs[jobs_vorher:] if j not in neu or id(j) in frei]
        except Exception as e:            # Reihenfolge ist Optimierung – die Abfrage darf daran nie scheitern
            log(f"Reihenfolge {p['project']}: {e!r}")
        schnell = {i["id"] for i in items if has_tag(i, "expedite")}
        # Vorrang-Vererbung: Wer ein expedite-Item aufhält (gemeinsamer Bereich oder offener Vorgänger), bekommt
        # ebenfalls Fastlane-Vorrang – sonst wartet die Fastlane hinter normaler Arbeit (2026-11-23: ein Item hinter einem anderen)
        for i in items:
            if i["id"] in schnell:
                schnell |= set(mem(p, i["id"]).get("wartet_auf_bereich") or []) | set(offene_vorgaenger(p, i))
        for j in jobs[jobs_vorher:]:
            j["engpass"] = engpass.get(j.get("wid"), 0)
            j["expedite"] = 1 if j.get("wid") in schnell else 0
            # Nah an Done: PR, dessen Review schon bestanden war (z. B. nach Konflikt-Nacharbeit) → vor allem anderen in
            # der CI-Schlange (2026-11-23: ein Item bestand zweimal und wurde 1,5 h von vererbtem Vorrang überholt)
            if j.get("pr") and j.get("wid") and mem(p, j["wid"]).get(f"bestanden_pr_{j['pr']['pullRequestId']}"):
                j["fast_fertig"] = 1
        try:
            k = kette_faellig(cfg, p, items)
            if k:
                jobs.append(k)
        except Exception as e:
            log(f"Ketten-Analyse {p['project']}: {e!r}")
        try:
            flow_waechter(cfg, p, items, jobs[jobs_vorher:], engpass)
        except Exception as e:            # Meldung darf die Abfrage nie stören
            log(f"Flow-Wächter {p['project']}: {e!r}")
    jobs.extend(nacht_ci_faellig(cfg))
    lotse = read_json("lotse", default={"queue": [], "entscheidungen": []})
    for lj in ([] if sitzung.aktiv(cfg) else lotse.get("queue", [])):
        p = next((x for x in cfg["projects"] if x["project"] == lj["project"]), None)
        if p:
            jobs.append(dict(project=p, wid=lj["wid"], title=lj.get("title", ""), prio=PRIO["LOTSE"], phase="LOTSE",
                             grund=lj.get("grund", ""), art=lj.get("art", "")))
    status_update(lotse={"warteschlange": lotse.get("queue", []), "entscheidungen": lotse.get("entscheidungen", [])[:10]})
    if not sitzung.aktiv(cfg) and lernen_jetzt(cfg, jobs):
        for lj in read_json("lernen", default={"queue": []}).get("queue", []):
            p = next((x for x in cfg["projects"] if x["project"] == lj["project"]), None)
            if p:
                jobs.append(dict(project=p, wid=lj["wid"], title=lj.get("title", ""), prio=PRIO["LERNEN"], phase="LERNEN"))
    # Gleiche Priorität: Engpass zuerst (Item, an dem die meisten anderen hängen), sonst Board-Reihenfolge
    # Fastlane: expedite vor allem anderen gleicher Priorität (Planung, Umsetzung, CI, Review), dann Engpass, dann Rang
    # Wartezeit-Vorrang: wer zu lange auf die CI wartet, kommt zuerst (job_schluessel)
    jetzt = time.time()
    jobs.sort(key=lambda j: job_schluessel(j, cfg, jetzt))
    # Board-Stand für /status und den Koordinator: „In Review“ heißt Board-Spalte, nicht „Review-Job läuft gerade“
    board, gedaechtnis = {}, read_json("items")
    for proj, its in all_items.items():
        spalten = {}
        for i in its:
            st = i["fields"]["System.State"]
            if st in ("Ready for Agent", "Analyse", "Planning", "Active", "In Review"):   # Ready for Agent: Dashboard im VS-Code-Monitor
                spalten.setdefault(st, []).append(
                    dict(id=i["id"], titel=i["fields"].get("System.Title", "")[:70],
                         tags=[t for t in tags_of(i) if t in ("blocked", "needs-human", "changes-requested", "expedite")],
                         wartet_auf=gedaechtnis.get(f"{proj}#{i['id']}", {}).get("wartet_auf") or [],
                         wartet_auf_bereich=gedaechtnis.get(f"{proj}#{i['id']}", {}).get("wartet_auf_bereich") or []))
        board[proj] = spalten
    status_update(board=board, prs=pr_lage, board_stand=datetime.now().isoformat(timespec="seconds"))
    return jobs, all_items


# ================================================================ Meldungen aus dem Board

QUESTION_MARKERS = ("Offene Fragen", "❓", "F1:", "F1 ")


def latest_question_comment(p, wid):
    kommentare = ado.comments(p["project"], wid, top=15)
    for c in kommentare:
        text = html_to_text(c.get("text", ""))
        if "Antwort von" in text[:40]:
            break                       # neuere Antwort als jede Frage → nichts offen aus älteren Kommentaren
        if parse_fragen(text):
            return c["id"], text
    for c in kommentare:
        text = html_to_text(c.get("text", ""))
        if any(m in text for m in QUESTION_MARKERS) and "Antwort von" not in text[:40]:
            return c["id"], text
    return None, None


def notify_questions(p, item, force=False):
    wid = item["id"]
    cid, text = latest_question_comment(p, wid)
    if not cid:
        return {}
    if not force and mem(p, wid).get("notified_question") == cid:
        return {}
    kopf = tr("❓ <b>Entscheidung</b> · {projekt} · {item}\n<b>{titel}</b>", projekt=esc(p['project']),
              item=item_link(p['project'], wid), titel=esc(title(item)))
    fragen = parse_fragen(text)
    if fragen:
        body = fragen_nachricht(kopf, fragen) + "\n\n" + tr("<i>Je Frage einen Knopf wählen – oder per Reply frei antworten.</i>")
        buttons = [[{"text": f"{f['nr']}: {o['k']}{' ⭐' if o['k'] == f['empfehlung'] else ''}",
                     "callback_data": f"qa|{p['project']}|{wid}|{f['nr']}|{o['k']}"} for o in f["optionen"]] for f in fragen]
        if any(f["empfehlung"] for f in fragen):
            buttons.append([{"text": tr("✅ Alle Empfehlungen ⭐"), "callback_data": f"accept|{p['project']}|{wid}"}])
        set_mem(p, wid, tg_fragen=[{"nr": f["nr"], "empfehlung": f["empfehlung"],
                                    "optionen": {o["k"]: o["name"] for o in f["optionen"]}} for f in fragen],
                tg_antworten={})
    else:   # Kommentar nicht nach Vorlage: gekürzt, ohne Pfade/Code
        body = f"{kopf}\n\n{esc(kurz_fuer_handy(text, 700))}\n\n" + tr("<i>Per Reply antworten oder die Vorschläge übernehmen.</i>")
        buttons = [[{"text": tr("✅ Vorschläge übernehmen"), "callback_data": f"accept|{p['project']}|{wid}"}]]
        set_mem(p, wid, tg_fragen=None, tg_antworten={})
    sent = notify(body, buttons)
    if not sent:
        return {}
    with locked_json("questions") as qd:
        for chat, msg in sent.items():
            qd[f"{notify_bot_name(p['project'])}:{chat}:{msg}"] = {"project": p["project"], "wid": wid}
    set_mem(p, wid, notified_question=cid)
    return sent


def board_notifications(cfg, all_items):
    for p in cfg["projects"]:
        with projekt_kontext(p["project"]):
            _board_notifications_projekt(cfg, p, all_items)


def _board_notifications_projekt(cfg, p, all_items):
    if True:
        for it in all_items.get(p["project"], []):
            wid, st = it["id"], it["fields"]["System.State"]
            m = mem(p, wid)
            if has_tag(it, "needs-human"):
                notify_questions(p, it)
            if not has_tag(it, "blocked") and m.get("notified_blocked"):
                set_mem(p, wid, notified_blocked=False)
            if st == "In Review" and is_host_owned(it):
                set_mem(p, wid, watching=True)
        seen = {it["id"] for it in all_items.get(p["project"], [])}
        for key, m in list(read_json("items").items()):
            proj, wid = key.rsplit("#", 1)
            if proj != p["project"] or not m.get("watching") or int(wid) in seen:
                continue
            it = ado.item(proj, int(wid))
            if it["fields"]["System.State"] == "Closed":
                notify(tr("🎉 <b>Erledigt</b> · {projekt} · {item}\n{titel}", projekt=esc(proj), item=item_link(proj, wid),
                          titel=esc(title(it))))
                push_recent(f"✅ {proj} AB#{wid} gemerged")
                journal("gemerged", projekt=proj, item=int(wid), runden=m.get("review_round"))
                if not (sitzung.aktiv(load_config()) and sitzung.gemerged(sys.modules[__name__], p, int(wid), title(it))):
                    queue_lernen(proj, int(wid), title(it))
            set_mem(p, int(wid), watching=False)


def daily_summary(cfg, all_items):
    hour = cfg.get("daily_summary_hour", 7)
    today = datetime.now().strftime("%Y-%m-%d")
    st = read_json("status")
    if datetime.now().hour < hour or st.get("summary_sent") == today:
        return
    # Oben, was den Menschen braucht; Kennzahlen und still Erledigtes eingeklappt (hostlib.kompakt)
    projekte, warten = [], 0
    for p in cfg["projects"]:
        closed = ado.erledigt_seit_ids(p["project"], 1)
        items = all_items.get(p["project"], [])
        wait = [i for i in items if has_tag(i, "needs-human") or (has_tag(i, "blocked") and wartet_auf_mensch(p, i))]
        work = [i for i in items if i["fields"]["System.State"] in ("Planning", "Active", "In Review")]
        ready = [i for i in items if i["fields"]["System.State"] == "Ready for Agent"]
        warten += len(wait)
        projekte.append(tr("<b>{projekt}</b>: {erledigt} erledigt · {arbeit} in Arbeit · {bereit} bereit",
                           projekt=esc(p['project']), erledigt=len(closed), arbeit=len(work), bereit=len(ready))
                        + (" · " + tr("<b>{n} warten auf dich</b>", n=len(wait)) if wait else ""))
    lines = [tr("☀️ <b>Tagesbericht {datum}</b>", datum=f"{datetime.now():%d.%m.}") + " · "
             + (tr("<b>{n} warten auf dich</b>", n=warten) if warten else tr("nichts wartet auf dich"))] + projekte
    try:
        k = durchfluss_kennzahlen(24)
        lines.append(tr("Durchfluss 24 h: {done} Done · CI {laeufe} Läufe, Median {median} Min, {rot} rot · Reviews {reviews} "
                        "({bestanden} bestanden) · Konflikte selbst gelöst {konflikte}", done=k['done'], laeufe=k['ci_laeufe'],
                        median=k['ci_median_min'], rot=k['ci_rot'], reviews=k['reviews'], bestanden=k['review_pass'],
                        konflikte=k['konflikte_geloest']))
    except Exception as e:
        log(f"Tagesbericht Kennzahlen: {e!r}")
    try:
        still = hostlib.routine_zusammenfassung()
        if still:
            lines.append(still)
    except Exception as e:
        log(f"Tagesbericht Routine: {e!r}")
    notify("\n".join(lines))
    status_update(summary_sent=today)


# ================================================================ Jobs

def agent_id(kind):
    return f"{kind}/host-{datetime.now():%Y%m%d-%H%M%S}"


def logfile(p, wid, phase):
    return LOG_DIR / f"{datetime.now():%Y-%m-%d}" / f"{p['project']}-AB{wid}-{phase.lower()}-{datetime.now():%H%M%S}.log"


KLEINE_TYPEN = ("small-fix", "docs", "config", "test")


def plan_type(p, wid):
    _, t = latest_plan_comment(p, wid)
    m = re.search(r"aufgabentyp:\s*([a-z-]+)", t, re.I)
    return m.group(1).lower() if m else None


def choose_effort(cfg, p, wid, phase, model):
    eff = cfg.get("effort", {})
    if phase == "PLAN":
        return eff.get("PLAN", "high")
    if phase == "UMSETZUNG" and plan_type(p, wid) in KLEINE_TYPEN:
        return eff.get("UMSETZUNG_KLEIN", "low")
    return eff.get(phase, "medium")


def choose_model(cfg, p, wid, phase):
    if phase == "PLAN":
        return "opus"
    it = ado.item(p["project"], wid)
    for t in tags_of(it):
        if t.lower() in ("model:opus", "model:sonnet"):
            return t.split(":")[1].lower()
    m = mem(p, wid)
    # Eskalation gilt für höchstens max_opus_nacharbeit Opus-Läufe (Standard 1). November: Eskalierte Items liefen bis zu
    # vier Opus-Nacharbeiten (Hälfte der Claude-Kosten) und bestanden dadurch nicht schneller.
    if m.get("escalated") and int(m.get("opus_nacharbeiten") or 0) < cfg.get("max_opus_nacharbeit", 1):
        return "opus"
    if phase == "NACHARBEIT":
        return "sonnet"  # Regel 07: Nacharbeit auf Sonnet, außer eskaliert oder per Tag übersteuert
    for c in ado.comments(p["project"], wid, top=20):
        hit = re.search(r"umsetzung:\s*(sonnet|opus)", html_to_text(c.get("text", "")), re.I)
        if hit:
            return hit.group(1).lower()
    return "opus"  # Regel 07: fehlt der Modellplan, wird Opus eingesetzt


# ================================================================ Umsetzung mit Codex (27.11.)
# Ziel: Kosteneffizienz über beide Anbieter bei vollem Qualitätsanspruch. Kleine, gut abgesicherte Aufgabentypen setzt
# Codex (ChatGPT-Abo) um, solange dessen Kontingent Luft hat; das Review macht dann Claude (anderer Hersteller, Grundsatz
# 6). Reviews haben am Codex-Kontingent Vorrang: Über den Schwellen setzt wieder Sonnet um, Codex prüft.
CODEX_UMSETZUNG_STANDARD = {"aktiv": True, "typen": ["docs", "config", "test", "small-fix"], "modell": None,
                            "effort": "medium", "max_woche_pct": 50, "max_5h_pct": 60, "review": "sonnet/high"}


def codex_umsetzung_cfg(cfg):
    return dict(CODEX_UMSETZUNG_STANDARD, **(cfg.get("codex_umsetzung") or {}))


def codex_hat_luft(cfg):
    """Codex-Kontingent mit Reserve für Reviews? Ohne Angaben (noch kein Lauf) gilt: ja, solange kein Limit gesetzt ist."""
    if is_limited("codex"):
        return False
    c = codex_umsetzung_cfg(cfg)
    fenster = ((usage().get("codex") or {}).get("fenster") or {})
    woche = (fenster.get("seven_day") or (0, None))[0]
    fuenf = (fenster.get("five_hour") or (0, None))[0]
    return woche < c["max_woche_pct"] and fuenf < c["max_5h_pct"]


def umsetzer_wahl(cfg, p, wid, phase, model):
    """'codex', wenn Codex statt des gewählten Claude-Modells umsetzen soll, sonst None. Nie bei Opus (Plan oder
    Eskalation hat Stärke verlangt), nie gegen einen Modell-Tag, nur für die konfigurierten Aufgabentypen."""
    c = codex_umsetzung_cfg(cfg)
    if not c["aktiv"] or phase not in ("UMSETZUNG", "NACHARBEIT") or model != "sonnet":
        return None
    if any(t.lower().startswith("model:") for t in tags_of(ado.item(p["project"], wid))):
        return None
    m = mem(p, wid)
    if m.get("escalated"):
        return None
    if phase == "NACHARBEIT" and m.get("last_model") not in ("codex", None):
        return None                        # Claude hat umgesetzt → Claude bessert nach, Codex bleibt Prüfer
    if plan_type(p, wid) not in c["typen"]:
        return None
    return "codex" if codex_hat_luft(cfg) else None


CODEX_DEV_HINWEIS = """

## Hinweis des Dispatchers: Umsetzung mit Codex
Du setzt dieses Item als Codex um. Regeln, Plan und Maßstab sind unverändert. Claude-spezifische Werkzeuge (Subagent
`recherche`, Task-Tool) gibt es hier nicht: Lies gezielt nur die Dateien, die du änderst, und deren direktes Umfeld; lange
Ausgaben über `pruefe`. Das Review macht danach Claude. Beende deine letzte Nachricht mit genau einem der Ergebnisse
NO_WORK, PLANNED, WAITING_FOR_HUMAN, BLOCKED oder HANDED_OVER in der letzten Zeile.
"""


def parse_codex_result(letzte):
    try:
        result = Path(letzte).read_text(errors="replace")
    except OSError:
        return None, "", True
    for line in reversed([l.strip() for l in result.strip().splitlines() if l.strip()]):
        tok = line.strip("`* ").split(" ")[0]
        if tok in OUTCOMES:
            return tok, result, False
    return None, result, False


def parse_claude_result(log_path):
    result, is_error = "", False
    try:
        for line in log_path.read_text(errors="replace").splitlines():
            if line.startswith("{") and '"type":"result"' in line.replace(" ", ""):
                try:
                    ev = json.loads(line)
                    result, is_error = ev.get("result") or "", bool(ev.get("is_error"))
                except json.JSONDecodeError:
                    pass
    except FileNotFoundError:
        pass
    outcome = None
    for line in reversed([l.strip() for l in result.strip().splitlines() if l.strip()]):
        tok = line.strip("`* ").split(" ")[0]
        if tok in OUTCOMES:
            outcome = tok
            break
    return outcome, result, is_error


def journal_usage(p, wid, phase, model, effort, log_path):
    """Verbrauch eines Claude-Laufs ins Journal (Tokens, Züge, API-Gegenwert) – Grundlage für den Wochenbericht."""
    ev, subagenten = None, 0
    try:
        for line in log_path.read_text(errors="replace").splitlines():
            if line.startswith("{") and '"type":"result"' in line.replace(" ", ""):
                ev = json.loads(line)
            elif '"name":"Task"' in line or '"name":"Agent"' in line:
                subagenten += 1
    except (FileNotFoundError, json.JSONDecodeError):
        pass
    if ev:
        u = ev.get("usage") or {}
        journal("verbrauch", projekt=p["project"], item=wid, phase=phase, modell=model, effort=effort,
                zuege=ev.get("num_turns"), dauer_min=round((ev.get("duration_ms") or 0) / 60000, 1),
                cache_read=u.get("cache_read_input_tokens"), cache_write=u.get("cache_creation_input_tokens"),
                output=u.get("output_tokens"), api_gegenwert_usd=round(ev.get("total_cost_usd") or 0, 2),
                subagenten=subagenten)


def log_tail(path, n=40):
    try:
        return "\n".join(path.read_text(errors="replace").splitlines()[-n:])
    except FileNotFoundError:
        return ""


def mark_blocked(p, wid, reason, log_path=None, art="dispatcher"):
    """art: dispatcher (Absturz, Zeitlimit, Wächter), fortschritt (Phase ohne Fortschritt), mensch (/stopp), agent.
    Die Blocker-Prüfung nimmt das Item je nach Art automatisch wieder auf (siehe blocker_pruefung)."""
    try:
        if ado.item(p["project"], wid)["fields"]["System.State"] in ("Closed", "Removed"):
            log(f"AB#{wid} ist abgeschlossen – nicht blockiert ({str(reason)[:80]})")
            return
        if mem(p, wid).get("blocked_grund") == str(reason)[:200] and has_tag(ado.item(p["project"], wid), "blocked"):
            return  # gleicher Grund schon gemeldet – keine Kommentar-Flut
        set_mem(p, wid, blocked_grund=str(reason)[:200], blocked_art=art, blocked_seit=jetzt_iso())
        ado.set_tags(p["project"], wid, add=["blocked"])
        ado.add_comment(p["project"], wid, f"**⛔ Agent-Host: Job abgebrochen**\n\n{reason}\n\n"
                        f"Protokoll auf dem Host: `{log_path}`" if log_path else reason)
    except Exception as e:
        log(f"blocked setzen fehlgeschlagen: {e}")


def set_running(job, **kw):
    with running_lock:
        k = run_key(job)
        if k in running:
            running[k].update(kw)
    if IM_JOB_PROZESS:
        info_schreiben(k, **kw)           # der Dispatcher übernimmt Modell, Log und Fortschritt in /status
        return
    if "model" in kw:
        publish_status()                  # Modell (Abo oder API·…) sofort in /status und im VS-Code-Monitor


def pr_oder_none(p, pr_id, wid=None):
    """PR abrufen; eine verwaiste Verknüpfung (PR gelöscht → 404) liefert None statt den ganzen Job abzubrechen."""
    try:
        return ado.pr(p["project"], p["repo_id"], pr_id)
    except RuntimeError as e:
        log(f"AB#{wid}: verknüpfter PR {pr_id} nicht abrufbar – übersprungen ({str(e)[:80]})")
        return None


def nacharbeit_branch(p, wid):
    for pr_id in reversed(linked_pr_ids(ado.item(p["project"], wid), p["repo_id"])):
        pr = pr_oder_none(p, pr_id, wid)
        if pr and pr.get("status") == "active" and not pr["sourceRefName"].startswith("refs/heads/agenten/"):
            return pr["sourceRefName"].replace("refs/heads/", "")
    return None


BASE_DIR = Path(__file__).resolve().parent


# ---------------------------------------------------------------- Fortsetzen statt neu beginnen
# 2026-11-23, ein Item: Die Umsetzung lief 2 h (22 Dateien, 2640 Zeilen), wartete dabei mehrfach >10 Min. auf
# Vollumgebungs-Tests und lief ins Zeitlimit. Danach hätte der Neuversuch wieder bei origin/main begonnen – alle Arbeit
# verloren, derselbe Ablauf von vorn. Jetzt: Zwischenstand sichern, auf dem Feature-Branch fortsetzen, Zeitbudget im Prompt.

def arbeits_branch(p, wid):
    """Neuester noch nicht gemergter Feature-Branch des Items (lokal oder origin): (name, sha) oder (None, None)."""
    base = Path(os.path.expanduser(p["path"]))
    with REPO_LOCKS[str(base)]:
        git(base, "fetch", "-q", "--prune", "origin", check=False)
    out = git(base, "for-each-ref", "--sort=-committerdate", "--format=%(refname) %(objectname)",
              f"refs/heads/feature/{wid}-*", f"refs/remotes/origin/feature/{wid}-*",
              f"refs/heads/bug/{wid}-*", f"refs/remotes/origin/bug/{wid}-*", check=False).stdout
    for zeile in out.splitlines():
        ref, sha = zeile.split()
        if git(base, "merge-base", "--is-ancestor", sha, "origin/main", check=False).returncode == 0:
            continue                       # schon auf main (oder leer) – kein Fortsetzen nötig
        name = ref.replace("refs/heads/", "").replace("refs/remotes/origin/", "")
        return name, sha
    return None, None


def zwischenstand_sichern(p, wid, wt, grund):
    """Nach Zeitlimit/Hänger: geänderte versionierte Dateien committen (keine neuen, ungeprüften Dateien – Schutz vor
    Geheimnissen/Artefakten) und den Feature-Branch pushen. Liefert den Branch oder None."""
    br = git(wt, "branch", "--show-current", check=False).stdout.strip()
    if not br.startswith("feature/"):
        return None
    if git(wt, "status", "--porcelain", "--untracked-files=no", check=False).stdout.strip():
        git(wt, "add", "-u", check=False)
        git(wt, "commit", "-q", "--no-verify", "-m",
            f"Info von Agent: Zwischenstand ({grund}) – die Umsetzung wird fortgesetzt\n\nAB#{wid}", check=False)
    r = git(wt, "push", "-q", "origin", f"HEAD:refs/heads/{br}", check=False)
    gepusht = r.returncode == 0
    set_mem(p, wid, fortsetzen={"branch": br, "grund": grund, "zeit": jetzt_iso(), "gepusht": gepusht})
    journal("zwischenstand", projekt=p["project"], item=wid, branch=br, grund=grund, gepusht=gepusht)
    return br


FORTSETZUNG_HINWEIS = """
## Fortsetzung (Hinweis des Dispatchers)
Du bist auf dem Branch `{branch}`. Dort liegt bereits Arbeit an diesem Item aus einem früheren Lauf
({grund}). **Nicht neu anfangen.** Gibt es zu diesem Branch schon einen offenen PR, verwende ihn (aktualisieren, keinen
zweiten anlegen) und übergib ihn mit `State = In Review`. Vergleiche den Stand (`git log origin/main..HEAD`, `git diff origin/main --stat`) mit
dem Plan, mache beim ersten offenen Schritt weiter und übernimm Fertiges. Ist ein Commit „Zwischenstand“ dabei, prüfe
dessen Änderungen besonders, sie waren beim Abbruch evtl. unfertig. Branchname beibehalten.
"""

ZEITBUDGET_HINWEIS = """
## Zeitbudget (Hinweis des Dispatchers – harte Grenze)
Dieser Lauf wird um **{ende}** beendet (Zeitlimit {limit} Min.). Plane deine Arbeit danach:
- **Nach jedem abgeschlossenen Plan-Schritt committen und den Branch pushen.** Bei einem Abbruch geht so nichts verloren.
- Spätestens **{commit}**: alles committen und pushen. Spätestens **{pr}**: PR erstellen bzw. Nacharbeit übergeben, auch
  wenn Langläufer noch offen sind. Unter „Selbstprüfung“ steht dann, was lokal nicht lief; die CI führt die Suite aus.
- Tests mit Containern, Vollumgebung, E2E und Figma laufen **nicht lokal**, sondern in der CI.
- Keine Warteschleifen über das Bash-Zeitlimit hinaus. Ein Befehl, der ins 10-Minuten-Limit läuft, ist ein Signal zum
  Eingrenzen, nicht zum erneuten Warten.
"""


# ================================================================ Klärung vorab (Fragen nur in der Planung)
# Ziel: 24/7 autonom. Alle Fragen werden vor dem Bau geklärt; danach laufen Umsetzung, CI, Review und Merge ohne Rückfrage.
# Hat die Planung Fragen, geht das Ticket mit dem Label „klaerung“ zurück ins Backlog (State New). Der Mensch antwortet im
# Ticket und entfernt das Label; der Dispatcher stellt es dann selbst wieder auf „Ready for Agent“ und plant neu.
KLAERUNG_TAG = "klaerung"


def zur_klaerung(p, wid, titel):
    ado.set_tags(p["project"], wid, add=[KLAERUNG_TAG], remove=["needs-human"])
    ado.update_item(p["project"], wid, {"System.State": "New"})
    set_mem(p, wid, klaerung=True, klaerung_seit=jetzt_iso(), runs_PLAN=0)
    ado.add_comment(p["project"], wid, "**Agent-Host:** Vor dem Bau sind Fragen offen (siehe Plan oben). Bitte hier im "
                    "Ticket beantworten (z. B. `F1: A`, `F2: Empfehlung ok`) und danach das Label `klaerung` entfernen. "
                    "Das Ticket kommt dann automatisch wieder in die Planung – mit deinen Antworten, ohne weitere Rückfragen "
                    "beim Bau.")
    journal("klaerung", projekt=p["project"], item=wid)
    push_recent(f"❓ {p['project']} AB#{wid}: Klärung nötig (Backlog)")
    notify(tr("❓ <b>Klärung nötig</b> · {item}\n{titel}\nDie Fragen stehen im Ticket. Antworten dort, dann Label "
              "„klaerung“ entfernen – danach läuft es ohne Rückfragen durch.", item=item_link(p["project"], wid),
              titel=esc(titel[:80])), projekt=p["project"])


def klaerung_beantwortet(p, it):
    wid = it["id"]
    ado.set_tags(p["project"], wid, remove=["needs-human"])
    ado.update_item(p["project"], wid, {"System.State": "Ready for Agent"})
    set_mem(p, wid, klaerung=False, klaerung_beantwortet=jetzt_iso(), runs_PLAN=0)
    ado.add_comment(p["project"], wid, "**Agent-Host:** Label `klaerung` entfernt – Antworten werden übernommen, das Ticket "
                    "ist wieder in der Planung.")
    journal("klaerung_beantwortet", projekt=p["project"], item=wid)
    push_recent(f"✅ {p['project']} AB#{wid}: Klärung beantwortet – wieder in Planung")


ARBEITS_PHASEN = ("PLAN", "UMSETZUNG", "NACHARBEIT", "CI", "REVIEW", "KONFLIKT", "PLANCHECK", "VORAB")


def lernen_jetzt(cfg, jobs):
    """Lernen kostet Agentenzeit und erzeugt eigene PRs. Gebündelt (Standard): nur zur Lernstunde (nachts) oder wenn
    sonst nichts zu tun ist. lernen_takt: sofort stellt das alte Verhalten her (nach jedem Ticket)."""
    if cfg.get("lernen_takt", "gebuendelt") == "sofort":
        return True
    if datetime.now().hour == cfg.get("lern_stunde", 3):
        return True
    with running_lock:
        laeuft = any(r["job"].get("phase") in ARBEITS_PHASEN for r in running.values())
    return not laeuft and not any(j.get("phase") in ARBEITS_PHASEN for j in jobs)


PLAN_HINWEIS = """
## Planung für autonomen Durchlauf (Hinweis des Dispatchers)
1. **Berührte Bereiche (Pflicht):** Der Plan enthält genau eine Zeile
   `BEREICHE: <pfad>, <pfad>, …` mit allen Ordnern bzw. Dateien (relativ zum Repo), die die Umsetzung anlegt oder ändert.
   So konkret wie möglich: Feature-Ordner oder Datei, nie nur `src` oder ein ganzes Projekt. Schemaänderungen zusätzlich als
   `db:<tabelle>`. Sammeldateien (Lockfiles, `CLAUDE.md`, Paketversionen) nicht aufführen. Der Dispatcher legt daraus die
   Reihenfolge fest: Items mit überschneidenden Bereichen laufen nacheinander, sodass keine Merge-Konflikte entstehen.
2. **Alle Fragen jetzt – danach keine mehr:** Die Planung ist die einzige Stelle, an der der Mensch gefragt wird. Danach
   laufen Umsetzung, CI, Review und Merge ohne Rückfragen durch. Stelle deshalb **alle** offenen Fragen jetzt, gebündelt
   und vollständig (F1, F2, … mit Optionen und Empfehlung) – aber nur echte fachliche Entscheidungen, die du nicht aus
   Spec, Figma, Glossar oder bestehendem Code ableiten kannst und die teuer umkehrbar sind (Fachlogik, Recht/Datenschutz,
   Kosten, sichtbares Verhalten für Kunden). Dann `WAITING_FOR_HUMAN`: Das Ticket geht mit dem Label `klaerung` zurück
   ins Backlog, der Mensch antwortet im Ticket. Wurden Fragen bereits beantwortet (Kommentare), plane mit den Antworten.
   Alles andere entscheidest du selbst und hältst es im Plan unter **Annahmen** fest (je Annahme ein Satz mit
   Begründung). Dann `PLANNED`.
3. **Nur die Akzeptanzkriterien:** Plane, was sie verlangen – keine Härtungen, Werkzeuge oder Skripte darüber hinaus
   (Grundsatz 14). Sicherheit und Daten trotzdem immer bedenken.
4. **Größe:** Die Umsetzung muss in {limit} Minuten passen. Plane kleine Schritte mit je eigenem Commit. Langläufer-Tests
   (Container, Vollumgebung) laufen in der CI. Lokal reichen gezielte Tests.
5. **Aufteilung nach Zustimmung:** Hat der Mensch einer vorgeschlagenen Aufteilung zugestimmt, ist das die Freigabe der Teile.
   Lege jedes Teil als Story an (gleicher Parent, gleiche Tags und `Custom.AutonomyLevel` wie dieses Item, Tag
   `aus-aufteilung` zusätzlich, eigene Akzeptanzkriterien, Vorgänger-/Nachfolger-Links) und setze es danach **direkt auf
   `Ready for Agent`** – nie in `New` liegen lassen, sonst muss der Mensch ein zweites Mal freigeben.
"""


def zeitbudget_hinweis(cfg, phase):
    limit = cfg["timeouts_min"][phase]
    t0 = datetime.now()
    return ZEITBUDGET_HINWEIS.format(ende=f"{t0 + timedelta(minutes=limit):%H:%M}", limit=limit,
                                     commit=f"{t0 + timedelta(minutes=limit * 0.7):%H:%M}",
                                     pr=f"{t0 + timedelta(minutes=limit * 0.85):%H:%M}")
PRUEFE_HINWEIS = """

## Kurze Ausgaben (Hinweis des Dispatchers, Regel 07 Sparregeln 5–6)
Tests, Typprüfung, Lint und Builds **immer** über `pruefe <befehl>` ausführen, z. B. `pruefe pnpm typecheck` oder
`pruefe pnpm --filter @app/web test -- profilbild`. Du siehst nur Ergebnis, Fehlerstellen und die letzten Zeilen; die volle
Ausgabe liegt in einer Datei (bei Bedarf an den Subagenten `recherche` geben). Das vollständige Prüfskript führt danach die CI aus –
in der Selbstprüfung nur Build, Typprüfung, Lint/Format und die betroffenen **Unit-Tests**. **Nicht lokal:** Tests mit
Containern (Testcontainers, Aspire, Authentik), Volltest der Umgebung, E2E- und Figma-Tests – sie laufen in der CI. Lokal
liefen sie bei parallelen Agenten in Timeouts (2026-11-23).
"""

VORAB_HINWEIS = """

## Vorab-Review durch Codex (Hinweis des Dispatchers, Regel 03 Schritt 5a)
Bevor du den PR erstellst bzw. die Nacharbeit pushst, im Arbeitsverzeichnis ausführen (Bash-Zeitlimit 10 Minuten):
`python3 "{skript}" "{model}" "{wid}"`
Nimm neue Dateien vorher in Git auf. Behebe berechtigte BLOCKER/MAJOR in dieser Sitzung. **Höchstens zwei Vorab-Läufe
je Sitzung:** Nach dem zweiten Lauf behebst du nur noch BLOCKER, die ein Akzeptanzkriterium, Security oder Datenverlust
betreffen, und übergibst dann. Neue Befunde in Code, den du seit dem ersten Lauf nicht geändert hast, gehören als
Hinweis in die PR-Beschreibung, nicht in eine weitere Runde. Das Review prüft danach ohnehin. Übernimm die letzte Zeile
`VORAB: …` des letzten Laufs in die PR-Beschreibung unter Selbstprüfung.
(2026-11-23: Nacharbeiten liefen über 50 Min. in die dritte Vorab-Runde, jede fand Neues, nichts kam auf Done.)
"""

VORAB_ERSATZ = """
### Ersatzprüfung bei nicht verfügbarem Codex-Vorab-Review
Ist Codex gesperrt oder liefert die Prüfung für den aktuellen Stand kein gültiges Ergebnis, beauftrage vor PR-Erstellung
bzw. Push einen separaten, nur lesenden Claude-Subagenten. Gib ihm den vollständigen lokalen Diff gegen die gemeinsame
Basis mit origin/main einschließlich neuer Dateien, die Akzeptanzkriterien, den freigegebenen Plan und die Review-Checklisten.
Er prüft nach Maßstab C (04-review-agent.md: Grundlage und konkreter Fehlerablauf auf unserer Plattform) und meldet BLOCKER und MAJOR, ohne Dateien oder den PR zu ändern. Behebe berechtigte Befunde
in dieser Sitzung und wiederhole die Prüfung nach Änderungen für den übergebenen Stand. Ist kein Subagent verfügbar,
prüfe den vollständigen Diff selbst gegen dieselben Kriterien. Vermerke unter Selbstprüfung den Grund für den
Codex-Ausfall sowie Art und Ergebnis der Ersatzprüfung, ohne eine Codex-Zählzeile zu übernehmen.
"""


def vorab_hinweis(cfg, wid, phase):
    # Flow v2 (Grundsatz 14): ein Prüftor – CI und Review. Das Vorab-Review in der Sitzung führte zu Endlosrunden.
    if phase not in ("UMSETZUNG", "NACHARBEIT") or not cfg.get("vorab_in_sitzung", False):
        return ""
    if is_limited("codex"):
        return "\n\n## Codex-Vorab-Review ausstehend (Kontingentsperre)\n" + VORAB_ERSATZ
    return VORAB_HINWEIS.format(model=cfg.get("codex_model") or "gpt-6.2-sol",
                                skript=BASE_DIR / "bin" / "vorab-review.py", wid=wid) + VORAB_ERSATZ


SCREENSHOT_HINWEIS = """

## Screenshots für den Menschen (Hinweis des Dispatchers)
Betrifft deine Arbeit die Oberfläche **sichtbar** (Planung: UI-Varianten, über die der Mensch entscheiden soll; Umsetzung:
das Ergebnis), lege Screenshots im Ordner `{dir}` ab. Er liegt außerhalb von Git – **nie committen**.
- Höchstens 6 Bilder, PNG, Handy-Ansicht 390×844 (Desktop oder Hell/Dunkel nur, wenn es für die Entscheidung zählt).
- Dazu `{dir}/screenshots.json`: Liste von {{"datei": "…png", "titel": "kurz, was zu sehen ist", "zweck": "frage" | "ergebnis"}},
  das Wichtigste zuerst – nur die ersten 4 gehen aufs Handy, alle landen als Anhang im Work Item.
- Nur Demo- und Testdaten, keine echten personenbezogenen Daten. Keine Screenshots ohne sichtbare UI-Änderung.
- Werkzeug: Playwright aus dem Repo (siehe CLAUDE.md, z. B. die E2E- oder Screenshot-Skripte).
"""


def process_screenshots(cfg, p, wid, phase, folder, reply_to=None):
    """Bilder eines Jobs: alle als Anhang ans Work Item, die wichtigsten (max. telegram_max_bilder) als ein Album."""
    if not folder.exists():
        return
    try:
        manifest = json.loads((folder / "screenshots.json").read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        manifest = [{"datei": f.name, "titel": f.stem} for f in sorted(folder.iterdir())]
    import hashlib
    gesendet = set(mem(p, wid).get("bilder_hashes", []))
    bilder = []
    for e in manifest:
        f = folder / str(e.get("datei", ""))
        if f.suffix.lower() in BILD_ENDUNGEN and f.is_file() and f.stat().st_size < 10_000_000:
            h = hashlib.sha256(f.read_bytes()).hexdigest()
            if h not in gesendet:
                bilder.append((f, str(e.get("titel") or f.stem)[:200], h))
                gesendet.add(h)
    bilder = bilder[:cfg.get("max_bilder_je_job", 12)]
    if not bilder:
        return
    for f, t, _ in bilder:
        try:
            ado.attach_file(p["project"], wid, f, f"{PHASE_LABEL[phase]}: {t}")
        except Exception as e:
            log(f"Anhang {f.name} fehlgeschlagen: {e}")
    set_mem(p, wid, bilder_hashes=sorted(gesendet))
    n = cfg.get("telegram_max_bilder", 4)
    zeigen, rest = bilder[:n], len(bilder) - n
    kopf = (f"🖼 {tr(PHASE_LABEL[phase])} · {esc(p['project'])} · {item_link(p['project'], wid)}"
            + ("\n" + tr("<i>+{n} weitere im Work Item (Anhänge)</i>", n=rest) if rest > 0 else ""))
    album = [(str(f), (kopf + "\n" if i == 0 else "") + f"{i + 1}/{len(zeigen)}: {esc(t)}")
             for i, (f, t, _) in enumerate(zeigen)]
    tg = Telegram(cfg, p["project"])
    for chat in tg.chats:
        send_album(tg, album, chat, reply_to=(reply_to or {}).get(chat))
    push_recent(f"🖼 {p['project']} AB#{wid}: {len(bilder)} Screenshot(s)")


def job_claude(cfg, job):
    p, wid, phase = job["project"], job["wid"], job["phase"]
    max_r = cfg.get("max_review_rounds", 3)
    konflikt = bool(job.get("konflikt"))   # Review bestanden, nur Merge-Konflikt mit main: keine Review-Runde
    if phase == "NACHARBEIT" and not konflikt and mem(p, wid).get("review_round", 0) >= max_r:
        escalate_to_human(p, wid, job["title"], f"{max_r} Review-Runden ohne Bestehen")
        return
    runs = mem(p, wid).get(f"runs_{phase}", 0) + 1
    if runs > cfg.get("max_runs_per_phase", 4):
        mark_blocked(p, wid, f"{PHASE_LABEL[phase]} wurde {runs - 1}-mal ohne Fortschritt gestartet.", art="fortschritt")
        set_mem(p, wid, **{f"runs_{phase}": 0})
        return
    branch = nacharbeit_branch(p, wid) if phase == "NACHARBEIT" else None
    if konflikt:
        branch = job["pr"]["sourceRefName"].replace("refs/heads/", "")
    ref = f"origin/{branch}" if branch else "origin/main"
    fortsetzung = None
    if phase == "UMSETZUNG":
        fb, sha = arbeits_branch(p, wid)
        if fb:
            branch, ref = fb, sha
            fortsetzung = (mem(p, wid).get("fortsetzen") or {}).get("grund") or "früherer Lauf"
    gesichert = None
    with worktree(p, ref, f"AB{wid}", branch=branch) as wt:
        prompt_src = fill((wt / ".agent-rules" / "prompts" / "dev-agent.md").read_text(), p)
        if (wt / ".agent-rules" / "STAND.md").exists():
            prompt_src += "\n\n## Wirksamer Regelstand (Regel 10)\n" + (wt / ".agent-rules" / "STAND.md").read_text() + \
                "Nenne diesen Stand im Entwicklungsplan bzw. in der PR-Beschreibung.\n"
        if "$MODE" not in prompt_src:
            notify(tr("⚠️ Das Regelwerk im Repo ist noch auf dem alten Stand (Pipeline-Betrieb). Bitte den Regel-PR mergen. "
                      "Dispatcher pausiert."))
            with locked_json("control") as c:
                c["paused"] = True
            return
        set_mem(p, wid, **{f"runs_{phase}": runs})
        weg = backend(cfg, "claude")
        if weg is None:                   # Abo im Limit und kein Fallback: warten, zählt nicht als Versuch
            set_mem(p, wid, **{f"runs_{phase}": runs - 1})
            return
        if phase in ("UMSETZUNG", "NACHARBEIT"):
            board_spalte(p, wid, "In Development")   # „Planned“ → „In Development“: erst jetzt wird daran gearbeitet
        if weg == "api":
            model, effort = api_wahl(cfg, p, wid, phase)
        else:
            model = choose_model(cfg, p, wid, phase)
            # Engpass: hängen viele Items an diesem → stärkeres Modell. Standard aus (27.11.: brachte keine schnellere
            # Abnahme, nur Opus-Nacharbeiten); einschalten mit engpass_opus_ab: <Anzahl Nachfolger>.
            if (model == "sonnet" and phase in ("UMSETZUNG", "NACHARBEIT") and cfg.get("engpass_opus_ab")
                    and job.get("engpass", 0) >= cfg["engpass_opus_ab"]
                    and not has_tag(ado.item(p["project"], wid), "model:sonnet")):
                model = "opus"
                if not mem(p, wid).get("engpass_opus"):
                    set_mem(p, wid, engpass_opus=True)
                    ado.add_comment(p["project"], wid, f"Modell: opus statt sonnet, Grund: Engpass "
                                    f"({job['engpass']} Items warten auf dieses Item).")
        aid = agent_id("dev-agent")
        prompt = prompt_src.replace("$WORK_ITEM_ID", str(wid)).replace("$MODE", phase).replace("$AGENT_ID", aid)
        art = ARTEFAKTE / f"{p['project']}-AB{wid}-{phase.lower()}-{datetime.now():%Y%m%d-%H%M%S}"
        art.mkdir(parents=True, exist_ok=True)
        prompt += SCREENSHOT_HINWEIS.format(dir=art)
        prompt += PRUEFE_HINWEIS
        prompt += ERKENNTNISSE_HINWEIS
        if phase == "PLAN":
            prompt += PLAN_HINWEIS.replace("{limit}", str(cfg["timeouts_min"].get("UMSETZUNG", 120)))
            if mem(p, wid).get("kette_text"):
                prompt += ("\n## Schnittstellen laut Ketten-Analyse (Hinweis des Dispatchers – verbindlich)\n"
                           "Die Ketten-Analyse hat festgelegt, was dieses Item für Nachfolger baut und von Vorgängern nutzt. "
                           "Plane genau so; weichst du ab, begründe es im Plan.\n\n" + mem(p, wid)["kette_text"] + "\n")
            vb, _ = arbeits_branch(p, wid)
            if vb:
                prompt += (f"\n## Vorhandene Arbeit (Hinweis des Dispatchers)\nAuf dem Branch `{vb}` liegt bereits Arbeit an diesem "
                           "Item (evtl. mit offenem PR). Plane auf dieser Basis: Was fehlt noch zu den Akzeptanzkriterien? "
                           "Die Umsetzung setzt dort fort, nicht von vorn.\n")
        if phase in ("UMSETZUNG", "NACHARBEIT"):
            prompt += zeitbudget_hinweis(cfg, phase)
            if cfg.get("klaerung_backlog", True):
                prompt += ("\n## Keine Rückfragen (Hinweis des Dispatchers)\nAlle Fragen wurden in der Planung geklärt. Stelle "
                           "jetzt **keine** Fragen an den Menschen und beende nicht mit `WAITING_FOR_HUMAN`: Entscheide "
                           "selbst im Sinne der Akzeptanzkriterien, des Plans und der Antworten im Ticket, und halte jede "
                           "Annahme in der PR-Beschreibung unter **Annahmen** fest.\n")
        if fortsetzung:
            prompt += FORTSETZUNG_HINWEIS.format(branch=branch, grund=fortsetzung)
        if phase in ("UMSETZUNG", "NACHARBEIT") and has_tag(ado.item(p["project"], wid), "direkt-merge"):
            prompt += ("\n## Direkt-Merge (Hinweis des Dispatchers – Anweisung eines Menschen)\n"
                       "Dieses Item wird ohne CI und Review gemergt. Schreibe und starte **keine Tests**, auch wenn ein "
                       "Akzeptanzkriterium Tests nennt – darauf wurde ausdrücklich verzichtet. Prüfe nur, dass der Code "
                       "syntaktisch korrekt ist (z. B. `bash -n` für Shell-Skripte, Build für Code). Dann PR und Übergabe.\n")
        if mem(p, wid).get("lotse_anleitung"):
            prompt += ("\n## Anleitung des Ticket-Lotsen (Hinweis des Dispatchers – verbindlich)\n"
                       "Das Ticket hing fest. Der Lotse hat entschieden, wie es weitergeht. Halte dich an diese Anleitung und "
                       "mache nichts darüber hinaus:\n\n" + mem(p, wid)["lotse_anleitung"] + "\n")
        prompt += vorab_hinweis(cfg, wid, phase)
        if phase == "NACHARBEIT":
            prompt += ("\n\n## Hinweis des Dispatchers\n"
                       + (f"Du bist bereits auf dem Branch `{branch}` (Stand von origin). " if branch else "")
                       + "Grund der Nacharbeit können offene PR-Threads (Review), ein Kommentar „CI rot "
                       "(Agent-Host)“ **oder** ein Kommentar „Vorab-Review (Agent-Host)“ im Work Item sein. Lies alles "
                       "und behebe alle Ursachen. "
                       "Hat der PR einen Merge-Konflikt mit `main`, führe `origin/main` in den Branch zusammen und löse "
                       "ihn ebenfalls.\n")
            if konflikt:
                prompt += (f"\n## Nur Merge-Konflikt (Hinweis des Dispatchers)\n"
                           f"Das Review für PR {job['pr']['pullRequestId']} ist **bestanden**, aber Auto-Complete kann nicht "
                           "mergen, weil der Branch mit `main` in Konflikt steht. Es gibt keine Review-Befunde zu beheben. "
                           "Aufgabe: `git fetch origin && git merge origin/main`, Konflikte fachlich korrekt lösen (beide "
                           "Änderungen erhalten, nichts von `main` verwerfen), Typprüfung, Lint und betroffene Tests über "
                           "`pruefe` ausführen, committen und auf denselben Branch pushen (kein Force-Push). Kein neuer PR. "
                           "State bleibt bzw. wird `In Review`. Kurzkommentar im Work Item, welche Dateien in Konflikt "
                           "standen → beende mit `HANDED_OVER`. CI und erneutes Review startet der Dispatcher.\n")
        if phase in FORTSCHRITT_PHASEN:
            fd = fortschritt_datei(job)
            fd.parent.mkdir(parents=True, exist_ok=True)
            fd.unlink(missing_ok=True)
            prompt += FORTSCHRITT_HINWEIS.format(datei=fd)
            set_running(job, fortschritt=str(fd))
        lp = logfile(p, wid, phase)
        umsetzer = umsetzer_wahl(cfg, p, wid, phase, model) if weg == "abo" else None
        if umsetzer == "codex":
            cu = codex_umsetzung_cfg(cfg)
            codex_modell = cu["modell"] or cfg.get("codex_model") or "gpt-6.2-sol"
            model, label = "codex", f"Codex·{codex_modell}"
            prompt += CODEX_DEV_HINWEIS
        else:
            label = f"API·{model}" if weg == "api" else model
        set_running(job, model=label, log=str(lp))
        if cfg.get("notify_job_start", True):
            notify(tr("▶️ {phase} ({modell}) · {projekt} · {item}\n{titel}", phase=tr(PHASE_LABEL[phase]), modell=label,
                      projekt=esc(p['project']), item=item_link(p['project'], wid), titel=esc(job['title'])))
        if umsetzer == "codex":
            effort = cu["effort"]
        elif weg == "abo":
            effort = choose_effort(cfg, p, wid, phase, model)
        set_running(job, model=f"{label}/{effort}")
        letzte = Path(str(lp) + ".antwort")
        if umsetzer == "codex":
            cmd = ["codex", "exec", "--dangerously-bypass-approvals-and-sandbox", "--skip-git-repo-check", "-C", str(wt),
                   "-m", codex_modell, "-c", f'model_reasoning_effort="{effort}"', "-o", str(letzte), "-"]
            rc, reason = run_logged(cmd, wt, lp, cfg["timeouts_min"][phase] * 60, env=node_env(), input_text=prompt)
        elif weg == "api":
            rc, reason = claude_api_lauf(cfg, phase, wt, lp, prompt, cfg["timeouts_min"][phase] * 60, model, effort,
                                         max_turns=cfg["max_turns"][phase], p=p, wid=wid)
        else:
            cmd = ["claude", "-p", prompt, "--model", model, "--effort", effort, "--dangerously-skip-permissions",
                   "--max-turns", str(cfg["max_turns"][phase]), "--output-format", "stream-json", "--verbose"]
            rc, reason = run_logged(cmd, wt, lp, cfg["timeouts_min"][phase] * 60, env=node_env())
        # Abo- bzw. API-Limit mitten in der Arbeit: Stand ebenfalls sichern. Der Job startet danach neu (API-Fallback bzw.
        # nach der Freigabe) und setzt auf dem Branch fort – ungesicherte Änderungen gingen sonst verloren (2026-11-23).
        limit = reason == "api_limit" or (rc not in (0, None) and not reason and LIMIT_RE.search(limit_text(log_tail(lp, 15))))
        if (reason in ("timeout", "stalled") or limit) and phase in ("UMSETZUNG", "NACHARBEIT"):
            try:
                gesichert = zwischenstand_sichern(p, wid, wt, "Zeitlimit" if reason == "timeout"
                                                  else "Hänger" if reason == "stalled" else "Kontingent-Limit")
            except Exception as e:
                log(f"Zwischenstand AB#{wid}: {e!r}")
    if umsetzer == "codex":
        outcome, result, is_error = parse_codex_result(letzte)
        journal("verbrauch", projekt=p["project"], item=wid, phase=phase, modell=f"codex/{codex_modell}", effort=effort,
                api_gegenwert_usd=0)
    else:
        outcome, result, is_error = parse_claude_result(lp)
        journal_usage(p, wid, phase, model, effort, lp)
    set_mem(p, wid, last_model=model)
    if phase == "NACHARBEIT" and model == "opus" and mem(p, wid).get("escalated"):
        set_mem(p, wid, opus_nacharbeiten=int(mem(p, wid).get("opus_nacharbeiten") or 0) + 1)
    if umsetzer == "codex" and outcome is None and LIMIT_RE.search(limit_text(result + "\n" + log_tail(lp, 15))):
        set_mem(p, wid, **{f"runs_{phase}": runs - 1})  # Codex im Limit: zählt nicht, nächster Lauf nimmt Sonnet
        limit_hit("codex", limit_text(result + "\n" + log_tail(lp, 15)), cfg)
        return
    log(f"{phase} AB#{wid}: rc={rc} reason={reason} outcome={outcome}")
    set_mem(p, wid, letztes_ergebnis=f"{phase}:{outcome or reason or ('rc' + str(rc))}")

    if reason == "api_limit":
        set_mem(p, wid, **{f"runs_{phase}": runs - 1})  # API streikt: zählt nicht als Fehlversuch, Job wartet
        return
    if reason == "stopped":
        mark_blocked(p, wid, "Per /stopp vom Menschen abgebrochen.", lp, art="mensch")
        notify(tr("⏹ Abgebrochen · {item}", item=item_link(p['project'], wid)))
        return
    if reason == "timeout":
        n = int(mem(p, wid).get("fortsetzungen") or 0)
        if gesichert and n < cfg.get("max_fortsetzungen", 2):
            # Stand ist gesichert: sofort fortsetzen statt 1 h blockiert warten und von vorn beginnen
            set_mem(p, wid, fortsetzungen=n + 1, **{f"runs_{phase}": runs - 1})
            ado.add_comment(p["project"], wid, f"**Agent-Host:** Zeitlimit {cfg['timeouts_min'][phase]} Min. erreicht. "
                            f"Zwischenstand auf `{gesichert}` gesichert, die {PHASE_LABEL[phase]} wird dort fortgesetzt "
                            f"(Fortsetzung {n + 1}/{cfg.get('max_fortsetzungen', 2)}).")
            push_recent(f"⏩ {p['project']} AB#{wid} Zeitlimit – wird auf dem Branch fortgesetzt")
            journal("fortsetzung", projekt=p["project"], item=wid, phase=phase, branch=gesichert, nummer=n + 1)
            return
        mark_blocked(p, wid, f"Zeitlimit {cfg['timeouts_min'][phase]} Min. überschritten ({PHASE_LABEL[phase]}).", lp)
        return
    if reason == "stalled":
        handle_stall(cfg, p, wid, phase, lp)
        set_mem(p, wid, **{f"runs_{phase}": runs - 1})
        return
    if weg == "abo" and outcome is None and (is_error or rc != 0) and LIMIT_RE.search(limit_text(result + "\n" + log_tail(lp, 15))):
        set_mem(p, wid, **{f"runs_{phase}": runs - 1})  # zählt nicht als Fehlversuch
        limit_hit("claude", limit_text(result + "\n" + log_tail(lp, 15)), cfg)
        return
    sent = {}
    if outcome == "WAITING_FOR_HUMAN" and phase == "PLAN" and cfg.get("klaerung_backlog", True):
        zur_klaerung(p, wid, job["title"])
    elif outcome == "WAITING_FOR_HUMAN":
        push_recent(f"❓ {p['project']} AB#{wid} wartet auf Antworten")
        sent = notify_questions(p, ado.item(p["project"], wid), force=True)
    elif outcome == "PLANNED":
        set_mem(p, wid, blocker_versuche=0, blocker_eskaliert=False, lotse_anleitung=None)
        push_recent(f"🧭 {p['project']} AB#{wid} geplant")
    elif outcome == "HANDED_OVER":
        set_mem(p, wid, runs_PLAN=0, runs_UMSETZUNG=0, runs_NACHARBEIT=0, blocker_versuche=0, blocker_eskaliert=False,
                fortsetzungen=0, fortsetzen=None, lotse_anleitung=None)
        prs = linked_pr_ids(ado.item(p["project"], wid), p["repo_id"])
        link = pr_link(p["project"], p["repo"], prs[-1]) if prs else "PR"
        notify(tr("📬 {pr} erstellt · {item}\n{titel}\nCI und Review folgen.", pr=link, item=item_link(p['project'], wid),
                  titel=esc(job['title'])))
        push_recent(f"📬 {p['project']} AB#{wid} PR erstellt")
    elif outcome == "BLOCKED":
        set_mem(p, wid, blocked_art="agent", blocked_seit=jetzt_iso())
        push_recent(f"⛔ {p['project']} AB#{wid} blockiert – Blocker-Prüfung übernimmt")
    elif outcome == "NO_WORK":
        pass
    else:
        mark_blocked(p, wid, f"Unerwartetes Ende des Dev-Agenten (Exit-Code {rc}). Letzte Ausgabe:\n\n```\n{result[-1500:]}\n```", lp)
    try:
        process_screenshots(cfg, p, wid, phase, art, reply_to=sent)
    except Exception as e:
        log(f"Screenshots AB#{wid}: {e!r}")


def ci_ref(p, pr, branch):
    """CI prüft das Merge-Ergebnis des PRs (PR-Stand + aktuelles main), nicht nur den Branch: Das landet nach dem Merge
    auf main, und Verbesserungen am CI-Skript auf main wirken sofort für alle offenen PRs (2026-11-23: alte Branches
    liefen sonst weiter mit Volltest und Figma-Vergleich). Ohne Merge-Ref (z. B. Konflikt) der Branch."""
    base = Path(os.path.expanduser(p["path"]))
    pid = pr["pullRequestId"]
    # origin/main immer mit holen: ci.sh vergleicht gegen die Merge-Basis mit origin/main. War origin/main veraltet,
    # zählten Änderungen anderer, längst gemergter PRs als eigene (24.11.: Klonprüfung und Selbsttests in fast jedem PR).
    haupt = "+refs/heads/main:refs/remotes/origin/main"
    if pr.get("mergeStatus") == "succeeded":
        with REPO_LOCKS[str(base)]:
            r = git(base, "fetch", "-q", "origin", f"+refs/pull/{pid}/merge:refs/pr-merge/{pid}", haupt, check=False)
            # ADO berechnet den Merge-Ref verzögert neu. Fehlt darin das aktuelle main, prüfte die CI einen alten Stand
            # (24.11.: ein PR ohne die Korrektur von ein PR → derselbe Vertragstest rot). Dann Branch + main selbst.
            frisch = r.returncode == 0 and git(base, "merge-base", "--is-ancestor", "refs/remotes/origin/main",
                                               f"refs/pr-merge/{pid}", check=False).returncode == 0
        if frisch:
            return f"refs/pr-merge/{pid}"
    with REPO_LOCKS[str(base)]:
        git(base, "fetch", "-q", "origin", haupt, check=False)     # getrennt: ein fehlender Branch darf main nicht verhindern
        git(base, "fetch", "-q", "origin", f"+refs/heads/{branch}:refs/remotes/origin/{branch}", check=False)
    return f"origin/{branch}"


def main_einmischen(wt):
    """CI auf dem Branch (Merge-Ref fehlt oder ist veraltet): origin/main lokal einmischen, damit die CI denselben Stand
    prüft, der nach dem Merge auf main landet. Bei Konflikt abbrechen und den Branch prüfen (Konflikt löst der Flow)."""
    r = git(wt, "-c", "user.name=Agent-Host", "-c", "user.email=agent-host@localhost", "merge", "--no-edit", "-q",
            "origin/main", check=False)
    if r.returncode != 0:
        git(wt, "merge", "--abort", check=False)
        return False
    return True


# ---------------------------------------------------------------- Doku-Konflikte selbst lösen
# Fast jeder PR ergänzt die Tabelle „Code-Namen“ in CLAUDE.md. Nach jedem Merge bekamen alle anderen offenen PRs einen
# Konflikt dort – Nacharbeit, CI (10–19 Min.), Review, und währenddessen der nächste Merge (2026-11-23: ein Item bestand das
# Review zweimal und hing weiter). Betrifft der Konflikt nur Markdown-Dateien, führt der Dispatcher beide Seiten zusammen
# (git merge-file --union) und übernimmt CI/Review des geprüften Stands. Code-Konflikte → Konflikt-Nacharbeit.

# Listen-Konflikte (2026-11-24): 11 von 13 Konflikten seit dem 23.11. lagen in Sammeldateien, an die jede Story
# anhängt (figma-states.ts, de.json, public-api.ts, AgentRulesDocumentationTests.cs). Beide Seiten fügen an derselben Stelle
# nur Zeilen ein – die Reihenfolge der Merges hilft dagegen nicht. Solche Stellen vereinigt der Dispatcher selbst (JSON:
# Schlüssel beider Seiten). Danach läuft die CI erneut; das Review des Stands davor gilt (nur bereits geprüfte Zeilen).
NIE_VEREINIGEN = ("package-lock.json", "yarn.lock", "pnpm-lock.yaml", "packages.lock.json")
NIE_VEREINIGEN_TEILE = ("/Migrations/", "ModelSnapshot.cs", ".Designer.cs")


def _json_vereinigen(basis, unsere, ihre):
    """Drei-Wege-Merge zweier JSON-Objekte: Schlüssel beider Seiten; derselbe Schlüssel unterschiedlich geändert → None."""
    if not all(isinstance(x, dict) for x in (basis, unsere, ihre)):
        return None
    erg = dict(unsere)
    for k, v in ihre.items():
        if k not in unsere:
            if k in basis and basis[k] != v:
                return None           # wir haben gelöscht, sie geändert
            if k not in basis:
                erg[k] = v
        elif unsere[k] != v:
            if k in basis and basis[k] == unsere[k]:
                erg[k] = v            # nur sie haben geändert
            elif k in basis and basis[k] == v:
                pass                  # nur wir haben geändert
            else:
                inner = _json_vereinigen(basis.get(k, {}), unsere[k], v)
                if inner is None:
                    return None
                erg[k] = inner
    for k in basis:
        if k not in ihre and k in erg and erg[k] == basis[k]:
            del erg[k]                # sie haben gelöscht, wir nicht geändert
    return erg


def json_konflikt(basis_txt, unsere_txt, ihre_txt):
    try:
        basis, unsere, ihre = (json.loads(t) if t.strip() else {} for t in (basis_txt, unsere_txt, ihre_txt))
    except json.JSONDecodeError:
        return None
    erg = _json_vereinigen(basis, unsere, ihre)
    if erg is None:
        return None
    if list(unsere) == sorted(unsere):
        erg = dict(sorted(erg.items()))
    m = re.search(r'\n([ \t]+)"', unsere_txt)
    einzug = m.group(1) if m else "  "
    return json.dumps(erg, ensure_ascii=False, indent=einzug) + ("\n" if unsere_txt.endswith("\n") else "")


def anhaenge_vereinigen(basis_txt, unsere_txt, ihre_txt):
    """Text-Drei-Wege-Merge, der nur Konflikte löst, an denen beide Seiten an derselben Stelle ausschließlich Zeilen
    EINGEFÜGT haben (Basisteil leer): unsere Zeilen, dann ihre (identische Blöcke einmal). Sonst None."""
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        pfade = []
        for name, inhalt in (("unsere", unsere_txt), ("basis", basis_txt), ("ihre", ihre_txt)):
            pf = Path(td) / name
            pf.write_text(inhalt)
            pfade.append(str(pf))
        r = subprocess.run(["git", "merge-file", "-p", "--diff3", *pfade], capture_output=True, text=True)
    if r.returncode < 0 or r.returncode > 127:
        return None
    aus, teil, puffer = [], None, {"u": [], "b": [], "i": []}
    for zeile in r.stdout.splitlines(keepends=True):
        if zeile.startswith("<<<<<<< ") or zeile.rstrip("\n") == "<<<<<<<":
            teil, puffer = "u", {"u": [], "b": [], "i": []}
        elif teil and (zeile.startswith("||||||| ") or zeile.rstrip("\n") == "|||||||"):
            teil = "b"
        elif teil and zeile.rstrip("\n") == "=======":
            teil = "i"
        elif teil and (zeile.startswith(">>>>>>> ") or zeile.rstrip("\n") == ">>>>>>>"):
            if "".join(puffer["b"]).strip():
                return None           # eine Seite hat bestehende Zeilen geändert → echter Konflikt
            aus += puffer["u"] + ([] if puffer["i"] == puffer["u"] else puffer["i"])
            teil = None
        elif teil:
            puffer[teil].append(zeile)
        else:
            aus.append(zeile)
    if teil:
        return None
    return "".join(aus)


def doku_konflikt_loesen(wt):
    """In der Arbeitskopie origin/main einmischen. Liefert 'sauber', 'doku' (nur Markdown-Konflikte vereinigt, committet),
    'listen' (auch Sammeldateien vereinigt, committet – CI muss erneut laufen) oder None (echter Konflikt im Code bzw.
    Rest-Marker → Merge abgebrochen)."""
    r = git(wt, "merge", "--no-edit", "-q", "origin/main", check=False)
    if r.returncode == 0:
        return "sauber"
    offen = git(wt, "diff", "--name-only", "--diff-filter=U", check=False).stdout.split()
    if not offen or any(Path(x).name in NIE_VEREINIGEN or any(t in "/" + x for t in NIE_VEREINIGEN_TEILE) for x in offen):
        git(wt, "merge", "--abort", check=False)
        return None
    nur_doku = all(x.endswith(".md") for x in offen)
    for datei in offen:
        teile = {name: git(wt, "show", f":{stufe}:{datei}", check=False) for stufe, name in ((1, "basis"), (2, "unsere"), (3, "ihre"))}
        if any(t.returncode != 0 for n, t in teile.items() if n != "basis"):
            git(wt, "merge", "--abort", check=False)
            return None            # gelöscht/umbenannt auf einer Seite
        b, u, i = (teile[n].stdout if teile[n].returncode == 0 else "" for n in ("basis", "unsere", "ihre"))
        if datei.endswith(".md"):
            import tempfile
            with tempfile.TemporaryDirectory() as td:
                pf = {}
                for name, inhalt in (("basis", b), ("unsere", u), ("ihre", i)):
                    pf[name] = Path(td) / name
                    pf[name].write_text(inhalt)
                erg = subprocess.run(["git", "merge-file", "-p", "--union", str(pf["unsere"]), str(pf["basis"]),
                                      str(pf["ihre"])], capture_output=True, text=True).stdout
        elif datei.endswith(".json"):
            erg = json_konflikt(b, u, i)
        else:
            erg = anhaenge_vereinigen(b, u, i)
        if erg is None or "<<<<<<<" in erg or ">>>>>>>" in erg:
            git(wt, "merge", "--abort", check=False)
            return None
        (Path(wt) / datei).write_text(erg)
        git(wt, "add", datei)
    art = "Doku" if nur_doku else "Listen"
    git(wt, "commit", "-q", "--no-edit", "-m",
        f"Info von Agent: {art}-Konflikt mit main automatisch zusammengeführt (beide Seiten erhalten)", check=False)
    return "doku" if nur_doku else "listen"


def job_doku_konflikt(cfg, job):
    p, pr, wid = job["project"], job["pr"], job["wid"]
    pid = pr["pullRequestId"]
    set_mem(p, wid, **{f"dokukonflikt_pr_{pid}": _head(pr)})     # je Stand nur ein Versuch
    branch = pr["sourceRefName"].replace("refs/heads/", "")
    lp = logfile(p, wid, "KONFLIKT")
    set_running(job, log=str(lp), model="git")
    with worktree(p, f"origin/{branch}", f"PR{pid}-konflikt", branch=branch) as wt:
        ergebnis = doku_konflikt_loesen(wt)
        if ergebnis:
            git(wt, "push", "-q", "origin", f"HEAD:refs/heads/{branch}")
            neu = git(wt, "rev-parse", "HEAD").stdout.strip()
            # doku: CI und Review des Stands davor gelten; listen: Review gilt, die CI läuft erneut
            schluessel = "listenkonflikt_ok_pr" if ergebnis == "listen" else "dokukonflikt_ok_pr"
            set_mem(p, wid, **{f"{schluessel}_{pid}": neu})
    journal("doku_konflikt", projekt=p["project"], item=wid, pr=pid, ergebnis=ergebnis or "Code-Konflikt → Nacharbeit")
    if ergebnis:
        push_recent(f"🔀 {p['project']} AB#{wid}: {'Listen' if ergebnis == 'listen' else 'Doku'}-Konflikt mit main selbst gelöst")


def pr_stand(p, pr_id, iteration):
    """Letzter Stand der eigenen Statusmeldungen (ci, review, …) für genau diese Iteration des PRs."""
    sts = [s for s in ado.pr_statuses(p["project"], p["repo_id"], pr_id)
           if s.get("context", {}).get("genre") == "bee-agent" and s.get("iterationId") == iteration]
    stand = {}
    for s in sorted(sts, key=lambda s: s["id"]):
        stand[s["context"]["name"]] = s.get("state", "notSet")
    return stand


def job_ci(cfg, job):
    p, pr, it_id, wid = job["project"], job["pr"], job["iteration"], job["wid"]
    branch = pr["sourceRefName"].replace("refs/heads/", "")
    lp = logfile(p, wid or 0, "CI")
    set_running(job, log=str(lp))
    ado.post_status(p["project"], p["repo_id"], pr["pullRequestId"], "ci", "pending", "CI läuft auf dem Agent-Host", it_id)
    env = node_env({"VITEST_MAX_WORKERS": str(cfg.get("vitest_workers", 4))})
    # Schnellprüfung im PR (Grundsatz: gleichmäßiger Fluss): nur Build und die Prüfungen des geänderten Bereichs. Die volle
    # CI läuft nachgelagert auf main (nacht_ci_faellig). Das CI-Skript des Projekts wertet CI_SCHNELL aus.
    if p.get("pr_ci", cfg.get("pr_ci", "schnell")) == "schnell":
        env["CI_SCHNELL"] = "1"
    # Nach Nacharbeit: teure Schritte (Volltest, Figma, E2E) nur, wenn sich seit dem letzten grünen Lauf dieses PRs etwas
    # in ihren Pfaden geändert hat (scripts/ci.sh wertet CI_SINCE aus; günstige Prüfungen laufen immer).
    gruen = (mem(p, wid).get(f"ci_gruen_pr_{pr['pullRequestId']}") if wid else None)
    if gruen and gruen != _head(pr):
        env["CI_SINCE"] = gruen
    env.pop("CI", None)
    ref = ci_ref(p, pr, branch)
    pid = pr["pullRequestId"]
    with worktree(p, ref, f"PR{pid}-ci") as wt:
        if ref.startswith("origin/") and not main_einmischen(wt):
            # main lässt sich nicht einmischen: CI auf dem alten Branch wäre sinnlos rot (24.11.: ein Item bei jeder
            # Änderung auf main nach 6 s rot). Doku-/Listen-Konflikt selbst lösen und pushen, sonst Konflikt-Nacharbeit.
            erg = doku_konflikt_loesen(wt)
            if erg in ("doku", "listen", "sauber"):
                git(wt, "push", "-q", "origin", f"HEAD:refs/heads/{branch}")
                ado.post_status(p["project"], p["repo_id"], pid, "ci", "notSet",
                                "main eingemischt (Konflikt in Doku/Listen selbst gelöst) – CI läuft für den neuen Stand", it_id)
                journal("ci_konflikt_geloest", projekt=p["project"], item=wid, pr=pid, ergebnis=erg)
                push_recent(f"🔀 {p['project']} PR {pid}: Konflikt mit main vor der CI selbst gelöst")
                return
            ado.post_status(p["project"], p["repo_id"], pid, "ci", "failed",
                            "Merge-Konflikt mit main im Code – Konflikt-Nacharbeit", it_id)
            journal("ci_konflikt_nacharbeit", projekt=p["project"], item=wid, pr=pid)
            if wid and sitzung.aktiv(cfg) and sitzung.nachbessern(sys.modules[__name__], p, wid, "## Merge-Konflikt mit main\n"
                                                                  "`main` ist eingemischt – Konflikte im Code fachlich korrekt lösen, committen."):
                return
            if wid:
                ado.add_comment(p["project"], wid, "**Merge-Konflikt mit `main` (Agent-Host):** Die CI kann `origin/main` "
                                "nicht einmischen – Konflikt im Code. Nacharbeit: `origin/main` hineinmergen, beide Seiten "
                                "erhalten, betroffene Tests, pushen.")
                ado.update_item(p["project"], wid, {"System.State": "Active"})
                ado.set_tags(p["project"], wid, add=["changes-requested"])
            return
        rc, reason = run_logged(["bash", p["ci"]], wt, lp, cfg["timeouts_min"]["CI"] * 60, env=env)
    if reason == "stalled":
        ado.post_status(p["project"], p["repo_id"], pr["pullRequestId"], "ci", "notSet", "Wächter: hing, wird wiederholt", it_id)
        handle_stall(cfg, p, wid, "CI", lp)
        return
    if rc == 0 and not reason:
        ado.post_status(p["project"], p["repo_id"], pr["pullRequestId"], "ci", "succeeded", "Alle Prüfungen grün", it_id)
        if wid and _head(pr):
            set_mem(p, wid, **{f"ci_gruen_pr_{pr['pullRequestId']}": _head(pr)})
        push_recent(f"🟢 {p['project']} PR {pr['pullRequestId']} CI grün")
        main_rot_gruen(p, pr["pullRequestId"])
        # Review lief parallel und ist schon bestanden → jetzt mergen lassen
        if pr_stand(p, pr["pullRequestId"], it_id).get("review") == "succeeded":
            ado.set_autocomplete(p["project"], p["repo_id"], pr["pullRequestId"])
            if wid:
                board_spalte(p, wid, "Pull Request")
            notify(tr("✅ CI grün, Review bestanden · {pr}", pr=pr_link(p['project'], p['repo'], pr['pullRequestId']))
                   + (f" · {item_link(p['project'], wid)}" if wid else "") + "\n" + tr("Merge per Auto-Complete."))
        return
    desc = "Zeitlimit überschritten" if reason == "timeout" else "abgebrochen" if reason == "stopped" else "Prüfungen fehlgeschlagen"
    sig = ci_signatur(lp) if not reason else None
    if wid and sig and main_rot_pruefen(cfg, p, pr, wid, sig, lp):
        # Gleicher Fehler wie in anderen PRs: main ist kaputt, nicht dieser PR → keine Nacharbeit (Durchfluss-Wächter)
        ado.post_status(p["project"], p["repo_id"], pr["pullRequestId"], "ci", "failed",
                        f"main rot ({sig[:80]}) – CI läuft nach der Korrektur auf main neu", it_id)
        return
    ado.post_status(p["project"], p["repo_id"], pr["pullRequestId"], "ci", "failed", desc, it_id)
    if not wid or reason == "stopped":
        return
    if sitzung.aktiv(cfg) and sitzung.ci_ergebnis(sys.modules[__name__], p, wid, f"{desc}\n{log_tail(lp, 60)}"):
        notify(tr("🔴 CI rot · {pr} · {item}\nNacharbeit folgt.", pr=pr_link(p['project'], p['repo'], pr['pullRequestId']),
                  item=item_link(p['project'], wid)))
        return
    n = mem(p, wid).get("ci_failures", 0) + 1
    set_mem(p, wid, ci_failures=n)
    ado.add_comment(p["project"], wid, f"**🔴 CI rot (Agent-Host), Versuch {n}**\n\n{desc}. Letzte Zeilen:\n\n```\n{log_tail(lp, 40)[-3000:]}\n```")
    ado.update_item(p["project"], wid, {"System.State": "Active"})
    ado.set_tags(p["project"], wid, add=["changes-requested"])
    if n >= 2:
        escalate(p, wid, "CI zweimal rot")
    if n >= 3 and lotse_anfordern(p, wid, job.get("title", ""), f"CI {n}-mal rot", "ci"):
        return
    notify(tr("🔴 CI rot · {pr} · {item}\nNacharbeit folgt.", pr=pr_link(p['project'], p['repo'], pr['pullRequestId']),
              item=item_link(p['project'], wid)))


def escalate(p, wid, why):
    m = mem(p, wid)
    if m.get("escalated") or m.get("last_model") == "opus":
        return
    set_mem(p, wid, escalated=True)
    ado.set_tags(p["project"], wid, add=["model-escalated"])
    ado.add_comment(p["project"], wid, f"Modell eskaliert: {m.get('last_model', 'sonnet')} → opus, Grund: {why}")


def tidy_threads(p, pr_id, verdict):
    """Policy „Kommentare aufgelöst“: Bericht des Review-Agenten schließen; bei bestandenem Review die übrigen
    eigenen Hinweise (MINOR/INFO) auf „Won't fix“ setzen. Threads von Menschen bleiben unberührt."""
    me = ado.me()["id"]
    for t in ado.pr_threads(p["project"], p["repo_id"], pr_id):
        cs = [c for c in t.get("comments", []) if c.get("commentType") == "text"]
        if t.get("isDeleted") or t.get("status") not in ("active", "pending") or not cs or cs[0]["author"]["id"] != me:
            continue
        if cs[0]["content"].lstrip().startswith("## 🔍 Agent-Review"):
            ado.set_thread_status(p["project"], p["repo_id"], pr_id, t["id"], "closed")
        elif verdict == "pass":
            ado.set_thread_status(p["project"], p["repo_id"], pr_id, t["id"], "wontFix")


def reset_human_vote(cfg, p, pr_id):
    """Entfernt die Stimme des menschlichen Pflicht-Reviewers und trägt ihn neu ein (Stimme 0, Pflicht)."""
    rid = p.get("mensch_reviewer_id") or cfg.get("mensch_reviewer_id")
    if not rid:
        raise RuntimeError("Für Agent + Review fehlt der menschliche Pflicht-Reviewer.")
    try:
        ado.reviewer_entfernen(p["project"], p["repo_id"], pr_id, rid)
    except RuntimeError:
        pass  # war nicht eingetragen
    ado.reviewer_setzen(p["project"], p["repo_id"], pr_id, rid, 0, True)
    journal("zustimmung_zurueckgesetzt", projekt=p["project"], pr=pr_id)


def menschliche_freigabe_noetig(item, cfg=None):
    """Bei älteren Spec-Syncs steht die Freigabe auch als Autonomie-Tag am Item. Ohne freigabe_aktiv nie."""
    if not freigabe_aktiv(cfg if cfg is not None else load_config()):
        return False
    return item["fields"].get("Custom.AutonomyLevel") == "Agent + Review" or has_tag(item, "autonomy-agent-review")


def request_human_approval(cfg, p, wid, pr, rnd, rr):
    pr_id = pr["pullRequestId"]
    base = Path(os.path.expanduser(p["path"]))
    branch = pr["sourceRefName"].replace("refs/heads/", "")
    stat = git(base, "diff", "--shortstat", f"origin/main...origin/{branch}", check=False).stdout.strip()
    commits = git(base, "log", "--format=%s", f"origin/main..origin/{branch}", check=False).stdout.strip().splitlines()
    notify(tr("🙋 <b>Bitte freigeben</b> (Agent + Review) · {pr} · {item}\n<b>{titel}</b>\nReview bestanden in Runde {runde} · {stat}",
              pr=pr_link(p['project'], p['repo'], pr_id), item=item_link(p['project'], wid), titel=esc(pr['title']),
              runde=rnd, stat=esc(stat or '–')) + "\n"
           + (tr("Änderung: {aenderung}", aenderung=esc(rr.get('aenderung'))) + "\n" if rr.get("aenderung") else "")
           + "Commits:\n" + "\n".join(f"• {esc(c[:90])}" for c in commits[:8])
           + "\n\n" + tr("Deine frühere Zustimmung ist zurückgesetzt – gemerged wird erst, wenn du <b>diesen</b> Stand in ADO freigibst."))
    journal("freigabe_angefragt", projekt=p["project"], item=wid, pr=pr_id, runde=rnd)


def job_review(cfg, job):
    p, pr, it_id, wid = job["project"], job["pr"], job["iteration"], job["wid"]
    branch = pr["sourceRefName"].replace("refs/heads/", "")
    # Runden je PR zählen (ein Item kann mehrere PRs haben, z. B. den Erkenntnisse-PR des Lern-Jobs)
    lern_pr = pr["sourceRefName"].startswith("refs/heads/agenten/")
    # Runde = nicht bestandene Reviews + 1 (ein erneutes Review nach „bestanden“, z. B. nach Konflikt-Merge, zählt nicht)
    rnd = review_fehlrunden(p, wid, pr["pullRequestId"]) + 1 if wid else 1
    lp = logfile(p, wid or 0, "REVIEW")
    # Frischer Stand statt Schnappschuss der Abfrage: Ist genau diese Iteration schon bewertet oder ruht das Item (Lotse,
    # needs-human, blocked), nicht noch einmal prüfen. 28.11.: Die Abfrage hatte „pending“ gelesen, während Runde 2 lief;
    # 9 s nach deren Eskalation startete ein zweites Review desselben Stands, zählte als Runde 3 und eskalierte erneut.
    try:
        if wid and mem(p, wid).get(f"review_iter_pr_{pr['pullRequestId']}") == it_id:
            log(f"Review PR {pr['pullRequestId']}: Stand schon bewertet – übersprungen")
            journal("review_uebersprungen", projekt=p["project"], item=wid, pr=pr["pullRequestId"], grund="schon bewertet")
            return
        if wid and not lern_pr:
            it_akt = ado.item(p["project"], wid)
            if any(has_tag(it_akt, t) for t in ("lotse", "needs-human", "blocked")):
                log(f"Review PR {pr['pullRequestId']}: AB#{wid} ruht – übersprungen")
                journal("review_uebersprungen", projekt=p["project"], item=wid, pr=pr["pullRequestId"], grund="Item ruht")
                return
    except Exception as e:              # Prüfung ist Schutz, kein Muss – im Zweifel normal prüfen
        log(f"Review PR {pr['pullRequestId']}: Vorprüfung {e!r}")
    # Wer entwickelt, prüft nicht (Grundsatz 6): Hat Codex zuletzt umgesetzt, prüft Claude – auch wenn Codex frei ist.
    gegen_codex = bool(wid) and not lern_pr and mem(p, wid).get("last_model") == "codex"
    if gegen_codex:
        if is_limited("claude"):
            ado.post_status(p["project"], p["repo_id"], pr["pullRequestId"], "review", "notSet",
                            "wartet (Claude-Limit, Codex hat umgesetzt)", it_id)
            return
        weg = "unabhaengig"
        r_modell, _, r_effort = codex_umsetzung_cfg(cfg)["review"].partition("/")
        r_effort = r_effort or "high"
    else:
        weg = backend(cfg, "codex")
    if weg is None:
        return
    pruefer = f"Claude·{r_modell}/{r_effort}" if gegen_codex else "Codex" if weg == "abo" else "Claude·" + "/".join(ersatz_wahl(cfg, "REVIEW")) if weg == "claude" \
        else "API·" + "/".join(api_wahl(cfg, p, wid, "REVIEW"))
    startmodell = (cfg.get("codex_model") or "Codex") if weg == "abo" else pruefer
    set_running(job, model=startmodell, log=str(lp))
    if cfg.get("notify_job_start", True):
        notify(tr("▶️ Review ({pruefer}) · {projekt} · {pr}", pruefer=pruefer, projekt=esc(p['project']),
                  pr=pr_link(p['project'], p['repo'], pr['pullRequestId']))
               + (f" · {item_link(p['project'], wid)}" if wid else "") + f"\n{esc(job['title'])}")
    rr = {}
    with worktree(p, f"origin/{branch}", f"PR{pr['pullRequestId']}-review") as wt:
        prompt_src = fill((wt / ".agent-rules" / "prompts" / "review-agent.md").read_text(), p)
        if (wt / ".agent-rules" / "STAND.md").exists():
            prompt_src += "\n\n## Wirksamer Regelstand (Regel 10)\n" + (wt / ".agent-rules" / "STAND.md").read_text() + \
                "Nenne diesen Stand im Review-Bericht.\n"
        if "$ROUND" not in prompt_src:
            notify(tr("⚠️ Das Regelwerk im Repo ist noch auf dem alten Stand. Bitte den Regel-PR mergen. Dispatcher pausiert."))
            with locked_json("control") as c:
                c["paused"] = True
            return
        ci_logs = sorted(LOG_DIR.glob(f"*/{p['project']}-AB{wid}-ci-*.log"))
        prompt = (prompt_src.replace("$PR_ID", str(pr["pullRequestId"])).replace("$REPO", p["repo"])
                  .replace("$AGENT_ID", agent_id("review-agent")).replace("$ROUND", str(rnd))
                  .replace("$CI_LOG", str(ci_logs[-1]) if ci_logs else "(kein Protokoll)"))
        # Der ausgecheckte PR kann noch einen älteren Regelstand mit eigenen Work-Item-Übergängen enthalten.
        prompt += ("\n\n## Übergabe an den Dispatcher\n"
                   "Lies das Work Item nur. Ändere weder seinen State noch seine Tags und schreibe dort keine Kommentare. "
                   "Melde Nacharbeit oder Eskalation ausschließlich über review-result.json. "
                   "Der Dispatcher steuert die Nacharbeit und fragt bei einer Eskalation zuerst den Ticket-Lotsen.\n"
                   "Nenne bei Verweisen auf frühere Befunde die ursprüngliche Runde und verlinke den jeweiligen PR-Thread.\n")
        ado.post_status(p["project"], p["repo_id"], pr["pullRequestId"], "review", "pending", "Agent-Review läuft", it_id)
        cmd = ["codex", "exec", "--dangerously-bypass-approvals-and-sandbox", "--skip-git-repo-check", "-C", str(wt)]
        if cfg.get("codex_model"):
            cmd += ["-m", cfg["codex_model"]]
        cmd += ["-"]
        if gegen_codex:
            prompt += UNABHAENGIG_REVIEW_ZUSATZ.format(modell=r_modell, effort=r_effort) + ERSATZ_REVIEW_ZUSATZ
            rc, reason = claude_abo_lauf(cfg, wt, lp, prompt, cfg["timeouts_min"]["REVIEW"] * 60, r_modell, r_effort)
            label = pruefer
        else:
            rc, reason, label = codex_lauf(cfg, "REVIEW", cmd, wt, lp, cfg["timeouts_min"]["REVIEW"] * 60, prompt, p=p,
                                           wid=wid, zusatz=API_REVIEW_ZUSATZ)
        if label and label != startmodell:
            set_running(job, model=label)
        pruefer = label if label.startswith(("API·", "Claude·")) else "Codex"
        try:
            rr = json.loads((wt / "review-result.json").read_text())
        except (FileNotFoundError, json.JSONDecodeError):
            rr = {}
    verdict = rr.get("verdict")
    if verdict is None and reason in ("api_limit", "ersatz_limit"):
        ado.post_status(p["project"], p["repo_id"], pr["pullRequestId"], "review", "notSet",
                        "wartet (API-Fallback pausiert)" if reason == "api_limit" else "wartet (Codex- und Claude-Limit)", it_id)
        return
    if verdict is None and reason == "stalled":
        ado.post_status(p["project"], p["repo_id"], pr["pullRequestId"], "review", "notSet", "Wächter: hing, wird wiederholt", it_id)
        handle_stall(cfg, p, wid, "REVIEW", lp)
        return
    if verdict is None:
        tail = log_tail(lp, 20)
        if weg == "abo" and LIMIT_RE.search(tail):
            ado.post_status(p["project"], p["repo_id"], pr["pullRequestId"], "review", "notSet", "wartet (ChatGPT-Limit)", it_id)
            limit_hit("codex", tail, cfg)
            return
        ado.post_status(p["project"], p["repo_id"], pr["pullRequestId"], "review", "error", "Review ohne Ergebnis", it_id)
        if wid:
            mark_blocked(p, wid, f"Review-Agent ohne Ergebnis (Exit {rc}, {reason or 'kein review-result.json'}).", lp)
        return
    try:
        tidy_threads(p, pr["pullRequestId"], verdict)
    except Exception as e:
        log(f"Threads PR {pr['pullRequestId']}: {e!r}")
    if wid:
        set_mem(p, wid, **{f"review_iter_pr_{pr['pullRequestId']}": it_id})   # dieser Stand ist bewertet (Wettlauf-Schutz)
    journal("review", projekt=p["project"], item=wid, pr=pr["pullRequestId"], runde=rnd, urteil=verdict, pruefer=pruefer,
            blocker=rr.get("blocker"), major=rr.get("major"), minor=rr.get("minor"))
    if wid:
        set_mem(p, wid, letztes_ergebnis=f"REVIEW:{verdict}")
        set_mem(p, wid, **{f"runden_pr_{pr['pullRequestId']}": rnd})
        if verdict == "pass":
            set_mem(p, wid, **{f"bestanden_pr_{pr['pullRequestId']}": True})
        else:
            set_mem(p, wid, **{f"fehlrunden_pr_{pr['pullRequestId']}": rnd})
        if not lern_pr:
            set_mem(p, wid, review_round=rnd, ausrollfaehig=bool(rr.get("ausrollfaehig", True)),
                    store=rr.get("store") or {}, aenderung=rr.get("aenderung") or "")
    link = pr_link(p["project"], p["repo"], pr["pullRequestId"])
    if lern_pr and verdict != "pass":
        ado.post_status(p["project"], p["repo_id"], pr["pullRequestId"], "review", "failed", f"Nicht bestanden (Runde {rnd})", it_id)
        befunde = []
        for t in ado.pr_threads(p["project"], p["repo_id"], pr["pullRequestId"]):
            cs = [c for c in t.get("comments", []) if c.get("commentType") == "text"]
            if cs and t.get("status") in ("active", "pending") and not cs[0]["content"].lstrip().startswith("## 🔍"):
                befunde.append(re.sub(r"\s+", " ", cs[0]["content"])[:300])
        notify(tr("📚 <b>Erkenntnisse-PR: Review nicht bestanden</b> · {pr}", pr=link) + "\n"
               + "\n".join(f"• {md_to_html(b)}" for b in befunde[:5])
               + "\n\n" + tr("Du entscheidest – kein Ticket wird angefasst."),
               [[{"text": tr("✅ Trotzdem übernehmen"), "callback_data": f"wissen_ok|{p['project']}|{pr['pullRequestId']}"},
                 {"text": tr("✋ Später ansehen"), "callback_data": f"esc_hold|{p['project']}|{wid}"}]])
        return
    if verdict == "pass":
        menschlich = bool(wid) and menschliche_freigabe_noetig(ado.item(p["project"], wid), cfg)
        if menschlich:
            # Zustimmung muss für GENAU diesen Stand gelten: alte Stimme zurücksetzen, BEVOR der Review-Status grün wird
            reset_human_vote(cfg, p, pr["pullRequestId"])
        ado.post_status(p["project"], p["repo_id"], pr["pullRequestId"], "review", "succeeded", f"Bestanden (Runde {rnd})", it_id)
        # Review läuft parallel zur CI: Auto-Complete erst, wenn auch die CI dieses Stands grün ist –
        # sonst setzt es job_ci nach grüner CI.
        ci_gruen = pr_stand(p, pr["pullRequestId"], it_id).get("ci") == "succeeded"
        if ci_gruen:
            ado.set_autocomplete(p["project"], p["repo_id"], pr["pullRequestId"])
            board_spalte(p, wid, "Pull Request")     # Review durch, PR wartet auf den Merge; Done erst nach dem Merge
        if menschlich:
            request_human_approval(cfg, p, wid, pr, rnd, rr)
        elif ci_gruen:
            notify(tr("✅ Review bestanden · {pr} · {item}\nMerge per Auto-Complete.", pr=link, item=item_link(p['project'], wid)))
        push_recent(f"✅ {p['project']} PR {pr['pullRequestId']} Review bestanden")
        return
    max_r = cfg.get("max_review_rounds", 3)
    ado.post_status(p["project"], p["repo_id"], pr["pullRequestId"], "review", "failed",
                    f"Nicht bestanden (Runde {rnd})", it_id)
    if wid and sitzung.aktiv(cfg) and sitzung.review_ergebnis(sys.modules[__name__], cfg, p, wid, pr, verdict, rnd):
        notify(tr("🔁 Review nicht bestanden (Runde {runde}) · {pr} · {item}\nNacharbeit folgt.", runde=rnd, pr=link,
                  item=item_link(p['project'], wid)))
        return
    if wid:
        if verdict != "fail" or rnd >= max_r:
            grund = (f"{rnd} Review-Runden ohne Bestehen" if rnd >= max_r else "Der Review-Agent hat eskaliert")
            escalate_to_human(p, wid, job["title"], grund)
            queue_lernen(p["project"], wid, job["title"])
            return
        it = ado.item(p["project"], wid)
        if it["fields"]["System.State"] == "In Review":
            ado.update_item(p["project"], wid, {"System.State": "Active"})
        ado.set_tags(p["project"], wid, add=["changes-requested", f"review-round-{rnd + 1}"])
        board_spalte(p, wid, "In Development")
        # Lehre sofort ziehen: parallele Planungen und die Nacharbeit sehen sie über erkenntnisse-aktuell.md
        # (vorher erst nach dem Merge – dieselben Befunde kamen bei anderen Items in Runde 1 wieder)
        queue_lernen(p["project"], wid, job["title"])
        if mem(p, wid).get("last_model") in ("sonnet", "codex"):
            escalate(p, wid, f"Review Runde {rnd} nicht bestanden")
    notify(tr("🔁 Review nicht bestanden (Runde {runde}) · {pr} · {item}\nNacharbeit folgt.", runde=rnd, pr=link,
              item=item_link(p['project'], wid)))


# ================================================================ Plan-Prüfung, Eskalation, Lernen

def latest_plan_comment(p, wid):
    for c in ado.comments(p["project"], wid, top=20):
        t = html_to_text(c.get("text", ""))
        if "Entwicklungsplan v" in t or ("Plan v" in t and "Modellplan" in t):
            return c["id"], t
    return None, ""


def item_context(p, wid):
    it = ado.item(p["project"], wid)
    f = it["fields"]
    return (f"# AB#{wid}: {f['System.Title']}\n\n## Beschreibung\n{html_to_text(f.get('System.Description', ''))}\n\n"
            f"## Akzeptanzkriterien\n{html_to_text(f.get('Microsoft.VSTS.Common.AcceptanceCriteria', ''))}\n")


def job_plancheck(cfg, job):
    p, wid = job["project"], job["wid"]
    plan_id, plan = latest_plan_comment(p, wid)
    lp = logfile(p, wid, "PLANCHECK")
    set_running(job, model=cfg.get("codex_model") or "Codex", log=str(lp))
    ergebnis = {}
    erk_blob = erkenntnis_quelle(Path(os.path.expanduser(p["path"])))[1]
    with worktree(p, "origin/main", f"AB{wid}-plan") as wt:
        prompt = ((BASE_DIR / "plan-pruefung.md").read_text().replace("$WORK_ITEM_ID", str(wid))
                  .replace("$PROJECT", ado_projekt(p["project"])).replace("$TEAM", str(p.get("team") or "")).replace("$ORG", str(p.get("org") or "")).replace("$KONTEXT", item_context(p, wid) + "\n## Entwicklungsplan\n" + plan))
        prompt += tracker_hinweis(p) + SCHREIBREGELN + sprach_hinweis()
        cmd = ["codex", "exec", "--dangerously-bypass-approvals-and-sandbox", "--skip-git-repo-check", "-C", str(wt),
               "-m", cfg.get("codex_model") or "gpt-6.2-sol", "-c", 'model_reasoning_effort="low"', "-"]
        rc, reason, label = codex_lauf(cfg, "PLANCHECK", cmd, wt, lp, 20 * 60, prompt, p=p, wid=wid)
        set_running(job, model=label)
        try:
            ergebnis = json.loads((wt / "plan-check.json").read_text())
        except (FileNotFoundError, json.JSONDecodeError):
            ergebnis = {}
    if not ergebnis:
        if reason in ("api_limit", "ersatz_limit"):
            return                            # Plan-Prüfung wartet, bis Codex, Claude oder die API wieder gehen
        if not label.startswith(("API", "Claude·")) and LIMIT_RE.search(log_tail(lp, 20)):
            limit_hit("codex", log_tail(lp, 20), cfg)
        set_mem(p, wid, plan_checked=plan_id, plan_erkenntnisse=erk_blob)  # nicht blockieren: ohne Plan-Prüfung weiter
        journal("plancheck", projekt=p["project"], item=wid, ergebnis="ohne Ergebnis")
        return
    erg, fragen = ergebnis.get("ergaenzungen") or [], ergebnis.get("fragen") or []
    if ergebnis.get("bereiche") and not bereiche_aus_text(plan):
        pc = sorted({b for b in map(_bereich_norm, ergebnis["bereiche"]) if b and b not in BEREICH_SAMMELDATEIEN})
        set_mem(p, wid, bereiche_pc=pc, bereiche_zeit=0)
        erg = list(erg) + ["BEREICHE: " + ", ".join(pc) + " (von der Plan-Prüfung ergänzt; in Plan v+1 übernehmen)"]
    text = f"**🔎 Plan-Prüfung ({'Claude-API-Fallback' if label.startswith('API') else 'Claude-Ersatz für Codex' if label.startswith('Claude·') else 'Codex'})** – " + ("keine Ergänzungen." if not erg else "Ergänzungen für Plan v+1:") + "\n\n"
    text += "\n".join(f"- {e}" for e in erg)
    ado.add_comment(p["project"], wid, text)
    if fragen:
        ado.add_comment(p["project"], wid, plancheck_fragen_md(wid, fragen))
        ado.set_tags(p["project"], wid, add=["needs-human"])
    set_mem(p, wid, plan_checked=plan_id, plan_erkenntnisse=erk_blob)
    journal("plancheck", projekt=p["project"], item=wid, ergaenzungen=len(erg), fragen=len(fragen))
    push_recent(f"🔎 {p['project']} AB#{wid} Plan geprüft ({len(erg)} Ergänzungen)")


def plancheck_fragen_md(wid, fragen):
    """Fragen der Plan-Prüfung im Format von templates/fragen.md (damit Telegram Optionen als Knöpfe zeigt)."""
    teile = [f"## ❓ Offene Fragen – AB#{wid}\n\nAus der Plan-Prüfung. Bitte mit `F1: …` antworten "
             "(oder per Knopf in Telegram); danach geht es automatisch weiter."]
    for i, q in enumerate(fragen, 1):
        if isinstance(q, str):
            teile.append(f"### F{i} – Frage aus der Plan-Prüfung\n**Frage:** {q}")
            continue
        z = [f"### F{i} – {q.get('titel') or 'Frage aus der Plan-Prüfung'}", f"**Frage:** {q.get('frage', '')}"]
        if q.get("warum"):
            z.append(f"**Warum relevant:** {q['warum']}")
        z.append("**Optionen:**")
        for k, o in zip("ABCD", q.get("optionen") or []):
            z.append(f"- **{k}) {o.get('name', '')}** – {o.get('text', '')}" + (f" → Folge: {o['folge']}" if o.get("folge") else ""))
        if q.get("empfehlung"):
            z.append(f"**Empfehlung des Agenten:** {q['empfehlung']}" + (f" – {q['grund']}" if q.get("grund") else ""))
        teile.append("\n".join(z))
    return "\n\n".join(teile)


def open_findings(p, wid):
    """Offene Befund-Threads aller aktiven PRs des Items: [(stufe, datei, text)], pr_id"""
    me, out, pr_id = ado.me()["id"], [], None
    for pid in reversed(linked_pr_ids(ado.item(p["project"], wid), p["repo_id"])):
        pr = pr_oder_none(p, pid, wid)
        if not pr or pr.get("status") != "active":
            continue
        pr_id = pid
        for t in ado.pr_threads(p["project"], p["repo_id"], pid):
            cs = [c for c in t.get("comments", []) if c.get("commentType") == "text"]
            if t.get("isDeleted") or t.get("status") not in ("active", "pending") or not cs or cs[0]["author"]["id"] != me:
                continue
            txt = re.sub(r"\s+", " ", cs[0]["content"]).strip()
            if txt.startswith("## 🔍"):
                continue
            m = re.match(r"\**\s*(BLOCKER|MAJOR|MINOR|INFO)", txt, re.I)
            out.append(((m.group(1).upper() if m else "?"), (t.get("threadContext") or {}).get("filePath", ""), txt, t["id"]))
        break
    return out, pr_id


LOTSE_AKTION = {"fortsetzen": N_("fortsetzen"), "akzeptieren": N_("akzeptieren"), "neu_planen": N_("neu_planen"),
                "umgebung": N_("umgebung")}  # Telegram


def escalate_to_human(p, wid, titel, grund, ohne_lotse=False):
    """Mensch informieren – mit allen Infos und Knöpfen zum Weitermachen. Nur dieses Item wartet.
    Vorher entscheidet der Ticket-Lotse (höchstens lotse_max-mal je Item), ob es auch ohne Menschen weitergeht."""
    if not ohne_lotse and lotse_anfordern(p, wid, titel, grund, "review"):
        return
    ado.set_tags(p["project"], wid, add=["needs-human"])
    befunde, pr_id = open_findings(p, wid)
    ado.add_comment(p["project"], wid, f"**Agent-Host:** {grund}. Entscheidung per Telegram oder hier: noch eine Runde, "
                    "offene Befunde als Folge-Item auslagern und übernehmen, oder selbst ansehen.")
    zeilen = [tr("🙋 <b>Entscheidung nötig</b> · {projekt} · {item}", projekt=esc(p['project']), item=item_link(p['project'], wid))
              + (f" · {pr_link(p['project'], p['repo'], pr_id)}" if pr_id else ""),
              f"<b>{esc(titel)}</b>", tr("Grund: {grund}", grund=esc(grund)), ""]
    if befunde:
        zeilen.append(tr("<b>Offene Befunde ({n})</b>", n=len(befunde)))
        for stufe, datei, txt, _ in befunde[:5]:
            zeilen.append(f"• <b>{esc(stufe)}</b>: {esc(kurz_fuer_handy(re.sub(r'^[*_ ]*(BLOCKER|MAJOR|MINOR|INFO)[^:]*?[·:]?\s*', '', txt), 180))}")
    m = mem(p, wid)
    zeilen.append("\n" + tr("Runden: {runden} · zuletzt: {zuletzt}", runden=m.get('review_round', '?'),
                             zuletzt=esc(m.get('letztes_ergebnis', '?'))))
    zeilen.append(tr("<i>Alle anderen Tickets laufen weiter.</i>"))
    buttons = [[{"text": tr("🔁 Noch eine Runde"), "callback_data": f"esc_retry|{p['project']}|{wid}"}],
               [{"text": tr("✅ Übernehmen, Rest als Folge-Ticket"), "callback_data": f"esc_accept|{p['project']}|{wid}"}],
               [{"text": tr("✋ Ich schaue selbst"), "callback_data": f"esc_hold|{p['project']}|{wid}"}]]
    notify("\n".join(zeilen), buttons)
    set_mem(p, wid, eskaliert=grund)
    journal("eskaliert", projekt=p["project"], item=wid, grund=grund, offene_befunde=len(befunde))
    queue_lernen(p["project"], wid, titel)


# ================================================================ Nächtliche Voll-CI auf main
# Härtetests (Volltest der Umgebung, Dashboard, Figma-Vergleich aller Bausteine, Schwachstellen, Selbsttests) laufen im PR
# nicht mehr. Einmal pro Nacht läuft die volle CI auf main (CI_FULL_ENVIRONMENT=1). Rot → Bug mit expedite.

def main_stand(p):
    """Commit von origin/main in der Haupt-Arbeitskopie (ohne Netz; der Dispatcher holt main ohnehin regelmäßig)."""
    try:
        return git(Path(os.path.expanduser(p["path"])), "rev-parse", "origin/main", timeout=30).stdout.strip() or None
    except Exception:
        return None


def nacht_ci_faellig(cfg):
    """Volle CI auf main: einmal nachts und – damit die PR-CI schnell bleiben kann – nachgelagert nach Merges
    (integration_ci_min, Standard 60: höchstens so oft, und nur wenn sich main seit dem letzten Lauf geändert hat).
    Niedrigste Priorität: die Schnellprüfungen der PRs gehen immer vor."""
    jobs = []
    stunde = cfg.get("nacht_ci_stunde", 2)
    heute = datetime.now().date().isoformat()
    erledigt = read_json("nacht_ci")
    if stunde is not None and datetime.now().hour == stunde:
        jobs += [dict(project=p, wid=None, pr=None, title="Nächtliche Voll-CI auf main", prio=PRIO["NACHTCI"], phase="NACHTCI")
                 for p in cfg["projects"] if p.get("ci") and erledigt.get(p["project"]) != heute]
    abstand = cfg.get("integration_ci_min", 360)
    if abstand:
        stand = read_json("integration_ci")
        for p in cfg["projects"]:
            if not p.get("ci") or any(j["project"] is p for j in jobs) or p.get("pr_ci", cfg.get("pr_ci", "schnell")) != "schnell":
                continue
            letzt = stand.get(p["project"]) or {}
            try:
                alt = (datetime.now() - datetime.fromisoformat(letzt["zeit"])).total_seconds() / 60 if letzt.get("zeit") else None
            except ValueError:
                alt = None
            if alt is not None and alt < abstand:
                continue
            sha = main_stand(p)
            if sha and sha != letzt.get("sha"):
                jobs.append(dict(project=p, wid=None, pr=None, title="Volle CI auf main (nach Merges)", prio=PRIO["NACHTCI"],
                                 phase="NACHTCI", art="integration", sha=sha))
    return jobs


def job_nachtci(cfg, job):
    p = job["project"]
    nach_merge = job.get("art") == "integration"
    if nach_merge:
        with locked_json("integration_ci") as n:
            n[p["project"]] = {"zeit": datetime.now().isoformat(timespec="seconds"), "sha": job.get("sha")}
    else:
        with locked_json("nacht_ci") as n:
            n[p["project"]] = datetime.now().date().isoformat()
        with locked_json("integration_ci") as n:        # der Nachtlauf prüft main ebenfalls vollständig
            n[p["project"]] = {"zeit": datetime.now().isoformat(timespec="seconds"), "sha": main_stand(p)}
    lp = LOG_DIR / f"{datetime.now():%Y-%m-%d}" / f"{p['project']}-main-{'integration' if nach_merge else 'nacht'}ci-{datetime.now():%H%M%S}.log"
    set_running(job, log=str(lp))
    env = node_env({"VITEST_MAX_WORKERS": str(cfg.get("vitest_workers", 4)), "CI_FULL_ENVIRONMENT": "1"})
    env.pop("CI", None)
    with worktree(p, "origin/main", "main-nachtci") as wt:
        # Die volle Suite (frischer Klon, E2E aller Apps, Storybook, Figma, Volltest der Umgebung) dauert deutlich länger
        # als eine PR-Prüfung: eigenes Zeitlimit (Standard 180 Min.).
        rc, reason = run_logged(["bash", p["ci"]], wt, lp, cfg.get("voll_ci_timeout_min", 180) * 60, env=env)
    journal("nacht_ci", projekt=p["project"], rc=rc, grund=reason, log=str(lp), art=job.get("art") or "nacht")
    if rc == 0 and not reason:
        push_recent(f"{'🧪' if nach_merge else '🌙'} {p['project']} {'volle CI nach Merges' if nach_merge else 'Nacht-CI'} auf main grün")
        return
    if reason == "timeout":
        # Zeitlimit ist kein Testfehler: kein Bug-Ticket (28.11.: daraus entstand Arbeit für die Agenten, KUN-31).
        log(f"Volle CI {p['project']}: Zeitlimit ({cfg.get('voll_ci_timeout_min', 180)} Min.) – kein Bug, nur Hinweis")
        notify(tr("⏱ Volle CI auf main · {projekt}: Zeitlimit erreicht ({minuten} Min.) – kein Bug angelegt. Protokoll: {log}",
                  projekt=esc(p["project"]), minuten=cfg.get("voll_ci_timeout_min", 180), log=esc(str(lp))), projekt=p["project"])
        return
    titel = "Nächtliche Voll-CI auf main ist rot"        # ein gemeinsamer Bug für Nacht- und Integrationslauf
    vorhanden = ado.offenes_item_mit_titel(p["project"], titel)
    if vorhanden:
        ado.add_comment(p["project"], vorhanden, f"**Agent-Host:** Nacht-CI erneut rot ({datetime.now():%d.%m.}).\n\n```\n{log_tail(lp, 40)[-3000:]}\n```")
        return
    # Ohne Vorrang (Standard): Der Bug reiht sich hinten ein und verdrängt keine Produktarbeit. voll_ci_bug_vorrang: true
    # stellt das alte Verhalten her (expedite, ganz oben).
    vorrang = cfg.get("voll_ci_bug_vorrang", False)
    it = ado.create_item(p["project"], "Bug", {
        "System.Title": titel, "System.Tags": "agentic; " + ("expedite; " if vorrang else "") + "autonomy-autonomous",
        "Custom.AutonomyLevel": "Autonomous",
        "Microsoft.VSTS.TCM.ReproSteps": md_to_html(
            "Info von Agent:\n\nDie volle CI auf `main` (mit Volltest der Umgebung, `CI_FULL_ENVIRONMENT=1`) ist "
            f"{'ins Zeitlimit gelaufen' if reason == 'timeout' else 'fehlgeschlagen'}. Letzte Zeilen:\n\n```\n{log_tail(lp, 60)[-5000:]}\n```"),
        "Microsoft.VSTS.Common.AcceptanceCriteria": md_to_html(
            "- AC1: `CI_FULL_ENVIRONMENT=1 bash scripts/ci.sh` ist auf `main` grün.\n- AC2: Ein Test sichert die Ursache ab.")})
    try:
        ado.update_item(p["project"], it["id"], {"System.State": "Ready for Agent", **({"Microsoft.VSTS.Common.StackRank": 5} if vorrang else {})})
    except RuntimeError as e:
        log(f"Nacht-CI-Bug AB#{it['id']}: {e!r}")
    notify(tr("🌙🔴 Nacht-CI auf main rot · {item} – Bug per Fastlane eingeplant.", item=item_link(p['project'], it['id'])) if vorrang
           else tr("🔴 Volle CI auf main rot · {item} – Bug eingereiht (ohne Vorrang).", item=item_link(p['project'], it['id'])),
           projekt=p["project"])


# ================================================================ Ketten-Analyse
# Ein Agent betrachtet alle offenen, noch nicht umgesetzten Items und mögliche Vorgänger gemeinsam: fehlende Links, Reihenfolge,
# Schnittstellen zwischen Vorgänger und Nachfolger, zu große Items. Detailpläne entstehen weiter kurz vor der Umsetzung
# (ganze Ketten planen). Der Dispatcher führt aus: Links nur hinzufügen (ohne Zyklen), Rang setzen
# (expedite bleibt vorn), Ketten-Kommentar je Item nur bei Änderung.
KETTE_STATUS = ("Ready for Agent", "Planning", "Active")


def _kette_items(items):
    offen, vorgaenger = [], []
    for i in items:
        status = i["fields"]["System.State"]
        hat_pr = bool(linked_pr_ids(i))
        if status == "In Review" or (status == "Active" and hat_pr):
            vorgaenger.append(i)
        elif status in KETTE_STATUS and not hat_pr and i["fields"].get("Custom.AutonomyLevel") != "Human Only":
            offen.append(i)
    return offen, vorgaenger


def kette_faellig(cfg, p, items):
    if not cfg.get("ketten_analyse", True) or sitzung.aktiv(cfg):
        return None
    offen, vorgaenger = _kette_items(items)
    if not offen:
        return None
    # Ohne rev: Die Analyse ändert selbst Rang und Kommentare (→ neue rev) und löste sich so alle 20 Min. neu aus
    # (25.11.: 22–26 Kommentare je Lauf). Maßgeblich sind Items, Status und Vorgänger.
    stand = json.dumps([sorted((i["id"], i["fields"]["System.State"],
                                sorted(_rel_ids(i, "System.LinkTypes.Dependency-Reverse"))) for i in gruppe)
                        for gruppe in (offen, vorgaenger)])
    import hashlib
    h = hashlib.sha1(stand.encode()).hexdigest()[:16]
    k = read_json("kette").get(p["project"]) or {}
    if k.get("stand") == h or time.time() - (k.get("zeit") or 0) < cfg.get("kette_abstand_min", 120) * 60:
        return None
    return dict(project=p, wid=None, pr=None, title=f"Ketten-Analyse ({len(offen)} Items)", prio=PRIO["KETTE"],
                phase="KETTE", stand=h, ids=[i["id"] for i in offen + vorgaenger])


def _kette_kontext(p, items):
    teile = []
    offen, vorgaenger = _kette_items(items)
    nur_vorgaenger = {i["id"] for i in vorgaenger}
    for i in offen + vorgaenger:
        f = i["fields"]
        vor = _rel_ids(i, "System.LinkTypes.Dependency-Reverse")
        nach = _rel_ids(i, "System.LinkTypes.Dependency-Forward")
        par = _rel_ids(i, "System.LinkTypes.Hierarchy-Reverse")
        rolle = " · Nur als Vorgänger" if i["id"] in nur_vorgaenger else ""
        teile.append(f"### AB#{i['id']} · {f['System.State']} · {f['System.Title']}{rolle}\n"
                     f"Tags: {f.get('System.Tags') or '–'} · Parent: {par or '–'} · Vorgänger: {vor or '–'} · Nachfolger: {nach or '–'}"
                     f" · Bereiche: {', '.join(mem(p, i['id']).get('bereiche') or []) or '–'}\n"
                     f"Beschreibung: {html_to_text(f.get('System.Description', ''))[:700]}\n"
                     f"Akzeptanzkriterien: {html_to_text(f.get('Microsoft.VSTS.Common.AcceptanceCriteria', ''))[:900]}\n")
    return "\n".join(teile)


def job_kette(cfg, job):
    p = job["project"]
    with locked_json("kette") as k:
        k[p["project"]] = dict(k.get(p["project"]) or {}, zeit=time.time(), stand=job["stand"])
    weg = backend(cfg, "claude")
    if weg is None:
        with locked_json("kette") as k:                 # im Limit: beim nächsten Mal erneut
            k[p["project"]]["stand"] = None
        return
    items = ado.items(p["project"], job["ids"])
    lp = LOG_DIR / f"{datetime.now():%Y-%m-%d}" / f"{p['project']}-kette-{datetime.now():%H%M%S}.log"
    fd = fortschritt_datei(job)
    fd.parent.mkdir(parents=True, exist_ok=True)
    fd.unlink(missing_ok=True)
    # 27.11.: Sonnet/high statt Opus/medium – 78 Opus-Läufe im November, ohne im Verbrauch aufzutauchen
    k_modell, _, k_effort = (cfg.get("kette_modell") or "sonnet/high").partition("/")
    k_effort = k_effort or "high"
    set_running(job, log=str(lp), fortschritt=str(fd),
                model=f"{k_modell}/{k_effort}" if weg == "abo" else f"API·{k_modell}/{k_effort}")
    erg = {}
    with worktree(p, "origin/main", "kette") as wt:
        prompt = ((BASE_DIR / "kette.md").read_text().replace("$PROJECT", ado_projekt(p["project"]))
                  .replace("$KONTEXT", _kette_kontext(p, items))) + FORTSCHRITT_HINWEIS.format(datei=fd)
        prompt += tracker_hinweis(p) + SCHREIBREGELN + sprach_hinweis()
        if weg == "api":
            claude_api_lauf(cfg, "KETTE", wt, lp, prompt, 30 * 60, k_modell, k_effort, max_turns=60, p=p)
        else:
            run_logged(["claude", "-p", prompt, "--model", k_modell, "--effort", k_effort, "--dangerously-skip-permissions",
                        "--max-turns", "60", "--output-format", "stream-json", "--verbose",
                        "--disallowedTools", "Edit,NotebookEdit"], wt, lp, 30 * 60, env=node_env())
        try:
            erg = json.loads((wt / "kette.json").read_text())
        except (OSError, ValueError):
            erg = {}
    if weg == "abo":
        journal_usage(p, None, "KETTE", k_modell, k_effort, lp)
    if not erg:
        log("Ketten-Analyse ohne Ergebnis")
        journal("kette", projekt=p["project"], ergebnis="ohne Ergebnis")
        return
    # Während der Analyse kann ein Item schon einen PR bekommen oder gemergt worden sein.
    kette_ausfuehren(p, erg, ado.items(p["project"], job["ids"]))


def _erreichbar(start, ziel, kanten):
    """Gibt es einen Pfad start → … → ziel über kanten {vor: {nach, …}}?"""
    gesehen, offen = set(), [start]
    while offen:
        x = offen.pop()
        if x == ziel:
            return True
        if x in gesehen:
            continue
        gesehen.add(x)
        offen.extend(kanten.get(x, ()))
    return False


def kette_ausfuehren(p, erg, items):
    offen, vorgaenger = _kette_items(items)
    ids = {i["id"] for i in offen}
    moegliche_vorgaenger = ids | {i["id"] for i in vorgaenger}
    kanten = defaultdict(set)
    for i in offen + vorgaenger:
        for v in _rel_ids(i, "System.LinkTypes.Dependency-Reverse"):
            kanten[v].add(i["id"])
    neu_links = []
    for l in erg.get("links") or []:
        try:
            v, n = int(l["vor"]), int(l["nach"])
        except (KeyError, TypeError, ValueError):
            continue
        if v == n or v not in moegliche_vorgaenger or n not in ids or n in kanten[v] or _erreichbar(n, v, kanten):
            continue                                      # unbekannt, doppelt oder würde einen Zyklus bilden
        ado.vorgaenger_link(p["project"], n, v, l.get("grund", ""))
        kanten[v].add(n)
        neu_links.append((v, n))
    # Rang: Reihenfolge der Analyse, expedite bleibt vorn
    schnell = [i["id"] for i in offen if has_tag(i, "expedite")]
    folge = [w for w in schnell] + [int(w) for w in erg.get("reihenfolge") or [] if int(w) in ids and int(w) not in schnell]
    folge += [w for w in sorted(ids) if w not in folge]
    rang_alt = {i["id"]: i["fields"].get("Microsoft.VSTS.Common.StackRank") for i in offen}
    for n, w in enumerate(folge, 1):
        if rang_alt.get(w) != 1000 + n * 10:
            ado.update_item(p["project"], w, {"Microsoft.VSTS.Common.StackRank": 1000 + n * 10})
    # Schnittstellen und Teilungsvorschläge als Kommentar – nur bei Änderung
    texte = defaultdict(list)
    for s_ in erg.get("schnittstellen") or []:
        if int(s_.get("item", 0)) in ids and s_.get("text"):
            texte[int(s_["item"])].append("**Schnittstellen:** " + str(s_["text"])[:1500])
    for z in erg.get("zu_gross") or []:
        if int(z.get("item", 0)) in ids and z.get("vorschlag"):
            texte[int(z["item"])].append("**Zu groß für einen PR?** " + str(z["vorschlag"])[:600])
    for v, n in neu_links:
        texte[n].append(f"**Neuer Vorgänger:** AB#{v}")
    neu_fuer = {n for _, n in neu_links}
    for w, t in texte.items():
        text = "\n\n".join(t)
        if not mem(p, w).get("kette_text") or w in neu_fuer:
            set_mem(p, w, kette_text=text)
            ado.add_comment(p["project"], w, "**🔗 Ketten-Analyse**\n\n" + text)
    eintrag = {"zeit": jetzt_iso(), "items": len(ids), "links": [f"{v}→{n}" for v, n in neu_links],
               "reihenfolge": folge[:30], "zusammenfassung": str(erg.get("zusammenfassung", ""))[:300]}
    status_update(kette=eintrag)
    journal("kette", projekt=p["project"], items=len(ids), neue_links=len(neu_links), kommentare=len(texte))
    push_recent(f"🔗 {p['project']}: Ketten-Analyse – {len(ids)} Items, {len(neu_links)} neue Abhängigkeiten")


# ================================================================ Ticket-Lotse
# Ein Agent, der nur gerufen wird, wenn ein Ticket vom Weg abkommt (bisher: Mensch). Er liest das Ticket als Ganzes und
# entscheidet: fortsetzen (mit Anleitung), akzeptieren (Rest als Folge-Ticket), neu planen oder Mensch. Er ändert selbst
# nichts; der Dispatcher führt aus – mit festen Schutzregeln (nie akzeptieren bei Security, Datenverlust, Code-Namen,
# offenem Akzeptanzkriterium). Höchstens lotse_max-mal je Item, danach der Mensch (2026-11-23).
LOTSE_SPERRE = re.compile(r"security|sicherheit|secret|geheim|datenverlust|data loss|code-namen|code auf englisch|"
                          r"grundsatz 13|deutsche[rn]? (code|name)|akzeptanzkriterium|\bAC\d", re.I)
LOTSE_KATEGORIEN_SPERRE = {"security", "datenverlust", "code-namen", "akzeptanzkriterium"}


def lotse_anfordern(p, wid, titel, grund, art):
    """Fall in die Warteschlange des Lotsen; True = der Lotse übernimmt, False = Mensch (Limit erreicht oder aus)."""
    try:
        cfg = load_config()
    except Exception:
        cfg = {}
    if not wid or not cfg.get("lotse", True):
        return False
    m = mem(p, wid)
    if int(m.get("lotse_n") or 0) >= cfg.get("lotse_max", 2):
        return False
    with locked_json("lotse", default={"queue": [], "entscheidungen": []}) as l:
        q = l.setdefault("queue", [])
        if not any(x["project"] == p["project"] and x["wid"] == wid for x in q):
            q.append({"project": p["project"], "wid": wid, "title": titel[:90], "grund": str(grund)[:300], "art": art,
                      "zeit": jetzt_iso()})
    try:
        ado.set_tags(p["project"], wid, add=["lotse"])
    except Exception as e:
        log(f"Lotse-Tag AB#{wid}: {e!r}")
    journal("lotse_angefordert", projekt=p["project"], item=wid, grund=str(grund)[:200], art=art)
    push_recent(f"🧭 {p['project']} AB#{wid}: Ticket-Lotse übernimmt ({str(grund)[:60]})")
    return True


def _lotse_kontext(p, wid, grund, art):
    teile = [item_context(p, wid)]
    _, plan = latest_plan_comment(p, wid)
    teile.append("## Neuester Entwicklungsplan\n" + (plan[:6000] or "kein Plan"))
    befunde, pr_id = open_findings(p, wid)
    teile.append(f"## Offene Befunde im PR {pr_id or '–'}\n" + ("\n".join(f"- [{s}] {d}: {re.sub(r'\s+', ' ', t)[:500]}"
                                                               for s, d, t, _ in befunde[:25]) or "keine"))
    kom = []
    for c in ado.comments(p["project"], wid, top=10):
        kom.append("- " + re.sub(r"\s+", " ", html_to_text(c.get("text", "")))[:700])
    teile.append("## Letzte Kommentare im Work Item (neueste zuerst)\n" + "\n".join(kom))
    ci = sorted(LOG_DIR.glob(f"*/{p['project']}-AB{wid}-ci-*.log"), key=lambda x: x.stat().st_mtime)
    if ci:
        teile.append("## Letztes CI-Protokoll (Ende)\n```\n" + log_tail(ci[-1], 60)[-5000:] + "\n```")
    ev = [e for e in journal_week(7) if e.get("item") == wid and e.get("projekt") == p["project"]
          and e["ereignis"] not in ("verbrauch", "api_verbrauch")][-40:]
    teile.append("## Verlauf (Journal)\n" + "\n".join(
        f"- {e['zeit'][5:16]} {e['ereignis']} " + json.dumps({k: v for k, v in e.items() if k in (
            'phase', 'ergebnis', 'urteil', 'runde', 'blocker', 'fehler', 'grund', 'was')}, ensure_ascii=False)[:200] for e in ev))
    m = mem(p, wid)
    teile.append(f"## Zähler\nReview-Runden: {m.get('review_round', 0)} · CI rot: {m.get('ci_failures', 0)} · "
                 f"Lotse bisher: {m.get('lotse_n', 0)} · Anlass: {grund} ({art})")
    return "\n\n".join(teile), befunde, pr_id


def job_lotse(cfg, job):
    p, wid, grund, art = job["project"], job["wid"], job.get("grund", ""), job.get("art", "")
    weg = backend(cfg, "claude")
    if weg is None:
        return                                  # Abo im Limit: Fall bleibt in der Warteschlange
    with locked_json("lotse", default={"queue": [], "entscheidungen": []}) as l:
        l["queue"] = [x for x in l.get("queue", []) if not (x["project"] == p["project"] and x["wid"] == wid)]
    kontext, befunde, pr_id = _lotse_kontext(p, wid, grund, art)
    branch = None
    if pr_id:
        pr = pr_oder_none(p, pr_id, wid)
        if pr and pr.get("status") == "active":
            branch = pr["sourceRefName"].replace("refs/heads/", "")
    lp = logfile(p, wid, "LOTSE")
    fd = fortschritt_datei(job)
    fd.parent.mkdir(parents=True, exist_ok=True)
    fd.unlink(missing_ok=True)
    set_running(job, log=str(lp), fortschritt=str(fd), model="opus/medium" if weg == "abo" else "API·opus/medium")
    notify(tr("🧭 Ticket-Lotse · {projekt} · {item}\n{titel}\nAnlass: {anlass}", projekt=esc(p['project']),
              item=item_link(p['project'], wid), titel=esc(job['title']), anlass=esc(grund[:200])))
    erg = {}
    with worktree(p, f"origin/{branch}" if branch else "origin/main", f"AB{wid}-lotse") as wt:
        prompt = ((BASE_DIR / "lotse.md").read_text().replace("$WORK_ITEM_ID", str(wid)).replace("$PROJECT", ado_projekt(p["project"]))
                  .replace("$GRUND", grund).replace("$KONTEXT", kontext)) + FORTSCHRITT_HINWEIS.format(datei=fd) + kennzeichnungs_regel()
        prompt += tracker_hinweis(p) + SCHREIBREGELN + sprach_hinweis()
        if weg == "api":
            rc, reason = claude_api_lauf(cfg, "LOTSE", wt, lp, prompt, 30 * 60, "opus", "medium", max_turns=60, p=p, wid=wid)
        else:
            cmd = ["claude", "-p", prompt, "--model", "opus", "--effort", "medium", "--dangerously-skip-permissions",
                   "--max-turns", "60", "--output-format", "stream-json", "--verbose",
                   "--disallowedTools", "Edit,Write,NotebookEdit"]
            rc, reason = run_logged(cmd, wt, lp, 30 * 60, env=node_env())
        try:
            erg = json.loads((wt / "lotse.json").read_text())
        except (OSError, ValueError):
            erg = {}
    journal_usage(p, wid, "LOTSE", "opus", "medium", lp)
    if not erg.get("aktion"):
        schwanz = limit_text(log_tail(lp, 40))
        if reason == "api_limit" or LIMIT_RE.search(schwanz):
            # Abo-Limit bzw. API-Budget (24.11. 23 Uhr: drei Lotsen-Läufe → „kein Ergebnis“ → Mensch, Flow stand
            # bis morgens). Limit merken und den Fall später erneut prüfen, ohne Einsatz zu zählen.
            if weg == "abo":
                limit_hit("claude", schwanz, cfg)
            with locked_json("lotse", default={"queue": [], "entscheidungen": []}) as l:
                if not any(q.get("wid") == wid and q.get("project") == p["project"] for q in l.setdefault("queue", [])):
                    l["queue"].append({"project": p["project"], "wid": wid, "title": job["title"][:90],
                                       "grund": str(grund)[:300], "art": art})
            journal("lotse_verschoben", projekt=p["project"], item=wid, grund="Limit")
            log(f"Lotse AB#{wid}: Limit – später erneut")
            return
        log(f"Lotse AB#{wid}: kein Ergebnis ({reason or rc}) – an den Menschen")
        erg = {"aktion": "mensch", "ursache": "Der Lotse hat kein Ergebnis geliefert.", "begruendung": grund}
    lotse_ausfuehren(cfg, p, wid, job["title"], erg, befunde, pr_id, art)


def lotse_ausfuehren(cfg, p, wid, titel, erg, befunde, pr_id, art):
    """Entscheidung des Lotsen ausführen – regelbasiert und mit Schutzregeln."""
    aktion = erg.get("aktion")
    m = mem(p, wid)
    set_mem(p, wid, lotse_n=int(m.get("lotse_n") or 0) + 1)
    if aktion == "akzeptieren":
        gesperrt = [b for b in erg.get("befunde") or [] if b.get("einstufung") == "blocker"
                    or b.get("kategorie") in LOTSE_KATEGORIEN_SPERRE]
        roh = [t for s, _, t, _ in befunde if s.upper().startswith("BLOCKER") and LOTSE_SPERRE.search(t)]
        if not pr_id or gesperrt or roh:
            erg["begruendung"] = (erg.get("begruendung", "") + " – Schutzregel: Übernahme nicht erlaubt ("
                                  + ("kein PR" if not pr_id else "Security/Daten/Code-Namen/Kriterium betroffen") + ").")
            aktion = "fortsetzen" if erg.get("anleitung") else "mensch"
    kopf = (f"**🧭 Ticket-Lotse: {aktion}**\n\n**Ursache:** {erg.get('ursache', '–')}\n\n"
            f"**Begründung:** {erg.get('begruendung', '–')}")
    weg_tags = ["lotse", "needs-human", "blocked"]
    if aktion == "fortsetzen":
        max_r = cfg.get("max_review_rounds", 2)
        set_mem(p, wid, lotse_anleitung=str(erg.get("anleitung") or "")[:4000], review_round=max_r - 1, eskaliert=None,
                ci_failures=0, runs_UMSETZUNG=0, runs_NACHARBEIT=0, blocker_versuche=0, blocker_eskaliert=False,
                blocked_seit=None, blocked_art=None, blocked_grund=None)
        if pr_id:
            set_mem(p, wid, **{f"fehlrunden_pr_{pr_id}": max_r - 1})
        ado.update_item(p["project"], wid, {"System.State": "Active"})
        ado.set_tags(p["project"], wid, add=["changes-requested"] if pr_id else [], remove=weg_tags)
        board_spalte(p, wid, "In Development")
        ado.add_comment(p["project"], wid, kopf + f"\n\n**Anleitung für den Dev-Agenten:**\n{erg.get('anleitung', '')}")
    elif aktion == "akzeptieren":
        ft = erg.get("folge_ticket") or {}
        neu = ado.create_item(p["project"], "User Story", {
            "System.Title": (ft.get("titel") or f"Hinweise aus AB#{wid} nacharbeiten")[:200],
            "System.Description": md_to_html(f"Info von Agent:\n\nVom Ticket-Lotsen bei der Übernahme von AB#{wid} ausgelagert.\n\n"
                                             + (ft.get("beschreibung") or "") + "\n\n" + "\n".join(
                                                 f"- {re.sub(r'\s+', ' ', t)[:300]}" for _, _, t, _ in befunde[:20])),
            "System.Tags": "agentic; agent-vorschlag"})["id"]
        for _, _, _, tid in befunde:
            try:
                ado.thread_antworten(p["project"], p["repo_id"], pr_id, tid,
                                     f"Info von Agent: Vom Ticket-Lotsen als Hinweis eingestuft; ausgelagert nach AB#{neu}.")
                ado.set_thread_status(p["project"], p["repo_id"], pr_id, tid, "wontFix")
            except Exception as e:
                log(f"Lotse Thread {tid}: {e!r}")
        it_id = ado.last_iteration(p["project"], p["repo_id"], pr_id)
        ado.post_status(p["project"], p["repo_id"], pr_id, "review", "succeeded", "Vom Ticket-Lotsen übernommen", it_id)
        ado.set_autocomplete(p["project"], p["repo_id"], pr_id)
        ado.update_item(p["project"], wid, {"System.State": "In Review"})
        ado.set_tags(p["project"], wid, remove=weg_tags + ["changes-requested"])
        set_mem(p, wid, eskaliert=None, **{f"bestanden_pr_{pr_id}": True})
        ado.add_comment(p["project"], wid, kopf + f"\n\nPR übernommen, Hinweise ausgelagert nach AB#{neu} (New).")
    elif aktion == "umgebung":
        # Die Maschine kann den Job nicht ausführen. Weitere Runden würden nur Kontingent verbrauchen und den Code
        # verschlimmbessern: blockieren (ohne automatischen Neuversuch) und sagen, was auf der Maschine fehlt.
        behebung = str(erg.get("behebung") or erg.get("begruendung") or "")[:1500]
        ado.set_tags(p["project"], wid, remove=["lotse", "needs-human", "changes-requested"])
        mark_blocked(p, wid, f"Maschine/Umgebung: {erg.get('ursache', '–')}", art="umgebung")
        set_mem(p, wid, ci_failures=0, runs_NACHARBEIT=0, eskaliert=None, blocker_eskaliert=True, notified_blocked=True)
        ado.add_comment(p["project"], wid, kopf + f"\n\n**Auf der Maschine zu beheben:**\n{behebung}\n\n"
                        "Danach in Telegram „Behoben – erneut versuchen“ drücken. Bis dahin ruht das Ticket.")
        notify(tr("🔧 <b>Maschine muss repariert werden</b> · {projekt} · {item}\n{titel}\n\n<b>Ursache:</b> {ursache}\n"
                  "<b>Zu tun:</b> {behebung}\n\n<i>Weitere Runden helfen hier nicht – das Ticket ruht, bis die Maschine "
                  "repariert ist.</i>", projekt=esc(p["project"]), item=item_link(p["project"], wid), titel=esc(titel[:80]),
                  ursache=esc(kurz_fuer_handy(str(erg.get("ursache", "–")), 250)), behebung=esc(kurz_fuer_handy(behebung, 400))),
               [[{"text": tr("✅ Behoben – erneut versuchen"), "callback_data": f"blk_retry|{p['project']}|{wid}"},
                 {"text": tr("✋ Ich schaue selbst"), "callback_data": f"esc_hold|{p['project']}|{wid}"}]],
               projekt=p["project"])
    elif aktion == "neu_planen":
        set_mem(p, wid, lotse_anleitung=str(erg.get("anleitung") or "")[:4000], review_round=0, plan_checked=None,
                runs_PLAN=0, runs_UMSETZUNG=0, runs_NACHARBEIT=0, ci_failures=0)
        ado.update_item(p["project"], wid, {"System.State": "Ready for Agent"})
        ado.set_tags(p["project"], wid, remove=weg_tags + ["changes-requested"])
        ado.add_comment(p["project"], wid, kopf + f"\n\n**Was der neue Plan anders machen muss:**\n{erg.get('anleitung', '')}")
    else:
        aktion = "mensch"
        ado.set_tags(p["project"], wid, remove=["lotse"])
        frage = erg.get("frage") or erg.get("begruendung") or "Bitte entscheiden."
        opt = "\n".join(f"{i}. {o}" for i, o in enumerate(erg.get("optionen") or [], 1))
        ado.add_comment(p["project"], wid, kopf + f"\n\n**Frage:** {frage}" + (f"\n\n{opt}" if opt else ""))
        escalate_to_human(p, wid, titel, f"Ticket-Lotse: {frage}" + (f" – Vorschläge: {opt}" if opt else ""), ohne_lotse=True)
    eintrag = {"zeit": jetzt_iso(), "projekt": p["project"], "wid": wid, "titel": titel[:80], "anlass": art,
               "aktion": aktion, "ursache": str(erg.get("ursache", ""))[:200], "begruendung": str(erg.get("begruendung", ""))[:300]}
    with locked_json("lotse", default={"queue": [], "entscheidungen": []}) as l:
        l["entscheidungen"] = [eintrag] + l.get("entscheidungen", [])[:49]
    journal("lotse", projekt=p["project"], item=wid, aktion=aktion, anlass=art, ursache=eintrag["ursache"])
    symbol = {"fortsetzen": "🔁", "akzeptieren": "✅", "neu_planen": "🧭", "mensch": "🙋", "umgebung": "🔧"}[aktion]
    push_recent(f"{symbol} {p['project']} AB#{wid}: Lotse → {aktion}")
    if aktion not in ("mensch", "umgebung"):
        notify(tr("{symbol} <b>Ticket-Lotse: {aktion}</b> · {item}\n{titel}\n{inhalt}", symbol=symbol,
                  aktion=esc(tr(LOTSE_AKTION.get(aktion, aktion))), item=item_link(p['project'], wid), titel=esc(titel[:80]),
                  inhalt=esc(kurz_fuer_handy(eintrag['ursache'] + ' ' + eintrag['begruendung'], 300))), projekt=p["project"])


VORG_PLANUNG = ("Active", "In Review", "Closed", "Removed")   # Vorgänger hat einen fertigen Plan
VORG_UMSETZUNG = ("Closed", "Removed")                         # Vorgänger ist auf main


def offene_vorgaenger(p, it, genug=VORG_UMSETZUNG):
    vor = [_rel_nr(r["url"]) for r in it.get("relations") or []
           if r.get("rel") == "System.LinkTypes.Dependency-Reverse"]
    if not vor:
        return []
    return [i["id"] for i in ado.items(p["project"], vor) if i["fields"]["System.State"] not in genug]


def vorgaenger_fertig(p, it, genug=VORG_UMSETZUNG):
    """Vorgänger-Links (Predecessor): Planung, sobald alle Vorgänger einen Plan haben (Active+);
    Umsetzung erst, wenn alle Vorgänger Closed sind (Branch geht von main ab)."""
    offen = offene_vorgaenger(p, it, genug)
    m = mem(p, it["id"])
    if offen:
        if m.get("wartet_auf") != offen:
            set_mem(p, it["id"], wartet_auf=offen)
            log(f"AB#{it['id']} wartet auf Vorgänger {offen} ({'Planung' if genug is VORG_PLANUNG else 'Umsetzung'})")
        return False
    if m.get("wartet_auf"):
        set_mem(p, it["id"], wartet_auf=[])
    return True


# ================================================================ Gleichmäßiger Flow

def _rel_ids(it, rel):
    return [_rel_nr(r["url"]) for r in it.get("relations") or [] if r.get("rel") == rel]


def _rel_nr(url):
    """Nummer am Ende einer Beziehungs-URL (ADO …/workItems/123, Linear …/TEAM/123 oder …/TEAM-123)."""
    m = re.search(r"(\d+)/?$", str(url or ""))
    if not m:
        raise ValueError(f"Beziehung ohne Nummer: {url}")
    return int(m.group(1))


def engpass_zaehlen(items):
    """Je offenem Item: Zahl der offenen Nachfolger, direkt und transitiv (Successor-Links).
    Je mehr Items an einem hängen, desto früher wird es bedient (CI, Review, Nacharbeit, Umsetzung)."""
    offen = {i["id"] for i in items}
    nach = {i["id"]: [n for n in _rel_ids(i, "System.LinkTypes.Dependency-Forward") if n in offen] for i in items}
    for i in items:                       # Rückwärts-Links ergänzen, falls nur die Vorgänger-Seite geladen ist
        for v in _rel_ids(i, "System.LinkTypes.Dependency-Reverse"):
            if v in nach and i["id"] not in nach[v]:
                nach[v].append(i["id"])
    zahl = {}
    for wid in nach:
        gesehen, stapel = set(), list(nach[wid])
        while stapel:
            n = stapel.pop()
            if n not in gesehen and n != wid:
                gesehen.add(n)
                stapel.extend(nach.get(n, []))
        zahl[wid] = len(gesehen)
    return zahl


# ---------------------------------------------------------------- Reihenfolge ohne Merge-Konflikte
# Bisher ergab sich die Reihenfolge nur aus Backlog-Rang und Vorgänger-Links. Items, die dieselben Dateien ändern, liefen
# parallel und kollidierten beim Merge (Konflikt-Nacharbeit, Lehre „paralleles Umbenennen auf main“, ein Item).
# Jetzt: Jeder Plan nennt seine BEREICHE. Eine Umsetzung startet erst, wenn kein anderes Item mit überschneidenden
# Bereichen gerade umgesetzt wird oder einen offenen PR hat. Unter wartenden Items gewinnt der Engpass, dann der Rang.
BEREICH_SAMMELDATEIEN = {"pnpm-lock.yaml", "package-lock.json", "yarn.lock", "CLAUDE.md", "AGENTS.md",
                         "Directory.Packages.props", "docs/agenten/erkenntnisse.md", "README.md"}


def _bereich_norm(b):
    b = b.strip().strip("`'\"").replace("\\", "/")
    while b.endswith(("/**", "/*", "/")):
        b = b[:-3] if b.endswith("/**") else b[:-2] if b.endswith("/*") else b[:-1]
    return b.lstrip("./") if not b.startswith("db:") else b.lower()


def bereiche_aus_text(text):
    """Menge normalisierter Bereiche aus der letzten Zeile „BEREICHE: …“ eines Plans; leer, wenn keine da ist."""
    treffer = re.findall(r"BEREICHE:\s*(.+)", text or "")
    if not treffer:
        return set()
    return {b for b in map(_bereich_norm, re.split(r"[,;]", treffer[-1])) if b and b not in BEREICH_SAMMELDATEIEN}


def bereiche_ueberlappen(a, b):
    for x in a:
        for y in b:
            if x == y or x.startswith(y + "/") or y.startswith(x + "/"):
                return True
    return False


def item_bereiche(p, wid):
    """Bereiche des neuesten Plans; ohne BEREICHE-Zeile die der Plan-Prüfung. 10 Min. zwischengespeichert."""
    m = mem(p, wid)
    if time.time() - (m.get("bereiche_zeit") or 0) < 600:
        return set(m.get("bereiche") or [])
    plan_id, plan = latest_plan_comment(p, wid)
    b = bereiche_aus_text(plan) or set(m.get("bereiche_pc") or [])
    set_mem(p, wid, bereiche_plan=plan_id, bereiche=sorted(b), bereiche_zeit=time.time())
    return b


def bereich_belegt(cfg, p, it, laufend):
    """Hält dieses Item gerade Bereiche fest? Standard: nur solange daran entwickelt wird (Umsetzung/Nacharbeit läuft
    oder steht mit changes-requested an). Ein PR in Review/CI gibt seine Bereiche frei – sonst stand bei ~18 Min. CI
    je PR und einem CI-Platz die ganze Entwicklung still (2026-11-23 17:45: 22 Items geplant, 5 Claude-Plätze leer).
    Spätere Merge-Konflikte löst die Konflikt-Nacharbeit; reine Doku-Konflikte der Host selbst.
    bereich_bis_merge: true stellt das alte Verhalten her (Bereich belegt bis zum Merge)."""
    st = it["fields"]["System.State"]
    if it["id"] in laufend or (st == "Active" and has_tag(it, "changes-requested")):
        return True
    if cfg.get("bereich_bis_merge", True):
        # Standard seit 2.2: Ein Item hält seine Bereiche bis zum Merge. Items mit überschneidenden Bereichen laufen in
        # einer Spur nacheinander (keine Merge-Konflikte), alle anderen parallel. Mit Schnellprüfung im PR ist die Zeit
        # bis zum Merge kurz; „false“ stellt das alte Verhalten her (frei, sobald der PR in Review ist).
        return st == "In Review" or (st == "Active" and bool(eigene_prs(p, it)))
    return False


def reihenfolge_filtern(p, kandidaten, belegt, engpass, rang):
    """kandidaten: Umsetzungs-Jobs (UMSETZUNG/PLANCHECK) eines Projekts; belegt: {wid: bereiche} der Items in Arbeit.
    Liefert die startbaren Jobs. Zurückgestellte bekommen mem wartet_auf_bereich (Anzeige, kein Zeitgrenzen-Alarm)."""
    frei, belegt = [], dict(belegt)
    for j in sorted(kandidaten, key=lambda j: (-j.get("expedite", 0), -engpass.get(j["wid"], 0), rang.get(j["wid"], 10 ** 6))):
        b = item_bereiche(p, j["wid"])
        konflikt = sorted(w for w, bb in belegt.items() if w != j["wid"] and b and bb and bereiche_ueberlappen(b, bb))
        if konflikt and j["phase"] == "UMSETZUNG":
            if mem(p, j["wid"]).get("wartet_auf_bereich") != konflikt:
                set_mem(p, j["wid"], wartet_auf_bereich=konflikt)
                journal("reihenfolge", projekt=p["project"], item=j["wid"], wartet_auf=konflikt)
                log(f"AB#{j['wid']}: Umsetzung wartet – gleiche Bereiche wie {konflikt}")
            continue
        if mem(p, j["wid"]).get("wartet_auf_bereich"):
            set_mem(p, j["wid"], wartet_auf_bereich=[])
        frei.append(j)
        if j["phase"] == "UMSETZUNG":
            belegt[j["wid"]] = b
    return frei


def vorausplanung_ok(cfg, p, it, wartend_geplant):
    """Nicht beliebig weit eine Kette hinunter planen: Pläne veralten, und die Spalte „In Development“ füllt sich mit
    Items, an denen niemand arbeiten kann. Ab max_vorausgeplant wartenden Items werden nur noch Items geplant,
    deren Vorgänger schon auf main sind (oder expedite)."""
    if has_tag(it, "expedite") or wartend_geplant < cfg.get("max_vorausgeplant", 6):
        return True
    if not offene_vorgaenger(p, it, VORG_UMSETZUNG):
        return True
    if not mem(p, it["id"]).get("vorausplanung_gebremst"):
        set_mem(p, it["id"], vorausplanung_gebremst=True)
        log(f"AB#{it['id']}: Planung zurückgestellt – bereits {wartend_geplant} geplante Items warten auf Vorgänger")
    return False


def _engpass_grund(p, it, prs_offen):
    f = it["fields"]
    if has_tag(it, "needs-human"):
        return tr("wartet auf deine Entscheidung")
    if has_tag(it, "blocked"):
        return tr("blockiert")
    st = f["System.State"]
    if st == "In Review":
        pr = prs_offen.get(it["id"])
        if pr and pr.get("mergeStatus") == "conflicts":
            return tr("Merge-Konflikt, wird gelöst")
        return tr("in Prüfung")
    if st == "Active" and mem(p, it["id"]).get("wartet_auf"):
        return tr("wartet selbst auf Vorgänger")
    return tr({"Active": N_("in Umsetzung"), "Planning": N_("in Planung"), "Ready for Agent": N_("freigegeben, noch nicht begonnen"),
               "New": N_("noch nicht freigegeben")}.get(st, st))


def flow_waechter(cfg, p, items, proj_jobs, engpass):
    """Leerlauf erkennen: Kein Claude-Job für dieses Projekt möglich, obwohl offene Items da sind.
    Dann EINE kurze Meldung: woran es hängt (Engpass) und welche unabhängigen Items freigegeben werden könnten
    (Freigabe bleibt beim Menschen, Grundsatz 2). Gleiche Lage wird höchstens alle flow_meldung_h Stunden gemeldet."""
    if read_json("control").get("paused") or not cfg.get("flow_waechter", True):
        return
    if any(KIND[j["phase"]] == "claude" for j in proj_jobs):
        return
    with running_lock:
        if any(r["kind"] == "claude" and r["job"]["project"]["project"] == p["project"] for r in running.values()):
            return
    offen = [i for i in items if i["fields"]["System.State"] in ("Ready for Agent", "Planning", "Active", "In Review")]
    if not offen:
        return
    wartend = [i for i in offen if mem(p, i["id"]).get("wartet_auf")]
    # Engpässe: Items mit den meisten wartenden Nachfolgern, die nicht selbst nur warten
    eng = sorted((i for i in offen if engpass.get(i["id"], 0) and not mem(p, i["id"]).get("wartet_auf")),
                 key=lambda i: -engpass.get(i["id"], 0))[:2]
    kandidaten = []
    for i in items:
        f = i["fields"]
        if (f["System.State"] == "New" and f.get("Custom.AutonomyLevel") != "Human Only"
                and not has_tag(i, "needs-human") and not has_tag(i, "blocked")
                and not offene_vorgaenger(p, i, VORG_UMSETZUNG)):
            kandidaten.append(i)
        if len(kandidaten) >= cfg.get("flow_kandidaten", 3):
            break
    lage = json.dumps([sorted(i["id"] for i in eng), sorted(i["id"] for i in kandidaten), len(wartend)])
    with locked_json("flow", default={}) as fl:
        alt = fl.get(p["project"], {})
        frisch = alt.get("lage") != lage
        faellig = time.time() - alt.get("zeit", 0) > cfg.get("flow_meldung_h", 4) * 3600
        if not (frisch or faellig):
            return
        fl[p["project"]] = {"lage": lage, "zeit": time.time()}
    prs_offen = {}
    for x in read_json("status").get("prs") or []:
        if x.get("projekt") == p["project"] and x.get("item"):
            prs_offen[x["item"]] = {"mergeStatus": x.get("merge")}
    zeilen = [tr("⏸ <b>Leerlauf</b> · {projekt}", projekt=esc(p['project'])),
              tr("Kein Ticket ist gerade bearbeitbar. {n} warten auf Vorgänger.", n=len(wartend))]
    if eng:
        zeilen.append("\n" + tr("<b>Daran hängt es</b>"))
        for i in eng:
            zeilen.append(f"• {item_link(p['project'], i['id'])} {esc(title(i)[:60])}: "
                          + tr("{grund} ({n} warten darauf)", grund=esc(_engpass_grund(p, i, prs_offen)), n=engpass.get(i['id'], 0)))
    knoepfe = []
    if kandidaten:
        zeilen.append("\n" + tr("<b>Ohne offene Vorgänger, sofort bearbeitbar</b>"))
        for i in kandidaten:
            zeilen.append(f"• {item_link(p['project'], i['id'])} {esc(title(i)[:70])}")
            knoepfe.append([{"text": tr("✅ {item} freigeben", item=item_ref(p['project'], i['id'])),
                             "callback_data": f"ready|{p['project']}|{i['id']}"}])
        zeilen.append("\n" + tr("Empfehlung: eines freigeben, damit die Agenten weiterarbeiten."))
    else:
        zeilen.append("\n" + tr("Im Backlog gibt es kein unabhängiges Item. Neue Stories ohne Vorgänger würden den Flow füllen."))
    notify("\n".join(zeilen), knoepfe or None, projekt=p["project"])
    journal("leerlauf", projekt=p["project"], wartend=len(wartend), engpass=[i["id"] for i in eng],
            kandidaten=[i["id"] for i in kandidaten])


# ================================================================ Vorab-Tor und Review-Runden

def _head(pr):
    return (pr.get("lastMergeSourceCommit") or {}).get("commitId") or ""


def vorab_noetig(cfg, p, wid, pr):
    """Regel 03, 5a als hartes Tor: CI und Review starten erst, wenn für den aktuellen Commit ein Vorab-Review ohne
    BLOCKER/MAJOR vorliegt. Ausnahmen: Erkenntnisse-PRs, PRs ohne Item, und PRs, deren Review schon bestanden war
    (danach kommen nur noch Konflikt-Merges)."""
    if not cfg.get("vorab_tor", False) or not wid or pr["sourceRefName"].startswith("refs/heads/agenten/"):
        return False
    m, pid = mem(p, wid), pr["pullRequestId"]
    if m.get(f"bestanden_pr_{pid}"):
        return False
    return m.get(f"vorab_ok_pr_{pid}") != _head(pr)


def job_vorab(cfg, job):
    p, pr, it_id, wid = job["project"], job["pr"], job["iteration"], job["wid"]
    pid, head = pr["pullRequestId"], _head(pr)
    branch = pr["sourceRefName"].replace("refs/heads/", "")
    # Codex bevorzugt (anderer Hersteller). Im Codex-Limit prüft eine frische, nur lesende Claude-Session.
    # Sind beide im Limit, wird gewartet – durchgewunken wird nie wegen eines Limits.
    engine = "codex" if not is_limited("codex") else ("claude" if not is_limited("claude") else None)
    if engine is None:
        return
    lp = logfile(p, wid, "VORAB")
    set_running(job, model=(cfg.get("codex_model") or "Codex") if engine == "codex" else "sonnet (Ersatz)", log=str(lp))
    ado.post_status(p["project"], p["repo_id"], pid, "ci", "pending", "Vorab-Review läuft", it_id)
    vorrunde = mem(p, wid).get(f"vorab_vorrunde_pr_{pid}") or {}
    extra = {"VORAB_ENGINE": engine}
    if vorrunde.get("datei") and vorrunde.get("head") and vorrunde["head"] != head and Path(vorrunde["datei"]).is_file():
        extra.update(VORAB_VORRUNDE=vorrunde["datei"], VORAB_SEIT=vorrunde["head"])
    with worktree(p, f"origin/{branch}", f"PR{pid}-vorab") as wt:
        if extra.get("VORAB_SEIT"):
            git(wt, "fetch", "-q", "origin", extra["VORAB_SEIT"], check=False)
        rc, reason = run_logged(["python3", str(BASE_DIR / "bin" / "vorab-review.py"),
                                 cfg.get("codex_model") or "gpt-6.2-sol", str(wid)],
                                wt, lp, cfg.get("timeouts_min", {}).get("VORAB", 15) * 60,
                                env=node_env(extra))
    if reason == "stalled":
        ado.post_status(p["project"], p["repo_id"], pid, "ci", "notSet", "Wächter: Vorab-Review hing, wird wiederholt", it_id)
        handle_stall(cfg, p, wid, "VORAB", lp)
        return
    text = lp.read_text(errors="replace") if lp.exists() else ""
    lauf = text.rsplit("\n===== ", 1)[-1]
    treffer = re.findall(r"^VORAB: (\d+) BLOCKER, (\d+) MAJOR\s*$", lauf, re.M)
    m = mem(p, wid)
    if not treffer:
        n = m.get(f"vorab_ausfall_pr_{pid}", 0) + 1
        journal("vorab", projekt=p["project"], item=wid, pr=pid, ergebnis="ohne Ergebnis", versuch=n, engine=engine)
        if n < cfg.get("vorab_max_ausfall", 2):
            set_mem(p, wid, **{f"vorab_ausfall_pr_{pid}": n})
            ado.post_status(p["project"], p["repo_id"], pid, "ci", "notSet", "Vorab-Review ohne Ergebnis – neuer Versuch", it_id)
            return
        # Werkzeug fällt wiederholt aus: den Flow nicht anhalten. Das Review entscheidet, Prozess-Lernen sieht das Signal.
        set_mem(p, wid, **{f"vorab_ausfall_pr_{pid}": 0, f"vorab_ok_pr_{pid}": head})
        journal("vorab_ausgefallen", projekt=p["project"], item=wid, pr=pid, engine=engine)
        ado.post_status(p["project"], p["repo_id"], pid, "ci", "notSet", "Vorab-Review ausgefallen – CI folgt", it_id)
        return
    b, mj = (int(x) for x in treffer[-1])
    set_mem(p, wid, **{f"vorab_ausfall_pr_{pid}": 0})
    if b + mj == 0:
        set_mem(p, wid, **{f"vorab_ok_pr_{pid}": head})
        journal("vorab", projekt=p["project"], item=wid, pr=pid, ergebnis="ok", engine=engine)
        ado.post_status(p["project"], p["repo_id"], pid, "ci", "notSet", "Vorab-Review ohne Befund – CI folgt", it_id)
        push_recent(f"🔎 {p['project']} PR {pid} Vorab-Review ohne Befund")
        return
    n = m.get(f"vorab_runden_pr_{pid}", 0) + 1
    set_mem(p, wid, **{f"vorab_runden_pr_{pid}": n})
    journal("vorab", projekt=p["project"], item=wid, pr=pid, ergebnis="befunde", blocker=b, major=mj, runde=n, engine=engine)
    if n > cfg.get("vorab_max_nacharbeit", 2):
        # Nach zwei Vorab-Nacharbeiten entscheidet das eigentliche Review (kein Endlos-Kreisel vor dem Review)
        set_mem(p, wid, **{f"vorab_ok_pr_{pid}": head})
        ado.post_status(p["project"], p["repo_id"], pid, "ci", "notSet", "Vorab-Befunde offen – Review entscheidet", it_id)
        return
    befunde = lauf.split("\n", 1)[-1].strip()
    vr = STATE_DIR_VORAB / f"{p['project']}-PR{pid}.md"
    vr.parent.mkdir(parents=True, exist_ok=True)
    vr.write_text(befunde[-8000:])
    set_mem(p, wid, **{f"vorab_vorrunde_pr_{pid}": {"datei": str(vr), "head": head}})
    ado.add_comment(p["project"], wid,
                    f"**🔎 Vorab-Review (Agent-Host), Durchgang {n}: {b} BLOCKER, {mj} MAJOR**\n\n"
                    "CI und Review starten erst nach einem Vorab-Review ohne BLOCKER/MAJOR. Bitte in der Nacharbeit "
                    "beheben und je BLOCKER einen Test ergänzen. Das verbraucht keine Review-Runde.\n\n" + befunde[-6000:])
    if ado.item(p["project"], wid)["fields"]["System.State"] == "In Review":
        ado.update_item(p["project"], wid, {"System.State": "Active"})
    ado.set_tags(p["project"], wid, add=["changes-requested"])
    board_spalte(p, wid, "In Development")   # Nacharbeit ist Entwicklung, nicht „Planned“ (2026-11-23)
    ado.post_status(p["project"], p["repo_id"], pid, "ci", "failed", f"Vorab-Review: {b} BLOCKER, {mj} MAJOR – Nacharbeit", it_id)
    push_recent(f"🔎 {p['project']} AB#{wid}: Vorab-Befunde → Nacharbeit")


def review_fehlrunden(p, wid, pid):
    """Zahl der NICHT bestandenen Reviews dieses PRs. Runde = Fehlrunden + 1: ein erneutes Review nach bestandenem
    Review (z. B. nach einem Konflikt-Merge) ist keine neue Runde. Altbestand wird einmalig aus dem Journal übernommen."""
    k = f"fehlrunden_pr_{pid}"
    m = mem(p, wid)
    if k in m:
        return m[k]
    n = 0
    for f in sorted((HOME / "agent-host" / "journal").glob("*.jsonl"))[-2:]:
        for zeile in f.read_text(errors="replace").splitlines():
            try:
                e = json.loads(zeile)
            except json.JSONDecodeError:
                continue
            if e.get("ereignis") == "review" and e.get("pr") == pid and e.get("urteil") in ("fail", "escalate"):
                n += 1
    set_mem(p, wid, **{k: n})
    return n


def queue_lernen(project, wid, titel):
    with locked_json("lernen", default={"queue": []}) as l:
        if not any(x["project"] == project and x["wid"] == wid for x in l.setdefault("queue", [])):
            l["queue"].append({"project": project, "wid": wid, "title": titel})


def job_lernen(cfg, job):
    p, wid = job["project"], job["wid"]
    with locked_json("lernen", default={"queue": []}) as l:
        l["queue"] = [x for x in l.get("queue", []) if not (x["project"] == p["project"] and x["wid"] == wid)]
    branch = "agenten/erkenntnisse"
    base = Path(os.path.expanduser(p["path"]))
    remote = git(base, "ls-remote", "--heads", "origin", branch, check=False).stdout.strip()
    lp = logfile(p, wid, "LERNEN")
    set_running(job, model=cfg.get("codex_model") or "Codex", log=str(lp))
    # Befunde auch aus abgeschlossenen PRs des Produkt-Repos; verwaiste Verknüpfungen überspringen
    verknuepft = linked_pr_ids(ado.item(p["project"], wid), p["repo_id"])
    prs = [x for x in (pr_oder_none(p, pid, wid) for pid in verknuepft) if x]
    befunde = []
    for pid in (x["pullRequestId"] for x in prs):
        for t in ado.pr_threads(p["project"], p["repo_id"], pid):
            cs = [c for c in t.get("comments", []) if c.get("commentType") == "text"]
            if cs and not t.get("isDeleted"):
                befunde.append(f"### PR {pid}, Thread {t['id']} ({t.get('status')})\n\n{cs[0]['content']}")
    # Regel 11: Erkenntnisse aus den PR-Beschreibungen und Fehler-Ereignisse aus dem Journal
    pr_erk = []
    for x in prs:
        pid, d = x["pullRequestId"], x.get("description") or ""
        m = re.search(r"#+\s*Erkenntnisse\s*\n(.*?)(\n#+\s|\Z)", d, re.S)
        if m and m.group(1).strip():
            pr_erk.append(f"- [PR {pid}] " + re.sub(r"\s+", " ", m.group(1).strip())[:800])
    fehler = [f"- {e['zeit'][:16]} {e['ereignis']}: " + json.dumps({k: v for k, v in e.items() if k not in ('zeit', 'ereignis', 'projekt', 'item')}, ensure_ascii=False, default=str)[:300]
              for e in journal_week(60) if e.get("item") == wid and e.get("projekt") == p["project"]
              and (e["ereignis"] in ("eskaliert", "reparatur", "abbruch", "fehler", "git_fehler", "aufraeumen_fehlgeschlagen") or "fail" in str(e.get("ergebnis", "")).lower()
                   or e.get("rc") not in (None, 0))]
    kontext = (item_context(p, wid) + "\n## Review-Befunde und Berichte aus den PR-Threads\n\n" + "\n\n".join(befunde[:40])
               + "\n## Erkenntnisse aus den PR-Beschreibungen\n" + ("\n".join(pr_erk) or "keine")
               + "\n## Fehler-Ereignisse dieses Items (Journal)\n" + ("\n".join(fehler[:30]) or "keine"))
    with worktree(p, f"origin/{branch}" if remote else "origin/main", f"AB{wid}-lernen", branch=branch) as wt:
        # main zuerst einmischen: Sonst gerät der Erkenntnisse-PR in einen Merge-Konflikt, sobald auf main etwas an der
        # Datei geändert wird, und bleibt trotz Freigabe liegen (2026-11-23: ein PR). Konflikt in der Erkenntnis-Datei
        # löst Codex unten mit (beide Fassungen zusammenführen); Konflikte in anderen Dateien → Merge abbrechen, melden.
        vorher = git(wt, "rev-parse", "HEAD").stdout.strip()
        konflikt = False
        if remote:
            r = git(wt, "merge", "--no-edit", "-q", "origin/main", check=False)
            if r.returncode != 0:
                offen = git(wt, "diff", "--name-only", "--diff-filter=U", check=False).stdout.split()
                if offen == [ERKENNTNISSE_DATEI]:
                    konflikt = True
                else:
                    git(wt, "merge", "--abort", check=False)
                    journal("lernen", projekt=p["project"], item=wid, ergebnis=f"Merge-Konflikt außerhalb der Erkenntnisse: {offen}")
                    notify(tr("⚠️ Erkenntnisse-Branch: Konflikt mit main in {dateien} – bitte ansehen.", dateien=esc(', '.join(offen))))
                    return
        prompt = ((BASE_DIR / "lernen.md").read_text().replace("$WORK_ITEM_ID", str(wid))
                  .replace("$PROJECT", ado_projekt(p["project"])).replace("$TEAM", str(p.get("team") or "")).replace("$ORG", str(p.get("org") or "")).replace("$KONTEXT", kontext))
        prompt += tracker_hinweis(p) + SCHREIBREGELN + sprach_hinweis()
        if konflikt:
            prompt += ("\n\n## Zuerst: Merge-Konflikt auflösen (Hinweis des Dispatchers)\n"
                       f"`{ERKENNTNISSE_DATEI}` enthält Konfliktmarker (<<<<<<< ======= >>>>>>>) zwischen diesem Branch und "
                       "`main`. Nimm die Fassung von `main` als Ausgangspunkt und übertrage Lehren und Präzisierungen "
                       "des Lern-Branches in ihr Format. Prüfe die fertige Fassung gegen beide Seiten: Quellen, "
                       "Testfälle und Sollzustände erhalten, jeden Eintrag im Format von `main` schreiben, "
                       "Konfliktmarker entfernen. Dann neue Lehren ergänzen.\n")
        cmd = ["codex", "exec", "--dangerously-bypass-approvals-and-sandbox", "--skip-git-repo-check", "-C", str(wt),
               "-m", cfg.get("codex_model") or "gpt-6.2-sol", "-c", 'model_reasoning_effort="low"', "-"]
        _, _, label = codex_lauf(cfg, "LERNEN", cmd, wt, lp, 20 * 60, prompt, p=p, wid=wid)
        set_running(job, model=label)
        try:
            erg = json.loads((wt / "lernen.json").read_text())
        except (FileNotFoundError, json.JSONDecodeError):
            erg = {}
        (wt / "lernen.json").unlink(missing_ok=True)
        if erg.get("prozess"):
            prozess.signal_von_lernjob(sys.modules[__name__], p["project"], wid, erg["prozess"])
        if erg.get("pruefung"):
            try:
                if cfg.get("pruef_tickets", False):    # Standard aus: keine selbst erzeugte Arbeit im Backlog
                    pruefung_ticket(cfg, p, wid, erg["pruefung"])
            except Exception as e:
                log(f"Prüf-Ticket AB#{wid}: {e!r}")
        if konflikt and "<<<<<<<" in (wt / ERKENNTNISSE_DATEI).read_text(errors="replace"):
            git(wt, "merge", "--abort", check=False)
            journal("lernen", projekt=p["project"], item=wid, ergebnis="Konflikt mit main nicht aufgelöst")
            notify(tr("⚠️ Erkenntnisse-PR: Konflikt mit main konnte nicht automatisch aufgelöst werden."))
            return
        geaendert = bool(git(wt, "status", "--porcelain", "--", "docs/agenten/erkenntnisse.md").stdout.strip())
        gemischt = git(wt, "rev-parse", "HEAD").stdout.strip() != vorher
        if not geaendert and not konflikt:
            if gemischt:                        # main sauber eingemischt, keine neue Lehre: trotzdem pushen
                git(wt, "push", "-q", "origin", f"HEAD:refs/heads/{branch}")
                journal("lernen", projekt=p["project"], item=wid, ergebnis="main eingemischt, keine neue Lehre")
            else:
                journal("lernen", projekt=p["project"], item=wid, ergebnis="keine neue Lehre")
            return
        git(wt, "add", "docs/agenten/erkenntnisse.md")
        git(wt, "commit", "-q", "-m", f"Erkenntnisse aus AB#{wid}: {erg.get('zusammenfassung', 'aktualisiert')}\n\n"
            "Hilfe: keine Änderung, nur Hinweise für Agenten\n\nAB#" + str(wid))
        git(wt, "push", "-q", "origin", f"HEAD:refs/heads/{branch}")
    prs = [x for x in ado.active_prs(p["project"], p["repo_id"]) if x["sourceRefName"] == f"refs/heads/{branch}"]
    if prs:
        pr_id = prs[0]["pullRequestId"]
        ado.thread_anlegen(p["project"], p["repo_id"], pr_id, f"Ergänzt aus AB#{wid}: {erg.get('zusammenfassung', '')}", "closed")
    else:
        rid = p.get("mensch_reviewer_id") or cfg.get("mensch_reviewer_id")
        pr_id = ado.pr_anlegen(p["project"], p["repo_id"], branch, "main", "Erkenntnisse der Agenten aktualisieren",
                               "Vom Lern-Job vorgeschlagene, verallgemeinerte Lehren aus Reviews (Regel 03/04). "
                               "Bitte prüfen; weitere Lehren landen in diesem PR, bis er gemerged ist.",
                               work_item=p.get("wissen_item") or (cfg.get("wissen_item") or {}).get(p["project"], wid),
                               reviewer_pflicht=rid if rid and freigabe_aktiv(cfg) else None)
        wdh = str(erg.get("zusammenfassung", "")).startswith("WIEDERHOLT")
        werte = {"pr": pr_link(p['project'], p['repo'], pr_id), "inhalt": esc(erg.get('zusammenfassung', ''))}
        notify(tr("⚠️ Fehler wiederholt – Gegenmaßnahme verschärft · {pr}\n{inhalt}", **werte) if wdh
               else tr("📚 Neue Erkenntnisse vorgeschlagen · {pr}\n{inhalt}", **werte))
    journal("lernen", projekt=p["project"], item=wid, ergebnis=erg.get("zusammenfassung"), pr=pr_id)


def pruefung_ticket(cfg, p, wid, pr):
    """Wiederholte Lehre, die ein Hinweis nicht verhindert: Story für eine mechanische Prüfung (Skript, Lint-Regel,
    Test) anlegen und direkt freigeben – eine technische Leitplanke, keine fachliche Entscheidung. Je Titel nur einmal."""
    titel = str(pr.get("titel") or "").strip()[:120]
    if not titel:
        return
    with locked_json("lernen", default={"queue": []}) as l:
        erledigt = l.setdefault("pruef_tickets", {})
        if titel in erledigt:
            return
        erledigt[titel] = None
    beschreibung = md_to_html(f"{kennzeichnungs_regel_text()}\n\n{pr.get('beschreibung', '')}\n\n"
                              f"Anlass: wiederholter Review-Befund (zuletzt AB#{wid}). Ziel: Der Fehler fällt vor dem PR "
                              f"mechanisch auf (Prüfskript/Lint/Test in der CI), nicht erst im Review.")
    kriterien = md_to_html("\n".join(f"- {k}" for k in (pr.get("kriterien") or
                           ["Die Prüfung läuft im Prüfskript der CI und schlägt bei dem Fehlermuster fehl",
                            "Ein Test belegt Treffer und Nicht-Treffer der Prüfung",
                            "CLAUDE.md nennt den Befehl für die Selbstprüfung"])))
    it = ado.create_item(p["project"], "User Story", {
        "System.Title": f"Mechanische Prüfung: {titel}", "System.Description": beschreibung,
        "Microsoft.VSTS.Common.AcceptanceCriteria": kriterien, "System.Tags": "agent-vorschlag; prozess-pruefung"})
    neu = it["id"]          # bleibt in New: ein Mensch entscheidet, ob die Leitplanke gebaut wird (Regel 11)
    with locked_json("lernen", default={"queue": []}) as l:
        l.setdefault("pruef_tickets", {})[titel] = neu
    journal("pruef_ticket", projekt=p["project"], item=neu, anlass=wid, titel=titel)
    notify(tr("🛡 Vorschlag für eine Leitplanke (New) · {item}\n{titel}\nGrund: wiederholter Review-Befund ({anlass}).",
              item=item_link(p['project'], neu), titel=esc(titel), anlass=item_ref(p['project'], wid)), projekt=p["project"])


def kennzeichnungs_regel_text():
    return load_config().get("kennzeichnung") or "Info von Agent:"


def verbrauch_zeile(ev, sprache="de"):
    v = [e for e in ev if e["ereignis"] == "verbrauch"]
    if not v:
        return tr("Verbrauch: noch keine Messwerte", sprache=sprache)
    je = {}
    for e in v:
        k = f"{e.get('modell')}"
        je[k] = je.get(k, 0) + (e.get("api_gegenwert_usd") or 0)
    ges = sum(je.values()) or 1
    teile = " · ".join(f"{k} {100 * x / ges:.0f} %" for k, x in sorted(je.items(), key=lambda x: -x[1]))
    nach = sum(e.get("api_gegenwert_usd") or 0 for e in v if e.get("phase") == "NACHARBEIT")
    return tr("Claude-Verbrauch (API-Gegenwert {usd} $): {teile} · Nacharbeit {nacharbeit} % · Subagent-Aufrufe {subagenten}",
              sprache=sprache, usd=f"{ges:.0f}", teile=teile, nacharbeit=f"{100 * nach / ges:.0f}",
              subagenten=sum(e.get('subagenten') or 0 for e in v))


def journal_week(tage=7):
    ab = (datetime.now() - timedelta(days=tage)).isoformat()
    ev = []
    for f in sorted((HOME / "agent-host" / "journal").glob("*.jsonl"))[-2:]:
        for line in f.read_text().splitlines():
            try:
                e = json.loads(line)
            except json.JSONDecodeError:
                continue
            if e.get("zeit", "") >= ab:
                ev.append(e)
    return ev


def run_rueckschau(cfg):
    """Prozess-Rückschau (Codex, nur lesend): Bericht auf dem Host + Zusammenfassung per Telegram."""
    ev = journal_week()
    wichtig = [e for e in ev if e["ereignis"] in ("haenger", "reparatur", "git_timeout", "git_fehler", "eskaliert",
                                                   "zeitgrenze", "aufraeumen_fehlgeschlagen", "mensch")
               or (e["ereignis"] == "job_ende" and e.get("fehler"))]
    kontext = ("## Kennzahlen\n" + verbrauch_zeile(ev) + "\n"
               + f"Reviews: {sum(1 for e in ev if e['ereignis'] == 'review')}, davon Runde 1 bestanden: "
               + f"{sum(1 for e in ev if e['ereignis'] == 'review' and e.get('runde') == 1 and e.get('urteil') == 'pass')} "
               + f"von {sum(1 for e in ev if e['ereignis'] == 'review' and e.get('runde') == 1)}\n"
               + "## Reviews\n" + "\n".join(json.dumps(e, ensure_ascii=False) for e in ev if e["ereignis"] == "review")
               + "\n## Verbrauch je Lauf\n" + "\n".join(json.dumps(e, ensure_ascii=False) for e in ev if e["ereignis"] == "verbrauch")
               + "\n## Vorfälle, Eskalationen, menschliche Eingriffe\n" + "\n".join(json.dumps(e, ensure_ascii=False) for e in wichtig))
    woche = datetime.now().strftime("%G-KW%V")
    ziel = HOME / "agent-host" / "wissen" / "rueckschau"
    ziel.mkdir(parents=True, exist_ok=True)
    bericht = ziel / f"{woche}.md"
    arbeit = HOME / "agent-host" / "state" / "rueckschau-arbeit"
    arbeit.mkdir(parents=True, exist_ok=True)
    (arbeit / "rueckschau.json").unlink(missing_ok=True)
    prompt = ((BASE_DIR / "rueckschau.md").read_text().replace("$BERICHT", str(bericht)).replace("$KONTEXT", kontext[:60000]))
    lp = LOG_DIR / f"{datetime.now():%Y-%m-%d}" / f"rueckschau-{datetime.now():%H%M%S}.log"
    lp.parent.mkdir(parents=True, exist_ok=True)
    codex_lauf(cfg, "RUECKSCHAU", ["codex", "exec", "--dangerously-bypass-approvals-and-sandbox", "--skip-git-repo-check",
                                   "-C", str(arbeit), "-m", cfg.get("codex_model") or "gpt-6.2-sol", "-"],
               arbeit, lp, 30 * 60, prompt)
    try:
        erg = json.loads((arbeit / "rueckschau.json").read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        notify(tr("⚠️ Prozess-Rückschau ohne Ergebnis (Protokoll auf dem Host)."))
        return
    zeilen = [tr("🔍 <b>Prozess-Rückschau {woche}</b>", woche=woche), esc(erg.get("zusammenfassung", ""))]
    for i, v in enumerate(erg.get("vorschlaege", [])[:7], 1):
        zeilen.append(f"{i}. {esc(v.get('titel', ''))} " + tr("<i>(Nutzen {nutzen}, Aufwand {aufwand})</i>",
                                                              nutzen=esc(v.get('nutzen', '?')), aufwand=esc(v.get('aufwand', '?'))))
    zeilen.append("\n" + tr("Bericht auf dem Host: <code>{pfad}</code>\nUmsetzen: Vorschlag nennen – Änderungen am Agent-Host gehen per PR.",
                            pfad=esc(str(bericht))))
    notify("\n".join(zeilen))
    journal("rueckschau", woche=woche, vorschlaege=len(erg.get("vorschlaege", [])), bericht=str(bericht))
    status_update(rueckschau=woche)


def rueckschau_due(cfg):
    now = datetime.now()
    angefordert = read_json("control").get("rueckschau_jetzt")
    faellig = now.weekday() == 0 and now.hour >= 9 and read_json("status").get("rueckschau") != now.strftime("%G-KW%V")
    if angefordert or faellig:
        with locked_json("control") as c:
            c["rueckschau_jetzt"] = False
        if steht(cfg, "codex"):
            return
        def lauf():
            hintergrund_start("_host#rueckschau", "RUECKSCHAU", f"Prozess-Rückschau {now:%G-KW%V}")
            try:
                run_rueckschau(cfg)
            finally:
                hintergrund_ende("_host#rueckschau")
        threading.Thread(target=lauf, daemon=True).start()


def weekly_report(cfg):
    """Montags ab 8 Uhr: Qualitätsbericht der letzten 7 Tage aus dem Journal."""
    now = datetime.now()
    woche = now.strftime("%G-W%V")
    if now.weekday() != 0 or now.hour < 8 or read_json("status").get("wochenbericht") == woche:
        return
    ab = (now - timedelta(days=7)).isoformat()
    ev = []
    for f in sorted((HOME / "agent-host" / "journal").glob("*.jsonl"))[-2:]:
        for line in f.read_text().splitlines():
            try:
                e = json.loads(line)
            except json.JSONDecodeError:
                continue
            if e.get("zeit", "") >= ab:
                ev.append(e)
    reviews = [e for e in ev if e["ereignis"] == "review"]
    merged = [e for e in ev if e["ereignis"] == "gemerged"]
    erste = [e for e in reviews if e.get("runde") == 1]
    fp = sum(1 for e in erste if e.get("urteil") == "pass")
    runden = [e.get("runden") or 1 for e in merged]
    fehler = [e for e in ev if e["ereignis"] in ("git_timeout", "git_fehler", "aufraeumen_fehlgeschlagen") or e.get("fehler")]
    schnitt = f"{sum(runden) / len(runden):.1f}" if runden else "–"
    notify(tr("📈 <b>Wochenbericht Qualität</b>\nGemergt: {gemergt} · Ø Review-Runden: {schnitt}\n"
              "Review in Runde 1 bestanden: {fp}/{erste}\nEskalationen: {eskalationen} · Plan-Prüfungen: {planpruefungen}\n"
              "Betriebsfehler: {fehler} (Details: /fehler)\n", gemergt=len(merged), schnitt=schnitt, fp=fp, erste=len(erste),
              eskalationen=sum(1 for e in ev if e['ereignis'] == 'eskaliert'),
              planpruefungen=sum(1 for e in ev if e['ereignis'] == 'plancheck'), fehler=len(fehler))
           + verbrauch_zeile(ev, None))
    status_update(wochenbericht=woche)


# ================================================================ Wächter, Zustandsprüfung, Zeitgrenzen

def handle_stall(cfg, p, wid, phase, log_path):
    """Job hing (kein Protokoll-Fortschritt): einmal still wiederholen, beim zweiten Mal melden und blockieren."""
    key = f"stall_{phase}"
    n = (mem(p, wid).get(key, 0) if wid else 0) + 1
    if wid:
        set_mem(p, wid, **{key: n})
    journal("haenger", projekt=p["project"], item=wid, phase=phase, versuch=n, log=str(log_path))
    if n == 1:
        push_recent(f"🐕 {p['project']} AB#{wid}: {PHASE_LABEL.get(phase, phase)} hing – wird wiederholt")
        return
    if wid:
        mark_blocked(p, wid, f"Wächter: {PHASE_LABEL.get(phase, phase)} hing {n}-mal ohne Fortschritt im Protokoll.", log_path)
        set_mem(p, wid, **{key: 0})


def linear_fremd(name):
    from linear_github import fremder_status
    return fremder_status(name)


def linear_automatik_abschalten(cfg):
    """Linear: GitHub-Automatik der Teams abschalten (setzt sonst „In Progress“ beim PR). Fehlen dem Agenten die Rechte,
    einmal Bescheid geben – der Mensch schaltet sie in Linear ab."""
    if not hasattr(ado, "git_automatik_abschalten"):
        return
    for p in cfg.get("projects", []):
        if not p.get("linear_team"):
            continue
        try:
            erg = ado.git_automatik_abschalten(p["linear_team"])
        except Exception as e:  # noqa: BLE001 – Start nie daran scheitern lassen
            journal("linear_automatik_fehler", projekt=p["project"], fehler=str(e)[:300])
            continue
        if erg.get("automatik_aus"):
            journal("linear_automatik_aus", projekt=p["project"], automatik=erg["automatik_aus"])
        if erg.get("automatik_manuell"):
            journal("linear_automatik_manuell", projekt=p["project"], automatik=erg["automatik_manuell"])
            notify(tr("⚠️ <b>Linear-Automatik stört den Flow</b> · {team}\nBitte abschalten: Settings → Teams → {team} → "
                      "Workflow → Pull request automations ({was}). Nur „merge → Done“ darf bleiben.",
                      team=esc(p["linear_team"]), was=esc(", ".join(erg["automatik_manuell"]))), projekt=p["project"])


def state_check(cfg, all_items):
    """Zustandsprüfung bei jeder Abfrage: passt jedes Ticket zu einem gültigen nächsten Schritt? Bekannte Muster werden
    repariert (mit Journal), Meldungen gesammelt in einer Nachricht."""
    me = ado.me()["id"]
    reparaturen = []
    with running_lock:
        aktiv = {r["job"].get("wid") for r in running.values()}
    for p in cfg["projects"]:
        for it in all_items.get(p["project"], []):
            wid, st = it["id"], it["fields"]["System.State"]
            if not is_host_owned(it) or wid in aktiv:
                continue
            prs = eigene_prs(p, it)
            offen = [x for x in prs if x.get("status") == "active"]
            fertig = [x for x in prs if x.get("status") == "completed"]
            # 0) Linear: Agent-Ticket steht in einem fremden Status (z. B. „In Progress“ durch Linears GitHub-Automatik).
            #    Der Flow kennt ihn nicht – CI/Review liefen nie an. Zurück in den passenden Flow-Status.
            if st == "Active" and linear_fremd(it["fields"].get("Linear.State")) and not fertig:
                ado.update_item(p["project"], wid, {"System.State": "In Review" if offen else "Active"})
                reparaturen.append((p, wid, N_("Status von außerhalb des Flows (z. B. Linears GitHub-Automatik) → In Review")
                                    if offen else N_("Status von außerhalb des Flows (z. B. Linears GitHub-Automatik) → Active")))
                continue
            # a) In Review, PR schon gemerged → Closed nachziehen
            if st == "In Review" and fertig and not offen:
                # ADO kann das Ticket seit der Board-Abfrage bereits selbst geschlossen haben.
                # Nur den Stand reparieren, zu dem Zustand und PR-Verknüpfungen geprüft wurden.
                try:
                    ado.update_item(p["project"], wid, {"System.State": "Closed"}, revision=it["rev"])
                except RuntimeError:
                    if ado.item(p["project"], wid)["rev"] != it["rev"]:
                        continue  # neuer Stand: bei der nächsten Abfrage erneut beurteilen
                    raise
                reparaturen.append((p, wid, N_("PR war gemerged, Ticket stand noch auf In Review → Closed")))
            # b) In Review ohne jeden PR → zurück in die Umsetzung
            elif st == "In Review" and not prs and not any(pr_item_aus_namen(x, p) == wid for x in ado.active_prs(p["project"], p["repo_id"])):
                ado.update_item(p["project"], wid, {"System.State": "Active"})
                reparaturen.append((p, wid, N_("In Review ohne PR → Active (Umsetzung erneut)")))
            # c) In Review, Review des aktuellen Stands nicht bestanden, aber keine Nacharbeit angestoßen
            elif st == "In Review" and offen:
                pr = offen[-1]
                sperren = ("needs-human", "lotse", "changes-requested")
                if pr["createdBy"]["id"] != me or any(has_tag(it, tag) for tag in sperren):
                    continue
                it_id = ado.last_iteration(p["project"], p["repo_id"], pr["pullRequestId"])
                latest = {}
                for x in sorted(ado.pr_statuses(p["project"], p["repo_id"], pr["pullRequestId"]), key=lambda x: x["id"]):
                    if x.get("iterationId") == it_id and x.get("context", {}).get("genre") == "bee-agent":
                        latest[x["context"]["name"]] = x.get("state", "notSet")
                if latest.get("review") == "failed":
                    # Seit der Board-Abfrage kann der Review-Job den Fall an den Lotsen übergeben haben.
                    aktuell = ado.item(p["project"], wid)
                    if aktuell["fields"]["System.State"] != "In Review" or any(has_tag(aktuell, tag) for tag in sperren):
                        continue
                    ado.update_item(p["project"], wid, {"System.State": "Active"})
                    ado.set_tags(p["project"], wid, add=["changes-requested"])
                    reparaturen.append((p, wid, N_("Review nicht bestanden, aber keine Nacharbeit angestoßen → Nacharbeit")))
            # d) blocked → siehe blocker_pruefung (eigener Schritt)
        # e) Teil einer vom Menschen bestätigten Aufteilung liegt noch in New → die Zustimmung ist die Freigabe
        #    (2026-11-23: sieben Teil-Stories warteten auf eine zweite Freigabe, Nachfolger blockiert)
        for it in all_items.get(p["project"], []):
            if it["fields"]["System.State"] == "New" and has_tag(it, "aus-aufteilung"):
                ado.update_item(p["project"], it["id"], {"System.State": "Ready for Agent"})
                reparaturen.append((p, it["id"], N_("Teil einer bestätigten Aufteilung stand auf New → Ready for Agent")))
    for p, wid, was in reparaturen:
        journal("reparatur", projekt=p["project"], item=wid, was=was)
        ado.add_comment(p["project"], wid, f"**Agent-Host (Zustandsprüfung):** {was}.")
    for name in {p["project"] for p, _, _ in reparaturen}:
        notify(tr("🔧 <b>Automatisch repariert</b>") + "\n" + "\n".join(
            f"• {item_link(p['project'], w)}: {esc(tr(was))}" for p, w, was in reparaturen if p["project"] == name), projekt=name)


# ================================================================ Blocker-Prüfung

BLOCKER_STUFEN_H = [1, 2, 4, 8, 24]                     # Abstand vor dem n-ten automatischen Versuch
BLOCKER_MAX = {"agent": 3, "dispatcher": 2, "fortschritt": 1, "mensch": 0, "umgebung": 0}   # danach erst der Mensch
# „umgebung“: Die Maschine kann den Job nicht ausführen (Werkzeug, Bibliothek, Repo, Zugang fehlt). Kein automatischer
# Neuversuch und keine Nacharbeit – der Code ist nicht schuld; erst nach „Behoben – erneut versuchen“ geht es weiter.


def jetzt_iso():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def wartet_auf_mensch(p, it):
    m = mem(p, it["id"])
    return bool(m.get("blocker_eskaliert")) or m.get("blocked_art") in ("mensch", "umgebung")


def blocker_grund(p, wid):
    for c in ado.comments(p["project"], wid, top=5):
        t = html_to_text(c.get("text", ""))
        if "Agent-Host" in t or "BLOCKED" in t or "blockiert" in t.lower():
            return t[:900]
    return ""


def blocker_pruefung(cfg, all_items):
    """Regelmäßig (jede Abfrage) alle blockierten Items prüfen und – wo eindeutig – ohne Menschen fortsetzen:
    - offene Vorgänger: still warten; sobald alle Closed sind, sofort wieder aufnehmen (kein Fehlversuch);
    - sonst: mit wachsendem Abstand automatisch erneut aufnehmen (der Agent prüft den Blocker selbst neu);
    - erst wenn die Versuche je Art aufgebraucht sind, den Menschen einmal fragen; /stopp nie automatisch."""
    stufen = cfg.get("blocker_pruefung_h") or BLOCKER_STUFEN_H
    max_v = dict(BLOCKER_MAX, **(cfg.get("blocker_max_versuche") or {}))
    with running_lock:
        aktiv = {r["job"].get("wid") for r in running.values()}
    jetzt = datetime.now().astimezone()
    for p in cfg["projects"]:
        with projekt_kontext(p["project"]):
            for it in all_items.get(p["project"], []):
                wid = it["id"]
                if not has_tag(it, "blocked") or has_tag(it, "needs-human") or wid in aktiv or not is_host_owned(it):
                    continue
                m = mem(p, wid)
                art = m.get("blocked_art") or "agent"
                if not m.get("blocked_seit"):
                    set_mem(p, wid, blocked_seit=jetzt_iso(), blocked_art=art)
                    m = mem(p, wid)
                if art in ("mensch", "umgebung"):
                    continue
                offen = offene_vorgaenger(p, it)
                if offen:
                    if m.get("wartet_auf") != offen:
                        set_mem(p, wid, wartet_auf=offen)
                        log(f"AB#{wid} blockiert, wartet auf Vorgänger {offen} – wird automatisch fortgesetzt")
                    continue
                n = int(m.get("blocker_versuche") or 0)
                if m.get("wartet_auf"):
                    was = (f"Vorgänger {', '.join('#' + str(x) for x in m['wartet_auf'])} abgeschlossen → "
                           f"`blocked` entfernt, Item läuft automatisch weiter")
                    versuche = n      # neue Lage, kein Fehlversuch
                elif n >= max_v.get(art, 2):
                    if not m.get("blocker_eskaliert") and art != "mensch" and lotse_anfordern(
                            p, wid, title(it), "Blockiert, Neuversuche erschöpft: "
                            + kurz_fuer_handy(blocker_grund(p, wid) or m.get("blocked_grund") or "", 200), "blocker"):
                        set_mem(p, wid, blocker_eskaliert=True)
                        continue
                    if not m.get("blocker_eskaliert"):
                        grund = blocker_grund(p, wid)
                        notify(tr("⛔ <b>Blockiert – braucht dich</b> · {projekt} · {item}\n{titel}\n\n<b>Grund:</b> {grund}\n\n"
                                  "<i>{n} automatische Neuversuche ohne Erfolg.</i>", projekt=esc(p['project']),
                                  item=item_link(p['project'], wid), titel=esc(title(it)), n=n,
                                  grund=esc(kurz_fuer_handy(grund, 350)) if grund else tr("siehe Work Item")),
                               [[{"text": tr("🔁 Erneut versuchen"), "callback_data": f"blk_retry|{p['project']}|{wid}"},
                                 {"text": tr("✋ Ich schaue selbst"), "callback_data": f"esc_hold|{p['project']}|{wid}"}]],
                               projekt=p["project"])
                        set_mem(p, wid, blocker_eskaliert=True, notified_blocked=True)
                        journal("blocker_eskaliert", projekt=p["project"], item=wid, art=art, versuche=n)
                    continue
                else:
                    seit = datetime.fromisoformat(m["blocked_seit"])
                    sofort = n == 0 and "Zeitlimit" in (m.get("blocked_grund") or "") and arbeits_branch(p, wid)[0]
                    if not sofort and jetzt < seit + timedelta(hours=stufen[min(n, len(stufen) - 1)]):
                        continue
                    was = f"automatisch erneut aufgenommen (Versuch {n + 1}/{max_v.get(art, 2)}, Blocker-Art {art})"
                    versuche = n + 1
                try:
                    ado.set_tags(p["project"], wid, remove=["blocked"])
                    ado.add_comment(p["project"], wid, f"**Agent-Host (Blocker-Prüfung):** {was}.")
                except Exception as e:
                    log(f"Blocker-Prüfung AB#{wid}: {e!r}")
                    continue
                set_mem(p, wid, blocker_versuche=versuche, wartet_auf=[], blocked_seit=None, blocked_grund=None,
                        notified_blocked=False, runs_PLAN=0, runs_UMSETZUNG=0, runs_NACHARBEIT=0)
                journal("blocker_aufgehoben", projekt=p["project"], item=wid, art=art, versuche=versuche, was=was)
                push_recent(f"🔓 {p['project']} AB#{wid} {was.split(' → ')[0][:60]}")
                log(f"AB#{wid}: {was}")


GRENZEN_H = {"Planning": 2, "Active": 6, "In Review": 4}


def wartet_auf_pr_freigabe(cfg, p, it):
    """Offene PRs warten auf die Pflichtfreigabe für den aktuell geprüften Stand."""
    rid = p.get("mensch_reviewer_id") or cfg.get("mensch_reviewer_id")
    if not rid or not menschliche_freigabe_noetig(it, cfg):
        return False
    offen = [pr for pr in eigene_prs(p, it) if pr.get("status") == "active"]
    for pr in offen:
        if pr.get("isDraft") or pr.get("mergeStatus") != "succeeded" or not pr.get("autoCompleteSetBy"):
            return False
        if not any(r.get("id") == rid and r.get("isRequired") and r.get("vote", 0) < 10
                   for r in pr.get("reviewers") or []):
            return False
        pid = pr["pullRequestId"]
        stand = pr_stand(p, pid, ado.last_iteration(p["project"], p["repo_id"], pid))
        if stand.get("ci") != "succeeded" or stand.get("review") != "succeeded":
            return False
    return bool(offen)


def time_limits(cfg, all_items, gestartet=()):
    """Alte Ticket-Status ohne laufenden oder gerade gestarteten Job prüfen."""
    grenzen = dict(GRENZEN_H, **cfg.get("zeitgrenzen_h", {}))
    with running_lock:
        aktiv = {(r["job"]["project"]["project"], r["job"].get("wid")) for r in running.values()}
    aktiv.update(gestartet)
    for p in cfg["projects"]:
        for it in all_items.get(p["project"], []):
            f = it["fields"]
            st, wid = f["System.State"], it["id"]
            seit = f.get("Microsoft.VSTS.Common.StateChangeDate") or f.get("System.ChangedDate")
            if st not in grenzen or not seit or not is_host_owned(it) or (p["project"], wid) in aktiv or has_tag(it, "needs-human") \
                    or has_tag(it, "blocked") or has_tag(it, "lotse") \
                    or mem(p, wid).get("wartet_auf") or mem(p, wid).get("wartet_auf_bereich"):  # wartet – kein Hänger
                continue
            alter_h = (datetime.now().astimezone() - datetime.fromisoformat(seit.replace("Z", "+00:00"))).total_seconds() / 3600
            schluessel = f"{st}:{seit}"
            if alter_h < grenzen[st] or mem(p, wid).get("zeitgrenze_gemeldet") == schluessel:
                continue
            # ein Item: Freigabe-Erinnerungen gehören zum Durchfluss-Wächter, nicht zur Hängerbehandlung.
            if st == "In Review" and wartet_auf_pr_freigabe(cfg, p, it):
                continue
            m = mem(p, wid)
            # Selbstheilung: zuerst automatisch neu anstoßen (Zähler zurück, nächste Abfrage bewertet neu), mit wachsendem
            # Abstand; erst danach den Menschen fragen (Grundsatz: Mensch nur, wenn klar ist, dass es allein nicht geht).
            auto = m.get("auto_anstoss") or {}
            if auto.get("schluessel") != schluessel:
                auto = {"schluessel": schluessel, "n": 0}
            if auto["n"] < cfg.get("auto_anstoss_max", 2):
                if alter_h < grenzen[st] * (auto["n"] + 1):
                    continue
                auto["n"] += 1
                set_mem(p, wid, auto_anstoss=auto, runs_PLAN=0, runs_UMSETZUNG=0, runs_NACHARBEIT=0, notified_blocked=False,
                        stall_PLAN=0, stall_UMSETZUNG=0, stall_NACHARBEIT=0, fehler_pause=None)
                with locked_json("fehler_pause") as fp:
                    for k in [k for k in fp if k.startswith(f"{p['project']}#{wid}")]:
                        fp.pop(k)
                journal("auto_anstoss", projekt=p["project"], item=wid, status=st, stunden=round(alter_h, 1), nummer=auto["n"])
                push_recent(f"🔁 {p['project']} AB#{wid} steht {alter_h:.0f} h in {st} – automatisch neu angestoßen")
                continue
            if cfg.get("haenger_an_lotse", True) and lotse_anfordern(p, wid, f["System.Title"],
                                                                      f"steht {alter_h:.0f} h in {st} ohne Fortschritt", "haenger"):
                # Unbekanntes Muster: erst der Ticket-Lotse, dann der Mensch (Durchfluss-Wächter )
                set_mem(p, wid, zeitgrenze_gemeldet=schluessel)
                journal("zeitgrenze", projekt=p["project"], item=wid, status=st, stunden=round(alter_h, 1), an="lotse")
                continue
            notify(tr("⏰ <b>Ticket steht {stunden} h in „{status}“</b> · {projekt} · {item}\n{titel}\nTags: {tags} · zuletzt: {zuletzt}",
                      stunden=f"{alter_h:.0f}", status=esc(st), projekt=esc(p['project']), item=item_link(p['project'], wid),
                      titel=esc(f['System.Title']), tags=esc(f.get('System.Tags') or '–'), zuletzt=esc(m.get('letztes_ergebnis') or '–')),
                   [[{"text": tr("🔁 Neu anstoßen"), "callback_data": f"kick|{p['project']}|{wid}"},
                     {"text": tr("✋ Ich schaue selbst"), "callback_data": f"esc_hold|{p['project']}|{wid}"}]], projekt=p["project"])
            set_mem(p, wid, zeitgrenze_gemeldet=schluessel)
            journal("zeitgrenze", projekt=p["project"], item=wid, status=st, stunden=round(alter_h, 1))


# ================================================================ Durchfluss-Wächter
# Läuft in jeder Runde (gedrosselt), kostet keine
# Modellzeit und erledigt Eindeutiges selbst (Grundsatz 12):
#  A main rot: gleicher Testfehler in mehreren PRs → keine Nacharbeit, Bug mit expedite, CI nach Änderung auf main neu
#  B Stau vor dem Merge: CI und Review grün, aber kein Merge → Berichts-Threads schließen, Auto-Complete setzen,
#    menschliche Freigabe per Telegram-Knopf anfragen
#  C needs-human abräumen: Antwort liegt vor oder die genannten PRs sind gemergt
#  D Kennzahlen: Done, CI-Dauer, Schlange – Meldung nur bei Auffälligkeit
#  E Hänger mit unbekannter Ursache zuerst an den Ticket-Lotsen (in time_limits)
# Anlass: 24.11. vormittags – main eine Stunde rot (doppelte Befehlstabelle), PRs mit grüner Prüfung hingen an offenen
# Berichts-Threads und fehlender Freigabe, needs-human blieb nach Antwort stehen.

def _vom_agenten(text):
    """Text stammt vom Agenten (Kennzeichnung „Info von Agent:“ am Anfang) – Agent und Mensch teilen ein ADO-Konto."""
    import hostlib as _h
    kz = (_h.KENNZEICHNUNG or "Info von Agent:").rstrip(":")
    return kz in (text or "").lstrip()[:80]


def ci_signatur(lp):
    """Kennung eines CI-Fehlers: Schritt plus erster fehlgeschlagener Test (ohne Parameter). Ohne Testnamen None –
    ein Schritt allein (z. B. „Frontend: E2E“) scheitert aus zu vielen Gründen für einen Schluss auf main."""
    try:
        text = Path(lp).read_text(errors="ignore")
    except OSError:
        return None
    schritt = re.findall(r"Step failed: (.+?) \(exit", text)
    test = re.search(r"^failed (\S+?)(?:\(| \(|$)", text, re.M) or re.search(r"^\s*[✖×] (.+?)(?: \(\d|$)", text, re.M)
    if not schritt or not test:
        return None
    return f"{schritt[-1].strip()} :: {test.group(1).strip()}"


def _main_head(p):
    try:
        return ado.main_head(p["project"], p["repo_id"])
    except Exception:
        return None


def main_rot_pruefen(cfg, p, pr, wid, sig, lp):
    """True = der Fehler gehört zu main (offener Eintrag oder derselbe Fehler in einem anderen PR binnen 3 h).
    Dann keine Nacharbeit; frühere PRs mit demselben Fehler werden aus der Nacharbeit zurückgeholt."""
    if not cfg.get("main_rot_erkennen", True):
        return False
    pid, jetzt = pr["pullRequestId"], time.time()
    with locked_json("main_rot", default={"offen": {}, "verlauf": []}) as mr:
        verlauf = [v for v in mr.setdefault("verlauf", []) if jetzt - v["zeit"] < 3 * 3600]
        verlauf.append({"zeit": jetzt, "sig": sig, "projekt": p["project"], "pr": pid, "wid": wid})
        mr["verlauf"] = verlauf[-200:]
        offen = mr.setdefault("offen", {})
        if sig in offen:
            offen[sig]["prs"][str(pid)] = wid
            return True
        andere = {v["pr"]: v["wid"] for v in verlauf if v["sig"] == sig and v["pr"] != pid and v["projekt"] == p["project"]}
        if not andere:
            return False
        offen[sig] = {"seit": jetzt, "projekt": p["project"], "prs": {str(k): v for k, v in {**andere, pid: wid}.items()},
                      "main_head": _main_head(p), "bug": None}
    # Neu erkannt: Bug anlegen, frühere PRs aus der Nacharbeit holen, melden
    bug = None
    try:
        titel = f"main rot: {sig[:150]}"
        it = ado.create_item(p["project"], "Bug", {
            "System.Title": titel, "System.Tags": "agentic; expedite; main-rot", "Custom.AutonomyLevel": "Autonomous",
            "Microsoft.VSTS.TCM.ReproSteps": md_to_html(
                "Info von Agent:\n\nDer Durchfluss-Wächter hat denselben CI-Fehler in mehreren PRs gesehen: "
                f"{', '.join(f'PR {x}' for x in sorted({pid, *andere}))}. Der Fehler liegt damit auf `main`, nicht in den PRs. "
                f"Die PRs warten ohne Nacharbeit; ihre CI läuft nach jeder Änderung auf `main` neu.\n\nFehler: `{sig}`\n\n"
                f"```\n{log_tail(lp, 60)[-4000:]}\n```"),
            "Microsoft.VSTS.Common.AcceptanceCriteria": md_to_html(
                "- AC1: Der genannte Test ist auf `main` grün.\n- AC2: Ein Test oder eine Prüfung sichert die Ursache ab.")})
        bug = it["id"]
        ado.update_item(p["project"], bug, {"System.State": "Ready for Agent", "Microsoft.VSTS.Common.StackRank": 1})
    except Exception as e:
        log(f"main rot: Bug anlegen: {e!r}")
    with locked_json("main_rot", default={"offen": {}, "verlauf": []}) as mr:
        if sig in mr.get("offen", {}):
            mr["offen"][sig]["bug"] = bug
    for frueher_pr, frueher_wid in andere.items():
        try:
            it = ado.item(p["project"], frueher_wid)
            if it["fields"]["System.State"] == "Active" and has_tag(it, "changes-requested") \
                    and mem(p, frueher_wid).get("ci_failures", 0) > 0:
                ado.set_tags(p["project"], frueher_wid, remove=["changes-requested"])
                ado.update_item(p["project"], frueher_wid, {"System.State": "In Review"})
                set_mem(p, frueher_wid, ci_failures=max(0, mem(p, frueher_wid).get("ci_failures", 1) - 1))
                ado.add_comment(p["project"], frueher_wid, f"**Durchfluss-Wächter:** Der CI-Fehler kam von `main` "
                                f"(derselbe Fehler in mehreren PRs, Bug AB#{bug}). Keine Nacharbeit nötig – die CI läuft "
                                "nach der Korrektur auf `main` automatisch neu.")
        except Exception as e:
            log(f"main rot: PR {frueher_pr} zurückholen: {e!r}")
    journal("main_rot", projekt=p["project"], sig=sig, prs=sorted({pid, *andere}), bug=bug)
    notify(tr("🚨 <b>main ist rot</b> · {projekt}\nDerselbe Fehler in {n} PRs: {fehler}", projekt=esc(p['project']),
              n=len(andere) + 1, fehler=esc(sig[:120])) + "\n"
           + (tr("Bug {item} per Fastlane eingeplant.", item=item_link(p['project'], bug)) + " " if bug else "")
           + tr("Die PRs warten ohne Nacharbeit und laufen nach der Korrektur automatisch neu."), projekt=p["project"])
    return True


def main_rot_gruen(p, pid):
    """Grüne CI eines PRs: aus offenen main-rot-Einträgen entfernen; ohne PRs ist der Eintrag erledigt.
    Ein erledigter Eintrag zieht seinen Bug zurück, wenn dafür noch kein PR existiert – main wurde inzwischen von einem
    anderen Merge repariert (24.11.: Vertrag Teil 2 gemergt, Test im Zielprojekt kam Sekunden später)."""
    erledigt = []
    try:
        with locked_json("main_rot", default={"offen": {}, "verlauf": []}) as mr:
            for sig, e in list(mr.get("offen", {}).items()):
                if e.get("projekt") == p["project"] and str(pid) in e.get("prs", {}):
                    del e["prs"][str(pid)]
                    e["gruen"] = True
                    if not e["prs"]:
                        del mr["offen"][sig]
                        journal("main_rot_behoben", projekt=p["project"], sig=sig)
                        erledigt.append(e)
    except Exception as e:
        log(f"main rot grün: {e!r}")
    for e in erledigt:
        bug = e.get("bug")
        if not bug:
            continue
        try:
            it = ado.item(p["project"], bug)
            if it["fields"]["System.State"] in ("Closed", "Removed") or linked_pr_ids(it):
                continue
            ado.add_comment(p["project"], bug, "**Durchfluss-Wächter:** main ist wieder grün – ein anderer Merge hat den Fehler "
                            "behoben, die wartenden PRs sind grün. Der Bug wird ohne Änderung zurückgezogen.")
            ado.update_item(p["project"], bug, {"System.State": "Removed"})
            journal("main_rot_bug_zurueckgezogen", projekt=p["project"], item=bug)
            push_recent(f"🧹 {p['project']} AB#{bug}: main-rot-Bug zurückgezogen (main wieder grün)")
        except Exception as ex:
            log(f"main rot: Bug {bug} zurückziehen: {ex!r}")


def main_rot_neu_anstossen(cfg, p):
    """Hat sich main seit der Erkennung geändert, CI der wartenden PRs neu anstoßen (Status notSet → CI-Job).
    Einträge älter als 24 h ohne Fortschritt verfallen (dann greift wieder die normale Nacharbeit)."""
    with locked_json("main_rot", default={"offen": {}, "verlauf": []}) as mr:
        offen = {k: v for k, v in mr.get("offen", {}).items() if v.get("projekt") == p["project"]}
        for sig, e in offen.items():
            if time.time() - e.get("seit", 0) > 24 * 3600:
                del mr["offen"][sig]
                journal("main_rot_verfallen", projekt=p["project"], sig=sig)
    for sig, e in offen.items():
        head = _main_head(p)
        if not head or head == e.get("main_head"):
            continue
        for pid in list(e.get("prs", {})):
            try:
                it_id = ado.last_iteration(p["project"], p["repo_id"], int(pid))
                ado.post_status(p["project"], p["repo_id"], int(pid), "ci", "notSet",
                                "main hat sich geändert – CI wird wiederholt (Durchfluss-Wächter)", it_id)
            except Exception as ex:
                log(f"main rot: CI PR {pid} neu: {ex!r}")
        with locked_json("main_rot", default={"offen": {}, "verlauf": []}) as mr:
            if sig in mr.get("offen", {}):
                mr["offen"][sig]["main_head"] = head
        journal("main_rot_neu_angestossen", projekt=p["project"], sig=sig, prs=list(e.get("prs", {})), main=head[:10])


def stau_vor_merge(cfg, p):
    """PRs mit grüner CI und grünem Review, die nicht mergen: Eindeutiges selbst lösen, Freigaben anfragen."""
    me = ado.me()["id"]
    rid = p.get("mensch_reviewer_id") or cfg.get("mensch_reviewer_id")
    for pr in ado.active_prs(p["project"], p["repo_id"]):
        if pr["createdBy"]["id"] != me or pr.get("isDraft"):
            continue
        pid = pr["pullRequestId"]
        it_id = ado.last_iteration(p["project"], p["repo_id"], pid)
        stand = pr_stand(p, pid, it_id)
        if stand.get("ci") != "succeeded" or stand.get("review") != "succeeded" or pr.get("mergeStatus") == "conflicts":
            continue
        # 1. eigene Berichts- und Hinweis-Threads blockieren die Regel „Kommentare aufgelöst“
        eigene, fremde = [], []
        for t in ado.pr_threads(p["project"], p["repo_id"], pid):
            cs = [c for c in t.get("comments", []) if c.get("commentType") == "text"]
            if t.get("isDeleted") or t.get("status") not in ("active", "pending") or not cs:
                continue
            (eigene if cs[0]["author"]["id"] == me and _vom_agenten(cs[0]["content"]) else fremde).append(t["id"])
        if eigene:
            tidy_threads(p, pid, "pass")
            journal("stau_threads_geschlossen", projekt=p["project"], pr=pid, threads=eigene)
            push_recent(f"🧹 {p['project']} PR {pid}: {len(eigene)} erledigte Agenten-Threads geschlossen")
        # 2. Auto-Complete fehlt
        if not pr.get("autoCompleteSetBy"):
            ado.set_autocomplete(p["project"], p["repo_id"], pid)
            journal("stau_autocomplete", projekt=p["project"], pr=pid)
        # 3. Pflicht-Freigabe abgeschaltet: verbliebenen Pflicht-Reviewer (aus älteren Läufen) optional machen
        stimme = next((r.get("vote", 0) for r in pr.get("reviewers", []) if r.get("id") == rid), None)
        if not freigabe_aktiv(cfg) and stimme is not None and stimme < 10 \
                and any(r.get("isRequired") and r.get("id") == rid for r in pr.get("reviewers", [])):
            # PATCH ändert isRequired nicht (ADO: „Either isFlagged or hasDeclined must be set“) → PUT wie reset_human_vote
            ado.reviewer_setzen(p["project"], p["repo_id"], pid, rid, stimme, False)
            journal("stau_freigabe_entfallen", projekt=p["project"], pr=pid)
            push_recent(f"🔓 {p['project']} PR {pid}: Pflicht-Freigabe entfällt – Merge per Auto-Complete")
            stimme = None
        # 4. menschliche Freigabe (nur wenn aktiv) / offene Threads von Menschen → einmal je Stand, dann alle 4 h erinnern
        braucht = (stimme is not None and stimme < 10 and any(r.get("isRequired") and r.get("id") == rid
                                                               for r in pr.get("reviewers", []))) or fremde
        if not braucht:
            continue
        schluessel = f"stau_gemeldet_pr_{pid}"
        with locked_json("waechter", default={}) as w:
            alt = w.get(schluessel) or {}
            if alt.get("iteration") == it_id and time.time() - alt.get("zeit", 0) < cfg.get("stau_erinnern_h", 4) * 3600:
                continue
            w[schluessel] = {"iteration": it_id, "zeit": time.time()}
        wids = ado.pr_work_items(p["project"], p["repo_id"], pid)
        grund = "wartet auf deine Freigabe" if stimme is not None and stimme < 10 else ""
        if fremde:
            grund = (grund + " und " if grund else "") + f"{len(fremde)} offene Kommentare von Menschen"
        freigabe = stimme is not None and stimme < 10
        if freigabe and fremde:
            grund_t = tr("wartet auf deine Freigabe und {n} offene Kommentare von Menschen", n=len(fremde))
        elif fremde:
            grund_t = tr("{n} offene Kommentare von Menschen", n=len(fremde))
        else:
            grund_t = tr("wartet auf deine Freigabe") if freigabe else ""
        notify(tr("⏳ <b>Fertig, aber nicht gemergt</b> · {pr}", pr=pr_link(p['project'], p['repo'], pid))
               + (f" · {item_link(p['project'], wids[0])}" if wids else "")
               + f"\n{esc(pr['title'][:90])}\n" + tr("CI und Review grün, {grund}.", grund=grund_t),
               [[{"text": tr("✅ Freigeben"), "callback_data": f"pr_ok|{p['project']}|{pid}"}]] if not fremde else None,
               projekt=p["project"])
        journal("stau_freigabe_angefragt", projekt=p["project"], pr=pid, grund=grund)


def _regelwerk_prs(p):
    """PRs im Regelwerk-Repo (agentic-flow) der letzten Zeit, offen und abgeschlossen. Linear-Rechner: keine – das
    Regelwerk liegt dort im Maschinen-Repo und kommt mit den Versionen (Änderungen nur per PR eines Menschen)."""
    if p.get("linear_team") or hostlib.tracker_art() == "linear":
        return []
    try:
        return ado.prs_alle(p["project"], p.get("regelwerk_repo", "agentic-flow"))
    except Exception as e:
        log(f"Regelwerk-PRs {p['project']}: {e!r}")
        return []


def vertrag_prs_mergen(cfg, p):
    """Regelwerk-PRs des Agenten ohne menschliche Freigabe mergen, kurze Info an den Menschen (Durchfluss-Wächter).
    Gilt für Vertrags-PRs und Regel-PRs (eine kurze Info reicht). Ausgenommen bleiben fachliche Specs (specs/ außer specs/api/) – die Spec ist die fachliche Wahrheit
    (Grundsatz 11). Vom Agenten = Beschreibung oder Titel trägt die Kennzeichnung (Agent und Mensch teilen ein Konto)."""
    if not cfg.get("vertrag_automerge", True):
        return
    repo = p.get("regelwerk_repo", "agentic-flow")
    me = ado.me()["id"]
    for pr in [x for x in _regelwerk_prs(p) if x.get("status") == "active"]:
        pid = pr["pullRequestId"]
        vom_agenten = _vom_agenten(pr.get("title", "")) or _vom_agenten(pr.get("description", ""))
        if pr.get("isDraft") or pr.get("createdBy", {}).get("id") != me or not vom_agenten \
                or pr.get("mergeStatus") != "succeeded":
            continue
        try:
            pfade = ado.pr_geaenderte_pfade(p["project"], repo, pid)
            if not pfade:
                continue
            fachlich = [x for x in pfade if x.startswith("/specs/") and not x.startswith("/specs/api/")]
            if fachlich:
                continue                      # fachliche Spec-Änderung → bleibt beim Menschen
            vertrag = all(x.startswith("/specs/api/") for x in pfade)
            if not vertrag and not cfg.get("regel_automerge", True):
                continue
            ado.pr_mergen(p["project"], repo, pr, f"{pr['title']} – automatisch gemergt (Durchfluss-Wächter)")
        except Exception as e:
            log(f"Regelwerk-PR {pid}: {e!r}")
            continue
        art = "Vertrag" if vertrag else "Regel"
        journal("vertrag_gemergt" if vertrag else "regel_gemergt", projekt=p["project"], pr=pid,
                titel=pr.get("title", "")[:120], dateien=len(pfade))
        notify(tr("📜 Vertrag gemergt (ohne Freigabe) · PR {pr}\n{titel}", pr=pid, titel=esc(pr.get('title', '')[:110])) if vertrag
               else tr("📜 Regel gemergt (ohne Freigabe) · PR {pr}\n{titel}", pr=pid, titel=esc(pr.get('title', '')[:110])),
               projekt=p["project"])


def _gitlink(repo, ref, pfad=".agent-rules"):
    r = git(repo, "ls-tree", ref, pfad, check=False)
    teile = r.stdout.split()
    return teile[2] if r.returncode == 0 and len(teile) >= 3 and teile[1] == "commit" else None


def submodul_zeiger_pruefen(cfg, p):
    """PR-Branches, die den Submodul-Zeiger .agent-rules auf einen ÄLTEREN Regelwerk-Stand als main setzen (meist
    versehentlich: die Arbeitskopie holt den neuesten Stand, `git add -A` nimmt den Zeiger mit), auf den Zeiger von main
    zurücksetzen. Sonst kollidiert der PR mit main oder prüft gegen einen alten Vertrag (24.11.: ein PR).
    Ein neuerer oder unbekannter Zeiger (bewusste Anhebung, Vertrags-Branch) bleibt unangetastet."""
    if not cfg.get("submodul_zeiger_pruefen", True):
        return
    base = Path(os.path.expanduser(p["path"]))
    me = ado.me()["id"]
    for pr in ado.active_prs(p["project"], p["repo_id"]):
        if pr["createdBy"]["id"] != me or pr.get("isDraft"):
            continue
        pid, branch = pr["pullRequestId"], pr["sourceRefName"].replace("refs/heads/", "")
        kopf = _head(pr)
        with locked_json("waechter", default={}) as w:
            if w.get(f"zeiger_pr_{pid}") == kopf:
                continue
            w[f"zeiger_pr_{pid}"] = kopf
        with REPO_LOCKS[str(base)]:
            git(base, "fetch", "-q", "origin", "+refs/heads/main:refs/remotes/origin/main",
                f"+refs/heads/{branch}:refs/remotes/origin/{branch}", check=False)
        z_main, z_branch = _gitlink(base, "refs/remotes/origin/main"), _gitlink(base, f"refs/remotes/origin/{branch}")
        if not z_main or not z_branch or z_main == z_branch:
            continue
        sub = base / ".agent-rules"
        git(sub, "fetch", "-q", "origin", check=False)
        if git(sub, "merge-base", "--is-ancestor", z_branch, z_main, check=False).returncode != 0:
            continue                       # neuer, abweichend oder unbekannt → bewusst, nicht anfassen
        try:
            with worktree(p, f"origin/{branch}", f"PR{pid}-zeiger", branch=branch) as wt:
                git(wt, "update-index", "--cacheinfo", f"160000,{z_main},.agent-rules")
                git(wt, "commit", "-q", "-m", "Info von Agent: Submodul-Zeiger .agent-rules wie main (älterer Stand war "
                    "versehentlich mitcommittet; Durchfluss-Wächter)")
                git(wt, "push", "-q", "origin", f"HEAD:refs/heads/{branch}")
        except Exception as e:
            log(f"Submodul-Zeiger PR {pid}: {e!r}")
            continue
        journal("submodul_zeiger_zurueck", projekt=p["project"], pr=pid, alt=z_branch[:10], neu=z_main[:10])
        push_recent(f"🧹 {p['project']} PR {pid}: veralteten Submodul-Zeiger .agent-rules auf main gesetzt")


def needs_human_abraeumen(cfg, p, items):
    """needs-human, obwohl die Entscheidung schon da ist: Antwort eines Menschen nach der Frage (in ADO oder per
    Telegram „im Auftrag von“) oder alle in der Frage genannten PRs sind gemergt. Dann Tag weg, Flow läuft weiter."""
    regel_prs = None
    for it in items:
        if it["fields"]["System.State"] in ("Closed", "Removed", "New"):
            continue
        if not has_tag(it, "needs-human"):
            # blocked wegen eines Regelwerk-PRs (Vertrag, Spec) mit „(AB#<id>)“ im Titel: frei, sobald alle gemergt sind
            if has_tag(it, "blocked"):
                regel_prs = regel_prs if regel_prs is not None else _regelwerk_prs(p)
                eigene = [x for x in regel_prs if f"AB#{it['id']}" in x.get("title", "")]
                if eigene and all(x.get("status") == "completed" for x in eigene):
                    ado.set_tags(p["project"], it["id"], remove=["blocked"])
                    nummern = ", ".join(str(x["pullRequestId"]) for x in eigene)
                    ado.add_comment(p["project"], it["id"], f"**Durchfluss-Wächter:** `blocked` entfernt – der Regelwerk-PR "
                                    f"({nummern}) ist gemergt. Der Flow setzt fort.")
                    journal("blocked_abgeraeumt", projekt=p["project"], item=it["id"], prs=nummern)
                    push_recent(f"🧹 {p['project']} AB#{it['id']}: blocked entfernt (Regelwerk-PR gemergt)")
            continue
        wid = it["id"]
        kommentare = ado.comments(p["project"], wid, top=10)
        if not kommentare:
            continue
        texte = [html_to_text(c.get("text", "")) for c in kommentare]      # neueste zuerst
        neueste = texte[0]
        # Nur eine Antwort über den Telegram-Bot („im Auftrag von …“) zählt. Ein Kommentar eines Menschen allein nicht:
        # needs-human ist auch das Stopp-Signal des Menschen (Regel 06). 24.11.: ein Item bewusst angehalten, der
        # Wächter wertete den Kommentar als Antwort und hob den Stopp auf.
        antwort = "im Auftrag von" in neueste
        frage = next((t for t in texte if _vom_agenten(t)), "")
        prs = {int(x) for x in re.findall(r"PR[ -]?!?(\d{4,6})", frage)}
        if not prs and re.search(r"Regelwerk-PR|Vertrags-PR", frage):
            # „Regelwerk-PR“ ohne Nummer (Ticket-Lotse): die Regelwerk-PRs mit „(AB#<id>)“ im Titel
            regel_prs = regel_prs if regel_prs is not None else _regelwerk_prs(p)
            prs = {x["pullRequestId"] for x in regel_prs if f"AB#{wid}" in x.get("title", "")}
        gemergt = False
        if prs and not antwort:
            try:
                bekannt = {x["pullRequestId"]: x.get("status") for x in (regel_prs or [])}
                gemergt = all((bekannt.get(x) or ado.pr_status_wert(p["project"], x)) == "completed" for x in prs)
            except Exception:
                gemergt = False
        if not (antwort or gemergt):
            continue
        weg = ["needs-human"] + (["blocked"] if gemergt and has_tag(it, "blocked") else [])
        ado.set_tags(p["project"], wid, remove=weg)
        grund = ("die Antwort liegt im Ticket vor" if antwort
                 else f"die genannten PRs sind gemergt ({', '.join(map(str, sorted(prs)))})")
        ado.add_comment(p["project"], wid, f"**Durchfluss-Wächter:** `{'`, `'.join(weg)}` entfernt – {grund}. Der Flow setzt fort.")
        journal("needs_human_abgeraeumt", projekt=p["project"], item=wid, grund=grund)
        push_recent(f"🧹 {p['project']} AB#{wid}: {', '.join(weg)} entfernt ({grund})")


def _ci_rot(log_pfad):
    """CI-Lauf rot: Protokoll endet ohne „All checks passed“ (job_ende hält das Ergebnis der CI nicht fest)."""
    try:
        with open(log_pfad, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 4000))
            return b"All checks passed" not in f.read()
    except (OSError, TypeError):
        return False


def durchfluss_kennzahlen(stunden=1):
    """Kennzahlen aus dem Journal der letzten `stunden`: Done, CI-Läufe/-Dauer/-rot, Reviews, gelöste Konflikte."""
    grenze = datetime.now() - timedelta(hours=stunden)
    ev = []
    for name in {f"{datetime.now():%Y-%m}", f"{grenze:%Y-%m}"}:
        pf = HOME / "agent-host" / "journal" / f"{name}.jsonl"
        if pf.exists():
            for zeile in pf.read_text(errors="ignore").splitlines():
                try:
                    e = json.loads(zeile)
                    if datetime.fromisoformat(e["zeit"]) >= grenze:
                        ev.append(e)
                except (ValueError, KeyError):
                    continue
    ci = [e for e in ev if e.get("ereignis") == "job_ende" and e.get("phase") == "CI" and e.get("dauer_s")]
    dauer = sorted(e["dauer_s"] for e in ci)
    rev = [e for e in ev if e.get("ereignis") == "review"]
    return {"done": sum(1 for e in ev if e.get("ereignis") == "gemerged"), "ci_laeufe": len(ci),
            "ci_median_min": round(dauer[len(dauer) // 2] / 60, 1) if dauer else 0,
            "ci_rot": sum(1 for e in ci if _ci_rot(e.get("log"))),
            "reviews": len(rev), "review_pass": sum(1 for e in rev if e.get("urteil") == "pass"),
            "konflikte_geloest": sum(1 for e in ev if e.get("ereignis") == "doku_konflikt"
                                     and e.get("ergebnis") in ("doku", "listen", "sauber"))}


def kennzahlen_pruefen(cfg, all_items):
    """Meldung nur bei Auffälligkeit, je Art höchstens alle 2 h: 2 h kein Done bei offener Arbeit, CI-Schlange > 30 Min."""
    k1, k2 = durchfluss_kennzahlen(1), durchfluss_kennzahlen(2)
    status_update(durchfluss=dict(k1, stand=datetime.now().isoformat(timespec="minutes")))
    arbeit = sum(1 for items in all_items.values() for i in items if i["fields"]["System.State"] in ("Active", "In Review"))
    # Nur PRs, die gerade in der Schlange auf die CI warten (ci_warten wird erst nach 3 Tagen aufgeräumt)
    warten = read_json("ci_warten", default={})
    in_schlange = set()
    for eintrag in read_json("status").get("queue", []):
        m = re.match(r"CI · (.+?) · PR (\d+)", eintrag)
        if m:
            in_schlange.add(f"{m.group(1)}#{m.group(2)}")
    laengste = max((time.time() - e.get("seit", time.time()) for k, e in warten.items() if k in in_schlange), default=0) / 60
    befunde = []
    if k2["done"] == 0 and arbeit >= 3:
        befunde.append(("kein_done", tr("seit 2 h nichts auf Done ({n} Items in Arbeit)", n=arbeit)))
    if laengste > cfg.get("ci_schlange_alarm_min", 30):
        befunde.append(("ci_schlange", tr("ein PR wartet seit {min} Min auf die CI", min=f"{laengste:.0f}")))
    if not befunde:
        return
    with locked_json("waechter", default={}) as w:
        neu = [(art, text) for art, text in befunde if time.time() - w.get(f"alarm_{art}", 0) > 2 * 3600]
        for art, _ in neu:
            w[f"alarm_{art}"] = time.time()
    if neu:
        notify(tr("📉 <b>Durchfluss</b>: {befunde}", befunde="; ".join(t for _, t in neu)) + "\n"
               + tr("Letzte Stunde: {done} Done · CI {laeufe} Läufe, Median {median} Min · Reviews {reviews} ({bestanden} bestanden)",
                    done=k1['done'], laeufe=k1['ci_laeufe'], median=k1['ci_median_min'], reviews=k1['reviews'],
                    bestanden=k1['review_pass']))
        journal("durchfluss_alarm", befunde=[a for a, _ in neu], **k1)


# Feature-Status (24.11.): Sobald ein Item unter einem Feature startet, steht das Feature auf Active. Ist das letzte
# Item Done, geht das Feature auf Resolved, mit Abschlusskommentar. Kommt danach ein offenes Item dazu, wieder Active.
FEATURE_GESTARTET = ("Planning", "Active", "In Review", "Closed")


def feature_kinder(p):
    """{Feature-ID: [Kind-Items (User Story/Bug)]} über die Hierarchie-Links, Features ohne Removed/Closed."""
    paare = ado.feature_kinder_paare(p["project"])
    ids = sorted({x for paar in paare for x in paar})
    items = {i["id"]: i for i in (ado.items(p["project"], ids) if ids else [])}
    out = {}
    for f, k in paare:
        if f in items and k in items:
            out.setdefault(f, {"feature": items[f], "kinder": []})["kinder"].append(items[k])
    return out


def feature_status(cfg, p):
    if not cfg.get("feature_status", True):
        return
    for fid, d in feature_kinder(p).items():
        feat, kinder = d["feature"], [k for k in d["kinder"] if k["fields"]["System.State"] != "Removed"]
        if not kinder:
            continue
        st = feat["fields"]["System.State"]
        offen = [k for k in kinder if k["fields"]["System.State"] != "Closed"]
        gestartet = any(k["fields"]["System.State"] in FEATURE_GESTARTET for k in kinder)
        titel = feat["fields"]["System.Title"]
        try:
            if not offen and st in ("New", "Active"):
                zeilen = "\n".join(f"- AB#{k['id']} {k['fields']['System.Title']}"
                                    + (f" (PR {', '.join(map(str, linked_pr_ids(k)))})" if linked_pr_ids(k) else "")
                                    for k in sorted(kinder, key=lambda k: k["id"]))
                ado.add_comment(p["project"], fid, f"**✅ Feature abgeschlossen**\n\nAlle {len(kinder)} Items sind erledigt "
                                f"und gemergt:\n\n{zeilen}\n\nDas Feature geht auf **Resolved**. Abnahme und **Closed** "
                                "entscheidet ein Mensch.")
                if st == "New":
                    ado.update_item(p["project"], fid, {"System.State": "Active"})
                ado.update_item(p["project"], fid, {"System.State": "Resolved"})
                journal("feature_resolved", projekt=p["project"], feature=fid, items=len(kinder))
                push_recent(f"🏁 {p['project']} Feature AB#{fid} „{titel[:50]}“ → Resolved")
                notify(tr("🏁 Feature fertig · {item}\n{titel} – {n} Items erledigt, auf Resolved.", item=item_link(p['project'], fid),
                          titel=esc(titel[:100]), n=len(kinder)), projekt=p["project"])
            elif offen and gestartet and st == "New":
                ado.update_item(p["project"], fid, {"System.State": "Active"})
                erstes = next(k for k in kinder if k["fields"]["System.State"] in FEATURE_GESTARTET)
                ado.add_comment(p["project"], fid, f"Feature gestartet: AB#{erstes['id']} {erstes['fields']['System.Title']} "
                                f"ist in Arbeit ({len(kinder) - len(offen)} von {len(kinder)} Items erledigt).")
                journal("feature_active", projekt=p["project"], feature=fid)
            elif offen and st == "Resolved":
                neu = ", ".join(f"AB#{k['id']}" for k in offen[:5])
                ado.update_item(p["project"], fid, {"System.State": "Active"})
                ado.add_comment(p["project"], fid, f"Wieder **Active**: neue offene Items unter dem Feature ({neu}).")
                journal("feature_wieder_active", projekt=p["project"], feature=fid)
        except Exception as e:
            log(f"Feature-Status AB#{fid}: {e!r}")


def durchfluss_waechter(cfg, all_items):
    if not cfg.get("durchfluss_waechter", True) or read_json("control").get("paused"):
        return
    with locked_json("waechter", default={}) as w:
        if time.time() - w.get("zuletzt", 0) < cfg.get("durchfluss_takt_min", 5) * 60:
            return
        w["zuletzt"] = time.time()
    for p in cfg["projects"]:
        for name, fn in (("main rot", lambda: main_rot_neu_anstossen(cfg, p)), ("Stau vor Merge", lambda: stau_vor_merge(cfg, p)),
                         ("Vertrags-PRs", lambda: vertrag_prs_mergen(cfg, p)), ("Feature-Status", lambda: feature_status(cfg, p)),
                         ("Submodul-Zeiger", lambda: submodul_zeiger_pruefen(cfg, p)),
                         ("needs-human", lambda: needs_human_abraeumen(cfg, p, all_items.get(p["project"], [])))):
            try:
                fn()
            except Exception as e:
                log(f"Durchfluss-Wächter {name} {p['project']}: {e!r}")
    try:
        kennzahlen_pruefen(cfg, all_items)
    except Exception as e:
        log(f"Durchfluss-Wächter Kennzahlen: {e!r}")


# ================================================================ Plätze und Hauptschleife

def describe(job, sprache="de"):
    """Kurzbeschreibung eines Jobs (Log, Warteschlange; sprache=None: Sprache der Maschine für Telegram)."""
    p = job["project"]
    ref = f"PR {job['pr']['pullRequestId']}" if job.get("pr") else item_ref(p["project"], job["wid"]) if job.get("wid") else "main"
    return f"{tr(PHASE_LABEL[job['phase']], sprache=sprache)} · {p['project']} · {ref} · {job['title'][:60]}"


def run_key(job):
    p = job["project"]["project"]
    if job["phase"] == "LERNEN":
        # Ein Lern-Job je Projekt gleichzeitig: alle arbeiten auf dem Branch agenten/erkenntnisse. Zwei parallele Läufe
        # kollidierten beim worktree add -B (25.11.: ein Item → „cannot force update the branch“ → blocked).
        return f"{p}#lernen"
    if job["phase"] == "NACHTCI":
        return f"{p}#nacht-ci"
    if job["phase"] == "KETTE":
        return f"{p}#kette"
    if job["phase"] == "REVIEW":
        # Eigener Schlüssel: Das Review läuft parallel zur CI desselben Items. Mit dem gemeinsamen
        # Item-Schlüssel wartete es trotz review_parallel_zur_ci auf das Ende der CI.
        return f"{p}#{job['wid']}-review" if job.get("wid") else f"{p}#PR{job['pr']['pullRequestId']}-review"
    return f"{p}#{job['wid']}" if job.get("wid") else f"{p}#PR{job['pr']['pullRequestId']}"


# Fehler-Pause je Job: kein Wiederholen im Sekundentakt, Meldung nur beim ersten Mal bzw. bei neuem Fehlertext
PAUSE_MIN = (2, 5, 15, 30, 60)


def fehler_pause(k):
    """{"n", "bis", "text"} der Fehler-Pause eines Jobs (Datei, weil Jobs eigene Prozesse sind)."""
    return read_json("fehler_pause").get(k) or {}


def can_start(cfg, job):
    kind = KIND[job["phase"]]
    if fehler_pause(run_key(job)).get("bis", 0) > time.time():
        return False
    slots = {"claude": 2, "codex": 1, "ci": 1}
    slots.update(cfg.get("slots") or {})
    with running_lock:
        if run_key(job) in running:
            return False
        # Nacharbeit oder Umsetzung erst, wenn das Review dieses Items fertig ist – sonst fehlen ihr dessen Befunde
        if job["phase"] in ("UMSETZUNG", "NACHARBEIT") and job.get("wid") \
                and f"{job['project']['project']}#{job['wid']}-review" in running:
            return False
        used = sum(1 for r in running.values() if r["kind"] == kind)
        if used >= slots.get(kind, 1):
            return False
    # Der Umgebungstest startet Aspire auf festen Ports. Hat ein Dev-Agent gerade selbst Aspire offen, würde der Lauf
    # ohne Bezug zum PR rot (2026-11-23: „address already in use“ auf 20000) → warten statt rot. Seit 2026-11-24
    # läuft der Umgebungstest nur noch nachts; die PR-CI startet kein Aspire und wartet deshalb nicht auf die Ports.
    if job["phase"] == "NACHTCI" and any(port_belegt(x) for x in cfg.get("ci_freie_ports", [20000])):
        return False
    with running_lock:
        if job["phase"] in ("UMSETZUNG", "NACHARBEIT"):
            same_repo = sum(1 for r in running.values() if r["job"]["phase"] in ("UMSETZUNG", "NACHARBEIT")
                            and r["job"]["project"]["project"] == job["project"]["project"])
            grenze = cfg.get("max_impl_per_repo", 2)
            # Engpass (viele Items warten darauf) wartet nicht hinter Nacharbeiten anderer Items: ein Platz extra
            # (2026-11-23: ein Item mit 6 Nachfolgern wartete >1 h auf einen Umsetzungsplatz)
            if job["phase"] in ("UMSETZUNG", "NACHARBEIT") and job.get("expedite") or \
                    job["phase"] == "UMSETZUNG" and job.get("engpass", 0) >= cfg.get("engpass_platz_ab", 3):
                grenze += cfg.get("engpass_extra_platz", 1)
            if same_repo >= grenze:
                return False
    if kind in ("claude", "codex") and steht(cfg, kind):
        return False
    return True


def run_job(cfg, job):
    JOB_CTX.phase = job["phase"]
    AKTUELLES_PROJEKT.set(job["project"]["project"])
    t0 = time.time()
    journal("job_start", projekt=job["project"]["project"], item=job.get("wid"), phase=job["phase"],
            pr=(job.get("pr") or {}).get("pullRequestId"))
    fehler = None
    try:
        {"VORAB": job_vorab, "CI": job_ci, "REVIEW": job_review, "PLANCHECK": job_plancheck, "LERNEN": job_lernen,
         "LOTSE": job_lotse, "NACHTCI": job_nachtci, "KETTE": job_kette, "KONFLIKT": job_doku_konflikt,
         "ANALYSE": lambda c, j: analyse.job_analyse(sys.modules[__name__], c, j),
         "SITZUNG": lambda c, j: sitzung.job_sitzung(sys.modules[__name__], c, j)}.get(job["phase"], job_claude)(cfg, job)
    except Exception as e:
        fehler = repr(e)[:500]
        k = run_key(job)
        with locked_json("fehler_pause") as fp:
            alt = fp.get(k) or {"n": 0, "text": ""}
            n = alt["n"] + 1
            pause = PAUSE_MIN[min(n - 1, len(PAUSE_MIN) - 1)]
            fp[k] = {"n": n, "bis": time.time() + pause * 60, "text": str(e)[:300]}
        log(f"Job-Fehler {describe(job)} (Versuch {n}, nächster in {pause} Min.): {e!r}")
        if n == 1 or str(e)[:300] != alt["text"]:
            notify(tr("⚠️ Fehler im Job {job}:\n<code>{fehler}</code>\nNächster Versuch in {min} Min.; weitere gleiche Fehler "
                      "werden nicht erneut gemeldet.", job=esc(describe(job, None)), fehler=esc(str(e)[:500]), min=pause))
        if job.get("wid"):
            mark_blocked(job["project"], job["wid"], f"Fehler im Dispatcher: {e}")
    else:
        if fehler_pause(run_key(job)):
            with locked_json("fehler_pause") as fp:
                fp.pop(run_key(job), None)
    finally:
        with running_lock:
            r = running.pop(run_key(job), None) or {}
        if r.get("fortschritt"):
            Path(r["fortschritt"]).unlink(missing_ok=True)
        journal("job_ende", projekt=job["project"]["project"], item=job.get("wid"), phase=job["phase"],
                pr=(job.get("pr") or {}).get("pullRequestId"), dauer_s=int(time.time() - t0), modell=r.get("model"),
                log=r.get("log"), fehler=fehler, ergebnis=read_json("items").get(f"{job['project']['project']}#{job.get('wid')}", {}).get("letztes_ergebnis"))
        if IM_JOB_PROZESS:
            info_schreiben(run_key(job), fertig=True, fehler=fehler)
        publish_status()
        wake.set()


LAUFEND_DIR = hostlib_state_dir() / "laufend"
STATE_DIR_VORAB = hostlib_state_dir() / "vorab"


def _laufend_name(k):
    return re.sub(r"[^A-Za-z0-9_.-]", "_", k)


def info_lesen(k):
    try:
        return json.loads((LAUFEND_DIR / (_laufend_name(k) + ".info.json")).read_text())
    except (OSError, ValueError):
        return {}


def info_schreiben(k, **kw):
    """Vom Job-Prozess: Modell, Log, Fortschritt, Arbeitskopien, Abschluss – atomar, nur dieser Prozess schreibt."""
    if not k:
        return
    LAUFEND_DIR.mkdir(parents=True, exist_ok=True)
    d = dict(info_lesen(k), **kw)
    pfad = LAUFEND_DIR / (_laufend_name(k) + ".info.json")
    tmp = pfad.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, default=str))
    os.replace(tmp, pfad)


def _pid_lebt(pid):
    """Läuft der Job-Prozess noch? Eigene Kinder werden dabei eingesammelt (keine Zombies), fremde per /proc geprüft
    (nach einem Neustart des Dienstes; die Kommandozeile schützt vor wiederverwendeten PIDs)."""
    if not pid or pid <= 0:            # waitpid(0) hieße „irgendein Kind“
        return False
    try:
        fertig, _ = os.waitpid(pid, os.WNOHANG)
        return fertig == 0
    except ChildProcessError:
        pass
    try:
        return "--job" in Path(f"/proc/{pid}/cmdline").read_bytes().decode(errors="replace")
    except OSError:
        return False


def _job_beobachten(k, pid):
    """Thread im Dispatcher je Job-Prozess: übernimmt Anzeige-Infos, räumt nach dem Ende auf und weckt die Schleife."""
    stand = None
    while True:
        lebt = _pid_lebt(pid)
        info = info_lesen(k)
        if info != stand:
            stand = info
            with running_lock:
                if k in running:
                    running[k].update({x: info[x] for x in ("model", "log", "fortschritt") if x in info})
            publish_status()
        if not lebt:
            break
        time.sleep(3)
    with running_lock:
        r = running.pop(k, None) or {}
    if not stand.get("fertig") and r:
        # Prozess endete ohne Abschluss (abgestürzt, getötet): sichtbar machen, Job wird beim nächsten Abruf neu bewertet
        job = r.get("job") or {}
        journal("job_ende", projekt=(job.get("project") or {}).get("project"), item=job.get("wid"), phase=job.get("phase"),
                pr=(job.get("pr") or {}).get("pullRequestId"), modell=r.get("model"), log=r.get("log"),
                fehler="Job-Prozess endete ohne Abschluss", ergebnis=None)
        log(f"Job-Prozess {k} endete ohne Abschluss")
    for endung in (".json", ".info.json"):
        (LAUFEND_DIR / (_laufend_name(k) + endung)).unlink(missing_ok=True)
    publish_status()
    wake.set()


def start_job(cfg, job):
    k = run_key(job)
    eintrag = {"job": job, "kind": KIND[job["phase"]], "model": "–", "log": "",   # Modell setzt der Job selbst
               "started": datetime.now().isoformat(timespec="seconds")}
    LAUFEND_DIR.mkdir(parents=True, exist_ok=True)
    datei = LAUFEND_DIR / (_laufend_name(k) + ".json")
    (LAUFEND_DIR / (_laufend_name(k) + ".info.json")).unlink(missing_ok=True)
    datei.write_text(json.dumps(eintrag, ensure_ascii=False, default=str))
    with running_lock:
        running[k] = eintrag
    log(f"Starte: {describe(job)}")
    proc = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "--job", str(datei)],
                            cwd=str(BASE_DIR), start_new_session=True)
    eintrag["pid"] = proc.pid
    datei.write_text(json.dumps(eintrag, ensure_ascii=False, default=str))
    threading.Thread(target=_job_beobachten, args=(k, proc.pid), daemon=True).start()
    publish_status()


def laufende_uebernehmen():
    """Beim Start: Job-Prozesse, die das Neuladen bzw. den Neustart überlebt haben, wieder beobachten.
    Liefert die Arbeitskopien, die noch in Gebrauch sind."""
    in_gebrauch = set()
    if not LAUFEND_DIR.is_dir():
        return in_gebrauch
    for datei in sorted(LAUFEND_DIR.glob("*.json")):
        if datei.name.endswith(".info.json"):
            continue
        try:
            e = json.loads(datei.read_text())
        except (OSError, ValueError):
            datei.unlink(missing_ok=True)
            continue
        k = run_key(e["job"])
        if e.get("pid") and _pid_lebt(e["pid"]):
            with running_lock:
                running[k] = e
            in_gebrauch.update(info_lesen(k).get("worktrees") or [])
            threading.Thread(target=_job_beobachten, args=(k, e["pid"]), daemon=True).start()
            log(f"Übernommen: {describe(e['job'])} (PID {e['pid']})")
        else:
            with running_lock:
                running[k] = e
            threading.Thread(target=_job_beobachten, args=(k, e.get("pid") or 0), daemon=True).start()
    return in_gebrauch


def job_prozess(pfad):
    """Einstieg des Kindprozesses: genau einen Job ausführen."""
    global IM_JOB_PROZESS, JOB_SCHLUESSEL
    IM_JOB_PROZESS = True
    e = json.loads(Path(pfad).read_text())
    job = e["job"]
    JOB_SCHLUESSEL = run_key(job)
    with running_lock:
        running[JOB_SCHLUESSEL] = dict(e)
    signal.signal(signal.SIGTERM, lambda *a: sys.exit(143))
    run_job(load_config(), job)


def hintergrund_start(key, phase, titel, log=""):
    """Hintergrund-Jobs des Hosts (Prozess-Lernen, Rückschau) sichtbar machen – in /status und im VS-Code-Monitor.
    Eigene Art „hintergrund“: belegt keinen Platz, Reviews warten nicht dahinter."""
    with running_lock:
        running[key] = {"job": {"phase": phase, "project": {"project": "Agent-Host"}, "wid": None, "title": titel},
                        "kind": "hintergrund", "model": "Codex", "log": log,
                        "started": datetime.now().isoformat(timespec="seconds")}
    publish_status()


def hintergrund_ende(key):
    with running_lock:
        running.pop(key, None)
    publish_status()


def kontingente_veroeffentlichen():
    """Kontingente (Prozent, Rücksetzzeit) und aktive Limits in den Status – für /status und den VS-Code-Monitor."""
    try:
        u = usage()
    except Exception as e:
        log(f"Kontingente: {e!r}")
        u = {}
    tage = ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"]

    def wann(ts):                      # Ortszeit, fertig formatiert: „23:20“ heute, sonst „Di 17:00“
        if not ts:
            return ""
        t = datetime.fromtimestamp(float(ts))
        return f"{t:%H:%M}" if t.date() == datetime.now().date() else f"{tage[t.weekday()]} {t:%H:%M}"
    k = {art: {"fenster": {n: [v[0], v[1], wann(v[1])] for n, v in d.get("fenster", {}).items()},
               "alter_s": int(d.get("alter", 0)), "plan": d.get("plan")} for art, d in u.items()}
    limits = {art: {"bis": info["until"], "bis_text": wann(info["until"]), "reset_bekannt": info.get("reset_bekannt", False),
                    "seit": info["since"], "seit_text": wann(info["since"])}
              for art, info in read_json("limits").items() if info}
    try:
        cfg = load_config()
        api = {"bereit": api_moeglich(cfg), "grund": api_grund(cfg), "heute_usd": round(api_kosten_heute(), 2),
               "budget_usd": api_tagesbudget(cfg)}
    except Exception as e:
        api = {"bereit": False, "grund": repr(e)[:100]}
    try:
        quelle = budget_quelle(cfg, u)
        budget_wechsel_melden(quelle)
        quelle["seit"] = read_json("control").get("budget_stufe_seit")
    except Exception as e:
        log(f"Budget-Quelle: {e!r}")
        quelle = None
    status_update(kontingente=k, limits=limits, api_fallback=api, budget_quelle=quelle,
                  kontingente_stand=datetime.now().isoformat(timespec="seconds"))


# ================================================================ Restzeit laufender Jobs (Anzeige)
# Geschätztes Ende je laufendem Job für /status und den VS-Code-Monitor (Countdown „noch 4 Min. 20 Sek.“).
# Quelle 1: Fortschritt, den der Dev-Agent je Plan-Schritt meldet (Umsetzung/Nacharbeit) – Hochrechnung aus dem
# Tempo der erledigten Schritte. Quelle 2: Median früherer Läufe derselben Phase mit demselben Modell (sonst Phase).
# Ist das geschätzte Ende vorbei, zeigen die Anzeigen „länger als erwartet“ statt eines Countdowns.

FORTSCHRITT_DIR = HOME / "agent-host" / "state" / "fortschritt"
FORTSCHRITT_PHASEN = ("UMSETZUNG", "NACHARBEIT", "LOTSE", "KETTE")
FORTSCHRITT_HINWEIS = """
## Fortschritt melden (Hinweis des Dispatchers, nur für die Anzeige)
Sobald du weißt, wie viele Schritte du abarbeitest (Umsetzung: die Schritte des Entwicklungsplans; Nacharbeit: die
zu behebenden Befunde), und dann **zu Beginn jedes Schritts**, überschreibe die Datei `{datei}` mit genau einer Zeile
JSON, z. B. `{{"schritt": 3, "von": 7, "text": "Tests für die Anmeldung"}}`. Zähle Selbstprüfung/`pruefe` und das
Erstellen bzw. Aktualisieren des PRs als eigene letzte Schritte mit. Die Datei liegt außerhalb des Repos: nie
committen, nichts anderes dort ablegen. Ändert sich die Zahl der Schritte, schreibe einfach die neue Zahl.
"""
_DAUER = {"zeit": 0, "werte": {}}


def fortschritt_datei(job):
    return FORTSCHRITT_DIR / (re.sub(r"[^A-Za-z0-9_.-]", "_", run_key(job)) + ".json")


def fortschritt_lesen(pfad):
    """{schritt, von, text, zeit} aus der Datei des Agenten; zeit = letzte Änderung. None bei fehlend/ungültig."""
    try:
        p = Path(pfad)
        f = json.loads(p.read_text().strip().splitlines()[-1])
        schritt, von = int(f["schritt"]), int(f["von"])
        if not 1 <= schritt <= von <= 200:
            return None
        return {"schritt": schritt, "von": von, "text": str(f.get("text") or "")[:80], "zeit": p.stat().st_mtime}
    except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError):
        return None


def dauer_werte():
    """{(phase, modell): [dauer_s…], (phase, None): […]} aus fehlerfreien Läufen der letzten 30 Tage (5 Min. Cache)."""
    if time.time() - _DAUER["zeit"] > 300:
        w = defaultdict(list)
        for e in journal_week(30):
            if e.get("ereignis") == "job_ende" and not e.get("fehler") and (e.get("dauer_s") or 0) > 20:
                w[(e.get("phase"), e.get("modell"))].append(e["dauer_s"])
                w[(e.get("phase"), None)].append(e["dauer_s"])
        _DAUER.update(zeit=time.time(), werte=w)
    return _DAUER["werte"]


def erwartete_dauer(phase, modell):
    """Median der letzten 20 erfolgreichen Läufe (Phase + Modell, sonst nur Phase) in Sekunden, mindestens 3 Läufe."""
    for k in ((phase, modell), (phase, None)):
        v = sorted(dauer_werte().get(k, [])[-20:])
        if len(v) >= 3:
            return v[len(v) // 2]
    return None


def restzeit(phase, modell, started, fortschritt_pfad=None):
    """{ende_ts, quelle, erwartet_s, fortschritt?}: geschätztes Ende als Zeitstempel (kann in der Vergangenheit liegen
    = länger als erwartet)."""
    try:
        start = datetime.fromisoformat(started).timestamp()
    except (TypeError, ValueError):
        return {}
    erwartet = erwartete_dauer(phase, modell)
    out = {"erwartet_s": erwartet, "ende_ts": start + erwartet if erwartet else None,
           "quelle": "erfahrung" if erwartet else None}
    f = fortschritt_lesen(fortschritt_pfad) if fortschritt_pfad else None
    if f and f["zeit"] >= start - 5:
        out["fortschritt"] = {k: f[k] for k in ("schritt", "von", "text")}
        fertig = f["schritt"] - 1
        if fertig >= 1:                   # Tempo der erledigten Schritte auf die offenen hochrechnen
            je = max(f["zeit"] - start, 1) / fertig
            out.update(ende_ts=f["zeit"] + je * (f["von"] - fertig), quelle="fortschritt")
    if out["ende_ts"]:
        out["ende_ts"] = round(out["ende_ts"])
    return out


def publish_status(**kw):
    if IM_JOB_PROZESS:
        if kw:
            status_update(**kw)
        return
    with running_lock:
        lst = [dict(project=r["job"]["project"]["project"], wid=r["job"].get("wid"), title=r["job"]["title"],
                    phase=PHASE_LABEL[r["job"]["phase"]], model=r.get("model", "–"), started=r["started"],
                    log=r.get("log", ""), art=r.get("kind"),
                    pr=(r["job"].get("pr") or {}).get("pullRequestId"), _phase=r["job"]["phase"],
                    _fortschritt=r.get("fortschritt")) for r in running.values()]
    for x in lst:                         # außerhalb der Sperre: liest Journal und Fortschrittsdatei
        phase, pfad = x.pop("_phase"), x.pop("_fortschritt")
        try:
            x.update(restzeit(phase, x["model"], x["started"], pfad))
        except Exception as e:            # Anzeige darf den Status nie verhindern
            log(f"Restzeit: {e!r}")
    status_update(running=lst, current=lst[0] if lst else None, **kw)
    try:
        tracker_fortschritt(lst)
    except Exception as e:                # Anzeige im Tracker darf den Dispatcher nie stören
        log(f"Tracker-Fortschritt: {e!r}")


# Live-Stand im Tracker (Linear: ein Kommentar je Issue, an Ort und Stelle aktualisiert). Nur bei Änderung und höchstens
# einmal je Minute und Issue; die Aufrufe laufen in einem eigenen Thread (Linear-Latenz bremst die Hauptschleife nicht).
_TRACKER_FS = {"gemeldet": {}, "offen": {}, "laeuft": False}
_TRACKER_FS_LOCK = threading.Lock()


def _fortschritt_text(x, ende=False):
    zeit = lambda ts: datetime.fromtimestamp(ts).strftime("%H:%M")
    kopf = f"**🤖 Agentic Host · {x['phase']}** ({x.get('model') or '–'})"
    if ende:
        return (f"**🤖 Agentic Host** · kein Agent aktiv\n\nZuletzt: {x['phase']}, beendet {datetime.now():%d.%m. %H:%M}. "
                "Der nächste Schritt startet automatisch, sobald er dran ist.\n\n<!-- agentic-fortschritt -->")
    teile = [kopf]
    f = x.get("fortschritt") or {}
    if f.get("von"):
        teile.append(f"Schritt {f['schritt']}/{f['von']}" + (f": {f['text']}" if f.get("text") else ""))
    try:
        start = datetime.fromisoformat(x["started"]).timestamp()
        zeile = f"Gestartet {zeit(start)}"
        if x.get("ende_ts"):
            zeile += f" · voraussichtlich fertig ~{zeit(x['ende_ts'])}" if x["ende_ts"] > time.time() \
                else " · dauert länger als üblich"
        teile.append(zeile)
    except (TypeError, ValueError, KeyError):
        pass
    if x.get("pr"):
        teile.append(f"Pull Request #{x['pr']}")
    teile.append(f"_Stand {datetime.now():%H:%M} · Maschine {socket.gethostname()}_")
    return "\n\n".join(teile) + "\n\n<!-- agentic-fortschritt -->"


def tracker_fortschritt(lst):
    if hostlib.tracker_art() != "linear" or IM_JOB_PROZESS:
        return
    gemeldet, jetzt, auftraege = _TRACKER_FS["gemeldet"], time.time(), []
    aktiv = {}
    for x in lst:
        if x.get("wid"):
            aktiv[(x["project"], x["wid"])] = x
    for key, x in aktiv.items():
        text = _fortschritt_text(x)
        alt = gemeldet.get(key) or {}
        vergleich = text.rsplit("_Stand", 1)[0]           # Uhrzeit allein ist keine Änderung
        if alt.get("vergleich") != vergleich and jetzt - alt.get("zeit", 0) >= 60:
            auftraege.append((key, text))
            gemeldet[key] = {"vergleich": vergleich, "zeit": jetzt, "x": x}
    for key in [k for k in gemeldet if k not in aktiv]:   # Job beendet → Kommentar auf „kein Agent aktiv“
        auftraege.append((key, _fortschritt_text(gemeldet.pop(key)["x"], ende=True)))
    if not auftraege:
        return
    with _TRACKER_FS_LOCK:                                # Warteschlange: je Issue gewinnt die letzte Meldung
        _TRACKER_FS["offen"].update(auftraege)
        if _TRACKER_FS["laeuft"]:
            return
        _TRACKER_FS["laeuft"] = True

    def senden():
        while True:
            with _TRACKER_FS_LOCK:
                if not _TRACKER_FS["offen"]:
                    _TRACKER_FS["laeuft"] = False
                    return
                (projekt, wid), text = _TRACKER_FS["offen"].popitem()
            try:
                ado.fortschritt_melden(projekt, wid, text)
            except Exception as e:
                log(f"Fortschritt {projekt}#{wid}: {e!r}")
    threading.Thread(target=senden, daemon=True, name="tracker-fortschritt").start()


CODE_FILES = [Path(__file__).with_name(n) for n in ("dispatcher.py", "release.py", "hostlib.py", "prozess.py",
                                                    "rollout_motor.py", "rollout_register.py", "rollout_laufzeiten.py",
                                                    "rollout_anbieter.py", "rollout_werkzeuge.py", "rollout_geheim.py")]
STARTED = time.time()


def code_changed():
    return any(f.exists() and f.stat().st_mtime > STARTED for f in CODE_FILES)


# Neuladen ohne Stillstand: Jobs sind eigene Prozesse und laufen über das Neuladen hinweg weiter (laufende_uebernehmen).
# Gewartet wird nur auf Hintergrund-Threads des Dispatchers selbst (Prozess-Lernen, Rückschau).
UPDATE_WARTEN = {}          # seit (für das Journal)


def job_frist_min(cfg, phase):
    return (cfg.get("timeouts_min") or {}).get(phase) or {"PLANCHECK": 20, "LERNEN": 20}.get(phase, 60)


# Scheitert die Abfrage wiederholt, startet kein Job mehr – das muss sofort auffallen (Telegram + Prozess-Lernen).
ABFRAGE_FEHLER = {}         # text, seit, n, gemeldet


def abfrage_fehler(e, tb=""):
    text = f"{type(e).__name__}: {str(e)[:200]}"
    if ABFRAGE_FEHLER.get("text") != text:
        ABFRAGE_FEHLER.clear()
        ABFRAGE_FEHLER.update(text=text, seit=datetime.now(), n=0, gemeldet=False)
    ABFRAGE_FEHLER["n"] += 1
    if ABFRAGE_FEHLER["n"] >= 3 and not ABFRAGE_FEHLER["gemeldet"]:
        minuten = int((datetime.now() - ABFRAGE_FEHLER["seit"]).total_seconds() // 60)
        stelle = next((z.strip() for z in reversed(tb.splitlines()) if z.strip().startswith("File ")), "")
        notify(tr("🚨 <b>Dispatcher steht</b> – jede Abfrage scheitert seit {min} Min., es startet kein Job.\n"
                  "Fehler: <code>{fehler}</code>\nDas Prozess-Lernen ist informiert.", min=minuten, fehler=esc(text)))
        journal("abfrage_fehler", fehler=text, seit=ABFRAGE_FEHLER["seit"].isoformat(timespec="seconds"),
                versuche=ABFRAGE_FEHLER["n"], stelle=stelle[:300], traceback=tb[-1500:])
        ABFRAGE_FEHLER["gemeldet"] = True


def abfrage_ok():
    if ABFRAGE_FEHLER.get("gemeldet"):
        minuten = int((datetime.now() - ABFRAGE_FEHLER["seit"]).total_seconds() // 60)
        notify(tr("✅ Dispatcher läuft wieder (stand {min} Min.).", min=minuten))
        journal("abfrage_wieder_ok", fehler=ABFRAGE_FEHLER["text"], dauer_min=minuten)
    ABFRAGE_FEHLER.clear()
    if read_json("status").get("last_error"):   # auch Reste von vor einem Neustart: /status und VS-Code zeigen ihn sonst weiter
        status_update(last_error=None)


def reload_if_changed():
    """Nach einer Code-Änderung sofort neu laden; laufende Job-Prozesse werden danach wieder übernommen."""
    if not code_changed():
        return
    if "seit" not in UPDATE_WARTEN:
        UPDATE_WARTEN["seit"] = datetime.now()
    with running_lock:
        hintergrund = any(r.get("kind") == "hintergrund" for r in running.values())
    if hintergrund or prozess.laeuft():     # Updater sieht: neuer Code liegt bereit, Neuladen wartet auf Hintergrundarbeit
        status_update(neuladen_wartet=UPDATE_WARTEN["seit"].isoformat(timespec="seconds"))
    if not hintergrund and not prozess.laeuft():
        with running_lock:
            n = len(running)
        log(f"Code geändert – Dispatcher lädt sich neu ({n} Job(s) laufen als eigene Prozesse weiter)")
        journal("update_neu_geladen", wartezeit_min=int((datetime.now() - UPDATE_WARTEN["seit"]).total_seconds() // 60),
                blockierte_jobs=0, blockiert=[], laufende_jobs=n)
        os.execv(sys.executable, [sys.executable, str(Path(__file__).resolve())])


def herzschlag(grund):
    """Lebenszeichen der Hauptschleife. Der Host-Bot startet den Dispatcher neu, wenn es zu alt ist (Prozess lebt, Schleife
    hängt – das bemerkt systemd nicht). grund „ausrollen“ erlaubt mehr Zeit."""
    try:
        status_update(herzschlag=datetime.now().isoformat(timespec="seconds"), herzschlag_grund=grund, herzschlag_pid=os.getpid())
    except Exception as e:
        log(f"Herzschlag: {e!r}")


def all_repo_locks(cfg):
    @contextmanager
    def cm():
        locks = [REPO_LOCKS[str(Path(os.path.expanduser(p["path"])))] for p in cfg["projects"]]
        for lk in locks:
            lk.acquire()
        try:
            yield
        finally:
            for lk in reversed(locks):
                lk.release()
    return cm()


def main():
    log("Dispatcher startet (parallel)")
    # Für die Gesundheitsprüfung des Updaters: welche Version läuft, seit wann, in welchem Prozess
    try:
        version = (BASE_DIR / ".version").read_text().strip()
    except OSError:
        version = None
    status_update(version=version, gestartet=datetime.fromtimestamp(STARTED).isoformat(timespec="seconds"),
                  dispatcher_pid=os.getpid(), neuladen_wartet=None)
    with locked_json("control") as c:
        c.setdefault("paused", False)
        c["stop_requested"] = False
    in_gebrauch = laufende_uebernehmen()
    if WORKTREES.is_dir():          # Reste eines Absturzes – nicht die Arbeitskopien übernommener Jobs
        for d in WORKTREES.iterdir():
            if str(d) in in_gebrauch:
                continue
            if auftrag_prozess_laeuft(d):
                # Ein Auftrag (z. B. Ausrollen) lief beim Neustart noch weiter (eigener Prozess). Seine Arbeitskopie
                # nicht unter ihm wegziehen – das brach am 27.11. einen Upload mittendrin ab. Wird beim nächsten
                # Neustart aufgeräumt, wenn der Prozess fertig ist.
                log(f"Arbeitskopie {d.name} bleibt – darin läuft noch ein Auftrag")
                continue
            remove_tree(d)
    for p in load_config()["projects"]:
        git(Path(os.path.expanduser(p["path"])), "worktree", "prune", check=False)
    last_observe = None
    linear_automatik_abschalten(load_config())
    while True:
        herzschlag("abfrage")
        reload_if_changed()
        cfg = load_config()
        try:
            check_limits(cfg)
            try:
                usage_warnings(cfg)
            except Exception as e:
                log(f"Kontingent-Warnung: {e!r}")
            kontingente_veroeffentlichen()
            jobs, all_items = collect(cfg)
            board_notifications(cfg, all_items)
            for name, fn in (("Zustandsprüfung", state_check), ("Blocker-Prüfung", blocker_pruefung),
                             ("Durchfluss-Wächter", durchfluss_waechter)):
                try:
                    fn(cfg, all_items)
                except Exception as e:
                    log(f"{name}: {e!r}")
            try:
                with all_repo_locks(cfg):
                    release.check_candidates(cfg)
            except Exception as e:
                log(f"Release-Prüfung: {e!r}")
            try:
                release.testumgebung_ablauf(cfg)      # zeitweise Testumgebung: warnen, dann selbst beenden
            except Exception as e:
                log(f"Testumgebung: {e!r}")
            # Rollout-Verwaltung (Stages/Ziele aus dem Register): eigener Arbeiter-Thread, Agenten-Jobs laufen weiter
            try:
                rollout_motor.tick(cfg, worktree)
            except Exception as e:
                log(f"Rollout: {e!r}")
            daily_summary(cfg, all_items)
            try:
                weekly_report(cfg)
                rueckschau_due(cfg)
            except Exception as e:
                log(f"Wochenbericht/Rückschau: {e!r}")
            ctl = read_json("control")
            with running_lock:
                busy = bool(running)
                active_keys = set(running)
            if ctl.get("stop_requested") and not busy:
                with locked_json("control") as c:
                    c["stop_requested"] = False
            waiting = [j for j in jobs if run_key(j) not in active_keys]
            publish_status(mode=", ".join(f"{x['project']}: {x.get('mode')}" for x in cfg["projects"]), last_poll=datetime.now().isoformat(timespec="seconds"),
                           queue=[describe(j) for j in waiting[:10]])
            pausiert = set(ctl.get("pausiert_projekte") or [])
            def darf(j):
                return j["project"].get("mode") == "live" and j["project"]["project"] not in pausiert
            gestartet = set()
            if not ctl.get("paused"):
                if release.has_orders():
                    # Ausrollen/Store exklusiv (erst wenn alle Jobs fertig sind); Testumgebung und Vorschau laufen sofort
                    order = release.pop_order(nur_nebenbei=busy)
                    if order:
                        log(f"Auftrag: {order}")
                        herzschlag("ausrollen")
                        try:
                            release.run_order(cfg, order, run_logged, node_env, status_update, worktree)
                        except Exception as e:
                            log(f"Auftrag-Fehler: {e!r}")
                            notify(tr("⚠️ Fehler beim Auftrag {auftrag}:\n<code>{fehler}</code>", auftrag=esc(str(order)),
                                      fehler=esc(str(e)[:500])))
                        finally:
                            publish_status()
                        continue
                else:
                    for job in waiting:
                        if darf(job) and can_start(cfg, job):
                            start_job(cfg, job)
                            gestartet.add((job["project"]["project"], job.get("wid")))
                    with running_lock:
                        active_keys = set(running)
                    publish_status(queue=[describe(j) for j in jobs if run_key(j) not in active_keys][:10])
            # ein Item: Die reguläre Abfrage startete beide Tickets unmittelbar nach der Zeitgrenzenmeldung.
            try:
                time_limits(cfg, all_items, gestartet)
            except Exception as e:
                log(f"Zeitgrenzen: {e!r}")
            beob = [j for j in waiting if j["project"].get("mode") != "live"]
            if beob:
                d = describe(beob[0])
                if d != last_observe:
                    notify(tr("👀 <i>Beobachtungsmodus</i> – würde jetzt starten:\n{job}", job=esc(describe(beob[0], None))),
                           projekt=beob[0]["project"]["project"])
                    last_observe = d
            abfrage_ok()
        except Exception as e:
            log(f"Abfrage-Fehler: {e!r}")
            status_update(last_error=f"{datetime.now():%H:%M} {str(e)[:300]}")
            abfrage_fehler(e, traceback.format_exc())
        try:
            prozess.signale(sys.modules[__name__], cfg)
            prozess.faellig(sys.modules[__name__], cfg)
        except Exception as e:
            log(f"Prozess-Lernen: {e!r}")
        wake.wait(cfg.get("poll_seconds", 120))
        wake.clear()


if __name__ == "__main__":
    if len(sys.argv) > 2 and sys.argv[1] == "--job":
        job_prozess(sys.argv[2])
    else:
        main()
