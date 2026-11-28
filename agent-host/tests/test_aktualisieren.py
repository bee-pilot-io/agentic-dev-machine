"""Updater (bin/aktualisieren) gegen ein nachgebautes Monorepo mit Versions-Tags: Erstinstallation ohne Rückfrage,
neue Version → Telegram-Frage (einmal), Freigabe → Installation mit Sicherung, rote Tests → nichts installiert,
kaputter Code → zurück auf die alte Version, lokale Rechner-Konfiguration ohne Version, Kanal vorab."""
import getpass
import json
import os
import subprocess
import sys
from pathlib import Path

REPO = Path(sys.argv[1])
HOME = Path.home()
QUELLE = HOME / "quelle"
STUB_HOSTLIB = '''
import json, os
from contextlib import contextmanager
from pathlib import Path
BASE = Path.home() / "agent-host"; STATE = BASE / "state"
def read_json(n, default=None):
    f = STATE / f"{n}.json"
    return json.loads(f.read_text()) if f.exists() else (default if default is not None else {})
@contextmanager
def locked_json(n):
    d = read_json(n); yield d; STATE.mkdir(parents=True, exist_ok=True); (STATE / f"{n}.json").write_text(json.dumps(d))
def notify(text, buttons=None, projekt=None):
    with open(Path.home() / "meldungen.jsonl", "a") as f: f.write(json.dumps({"text": text, "buttons": buttons}) + "\\n")
def load_config(): return {"projects": []}
'''


def sh(*cmd, cwd=None, env=None, check=True):
    r = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, stdin=subprocess.DEVNULL)   # nie auf stdin warten
    if check and r.returncode:
        raise SystemExit(f"{cmd} → {r.returncode}\n{r.stdout}\n{r.stderr}")
    return r


def version(tag, tests_ok=True, kaputt=False, aenderung="", updater_zusatz=""):
    ah = QUELLE / "agent-host"
    (ah / "tests").mkdir(parents=True, exist_ok=True)
    (ah / "bin").mkdir(exist_ok=True)
    (ah / "hostlib.py").write_text(STUB_HOSTLIB)
    (ah / "dispatcher.py").write_text(("raise RuntimeError('kaputt')\n" if kaputt else "") + f"VERSION = '{tag}'\n")
    (ah / "bot.py").write_text("import hostlib\n")
    (ah / "tests" / "run.sh").write_text("#!/usr/bin/env bash\n" + ("exit 0\n" if tests_ok else "echo '✗ test_x.py'; exit 1\n"))
    for s in ("aktualisieren", "versionen.py", "github_pr.py", "fortschritt.sh", "rechner-einrichten", "projekt-einrichten"):
        if (REPO / "bin" / s).exists():
            (ah / "bin" / s).write_bytes((REPO / "bin" / s).read_bytes()
                                         + (updater_zusatz.encode() if s == "aktualisieren" else b""))
    (QUELLE / "regelwerk" / "flow").mkdir(parents=True, exist_ok=True)
    (QUELLE / "regelwerk" / "flow" / "01.md").write_text(f"Regel {tag} {aenderung}\n")
    cl = QUELLE / "CHANGELOG.md"
    alt = cl.read_text() if cl.exists() else "# Änderungen\n"
    cl.write_text(alt.replace("# Änderungen\n", f"# Änderungen\n\n## {tag.lstrip('v')}\n- Neu in {tag} {aenderung}\n", 1))
    sh("git", "add", "-A", cwd=QUELLE)
    sh("git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", tag, cwd=QUELLE)
    sh("git", "tag", tag, cwd=QUELLE)


QUELLE.mkdir()
sh("git", "init", "-q", "-b", "main", cwd=QUELLE)
version("v1.0.0")
version("v1.2.0")
version("v1.3.0-rc.1")           # Vorabversion: nur im Kanal vorab

RECHNER = HOME / ".config" / "agent-host" / "rechner"
(RECHNER / "projekte").mkdir(parents=True)
(RECHNER / "host.yaml").write_text("rechner: testmaschine\nmode: observe\n")
ENV = HOME / ".config" / "agent-host" / "updater.env"
ENV.write_text(f"AGENT_HOST_RECHNER=testmaschine\nAGENT_USER={getpass.getuser()}\nKANAL=stabil\nREPO_URL={QUELLE}\n"
               "MONITOR=nein\nOHNE_DIENSTE=1\nGESUND_SEKUNDEN=5\nNACHFRAGE_STUNDEN=24\n")
env = dict(os.environ, HOME=str(HOME), PATH=os.environ.get("PATH", "/usr/bin:/bin"))
AKT = str(REPO / "bin" / "aktualisieren")
INST = HOME / "agent-host"


def lauf(*args):
    return sh("timeout", "60", "bash", AKT, *args, env=env)


def meldungen():
    f = HOME / "meldungen.jsonl"
    return [json.loads(z) for z in f.read_text().splitlines()] if f.exists() else []


def zustand():
    f = INST / "state" / "update.json"
    return json.loads(f.read_text()) if f.exists() else {}


def freigeben(v):
    z = zustand(); z.update(version=v, status="freigegeben"); (INST / "state" / "update.json").write_text(json.dumps(z))


