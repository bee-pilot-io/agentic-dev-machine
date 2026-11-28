"""Hintergrund-Jobs erscheinen im Status (für /status und den VS-Code-Monitor) und belegen keinen Platz."""
import sys
sys.path.insert(0, sys.argv[1])
import hostlib
hostlib.Ado = lambda: None
import dispatcher as D
cfg = {"slots": {"claude": 2, "codex": 1, "ci": 1}}
D.hintergrund_start("_host#prozess", "PROZESS", "2 Signal(e): vorab_blind")
st = hostlib.read_json("status")["running"]
assert st[0]["phase"] == "Prozess-Lernen" and st[0]["project"] == "Agent-Host" and st[0]["art"] == "hintergrund"
review = {"phase": "REVIEW", "project": {"project": "SHOP"}, "wid": 1, "pr": {"pullRequestId": 10885}, "title": "t"}
D.is_limited = lambda k: False
assert D.can_start(cfg, review), "Hintergrund-Job darf keinen Codex-Platz belegen"
D.start_job = None
with D.running_lock:
    D.running["SHOP#1"] = {"job": review, "kind": "codex", "model": "Codex", "log": "", "started": "2026-11-22T18:00:00"}
D.publish_status()
st = hostlib.read_json("status")["running"]
assert any(j["pr"] == 10885 and j["phase"] == "Review" for j in st)
D.hintergrund_ende("_host#prozess")
assert all(j["project"] != "Agent-Host" for j in hostlib.read_json("status")["running"])
print("ALLE TESTS OK")

# Kontingente und Limits landen fertig formatiert im Status
import time
D.usage = lambda: {"codex": {"fenster": {"five_hour": (100, time.time() + 1800), "seven_day": (52, time.time() + 5 * 86400)}, "alter": 60, "plan": "plus"}}
with hostlib.locked_json("limits") as l:
    l["codex"] = {"since": time.time() - 3600, "until": time.time() + 1800, "reset_bekannt": True}
D.kontingente_veroeffentlichen()
s = hostlib.read_json("status")
f = s["kontingente"]["codex"]["fenster"]
assert f["five_hour"][0] == 100 and len(f["five_hour"][2]) == 5 and " " in f["seven_day"][2], f
assert s["limits"]["codex"]["reset_bekannt"] and s["limits"]["codex"]["bis_text"]
print("KONTINGENTE OK")
