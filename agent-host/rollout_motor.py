"""Rollout: Aufträge ausführen – bauen, ausrollen, zurückrollen, Status abfragen, Zugang prüfen, Vorschau.

* Aufträge kommen aus Dashboard, Telegram, Guide/CLI oder automatisch (Stage-Regeln) und stehen in
  state/rollout_auftraege.json. Ein eigener Arbeiter-Thread im Dispatcher arbeitet sie nacheinander ab
  (Agenten-Jobs laufen weiter).
* Einmal bauen, dann weiterreichen: Eine Version ist ein Satz Images mit festem Tag; jede Stage bekommt dieselben.
* Ist-Stand je Ziel wird regelmäßig beim Hoster abgefragt (status). Weicht er vom Soll ab, meldet das Dashboard eine
  Abweichung.
"""
import json
import os
import re
import subprocess
import threading
import time
import uuid
from contextlib import contextmanager, nullcontext
from datetime import datetime
from pathlib import Path

import rollout_anbieter as anb
import rollout_geheim as geheim
import rollout_laufzeiten as lz
import rollout_register as reg
from i18n import N_, tr
from hostlib import LOG_DIR, esc, locked_json, log, notify, projekt_kontext, read_json
from rollout_werkzeuge import Sitzung

ARTEN = {"bauen": N_("Bauen"), "ausrollen": N_("Ausrollen"), "rollback": N_("Zurückrollen"), "status": N_("Status abfragen"),
         "pruefen": N_("Zugang prüfen"), "vorschau": N_("Vorschau"), "erkunden": N_("Ressourcen auflisten")}
STATUS_INTERVALL_S = 15 * 60
SMOKE_VERSUCHE, SMOKE_PAUSE_S = 6, 10
ARBEITER = {"thread": None, "neustart_geprueft": False}
AUSFUEHREN = subprocess.run            # Tests ersetzen das (CLI-Aufrufe)
SMOKE = None                           # Tests ersetzen das (URL → bool, Text)


class AuftragFehler(RuntimeError):
    pass


def jetzt():
    return datetime.now().astimezone().isoformat(timespec="seconds")


# ==================================================================== Aufträge

def auftrag_anlegen(art, projekt=None, stage=None, version=None, ziel=None, zugang=None, wer="?", quelle="?", sofort=False):
    """sofort=True: Auftrag gleich als „läuft“ anlegen (der Aufrufer führt ihn selbst aus, nicht der Arbeiter)."""
    if art not in ARTEN:
        raise AuftragFehler(f"unbekannte Art {art}")
    if art in ("pruefen", "erkunden"):
        if not geheim.meta(zugang or ""):
            raise AuftragFehler(f"Zugang „{zugang}“ ist nicht hinterlegt")
    else:
        P = reg.projekt(projekt)
        if stage is not None and stage not in P["stages"]:
            raise AuftragFehler(f"Stage {stage} gibt es in {projekt} nicht")
        if art in ("ausrollen", "rollback", "vorschau") and not stage:
            raise AuftragFehler("Stage fehlt")
        if art in ("ausrollen", "rollback") and P["stages"][stage].get("gesperrt"):
            raise AuftragFehler(f"Stage {stage} ist gesperrt" + (f": {P['stages'][stage].get('sperrgrund')}"
                                                                 if P["stages"][stage].get("sperrgrund") else ""))
        if art in ("ausrollen", "vorschau"):
            if not version:
                raise AuftragFehler("Version fehlt")
            if not version_info(projekt, version):
                raise AuftragFehler(f"Version {version} ist nicht gebaut")
        if ziel:
            reg.ziel(P, stage, ziel)
    schl = (art, projekt, stage, version, ziel, zugang)
    with locked_json("rollout_auftraege", default={"liste": []}) as a:
        for x in a["liste"]:
            if not sofort and x["zustand"] in ("wartet", "laeuft") and tuple(x.get(k) for k in
                                                             ("art", "projekt", "stage", "version", "ziel", "zugang")) == schl:
                return x                      # schon beauftragt
        auftrag = {"id": uuid.uuid4().hex[:10], "art": art, "projekt": projekt, "stage": stage, "version": version,
                   "ziel": ziel, "zugang": zugang, "wer": wer, "quelle": quelle,
                   "zustand": "laeuft" if sofort else "wartet", "angelegt": jetzt(), "ergebnis": ""}
        a["liste"].append(auftrag)
        offen = [x for x in a["liste"] if x["zustand"] in ("wartet", "laeuft")]
        fertig = [x for x in a["liste"] if x["zustand"] not in ("wartet", "laeuft")][-300:]
        a["liste"] = sorted(fertig + offen, key=lambda x: x["angelegt"])
    if art not in ("status",):
        reg.verlauf("auftrag", wer, projekt=projekt, art=art, stage=stage, version=version, ziel=ziel, zugang=zugang,
                    id=auftrag["id"], quelle=quelle)
    return auftrag


