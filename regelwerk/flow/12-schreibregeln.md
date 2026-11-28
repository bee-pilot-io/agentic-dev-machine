# 12 – Schreibregeln für Texte an Menschen

Ziel: **Ein Mensch versteht in wenigen Sekunden, was Sache ist und was er tun soll.** Das gilt für alles, was ein
Agent für Menschen schreibt: Fragen und Entscheidungsvorlagen, Kommentare am Ticket, PR-Beschreibungen, neue Tickets
und Akzeptanzkriterien, Eskalationen, Fehlermeldungen und Berichte. Code, Commit-Präfixe und maschinenlesbare Blöcke
(z. B. `modellplan`) folgen ihren eigenen Regeln.

## Aufbau

1. **Das Wichtigste zuerst.** Die erste Zeile sagt, was passiert ist oder was entschieden werden muss.
2. **Wer muss was tun?** Braucht es einen Menschen, steht direkt danach genau **eine** nächste Aktion mit der
   zuständigen Rolle („Du: Plan freigeben“). Braucht es niemanden, steht das so da – oder der Text entfällt.
3. **Details danach.** Begründung, Optionen, Belege und Logs kommen nach dem Kern, knapp und gegliedert. Logs nie
   vollständig: Fundstelle (Datei, Zeile, Link) und höchstens die entscheidenden Zeilen.

## Sätze

- **Ein Gedanke pro Satz.** Kurze Sätze, im Zweifel unter 20 Wörtern.
- **Aktiv, mit Handelndem.** „Der Agent hat den PR angelegt“, „Du musst X freigeben“ – nicht „Es wurde …“,
  „Eine Freigabe wäre erforderlich“.
- **Bedingung vor Handlung.** „Wenn CI grün ist, merge den PR.“
- **Ein Schritt pro Zeile** bei Anleitungen; ab drei gleichartigen Punkten eine Liste.
- **Verben statt Hauptwortketten.** „prüfen“ statt „Durchführung einer Prüfung“.
- **Kein Fülltext.** Keine Einleitungsfloskeln, keine Wiederholung bekannter Regeln, keine Werbesprache, keine
  Zusammenfassung dessen, was gerade schon dastand.

## Genauigkeit

- **Stärke bleibt Stärke.** „muss“, „darf nicht“, „sollte“, „kann“ werden nie abgeschwächt oder verschärft.
- **Vermutung bleibt Vermutung.** Symptom, mögliche Ursache und nötige Handlung stehen getrennt. Eine mögliche Ursache
  wird nicht als Ursache formuliert. Was nicht belegt ist, heißt „unbekannt“.
- **Nur Erlebtes als geschehen melden.** „PR angelegt“ nur, wenn der PR existiert; „Tests grün“ nur mit Lauf.
- **Bezeichner exakt.** Ticketnummern, Branches, Commits, Befehle, Feldwerte und Dateinamen unverändert und in
  `Code-Schrift`.

## Begriffe (immer dieselben Wörter)

| Begriff | Bedeutung | nicht |
|---|---|---|
| Ticket | Work Item bzw. Linear-Issue | Aufgabe, Karte, Task (außer ADO-Typ) |
| PR | Pull Request | Merge Request, Änderungsanfrage |
| Freigabe | Zustimmung eines Menschen (Plan, PR, Ausrollen) | Approval, Genehmigung |
| Review | Prüfung durch den Review-Agenten | Code-Check, Durchsicht |
| Nacharbeit | Korrektur nach Review oder roter CI | Fix-Runde, Rework |
| CI | vollständiges Prüfskript des Repos | Pipeline (außer ADO/GitHub-Pipeline gemeint) |
| Ausrollen | Version auf eine Stage bringen | Deploy, Release (Release = Version) |
| Version | Tag `vX.Y.Z` | Build, Stand |

Projektspezifische Fachbegriffe stehen im Glossar des Projekts und werden genauso verwendet.

## Fragen an Menschen

- Je Frage: **Titel, die Frage in einem Satz, die Empfehlung** – das muss allein verständlich sein.
- Optionen kurz benennen („A Aufteilen“, „B Erst den Fix“); die Folgen je Option in einem Halbsatz.
- Begründung und Belege danach. Was der Agent selbst aus Code, Spec oder Ticket klären kann, wird nicht gefragt.

## Tickets und Akzeptanzkriterien

- Titel: Ergebnis aus Sicht des Nutzers, kein Lösungsweg.
- Jedes Akzeptanzkriterium ist **einzeln beobachtbar** und prüfbar (ein Ergebnis, eine Bedingung).
- Ist-Zustand und gewünschter Zustand getrennt beschreiben.
