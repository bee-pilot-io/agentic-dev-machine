#!/usr/bin/env python3
"""Rollout-Verwaltung auf der Kommandozeile – gemeinsamer Zugang für Dashboard, KI-Guide und Menschen.

Läuft immer als Benutzer agent (dem gehören Zustand und Zugangsdaten); von admin aus startet sich das Skript über
sudo selbst neu. Ausgabe immer JSON: {"ok": true, ...} oder {"ok": false, "fehler": "..."}.
Komplexe Eingaben (Projekt, Ziel, Geheimnis) kommen als JSON oder YAML über stdin.

  rollout uebersicht                                 alles für das Dashboard
  rollout katalog                                    Anbieter, Laufzeiten, Zugangstypen, Regeln (für den Guide)
  rollout werkzeuge                                  welche CLIs bereit sind (Image geladen / lokal)
  rollout werkzeuge-laden                            alle CLI-Images laden (docker pull)
  rollout projekt-setzen NAME            < cfg       Projekt anlegen/ersetzen (Kette, Stages, Ziele, Artefakte, Registry)
  rollout projekt-zeigen NAME
  rollout projekt-loeschen NAME
  rollout stage-setzen NAME STAGE [--position N] < {regel, ziele, …}
  rollout stage-loeschen NAME STAGE
  rollout kette-setzen NAME dev,staging,prod         Reihenfolge ändern
  rollout sperren NAME STAGE an|aus [--grund TEXT]
  rollout ziel-setzen NAME STAGE         < ziel
  rollout ziel-loeschen NAME STAGE ZIEL
  rollout geheimnis-anfordern NAME TYP [--zweck TEXT]   Dashboard zeigt ein Formular dafür
  rollout geheimnis-setzen               < {name, typ, werte}
  rollout geheimnis-status NAME
  rollout geheimnis-loeschen NAME
  rollout auftrag ART [--projekt P] [--stage S] [--version V] [--ziel Z] [--zugang G]
                                                     ART: bauen | ausrollen | rollback | status | pruefen | vorschau
  rollout auftrag-status ID
  rollout pruefen ZUGANG                             Zugang sofort prüfen (lesend) und Ergebnis ausgeben
  rollout erkunden ZUGANG                            lesend: Cluster, Registries, Apps, Server beim Anbieter auflisten
  rollout version-vorschlag NAME                     nächste Version aus den Commits seit dem letzten Tag
  rollout verlauf [--projekt P] [-n 50]

Optionen für alle: --wer NAME (wird im Verlauf vermerkt), --quelle TEXT
"""
import argparse
import getpass
import json
import re
import os
import sys
from pathlib import Path

HIER = Path(__file__).resolve().parent


def _als_agent():
    """Von admin (Monitor, Guide) aus: als agent neu starten – Zustand und Zugangsdaten gehören agent."""
    if os.environ.get("ROLLOUT_KEIN_SUDO") or getpass.getuser() == "agent":
        return
    ziel = Path("/home/agent/agent-host/rollout_cli.py")
    skript = ziel if ziel.exists() else Path(__file__).resolve()
    weiter = {k: os.environ[k] for k in ("ROLLOUT_WER", "ROLLOUT_QUELLE") if os.environ.get(k)}
    cmd = ["sudo", "-n", "-u", "agent", "-H", "env", *[f"{k}={v}" for k, v in weiter.items()], "/usr/bin/python3",
           str(skript), *sys.argv[1:]]
    os.execvp("sudo", cmd)


def _stdin():
    import yaml
    text = sys.stdin.read()
    if not text.strip():
        raise ValueError("Eingabe über stdin fehlt (JSON oder YAML)")
    return yaml.safe_load(text)


def _cfg():
    from hostlib import load_config
    try:
        return load_config()
    except Exception:
        return {"projects": []}


