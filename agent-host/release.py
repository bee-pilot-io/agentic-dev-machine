"""Versionen und Ausrollen (flow/09-ausrollen.md): Kandidaten erkennen, Version vergeben, per Telegram anfragen,
nach Freigabe ausrollen, Vorschau zeigen oder Store-Update starten."""
import fnmatch
import json
import os
import re
import shlex
import shutil
import subprocess
from datetime import datetime, timedelta
from pathlib import Path

import yaml

from i18n import tr
from hostlib import LOG_DIR, projekt_kontext, AKTUELLES_PROJEKT, Ado, tracker_client, esc, item_link, load_config, locked_json, log, notify, read_json

ado = tracker_client()
TAG_RE = re.compile(r"^v(\d+)\.(\d+)\.(\d+)$")
NEUE_FUNKTION = ("User Story", "Feature")             # → MINOR; nur Bugs → PATCH
# Commits ohne Wirkung auf das laufende Produkt (Lehren der Agenten) lösen keine Ausroll-Anfrage aus
INTERN = re.compile(r"^Erkenntnisse der Agenten aktualisieren\b")
TEST_LAUFZEIT_STD = 4                                  # Standard, wenn hosting.yaml umgebungen.test.laufzeit_std fehlt
TEST_WARNUNG_MIN = 15


def item_ids(p, text):
    """Ticket-Nummern in einem Commit-Text: AB#123 (ADO) und bei Linear-Projekten TEAM-123 (z. B. WEB-12)."""
    ids = [int(x) for x in re.findall(r"AB#(\d+)", text)]
    key = (p.get("linear_team") or "").upper()
    if key:
        ids += [int(x) for x in re.findall(rf"(?<![\w-]){re.escape(key)}-(\d+)\b", text)]
    return list(dict.fromkeys(ids))


def item_ref(p, w):
    """Lesbarer Verweis auf ein Ticket, wie er im Tracker heißt."""
    key = (p.get("linear_team") or "").upper()
    return f"{key}-{w}" if key else f"AB#{w}"


def test_cfg(h):
    """hosting.yaml umgebungen.test: zeitweise Testumgebung vor dem Ausrollen (nur mit Startbefehl)."""
    t = ((h or {}).get("umgebungen") or {}).get("test") or {}
    return t if (t.get("starten") or {}).get("befehl") else None


def test_buttons(p, version):
    return [{"text": tr("🧪 Testumgebung starten"), "callback_data": f"test|{p['project']}|{version}"}]


def test_laufzeit_std(h):
    try:
        return max(0.25, float((test_cfg(h) or {}).get("laufzeit_std") or TEST_LAUFZEIT_STD))
    except (TypeError, ValueError):
        return float(TEST_LAUFZEIT_STD)


def git(path, *args, check=True):
    return subprocess.run(["git", "--no-pager", "-C", str(path), *args], capture_output=True, text=True, check=check)


def repo_path(p):
    return Path(os.path.expanduser(p["path"]))


def hosting(p, ref="origin/main"):
    res = git(repo_path(p), "show", f"{ref}:hosting.yaml", check=False)
    return yaml.safe_load(res.stdout) if res.returncode == 0 else None


def last_tag(path, ref="origin/main"):
    res = git(path, "describe", "--tags", "--abbrev=0", "--match", "v[0-9]*", ref, check=False)
    return res.stdout.strip() if res.returncode == 0 else None


def commits_since(path, since, ref="origin/main"):
    rng = f"{since}..{ref}" if since else ref
    out = git(path, "log", "--first-parent", "--format=%H%x09%s", rng).stdout.strip()
    return [line.split("\t", 1) for line in out.splitlines() if line]


def next_version(cur, start, has_story):
    if not cur:
        return f"v{start}"
    a, b, c = map(int, TAG_RE.match(cur).groups())
    return f"v{a}.{b + 1}.0" if has_story else f"v{a}.{b}.{c + 1}"


def changed_paths(path, since, ref="origin/main"):
    rng = f"{since}..{ref}" if since else ref
    return git(path, "diff", "--name-only", rng, check=False).stdout.split() if since else []


def store_impact(h, paths, review_flags):
    out = {}
    for name, s in (h.get("stores") or {}).items():
        hit = [x for x in paths if any(fnmatch.fnmatch(x, pat) for pat in s.get("ausloeser", []))]
        if hit or review_flags.get(name):
            out[name] = hit[:5] or ["laut Review"]
    return out


# ---------------------------------------------------------------- Kandidaten erkennen und anfragen

def check_candidates(cfg):
    items_mem = read_json("items")
    for p in cfg["projects"]:
        with projekt_kontext(p["project"]):
            _check_projekt(cfg, p, items_mem)


