"""Liest das Board aus Linear (Status-Spalten des Teams je Projekt, Issues je Spalte) – Gegenstück zu ado_board.py,
gleiche Ausgabeform. Läuft als Benutzer agent (dessen Linear-Zugang), Ausgabe als JSON auf stdout."""
import json
import os
import sys
sys.path.insert(0, os.path.expanduser("~/agent-host"))
from hostlib import load_config, tags_of            # noqa: E402
from linear_github import STATUS, LinearGitHub      # noqa: E402

MARKEN = ("blocked", "needs-human", "changes-requested", "expedite")
# Spalten des Flows in Board-Reihenfolge: alles zwischen Backlog und Done (wie die ADO-Spalten ohne New/Closed)
SPALTEN = [(name, ado) for name, typ, _, ado in STATUS if typ in ("unstarted", "started")]

cfg = load_config()
lg = LinearGitHub(projekte=cfg.get("projects", []))
out = {}
for p in cfg.get("projects", []):
    if not p.get("linear_team"):
        continue
    ids = lg.offene_item_ids(p["project"])
    items = lg.items(p["project"], ids) if ids else []
    def eintrag(i):
        f = i["fields"]
        return {"id": i["id"], "kennung": f.get("Linear.Identifier"), "url": f.get("Linear.Url"),
                "titel": (f.get("System.Title") or "")[:100], "typ": f.get("System.WorkItemType"),
                "tags": [t for t in tags_of(i) if t in MARKEN]}
    bekannt = {n.lower() for n, _ in SPALTEN}
    liste = [{"name": name, "limit": 0, "zustand": [ado],
              "items": [eintrag(i) for i in items if (i["fields"].get("Linear.State") or "").lower() == name.lower()]}
             for name, ado in SPALTEN]
    # Status, die das Team zusätzlich hat (z. B. Linears „In Progress“): nur zeigen, wenn dort etwas liegt
    fremd = {}
    for i in items:
        s = i["fields"].get("Linear.State") or ""
        if s.lower() not in bekannt and s.lower() not in ("backlog", "todo", "triage"):
            fremd.setdefault(s, []).append(eintrag(i))
    liste += [{"name": n, "limit": 0, "zustand": [], "items": its} for n, its in fremd.items()]
    out[p["project"]] = liste
print(json.dumps({"board": out, "fuellung": {}, "quelle": "Linear"}, ensure_ascii=False))
