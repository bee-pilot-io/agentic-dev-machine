#!/usr/bin/env node
// Chat-Host der Autonomic Agent Overview (früher „Claude Monitor“): Claude-Code-Sitzungen, die immer erreichbar sind.
//
// * Jede Sitzung läuft über das Claude Agent SDK (dieselbe Engine wie Claude Code: Werkzeuge, CLAUDE.md, Memory,
//   MCP, Skills, Unteragenten). Die Sitzungsdateien sind dieselben wie die der Claude-Code-Extension, eine dort im
//   Limit hängende Sitzung lässt sich hier mit vollem Kontext fortsetzen.
// * Konto: Standard ist das Abo. Meldet das Abo ein Limit, startet die Sitzung mit dem API-Key neu (gleiche
//   Session-ID) und wiederholt die letzte Eingabe. Ist das Abo wieder frei, läuft die nächste Runde wieder darüber.
//   Von Hand lässt sich Abo oder API erzwingen. Der Schlüssel steht nur in einer Datei und nur der Prozess einer
//   API-Runde bekommt ihn.
// * Läuft als eigener Prozess weiter, wenn VS Code neu lädt oder der Tunnel abreißt. Erreichbar nur über einen
//   Unix-Socket in einem Ordner mit Rechten 0700, also nur für den Benutzer, unter dem VS Code läuft. Andere
//   Benutzer am Host (z. B. die Agenten) können keine Sitzung steuern.
import http from 'node:http';
import fs from 'node:fs';
import path from 'node:path';
import os from 'node:os';
import crypto from 'node:crypto';
import { execFile, spawn } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { query, listSessions, getSessionMessages } from '@anthropic-ai/claude-agent-sdk';

const HIER = path.dirname(fileURLToPath(import.meta.url));
const RUN = process.env.CHAT_HOST_RUN || path.join(HIER, 'run');
const DATEN = process.env.CHAT_HOST_DATEN || path.join(HIER, 'daten');
export const SOCKET = path.join(RUN, 'chat.sock');
const FLOW_CHAT = process.env.CHAT_HOST_FLOW_CHAT || '/home/agent/agent-host/state/chat';
const TELEGRAM_BOT = process.env.CHAT_HOST_TELEGRAM_BOT || '_host';

export const LIMIT_RE = /usage limit|limit reached|rate.?limit|quota|too many requests|5-hour limit|weekly limit|out of (extra )?usage|hit your limit/i;
const API_ENV = ['ANTHROPIC_API_KEY', 'ANTHROPIC_AUTH_TOKEN'];
const FREMD_ENV = ['CLAUDECODE', 'CLAUDE_CODE_ENTRYPOINT', 'CLAUDE_CODE_SSE_PORT', 'VSCODE_IPC_HOOK_CLI'];
const MAX_EVENTS = 3000;
const LEERLAUF_MIN = 20;          // untätige Prozesse beenden (je ~300 MB), die Sitzung bleibt fortsetzbar
const ABO_PROBE_MIN = 15;         // ohne Reset-Zeit: so lange nach einem Limit das Abo meiden

export const STANDARD = {
  konto: 'auto',                  // auto | abo | api
  budgetUsd: 200,                 // Tagesbudget für API-Runden im Chat (eigenes Budget, unabhängig von den Host-Jobs)
  budgetAufgehoben: false,
  modell: 'opus',
  modus: 'auto',                  // default | acceptEdits | plan | auto | bypassPermissions
  telegram: true,                 // wartende Rückfragen nach telegramNachMin per Telegram melden
  telegramNachMin: 3,
  keyDatei: '~/.config/anthropic/api.key',
};

// ------------------------------------------------------------------ Dateien

function lies(name, std) {
  try { return JSON.parse(fs.readFileSync(path.join(DATEN, name), 'utf8')); } catch { return std; }
}
function schreib(name, wert) {
  fs.mkdirSync(DATEN, { recursive: true, mode: 0o700 });
  const p = path.join(DATEN, name), tmp = p + '.tmp';
  fs.writeFileSync(tmp, JSON.stringify(wert, null, 1), { mode: 0o600 });
  fs.renameSync(tmp, p);
}
const heute = () => new Date().toLocaleDateString('sv');   // YYYY-MM-DD in Ortszeit
const expand = p => p.replace(/^~(?=$|\/)/, os.homedir());

export const einstellungen = () => ({ ...STANDARD, ...lies('einstellungen.json', {}) });

function apiKey() {
  try { return fs.readFileSync(expand(einstellungen().keyDatei), 'utf8').trim() || null; } catch { return null; }
}

// Kosten: {"YYYY-MM-DD": {"api": usd, "abo": usd-Gegenwert}}
function kostenBuchen(konto, usd) {
  if (!(usd > 0)) return;
  const k = lies('kosten.json', {}), t = (k[heute()] ||= { api: 0, abo: 0 });
  t[konto] = Math.round((t[konto] + usd) * 10000) / 10000;
  schreib('kosten.json', k);
}
export function kostenStand() {
  const k = lies('kosten.json', {}), d = heute(), monat = d.slice(0, 7);
  let m = 0;
  for (const [tag, v] of Object.entries(k)) if (tag.startsWith(monat)) m += v.api || 0;
  return { heute: (k[d] || {}).api || 0, aboHeute: (k[d] || {}).abo || 0, monat: Math.round(m * 100) / 100 };
}
export function budgetRest(e = einstellungen()) {
  return e.budgetAufgehoben ? Infinity : Math.max(0, e.budgetUsd - kostenStand().heute);
}

// Abo-Zustand, gilt für alle Sitzungen: {gesperrtBis: epoch-s | null, typ, auslastung: {five_hour: 0.4, ...}}
let abo = lies('abo.json', { gesperrtBis: null });
function aboSetzen(neu) { abo = { ...abo, ...neu }; schreib('abo.json', abo); }
export const aboGesperrt = () => !!abo.gesperrtBis && Date.now() / 1000 < abo.gesperrtBis;

