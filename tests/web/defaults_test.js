#!/usr/bin/env node
/* defaults_test.js — Restore radio defaults, in the Radio module card of the Radio tab, as web/app.js does it: the receive and the
   transmit level that were calibrated for the hardware the unit found, and nothing else. What the card says when there are none to
   restore and why (the unit's words), the preview that asks before anything is set and the Cancel that sets nothing, that only a
   real click asks, once, with what the page shows, that the levels the unit read back are what is shown then, and that what else
   was typed or moved on the tab stays as it was.

     node tests/web/defaults_test.js

   All of app.js runs, with audio_test.js's stand-in for a browser: a clock that only moves when the test says so, no network. The
   unit's answers are those of image/setup/smartspot_setup/radio.py and portal.py (image/tests/test_defaults.py); what the codec
   does with them is in tests/radio/test_defaults.c. The same page in a real browser: the lane's tools/box (desktop and mobile). */
'use strict';
const fs = require('fs'), path = require('path');
const { open } = require('./audio_test.js');
const WEB = process.env.WEB_DIR || path.join(__dirname, '../../web');
const js = fs.readFileSync(path.join(WEB, 'app.js'), 'utf8'), html = fs.readFileSync(path.join(WEB, 'index.html'), 'utf8');

let checks = 0, failed = 0, what = '';
function ok(cond, text) { checks++; if (!cond) { failed++; if (failed <= 60) console.log(`FAIL [${what}] ${text}`); } return cond; }
function eq(got, want, text) { const a = JSON.stringify(got), b = JSON.stringify(want); return ok(a === b, `${text}: got ${a}, wanted ${b}`); }
const tests = [];
const T = (name, f) => tests.push([name, f]);

/* ---- the unit: which levels it has, and whether there are defaults for it, is its word ---- */
const ID = 'rf-guru-hotspot-uhf-5th-gen:ti_input=47,ti_output=125,ti_lo_gain=6', MODEL = 'Made-up Hotspot 5';
const PAIR = 'Receive +23.5 dB \u00b7 Transmit 0.0 dB';
function unit() {
  const U = { input: 20, output: 9, file: false, why: '', offered: true, slow: 20, refuse: '', on: [], gets: 0, cal: false, mode: '' };
  const level = (value, max, key) => ({ value, min: 0, max, unit: 'steps', key, db: key === 'ti_input' ? value / 2 : value - 6, db_step: key === 'ti_input' ? 0.5 : 1 });
  const defaults = () => U.why ? { id: U.why === 'no model' ? '' : ID, model: U.why === 'no model' ? '' : MODEL, input: null, output: null, applied: false,
    why: U.why === 'no model' ? 'There are no radio defaults for this hardware: only for a model that the unit knows by its firmware, its board and its codec' : U.why } :
    { id: ID, model: MODEL, input: { key: 'ti_input', value: 47, db: 23.5 }, output: { key: 'ti_lo_gain', value: 6, db: 0 },
      applied: U.input === 47 && U.output === 6 && U.file, why: '' };
  U.reply = {
    '/dashboard/radio': () => { U.gets++; return [200, Object.assign({ ok: true, token: 'the-token', front: false,
      radio: { model: MODEL, firmware: 'SA818S_V1.2', band: 'uhf', band_set: 'auto', band_from: 'board', board_band: 'uhf', squelch: 8,
        limits: { uhf: [430000000, 440000000], vhf: [144000000, 146000000] }, rx_hz: 434925000, tx_hz: 434925000, wide: false, tx_tone: 'off', tones: ['67.0', '88.5'],
        rx_tone_set: false, own_limits: false, min_hz: 430000000, max_hz: 440000000 },
      audio: { codec: 'tlv320aic3204', input: level(U.input, 80, 'ti_input'), output: level(U.output, 18, 'ti_lo_gain'), voice_gate: true },
      smeter: { profile: 'dummy', lo: 79, hi: 100 }, cal: U.cal, cal_stuck: false, quiet: true,
      test: { allowed: true, policy: 'default', max_ms: 300000, mode: U.mode, left_ms: U.mode ? 200000 : 0, ended: '' }, parrot: { armed: false, playing: false } },
      U.offered ? { defaults: defaults() } : {})]; },
    defaults: (q) => {
      const d = JSON.parse(q.data);
      U.on.push(d);
      if (Object.keys(d).sort().join() !== 'profile,was' || Object.keys(d.was).sort().join() !== 'input,output') return [400, { ok: false, error: 'Bad request' }];
      if (U.refuse) return [400, { ok: false, error: U.refuse }, U.slow];
      const proof = { input: { key: 'ti_input', value: 47, db: 23.5 }, output: { key: 'ti_lo_gain', value: 6, db: 0 } };
      if (d.profile !== ID) return [400, { ok: false, error: 'The levels or the radio defaults of this unit are other ones now: the page shows them again' }];
      if (U.input === 47 && U.output === 6 && U.file) return [200, Object.assign({ ok: true, changed: false }, proof), U.slow];       /* so already: whatever the page showed */
      if (d.was.input !== U.input || d.was.output !== U.output) return [400, { ok: false, error: 'The levels or the radio defaults of this unit are other ones now: the page shows them again' }];
      U.input = 47; U.output = 6; U.file = true;
      return [200, Object.assign({ ok: true, changed: true }, proof), U.slow];
    },
  };
  return U;
}
async function radio(U, o = {}) {
  const B = await open(Object.assign({ reply: U.reply }, o));
  B.tab('radio'); await B.run(100);
  return B;
}
const asked = (B) => B.posts().filter(q => q.op === 'defaults').map(q => JSON.parse(q.data));
const card = (B) => ({ disabled: B.el('btnDefaults').disabled, ask: !B.el('defAsk').hidden, said: B.el('defFor').textContent });
const press = (B, id) => B.click(id);
const escape = (B) => { const f = B.el('defAsk').onkeydown; if (f) f({ key: 'Escape', preventDefault() {}, stopPropagation() {} }); return !!f; };

