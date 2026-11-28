"""Rollout: Register – was wohin ausgerollt wird. Eine Quelle für Dashboard, Guide, Telegram und Dispatcher.

Liegt im Host-Zustand (state/rollout_register.json), nicht im Repo: Ketten, Stages und Ziele sollen sich ohne PR
ändern lassen. Jede Änderung steht mit Wer/Wann im Verlauf (state/rollout_verlauf.jsonl).

Projekt:
  kette:       [dev, staging, prod]                 Reihenfolge der Stages (frei wählbar)
  stages:      {<stage>: {regel, gesperrt, ziele: [...]}}
                 regel: auto (jede neue Version) | nach_vorstufe (wenn die vorige Stage grün ist) | knopf
  artefakte:   [{name, dockerfile, kontext}]        gebaut auf dem Host, oder {name, extern: true} (baut die CI)
  registry:    {anbieter, zugang, adresse}           wohin Images gehen, z. B. registry.digitalocean.com/beispiel
  bauen:       auto | knopf                         neue Version bei jedem Merge auf main bauen?
  versionierung: {start: 0.1.0}
Ziel:
  {id, anbieter, zugang, laufzeit, parameter: {...}, smoke: URL, zeitlimit_min, smoke_rueckrollen: true}
"""
import json
import re
from datetime import datetime

import rollout_anbieter as anbieter
import rollout_geheim as geheim
import rollout_laufzeiten as laufzeiten
from hostlib import STATE_DIR, locked_json, read_json

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,30}$")
PROJEKT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,60}$")
REGELN = {"auto": "automatisch bei jeder neuen Version", "nach_vorstufe": "automatisch, wenn die vorige Stage grün ist",
          "knopf": "nur auf Knopfdruck"}


class RegisterFehler(ValueError):
    pass


def jetzt():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def verlauf(ereignis, wer="?", **daten):
    """Protokoll aller Änderungen und Aufträge (eine JSON-Zeile je Ereignis, nie Geheimnisse)."""
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    with locked_json("rollout_verlauf_sperre"):
        with open(STATE_DIR / "rollout_verlauf.jsonl", "a") as f:
            f.write(json.dumps({"zeit": jetzt(), "ereignis": ereignis, "wer": wer, **daten}, ensure_ascii=False) + "\n")


def verlauf_lesen(n=200, projekt=None):
    try:
        zeilen = (STATE_DIR / "rollout_verlauf.jsonl").read_text().splitlines()
    except FileNotFoundError:
        return []
    out = []
    for z in reversed(zeilen):
        try:
            e = json.loads(z)
        except ValueError:
            continue
        if projekt and e.get("projekt") != projekt:
            continue
        out.append(e)
        if len(out) >= n:
            break
    return out


def alle():
    return read_json("rollout_register").get("projekte") or {}


def projekt(name):
    p = alle().get(name)
    if not p:
        raise RegisterFehler(f"Projekt „{name}“ hat keine Rollout-Einrichtung")
    return p


def hat(name):
    return name in alle()


def ziel(p, stage, ziel_id):
    for z in (p["stages"].get(stage) or {}).get("ziele") or []:
        if z["id"] == ziel_id:
            return z
    raise RegisterFehler(f"Ziel „{ziel_id}“ gibt es in {stage} nicht")


# -------------------------------------------------------------------- Prüfen

