#!/usr/bin/env python3
"""
Richtet ein Azure-DevOps-Projekt fuer agentische Entwicklung ein (idempotent) – Teil des Einrichtungsassistenten.

  python3 ado_projekt.py --projekt NAME [--org ORG] [--team TEAM] [--bereich PFAD] [--repo REPO] [--neu] [--dry-run]
                         [--pat-datei ~/.config/ado/pat] [--json ergebnis.json]

  --neu      Projekt anlegen, falls es fehlt (Prozess "Agile Agentic", Git)
  --json     Ergebnis (Projekt-ID, Repo-ID, Team, Sammel-Ticket) fuer den Assistenten

PAT (Mensch mit Admin-Rechten): Work Items, Project and Team, Process, Code (jeweils Read, write & manage),
Graph/Identity (Read & manage) fuer die Team-Mitgliedschaft des Agent-Kontos.

Schritte: Prozess/Felder/States, Projekt auf "Agile Agentic", Team/Board/Swimlanes/Kartenregeln/Queries/Vorlagen,
Produkt-Repo, Branch Policies (bee-agent/ci + bee-agent/review, Work Items, Kommentare, Squash), Agent-Konto im Team,
Sammel-Ticket "Erkenntnisse der Agenten pflegen".
"""
import argparse, base64, json, os, sys, time, urllib.request, urllib.error, urllib.parse

ap = argparse.ArgumentParser()
ap.add_argument("--projekt", required=True)
ap.add_argument("--org", required=True)
ap.add_argument("--team")
ap.add_argument("--bereich", help="Bereich (Area Path) des Teams, z. B. 'Projekt\\Website Team' – für mehrere Teams "
                                  "(je ein Board) in einem ADO-Projekt; wird samt Team angelegt, falls er fehlt")
ap.add_argument("--repo")
ap.add_argument("--neu", action="store_true")
ap.add_argument("--dry-run", action="store_true")
ap.add_argument("--pat-datei", default=os.path.expanduser("~/.config/ado/pat"))
ap.add_argument("--agent-konto", help="E-Mail des Agent-Kontos (Standard: agent_konto.email aus der Rechner-Konfiguration)")
ap.add_argument("--json")
ARGS = ap.parse_args()
if not ARGS.agent_konto:
    # Agent-Konto aus der Rechner-Konfiguration (updater.env → RECHNER_DIR/host.yaml)
    try:
        import yaml
        _env = dict(l.split("=", 1) for l in open(os.path.expanduser("~/.config/agent-host/updater.env")).read().split()
                    if "=" in l)
        _host = os.path.join(os.path.expanduser(_env.get("RECHNER_DIR", "~/.config/agent-host/rechner")), "host.yaml")
        ARGS.agent_konto = ((yaml.safe_load(open(_host)) or {}).get("agent_konto") or {}).get("email")
    except Exception:
        ARGS.agent_konto = None
ORG = ARGS.org
PROJECT = ARGS.projekt
TEAM = ARGS.team or f"{PROJECT} Team"
PRODUCT_REPO = ARGS.repo or PROJECT
PROCESS_NAME = "Agile Agentic"
AGILE_TYPE_ID = "adcc42ab-9882-485e-a3ed-7678f01f66bc"
BASE = f"https://dev.azure.com/{ORG}"
DRY = ARGS.dry_run
ERGEBNIS = {"org": ORG, "projekt": PROJECT, "team": TEAM, "repo": PRODUCT_REPO}
HERE = os.path.dirname(os.path.abspath(__file__))

q = urllib.parse.quote
P, T = q(PROJECT), q(TEAM)


def load_pat():
    pat = os.environ.get("ADO_PAT")
    f = ARGS.pat_datei
    if not pat and os.path.exists(f):
        pat = open(f).read().strip()
    if not pat:
        sys.exit("FEHLER: Kein PAT gefunden (.ado_pat oder ADO_PAT).")
    return pat


def auth_header():
    # ADO_AUTH_B64: bereits base64-kodiertes "user:pat" (Format des @azure-devops/mcp-Servers)
    b64 = os.environ.get("ADO_AUTH_B64")
    if b64:
        return "Basic " + b64.strip()
    return "Basic " + base64.b64encode((":" + load_pat()).encode()).decode()


AUTH = auth_header()


class ApiError(Exception):
    def __init__(self, code, body):
        super().__init__(f"HTTP {code}: {body[:400]}")
        self.code, self.body = code, body


