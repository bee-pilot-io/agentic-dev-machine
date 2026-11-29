"""Flow v3: eine Agenten-Sitzung je Ticket – von der Analyse bis zum Abschlussbericht.

Statt für jede Phase einen neuen Agenten ohne Gedächtnis zu starten (Plan, Umsetzung, Nacharbeit, Lotse, Lernen …),
führt eine Claude-Sitzung das Ticket durch: der Host setzt sie bei jedem Schritt mit `--resume` fort. Sie arbeitet in
einer eigenen, dauerhaften Arbeitskopie (Git-Worktree) bis zum Merge.

Schritte und Spalten:  Ready for Agent → ANALYSE (Analyse) → PLANUNG (Planning) → UMSETZUNG (In Development)
                       → REVIEW (In Review: Schnell-CI + unabhängiges Review, Befunde → NACHBESSERN) → Merge → BERICHT → Done
Fragen: In jedem Schritt darf die Sitzung fragen. Dann wartet sie (belegt keinen Platz), das Ticket trägt
`needs-human`, die Fragen stehen im F1/F2-Format im Ticket – damit erscheinen sie unter „Braucht dich“ und in Telegram.
Antwort im Dashboard oder als Kommentar im Ticket → dieselbe Sitzung macht genau dort weiter.

Zustand je Ticket: mem(p, wid)["sitzung"] = {schritt, id (Claude-Sitzung), wt, branch, wartet, frage_zeit,
frage_kommentar, antwort, befunde, bereiche, pr, review_runden}.
"""
import json
import os
import re
import time
from datetime import datetime
from pathlib import Path

SCHRITTE = ("ANALYSE", "PLANUNG", "UMSETZUNG", "NACHBESSERN", "BERICHT")
MODELL = {"ANALYSE": "opus", "PLANUNG": "opus", "UMSETZUNG": "sonnet", "NACHBESSERN": "sonnet", "BERICHT": "sonnet"}
EFFORT = {"ANALYSE": "high", "PLANUNG": "high", "UMSETZUNG": "medium", "NACHBESSERN": "medium", "BERICHT": "low"}
ZEIT = {"ANALYSE": "PLAN", "PLANUNG": "PLAN", "UMSETZUNG": "UMSETZUNG", "NACHBESSERN": "NACHARBEIT", "BERICHT": "PLAN"}
ZUEGE = {"ANALYSE": 80, "PLANUNG": 60, "UMSETZUNG": 200, "NACHBESSERN": 120, "BERICHT": 30}
HOST_MARKER = ("**Agent-Host", "## 🧭 Integrationsleitfaden", "## 🗺 Entwicklungsplan", "## ❓ Offene Fragen",
               "## 📬 Umsetzung", "## 🔧 Nachgebessert", "## ✅ Abschlussbericht", "<!-- agentic-fortschritt -->")
SPUR_SCHRITTE = ("UMSETZUNG", "NACHBESSERN", "REVIEW")      # Schritte zwischen Start der Umsetzung und Merge


def aktiv(cfg):
    return cfg.get("flow", "v3") == "v3"


def lesen(D, p, wid):
    return dict(D.mem(p, wid).get("sitzung") or {})


def setzen(D, p, wid, **kw):
    s = lesen(D, p, wid)
    s.update(kw)
    D.set_mem(p, wid, sitzung=s)
    return s


def ergebnis_datei(D, p, wid):
    d = D.hostlib_state_dir() / "sitzungen"
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{p['project']}-{wid}.json"


def status_setzen(D, p, wid, status, spalte=None):
    """State im Tracker; „Analyse“ gibt es nur bei Linear (ADO-Prozess ohne diese Spalte → Planning)."""
    try:
        D.ado.update_item(p["project"], wid, {"System.State": status})
    except Exception:
        if status == "Analyse":
            D.ado.update_item(p["project"], wid, {"System.State": "Planning"})
        else:
            raise
    if spalte:
        D.board_spalte(p, wid, spalte)


# ---------------------------------------------------------------- Arbeitskopie (bleibt bis zum Ende des Tickets)

def branch_name(D, p, wid, titel):
    ref = D.item_ref(p["project"], wid).replace("AB#", "AB")
    kurz = re.sub(r"[^a-z0-9]+", "-", (titel or "").lower()).strip("-")[:30].strip("-") or "ticket"
    return f"feature/{ref}-{kurz}"


