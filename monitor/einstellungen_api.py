"""Einstellungen der Maschine im Dashboard: Rechner-Konfiguration ändern, Projekte/Repos verbinden, Zugänge erneuern.

Quelle der Wahrheit ist die Rechner-Konfiguration des Admins (~/.config/agent-host/rechner: host.yaml, projekte/,
regeln/), ein lokales Git-Repo. Jede Änderung wird dort committet (Verlauf, Rückgängig per git revert); danach wird das
Selbst-Update sofort angestoßen (systemctl --user start agent-host-update.service), das sie beim Agenten einspielt.

YAML wird zeilenweise geändert (Kommentare bleiben erhalten); das Ergebnis wird mit yaml.safe_load gegengeprüft – nur
der gewünschte Wert darf sich ändern. Gelingt das nicht, wird nur der betroffene Block der obersten Ebene neu erzeugt.

Zugänge: nie ausgeben, nur Status. Neue Werte gehen ausschließlich über stdin (nie als Prozess-Argument) an ein kleines
Prüf-/Schreibskript – beim Agenten per `sudo -n -u agent` (wie extra_api), beim Admin direkt. Prüfungen über urllib.

Test-Modus (EINSTELLUNGEN_TEST=1): kein sudo, Agent-Dateien unter EINSTELLUNGEN_AGENT_HOME, keine Netzprüfung
(Attrappe: Werte, die „gut“ enthalten, gelten als gültig), kein systemctl.
"""
import json
import os
import pwd
import re
import secrets
import shutil
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path

try:
    import yaml
except ImportError:          # python3-yaml gehört zur Grundausstattung (rechner-einrichten system)
    yaml = None

TEST = os.environ.get("EINSTELLUNGEN_TEST") == "1"
_SPERRE = threading.Lock()                     # eine Änderung (Datei + Commit) zur Zeit

# ---------------------------------------------------------------- Pfade

def _home():
    return Path(os.path.expanduser("~"))


def updater_env_pfad():
    return Path(os.path.expanduser(os.environ.get("AGENT_HOST_UPDATER_ENV", "~/.config/agent-host/updater.env")))


def updater_env():
    d = {}
    try:
        for zeile in updater_env_pfad().read_text().splitlines():
            if "=" in zeile and not zeile.strip().startswith("#"):
                k, v = zeile.split("=", 1)
                d[k.strip()] = v.strip()
    except OSError:
        pass
    return d


def rechner_dir():
    return Path(os.path.expanduser(updater_env().get("RECHNER_DIR") or "~/.config/agent-host/rechner")).resolve()


def agent_user():
    return updater_env().get("AGENT_USER") or "agent"


def agent_home():
    if TEST:
        return Path(os.environ["EINSTELLUNGEN_AGENT_HOME"])
    try:
        return Path(pwd.getpwnam(agent_user()).pw_dir)
    except KeyError:
        return Path("/home") / agent_user()


def bin_dir():
    return Path(os.path.expanduser(os.environ.get("EINSTELLUNGEN_BIN") or "~/.local/bin"))


def auftrag_dir():
    d = _home() / ".local" / "share" / "claude-monitor" / "einstellungen"
    d.mkdir(parents=True, exist_ok=True)
    return d


def vorlage_pfad():
    for p in (Path(os.environ.get("EINSTELLUNGEN_VORLAGE") or "/nonexistent"),
              _home() / ".local/share/agentic-dev-machine/aktuell/agent-host/vorlagen/host.yaml",
              Path(__file__).resolve().parent.parent / "agent-host" / "vorlagen" / "host.yaml"):
        if p.is_file():
            return p
    return None


def sicherer_pfad(basis, rel):
    """Pfad relativ zu basis – nie außerhalb (kein ..), nie absolut, nie in .git."""
    rel = str(rel or "")
    if not rel or rel.startswith(("/", "~")) or "\\" in rel or "\x00" in rel:
        raise ValueError("ungültiger Pfad")
    teile = rel.split("/")
    if any(t in ("..", ".", "") or t.startswith(".") for t in teile):
        raise ValueError("ungültiger Pfad")
    basis = Path(basis).resolve()
    p = (basis / rel).resolve()
    try:
        p.relative_to(basis)
    except ValueError:
        raise ValueError("Pfad außerhalb der Rechner-Konfiguration")
    return p


# ---------------------------------------------------------------- Felder (Schema)

