<!-- Vorlage für den Planungs-Kommentar des Dev-Agenten im Work Item. Überschrift exakt beibehalten, sie wird maschinell erkannt. Kurz halten: Der Plan beschreibt, was die Akzeptanzkriterien verlangen – nicht mehr. -->
## 🧭 Entwicklungsplan v<N> – AB#<id>

**Agent:** <session-id> · **Spec:** `specs/<pfad>.md#s<n>` · **Branch:** `feature/<id>-<slug>`

### 1. Verständnis
<2–4 Sätze: Was soll erreicht werden und warum?>

### 2. Änderungen
| # | Datei / Modul | Änderung |
|---|---|---|
| 1 | | |

BEREICHE: <ordner-oder-datei>, <ordner-oder-datei>, db:<tabelle>
<!-- Pflichtzeile, maschinell gelesen: alle Ordner/Dateien, die die Umsetzung anlegt oder ändert – so konkret wie möglich.
Sammeldateien (Lockfiles, CLAUDE.md, zentrale Paketversionen) weglassen. Daraus legt der Dispatcher die konfliktfreie
Reihenfolge fest. -->

**Code-Namen (englisch):** <Fachbegriff → Name im Code; neue Begriffe kommen in die Tabelle „Code-Namen“ der CLAUDE.md>
<!-- Vor dem Posten alle konkreten neuen Code-Namen im gesamten Plan nach Grundsatz 13 prüfen.
Dateipfade (auch in BEREICHE), Skript- und Testnamen, Bezeichner sowie Datenbank- und Konfigurationsnamen
bei Bedarf direkt im Plan korrigieren. -->

### 3. Tests je Akzeptanzkriterium
| Akzeptanzkriterium | Test (Art, Name/Ort) |
|---|---|
| AC1 | |

Tests mit Containern, Volltest, E2E und Figma-Vergleich laufen in der CI, nicht in der Selbstprüfung.

### 4. Annahmen und Risiken
- A1: <Entscheidung, die der Agent selbst getroffen hat, mit Begründung>
- Sicherheit/Daten: <betrifft die Änderung Berechtigungen, Secrets, personenbezogene Daten oder das Schema? Wenn ja: wie
  abgesichert und getestet – sonst „nicht betroffen“>

### 5. Umfang
~<n> Zeilen in <n> Dateien. ☐ passt in einen PR / ☐ Aufteilung nötig: <Vorschlag>

### 6. Modellplan
```modellplan
aufgabentyp: <docs | config | test | small-fix | feature | feature-complex | security | migration | refactor>
umsetzung: <sonnet | opus>
begruendung: <ein Satz>
```

### 7. Offene Fragen
<„Keine – Umsetzung startet.“ ODER Fragenblock nach templates/fragen.md>
