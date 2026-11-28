#!/usr/bin/env python3
"""Tests der Rechte im Web-Zugang (rechte.py, benutzer_api.py, Routen in server.py, tunnel-einrichten.sh --org).

Ohne Netz, ohne sudo, mit eigenem HOME und Test-Zustand: python3 monitor/tests/test_rechte.py
"""
import http.client
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.parse import quote

HIER = Path(__file__).resolve().parent
MONITOR = HIER.parent

TMP = Path(tempfile.mkdtemp(prefix="rechte-test-"))
AGENT = TMP / "agent"
STATE = AGENT / "agent-host" / "state"
HOST = AGENT / "agent-host" / "host"
for d in (STATE / "chat", HOST / "projekte", AGENT / "logs" / "2026-11-28", TMP / "home"):
    d.mkdir(parents=True, exist_ok=True)
os.environ.update(FLOW_HOME=str(AGENT), HOME=str(TMP / "home"), MONITOR_BENUTZER_DATEI=str(TMP / "daten" / "benutzer.json"),
                  MONITOR_TUNNEL_KONFIG=str(TMP / "home" / ".config" / "claude-monitor"))
for p in ("blog", "webshop", "website"):
    (HOST / "projekte" / f"{p}.yaml").write_text(f"project: {p}\nrepo: {p}\n")
(STATE / "status.json").write_text(json.dumps({
    "running": [{"project": "blog", "wid": 1, "phase": "PLAN"}, {"project": "webshop", "wid": 2, "phase": "DEV"},
                {"project": {"project": "Agent-Host"}, "wid": 0, "phase": "LERNEN"}],
    "queue": ["blog AB#5 wartet", "webshop AB#6 wartet", "website AB#7 wartet"],
    "recent": [], "last_error": "webshop: Fehler beim Abruf",
    "prs": [{"projekt": "blog", "pr": 11}, {"projekt": "webshop", "pr": 12}],
    "board": {"blog": {"Planning": [{"id": 1, "titel": "A"}]}, "webshop": {"Planning": [{"id": 2, "titel": "B"}]}},
}))
(STATE / "control.json").write_text("{}")
for bot in ("_host", "blog", "webshop"):
    (STATE / "chat" / f"{bot}.jsonl").write_text(json.dumps({"text": f"Nachricht {bot}"}) + "\n")
for name in ("blog-AB1-plan-101010.log", "webshop-AB2-dev-101010.log"):
    (AGENT / "logs" / "2026-11-28" / name).write_text("")

sys.path.insert(0, str(MONITOR))
import benutzer_api  # noqa: E402
import rechte  # noqa: E402
import server  # noqa: E402

ANNA = {"name": "Anna", "admin": False, "bereiche": ["flow", "rollout"], "einstellungen": False, "projekte": ["blog"]}
BERND = {"name": "Bernd", "admin": False, "bereiche": ["flow", "telegram", "lokal"], "einstellungen": True, "projekte": None}