T('in the Radio module card, under what the unit says of its module, with nothing else of the radio in it', async () => {
  const part = html.split('<h2>Radio module</h2>')[1].split('</section>')[0];
  ok(/<button class="go" id="btnDefaults" disabled[^>]*>Restore radio defaults<\/button>/.test(part), 'the button');
  ok(part.indexOf('id="radioModel"') < part.indexOf('id="btnDefaults"'), 'it is not under the hardware model');
  ok(/<div class="def-ask" id="defAsk" role="group" aria-labelledby="defAskHead" hidden>/.test(part), 'the preview, hidden');
  ok(/id="defAskHead"[^>]*>Restore radio defaults\?</.test(part), 'what the preview asks');
  ok(/<button class="go" id="btnDefYes">Restore<\/button><button id="btnDefNo" type="button">Cancel<\/button>/.test(part), 'Restore and Cancel');
  ok(/id="defResult" role="status"/.test(part), 'where the outcome is said');
  for (const word of ['squelch', 'frequency', 'CTCSS', 'filter', 'S-meter', 'line-out', 'RF.Guru']) ok(!part.includes(word), `the card speaks of ${word}`);
  const B = await radio(unit());
  for (const id of B.wanted) if (/^(def|btnDef)/.test(id)) ok(html.includes(`id="${id}"`), `no element "${id}"`);
});

T('opening the tab says what would be restored, and sends nothing', async () => {
  const U = unit(), B = await radio(U);
  await B.run(10000);
  eq(asked(B), [], 'asked for anything');
  eq(card(B), { disabled: false, ask: false, said: PAIR + ', as calibrated for this hardware. Nothing else of the radio changes.' }, 'the card');
  eq([U.input, U.output], [20, 9], 'the unit');
});

T('the preview says what and asks; Cancel and Escape send nothing', async () => {
  const U = unit(), B = await radio(U);
  ok(press(B, 'btnDefaults'), 'it cannot be pressed');
  await B.run(50);
  eq([card(B).ask, B.el('defWhat').textContent, B.el('btnDefaults').disabled, B.el('btnDefaults').getAttribute('aria-expanded')],
     [true, PAIR, true, 'true'], 'the preview');
  eq(B.el('defNow').textContent, 'Now: Receive +10.0 dB \u00b7 Transmit +3.0 dB.', 'what it has now');
  ok(press(B, 'btnDefNo'), 'Cancel'); await B.run(50);
  eq([card(B).ask, B.el('btnDefaults').disabled, B.el('btnDefaults').getAttribute('aria-expanded')], [false, false, 'false'], 'after Cancel');
  press(B, 'btnDefaults'); await B.run(50);
  ok(escape(B), 'no key for it'); await B.run(50);
  eq(card(B).ask, false, 'after Escape');
  await B.run(5000);
  eq([asked(B), U.input, U.output], [[], 20, 9], 'asked for anything');
});