def arbeitskopie(D, p, wid, titel=""):
    s = lesen(D, p, wid)
    wt = Path(s.get("wt") or (D.WORKTREES.parent / ".sitzungen" / f"{p['project']}-{wid}"))
    if (wt / ".git").exists():
        return wt
    base = Path(os.path.expanduser(p["path"]))
    branch = s.get("branch") or branch_name(D, p, wid, titel)
    with D.REPO_LOCKS[str(base)]:
        D.git(base, "fetch", "-q", "--prune", "origin")
        D.git(base, "checkout", "-q", "-f", "--detach", check=False)
        D.git(base, "worktree", "prune", check=False)
        D.git(base, "config", "submodule..agent-rules.ignore", "all")
        wt.parent.mkdir(parents=True, exist_ok=True)
        start = f"origin/{branch}" if D.git(base, "rev-parse", "--verify", "-q", f"origin/{branch}", check=False).returncode == 0 \
            else "origin/main"
        D.git(base, "worktree", "add", "-f", "-B", branch, str(wt), start)
    D.git(wt, "submodule", "update", "--init", "--remote", ".agent-rules", check=False)
    D.regelwerk_einsetzen(p, wt)
    try:
        D.erkenntnisse_einsetzen(base, wt)
    except Exception as e:
        D.log(f"Erkenntnisse einsetzen: {e!r}")
    setzen(D, p, wid, wt=str(wt), branch=branch)
    return wt


def arbeitskopie_weg(D, p, wid):
    s = lesen(D, p, wid)
    if not s.get("wt"):
        return
    wt, base = Path(s["wt"]), Path(os.path.expanduser(p["path"]))
    D.reste_beenden(wt)
    with D.REPO_LOCKS[str(base)]:
        D.git(base, "worktree", "remove", "--force", str(wt), check=False)
        D.remove_tree(wt)
        D.git(base, "worktree", "prune", check=False)
    setzen(D, p, wid, wt=None)


# ---------------------------------------------------------------- Einplanung (ersetzt die Item-Schleife des alten Flows)

def eigene_bereiche(D, s):
    return {b for b in map(D._bereich_norm, s.get("bereiche") or []) if b and b not in D.BEREICH_SAMMELDATEIEN}


def jobs(D, cfg, p, items, laufend):
    """Jobs des Flows v3 für ein Projekt: neue Sitzungen (Ready for Agent) und nächste Schritte bestehender."""
    out = []
    alle = {i["id"]: lesen(D, p, i["id"]) for i in items}
    in_arbeit = sum(1 for s in alle.values() if s.get("schritt") in ("PLANUNG",) + SPUR_SCHRITTE)
    wip = cfg.get("wip_tickets", 6)
    umsetzen = []
    for it in items:
        wid, f = it["id"], it["fields"]
        if f.get("Custom.AutonomyLevel") == "Human Only" or wid in laufend:
            continue
        s = alle.get(wid) or {}
        st = f["System.State"]
        if D.analyse.ist_analyse(it, D.has_tag):      # Analyse-Ticket: Frage beantworten, kein Code (analyse.py)
            if st in ("Ready for Agent", "Planning") and not (D.has_tag(it, "needs-human") or D.has_tag(it, "blocked")):
                out.append(dict(project=p, wid=wid, title=D.title(it), prio=D.PRIO["ANALYSE"], phase="ANALYSE"))
            continue
        if not s.get("schritt"):
            ruht = D.has_tag(it, "blocked") or D.has_tag(it, "needs-human")
            if st == "Ready for Agent" and not ruht:
                s = setzen(D, p, wid, schritt="ANALYSE", seit=D.jetzt_iso(), titel=D.title(it))
                try:
                    D.ado.update_item(p["project"], wid, {"Custom.Agent": D.agent_id("dev-agent")})
                except Exception as e:
                    D.log(f"Sitzung AB#{wid}: Zuweisung {e!r}")
                status_setzen(D, p, wid, "Analyse")
                D.journal("sitzung_start", projekt=p["project"], item=wid)
            elif st in ("Planning", "Active", "In Review", "Analyse") and not ruht and D.is_host_owned(it):
                s = uebernehmen(D, p, it)
            else:
                continue
            alle[wid] = s
        if s.get("schritt") in ("FERTIG", "REVIEW"):
            continue
        if s.get("wartet"):
            antwort = antwort_holen(D, p, it, s)
            if antwort is None:
                continue
            s = setzen(D, p, wid, wartet=False, antwort=antwort)
            D.journal("sitzung_antwort", projekt=p["project"], item=wid, schritt=s.get("schritt"))
        if s["schritt"] == "PLANUNG" and in_arbeit >= wip and not D.has_tag(it, "expedite"):
            continue
        if s["schritt"] == "UMSETZUNG":
            umsetzen.append(it)            # Reihenfolge entscheidet unten (Vorgänger, Bereiche, Board-Rang)
            continue
        out.append(dict(project=p, wid=wid, title=D.title(it), phase="SITZUNG", schritt=s["schritt"],
                        prio=D.PRIO["SITZUNG"] + (0 if s["schritt"] == "NACHBESSERN" else 1)))
    out += reihenfolge(D, p, umsetzen, alle)
    # Abschlussbericht nach dem Merge (das Ticket ist dann nicht mehr unter den offenen Items)
    offen = {i["id"] for i in items}
    for key, m in list(D.read_json("items").items()):
        proj, _, w = key.rpartition("#")
        s = (m or {}).get("sitzung") or {}
        if proj == p["project"] and s.get("schritt") == "BERICHT" and w.isdigit() and int(w) not in offen \
                and int(w) not in laufend:
            out.append(dict(project=p, wid=int(w), title=s.get("titel") or f"#{w}", phase="SITZUNG", schritt="BERICHT",
                            prio=D.PRIO["SITZUNG"] + 2))
    return out


