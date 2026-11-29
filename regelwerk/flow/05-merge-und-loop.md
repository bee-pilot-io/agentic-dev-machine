# 05 – Merge und automatische Weiterarbeit

## Merge
- Der Merge passiert **ausschließlich** über Auto-Complete des PRs, sobald alle Branch Policies erfüllt sind:
  - PR-Status `bee-agent/ci` (lokale CI: Build, Lint, Typen, Tests) = succeeded
  - PR-Status `bee-agent/review` (Review-Agent bestanden) = succeeded
  - verknüpftes Work Item vorhanden
  - alle Kommentar-Threads aufgelöst (MINOR/INFO dürfen auf „Won't fix“ stehen)
- Merge-Strategie: **Squash**. Commit-Message: PR-Titel + `AB#<id>`.
- Quellbranch wird gelöscht, verknüpfte Work Items werden auf `Closed` gesetzt.
- Einrichtung der Policies: [08-lokaler-betrieb.md](08-lokaler-betrieb.md#merge-absicherung-ohne-pipelines).

## Loop
Der **Dispatcher** auf dem Agent-Host ([08-lokaler-betrieb.md](08-lokaler-betrieb.md)) fragt die Boards dauerhaft ab und startet die Arbeit, sobald es welche gibt: neue `Ready`-Items, beantwortete Fragen, Nacharbeit, offene Reviews.

Jeder Job:
1. aktualisiert `.agent-rules` auf den neuesten Stand (`git submodule update --remote`),
2. bearbeitet **ein** Item in **einer** Phase (Planung, Umsetzung, CI, Review),
3. endet mit einem eindeutigen Ergebnis, aus dem der Dispatcher den nächsten Job ableitet.

## Schutzmechanismen
- **Parallele Plätze mit eigenen Arbeitskopien** ([08](08-lokaler-betrieb.md)): kein Job stört einen anderen; höchstens 2 Umsetzungen je Repo, nie zwei mit überschneidenden Bereichen. Entsteht trotzdem ein Merge-Konflikt mit `main`, löst ihn der Dev-Agent in der Nacharbeit.
- **Fertig machen vor neu planen**: Geplant wird nur, solange geplante, noch nicht begonnene Items (`Active` ohne PR) plus laufende Planungen unter `max_geplant` (4) liegen; `expedite` ist ausgenommen. Mehr Vorausplanung erhöht nur die Wartezeit (2026-11-23: 15 Items `Active`, 3 h nichts auf Done). Umsetzungen begrenzen die Plätze (2 je Repo) und die Reihenfolge über überschneidende Bereiche ([01](01-lebenszyklus.md#reihenfolge-ohne-merge-konflikte)).
- **Flow v3 – eine Sitzung je Ticket:** Dieselbe Agenten-Sitzung führt das Ticket von der Analyse (Integrationsleitfaden, alle Fragen) über Planung und Umsetzung bis zum Abschlussbericht; Review- und CI-Befunde gehen an sie zurück. Fragen gibt es in jedem Schritt: Die Sitzung wartet (needs-human, Fragen im Ticket und unter „Braucht dich“) und macht nach der Antwort genau dort weiter. Lotse, Lernen je Ticket und Ketten-Analyse entfallen.
- **Klärung vorab (nur flow: alt):** Fragen an den Menschen gibt es nur in der Planung, gebündelt. Mit offenen Fragen geht das Ticket mit dem Label `klaerung` zurück ins Backlog; der Mensch antwortet im Ticket (und entfernt das Label) oder im Dashboard unter „Braucht dich“ (entfernt es selbst), danach plant der Host neu. Umsetzung, Nacharbeit, CI, Review und Merge laufen ohne Rückfragen – Annahmen stehen in der PR-Beschreibung.
- **Spuren ohne Konflikte:** Jeder Plan nennt seine `BEREICHE`. Ein Item hält sie bis zum Merge; Items mit überschneidenden Bereichen laufen nacheinander, alle anderen parallel (`max_impl_per_repo` Spuren).
- **Ein Prüftor** (Grundsatz 14): CI und Agent-Review laufen parallel, das Review hat höchstens zwei Runden. Gemergt wird, wenn beide grün sind. Die PR-CI ist eine **Schnellprüfung** (Ziel unter 5 Minuten): Build und Prüfungen des geänderten Bereichs; der Agent-Host setzt dafür `CI_SCHNELL=1`, das CI-Skript des Projekts wertet es aus. Die **volle Testsuite** und die **Härtetests** (Volltest der Umgebung, Figma-Vergleich aller Bausteine, Schwachstellen, Selbsttests der Skripte) laufen **nachgelagert auf `main`**: nach Merges höchstens alle 6 Stunden (`integration_ci_min`) und jede Nacht; Rot ergibt einen Bug mit `expedite`. Vorrang hat der gleichmäßige Fluss. Schritte mit Timing, Netz oder Containern wiederholt die CI bei einem Fehler einmal. Keine Plan-Prüfung, kein Vorab-Review. Nach Runde 2 mit offenem BLOCKER entscheidet zuerst der Ticket-Lotse, dann ein Mensch ([06](06-eskalation.md#ticket-lotse-vor-dem-menschen)).
- **Leere Queue**: kein Modellaufruf.
- **Engpass-Vorrang**: Bei gleicher Priorität bedient der Dispatcher zuerst das Item, an dem die meisten offenen Items (direkt oder über Ketten) hängen – für CI, Review, Nacharbeit und Umsetzung. Umsetzung und Nacharbeit eines Engpasses (ab 3 wartenden Items) laufen mit Opus.
- **Vorausplanung begrenzt**: Warten bereits 6 geplante Items in `Active` nur auf Vorgänger (`max_vorausgeplant`), plant der Agent keine weiteren Items, deren Vorgänger noch nicht auf `main` sind. Items ohne offene Vorgänger und `expedite` sind ausgenommen. So zeigt „In Development“ Arbeit, nicht Wartezeit.
- **Flow-Wächter**: Ist für ein Projekt kein Claude-Job möglich, obwohl offene Items existieren, kommt **eine** Meldung aufs Handy: woran es hängt (Engpass mit Grund) und welche Items ohne offene Vorgänger freigegeben werden könnten (je ein Knopf). Die Freigabe bleibt beim Menschen (Grundsatz 2); gleiche Lage wird höchstens alle 4 h gemeldet.
- **Fehlgeschlagener Job** (Absturz, Zeitlimit): Bei Zeitlimit in Umsetzung/Nacharbeit sichert der Dispatcher zuerst den Zwischenstand und setzt auf dem Branch fort ([08](08-lokaler-betrieb.md)). Sonst bekommt das Item `blocked` mit Fehlerbeschreibung; die Blocker-Prüfung des Dispatchers nimmt es automatisch erneut auf. Meldung aufs Handy erst, wenn die Neuversuche erschöpft sind ([08](08-lokaler-betrieb.md#blocker-prüfung)).
- **Laufzeitgrenze**: Zeitlimit je Phase (siehe 08) und `--max-turns` je Session.
- **Nutzungslimits** der Abos: siehe [07-modellwahl.md](07-modellwahl.md#nutzungslimits).

## Lernen nach jedem Zyklus
Nach jedem geschlossenen und jedem eskalierten Item läuft der Lern-Job und schlägt verallgemeinerte Lehren mit Gegenmaßnahme per PR vor. Wiederholte Fehler verschärfen die Gegenmaßnahme ([11-wissen-und-lernen.md](11-wissen-und-lernen.md)).
