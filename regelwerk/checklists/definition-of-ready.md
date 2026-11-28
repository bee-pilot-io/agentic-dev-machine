# Definition of Ready

Ein Item darf nur auf `Ready for Agent`, wenn **alle** Punkte erfüllt sind. Claude Desktop prüft das in der Spec-Phase, der Mensch bestätigt mit dem State-Wechsel.

## Spec
- [ ] Spec ist von einem Menschen freigegeben (`status: approved`/`synced` im Repo **oder** Freigabevermerk in der externen Quelle)
- [ ] Keine offenen Fragen zur Story (kein Tag `needs-human`)
- [ ] Der Dev-Agent erreicht alle Inhalte: Spec im Repo **oder** vollständiger fachlicher Inhalt im Work Item
- [ ] Benötigte Artefakte (Mockups, PDFs, Beispieldaten …) sind angehängt oder per für Agenten erreichbarem Link verfügbar
- [ ] Glossar enthält alle fachlichen Begriffe der Story
- [ ] Out of Scope ist beschrieben

## Work Item
- [ ] Titel im Format `<Verb> <Objekt>`
- [ ] Description nennt die Spec-Quelle (Datei bzw. Dokument, Abschnitt, Stand)
- [ ] Akzeptanzkriterien im Format Given / When / Then, jedes einzeln testbar
- [ ] Parent-Feature gesetzt
- [ ] `Custom.AutonomyLevel` gesetzt
- [ ] Abhängigkeiten als Predecessor-Links gesetzt. Für die **Planung** reicht ein Vorgänger mit fertigem Plan (`Active` oder weiter); die **Umsetzung** startet der Dispatcher erst, wenn alle Vorgänger `Closed` sind. Ein offener Vorgänger ist kein Grund für eine Frage oder `blocked`.

## Umsetzbarkeit
- [ ] Story ist in einem PR umsetzbar (Richtwert < 400 Zeilen)
- [ ] Benötigte Zugänge, Secrets, Infrastruktur existieren oder sind Teil der Story
- [ ] Bei Bugs: Repro-Schritte, erwartetes und tatsächliches Verhalten beschrieben
