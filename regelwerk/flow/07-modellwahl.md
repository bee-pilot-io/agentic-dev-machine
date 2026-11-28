# 07 – Modellwahl

Ziel: **Kosten senken, ohne Qualität zu verlieren.** Teure Modelle dort, wo Fehler teuer sind (Planung, Review), günstige dort, wo die Arbeit gut abgesichert ist (klar geplante Umsetzung, Teilaufgaben). Abgerechnet wird über Abos (Claude, ChatGPT). Gespart werden also vor allem Nutzungslimits; die Regeln gelten unverändert auch bei Abrechnung nach Tokens.

## Modelle und feste Zuordnung

| Phase | Anbieter / Modell | Wer entscheidet |
|---|---|---|
| Analyse + Entwicklungsplan | Claude **Opus** | fest |
| Umsetzung + Selbstprüfung | Claude **Sonnet** oder **Opus** (siehe unten) | **Dev-Agent im Modellplan** |
| Umsetzung kleiner Typen (`docs`, `config`, `test`, `small-fix`) | **Codex**, solange das ChatGPT-Kontingent Luft hat, sonst Sonnet | **Dispatcher** (siehe „Zwei Anbieter“) |
| Teilaufgaben in der Umsetzung (Code durchsuchen, Logs und Testausgaben auswerten, Doku lesen) | Claude **Haiku** über Subagents | Dev-Agent |
| Review | **Codex** (ChatGPT-Abo), Modell in der Dispatcher-Konfiguration; hat Codex umgesetzt: **Claude Sonnet** (`high`) | **fest, nie vom Dev-Agenten** |
| Ketten-Analyse | Claude **Sonnet** (`high`) | fest |
| Lern-Job (Erkenntnisse vorschlagen) | **Codex** | fest |
| Nacharbeit nach Review | wie die Umsetzung, ggf. eskaliert (siehe unten) | Regel |

Begründung für das feste Review-Modell: Wer entwickelt, prüft nicht ([00-grundsaetze.md](00-grundsaetze.md) Nr. 6). Der Dev-Agent darf deshalb auch nicht bestimmen, wie stark sein Prüfer ist. Ein Modell eines anderen Herstellers prüft zudem unabhängiger.

## Aufgabentyp → Umsetzungsmodell

Der Dev-Agent bestimmt im Plan den **Aufgabentyp** des Items und daraus das Modell:

| Aufgabentyp | Typische Merkmale | Modell |
|---|---|---|
| `docs` | Nur Doku, Hilfetexte, Kommentare | Sonnet |
| `config` | Konfiguration, Abhängigkeiten, Build-Skripte ohne Logikänderung | Sonnet |
| `test` | Nur Tests ergänzen oder reparieren | Sonnet |
| `small-fix` | Klar lokalisierter Fehler, ≤ 3 Dateien, keine neue Domänenlogik | Sonnet |
| `feature` | Neue fachliche Funktion in **einem** Bounded Context, bestehende Muster | Sonnet |
| `feature-complex` | Mehrere Bounded Contexts, neues Muster, nebenläufige Abläufe, Offline-Sync | **Opus** |
| `security` | Authentifizierung, Rechte, RLS, Secrets, personenbezogene Daten | **Opus** |
| `migration` | Datenbankschema, Datenmigration, inkompatible Schnittstellen | **Opus** |
| `refactor` | Umbau ohne Verhaltensänderung über mehrere Module | **Opus** |

**Im Zweifel Sonnet.** Die automatische Eskalation (unten) übernimmt, wenn Sonnet nicht reicht – das ist günstiger, als vorsorglich Opus zu nehmen. Opus nur, wenn der Plan **konkret** begründet, warum der Typ zutrifft (welche Daten, welche Rechte, welche Migration).
**Bugs** sind standardmäßig `small-fix` (Sonnet), auch wenn mehrere Stellen dasselbe Muster haben. **Nacharbeit** läuft auf Sonnet, außer das Item wurde bereits eskaliert. Menschen übersteuern jederzeit mit dem Tag `model:opus` oder `model:sonnet` am Work Item; der Tag hat Vorrang vor dem Plan.

## Zwei Anbieter: Codex setzt um, Claude prüft

Ziel ist Kosteneffizienz über **beide** Abos bei unverändertem Qualitätsanspruch. Der Dev-Agent wählt wie bisher Typ und
Claude-Modell. Steht dort `sonnet` und ist der Typ `docs`, `config`, `test` oder `small-fix`, setzt der Dispatcher
stattdessen **Codex** ein – aber nur, wenn das Codex-Kontingent Reserve hat (Standard: Woche < 50 %, 5 Std. < 60 %).
Reviews haben am Codex-Kontingent Vorrang: Darüber setzt wieder Sonnet um und Codex prüft.

- **Wer entwickelt, prüft nicht – auch nicht derselbe Hersteller.** Hat Codex zuletzt umgesetzt, prüft Claude Sonnet
  (`high`, Maßstab des Ersatz-Reviews: jede geänderte Datei ganz). Ist Claude im Limit, wartet das Review; Codex prüft
  nie seine eigene Arbeit.