export function wunschKonto(e = einstellungen()) {
  if (e.konto === 'api' || e.konto === 'abo') return e.konto;
  return aboGesperrt() ? 'api' : 'abo';
}

// ------------------------------------------------------------------ Hilfen für die Anzeige

const kurz = (s, n) => { s = typeof s === 'string' ? s : JSON.stringify(s, null, 1); return s.length > n ? s.slice(0, n) + `\n… (${s.length - n} Zeichen gekürzt)` : s; };

export function werkzeugKurz(name, inp = {}) {
  const p = inp.file_path || inp.notebook_path || inp.path;
  switch (name) {
    case 'Bash': return inp.description || kurz(inp.command || '', 160);
    case 'Read': case 'Write': case 'Edit': case 'NotebookEdit': return p || '';
    case 'Glob': case 'Grep': return (inp.pattern || '') + (p ? ' in ' + p : '');
    case 'WebFetch': return inp.url || '';
    case 'WebSearch': return inp.query || '';
    case 'Agent': case 'Task': return (inp.subagent_type ? inp.subagent_type + ': ' : '') + (inp.description || '');
    case 'Skill': return inp.skill || '';
    case 'TodoWrite': return `${(inp.todos || []).length} Aufgaben`;
    default: return kurz(Object.values(inp).find(v => typeof v === 'string') || '', 120);
  }
}

function ergebnisText(c) {
  if (typeof c === 'string') return c;
  if (Array.isArray(c)) return c.map(b => b.type === 'text' ? b.text : b.type === 'image' ? '[Bild]' : '').join('\n');
  return c == null ? '' : JSON.stringify(c);
}

