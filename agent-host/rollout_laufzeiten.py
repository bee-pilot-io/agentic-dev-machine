"""Rollout: Laufzeiten – wie eine Version auf ein Ziel kommt und wie man abfragt, was dort läuft.

* kubernetes            Helm-Chart (helm upgrade --install, Rücknahme bei Fehler) oder Images setzen (kubectl)
* container-ssh         Server mit Docker: docker compose über SSH (DO-Droplet, Hetzner-VM, EC2, Azure-VM, …)
* do-app                DigitalOcean App Platform
* cloud-run             Google Cloud Run
* azure-containerapp    Azure Container Apps
* aws-ecs               AWS ECS (Fargate oder EC2)
* skript                Notausgang: Skript aus dem Repo, bekommt VERSION, STAGE, ZIEL, IMAGES

Jede Laufzeit: ausrollen(ctx) → Text, status(ctx) → {"version": "v1.2.3"|None, "zustand": "…", "text": "…"},
vorschau(ctx) → Text. Zurückrollen = die vorige Version erneut ausrollen (das Artefakt ist unverändert gespeichert).
"""
import json
import re
import shlex

import yaml

import rollout_geheim as geheim
from rollout_anbieter import AnbieterFehler, _pflicht


class LaufzeitFehler(RuntimeError):
    pass


class Ctx:
    """Alles, was eine Laufzeit für ein Ziel braucht."""

    def __init__(self, s, projekt, stage, ziel, anbieter, g, version=None, images=None, registry=None):
        self.s, self.projekt, self.stage, self.ziel = s, projekt, stage, ziel
        self.anbieter, self.g = anbieter, g
        self.version, self.images = version, images or {}
        self.registry = registry                  # {"server","benutzer","passwort"} oder None
        self.p = ziel.get("parameter") or {}
        self.zeitlimit = int(ziel.get("zeitlimit_min") or 15)

    def image(self, artefakt=None):
        if artefakt is None:
            if len(self.images) != 1:
                raise LaufzeitFehler(f"Angabe „artefakt“ fehlt (Artefakte: {', '.join(self.images) or 'keine'})")
            return next(iter(self.images.values()))
        if artefakt not in self.images:
            raise LaufzeitFehler(f"Artefakt „{artefakt}“ ist in dieser Version nicht gebaut")
        return self.images[artefakt]


def version_aus_image(ref):
    """registry/x/name:1.4.0 → v1.4.0 (Images tragen die Version ohne „v“)."""
    if not ref:
        return None
    ref = ref.split("@")[0]
    tag = ref.rsplit(":", 1)[1] if ":" in ref.rsplit("/", 1)[-1] else None
    if not tag:
        return None
    return f"v{tag}" if re.match(r"^\d+\.\d+\.\d+", tag) else tag


def image_tag(version):
    return version.lstrip("v")


def vorlage(text, ctx):
    """{version}, {tag}, {image:<artefakt>}, {repository:<artefakt>}, {stage}, {projekt} in Werten ersetzen."""
    def ersetze(m):
        art, arg = m.group(1), m.group(2)
        if art == "version":
            return ctx.version or ""
        if art == "tag":
            return image_tag(ctx.version or "")
        if art == "stage":
            return ctx.stage
        if art == "projekt":
            return ctx.projekt
        if art == "image":
            return ctx.image(arg)
        if art == "repository":
            return ctx.image(arg).rsplit(":", 1)[0]
        return m.group(0)
    return re.sub(r"\{(version|tag|stage|projekt|image|repository)(?::([\w.-]+))?\}", ersetze, str(text))


# ==================================================================== Kubernetes

