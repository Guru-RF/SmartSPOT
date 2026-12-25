#!/usr/bin/env node
/* tone_test.js — the output test of the Radio tab, as web/app.js does it: the two buttons, the Stop that one of them becomes, what
   is asked of the unit and when, and that the page shows what the unit says is on. And the slider of the output level: the
   line-out driver of the TI codec from -6 to +12 dB, and the WM8960's percentage as it always was.

     node tests/web/tone_test.js

   All of app.js runs, with audio_test.js's stand-in for a browser: a clock that only moves when the test says so, no network. The
   unit's answers are those of image/setup/smartspot_setup/radio.py; that the transmitter does what they say is in
   tests/radio/test_tone.c. */
'use strict';
const fs = require('fs'), path = require('path'), vm = require('vm');
const { open, HELLO, STATE } = require('./audio_test.js');
const WEB = process.env.WEB_DIR || path.join(__dirname, '../../web');
const js = fs.readFileSync(path.join(WEB, 'app.js'), 'utf8'), html = fs.readFileSync(path.join(WEB, 'index.html'), 'utf8');

let checks = 0, failed = 0, what = '';
function ok(cond, text) { checks++; if (!cond) { failed++; if (failed <= 60) console.log(`FAIL [${what}] ${text}`); } return cond; }
function eq(got, want, text) { const a = JSON.stringify(got), b = JSON.stringify(want); return ok(a === b, `${text}: got ${a}, wanted ${b}`); }
const tests = [];
const T = (name, f) => tests.push([name, f]);

