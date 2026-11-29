# Setup guide

This guide takes you from zero to the first story an agent implements on its own. Plan for about an hour, 20–30 minutes
of which is the setup script. Everything is guided: the script asks for what it needs and checks every input right away.

> **No warranty:** The software is provided "as is" under the [MIT License](LICENSE), without warranty and without
> liability. The agents write code, open pull requests and – if you enable it – merge and deploy. Review what they do,
> especially at the beginning (observe mode, see step 6).

## Contents

1. [Requirements](#1-requirements)
2. [Prepare accounts and credentials](#2-prepare-accounts-and-credentials)
3. [Upstream or your own fork?](#3-upstream-or-your-own-fork)
4. [Set up the machine](#4-set-up-the-machine)
5. [Open the dashboard](#5-open-the-dashboard)
6. [Connect a project](#6-connect-a-project)
7. [Your first story](#7-your-first-story)
8. [More people: users & permissions](#8-more-people-users--permissions)
9. [Updates](#9-updates)
10. [Troubleshooting](#10-troubleshooting)

> The setup scripts and command names are German (they are literal – type them as shown). Telegram messages and the
> dashboard follow the machine language: set it to English in the dashboard under **Settings → Machine → Language**
> (`sprache: en`; `de` and `es` are available too).

---

## 1. Requirements

| | |
|---|---|
| **Machine** | Ubuntu 24.04 LTS (or newer), x86_64: a new DigitalOcean droplet, an existing server via SSH, or your own computer |
| **Size** | at least 8 vCPU, 16 GB RAM, 160 GB disk (builds, Docker, two agents in parallel). DigitalOcean: `s-8vcpu-16gb` |
| **Network** | outbound internet. Inbound only **SSH** – Telegram, tracker, GitHub, Claude and Dev Tunnels are all outbound |
| **Your laptop** | Linux or macOS with `git`, `ssh`, `curl`, `python3`, `tar` |
| **Subscriptions** | a Claude subscription (Pro/Max) and a ChatGPT subscription (Plus/Pro) **for the agent** – they define how much it can work |

> If two machines sign in with the same Claude or ChatGPT accounts, they share the quota.

## 2. Prepare accounts and credentials

Have everything ready and the setup runs without interruption. You enter credentials only in the terminal of the setup
(hidden input). They are stored for the respective user on the machine (mode 600), never in a repository.

### Tracker: Linear + GitHub *or* Azure DevOps

You choose one tracker per machine.

**Linear + GitHub** – issues in Linear drive development; code and pull requests live on GitHub:

1. **A Linear member for the agent** (e.g. `agent@your-domain`). Sign in as that member and create a key under
   *Settings → Account → Security & access → Personal API keys*. Your own key works too – then the agent's comments
   appear under your name.
2. **A GitHub token for the agent, for the product repos** – ideally a separate GitHub account for the agent with
   access to those repos. *Fine-grained token* at <https://github.com/settings/personal-access-tokens/new>:
   - Repository access: the product repos
   - Permissions: **Contents**, **Pull requests**, **Commit statuses** = Read and write
3. **The owner of the product repos** (GitHub organization or account) – the setup asks for it.

**Azure DevOps** – boards and repos in ADO (the board is configured for the flow when you connect a project):

1. **Your ADO organization name** (from `https://dev.azure.com/<organization>`).
2. **A PAT of your own account** (admin) and **a PAT of a separate agent account** (Basic license), each with the scopes
   *Work Items*, *Code*, *Project and Team* (Read, write & manage) and *Build* (Read & execute).

### Telegram

The machine reports, asks questions and takes approvals via Telegram. In Telegram open **@BotFather** → `/newbot` →
choose a name → copy the **token**. The setup finds the chat ID itself: you send `/start` to the bot during setup.

### Claude and ChatGPT

Nothing to prepare except the subscriptions. The setup shows a link for each that you open in the browser and confirm
with the agent's account.

### Optional

| Credential | Purpose |
|---|---|
| GitHub token for **your fork** | only for *process learning* in your own fork: the machine proposes improvements to the rules as a pull request. Not asked during setup – add it later in the dashboard under **Settings → Credentials**. Updates never need a token, the repo is public |
| DigitalOcean API token | only if the script should create the droplet. Scopes: droplet, ssh_key, firewall, tag (read and write) |
| GitHub organization for the Dev Tunnel | if more people should use the dashboard in the browser (step 8) |
| Figma token | if agents should read screens from Figma (read only) |
| Google Cloud | if projects deploy e.g. to Cloud Run (`--extras gcloud`) |

## 3. Upstream or your own fork?

Every machine follows the **versions (tags `vX.Y.Z`) of one repository** and asks via Telegram whether to install each
new version.

- **Upstream** (`bee-pilot-io/agentic-dev-machine`, default): every new version is offered to you automatically. The
  simplest option.
- **Your own fork**: you decide which version your machines get and can adapt rules and code. Pass
  `--repo-url https://github.com/<you>/agentic-dev-machine.git` during setup and release versions yourself with
  `./einrichtung/version-freigeben.sh`. Process learning opens its pull requests in that repo. Protect `main` and the
  tags `v*` there (ruleset: pull request required, no force push; tags admins only).

## 4. Set up the machine

On your laptop:

```sh
git clone https://github.com/bee-pilot-io/agentic-dev-machine.git
cd agentic-dev-machine
./einrichtung/neue-maschine.sh            # options: --name agent-01 --typ do|ssh|lokal --repo-url URL --version vX.Y.Z
```

The script asks first:

| Question | Notes |
|---|---|
| Which machine? | **1** new DigitalOcean droplet · **2** existing machine via SSH (user with sudo) · **3** this computer |
| Name | lower case, no spaces, e.g. `agent-01`. Shown in Telegram messages and used as SSH alias |
| Tracker | **1** Azure DevOps · **2** Linear + GitHub |
| Update channel | `stabil` (releases only) or `vorab` (also `-rc` pre-releases) |
| Install the dashboard? | recommended: yes |
| Voice messages in Telegram? | local speech recognition, about 1 GB |
| Extras | `gcloud`, `tofu`, `postgres` – comma-separated or empty |

Then it runs in four parts. Each part can be repeated on the machine on its own.

| Part | What happens | Duration |
|---|---|---|
| **1 System** (root) | security updates, packages, Docker, firewall (inbound SSH only), swap, users *admin* (with sudo) and `agent` (without sudo), Node 24, Claude Code, Codex, Codex sandbox, system libraries for browser tests (Playwright/Chromium; skip with `--ohne-browser`) | 5–15 min |
| **2 Sign-ins** (admin, guided) | the credentials from section 2: tracker, GitHub, Claude, ChatGPT, Telegram, optionally Dev Tunnel. Anything that already works is skipped | 10 min |
| **3 Connect** | machine configuration (`~/.config/agent-host/rechner/`, with local git history), self-update every 5 minutes, services (dispatcher, Telegram bot, dashboard), installation of the version | 3 min |
| **4 Checklist** | checks everything and shows what is still missing | 1 min |

Repeatable on the machine (as admin):

```sh
rechner-einrichten anmelden                     # renew a credential: expired token, new bot, other subscription
rechner-einrichten verbinden --rechner <name>   # set up configuration, services and self-update again
rechner-einrichten pruefen                      # checklist
```

When it is done, Telegram says: "✅ <machine> is connected to you".

## 5. Open the dashboard

The dashboard (*Autonomic Agent Overview*) shows running agents, board, costs, decisions, rollout and settings. It only
listens on `127.0.0.1` of the machine.

- **Via SSH port forwarding** (always available):
  `ssh -L 8787:127.0.0.1:8787 <machine>` → <http://localhost:8787>
- **In the browser from anywhere** through a private Dev Tunnel (asked during setup; later:
  `~/claude-monitor/tunnel-einrichten.sh [--org <github-organization>]`). The script prints the address. After signing
  in to the tunnel, the page asks for an access token; the admin token is on the machine in
  `~/claude-monitor/chat-host/daten/web-token`.
- **In VS Code**: the "Autonomic Agent Overview" extension is installed automatically into every VS Code connected to the
  machine via Remote-SSH or Remote Tunnel.

Almost everything can be changed in the dashboard under **Settings**: capacity, models and costs, notifications,
credentials, machine rules. Every change is a commit in the machine configuration and can be undone under *History*.

## 6. Connect a project

A project is a repo plus a board (ADO) or a Linear team. Each project runs on exactly one machine.
In the dashboard under **Settings → Projects & repos → Connect project**, or on the machine:

```sh
# Linear + GitHub
projekt-einrichten --projekt <name> --linear-team <TEAM-KEY> --github-repo <owner/repo> [--ci scripts/ci.sh]

# Azure DevOps – existing or new project
projekt-einrichten --projekt <ADO-project> [--repo <repo>] [--ci scripts/ci.sh]
projekt-einrichten --projekt <new-name> --neu
```

The assistant is idempotent and sets up:

| | |
|---|---|
| **Tracker** | Linear: the flow's states (Ready for Agent, Planning, Planned, In Development, In Review, Pull Request) and labels (group "agentic"). ADO: process, columns, WIP limits, queries, branch policies |
| **Repo** | for an empty repo a skeleton: `CLAUDE.md`, `AGENTS.md`, `hosting.yaml`, `scripts/ci.sh`, rules submodule |
| **Configuration** | `projekte/<name>.yaml` in the machine configuration, **observe** mode |
| **Working copy** | `~agent/work/<project>/<repo>` |

Then:

1. **Project bot (optional):** a Telegram bot per project – @BotFather → `/newbot`, store the token in the dashboard under
   *Projects & repos → Store bot token*, then send `/start` to the bot. Without its own bot, the machine's bot reports.
2. **Fill in `CLAUDE.md` and `hosting.yaml`** (stack, commands, check script, deployment) – a good first story.
3. **Observe:** in observe mode the dispatcher only reports what it *would* do (👀 in Telegram).
4. **Go live:** dashboard → *Projects & repos* → mode **Live** (or `projekt-einrichten --projekt <name> --live`).

## 7. Your first story

Each ticket is worked on by **one agent session** from start to finish – like working with a coding assistant
yourself, only around the clock and in parallel. The session keeps its context across all steps.

| Column | What the session does |
|---|---|
| **Ready for Agent** | You release the ticket (clear acceptance criteria help most). |
| **Analyse** | Reads ticket, spec and repo and writes an **integration guide** into the ticket: where and how it fits, affected modules, interfaces, risks, test approach. **All open questions are asked here.** |
| **Planning** | Concrete plan: steps, files, tests and the **areas** it touches. |
| **In Development** | Implements, commits, runs focused checks; the host pushes and opens the pull request. |
| **In Review** | Fast PR check + independent review. Findings go **back to the same session**, which fixes them with full context. |
| **Done** | After the merge the session writes a **final report** into the ticket. |

**Questions:** whenever a session needs a decision (in any column), the ticket gets `needs-human` and the questions
(F1, F2 … with options and a recommendation) appear in the ticket, in Telegram and in the dashboard under **Needs you**.
The session **waits** without using a slot. Answer in the dashboard or as a ticket comment – the same session continues
exactly there. Without open questions the session goes on by itself after the analysis.

**Parallel lanes:** tickets whose areas overlap run one after another (the lane is held from the start of development
until the merge); all others run in parallel. The full test suite runs afterwards on `main`.

Tickets labelled **`Analyse`** are questions to answer, not code to write – the session answers them in the ticket.

## 8. More people: users & permissions

To let colleagues use the dashboard in the browser:

1. **Open the tunnel:** dashboard → *Settings → Users & permissions → Tunnel access* → enter the GitHub organization (the
   login from `github.com/<organization>`, not the display name). All members can then reach the sign-in page. If the
   organization restricts OAuth apps, an owner has to approve "Visual Studio Dev Tunnels" once.
2. **Add users:** same page → *Add user*. Per user:
   - **Tabs:** Agentic Flow, Telegram, Rollout, Local (each on its own)
   - **Settings:** on or off
   - **Projects:** individual ones or "all (including future ones)"
   - **Admin:** everything, including chat and user management
3. The **token** is shown once – pass it on securely. A new token or deleting a user takes effect immediately.

Chat and file view are admin-only (the chat is a shell on the machine). The server checks and filters every request; a
user gets no data of projects they may not see.

![Users & permissions](docs/images/dashboard-users.png)

## 9. Updates

- New versions appear as tag `vX.Y.Z`. Within 5 minutes every machine asks **in Telegram**: "install vX.Y.Z / later".
- After "install", the tests of the new version run on the machine first. Red → nothing is installed. Then a backup,
  installation of code, rules and dashboard; running jobs keep running. If the dispatcher does not continue working with
  the new code, the machine rolls back to the previous version automatically and reports it.
- "Later" asks again after 24 hours. On the machine: `aktualisieren --nur-pruefen` (status) or
  `aktualisieren --erzwingen [vX.Y.Z]` (immediately, also an older version).
- What changed is in the [CHANGELOG](CHANGELOG.md).

## 10. Troubleshooting

| Problem | Fix |
|---|---|
| A part of the setup is red | run that part again on the machine (`rechner-einrichten anmelden` etc.). Everything is repeatable |
| No `/start` message detected | send `/start` to the right bot, then `rechner-einrichten anmelden` |
| Telegram is silent | `rechner-einrichten pruefen`; services of the agent user: `sudo -u agent XDG_RUNTIME_DIR=/run/user/$(id -u agent) systemctl --user list-units 'agent-*'` (`agent-dispatcher`, `agent-bot@…`) |
| The agent does not work | project in observe mode? dispatcher paused (`/weiter`)? subscription at its limit (dashboard → Quotas)? |
| "🔧 The machine needs fixing" in Telegram | the ticket pilot found a cause on the machine (missing tool, library, repo or access) – more rounds would not help. Fix it as described, then tap "Fixed – try again" |
| Dashboard not reachable | `systemctl --user status claude-monitor claude-monitor-chat` (as admin); tunnel: `~/claude-monitor/tunnel-einrichten.sh` (expires after 30 days) |
| An update fails | read the Telegram message; `aktualisieren --nur-pruefen`; log: `journalctl --user -u agent-host-update` (as admin) |

More details: [`agent-host/wiki/`](agent-host/wiki/) (operations, Telegram, rule layers) and
[`agent-host/TRACKER.md`](agent-host/TRACKER.md) (how Linear and ADO are mapped).
