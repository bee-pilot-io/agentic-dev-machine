#!/usr/bin/env python3
"""Telegram-Leitstand: Status, Fragen beantworten, Steuerbefehle, freie Nachrichten an den Koordinator."""
import json
import os
import re
import secrets
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path

from hostlib import (BUDGET_STUFEN, budget_setzen, CHAT_DIR, chat_mitschreiben, chat_eintrag, api_key, claude_env, api_kosten_heute, api_tagesbudget, api_kosten_buchen, api_kosten_aus_ausgabe,
                     BASE, HOME, ORG, ORG_URL, kennzeichnungs_regel, Ado, tracker_client, Telegram, esc, md_to_html, usage_lines, projekt_cfg, has_tag, html_to_text, item_link, load_config, locked_json, log,
                     item_ref, read_json, notify)
from i18n import N_, tr

HELP = N_("""<b>bee-agent Leitstand</b>

/status – was läuft gerade
/queue – was als Nächstes kommt
/fragen – alle offenen Fragen erneut zeigen
/pause – keine neuen Jobs starten
/stopp – laufenden Job sofort abbrechen
/weiter – Betrieb fortsetzen
/neu – neues Gespräch mit dem Koordinator
/verlauf {bsp1} – Lebenslauf eines Tickets
/fehler – letzte Betriebsfehler und Eskalationen
/budget – Tagesbudget für den API-Rückfall wählen (25–500 $)
/rueckschau – Prozess-Rückschau jetzt erstellen (sonst montags 9 Uhr)
/ausrollen – neueste Version mit Knöpfen Vorschau / Ausrollen

<b>Fragen beantworten:</b> Reply auf die Fragen-Nachricht (F1: …, F2: …) oder „Vorschläge übernehmen“.
<b>Alles andere</b> geht an den Koordinator, z. B. „Was ist heute passiert?“ oder „Zieh {bsp2} vor“.""")



def beispiel_ref(nr):
    """Beispiel-Ticketnummer in der Schreibweise der Maschine (AB#123 bzw. TEAM-123) für Hilfetexte."""
    try:
        projekt = ((load_config().get("projects") or [{}])[0]).get("project")
    except Exception:
        projekt = None
    return esc(item_ref(projekt, nr))


ado = tracker_client()
import sys as _sys
BOT = _sys.argv[1] if len(_sys.argv) > 1 else "_alt"   # Projektname oder "_host"; "_alt" = früherer gemeinsamer Bot
IST_PROJEKT = BOT not in ("_host", "_alt")


def bot_state_key(k):
    return f"{BOT}:{k}"
pending = {}  # Bestätigungen des Koordinators: token -> {chat, sid, text}


