"""Rollout: Anbieter-Bausteine. Ein Anbieter liefert nur drei Dinge:

1. Zugang (Anmeldung der CLI in der Sitzung) und eine lesende Verbindungsprüfung,
2. eine kubeconfig für seine Kubernetes-Cluster (immer mit kurzlebigem Token, damit kubectl/helm ohne
   Anbieter-Plugins auskommen: kein gke-gcloud-auth-plugin, kein aws-iam-authenticator, kein kubelogin),
3. eine Anmeldung an seiner Container-Registry (Docker-Konfiguration in der Sitzung).

Wie ausgerollt wird, entscheidet die Laufzeit (rollout_laufzeiten). Ein neuer Hoster ist damit nur ein neuer
Baustein hier.
"""
import base64
import json

import yaml

from rollout_werkzeuge import WerkzeugFehler

AKS_SERVER_ID = "6dae42f8-4368-4678-94ff-3960e28e3630"     # feste App-ID des AKS-AAD-Servers (für Tokens)


class AnbieterFehler(RuntimeError):
    pass


def token_kubeconfig(server, ca_b64, token, name="ziel"):
    """kubeconfig mit statischem (kurzlebigem) Token."""
    return json.dumps({
        "apiVersion": "v1", "kind": "Config", "current-context": name,
        "clusters": [{"name": name, "cluster": {"server": server, "certificate-authority-data": ca_b64}}],
        "users": [{"name": name, "user": {"token": token}}],
        "contexts": [{"name": name, "context": {"cluster": name, "user": name}}]})


def docker_config(s, server, benutzer, passwort):
    """Docker-Anmeldung als Datei in der Sitzung ({arbeit}/docker/config.json)."""
    s.geheim_merken(passwort, benutzer if len(benutzer) >= 20 else None)   # DOCR: Benutzer = Token
    auth = base64.b64encode(f"{benutzer}:{passwort}".encode()).decode()
    s.geheim_merken(auth)
    s.datei("docker/config.json", json.dumps({"auths": {server: {"auth": auth}}}))
    return {"server": server, "benutzer": benutzer, "passwort": passwort}


def _server(adresse):
    return (adresse or "").split("/")[0]


class Anbieter:
    name = ""
    titel = ""
    geheimnis_typ = None
    werkzeug = None
    cluster_parameter = []          # Angaben für Kubernetes-Ziele (Guide/Dashboard)
    registry_beispiel = ""

    def vorbereiten(self, s, g):
        pass

    def pruefen(self, s, g):
        raise AnbieterFehler(f"{self.titel}: Verbindungsprüfung nicht vorhanden")

    def kubeconfig(self, s, g, p):
        raise AnbieterFehler(f"{self.titel} hat keinen verwalteten Kubernetes-Dienst – Zugang „kubeconfig_zugang“ "
                             "(Typ kubeconfig) am Ziel angeben")

    def registry(self, s, g, adresse):
        raise AnbieterFehler(f"{self.titel} hat keine eigene Registry – Registry-Zugang vom Typ „registry“ verwenden")


# -------------------------------------------------------------------- DigitalOcean

