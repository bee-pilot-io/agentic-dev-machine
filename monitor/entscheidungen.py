"""Offene Entscheidungen für den Wizard der Karte „Braucht dich“ (25.11.2026).
Läuft als Benutzer agent (dessen ADO-Zugang) und gibt eine JSON-Liste auf stdout aus. Aufruf durch den Monitor-Server.

Arten (typ):
- frage       needs-human bzw. Label „klaerung“ (Ticket im Backlog) mit Fragen nach templates/fragen.md (F1, F2 … mit
              Optionen und Empfehlung); die Antwort entfernt needs-human bzw. klaerung – der Host plant danach neu
- eskalation  needs-human nach Review-Runden, Ticket-Lotse oder Hänger: noch eine Runde, übernehmen, selbst ansehen
- blockiert   blocked ohne needs-human: erneut versuchen, selbst ansehen
- freigabe    vom Flow vorgeschlagene bzw. aus einer Aufteilung stammende Items in New: freigeben (+ vorziehen)
- budget      API-Rückfall nahe am Tagesbudget: Stufe wählen
Antworten gehen über den Bot (Eingabe „entscheidung“), wie Knöpfe und Antworten in Telegram."""
import json
import os
import re
import sys
sys.path.insert(0, os.path.expanduser("~/agent-host"))
from hostlib import (BUDGET_STUFEN, ado_projekt, api_kosten_heute, api_tagesbudget, has_tag, html_to_text,  # noqa: E402
                     load_config, parse_fragen, read_json, tracker_client)

ado = tracker_client()            # ADO oder Linear + GitHub – je nach Rechner (tracker in host.yaml)
cfg = load_config()
ORG = cfg.get("org", "")
MARKER_ESKALATION = ("Ticket-Lotse: mensch", "Review-Runden ohne Bestehen", "Entscheidung per Telegram",
                     "Wie weiter?", "ohne Fortschritt")
ESK_OPTIONEN = [
    {"aktion": "esc_retry", "label": "Noch eine Runde", "text": "Nacharbeit mit den offenen Befunden; der Agent macht weiter."},
    {"aktion": "esc_accept", "label": "Übernehmen + Folge-Item", "text": "PR wird übernommen, offene Befunde landen als Folge-Item im Backlog."},
    {"aktion": "esc_hold", "label": "Ich schaue selbst", "text": "Ticket ruht, bis du dich meldest."},
]
BLK_OPTIONEN = [
    {"aktion": "blk_retry", "label": "Erneut versuchen", "text": "Blocker entfernen, der Agent prüft, ob das Hindernis noch besteht."},
    {"aktion": "esc_hold", "label": "Ich schaue selbst", "text": "Ticket bleibt blockiert."},
]
FREI_OPTIONEN = [
    {"aktion": "ready", "label": "Freigeben", "text": "Auf Ready for Agent – der Flow plant es ein."},
    {"aktion": "ready_exp", "label": "Freigeben + vorziehen", "text": "Ready for Agent mit expedite – kommt als Nächstes dran."},
    {"aktion": "spaeter", "label": "Später", "text": "Bleibt in New."},
]


def kurz(t, n):
    t = re.sub(r"\*\*(Info von Agent:|Agent-Host:)\*\*", "", t or "")
    t = re.sub(r"\s+", " ", t.replace("**", "")).strip()
    return t if len(t) <= n else t[:n - 1] + "…"


def link(p, wid, it=None):
    url = ((it or {}).get("fields") or {}).get("Linear.Url")      # Linear liefert die Issue-URL mit
    return url or f"https://dev.azure.com/{ORG}/{ado_projekt(p)}/_workitems/edit/{wid}"


def feld(text, name):
    m = re.search(rf"\*\*{name}:\*\*\s*(.+?)(?=\n\s*\*\*[A-ZÄÖÜ][^*]*:\*\*|\Z)", text, re.S)
    return kurz(m.group(1), 600) if m else ""


