"""Linear + GitHub als Tracker (TRACKER.md): ADO-förmige Daten aus einer nachgebildeten Linear-/GitHub-API (ohne Netz).
Zustände lesen/schreiben, Labels (inkl. Anlegen), Akzeptanzkriterien-Abschnitt, Beziehungen, Rangfolge, PR-Form,
Status, Threads, Fortschrittskommentar, AB#-Umschreibung, Einrichtung, tracker_client() und das Kommando flow."""
import importlib.machinery
import importlib.util
import io
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, sys.argv[1])
import hostlib
import linear_github as LG

STATUS = [("Backlog", "backlog"), ("Ready for Agent", "unstarted"), ("Planning", "started"), ("Planned", "started"),
          ("In Development", "started"), ("In Review", "started"), ("Pull Request", "started"), ("Done", "completed"),
          ("Canceled", "canceled")]


class Fake:
    """Linear (GraphQL) und GitHub (REST + GraphQL) im Speicher. Aufrufe landen in self.log."""

    def __init__(s, status=STATUS):
        s.mitglied = []
        s.log = []
        s.states = {f"S{i}": {"id": f"S{i}", "name": n, "type": t, "position": i} for i, (n, t) in enumerate(status)}
        s.labels = {"L1": "agentic", "L2": "bug", "L3": "expedite"}
        s.issues, s.relations, s.attachments, s.comments = {}, [], [], []
        s.n = 0
        s.uhr = 0
        # GitHub
        s.prs = {}
        s.statuses = []        # (sha, dict)
        s.threads = []         # Review-Threads {id, pr, isResolved, path, comments}
        s.pr_comments = []     # {id, pr, body, isMinimized, author}
        s.gh_rest = []
        s.repo = {"allow_auto_merge": False, "delete_branch_on_merge": True, "allow_squash_merge": True}
        s.schutz = None
        s.automerge_fehler = None
        s.fehler_folge = []    # vorgegebene Statuscodes für die nächsten Aufrufe (Wiederholung)
        s.automatik = [{"id": "G1", "event": "start", "state": {"name": "In Progress"}},
                       {"id": "G2", "event": "review", "state": {"name": "In Review"}},
                       {"id": "G3", "event": "merge", "state": {"name": "Done"}}]
        s.automatik_verboten = False
        s.projekte = {}        # Projekt-ID → Statustyp; Issue-Feld „projekt“
        s.projekt_updates = []

    def zeit(s):
        s.uhr += 1
        # heutiges Datum: erledigt_seit_ids vergleicht mit dem echten „heute“ (festes Datum ließ den Test ab dem 29.11. scheitern)
        return f"{__import__('datetime').date.today():%Y-%m-%d}T10:{s.uhr // 60:02d}:{s.uhr % 60:02d}.000Z"

    def issue_neu(s, title, state="Backlog", labels=(), sortOrder=0.0, description="", parent=None):
        s.n += 1
        sid = next(k for k, v in s.states.items() if v["name"] == state)
        lids = [next(k for k, v in s.labels.items() if v == l) for l in labels]
        s.issues[s.n] = {"id": f"uuid-{s.n}", "number": s.n, "title": title, "description": description,
                         "sortOrder": sortOrder, "stateId": sid, "labelIds": lids, "parent": parent,
                         "assignee": None, "createdAt": s.zeit(), "updatedAt": s.zeit(), "completedAt": None}
        return s.n

    def _nr(s, ident):
        ident = str(ident)
        if ident.startswith("uuid-"):
            return int(ident[5:])
        return int(ident.rsplit("-", 1)[1])

    def node(s, nr):
        i = s.issues[nr]
        st = s.states[i["stateId"]]
        team = {"id": "T1", "key": "WEB"}
        def kurz(n):
            return {"number": n, "team": {"key": "WEB"}, "state": {"type": s.states[s.issues[n]["stateId"]]["type"]}}
        return {**{k: i[k] for k in ("id", "number", "title", "description", "sortOrder", "createdAt", "updatedAt",
                                     "completedAt", "assignee")},
                "identifier": f"WEB-{nr}", "priority": 0, "url": f"https://linear.app/x/issue/WEB-{nr}",
                "startedAt": None, "canceledAt": None, "state": dict(st), "team": team,
                "labels": {"nodes": [{"id": l, "name": s.labels[l]} for l in i["labelIds"]]},
                "parent": kurz(i["parent"]) if i["parent"] else None,
                "children": {"nodes": [kurz(n) for n, x in s.issues.items() if x["parent"] == nr]},
                "relations": {"nodes": [{"id": "r", "type": t, "relatedIssue": kurz(b)} for a, b, t in s.relations if a == nr]},
                "inverseRelations": {"nodes": [{"id": "r", "type": t, "issue": kurz(a)} for a, b, t in s.relations if b == nr]},
                "attachments": {"nodes": [{"id": "a", "url": u, "title": t} for n, u, t in s.attachments if n == nr]},
                "history": {"nodes": []}}

    def passt(s, nr, f):
        i, st = s.issues[nr], s.states[s.issues[nr]["stateId"]]
        if "number" in f and nr not in [int(x) for x in f["number"]["in"]]:
            return False
        if "state" in f:
            if "name" in f["state"] and st["name"] not in f["state"]["name"]["in"]:
                return False
            if "type" in f["state"] and st["type"] in f["state"]["type"].get("nin", []):
                return False
            if "type" in f["state"] and "in" in f["state"]["type"] and st["type"] not in f["state"]["type"]["in"]:
                return False
        if "labels" in f and f["labels"]["some"]["name"]["eqIgnoreCase"].lower() not in \
                [s.labels[l].lower() for l in i["labelIds"]]:
            return False
        if "title" in f and i["title"] != f["title"]["eq"]:
            return False
        if "updatedAt" in f and i["updatedAt"] < f["updatedAt"]["gte"]:
            return False
        if "completedAt" in f and not (i["completedAt"] and i["completedAt"] >= f["completedAt"]["gte"]):
            return False
        if "parent" in f and not i["parent"]:
            return False
        return True

    def linear(s, op, v):
        if op == "Viewer":
            return {"viewer": {"id": "U-agent", "name": "Agent", "displayName": "agent"}}
        if op == "Ich":
            return {"viewer": {"id": "U-agent", "name": "Agent", "admin": False,
                               "teamMemberships": {"nodes": [{"team": {"id": x}} for x in s.mitglied]}}}
        if op == "Beitreten":
            assert v == {"u": "U-agent", "t": "T1"}
            s.mitglied.append("T1")
            return {"teamMembershipCreate": {"success": True}}
        if op == "Workspace":
            return {"organization": {"urlKey": "beispiel"}}
        if op == "Team":
            return {"teams": {"nodes": [{"id": "T1", "key": "WEB", "name": "Team",
                                         "states": {"nodes": list(s.states.values())}}]}}
        if op == "Labels":
            return {"issueLabels": {"nodes": [{"id": k, "name": n, "isGroup": False} for k, n in s.labels.items()],
                                    "pageInfo": {"hasNextPage": False}}}
        if op == "LabelCreate":
            k = f"L{len(s.labels) + 1}"
            s.labels[k] = v["input"]["name"]
            assert v["input"]["teamId"] == "T1"
            return {"issueLabelCreate": {"success": True, "issueLabel": {"id": k, "name": v["input"]["name"]}}}
        if op == "ProjektStand":
            i = s.issues[s._nr(v["id"])]
            pid = i.get("projekt")
            if not pid:
                return {"issue": {"project": None}}
            return {"issue": {"project": {"id": pid, "status": {"type": s.projekte[pid]}, "issues": {"nodes": [
                {"state": {k: s.states[x["stateId"]][k] for k in ("name", "type")}}
                for x in s.issues.values() if x.get("projekt") == pid]}}}}
        if op == "ProjektStatusListe":
            return {"projectStatuses": {"nodes": [{"id": f"PS-{t}", "type": t, "position": n} for n, t in
                                                  enumerate(["backlog", "planned", "started", "paused", "completed", "canceled"])]}}
        if op == "ProjektUpdate":
            s.projekt_updates.append(v["input"]["statusId"])
            s.projekte[v["id"]] = v["input"]["statusId"][3:]
            return {"projectUpdate": {"success": True}}
        if op == "Auto":
            assert v["id"] == "T1"
            return {"team": {"gitAutomationStates": {"nodes": [dict(a) for a in s.automatik]}}}
        if op == "Aus":
            if s.automatik_verboten:
                raise RuntimeError("Linear: You are not allowed to take this action")
            s.automatik = [a for a in s.automatik if a["id"] != v["id"]]
            return {"gitAutomationStateDelete": {"success": True}}
        if op == "StateCreate":
            k = f"S{len(s.states)}"
            s.states[k] = {"id": k, "name": v["input"]["name"], "type": v["input"]["type"], "position": 0}
            return {"workflowStateCreate": {"success": True, "workflowState": s.states[k]}}
        if op == "Issue":
            return {"issue": s.node(s._nr(v["id"])) if s._nr(v["id"]) in s.issues else None}
        if op == "Issues":
            f = v["filter"]
            assert f["team"]["key"]["eq"] == "WEB"
            return {"issues": {"nodes": [s.node(n) for n in s.issues if s.passt(n, f)],
                               "pageInfo": {"hasNextPage": False}}}
        if op == "IssueUpdate":
            i = s.issues[s._nr(v["id"])]
            inp = v["input"]
            for k in ("title", "description", "sortOrder", "stateId"):
                if k in inp:
                    i[k] = inp[k]
            if "labelIds" in inp:
                i["labelIds"] = list(inp["labelIds"])
            i["labelIds"] = [l for l in i["labelIds"] if l not in inp.get("removedLabelIds", [])] + \
                            [l for l in inp.get("addedLabelIds", []) if l not in i["labelIds"]]
            if "assigneeId" in inp:
                i["assignee"] = {"id": inp["assigneeId"], "name": "Agent", "displayName": "agent"} if inp["assigneeId"] else None
            if "parentId" in inp:
                i["parent"] = s._nr(inp["parentId"])
            if s.states[i["stateId"]]["type"] == "completed" and not i["completedAt"]:
                i["completedAt"] = s.zeit()
            i["updatedAt"] = s.zeit()
            return {"issueUpdate": {"success": True, "issue": {"id": i["id"], "number": i["number"]}}}
        if op == "IssueCreate":
            inp = v["input"]
            nr = s.issue_neu(inp["title"], description=inp.get("description", ""))
            i = s.issues[nr]
            i["labelIds"] = list(inp.get("labelIds", []))
            i["stateId"] = inp.get("stateId", i["stateId"])
            return {"issueCreate": {"success": True, "issue": {"id": i["id"], "number": nr, "identifier": f"WEB-{nr}"}}}
        if op == "RelationCreate":
            inp = v["input"]
            s.relations.append((s._nr(inp["issueId"]), s._nr(inp["relatedIssueId"]), inp["type"]))
            return {"issueRelationCreate": {"success": True}}
        if op == "AttachmentCreate":
            inp = v["input"]
            s.attachments.append((s._nr(inp["issueId"]), inp["url"], inp["title"]))
            return {"attachmentCreate": {"success": True, "attachment": {"id": "a", "url": inp["url"]}}}
        if op == "Comments":
            nr = s._nr(v["id"])
            return {"issue": {"id": f"uuid-{nr}", "comments": {"nodes": [dict(c) for c in s.comments if c["nr"] == nr]}}}
        if op == "CommentCreate":
            c = {"id": f"C{len(s.comments) + 1}", "nr": s._nr(v["input"]["issueId"]), "body": v["input"]["body"],
                 "createdAt": s.zeit(), "updatedAt": None, "user": {"id": "U-agent", "name": "Agent", "displayName": "agent"}}
            s.comments.append(c)
            return {"commentCreate": {"success": True, "comment": c}}
        if op == "CommentUpdate":
            c = next(c for c in s.comments if c["id"] == v["id"])
            c["body"] = v["input"]["body"]
            return {"commentUpdate": {"success": True, "comment": {"id": c["id"]}}}
        raise AssertionError(f"Linear-Operation {op} unbekannt")

    def pr_node(s, nr):
        p = s.prs[nr]
        return dict(p)

    def github_ql(s, op, v):
        if op == "PR":
            return {"repository": {"pullRequest": s.pr_node(v["nr"]) if v["nr"] in s.prs else None}}
        if op == "PRs":
            nodes = [s.pr_node(n) for n, p in sorted(s.prs.items(), reverse=True)
                     if p["state"] in v["states"] and (not v.get("base") or p["baseRefName"] == v["base"])]
            return {"repository": {"pullRequests": {"nodes": nodes}}}
        if op == "AutoMerge":
            if s.automerge_fehler:
                return None
            p = next(p for p in s.prs.values() if p["id"] == v["id"])
            p["autoMergeRequest"] = {"enabledBy": {"login": "agent-bot"}}
            return {"enablePullRequestAutoMerge": {"pullRequest": {"number": p["number"]}}}
        if op == "Threads":
            return {"repository": {"pullRequest": {
                "reviewThreads": {"nodes": [t for t in s.threads if t["pr"] == v["nr"]]},
                "comments": {"nodes": [c for c in s.pr_comments if c["pr"] == v["nr"]]}}}}
        if op == "Status":
            t = next((t for t in s.threads if t["id"] == v["id"]), None)
            if t:
                t["isResolved"] = "unresolve" not in s._letzte_query
            else:
                c = next(c for c in s.pr_comments if c["id"] == v["id"])
                c["isMinimized"] = "unminimize" not in s._letzte_query
            return {}
        if op == "Antwort":
            t = next(t for t in s.threads if t["id"] == v["id"])
            t["comments"]["nodes"].append({"id": "x", "body": v["body"], "author": {"login": "agent-bot"}, "createdAt": "z"})
            return {}
        raise AssertionError(f"GitHub-Operation {op} unbekannt")

    def __call__(s, method, url, headers, body):
        if s.fehler_folge:
            return s.fehler_folge.pop(0), {"message": "später"}
        op = None
        if isinstance(body, dict) and "query" in body:
            s._letzte_query = body["query"]
            op = re.match(r"\s*(?:query|mutation)\s+(\w+)", body["query"]).group(1)
        s.log.append((method, url, op, body))
        if url == LG.LINEAR_URL:
            assert headers["Authorization"] == "lin-key"
            return 200, {"data": s.linear(op, body["variables"])}
        assert headers["Authorization"] == "Bearer gh-token", headers
        if url.endswith("/graphql"):
            d = s.github_ql(op, body["variables"])
            if d is None:
                return 200, {"errors": [{"message": s.automerge_fehler}]}
            return 200, {"data": d}
        pfad = url.removeprefix(LG.GITHUB_API)
        s.gh_rest.append((method, pfad, body))
        if pfad == "/user":
            return 200, {"login": "agent-bot", "name": "Agent Bot"}
        m = re.match(r"/repos/acme/app/commits/(\w+)/statuses", pfad)
        if m:
            return 200, [st for sha, st in reversed(s.statuses) if sha == m.group(1)]
        m = re.match(r"/repos/acme/app/statuses/(\w+)$", pfad)
        if m:
            st = {"id": len(s.statuses) + 100, **body}
            s.statuses.append((m.group(1), st))
            return 201, st
        m = re.match(r"/repos/acme/app/pulls/(\d+)/merge$", pfad)
        if m:
            s.prs[int(m.group(1))]["state"] = "MERGED"
            return 200, {"merged": True}
        if pfad == "/repos/acme/app/pulls" and method == "POST":
            n = max(s.prs or [0]) + 1
            s.prs[n] = pr_roh(n, body["head"], title=body["title"], body=body["body"])
            return 201, {"number": n}
        if re.match(r"/repos/acme/app/issues/\d+/comments", pfad):
            c = {"id": f"IC_{len(s.pr_comments) + 1}", "pr": int(pfad.split("/")[5]), "body": body["body"],
                 "isMinimized": False, "author": {"login": "agent-bot"}, "createdAt": "z"}
            s.pr_comments.append(c)
            return 201, {"node_id": c["id"]}
        if re.match(r"/repos/acme/app/pulls/\d+/files", pfad):
            return 200, [{"filename": "src/a.py"}, {"filename": "specs/api/x.yaml"}]
        if pfad == "/repos/acme/app/git/ref/heads/main":
            return 200, {"object": {"sha": "mainsha"}}
        if re.match(r"/repos/acme/app/pulls/\d+/(requested_reviewers|reviews)", pfad):
            return 200, []
        if pfad == "/repos/acme/app" and method == "GET":
            return 200, dict(s.repo)
        if pfad == "/repos/acme/app" and method == "PATCH":
            s.repo.update(body)
            return 200, dict(s.repo)
        if pfad == "/repos/acme/app/branches/main/protection":
            if method == "GET":
                return (200, s.schutz) if s.schutz else (404, {"message": "Branch not protected"})
            s.schutz = {"required_status_checks": {"contexts": body["required_status_checks"]["contexts"]}}
            return 200, s.schutz
        if pfad.startswith("/repos/acme/app/git/refs/heads/"):
            return 204, None
        raise AssertionError(f"GitHub {method} {pfad} unbekannt")


