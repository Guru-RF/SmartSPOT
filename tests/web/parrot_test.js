#!/usr/bin/env node
/* parrot_test.js — the internal parrot on the Radio tab, as web/app.js does it: the same switch as #2# on the radio. What
   the page shows (off, armed, playing back, and what it cannot be told), that it asks for nothing by itself, that only a
   real click asks, once, for what it shows the other way round, and that it hears of #2# at once. And where it cannot be
   armed: through the owner's HTTPS frontend, and on a hotspot program from before this.

     node tests/web/parrot_test.js

   All of app.js runs, with audio_test.js's stand-in for a browser: a clock that only moves when the test says so, no
   network. The unit's answers are those of image/setup/smartspot_setup/radio.py and portal.py; what the radio does with
   them is in tests/radio/test_radio.c. */
'use strict';
const fs = require('fs'), path = require('path');
const { open, STATE } = require('./audio_test.js');
const WEB = process.env.WEB_DIR || path.join(__dirname, '../../web');
const js = fs.readFileSync(path.join(WEB, 'app.js'), 'utf8'), html = fs.readFileSync(path.join(WEB, 'index.html'), 'utf8');

let checks = 0, failed = 0, what = '';
function ok(cond, text) { checks++; if (!cond) { failed++; if (failed <= 60) console.log(`FAIL [${what}] ${text}`); } return cond; }
function eq(got, want, text) { const a = JSON.stringify(got), b = JSON.stringify(want); return ok(a === b, `${text}: got ${a}, wanted ${b}`); }
const tests = [];
const T = (name, f) => tests.push([name, f]);

/* ---- the unit: armed or not is its word, not the page's ---- */
function unit() {
  const U = { armed: false, playing: false, front: false, before: false, refuse: '', slow: 20, on: [] };
  const level = (value, max, key) => ({ value, min: 0, max, unit: 'steps', key, db: null, db_step: null });
  U.reply = {
    '/dashboard/radio': () => [200, { ok: true, token: 'the-token', front: U.front, radio: { firmware: 'SA818PRO_V1.1', band: 'uhf', band_set: 'auto', band_from: 'default', board_band: 'none',
      limits: { uhf: [430000000, 440000000], vhf: [144000000, 146000000] }, rx_hz: 434925000, tx_hz: 434925000, wide: false, tx_tone: 'off', tones: ['67.0'], rx_tone_set: false, own_limits: false,
      min_hz: 430000000, max_hz: 440000000 }, audio: { codec: 'WM8960', input: level(20, 63, 'capture_pct'), output: level(97, 127, 'headphone_pct'), voice_gate: true },
      smeter: { profile: 'dummy', lo: 79, hi: 100 }, cal: false, cal_stuck: false, quiet: true, test: { allowed: true, max_ms: 300000, mode: '', left_ms: 0, ended: '' },
      parrot: U.before ? null : { armed: U.armed, playing: U.playing } }],
    parrot: (q) => {
      const d = JSON.parse(q.data);
      U.on.push(d);
      if (Object.keys(d).join() !== 'on' || typeof d.on !== 'boolean') return [400, { ok: false, error: 'Bad request' }];
      if (d.on && U.front) return [403, { ok: false, error: 'The internal parrot is armed from the local network only, not through the HTTPS frontend' }];
      if (d.on && U.refuse) return [400, { ok: false, error: U.refuse }];
      const changed = U.armed !== d.on;
      U.armed = d.on;
      if (!d.on) U.playing = false;
      return [200, { ok: true, changed, armed: U.armed }, U.slow];
    },
  };
  return U;
}
async function radio(U, o = {}) {
  const B = await open(Object.assign({ reply: U.reply }, o));
  B.tab('radio'); await B.run(100);
  return B;
}
const shown = (B) => [B.el('parrotState').textContent, B.el('btnParrot').textContent, B.el('btnParrot').disabled];
const asked = (B) => B.posts().filter(q => q.op === 'parrot').map(q => [JSON.parse(q.data), q.token]);
const tell = (B, m) => { B.ws().say(Object.assign({ ts: 1 }, m)); };
const OFF = /^Off\b/, ARMED = /^Armed\b/, PLAYING = /^Playing\b/;