def _setze(aid, **kw):
    with locked_json("rollout_auftraege", default={"liste": []}) as a:
        for x in a["liste"]:
            if x["id"] == aid:
                x.update(kw)
                return x


def _nehmen():
    with locked_json("rollout_auftraege", default={"liste": []}) as a:
        for x in a["liste"]:
            if x["zustand"] == "wartet":
                x.update(zustand="laeuft", gestartet=jetzt())
                return dict(x)


def auftraege(n=60):
    return list(reversed(read_json("rollout_auftraege", default={"liste": []}).get("liste") or []))[:n]


def offen(projekt=None, art=None):
    return [x for x in read_json("rollout_auftraege", default={"liste": []}).get("liste") or []
            if x["zustand"] in ("wartet", "laeuft") and (not projekt or x.get("projekt") == projekt)
            and (not art or x.get("art") == art)]


# ==================================================================== Stand und Versionen

def stand(projekt=None):
    s = read_json("rollout_stand")
    return (s.get("ziele") or {}).get(projekt) or {} if projekt else s


def ziel_stand(projekt, stage, ziel_id):
    return ((stand(projekt).get(stage) or {}).get(ziel_id)) or {}


def _stand_setzen(projekt, stage, ziel_id, **kw):
    with locked_json("rollout_stand") as s:
        z = s.setdefault("ziele", {}).setdefault(projekt, {}).setdefault(stage, {}).setdefault(ziel_id, {})
        z.update(kw)
        return dict(z)


def versionen(projekt):
    return (read_json("rollout_stand").get("versionen") or {}).get(projekt) or []


def version_info(projekt, version):
    return next((v for v in versionen(projekt) if v["version"] == version), None)


def _version_merken(projekt, info):
    with locked_json("rollout_stand") as s:
        liste = [v for v in (s.setdefault("versionen", {}).get(projekt) or []) if v["version"] != info["version"]]
        s["versionen"][projekt] = [info, *liste][:50]


# ==================================================================== Arbeiter

def tick(cfg, worktree):
    """Aus der Hauptschleife des Dispatchers: neue Versionen bauen, Status fällig, Arbeiter starten."""
    if not ARBEITER["neustart_geprueft"]:
        ARBEITER["neustart_geprueft"] = True
        with locked_json("rollout_auftraege", default={"liste": []}) as a:
            for x in a["liste"]:
                if x["zustand"] == "laeuft":
                    x.update(zustand="fehler", ergebnis="unterbrochen (Dispatcher-Neustart)", beendet=jetzt())
    for name, fn in (("neue Versionen", neue_versionen), ("Status", status_faellig)):
        try:
            fn(cfg)
        except Exception as e:
            log(f"Rollout {name}: {e!r}")
    t = ARBEITER["thread"]
    if offen() and not (t and t.is_alive()):
        t = threading.Thread(target=_arbeiter, args=(cfg, worktree), daemon=True, name="rollout")
        ARBEITER["thread"] = t
        t.start()


def _arbeiter(cfg, worktree):
    while True:
        a = _nehmen()
        if not a:
            return
        ausfuehren(cfg, a, worktree)


