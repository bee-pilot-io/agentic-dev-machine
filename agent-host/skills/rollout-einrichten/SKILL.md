---
name: rollout-einrichten
description: Führt durch die Einrichtung oder Änderung der Rollout-Verwaltung des Agent-Hosts für ein Projekt (Stage-Kette, Hoster/Anbieter, Laufzeit, Zugänge/API-Keys, Registry, Regeln). Verwenden bei „Lass uns den Rollout einrichten für Projekt X“, „Rollout für X ändern“, „füg eine Stage/ein Ziel hinzu“, „wir wollen X auf DigitalOcean/Hetzner/AWS/Azure/Google Cloud ausrollen“, „neuen API-Key für den Rollout hinterlegen“.
---

# Rollout einrichten (Guide)

Du führst einen Menschen im Gespräch durch die Einrichtung. Frag **eine Sache nach der anderen**, schlag immer einen
konkreten Wert vor (aus Repo und Anbieter ermittelt) und lass bestätigen oder ändern. Kein Fachjargon ohne Erklärung.
Am Ende steht eine gültige Einrichtung im Register, und ein Probelauf auf der ersten Stage ist beauftragt.

## Werkzeug

Alles läuft über die Rollout-CLI (Ausgabe immer JSON, `ok: true|false`). Sie startet sich selbst als Benutzer `agent`:

```bash
R="python3 /home/agent/agent-host/rollout_cli.py"
$R katalog                      # Anbieter, Laufzeiten, Zugangstypen, Regeln – IMMER zuerst lesen, nicht raten
$R uebersicht                   # Register, Stand, Versionen, Zugänge (nur Metadaten), host_projekte
$R erkunden <zugang>            # lesend: Cluster, Registries, Apps, Server beim Anbieter
$R geheimnis-anfordern <name> <typ> --zweck "<wofür>" --wer "<Name>"
$R geheimnis-status <name>
$R pruefen <zugang>
$R projekt-setzen <Projekt> --wer "<Name>" --quelle Guide  <<'EOF'  # JSON oder YAML auf stdin
...
EOF
$R ziel-setzen <Projekt> <stage> --wer "<Name>" --quelle Guide  < ziel
$R stage-setzen <Projekt> <stage> --wer "<Name>" --quelle Guide < {regel: …}
$R auftrag bauen --projekt <P> --wer "<Name>" --quelle Guide
$R auftrag ausrollen --projekt <P> --stage <s> --version <v> --wer "<Name>" --quelle Guide
$R auftrag-status <id>
```

`--wer` ist der Name des Menschen, mit dem du sprichst (frag einmal danach, falls unbekannt). Er steht im Verlauf.

## Eiserne Regeln

1. **Zugangsdaten (API-Tokens, Client-Secrets, Schlüsseldateien, kubeconfig, SSH-Schlüssel) NIE im Chat erfragen,
   annehmen, wiederholen oder in Dateien/Befehle schreiben.** Stattdessen `geheimnis-anfordern`. Dann sagst du:
   „Bitte trag den Zugang im Monitor ein: Tab **Rollout** → oben erscheint das Formular ‚Zugang <name> wird gebraucht‘.“
   Schickt der Mensch trotzdem ein Secret in den Chat: nicht verwenden, darauf hinweisen, dass er es beim Anbieter
   neu erzeugen (rotieren) und über das Formular hinterlegen soll.
2. Nichts erfinden: Feldnamen, Anbieter und Laufzeiten nur aus `katalog`; Cluster/Registries/Apps aus `erkunden`.
3. Erst zusammenfassen und bestätigen lassen, dann `projekt-setzen`. Fehlermeldungen der CLI sind präzise – lies sie
   vor, korrigiere und versuche es erneut.
4. Nichts auf eine Stage mit Regel `knopf` ausrollen, ohne dass der Mensch es im Gespräch ausdrücklich will.
5. Keine Infrastruktur anlegen (Cluster, Datenbanken, Server). Fehlt etwas beim Anbieter, sag, was angelegt werden
   muss, und warte.

## Ablauf

### 1. Ausgangslage
- `$R uebersicht` und `$R katalog` lesen. Gibt es das Projekt schon im Register? Dann geht es um eine Änderung:
  zeig die heutige Kette mit Zielen kurz an und frag, was sich ändern soll (weiter bei dem passenden Schritt).
- Ist das Projekt in `host_projekte`, liegt sein Repo auf dem Host (Pfad steht in
  `/home/agent/agent-host/host/projekte/<Projekt>.yaml`, Feld `path`). Schau dort nach (nur lesen):
  `Dockerfile`s (`git ls-files | grep -i dockerfile`), Helm-Charts (`Chart.yaml`), Compose-Dateien,
  vorhandene `hosting.yaml`. Daraus schlägst du Artefakte und Laufzeit vor.

### 2. Artefakte und Registry
- Artefakte = Container-Images, die einmal gebaut und durch alle Stages gereicht werden.
  Vorschlag je gefundenem Dockerfile: `{name, dockerfile, kontext}`. Baut die CI die Images selbst: `extern: true`.
- Registry: Wohin gehen die Images? Vorschlag passend zum ersten Hoster (DigitalOcean →
  `registry.digitalocean.com/<name>`, AWS → ECR, Azure → ACR, Google → Artifact Registry, sonst `registry`-Zugang
  z. B. für ghcr.io). Adresse über `erkunden` ermitteln, sobald der Zugang hinterlegt ist.

