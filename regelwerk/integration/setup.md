# Ein Produkt-Repo an den Flow anschließen

Einmalig pro Repo. Danach gelten alle Regeln aus `agentic-flow` automatisch, Updates kommen über das Submodul. Die Agenten laufen auf dem Agent-Host ([`flow/08-lokaler-betrieb.md`](../flow/08-lokaler-betrieb.md)), nicht in Azure Pipelines.

## 1. Regeln einbinden (Submodul)
```bash
git submodule add ../agentic-flow .agent-rules     # relativer Pfad = gleiches Projekt
cp .agent-rules/integration/CLAUDE.md.template CLAUDE.md
cp .agent-rules/integration/AGENTS.md.template AGENTS.md
```
`CLAUDE.md` ausfüllen (Stack, Befehle, Architektur) und **ein Prüfskript** angeben, das alle Prüfungen der CI ausführt (Format, Lint, Typen, Tests, Build) und bei Fehlern mit Exit-Code ≠ 0 endet. Der Dispatcher führt genau dieses Skript als lokale CI aus.

## 2. Berechtigungen des Agent-Kontos
Das Agent-Konto des Rechners (`agent_konto` in `host.yaml`, Lizenz Basic) im Projekt als Mitglied der Gruppe *Contributors*. Zusätzlich prüfen:
- Project Settings → Repositories → *<repo>* → Security → Agent-Konto: **Contribute**, **Create branch**, **Contribute to pull requests** = Allow
- Project Settings → Repositories → *agentic-flow* → Security → Agent-Konto: **Read** = Allow
- Boards → Area `<projekt>` → Security → Agent-Konto: **Edit work items in this node**, **View work items in this node** = Allow

## 3. Branch Policies auf `main`
Project Settings → Repositories → *<repo>* → Policies → Branch `main`:

| Policy | Einstellung |
|---|---|
| Status check `bee-agent/ci` | **Required**, Status zurücksetzen bei neuem Push |
| Status check `bee-agent/review` | **Required**, Status zurücksetzen bei neuem Push |
| Check for linked work items | **Required** |
| Check for comment resolution | **Required** |
| Limit merge types | nur **Squash merge** |
| Require a minimum number of reviewers | **aus** (das Agent-Review ersetzt es; keine menschliche Pflicht-Freigabe) |

Ohne die beiden Status-Policies würde Auto-Complete einen PR **sofort** mergen. Die Policies müssen stehen, bevor der erste Dev-Agent läuft.

## 4. `hosting.yaml` anlegen
Wo das Produkt läuft und wie es ausgerollt wird, nach dem Schema in [`flow/09-ausrollen.md`](../flow/09-ausrollen.md). Ohne `hosting.yaml` bietet der Dispatcher kein Ausrollen an.

## 5. Repo im Dispatcher anmelden
Auf dem Agent-Host das Repo nach `~/work/<projekt>/<repo>` klonen (mit Submodulen) und in der Dispatcher-Konfiguration eintragen: Projekt, Repo, Prüfskript, Team.

## 6. Test
1. Eine kleine Story auf `Ready for Agent` setzen.
2. Prüfen (am Handy mit `/status`): Item wandert Planning → Planned → In Development → In Review, PR wird erstellt, CI und Review laufen, nach dem Merge ist das Item `Closed` und der Dispatcher nimmt das nächste.

## Regeln aktualisieren
Nichts zu tun: Der Dispatcher holt vor jedem Job den neuesten Stand (`git submodule update --remote`). Für lokale Arbeit: `git submodule update --remote .agent-rules`.

> Die Vorlagen unter `integration/pipelines/` stammen aus dem früheren Pipeline-Betrieb und werden nicht mehr verwendet.
