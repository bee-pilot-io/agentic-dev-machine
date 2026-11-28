# Review-Kriterien

Eine Liste für den Dev-Agenten (Selbstprüfung). Für das Review ist sie Orientierung: Ein Verstoß ist **nur** dann ein
BLOCKER, wenn er unter einen der vier BLOCKER-Gründe aus [04](../flow/04-review-agent.md) fällt (Security, Datenverlust,
Kriterium offensichtlich nicht umgesetzt, sicher kaputt). Alles andere ist ein Hinweis.

## Fachlich
- [ ] Jedes Akzeptanzkriterium ist umgesetzt und durch mindestens einen automatisierten Test abgedeckt.
- [ ] Out-of-Scope-Punkte der Spec sind nicht umgesetzt; Domänenregeln und Glossar der Spec sind eingehalten.
- [ ] UI folgt den verlinkten Figma-Frames; Abweichungen sind in der PR-Beschreibung begründet.

## Security und Daten
- [ ] Keine Secrets in Code, Tests, Logs, Doku oder Parametern; keine personenbezogenen Daten in Logs.
- [ ] Neue Endpunkte und Aktionen prüfen Authentifizierung, Rolle und Mandant.
- [ ] Eingaben an Systemgrenzen werden validiert; keine Injection (SQL, Shell, HTML).
- [ ] Schemaänderungen über Migrationen; kein Datenverlust bestehender Daten.

## Code
- [ ] ⛔ Code auf Englisch (Grundsatz 13): Ordner, Dateien, Bezeichner, Datenbank, Konfiguration, Routen, Kommentare;
      Fachbegriffe nach „Code-Namen“ der `CLAUDE.md`. Doku-Inhalte, UI-Texte und Commit-/PR-Texte bleiben deutsch.
- [ ] Bestehende Muster des Repos werden genutzt; keine doppelte Logik.
- [ ] Neue Abhängigkeiten nur, wenn nötig, Versionen gepinnt.

## Tests
- [ ] Tests prüfen Verhalten, sind deterministisch (keine festen Sleeps ohne Grund) und nutzen keine echten Personendaten.
- [ ] Keine Tests deaktiviert oder abgeschwächt, um grün zu werden.