def api(method, url, body=None, ctype="application/json", headers=None, ret_headers=False):
    if DRY and method != "GET":
        print(f"   [dry-run] {method} {url}")
        return {}
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Authorization", AUTH)
    req.add_header("Accept", "application/json")
    if data is not None:
        req.add_header("Content-Type", ctype)
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            raw = r.read().decode()
            res = json.loads(raw) if raw else {}
            return (res, dict(r.headers)) if ret_headers else res
    except urllib.error.HTTPError as e:
        raise ApiError(e.code, e.read().decode(errors="replace"))


def step(title):
    print(f"\n== {title}")


WARNINGS, TODO = [], []


def soft(fn, label):
    try:
        fn()
    except ApiError as e:
        print(f"   WARNUNG ({label}): {e}")
        WARNINGS.append(f"{label}: {e}")


# ================================================================ 1. Prozess
step("Projekt lesen")


def ensure_process():
    procs = api("GET", f"{BASE}/_apis/work/processes?api-version=7.1")["value"]
    pr = next((x for x in procs if x["name"] == PROCESS_NAME), None)
    if not pr and not DRY:
        pr = api("POST", f"{BASE}/_apis/work/processes?api-version=7.1", {
            "name": PROCESS_NAME, "parentProcessTypeId": AGILE_TYPE_ID,
            "description": "Agile-Prozess fuer agentische Entwicklung (Dev-Agent, Review-Agent, Mensch gibt frei)"})
    return pr


try:
    proj = api("GET", f"{BASE}/_apis/projects/{P}?includeCapabilities=true&api-version=7.1")
except ApiError as e:
    if not ARGS.neu:
        sys.exit(f"FEHLER: Projekt nicht lesbar ({e}). Neu anlegen mit --neu.")
    if DRY:
        sys.exit("Trockenlauf: Projekt existiert nicht und wuerde mit --neu angelegt.")
    pr = ensure_process()
    op = api("POST", f"{BASE}/_apis/projects?api-version=7.1", {
        "name": PROJECT, "description": "Agentische Entwicklung (eingerichtet vom Einrichtungsassistenten)",
        "visibility": "private", "capabilities": {"versioncontrol": {"sourceControlType": "Git"},
                                                  "processTemplate": {"templateTypeId": pr["typeId"]}}})
    for _ in range(60):
        st = api("GET", op["url"])
        if st.get("status") in ("succeeded", "failed", "cancelled"):
            break
        time.sleep(3)
    print(f"   Projekt angelegt ({st.get('status')})")
    proj = api("GET", f"{BASE}/_apis/projects/{P}?includeCapabilities=true&api-version=7.1")
PID = proj["id"]
cur_tpl = proj["capabilities"]["processTemplate"]
print(f"   Projekt {PROJECT} ({PID}), Prozess: {cur_tpl.get('templateName')}")

step(f"Vererbten Prozess '{PROCESS_NAME}' sicherstellen")
procs = api("GET", f"{BASE}/_apis/work/processes?api-version=7.1")["value"]
proc = next((p for p in procs if p["name"] == PROCESS_NAME), None)
if not proc:
    proc = api("POST", f"{BASE}/_apis/work/processes?api-version=7.1", {
        "name": PROCESS_NAME, "parentProcessTypeId": AGILE_TYPE_ID,
        "description": "Agile-Prozess fuer agentische Entwicklung (Dev-Agent, Review-Agent, Mensch gibt frei)"})
    print("   angelegt")
else:
    print("   vorhanden")
PROC_ID = proc.get("typeId", "DRY")
PURL = f"{BASE}/_apis/work/processes/{PROC_ID}"

step("Work-Item-Typen (User Story, Bug, Task)")
BASE_WITS = {"User Story": "Microsoft.VSTS.WorkItemTypes.UserStory",
             "Bug": "Microsoft.VSTS.WorkItemTypes.Bug",
             "Task": "Microsoft.VSTS.WorkItemTypes.Task"}
wit_ref = {}
if not DRY:
    wits = api("GET", f"{PURL}/workitemtypes?api-version=7.1")["value"]
    for name, sysref in BASE_WITS.items():
        w = next((x for x in wits if x["name"] == name), None)
        if w and w.get("customization") in ("inherited", "custom"):
            wit_ref[name] = w["referenceName"]
            print(f"   {name}: vorhanden")
        else:
            nw = api("POST", f"{PURL}/workitemtypes?api-version=7.1", {
                "inheritsFrom": sysref, "name": name, "color": (w or {}).get("color"),
                "icon": (w or {}).get("icon"), "isDisabled": False})
            wit_ref[name] = nw["referenceName"]
            print(f"   {name}: abgeleitet")

step("Felder Custom.Agent / Custom.AutonomyLevel")
AUTONOMY = ["Autonomous", "Agent + Review", "Human Only"]