def uebernehmen(D, p, it):
    """Ticket aus dem alten Ablauf übernehmen (Umstellung auf v3): mit offenem PR weiter ab Review bzw. Nachbessern
    (abgelehntes Review oder rote CI), sonst neu ab der Analyse."""
    wid = it["id"]
    for prid in reversed(D.linked_pr_ids(it, p["repo_id"]) or []):
        try:
            pr = D.ado.pr(p["project"], p["repo_id"], prid)
        except Exception:
            continue
        if pr.get("status") not in (None, "active"):
            continue
        branch = pr["sourceRefName"].replace("refs/heads/", "")
        if branch.startswith("agenten/"):
            continue
        stand = D.pr_stand(p, prid, D.ado.last_iteration(p["project"], p["repo_id"], prid))
        D.journal("sitzung_uebernommen", projekt=p["project"], item=wid, pr=prid)
        if stand.get("review") == "failed" or stand.get("ci") == "failed" or pr.get("mergeStatus") == "conflicts":
            befunde, _ = D.open_findings(p, wid)
            text = "\n".join(f"- **{st}** {t[:600]}" for st, _d, t, _ in befunde[:20]) or "Siehe PR (Review/CI)."
            setzen(D, p, wid, schritt="NACHBESSERN", pr=prid, branch=branch, titel=D.title(it), spur=True,
                   befunde="## Offene Befunde aus dem bisherigen Ablauf\n" + text
                   + ("\n\nAußerdem: Merge-Konflikt mit main." if pr.get("mergeStatus") == "conflicts" else ""))
            status_setzen(D, p, wid, "Active", "In Development")
        else:
            setzen(D, p, wid, schritt="REVIEW", pr=prid, branch=branch, titel=D.title(it), spur=True)
            if it["fields"]["System.State"] != "In Review":
                status_setzen(D, p, wid, "In Review", "In Review")
        return lesen(D, p, wid)
    D.journal("sitzung_uebernommen", projekt=p["project"], item=wid, pr=None)
    s = setzen(D, p, wid, schritt="ANALYSE", seit=D.jetzt_iso(), titel=D.title(it))
    status_setzen(D, p, wid, "Analyse")
    return s


