"""Gemeinsame Bausteine für Dispatcher und Telegram-Bot (nur Standardbibliothek)."""
import base64
import contextvars
import fcntl
import html
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from pathlib import Path

from i18n import N_, tr

HOME = Path.home()
# gcloud (Identitätswechsel zu Deploy-Dienstkonto) und Hilfsprogramme für alle Jobs auffindbar machen
for _d in (HOME / "google-cloud-sdk" / "bin", HOME / ".local" / "bin"):
    if _d.is_dir() and str(_d) not in os.environ.get("PATH", ""):
        os.environ["PATH"] = f"{_d}:{os.environ.get('PATH', '')}"
BASE = HOME / "agent-host"
STATE_DIR = BASE / "state"
CONFIG_FILE = BASE / "config.json"          # alt (Rückfall, solange keine host.yaml installiert ist)
HOST_DIR = BASE / "host"                    # vom Updater: host.yaml, projekte/*.yaml, regeln/ (aus agent-host/hosts/<rechner>/)
REGELWERK_DIR = BASE / "regelwerk"          # vom Updater: zentrales Regelwerk (agentic-flow) im Stand des Kanals
LOCAL_FILE = BASE / "config.local.json"     # lokale Übersteuerungen (nicht versioniert), z. B. Modus eines Projekts
LOG_DIR = HOME / "logs"


def _host_org():
    """ADO-Organisation dieses Rechners (org in host.yaml; leer bei Linear-Maschinen)."""
    try:
        import yaml
        return (yaml.safe_load((HOST_DIR / "host.yaml").read_text()) or {}).get("org") or ""
    except Exception:
        return ""


ORG = _host_org()


def _host_kennzeichnung():
    """Überschrift für alles, was der Agent in ADO schreibt (kennzeichnung in host.yaml) – nötig, wenn der Agent
    unter dem Konto eines Menschen arbeitet. Leer = keine Kennzeichnung."""
    try:
        import yaml
        return ((yaml.safe_load((HOST_DIR / "host.yaml").read_text()) or {}).get("kennzeichnung") or "").strip()
    except Exception:
        return ""


KENNZEICHNUNG = _host_kennzeichnung()


def kennzeichnen(text):
    if not KENNZEICHNUNG or not isinstance(text, str) or text.lstrip().startswith(f"**{KENNZEICHNUNG}**"):
        return text
    return f"**{KENNZEICHNUNG}**\n\n{text}"


def kennzeichnungs_regel():
    """Zusatz für Agent-Prompts, wenn eine Kennzeichnung konfiguriert ist."""
    if not KENNZEICHNUNG:
        return ""
    return (f"\n\n## Kennzeichnung (Pflicht)\nDu arbeitest unter dem Konto eines Menschen. Jeder Text, den du in Azure DevOps "
            f"schreibst – Work-Item-Kommentare und -Beschreibungen, PR-Beschreibungen, PR-Threads und -Antworten –, beginnt "
            f"mit der Überschrift **{KENNZEICHNUNG}** in einer eigenen Zeile. Commit-Nachrichten beginnen mit `{KENNZEICHNUNG}`.\n")
ORG_URL = f"https://dev.azure.com/{ORG}"
# Mehrere Host-Projekte in EINEM ADO-Projekt (je Team ein Board): Schlüssel des Host-Projekts → echtes ADO-Projekt
# (ado_projekt) und Bereichspfad des Teams (bereich). Befüllt von load_config; der ADO-Client übersetzt zentral.
ADO_ALIAS = {}
BEREICH = {}


def ado_projekt(name):
    """Echter ADO-Projektname eines Host-Projekts (ohne ado_projekt in der Projektdatei: der Schlüssel selbst)."""
    return ADO_ALIAS.get(name, name)


def wiql_bereich(project, query):
    """WIQL eines Host-Projekts: Projektname übersetzen und auf den Bereich (Area) des Teams einschränken."""
    echt = ado_projekt(project)
    bereich = BEREICH.get(project)
    def ersetzen(m):
        vor = m.group(1) or ""
        neu = f"{vor}[System.TeamProject] = '{echt}'"
        if bereich:
            pfad, unter = bereich
            pfad = pfad.replace("'", "''")
            neu = f"({neu} AND {vor}[System.AreaPath] {'UNDER' if unter else '='} '{pfad}')"
        return neu
    return re.sub(r"(\[(?:Source|Target)\]\.)?\[System\.TeamProject\]\s*=\s*'" + re.escape(project) + "'",
                  ersetzen, query)


def _ado_pfad(url):
    """Erstes Pfadsegment (/<projekt>/… bzw. /_apis/projects/<projekt>) vom Host-Schlüssel aufs ADO-Projekt umsetzen."""
    if not ADO_ALIAS:
        return url
    for vor in ("/_apis/projects/", "/"):
        if url.startswith(vor):
            rest = url[len(vor):]
            seg, sep, nach = rest.partition("/") if vor == "/" else re.match(r"([^/?]*)(.?)(.*)", rest, re.S).groups()
            name = urllib.parse.unquote(seg)
            if name in ADO_ALIAS:
                return vor + q(ADO_ALIAS[name]) + sep + nach
            if vor == "/_apis/projects/":
                return url
    return url


AKTUELLES_PROJEKT = contextvars.ContextVar("projekt", default=None)


def _merge(a, b):
    for k, v in (b or {}).items():
        if isinstance(v, dict) and isinstance(a.get(k), dict):
            _merge(a[k], v)
        else:
            a[k] = v
    return a


def load_config():
    """Konfiguration = host.yaml + projekte/*.yaml (versioniert im Repo agent-host) + config.local.json (lokal).
    Ohne host.yaml gilt die alte config.json. Zugangsdaten stehen nie darin, nur Pfade zu Dateien."""
    import yaml
    if (HOST_DIR / "host.yaml").exists():
        cfg = yaml.safe_load((HOST_DIR / "host.yaml").read_text()) or {}
        projekte = []
        for f in sorted((HOST_DIR / "projekte").glob("*.yaml")):
            pc = yaml.safe_load(f.read_text()) or {}
            if pc.get("aktiv", True):
                projekte.append(pc)
        cfg["projects"] = projekte
    else:
        cfg = json.loads(CONFIG_FILE.read_text())
    if LOCAL_FILE.exists():
        lokal = json.loads(LOCAL_FILE.read_text())
        pro = lokal.pop("projekte", {})
        _merge(cfg, lokal)
        for p in cfg["projects"]:
            _merge(p, pro.get(p["project"], {}))
    ADO_ALIAS.clear()
    BEREICH.clear()
    for p in cfg["projects"]:
        if p.get("ado_projekt") and p["ado_projekt"] != p["project"]:
            ADO_ALIAS[p["project"]] = p["ado_projekt"]
        if p.get("bereich"):
            BEREICH[p["project"]] = (p["bereich"], bool(p.get("bereich_unter", True)))
    for p in cfg["projects"]:
        p.setdefault("org", cfg.get("org", ORG))
        p.setdefault("team", f"{p['project']} Team")
        p.setdefault("mode", cfg.get("mode", "observe"))
        p.setdefault("agent_konto", cfg.get("agent_konto") or {})
    return cfg


def projekt_cfg(cfg, name):
    return next((p for p in cfg["projects"] if p["project"] == name), None)


@contextmanager
def projekt_kontext(name):
    """Meldungen in diesem Block gehen an den Bot des Projekts (sonst an den Host-Bot)."""
    tok = AKTUELLES_PROJEKT.set(name)
    try:
        yield
    finally:
        AKTUELLES_PROJEKT.reset(tok)


