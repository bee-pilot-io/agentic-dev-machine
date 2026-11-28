"""Prozess-Lernen (Regel 11, Ebene Rechner/Prozess): Der Flow erkennt eigene Prozessfehler und schlägt Korrekturen vor.

1. signale(): wertet bei jeder Abfrage das Journal aus (deterministisch, ohne Modell) und sammelt Signale:
   blindes Vorab-Review, niedrige Quote „Runde 1 bestanden“, wiederholte Werkzeugfehler, menschliche Eingriffe,
   Eskalationen, Prozess-Hinweise des Lern-Jobs.
2. faellig(): startet bei offenen Signalen den Prozess-Lern-Job (Codex, höchstens prozess_max_pro_tag Läufe am Tag).
   Er arbeitet auf einer Kopie des Host-Codes und einem Klon des Regelwerks und liefert Ursache + Korrektur.
3. Der Mensch entscheidet per Telegram-Knopf. Freigegebene Patches spielt `bin/aktualisieren` (Admin) ein:
   prüfen, committen, pushen, ausrollen. Regelwerk-Änderungen gehen als PR, der Knopf setzt Auto-Complete.

Der Agent ändert den Host-Code nie selbst (08-lokaler-betrieb.md); er liefert nur den Patch.
"""
import hashlib
import json
import re
import shutil
import subprocess
import threading
from datetime import datetime, timedelta
from pathlib import Path

from i18n import N_, tr
from hostlib import KENNZEICHNUNG, esc, locked_json, log, read_json, kurz_fuer_handy

PRAEFIX = f"{KENNZEICHNUNG} " if KENNZEICHNUNG else ""

MENSCH_EINGRIFFE = ("erneut versuchen", "neu anstoßen", "selbst ansehen", "noch eine Runde")
WERKZEUG_MUSTER = {
    "sandbox": r"^[ \t]*(?:bwrap: [^\n\"\\]{0,60}|(?:ERROR: )?sandbox[^\n\"\\]{0,20}(?:denied|failed|fehlgeschlagen))",
    "keine-rechte": r"Operation not permitted|EACCES|Permission denied \(publickey\)",
    "befehl-fehlt": r"(?:^|[\s:])([\w.-]+): command not found",
    "speicher": r"No space left on device|ENOSPC|JavaScript heap out of memory",
    "netz": (
        r"^[ \t]*(?:(?:fatal:|curl:|ssh:|Error:|FetchError:|npm (?:ERR!|error)\b)[^\n]*?"
        r"|(?:code|errno):[ \t]*['\"]?)?"
        r"(?P<fehler>Could not resolve host|ETIMEDOUT|ECONNRESET|getaddrinfo ENOTFOUND)\b"
    ),
}
ERLAUBTE_DATEIEN = re.compile(r"^(?:[\w.-]+\.(?:py|md)|bin/[\w.-]+|tests/[\w./-]+)$")
# Werte: deutsch gespeichert/protokolliert; als Knopf-Beschriftung tr(wert)
ABLEHNGRUENDE = {"unnoetig": N_("nicht nötig"), "ursache": N_("falsche Ursache"), "riskant": N_("zu riskant"), "spaeter": N_("später")}
_lauf = {"thread": None}


def laeuft():
    t = _lauf["thread"]
    return bool(t and t.is_alive())


# ================================================================ 1. Signale

def _signal(st, key, art, beleg, **extra):
    s = st.setdefault("signale", {})
    if key in s or any(key == a for a in st.get("abgelehnte_signale", [])):
        return False
    s[key] = {"art": art, "beleg": str(beleg)[:600], "zeit": datetime.now().isoformat(timespec="seconds"),
              "status": "offen", **extra}
    log(f"Prozess-Signal {art}: {key}")
    return True