def ensure_field(ref, body_fn):
    try:
        api("GET", f"{BASE}/_apis/wit/fields/{ref}?api-version=7.1")
        print(f"   {ref} vorhanden")
    except ApiError as e:
        if e.code != 404:
            raise
        api("POST", f"{BASE}/_apis/wit/fields?api-version=7.1", body_fn())
        print(f"   {ref} angelegt")


def autonomy_body():
    lists = api("GET", f"{BASE}/_apis/work/processes/lists?api-version=7.1")["value"]
    pl = next((l for l in lists if l["name"] == "AutonomyLevel"), None) or api(
        "POST", f"{BASE}/_apis/work/processes/lists?api-version=7.1",
        {"name": "AutonomyLevel", "type": "String", "isSuggested": False, "items": AUTONOMY})
    return {"name": "Autonomy Level", "referenceName": "Custom.AutonomyLevel", "type": "string",
            "usage": "workItem", "description": "Wie selbststaendig darf ein Agent das Item umsetzen?",
            "isPicklist": True, "picklistId": pl.get("id"), "isQueryable": True, "canSortBy": True}


ensure_field("Custom.Agent", lambda: {
    "name": "Agent", "referenceName": "Custom.Agent", "type": "string", "usage": "workItem",
    "description": "Agent/Session, die das Item bearbeitet", "isQueryable": True, "canSortBy": True})
ensure_field("Custom.AutonomyLevel", autonomy_body)

FIELDS = [("Custom.Agent", "Agent", None), ("Custom.AutonomyLevel", "Autonomy Level", "Autonomous")]
if not DRY:
    for wname, ref in wit_ref.items():
        have = {f["referenceName"] for f in api("GET", f"{PURL}/workItemTypes/{ref}/fields?api-version=7.1")["value"]}
        for fref, _, default in FIELDS:
            if fref not in have:
                body = {"referenceName": fref, "required": False}
                if default:
                    body["defaultValue"] = default
                api("POST", f"{PURL}/workItemTypes/{ref}/fields?api-version=7.1", body)
                print(f"   {wname}: {fref} hinzugefuegt")

        def layout(ref=ref, wname=wname):
            lay = api("GET", f"{PURL}/workItemTypes/{ref}/layout?api-version=7.1")
            page = lay["pages"][0]
            if any(g.get("label") == "Agent" for s in page["sections"] for g in s.get("groups", [])):
                return
            sec = page["sections"][1] if len(page["sections"]) > 1 else page["sections"][0]
            g = api("POST", f"{PURL}/workItemTypes/{ref}/layout/pages/{page['id']}/sections/{sec['id']}/groups?api-version=7.1",
                    {"label": "Agent", "visible": True})
            for fref, label, _ in FIELDS:
                api("POST", f"{PURL}/workItemTypes/{ref}/layout/groups/{g['id']}/controls?api-version=7.1",
                    {"id": fref, "label": label, "visible": True})
            print(f"   {wname}: Formular-Gruppe 'Agent' angelegt")
        soft(layout, f"Layout {wname}")

step("Zustaende (Ready for Agent, Planning, In Review; Resolved ausgeblendet)")
NEW_STATES = [("Ready for Agent", "Proposed", "0098C7", 2),
              ("Planning", "InProgress", "F2CB1D", 3),
              ("In Review", "InProgress", "8B5CF6", 5)]
if not DRY:
    for wname in ("User Story", "Bug"):
        ref = wit_ref[wname]
        states = api("GET", f"{PURL}/workItemTypes/{ref}/states?api-version=7.1")["value"]
        names = {s["name"] for s in states}
        for sname, cat, color, order in NEW_STATES:
            if sname not in names:
                api("POST", f"{PURL}/workItemTypes/{ref}/states?api-version=7.1",
                    {"name": sname, "stateCategory": cat, "color": color, "order": order})
                print(f"   {wname}: {sname} angelegt")
        res = next((s for s in states if s["name"] == "Resolved"), None)
        if res and not res.get("hidden"):
            soft(lambda ref=ref, res=res: api("PUT", f"{PURL}/workItemTypes/{ref}/states/{res['id']}?api-version=7.1",
                                              {"hidden": True}), f"{wname}: Resolved ausblenden")
            print(f"   {wname}: Resolved ausgeblendet")
        print(f"   {wname}: " + ", ".join(s["name"] + (" (hidden)" if s.get("hidden") else "")
                                         for s in api("GET", f"{PURL}/workItemTypes/{ref}/states?api-version=7.1")["value"]))

step("Projekt auf 'Agile Agentic' umstellen")
if cur_tpl.get("templateTypeId") == PROC_ID or cur_tpl.get("templateName") == PROCESS_NAME:
    print("   bereits umgestellt")