T('Restore: once, with what the page shows; the levels the unit read back are shown, and what else was typed stays', async () => {
  const U = unit(); U.slow = 400;
  const B = await radio(U);
  B.el('sqLevel').value = '3'; B.el('sqLevel').oninput();                      /* moved and not applied: another card's */
  B.el('chRx').value = '433.4500'; B.el('chRx').oninput();                      /* typed and not saved */
  B.el('inLevel').value = '40'; B.el('inLevel').oninput();                      /* one of the two: what restoring replaces */
  press(B, 'btnDefaults'); await B.run(50);
  ok(/input gain slider/.test(B.el('defNow').textContent) && /dropped/.test(B.el('defNow').textContent), 'the slider it replaces is not said: ' + B.el('defNow').textContent);
  ok(press(B, 'btnDefYes'), 'Restore'); await B.run(50);
  eq(asked(B), [{ profile: ID, was: { input: 20, output: 9 } }], 'what it asked');
  eq(['btnDefaults', 'btnDefYes', 'btnInput', 'btnOutput', 'btnSquelch', 'btnChannel'].map(id => B.el(id).disabled), [true, true, true, true, true, true], 'while it is under way');
  press(B, 'btnDefYes'); B.el('btnDefYes').onclick({ isTrusted: true, target: B.el('btnDefYes') }); await B.run(50);
  eq(asked(B).length, 1, 'a second click asked again');
  const gets = U.gets;
  await B.run(600);
  ok(U.gets > gets, 'it does not look again at what the unit has');
  eq([B.el('defResult').hidden, B.el('defResult').className, B.el('defResult').textContent],
     [false, 'cal-result good', 'Radio defaults restored: ' + PAIR + ', read back and kept for the next start.'], 'the outcome');
  eq([B.el('inLevel').value, B.el('outLevel').value, B.el('inVal').textContent, B.el('outVal').textContent].map(String), ['47', '6', '+23.5 dB', '0.0 dB'], 'the two sliders');
  eq([String(B.el('sqLevel').value), B.el('sqLevel').dataset.dirty, B.el('chRx').value], ['3', '1', '433.4500'], 'what else was moved or typed');
  eq(card(B), { disabled: true, ask: false, said: 'The radio has its defaults: ' + PAIR + '.' }, 'the card after it');
  eq([U.input, U.output, U.file], [47, 6, true], 'the unit');
});

T('the same again from a page that is older: no change, and it says so', async () => {
  const U = unit(), B = await radio(U), other = await radio(U);
  press(other, 'btnDefaults'); press(other, 'btnDefYes'); await other.run(300);
  eq([U.input, U.output, U.file], [47, 6, true], 'the other page');
  eq(card(B).disabled, false, 'the older page does not know it yet');
  press(B, 'btnDefaults'); press(B, 'btnDefYes'); await B.run(300);
  eq([B.el('defResult').textContent, B.el('defResult').className], ['No changes: the radio has its defaults already.', 'cal-result good'], 'the older page');
  eq([card(B).disabled, String(B.el('inLevel').value), String(B.el('outLevel').value)], [true, '47', '6'], 'and now it shows them');
  const C = await radio(U);
  eq(card(C).disabled, true, 'restored already: nothing to press');
  U.file = false; C.tab('control'); C.tab('radio'); await C.run(100);
  eq(card(C).disabled, false, 'the codec has them, the file not: to be written down');
});

