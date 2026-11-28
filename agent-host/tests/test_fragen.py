import sys, json
sys.path.insert(0, sys.argv[1])
beispiel = 'Plan …\n\n## ❓ Offene Fragen – ein Item\n\nDie Umsetzung ist pausiert (Tag `needs-human`). Bitte im Kommentar mit `F1: …`, `F2: …` antworten und danach den Tag `needs-human` entfernen.\n\n### F1 – Aufteilung in mehrere PRs\n**Frage:** Soll die Story in drei Items aufgeteilt werden?\n**Warum relevant:** ~1.500 handgeschriebene Zeilen sind fast das Vierfache des Richtwerts (400, Grundsatz 5).\n**Optionen:**\n- **A)** Drei Items. **a** = Storybook, Tokens und Icons + **Buttons** (~550 Zeilen). **b** = **Kopfzeile und Tab-Leiste** (~500). **c** = **Formularfelder** (~400). Die ACs gelten unverändert je Teil. b und c hängen an a. → Folge: Ich lege b und c im Plan v2 als `New` an (Freigabe durch einen Menschen).\n- **B)** Zwei Items: a + b zusammen (~1.050) und c. → Folge: weiterhin ein sehr großer PR.\n- **C)** Ein PR als begründete Ausnahme. → Folge: ~1.500 Zeilen in einem Review, viele Review-Runden wahrscheinlich.\n\n**Empfehlung des Agenten:** A. Jedes Teil lässt sich einzeln prüfen, und die Folge-Stories können schon nach Teil a starten.\n\n### F2 – Wo erscheint die Gerätevorschau?\n**Frage:** Soll die Vorschau mit Uhrzeit und Akku auch in der App erscheinen?\n**Warum relevant:** Im Design ist eine nachgebildete Systemleiste zu sehen. Auf dem Handy zeichnet das Gerät seine eigene Leiste.\n**Optionen:**\n- **A)** Nur die Fläche in Kopffarbe, Höhe aus dem Gerät. Uhrzeit und Akku nur als Gerätevorschau in Storybook. → Folge: korrekt auf echten Geräten.\n- **B)** Nur als Storybook-Baustein, die App nutzt ihn nicht. → Folge: Die Farbe regelt später die App-Hülle.\n- **C)** Wie im Design auch in der App. → Folge: doppelte Systemleiste, nicht empfohlen.\n\n**Empfehlung des Agenten:** A, weil sie Design und echtes Geräteverhalten verbindet.\n\n### F3 – Schrift in Buttons\n**Frage:** Nutzen Buttons die Hausschrift oder die Schrift der Komponenten-Bibliothek?\n**Warum relevant:** Die Spec legt die Hausschrift fest, die Bibliothek zeigt eine andere. Davon hängt ab, ob eine zweite Schrift geladen wird.\n**Optionen:**\n- **A)** Hausschrift überall, wie in der Spec. → Folge: eine Schrift, einheitliches Schriftbild.\n- **B)** Schrift der Bibliothek für Buttons. → Folge: zweite Schrift, zwei Schriftbilder.\n\n**Empfehlung des Agenten:** A, weil die Spec die Hausschrift ausdrücklich vorgibt.\n\n---\n_Wenn die Empfehlung passt, genügt die Antwort `F1: Empfehlung ok`._'
import hostlib
class FakeAdo:
    def __init__(s): s.c=[]; s.tags={"needs-human"}; s.zustand = "Planning"
    def comments(s, proj, wid, top=15): return [{"id": 7, "text": beispiel}]
    def item(s, proj, wid):
        return {"id": wid, "fields": {"System.State": s.zustand, "System.Title": "Grundbausteine der App",
                                      "System.Tags": "; ".join(s.tags)}}
    def add_comment(s, proj, wid, t): s.c.append(t)
    def set_tags(s, proj, wid, add=(), remove=()): s.tags -= set(remove); s.tags |= set(add)
    def me(s): return {"id": "x"}
hostlib.Ado = FakeAdo
hostlib.load_config = lambda: {"projects": [{"project": "SHOP"}], "telegram": {}}
import dispatcher as D
sent = []
D.notify = lambda text, buttons=None, projekt=None: sent.append((text, buttons)) or {1: 99}
P = {"project": "SHOP"}
D.notify_questions(P, D.ado.item("SHOP", 1), force=True)
text, buttons = sent[0]
import re as _re
sichtbar = _re.sub(r"<blockquote expandable>.*?</blockquote>", "", text, flags=_re.S)
assert "Entscheidung" in text and "```" not in text and "src/" not in text and len(text) < 2800, len(text)
assert len(sichtbar) < 900, (len(sichtbar), sichtbar)    # auf einen Blick: Titel, Frage, Empfehlung je Frage
assert [b["text"] for b in buttons[0]] == ["F1: A ⭐", "F1: B", "F1: C"], buttons[0]
assert buttons[-1][0]["callback_data"] == "accept|SHOP|1"
assert all(len(b["callback_data"].encode()) <= 64 for row in buttons for b in row)
# Bot: Knöpfe drücken
sys.argv = ["bot.py", "SHOP"]
import bot
bot.ado = D.ado
msgs = []
class TG:
    def send(s, t, chat_id=None, buttons=None): msgs.append(t)
bot.mensch_journal = lambda *a: None
bot.frage_beantworten(TG(), 1, "Alex", "SHOP", 1, "F1", "A")
assert "Noch offen: F2, F3" in msgs[-1] and not D.ado.c
bot.frage_beantworten(TG(), 1, "Alex", "SHOP", 1, "F2", "B")
bot.frage_beantworten(TG(), 1, "Alex", "SHOP", 1, "F3", "A")
k = D.ado.c[-1]
assert "F1: A – Drei Items. (Empfehlung)" in k and "F2: B – Nur als Storybook" in k and "(Empfehlung)" not in k.split("F2:")[1].split("\n")[0], k
assert "needs-human" not in D.ado.tags and D.mem(P, 1).get("tg_fragen") is None
bot.frage_beantworten(TG(), 1, "Alex", "SHOP", 1, "F1", "B"); assert "schon beantwortet" in msgs[-1]
# Alle Empfehlungen
D.ado.tags.add("needs-human"); D.notify_questions(P, D.ado.item("SHOP", 1), force=True)
bot.answer_item(TG(), 1, "Alex", "SHOP", 1, "", accept=True)
assert D.ado.c[-1].count("(Empfehlung)") == 3, D.ado.c[-1]
# ein Item: Ein alter Frageknopf darf weder kommentieren noch eine Review-Eskalation entsperren.
D.ado.zustand = "In Review"
D.ado.tags.add("needs-human")
vorher = D.ado.c[:]
bot.answer_item(TG(), 1, "Alex", "SHOP", 1, "", accept=True)
assert D.ado.c == vorher and D.ado.tags == {"needs-human"}
assert "abgelaufen" in msgs[-1]
print(text.replace("<b>","").replace("</b>","").replace("<i>","").replace("</i>","")[:900]); print(D.ado.c[-2])
print("ALLE TESTS OK")
