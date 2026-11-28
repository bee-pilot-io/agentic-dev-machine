"""Prozess-Signale aus dem Journal: blindes Vorab-Review, Runde-1-Quote, Werkzeugfehler, menschliche Eingriffe."""
import sys, json, os
from datetime import datetime, timedelta
sys.path.insert(0, sys.argv[1])
import hostlib
class FakeAdo:
    abrufe = []
    def req(s, m, url, body=None):
        s.abrufe.append(url)
        return {"description": "" if "/10920?" in url else "Selbstprüfung … VORAB: 0 BLOCKER, 0 MAJOR"}
    def pr(s, proj, repo, pid):
        return s.req("GET", f"/{proj}/_apis/git/repositories/{repo}/pullrequests/{pid}?api-version=7.1")
hostlib.Ado = FakeAdo
import dispatcher as D, prozess
gesendet = []
D.notify = lambda text, buttons=None, projekt=None: gesendet.append((text, buttons)) or {}
home = hostlib.HOME
logs = home / "logs"; logs.mkdir(parents=True, exist_ok=True)
fehler = "bwrap: loopback: Failed RTM_NEWADDR"
for n in (1, 2):
    (logs / f"zitat{n}.log").write_text(json.dumps({
        "type": "user", "tool_use_result": {"stdout": f"Bekannter Fehler: `{fehler}`, liest also keinen Diff."},
    }))
st = {}
for n in (1, 2):
    prozess._auswerten(D, {}, st, {"ereignis": "job_ende", "zeit": datetime.now().isoformat(),
                                   "log": str(logs / f"zitat{n}.log")})
assert not st["werkzeug"] and not st.get("signale"), st

# ein Item: Derselbe Quelltext wurde in einem Codex- und einem Claude-Job gelesen.
quelltext = "if (error.code === 'ETIMEDOUT' || error.signal === 'SIGTERM') {"
faelle = [
    f"   133\t{quelltext}",
    json.dumps({"type": "user", "tool_use_result": {"stdout": quelltext, "stderr": ""}}),
    "Error: connect ETIMEDOUT 192.0.2.1:443",
    json.dumps({"type": "user", "message": {"content": [{"type": "tool_result", "is_error": True}]},
                "tool_use_result": "Exit code 128\nfatal: unable to access 'https://example.invalid/': Could not resolve host"}),
]
for n, inhalt in enumerate(faelle):
    pfad = logs / f"netz{n}.log"
    pfad.write_text(inhalt)
    prozess._auswerten(D, {}, st, {"ereignis": "job_ende", "zeit": datetime.now().isoformat(), "log": str(pfad)})
    if n < 2:
        assert "netz" not in st["werkzeug"], st
assert [t["auszug"] for t in st["werkzeug"]["netz"]] == ["ETIMEDOUT", "Could not resolve host"]
assert [s["art"] for s in st["signale"].values()] == ["werkzeugfehler"], st

(logs / "job1.log").write_text(f"…\n{fehler}\n…")
(logs / "job2.log").write_text(json.dumps({
    "type": "user", "tool_use_result": {"stderr": f"Vorherige Ausgabe\n{fehler}\n"},
}))
cfg = {"projects": [{"project": "SHOP", "repo_id": "r"}], "vorab_tor": True}
with hostlib.locked_json("prozess") as st:
    st["cursor"] = (datetime.now() - timedelta(minutes=5)).isoformat()
for i in range(5):
    D.journal("review", projekt="SHOP", item=100 + i, pr=200 + i, runde=1, urteil="fail", blocker=0, major=2)
# ein PR: Beim Flow ohne Vorab bleibt die schlechte Runde-1-Quote ein Signal.
ohne_vorab = {}
prozess._auswerten(D, dict(cfg, vorab_tor=False), ohne_vorab,
                  {"ereignis": "review", "projekt": "SHOP", "item": 56034, "pr": 10920,
                   "runde": 1, "urteil": "fail", "blocker": 2, "major": 0})
assert {v["art"] for v in ohne_vorab["signale"].values()} == {"runde1_quote"}, ohne_vorab
assert not D.ado.abrufe
prozess._auswerten(D, dict(cfg, vorab_tor=False, vorab_in_sitzung=True), ohne_vorab,
                  {"ereignis": "review", "projekt": "SHOP", "item": 56034, "pr": 10920,
                   "runde": 1, "urteil": "fail", "blocker": 2, "major": 0})
assert "vorab:10920" in ohne_vorab["signale"]
D.journal("job_ende", projekt="SHOP", item=1, phase="UMSETZUNG", log=str(logs / "job1.log"))
D.journal("job_ende", projekt="SHOP", item=2, phase="NACHARBEIT", log=str(logs / "job2.log"))
D.journal("mensch", projekt="SHOP", item=55845, aktion="erneut versuchen", von="Alex")
D.journal("mensch", projekt="SHOP", item=55890, aktion="Fragen per Knopf beantwortet", von="Alex")
prozess.signale(D, cfg)
sig = hostlib.read_json("prozess")["signale"]
arten = sorted({v["art"] for v in sig.values()})
assert arten == ["mensch_eingriff", "runde1_quote", "vorab_blind", "werkzeugfehler"], arten
assert sum(1 for v in sig.values() if v["art"] == "vorab_blind") == 5
assert not any("Fragen per Knopf" in v["beleg"] for v in sig.values()), "fachliche Antworten sind kein Eingriff"
n = len(sig); prozess.signale(D, cfg); assert len(hostlib.read_json("prozess")["signale"]) == n, "keine Doppel"
# Abgelehnte Signale kommen nicht wieder
with hostlib.locked_json("prozess") as st:
    st["abgelehnte_signale"] = ["mensch:SHOP:55845:erneut versuchen"]; st["signale"].pop("mensch:SHOP:55845:erneut versuchen")
    st["cursor"] = (datetime.now() - timedelta(minutes=5)).isoformat()
D.journal("mensch", projekt="SHOP", item=55845, aktion="erneut versuchen", von="Alex")
prozess.signale(D, cfg)
assert "mensch:SHOP:55845:erneut versuchen" not in hostlib.read_json("prozess")["signale"]
# Vorschlag melden: Knöpfe, kurz; Status-Meldungen genau einmal
with hostlib.locked_json("prozess") as st:
    st.setdefault("vorschlaege", {})["v1"] = {"titel": "Sandbox", "problem": "p `src/a/b/c.py`", "ursache": "u",
        "korrektur": "k", "risiko": "gering", "status": "wartet", "gemeldet": None, "signale": []}
prozess.signale(D, cfg); prozess.signale(D, cfg)
meld = [g for g in gesendet if "Prozess-Verbesserung" in g[0]]
assert len(meld) == 1 and meld[0][1][0][0]["callback_data"] == "proz_ok|v1" and "src/a" not in meld[0][0]
with hostlib.locked_json("prozess") as st:
    st["vorschlaege"]["v1"].update(status="eingespielt", commit="abcdef123456")
prozess.signale(D, cfg); prozess.signale(D, cfg)
assert sum(1 for g in gesendet if "Prozess-Verbesserung eingespielt" in g[0]) == 1
print("ALLE TESTS OK")
