"""Codex-Ersatz: Im Codex-Limit ohne API springt das Claude-Abo mit günstigem Modell ein; Prompt und Label passen."""
import sys, time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import hostlib
hostlib.Ado = lambda: None
import dispatcher as D

D.notify = lambda *a, **k: {}
D.push_recent = lambda *a, **k: None
D.journal = lambda *a, **k: None
MELDUNGEN = []
D.notify = lambda t, *a, **k: MELDUNGEN.append(t) or {}


def limit(kind, an=True):
    with hostlib.locked_json("limits") as l:
        if an:
            l[kind] = {"since": time.time(), "until": time.time() + 3600, "reset_bekannt": False}
        else:
            l.pop(kind, None)


cfg = {}                                    # kein api_fallback konfiguriert (wie lokal)
assert D.backend(cfg, "codex") == "abo"
limit("codex")
assert D.backend(cfg, "codex") == "claude" and not D.steht(cfg, "codex")
assert D.backend({"codex_ersatz": {"aktiv": False}}, "codex") is None
limit("claude")                             # beide im Limit → warten, nie durchwinken
assert D.backend(cfg, "codex") is None and D.steht(cfg, "codex")
limit("claude", False)

# Modellwahl: günstig, übersteuerbar
assert D.ersatz_wahl(cfg, "REVIEW") == ("sonnet", "high")
assert D.ersatz_wahl(cfg, "LERNEN") == ("haiku", "low")
assert D.ersatz_wahl({"codex_ersatz": {"modelle": {"REVIEW": "haiku/high"}}}, "REVIEW") == ("haiku", "high")

# Lauf: Claude statt Codex, ohne API-Key, Hinweis im Prompt
AUFRUFE = []
def run_logged(cmd, cwd, lp, timeout_s, env=None, input_text=None):
    AUFRUFE.append((cmd, env, input_text))
    return 0, None
D.run_logged = run_logged
D.parse_claude_result = lambda lp: (None, "fertig", False)
rc, reason, label = D.codex_lauf(cfg, "REVIEW", ["codex", "exec"], Path("."), Path("x.log"), 60, "PRÜFE", zusatz="ZUSATZ")
cmd, env, prompt = AUFRUFE[-1]
assert cmd[0] == "claude" and cmd[cmd.index("--model") + 1] == "sonnet", cmd
assert "ANTHROPIC_API_KEY" not in env and "ANTHROPIC_AUTH_TOKEN" not in env
assert prompt.startswith("PRÜFE") and "Codex-Ersatz" in prompt and "ZUSATZ" in prompt and "Claude-Ersatz für Codex" in prompt and "jede geänderte Datei ganz" in prompt
assert (rc, reason, label) == (0, None, "Claude·sonnet/high")

# Claude meldet im Ersatzlauf ein Limit → ersatz_limit, Claude-Limit gesetzt
D.parse_claude_result = lambda lp: (None, "Claude usage limit reached", True)
D.run_logged = lambda *a, **k: (1, None)
D.log_tail = lambda lp, n: ""
_, reason, _ = D.codex_lauf(cfg, "REVIEW", ["codex"], Path("."), Path("x.log"), 60, "P")
assert reason == "ersatz_limit" and D.is_limited("claude")
limit("claude", False)

# Meldung beim Codex-Limit nennt den Ersatz
limit("codex", False)
D.limit_hit("codex", "You've hit your usage limit", cfg)
assert "Ersatz" in MELDUNGEN[-1] and "sonnet/high" in MELDUNGEN[-1], MELDUNGEN[-1]
print("ok")
