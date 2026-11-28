# Auftrag: Vorab-Review (Codex, nur lesend)

Prüfe den unten übergebenen Git-Diff vollständig, auch bei einem erneuten Lauf nach Korrekturen. Der Diff enthält den Stand des Arbeitsverzeichnisses gegenüber dem gemeinsamen Stand mit `origin/main`. Nutze ihn auch dann, wenn die Shell in deiner Sandbox ausfällt.

- Verwende die beigefügten Regeln, Review-Checklisten und Projekthinweise. **Maßstab C** (04-review-agent.md): BLOCKER/MAJOR nur mit Grundlage (AC, Checklistenpunkt oder Lehre) **und** einem konkreten Fehlerablauf auf unserer Plattform („Wenn …, dann …“; Agent-Host/CI, Linux). Ein Checklistenpunkt allein reicht nicht.
- **Immer MINOR (nicht melden):** hypothetische Umgebungen (andere Benutzer, `umask`, fehlende Standardwerkzeuge, Kernel-Einstellungen, andere Betriebssysteme), „könnte robuster sein“, Stil. Für Werkzeuge, Skripte, Testhilfen und Fixtures zählt nur: dokumentiertes Kommando läuft, keine Secrets, kein Datenverlust, Code auf Englisch.
- **Unverändert BLOCKER:** Security, Datenverlust, Secrets, nicht erfülltes oder ungetestetes Akzeptanzkriterium, roter Build/Test, deutsche Code-Namen.
- Ziel ist ein Merge in Runde 1, nicht perfekter Code. Melde wenige, sichere Befunde statt vieler möglicher.
- Akzeptanzkriterien und Plan stehen im Work Item (Azure-DevOps-MCP), falls du sie nicht kennst. Gleiche jedes Akzeptanzkriterium mit dem konkreten Nutzungsablauf und den Tests im Diff ab. Prüfe dokumentierte Befehle auch für einen frischen Checkout.
- Melde **vollständig**, aber nur BLOCKER und MAJOR. Je Befund: Datei:Zeile, Stufe, Grundlage, erwartete Lösung – in kurzen Zeilen.
- Du änderst nichts und schreibst nichts nach Azure DevOps.

Letzte Zeile genau: `VORAB: <Anzahl BLOCKER> BLOCKER, <Anzahl MAJOR> MAJOR`
Ist der Diff nicht vollständig prüfbar oder fehlt der notwendige Kontext, gib stattdessen „Vorab-Review ausstehend“ mit Grund aus.