elif not DRY:
    try:
        api("PATCH", f"{BASE}/_apis/projects/{PID}/properties?api-version=7.1-preview.1",
            [{"op": "add", "path": "/System.CurrentProcessTemplateId", "value": PROC_ID},
             {"op": "add", "path": "/System.ProcessTemplateType", "value": PROC_ID}],
            ctype="application/json-patch+json")
    except ApiError as e:
        print(f"   PATCH fehlgeschlagen: {e}")
    ok = False
    for _ in range(10):
        time.sleep(3)
        p2 = api("GET", f"{BASE}/_apis/projects/{P}?includeCapabilities=true&api-version=7.1")
        if p2["capabilities"]["processTemplate"].get("templateName") == PROCESS_NAME:
            ok = True
            break
    if not ok:
        print("\n!! Prozesswechsel per API nicht moeglich. Bitte einmalig manuell:")
        print(f"   https://dev.azure.com/{ORG}/_settings/process -> Agile -> Projects -> '{PROJECT}' (...)")
        print(f"   -> Change process -> '{PROCESS_NAME}'. Danach Script erneut starten.")
        sys.exit(2)
    print("   umgestellt")

# ================================================================ 2. Team & Board
if ARGS.team and ARGS.team != f"{PROJECT} Team":
    step(f"Team '{TEAM}' (weiteres Team im Projekt)")
    try:
        api("GET", f"{BASE}/_apis/projects/{P}/teams/{T}?api-version=7.1")
        print("   vorhanden")
    except ApiError:
        soft(lambda: (api("POST", f"{BASE}/_apis/projects/{P}/teams?api-version=7.1",
                          {"name": TEAM, "description": "Agentische Entwicklung (Einrichtungsassistent)"}),
                      print("   angelegt")), "Team anlegen")
if ARGS.bereich:
    step(f"Bereich '{ARGS.bereich}' für das Team")
    teile = [x for x in ARGS.bereich.replace("/", "\\").split("\\") if x]
    if teile and teile[0] == PROJECT:
        teile = teile[1:]
    pfad = ""
    for name in teile:                                   # fehlende Ebenen der Reihe nach anlegen
        try:
            api("GET", f"{BASE}/{P}/_apis/wit/classificationnodes/Areas/{q(pfad + name)}?api-version=7.1")
        except ApiError:
            soft(lambda: api("POST", f"{BASE}/{P}/_apis/wit/classificationnodes/Areas/{q(pfad.rstrip('/'))}?api-version=7.1"
                             if pfad else f"{BASE}/{P}/_apis/wit/classificationnodes/Areas?api-version=7.1",
                             {"name": name}), f"Bereich {name}")
        pfad += name + "/"
    voll = PROJECT + ("\\" + "\\".join(teile) if teile else "")
    soft(lambda: (api("PATCH", f"{BASE}/{P}/{T}/_apis/work/teamsettings/teamfieldvalues?api-version=7.1",
                      {"defaultValue": voll, "values": [{"value": voll, "includeChildren": True}]}),
                  print(f"   Team-Bereich: {voll}")), "Team-Bereich")
    ERGEBNIS["bereich"] = voll
TBASE = f"{BASE}/{P}/{T}/_apis/work"
step("Team-Einstellungen")
soft(lambda: api("PATCH", f"{TBASE}/teamsettings?api-version=7.1", {
    "bugsBehavior": "asRequirements",
    "backlogVisibilities": {"Microsoft.EpicCategory": True, "Microsoft.FeatureCategory": True,
                            "Microsoft.RequirementCategory": True},
    "workingDays": ["monday", "tuesday", "wednesday", "thursday", "friday"]}), "Team-Settings")

step("Board 'Stories': Spalten")
boards = api("GET", f"{TBASE}/boards?api-version=7.1")["value"]
board = next((b for b in boards if b["name"] in ("Stories", "User Stories")), boards[0] if boards else None)
BOARD = q(board["name"]) if board else "Stories"
cols = api("GET", f"{TBASE}/boards/{BOARD}/columns?api-version=7.1")["value"]
board_wits = sorted({w for c in cols for w in c.get("stateMappings", {})} | {"User Story", "Bug"})
# Nach einem Prozesswechsel stehen in alten Spalten oft Typen, die nicht mehr zum Backlog gehören (z. B. „Issue“);
# ADO lehnt Spalten und Kartenfelder dann ab. Nur Typen aus Anforderungs- und Bug-Kategorie behalten.
try:
    _kat = api("GET", f"{BASE}/{P}/_apis/wit/workitemtypecategories?api-version=7.1")["value"]
    _erlaubt = {w["name"] for c in _kat if c["referenceName"] in ("Microsoft.RequirementCategory", "Microsoft.BugCategory")
                for w in c["workItemTypes"]}
    board_wits = sorted(w for w in board_wits if w in _erlaubt) or board_wits
