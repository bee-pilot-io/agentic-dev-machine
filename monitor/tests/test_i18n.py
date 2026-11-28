#!/usr/bin/env python3
"""Tests der Übersetzung (i18n) des Dashboards: Katalog monitor/i18n.json, t()-Aufrufe und Suche nach fest
eingebauten deutschen Texten in index.html, chat.html, web.html und der VS-Code-Erweiterung.

Aufruf:  python3 monitor/tests/test_i18n.py                 # alle Tests
         python3 monitor/tests/test_i18n.py --scan DATEI     # deutsche Texte außerhalb von t() in DATEI auflisten
         python3 monitor/tests/test_i18n.py --keys DATEI [KATALOG.json …]  # t()-Schlüssel ohne Katalogeintrag

Katalog: {"<deutscher Text>": {"en": "…", "es": "…"}} – der Schlüssel ist der deutsche Quelltext (de).
Die Suche ist eine Heuristik (Umlaute, häufige deutsche Wörter); bewusste Ausnahmen stehen in AUSNAHMEN.
"""
import html.parser
import json
import re
import sys
import unittest
from pathlib import Path

MONITOR = Path(__file__).resolve().parent.parent
KATALOG = MONITOR / "i18n.json"
SPRACHEN = ("en", "es")
DATEIEN = ["index.html", "chat.html", "web.html", "vscode-extension/extension.js"]

# Bewusst nicht übersetzt (exakter Literaltext nach dem Entfernen von HTML-Tags, getrimmt)
AUSNAHMEN = {
    "de-DE",
    "· projekte/*.yaml",                 # Pfad der Projektdateien
}

# ------------------------------------------------------------------ Heuristik „deutscher Text“

WOERTER = set("""
und oder nicht der den dem des ein eine einen einem einer ist sind wird werden wurde wurden mit für auf noch
kein keine keinen keiner bitte jetzt alle alles neu neue neuer neues neuen wieder schon nur über von bis seit zum zur
im ins beim nach bei aus wenn dann hier diese dieser dieses sich auch sofort läuft laufen laufend laufende wartet
warten fehler speichern gespeichert löschen gelöscht abbrechen lade laden öffnen schließen heute gestern stunden
minuten sekunden std sek zurück weiter einstellungen verbinde verbindung ausgabe zeilen beendet überlegt auftrag
aufträge kosten verbraucht frei aktiv ändern geändert änderung änderungen prüfen geprüft anlegen vorhanden fehlt
gültig ungültig nötig rückgängig verlauf zeit wer dateien datei stand projekt projekte abo guthaben monat woche
tage mehr weniger offen offene erledigt fertig letzte letzten nächste gerade erst ohne etwa ca uhr ja nein hat
haben kann muss soll gibt geht steht zeigt startet starten gestartet stoppen keine wählen gewählt übernehmen
senden nachricht antwort fragen frage entscheidung entscheidungen umsetzung planung nacharbeit rückschau lernen
prüfung maschine rechner zugang zugänge anmelden angemeldet abgemeldet erneuern regeln regel kanal modell modelle
kapazität benachrichtigungen meldung meldungen zusammenfassung kennzeichnung gleichzeitige höchstens läufe
runden phase zeitlimit züge abfrage intervall sekunden kontingent springt ein schwellen warnschwelle verfügbar
installiert installieren aktualisieren version versionen freigegeben vorab stabil schalter aktuell bereits sonst
noch wieviel wie viel welche welcher welches warum weil damit dafür dazu darin davon gesperrt erlaubt verboten
fehlgeschlagen erfolgreich erfolg unbekannt unterbrochen erneut versuche agenten jeder jede jedes
""".split())
UMLAUT = re.compile(r"[äöüÄÖÜß]")
_TAG = re.compile(r"<[^<>]*>")
_ATTR = re.compile(r"""\b(title|placeholder|data-tip|aria-label|alt)\s*=\s*(?:"([^"]*)"|'([^']*)')""")


