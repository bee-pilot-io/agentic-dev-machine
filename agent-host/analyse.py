"""Analyse-Tickets (27.11.): Trägt ein Ticket das Label „Analyse“ (auch analysis/análisis), beantwortet der Agent
nur eine Frage bzw. analysiert eine Anforderung – kein Plan, kein Branch, keine Code-Änderung, kein PR.

Ablauf: Ready for Agent → Job ANALYSE (Planning) → Ergebnis als Kommentar „🔎 Analyse“, Ticket auf Done (Closed) und
eine kurze Meldung. Braucht der Agent Antworten, stellt er Fragen im üblichen Format (needs-human); nach den Antworten
läuft die Analyse erneut. Der Agent arbeitet in einer Wegwerf-Arbeitskopie von main; Schreibwerkzeuge und
Git-Schreibbefehle sind gesperrt, und der Dispatcher prüft danach, dass nichts verändert wurde.
"""
import re

from i18n import tr

ANALYSE_TAGS = ("analyse", "analysis", "análisis")
GESPERRT = ("Edit,Write,NotebookEdit,Bash(git commit:*),Bash(git push:*),Bash(git checkout:*),Bash(git switch:*),"
            "Bash(git branch:*),Bash(git merge:*),Bash(git rebase:*),Bash(git reset:*),Bash(git tag:*),Bash(gh pr:*),"
            "Bash(flow pr:*)")
ENDE = "ANALYSE_FERTIG"

PROMPT = """# Auftrag: Analyse ohne Code-Änderung

Ticket {ref} im Projekt {projekt} trägt das Label „Analyse“. Du **beantwortest eine Frage bzw. analysierst eine
Anforderung** – mehr nicht. Du änderst keinen Code, legst keinen Branch und keinen PR an, committest nichts und setzt
keine Status. Das Repo (`main`) ist ausgecheckt, nur zum Lesen.

## Ticket
**Titel:** {titel}

{beschreibung}

{kommentare}

## Vorgehen
1. Verstehe, was gefragt bzw. gefordert ist. Lies dazu Code, Specs (`.agent-rules/specs/`) und Doku – gezielt, nur was
   du für die Antwort brauchst.
2. Beantworte die Frage bzw. analysiere die Anforderung belegt: mit Fundstellen (Datei:Zeile), Annahmen getrennt von
   Fakten, Optionen mit Vor- und Nachteilen, wo es eine Entscheidung braucht, und einer klaren Empfehlung.
3. Bei einer Anforderung zusätzlich: Was ist betroffen, was fehlt, Risiken, grobe Größe, Vorschlag für Tickets
   (Titel + Akzeptanzkriterien) – aber lege keine an.

## Ergebnis
Deine letzte Nachricht ist das Ergebnis für den Menschen (Markdown, Regel 12: Wichtigstes zuerst, knapp). Letzte Zeile
genau `{ende}`.
Kannst du ohne Antwort eines Menschen nicht sinnvoll weitermachen, stelle stattdessen Fragen im Format
`## ❓ Offene Fragen` mit `### F1 – <Titel>`, `**Frage:**`, `**Warum relevant:**`, `**Optionen:**`
(`- **A)** … → Folge: …`) und `**Empfehlung des Agenten:**`, und beende mit der Zeile `WAITING_FOR_HUMAN`.
"""


def ist_analyse(it, has_tag):
    return any(has_tag(it, t) for t in ANALYSE_TAGS)


def _ohne_marker(text):
    zeilen = [z for z in (text or "").strip().splitlines() if z.strip() not in (ENDE, "WAITING_FOR_HUMAN")]
    return "\n".join(zeilen).strip()


