"""Konfliktfreie Reihenfolge: Umsetzungen mit überschneidenden BEREICHE laufen nacheinander; Engpass vor Rang."""
import sys, time
sys.path.insert(0, sys.argv[1])
import hostlib
hostlib.Ado = lambda: None
import dispatcher as D
D.journal = lambda *a, **k: None
P = {"project": "SHOP"}

assert D.bereiche_aus_text("Plan v2\nBEREICHE: src/api/Auth/**, `src/web/login/`, pnpm-lock.yaml, db:Users") == \
    {"src/api/Auth", "src/web/login", "db:users"}
assert D.bereiche_aus_text("kein Abschnitt") == set()
assert D.bereiche_ueberlappen({"src/api/Auth"}, {"src/api/Auth/Token.cs"})
assert not D.bereiche_ueberlappen({"src/api/Auth"}, {"src/api/Authz"}), "nur ganze Pfadteile"
assert not D.bereiche_ueberlappen({"src/a"}, set())

PLAENE = {1: "BEREICHE: src/api/Auth", 2: "BEREICHE: src/api/Auth/Login", 3: "BEREICHE: src/web/profil",
          4: "Plan ohne Bereiche", 5: "BEREICHE: src/web/profil/foto"}
D.latest_plan_comment = lambda p, wid: (f"c{wid}", PLAENE[wid])
job = lambda wid, ph="UMSETZUNG": {"project": P, "wid": wid, "phase": ph, "title": str(wid)}

# Item 1 ist in Arbeit (offener PR): 2 überschneidet → wartet; 3 und 4 frei; 5 überschneidet mit 3, das zuerst dran ist
frei = D.reihenfolge_filtern(P, [job(2), job(3), job(4), job(5)], {1: D.item_bereiche(P, 1)}, {}, {2: 0, 3: 1, 4: 2, 5: 3})
assert [j["wid"] for j in frei] == [3, 4], frei
assert D.mem(P, 2)["wartet_auf_bereich"] == [1]
assert D.mem(P, 5)["wartet_auf_bereich"] == [3]

# Engpass gewinnt vor Rang: 5 hat viele Nachfolger → 5 startet, 3 wartet
for w in (3, 5):
    D.set_mem(P, w, bereiche_zeit=0)
frei = D.reihenfolge_filtern(P, [job(3), job(5)], {}, {5: 4}, {3: 0, 5: 1})
assert [j["wid"] for j in frei] == [5], frei
assert D.mem(P, 3)["wartet_auf_bereich"] == [5]

# Plan-Prüfung blockiert nicht (sie ändert keinen Code)
frei = D.reihenfolge_filtern(P, [job(2, "PLANCHECK")], {1: {"src/api/Auth"}}, {}, {})
assert [j["wid"] for j in frei] == [2]
# Frei geworden → Wartevermerk weg
frei = D.reihenfolge_filtern(P, [job(2)], {}, {}, {})
assert [j["wid"] for j in frei] == [2] and D.mem(P, 2)["wartet_auf_bereich"] == []

# Bereiche aus der Plan-Prüfung, wenn der Plan keine nennt
D.set_mem(P, 4, bereiche_pc=["src/x"], bereiche_zeit=0)
assert D.item_bereiche(P, 4) == {"src/x"}
# Geparkte Items belegen keine Bereiche (Logik in collect): Ein belegt-Satz ohne das geparkte Item lässt 2 starten
frei = D.reihenfolge_filtern(P, [job(2)], {}, {}, {})
assert [j["wid"] for j in frei] == [2]

# Bereichsfreigabe ab Review: Nur laufende Entwicklung bzw. anstehende Nacharbeit hält Bereiche
def it_(wid, st, tags=""):
    return {"id": wid, "fields": {"System.State": st, "System.Tags": tags}}
D.eigene_prs = lambda p, i: [{"pullRequestId": 1}]
assert D.bereich_belegt({}, P, it_(10, "Active"), {10})
assert D.bereich_belegt({}, P, it_(11, "Active", "changes-requested"), set())
# Seit 2.2 Standard: Bereiche bis zum Merge belegt (konfliktfreie Spuren); „false“ gibt sie frei, sobald der PR in Review ist
assert D.bereich_belegt({}, P, it_(12, "In Review"), set()), "Standard: bis zum Merge belegt"
assert D.bereich_belegt({}, P, it_(13, "Active"), set())
assert not D.bereich_belegt({"bereich_bis_merge": False}, P, it_(12, "In Review"), set()), "Schalter: PR in Review gibt frei"
assert not D.bereich_belegt({"bereich_bis_merge": False}, P, it_(13, "Active"), set()), "Schalter: offener PR gibt frei"
print("ALLE TESTS OK")
