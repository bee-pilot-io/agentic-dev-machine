#!/usr/bin/env python3
"""Tests der Einstellungen im Dashboard (einstellungen_api + Routen in server.py).

Ohne Netz, ohne sudo, mit eigenem HOME: python3 monitor/tests/test_einstellungen.py
"""
import http.client
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

HIER = Path(__file__).resolve().parent
MONITOR = HIER.parent
VORLAGE = MONITOR.parent / "agent-host" / "vorlagen" / "host.yaml"

TMP = Path(tempfile.mkdtemp(prefix="einst-test-"))
ADMIN = TMP / "admin"
AGENT = TMP / "agent"
BIN = TMP / "bin"
RECHNER = ADMIN / ".config" / "agent-host" / "rechner"
for d in (ADMIN, AGENT / "agent-host" / "state", BIN, RECHNER / "projekte", RECHNER / "regeln"):
    d.mkdir(parents=True, exist_ok=True)
os.environ.update(HOME=str(ADMIN), EINSTELLUNGEN_TEST="1", EINSTELLUNGEN_AGENT_HOME=str(AGENT),
                  EINSTELLUNGEN_BIN=str(BIN), EINSTELLUNGEN_VORLAGE=str(VORLAGE),
                  AGENT_HOST_UPDATER_ENV=str(ADMIN / ".config" / "agent-host" / "updater.env"),
                  FLOW_HOME=str(AGENT), GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1")
(ADMIN / ".config" / "agent-host" / "updater.env").write_text(
    f"AGENT_HOST_RECHNER=testrechner\nAGENT_USER=agent\nKANAL=stabil\nRECHNER_DIR={RECHNER}\n")
sys.path.insert(0, str(MONITOR))
import einstellungen_api as E  # noqa: E402

GEHEIM = "1234567:gut-AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"


def git(*a):
    return subprocess.run(["git", "-C", str(RECHNER), *a], capture_output=True, text=True, check=True).stdout


def grundzustand():
    if (RECHNER / ".git").exists():
        shutil.rmtree(RECHNER / ".git")
    for p in RECHNER.rglob("*"):
        if p.is_file():
            p.unlink()
    host = VORLAGE.read_text().replace("NAME", "testrechner").replace("ORG", "testorg").replace("CHAT_ID", "4711")
    (RECHNER / "host.yaml").write_text(host)
    (RECHNER / "projekte" / "shop.yaml").write_text(
        "# Rechner-Konfiguration\nproject: shop\nrepo: shop\nci: scripts/ci.sh\nmode: observe  # erst beobachten\n")
    (RECHNER / "regeln" / "10-lokal.md").write_text("# Lokal\n\nNur hier.\n")
    git("init", "-q")
    git("-c", "user.name=t", "-c", "user.email=t@t", "add", "-A")
    git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "Start")
    E.AUSGELOEST.clear()


