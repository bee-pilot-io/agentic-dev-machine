<!-- Vorlage für PR-Beschreibungen des Dev-Agenten -->
## <Story-Titel> (AB#<id>)

**Spec:** `specs/<pfad>.md#s<n>` · **Plan:** Kommentar „Entwicklungsplan v<N>“ in AB#<id> · **Autonomy Level:** <…>

### Was wurde geändert
- <Stichpunkte, fachlich formuliert>

### Akzeptanzkriterien → Tests
| AC | Erfüllt durch | Test |
|---|---|---|
| AC1 | <Datei/Funktion> | `<testname>` |

### Abweichungen vom Plan
<„Keine“ oder Liste mit Begründung>

### Annahmen während der Umsetzung
<„Keine“ oder A1, A2 … mit Begründung>

### Erkenntnisse
<„Keine“ oder: was in diesem Zyklus schiefging oder überraschte (rote Prüfung, falsche Annahme, Nacharbeit) – je Punkt Ursache und Vorschlag für eine Gegenmaßnahme (Hinweis, Checkliste, Test, mechanische Prüfung, Regel). Siehe `flow/11-wissen-und-lernen.md`.>

### Querschnitt
- **Security:** <…>
- **Infrastruktur / Migration / Konfiguration:** <…>
- **Breaking Changes:** <nein / ja + Migrationspfad>

### Selbstprüfung
- [ ] Definition of Done erfüllt
- [ ] Review-Checklisten selbst durchgegangen
- [ ] Build, Lint, Tests lokal grün