def deutsch(text):
    """Wirkt der (von Tags befreite) Text wie deutscher UI-Text?"""
    s = re.sub(r"&\w+;|&#\d+;", " ", text).strip()
    if not re.search(r"[A-Za-zÄÖÜäöüß]{2,}", s):
        return False
    if re.fullmatch(r"[\[/.?&#]?[a-z_$][\w$.:/#\[\]=?&|\"'*-]*", s):   # Bezeichner, Selektoren, API-Pfade, Abfragen
        return False
    if re.fullmatch(r"[A-Z]{2,}", s):                            # Tag-Namen, Konstanten
        return False
    if re.search(r"\{[^{}]*:[^{}]*;", s):                         # CSS-Regeln
        return False
    if re.fullmatch(r"[a-z][\w-]*( \S+)* --\w.*", s):              # Shell-Befehle mit Optionen
        return False
    if re.fullmatch(r"[\w.-]+\.(md|txt|yaml|json|py|sh|js|mjs|html)", s):
        return False
    if UMLAUT.search(s):
        return True
    return any(w.lower() in WOERTER for w in re.findall(r"[A-Za-zÄÖÜäöüß]+", s))


def texte_aus_html(fragment):
    """Sichtbare Texte eines HTML-Fragments: Text ohne Tags (pro Textstück) und Attributwerte title/placeholder/…"""
    out = [m.group(2) if m.group(2) is not None else m.group(3) for m in _ATTR.finditer(fragment)]
    out += [x for x in _TAG.split(fragment)]
    return [x.strip() for x in out if x and x.strip()]


# ------------------------------------------------------------------ JS-Lexer (Strings, Templates, Kommentare, Regex)

_REGEX_VOR = set("(,=:[!&|?{};+-*%<>~^")
_REGEX_WORT = {"return", "typeof", "case", "in", "of", "else", "void", "delete", "new", "throw", "await", "yield"}


class Literal:
    def __init__(self, art, teile, pos, in_t):
        self.art, self.teile, self.pos, self.in_t = art, teile, pos, in_t   # teile: statische Textstücke

    @property
    def text(self):
        return "${…}".join(self.teile)


def js_literale(src, versatz=0):
    """Alle String- und Template-Literale (auch in ${…} verschachtelt) mit Position und ob sie erstes Argument von t( sind."""
    out = []
    n = len(src)

    def ist_t_aufruf(i):
        j = i - 1
        while j >= 0 and src[j] in " \t\r\n":
            j -= 1
        if j < 0 or src[j] != "(":
            return False
        j -= 1
        while j >= 0 and src[j] in " \t":
            j -= 1
        if j < 0 or src[j] != "t":
            return False
        return j == 0 or not (src[j - 1].isalnum() or src[j - 1] in "_$.")

    def string(i):
        q = src[i]
        j = i + 1
        buf = []
        while j < n and src[j] != q:
            if src[j] == "\\":
                buf.append(src[j:j + 2])
                j += 2
                continue
            if src[j] == "\n":
                break
            buf.append(src[j])
            j += 1
        return j + 1, "".join(buf)

    def template(i):
        j = i + 1
        teile, buf = [], []
        while j < n and src[j] != "`":
            if src[j] == "\\":
                buf.append(src[j:j + 2])
                j += 2
            elif src.startswith("${", j):
                teile.append("".join(buf))
                buf = []
                j = code(j + 2, ende="}")
            else:
                buf.append(src[j])
                j += 1
        teile.append("".join(buf))
        return j + 1, teile

    def code(i, ende=None):
        tiefe = 0
        letzt = ""          # letztes signifikantes Zeichen bzw. Wort
        while i < n:
            c = src[i]
            if ende and c == "}" and tiefe == 0:
                return i + 1
            if c in "{":
                tiefe += 1
            elif c == "}":
                tiefe -= 1
            if src.startswith("//", i):
                k = src.find("\n", i)
                i = n if k < 0 else k
                continue
            if src.startswith("/*", i):
                k = src.find("*/", i + 2)
                i = n if k < 0 else k + 2
                continue
            if c in "'\"":
                in_t = ist_t_aufruf(i)
                j, s = string(i)
                k = j
                while k < n and src[k] in " \t":
                    k += 1
                if not (letzt in ("{", ",") and k < n and src[k] == ":"):    # Objekt-Schlüssel sind Daten
                    out.append(Literal("str", [s], versatz + i, in_t))
                i, letzt = j, "a"
                continue
            if c == "`":
                in_t = ist_t_aufruf(i)
                pos = len(out)
                j, teile = template(i)
                out.insert(pos, Literal("tpl", teile, versatz + i, in_t))
                i, letzt = j, "a"
                continue
            if c == "/" and (letzt == "" or letzt in _REGEX_VOR or letzt in _REGEX_WORT):
                j, klasse = i + 1, False
                while j < n and src[j] != "\n":
                    if src[j] == "\\":
                        j += 2
                        continue
                    if src[j] == "[":
                        klasse = True
                    elif src[j] == "]":
                        klasse = False
                    elif src[j] == "/" and not klasse:
                        break
                    j += 1
                j += 1
                while j < n and src[j].isalpha():
                    j += 1
                i, letzt = j, "a"
                continue
            if c.isalnum() or c in "_$":
                k = i
                while k < n and (src[k].isalnum() or src[k] in "_$"):
                    k += 1
                letzt = src[i:k]
                i = k
                continue
            if not c.isspace():
                letzt = c
            i += 1
        return i

    code(0)
    return out