def _kube(ctx):
    """kubeconfig in die Sitzung legen (aus eigenem Zugang oder vom Anbieter erzeugt)."""
    if ctx.s.env.get("KUBECONFIG"):
        return
    if ctx.p.get("kubeconfig_zugang"):
        g = geheim.lesen(ctx.p["kubeconfig_zugang"])
        if g.get("typ") != "kubeconfig":
            raise LaufzeitFehler("kubeconfig_zugang muss ein Zugang vom Typ kubeconfig sein")
        inhalt = g["kubeconfig"]
        ctx.s.geheim_merken(*[z.split(":", 1)[-1].strip() for z in inhalt.splitlines() if "data:" in z or "token:" in z])
    else:
        inhalt = ctx.anbieter.kubeconfig(ctx.s, ctx.g, ctx.p)
    ctx.s.datei("kubeconfig", inhalt)
    ctx.s.env["KUBECONFIG"] = "{arbeit}/kubeconfig"


def _ns(ctx):
    return _pflicht(ctx.p, "namespace")


def _pull_secret(ctx):
    """Registry-Anmeldung als imagePullSecret „rollout-registry“ im Namespace (wenn eine Registry-Anmeldung besteht)."""
    if not ctx.registry or str(ctx.p.get("pull_secret", "ja")).lower() in ("nein", "false", "0", "no"):
        return
    manifest = ctx.s.cli("kubectl", ["create", "secret", "generic", "rollout-registry", "-n", _ns(ctx),
                                     "--type=kubernetes.io/dockerconfigjson",
                                     "--from-file=.dockerconfigjson={arbeit}/docker/config.json",
                                     "--dry-run=client", "-o", "json"], still=True).out
    ctx.s.geheim_merken(*[v for v in (json.loads(manifest).get("data") or {}).values()])
    ctx.s.cli("kubectl", ["apply", "-f", "-"], eingabe=manifest)


def _namespace_sicherstellen(ctx):
    r = ctx.s.cli("kubectl", ["get", "namespace", _ns(ctx), "-o", "name"], erwartet_ok=False)
    if not r.ok:
        ctx.s.cli("kubectl", ["create", "namespace", _ns(ctx)])


def _helm_args(ctx):
    p = ctx.p
    chart = _pflicht(p, "chart")
    if not re.match(r"^(oci|https?)://", chart):
        chart = "{quelle}/" + chart.lstrip("/")
    args = ["upgrade", "--install", p.get("release") or ctx.projekt.lower(), chart, "-n", _ns(ctx)]
    for d in ([p["werte_datei"]] if isinstance(p.get("werte_datei"), str) else p.get("werte_datei") or []):
        args += ["-f", "{quelle}/" + vorlage(d, ctx).lstrip("/")]
    werte = p.get("werte") or ({"image.repository": "{repository}", "image.tag": "{tag}"} if len(ctx.images) == 1 else {})
    if not werte:
        raise LaufzeitFehler("Bei mehreren Artefakten bitte „werte“ angeben, z. B. web.image: {image:web}")
    for k, v in werte.items():
        args += ["--set-string", f"{k}={vorlage(v, ctx)}"]
    if ctx.registry and str(p.get("pull_secret", "ja")).lower() not in ("nein", "false", "0", "no"):
        args += ["--set-string", f"{p.get('pull_secret_wert') or 'imagePullSecrets[0].name'}=rollout-registry"]
    return args


def _k8s_objekte(ctx):
    obj = ctx.p.get("objekte") or []
    if not obj:
        raise LaufzeitFehler("Modus images: „objekte“ fehlt, z. B. [{objekt: deployment/web, container: web, artefakt: web}]")
    return obj


