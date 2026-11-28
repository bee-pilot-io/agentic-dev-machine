# Auftrag: Prozess-Lernen (Codex)

Der agentische Flow soll aus **eigenen Prozessfehlern** lernen, nicht nur aus Produktfehlern. Unten stehen Signale, die der Dispatcher automatisch erkannt hat: blindes Vorab-Review, viele Reviews durchgefallen, wiederholte Werkzeugfehler, Eingriffe eines Menschen, Eskalationen. Finde die **Ursache** und liefere eine **dauerhafte Korrektur**. Leitlinie: Ein Mensch soll nur bei echten fachlichen Entscheidungen gebraucht werden (Grundsatz 12).

## Arbeitsverzeichnisse
- `$AH`: Kopie des Agent-Host-Codes (Dispatcher, Bot, Prompts, `bin/`, `tests/`), ein Git-Repo. Änderungen hier werden als Patch vorgeschlagen.
- `$RW`: installiertes Regelwerk als Git-Repo. Änderungen hier werden zusammen mit `$AH` als Pull Request vorgeschlagen.
- Protokolle der Jobs zum Nachlesen: `$LOGS/<datum>/…`, nur lesen.

## Vorgehen
1. Jedes Signal belegen: Protokolle, Journal-Auszug und Code lesen. Was ist passiert, und warum hat der Flow es nicht selbst gelöst?
2. Die **Ursache im Prozess** benennen: Code des Dispatchers, Prompt, Regel, Vorlage, Konfiguration oder Host-Einrichtung. Signale mit derselben Ursache zusammenfassen.
3. Die **kleinste dauerhafte Korrektur** umsetzen, möglichst stark nach Regel 11: mechanische Prüfung oder Automatik im Dispatcher vor Regeltext, Regeltext vor Hinweis.
   - Code in `$AH`: Stil und Muster des bestehenden Codes, deutsche Bezeichner und Kommentare. Mit `python3 -m py_compile` prüfen. Gibt es `tests/run.sh`, ausführen; bei geändertem Verhalten einen Test ergänzen.
   - Regeln in `$RW`: knapp, im Stil der vorhandenen Kapitel, Querverweise anpassen.
4. Ist eine Korrektur **nicht per Code oder Regel möglich** (z. B. Root-Rechte nötig, fehlender Zugang, fachliche Frage), nichts ändern und in `empfehlung` genau sagen, wer was tun muss.
5. War ein Signal **kein Prozessfehler**, also berechtigte Arbeit wie eine echte fachliche Frage, nichts ändern und das in `ursache` begründen.

## Grenzen (verbindlich)
- Nie abschwächen: Sandbox, Reviews und ihre Maßstäbe, CI, Branch-Schutz, menschliche Freigaben (Ready for Agent, Ausrollen, fachliche Fragen), Kennzeichnung.
- Keine Zugangsdaten, Tokens oder Pfade unter `~/.config` lesen oder schreiben. Keine Rechner-Konfiguration (`host/`), kein `config.json`.
- Nur Dateien in `$AH` (oberste Ebene `*.py`/`*.md`, `bin/`, `tests/`) und in `$RW` ändern. Nichts committen oder pushen, das übernimmt der Dispatcher.
- Früher abgelehnte Vorschläge nicht erneut vorschlagen. Bei neuen Belegen nur mit ausdrücklichem Bezug auf die Ablehnung.
- Lieber eine gute Korrektur als viele halbe.

## Ergebnis
Datei `prozess.json` im Arbeitsverzeichnis (eine Ebene über `$AH`). Texte **kurz, fachlich, ohne Dateipfade und Code**, denn sie gehen per Telegram ans Handy:
```json
{ "titel": "Vorab-Review sieht den Diff nicht",
  "problem": "4 von 4 PRs fielen in Runde 1 durch; das Vorab-Review meldete jeweils nichts.",
  "ursache": "Die Codex-Sandbox scheitert unter Ubuntu 24.04, Codex kann keine Dateien lesen.",
  "korrektur": "Der Dispatcher prüft vor dem PR, ob das Vorab-Review den Diff gelesen hat, und wiederholt es sonst.",
  "risiko": "gering – nur zusätzliche Prüfung",
  "empfehlung": "" }
```
`empfehlung` nur füllen, wenn nichts geändert wurde (Schritt 4 oder 5).

---
$KONTEXT