class Regeln(unittest.TestCase):
    def test_ohne_kopf_alles(self):
        self.assertIsNone(rechte.aus_kopf({}))
        self.assertIsNone(rechte.pruefe_get(None, "/api/sessions", {}))
        self.assertIsNone(rechte.pruefe_post(None, "/api/budget", {}))

    def test_unlesbarer_kopf_ohne_rechte(self):
        r = rechte.aus_kopf({rechte.KOPF: "%7Bkaputt"})
        self.assertFalse(r.admin)
        self.assertEqual(rechte.pruefe_get(r, "/api/flow", {}), rechte.KEIN_RECHT)

    def test_reiter(self):
        a = rechte.Rechte(ANNA)
        self.assertIsNone(rechte.pruefe_get(a, "/api/flow", {}))
        self.assertIsNone(rechte.pruefe_get(a, "/api/rollout", {}))
        self.assertIsNone(rechte.pruefe_get(a, "/api/i18n", {}))
        self.assertEqual(rechte.pruefe_get(a, "/api/telegram", {}), rechte.KEIN_RECHT)
        self.assertEqual(rechte.pruefe_get(a, "/api/lokal", {}), rechte.KEIN_RECHT)
        self.assertEqual(rechte.pruefe_get(a, "/api/einstellungen", {}), rechte.KEIN_RECHT)
        b = rechte.Rechte(BERND)
        self.assertIsNone(rechte.pruefe_get(b, "/api/einstellungen", {}))
        self.assertEqual(rechte.pruefe_get(b, "/api/einstellungen/benutzer", {}), rechte.NUR_ADMIN)
        self.assertEqual(rechte.pruefe_post(b, "/api/einstellungen/tunnel", {}), rechte.NUR_ADMIN)

    def test_chat_und_maschine_nur_admin(self):
        for r in (rechte.Rechte(ANNA), rechte.Rechte(BERND)):
            self.assertEqual(rechte.pruefe_get(r, "/api/sessions", {}), rechte.NUR_ADMIN)
            self.assertEqual(rechte.pruefe_get(r, "/api/stream", {"session": ["x"]}), rechte.NUR_ADMIN)
            self.assertEqual(rechte.pruefe_get(r, "/api/unbekannt", {}), rechte.NUR_ADMIN)
            self.assertEqual(rechte.pruefe_post(r, "/api/budget", {"usd": 5}), rechte.NUR_ADMIN)
            self.assertEqual(rechte.pruefe_post(r, "/api/extra", {}), rechte.NUR_ADMIN)
            self.assertEqual(rechte.pruefe_post(r, "/api/layout", {"reihenfolge": []}), rechte.NUR_ADMIN)
            self.assertEqual(rechte.pruefe_post(r, "/api/steuerung", {"aktion": "stopp"}),
                             "den ganzen Dispatcher steuern nur Admins")
        admin = rechte.Rechte({"name": "X", "admin": True, "projekte": ["blog"]})
        self.assertIsNone(rechte.pruefe_get(admin, "/api/sessions", {}))
        self.assertIsNone(admin.erlaubt)          # Admin sieht immer alle Projekte

    def test_projekte(self):
        a = rechte.Rechte(ANNA)
        self.assertIsNone(rechte.pruefe_post(a, "/api/steuerung", {"aktion": "pause", "projekt": "blog"}))
        self.assertEqual(rechte.pruefe_post(a, "/api/steuerung", {"aktion": "pause", "projekt": "webshop"}), rechte.KEIN_PROJEKT)
        self.assertEqual(rechte.pruefe_post(a, "/api/entscheidung", {"typ": "frage", "projekt": "webshop"}), rechte.KEIN_PROJEKT)
        self.assertEqual(rechte.pruefe_post(a, "/api/entscheidung", {"typ": "budget"}), rechte.NUR_ADMIN)
        self.assertFalse(a.projekt_ok("Agent-Host"))
        self.assertTrue(rechte.Rechte(BERND).projekt_ok("webshop"))
        self.assertFalse(rechte.Rechte({**BERND, "projekte": ["*"]}).projekt_ok("Agent-Host"))   # Maschine: nur Admins
        self.assertTrue(rechte.Rechte({**BERND, "projekte": ["*"]}).projekt_ok("website"))

    def test_rollout_befehle(self):
        a = rechte.Rechte(ANNA)
        ok = lambda d: rechte.pruefe_post(a, "/api/rollout", d)
        self.assertIsNone(ok({"befehl": "stage-setzen", "args": ["blog", "prod"]}))
        self.assertEqual(ok({"befehl": "stage-setzen", "args": ["webshop", "prod"]}), rechte.KEIN_PROJEKT)
        self.assertIsNone(ok({"befehl": "auftrag", "args": ["ausrollen"], "optionen": {"projekt": "blog"}}))
        self.assertEqual(ok({"befehl": "auftrag", "args": ["pruefen"], "optionen": {"zugang": "gcp"}}), rechte.KEIN_PROJEKT)
        self.assertIsNone(ok({"befehl": "hosting-auftrag", "args": ["deploy", "blog"]}))
        self.assertEqual(ok({"befehl": "hosting-auftrag", "args": ["deploy", "webshop"]}), rechte.KEIN_PROJEKT)
        self.assertEqual(ok({"befehl": "geheimnis-setzen"}), rechte.NUR_ADMIN)
        self.assertEqual(ok({"befehl": "werkzeuge-laden"}), rechte.NUR_ADMIN)
        self.assertEqual(ok({"befehl": "lokal-start", "args": ["blog"]}), rechte.KEIN_RECHT)   # Lokal ist eigener Reiter

    def test_filter(self):
        a = rechte.Rechte(ANNA)
        d = rechte.rollout(a, {"ok": True, "projekte": {"blog": {}, "webshop": {}}, "hosting": {"webshop": {}},
                               "auftraege": [{"id": "1", "projekt": "blog"}, {"id": "2", "projekt": "webshop"}, {"id": "3", "zugang": "gcp"}],
                               "verlauf": [{"projekt": "webshop"}], "host_projekte": ["blog", "webshop"], "geheimnisse": {"x": 1}})
        self.assertEqual(list(d["projekte"]), ["blog"])
        self.assertEqual(d["hosting"], {})
        self.assertEqual([x["id"] for x in d["auftraege"]], ["1"])
        self.assertEqual(d["verlauf"], [])
        self.assertEqual(d["host_projekte"], ["blog"])
        self.assertEqual(rechte.lokal(a, {"lokal": {"blog": 1, "webshop": 2}}), {"lokal": {"blog": 1}})
        self.assertEqual(rechte.entscheidungen(a, [{"projekt": "blog"}, {"projekt": "webshop"}, {"projekt": None}]),
                         [{"projekt": "blog"}])
        self.assertEqual(rechte.entscheidungen(rechte.Rechte(BERND), [{"projekt": "webshop"}, {"typ": "budget", "projekt": None}]),
                         [{"projekt": "webshop"}])
        self.assertEqual(rechte.telegram_bots(a, ["_host", "blog", "webshop"]), ["blog"])
        self.assertEqual(rechte.telegram_bots(rechte.Rechte(BERND), ["_host", "blog"]), ["blog"])
        self.assertEqual(rechte.telegram_bots(None, ["_host", "blog"]), ["_host", "blog"])