except Exception as e:
    print(f"   Kategorien nicht lesbar ({e}) – Typen unverändert")
inc = next((c for c in cols if c["columnType"] == "incoming"), {})
out = next((c for c in cols if c["columnType"] == "outgoing"), {})


def m(state):
    return {w: state for w in board_wits}


DESC = {  # bewährte Standardwerte
    "Ready for Agent": "Mensch hat freigegeben (Definition of Ready). Reihenfolge = Backlog-Rang. Regeln: Repo agentic-flow.",
    "Planning": "Dev-Agent analysiert und schreibt den Entwicklungsplan. Fragen werden JETZT gestellt (Tag needs-human).",
    "In Development": "Dev-Agent setzt den Plan ohne Rückfragen um. Done = Selbstprüfung ok, PR mit Auto-Complete erstellt.",
    "In Review": "Review-Agent prüft: technische Härte, Security, Infrastruktur, DDD. Bestanden = Approve + Auto-Merge.",
}
new_cols = [
    {"id": inc.get("id"), "name": "Backlog", "columnType": "incoming", "itemLimit": 0, "stateMappings": m("New")},
    {"name": "Ready for Agent", "columnType": "inProgress", "itemLimit": 0, "isSplit": False,
     "description": DESC["Ready for Agent"], "stateMappings": m("Ready for Agent")},
    {"name": "Planning", "columnType": "inProgress", "itemLimit": 3, "isSplit": False,
     "description": DESC["Planning"], "stateMappings": m("Planning")},
    {"name": "In Development", "columnType": "inProgress", "itemLimit": 1, "isSplit": False,
     "description": DESC["In Development"], "stateMappings": m("Active")},
    {"name": "In Review", "columnType": "inProgress", "itemLimit": 3, "isSplit": False,
     "description": DESC["In Review"], "stateMappings": m("In Review")},
    {"id": out.get("id"), "name": "Done", "columnType": "outgoing", "itemLimit": 0, "stateMappings": m("Closed")},
]
for c in new_cols:
    if c.get("id") is None:
        c.pop("id", None)
soft(lambda: (api("PUT", f"{TBASE}/boards/{BOARD}/columns?api-version=7.1", new_cols), print("   Spalten gesetzt")),
     "Board-Spalten")

step("Swimlanes")


def rows():
    cur = api("GET", f"{TBASE}/boards/{BOARD}/rows?api-version=7.1")["value"]
    default = next((r for r in cur if not r.get("name")), {"id": "00000000-0000-0000-0000-000000000000"})
    api("PUT", f"{TBASE}/boards/{BOARD}/rows?api-version=7.1",
        [{"name": "Expedite"}, {"id": default["id"], "name": None}, {"name": "Needs Human"}])
    print("   Expedite / Standard / Needs Human")


soft(rows, "Swimlanes")

step("Kartenregeln (Farben + Tag-Styles)")


def rule(name, tag, bg):
    return {"name": name, "isEnabled": "true", "filter": f"[System.Tags] contains '{tag}'",
            "clauses": [{"fieldName": "System.Tags", "index": 1, "logicalOperator": "",
                         "operator": "CONTAINS", "value": tag}],
            "settings": {"background-color": bg, "title-color": "#000000"}}


def tagstyle(tag, bg, fg="#FFFFFF"):
    return {"name": tag, "isEnabled": "true", "settings": {"background-color": bg, "color": fg}}


soft(lambda: (api("PATCH", f"{TBASE}/boards/{BOARD}/cardrulesettings?api-version=7.1", {"rules": {
    "fill": [rule("Blocked", "blocked", "#F4CCCC"), rule("Needs Human", "needs-human", "#FCE8B2"),
             rule("Changes requested", "changes-requested", "#E1D5F5"), rule("Expedite", "expedite", "#D9EAD3")],
    "tagStyle": [tagstyle("blocked", "#CC293D"), tagstyle("needs-human", "#E69138"),
                 tagstyle("changes-requested", "#8B5CF6"), tagstyle("expedite", "#339947"),
                 tagstyle("agentic", "#5688E0"), tagstyle("review-round-2", "#A0A0A0"),
                 tagstyle("review-round-3", "#606060")],
}}), print("   gesetzt")), "Kartenregeln")

step("Kartenfelder (wie Referenz)")
CARD = [{"fieldIdentifier": "System.Id"}, {"fieldIdentifier": "System.Title"},
        {"fieldIdentifier": "System.AssignedTo", "displayFormat": "AvatarAndFullName"},
        {"fieldIdentifier": "System.Tags"}, {"fieldIdentifier": "System.State"},
        {"fieldIdentifier": "Microsoft.VSTS.Scheduling.StoryPoints"},
        {"fieldIdentifier": "Custom.Agent"}, {"fieldIdentifier": "Custom.AutonomyLevel"}]