SPRACHEN = {"de": "Deutsch", "en": "English", "es": "Español"}   # host.yaml: sprache (Standard de)
MODELL_RE = r"^(haiku|sonnet|opus)(/(low|medium|high|xhigh|max))?$"
FELDER = [
    # pfad, gruppe, titel, typ, optionen/grenzen, standard (falls nicht in der Vorlage), hilfe
    dict(pfad="kanal", gruppe="maschine", titel="Update-Kanal", typ="wahl", optionen=["stabil", "vorab"],
         hilfe="stabil: nur freigegebene Versionen · vorab: auch Vorab-Versionen (zum Testen)"),
    dict(pfad="sprache", gruppe="maschine", titel="Sprache / Language / Idioma", typ="wahl", optionen=list(SPRACHEN),
         optionen_text=SPRACHEN, standard="de",
         hilfe="Gilt für Dashboard, Telegram-Meldungen und die Texte der Agenten – nach dem nächsten Update-Lauf (≤ 5 Min.)"),
    dict(pfad="slots.claude", gruppe="kapazitaet", titel="Gleichzeitige Claude-Jobs", typ="zahl", min=0, max=8),
    dict(pfad="slots.codex", gruppe="kapazitaet", titel="Gleichzeitige Codex-Jobs", typ="zahl", min=0, max=8),
    dict(pfad="slots.ci", gruppe="kapazitaet", titel="Gleichzeitige CI-Läufe", typ="zahl", min=0, max=8),
    dict(pfad="max_impl_per_repo", gruppe="kapazitaet", titel="Umsetzungen je Repo gleichzeitig", typ="zahl", min=1, max=10),
    dict(pfad="wip_in_review", gruppe="kapazitaet", titel="Höchstens Items im Review", typ="zahl", min=1, max=30,
         hilfe="Sind mehr Items im Review, startet keine neue Umsetzung"),
    dict(pfad="max_runs_per_phase", gruppe="kapazitaet", titel="Läufe je Phase und Item", typ="zahl", min=1, max=20),
    dict(pfad="max_review_rounds", gruppe="kapazitaet", titel="Review-Runden", typ="zahl", min=1, max=10),
    dict(pfad="poll_seconds", gruppe="kapazitaet", titel="Abfrage-Intervall (Sekunden)", typ="zahl", min=30, max=3600),
    *[dict(pfad=f"timeouts_min.{ph}", gruppe="kapazitaet", titel=f"Zeitlimit {ph} (Minuten)", typ="zahl", min=5, max=720)
      for ph in ("PLAN", "UMSETZUNG", "NACHARBEIT", "CI", "REVIEW")],
    *[dict(pfad=f"max_turns.{ph}", gruppe="kapazitaet", titel=f"Höchstens Züge {ph}", typ="zahl", min=10, max=2000)
      for ph in ("PLAN", "UMSETZUNG", "NACHARBEIT")],
    dict(pfad="coordinator_model", gruppe="modelle", titel="Modell Koordinator", typ="wahl", optionen=["haiku", "sonnet", "opus"]),
    dict(pfad="codex_model", gruppe="modelle", titel="Codex-Modell", typ="text", muster=r"^[A-Za-z0-9._-]{1,60}$"),
    dict(pfad="codex_umsetzung.aktiv", gruppe="modelle", titel="Codex setzt kleine Typen um", typ="schalter"),
    dict(pfad="codex_umsetzung.typen", gruppe="modelle", titel="Typen für Codex", typ="mehrfach",
         optionen=["docs", "config", "test", "small-fix", "feature"]),
    dict(pfad="codex_umsetzung.effort", gruppe="modelle", titel="Codex-Aufwand (effort)", typ="wahl",
         optionen=["minimal", "low", "medium", "high", "xhigh"]),
    dict(pfad="codex_umsetzung.max_woche_pct", gruppe="modelle", titel="Codex nur bis Wochenkontingent (%)", typ="zahl", min=0, max=100),
    dict(pfad="codex_umsetzung.max_5h_pct", gruppe="modelle", titel="Codex nur bis 5-Std.-Kontingent (%)", typ="zahl", min=0, max=100),
    dict(pfad="codex_umsetzung.review", gruppe="modelle", titel="Review-Modell bei Codex-Umsetzung", typ="text", muster=MODELL_RE,
         hilfe="modell/aufwand, z. B. sonnet/high"),
    dict(pfad="max_opus_nacharbeit", gruppe="modelle", titel="Opus-Nacharbeiten je eskaliertem Item", typ="zahl", min=0, max=5),
    dict(pfad="kette_modell", gruppe="modelle", titel="Modell der Kette", typ="text", muster=MODELL_RE, hilfe="z. B. sonnet/high"),
    dict(pfad="usage_warn_percent", gruppe="modelle", titel="Warnschwellen Abo-Verbrauch (%)", typ="zahlen", min=1, max=100,
         hilfe="kommagetrennt, z. B. 80, 95"),
    dict(pfad="codex_ersatz.aktiv", gruppe="modelle", titel="Claude springt ein, wenn Codex im Limit ist", typ="schalter", standard=True),
    dict(pfad="telegram.chat_ids", gruppe="benachrichtigungen", titel="Telegram-Chat-IDs", typ="zahlen", min=-10**15, max=10**15,
         hilfe="kommagetrennt; Gruppen haben negative IDs"),
    dict(pfad="notify_job_start", gruppe="benachrichtigungen", titel="Meldung bei jedem Job-Start", typ="schalter"),
    dict(pfad="daily_summary_hour", gruppe="benachrichtigungen", titel="Tageszusammenfassung um (Uhr)", typ="zahl", min=0, max=23),
    dict(pfad="kennzeichnung", gruppe="benachrichtigungen", titel="Kennzeichnung (Überschrift für Agent-Texte)", typ="text",
         muster=r"^[^\n\r\t]{0,200}$", hilfe="Pflicht, wenn der Agent unter dem Konto eines Menschen arbeitet"),
]
FELD = {f["pfad"]: f for f in FELDER}


def _hol(obj, pfad):
    for k in pfad.split("."):
        if not isinstance(obj, dict) or k not in obj:
            return None
        obj = obj[k]
    return obj


def pruefe_wert(feld, wert):
    """Prüft und normalisiert einen Wert aus dem Formular. ValueError mit deutscher Meldung."""
    t, titel = feld["typ"], feld["titel"]
    if t == "zahl":
        if isinstance(wert, bool):
            raise ValueError(f"{titel}: Zahl erwartet")
        try:
            w = int(str(wert).strip())
        except ValueError:
            raise ValueError(f"{titel}: Zahl erwartet")
        if not feld["min"] <= w <= feld["max"]:
            raise ValueError(f"{titel}: erlaubt {feld['min']}–{feld['max']}")
        return w
    if t == "zahlen":
        roh = wert if isinstance(wert, list) else [x for x in re.split(r"[,\s]+", str(wert or "")) if x]
        out = []
        for x in roh:
            try:
                w = int(str(x).strip())
            except ValueError:
                raise ValueError(f"{titel}: nur ganze Zahlen")
            if not feld["min"] <= w <= feld["max"]:
                raise ValueError(f"{titel}: erlaubt {feld['min']}–{feld['max']}")
            out.append(w)
        if not 1 <= len(out) <= 10:
            raise ValueError(f"{titel}: 1–10 Werte")
        return out
    if t == "schalter":
        if not isinstance(wert, bool):
            raise ValueError(f"{titel}: an/aus erwartet")
        return wert
    if t == "wahl":
        if wert not in feld["optionen"]:
            raise ValueError(f"{titel}: erlaubt " + ", ".join(feld["optionen"]))
        return wert
    if t == "mehrfach":
        if not isinstance(wert, list) or any(x not in feld["optionen"] for x in wert):
            raise ValueError(f"{titel}: erlaubt " + ", ".join(feld["optionen"]))
        return [o for o in feld["optionen"] if o in wert]
    if t == "text":
        w = str(wert if wert is not None else "").strip()
        if not re.match(feld["muster"], w):
            raise ValueError(f"{titel}: ungültiger Wert")
        return w
    raise ValueError("unbekannter Feldtyp")


# ---------------------------------------------------------------- YAML zeilenweise ändern

_YAML_WORT = re.compile(r"^[A-Za-z_][A-Za-z0-9._/-]*$")
_YAML_SONDER = {"true", "false", "yes", "no", "on", "off", "null", "y", "n", "~"}


def yaml_wert(w):
    """Ein Wert als YAML in einer Zeile (Flow-Stil für Listen)."""
    if isinstance(w, bool):
        return "true" if w else "false"
    if isinstance(w, int):
        return str(w)
    if isinstance(w, list):
        return "[" + ", ".join(yaml_wert(x) for x in w) + "]"
    s = str(w)
    if _YAML_WORT.match(s) and s.lower() not in _YAML_SONDER:
        return s
    return "'" + s.replace("'", "''") + "'"


def _einzug(z):
    return len(z) - len(z.lstrip(" "))


def _leer_oder_kommentar(z):
    return not z.strip() or z.lstrip().startswith("#")


def _block_ende(zeilen, i, einzug):
    """Ende (exklusiv) des Unterblocks der Zeile i mit Einzug `einzug` (Kinder: tiefer eingerückt oder '- ' gleich tief)."""
    j, letzte = i + 1, i + 1
    while j < len(zeilen):
        z = zeilen[j]
        if _leer_oder_kommentar(z):
            j += 1
            continue
        e = _einzug(z)
        if e > einzug or (e == einzug and z.lstrip().startswith("- ")):
            j += 1
            letzte = j
            continue
        break
    return letzte


