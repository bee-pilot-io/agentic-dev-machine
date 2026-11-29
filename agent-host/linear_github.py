"""Tracker-Backend Linear + GitHub (Vertrag: TRACKER.md). Nur Standardbibliothek (urllib) und PyYAML.

Der Dispatcher spricht ADO-förmige Daten. Diese Klasse liefert dieselben Methoden wie hostlib.Ado/AdoFachlich:
Issues aus Linear (GraphQL) als Work Items, Pull Requests, Status und Threads aus GitHub (REST/GraphQL) als ADO-PRs.

Geprüft gegen die Schemata (Stand 27.11.2026: linear/linear packages/sdk/src/schema.graphql und
docs.github.com/public/fpt/schema.docs.graphql): issue(id: "TEAM-123"), issues(filter: {team: {key}, number: {in}}),
issueUpdate(id, input{stateId, addedLabelIds, removedLabelIds, sortOrder, assigneeId, parentId}), issueCreate,
issueLabelCreate(input{name, teamId}), workflowStateCreate(input{name, type, color, teamId, position}),
issueRelationCreate(input{issueId, relatedIssueId, type: blocks|related}), attachmentCreate(input{issueId, url, title,
subtitle}), commentCreate, commentUpdate(id, input{body}), fileUpload(contentType, filename, size), organization.urlKey;
GitHub: enablePullRequestAutoMerge(input{pullRequestId, mergeMethod: SQUASH}), resolveReviewThread/unresolveReviewThread
(input{threadId}), addPullRequestReviewThreadReply(input{pullRequestReviewThreadId, body}), minimizeComment(input{subjectId,
classifier: RESOLVED}), unminimizeComment, PullRequest{mergeable, mergeStateStatus, autoMergeRequest, reviewRequests,
latestOpinionatedReviews, reviewThreads, comments}.

Nicht verifiziert (nur aus Erfahrung/Doku-Gedächtnis, im Betrieb beobachten):
- Linears Komplexitätsgrenze je Abfrage: Seitengröße ISSUE_SEITE und die first-Werte der verschachtelten Listen sind
  vorsichtig gewählt; meldet Linear „query too complex“, ISSUE_SEITE verkleinern.
- Reihenfolge von issue.history ohne orderBy: es wird das jüngste createdAt genommen, nicht das erste Element.
- Upload-Ablauf (PUT auf uploadUrl mit den gelieferten headers) wie in Linears Doku „File uploads“ beschrieben.
- GitHub-Fehlertext beim Auto-Merge auf bereits grünen PRs („… is in clean status“): ausgewertet wird nicht der Text,
  sondern der PR-Zustand danach (mergeStateStatus + eigene Status), siehe set_autocomplete.
- REST: Commit-Status-Beschreibung max. 140 Zeichen; Branch-Schutz mit required_status_checks.contexts (älteres, aber
  weiterhin unterstütztes Format).
"""
import hashlib
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

import hostlib

LINEAR_URL = "https://api.linear.app/graphql"
GITHUB_API = "https://api.github.com"
FORTSCHRITT_MARKER = "<!-- agentic-fortschritt -->"
ISSUE_SEITE = 25

# Linear-Status (Name, Typ, Farbe) → ADO-Zustand; Reihenfolge = Board von links nach rechts
STATUS = [
    ("Backlog", "backlog", "#bec2c8", "New"),
    ("Ready for Agent", "unstarted", "#e2e2e2", "Ready for Agent"),
    ("Analyse", "started", "#bb87fc", "Analyse"),                   # Flow v3: Ticket verstehen, alle Fragen klären
    ("Planning", "started", "#f2c94c", "Planning"),
    ("Planned", "started", "#f2994a", "Active"),
    ("In Development", "started", "#5e6ad2", "Active"),
    ("In Review", "started", "#26b5ce", "In Review"),
    ("Pull Request", "started", "#0f783c", "In Review"),
    ("Done", "completed", "#4cb782", "Closed"),
    ("Canceled", "canceled", "#95a2b3", "Removed"),
]
LINEAR_ZU_ADO = {n.lower(): a for n, _, _, a in STATUS}
# Status anderer Namen (z. B. Linears Standard „Todo“, „In Progress“, „Duplicate“) nach Typ. „unstarted“ → New:
# ein fremdes „Todo“ ist keine Freigabe für den Agenten, nur „Ready for Agent“ ist eine.
TYP_ZU_ADO = {"triage": "New", "backlog": "New", "unstarted": "New", "started": "Active",
              "completed": "Closed", "canceled": "Removed"}
ADO_ZU_LINEAR = {"New": "Backlog", "Ready for Agent": "Ready for Agent", "Analyse": "Analyse", "Planning": "Planning", "Active": "Planned",
                 "In Review": "In Review", "Closed": "Done", "Done": "Done", "Removed": "Canceled",
                 "Resolved": "In Review"}
OFFENE_STATUS = [n for n, *_ in STATUS[:8]]                          # Backlog … Pull Request
# Offen = jeder nicht abgeschlossene Status – auch fremde wie Linears „In Progress“, sonst verschwinden Tickets
# aus dem Blick des Dispatchers, sobald jemand (oder Linears GitHub-Automatik) sie dorthin zieht.
OFFENE_TYPEN = ["triage", "backlog", "unstarted", "started"]
FLOW_STATUS = {n.lower() for n, *_ in STATUS}
# Linears GitHub-Automatik (Branch/PR geöffnet → „In Progress“, Review → „In Review“, …) kämpft gegen den Dispatcher,
# der die Status selbst führt. Nur „merge → Done“ darf bleiben: das schließt dasselbe wie der Dispatcher.
GIT_AUTOMATIK_ERLAUBT = {"merge"}


# Projekt-Status folgt den Issues (27.11.): ein Issue in Arbeit → Planned, eines in Entwicklung → In Progress,
# alle durch → Completed. Nur vorwärts; pausierte/abgebrochene Projekte bleiben unberührt.
PROJEKT_RANG = {"backlog": 0, "planned": 1, "started": 2, "completed": 3}
ENTWICKLUNG = {"in development", "in review", "pull request"}


def projekt_ziel(issue_status):
    """[(Name, Typ)] der Issues eines Projekts → Ziel-Statustyp des Projekts (planned/started/completed) oder None."""
    if not issue_status:
        return None
    typen = [t for _, t in issue_status]
    if all(t in ("completed", "canceled") for t in typen) and "completed" in typen:
        return "completed"
    if any(t == "started" and (n.lower() in ENTWICKLUNG or fremder_status(n)) for n, t in issue_status):
        return "started"
    if any(t in ("started", "completed") for t in typen):
        return "planned"
    return None


def fremder_status(name):
    """Linear-Status, den der agentic Flow nicht kennt (z. B. „In Progress“, „Todo“)?"""
    return bool(name) and name.lower() not in FLOW_STATUS
BOARD_SPALTEN = {"Planned", "In Development", "Pull Request"}
AGENTIC_LABELS = ["needs-human", "expedite", "blocked", "changes-requested", "model:opus", "model:sonnet",
                  "model-escalated", "lotse", "direkt-merge", "agentic", "bug", "feature", "autonomy-autonomous"]
AK_KOPF = "## Akzeptanzkriterien"
REPRO_KOPF = "## Schritte zur Reproduktion"
# ADO-Status → GitHub-Commit-Status. notSet gibt es bei GitHub nicht: „pending“ mit Kennung in der Beschreibung,
# damit der Dispatcher notSet (zurückgesetzt) und pending (läuft) weiter unterscheiden kann.
STATUS_ZU_GH = {"succeeded": "success", "failed": "failure", "pending": "pending", "error": "error",
                "notSet": "pending", "notApplicable": "success"}
GH_ZU_STATUS = {"success": "succeeded", "failure": "failed", "pending": "pending", "error": "error"}
NOTSET_KENNUNG = "[notSet] "
PR_URL = re.compile(r"https://github\.com/([^/\s]+/[^/\s]+)/pull/(\d+)", re.I)
ERFORDERLICHE_CHECKS = ["bee-agent/ci", "bee-agent/review"]

ISSUE_FELDER = """
  id identifier number title description priority sortOrder url
  createdAt updatedAt startedAt completedAt canceledAt
  state { id name type }
  team { id key }
  assignee { id name displayName }
  labels(first: 50) { nodes { id name } }
  parent { number team { key } }
  children(first: 50) { nodes { number team { key } } }
  relations(first: 30) { nodes { id type relatedIssue { number team { key } } } }
  inverseRelations(first: 30) { nodes { id type issue { number team { key } } } }
  attachments(first: 30) { nodes { id url title } }
  history(first: 10) { nodes { createdAt actor { id name displayName } toState { name } } }
"""

PR_FELDER = """
  id number title body url isDraft state createdAt closedAt mergedAt
  headRefName headRefOid baseRefName mergeable mergeStateStatus
  author { login ... on User { name } }
  autoMergeRequest { enabledAt enabledBy { login } }
  reviewRequests(first: 20) { nodes { requestedReviewer { ... on User { login name } ... on Team { slug name } } } }
  latestOpinionatedReviews(first: 20) { nodes { state author { login } } }
"""


