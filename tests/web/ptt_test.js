#!/usr/bin/env node
/* ptt_test.js — the PTT button of /app/ (web/app/ptt.js): what it shows, when it asks the hotspot for the key, and when it gives
   the key back.

     node tests/web/ptt_test.js

   The script runs as it is, with a clock that only moves when the test says so, a stand-in for the hotspot that answers a
   key-down when it is told to, and a microphone that has the end of what was said out 100 ms after it is let go. What the
   hotspot can answer is read from its source (src/remote.c). Nothing here is keyed. */
'use strict';
const { ROOT, T, ok, eq, main, Clock, load, read } = require('./app_rig.js');

const clock = new Clock();
const PTT = load(['ptt.js'], 'PTT', { ...clock.api(), Date: { now: () => clock.now } });
const BUSY = (owner) => ({ session: 7, granted: false, owner });
const MINE = { session: 7, granted: true, owner: 'remote' };

/* A button, and what it did: 'down' and 'up' are what the hotspot was asked, 'mic' and 'mute' what the microphone was told. */
function button(ready = true) {
  const b = { did: [], seen: [], waits: [] };
  const show = () => { const s = b.key.state; if (b.seen[b.seen.length - 1] !== s) b.seen.push(s); };
  b.key = new PTT.Button({
    ptt: (on) => { b.did.push(on ? 'down' : 'up'); return new Promise((done) => { if (on) b.waits.push(done); else done({ ok: true, result: {} }); }); },
    mic: (on) => { b.did.push(on ? 'mic' : 'mute'); return on ? Promise.resolve() : new Promise((done) => clock.api().setTimeout(done, 100)); },
    show,
  });
  b.answer = async (r) => { b.waits.shift()(r); await clock.run(0); };
  b.yes = async () => { await b.answer({ ok: true, result: { granted: true } }); b.key.event(MINE); };
  if (ready) b.key.ready(true);
  b.did = []; b.seen = [];
  return b;
}