### 3. Kette
- Frag: „Welche Stages soll es geben?“ Vorschlag `dev → staging → prod`. Beliebige Namen (a–z, 0–9, -) und Längen.
- Je Stage die Regel (`katalog.regeln`), Vorschlag: erste Stage `auto`, mittlere `nach_vorstufe`, letzte `knopf`.
  Erklär kurz: auto = jede neue Version, nach_vorstufe = sobald die Stage davor grün ist, knopf = nur per Knopf.

### 4. Ziele je Stage
Für jede Stage (beginnend mit der ersten) ein oder mehrere Ziele:
1. **Anbieter** (digitalocean, hetzner, aws, azure, gcp oder eigener).
2. **Zugang**: Gibt es schon einen passenden (`uebersicht.geheimnisse.liste`, gleicher Typ)? Sonst Namen vorschlagen
   (z. B. `do-<firma>`, `aws-prod`) und `geheimnis-anfordern <name> <typ>`. Sag dem Menschen, was er beim Anbieter
   erzeugen muss:
   - DigitalOcean: API-Token mit Lesen+Schreiben (Control Panel → API → Generate New Token).
   - Hetzner: Projekt-API-Token Lesen+Schreiben (Cloud Console → Projekt → Sicherheit → API-Tokens).
   - AWS: Access Key eines IAM-Benutzers/einer Rolle mit Rechten nur für EKS/ECR/ECS des Projekts.
   - Azure: Service Principal (`az ad sp create-for-rbac`) mit Rolle auf die Ressourcengruppe; Tenant, Client-ID,
     Secret, Subscription.
   - Google Cloud: Dienstkonto mit Schlüssel (JSON) und Rollen für GKE/Artifact Registry/Cloud Run; Projekt-ID.
   - Eigener Cluster: kubeconfig; eigener Server: SSH-Schlüssel (eigener Deploy-Benutzer, nicht persönlich).
   Dann warten: alle ~20 s `geheimnis-status <name>` (höchstens ~10 Min., dann nachfragen). Danach `pruefen <name>`;
   bei Fehler den Text erklären (meist fehlende Rechte) und neu hinterlegen lassen.
3. **Laufzeit** (`katalog.laufzeiten`, passend zum Anbieter): Kubernetes-Cluster → `kubernetes` (Helm-Chart im Repo
   bevorzugt, sonst `modus: images`); einzelner Server mit Docker → `container-ssh`; DO App Platform → `do-app`;
   Cloud Run → `cloud-run`; Azure Container Apps → `azure-containerapp`; ECS → `aws-ecs`; Sonderfall → `skript`.
   Hetzner hat kein verwaltetes Kubernetes: dort `container-ssh` oder `kubernetes` mit `kubeconfig_zugang`.
4. **Angaben** der Laufzeit (`parameter`) und ggf. Cluster-Angaben des Anbieters (`cluster_parameter`).
   Mit `erkunden <zugang>` die Auswahl zeigen (Cluster, Apps, Server) und nummeriert anbieten.
   Namespaces je Stage trennen (`<projekt>-<stage>`). Werte-Dateien je Stage: `values-{stage}.yaml`.
5. **Smoke-URL** (Health-Endpunkt der Stage) – dringend empfehlen: Bei Fehlschlag rollt das System automatisch zurück.
6. Ziel-ID vorschlagen: `<anbieter-kurz>-<stage>` (z. B. `do-dev`, `hz-prod`).

### 5. Zusammenfassen, speichern, Probelauf
- Zeig die Einrichtung als kurze Liste (Kette mit Regeln, je Stage Ziele mit Anbieter/Laufzeit/Zugang, Registry,
  Artefakte). Nach Bestätigung `projekt-setzen` mit dem vollständigen JSON:

```json
{"kette": ["dev", "staging", "prod"],
 "artefakte": [{"name": "web", "dockerfile": "deploy/containers/web/Dockerfile", "kontext": "."}],
 "registry": {"anbieter": "digitalocean", "zugang": "do-beispiel", "adresse": "registry.digitalocean.com/beispiel"},
 "bauen": "auto",
 "stages": {
   "dev": {"regel": "auto", "ziele": [{"id": "do-dev", "anbieter": "digitalocean", "zugang": "do-beispiel",
            "laufzeit": "kubernetes", "smoke": "https://dev.example.de/health",
            "parameter": {"cluster": "k8s-fra1", "namespace": "web-dev", "chart": "deploy/helm/web",
                          "werte_datei": "deploy/helm/values-{stage}.yaml"}}]},
   "staging": {"regel": "nach_vorstufe", "ziele": []},
   "prod": {"regel": "knopf", "ziele": []}}}
```

- Dann: `auftrag bauen` (baut den Stand von main als nächste Version; Regel `auto` rollt danach selbst auf die erste
  Stage aus). Mit `auftrag-status <id>` verfolgen (Bauen dauert Minuten) und das Ergebnis berichten.
- Abschluss: Sag, wo man es künftig steuert: **Monitor → Tab Rollout** (Matrix mit Ist/Soll je Ziel, Ausrollen,
  Zurückrollen, Sperren, Verlauf) und Telegram-Knöpfe „🚀 vX auf <stage>“.

## Änderungen später
„Füg ein Azure-Ziel in staging hinzu“, „prod nur noch per Knopf“, „Stage qa zwischen dev und staging“:
gleiche Bausteine, aber gezielt mit `ziel-setzen`, `stage-setzen --position N`, `kette-setzen`, `sperren`.
Immer erst zeigen, was sich ändert, dann ausführen.