class _NichtZeilenweise(Exception):
    pass


def _zeilenweise(text, pfad, wert):
    zeilen = text.split("\n")
    start, ende, einzug = 0, len(zeilen), 0
    for n, k in enumerate(pfad):
        muster = re.compile(r"^" + " " * einzug + re.escape(k) + r":(\s|$)")
        idx = next((i for i in range(start, ende) if muster.match(zeilen[i])), None)
        if idx is None:
            neu = [" " * (einzug + 2 * m) + kk + ":" for m, kk in enumerate(pfad[n:-1])]
            neu.append(" " * (einzug + 2 * (len(pfad) - 1 - n)) + pfad[-1] + ": " + yaml_wert(wert))
            pos = ende
            if n == 0:
                while pos > 0 and not zeilen[pos - 1].strip():
                    pos -= 1
            zeilen[pos:pos] = neu
            return "\n".join(zeilen)
        rest = zeilen[idx][einzug + len(k) + 1:]
        if n == len(pfad) - 1:
            m = re.match(r"^\s*([^'\"#]*?)(\s+#.*)?$", rest)
            kommentar = (m.group(2) or "") if m else ""
            b_ende = _block_ende(zeilen, idx, einzug)
            while b_ende > idx + 1 and _leer_oder_kommentar(zeilen[b_ende - 1]):
                b_ende -= 1
            zeilen[idx:b_ende] = [" " * einzug + k + ": " + yaml_wert(wert) + kommentar]
            return "\n".join(zeilen)
        if rest.strip() and not rest.strip().startswith("#"):
            raise _NichtZeilenweise()               # Flow-Mapping o. Ä. – Block neu erzeugen
        b_ende = _block_ende(zeilen, idx, einzug)
        kinder = [zeilen[i] for i in range(idx + 1, b_ende) if not _leer_oder_kommentar(zeilen[i])]
        start, ende = idx + 1, b_ende
        einzug = _einzug(kinder[0]) if kinder else einzug + 2
    raise _NichtZeilenweise()


def _setze(obj, pfad, wert):
    for k in pfad[:-1]:
        if not isinstance(obj.get(k), dict):
            obj[k] = {}
        obj = obj[k]
    obj[pfad[-1]] = wert


def _block_neu(text, pfad, erwartet):
    """Rückfall: nur den Block der obersten Ebene pfad[0] aus dem Soll-Objekt neu schreiben."""
    zeilen = text.split("\n")
    k = pfad[0]
    muster = re.compile(r"^" + re.escape(k) + r":(\s|$)")
    neu = yaml.safe_dump({k: erwartet[k]}, allow_unicode=True, sort_keys=False, default_flow_style=None).rstrip("\n").split("\n")
    idx = next((i for i, z in enumerate(zeilen) if muster.match(z)), None)
    if idx is None:
        pos = len(zeilen)
        while pos > 0 and not zeilen[pos - 1].strip():
            pos -= 1
        zeilen[pos:pos] = neu
    else:
        b_ende = _block_ende(zeilen, idx, 0)
        while b_ende > idx + 1 and _leer_oder_kommentar(zeilen[b_ende - 1]):
            b_ende -= 1
        zeilen[idx:b_ende] = neu
    return "\n".join(zeilen)


def yaml_aendern(text, aenderungen):
    """aenderungen: {"a.b": wert}. Liefert den neuen Text; Kommentare bleiben. Prüft, dass sich nur diese Werte ändern."""
    if yaml is None:
        raise RuntimeError("python3-yaml fehlt")
    erwartet = yaml.safe_load(text) or {}
    if not isinstance(erwartet, dict):
        raise ValueError("YAML-Datei ist kein Mapping")
    for p, w in aenderungen.items():
        pfad = p.split(".")
        _setze(erwartet, pfad, w)
        try:
            kandidat = _zeilenweise(text, pfad, w)
            if (yaml.safe_load(kandidat) or {}) != _teilsoll(text, pfad, w):
                raise _NichtZeilenweise()
            text = kandidat
        except (_NichtZeilenweise, yaml.YAMLError):
            soll = _teilsoll(text, pfad, w)
            text = _block_neu(text, pfad, soll)
    if (yaml.safe_load(text) or {}) != erwartet:
        raise RuntimeError("YAML konnte nicht sicher geändert werden")
    if not text.endswith("\n"):
        text += "\n"
    return text


def _teilsoll(text, pfad, w):
    d = yaml.safe_load(text) or {}
    _setze(d, pfad, w)
    return d


# ---------------------------------------------------------------- Git der Rechner-Konfiguration

def _git(*args, check=True):
    r = subprocess.run(["git", "-C", str(rechner_dir()), "-c", "user.name=Autonomic Agent Overview (Dashboard)",
                        "-c", "user.email=admin@localhost", "-c", "commit.gpgsign=false", *args],
                       capture_output=True, text=True, timeout=30)
    if check and r.returncode:
        raise RuntimeError(f"git {args[0]}: " + (r.stderr or r.stdout).strip()[-300:])
    return r


def _git_bereit():
    rd = rechner_dir()
    if not (rd / "host.yaml").is_file():
        raise RuntimeError(f"Rechner-Konfiguration fehlt ({rd}/host.yaml) – zuerst rechner-einrichten verbinden")
    if not (rd / ".git").is_dir():
        _git("init", "-q")
        _git("add", "-A")
        _git("commit", "-q", "-m", "Stand vor der ersten Änderung im Dashboard", check=False)


def commit(dateien, nachricht):
    """Committet genau diese Dateien (relativ zum Rechner-Verzeichnis). Liefert den Kurz-Hash oder None (unverändert)."""
    _git("add", "-A", "--", *dateien)
    if _git("diff", "--cached", "--quiet", check=False).returncode == 0:
        return None
    _git("commit", "-q", "-m", nachricht, "--", *dateien)
    return _git("rev-parse", "--short", "HEAD").stdout.strip()


AUSGELOEST = []          # Test-Modus: angestoßene Updates zählen