main('ptt_test', async () => {
  T('nobody to talk to');
  let b = button(false), k = b.key;
  k.ready(false, 'No connection');
  eq([k.state, k.text], ['off', ['No connection', '']], 'it says so');
  k.press(); k.release(); await clock.run(5000);
  eq(b.did, [], 'and asks for nothing: no key, no microphone');
  k.ready(true);
  eq([k.state, k.text[0]], ['free', 'Hold to talk'], 'there is one');

  T('an over');
  b = button(); k = b.key;
  k.press();
  eq([k.state, k.text[0], b.did], ['asking', 'One moment\u2026', ['mic', 'down']], 'pressed: the key is asked for, and it does not say that it is on the air');
  await clock.run(300); eq(k.state, 'asking', '... for as long as there is no answer');
  clock.now = 1000; await b.yes();
  eq([k.state, k.text[0], k.since], ['talking', 'On the air', 1000], 'the hotspot said yes');
  await clock.run(60000); eq([k.state, b.did], ['talking', ['mic', 'down']], 'for as long as it is held');
  k.release();
  eq([k.state, k.text[0], b.did], ['ending', 'Sending the end\u2026', ['mic', 'down', 'mute']], 'let go: the last word first');
  await clock.run(99); ok(!b.did.includes('up'), 'and not the key before it');
  await clock.run(1); eq(b.did, ['mic', 'down', 'mute', 'up'], 'then the key');
  k.event(BUSY('none')); eq(k.state, 'free', 'the channel is free again');
  await clock.run(5000);
  eq([b.did.length, b.seen], [4, ['asking', 'talking', 'ending', 'free']], 'one key-down and one key-up, and these states');

  T('somebody else has the channel');
  for (const [owner, says] of Object.entries(PTT.WHO)) {
    b = button(); k = b.key;
    k.event(BUSY(owner));
    eq([k.state, k.text], ['busy', ['Busy', says]], owner);
    k.event(BUSY('none')); eq(k.state, 'free', `${owner}: gone`);
  }

  T('refused');
  b = button(); k = b.key;
  k.event(BUSY('rf')); k.press(); await b.answer({ ok: false, error: 'busy: rf' });
  eq([k.state, k.text], ['refused', ['Not now', 'Somebody is on the radio']], 'it says why');
  eq(b.did, ['mic', 'down', 'mute'], 'the microphone is off, and there is no key to give back');
  k.event(BUSY('none')); await clock.run(5000);
  eq([k.state, b.did.length], ['refused', 3], 'the channel is free while the button is still down: nobody is put on the air by that');
  k.release(); eq([k.state, b.did.length, k.note], ['free', 3, ''], 'let go');
  k.press(); await b.yes(); eq(k.state, 'talking', 'and pressed again');
  b = button(); k = b.key;
  k.press(); await b.answer({ ok: false, error: 'busy: parrot' }); k.release();
  eq([k.state, k.note], ['free', 'The internal parrot is armed'], 'what the button does not show by itself stays to be read');

  T('the radio comes first');
  b = button(); k = b.key;
  k.press(); await b.yes();
  k.event({ ...BUSY('rf'), why: 'rf' });
  eq([k.state, k.text[1]], ['refused', 'Somebody came in on the radio'], 'the key is gone, and it says who has it');
  eq(b.did, ['mic', 'down', 'mute'], 'nothing more is said, and no key-up for a key that is not there');
  k.event(BUSY('none')); eq(k.state, 'refused', 'the radio is quiet again: still not on the air');
  k.release(); eq([k.state, k.note], ['free', 'Somebody came in on the radio'], 'let go');
  await clock.run(5000); eq(b.did.length, 3, '... and that is all');
  for (const why of Object.keys(PTT.TAKEN)) {
    b = button(); k = b.key; k.press(); await b.yes(); k.event({ ...BUSY('none'), why });
    eq(k.text[1], PTT.TAKEN[why], `taken: ${why}`);
  }
  b = button(); k = b.key;
  k.press(); await b.yes(); k.release(); k.event({ ...BUSY('rf'), why: 'rf' }); await clock.run(1000);
  eq([k.state, k.note, b.did.includes('up')], ['busy', 'Somebody came in on the radio', false], 'taken while the end was on its way out');

  T('a short press');
  b = button(); k = b.key;
  k.press(); k.release();
  eq([k.state, b.did], ['asking', ['mic', 'down', 'mute']], 'let go before there was an answer: it is not known whose the key is');
  await clock.run(400); ok(!b.did.includes('up'), 'so nothing is given back yet');
  await b.yes(); await clock.run(0);
  eq(b.did, ['mic', 'down', 'mute', 'up'], 'the answer was yes: and then it is given back');
  k.event(BUSY('none')); eq(k.state, 'free', 'nothing stays down');
  b = button(); k = b.key;
  k.press(); k.release(); await b.answer({ ok: false, error: 'busy: net' }); await clock.run(1000);
  eq([k.state, b.did.includes('up')], ['free', false], 'the answer was no: there is nothing to give back');
  b = button(); k = b.key;
  k.press(); k.release(); await b.answer({ ok: true }); eq(k.state, 'ending', 'yes, before the last word is out');
  await clock.run(100); eq(b.did.filter((x) => x === 'up').length, 1, '... which goes first here too');

  T('pressed again before the end was out');
  b = button(); k = b.key;
  k.press(); await b.yes(); k.release(); await clock.run(50); k.press();
  eq([k.state, b.did], ['asking', ['mic', 'down', 'mute', 'mic', 'down']], 'it is asked for again');
  await b.yes(); await clock.run(5000);
  eq([k.state, b.did.includes('up')], ['talking', false], 'the same over goes on: the first letting go takes nothing away any more');
  k.release(); await clock.run(100); eq(b.did.filter((x) => x === 'up').length, 1, 'the second one does');

  T('no answer');
  b = button(); k = b.key;
  k.press(); await b.answer({ ok: false, error: 'timeout' });
  eq([k.state, k.text[1], b.did], ['refused', 'The hotspot did not answer', ['mic', 'down', 'up', 'mute']], 'the key is given back, should it be there all the same');

  T('out of sight');
  b = button(); k = b.key;
  k.press(); await b.yes(); k.drop();
  eq([k.state, b.did], ['free', ['mic', 'down', 'up', 'mute']], 'the key at once, and no waiting: a browser may stop the page at any moment');
  await clock.run(5000); eq(b.did.length, 4, 'once');
  b = button(); k = b.key;
  k.press(); k.drop(); eq(b.did, ['mic', 'down', 'up', 'mute'], 'also when there is no answer yet');
  await b.answer({ ok: true, result: { granted: true } }); eq(k.state, 'free', 'which then changes nothing');
  k.press(); await b.yes(); eq(k.state, 'talking', 'and the next press is one like any other');
  b = button(); b.key.drop(); eq(b.did, [], 'nothing was pressed: nothing is said');

  T('the connection goes');
  b = button(); k = b.key;
  k.press(); await b.yes(); k.ready(false, 'No connection');
  eq([k.state, k.text[0], k.note], ['off', 'No connection', 'The connection to the hotspot was lost'], 'it says so');
  k.release(); await clock.run(1000); ok(!b.did.includes('up'), 'and nothing is asked of who is not there');
  k.ready(true); eq(k.state, 'free', 'back again: nobody talks');
  b = button(); k = b.key;
  k.press(); k.ready(false, 'No connection'); k.ready(true); await b.answer({ ok: false, error: 'the connection was lost' });
  eq(k.state, 'refused', 'still held: it wants a new press'); k.release(); k.press(); eq(k.state, 'asking', '... which it takes');
  k = button().key; k.press(); k.press(); k.press(); eq(k.turn, 1, 'one press is one, however often it is told');

  T('toggle');
  b = button(); k = b.key; k.switchMode();
  eq([k.toggle, k.text[0], b.did], [true, 'Tap to talk', []], 'switching modes does not key');
  k.press(); await b.yes(); await clock.run(5000);
  eq([k.state, k.down], ['talking', true], 'one tap');
  k.press(); await clock.run(100); k.event(BUSY('none'));
  eq([k.down, b.did], [false, ['mic', 'down', 'mute', 'up']], 'next tap releases after the tail');
  k.press(); await b.answer({ ok: false, error: 'busy: rf' });
  eq([k.down, k.mine, k.note], [false, false, PTT.WHO.rf], 'a refused toggle is over');
  k.press(); await b.yes(); k.event({ ...BUSY('rf'), why: 'rf' });
  eq([k.down, k.mine, k.state], [false, false, 'busy'], 'a preempted toggle is over');
  k.press(); await b.yes(); k.ready(false, 'No connection'); k.ready(true);
  eq([k.down, k.mine, k.state], [false, false, 'free'], 'a new connection needs a new tap');
  k.press(); k.switchMode();
  eq([k.toggle, k.down, b.did.slice(-2)], [false, false, ['up', 'mute']], 'switching to hold cancels even a pending key request');
  await b.yes();
  eq([k.state, k.mine], ['free', false], 'neither a late answer nor its event restores the key');

  T('the words of the hotspot');
  const c = read(ROOT, 'src/remote.c'), can = (re) => [...new Set([...c.matchAll(re)].map((m) => m[1]))].sort();
  const busy = can(/return "(busy: \w+)"/g), owners = c.match(/OWNER\[\] = \{([^}]*)\}/)[1].match(/\w+/g);
  const taken = can(/let_go\(r, "(\w+)"/g);
  ok(busy.length >= 8 && taken.length >= 3 && owners.length === 5, `they were found: ${busy}; ${taken}; ${owners}`);
  eq(busy.filter((x) => !PTT.NOT_NOW[x]), [], 'every reason to refuse has a sentence');
  eq(taken.filter((x) => !PTT.TAKEN[x]), [], 'every reason to take the key back');
  eq(owners.filter((x) => x !== 'none' && !PTT.WHO[x]), [], 'and everybody who can have the channel');
  eq([Object.keys(PTT.NOT_NOW).filter((x) => x !== 'timeout' && !busy.includes(x)), Object.keys(PTT.WHO).filter((x) => !owners.includes(x)), Object.keys(PTT.TAKEN).filter((x) => !taken.includes(x))],
     [[], [], []], 'and there are no sentences for what it never says');
});