def cardfields():
    api("PUT", f"{TBASE}/boards/{BOARD}/cardsettings?api-version=7.1",
        {"cards": {w: CARD for w in board_wits}})
    print("   gesetzt")


soft(cardfields, "Kartenfelder")

step("Shared Queries / Agentic")
QBASE = f"{BASE}/{P}/_apis/wit/queries"
COLS = "[System.Id],[System.WorkItemType],[System.Title],[System.State],[Custom.Agent],[Custom.AutonomyLevel],[System.Tags]"
W = f"SELECT {COLS} FROM WorkItems WHERE [System.TeamProject] = @project"
TYPES = "[System.WorkItemType] IN ('User Story','Bug')"
QUERIES = {
    "01 Agent Queue (Ready)": f"{W} AND {TYPES} AND [System.State] = 'Ready for Agent' AND NOT [System.Tags] CONTAINS 'blocked' AND [Custom.AutonomyLevel] <> 'Human Only' ORDER BY [Microsoft.VSTS.Common.StackRank] ASC",
    "02 In Development": f"{W} AND {TYPES} AND [System.State] = 'Active' ORDER BY [System.ChangedDate] ASC",
    "03 In Review": f"{W} AND {TYPES} AND [System.State] = 'In Review' ORDER BY [System.ChangedDate] ASC",
    "04 Planning": f"{W} AND {TYPES} AND [System.State] = 'Planning' ORDER BY [System.ChangedDate] ASC",
    "05 Needs Human - Blocked": f"{W} AND ([System.Tags] CONTAINS 'needs-human' OR [System.Tags] CONTAINS 'blocked') AND [System.State] <> 'Closed' AND [System.State] <> 'Removed' ORDER BY [System.ChangedDate] ASC",
    "06 Refinement (New)": f"{W} AND {TYPES} AND [System.State] = 'New' ORDER BY [Microsoft.VSTS.Common.StackRank] ASC",
    "07 Hierarchie Epic-Feature-Story": "SELECT [System.Id],[System.WorkItemType],[System.Title],[System.State],[Custom.Agent] FROM WorkItemLinks WHERE ([Source].[System.TeamProject] = @project AND [Source].[System.WorkItemType] = 'Epic') AND ([System.Links.LinkType] = 'System.LinkTypes.Hierarchy-Forward') AND ([Target].[System.State] <> 'Removed') MODE (Recursive)",
    "08 Nacharbeit (changes-requested)": f"{W} AND [System.State] = 'Active' AND [System.Tags] CONTAINS 'changes-requested' ORDER BY [System.ChangedDate] ASC",
}


def queries():
    try:
        folder = api("GET", f"{QBASE}/{q('Shared Queries/Agentic')}?$depth=1&api-version=7.1")
        existing = {c["name"] for c in folder.get("children", [])}
    except ApiError as e:
        if e.code != 404:
            raise
        api("POST", f"{QBASE}/{q('Shared Queries')}?api-version=7.1", {"name": "Agentic", "isFolder": True})
        existing = set()
    for name, wiql in QUERIES.items():
        if name not in existing:
            api("POST", f"{QBASE}/{q('Shared Queries/Agentic')}?api-version=7.1", {"name": name, "wiql": wiql})
            print(f"   {name}")


soft(queries, "Queries")

step("Work-Item-Vorlagen")
# bewährte Standardwerte
STORY_DESC = ("<h2>Ziel</h2><p>Was soll erreicht werden und warum?</p><h2>Kontext</h2><p>Relevante Dateien, Module, Links, Entscheidungen.</p>"
              "<h2>Scope</h2><ul><li>In Scope: ...</li><li>Out of Scope: ...</li></ul>"
              "<h2>Technische Hinweise fuer den Agenten</h2><p>Konventionen, Constraints, zu nutzende Libraries.</p>")