def bot_cfg(cfg, projekt=None):
    """Welcher Telegram-Bot? Projekt-Bot, sonst Host-Bot, sonst der alte gemeinsame Bot (Rückfall)."""
    def da(t):
        return bool((t or {}).get("token_datei")) and Path(os.path.expanduser(t["token_datei"])).is_file()
    if projekt:
        p = projekt_cfg(cfg, projekt) or {}
        if da(p.get("telegram")):
            return projekt, p["telegram"]
    if da(cfg.get("telegram")):
        return "_host", cfg["telegram"]
    for p in cfg["projects"]:  # noch kein Host-Bot: über den ersten Projekt-Bot senden
        if da(p.get("telegram")):
            return p["project"], p["telegram"]
    return "_alt", {"token_datei": str(HOME / ".config/telegram-token"), "chat_ids": cfg.get("telegram_chat_ids", [])}


def log(msg):
    print(time.strftime("%Y-%m-%d %H:%M:%S"), msg, flush=True)


# ---------------------------------------------------------------- Zustand (Dateien mit Sperre)

@contextmanager
def locked_json(name, default=None):
    """Liest/schreibt STATE_DIR/<name>.json atomar unter einer Dateisperre."""
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    path = STATE_DIR / f"{name}.json"
    with open(STATE_DIR / f"{name}.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        data = json.loads(path.read_text()) if path.exists() else (default if default is not None else {})
        yield data
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False))
        os.replace(tmp, path)