T('refused: the unit\u2019s words, and the form as it was', async () => {
  const U = unit(); U.refuse = 'The hotspot is transmitting: try again when it has stopped';
  const B = await radio(U);
  B.el('outLevel').value = '2'; B.el('outLevel').oninput();
  press(B, 'btnDefaults'); press(B, 'btnDefYes'); await B.run(300);
  eq([B.el('defResult').className, B.el('defResult').textContent], ['cal-result bad', 'Not restored: The hotspot is transmitting: try again when it has stopped.'], 'the outcome');
  eq([String(B.el('outLevel').value), B.el('outLevel').dataset.dirty, card(B).disabled], ['2', '1', false], 'the slider, and the button');
  eq([U.input, U.output], [20, 9], 'the unit');
  U.refuse = '';
  B.el('btnDefYes').onclick({ isTrusted: true, target: B.el('btnDefYes') }); await B.run(300);
  eq(asked(B).length, 1, 'the Restore of a preview that is closed');
});

T('a page that is not what the unit has: refused, and shown again', async () => {
  const U = unit(), B = await radio(U);
  U.input = 25;                                       /* another page set the input gain meanwhile */
  const gets = U.gets;
  press(B, 'btnDefaults'); press(B, 'btnDefYes'); await B.run(300);
  ok(/^Not restored: The levels or the radio defaults of this unit are other ones now/.test(B.el('defResult').textContent), B.el('defResult').textContent);
  ok(U.gets > gets, 'not shown again');
  eq([String(B.el('inLevel').value), U.input, U.output], ['25', 25, 9], 'the slider shows what the unit has');
});

T('none to restore: the unit\u2019s words, and nothing to press', async () => {
  const words = { 'no model': /^There are no radio defaults for this hardware/, 'The hotspot program that runs does not know this yet: it has to be started again': /^The hotspot program/,
    'The levels of this sound card are not the ones the radio defaults were measured with': /not the ones/ };
  for (const [why, said] of Object.entries(words)) {
    const U = unit(); U.why = why;
    const B = await radio(U);
    ok(said.test(card(B).said), why + ': ' + card(B).said);
    eq([card(B).disabled, press(B, 'btnDefaults')], [true, false], why + ': it can be pressed');
    B.el('btnDefYes').onclick({ isTrusted: true, target: B.el('btnDefYes') }); await B.run(300);
    eq(asked(B), [], why + ': asked');
  }
  const U = unit(); U.offered = false;                /* a unit that says nothing of it */
  const B = await radio(U);
  eq([card(B).disabled, card(B).said], [true, 'This unit does not offer radio defaults.'], 'not offered');
  ok(!B.el('radioModel').textContent.includes('defaults'), 'the hardware model');
});

T('not while the output test, a calibration or another change has the radio', async () => {
  const U = unit(); U.mode = 'one';
  const B = await radio(U);
  eq(card(B).disabled, true, 'the output test');
  U.mode = ''; U.cal = true;
  const C = await radio(U);
  eq(card(C).disabled, true, 'a calibration');
  U.cal = false;
  const D = await radio(U);
  press(D, 'btnDefaults'); await D.run(50);
  D.el('chRx').value = '433.4500'; D.el('chRx').oninput();
  D.click('btnChannel'); await D.run(5);
  eq([D.el('btnDefYes').disabled, press(D, 'btnDefYes')], [true, false], 'while another change is under way');
  await D.run(500);
  eq(asked(D), [], 'asked');
});

T('only a real click restores', async () => {
  const U = unit(), B = await radio(U);
  press(B, 'btnDefaults'); await B.run(50);
  ok(B.click('btnDefYes', false), 'the button'); await B.run(300);
  eq([asked(B), U.input], [[], 20], 'a click that a script made');
});

T('a guest has none of it, and neither has the page of the hotspot program itself', async () => {
  for (const o of [{ session: 401 }, { at: '/' }]) {
    const U = unit(), B = await open(Object.assign({ reply: U.reply }, o));
    await B.run(5000);
    eq([B.asked.filter(q => /\/dashboard\/radio/.test(q.url)).length, asked(B).length], [0, 0], o.at ? 'its own page' : 'a guest');
    if (!o.at) ok(B.el('page-radio').gone, 'a guest has the page');
  }
});

(async () => {
  for (const [name, f] of tests) {
    what = name;
    try { await f(); } catch (e) { ok(false, `it stopped: ${e && e.stack ? e.stack.split('\n').slice(0, 4).join(' | ') : e}`); }
  }
  console.log(`defaults: ${checks} checks, ${failed} failed — ${failed ? 'FAIL' : 'ok'}`);
  process.exit(failed ? 1 : 0);
})();
