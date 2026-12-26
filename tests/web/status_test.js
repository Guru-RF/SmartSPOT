#!/usr/bin/env node
/* status_test.js — what the Control page says of the air, as web/app.js does it: the S-meter, whose over it is and where, and
   the list of what happened. For who is signed in (the WebSocket) and for a guest (the unit's read model).

     node tests/web/status_test.js

   All of app.js runs, with audio_test.js's stand-in for a browser: a clock that only moves when the test says so, no network. */
'use strict';
const { open, side, IN, HELLO, STATE } = require('./audio_test.js');

let checks = 0, failed = 0, what = '';
function ok(cond, text) { checks++; if (!cond) { failed++; if (failed <= 60) console.log(`FAIL [${what}] ${text}`); } return cond; }
function eq(got, want, text) { const a = JSON.stringify(got), b = JSON.stringify(want); return ok(a === b, `${text}: got ${a}, wanted ${b}`); }
const tests = [];
const T = (name, f) => tests.push([name, f]);

const lit = (B) => B.el('smeter').kids.filter(k => k.names.has('on')).length;      /* segments of the S-meter that are lit */
const smeter = (B) => [lit(B), B.el('smeterVal').textContent];
const NONE = [0, '—'];
const list = (B) => B.el('log').kids.map(k => k.innerHTML.replace(/<span class="t">[^<]*<\/span>/, '').replace(/<\/span><span[^>]*>/g, ': ').replace(/<[^>]*>/g, ''));
const heard = (B) => B.el('talker').textContent;
/* the squelch moves: the event, and from then on every reading of the sound says so too (as src/control.c does) */
function air(B, open, state) {
  B.H.in = side(IN, { carrier: open });
  B.ws().say({ type: 'tx', ts: 1, state: state || (open ? 'rx' : 'idle'), cos_open: open, rx_link: -1 });
}
const rssi = (B, v, open = v >= 0) => B.ws().say({ type: 'rssi', ts: 1, radio: 0, rssi: v, cos_open: open });

/* ---- the S-meter ---- */
T('the S-meter is lit by a reading of the carrier that is there, and goes out with it', async () => {
  const B = await open();
  eq(smeter(B), NONE, 'nothing is received');
  air(B, true); eq(smeter(B), NONE, 'a carrier, and no reading yet');
  rssi(B, 91); eq(smeter(B), [8, 'S8 · 91'], 'the first reading');
  await B.run(900); eq(smeter(B), [8, 'S8 · 91'], 'it stays while the carrier does');
  rssi(B, 100); eq(smeter(B), [13, 'S9+40 · 100'], 'a stronger one');
  air(B, false); eq(smeter(B), NONE, 'the squelch closed');
  rssi(B, 120, true); eq(smeter(B), NONE, 'an answer that was under way when it closed');
  await B.run(2000); eq(smeter(B), NONE, 'two seconds later');
  air(B, true); eq(smeter(B), NONE, 'the next carrier begins with the level of the one before');
  rssi(B, 82); eq(smeter(B), [3, 'S3 · 82'], 'its own');
  rssi(B, -1, false); eq(smeter(B), NONE, 'no reading any more');
  rssi(B, 83); eq(smeter(B), [3, 'S3 · 83'], 'the word of the close before, late: this carrier is there all the same');
  rssi(B, -1, true); eq(smeter(B), NONE, 'the module does not answer');
});

T('the same twice, in part, or of before: never a level without a carrier', async () => {
  const B = await open();
  const snap = (r) => { const s = STATE(); Object.assign(s.radio, r); B.ws().say(s); };
  snap({ cos_open: false, rssi: 120 }); eq(smeter(B), NONE, 'a snapshot with a level and no carrier');
  snap({ cos_open: false, rssi: 120 }); air(B, true); eq(smeter(B), NONE, 'the level of that snapshot is taken for the next carrier');
  air(B, true); rssi(B, 85); rssi(B, 85); air(B, true); eq(smeter(B), [4, 'S4 · 85'], 'said twice');
  air(B, false); air(B, false); eq(smeter(B), NONE, 'closed twice');
  air(B, true);
  for (const v of [undefined, null, '120', 300, -5, NaN, {}, true]) { B.ws().say({ type: 'rssi', cos_open: true, rssi: v }); eq(smeter(B), NONE, `a level of ${String(v)}`); }
  rssi(B, 90); B.ws().say({ type: 'tx', state: 'rx' }); eq(smeter(B), NONE, 'it does not say that there is a carrier');
});

