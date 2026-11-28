"""Ausrollen bei Linear-Projekten (TEAM-123 statt AB#123, Feature → MINOR, Vermerk am Ticket) und die zeitweise
Testumgebung vor dem Ausrollen: starten (URL aus dem Skript), warnen, verlängern, selbst beenden, Fehler räumt auf."""
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, sys.argv[1])
import hostlib


class Tracker:
    kommentare = []

    def add_comment(self, project, wid, text):
        Tracker.kommentare.append((project, wid, text))

    def items(self, project, ids):
        return [{"id": i, "fields": {"System.WorkItemType": "Feature", "System.Title": f"T{i}"}} for i in ids]


hostlib.tracker_client = lambda: Tracker()
import release as R

GESENDET = []
R.notify = lambda text, buttons=None, projekt=None: GESENDET.append((text, buttons)) or True

LIN = {"project": "webshop", "linear_team": "WEB"}
ADO = {"project": "shop"}

# ---------------------------------------------------------------- Tickets in Commit-Texten
assert R.item_ids(LIN, "WEB-12: Duell anlegen (#3)") == [12]
assert R.item_ids(LIN, "AB#5 und WEB-7, nochmal WEB-7") == [5, 7]
assert R.item_ids(LIN, "XTEN-3 und WEB-30x") == [], "nur ganze Verweise"
assert R.item_ids(ADO, "WEB-12 AB#9") == [9], "ADO-Projekt kennt nur AB#"
assert R.item_ref(LIN, 12) == "WEB-12" and R.item_ref(ADO, 9) == "AB#9"
assert R.INTERN.match("Erkenntnisse der Agenten aktualisieren (#13)") and not R.INTERN.match("WEB-1: Erkenntnisse")
assert "Feature" in R.NEUE_FUNKTION and R.next_version("v1.3.0", "1.0.0", True) == "v1.4.0"

# ---------------------------------------------------------------- Konfiguration
H = {"umgebungen": {"prod": {"anbieter": "gcp"},
                    "test": {"anbieter": "gcp", "laufzeit_std": 2,
                             "starten": {"befehl": "scripts/testumgebung.sh start", "vorbereitung": "true"},
                             "beenden": {"befehl": "scripts/testumgebung.sh stop", "vorbereitung": "true"}}}}
assert R.test_cfg(H) and R.test_laufzeit_std(H) == 2.0
assert R.test_cfg({"umgebungen": {"test": {"beenden": {"befehl": "x"}}}}) is None, "ohne Startbefehl keine Testumgebung"
assert R.test_laufzeit_std({}) == float(R.TEST_LAUFZEIT_STD)

# ---------------------------------------------------------------- Testumgebung starten
repo = Path.home() / "repo"
repo.mkdir()
for c in (["init", "-q", "-b", "main"], ["-c", "user.name=T", "-c", "user.email=t@x", "commit", "-q", "--allow-empty", "-m", "x"]):
    subprocess.run(["git", *c], cwd=repo, check=True)
P = {"project": "webshop", "linear_team": "WEB", "path": str(repo)}
AUFRUFE = []


def lauf(ausgabe, rc=0):
    def run_logged(cmd, cwd, lp, timeout, env=None):
        AUFRUFE.append((cmd, env))
        lp.parent.mkdir(parents=True, exist_ok=True)
        if cmd == ["true"]:                # Vorbereitung gelingt immer
            return 0, None
        lp.write_text(ausgabe)
        return rc, None
    return run_logged


def ausfuehren(kind, version="v1.4.0", ausgabe="", rc=0, env=None, h=H):
    umg, gruppe, schl = R.ART[kind]
    env_cfg = env if env is not None else h["umgebungen"][umg]
    cmd = (env_cfg.get(gruppe) or {}).get(schl) or "x"
    R._run_order_in({}, {"kind": kind}, P, repo, h, env_cfg, cmd, version, kind, lauf(ausgabe, rc), lambda e: e,
                    lambda **k: None)


ausfuehren("test", ausgabe="baue …\nURL: https://test---webshop-app.a.run.app\n")
t = hostlib.read_json("releases")["webshop"]["test"]
assert t["url"] == "https://test---webshop-app.a.run.app" and t["version"] == "v1.4.0", t
assert AUFRUFE[-1][1]["UMGEBUNG"] == "test" and AUFRUFE[-1][1]["VERSION"] == "1.4.0"
assert abs((datetime.fromisoformat(t["bis"]) - datetime.now()) - timedelta(hours=2)) < timedelta(minutes=1)
text, knoepfe = GESENDET[-1]
assert "läuft</b>" in text and "test---webshop-app" in text
assert knoepfe[0] == [{"text": "🔗 Testumgebung öffnen", "url": "https://test---webshop-app.a.run.app"}], knoepfe[0]
assert [k["callback_data"] for z in knoepfe[1:] for k in z] == ["teststop|webshop", "testlaenger|webshop", "deploy|webshop|v1.4.0"]
assert R.test_meldung_buttons(P, "v1", 1, "javascript:x")[0][0]["text"].startswith("🛑"), "nur https-Links als Knopf"

