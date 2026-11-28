"""Rollout-Verwaltung: Zugänge verschlüsselt, Register prüft Ketten/Ziele, CLIs als Container ohne Geheimnisse in argv,
Bauen → Ausrollen entlang der Kette (auto / nach_vorstufe / knopf), Smoke-Fehler rollt zurück, Status erkennt
Abweichungen, Rollback, container-ssh, CLI."""
import base64
import io
import json
import os
import stat
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path

sys.path.insert(0, sys.argv[1])
import hostlib
hostlib.Ado = lambda: None
os.environ["ROLLOUT_WERKZEUGE"] = "container"
os.environ["ROLLOUT_KEIN_SUDO"] = "1"

import rollout_geheim as geheim
import rollout_laufzeiten as lz
import rollout_motor as motor
import rollout_register as reg
import rollout_werkzeuge as wz

DO_TOKEN = "dop_v1_" + "a" * 40
SSH_KEY = "-----BEGIN OPENSSH PRIVATE KEY-----\nGEHEIMERSCHLUESSELINHALT1234567890\n-----END OPENSSH PRIVATE KEY-----"
meldungen = []
motor.notify = lambda text, buttons=None, projekt=None: meldungen.append((text, buttons)) or {}

# ------------------------------------------------------------------ Zugänge
geheim.setzen("do-beispiel", "digitalocean", {"token": DO_TOKEN}, wer="test")
geheim.setzen("server-ssh", "ssh", {"private_key": SSH_KEY}, wer="test")
datei = geheim.VERZ / "do-beispiel.enc"
assert stat.S_IMODE(datei.stat().st_mode) == 0o600 and stat.S_IMODE(geheim.VERZ.stat().st_mode) == 0o700
assert DO_TOKEN.encode() not in datei.read_bytes(), "Token unverschlüsselt gespeichert"
assert geheim.lesen("do-beispiel")["token"] == DO_TOKEN
assert DO_TOKEN not in json.dumps(geheim.liste()), "Wert in der Übersicht"
assert geheim.lesen("server-ssh")["private_key"].endswith("\n")
for typ, werte, teil in (("gcp", {"service_account_json": "kein json", "projekt": "x"}, "JSON"),
                         ("digitalocean", {}, "fehlt"), ("ssh", {"private_key": "abc"}, "privater")):
    try:
        geheim.setzen("x-test", typ, werte)
        raise AssertionError("ungültiger Zugang angenommen")
    except geheim.GeheimFehler as e:
        assert teil in str(e), e
geheim.anfordern("aws-prod", "aws", "für prod", wer="guide")
assert "aws-prod" in geheim.liste()["anfragen"]
print("ZUGÄNGE OK")

# ------------------------------------------------------------------ Register
def do_ziel(i, **p):
    return {"id": i, "anbieter": "digitalocean", "zugang": "do-beispiel", "laufzeit": "kubernetes",
            "parameter": {"cluster": "k8s-fra1", "namespace": "shop", "chart": "deploy/helm/shop", **p}}


PROJEKT = {
    "kette": ["dev", "staging", "prod"],
    "artefakte": [{"name": "web", "dockerfile": "Dockerfile"}],
    "registry": {"anbieter": "digitalocean", "zugang": "do-beispiel", "adresse": "registry.digitalocean.com/beispiel"},
    "stages": {"dev": {"regel": "auto", "ziele": [do_ziel("do-dev", werte_datei="deploy/helm/values-{stage}.yaml")]},
               "staging": {"regel": "nach_vorstufe", "ziele": [do_ziel("do-staging")]},
               "prod": {"regel": "knopf", "ziele": [do_ziel("do-prod"), {
                   "id": "hetzner-vm", "anbieter": "hetzner", "zugang": "hz", "laufzeit": "container-ssh",
                   "parameter": {"host": "10.0.0.5", "ssh_zugang": "server-ssh", "compose": "deploy/compose.yaml"}}]}},
}
for kaputt, teil in ((lambda c: c["stages"]["dev"]["ziele"][0]["parameter"].pop("cluster"), "cluster"),
                     (lambda c: c["stages"]["dev"].update(regel="nach_vorstufe"), "erste"),
                     (lambda c: c["stages"]["dev"]["ziele"][0].update(laufzeit="cloud-run"), "Google"),
                     (lambda c: c.update(kette=["dev", "prod"]), "passen nicht"),
                     (lambda c: c["stages"]["prod"]["ziele"].append(do_ziel("do-prod")), "doppelt")):
    c = json.loads(json.dumps(PROJEKT))
    kaputt(c)
    try:
        reg.projekt_setzen("SHOP", c, wer="test")
        raise AssertionError(f"ungültige Einrichtung angenommen ({teil})")
    except (reg.RegisterFehler, lz.LaufzeitFehler) as e:
        assert teil in str(e), (teil, e)