T('this unit transmits: the receiver is not read', async () => {
  const B = await open();
  air(B, true); rssi(B, 95);
  air(B, false, 'tx'); rssi(B, 95, true);
  eq([smeter(B), B.el('engState').textContent], [NONE, 'TX'], 'while it transmits');
  await B.run(1000); air(B, false, 'idle');
  eq([smeter(B), B.el('engState').textContent], [NONE, 'IDLE'], 'after it');
});

T('no word of the hotspot any more: nothing of the air stays as if it were so now', async () => {
  let B = await open();
  B.ws().say({ type: 'talker', ts: 1, slot: 1, network: 'svxlink', target: 8, callsign: 'N0AAA', name: '', active: true });
  air(B, true); rssi(B, 100); ok(lit(B) > 0 && /N0AAA/.test(heard(B)), 'nothing to see');
  B.ws().close(); await B.run(5);
  eq([smeter(B), heard(B), B.el('engState').textContent], [NONE, '', '—'], 'the connection is gone');
  B = await open();
  air(B, true); rssi(B, 100);
  B.H.quiet = true; await B.run(1400);
  eq(smeter(B), NONE, 'the connection is there, and nothing came for 1.4 s');
  B.H.quiet = false; await B.run(2300); rssi(B, 100);
  ok(lit(B) > 0, 'it does not come back');
});

T('a reading of the sound that says there is no carrier counts too', async () => {
  const B = await open();
  air(B, true); rssi(B, 100);
  B.H.in = side(IN, { carrier: false }); await B.run(150);                  /* the event itself did not get here */
  eq(smeter(B), NONE, 'no carrier, says the reading');
});

/* ---- whose over it is, and where ---- */
const talk = (B, more) => B.ws().say(Object.assign({ type: 'talker', ts: 1, slot: 1, network: 'svxlink', target: 9990, callsign: 'N0AAA', name: '', active: true }, more));
T('who talks is told with the network and the number it is for, or without one when that is not known', async () => {
  const B = await open();
  B.ws().say(Object.assign(STATE(), { links: [{ slot: 1, network: 'svxlink', label: 'made up', connected: true, default_tg: 9990, active_tg: 9990, monitor: [] }, { slot: 2, network: 'brandmeister', label: '', connected: true, default_tg: 206, active_tg: 206, monitor: [] },
    { slot: 4, network: 'dstar', label: '', connected: true, default_tg: 2, active_tg: 2, monitor: [], modules: [{ letter: 'A', code: 1 }, { letter: 'C', code: 3 }] }] }));
  B.ws().say({ type: 'select', ts: 1, slot: 2, network: 'brandmeister', target: 206, label: '', locked: true, source: 'api' });
  talk(B); eq([list(B)[0], heard(B)], ['talker: svxlink TG 9990 N0AAA', '▶ N0AAA · svxlink TG 9990'], 'somewhere else than what is selected');
  talk(B, { slot: 2, network: 'brandmeister', target: 206, callsign: 'N0BBB', name: 'Bob' });
  eq([list(B)[0], heard(B)], ['talker: brandmeister TG 206 N0BBB (Bob)', '▶ N0BBB · Bob'], 'where the selection is');
  const not = (m) => { const x = Object.assign({ type: 'talker', ts: 1, slot: 1, network: 'svxlink', callsign: 'N0AAA', name: '', active: true }, m); B.ws().say(x); };
  not({}); eq([list(B)[0], heard(B)], ['talker: svxlink N0AAA', '▶ N0AAA · svxlink'], 'which TG it is for is not known');
  not({ callsign: '' }); eq([list(B)[0], heard(B)], ['talker: svxlink', '▶ svxlink'], 'nor who it is');
  not({ callsign: '', target: 9990 }); eq(heard(B), '▶ svxlink TG 9990', 'who it is is not known');
  for (const [m, want] of [[{ slot: 3, network: 'allstar', target: 1999 }, 'allstar node 1999'], [{ slot: 4, network: 'dstar', target: 3 }, 'dstar module C'],
    [{ slot: 5, network: 'echolink', target: 9999 }, 'echolink node 9999'], [{ slot: 6, network: 'fusion', target: 21 }, 'fusion DG-ID 21'], [{ slot: 4, network: 'dstar', target: 77 }, 'dstar module 77']]) {
    talk(B, m); eq([list(B)[0], heard(B)], [`talker: ${want} N0AAA`, `▶ N0AAA · ${want}`], want);
  }
  B.ws().say({ type: 'talker', ts: 1, slot: 1, network: 'svxlink', target: 9990, callsign: '', name: '', active: false });
  eq([list(B)[0], heard(B)], ['talker: stop', ''], 'it is over');
  ok(!/undefined|NaN|null|TG 0/.test(list(B).join(' ')), 'nonsense in the list: ' + list(B).join(' | '));
});