def restzeit_zeile(r, jetzt=None):
    """Restzeit eines laufenden Jobs zum Abrufzeitpunkt (Telegram zählt nicht live):
    „Schritt 3/7: Tests · noch ca. 4 Min. 20 Sek.“ bzw. „länger als erwartet (+12 Min.)“."""
    teile = []
    f = r.get("fortschritt")
    if f:
        teile.append(tr("Schritt {schritt}/{von}", schritt=f['schritt'], von=f['von']) + (f": {f['text']}" if f.get("text") else ""))
    if r.get("ende_ts"):
        rest = int(r["ende_ts"] - (jetzt or time.time()))
        if rest >= 3600:
            teile.append(tr("noch ca. {std} Std. {min} Min.", std=rest // 3600, min=rest % 3600 // 60))
        elif rest >= 0:
            teile.append(tr("noch ca. {min} Min. {sek} Sek.", min=rest // 60, sek=f"{rest % 60:02d}"))
        else:
            teile.append(tr("länger als erwartet (+{min} Min.)", min=max(1, -rest // 60)))
    return " · ".join(teile)


def fmt_status():
    st, ctl = read_json("status"), read_json("control")
    cfg = load_config()
    projekte = [p for p in cfg["projects"] if not IST_PROJEKT or p["project"] == BOT]
    modi = " · ".join(f"{esc(p['project'])}: <b>{'LIVE' if p.get('mode') == 'live' else tr('Beobachtung')}</b>"
                      + (" ⏸" if p["project"] in (ctl.get("pausiert_projekte") or []) else "") for p in projekte)
    lines = [f"<b>Status</b> · {modi}" + (tr(" · ⏸ <b>alles pausiert</b>") if ctl.get("paused") else "")]
    jobs = st.get("running") or ([st["current"]] if st.get("current") else [])
    if IST_PROJEKT:
        jobs = [j for j in jobs if j.get("project") in (BOT, "Agent-Host")]
    if jobs:
        lines.append("\n" + tr("<b>Läuft ({n})</b>", n=len(jobs)))
        for cur in jobs:
            mins = int((datetime.now() - datetime.fromisoformat(cur["started"])).total_seconds() // 60)
            ref = item_link(cur["project"], cur["wid"]) if cur.get("wid") else ""
            rest = restzeit_zeile(cur)
            lines.append(tr("▶️ <b>{phase}</b> ({modell}) · {min} Min. · {ref}", phase=esc(cur['phase']),
                            modell=esc(cur.get('model', '–')), min=mins, ref=ref) + "\n"
                         f"    {esc(cur.get('title', '')[:60])}" + (f"\n    ⏱ {esc(rest)}" if rest else ""))
    else:
        lines.append("\n" + tr("💤 Gerade kein Job."))
    for kind, info in read_json("limits").items():
        if info:
            name = {"claude": "Claude", "codex": "ChatGPT", "api": tr("API-Fallback")}.get(kind, kind)
            lines.append(tr("⏳ {name}-Limit erreicht · nächster Versuch {zeit}", name=name,
                            zeit=f"{datetime.fromtimestamp(info['until']):%H:%M}"))
    q = st.get("budget_quelle") or {}
    if q:
        icon = {"abo": "🟢", "extra": "💳", "api": "🔑", "stillstand": "🛑"}.get(q.get("stufe"), "•")
        lines.append(tr("{icon} <b>Budget: {name}</b> · Reihenfolge Abo → Extra-Credits → API-Key", icon=icon,
                        name=esc(q.get('name', ''))) + "\n"
                     + tr("    Extra-Credits: {extra}", extra=esc(q.get('extra', '')))
                     + (tr(" · gelten {wann}", wann=esc(q['extra_fuer_text'])) if q.get("extra_fuer_text") else "")
                     + (f"\n    {esc(q['grund'])}" if q.get("grund") else ""))
    api = st.get("api_fallback") or {}
    if api:
        lines.append(tr("🔑 API-Fallback: {zustand} · heute ${heute} von ${budget}",
                        zustand=tr("bereit") if api.get('bereit') else esc(api.get('grund') or tr('nicht bereit')),
                        heute=f"{api.get('heute_usd', 0):.2f}", budget=f"{api.get('budget_usd', 0):.0f}"))
    try:
        lines.append("\n" + tr("📊 <b>Kontingente</b>") + "\n" + "\n".join(usage_lines()))
    except Exception as e:
        lines.append(tr("📊 Kontingente nicht lesbar: {fehler}", fehler=esc(str(e)[:100])))
    if st.get("last_error"):
        lines.append(tr("⚠️ Letzter Fehler: <code>{fehler}</code>", fehler=esc(st['last_error'])))
    if st.get("recent"):
        lines.append("\n" + tr("<b>Zuletzt</b>") + "\n" + "\n".join(esc(r) for r in st["recent"][:8]))
    lines.append("\n" + tr("<i>Letzte Abfrage: {zeit}</i>", zeit=esc(st.get('last_poll', '–'))))
    return "\n".join(lines)


def fmt_queue():
    q = read_json("status").get("queue") or []
    return tr("<b>Als Nächstes</b>") + "\n" + ("\n".join(f"{n}. {esc(j)}" for n, j in enumerate(q, 1)) if q else tr("Nichts in der Queue."))


def resend_questions(tg, chat):
    cfg = load_config()
    found = 0
    with locked_json("items") as d:
        for p in cfg["projects"]:
            ids = ado.needs_human_ids(p["project"])
            for wid in ids:
                d.setdefault(f"{p['project']}#{wid}", {}).pop("notified_question", None)
                found += 1
    tg.send(tr("{n} Item(s) mit offenen Fragen – der Dispatcher schickt sie bei der nächsten Abfrage (≤ 2 Min.).", n=found)
            if found else tr("Keine offenen Fragen. 🎉"), chat_id=chat)


def answer_item(tg, chat, user, project, wid, text, accept=False, quelle="Telegram"):
    import dispatcher as D
    it = ado.item(project, wid)
    # Alte Telegram-Fragen dürfen eine Review-Eskalation mit demselben Tag nicht aufheben.
    # Klärung vorab: Ticket im Backlog mit Label „klaerung“ – die Antwort entfernt das Label, der Host plant dann neu
    if it["fields"]["System.State"] in ("In Review", "Closed") or not (has_tag(it, "needs-human") or has_tag(it, "klaerung")):
        tg.send(tr("Die Frage-Nachricht zu {ticket} ist abgelaufen.", ticket=item_link(project, wid)), chat_id=chat)
        return False
    p = projekt_cfg(load_config(), project)
    fragen = (D.mem(p, wid).get("tg_fragen") or []) if p else []
    if accept and fragen:
        ohne = [f["nr"] for f in fragen if not f.get("empfehlung")]
        if ohne:
            tg.send(tr("Für {fragen} gibt es keine Empfehlung – bitte dort per Knopf wählen.", fragen=', '.join(ohne)), chat_id=chat)
            return False
        text = "\n".join(f"- {f['nr']}: {f['empfehlung']} – {f['optionen'].get(f['empfehlung'], '')} (Empfehlung)" for f in fragen)
        accept = False
    body = ("**Antwort von {u} via {q}:** Alle Antwortvorschläge werden übernommen."
            if accept else "**Antwort von {u} via {q}:**\n\n{t}").format(u=user, t=text, q=quelle)
    ado.add_comment(project, wid, body)
    if p:
        D.set_mem(p, wid, tg_fragen=None, tg_antworten={})
    ado.set_tags(project, wid, remove=["needs-human", "klaerung"])
    tg.send(tr("✅ An {ticket} übergeben. Der Agent macht beim nächsten Durchlauf weiter.", ticket=item_link(project, wid)), chat_id=chat)
    return True


def prozess_knopf(tg, chat, user, kind, rest):
    """Prozess-Lernen: Vorschlag übernehmen (aktualisieren spielt ihn ein) oder mit Grund ablehnen."""
    from prozess import ABLEHNGRUENDE
    vid = rest[0]
    with locked_json("prozess") as st:
        v = (st.get("vorschlaege") or {}).get(vid)
        if not v or (v["status"] != "wartet" and kind != "proz_grund"):
            tg.send(tr("Dieser Vorschlag ist schon entschieden."), chat_id=chat)
            return
        if kind == "proz_ok":
            if v.get("rw_pr"):
                try:
                    ado.set_autocomplete(v["rw_pr"]["projekt"], "agentic-flow", v["rw_pr"]["id"])
                except Exception as e:
                    tg.send(tr("⚠️ Regelwerk-PR konnte nicht freigegeben werden: {fehler}", fehler=esc(str(e)[:200])), chat_id=chat)
                    return
            if v.get("patch") or v.get("patch_regelwerk"):
                v["status"] = "freigegeben"
            else:
                v["status"], v["commit"] = "eingespielt", f"PR {v['rw_pr']['id']}"
            v["von"] = user
            tg.send(tr("👍 Übernommen – „{titel}“ wird geprüft und als Pull Request angelegt (≤ 5 Min.). "
                       "Nach deinem Merge kommt sie mit der nächsten Version auf alle Maschinen.", titel=esc(v['titel'])), chat_id=chat)
        elif kind == "proz_nein":
            tg.send(tr("Warum nicht? (hilft dem Flow beim nächsten Mal)"), chat_id=chat,
                    buttons=[[{"text": tr(t), "callback_data": f"proz_grund|{vid}|{k}"}] for k, t in ABLEHNGRUENDE.items()])
            return
        else:
            grund = ABLEHNGRUENDE.get(rest[1], rest[1])
            if grund == "später":
                tg.send(tr("⏸ Gemerkt – der Vorschlag kommt mit dem nächsten passenden Signal wieder."), chat_id=chat)
                for k in v.get("signale", []):
                    if k in st.get("signale", {}):
                        st["signale"][k]["status"] = "erledigt"
                v["status"] = "zurueckgestellt"
                return
            v["status"], v["von"] = "abgelehnt", user
            st.setdefault("abgelehnt", []).append({"titel": v["titel"], "grund": grund, "zeit": datetime.now().isoformat(timespec="seconds")})
            st.setdefault("abgelehnte_signale", []).extend(v.get("signale", []))
            if v.get("rw_pr"):
                try:
                    ado.req("PATCH", f"/{v['rw_pr']['projekt']}/_apis/git/repositories/agentic-flow/pullrequests/"
                                     f"{v['rw_pr']['id']}?api-version=7.1", {"status": "abandoned"})
                except Exception as e:
                    log(f"Prozess-PR verwerfen: {e!r}")
            tg.send(tr("❌ Abgelehnt ({grund}) – der Flow schlägt das so nicht wieder vor.", grund=esc(tr(grund))), chat_id=chat)
    bot_journal("prozess_entscheidung", id=vid, aktion=kind, von=user, grund=rest[1] if len(rest) > 1 else None)


def frage_beantworten(tg, chat, user, project, wid, nr, k):
    """Knopf „F<n>: <Option>“ – merken; sind alle Fragen beantwortet, gesammelt ins Work Item schreiben."""
    import dispatcher as D
    p = projekt_cfg(load_config(), project)
    m = D.mem(p, wid)
    fragen = m.get("tg_fragen") or []
    if not fragen or not has_tag(ado.item(project, wid), "needs-human"):
        tg.send(tr("Die Fragen zu {ticket} sind schon beantwortet.", ticket=item_link(project, wid)), chat_id=chat)
        return
    antworten = dict(m.get("tg_antworten") or {}, **{nr: k})
    D.set_mem(p, wid, tg_antworten=antworten)
    name = next((f["optionen"].get(k, "") for f in fragen if f["nr"] == nr), "")
    offen = [f["nr"] for f in fragen if f["nr"] not in antworten]
    if offen:
        tg.send(tr("✓ {nr} = {k} ({name}). Noch offen: {offen}", nr=esc(nr), k=esc(k), name=esc(name), offen=', '.join(offen)), chat_id=chat)
        return
    text = "\n".join(f"- {f['nr']}: {antworten[f['nr']]} – {f['optionen'].get(antworten[f['nr']], '')}"
                     + (" (Empfehlung)" if antworten[f["nr"]] == f.get("empfehlung") else "") for f in fragen)
    if answer_item(tg, chat, user, project, wid, text):
        mensch_journal("Fragen per Knopf beantwortet", user, project, wid)


# ---------------------------------------------------------------- Journal, Eskalation

def journal_events(pred, limit=25):
    out = []
    for f in sorted((HOME / "agent-host" / "journal").glob("*.jsonl"))[-2:]:
        for line in f.read_text().splitlines():
            try:
                e = json.loads(line)
            except json.JSONDecodeError:
                continue
            if pred(e):
                out.append(e)
    return out[-limit:]


def fmt_event(e):
    z = e["zeit"][5:16].replace("T", " ")
    ev = e["ereignis"]
    if ev == "job_start":
        return f"{z} ▶️ {e.get('phase')}"
    if ev == "job_ende":
        return f"{z} ⏹ {e.get('phase')} ({e.get('dauer_s', 0) // 60} Min., {e.get('modell') or '–'}) {e.get('ergebnis') or ''}" + (f" ⚠️ {e['fehler'][:120]}" if e.get("fehler") else "")
    if ev == "review":
        return z + " " + tr("🔍 Review Runde {runde}: {urteil} (B{b}/M{m}/m{k})", runde=e.get('runde'), urteil=e.get('urteil'),
                            b=e.get('blocker'), m=e.get('major'), k=e.get('minor'))
    if ev == "plancheck":
        return z + " " + tr("🔎 Plan-Prüfung: {ergaenzungen} Ergänzungen, {fragen} Fragen",
                            ergaenzungen=e.get('ergaenzungen', e.get('ergebnis', '')), fragen=e.get('fragen', 0))
    if ev == "eskaliert":
        return z + " " + tr("🙋 eskaliert: {grund}", grund=e.get('grund'))
    if ev == "mensch":
        return f"{z} 👤 {e.get('aktion')} ({e.get('von')})"
    return f"{z} {ev}: " + ", ".join(f"{k}={v}" for k, v in e.items() if k not in ("zeit", "ereignis"))[:200]


def cmd_verlauf(tg, chat, text):
    m = re.search(r"(\d{3,})", text)
    if not m:
        tg.send(tr("Bitte so: /verlauf {bsp}", bsp=beispiel_ref(2690)), chat_id=chat)
        return
    wid = int(m.group(1))
    ev = journal_events(lambda e: e.get("item") == wid, 40)
    st = read_json("items")
    schluessel, info = next(((k, v) for k, v in st.items() if k.endswith(f"#{wid}")), ("", {}))
    projekt = schluessel.rpartition("#")[0] or next((e.get("projekt") for e in ev if e.get("projekt")), None)
    tg.send(tr("🧾 <b>Verlauf {ticket}</b> · Runden: {runden} · Modell zuletzt: {modell}", ticket=esc(item_ref(projekt, wid)),
               runden=info.get('review_round', 0), modell=esc(info.get('last_model', '–'))) + "\n\n"
            + ("\n".join(esc(fmt_event(e)) for e in ev) or tr("Noch keine Einträge im Journal.")), chat_id=chat)


def cmd_fehler(tg, chat):
    ev = journal_events(lambda e: e["ereignis"] in ("git_timeout", "git_fehler", "aufraeumen_fehlgeschlagen", "eskaliert")
                        or bool(e.get("fehler")), 12)
    tg.send(tr("🧯 <b>Letzte Betriebsfehler und Eskalationen</b>") + "\n\n" +
            ("\n".join(esc(fmt_event(e) + (f" · {item_ref(e.get('projekt'), e['item'])}" if e.get("item") else "")) for e in ev)
             or tr("Keine. 🎉")),
            chat_id=chat)


def mensch_journal(aktion, user, project, wid):
    import dispatcher as D
    D.journal("mensch", projekt=project, item=wid, aktion=aktion, von=user)


def esc_action(tg, chat, user, kind, project, wid):
    import dispatcher as D
    cfg = load_config()
    p = next(x for x in cfg["projects"] if x["project"] == project)
    if kind == "esc_hold":
        tg.send(tr("✋ {ticket} ruht. Wenn du so weit bist: Knopf „Noch eine Runde“ in der Nachricht oben "
                   "oder dem Bot „{ref} weiter“ schreiben.", ticket=item_link(project, wid), ref=esc(item_ref(project, wid))),
                chat_id=chat)
        mensch_journal("selbst ansehen", user, project, wid)
        return
    if kind == "kick":
        ado.set_tags(project, wid, remove=["blocked"])
        D.set_mem(p, wid, runs_PLAN=0, runs_UMSETZUNG=0, runs_NACHARBEIT=0, notified_blocked=False, zeitgrenze_gemeldet=None,
                  stall_PLAN=0, stall_UMSETZUNG=0, stall_NACHARBEIT=0)
        ado.add_comment(project, wid, f"**{user} via Telegram:** neu anstoßen.")
        tg.send(tr("🔁 {ticket} wird neu angestoßen (nächste Abfrage ≤ 2 Min.).", ticket=item_link(project, wid)), chat_id=chat)
        mensch_journal("neu anstoßen", user, project, wid)
        return
    if kind == "blk_retry":
        ado.set_tags(project, wid, remove=["blocked"])
        D.set_mem(p, wid, runs_PLAN=0, runs_UMSETZUNG=0, runs_NACHARBEIT=0, notified_blocked=False, ci_failures=0,
                  blocker_versuche=0, blocker_eskaliert=False, blocked_seit=None, blocked_art=None, wartet_auf=[])
        ado.add_comment(project, wid, f"**{user} via Telegram:** erneut versuchen.")
        tg.send(tr("🔁 {ticket} wird erneut versucht.", ticket=item_link(project, wid)), chat_id=chat)
        mensch_journal("erneut versuchen", user, project, wid)
        return
    if kind == "esc_retry":
        max_r = cfg.get("max_review_rounds", 3)
        D.set_mem(p, wid, review_round=max_r - 1, eskaliert=None, runs_NACHARBEIT=0)
        it = ado.item(project, wid)
        if it["fields"]["System.State"] != "Active":
            ado.update_item(project, wid, {"System.State": "Active"})
        ado.set_tags(project, wid, add=["changes-requested"], remove=["needs-human", "blocked"])
        ado.add_comment(project, wid, f"**{user} via Telegram:** noch eine Runde Nacharbeit.")
        tg.send(tr("🔁 {ticket}: noch eine Runde – Nacharbeit startet automatisch.", ticket=item_link(project, wid)), chat_id=chat)
        mensch_journal("noch eine Runde", user, project, wid)
        return
    # esc_accept: offene Befunde → Folge-Ticket, PR übernehmen
    befunde, pr_id = D.open_findings(p, wid)
    it = ado.item(project, wid)
    parent = next((r["url"] for r in it.get("relations") or [] if r.get("rel") == "System.LinkTypes.Hierarchy-Reverse"), None)
    liste = "".join(f"<li><b>{esc(s_)}</b> {esc(d.split('/')[-1])}: {esc(t[:400])}</li>" for s_, d, t, _ in befunde)
    neu = ado.story_anlegen(project, f"Offene Review-Befunde aus AB#{wid} nacharbeiten",
                            f"<p>Vom Menschen ({esc(user)}) bei der Übernahme von AB#{wid} ausgelagert.</p><ul>{liste}</ul>",
                            "agentic", verwandt=wid, eltern_url=parent) if befunde else None
    if pr_id:
        for _, _, _, tid in befunde:
            ado.thread_antworten(project, p["repo_id"], pr_id, tid, f"Vom Menschen übernommen; ausgelagert nach AB#{neu}.")
            ado.set_thread_status(project, p["repo_id"], pr_id, tid, "wontFix")
        it_id = ado.last_iteration(project, p["repo_id"], pr_id)
        ado.post_status(project, p["repo_id"], pr_id, "review", "succeeded", f"Vom Menschen übernommen ({user})", it_id)
        ado.set_autocomplete(project, p["repo_id"], pr_id)
    ado.update_item(project, wid, {"System.State": "In Review"})
    ado.set_tags(project, wid, remove=["needs-human", "changes-requested", "blocked"])
    ado.add_comment(project, wid, f"**{user} via Telegram:** übernommen" + (f"; offene Befunde ausgelagert nach AB#{neu} (New)." if neu else "."))
    D.set_mem(p, wid, eskaliert=None)
    mensch_journal("übernommen", user, project, wid)
    hinweis = ""
    if it["fields"].get("Custom.AutonomyLevel") == "Agent + Review":
        hinweis = "\n" + tr("Der PR braucht noch deine Freigabe in ADO (Agent + Review), falls noch nicht erteilt.")
    tg.send(tr("✅ {ticket} übernommen. ", ticket=item_link(project, wid))
            + (tr("Folge-Ticket {neu} angelegt (New). ", neu=esc(item_ref(project, neu))) if neu else "")
            + tr("Merge per Auto-Complete.") + hinweis, chat_id=chat)


def wissen_ok(tg, chat, user, project, pr_id):
    """Menschliche Entscheidung: Erkenntnisse-PR trotz Review-Befunden übernehmen."""
    cfg = load_config()
    p = next(x for x in cfg["projects"] if x["project"] == project)
    me = ado.me()["id"]
    for t in ado.pr_threads(project, p["repo_id"], pr_id):
        cs = [c for c in t.get("comments", []) if c.get("commentType") == "text"]
        if cs and t.get("status") in ("active", "pending") and cs[0]["author"]["id"] == me:
            ado.thread_antworten(project, p["repo_id"], pr_id, t["id"], f"Vom Menschen ({user}) übernommen.")
            ado.set_thread_status(project, p["repo_id"], pr_id, t["id"], "wontFix")
    it_id = ado.last_iteration(project, p["repo_id"], pr_id)
    ado.post_status(project, p["repo_id"], pr_id, "review", "succeeded", f"Vom Menschen übernommen ({user})", it_id)
    ado.set_autocomplete(project, p["repo_id"], pr_id)
    mensch_journal(f"Erkenntnisse-PR {pr_id} übernommen", user, project, None)
    tg.send(tr("✅ Erkenntnisse-PR {pr} übernommen. Merge per Auto-Complete, sobald deine Freigabe als Pflicht-Reviewer vorliegt.",
               pr=pr_id), chat_id=chat)


def pr_ok(tg, chat, user, project, pr_id):
    """Menschliche Freigabe per Knopf (Durchfluss-Wächter ): Pflicht-Reviewer stimmt zu, Auto-Complete an.
    Der Klick ist die Zustimmung des Menschen; CI und Review des Agenten müssen schon grün sein."""
    cfg = load_config()
    p = next(x for x in cfg["projects"] if x["project"] == project)
    rid = p.get("mensch_reviewer_id") or cfg.get("mensch_reviewer_id")
    it_id = ado.last_iteration(project, p["repo_id"], pr_id)
    stand = {}
    for s_ in sorted(ado.pr_statuses(project, p["repo_id"], pr_id), key=lambda x: x["id"]):
        if s_.get("iterationId") == it_id and s_.get("context", {}).get("genre") == "bee-agent":
            stand[s_["context"]["name"]] = s_.get("state")
    if stand.get("ci") != "succeeded" or stand.get("review") != "succeeded":
        tg.send(tr("⚠️ PR {pr}: CI oder Review sind für den aktuellen Stand nicht grün – keine Freigabe gesetzt.", pr=pr_id), chat_id=chat)
        return
    ado.reviewer_setzen(project, p["repo_id"], pr_id, rid, 10, True)
    ado.set_autocomplete(project, p["repo_id"], pr_id)
    mensch_journal(f"PR {pr_id} freigegeben (Knopf)", user, project, None)
    tg.send(tr("✅ PR {pr} freigegeben. Merge per Auto-Complete.", pr=pr_id), chat_id=chat)


def cmd_ausrollen(tg, chat):
    """Neueste Version je Projekt mit Knöpfen Ausrollen / Vorschau – jederzeit abrufbar."""
    import release as R
    cfg = load_config()
    rel = read_json("releases")
    gesendet = False
    for p in cfg["projects"]:
        if IST_PROJEKT and p["project"] != BOT:
            continue
        path = R.repo_path(p)
        R.git(path, "fetch", "-q", "--tags", "origin", check=False)
        r = rel.get(p["project"]) or {}
        live = r.get("live") or R.last_tag(path) or tr("unbekannt")
        tag, ref = (r.get("angefragt"), r.get("angefragt_sha")) if r.get("angefragt") else (R.last_tag(path), R.last_tag(path))
        if not tag or not ref or not R.hosting(p, ref):
            continue
        log_ = R.git(path, "log", "--format=%s", f"{live}..{ref}" if live.startswith("v") else ref, "-15", check=False).stdout
        text = (tr("🚀 <b>{projekt}</b> · neueste Version <b>{tag}</b> · läuft: {live}", projekt=esc(p['project']), tag=esc(tag),
                   live=esc(live)) + "\n"
                + "\n".join(f"• {esc(l[:90])}" for l in log_.splitlines()[:10]))
        if live == tag:
            text += "\n\n" + tr("✅ Diese Version läuft bereits.")
            tg.send(text, chat_id=chat)
        else:
            knoepfe = [[{"text": tr("🔍 Vorschau"), "callback_data": f"preview|{p['project']}|{tag}"},
                        {"text": tr("🚀 Ausrollen"), "callback_data": f"deploy|{p['project']}|{tag}"}]]
            if R.test_cfg(R.hosting(p, ref)):
                knoepfe.append(R.test_buttons(p, tag))
            tg.send(text, chat_id=chat, buttons=knoepfe)
        t = r.get("test") or {}
        if t and not t.get("stop_beauftragt") and t.get("bis"):
            tg.send(tr("🧪 Testumgebung {projekt} {version} läuft bis {bis} Uhr\n{url}", projekt=esc(p['project']),
                       version=esc(t.get("version") or "?"), bis=t["bis"][11:16], url=esc(t.get("url") or "")),
                    chat_id=chat, buttons=R.test_meldung_buttons(p, t.get("version") or tag, R.test_laufzeit_std(R.hosting(p, ref)), t.get("url")))
        gesendet = True
    if not gesendet:
        tg.send(tr("Keine ausrollbare Version gefunden (Tag + hosting.yaml)."), chat_id=chat)


# ---------------------------------------------------------------- Koordinator

def coordinator(tg, chat, text, resume_note=None):
    st = read_json("bot")
    sid = st.get(bot_state_key(f"session_{chat}"))
    bezug = kw_bezug.get(chat)
    # Nach 30 Min. Pause frisches Gespräch: sonst wird bei jeder Nachricht der ganze alte Verlauf mitgelesen (Kontingent)
    if sid and time.time() - st.get(bot_state_key(f"session_{chat}_zeit"), 0) > load_config().get("koordinator_reset_min", 30) * 60:
        sid = None
    prompt = resume_note or text
    if not resume_note:
        prompt = kontext_fuer_koordinator(chat, neue_sitzung=not sid, bezug=bezug) + "\n\n## Nachricht des Menschen\n" + text
    # API-Fallback: Ist das Claude-Abo im Limit, antwortet der Koordinator über den API-Key (günstiges Modell)
    cfg = load_config()
    key = None
    if read_json("limits").get("claude") and not read_json("limits").get("api") \
            and api_kosten_heute() < api_tagesbudget(cfg):
        key = api_key(cfg)
    modell = cfg.get("coordinator_model", "sonnet")
    if key:
        modell = (((cfg.get("api_fallback") or {}).get("modelle") or {}).get("KOORDINATOR") or "sonnet").split("/")[0]
    cmd = ["claude", "-p", prompt, "--model", modell,
           "--append-system-prompt", (BASE / "coordinator.md").read_text() + (
               f"\n\n## Dein Projekt\nDu bist der Koordinator für das Projekt **{BOT}** (Organisation "
               f"`{(projekt_cfg(load_config(), BOT) or {}).get('org', ORG)}`). Andere Projekte fasst du nicht an; "
               "Fragen dazu beantwortet der Host-Bot." if IST_PROJEKT else "\n\n## Rahmen\nDu bist der Host-Koordinator für alle Projekte dieses Rechners.")
               + f"\n\nAzure DevOps: angemeldet als Agent-Konto `{(load_config().get('agent_konto') or {}).get('email', '?')}`." + kennzeichnungs_regel(),
           "--allowedTools", "mcp__azure-devops", "Read", "Grep", "Glob",
           "--disallowedTools", "Read(~/.config/**)", "Read(~/.claude/**)", "Read(~/.codex/**)", "Bash", "Edit", "Write",
           "--output-format", "json", "--max-turns", "40"]
    if sid:
        cmd += ["--resume", sid]
    tg.call("sendChatAction", {"chat_id": chat, "action": "typing"})
    if not resume_note:
        run_async(tg.send, tr("🤔 Bin dran …"), chat_id=chat)
    t0 = time.time()
    start_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t0 - 5))
    try:
        res = subprocess.run(cmd, cwd=HOME, capture_output=True, text=True, timeout=600,
                             env=claude_env(dict(os.environ), key))
        usd = api_kosten_buchen(api_kosten_aus_ausgabe(res.stdout)) if key else None
        bot_journal("koordinator", dauer_s=int(time.time() - t0), ok=res.returncode == 0,
                    **({"api_usd_heute": round(usd, 2)} if key else {}))
        out = json.loads(res.stdout or "{}")
    except subprocess.TimeoutExpired:
        tg.send(tr("⌛ Der Koordinator hat zu lange gebraucht."), chat_id=chat)
        return
    except json.JSONDecodeError:
        tg.send(tr("⚠️ Koordinator-Fehler:\n<code>{fehler}</code>", fehler=esc((res.stderr or res.stdout)[-800:])), chat_id=chat)
        return
    if out.get("session_id"):
        with locked_json("bot") as b:
            b[bot_state_key(f"session_{chat}")] = out["session_id"]
            b[bot_state_key(f"session_{chat}_zeit")] = time.time()
    answer = (out.get("result") or "").strip() or tr("(keine Antwort)")
    verlauf_merken(chat, text or resume_note or "", answer)
    if out.get("is_error") and re.search(r"usage limit|limit reached|rate.?limit|hit your limit", answer, re.I):
        tg.send(tr("⏳ Claude-Limit erreicht – der Koordinator antwortet wieder, sobald es frei ist. "
                   "/status und Antworten auf Fragen funktionieren weiter."), chat_id=chat)
        return
    confirm = None
    lines, vorschlaege, optionen = [], [], []
    for line in answer.splitlines():
        klar = re.sub(r"[*_`]", "", line).strip()
        if re.match(r"(?i)^OPTION\s*:", klar):
            optionen.append(klar.split(":", 1)[1].strip()[:200])
        elif re.match(r"(?i)^(BESTAETIGUNG|BESTÄTIGUNG)\s*:", klar):
            confirm = klar.split(":", 1)[1].strip()
        elif re.match(r"(?i)^AKTION\s*:\s*freigeben", klar):
            vorschlaege += [int(x) for x in re.findall(r"(\d{3,})", klar)]
        else:
            lines.append(line)
    knoepfe = None
    if optionen:
        tok = secrets.token_hex(4)
        pending[tok] = {"chat": chat, "optionen": optionen}
        lines.append("")
        lines += [f"{n}. {o}" for n, o in enumerate(optionen, 1)]
        knoepfe = [[{"text": f"{n}{' ⭐' if '⭐' in o else ''}", "callback_data": f"opt|{tok}|{n}"}
                    for n, o in enumerate(optionen, 1)]]
    tg.send(md_to_html("\n".join(lines).strip()) or tr("Bitte bestätigen:"), chat_id=chat, buttons=knoepfe)
    try:
        freigabe_knoepfe(tg, chat, start_iso, vorschlaege)
    except Exception as e:
        log(f"Freigabe-Knöpfe: {e!r}")
    if confirm:
        tok = secrets.token_hex(4)
        pending[tok] = {"chat": chat, "text": confirm}
        tg.send(tr("❔ <b>Bestätigen?</b>") + f"\n{md_to_html(confirm)}", chat_id=chat,
                buttons=[[{"text": tr("✅ Ja, ausführen"), "callback_data": f"confirm|{tok}"},
                          {"text": tr("✖️ Abbrechen"), "callback_data": f"cancel|{tok}"}]])


def bot_journal(ereignis, **daten):
    """Bot-Ereignisse ins Journal – nur Art und Dauer, nie der Inhalt der Nachrichten."""
    try:
        import dispatcher as D
        D.journal("bot_" + ereignis, **daten)
    except Exception as e:
        log(f"Journal: {e!r}")


def freigabe_knoepfe(tg, chat, seit_iso, vorschlaege):
    """Freigaben nur per Knopf: (1) eigenmächtig gesetzte Freigaben zurücknehmen, (2) Knöpfe für vorgeschlagene und
    während des Gesprächs neu angelegte Items anzeigen."""
    me = ado.me()["id"]
    for p in load_config()["projects"]:
        P = p["project"]
        kandidaten = set(vorschlaege)
        try:
            ids = ado.geaendert_seit_ids(P, seit_iso)
        except Exception as e:
            log(f"Freigabe-Abfrage: {e!r}")
            ids = []
        for it in ado.items(P, ids) if ids else []:
            f = it["fields"]
            # Nur Items, die WÄHREND des Gesprächs auf Ready gesetzt wurden (Statuswechsel), nicht jede Änderung:
            # 25.11. 01:07 nahm der Bot 10 echte Freigaben des Menschen zurück, weil die Ketten-Analyse Rang und Kommentare
            # geändert hatte (gleiches Konto).
            gewechselt = (f.get("Microsoft.VSTS.Common.StateChangeDate") or "") >= seit_iso
            if f["System.State"] == "Ready for Agent" and f["System.ChangedBy"].get("id") == me and gewechselt:
                ado.update_item(P, it["id"], {"System.State": "New"})
                ado.add_comment(P, it["id"], "**Agent-Host:** Freigabe ohne Knopfdruck zurückgenommen – Freigaben nur durch den Menschen.")
                bot_journal("freigabe_zurueckgenommen", item=it["id"])
                kandidaten.add(it["id"])
            elif f["System.State"] == "New" and f.get("System.CreatedDate", "") >= seit_iso and f.get("Custom.AutonomyLevel") != "Human Only":
                kandidaten.add(it["id"])
        for wid in sorted(kandidaten):
            try:
                f = ado.item(P, wid)["fields"]
            except RuntimeError:
                continue
            if f["System.State"] != "New":
                continue
            tg.send(tr("🟢 <b>Freigeben?</b> {ticket} · {typ}", ticket=item_link(P, wid), typ=esc(f['System.WorkItemType']))
                    + f"\n{esc(f['System.Title'])}\n"
                    + tr("Autonomie: {stufe}", stufe=esc(f.get('Custom.AutonomyLevel') or '–')), chat_id=chat,
                    buttons=[[{"text": tr("✅ Freigeben"), "callback_data": f"ready|{P}|{wid}"},
                              {"text": tr("⚡ Freigeben + vorziehen"), "callback_data": f"ready|{P}|{wid}|expedite"}]])


kw_bezug = {}  # chat -> Text der Bot-Nachricht, auf die der Mensch gerade antwortet


def verlauf_merken(chat, frage, antwort):
    with locked_json("verlauf", default={}) as v:
        v.setdefault(f"{BOT}:{chat}", []).append({"zeit": time.strftime("%d.%m. %H:%M"), "mensch": frage[:500], "koordinator": antwort[:800]})
        v[f"{BOT}:{chat}"] = v[f"{BOT}:{chat}"][-12:]


def kontext_fuer_koordinator(chat, neue_sitzung, bezug=None):
    """Gedächtnis des Koordinators: Meldungen des Hosts, die er nicht selbst geschrieben hat, und – bei neuer Sitzung –
    der bisherige Gesprächsverlauf (gekürzt)."""
    teile = []
    if bezug:
        teile.append("## Der Mensch antwortet direkt auf diese Bot-Meldung\n" + bezug[:1500])
    meld = [m for m in read_json("meldungen", default={"liste": []}).get("liste", [])
            if not IST_PROJEKT or m.get("quelle") in (BOT, "host")][-8:]
    if meld:
        teile.append("## Letzte Meldungen des Agent-Hosts an den Menschen (Kontext, neueste zuletzt)\n"
                     + "\n".join(f"- [{m['zeit']}] {m['text'][:400]}" for m in meld))
    if neue_sitzung:
        v = read_json("verlauf", default={}).get(f"{BOT}:{chat}", [])[-6:]
        if v:
            teile.append("## Bisheriger Gesprächsverlauf (gekürzt)\n" + "\n".join(
                f"- [{x['zeit']}] Mensch: {x['mensch'][:300]}\n  Koordinator: {x['koordinator'][:400]}" for x in v))
    return "\n\n".join(teile)


def run_async(fn, *a, **kw):
    threading.Thread(target=fn, args=a, kwargs=kw, daemon=True).start()


# ---------------------------------------------------------------- Sprachnachrichten

def handle_voice(tg, msg):
    """Sprachnachricht herunterladen, lokal in Text umwandeln, dann wie getippten Text behandeln."""
    chat = msg["chat"]["id"]
    media = msg.get("voice") or msg.get("audio") or {}
    tg.call("sendChatAction", {"chat_id": chat, "action": "typing"})
    info = tg.call("getFile", {"file_id": media.get("file_id")})
    if not info.get("ok"):
        tg.send(tr("⚠️ Sprachnachricht konnte nicht geladen werden."), chat_id=chat)
        return
    import tempfile
    import urllib.request
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "nachricht.ogg"
        url = f"https://api.telegram.org/file/bot{tg.token}/{info['result']['file_path']}"
        try:
            with urllib.request.urlopen(url, timeout=150) as r:
                path.write_bytes(r.read())
            res = subprocess.run([str(BASE / "venv/bin/python"), str(BASE / "transcribe.py"), str(path),
                                  load_config().get("whisper_model", "large-v3-turbo")],
                                 capture_output=True, text=True, timeout=600)
        except Exception as e:
            tg.send(tr("⚠️ Umwandlung fehlgeschlagen: <code>{fehler}</code>", fehler=esc(str(e)[:300])), chat_id=chat)
            return
    text = res.stdout.strip()
    if res.returncode != 0 or not text:
        tg.send(tr("⚠️ Ich habe nichts verstanden.") + ((' <code>' + esc(res.stderr[-300:]) + '</code>') if res.returncode else ''),
                chat_id=chat)
        return
    tg.send(f"🎤 <i>{esc(text)}</i>", chat_id=chat, reply_to=msg["message_id"])
    handle_message(tg, dict(msg, text=text))


# ---------------------------------------------------------------- Nachrichten

def handle_message(tg, msg):
    chat = msg["chat"]["id"]
    user = msg.get("from", {}).get("first_name", "Mensch")
    if (msg.get("voice") or msg.get("audio")) and not msg.get("text"):
        run_async(handle_voice, tg, msg)
        return
    text = (msg.get("text") or "").strip()
    if not text:
        return
    cmd = text.split()[0].split("@")[0].lower() if text.startswith("/") else None

    if cmd in ("/start", "/hilfe", "/help"):
        tg.send(tr(HELP, bsp1=beispiel_ref(123), bsp2=beispiel_ref(124)), chat_id=chat)
    elif cmd == "/status":
        tg.send(fmt_status(), chat_id=chat)
    elif cmd == "/queue":
        tg.send(fmt_queue(), chat_id=chat)
    elif cmd == "/fragen":
        resend_questions(tg, chat)
    elif cmd == "/pause" and IST_PROJEKT:
        with locked_json("control") as c:
            c["pausiert_projekte"] = sorted(set(c.get("pausiert_projekte") or []) | {BOT})
        tg.send(tr("⏸ {projekt} pausiert. Laufende Jobs enden regulär, danach startet hier nichts Neues. /weiter setzt fort.",
                   projekt=esc(BOT)), chat_id=chat)
    elif cmd == "/weiter" and IST_PROJEKT:
        with locked_json("control") as c:
            c["pausiert_projekte"] = [x for x in (c.get("pausiert_projekte") or []) if x != BOT]
        tg.send(tr("▶️ {projekt} läuft weiter.", projekt=esc(BOT)), chat_id=chat)
    elif cmd == "/pause":
        with locked_json("control") as c:
            c["paused"] = True
        tg.send(tr("⏸ Alle Projekte pausiert. Laufende Jobs enden regulär, danach startet nichts Neues. /weiter setzt fort."), chat_id=chat)
    elif cmd == "/stopp":
        with locked_json("control") as c:
            c["paused"] = True
            c["stop_requested"] = True
        tg.send(tr("⏹ Laufender Job wird abgebrochen, Betrieb pausiert. /weiter setzt fort."), chat_id=chat)
    elif cmd == "/weiter":
        with locked_json("control") as c:
            c["paused"] = False
            c["stop_requested"] = False
        tg.send(tr("▶️ Betrieb läuft weiter."), chat_id=chat)
    elif cmd == "/verlauf":
        cmd_verlauf(tg, chat, text)
    elif cmd == "/fehler":
        cmd_fehler(tg, chat)
    elif cmd == "/ausrollen":
        run_async(cmd_ausrollen, tg, chat)
    elif cmd == "/budget":
        aktuell = api_tagesbudget(load_config())
        knoepfe = [[{"text": f"{'✅ ' if float(n) == aktuell else ''}{n} $", "callback_data": f"budget|{n}"} for n in BUDGET_STUFEN[:3]],
                   [{"text": f"{'✅ ' if float(n) == aktuell else ''}{n} $", "callback_data": f"budget|{n}"} for n in BUDGET_STUFEN[3:]]]
        tg.send(tr("💳 <b>Tagesbudget API-Rückfall</b>: {budget} $ (heute verbraucht: {heute} $)\n"
                   "Greift, wenn das Claude-Abo im Limit ist. Neue Stufe wählen:", budget=f"{aktuell:.0f}",
                   heute=f"{api_kosten_heute():.2f}"), chat_id=chat, buttons=knoepfe)
    elif cmd == "/rueckschau":
        with locked_json("control") as c:
            c["rueckschau_jetzt"] = True
        tg.send(tr("🔍 Prozess-Rückschau angefordert – startet bei der nächsten Abfrage, dauert einige Minuten."), chat_id=chat)
    elif cmd == "/neu":
        with locked_json("bot") as b:
            b.pop(bot_state_key(f"session_{chat}"), None)
        tg.send(tr("🆕 Neues Gespräch mit dem Koordinator."), chat_id=chat)
    elif msg.get("reply_to_message"):
        qd = read_json("questions")
        mid = msg["reply_to_message"]["message_id"]
        ref = qd.get(f"{BOT}:{chat}:{mid}") or qd.get(f"{chat}:{mid}")
        if ref:
            answer_item(tg, chat, user, ref["project"], ref["wid"], text)
        else:
            kw_bezug[chat] = msg["reply_to_message"].get("text") or msg["reply_to_message"].get("caption") or ""
            run_async(coordinator, tg, chat, text)
    else:
        kw_bezug.pop(chat, None)
        run_async(coordinator, tg, chat, text)


def entschieden_markieren(tg, cb, user):
    """Nach einer Entscheidung die Knöpfe der Nachricht durch „✅ Auswahl · Wer · Wann“ ersetzen – in Telegram und im
    VS-Code-Chat (Eintrag „entschieden“ im Mitschnitt). Bei Fragen-Nachrichten (qa|…|F1|A) nur die Knöpfe dieser Frage
    (weitere Fragen bleiben beantwortbar). 2026-11-23."""
    try:
        chat, mid = cb["message"]["chat"]["id"], cb["message"].get("message_id")
        if not mid:
            return
        reihen = ((cb["message"].get("reply_markup") or {}).get("inline_keyboard")
                  or chat_eintrag(BOT, mid).get("knoepfe") or [])
        data = cb.get("data", "")
        label = knopf_text(reihen, data)
        stempel = [{"text": f"✅ {label} · {user} · {datetime.now():%d.%m. %H:%M}", "callback_data": "noop"}]
        teile = data.split("|")
        if teile[0] == "qa" and len(teile) >= 5:
            praefix = "|".join(teile[:4]) + "|"
            rest = [[k for k in r if not str(k.get("callback_data", "")).startswith(praefix)] for r in reihen]
            neu = [r for r in rest if r] + [stempel]
        else:
            neu = [stempel]
        tg.call("editMessageReplyMarkup", {"chat_id": chat, "message_id": mid, "reply_markup": {"inline_keyboard": neu}})
        chat_mitschreiben(BOT, {"art": "entschieden", "chat": chat, "bezug": mid, "knoepfe_neu": neu,
                                "label": label, "von": user})
    except Exception as e:               # Anzeige darf die Entscheidung nie verhindern
        log(f"Entschieden markieren: {e!r}")


def update_knopf(tg, chat, user, kind, version):
    """Neue Version der agentic-dev-machine: freigeben (der Update-Timer des Admins installiert, ≤ 5 Min.) oder später."""
    with locked_json("update") as u:
        if u.get("version") != version or u.get("status") not in ("wartet", "spaeter"):
            tg.send(tr("Version {version} ist nicht (mehr) offen – Stand: {status} {aktuell}.", version=esc(version),
                       status=esc(u.get('status') or '–'), aktuell=esc(u.get('version') or '')), chat_id=chat)
            return
        if kind == "upd_ok":
            u.update(status="freigegeben", von=user, freigegeben=int(time.time()))
        else:
            u.update(status="spaeter", von=user)
    mensch_journal(f"Update {version}: " + ("installieren" if kind == "upd_ok" else "später"), user, None, None)
    tg.send(tr("👍 {version} wird installiert (≤ 5 Min.): erst Tests, dann Installation, bei Problemen automatisch "
               "zurück auf die alte Version. Ich melde das Ergebnis.", version=esc(version)) if kind == "upd_ok"
            else tr("⏰ Ok, ich frage morgen wieder nach {version}.", version=esc(version)), chat_id=chat)


def handle_callback(tg, cb):
    chat = cb["message"]["chat"]["id"]
    user = cb.get("from", {}).get("first_name", "Mensch")
    data = cb.get("data", "")
    if cb.get("id") != "vscode":         # Knopf aus dem VS-Code-Monitor hat keine Telegram-Rückfrage
        tg.call("answerCallbackQuery", {"callback_query_id": cb["id"]}
                | ({"text": tr("Bereits entschieden.")} if data == "noop" else {}))
    if data == "noop":                   # Stempel „✅ entschieden“ – nichts mehr zu tun
        return
    entschieden_markieren(tg, cb, user)
    kind, *rest = data.split("|")
    if kind == "cc":
        claude_chat_antwort(rest, user)
        return
    if kind in ("upd_ok", "upd_spaeter"):
        update_knopf(tg, chat, user, kind, rest[0])
        return
    if kind == "ready":
        project, wid = rest[0], int(rest[1])
        f = ado.item(project, wid)["fields"]
        if f["System.State"] != "New":
            tg.send(tr("{ticket} steht schon auf „{status}“.", ticket=item_link(project, wid), status=esc(f['System.State'])), chat_id=chat)
            return
        ado.update_item(project, wid, {"System.State": "Ready for Agent"})
        if len(rest) > 2 and rest[2] == "expedite":
            ado.set_tags(project, wid, add=["expedite"])
        ado.add_comment(project, wid, f"**{user} via Telegram (Knopf):** freigegeben" + (" und vorgezogen (expedite)." if len(rest) > 2 else "."))
        mensch_journal("freigegeben" + (" + expedite" if len(rest) > 2 else ""), user, project, wid)
        tg.send((tr("✅ {ticket} freigegeben und vorgezogen. Der Agent nimmt es bei der nächsten Abfrage (≤ 2 Min.) auf.",
                    ticket=item_link(project, wid)) if len(rest) > 2 else
                 tr("✅ {ticket} freigegeben. Der Agent nimmt es bei der nächsten Abfrage (≤ 2 Min.) auf.",
                    ticket=item_link(project, wid))), chat_id=chat)
        return
    if kind == "budget":
        n = int(rest[0])
        if n in BUDGET_STUFEN:
            budget_setzen(n)
            mensch_journal(f"API-Tagesbudget auf {n} $", user, None, None)
            tg.send(tr("💳 Tagesbudget für den API-Rückfall: <b>{n} $</b>.", n=n), chat_id=chat)
        return
    if kind == "wissen_ok":
        run_async(wissen_ok, tg, chat, user, rest[0], int(rest[1]))
        return
    if kind == "pr_ok":
        run_async(pr_ok, tg, chat, user, rest[0], int(rest[1]))
        return
    if kind in ("esc_retry", "esc_accept", "esc_hold", "blk_retry", "kick"):
        run_async(esc_action, tg, chat, user, kind, rest[0], int(rest[1]))
        return
    if kind == "ro":                     # Rollout-Verwaltung: Version auf eine Stage bringen
        import rollout_motor
        project, stage, version = rest[0], rest[1], rest[2]
        try:
            a = rollout_motor.auftrag_anlegen("ausrollen", project, stage, version, wer=user, quelle="Telegram")
            mensch_journal(f"Rollout {version} auf {stage}", user, project, None)
            tg.send(tr("👍 {projekt} {version} auf <b>{stage}</b> ist beauftragt", projekt=esc(project), version=esc(version),
                       stage=esc(stage)) + (tr(" (lief schon).") if a.get("wer") != user else "."), chat_id=chat)
        except Exception as e:
            tg.send(tr("⚠️ Rollout nicht möglich: {fehler}", fehler=esc(str(e)[:300])), chat_id=chat)
        return
    if kind in ("deploy", "preview", "store", "test", "teststop", "testlaenger"):
        import release as R
        project = rest[0]
        version = rest[1] if len(rest) > 1 else None
        ok, text = R.auftrag_annehmen(kind, project, version, wer=user, store=rest[2] if kind == "store" else None)
        if kind in ("teststop", "testlaenger") and ok:
            mensch_journal({"teststop": "Testumgebung beenden", "testlaenger": "Testumgebung verlängert"}[kind], user, project, None)
        tg.send(text, chat_id=chat)
    elif kind == "later":
        tg.send(tr("⏸ {projekt} {version} wird nicht ausgerollt. Bei der nächsten Änderung frage ich wieder.", projekt=esc(rest[0]),
                   version=esc(rest[1])), chat_id=chat)
    elif kind == "accept":
        project, wid = rest[0], int(rest[1])
        answer_item(tg, chat, user, project, wid, "", accept=True)
    elif kind in ("proz_ok", "proz_nein", "proz_grund"):
        run_async(prozess_knopf, tg, chat, user, kind, rest)
    elif kind == "qa":
        run_async(frage_beantworten, tg, chat, user, rest[0], int(rest[1]), rest[2], rest[3])
    elif kind == "opt":
        p = pending.pop(rest[0], None)
        if not p:
            tg.send(tr("Diese Auswahl ist abgelaufen – bitte kurz neu fragen."), chat_id=chat)
        else:
            wahl = p["optionen"][int(rest[1]) - 1].replace("⭐", "").strip()
            tg.send(f"👉 {esc(wahl)}", chat_id=chat)
            run_async(coordinator, tg, chat, f"Ich wähle Option {rest[1]}: {wahl}")
    elif kind in ("confirm", "cancel"):
        p = pending.pop(rest[0], None)
        if not p:
            tg.send(tr("Diese Bestätigung ist abgelaufen."), chat_id=chat)
        elif kind == "cancel":
            tg.send(tr("✖️ Abgebrochen."), chat_id=chat)
        else:
            run_async(coordinator, tg, chat, "", resume_note=f"Der Mensch ({user}) hat bestätigt: {p['text']}. Führe es jetzt aus "
                                                           f"und vermerke im Kommentar „im Auftrag von {user} via Telegram“.")


# ---------------------------------------------------------------- Chat im VS-Code-Monitor

def knopf_text(markup, data):
    reihen = markup.get("inline_keyboard") if isinstance(markup, dict) else markup
    for reihe in reihen or []:
        for k in reihe:
            if k.get("callback_data") == data:
                return k.get("text", "")
    return data


def eingang_mitschreiben(upd):
    """Eingehende Telegram-Nachricht bzw. Knopfdruck in den Chat-Mitschnitt."""
    if upd.get("callback_query"):
        cb = upd["callback_query"]
        chat_mitschreiben(BOT, {"art": "knopf", "quelle": "telegram", "chat": cb["message"]["chat"]["id"],
                                "bezug": cb["message"].get("message_id"), "data": cb.get("data"),
                                "label": knopf_text(cb["message"].get("reply_markup"), cb.get("data")),
                                "von": cb.get("from", {}).get("first_name", "Mensch")})
        return
    m = upd.get("message") or {}
    text = m.get("text") or m.get("caption") or ("🎤 Sprachnachricht" if (m.get("voice") or m.get("audio"))
                                                 else "🖼 Bild" if m.get("photo") else "")
    chat_mitschreiben(BOT, {"art": "ein", "quelle": "telegram", "chat": m.get("chat", {}).get("id"),
                            "id": m.get("message_id"), "text": text, "von": m.get("from", {}).get("first_name", "Mensch"),
                            "antwort_auf": (m.get("reply_to_message") or {}).get("message_id")})


def letzter_name():
    try:
        for line in reversed((CHAT_DIR / f"{BOT}.jsonl").read_text(encoding="utf-8").splitlines()[-500:]):
            e = json.loads(line)
            if e.get("art") in ("ein", "knopf") and e.get("quelle") == "telegram" and e.get("von"):
                return e["von"]
    except (OSError, ValueError):
        pass
    return "Mensch"


WIZARD_AKTIONEN = ("esc_retry", "esc_accept", "esc_hold", "blk_retry", "kick", "ready", "ready_exp")


def entscheidung_text(e):
    """Antworttext für das Ticket aus einer Wizard-Entscheidung (typ frage)."""
    zeilen = []
    for a in e.get("antworten") or []:
        nr = str(a.get("nr", ""))[:5]
        if a.get("text"):
            zeilen.append(f"- {nr}: eigene Antwort – {str(a['text']).strip()[:2000]}")
        elif a.get("k"):
            zeilen.append(f"- {nr}: {a['k']} – {str(a.get('name') or '')[:200]}" + (" (Empfehlung)" if a.get("empfohlen") else ""))
    if (e.get("text") or "").strip():
        zeilen.append(("" if not zeilen else "\n") + str(e["text"]).strip()[:4000])
    return "\n".join(zeilen).strip()


# Claude-Chat im VS-Code-Monitor (25.11.): Wartet eine Chat-Sitzung zu lange auf eine Rückfrage, legt der
# Chat-Host eine Meldung mit Knöpfen in den Eingang dieses Bots. Gedrückte Knöpfe landen in
# claude_chat.antworten.jsonl, die der Chat-Host einliest. Der Bot führt dabei selbst nichts aus.
CC_KNOPF_RE = re.compile(r"^cc\|[0-9a-f]{10}\|[a-z0-9]{1,8}$")
CC_ANTWORTEN = "claude_chat.antworten.jsonl"


def claude_chat_melden(tg, chat, e):
    knoepfe = []
    for reihe in (e.get("knoepfe") or [])[:6]:
        r = [{"text": str(k.get("text") or "")[:60], "callback_data": k["data"]} for k in reihe[:3]
             if isinstance(k, dict) and CC_KNOPF_RE.match(str(k.get("data") or ""))]
        if r:
            knoepfe.append(r)
    text = str(e.get("text") or "").strip()[:3500]
    if not text:
        return
    tg.send(text + "\n\n" + tr("<i>Antwort auch im VS-Code-Chat möglich.</i>"), buttons=knoepfe or None, chat_id=chat)
    bot_journal("claude_chat", art="rueckfrage")


def claude_chat_antwort(rest, user):
    if len(rest) != 2 or not CC_KNOPF_RE.match("cc|" + "|".join(rest)):
        return
    pfad = CHAT_DIR / CC_ANTWORTEN
    neu = not pfad.exists()
    with open(pfad, "a", encoding="utf-8") as f:
        f.write(json.dumps({"token": rest[0], "wahl": rest[1], "von": user, "ts": time.time()}) + "\n")
    if neu:
        os.chmod(pfad, 0o644)       # liest der Chat-Host (Benutzer admin)
    bot_journal("claude_chat", art="antwort")


def entscheidung_ausfuehren(tg, chat, user, e):
    """Entscheidung aus dem Wizard der Karte „Braucht dich“ (25.11.): gleiche Wirkung wie die Knöpfe bzw. eine
    Antwort in Telegram, mit Vermerk „via VS Code“ im Ticket und kurzer Spiegelung in den Chat."""
    project, typ = str(e.get("projekt") or ""), e.get("typ")
    wid = int(e.get("wid") or 0)
    if typ == "budget":
        n = int(e.get("wert") or 0)
        budget_setzen(n)
        mensch_journal(f"API-Tagesbudget auf {n} $ (VS Code)", user, None, None)
        tg.send(tr("💻 💳 Tagesbudget API-Rückfall: <b>{n} $</b> <i>(VS Code)</i>", n=n), chat_id=chat)
        return
    if not project or not wid:
        raise ValueError("Projekt und Item fehlen")
    if typ == "frage":
        text = entscheidung_text(e)
        if not text:
            raise ValueError("keine Antwort")
        if answer_item(tg, chat, user, project, wid, text, quelle="VS Code"):
            mensch_journal("Fragen im Wizard beantwortet", user, project, wid)
        return
    aktion = e.get("aktion")
    frei = (e.get("text") or "").strip()
    if aktion not in WIZARD_AKTIONEN:
        if not frei:
            raise ValueError("unbekannte Aktion")
        aktion = "esc_retry" if typ == "eskalation" else "blk_retry" if typ == "blockiert" else None
    if frei:
        ado.add_comment(project, wid, f"**Anweisung von {user} via VS Code:**\n\n{frei[:4000]}")
    if aktion is None:                         # nur Hinweis (z. B. Freigabe mit Kommentar „später“)
        mensch_journal("Hinweis im Wizard", user, project, wid)
        return
    data = f"ready|{project}|{wid}|expedite" if aktion == "ready_exp" else f"{aktion}|{project}|{wid}"
    tg.send(tr("💻 <b>{wer}</b> entscheidet {ticket}: {aktion} <i>(VS Code)</i>", wer=esc(user), ticket=item_link(project, wid),
               aktion=esc(e.get('label') or aktion)), chat_id=chat)
    handle_callback(tg, {"id": "vscode", "data": data, "from": {"first_name": user}, "message": {"chat": {"id": chat}, "message_id": 0}})


def monitor_eingabe(tg, e):
    """Eingabe aus dem VS-Code-Monitor: nach Telegram spiegeln, dann wie eine Telegram-Nachricht verarbeiten."""
    chat = tg.chats[0]
    von = letzter_name()
    if e.get("art") == "claude_chat":
        claude_chat_melden(tg, chat, e)
        return
    if e.get("art") == "entscheidung":
        bot_journal("entscheidung", art=e.get("typ"), quelle="vscode")
        entscheidung_ausfuehren(tg, chat, von, e)
        return
    if e.get("art") == "knopf":
        bezug = int(e["bezug"])
        label = e.get("label") or knopf_text(chat_eintrag(BOT, bezug).get("knoepfe"), e.get("data"))
        tg.send(tr("💻 <b>{wer}</b> wählt „{knopf}“ <i>(VS Code)</i>", wer=esc(von), knopf=esc(label)), chat_id=chat, reply_to=bezug,
                mitschnitt={"art": "knopf", "quelle": "vscode", "bezug": bezug, "data": e.get("data"), "label": label, "von": von})
        bot_journal("knopf", art=(e.get("data") or "").split("|")[0], quelle="vscode")
        handle_callback(tg, {"id": "vscode", "data": e.get("data", ""), "from": {"first_name": von},
                             "message": {"chat": {"id": chat}, "message_id": bezug}})
        return
    text = (e.get("text") or "").strip()
    if not text:
        return
    antwort_auf = int(e["antwort_auf"]) if e.get("antwort_auf") else None
    ids = tg.send(f"💻 <b>{esc(von)}</b> <i>(VS Code)</i>\n{esc(text)}", chat_id=chat, reply_to=antwort_auf,
                  mitschnitt={"art": "ein", "quelle": "vscode", "text": text, "von": von})
    msg = {"message_id": ids.get(chat), "chat": {"id": chat}, "from": {"first_name": von}, "text": text}
    if antwort_auf:
        bezug = chat_eintrag(BOT, antwort_auf)
        msg["reply_to_message"] = {"message_id": antwort_auf, "text": html_to_text(bezug.get("text") or "")}
    bot_journal("eingang", art="befehl" if text.startswith("/") else "antwort" if antwort_auf else "nachricht", quelle="vscode")
    handle_message(tg, msg)


def eingang_schleife():
    """Holt Eingaben aus dem Monitor (state/chat/<bot>.eingang.jsonl) – Datei wird atomar übernommen."""
    pfad = CHAT_DIR / f"{BOT}.eingang.jsonl"
    while True:
        time.sleep(1)
        try:
            if not pfad.exists() or pfad.stat().st_size == 0:
                continue
            arbeit = pfad.with_name(pfad.name + ".arbeit")
            pfad.rename(arbeit)
            time.sleep(0.2)                 # ein gerade laufendes Anhängen abschließen lassen
            zeilen = arbeit.read_text(encoding="utf-8").splitlines()
            arbeit.unlink()
        except OSError as ex:
            log(f"Monitor-Eingang: {ex!r}")
            continue
        tg = Telegram(load_config(), name=BOT)
        for z in zeilen:
            try:
                monitor_eingabe(tg, json.loads(z))
            except Exception as ex:
                log(f"Monitor-Eingabe: {ex!r}")
                tg.send(tr("⚠️ Fehler bei Eingabe aus VS Code: <code>{fehler}</code>", fehler=esc(str(ex)[:300])), chat_id=tg.chats[0])


def kontingente_schleife():
    """Kontingente jede Minute in den Status – unabhängig davon, wann der Dispatcher neuen Code lädt
    (der Bot startet bei jedem Update sofort neu). Liest der VS-Code-Monitor und /status."""
    import dispatcher as D
    while True:
        try:
            D.kontingente_veroeffentlichen()
        except Exception as e:
            log(f"Kontingente: {e!r}")
        time.sleep(60)


# Wächter für den Dispatcher: Lebt der Prozess, hängt aber die Hauptschleife, bemerkt systemd das nicht. Der Dispatcher
# schreibt bei jeder Runde einen Herzschlag in den Status; ist er zu alt, startet der Host-Bot den Dienst neu. Laufende
# Jobs sind eigene Prozesse und werden nach dem Neustart wieder übernommen.
HERZSCHLAG_GRENZE_MIN = {"abfrage": 20, "ausrollen": 150}
WAECHTER_PAUSE_MIN = 30


def herzschlag_alter_min(status, jetzt=None):
    """(Alter in Minuten, Grenze) des Herzschlags; (None, None) ohne Herzschlag (alter Code, noch nie gelaufen)."""
    hs = status.get("herzschlag")
    if not hs:
        return None, None
    try:
        alter = ((jetzt or datetime.now()) - datetime.fromisoformat(hs)).total_seconds() / 60
    except ValueError:
        return None, None
    return alter, HERZSCHLAG_GRENZE_MIN.get(status.get("herzschlag_grund"), 20)


def waechter_schleife():
    letzter = 0.0
    while True:
        time.sleep(60)
        try:
            alter, grenze = herzschlag_alter_min(read_json("status"))
            if alter is None or alter < grenze or time.time() - letzter < WAECHTER_PAUSE_MIN * 60:
                continue
            letzter = time.time()
            log(f"Wächter: Dispatcher-Herzschlag {alter:.0f} Min. alt – Neustart")
            r = subprocess.run(["systemctl", "--user", "restart", "agent-dispatcher.service"],
                               capture_output=True, text=True, timeout=120)
            import dispatcher as D
            D.journal("waechter_neustart", alter_min=round(alter), grenze_min=grenze, rc=r.returncode,
                      fehler=(r.stderr or "")[:200])
            notify(tr("🐕 Dispatcher hing ({min} Min. ohne Lebenszeichen) – automatisch neu gestartet.", min=f"{alter:.0f}")
                   + ("" if r.returncode == 0 else tr(" Neustart schlug fehl.")))
        except Exception as e:
            log(f"Wächter: {e!r}")


def main():
    log(f"Bot startet ({BOT})")
    if BOT in ("_host", "_alt") or not any(p.get("telegram") for p in load_config()["projects"] if p["project"] != BOT):
        threading.Thread(target=kontingente_schleife, daemon=True).start()
        threading.Thread(target=waechter_schleife, daemon=True).start()
    threading.Thread(target=eingang_schleife, daemon=True).start()
    me = Telegram(load_config(), name=BOT).call("getMe", timeout=150)
    log(f"Telegram getMe: ok={me.get('ok')} bot={me.get('result', {}).get('username')} {me.get('description', '')}")
    offset = read_json("bot").get(bot_state_key("offset"), read_json("bot").get("offset", 0) if BOT == "_alt" else 0)
    last_err = None
    while True:
        cfg = load_config()
        tg = Telegram(cfg, name=BOT)
        res = tg.call("getUpdates", {"offset": offset, "timeout": 50, "allowed_updates": ["message", "callback_query"]},
                      timeout=200)
        if not res.get("ok"):
            err = res.get("description", "unbekannt")
            if err != last_err:
                log(f"getUpdates fehlgeschlagen: {err}")
                last_err = err
            time.sleep(10)
            continue
        if last_err:
            log("Telegram wieder erreichbar")
            last_err = None
        for upd in res["result"]:
            offset = upd["update_id"] + 1
            with locked_json("bot") as b:
                b[bot_state_key("offset")] = offset
            src = upd.get("message") or (upd.get("callback_query") or {}).get("message") or {}
            chat = src.get("chat", {}).get("id")
            if chat in tg.chats:
                eingang_mitschreiben(upd)
            if chat not in tg.chats:
                if upd.get("message"):
                    tg.send(tr("Dieser Chat ist nicht freigeschaltet. Chat-ID: <code>{chat}</code>", chat=chat), chat_id=chat)
                    log(f"Unbekannter Chat {chat}")
                continue
            try:
                if upd.get("callback_query"):
                    bot_journal("knopf", art=(upd["callback_query"].get("data") or "").split("|")[0])
                    handle_callback(tg, upd["callback_query"])
                else:
                    m = upd["message"]
                    art = ("befehl" if (m.get("text") or "").startswith("/") else "sprache" if m.get("voice")
                           else "antwort" if m.get("reply_to_message") else "nachricht")
                    bot_journal("eingang", art=art)
                    handle_message(tg, m)
            except Exception as e:
                log(f"Fehler: {e!r}")
                tg.send(tr("⚠️ Fehler: <code>{fehler}</code>", fehler=esc(str(e)[:500])), chat_id=chat)


if __name__ == "__main__":
    main()