def update_anstossen():
    """Selbst-Update sofort im Hintergrund (Fehler egal – der Timer kommt spätestens in 5 Min.)."""
    if TEST:
        AUSGELOEST.append(time.time())
        return
    try:
        subprocess.Popen(["systemctl", "--user", "start", "--no-block", "agent-host-update.service"],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
    except OSError:
        pass


def _schreiben(pfad, text):
    t = pfad.with_name(pfad.name + ".neu")
    t.write_text(text, encoding="utf-8")
    os.replace(t, pfad)


# ---------------------------------------------------------------- Lesen

def _yaml_lesen(p):
    try:
        return yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return {}


def _json_lesen(p):
    try:
        return json.loads(p.read_text())
    except (OSError, ValueError):
        return {}


def lokale_uebersteuerung():
    """config.local.json des Agenten (wirkt über host.yaml) – nur zur Anzeige."""
    return _json_lesen(agent_home() / "agent-host" / "config.local.json") or {}


def tracker(host=None):
    host = host if host is not None else _yaml_lesen(rechner_dir() / "host.yaml")
    return "linear" if host.get("tracker") == "linear" else "ado"


def projekt_namen():
    d = rechner_dir() / "projekte"
    return sorted(p.stem for p in d.glob("*.yaml")) if d.is_dir() else []


def projekte(host):
    lokal = (lokale_uebersteuerung().get("projekte") or {})
    tg = {}
    try:
        st = agent_dateien_status([{"id": n, "datei": f"~/.config/telegram/{n}.token", "art": "telegram"}
                                   for n in projekt_namen()], pruefen=False)
        tg = {x["id"]: x.get("vorhanden") for x in st}
    except Exception:
        pass
    out = []
    for n in projekt_namen():
        d = _yaml_lesen(rechner_dir() / "projekte" / f"{n}.yaml")
        out.append({"name": n, "project": d.get("project") or n, "mode": d.get("mode") or host.get("mode") or "observe",
                    "mode_lokal": (lokal.get(d.get("project") or n) or {}).get("mode"),
                    "ci": d.get("ci") or "", "repo": d.get("repo") or "", "linear_team": d.get("linear_team") or "",
                    "org": d.get("org") or host.get("org") or "", "aktiv": d.get("aktiv", True) is not False,
                    "bot_token": tg.get(n)})
    return out


def regeln():
    d = rechner_dir() / "regeln"
    if not d.is_dir():
        return []
    return sorted(str(p.relative_to(d)) for p in d.rglob("*") if p.is_file() and not any(
        t.startswith(".") for t in p.relative_to(d).parts))


def uebersicht():
    if yaml is None:
        return {"ok": False, "fehler": "python3-yaml fehlt (sudo apt install python3-yaml)"}
    rd = rechner_dir()
    host = _yaml_lesen(rd / "host.yaml")
    vorlage = _yaml_lesen(vorlage_pfad()) if vorlage_pfad() else {}
    lokal = lokale_uebersteuerung()
    felder = []
    for f in FELDER:
        std = _hol(vorlage, f["pfad"])
        felder.append({**f, "wert": _hol(host, f["pfad"]), "standard": std if std is not None else f.get("standard"),
                       "lokal": _hol({k: v for k, v in lokal.items() if k != "projekte"}, f["pfad"])})
    ah = agent_home() / "agent-host"
    try:
        installiert = (ah / ".version").read_text().strip()
    except OSError:
        installiert = None
    control = _json_lesen(ah / "state" / "control.json")
    env = updater_env()
    sprache = str(_yaml_lesen(ah / "host" / "host.yaml").get("sprache") or "de").lower()   # installiert = wirksam
    return {"ok": True, "rechner": host.get("rechner") or env.get("AGENT_HOST_RECHNER"),
            "beschreibung": host.get("beschreibung"), "tracker": tracker(host), "org": host.get("org"),
            "kanal_updater": env.get("KANAL"), "konfig_da": (rd / "host.yaml").is_file(), "git": (rd / ".git").is_dir(),
            "rechner_dir": str(rd), "felder": felder, "projekte": projekte(host), "regeln": regeln(),
            "installiert": installiert, "pausiert": bool(control.get("paused")), "version": dict(_VERSION),
            "sprache": sprache if sprache in SPRACHEN else "de"}


# ---------------------------------------------------------------- Speichern

def speichern(d):
    """POST /api/einstellungen/speichern {aenderungen: {pfad: wert}} → host.yaml, Commit, Update."""
    roh = d.get("aenderungen")
    if not isinstance(roh, dict) or not roh:
        raise ValueError("keine Änderungen")
    if len(roh) > 60:
        raise ValueError("zu viele Änderungen")
    aenderungen = {}
    for p, w in roh.items():
        if p not in FELD:
            raise ValueError(f"unbekannte Einstellung: {str(p)[:40]}")
        aenderungen[p] = pruefe_wert(FELD[p], w)
    with _SPERRE:
        _git_bereit()
        datei = rechner_dir() / "host.yaml"
        alt_text = datei.read_text(encoding="utf-8")
        alt = yaml.safe_load(alt_text) or {}
        aenderungen = {p: w for p, w in aenderungen.items() if _hol(alt, p) != w}
        if not aenderungen:
            return {"ok": True, "commit": None, "hinweis": "nichts geändert"}
        _schreiben(datei, yaml_aendern(alt_text, aenderungen))
        teile = [f"{p}: {yaml_wert(_hol(alt, p)) if _hol(alt, p) is not None else '–'} → {yaml_wert(w)}"
                 for p, w in aenderungen.items()]
        kopf = "Einstellungen: " + (teile[0] if len(teile) == 1 else f"{len(teile)} Werte geändert")
        sha = commit(["host.yaml"], kopf + "\n\n" + "\n".join(teile) + "\n\n(Autonomic Agent Overview, Einstellungen)")
        if "kanal" in aenderungen:
            _kanal_updater(aenderungen["kanal"])
    update_anstossen()
    return {"ok": True, "commit": sha, "geaendert": list(aenderungen)}


def _kanal_updater(kanal):
    """Der Updater liest den Kanal aus updater.env – dort mitziehen (nicht versioniert, gehört dem Admin)."""
    p = updater_env_pfad()
    try:
        zeilen = [z for z in p.read_text().splitlines() if not z.startswith("KANAL=")]
    except OSError:
        return
    zeilen.append(f"KANAL={kanal}")
    _schreiben(p, "\n".join(zeilen) + "\n")


NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,62}$")
CI_RE = re.compile(r"^(?![/-])(?!.*\.\.)[A-Za-z0-9._/-]{1,120}$")
TEAM_RE = re.compile(r"^[A-Z][A-Z0-9]{0,9}$")
GH_REPO_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})/[A-Za-z0-9._-]{1,100}$")


def _projekt_pruefen(name):
    name = str(name or "")
    if not NAME_RE.match(name):
        raise ValueError("Projektname: Buchstaben, Ziffern, . _ - (keine Leerzeichen)")
    return name