def _pruefe_ziel(z, artefakte, ids):
    if not isinstance(z, dict):
        raise RegisterFehler("Ziel muss ein Objekt sein")
    if not NAME_RE.match(str(z.get("id") or "")):
        raise RegisterFehler(f"Ziel-ID „{z.get('id')}“: nur a–z, 0–9 und Bindestrich")
    if z["id"] in ids:
        raise RegisterFehler(f"Ziel-ID „{z['id']}“ doppelt")
    ids.add(z["id"])
    a = anbieter.hole(z.get("anbieter"))
    lz = laufzeiten.hole(z.get("laufzeit"))
    laufzeiten.pruefe_kombination(a.name, lz.name)
    if a.geheimnis_typ:
        if not z.get("zugang"):
            raise RegisterFehler(f"Ziel {z['id']}: Zugang für {a.titel} fehlt")
        geheim.pruefe_name(z["zugang"])
    p = z.setdefault("parameter", {}) or {}
    if not isinstance(p, dict):
        raise RegisterFehler(f"Ziel {z['id']}: parameter muss ein Objekt sein")
    for f in lz.parameter:
        if "standard" in f and p.get(f["name"]) in (None, ""):
            p[f["name"]] = f["standard"]
        if f.get("pflicht", True) and p.get(f["name"]) in (None, "", [], {}):
            raise RegisterFehler(f"Ziel {z['id']} ({lz.titel}): „{f['name']}“ fehlt – {f['titel']}")
    if lz.name == "kubernetes":
        modus = p.get("modus") or "helm"
        if modus not in ("helm", "images"):
            raise RegisterFehler(f"Ziel {z['id']}: modus muss helm oder images sein")
        if modus == "helm" and not p.get("chart"):
            raise RegisterFehler(f"Ziel {z['id']}: Helm braucht „chart“")
        if modus == "images" and not p.get("objekte"):
            raise RegisterFehler(f"Ziel {z['id']}: Modus images braucht „objekte“")
        if not p.get("kubeconfig_zugang"):
            if not a.cluster_parameter:
                raise RegisterFehler(f"Ziel {z['id']}: {a.titel} hat kein verwaltetes Kubernetes – kubeconfig_zugang angeben")
            for f in a.cluster_parameter:
                if f.get("pflicht", True) and not p.get(f["name"]):
                    raise RegisterFehler(f"Ziel {z['id']}: „{f['name']}“ fehlt – {f['titel']}")
    for k in ("ssh_zugang", "kubeconfig_zugang"):
        if p.get(k):
            geheim.pruefe_name(p[k])
    namen = {x["name"] for x in artefakte}
    for art in _artefakt_bezuege(lz.name, p):
        if art not in namen:
            raise RegisterFehler(f"Ziel {z['id']}: Artefakt „{art}“ ist nicht definiert ({', '.join(sorted(namen)) or 'keine'})")
    if z.get("smoke") and not re.match(r"^https?://", str(z["smoke"])):
        raise RegisterFehler(f"Ziel {z['id']}: smoke muss eine http(s)-URL sein")
    z["zeitlimit_min"] = int(z.get("zeitlimit_min") or 15)
    if not 1 <= z["zeitlimit_min"] <= 120:
        raise RegisterFehler("zeitlimit_min: 1–120")
    z.setdefault("smoke_rueckrollen", True)
    return z


def _artefakt_bezuege(laufzeit, p):
    if laufzeit == "kubernetes":
        return [o.get("artefakt") for o in p.get("objekte") or [] if o.get("artefakt")]
    if laufzeit == "do-app":
        return list((p.get("komponenten") or {}).values())
    if laufzeit == "aws-ecs":
        return list((p.get("container") or {}).values())
    if laufzeit in ("cloud-run", "azure-containerapp") and p.get("artefakt"):
        return [p["artefakt"]]
    return []


def pruefe_projekt(name, cfg):
    if not PROJEKT_RE.match(name or ""):
        raise RegisterFehler("Projektname ungültig")
    if not isinstance(cfg, dict):
        raise RegisterFehler("Einrichtung muss ein Objekt sein")
    kette = cfg.get("kette") or []
    if not kette or len(set(kette)) != len(kette) or not all(NAME_RE.match(str(s)) for s in kette):
        raise RegisterFehler("kette: Liste eindeutiger Stage-Namen (a–z, 0–9, -), z. B. [dev, staging, prod]")
    stages = cfg.get("stages") or {}
    if set(stages) != set(kette):
        raise RegisterFehler(f"stages und kette passen nicht zusammen: {sorted(set(stages) ^ set(kette))}")
    artefakte = cfg.get("artefakte") or []
    namen = set()
    for a in artefakte:
        if not NAME_RE.match(str(a.get("name") or "")) or a["name"] in namen:
            raise RegisterFehler(f"Artefakt-Name „{a.get('name')}“ ungültig oder doppelt")
        namen.add(a["name"])
        if not a.get("extern") and not (a.get("dockerfile") or a.get("befehl")):
            raise RegisterFehler(f"Artefakt {a['name']}: dockerfile (oder befehl, oder extern: true) fehlt")
    if not artefakte:
        raise RegisterFehler("Mindestens ein Artefakt (Container-Image) angeben")
    reg = cfg.get("registry") or {}
    if not reg.get("adresse"):
        raise RegisterFehler("registry.adresse fehlt, z. B. registry.digitalocean.com/<name>")
    if reg.get("anbieter"):
        anbieter.hole(reg["anbieter"])
    if reg.get("zugang"):
        geheim.pruefe_name(reg["zugang"])
    for s in kette:
        st = stages[s] or {}
        if st.get("regel", "knopf") not in REGELN:
            raise RegisterFehler(f"Stage {s}: regel muss {', '.join(REGELN)} sein")
        if st.get("regel") == "nach_vorstufe" and kette.index(s) == 0:
            raise RegisterFehler(f"Stage {s} ist die erste – „nach_vorstufe“ geht dort nicht")
        st.setdefault("regel", "knopf")
        st.setdefault("gesperrt", False)
        ids = set()
        st["ziele"] = [_pruefe_ziel(z, artefakte, ids) for z in st.get("ziele") or []]
        stages[s] = st
    if cfg.get("bauen", "knopf") not in ("auto", "knopf"):
        raise RegisterFehler("bauen: auto oder knopf")
    cfg.setdefault("bauen", "auto" if stages[kette[0]]["regel"] == "auto" else "knopf")
    cfg.setdefault("versionierung", {"start": "0.1.0"})
    return cfg