class Kubernetes:
    name, titel = "kubernetes", "Kubernetes (Helm oder Images setzen)"
    parameter = [
        {"name": "namespace", "titel": "Namespace"},
        {"name": "modus", "titel": "helm (Chart im Repo/OCI) oder images (nur Container-Images tauschen)", "standard": "helm"},
        {"name": "chart", "titel": "Helm: Chart-Pfad im Repo oder oci://…", "pflicht": False},
        {"name": "release", "titel": "Helm: Release-Name (Standard: Projektname)", "pflicht": False},
        {"name": "werte_datei", "titel": "Helm: Werte-Datei(en) im Repo, z. B. deploy/helm/values-{stage}.yaml", "pflicht": False},
        {"name": "werte", "titel": "Helm: Werte, z. B. {image.tag: \"{tag}\"} (Standard bei einem Artefakt: image.repository/image.tag)", "pflicht": False},
        {"name": "objekte", "titel": "images: Liste {objekt: deployment/web, container: web, artefakt: web}", "pflicht": False},
        {"name": "kubeconfig_zugang", "titel": "Eigene kubeconfig (Zugang Typ kubeconfig) statt Cluster des Anbieters", "pflicht": False},
        {"name": "pull_secret", "titel": "Registry-Anmeldung als imagePullSecret anlegen (ja/nein)", "pflicht": False, "standard": "ja"},
    ]
    braucht_cluster = True

    def _helm(self, ctx):
        return (ctx.p.get("modus") or "helm") == "helm"

    def ausrollen(self, ctx):
        _kube(ctx)
        _namespace_sicherstellen(ctx)
        _pull_secret(ctx)
        if self._helm(ctx):
            ctx.s.cli("helm", [*_helm_args(ctx), "--wait=watcher", "--rollback-on-failure",
                               "--timeout", f"{ctx.zeitlimit}m", "--description", f"rollout {ctx.version}"],
                      zeitlimit=ctx.zeitlimit * 60 + 120)
            return f"Helm-Release {ctx.p.get('release') or ctx.projekt.lower()} in {_ns(ctx)} auf {ctx.version}"
        fertig = []
        for o in _k8s_objekte(ctx):
            ctx.s.cli("kubectl", ["set", "image", "-n", _ns(ctx), o["objekt"], f"{o['container']}={ctx.image(o.get('artefakt'))}"])
            ctx.s.cli("kubectl", ["annotate", "-n", _ns(ctx), o["objekt"], f"agent-host/rollout-version={ctx.version}", "--overwrite"])
            r = ctx.s.cli("kubectl", ["rollout", "status", "-n", _ns(ctx), o["objekt"], f"--timeout={ctx.zeitlimit}m"],
                          zeitlimit=ctx.zeitlimit * 60 + 60, erwartet_ok=False)
            if not r.ok:
                for x in [*fertig, o]:                    # alle schon geänderten Objekte zurücknehmen
                    ctx.s.cli("kubectl", ["rollout", "undo", "-n", _ns(ctx), x["objekt"]], erwartet_ok=False)
                raise LaufzeitFehler(f"{o['objekt']} wurde nicht bereit – zurückgenommen: {r.text()[-400:]}")
            fertig.append(o)
        return f"{len(fertig)} Objekt(e) in {_ns(ctx)} auf {ctx.version}"

    def status(self, ctx):
        _kube(ctx)
        if self._helm(ctx):
            r = ctx.s.cli("helm", ["status", ctx.p.get("release") or ctx.projekt.lower(), "-n", _ns(ctx), "-o", "json"],
                          erwartet_ok=False)
            if not r.ok:
                return {"version": None, "zustand": "fehlt", "text": "Release nicht installiert"}
            info = r.json().get("info") or {}
            m = re.search(r"rollout (\S+)", info.get("description") or "")
            return {"version": m.group(1) if m else None, "zustand": info.get("status", "?"),
                    "text": f"Helm {info.get('status', '?')}, Revision {r.json().get('version', '?')}"}
        o = _k8s_objekte(ctx)[0]
        r = ctx.s.cli("kubectl", ["get", "-n", _ns(ctx), o["objekt"], "-o", "json"], erwartet_ok=False)
        if not r.ok:
            return {"version": None, "zustand": "fehlt", "text": f"{o['objekt']} nicht gefunden"}
        d = r.json()
        v = ((d.get("metadata") or {}).get("annotations") or {}).get("agent-host/rollout-version")
        st = d.get("status") or {}
        bereit = st.get("readyReplicas", 0) == st.get("replicas", 0)
        return {"version": v, "zustand": "deployed" if bereit else "nicht bereit",
                "text": f"{st.get('readyReplicas', 0)}/{st.get('replicas', 0)} bereit"}

    def vorschau(self, ctx):
        _kube(ctx)
        if self._helm(ctx):
            r = ctx.s.cli("helm", [*_helm_args(ctx), "--dry-run=server", "--hide-secret"], erwartet_ok=False)
            kinds = re.findall(r"^kind: (\S+)", r.out, re.M)
            return (f"Helm-Probelauf {'ok' if r.ok else 'FEHLER'}: {len(kinds)} Objekte "
                    f"({', '.join(sorted(set(kinds)))})" + ("" if r.ok else f"\n{r.text()[-800:]}"))
        zeilen = []
        for o in _k8s_objekte(ctx):
            zeilen.append(f"{o['objekt']} · {o['container']} → {ctx.image(o.get('artefakt'))}")
        return "Images setzen:\n" + "\n".join(zeilen)


