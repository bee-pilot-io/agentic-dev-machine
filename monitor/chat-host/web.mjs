// Web-Zugang zur Autonomic Agent Overview (früher „Claude Monitor“, ohne VS Code): liefert Monitor und Chat als eine Webseite aus.
//
// * Lauscht nur auf 127.0.0.1 (Standard 8790). Von außen erreichbar nur über den privaten Dev Tunnel
//   (Anmeldung mit dem Konto des Besitzers oder als Mitglied der freigegebenen GitHub-Organisation). Zusätzlich
//   verlangt jede Anfrage ein Zugangs-Token (Cookie nach Anmeldung), denn auf 127.0.0.1 kommen auch andere Benutzer
//   des Hosts (z. B. die Agenten), und der Chat ist praktisch eine Shell als admin.
// * Benutzer & Rechte (28.11.): web-token ist der Admin. Weitere Benutzer mit eigenem Token stehen in
//   daten/benutzer.json (nur SHA-256 der Tokens; gepflegt im Dashboard unter Einstellungen → Benutzer & Rechte).
//   Chat, Claude-Sitzungen und Dateiansicht nur für Admins. Die Rechte gehen im Kopf X-AAO-Benutzer an den
//   Dashboard-Server, der Reiter und Projekte prüft und filtert (monitor/rechte.py).
// * /api/* geht an den Monitor-Server (Port 8787, wird bei Bedarf gestartet), /chat/* an den Chat-Host (Unix-Socket).
// * index.html und chat.html sind dieselben Dateien wie in VS Code. Statt der VS-Code-Brücke bekommen sie hier ein
//   kleines Skript, das Tabs, Dialoge, Diff und Dateiansicht an die Hülle web.html weitergibt.
import http from 'node:http';
import fs from 'node:fs';
import path from 'node:path';
import os from 'node:os';
import crypto from 'node:crypto';
import { spawn, spawnSync } from 'node:child_process';

const MONITOR = path.resolve(path.dirname(new URL(import.meta.url).pathname), '..');
const MONITOR_PORT = Number(process.env.MONITOR_PORT || 8787);
const COOKIE = 'cm_zugang';
const RECHTE_KOPF = 'x-aao-benutzer';
const MAX_DATEI = 3_000_000;

export function webToken(datenDir) {
  const p = path.join(datenDir, 'web-token');
  try { const t = fs.readFileSync(p, 'utf8').trim(); if (t.length >= 32) return t; } catch {}
  fs.mkdirSync(datenDir, { recursive: true, mode: 0o700 });
  const t = crypto.randomBytes(24).toString('base64url');
  fs.writeFileSync(p, t + '\n', { mode: 0o600 });
  return t;
}

// Benutzerliste (daten/benutzer.json) – neu gelesen, sobald sie sich ändert; ein gelöschter Benutzer ist sofort draußen.
let benutzerCache = { mtime: -1, liste: [] };
function benutzerListe(datenDir) {
  const p = path.join(datenDir, 'benutzer.json');
  let mtime = 0;
  try { mtime = fs.statSync(p).mtimeMs; } catch { return []; }
  if (mtime !== benutzerCache.mtime) {
    let liste = [];
    try { liste = (JSON.parse(fs.readFileSync(p, 'utf8')).benutzer || []).filter(b => b && typeof b.token_sha256 === 'string'); } catch {}
    benutzerCache = { mtime, liste };
  }
  return benutzerCache.liste;
}

// Wer gehört zu diesem Token? {name, admin, bereiche, einstellungen, projekte} oder null.
export function wer(t, adminToken, datenDir) {
  if (!t) return null;
  if (gleich(t, adminToken)) return { name: 'Admin', admin: true };
  const h = crypto.createHash('sha256').update(String(t)).digest('hex');
  const b = benutzerListe(datenDir).find(x => gleich(x.token_sha256, h));
  if (!b) return null;
  const projekte = Array.isArray(b.projekte) && !b.projekte.includes('*') ? b.projekte : null;
  return { name: b.name, admin: b.admin === true, bereiche: Array.isArray(b.bereiche) ? b.bereiche : [],
    einstellungen: b.einstellungen === true, projekte };
}

