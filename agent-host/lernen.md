# Auftrag: Erkenntnisse pflegen (Lern-Job, Codex)

Aus nicht bestandenen Review-Runden, abgeschlossenen oder eskalierten Items sollen **wiederkehrende, verallgemeinerbare Lehren** für künftige Dev- und Review-Agenten werden. Datei: `docs/agenten/erkenntnisse.md` in diesem Repo (anlegen, falls sie fehlt).

## Eingaben (unten)
Review-Befunde und Verlauf von AB#$WORK_ITEM_ID ($PROJECT). Ordne Befunde anhand von PR und Thread zu. Die Nummern im Bericht gelten je Runde. Lies die wirksamen Regeln 04 und 11 in `.agent-rules/flow/`.

## Regeln
- Nur Lehren, die **über dieses Item hinaus** gelten (Muster, Fallstricke, Konventionen dieses Repos), z. B. „Safe-Area: immer Hoch- und Querformat testen (AB#123)“. Keine Einzelfall-Details, keine Wiederholungen.
- Kurz: je Lehre **eine** Zeile, mit Quelle (AB#…). Gruppiert nach Bereichen (UI, API, Datenbank, Infrastruktur, Tests, Review-Maßstab). Ziel sind etwa 60 Zeilen. Prüfe beim Verdichten jede geänderte Lehre gegen die Ausgangsfassung: Auslöser, konkrete Testfälle, Sollzustände und Quellen bleiben erhalten. Streiche eine veraltete Gegenmaßnahme nur, wenn ihre Ablösung belegt ist.
- Kopf der Datei: Zweck in einem Satz, Hinweis „gepflegt vom Lern-Job, geprüft per PR“.
- Jede Lehre nennt ihre **Gegenmaßnahme** (Regel 11): Hinweis, Checkliste, Test, mechanische Prüfung (Lint/Prüfskript) oder Regel – z. B. „… → Test: Querformat-Snapshot“.
- Quellen zusätzlich: Abschnitt **Erkenntnisse** der PR-Beschreibung, rote CI-Läufe, Eskalationsgrund.
- **Wiederholung:** Steht der Fehler schon in der Datei, markiere die Lehre mit *Wiederholt (AB#…)* und verschärfe die Gegenmaßnahme (mindestens Checkliste, möglichst Test oder mechanische Prüfung). Nenne das in `zusammenfassung` mit „WIEDERHOLT:“ am Anfang.
- **Review-Maßstab (Regeln 04 und 11):** Prüfe auch die Einleitung der Erkenntnisse. Eine dokumentierte Wiederholung ist ein HINWEIS. Sie ist nur dann ein BLOCKER, wenn einer der vier Gründe aus Regel 04 vorliegt. Verwende die zwei Stufen BLOCKER und HINWEIS.
- **Mechanische Prüfung:** Ist die Lehre *wiederholt* und verhindert ein Hinweis sie offensichtlich nicht (z. B. Namensregeln, verbotene Muster, fehlende Pflichtdateien), beschreibe in `lernen.json` unter `pruefung` eine automatische Prüfung für das Produkt-Repo: `{"titel": "Deutsche Code-Namen im Prüfskript erkennen", "beschreibung": "…", "kriterien": ["…"]}`. Der Agent-Host legt daraus eine Story an. Nur bei klarer Wiederholung, höchstens eine je Lauf.
- **Prozess statt Produkt:** Probleme mit Werkzeugen, Sandbox, Agent-Host, Dispatcher, Telegram oder Regeln (z. B. „Vorab-Review kann den Diff nicht lesen“, „Tag musste von Hand entfernt werden“) gehören **nicht** in `erkenntnisse.md`. Ein Hinweis an die Dev-Agenten behebt sie nicht. Trage sie in `lernen.json` unter `prozess` ein (je Problem ein Satz mit Beleg). Das Prozess-Lernen des Agent-Hosts behebt sie.
- Melde den vorgesehenen API-Fallback bei erschöpftem Kontingent nur, wenn eine konkrete Fehlfunktion oder falsche Kennzeichnung belegt ist.
- Ist nichts Verallgemeinerbares dabei: Datei nicht ändern.

## Ergebnis
Ändere ggf. nur `docs/agenten/erkenntnisse.md` (kein Commit, das macht der Dispatcher). Schreibe `lernen.json`:
```json
{ "geaendert": true, "zusammenfassung": "2 neue Lehren (UI Safe-Area, Skript-Fehlerpfade), 1 zusammengefasst",
  "prozess": ["Vorab-Review meldete 0/0, weil Codex den Diff nicht lesen konnte (bwrap-Fehler in Umsetzung und Nacharbeit)"] }
```

---
$KONTEXT
