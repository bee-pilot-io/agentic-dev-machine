#!/usr/bin/env python3
"""Pull Request auf GitHub anlegen (oder den offenen PR des Branches finden) → URL auf stdout.

  github_pr.py <repo-url> <token-datei> <branch> <titel> <beschreibung> [basis=main]

Nur Standardbibliothek. Der Token liegt in einer Datei (nie in der Kommandozeile oder in URLs).
"""
import json
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path


def repo_aus_url(url):
    m = re.search(r"github\.com[:/]([^/]+)/([^/.]+?)(?:\.git)?/?$", url)
    if not m:
        raise SystemExit(f"keine GitHub-URL: {url}")
    return m[1], m[2]


def api(methode, pfad, token, daten=None):
    req = urllib.request.Request(f"https://api.github.com{pfad}", method=methode,
                                 data=json.dumps(daten).encode() if daten is not None else None,
                                 headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                                          "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "agentic-dev-machine"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read() or b"null")


def main():
    url, token_datei, branch, titel, text = sys.argv[1:6]
    basis = sys.argv[6] if len(sys.argv) > 6 else "main"
    owner, repo = repo_aus_url(url)
    token = Path(token_datei).expanduser().read_text().strip()
    offen = api("GET", f"/repos/{owner}/{repo}/pulls?state=open&head={owner}:{branch}", token)
    if offen:
        print(offen[0]["html_url"])
        return
    try:
        pr = api("POST", f"/repos/{owner}/{repo}/pulls", token,
                 {"title": titel, "head": branch, "base": basis, "body": text, "maintainer_can_modify": True})
    except urllib.error.HTTPError as e:
        raise SystemExit(f"GitHub {e.code}: {e.read().decode(errors='replace')[:300]}")
    print(pr["html_url"])


if __name__ == "__main__":
    main()