class Benutzer(unittest.TestCase):
    def setUp(self):
        benutzer_api.datei().unlink(missing_ok=True)

    def test_anlegen_aendern_token_loeschen(self):
        r = benutzer_api.aendern({"aktion": "anlegen", "name": "Anna", "bereiche": ["flow"], "projekte": ["blog"]})
        token, b = r["token"], r["benutzer"]
        self.assertGreaterEqual(len(token), 32)
        roh = benutzer_api.datei().read_text()
        self.assertNotIn(token, roh)                                   # nur der Hash liegt auf der Platte
        self.assertNotIn("token_sha256", json.dumps(benutzer_api.uebersicht([])))
        self.assertEqual(stat.S_IMODE(benutzer_api.datei().stat().st_mode), 0o600)
        with self.assertRaises(ValueError):
            benutzer_api.aendern({"aktion": "anlegen", "name": "anna"})      # Name doppelt
        benutzer_api.aendern({"aktion": "aendern", "id": b["id"], "projekte": ["*", "webshop"], "einstellungen": True})
        neu = benutzer_api.uebersicht([])["benutzer"][0]
        self.assertEqual((neu["projekte"], neu["einstellungen"], neu["bereiche"]), (["*"], True, ["flow"]))
        alt_hash = json.loads(benutzer_api.datei().read_text())["benutzer"][0]["token_sha256"]
        t2 = benutzer_api.aendern({"aktion": "token", "id": b["id"]})["token"]
        self.assertNotEqual(t2, token)
        self.assertNotEqual(json.loads(benutzer_api.datei().read_text())["benutzer"][0]["token_sha256"], alt_hash)
        benutzer_api.aendern({"aktion": "loeschen", "id": b["id"]})
        self.assertEqual(benutzer_api.uebersicht([])["benutzer"], [])

    def test_ungueltig(self):
        for d in ({"aktion": "anlegen", "name": ""}, {"aktion": "anlegen", "name": "<script>"},
                  {"aktion": "anlegen", "name": "X", "bereiche": ["chat"]},
                  {"aktion": "anlegen", "name": "X", "projekte": ["../x"]},
                  {"aktion": "aendern", "id": "gibtsnicht"}, {"aktion": "quatsch"}):
            with self.assertRaises(ValueError, msg=d):
                benutzer_api.aendern(d)
        with self.assertRaises(ValueError):
            benutzer_api.tunnel_setzen({"org": "boese; rm -rf /"})


class Tunnel(unittest.TestCase):
    """tunnel-einrichten.sh --nur-zugang mit einer devtunnel-Attrappe (protokolliert nur die Aufrufe)."""
    def setUp(self):
        self.home = TMP / "tunnelhome"
        shutil.rmtree(self.home, ignore_errors=True)
        (self.home / ".local" / "bin").mkdir(parents=True)
        (self.home / ".config" / "claude-monitor").mkdir(parents=True)
        (self.home / ".config" / "claude-monitor" / "tunnel-id").write_text("test-tunnel.euw\n")
        self.log = self.home / "aufrufe.log"
        dt = self.home / ".local" / "bin" / "devtunnel"
        dt.write_text(f'#!/bin/sh\necho "$*" >> {self.log}\n')
        dt.chmod(0o755)

    def lauf(self, *args):
        return subprocess.run(["bash", str(MONITOR / "tunnel-einrichten.sh"), *args], capture_output=True, text=True,
                              env={**os.environ, "HOME": str(self.home)})

    def test_org_setzen_und_entfernen(self):
        r = self.lauf("--nur-zugang", "--org", "bee-pilot-io")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.log.read_text().splitlines(),
                         ["access reset test-tunnel.euw", "access create test-tunnel.euw --org bee-pilot-io"])
        self.assertEqual((self.home / ".config/claude-monitor/tunnel-org").read_text().strip(), "bee-pilot-io")
        self.log.unlink()
        self.assertEqual(self.lauf("--nur-zugang").returncode, 0)             # Organisation bleibt gemerkt
        self.assertIn("--org bee-pilot-io", self.log.read_text())
        self.log.unlink()
        self.assertEqual(self.lauf("--nur-zugang", "--org", "").returncode, 0)
        self.assertEqual(self.log.read_text().splitlines(), ["access reset test-tunnel.euw"])
        self.assertFalse((self.home / ".config/claude-monitor/tunnel-org").exists())

    def test_ungueltige_org(self):
        r = self.lauf("--nur-zugang", "--org", "a b")
        self.assertEqual(r.returncode, 2)
        self.assertFalse(self.log.exists())