/* ---- the unit: it keeps the time, whatever the page thinks ---- */
const MOST = 300000, LEASE = 2000;
function unit() {
  const U = { allowed: true, policy: 'default', model: '', before: false, mode: '', id: '', until: 0, lease: 0, ended: '', on: [], no: 0, slow: {}, away: {}, refuse: '', signedOut: false, value: 6, max: 18, wm: false };
  const end = (at, why) => { U.on[U.on.length - 1].to = at; U.mode = U.id = ''; U.ended = why; };
  U.clock = (now) => { if (U.mode && now >= Math.min(U.until, U.lease)) U.until <= U.lease ? end(U.until, 'time is up') : end(U.lease, 'nobody watches it'); };
  U.start = (mode, now) => { U.id = String(++U.no).padStart(32, '0'); U.mode = mode; U.until = now + MOST; U.lease = now + LEASE; U.ended = ''; U.on.push({ mode, from: now, to: null }); return U.id; };
  U.stop = (now, why = 'stopped') => { U.clock(now); if (U.mode) end(now, why); };
  const say = (op, status, body) => U.away[op] ? [U.away[op] === true ? 0 : 200, '', U.away[op] === true ? 20 : U.away[op]] : U.signedOut ? [op === 'get' ? 401 : 403, ''] : [status, body, U.slow[op] || 20];
  const no = (op, why) => say(op, 400, { ok: false, error: why });
  const level = (value, max, key) => ({ value, min: 0, max, unit: 'steps', key, db: key === 'ti_input' ? value / 2 : value - 6, db_step: key === 'ti_input' ? 0.5 : 1 });
  const audio = () => U.wm ? { codec: 'wm8960', input: { value: 20, min: 0, max: 100, unit: 'percent', key: 'capture_pct' }, output: { value: U.value, min: 0, max: U.max, unit: 'percent', key: 'headphone_pct' }, voice_gate: true } :
    { codec: 'tlv320aic3204', input: level(33, 80, 'ti_input'), output: level(U.value, U.max, 'ti_lo_gain'), voice_gate: true };
  U.reply = {
    '/dashboard/radio': (q, B) => { U.clock(B.now); return say('get', 200, { ok: true, token: 'the-token', radio: { model: U.model, firmware: 'SA818PRO_V1.1', band: 'uhf', band_set: 'auto', band_from: 'default', board_band: 'none', limits: { uhf: [430000000, 440000000], vhf: [144000000, 146000000] },
      rx_hz: 434925000, tx_hz: 434925000, wide: false, tx_tone: 'off', tones: ['67.0', '88.5'], rx_tone_set: false, own_limits: false, min_hz: 430000000, max_hz: 440000000 },
      audio: audio(), smeter: { profile: 'dummy', lo: 79, hi: 100 }, cal: !!U.cal, cal_stuck: false, quiet: !U.mode,
      test: { allowed: U.allowed, policy: U.policy, max_ms: U.before ? 5000 : MOST, mode: U.before ? null : U.mode, left_ms: U.mode ? U.until - B.now : 0, ended: U.ended } }); },
    'test-start': (q, B) => {
      const d = JSON.parse(q.data);
      U.clock(B.now);
      if (Object.keys(d).sort().join() !== 'mode,ready' || d.ready !== true || !['one', 'two'].includes(d.mode)) return no('start', 'Bad request');
      if (U.refuse || U.mode) return no('start', U.refuse || 'The channel is in use: try again when it is quiet');
      if (U.late) { B.later(U.late, () => U.start(d.mode, B.now)); return [200, { ok: true, id: String(U.no + 1).padStart(32, '0'), mode: d.mode, left_ms: MOST }, U.late + 5]; }
      return say('start', 200, { ok: true, id: U.start(d.mode, B.now), mode: d.mode, left_ms: MOST });
    },
    'test-keep': (q, B) => {
      U.clock(B.now);
      const d = JSON.parse(q.data);
      if (U.away.keep || U.signedOut) return say('keep');
      if (!U.mode || d.id !== U.id) return say('keep', 200, { ok: true, mode: '', left_ms: 0, ended: U.ended });
      U.lease = B.now + LEASE;
      return say('keep', 200, { ok: true, mode: U.mode, left_ms: U.until - B.now, ended: '' });
    },
    'test-stop': (q, B) => { if (!U.away.stop && !U.signedOut) U.stop(B.now); return say('stop', 200, { ok: true, left_ms: 0 }); },
    level: (q) => { const d = JSON.parse(q.data); if (d.which !== 'output' || d.value > U.max) return no('level', 'The level goes from 0 to ' + U.max); U.value = d.value; return say('level', 200, { ok: true, changed: true, value: d.value }); },
  };
  return U;
}
async function radio(U, o = {}) {
  const B = await open(Object.assign({ reply: U.reply }, o));
  B.U = U;
  B.tab('radio'); await B.run(100);
  return B;
}
const both = (B) => ['btnTone', 'btnTwoTone'].map(id => [B.el(id).textContent, B.el(id).disabled]);
const IDLE = [['Send tone', false], ['Send 2 tone', false]], LOCKED = [['Send tone', true], ['Send 2 tone', true]];
const ONE = [['Stop', false], ['Send 2 tone', true]], TWO = [['Send tone', true], ['Stop', false]];
const tick = (B, on = true) => { const c = B.el('testReady'); if (c.disabled) return false; c.checked = on; c.onchange({ target: c }); return true; };
const said = (B) => B.el('testState').textContent, left = (B) => B.el('testLeft').textContent;
const asked = (B, op) => B.posts().filter(q => op ? q.op === op : q.op.startsWith('test-'));
const start = async (B, id = 'btnTone') => { tick(B); ok(B.click(id), 'it cannot be pressed'); await B.run(50); };
const sayState = (B, state) => B.ws().say({ type: 'tx', ts: 1, state, cos_open: false, rx_link: -1 });

T('the two buttons are in the page with these names, and the two long texts are not', async () => {
  const part = html.split('<h2>Transmit level</h2>')[1].split('</section>')[0];
  ok(/<button class="[^"]*" id="btnTone" disabled>Send tone<\/button>/.test(part), 'Send tone');
  ok(/<button class="[^"]*" id="btnTwoTone" disabled>Send 2 tone<\/button>/.test(part), 'Send 2 tone');
  for (const gone of ['how strongly the transmitter is modulated', 'a second receiver you trust', 'The test tone is switched off on this unit', 'output_test', 'configuration file', 'btnTest', 'testOff', 'for 5 seconds'])
    ok(!part.includes(gone) && !(/btnTest|testOff/.test(gone) && js.includes(gone)), `still there: ${gone}`);
  const text = (s) => s.replace(/<[^>]*>/g, '').replace(/&\w+;/g, '-').trim();
  for (const p of part.match(/<p class="cfg-hint"[^>]*>.*?<\/p>/g) || []) ok(text(p).length <= 130, `another long text (${text(p).length}): ${text(p)}`);
  const label = text(part.match(/<label class="chk">.*?<\/label>/)[0]);
  ok(/transmit/i.test(label) && label.length <= 80, `what is ticked: ${label}`);
  ok(!/id="testReady"[^>]*checked/.test(part) && !/<dialog/.test(part), 'it is ticked already');
  const B = await radio(unit());
  for (const id of B.wanted) if (/^(test|btnT[ow]|out|btnOut)/.test(id)) ok(html.includes(`id="${id}"`), `no element "${id}"`);
});

