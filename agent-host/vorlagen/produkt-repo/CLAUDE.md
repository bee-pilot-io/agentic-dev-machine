# CLAUDE.md – $REPO

<!-- Vorlage für Produkt-Repos. Als CLAUDE.md ins Repo-Root kopieren und den unteren Teil ausfüllen.
     Die @-Zeilen binden die gemeinsamen Regeln aus dem Submodul .agent-rules ein. -->

Dieses Repo folgt dem agentischen Entwicklungsflow aus `agentic-flow` (eingebunden unter `.agent-rules/`, nur lesend).

@.agent-rules/flow/00-grundsaetze.md
@.agent-rules/flow/01-lebenszyklus.md
@.agent-rules/flow/03-dev-agent.md
@.agent-rules/flow/06-eskalation.md
@.agent-rules/checklists/definition-of-done.md

Für Reviews zusätzlich: `.agent-rules/flow/04-review-agent.md` und `.agent-rules/checklists/review-*.md`.

---

## Repo-spezifisch (ausfüllen)

### Stack
- Sprache / Framework:
- Datenbank:
- Hosting / Infrastruktur:

### Befehle
| Zweck | Befehl |
|---|---|
| Abhängigkeiten installieren | |
| Build | |
| Unit-Tests | |
| Integrationstests | |
| Lint / Format | |
| Typprüfung | |
| Lokal starten | |

### Architektur
- Bounded Contexts und ihre Ordner:
  - `<Context>` → `src/<context>/{domain,application,infrastructure}`
- Wichtige Konventionen:
- ADRs liegen in:

### Besonderheiten
- <z. B. generierter Code, der nicht angefasst wird; Umgebungen; Feature Flags>
