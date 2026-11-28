"""Ruhe in Telegram: Routine bleibt still (Dashboard, Tracker, Zahl im Tagesbericht), Wichtiges kommt kompakt –
höchstens drei Zeilen offen, Rest eingeklappt; alles mit Knöpfen kommt immer; Fragen auf einen Blick lesbar."""
import re
import sys
sys.path.insert(0, sys.argv[1])
import hostlib as H

GESENDET = []


class FakeTelegram:
    def __init__(s, cfg, projekt=None):
        pass

    def send(s, text, buttons=None):
        GESENDET.append((text, buttons))
        return {1: 1}


H.Telegram = FakeTelegram
KONFIG = {"projects": []}
H.load_config = lambda: KONFIG

# 1) Routine still, Wichtiges kommt, Knöpfe immer
routine = ["▶️ Umsetzung (sonnet) · webshop.example · AB#124\nTitel", "📬 PR 12 erstellt · AB#124\nCI und Review folgen.",
           "✅ Review bestanden · PR 12 · AB#124", "🔁 Review nicht bestanden (Runde 1) · PR 12",
           "🔴 CI rot · PR 12 · AB#124\nNacharbeit folgt.", "🎉 <b>Erledigt</b> · webshop.example · AB#124",
           "⏳ <b>Claude-Limit erreicht.</b>\nFreigabe um 14:00.", "🧭 Ticket-Lotse · webshop.example · AB#5",
           "⚠️ Claude: 5-Stunden-Fenster bei 80 % (zurück 14:00)", "📚 Neue Erkenntnisse vorgeschlagen · PR 9"]
wichtig = ["🙋 <b>Bitte freigeben</b> (Agent + Review) · PR 12", "⛔ Blockiert – braucht dich · AB#124",
           "🚨 <b>Dispatcher steht</b> – jede Abfrage scheitert seit 12 Min.", "✅ Dispatcher läuft wieder (stand 12 Min.).",
           "🏁 Feature fertig · AB#100\nScheiben", "✅ webshop.example v1.2.0 ist live.", "🚨 main ist rot · PR 3",
           "🛑 Stillstand: kein Budget mehr.\nWarte auf Freigabe."]
for t in routine:
    assert H.ist_routine(t), t
    H.notify(t)
assert GESENDET == [], GESENDET
for t in wichtig:
    assert not H.ist_routine(t), t
    H.notify(t)
assert len(GESENDET) == len(wichtig)
H.notify("▶️ Ausrollen · v1.2.0", [[{"text": "Stopp", "callback_data": "x"}]])
assert len(GESENDET) == len(wichtig) + 1, "mit Knöpfen immer senden"

# 2) Morgenzusammenfassung zählt das still Erledigte und leert die Sammlung
z = H.routine_zusammenfassung()
assert z.startswith("Still erledigt seit gestern:") and "1 Starts" in z and "1 PRs erstellt" in z and "1 Tickets erledigt" in z, z
assert H.routine_zusammenfassung() == ""

# 3) Alles wieder senden, wenn gewünscht
KONFIG["telegram_alles"] = True
GESENDET.clear()
H.notify(routine[0])
assert len(GESENDET) == 1
KONFIG.pop("telegram_alles")

# 4) Wall of Text: drei Zeilen offen, Log eingeklappt, gültiges HTML, unter dem Telegram-Limit
log = "\n".join(f"89a151fddb37: Layer {i} already exists" for i in range(300))
t = H.kompakt(f"❌ <b>Ausrollen</b> webshop.example v1.1.0 fehlgeschlagen (Exit 1).\nSchritt: Image pushen\nNächster Schritt: /details\n{log}")
oben, _, rest = t.partition("<blockquote expandable>")
assert len([z for z in oben.split("\n") if z.strip()]) == 3 and rest.endswith("</blockquote>"), t[:300]
assert "gekürzt" in rest and len(t) < 4096 and H._ausgeglichen(t)
assert H.kompakt("✅ kurz") == "✅ kurz", "kurze Meldungen bleiben unverändert"
# offene Tags über die dritte Zeile hinaus: nicht mitten im <pre> trennen
p = H.kompakt("Kopf\nZeile 2\n<pre>a\nb\nc\nd\ne</pre>\nnoch\nmehr\nText " + "x" * 500)
assert H._ausgeglichen(p.partition("<blockquote expandable>")[0]) and H._ausgeglichen(p)

# 5) Fragen: auf einen Blick Titel, Frage, Empfehlung; Begründung und Optionen eingeklappt
f = [{"nr": "F1", "titel": "Aufteilung in drei Stories", "frage": "Darf das Item aufgeteilt werden?",
      "warum": "10 Akzeptanzkriterien, ~1.600 Zeilen – passt nicht in einen PR.",
      "optionen": [{"k": "A", "name": "Aufteilung wie vorgeschlagen", "text": "", "folge": "(a) startet sofort"},
                   {"k": "B", "name": "Erst den Tastatur-Fix", "text": "", "folge": "akuter Fehler schneller weg"}],
      "empfehlung": "B", "empfehlung_grund": "Der Fehler stört am Stand gerade."}]
n = H.fragen_nachricht("❓ <b>Entscheidung</b> · webshop.example · AB#124", f)
sichtbar = re.sub(r"<blockquote expandable>.*?</blockquote>", "", n, flags=re.S)
assert "Darf das Item aufgeteilt werden?" in sichtbar and "Empfehlung <b>B</b>: Erst den Tastatur-Fix" in sichtbar
assert "1.600 Zeilen" not in sichtbar and "1.600 Zeilen" in n and "Der Fehler stört" in n
assert H.kompakt(n) == n, "schon gegliedert – nicht doppelt einklappen"
assert len([z for z in sichtbar.split("\n") if z.strip()]) <= 4
print("ALLE TESTS OK")
