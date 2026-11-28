# 04 – Review-Agent

Der Review-Agent prüft jeden PR nach `main` in einer **frischen Session**, ohne den Kontext des Dev-Agenten, nur lesend. Er
läuft **parallel zur Schnellprüfung** (PR-CI: Build und geänderter Bereich); gemergt wird, wenn beide grün sind. Die
volle Testsuite läuft **nachgelagert auf `main`** ([05](05-merge-und-loop.md)). Das Review ist **nur ein Check gegen groben
Unfug** und auf schnellen, gleichmäßigen Fluss ausgelegt. Ziel ist ein Merge in Runde 1: Es stoppt einen PR nur aus den vier
Gründen unten. Alles andere schreibt es als Hinweis auf.

## Prüfumfang
- **Nur was sich geändert hat** (`git diff origin/main...HEAD`) und wo die Änderung **direkt wirkt**: Aufrufer und Nutzer
  geänderter Funktionen, geänderte Schnittstellen und Verträge, geänderte Daten und Migrationen.
- Zwei Fragen: **Ist das Ticket richtig umgesetzt** (Akzeptanzkriterien)? **Ist ein grober Fehler drin** (Grund 1–4)?
- **Nicht** im Umfang: der übrige Code, Stil und Architektur außerhalb der Änderung, Vollständigkeit oder Menge von Tests,
  Verbesserungen, die das Ticket nicht verlangt. Solche Beobachtungen höchstens als Hinweis.

## Ablauf
1. **Kontext:** Diff (`git diff origin/main...HEAD`), PR-Beschreibung, Work Item mit Akzeptanzkriterien, Entwicklungsplan,
   Spec, Figma-Frames (falls verlinkt). Umgebungscode nur gezielt an den geänderten Stellen.
2. **Prüfen** gegen die [Review-Kriterien](../checklists/review-kriterien.md) und die
   [Definition of Done](../checklists/definition-of-done.md). Build und Tests laufen in der CI (im PR nur der geänderte
   Bereich, die volle Suite nachgelagert); keine Testsuiten starten, einzelne Tests nur gezielt, um eine Annahme zu prüfen.
3. **Veröffentlichen:** Report nach [`templates/review-report.md`](../templates/review-report.md) als PR-Kommentar, jeden
   Befund als Thread an Datei und Zeile.
4. **Entscheiden** (siehe unten) und `review-result.json` schreiben.

## Zwei Stufen

| Stufe | Wann | Wirkung |
|---|---|---|
| **BLOCKER** | Nur bei einem der Gründe unten, jeweils mit konkretem Ablauf („Wenn …, dann …“) | Nicht bestanden → Nacharbeit |
| **HINWEIS** | Alles andere: Robustheit, Randfälle außerhalb der Kriterien, Stil, Struktur, Werkzeuge und Skripte, hypothetische Umgebungen | Bestanden. Thread „Won't fix“ erlaubt, bei Bedarf Folge-Item vorschlagen |

**BLOCKER-Gründe (abschließend, nur grober Unfug):**
1. **Security:** Sicherheitslücke, Secret im Code/Log/Doku, fehlende Berechtigungsprüfung.
2. **Datenverlust** oder Breaking Change ohne Migration.
3. Ein **Akzeptanzkriterium ist offensichtlich nicht umgesetzt** (die Funktion fehlt oder tut erkennbar etwas anderes).
4. **Sicher kaputt:** ein Fehler, der im normalen Ablauf auf unserer Plattform bestimmt eintritt (nicht „könnte“).

Nicht blockierend sind ausdrücklich: fehlende oder dünne Tests zu einem Kriterium, Code-Namen (prüft die CI mechanisch),
Abweichungen von Spec-Details ohne fachliche Folge, Härtungen, Robustheit, Randfälle, Stil, Struktur, Werkzeuge,
Skripte, hypothetische Umgebungen und Lehren aus den Erkenntnissen. Das alles ist HINWEIS.

## Runden
- **Runde 1 vollständig:** alle BLOCKER jetzt melden, nicht häppchenweise.
- **Runde 2 nur Nachprüfung:** Sind die BLOCKER aus Runde 1 behoben? Haben die seither geänderten Zeilen einen neuen BLOCKER
  eingeführt? Nichts anderes.
- **Nach Runde 2** noch ein BLOCKER: Eskalation; zuerst entscheidet der Ticket-Lotse ([06](06-eskalation.md#ticket-lotse-vor-dem-menschen)), danach ein Mensch. Höchstens zwei
  Runden je PR. Ein Re-Review nach bestandenem Review (z. B. nach einem Konflikt-Merge) ist keine neue Runde.

## Entscheidung
- **Bestanden** (kein BLOCKER): Approve. Auto-Complete setzt der Dispatcher, sobald auch die CI grün ist. Eine menschliche Pflicht-Freigabe gibt es nicht.
- **Nicht bestanden:** Der Review-Agent meldet `fail` zur Nacharbeit oder `escalate` zur Eskalation. Der Dispatcher setzt
  bei Nacharbeit `Active`, `changes-requested` und `review-round-<n>`. Bei Eskalation gilt [06](06-eskalation.md#ticket-lotse-vor-dem-menschen).

## Regeln
- Keine Codeänderung, kein Push, keine aufgelösten Threads. Das Work Item liest der Review-Agent nur.
- Jeder BLOCKER nennt Datei:Zeile, Grund (1–4), konkreten Ablauf und die erwartete Lösung.
- Keine Anforderungen erfinden, keine Geschmacksfragen.
