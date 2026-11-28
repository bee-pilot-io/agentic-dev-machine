// Autonomic Agent Overview (früher „Claude Monitor“) – Icon in der Activity Bar.
// Die Webview rendert index.html direkt; Daten holt die Erweiterung (läuft auf
// dem Remote-Host) vom lokalen Monitor-Server und reicht sie per postMessage
// weiter. Dadurch ist keine Portweiterleitung durch den Tunnel nötig.
//
// Ab 0.5.0: Claude-Chat, der auch im Abo-Limit funktioniert. Die Sitzungen hält der Chat-Host
// (~/claude-monitor/chat-host, eigener Prozess, Unix-Socket). Jede Sitzung öffnet sich als eigener Editor-Tab.
const vscode = require('vscode');
const http = require('http');
const fs = require('fs');
const path = require('path');
const os = require('os');
const { spawn } = require('child_process');

const DIR = path.join(os.homedir(), 'claude-monitor');
const SERVER = path.join(DIR, 'server.py');
const INDEX = path.join(DIR, 'index.html');
const CHAT_HTML = path.join(DIR, 'chat.html');
const CHAT_HOST = path.join(DIR, 'chat-host', 'server.mjs');
const CHAT_SOCK = path.join(DIR, 'chat-host', 'run', 'chat.sock');
const CHAT_LOG = path.join(DIR, 'chat-host', 'chat-host.log');

function port() {
  return vscode.workspace.getConfiguration('claudeMonitor').get('port', 8787);
}

// Pfade unter /chat/ gehen an den Chat-Host (Unix-Socket), alles andere an den Monitor-Server (Port).
function ziel(p, urlPath) {
  return urlPath.startsWith('/chat/') ? { socketPath: CHAT_SOCK } : { host: '127.0.0.1', port: p };
}

function get(p, urlPath, timeout = 3000, method = 'GET', body = null) {
  return new Promise((res, rej) => {
    const headers = body != null ? { 'Content-Type': 'application/json', 'Content-Length': Buffer.byteLength(body) } : {};
    const req = http.request({ ...ziel(p, urlPath), path: urlPath, timeout, method, headers }, r => {
      let body = '';
      r.setEncoding('utf8');
      r.on('data', c => body += c);
      r.on('end', () => r.statusCode === 200 ? res(body) : rej(new Error('HTTP ' + r.statusCode)));
    });
    req.on('error', rej);
    req.on('timeout', () => { req.destroy(); rej(new Error('Timeout')); });
    if (body != null) req.write(body);
    req.end();
  });
}
// ------------------------------------------------------------------ Sprache (i18n)
// Deutsch ist die Quelle. Übersetzungen liefert der Dashboard-Server (/api/i18n, Sprache der Maschine laut host.yaml);
// ist er nicht erreichbar, bleibt es beim deutschen Text.
let I18N = { sprache: 'de', t: {} };
function t(de, p) {
  const s = Object.prototype.hasOwnProperty.call(I18N.t, de) ? I18N.t[de] : de;
  return p ? s.replace(/\{(\w+)\}/g, (m, k) => (k in p ? p[k] : m)) : s;
}
const LOC = () => ({ en: 'en-GB', es: 'es-ES' })[I18N.sprache] || 'de-DE';
async function i18nLaden() {
  try {
    const d = JSON.parse(await get(port(), '/api/i18n', 3000));
    if (d && d.t && typeof d.t === 'object') I18N = { sprache: d.sprache || 'de', t: d.t };
  } catch {}
}
const chatGet = async (urlPath, body) => JSON.parse(await get(0, urlPath, 20000, body ? 'POST' : 'GET', body ? JSON.stringify(body) : null));

async function ensureServer() {
  const p = port();
  try { await get(p, '/api/sessions', 1000); return true; } catch {}
  const child = spawn('python3', [SERVER, '--port', String(p)], { detached: true, stdio: 'ignore' });
  child.unref();
  for (let i = 0; i < 20; i++) {
    await new Promise(r => setTimeout(r, 250));
    try { await get(p, '/api/sessions', 1000); return true; } catch {}
  }
  return false;
}

