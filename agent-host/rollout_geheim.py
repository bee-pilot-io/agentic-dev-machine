"""Rollout: Zugangsdaten der Anbieter (API-Tokens, Dienstkonten, kubeconfig, SSH-Schlüssel).

* Werte liegen verschlüsselt (Fernet) in ~/agent-host/geheim/rollout/<name>.enc, Verzeichnis 0700, Dateien 0600,
  Schlüssel in ~/agent-host/geheim/rollout/.schluessel. Nur der Benutzer agent kann sie lesen.
* Nach außen (Dashboard, Guide, Verlauf, Telegram) gehen nur Name, Typ, Feldnamen und Prüfergebnis – nie ein Wert.
* Eingegeben werden Werte nur über das Formular im Dashboard (oder per stdin der CLI), nie über einen Chat.
* Ein Guide kann ein Geheimnis „anfordern“: Dann zeigt das Dashboard ein Eingabeformular, bis es hinterlegt ist.
"""
import json
import os
import re
from datetime import datetime

from hostlib import BASE, locked_json, read_json

VERZ = BASE / "geheim" / "rollout"
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,40}$")

# Typen und Felder. geheim=True: Wert wird maskiert und nie angezeigt. pflicht=False: optional.
TYPEN = {
    "digitalocean": {"titel": "DigitalOcean API-Token", "felder": [
        {"name": "token", "titel": "API-Token (Lesen + Schreiben)", "geheim": True}]},
    "hetzner": {"titel": "Hetzner Cloud API-Token", "felder": [
        {"name": "token", "titel": "API-Token (Projekt, Lesen + Schreiben)", "geheim": True}]},
    "aws": {"titel": "AWS Zugriffsschlüssel", "felder": [
        {"name": "access_key_id", "titel": "Access Key ID"},
        {"name": "secret_access_key", "titel": "Secret Access Key", "geheim": True},
        {"name": "region", "titel": "Standard-Region (z. B. eu-central-1)"},
        {"name": "session_token", "titel": "Session-Token (nur bei temporären Schlüsseln)", "geheim": True, "pflicht": False}]},
    "azure": {"titel": "Azure Service Principal", "felder": [
        {"name": "tenant_id", "titel": "Tenant-ID"},
        {"name": "client_id", "titel": "Client-ID (App-ID)"},
        {"name": "client_secret", "titel": "Client-Secret", "geheim": True},
        {"name": "subscription_id", "titel": "Subscription-ID"}]},
    "gcp": {"titel": "Google Cloud Dienstkonto", "felder": [
        {"name": "service_account_json", "titel": "Schlüsseldatei des Dienstkontos (JSON)", "geheim": True, "mehrzeilig": True},
        {"name": "projekt", "titel": "Projekt-ID"}]},
    "kubeconfig": {"titel": "kubeconfig (beliebiger Cluster)", "felder": [
        {"name": "kubeconfig", "titel": "kubeconfig (YAML)", "geheim": True, "mehrzeilig": True}]},
    "ssh": {"titel": "SSH-Zugang (Server mit Docker)", "felder": [
        {"name": "private_key", "titel": "Privater Schlüssel (OpenSSH)", "geheim": True, "mehrzeilig": True},
        {"name": "known_hosts", "titel": "known_hosts-Zeilen (leer = beim ersten Kontakt übernehmen)", "pflicht": False,
         "mehrzeilig": True}]},
    "registry": {"titel": "Container-Registry (Benutzer/Passwort)", "felder": [
        {"name": "server", "titel": "Server (z. B. ghcr.io)"},
        {"name": "benutzer", "titel": "Benutzer"},
        {"name": "passwort", "titel": "Passwort oder Token", "geheim": True}]},
}


class GeheimFehler(ValueError):
    pass


def _jetzt():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _verz():
    VERZ.mkdir(parents=True, exist_ok=True)
    os.chmod(VERZ.parent, 0o700)
    os.chmod(VERZ, 0o700)
    return VERZ