# ---------------------------------------------------------------- warnen, verlängern, ablaufen
cfg = {"projects": [P]}
R.hosting = lambda p, ref="origin/main": H
with hostlib.locked_json("releases") as r:
    r["webshop"]["test"]["bis"] = (datetime.now() + timedelta(minutes=10)).isoformat(timespec="seconds")
n = len(GESENDET)
R.testumgebung_ablauf(cfg)
R.testumgebung_ablauf(cfg)
assert len(GESENDET) == n + 1 and "endet um" in GESENDET[-1][0], "genau eine Warnung"
neu = R.test_verlaengern("webshop", H)
assert neu and neu - datetime.now() > timedelta(hours=2), "verlängert um eine Laufzeit ab dem bisherigen Ende"
assert hostlib.read_json("releases")["webshop"]["test"]["gewarnt"] is False
R.testumgebung_ablauf(cfg, jetzt=neu + timedelta(seconds=1))
R.testumgebung_ablauf(cfg, jetzt=neu + timedelta(seconds=2))
q = hostlib.read_json("orders", default={"queue": []})["queue"]
assert [(o["kind"], o["project"]) for o in q] == [("test_stop", "webshop")], q
assert R.test_verlaengern("webshop", H) is None, "nach dem Beenden-Auftrag nicht mehr verlängerbar"

# ---------------------------------------------------------------- beenden
ausfuehren("test_stop")
assert "test" not in hostlib.read_json("releases")["webshop"]
assert "beendet" in GESENDET[-1][0] and AUFRUFE[-1][1]["UMGEBUNG"] == "test"
assert not R.test_beenden_beauftragen("webshop"), "nichts mehr zu beenden"

# ---------------------------------------------------------------- Start schlägt fehl → gleich wieder abbauen
with hostlib.locked_json("orders", default={"queue": []}) as o:
    o["queue"] = []
ausfuehren("test", version="v1.5.0", ausgabe="Fehler", rc=1)
assert "fehlgeschlagen" in GESENDET[-1][0]
q = hostlib.read_json("orders", default={"queue": []})["queue"]
assert [(o["kind"], o["version"]) for o in q] == [("test_stop", "v1.5.0")], q
assert hostlib.read_json("releases")["webshop"]["test"]["stop_beauftragt"] is True

# ---------------------------------------------------------------- Ausrollen: Vermerk an jedem Ticket
with hostlib.locked_json("releases") as r:
    r["webshop"].update(angefragt="v1.4.0", angefragt_sha="x", angefragt_ids=[12, 7], angefragt_text="webshop v1.4.0")
ausfuehren("deploy", env={"anbieter": "gcp", "ausrollen": {"befehl": "scripts/ausrollen.sh", "vorbereitung": "true"}})
assert [(w, t.startswith("Info von Agent: Live in v1.4.0")) for _, w, t in Tracker.kommentare] == [(12, True), (7, True)]
rel = hostlib.read_json("releases")["webshop"]
assert rel["live"] == "v1.4.0" and rel["angefragt_ids"] == [] and rel["angefragt"] is None

# ---------------------------------------------------------------- Aufträge aus Telegram/Dashboard
with hostlib.locked_json("orders", default={"queue": []}) as o:
    o["queue"] = []
P["mode"] = "live"
cfg = {"projects": [P]}
ok, text = R.auftrag_annehmen("deploy", "webshop", "v1.4.0", wer="Alex", cfg=cfg)
assert not ok and "bereits live" in text
ok, text = R.auftrag_annehmen("deploy", "webshop", "v1.5.0", wer="Alex", cfg=cfg)
assert ok and "sobald die laufenden Agenten-Jobs fertig sind" in text, text
assert not R.auftrag_annehmen("deploy", "webshop", "v1.5.0", wer="Alex", cfg=cfg)[0], "doppelt"
assert not R.auftrag_annehmen("deploy", "webshop", "1.5; rm", wer="x", cfg=cfg)[0], "Version wird geprüft"
assert not R.auftrag_annehmen("deploy", "fremd", "v1.5.0", cfg=cfg)[0]
assert R.auftrag_annehmen("test", "webshop", "v1.5.0", wer="Alex", cfg=cfg)[0]
ok, text = R.auftrag_annehmen("test", "webshop", "v1.5.0", wer="Alex", cfg=cfg)
assert not ok and "schon beauftragt" in text, "derselbe Auftrag wartet nie doppelt"
assert R.auftrag_annehmen("preview", "webshop", "v1.5.0", wer="Alex", cfg=cfg)[0]
q = hostlib.read_json("orders")["queue"]
assert [o["kind"] for o in q] == ["deploy", "test", "preview"], q
# Während Agenten arbeiten: nur Nebenbei-Aufträge, in Reihenfolge; Ausrollen wartet
assert R.pop_order(nur_nebenbei=True)["kind"] == "test" and R.pop_order(nur_nebenbei=True)["kind"] == "preview"
assert R.pop_order(nur_nebenbei=True) is None and R.has_orders()
with hostlib.locked_json("orders") as o:
    o["queue"] = [{"kind": "deploy", "project": "webshop", "version": "v1.5.0", "by": "Alex"},
                  {"kind": "test", "project": "webshop", "version": "v1.5.0", "by": "Alex"}]