def t_schluessel(src):
    """Schlüssel aller t('…')-Aufrufe mit festem Text (Templates ohne ${…})."""
    return [(lit.teile[0], lit.pos) for lit in js_literale(src) if lit.in_t and len(lit.teile) == 1]


def entschluesseln(s):
    """JS-Escapes eines Literaltexts auflösen (\\n, \\', \\u00e4 …)."""
    try:
        return json.loads('"' + s.replace('"', '\\"').replace("\\'", "'").replace("\\`", "`").replace("\\$", "$") + '"')
    except ValueError:
        return s


# ------------------------------------------------------------------ Dateien zerlegen

def skripte_und_markup(text):
    """(Liste (Versatz, JS-Quelltext), Markup ohne <script>/<style>)"""
    skripte = [(m.start(1), m.group(1)) for m in re.finditer(r"<script[^>]*>(.*?)</script>", text, re.S)]
    markup = re.sub(r"<script[^>]*>.*?</script>|<style[^>]*>.*?</style>", "", text, flags=re.S)
    return skripte, markup


class _Markup(html.parser.HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.texte = []

    def handle_starttag(self, tag, attrs):
        for k, v in attrs:
            if k in ("title", "placeholder", "data-tip", "aria-label", "alt") and v and v.strip():
                self.texte.append(v.strip())

    def handle_data(self, data):
        if data.strip():
            self.texte.append(data.strip())


def funde(pfad, katalog=None):
    """Deutsche Texte außerhalb von t() (bzw. im Markup ohne Katalogeintrag): Liste (Zeile, Text)."""
    katalog = katalog or {}
    text = Path(pfad).read_text(encoding="utf-8")
    zeile = lambda pos: text.count("\n", 0, pos) + 1
    if str(pfad).endswith((".js", ".mjs")):
        skripte, markup = [(0, text)], ""
    else:
        skripte, markup = skripte_und_markup(text)
    out = []
    for versatz, src in skripte:
        for lit in js_literale(src, versatz):
            if lit.in_t:
                continue
            # Platzhalter ${…} als \0, damit Tags über Platzhalter hinweg erkannt werden
            for stueck in texte_aus_html(entschluesseln("\0".join(lit.teile))):
                for s in stueck.split("\0"):
                    s = s.strip()
                    if s and s not in AUSNAHMEN and deutsch(s):
                        out.append((zeile(lit.pos), s))
    if markup:
        p = _Markup()
        p.feed(markup)
        for s in p.texte:
            if s not in katalog and s not in AUSNAHMEN and deutsch(s):
                out.append((0, s))
    return out


def katalog_laden(*pfade):
    k = {}
    for p in pfade or [KATALOG]:
        k.update(json.loads(Path(p).read_text(encoding="utf-8")))
    return k


PLATZHALTER = re.compile(r"\{(\w+)\}")


# ------------------------------------------------------------------ Tests

class Katalog(unittest.TestCase):
    def setUp(self):
        self.k = katalog_laden()

    def test_vollstaendig(self):
        """Jeder Eintrag hat de (Schlüssel), en und es – nicht leer, gleiche Platzhalter."""
        fehler = katalog_pruefen(self.k)
        self.assertEqual(fehler, [], "\n".join(fehler[:50]))

    def test_t_schluessel_im_katalog(self):
        """Jeder t('…')-Aufruf mit festem Text hat einen Katalogeintrag."""
        fehlend = []
        for datei in DATEIEN:
            text = (MONITOR / datei).read_text(encoding="utf-8")
            skripte = [(0, text)] if datei.endswith(".js") else skripte_und_markup(text)[0]
            for versatz, src in skripte:
                for k, pos in t_schluessel(src):
                    k = entschluesseln(k)
                    if k not in self.k:
                        fehlend.append(f"{datei}:{text.count(chr(10), 0, versatz + pos) + 1}: {k!r}")
        for k in re.findall(r'\btr\("((?:[^"\\]|\\.)*)"', (MONITOR / "server.py").read_text(encoding="utf-8")):
            if k not in self.k:
                fehlend.append(f"server.py: tr({k!r})")
        self.assertEqual(fehlend, [], "\n".join(fehlend[:80]))

    def test_keine_festen_deutschen_texte(self):
        """Keine deutschen UI-Texte außerhalb des Katalogs (Heuristik)."""
        alle = []
        for datei in DATEIEN:
            alle += [f"{datei}:{z}: {s!r}" for z, s in funde(MONITOR / datei, self.k)]
        self.assertEqual(alle, [], f"{len(alle)} Funde:\n" + "\n".join(alle[:80]))


class Heuristik(unittest.TestCase):
    def test_lexer(self):
        src = ("const a = t('Hallo Welt'); b = `x ${t(`Neu`)} läuft ${y ? 'nicht' : \"ok\"}`; r = /ä'ü/g; // für\n"
               "const m = { 'Planung': 1, x: 'Fertig' };")
        lits = js_literale(src)
        self.assertEqual([(l.text, l.in_t) for l in lits],
                         [("Hallo Welt", True), ("x ${…} läuft ${…}", False), ("Neu", True), ("nicht", False), ("ok", False),
                          ("Fertig", False)])

    def test_deutsch(self):
        self.assertTrue(deutsch("Speichern und prüfen"))
        self.assertTrue(deutsch("Läuft"))
        self.assertFalse(deutsch("monitorProjekt"))
        self.assertFalse(deutsch("Ready for Agent"))
        self.assertFalse(deutsch("rl-hinweis"))


def katalog_pruefen(k):
    """Fehlerliste für einen Katalog (bzw. ein Teilstück): de/en/es vorhanden, nicht leer, gleiche Platzhalter."""
    fehler = []
    for de, v in k.items():
        if not de.strip():
            fehler.append("leerer Schlüssel")
            continue
        if not isinstance(v, dict):
            fehler.append(f"{de!r}: kein Objekt")
            continue
        if "de" in v and v["de"] != de:
            fehler.append(f"{de!r}: de weicht vom Schlüssel ab")
        for s in SPRACHEN:
            if not isinstance(v.get(s), str) or not v[s].strip():
                fehler.append(f"{de!r}: {s} fehlt")
            elif set(PLATZHALTER.findall(v[s])) != set(PLATZHALTER.findall(de)):
                fehler.append(f"{de!r}: Platzhalter in {s} passen nicht")
    return fehler


if __name__ == "__main__":
    if len(sys.argv) > 2 and sys.argv[1] == "--katalog":
        f = katalog_pruefen(katalog_laden(*sys.argv[2:]))
        print("\n".join(f) or "Katalog vollständig")
        sys.exit(1 if f else 0)
    if len(sys.argv) > 2 and sys.argv[1] == "--scan":
        kat = katalog_laden(*sys.argv[3:]) if len(sys.argv) > 3 else (katalog_laden() if KATALOG.exists() else {})
        f = funde(sys.argv[2], kat)
        for z, s in f:
            print(f"{z}: {s}")
        print(f"{len(f)} Funde", file=sys.stderr)
        sys.exit(1 if f else 0)
    if len(sys.argv) > 2 and sys.argv[1] == "--keys":
        kat = katalog_laden(*sys.argv[3:]) if len(sys.argv) > 3 else katalog_laden()
        src = Path(sys.argv[2]).read_text(encoding="utf-8")
        fehlend = sorted({entschluesseln(k) for k, _ in t_schluessel(src)} - set(kat))
        for k in fehlend:
            print(repr(k))
        print(f"{len(fehlend)} Schlüssel ohne Katalogeintrag", file=sys.stderr)
        sys.exit(1 if fehlend else 0)
    unittest.main()