P = reg.projekt_setzen("SHOP", PROJEKT, wer="Alex")
assert P["bauen"] == "auto" and P["stages"]["prod"]["gesperrt"] is False
assert reg.verlauf_lesen(5)[0]["ereignis"] == "projekt_neu" and reg.verlauf_lesen(5)[0]["wer"] == "Alex"
reg.sperren("SHOP", "prod", True, "Freeze", wer="Alex")
try:
    motor.auftrag_anlegen("ausrollen", "SHOP", "prod", "v0.1.0", wer="x")
    raise AssertionError("gesperrte Stage angenommen")
except motor.AuftragFehler as e:
    assert "gesperrt" in str(e)
reg.sperren("SHOP", "prod", False, wer="Alex")
kat = reg.katalog()
assert {"digitalocean", "hetzner", "aws", "azure", "gcp"} <= set(kat["anbieter"])
assert {"kubernetes", "container-ssh", "do-app", "cloud-run", "azure-containerapp", "aws-ecs", "skript"} <= set(kat["laufzeiten"])
print("REGISTER OK")

# ------------------------------------------------------------------ Werkzeuge: Container, Geheimnisse nie in argv
aufrufe = []
helm_beschreibung = {"text": ""}
smoke_ok = {"wert": True}


def fake(cmd, input=None, capture_output=True, text=True, env=None, timeout=None, cwd=None, **kw):
    aufrufe.append({"cmd": list(cmd), "env": dict(env or {}), "input": input})
    c = " ".join(cmd)
    out = ""
    if "kubeconfig show" in c:
        out = ("apiVersion: v1\nclusters:\n- cluster:\n    server: https://k8s.example\n    certificate-authority-data: Q0E=\n"
               "  name: c\nusers:\n- name: u\n  user:\n    exec:\n      args: [kubernetes, cluster, kubeconfig, exec-credential, "
               "--version=v1beta1, --context=default, abc123]\n      command: doctl\n")
    elif "exec-credential" in c:
        out = json.dumps({"status": {"token": "CLUSTERTOKEN-geheim-123"}})
    elif "registry docker-config" in c:
        out = json.dumps({"auths": {"registry.digitalocean.com": {"auth": base64.b64encode(f"{DO_TOKEN}:{DO_TOKEN}".encode()).decode()}}})
    elif "account get" in c:
        out = json.dumps({"email": "ops@example.de", "status": "active"})
    elif " helm " in f" {c} " and "upgrade" in cmd:
        helm_beschreibung["text"] = cmd[cmd.index("--description") + 1] if "--description" in cmd else ""
    elif "helm" in c and "status" in cmd:
        out = json.dumps({"info": {"status": "deployed", "description": helm_beschreibung["text"]}, "version": 3})
    elif "create secret generic" in c:
        out = json.dumps({"kind": "Secret", "data": {".dockerconfigjson": "ZG9ja2VyY29uZmln"}})
    elif cmd[:2] == ["docker", "inspect"]:
        out = "registry.digitalocean.com/beispiel/web@sha256:abc"
    elif cmd[0] == "ssh" and "cat" in cmd[-1]:
        out = "v0.1.0\n---\n" + json.dumps({"Name": "web", "State": "running"})
    return subprocess.CompletedProcess(cmd, 0, out, "")


motor.AUSFUEHREN = fake
motor.SMOKE = lambda url: (smoke_ok["wert"], f"Smoke {url}: {'HTTP 200' if smoke_ok['wert'] else 'HTTP 503'}")

with wz.Sitzung(ausfuehren=fake) as s:
    s.geheim_merken(DO_TOKEN)
    s.env["DIGITALOCEAN_ACCESS_TOKEN"] = DO_TOKEN
    r = s.cli("doctl", ["account", "get", "-o", "json"])
    cmd = aufrufe[-1]["cmd"]
    assert cmd[:3] == ["docker", "run", "--rm"] and "digitalocean/doctl:2.10.0" in cmd and "/app/doctl" in cmd
    assert DO_TOKEN not in " ".join(cmd) and aufrufe[-1]["env"]["DIGITALOCEAN_ACCESS_TOKEN"] == DO_TOKEN
    assert ["-e", "DIGITALOCEAN_ACCESS_TOKEN"] == cmd[cmd.index("DIGITALOCEAN_ACCESS_TOKEN") - 1:cmd.index("DIGITALOCEAN_ACCESS_TOKEN") + 1]
    assert s.maskieren(f"x {DO_TOKEN} y") == "x ••• y"
    arbeit = s.dir
