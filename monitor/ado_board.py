"""Liest das Stories-Board aus Azure DevOps (Spalten, Status-Zuordnung, WIP-Limits, Items je Spalte).
Läuft als Benutzer agent (dessen ADO-Zugang), Ausgabe als JSON auf stdout. Aufruf durch den Monitor-Server."""
import json
import os
import sys
import urllib.parse
sys.path.insert(0, os.path.expanduser("~/agent-host"))
from hostlib import Ado, load_config, tags_of   # noqa: E402

ado = Ado()
MARKEN = ("blocked", "needs-human", "changes-requested", "expedite")
out = {}
FUELLUNG = {}
for p in load_config()["projects"]:
    proj, team = p["project"], urllib.parse.quote(p.get("team") or f"{p['project']} Team")
    spalten = ado.req("GET", f"/{proj}/{team}/_apis/work/boards/Stories/columns?api-version=7.1").get("value", [])
    bereiche = ado.req("GET", f"/{proj}/{team}/_apis/work/teamsettings/teamfieldvalues?api-version=7.1").get("values", [])
    bereich = " OR ".join(f"[System.AreaPath] {'UNDER' if b['includeChildren'] else '='} '{b['value']}'" for b in bereiche) or "1=1"
    zustaende = sorted({z for c in spalten for z in (c.get("stateMappings") or {}).values()} - {"New", "Closed", "Removed"})
    ids = ado.wiql(proj, f"""SELECT [System.Id] FROM WorkItems WHERE [System.TeamProject] = '{proj}'
        AND [System.WorkItemType] IN ('User Story','Bug') AND ({bereich})
        AND [System.State] IN ({",".join("'" + z + "'" for z in zustaende)}) ORDER BY [Microsoft.VSTS.Common.StackRank]""") if zustaende else []
    items = ado.items(proj, ids) if ids else []
    liste = []
    for c in spalten:
        if c.get("columnType") in ("incoming", "outgoing"):
            continue                                    # Backlog (New) und Done (Closed) zählen nicht
        zuord = c.get("stateMappings") or {}
        its = [{"id": i["id"], "titel": i["fields"].get("System.Title", "")[:100], "typ": i["fields"]["System.WorkItemType"],
                "tags": [t for t in tags_of(i) if t in MARKEN]}
               for i in items if zuord.get(i["fields"]["System.WorkItemType"]) == i["fields"]["System.State"]]
        liste.append({"name": c["name"], "limit": c.get("itemLimit") or 0, "zustand": sorted(set(zuord.values())), "items": its})
    out[proj] = liste

    # Füllung (25.11.): alle freigegebenen Tickets der laufenden Welle(n) von Ready bis Done – Gesamtfortschritt
    # über den laufenden Agenten. Spalte laut System.BoardColumn (Planned und In Development teilen den State Active).
    wellen = sorted({t for i in items for t in tags_of(i) if t.startswith("welle-")})
    if wellen:
        def in_wellen(i):
            tags = tags_of(i)
            return any(t in wellen for t in tags) and "wellen-gate" not in tags
        je_spalte = {}
        for i in items:
            if in_wellen(i):
                sp = i["fields"].get("System.BoardColumn") or i["fields"]["System.State"]
                je_spalte[sp] = je_spalte.get(sp, 0) + 1
        bedingung = " OR ".join(f"[System.Tags] CONTAINS '{w}'" for w in wellen)
        fertig_ids = ado.wiql(proj, f"""SELECT [System.Id] FROM WorkItems WHERE [System.TeamProject] = '{proj}'
            AND [System.WorkItemType] IN ('User Story','Bug') AND [System.State] = 'Closed' AND ({bedingung})""")
        fertig = [i for i in (ado.items(proj, fertig_ids) if fertig_ids else []) if in_wellen(i)]
        reihenfolge = [c["name"] for c in spalten if c.get("columnType") not in ("incoming", "outgoing")]
        spalten_n = [{"name": n, "n": je_spalte.get(n, 0)} for n in reihenfolge if je_spalte.get(n)]
        spalten_n += [{"name": n, "n": k} for n, k in je_spalte.items() if n not in reihenfolge]
        FUELLUNG[proj] = {"wellen": wellen, "spalten": spalten_n, "done": len(fertig),
                          "gesamt": len(fertig) + sum(je_spalte.values())}
print(json.dumps({"board": out, "fuellung": FUELLUNG}, ensure_ascii=False))