def projekt_aendern(d):
    """POST /api/einstellungen/projekt {projekt, mode?, ci?} → projekte/<projekt>.yaml, Commit, Update."""
    name = _projekt_pruefen(d.get("projekt"))
    aend = {}
    if "mode" in d:
        if d["mode"] not in ("observe", "live"):
            raise ValueError("Modus: observe oder live")
        aend["mode"] = d["mode"]
    if "ci" in d:
        ci = str(d["ci"] or "").strip()
        if not CI_RE.match(ci):
            raise ValueError("CI-Skript: relativer Pfad im Repo, z. B. scripts/ci.sh")
        aend["ci"] = ci
    if not aend:
        raise ValueError("keine Änderung")
    with _SPERRE:
        _git_bereit()
        datei = sicherer_pfad(rechner_dir(), f"projekte/{name}.yaml")
        if not datei.is_file():
            raise ValueError("unbekanntes Projekt")
        alt_text = datei.read_text(encoding="utf-8")
        alt = yaml.safe_load(alt_text) or {}
        aend = {k: v for k, v in aend.items() if alt.get(k) != v}
        if aend:
            _schreiben(datei, yaml_aendern(alt_text, aend))
            sha = commit([f"projekte/{name}.yaml"], f"Projekt {name}: " + ", ".join(
                f"{k} {alt.get(k) or '–'} → {v}" for k, v in aend.items()) + "\n\n(Autonomic Agent Overview, Einstellungen)")
        else:
            sha = None
    if "mode" in aend:
        _lokalen_modus_entfernen(alt.get("project") or name)
    update_anstossen()
    return {"ok": True, "commit": sha}


def _lokalen_modus_entfernen(projekt):
    """Eine alte Übersteuerung (projekt-einrichten --live/--beobachten) würde die Projektdatei verdecken."""
    p = agent_home() / "agent-host" / "config.local.json"
    if ((lokale_uebersteuerung().get("projekte") or {}).get(projekt) or {}).get("mode") is None:
        return
    skript = ("import json,os,sys\n"
              f"p={str(p)!r}\n"
              "d=json.load(open(p))\n"
              "pr=(d.get('projekte') or {}).get(sys.argv[1]) or {}\n"
              "pr.pop('mode',None)\n"
              "t=p+'.neu'; json.dump(d,open(t,'w'),indent=2,ensure_ascii=False); os.replace(t,p)\n")
    try:
        _als_agent(["-c", skript, projekt], zeitlimit=10)
    except Exception:
        pass


def regel_lesen(name):
    p = sicherer_pfad(rechner_dir() / "regeln", name)
    if not p.is_file():
        return {"ok": False, "fehler": "Datei nicht gefunden"}
    return {"ok": True, "name": name, "text": p.read_text(encoding="utf-8", errors="replace")}


REGEL_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,80}\.(md|txt|yaml)$")


def regel_schreiben(d):
    """POST /api/einstellungen/regel {name, text} oder {name, loeschen: true}."""
    name = str(d.get("name") or "")
    if not all(REGEL_NAME_RE.match(t) if i == len(Path(name).parts) - 1 else NAME_RE.match(t)
               for i, t in enumerate(Path(name).parts)) or not name:
        raise ValueError("Dateiname: z. B. 50-eigene-regel.md")
    with _SPERRE:
        _git_bereit()
        p = sicherer_pfad(rechner_dir() / "regeln", name)
        rel = str(p.relative_to(rechner_dir()))
        if d.get("loeschen"):
            if not p.is_file():
                raise ValueError("Datei nicht gefunden")
            p.unlink()
            sha = commit([rel], f"Rechner-Regel {name} gelöscht\n\n(Autonomic Agent Overview, Einstellungen)")
        else:
            text = str(d.get("text") or "")
            if len(text) > 200_000:
                raise ValueError("Text zu lang")
            neu = not p.exists()
            p.parent.mkdir(parents=True, exist_ok=True)
            _schreiben(p, text.replace("\r\n", "\n"))
            sha = commit([rel], f"Rechner-Regel {name} {'angelegt' if neu else 'geändert'}\n\n(Autonomic Agent Overview, Einstellungen)")
    update_anstossen()
    return {"ok": True, "commit": sha}


def verlauf(n=20):
    rd = rechner_dir()
    if not (rd / ".git").is_dir():
        return {"ok": True, "commits": [], "hinweis": "noch keine Historie"}
    r = _git("log", f"-n{int(n)}", "--format=%x1e%H%x1f%h%x1f%an%x1f%aI%x1f%s", "--name-only", check=False)
    commits = []
    for block in r.stdout.split("\x1e")[1:]:
        kopf, _, rest = block.partition("\n")
        h, kurz, autor, zeit, betreff = (kopf.split("\x1f") + [""] * 5)[:5]
        commits.append({"sha": h, "kurz": kurz, "autor": autor, "zeit": zeit, "betreff": betreff,
                        "dateien": [x for x in rest.strip().splitlines() if x][:20]})
    return {"ok": True, "commits": commits}


def rueckgaengig(d):
    """POST /api/einstellungen/rueckgaengig {sha} → git revert (nur Commits aus dem angezeigten Verlauf)."""
    sha = str(d.get("sha") or "")
    if not re.match(r"^[0-9a-f]{40}$", sha):
        raise ValueError("ungültiger Commit")
    with _SPERRE:
        if sha not in {c["sha"] for c in verlauf(20)["commits"]}:
            raise ValueError("Commit nicht im Verlauf der letzten 20 Änderungen")
        r = _git("revert", "--no-edit", sha, check=False)
        if r.returncode:
            _git("revert", "--abort", check=False)
            raise RuntimeError("Rückgängig nicht möglich (spätere Änderungen betreffen dieselben Zeilen): "
                               + (r.stderr or r.stdout).strip()[-200:])
        neu = _git("rev-parse", "--short", "HEAD").stdout.strip()
        kanal = _yaml_lesen(rechner_dir() / "host.yaml").get("kanal")
        if kanal in ("stabil", "vorab") and kanal != updater_env().get("KANAL"):
            _kanal_updater(kanal)
    update_anstossen()
    return {"ok": True, "commit": neu}


# ---------------------------------------------------------------- Hintergrund-Aufträge (Projekt verbinden, Update)

AUFTRAG_RE = re.compile(r"^\d{8}-\d{6}-[0-9a-f]{4}$")
_LAUFEND = {}       # Auftrags-ID → Popen (nur ohne systemd-run, z. B. im Test)


def verbinden_befehl(d, trk):
    """Kommandozeile für projekt-einrichten (ohne Rückfragen). Validiert alle Eingaben."""
    projekt = _projekt_pruefen(d.get("projekt"))
    befehl = [str(bin_dir() / "projekt-einrichten"), "--projekt", projekt]
    if trk == "linear":
        team = str(d.get("linear_team") or "").strip().upper()
        repo = str(d.get("github_repo") or "").strip()
        repo = re.sub(r"^https://github\.com/|\.git$", "", repo)
        if not TEAM_RE.match(team):
            raise ValueError("Linear-Team: Team-Key wie WEB (Großbuchstaben/Ziffern)")
        if not GH_REPO_RE.match(repo) or ".." in repo:
            raise ValueError("GitHub-Repo: owner/name")
        befehl += ["--linear-team", team, "--github-repo", repo]
    else:
        repo = str(d.get("repo") or "").strip()
        if repo:
            if not NAME_RE.match(repo):
                raise ValueError("Repo: Buchstaben, Ziffern, . _ -")
            befehl += ["--repo", repo]
        if d.get("neu"):
            befehl.append("--neu")
    ci = str(d.get("ci") or "").strip()
    if ci:
        if not CI_RE.match(ci):
            raise ValueError("CI-Skript: relativer Pfad im Repo, z. B. scripts/ci.sh")
        befehl += ["--ci", ci]
    return befehl + ["--ohne-rueckfragen"]


