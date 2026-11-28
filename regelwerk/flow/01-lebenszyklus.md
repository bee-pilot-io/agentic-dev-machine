# 01 – Lebenszyklus eines Work Items

Gilt für **User Story** und **Bug** (Board „Stories“ im Team des Projekts). Epics und Features sind Container. **Features führt der Agent-Host automatisch nach** (Durchfluss-Wächter): Sobald ein Item darunter startet (`Planning` oder weiter), steht das Feature auf `Active`. Ist das letzte Item `Closed`, geht es auf `Resolved` mit einem Abschlusskommentar (alle Items mit PRs). Kommt danach ein offenes Item dazu, wieder `Active`. `Closed` (Abnahme) setzt ein Mensch. Epics bewegt kein Agent.

## Zustandsmaschine

```mermaid
stateDiagram-v2
    [*] --> New : Spec-Sync legt Item an
    New --> ReadyForAgent : Mensch gibt frei (DoR erfüllt)
    ReadyForAgent --> Planning : Dev-Agent claimt
    Planning --> Planning : Fragen offen (needs-human)
    Planning --> Active : Plan steht, keine offenen Fragen
    Active --> InReview : PR erstellt
    InReview --> Active : Review-Agent: changes-requested
    InReview --> Closed : PR gemerged
    Closed --> [*]
    state "Ready for Agent" as ReadyForAgent
    state "In Review" as InReview
```

## States, Spalten, Verantwortung

| State (`System.State`) | Board-Spalte | Wer setzt den State | Was passiert in diesem State | Verlassen wenn |
|---|---|---|---|---|
| `New` | Backlog | Spec-Sync / Mensch | Item existiert, ist aber noch nicht freigegeben | DoR erfüllt |
| `Ready for Agent` | Ready for Agent | **Mensch** | Wartet in der Agent Queue (Reihenfolge = Backlog-Rang) | Dev-Agent claimt |
| `Planning` | Planning | **Dev-Agent** | Analyse, Entwicklungsplan, ggf. Fragen | Plan veröffentlicht und keine offenen Fragen |
| `Active` | Planned | **Dev-Agent** (Plan fertig) | Plan steht und ist geprüft; wartet auf Vorgänger oder einen freien Platz | Agent-Host startet die Umsetzung |
| `Active` | In Development | **Agent-Host** (verschiebt die Karte) | Umsetzung, Tests, Selbstprüfung, Nacharbeit | PR ist erstellt |
| `In Review` | In Review | **Dev-Agent** | Review-Agent prüft den PR | Review bestanden und PR gemerged, oder Änderungen gefordert |
| `Closed` | Done | **Automatik** (PR-Merge) | Abgeschlossen | – |
| `Removed` | – | Mensch | Verworfen | – |

> Der State `Resolved` ist im Prozess „Agile Agentic“ ausgeblendet und wird nicht verwendet.

WIP-Limits auf dem Board: Planning 3, In Development 2, In Review 3 (parallele Plätze des Agent-Hosts, [08-lokaler-betrieb.md](08-lokaler-betrieb.md)). „Planned“ hat kein Limit.

„Planned“ und „In Development“ teilen sich den State `Active`. Wird ein Item `Active`, legt ADO die Karte in „Planned“ ab. Erst wenn der Agent-Host die Umsetzung oder Nacharbeit startet, schiebt er sie nach „In Development“. So zeigt „In Development“ nur, woran gerade gearbeitet wird; geplante Items, die auf Vorgänger warten, stauen sich sichtbar in „Planned“.

## Erlaubte Übergänge