def reihenfolge(D, p, kandidaten, alle):
    """Welche Tickets dürfen jetzt mit der Umsetzung beginnen? In Board-Reihenfolge (Rang; expedite zuerst):
    1. alle Vorgänger (Abhängigkeiten im Ticket, von der Analyse geplant) sind gemergt;
    2. kein Ticket mit überschneidenden Bereichen hält seine Spur (Umsetzung bis Merge) – und kein höher eingeordnetes
       Ticket mit überschneidenden Bereichen wartet davor (es reserviert die Bereiche). So entstehen keine
       Merge-Konflikte, und die Reihenfolge ist planbar statt Zufall des Starts."""
    belegt = {w: eigene_bereiche(D, s) for w, s in alle.items() if s.get("spur") and s.get("schritt") in SPUR_SCHRITTE}
    out = []
    for it in sorted(kandidaten, key=lambda i: 0 if D.has_tag(i, "expedite") else 1):     # stabil: sonst Board-Rang
        wid = it["id"]
        offen = D.offene_vorgaenger(p, it)
        if offen:
            if lesen(D, p, wid).get("wartet_auf") != offen:
                setzen(D, p, wid, wartet_auf=offen)
                D.set_mem(p, wid, wartet_auf=offen)          # Anzeige im Board (wartet_auf)
                D.journal("reihenfolge", projekt=p["project"], item=wid, wartet_auf=offen, grund="Vorgänger")
            continue
        b = eigene_bereiche(D, lesen(D, p, wid))
        konflikt = sorted(w for w, bb in belegt.items() if w != wid and b and bb and D.bereiche_ueberlappen(b, bb))
        if konflikt:
            if lesen(D, p, wid).get("wartet_auf_spur") != konflikt[0]:
                setzen(D, p, wid, wartet_auf_spur=konflikt[0])
                D.set_mem(p, wid, wartet_auf_bereich=konflikt)
                D.journal("reihenfolge", projekt=p["project"], item=wid, wartet_auf=konflikt, grund="Bereiche")
            belegt[wid] = b                                   # wartet – reserviert trotzdem vor den nachfolgenden
            continue
        if lesen(D, p, wid).get("wartet_auf") or lesen(D, p, wid).get("wartet_auf_spur"):
            setzen(D, p, wid, wartet_auf=[], wartet_auf_spur=None)
            D.set_mem(p, wid, wartet_auf=[], wartet_auf_bereich=[])
        belegt[wid] = b
        out.append(dict(project=p, wid=wid, title=D.title(it), phase="SITZUNG", schritt="UMSETZUNG",
                        prio=D.PRIO["SITZUNG"]))
    return out


def ticket_nr(ref):
    m = re.search(r"(\d+)\s*$", str(ref))
    return int(m.group(1)) if m else None


def vorgaenger_eintragen(D, p, wid, liste, grund="Analyse der Sitzung"):
    """Von der Analyse geplante Vorgänger als Abhängigkeit im Ticket eintragen (ohne Duplikate und Zyklen)."""
    nrn = [n for n in (ticket_nr(x) for x in liste or []) if n and n != wid]
    if not nrn:
        return []
    ids = D.ado.offene_item_ids(p["project"])
    items = D.ado.items(p["project"], ids) if ids else []
    offen = {i["id"] for i in items}
    kanten = {}
    for i in items:
        for v in D._rel_ids(i, "System.LinkTypes.Dependency-Reverse"):
            kanten.setdefault(v, set()).add(i["id"])
    neu = []
    for v in nrn:
        if v not in offen or wid in kanten.get(v, set()) or D._erreichbar(wid, v, kanten):
            continue                    # erledigt/unbekannt, schon verknüpft oder würde einen Zyklus bilden
        D.ado.vorgaenger_link(p["project"], wid, v, grund)
        kanten.setdefault(v, set()).add(wid)
        neu.append(v)
    if neu:
        D.journal("vorgaenger", projekt=p["project"], item=wid, vorgaenger=neu)
    return neu


def andere_tickets(D, p, wid):
    """Kurzliste aller anderen offenen Tickets für die Reihenfolge-Planung in der Analyse."""
    try:
        ids = [i for i in D.ado.offene_item_ids(p["project"]) if i != wid][:40]
        items = D.ado.items(p["project"], ids) if ids else []
    except Exception:
        return ""
    zeilen = []
    for i in items:
        s = lesen(D, p, i["id"])
        vor = D._rel_ids(i, "System.LinkTypes.Dependency-Reverse")
        zeilen.append(f"- {D.item_ref(p['project'], i['id'])} · {i['fields']['System.State']} · {D.title(i)[:90]}"
                      + (f" · Bereiche: {', '.join(s.get('bereiche') or [])[:200]}" if s.get("bereiche") else "")
                      + (f" · Vorgänger: {', '.join(D.item_ref(p['project'], v) for v in vor)}" if vor else ""))
    return "\n".join(zeilen)


# ---------------------------------------------------------------- Fragen und Antworten

def fragen_md(D, p, wid, fragen, kopf):
    teile = [f"## ❓ Offene Fragen – {D.item_ref(p['project'], wid)}\n\n{kopf} Bitte hier antworten (z. B. `F1: A`) oder im "
             "Dashboard unter „Braucht dich“. Die Sitzung wartet und macht danach genau an dieser Stelle weiter.\n"]
    for i, q in enumerate(fragen, 1):
        teile.append(f"### F{i} – {q.get('titel') or 'Frage'}\n**Frage:** {q.get('frage', '')}\n"
                     + (f"**Warum relevant:** {q['warum']}\n" if q.get("warum") else "") + "**Optionen:**")
        for o in q.get("optionen") or []:
            teile.append(f"- **{o.get('k', '?')}) {o.get('name', '')}** {o.get('text', '')}"
                         + (f" → Folge: {o['folge']}" if o.get("folge") else ""))
        if q.get("empfehlung"):
            teile.append(f"\n**Empfehlung des Agenten:** {q['empfehlung']}" + (f" – {q['begruendung']}" if q.get("begruendung") else ""))
        teile.append("")
    return "\n".join(teile)


