"""Rollout: Anbieter-CLIs ausführen (doctl, hcloud, aws, az, gcloud, kubectl/helm, docker, ssh).

Die CLIs laufen standardmäßig als gepinnte Container-Images: auf dem Host wird nichts installiert, jede Version ist
festgelegt, und ein Lauf sieht nur die Zugangsdaten, die ihm diese Sitzung mitgibt. Ist eine CLI lokal installiert
und ROLLOUT_WERKZEUGE=lokal (oder auto) gesetzt, wird sie direkt genutzt.

Eine Sitzung ist ein eigenes, privates Arbeitsverzeichnis (0700) mit HOME, kubeconfig, Docker-Konfiguration usw.
Es wird nach dem Auftrag gelöscht. Zugangsdaten gehen nur über Umgebungsvariablen (nie über die Kommandozeile)
oder Dateien in der Sitzung hinein, und jede Ausgabe wird vor dem Protokollieren maskiert.
"""
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

# Pfad der CLI im Image und lokaler Programmname. Images gepinnt (Stand 26.11.2026).
KATALOG = {
    "doctl":   {"image": "digitalocean/doctl:2.10.0", "programm": "doctl", "im_image": "/app/doctl", "anbieter": "DigitalOcean"},
    "hcloud":  {"image": "hetznercloud/cli:v1.70.1", "programm": "hcloud", "anbieter": "Hetzner"},
    "aws":     {"image": "amazon/aws-cli:2.42.2", "programm": "aws", "anbieter": "AWS"},
    "az":      {"image": "mcr.microsoft.com/azure-cli:2.93.0-azurelinux3.0", "programm": "az", "anbieter": "Azure"},
    "gcloud":  {"image": "gcr.io/google.com/cloudsdktool/google-cloud-cli:593.0.0-alpine", "programm": "gcloud",
                "anbieter": "Google Cloud"},
    "kubectl": {"image": "alpine/k8s:1.36.5", "programm": "kubectl", "anbieter": "Kubernetes"},
    "helm":    {"image": "alpine/k8s:1.36.5", "programm": "helm", "anbieter": "Kubernetes"},
}
ARBEIT = "/arbeit"          # Sitzungsverzeichnis im Container
QUELLE = "/quelle"          # Arbeitskopie des Repos im Container (nur lesend)


class WerkzeugFehler(RuntimeError):
    pass


class Ergebnis:
    def __init__(self, rc, out, err):
        self.rc, self.out, self.err = rc, out, err

    @property
    def ok(self):
        return self.rc == 0

    def json(self):
        try:
            return json.loads(self.out or "null")
        except ValueError as e:
            raise WerkzeugFehler(f"keine gültige JSON-Ausgabe: {self.out[:300]}") from e

    def text(self):
        return ((self.out or "") + ("\n" + self.err if self.err else "")).strip()


def modus():
    return os.environ.get("ROLLOUT_WERKZEUGE", "auto")      # auto | container | lokal


def lokal_vorhanden(werkzeug):
    return shutil.which(KATALOG[werkzeug]["programm"]) is not None


def image_vorhanden(werkzeug, ausfuehren=subprocess.run):
    r = ausfuehren(["docker", "image", "inspect", KATALOG[werkzeug]["image"]], capture_output=True, text=True)
    return r.returncode == 0


def bestand(ausfuehren=subprocess.run):
    """Welche CLI ist wie verfügbar (für Dashboard und Guide)."""
    out = {}
    for name, k in KATALOG.items():
        lok = lokal_vorhanden(name)
        img = image_vorhanden(name, ausfuehren)
        out[name] = {"anbieter": k["anbieter"], "image": k["image"], "lokal": lok, "image_geladen": img,
                     "bereit": lok or img or bool(shutil.which("docker"))}
    return out