def signal_von_lernjob(D, projekt, wid, hinweise):
    """Lern-Job: Probleme mit Werkzeugen/Host/Regeln gehen hierher statt in erkenntnisse.md."""
    with locked_json("prozess") as st:
        for h in hinweise or []:
            key = "lernen:" + hashlib.sha1(str(h).encode()).hexdigest()[:10]
            _signal(st, key, "lernjob", f"AB#{wid} ({projekt}): {h}")


def signale(D, cfg):
    if not cfg.get("prozess_lernen", True):
        return
    with locked_json("prozess") as st:
        cursor = st.get("cursor") or (datetime.now() - timedelta(hours=1)).isoformat()
        ev = [e for e in D.journal_week(30) if e.get("zeit", "") > cursor]
        if ev:
            st["cursor"] = max(e["zeit"] for e in ev)
        for e in ev:
            try:
                _auswerten(D, cfg, st, e)
            except Exception as ex:          # ein kaputtes Ereignis darf das Prozess-Lernen nicht stoppen
                log(f"Prozess-Signal {e.get('ereignis')}: {ex!r}")
        _vorschlaege_melden(D, st)


def _auswerten(D, cfg, st, e):
    ev = e["ereignis"]
    if ev == "review" and e.get("runde") == 1 and e.get("urteil") in ("fail", "escalate") \
            and (e.get("blocker") or 0) + (e.get("major") or 0) > 0 and e.get("pr"):
        # Im Flow mit einem Prüftor ist ein fehlender Vorab-Eintrag erwartbar (ein PR).
        if cfg.get("vorab_tor", False) or cfg.get("vorab_in_sitzung", False):
            p = next((x for x in cfg["projects"] if x["project"] == e.get("projekt")), None)
        else:
            p = None
        if p is not None:
            desc = D.ado.pr(p["project"], p["repo_id"], e["pr"]).get("description") or ""
            m = re.search(r"VORAB:\s*(\d+)\s*BLOCKER,\s*(\d+)\s*MAJOR", desc)
            if not m or (m.group(1) == "0" and m.group(2) == "0"):
                _signal(st, f"vorab:{e['pr']}", "vorab_blind",
                        f"PR {e['pr']} (AB#{e.get('item')}): "
                        f"{'Kein zählbares Vorab-Ergebnis in der PR-Beschreibung' if not m else 'Vorab-Ergebnis: 0 BLOCKER, 0 MAJOR'}, "
                        f"das Review fand {e.get('blocker')} BLOCKER "
                        f"und {e.get('major')} MAJOR.")
        r1 = [x for x in D.journal_week(30) if x["ereignis"] == "review" and x.get("runde") == 1][-10:]
        if len(r1) >= 5:
            quote = sum(1 for x in r1 if x.get("urteil") == "pass") / len(r1)
            if quote < cfg.get("prozess_runde1_min", 0.5):
                n = sum(1 for x in D.journal_week(30) if x["ereignis"] == "review" and x.get("runde") == 1)
                _signal(st, f"runde1:{n // 5}", "runde1_quote",
                        f"Nur {quote:.0%} der letzten {len(r1)} Reviews in Runde 1 bestanden. "
                        + "; ".join(f"PR {x.get('pr')}: {x.get('urteil')} (B{x.get('blocker')}/M{x.get('major')})" for x in r1))
    elif ev == "job_ende" and e.get("log"):
        text = _log_ende(e["log"])
        treffer = st.setdefault("werkzeug", {})
        ausgabe = _werkzeugausgabe(text)
        for name, muster in WERKZEUG_MUSTER.items():
            quelle = ausgabe if name in ("sandbox", "netz") else text
            m = re.search(muster, quelle, re.M)
            if not m:
                continue
            liste = [x for x in treffer.get(name, []) if x["zeit"] > (datetime.now() - timedelta(days=7)).isoformat()]
            if all(x["log"] != e["log"] for x in liste):
                liste.append({"log": e["log"], "zeit": e["zeit"], "auszug": m.groupdict().get("fehler", m.group(0))[:120]})
            treffer[name] = liste[-10:]
            if len(liste) >= 2:
                _signal(st, f"werkzeug:{name}:{datetime.now():%G-%V}", "werkzeugfehler",
                        f"„{liste[-1]['auszug']}“ in {len(liste)} Jobs (7 Tage), u. a. "
                        + ", ".join(Path(x['log']).name for x in liste[-3:]), logs=[x["log"] for x in liste[-3:]])
    elif ev == "mensch" and any(a in str(e.get("aktion", "")) for a in MENSCH_EINGRIFFE):
        _signal(st, f"mensch:{e.get('projekt')}:{e.get('item')}:{e.get('aktion')}", "mensch_eingriff",
                f"{e.get('von')} musste bei AB#{e.get('item')} ({e.get('projekt')}) eingreifen: „{e.get('aktion')}“.")
    elif ev == "update_neu_geladen" and (e.get("wartezeit_min") or 0) >= cfg.get("prozess_update_warten_min", 30) \
            and e.get("blockierte_jobs"):
        _signal(st, f"update:{e['zeit'][:13]}", "update_stillstand",
                f"Ein Update hielt die Queue {e['wartezeit_min']} Min. an; {e['blockierte_jobs']} Jobs konnten nicht starten: "
                + "; ".join(e.get("blockiert") or []))
    elif ev == "abfrage_fehler":
        _signal(st, f"abfrage:{e.get('fehler', '')[:80]}", "dispatcher_steht",
                f"Jede Abfrage des Dispatchers scheiterte (seit {e.get('seit')}, kein Job startete): {e.get('fehler')}. "
                f"Stelle: {e.get('stelle')}. Traceback-Ende: {str(e.get('traceback', ''))[-700:]}")
    elif ev in ("eskaliert", "blocker_eskaliert", "zeitgrenze"):
        _signal(st, f"eskalation:{e.get('projekt')}:{e.get('item')}:{ev}", "eskalation",
                f"{ev} bei AB#{e.get('item')} ({e.get('projekt')}): "
                + json.dumps({k: v for k, v in e.items() if k not in ("zeit", "ereignis", "projekt", "item")},
                             ensure_ascii=False, default=str)[:300])