def frage_stellen(D, p, wid, titel, fragen, kopf="Vor dem nächsten Schritt sind Fragen offen."):
    fragen = [q for q in fragen or [] if len(q.get("optionen") or []) >= 2] or [{
        "titel": "Wie weiter?", "frage": kopf, "optionen": [
            {"k": "A", "name": "Weiter wie vorgeschlagen", "text": "Die Sitzung entscheidet nach ihrer Empfehlung."},
            {"k": "B", "name": "Anders", "text": "Ich schreibe im Ticket, wie es weitergehen soll."}], "empfehlung": "A"}]
    c = D.ado.add_comment(p["project"], wid, fragen_md(D, p, wid, fragen, kopf))
    D.ado.set_tags(p["project"], wid, add=["needs-human"])
    setzen(D, p, wid, wartet=True, frage_zeit=c.get("createdDate") or datetime.utcnow().isoformat() + "Z",
           frage_kommentar=c.get("id"))
    D.journal("sitzung_frage", projekt=p["project"], item=wid, anzahl=len(fragen))
    D.push_recent(f"❓ {p['project']} AB#{wid}: Sitzung wartet auf Antwort")
    D.notify(D.tr("❓ <b>Frage</b> · {item}\n{titel}\n{frage}\nAntwort im Ticket oder unter „Braucht dich“ – die Sitzung "
                  "macht danach dort weiter.", item=D.item_link(p["project"], wid), titel=D.esc(titel[:80]),
                  frage=D.esc(D.kurz_fuer_handy(fragen[0].get("frage", ""), 200))), projekt=p["project"])


def antwort_holen(D, p, it, s):
    """Antwort auf die offene Frage: Kommentare nach der Frage (außer Host-Texten). Beantwortet ist sie, sobald ein
    Mensch geantwortet hat oder `needs-human` entfernt wurde (Dashboard/Telegram schreiben die Antwort als Kommentar
    und entfernen das Label). Sonst None."""
    seit = s.get("frage_zeit") or ""
    try:
        me = D.ado.me()["id"]
    except Exception:
        me = None
    neu, mensch = [], False
    for c in reversed(D.ado.comments(it_projekt(p), it["id"], top=30)):
        if c.get("id") == s.get("frage_kommentar") or (c.get("createdDate") or "") <= seit:
            continue
        text = D.html_to_text(c.get("text", "")).strip()
        if not text or text.startswith(HOST_MARKER):
            continue
        neu.append(text)
        if (c.get("createdBy") or {}).get("id") not in (None, "", me):
            mensch = True
    if not (mensch or not D.has_tag(it, "needs-human")):
        return None
    if D.has_tag(it, "needs-human"):
        D.ado.set_tags(p["project"], it["id"], remove=["needs-human"])
    return "\n\n".join(neu) or "Keine weitere Angabe – entscheide nach deiner Empfehlung und halte es als Annahme fest."


def it_projekt(p):
    return p["project"]


# ---------------------------------------------------------------- Ein Schritt der Sitzung

