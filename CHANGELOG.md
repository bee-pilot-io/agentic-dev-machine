# Changelog

## 3.0.0 – 2026-11-29
- Flow v3: plan the order of all tickets to avoid merge conflicts
- Flow v3: one agent session per ticket

## 2.2.2 – 2026-11-28
- Unstick "In Review" with requested changes; full CI time limit is not a failure

## 2.2.1 – 2026-11-28
- No self-generated work, no duplicate reviews

## 2.2.0 – 2026-11-28
- 24/7 flow: questions up front, conflict-free lanes, batched learning

## 2.1.0 – 2026-11-28
- Steady flow: fast PR check, full CI after merges, scoped review

## 2.0.1 – 2026-11-28
- Machine problems stop the loop; setup installs browser libraries
- Updater: do not abort on a fresh machine without ~/claude-monitor (dashboard was never installed)
- Figma token check: accept tokens without 'Current user: Read' (HTTP 403), reject only invalid ones (401)
- Setup: no GitHub token prompt for a public machine repo

## 2.0.0 – 2026-11-28
- First public release under the MIT License
- Updates without a GitHub token (public repository); a token is only needed for process-learning pull requests
- Complete setup guide in English (SETUP.md), README with diagrams and screenshots
- Web access with users and permissions (tabs, projects and settings per user), Dev Tunnel for a GitHub organization
