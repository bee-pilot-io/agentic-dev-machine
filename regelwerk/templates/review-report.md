<!-- Vorlage für den Review-Report des Review-Agenten als PR-Kommentar. Erste Zeile wird maschinell ausgewertet. -->
## 🔍 Agent-Review: <BESTANDEN | NICHT BESTANDEN> – Runde <n>

**PR:** !<pr-id> · **Work Item:** AB#<id> · **Reviewer:** review-agent/<session-id>

**BLOCKER:** <n> · **Hinweise:** <n> (nicht blockierend)

### Befunde
| # | Stufe | Dimension | Datei:Zeile | Problem | Erwartete Lösung |
|---|---|---|---|---|---|
| 1 | BLOCKER (Grund 2: Security) | – | `src/…:42` | <Wenn …, dann …> | <was genau ist zu tun> |
| 2 | HINWEIS | – | `src/…:80` | <Beobachtung> | <Vorschlag oder Folge-Item> |

### Abdeckung der Akzeptanzkriterien
| AC | Umgesetzt | Getestet durch |
|---|---|---|
| AC1 | ✅ | `<testname>` |

### Entscheidung
<Bestanden: freigegeben, Merge per Auto-Complete. | Nicht bestanden: zurück an Dev-Agent (`changes-requested`). | Eskaliert: Übergabe an Dispatcher und Ticket-Lotsen, Grund: …>
