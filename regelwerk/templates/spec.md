---
# Pflichtfelder. Claude Desktop hält diese Daten aktuell.
id: <epic-slug>/<feature-slug>          # = Dateipfad ohne .md
title: <Feature-Titel>
status: draft                            # draft | in-review | approved | synced | done
owner: <Name>
bounded_context: <Context-Name>          # z. B. Mitgliedschaft, Buchung, Abrechnung
target_repos: [<repo>]                   # Repos, in denen umgesetzt wird
ado:
  epic: null                             # wird beim Spec-Sync gesetzt
  feature: null
  stories: {}                            # z. B. { S1: 2001, S2: 2002 }
---

# <Feature-Titel>

## 1. Ziel
Welches Problem lösen wir für wen? Woran erkennen wir den Erfolg? (2–5 Sätze)

## 2. Kontext
Ausgangslage, betroffene Nutzergruppen, bestehendes Verhalten, Links zu Designs oder Dokumenten.

## 3. Glossar (Ubiquitous Language)
<!-- „Bezeichnung im Code“ immer englisch (Grundsatz 13), z. B. Halter → `holder`. -->
| Begriff | Bedeutung | Bezeichnung im Code |
|---|---|---|
| | | |

## 4. Domänenmodell
- **Aggregates:** Name, Invarianten (Regeln, die immer gelten müssen)
- **Value Objects:** Name, Validierung
- **Domain Events:** Name (Vergangenheitsform), Auslöser, Inhalt
- **Schnittstellen zu anderen Bounded Contexts:**

## 5. Fachliche Regeln
Nummeriert, eindeutig, ohne Interpretationsspielraum.
- R1:
- R2:

## 6. Technische Vorgaben (optional)
Nur verbindliche Vorgaben (z. B. „muss Endpunkt X wiederverwenden“, „Antwortzeit < 200 ms“). Alles andere entscheidet der Dev-Agent.

## 7. Security & Datenschutz
Welche Daten sind betroffen? Wer darf was? Besondere Anforderungen (DSGVO, Aufbewahrung, Löschung)?

## 8. Out of Scope
Was ausdrücklich **nicht** Teil dieses Features ist.
-

## 9. Stories

### S1 – <Verb> <Objekt>
- **Typ:** User Story | Bug
- **Autonomy Level:** Autonomous | Human Only
- **depends_on:** []
- **Beschreibung:** Als <Rolle> möchte ich <Fähigkeit>, damit <Nutzen>.
- **Akzeptanzkriterien:**
  - [ ] AC1: Given … When … Then …
  - [ ] AC2: Given … When … Then …
- **Hinweise für die Umsetzung (optional):**

### S2 – …

## 10. Offene Fragen
> Vor `status: approved` muss jede Frage beantwortet und eingearbeitet sein (✅). Claude listet hier alle Lücken, die es bei der Prüfung findet.

| # | Frage | Antwort | eingearbeitet |
|---|---|---|---|
| | | | |

## 11. Artefakte
| Artefakt | Art | Ablage / Link | gehört zu |
|---|---|---|---|
| | Mockup / PDF / Diagramm / Beispieldaten | | Feature / S1 … |

## 12. Änderungshistorie
| Datum | Änderung | Wer |
|---|---|---|