def read_json(name, default=None):
    path = STATE_DIR / f"{name}.json"
    try:
        return json.loads(path.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return default if default is not None else {}


# ---------------------------------------------------------------- API-Fallback (Claude-API-Key)
# Ist ein Abo (Claude oder Codex) im Limit, laufen dessen Jobs über einen Claude-API-Key weiter. Der Schlüssel steht
# nie in der Konfiguration, nur der Pfad zur Datei (api_fallback.key_datei). Abo-Läufe bekommen den Schlüssel nie zu sehen.
API_ENV_VARS = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")


def api_key(cfg):
    a = (cfg or {}).get("api_fallback") or {}
    if not a.get("aktiv", True) or not a.get("key_datei"):
        return None
    try:
        return Path(os.path.expanduser(a["key_datei"])).read_text().strip() or None
    except OSError:
        return None


def claude_env(env, key=None):
    """Umgebung für einen Claude-Lauf: ohne Schlüssel = Abo (Anmeldung von Claude Code), mit Schlüssel = API."""
    env = {k: v for k, v in env.items() if k not in API_ENV_VARS}
    if key:
        env["ANTHROPIC_API_KEY"] = key
    return env


def api_kosten_heute():
    return float(read_json("api_kosten").get(time.strftime("%Y-%m-%d"), 0))


BUDGET_STUFEN = (25, 50, 100, 200, 300, 500)


def api_tagesbudget(cfg):
    """Tagesbudget des API-Rückfalls (host.yaml, übersteuert durch config.local.json – dorthin schreiben Monitor und /budget)."""
    return float(((cfg or {}).get("api_fallback") or {}).get("tagesbudget_usd", 25))


def budget_setzen(usd):
    """Tagesbudget als lokale Übersteuerung (config.local.json) – eine Quelle für Monitor, Telegram /budget und Wizard."""
    usd = int(usd)
    if usd not in BUDGET_STUFEN:
        raise ValueError(f"Budget nur {', '.join(map(str, BUDGET_STUFEN))}")
    d = json.loads(LOCAL_FILE.read_text()) if LOCAL_FILE.exists() else {}
    d.setdefault("api_fallback", {})["tagesbudget_usd"] = usd
    tmp = LOCAL_FILE.with_suffix(".json.neu")
    tmp.write_text(json.dumps(d, indent=2, ensure_ascii=False))
    os.replace(tmp, LOCAL_FILE)


def api_kosten_buchen(usd):
    """Bucht Kosten eines API-Laufs auf den Tag; liefert den neuen Tagesstand. Dauerhaft (Monat/Jahr im VS-Code-Monitor)."""
    heute = time.strftime("%Y-%m-%d")
    with locked_json("api_kosten") as k:
        k[heute] = round(float(k.get(heute, 0)) + float(usd or 0), 4)
        return k[heute]


def api_kosten_aus_ausgabe(text):
    """total_cost_usd aus der JSON- bzw. stream-json-Ausgabe von claude -p (letztes Ergebnis zählt)."""
    usd = 0.0
    for line in (text or "").splitlines():
        line = line.strip()
        if line.startswith("{") and '"total_cost_usd"' in line:
            try:
                usd = float(json.loads(line).get("total_cost_usd") or 0)
            except (json.JSONDecodeError, ValueError, TypeError):
                pass
    return usd


# ---------------------------------------------------------------- Azure DevOps
class AdoFachlich:
    """Fachliche Abfragen und Aktionen – die Schnittstelle des Trackers. Der Dispatcher kennt kein REST und kein WIQL:
    Er ruft nur diese Methoden (plus item/items/update_item/set_tags/comments/add_comment und die PR-Methoden).
    Für ADO bauen sie auf wiql()/req() auf; das Linear/GitHub-Backend (linear_github.py) liefert dieselben Methoden
    mit Daten in derselben Form (Work-Item-Felder System.*, PR-Objekte wie ADO)."""
    def offene_item_ids(self, project):
        """Stories/Bugs im Fluss (New … In Review), nach Backlog-Rang."""
        return self.wiql(project, f"""SELECT [System.Id] FROM WorkItems
            WHERE [System.TeamProject] = '{project}'
              AND [System.WorkItemType] IN ('User Story','Bug')
              AND [System.State] IN ('New','Ready for Agent','Planning','Active','In Review')
            ORDER BY [Microsoft.VSTS.Common.StackRank]""")

    def erledigt_seit_ids(self, project, tage=1):
        return self.wiql(project, f"""SELECT [System.Id] FROM WorkItems WHERE [System.TeamProject]='{project}'
            AND [System.WorkItemType] IN ('User Story','Bug') AND [Microsoft.VSTS.Common.ClosedDate] >= @Today - {int(tage)}""")

    def needs_human_ids(self, project):
        return self.wiql(project, f"""SELECT [System.Id] FROM WorkItems WHERE [System.TeamProject]='{project}'
                AND [System.Tags] CONTAINS 'needs-human' AND [System.State] NOT IN ('Closed','Removed')""")

    def geaendert_seit_ids(self, project, seit_iso):
        return self.wiql(project, f"""SELECT [System.Id] FROM WorkItems WHERE [System.TeamProject]='{project}'
                AND [System.WorkItemType] IN ('User Story','Bug') AND [System.ChangedDate] >= '{seit_iso}'""", time_precision=True)

    def offenes_item_mit_titel(self, project, titel):
        ids = self.wiql(project, f"""SELECT [System.Id] FROM WorkItems WHERE [System.TeamProject] = '{project}'
        AND [System.Title] = '{titel}' AND [System.State] NOT IN ('Closed', 'Removed')""")
        return ids[0] if ids else None

    def feature_kinder_paare(self, project):
        """[(Feature-ID, Kind-ID)] über Hierarchie-Links; Features ohne Removed/Closed, Kinder User Story/Bug."""
        abfrage = (f"SELECT [System.Id] FROM WorkItemLinks WHERE ([Source].[System.TeamProject] = '{project}' "
                   "AND [Source].[System.WorkItemType] = 'Feature' AND [Source].[System.State] NOT IN ('Removed', 'Closed')) "
                   "AND ([System.Links.LinkType] = 'System.LinkTypes.Hierarchy-Forward') "
                   "AND ([Target].[System.WorkItemType] IN ('User Story', 'Bug')) MODE (MustContain)")
        rel = self.req("POST", f"/{q(project)}/_apis/wit/wiql?api-version=7.1", {"query": abfrage}).get("workItemRelations", [])
        return [(r["source"]["id"], r["target"]["id"]) for r in rel if r.get("source") and r.get("target")]

    def pr_verknuepfen(self, project, wid, repo_id, pr_id):
        proj = self.req("GET", f"/_apis/projects/{project}?api-version=7.1")["id"]
        self.req("PATCH", f"/{project}/_apis/wit/workitems/{wid}?api-version=7.1",
                 [{"op": "add", "path": "/relations/-", "value": {
                     "rel": "ArtifactLink", "attributes": {"name": "Pull Request"},
                     "url": f"vstfs:///Git/PullRequestId/{proj}%2F{repo_id}%2F{pr_id}"}}],
                 ctype="application/json-patch+json")

    def board_spalten(self, project, team, board):
        """(Feldname der Board-Spalte, {Spaltennamen})."""
        r = self.req("GET", f"/{q(project)}/{q(team)}/_apis/work/boards/{q(board)}?api-version=7.1")
        return r["fields"]["columnField"]["referenceName"], {c["name"] for c in r.get("columns", [])}

    def board_spalte_setzen(self, project, wid, feld, spalte):
        self.update_item(project, wid, {feld: spalte})

    def vorgaenger_link(self, project, nach, vor, kommentar=""):
        self.req("PATCH", f"/{project}/_apis/wit/workitems/{nach}?api-version=7.1",
                 [{"op": "add", "path": "/relations/-", "value": {"rel": "System.LinkTypes.Dependency-Reverse",
                   "url": f"{ORG_URL}/_apis/wit/workItems/{vor}", "attributes": {"comment": str(kommentar)[:200]}}}],
                 ctype="application/json-patch+json")

    def story_anlegen(self, project, titel, beschreibung_html, tags="agentic", verwandt=None, eltern_url=None):
        """User Story mit optionalem Related-Link (ID) und Eltern-Link (URL aus relations) → neue ID."""
        ops = [{"op": "add", "path": "/fields/System.Title", "value": titel},
               {"op": "add", "path": "/fields/System.Description", "value": beschreibung_html},
               {"op": "add", "path": "/fields/System.Tags", "value": tags}]
        if verwandt:
            ops.append({"op": "add", "path": "/relations/-", "value": {"rel": "System.LinkTypes.Related",
                                                                     "url": f"{ORG_URL}/_apis/wit/workItems/{verwandt}"}})
        if eltern_url:
            ops.append({"op": "add", "path": "/relations/-", "value": {"rel": "System.LinkTypes.Hierarchy-Reverse", "url": eltern_url}})
        return self.req("POST", f"/{project}/_apis/wit/workitems/$User%20Story?api-version=7.1", ops,
                        ctype="application/json-patch+json")["id"]

    def reviewer_setzen(self, project, repo_id, pr_id, reviewer_id, vote, pflicht):
        self.req("PUT", f"/{project}/_apis/git/repositories/{repo_id}/pullrequests/{pr_id}/reviewers/{reviewer_id}?api-version=7.1",
                 {"vote": vote, "isRequired": pflicht})

    def reviewer_entfernen(self, project, repo_id, pr_id, reviewer_id):
        self.req("DELETE", f"/{project}/_apis/git/repositories/{repo_id}/pullrequests/{pr_id}/reviewers/{reviewer_id}?api-version=7.1")

    def thread_antworten(self, project, repo_id, pr_id, thread_id, text):
        self.req("POST", f"/{project}/_apis/git/repositories/{repo_id}/pullrequests/{pr_id}/threads/{thread_id}/comments?api-version=7.1",
                 {"content": text, "commentType": 1})

    def thread_anlegen(self, project, repo_id, pr_id, text, status="active"):
        self.req("POST", f"/{project}/_apis/git/repositories/{repo_id}/pullrequests/{pr_id}/threads?api-version=7.1",
                 {"comments": [{"content": text, "commentType": 1}], "status": status})

    def pr_anlegen(self, project, repo_id, quelle, ziel, titel, beschreibung, work_item=None, reviewer_pflicht=None):
        """PR von Branch quelle nach ziel (Kurznamen) → PR-ID."""
        body = {"sourceRefName": f"refs/heads/{quelle}", "targetRefName": f"refs/heads/{ziel}", "title": titel,
                "description": beschreibung,
                "workItemRefs": [{"id": str(work_item)}] if work_item else [],
                "reviewers": [{"id": reviewer_pflicht, "isRequired": True}] if reviewer_pflicht else []}
        return self.req("POST", f"/{project}/_apis/git/repositories/{repo_id}/pullrequests?api-version=7.1", body)["pullRequestId"]

    def main_head(self, project, repo_id):
        refs = self.req("GET", f"/{project}/_apis/git/repositories/{repo_id}/refs?filter=heads/main&api-version=7.1")
        return (refs.get("value") or [{}])[0].get("objectId")

    def pr_geaenderte_pfade(self, project, repo_id, pr_id):
        """Pfade der letzten Iteration (mit führendem /), [] ohne Iteration."""
        basis = f"/{project}/_apis/git/repositories/{repo_id}/pullrequests/{pr_id}"
        its = self.req("GET", f"{basis}/iterations?api-version=7.1").get("value", [])
        if not its:
            return []
        aend = self.req("GET", f"{basis}/iterations/{its[-1]['id']}/changes?api-version=7.1").get("changeEntries", [])
        return [(c.get("item") or {}).get("path", "") for c in aend]

    def pr_mergen(self, project, repo_id, pr, nachricht):
        self.req("PATCH", f"/{project}/_apis/git/repositories/{repo_id}/pullrequests/{pr['pullRequestId']}?api-version=7.1", {
            "status": "completed", "lastMergeSourceCommit": pr["lastMergeSourceCommit"],
            "completionOptions": {"mergeStrategy": "noFastForward", "deleteSourceBranch": True,
                                  "transitionWorkItems": False, "mergeCommitMessage": nachricht}})

    def pr_status_wert(self, project, pr_id):
        """status eines PRs (active/completed/abandoned) ohne Repo-Angabe."""
        return self.req("GET", f"/{project}/_apis/git/pullrequests/{pr_id}?api-version=7.1").get("status")

    def prs_alle(self, project, repo):
        """PRs eines Repos (offen und abgeschlossen, neueste 100)."""
        return self.req("GET", f"/{project}/_apis/git/repositories/{repo}/pullrequests"
                               "?searchCriteria.status=all&$top=100&api-version=7.1").get("value", [])

    def fortschritt_melden(self, project, wid, text_md):
        """Live-Stand eines Items (Phase, Schritt, Restzeit). ADO: nichts – dort zeigt es der Monitor; Linear
        aktualisiert einen Kommentar am Issue an Ort und Stelle."""
        return None




class Ado(AdoFachlich):
    def __init__(self):
        pat = (HOME / ".config/ado/pat").read_text().strip()
        self.auth = "Basic " + base64.b64encode(f":{pat}".encode()).decode()
        self._me = None

    def req(self, method, url, body=None, ctype="application/json"):
        if not url.startswith("http"):
            url = ORG_URL + _ado_pfad(url)
        if KENNZEICHNUNG and method in ("POST", "PATCH") and isinstance(body, dict):
            # Texte des Agenten kennzeichnen: WI-Kommentar (text), PR-Kommentar (content), neuer Thread, neuer PR
            if "/comments" in url:
                for k in ("text", "content"):
                    if k in body:
                        body = {**body, k: kennzeichnen(body[k])}
            elif "/threads" in url and isinstance(body.get("comments"), list):
                body = {**body, "comments": [{**c, "content": kennzeichnen(c.get("content"))} for c in body["comments"]]}
            elif re.search(r"/pullrequests(/\d+)?\?", url) and "description" in body:  # nur PR selbst, nicht /statuses
                body = {**body, "description": kennzeichnen(body["description"])}
        data = json.dumps(body).encode() if body is not None else None
        r = urllib.request.Request(url, data=data, method=method,
                                   headers={"Authorization": self.auth, "Content-Type": ctype})
        for attempt in range(4):
            try:
                with urllib.request.urlopen(r, timeout=60) as resp:
                    raw = resp.read()
                    return json.loads(raw) if raw else {}
            except urllib.error.HTTPError as e:
                if e.code in (429, 500, 502, 503) and attempt < 3:
                    time.sleep(5 * (attempt + 1))
                    continue
                raise RuntimeError(f"ADO {method} {url} → {e.code}: {e.read()[:300]!r}") from None
            except urllib.error.URLError:
                if attempt < 3:
                    time.sleep(5 * (attempt + 1))
                    continue
                raise

    def me(self):
        if not self._me:
            self._me = self.req("GET", "/_apis/connectionData")["authenticatedUser"]
        return self._me

    # Work Items
    def wiql(self, project, query, time_precision=False):
        tp = "&timePrecision=true" if time_precision else ""
        res = self.req("POST", f"/{q(project)}/_apis/wit/wiql?api-version=7.1{tp}", {"query": wiql_bereich(project, query)})
        return [w["id"] for w in res.get("workItems", [])]

    def items(self, project, ids):
        out = []
        for i in range(0, len(ids), 200):
            chunk = ",".join(map(str, ids[i:i + 200]))
            out += self.req("GET", f"/{q(project)}/_apis/wit/workitems?ids={chunk}&$expand=relations&api-version=7.1")["value"]
        return out

    def item(self, project, wid):
        return self.req("GET", f"/{q(project)}/_apis/wit/workitems/{wid}?$expand=relations&api-version=7.1")

    def update_item(self, project, wid, fields, *, revision=None):
        ops = [{"op": "add", "path": f"/fields/{k}", "value": v} for k, v in fields.items()]
        if revision is not None:
            ops.insert(0, {"op": "test", "path": "/rev", "value": revision})
        return self.req("PATCH", f"/{q(project)}/_apis/wit/workitems/{wid}?api-version=7.1", ops,
                        ctype="application/json-patch+json")

    def create_item(self, project, typ, fields):
        """Neues Work Item anlegen (fields: Referenzname → Wert). Liefert das Item. Host-Projekte mit `bereich`
        legen ihre Items in diesem Bereich an (sonst landeten sie auf dem Board eines anderen Teams)."""
        if project in BEREICH and "System.AreaPath" not in fields:
            fields = {**fields, "System.AreaPath": BEREICH[project][0]}
        ops = [{"op": "add", "path": f"/fields/{k}", "value": v} for k, v in fields.items()]
        return self.req("POST", f"/{q(project)}/_apis/wit/workitems/${q(typ)}?api-version=7.1", ops,
                        ctype="application/json-patch+json")

    def set_tags(self, project, wid, add=(), remove=()):
        """Tags setzen/entfernen. Wichtig: „replace“ – mit „add“ hängt ADO Tags nur an und entfernt nie."""
        for _ in range(3):
            it = self.item(project, wid)
            tags = tags_of(it)
            new = [t for t in tags if t.lower() not in {r.lower() for r in remove}]
            for a in add:
                if a.lower() not in {t.lower() for t in new}:
                    new.append(a)
            if new == tags:
                return
            try:
                self.req("PATCH", f"/{q(project)}/_apis/wit/workitems/{wid}?api-version=7.1",
                         [{"op": "test", "path": "/rev", "value": it["rev"]},
                          {"op": "replace", "path": "/fields/System.Tags", "value": "; ".join(new)}],
                         ctype="application/json-patch+json")
            except RuntimeError as e:
                if "rev" in str(e).lower() or "409" in str(e) or "412" in str(e):
                    continue  # zwischenzeitlich geändert → neu lesen und erneut versuchen
                raise
            if {t.lower() for t in tags_of(self.item(project, wid))} == {t.lower() for t in new}:
                return
        raise RuntimeError(f"Tags von AB#{wid} ließen sich nicht setzen")

    def comments(self, project, wid, top=20):
        res = self.req("GET", f"/{q(project)}/_apis/wit/workItems/{wid}/comments?$top={top}&order=desc&api-version=7.1-preview.4")
        return res.get("comments", [])

    def add_comment(self, project, wid, text_md):
        return self.req("POST", f"/{q(project)}/_apis/wit/workItems/{wid}/comments?format=markdown&api-version=7.1-preview.4",
                        {"text": text_md})

    def attach_file(self, project, wid, path, comment=""):
        """Datei als Anhang am Work Item ablegen (bleibt dauerhaft in ADO)."""
        url = (f"{ORG_URL}/{q(ado_projekt(project))}/_apis/wit/attachments?fileName={urllib.parse.quote(Path(path).name)}"
               f"&api-version=7.1")
        r = urllib.request.Request(url, data=Path(path).read_bytes(), method="POST",
                                   headers={"Authorization": self.auth, "Content-Type": "application/octet-stream"})
        with urllib.request.urlopen(r, timeout=120) as resp:
            att = json.loads(resp.read())
        self.req("PATCH", f"/{q(project)}/_apis/wit/workitems/{wid}?api-version=7.1",
                 [{"op": "add", "path": "/relations/-",
                   "value": {"rel": "AttachedFile", "url": att["url"], "attributes": {"comment": comment[:250]}}}],
                 ctype="application/json-patch+json")
        return att["url"]

    # Pull Requests
    def pr(self, project, repo_id, pr_id):
        return self.req("GET", f"/{q(project)}/_apis/git/repositories/{repo_id}/pullrequests/{pr_id}?api-version=7.1")

    def active_prs(self, project, repo_id):
        return self.req("GET", f"/{q(project)}/_apis/git/repositories/{repo_id}/pullrequests?searchCriteria.status=active&searchCriteria.targetRefName=refs/heads/main&api-version=7.1")["value"]

    def last_iteration(self, project, repo_id, pr_id):
        its = self.req("GET", f"/{q(project)}/_apis/git/repositories/{repo_id}/pullrequests/{pr_id}/iterations?api-version=7.1")["value"]
        return its[-1]["id"] if its else 1

    def pr_statuses(self, project, repo_id, pr_id):
        return self.req("GET", f"/{q(project)}/_apis/git/repositories/{repo_id}/pullrequests/{pr_id}/statuses?api-version=7.1-preview.1")["value"]

    def post_status(self, project, repo_id, pr_id, name, state, description, iteration_id):
        return self.req("POST", f"/{q(project)}/_apis/git/repositories/{repo_id}/pullrequests/{pr_id}/statuses?api-version=7.1-preview.1",
                        {"state": state, "description": description[:250],
                         "context": {"genre": "bee-agent", "name": name}, "iterationId": iteration_id})

    def set_autocomplete(self, project, repo_id, pr_id):
        return self.req("PATCH", f"/{q(project)}/_apis/git/repositories/{repo_id}/pullrequests/{pr_id}?api-version=7.1",
                        {"autoCompleteSetBy": {"id": self.me()["id"]},
                         "completionOptions": {"mergeStrategy": "squash", "deleteSourceBranch": True,
                                               "transitionWorkItems": True}})

    def pr_threads(self, project, repo_id, pr_id):
        return self.req("GET", f"/{q(project)}/_apis/git/repositories/{repo_id}/pullrequests/{pr_id}/threads?api-version=7.1")["value"]

    def set_thread_status(self, project, repo_id, pr_id, thread_id, status):
        return self.req("PATCH", f"/{q(project)}/_apis/git/repositories/{repo_id}/pullrequests/{pr_id}/threads/{thread_id}?api-version=7.1",
                        {"status": status})

    def pr_work_items(self, project, repo_id, pr_id):
        res = self.req("GET", f"/{q(project)}/_apis/git/repositories/{repo_id}/pullrequests/{pr_id}/workitems?api-version=7.1")
        return [int(w["id"]) for w in res.get("value", [])]


SPRACHEN = {"de": "Deutsch", "en": "Englisch", "es": "Spanisch"}


def sprache():
    """Sprache der Maschine für Texte an Menschen: de (Standard), en oder es – laut host.yaml (sprache)."""
    try:
        import yaml
        s = ((yaml.safe_load((HOST_DIR / "host.yaml").read_text()) or {}).get("sprache") or "de").lower()
    except Exception:
        s = "de"
    return s if s in SPRACHEN else "de"


def tracker_art():
    """„ado“ (Standard) oder „linear“ – laut Rechner-Konfiguration (host.yaml: tracker)."""
    try:
        import yaml
        t = ((yaml.safe_load((HOST_DIR / "host.yaml").read_text()) or {}).get("tracker") or "ado").lower()
    except Exception:
        t = "ado"
    return "linear" if t == "linear" else "ado"


def tracker_client():
    """Client des Trackers dieses Rechners: ADO (Standard) oder Linear + GitHub (host.yaml: tracker: linear).
    Test-Attrappen (hostlib.Ado = FakeAdo) bekommen die fachlichen Methoden beigemischt."""
    if tracker_art() == "linear" and Ado is _ADO_ECHT:
        from linear_github import LinearGitHub
        return LinearGitHub()
    cls = Ado
    if isinstance(cls, type) and not issubclass(cls, AdoFachlich):
        cls = type(cls.__name__, (cls, AdoFachlich), {})
    return cls()



_ADO_ECHT = Ado

def q(s):
    return urllib.parse.quote(s, safe="")


def tags_of(item):
    return [t.strip() for t in (item["fields"].get("System.Tags") or "").split(";") if t.strip()]


def has_tag(item, tag):
    return tag.lower() in {t.lower() for t in tags_of(item)}


def linked_pr_ids(item, repo_id=None):
    """PR-IDs eines Items, bei Repo-Abrufen auf das Ziel-Repository beschränkt."""
    ids = []
    for rel in item.get("relations") or []:
        if rel.get("rel") != "ArtifactLink":
            continue
        url = urllib.parse.unquote(rel.get("url") or "")
        if not url.startswith("vstfs:///Git/PullRequestId/"):
            continue
        # <projekt>/<repo>/<pr>; bei GitHub enthält das Repo selbst einen Schrägstrich (owner/name)
        teile = url.removeprefix("vstfs:///Git/PullRequestId/").split("/")
        repo = "/".join(teile[1:-1])
        if len(teile) >= 3 and teile[-1].isdecimal() and (repo_id is None or repo.lower() == repo_id.lower()):
            ids.append(int(teile[-1]))
    return ids


def html_to_text(s):
    s = re.sub(r"(?i)<br\s*/?>|</p>|</li>|</h\d>|</tr>", "\n", s or "")
    s = re.sub(r"(?i)<li[^>]*>", "• ", s)
    s = re.sub(r"<[^>]+>", "", s)
    s = html.unescape(s)
    return re.sub(r"\n{3,}", "\n\n", s).strip()


# ---------------------------------------------------------------- Telegram

# ---------------------------------------------------------------- Chat-Mitschnitt (VS-Code-Monitor, Tab „Telegram“)
# Jede gesendete und empfangene Telegram-Nachricht landet in state/chat/<bot>.jsonl. Eingaben aus dem Monitor kommen
# über state/chat/<bot>.eingang.jsonl; der Bot spiegelt sie nach Telegram und verarbeitet sie wie eine Telegram-Nachricht.
CHAT_DIR = STATE_DIR / "chat"


def chat_mitschreiben(bot, eintrag):
    try:
        CHAT_DIR.mkdir(parents=True, exist_ok=True)
        zeile = json.dumps(dict(eintrag, ts=time.time()), ensure_ascii=False) + "\n"
        with open(CHAT_DIR / f"{bot}.jsonl", "a", encoding="utf-8") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            fh.write(zeile)
    except Exception as e:              # Mitschnitt darf nie eine Meldung verhindern
        try:
            log(f"Chat-Mitschnitt: {e!r}")
        except Exception:
            pass


def chat_eintrag(bot, msg_id):
    """Letzter Mitschnitt-Eintrag zu einer Telegram-Nachricht (für Antworten aus dem Monitor)."""
    try:
        for line in reversed((CHAT_DIR / f"{bot}.jsonl").read_text(encoding="utf-8").splitlines()[-2000:]):
            e = json.loads(line)
            if e.get("id") == msg_id:
                return e
    except (OSError, ValueError):
        pass
    return {}


class Telegram:
    def __init__(self, cfg, projekt=None, name=None):
        """name: fester Bot (z. B. für den Bot-Dienst eines Projekts); sonst nach Projekt/Host ermittelt."""
        if name:
            bc = (projekt_cfg(cfg, name) or {}).get("telegram") if name not in ("_host", "_alt") else cfg.get("telegram")
            self.name, b = (name, bc) if bc else bot_cfg(cfg, None if name in ("_host", "_alt") else name)
        else:
            self.name, b = bot_cfg(cfg, projekt)
        self.token = Path(os.path.expanduser(b["token_datei"])).read_text().strip()
        self.chats = b.get("chat_ids", [])

    def call(self, method, payload=None, timeout=150):
        url = f"https://api.telegram.org/bot{self.token}/{method}"
        payload = dict(payload or {})
        mitschnitt = payload.pop("_mitschnitt", None)
        data = json.dumps(payload).encode()
        r = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(r, timeout=timeout) as resp:
                res = json.loads(resp.read())
            if method == "sendMessage" and res.get("ok"):
                chat_mitschreiben(self.name, dict({
                    "art": "aus", "chat": payload.get("chat_id"), "id": res["result"]["message_id"],
                    "text": payload.get("text", ""), "html": payload.get("parse_mode") == "HTML",
                    "knoepfe": (payload.get("reply_markup") or {}).get("inline_keyboard"),
                    "antwort_auf": payload.get("reply_to_message_id")}, **(mitschnitt or {})))
            return res
        except urllib.error.HTTPError as e:
            return {"ok": False, "description": e.read()[:300].decode(errors="replace")}
        except Exception as e:  # Netzwerk: nie den Dienst abstürzen lassen
            return {"ok": False, "description": str(e)}

    def send(self, text, buttons=None, chat_id=None, reply_to=None, mitschnitt=None):
        """Sendet Text (HTML) an alle freigeschalteten Chats. Gibt {chat_id: message_id} zurück.
        mitschnitt: Felder, die den Eintrag im Chat-Mitschnitt übersteuern (z. B. Spiegel einer Monitor-Eingabe)."""
        ids = {}
        parts = split_message(text)
        for cid in ([chat_id] if chat_id else self.chats):
            for n, part in enumerate(parts):
                payload = {"chat_id": cid, "text": part, "parse_mode": "HTML", "disable_web_page_preview": True}
                if buttons and n == len(parts) - 1:
                    payload["reply_markup"] = {"inline_keyboard": buttons}
                if reply_to:
                    payload["reply_to_message_id"] = reply_to
                if mitschnitt:
                    payload["_mitschnitt"] = mitschnitt
                res = self.call("sendMessage", payload)
                if not res.get("ok") and "parse" in res.get("description", "").lower():
                    payload.pop("parse_mode")
                    payload["text"] = html_to_text(part)  # Klartext statt sichtbarer Tags
                    res = self.call("sendMessage", payload)
                if res.get("ok"):
                    ids[cid] = res["result"]["message_id"]
        return ids


def _multipart(fields, files):
    boundary = "----agenthost" + os.urandom(8).hex()
    body = b""
    for k, v in fields.items():
        body += f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode()
    for k, path in files.items():
        body += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"; filename=\"{Path(path).name}\"\r\n"
                 f"Content-Type: application/octet-stream\r\n\r\n").encode() + Path(path).read_bytes() + b"\r\n"
    body += f"--{boundary}--\r\n".encode()
    return body, f"multipart/form-data; boundary={boundary}"