class DigitalOcean(Anbieter):
    name, titel, geheimnis_typ, werkzeug = "digitalocean", "DigitalOcean", "digitalocean", "doctl"
    cluster_parameter = [{"name": "cluster", "titel": "Name oder ID des DOKS-Clusters"}]
    registry_beispiel = "registry.digitalocean.com/<registry-name>"

    def vorbereiten(self, s, g):
        s.geheim_merken(g["token"])
        s.env["DIGITALOCEAN_ACCESS_TOKEN"] = g["token"]

    def pruefen(self, s, g):
        a = s.cli("doctl", ["account", "get", "-o", "json"]).json()
        a = a[0] if isinstance(a, list) else a
        return f"Konto {a.get('email', '?')} · Status {a.get('status', '?')}"

    def kubeconfig(self, s, g, p):
        cluster = _pflicht(p, "cluster")
        kc = yaml.safe_load(s.cli("doctl", ["kubernetes", "cluster", "kubeconfig", "show", cluster], still=True).out)
        c = kc["clusters"][0]["cluster"]
        user = kc["users"][0]["user"]
        token = user.get("token")
        if not token and user.get("exec"):
            # doctl schreibt ein exec-Plugin hinein; das Token holen wir direkt (gleiches Kommando)
            args = [a for a in user["exec"].get("args", []) if not a.startswith("--context")]
            cred = s.cli("doctl", args, still=True).json()
            token = cred["status"]["token"]
        if not token:
            raise AnbieterFehler("DigitalOcean lieferte kein Cluster-Token")
        s.geheim_merken(token)
        return token_kubeconfig(c["server"], c["certificate-authority-data"], token)

    def registry(self, s, g, adresse):
        cfg = s.cli("doctl", ["registry", "docker-config", "--read-write", "--expiry-seconds", "3600"], still=True).json()
        server, eintrag = next(iter(cfg["auths"].items()))
        benutzer, passwort = base64.b64decode(eintrag["auth"]).decode().split(":", 1)
        return docker_config(s, server, benutzer, passwort)


    def erkunden(self, s, g):
        def namen(args, feld="name"):
            r = s.cli("doctl", [*args, "-o", "json"], erwartet_ok=False)
            return [x.get(feld) for x in (r.json() or [])] if r.ok and r.out.strip() else []
        reg = s.cli("doctl", ["registry", "get", "-o", "json"], erwartet_ok=False)
        return {"kubernetes_cluster": namen(["kubernetes", "cluster", "list"]),
                "registry": [f"registry.digitalocean.com/{x['name']}" for x in (reg.json() or [])] if reg.ok and reg.out.strip() else [],
                "apps": [f"{x.get('id')} ({(x.get('spec') or {}).get('name')})" for x in
                         (s.cli("doctl", ["apps", "list", "-o", "json"], erwartet_ok=False).json() or [])],
                "droplets": [f"{x.get('name')} ({next((n['ip_address'] for n in (x.get('networks') or {}).get('v4', []) if n.get('type') == 'public'), '?')})"
                             for x in (s.cli("doctl", ["compute", "droplet", "list", "-o", "json"], erwartet_ok=False).json() or [])]}

# -------------------------------------------------------------------- Hetzner

class Hetzner(Anbieter):
    name, titel, geheimnis_typ, werkzeug = "hetzner", "Hetzner Cloud", "hetzner", "hcloud"
    cluster_parameter = []          # kein verwaltetes Kubernetes: kubeconfig_zugang (z. B. k3s) am Ziel

    def vorbereiten(self, s, g):
        s.geheim_merken(g["token"])
        s.env["HCLOUD_TOKEN"] = g["token"]

    def pruefen(self, s, g):
        server = s.cli("hcloud", ["server", "list", "-o", "json"]).json() or []
        return f"Projekt erreichbar · {len(server)} Server"


    def erkunden(self, s, g):
        server = s.cli("hcloud", ["server", "list", "-o", "json"], erwartet_ok=False)
        return {"server": [f"{x['name']} ({((x.get('public_net') or {}).get('ipv4') or {}).get('ip', '?')})"
                           for x in (server.json() or [])] if server.ok else []}

# -------------------------------------------------------------------- AWS

