"""Doku-Konflikte (nur Markdown) nach bestandenem Review selbst lösen: beide Seiten erhalten; Code-Konflikte nicht."""
import subprocess, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import hostlib
hostlib.Ado = lambda: None
import dispatcher as D
def sh(cwd, *a): return subprocess.run(a, cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()
tmp = Path.home() / "g"; tmp.mkdir()
remote, base = tmp / "r.git", tmp / "b"
sh(tmp, "git", "init", "-q", "--bare", "-b", "main", str(remote)); sh(tmp, "git", "clone", "-q", str(remote), str(base))
for k, v in (("user.name", "T"), ("user.email", "t@x")): sh(base, "git", "config", k, v)
tabelle = "| Fachbegriff | Name |\n|---|---|\n| Halter | `Holder` |\n"
(base / "CLAUDE.md").write_text(tabelle); (base / "a.cs").write_text("x\n")
sh(base, "git", "add", "-A"); sh(base, "git", "commit", "-qm", "init"); sh(base, "git", "push", "-q", "origin", "main")

def fall(name, pr_datei, pr_text, main_datei, main_text):
    sh(base, "git", "checkout", "-q", "-B", name, "origin/main")
    (base / pr_datei).write_text(pr_text); sh(base, "git", "commit", "-qam", "pr")
    sh(base, "git", "checkout", "-q", "main"); sh(base, "git", "reset", "-q", "--hard", "origin/main")
    (base / main_datei).write_text(main_text); sh(base, "git", "commit", "-qam", "main"); sh(base, "git", "push", "-q", "origin", "main")
    sh(base, "git", "fetch", "-q", "origin"); sh(base, "git", "checkout", "-q", name)
    return D.doku_konflikt_loesen(base)

# Beide ergänzen eine Zeile am Tabellenende → Konflikt nur in CLAUDE.md → vereinigt
assert fall("pr1", "CLAUDE.md", tabelle + "| Werkstatt | `Workshop` |\n", "CLAUDE.md", tabelle + "| Termin | `Appointment` |\n") == "doku"
t = (base / "CLAUDE.md").read_text()
assert "`Workshop`" in t and "`Appointment`" in t and "<<<<<<<" not in t, t
assert sh(base, "git", "status", "--porcelain") == "" and "Doku-Konflikt" in sh(base, "git", "log", "-1", "--format=%s")
# Code-Konflikt → abbrechen (None), Arbeitskopie sauber
assert fall("pr2", "a.cs", "y\n", "a.cs", "z\n") is None
assert sh(base, "git", "status", "--porcelain") == ""

# Listen-Konflikte: beide hängen an dieselbe Sammeldatei an → vereinigt, Commit „Listen-Konflikt“
liste = "export const STATES = [\n  { a: 1 },\n];\n"
def neu(datei, text):
    (base / datei).write_text(text); sh(base, "git", "add", "-A"); sh(base, "git", "commit", "-qm", "basis " + datei)
    sh(base, "git", "push", "-q", "origin", "HEAD:main"); sh(base, "git", "fetch", "-q", "origin")
sh(base, "git", "checkout", "-q", "main"); sh(base, "git", "reset", "-q", "--hard", "origin/main")
neu("states.ts", liste)
assert fall("pr3", "states.ts", liste.replace("];", "  { b: 2 },\n];"), "states.ts", liste.replace("];", "  { c: 3 },\n];")) == "listen"
t = (base / "states.ts").read_text()
assert "{ b: 2 }" in t and "{ c: 3 }" in t and t.index("{ b: 2 }") < t.index("{ c: 3 }") and "<<<<<<<" not in t, t
assert "Listen-Konflikt" in sh(base, "git", "log", "-1", "--format=%s") and sh(base, "git", "status", "--porcelain") == ""
# Beide fügen denselben Block ein → einmal
sh(base, "git", "checkout", "-q", "main"); sh(base, "git", "reset", "-q", "--hard", "origin/main")
gleich = (base / "states.ts").read_text().replace("];", "  { d: 4 },\n  { x: 0 },\n];")
assert fall("pr4", "states.ts", gleich.replace("{ x: 0 }", "{ y: 0 }"), "states.ts", gleich.replace("{ x: 0 }", "{ z: 0 }")) == "listen"
assert (base / "states.ts").read_text().count("{ d: 4 }") >= 1
# Bestehende Zeile auf beiden Seiten geändert → echter Konflikt
sh(base, "git", "checkout", "-q", "main"); sh(base, "git", "reset", "-q", "--hard", "origin/main")
alt = (base / "states.ts").read_text()
assert fall("pr5", "states.ts", alt.replace("{ a: 1 }", "{ a: 5 }"), "states.ts", alt.replace("{ a: 1 }", "{ a: 6 }")) is None
assert sh(base, "git", "status", "--porcelain") == ""
# JSON: Schlüssel beider Seiten, sortiert wie vorher; gleicher Schlüssel verschieden → Konflikt
sh(base, "git", "checkout", "-q", "main"); sh(base, "git", "reset", "-q", "--hard", "origin/main")
neu("de.json", '{\n  "a": "1",\n  "m": "2"\n}\n')
# beide hängen hinten an (beide ändern das Komma der letzten Zeile) → Textkonflikt → JSON-Weg
assert fall("pr6", "de.json", '{\n  "a": "1",\n  "m": "2",\n  "z": "3"\n}\n', "de.json", '{\n  "a": "1",\n  "m": "2",\n  "b": "4"\n}\n') == "listen"
import json as J
assert J.loads((base / "de.json").read_text()) == {"a": "1", "b": "4", "m": "2", "z": "3"}
assert list(J.loads((base / "de.json").read_text())) == ["a", "b", "m", "z"], (base / "de.json").read_text()  # sortiert, weil vorher sortiert
assert D.json_konflikt('{"k": "1"}', '{"k": "2"}', '{"k": "3"}') is None
assert D.json_konflikt('{"k": "1"}', '{"k": "1", "n": "x"}', '{"k": "1", "n": "y"}') is None
# Lock-Dateien und Migrationen nie vereinigen
sh(base, "git", "checkout", "-q", "main"); sh(base, "git", "reset", "-q", "--hard", "origin/main")
neu("package-lock.json", '{\n  "a": 1\n}\n')
assert fall("pr7", "package-lock.json", '{\n  "a": 1,\n  "b": 2\n}\n', "package-lock.json", '{\n  "a": 1,\n  "c": 3\n}\n') is None
assert sh(base, "git", "status", "--porcelain") == ""
print("ALLE TESTS OK")