# ==================================================================== Container per SSH

def _ssh_basis(ctx):
    if ctx.s.env.get("_SSH_BEREIT"):
        return
    g = geheim.lesen(_pflicht(ctx.p, "ssh_zugang"))
    if g.get("typ") != "ssh":
        raise LaufzeitFehler("ssh_zugang muss ein Zugang vom Typ ssh sein")
    ctx.s.geheim_merken(g["private_key"])
    ctx.s.datei("ssh/key", g["private_key"])
    ctx.s.datei("ssh/known_hosts", g.get("known_hosts") or "")
    ctx.s.env["_SSH_BEREIT"] = "1"


def _ssh_opts(ctx):
    streng = "yes" if ctx.s.lesen("ssh/known_hosts").strip() else "accept-new"
    return ["-i", "{arbeit}/ssh/key", "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes", "-o", "ConnectTimeout=20",
            "-o", "UserKnownHostsFile={arbeit}/ssh/known_hosts", "-o", f"StrictHostKeyChecking={streng}"]


def _ziel_host(ctx):
    return f"{ctx.p.get('benutzer') or 'root'}@{_pflicht(ctx.p, 'host')}"


def _ssh(ctx, befehl, eingabe=None, erwartet_ok=True, zeitlimit=600):
    _ssh_basis(ctx)
    return ctx.s.befehl(["ssh", *_ssh_opts(ctx), "-p", str(ctx.p.get("port") or 22), _ziel_host(ctx), befehl],
                        eingabe=eingabe, erwartet_ok=erwartet_ok, zeitlimit=zeitlimit)


def _verz(ctx):
    return ctx.p.get("verzeichnis") or f"/opt/{ctx.projekt.lower()}"


def env_name(artefakt):
    return "IMAGE_" + re.sub(r"[^A-Za-z0-9]", "_", artefakt).upper()