def pr_roh(n, branch, title="PR", body="", state="OPEN", mergeable="MERGEABLE", msst="BLOCKED", sha="abc1234", **k):
    return {"id": f"PR_{n}", "number": n, "title": title, "body": body, "url": f"https://github.com/acme/app/pull/{n}",
            "isDraft": False, "state": state, "createdAt": "2026-11-27T09:00:00Z", "closedAt": None, "mergedAt": None,
            "headRefName": branch, "headRefOid": sha, "baseRefName": "main", "mergeable": mergeable,
            "mergeStateStatus": msst, "author": {"login": "agent-bot", "name": "Agent Bot"}, "autoMergeRequest": None,
            "reviewRequests": {"nodes": [{"requestedReviewer": {"login": "alex", "name": "Alex"}}]},
            "latestOpinionatedReviews": {"nodes": []}, **k}


PROJ = [{"project": "app", "linear_team": "WEB", "repo": "acme/app", "repo_id": "acme/app"}]


def neu(fake=None):
    fake = fake or Fake()
    return LG.LinearGitHub(projekte=PROJ, http=fake, linear_key="lin-key", github_token="gh-token",
                           schlafen=lambda s: None), fake


# ---------------------------------------------------------------- Zustände lesen
c, f = neu()
for name, _ in STATUS:
    f.issue_neu(f"Issue {name}", state=name)