const gleich = (a, b) => { const x = Buffer.from(String(a)), y = Buffer.from(String(b)); return x.length === y.length && crypto.timingSafeEqual(x, y); };
function cookies(req) {
  const o = {};
  for (const t of String(req.headers.cookie || '').split(';')) { const i = t.indexOf('='); if (i > 0) o[t.slice(0, i).trim()] = decodeURIComponent(t.slice(i + 1).trim()); }
  return o;
}
const ueberHttps = req => req.headers['x-forwarded-proto'] === 'https' || !/^(127\.0\.0\.1|localhost)(:\d+)?$/.test(req.headers.host || '');

// Schreibende Anfragen nur von der eigenen Seite (zusätzlich zu SameSite=Strict)
// Hinter dem Dev Tunnel kommt die Anfrage mit Host 127.0.0.1:8790 an; der öffentliche Name steht je nach Tunnel in
// X-Forwarded-Host bzw. X-Original-Host (25.11.: jeder POST im Browser scheiterte mit „fremde Herkunft“). Freigabe
// 25.11.: zusätzlich den eigenen privaten Dev Tunnel (*.devtunnels.ms über HTTPS) zulassen – Schutz bleibt über
// Tunnel-Anmeldung, Zugangs-Token und SameSite=Strict.
function gleicheHerkunft(req) {
  const o = req.headers.origin;
  if (!o) return true;
  let oh;
  try { oh = new URL(o).host.toLowerCase(); } catch { return false; }
  const hosts = ['x-forwarded-host', 'x-original-host', 'host'].flatMap(h => String(req.headers[h] || '').split(','))
    .map(h => h.trim().toLowerCase()).filter(Boolean);
  if (hosts.includes(oh) || hosts.includes(oh.replace(/:443$/, ''))) return true;
  if (/\.devtunnels\.ms$/.test(oh.replace(/:\d+$/, '')) && ueberHttps(req)) return true;
  try {
    fs.appendFileSync(path.join(MONITOR, 'chat-host', 'chat-host.log'), `${new Date().toISOString()} fremde Herkunft: origin=${o} `
      + `host=${req.headers.host || ''} xfh=${req.headers['x-forwarded-host'] || ''} xoh=${req.headers['x-original-host'] || ''}\n`);
  } catch {}
  return false;
}

// Ersetzt die VS-Code-Brücke in index.html und chat.html. Nachrichten gehen an die Hülle (web.html), falls die
// Seite in ihr läuft; allein geöffnet funktionieren Links und Chat-Tabs als neue Browser-Tabs.
const WEB_SHIM = `<script>
(() => {
  const q = new URLSearchParams(location.search);
  if (q.get('chat')) window.CHAT_ID = q.get('chat');
  const huelle = window.parent !== window && window.parent.webNachricht ? window.parent : null;
  window.WEB_MODUS = true;
  window.vscodeNachricht = m => {
    if (huelle) return huelle.webNachricht(m, window);
    if (m.type === 'chatOeffnen') window.open('/?chat=' + encodeURIComponent(m.id), '_blank');
    else window.open('/', '_blank');
  };
  window.vscodeOeffnen = url => window.open(url, '_blank', 'noopener');
})();
</script>`;
const WEB_STIL = `<style>
@media (max-width: 640px) { body { font-size: 14px; } }
</style>`;

function sendeDatei(res, datei, typ, mitShim) {
  let inhalt;
  try { inhalt = fs.readFileSync(datei, 'utf8'); } catch { res.writeHead(404); return res.end('nicht gefunden'); }
  if (mitShim) inhalt = inhalt.replace('<head>', '<head>' + WEB_SHIM).replace('</head>', WEB_STIL + '</head>');
  res.writeHead(200, { 'Content-Type': typ, 'Cache-Control': 'no-store', 'X-Frame-Options': 'SAMEORIGIN', 'Referrer-Policy': 'no-referrer' });
  res.end(inhalt);
}