def _check_projekt(cfg, p, items_mem):
    import rollout_register
    if rollout_register.hat(p["project"]):
        return      # Projekt hat eine Rollout-Einrichtung (Stages/Ziele) – dort entstehen Versionen und Anfragen
    if True:
        path = repo_path(p)
        git(path, "fetch", "-q", "--tags", "--prune", "origin", check=False)
        h = hosting(p)
        if not h or not (h.get("umgebungen") or {}).get("prod"):
            return              # ohne Produktion (z. B. nur lokal:) nichts auszurollen
        head = git(path, "rev-parse", "origin/main").stdout.strip()
        rel = read_json("releases").get(p["project"], {})
        if rel.get("angefragt_sha") == head or rel.get("live_sha") == head:
            return
        tag = last_tag(path)
        if tag and git(path, "rev-list", "-n1", tag).stdout.strip() == head:
            return  # HEAD hat schon eine Version
        commits = [c for c in commits_since(path, tag) if not INTERN.match(c[1])]
        if not commits:
            return
        # Items aus den Commit-Texten (AB#id bzw. TEAM-id); Angaben des Reviews aus dem Gedächtnis des Dispatchers
        entries, wids = [], []
        for sha, subj in commits:
            ids = item_ids(p, subj)
            wids += ids
            entries.append((sha, subj, ids))
        info = {w: items_mem.get(f"{p['project']}#{w}", {}) for w in wids}
        deployable = any(i.get("ausrollfaehig", True) for i in info.values()) or not wids
        if not deployable:
            return
        types = {}
        if wids:
            for it in ado.items(p["project"], sorted(set(wids))):
                types[it["id"]] = (it["fields"]["System.WorkItemType"], it["fields"]["System.Title"])
        has_story = any(t[0] in NEUE_FUNKTION for t in types.values())
        start = str((h.get("versionierung") or {}).get("start", "1.0.0"))
        version = next_version(tag, start, has_story)
        # Tag setzen (annotiert) und pushen
        lines = []
        for sha, subj, ids in entries:
            if ids:
                for w in ids:
                    t = types.get(w, ("?", subj))
                    txt = info.get(w, {}).get("aenderung") or t[1]
                    lines.append((w, t[0], txt))
            else:
                lines.append((None, "", subj))
        msg = f"{h.get('produkt', p['project'])} {version}\n\n" + "\n".join(
            f"- {txt}" + (f" ({item_ref(p, w)})" if w else "") for w, _, txt in lines)
        # Kein Tag bei der Anfrage: Das Tag setzt erst ein erfolgreiches Ausrollen (Regel 09)
        store = store_impact(h, changed_paths(path, rel.get("store_sha") or tag),
                             {k: any(i.get("store", {}).get(k) for i in info.values()) for k in (h.get("stores") or {})})
        live = rel.get("live") or "unbekannt"
        text = [tr("🚀 <b>Ausrollen?</b> · {projekt} <b>{version}</b>", projekt=esc(p['project']), version=version),
                tr("Läuft gerade: {live}", live=esc(live)), "", tr("<b>Änderungen</b>")]
        for w, typ, txt in lines[:25]:
            icon = "🐞" if typ == "Bug" else "✨" if typ in NEUE_FUNKTION else "•"
            text.append(f"{icon} {esc(txt)}" + (f" {item_link(p['project'], w)}" if w else ""))
        if len(lines) > 25:
            text.append(tr("… und {n} weitere", n=len(lines) - 25))
        if store:
            text.append("\n" + tr("<b>📱 Store-Apps betroffen</b>"))
            for name, why in store.items():
                where = (h["stores"][name].get("host") or "linux")
                text.append(f"• {esc(name)} ({tr('nur am Mac') if where == 'macos' else 'Agent-Host'}): {esc(', '.join(why))}")
        else:
            text.append("\n" + tr("📱 Store-Apps: nicht betroffen (Web-Änderungen kommen ohne Store an)."))
        env = (h.get("umgebungen") or {}).get("prod", {})
        text.append("\n" + tr("Ziel: {anbieter} · {gcp}", anbieter=esc(env.get('anbieter', '?')),
                               gcp=esc((env.get('gcp') or {}).get('projekt', ''))))
        buttons = [[{"text": tr("🚀 Ausrollen"), "callback_data": f"deploy|{p['project']}|{version}"},
                    {"text": tr("🔍 Vorschau"), "callback_data": f"preview|{p['project']}|{version}"},
                    {"text": tr("⏸ Später"), "callback_data": f"later|{p['project']}|{version}"}]]
        if test_cfg(h):
            buttons.append(test_buttons(p, version))
        for name in store:
            if (h["stores"][name].get("befehl")):
                buttons.append([{"text": tr("📱 Store-Update {name}", name=name), "callback_data": f"store|{p['project']}|{version}|{name}"}])
        if notify("\n".join(text), buttons):
            with locked_json("releases") as r:
                r.setdefault(p["project"], {}).update(angefragt=version, angefragt_sha=head, angefragt_text=msg,
                                                       angefragt_am=datetime.now().isoformat(timespec="seconds"),
                                                       angefragt_ids=sorted(set(wids)), store_offen=list(store))


