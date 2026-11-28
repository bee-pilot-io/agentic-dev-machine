"""Durchsatz (2026-11-23: „nichts geht auf Done“):
1. Erkenntnisse-PR: Nach einem bestandenen Agenten-Review bekommen weitere Lern-Commits kein neues Agenten-Review,
   wenn ein Mensch Pflicht-Prüfer ist (ein Item: 9 Reviews für einen Doku-PR).
2. Board: Beim Start von Umsetzung/Nacharbeit wandert die Karte von „Planned“ nach „In Development“ – nur wenn das
   Board die Spalte hat; Fehler stören den Job nicht."""
import sys
sys.path.insert(0, sys.argv[1])
import hostlib

LERN_REF = "refs/heads/agenten/erkenntnisse"


def pr(pid, ref, pflicht=True):
    return {"pullRequestId": pid, "createdBy": {"id": "me"}, "title": "Erkenntnisse", "mergeStatus": "succeeded",
            "sourceRefName": ref, "status": "active", "autoCompleteSetBy": None,
            "lastMergeSourceCommit": {"commitId": "c1"},
            "reviewers": [{"id": "mensch", "isRequired": pflicht}]}


ITEMS = [{"id": 1, "fields": {"System.State": "Active", "System.Title": "Lern-Job", "System.Tags": "agenten-wissen",
                              "Custom.Agent": None, "Custom.AutonomyLevel": "Autonomous"}, "relations": []}]
PRS = [pr(201, LERN_REF)]
STATUS = [{"id": 1, "iterationId": 1, "context": {"genre": "bee-agent", "name": "ci"}, "state": "succeeded"}]
POSTED, UPDATES, REQS = [], [], []
BOARD = {"fields": {"columnField": {"referenceName": "WEF_X_Kanban.Column"}},
         "columns": [{"name": n} for n in ("Ready for Agent", "Planning", "Planned", "In Development", "In Review", "Done")]}


class FakeAdo:
    def wiql(s, *a, **k): return [i["id"] for i in ITEMS]
    def items(s, proj, ids): return [i for i in ITEMS if i["id"] in ids]
    def item(s, proj, wid): return next(i for i in ITEMS if i["id"] == wid)
    def me(s): return {"id": "me"}
    def active_prs(s, *a): return PRS
    def pr_work_items(s, proj, repo, pid): return [1]
    def last_iteration(s, *a): return 1
    def pr_statuses(s, *a): return STATUS
    def post_status(s, proj, repo, pid, name, state, desc, it_id): POSTED.append((pid, name, state))
    def update_item(s, proj, wid, felder): UPDATES.append((wid, felder))
    def req(s, method, url, body=None, ctype=None):
        REQS.append(url)
        if isinstance(BOARD, Exception):
            raise BOARD
        return BOARD


hostlib.Ado = FakeAdo
import dispatcher as D
D.is_limited = lambda k: False
D.notify = lambda *a, **k: None
D.flow_waechter = lambda *a, **k: None
P = {"project": "SHOP", "repo_id": "r", "repo": "beispiel", "path": "/tmp", "team": "SHOP Team"}
cfg = {"projects": [P], "wip_in_review": 9, "menschliche_freigabe": True}   # Pfad hinter dem Schalter


def review_jobs():
    return [j for j in D.collect(cfg)[0] if j.get("pr") and j["phase"] == "REVIEW"]


# 1a. Noch nie bestanden → normales Agenten-Review
assert len(review_jobs()) == 1 and not POSTED
# 1b. Schon einmal bestanden, Mensch Pflicht-Prüfer → kein Job, Review-Status direkt grün
D.set_mem(P, 1, bestanden_pr_201=True)
assert review_jobs() == [] and POSTED[-1] == (201, "review", "succeeded"), POSTED
# 1c. Ohne menschlichen Pflicht-Prüfer → wieder Agenten-Review
PRS[0] = pr(201, LERN_REF, pflicht=False)
assert len(review_jobs()) == 1
# 1d. Andere Branches (auch andere agenten/-Branches) sind nicht betroffen
D.set_mem(P, 1, bestanden_pr_202=True)
PRS[0] = pr(202, "refs/heads/agenten/erkenntnisse-format")
assert len(review_jobs()) == 1
PRS[0] = pr(202, "refs/heads/feature/1-x")
assert review_jobs() == [], "Flow v2: Feature-PR eines Items, das nicht in „In Review“ steht, bekommt keine Jobs"
ITEMS[0]["fields"]["System.State"] = "In Review"
assert len(review_jobs()) == 1
ITEMS[0]["fields"]["System.State"] = "Active"

# 2a. Spalte vorhanden → Kanban-Feld setzen, Board nur einmal lesen (Cache)
D.board_spalte(P, 7, "In Development")
D.board_spalte(P, 8, "In Development")
assert UPDATES[-2:] == [(7, {"WEF_X_Kanban.Column": "In Development"}), (8, {"WEF_X_Kanban.Column": "In Development"})]
assert len(REQS) == 1 and "/SHOP%20Team/_apis/work/boards/Stories" in REQS[0], REQS
# 2b. Spalte gibt es nicht → nichts ändern
n = len(UPDATES)
D.board_spalte(P, 7, "Gibt es nicht")
assert len(UPDATES) == n
# 2c. Fehler beim Lesen des Boards → kein Abbruch
D._BOARD.clear()
BOARD = ValueError("ADO weg")
D.board_spalte(P, 7, "In Development")
assert len(UPDATES) == n

# 3. Wissens-Item „Human Only“: Erkenntnisse-PR bekommt trotzdem CI, ein normaler PR des Items ruht
ITEMS[0]["fields"]["Custom.AutonomyLevel"] = "Human Only"
STATUS.clear()
PRS[0] = pr(203, "refs/heads/agenten/erkenntnisse-format")
assert [j["phase"] for j in D.collect(cfg)[0] if j.get("pr")] == ["CI"]
PRS[0] = pr(204, "refs/heads/feature/1-x")
assert [j["phase"] for j in D.collect(cfg)[0] if j.get("pr")] == []
# 3. Erkenntnisse-PR im Merge-Konflikt → Lern-Job (einmal je Stand), der main einmischt
PRS[0] = pr(203, LERN_REF); PRS[0]["mergeStatus"] = "conflicts"
D.collect(cfg)
assert [x["wid"] for x in hostlib.read_json("lernen")["queue"]] == [1]
with hostlib.locked_json("lernen") as l:
    l["queue"] = []
D.collect(cfg)
assert hostlib.read_json("lernen")["queue"] == [], "gleicher Stand → nicht erneut"
print("ALLE TESTS OK")