def _log_ende(pfad, max_bytes=400_000):
    try:
        with open(pfad, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - max_bytes))
            return f.read().decode(errors="replace")
    except OSError:
        return ""


def _werkzeugausgabe(text):
    """Unformatierte Logs und Shell-Ausgaben aus Claude-Logs für zeilenbasierte Fehlermuster."""
    ausgabe = []
    for zeile in text.splitlines():
        if not zeile.startswith("{"):
            ausgabe.append(zeile)
            continue
        try:
            eintrag = json.loads(zeile)
        except ValueError:
            continue
        ergebnis = eintrag.get("tool_use_result")
        if isinstance(ergebnis, dict):
            for feld in ("stderr", "stdout"):
                wert = ergebnis.get(feld)
                if isinstance(wert, str):
                    ausgabe.append(wert)
        elif isinstance(ergebnis, str) and eintrag.get("type") == "user":
            if any(isinstance(inhalt, dict) and inhalt.get("type") == "tool_result" and inhalt.get("is_error")
                   for inhalt in eintrag.get("message", {}).get("content", [])):
                ausgabe.append(ergebnis)
    return "\n".join(ausgabe)


# ================================================================ 2. Prozess-Lern-Job

def faellig(D, cfg):
    if not cfg.get("prozess_lernen", True) or laeuft() or D.steht(cfg, "codex") or read_json("control").get("paused"):
        return
    with D.running_lock:
        if any(r["kind"] == "codex" for r in D.running.values()):
            return                            # Reviews haben Vorrang vor dem Prozess-Lernen
    st = read_json("prozess")
    offen = {k: v for k, v in (st.get("signale") or {}).items() if v.get("status") == "offen"}
    heute = datetime.now().strftime("%Y-%m-%d")
    if not offen or st.get("laeufe", {}).get(heute, 0) >= cfg.get("prozess_max_pro_tag", 3):
        return
    if any(v.get("status") == "wartet" for v in (st.get("vorschlaege") or {}).values()) and len(offen) < 3:
        return                                # erst über den offenen Vorschlag entscheiden lassen, außer es drängt
    auswahl = dict(sorted(offen.items(), key=lambda kv: kv[1]["zeit"])[:6])
    with locked_json("prozess") as s:
        for k in auswahl:
            s["signale"][k]["status"] = "in_arbeit"
        s.setdefault("laeufe", {})[heute] = s.get("laeufe", {}).get(heute, 0) + 1
    _lauf["thread"] = threading.Thread(target=_sicher, args=(D, cfg, auswahl), daemon=True)
    _lauf["thread"].start()


