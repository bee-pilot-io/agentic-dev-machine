"""Rechte im Web-Zugang: welcher Benutzer welche Reiter und Projekte sehen darf.

Der Web-Zugang (chat-host/web.mjs) meldet den Benutzer an (ein Token je Benutzer, Liste in benutzer.json) und reicht
seine Rechte im Kopf X-AAO-Benutzer an diesen Server weiter. Ohne diesen Kopf kommt die Anfrage direkt über localhost
(VS Code, SSH-Weiterleitung, das eigene Admin-Token) – dann gilt wie bisher: alles erlaubt. Den Kopf zu fälschen
bringt nichts: Wer 127.0.0.1:8787 direkt erreicht, kann ihn auch einfach weglassen. web.mjs entfernt ihn aus jeder
Anfrage von außen und setzt ihn selbst.

Bereiche (Reiter): flow, telegram, rollout, lokal. Dazu einstellungen (an/aus). Chat, Claude-Sitzungen und alles, was
die ganze Maschine betrifft (Budget, Extra-Credits, Zugänge im Rollout, Benutzerverwaltung, Tunnel), nur für Admins.
Projekte: Liste der Projektnamen (host/projekte/*.yaml, Feld project) oder None = alle, auch künftige.
"""
import json
from urllib.parse import unquote

KOPF = "X-AAO-Benutzer"
BEREICHE = ("flow", "telegram", "rollout", "lokal")
HOST_PROJEKT = "Agent-Host"


class Rechte:
    def __init__(self, d):
        d = d if isinstance(d, dict) else {}
        self.name = str(d.get("name") or "?")[:60]
        self.admin = d.get("admin") is True
        self.bereiche = {b for b in (d.get("bereiche") or []) if b in BEREICHE}
        self.einstellungen = d.get("einstellungen") is True
        p = d.get("projekte")
        self.projekte = None if p is None or p == ["*"] else frozenset(str(x) for x in p if isinstance(x, str))

    @property
    def erlaubt(self):
        """None = alle Projekte, sonst die Menge der erlaubten Projektnamen."""
        return None if self.admin else self.projekte

    def projekt_ok(self, projekt):
        """Jobs des Agent-Hosts (Prozess-Lernen, Rückschau) betreffen die ganze Maschine: nur Admins."""
        if self.admin:
            return True
        if not projekt or projekt == HOST_PROJEKT:
            return False
        return self.projekte is None or projekt in self.projekte

    def darf(self, bereich):
        if self.admin:
            return True
        if bereich == "einstellungen":
            return self.einstellungen
        return bereich in self.bereiche


def aus_kopf(headers):
    """Rechte aus dem Kopf X-AAO-Benutzer; None = Anfrage direkt über localhost (alles erlaubt).
    Ein unlesbarer Kopf ergibt einen Benutzer ohne Rechte (lieber zu wenig als zu viel)."""
    roh = headers.get(KOPF)
    if roh is None:
        return None
    try:
        return Rechte(json.loads(unquote(roh)))
    except ValueError:
        return Rechte({})


# Rollout-CLI: Befehl → wo das Projekt steht (Index in args oder Option); None = betrifft die ganze Maschine (Admin)
ROLLOUT_PROJEKT = {
    "projekt-setzen": 0, "projekt-loeschen": 0, "stage-setzen": 0, "stage-loeschen": 0, "kette-setzen": 0,
    "sperren": 0, "ziel-setzen": 0, "ziel-loeschen": 0, "hosting-auftrag": 1, "auftrag": "projekt",
    "lokal-start": 0, "lokal-stop": 0, "lokal-env-setzen": 0,
    "geheimnis-setzen": None, "geheimnis-loeschen": None, "geheimnis-anfordern": None, "werkzeuge-laden": None,
}

NUR_ADMIN = "nur für Admins"
KEIN_RECHT = "kein Recht für diesen Bereich"
KEIN_PROJEKT = "kein Recht für dieses Projekt"


def _bereich_get(pfad, q):
    if pfad in ("/api/i18n", "/api/logo", "/api/logo.json", "/api/extra", "/api/layout"):
        return ""                                  # für jeden angemeldeten Benutzer (Sprache, Logo, Anzeige)
    if pfad in ("/api/flow", "/api/entscheidungen"):
        return "flow"
    if pfad == "/api/stream":
        return "flow" if "log" in q else None      # Claude-Sitzungen gehören zum Chat
    if pfad in ("/api/telegram", "/api/telegram/bild"):
        return "telegram"
    if pfad in ("/api/rollout", "/api/rollout/werkzeuge", "/api/rollout/log"):
        return "rollout"
    if pfad in ("/api/lokal", "/api/lokal/env", "/api/lokal/stream"):
        return "lokal"
    if pfad == "/api/einstellungen" or pfad.startswith("/api/einstellungen/"):
        return None if pfad in NUR_ADMIN_EINSTELLUNGEN else "einstellungen"
    return None                                    # unbekannt oder Admin-Sache (/api/sessions …)


