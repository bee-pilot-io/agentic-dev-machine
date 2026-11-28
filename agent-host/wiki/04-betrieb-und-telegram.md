# Operation and Telegram

## Commands (a project bot acts on its project, the host bot on all)

| Command | Effect |
|---|---|
| `/status` | running jobs, mode, quotas (Claude/ChatGPT, 5 h and weekly) |
| `/queue` | what comes next |
| `/fragen` | show open questions again |
| `/ausrollen` | latest version with **Preview** / **Deploy** buttons |
| `/verlauf AB#123` | history of a ticket |
| `/fehler` | recent operational errors and escalations |
| `/rueckschau` | process review now (otherwise Mondays 9 am) |
| `/pause`, `/weiter`, `/stopp` | pause/resume/cancel the project (project bot) or everything (host bot) |
| `/neu` | new conversation with the coordinator |

Free text or a **voice message** goes to the coordinator. **Reply** to a message so the context is clear.

## Buttons
- **Approve** new tickets (Ready for Agent) – by button only, never by the coordinator.
- **Escalation** (after 3 review rounds): *One more round* · *Accept, rest as follow-up ticket* · *I'll take a look*.
- **Blocked / time limit**: *Try again* / *Kick off again*.
- **Rollout**: *Preview* · *Deploy* · *Later*; store updates are separate.
- **Agent + review**: "Please approve" – only the reviewed state gets merged.

## Self-healing
Watchdog (hanging jobs), state check (stuck tickets), time limits, quota limits (notification + automatic resume). Incidents are recorded in `agent-host/wissen/vorfaelle.md`, individual events in the journal (`/fehler`).