ENDE_RE = re.compile(r"^__ENDE rc=(\d+)$", re.M)
# Läuft in einer eigenen systemd-Unit (nicht im Prozessbaum des Monitors): ein Update startet den Monitor neu und
# darf sich dabei nicht selbst abbrechen. Ende und Exit-Code stehen als letzte Zeile im Protokoll.
HUELLE = '"$@"; rc=$?; echo; echo "__ENDE rc=$rc"; ' \
         'if [ "$rc" = 0 ] && [ "${NACH_UPDATE:-}" = 1 ]; then systemctl --user start --no-block agent-host-update.service ' \
         '>/dev/null 2>&1 || true; fi; exit $rc'


def _auftrag_laeuft(meta):
    try:
        text = (auftrag_dir() / f"{meta['id']}.log").read_text(errors="replace")
    except OSError:
        text = ""
    m = ENDE_RE.search(text)
    if m:
        return False, int(m.group(1)), text
    proc = _LAUFEND.get(meta["id"])
    if proc is not None:
        return proc.poll() is None, None, text
    if meta.get("unit") and not TEST:
        r = subprocess.run(["systemctl", "--user", "is-active", meta["unit"]], capture_output=True, text=True, timeout=10)
        return r.stdout.strip() in ("active", "activating"), None, text
    return False, None, text


def _auftrag_starten(art, befehl, titel, danach_update=False):
    for p in sorted(auftrag_dir().glob("*.json"), reverse=True)[:15]:
        m = _json_lesen(p)
        if m.get("art") == art and _auftrag_laeuft(m)[0]:
            raise RuntimeError(f"läuft bereits (Auftrag {m['id']})")
    aid = datetime.now().strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(2)
    d = auftrag_dir()
    log = d / f"{aid}.log"
    log.write_bytes(b"")
    meta = {"id": aid, "art": art, "titel": titel, "befehl": " ".join(befehl), "start": datetime.now().isoformat(timespec="seconds")}
    pfad_env = f"{bin_dir()}:{os.environ.get('PATH', '/usr/bin:/bin')}"
    huelle = ["bash", "-c", HUELLE, "_", *befehl]
    gestartet = False
    if not TEST and shutil.which("systemd-run"):
        unit = f"claude-monitor-{art}-{aid}"
        r = subprocess.run(["systemd-run", "--user", "--quiet", "--collect", f"--unit={unit}",
                            f"--working-directory={_home()}", "-p", f"StandardOutput=append:{log}",
                            "-p", f"StandardError=append:{log}", f"--setenv=PATH={pfad_env}", "--setenv=PYTHONUNBUFFERED=1",
                            f"--setenv=NACH_UPDATE={1 if danach_update else 0}", *huelle],
                           capture_output=True, text=True, timeout=20, stdin=subprocess.DEVNULL)
        if r.returncode == 0:
            meta["unit"] = unit
            gestartet = True
    if not gestartet:
        env = {**os.environ, "PYTHONUNBUFFERED": "1", "PATH": pfad_env,
               "NACH_UPDATE": "1" if danach_update and not TEST else "0"}
        with open(log, "ab") as fh:
            _LAUFEND[aid] = subprocess.Popen(huelle, stdin=subprocess.DEVNULL, stdout=fh, stderr=subprocess.STDOUT,
                                             env=env, start_new_session=True, cwd=str(_home()))
    (d / f"{aid}.json").write_text(json.dumps(meta, ensure_ascii=False))
    return {"ok": True, "auftrag": aid}


def verbinden(d):
    """POST /api/einstellungen/verbinden → projekt-einrichten im Hintergrund, Protokoll per /auftrag."""
    if not (rechner_dir() / "host.yaml").is_file():
        raise RuntimeError("Rechner-Konfiguration fehlt – zuerst rechner-einrichten verbinden")
    befehl = verbinden_befehl(d, tracker())
    return _auftrag_starten("verbinden", befehl, f"Projekt {befehl[2]} verbinden", danach_update=True)


def auftrag(aid):
    if not AUFTRAG_RE.match(aid or ""):
        return {"ok": False, "fehler": "ungültige ID"}
    meta = _json_lesen(auftrag_dir() / f"{aid}.json")
    if not meta:
        return {"ok": False, "fehler": "unbekannter Auftrag"}
    laeuft, rc, text = _auftrag_laeuft(meta)
    text = ENDE_RE.sub("", text).rstrip()
    return {"ok": True, **meta, "laeuft": laeuft, "rc": rc, "text": text[-30000:]}


def auftraege():
    d = auftrag_dir()
    out = []
    for p in sorted(d.glob("*.json"), reverse=True)[:15]:
        m = _json_lesen(p)
        if m:
            laeuft, rc, _ = _auftrag_laeuft(m)
            out.append({**m, "laeuft": laeuft, "rc": rc})
    return {"ok": True, "auftraege": out}


_VERSION = {"text": None, "zeit": None, "laeuft": False, "neueste": None, "installiert": None, "fehler": None}


def version_pruefen():
    """POST /api/einstellungen/version-pruefen: aktualisieren --nur-pruefen im Hintergrund (holt Tags, dauert)."""
    if _VERSION["laeuft"]:
        return {"ok": True, "hinweis": "Prüfung läuft"}
    _VERSION["laeuft"] = True

    def lauf():
        try:
            r = subprocess.run([str(bin_dir() / "aktualisieren"), "--nur-pruefen"], capture_output=True, text=True,
                               timeout=180, stdin=subprocess.DEVNULL)
            t = (r.stdout.strip().splitlines() or [""])[-1]
            m = re.search(r"installiert:\s*(\S+)\s*·\s*neueste\s*\(([^)]*)\):\s*(\S+)", t)
            _VERSION.update(text=t or r.stderr.strip()[-200:], zeit=datetime.now().isoformat(timespec="seconds"),
                            installiert=m.group(1) if m else None, neueste=m.group(3) if m else None,
                            fehler=None if m else (r.stderr.strip()[-200:] or t or "keine Antwort"))
        except Exception as e:
            _VERSION.update(fehler=str(e)[:200], zeit=datetime.now().isoformat(timespec="seconds"))
        _VERSION["laeuft"] = False
    threading.Thread(target=lauf, daemon=True).start()
    return {"ok": True, "hinweis": "Prüfung gestartet"}


def version_installieren(d):
    v = str(d.get("version") or "")
    if not re.match(r"^v\d+\.\d+\.\d+(-[0-9A-Za-z.]+)?$", v):
        raise ValueError("Version wie v1.2.3")
    return _auftrag_starten("update", [str(bin_dir() / "aktualisieren"), "--erzwingen", v], f"Version {v} installieren")