erwartet = ["New", "Ready for Agent", "Planning", "Active", "Active", "In Review", "In Review", "Closed", "Removed"]
assert [c.item("app", n)["fields"]["System.State"] for n in range(1, 10)] == erwartet
it = c.item("app", 5)
assert it["id"] == 5 and it["rev"] and it["fields"]["Linear.State"] == "In Development"
assert it["fields"]["System.WorkItemType"] == "User Story" and it["fields"]["Custom.AutonomyLevel"] == "Autonomous"
# fremder Status nach Typ: „Todo“ (unstarted) ist keine Freigabe
f2 = Fake(STATUS + [("Todo", "unstarted"), ("In Progress", "started")])
c2, _ = neu(f2)
f2.issue_neu("a", state="Todo"); f2.issue_neu("b", state="In Progress")
assert [c2.item("app", n)["fields"]["System.State"] for n in (1, 2)] == ["New", "Active"]

# ---------------------------------------------------------------- Zustände schreiben
c.update_item("app", 2, {"System.State": "Active"})
assert c.item("app", 2)["fields"]["Linear.State"] == "Planned"
c.update_item("app", 5, {"System.State": "Active"})                 # steht in In Development → bleibt
assert c.item("app", 5)["fields"]["Linear.State"] == "In Development"
c.update_item("app", 7, {"System.State": "In Review"})              # steht in Pull Request → bleibt
assert c.item("app", 7)["fields"]["Linear.State"] == "Pull Request"
for ado, lin in [("New", "Backlog"), ("Ready for Agent", "Ready for Agent"), ("Planning", "Planning"),
                 ("In Review", "In Review"), ("Closed", "Done"), ("Removed", "Canceled"), ("In Development", "In Development")]:
    c.update_item("app", 1, {"System.State": ado})
    assert c.item("app", 1)["fields"]["Linear.State"] == lin, (ado, lin)