T('switched off on this unit: there to be seen, nothing to press, and one short word about it', async () => {
  const U = unit(); U.allowed = false; U.policy = 'off';
  const B = await radio(U);
  eq([both(B), B.el('testReady').disabled, B.el('txTest').hidden], [LOCKED, true, false], 'the buttons');
  ok(/switched off/i.test(said(B)) && said(B).length < 40, said(B));
  ok(!tick(B) && !B.click('btnTone') && !B.click('btnTwoTone'), 'it can be pressed');
  B.el('testReady').checked = true; B.el('btnTone').onclick({ isTrusted: true }); await B.run(500);       /* not even past the lock */
  eq([asked(B).length, B.el('outLevel').disabled, B.el('btnOutput').disabled], [0, false, false], 'asked for anything, or the level is locked, too');
});

T('through the HTTPS frontend, when the owner said nothing: there to be seen, nothing to press, and where it is', async () => {
  const U = unit(); U.allowed = false;            /* the pages say so there (portal.py): policy 'default', not allowed this way */
  const B = await radio(U);
  eq([both(B), B.el('testReady').disabled, B.el('txTest').hidden, said(B)], [LOCKED, true, false, 'Only from the unit\u2019s own network.'], 'the buttons');
  ok(!tick(B) && !B.click('btnTone') && !B.click('btnTwoTone'), 'it can be pressed');
  B.el('testReady').checked = true; B.el('btnTwoTone').onclick({ isTrusted: true }); await B.run(500);
  eq([asked(B).length, U.on.length], [0, 0], 'asked for anything');
  U.policy = 'off'; B.tab('control'); B.tab('radio'); await B.run(100);
  ok(/switched off/i.test(said(B)), 'and when the owner switched it off: ' + said(B));
});

T('on the unit\u2019s own network when the owner said nothing: as when it is written on, and nothing by itself', async () => {
  for (const policy of ['default', 'on']) {
    const U = unit(); U.policy = policy;
    const B = await radio(U);
    await B.run(10000);
    eq([asked(B).length, U.on.length, B.el('testReady').checked, both(B), said(B)], [0, 0, false, LOCKED, ''], policy + ': opening it, and ten seconds');
    ok(tick(B), policy + ': the box'); eq(both(B), IDLE, policy);
    ok(B.click('btnTone'), policy); await B.run(100);
    eq([asked(B, 'test-start').length, U.mode], [1, 'one'], policy + ': one click, one test');
    B.click('btnTone'); await B.run(100);
    eq([U.mode, B.el('testReady').checked], ['', false], policy + ': stopped, and the box is to be ticked again');
  }
});

T('what limits it, and what does not, is on the page in a few short words', async () => {
  const part = html.split('<h2>Transmit level</h2>')[1].split('</section>')[0].replace(/<[^>]*>/g, ' ').replace(/\s+/g, ' ');
  for (const must of [/5 minutes at most/, /stops when you leave or hide this page/, /Nothing else limits it/, /how warm the module gets is not watched/,
    /the hotspot hears nobody/, /killed, the carrier stays on until it restarts/, /if it hangs, until somebody restarts it/])
    ok(must.test(part), `not said: ${must}`);
});