def _jetzt_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def html_zu_md(s):
    """Beschreibungen des Dispatchers sind HTML (md_to_html) – Linear erwartet Markdown. Grobe Rückwandlung der
    Tags, die md_to_html und ADO-Texte verwenden; Text ohne Tags bleibt unverändert."""
    if not s or not re.search(r"<(/?)(b|i|em|strong|code|pre|a|br|p|div|li|ul|ol|h\d|blockquote)\b", s, re.I):
        return s or ""
    s = re.sub(r"(?is)<pre[^>]*>(.*?)</pre>", lambda m: "\n```\n" + m.group(1).strip("\n") + "\n```\n", s)
    s = re.sub(r"(?is)<code[^>]*>(.*?)</code>", r"`\1`", s)
    s = re.sub(r"(?is)<(b|strong)>(.*?)</\1>", r"**\2**", s)
    s = re.sub(r"(?is)<(i|em)>(.*?)</\1>", r"*\2*", s)
    s = re.sub(r'(?is)<a\s+[^>]*href="([^"]+)"[^>]*>(.*?)</a>', r"[\2](\1)", s)
    s = re.sub(r"(?is)<h(\d)[^>]*>(.*?)</h\d>", lambda m: "\n" + "#" * int(m.group(1)) + " " + m.group(2) + "\n", s)
    s = re.sub(r"(?is)<blockquote[^>]*>(.*?)</blockquote>", r"> \1", s)
    s = re.sub(r"(?i)<li[^>]*>", "- ", s)
    s = re.sub(r"(?i)<br\s*/?>|</p>|</li>|</div>", "\n", s)
    s = re.sub(r"<[^>]+>", "", s)
    import html as _html
    s = _html.unescape(s)
    return re.sub(r"\n{3,}", "\n\n", s).strip()


def abschnitt_lesen(text, kopf):
    """(Text ohne den Abschnitt, Inhalt des Abschnitts) – Abschnitt = Überschrift bis zur nächsten ##-Überschrift."""
    text = text or ""
    m = re.search(r"(?m)^" + re.escape(kopf) + r"[ \t]*\n?", text)
    if not m:
        return text.strip(), ""
    ende = re.search(r"(?m)^##\s", text[m.end():])
    inhalt_ende = m.end() + ende.start() if ende else len(text)
    rest = (text[:m.start()] + text[inhalt_ende:]).strip()
    return re.sub(r"\n{3,}", "\n\n", rest), text[m.end():inhalt_ende].strip()


def abschnitt_setzen(text, kopf, inhalt):
    """Abschnitt ersetzen (leerer Inhalt = entfernen); steht am Ende der Beschreibung."""
    rest, _ = abschnitt_lesen(text, kopf)
    if not (inhalt or "").strip():
        return rest
    return (rest + "\n\n" if rest else "") + f"{kopf}\n\n{inhalt.strip()}"