# -------------------------------------------------------------------- Ändern

def projekt_setzen(name, cfg, wer="?"):
    cfg = pruefe_projekt(name, json.loads(json.dumps(cfg)))
    with locked_json("rollout_register") as r:
        alt = (r.setdefault("projekte", {})).get(name)
        cfg["geaendert"], cfg["geaendert_von"] = jetzt(), wer
        r["projekte"][name] = cfg
    verlauf("projekt_neu" if not alt else "projekt_geaendert", wer, projekt=name)
    return cfg


def projekt_loeschen(name, wer="?"):
    with locked_json("rollout_register") as r:
        if not (r.get("projekte") or {}).pop(name, None):
            raise RegisterFehler(f"Projekt „{name}“ gibt es nicht")
    verlauf("projekt_geloescht", wer, projekt=name)


def _aendern(name, fn, ereignis, wer, **daten):
    with locked_json("rollout_register") as r:
        p = (r.get("projekte") or {}).get(name)
        if not p:
            raise RegisterFehler(f"Projekt „{name}“ hat keine Rollout-Einrichtung")
        neu = json.loads(json.dumps(p))
        fn(neu)
        neu = pruefe_projekt(name, neu)
        neu["geaendert"], neu["geaendert_von"] = jetzt(), wer
        r["projekte"][name] = neu
    verlauf(ereignis, wer, projekt=name, **daten)
    return neu


def stage_setzen(name, stage, daten, wer="?", position=None):
    """Stage anlegen oder ändern (regel, gesperrt, ziele). position: Index in der Kette für neue Stages."""
    def fn(p):
        if stage not in p["kette"]:
            p["kette"].insert(len(p["kette"]) if position is None else int(position), stage)
        p["stages"][stage] = {**(p["stages"].get(stage) or {"ziele": []}), **daten}
    return _aendern(name, fn, "stage_gesetzt", wer, stage=stage)


def stage_loeschen(name, stage, wer="?"):
    def fn(p):
        if stage not in p["kette"]:
            raise RegisterFehler(f"Stage {stage} gibt es nicht")
        p["kette"].remove(stage)
        p["stages"].pop(stage)
    return _aendern(name, fn, "stage_geloescht", wer, stage=stage)


def kette_setzen(name, kette, wer="?"):
    def fn(p):
        if set(kette) != set(p["kette"]):
            raise RegisterFehler("Neue Reihenfolge muss genau dieselben Stages enthalten")
        p["kette"] = list(kette)
    return _aendern(name, fn, "kette_gesetzt", wer, kette=list(kette))


def sperren(name, stage, an, grund="", wer="?"):
    def fn(p):
        if stage not in p["stages"]:
            raise RegisterFehler(f"Stage {stage} gibt es nicht")
        p["stages"][stage]["gesperrt"] = bool(an)
        p["stages"][stage]["sperrgrund"] = grund[:200] if an else ""
    return _aendern(name, fn, "gesperrt" if an else "entsperrt", wer, stage=stage, grund=grund[:200])


def ziel_setzen(name, stage, z, wer="?"):
    def fn(p):
        if stage not in p["stages"]:
            raise RegisterFehler(f"Stage {stage} gibt es nicht")
        ziele = [x for x in p["stages"][stage].get("ziele") or [] if x["id"] != z.get("id")]
        p["stages"][stage]["ziele"] = ziele + [z]
    return _aendern(name, fn, "ziel_gesetzt", wer, stage=stage, ziel=z.get("id"))


def ziel_loeschen(name, stage, ziel_id, wer="?"):
    def fn(p):
        vorher = p["stages"].get(stage, {}).get("ziele") or []
        p["stages"][stage]["ziele"] = [x for x in vorher if x["id"] != ziel_id]
        if len(vorher) == len(p["stages"][stage]["ziele"]):
            raise RegisterFehler(f"Ziel {ziel_id} gibt es in {stage} nicht")
    return _aendern(name, fn, "ziel_geloescht", wer, stage=stage, ziel=ziel_id)


def katalog():
    """Was es gibt – für Guide und Dashboard-Formulare."""
    return {
        "anbieter": {n: {"titel": a.titel, "zugang_typ": a.geheimnis_typ, "werkzeug": a.werkzeug,
                         "cluster_parameter": a.cluster_parameter, "registry_beispiel": a.registry_beispiel}
                     for n, a in anbieter.ANBIETER.items()},
        "laufzeiten": {n: {"titel": l.titel, "parameter": l.parameter, "nur_mit": sorted(laufzeiten.PASST.get(n, []))}
                       for n, l in laufzeiten.LAUFZEITEN.items()},
        "zugang_typen": geheim.TYPEN,
        "regeln": REGELN,
    }