- Nie Codex bei Opus (Plan oder Eskalation verlangt Stärke), bei einem Modell-Tag am Work Item oder nach einer Eskalation.
- Nacharbeit bleibt beim Hersteller der Umsetzung (Codex bessert eigenes nach, Claude-Umsetzungen bleiben bei Claude).
- Einstellungen in `host.yaml` unter `codex_umsetzung` (Typen, Schwellen, Effort, Review-Modell, `aktiv: false` schaltet ab).

## Modellplan im Entwicklungsplan

Jeder Entwicklungsplan enthält den Abschnitt „Modellplan“ ([`templates/entwicklungsplan.md`](../templates/entwicklungsplan.md)) mit Aufgabentyp, gewähltem Modell, kurzer Begründung und einem maschinenlesbaren Block, den der Dispatcher auswertet:

````
```modellplan
aufgabentyp: feature
umsetzung: sonnet
begruendung: Neue Auswertung im Bounded Context Training nach bestehendem Muster, keine Migration.
```
````

Fehlt der Block oder ist er ungültig, setzt der Dispatcher `opus` ein.

## Eskalation

- Review **nicht bestanden** in Runde 1 mit Sonnet oder Codex → Nacharbeit mit **Opus**.
- Lokale CI nach der Umsetzung zweimal rot → nächster Versuch mit **Opus**.
- Eine Eskalation gilt für **höchstens eine Opus-Nacharbeit** (`max_opus_nacharbeit`). Besteht auch sie nicht, liegt es
  selten am Modell: Es geht auf Sonnet weiter bzw. an den Ticket-Lotsen. (November: eskalierte Items liefen bis zu vier
  Opus-Nacharbeiten, rund ein Drittel der Claude-Kosten, ohne schneller zu bestehen.)
- Kein automatisches Opus für Engpass-Items (viele Nachfolger); sie bekommen nur einen zusätzlichen Umsetzungsplatz.
- Jede Eskalation wird als Kommentar am Work Item vermerkt (`Modell eskaliert: sonnet → opus, Grund: …`) und der Tag `model-escalated` gesetzt. Das ist die Datengrundlage, um die Tabelle oben später nachzuschärfen.

## Nutzungslimits

| Situation | Verhalten |
|---|---|
| Claude-Limit erreicht | Sofort Meldung aufs Handy. Dispatcher startet keine Claude-Phasen mehr, prüft ab der Freigabezeit per Testanfrage und macht automatisch weiter (mit Meldung). Reviews (Codex) laufen weiter. |
| ChatGPT-Limit erreicht | Sofort Meldung aufs Handy. Reviews warten und laufen nach Freigabe automatisch weiter (mit Meldung). Kein Ersatz-Review durch Claude (Unabhängigkeit). |
| Beide Limits erreicht | Alles pausiert, nichts geht verloren; der Dispatcher setzt automatisch fort. |

## Denktiefe (Effort) je Phase

| Phase | Effort |
|---|---|
| Planung (Opus) | `high` – der Plan entscheidet über die Zahl der Review-Runden |
| Umsetzung | `medium`; bei `small-fix`, `docs`, `config`, `test`: `low` |
| Nacharbeit | `medium` |
| Haiku-Subagent `recherche` | Standard |
| Codex: Review | Standard · Lern-Job: `low` |

## Sparregeln (ohne Qualitätsverlust)

1. **Kein Modellaufruf ohne Arbeit.** Ob es Arbeit gibt, prüft der Dispatcher ohne LLM.
2. **Frische, schlanke Sessions je Phase.** Planung, Umsetzung und Review laufen in getrennten Sessions. Die Umsetzung bekommt den Plan als Eingabe, nicht den ganzen Analyseverlauf.
3. **Lesen delegieren – Pflicht.** Großflächiges Suchen im Code (mehr als eine Handvoll Dateien), das Lesen langer Test-, Build- oder Log-Ausgaben und das Durchsehen von Doku gehen **immer** an den Haiku-Subagenten `recherche`; der Hauptagent bekommt nur das Ergebnis. Selbst liest er nur die Dateien, die er ändert, und deren direktes Umfeld.
4. **Plan vor Code.** Ein guter Plan spart Review-Runden; jede zusätzliche Runde kostet Umsetzung und Review erneut.
5. **Kurze Werkzeugausgaben.** Jede Ausgabe bleibt für alle weiteren Züge im Kontext und wird jedes Mal mitgelesen. Prüfskripte, Tests und Builds laufen über den Wrapper `pruefe` des Agent-Hosts (volle Ausgabe in eine Datei, im Kontext nur Ergebnis, Fehlerstellen und die letzten Zeilen). Lange Ausgaben liest der Subagent `recherche`.
6. **Gezielt prüfen, voll prüft die CI.** In der Selbstprüfung laufen Build, Typprüfung, Lint und die **betroffenen Unit-Tests** – keine Tests mit Containern, kein Volltest, keine E2E- oder Figma-Tests. Das vollständige Prüfskript führt der Dispatcher als CI aus (ohne Modell).
7. **Reviews lesen gezielt.** Der Review-Agent liest den Diff, die geänderten Dateien und deren direktes Umfeld – kein Durchsuchen des ganzen Repos.
9. **Keine externen Gratis-Modelle** für Code oder Spec-Inhalte (Datenschutz, Qualität). Ausnahmen nur per Regeländerung.
