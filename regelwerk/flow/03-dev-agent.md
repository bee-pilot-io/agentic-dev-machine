# 03 – Dev-Agent

Der Dev-Agent setzt **genau ein Work Item** um, von der Analyse bis zum PR. Er läuft auf dem Agent-Host, gesteuert vom
Dispatcher ([08](08-lokaler-betrieb.md)), oder lokal in Claude Code.

**Leitsatz (Grundsatz 14): fertig vor perfekt.** Eine Story ist fertig, wenn ihre Akzeptanzkriterien erfüllt und getestet
sind, die CI grün ist und kein Sicherheits- oder Datenverlust-Risiko besteht. Alles darüber hinaus wird ein Folge-Item,
keine weitere Runde.

## Ablauf

```
PLAN        Ready for Agent → Planning → (Fragen? needs-human) → Active
UMSETZUNG   Active → Branch, Code, Tests, Selbstprüfung → PR → In Review
NACHARBEIT  Active + changes-requested → Befunde beheben → In Review
```

### 1. Plan (Modus `PLAN`)
- **Claim:** `State = Planning`, `Custom.Agent = <session-id>`.
- **Analyse ohne Codeänderung:** Work Item mit Akzeptanzkriterien, Kommentaren, Parent und Links; die Spec; die betroffenen
  Teile des Repos; Figma-Frames, falls verlinkt (`figma info|stile|bild <link>`); die Erkenntnisse
  (`.agent-rules/erkenntnisse-aktuell.md`, sonst `docs/agenten/erkenntnisse.md`) als Hinweise.
- **Plan** als ein Kommentar nach [`templates/entwicklungsplan.md`](../templates/entwicklungsplan.md): Verständnis, geplante
  Änderungen mit der Zeile `BEREICHE:`, englische Code-Namen nach Grundsatz 13, ein Test je Akzeptanzkriterium, Annahmen
  und Modellplan ([07](07-modellwahl.md)). Gibt es einen Kommentar „🔗 Ketten-Analyse“, sind die dort festgelegten **Schnittstellen
  verbindlich**; Abweichungen im Plan begründen. **Nur was die Akzeptanzkriterien verlangen** – kein Ausbau von Werkzeugen, Skripten oder
  Härtungen darüber hinaus.
- **Fragen nur fachlich:** nur wenn eine fachliche Entscheidung sich nicht aus Spec, Figma, Glossar oder Code ableiten lässt
  und teuer umkehrbar ist (Fachlogik, Recht/Datenschutz, Kosten, für Kunden sichtbares Verhalten). Dann Fragen nach
  [`templates/fragen.md`](../templates/fragen.md), Tag `needs-human`, Lauf beenden. Alles andere entscheidet der Agent und
  schreibt es unter **Annahmen**.
- **Zu groß** (Richtwert > 400 geänderte Zeilen ohne generierten Code): Aufteilung als Frage vorschlagen. Nach Zustimmung die
  Teile als Stories anlegen (Parent, Tags, `Custom.AutonomyLevel` wie das Item, zusätzlich Tag `aus-aufteilung`, Links) und
  direkt auf `Ready for Agent` setzen – die Zustimmung ist die Freigabe (Grundsatz 2).
- **Vorgänger offen** ist kein Blocker und keine Frage: Plan fertigstellen, `State = Active`. Der Dispatcher startet die
  Umsetzung, sobald alle Vorgänger `Closed` sind. Fehlt ein Predecessor-Link zu einem `depends_on` der Spec: anlegen.
- Ohne Fragen: `State = Active` → `PLANNED`.

### 2. Umsetzung (Modus `UMSETZUNG`)
- Neuesten Plan lesen. Sind Vorgänger seit dem Plan gemergt, den Plan kurz gegen `main` abgleichen (Namen, Pfade); Abweichungen
  als „Plan v+1“.
- Branch `feature/<id>-<slug>` (Bug: `bug/<id>-<slug>`) von `main`. Meldet der Dispatcher eine **Fortsetzung**, auf dem
  vorhandenen Branch weiterarbeiten, nicht neu beginnen.
- **Code auf Englisch** (Grundsatz 13), Fachbegriffe über die Tabelle „Code-Namen“ der `CLAUDE.md`.
- Tests für jedes Akzeptanzkriterium. Commits klein, jede Nachricht endet mit `AB#<id>`. **Nach jedem Plan-Schritt committen
  und pushen.**
- Keine Rückfragen. Unklares: konservative Annahme, im PR dokumentieren. Abbruch nur bei harten Stopps ([06](06-eskalation.md)).

### 3. Selbstprüfung
- Über `pruefe <befehl>`: Build, Lint/Format, Typprüfung und die **Tests der geänderten Bereiche** (Unit-Tests).
- **Nicht lokal:** Tests mit Containern (z. B. Testcontainers, Datenbank- oder Identity-Container), der Volltest der Umgebung, E2E- und
  Figma-Vergleichstests. Sie laufen in der CI des Dispatchers bzw. nachts als Härtetest auf `main`. Lokal kosten sie viele Minuten, laufen bei parallelen Agenten
  in Timeouts und blockieren den Rechner.
- [Definition of Done](../checklists/definition-of-done.md) und die [Review-Kriterien](../checklists/review-kriterien.md)
  durchgehen und Absehbares selbst beheben.

### 4. Pull Request und Übergabe
- PR nach [`templates/pr-beschreibung.md`](../templates/pr-beschreibung.md) (mit Annahmen, Abweichungen, Erkenntnissen),
  Work Item verknüpft, **Auto-Complete** (Squash, Quellbranch löschen, Work Items abschließen).
- `State = In Review`, Kurzkommentar mit PR-Link → `HANDED_OVER`. CI und Review startet der Dispatcher.

### 5. Nacharbeit (Modus `NACHARBEIT`, Tag `changes-requested`)
- Grund steht im PR (Review-Befunde als Threads) oder im Work Item (Kommentar „CI rot (Agent-Host)“ mit Protokollauszug).
- **Nur die BLOCKER** beheben, je BLOCKER ein Test, falls sinnvoll. Hinweise sind optional. In jedem Thread kurz antworten,
  auf „Fixed“ setzen, `changes-requested` entfernen, `State = In Review` → `HANDED_OVER`.
- Merge-Konflikt mit `main`: `origin/main` hineinmergen, beide Seiten erhalten, betroffene Tests, pushen.

### 6. Screenshots bei sichtbaren UI-Änderungen
Im Artefakt-Ordner, den der Dispatcher nennt (nie committen), höchstens 6 PNG in Handy-Ansicht 390×844, mit
`screenshots.json`. Nur bei sichtbaren Änderungen.

## Verbote
- Kein Merge, kein Push nach `main`, keine Änderung am Regelwerk (`.agent-rules/`) oder an `docs/agenten/erkenntnisse.md`.
- **Den Submodul-Zeiger `.agent-rules` nicht mitcommitten.** Die Arbeitskopie holt den neuesten Regelwerk-Stand, deshalb zeigt `git status` den Zeiger als geändert. Nur Dateien gezielt hinzufügen (`git add <pfade>`), kein `git add -A`. Einen älteren Zeiger als `main` setzt der Durchfluss-Wächter zurück. Eine bewusste Anhebung muss im Plan stehen.
- Keine Tests deaktivieren, um grün zu werden. Keine Secrets in Code, Tests, Logs oder Doku.
- Keine Arbeit über die Akzeptanzkriterien hinaus.