# ---------------------------------------------------------------- Aufträge ausführen

# Diese Aufträge laufen auch, während Agenten arbeiten (berühren weder Produktion noch Repo). Ausrollen und
# Store-Update bleiben exklusiv: erst wenn alle Jobs fertig sind.
NEBENBEI = ("test", "test_stop", "preview")


def pop_order(nur_nebenbei=False):
    with locked_json("orders", default={"queue": []}) as o:
        q = o.get("queue") or []
        for i, a in enumerate(q):
            if not nur_nebenbei or a.get("kind") in NEBENBEI:
                return q.pop(i)
        return None


def has_orders():
    return bool(read_json("orders", default={"queue": []}).get("queue"))


def tag_release(p, version, sha, text=None):
    """Setzt nach erfolgreichem Ausrollen das Versions-Tag (annotiert) auf genau den ausgerollten Commit und pusht es."""
    path = repo_path(p)
    vorhanden = git(path, "rev-parse", "-q", "--verify", f"refs/tags/{version}", check=False)
    if vorhanden.returncode == 0:
        ziel = git(path, "rev-list", "-n1", f"refs/tags/{version}").stdout.strip()
        return (tr("Tag {version} besteht bereits", version=version)
                + ("" if ziel == sha else tr(" (zeigt auf anderen Commit – bitte prüfen)")))
    msg = (text or f"{p['project']} {version}") + f"\n\nAusgerollt am {datetime.now():%d.%m.%Y %H:%M}"
    res = git(path, "tag", "-a", version, sha, "-m", msg, check=False)
    if res.returncode != 0:
        return tr("Tag {version} konnte nicht gesetzt werden: {fehler}", version=version, fehler=res.stderr.strip()[:150])
    push = git(path, "push", "-q", "origin", f"refs/tags/{version}", check=False)
    return tr("Tag {version} gesetzt", version=version) if push.returncode == 0 else \
        tr("Tag {version} lokal gesetzt, Push fehlgeschlagen: {fehler}", version=version, fehler=push.stderr.strip()[:150])


# Abschnitt der hosting.yaml je Auftragsart (Umgebung, Befehlsgruppe, Schlüssel)
ART = {"deploy": ("prod", "ausrollen", "befehl"), "preview": ("prod", "ausrollen", "vorschau"),
       "test": ("test", "starten", "befehl"), "test_stop": ("test", "beenden", "befehl")}


def run_order(cfg, order, run_logged, node_env, status_update, worktree):
    p = next((x for x in cfg["projects"] if x["project"] == order["project"]), None)
    if not p:
        return
    AKTUELLES_PROJEKT.set(p["project"])
    path = repo_path(p)
    version, kind = order["version"], order["kind"]
    git(path, "fetch", "-q", "--tags", "origin", check=False)
    rel = read_json("releases").get(p["project"], {})
    if kind == "test_stop":
        laufend = rel.get("test") or {}
        ref = laufend.get("sha") or order.get("sha")
        if not ref:
            return                  # keine Testumgebung bekannt – nichts zu beenden
    elif git(path, "rev-parse", "-q", "--verify", f"refs/tags/{version}", check=False).returncode == 0:
        ref = git(path, "rev-list", "-n1", f"refs/tags/{version}").stdout.strip()   # schon getaggt (z. B. erneutes Ausrollen)
    elif rel.get("angefragt") == version and rel.get("angefragt_sha"):
        ref = rel["angefragt_sha"]
    else:
        notify(tr("⚠️ Version {version} ist nicht mehr aktuell. Mit /ausrollen siehst du die aktuelle Anfrage.", version=esc(version)))
        return
    order["sha"] = ref
    h = hosting(p, ref)
    if kind == "store":
        env_cfg = (h.get("umgebungen") or {}).get("prod", {}) if h else {}
        cmd = ((h or {}).get("stores") or {}).get(order["store"], {}).get("befehl")
        host = ((h or {}).get("stores") or {}).get(order["store"], {}).get("host", "linux")
        if host == "macos":
            notify(tr("🍎 Store-Update {store} für {projekt} {version} geht nur am Mac:\n<code>{befehl}</code>",
                      store=esc(order['store']), projekt=esc(p['project']), version=esc(version), befehl=esc(cmd or '')))
            return
    else:
        umgebung, gruppe, schluessel = ART[kind]
        env_cfg = ((h.get("umgebungen") or {}).get(umgebung) or {}) if h else {}
        cmd = (env_cfg.get(gruppe) or {}).get(schluessel)
    if kind == "test_stop" and env_cfg.get("anbieter") == "lokal":
        vorschau_beenden(p["project"])
        with locked_json("releases") as r:
            r.setdefault(p["project"], {}).pop("test", None)
        notify(tr("🧪 Testumgebung {projekt} beendet.", projekt=esc(p['project'])))
        return
    if not cmd:
        if kind == "test_stop":
            with locked_json("releases") as r:
                r.setdefault(p["project"], {}).pop("test", None)
        notify(tr("⚠️ In der hosting.yaml von {projekt} fehlt der Befehl für „{art}“.", projekt=esc(p['project']), art=kind))
        return
    if env_cfg.get("anbieter") == "gcp" and not gcp_angemeldet(env_cfg):
        notify(tr("⛔ {projekt}: Der Agent-Host hat noch keinen Zugang zu Google Cloud (Dienstkonto fehlt). Nichts ausgeführt.",
                  projekt=esc(p['project'])))
        return
    # Eigene, frische Arbeitskopie genau auf dem freigegebenen Tag (nie die Haupt-Arbeitskopie)
    with worktree(p, ref, f"{version}-{kind}") as wt:
        _run_order_in(cfg, order, p, wt, h, env_cfg, cmd, version, kind, run_logged, node_env, status_update)