def auftrag(D, cfg, p, wid, s, schritt):
    """Text für diesen Schritt: beim ersten Aufruf die vollständige Anweisung samt Ticket, danach nur das Neue."""
    teile = []
    if not s.get("id"):
        grund = (D.BASE_DIR / "sitzung.md").read_text()
        it = D.ado.item(p["project"], wid)
        f = it["fields"]
        ticket = (f"# {D.item_ref(p['project'], wid)}: {f.get('System.Title', '')}\n\n## Beschreibung\n"
                  f"{D.html_to_text(f.get('System.Description') or '')}\n\n## Akzeptanzkriterien\n"
                  f"{D.html_to_text(f.get('Microsoft.VSTS.Common.AcceptanceCriteria') or '')}\n")
        verlauf = [D.html_to_text(c.get("text", ""))[:1500] for c in reversed(D.ado.comments(p["project"], wid, top=15))
                   if not D.html_to_text(c.get("text", "")).startswith("<!-- agentic-fortschritt")]
        if verlauf:
            ticket += "\n## Bisherige Kommentare im Ticket\n" + "\n\n---\n".join(verlauf[-8:]) + "\n"
        teile.append(grund.replace("$PROJECT", p["project"]).replace("$TICKET", D.item_ref(p["project"], wid))
                     .replace("$BRANCH", s.get("branch") or "").replace("$ERGEBNIS", str(ergebnis_datei(D, p, wid)))
                     + D.tracker_hinweis(p) + D.SCHREIBREGELN + D.sprach_hinweis() + "\n\n## Ticket\n" + ticket)
    if s.get("antwort"):
        teile.append(f"## Antwort des Menschen auf deine Frage\n{s['antwort']}\n")
    hinweis = {
        "ANALYSE": "## Jetzt: ANALYSE\nErstelle den Integrationsleitfaden (Ergebnis `text`, `bereiche`). Alle offenen "
                   "fachlichen Fragen jetzt (`status: frage`).\n\n**Reihenfolge planen:** Prüfe gegen alle anderen offenen "
                   "Tickets unten, welche vor diesem gemergt sein müssen – weil dieses Ticket darauf aufbaut oder denselben "
                   "Code bzw. dieselben Verträge ändert. Trage sie in `vorgaenger` ein (Kennungen, z. B. `KUN-12`); begründe "
                   "im Leitfaden kurz. Nur echte Abhängigkeiten, keine Ketten auf Verdacht.\n\n## Andere offene Tickets\n"
                   + (andere_tickets(D, p, wid) or "(keine)"),
        "PLANUNG": "## Jetzt: PLANUNG\nErstelle den konkreten Plan (Ergebnis `text` mit Schritten, Dateien, Tests; "
                   "`bereiche` vollständig und konkret).",
        "UMSETZUNG": "## Jetzt: UMSETZUNG\nSetze den Plan um. Kleine Commits auf dem aktuellen Branch, gezielt prüfen "
                     "(keine Volltests). Nicht pushen, keinen PR, keinen Status. Ergebnis: Kurzbericht in `text`, "
                     "`pr_titel`, `annahmen`.",
        "NACHBESSERN": "## Jetzt: NACHBESSERN\nBehebe die Befunde unten (nur diese), committe. `main` ist bereits "
                       "eingemischt; gibt es Konflikte, löse sie fachlich korrekt.\n\n" + (s.get("befunde") or ""),
        "BERICHT": "## Jetzt: BERICHT\nDer PR ist gemergt. Schreibe den Abschlussbericht für das Ticket (`text`): was "
                   "umgesetzt ist, Annahmen, wie geprüft, offene Punkte.",
    }[schritt]
    teile.append(hinweis + f"\n\nSchreibe am Ende das Ergebnis nach `{ergebnis_datei(D, p, wid)}`.")
    return "\n\n".join(teile)


def sitzungs_id(log_pfad):
    """Claude-Sitzung aus dem stream-json-Protokoll (init- bzw. result-Zeile)."""
    sid = None
    try:
        for z in open(log_pfad, encoding="utf-8", errors="replace"):
            if '"session_id"' in z:
                try:
                    sid = json.loads(z).get("session_id") or sid
                except ValueError:
                    pass
    except OSError:
        pass
    return sid


def ergebnis_lesen(D, p, wid):
    try:
        e = json.loads(ergebnis_datei(D, p, wid).read_text())
        return e if isinstance(e, dict) else {}
    except (OSError, ValueError):
        return {}


