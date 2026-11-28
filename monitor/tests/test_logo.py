#!/usr/bin/env python3
"""Firmenlogo im Kopf des Dashboards: Bildart an den Bytes erkannt, SVG ohne Skript, Größe begrenzt, Austausch und
Löschen, Ablage außerhalb des Programmverzeichnisses."""
import base64
import os
import sys
import tempfile
from pathlib import Path

ORDNER = tempfile.mkdtemp()
os.environ["MONITOR_LOGO_DIR"] = ORDNER
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import server as S

PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 40
JPG = b"\xff\xd8\xff\xe0" + b"\0" * 40
WEBP = b"RIFF\x10\0\0\0WEBPVP8 " + b"\0" * 20
SVG = b'<?xml version="1.0"?>\n<svg xmlns="http://www.w3.org/2000/svg"><rect width="1" height="1"/></svg>'
url = lambda roh, typ="image/png": "data:" + typ + ";base64," + base64.b64encode(roh).decode()

assert S.LOGO_DIR == Path(ORDNER)
assert [S.logo_art(x) for x in (PNG, JPG, WEBP, SVG)] == ["png", "jpg", "webp", "svg"]
for boese in (b'<svg><script>alert(1)</script></svg>', b'<svg onload="x()"></svg>',
              b'<svg><a href="javascript:x()">a</a></svg>', b'<svg><foreignObject></foreignObject></svg>'):
    try:
        S.logo_art(boese)
        raise SystemExit(f"nicht abgelehnt: {boese!r}")
    except ValueError:
        pass
for falsch in (b"GIF89a....", b"<html><body>x</body></html>", b"\x00\x01\x02"):
    try:
        S.logo_art(falsch)
        raise SystemExit(f"nicht abgelehnt: {falsch!r}")
    except ValueError:
        pass

assert S.logo_datei() == (None, None)
assert S.logo_setzen({"daten": url(PNG, "image/svg+xml")})["art"] == "png", "Art aus den Bytes, nicht aus der Angabe"
f, typ = S.logo_datei()
assert f.name == "logo.png" and typ == "image/png" and f.read_bytes() == PNG
assert S.logo_setzen({"daten": url(SVG, "image/svg+xml")})["art"] == "svg"
assert sorted(p.name for p in Path(ORDNER).iterdir()) == ["logo.svg"], "altes Logo ersetzt, keine Reste"
try:
    S.logo_setzen({"daten": url(b"\x89PNG\r\n\x1a\n" + b"\0" * (S.LOGO_MAX + 1))})
    raise SystemExit("zu groß nicht abgelehnt")
except ValueError:
    pass
try:
    S.logo_setzen({"daten": "nichts"})
    raise SystemExit("ohne Daten nicht abgelehnt")
except ValueError:
    pass
assert S.logo_datei()[0].name == "logo.svg", "Fehlversuch lässt das bisherige Logo stehen"
assert S.logo_setzen({"loeschen": True}) == {"ok": True, "logo": False}
assert S.logo_datei() == (None, None) and list(Path(ORDNER).iterdir()) == []
print("ok")
