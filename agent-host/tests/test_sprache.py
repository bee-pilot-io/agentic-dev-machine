"""Sprache der Telegram-Texte (host.yaml: sprache de|en|es): Katalog vollständig, Deutsch unverändert, Englisch und
Spanisch gerendert, Routine bleibt in jeder Sprache still und Wichtiges kommt."""
import ast
import re
import sys
from pathlib import Path

REPO = Path(sys.argv[1])
sys.path.insert(0, str(REPO))
import hostlib as H
import i18n

KAT = i18n.KATALOG

# 1) Jede Vorlage im Code (tr("…"), N_("…"), bash: tr_text '…') steht im Katalog – mit Englisch und Spanisch
def vorlagen_im_code():
    gefunden = {}
    dateien = [f for f in REPO.glob("*.py") if f.name != "i18n.py"]
    dateien += [f for f in (REPO / "bin").glob("*.py")]
    for f in dateien:
        for knoten in ast.walk(ast.parse(f.read_text(), str(f))):
            if not isinstance(knoten, ast.Call):
                continue
            name = knoten.func.attr if isinstance(knoten.func, ast.Attribute) else getattr(knoten.func, "id", "")
            if name in ("tr", "N_") and knoten.args and isinstance(knoten.args[0], ast.Constant) \
                    and isinstance(knoten.args[0].value, str):
                gefunden.setdefault(knoten.args[0].value, f"{f.name}:{knoten.lineno}")
            elif name in ("tr", "N_") and knoten.args and isinstance(knoten.args[0], ast.JoinedStr):
                raise AssertionError(f"f-String als Vorlage (nicht nachschlagbar): {f.name}:{knoten.lineno}")
    bash = (REPO / "bin" / "aktualisieren").read_text()
    for m in re.finditer(r"tr_text '((?:[^'\\]|'\\'')*)'", bash):
        gefunden.setdefault(m.group(1).replace("'\\''", "'"), "bin/aktualisieren")
    return gefunden


im_code = vorlagen_im_code()
fehlt = {v: wo for v, wo in im_code.items() if v not in KAT}
assert not fehlt, "Nicht im Katalog:\n" + "\n".join(f"{wo}: {v!r}" for v, wo in fehlt.items())
assert len(im_code) >= 30, len(im_code)
ungenutzt = [v for v in KAT if v not in im_code]
assert not ungenutzt, "Katalog-Einträge ohne Verwendung:\n" + "\n".join(map(repr, ungenutzt))

TAG = re.compile(r"</?[a-z-]+(?:\s[^>]*)?>")
for de, uebers in KAT.items():
    assert isinstance(uebers, tuple) and len(uebers) == 2 and all(isinstance(u, str) and u.strip() for u in uebers), de
    assert "sprache" not in i18n.platzhalter(de), ("Platzhalter „sprache“ ist für tr() reserviert", de)
    for u in uebers:
        assert i18n.platzhalter(u) == i18n.platzhalter(de), (de, u)
        u.format(**{f: "x" for f in i18n.platzhalter(u)})
        assert sorted(TAG.findall(u)) == sorted(TAG.findall(de)), ("HTML-Tags anders", de, u)
        erstes = de.lstrip()[:1]
        if erstes and not erstes.isalnum() and erstes not in "{<(„\"'…–-":
            assert u.lstrip().startswith(erstes), ("Emoji am Anfang fehlt", de, u)

# 2) Deutsch: die Vorlage selbst; unbekannte Texte bleiben deutsch; Sprache aus host.yaml
assert H.sprache() == "de"
assert i18n.tr("Warum {k}: {grund}", k="B", grund="weil") == "Warum B: weil"
assert i18n.tr("unbekannter Text {x}", sprache="en", x=1) == "unbekannter Text 1"
(H.HOST_DIR).mkdir(parents=True, exist_ok=True)
(H.HOST_DIR / "host.yaml").write_text("sprache: en\n")
assert H.sprache() == "en" and i18n.tr("Warum {k}: {grund}", k="B", grund="because") == "Why B: because"
(H.HOST_DIR / "host.yaml").write_text("sprache: es\n")
assert i18n.tr("Warum {k}: {grund}", k="B", grund="x") == "Por qué B: x"
(H.HOST_DIR / "host.yaml").unlink()
assert H.sprache() == "de"

# 3) Routine bleibt in jeder Sprache still, Wichtiges kommt – für jede Vorlage im Katalog, die mit einem Zeichen beginnt
def beispiel(v):
    return v.format(**{f: "webshop.example" for f in i18n.platzhalter(v)})


routine_de = [de for de in KAT if any(m.search(H.html_to_text(beispiel(de)).lstrip()) for m in H.ROUTINE_MUSTER)]
assert len(routine_de) >= 5, routine_de
for de, (en, es) in KAT.items():
    ist = de in routine_de
    for u in (en, es):
        text = beispiel(u) + "\nDetails"
        if ist:
            assert H.ist_routine(text), ("übersetzte Routine nicht erkannt", de, u)
        elif not de.startswith("{") and not de[:1].isalnum():
            assert not H.ist_routine(text), ("übersetzte wichtige Meldung als Routine", de, u)

GESENDET = []


class FakeTelegram:
    def __init__(s, cfg, projekt=None):
        pass

    def send(s, text, buttons=None):
        GESENDET.append((text, buttons))
        return {1: 1}


H.Telegram = FakeTelegram
H.load_config = lambda: {"projects": []}
for sp in ("de", "en", "es"):
    H.sprache = lambda sp=sp: sp
    GESENDET.clear()
    for de in routine_de:
        H.notify(i18n.tr(de, **{f: "AB#1" for f in i18n.platzhalter(de)}))
    assert GESENDET == [], (sp, GESENDET)
    wichtig = [de for de in KAT if de not in routine_de and de[:1] in "🚨⛔🙋🛑"]
    for de in wichtig:
        H.notify(i18n.tr(de, **{f: "AB#1" for f in i18n.platzhalter(de)}))
    assert len(GESENDET) == len(wichtig) > 0, (sp, len(GESENDET), len(wichtig))
    z = H.routine_zusammenfassung()
    assert z.startswith({"de": "Still erledigt seit gestern:", "en": "Done quietly since yesterday:",
                         "es": "Hecho en silencio desde ayer:"}[sp]), z

# 4) Fragen: nur der Rahmen wird übersetzt, die Inhalte der Agenten bleiben
f = [{"nr": "F1", "titel": "Aufteilung", "frage": "Darf das Item aufgeteilt werden?", "warum": "zu groß",
      "optionen": [{"k": "A", "name": "Aufteilen", "text": "", "folge": ""}, {"k": "B", "name": "Erst Fix", "text": "", "folge": ""}],
      "empfehlung": "B", "empfehlung_grund": "Der Fehler stört."}]
H.sprache = lambda: "de"
assert "⭐ Empfehlung <b>B</b>: Erst Fix" in H.fragen_nachricht("❓", f)
H.sprache = lambda: "en"
n = H.fragen_nachricht("❓", f)
assert "⭐ Recommended <b>B</b>: Erst Fix" in n and "Why B: Der Fehler stört." in n and "Darf das Item" in n, n
H.sprache = lambda: "es"
assert "⭐ Recomendación <b>B</b>: Erst Fix" in H.fragen_nachricht("❓", f)
print("ALLE TESTS OK")
