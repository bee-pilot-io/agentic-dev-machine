// Test: Telegram-Meldung einer wartenden Rückfrage und Antwort per Knopf (ohne echten Bot)
import { Sitzung, sitzungen, telegramNachricht, telegramAntwort } from './server.mjs';

const s = new Sitzung({ cwd: '/home/agent/work', titel: 'Fehler <beheben>' });
s.emit = () => {}; s.zustand = () => {};
sitzungen.set(s.id, s);
const pruefe = (b, t) => { if (!b) { console.log('FEHLGESCHLAGEN:', t); process.exit(1); } };

// 1. Rechte-Abfrage: Knöpfe Erlauben/Ablehnen, Titel HTML-escaped
const p1 = s.erlaubnis('Bash', { command: 'rm -rf build', description: 'Build löschen' }, { suggestions: [] });
let [req, w] = [...s.offen][0];
let e = telegramNachricht(s, req, w);
pruefe(e.art === 'claude_chat' && e.text.includes('Fehler &lt;beheben&gt;'), 'Text/Escaping');
const ja = e.knoepfe[0][0].data;
pruefe(/^cc\|[0-9a-f]{10}\|ja$/.test(ja), 'Knopfformat ' + ja);
pruefe(telegramAntwort({ token: ja.split('|')[1], wahl: 'ja' }), 'Antwort angenommen');
const r1 = await p1;
pruefe(r1.behavior === 'allow', 'erlaubt');
pruefe(!telegramAntwort({ token: ja.split('|')[1], wahl: 'nein' }), 'zweite Antwort ignoriert');

// 2. Rückfrage mit einer Frage: Knopf je Option, Antwort setzt answers
const p2 = s.erlaubnis('AskUserQuestion', { questions: [{ question: 'Welche Variante?', header: 'V', multiSelect: false,
  options: [{ label: 'Klein', description: 'a' }, { label: 'Groß', description: 'b' }] }] }, {});
[req, w] = [...s.offen][0];
e = telegramNachricht(s, req, w);
pruefe(e.knoepfe.length === 2 && e.knoepfe[1][0].data.endsWith('|1'), 'Optionsknöpfe');
telegramAntwort({ token: e.knoepfe[1][0].data.split('|')[1], wahl: '1' });
const r2 = await p2;
pruefe(r2.behavior === 'allow' && r2.updatedInput.answers['Welche Variante?'] === 'Groß', 'Antwort Groß ' + JSON.stringify(r2));

// 3. Mehrere Fragen: keine Knöpfe, Hinweis auf VS Code
s.erlaubnis('AskUserQuestion', { questions: [{ question: 'A?', options: [] }, { question: 'B?', options: [] }] }, {});
[req, w] = [...s.offen][0];
e = telegramNachricht(s, req, w);
pruefe(!e.knoepfe.length && e.text.includes('VS-Code-Chat'), 'mehrere Fragen');
console.log('OK');
process.exit(0);