try:
    R.auftrag_annehmen("loeschen", "webshop", "v1.5.0", cfg=cfg)
    raise SystemExit("unbekannte Art muss abgelehnt werden")
except ValueError:
    pass

# ---------------------------------------------------------------- Übersicht fürs Dashboard
with hostlib.locked_json("releases") as r:
    r["webshop"].update(angefragt="v1.5.0", angefragt_text="webshop.example v1.5.0\n\n- Duell (WEB-12)",
                        test={"version": "v1.5.0", "url": "https://t", "bis": "2099-01-01T10:00:00"})
u = R.hosting_uebersicht(cfg)["webshop"]
assert u["live"] == "v1.4.0" and u["angefragt"] == "v1.5.0" and u["aenderungen"] == "- Duell (WEB-12)"
assert u["test_moeglich"] and u["test"]["url"] == "https://t" and u["test_laufzeit_std"] == 2.0
assert [a["art"] for a in u["auftraege"]] == ["deploy", "test"] and u["zugang_ok"] is False   # kein angemeldetes Konto im Test
assert R.hosting_uebersicht({"projects": []}) == {}

# ---------------------------------------------------------------- Testumgebung „lokal“: Vorschau über den Tunnel
import socket, urllib.request
with socket.socket() as so:
    so.bind(("127.0.0.1", 0)); PORT = so.getsockname()[1]
CFG_L = {"vorschau": {"port": PORT, "url": "https://x-8791.devtunnels.ms/"}, "projects": [P]}
HL = {"umgebungen": {"test": {"anbieter": "lokal", "laufzeit_std": 1,
                              "starten": {"befehl": "npm run build", "verzeichnis": "dist/site", "vorbereitung": "true"}}}}
(repo / "dist/site").mkdir(parents=True)
(repo / "dist/site/index.html").write_text("<h1>Vorschau</h1>")
(repo / "dist/site/404.html").write_text("weg")
with hostlib.locked_json("releases") as r:
    r["webshop"].pop("test", None)
R._run_order_in(CFG_L, {"kind": "test"}, P, repo, HL, HL["umgebungen"]["test"], "npm run build", "v2.0.0", "test",
                lauf("gebaut"), lambda e: e, lambda **k: None)
t = hostlib.read_json("releases")["webshop"]["test"]
assert t["url"] == "https://x-8791.devtunnels.ms/", t
assert urllib.request.urlopen(f"http://127.0.0.1:{PORT}/").read() == b"<h1>Vorschau</h1>"
try:
    urllib.request.urlopen(f"http://127.0.0.1:{PORT}/gibtsnicht")
    raise SystemExit("404 erwartet")
except urllib.error.HTTPError as e:
    assert e.code == 404 and e.read() == b"weg" and e.headers["X-Robots-Tag"].startswith("noindex")
(repo / "dist/site/index.html").write_text("geändert")
assert urllib.request.urlopen(f"http://127.0.0.1:{PORT}/").read() == b"<h1>Vorschau</h1>", "Kopie, nicht die Arbeitskopie"
pid = hostlib.read_json("vorschau")["pid"]
# Beenden: ohne Befehl und ohne Arbeitskopie
R.hosting = lambda p, ref="origin/main": HL
R.run_order(CFG_L, {"kind": "test_stop", "project": "webshop", "version": "v2.0.0"}, None, None, None, None)
assert "test" not in hostlib.read_json("releases")["webshop"] and hostlib.read_json("vorschau") == {}
import time
for _ in range(20):
    if not R._vorschau_laeuft(pid):
        break
    time.sleep(0.1)
assert not R._vorschau_laeuft(pid) and not (R.VORSCHAU_DIR / "webshop").exists()
# Build-Ausgabe außerhalb des Repos wird abgelehnt
HX = {"umgebungen": {"test": {"anbieter": "lokal", "starten": {"befehl": "x", "verzeichnis": "../../etc", "vorbereitung": "true"}}}}
R._run_order_in(CFG_L, {"kind": "test"}, P, repo, HX, HX["umgebungen"]["test"], "x", "v2.0.1", "test", lauf("ok"), lambda e: e,
                lambda **k: None)
assert "außerhalb" in GESENDET[-1][0] and hostlib.read_json("vorschau") == {}
print("ok")