function htmlEsc(s) { return String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;'); }

// Verlauf einer vorhandenen Sitzung (SessionMessage[]) in Chat-Ereignisse übersetzen
export function verlaufZuEvents(msgs) {
  const out = [];
  for (const m of msgs) {
    const c = m.message && m.message.content, agent = m.parent_tool_use_id || null;
    if (m.type === 'user') {
      if (typeof c === 'string') { if (!agent && !/^<(command|local-command|system-reminder)/.test(c)) out.push({ k: 'user', text: c }); continue; }
      for (const b of c || []) {
        if (b.type === 'text' && !agent && !/^<(command|local-command|system-reminder)/.test(b.text)) out.push({ k: 'user', text: b.text });
        else if (b.type === 'image' && !agent) out.push({ k: 'user', text: '[Bild]' });
        else if (b.type === 'tool_result') out.push({ k: 'ergebnis', id: b.tool_use_id, text: kurz(ergebnisText(b.content), 4000), fehler: !!b.is_error, agent });
      }
    } else if (m.type === 'assistant') {
      for (const b of c || []) {
        if (b.type === 'text' && b.text.trim()) out.push({ k: 'text', text: b.text, agent });
        else if (b.type === 'tool_use') out.push({ k: 'tool', id: b.id, name: b.name, kurz: werkzeugKurz(b.name, b.input), input: kurz(b.input, 3000), agent });
      }
    }
  }
  return out;
}

// ------------------------------------------------------------------ Sitzung

export const sitzungen = new Map();
const telegramOffen = new Map();   // token -> {sid, req, art, optionen}

function speichereListe() {
  schreib('sitzungen.json', [...sitzungen.values()].map(s => s.daten()).slice(-40));
}

export class Sitzung {
  constructor(d) {
    const e = einstellungen();
    this.id = d.id || crypto.randomUUID();
    this.cwd = d.cwd || os.homedir();
    this.titel = d.titel || '';
    this.modell = d.modell || e.modell;
    this.modus = d.modus || e.modus;
    this.effort = d.effort || null;
    this.gestartet = !!d.gestartet;          // Sitzungsdatei existiert → beim Start fortsetzen statt neu anlegen
    this.erstellt = d.erstellt || Date.now();
    this.aktiv = d.aktiv || Date.now();
    this.events = []; this.seq = 0; this.clients = new Set();
    this.status = 'bereit';                  // bereit | laeuft | wartet | fehler
    this.q = null; this.konto = null; this.prozessKosten = 0; this.eingabe = null;
    this.offen = new Map();                  // req -> {resolve, art, ...}
    this.befehle = []; this.modelle = [];
    this.verlaufGeladen = !this.gestartet;
    this.kosten = { api: 0, abo: 0 };
  }

  daten() {
    return { id: this.id, cwd: this.cwd, titel: this.titel, modell: this.modell, modus: this.modus, effort: this.effort,
             gestartet: this.gestartet, erstellt: this.erstellt, aktiv: this.aktiv };
  }

  meta() {
    const warten = [...this.offen.values()];
    return { ...this.daten(), status: this.status, konto: this.konto, prozess: !!this.q, kosten: this.kosten,
             wartet: warten.length, wartetSeit: warten.length ? Math.min(...warten.map(w => w.seit)) : null,
             wartetText: warten.length ? warten[0].text : null };
  }

  emit(ev, dauerhaft = true) {
    ev.ts = Date.now();
    if (dauerhaft) { ev.seq = ++this.seq; this.events.push(ev); if (this.events.length > MAX_EVENTS) this.events.splice(0, this.events.length - MAX_EVENTS); }
    const z = `data: ${JSON.stringify(ev)}\n\n`;
    for (const c of this.clients) c.write(z);
  }
  info(text, stufe = 'info', extra = {}) { this.emit({ k: 'info', text, stufe, ...extra }); }
  zustand() { this.emit({ k: 'meta', meta: this.meta() }, false); alleMelden(); }
  setStatus(s) { if (this.status !== s) { this.status = s; this.zustand(); } }

  async verlaufLaden() {
    if (this.verlaufGeladen) return;
    this.verlaufGeladen = true;
    try {
      const msgs = await getSessionMessages(this.id, {});
      const ev = verlaufZuEvents(msgs).slice(-600);
      for (const e of ev) { e.alt = true; e.seq = ++this.seq; e.ts = 0; }
      this.events.unshift(...ev);
      if (ev.length) this.events.splice(ev.length, 0, { k: 'info', text: 'Bisheriger Verlauf geladen. Ab hier geht es in dieser Sitzung weiter.', stufe: 'trenner', seq: ++this.seq, ts: Date.now() });
    } catch (e) {
      this.info('Verlauf konnte nicht geladen werden: ' + (e.message || e), 'warn');
    }
  }

  // ---------------------------------------------------------------- Senden
  async senden(text, bilder = [], { wiederholung = false } = {}) {
    const e = einstellungen();
    const konto = wunschKonto(e);
    let key = null;
    if (konto === 'api') {
      key = apiKey();
      if (!key) {
        this.info(`Kein API-Key gefunden (${e.keyDatei}). ${aboGesperrt() ? 'Das Abo ist im Limit, ' : ''}ohne Schlüssel kann der Chat nicht auf die API ausweichen. Einmalig anlegen: Datei mit dem Schlüssel, Rechte 600.`, 'fehler', { aktion: 'key' });
        return this.setStatus('fehler');
      }
      if (budgetRest(e) <= 0) {
        this.info(`Chat-Budget erreicht: ${kostenStand().heute.toFixed(2)} $ von ${e.budgetUsd} $ heute über den API-Key.`, 'fehler', { aktion: 'budget' });
        return this.setStatus('fehler');
      }
    }
    // Kontowechsel nur zwischen Runden; eine Eingabe während einer laufenden Runde reiht sich in diese ein
    const laeuft = this.status === 'laeuft' || this.status === 'wartet';
    if (this.q && !laeuft && (this.konto !== konto || this.budgetStand !== budgetSchluessel(e))) await this.beenden(this.konto !== konto ? 'Kontowechsel' : 'Budget geändert');
    if (!this.titel) this.titel = text.replace(/\s+/g, ' ').slice(0, 70) || 'Neue Sitzung';
    this.eingabe = { text, bilder, wiederholt: wiederholung };
    this.aktiv = Date.now();
    if (!wiederholung) this.emit({ k: 'user', text, bilder: bilder.length });
    if (!this.q) this.starten(konto, key);
    const content = bilder.length
      ? [...bilder.map(b => ({ type: 'image', source: { type: 'base64', media_type: b.media_type, data: b.data } })), { type: 'text', text }]
      : text;
    this.push({ type: 'user', message: { role: 'user', content }, parent_tool_use_id: null, session_id: this.id, origin: { kind: 'human' } });
    this.setStatus('laeuft');
    speichereListe();
  }

  starten(konto, key) {
    const e = einstellungen();
    const env = { ...process.env };
    for (const k of [...API_ENV, ...FREMD_ENV]) delete env[k];
    if (key) env.ANTHROPIC_API_KEY = key;
    const queue = [];
    let wecken = null, zu = false;
    async function* eingaben() {
      while (!zu) {
        if (queue.length) { yield queue.shift(); continue; }
        await new Promise(r => { wecken = r; });
        wecken = null;
      }
    }
    this.push = m => { queue.push(m); wecken && wecken(); };
    this.eingabeEnde = () => { zu = true; wecken && wecken(); };
    const abbruch = new AbortController();
    const opts = {
      cwd: this.cwd, env, model: this.modell, permissionMode: this.modus, allowDangerouslySkipPermissions: true,
      settingSources: ['user', 'project', 'local'], systemPrompt: { type: 'preset', preset: 'claude_code' },
      includePartialMessages: true, abortController: abbruch,
      canUseTool: (n, i, o) => this.erlaubnis(n, i, o),
      stderr: d => { if (/error/i.test(d)) protokoll(`[${this.id.slice(0, 8)}] ${d.trim().slice(0, 300)}`); },
    };
    if (this.effort) opts.effort = this.effort;
    if (this.gestartet) opts.resume = this.id; else opts.sessionId = this.id;
    if (konto === 'api' && !e.budgetAufgehoben) opts.maxBudgetUsd = Math.max(0.05, budgetRest(e));
    this.budgetStand = budgetSchluessel(e);
    this.konto = konto; this.prozessKosten = 0; this.limitTreffer = false; this.abbruch = abbruch;
    if (konto === 'api') this.info(`Diese Runde läuft über den API-Key (${this.modell}).`, 'api');
    const q = this.q = query({ prompt: eingaben(), options: opts });
    this.lauf = (async () => {
      try {
        for await (const m of q) this.verarbeite(m);
      } catch (err) {
        if (!abbruch.signal.aborted) {
          const t = String(err.message || err);
          if (konto === 'abo' && LIMIT_RE.test(t)) this.limitTreffer = true;
          else { this.info('Claude-Prozess beendet: ' + t.slice(0, 400), 'fehler'); this.status = 'fehler'; }
        }
      } finally {
        if (this.q === q) { this.q = null; this.konto = null; }
        this.alleAblehnen('Sitzungsprozess beendet');
        if (this.status === 'laeuft' || this.status === 'wartet') this.status = 'bereit';
        this.zustand();
        if (this.limitTreffer) this.limitUmschalten();
      }
    })();
  }

  async beenden(grund) {
    if (!this.q) return;
    const lauf = this.lauf;
    this.alleAblehnen(grund);
    this.eingabeEnde();
    this.abbruch.abort();
    await Promise.race([lauf, new Promise(r => setTimeout(r, 5000))]);
  }

  // ---------------------------------------------------------------- Nachrichten des SDK
  verarbeite(m) {
    this.aktiv = Date.now();
    if (m.type === 'system') {
      if (m.subtype === 'init') {
        this.gestartet = true;
        this.befehle = m.slash_commands || [];
        if (m.permissionMode) this.modus = m.permissionMode;
        this.emit({ k: 'init', modell: m.model, modus: m.permissionMode, konto: this.konto, apiKeySource: m.apiKeySource, version: m.claude_code_version }, false);
        speichereListe(); this.zustand();
        if (this.q && !this.modelle.length) this.q.supportedModels().then(l => { this.modelle = l; this.zustand(); }).catch(() => {});
      } else if (m.subtype === 'compact_boundary') this.info('Kontext wurde komprimiert.', 'info');
      else if (m.subtype === 'api_retry') this.info(`API-Fehler, neuer Versuch ${m.attempt || ''}…`, 'warn');
      else if (m.subtype === 'commands_changed' && m.commands) this.befehle = m.commands.map(c => c.name || c);
      return;
    }
    if (m.type === 'stream_event') {
      if (m.parent_tool_use_id) return;
      const ev = m.event || {};
      if (ev.type === 'content_block_delta' && ev.delta && ev.delta.type === 'text_delta') this.emit({ k: 'delta', text: ev.delta.text }, false);
      return;
    }
    if (m.type === 'rate_limit_event') {
      const r = m.rate_limit_info || {};
      const win = r.unifiedWindows || {};
      const auslastung = Object.fromEntries(Object.entries(win).map(([k, v]) => [k, v.utilization]));
      if (r.status === 'rejected') {
        aboSetzen({ gesperrtBis: r.resetsAt || Math.floor(Date.now() / 1000) + ABO_PROBE_MIN * 60, typ: r.rateLimitType || null, auslastung });
        if (this.konto === 'abo') this.limitTreffer = true;
      } else if (this.konto === 'abo') aboSetzen({ gesperrtBis: null, typ: null, auslastung });
      alleMelden();
      return;
    }
    if (m.type === 'assistant') {
      const agent = m.parent_tool_use_id || null;
      if (m.error) {
        const text = ergebnisText(m.message && m.message.content);
        if (this.konto === 'abo' && (m.error === 'rate_limit' || LIMIT_RE.test(text))) { this.limitTreffer = true; return; }
        this.info(`Fehler: ${m.error}${text ? ' – ' + text.slice(0, 300) : ''}`, 'fehler');
        return;
      }
      for (const b of (m.message && m.message.content) || []) {
        if (b.type === 'text' && b.text.trim()) this.emit({ k: 'text', text: b.text, agent });
        else if (b.type === 'thinking' && b.thinking) this.emit({ k: 'denken', text: kurz(b.thinking, 6000), agent });
        else if (b.type === 'tool_use') this.emit({ k: 'tool', id: b.id, name: b.name, kurz: werkzeugKurz(b.name, b.input), input: kurz(b.input, 3000), agent,
                                                    datei: b.input && (b.input.file_path || b.input.notebook_path) || null, roh: diffDaten(b.name, b.input) });
      }
      return;
    }
    if (m.type === 'user') {
      const c = m.message && m.message.content;
      if (!Array.isArray(c)) return;
      for (const b of c) if (b.type === 'tool_result')
        this.emit({ k: 'ergebnis', id: b.tool_use_id, text: kurz(ergebnisText(b.content), 4000), fehler: !!b.is_error, agent: m.parent_tool_use_id || null });
      return;
    }
    if (m.type === 'result') {
      const total = m.total_cost_usd || 0;
      const delta = total >= this.prozessKosten ? total - this.prozessKosten : total;
      this.prozessKosten = total;
      const konto = this.konto || 'abo';
      kostenBuchen(konto, delta);
      this.kosten[konto] = Math.round((this.kosten[konto] + delta) * 10000) / 10000;
      const text = m.result || (m.errors || []).join('\n');
      if (m.is_error && this.konto === 'abo' && LIMIT_RE.test(text || '')) this.limitTreffer = true;
      if (this.limitTreffer) {
        if (einstellungen().konto === 'auto') { this.beenden('Abo-Limit'); return; }
        this.info('Das Abo ist im Limit. Abo ist von Hand erzwungen, deshalb kein Wechsel auf den API-Key.', 'warn', { aktion: 'konto' });
        this.limitTreffer = false;
      }
      if (m.subtype === 'error_max_budget_usd') this.info('Chat-Budget erreicht, die Runde wurde angehalten.', 'fehler', { aktion: 'budget' });
      else if (m.is_error && m.subtype !== 'success') this.info(`Runde mit Fehler beendet (${m.subtype})${text ? ': ' + text.slice(0, 300) : ''}`, 'fehler');
      this.emit({ k: 'ende', kosten: delta, konto, dauer: m.duration_ms, fehler: !!m.is_error, runden: m.num_turns });
      this.setStatus(this.offen.size ? 'wartet' : 'bereit');
      speichereListe();
    }
  }

  // Abo im Limit: neu starten mit API-Key und die letzte Eingabe wiederholen (nur einmal je Eingabe)
  limitUmschalten() {
    this.limitTreffer = false;
    const e = einstellungen();
    if (e.konto !== 'auto') return;
    if (!aboGesperrt()) aboSetzen({ gesperrtBis: Math.floor(Date.now() / 1000) + ABO_PROBE_MIN * 60 });
    const bis = abo.gesperrtBis ? new Date(abo.gesperrtBis * 1000).toLocaleString('de-DE', { weekday: 'short', hour: '2-digit', minute: '2-digit' }) : '?';
    if (!this.eingabe || this.eingabe.wiederholt) {
      this.info(`Abo im Limit (frei ab ${bis}). Die nächste Eingabe läuft über den API-Key.`, 'api');
      return this.setStatus('bereit');
    }
    this.info(`Abo im Limit (frei ab ${bis}). Wechsel auf den API-Key, die letzte Eingabe wird wiederholt.`, 'api');
    this.senden(this.eingabe.text, this.eingabe.bilder, { wiederholung: true }).catch(err => this.info(String(err), 'fehler'));
  }

  // ---------------------------------------------------------------- Rechte und Rückfragen
  erlaubnis(name, input, o) {
    return new Promise(resolve => {
      const req = crypto.randomUUID();
      let art = 'erlaubnis', text;
      if (name === 'AskUserQuestion') { art = 'frage'; text = (input.questions || []).map(q => q.question).join(' / '); }
      else if (name === 'ExitPlanMode') { art = 'plan'; text = 'Plan zur Freigabe'; }
      else text = o.title || `${name}: ${werkzeugKurz(name, input)}`;
      const w = { resolve, art, name, input, vorschlaege: o.suggestions || [], seit: Date.now(), text };
      this.offen.set(req, w);
      const ev = { k: art, req, name, text };
      if (art === 'frage') ev.fragen = input.questions || [];
      else if (art === 'plan') ev.plan = input.plan || '';
      else Object.assign(ev, { input: kurz(input, 3000), kurz: werkzeugKurz(name, input), grund: o.decisionReason || null, beschreibung: o.description || null,
                                immer: !!(o.suggestions && o.suggestions.length) && !o.suppressAlwaysAllowRule, datei: input.file_path || null, roh: diffDaten(name, input) });
      this.emit(ev);
      this.setStatus('wartet');
      o.signal && o.signal.addEventListener('abort', () => this.beantworten(req, { entscheidung: 'nein', text: 'abgebrochen', still: true }));
    });
  }

  beantworten(req, a) {
    const w = this.offen.get(req);
    if (!w) return false;
    this.offen.delete(req);
    let r, anzeige;
    if (w.art === 'frage') {
      if (a.entscheidung === 'nein') { r = { behavior: 'deny', message: a.text || 'Der Nutzer hat die Frage übersprungen.' }; anzeige = 'übersprungen'; }
      else { r = { behavior: 'allow', updatedInput: { ...w.input, answers: a.antworten || {} } }; anzeige = Object.values(a.antworten || {}).join(' · '); }
    } else if (w.art === 'plan') {
      if (a.entscheidung === 'nein') { r = { behavior: 'deny', message: a.text || 'Plan abgelehnt. Bitte überarbeiten.' }; anzeige = 'abgelehnt' + (a.text ? ': ' + a.text : ''); }
      else {
        r = { behavior: 'allow', updatedInput: w.input };
        anzeige = 'angenommen';
        const modus = a.modus || 'acceptEdits';
        setTimeout(() => this.einstellen({ modus }), 50);
      }
    } else if (a.entscheidung === 'nein') {
      r = a.text ? { behavior: 'deny', message: a.text } : { behavior: 'deny', message: 'Der Nutzer hat abgelehnt.', interrupt: true };
      anzeige = 'abgelehnt' + (a.text ? ': ' + a.text : '');
    } else {
      r = { behavior: 'allow', updatedInput: w.input };
      if (a.entscheidung === 'immer' && w.vorschlaege.length) { r.updatedPermissions = w.vorschlaege; anzeige = 'immer erlaubt'; } else anzeige = 'erlaubt';
    }
    if (a.quelle) anzeige += ` (${a.quelle})`;
    w.resolve(r);
    if (!a.still) this.emit({ k: 'erledigt', req, text: anzeige });
    else this.emit({ k: 'erledigt', req, text: 'abgebrochen' });
    for (const [t, v] of telegramOffen) if (v.req === req) telegramOffen.delete(t);
    if (this.status === 'wartet' && !this.offen.size) this.setStatus(this.q ? 'laeuft' : 'bereit');
    else this.zustand();
    return true;
  }

  alleAblehnen(grund) {
    for (const req of [...this.offen.keys()]) this.beantworten(req, { entscheidung: 'nein', text: grund, still: true });
  }

  async stoppen() {
    this.alleAblehnen('Vom Nutzer gestoppt');
    if (this.q) { try { await this.q.interrupt(); } catch {} }
    this.info('Gestoppt.', 'info');
  }

  async einstellen({ modell, modus, effort }) {
    if (modell && modell !== this.modell) { this.modell = modell; if (this.q) await this.q.setModel(modell).catch(e => this.info('Modellwechsel: ' + e.message, 'warn')); this.info(`Modell: ${modell}`); }
    if (modus && modus !== this.modus) { this.modus = modus; if (this.q) await this.q.setPermissionMode(modus).catch(e => this.info('Moduswechsel: ' + e.message, 'warn')); this.info(`Rechte-Modus: ${MODUS_TEXT[modus] || modus}`); }
    if (effort !== undefined && (effort || null) !== this.effort) {
      this.effort = effort || null;
      if (this.q) await this.q.applyFlagSettings({ effortLevel: this.effort }).catch(e => this.info('Effort: ' + e.message, 'warn'));
      this.info(`Effort: ${this.effort || 'Standard'}`);
    }
    speichereListe(); this.zustand();
  }
}

export const MODUS_TEXT = { default: 'Nachfragen', acceptEdits: 'Edits automatisch', plan: 'Plan', auto: 'Auto', bypassPermissions: 'Ohne Rückfrage' };
const budgetSchluessel = e => `${e.budgetAufgehoben}|${e.budgetUsd}`;

// Für den Diff in VS Code: alt/neu bei Edit, neuer Inhalt bei Write
function diffDaten(name, inp) {
  if (!inp) return null;
  if (name === 'Edit' && inp.file_path) return { art: 'edit', datei: inp.file_path, alt: kurz(inp.old_string || '', 200000), neu: kurz(inp.new_string || '', 200000), alle: !!inp.replace_all };
  if (name === 'Write' && inp.file_path) return { art: 'write', datei: inp.file_path, neu: kurz(inp.content || '', 400000) };
  return null;
}

// ------------------------------------------------------------------ Übersicht, Melden

const beobachter = new Set();   // SSE /chat/ereignisse: Status aller Sitzungen (für Benachrichtigungen, Seitenleiste)
export function status() {
  const e = einstellungen();
  return {
    einstellungen: { ...e }, abo: { ...abo, gesperrt: aboGesperrt() }, kosten: kostenStand(), keyVorhanden: !!apiKey(),
    budgetRest: budgetRest(e) === Infinity ? null : budgetRest(e), wunschKonto: wunschKonto(e),
    sitzungen: [...sitzungen.values()].sort((a, b) => b.aktiv - a.aktiv).map(s => s.meta()),
  };
}
let meldenTimer = null;
function alleMelden() {
  if (meldenTimer) return;
  meldenTimer = setTimeout(() => {
    meldenTimer = null;
    const z = `data: ${JSON.stringify(status())}\n\n`;
    for (const c of beobachter) c.write(z);
  }, 150);
}

// ------------------------------------------------------------------ Telegram (über den Host-Bot)
// Wartet eine Rückfrage länger als telegramNachMin, geht eine Nachricht mit Knöpfen an den Host-Bot. Der Bot legt
// gedrückte Knöpfe in claude_chat.antworten.jsonl ab, die der Chat-Host hier einliest.

function telegramSenden(eintrag) {
  return new Promise(res => {
    const p = spawn('sudo', ['-n', '-u', 'agent', '/usr/bin/tee', '-a', path.join(FLOW_CHAT, `${TELEGRAM_BOT}.eingang.jsonl`)], { stdio: ['pipe', 'ignore', 'pipe'] });
    let err = '';
    p.stderr.on('data', d => err += d);
    p.on('close', c => { if (c) protokoll('Telegram: ' + err.slice(0, 200)); res(!c); });
    p.on('error', e => { protokoll('Telegram: ' + e.message); res(false); });
    p.stdin.end(JSON.stringify(eintrag) + '\n');
  });
}

export function telegramNachricht(s, req, w) {
  const token = crypto.randomBytes(5).toString('hex');
  const ort = path.basename(s.cwd);
  let text = `💬 <b>Claude-Chat wartet</b> · ${htmlEsc(s.titel || 'Sitzung')} <i>(${htmlEsc(ort)})</i>\n`, knoepfe;
  const k = (t, wahl) => ({ text: t, data: `cc|${token}|${wahl}` });
  if (w.art === 'frage') {
    const q = (w.input.questions || [])[0] || {};
    text += `\n${htmlEsc(q.question || '')}`;
    if ((w.input.questions || []).length === 1 && !q.multiSelect) {
      knoepfe = (q.options || []).map((o, i) => [k(`${i + 1}. ${o.label}`.slice(0, 60), String(i))]);
      text += '\n' + (q.options || []).map((o, i) => `${i + 1}. <b>${htmlEsc(o.label)}</b> – ${htmlEsc(o.description || '')}`).join('\n');
    } else text += '\n\n<i>Mehrere Fragen bzw. Mehrfachauswahl: bitte im VS-Code-Chat antworten.</i>';
  } else if (w.art === 'plan') {
    text += `\nPlan zur Freigabe:\n${htmlEsc(kurz(w.input.plan || '', 1500))}`;
    knoepfe = [[k('✅ Annehmen', 'ja'), k('✖️ Ablehnen', 'nein')]];
  } else {
    text += `\n${htmlEsc(w.text)}\n<code>${htmlEsc(kurz(werkzeugKurz(w.name, w.input), 400))}</code>`;
    knoepfe = [[k('✅ Erlauben', 'ja'), k('✖️ Ablehnen', 'nein')]];
  }
  telegramOffen.set(token, { sid: s.id, req, art: w.art });
  return { art: 'claude_chat', text, knoepfe: knoepfe || [] };
}

// Nur melden, wenn der ausgerollte Bot Chat-Meldungen kennt. Ein älterer Bot würde sie als normale VS-Code-Eingabe
// an den Koordinator geben.
let botKann = { t: 0, ja: false };
function botKannChat() {
  if (Date.now() - botKann.t < 5 * 60000) return botKann.ja;
  let ja = false;
  try { ja = fs.readFileSync(path.join(FLOW_CHAT, '..', '..', 'bot.py'), 'utf8').includes('def claude_chat_melden'); } catch {}
  botKann = { t: Date.now(), ja };
  return ja;
}

function telegramPruefen() {
  const e = einstellungen();
  if (!e.telegram || !fs.existsSync(path.join(FLOW_CHAT, `${TELEGRAM_BOT}.jsonl`))) return;
  if (![...sitzungen.values()].some(s => s.offen.size) || !botKannChat()) return;
  for (const s of sitzungen.values()) for (const [req, w] of s.offen) {
    if (w.telegram || Date.now() - w.seit < e.telegramNachMin * 60000) continue;
    w.telegram = true;
    telegramSenden(telegramNachricht(s, req, w)).then(ok => ok && s.info('Rückfrage zusätzlich per Telegram gemeldet.', 'info'));
  }
}

let antwortOffset = null;
export function telegramAntwort(a) {
  const t = telegramOffen.get(a.token);
  if (!t) return false;
  const s = sitzungen.get(t.sid), w = s && s.offen.get(t.req);
  if (!w) { telegramOffen.delete(a.token); return false; }
  if (w.art === 'frage') {
    const q = w.input.questions[0], o = q.options[Number(a.wahl)];
    if (!o) return false;
    return s.beantworten(t.req, { entscheidung: 'ja', antworten: { [q.question]: o.label }, quelle: 'Telegram' });
  }
  return s.beantworten(t.req, { entscheidung: a.wahl === 'ja' ? 'ja' : 'nein', quelle: 'Telegram' });
}
function telegramAntwortenLesen() {
  const p = path.join(FLOW_CHAT, 'claude_chat.antworten.jsonl');
  let st;
  try { st = fs.statSync(p); } catch { return; }
  if (antwortOffset === null || st.size < antwortOffset) { antwortOffset = st.size; return; }   // beim Start nur Neues
  if (st.size === antwortOffset) return;
  const fd = fs.openSync(p, 'r'), buf = Buffer.alloc(st.size - antwortOffset);
  fs.readSync(fd, buf, 0, buf.length, antwortOffset); fs.closeSync(fd);
  const text = buf.toString('utf8'), ende = text.lastIndexOf('\n');
  if (ende < 0) return;
  antwortOffset += Buffer.byteLength(text.slice(0, ende + 1));
  for (const z of text.slice(0, ende).split('\n')) { try { telegramAntwort(JSON.parse(z)); } catch {} }
}

// ------------------------------------------------------------------ Dateien für @-Erwähnungen

const dateiCache = new Map();
function dateien(cwd) {
  const c = dateiCache.get(cwd);
  if (c && Date.now() - c.t < 60000) return Promise.resolve(c.l);
  return new Promise(res => execFile('git', ['ls-files', '--cached', '--others', '--exclude-standard'], { cwd, maxBuffer: 32 << 20, timeout: 8000 }, (err, out) => {
    let l = err ? [] : out.split('\n').filter(Boolean);
    if (err) {
      const walk = (d, rel, tiefe) => { if (l.length > 20000 || tiefe > 6) return; let ein = []; try { ein = fs.readdirSync(d, { withFileTypes: true }); } catch { return; }
        for (const x of ein) { if (x.name.startsWith('.') || x.name === 'node_modules') continue; const r = rel ? rel + '/' + x.name : x.name;
          if (x.isDirectory()) walk(path.join(d, x.name), r, tiefe + 1); else l.push(r); } };
      walk(cwd, '', 0);
    }
    dateiCache.set(cwd, { t: Date.now(), l });
    res(l);
  }));
}

// ------------------------------------------------------------------ HTTP über Unix-Socket

function protokoll(t) { process.stdout.write(`${new Date().toISOString()} ${t}\n`); }

function json(res, obj, code = 200) {
  const b = JSON.stringify(obj);
  res.writeHead(code, { 'Content-Type': 'application/json; charset=utf-8', 'Content-Length': Buffer.byteLength(b) });
  res.end(b);
}
function body(req) {
  return new Promise((res, rej) => {
    let d = '', n = 0;
    req.on('data', c => { n += c.length; if (n > 30_000_000) { rej(new Error('zu groß')); req.destroy(); } else d += c; });
    req.on('end', () => { try { res(d ? JSON.parse(d) : {}); } catch (e) { rej(e); } });
  });
}
function sitzung(id) {
  const s = sitzungen.get(String(id || ''));
  if (!s) throw Object.assign(new Error('Sitzung nicht gefunden'), { code: 404 });
  return s;
}
function sse(res) {
  res.writeHead(200, { 'Content-Type': 'text/event-stream', 'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no' });
  const ping = setInterval(() => res.write(': ping\n\n'), 15000);
  return () => clearInterval(ping);
}

// Vorhandene Claude-Code-Sitzung (z. B. aus der Claude-Code-Extension, dort im Limit) in den Chat holen
async function einhaengen(id) {
  if (!/^[0-9a-f-]{36}$/.test(id)) throw new Error('ungültige Sitzung');
  const info = (await listSessions({ limit: 1000 })).find(x => x.sessionId === id);
  if (!info) throw Object.assign(new Error('Sitzung nicht gefunden'), { code: 404 });
  const s = new Sitzung({ id, cwd: info.cwd, titel: info.customTitle || info.summary || '', gestartet: true });
  sitzungen.set(id, s); speichereListe(); alleMelden();
  return s;
}

const MODELLE = ['opus', 'sonnet', 'haiku'];
const MODI = Object.keys(MODUS_TEXT);
const EFFORTS = ['low', 'medium', 'high', 'xhigh', 'max'];

async function route(req, res) {
  const url = new URL(req.url, 'http://chat');
  const p = url.pathname.replace(/^\/chat/, '');
  const q = Object.fromEntries(url.searchParams);
  if (req.method === 'GET') {
    if (p === '/status') return json(res, status());
    if (p === '/ereignisse') {
      const stop = sse(res);
      beobachter.add(res); res.write(`data: ${JSON.stringify(status())}\n\n`);
      req.on('close', () => { stop(); beobachter.delete(res); });
      return;
    }
    if (p === '/stream') {
      if (!sitzungen.has(String(q.id || ''))) await einhaengen(String(q.id || ''));   // z. B. Tab nach Neuladen, Sitzung war geschlossen
      const s = sitzung(q.id);
      await s.verlaufLaden();
      const stop = sse(res);
      const ab = Number(q.ab || 0);
      res.write(`data: ${JSON.stringify({ k: 'meta', meta: s.meta(), optionen: { modelle: MODELLE, modi: MODUS_TEXT, efforts: EFFORTS } })}\n\n`);
      for (const e of s.events) if (e.seq > ab) res.write(`data: ${JSON.stringify(e)}\n\n`);
      res.write(`data: ${JSON.stringify({ k: 'bereit' })}\n\n`);
      s.clients.add(res);
      req.on('close', () => { stop(); s.clients.delete(res); });
      return;
    }
    if (p === '/verlauf') {
      const l = await listSessions({ limit: Math.min(Number(q.limit || 40), 200) });
      return json(res, l.filter(x => !x.archived).map(x => ({ id: x.sessionId, titel: x.customTitle || x.summary || x.firstPrompt || x.sessionId,
        cwd: x.cwd, geaendert: x.lastModified, groesse: x.fileSize, offen: sitzungen.has(x.sessionId) })));
    }
    if (p === '/befehle') {
      const s = sitzung(q.id);
      let l = s.befehle.map(n => ({ name: typeof n === 'string' ? n : n.name, description: '' }));
      if (s.q) { try { l = await s.q.supportedCommands(); } catch {} }
      return json(res, l);
    }
    if (p === '/dateien') {
      const s = sitzung(q.id), such = String(q.q || '').toLowerCase();
      const l = await dateien(s.cwd);
      const treffer = such ? l.filter(f => f.toLowerCase().includes(such)).sort((a, b) => a.length - b.length) : l;
      return json(res, treffer.slice(0, 40));
    }
    return json(res, { fehler: 'unbekannt' }, 404);
  }
  if (req.method !== 'POST') return json(res, { fehler: 'Methode' }, 405);
  const d = await body(req);
  if (p === '/neu') {
    const cwd = path.resolve(expand(String(d.cwd || os.homedir())));
    if (!fs.existsSync(cwd) || !fs.statSync(cwd).isDirectory()) throw new Error('Ordner nicht gefunden: ' + cwd);
    const s = new Sitzung({ cwd, modell: MODELLE.includes(d.modell) ? d.modell : undefined, modus: MODI.includes(d.modus) ? d.modus : undefined });
    sitzungen.set(s.id, s); speichereListe(); alleMelden();
    return json(res, { ok: true, id: s.id });
  }
  if (p === '/oeffnen') {
    const id = String(d.id || '');
    if (!sitzungen.has(id)) await einhaengen(id);
    return json(res, { ok: true, id });
  }
  if (p === '/senden') {
    const s = sitzung(d.id);
    const text = String(d.text || '').slice(0, 200000);
    const bilder = (Array.isArray(d.bilder) ? d.bilder : []).slice(0, 8)
      .filter(b => /^image\/(png|jpeg|gif|webp)$/.test(b.media_type) && typeof b.data === 'string');
    if (!text.trim() && !bilder.length) throw new Error('leer');
    await s.senden(text, bilder);
    return json(res, { ok: true });
  }
  if (p === '/antwort') return json(res, { ok: sitzung(d.id).beantworten(String(d.req), { entscheidung: d.entscheidung, text: d.text ? String(d.text).slice(0, 4000) : '', antworten: d.antworten, modus: MODI.includes(d.modus) ? d.modus : undefined }) });
  if (p === '/stopp') { await sitzung(d.id).stoppen(); return json(res, { ok: true }); }
  if (p === '/einstellen') {
    const s = sitzung(d.id);
    await s.einstellen({ modell: MODELLE.includes(d.modell) || /^claude-/.test(d.modell || '') ? d.modell : undefined,
                         modus: MODI.includes(d.modus) ? d.modus : undefined, effort: d.effort === undefined ? undefined : (EFFORTS.includes(d.effort) ? d.effort : null) });
    return json(res, { ok: true });
  }
  if (p === '/schliessen') {
    const s = sitzung(d.id);
    await s.beenden('Sitzung geschlossen');
    for (const c of s.clients) c.end();
    sitzungen.delete(s.id); speichereListe(); alleMelden();
    return json(res, { ok: true });
  }
  if (p === '/konto') {
    const e = lies('einstellungen.json', {});
    if (['auto', 'abo', 'api'].includes(d.konto)) e.konto = d.konto;
    if (d.budgetUsd !== undefined && Number(d.budgetUsd) > 0) e.budgetUsd = Number(d.budgetUsd);
    if (typeof d.budgetAufgehoben === 'boolean') e.budgetAufgehoben = d.budgetAufgehoben;
    if (typeof d.telegram === 'boolean') e.telegram = d.telegram;
    if (MODELLE.includes(d.modell)) e.modell = d.modell;
    if (MODI.includes(d.modus)) e.modus = d.modus;
    schreib('einstellungen.json', e);
    if (d.konto === 'abo') aboSetzen({ gesperrtBis: null });          // „Abo erzwingen“ heißt auch: Sperre vergessen
    alleMelden();
    for (const s of sitzungen.values()) s.zustand();
    return json(res, { ok: true, status: status() });
  }
  return json(res, { fehler: 'unbekannt' }, 404);
}

// Läuft schon ein Chat-Host (z. B. vom Dienst gestartet, während VS Code ebenfalls einen starten will)?
function laeuftSchon() {
  return new Promise(r => {
    const q = http.get({ socketPath: SOCKET, path: '/chat/status', timeout: 2000 }, x => { x.resume(); r(true); });
    q.on('error', () => r(false)); q.on('timeout', () => { q.destroy(); r(false); });
  });
}

export async function starteServer() {
  fs.mkdirSync(RUN, { recursive: true, mode: 0o700 });
  fs.chmodSync(RUN, 0o700);
  if (await laeuftSchon()) { protokoll('Chat-Host läuft bereits, dieser Start wird beendet.'); process.exit(0); }
  for (const d of lies('sitzungen.json', [])) if (d && d.id) sitzungen.set(d.id, new Sitzung(d));
  try { fs.unlinkSync(SOCKET); } catch {}
  if (process.env.CHAT_HOST_WEB !== '0') {
    const { starteWeb } = await import('./web.mjs');
    starteWeb({ port: Number(process.env.CHAT_HOST_WEB_PORT || 8790), datenDir: DATEN, socket: SOCKET });
  }
  const srv = http.createServer((req, res) => route(req, res).catch(e => json(res, { ok: false, fehler: String(e.message || e).slice(0, 400) }, e.code === 404 ? 404 : 200)));
  srv.listen(SOCKET, () => { fs.chmodSync(SOCKET, 0o600); protokoll(`Chat-Host läuft auf ${SOCKET}`); });
  setInterval(() => {
    for (const s of sitzungen.values())
      if (s.q && s.status === 'bereit' && !s.offen.size && Date.now() - s.aktiv > LEERLAUF_MIN * 60000) s.beenden('Leerlauf').then(() => s.zustand());
  }, 60000);
  setInterval(() => { try { telegramPruefen(); telegramAntwortenLesen(); } catch (e) { protokoll('Telegram: ' + e.message); } }, 5000);
  setInterval(alleMelden, 30000);   // Budget/Abo-Sperre laufen zeitlich ab
  const ende = async () => { for (const s of sitzungen.values()) await s.beenden('Chat-Host beendet'); process.exit(0); };
  process.on('SIGTERM', ende); process.on('SIGINT', ende);
  return srv;
}

if (process.argv[1] && fileURLToPath(import.meta.url) === path.resolve(process.argv[1])) starteServer();