class YamlZeilenweise(unittest.TestCase):
    def setUp(self):
        self.text = VORLAGE.read_text()

    def test_kommentare_bleiben_und_nur_der_wert_aendert_sich(self):
        import yaml
        neu = E.yaml_aendern(self.text, {"slots.claude": 3, "max_opus_nacharbeit": 2, "codex_umsetzung.typen": ["docs", "feature"]})
        d = yaml.safe_load(neu)
        self.assertEqual(d["slots"]["claude"], 3)
        self.assertEqual(d["max_opus_nacharbeit"], 2)
        self.assertEqual(d["codex_umsetzung"]["typen"], ["docs", "feature"])
        self.assertIn("max_opus_nacharbeit: 2     # eskalierte Items", neu)      # Zeilenkommentar erhalten
        self.assertIn("# Modellwahl über beide Anbieter", neu)
        self.assertIn("# api_fallback:", neu)
        alt = yaml.safe_load(self.text)
        alt["slots"]["claude"] = 3
        alt["max_opus_nacharbeit"] = 2
        alt["codex_umsetzung"]["typen"] = ["docs", "feature"]
        self.assertEqual(d, alt)
        self.assertEqual(len(neu.splitlines()), len(self.text.splitlines()))

    def test_blockliste_und_neue_schluessel(self):
        import yaml
        neu = E.yaml_aendern(self.text, {"usage_warn_percent": [70, 90], "codex_ersatz.aktiv": False,
                                         "telegram.chat_ids": [1, -100200], "kennzeichnung": "🤖 Agent: 'x' # y"})
        d = yaml.safe_load(neu)
        self.assertEqual(d["usage_warn_percent"], [70, 90])
        self.assertEqual(d["codex_ersatz"], {"aktiv": False})
        self.assertEqual(d["telegram"]["chat_ids"], [1, -100200])
        self.assertEqual(d["telegram"]["token_datei"], "~/.config/telegram/_host.token")
        self.assertEqual(d["kennzeichnung"], "🤖 Agent: 'x' # y")
        self.assertNotIn("- 80", neu)

    def test_flow_mapping_faellt_auf_block_zurueck(self):
        import yaml
        neu = E.yaml_aendern("a: 1  # eins\nslots: {claude: 1, codex: 1}\nz: 2\n", {"slots.claude": 4})
        self.assertEqual(yaml.safe_load(neu), {"a": 1, "slots": {"claude": 4, "codex": 1}, "z": 2})
        self.assertIn("# eins", neu)

    def test_validierung(self):
        f = E.FELD
        self.assertEqual(E.pruefe_wert(f["slots.claude"], "3"), 3)
        for pfad, wert in (("slots.claude", 99), ("slots.claude", "x"), ("kanal", "beta"), ("codex_umsetzung.review", "gpt/high"),
                           ("codex_umsetzung.typen", ["docs", "rm -rf"]), ("notify_job_start", "ja"),
                           ("kennzeichnung", "a\nb"), ("usage_warn_percent", "80, 300"), ("sprache", "fr"), ("sprache", "EN")):
            with self.assertRaises(ValueError, msg=pfad):
                E.pruefe_wert(f[pfad], wert)
        self.assertEqual(E.pruefe_wert(f["usage_warn_percent"], "80, 95"), [80, 95])
        self.assertEqual(E.pruefe_wert(f["sprache"], "es"), "es")


class SpeichernCommitRevert(unittest.TestCase):
    def setUp(self):
        grundzustand()

    def test_speichern_commit_und_rueckgaengig(self):
        import yaml
        r = E.speichern({"aenderungen": {"slots.claude": 4, "notify_job_start": False}})
        self.assertTrue(r["ok"] and r["commit"])
        self.assertEqual(len(E.AUSGELOEST), 1)
        d = yaml.safe_load((RECHNER / "host.yaml").read_text())
        self.assertEqual((d["slots"]["claude"], d["notify_job_start"]), (4, False))
        v = E.verlauf()["commits"]
        self.assertIn("2 Werte geändert", v[0]["betreff"])
        self.assertEqual(v[0]["dateien"], ["host.yaml"])
        self.assertEqual(git("status", "--porcelain"), "")
        # unverändert → kein Commit
        self.assertIsNone(E.speichern({"aenderungen": {"slots.claude": 4}})["commit"])
        # rückgängig
        r = E.rueckgaengig({"sha": v[0]["sha"]})
        self.assertTrue(r["ok"])
        d = yaml.safe_load((RECHNER / "host.yaml").read_text())
        self.assertEqual((d["slots"]["claude"], d["notify_job_start"]), (2, True))
        self.assertTrue(E.verlauf()["commits"][0]["betreff"].startswith("Revert"))
        with self.assertRaises(ValueError):
            E.rueckgaengig({"sha": "HEAD~1"})
        with self.assertRaises(ValueError):
            E.rueckgaengig({"sha": "0" * 40})

    def test_ungueltiges_wird_nicht_gespeichert(self):
        vorher = (RECHNER / "host.yaml").read_text()
        for aend in ({"slots.claude": 99}, {"rechner": "anders"}, {"../x": 1}, {"tracker": "linear"}):
            with self.assertRaises(ValueError):
                E.speichern({"aenderungen": aend})
        self.assertEqual((RECHNER / "host.yaml").read_text(), vorher)
        self.assertEqual(len(E.verlauf()["commits"]), 1)

    def test_kanal_zieht_updater_env_mit(self):
        E.speichern({"aenderungen": {"kanal": "vorab"}})
        self.assertIn("KANAL=vorab", (ADMIN / ".config/agent-host/updater.env").read_text())
        self.assertIn("kanal: vorab", (RECHNER / "host.yaml").read_text())
        E.rueckgaengig({"sha": E.verlauf()["commits"][0]["sha"]})
        self.assertIn("KANAL=stabil", (ADMIN / ".config/agent-host/updater.env").read_text())

    def test_sprache_speichern(self):
        """sprache landet in host.yaml (Kommentar bleibt), wird committet und stößt das Update an."""
        r = E.speichern({"aenderungen": {"sprache": "en"}})
        self.assertTrue(r["ok"] and r["commit"])
        self.assertEqual(r["geaendert"], ["sprache"])
        self.assertEqual(len(E.AUSGELOEST), 1)
        t = (RECHNER / "host.yaml").read_text()
        self.assertRegex(t, r"(?m)^sprache: en +# de \| en \| es")
        self.assertIn("sprache: de → en", E.verlauf()["commits"][0]["betreff"])
        self.assertEqual(git("status", "--porcelain"), "")

    def test_projekt_modus_und_ci(self):
        r = E.projekt_aendern({"projekt": "shop", "mode": "live"})
        self.assertTrue(r["commit"])
        t = (RECHNER / "projekte" / "shop.yaml").read_text()
        self.assertIn("mode: live  # erst beobachten", t)
        E.projekt_aendern({"projekt": "shop", "ci": "bin/pruefen.sh"})
        self.assertIn("ci: bin/pruefen.sh", (RECHNER / "projekte" / "shop.yaml").read_text())
        for d in ({"projekt": "../host", "mode": "live"}, {"projekt": "gibtsnicht", "mode": "live"},
                  {"projekt": "shop", "mode": "an"}, {"projekt": "shop", "ci": "/etc/passwd"}, {"projekt": "shop", "ci": "../x.sh"}):
            with self.assertRaises(ValueError, msg=str(d)):
                E.projekt_aendern(d)

    def test_uebersicht(self):
        d = E.uebersicht()
        self.assertTrue(d["ok"])
        self.assertEqual((d["rechner"], d["tracker"]), ("testrechner", "ado"))
        f = {x["pfad"]: x for x in d["felder"]}
        self.assertEqual((f["slots.claude"]["wert"], f["slots.claude"]["standard"]), (2, 2))
        self.assertIsNone(f["codex_ersatz.aktiv"]["wert"])
        self.assertTrue(f["codex_ersatz.aktiv"]["standard"])
        self.assertEqual([p["name"] for p in d["projekte"]], ["shop"])
        self.assertEqual(d["regeln"], ["10-lokal.md"])
        self.assertEqual(f["sprache"]["gruppe"], "maschine")
        self.assertEqual(f["sprache"]["optionen_text"], {"de": "Deutsch", "en": "English", "es": "Español"})
        self.assertEqual(d["sprache"], "de")                        # installierte Kopie fehlt → Standard