def send_album(tg, images, chat_id, reply_to=None):
    """images: [(pfad, beschriftung_html)] – höchstens 10 (Telegram), wir schicken weniger."""
    media, files = [], {}
    for n, (path, caption) in enumerate(images):
        key = f"f{n}"
        files[key] = path
        item = {"type": "photo", "media": f"attach://{key}"}
        if caption:
            item.update(caption=caption[:1000], parse_mode="HTML")
        media.append(item)
    fields = {"chat_id": chat_id, "media": json.dumps(media)}
    if reply_to:
        fields["reply_to_message_id"] = reply_to
    body, ctype = _multipart(fields, files)
    r = urllib.request.Request(f"https://api.telegram.org/bot{tg.token}/sendMediaGroup", data=body,
                               headers={"Content-Type": ctype})
    try:
        with urllib.request.urlopen(r, timeout=180) as resp:
            res = json.loads(resp.read())
        if res.get("ok"):
            chat_mitschreiben(tg.name, {"art": "aus", "chat": chat_id, "id": (res.get("result") or [{}])[0].get("message_id"),
                                        "bilder": [{"pfad": str(p), "text": c or ""} for p, c in images],
                                        "antwort_auf": reply_to})
        return res.get("ok", False)
    except Exception as e:
        log(f"Album fehlgeschlagen: {e}")
        return False