# ---------------------------------------------------------------- Zugänge

# Prüf-/Schreibskript: läuft als Admin oder (per sudo) als Agent. Eingabe JSON auf stdin, Ausgabe JSON ohne Geheimnisse.
ZUGANG_SKRIPT = r'''
import base64, json, os, sys, urllib.request, urllib.error, subprocess
from concurrent.futures import ThreadPoolExecutor
E = json.load(sys.stdin)
TEST = os.environ.get("EINSTELLUNGEN_TEST") == "1"
CFG = os.path.realpath(os.path.expanduser("~/.config"))

def pfad(p):
    q = os.path.realpath(os.path.expanduser(p))
    if not q.startswith(CFG + os.sep):
        raise ValueError("Pfad außerhalb von ~/.config")
    return q

def http(url, kopf, daten=None):
    r = urllib.request.Request(url, data=daten, headers={"User-Agent": "agent-host-monitor", **kopf})
    with urllib.request.urlopen(r, timeout=8) as a:
        return a.status, dict(a.headers), a.read(200000)

def pruefe(art, wert, org):
    if TEST:
        return ({"gueltig": True, "info": "Test"} if "gut" in wert else {"gueltig": False, "fehler": "abgelehnt (Test)"})
    try:
        if art == "github":
            s, h, b = http("https://api.github.com/user", {"Authorization": "Bearer " + wert, "Accept": "application/vnd.github+json"})
            ab = {k.lower(): v for k, v in h.items()}.get("github-authentication-token-expiration")
            return {"gueltig": True, "info": json.loads(b).get("login"), "ablauf": ab}
        if art == "ado":
            if not org:
                return {"gueltig": None, "fehler": "keine ADO-Organisation"}
            s, h, b = http(f"https://dev.azure.com/{org}/_apis/connectionData",
                           {"Authorization": "Basic " + base64.b64encode((":" + wert).encode()).decode()})
            if "json" not in (h.get("Content-Type") or h.get("content-type") or ""):
                return {"gueltig": False, "fehler": "abgelehnt (Anmeldeseite statt Antwort)"}
            u = json.loads(b).get("authenticatedUser") or {}
            return {"gueltig": True, "info": u.get("providerDisplayName")}
        if art == "linear":
            s, h, b = http("https://api.linear.app/graphql", {"Authorization": wert, "Content-Type": "application/json"},
                           json.dumps({"query": "{ viewer { id name } }"}).encode())
            v = ((json.loads(b).get("data") or {}).get("viewer") or {})
            return {"gueltig": bool(v.get("id")), "info": v.get("name")}
        if art == "figma":
            s, h, b = http("https://api.figma.com/v1/me", {"X-Figma-Token": wert})
            r = json.loads(b)
            return {"gueltig": bool(r.get("id")), "info": r.get("handle") or r.get("email")}
        if art == "telegram":
            s, h, b = http(f"https://api.telegram.org/bot{wert}/getMe", {})
            r = json.loads(b)
            return {"gueltig": bool(r.get("ok")), "info": "@" + str((r.get("result") or {}).get("username"))}
    except urllib.error.HTTPError as e:
        if art == "figma" and e.code == 403:     # gültiges Token ohne „Current user: Read“ – Dateien lesen geht trotzdem
            return {"gueltig": True, "info": "File content (read)"}
        return {"gueltig": False, "fehler": f"abgelehnt (HTTP {e.code})"}
    except Exception as e:
        return {"gueltig": None, "fehler": ("nicht erreichbar: " + type(e).__name__)}
    return {"gueltig": None}

def status(e):
    o = {"id": e["id"]}
    try:
        p = pfad(e["datei"])
        o["vorhanden"] = os.path.isfile(p) and os.path.getsize(p) > 0
        if o["vorhanden"]:
            o["geaendert"] = int(os.path.getmtime(p))
            if E.get("pruefen"):
                o.update(pruefe(e["art"], open(p).read().strip(), e.get("org")))
    except Exception as x:
        o["fehler"] = type(x).__name__
    return o

def anmeldung(art):
    if TEST:
        return {"id": art, "angemeldet": None}
    befehl = "claude auth status </dev/null 2>/dev/null" if art == "claude" else "codex login status </dev/null 2>&1"
    try:
        r = subprocess.run(["bash", "-lc", befehl], capture_output=True, text=True, timeout=12, stdin=subprocess.DEVNULL)
        aus = r.stdout
        ok = '"loggedIn": true' in aus if art == "claude" else ("logged in" in aus.lower() and "not logged in" not in aus.lower())
        return {"id": art, "angemeldet": ok}
    except Exception as x:
        return {"id": art, "angemeldet": None, "fehler": type(x).__name__}

if E["modus"] == "status":
    with ThreadPoolExecutor(8) as ex:
        aus = list(ex.map(status, E["eintraege"]))
        if E.get("anmeldung"):
            aus += list(ex.map(anmeldung, ["claude", "codex"]))
    print(json.dumps(aus))
elif E["modus"] == "schreiben":
    wert = E["wert"].strip()
    erg = pruefe(E["art"], wert, E.get("org"))
    if erg.get("gueltig") is not True:
        print(json.dumps({"ok": False, "fehler": "Prüfung fehlgeschlagen: " + str(erg.get("fehler") or "ungültig")}))
    else:
        p = pfad(E["datei"])
        os.makedirs(os.path.dirname(p), mode=0o700, exist_ok=True)
        t = p + ".neu"
        fd = os.open(t, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(wert + "\n")
        os.replace(t, p)
        print(json.dumps({"ok": True, "info": erg.get("info"), "ablauf": erg.get("ablauf")}))
'''


def _als_agent(args, eingabe=None, zeitlimit=30):
    if TEST:
        vorne, env = ["python3"], {**os.environ, "HOME": str(agent_home())}
    else:
        vorne, env = ["sudo", "-n", "-u", agent_user(), "-H", "/usr/bin/python3"], None
    r = subprocess.run([*vorne, *args], input=(eingabe or "").encode(), capture_output=True, timeout=zeitlimit, env=env)
    if r.returncode:
        raise RuntimeError(r.stderr.decode(errors="replace").strip()[-200:] or "sudo fehlgeschlagen")
    return r.stdout.decode()


def _als_admin(args, eingabe=None, zeitlimit=30):
    r = subprocess.run(["python3", *args], input=(eingabe or "").encode(), capture_output=True, timeout=zeitlimit)
    if r.returncode:
        raise RuntimeError(r.stderr.decode(errors="replace").strip()[-200:] or "Prüfskript fehlgeschlagen")
    return r.stdout.decode()


def agent_dateien_status(eintraege, pruefen=False, anmeldung=False):
    aus = _als_agent(["-c", ZUGANG_SKRIPT], json.dumps({"modus": "status", "eintraege": eintraege, "pruefen": pruefen,
                                                          "anmeldung": anmeldung}), zeitlimit=40)
    return json.loads(aus or "[]")