T('the hardware model: the name the unit gives, as text, and nothing else', async () => {
  const U = unit(); U.model = 'RF.Guru Hotspot UHF 5th gen';
  let B = await radio(U);
  eq([B.el('radioModel').textContent, B.el('radioFw').textContent], ['RF.Guru Hotspot UHF 5th gen', 'SA818PRO_V1.1'], 'named');
  const V = unit(); V.model = '';
  B = await radio(V);
  eq(B.el('radioModel').textContent, '', 'not named: what the page had (the stand-in for a browser has no text in it)');
  ok(!/radioModel'\)\.innerHTML/.test(js), 'as HTML');
});

T('it transmits only after somebody said that it may, and clicked', async () => {
  const U = unit(), B = await radio(U);
  eq([both(B), B.el('testReady').checked, said(B), left(B)], [LOCKED, false, '', ''], 'at first');
  ok(!B.click('btnTone'), 'without the word');
  B.el('btnTone').onclick({ isTrusted: true }); await B.run(200);
  tick(B); eq(both(B), IDLE, 'with it'); await B.run(3000);
  eq(asked(B).length, 0, 'saying so transmits already');
  B.click('btnTone', false); B.click('btnTwoTone', false); await B.run(200);
  eq(asked(B).length, 0, 'a click that nobody made');
  tick(B, false); eq(both(B), LOCKED, 'taken back');
  eq(U.on.length, 0, 'it transmitted');
});

for (const [id, mode, now, hz] of [['btnTone', 'one', ONE, /\b1 kHz/], ['btnTwoTone', 'two', TWO, /700 \+ 1900 Hz/]])
  T(`${mode}: asked for once, kept on, shown as the unit says it, and stopped with the same button`, async () => {
    const U = unit(), B = await radio(U);
    tick(B); B.click(id);
    eq([both(B), B.el('outLevel').disabled, B.el('btnChannel').disabled, B.el('btnCal').disabled, B.el('testReady').disabled], [now, true, true, true, true], 'already while it is asked for');
    await B.run(50);
    eq(asked(B, 'test-start').map(q => [JSON.parse(q.data), q.token]), [[{ mode, ready: true }, 'the-token']], 'what is asked');
    eq([both(B), B.el(id).names.has('stop'), B.el(id === 'btnTone' ? 'btnTwoTone' : 'btnTone').names.has('stop')], [now, true, false], 'the one that is on is the Stop');
    ok(hz.test(said(B)) && /transmitting/i.test(said(B)), said(B)); ok(/^5:00\b/.test(left(B)), left(B));
    await B.run(20000);
    ok(/^4:(40|39)\b/.test(left(B)), left(B));
    ok(U.mode === mode && U.on.length === 1, 'it is not on any more');
    const keeps = asked(B, 'test-keep');
    ok(keeps.length >= 30 && keeps.length <= 40 && keeps.every(q => JSON.parse(q.data).id === U.id), `${keeps.length} times kept on`);
    const t = B.now; ok(B.click(id), 'Stop cannot be pressed'); eq(asked(B, 'test-stop').length, 1, 'stopped at once');
    await B.run(200);
    eq([U.mode, U.on[0].to - t <= 1, both(B), B.el('testReady').checked, said(B), left(B)], ['', true, LOCKED, false, 'stopped', ''], 'after it');
    const n = asked(B).length; await B.run(30000);
    eq([asked(B).length, U.on.length], [n, 1], 'something is asked for after the end');
  });

T('five minutes, and then it is over: nothing starts again', async () => {
  const U = unit(), B = await radio(U);
  await start(B, 'btnTwoTone');
  await B.run(298000);
  ok(U.mode === 'two' && /^0:0[123]\b/.test(left(B)), `${U.mode}, ${left(B)}`);
  await B.run(4000);
  eq([U.on.map(x => x.to - x.from), both(B), said(B), left(B), B.el('testReady').checked], [[MOST], LOCKED, 'ended: time is up', '', false], 'the end');
  const n = asked(B).length; await B.run(120000);
  eq([asked(B).length, U.on.length, asked(B, 'test-start').length], [n, 1, 1], 'two minutes later');
});

T('the page counts down to what the unit says, and never up', async () => {
  const U = unit(), B = await radio(U);
  await start(B); await B.run(5000);
  U.until = B.now + 60000; await B.run(1300);
  ok(/^0:5[89]\b/.test(left(B)), 'the unit says less: ' + left(B));
  U.until = B.now + 250000; await B.run(1300);
  ok(/^0:5[78]\b/.test(left(B)), 'the unit says more: ' + left(B));
});

T('why it ended is told: another one needs the channel, the connection of the unit was gone', async () => {
  for (const why of ['the squelch opened', 'a link wants the channel', 'the channel is wanted']) {
    const U = unit(), B = await radio(U);
    await start(B); await B.run(3000); U.stop(B.now, why); await B.run(800);
    eq([both(B), said(B), asked(B, 'test-start').length], [LOCKED, 'ended: ' + why, 1], why);
    await B.run(10000); eq(U.on.length, 1, 'it starts again by itself');
  }
});

T('Stop before the unit has answered is a Stop: for a start that was slow, and for one that came after it', async () => {
  let U = unit(), B = await radio(U);
  U.slow.start = 900; tick(B); B.click('btnTone'); await B.run(200); ok(B.click('btnTone'), 'it cannot be pressed'); await B.run(3000);
  eq([U.mode, U.on.length, U.on[0].to - U.on[0].from <= 205, both(B), asked(B, 'test-keep').length], ['', 1, true, LOCKED, 0], 'slow');
  ok(asked(B, 'test-stop').length >= 2, 'the late answer is not taken as a start');
  U = unit(); B = await radio(U);
  U.late = 700; tick(B); B.click('btnTwoTone'); await B.run(100); B.click('btnTwoTone'); await B.run(3000);
  eq([U.mode, U.on.length, asked(B, 'test-keep').length, both(B)], ['', 1, 0, LOCKED], 'the stop overtook the start');
  ok(U.on[0].to - U.on[0].from < 100, `on for ${U.on[0].to - U.on[0].from} ms`);
});

T('who leaves it stops it, and it does not come back by itself', async () => {
  const leave = [['another tab', B => B.tab('control')], ['out of view', B => B.see(true)], ['the page goes away', B => B.leave()], ['the connection is gone', B => B.ws().close()]];
  for (const [how, f] of leave) for (const asking of [false, true]) {
    const U = unit(), B = await radio(U);
    if (asking) U.slow.start = 400;
    tick(B); B.click('btnTwoTone'); await B.run(asking ? 60 : 3000);
    ok(U.mode === 'two', 'it is not on');
    const t = B.now; f(B); await B.run(60);
    ok(U.mode === '' && U.on[0].to - t <= 20, `${how}: on for ${(U.on[0].to || B.now) - t} ms more`);
    eq(asked(B, 'test-stop').filter(q => q.keepalive).length > 0, true, `${how}: the last word may get lost with the page`);
    await B.run(1500);
    if (how === 'out of view') B.see(false);
    if (how === 'another tab') B.tab('radio');
    await B.run(8000);
    eq([U.on.length, asked(B, 'test-start').length, both(B), B.el('testReady').checked], [1, 1, LOCKED, false], `${how}, and back`);
    const n = asked(B, 'test-keep').length; await B.run(3000); eq(asked(B, 'test-keep').length, n, `${how}: it is kept on`);
  }
});

T('a test that another page started: shown, to be stopped, and not kept on from here', async () => {
  const U = unit();
  const others = (B) => { const id = U.start('two', B.now), f = () => { if (U.id === id) { U.lease = B.now + LEASE; B.later(500, f); } }; f(); };
  let B = await open({ reply: U.reply }); others(B); B.tab('radio'); await B.run(100);
  eq([both(B), B.el('outLevel').disabled, B.el('btnCal').disabled], [TWO, true, true], 'when the page is opened');
  ok(/700 \+ 1900 Hz/.test(said(B)) && /another page/.test(said(B)) && /^(5:00|4:59)\b/.test(left(B)), `${said(B)} ${left(B)}`);
  await B.run(20000); ok(/^4:(39|40|41)\b/.test(left(B)), left(B));
  eq(asked(B).length, 0, 'it is kept on, or stopped, from here');
  B.see(true); await B.run(500); B.see(false); await B.run(500); B.tab('control'); await B.run(300); B.tab('radio'); await B.run(300);
  eq([asked(B).length, U.mode, both(B)], [0, 'two', TWO], 'who only looks at it ends it by leaving');
  U.away.stop = true; ok(B.click('btnTwoTone'), 'Stop'); await B.run(200);
  eq([U.mode, both(B)], ['two', TWO], 'a Stop that got lost: it is still on, and so it says'); ok(/not stopped/.test(B.el('radioBanner').textContent), B.el('radioBanner').textContent);
  U.away.stop = false; B.asked.length = 0; ok(B.click('btnTwoTone'), 'Stop again'); await B.run(200);
  eq([U.mode, both(B), asked(B).map(q => q.op)], ['', LOCKED, ['test-stop']], 'stopped from here');
  const gets = () => B.asked.filter(q => q.url === '/dashboard/radio' && q.method === 'GET').length;
  const n = gets(); await B.run(10000); eq(gets(), n, 'it goes on looking with nothing there');
  U.start('one', B.now); U.lease = B.now + 4000; sayState(B, 'test'); await B.run(100);
  eq(both(B), ONE, 'one that begins while the page is open');
  await B.run(8000); eq([U.mode, both(B), U.on.length], ['', LOCKED, 2], 'and its end');
  B.see(true); U.start('one', B.now); U.lease = B.now + 9000; await B.run(1000); B.see(false); await B.run(100); eq(both(B), ONE, 'in view again');
});

T('what the WebSocket says of the state alone starts and keeps nothing', async () => {
  const U = unit(), B = await radio(U);
  for (const s of ['test', 'idle', 'test', 'rx', 'tx', 'test']) { sayState(B, s); await B.run(100); }
  eq([asked(B).length, both(B), U.on.length], [0, LOCKED, 0], 'the unit itself says that there is none');
  await start(B); sayState(B, 'test'); await B.run(3000); sayState(B, 'idle'); await B.run(100);
  eq([U.mode, both(B)], ['one', ONE], 'the state is about something else: the unit still says that it is on');
});

T('the unit does not answer: the page says so, asks for no more, and the tone is over within two seconds', async () => {
  for (const away of [true, 3600000]) {              /* refused at once, and never an answer */
    const U = unit(), B = await radio(U);
    await start(B); await B.run(5000);
    U.away = { keep: away, stop: away, get: away };
    const t = B.now; await B.run(4000); U.clock(B.now);
    eq([U.mode, U.ended], ['', 'nobody watches it'], 'the unit ends it'); ok(U.on[0].to - t <= LEASE, `on for ${U.on[0].to - t} ms more`);
    const n = asked(B, 'test-keep').length; await B.run(12000);
    eq([asked(B, 'test-keep').length, asked(B, 'test-start').length], [n, 1], 'it goes on asking');
    eq(both(B), LOCKED, 'the buttons'); ok(/not answer/.test(said(B)) && left(B) === '', `${said(B)} ${left(B)}`);
    U.away = {}; B.tab('control'); B.tab('radio'); await B.run(200); tick(B); eq(both(B), IDLE, 'there again');
  }
  const U = unit(), B = await radio(U);
  U.away = { start: 3600000, stop: true, get: true }; tick(B); B.click('btnTone'); await B.run(60000);
  eq([asked(B, 'test-start').length, asked(B, 'test-keep').length, both(B)], [1, 0, LOCKED], 'a start without an answer'); ok(asked(B, 'test-stop').length > 0, 'it is not stopped, in case');
});

T('a look without an answer: locked, tried again while somebody looks, and nothing that was typed is lost', async () => {
  const U = unit();
  const B = await radio(U), gets = () => B.asked.filter(q => q.url === '/dashboard/radio' && q.method === 'GET').length;
  const form = () => [B.el('chRx').value, B.el('chTx').value, String(B.el('outLevel').value), B.el('outVal').textContent], away = async (ms) => { B.see(true); await B.run(ms); B.see(false); await B.run(200); };
  B.el('chRx').value = '433.5000'; B.el('chRx').oninput(); B.el('outLevel').value = '8'; B.el('outLevel').oninput();
  const typed = form(); eq(typed, ['433.5000', '433.5000', '8', '+2.0 dB (now 0.0 dB)'], 'typed, and not saved');
  await away(1000); sayState(B, 'test'); await B.run(50); sayState(B, 'idle'); await B.run(50);
  eq([form(), B.el('btnChannel').disabled], [typed, false], 'out of view and back, and a test somewhere else');
  U.away.get = true; await away(1000);               /* a phone that wakes up before its network does */
  eq([both(B), tick(B), B.el('btnChannel').disabled], [LOCKED, false, true], 'without an answer');
  ok(/could not be read/.test(B.el('radioBanner').textContent) && !B.el('radioBanner').hidden, B.el('radioBanner').textContent);
  let n = gets(); await B.run(30000); ok(gets() - n >= 8 && gets() - n <= 11 && !B.el('radioBanner').hidden, `${gets() - n} tries in 30 s`);
  B.see(true); await B.run(200); n = gets(); await B.run(10000); eq(gets(), n, 'it tries while nobody looks');
  B.see(false); await B.run(200); U.away.get = false; await B.run(3500);
  eq([form(), B.el('btnChannel').disabled, B.el('outLevel').disabled, B.el('radioBanner').hidden], [typed, false, false, true], 'the answer is there again');
  ok(tick(B), 'the box'); eq(both(B), IDLE, 'ready');
  n = gets(); await B.run(10000); eq([gets(), B.posts().length, U.on.length], [n, 0, 0], 'it goes on asking, or did more than look');
  U.away.get = true; B.tab('control'); B.tab('radio'); await B.run(200); B.tab('control'); n = gets(); await B.run(10000); eq(gets(), n, 'it tries with the tab closed');
  B.tab('radio'); await B.run(200); U.away.get = false; B.see(true); B.see(false); await B.run(200);
  eq([form(), B.el('chTone').value, B.el('btnChannel').disabled], [['434.9250', '434.9250', '6', '0.0 dB'], 'off', false], 'the first answer since it was opened comes to a later look');
});

T('the hotspot program was started again with other settings: the open tab says what there is now', async () => {
  const U = unit(); U.allowed = false; U.max = 6;
  const B = await radio(U);
  eq([both(B), tick(B), String(B.el('outLevel').max)], [LOCKED, false, '6'], 'before');
  B.ws().close(); U.allowed = true; U.max = 18; await B.run(3000); B.ws().say(HELLO); B.ws().say(STATE()); await B.run(200);
  eq([String(B.el('outLevel').max), said(B), tick(B), both(B)], ['18', '', true, IDLE], 'after');
  await B.run(5000); eq([asked(B).length, U.on.length], [0, 0], 'something was sent by that');
});

T('looking on while another page calibrates is one question every three seconds, however often the page was away', async () => {
  const U = unit(); U.cal = true;
  const B = await radio(U), gets = () => B.asked.filter(q => q.url === '/dashboard/radio' && q.method === 'GET').length;
  for (let i = 0; i < 6; i++) { B.see(true); await B.run(100); B.see(false); await B.run(100); }
  const n = gets(); await B.run(30000); ok(gets() - n >= 8 && gets() - n <= 11, `${gets() - n} in 30 s`);
});

T('a few questions at once at most, however slow the unit is', async () => {
  const U = unit(), B = await radio(U);
  await start(B); await B.run(1000); U.slow.keep = 2900;        /* just before the page takes it for no answer */
  const n = asked(B, 'test-keep').length; await B.run(29000);
  const at = asked(B, 'test-keep').slice(n).map(q => q.at), most = Math.max(...at.map(t => at.filter(x => x <= t && x > t - 2900).length));
  ok(most === 3 && at.length >= 27, `${most} at once, ${at.length} in 29 s`);
  eq([U.mode, U.on.length], ['one', 1], 'it is kept on');
});

T('refused, signed out, or a hotspot program from before this', async () => {
  let U = unit(), B = await radio(U);
  U.refuse = 'The channel is in use: try again when it is quiet'; await start(B);
  eq([both(B), said(B), asked(B).length, B.el('testReady').checked], [LOCKED, '', 1, false], 'refused');
  ok(/in use/.test(B.el('radioBanner').textContent) && !B.el('radioBanner').hidden, B.el('radioBanner').textContent);
  await B.run(10000); eq(asked(B).length, 1, 'it is asked for again by itself');
  U = unit(); B = await radio(U);
  await start(B); await B.run(2000); U.signedOut = true; await B.run(1000);
  ok(B.reloads >= 1, 'signed out: the page stays'); const n = asked(B, 'test-keep').length; await B.run(5000); U.clock(B.now);
  eq([asked(B, 'test-keep').length, U.mode, U.on.length], [n, '', 1], 'signed out');
  U = unit(); U.before = true; B = await radio(U);
  eq([both(B), B.el('testReady').disabled, asked(B).length], [LOCKED, true, 0], 'one tone for five seconds is not what these buttons say');
  ok(/started again/.test(said(B)), said(B));
});

T('not while something else is at the radio', async () => {
  const U = unit(); U.cal = true;
  const B = await radio(U);
  eq([both(B), tick(B)], [LOCKED, false], 'the input gain is being calibrated');
  U.cal = false; await B.run(3200); tick(B); eq(both(B), IDLE, 'after it');
  U.slow.level = 500; B.el('outLevel').value = '3'; B.click('btnOutput'); await B.run(50);
  eq(both(B), LOCKED, 'a level is being set'); B.el('btnTone').onclick({ isTrusted: true }); await B.run(700);
  eq([asked(B).length, U.value], [0, 3], 'and that is done'); ok(tick(B) && both(B)[0][1] === false, 'after that');
});

const at = (B, v) => { B.el('outLevel').value = String(v); B.el('outLevel').oninput(); return B.el('outVal').textContent; };
const slider = (B) => [B.el('outLevel').min, B.el('outLevel').max, B.el('outLevel').value, B.el('outVal').textContent].map(String);

T('the output level of the TI codec is its line-out driver: -6 to +12 dB, 1 dB a step, 0.0 dB unless somebody chose another', async () => {
  const U = unit(), B = await radio(U);
  eq(slider(B), ['0', '18', '6', '0.0 dB'], 'as it is');
  eq([0, 1, 5, 6, 7, 17, 18].map(v => at(B, v)), ['\u22126.0 dB (now 0.0 dB)', '\u22125.0 dB (now 0.0 dB)', '\u22121.0 dB (now 0.0 dB)', '0.0 dB', '+1.0 dB (now 0.0 dB)', '+11.0 dB (now 0.0 dB)', '+12.0 dB (now 0.0 dB)'], '1 dB a step');
  eq(at(B, 18), B.el('outLevel').getAttribute('aria-valuetext'), 'what is read aloud');
  const hint = B.el('outFor').textContent;
  ok(!B.el('outFor').hidden && /1 dB of line-out gain/.test(hint) && / 0\.0 dB is the default\./.test(hint) &&
     /\+12\.0 dB is the top, and past it the module compresses instead of deviating further\./.test(hint) && hint.length <= 145, `what a step is, the default and the top: ${hint}`);
  await B.run(3000); eq([B.posts().length, U.value], [0, 6], 'the slider sets something by itself');
  B.click('btnOutput'); await B.run(200);
  eq([B.posts().map(q => [q.op, JSON.parse(q.data)]), U.value, B.el('outVal').textContent], [[['level', { which: 'output', value: 18 }]], 18, '+12.0 dB'], 'the highest, applied');
  at(B, 0); B.click('btnOutput'); await B.run(200);
  eq([B.posts().slice(1).map(q => [q.op, JSON.parse(q.data)]), U.value, B.el('outVal').textContent], [[['level', { which: 'output', value: 0 }]], 0, '\u22126.0 dB'], 'the lowest, applied');
});

T('it goes as far as the unit says, and what it is at now is told as it is', async () => {
  const U = unit(); U.max = 6;                        /* a card that does not say what its steps are */
  const B = await radio(U);
  eq(slider(B), ['0', '6', '6', '0.0 dB'], 'up to 0 dB');
  U.max = 18; B.tab('control'); B.tab('radio'); await B.run(100);
  eq(slider(B), ['0', '18', '6', '0.0 dB'], 'up to +12 dB');
  U.value = 34; B.tab('control'); B.tab('radio'); await B.run(100);       /* set by hand, past the end of the slider */
  eq([slider(B), at(B, 18)], [['0', '34', '34', '+28.0 dB'], '+12.0 dB (now +28.0 dB)'], 'further, by hand');
  eq([B.posts().length, U.value], [0, 34], 'and nothing is set by that');
});

T('a WM8960 has the percentage it always had, and nothing is said of a line-out there', async () => {
  const U = unit(); U.wm = true; U.value = U.max = 77;
  const B = await radio(U);
  eq([slider(B), B.el('outFor').hidden, B.el('outFor').textContent], [['0', '77', '77', '77 %'], true, ''], 'as it is');
  eq(at(B, 60), '60 % (now 77 %)', 'moved');
  B.click('btnOutput'); await B.run(200);
  eq([B.posts().map(q => [q.op, JSON.parse(q.data)]), U.value, B.el('outVal').textContent], [[['level', { which: 'output', value: 60 }]], 60, '60 %'], 'applied');
  U.wm = false; U.value = 6; U.max = 18; B.tab('control'); B.tab('radio'); await B.run(100);
  eq([slider(B), B.el('outFor').hidden], [['0', '18', '6', '0.0 dB'], false], 'and with the other codec again');
});

T('a guest has none of it, and neither has the page of the hotspot program itself', async () => {
  for (const o of [{ session: 401 }, { at: '/' }]) {
    const U = unit(), B = await open(Object.assign({ reply: U.reply }, o));
    U.start('one', B.now); sayState(B.ws() ? B : { ws: () => ({ say() {} }) }, 'test');
    if (o.at) ok(B.el('page-radio').hidden !== false || !B.asked.length, 'the tab');
    await B.run(5000);
    eq([B.asked.filter(q => /\/dashboard\/radio/.test(q.url)).length, B.posts().length], [0, 0], o.at ? 'its own page' : 'a guest');
    if (!o.at) ok(B.el('page-radio').gone, 'a guest has the page');
  }
});

(async () => {
  for (const [name, f] of tests) {
    what = name;
    try { await f(); } catch (e) { ok(false, `it stopped: ${e && e.stack ? e.stack.split('\n').slice(0, 4).join(' | ') : e}`); }
  }
  console.log(`tone: ${checks} checks, ${failed} failed — ${failed ? 'FAIL' : 'ok'}`);
  process.exit(failed ? 1 : 0);
})();
