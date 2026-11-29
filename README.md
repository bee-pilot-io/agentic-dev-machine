# agentic-dev-machine

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

**Your own machine for agentic software development.** A dispatcher works through your tickets around the clock:
Claude and Codex plan, implement and review each other's work, and open pull requests. You steer via Telegram, a web
dashboard and your tracker (Linear or Azure DevOps) – and only step in where a human decision is needed.

> **[→ Full setup guide (SETUP.md)](SETUP.md)** – from an empty server to the first story implemented by an agent.

![Dashboard: running agents, board, quotas and costs](docs/images/dashboard-flow.png)

---

## How value is created

You write the *what* (a ticket with acceptance criteria). The machine delivers the *how* (plan, code, tests, review,
pull request) – and asks you only when it matters.

```mermaid
flowchart LR
    H1["🧑 You<br/>ticket with acceptance criteria<br/>→ Ready for Agent"]
    subgraph M["🖥️ agentic-dev-machine"]
        direction LR
        A["🔎 Analyse<br/>integration guide"] --> P["🧭 Plan"] --> I["🛠️ Implement"]
        I --> C["✅ CI<br/>your check script"]
        C --> R["🔍 Review<br/>the other model"]
        R -- "changes requested" --> I
    end
    H2["🧑 You<br/>approve or merge"]
    D["🚀 Merged & deployed"]
    H1 --> A
    R -- "passed" --> PR["📬 Pull request"] --> H2 --> D
    A -. "questions → the session waits<br/>for your answer" .-> H1
```

**Where the time goes – before and after:**

```mermaid
flowchart TB
    subgraph Before["Without the machine: a developer does everything"]
        direction LR
        a1["Read ticket"] --> a2["Plan"] --> a3["Code"] --> a4["Tests"] --> a5["Review round trips"] --> a6["Merge"]
    end
    subgraph After["With the machine: you decide, agents do the work"]
        direction LR
        b1["🧑 Write ticket"] --> b2["🤖 Plan · code · test · review"] --> b3["🧑 Answer questions<br/>(Telegram buttons)"] --> b4["🧑 Approve"]
    end
```

**What makes it work in practice:**

| | |
|---|---|
| **Two models check each other** | One model implements, the other reviews – blockers go back automatically, after a fixed number of rounds a human decides |
| **Runs on your subscriptions** | Claude and ChatGPT subscriptions first, then extra credits, then an API key with a daily budget – you see every cost |
| **One session per ticket** | Like working with a coding assistant: the same agent session analyses, plans, implements, fixes review findings and writes the final report – it never loses context |
| **Questions where they arise** | A session with a question waits (in any column) until you answer – in the ticket or under *Needs you* – and continues right there |
| **Conflict-free lanes** | Each plan names the areas it touches; overlapping tickets run one after another, the rest in parallel |
| **Many projects in parallel** | One machine serves several repos/boards; WIP limits, priorities and ticket chains keep the flow moving |
| **Humans stay in control** | Observe mode first, questions and approvals in Telegram, protected `main`, every decision logged |
| **Learns from its work** | Lessons from reviews and incidents become rule proposals you can accept with one tap |

```mermaid
flowchart LR
    T1["Ticket"] --> W["Agent works"] --> L["Lesson learned<br/>(review, incident)"]
    L --> V["Proposal in Telegram"] --> A{"You accept?"}
    A -- yes --> PR["Pull request to the rules"] --> NV["Next version"] --> ALL["All machines<br/>work better"]
    A -- no --> X["Discarded"]
```

## Architecture