def job_sitzung(D, cfg, job):
    p, wid, schritt = job["project"], job["wid"], job["schritt"]
    s = lesen(D, p, wid)
    weg = D.backend(cfg, "claude")
    if weg != "abo":                    # Sitzungen brauchen Claude Code (fortsetzbar); API-Rückfall kann das nicht
        D.log(f"Sitzung AB#{wid}: wartet (Claude {'im Limit' if weg is None else 'nur per API'})")
        return
    wt = arbeitskopie(D, p, wid, job.get("title"))
    s = lesen(D, p, wid)
    if schritt in ("UMSETZUNG", "NACHBESSERN"):
        D.main_einmischen(wt)
        setzen(D, p, wid, spur=True)          # Spur belegt bis zum Merge (spur_frei)
    if schritt == "UMSETZUNG":                # „Planned“ = geplant und wartet; jetzt wird wirklich entwickelt
        status_setzen(D, p, wid, "Active", "In Development")
    ergebnis_datei(D, p, wid).unlink(missing_ok=True)
    modell = (cfg.get("sitzung_modell") or {}).get(schritt) or MODELL[schritt]
    effort = (cfg.get("sitzung_effort") or {}).get(schritt) or EFFORT[schritt]
    prompt = auftrag(D, cfg, p, wid, s, schritt)
    lp = D.logfile(p, wid, schritt if schritt != "NACHBESSERN" else "NACHARBEIT")
    D.set_running(job, model=f"{modell}/{effort}", log=str(lp))
    if cfg.get("notify_job_start", True):
        D.notify(D.tr("▶️ {phase} ({modell}) · {projekt} · {item}\n{titel}", phase=schritt.capitalize(), modell=modell,
                      projekt=D.esc(p["project"]), item=D.item_link(p["project"], wid), titel=D.esc(job["title"])))
    cmd = ["claude", "-p", prompt, "--model", modell, "--effort", effort, "--dangerously-skip-permissions",
           "--max-turns", str(ZUEGE[schritt]), "--output-format", "stream-json", "--verbose"]
    if s.get("id"):
        cmd += ["--resume", s["id"]]
    rc, reason = D.run_logged(cmd, wt, lp, cfg["timeouts_min"][ZEIT[schritt]] * 60, env=D.node_env())
    D.journal_usage(p, wid, schritt, modell, effort, lp)
    sid = sitzungs_id(lp) or s.get("id")
    setzen(D, p, wid, id=sid, antwort=None, titel=job.get("title"))
    tail = D.limit_text(D.log_tail(lp, 15))
    if reason == "api_limit" or (rc not in (0, None) and D.LIMIT_RE.search(tail)):
        D.limit_hit("claude", tail, cfg)
        return                           # gleicher Schritt beim nächsten Mal, Sitzung bleibt
    e = ergebnis_lesen(D, p, wid)
    if reason in ("timeout", "stalled") or not e.get("status"):
        n = int(s.get("fehlversuche") or 0) + 1
        setzen(D, p, wid, fehlversuche=n)
        if n >= 2:
            frage_stellen(D, p, wid, job["title"], [], f"Schritt {schritt} endete zweimal ohne Ergebnis "
                          f"({reason or 'kein Ergebnis'}). Weitermachen oder selbst ansehen?")
        return
    setzen(D, p, wid, fehlversuche=0)
    ergebnis_anwenden(D, cfg, p, wid, schritt, e, wt, job["title"])


def ergebnis_anwenden(D, cfg, p, wid, schritt, e, wt, titel):
    status, text = e.get("status"), str(e.get("text") or "").strip()
    if e.get("bereiche"):
        setzen(D, p, wid, bereiche=[str(b) for b in e["bereiche"]][:40])
    if e.get("vorgaenger") and schritt in ("ANALYSE", "PLANUNG"):
        try:
            vorgaenger_eintragen(D, p, wid, e["vorgaenger"])
        except Exception as ex:
            D.log(f"Sitzung AB#{wid}: Vorgänger eintragen {ex!r}")
    if status in ("frage", "blockiert"):
        if text and schritt in ("ANALYSE", "PLANUNG"):
            D.ado.add_comment(p["project"], wid, ("## 🧭 Integrationsleitfaden (Entwurf)\n\n" if schritt == "ANALYSE"
                                                 else "## 🗺 Entwicklungsplan (Entwurf)\n\n") + text)
        frage_stellen(D, p, wid, titel, e.get("fragen") or [],
                      "Die Sitzung ist blockiert: " + D.kurz_fuer_handy(text, 300) if status == "blockiert"
                      else "Vor dem nächsten Schritt sind Fragen offen.")
        return
    if schritt == "ANALYSE":
        D.ado.add_comment(p["project"], wid, "## 🧭 Integrationsleitfaden\n\n" + text)
        setzen(D, p, wid, schritt="PLANUNG")
        status_setzen(D, p, wid, "Planning")
    elif schritt == "PLANUNG":
        bereiche = ", ".join(lesen(D, p, wid).get("bereiche") or [])
        D.ado.add_comment(p["project"], wid, "## 🗺 Entwicklungsplan v1\n\n" + text + (f"\n\nBEREICHE: {bereiche}" if bereiche else ""))
        setzen(D, p, wid, schritt="UMSETZUNG")
        status_setzen(D, p, wid, "Active", "Planned")
    elif schritt in ("UMSETZUNG", "NACHBESSERN"):
        s = lesen(D, p, wid)
        if D.git(wt, "rev-list", "--count", "origin/main..HEAD", check=False).stdout.strip() in ("", "0"):
            frage_stellen(D, p, wid, titel, [], "Die Umsetzung hat keine Änderung gegenüber `main` ergeben. Ist das "
                          "Ticket schon erfüllt, oder fehlt eine Information?")
            return
        D.git(wt, "push", "-q", "-u", "origin", f"HEAD:refs/heads/{s['branch']}", "--force-with-lease")
        if not s.get("pr"):
            pr_titel = str(e.get("pr_titel") or titel)[:200]
            if D.item_ref(p["project"], wid).replace("AB#", "") not in pr_titel:
                pr_titel = f"{D.item_ref(p['project'], wid)} {pr_titel}"
            annahmen = "\n".join(f"- {a}" for a in e.get("annahmen") or [])
            pr = D.ado.pr_anlegen(p["project"], p["repo_id"], s["branch"], "main", pr_titel,
                                  text + (f"\n\n## Annahmen\n{annahmen}" if annahmen else "")
                                  + f"\n\n{D.item_ref(p['project'], wid)}", work_item=wid)
            setzen(D, p, wid, pr=pr)
        D.ado.add_comment(p["project"], wid, ("## 📬 Umsetzung\n\n" if schritt == "UMSETZUNG" else "## 🔧 Nachgebessert\n\n") + text)
        D.ado.set_tags(p["project"], wid, remove=["changes-requested"])
        setzen(D, p, wid, schritt="REVIEW", befunde=None)
        status_setzen(D, p, wid, "In Review", "In Review")
        D.push_recent(f"📬 {p['project']} AB#{wid}: {'PR erstellt' if schritt == 'UMSETZUNG' else 'nachgebessert'}")
    elif schritt == "BERICHT":
        D.ado.add_comment(p["project"], wid, "## ✅ Abschlussbericht\n\n" + text)
        arbeitskopie_weg(D, p, wid)
        setzen(D, p, wid, schritt="FERTIG", ende=D.jetzt_iso())
        D.journal("sitzung_fertig", projekt=p["project"], item=wid)