class ContainerSsh:
    name, titel = "container-ssh", "Server mit Docker (docker compose über SSH)"
    parameter = [
        {"name": "host", "titel": "Server (IP oder Name)"},
        {"name": "ssh_zugang", "titel": "SSH-Zugang (Zugang Typ ssh)"},
        {"name": "benutzer", "titel": "SSH-Benutzer", "pflicht": False, "standard": "root"},
        {"name": "port", "titel": "SSH-Port", "pflicht": False, "standard": 22},
        {"name": "verzeichnis", "titel": "Verzeichnis auf dem Server (Standard /opt/<projekt>)", "pflicht": False},
        {"name": "compose", "titel": "Compose-Datei im Repo (nutzt ${IMAGE_<ARTEFAKT>} und ${VERSION})"},
        {"name": "env", "titel": "Zusätzliche Variablen für .env (z. B. {DOMAIN: dev.example.de})", "pflicht": False},
    ]
    braucht_cluster = False

    def ausrollen(self, ctx):
        v = _verz(ctx)
        q = shlex.quote(v)
        env = {"VERSION": ctx.version, "STAGE": ctx.stage, **{env_name(a): ref for a, ref in ctx.images.items()},
               **{k: vorlage(x, ctx) for k, x in (ctx.p.get("env") or {}).items()}}
        ctx.s.datei("remote.env", "".join(f"{k}={x}\n" for k, x in env.items()))
        _ssh(ctx, f"mkdir -p {q}")
        ziel = f"{_ziel_host(ctx)}:{v}/"
        _ssh_basis(ctx)
        ctx.s.befehl(["scp", *_ssh_opts(ctx), "-P", str(ctx.p.get("port") or 22),
                      "{quelle}/" + _pflicht(ctx.p, "compose").lstrip("/"), ziel + "compose.yaml"])
        ctx.s.befehl(["scp", *_ssh_opts(ctx), "-P", str(ctx.p.get("port") or 22), "{arbeit}/remote.env", ziel + ".env"])
        if ctx.registry:
            # Benutzer und Passwort über stdin (bei DigitalOcean ist auch der Benutzer das API-Token)
            _ssh(ctx, f"read -r U && docker login {shlex.quote(ctx.registry['server'])} -u \"$U\" --password-stdin >/dev/null",
                 eingabe=f"{ctx.registry['benutzer']}\n{ctx.registry['passwort']}")
        r = _ssh(ctx, f"cd {q} && docker compose pull -q && docker compose up -d --remove-orphans --wait "
                      f"--wait-timeout {ctx.zeitlimit * 60}", erwartet_ok=False, zeitlimit=ctx.zeitlimit * 60 + 300)
        if not r.ok:
            raise LaufzeitFehler(f"docker compose auf {ctx.p['host']} fehlgeschlagen: {r.text()[-600:]}")
        _ssh(ctx, f"echo {shlex.quote(ctx.version)} > {q}/.rollout-version")
        return f"{ctx.p['host']}:{v} läuft mit {ctx.version}"

    def status(self, ctx):
        q = shlex.quote(_verz(ctx))
        r = _ssh(ctx, f"cat {q}/.rollout-version 2>/dev/null; echo ---; cd {q} 2>/dev/null && docker compose ps --format json",
                 erwartet_ok=False, zeitlimit=60)
        if not r.ok and "---" not in r.out:
            return {"version": None, "zustand": "nicht erreichbar", "text": r.text()[-200:]}
        kopf, _, rest = r.out.partition("---")
        dienste = []
        for z in rest.strip().splitlines():
            try:
                x = json.loads(z)
                dienste += x if isinstance(x, list) else [x]
            except ValueError:
                pass
        laufend = sum(1 for d in dienste if d.get("State") == "running")
        return {"version": kopf.strip() or None, "zustand": "deployed" if dienste and laufend == len(dienste) else
                ("fehlt" if not dienste else "teilweise"), "text": f"{laufend}/{len(dienste)} Container laufen"}

    def vorschau(self, ctx):
        r = _ssh(ctx, "docker compose version --short", erwartet_ok=False, zeitlimit=60)
        return (f"Server {ctx.p.get('host')} erreichbar, docker compose {r.out.strip()}" if r.ok else
                f"Server {ctx.p.get('host')}: {r.text()[-300:]}") + "\nImages: " + ", ".join(
            f"{a}={i}" for a, i in ctx.images.items())


# ==================================================================== PaaS