def ausfuehren(cfg, a, worktree=None):
    lp = LOG_DIR / f"{datetime.now():%Y-%m-%d}" / f"rollout-{a.get('projekt') or a.get('zugang')}-{a['art']}-{a['id']}.log"
    lp.parent.mkdir(parents=True, exist_ok=True)

    def protokoll(text):
        with open(lp, "a") as f:
            f.write(f"{datetime.now():%H:%M:%S} {text}\n")

    _setze(a["id"], log=str(lp))
    protokoll(f"Auftrag {a['art']} {json.dumps({k: a.get(k) for k in ('projekt', 'stage', 'version', 'ziel', 'zugang', 'wer')})}")
    t0 = time.time()
    try:
        with projekt_kontext(a.get("projekt")):
            text = HANDLER[a["art"]](cfg, a, worktree, protokoll)
        _setze(a["id"], zustand="ok", ergebnis=str(text)[:4000], beendet=jetzt(), dauer_s=int(time.time() - t0))
        protokoll(f"OK: {text}")
        if a["art"] not in ("status", "pruefen", "vorschau"):
            reg.verlauf("erfolg", a.get("wer"), projekt=a.get("projekt"), art=a["art"], stage=a.get("stage"),
                        version=a.get("version"), id=a["id"], text=str(text)[:300])
        return True, text
    except Exception as e:
        text = str(e) or repr(e)
        _setze(a["id"], zustand="fehler", ergebnis=text[:4000], beendet=jetzt(), dauer_s=int(time.time() - t0))
        protokoll(f"FEHLER: {text}")
        if a["art"] not in ("status",):
            reg.verlauf("fehler", a.get("wer"), projekt=a.get("projekt"), art=a["art"], stage=a.get("stage"),
                        version=a.get("version"), id=a["id"], text=text[:300])
        if a["art"] == "bauen" and a.get("quelle") == "neuer Stand auf main":
            with locked_json("rollout_stand") as s:
                sha = ((s.get("bau_angestossen") or {}).get(a["projekt"]) or {}).get("sha")
                s.setdefault("bau_fehlgeschlagen", {})[a["projekt"]] = sha
        if a["art"] in ("bauen", "ausrollen", "rollback"):
            notify(tr("❌ Rollout {art} · {projekt} {stage} {version} fehlgeschlagen:\n<pre>{log}</pre>",
                      art=esc(tr(ARTEN[a['art']])), projekt=esc(a.get('projekt') or ''), stage=esc(a.get('stage') or ''),
                      version=esc(a.get('version') or ''), log=esc(text[-1500:])),
                   projekt=a.get("projekt"))
        return False, text


# ==================================================================== Hilfen

def host_projekt(cfg, name):
    return next((p for p in cfg.get("projects") or [] if p["project"] == name), None)


def _git(path, *args, check=True):
    return subprocess.run(["git", "--no-pager", "-C", str(path), *args], capture_output=True, text=True, check=check)


@contextmanager
def _arbeitskopie(cfg, projekt, sha, worktree, name):
    p = host_projekt(cfg, projekt)
    if not (p and sha and worktree):
        yield None
        return
    with worktree(p, sha, name) as wt:
        yield wt


def _registry(P, protokoll):
    """Anmeldung an der Registry des Projekts in eigener Sitzung (eigene CLI-Umgebung), Ergebnis als Zugangsdaten."""
    r = P.get("registry") or {}
    if not r.get("zugang"):
        return None                     # öffentliche Registry oder Cluster mit eigener Registry-Anbindung
    g = geheim.lesen(r["zugang"])
    with Sitzung(ausfuehren=AUSFUEHREN, protokoll=protokoll) as s:
        name = r.get("anbieter") or anb.ZU_TYP.get(g.get("typ"), "eigener")
        a = anb.anmelden(s, name, g if anb.hole(name).geheimnis_typ or g.get("typ") == "registry" else None)
        return a.registry(s, g, r["adresse"])


def image_ref(P, artefakt, version):
    return f"{P['registry']['adresse'].rstrip('/')}/{artefakt}:{lz.image_tag(version)}"


def smoke(url):
    if SMOKE:
        return SMOKE(url)
    letzter = ""
    for i in range(SMOKE_VERSUCHE):
        r = subprocess.run(["curl", "-sS", "-o", "/dev/null", "-m", "20", "-w", "%{http_code}", url], capture_output=True, text=True)
        letzter = r.stdout.strip() or r.stderr.strip()[:100]
        if re.match(r"^[23]\d\d$", letzter):
            return True, f"Smoke {url}: HTTP {letzter}"
        if i < SMOKE_VERSUCHE - 1:
            time.sleep(SMOKE_PAUSE_S)
    return False, f"Smoke {url}: {letzter or 'keine Antwort'}"


