# 10 – Regelebenen

Das wirksame Regelwerk eines Jobs entsteht aus **drei Ebenen**. Alle sind versioniert; Zugangsdaten liegen nie in einem Repo.

| Ebene | Ort | Gilt für | Typische Inhalte |
|---|---|---|---|
| **1. Zentral** | dieses Repo `agentic-flow` (Projekt Agentic-Flow) | alle Rechner, alle Projekte | Lebenszyklus, Dev-/Review-Ablauf, Review-Maßstab, Modellwahl, Ausrollen |
| **2. Rechner** | Repo `agent-host`, Ordner `hosts/<rechner>/regeln/` (gleiche Struktur wie hier) | alle Projekte dieses Rechners | Plätze und Modelle, strengere Ausroll-Regeln, Prompt-Ergänzungen |
| **3. Projekt** | Produkt-Repo | nur dieses Projekt | `CLAUDE.md` (Stack, Befehle), `hosting.yaml`, `docs/agenten/erkenntnisse.md`, `docs/kontexte/` |

## Zusammensetzen
Vor jedem Job legt der Dispatcher in der frischen Arbeitskopie das wirksame Regelwerk unter `.agent-rules/` an:
1. Stand dieses Repos (Branch bzw. Tag laut Kanal des Rechners),
2. darüber die Dateien aus `hosts/<rechner>/regeln/`: **gleicher Pfad ersetzt**, neue Dateien ergänzen,
3. projektspezifisch liest der Agent zusätzlich die Dateien des Produkt-Repos (siehe 03 und `CLAUDE.md`).

Ins Produkt-Repo wird davon nichts committet (`.agent-rules` ist nur lesend).

## Geschützt
`flow/00-grundsaetze.md` kann ein Rechner **nicht ersetzen**, nur ergänzen (Datei `flow/00-grundsaetze.ergaenzung.md`). Ergänzungen dürfen Grundsätze **verschärfen**, nie lockern – z. B. kein „Merge ohne Review“, kein Ausrollen ohne Freigabe.

## Platzhalter
Prompts verwenden `$PROJECT`, `$TEAM`, `$ORG`; der Dispatcher setzt sie aus der Projektkonfiguration ein.

## Herkunft
Jeder Entwicklungsplan und jeder Review-Bericht nennt den wirksamen Stand: Commit dieses Repos und, falls vorhanden, Commit der Rechner-Regeln. So ist nachvollziehbar, nach welchen Regeln gearbeitet wurde.

## Änderungen
- Zentrale Regeln und Rechner-Regeln: nur per PR mit menschlicher Freigabe.
- Verteilung: Jeder Rechner holt neue Stände selbst (Kanal `main` = Vorab, Tag `stabil` = Stabil).
- Agenten ändern weder dieses Repo noch `agent-host`.