def main(argv=None):
    sys.path.insert(0, str(HIER))
    ap = argparse.ArgumentParser(prog="rollout", add_help=True)
    ap.add_argument("befehl")
    ap.add_argument("args", nargs="*")
    ap.add_argument("--wer", default=os.environ.get("ROLLOUT_WER") or getpass.getuser())
    ap.add_argument("--quelle", default=os.environ.get("ROLLOUT_QUELLE") or "CLI")
    for o in ("projekt", "stage", "version", "ziel", "zugang", "grund", "zweck", "position", "ref"):
        ap.add_argument(f"--{o}")
    ap.add_argument("-n", type=int, default=50)
    a = ap.parse_args(argv)

    import rollout_geheim as geheim
    import rollout_motor as motor
    import rollout_register as reg
    import rollout_werkzeuge as wz

    b, x, wer = a.befehl, a.args, a.wer

    def arg(i, name):
        if len(x) <= i:
            raise ValueError(f"{name} fehlt")
        return x[i]

    if b == "uebersicht":
        return motor.uebersicht(_cfg())
    if b == "katalog":
        return {"katalog": reg.katalog()}
    if b == "werkzeuge":
        return {"werkzeuge": wz.bestand()}
    if b == "werkzeuge-laden":
        import subprocess
        out = {}
        for n, k in wz.KATALOG.items():
            r = subprocess.run(["docker", "pull", "-q", k["image"]], capture_output=True, text=True)
            out[n] = "ok" if r.returncode == 0 else r.stderr.strip()[-200:]
        return {"werkzeuge": out}
    if b == "projekt-setzen":
        return {"projekt": reg.projekt_setzen(arg(0, "Projekt"), _stdin(), wer)}
    if b == "projekt-zeigen":
        return {"projekt": reg.projekt(arg(0, "Projekt")), "stand": motor.stand(x[0]), "versionen": motor.versionen(x[0])[:10]}
    if b == "projekt-loeschen":
        reg.projekt_loeschen(arg(0, "Projekt"), wer)
        return {}
    if b == "stage-setzen":
        return {"projekt": reg.stage_setzen(arg(0, "Projekt"), arg(1, "Stage"), _stdin(), wer, a.position)}
    if b == "stage-loeschen":
        return {"projekt": reg.stage_loeschen(arg(0, "Projekt"), arg(1, "Stage"), wer)}
    if b == "kette-setzen":
        return {"projekt": reg.kette_setzen(arg(0, "Projekt"), [s.strip() for s in arg(1, "Kette").split(",") if s.strip()], wer)}
    if b == "sperren":
        an = arg(2, "an|aus")
        if an not in ("an", "aus"):
            raise ValueError("an oder aus")
        return {"projekt": reg.sperren(arg(0, "Projekt"), arg(1, "Stage"), an == "an", a.grund or "", wer)}
    if b == "ziel-setzen":
        return {"projekt": reg.ziel_setzen(arg(0, "Projekt"), arg(1, "Stage"), _stdin(), wer)}
    if b == "ziel-loeschen":
        return {"projekt": reg.ziel_loeschen(arg(0, "Projekt"), arg(1, "Stage"), arg(2, "Ziel"), wer)}
    if b == "geheimnis-anfordern":
        geheim.anfordern(arg(0, "Name"), arg(1, "Typ"), a.zweck or "", wer)
        reg.verlauf("zugang_angefordert", wer, zugang=x[0], typ=x[1])
        return {"hinweis": "Im Dashboard (Kachel Rollout → Zugänge) erscheint jetzt ein Formular dafür."}
    if b == "geheimnis-setzen":
        d = _stdin()
        m = geheim.setzen(d.get("name"), d.get("typ"), d.get("werte") or {}, wer)
        reg.verlauf("zugang_gesetzt", wer, zugang=d.get("name"), typ=d.get("typ"))
        motor.auftrag_anlegen("pruefen", zugang=d.get("name"), wer=wer, quelle="nach dem Hinterlegen")
        return {"geheimnis": m}
    if b == "geheimnis-status":
        n = arg(0, "Name")
        return {"geheimnis": geheim.meta(n), "angefordert": geheim.liste()["anfragen"].get(n)}
    if b == "geheimnis-loeschen":
        geheim.loeschen(arg(0, "Name"))
        reg.verlauf("zugang_geloescht", wer, zugang=x[0])
        return {}
    if b == "auftrag":
        return {"auftrag": motor.auftrag_anlegen(arg(0, "Art"), a.projekt, a.stage, a.version, a.ziel, a.zugang,
                                                 wer=wer, quelle=a.quelle)}
    if b == "auftrag-status":
        n = arg(0, "ID")
        t = next((y for y in motor.auftraege(400) if y["id"] == n), None)
        if not t:
            raise ValueError("Auftrag nicht gefunden")
        return {"auftrag": t}
    if b == "pruefen":
        ok, text = motor.ausfuehren(_cfg(), motor.auftrag_anlegen("pruefen", zugang=arg(0, "Zugang"), wer=wer,
                                                                  quelle=a.quelle, sofort=True))
        return {"pruef_ok": ok, "text": text}
    if b == "erkunden":
        ok, text = motor.ausfuehren(_cfg(), motor.auftrag_anlegen("erkunden", zugang=arg(0, "Zugang"), wer=wer,
                                                                  quelle=a.quelle, sofort=True))
        if not ok:
            raise ValueError(text)
        return {"ressourcen": json.loads(text)}
    if b == "version-vorschlag":
        v, sha, text = motor.version_vorschlag(_cfg(), arg(0, "Projekt"))
        return {"version": v, "sha": sha, "aenderungen": text}
    if b in ("lokal-status", "lokal-env", "lokal-env-setzen", "lokal-start", "lokal-start-intern", "lokal-stop"):
        import lokal
        if b == "lokal-status":
            return {"lokal": lokal.status(_cfg())}
        if b == "lokal-env":
            return lokal.env_liste(arg(0, "Projekt"), _cfg())
        if b == "lokal-env-setzen":
            return {"geaendert": lokal.env_setzen(arg(0, "Projekt"), _stdin(), _cfg())}
        if b == "lokal-stop":
            return lokal.stoppen(arg(0, "Projekt"), _cfg())
        if b == "lokal-start-intern":          # läuft abgekoppelt (npm ci kann Minuten dauern)
            try:
                return lokal.starten(arg(0, "Projekt"), a.ref or "origin/main", _cfg())
            except Exception as e:
                lokal.LOG_DIR.mkdir(parents=True, exist_ok=True)
                with open(lokal.LOG_DIR / f"{x[0]}.log", "a") as out:
                    out.write(f"✗ Start fehlgeschlagen: {e}\n")
                raise
        # lokal-start: Prüfen und abgekoppelt starten, sofort antworten
        import subprocess
        lokal._projekt(arg(0, "Projekt"), _cfg())
        subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "lokal-start-intern", x[0], "--ref", a.ref or "origin/main",
                          "--wer", wer], start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)
        return {"hinweis": f"{x[0]} wird gestartet – Fortschritt in der Konsole"}
    if b == "hosting-auftrag":          # Ausrollen über die hosting.yaml (ohne Rollout-Einrichtung)
        import release
        ok, text = release.auftrag_annehmen(arg(0, "Art"), arg(1, "Projekt"), a.version, wer=wer, cfg=_cfg())
        if not ok:
            raise ValueError(re.sub(r"<[^>]+>", "", text))
        return {"hinweis": re.sub(r"<[^>]+>", "", text)}
    if b == "verlauf":
        return {"verlauf": reg.verlauf_lesen(a.n, a.projekt)}
    raise ValueError(f"unbekannter Befehl {b} (rollout --help)")


def lauf(argv=None):
    if argv is None:
        _als_agent()
    try:
        out = {"ok": True, **(main(argv) or {})}
        code = 0
    except SystemExit:
        raise
    except Exception as e:
        out, code = {"ok": False, "fehler": str(e)[:1000]}, 1
    print(json.dumps(out, ensure_ascii=False, default=str))
    return code


if __name__ == "__main__":
    sys.exit(lauf())