/* ---- the station that is heard on the radio here ---- */
const station = (more) => Object.assign({ decode: true, call: 'ON4XXX', radio: 'PortaRF', type: 1, firmware: '1.2.3', power_w: 5, frames: 1, level_db: -30.2, total_frames: 17 }, more);
const NOBODY = station({ call: '', radio: '', type: 0, firmware: '', power_w: 0, frames: 0, level_db: 0 });
const OFF = Object.assign({}, NOBODY, { decode: false, total_frames: 0 });      /* what the hotspot program says with [subaudio] input = false */
const says = (B) => B.el('stationHeard').hidden ? null : [B.el('stationWho').textContent, B.el('stationWhere').hidden ? null : B.el('stationWhere').textContent, B.el('stationWhere').hidden ? null : B.el('stationWhere').href];
T('the station that is heard: what its own frame says, for as long as the squelch is open, and nothing without one', async () => {
  const B = await open();
  const snap = (st, open = true) => { const s = Object.assign(STATE(), st ? { station: st } : {}); s.radio.cos_open = open; s.engine.state = open ? 'rx' : 'idle'; B.ws().say(s); };
  eq(says(B), null, 'a hotspot program that knows nothing of it');
  snap(OFF); eq(says(B), null, 'input = false: the hotspot does not listen, and no station is shown');
  snap(NOBODY); eq(says(B), null, 'a carrier, and nobody has said who it is');
  snap(station()); eq(says(B), ['ON4XXX — PortaRF fw 1.2.3, 5 W · level −30 dBFS · 1 frame', null, null], 'the station line');
  snap(station({ frames: 2, position: { lat: 51.21944, lon: 2.89721, ambiguity: 0, heard: 1773490014 } }));
  eq(says(B), ['ON4XXX — PortaRF fw 1.2.3, 5 W · level −30 dBFS · 2 frames ·', '51.21944 N, 2.89721 E', 'https://www.openstreetmap.org/?mlat=51.21944&mlon=2.89721#map=15/51.21944/2.89721'], 'and where it is');
  for (const [position, text, url] of [
    [{ lat: -33.9249, lon: 18.42409, ambiguity: 2 }, '33.92 S, 18.42 E', '?mlat=-33.92&mlon=18.42#map=12/-33.92/18.42'],
    [{ lat: 40.7128, lon: -74.00601, ambiguity: 1 }, '40.713 N, 74.006 W', '?mlat=40.713&mlon=-74.006#map=14/40.713/-74.006'],
    [{ lat: 40.7128, lon: -74.00601, ambiguity: 3 }, '40.7 N, 74.0 W', '?mlat=40.7&mlon=-74.0#map=9/40.7/-74.0'],
    [{ lat: -0.3, lon: 0.4, ambiguity: 4 }, '0 N, 0 E', '?mlat=-0&mlon=0#map=6/-0/0']]) {
    snap(station({ position })); eq(says(B).slice(1), [text, 'https://www.openstreetmap.org/' + url], `less of it: ${position.ambiguity}`);
  }
  snap(station({ radio: '', type: 240, firmware: '0.9.0', power_w: 0 })); eq(says(B), ['ON4XXX — type 240 fw 0.9.0 · level −30 dBFS · 1 frame', null, null], 'a radio without a name, no power, and no place any more');
  snap(station({ radio: '', type: 0, firmware: '', power_w: 0.5 })); eq(says(B)[0], 'ON4XXX — 0.5 W · level −30 dBFS · 1 frame', 'its power alone');
  snap(station({ radio: '', type: 0, firmware: '', power_w: 0 })); eq(says(B)[0], 'ON4XXX · level −30 dBFS · 1 frame', 'its callsign alone');
  B.ws().say({ type: 'talker', ts: 1, slot: 1, network: 'svxlink', target: 8, callsign: 'N0AAA', name: '', active: true });
  eq([says(B)[0], heard(B)], ['ON4XXX · level −30 dBFS · 1 frame', '▶ N0AAA'], 'beside who talks on a link');
  air(B, false); eq(says(B), null, 'the squelch closed');
  air(B, true); eq(says(B), null, 'the next carrier is not that station until it is said');
  snap(station({ call: 'ON6URE/P' })); eq(says(B)[0].split(' ')[0], 'ON6URE/P', 'another one');
  snap(NOBODY); eq(says(B), null, 'opened again before this page saw it closed');
  snap(station(), false); eq(says(B), null, 'the rest of an over: the squelch is closed');
  snap(station()); B.ws().close(); await B.run(5); eq(says(B), null, 'the connection is gone');
});