def split_message(text, limit=3900):
    if len(text) <= limit:
        return [text]
    parts, cur = [], ""
    for line in text.split("\n"):
        if len(cur) + len(line) + 1 > limit:
            parts.append(cur)
            cur = ""
        cur += line + "\n"
    if cur:
        parts.append(cur)
    return parts


def esc(s):
    return html.escape(str(s), quote=False)


def _linear_projekt(project):
    """(Team-Key, Workspace) bei Linear-Projekten, sonst None."""
    try:
        cfg = load_config()
    except Exception:
        return None
    p = next((x for x in cfg.get("projects", []) if x.get("project") == project), None)
    if p and p.get("linear_team"):
        return p["linear_team"], cfg.get("linear_workspace") or ""
    return None


def item_ref(project, wid):
    """Kurzbezeichnung eines Items: AB#123 (ADO) bzw. WEB-123 (Linear)."""
    lin = _linear_projekt(project)
    return f"{lin[0]}-{wid}" if lin else f"AB#{wid}"


def item_link(project, wid):
    lin = _linear_projekt(project)
    if lin:
        team, ws = lin
        url = f"https://linear.app/{q(ws)}/issue/{team}-{wid}" if ws else f"https://linear.app/issue/{team}-{wid}"
        return f'<a href="{url}">{team}-{wid}</a>'
    return f'<a href="{ORG_URL}/{q(ado_projekt(project))}/_workitems/edit/{wid}">AB#{wid}</a>'


