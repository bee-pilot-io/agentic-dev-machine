"""Beispielmeldungen in de/en/es: Job-Fehler mit Ticket-Kennung des Trackers (Linear: BLOG-1 statt AB#1), /hilfe,
Prozess-Ablehngründe als Knöpfe, Update-Frage aus bin/aktualisieren (tr_text) samt Rückfall auf Deutsch."""
import os
import shutil
import subprocess
import sys
from pathlib import Path

REPO = Path(sys.argv[1])
sys.path.insert(0, str(REPO))
import hostlib as H
H.Ado = lambda: None
KONFIG = {"projects": [{"project": "blog", "linear_team": "BLOG"}], "linear_workspace": "bee"}
H.load_config = lambda: KONFIG
import dispatcher as D

SPRACHE = ["de"]
H.sprache = lambda: SPRACHE[0]

# 1) Job-Fehler: Ticket in der Schreibweise des Trackers, Phase und Rahmen übersetzt, Deutsch wie bisher
job = {"project": {"project": "blog"}, "phase": "PLAN", "wid": 1, "title": "Login"}
assert D.describe(job) == "Planung · blog · BLOG-1 · Login", D.describe(job)
fehler = {"de": "⚠️ Fehler im Job Planung · blog · BLOG-1 · Login:",
          "en": "⚠️ Error in job Planning · blog · BLOG-1 · Login:",
          "es": "⚠️ Error en el trabajo Planificación · blog · BLOG-1 · Login:"}
for sp, erwartet in fehler.items():
    SPRACHE[0] = sp
    t = D.tr("⚠️ Fehler im Job {job}:\n<code>{fehler}</code>\nNächster Versuch in {min} Min.; weitere gleiche Fehler "
             "werden nicht erneut gemeldet.", job=D.esc(D.describe(job, None)), fehler="boom", min=5)
    assert t.startswith(erwartet) and "<code>boom</code>" in t, (sp, t)
    assert D.describe(job) == "Planung · blog · BLOG-1 · Login", "Log bleibt deutsch"
SPRACHE[0] = "de"
KONFIG["projects"] = [{"project": "webshop.example"}]
assert D.describe(job | {"project": {"project": "webshop.example"}}) == "Planung · webshop.example · AB#1 · Login"

# 2) /hilfe: Befehle bleiben, Text in der Sprache der Maschine, Beispiel-Ticket des Trackers
sys.argv = ["bot.py", "SHOP"]
import bot
GESENDET = []


class TG:
    def send(s, t, chat_id=None, buttons=None, **k):
        GESENDET.append((t, buttons))


hilfe = {"de": "/status – was läuft gerade", "en": "/status – what is running right now", "es": "/status – qué se está ejecutando"}
for sp, zeile in hilfe.items():
    SPRACHE[0] = sp
    t = bot.tr(bot.HELP, bsp1=bot.beispiel_ref(123), bsp2=bot.beispiel_ref(124))
    assert zeile in t and "/verlauf AB#123" in t, (sp, t[:300])
KONFIG["projects"] = [{"project": "blog", "linear_team": "BLOG"}]
assert "/verlauf BLOG-123" in bot.tr(bot.HELP, bsp1=bot.beispiel_ref(123), bsp2=bot.beispiel_ref(124))

# 3) Prozess-Vorschlag abgelehnt: Gründe als Knöpfe übersetzt, callback_data unverändert
from prozess import ABLEHNGRUENDE
SPRACHE[0] = "es"
knoepfe = [[{"text": bot.tr(t), "callback_data": f"proz_grund|v1|{k}"}] for k, t in ABLEHNGRUENDE.items()]
assert [r[0]["text"] for r in knoepfe] == ["no necesario", "causa equivocada", "demasiado arriesgado", "más tarde"], knoepfe
assert knoepfe[0][0]["callback_data"] == "proz_grund|v1|unnoetig"
SPRACHE[0] = "en"
assert bot.tr(ABLEHNGRUENDE["spaeter"]) == "later" and ABLEHNGRUENDE["spaeter"] == "später", "intern bleibt der deutsche Wert"

# 4) Update-Frage aus bin/aktualisieren: tr_text übersetzt über ~/agent-host/i18n.py, ohne i18n.py bleibt sie deutsch
ah = Path.home() / "agent-host"
(ah / "host").mkdir(parents=True, exist_ok=True)
for f in ("i18n.py", "hostlib.py"):
    shutil.copy(REPO / f, ah / f)
quelle = (REPO / "bin" / "aktualisieren").read_text()
funktionen = "\n".join(quelle[quelle.index(f"{n}() {{"):quelle.index("\n}\n", quelle.index(f"{n}() {{")) + 3]
                       for n in ("als_agent", "als_agent_py", "tr_text"))
skript = f"""AGENT_USER=$(id -un)
{funktionen}
tr_text '🆕 <b>Neue Version {{v}}</b> für {{rechner}} (installiert: {{inst}})
{{aenderungen}}

Installieren? Vorher laufen die Tests der neuen Version; geht danach etwas schief, kehrt die Maschine automatisch zu {{inst}} zurück.' \\
  v=v1.0.16 rechner=laptop inst=v1.0.15 aenderungen='A & B'
echo; tr_text '⏰ Später'
"""


def frage():
    r = subprocess.run(["bash", "-c", skript], capture_output=True, text=True, stdin=subprocess.DEVNULL)
    assert r.returncode == 0, r.stderr
    return r.stdout


de = frage()
assert de.startswith("🆕 <b>Neue Version v1.0.16</b> für laptop (installiert: v1.0.15)\nA & B\n\nInstallieren?"), de
assert de.endswith("zu v1.0.15 zurück.\n⏰ Später"), de
(ah / "host" / "host.yaml").write_text("sprache: es\n")
es = frage()
assert es.startswith("🆕 <b>Nueva versión v1.0.16</b>") and "A & B" in es and es.endswith("⏰ Más tarde"), es
(ah / "i18n.py").unlink()                    # alter Stand ohne i18n.py: Frage kommt deutsch statt gar nicht
assert frage() == de
print("ALLE TESTS OK")