class Aws(Anbieter):
    name, titel, geheimnis_typ, werkzeug = "aws", "AWS", "aws", "aws"
    cluster_parameter = [{"name": "cluster", "titel": "Name des EKS-Clusters"},
                         {"name": "region", "titel": "Region (leer = Standard des Zugangs)", "pflicht": False}]
    registry_beispiel = "<konto>.dkr.ecr.<region>.amazonaws.com/<repository-präfix>"

    def vorbereiten(self, s, g):
        s.geheim_merken(g["secret_access_key"], g.get("session_token"))
        s.env.update(AWS_ACCESS_KEY_ID=g["access_key_id"], AWS_SECRET_ACCESS_KEY=g["secret_access_key"],
                     AWS_DEFAULT_REGION=g.get("region") or "eu-central-1", AWS_PAGER="")
        if g.get("session_token"):
            s.env["AWS_SESSION_TOKEN"] = g["session_token"]

    def pruefen(self, s, g):
        return "Identität " + s.cli("aws", ["sts", "get-caller-identity", "--output", "json"]).json().get("Arn", "?")

    def kubeconfig(self, s, g, p):
        cluster = _pflicht(p, "cluster")
        reg = ["--region", p["region"]] if p.get("region") else []
        c = s.cli("aws", ["eks", "describe-cluster", "--name", cluster, "--output", "json", *reg]).json()["cluster"]
        token = s.cli("aws", ["eks", "get-token", "--cluster-name", cluster, "--output", "json", *reg], still=True).json()["status"]["token"]
        s.geheim_merken(token)
        return token_kubeconfig(c["endpoint"], c["certificateAuthority"]["data"], token)

    def registry(self, s, g, adresse):
        server = _server(adresse)
        teile = server.split(".")
        if len(teile) < 6 or teile[1:3] != ["dkr", "ecr"]:
            raise AnbieterFehler(f"Keine ECR-Adresse: {server}")
        pw = s.cli("aws", ["ecr", "get-login-password", "--region", teile[3]], still=True).out.strip()
        return docker_config(s, server, "AWS", pw)


    def erkunden(self, s, g):
        def j(args):
            r = s.cli("aws", [*args, "--output", "json"], erwartet_ok=False)
            return r.json() if r.ok and r.out.strip() else {}
        return {"eks_cluster": j(["eks", "list-clusters"]).get("clusters", []),
                "ecr_repositories": [x["repositoryUri"] for x in j(["ecr", "describe-repositories"]).get("repositories", [])],
                "ecs_cluster": [a.rsplit("/", 1)[-1] for a in j(["ecs", "list-clusters"]).get("clusterArns", [])]}

# -------------------------------------------------------------------- Azure