// Chat-Host starten, falls er nicht läuft. Er lebt unabhängig von VS Code weiter (laufende Sitzungen überstehen
// Neuladen und Tunnelabbrüche). Node: das von VS Code mitgebrachte (≥ 18 nötig).
let chatStart = null;
function ensureChatHost() {
  if (chatStart) return chatStart;
  chatStart = (async () => {
    try { await get(0, '/chat/status', 1500); return true; } catch {}
    if (!fs.existsSync(CHAT_HOST)) return false;
    const log = fs.openSync(CHAT_LOG, 'a', 0o600);
    const child = spawn(process.execPath, [CHAT_HOST], { cwd: path.dirname(CHAT_HOST), detached: true, stdio: ['ignore', log, log],
                                                         env: { ...process.env, ELECTRON_RUN_AS_NODE: '1' } });
    child.unref();
    fs.closeSync(log);
    for (let i = 0; i < 40; i++) {
      await new Promise(r => setTimeout(r, 250));
      try { await get(0, '/chat/status', 1000); return true; } catch {}
    }
    return false;
  })().finally(() => setTimeout(() => { chatStart = null; }, 1000));
  return chatStart;
}

// Ersetzt fetch und EventSource in der Webview durch eine postMessage-Brücke.
const SHIM = `<script>
(() => {
  const vscode = acquireVsCodeApi();
  if (window.CHAT_ID) vscode.setState({ id: window.CHAT_ID });
  let seq = 0; const pend = {}, streams = {};
  window.addEventListener('message', ev => {
    const m = ev.data || {};
    if (m.type === 'fetchRes' && pend[m.id]) { pend[m.id](m); delete pend[m.id]; }
    else if (m.type === 'es-msg' && streams[m.id]) streams[m.id].onmessage && streams[m.id].onmessage({ data: m.data });
    else if (m.type === 'es-err' && streams[m.id]) streams[m.id].onerror && streams[m.id].onerror();
  });
  window.fetch = (url, opts) => new Promise((res, rej) => {
    const id = ++seq;
    pend[id] = m => m.ok ? res({ ok: true, json: async () => JSON.parse(m.body) }) : rej(new Error(m.error));
    vscode.postMessage({ type: 'fetch', id, url: String(url), method: (opts && opts.method) || 'GET',
                         body: opts && opts.body != null ? String(opts.body) : null });
  });
  window.vscodeBefehl = id => vscode.postMessage({ type: 'befehl', id });
  window.vscodeOeffnen = url => vscode.postMessage({ type: 'oeffnen', url: String(url) });
  window.vscodeNachricht = m => vscode.postMessage(Object.assign({}, m, { type: 'chat:' + m.type }));
  window.EventSource = class {
    constructor(url) { this.id = ++seq; streams[this.id] = this; vscode.postMessage({ type: 'es-open', id: this.id, url: String(url) }); }
    close() { delete streams[this.id]; vscode.postMessage({ type: 'es-close', id: this.id }); }
  };
})();
</script>`;

// Befehle, die die Webview auslösen darf (Schaltflächen im Monitor)
const ERLAUBTE_BEFEHLE = new Set(['claude-vscode.editor.openLast', 'claude-vscode.sidebar.open', 'claude-vscode.newConversation']);

// Farben an das VSCode-Theme anpassen.
const THEME = `<style>
body {
  --bg: var(--vscode-sideBar-background, var(--vscode-editor-background));
  --panel: var(--vscode-editor-background);
  --text: var(--vscode-foreground);
  --muted: var(--vscode-descriptionForeground);
  --border: var(--vscode-widget-border, var(--vscode-panel-border, #8884));
  --tool: var(--vscode-textBlockQuote-background, #8881);
  --code: var(--vscode-textCodeBlock-background, #8882);
  font-family: var(--vscode-font-family); font-size: var(--vscode-font-size);
}
header { background: var(--bg); padding: 8px 10px; gap: 8px; }
header h1 { display: none; }
main { padding: 10px 10px 40px; }
</style>`;
const CHAT_THEME = `<style>
body {
  --bg: var(--vscode-editor-background); --panel: var(--vscode-sideBar-background, var(--vscode-editor-background));
  --text: var(--vscode-foreground); --muted: var(--vscode-descriptionForeground);
  --border: var(--vscode-widget-border, var(--vscode-panel-border, #8884));
  --tool: var(--vscode-textBlockQuote-background, #8881); --code: var(--vscode-textCodeBlock-background, #8882);
  font-family: var(--vscode-font-family); font-size: var(--vscode-font-size);
}
</style>`;

