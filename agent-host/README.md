# agent-host

Runs agentic development on the agent host (rules: [`regelwerk/flow/08-lokaler-betrieb.md`](../regelwerk/flow/08-lokaler-betrieb.md), [`09-ausrollen.md`](../regelwerk/flow/09-ausrollen.md)).

| File | Purpose |
|---|---|
| `dispatcher.py` | Polls the boards, runs jobs in parallel slots (Claude: planning/implementation/rework; Codex: review, plan check, learning job; CI), limits, escalation, journal, weekly report |
| API fallback | When the Claude or Codex subscription hits its limit, its jobs continue via a Claude API key (`api_fallback` in host.yaml, key stored as a file). Cost-aware model per task (`API_MODELLE` in the dispatcher), daily budget, costs in the journal (`api_verbrauch`) and in `/status`. Once the subscription is available again, new jobs run on it immediately. |
| `release.py` | Versions (SemVer tags), rollout requests, deploy/preview/store after approval |
| `bot.py` | Telegram control center: status, quotas, answering questions, deciding escalations, coordinator, voice messages |
| `hostlib.py` | ADO, Telegram and quota helpers |
| `prozess.py`, `prozess.md` | Process learning: signals from the journal, correction proposals via Codex, approval via Telegram button, applied by `bin/aktualisieren` |
| `tests/run.sh` | Tests (no real state/ADO/Telegram); run before every applied process patch |
| `coordinator.md`, `plan-pruefung.md`, `vorab-review.md`, `lernen.md` | Prompts for the coordinator and Codex jobs |
| `transcribe.py` | Voice messages → text (local, faster-whisper) |
| `bin/rechner-einrichten` | Sets up a machine (system, sign-ins, connecting, checklist) – usually via `einrichtung/neue-maschine.sh` |
| `bin/aktualisieren`, `bin/versionen.py` | Self-update: new version (tag) → Telegram prompt → tests → installation → health check, otherwise roll back |
| `bin/github_pr.py` | Pull request on GitHub (process learning; machines never push to main) |
| `wissen/vorfaelle.md` | Operational incidents with cause and fix |

Installation and updates: see the [README](../README.md) in the repo root (new machine: `einrichtung/neue-maschine.sh`,
new version: `einrichtung/version-freigeben.sh`). The machine configuration lives only on the machine
(`~/.config/agent-host/rechner/`); the updater installs it for the agent to `~/agent-host/host/`.
The dispatcher reloads changed code by itself as soon as no jobs are running. Until then it only starts jobs that, according to their time limit, will finish before the longest running job. So the queue never stalls and the reload is not delayed.
Credentials never live in the repo (PATs, tokens, `config.json` only in `/home/agent`).