class DoApp:
    name, titel = "do-app", "DigitalOcean App Platform"
    parameter = [{"name": "app_id", "titel": "App-ID"},
                 {"name": "komponenten", "titel": "Komponente → Artefakt, z. B. {web: frontend, api: api}"}]
    braucht_cluster = False
    BEREICHE = ("services", "workers", "jobs")

    def _spec(self, ctx):
        return ctx.s.cli("doctl", ["apps", "spec", "get", _pflicht(ctx.p, "app_id"), "--format", "json"]).json()

    def ausrollen(self, ctx):
        spec = self._spec(ctx)
        gesetzt = []
        for b in self.BEREICHE:
            for c in spec.get(b) or []:
                art = (ctx.p.get("komponenten") or {}).get(c.get("name"))
                if art and c.get("image"):
                    ref = ctx.image(art)
                    c["image"]["tag"] = ref.rsplit(":", 1)[1]
                    c["image"].pop("digest", None)
                    gesetzt.append(c["name"])
        if not gesetzt:
            raise LaufzeitFehler("Keine Komponente der App passt zu „komponenten“")
        ctx.s.datei("app.json", json.dumps(spec))
        ctx.s.cli("doctl", ["apps", "update", ctx.p["app_id"], "--spec", "{arbeit}/app.json", "--wait", "-o", "json"],
                  zeitlimit=ctx.zeitlimit * 60 + 120)
        return f"App {ctx.p['app_id']}: {', '.join(gesetzt)} auf {ctx.version}"

    def status(self, ctx):
        app = ctx.s.cli("doctl", ["apps", "get", _pflicht(ctx.p, "app_id"), "-o", "json"]).json()
        app = app[0] if isinstance(app, list) else app
        komp = ctx.p.get("komponenten") or {}
        v = None
        for b in self.BEREICHE:
            for c in (app.get("spec") or {}).get(b) or []:
                if c.get("name") in komp and (c.get("image") or {}).get("tag"):
                    v = version_aus_image("x:" + c["image"]["tag"])
                    break
            if v:
                break
        phase = ((app.get("active_deployment") or {}).get("phase")) or "?"
        return {"version": v, "zustand": "deployed" if phase == "ACTIVE" else phase.lower(), "text": f"Deployment {phase}"}

    def vorschau(self, ctx):
        return "App Platform: " + ", ".join(f"{k} → {ctx.image(a)}" for k, a in (ctx.p.get("komponenten") or {}).items())


class CloudRun:
    name, titel = "cloud-run", "Google Cloud Run"
    parameter = [{"name": "dienst", "titel": "Name des Cloud-Run-Dienstes"},
                 {"name": "region", "titel": "Region (z. B. europe-west3)"},
                 {"name": "artefakt", "titel": "Artefakt (bei mehreren)", "pflicht": False}]
    braucht_cluster = False

    def ausrollen(self, ctx):
        ctx.s.cli("gcloud", ["run", "deploy", _pflicht(ctx.p, "dienst"), "--image", ctx.image(ctx.p.get("artefakt")),
                             "--region", _pflicht(ctx.p, "region"), "--quiet", "--format=json"],
                  zeitlimit=ctx.zeitlimit * 60 + 120)
        return f"Cloud Run {ctx.p['dienst']} auf {ctx.version}"

    def status(self, ctx):
        r = ctx.s.cli("gcloud", ["run", "services", "describe", _pflicht(ctx.p, "dienst"), "--region",
                                 _pflicht(ctx.p, "region"), "--format=json"], erwartet_ok=False)
        if not r.ok:
            return {"version": None, "zustand": "fehlt", "text": r.text()[-200:]}
        d = r.json()
        img = (((d.get("spec") or {}).get("template") or {}).get("spec") or {}).get("containers", [{}])[0].get("image")
        ready = next((c.get("status") for c in (d.get("status") or {}).get("conditions") or [] if c.get("type") == "Ready"), "?")
        return {"version": version_aus_image(img), "zustand": "deployed" if ready == "True" else "nicht bereit",
                "text": f"Ready={ready}"}

    def vorschau(self, ctx):
        return f"Cloud Run {ctx.p.get('dienst')} ({ctx.p.get('region')}) → {ctx.image(ctx.p.get('artefakt'))}"