| Von | Nach | Akteur | Voraussetzung |
|---|---|---|---|
| New | Ready for Agent | Mensch | [Definition of Ready](../checklists/definition-of-ready.md) erfüllt |
| Ready for Agent | Planning | Dev-Agent | Item ist oberstes Item der Agent Queue; `Custom.Agent` gesetzt |
| Planning | Active | Dev-Agent | Entwicklungsplan als Kommentar vorhanden; Tag `needs-human` nicht gesetzt |
| Active | In Review | Dev-Agent | PR erstellt, mit Item verlinkt, Auto-Complete aktiv |
| In Review | Active | Review-Agent | Review nicht bestanden; Tag `changes-requested` gesetzt |
| In Review | Closed | Automatik | PR gemerged („Complete linked work items“) |
| beliebig | Removed | Mensch | – |

Alle anderen Übergänge sind verboten. Insbesondere: Agenten setzen niemals `Ready for Agent` (das ist die menschliche Freigabe) und niemals `Closed` von Hand.

## Felder

| Feld | Pflicht ab | Inhalt |
|---|---|---|
| `System.Title` | New | `<Verb> <Objekt>`, z. B. „Login per Magic Link ermöglichen“ |
| `System.Description` | New | Link auf Spec-Abschnitt + Kurzfassung (aus Spec-Sync) |
| `Microsoft.VSTS.Common.AcceptanceCriteria` | New | Prüfbare Kriterien, 1:1 aus der Spec |
| `Custom.AutonomyLevel` | New | `Autonomous` (Standard) / `Human Only` |
| `Custom.Agent` | Planning | Kennung der Agent-Session, z. B. `dev-agent/host-1234` |
| `System.Parent` | New | Feature aus der Spec |
| `System.Tags` | – | siehe unten |

### Autonomy Level

| Wert | Bedeutung |
|---|---|
| `Autonomous` (Standard) | Review-Agent gibt frei, Merge automatisch. Es gibt keine menschliche Pflicht-Freigabe vor dem Merge (seit 24.11.2026; ältere Items mit `Agent + Review` gelten als `Autonomous`). |
| `Human Only` | Wird von keinem Agenten gezogen |

## Tags (Steuer-Signale)