function errorHtml(msg) {
  return `<body style="font-family:var(--vscode-font-family);color:var(--vscode-foreground);padding:12px">${msg}</body>`;
}

// ------------------------------------------------------------------ Diff und Dateien aus dem Chat

const diffInhalte = new Map();
let diffNr = 0;
const diffProvider = { provideTextDocumentContent: uri => diffInhalte.get(uri.query) || '' };
function diffUri(name, inhalt) {
  const key = String(++diffNr);
  diffInhalte.set(key, inhalt);
  if (diffInhalte.size > 200) diffInhalte.delete(diffInhalte.keys().next().value);
  return vscode.Uri.from({ scheme: 'claude-chat-diff', path: '/' + name, query: key });
}
function leseDatei(p) { try { return fs.readFileSync(p, 'utf8'); } catch { return null; } }

// roh: {art: 'edit'|'write', datei, alt, neu, alle}; vorschau = Änderung ist noch nicht angewendet (Rechte-Abfrage)
async function zeigeDiff(roh, vorschau) {
  if (!roh || !roh.datei) return;
  const name = path.basename(roh.datei), jetzt = leseDatei(roh.datei);
  let links, rechts, titel;
  if (roh.art === 'edit') {
    const ersetze = (t, a, b) => roh.alle ? t.split(a).join(b) : t.replace(a, () => b);
    if (vorschau && jetzt != null && jetzt.includes(roh.alt)) { links = jetzt; rechts = ersetze(jetzt, roh.alt, roh.neu); titel = `${name} (${t('geplante Änderung')})`; }
    else if (!vorschau && jetzt != null && roh.neu && jetzt.includes(roh.neu)) { rechts = jetzt; links = ersetze(jetzt, roh.neu, roh.alt); titel = `${name} (${t('Änderung')})`; }
    else { links = roh.alt; rechts = roh.neu; titel = `${name} (${t('Ausschnitt')})`; }
  } else {
    links = vorschau ? (jetzt || '') : ''; rechts = roh.neu; titel = `${name} (${vorschau ? (jetzt == null ? t('neue Datei') : t('wird überschrieben')) : t('geschrieben')})`;
  }
  await vscode.commands.executeCommand('vscode.diff', diffUri(name, links), diffUri(name, rechts), titel, { preview: true, viewColumn: vscode.ViewColumn.Beside });
}

async function oeffneDatei(pfad, cwd, zeile) {
  if (!pfad) return;
  const abs = path.isAbsolute(pfad) ? pfad : path.join(cwd || os.homedir(), pfad);
  if (!fs.existsSync(abs)) return vscode.window.showWarningMessage(t('Datei nicht gefunden: {pfad}', { pfad: abs }));
  const doc = await vscode.workspace.openTextDocument(vscode.Uri.file(abs));
  const opt = { preview: true, viewColumn: vscode.ViewColumn.Beside };
  if (zeile > 0) { const pos = new vscode.Position(zeile - 1, 0); opt.selection = new vscode.Range(pos, pos); }
  await vscode.window.showTextDocument(doc, opt);
}

// ------------------------------------------------------------------ Webview anbinden