def _bereich_post(pfad, d):
    if pfad in ("/api/aktualisieren", "/api/steuerung", "/api/entscheidung"):
        return "flow"                              # /api/layout (Anordnung der Kacheln gilt für alle): nur Admins
    if pfad in ("/api/telegram/senden", "/api/telegram/knopf"):
        return "telegram"
    if pfad == "/api/rollout":
        return "lokal" if str(d.get("befehl") or "").startswith("lokal-") else "rollout"
    if pfad.startswith("/api/einstellungen/"):
        return None if pfad in NUR_ADMIN_EINSTELLUNGEN else "einstellungen"
    return None                                    # /api/budget, /api/extra: ganze Maschine


NUR_ADMIN_EINSTELLUNGEN = ("/api/einstellungen/benutzer", "/api/einstellungen/tunnel")


def pruefe_get(r, pfad, q):
    """Fehlertext oder None (erlaubt). q: parse_qs der Anfrage."""
    if r is None or r.admin:
        return None
    b = _bereich_get(pfad, q)
    if b is None:
        return NUR_ADMIN
    if b and not r.darf(b):
        return KEIN_RECHT
    eins = lambda k: (q.get(k) or [""])[0]
    if pfad in ("/api/lokal/env", "/api/lokal/stream") and not r.projekt_ok(eins("projekt")):
        return KEIN_PROJEKT
    return None                  # /api/flow?projekt=…: ein nicht erlaubtes Projekt ignoriert flow_overview (zeigt dann alle erlaubten)


def pruefe_post(r, pfad, d):
    if r is None or r.admin:
        return None
    b = _bereich_post(pfad, d)
    if b is None:
        return NUR_ADMIN
    if not r.darf(b):
        return KEIN_RECHT
    if pfad == "/api/steuerung":
        if not d.get("projekt"):
            return "den ganzen Dispatcher steuern nur Admins"
        if not r.projekt_ok(d.get("projekt")):
            return KEIN_PROJEKT
    if pfad == "/api/entscheidung":
        if d.get("typ") == "budget":
            return NUR_ADMIN
        if not r.projekt_ok(d.get("projekt")):
            return KEIN_PROJEKT
    if pfad == "/api/rollout":
        befehl = str(d.get("befehl") or "")
        if befehl not in ROLLOUT_PROJEKT:
            return NUR_ADMIN if befehl else None
        wo = ROLLOUT_PROJEKT[befehl]
        if wo is None:
            return NUR_ADMIN
        args = d.get("args") or []
        projekt = (d.get("optionen") or {}).get(wo) if isinstance(wo, str) else (args[wo] if len(args) > wo else None)
        if not projekt or not r.projekt_ok(str(projekt)):
            return KEIN_PROJEKT
    return None


# ---------------------------------------------------------------- Antworten filtern

def _alles(r):
    return r is None or r.admin


def entscheidungen(r, liste):
    if _alles(r):
        return liste
    return [x for x in liste if x.get("projekt") and r.projekt_ok(x["projekt"])]


def rollout(r, d):
    """Rollout-Übersicht: nur erlaubte Projekte, ihre Aufträge und ihr Verlauf. Zugänge (Geheimnisse) nur mit Namen
    und Typ – Werte liefert die CLI ohnehin nie."""
    if _alles(r) or not isinstance(d, dict) or not d.get("ok", True):
        return d
    ok = r.projekt_ok
    d = dict(d)
    if isinstance(d.get("projekte"), dict):
        d["projekte"] = {k: v for k, v in d["projekte"].items() if ok(k)}
    if isinstance(d.get("hosting"), dict):
        d["hosting"] = {k: v for k, v in d["hosting"].items() if ok(k)}
    for k in ("auftraege", "verlauf"):
        if isinstance(d.get(k), list):
            d[k] = [x for x in d[k] if isinstance(x, dict) and x.get("projekt") and ok(x["projekt"])]
    if isinstance(d.get("host_projekte"), list):
        d["host_projekte"] = [p for p in d["host_projekte"] if ok(p)]
    return d


def lokal(r, d):
    if _alles(r) or not isinstance(d, dict) or not isinstance(d.get("lokal"), dict):
        return d
    return {**d, "lokal": {k: v for k, v in d["lokal"].items() if r.projekt_ok(k)}}


def telegram_bots(r, bots):
    """Je Projekt ein Bot (Name = Projekt), dazu _host für die ganze Maschine (nur Admins)."""
    return bots if _alles(r) else [b for b in bots if b != "_host" and r.projekt_ok(b)]


def einstellungen(r, d):
    if _alles(r) or not isinstance(d, dict) or not isinstance(d.get("projekte"), list):
        return d
    return {**d, "projekte": [p for p in d["projekte"] if r.projekt_ok(p.get("project") or p.get("name"))]}


def oeffentlich(r):
    """Für die Oberfläche: was darf der angemeldete Benutzer (None-Rechte = Admin über localhost)."""
    if r is None:
        return {"name": None, "admin": True, "bereiche": list(BEREICHE), "einstellungen": True, "projekte": None}
    return {"name": r.name, "admin": r.admin, "bereiche": list(BEREICHE) if r.admin else sorted(r.bereiche),
            "einstellungen": r.darf("einstellungen"), "projekte": None if r.erlaubt is None else sorted(r.erlaubt)}