T('a guest sees the station too, and not longer than the carrier is there', async () => {
  const st = STATE(); let now;
  const B = await open({ session: 401, reply: {
    '/dashboard/meter': () => [200, Object.assign({ v: 1, seq: 1, in: null, out: null }, now ? { now } : {}), 20],
    '/dashboard/monitor': () => [200, { v: 1, ok: true, seq: 0, hello: HELLO, state: JSON.parse(JSON.stringify(st)), events: [] }, 20] } });
  const set = (o, station) => { Object.assign(st.radio, { cos_open: o, rssi: -1 }); st.engine.state = o ? 'rx' : 'idle'; st.station = station; now = { state: st.engine.state, cos_open: o, rssi: -1 }; };
  set(true, station({ position: { lat: 51.21944, lon: 2.89721, ambiguity: 0, heard: 5 } })); await B.run(1600);
  eq(says(B).slice(0, 2), ['ON4XXX — PortaRF fw 1.2.3, 5 W · level −30 dBFS · 1 frame ·', '51.21944 N, 2.89721 E'], 'the station line');
  set(false, NOBODY); await B.run(450); eq(says(B), null, 'gone half a second after the squelch closed');
  set(true, NOBODY); await B.run(1600); eq(says(B), null, 'the next one says nothing');
  set(true, OFF); await B.run(1600); eq(says(B), null, 'input = false: no station is shown');
});