class Sitzung:
    """Privates Arbeitsverzeichnis für einen Auftrag. Platzhalter {arbeit} und {quelle} in Argumenten, Umgebung und
    Dateiinhalten werden je nach Ausführungsart (Container oder lokal) ersetzt."""

    def __init__(self, quelle=None, ausfuehren=subprocess.run, protokoll=None):
        self.dir = Path(tempfile.mkdtemp(prefix="rollout-"))
        os.chmod(self.dir, 0o700)
        (self.dir / "home").mkdir()
        self.quelle = Path(quelle) if quelle else None
        self.ausfuehren = ausfuehren
        self.protokoll = protokoll or (lambda text: None)
        self.geheim = set()                 # Werte, die nie in einer Ausgabe erscheinen dürfen
        self.env = {}                       # gilt für alle Aufrufe dieser Sitzung (z. B. Zugang des Anbieters)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.schliessen()

    def schliessen(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    # -------------------------------------------------------------- Geheimnisse

    def geheim_merken(self, *werte):
        for w in werte:
            if isinstance(w, str) and len(w) >= 6:
                self.geheim.add(w)
                self.geheim.update(x for x in w.splitlines() if len(x.strip()) >= 12)

    def maskieren(self, text):
        text = text or ""
        for w in sorted(self.geheim, key=len, reverse=True):
            text = text.replace(w, "•••")
        return text

    # -------------------------------------------------------------- Dateien

    def datei(self, name, inhalt, modus=0o600):
        """Legt eine Datei in der Sitzung an. Rückgabe: Platzhalterpfad {arbeit}/name."""
        p = self.dir / name
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, modus), "w") as f:
            f.write(inhalt)
        return f"{{arbeit}}/{name}"

    def lesen(self, name):
        return (self.dir / name).read_text()

    def host_pfad(self, platzhalter):
        return self._ersetzen(platzhalter, lokal=True)

    def _ersetzen(self, s, lokal):
        if not isinstance(s, str):
            return s
        s = s.replace("{arbeit}", str(self.dir) if lokal else ARBEIT)
        if self.quelle:
            s = s.replace("{quelle}", str(self.quelle) if lokal else QUELLE)
        return s

    # -------------------------------------------------------------- Ausführen

    def cli(self, werkzeug, args, env=None, eingabe=None, zeitlimit=900, erwartet_ok=True, still=False):
        """still=True: Ausgabe enthält Zugangsdaten (Token, kubeconfig) – nie protokollieren."""
        if werkzeug not in KATALOG:
            raise WerkzeugFehler(f"unbekanntes Werkzeug {werkzeug}")
        lokal = modus() == "lokal" or (modus() == "auto" and lokal_vorhanden(werkzeug))
        umgebung = {**self.env, **(env or {})}
        if lokal:
            # Eigenes HOME je Sitzung: CLIs schreiben Anmeldungen sonst in das HOME des Agenten
            u = {**_basis_env(), "HOME": str(self.dir / "home")}
            u.update({k: self._ersetzen(v, True) for k, v in umgebung.items()})
            cmd = [KATALOG[werkzeug]["programm"], *[self._ersetzen(a, True) for a in args]]
        else:
            u = {**_basis_env()}
            u.update({k: self._ersetzen(v, False) for k, v in umgebung.items()})
            cmd = ["docker", "run", "--rm", "-i", "--network", "host", "--user", f"{os.getuid()}:{os.getgid()}",
                   "-v", f"{self.dir}:{ARBEIT}", "-e", f"HOME={ARBEIT}/home", "-e", "USER=rollout", "-w", ARBEIT]
            if self.quelle:
                cmd += ["-v", f"{self.quelle}:{QUELLE}:ro"]
            for k in umgebung:
                cmd += ["-e", k]                    # nur der Name: der Wert kommt aus der Umgebung, nicht aus argv
            cmd += ["--entrypoint", KATALOG[werkzeug].get("im_image") or KATALOG[werkzeug]["programm"], KATALOG[werkzeug]["image"],
                    *[self._ersetzen(a, False) for a in args]]
        return self._lauf(cmd, u, eingabe, zeitlimit, erwartet_ok, anzeige=f"{werkzeug} {' '.join(map(str, args))}",
                         still=still)

    def befehl(self, cmd, env=None, eingabe=None, zeitlimit=900, erwartet_ok=True, cwd=None, still=False):
        """Programm auf dem Host (docker, ssh, scp, Repo-Skripte)."""
        u = {**_basis_env(), **{k: self._ersetzen(v, True) for k, v in {**self.env, **(env or {})}.items()}}
        u.setdefault("HOME", str(self.dir / "home"))
        cmd = [self._ersetzen(a, True) for a in cmd]
        return self._lauf(cmd, u, eingabe, zeitlimit, erwartet_ok, anzeige=" ".join(map(str, cmd)), cwd=cwd, still=still)

    def _lauf(self, cmd, env, eingabe, zeitlimit, erwartet_ok, anzeige, cwd=None, still=False):
        self.protokoll(f"$ {self.maskieren(anzeige)[:400]}")
        try:
            r = self.ausfuehren(cmd, input=eingabe, capture_output=True, text=True, env=env, timeout=zeitlimit,
                                cwd=str(cwd) if cwd else str(self.dir))
        except subprocess.TimeoutExpired:
            raise WerkzeugFehler(f"Zeitlimit ({zeitlimit} s) überschritten: {self.maskieren(anzeige)[:200]}")
        except FileNotFoundError as e:
            raise WerkzeugFehler(f"Programm fehlt: {e.filename}")
        if still:
            # Rohausgabe nur an den Aufrufer (der merkt sich das Token als geheim); Fehlertext nur aus stderr
            e = Ergebnis(r.returncode, r.stdout, self.maskieren(r.stderr))
            self.protokoll(f"(Ausgabe enthält Zugangsdaten – nicht protokolliert, Exit {r.returncode})")
            if erwartet_ok and not e.ok:
                raise WerkzeugFehler(f"{self.maskieren(anzeige)[:200]} → Exit {e.rc}: {e.err[-800:]}")
            return e
        e = Ergebnis(r.returncode, self.maskieren(r.stdout), self.maskieren(r.stderr))
        if e.text():
            self.protokoll(e.text()[-4000:])
        if erwartet_ok and not e.ok:
            raise WerkzeugFehler(f"{self.maskieren(anzeige)[:200]} → Exit {e.rc}: {e.text()[-800:]}")
        return e


def _basis_env():
    """Nur das Nötigste aus der Umgebung des Dispatchers – keine fremden Schlüssel vererben."""
    keep = ("PATH", "LANG", "LC_ALL", "TZ", "DOCKER_HOST", "SSL_CERT_FILE", "ROLLOUT_WERKZEUGE")
    return {k: v for k, v in os.environ.items() if k in keep}