def _braucht_repo(z):
    p = z.get("parameter") or {}
    if z["laufzeit"] in ("container-ssh", "skript"):
        return True
    return z["laufzeit"] == "kubernetes" and (p.get("modus") or "helm") == "helm" and \
        not re.match(r"^(oci|https?)://", str(p.get("chart") or ""))


def _knopf(projekt, stage, version, text):
    notify(text, buttons=[[{"text": tr("🚀 {version} auf {stage}", version=version, stage=stage), "callback_data": f"ro|{projekt}|{stage}|{version}"}]],
           projekt=projekt)


# ==================================================================== Bauen

def version_vorschlag(cfg, projekt):
    """Nächste Version aus den Commits seit dem letzten Versions-Tag (Regel 09: Story → MINOR, nur Bugs → PATCH)."""
    import release
    p = host_projekt(cfg, projekt)
    if not p:
        raise AuftragFehler(f"{projekt} ist kein Projekt dieses Hosts – Bauen geht nur mit Repo")
    path = release.repo_path(p)
    _git(path, "fetch", "-q", "--tags", "origin", check=False)
    head = _git(path, "rev-parse", "origin/main").stdout.strip()
    tag = release.last_tag(path)
    commits = release.commits_since(path, tag)
    if tag and not commits:
        return tag, _git(path, "rev-list", "-n1", tag).stdout.strip(), f"{projekt} {tag}"
    ids = sorted({w for _, s in commits for w in release.item_ids(p, s)})
    story = True
    if ids:
        try:
            story = any(it["fields"]["System.WorkItemType"] in release.NEUE_FUNKTION for it in release.ado.items(projekt, ids))
        except Exception as e:
            log(f"Rollout Versionsvorschlag ohne ADO: {e!r}")
    start = str((reg.projekt(projekt).get("versionierung") or {}).get("start", "0.1.0"))
    version = release.next_version(tag, start, story)
    text = f"{projekt} {version}\n\n" + "\n".join(f"- {s}" for _, s in commits[:60])
    return version, head, text


def _bauen(cfg, a, worktree, protokoll):
    import release
    projekt = a["projekt"]
    P = reg.projekt(projekt)
    p = host_projekt(cfg, projekt)
    if a.get("version"):
        version = a["version"]
        if version_info(projekt, version):
            return f"{version} ist schon gebaut"
        if not p:
            raise AuftragFehler("Bauen geht nur für Projekte dieses Hosts")
        path = release.repo_path(p)
        _git(path, "fetch", "-q", "--tags", "origin", check=False)
        sha = _git(path, "rev-list", "-n1", version, check=False).stdout.strip()
        if not sha:
            raise AuftragFehler(f"Tag {version} gibt es nicht")
        text = f"{projekt} {version}"
    else:
        version, sha, text = version_vorschlag(cfg, projekt)
        if version_info(projekt, version):
            return f"{version} ist schon gebaut"
    protokoll(f"Baue {version} aus {sha[:10]}")
    images, digests = {}, {}
    creds = _registry(P, protokoll)
    braucht_repo = any(not x.get("extern") for x in P["artefakte"])
    with _arbeitskopie(cfg, projekt, sha if braucht_repo else None, worktree, f"rollout-{version}") as wt:
        if braucht_repo and not wt:
            raise AuftragFehler("Keine Arbeitskopie für den Bau")
        with Sitzung(quelle=wt, ausfuehren=AUSFUEHREN, protokoll=protokoll) as s:
            denv = {}
            if creds:
                anb.docker_config(s, creds["server"], creds["benutzer"], creds["passwort"])
                denv["DOCKER_CONFIG"] = "{arbeit}/docker"
            for art in P["artefakte"]:
                ref = image_ref(P, art["name"], version)
                if art.get("extern"):
                    s.befehl(["docker", "manifest", "inspect", ref], env=denv, zeitlimit=120)
                elif art.get("befehl"):
                    import shlex
                    s.befehl(shlex.split(art["befehl"]), env={**denv, "IMAGE": ref, "VERSION": version}, cwd=wt,
                             zeitlimit=int(art.get("zeitlimit_min") or 40) * 60)
                    s.befehl(["docker", "push", "-q", ref], env=denv, zeitlimit=1800)
                else:
                    kontext = "{quelle}/" + str(art.get("kontext") or ".").lstrip("/")
                    s.befehl(["docker", "build", "-q", "-f", "{quelle}/" + art["dockerfile"].lstrip("/"), "-t", ref,
                              "--label", f"org.opencontainers.image.version={version}",
                              "--label", f"org.opencontainers.image.revision={sha}", kontext],
                             env=denv, cwd=wt, zeitlimit=int(art.get("zeitlimit_min") or 40) * 60)
                    s.befehl(["docker", "push", "-q", ref], env=denv, zeitlimit=1800)
                if not art.get("extern"):
                    d = s.befehl(["docker", "inspect", "--format", "{{index .RepoDigests 0}}", ref], erwartet_ok=False)
                    digests[art["name"]] = d.out.strip() if d.ok else ""
                images[art["name"]] = ref
    tag_info = release.tag_release(p, version, sha, text) if p else tr("kein Repo")
    _version_merken(projekt, {"version": version, "sha": sha, "gebaut": jetzt(), "wer": a.get("wer"), "images": images,
                              "digests": digests, "aenderungen": text.split("\n\n", 1)[-1][:3000]})
    notify(tr("📦 <b>{projekt} {version}</b> gebaut ({n} Image(s)). {tag}", projekt=esc(projekt), version=esc(version),
              n=len(images), tag=esc(tag_info)), projekt=projekt)
    _folgen(projekt, version, nach=None)
    return f"{version} gebaut: " + ", ".join(images.values())