class Pfade(unittest.TestCase):
    def setUp(self):
        grundzustand()

    def test_kein_ausbruch(self):
        for rel in ("../host.yaml", "/etc/passwd", "a/../../x", ".git/config", "~/x", "", "x/./y", "..\\x"):
            with self.assertRaises(ValueError, msg=rel):
                E.sicherer_pfad(RECHNER, rel)
        (RECHNER / "regeln" / "boese.md").symlink_to("/etc/hostname")
        with self.assertRaises(ValueError):
            E.sicherer_pfad(RECHNER / "regeln", "boese.md")
        (RECHNER / "regeln" / "boese.md").unlink()
        self.assertEqual(E.sicherer_pfad(RECHNER, "regeln/10-lokal.md"), (RECHNER / "regeln" / "10-lokal.md").resolve())

    def test_regeln(self):
        with self.assertRaises(ValueError):
            E.regel_lesen("../host.yaml")
        for name in ("../../x.md", "/tmp/x.md", "x.sh", ".git/hooks/pre-commit", "../host.yaml"):
            with self.assertRaises(ValueError, msg=name):
                E.regel_schreiben({"name": name, "text": "x"})
        r = E.regel_schreiben({"name": "20-neu.md", "text": "# Neu\r\n"})
        self.assertTrue(r["commit"])
        self.assertEqual(E.regel_lesen("20-neu.md")["text"], "# Neu\n")
        E.regel_schreiben({"name": "20-neu.md", "loeschen": True})
        self.assertFalse((RECHNER / "regeln" / "20-neu.md").exists())
        self.assertIn("gelöscht", E.verlauf()["commits"][0]["betreff"])

    def test_auftrag_id(self):
        for aid in ("../../etc/passwd", "x", "20260101-000000-zzzz"):
            self.assertFalse(E.auftrag(aid)["ok"])