# ---------------------------------------------------------------- Rückmeldungen aus CI, Review und Merge

def nachbessern(D, p, wid, befunde):
    s = lesen(D, p, wid)
    if not s.get("schritt"):
        return False
    setzen(D, p, wid, schritt="NACHBESSERN", befunde=str(befunde)[:12000])
    D.ado.set_tags(p["project"], wid, remove=["changes-requested"])
    D.board_spalte(p, wid, "In Development")
    return True


def review_ergebnis(D, cfg, p, wid, pr, verdict, rnd):
    """Review nicht bestanden → Befunde zurück an dieselbe Sitzung. Nach max_review_rounds fragt die Sitzung den
    Menschen (statt Lotse/Eskalationsknöpfe). True = behandelt."""
    s = lesen(D, p, wid)
    if not s.get("schritt"):
        return False
    runden = int(s.get("review_runden") or 0) + 1
    setzen(D, p, wid, review_runden=runden)
    befunde, _ = D.open_findings(p, wid)
    text = "\n".join(f"- **{st}** {('`' + d + '`: ') if d else ''}{t[:600]}" for st, d, t, _ in befunde[:20]) \
        or "Siehe Review-Kommentar im PR."
    if runden >= cfg.get("max_review_rounds", 2):
        setzen(D, p, wid, schritt="NACHBESSERN", befunde="## Review-Befunde\n" + text)
        frage_stellen(D, p, wid, s.get("titel") or "", [{
            "titel": "Review findet weiter Blocker", "frage": f"Nach {runden} Runden ist das Review noch nicht bestanden. Wie weiter?",
            "optionen": [{"k": "A", "name": "Noch eine Runde", "text": "Die Sitzung behebt die Befunde (mit deinem Hinweis, falls du einen schreibst)."},
                         {"k": "B", "name": "Befund nicht relevant", "text": "Du begründest kurz; die Sitzung hält es im PR fest, das Review prüft erneut."},
                         {"k": "C", "name": "Ich übernehme", "text": "Die Sitzung wartet weiter, bis du dich meldest."}],
            "empfehlung": "A"}], "Das Review findet weiter Blocker:\n\n" + text[:1500])
        setzen(D, p, wid, review_runden=0)
        return True
    nachbessern(D, p, wid, "## Review-Befunde\n" + text)
    return True


def ci_ergebnis(D, p, wid, text):
    """CI rot → Fehler zurück an dieselbe Sitzung. True = behandelt."""
    return nachbessern(D, p, wid, "## CI rot – letzte Zeilen\n```\n" + str(text)[-4000:] + "\n```")


def gemerged(D, p, wid, titel):
    s = lesen(D, p, wid)
    if not s.get("schritt") or s.get("schritt") in ("BERICHT", "FERTIG"):
        return False
    setzen(D, p, wid, schritt="BERICHT", titel=titel, spur=False)
    return True
