"""Vorab-Review erhält den lokalen Diff und zählt nur einen vollständigen Abschluss."""
import os
import subprocess
import sys
from pathlib import Path

skript = Path(sys.argv[1]) / "bin" / "vorab-review.py"
arbeit = Path.home() / "arbeit"
arbeit.mkdir()


def git(*args):
    subprocess.run(["git", "-C", str(arbeit), *args], check=True, stdout=subprocess.DEVNULL)


git("init", "-q")
git("config", "user.name", "Test")
git("config", "user.email", "test@example.invalid")
datei = arbeit / "produkt.txt"
datei.write_text("Basis\n")
git("add", ".")
git("commit", "-qm", "Basis")
git("update-ref", "refs/remotes/origin/main", "HEAD")
datei.write_text("Basis\nCommit\n")
git("commit", "-qam", "Umsetzung")
neu = arbeit / "neu.txt"
neu.write_text("Gestaged\n")
git("add", "neu.txt")
datei.write_text("Basis\nCommit\nArbeitsstand\n")
regeln = arbeit / ".agent-rules"
(regeln / "flow").mkdir(parents=True)
(regeln / "checklists").mkdir()
(regeln / "flow" / "04-review-agent.md").write_text("Maßstab aus dem Regelwerk")
(regeln / "checklists" / "review-test.md").write_text("Checkliste aus dem Regelwerk")

codex = Path.home() / "codex"
codex.write_text(
    '#!/usr/bin/env python3\n'
    'import os, sys\n'
    'assert sys.argv[1:] == ["exec", "--skip-git-repo-check", "-s", "read-only", "-m", "testmodell", "-"]\n'
    'prompt = sys.stdin.read()\n'
    'assert all(text in prompt for text in ["AB#123", "+Commit", "+Arbeitsstand", "+Gestaged"])\n'
    'assert "Checkliste aus dem Regelwerk" in prompt\n'
    'if os.environ.get("NACH") == "1":\n'
    '    assert "Nachprüfung" in prompt and "Befund alt" in prompt and "+Commit" in prompt.split("Seit dem Vordurchgang")[1]\n'
    'else:\n'
    '    assert "Nachprüfung" not in prompt\n'
    'print(os.environ["VORAB_TEST_AUSGABE"])\n'
    'sys.exit(int(os.environ["VORAB_TEST_CODE"]))\n'
)
codex.chmod(0o755)
env = dict(os.environ, PATH=f"{codex.parent}:{os.environ['PATH']}")


def pruefen(ausgabe, code="0"):
    return subprocess.run(
        [sys.executable, str(skript), "testmodell", "123"], cwd=arbeit,
        env=dict(env, VORAB_TEST_AUSGABE=ausgabe, VORAB_TEST_CODE=code), capture_output=True, text=True,
    )


abschluss = "VORAB: 0 BLOCKER, 0 MAJOR"
lauf = pruefen(abschluss)
assert lauf.returncode == 0 and lauf.stdout.strip() == abschluss, lauf
# Rundenregel: ab Durchgang 2 nur Nachprüfung (Befunde der Vorrunde + seither geänderte Zeilen)
vorrunde = Path.home() / "vorrunde.md"
vorrunde.write_text("BLOCKER Befund alt")
basis = subprocess.run(["git", "-C", str(arbeit), "rev-parse", "HEAD~1"], capture_output=True, text=True).stdout.strip()
lauf = subprocess.run([sys.executable, str(skript), "testmodell", "123"], cwd=arbeit, capture_output=True, text=True,
                      env=dict(env, VORAB_TEST_AUSGABE=abschluss, VORAB_TEST_CODE="0", NACH="1",
                               VORAB_VORRUNDE=str(vorrunde), VORAB_SEIT=basis))
assert lauf.returncode == 0, lauf
for lauf in (pruefen("Diff nicht lesbar"), pruefen(abschluss, "1")):
    assert lauf.returncode == 1 and not lauf.stdout and "Vorab-Review ausstehend" in lauf.stderr, lauf
git("update-ref", "-d", "refs/remotes/origin/main")
lauf = pruefen(abschluss)
assert lauf.returncode == 1 and not lauf.stdout and "Vorab-Review ausstehend" in lauf.stderr, lauf