```mermaid
flowchart TB
    subgraph You["You"]
        TG["📱 Telegram"]
        WEB["🌐 Dashboard<br/>(browser, VS Code)"]
        TR["📋 Linear or Azure DevOps"]
    end
    subgraph Host["Your machine (Ubuntu)"]
        DIS["Dispatcher"]
        BOT["Telegram bot"]
        MON["Dashboard server<br/>users & permissions"]
        AG["Agents: Claude Code, Codex<br/>(user 'agent', no sudo)"]
        UPD["Self-update<br/>(asks before installing)"]
    end
    GH["GitHub: product repos<br/>pull requests"]
    UP["This repo: versions vX.Y.Z"]
    TR <--> DIS
    DIS --> AG --> GH
    TG <--> BOT <--> DIS
    WEB <-->|"SSH tunnel or private Dev Tunnel"| MON
    UP --> UPD --> Host
```

| Folder | Content |
|---|---|
| `agent-host/` | dispatcher, Telegram bot, prompts, setup and update scripts (`bin/`), tests |
| `regelwerk/` | central rules (flow, roles, model choice, review criteria) that go into every working copy |
| `monitor/` | dashboard, chat and web access, VS Code extension |
| `einrichtung/` | on your laptop: set up a new machine, release a new version |

## Quick start

```sh
git clone https://github.com/bee-pilot-io/agentic-dev-machine.git && cd agentic-dev-machine
./einrichtung/neue-maschine.sh
```

The script sets up a **new DigitalOcean droplet**, an **existing machine via SSH** or **this computer** (Ubuntu 24.04+,
at least 8 vCPU / 16 GB) and guides you through system, sign-ins, connect and checklist. What you need beforehand
(tracker access, Telegram bot, Claude and ChatGPT subscriptions) and how to connect projects afterwards is described step
by step in **[SETUP.md](SETUP.md)**.

## Dashboard

Running agents per project and phase, board with WIP limits, quotas and costs, decisions waiting for you, rollout,
local runs and all machine settings. Share it with your team: each person gets their own token with exactly the tabs
and projects they may see.

![Users & permissions](docs/images/dashboard-users.png)

## Versions and updates

- A version is a tag `vX.Y.Z`. Pre-releases `vX.Y.Z-rc.N` are only offered to machines on the `vorab` channel.
- Every machine asks **in Telegram**: "install vX.Y.Z / later". After "install":
  1. The tests of the new version run on the machine. If they fail, nothing is installed.
  2. The current state is backed up, then code, rules and dashboard are installed. Running jobs keep running.
  3. Health check: the dispatcher has to keep working with the new code – otherwise the machine rolls back
     automatically and tells you.
- Because this repository is public, machines fetch updates without credentials.
- Your own fork: release with `./einrichtung/version-freigeben.sh [patch|minor|major]` (checks, runs the tests, writes the
  changelog, tags and pushes).

## Security model

- **Machines only read.** Updates come from the public repo without credentials. `main` and the tags `v*` are protected;
  an optional machine token may only push branches and open pull requests (process learning). Only maintainers merge and
  release – a compromised machine cannot distribute code to the others.
- **The agent user** has no sudo and no access to this repo. Tokens, updates and installation belong to the admin.
- **The machine configuration** (`~/.config/agent-host/rechner/`: host.yaml, projects, machine rules) lives only on the
  machine, with local git history. Credentials are never stored in a repository.
- **The dashboard** listens on localhost only. Remote access goes through SSH or a private Dev Tunnel plus a personal
  token; chat and file view are admin-only.

## Your own fork: one-time GitHub setup

- Ruleset for `main`: pull request required, status check "Tests", no force push, no deletion. Bypass only for the
  repository admin role so that `version-freigeben.sh` can push.
- Ruleset for tags `v*`: create, update and delete for repository admins only.
- Optional per machine a fine-grained token (process learning only): this repo only, Contents and Pull requests read and
  write.

## Language

The code, rules and setup scripts are written in German. The dashboard and the Telegram bot speak German, English and
Spanish (Settings → Machine → Language). Contributions to translations are welcome.

## License and liability

[MIT](LICENSE) – free to use, modify and share. The software is provided **"as is", without warranty and without
liability**. Agents write code, open pull requests and – if you enable it – merge and deploy; you are responsible for how
you use it. Contributions are welcome (issue or pull request).