def eskalation_empfehlung(text):
    """Empfehlung aus dem Lotse-Text (Vorschläge 1./2./3. mit ⭐ bzw. „Empfehlung“) auf eine Aktion abbilden."""
    for z in re.findall(r"^\s*\d\.\s*(.+)$", text, re.M):
        if "⭐" in z or "Empfehlung" in z:
            z = z.lower()
            if "übernehm" in z or "akzept" in z or "merge" in z:
                return "esc_accept"
            if "selbst" in z or "anhalten" in z or "später" in z:
                return "esc_hold"
            return "esc_retry"
    if "Schutzregel: Übernahme nicht erlaubt" in text:       # Lotse hätte übernommen, durfte aber nicht
        return "esc_accept"
    return "esc_retry"


try:
    ICH = (ado.me() or {}).get("id")      # Konto des Agent-Hosts: seine Kommentare sind die Seite „Agent“ im Chat
except Exception:
    ICH = None
AGENT_ANFANG = ("**Info von Agent:", "**Agent-Host", "## 🧭", "## 🗺", "## ❓", "## ✅", "## 🏁")


def verlauf(kommentare, texte):
    """Gespräch zum Ticket für das Chatfenster: älteste zuerst, höchstens 12 Beiträge."""
    v = []
    for c, t in list(zip(kommentare, texte))[:12][::-1]:
        if not t.strip():
            continue
        von, name = (c.get("createdBy") or {}), ""
        m = re.match(r"\s*\*\*Antwort von (.+?) via [^*]+:\*\*", t)     # Antwort aus Telegram/Dashboard, vom Host-Konto geschrieben
        if m:
            agent, name = False, m.group(1)
        else:
            agent = (ICH and von.get("id") == ICH) or t.lstrip().startswith(AGENT_ANFANG)
        v.append({"id": c.get("id"), "von": "agent" if agent else "mensch", "name": name or von.get("displayName") or "",
                  "zeit": c.get("createdDate") or "", "text": t.strip()[:4000]})
    return v