assert c.board_spalten("app", "x", "y") == ("Linear.State", {"Planned", "In Development", "Pull Request"})
c.board_spalte_setzen("app", 2, "Linear.State", "In Development")
assert c.item("app", 2)["fields"]["Linear.State"] == "In Development"
# Revision: veralteter Stand → Fehler wie ADO (412)
alt = c.item("app", 3)["rev"]
c.update_item("app", 3, {"System.Title": "neu"})
try:
    c.update_item("app", 3, {"System.State": "Closed"}, revision=alt)
    raise AssertionError("rev-Prüfung fehlt")
except RuntimeError as e:
    assert "rev" in str(e)
c.update_item("app", 3, {"Microsoft.VSTS.Common.StackRank": 1010})
assert f.issues[3]["sortOrder"] == 1010.0 and c.item("app", 3)["fields"]["Microsoft.VSTS.Common.StackRank"] == 1010.0

# ---------------------------------------------------------------- Tags ↔ Labels (inkl. Anlegen)
c, f = neu()
f.issue_neu("x", labels=["agentic"])
c.set_tags("app", 1, add=["needs-human", "Expedite"], remove=["agentic"])
assert hostlib.tags_of(c.item("app", 1)) == ["expedite", "needs-human"] or \
    set(hostlib.tags_of(c.item("app", 1))) == {"expedite", "needs-human"}
assert "needs-human" in f.labels.values()                            # neu angelegt
anz = sum(1 for x in f.log if x[2] == "LabelCreate")
c.set_tags("app", 1, add=["needs-human"])                            # nichts zu tun → kein Update, kein neues Label
assert sum(1 for x in f.log if x[2] == "LabelCreate") == anz
assert f.log[-1][2] == "Issue"
c.update_item("app", 1, {"System.Tags": "agentic; model:opus", "Custom.AutonomyLevel": "Human Only"})
tags = set(hostlib.tags_of(c.item("app", 1)))
assert tags == {"agentic", "model:opus", "autonomy-human-only"}, tags
assert c.item("app", 1)["fields"]["Custom.AutonomyLevel"] == "Human Only"
# Bug-Label bleibt bei Tag-Ersatz erhalten, bestimmt den Typ
f.issue_neu("bug", labels=["bug"])
c.update_item("app", 2, {"System.Tags": "agentic"})
assert c.item("app", 2)["fields"]["System.WorkItemType"] == "Bug"

# ---------------------------------------------------------------- Akzeptanzkriterien ↔ Abschnitt
c, f = neu()
f.issue_neu("ak", description="Text oben\n\n## Akzeptanzkriterien\n\n- AC1\n- AC2\n\n## Notizen\nn")
fl = c.item("app", 1)["fields"]
assert fl["Microsoft.VSTS.Common.AcceptanceCriteria"] == "- AC1\n- AC2"
assert "AC1" not in fl["System.Description"] and "Text oben" in fl["System.Description"] and "## Notizen" in fl["System.Description"]
c.update_item("app", 1, {"Microsoft.VSTS.Common.AcceptanceCriteria": "<b>neu</b> AC3"})
fl = c.item("app", 1)["fields"]
assert fl["Microsoft.VSTS.Common.AcceptanceCriteria"] == "**neu** AC3" and "Text oben" in fl["System.Description"]
c.update_item("app", 1, {"System.Description": "<p>Ganz neu</p>"})          # Kriterien bleiben erhalten
fl = c.item("app", 1)["fields"]
assert fl["System.Description"] == "Ganz neu" and fl["Microsoft.VSTS.Common.AcceptanceCriteria"] == "**neu** AC3"
assert LG.abschnitt_lesen("ohne", LG.AK_KOPF) == ("ohne", "")

# ---------------------------------------------------------------- Beziehungen, Anlegen, PR-Verknüpfung
c, f = neu()
for t in ("a", "b", "c", "feature"):
    f.issue_neu(t)
c.vorgaenger_link("app", 2, 1, "weil")                                 # 1 blockiert 2
f.issues[2]["parent"] = 4
f.relations.append((2, 3, "related"))
c.pr_verknuepfen("app", 2, "acme/app", 42)
it2 = c.item("app", 2)
rels = {(r["rel"], r["url"].rsplit("/", 1)[1]) for r in it2["relations"] if r["rel"] != "ArtifactLink"}
# URL endet auf die reine Nummer (…/WEB/1) – so liest sie der Dispatcher (27.11.: …/WEB-1 legte die Abfrage lahm)
assert ("System.LinkTypes.Dependency-Reverse", "1") in rels and ("System.LinkTypes.Hierarchy-Reverse", "4") in rels
assert ("System.LinkTypes.Related", "3") in rels
assert all("/WEB/" in r["url"] for r in it2["relations"] if r["rel"] != "ArtifactLink")
# Dispatcher liest die Nummer am URL-Ende als int → muss eine reine Zahl sein
for r in it2["relations"]:
    if r["rel"].startswith("System.LinkTypes"):
        assert r["url"].rsplit("/", 1)[1].split("-")[-1].isdigit()
assert hostlib.linked_pr_ids(it2, "acme/app") == [42] and hostlib.linked_pr_ids(it2, "acme/anders") == []
assert ("System.LinkTypes.Dependency-Forward", "2") in {(r["rel"], r["url"].rsplit("/", 1)[1]) for r in c.item("app", 1)["relations"]}
assert c.item("app", 4)["fields"]["System.WorkItemType"] == "Feature"
assert c.feature_kinder_paare("app") == [(4, 2)]
neu_id = c.story_anlegen("app", "Folge zu AB#2", "<p>Siehe AB#2</p>", tags="agentic; agent-vorschlag", verwandt=2,
                         eltern_url="https://linear.app/_/issue/WEB-4")