def pr_link(project, repo, pr_id):
    if "/" in str(repo):                                  # GitHub: owner/name
        return f'<a href="https://github.com/{repo}/pull/{pr_id}">PR #{pr_id}</a>'
    return f'<a href="{ORG_URL}/{q(ado_projekt(project))}/_git/{q(repo)}/pullrequest/{pr_id}">PR {pr_id}</a>'


def notify_bot_name(projekt=None):
    """Name des Bots, über den notify() für dieses Projekt sendet (für Zuordnungen von Antworten)."""
    return bot_cfg(load_config(), projekt or AKTUELLES_PROJEKT.get())[0]


def remember_message(text, quelle="host"):
    """Letzte Meldungen (Klartext, gekürzt) – der Koordinator bekommt sie als Kontext."""
    try:
        with locked_json("meldungen", default={"liste": []}) as m:
            m.setdefault("liste", []).append({"zeit": time.strftime("%d.%m. %H:%M"), "quelle": quelle,
                                              "text": html_to_text(text)[:700]})
            m["liste"] = m["liste"][-30:]
    except Exception as e:
        log(f"Meldung merken: {e!r}")


# ── Ruhe in Telegram: Meldungen müssen auf einen Blick verständlich sein
# Per Telegram kommt nur, was den Menschen braucht: alles mit Knöpfen (Entscheidung, Freigabe), Blockaden, echte Fehler,
# main rot, Dispatcher steht/läuft wieder, Feature fertig, live, Budget-Ende. Was der Flow selbst erledigt (Start, PR
# erstellt, Review bestanden/nicht bestanden, CI rot mit Nacharbeit, Lotse, Limits, Reparaturen, Builds, Erledigt je
# Ticket) bleibt still: im Dashboard, im Tracker und als Zahl in der Morgenzusammenfassung. Alles wieder senden:
# host.yaml telegram_alles: true.
ROUTINE_MUSTER = [re.compile(m) for m in (
    r"^▶️", r"^📬", r"^🔁", r"^🔴 CI rot", r"^🌙🔴", r"^\S+ Ticket-Lotse", r"^📉 Durchfluss", r"^🔧 Automatisch repariert",
    r"^📦", r"^📱", r"^👀 Beobachtungsmodus", r"^🎉 Erledigt", r"^📜", r"^⏳ .{0,40}-Limit erreicht", r"^💳 Abo-Kontingent",
    r"^🐕 Dispatcher hing", r"^📚 Neue Erkenntnisse", r"^⚠️ [^:\n]{1,40}: (5-Stunden-Fenster|Wochenkontingent) bei",
    r"^✅ (Review bestanden|CI grün|Es geht weiter|Wieder Abo|Prozess-Verbesserung eingespielt)", r"^✅ [^\n]{0,40} geht wieder",
)]
ROUTINE_ART = {"▶️": N_("Starts"), "📬": N_("PRs erstellt"), "✅": N_("Reviews bestanden u. ä."), "🔁": N_("Nacharbeiten"),
               "🔴": N_("CI rot (Nacharbeit)"), "🎉": N_("Tickets erledigt"), "📚": N_("Erkenntnisse vorgeschlagen"),
               "⏳": N_("Limits"), "💳": N_("Budget-Wechsel")}
SICHTBARE_ZEILEN = 3


def ist_routine(text, buttons=None):
    if buttons:
        return False                     # alles mit Knöpfen braucht den Menschen
    klar = html_to_text(text or "").lstrip()
    if any(m.search(klar) for m in ROUTINE_MUSTER):
        return True
    import i18n                          # englische/spanische Fassung einer Routine-Vorlage (erkannt am deutschen Text)
    return i18n.ist_routine_uebersetzt(klar)


_TAGS = ("b", "i", "u", "s", "code", "pre", "a", "tg-spoiler", "blockquote")


def _ausgeglichen(html):
    """Sind die (von Telegram erlaubten) HTML-Tags in diesem Stück vollständig geschlossen?"""
    for t in _TAGS:
        auf = len(re.findall(rf"<{t}(?:\s[^>]*)?>", html))
        if auf != html.count(f"</{t}>"):
            return False
    return True


def kompakt(text, sichtbar=SICHTBARE_ZEILEN, grenze=3600):
    """Höchstens `sichtbar` Zeilen offen, der Rest (Begründung, Optionen, Logs) eingeklappt (<blockquote expandable>).
    Ändert nichts, wenn die Meldung schon kurz ist oder sich nicht sicher teilen lässt (offene Tags)."""
    if "<blockquote expandable>" in (text or ""):
        return text                      # schon gegliedert (z. B. Fragen) – nicht noch einmal einklappen
    zeilen = [z for z in (text or "").split("\n")]
    voll = [z for z in zeilen if z.strip()]
    if len(voll) <= sichtbar + 1 and len(html_to_text(text)) <= 420:
        return text
    n, gezaehlt = 0, 0
    for i, z in enumerate(zeilen):              # bis zur `sichtbar`-ten nicht leeren Zeile, dann bis Tags ausgeglichen
        n = i + 1
        if z.strip():
            gezaehlt += 1
        if gezaehlt >= sichtbar and _ausgeglichen("\n".join(zeilen[:n])):
            break
    oben, rest = "\n".join(zeilen[:n]).rstrip(), "\n".join(zeilen[n:]).strip()
    if not rest or not _ausgeglichen(oben) or not _ausgeglichen(rest):
        return text
    rest = re.sub(r"</?blockquote[^>]*>", "", rest)          # Telegram erlaubt keine verschachtelten Zitate
    if len(rest) > grenze:
        rest = rest[:grenze]
        if not _ausgeglichen(rest):                          # abgeschnittenes HTML → als Klartext
            rest = esc(html_to_text(rest))
        rest += "\n" + tr("… (gekürzt – vollständig im Dashboard)")
    return f"{oben}\n<blockquote expandable>{rest}</blockquote>"


