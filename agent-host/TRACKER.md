# Tracker-Schnittstelle (ADO oder Linear + GitHub)

Eine Maschine arbeitet entweder mit **Azure DevOps** (Boards + Repos) oder mit **Linear + GitHub** (Issues in Linear,
Code und Pull Requests auf GitHub). Gewählt wird bei der Einrichtung: `tracker: ado|linear` in der Rechner-Konfiguration
(`~/.config/agent-host/rechner/host.yaml`, beim Agenten `~/agent-host/host/host.yaml`).

Der Dispatcher kennt weder REST noch WIQL noch GraphQL. Er arbeitet mit **ADO-förmigen Daten** (die erprobte interne
Sprache) und ruft nur die Methoden unten. `hostlib.tracker_client()` liefert den Client:

- ADO: `hostlib.Ado` (fachliche Methoden in `hostlib.AdoFachlich`)
- Linear: `linear_github.LinearGitHub` – liefert dieselben Methoden mit denselben Datenformen

## Kennungen

| | ADO | Linear + GitHub |
|---|---|---|
| Projekt `p["project"]` | ADO-Projekt | lokaler Projektname (Projektdatei) |
| Item-ID `wid` (int) | Work-Item-ID | **Issue-Nummer im Linear-Team** (`WEB-123` → 123); Team: `p["linear_team"]` (Key) |
| Repo `p["repo"]`, `p["repo_id"]` | Name, GUID | beide `owner/name` |
| PR-ID (int) | PR-ID | PR-Nummer |
| Iteration (für Status) | Iterations-ID | **Head-SHA** des PRs (nur auf Gleichheit verglichen) |
| Ich (`me()["id"]`) | ADO-Benutzer-ID | GitHub-Login des Agent-Tokens (PR-Autor, Thread-Autor); zusätzlich `linear_id` |

## Item (Work Item / Issue)

```python
{"id": 123, "rev": <int|str, ändert sich bei jeder Änderung>,
 "fields": {
   "System.Title": str, "System.State": str, "System.Tags": "a; b; c",
   "System.WorkItemType": "User Story" | "Bug" | "Feature",
   "System.Description": str (HTML oder Markdown), "Microsoft.VSTS.Common.AcceptanceCriteria": str,
   "Microsoft.VSTS.TCM.ReproSteps": str, "Microsoft.VSTS.Common.StackRank": float (kleiner = weiter vorn),
   "Microsoft.VSTS.Common.StateChangeDate": iso, "System.CreatedDate": iso, "System.ChangedDate": iso,
   "System.ChangedBy": {"displayName": str, "id": str},
   "Custom.AutonomyLevel": "Autonomous" | "Supervised" | ..., "Custom.Agent": str,
   "System.AreaPath": str},
 "relations": [{"rel": "System.LinkTypes.Dependency-Reverse", "url": ".../<Vorgänger-Nummer>"},
               {"rel": "System.LinkTypes.Dependency-Forward", "url": ".../<Nachfolger-Nummer>"},
               {"rel": "System.LinkTypes.Hierarchy-Reverse", "url": ".../<Eltern-Nummer>"},
               {"rel": "System.LinkTypes.Related", "url": ".../<Nummer>"},
               {"rel": "ArtifactLink", "url": "vstfs:///Git/PullRequestId/<projekt>%2F<repo_id>%2F<pr>"}]}
```

Gelesen wird die Nummer am Ende der URL (`url.rsplit("/", 1)[1]`); PR-Links über `hostlib.linked_pr_ids` (Repo darf
`owner/name` sein).

### Linear-Abbildung

| ADO-Feld | Linear |
|---|---|
| Title, Description | Issue-Titel, Beschreibung (Markdown) |
| AcceptanceCriteria | Abschnitt `## Akzeptanzkriterien` der Beschreibung (lesen/schreiben) |
| WorkItemType | Label `bug` → Bug; Issue mit Unter-Issues oder Label `feature` → Feature; sonst User Story |
| Tags | Labels (Gruppe „agentic“, Namen 1:1: `needs-human`, `expedite`, `blocked`, `changes-requested`, `model:opus`, `review-round-2`, …) |
| StackRank | `sortOrder` (bzw. Priorität, dann sortOrder) |
| AutonomyLevel | Label `autonomy-<wert>` (z. B. `autonomy-autonomous`), sonst „Autonomous“ |
| Dependency-Reverse/-Forward | Beziehung „blocked by“ / „blocks“ |
| Hierarchy-Reverse | Eltern-Issue |
| ArtifactLink (PR) | Anhang mit GitHub-PR-URL am Issue |
| Kommentare | Linear-Kommentare (Markdown) |

### Zustände

Die Einrichtung legt im Linear-Team diese Workflow-Status an (Name exakt):

| Linear-Status | Linear-Typ | ADO-Zustand | ADO-Board-Spalte |
|---|---|---|---|
| Backlog | backlog | New | – |
| Ready for Agent | unstarted | Ready for Agent | – |
| Planning | started | Planning | – |
| Planned | started | Active | Planned |
| In Development | started | Active | In Development |
| In Review | started | In Review | – |
| Pull Request | started | In Review | Pull Request |
| Done | completed | Closed | – |
| Canceled | canceled | Removed | – |

