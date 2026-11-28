# 09 – Versionen und Ausrollen

Ausgerollt wird **nur nach ausdrücklicher Freigabe durch einen Menschen**. Die Agenten bereiten alles vor: Sie erkennen ausrollfähige Änderungen, vergeben die Versionsnummer, stellen die Änderungen zusammen und fragen per Telegram an.

## Wo steht, wie ausgerollt wird: `hosting.yaml`

Jedes Produkt-Repo hat im Wurzelverzeichnis eine `hosting.yaml`. Sie ist die einzige Quelle dafür, **wo** das Produkt läuft und **wie** es ausgerollt wird. Agenten raten nie; fehlt eine Angabe, wird nicht ausgerollt.

```yaml
# Beispiel (beispiel.de)
version: 1
produkt: beispiel.de
versionierung:
  start: 1.0.0                 # erste Version, wenn es noch kein Tag gibt
umgebungen:
  prod:
    anbieter: gcp              # gcp | … (weitere Anbieter folgen demselben Schema)
    gcp:
      gcloud_konfiguration: default
      projekt: mein-gcp-projekt
      region: europe-west1
    laeuft:                    # Überblick für Menschen und Agenten
      - Cloud Run meine-app
    ausrollen:
      befehl: scripts/ausrollen.sh       # einziger erlaubter Weg; bekommt VERSION und GIT_SHA als Umgebungsvariablen
      vorschau: scripts/ausrollen.sh --plan   # nur lesend: zeigt, was passieren würde
      smoke: https://app.example.de/api/health
      zeitlimit_min: 30
  test:                        # optional: zeitweise Testumgebung vor dem Ausrollen (siehe unten)
    anbieter: gcp
    gcp:
      gcloud_konfiguration: default
      projekt: mein-gcp-projekt
      region: europe-west1
    laufzeit_std: 4            # danach baut der Host sie selbst ab (Standard 4)
    url: https://test.example.de   # optional; sonst letzte Zeile „URL: https://…“ der Startausgabe
    starten:
      befehl: scripts/testumgebung.sh start   # bekommt VERSION, GIT_SHA, UMGEBUNG=test
      zeitlimit_min: 30
    beenden:
      befehl: scripts/testumgebung.sh stop    # idempotent: räumt auch halb Gestartetes ab
stores:                        # optional: Apps in Stores
  android:
    ausloeser: [apps/android/**] # Änderungen hier verlangen ein Store-Update
    befehl: pnpm store:android --spur internal
    host: linux                # linux = auf dem Agent-Host möglich
  ios:
    ausloeser: [apps/ios/**]
    befehl: pnpm store:ios
    host: macos                # nur am Mac; der Agent-Host erinnert daran
  metadaten:
    ausloeser: [apps/store/fastlane/**]
    hinweis: Store-Texte/Screenshots geändert – Upload ohne neue App-Version möglich
```

## Versionsnummern

- **SemVer** `MAJOR.MINOR.PATCH`. Bei der Ausroll-Anfrage wird die Version nur **vorgesehen** (Commit und Änderungsliste werden gemerkt). Das Git-Tag `v<Version>` (annotiert, mit Änderungsliste und Ausroll-Zeitpunkt) setzt der Dispatcher **erst nach erfolgreichem Ausrollen** – auf genau den ausgerollten Commit. Jedes Tag steht damit für eine Version, die live war; nicht ausgerollte Anfragen verbrauchen keine Nummer.
- Der Dispatcher vergibt die nächste Version aus den seit dem letzten Tag gemergten Items:
  - mindestens eine **User Story** → **MINOR** (`1.3.0` → `1.4.0`)
  - nur **Bugs** → **PATCH** (`1.3.0` → `1.3.1`)
  - **MAJOR** nur auf Anweisung eines Menschen (z. B. per Telegram „als 2.0.0“)
- Die Produktversion ist unabhängig von der Store-Version der App-Hüllen (`appVersion`), die nur bei Store-Updates steigt.

## Ablauf