class LinearGitHub(hostlib.AdoFachlich):
    """Linear (Issues) + GitHub (Code, PRs). Alle HTTP-Aufrufe laufen über self._http – Tests ersetzen nur diese."""

    def __init__(self, projekte=None, http=None, linear_key=None, github_token=None, schlafen=time.sleep):
        if projekte is None:
            try:
                projekte = hostlib.load_config().get("projects", [])
            except Exception:
                projekte = []
        self._projekte = {p["project"]: p for p in projekte if p.get("project")}
        if http is not None:
            self._http = http
        self._schlafen = schlafen
        self._linear_key, self._github_token = linear_key, github_token
        self._teams = {}          # Team-Key → {"id", "states": {name.lower(): {...}}}
        self._labels = {}         # Team-ID → {name.lower(): id}
        self._me = None
        self._linear_me = None
        self._workspace = None

    # ------------------------------------------------------------------ HTTP
    def _http(self, method, url, headers, body):
        """Ein HTTP-Aufruf → (Status, JSON oder None). Fehlerstatus werden zurückgegeben, nicht geworfen."""
        data = body if isinstance(body, (bytes, type(None))) else json.dumps(body).encode()
        r = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(r, timeout=60) as resp:
                raw, status = resp.read(), resp.status
        except urllib.error.HTTPError as e:
            raw, status = e.read(), e.code
        try:
            return status, (json.loads(raw) if raw else None)
        except ValueError:
            return status, {"_roh": raw[:300].decode("utf-8", "replace")}

    def _anfrage(self, method, url, headers, body=None, erlaubt=()):
        """HTTP mit Wiederholung bei 429/5xx und Netzfehlern (wie Ado.req). Liefert (Status, JSON); andere Fehler →
        RuntimeError, außer der Status steht in `erlaubt`."""
        for versuch in range(4):
            try:
                status, js = self._http(method, url, headers, body)
            except (urllib.error.URLError, TimeoutError, ConnectionError):
                if versuch < 3:
                    self._schlafen(5 * (versuch + 1))
                    continue
                raise
            if status in (429, 500, 502, 503, 504) and versuch < 3:
                self._schlafen(5 * (versuch + 1))
                continue
            if status >= 400 and status not in erlaubt:
                raise RuntimeError(f"{'Linear' if 'linear.app' in url else 'GitHub'} {method} {url} → {status}: "
                                   f"{json.dumps(js, ensure_ascii=False)[:300]}")
            return status, js
        raise RuntimeError(f"{method} {url}: keine Antwort")

    def _schluessel(self, art):
        if art == "linear":
            if not self._linear_key:
                f = hostlib.HOME / ".config/linear/api_key"
                if not f.is_file():
                    raise RuntimeError(f"Linear-API-Key fehlt ({f})")
                self._linear_key = f.read_text().strip()
            return self._linear_key
        if not self._github_token:
            f = hostlib.HOME / ".config/github/agent_token"
            if not f.is_file():
                raise RuntimeError(f"GitHub-Token fehlt ({f})")
            self._github_token = f.read_text().strip()
        return self._github_token

    def _gql(self, query, variablen=None):
        """Linear-GraphQL. Fehler → RuntimeError; Ratenlimit (RATELIMITED) → Wiederholung."""
        for versuch in range(4):
            _, js = self._anfrage("POST", LINEAR_URL, {"Authorization": self._schluessel("linear"),
                                                       "Content-Type": "application/json"},
                                  {"query": query, "variables": variablen or {}}, erlaubt=(400,))
            fehler = (js or {}).get("errors")
            if fehler:
                if any(((e.get("extensions") or {}).get("code") == "RATELIMITED") for e in fehler) and versuch < 3:
                    self._schlafen(10 * (versuch + 1))
                    continue
                raise RuntimeError("Linear: " + "; ".join(str(e.get("message")) for e in fehler)[:400])
            return (js or {}).get("data") or {}
        raise RuntimeError("Linear: Ratenlimit")

    def _gh_kopf(self):
        return {"Authorization": f"Bearer {self._schluessel('github')}", "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "agent-host", "Content-Type": "application/json"}

    def _gh(self, method, pfad, body=None, erlaubt=()):
        """GitHub-REST → JSON (bzw. (Status, JSON) bei erlaubten Fehlerstatus)."""
        status, js = self._anfrage(method, GITHUB_API + pfad, self._gh_kopf(), body, erlaubt=erlaubt)
        return (status, js) if erlaubt else js

    def _gh_seiten(self, pfad, grenze=3000):
        out, seite = [], 1
        trenner = "&" if "?" in pfad else "?"
        while len(out) < grenze:
            teil = self._gh("GET", f"{pfad}{trenner}per_page=100&page={seite}") or []
            out += teil
            if len(teil) < 100:
                break
            seite += 1
        return out

    def _ghql(self, query, variablen=None):
        _, js = self._anfrage("POST", GITHUB_API + "/graphql", self._gh_kopf(),
                              {"query": query, "variables": variablen or {}})
        if (js or {}).get("errors"):
            raise RuntimeError("GitHub: " + "; ".join(str(e.get("message")) for e in js["errors"])[:400])
        return (js or {}).get("data") or {}

    # ------------------------------------------------------------------ Nur ADO
    def req(self, *a, **k):
        raise NotImplementedError("Linear/GitHub: req() mit ADO-REST-Pfaden – nur ADO")

    def wiql(self, *a, **k):
        raise NotImplementedError("Linear/GitHub: wiql() – nur ADO")

    # ------------------------------------------------------------------ Projekt, Team, Labels
    def _p(self, project):
        p = self._projekte.get(project)
        if p is None:   # nach dem Start angeschlossenes Projekt (projekt-einrichten): Konfiguration neu lesen
            try:
                self._projekte = {x["project"]: x for x in hostlib.load_config().get("projects", []) if x.get("project")}
            except Exception:
                pass
            p = self._projekte.get(project)
        if p is None:   # Projekt per Team-Key angesprochen (z. B. flow ohne Projektdatei)
            p = next((x for x in self._projekte.values() if str(x.get("linear_team", "")).upper() == str(project).upper()),
                     None)
        if p is None:
            raise RuntimeError(f"Projekt {project!r} unbekannt (Projektdatei mit linear_team und repo fehlt)")
        return p

    def _team_key(self, project):
        key = self._p(project).get("linear_team")
        if not key:
            raise RuntimeError(f"Projekt {project}: linear_team fehlt in der Projektdatei")
        return str(key).upper()

    def _repo(self, project, repo_id=None):
        """owner/name. Repo-Namen ohne Besitzer (z. B. regelwerk_repo „agentic-flow“) erben den Besitzer des Projekt-Repos."""
        repo = repo_id or self._p(project).get("repo_id") or self._p(project).get("repo")
        if repo and "/" not in repo:
            haupt = self._p(project).get("repo") or ""
            if "/" in haupt:
                repo = haupt.split("/")[0] + "/" + repo
        if not repo or "/" not in repo:
            raise RuntimeError(f"Projekt {project}: GitHub-Repo (owner/name) fehlt")
        return repo

    def _ab(self, project, text):
        """ADO-Verweise AB#123 → TEAM-123 (in jedem Text, den der Agent schreibt)."""
        if not isinstance(text, str) or "AB#" not in text:
            return text
        try:
            key = self._team_key(project)
        except RuntimeError:
            return text
        return re.sub(r"(?<![\w#])AB#(\d+)\b", key + r"-\1", text)

    def _agententext(self, project, text):
        return hostlib.kennzeichnen(self._ab(project, text)) if hostlib.KENNZEICHNUNG else self._ab(project, text)

    def _team(self, key, neu=False):
        key = key.upper()
        if neu or key not in self._teams:
            d = self._gql("""query Team($key: String!) { teams(filter: {key: {eq: $key}}) { nodes {
                id key name states(first: 100) { nodes { id name type position } } } } }""", {"key": key})
            nodes = (d.get("teams") or {}).get("nodes") or []
            if not nodes:
                raise RuntimeError(f"Linear-Team {key} nicht gefunden")
            t = nodes[0]
            self._teams[key] = {"id": t["id"], "key": t["key"],
                                "states": {s["name"].lower(): s for s in (t.get("states") or {}).get("nodes") or []}}
        return self._teams[key]

    def _state_id(self, key, name):
        t = self._team(key)
        s = t["states"].get(name.lower())
        if not s:
            s = self._team(key, neu=True)["states"].get(name.lower())
        if not s:
            raise RuntimeError(f"Linear-Team {key}: Status „{name}“ fehlt (projekt-einrichten ausführen)")
        return s["id"]

    def _label_ids(self, team_id, neu=False):
        if neu or team_id not in self._labels:
            out, nach = {}, None
            while True:
                d = self._gql("""query Labels($teamId: ID, $after: String) { issueLabels(first: 250, after: $after,
                    filter: {or: [{team: {id: {eq: $teamId}}}, {team: {null: true}}]}) {
                    nodes { id name isGroup } pageInfo { hasNextPage endCursor } } }""",
                              {"teamId": team_id, "after": nach})
                c = d.get("issueLabels") or {}
                for l in c.get("nodes") or []:
                    if not l.get("isGroup"):
                        out.setdefault(l["name"].lower(), l["id"])
                if not (c.get("pageInfo") or {}).get("hasNextPage"):
                    break
                nach = c["pageInfo"]["endCursor"]
            self._labels[team_id] = out
        return self._labels[team_id]

    def _label_id(self, team_id, name, anlegen=True):
        ids = self._label_ids(team_id)
        if name.lower() in ids:
            return ids[name.lower()]
        if not anlegen:
            return None
        ids = self._label_ids(team_id, neu=True)
        if name.lower() in ids:
            return ids[name.lower()]
        d = self._gql("""mutation LabelCreate($input: IssueLabelCreateInput!) {
            issueLabelCreate(input: $input) { success issueLabel { id name } } }""",
                      {"input": {"name": name[:80], "teamId": team_id}})
        lid = d["issueLabelCreate"]["issueLabel"]["id"]
        ids[name.lower()] = lid
        return lid

    # ------------------------------------------------------------------ Ich
    def me(self):
        if not self._me:
            u = self._gh("GET", "/user") or {}
            self._me = {"id": u.get("login"), "displayName": u.get("name") or u.get("login"),
                        "linear_id": (self._linear_viewer() or {}).get("id")}
        return self._me

    def _linear_viewer(self):
        if self._linear_me is None:
            self._linear_me = self._gql("query Viewer { viewer { id name displayName } }").get("viewer") or {}
        return self._linear_me

    def workspace(self):
        """URL-Schlüssel des Linear-Workspaces (https://linear.app/<workspace>/issue/<TEAM>-<n>)."""
        if self._workspace is None:
            self._workspace = (self._gql("query Workspace { organization { urlKey } }").get("organization")
                               or {}).get("urlKey") or ""
        return self._workspace

    def _person(self, u):
        """Linear-Benutzer → {"displayName", "id"}; der Agent selbst bekommt seine GitHub-Kennung (me()["id"]), damit
        Vergleiche mit me()["id"] im Dispatcher stimmen."""
        if not u:
            return {"displayName": "", "id": ""}
        uid = u.get("id")
        try:
            if uid and uid == self._linear_viewer().get("id"):
                uid = self.me()["id"]
        except Exception:
            pass
        return {"displayName": u.get("displayName") or u.get("name") or "", "id": uid}

    # ------------------------------------------------------------------ Items
    def _zu_item(self, project, iss):
        key = (iss.get("team") or {}).get("key") or self._team_key(project)
        labels = [l["name"] for l in (iss.get("labels") or {}).get("nodes") or []]
        kinder = [c for c in (iss.get("children") or {}).get("nodes") or []]
        klein = {l.lower() for l in labels}
        typ = "Bug" if "bug" in klein else ("Feature" if kinder or "feature" in klein else "User Story")
        st = iss.get("state") or {}
        ado_st = LINEAR_ZU_ADO.get((st.get("name") or "").lower()) or TYP_ZU_ADO.get(st.get("type"), "New")
        if typ == "Feature" and ado_st == "In Review":
            ado_st = "Resolved"
        rest, kriterien = abschnitt_lesen(iss.get("description") or "", AK_KOPF)
        autonomie = next((l[len("autonomy-"):] for l in labels if l.lower().startswith("autonomy-")), None)
        historie = sorted((iss.get("history") or {}).get("nodes") or [], key=lambda h: h.get("createdAt") or "")
        letzte = historie[-1] if historie else {}
        wechsel = [h for h in historie if h.get("toState")]
        statuswechsel = (wechsel[-1]["createdAt"] if wechsel else
                         iss.get("completedAt") or iss.get("canceledAt") or iss.get("startedAt") or iss.get("createdAt"))
        assignee = iss.get("assignee")
        agent = ""
        if assignee:
            try:
                agent = "dev-agent/host-linear" if assignee.get("id") == self._linear_viewer().get("id") \
                    else (assignee.get("displayName") or assignee.get("name") or "")
            except Exception:
                agent = assignee.get("displayName") or ""
        basis = "https://linear.app/_/issue"
        def rel(art, nr):   # URL endet auf die Nummer (Vertrag: der Dispatcher liest die Zahl am Ende)
            return {"rel": art, "url": f"{basis}/{key}/{nr}"}
        relations = []
        for r in (iss.get("inverseRelations") or {}).get("nodes") or []:
            andere = r.get("issue") or {}
            if (andere.get("team") or {}).get("key") != key:
                continue        # Issue eines anderen Teams: Nummer wäre hier mehrdeutig
            if r.get("type") == "blocks":
                relations.append(rel("System.LinkTypes.Dependency-Reverse", andere["number"]))
            elif r.get("type") in ("related", "similar"):
                relations.append(rel("System.LinkTypes.Related", andere["number"]))
        for r in (iss.get("relations") or {}).get("nodes") or []:
            andere = r.get("relatedIssue") or {}
            if (andere.get("team") or {}).get("key") != key:
                continue
            if r.get("type") == "blocks":
                relations.append(rel("System.LinkTypes.Dependency-Forward", andere["number"]))
            elif r.get("type") in ("related", "similar"):
                relations.append(rel("System.LinkTypes.Related", andere["number"]))
        eltern = iss.get("parent")
        if eltern and (eltern.get("team") or {}).get("key") == key:
            relations.append(rel("System.LinkTypes.Hierarchy-Reverse", eltern["number"]))
        for c in kinder:
            if (c.get("team") or {}).get("key") == key:
                relations.append(rel("System.LinkTypes.Hierarchy-Forward", c["number"]))
        for a in (iss.get("attachments") or {}).get("nodes") or []:
            m = PR_URL.search(a.get("url") or "")
            if m:
                relations.append({"rel": "ArtifactLink", "attributes": {"name": "Pull Request"},
                                  "url": "vstfs:///Git/PullRequestId/" + urllib.parse.quote(
                                      f"{project}/{m.group(1)}/{m.group(2)}", safe="")})
            else:
                relations.append({"rel": "AttachedFile", "url": a.get("url"), "attributes": {"name": a.get("title")}})
        f = {
            "System.Id": int(iss["number"]), "System.TeamProject": project,
            "System.Title": iss.get("title") or "", "System.State": ado_st, "System.Tags": "; ".join(labels),
            "System.WorkItemType": typ, "System.Description": rest,
            "Microsoft.VSTS.Common.AcceptanceCriteria": kriterien,
            "Microsoft.VSTS.TCM.ReproSteps": rest if typ == "Bug" else "",
            "Microsoft.VSTS.Common.StackRank": float(iss.get("sortOrder") or 0),
            "Microsoft.VSTS.Common.Priority": int(iss.get("priority") or 0),
            "Microsoft.VSTS.Common.StateChangeDate": statuswechsel,
            "System.CreatedDate": iss.get("createdAt"), "System.ChangedDate": iss.get("updatedAt"),
            "System.ChangedBy": self._person(letzte.get("actor")),
            "Custom.AutonomyLevel": " ".join(w.capitalize() for w in autonomie.split("-")) if autonomie else "Autonomous",
            "Custom.Agent": agent,
            "System.AssignedTo": self._person(assignee) if assignee else None,
            "System.AreaPath": key,
            "Linear.State": st.get("name"), "Linear.Identifier": iss.get("identifier"), "Linear.Url": iss.get("url"),
        }
        if iss.get("completedAt"):
            f["Microsoft.VSTS.Common.ClosedDate"] = iss["completedAt"]
        return {"id": int(iss["number"]), "rev": iss.get("updatedAt"), "fields": f, "relations": relations,
                "_linear": {"id": iss.get("id"), "team_id": (iss.get("team") or {}).get("id"),
                            "labels": {l["name"].lower(): l["id"] for l in (iss.get("labels") or {}).get("nodes") or []},
                            "description": iss.get("description") or "", "state": st.get("name")}}

    def _issue(self, project, wid):
        d = self._gql("query Issue($id: String!) { issue(id: $id) {" + ISSUE_FELDER + "} }",
                      {"id": f"{self._team_key(project)}-{int(wid)}"})
        if not d.get("issue"):
            raise RuntimeError(f"Linear: Issue {self._team_key(project)}-{wid} nicht gefunden")
        return d["issue"]

    def _issues(self, filt, felder=ISSUE_FELDER, seite=ISSUE_SEITE, grenze=2000):
        out, nach = [], None
        while len(out) < grenze:
            d = self._gql("query Issues($filter: IssueFilter, $first: Int, $after: String) { issues(filter: $filter, "
                          "first: $first, after: $after) { nodes {" + felder + "} pageInfo { hasNextPage endCursor } } }",
                          {"filter": filt, "first": seite, "after": nach})
            c = d.get("issues") or {}
            out += c.get("nodes") or []
            if not (c.get("pageInfo") or {}).get("hasNextPage"):
                break
            nach = c["pageInfo"]["endCursor"]
        return out

    def item(self, project, wid):
        return self._zu_item(project, self._issue(project, wid))

    def items(self, project, ids):
        ids = [int(i) for i in ids]
        if not ids:
            return []
        key, gefunden = self._team_key(project), {}
        for i in range(0, len(ids), ISSUE_SEITE):
            teil = ids[i:i + ISSUE_SEITE]
            for iss in self._issues({"team": {"key": {"eq": key}}, "number": {"in": teil}}):
                gefunden[int(iss["number"])] = self._zu_item(project, iss)
        return [gefunden[i] for i in ids if i in gefunden]

    def _ziel_status(self, project, aktuell, wert):
        """ADO-Zustand (oder Linear-Statusname) → Linear-Statusname. Active/In Review behalten die feinere Spalte."""
        if wert.lower() in LINEAR_ZU_ADO and wert not in ADO_ZU_LINEAR:
            return next(n for n, *_ in STATUS if n.lower() == wert.lower())
        if wert == "Active" and (aktuell or "").lower() in ("planned", "in development"):
            return aktuell
        if wert == "In Review" and (aktuell or "").lower() in ("in review", "pull request"):
            return aktuell
        if wert not in ADO_ZU_LINEAR:
            name = next((n for n in self._team(self._team_key(project))["states"].values()
                         if n["name"].lower() == wert.lower()), None)
            if name:
                return name["name"]
            raise RuntimeError(f"Unbekannter Zustand {wert!r}")
        return ADO_ZU_LINEAR[wert]

    def _eingabe(self, project, it, fields):
        """ADO-Felder → IssueUpdateInput (it: aktuelles Item in ADO-Form mit _linear oder None bei neuem Issue)."""
        key = self._team_key(project)
        team = self._team(key)
        inp = {}
        beschreibung = (it or {}).get("_linear", {}).get("description", "")
        neu_beschreibung = None
        if "System.Title" in fields:
            inp["title"] = self._ab(project, str(fields["System.Title"]))[:250]
        if "System.State" in fields:
            ziel = self._ziel_status(project, (it or {}).get("_linear", {}).get("state"), fields["System.State"])
            inp["stateId"] = self._state_id(key, ziel)
        text_felder = [k for k in ("System.Description", "Microsoft.VSTS.TCM.ReproSteps") if k in fields]
        if text_felder:
            _, alt_ak = abschnitt_lesen(beschreibung, AK_KOPF)
            teile = [html_zu_md(self._ab(project, fields["System.Description"]))] if "System.Description" in fields else []
            if "Microsoft.VSTS.TCM.ReproSteps" in fields:
                repro = html_zu_md(self._ab(project, fields["Microsoft.VSTS.TCM.ReproSteps"]))
                teile.append(f"{REPRO_KOPF}\n\n{repro}" if teile and teile[0].strip() else repro)
            neu_beschreibung = abschnitt_setzen("\n\n".join(t for t in teile if t), AK_KOPF, alt_ak)
        if "Microsoft.VSTS.Common.AcceptanceCriteria" in fields:
            neu_beschreibung = abschnitt_setzen(beschreibung if neu_beschreibung is None else neu_beschreibung, AK_KOPF,
                                                html_zu_md(self._ab(project, fields["Microsoft.VSTS.Common.AcceptanceCriteria"])))
        if neu_beschreibung is not None:
            inp["description"] = neu_beschreibung
        if "Microsoft.VSTS.Common.StackRank" in fields:
            inp["sortOrder"] = float(fields["Microsoft.VSTS.Common.StackRank"])
        if "Custom.Agent" in fields:
            inp["assigneeId"] = self._linear_viewer().get("id") if fields["Custom.Agent"] else None
        labels = None
        if "System.Tags" in fields:
            labels = [t.strip() for t in str(fields["System.Tags"] or "").split(";") if t.strip()]
        if "Custom.AutonomyLevel" in fields:
            labels = labels if labels is not None else [n for n in (it or {}).get("_linear", {}).get("labels", {})]
            labels = [l for l in labels if not l.lower().startswith("autonomy-")]
            if fields["Custom.AutonomyLevel"]:
                labels.append("autonomy-" + "-".join(str(fields["Custom.AutonomyLevel"]).lower().split()))
        if labels is not None:
            vorhanden = (it or {}).get("_linear", {}).get("labels", {})
            # Typ-Label bleibt erhalten, auch wenn die Tag-Liste es nicht nennt
            for typ_label in ("bug", "feature"):
                if typ_label in vorhanden and typ_label not in {l.lower() for l in labels}:
                    labels.append(typ_label)
            inp["labelIds"] = list(dict.fromkeys(self._label_id(team["id"], l) for l in labels))
        return inp

    def update_item(self, project, wid, fields, *, revision=None):
        it = self.item(project, wid)
        if revision is not None and str(it.get("rev")) != str(revision):
            raise RuntimeError(f"Linear {self._team_key(project)}-{wid}: rev geändert (412, Stand {it.get('rev')})")
        inp = self._eingabe(project, it, fields)
        if not inp:
            return it
        self._gql("""mutation IssueUpdate($id: String!, $input: IssueUpdateInput!) {
            issueUpdate(id: $id, input: $input) { success issue { id number updatedAt } } }""",
                  {"id": it["_linear"]["id"], "input": inp})
        if "stateId" in inp:
            self.projekt_status_nachziehen(it["_linear"]["id"])
        return self.item(project, wid)

    def projekt_status_nachziehen(self, issue_id):
        """Status des Linear-Projekts, zu dem das Issue gehört, aus den Status seiner Issues ableiten (nie Fehler werfen)."""
        try:
            d = self._gql("""query ProjektStand($id: String!) { issue(id: $id) { project { id status { type }
                issues(first: 250) { nodes { state { name type } } } } } }""", {"id": issue_id})
            pr = ((d.get("issue") or {}).get("project")) or None
            if not pr:
                return None
            aktuell = (pr.get("status") or {}).get("type") or "backlog"
            ziel = projekt_ziel([(i["state"]["name"], i["state"]["type"]) for i in pr["issues"]["nodes"]])
            if not ziel or aktuell == ziel or aktuell not in PROJEKT_RANG:
                return None
            if PROJEKT_RANG[ziel] < PROJEKT_RANG[aktuell] and aktuell != "completed":
                return None                       # nur vorwärts – außer ein fertiges Projekt bekommt neue Arbeit
            if not getattr(self, "_projekt_status", None):
                liste = self._gql("query ProjektStatusListe { projectStatuses { nodes { id type position } } }")
                self._projekt_status = {}
                for st in sorted(liste["projectStatuses"]["nodes"], key=lambda x: x.get("position") or 0):
                    self._projekt_status.setdefault(st["type"], st["id"])
            if ziel not in self._projekt_status:
                return None
            self._gql("""mutation ProjektUpdate($id: String!, $input: ProjectUpdateInput!) {
                projectUpdate(id: $id, input: $input) { success } }""",
                      {"id": pr["id"], "input": {"statusId": self._projekt_status[ziel]}})
            return ziel
        except Exception as e:  # noqa: BLE001 – Projekt-Status ist Komfort, nie Grund für einen Job-Fehler
            print(f"Linear: Projekt-Status nicht nachgezogen: {e}", file=sys.stderr)
            return None

    def create_item(self, project, typ, fields):
        key = self._team_key(project)
        team = self._team(key)
        fields = dict(fields)
        tags = [t.strip() for t in str(fields.pop("System.Tags", "") or "").split(";") if t.strip()]
        if typ == "Bug" and "bug" not in {t.lower() for t in tags}:
            tags.append("bug")
        if typ == "Feature" and "feature" not in {t.lower() for t in tags}:
            tags.append("feature")
        fields["System.Tags"] = "; ".join(tags)
        fields.setdefault("System.State", "New")
        inp = self._eingabe(project, None, fields)
        inp["teamId"] = team["id"]
        inp.setdefault("title", "(ohne Titel)")
        d = self._gql("""mutation IssueCreate($input: IssueCreateInput!) {
            issueCreate(input: $input) { success issue { id number identifier } } }""", {"input": inp})
        return self.item(project, int(d["issueCreate"]["issue"]["number"]))

    def set_tags(self, project, wid, add=(), remove=()):
        it = self.item(project, wid)
        vorhanden = it["_linear"]["labels"]
        weg = [vorhanden[r.lower()] for r in remove if r.lower() in vorhanden]
        dazu = [a for a in add if a.lower() not in vorhanden and a.lower() not in {r.lower() for r in remove}]
        if not weg and not dazu:
            return
        team_id = it["_linear"]["team_id"] or self._team(self._team_key(project))["id"]
        inp = {}
        if dazu:
            inp["addedLabelIds"] = list(dict.fromkeys(self._label_id(team_id, a) for a in dazu))
        if weg:
            inp["removedLabelIds"] = weg
        self._gql("""mutation IssueUpdate($id: String!, $input: IssueUpdateInput!) {
            issueUpdate(id: $id, input: $input) { success issue { id } } }""", {"id": it["_linear"]["id"], "input": inp})

    # ------------------------------------------------------------------ Kommentare, Anhänge
    def _kommentare_roh(self, project, wid):
        d = self._gql("""query Comments($id: String!) { issue(id: $id) { id comments(first: 100) {
            nodes { id body createdAt updatedAt user { id name displayName } } } } }""",
                      {"id": f"{self._team_key(project)}-{int(wid)}"})
        iss = d.get("issue") or {}
        return iss.get("id"), sorted((iss.get("comments") or {}).get("nodes") or [],
                                     key=lambda c: c.get("createdAt") or "", reverse=True)

    def comments(self, project, wid, top=20):
        _, roh = self._kommentare_roh(project, wid)
        return [{"id": c["id"], "text": c.get("body") or "", "createdBy": self._person(c.get("user")),
                 "createdDate": c.get("createdAt"), "modifiedDate": c.get("updatedAt")} for c in roh[:top]]

    def add_comment(self, project, wid, text_md):
        d = self._gql("""mutation CommentCreate($input: CommentCreateInput!) {
            commentCreate(input: $input) { success comment { id body createdAt } } }""",
                      {"input": {"issueId": f"{self._team_key(project)}-{int(wid)}",
                                 "body": self._agententext(project, text_md)}})
        c = d["commentCreate"]["comment"]
        return {"id": c["id"], "text": c["body"], "createdDate": c.get("createdAt")}

    def fortschritt_melden(self, project, wid, text_md):
        """Ein Kommentar je Issue (Marker), an Ort und Stelle aktualisiert; gleicher Text → kein Aufruf."""
        schluessel = f"{self._team_key(project)}-{int(wid)}"
        body = f"{FORTSCHRITT_MARKER}\n{self._agententext(project, text_md)}"
        pruef = hashlib.sha256(body.encode()).hexdigest()
        with hostlib.locked_json("linear_fortschritt") as st:
            e = st.get(schluessel) or {}
            if e.get("hash") == pruef and e.get("id"):
                return e["id"]
            cid = e.get("id")
            if not cid:
                _, roh = self._kommentare_roh(project, wid)
                cid = next((c["id"] for c in roh if FORTSCHRITT_MARKER in (c.get("body") or "")), None)
            if cid:
                try:
                    self._gql("""mutation CommentUpdate($id: String!, $input: CommentUpdateInput!) {
                        commentUpdate(id: $id, input: $input) { success comment { id } } }""",
                              {"id": cid, "input": {"body": body}})
                except RuntimeError:
                    cid = None          # Kommentar gelöscht → neu anlegen
            if not cid:
                d = self._gql("""mutation CommentCreate($input: CommentCreateInput!) {
                    commentCreate(input: $input) { success comment { id body createdAt } } }""",
                              {"input": {"issueId": schluessel, "body": body}})
                cid = d["commentCreate"]["comment"]["id"]
            st[schluessel] = {"id": cid, "hash": pruef, "zeit": time.time()}
            return cid

    def attach_file(self, project, wid, path, comment=""):
        """Datei bei Linear hochladen und als Anhang ans Issue hängen → Asset-URL."""
        path = Path(path)
        daten = path.read_bytes()
        typ = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif",
               ".txt": "text/plain", ".log": "text/plain", ".md": "text/markdown", ".json": "application/json",
               ".html": "text/html", ".pdf": "application/pdf"}.get(path.suffix.lower(), "application/octet-stream")
        d = self._gql("""mutation FileUpload($contentType: String!, $filename: String!, $size: Int!) {
            fileUpload(contentType: $contentType, filename: $filename, size: $size) { success
            uploadFile { uploadUrl assetUrl headers { key value } } } }""",
                      {"contentType": typ, "filename": path.name, "size": len(daten)})
        up = d["fileUpload"]["uploadFile"]
        kopf = {"Content-Type": typ, "Cache-Control": "public, max-age=31536000"}
        kopf.update({h["key"]: h["value"] for h in up.get("headers") or []})
        self._anfrage("PUT", up["uploadUrl"], kopf, daten)
        self._gql("""mutation AttachmentCreate($input: AttachmentCreateInput!) {
            attachmentCreate(input: $input) { success attachment { id url } } }""",
                  {"input": {"issueId": f"{self._team_key(project)}-{int(wid)}", "url": up["assetUrl"],
                             "title": path.name, "subtitle": (comment or "")[:250]}})
        return up["assetUrl"]

    # ------------------------------------------------------------------ Fachliche Abfragen
    def _nicht_feature(self, iss):
        labels = {l["name"].lower() for l in (iss.get("labels") or {}).get("nodes") or []}
        return "feature" not in labels and ("bug" in labels or not (iss.get("children") or {}).get("nodes"))

    _KURZ = "number sortOrder title labels(first: 50) { nodes { name } } children(first: 1) { nodes { id } }"

    def offene_item_ids(self, project):
        iss = self._issues({"team": {"key": {"eq": self._team_key(project)}},
                            "state": {"type": {"in": OFFENE_TYPEN}}}, felder=self._KURZ, seite=100)
        iss = [i for i in iss if self._nicht_feature(i)]
        return [int(i["number"]) for i in sorted(iss, key=lambda i: (float(i.get("sortOrder") or 0), i["number"]))]

    def erledigt_seit_ids(self, project, tage=1):
        heute = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
        seit = (heute - timedelta(days=int(tage))).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        iss = self._issues({"team": {"key": {"eq": self._team_key(project)}}, "completedAt": {"gte": seit}},
                           felder=self._KURZ, seite=100)
        return [int(i["number"]) for i in iss if self._nicht_feature(i)]

    def needs_human_ids(self, project):
        iss = self._issues({"team": {"key": {"eq": self._team_key(project)}},
                            "labels": {"some": {"name": {"eqIgnoreCase": "needs-human"}}},
                            "state": {"type": {"nin": ["completed", "canceled"]}}}, felder="number", seite=100)
        return [int(i["number"]) for i in iss]

    def geaendert_seit_ids(self, project, seit_iso):
        iss = self._issues({"team": {"key": {"eq": self._team_key(project)}}, "updatedAt": {"gte": seit_iso}},
                           felder=self._KURZ, seite=100)
        return [int(i["number"]) for i in iss if self._nicht_feature(i)]

    def offenes_item_mit_titel(self, project, titel):
        iss = self._issues({"team": {"key": {"eq": self._team_key(project)}}, "title": {"eq": self._ab(project, titel)},
                            "state": {"type": {"nin": ["completed", "canceled"]}}}, felder="number", seite=10, grenze=10)
        return int(iss[0]["number"]) if iss else None

    def feature_kinder_paare(self, project):
        """[(Feature-Nummer, Kind-Nummer)]: Eltern-Issues ohne Done/Canceled, Kinder ohne eigene Unter-Issues."""
        key = self._team_key(project)
        iss = self._issues({"team": {"key": {"eq": key}}, "parent": {"null": False}},
                           felder="number labels(first: 50) { nodes { name } } children(first: 1) { nodes { id } } "
                                  "parent { number team { key } state { type } }", seite=100)
        out = []
        for i in iss:
            e = i.get("parent") or {}
            if (e.get("team") or {}).get("key") != key or (e.get("state") or {}).get("type") in ("completed", "canceled"):
                continue
            if self._nicht_feature(i):
                out.append((int(e["number"]), int(i["number"])))
        return out

    def pr_verknuepfen(self, project, wid, repo_id, pr_id):
        repo = self._repo(project, repo_id)
        self._gql("""mutation AttachmentCreate($input: AttachmentCreateInput!) {
            attachmentCreate(input: $input) { success attachment { id url } } }""",
                  {"input": {"issueId": f"{self._team_key(project)}-{int(wid)}",
                             "url": f"https://github.com/{repo}/pull/{int(pr_id)}",
                             "title": f"Pull Request #{int(pr_id)}", "subtitle": repo}})

    def board_spalten(self, project, team=None, board=None):
        return "Linear.State", set(BOARD_SPALTEN)

    def board_spalte_setzen(self, project, wid, feld, spalte):
        it = self.item(project, wid)
        key = self._team_key(project)
        self._gql("""mutation IssueUpdate($id: String!, $input: IssueUpdateInput!) {
            issueUpdate(id: $id, input: $input) { success issue { id } } }""",
                  {"id": it["_linear"]["id"], "input": {"stateId": self._state_id(key, spalte)}})
        self.projekt_status_nachziehen(it["_linear"]["id"])

    def vorgaenger_link(self, project, nach, vor, kommentar=""):
        """vor blockiert nach (ADO: Dependency-Reverse an nach)."""
        key = self._team_key(project)
        self._gql("""mutation RelationCreate($input: IssueRelationCreateInput!) {
            issueRelationCreate(input: $input) { success } }""",
                  {"input": {"issueId": f"{key}-{int(vor)}", "relatedIssueId": f"{key}-{int(nach)}", "type": "blocks"}})

    def story_anlegen(self, project, titel, beschreibung_html, tags="agentic", verwandt=None, eltern_url=None):
        it = self.create_item(project, "User Story", {"System.Title": titel, "System.Description": beschreibung_html,
                                                       "System.Tags": tags})
        key = self._team_key(project)
        if verwandt:
            self._gql("""mutation RelationCreate($input: IssueRelationCreateInput!) {
                issueRelationCreate(input: $input) { success } }""",
                      {"input": {"issueId": f"{key}-{it['id']}", "relatedIssueId": f"{key}-{int(verwandt)}",
                                 "type": "related"}})
        if eltern_url:
            eltern = int(str(eltern_url).rstrip("/").rsplit("/", 1)[1].rsplit("-", 1)[-1])
            self._gql("""mutation IssueUpdate($id: String!, $input: IssueUpdateInput!) {
                issueUpdate(id: $id, input: $input) { success issue { id } } }""",
                      {"id": it["_linear"]["id"], "input": {"parentId": f"{key}-{eltern}"}})
        return it["id"]

    # ------------------------------------------------------------------ GitHub: Pull Requests
    def _pflicht(self, repo, pr_id):
        return set(hostlib.read_json("github_pflicht_reviewer").get(f"{repo.lower()}#{int(pr_id)}", []))

    def _zu_pr(self, repo, pr):
        status = {"OPEN": "active", "MERGED": "completed", "CLOSED": "abandoned"}.get(pr.get("state"), "active")
        if pr.get("mergeable") == "CONFLICTING" or pr.get("mergeStateStatus") == "DIRTY":
            merge = "conflicts"
        elif pr.get("mergeable") == "UNKNOWN":
            merge = "queued"
        else:
            merge = "succeeded"
        pflicht = self._pflicht(repo, pr["number"])
        reviewer = {}
        for r in (pr.get("reviewRequests") or {}).get("nodes") or []:
            rr = r.get("requestedReviewer") or {}
            rid = rr.get("login") or (rr.get("slug") and f"team:{rr['slug']}")
            if rid:
                reviewer[rid] = {"id": rid, "displayName": rr.get("name") or rid, "vote": 0}
        for r in (pr.get("latestOpinionatedReviews") or {}).get("nodes") or []:
            login = (r.get("author") or {}).get("login")
            if login:
                reviewer[login] = {"id": login, "displayName": login,
                                   "vote": {"APPROVED": 10, "CHANGES_REQUESTED": -10}.get(r.get("state"), 0)}
        for r in reviewer.values():
            r["isRequired"] = r["id"] in pflicht
        for login in pflicht - set(reviewer):
            reviewer[login] = {"id": login, "displayName": login, "vote": 0, "isRequired": True}
        auto = pr.get("autoMergeRequest")
        autor = pr.get("author") or {}
        return {"pullRequestId": int(pr["number"]), "title": pr.get("title") or "", "description": pr.get("body") or "",
                "status": status, "isDraft": bool(pr.get("isDraft")),
                "sourceRefName": f"refs/heads/{pr.get('headRefName')}", "targetRefName": f"refs/heads/{pr.get('baseRefName')}",
                "mergeStatus": merge, "createdBy": {"id": autor.get("login"), "displayName": autor.get("name") or autor.get("login")},
                "reviewers": list(reviewer.values()),
                "autoCompleteSetBy": {"id": ((auto.get("enabledBy") or {}).get("login"))} if auto else None,
                "lastMergeSourceCommit": {"commitId": pr.get("headRefOid")},
                "closedDate": pr.get("closedAt"), "creationDate": pr.get("createdAt"),
                "repository": {"id": repo, "name": repo}, "url": pr.get("url"),
                "_github": {"id": pr.get("id"), "mergeStateStatus": pr.get("mergeStateStatus")}}

    def _pr_roh(self, repo, pr_id):
        owner, name = repo.split("/", 1)
        d = self._ghql("query PR($owner: String!, $name: String!, $nr: Int!) { repository(owner: $owner, name: $name) "
                       "{ pullRequest(number: $nr) {" + PR_FELDER + "} } }", {"owner": owner, "name": name, "nr": int(pr_id)})
        pr = (d.get("repository") or {}).get("pullRequest")
        if not pr:
            raise RuntimeError(f"GitHub: PR {repo}#{pr_id} nicht gefunden")
        return pr

    def pr(self, project, repo_id, pr_id):
        repo = self._repo(project, repo_id)
        return self._zu_pr(repo, self._pr_roh(repo, pr_id))

    def _prs(self, repo, zustaende, basis=None, grenze=100):
        owner, name = repo.split("/", 1)
        d = self._ghql("query PRs($owner: String!, $name: String!, $states: [PullRequestState!], $base: String, "
                       "$first: Int!) { repository(owner: $owner, name: $name) { pullRequests(states: $states, "
                       "baseRefName: $base, first: $first, orderBy: {field: CREATED_AT, direction: DESC}) { nodes {"
                       + PR_FELDER + "} } } }",
                       {"owner": owner, "name": name, "states": zustaende, "base": basis, "first": grenze})
        return [self._zu_pr(repo, x) for x in ((d.get("repository") or {}).get("pullRequests") or {}).get("nodes") or []]

    def active_prs(self, project, repo_id):
        return self._prs(self._repo(project, repo_id), ["OPEN"], basis="main")

    def prs_alle(self, project, repo):
        return self._prs(self._repo(project, repo), ["OPEN", "MERGED", "CLOSED"])

    def pr_status_wert(self, project, pr_id):
        return self.pr(project, None, pr_id).get("status")

    def last_iteration(self, project, repo_id, pr_id):
        return self.pr(project, repo_id, pr_id)["lastMergeSourceCommit"]["commitId"]

    @staticmethod
    def _zu_status(s, sha):
        ctx = s.get("context") or ""
        genre, _, name = ctx.partition("/")
        beschr = s.get("description") or ""
        state = GH_ZU_STATUS.get(s.get("state"), s.get("state"))
        if state == "pending" and beschr.startswith(NOTSET_KENNUNG):
            state, beschr = "notSet", beschr[len(NOTSET_KENNUNG):]
        return {"id": s.get("id"), "iterationId": sha, "state": state, "description": beschr,
                "context": {"genre": genre if name else "", "name": name or ctx},
                "creationDate": s.get("created_at"), "createdBy": {"id": (s.get("creator") or {}).get("login")}}

    def pr_statuses(self, project, repo_id, pr_id):
        repo = self._repo(project, repo_id)
        sha = self.last_iteration(project, repo, pr_id)
        return [self._zu_status(s, sha) for s in self._gh_seiten(f"/repos/{repo}/commits/{sha}/statuses", grenze=300)]

    def post_status(self, project, repo_id, pr_id, name, state, description, iteration_id):
        repo = self._repo(project, repo_id)
        sha = iteration_id if isinstance(iteration_id, str) and re.fullmatch(r"[0-9a-f]{7,40}", iteration_id) \
            else self.last_iteration(project, repo, pr_id)
        beschr = (NOTSET_KENNUNG if state == "notSet" else "") + str(description or "")
        s = self._gh("POST", f"/repos/{repo}/statuses/{sha}",
                     {"state": STATUS_ZU_GH.get(state, "pending"), "context": f"bee-agent/{name}",
                      "description": beschr[:140]})
        return self._zu_status(s or {}, sha)

    def _eigene_status_gruen(self, repo, sha):
        neu = {}
        for s in sorted(self._gh_seiten(f"/repos/{repo}/commits/{sha}/statuses", grenze=300), key=lambda s: s.get("id") or 0):
            neu[s.get("context")] = s.get("state")
        return all(neu.get(c) == "success" for c in ERFORDERLICHE_CHECKS)

    def set_autocomplete(self, project, repo_id, pr_id):
        """GitHub-Auto-Merge (Squash). Ist der PR schon mergebar (Checks grün), lehnt GitHub Auto-Merge ab – dann direkt
        squash-mergen, aber nur, wenn bee-agent/ci und bee-agent/review auf dem Head grün sind (ohne Branch-Schutz
        wäre der PR sonst vor CI/Review „clean“)."""
        repo = self._repo(project, repo_id)
        roh = self._pr_roh(repo, pr_id)
        if roh.get("autoMergeRequest") or roh.get("state") != "OPEN":
            return self._zu_pr(repo, roh)
        try:
            self._ghql("""mutation AutoMerge($id: ID!) { enablePullRequestAutoMerge(input: {pullRequestId: $id,
                mergeMethod: SQUASH}) { pullRequest { number } } }""", {"id": roh["id"]})
            return self._zu_pr(repo, self._pr_roh(repo, pr_id))
        except RuntimeError as e:
            fehler = e
        roh = self._pr_roh(repo, pr_id)
        if roh.get("mergeStateStatus") in ("CLEAN", "UNSTABLE", "HAS_HOOKS") \
                and self._eigene_status_gruen(repo, roh["headRefOid"]):
            self._gh("PUT", f"/repos/{repo}/pulls/{int(pr_id)}/merge",
                     {"merge_method": "squash", "sha": roh["headRefOid"],
                      "commit_title": f"{roh.get('title', '')} (#{int(pr_id)})"[:250]})
            return self._zu_pr(repo, self._pr_roh(repo, pr_id))
        raise RuntimeError(f"Auto-Merge PR {repo}#{pr_id} nicht möglich: {fehler}")

    def pr_threads(self, project, repo_id, pr_id):
        """Review-Threads (mit Datei) und Kommentare oben am PR (ohne Datei) in ADO-Thread-Form."""
        repo = self._repo(project, repo_id)
        owner, name = repo.split("/", 1)
        d = self._ghql("""query Threads($owner: String!, $name: String!, $nr: Int!) { repository(owner: $owner, name: $name) {
            pullRequest(number: $nr) {
              reviewThreads(first: 100) { nodes { id isResolved isOutdated path
                comments(first: 50) { nodes { id databaseId body createdAt author { login ... on User { name } } } } } }
              comments(first: 100) { nodes { id databaseId body createdAt isMinimized
                author { login ... on User { name } } } } } } }""", {"owner": owner, "name": name, "nr": int(pr_id)})
        pr = (d.get("repository") or {}).get("pullRequest") or {}
        def kommentar(c):
            a = c.get("author") or {}
            return {"id": c.get("id"), "content": c.get("body") or "", "commentType": "text",
                    "author": {"id": a.get("login"), "displayName": a.get("name") or a.get("login")},
                    "publishedDate": c.get("createdAt")}
        out = []
        for t in (pr.get("reviewThreads") or {}).get("nodes") or []:
            cs = [kommentar(c) for c in (t.get("comments") or {}).get("nodes") or []]
            out.append({"id": t["id"], "status": "fixed" if t.get("isResolved") else "active", "isDeleted": False,
                        "threadContext": {"filePath": "/" + (t.get("path") or "").lstrip("/")}, "comments": cs,
                        "publishedDate": cs[0]["publishedDate"] if cs else None, "_art": "thread"})
        for c in (pr.get("comments") or {}).get("nodes") or []:
            k = kommentar(c)
            out.append({"id": c["id"], "status": "closed" if c.get("isMinimized") else "active", "isDeleted": False,
                        "threadContext": None, "comments": [k], "publishedDate": k["publishedDate"], "_art": "kommentar"})
        return out

    def _thread_art(self, thread_id):
        tid = str(thread_id)
        if tid.startswith("PRRT_"):
            return "thread"
        if tid.startswith("IC_"):
            return "kommentar"
        d = self._ghql("query Art($id: ID!) { node(id: $id) { __typename } }", {"id": tid})
        return "thread" if ((d.get("node") or {}).get("__typename") == "PullRequestReviewThread") else "kommentar"

    def set_thread_status(self, project, repo_id, pr_id, thread_id, status):
        art = self._thread_art(thread_id)
        offen = status in ("active", "pending")
        if art == "thread":
            if status == "wontFix":
                self.thread_antworten(project, repo_id, pr_id, thread_id, "Wird nicht umgesetzt (won't fix).")
            m = "unresolveReviewThread" if offen else "resolveReviewThread"
            self._ghql(f"mutation Status($id: ID!) {{ {m}(input: {{threadId: $id}}) {{ thread {{ id isResolved }} }} }}",
                       {"id": thread_id})
        elif offen:
            self._ghql("mutation Status($id: ID!) { unminimizeComment(input: {subjectId: $id}) "
                       "{ unminimizedComment { isMinimized } } }", {"id": thread_id})
        else:
            self._ghql("mutation Status($id: ID!) { minimizeComment(input: {subjectId: $id, classifier: RESOLVED}) "
                       "{ minimizedComment { isMinimized } } }", {"id": thread_id})
        return {"id": thread_id, "status": status}

    def thread_antworten(self, project, repo_id, pr_id, thread_id, text):
        body = self._agententext(project, text)
        if self._thread_art(thread_id) == "thread":
            self._ghql("""mutation Antwort($id: ID!, $body: String!) { addPullRequestReviewThreadReply(input:
                {pullRequestReviewThreadId: $id, body: $body}) { comment { id } } }""", {"id": thread_id, "body": body})
        else:           # Kommentare oben am PR haben keine Antworten: neuer Kommentar
            self._gh("POST", f"/repos/{self._repo(project, repo_id)}/issues/{int(pr_id)}/comments", {"body": body})

    def thread_anlegen(self, project, repo_id, pr_id, text, status="active"):
        c = self._gh("POST", f"/repos/{self._repo(project, repo_id)}/issues/{int(pr_id)}/comments",
                     {"body": self._agententext(project, text)}) or {}
        if status not in ("active", "pending") and c.get("node_id"):
            self.set_thread_status(project, repo_id, pr_id, c["node_id"], status)
        return {"id": c.get("node_id"), "status": status}

    def pr_anlegen(self, project, repo_id, quelle, ziel, titel, beschreibung, work_item=None, reviewer_pflicht=None):
        repo = self._repo(project, repo_id)
        text = self._ab(project, beschreibung or "")
        if work_item:
            ref = f"{self._team_key(project)}-{int(work_item)}"
            if ref not in text:
                text = f"{text}\n\nLinear: {ref}".strip()
        pr = self._gh("POST", f"/repos/{repo}/pulls", {"title": self._ab(project, titel), "head": quelle, "base": ziel,
                                                       "body": hostlib.kennzeichnen(text) if hostlib.KENNZEICHNUNG else text})
        nr = int(pr["number"])
        if work_item:
            self.pr_verknuepfen(project, work_item, repo, nr)
        if reviewer_pflicht:
            self.reviewer_setzen(project, repo, nr, reviewer_pflicht, 0, True)
        return nr

    def main_head(self, project, repo_id):
        r = self._gh("GET", f"/repos/{self._repo(project, repo_id)}/git/ref/heads/main") or {}
        return (r.get("object") or {}).get("sha")

    def pr_geaenderte_pfade(self, project, repo_id, pr_id):
        repo = self._repo(project, repo_id)
        return ["/" + f["filename"] for f in self._gh_seiten(f"/repos/{repo}/pulls/{int(pr_id)}/files")]

    def pr_mergen(self, project, repo_id, pr, nachricht):
        repo = self._repo(project, repo_id)
        nr = int(pr["pullRequestId"])
        self._gh("PUT", f"/repos/{repo}/pulls/{nr}/merge",
                 {"merge_method": "squash", "commit_title": self._ab(project, nachricht)[:250],
                  "sha": (pr.get("lastMergeSourceCommit") or {}).get("commitId")})
        branch = (pr.get("sourceRefName") or "").removeprefix("refs/heads/")
        if branch and branch != "main":         # wie ADO deleteSourceBranch; 404/422 = schon gelöscht
            self._gh("DELETE", f"/repos/{repo}/git/refs/heads/{urllib.parse.quote(branch)}", erlaubt=(404, 422))

    def reviewer_setzen(self, project, repo_id, pr_id, reviewer_id, vote, pflicht):
        """Review anfordern. Eine Stimme (vote 10 = Approve) lässt sich bei GitHub nicht im Namen eines Menschen setzen –
        vote wird nur bei 0 ausgewertet (vorhandene Zustimmung verwerfen, wenn erlaubt). „Pflicht“ führt der Host
        selbst (state/github_pflicht_reviewer.json); GitHub erzwingt sie nur über Branch-Schutz-Regeln."""
        repo = self._repo(project, repo_id)
        if vote == 0:
            for r in self._gh_seiten(f"/repos/{repo}/pulls/{int(pr_id)}/reviews", grenze=300):
                if (r.get("user") or {}).get("login") == reviewer_id and r.get("state") == "APPROVED":
                    self._gh("PUT", f"/repos/{repo}/pulls/{int(pr_id)}/reviews/{r['id']}/dismissals",
                             {"message": "Neuer Stand – bitte erneut prüfen.", "event": "DISMISS"},
                             erlaubt=(403, 404, 422))
        self._gh("POST", f"/repos/{repo}/pulls/{int(pr_id)}/requested_reviewers", {"reviewers": [reviewer_id]},
                 erlaubt=(422,))        # 422: Autor selbst oder schon geprüft
        with hostlib.locked_json("github_pflicht_reviewer") as st:
            s = set(st.get(f"{repo.lower()}#{int(pr_id)}", []))
            (s.add if pflicht else s.discard)(reviewer_id)
            st[f"{repo.lower()}#{int(pr_id)}"] = sorted(s)

    def reviewer_entfernen(self, project, repo_id, pr_id, reviewer_id):
        repo = self._repo(project, repo_id)
        self._gh("DELETE", f"/repos/{repo}/pulls/{int(pr_id)}/requested_reviewers", {"reviewers": [reviewer_id]},
                 erlaubt=(422,))
        with hostlib.locked_json("github_pflicht_reviewer") as st:
            st[f"{repo.lower()}#{int(pr_id)}"] = sorted(set(st.get(f"{repo.lower()}#{int(pr_id)}", [])) - {reviewer_id})

    def pr_work_items(self, project, repo_id, pr_id):
        """Issue-Nummern aus Branch, Titel und Beschreibung (TEAM-123, Groß/Klein egal), Branch zuerst."""
        pr = self.pr(project, repo_id, pr_id)
        muster = re.compile(r"(?<![A-Za-z0-9])" + re.escape(self._team_key(project)) + r"-(\d+)(?!\d)", re.I)
        out = []
        for text in (pr["sourceRefName"], pr["title"], pr["description"]):
            for m in muster.finditer(text or ""):
                if int(m.group(1)) not in out:
                    out.append(int(m.group(1)))
        return out

    # ------------------------------------------------------------------ Einrichtung (projekt-einrichten)
    def einrichten_team(self, team_key):
        """Workflow-Status und Labels im Linear-Team anlegen (fehlende ergänzen, nie löschen) → Zusammenfassung."""
        team = self._team(team_key, neu=True)
        out = {"team": team["key"], "status_angelegt": [], "status_vorhanden": [], "status_typ_abweichend": [],
               "status_manuell": [], "labels_angelegt": [], "labels_vorhanden": [], "labels_manuell": [],
               "workspace": self.workspace()}
        try:                                          # wer richtet ein? (Diagnose bei fehlenden Rechten)
            v = self._gql("query Ich { viewer { id name email admin teamMemberships(first: 100) { nodes { team { id } } } } }")["viewer"]
            out["eingerichtet_als"] = f"{v.get('name') or v.get('email')} ({'Admin' if v.get('admin') else 'kein Admin'})"
        except Exception:
            v = {}
        # Der Agent muss Mitglied des Teams sein, sonst darf er dort weder Status noch Labels anlegen und keine Issues
        # bearbeiten. Ein Admin-Key tritt nicht selbst bei – das wäre der Mensch, nicht der Agent.
        mitglied = {(m.get("team") or {}).get("id") for m in ((v.get("teamMemberships") or {}).get("nodes") or [])}
        if v.get("id") and not v.get("admin") and team["id"] not in mitglied:
            try:
                self._gql("""mutation Beitreten($u: String!, $t: String!) {
                    teamMembershipCreate(input: {userId: $u, teamId: $t}) { success } }""", {"u": v["id"], "t": team["id"]})
                out["team_beigetreten"] = True
            except RuntimeError as e:
                out["team_beitritt_fehler"] = str(e)[:200]
        nicht_erlaubt = lambda e: "not allowed" in str(e).lower() or "permission" in str(e).lower() or "forbidden" in str(e).lower()
        for pos, (name, typ, farbe, _) in enumerate(STATUS):
            s = team["states"].get(name.lower())
            if s:
                out["status_vorhanden"].append(name)
                if s.get("type") != typ:
                    out["status_typ_abweichend"].append(f"{name}: {s.get('type')} statt {typ}")
                continue
            try:
                d = self._gql("""mutation StateCreate($input: WorkflowStateCreateInput!) {
                    workflowStateCreate(input: $input) { success workflowState { id name type position } } }""",
                              {"input": {"teamId": team["id"], "name": name, "type": typ, "color": farbe,
                                         "position": float(pos)}})
            except RuntimeError as e:
                if not nicht_erlaubt(e):
                    raise
                out["status_manuell"].append({"name": name, "typ": typ})   # Linear lässt es nicht zu → Mensch legt an
                continue
            ws = d["workflowStateCreate"]["workflowState"]
            team["states"][ws["name"].lower()] = ws
            out["status_angelegt"].append(name)
        vorhanden = self._label_ids(team["id"], neu=True)
        for l in AGENTIC_LABELS:
            if l.lower() in vorhanden:
                out["labels_vorhanden"].append(l)
            else:
                try:
                    self._label_id(team["id"], l)
                    out["labels_angelegt"].append(l)
                except RuntimeError as e:
                    if not nicht_erlaubt(e):
                        raise
                    out["labels_manuell"].append(l)
        out.update(self.git_automatik_abschalten(team_key))
        return out

    def git_automatik_abschalten(self, team_key):
        """Linears GitHub-Automatik im Team abschalten (außer merge → Done). → {"automatik_aus": [...],
        "automatik_manuell": [...]} – manuell: fehlende Rechte, Mensch schaltet in Linear unter Team → Workflow ab."""
        out = {"automatik_aus": [], "automatik_manuell": []}
        team = self._team(team_key)
        d = self._gql("""query Auto($id: String!) { team(id: $id) { gitAutomationStates { nodes {
            id event state { name } } } } }""", {"id": team["id"]})
        for a in ((d.get("team") or {}).get("gitAutomationStates") or {}).get("nodes") or []:
            if a["event"] in GIT_AUTOMATIK_ERLAUBT:
                continue
            text = f"{a['event']} → {(a.get('state') or {}).get('name') or '–'}"
            try:
                self._gql("mutation Aus($id: String!) { gitAutomationStateDelete(id: $id) { success } }", {"id": a["id"]})
                out["automatik_aus"].append(text)
            except RuntimeError as e:
                if not any(w in str(e).lower() for w in ("not allowed", "permission", "forbidden")):
                    raise
                out["automatik_manuell"].append(text)
        return out

    def einrichten_repo(self, repo):
        """GitHub-Repo: Auto-Merge, Squash, Branch nach Merge löschen; Branch-Schutz main mit den Pflicht-Checks.
        Was mangels Rechten nicht geht, steht unter „fehlt“ (kein Abbruch)."""
        out = {"repo": repo, "gesetzt": [], "schon_da": [], "fehlt": []}
        st, r = self._gh("GET", f"/repos/{repo}", erlaubt=(403, 404))
        if st >= 400:
            out["fehlt"].append({"was": "Repo lesen", "grund": f"HTTP {st}"})
            return out
        soll = {"allow_auto_merge": True, "delete_branch_on_merge": True, "allow_squash_merge": True}
        fehlend = {k: v for k, v in soll.items() if (r or {}).get(k) is not v}
        out["schon_da"] += [k for k in soll if k not in fehlend]
        if fehlend:
            st, r2 = self._gh("PATCH", f"/repos/{repo}", fehlend, erlaubt=(403, 404, 422))
            for k in fehlend:
                if st < 400 and (r2 or {}).get(k, fehlend[k]) is fehlend[k]:
                    out["gesetzt"].append(k)
                else:
                    out["fehlt"].append({"was": k, "grund": f"HTTP {st}" if st >= 400 else "von GitHub nicht übernommen"})
        st, schutz = self._gh("GET", f"/repos/{repo}/branches/main/protection", erlaubt=(403, 404))
        if st == 404 and "not protected" in json.dumps(schutz or {}).lower():
            st, js = self._gh("PUT", f"/repos/{repo}/branches/main/protection",
                              {"required_status_checks": {"strict": False, "contexts": ERFORDERLICHE_CHECKS},
                               "enforce_admins": False, "required_pull_request_reviews": None, "restrictions": None},
                              erlaubt=(403, 404, 422))
            if st < 400:
                out["gesetzt"].append("branch_schutz_main")
            else:
                out["fehlt"].append({"was": "branch_schutz_main", "grund": f"HTTP {st}: {str((js or {}).get('message'))[:120]}"})
        elif st >= 400:
            out["fehlt"].append({"was": "branch_schutz_main", "grund": f"HTTP {st} (Admin-Recht nötig?): "
                                                                       f"{str((schutz or {}).get('message'))[:120]}"})
        else:
            vorhanden = set(((schutz or {}).get("required_status_checks") or {}).get("contexts") or [])
            if not (schutz or {}).get("required_status_checks"):
                st, js = self._gh("PATCH", f"/repos/{repo}/branches/main/protection/required_status_checks",
                                  {"strict": False, "contexts": ERFORDERLICHE_CHECKS}, erlaubt=(403, 404, 422))
            elif set(ERFORDERLICHE_CHECKS) - vorhanden:
                st, js = self._gh("POST", f"/repos/{repo}/branches/main/protection/required_status_checks/contexts",
                                  {"contexts": sorted(set(ERFORDERLICHE_CHECKS) - vorhanden)}, erlaubt=(403, 404, 422))
            else:
                out["schon_da"].append("pflicht_checks")
                return out
            if st < 400:
                out["gesetzt"].append("pflicht_checks")
            else:
                out["fehlt"].append({"was": "pflicht_checks", "grund": f"HTTP {st}: {str((js or {}).get('message'))[:120]}"})
        return out