Schreiben: `update_item(..., {"System.State": "Active"})` → „Planned“ (außer das Issue steht schon in „In Development“);
`board_spalte_setzen(p, wid, feld, "In Development")` → Linear-Status mit diesem Namen. `board_spalten()` liefert
`("Linear.State", {"Planned", "In Development", "Pull Request"})`.

## Pull Request (GitHub → ADO-Form)

```python
{"pullRequestId": 42, "title": str, "description": str, "status": "active" | "completed" | "abandoned",
 "isDraft": bool, "sourceRefName": "refs/heads/<branch>", "targetRefName": "refs/heads/main",
 "mergeStatus": "succeeded" | "conflicts" | "queued",          # mergeable_state clean/unstable/... → succeeded
 "createdBy": {"id": <login>, "displayName": str},
 "reviewers": [{"id": <login>, "vote": 10 (approved) | -10 (changes requested) | 0, "isRequired": bool}],
 "autoCompleteSetBy": {"id": ...} | None,                        # GitHub auto-merge aktiv
 "lastMergeSourceCommit": {"commitId": <head-sha>}, "closedDate": iso | None, "creationDate": iso}
```

Status (`pr_statuses`, `post_status`): GitHub-Commit-Status auf dem Head-SHA mit Kontext `bee-agent/<name>` →
`{"id", "iterationId": <sha>, "context": {"genre": "bee-agent", "name": <name>}, "state": "succeeded" | "failed" |
"pending" | "error" | "notSet", "description"}` (GitHub: success/failure/pending/error; `notSet` → pending).

Threads (`pr_threads`): Review-Threads → `{"id", "status": "active" | "fixed" | "closed" | "wontFix",
"isDeleted": False, "threadContext": {"filePath": "/pfad"} | None, "comments": [{"id", "content",
"commentType": "text", "author": {"id": <login>, "displayName"}, "publishedDate"}]}`. Status: ungelöst → active,
gelöst → fixed. `set_thread_status(..., "fixed"|"closed"|"wontFix")` → Thread auflösen (mit Antwort bei wontFix).

## Methoden

Basis (beide Backends): `me`, `item`, `items`, `update_item(project, wid, fields, revision=None)`,
`create_item(project, typ, fields) → item`, `set_tags(project, wid, add, remove)`, `comments(project, wid, top)` →
`[{"id", "text", "createdBy": {...}, "createdDate"}]` (neueste zuerst), `add_comment(project, wid, text_md)`,
`attach_file(project, wid, path, comment) → url`, `pr`, `active_prs(project, repo_id)` (nur Ziel main),
`last_iteration`, `pr_statuses`, `post_status`, `set_autocomplete`, `pr_threads`, `set_thread_status`,
`pr_work_items(project, repo_id, pr_id) → [wid]` (Linear: aus Branch-Namen/Titel/Beschreibung `TEAM-123`).

Fachlich (`hostlib.AdoFachlich`): `offene_item_ids`, `erledigt_seit_ids`, `needs_human_ids`, `geaendert_seit_ids`,
`offenes_item_mit_titel`, `feature_kinder_paare`, `pr_verknuepfen`, `board_spalten`, `board_spalte_setzen`,
`vorgaenger_link`, `story_anlegen`, `reviewer_setzen` (GitHub: Review anfordern; vote 10 = Approve durch den Menschen
lässt sich nicht im Namen setzen → nur Reviewer-Anfrage), `reviewer_entfernen`, `thread_antworten`, `thread_anlegen`,
`pr_anlegen`, `main_head`, `pr_geaenderte_pfade`, `pr_mergen`, `pr_status_wert`, `prs_alle`, `fortschritt_melden`.

`fortschritt_melden(project, wid, text_md)`: Linear hält **einen** Kommentar je Issue aktuell (an Ort und Stelle
bearbeitet, Marker `<!-- agentic-fortschritt -->`), damit man in Linear jederzeit sieht, wie weit der Agent ist.
ADO: keine Aktion.

## Zugänge (beim Agent-Benutzer, nie im Repo)

| Datei | Inhalt |
|---|---|
| `~/.config/linear/api_key` | Persönlicher API-Key des Agent-Mitglieds in Linear |
| `~/.config/github/agent_token` | GitHub-Token des Agenten für die Produkt-Repos (Contents, Pull requests, Commit statuses: Read and write) – **nicht** für das Maschinen-Repo |

## Werkzeug für die Agenten

Die Agenten (Claude, Codex) arbeiten bei Linear mit dem Kommando `flow` (`agent-host/bin/flow`) statt mit dem ADO-MCP:
`flow item <nr>`, `flow kommentar <nr> <text|->`, `flow status <nr> <Status>`, `flow label <nr> +a -b`,
`flow pr anlegen --branch B --titel T --text -`, `flow pr <nr>`, `flow pr threads <nr>`, `flow pr antworten <nr> <thread> <text>`.
Das Regelwerk spricht ADO-Begriffe; die Zuordnung hängt der Dispatcher bei Linear-Projekten an jeden Prompt an.