T('where a station is, is a link and nothing else: a new tab, and no word of this page to it; no map, picture or script of elsewhere', async () => {
  const web = (f) => require('fs').readFileSync(require('path').join(process.env.WEB_DIR || require('path').join(__dirname, '../../web'), f), 'utf8');
  const html = web('index.html'), block = (t, a) => t.split(a);
  const h = block(html, '<!-- station-heard -->'), j = block(web('app.js'), '/* station-heard */');
  eq([h.length, j.length], [3, 3], 'one block in each file, between its two marks');
  ok(/<a id="stationWhere" target="_blank" rel="noopener noreferrer" hidden><\/a>/.test(h[1]), 'the link: ' + h[1]);
  ok(!/<(img|script|iframe|link|object|embed|video|audio|source)\b|\bsrc=/i.test(h[1]), 'something that is loaded: ' + h[1]);
  ok(!/innerHTML|fetch\(|createElement|\.src\b|import\b|XMLHttpRequest|new Image/.test(j[1]), 'text and an address, and nothing that is loaded: ' + j[1]);
  ok(![...html.matchAll(/<(?:script|img|iframe|link|object|embed)\b[^>]*(?:src|href)="([^"]*)"/g)].some(m => /^(https?:)?\/\//.test(m[1])), 'the page itself loads something from elsewhere');
});

/* ---- who talks on BrandMeister ---- */
T('who talks on BrandMeister: what the station says it is, else its callsign and name, else its DMR id; on the line of its over', async () => {
  const B = await open();
  B.ws().say(Object.assign(STATE(), { links: [{ slot: 1, network: 'svxlink', label: '', connected: true, default_tg: 9990, active_tg: 9990, monitor: [] }, { slot: 2, network: 'brandmeister', label: '', connected: true, default_tg: 206, active_tg: 206, monitor: [] }] }));
  B.ws().say({ type: 'select', ts: 1, slot: 1, network: 'svxlink', target: 9990, label: '', locked: true, source: 'api' });
  const bm = (more) => B.ws().say(Object.assign({ type: 'talker', ts: 1, slot: 2, network: 'brandmeister', target: 206, callsign: '', name: '', dmr_id: 2060001, active: true }, more));
  const rows = () => B.el('log').kids.length;
  bm();
  eq([list(B)[0], heard(B)], ['talker: brandmeister TG 206 DMR ID 2060001', '▶ DMR ID 2060001 · brandmeister TG 206'], 'nothing but its DMR id');
  bm({ callsign: 'N0BBB', name: 'Bob' });
  eq([list(B)[0], heard(B)], ['talker: brandmeister TG 206 N0BBB (Bob)', '▶ N0BBB · Bob · brandmeister TG 206'], 'what the RadioID file has for it');
  const n = rows();
  bm({ callsign: 'N0BBB', name: 'Bob', alias: 'N0BBB Bob in Gent', update: true });
  eq([rows(), list(B)[0], heard(B)], [n, 'talker: brandmeister TG 206 N0BBB Bob in Gent', '▶ N0BBB Bob in Gent · brandmeister TG 206'], 'what it says it is, later in its over: on the same line');
  bm({ callsign: 'N0BBB', name: 'Bob', update: true });
  eq([rows(), list(B)[0], heard(B)], [n, 'talker: brandmeister TG 206 N0BBB (Bob)', '▶ N0BBB · Bob · brandmeister TG 206'], 'taken back');
  talk(B, { update: true });
  eq([rows(), list(B)[0]], [n + 1, 'talker: svxlink TG 9990 N0AAA'], 'more of another over is no more of this one: a line of its own');
  bm({ callsign: 'N0BBB', alias: 'N0BBB Bob in Gent', update: true });
  eq([rows(), list(B)[0], list(B)[1]], [n + 2, 'talker: brandmeister TG 206 N0BBB Bob in Gent', 'talker: svxlink TG 9990 N0AAA'], '... nor the other way round');
  B.ws().say({ type: 'talker', ts: 1, slot: 2, network: 'brandmeister', target: 206, callsign: '', name: '', active: false });
  bm({ alias: 'late', update: true });
  eq([rows(), list(B)[0], list(B)[1]], [n + 4, 'talker: brandmeister TG 206 late', 'talker: stop'], 'after the end of its over: a line of its own');
  bm({ alias: '<img src=x onerror=alert(1)> & "Bé"' });
  const html = B.el('log').kids[0].innerHTML;
  ok(html.includes('&lt;img src=x onerror=alert(1)&gt; &amp; &quot;Bé&quot;') && !html.includes('<img'), 'as text: ' + html);
  eq(heard(B), '▶ <img src=x onerror=alert(1)> & "Bé" · brandmeister TG 206', 'as text, above');
  bm({ alias: '<b>x</b>', update: true });
  ok(B.el('log').kids[0].innerHTML.includes('&lt;b&gt;x&lt;/b&gt;') && !B.el('log').kids[0].innerHTML.includes('<b>'), 'as text on the same line too: ' + B.el('log').kids[0].innerHTML);
  ok(!/undefined|NaN|null|TG 0/.test(list(B).join(' ')), 'nonsense in the list: ' + list(B).join(' | '));
});

T('a guest: what the station says it is, on the line of its over', async () => {
  const st = STATE(); let events = [], seq = 0;
  const B = await open({ session: 401, reply: {
    '/dashboard/meter': () => [200, { v: 1, seq: 1, in: null, out: null }, 20],
    '/dashboard/monitor': () => [200, { v: 1, ok: true, seq, hello: HELLO, state: JSON.parse(JSON.stringify(st)), events }, 20] } });
  const bm = { type: 'talker', slot: 2, network: 'brandmeister', target: 206, callsign: 'N0BBB', name: 'Bob', dmr_id: 2060001, active: true };
  st.talker = Object.assign({}, bm, { alias: 'N0BBB Bob in Gent' });
  delete st.talker.type;
  events = [Object.assign({ seq: 1, ts: 5 }, bm), Object.assign({ seq: 2, ts: 6, alias: 'N0BBB Bob in Gent', update: true }, bm)]; seq = 2;
  await B.run(1600);
  eq(list(B).filter(x => x.startsWith('talker')), ['talker: brandmeister TG 206 N0BBB Bob in Gent'], 'one line, with who it said it is');
  ok(heard(B).startsWith('▶ N0BBB Bob in Gent'), 'above: ' + heard(B));
});

T('an over says where it was, too', async () => {
  const B = await open();
  const over = (m) => { B.ws().say(Object.assign({ type: 'over', ts: 1, dir: 'in', slot: 1, network: 'svxlink', target: 9990, seconds: 5.0 }, m)); return list(B)[0]; };
  eq(over({}), 'over: in 5s · svxlink TG 9990', 'what came in');
  eq(over({ dir: 'out', slot: 2, network: 'brandmeister', target: 206, seconds: 6.6 }), 'over: out 6.6s · brandmeister TG 206', 'what went out');
  eq(over({ target: undefined }), 'over: in 5s · svxlink', 'the number is not known');
  eq(over({ slot: 3, network: 'allstar', target: 1999 }), 'over: in 5s · allstar node 1999', 'a node');
});

/* ---- the DTMF tab: the codes the hotspot program says it has (tests/radio/test_codes.c: which those are with an older file) ---- */
T('the feature codes of the template: #1# mutes, #6# is nobody\u2019s, and each has a name', async () => {
  const file = require('fs').readFileSync(require('path').join(__dirname, '..', '..', 'config', 'smartspotd.conf.example'), 'utf8');
  const dtmf = [...file.matchAll(/^code\.([0-9]+) *= *([a-z_]+)/gm)].map(m => ({ code: m[1], action: m[2] }));
  const rows = (B) => [...B.el('dtmfBody').innerHTML.split('Feature codes</h3>')[1].matchAll(/<tr><td><code>([^<]*)<\/code><\/td><td>([^<]*)<\/td><\/tr>/g)].map(m => [m[1], m[2]]);
  const want = [['#0#', 'Manual station ID'], ['#1#', 'Mute current TG (toggle)'], ['#2#', 'Parrot / echo test (toggle)'], ['#3#', 'Announce firmware version'],
                ['#4#', 'Speak IP address'], ['#5#', 'Exclusive lock (toggle)'], ['#00#', 'Announce monitor list']];
  const st = Object.assign(STATE(), { dtmf });
  let B = await open(); B.ws().say(st);
  eq(rows(B), want, 'who is signed in');
  B = await open({ session: 401, reply: { '/dashboard/monitor': () => [200, { v: 1, ok: true, seq: 0, hello: HELLO, state: st, events: [] }, 20] } });
  await B.run(1600); eq(rows(B), want, 'a guest');
});

/* ---- a guest ---- */
T('a guest: the same, and not later than the meter beside it', async () => {
  const st = STATE(); let events = [], seq = 0, now, away = false, late = 20;
  const B = await open({ session: 401, reply: {                        /* as dash.Feed answers: `now` only while there is a state */
    '/dashboard/meter': () => [200, Object.assign({ v: 1, seq: 1, in: null, out: null }, now && !away ? { now } : {}), late],
    '/dashboard/monitor': () => away ? [503, { ok: false, why: 'made up' }, late] : [200, { v: 1, ok: true, seq, hello: HELLO, state: JSON.parse(JSON.stringify(st)), events }, late] } });
  const set = (o, r, s) => { Object.assign(st.radio, { cos_open: o, rssi: r }); st.engine.state = s; now = { state: s, cos_open: o, rssi: r }; };
  await B.run(1600); eq(smeter(B), NONE, 'nothing is received');
  set(true, 91, 'rx'); await B.run(1600); eq([smeter(B), B.el('engState').textContent], [[8, 'S8 · 91'], 'RX'], 'a carrier');
  set(false, -1, 'idle'); await B.run(450); eq([smeter(B), B.el('engState').textContent], [NONE, 'IDLE'], 'out half a second after it');
  set(true, 95, 'rx'); await B.run(450); eq([smeter(B), B.el('engState').textContent], [[10, 'S9+10 · 95'], 'RX'], 'there half a second after it');
  now = { state: 'tx', cos_open: false, rssi: 120 }; st.radio.cos_open = false; st.radio.rssi = 120; st.engine.state = 'tx';      /* the field state: a level, and no carrier */
  await B.run(1700); eq([smeter(B), B.el('engState').textContent], [NONE, 'TX'], 'a level without a carrier');
  set(true, 95, 'rx'); await B.run(1600); ok(lit(B) > 0, 'not there again');
  st.talker = { active: true, slot: 1, network: 'svxlink', callsign: 'N0AAA', name: '' };
  events = [{ seq: 1, type: 'talker', ts: 5, slot: 1, network: 'svxlink', callsign: 'N0AAA', name: '', active: true }, { seq: 2, type: 'over', ts: 6, dir: 'in', slot: 1, network: 'svxlink', target: 9990, seconds: 2.5 }]; seq = 2;
  await B.run(1600);
  eq([list(B).slice(0, 2), heard(B)], [['over: in 2.5s · svxlink TG 9990', 'talker: svxlink N0AAA'], '▶ N0AAA · svxlink'], 'what happened');
  away = true; await B.run(1600); eq([smeter(B), heard(B), B.el('engState').textContent], [NONE, '', '—'], 'the hotspot program does not run any more');
  away = false; await B.run(1600); ok(lit(B) > 0, 'it does not come back');
  late = 60000; await B.run(5000); eq([smeter(B), heard(B), B.el('engState').textContent], [NONE, '', '—'], 'the unit was switched off: no answer, and no word that there will be none');
});

(async () => {
  for (const [name, f] of tests) {
    what = name;
    try { await f(); } catch (e) { failed++; checks++; console.log(`FAIL [${name}] ${e && e.stack ? e.stack.split('\n').slice(0, 3).join(' | ') : e}`); }
  }
  console.log(`status: ${checks} checks, ${failed} failed — ${failed ? 'FAIL' : 'ok'}`);
  process.exit(failed ? 1 : 0);
})();
