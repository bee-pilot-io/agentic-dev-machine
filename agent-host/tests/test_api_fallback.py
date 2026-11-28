"""API-Fallback: Im Abo-Limit laufen Jobs über den Claude-API-Key, mit kostenbewusster Modellwahl; danach wieder Abo."""
import os, sys, time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import hostlib
hostlib.Ado = lambda: None
import dispatcher as D

D.notify = lambda *a, **k: {}
D.push_recent = lambda *a, **k: None
D.journal = lambda *a, **k: None


class AdoStub:
    def __init__(self):
        self.tags, self.kommentare = [], []
    def item(self, projekt, wid):
        return {"id": wid, "fields": {"System.Tags": "; ".join(self.tags)}}
    def comments(self, projekt, wid, top=20):
        return [{"id": i, "text": t} for i, t in enumerate(self.kommentare)]


D.ado = AdoStub()
P = {"project": "Test"}
key_datei = Path(os.environ["HOME"]) / "api.key"
cfg = {"api_fallback": {"aktiv": True, "key_datei": str(key_datei), "tagesbudget_usd": 10},
       "codex_ersatz": {"aktiv": False}}   # Ersatz über das Claude-Abo: eigener Test (test_codex_ersatz.py)


def limit(kind, an=True):
    with hostlib.locked_json("limits") as l:
        if an:
            l[kind] = {"since": time.time(), "until": time.time() + 3600, "reset_bekannt": False}
        else:
            l.pop(kind, None)


# Ohne Limit immer Abo – auch mit Schlüssel
key_datei.write_text("sk-test\n")
assert D.backend(cfg, "claude") == "abo" and D.backend(cfg, "codex") == "abo"
assert D.backend(cfg, "ci") == "abo"

# Codex im Limit, Schlüssel da → API; ohne Schlüssel → warten
limit("codex")
assert D.backend(cfg, "codex") == "api" and D.backend(cfg, "claude") == "abo"
assert not D.steht(cfg, "codex")
key_datei.unlink()
assert D.backend(cfg, "codex") is None and "Schlüsseldatei" in D.api_grund(cfg)
key_datei.write_text("sk-test")
assert D.backend(dict(cfg, api_fallback=dict(cfg["api_fallback"], aktiv=False)), "codex") is None

# Tagesbudget aufgebraucht → warten
hostlib.api_kosten_buchen(10.5)
assert D.backend(cfg, "codex") is None and "Tagesbudget" in D.api_grund(cfg)
with hostlib.locked_json("api_kosten") as k:
    k.clear()
assert D.backend(cfg, "codex") == "api"

# API selbst pausiert → warten; API-Pause läuft ohne Testanfrage ab
limit("api")
assert D.backend(cfg, "codex") is None
with hostlib.locked_json("limits") as l:
    l["api"]["until"] = time.time() - 1
D.probe = lambda kind: (_ for _ in ()).throw(AssertionError("keine Probe für api"))
D.check_limits(cfg)
assert "api" not in hostlib.read_json("limits")

# Rückkehr zum Abo: Probe gelingt → Limit weg → wieder Abo
D.probe = lambda kind: (True, "OK")
with hostlib.locked_json("limits") as l:
    l["codex"]["until"] = time.time() - 1
D.check_limits(cfg)
assert D.backend(cfg, "codex") == "abo"

# Modellwahl kostenbewusst
D.plan_type = lambda p, wid: None
assert D.api_wahl(cfg, P, 1, "PLAN") == ("opus", "medium")
assert D.api_wahl(cfg, P, 1, "UMSETZUNG") == ("sonnet", "medium")
D.ado.kommentare = ["Modellplan – umsetzung: opus"]
assert D.api_wahl(cfg, P, 1, "UMSETZUNG") == ("opus", "medium")
D.ado.kommentare = []
D.plan_type = lambda p, wid: "docs"
assert D.api_wahl(cfg, P, 1, "UMSETZUNG") == ("haiku", "low")
D.plan_type = lambda p, wid: "small-fix"
assert D.api_wahl(cfg, P, 1, "UMSETZUNG") == ("sonnet", "low")
assert D.api_wahl(cfg, P, 1, "REVIEW") == ("sonnet", "medium")       # kleine Aufgabe, nicht von Opus entwickelt
D.set_mem(P, 1, last_model="opus")
assert D.api_wahl(cfg, P, 1, "REVIEW") == ("opus", "medium")         # Prüfer mindestens so stark wie Entwickler
D.plan_type = lambda p, wid: None
D.set_mem(P, 2, last_model="sonnet")
assert D.api_wahl(cfg, P, 2, "REVIEW") == ("opus", "medium")
assert D.api_wahl(cfg, P, 2, "NACHARBEIT") == ("sonnet", "medium")
D.ado.tags = ["model:opus"]
assert D.api_wahl(cfg, P, 2, "NACHARBEIT") == ("opus", "medium")
D.ado.tags = []
assert D.api_wahl(cfg, None, None, "LERNEN") == ("haiku", "low")
assert D.api_wahl(cfg, None, None, "PLANCHECK") == ("sonnet", "low")
c2 = {"api_fallback": dict(cfg["api_fallback"], modelle={"REVIEW": "opus/high"})}
assert D.api_wahl(c2, P, 2, "REVIEW") == ("opus", "high")