def gcp_angemeldet(env_cfg):
    """gcloud vorhanden und in der Konfiguration der Umgebung ein Konto angemeldet (Schlüssel per bin/gcp-zugang)."""
    if not shutil.which("gcloud"):
        return False
    konf = (env_cfg.get("gcp") or {}).get("gcloud_konfiguration") or "default"
    r = subprocess.run(["gcloud", "config", "get-value", "account"], capture_output=True, text=True,
                       env=dict(os.environ, CLOUDSDK_ACTIVE_CONFIG_NAME=konf))
    return r.returncode == 0 and "@" in r.stdout


# ---------------------------------------------------------------- Testumgebung „lokal“: Vorschau über den Tunnel
VORSCHAU_DIR = Path(os.path.expanduser("~/agent-host/vorschau"))
VORSCHAU_SERVER = Path(__file__).resolve().with_name("bin") / "vorschau-server"


def vorschau_cfg(cfg):
    """host.yaml vorschau: {port, url} – Port, den der private Tunnel der Maschine weiterleitet, und dessen Adresse."""
    v = (cfg or {}).get("vorschau") or {}
    return v if v.get("port") and v.get("url") else None


def _vorschau_laeuft(pid):
    try:
        return b"vorschau-server" in Path(f"/proc/{int(pid)}/cmdline").read_bytes()
    except (OSError, ValueError, TypeError):
        return False


def vorschau_beenden(projekt=None):
    """Lokale Vorschau stoppen (nur die dieses Projekts, wenn angegeben) und ihre Dateien löschen → beendetes Projekt."""
    import signal
    st = read_json("vorschau") or {}
    if not st.get("projekt") or (projekt and st["projekt"] != projekt):
        return None
    if _vorschau_laeuft(st.get("pid")):
        try:
            os.kill(int(st["pid"]), signal.SIGTERM)
        except OSError:
            pass
    shutil.rmtree(VORSCHAU_DIR / st["projekt"], ignore_errors=True)
    with locked_json("vorschau") as v:
        v.clear()
    return st["projekt"]


