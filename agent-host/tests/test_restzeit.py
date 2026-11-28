"""Restzeit laufender Jobs (Countdown in /status und im VS-Code-Monitor):
1. Erfahrung: Median früherer Läufe derselben Phase mit demselben Modell, sonst der Phase; unter 3 Läufen keine Schätzung.
2. Fortschritt des Dev-Agenten: Tempo der erledigten Schritte wird auf die offenen hochgerechnet; ungültige oder alte
   Dateien werden ignoriert.
3. Telegram-Zeile: „noch ca. …“ bzw. „länger als erwartet“.
4. publish_status liefert ende_ts/fortschritt; die Fortschrittsdatei liegt außerhalb des Repos."""
import json
import os
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import hostlib
hostlib.Ado = lambda: None
import dispatcher as D

jd = Path.home() / "agent-host" / "journal"
jd.mkdir(parents=True, exist_ok=True)
jetzt = datetime.now()
with open(jd / f"{jetzt:%Y-%m}.jsonl", "a") as f:
    for i, (phase, modell, s) in enumerate([("REVIEW", "gpt", 100), ("REVIEW", "gpt", 120), ("REVIEW", "gpt", 140),
                                            ("UMSETZUNG", "opus/medium", 1200), ("UMSETZUNG", "sonnet/low", 600),
                                            ("UMSETZUNG", "sonnet/low", 900), ("PLAN", "opus/high", 200),
                                            ("REVIEW", "gpt", 9000)]):
        e = {"zeit": (jetzt - timedelta(minutes=10 + i)).isoformat(), "ereignis": "job_ende", "phase": phase,
             "modell": modell, "dauer_s": s, "fehler": "kaputt" if s == 9000 else None}
        f.write(json.dumps(e) + "\n")

# 1. Erfahrung
assert D.erwartete_dauer("REVIEW", "gpt") == 120                # Fehlerlauf (9000 s) zählt nicht
assert D.erwartete_dauer("UMSETZUNG", "opus/medium") == 900     # nur 1 Opus-Lauf → Median der Phase
assert D.erwartete_dauer("PLAN", "opus/high") is None           # zu wenige Läufe
start = (jetzt - timedelta(seconds=30)).isoformat(timespec="seconds")
r = D.restzeit("REVIEW", "gpt", start)
assert r["quelle"] == "erfahrung" and abs(r["ende_ts"] - (datetime.fromisoformat(start).timestamp() + 120)) <= 1, r

# 2. Fortschritt: Start vor 600 s, Schritt 3 von 5 begann vor 0 s → 2 Schritte in 600 s → 3 offene ≈ 900 s
fd = Path.home() / "fortschritt.json"
start = (jetzt - timedelta(seconds=600)).isoformat(timespec="seconds")
fd.write_text(json.dumps({"schritt": 3, "von": 5, "text": "Tests"}) + "\n")
r = D.restzeit("UMSETZUNG", "opus/medium", start, fd)
assert r["quelle"] == "fortschritt" and r["fortschritt"] == {"schritt": 3, "von": 5, "text": "Tests"}, r
assert abs(r["ende_ts"] - (time.time() + 900)) < 5, r["ende_ts"] - time.time()
# Schritt 1: noch kein Tempo → Erfahrung, Schritt wird trotzdem angezeigt
fd.write_text('{"schritt": 1, "von": 4}')
r = D.restzeit("UMSETZUNG", "opus/medium", start, fd)
assert r["quelle"] == "erfahrung" and r["fortschritt"]["schritt"] == 1
# ungültig oder aus einem früheren Lauf → ignoriert
for kaputt in ('{"schritt": 5, "von": 3}', "kein json", '{"von": 3}'):
    fd.write_text(kaputt)
    assert "fortschritt" not in D.restzeit("UMSETZUNG", "opus/medium", start, fd)
fd.write_text('{"schritt": 2, "von": 3}')
alt = time.time() - 3600
os.utime(fd, (alt, alt))
assert "fortschritt" not in D.restzeit("UMSETZUNG", "opus/medium", start, fd)
assert "fortschritt" not in D.restzeit("UMSETZUNG", "opus/medium", start, Path.home() / "fehlt.json")

# 3. Telegram-Zeile
import bot
t0 = 1_000_000
assert bot.restzeit_zeile({"ende_ts": t0 + 260}, t0) == "noch ca. 4 Min. 20 Sek."
assert bot.restzeit_zeile({"ende_ts": t0 - 725}, t0) == "länger als erwartet (+12 Min.)"
assert bot.restzeit_zeile({"ende_ts": t0 + 5400, "fortschritt": {"schritt": 2, "von": 6, "text": "API"}}, t0) == \
    "Schritt 2/6: API · noch ca. 1 Std. 30 Min."
assert bot.restzeit_zeile({}) == ""

# 4. publish_status
job = {"phase": "REVIEW", "project": {"project": "SHOP"}, "wid": 9, "title": "T", "pr": {"pullRequestId": 3}}
with D.running_lock:
    D.running[D.run_key(job)] = {"job": job, "kind": "codex", "model": "gpt", "log": "",
                                 "started": (jetzt - timedelta(seconds=30)).isoformat(timespec="seconds")}
D.publish_status()
lauf = hostlib.read_json("status")["running"][0]
assert lauf["quelle"] == "erfahrung" and lauf["ende_ts"] and "_phase" not in lauf, lauf
assert D.fortschritt_datei(job).parent == Path.home() / "agent-host" / "state" / "fortschritt"
assert "{datei}" not in D.FORTSCHRITT_HINWEIS.format(datei="/x.json")
print("ALLE TESTS OK")