def _fernet():
    from cryptography.fernet import Fernet
    k = _verz() / ".schluessel"
    if not k.exists():
        fd = os.open(k, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(Fernet.generate_key())
    return Fernet(k.read_bytes().strip())


def pruefe_name(name):
    if not NAME_RE.match(name or ""):
        raise GeheimFehler("Name: 2–41 Zeichen, nur a–z, 0–9 und Bindestrich, z. B. do-beispiel")
    return name


def setzen(name, typ, werte, wer="?"):
    pruefe_name(name)
    if typ not in TYPEN:
        raise GeheimFehler(f"unbekannter Typ {typ}")
    sauber = {}
    for f in TYPEN[typ]["felder"]:
        v = str((werte or {}).get(f["name"]) or "").strip()
        if not v and f.get("pflicht", True):
            raise GeheimFehler(f"Feld „{f['titel']}“ fehlt")
        if v:
            sauber[f["name"]] = v
    if typ == "gcp":
        try:
            sa = json.loads(sauber["service_account_json"])
        except ValueError:
            raise GeheimFehler("Die Schlüsseldatei ist kein gültiges JSON")
        if sa.get("type") != "service_account":
            raise GeheimFehler("Die Schlüsseldatei gehört nicht zu einem Dienstkonto (type ≠ service_account)")
    if typ == "ssh" and "PRIVATE KEY" not in sauber["private_key"]:
        raise GeheimFehler("Das ist kein privater SSH-Schlüssel (-----BEGIN … PRIVATE KEY-----)")
    if typ == "ssh" and not sauber["private_key"].endswith("\n"):
        sauber["private_key"] += "\n"            # ssh verweigert Schlüsseldateien ohne abschließenden Zeilenumbruch
    p = _verz() / f"{name}.enc"
    tmp = p.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(_fernet().encrypt(json.dumps(sauber).encode()))
    os.replace(tmp, p)
    with locked_json("rollout_geheim") as m:
        alt = m.setdefault("liste", {}).get(name) or {}
        m["liste"][name] = {"typ": typ, "felder": sorted(sauber), "angelegt": alt.get("angelegt") or _jetzt(),
                            "geaendert": _jetzt(), "von": wer, "geprueft": None, "pruef_ok": None, "pruef_text": ""}
        (m.setdefault("anfragen", {})).pop(name, None)
    return meta(name)


def lesen(name):
    """Nur für die Ausführung (Anbieter-Bausteine). Nie ausgeben."""
    p = VERZ / f"{pruefe_name(name)}.enc"
    if not p.exists():
        raise GeheimFehler(f"Zugang „{name}“ ist nicht hinterlegt")
    werte = json.loads(_fernet().decrypt(p.read_bytes()))
    return {"name": name, "typ": (meta(name) or {}).get("typ"), **werte}


def meta(name):
    return (read_json("rollout_geheim").get("liste") or {}).get(name)


def liste():
    m = read_json("rollout_geheim")
    return {"liste": m.get("liste") or {}, "anfragen": m.get("anfragen") or {}}


def loeschen(name):
    pruefe_name(name)
    (VERZ / f"{name}.enc").unlink(missing_ok=True)
    with locked_json("rollout_geheim") as m:
        (m.setdefault("liste", {})).pop(name, None)
        (m.setdefault("anfragen", {})).pop(name, None)


def anfordern(name, typ, zweck="", wer="?"):
    """Guide/Agent bittet um ein Geheimnis: Das Dashboard zeigt dafür ein Formular."""
    pruefe_name(name)
    if typ not in TYPEN:
        raise GeheimFehler(f"unbekannter Typ {typ}")
    with locked_json("rollout_geheim") as m:
        m.setdefault("anfragen", {})[name] = {"typ": typ, "zweck": zweck[:300], "von": wer, "am": _jetzt()}


def pruefung_merken(name, ok, text):
    with locked_json("rollout_geheim") as m:
        e = (m.setdefault("liste", {})).get(name)
        if e:
            e.update(geprueft=_jetzt(), pruef_ok=bool(ok), pruef_text=str(text)[:300])