def neue_versionen(cfg):
    """Projekte mit bauen: auto – neuer Stand auf main → Bau-Auftrag (einer je Projekt, Version beim Bau ermittelt)."""
    for name, P in reg.alle().items():
        if P.get("bauen") != "auto" or offen(name, "bauen"):
            continue
        p = host_projekt(cfg, name)
        if not p:
            continue
        path = Path(os.path.expanduser(p["path"]))
        head = _git(path, "rev-parse", "origin/main", check=False).stdout.strip()
        if not head or any(v.get("sha") == head for v in versionen(name)):
            continue
        fehl = (read_json("rollout_stand").get("bau_fehlgeschlagen") or {}).get(name)
        if fehl == head:
            continue                    # derselbe Stand ist schon einmal gescheitert – nicht endlos neu bauen
        a = auftrag_anlegen("bauen", name, wer="automatisch", quelle="neuer Stand auf main")
        a_id = a["id"]
        with locked_json("rollout_stand") as s:
            s.setdefault("bau_angestossen", {})[name] = {"sha": head, "auftrag": a_id}


def _folgen(projekt, version, nach):
    """Stage-Regeln anwenden: nach dem Bau (nach=None) oder nachdem Stage <nach> grün ist."""
    P = reg.projekt(projekt)
    kette = P["kette"]
    if nach is None:
        for st in kette:
            if P["stages"][st]["regel"] == "auto" and not P["stages"][st].get("gesperrt") and P["stages"][st]["ziele"]:
                auftrag_anlegen("ausrollen", projekt, st, version, wer="automatisch", quelle="Regel auto")
        erste = kette[0]
        if P["stages"][erste]["regel"] == "knopf":
            _knopf(projekt, erste, version, tr("📦 {projekt} {version} ist gebaut. Auf <b>{stage}</b> bringen?",
                                               projekt=esc(projekt), version=esc(version), stage=esc(erste)))
        return
    i = kette.index(nach)
    if i + 1 >= len(kette):
        return
    nxt = kette[i + 1]
    st = P["stages"][nxt]
    if st.get("gesperrt") or not st["ziele"]:
        return
    if st["regel"] == "nach_vorstufe":
        auftrag_anlegen("ausrollen", projekt, nxt, version, wer="automatisch", quelle=f"Regel nach_vorstufe ({nach} grün)")
    elif st["regel"] == "knopf":
        _knopf(projekt, nxt, version, tr("✅ {projekt} {version} läuft auf {vorstufe}. Weiter auf <b>{stage}</b>?",
                                         projekt=esc(projekt), version=esc(version), vorstufe=esc(nach), stage=esc(nxt)))


