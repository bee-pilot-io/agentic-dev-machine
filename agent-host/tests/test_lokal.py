"""Lokaler Start (hosting.yaml → lokal): Variablen nur beim Agenten (Liste ohne Werte), Env-Datei mit 600, Start in
eigener Arbeitskopie mit Tunnel-Adresse im Befehl, Konsole, Stopp der ganzen Prozessgruppe samt stopp_befehl."""
import json
import os
import stat
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, sys.argv[1])
import hostlib
import lokal as L


def sh(cwd, *a):
    return subprocess.run(a, cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


tmp = Path.home() / "lk"
tmp.mkdir()
remote, repo = tmp / "r.git", tmp / "repo"
sh(tmp, "git", "init", "-q", "--bare", "-b", "main", str(remote))
sh(tmp, "git", "clone", "-q", str(remote), str(repo))
for k, v in (("user.name", "T"), ("user.email", "t@x")):
    sh(repo, "git", "config", k, v)
(repo / ".gitignore").write_text(".env.*\n!.env.example\n")
(repo / ".env.example").write_text("# Datenbank\nMONGO_CONSTRING=\nPORT=3000\n\n# Schlüssel als Datei\nFIREBASE_SDK_KEY_PATH=\n")
(repo / "start.sh").write_text('#!/usr/bin/env bash\nset -a; . ./.env.local; set +a\n'
                               'echo "Start mit $1 · PORT=$PORT · Mongo gesetzt: ${MONGO_CONSTRING:+ja}"\n'
                               'cat "$FIREBASE_SDK_KEY_PATH"; echo\nsleep 60 & wait\n')
os.chmod(repo / "start.sh", 0o755)
(repo / "hosting.yaml").write_text("lokal:\n  befehl: ./start.sh {url:4200}\n  env_datei: .env.local\n"
                                   "  env_vorlage: .env.example\n  ports: [4200, 3300]\n  oeffnen: 4200\n"
                                   "  stopp_befehl: echo gestoppt > stopp.txt\n")
sh(repo, "git", "add", "-A"); sh(repo, "git", "commit", "-qm", "x"); sh(repo, "git", "push", "-q", "origin", "main")
(hostlib.HOST_DIR / "projekte").mkdir(parents=True, exist_ok=True)
(hostlib.HOST_DIR / "host.yaml").write_text("tracker: linear\nlokal_tunnel: https://abc-{port}.euw.devtunnels.ms/\n")
(hostlib.HOST_DIR / "projekte" / "app.yaml").write_text(f"project: app\nlinear_team: APP\nrepo: a/app\npath: {repo}\n")
(hostlib.HOST_DIR / "projekte" / "ohne.yaml").write_text(f"project: ohne\nlinear_team: OH\nrepo: a/oh\npath: {tmp}/fehlt\n")
cfg = hostlib.load_config()

# ---------------------------------------------------------------- Variablen
lst = L.env_liste("app", cfg)
assert lst["lokal"] and [v["name"] for v in lst["variablen"]] == ["MONGO_CONSTRING", "PORT", "FIREBASE_SDK_KEY_PATH"]
assert lst["variablen"][0]["kommentar"] == "Datenbank" and lst["variablen"][1]["beispiel"] == "3000"
assert lst["variablen"][2]["art"] == "datei" and not any(v["gesetzt"] for v in lst["variablen"])
assert L.env_setzen("app", {"MONGO_CONSTRING": {"wert": "mongodb://geheim@x"}, "PORT": {"wert": "3999"},
                            "FIREBASE_SDK_KEY_PATH": {"datei": '{"key": "geheim-datei"}', "dateiname": "sa.json"},
                            "EIGENE": {"wert": "1"}}, cfg) == 4
roh = json.dumps(L.env_liste("app", cfg))
assert "geheim" not in roh and "3999" not in roh, "Liste zeigt nie Werte"
lst = L.env_liste("app", cfg)["variablen"]
assert all(v["gesetzt"] for v in lst) and lst[-1]["name"] == "EIGENE" and lst[-1]["vorlage"] is False
assert stat.S_IMODE(os.stat(L._env_datei("app")).st_mode) == 0o600
assert stat.S_IMODE(os.stat(L._dateien_dir("app") / "FIREBASE_SDK_KEY_PATH.json").st_mode) == 0o600
for falsch in ({"1X": {"wert": "a"}}, {"A": {"wert": "zwei\nzeilen"}}):
    try:
        L.env_setzen("app", falsch, cfg)
        raise SystemExit(f"nicht abgelehnt: {falsch}")
    except ValueError:
        pass
assert L.env_setzen("app", {"EIGENE": None}, cfg) == 1 and "EIGENE" not in L.env_lesen("app")

# ---------------------------------------------------------------- Status vor dem Start
st = L.status(cfg)
assert list(st) == ["app"], "nur Projekte mit lokal-Abschnitt"
assert not st["app"]["laeuft"] and st["app"]["variablen_fehlend"] == 0
assert st["app"]["ports"][0] == {"port": 4200, "offen": False, "url": "https://abc-4200.euw.devtunnels.ms/"}

# ---------------------------------------------------------------- Start, Konsole, Stopp
r = L.starten("app", "main", cfg)
assert r["ref"] == "origin/main"
wt = L.LOKAL_DIR / "app"
envd = wt / ".env.local"
assert envd.is_file() and stat.S_IMODE(os.stat(envd).st_mode) == 0o600
assert "PORT='3999'" in envd.read_text() and str(L._dateien_dir("app")) in envd.read_text()
try:
    L.starten("app", "main", cfg)
    raise SystemExit("zweiter Start muss abgelehnt werden")
except ValueError:
    pass
lp = L.LOG_DIR / "app.log"
for _ in range(50):
    if "geheim-datei" in lp.read_text():
        break
    time.sleep(0.1)
text = lp.read_text()
assert "Start mit https://abc-4200.euw.devtunnels.ms · PORT=3999 · Mongo gesetzt: ja" in text, text
assert sh(repo, "git", "status", "--porcelain") == "", "Haupt-Arbeitskopie bleibt unberührt"
st = L.status(cfg)["app"]
assert st["laeuft"] and st["ref"] == "origin/main"
pid = hostlib.read_json("lokal")["app"]["pid"]
L.stoppen("app", cfg, warten_s=5)
assert not L._laeuft(pid) and (wt / "stopp.txt").read_text().strip() == "gestoppt"
kinder = subprocess.run(["pgrep", "-f", "sleep 60"], capture_output=True, text=True).stdout.split()
assert not [k for k in kinder if Path(f"/proc/{k}/cwd").exists() and os.readlink(f"/proc/{k}/cwd").startswith(str(wt))], \
    "ganze Prozessgruppe beendet"
st = L.status(cfg)["app"]
assert not st["laeuft"] and st["exit"] == "gestoppt" and "gestoppt" in lp.read_text()
# Ungültige Stände
for ref in ("../x", "main;rm", ""):
    try:
        L.starten("app", ref, cfg)
        raise SystemExit(f"Stand nicht abgelehnt: {ref!r}")
    except ValueError:
        pass
print("ok")
