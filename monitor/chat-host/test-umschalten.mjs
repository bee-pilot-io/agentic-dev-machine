// Test: Abo-Limit → automatische Umschaltung auf API mit Wiederholung der letzten Eingabe
import { Sitzung, aboGesperrt, wunschKonto } from './server.mjs';
const s = new Sitzung({ cwd: '/tmp', modell: 'haiku', modus: 'default' });
const ev = []; s.emit = (e) => { ev.push(e); if (e.k !== 'delta' && e.k !== 'meta') console.log(JSON.stringify(e).slice(0, 200)); };
s.zustand = () => {};
let gesendet = [];
const orig = s.senden.bind(s);
s.senden = async (t, b, o) => { gesendet.push({ t, o }); return orig(t, b, o); };
s.starten = function (konto) { this.konto = konto; this.q = { interrupt() {} }; this.push = () => {}; this.eingabeEnde = () => {}; this.abbruch = new AbortController();
  this.lauf = Promise.resolve(); this.budgetStand = 'x'; console.log('START', konto); };
await s.senden('Bitte Fehler beheben');
console.log('konto vor Limit:', s.konto, 'wunsch', wunschKonto());
s.verarbeite({ type: 'rate_limit_event', rate_limit_info: { status: 'rejected', resetsAt: Math.floor(Date.now() / 1000) + 3600, rateLimitType: 'five_hour' } });
// beenden() simulieren wie der echte Lauf: finally ruft limitUmschalten
s.beenden = async function () { this.q = null; this.konto = null; this.limitTreffer && this.limitUmschalten(); };
s.verarbeite({ type: 'result', subtype: 'success', is_error: true, result: "You've hit your limit · resets 9am", total_cost_usd: 0 });
await new Promise(r => setTimeout(r, 200));
console.log('gesperrt:', aboGesperrt(), 'wunsch:', wunschKonto(), 'konto jetzt:', s.konto, 'Sendungen:', JSON.stringify(gesendet));
if (s.konto !== 'api' || gesendet.length !== 2 || !gesendet[1].o?.wiederholung) { console.log('FEHLGESCHLAGEN'); process.exit(1); }
console.log('OK');
process.exit(0);