assert not arbeit.exists(), "Sitzungsverzeichnis bleibt liegen"
print("WERKZEUGE OK")

# ------------------------------------------------------------------ Bauen aus echtem Git-Repo (Tag wird gepusht)
tmp = Path(tempfile.mkdtemp())
subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(tmp / "origin.git")], check=True)
subprocess.run(["git", "clone", "-q", str(tmp / "origin.git"), str(tmp / "repo")], check=True, capture_output=True)
repo = tmp / "repo"
(repo / "Dockerfile").write_text("FROM scratch\n")
G = ["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t"]
subprocess.run([*G, "add", "."], check=True)
subprocess.run([*G, "commit", "-q", "-m", "Erste Fassung"], check=True)
subprocess.run([*G, "push", "-q", "origin", "HEAD:main"], check=True, capture_output=True)
subprocess.run([*G, "fetch", "-q", "origin"], check=True)
cfg = {"projects": [{"project": "SHOP", "path": str(repo)}]}
# Das Tag setzt release.tag_release – mit eigener Git-Identität
os.environ.update(GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")


@contextmanager
def fake_worktree(p, ref, name, branch=None):
    yield Path(p["path"])


motor.neue_versionen(cfg)
bau = motor.offen("SHOP", "bauen")
assert len(bau) == 1 and bau[0]["wer"] == "automatisch"
motor.neue_versionen(cfg)
assert len(motor.offen("SHOP", "bauen")) == 1, "doppelter Bau-Auftrag"
a = motor._nehmen()
ok, text = motor.ausfuehren(cfg, a, fake_worktree)
assert ok, text
info = motor.version_info("SHOP", "v0.1.0")
assert info and info["images"] == {"web": "registry.digitalocean.com/beispiel/web:0.1.0"}, info
builds = [x for x in aufrufe if x["cmd"][:2] == ["docker", "build"]]
assert builds and builds[-1]["cmd"][builds[-1]["cmd"].index("-f") + 1] == f"{repo}/Dockerfile"
push = [x for x in aufrufe if x["cmd"][:2] == ["docker", "push"]][-1]
assert push["env"]["DOCKER_CONFIG"].endswith("/docker") and DO_TOKEN not in " ".join(push["cmd"])
tags = subprocess.run(["git", "--git-dir", str(tmp / "origin.git"), "tag"], capture_output=True, text=True).stdout.split()
assert tags == ["v0.1.0"], tags
# Regel auto → dev beauftragt; staging (nach_vorstufe) und prod (knopf) noch nicht
dev = motor.offen("SHOP", "ausrollen")
assert [(x["stage"], x["version"]) for x in dev] == [("dev", "v0.1.0")], dev
motor.neue_versionen(cfg)
assert not motor.offen("SHOP", "bauen"), "gleicher Stand wird erneut gebaut"
print("BAUEN OK")

# ------------------------------------------------------------------ Ausrollen dev → staging automatisch → prod per Knopf
a = motor._nehmen()
ok, text = motor.ausfuehren(cfg, a, fake_worktree)
assert ok, text
z = motor.ziel_stand("SHOP", "dev", "do-dev")
assert z["zustand"] == "ok" and z["ist"] == "v0.1.0" and z["soll"] == "v0.1.0", z
helm = [x for x in aufrufe if "upgrade" in x["cmd"] and "--install" in x["cmd"]][-1]["cmd"]
assert "/quelle/deploy/helm/shop" in helm and "/quelle/deploy/helm/values-dev.yaml" in helm, helm
assert "image.repository=registry.digitalocean.com/beispiel/web" in helm and "image.tag=0.1.0" in helm
assert "--rollback-on-failure" in helm and "imagePullSecrets[0].name=rollout-registry" in helm
alle_argv = " ".join(" ".join(x["cmd"]) for x in aufrufe)
assert DO_TOKEN not in alle_argv and "CLUSTERTOKEN-geheim-123" not in alle_argv, "Geheimnis in argv"
log = Path(next(x for x in motor.auftraege(50) if x["id"] == a["id"])["log"]).read_text()
assert DO_TOKEN not in log and "CLUSTERTOKEN-geheim-123" not in log, "Geheimnis im Protokoll"
st = motor.offen("SHOP", "ausrollen")
assert [(x["stage"], x["quelle"]) for x in st] == [("staging", "Regel nach_vorstufe (dev grün)")], st
meldungen.clear()
ok, text = motor.ausfuehren(cfg, motor._nehmen(), fake_worktree)
assert ok, text
knopf = [b for _, b in meldungen if b]
assert knopf and knopf[0][0][0]["callback_data"] == "ro|SHOP|prod|v0.1.0", meldungen
assert not motor.offen("SHOP", "ausrollen"), "prod (knopf) wurde ohne Knopf beauftragt"
print("KETTE OK")

# ------------------------------------------------------------------ container-ssh (Hetzner) mit Zugang
geheim.setzen("hz", "hetzner", {"token": "hcloud-token-geheim-xyz"})
(repo / "deploy").mkdir(exist_ok=True)
a = motor.auftrag_anlegen("ausrollen", "SHOP", "prod", "v0.1.0", ziel="hetzner-vm", wer="Alex", quelle="Dashboard")
ok, text = motor.ausfuehren(cfg, motor._nehmen(), fake_worktree)
assert ok, text
ssh = [x for x in aufrufe if x["cmd"][0] in ("ssh", "scp")]
assert any("docker compose pull" in x["cmd"][-1] for x in ssh)
login = [x for x in ssh if "docker login" in x["cmd"][-1]][-1]
assert login["input"] == f"{DO_TOKEN}\n{DO_TOKEN}" and DO_TOKEN not in " ".join(login["cmd"]), "Registry-Anmeldung nicht über stdin"
assert all("-i" in x["cmd"] and "StrictHostKeyChecking=accept-new" in x["cmd"] for x in ssh)
assert "GEHEIMERSCHLUESSEL" not in " ".join(" ".join(x["cmd"]) for x in ssh)
assert motor.ziel_stand("SHOP", "prod", "hetzner-vm")["ist"] == "v0.1.0"
print("CONTAINER-SSH OK")

# ------------------------------------------------------------------ Neue Version, Smoke-Fehler → automatisch zurück
motor._version_merken("SHOP", {"version": "v0.2.0", "sha": "x", "images": {"web": "registry.digitalocean.com/beispiel/web:0.2.0"}})
reg.ziel_setzen("SHOP", "dev", {**do_ziel("do-dev"), "smoke": "https://dev.example/health"}, wer="Alex")
smoke_ok["wert"] = False
ok, text = motor.ausfuehren(cfg, motor.auftrag_anlegen("ausrollen", "SHOP", "dev", "v0.2.0", wer="Alex") and motor._nehmen(),
                            fake_worktree)
assert not ok and "zurück auf v0.1.0" in text, text
z = motor.ziel_stand("SHOP", "dev", "do-dev")
assert z["ist"] == "v0.1.0" and z["zustand"] == "fehler", z
assert not motor.offen("SHOP", "ausrollen"), "nach Fehler wurde die nächste Stage beauftragt"
smoke_ok["wert"] = True
ok, text = motor.ausfuehren(cfg, motor.auftrag_anlegen("ausrollen", "SHOP", "dev", "v0.2.0", wer="Alex") and motor._nehmen(),
                            fake_worktree)
assert ok and motor.ziel_stand("SHOP", "dev", "do-dev")["vorher"] == ["v0.1.0"]
motor._nehmen() and None          # staging (nach_vorstufe) aus der Liste nehmen – hier nicht gebraucht
# Rollback: zurück auf v0.1.0, vorher-Liste schrumpft
ok, text = motor.ausfuehren(cfg, motor.auftrag_anlegen("rollback", "SHOP", "dev", wer="Alex") and motor._nehmen(), fake_worktree)
assert ok, text
z = motor.ziel_stand("SHOP", "dev", "do-dev")
assert z["ist"] == "v0.1.0" and z["vorher"] == [], z
print("SMOKE/ROLLBACK OK")

# ------------------------------------------------------------------ Status: Abweichung erkennen
helm_beschreibung["text"] = "rollout v0.0.9"           # jemand hat von Hand etwas anderes ausgerollt
meldungen.clear()
ok, text = motor.ausfuehren(cfg, motor.auftrag_anlegen("status", "SHOP", wer="automatisch") and motor._nehmen(), fake_worktree)
assert ok, text
z = motor.ziel_stand("SHOP", "dev", "do-dev")
assert z["abweichung"] is True and z["ist"] == "v0.0.9" and z["soll"] == "v0.1.0", z
assert any("weicht" in t for t, _ in meldungen)
assert motor.ziel_stand("SHOP", "prod", "hetzner-vm")["ist"] == "v0.1.0"
print("STATUS OK")

# ------------------------------------------------------------------ Zugang prüfen
ok, text = motor.ausfuehren(cfg, motor.auftrag_anlegen("pruefen", zugang="do-beispiel", wer="x", sofort=True))
assert ok and "ops@example.de" in text and geheim.meta("do-beispiel")["pruef_ok"] is True
aufrufe_alt = len(aufrufe)
ok, text = motor.ausfuehren(cfg, motor.auftrag_anlegen("erkunden", zugang="do-beispiel", wer="x", sofort=True))
assert ok and set(json.loads(text)) == {"kubernetes_cluster", "registry", "apps", "droplets"}, text
assert all("list" in " ".join(x["cmd"]) or "registry get" in " ".join(x["cmd"]) for x in aufrufe[aufrufe_alt:])
print("PRÜFEN OK")

# ------------------------------------------------------------------ Laufzeiten: Versionen aus Image, ECS-Taskdefinition
assert lz.version_aus_image("europe-west3-docker.pkg.dev/p/r/web:1.4.0@sha256:ab") == "v1.4.0"
assert lz.version_aus_image("localhost:5000/web") is None
ecs = []


def fake_ecs(cmd, **kw):
    ecs.append(cmd)
    c = " ".join(cmd)
    if "describe-services" in c:
        return subprocess.CompletedProcess(cmd, 0, json.dumps({"services": [{"taskDefinition": "arn:td/web:3", "runningCount": 2, "desiredCount": 2}]}), "")
    if "describe-task-definition" in c:
        return subprocess.CompletedProcess(cmd, 0, json.dumps({"taskDefinition": {"family": "web", "revision": 3, "status": "ACTIVE",
            "taskDefinitionArn": "arn:td/web:3", "containerDefinitions": [{"name": "web", "image": "x/web:0.1.0"}]}}), "")
    if "register-task-definition" in c:
        return subprocess.CompletedProcess(cmd, 0, json.dumps({"taskDefinition": {"taskDefinitionArn": "arn:td/web:4"}}), "")
    return subprocess.CompletedProcess(cmd, 0, "{}", "")


with wz.Sitzung(ausfuehren=fake_ecs) as s:
    ctx = lz.Ctx(s, "SHOP", "prod", {"id": "ecs", "parameter": {"cluster": "c", "dienst": "web", "container": {"web": "web"}}},
                 None, None, "v0.2.0", {"web": "acc.dkr.ecr.eu-central-1.amazonaws.com/web:0.2.0"})
    lz.hole("aws-ecs").ausrollen(ctx)
    td = json.loads((s.dir / "td.json").read_text())
    assert td["containerDefinitions"][0]["image"].endswith("web:0.2.0") and "revision" not in td and "taskDefinitionArn" not in td
    assert any("update-service" in " ".join(c) and "arn:td/web:4" in c for c in ecs)
print("LAUFZEITEN OK")

# ------------------------------------------------------------------ CLI (JSON rein/raus)
import rollout_cli as cli
alt_stdin, alt_stdout = sys.stdin, sys.stdout
sys.stdin = io.StringIO(json.dumps({"name": "gcp-prod", "typ": "gcp", "werte": {
    "service_account_json": json.dumps({"type": "service_account", "private_key": "PK-geheim-0123456789"}), "projekt": "p1"}}))
sys.stdout = io.StringIO()
code = cli.lauf(["geheimnis-setzen", "--wer", "Alex"])
out = json.loads(sys.stdout.getvalue())
sys.stdin, sys.stdout = alt_stdin, alt_stdout
assert code == 0 and out["ok"] and "PK-geheim" not in json.dumps(out), out
assert motor.offen(art="pruefen")[0]["zugang"] == "gcp-prod", "nach dem Hinterlegen wird geprüft"
sys.stdout = io.StringIO()
cli.lauf(["auftrag", "ausrollen", "--projekt", "SHOP", "--stage", "prod", "--version", "v9.9.9"])
out = json.loads(sys.stdout.getvalue())
sys.stdout = alt_stdout
assert out["ok"] is False and "nicht gebaut" in out["fehler"], out
sys.stdout = io.StringIO()
cli.lauf(["uebersicht"])
out = json.loads(sys.stdout.getvalue())
sys.stdout = alt_stdout
assert out["ok"] and "SHOP" in out["projekte"] and out["projekte"]["SHOP"]["stand"]["dev"]["do-dev"]["ist"] == "v0.0.9"
assert DO_TOKEN not in json.dumps(out) and "GEHEIMERSCHLUESSEL" not in json.dumps(out)
print("CLI OK")
print("ALLE TESTS OK")