class AzureContainerApp:
    name, titel = "azure-containerapp", "Azure Container Apps"
    parameter = [{"name": "app", "titel": "Name der Container App"},
                 {"name": "ressourcengruppe", "titel": "Ressourcengruppe"},
                 {"name": "container", "titel": "Container-Name (bei mehreren)", "pflicht": False},
                 {"name": "artefakt", "titel": "Artefakt (bei mehreren)", "pflicht": False}]
    braucht_cluster = False

    def ausrollen(self, ctx):
        args = ["containerapp", "update", "--name", _pflicht(ctx.p, "app"), "--resource-group", _pflicht(ctx.p, "ressourcengruppe"),
                "--image", ctx.image(ctx.p.get("artefakt")), "--output", "none"]
        if ctx.p.get("container"):
            args += ["--container-name", ctx.p["container"]]
        ctx.s.cli("az", args, zeitlimit=ctx.zeitlimit * 60 + 120)
        return f"Container App {ctx.p['app']} auf {ctx.version}"

    def status(self, ctx):
        r = ctx.s.cli("az", ["containerapp", "show", "--name", _pflicht(ctx.p, "app"), "--resource-group",
                             _pflicht(ctx.p, "ressourcengruppe"), "--output", "json"], erwartet_ok=False)
        if not r.ok:
            return {"version": None, "zustand": "fehlt", "text": r.text()[-200:]}
        pr = r.json().get("properties") or {}
        cs = (pr.get("template") or {}).get("containers") or [{}]
        c = next((x for x in cs if x.get("name") == ctx.p.get("container")), cs[0])
        return {"version": version_aus_image(c.get("image")), "zustand": "deployed" if pr.get("runningStatus") in
                ("Running", None) and pr.get("provisioningState") == "Succeeded" else (pr.get("provisioningState") or "?"),
                "text": f"{pr.get('provisioningState', '?')} · {pr.get('runningStatus', '')}"}

    def vorschau(self, ctx):
        return f"Container App {ctx.p.get('app')} → {ctx.image(ctx.p.get('artefakt'))}"


class AwsEcs:
    name, titel = "aws-ecs", "AWS ECS"
    parameter = [{"name": "cluster", "titel": "ECS-Cluster"},
                 {"name": "dienst", "titel": "ECS-Service"},
                 {"name": "container", "titel": "Container → Artefakt, z. B. {web: frontend}"},
                 {"name": "region", "titel": "Region (leer = Standard des Zugangs)", "pflicht": False}]
    braucht_cluster = False
    NUR_LESEN = ("taskDefinitionArn", "revision", "status", "requiresAttributes", "compatibilities", "registeredAt",
                 "registeredBy", "deregisteredAt")

    def _reg(self, ctx):
        return ["--region", ctx.p["region"]] if ctx.p.get("region") else []

    def _td(self, ctx):
        svc = ctx.s.cli("aws", ["ecs", "describe-services", "--cluster", _pflicht(ctx.p, "cluster"), "--services",
                                _pflicht(ctx.p, "dienst"), "--output", "json", *self._reg(ctx)]).json()["services"]
        if not svc:
            raise LaufzeitFehler("ECS-Service nicht gefunden")
        return ctx.s.cli("aws", ["ecs", "describe-task-definition", "--task-definition", svc[0]["taskDefinition"],
                                 "--output", "json", *self._reg(ctx)]).json()["taskDefinition"], svc[0]

    def ausrollen(self, ctx):
        td, _ = self._td(ctx)
        zuord = ctx.p.get("container") or {}
        n = 0
        for c in td["containerDefinitions"]:
            if c["name"] in zuord:
                c["image"] = ctx.image(zuord[c["name"]])
                n += 1
        if not n:
            raise LaufzeitFehler("Kein Container der Task-Definition passt zu „container“")
        neu = {k: v for k, v in td.items() if k not in self.NUR_LESEN}
        ctx.s.datei("td.json", json.dumps(neu))
        arn = ctx.s.cli("aws", ["ecs", "register-task-definition", "--cli-input-json", "file://{arbeit}/td.json",
                                "--output", "json", *self._reg(ctx)]).json()["taskDefinition"]["taskDefinitionArn"]
        ctx.s.cli("aws", ["ecs", "update-service", "--cluster", ctx.p["cluster"], "--service", ctx.p["dienst"],
                          "--task-definition", arn, "--output", "json", *self._reg(ctx)])
        ctx.s.cli("aws", ["ecs", "wait", "services-stable", "--cluster", ctx.p["cluster"], "--services", ctx.p["dienst"],
                          *self._reg(ctx)], zeitlimit=ctx.zeitlimit * 60 + 120)
        return f"ECS {ctx.p['dienst']} auf {arn.rsplit('/', 1)[-1]} ({ctx.version})"

    def status(self, ctx):
        td, svc = self._td(ctx)
        zuord = ctx.p.get("container") or {}
        c = next((x for x in td["containerDefinitions"] if x["name"] in zuord), td["containerDefinitions"][0])
        return {"version": version_aus_image(c.get("image")),
                "zustand": "deployed" if svc.get("runningCount") == svc.get("desiredCount") else "nicht bereit",
                "text": f"{svc.get('runningCount')}/{svc.get('desiredCount')} Tasks"}

    def vorschau(self, ctx):
        return "ECS: " + ", ".join(f"{k} → {ctx.image(a)}" for k, a in (ctx.p.get("container") or {}).items())


