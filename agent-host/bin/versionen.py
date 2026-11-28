#!/usr/bin/env python3
"""Versionen der agentic-dev-machine (SemVer-Tags vX.Y.Z, Vorabversionen vX.Y.Z-rc.N).

  versionen.py neueste <stabil|vorab>   Tags auf stdin → neueste Version des Kanals (leer, wenn keine)
  versionen.py neuer <a> <b>            Exit 0, wenn a neuer ist als b
  versionen.py auszug <vX.Y.Z>          CHANGELOG.md auf stdin → Abschnitt der Version (HTML-escaped, gekürzt)
  versionen.py naechste <vX.Y.Z> <major|minor|patch>   → nächste Version
"""
import html
import re
import sys

MUSTER = re.compile(r"^v(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?$")


def schluessel(tag):
    m = MUSTER.match(tag.strip())
    if not m:
        return None
    major, minor, patch, vor = int(m[1]), int(m[2]), int(m[3]), m[4]
    # SemVer: Vorabversion < Endversion; Vorab-Bestandteile numerisch vor alphanumerisch vergleichen
    vor_teile = tuple((0, int(t), "") if t.isdigit() else (1, 0, t) for t in vor.split(".")) if vor else ()
    return (major, minor, patch, 0 if vor else 1, vor_teile)


def neueste(tags, kanal):
    gueltig = [t.strip() for t in tags if schluessel(t)]
    if kanal != "vorab":
        gueltig = [t for t in gueltig if "-" not in t]
    return max(gueltig, key=schluessel) if gueltig else ""


def neuer(a, b):
    ka, kb = schluessel(a), schluessel(b)
    if ka is None:
        return False
    return kb is None or ka > kb


def auszug(text, version, grenze=900):
    zeilen, drin = [], False
    for z in text.splitlines():
        if z.startswith("## "):
            if drin:
                break
            drin = version.lstrip("v") in z
            continue
        if drin and z.strip():
            zeilen.append(z.rstrip())
    t = "\n".join(zeilen)
    if len(t) > grenze:
        t = t[:grenze].rsplit("\n", 1)[0] + "\n…"
    return html.escape(t)


def naechste(version, art):
    m = MUSTER.match(version) if version else None
    major, minor, patch = (int(m[1]), int(m[2]), int(m[3])) if m else (0, 0, 0)
    if art == "major":
        return f"v{major + 1}.0.0"
    if art == "minor":
        return f"v{major}.{minor + 1}.0"
    return f"v{major}.{minor}.{patch + 1}"


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "neueste":
        print(neueste(sys.stdin.read().split(), sys.argv[2] if len(sys.argv) > 2 else "stabil"))
    elif cmd == "neuer":
        sys.exit(0 if neuer(sys.argv[2], sys.argv[3]) else 1)
    elif cmd == "auszug":
        print(auszug(sys.stdin.read(), sys.argv[2]))
    elif cmd == "naechste":
        print(naechste(sys.argv[2], sys.argv[3]))
    else:
        print(__doc__)
        sys.exit(2)