STORY_AC = "<ul><li>[ ] Given ... When ... Then ...</li><li>[ ] Tests vorhanden und gruen</li><li>[ ] Keine Lint-/Type-Fehler</li></ul>"
BUG_AC = "<ul><li>[ ] Fehler ist behoben (Repro-Schritte fuehren zum erwarteten Ergebnis)</li><li>[ ] Regressionstest vorhanden und gruen</li></ul>"
BUG_REPRO = "<h2>Schritte</h2><ol><li>...</li></ol><h2>Erwartet</h2><p>...</p><h2>Tatsaechlich</h2><p>...</p><h2>Logs / Screenshots</h2><p>...</p>"
TEMPLATES = [
    ("Agentic Epic", "Epic", {"System.Description": "<h2>Vision / Ziel</h2><p>...</p><h2>Features (geplant)</h2><ul><li>...</li></ul>",
                              "System.Tags": "agentic"}),
    ("Agentic Feature", "Feature", {"System.Description": "<h2>Nutzen</h2><p>...</p><h2>Abgrenzung</h2><p>...</p><h2>Erfolgskriterien</h2><ul><li>...</li></ul>",
                                    "System.Tags": "agentic"}),
    ("Agentic User Story", "User Story", {"System.Description": STORY_DESC, "Microsoft.VSTS.Common.AcceptanceCriteria": STORY_AC,
                                          "Custom.AutonomyLevel": "Autonomous", "System.Tags": "agentic"}),
    ("Agentic Bug", "Bug", {"Microsoft.VSTS.TCM.ReproSteps": BUG_REPRO, "Microsoft.VSTS.Common.AcceptanceCriteria": BUG_AC,
                            "Custom.AutonomyLevel": "Autonomous", "System.Tags": "agentic"}),
    ("Agentic Task", "Task", {"System.Description": "<p>Konkreter Arbeitsschritt innerhalb einer Story.</p>",
                              "System.Tags": "agentic"}),
]


def templates():
    have = {t["name"] for t in api("GET", f"{BASE}/{P}/{T}/_apis/wit/templates?api-version=7.1")["value"]}
    for name, wit, fields in TEMPLATES:
        # nur Felder, die der Typ in diesem Prozess hat (z. B. Bug ohne Akzeptanzkriterien)
        da = {f["referenceName"] for f in api("GET", f"{BASE}/{P}/_apis/wit/workitemtypes/{urllib.parse.quote(wit)}/fields?api-version=7.1")["value"]}
        fields = {k: v for k, v in fields.items() if k in da}
        if name not in have:
            api("POST", f"{BASE}/{P}/{T}/_apis/wit/templates?api-version=7.1",
                {"name": name, "workItemTypeName": wit, "description": "Vorlage fuer agentische Entwicklung", "fields": fields})
            print(f"   {name}")


soft(templates, "Vorlagen")

# ================================================================ 3. Repos
step(f"Produkt-Repo '{PRODUCT_REPO}'")
repos = {r["name"]: r for r in api("GET", f"{BASE}/{P}/_apis/git/repositories?api-version=7.1")["value"]}
if PRODUCT_REPO not in repos and DRY:
    print("   fehlt – würde angelegt")
elif PRODUCT_REPO not in repos:
    leer = repos.get(PROJECT) if repos.get(PROJECT) and not repos[PROJECT].get("size") else None
    repos[PRODUCT_REPO] = api("POST", f"{BASE}/{P}/_apis/git/repositories?api-version=7.1",
                              {"name": PRODUCT_REPO, "project": {"id": PID}}) if not leer else leer
    print("   angelegt")
else:
    print("   vorhanden")
if not DRY:
    ERGEBNIS["repo_id"] = repos[PRODUCT_REPO]["id"]
    ERGEBNIS["projekt_id"] = PID


def has_main(repo):
    return bool(api("GET", f"{BASE}/{P}/_apis/git/repositories/{repo['id']}/refs?filter=heads/main&api-version=7.1")["value"])


# ================================================================ 4. Branch Policies (wie project-lane)
prod = repos.get(PRODUCT_REPO)
if DRY or not prod or not has_main(prod):
    print(f"\n-- '{PRODUCT_REPO}' hat noch keinen main-Branch: Branch Policies beim naechsten Lauf.")
    TODO.append(f"Erstes Commit nach {PRODUCT_REPO}/main pushen (Assistent: Vorlagen), dann erneut starten fuer die Branch Policies")