# 1) Erstinstallation: neueste stabile Version, ohne Rückfrage; Rechner-Konfiguration und Regelwerk dabei
r = lauf()
assert (INST / ".version").read_text().strip() == "v1.2.0", r.stdout + r.stderr
assert (INST / "host" / "host.yaml").read_text().startswith("rechner: testmaschine")
assert "v1.2.0" in (INST / "regelwerk" / "flow" / "01.md").read_text()
assert (HOME / ".local" / "bin" / "aktualisieren").is_symlink()
assert not any("Neue Version" in m["text"] for m in meldungen())
assert "installiert: v1.2.0 · neueste (stabil): v1.2.0" in lauf("--nur-pruefen").stdout

# 2) Neue Version → genau eine Rückfrage mit Knöpfen und Änderungen aus dem CHANGELOG
version("v1.2.1", aenderung="Telegram-Knopf")
lauf()
neu = [m for m in meldungen() if "Neue Version v1.2.1" in m["text"]]
assert len(neu) == 1 and "Telegram-Knopf" in neu[0]["text"], meldungen()
assert neu[0]["buttons"][0][0]["callback_data"] == "upd_ok|v1.2.1"
assert zustand()["status"] == "wartet" and (INST / ".version").read_text().strip() == "v1.2.0"
lauf()
assert len([m for m in meldungen() if "Neue Version v1.2.1" in m["text"]]) == 1, "nicht erneut fragen"

# 3) Freigabe → Installation mit Sicherung der alten Version
freigeben("v1.2.1")
lauf()
assert (INST / ".version").read_text().strip() == "v1.2.1"
assert zustand()["status"] == "installiert"
assert (HOME / ".local" / "share" / "agent-host-sicherung" / "v1.2.0.tar").exists()
assert any("v1.2.1 installiert" in m["text"] for m in meldungen())

# 4) Rote Tests der neuen Version → nichts installiert, Meldung, kein zweiter Versuch
version("v1.3.0", tests_ok=False)
lauf(); freigeben("v1.3.0"); lauf()
assert (INST / ".version").read_text().strip() == "v1.2.1"
assert zustand()["status"] == "fehlgeschlagen" and "Tests" in zustand()["fehler"]
assert any("v1.3.0 nicht installiert" in m["text"] for m in meldungen())

# 5) Kaputter Code (Import scheitert) → zurück auf die alte Version
version("v1.4.0", kaputt=True)
lauf(); freigeben("v1.4.0"); lauf()
assert (INST / ".version").read_text().strip() == "v1.2.1", (INST / ".version").read_text()
assert "kaputt" not in (INST / "dispatcher.py").read_text()
assert any("v1.4.0 zurückgenommen" in m["text"] for m in meldungen())
assert Path(os.readlink(HOME / ".local" / "share" / "agentic-dev-machine" / "aktuell")).name == "v1.2.1"

# 6) Lokale Rechner-Konfiguration geändert → sofort eingespielt, ohne neue Version
(RECHNER / "host.yaml").write_text("rechner: testmaschine\nmode: live\n")
lauf()
assert "mode: live" in (INST / "host" / "host.yaml").read_text() and (INST / ".version").read_text().strip() == "v1.2.1"

# 7) Kanal vorab sieht Vorabversionen; erzwingen installiert eine bestimmte Version
ENV.write_text(ENV.read_text().replace("KANAL=stabil", "KANAL=vorab"))
version("v1.5.0-rc.1")
assert "neueste (vorab): v1.5.0-rc.1" in lauf("--nur-pruefen").stdout
lauf("--erzwingen", "v1.2.0")
assert (INST / ".version").read_text().strip() == "v1.2.0"

# 8) Neuer Updater in der neuen Version: Er übernimmt die Installation (Korrekturen am Updater wirken sofort);
#    die Tests laufen dabei nur einmal
ENV.write_text(ENV.read_text().replace("KANAL=vorab", "KANAL=stabil"))
version("v1.6.0", updater_zusatz="\n# geänderter Updater\n")
r = lauf("--erzwingen", "v1.6.0")
assert "Updater der Version v1.6.0 übernimmt" in r.stdout and "bereits bestanden" in r.stdout, r.stdout
assert (INST / ".version").read_text().strip() == "v1.6.0"
assert r.stdout.count("✓ Tests der Version") == 1, r.stdout

# 9) Versionslogik
V = str(REPO / "bin" / "versionen.py")
assert sh("python3", V, "neueste", "stabil", env=env).stdout.strip() == ""
neueste = subprocess.run(["python3", V, "neueste", "stabil"], input="v1.9.0 v1.10.0 v1.10.1-rc.1 x", capture_output=True, text=True)
assert neueste.stdout.strip() == "v1.10.0"
assert subprocess.run(["python3", V, "neuer", "v1.10.0-rc.2", "v1.10.0-rc.1"]).returncode == 0
assert subprocess.run(["python3", V, "neuer", "v1.10.0-rc.2", "v1.10.0"]).returncode == 1
assert sh("python3", V, "naechste", "v1.2.3", "minor").stdout.strip() == "v1.3.0"
print("ALLE TESTS OK")
