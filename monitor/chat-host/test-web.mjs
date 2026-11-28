// Test des Web-Zugangs (web.mjs): Anmeldung je Benutzer, Admin-Sperren, Rechte-Kopf an den Monitor.
// Der Monitor ist eine Attrappe, die den empfangenen Kopf X-AAO-Benutzer zurückgibt.  Aufruf: node test-web.mjs
import http from 'node:http';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import crypto from 'node:crypto';

const daten = fs.mkdtempSync(path.join(os.tmpdir(), 'web-test-'));
const attrappe = http.createServer((req, res) => {
  res.writeHead(200, { 'Content-Type': 'application/json' });
  res.end(JSON.stringify({ kopf: req.headers['x-aao-benutzer'] || null }));
});
await new Promise(r => attrappe.listen(0, '127.0.0.1', r));
process.env.MONITOR_PORT = String(attrappe.address().port);
const { starteWeb, webToken } = await import('./web.mjs');

let fehler = 0;
const pruefe = (ok, text) => { console.log((ok ? '✓ ' : '✗ ') + text); if (!ok) fehler++; };

const adminToken = webToken(daten);
const annaToken = crypto.randomBytes(24).toString('base64url');
const sha = t => crypto.createHash('sha256').update(t).digest('hex');
const schreibe = liste => fs.writeFileSync(path.join(daten, 'benutzer.json'), JSON.stringify({ benutzer: liste }));
schreibe([{ id: 'b_1', name: 'Anna', token_sha256: sha(annaToken), admin: false, bereiche: ['flow'], einstellungen: false, projekte: ['blog'] }]);

const srv = starteWeb({ port: 0, datenDir: daten, socket: path.join(daten, 'gibts-nicht.sock') });
await new Promise(r => srv.listening ? r() : srv.once('listening', r));
const port = srv.address().port;

function anfrage(methode, pfad, { cookie, body, kopf = {} } = {}) {
  return new Promise((ok, nein) => {
    const h = { ...kopf };
    if (cookie) h.Cookie = `cm_zugang=${encodeURIComponent(cookie)}`;
    if (body) { h['Content-Type'] = 'application/x-www-form-urlencoded'; h['Content-Length'] = Buffer.byteLength(body); }
    const q = http.request({ host: '127.0.0.1', port, path: pfad, method: methode, headers: h }, r => {
      let d = ''; r.on('data', c => d += c); r.on('end', () => ok({ status: r.statusCode, headers: r.headers, text: d }));
    });
    q.on('error', nein); if (body) q.write(body); q.end();
  });
}

let r = await anfrage('GET', '/api/flow');
pruefe(r.status === 401, 'ohne Anmeldung: 401');
r = await anfrage('POST', '/web/anmelden', { body: 'token=falsch' });
pruefe(r.status === 401, 'falsches Token abgelehnt');
r = await anfrage('POST', '/web/anmelden', { body: 'token=' + encodeURIComponent(annaToken) });
pruefe(r.status === 303 && String(r.headers['set-cookie']).includes('cm_zugang='), 'Anna meldet sich mit eigenem Token an');

r = await anfrage('GET', '/api/flow', { cookie: annaToken, kopf: { 'X-AAO-Benutzer': encodeURIComponent('{"name":"x","admin":true}') } });
const kopf = JSON.parse(decodeURIComponent(JSON.parse(r.text).kopf || 'null'));
pruefe(kopf && kopf.name === 'Anna' && kopf.admin === false && kopf.projekte.join() === 'blog', 'gefälschter Rechte-Kopf ersetzt, Annas Rechte gehen an den Monitor');

r = await anfrage('GET', '/chat/verlauf', { cookie: annaToken });
pruefe(r.status === 403, 'Chat für Nicht-Admin gesperrt');
r = await anfrage('GET', '/web/datei?pfad=/etc/hostname', { cookie: annaToken });
pruefe(r.status === 403, 'Dateiansicht für Nicht-Admin gesperrt');
r = await anfrage('GET', '/?chat=abc', { cookie: annaToken });
pruefe(r.status === 303, 'Chat-Seite leitet Nicht-Admin auf die Übersicht');
r = await anfrage('GET', '/chat', { cookie: annaToken });
pruefe(r.status === 303, 'Chat-Rahmen leitet Nicht-Admin um');

r = await anfrage('GET', '/api/flow', { cookie: adminToken });
pruefe(JSON.parse(decodeURIComponent(JSON.parse(r.text).kopf)).admin === true, 'Admin-Token: Admin-Rechte');
r = await anfrage('GET', '/web/datei?pfad=' + encodeURIComponent(path.join(daten, 'web-token')), { cookie: adminToken });
pruefe(r.status === 200 && JSON.parse(r.text).ok, 'Admin darf die Dateiansicht');

await new Promise(r => setTimeout(r, 20));
schreibe([]);                                           // Anna gelöscht → sofort draußen
r = await anfrage('GET', '/api/flow', { cookie: annaToken });
pruefe(r.status === 401, 'gelöschter Benutzer ist sofort abgemeldet');

srv.close(); attrappe.close();
fs.rmSync(daten, { recursive: true, force: true });
console.log(fehler ? `${fehler} Fehler` : 'Web-Zugang: alles ok');
process.exit(fehler ? 1 : 0);