def routine_merken(text, projekt):
    try:
        with locked_json("routine_meldungen", default={"liste": []}) as m:
            m.setdefault("liste", []).append({"zeit": time.time(), "projekt": projekt or "host",
                                              "text": html_to_text(text)[:300]})
            m["liste"] = m["liste"][-2000:]
    except Exception as e:
        log(f"Routine merken: {e!r}")


def routine_zusammenfassung(seit=None, leeren=True):
    """„Still erledigt seit gestern“: Zahl je Art (für die Morgenzusammenfassung). Leert die Sammlung."""
    with locked_json("routine_meldungen", default={"liste": []}) as m:
        liste = [x for x in m.get("liste", []) if seit is None or x["zeit"] >= seit]
        if leeren:
            m["liste"] = []
    if not liste:
        return ""
    zahl = {}
    for x in liste:
        zeichen = (x["text"].strip().split(" ") or ["?"])[0]
        art = next((v for k, v in ROUTINE_ART.items() if zeichen.startswith(k)), N_("Sonstiges"))
        zahl[art] = zahl.get(art, 0) + 1
    return tr("Still erledigt seit gestern: {liste}", liste=" · ".join(
        f"{n} {tr(a)}" for a, n in sorted(zahl.items(), key=lambda x: -x[1])))


def notify(text, buttons=None, projekt=None):
    """Meldung an den Bot des Projekts (aus Argument oder Kontext), sonst an den Host-Bot; Fehler nur protokollieren.
    Routine bleibt still (siehe ROUTINE_MUSTER), alles andere kommt kompakt: höchstens drei Zeilen, Rest eingeklappt."""
    projekt = projekt or AKTUELLES_PROJEKT.get()
    remember_message(text, quelle=projekt or "host")
    try:
        cfg = load_config()
        if not cfg.get("telegram_alles") and ist_routine(text, buttons):
            routine_merken(text, projekt)
            return {}
        return Telegram(cfg, projekt).send(kompakt(text), buttons)
    except Exception as e:
        log(f"Telegram-Meldung fehlgeschlagen: {e}")
        return {}


# ---------------------------------------------------------------- Kontingente der Abos

def _last_json_line_with(path, marker, max_bytes=4_000_000):
    """Letzte JSON-Zeile einer (großen) Protokolldatei, die marker enthält."""
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - max_bytes))
            data = f.read().decode(errors="replace")
    except OSError:
        return None
    pos = data.rfind(marker)
    if pos < 0:
        return None
    start = data.rfind("\n", 0, pos) + 1
    end = data.find("\n", pos)
    try:
        return json.loads(data[start:end if end >= 0 else None])
    except json.JSONDecodeError:
        return None


def _find_key(obj, key):
    if isinstance(obj, dict):
        if key in obj:
            return obj[key]
        for v in obj.values():
            r = _find_key(v, key)
            if r is not None:
                return r
    elif isinstance(obj, list):
        for v in obj:
            r = _find_key(v, key)
            if r is not None:
                return r
    return None