# ==================================================================== Ausrollen

def _ziel_ctx(cfg, P, projekt, stage, z, version, worktree, protokoll, stack):
    """Sitzung + Anmeldung + Ctx für ein Ziel (stack: ExitStack für Arbeitskopie und Sitzung)."""
    info = version_info(projekt, version) if version else None
    sha = info["sha"] if info else None
    if not sha and z["laufzeit"] == "skript":
        p = host_projekt(cfg, projekt)
        sha = "origin/main" if p else None
    # Status (ohne Version) braucht das Repo nur beim Skript; Ausrollen/Vorschau je nach Laufzeit
    repo = _braucht_repo(z) if version else z["laufzeit"] == "skript"
    wt = stack.enter_context(_arbeitskopie(cfg, projekt, sha if repo else None, worktree, f"rollout-{stage}-{z['id']}"))
    if repo and not wt:
        raise AuftragFehler(f"Ziel {z['id']} braucht die Arbeitskopie des Repos ({projekt} ist kein Projekt dieses Hosts?)")
    s = stack.enter_context(Sitzung(quelle=wt, ausfuehren=AUSFUEHREN, protokoll=protokoll))
    g = geheim.lesen(z["zugang"]) if z.get("zugang") else None
    a = anb.anmelden(s, z["anbieter"], g)
    creds = None
    if z["laufzeit"] in ("kubernetes", "container-ssh") and version:
        creds = _registry(P, protokoll)
        if creds:
            anb.docker_config(s, creds["server"], creds["benutzer"], creds["passwort"])
    return lz.Ctx(s, projekt, stage, z, a, g, version, (info or {}).get("images"), creds)


def _ziel_ausrollen(cfg, P, projekt, stage, z, version, worktree, protokoll, rueck=False):
    from contextlib import ExitStack
    alt = ziel_stand(projekt, stage, z["id"])
    vorher = alt.get("ist") or alt.get("soll")
    _stand_setzen(projekt, stage, z["id"], zustand="laeuft", ziel_version=version, seit=jetzt())
    lauf = lz.hole(z["laufzeit"])
    with ExitStack() as stack:
        try:
            ctx = _ziel_ctx(cfg, P, projekt, stage, z, version, worktree, protokoll, stack)
            text = lauf.ausrollen(ctx)
            if z.get("smoke"):
                ok, st = smoke(z["smoke"])
                text += f"\n{st}"
                if not ok:
                    if z.get("smoke_rueckrollen", True) and vorher and vorher != version and version_info(projekt, vorher):
                        protokoll(f"Smoke fehlgeschlagen – rolle {z['id']} zurück auf {vorher}")
                        with ExitStack() as st2:
                            ctx2 = _ziel_ctx(cfg, P, projekt, stage, z, vorher, worktree, protokoll, st2)
                            lauf.ausrollen(ctx2)
                        _stand_setzen(projekt, stage, z["id"], zustand="fehler", ist=vorher, soll=vorher,
                                      text=f"{st} – automatisch zurück auf {vorher}", geprueft=jetzt())
                        raise AuftragFehler(f"{z['id']}: {st} – automatisch zurück auf {vorher}")
                    raise AuftragFehler(f"{z['id']}: {st}")
        except Exception as e:
            if ziel_stand(projekt, stage, z["id"]).get("zustand") == "laeuft":
                _stand_setzen(projekt, stage, z["id"], zustand="fehler", text=str(e)[:300], geprueft=jetzt())
            raise
    liste = list(alt.get("vorher") or [])
    if rueck:
        while liste and liste[-1] == version:
            liste.pop()
    elif vorher and vorher != version:
        liste = [x for x in liste if x != vorher] + [vorher]
    _stand_setzen(projekt, stage, z["id"], zustand="ok", ist=version, soll=version, vorher=liste[-10:],
                  text=text[:300], geprueft=jetzt(), seit=jetzt(), wer=None)
    return text