# Abo-Umgebung enthält nie einen Schlüssel, API-Umgebung genau den aus der Datei
os.environ["ANTHROPIC_API_KEY"] = "sk-geerbt"
assert "ANTHROPIC_API_KEY" not in D.node_env()
assert hostlib.claude_env({"A": "1", "ANTHROPIC_AUTH_TOKEN": "x"}, "sk-test") == {"A": "1", "ANTHROPIC_API_KEY": "sk-test"}

# codex_lauf: im Codex-Limit Claude über API (Prompt per stdin), Kosten gebucht; sonst Codex ohne Schlüssel
aufrufe = []
def run_stub(cmd, cwd, lp, timeout_s, env=None, input_text=None):
    aufrufe.append((cmd, env, input_text))
    Path(lp).parent.mkdir(parents=True, exist_ok=True)
    Path(lp).write_text('{"type":"result","result":"fertig","is_error":false,"total_cost_usd":1.25}\n')
    return 0, None
D.run_logged = run_stub
lp = Path(os.environ["HOME"]) / "logs" / "x.log"
limit("codex")
rc, reason, label = D.codex_lauf(cfg, "LERNEN", ["codex", "exec", "-"], ".", lp, 60, "PROMPT")
cmd, env, stdin = aufrufe[-1]
assert cmd[:2] == ["claude", "-p"] and "haiku" in cmd and env["ANTHROPIC_API_KEY"] == "sk-test"
assert stdin.startswith("PROMPT") and "API-Fallback" in stdin and label == "API·haiku/low"
assert abs(hostlib.api_kosten_heute() - 1.25) < 1e-9
limit("codex", False)
rc, reason, label = D.codex_lauf(cfg, "LERNEN", ["codex", "exec", "-"], ".", lp, 60, "PROMPT")
cmd, env, stdin = aufrufe[-1]
assert cmd[0] == "codex" and "ANTHROPIC_API_KEY" not in env and stdin == "PROMPT"

# Die Reviewer-Kennzeichnung kommt aus derselben Modellwahl wie der API-Aufruf.
limit("codex")
rc, reason, label = D.codex_lauf(c2, "REVIEW", ["codex"], ".", lp, 60, "PROMPT", p=P, wid=2,
                               zusatz=D.API_REVIEW_ZUSATZ)
cmd, env, stdin = aufrufe[-1]
assert "opus" in cmd and "high" in cmd and label == "API·opus/high"
assert "Reviewer-Zeile" in stdin and "Claude-API-Fallback (opus/high)" in stdin
assert D.API_REVIEW_ZUSATZ in stdin

# API streikt (z. B. Guthaben leer) → API-Pause, reason "api_limit"
def run_kaputt(cmd, cwd, lp, timeout_s, env=None, input_text=None):
    Path(lp).write_text('{"type":"result","result":"Credit balance is too low","is_error":true,"total_cost_usd":0}\n')
    return 1, None
D.run_logged = run_kaputt
limit("codex")
rc, reason, _ = D.codex_lauf(cfg, "REVIEW", ["codex"], ".", lp, 60, "P")
assert reason == "api_limit" and hostlib.read_json("limits").get("api")
assert D.backend(cfg, "codex") is None

print("ALLE TESTS OK")

# Tagesbudget: eine Quelle (config.local.json) für Monitor, Telegram /budget und Wizard (25.11.)
import hostlib as _h
_h.budget_setzen(500)
assert _h.json.loads(_h.LOCAL_FILE.read_text())["api_fallback"]["tagesbudget_usd"] == 500
assert _h.api_tagesbudget({"api_fallback": {"tagesbudget_usd": 200}}) == 200.0
try:
    _h.budget_setzen(77)
    raise AssertionError("nur erlaubte Stufen")
except ValueError:
    pass
assert max(_h.BUDGET_STUFEN) == 500
print("BUDGET OK")