class Server(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from http.server import ThreadingHTTPServer
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def anfrage(self, methode, pfad, rechte_=None, body=None):
        c = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=20)
        h = {"Content-Type": "application/json"}
        if rechte_ is not None:
            h[rechte.KOPF] = quote(json.dumps(rechte_))
        c.request(methode, pfad, json.dumps(body) if body is not None else None, h)
        r = c.getresponse()
        roh = r.read()
        try:
            return r.status, json.loads(roh)
        except ValueError:
            return r.status, roh

    def test_rechte_abfragen(self):
        _, d = self.anfrage("GET", "/api/rechte")
        self.assertTrue(d["admin"])
        _, d = self.anfrage("GET", "/api/rechte", ANNA)
        self.assertEqual((d["name"], d["admin"], d["bereiche"], d["projekte"]), ("Anna", False, ["flow", "rollout"], ["blog"]))

    def test_flow_gefiltert(self):
        _, alle = self.anfrage("GET", "/api/flow")
        self.assertEqual(len(alle["running"]), 3)
        _, d = self.anfrage("GET", "/api/flow", ANNA)
        self.assertEqual([p["name"] for p in d["projekte"]], ["blog"])
        self.assertEqual([r["project"] for r in d["running"]], ["blog"])
        self.assertEqual(d["queue"], ["blog AB#5 wartet"])
        self.assertIsNone(d["last_error"])
        self.assertEqual([p["pr"] for p in d["dash"]["prs"]], [11])
        self.assertEqual(list(d["dash"]["board"]), ["blog"])
        self.assertEqual(list(d["dash"]["ado"]["projekte"]), ["blog"])
        self.assertTrue(all(l["project"] == "blog" for l in d["logs"]))
        _, d = self.anfrage("GET", "/api/flow?projekt=webshop", ANNA)       # fremdes Projekt: ignoriert
        self.assertEqual([r["project"] for r in d["running"]], ["blog"])
        _, d = self.anfrage("GET", "/api/flow", BERND)                     # alle Projekte, aber ohne Agent-Host
        self.assertEqual(sorted(r["project"] for r in d["running"]), ["blog", "webshop"])

    def test_verweigert(self):
        for pfad in ("/api/sessions", "/api/telegram", "/api/einstellungen", "/api/stream?session=x",
                     "/api/stream?log=2026-11-28/webshop-AB2-dev-101010.log"):
            s, d = self.anfrage("GET", pfad, ANNA)
            self.assertEqual(s, 403, pfad)
            self.assertTrue(d["verweigert"])
        for pfad, body in (("/api/budget", {"usd": 1}), ("/api/steuerung", {"aktion": "stopp"}),
                           ("/api/einstellungen/benutzer", {"aktion": "anlegen", "name": "Mallory", "admin": True})):
            s, _ = self.anfrage("POST", pfad, BERND, body)
            self.assertEqual(s, 403, pfad)
        self.assertNotIn("Mallory", benutzer_api.datei().read_text() if benutzer_api.datei().exists() else "")

    def test_telegram_nur_eigene_bots(self):
        _, d = self.anfrage("GET", "/api/telegram?bot=_host", BERND)
        self.assertNotIn("_host", d["bots"])
        self.assertNotEqual(d.get("bot"), "_host")
        s, _ = self.anfrage("POST", "/api/telegram/senden", {**BERND, "projekte": ["blog"]}, {"bot": "webshop", "text": "x"})
        self.assertEqual(s, 403)

    def test_benutzer_nur_admin(self):
        s, d = self.anfrage("GET", "/api/einstellungen/benutzer")
        self.assertEqual(s, 200)
        self.assertEqual(d["projekte"], ["blog", "webshop", "website"])
        s, _ = self.anfrage("GET", "/api/einstellungen/benutzer", BERND)
        self.assertEqual(s, 403)
        s, d = self.anfrage("GET", "/api/einstellungen/benutzer", {"name": "Chefin", "admin": True})
        self.assertEqual(s, 200)


if __name__ == "__main__":
    try:
        unittest.main(verbosity=1)
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
