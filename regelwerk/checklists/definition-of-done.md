# Definition of Done

Der Dev-Agent prüft diese Liste vor dem PR (Selbstprüfung), der Review-Agent bestätigt sie.

## Funktion
- [ ] Jedes Akzeptanzkriterium ist umgesetzt
- [ ] Jedes Akzeptanzkriterium ist durch mindestens einen automatisierten Test abgedeckt (Test-Name verweist auf das Kriterium)
- [ ] Out-of-Scope-Punkte wurden nicht umgesetzt

## Qualität
- [ ] Build, Lint, Formatierung, Typprüfung grün
- [ ] Alle bestehenden und neuen Tests grün, keine Tests deaktiviert
- [ ] Keine TODO/FIXME ohne verlinktes Folge-Item
- [ ] Fachbegriffe im Code entsprechen der englischen „Bezeichnung im Code“ des Glossars bzw. der Tabelle „Code-Namen“ in `CLAUDE.md`
- [ ] ⛔ Code auf Englisch (Grundsatz 13): keine deutschen Ordner-, Datei- oder Bezeichnernamen, keine deutschen Kommentare im Code; Prüfskript für Code-Namen grün

## Betrieb
- [ ] Neue Konfiguration ist dokumentiert und hat sichere Defaults
- [ ] Datenbank-Migrationen sind vorwärts- und rückwärts lauffähig oder ausdrücklich als irreversibel gekennzeichnet
- [ ] Logging an neuen Fehlerpfaden ohne personenbezogene Daten oder Secrets

## Nachvollziehbarkeit
- [ ] PR-Beschreibung nach Vorlage, inkl. Annahmen und Abweichungen vom Plan
- [ ] Alle Commits enthalten `AB#<id>`
- [ ] PR mit Work Item verknüpft, Auto-Complete aktiv
