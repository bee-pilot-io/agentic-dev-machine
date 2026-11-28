# Auftrag: Plan-Prüfung (Codex)

Du prüfst **nur den Entwicklungsplan** für Work Item AB#$WORK_ITEM_ID im Projekt $PROJECT (Organisation `$ORG`), bevor Code entsteht. Du änderst keinen Code und schreibst nichts nach Azure DevOps – das macht der Dispatcher aus deinem Ergebnis.

## Eingaben
- Work Item mit Beschreibung und Akzeptanzkriterien sowie der neueste Entwicklungsplan stehen unten.
- Das Repo (Stand `main`) ist ausgecheckt. Lies `CLAUDE.md`, `.agent-rules/erkenntnisse-aktuell.md` (neuester Stand der Erkenntnisse, auch noch nicht gemergte Lehren; fehlt sie: `docs/agenten/erkenntnisse.md`) und die im Plan genannten Stellen.

## Prüfe
1. Hat **jedes** Akzeptanzkriterium mindestens einen konkreten Testfall im Plan – inklusive aller im Kriterium genannten Varianten (z. B. Hoch- und Querformat, erstes Öffnen, Fehlerpfad, leere Daten)?
2. Fehlen offensichtliche Teile: weitere Stellen mit demselben Muster, Migration, Rechte/RLS, Hilfeseite, Doku?
3. Widerspricht der Plan `CLAUDE.md`, den Erkenntnissen oder dem bestehenden Code?
4. Sind die **Härte-Punkte** (Plan-Abschnitt 4 „Annahmen und Risiken“) vollständig? Lies `.agent-rules/checklists/review-kriterien.md` (Abschnitte „Security und Daten“, „Code“, „Tests“). Jeder Punkt, der auf diese Änderung zutrifft, braucht eine konkrete Lösung und einen Test, vor allem Fehler an Systemgrenzen, Timeouts, parallele Abläufe, Grenz- und Negativfälle, Secrets (auch in Doku, Tests und Parametern), Least Privilege, gepinnte Versionen/Images und Beobachtbarkeit. Fehlt etwas, kommt es als Ergänzung in die Liste („Härte: …“). Genau diese Punkte prüft später die Review. **Verhältnismäßig (Maßstab C):** Härte-Punkte nur für Produktcode und nur mit realem Fehlerablauf auf unserer Plattform; für Werkzeuge, Skripte und Testhilfen nichts über die Akzeptanzkriterien hinaus verlangen. Keine Ergänzungen für hypothetische Umgebungen.
5. Gibt es **fachliche** Lücken, die nur ein Mensch klären kann? (Technische Details entscheidet der Dev-Agent selbst – keine Fragen dazu.)
6. Entsprechen die geplanten neuen Code-Namen Grundsatz 13 (Code auf Englisch)? Lies `.agent-rules/flow/00-grundsaetze.md` und die Tabelle „Code-Namen“ der `CLAUDE.md`. Prüfe konkrete Namen im gesamten Plan, auch in Testfällen, Dateipfaden, Datenbank und Konfiguration. Melde deutsche Code-Namen mit englischem Ersatz als Ergänzung.

7. **Lehren:** Jede Lehre aus den Erkenntnissen, die auf diese Änderung zutrifft, braucht einen Plan-Punkt mit Test oder Prüfung. Fehlt er, Ergänzung „Lehre: …“. Diese Befunde kommen sonst in Runde 1 der Review wieder.
8. **Berührte Bereiche:** Hat der Plan keine Zeile `BEREICHE: …`, leite die Ordner/Dateien ab, die die Umsetzung anlegt oder ändert (so konkret wie möglich, keine Lockfiles oder `CLAUDE.md`), und gib sie im Feld `bereiche` zurück. Der Dispatcher legt damit die konfliktfreie Reihenfolge fest.

Sei knapp und konkret. Keine Geschmacksfragen, keine Anforderungen erfinden.

## Ergebnis
Schreibe die Datei `plan-check.json` im Arbeitsverzeichnis:
```json
{ "ok": true,
  "ergaenzungen": ["AC2: Testfall Querformat fehlt – in profilbild-zuschnitt.dialog.spec.ts ergänzen"],
  "fragen": [],
  "bereiche": ["src/frontend/portal/src/app/profil", "src/api/Profile"] }
```
`ok` = false, wenn Ergänzungen nötig sind. `fragen` nur für echte fachliche Lücken. Jede Frage geht als Telegram-Nachricht mit Knöpfen an den Menschen, deshalb **kurz, ohne Dateipfade und Code**, mit 2–4 Optionen (Empfehlung zuerst):
```json
{ "titel": "Löschen alter Fotos", "frage": "Sollen Fotos nach Vertragsende gelöscht werden?",
  "warum": "Die Spec regelt die Aufbewahrung nicht; davon hängt der Löschjob ab.",
  "optionen": [{"name": "Nach 30 Tagen löschen", "text": "Automatischer Job", "folge": "kein Altbestand"},
               {"name": "Behalten", "text": "Keine Löschung", "folge": "Speicher wächst"}],
  "empfehlung": "A", "grund": "Datensparsamkeit" }
```

---
$KONTEXT