T('the panel is in the page, after the output test, with one button that does nothing by itself', async () => {
  const part = html.split('<h2>Internal parrot</h2>')[1];
  ok(!!part, 'no panel "Internal parrot"');
  if (!part) return;
  const panel = part.split('</section>')[0];
  ok(html.indexOf('<h2>Transmit level</h2>') < html.indexOf('<h2>Internal parrot</h2>'), 'it comes before the output test');
  ok(/<button class="[^"]*" id="btnParrot" disabled>[^<]+<\/button>/.test(panel), 'the button, not to be pressed before the unit has said what is so');
  ok(/id="parrotState"[^>]*role="status"/.test(panel), 'what is so, said to who cannot see it');
  const text = panel.replace(/<[^>]*>/g, ' ').replace(/\s+/g, ' ');
  for (const word of ['#2#', '10 seconds', 'no link', 'local network']) ok(text.includes(word), `the panel does not say "${word}"`);
  ok(/transmits nothing/.test(text), 'that arming it transmits nothing');
  ok(!/<input[^>]*type="checkbox"[^>]*id="parrot/.test(panel), 'a checkbox, which a page that was open before would say the wrong way round');
});

T('opening the tab, waiting and coming back ask for nothing; off is shown as off', async () => {
  const U = unit(), B = await radio(U);
  await B.run(5000);
  B.tab('control'); await B.run(100); B.tab('radio'); await B.run(3000);
  eq(asked(B), [], 'it asked');
  const [state, button, locked] = shown(B);
  ok(OFF.test(state), `state: ${state}`);
  eq([button, locked], ['Arm parrot', false], 'the button');
  eq(B.el('parrotCodes').textContent, '', 'a code: the unit has none for it');
});

T('a click arms it: asked for once, with the token, and shown as the unit says it', async () => {
  const U = unit(), B = await radio(U);
  B.click('btnParrot', false); await B.run(300);
  eq(asked(B), [], 'a click that nobody made asked');
  U.slow = 400;
  ok(B.click('btnParrot'), 'it cannot be pressed');
  eq(B.el('btnParrot').disabled, true, 'while it is asked');
  ok(!B.click('btnParrot'), 'a second click while the first is asked');
  await B.run(600);
  eq(asked(B), [[{ on: true }, 'the-token']], 'what is asked');
  const [state, button, locked] = shown(B);
  ok(ARMED.test(state), `state: ${state}`);
  eq([button, locked], ['Disarm parrot', false], 'the button');
  ok(/armed/i.test(B.el('radioBanner').textContent), 'what is said: ' + B.el('radioBanner').textContent);
  B.click('btnParrot'); await B.run(600);
  eq(asked(B).map(a => a[0]), [{ on: true }, { on: false }], 'disarmed with the same button');
  ok(OFF.test(shown(B)[0]), `state: ${shown(B)[0]}`);
});

T('#2# on the radio: the page hears of it at once, both ways, and a click then asks for what it shows', async () => {
  const U = unit(), B = await radio(U);
  U.armed = true; tell(B, { type: 'parrot', armed: true }); await B.run(50);
  ok(ARMED.test(shown(B)[0]), `armed with #2#: ${shown(B)[0]}`);
  eq(shown(B)[1], 'Disarm parrot', 'the button');
  U.armed = false; tell(B, { type: 'parrot', armed: false }); await B.run(50);
  ok(OFF.test(shown(B)[0]), `disarmed with #2#: ${shown(B)[0]}`);
  U.armed = true; tell(B, { type: 'parrot', armed: true }); await B.run(50);
  B.click('btnParrot'); await B.run(200);
  eq(asked(B).map(a => a[0]), [{ on: false }], 'it asked the other way round');
  const S = STATE(); S.engine.parrot = true; S.dtmf = [{ code: '2', action: 'parrot' }, { code: '7', action: 'parrot' }, { code: '1', action: 'mute' }];
  tell(B, S); await B.run(50);
  ok(ARMED.test(shown(B)[0]), `the state after a new connection: ${shown(B)[0]}`);
  eq(B.el('parrotCodes').textContent, 'On the radio: #2# or #7#.', 'the codes of this unit');
  eq(asked(B).length, 1, 'something it heard made it ask');
});

T('playing back: shown, and stopped with the button, which disarms it', async () => {
  const U = unit(), B = await radio(U);
  U.armed = true; tell(B, { type: 'parrot', armed: true }); await B.run(50);
  tell(B, { type: 'tx', state: 'parrot', cos_open: false, rx_link: -1 }); await B.run(50);
  ok(PLAYING.test(shown(B)[0]), `state: ${shown(B)[0]}`);
  eq(shown(B).slice(1), ['Stop and disarm', false], 'the button');
  B.click('btnParrot'); await B.run(200);
  eq(asked(B).map(a => a[0]), [{ on: false }], 'what is asked');
  ok(OFF.test(shown(B)[0]), `disarmed, before the transmitter is off: ${shown(B)[0]}`);
  tell(B, { type: 'parrot', armed: true }); await B.run(50);
  ok(ARMED.test(shown(B)[0]), `armed again at once: what was played back is over: ${shown(B)[0]}`);
  U.armed = false; tell(B, { type: 'parrot', armed: false }); await B.run(50);
  tell(B, { type: 'tx', state: 'idle', cos_open: false, rx_link: -1 }); await B.run(50);
  ok(OFF.test(shown(B)[0]), `state: ${shown(B)[0]}`);
});

T('what the unit refuses is said, and changes nothing', async () => {
  const U = unit(); U.refuse = 'The hotspot is transmitting: try again when it has stopped';
  const B = await radio(U);
  B.click('btnParrot'); await B.run(200);
  ok(/transmitting: try again when it has stopped/.test(B.el('radioBanner').textContent), 'not said: ' + B.el('radioBanner').textContent);
  ok(OFF.test(shown(B)[0]), `state: ${shown(B)[0]}`);
  eq(shown(B).slice(1), ['Arm parrot', false], 'the button, to try again');
});

T('through the HTTPS frontend it is disarmed only', async () => {
  const U = unit(); U.front = true;
  const B = await radio(U);
  eq(shown(B).slice(1), ['Arm parrot', true], 'arming');
  ok(/local network/.test(B.el('parrotWhy').textContent) && !B.el('parrotWhy').hidden, 'why: ' + B.el('parrotWhy').textContent);
  B.el('btnParrot').onclick({ isTrusted: true }); await B.run(200);
  eq(asked(B), [], 'past the lock');
  U.armed = true; tell(B, { type: 'parrot', armed: true }); await B.run(50);
  eq(shown(B).slice(1), ['Disarm parrot', false], 'disarming');
  B.click('btnParrot'); await B.run(200);
  eq(asked(B).map(a => a[0]), [{ on: false }], 'what is asked');
});

T('a hotspot program from before this: nothing to press, and a word why', async () => {
  const U = unit(); U.before = true;
  const B = await radio(U);
  eq(shown(B).slice(1), ['Arm parrot', true], 'the button');
  ok(/started again/.test(shown(B)[0]), `state: ${shown(B)[0]}`);
  tell(B, { type: 'parrot', armed: true }); await B.run(50);
  B.el('btnParrot').onclick({ isTrusted: true }); await B.run(200);
  eq(asked(B), [], 'past the lock');
});

T("the hotspot program's own page and a guest's: no Radio tab, and what comes in about the parrot breaks nothing there", async () => {
  for (const o of [{ at: '/' }, { session: 401 }]) {
    const U = unit(), B = await open(Object.assign({ reply: U.reply }, o));
    ok(B.el('page-radio').gone, 'the Radio tab is there');
    for (const id of ['parrotPanel', 'parrotState', 'btnParrot', 'parrotWhy', 'parrotCodes']) B.el(id).gone = true;      /* inside it: gone with it, as in a browser */
    let threw = '';
    const S = STATE(); S.engine.parrot = true; S.dtmf = [{ code: '2', action: 'parrot' }];
    if (B.ws()) for (const m of [{ type: 'parrot', armed: true }, { type: 'tx', state: 'parrot', cos_open: false, rx_link: -1 }, S, { type: 'tx', state: 'idle', cos_open: false, rx_link: -1 }])
      try { tell(B, m); } catch (e) { threw = String(e); }
    await B.run(500);
    eq([threw, B.posts().length], ['', 0], o.at ? 'its own page' : 'a guest');
  }
});

T('the WebSocket is not asked for it: only the unit is, and what is asked there the hotspot program has', async () => {
  const U = unit(), B = await radio(U);
  B.click('btnParrot'); await B.run(300);
  B.click('btnParrot'); await B.run(300);
  B.tab('control'); await B.run(100);
  for (const id of ['btnSpeakIp', 'btnVersion', 'btnMonitors', 'btnLock', 'btnExclusive', 'btnPark', 'btnRefresh']) { ok(B.click(id), id + ' cannot be pressed'); await B.run(50); }
  eq(asked(B).map(a => a[0]), [{ on: true }, { on: false }], 'what the unit is asked');
  const said = B.sockets.flatMap(s => s.sent);
  /* ten things are said there now: one fewer than with the Manual ID button */
  ok(said.length > 9 && !/parrot/i.test(JSON.stringify(said)), 'what the WebSocket is asked: ' + JSON.stringify(said.filter(m => /parrot/i.test(JSON.stringify(m)))));
  const has = /"feature"\) == 0[\s\S]*?allow\[\] = \{([^}]*)\}/.exec(fs.readFileSync(path.join(__dirname, '../../src/control.c'), 'utf8'));
  const list = has ? has[1].match(/"\w+"/g).map(x => x.slice(1, -1)) : [];
  eq(list, ['tune', 'manual_id', 'speak_ip', 'announce_version', 'announce_monitor_list'], 'what the hotspot program has');
  /* Manual ID is not on the page any more (the radio still has it: #0#, and the hotspot program's list above): no button, no request */
  eq(B.sent('feature').map(m => m.action), ['speak_ip', 'announce_version', 'announce_monitor_list'], 'what the buttons ask for');
  ok(!/btnId|Manual ID/.test(html) && !/btnId/.test(js) && !/action: 'manual_id'/.test(js), 'Manual ID is still on the page');
  for (const [, action] of js.matchAll(/cmd\('feature', \{ action: '(\w+)' \}\)/g)) ok(list.includes(action), `the page asks for ${action}`);
  eq((js.match(/'feature'/g) || []).length, 3, 'another use of it in app.js');
});

T('a guest has none of it', async () => {
  const U = unit(), B = await open({ reply: U.reply, session: 401 });
  if (B.ws()) tell(B, { type: 'parrot', armed: true });
  await B.run(3000);
  eq([B.asked.filter(q => /\/dashboard\/radio/.test(q.url)).length, B.posts().length], [0, 0], 'a guest');
  ok(B.el('page-radio').gone, 'a guest has the page');
});

(async () => {
  for (const [name, f] of tests) {
    what = name;
    try { await f(); } catch (e) { ok(false, `it stopped: ${e && e.stack ? e.stack.split('\n').slice(0, 4).join(' | ') : e}`); }
  }
  console.log(`parrot: ${checks} checks, ${failed} failed — ${failed ? 'FAIL' : 'ok'}`);
  process.exit(failed ? 1 : 0);
})();
