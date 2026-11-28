# 02 – Spec-Phase (Mensch + Claude Desktop)

Ziel: Am Ende dieser Phase gibt es **keine offenen fachlichen Fragen mehr**. Der Dev-Agent muss allein aus Spec und Repo-Code arbeiten können.

## Wo Specs liegen

```
specs/
  <epic-slug>/
    _epic.md              # Ziel und Abgrenzung des Epics
    <feature-slug>.md     # eine Datei pro Feature, nach templates/spec.md
```

Eine Spec-Datei beschreibt **ein Feature** und enthält dessen Stories. Jede Story wird später genau ein Work Item und genau ein PR.

### Specs außerhalb von Git und Artefakte
Specs dürfen auch außerhalb des Repos liegen (Projektdokument, ZIP, SharePoint/OneDrive, Wiki, Figma, lokaler Ordner) und Artefakte enthalten (Mockups, PDFs, Diagramme, Excel, Beispielfotos). Dann gilt:
- **Work Item ist selbsttragend:** Beim Anlegen kommt der vollständige fachliche Inhalt der Story ins Work Item (Beschreibung, fachliche Regeln, Glossar-Begriffe, Akzeptanzkriterien). Der Dev-Agent muss ohne Zugriff auf die Quelle arbeiten können.
- **Artefakte:** als Anhang an das Work Item (bevorzugt) oder als Link, den die Agenten erreichen können. Gilt ein Artefakt für mehrere Stories, hängt es am Feature und die Stories verweisen darauf.
- **Quelle nennen:** In der Description stehen Dokument, Abschnitt und Stand (Datum/Version).
- Die Übernahme der Spec ins Repo ist erwünscht, aber **keine Voraussetzung** für das Anlegen oder die Umsetzung.

## Ablauf

| Schritt | Wer | Ergebnis |
|---|---|---|
| 1. Idee formulieren | Mensch | Neue Datei aus `templates/spec.md`, `status: draft` |
| 2. Spec ausarbeiten | Mensch + Claude Desktop | Ziel, Kontext, Domänenmodell, Stories mit Akzeptanzkriterien |
| 3. Kritische Prüfung | Claude Desktop | Claude prüft die Spec gegen [Definition of Ready](../checklists/definition-of-ready.md) und listet **alle** Lücken und Fragen im Abschnitt „Offene Fragen“ |
| 4. Fragen klären | Mensch | Jede Frage beantwortet und in die Spec eingearbeitet (Spalte „eingearbeitet“ = ✅) |
| 5. Freigabe | Mensch | `status: approved` im Frontmatter, Commit per PR |
| 6. Spec-Sync | Claude Desktop / Agent (ADO-MCP) | Epic, Feature + Stories in ADO angelegt (`New`), IDs zurückgeschrieben. **Darf in jedem Spec-Status laufen**, auch vor Schritt 3–5, und wird nach Änderungen wiederholt |
| 7. Einplanen | Mensch | Reihenfolge im Backlog festlegen, freigegebene Stories ohne offene Fragen auf `Ready for Agent` |

> **Anlegen ist nicht Freigeben.** Items aus Entwürfen oder mit offenen Fragen sind erlaubt und erwünscht – sie machen den Stand im Board sichtbar. Agenten ziehen sie erst, wenn ein Mensch sie auf `Ready for Agent` setzt.

## Regeln für gute Specs

- **Fachlich, nicht technisch.** Die Spec sagt *was* und *warum*. Das *wie* entscheidet der Dev-Agent im Plan, außer es gibt harte Vorgaben (dann im Abschnitt „Technische Vorgaben“).
- **Ubiquitous Language.** Jeder Glossar-Begriff hat eine **englische** „Bezeichnung im Code“ (z. B. Halter → `holder`, Konto → `Account`). Im Code wird genau diese Bezeichnung verwendet, nie der deutsche Begriff. Neue Begriffe werden im Glossar mit englischer Code-Bezeichnung definiert. Code-Namen in Specs (Services, Schemas, Pfade) sind immer englisch (Grundsatz 13).
- **Akzeptanzkriterien sind Tests.** Jedes Kriterium ist im Format *Given / When / Then* formuliert und automatisiert prüfbar.
- **Stories sind vertikal und klein.** Eine Story liefert einen sichtbaren, testbaren Nutzen und passt in einen PR.
- **Abhängigkeiten explizit.** Muss Story B nach Story A kommen, steht das in der Spec (`depends_on`) und wird beim Sync als Predecessor-Link angelegt.
- **Out of Scope ist Pflicht.** Was ausdrücklich nicht gebaut wird, steht in der Spec.

## Spec-Sync

Claude Desktop oder ein anderer Agent führt den Sync mit dem Azure-DevOps-MCP aus. Anweisung: *„Synchronisiere <Spec-Quelle> nach ADO.“* Voraussetzung: keine – der Sync ist für Specs in jedem Status erlaubt, auch für Specs außerhalb von Git.

1. Feature anlegen (Vorlage *Agentic Feature*), Parent = Epic aus `_epic.md` (falls nicht vorhanden, Epic anlegen).
2. Je Story eine User Story bzw. ein Bug anlegen (Vorlage *Agentic User Story* / *Agentic Bug*):
   - `Title` = Story-Titel
   - `Description` = Link auf die Spec-Datei und Story-Anker + Kurzbeschreibung
   - `AcceptanceCriteria` = Akzeptanzkriterien 1:1
   - `Custom.AutonomyLevel` = Wert aus der Story
   - `State` = `New`
3. `depends_on` als Predecessor/Successor-Links anlegen.
4. **Artefakte** an Story bzw. Feature anhängen oder verlinken (siehe oben).
5. **Offene Fragen** einer Story: Tag `needs-human` am Item und die Fragen als Kommentar nach `templates/fragen.md`. Das Item bleibt `New`.
6. Die erzeugten IDs zurückschreiben: bei Specs im Repo ins Frontmatter (`ado.epic`, `ado.feature`, `ado.stories`, `status: synced`, Commit); bei externen Specs dem Menschen als Liste melden bzw. in der Quelle vermerken.

Ändert sich eine Spec nach dem Sync, werden betroffene Items aktualisiert. Items, die bereits in `Planning` oder später sind, werden **nicht** stillschweigend geändert: Claude setzt dann `needs-human` und kommentiert die Änderung.