// opts: {datei: html-Datei, chatId, beiTitel(titel, status)}
async function attach(webview, opts = {}) {
  webview.options = { enableScripts: true };
  const streams = new Map();
  const p = port();
  const istChat = !!opts.chatId;

  const sub = webview.onDidReceiveMessage(m => {
    if (m.type === 'oeffnen') {
      if (/^https:\/\//.test(m.url || '')) vscode.env.openExternal(vscode.Uri.parse(m.url));
    } else if (m.type === 'befehl') {
      if (ERLAUBTE_BEFEHLE.has(m.id)) vscode.commands.executeCommand(m.id).then(undefined, e =>
        vscode.window.showErrorMessage(t('Befehl fehlgeschlagen: {fehler}', { fehler: e.message || e })));
    } else if (m.type === 'chat:chatOeffnen') {
      chatPanel(String(m.id || ''));
    } else if (m.type === 'chat:chatNeu') {
      vscode.commands.executeCommand('claudeMonitor.chatNeu');
    } else if (m.type === 'chat:chatFortsetzen') {
      vscode.commands.executeCommand('claudeMonitor.chatFortsetzen', m.id ? String(m.id) : undefined);
    } else if (m.type === 'chat:diff') {
      zeigeDiff(m.roh, !!m.vorschau).catch(e => vscode.window.showErrorMessage('Diff: ' + (e.message || e)));
    } else if (m.type === 'chat:datei') {
      oeffneDatei(String(m.pfad || ''), m.cwd, Number(m.zeile) || 0).catch(e => vscode.window.showErrorMessage(String(e.message || e)));
    } else if (m.type === 'chat:titel') {
      opts.beiTitel && opts.beiTitel(String(m.titel || ''), String(m.status || ''));
    } else if (m.type === 'fetch') {
      const chat = m.url.startsWith('/chat/');
      (chat ? ensureChatHost() : Promise.resolve())
        .then(() => get(p, m.url, chat ? 60000 : 15000, m.method || 'GET', m.body))
        .then(body => webview.postMessage({ type: 'fetchRes', id: m.id, ok: true, body }))
        .catch(e => webview.postMessage({ type: 'fetchRes', id: m.id, ok: false, error: String(e.message || e) }));
    } else if (m.type === 'es-open') {
      let buf = '';
      const req = http.get({ ...ziel(p, m.url), path: m.url }, r => {
        r.setEncoding('utf8');
        r.on('data', c => {
          buf += c;
          let i;
          while ((i = buf.indexOf('\n\n')) >= 0) {
            const block = buf.slice(0, i); buf = buf.slice(i + 2);
            const data = block.split('\n').filter(l => l.startsWith('data: ')).map(l => l.slice(6)).join('\n');
            if (data) webview.postMessage({ type: 'es-msg', id: m.id, data });
          }
        });
        r.on('end', () => webview.postMessage({ type: 'es-err', id: m.id }));
      });
      req.on('error', () => { if (m.url.startsWith('/chat/')) ensureChatHost(); webview.postMessage({ type: 'es-err', id: m.id }); });
      streams.set(m.id, req);
    } else if (m.type === 'es-close') {
      const req = streams.get(m.id);
      if (req) { req.destroy(); streams.delete(m.id); }
    }
  });

  const cleanup = () => { sub.dispose(); streams.forEach(r => r.destroy()); streams.clear(); };

  if (istChat) {
    if (!(await ensureChatHost())) {
      webview.html = errorHtml(`${t('Chat-Host konnte nicht gestartet werden.')}<br>${t('Protokoll:')} <code>${CHAT_LOG}</code>`);
      return cleanup;
    }
  } else if (!(await ensureServer())) {
    webview.html = errorHtml(`${t('Dashboard-Server konnte nicht gestartet werden.')}<br>${t('Im Terminal:')} <code>~/claude-monitor/start.sh</code>`);
    return cleanup;
  }
  const datei = opts.datei || INDEX;
  let html;
  try { html = fs.readFileSync(datei, 'utf8'); }
  catch { webview.html = errorHtml(t('Datei nicht gefunden: {pfad}', { pfad: datei })); return cleanup; }

  const csp = `<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:;">`;
  const idScript = istChat ? `<script>window.CHAT_ID = ${JSON.stringify(opts.chatId)};</script>` : '';
  html = html.replace('<head>', '<head>' + csp + idScript + SHIM).replace('</head>', (istChat ? CHAT_THEME : THEME) + '</head>');
  webview.html = html;
  return cleanup;
}

class Provider {
  resolveWebviewView(view) {
    this.view = view;
    view.onDidDispose(() => this.cleanup && this.cleanup());
    this.reload();
  }
  async reload() {
    if (!this.view) return;
    if (this.cleanup) this.cleanup();
    this.cleanup = await attach(this.view.webview);
  }
}

// ------------------------------------------------------------------ Chat-Panels (eine Sitzung je Editor-Tab)

const panels = new Map();   // id -> {panel, titel, status}
const STATUS_ICON = { laeuft: '⏳ ', wartet: '❓ ', fehler: '✖ ' };

// vorhandenesPanel: beim Wiederherstellen nach dem Neuladen von VS Code
async function chatPanel(id, vorhandenesPanel) {
  if (!id) return;
  const offen = panels.get(id);
  if (offen && !vorhandenesPanel) { offen.panel.reveal(); return; }
  const panel = vorhandenesPanel || vscode.window.createWebviewPanel('claudeMonitor.chat', 'Claude-Chat', vscode.ViewColumn.Active,
    { enableScripts: true, retainContextWhenHidden: true });
  panel.iconPath = vscode.Uri.file(path.join(__dirname, 'media', 'icon.svg'));
  const eintrag = { panel, titel: '', status: '' };
  panels.set(id, eintrag);
  let cleanup = () => {};
  panel.onDidDispose(() => { cleanup(); if (panels.get(id) === eintrag) panels.delete(id); });
  cleanup = await attach(panel.webview, { datei: CHAT_HTML, chatId: id, beiTitel: (titel, status) => {
    eintrag.titel = titel; eintrag.status = status;
    panel.title = (STATUS_ICON[status] || '') + (titel.length > 34 ? titel.slice(0, 33) + '…' : titel);
  } });
}

async function ordnerWaehlen() {
  const items = [];
  const gesehen = new Set();
  const dazu = (p, beschreibung) => { if (p && !gesehen.has(p)) { gesehen.add(p); items.push({ label: path.basename(p) || p, description: p, detail: beschreibung, pfad: p }); } };
  for (const f of vscode.workspace.workspaceFolders || []) dazu(f.uri.fsPath, t('Arbeitsbereich'));
  try { for (const s of await chatGet('/chat/verlauf?limit=60')) dazu(s.cwd, t('zuletzt benutzt')); } catch {}
  items.push({ label: '$(folder-opened) ' + t('Anderer Ordner …'), pfad: null });
  const w = await vscode.window.showQuickPick(items, { title: t('Neuer Claude-Chat: Arbeitsordner'), matchOnDescription: true });
  if (!w) return null;
  if (w.pfad) return w.pfad;
  const u = await vscode.window.showOpenDialog({ canSelectFolders: true, canSelectFiles: false, canSelectMany: false, openLabel: t('Hier arbeiten') });
  return u && u[0] ? u[0].fsPath : null;
}

async function chatNeu() {
  if (!(await ensureChatHost())) return vscode.window.showErrorMessage(t('Chat-Host konnte nicht gestartet werden.') + ' ' + t('Protokoll:') + ' ' + CHAT_LOG);
  const cwd = await ordnerWaehlen();
  if (!cwd) return;
  const r = await chatGet('/chat/neu', { cwd });
  if (!r.ok) return vscode.window.showErrorMessage(t('Neuer Chat: {fehler}', { fehler: r.fehler || t('fehlgeschlagen') }));
  chatPanel(r.id);
}

async function chatFortsetzen(id) {
  if (!(await ensureChatHost())) return vscode.window.showErrorMessage(t('Chat-Host konnte nicht gestartet werden.') + ' ' + t('Protokoll:') + ' ' + CHAT_LOG);
  if (!id) {
    const liste = await chatGet('/chat/verlauf?limit=80');
    const w = await vscode.window.showQuickPick(liste.map(s => ({
      label: (s.offen ? '$(comment-discussion) ' : '') + s.titel, description: s.cwd,
      detail: new Date(s.geaendert).toLocaleString(LOC()), id: s.id })),
      { title: t('Claude-Code-Sitzung im Chat fortsetzen'), matchOnDescription: true, matchOnDetail: true });
    if (!w) return;
    id = w.id;
  }
  const r = await chatGet('/chat/oeffnen', { id });
  if (!r.ok) return vscode.window.showErrorMessage(t('Fortsetzen: {fehler}', { fehler: r.fehler || t('fehlgeschlagen') }));
  chatPanel(id);
}

async function chatWaehlen() {
  if (!(await ensureChatHost())) return;
  const st = await chatGet('/chat/status');
  const items = [{ label: '$(add) ' + t('Neuer Chat …'), aktion: 'neu' }, { label: '$(history) ' + t('Claude-Code-Sitzung fortsetzen …'), aktion: 'fort' }];
  for (const s of st.sitzungen) items.push({ label: `${STATUS_ICON[s.status] || ''}${s.titel || t('Neue Sitzung')}`, description: s.cwd,
    detail: s.wartet ? t('wartet: {text}', { text: s.wartetText || '' }) : s.status === 'laeuft' ? t('arbeitet …') : '', id: s.id });
  const w = await vscode.window.showQuickPick(items, { title: 'Claude-Chats' });
  if (!w) return;
  if (w.aktion === 'neu') return chatNeu();
  if (w.aktion === 'fort') return chatFortsetzen();
  chatPanel(w.id);
}

// ------------------------------------------------------------------ Hinweise und Statusleiste für den Chat
// Liest den Ereignisstrom des Chat-Hosts. Meldet, wenn eine Sitzung auf dich wartet oder fertig ist, solange ihr
// Tab nicht sichtbar ist.
function chatBeobachten(context) {
  const leiste = vscode.window.createStatusBarItem(vscode.StatusBarAlignment.Left, 50);
  leiste.command = 'claudeMonitor.chatWaehlen';
  context.subscriptions.push(leiste);
  let vorher = new Map(), req = null, aus = false;
  const sichtbar = id => { const p = panels.get(id); return p && p.panel.visible && vscode.window.state.focused; };
  const melden = (s, text, art) => {
    const f = art === 'warn' ? vscode.window.showWarningMessage : vscode.window.showInformationMessage;
    f(text, t('Öffnen')).then(w => { if (w) chatPanel(s.id); });
  };
  const verarbeite = st => {
    const laufend = st.sitzungen.filter(s => s.status === 'laeuft').length;
    const wartend = st.sitzungen.filter(s => s.wartet).length;
    const api = st.sitzungen.some(s => s.konto === 'api') || st.wunschKonto === 'api';
    const teile = ['$(comment-discussion)'];
    if (laufend) teile.push(`${laufend} $(sync~spin)`);
    if (wartend) teile.push(t('{n} wartet', { n: wartend }));
    if (!laufend && !wartend) teile.push(st.sitzungen.length ? String(st.sitzungen.length) : 'Chat');
    if (api) teile.push('· $(key) API');
    leiste.text = teile.join(' ');
    leiste.tooltip = t('Claude-Chats: {offen} offen, {arbeiten} arbeiten, {warten} warten auf dich.', { offen: st.sitzungen.length, arbeiten: laufend, warten: wartend }) +
      (st.abo.gesperrt ? '\n' + t('Abo im Limit bis {zeit}.', { zeit: new Date(st.abo.gesperrtBis * 1000).toLocaleString(LOC()) }) : '') +
      '\n' + t('Konto: {konto} · API heute {betrag} $', { konto: st.einstellungen.konto, betrag: st.kosten.heute.toFixed(2) }) +
      (st.einstellungen.budgetAufgehoben ? ' (' + t('ohne Budget') + ')' : ' ' + t('von {betrag} $', { betrag: st.einstellungen.budgetUsd }));
    leiste.backgroundColor = wartend ? new vscode.ThemeColor('statusBarItem.warningBackground') : undefined;
    leiste.show();
    for (const s of st.sitzungen) {
      const v = vorher.get(s.id);
      if (v && !sichtbar(s.id)) {
        const titel = s.titel || t('Sitzung');
        if (s.wartet && !v.wartet) melden(s, t('Claude-Chat „{titel}“ wartet auf dich: {text}', { titel, text: s.wartetText || '' }).slice(0, 240), 'warn');
        else if (v.status === 'laeuft' && s.status === 'bereit') melden(s, t('Claude-Chat „{titel}“ ist fertig.', { titel }), 'info');
        else if (v.status !== 'fehler' && s.status === 'fehler') melden(s, t('Claude-Chat „{titel}“: Fehler, bitte ansehen.', { titel }), 'warn');
      }
    }
    vorher = new Map(st.sitzungen.map(s => [s.id, { status: s.status, wartet: s.wartet }]));
  };
  const verbinden = async () => {
    if (aus) return;
    if (!(await ensureChatHost())) { setTimeout(verbinden, 30000); return; }
    let buf = '';
    req = http.get({ socketPath: CHAT_SOCK, path: '/chat/ereignisse' }, r => {
      r.setEncoding('utf8');
      r.on('data', c => {
        buf += c;
        let i;
        while ((i = buf.indexOf('\n\n')) >= 0) {
          const b = buf.slice(0, i); buf = buf.slice(i + 2);
          if (b.startsWith('data: ')) { try { verarbeite(JSON.parse(b.slice(6))); } catch {} }
        }
      });
      r.on('end', () => setTimeout(verbinden, 3000));
    });
    req.on('error', () => setTimeout(verbinden, 5000));
  };
  verbinden();
  context.subscriptions.push({ dispose: () => { aus = true; req && req.destroy(); } });
}

// Benachrichtigung in VS Code, wenn etwas Neues auf dich wartet (Entscheidung, Konflikt, Fehler, Pause)
function hinweisSchleife(context) {
  let bekannt = null;
  const pruefen = async () => {
    let d;
    try { d = JSON.parse(await get(port(), '/api/flow', 8000)); } catch { return; }
    if (d.sprache && d.sprache !== I18N.sprache) await i18nLaden();     // Sprache der Maschine wurde umgestellt
    const liste = (d.dash && d.dash.braucht) || [];
    const jetzt = new Set(liste.map(b => b.art + '|' + b.text));
    if (bekannt) {
      for (const b of liste) {
        if (bekannt.has(b.art + '|' + b.text)) continue;
        vscode.window.showWarningMessage(`Agentic Flow: ${b.text} – ${b.detail}`, t('Übersicht öffnen')).then(w => {
          if (w) vscode.commands.executeCommand('claudeMonitor.view.focus');
        });
      }
    }
    bekannt = jetzt;
  };
  const timer = setInterval(pruefen, 30000);
  pruefen();
  context.subscriptions.push({ dispose: () => clearInterval(timer) });
}

function activate(context) {
  const provider = new Provider();
  ensureServer().then(i18nLaden).then(() => hinweisSchleife(context));
  chatBeobachten(context);
  const fehler = f => (...a) => Promise.resolve(f(...a)).catch(e => vscode.window.showErrorMessage('Claude-Chat: ' + (e.message || e)));
  context.subscriptions.push(
    vscode.workspace.registerTextDocumentContentProvider('claude-chat-diff', diffProvider),
    vscode.window.registerWebviewViewProvider('claudeMonitor.view', provider,
      { webviewOptions: { retainContextWhenHidden: true } }),
    vscode.commands.registerCommand('claudeMonitor.reload', () => provider.reload()),
    vscode.commands.registerCommand('claudeMonitor.openTab', async () => {
      const panel = vscode.window.createWebviewPanel('claudeMonitor.tab', 'Autonomic Agent Overview',
        vscode.ViewColumn.Beside, { enableScripts: true, retainContextWhenHidden: true });
      const cleanup = await attach(panel.webview);
      panel.onDidDispose(cleanup);
    }),
    vscode.commands.registerCommand('claudeMonitor.chatNeu', fehler(chatNeu)),
    vscode.commands.registerCommand('claudeMonitor.chatFortsetzen', fehler(id => chatFortsetzen(typeof id === 'string' ? id : null))),
    vscode.commands.registerCommand('claudeMonitor.chatWaehlen', fehler(chatWaehlen)),
    // Nach dem Neuladen von VS Code die offenen Chat-Tabs wiederherstellen
    vscode.window.registerWebviewPanelSerializer('claudeMonitor.chat', {
      async deserializeWebviewPanel(panel, state) {
        if (state && state.id) await chatPanel(state.id, panel); else panel.dispose();
      },
    })
  );
}

module.exports = { activate, deactivate() {} };
