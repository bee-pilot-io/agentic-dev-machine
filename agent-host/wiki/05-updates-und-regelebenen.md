# Updates and rule levels

## Three rule levels ([rule 10](../../regelwerk/flow/10-regelebenen.md))
| Level | Location | Applies to |
|---|---|---|
| Central | `regelwerk/` in the repo `bee-pilot-io/agentic-dev-machine` | all machines and projects |
| Machine | `~/.config/agent-host/rechner/regeln/` on the machine (same paths; replaces or extends) | all projects on the machine |
| Project | product repo (`CLAUDE.md`, `hosting.yaml`, learnings) | that project |

`flow/00-grundsaetze.md` is protected (only `flow/00-grundsaetze.ergaenzung.md` can extend it). Every plan and every review states the effective rules version (`.agent-rules/STAND.md`).

## Distribution
- Changes to code and rules: pull request to `main` in the repo `bee-pilot-io/agentic-dev-machine` (tests as status check).
- Release a new version: `./einrichtung/version-freigeben.sh [patch|minor|major]` (tag `vX.Y.Z`; pre-releases
  `vX.Y.Z-rc.N` only reach machines in the `vorab` channel, e.g. to try them out before releasing to everyone).
- Every machine checks every 5 min and asks via Telegram whether to install the new version. Tests run before
  installation and a health check afterwards; if it fails, the machine rolls back to the previous version.
- The dispatcher loads new code by itself, running jobs continue; bots restart.
- The **agent** has no access to the repo – it cannot change the rules that govern it. Machines can only
  open pull requests (process learning); only humans merge and release.
