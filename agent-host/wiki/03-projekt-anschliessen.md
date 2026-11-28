# Connect a project

Each project runs on **exactly one** machine. The **setup assistant** handles everything that can be automated; it is idempotent and can be re-run at any time. As **admin** on the machine (or Claude Code in the tunnel):

## Existing ADO project
```bash
projekt-einrichten --projekt <ADO-Projekt> [--repo <Repo>] [--ci scripts/ci.sh]
```

## New ADO project
```bash
projekt-einrichten --projekt <neuer Name> --neu
```

## What the assistant does

| Step | Result |
|---|---|
| 1 ADO | Process "Agile Agentic", fields, states (Ready for Agent, Planning, In Review), board, swimlanes, card rules, queries, templates, branch policies (statuses `bee-agent/ci` and `bee-agent/review`, linked work item, comments, squash only; `bee-agent` here is just the fixed name of the check statuses, not an account), the machine's agent account (`agent_konto` in `host.yaml`) in the team, collective ticket "Erkenntnisse der Agenten pflegen" (Maintain the agents' learnings) |
| 2 Repo | for an empty repo: scaffold (`CLAUDE.md`, `AGENTS.md`, `hosting.yaml`, `scripts/ci.sh`, learnings, rules submodule `.agent-rules` → central rules) |
| 3 Configuration | `~/.config/agent-host/rechner/projekte/<projekt>.yaml` on the machine (**observe** mode, `mode: observe`) |
| 4 Working copy | `~agent/work/<projekt>/<repo>` |
| 5 Telegram | Hint for, or check of, the project bot |
| 6 Readiness | Checklist |

## 🧑 Afterwards
1. **Project bot**: @BotFather → `/newbot` → `projekt-einrichten --projekt <name> --bot-token` → send `/start` to the bot.
2. Fill in **CLAUDE.md** (stack, commands, check script) and **hosting.yaml** – a good first story for the agent.
3. In observe mode, check what the dispatcher *would* do (👀 messages in the project bot).
4. Go live: `projekt-einrichten --projekt <name> --live` (immediate, local); permanently via `mode: live` in the project file.

## Move a project
Copy the project file from `~/.config/agent-host/rechner/projekte/` on the old machine to the new one (or run `projekt-einrichten` there), delete it on the old one, and store the bot token on the new machine. Let running items finish first (`/pause` in the project bot).