class Azure(Anbieter):
    name, titel, geheimnis_typ, werkzeug = "azure", "Azure", "azure", "az"
    cluster_parameter = [{"name": "cluster", "titel": "Name des AKS-Clusters"},
                         {"name": "ressourcengruppe", "titel": "Ressourcengruppe"},
                         {"name": "admin", "titel": "Admin-Zugang des Clusters verwenden (ja/nein)", "pflicht": False}]
    registry_beispiel = "<name>.azurecr.io"

    def vorbereiten(self, s, g):
        s.geheim_merken(g["client_secret"])
        s.env["AZURE_CONFIG_DIR"] = "{arbeit}/azure"
        s.env["AZURE_CORE_COLLECT_TELEMETRY"] = "false"
        # az kennt keine Anmeldung über Umgebungsvariablen; das Secret steht für die Dauer des Aufrufs in argv
        # (im Protokoll maskiert). Danach gilt die Anmeldung aus AZURE_CONFIG_DIR der Sitzung.
        s.cli("az", ["login", "--service-principal", "--username", g["client_id"], "--password", g["client_secret"],
                     "--tenant", g["tenant_id"], "--output", "none"])
        s.cli("az", ["account", "set", "--subscription", g["subscription_id"]])

    def pruefen(self, s, g):
        a = s.cli("az", ["account", "show", "--output", "json"]).json()
        return f"Subscription {a.get('name', '?')} · Tenant {a.get('tenantId', '?')}"

    def kubeconfig(self, s, g, p):
        args = ["aks", "get-credentials", "--name", _pflicht(p, "cluster"), "--resource-group", _pflicht(p, "ressourcengruppe"),
                "--file", "{arbeit}/aks.yaml", "--overwrite-existing", "--output", "none"]
        if str(p.get("admin", "")).lower() in ("ja", "true", "1", "yes"):
            args.append("--admin")
        s.cli("az", args)
        kc = yaml.safe_load(s.lesen("aks.yaml"))
        c, user = kc["clusters"][0]["cluster"], kc["users"][0]["user"]
        if user.get("exec") or user.get("auth-provider"):     # AAD-Cluster: Token statt kubelogin
            token = s.cli("az", ["account", "get-access-token", "--resource", AKS_SERVER_ID, "--output", "json"], still=True).json()["accessToken"]
            s.geheim_merken(token)
            return token_kubeconfig(c["server"], c["certificate-authority-data"], token)
        for k in ("client-key-data", "token"):
            s.geheim_merken(user.get(k))
        return json.dumps(kc)

    def registry(self, s, g, adresse):
        server = _server(adresse)
        if not server.endswith(".azurecr.io"):
            raise AnbieterFehler(f"Keine ACR-Adresse: {server}")
        tok = s.cli("az", ["acr", "login", "--name", server.split(".")[0], "--expose-token", "--output", "json"], still=True).json()["accessToken"]
        return docker_config(s, server, "00000000-0000-0000-0000-000000000000", tok)


    def erkunden(self, s, g):
        def j(args):
            r = s.cli("az", [*args, "--output", "json"], erwartet_ok=False)
            return (r.json() or []) if r.ok and r.out.strip() else []
        return {"aks_cluster": [f"{x['name']} (Ressourcengruppe {x.get('resourceGroup')})" for x in j(["aks", "list"])],
                "acr": [x.get("loginServer") for x in j(["acr", "list"])],
                "containerapps": [f"{x['name']} (Ressourcengruppe {x.get('resourceGroup')})" for x in j(["containerapp", "list"])]}

# -------------------------------------------------------------------- Google Cloud

class Gcp(Anbieter):
    name, titel, geheimnis_typ, werkzeug = "gcp", "Google Cloud", "gcp", "gcloud"
    cluster_parameter = [{"name": "cluster", "titel": "Name des GKE-Clusters"},
                         {"name": "ort", "titel": "Region oder Zone des Clusters (z. B. europe-west3)"}]
    registry_beispiel = "<region>-docker.pkg.dev/<projekt>/<repository>"

    def vorbereiten(self, s, g):
        sa = g["service_account_json"]
        s.geheim_merken(sa, json.loads(sa).get("private_key"), json.loads(sa).get("private_key_id"))
        s.datei("gcp-sa.json", sa)
        s.env.update(CLOUDSDK_CONFIG="{arbeit}/gcloud", CLOUDSDK_CORE_PROJECT=g["projekt"],
                     CLOUDSDK_CORE_DISABLE_PROMPTS="1")
        s.cli("gcloud", ["auth", "activate-service-account", "--key-file", "{arbeit}/gcp-sa.json", "--quiet"])

    def _token(self, s):
        t = s.cli("gcloud", ["auth", "print-access-token"], still=True).out.strip()
        s.geheim_merken(t)
        return t

    def pruefen(self, s, g):
        p = s.cli("gcloud", ["projects", "describe", g["projekt"], "--format=json"]).json()
        return f"Projekt {p.get('name', '?')} ({p.get('projectId', '?')}) · Status {p.get('lifecycleState', '?')}"

    def kubeconfig(self, s, g, p):
        c = s.cli("gcloud", ["container", "clusters", "describe", _pflicht(p, "cluster"), "--location", _pflicht(p, "ort"),
                             "--format=json"]).json()
        return token_kubeconfig(f"https://{c['endpoint']}", c["masterAuth"]["clusterCaCertificate"], self._token(s))

    def registry(self, s, g, adresse):
        server = _server(adresse)
        if not (server.endswith("-docker.pkg.dev") or server.endswith("gcr.io")):
            raise AnbieterFehler(f"Keine Artifact-Registry-Adresse: {server}")
        return docker_config(s, server, "oauth2accesstoken", self._token(s))


    def erkunden(self, s, g):
        def j(args):
            r = s.cli("gcloud", [*args, "--format=json"], erwartet_ok=False)
            return (r.json() or []) if r.ok and r.out.strip() else []
        return {"gke_cluster": [f"{x['name']} (Ort {x.get('location')})" for x in j(["container", "clusters", "list"])],
                "artifact_registry": [x["name"] for x in j(["artifacts", "repositories", "list"])],
                "cloud_run": [x.get("metadata", {}).get("name") for x in j(["run", "services", "list"])]}