def usage():
    """{'claude': {...}, 'codex': {...}} mit Fenstern {name: (prozent, reset_ts)} und Alter der Angabe in Sekunden."""
    out = {}
    logs = sorted(LOG_DIR.glob("*/*.log"), key=lambda p: p.stat().st_mtime, reverse=True)[:8]
    for path in logs:
        ev = _last_json_line_with(path, '"type":"rate_limit_event"')
        win = (_find_key(ev, "unifiedWindows") or {}) if ev else {}
        if win:
            info = _find_key(ev, "rate_limit_info") or {}
            out["claude"] = {"fenster": {k: (round(v.get("utilization", 0) * 100), v.get("resetsAt")) for k, v in win.items()},
                             "alter": time.time() - path.stat().st_mtime,
                             # Extra-Credits (Zusatzguthaben zum Abo): Status, Grund, ob gerade in Verwendung
                             "extra": {"status": info.get("overageStatus"), "grund": info.get("overageDisabledReason"),
                                       "in_verwendung": bool(info.get("isUsingOverage") or info.get("overageInUse")),
                                       "reset": info.get("overageResetsAt")}}
            break
    # Weiter zurück suchen: Testanfragen während eines Limits tragen keine Werte (primary = null)
    sessions = sorted((HOME / ".codex" / "sessions").glob("*/*/*/*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)[:60]
    for path in sessions:
        ev = _last_json_line_with(path, '"primary":{"used_percent"')
        rl = _find_key(ev, "rate_limits") if ev else None
        if rl and rl.get("primary"):
            fenster = {}
            for k in ("primary", "secondary"):
                w = rl.get(k) or {}
                if w:
                    name = "five_hour" if w.get("window_minutes") == 300 else "seven_day" if w.get("window_minutes") == 10080 else f"{w.get('window_minutes')}min"
                    fenster[name] = (round(w.get("used_percent", 0)), w.get("resets_at"))
            out["codex"] = {"fenster": fenster, "plan": rl.get("plan_type"), "alter": time.time() - path.stat().st_mtime}
            break
    return out


def usage_lines():
    names = {"five_hour": tr("5 Std."), "seven_day": tr("Woche")}
    lines = []
    for kind, label in (("claude", "Claude"), ("codex", "ChatGPT")):
        u = usage().get(kind)
        if not u:
            lines.append(tr("{label}: noch keine Angaben", label=label))
            continue
        parts = []
        for name in ("five_hour", "seven_day"):
            if name in u["fenster"]:
                pct, reset = u["fenster"][name]
                bar = "▓" * min(10, pct // 10) + "░" * (10 - min(10, pct // 10))
                when = "?"
                if reset:
                    lt = time.localtime(reset)
                    tag = tr((N_("Mo"), N_("Di"), N_("Mi"), N_("Do"), N_("Fr"), N_("Sa"), N_("So"))[lt.tm_wday])
                    when = time.strftime(f"{tag} %H:%M" if name == "seven_day" else "%H:%M", lt)
                parts.append(tr("{fenster} {balken} <b>{pct} %</b> (zurück {wann})", fenster=names[name], balken=bar, pct=pct, wann=when))
        age = int(u["alter"] // 60)
        lines.append(tr("<b>{label}</b>{plan} · Stand vor {min} Min.", label=label, plan=' ' + u['plan'] if u.get('plan') else '',
                        min=age) + "\n  " + "\n  ".join(parts))
    return lines


# ---------------------------------------------------------------- Markdown → Telegram-HTML

def md_to_html(text):
    """Wandelt das Markdown der Agenten in Telegram-HTML (b, i, code, pre, a, blockquote) um.
    Erst wird alles HTML-escaped, dann werden nur vollständige Paare in Tags übersetzt – so bleibt das HTML gültig."""
    if not text:
        return ""
    out, in_code, code_buf = [], False, []
    for raw in str(text).replace("\r\n", "\n").split("\n"):
        if raw.strip().startswith("```"):
            if in_code:
                out.append("<pre>" + html.escape("\n".join(code_buf), quote=False) + "</pre>")
                code_buf, in_code = [], False
            else:
                in_code = True
            continue
        if in_code:
            code_buf.append(raw)
            continue
        line = raw.rstrip()
        # Tabellen: Trennzeilen weg, Zellen mit " · " verbinden
        if re.match(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)+\|?\s*$", line):
            continue
        if line.strip().startswith("|") and line.strip().endswith("|"):
            zellen = [z.strip() for z in line.strip().strip("|").split("|")]
            line = " · ".join(z for z in zellen if z)
        m = re.match(r"^\s*(#{1,6})\s+(.*)$", line)
        kopf = bool(m)
        if kopf:
            line = m.group(2)
        zitat = line.lstrip().startswith(">")
        if zitat:
            line = line.lstrip()[1:].lstrip()
        line = re.sub(r"^(\s*)[-*+]\s+", r"\1• ", line)
        s = html.escape(line, quote=False)
        # Inline-Code zuerst schützen
        codes = []
        def _code(mm):
            codes.append(mm.group(1))
            return f"\x00{len(codes) - 1}\x00"
        s = re.sub(r"`([^`]+)`", _code, s)
        s = re.sub(r"\[([^\]]+)\]\((https?://[^)\s]+)\)", lambda mm: f'<a href="{mm.group(2)}">{mm.group(1)}</a>', s)
        s = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", s)
        s = re.sub(r"(?<![\w*])__(.+?)__(?![\w*])", r"<b>\1</b>", s)
        s = re.sub(r"(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?![\w*])", r"<i>\1</i>", s)
        s = re.sub(r"(?<![\w_])_(?!\s)(.+?)(?<!\s)_(?![\w_])", r"<i>\1</i>", s)
        s = re.sub(r"\x00(\d+)\x00", lambda mm: f"<code>{codes[int(mm.group(1))]}</code>", s)
        if kopf:
            s = f"<b>{s}</b>"
        if zitat:
            s = f"<blockquote>{s}</blockquote>"
        out.append(s)
    if in_code and code_buf:
        out.append("<pre>" + html.escape("\n".join(code_buf), quote=False) + "</pre>")
    return re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip()


# ---------------------------------------------------------------- Handy-taugliche Texte und Fragen

# Pfad = Datei mit Endung hinter mindestens einem „/“ oder mindestens zwei „/“ – nicht „#55891/#55892“, „§1/§6“, „a/b“
_PFAD = re.compile(r"(?<![\w/.:#§@])(?:~/|\.{1,2}/|/)?(?:(?:[\w@.+-]+/)+[\w@+-][\w@.+-]*\.[A-Za-z]{1,6}|(?:[\w@.+-]+/){2,}[\w@.+-]*)(?:#[\w-]+)?")


def kurz_fuer_handy(text, max_len=400):
    """Agententext für Telegram: ohne Codeblöcke, Pfade nur als Dateiname, Inline-Code als Klartext, gekürzt."""
    if not text:
        return ""
    t = re.sub(r"```.*?(```|$)", " ", str(text), flags=re.S)                     # Codeblöcke weg
    t = re.sub(r"`([^`\n]*)`", lambda m: _PFAD.sub(lambda p: p.group(0).rstrip("/").split("/")[-1].split("#")[0], m.group(1)), t)
    t = re.sub(r"https?://\S+", "", t)
    t = _PFAD.sub(lambda p: p.group(0).rstrip("/").split("/")[-1].split("#")[0], t)
    t = re.sub(r"\b[0-9a-f]{12,40}\b", "", t)                                       # Commit-Hashes
    t = re.sub(r"[*_]{1,3}([^*_\n]+)[*_]{1,3}", r"\1", t)                           # Fett/Kursiv
    t = re.sub(r"\(\s*\)", "", t)
    t = re.sub(r"[ \t]+", " ", t)
    t = re.sub(r"\s*\n\s*", " ", t).strip()
    if len(t) > max_len:
        cut = t[:max_len]
        satz = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
        t = (cut[:satz + 1] if satz > max_len * 0.5 else cut.rsplit(" ", 1)[0]) + " …"
    return t


def parse_fragen(text):
    """Zerlegt einen Kommentar nach templates/fragen.md. Liefert [{nr, titel, frage, warum, optionen:[{k, name, text, folge}],
    empfehlung}] oder [] – nur Fragen mit mindestens zwei Optionen zählen."""
    if not text:
        return []
    m = re.search(r"^#{1,3}\s*❓?\s*Offene Fragen.*$", text, re.M)
    teil = text[m.end():] if m else text
    bloecke = re.split(r"^#{2,4}\s*(F\d+)\s*[–—:-]\s*(.*)$", teil, flags=re.M)
    fragen = []
    for i in range(1, len(bloecke) - 2, 3):
        nr, titel, body = bloecke[i], bloecke[i + 1].strip(), bloecke[i + 2]
        body = re.split(r"^\s*---\s*$|^#{1,3}\s", body, maxsplit=1, flags=re.M)[0]
        feld = lambda name: (re.search(rf"^\s*\*\*{name}[^*]*:\*\*\s*(.+)$", body, re.M | re.I) or [None, ""])[1].strip()
        optionen = []
        for o in re.finditer(r"^\s*[-*]\s*\*\*([A-Z])\)\s*(.*?)\*\*\s*[:–—-]?\s*(.*)$", body, re.M):
            k, name, rest = o.group(1), o.group(2).strip(" :–-"), o.group(3)
            rest, _, folge = rest.partition("→ Folge:")
            if not name:                                      # altes Format: **A)** <Text>
                erster = re.split(r"(?<=[.!?])\s", rest.strip(), maxsplit=1)[0]
                name = kurz_fuer_handy(erster, 80)
            optionen.append({"k": k, "name": kurz_fuer_handy(name, 80), "text": kurz_fuer_handy(rest, 160),
                             "folge": kurz_fuer_handy(folge, 110)})
        emp = feld("Empfehlung")
        emp_k = (re.match(r"\s*([A-Z])\b", kurz_fuer_handy(emp, 50)) or [None, None])[1]
        if len(optionen) >= 2:
            fragen.append({"nr": nr, "titel": kurz_fuer_handy(titel, 70), "frage": kurz_fuer_handy(feld("Frage"), 220),
                           "warum": kurz_fuer_handy(feld("Warum relevant"), 200), "optionen": optionen,
                           "empfehlung": emp_k, "empfehlung_grund": kurz_fuer_handy(re.sub(r"^\s*[A-Z]\b[\s.,;:–—-]*", "", emp), 140)})
    return fragen


def fragen_nachricht(kopf, fragen):
    """Telegram-HTML für Fragen, auf einen Blick lesbar: je Frage Titel, Frage und Empfehlung sichtbar; Begründung und
    Optionen mit Folgen eingeklappt (die Optionen stehen ohnehin auf den Knöpfen)."""
    teile = [kopf]
    for f in fragen:
        empf = next((o for o in f["optionen"] if o["k"] == f["empfehlung"]), None)
        z = [f"\n<b>{esc(f['nr'])} · {esc(f['titel'])}</b>", esc(f["frage"])]
        if empf:
            z.append(tr("⭐ Empfehlung <b>{k}</b>: {name}", k=empf['k'], name=esc(empf['name'])))
        details = []
        if f["warum"]:
            details.append(esc(f["warum"]))
        for o in f["optionen"]:
            stern = " ⭐" if o["k"] == f["empfehlung"] else ""
            zeile = f"<b>{o['k']}{stern}</b> {esc(o['name'])}"
            if o["text"] and o["text"] != o["name"] and not o["text"].startswith(o["name"].rstrip(" …")):
                zeile += f" – {esc(o['text'])}"
            if o["folge"]:
                zeile += f" → {esc(o['folge'])}"
            details.append(zeile)
        if f["empfehlung"] and f["empfehlung_grund"]:
            details.append(tr("Warum {k}: {grund}", k=f['empfehlung'], grund=esc(f['empfehlung_grund'])))
        if details:
            z.append("<blockquote expandable>" + "\n".join(details) + "</blockquote>")
        teile.append("\n".join(z))
    return "\n".join(teile)