def job_analyse(D, cfg, job):
    """Analyse-Job (Phase ANALYSE). D = dispatcher-Modul (Tracker-Client, Arbeitskopien, Läufe, Meldungen)."""
    p, wid = job["project"], job["wid"]
    it = D.ado.item(p["project"], wid)
    f = it["fields"]
    if f["System.State"] in ("Ready for Agent", "New"):
        D.ado.update_item(p["project"], wid, {"System.State": "Planning"})
    kommentare = D.ado.comments(p["project"], wid, top=12)
    verlauf = "\n\n".join(f"**{(c.get('createdBy') or {}).get('displayName', '?')}:** {D.html_to_text(c.get('text', ''))[:3000]}"
                          for c in reversed(kommentare))
    ref = D.hostlib.item_ref(p["project"], wid)
    beschreibung = D.html_to_text(f.get("System.Description") or "")[:12000]
    ak = D.html_to_text(f.get("Microsoft.VSTS.Common.AcceptanceCriteria") or "")
    if ak:
        beschreibung += "\n\n**Akzeptanzkriterien / Erwartung:**\n" + ak[:4000]
    prompt = PROMPT.format(ref=ref, projekt=p["project"], titel=f.get("System.Title", ""), beschreibung=beschreibung or "–",
                           kommentare=("## Bisherige Kommentare (älteste zuerst)\n" + verlauf) if verlauf else "", ende=ENDE)
    prompt += D.tracker_hinweis(p) + D.figma_hinweis() + D.SCHREIBREGELN + D.sprach_hinweis()
    modell, _, effort = str(cfg.get("analyse_modell") or "sonnet/high").partition("/")
    lp = D.logfile(p, wid, "ANALYSE")
    D.set_running(job, model=f"{modell}/{effort or 'high'}", log=str(lp))
    with D.worktree(p, "origin/main", f"AB{wid}-analyse") as wt:
        cmd = ["claude", "-p", prompt, "--model", modell, "--effort", effort or "high", "--dangerously-skip-permissions",
               "--max-turns", str(cfg.get("analyse_max_turns", 80)), "--output-format", "stream-json", "--verbose",
               "--disallowedTools", GESPERRT]
        rc, reason = D.run_logged(cmd, wt, lp, int(cfg.get("analyse_timeout_min", 45)) * 60, env=D.node_env())
        veraendert = D.git(wt, "status", "--porcelain", check=False).stdout.strip()
        neue_commits = D.git(wt, "log", "--oneline", "origin/main..HEAD", check=False).stdout.strip()
    outcome, result, is_error = D.parse_claude_result(lp)
    D.set_mem(p, wid, last_model=modell)
    D.journal_usage(p, wid, "ANALYSE", modell, effort or "high", lp)
    if is_error and D.LIMIT_RE.search(D.limit_text(result + "\n" + D.log_tail(lp, 15))):
        D.limit_hit("claude", D.limit_text(result + "\n" + D.log_tail(lp, 15)), cfg)
        return
    if veraendert or neue_commits:                    # Sperren umgangen? Arbeitskopie ist verworfen – nur festhalten
        D.journal("analyse_aenderung_verworfen", projekt=p["project"], item=wid, dateien=veraendert[:500])
    text = _ohne_marker(result)
    letzte = (result or "").strip().splitlines()[-1:] or [""]
    if letzte[0].strip() == "WAITING_FOR_HUMAN" or D.parse_fragen(text):
        D.ado.add_comment(p["project"], wid, text)
        D.ado.set_tags(p["project"], wid, add=["needs-human"])
        D.notify_questions(p, D.ado.item(p["project"], wid), force=True)
        D.journal("analyse_fragen", projekt=p["project"], item=wid)
        return
    if rc != 0 or reason or not text:
        raise RuntimeError(f"Analyse ohne Ergebnis ({reason or 'Exit ' + str(rc)}); Protokoll {lp}")
    D.ado.add_comment(p["project"], wid, "## 🔎 Analyse\n\n" + text)
    D.ado.update_item(p["project"], wid, {"System.State": "Closed"})
    kurz = re.sub(r"\s+", " ", re.sub(r"[#*`>_]", "", text))[:220]
    D.notify(tr("🔎 <b>Analyse fertig</b> · {link}\n{kurz}…", link=D.item_link(p["project"], wid), kurz=D.esc(kurz)),
             projekt=p["project"])
    D.journal("analyse_fertig", projekt=p["project"], item=wid)