class ProjektVerbinden(unittest.TestCase):
    def setUp(self):
        grundzustand()

    def test_ado_befehl(self):
        b = E.verbinden_befehl({"projekt": "Webshop", "repo": "portal", "neu": True, "ci": "scripts/ci.sh"}, "ado")
        self.assertEqual(b[1:], ["--projekt", "Webshop", "--repo", "portal", "--neu", "--ci", "scripts/ci.sh", "--ohne-rueckfragen"])
        self.assertEqual(b[0], str(BIN / "projekt-einrichten"))
        b = E.verbinden_befehl({"projekt": "shop", "linear_team": "X", "github_repo": "a/b"}, "ado")
        self.assertEqual(b[1:], ["--projekt", "shop", "--ohne-rueckfragen"])

    def test_linear_befehl(self):
        b = E.verbinden_befehl({"projekt": "shop", "linear_team": "web", "github_repo": "https://github.com/bee/shop.git",
                                "repo": "ignoriert", "neu": True}, "linear")
        self.assertEqual(b[1:], ["--projekt", "shop", "--linear-team", "WEB", "--github-repo", "bee/shop", "--ohne-rueckfragen"])

    def test_ungueltige_eingaben(self):
        for d, t in (({"projekt": "a b"}, "ado"), ({"projekt": "-x"}, "ado"), ({"projekt": "x; rm -rf ~"}, "ado"),
                     ({"projekt": "x", "repo": "../y"}, "ado"), ({"projekt": "x", "ci": "--neu"}, "ado"),
                     ({"projekt": "x", "linear_team": "T-1", "github_repo": "a/b"}, "linear"),
                     ({"projekt": "x", "linear_team": "WEB", "github_repo": "a"}, "linear"),
                     ({"projekt": "x", "linear_team": "WEB", "github_repo": "a/../b"}, "linear")):
            with self.assertRaises(ValueError, msg=str(d)):
                E.verbinden_befehl(d, t)

    def test_laeuft_im_hintergrund_mit_protokoll(self):
        cli = BIN / "projekt-einrichten"
        cli.write_text("#!/bin/sh\necho \"argumente: $*\"\nread x && echo 'stdin offen!'\nexit 0\n")
        cli.chmod(0o755)
        r = E.verbinden({"projekt": "neu1", "ci": "ci.sh"})
        for _ in range(100):
            a = E.auftrag(r["auftrag"])
            if not a["laeuft"]:
                break
            time.sleep(0.05)
        self.assertEqual(a["rc"], 0)
        self.assertIn("argumente: --projekt neu1 --ci ci.sh --ohne-rueckfragen", a["text"])
        self.assertNotIn("stdin offen", a["text"])
        self.assertNotIn("__ENDE", a["text"])
        self.assertEqual(E.auftraege()["auftraege"][0]["id"], r["auftrag"])


class Zugaenge(unittest.TestCase):
    def setUp(self):
        grundzustand()

    def test_geheimnisse_werden_nie_zurueckgegeben(self):
        r = E.zugang_setzen({"id": "agent_tg:shop", "wert": GEHEIM})
        self.assertTrue(r["ok"])
        datei = AGENT / ".config" / "telegram" / "shop.token"
        self.assertEqual(datei.read_text().strip(), GEHEIM)
        self.assertEqual(datei.stat().st_mode & 0o777, 0o600)
        self.assertEqual(len(E.AUSGELOEST), 1)
        E.zugang_setzen({"id": "admin_github", "wert": "ghp_gut_XXXXXXXXXXXXXXXXXXXX"})
        self.assertTrue((ADMIN / ".config" / "github" / "token").exists())
        for pruefen in (False, True):
            z = E.zugaenge(pruefen=pruefen)
            text = json.dumps(z)
            self.assertNotIn(GEHEIM, text)
            self.assertNotIn("ghp_gut", text)
            zeile = {x["id"]: x for x in z["zugaenge"]}
            self.assertTrue(zeile["agent_tg:shop"]["vorhanden"])
            self.assertFalse(zeile["agent_tg:_host"]["vorhanden"])
            self.assertTrue(zeile["admin_github"]["vorhanden"])
        self.assertTrue(zeile["agent_tg:shop"]["gueltig"])
        self.assertNotIn(GEHEIM, json.dumps(E.uebersicht()))
        self.assertTrue(next(p for p in E.uebersicht()["projekte"] if p["name"] == "shop")["bot_token"])

    def test_ungueltig_wird_nicht_gespeichert(self):
        with self.assertRaises(RuntimeError):
            E.zugang_setzen({"id": "agent_linear", "wert": "lin_api_schlecht_123456"})
        self.assertFalse((AGENT / ".config" / "linear" / "api_key").exists())
        for d in ({"id": "agent_tg:../../x", "wert": GEHEIM}, {"id": "agent_tg:gibtsnicht", "wert": GEHEIM},
                  {"id": "beliebig", "wert": GEHEIM}, {"id": "agent_tg:shop", "wert": "kein token"},
                  {"id": "agent_tg:shop", "wert": "gut-aber-kein-bot-token"}):
            with self.assertRaises(ValueError, msg=d["id"]):
                E.zugang_setzen(d)

    def test_wert_nie_in_prozess_argumenten(self):
        gesehen = []
        alt = subprocess.run

        def spion(args, *a, **k):
            gesehen.append(list(args))
            return alt(args, *a, **k)
        E.subprocess.run = spion
        try:
            E.zugang_setzen({"id": "agent_tg:_host", "wert": GEHEIM})
        finally:
            E.subprocess.run = alt
        self.assertTrue(gesehen)
        self.assertFalse(any(GEHEIM in str(x) for x in gesehen))