1. **Review erkennt Ausrollfähigkeit.** Der Review-Agent gibt in `review-result.json` zusätzlich an, ob der PR ein ausrollfähiges Artefakt ergibt (`ausrollfaehig`), ob die Store-Apps betroffen sind (`store`) und eine Zeile für die Änderungsliste (`aenderung`). Nicht ausrollfähig sind z. B. reine Doku-, Test- oder Werkzeugänderungen ohne Wirkung auf das laufende Produkt.
2. **Nach dem Merge** sieht der Dispatcher die nächste Version vor und schickt per Telegram eine **Ausroll-Anfrage** (jederzeit erneut abrufbar mit `/ausrollen`):
   - Produkt, neue und laufende Version
   - **Änderungen** seit der laufenden Version (je Item eine Zeile mit AB#-Link)
   - **Store-Apps**: betroffen oder nicht, je Store (aus `stores.*.ausloeser` und der Review-Angabe)
   - Knöpfe: **Ausrollen** · **Vorschau** · **Später**
3. Kommen vor der Freigabe weitere Merges hinzu, ersetzt eine neue Anfrage die alte. Freigegeben wird immer ein konkreter Commit.
4. **Ausrollen** nach Freigabe: Der Dispatcher führt `ausrollen.befehl` für genau diesen Tag aus, als einzigen Job auf dem Host. Ergebnis und Smoke-Test kommen aufs Handy. Bei Fehler rollt das Skript selbst zurück (Verantwortung des Repos); der Dispatcher meldet und setzt nichts erneut an.
5. **Store-Update** nur, wenn betroffen, und **getrennt** freigegeben (eigener Knopf). `host: linux` führt der Agent-Host aus, `host: macos` wird als Erinnerung gemeldet. Store-Prüfungen dauern Stunden bis Tage; die Freigabe in den Stores (z. B. von `internal` nach `production`) bleibt beim Menschen.

## Testumgebung (zeitweise, vor dem Ausrollen)

Hat die `hosting.yaml` eine Umgebung `test` mit `starten.befehl`, zeigt die Ausroll-Anfrage zusätzlich **🧪 Testumgebung starten**.

- Der Host startet genau den angefragten Commit mit `starten.befehl`. Er meldet die Adresse und läuft `laufzeit_std` Stunden.
- 15 Minuten vor Ablauf kommt eine Erinnerung mit **⏱ Verlängern**. Danach ruft der Host selbst `beenden.befehl` auf. **🛑 Beenden** geht jederzeit.
- Scheitert der Start, ruft der Host sofort `beenden.befehl` auf. Das Skript muss deshalb auch halb Gestartetes abräumen.
- Die Testumgebung nutzt **nie die Produktionsdaten oder -datenbank**. Sie hat eigene Daten, z. B. Testdaten aus einem Seed, und keine Migration läuft gegen Produktion. Kosten fallen nur während der Laufzeit an.
- Ausrollen auf Produktion bleibt davon getrennt und braucht weiter die eigene Freigabe.

**Variante `anbieter: lokal` (statische Seiten):** Der Host baut die Version mit `starten.befehl` und liefert `starten.verzeichnis` selbst aus. Das Verzeichnis ist die Build-Ausgabe, relativ zum Repo. Die Seite läuft auf dem Vorschau-Port der Maschine (`host.yaml`: `vorschau.port`, `vorschau.url`), den der private Tunnel weiterleitet. Ein Beenden-Befehl ist nicht nötig. Pro Maschine läuft eine lokale Vorschau, eine neue löst die vorige ab.

```yaml
  test:
    anbieter: lokal
    laufzeit_std: 4
    starten:
      befehl: npm run build
      verzeichnis: dist/apps/website
```

## Lokaler Start (Dashboard → Lokal)

Mit einem Abschnitt `lokal:` in der `hosting.yaml` lässt sich das Projekt auf dem Agent-Host starten. Das ist zum Ausprobieren und Fehlersuchen gedacht, nicht zum Ausrollen. Das Repo bestimmt den Start. Ob direkt (`npm start`) oder per Docker (`docker compose up`), steht allein im Befehl.

```yaml
lokal:
  befehl: scripts/start-local.sh --tunnel {url:4200}   # {url:PORT} = Adresse des Ports über den Tunnel des Hosts
  env_datei: .env.local          # schreibt der Host vor jedem Start aus den hinterlegten Variablen (git-ignoriert!)
  env_vorlage: .env.example      # Namen und Kommentare der Variablen fürs Dashboard
  ports: [4200, 4201, 3300, 3337]
  oeffnen: 4200
  stopp_befehl: docker stop beepilot-rabbit   # optional, nach dem Beenden des Prozesses
  vorbereitung: npm ci           # optional; sonst npm ci/pnpm install, nur bei geändertem Lockfile
```

- Der Host startet in einer eigenen, dauerhaften Arbeitskopie auf dem gewählten Stand (Standard `main`), nie in der Arbeitskopie der Agenten.
- Variablen trägt der Mensch im Dashboard ein. Sie liegen nur beim Agenten mit Rechten 600 und werden nie wieder angezeigt. Mehrzeiliges wie Schlüsseldateien kommt als Datei, die Variable bekommt dann deren Pfad.
- Die Ausgabe erscheint live im Dashboard (Konsole). Stopp beendet die ganze Prozessgruppe.
- Eine `hosting.yaml` nur mit `lokal:` und ohne `umgebungen.prod` löst keine Ausroll-Anfragen aus.

## Linear-Projekte

Commits heißen `TEAM-123: …`. Der Host erkennt darin die Tickets wie `AB#123`. Ein Feature oder eine User Story ergibt MINOR, nur Bugs ergeben PATCH. Nach erfolgreichem Ausrollen bekommt jedes enthaltene Ticket den Kommentar „Live in vX.Y.Z“. Commits mit „Erkenntnisse der Agenten aktualisieren“ lösen keine Ausroll-Anfrage aus.

## Grenzen

- Kein Ausrollen ohne Freigabe, kein Ausrollen außerhalb von `ausrollen.befehl`, keine Infrastrukturänderungen (`tofu apply` mit neuen Ressourcen) ohne gesonderte Freigabe des Menschen.
- Mehrkosten (neue kostenpflichtige Ressourcen, größere Instanzen) werden in der Anfrage ausdrücklich genannt.
- Die Agenten nutzen für Cloud-Zugriffe ihre eigene Identität (Dienstkonto), nie die Konten von Menschen.