def zugaenge_katalog(trk=None, org=None):
    trk = trk or tracker()
    k = [
        dict(id="admin_github", wer="admin", datei="~/.config/github/token", art="github",
             titel="GitHub-Token (Admin)", zweck="Maschinen-Repo: Prozess-PRs (öffentliches Repo: Updates ohne Token)", noetig=False),
        dict(id="admin_ado", wer="admin", datei="~/.config/ado/pat", art="ado", titel="ADO-PAT (Admin)",
             zweck="Projekte einrichten", noetig=trk == "ado"),
        dict(id="agent_ado", wer="agent", datei="~/.config/ado/pat", art="ado", titel="ADO-PAT (Agent)",
             zweck="Boards und Repos", noetig=trk == "ado"),
        dict(id="agent_linear", wer="agent", datei="~/.config/linear/api_key", art="linear", titel="Linear-API-Key (Agent)",
             zweck="Issues in Linear", noetig=trk == "linear"),
        dict(id="agent_github", wer="agent", datei="~/.config/github/agent_token", art="github",
             titel="GitHub-Token (Agent)", zweck="Produkt-Repos, Pull Requests", noetig=trk == "linear"),
        dict(id="agent_figma", wer="agent", datei="~/.config/figma/token", art="figma", titel="Figma-Token (Agent)",
             zweck="Screens aus Figma lesen (Plan, Umsetzung, Review) – nur Lesen", noetig=False),
        dict(id="agent_tg:_host", wer="agent", datei="~/.config/telegram/_host.token", art="telegram",
             titel="Telegram-Bot der Maschine", zweck="Meldungen, Rückfragen, Updates"),
    ]
    for n in projekt_namen():
        k.append(dict(id=f"agent_tg:{n}", wer="agent", datei=f"~/.config/telegram/{n}.token", art="telegram",
                      titel=f"Telegram-Bot {n}", zweck=f"Bot des Projekts {n}"))
    for e in k:
        e.setdefault("noetig", True)
        e["org"] = org
    return k


ANMELDUNGEN = [
    dict(id="claude", titel="Claude-Abo (Agent)", befehl="sudo -u agent -i claude auth login"),
    dict(id="codex", titel="Codex/ChatGPT-Abo (Agent)", befehl="sudo -u agent -i codex login --device-auth"),
]


def zugaenge(pruefen=False):
    host = _yaml_lesen(rechner_dir() / "host.yaml")
    kat = zugaenge_katalog(tracker(host), host.get("org"))
    nur = lambda wer: [{k: e[k] for k in ("id", "datei", "art", "org")} for e in kat if e["wer"] == wer]
    status = {}
    fehler = []
    try:
        for x in json.loads(_als_admin(["-c", ZUGANG_SKRIPT], json.dumps(
                {"modus": "status", "eintraege": nur("admin"), "pruefen": pruefen}), zeitlimit=40) or "[]"):
            status[x["id"]] = x
    except Exception as e:
        fehler.append("Admin: " + str(e)[:150])
    try:
        for x in agent_dateien_status(nur("agent"), pruefen=pruefen, anmeldung=pruefen):
            status[x["id"]] = x
    except Exception as e:
        fehler.append("Agent: " + str(e)[:150])
    ERLAUBT = ("vorhanden", "geaendert", "gueltig", "info", "ablauf", "fehler", "angemeldet")
    zeilen = [{**{k: e[k] for k in ("id", "wer", "titel", "zweck", "datei", "art", "noetig")},
               **{k: v for k, v in (status.get(e["id"]) or {}).items() if k in ERLAUBT}} for e in kat]
    anm = [{**a, **{k: v for k, v in (status.get(a["id"]) or {}).items() if k in ERLAUBT}} for a in ANMELDUNGEN]
    return {"ok": True, "zugaenge": zeilen, "anmeldungen": anm, "geprueft": pruefen, "fehler": fehler}


def zugang_setzen(d):
    """POST /api/einstellungen/zugang {id, wert} – erst prüfen, dann speichern (nur stdin, Antwort ohne Wert)."""
    zid = str(d.get("id") or "")
    wert = str(d.get("wert") or "").strip()
    if not re.match(r"^[\x21-\x7e]{8,500}$", wert):
        raise ValueError("Wert fehlt oder enthält ungültige Zeichen")
    if zid.startswith("agent_tg:") and zid != "agent_tg:_host":
        _projekt_pruefen(zid.split(":", 1)[1])
    host = _yaml_lesen(rechner_dir() / "host.yaml")
    e = next((x for x in zugaenge_katalog(tracker(host), host.get("org")) if x["id"] == zid), None)
    if not e:
        raise ValueError("unbekannter Zugang")
    if e["art"] == "telegram" and not re.match(r"^\d{5,}:[A-Za-z0-9_-]{30,}$", wert):
        raise ValueError("Das sieht nicht nach einem Bot-Token aus (Zahl:Zeichenfolge von @BotFather)")
    eingabe = json.dumps({"modus": "schreiben", "datei": e["datei"], "art": e["art"], "org": e["org"], "wert": wert})
    aus = (_als_agent if e["wer"] == "agent" else _als_admin)(["-c", ZUGANG_SKRIPT], eingabe, zeitlimit=40)
    erg = json.loads(aus or "{}")
    if not erg.get("ok"):
        raise RuntimeError(erg.get("fehler") or "nicht gespeichert")
    if e["wer"] == "agent":
        update_anstossen()           # Bot-Dienste werden beim Update-Lauf abgeglichen
    return {"ok": True, "info": erg.get("info"), "ablauf": erg.get("ablauf")}


# ---------------------------------------------------------------- Routen (aus server.py)

def get(pfad, q):
    eins = lambda k: (q.get(k) or [""])[0]
    if pfad == "/api/einstellungen":
        return uebersicht()
    if pfad == "/api/einstellungen/zugaenge":
        return zugaenge(pruefen=eins("pruefen") == "1")
    if pfad == "/api/einstellungen/verlauf":
        return verlauf()
    if pfad == "/api/einstellungen/regel":
        return regel_lesen(eins("name"))
    if pfad == "/api/einstellungen/auftrag":
        return auftrag(eins("id"))
    if pfad == "/api/einstellungen/auftraege":
        return auftraege()
    if pfad == "/api/einstellungen/version":
        return {"ok": True, **_VERSION}
    return None


def post(pfad, d):
    routen = {
        "/api/einstellungen/speichern": speichern,
        "/api/einstellungen/projekt": projekt_aendern,
        "/api/einstellungen/verbinden": verbinden,
        "/api/einstellungen/zugang": zugang_setzen,
        "/api/einstellungen/regel": regel_schreiben,
        "/api/einstellungen/rueckgaengig": rueckgaengig,
        "/api/einstellungen/version-pruefen": lambda _d: version_pruefen(),
        "/api/einstellungen/version-installieren": version_installieren,
    }
    f = routen.get(pfad)
    return f(d) if f else None
