# agentic-flow

**Die zentrale Quelle der Wahrheit für die agentische Entwicklung in allen Projekten.** Rechner-spezifische Ergänzungen kommen aus dem Repo `agent-host`, projektspezifische aus dem Produkt-Repo – siehe [`flow/10-regelebenen.md`](flow/10-regelebenen.md).

Dieses Repo legt verbindlich fest, wie Anforderungen entstehen (Specs), wie Agenten sie umsetzen, wie PRs geprüft werden und wie die Arbeit über das Azure-DevOps-Board fließt. Produkt-Repos binden dieses Repo als Git-Submodul ein (`.agent-rules/`) und übernehmen damit automatisch die gleichen Regeln.

## Der Ablauf auf einen Blick

```
 Mensch + Claude Desktop          Dev-Agent                       Review-Agent            Automatik
 ───────────────────────          ─────────                       ────────────            ─────────
 Spec schreiben (specs/)
 Fragen klären
 Spec freigeben  ──► Items in ADO
                     "Ready for Agent"
                                  ──► 1. Claim
                                      2. Analyse
                                      3. Entwicklungsplan
                                      4. Fragen? ──ja──► needs-human (Mensch antwortet) ──┐
                                         │nein                                            │
                                         ▼  ◄────────────────────────────────────────────┘
                                      5. Umsetzung (ohne Rückfragen)
                                      6. Selbstprüfung
                                      7. PR + Auto-Complete ──► CI + Review (Codex)
                                                                1. Technische Härte
                                                                2. Security
                                                                3. Infrastruktur
                                                                4. Domain-Driven Design
                                                                ── ok ──► PR freigegeben ──► Merge
                                                                ── nicht ok ──► changes-requested
                                                                                zurück an Dev-Agent
                                                                                                    Merge auf main
                                                                                                    ──► Item Closed
                                                                                                    ──► Dev-Agent startet
                                                                                                        nächstes Item
```

## Board-Spalten (Team des Projekts, Board „Stories“)

| Spalte | State | Wer |
|---|---|---|
| Backlog | `New` | Spec-Sync |
| Ready for Agent | `Ready for Agent` | Mensch gibt frei |
| Planning | `Planning` | Dev-Agent: Analyse, Plan, Fragen |
| Planned | `Active` | Plan fertig, wartet auf Vorgänger oder freien Platz |
| In Development | `Active` | Dev-Agent: Umsetzung bis PR (Agent-Host schiebt die Karte beim Start) |
| In Review | `In Review` | Review-Agent |
| Done | `Closed` | Automatisch nach Merge |

## Struktur

| Pfad | Inhalt |
|---|---|
| [`flow/00-grundsaetze.md`](flow/00-grundsaetze.md) | Unverhandelbare Regeln für alle Beteiligten |
| [`flow/01-lebenszyklus.md`](flow/01-lebenszyklus.md) | Zustandsmaschine: States, Board-Spalten, Übergänge, Tags, Felder |
| [`flow/02-spec-phase.md`](flow/02-spec-phase.md) | Wie Specs mit Claude Desktop entstehen und in ADO-Items übergehen |
| [`flow/03-dev-agent.md`](flow/03-dev-agent.md) | Ablauf des entwickelnden Agenten, Schritt für Schritt |
| [`flow/04-review-agent.md`](flow/04-review-agent.md) | Ablauf des prüfenden Agenten und Freigabe-Regeln |
| [`flow/05-merge-und-loop.md`](flow/05-merge-und-loop.md) | Merge, Abschluss und automatische Weiterarbeit |
| [`flow/06-eskalation.md`](flow/06-eskalation.md) | Fragen, Blocker und wann ein Mensch eingreift |
| [`flow/07-modellwahl.md`](flow/07-modellwahl.md) | Welches Modell für welche Phase, Eskalation, Nutzungslimits |
| [`flow/11-wissen-und-lernen.md`](flow/11-wissen-und-lernen.md) | Wissen je Zyklus sammeln, Fehler nicht wiederholen (Gegenmaßnahmen, Wiederholung) |
| [`flow/12-schreibregeln.md`](flow/12-schreibregeln.md) | Texte an Menschen: Wichtigstes zuerst, eine nächste Aktion, kurze Sätze, feste Begriffe, Fragen auf einen Blick |
| [`flow/08-lokaler-betrieb.md`](flow/08-lokaler-betrieb.md) | Agent-Host, Dispatcher, Merge-Absicherung, Handy-Leitstand |
| [`flow/10-regelebenen.md`](flow/10-regelebenen.md) | Drei Regelebenen (zentral, Rechner, Projekt), geschützte Grundsätze, Herkunft |
| [`flow/09-ausrollen.md`](flow/09-ausrollen.md) | `hosting.yaml`, Versionsnummern, Ausroll-Anfrage per Telegram, Store-Apps |
| [`checklists/`](checklists/) | Definition of Ready, Definition of Done, Review-Checklisten |
| [`templates/`](templates/) | Vorlagen: Spec, Entwicklungsplan, Fragen, PR, Review-Report |
| [`prompts/`](prompts/) | System-Prompts für Dev- und Review-Agent (vom Dispatcher genutzt) |
| [`specs/`](specs/) | Die Specs selbst, eine Datei pro Feature |
| [`integration/`](integration/) | Einbindung in Produkt-Repos: Submodul, CLAUDE.md, Branch Policies |

## Wer liest was?

- **Du in Claude Desktop (Specs schreiben):** `CLAUDE.md` in diesem Repo, dann `flow/02-spec-phase.md` und `templates/spec.md`.
- **Dev-Agent:** `prompts/dev-agent.md`. Er verweist auf `flow/03-dev-agent.md` und die Checklisten.
- **Review-Agent:** `prompts/review-agent.md`. Er verweist auf `flow/04-review-agent.md` und `checklists/review-kriterien.md`.

## Änderungen an diesem Repo

Regeländerungen nur per PR mit menschlichem Review. Nach dem Merge ziehen die Produkt-Repos das Update automatisch (der Dispatcher führt `git submodule update --remote .agent-rules` vor jedem Job aus).