def _sicher(D, cfg, auswahl):
    arten = sorted({v["art"] for v in auswahl.values()})
    D.hintergrund_start("_host#prozess", "PROZESS", f"{len(auswahl)} Signal(e): {', '.join(arten)}")
    try:
        lauf(D, cfg, auswahl)
    except Exception as e:
        log(f"Prozess-Lern-Job: {e!r}")
        with locked_json("prozess") as s:
            for k in auswahl:
                if k in s.get("signale", {}):
                    s["signale"][k]["status"] = "offen"
    finally:
        D.hintergrund_ende("_host#prozess")


def lauf(D, cfg, auswahl):
    basis, n = datetime.now().strftime("%Y%m%d-%H%M%S"), 1
    vid = basis
    while (D.HOME / "agent-host" / "state" / f"prozess-{vid}").exists():
        n += 1
        vid = f"{basis}-{n}"
    arbeit = D.HOME / "agent-host" / "state" / f"prozess-{vid}"
    ah, rw = arbeit / "agent-host", arbeit / "regelwerk"
    ah.mkdir(parents=True)
    for f in list(D.BASE_DIR.glob("*.py")) + list(D.BASE_DIR.glob("*.md")):
        shutil.copy2(f, ah / f.name)
    for d in ("bin", "tests"):
        if (D.BASE_DIR / d).is_dir():
            shutil.copytree(D.BASE_DIR / d, ah / d, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    # Codex führt Tests/py_compile aus → __pycache__ entsteht; ohne .gitignore landet er im Patch und der Patch
    # wird als „nicht erlaubte Dateien“ verworfen (Vorfall 2026-11-23).
    (ah / ".gitignore").write_text("__pycache__/\n*.pyc\n")
    for c in (["init", "-q"], ["add", "-A"], ["-c", "user.name=prozess", "-c", "user.email=prozess@local",
                                             "commit", "-q", "-m", "Stand"]):
        D.git(ah, *c)
    # Regelwerk: installierter Stand als lokales Git (die Maschine hat nur Lesezugriff aufs Repo; der Vorschlag wird
    # ein Patch, aus dem der Update-Timer des Admins nach der Freigabe einen Pull Request auf GitHub macht)
    shutil.copytree(D.REGELWERK_DIR, rw, ignore=shutil.ignore_patterns(".stand", "__pycache__"))
    for c in (["init", "-q"], ["add", "-A"], ["-c", "user.name=prozess", "-c", "user.email=prozess@local",
                                             "commit", "-q", "-m", "Stand"]):
        D.git(rw, *c)
    st = read_json("prozess")
    kontext = ("## Signale\n" + "\n".join(f"- [{k}] {v['art']}: {v['beleg']}" + (f" (Logs: {', '.join(v['logs'])})" if v.get("logs") else "")
                                          for k, v in auswahl.items())
               + "\n\n## Früher abgelehnte Vorschläge (nicht erneut vorschlagen, Grund beachten)\n"
               + ("\n".join(f"- {a['titel']}: {a['grund']}" for a in st.get("abgelehnt", [])[-15:]) or "keine")
               + "\n\n## Bereits eingespielte Prozess-Korrekturen\n"
               + ("\n".join(f"- {v['titel']}" for v in (st.get("vorschlaege") or {}).values() if v.get("status") in ("eingespielt", "pr_offen")) or "keine")
               + "\n\n## Ereignisse der letzten 7 Tage (Auszug)\n"
               + "\n".join(json.dumps(e, ensure_ascii=False, default=str)[:300] for e in D.journal_week(7)
                           if e["ereignis"] in ("review", "eskaliert", "blocker_eskaliert", "blocker_aufgehoben", "mensch",
                                                "zeitgrenze", "reparatur", "haenger", "git_fehler", "lernen")
                           or (e["ereignis"] == "job_ende" and e.get("fehler")))[-80:])
    prompt = (D.BASE_DIR / "prozess.md").read_text().replace("$KONTEXT", kontext[:60000]) \
        .replace("$AH", str(ah)).replace("$RW", str(rw)).replace("$LOGS", str(D.LOG_DIR)) + D.sprach_hinweis()
    lp = D.LOG_DIR / f"{datetime.now():%Y-%m-%d}" / f"prozess-{vid}.log"
    lp.parent.mkdir(parents=True, exist_ok=True)
    D.codex_lauf(cfg, "PROZESS", ["codex", "exec", "--dangerously-bypass-approvals-and-sandbox", "--skip-git-repo-check",
                                  "-C", str(arbeit), "-m", cfg.get("codex_model") or "gpt-6.2-sol", "-"],
                 arbeit, lp, 40 * 60, prompt)
    try:
        erg = json.loads((arbeit / "prozess.json").read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        ende = D.log_tail(lp, 15)
        if D.LIMIT_RE.search(D.limit_text(ende)):          # Codex im Limit: melden statt alle 2 Min. neu zu versuchen
            D.limit_hit("codex", D.limit_text(ende), cfg)
            raise RuntimeError("Codex im Limit – Prozess-Lernen wartet auf die Freigabe")
        raise RuntimeError(f"kein prozess.json (Protokoll {lp})")

    # agent-host: Patch nur über erlaubte Dateien, Syntax muss stimmen
    D.git(ah, "add", "-A")
    dateien = [x for x in D.git(ah, "diff", "--cached", "--name-only").stdout.split() if x]
    verboten = [x for x in dateien if not ERLAUBTE_DATEIEN.match(x)]
    if verboten:
        raise RuntimeError(f"Patch ändert nicht erlaubte Dateien: {verboten}")
    patch = None
    if dateien:
        for x in dateien:
            f = ah / x
            if f.suffix == ".py" and f.exists():
                subprocess.run(["python3", "-m", "py_compile", str(f)], check=True, capture_output=True)
            elif x.startswith("bin/") and f.exists() and f.read_text(errors="replace").startswith("#!/usr/bin/env bash"):
                subprocess.run(["bash", "-n", str(f)], check=True, capture_output=True)
        patch = arbeit / "agent-host.patch"
        patch.write_text(D.git(ah, "diff", "--cached", "--binary").stdout)

    # Regelwerk: Patch (wird nach der Freigabe zusammen mit dem agent-host-Patch ein Pull Request auf GitHub)
    patch_rw = None
    D.git(rw, "add", "-A")
    if D.git(rw, "diff", "--cached", "--name-only").stdout.strip():
        patch_rw = arbeit / "regelwerk.patch"
        patch_rw.write_text(D.git(rw, "diff", "--cached", "--binary").stdout)

    with locked_json("prozess") as s:
        for k in auswahl:
            if k in s.get("signale", {}):
                s["signale"][k]["status"] = "bearbeitet"
                s["signale"][k]["vorschlag"] = vid
        s.setdefault("vorschlaege", {})[vid] = {
            "titel": erg.get("titel", "Prozess-Korrektur"), "problem": erg.get("problem", ""), "ursache": erg.get("ursache", ""),
            "korrektur": erg.get("korrektur", ""), "risiko": erg.get("risiko", ""), "empfehlung": erg.get("empfehlung", ""),
            "signale": list(auswahl), "patch": str(patch) if patch else None, "dateien": dateien,
            "patch_regelwerk": str(patch_rw) if patch_rw else None,
            "status": "wartet" if (patch or patch_rw) else "info", "zeit": datetime.now().isoformat(timespec="seconds"),
            "gemeldet": None, "log": str(lp)}
    D.journal("prozess_vorschlag", id=vid, titel=erg.get("titel"), dateien=dateien, regelwerk=bool(patch_rw),
              signale=list(auswahl))


# ================================================================ 3. Telegram

def nachricht(vid, v):
    teile = [tr("🛠 <b>Prozess-Verbesserung</b> · {titel}", titel=esc(v['titel'])),
             tr("<b>Problem:</b> {inhalt}", inhalt=esc(kurz_fuer_handy(v['problem'], 260))),
             tr("<b>Ursache:</b> {inhalt}", inhalt=esc(kurz_fuer_handy(v['ursache'], 260))),
             tr("<b>Korrektur:</b> {inhalt}", inhalt=esc(kurz_fuer_handy(v['korrektur'], 300)))]
    if v.get("risiko"):
        teile.append(tr("<b>Risiko:</b> {inhalt}", inhalt=esc(kurz_fuer_handy(v['risiko'], 160))))
    if v["status"] == "info":
        teile.append(tr("<b>Empfehlung:</b> {inhalt}", inhalt=esc(kurz_fuer_handy(v.get('empfehlung') or '–', 300))))
        return "\n".join(teile), None
    teile.append(tr("<i>Übernehmen: wird geprüft und als Pull Request angelegt; nach deinem Merge kommt sie mit der "
                    "nächsten Version auf alle Maschinen.</i>"))
    return "\n".join(teile), [[{"text": tr("✅ Übernehmen"), "callback_data": f"proz_ok|{vid}"},
                               {"text": tr("❌ Ablehnen"), "callback_data": f"proz_nein|{vid}"}]]


def _vorschlaege_melden(D, st):
    for vid, v in (st.get("vorschlaege") or {}).items():
        if v["status"] in ("wartet", "info") and not v.get("gemeldet"):
            text, knoepfe = nachricht(vid, v)
            D.notify(text, knoepfe)
            v["gemeldet"] = v["status"]
            if v["status"] == "info":
                v["status"] = "erledigt"
        elif v["status"] == "eingespielt" and v.get("gemeldet") != "eingespielt":
            D.notify(tr("✅ <b>Prozess-Verbesserung eingespielt</b> · {titel}\nAusgerollt mit {commit}.", titel=esc(v['titel']),
                        commit=esc(v.get('commit', '')[:8])))
            v["gemeldet"] = "eingespielt"
            D.journal("prozess_eingespielt", id=vid, titel=v["titel"], commit=v.get("commit"))
        elif v["status"] == "fehlgeschlagen" and v.get("gemeldet") != "fehlgeschlagen":
            D.notify(tr("⚠️ <b>Prozess-Verbesserung nicht eingespielt</b> · {titel}\n{fehler}\nDie Signale werden neu bewertet.",
                        titel=esc(v['titel']), fehler=esc(kurz_fuer_handy(v.get('fehler', ''), 300))))
            v["gemeldet"] = "fehlgeschlagen"
            for k in v.get("signale", []):
                if k in st.get("signale", {}):
                    st["signale"][k]["status"] = "offen"
            D.journal("prozess_fehlgeschlagen", id=vid, titel=v["titel"], fehler=v.get("fehler"))
