# Set up a new machine

One command on your laptop, in a clone of `bee-pilot-io/agentic-dev-machine` (public):

```sh
./einrichtung/neue-maschine.sh
```

On request the script creates a droplet on DigitalOcean (or uses an existing machine via SSH, or this machine)
and then walks you through system, sign-ins, connecting and checklist. Takes about 20–30 minutes. Details in the
repo [README](../../README.md).

## Requirements

| | |
|---|---|
| Operating system | **Ubuntu 24.04 LTS** (or newer), x86_64 |
| Size | at least **8 vCPU / 16 GB RAM / 160 GB** (pnpm builds, Docker with PostgreSQL, 2 agents in parallel); DigitalOcean: `s-8vcpu-16gb` |
| Network | outbound internet; inbound **SSH only** – Telegram, ADO, GitHub, Claude and VS Code all connect outbound |
| Accounts | a dedicated tracker account for the agent (Linear member or ADO account, e.g. `agent@<your-domain>`), Claude and ChatGPT subscriptions, Telegram. Full guide: [`SETUP.md`](../../SETUP.md) in the repo |

> Note on subscriptions: if **the same** Claude/ChatGPT accounts sign in on two machines, both share the quota.

## Re-run individual parts (on the machine)

| Command | Use |
|---|---|
| `rechner-einrichten anmelden` | Renew sign-ins (expired token, new bot, changed subscription) |
| `rechner-einrichten verbinden --rechner <name>` | Set up configuration, services and self-update again |
| `rechner-einrichten pruefen` | Checklist |
| `aktualisieren --nur-pruefen` / `--erzwingen [vX.Y.Z]` | Show version status / install immediately |
