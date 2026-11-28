# 08 – Lokaler Betrieb (Agent-Host, Dispatcher, Handy-Leitstand)

Die Agenten laufen nicht in Azure Pipelines, sondern auf einem eigenen Rechner, dem **Agent-Host**. Ein Dispatcher steuert die Abfolge, ein Telegram-Bot ist der Leitstand für Menschen.

## Agent-Host

- Linux-Benutzer `agent` ohne Administratorrechte, eigene Arbeitskopien unter `~/work/<projekt>/<repo>`.
- Azure DevOps über das Agent-Konto des Rechners (`agent_konto` in `hosts/<rechner>/host.yaml` im Repo agent-host) und den Azure-DevOps-MCP-Server; Git-Zugang über einen Credential-Helper (PAT nie in URLs, Logs oder Kommentaren).
- Claude Code (Claude-Abo) und Codex CLI (ChatGPT-Abo), beide mit demselben MCP-Server.
- `Custom.Agent` am Work Item: `dev-agent/host-<lauf-id>` bzw. `review-agent/host-<lauf-id>`.

## Dispatcher

Ein deterministisches Programm **ohne LLM**, das als Dienst dauerhaft läuft.

1. Fragt alle 2 Minuten die Boards aller angeschlossenen Projekte ab.
2. Wählt die nächsten Jobs – projektübergreifend in der Reihenfolge aus [01-lebenszyklus.md](01-lebenszyklus.md) (CI/Review offener PRs → Nacharbeit → beantwortete Fragen → `expedite` → Agent Queue) – und startet sie, solange ein **Platz** frei ist (siehe unten).
3. Führt die Phasen als **getrennte Sessions** aus. CI und Review eines PRs starten gemeinsam, sobald sein Item auf `In Review` steht:

| Job | Werkzeug / Modell | Ende |
|---|---|---|
| Planung | Claude Opus, Prompt `prompts/dev-agent.md`, Modus `PLAN` | Plan im Work Item; bei Fragen `needs-human` |
| Umsetzung | Claude, Modell aus dem Modellplan ([07-modellwahl.md](07-modellwahl.md)), Modus `UMSETZUNG` | Branch gepusht, PR erstellt |
| CI | lokales Prüfskript des Repos (`CLAUDE.md` → „Alle Prüfungen“) | PR-Status `bee-agent/ci` = succeeded / failed |
| Review | Codex, Prompt `prompts/review-agent.md` | PR-Status `bee-agent/review` = succeeded / failed |
| Ketten-Analyse | Claude Sonnet (`high`), Prompt `kette.md` des Agent-Hosts, bei geänderten offenen Items ([01](01-lebenszyklus.md#ketten-analyse)) | Links, Rang, Schnittstellen-Kommentare |
| Ticket-Lotse | Claude Opus, Prompt `lotse.md` des Agent-Hosts, nur bei festhängenden Tickets ([06](06-eskalation.md#ticket-lotse-vor-dem-menschen)) | Entscheidung fortsetzen / akzeptieren / neu planen / Mensch |
| Ausrollen | Befehl aus `hosting.yaml`, nur nach Freigabe per Telegram ([09-ausrollen.md](09-ausrollen.md)) | Ergebnis und Smoke-Test aufs Handy |

4. **Plätze (parallel):** Jobs laufen gleichzeitig, jeder in einer **eigenen Arbeitskopie** (git worktree), die nach dem Job wieder entfernt wird. Standard (in der Dispatcher-Konfiguration änderbar):

   | Platz | Anzahl | Jobs |
   |---|---|---|
   | Claude | 2 | Planung, Umsetzung, Nacharbeit – höchstens **2 Umsetzungen/Nacharbeiten je Repo** |
   | Codex | 1 | Review |
   | CI | 2 | lokale CI; ohne Härtetests trägt der Rechner zwei Läufe |

   Ein Item ist nie in zwei Jobs gleichzeitig. **Jeder Job ist ein eigener Prozess:** Lädt der Dispatcher neuen Code oder startet er neu, laufen Jobs weiter und werden danach wieder übernommen. Ein Update bremst den Flow dadurch nicht. **Ausrollen ist exklusiv:** Liegt ein Ausroll-Auftrag vor, startet kein neuer Job, bis alle laufenden fertig sind und das Ausrollen beendet ist.
4a. **Abo-Limits:** Meldet Claude oder Codex ein erreichtes Limit, schickt der Dispatcher **sofort eine Telegram-Nachricht** (mit der Freigabezeit, wenn der Anbieter sie nennt), startet keine Jobs dieses Anbieters mehr und prüft ab der Freigabezeit mit einer kleinen Testanfrage (danach alle 15 Min.), ob es wieder geht. Sobald es geht, **meldet er das per Telegram und macht automatisch weiter**. Der unterbrochene Job zählt nicht als Fehlversuch und wird neu gestartet. Der andere Anbieter arbeitet währenddessen weiter.
5. **Zeitlimits:** Planung 30 Min., Umsetzung 120 Min., CI 45 Min., Review 45 Min. Der Auftrag an den Dev-Agenten nennt die Uhrzeit des Endes (Zeitbudget, [03](03-dev-agent.md)). **Zeitlimit oder Hänger in Umsetzung/Nacharbeit:** Der Dispatcher committet geänderte versionierte Dateien als „Zwischenstand“, pusht den Feature-Branch und setzt sofort auf diesem Branch fort (höchstens 2 Fortsetzungen, `max_fortsetzungen`). Erst danach oder ohne sicherbaren Stand: Tag `blocked` mit Begründung; weiter mit der [Blocker-Prüfung](#blocker-prüfung). Ein Zeitlimit mit vorhandenem Feature-Branch nimmt die Blocker-Prüfung sofort wieder auf.
6. Protokolle je Lauf unter `~/logs/<datum>/<projekt>-AB<id>-<phase>.log`.

## Wächter, Zustandsprüfung, Zeitgrenzen, Rückschau

- **Wächter:** Schreibt ein laufender Job länger als 25 Min. (Claude) bzw. 15 Min. (CI, Codex) nichts mehr ins Protokoll, bricht der Dispatcher ihn ab und wiederholt ihn einmal. Hängt er erneut: Tag `blocked`, weiter mit der [Blocker-Prüfung](#blocker-prüfung). Git-Netzbefehle brechen bei < 1 KB/s über 60 s ab.
- **Zustandsprüfung (bei jeder Abfrage):** bekannte festgefahrene Zustände werden repariert und im Work Item vermerkt:
  - `In Review`, aber der verknüpfte PR ist gemerged → `Closed` (**Ausnahme zu 01**: nur, wenn der PR nachweislich gemerged ist und die automatische Überführung ausblieb),
  - `In Review` ohne PR → `Active`,
  - Teil einer bestätigten Aufteilung (Tag `aus-aufteilung`) in `New` → `Ready for Agent`,
  - Review des aktuellen Stands nicht bestanden, aber keine Nacharbeit angestoßen → `Active` + `changes-requested`, solange das Item weder auf den Ticket-Lotsen noch auf einen Menschen wartet,
  - `blocked` → siehe Blocker-Prüfung.
- **Blocker-Prüfung (bei jeder Abfrage):** Jedes blockierte Item des Hosts wird geprüft und, wo eindeutig, ohne Menschen fortgesetzt:
  - **Vorgänger offen:** still warten (keine Meldung, keine Zeitgrenze). Sobald alle Predecessor-Links `Closed` sind: `blocked` entfernen, Kommentar „Agent-Host (Blocker-Prüfung)“, das Item läuft weiter. Zählt nicht als Fehlversuch.
  - **Sonstige Blocker:** automatisch erneut aufnehmen nach 1, 2, 4, 8 und 24 h (`blocker_pruefung_h`). Höchstens 3 Versuche bei vom Agenten gemeldeten Hindernissen, 2 bei Absturz/Zeitlimit/Wächter, 1 bei „Phase ohne Fortschritt“ (`blocker_max_versuche`). Fortschritt (`PLANNED`, `HANDED_OVER`) setzt den Zähler zurück.
  - **Erst danach** eine Telegram-Meldung „Blockiert – braucht dich“ (einmal) mit „Erneut versuchen“ (setzt die Versuche zurück) und „Ich schaue selbst“.
  - Mit `/stopp` angehaltene Items setzt nur der Mensch fort.
- **Zeitgrenzen:** steht ein Ticket ohne laufenden Job länger als 2 h in `Planning`, 6 h in `Active` oder 4 h in `In Review`, stößt der Dispatcher es zuerst **selbst** neu an (Versuchszähler zurück, höchstens 2-mal je Status, im Abstand der Grenze). Erst danach kommt eine Meldung mit „Neu anstoßen“ / „Ich schaue selbst“. Items, die auf einen Vorgänger oder auf einen überschneidenden Bereich warten, lösen keine Zeitgrenze aus.
- **Herzschlag:** Die Hauptschleife des Dispatchers schreibt bei jeder Runde ein Lebenszeichen. Ist es älter als 20 Min. (beim Ausrollen 150 Min.), startet der Host-Bot den Dispatcher neu und meldet das. Laufende Jobs bleiben dabei erhalten.
- **Eskalationen** halten nur das betroffene Ticket an; die Meldung enthält alle Infos (Grund, offene Befunde, Runden) und Knöpfe zum Weitermachen.
- **Prozess-Lernen (laufend):** Der Dispatcher erkennt Prozessfehler aus dem Journal, Codex baut eine Korrektur, der Mensch entscheidet per Knopf ([11-wissen-und-lernen.md](11-wissen-und-lernen.md#prozess-lernen-der-flow-lernt-über-sich-selbst)).
- **Prozess-Rückschau (montags, `/rueckschau`):** Codex wertet Journal, Vorfälle und Kennzahlen nur lesend aus und schlägt Verbesserungen vor. Der Agent hat **keinen** Schreibzugriff auf den Code des Agent-Hosts; Änderungen daran nur per PR durch Menschen.

## Merge-Absicherung ohne Pipelines

Branch Policies auf `main` jedes Produkt-Repos:

| Policy | Einstellung |
|---|---|
| Status check `bee-agent/ci` | **Required** |
| Status check `bee-agent/review` | **Required** |
| Check for linked work items | Required |
| Check for comment resolution | Required |
| Limit merge types | nur Squash |
| Minimum number of reviewers | aus (keine menschliche Pflicht-Freigabe) |

Ein neuer Push auf den Quellbranch setzt beide Status auf `pending`; erst ein erneuter grüner Lauf gibt den Merge frei. Auto-Complete bleibt aktiv und merged, sobald beide Status grün sind.

## Handy-Leitstand (Telegram)

Ein Bot, der nur mit den freigeschalteten Chat-IDs spricht.

**Meldungen vom Host**
- Neue Fragen (`needs-human`): eine Nachricht je Item mit Titel, Link und den Fragen F1, F2, … samt Antwortvorschlägen.
- PR erstellt, Review bestanden oder nicht, Merge, `blocked` nach erschöpften Neuversuchen, Limit erreicht oder wieder frei.
- Täglich 07:00 Uhr eine Zusammenfassung: erledigt, in Arbeit, wartet auf dich.
- **UI-Screenshots** ([03-dev-agent.md](03-dev-agent.md), 6a): je Job **ein** Album mit höchstens 4 Bildern (die wichtigsten zuerst), weitere nur als Anhang im Work Item; keine Wiederholungen. Bei Fragen erscheint das Album als Antwort unter der Fragen-Nachricht.
- **Kontingente** der Abos in `/status`; Warnung bei 80 % und 95 %.

**Antworten und Befehle**
- **Fragen-Nachricht:** kurz, ohne Pfade und Code ([06-eskalation.md](06-eskalation.md#fragen-und-meldungen-ans-handy)). Je Frage eine Knopfzeile mit den Optionen (`F1: A ⭐`, `F1: B` …), dazu **„Alle Empfehlungen“**. Sind alle Fragen per Knopf beantwortet, schreibt der Bot die Antworten gesammelt ins Work Item (`Antwort von <Name> via Telegram`, je Frage Option und Kurzname) und entfernt `needs-human`. Freie Antwort per Reply (`F1: …`).
- **Koordinator:** antwortet ebenso kurz; soll der Mensch wählen, kommen die Optionen als Knöpfe.
- `/status` – was läuft gerade (Projekt, Item, Phase, Modell, seit wann)
- `/queue` – die nächsten Items je Projekt
- `/fragen` – alle offenen Fragen erneut anzeigen
- `/pause` – keine neuen Jobs mehr starten (laufender Job endet regulär); `/stopp` – laufenden Job sofort abbrechen, Item bekommt `blocked`
- `/weiter` – Betrieb fortsetzen

Der Bot ist ein Zusatzkanal. **Maßgeblich bleibt das Work Item**: Antworten direkt in ADO funktionieren unverändert.

Datenschutz: Über Telegram gehen nur Titel, Fragen, Antworten und Statusmeldungen, nie Code, Diffs oder Secrets.