def _ausrollen(cfg, a, worktree, protokoll, rueck=False):
    projekt, stage = a["projekt"], a["stage"]
    P = reg.projekt(projekt)
    st = P["stages"][stage]
    if st.get("gesperrt"):
        raise AuftragFehler(f"Stage {stage} ist gesperrt")
    ziele = [z for z in st["ziele"] if not a.get("ziel") or z["id"] == a["ziel"]]
    if not ziele:
        raise AuftragFehler(f"Stage {stage} hat keine Ziele")
    version = a["version"]
    ergebnisse, fehler = [], []
    for z in ziele:
        v = version
        if rueck:
            v = (ziel_stand(projekt, stage, z["id"]).get("vorher") or [None])[-1]
            if not v:
                fehler.append(f"{z['id']}: keine vorige Version bekannt")
                continue
        try:
            ergebnisse.append(f"✅ {z['id']}: {_ziel_ausrollen(cfg, P, projekt, stage, z, v, worktree, protokoll, rueck)}")
        except Exception as e:
            fehler.append(f"{z['id']}: {e}")
    if fehler:
        raise AuftragFehler("\n".join([*ergebnisse, *(f"❌ {f}" for f in fehler)]))
    text = "\n".join(ergebnisse)
    werte = dict(projekt=esc(projekt), stage=esc(stage), version=esc(version), wer=esc(a.get('wer') or '?'))
    notify((tr("↩️ <b>{projekt}</b> · {stage} zurückgerollt ({wer})", **werte) if rueck else
            tr("✅ <b>{projekt}</b> · {stage} läuft mit <b>{version}</b> ({wer})", **werte)) + "\n" + esc(text[:1500]),
           projekt=projekt)
    if not rueck and not a.get("ziel"):
        _folgen(projekt, version, nach=stage)
    return text


def _rollback(cfg, a, worktree, protokoll):
    return _ausrollen(cfg, a, worktree, protokoll, rueck=True)


# ==================================================================== Status, Prüfen, Vorschau

def _status(cfg, a, worktree, protokoll):
    from contextlib import ExitStack
    projekt = a["projekt"]
    P = reg.projekt(projekt)
    zeilen, abweichung = [], []
    for stage in P["kette"]:
        if a.get("stage") and stage != a["stage"]:
            continue
        for z in P["stages"][stage]["ziele"]:
            alt = ziel_stand(projekt, stage, z["id"])
            if alt.get("zustand") == "laeuft":
                continue
            try:
                with ExitStack() as stack:
                    ctx = _ziel_ctx(cfg, P, projekt, stage, z, None, worktree, protokoll, stack)
                    r = lz.hole(z["laufzeit"]).status(ctx)
                drift = bool(alt.get("soll") and r.get("version") and r["version"] != alt["soll"])
                _stand_setzen(projekt, stage, z["id"], ist=r.get("version"), ist_zustand=r.get("zustand"),
                              text=r.get("text", "")[:300], geprueft=jetzt(), abweichung=drift,
                              erreichbar=True, **({} if alt.get("soll") or not r.get("version") else {"soll": r["version"]}),
                              **({"zustand": "ok"} if not alt.get("zustand") or alt.get("zustand") == "unbekannt" else {}))
                zeilen.append(f"{stage}/{z['id']}: {r.get('version') or '–'} ({r.get('zustand')})")
                if drift and not alt.get("abweichung"):
                    abweichung.append(f"{stage}/{z['id']}: läuft {r['version']}, Soll {alt['soll']}")
            except Exception as e:
                _stand_setzen(projekt, stage, z["id"], erreichbar=False, text=str(e)[:300], geprueft=jetzt())
                zeilen.append(f"{stage}/{z['id']}: nicht abfragbar – {str(e)[:150]}")
    with locked_json("rollout_stand") as s:
        s.setdefault("status_zuletzt", {})[projekt] = time.time()
    if abweichung:
        notify(tr("⚠️ <b>{projekt}</b>: Ist-Stand weicht vom Soll ab", projekt=esc(projekt)) + "\n"
               + "\n".join(esc(x) for x in abweichung),
               projekt=projekt)
    return "\n".join(zeilen) or "keine Ziele"