class ServerRouten(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        grundzustand()
        import server
        from http.server import ThreadingHTTPServer
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        cls.port = cls.srv.server_address[1]
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def anfrage(self, methode, pfad, body=None, kopf=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
        c.request(methode, pfad, body=json.dumps(body).encode() if body is not None else None, headers=kopf or {})
        r = c.getresponse()
        roh = r.read()
        return r.status, (json.loads(roh or b"{}") if r.status == 200 else {})

    def test_lesen_und_schreiben(self):
        s, d = self.anfrage("GET", "/api/einstellungen")
        self.assertEqual((s, d["ok"], d["rechner"]), (200, True, "testrechner"))
        s, d = self.anfrage("POST", "/api/einstellungen/speichern", {"aenderungen": {"slots.ci": 2}},
                            {"Content-Type": "application/json"})
        self.assertTrue(d["ok"], d)

    def test_i18n(self):
        host = AGENT / "agent-host" / "host"
        host.mkdir(parents=True, exist_ok=True)
        try:
            (host / "host.yaml").write_text("rechner: x\nsprache: es   # de | en | es\n")
            _, d = self.anfrage("GET", "/api/i18n")
            self.assertEqual(d["sprache"], "es")
            self.assertEqual(d["t"]["Senden"], "Enviar")
            _, d = self.anfrage("GET", "/api/i18n?sprache=en")
            self.assertEqual((d["sprache"], d["t"]["Senden"]), ("en", "Send"))
            _, d = self.anfrage("GET", "/api/einstellungen")
            self.assertEqual(d["sprache"], "es")
            (host / "host.yaml").write_text("rechner: x\nsprache: fr\n")
            _, d = self.anfrage("GET", "/api/i18n")
            self.assertEqual(d, {"sprache": "de", "t": {}})
            import server
            self.assertEqual(server.tr("Projekt {projekt} ist pausiert", "en", projekt="shop"), "Project shop is paused")
        finally:
            (host / "host.yaml").unlink()

    def test_schutz(self):
        body = {"aenderungen": {"slots.ci": 3}}
        _, d = self.anfrage("POST", "/api/einstellungen/speichern", body, {"Content-Type": "text/plain"})
        self.assertFalse(d["ok"])
        _, d = self.anfrage("POST", "/api/einstellungen/speichern", body,
                            {"Content-Type": "application/json", "Origin": "https://boese.example"})
        self.assertFalse(d["ok"])
        _, d = self.anfrage("POST", "/api/einstellungen/speichern", body,
                            {"Content-Type": "application/json", "Host": "boese.example:8787"})
        self.assertFalse(d["ok"])
        _, d = self.anfrage("GET", "/api/einstellungen", None, {"Host": "rebind.example"})
        self.assertFalse(d["ok"])
        self.assertNotIn("slots:\n  claude: 2\n  codex: 1\n  ci: 3", (RECHNER / "host.yaml").read_text())
        s, _ = self.anfrage("GET", "/api/einstellungen/speichern")
        self.assertEqual(s, 404)                      # Schreiben nur per POST
        _, d = self.anfrage("GET", "/api/einstellungen/regel?name=../host.yaml")
        self.assertFalse(d["ok"])


if __name__ == "__main__":
    try:
        unittest.main(verbosity=1)
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
