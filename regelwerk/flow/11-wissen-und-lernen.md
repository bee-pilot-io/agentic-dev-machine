# 11 · Wissen sammeln und aus Fehlern lernen

In **jedem** Entwicklungszyklus wird Wissen gesammelt und protokolliert. Ein Fehler, der einmal aufgetreten ist, darf **kein zweites Mal** passieren: Jeder Fehler bekommt eine Ursache und eine Gegenmaßnahme, und jede Wiederholung verschärft die Gegenmaßnahme.

## Was als Fehler zählt

- Review-Befunde (BLOCKER),
- fehlgeschlagene CI-Läufe (Prüfskript rot),
- Eskalationen (`needs-human`, `blocked`, zweite nicht bestandene Review-Runde),
- Fehler nach dem Merge (Bug-Items, die auf ein abgeschlossenes Item zurückgehen),
- Betriebsstörungen des Agent-Hosts (Hänger, Abbrüche, falsche Zustände, fehlgeschlagenes Ausrollen).

## Wo das Wissen liegt

| Ebene | Ablage | Inhalt | Gepflegt von |
|---|---|---|---|
| Item | PR-Beschreibung, Abschnitt **Erkenntnisse** | Was in diesem Zyklus schiefging oder überraschte, mit Ursache, oder „keine“ | Dev-Agent, bei jedem PR |
| Projekt | `docs/agenten/erkenntnisse.md` im Produkt-Repo | Verallgemeinerte Lehren mit Gegenmaßnahme und Quelle (AB#…) | Lern-Job, freigegeben per PR |
| Rechner | `wissen/vorfaelle.md` des Agent-Hosts | Betriebsstörungen: Symptom, Ursache, Behebung, Vorbeugung | Admin bzw. Rückschau, per PR |
| Prozess | Code des Agent-Hosts und dieses Regelwerk | Korrekturen am Flow selbst (Dispatcher, Prompts, Regeln) | **Prozess-Lernen**, Freigabe per Telegram-Knopf |
| Protokoll | Job-Journal des Agent-Hosts | Jeder Job mit Phase, Modell, Dauer, Ergebnis, Reparaturen | Dispatcher, automatisch |

## Ablauf je Zyklus

1. **Vorher lesen.** Der Dev-Agent liest vor dem Plan und der Review-Agent vor dem Review die Erkenntnisse. Der Dispatcher legt in jede Arbeitskopie `.agent-rules/erkenntnisse-aktuell.md` mit dem **neuesten** Stand (Branch `agenten/erkenntnisse`, sonst `main`). Neue Lehren wirken damit sofort, nicht erst nach dem Merge des Erkenntnisse-PRs. Lehren sind **Hinweise**: Der Agent berücksichtigt sie, wo sie seine Änderung betreffen. Sie erweitern nicht den Umfang einer Story.
2. **Beim PR festhalten.** Der Dev-Agent füllt den Abschnitt *Erkenntnisse* der PR-Beschreibung: rote Prüfungen, falsche Annahmen, Nacharbeit und ihr Grund.
3. **Im Review beachten.** Wiederholt der Diff einen dokumentierten Fehler, nennt der Review-Agent die Lehre. Ein BLOCKER ist das nur, wenn zugleich ein BLOCKER-Grund aus [04](04-review-agent.md) vorliegt.
4. **Nach jeder Fehlrunde verallgemeinern.** Nach **jeder nicht bestandenen Review-Runde**, jedem geschlossenen und jedem eskalierten Item läuft der Lern-Job (vor neuen Planungen). So erreicht eine Lehre aus Runde 1 eines Items die parallel laufenden Planungen, bevor sie denselben Fehler machen. Er übernimmt nur Lehren, die über das Item hinaus gelten, und schlägt sie per PR vor. Ein Mensch gibt frei. Der Review-Agent prüft den Erkenntnisse-PR einmal; weitere Lehren, die der Lern-Job bis zum Merge in denselben PR schreibt, prüft nur noch der Mensch als Pflicht-Prüfer (sonst ein volles Agenten-Review je Lern-Commit).
5. **Laufend den Prozess verbessern.** Das Prozess-Lernen (siehe unten) erkennt Fehler des Flows selbst und schlägt Korrekturen vor. Die wöchentliche Rückschau ergänzt das mit einem Gesamtbild aus Kennzahlen.

## Prozess-Lernen (der Flow lernt über sich selbst)

Nicht nur das Produkt, auch der Flow macht Fehler: zu strenge Prüfungen, Blocker, die liegen bleiben, Meldungen, die keiner versteht. Solche Fehler behebt kein Hinweis an die Dev-Agenten, sondern nur eine Änderung am Flow.

1. **Signale (Dispatcher, laufend, ohne Modell):**
   - Weniger als 50 % der letzten 10 Reviews in Runde 1 bestanden.
   - Derselbe Werkzeugfehler in mindestens 2 Jobs innerhalb einer Woche (Sandbox, Rechte, fehlender Befehl, Speicher, Netz).
   - Jeder Eingriff eines Menschen, der nicht fachlich war (Erneut versuchen, Neu anstoßen, Ich schaue selbst, Noch eine Runde).
   - Eskalationen und Zeitgrenzen.
   - Prozess-Hinweise des Lern-Jobs: Probleme mit Werkzeugen, Host oder Regeln gehen dorthin statt in `erkenntnisse.md`.
2. **Prozess-Lern-Job (Codex):** Bei offenen Signalen, höchstens 3 Läufe am Tag. Er belegt die Ursache und baut die kleinste dauerhafte Korrektur: einen Patch am Agent-Host (mit Tests) und/oder einen PR am Regelwerk. Er schwächt nie Sicherheit, Reviews, CI oder menschliche Freigaben ab.
3. **Ein Knopf:** Der Mensch bekommt Problem, Ursache, Korrektur und Risiko kurz per Telegram. **Übernehmen** wird geprüft (Syntax, `tests/run.sh`), committet und ausgerollt. **Ablehnen** mit Grund per Knopf: Der Flow merkt sich das und schlägt es nicht wieder vor.
4. Ist keine Korrektur per Code oder Regel möglich (z. B. Root-Rechte nötig), kommt eine Empfehlung, wer was tun muss.

Der Agent ändert den Agent-Host nie selbst. Er liefert den Patch, eingespielt wird er erst nach dem Knopfdruck durch das Selbst-Update des Admins.

## Gegenmaßnahmen und Wiederholung

Jede Lehre nennt ihre Gegenmaßnahme, von schwach nach stark:

1. **Hinweis**: Zeile in `erkenntnisse.md`, nur gelesen.
2. **Checkliste**: Punkt in einer Review-Checkliste bzw. im Plan-Schema.
3. **Test**: Regressionstest, der genau diesen Fall absichert.
4. **Mechanische Prüfung**: Lint-Regel, Typprüfung, Schritt im Prüfskript oder Prüfung im Dispatcher.
5. **Regel**: Änderung am Regelwerk (per PR, Mensch gibt frei).

**Tritt ein dokumentierter Fehler erneut auf, reicht ein Hinweis nicht mehr.** Der Lern-Job markiert die Lehre mit *Wiederholt (AB#…)* und schlägt eine Gegenmaßnahme ab Stufe 2 vor, möglichst ab Stufe 3. Eine mechanische Prüfung (Stufe 4) schlägt er nur als Folge-Item in `New` vor; ein Mensch entscheidet, ob sie gebaut wird. Wiederholte Betriebsstörungen behebt der Admin dauerhaft im Agent-Host, nicht durch erneute Reparatur.

## Grenzen

- Nur verallgemeinerbare Lehren, keine Einzelfall-Details. `erkenntnisse.md` bleibt kurz (etwa 60 Zeilen): zusammenfassen statt anhängen, Veraltetes streichen.
- Keine Zugangsdaten, personenbezogenen Daten oder Kundendaten im Wissen.
- Agenten ändern Regeln und Checklisten nie direkt, sondern schlagen Änderungen per PR vor ([10-regelebenen.md](10-regelebenen.md)).