out = []
for p in cfg["projects"]:
    P = p["project"]
    # Tracker-neutral: offene Items (New … In Review) einmal holen, Markierungen hier filtern (kein WIQL)
    offen_ids = ado.offene_item_ids(P)
    offen = ado.items(P, offen_ids) if offen_ids else []
    for it in [x for x in offen if has_tag(x, "needs-human") or has_tag(x, "blocked") or has_tag(x, "klaerung")]:
        f, wid = it["fields"], it["id"]
        klaerung = has_tag(it, "klaerung")      # Fragen der Planung, Ticket wartet im Backlog auf Antworten
        if f.get("Custom.AutonomyLevel") == "Human Only" or (f["System.State"] == "New" and not klaerung):
            continue                     # New + needs-human = bewusst angehalten (Stopp des Menschen), keine Frage
        basis = {"projekt": P, "wid": wid, "titel": f["System.Title"], "status": f["System.State"], "link": link(P, wid, it)}
        kommentare = ado.comments(P, wid, top=15)                                          # neueste zuerst
        texte = [html_to_text(c.get("text", "")) for c in kommentare]
        kid = lambda i: (kommentare[i].get("id") if i is not None and i < len(kommentare) else 0)
        basis["verlauf"] = verlauf(kommentare, texte)
        if klaerung:
            frage_idx = next((i for i, t in enumerate(texte) if parse_fragen(t)), None)
            if frage_idx is not None:
                out.append(dict(basis, typ="frage", klaerung=True, fragen=parse_fragen(texte[frage_idx]), kommentar_id=kid(frage_idx),
                                schluessel=f"frage|{P}|{wid}|{kid(frage_idx)}"))
            continue
        if has_tag(it, "needs-human"):
            frage_idx = next((i for i, t in enumerate(texte) if parse_fragen(t)), None)
            esk_idx = next((i for i, t in enumerate(texte) if any(m in t for m in MARKER_ESKALATION)), None)
            if frage_idx is not None and (esk_idx is None or frage_idx <= esk_idx):
                out.append(dict(basis, typ="frage", fragen=parse_fragen(texte[frage_idx]), kommentar_id=kid(frage_idx),
                                schluessel=f"frage|{P}|{wid}|{kid(frage_idx)}"))
                continue
            t = texte[esk_idx] if esk_idx is not None else (texte[0] if texte else "")
            kontext = " · ".join(x for x in (feld(t, "Ursache"), feld(t, "Begründung"), feld(t, "Frage")) if x) or kurz(t, 700)
            out.append(dict(basis, typ="eskalation", kontext=kontext, optionen=ESK_OPTIONEN,
                            empfehlung=eskalation_empfehlung(t), schluessel=f"eskalation|{P}|{wid}|{kid(esk_idx if esk_idx is not None else 0)}"))
        else:
            grund = next((kurz(t, 600) for t in texte if "blocked" in t or "Blocker" in t or "blockiert" in t),
                         kurz(texte[0], 600) if texte else "")
            out.append(dict(basis, typ="blockiert", kontext=grund, optionen=BLK_OPTIONEN, empfehlung="blk_retry",
                            schluessel=f"blockiert|{P}|{wid}|{kid(0)}"))

    # Freigaben: Teile aus Aufteilungen und die Kandidaten der letzten Leerlauf-Meldung, die noch in New stehen
    kandidaten = set()
    try:
        for zeile in reversed((os.path.expanduser("~/agent-host/journal/") and
                               open(sorted(__import__("glob").glob(os.path.expanduser("~/agent-host/journal/*.jsonl")))[-1])
                               .read().splitlines())[-3000:]):
            e = json.loads(zeile)
            if e.get("ereignis") == "leerlauf" and e.get("projekt") == P:
                kandidaten |= set(e.get("kandidaten") or [])
                break
    except (OSError, ValueError, IndexError):
        pass
    neu = {x["id"] for x in offen if x["fields"]["System.State"] == "New" and has_tag(x, "aus-aufteilung")}
    nachladen = sorted(set(kandidaten) - {x["id"] for x in offen})
    for it in [x for x in offen if x["id"] in neu or x["id"] in kandidaten] + (ado.items(P, nachladen) if nachladen else []):
        f = it["fields"]
        if f["System.State"] != "New" or f.get("Custom.AutonomyLevel") == "Human Only" or has_tag(it, "needs-human"):
            continue
        herkunft = "Teil einer Aufteilung" if has_tag(it, "aus-aufteilung") else "Vorschlag des Flows (Leerlauf)"
        out.append({"typ": "freigabe", "projekt": P, "wid": it["id"], "titel": f["System.Title"], "status": "New",
                    "link": link(P, it["id"], it), "kontext": f"{herkunft} · Autonomie: {f.get('Custom.AutonomyLevel') or '–'}",
                    "optionen": FREI_OPTIONEN, "empfehlung": "ready" if has_tag(it, "aus-aufteilung") else "spaeter",
                    "schluessel": f"freigabe|{P}|{it['id']}"})

# Budget: ab 80 % des Tagesbudgets oder wenn das Abo gerade im Limit ist
budget, heute = api_tagesbudget(cfg), api_kosten_heute()
limit_aktiv = bool((read_json("limits", default={}) or {}).get("claude"))
if heute >= 0.8 * budget or limit_aktiv:
    hoeher = [b for b in BUDGET_STUFEN if b > budget]
    out.append({"typ": "budget", "projekt": None, "wid": None, "titel": "Tagesbudget API-Rückfall",
                "kontext": f"Heute {heute:.2f} $ von {budget:.0f} $ verbraucht" + (" · Claude-Abo gerade im Limit" if limit_aktiv else "")
                           + ". Ist das Budget aufgebraucht, steht der Flow bis zum Reset des Abos.",
                "optionen": [{"aktion": str(b), "label": f"{b} $", "text": "aktuell" if b == budget else ""} for b in BUDGET_STUFEN],
                "empfehlung": str(hoeher[0]) if hoeher else str(int(budget)),
                "schluessel": f"budget|{__import__('datetime').date.today()}|{int(budget)}"})

reihenfolge = {"eskalation": 0, "frage": 1, "blockiert": 2, "budget": 3, "freigabe": 4}
out.sort(key=lambda e: (reihenfolge.get(e["typ"], 9), e.get("wid") or 0))
print(json.dumps(out, ensure_ascii=False))