| Tag | Gesetzt von | Bedeutung | Entfernt von |
|---|---|---|---|
| `needs-human` | Dev-Agent | Offene Fragen im Planning. Item ruht. | **Mensch** nach seiner Antwort, sonst der Durchfluss-Wächter, sobald die Antwort im Ticket steht ([06](06-eskalation.md#durchfluss-wächter)) |
| `blocked` | Dev-/Review-Agent, Dispatcher | Externer Blocker (fehlender Zugang, defekte Abhängigkeit, Absturz). Nicht für „wartet auf Vorgänger“. | **Dispatcher** (Blocker-Prüfung, automatisch); Mensch nur nach Eskalation oder `/stopp` |
| `changes-requested` | Review-Agent | Review nicht bestanden, Nacharbeit nötig | Dev-Agent beim erneuten Push |
| `review-round-2` | Review-Agent | Zweite (letzte) Review-Runde | – |
| `expedite` | Mensch | Vor allen anderen ziehen | Mensch |
| `agentic` | Vorlage | Item folgt diesem Flow | – |
| `model:opus`, `model:sonnet` | Mensch | Übersteuert das Umsetzungsmodell ([07-modellwahl.md](07-modellwahl.md)) | Mensch |
| `model-escalated` | Dispatcher | Umsetzung wurde auf ein stärkeres Modell eskaliert | – |

## Swimlanes

- **Expedite**: Items mit Tag `expedite`
- **Standard**
- **Needs Human**: Items mit `needs-human` oder `blocked` (zum schnellen Überblick; `blocked` löst der Dispatcher meist selbst auf)

## Queries (Shared Queries/Agentic)

| Query | Zweck |
|---|---|
| 01 Agent Queue (Ready) | Nächste Arbeit für den Dev-Agenten |
| 02 In Development | Geplante und in Umsetzung befindliche Items (State `Active`, beide Spalten) |
| 03 In Review | Offene Reviews |
| 04 Planning | Items in Analyse/Planung |
| 05 Needs Human - Blocked | Alles, was auf einen Menschen wartet |
| 06 Refinement (New) | Noch nicht freigegeben |
| 07 Hierarchie Epic-Feature-Story | Gesamtüberblick |
| 08 Nacharbeit (changes-requested) | Vom Review zurückgewiesen |

## Arbeitsreihenfolge des Dev-Agenten

Jede Dev-Agent-Session arbeitet **genau ein Item**. Der Agent-Host betreibt mehrere Sessions parallel ([08](08-lokaler-betrieb.md)) und vergibt die Items in dieser Reihenfolge:

1. Items in `Active` mit Tag `changes-requested` (Nacharbeit)
2. Items in `Planning` ohne `needs-human`, deren letzter Agent-Kommentar Fragen enthielt (Antwort liegt vor)
3. Items mit Tag `expedite` in `Ready for Agent`
4. Oberstes Item der Query `Shared Queries/Agentic/01 Agent Queue (Ready)`

Bei gleicher Stufe kommt zuerst das Item, an dem die meisten anderen hängen (Engpass-Vorrang, [05](05-merge-und-loop.md#schutzmechanismen)).

Items mit `Custom.AutonomyLevel = Human Only` werden nie gezogen.

**Vorgänger-Links** (`Predecessor`) steuern die Reihenfolge, ohne die Pipeline anzuhalten:
- **Planen** darf der Agent ein Item, sobald alle Vorgänger mindestens `Active` sind (ihr Plan liegt vor). Höchstens 3 Items gleichzeitig in `Planning`; die Zahl der PRs im Review bremst die Planung nicht.
- **Umsetzen** darf er erst, wenn alle Vorgänger `Closed` sind – der Branch geht von `main` ab und braucht deren Code. Bis dahin wartet das Item mit fertigem Plan in `Active`; das gilt nicht als Hänger.
- Unabhängige Items (keine gemeinsamen Vorgänger, keine überschneidenden Bereiche, siehe unten) laufen parallel, bis zu 2 Umsetzungen je Repo.

**Jedes Item in `Ready for Agent` wird geplant**, sobald Platz ist: Begrenzt sind gleichzeitige Planungen und die Zahl geplanter, noch nicht begonnener Items ([05](05-merge-und-loop.md#schutzmechanismen)). Ein Engpass (viele Items warten darauf) bekommt für die Umsetzung einen Platz extra.

### Ketten-Analyse
Ändern sich die offenen, noch nicht umgesetzten Items (z. B. neue Items auf `Ready for Agent`), analysiert ein Agent alle
gemeinsam (höchstens alle 20 Min.): fehlende Vorgänger-Links, Reihenfolge, **Schnittstellen** zwischen Vorgänger und
Nachfolger (wer baut welchen Endpunkt, welche Tabelle, welche Komponente – wer nutzt sie) und zu große Items. Der
Dispatcher ergänzt Links (entfernt nie welche, keine Zyklen), setzt den Backlog-Rang (`expedite` bleibt vorn) und schreibt
je Item einen Kommentar „🔗 Ketten-Analyse“. Der Detailplan entsteht weiterhin kurz vor der Umsetzung und hält sich an die
Schnittstellen der Ketten-Analyse.

### Reihenfolge ohne Merge-Konflikte
Jeder Entwicklungsplan nennt in der Zeile `BEREICHE:` die Ordner und Dateien, die er ändert ([Vorlage](../templates/entwicklungsplan.md)).
Der Dispatcher startet eine Umsetzung erst, wenn **kein anderes Item mit
überschneidenden Bereichen** gerade umgesetzt wird, nachgearbeitet wird oder einen offenen PR hat. Unter wartenden Items
geht vor, an wem die meisten anderen hängen (Engpass), dann der Backlog-Rang. Das Item wartet still (kein Zeitgrenzen-Alarm)
und startet automatisch, sobald der Vorgänger gemerged ist. So werden Konflikte vermieden, statt sie hinterher in einer
Konflikt-Nacharbeit zu lösen.