assert f.issues[neu_id]["title"] == "Folge zu WEB-2" and "Siehe WEB-2" in f.issues[neu_id]["description"]
assert (neu_id, 2, "related") in f.relations and f.issues[neu_id]["parent"] == 4
bug = c.create_item("app", "Bug", {"System.Title": "main rot", "System.Tags": "agentic; expedite",
                                   "Microsoft.VSTS.TCM.ReproSteps": "<pre>log</pre>",
                                   "Microsoft.VSTS.Common.AcceptanceCriteria": "- AC1"})
assert bug["fields"]["System.WorkItemType"] == "Bug" and bug["fields"]["System.State"] == "New"
assert bug["fields"]["Microsoft.VSTS.Common.AcceptanceCriteria"] == "- AC1" and "log" in bug["fields"]["Microsoft.VSTS.TCM.ReproSteps"]
assert {"agentic", "expedite", "bug"} <= set(hostlib.tags_of(bug))
assert c.offenes_item_mit_titel("app", "main rot") == bug["id"] and c.offenes_item_mit_titel("app", "gibt es nicht") is None

# ---------------------------------------------------------------- Abfragen: offene Items nach sortOrder
c, f = neu()
f.issue_neu("drei", state="In Development", sortOrder=30)
f.issue_neu("eins", state="Backlog", sortOrder=-5)
f.issue_neu("fertig", state="Done", sortOrder=1)
f.issue_neu("zwei", state="Pull Request", sortOrder=10)
f.issue_neu("feature", state="Planned", sortOrder=0)
f.issue_neu("kind", state="Ready for Agent", sortOrder=20, parent=5)
f.issue_neu("weg", state="Canceled", sortOrder=0)
assert c.offene_item_ids("app") == [2, 4, 6, 1], c.offene_item_ids("app")
# fremder Status (Linears „In Progress“, z. B. durch die GitHub-Automatik) bleibt offen und sichtbar
f.states["SX"] = {"id": "SX", "name": "In Progress", "type": "started", "position": 99}
f.issues[3]["stateId"] = "SX"
assert c.offene_item_ids("app") == [2, 3, 4, 6, 1], c.offene_item_ids("app")
assert LG.fremder_status("In Progress") and LG.fremder_status("Todo") and not LG.fremder_status("pull request")
assert not LG.fremder_status(None) and not LG.fremder_status("")
f.issues[3]["stateId"] = next(k for k, v in f.states.items() if v["name"] == "Done")
f.issues[1]["labelIds"].append("L3")
c.set_tags("app", 6, add=["needs-human"])
assert c.needs_human_ids("app") == [6]
c.update_item("app", 2, {"System.State": "Closed"})
assert c.erledigt_seit_ids("app", 1) == [2], c.erledigt_seit_ids("app", 1)
assert c.geaendert_seit_ids("app", f.issues[2]["updatedAt"]) == [2]
assert [i["id"] for i in c.items("app", [4, 1, 99])] == [4, 1]

# ---------------------------------------------------------------- Kommentare, Kennzeichnung, AB#-Umschreibung
c, f = neu()
f.issue_neu("k")
c.add_comment("app", 1, "Erst AB#12, dann AB#3 und XAB#4 bleibt, ##AB#5 bleibt")
assert f.comments[-1]["body"] == "Erst WEB-12, dann WEB-3 und XAB#4 bleibt, ##AB#5 bleibt", f.comments[-1]["body"]
c.add_comment("app", 1, "zweiter")
ks = c.comments("app", 1, top=5)
assert [k["text"] for k in ks][0] == "zweiter" and set(ks[0]) >= {"id", "text", "createdBy", "createdDate"}
assert ks[0]["createdBy"]["id"] == "agent-bot"                      # Agent = GitHub-Login wie me()["id"]
assert c.me() == {"id": "agent-bot", "displayName": "Agent Bot", "linear_id": "U-agent"}
hostlib.KENNZEICHNUNG = "Info von Agent:"
try:
    c.add_comment("app", 1, "mit Kopf")
    assert f.comments[-1]["body"].startswith("**Info von Agent:**")
finally:
    hostlib.KENNZEICHNUNG = ""

# ---------------------------------------------------------------- Fortschritt: anlegen, aktualisieren, gleich → nichts
c, f = neu()
f.issue_neu("fortschritt")
cid = c.fortschritt_melden("app", 1, "Phase 1 (AB#1)")
assert len(f.comments) == 1 and f.comments[0]["body"].startswith(LG.FORTSCHRITT_MARKER) and "WEB-1" in f.comments[0]["body"]
n = len(f.log)
assert c.fortschritt_melden("app", 1, "Phase 1 (AB#1)") == cid and len(f.log) == n       # unverändert: kein Aufruf
c.fortschritt_melden("app", 1, "Phase 2")
assert len(f.comments) == 1 and "Phase 2" in f.comments[0]["body"] and f.log[-1][2] == "CommentUpdate"
assert hostlib.read_json("linear_fortschritt")["WEB-1"]["id"] == cid
# ohne gemerkte ID: vorhandenen Marker-Kommentar wiederfinden statt zweiten anzulegen
with hostlib.locked_json("linear_fortschritt") as st:
    st.clear()
c.fortschritt_melden("app", 1, "Phase 3")
assert len(f.comments) == 1 and "Phase 3" in f.comments[0]["body"]

# ---------------------------------------------------------------- GitHub: PR-Form
c, f = neu()
f.prs[7] = pr_roh(7, "feature/WEB-12-login", title="WEB-12: Login", body="Teil von web-13, nicht WEB-12x… WEB-14")
f.prs[8] = pr_roh(8, "feature/x", state="MERGED", mergeable="UNKNOWN", msst="UNKNOWN")
f.prs[9] = pr_roh(9, "feature/y", mergeable="CONFLICTING", msst="DIRTY",
                  latestOpinionatedReviews={"nodes": [{"state": "APPROVED", "author": {"login": "alex"}},
                                                      {"state": "CHANGES_REQUESTED", "author": {"login": "eva"}}]},
                  autoMergeRequest={"enabledBy": {"login": "agent-bot"}})