def vorschau_starten(cfg, p, quelle):
    """Gebaute Seite aus der Arbeitskopie übernehmen und auf dem Vorschau-Port ausliefern → URL. Es läuft immer nur
    eine lokale Vorschau je Maschine (ein Port im Tunnel); eine andere wird dafür beendet."""
    import socket
    import time
    v = vorschau_cfg(cfg)
    if not v:
        raise RuntimeError("host.yaml: vorschau.port und vorschau.url fehlen (Port im Tunnel der Maschine)")
    quelle = Path(quelle).resolve()
    if not (quelle / "index.html").is_file():
        raise RuntimeError(f"Build-Ausgabe ohne index.html: {quelle}")
    alt = vorschau_beenden()
    if alt and alt != p["project"]:
        with locked_json("releases") as r:
            (r.get(alt) or {}).pop("test", None)
        log(f"Lokale Vorschau {alt} beendet – {p['project']} übernimmt den Port")
    ziel = VORSCHAU_DIR / p["project"]
    shutil.rmtree(ziel, ignore_errors=True)
    ziel.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(quelle, ziel, symlinks=False)
    proc = subprocess.Popen([shutil.which("python3") or "python3", str(VORSCHAU_SERVER), "--port", str(int(v["port"])),
                             "--verzeichnis", str(ziel)], start_new_session=True,
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(50):
        try:
            with socket.create_connection(("127.0.0.1", int(v["port"])), timeout=0.5):
                break
        except OSError:
            if proc.poll() is not None:
                raise RuntimeError(f"Vorschau-Server beendet sich sofort (Port {v['port']} belegt?)")
            time.sleep(0.2)
    with locked_json("vorschau") as s_:
        s_.update(projekt=p["project"], pid=proc.pid, port=int(v["port"]), verzeichnis=str(ziel))
    return v["url"]


def _url_aus_log(tail):
    """Adresse der Testumgebung: letzte Zeile „URL: https://…“ der Skriptausgabe."""
    treffer = re.findall(r"^\s*URL:\s*(https://\S+)", tail, re.M)
    return treffer[-1] if treffer else ""


def test_meldung_buttons(p, version, laufzeit, url=None):
    oeffnen = [[{"text": tr("🔗 Testumgebung öffnen"), "url": url}]] if url and url.startswith("https://") else []
    return oeffnen + [[{"text": tr("🛑 Testumgebung beenden"), "callback_data": f"teststop|{p['project']}"},
             {"text": tr("⏱ +{std} Std.", std=f"{laufzeit:g}"), "callback_data": f"testlaenger|{p['project']}"}],
            [{"text": tr("🚀 Ausrollen"), "callback_data": f"deploy|{p['project']}|{version}"}]]


def ausgerollt_kommentieren(p, version, ids):
    """Linear/ADO: an jedes ausgerollte Ticket ein kurzer Vermerk (Ersatz für Linear-Releases ohne Business-Plan)."""
    for w in ids or []:
        try:
            ado.add_comment(p["project"], w, f"Info von Agent: Live in {version} (ausgerollt am {datetime.now():%d.%m.%Y %H:%M}).")
        except Exception as e:
            log(f"Ausroll-Vermerk {item_ref(p, w)}: {e!r}")


def _run_order_in(cfg, order, p, path, h, env_cfg, cmd, version, kind, run_logged, node_env, status_update):
    sha = git(path, "rev-parse", "HEAD").stdout.strip()
    lp = LOG_DIR / f"{datetime.now():%Y-%m-%d}" / f"{p['project']}-{version}-{kind}-{datetime.now():%H%M%S}.log"
    extra = {"VERSION": version.lstrip("v"), "GIT_SHA": sha, "UMGEBUNG": ART.get(kind, ("prod",))[0]}
    if (env_cfg.get("gcp") or {}).get("gcloud_konfiguration"):
        extra["CLOUDSDK_ACTIVE_CONFIG_NAME"] = env_cfg["gcp"]["gcloud_konfiguration"]
    label = {"deploy": "Ausrollen", "preview": "Vorschau", "test": "Testumgebung", "test_stop": "Testumgebung beenden",
             "store": f"Store-Update {order.get('store')}"}[kind]
    tlabel = {"deploy": tr("Ausrollen"), "preview": tr("Vorschau"), "test": tr("Testumgebung"),
              "test_stop": tr("Testumgebung beenden"),
              "store": tr("Store-Update {store}", store=order.get('store'))}[kind]   # Telegram; label bleibt fürs Dashboard
    if kind != "test_stop":       # Beenden ist Routine – nur das Ergebnis zählt
        notify(tr("▶️ {art} · {projekt} {version} gestartet", art=tlabel, projekt=esc(p['project']), version=esc(version)))
    status_update(current=dict(project=p["project"], wid=None, title=f"{version}", phase=label, model="–",
                               started=datetime.now().isoformat(timespec="seconds"), log=str(lp)))
    gruppe = env_cfg.get(ART.get(kind, ("", "ausrollen"))[1]) or {}
    timeout = int(gruppe.get("zeitlimit_min", 30)) * 60
    # Vorbereitung: Abhängigkeiten in der frischen Arbeitskopie (hosting.yaml: <gruppe>.vorbereitung, sonst pnpm/npm)
    vorb = gruppe.get("vorbereitung")
    if not vorb and (Path(path) / "pnpm-lock.yaml").exists():
        vorb = "pnpm install --frozen-lockfile"
    elif not vorb and (Path(path) / "package-lock.json").exists():
        vorb = "npm ci"
    if vorb:
        rc, reason = run_logged(shlex.split(vorb), path, lp, 20 * 60, env=node_env(extra))
        if rc != 0 or reason:
            tail = "\n".join(lp.read_text(errors="replace").splitlines()[-20:]) if lp.exists() else ""
            notify(tr("❌ {art} {projekt} {version}: Vorbereitung (<code>{befehl}</code>) fehlgeschlagen – nichts ausgeführt.\n"
                      "<pre>{log}</pre>", art=tlabel, projekt=esc(p['project']), version=esc(version), befehl=esc(vorb),
                      log=esc(tail[-1500:])))
            return
    rc, reason = run_logged(shlex.split(cmd), path, lp, timeout, env=node_env(extra))
    log_text = lp.read_text(errors="replace") if lp.exists() else ""
    tail = "\n".join(log_text.splitlines()[-25:])
    if rc == 0 and not reason:
        if kind == "deploy":
            smoke = env_cfg.get("ausrollen", {}).get("smoke")
            ok = ""
            if smoke:
                code = subprocess.run(["curl", "-sS", "-o", "/dev/null", "-m", "20", "-w", "%{http_code}", smoke],
                                      capture_output=True, text=True).stdout
                ok = f"\nSmoke {esc(smoke)}: {'✅' if code == '200' else '⚠️ HTTP ' + esc(code)}"
            rel = read_json("releases").get(p["project"]) or {}
            ids = rel.get("angefragt_ids") if rel.get("angefragt") == version else []
            with locked_json("releases") as r:
                r.setdefault(p["project"], {}).update(angefragt=None, angefragt_sha=None, angefragt_ids=[])
            tag_info = tag_release(p, version, sha, rel.get("angefragt_text"))
            ok += f"\n🏷 {esc(tag_info)}"
            with locked_json("releases") as r:
                r.setdefault(p["project"], {}).update(live=version, live_sha=sha,
                                                       live_seit=datetime.now().isoformat(timespec="seconds"))
            ausgerollt_kommentieren(p, version, ids)
            notify(tr("✅ <b>{projekt} {version} ist live.</b>{details}", projekt=esc(p['project']), version=esc(version), details=ok))
        elif kind == "test":
            std = test_laufzeit_std(h)
            url = env_cfg.get("url") or _url_aus_log(log_text)
            if env_cfg.get("anbieter") == "lokal":
                try:
                    verz = (Path(path) / ((env_cfg.get("starten") or {}).get("verzeichnis") or "dist")).resolve()
                    if not str(verz).startswith(str(Path(path).resolve()) + os.sep):
                        raise RuntimeError("starten.verzeichnis liegt außerhalb des Repos")
                    url = vorschau_starten(cfg, p, verz)
                except Exception as e:
                    notify(tr("❌ {art} {projekt} {version} fehlgeschlagen ({grund}).\n<pre>{log}</pre>", art=tlabel,
                              projekt=esc(p['project']), version=esc(version), grund=esc(str(e)[:200]), log=""))
                    return
            bis = datetime.now() + timedelta(hours=std)
            with locked_json("releases") as r:
                r.setdefault(p["project"], {})["test"] = {
                    "version": version, "sha": sha, "url": url, "seit": datetime.now().isoformat(timespec="seconds"),
                    "bis": bis.isoformat(timespec="seconds")}
            notify(tr("🧪 <b>Testumgebung {projekt} {version} läuft</b> bis {bis} Uhr\n{url}\nDanach beende ich sie selbst.",
                      projekt=esc(p['project']), version=esc(version), bis=f"{bis:%H:%M}",
                      url=esc(url) or tr("(Adresse siehe Log)")), test_meldung_buttons(p, version, std, url))
        elif kind == "test_stop":
            with locked_json("releases") as r:
                r.setdefault(p["project"], {}).pop("test", None)
            notify(tr("🧪 Testumgebung {projekt} beendet.", projekt=esc(p['project'])))
        elif kind == "store":
            with locked_json("releases") as r:
                r.setdefault(p["project"], {})["store_sha"] = sha
            notify(tr("📱 {art} für {version} fertig. Freigabe im Store bleibt bei dir.\n<pre>{log}</pre>", art=tlabel,
                      version=esc(version), log=esc(tail[-1500:])))
        else:
            notify(tr("🔍 Vorschau {projekt} {version}:\n<pre>{log}</pre>", projekt=esc(p['project']), version=esc(version),
                      log=esc(tail[-3000:])))
    else:
        why = tr("Zeitlimit") if reason == "timeout" else tr("abgebrochen") if reason == "stopped" else f"Exit {rc}"
        notify(tr("❌ {art} {projekt} {version} fehlgeschlagen ({grund}).\n<pre>{log}</pre>", art=tlabel, projekt=esc(p['project']),
                  version=esc(version), grund=why, log=esc(tail[-2500:])))
        if kind == "test":
            # Halb gestartete Testumgebung nicht stehen lassen: gleich wieder abbauen (Beenden-Skript ist idempotent)
            with locked_json("releases") as r:
                r.setdefault(p["project"], {})["test"] = {"version": version, "sha": sha, "url": "", "bis": "",
                                                          "stop_beauftragt": True}
            auftrag_anhaengen({"kind": "test_stop", "project": p["project"], "version": version, "by": "host"})


# ---------------------------------------------------------------- Testumgebung: Laufzeit überwachen

def auftrag_anhaengen(order):
    """Reiht einen Auftrag ein – derselbe Auftrag (Art, Projekt, Version, Store) wartet nie doppelt. → eingereiht?"""
    gleich = lambda x: (x.get("kind"), x.get("project"), x.get("store")) == (order.get("kind"), order["project"], order.get("store")) \
        and (order.get("kind") == "test_stop" or x.get("version") == order.get("version"))
    with locked_json("orders", default={"queue": []}) as o:
        q = o.setdefault("queue", [])
        if any(gleich(x) for x in q):
            return False
        q.append(order)
    return True


def test_verlaengern(projekt, h=None):
    """Laufzeit der Testumgebung um eine Laufzeit verlängern (ab jetzt bzw. ab bisherigem Ende) → neues Ende oder None."""
    std = test_laufzeit_std(h)
    with locked_json("releases") as r:
        t = (r.get(projekt) or {}).get("test")
        if not t or t.get("stop_beauftragt"):
            return None
        alt = datetime.fromisoformat(t["bis"]) if t.get("bis") else datetime.now()
        neu = max(alt, datetime.now()) + timedelta(hours=std)
        t.update(bis=neu.isoformat(timespec="seconds"), gewarnt=False)
    return neu


def test_beenden_beauftragen(projekt, wer="host"):
    with locked_json("releases") as r:
        t = (r.get(projekt) or {}).get("test")
        if not t:
            return False
        t["stop_beauftragt"] = True
        version = t.get("version") or "?"
    return auftrag_anhaengen({"kind": "test_stop", "project": projekt, "version": version, "by": wer})


def testumgebung_ablauf(cfg, jetzt=None):
    """Im Takt des Dispatchers: kurz vor Ablauf warnen (mit Verlängern-Knopf), danach Beenden beauftragen."""
    jetzt = jetzt or datetime.now()
    rel = read_json("releases")
    for p in cfg.get("projects", []):
        t = (rel.get(p["project"]) or {}).get("test")
        if not t or t.get("stop_beauftragt") or not t.get("bis"):
            continue
        bis = datetime.fromisoformat(t["bis"])
        if jetzt >= bis:
            AKTUELLES_PROJEKT.set(p["project"])
            if test_beenden_beauftragen(p["project"]):
                log(f"Testumgebung {p['project']}: Laufzeit abgelaufen – beende sie")
        elif not t.get("gewarnt") and bis - jetzt <= timedelta(minutes=TEST_WARNUNG_MIN):
            AKTUELLES_PROJEKT.set(p["project"])
            with locked_json("releases") as r:
                (r.get(p["project"]) or {}).get("test", {})["gewarnt"] = True
            std = test_laufzeit_std(hosting(p, t.get("sha") or "origin/main"))
            notify(tr("🧪 Testumgebung {projekt} endet um {bis} Uhr.", projekt=esc(p['project']), bis=f"{bis:%H:%M}"),
                   [[{"text": tr("⏱ +{std} Std.", std=f"{std:g}"), "callback_data": f"testlaenger|{p['project']}"},
                     {"text": tr("🛑 Testumgebung beenden"), "callback_data": f"teststop|{p['project']}"}]])


# ---------------------------------------------------------------- Aufträge von Menschen (Telegram, Dashboard)

VERSION_RE = re.compile(r"^v\d+\.\d+\.\d+$")


def auftrag_annehmen(art, projekt, version=None, wer="?", store=None, cfg=None):
    """Knopf in Telegram oder im Dashboard → prüfen und einreihen. → (ok, Text für den Menschen)"""
    cfg = cfg or load_config()
    p = next((x for x in cfg.get("projects", []) if x["project"] == projekt), None)
    if not p:
        return False, tr("Unbekanntes Projekt {projekt}.", projekt=esc(projekt))
    rel = read_json("releases").get(projekt) or {}
    if art == "teststop":
        ok = test_beenden_beauftragen(projekt, wer=wer)
        return ok, (tr("🛑 Testumgebung {projekt} wird beendet.", projekt=esc(projekt)) if ok else
                    tr("Keine laufende Testumgebung für {projekt}.", projekt=esc(projekt)))
    if art == "testlaenger":
        t = rel.get("test") or {}
        neu = test_verlaengern(projekt, hosting(p, t.get("sha") or "origin/main"))
        return bool(neu), (tr("⏱ Testumgebung {projekt} läuft jetzt bis {bis} Uhr.", projekt=esc(projekt), bis=f"{neu:%H:%M}")
                           if neu else tr("Keine laufende Testumgebung für {projekt}.", projekt=esc(projekt)))
    if art not in ("deploy", "preview", "test", "store"):
        raise ValueError(f"unbekannte Art {art}")
    if not version or not VERSION_RE.match(version):
        return False, tr("Ungültige Version {version}.", version=esc(version or ""))
    if art == "deploy":
        offen = read_json("orders", default={"queue": []}).get("queue", [])
        st_ = read_json("status")
        laeuft = any("Ausrollen" in (r.get("phase") or "") for r in (st_.get("running") or []) + [st_.get("current") or {}])
        if rel.get("live") == version:
            return False, tr("✅ {projekt} {version} ist bereits live – nichts zu tun.", projekt=esc(projekt), version=esc(version))
        if laeuft or any(o.get("kind") == "deploy" and o.get("project") == projekt and o.get("version") == version for o in offen):
            return False, tr("⏳ Ausrollen von {projekt} {version} ist schon beauftragt bzw. läuft gerade.", projekt=esc(projekt),
                             version=esc(version))
    if art == "test":
        t = rel.get("test") or {}
        if t.get("version") == version and not t.get("stop_beauftragt"):
            return False, tr("🧪 Testumgebung {projekt} {version} läuft schon: {url}", projekt=esc(projekt), version=esc(version),
                             url=esc(t.get("url") or ""))
    order = {"kind": art, "project": projekt, "version": version, "by": wer}
    if art == "store":
        order["store"] = store
    was = {"deploy": tr("Ausrollen"), "preview": tr("Vorschau"), "test": tr("Testumgebung"),
           "store": tr("Store-Update {store}", store=store)}[art]
    if not auftrag_anhaengen(order):
        return False, tr("⏳ {was} von {projekt} {version} ist schon beauftragt.", was=was, projekt=esc(projekt), version=esc(version))
    return True, (tr("👍 {was} von {projekt} {version} ist beauftragt", was=was, projekt=esc(projekt), version=esc(version)) +
                  (tr(" und startet als Nächstes.") if p.get("mode") == "live" and art in NEBENBEI else
                   tr(" und startet, sobald die laufenden Agenten-Jobs fertig sind.") if p.get("mode") == "live" else
                   tr(". Der Host ist im Beobachtungsmodus – es startet, sobald er live ist.")))


# ---------------------------------------------------------------- Übersicht fürs Dashboard (Tab Rollout)

_GCP = {}


def _gcp_gecacht(env_cfg, max_alter=120):
    import time
    k = json.dumps(env_cfg.get("gcp") or {}, sort_keys=True)
    t, ok = _GCP.get(k, (0, None))
    if time.time() - t > max_alter:
        ok = gcp_angemeldet(env_cfg)
        _GCP[k] = (time.time(), ok)
    return ok


def hosting_uebersicht(cfg):
    """Projekte, die über ihre hosting.yaml ausrollen (ohne Rollout-Einrichtung): Live, offene Anfrage, Testumgebung."""
    import rollout_register
    rel = read_json("releases")
    q = read_json("orders", default={"queue": []}).get("queue", [])
    st = read_json("status")
    aktuell = st.get("current") or {}
    out = {}
    for p in cfg.get("projects", []):
        name = p["project"]
        try:
            if rollout_register.hat(name):
                continue
            h = hosting(p)
        except Exception:
            continue
        if not h or not (h.get("umgebungen") or {}).get("prod"):
            continue
        r = rel.get(name) or {}
        prod = (h.get("umgebungen") or {}).get("prod") or {}
        text = r.get("angefragt_text") or ""
        out[name] = {
            "produkt": h.get("produkt") or name,
            "live": r.get("live") or last_tag(repo_path(p)), "live_seit": r.get("live_seit"),
            "angefragt": r.get("angefragt"), "angefragt_am": r.get("angefragt_am"),
            "aenderungen": text.split("\n\n", 1)[1] if "\n\n" in text else "",
            "ziel": {"anbieter": prod.get("anbieter"), "projekt": (prod.get("gcp") or {}).get("projekt"),
                     "region": (prod.get("gcp") or {}).get("region"), "laeuft": prod.get("laeuft") or [],
                     "smoke": (prod.get("ausrollen") or {}).get("smoke")},
            "zugang_ok": _gcp_gecacht(prod) if prod.get("anbieter") == "gcp" else None,
            "test_moeglich": bool(test_cfg(h)), "test_laufzeit_std": test_laufzeit_std(h), "test": r.get("test"),
            "auftraege": [{"art": o.get("kind"), "version": o.get("version"), "wer": o.get("by")} for o in q
                          if o.get("project") == name],
            "laeuft": aktuell.get("phase") if aktuell.get("project") == name and not aktuell.get("wid") else None,
            "modus": p.get("mode"),
        }
    return out
