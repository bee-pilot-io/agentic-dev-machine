# Overview

Agentic development: agents plan, implement and review tickets from Azure DevOps around the clock. Humans write specs, approve and decide – on the board or via Telegram.

## Building blocks

| Building block | Where | Purpose |
|---|---|---|
| **Central rules** | `regelwerk/` in the repo `bee-pilot-io/agentic-dev-machine` | Lifecycle, dev/review flow, review standard, model choice, rollout – for all projects |
| **Agent host** | `agent-host/` in the repo `bee-pilot-io/agentic-dev-machine` | Dispatcher, Telegram bots, setup, self-update; the machine configuration lives locally on each machine (`~/.config/agent-host/rechner/`) |
| **Machine (agent host)** | Linux machine or droplet | runs the agents; serves **n projects**, each project runs on **exactly one** machine |
| **Product repos** | one per ADO project | code + `CLAUDE.md`, `hosting.yaml`, `docs/agenten/erkenntnisse.md` |

## On a machine

| User | Role |
|---|---|
| **Admin** (e.g. `admin`) | a human or Claude Code in the VS Code tunnel; sets up, pulls updates, connects projects |
| **agent** | runs the dispatcher, bots and agents; **no** sudo, **no** access to the `agentic-dev-machine` repo |

| Service (user agent) | Task |
|---|---|
| `agent-dispatcher` | polls the boards, starts jobs in parallel (2 × Claude, 1 × Codex, 1 × CI), watchdog, state check, rollout |
| `agent-bot@<projekt>` | Telegram bot per project: questions, approvals, escalations, rollout, coordinator |
| `agent-bot@_host` | Host bot: cross-project notifications (limits, weekly report, process review, operational errors) |
| `agent-host-update.timer` (admin) | every 5 min fetches code, configuration and rules at the state of the channel |

## Pages
- [Set up a new machine](02-neuen-rechner-einrichten.md)
- [Connect a project](03-projekt-anschliessen.md)
- [Operation and Telegram](04-betrieb-und-telegram.md)
- [Updates and rule levels](05-updates-und-regelebenen.md)