pr = c.pr("app", "acme/app", 7)
assert pr["pullRequestId"] == 7 and pr["status"] == "active" and pr["sourceRefName"] == "refs/heads/feature/WEB-12-login"
assert pr["targetRefName"] == "refs/heads/main" and pr["mergeStatus"] == "succeeded" and pr["autoCompleteSetBy"] is None
assert pr["createdBy"] == {"id": "agent-bot", "displayName": "Agent Bot"}
assert pr["reviewers"] == [{"id": "alex", "displayName": "Alex", "vote": 0, "isRequired": False}]
assert pr["lastMergeSourceCommit"] == {"commitId": "abc1234"}
p9 = c.pr("app", "acme/app", 9)
assert p9["mergeStatus"] == "conflicts" and p9["autoCompleteSetBy"] == {"id": "agent-bot"}
assert {r["id"]: r["vote"] for r in p9["reviewers"]} == {"alex": 10, "eva": -10}
assert c.pr("app", "acme/app", 8)["status"] == "completed" and c.pr("app", "acme/app", 8)["mergeStatus"] == "queued"
assert [p["pullRequestId"] for p in c.active_prs("app", "acme/app")] == [9, 7]
assert [p["pullRequestId"] for p in c.prs_alle("app", "acme/app")] == [9, 8, 7]
assert c.pr_status_wert("app", 8) == "completed"
assert c.pr_work_items("app", "acme/app", 7) == [12, 13, 14]
assert c.last_iteration("app", "acme/app", 7) == "abc1234"
assert c.main_head("app", "acme/app") == "mainsha"
assert c.pr_geaenderte_pfade("app", "acme/app", 7) == ["/src/a.py", "/specs/api/x.yaml"]
# Pflicht-Reviewer (vom Host geführt)
c.reviewer_setzen("app", "acme/app", 7, "alex", 0, True)
assert c.pr("app", "acme/app", 7)["reviewers"][0]["isRequired"] is True
c.reviewer_setzen("app", "acme/app", 7, "alex", 0, False)
assert c.pr("app", "acme/app", 7)["reviewers"][0]["isRequired"] is False
# Repo ohne Besitzer (regelwerk_repo) erbt den Besitzer des Projekt-Repos
assert c._repo("app", "agentic-flow") == "acme/agentic-flow"

# ---------------------------------------------------------------- Status (Commit-Status bee-agent/<name>)
for ado, gh in [("succeeded", "success"), ("failed", "failure"), ("pending", "pending"), ("error", "error"), ("notSet", "pending")]:
    s = c.post_status("app", "acme/app", 7, "ci", ado, "Beschreibung " * 20, "abc1234")
    assert f.statuses[-1][1]["state"] == gh and f.statuses[-1][1]["context"] == "bee-agent/ci"
    assert len(f.statuses[-1][1]["description"]) <= 140
    assert s["state"] == ado and s["context"] == {"genre": "bee-agent", "name": "ci"} and s["iterationId"] == "abc1234"
c.post_status("app", "acme/app", 7, "review", "succeeded", "ok", 1)          # keine SHA → Head-SHA
sts = c.pr_statuses("app", "acme/app", 7)
latest = {}
for s in sorted(sts, key=lambda s: s["id"]):
    if s["context"]["genre"] == "bee-agent" and s["iterationId"] == c.last_iteration("app", "acme/app", 7):
        latest[s["context"]["name"]] = s["state"]
assert latest == {"ci": "notSet", "review": "succeeded"}, latest

# ---------------------------------------------------------------- Auto-Merge
c.set_autocomplete("app", "acme/app", 7)
assert c.pr("app", "acme/app", 7)["autoCompleteSetBy"] == {"id": "agent-bot"}
# schon grün: GitHub lehnt Auto-Merge ab → direkt squash-mergen, aber nur mit grünen eigenen Checks
f.prs[10] = pr_roh(10, "feature/z", msst="CLEAN", sha="def5678")
f.automerge_fehler = "Pull request Pull request is in clean status"
try:
    c.set_autocomplete("app", "acme/app", 10)
    raise AssertionError("ohne grüne Checks darf nicht gemergt werden")
except RuntimeError as e:
    assert "Auto-Merge" in str(e) and f.prs[10]["state"] == "OPEN"
c.post_status("app", "acme/app", 10, "ci", "succeeded", "ok", "def5678")
c.post_status("app", "acme/app", 10, "review", "succeeded", "ok", "def5678")
c.set_autocomplete("app", "acme/app", 10)
assert f.prs[10]["state"] == "MERGED"
assert any(m == "PUT" and p.endswith("/pulls/10/merge") and b["merge_method"] == "squash" for m, p, b in f.gh_rest)
f.automerge_fehler = None
f.prs[11] = pr_roh(11, "agenten/erkenntnisse", sha="aaa1111")
c.pr_mergen("app", "acme/app", c.pr("app", "acme/app", 11), "Titel – AB#5 automatisch")
assert f.prs[11]["state"] == "MERGED"
merge = [b for m, p, b in f.gh_rest if p.endswith("/pulls/11/merge")][0]
assert merge["commit_title"] == "Titel – WEB-5 automatisch" and merge["sha"] == "aaa1111"
assert ("DELETE", "/repos/acme/app/git/refs/heads/agenten/erkenntnisse", None) in f.gh_rest

# ---------------------------------------------------------------- Threads
f.threads.append({"id": "PRRT_1", "pr": 7, "isResolved": False, "isOutdated": False, "path": "src/a.py",
                  "comments": {"nodes": [{"id": "c1", "body": "**MAJOR** Fehler", "createdAt": "t",
                                          "author": {"login": "agent-bot"}}]}})
f.threads.append({"id": "PRRT_2", "pr": 7, "isResolved": True, "isOutdated": False, "path": "b.py",
                  "comments": {"nodes": [{"id": "c2", "body": "ok", "createdAt": "t", "author": {"login": "alex", "name": "Alex"}}]}})
f.pr_comments.append({"id": "IC_9", "pr": 7, "body": "## 🔍 Agent-Review", "isMinimized": False,
                      "author": {"login": "agent-bot"}, "createdAt": "t"})
th = {t["id"]: t for t in c.pr_threads("app", "acme/app", 7)}
assert th["PRRT_1"]["status"] == "active" and th["PRRT_1"]["threadContext"] == {"filePath": "/src/a.py"}
assert th["PRRT_1"]["comments"][0] == {"id": "c1", "content": "**MAJOR** Fehler", "commentType": "text",
                                       "author": {"id": "agent-bot", "displayName": "agent-bot"}, "publishedDate": "t"}