// Anmeldeseite: vor der Anmeldung gibt es keinen Zugriff auf /api/i18n, daher eigene kleine Texte je Sprache.
// Sprache der Maschine wie im Dashboard-Server: installierte host.yaml des Agenten (sprache: de | en | es).
const FLOW_HOME = process.env.FLOW_HOME || '/home/agent';
function sprache() {
  try {
    const m = fs.readFileSync(path.join(FLOW_HOME, 'agent-host', 'host', 'host.yaml'), 'utf8').match(/^sprache:\s*['"]?(de|en|es)\b/m);
    return m ? m[1] : 'de';
  } catch { return 'de'; }
}
const LOGIN_TEXT = {
  de: { titel: 'Anmeldung', token: 'Zugangs-Token', falsch: 'Token stimmt nicht.', anmelden: 'Anmelden', host: 'Dein Token bekommst du vom Admin. Admin-Token am Host:' },
  en: { titel: 'Sign in', token: 'Access token', falsch: 'Wrong token.', anmelden: 'Sign in', host: 'Your admin gives you your token. Admin token on the host:' },
  es: { titel: 'Iniciar sesión', token: 'Token de acceso', falsch: 'El token no es correcto.', anmelden: 'Iniciar sesión', host: 'Tu token te lo da el administrador. Token de administrador en el host:' },
};
const LOGIN = (fehler, sp = sprache(), L = LOGIN_TEXT[sp]) => `<!doctype html><html lang="${sp}"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Autonomic Agent Overview – ${L.titel}</title><style>
body{font:15px system-ui,sans-serif;background:#f7f7f5;color:#1d1d1b;display:flex;align-items:center;justify-content:center;min-height:100vh;margin:0}
@media (prefers-color-scheme: dark){body{background:#1b1b1a;color:#ecebe6}input{background:#242423;color:#ecebe6}}
form{max-width:360px;width:100%;padding:24px}h1{font-size:18px}input{width:100%;box-sizing:border-box;padding:10px;border:1px solid #8886;border-radius:8px;font:inherit;margin:10px 0}
button{width:100%;padding:10px;border:0;border-radius:8px;background:#c96442;color:#fff;font:inherit;cursor:pointer}.f{color:#c0392b;font-size:13px}.h{color:#888;font-size:12.5px}</style></head>
<body><form method="post" action="/web/anmelden"><h1>Autonomic Agent Overview</h1>
<input type="password" name="token" placeholder="${L.token}" autofocus autocomplete="current-password">
${fehler ? `<div class="f">${L.falsch}</div>` : ''}<button>${L.anmelden}</button>
<p class="h">${L.host} <code>cat ~/claude-monitor/chat-host/daten/web-token</code></p></form></body></html>`;

function weiterleiten(req, res, ziel, pfad, rechte) {
  const headers = { ...req.headers };
  delete headers.cookie; delete headers.host; delete headers.origin; delete headers.referer;
  delete headers[RECHTE_KOPF];                       // nie von außen übernehmen
  if (rechte) headers[RECHTE_KOPF] = encodeURIComponent(JSON.stringify(rechte));
  const p = http.request({ ...ziel, path: pfad, method: req.method, headers }, r => {
    const h = { ...r.headers, 'Cache-Control': 'no-store' };
    if (String(r.headers['content-type'] || '').startsWith('text/event-stream')) h['X-Accel-Buffering'] = 'no';
    res.writeHead(r.statusCode, h);
    r.pipe(res);
  });
  p.on('error', e => { if (!res.headersSent) { res.writeHead(502, { 'Content-Type': 'application/json' }); res.end(JSON.stringify({ ok: false, fehler: 'Dienst nicht erreichbar: ' + e.code })); } else res.end(); });
  res.on('close', () => { if (!res.writableFinished) p.destroy(); });   // Browser hat abgebrochen (z. B. Live-Stream geschlossen)
  req.pipe(p);
}

// Monitor-Server bei Bedarf starten (wie es die Extension tut)
let monitorStart = null;
function monitorLaeuft() {
  return new Promise(r => { const q = http.get({ host: '127.0.0.1', port: MONITOR_PORT, path: '/api/sessions', timeout: 1500 }, x => { x.resume(); r(true); }); q.on('error', () => r(false)); q.on('timeout', () => { q.destroy(); r(false); }); });
}
function dienstAktiv() {
  try {
    const r = spawnSync('systemctl', ['--user', 'is-active', 'claude-monitor'], { encoding: 'utf8', timeout: 2000 });
    return /^(active|activating|reloading)/.test((r.stdout || '').trim());
  } catch { return false; }
}

export function monitorSicherstellen() {
  if (monitorStart) return monitorStart;
  monitorStart = (async () => {
    if (await monitorLaeuft()) return true;
    // Startet systemd den Dashboard-Dienst gerade neu (z. B. beim Update), nicht selbst einen zweiten Server starten –
    // der würde den Port belegen und mit altem Stand weiterlaufen. Kurz warten genügt.
    if (dienstAktiv()) { for (let i = 0; i < 30; i++) { await new Promise(r => setTimeout(r, 300)); if (await monitorLaeuft()) return true; } return false; }
    spawn('python3', [path.join(MONITOR, 'server.py'), '--port', String(MONITOR_PORT)], { cwd: MONITOR, detached: true, stdio: 'ignore' }).unref();
    for (let i = 0; i < 20; i++) { await new Promise(r => setTimeout(r, 300)); if (await monitorLaeuft()) return true; }
    return false;
  })().finally(() => setTimeout(() => { monitorStart = null; }, 2000));
  return monitorStart;
}

const MANIFEST = JSON.stringify({ name: 'Autonomic Agent Overview', short_name: 'Agent Overview', start_url: '/', display: 'standalone', background_color: '#1b1b1a', theme_color: '#c96442',
  icons: [{ src: '/web/icon.svg', sizes: 'any', type: 'image/svg+xml', purpose: 'any' }] });
const ICON = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"><rect width="64" height="64" rx="14" fill="#c96442"/><path d="M32 12l4.5 13.5L50 30l-13.5 4.5L32 48l-4.5-13.5L14 30l13.5-4.5z" fill="#fff"/></svg>`;

export function starteWeb({ port = 8790, datenDir, socket }) {
  const token = webToken(datenDir);
  const srv = http.createServer(async (req, res) => {
    try {
      const url = new URL(req.url, 'http://web');
      const p = url.pathname;
      if (p === '/web/icon.svg') { res.writeHead(200, { 'Content-Type': 'image/svg+xml', 'Cache-Control': 'max-age=86400' }); return res.end(ICON); }
      if (p === '/manifest.webmanifest') { res.writeHead(200, { 'Content-Type': 'application/manifest+json' }); return res.end(MANIFEST); }
      if (p === '/web/anmelden' && req.method === 'POST') {
        let d = ''; for await (const c of req) { d += c; if (d.length > 4000) break; }
        const t = (new URLSearchParams(d).get('token') || '').trim();
        if (!wer(t, token, datenDir)) { await new Promise(r => setTimeout(r, 800)); res.writeHead(401, { 'Content-Type': 'text/html; charset=utf-8' }); return res.end(LOGIN(true)); }
        res.writeHead(303, { Location: '/', 'Set-Cookie': `${COOKIE}=${encodeURIComponent(t)}; Path=/; HttpOnly; SameSite=Strict; Max-Age=${90 * 86400}${ueberHttps(req) ? '; Secure' : ''}` });
        return res.end();
      }
      const ich = wer(cookies(req)[COOKIE] || '', token, datenDir);
      if (!ich) {
        if (p.startsWith('/api/') || p.startsWith('/chat/') || p.startsWith('/web/')) { res.writeHead(401, { 'Content-Type': 'application/json' }); return res.end('{"ok":false,"fehler":"nicht angemeldet"}'); }
        res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8', 'Cache-Control': 'no-store' }); return res.end(LOGIN(false));
      }
      if (req.method !== 'GET' && !gleicheHerkunft(req)) { res.writeHead(403, { 'Content-Type': 'application/json' }); return res.end('{"ok":false,"fehler":"fremde Herkunft"}'); }
      if (p === '/web/abmelden') { res.writeHead(303, { Location: '/', 'Set-Cookie': `${COOKIE}=; Path=/; Max-Age=0` }); return res.end(); }
      // Chat (Shell als admin), Claude-Sitzungen und Dateiansicht (liest jede Datei) nur für Admins
      const nurAdmin = p.startsWith('/chat') || p === '/web/datei' || (p === '/' && url.searchParams.get('chat'));
      if (nurAdmin && !ich.admin) {
        if (p.startsWith('/chat/') || p.startsWith('/web/')) { res.writeHead(403, { 'Content-Type': 'application/json' }); return res.end('{"ok":false,"fehler":"nur für Admins"}'); }
        res.writeHead(303, { Location: '/' }); return res.end();
      }
      if (p === '/' ) return sendeDatei(res, path.join(MONITOR, url.searchParams.get('chat') ? 'chat.html' : 'web.html'), 'text/html; charset=utf-8', !!url.searchParams.get('chat'));
      if (p === '/monitor') return sendeDatei(res, path.join(MONITOR, 'index.html'), 'text/html; charset=utf-8', true);
      if (p === '/chat') return sendeDatei(res, path.join(MONITOR, 'chat.html'), 'text/html; charset=utf-8', true);
      if (p === '/web/datei') {
        // Lese-Ansicht für Dateiansicht und Diff (nur Text, begrenzte Größe)
        const pfad = path.resolve(String(url.searchParams.get('pfad') || '/'));
        let st;
        try { st = fs.statSync(pfad); } catch { res.writeHead(200, { 'Content-Type': 'application/json' }); return res.end('{"ok":false,"fehler":"Datei nicht gefunden"}'); }
        if (!st.isFile() || st.size > MAX_DATEI) { res.writeHead(200, { 'Content-Type': 'application/json' }); return res.end(JSON.stringify({ ok: false, fehler: st.isFile() ? 'Datei zu groß' : 'keine Datei' })); }
        const buf = fs.readFileSync(pfad);
        if (buf.subarray(0, 8000).includes(0)) { res.writeHead(200, { 'Content-Type': 'application/json' }); return res.end('{"ok":false,"fehler":"Binärdatei"}'); }
        res.writeHead(200, { 'Content-Type': 'application/json; charset=utf-8', 'Cache-Control': 'no-store' });
        return res.end(JSON.stringify({ ok: true, pfad, inhalt: buf.toString('utf8') }));
      }
      if (p.startsWith('/chat/')) return weiterleiten(req, res, { socketPath: socket }, req.url);
      if (p.startsWith('/api/')) { await monitorSicherstellen(); return weiterleiten(req, res, { host: '127.0.0.1', port: MONITOR_PORT }, req.url, ich); }
      res.writeHead(404); res.end();
    } catch (e) {
      if (!res.headersSent) { res.writeHead(500); res.end(String(e.message || e).slice(0, 200)); }
    }
  });
  srv.on('error', e => process.stdout.write(`${new Date().toISOString()} Web: ${e.message}\n`));
  srv.listen(port, '127.0.0.1', () => process.stdout.write(`${new Date().toISOString()} Web-Zugang auf http://127.0.0.1:${port}\n`));
  monitorSicherstellen();
  return srv;
}
