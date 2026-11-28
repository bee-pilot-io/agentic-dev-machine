# 06 – Fragen, Blocker und menschliches Eingreifen

## Zeitpunkt von Fragen

| Phase | Fragen erlaubt? | Kanal |
|---|---|---|
| Spec-Phase | **Ja, alle.** Ziel: danach keine mehr | Abschnitt „Offene Fragen“ in der Spec |
| Planning | **Ja, gesammelt in einem Kommentar** | Work-Item-Kommentar + Tag `needs-human` |
| Umsetzung (In Development) | **Nein** – nur harte Stopps | siehe unten |
| Review | Nein | Befunde statt Fragen |

## Wie ein Mensch Fragen beantwortet
**Am Handy:** In der Fragen-Nachricht je Frage den Knopf der gewünschten Option tippen (`F1: A ⭐` …) oder „Alle Empfehlungen“; freie Antworten per Reply (`F1: …`). Der Bot schreibt den Kommentar und entfernt `needs-human` ([08-lokaler-betrieb.md](08-lokaler-betrieb.md#handy-leitstand-telegram)).

**In Azure DevOps:**
1. Query `05 Needs Human - Blocked` oder Swimlane *Needs Human* öffnen.
2. Im Work Item auf den Fragen-Kommentar antworten – je Frage die Nummer und die Antwort (`F1: …`, `F2: …`).
3. Betrifft die Antwort die Spec: Spec im Repo `agentic-flow` anpassen (gern mit Claude Desktop).
4. Tag `needs-human` entfernen. Der Dev-Agent nimmt das Item beim nächsten Lauf wieder auf.

## Harte Stopps während der Umsetzung
Der Dev-Agent bricht die Umsetzung **nur** ab, wenn eine konservative Annahme nicht vertretbar ist:
- Die Umsetzung würde Daten unwiderruflich löschen oder migrieren, ohne dass die Spec das regelt.
- Eine öffentliche API / ein Vertrag mit externen Systemen müsste inkompatibel geändert werden.
- Ein Security- oder Datenschutzthema ist nicht durch Spec oder Checkliste geklärt.
- Fehlende Zugänge, Secrets oder Infrastruktur.
- Die Spec widerspricht sich oder dem bestehenden Code so, dass jede Lösung eine fachliche Entscheidung wäre.

Dann: bisherigen Stand als Draft-PR sichern, Kommentar mit Grund nach [`templates/fragen.md`](../templates/fragen.md), Tag `blocked` (bei externem Hindernis) oder `needs-human` (bei Entscheidungsbedarf), State bleibt `Active`. Lauf beenden.

## Fragen und Meldungen ans Handy
Alles, was ein Mensch in Telegram liest, ist **kurz und knackig, enthält aber alles, was er zum Entscheiden zwingend braucht**: worum es geht, warum es wichtig ist, was jede Option zur Folge hat.
- **Keine Dateipfade, kein Code, keine Befehle, keine Commit-Hashes, keine Logauszüge.** Dinge fachlich benennen. Technische Details gehören in ADO (Zeile „Details (nur ADO)“ der [Fragen-Vorlage](../templates/fragen.md)).
- **Jede Entscheidung mit 2–4 Optionen**, jede mit Kurzname und Folge, Empfehlung markiert. Der Leitstand zeigt jede Option als Knopf. Keine offenen Fragen ohne Optionen.
- Der Dispatcher filtert Pfade und Code zusätzlich heraus und kürzt. Das ist nur ein Sicherheitsnetz und kein Ersatz für eine handytaugliche Formulierung.

## Ticket-Lotse vor dem Menschen

Hängt ein Ticket fest, ruft der Dispatcher zuerst den **Ticket-Lotsen** (Claude), nicht den Menschen. Anlässe:
- zweite Review-Runde nicht bestanden oder Eskalation durch den Review-Agenten,
- CI dreimal rot,
- automatische Blocker-Neuversuche erschöpft (Absturz, Zeitlimit, Hänger, vom Agenten gemeldetes Hindernis).

Der Lotse liest das Ticket als Ganzes (Kriterien, Plan, Befunde, CI-Protokoll, Verlauf), findet die Ursache und trifft
**eine** Entscheidung. Er ändert selbst nichts; der Dispatcher führt aus:

| Entscheidung | Wirkung |
|---|---|
| `fortsetzen` | Eine weitere Runde mit verbindlicher, konkreter Anleitung für den Dev-Agenten |
| `akzeptieren` | PR übernehmen, offene Hinweise als Folge-Ticket (`New`). **Gesperrt**, sobald ein Befund Security, Datenverlust, deutsche Code-Namen oder ein nicht erfülltes Akzeptanzkriterium betrifft |
| `neu_planen` | Zurück auf `Ready for Agent` mit dem, was der neue Plan anders machen muss |
| `mensch` | Kurze Frage mit Optionen per Telegram (wie bisher die Eskalation) |

Höchstens **zwei** Einsätze je Ticket (`lotse_max`); danach entscheidet der Mensch. Während der Lotse prüft, trägt das Item
den Tag `lotse` und ruht. Jede Entscheidung steht als Kommentar „🧭 Ticket-Lotse“ im Work Item, im Journal und im Monitor.

## Warten ist kein Blocker
- **Offener Vorgänger:** Der Agent plant fertig, setzt `Active` und endet mit `PLANNED`. Der Dispatcher hält die Umsetzung an, bis alle Predecessor-Links `Closed` sind, und startet sie dann selbst. Kein `needs-human`, kein `blocked`, keine Frage „Soll ich warten?“.
- **`blocked` prüft der Dispatcher regelmäßig selbst** (Blocker-Prüfung, [08-lokaler-betrieb.md](08-lokaler-betrieb.md#blocker-prüfung)): Wartet ein blockiertes Item auf Vorgänger, wird es fortgesetzt, sobald diese `Closed` sind. Andere Blocker werden mit wachsendem Abstand automatisch erneut aufgenommen; der Agent prüft dann, ob das Hindernis noch besteht.
- **Der Mensch wird nur gerufen,** wenn eine fachliche Entscheidung ansteht (`needs-human`) oder die automatischen Neuversuche erschöpft sind. Mit `/stopp` angehaltene Items setzt nur der Mensch fort.

## Durchfluss-Wächter
Der Dispatcher prüft alle 5 Minuten den Durchfluss und erledigt Eindeutiges selbst (Grundsatz 12):
- **main rot:** Scheitern zwei PRs binnen 3 Stunden am selben Test, liegt der Fehler auf `main`. Die PRs gehen nicht in die Nacharbeit. Es entsteht ein Bug mit `expedite`, und die CI der PRs läuft nach jeder Änderung auf `main` neu.
- **Stau vor dem Merge:** Sind CI und Review grün, schließt der Wächter die erledigten Agenten-Threads und setzt Auto-Complete. Fehlt die Freigabe eines Menschen, kommt sie per Telegram-Knopf „Freigeben“.
- **`needs-human` abräumen:** Liegt nach der Frage eine Antwort eines Menschen vor (in ADO oder per Telegram) oder sind die in der Frage genannten PRs gemergt, entfernt der Wächter den Tag.
- **Vertrags-PRs im Regelwerk:** PRs des Agenten, die nur `specs/api/` ändern, mergt der Wächter ohne Freigabe. Der Mensch bekommt eine kurze Info. Andere Spec-Änderungen bleiben beim Menschen.
- **Hänger:** Nach zwei automatischen Anstößen geht ein festhängendes Ticket zuerst an den Ticket-Lotsen, erst danach an den Menschen.
- **Kennzahlen:** Done, CI-Dauer und Wartezeit je Stunde. Eine Meldung gibt es nur bei Auffälligkeit (2 Stunden ohne Done, CI-Schlange über 30 Minuten).

Alles andere ist **kein** Grund zu fragen: Benennungen, Code-Struktur, Bibliothekswahl innerhalb der Vorgaben, Testaufbau. Das entscheidet der Agent und dokumentiert es.

## Eingriff durch Menschen jederzeit möglich
- Item stoppen: Tag `needs-human` setzen – Agenten fassen es nicht mehr an.
- Item zurückholen: State auf `New` setzen.
- Agenten global pausieren: `/pause` im Telegram-Leitstand (oder `/stopp` für sofortigen Abbruch); auf dem Host: Dienst `agent-dispatcher` stoppen.
