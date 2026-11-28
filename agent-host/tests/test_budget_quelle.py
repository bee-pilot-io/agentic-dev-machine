"""Budget-Quelle (25.11.): 1. Abo, 2. Extra-Credits, 3. API-Key – Anzeige, Wechsel-Meldung, Stillstand."""
import os, sys, time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import hostlib
hostlib.Ado = lambda: None
import dispatcher as D

meldungen, journal = [], []
D.notify = lambda t, *a, **k: meldungen.append(t) or {}
D.push_recent = lambda *a, **k: None
D.journal = lambda ereignis, **k: journal.append((ereignis, k))

key_datei = Path(os.environ["HOME"]) / "api.key"
key_datei.write_text("sk-test\n")
cfg = {"api_fallback": {"aktiv": True, "key_datei": str(key_datei), "tagesbudget_usd": 10}}


def limit(kind, an=True):
    with hostlib.locked_json("limits") as l:
        if an:
            l[kind] = {"since": time.time(), "until": time.time() + 3600, "reset_bekannt": False}
        else:
            l.pop(kind, None)


def u(status="allowed", in_verwendung=False, grund=None):
    return {"claude": {"fenster": {}, "alter": 0, "extra": {"status": status, "grund": grund, "in_verwendung": in_verwendung}}}


# usage() liest die Extra-Credits aus dem rate_limit_event
log = hostlib.LOG_DIR / "2026-11-25" / "x.log"
log.parent.mkdir(parents=True, exist_ok=True)
log.write_text('{"type":"rate_limit_event","rate_limit_info":{"status":"rejected","rateLimitType":"five_hour",'
               '"overageStatus":"allowed","isUsingOverage":true,"overageInUse":true,"unifiedWindows":'
               '{"five_hour":{"utilization":1,"status":"rejected"}}}}\n')
ex = hostlib.usage()["claude"]["extra"]
assert ex["status"] == "allowed" and ex["in_verwendung"], ex

# Stufen
assert D.budget_quelle(cfg, u())["stufe"] == "abo"
assert D.budget_quelle(cfg, u(in_verwendung=True))["stufe"] == "extra"
limit("claude")
q = D.budget_quelle(cfg, u("rejected", grund="out_of_credits"))
assert q["stufe"] == "api" and q["extra"] == "aufgebraucht", q
hostlib.api_kosten_buchen(11)
q = D.budget_quelle(cfg, u("rejected", grund="out_of_credits"))
assert q["stufe"] == "stillstand" and "Tagesbudget" in q["grund"] and "aufgebraucht" in q["grund"], q

# Wechsel: erster Aufruf merkt nur, danach je Wechsel genau eine Meldung
D.budget_wechsel_melden({"stufe": "abo", "name": "Abo", "text": ""})
assert not meldungen
D.budget_wechsel_melden(D.budget_quelle(cfg, u()) | {"stufe": "extra", "name": "Extra-Credits"})
assert len(meldungen) == 1 and "Extra-Credits" in meldungen[0]
D.budget_wechsel_melden(q)
D.budget_wechsel_melden(q)
assert len(meldungen) == 2 and "Stillstand" in meldungen[1]
assert [j[1]["nach"] for j in journal if j[0] == "budget_quelle"] == ["extra", "stillstand"]

# Limit-Erkennung: Extra-Credits in Verwendung sind kein Limit, eine echte Ablehnung schon
mit_extra = log.read_text() + "\nfertig"
assert not D.LIMIT_RE.search(D.limit_text(mit_extra))
ohne = mit_extra.replace('"isUsingOverage":true,"overageInUse":true', '"isUsingOverage":false')
assert D.LIMIT_RE.search(D.limit_text(ohne))
assert D.LIMIT_RE.search(D.limit_text("You're out of extra usage · resets 5pm"))
print("ok")