else:
    step("Branch Policies auf main")
    scope = [{"repositoryId": prod["id"], "refName": "refs/heads/main", "matchKind": "exact"}]
    POLICIES = {
        "40e92b44-2fe1-4dd6-b3d8-74a9c21d0c6e": ("Work item linking", {"scope": scope}),
        "c6a1889d-b943-4856-b76f-9e46bb6b0df2": ("Comment requirements", {"scope": scope}),
        "fa4e907d-c16b-4a4c-9dfa-4916e5d171ab": ("Merge strategy: Squash", {"scope": scope, "allowSquash": True}),
    }
    STATUS = [("ci", "CI (Agent-Host)"), ("review", "Agent-Review (Codex)")]

    def policies():
        cur = api("GET", f"{BASE}/{P}/_apis/policy/configurations?api-version=7.1")["value"]
        for tid, (label, settings) in POLICIES.items():
            if any(c["type"]["id"] == tid and any(s.get("repositoryId") == prod["id"] for s in c["settings"].get("scope", []))
                   for c in cur):
                print(f"   {label}: vorhanden")
                continue
            api("POST", f"{BASE}/{P}/_apis/policy/configurations?api-version=7.1",
                {"isEnabled": True, "isBlocking": True, "type": {"id": tid}, "settings": settings})
            print(f"   {label}: angelegt")

    soft(policies, "Branch Policies")

    def status_policies():
        cur = api("GET", f"{BASE}/{P}/_apis/policy/configurations?api-version=7.1")["value"]
        for name, label in STATUS:
            if any(c["type"]["id"] == "cbdc66da-9728-4af8-aada-9a5a32e4a226" and c["settings"].get("statusName") == name
                   and any(s.get("repositoryId") == prod["id"] for s in c["settings"].get("scope", [])) for c in cur):
                print(f"   Status bee-agent/{name}: vorhanden")
                continue
            api("POST", f"{BASE}/{P}/_apis/policy/configurations?api-version=7.1",
                {"isEnabled": True, "isBlocking": True, "type": {"id": "cbdc66da-9728-4af8-aada-9a5a32e4a226"},
                 "settings": {"statusGenre": "bee-agent", "statusName": name, "defaultDisplayName": label,
                              "invalidateOnSourceUpdate": True, "policyApplicability": None, "scope": scope}})
            print(f"   Status bee-agent/{name}: angelegt")

    soft(status_policies, "Status-Policies")

# ================================================================ 5. Agent-Konto und Sammel-Ticket
step(f"Agent-Konto {ARGS.agent_konto or '(nicht konfiguriert)'} ins Team")


def agent_team():
    V = f"https://vssps.dev.azure.com/{ORG}/_apis/graph"
    users = api("GET", f"{V}/users?api-version=7.1-preview.1")["value"]
    agent = next((u for u in users if (u.get("mailAddress") or u.get("principalName") or "").lower() == ARGS.agent_konto.lower()), None)
    if not agent:
        raise ApiError(404, f"Konto {ARGS.agent_konto} nicht in der Organisation (zuerst einladen, Lizenz Basic)")
    sd = api("GET", f"{V}/descriptors/{PID}?api-version=7.1-preview.1")["value"]
    team = next(g for g in api("GET", f"{V}/groups?scopeDescriptor={sd}&api-version=7.1-preview.1")["value"]
                if g["displayName"] == TEAM)
    api("PUT", f"{V}/memberships/{agent['descriptor']}/{team['descriptor']}?api-version=7.1-preview.1")
    print("   Mitglied")


if not ARGS.agent_konto:
    print("   übersprungen: kein Agent-Konto (agent_konto.email in host.yaml oder --agent-konto)")
elif not DRY:
    soft(agent_team, "Agent-Konto")

step("Sammel-Ticket 'Erkenntnisse der Agenten pflegen'")


def wissen_item():
    q_ = {"query": f"SELECT [System.Id] FROM WorkItems WHERE [System.TeamProject]='{PROJECT}' AND [System.Tags] CONTAINS 'agenten-wissen'"}
    ids = [w["id"] for w in api("POST", f"{BASE}/{P}/_apis/wit/wiql?api-version=7.1", q_).get("workItems", [])]
    if ids:
        ERGEBNIS["wissen_item"] = ids[0]
        print(f"   vorhanden (AB#{ids[0]})")
        return
    ops = [{"op": "add", "path": "/fields/System.Title", "value": "Erkenntnisse der Agenten pflegen (Lern-Job)"},
           {"op": "add", "path": "/fields/System.Description", "value": "<p>Sammel-Ticket fuer die PRs des Lern-Jobs. Wird nie von Agenten gezogen.</p>"},
           {"op": "add", "path": "/fields/Custom.AutonomyLevel", "value": "Human Only"},
           {"op": "add", "path": "/fields/System.Tags", "value": "agenten-wissen"}]
    w = api("POST", f"{BASE}/{P}/_apis/wit/workitems/$User%20Story?api-version=7.1", ops, ctype="application/json-patch+json")
    ERGEBNIS["wissen_item"] = w["id"]
    print(f"   angelegt (AB#{w['id']})")


if not DRY:
    soft(wissen_item, "Sammel-Ticket")
if ARGS.json:
    open(ARGS.json, "w").write(json.dumps(ERGEBNIS, indent=2))

# ================================================================ Fertig
print("\n== FERTIG")
print(f"   Board: https://dev.azure.com/{ORG}/{P}/_boards/board/t/{T}/{BOARD}")
for t in TODO:
    print("   TODO: " + t)
if WARNINGS:
    print(f"\n{len(WARNINGS)} Warnung(en):")
    for w in WARNINGS:
        print("   - " + w)
    sys.exit(1)