assert th["PRRT_2"]["status"] == "fixed" and th["PRRT_2"]["comments"][0]["author"]["displayName"] == "Alex"
assert th["IC_9"]["status"] == "active" and th["IC_9"]["threadContext"] is None and th["IC_9"]["isDeleted"] is False
c.set_thread_status("app", "acme/app", 7, "PRRT_1", "wontFix")
assert f.threads[0]["isResolved"] and "won't fix" in f.threads[0]["comments"]["nodes"][-1]["body"]
c.set_thread_status("app", "acme/app", 7, "PRRT_1", "active")
assert not f.threads[0]["isResolved"]
c.set_thread_status("app", "acme/app", 7, "IC_9", "closed")
assert {t["id"]: t["status"] for t in c.pr_threads("app", "acme/app", 7)}["IC_9"] == "closed"
c.thread_antworten("app", "acme/app", 7, "PRRT_1", "Erledigt in AB#12")
assert f.threads[0]["comments"]["nodes"][-1]["body"] == "Erledigt in WEB-12"
c.thread_anlegen("app", "acme/app", 7, "Ergänzt aus AB#3", "closed")
assert f.pr_comments[-1]["body"] == "Ergänzt aus WEB-3" and f.pr_comments[-1]["isMinimized"]

# ---------------------------------------------------------------- PR anlegen (Verknüpfung, AB#, Kennzeichnung)
hostlib.KENNZEICHNUNG = "Info von Agent:"
try:
    f.issue_neu("ziel")
    nr = c.pr_anlegen("app", "acme/app", "agenten/erkenntnisse", "main", "Erkenntnisse AB#1", "Aus AB#1", work_item=1)
finally:
    hostlib.KENNZEICHNUNG = ""
assert f.prs[nr]["title"] == "Erkenntnisse WEB-1" and f.prs[nr]["body"].startswith("**Info von Agent:**")
assert c.pr_work_items("app", "acme/app", nr) == [1]
assert hostlib.linked_pr_ids(c.item("app", 1), "acme/app") == [nr]

# ---------------------------------------------------------------- Wiederholung bei 429/5xx, nur ADO
c, f = neu()
f.fehler_folge = [502, 429]
assert c.me()["id"] == "agent-bot"
f.fehler_folge = [403]
try:
    c._gh("GET", "/repos/acme/app")
    raise AssertionError("403 muss Fehler sein")
except RuntimeError as e:
    assert "403" in str(e)
for m in (c.req, c.wiql):
    try:
        m("GET", "/x")
        raise AssertionError("nur ADO")
    except NotImplementedError as e:
        assert "nur ADO" in str(e)

# ---------------------------------------------------------------- Projekt-Status folgt den Issues
assert LG.projekt_ziel([]) is None and LG.projekt_ziel([("Backlog", "backlog"), ("Ready for Agent", "unstarted")]) is None
assert LG.projekt_ziel([("Planning", "started"), ("Backlog", "backlog")]) == "planned"
assert LG.projekt_ziel([("Planned", "started"), ("In Development", "started")]) == "started"
assert LG.projekt_ziel([("In Progress", "started")]) == "started", "fremder Status in Arbeit = Entwicklung"
assert LG.projekt_ziel([("Done", "completed"), ("Backlog", "backlog")]) == "planned"
assert LG.projekt_ziel([("Done", "completed"), ("Canceled", "canceled")]) == "completed"
assert LG.projekt_ziel([("Canceled", "canceled")]) is None
c, f = neu()
a, b = f.issue_neu("eins", state="Ready for Agent"), f.issue_neu("zwei", state="Backlog")
f.issue_neu("ohne Projekt", state="Ready for Agent")
f.projekte["PR1"] = "backlog"
f.issues[a]["projekt"] = f.issues[b]["projekt"] = "PR1"
c.update_item("app", a, {"System.State": "Planning"})
assert f.projekte["PR1"] == "planned"
c.update_item("app", a, {"System.State": "Active"})                   # Planned: noch keine Entwicklung
assert f.projekte["PR1"] == "planned" and len(f.projekt_updates) == 1
c.board_spalte_setzen("app", a, "x", "In Development")
assert f.projekte["PR1"] == "started"
c.update_item("app", a, {"System.State": "Closed"})                   # zwei liegt noch im Backlog: nicht zurück
assert f.projekte["PR1"] == "started"
c.update_item("app", b, {"System.State": "Removed"})
assert f.projekte["PR1"] == "completed"
f.issues[b]["stateId"] = next(k for k, v in f.states.items() if v["name"] == "Backlog")
c.update_item("app", b, {"System.State": "Planning"})                 # fertiges Projekt bekommt neue Arbeit
assert f.projekte["PR1"] == "planned"
f.projekte["PR1"] = "paused"
c.update_item("app", b, {"System.State": "Active"})
assert f.projekte["PR1"] == "paused", "pausiert bleibt pausiert"
n = len(f.projekt_updates)
c.update_item("app", 3, {"System.State": "Planning"})                 # Issue ohne Projekt
c.update_item("app", a, {"System.Title": "nur Titel"})                # kein Statuswechsel → keine Abfrage
assert len(f.projekt_updates) == n

# ---------------------------------------------------------------- Einrichtung (idempotent)
fe = Fake(status=[("Backlog", "backlog"), ("Todo", "unstarted"), ("In Review", "started"), ("Done", "completed"),
                  ("Canceled", "canceled")])
c, f = neu(fe)
r1 = c.einrichten_team("WEB")
assert r1.get("team_beigetreten") and getattr(fe, "mitglied") == ["T1"], "Agent tritt dem Team bei"
assert set(r1["status_angelegt"]) == {"Ready for Agent", "Analyse", "Planning", "Planned", "In Development", "Pull Request"}
assert set(r1["status_vorhanden"]) == {"Backlog", "In Review", "Done", "Canceled"} and r1["workspace"] == "beispiel"
assert "Todo" in {s["name"] for s in f.states.values()}                # Vorhandenes bleibt
assert set(r1["labels_angelegt"]) == set(LG.AGENTIC_LABELS) - {"agentic", "bug", "expedite"}
assert r1["automatik_aus"] == ["start → In Progress", "review → In Review"] and r1["automatik_manuell"] == []
assert [a["event"] for a in f.automatik] == ["merge"], "merge → Done bleibt"
f.automatik.append({"id": "G4", "event": "start", "state": {"name": "In Progress"}})
f.automatik_verboten = True
assert c.git_automatik_abschalten("WEB") == {"automatik_aus": [], "automatik_manuell": ["start → In Progress"]}
f.automatik_verboten = False
f.automatik = [a for a in f.automatik if a["id"] != "G4"]
r2 = neu(fe)[0].einrichten_team("WEB")
assert "team_beigetreten" not in r2 and fe.mitglied == ["T1"], "schon Mitglied → kein zweiter Beitritt"
assert r2["status_angelegt"] == [] and r2["labels_angelegt"] == [] and len(r2["status_vorhanden"]) == 10
assert c.workspace() == "beispiel"
r = c.einrichten_repo("acme/app")
assert "allow_auto_merge" in r["gesetzt"] and "branch_schutz_main" in r["gesetzt"] and not r["fehlt"]
assert f.schutz["required_status_checks"]["contexts"] == ["bee-agent/ci", "bee-agent/review"]
r = c.einrichten_repo("acme/app")
assert r["gesetzt"] == [] and "pflicht_checks" in r["schon_da"], r

