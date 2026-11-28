"""Scheitert die Abfrage wiederholt: einmal Telegram-Alarm, Journal, Prozess-Signal; Entwarnung, wenn sie wieder läuft."""
import sys
from datetime import datetime, timedelta
sys.path.insert(0, sys.argv[1])
import hostlib
hostlib.Ado = lambda: None
import dispatcher as D, prozess
gesendet = []
D.notify = lambda text, buttons=None, projekt=None: gesendet.append(text) or {}
with hostlib.locked_json("prozess") as st:
    st["cursor"] = (datetime.now() - timedelta(minutes=1)).isoformat()
for _ in range(4):
    try:
        {}["state"]
    except KeyError as e:
        D.abfrage_fehler(e, 'Traceback\n  File "dispatcher.py", line 416, in collect\nKeyError')
assert len(gesendet) == 1 and "Dispatcher steht" in gesendet[0], gesendet
prozess.signale(D, {"projects": []})
sig = [v for v in hostlib.read_json("prozess")["signale"].values() if v["art"] == "dispatcher_steht"]
assert len(sig) == 1 and "line 416" in sig[0]["beleg"], sig
D.abfrage_ok(); D.abfrage_ok()
assert sum(1 for g in gesendet if "läuft wieder" in g) == 1
# Ein Fehler von vor einem Neustart (nur im Status, nicht im Speicher) wird bei der nächsten guten Abfrage gelöscht
D.status_update(last_error="20:55 'state'")
D.abfrage_ok()
assert not hostlib.read_json("status").get("last_error")
print("ALLE TESTS OK")