# ==================================================================== Skript

class Skript:
    name, titel = "skript", "Eigenes Skript aus dem Repo"
    parameter = [{"name": "befehl", "titel": "Ausroll-Skript im Repo (bekommt VERSION, STAGE, ZIEL, IMAGES, IMAGE_<ARTEFAKT>)"},
                 {"name": "status_befehl", "titel": "Status-Skript: gibt die laufende Version aus", "pflicht": False},
                 {"name": "vorschau_befehl", "titel": "Vorschau-Skript (nur lesend)", "pflicht": False}]
    braucht_cluster = False

    def _env(self, ctx):
        return {"VERSION": ctx.version or "", "STAGE": ctx.stage, "ZIEL": ctx.ziel.get("id", ""),
                "IMAGES": json.dumps(ctx.images), **{env_name(a): r for a, r in ctx.images.items()}}

    def _lauf(self, ctx, key, erwartet_ok=True, zeitlimit=None):
        if not ctx.s.quelle:
            raise LaufzeitFehler("Skript braucht die Arbeitskopie des Repos")
        return ctx.s.befehl(shlex.split(_pflicht(ctx.p, key)), env=self._env(ctx), cwd=ctx.s.quelle,
                            erwartet_ok=erwartet_ok, zeitlimit=zeitlimit or ctx.zeitlimit * 60)

    def ausrollen(self, ctx):
        self._lauf(ctx, "befehl")
        return f"Skript {ctx.p['befehl']} mit {ctx.version} beendet"

    def status(self, ctx):
        if not ctx.p.get("status_befehl"):
            return {"version": None, "zustand": "unbekannt", "text": "kein status_befehl"}
        r = self._lauf(ctx, "status_befehl", erwartet_ok=False, zeitlimit=120)
        v = (r.out.strip().splitlines() or [""])[-1].strip()
        return {"version": v or None, "zustand": "deployed" if r.ok and v else "unbekannt", "text": r.text()[-200:]}

    def vorschau(self, ctx):
        if not ctx.p.get("vorschau_befehl"):
            return "kein vorschau_befehl angegeben"
        return self._lauf(ctx, "vorschau_befehl", erwartet_ok=False).text()[-3000:]


LAUFZEITEN = {x.name: x for x in (Kubernetes(), ContainerSsh(), DoApp(), CloudRun(), AzureContainerApp(), AwsEcs(), Skript())}
# Welche Laufzeit mit welchem Anbieter (CLI des Anbieters wird gebraucht)
PASST = {"do-app": {"digitalocean"}, "cloud-run": {"gcp"}, "azure-containerapp": {"azure"}, "aws-ecs": {"aws"}}


def hole(name):
    if name not in LAUFZEITEN:
        raise LaufzeitFehler(f"unbekannte Laufzeit {name} (bekannt: {', '.join(LAUFZEITEN)})")
    return LAUFZEITEN[name]


def pruefe_kombination(anbieter, laufzeit):
    if laufzeit in PASST and anbieter not in PASST[laufzeit]:
        raise LaufzeitFehler(f"{LAUFZEITEN[laufzeit].titel} geht nur mit {', '.join(sorted(PASST[laufzeit]))}")


__all__ = ["LAUFZEITEN", "Ctx", "LaufzeitFehler", "hole", "version_aus_image", "image_tag", "AnbieterFehler", "yaml"]