# -------------------------------------------------------------------- ohne Cloud-Konto

class Eigener(Anbieter):
    """Eigener Server oder Cluster ohne Cloud-API: Zugang ist eine kubeconfig, ein SSH-Schlüssel oder eine Registry."""
    name, titel, geheimnis_typ = "eigener", "Eigener Server/Cluster", None

    def pruefen(self, s, g):
        typ = g.get("typ")
        if typ == "kubeconfig":
            s.datei("kubeconfig", g["kubeconfig"])
            ns = s.cli("kubectl", ["get", "namespaces", "-o", "name"], env={"KUBECONFIG": "{arbeit}/kubeconfig"}).out.split()
            return f"Cluster erreichbar · {len(ns)} Namespaces"
        if typ == "registry":
            docker_config(s, g["server"], g["benutzer"], g["passwort"])
            s.befehl(["docker", "login", g["server"], "-u", g["benutzer"], "--password-stdin"],
                     env={"DOCKER_CONFIG": "{arbeit}/docker-login"}, eingabe=g["passwort"])
            return f"Anmeldung an {g['server']} erfolgreich"
        if typ == "ssh":
            return "SSH-Schlüssel hinterlegt (geprüft wird je Ziel beim Verbinden)"
        raise AnbieterFehler(f"Typ {typ} kann nicht geprüft werden")

    def registry(self, s, g, adresse):
        if g.get("typ") != "registry":
            raise AnbieterFehler("Registry-Zugang muss vom Typ „registry“ sein")
        return docker_config(s, g["server"], g["benutzer"], g["passwort"])


ANBIETER = {a.name: a for a in (DigitalOcean(), Hetzner(), Aws(), Azure(), Gcp(), Eigener())}
# Welcher Anbieter gehört zu welchem Geheimnis-Typ (für die Prüfung eines Zugangs)
ZU_TYP = {"digitalocean": "digitalocean", "hetzner": "hetzner", "aws": "aws", "azure": "azure", "gcp": "gcp",
          "kubeconfig": "eigener", "ssh": "eigener", "registry": "eigener"}


def hole(name):
    a = ANBIETER.get(name)
    if not a:
        raise AnbieterFehler(f"unbekannter Anbieter {name} (bekannt: {', '.join(ANBIETER)})")
    return a


def anmelden(s, anbieter, g):
    """Zugang in der Sitzung einrichten. g = entschlüsseltes Geheimnis (oder None bei „eigener“)."""
    a = hole(anbieter)
    if a.geheimnis_typ and (not g or g.get("typ") != a.geheimnis_typ):
        raise AnbieterFehler(f"{a.titel} braucht einen Zugang vom Typ „{a.geheimnis_typ}“")
    if g:
        try:
            a.vorbereiten(s, g)
        except WerkzeugFehler as e:
            raise AnbieterFehler(f"Anmeldung bei {a.titel} fehlgeschlagen: {e}") from e
    return a


def _pflicht(p, k):
    v = (p or {}).get(k)
    if not v:
        raise AnbieterFehler(f"Angabe „{k}“ fehlt am Ziel")
    return str(v)
