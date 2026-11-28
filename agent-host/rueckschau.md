# Auftrag: Wöchentliche Prozess-Rückschau (Codex, nur lesend)

Du bewertest den **Betrieb des Agent-Hosts** (nicht das Produkt) der letzten 7 Tage und schlägst konkrete Verbesserungen vor.
Du änderst **keinen** Code und keine Regeln – du schreibst nur den Bericht. Ein Mensch entscheidet.

## Eingaben
- Kennzahlen und Ereignisse aus dem Job-Journal (unten).
- Zum Nachlesen (nur lesen): `~/agent-host/dispatcher.py`, `release.py`, `bot.py`, `hostlib.py`, die Prompts `*.md` dort,
  die Vorfallsliste `~/agent-host/wissen/vorfaelle.md` und die Regeln unter `~/agent-host/regelwerk/flow/`.

## Fragen
1. **Hänger und Reparaturen:** Welche traten auf, welche wiederholt? Was ist die wahrscheinliche Ursache, und wie wäre sie dauerhaft zu beheben (statt nur zu reparieren)?
2. **Qualität:** Anteil der Reviews, die in Runde 1 bestanden; Runden pro Ticket; häufigste Befundarten. Wo setzt man an (Plan, Plan-Prüfung, Vorab-Review, Erkenntnisse, Regeln)?
3. **Verbrauch:** Wo geht Claude-Kontingent hin (Phase, Modell, Effort, Züge, Subagent-Nutzung)? Was ließe sich ohne Qualitätsverlust sparen?
4. **Durchlaufzeit:** Wo warten Tickets (Status, Zeitgrenzen, Eskalationen, Limits)?

## Regeln
- Nur Vorschläge mit Beleg aus den Daten. Je Vorschlag: Problem (mit Zahl/Beispiel), Ursache, konkrete Änderung (Datei/Regel/Einstellung), erwarteter Nutzen, Aufwand (klein/mittel/groß), Risiko.
- Höchstens 7 Vorschläge, nach Nutzen/Aufwand sortiert. Kein Fülltext.

## Ergebnis
1. Bericht als Markdown nach `$BERICHT` (Abschnitte: Kennzahlen, Vorfälle der Woche als Tabelle wie in `vorfaelle.md`, Vorschläge).
2. Datei `rueckschau.json` im Arbeitsverzeichnis:
```json
{ "zusammenfassung": "2–3 Sätze", "vorschlaege": [ {"titel": "…", "nutzen": "hoch", "aufwand": "klein"} ] }
```

---
$KONTEXT
