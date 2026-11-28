"""Figma für Agenten: Prompts enthalten den Hinweis auf das Werkzeug `figma`, wenn ein Token da ist – sonst die
Anweisung, nach dem Zugang zu fragen statt zu raten. Das Werkzeug erkennt Figma-Links und meldet einen fehlenden Token."""
import os
import subprocess
import sys
sys.path.insert(0, sys.argv[1])
import hostlib


class Fake(hostlib.AdoFachlich):
    pass


hostlib.Ado = Fake
import dispatcher as D

D.FIGMA_TOKEN.unlink(missing_ok=True)
ohne = D.figma_hinweis()
assert "kein Figma-Zugang" in ohne and "Frage" in ohne and "figma bild" not in ohne
D.FIGMA_TOKEN.parent.mkdir(parents=True, exist_ok=True)
D.FIGMA_TOKEN.write_text("figd_test\n")
mit = D.figma_hinweis()
for befehl in ("figma seiten", "figma info", "figma stile", "figma bild"):
    assert befehl in mit, befehl
assert "nie ins Repo" in mit
assert "## Figma" in D.fill("Plan für $PROJECT", {"project": "SHOP"})

# Werkzeug: fehlender Token → klare Meldung, kein Absturz; Link ohne Figma → Fehler
werkzeug = os.path.join(sys.argv[1], "bin", "figma")
env = dict(os.environ, FIGMA_TOKEN_DATEI="/nicht/da")
r = subprocess.run([sys.executable, werkzeug, "info", "https://www.figma.com/design/AbC123/App?node-id=13-625"],
                   capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL, timeout=30)
assert r.returncode != 0 and "Kein Figma-Token" in r.stderr, r.stderr
sys.path.insert(0, os.path.join(sys.argv[1], "bin"))
import importlib.machinery, importlib.util
spec = importlib.util.spec_from_loader("figma_cli", importlib.machinery.SourceFileLoader("figma_cli", werkzeug))
F = importlib.util.module_from_spec(spec); spec.loader.exec_module(F)
assert F.link("https://www.figma.com/design/AbC123/App?node-id=13-625") == ("AbC123", "13:625")
assert F.link("https://www.figma.com/file/XyZ9/Alt") == ("XyZ9", None)
print("ALLE TESTS OK")