def status_faellig(cfg):
    zuletzt = read_json("rollout_stand").get("status_zuletzt") or {}
    for name, P in reg.alle().items():
        if not any(P["stages"][s]["ziele"] for s in P["kette"]):
            continue
        if time.time() - zuletzt.get(name, 0) > STATUS_INTERVALL_S and not offen(name, "status"):
            with locked_json("rollout_stand") as s:
                s.setdefault("status_zuletzt", {})[name] = time.time()
            auftrag_anlegen("status", name, wer="automatisch", quelle="Intervall")


def _pruefen(cfg, a, worktree, protokoll):
    name = a["zugang"]
    g = geheim.lesen(name)
    an = anb.hole(anb.ZU_TYP.get(g.get("typ"), "eigener"))
    try:
        with Sitzung(ausfuehren=AUSFUEHREN, protokoll=protokoll) as s:
            anb.anmelden(s, an.name, g)
            text = an.pruefen(s, g)
    except Exception as e:
        geheim.pruefung_merken(name, False, str(e)[:300])
        raise
    geheim.pruefung_merken(name, True, text)
    return text


def _vorschau(cfg, a, worktree, protokoll):
    from contextlib import ExitStack
    P = reg.projekt(a["projekt"])
    out = []
    for z in P["stages"][a["stage"]]["ziele"]:
        if a.get("ziel") and z["id"] != a["ziel"]:
            continue
        try:
            with ExitStack() as stack:
                ctx = _ziel_ctx(cfg, P, a["projekt"], a["stage"], z, a["version"], worktree, protokoll, stack)
                out.append(f"• {z['id']}: {lz.hole(z['laufzeit']).vorschau(ctx)}")
        except Exception as e:
            out.append(f"• {z['id']}: ❌ {e}")
    return "\n".join(out)


def _erkunden(cfg, a, worktree, protokoll):
    """Lesend: was gibt es beim Anbieter (Cluster, Registries, Apps, Server) – Auswahl für Guide und Dashboard."""
    g = geheim.lesen(a["zugang"])
    an = anb.hole(anb.ZU_TYP.get(g.get("typ"), "eigener"))
    if not hasattr(an, "erkunden"):
        raise AuftragFehler(f"{an.titel}: nichts aufzulisten")
    with Sitzung(ausfuehren=AUSFUEHREN, protokoll=protokoll) as s:
        anb.anmelden(s, an.name, g)
        return json.dumps(an.erkunden(s, g), ensure_ascii=False)


HANDLER = {"erkunden": _erkunden, "bauen": _bauen, "ausrollen": _ausrollen, "rollback": _rollback, "status": _status,
           "pruefen": _pruefen, "vorschau": _vorschau}


# ==================================================================== Übersicht (Dashboard, Guide)

def uebersicht(cfg=None):
    try:
        import release          # liest beim Import den ADO-Zugang – die Übersicht darf daran nicht scheitern
    except Exception:
        release = None
    projekte = {}
    for name, P in reg.alle().items():
        p = host_projekt(cfg or {}, name)
        main_vor = None
        if p and release:
            try:
                path = release.repo_path(p)
                vs = versionen(name)
                basis = vs[0]["sha"] if vs else release.last_tag(path)
                main_vor = len(_git(path, "rev-list", f"{basis}..origin/main" if basis else "origin/main", check=False)
                               .stdout.split())
            except Exception:
                main_vor = None
        projekte[name] = {**P, "stand": stand(name), "versionen": versionen(name)[:15], "main_vor": main_vor,
                          "host_projekt": bool(p)}
    return {"projekte": projekte, "auftraege": auftraege(60), "geheimnisse": geheim.liste(),
            "verlauf": reg.verlauf_lesen(80), "katalog": reg.katalog(), "stand_zeit": jetzt(),
            "host_projekte": [p["project"] for p in (cfg or {}).get("projects") or []],
            "hosting": _hosting(release, cfg)}


def _hosting(release, cfg):
    """Projekte, die über ihre hosting.yaml ausrollen (Weg ohne Rollout-Einrichtung) – fürs Dashboard."""
    if not release:
        return {}
    try:
        return release.hosting_uebersicht(cfg or {})
    except Exception as e:
        log(f"Rollout-Übersicht hosting.yaml: {e!r}")
        return {}