# ---------------------------------------------------------------- tracker_client() bei tracker: linear
(hostlib.HOST_DIR / "projekte").mkdir(parents=True, exist_ok=True)
(hostlib.HOST_DIR / "host.yaml").write_text("tracker: linear\n")
(hostlib.HOST_DIR / "projekte" / "app.yaml").write_text("project: app\nlinear_team: WEB\nrepo: acme/app\nrepo_id: acme/app\n")
tc = hostlib.tracker_client()
assert isinstance(tc, LG.LinearGitHub) and tc._team_key("app") == "WEB"
(hostlib.HOST_DIR / "host.yaml").write_text("tracker: ado\n")
assert hostlib.tracker_art() == "ado"

# ---------------------------------------------------------------- Kommando flow
lader = importlib.machinery.SourceFileLoader("flow_cli", str(Path(sys.argv[1]) / "bin" / "flow"))
spec = importlib.util.spec_from_loader("flow_cli", lader)
flow = importlib.util.module_from_spec(spec)
lader.exec_module(flow)


class FakeClient:
    _projekte = {"app": PROJ[0], "web": {"project": "web", "linear_team": "WEB", "repo": "acme/web"}}

    def __init__(s):
        s.aufrufe = []

    def __getattr__(s, name):
        def f(*a, **k):
            s.aufrufe.append((name, a, k))
            if name == "item":
                return {"id": a[1], "fields": {"System.Title": "T", "System.State": "Active", "Linear.State": "Planned",
                                               "System.WorkItemType": "Bug", "System.Tags": "bug"}, "relations": []}
            if name == "update_item":
                return {"id": a[1], "fields": {"Linear.State": "Planning"}}
            if name == "pr_anlegen":
                return 77
            if name == "pr":
                return pr_roh_ado
            if name == "pr_statuses":
                return [{"id": 1, "context": {"genre": "bee-agent", "name": "ci"}, "state": "succeeded"}]
            if name == "pr_threads":
                return []
            return {"id": "C1"}
        return f


pr_roh_ado = neu()[0]._zu_pr("acme/app", pr_roh(5, "feature/WEB-5-x", title="WEB-5"))
fc, out = FakeClient(), io.StringIO()
flow.main(["--projekt", "app", "--json", "item", "4"], client=fc, out=out)
assert json.loads(out.getvalue())["id"] == 4 and fc.aufrufe[-1][:2] == ("item", ("app", 4))
out = io.StringIO()
flow.main(["--projekt", "WEB", "item", "4"], client=fc, out=out)
assert out.getvalue().startswith("4 [Planned] T")
flow.main(["--projekt", "app", "kommentar", "3", "-"], client=fc, stdin=io.StringIO("aus stdin"), out=io.StringIO())
assert fc.aufrufe[-1] == ("add_comment", ("app", 3, "aus stdin"), {})
flow.main(["--projekt", "app", "status", "3", "In", "Development"], client=fc, out=io.StringIO())
assert fc.aufrufe[-1] == ("update_item", ("app", 3, {"System.State": "In Development"}), {})
flow.main(["--projekt", "app", "status", "3", "Planning"], client=fc, out=io.StringIO())
assert fc.aufrufe[-1][1][2]["Custom.Agent"]                                     # Übernahme = Zuweisung
flow.main(["--projekt", "app", "label", "3", "+expedite", "lotse", "-blocked"], client=fc, out=io.StringIO())
assert fc.aufrufe[-1] == ("set_tags", ("app", 3), {"add": ["expedite", "lotse"], "remove": ["blocked"]})
flow.main(["--projekt", "app", "label", "3", "-blocked"], client=fc, out=io.StringIO())
assert fc.aufrufe[-1] == ("set_tags", ("app", 3), {"add": [], "remove": ["blocked"]})
flow.main(["--projekt", "app", "link", "3", "blocked-by", "2"], client=fc, out=io.StringIO())
assert fc.aufrufe[-1] == ("vorgaenger_link", ("app", 3, 2), {})
flow.main(["--projekt", "app", "fortschritt", "3", "läuft"], client=fc, out=io.StringIO())
assert fc.aufrufe[-1] == ("fortschritt_melden", ("app", 3, "läuft"), {})
out = io.StringIO()
flow.main(["--projekt", "app", "--json", "pr", "anlegen", "--branch", "feature/WEB-3-x", "--titel", "WEB-3: x",
           "--text", "-", "--item", "3"], client=fc, stdin=io.StringIO("Beschreibung"), out=out)
assert json.loads(out.getvalue()) == {"pullRequestId": 77}
assert fc.aufrufe[-1] == ("pr_anlegen", ("app", "acme/app", "feature/WEB-3-x", "main", "WEB-3: x", "Beschreibung"),
                          {"work_item": 3})
out = io.StringIO()
flow.main(["--projekt", "app", "pr", "5"], client=fc, out=out)
assert "PR #5 [active]" in out.getvalue() and "ci=succeeded" in out.getvalue()
flow.main(["--projekt", "app", "pr", "threads", "5"], client=fc, out=io.StringIO())
assert fc.aufrufe[-1] == ("pr_threads", ("app", "acme/app", 5), {})
flow.main(["--projekt", "app", "pr", "antworten", "5", "PRRT_1", "erledigt"], client=fc, out=io.StringIO())
assert fc.aufrufe[-1] == ("thread_antworten", ("app", "acme/app", 5, "PRRT_1", "erledigt"), {})
try:
    flow.main(["--projekt", "app", "pr", "quatsch", "1", "2"], client=fc, out=io.StringIO())
    raise AssertionError("unbekannte pr-Argumente")
except flow.Fehler:
    pass
# Projekt aus dem Git-Remote
flow.remote_repo = lambda cwd=None: "acme/web"
assert flow.projekt_finden(list(FakeClient._projekte.values()))["project"] == "web"
flow.remote_repo = lambda cwd=None: "fremd/repo"
try:
    flow.projekt_finden(list(FakeClient._projekte.values()))
    raise AssertionError("mehrdeutig")
except flow.Fehler:
    pass
assert flow.projekt_finden([PROJ[0]])["project"] == "app"                     # nur ein Linear-Projekt
print("ok")
