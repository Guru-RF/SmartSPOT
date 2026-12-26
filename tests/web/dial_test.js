#!/usr/bin/env node
/* dial_test.js — the dial of /app/ (web/app/dial.js): what a finger makes of it, what frequencies it gives, and when one of
   them is sent to the hotspot.

     node tests/web/dial_test.js

   The script runs as it is, with a clock that only moves when the test says so and a stand-in for the hotspot, which has the
   channel or refuses it. The frequencies are held to what the dashboard's Radio tab writes (web/app.js), and to what the hotspot
   program takes (src/radioctl.c). */
'use strict';
const { ROOT, WEB, T, ok, eq, main, Clock, load, read } = require('./app_rig.js');
const last = (a) => a[a.length - 1];

const clock = new Clock();
const DIAL = load(['dial.js'], 'DIAL', clock.api());
const BAND = [430000000, 440000000];

/* a finger that goes round the knob from one angle to another, a little at a time */
function sweep(knob, from, to, by = 3, size = 100, at = 0.8) {
  let n = 0;
  const way = Math.sign(to - from) || 1;
  for (let a = from; way * (to - a) > 1e-9;) {
    a = way * (to - a) < by ? to : a + way * by;
    n += knob.move(Math.cos(a * Math.PI / 180) * size * at, Math.sin(a * Math.PI / 180) * size * at, size);
  }
  return n;
}
const put = (knob, a, size = 100) => knob.put(Math.cos(a * Math.PI / 180) * size * 0.8, Math.sin(a * Math.PI / 180) * size * 0.8);

/* a tuner with a hotspot that answers when it is told to */
function tuner(on = { rx: 434925000, tx: 434925000, wide: false }, lim = BAND) {
  const t = { sent: [], shown: 0, answer: null };
  t.dial = new DIAL.Tuner({ send: (c) => { t.sent.push({ ...c }); return new Promise((yes, no) => { t.answer = yes; t.dies = no; }); }, show: () => { t.shown++; } });
  t.dial.has(on, lim);
  return t;
}

main('dial_test', async () => {
  T('how a frequency is written');
  eq([434925000, 434931250, 145000000, 433987500, 430000000].map(DIAL.mhz), ['434.9250', '434.93125', '145.0000', '433.9875', '430.0000'], 'as on the Radio tab');
  eq(DIAL.STEPS.map(DIAL.step), ['6.25 kHz', '12.5 kHz', '25 kHz', '100 kHz', '1 MHz'], 'what one click can be');
  const radio = read(WEB, 'app.js'), theirs = new Function('return ' + radio.match(/const mhz = (.*);\n/)[1])();
  let same = true;
  for (let hz = 144000000; hz < 146000000; hz += 6250) same = same && DIAL.mhz(hz) === theirs(hz);
  ok(same, 'every frequency of a band is written as the Radio tab writes it');

  T('what can be set');
  eq(DIAL.bounds(BAND), BAND, 'the limits, when they can be set themselves');
  eq(DIAL.bounds([430001000, 439999000]), [430006250, 439993750], 'else the first that can, inside of them');
  eq([DIAL.bounds(null), DIAL.bounds([440000000, 430000000]), DIAL.bounds([434925100, 434925200])], [null, null, null], 'nothing, between limits that leave nothing');
  ok(DIAL.STEPS.every((s) => s % DIAL.RASTER === 0), 'every step is a multiple of 6.25 kHz');
  eq((read(ROOT, 'src/radioctl.c').match(/[rt]x % (\d+)/g) || []).map((x) => +x.split('% ')[1]), [DIAL.RASTER, DIAL.RASTER], 'which is what the hotspot program takes (src/radioctl.c)');

  T('clicks');
  eq(DIAL.STEPS.map((s) => DIAL.turned(434925000, 1, s, BAND)), [434931250, 434937500, 434950000, 435025000, 435925000], 'one up');
  eq(DIAL.STEPS.map((s) => DIAL.turned(434925000, -2, s, BAND)), [434912500, 434900000, 434875000, 434725000, 432925000], 'two down');
  eq([DIAL.turned(434926000, 1, 12500, BAND), DIAL.turned(434926000, -1, 12500, BAND)], [434931250, 434925000], 'one that is not on the raster goes to it first, up or down');
  eq([DIAL.turned(434926000, 3, 12500, BAND), DIAL.turned(434926000, -3, 12500, BAND)], [434956250, 434900000], '... and only the first click is that');
  eq([DIAL.turned(439900000, 1, 1000000, BAND), DIAL.turned(430100000, -1, 1000000, BAND)], [440000000, 430000000], 'never past a limit');
  eq([DIAL.turned(440000000, 1, 6250, BAND), DIAL.turned(430000000, -5, 6250, BAND)], [440000000, 430000000], 'at the limit it stays there');
  eq([DIAL.turned(446000000, 1, 25000, BAND), DIAL.turned(446000000, -1, 25000, BAND), DIAL.turned(400000000, -1, 25000, BAND), DIAL.turned(400000000, 1, 25000, BAND)],
     [446000000, 440000000, 400000000, 430000000], 'a channel outside the limits: only the way back to them');
  eq([DIAL.turned(434925000, 0, 25000, BAND), DIAL.turned(434925000, 4, 25000, null)], [434925000, 434925000], 'no click, or no limits known: nothing');
  let wrong = 0, seed = 7;
  const any = (n) => { seed = (seed * 1103515245 + 12345) % 2147483648; return seed % n; };
  for (let i = 0; i < 20000; i++) {
    const lo = 430000000 + any(5000000), hi = lo + any(5000000), hz = 429000000 + any(12000000), n = any(41) - 20, by = DIAL.STEPS[any(DIAL.STEPS.length)];
    const to = DIAL.turned(hz, n, by, [lo, hi]);
    if (to !== hz && (to < lo || to > hi || to % DIAL.RASTER)) wrong++;
    if (Math.sign(to - hz) * Math.sign(n) < 0) wrong++;
  }
  eq(wrong, 0, 'whatever the limits, the channel and the clicks: inside, on the raster, and the way it was turned');

  T('a finger');
  let k = new DIAL.Knob();
  put(k, 0);
  eq([sweep(k, 0, 91), sweep(k, 91, 0)], [90 / DIAL.NOTCH, -90 / DIAL.NOTCH], 'clockwise is up, and back is down');       /* (one degree more than the last click needs) */
  k = new DIAL.Knob(); put(k, 120);
  eq(sweep(k, 120, 120 + 721), 720 / DIAL.NOTCH, 'round and round, past the place where the angle starts again');
  k = new DIAL.Knob(); put(k, -170);
  eq(sweep(k, -170, -170 - 361), -360 / DIAL.NOTCH, '... and the other way');
  for (const by of [1, 7, 40]) { k = new DIAL.Knob(); put(k, 10); eq(sweep(k, 10, 311, by), 300 / DIAL.NOTCH, `fast or slow (${by} degrees at a time)`); }
  k = new DIAL.Knob(); put(k, 0); sweep(k, 0, 60); k.lift(); put(k, 200);
  eq([k.move(Math.cos(200 * Math.PI / 180) * 80, Math.sin(200 * Math.PI / 180) * 80, 100), sweep(k, 200, 201 + DIAL.NOTCH * 2)], [0, 2], 'put down somewhere else it turns nothing, and goes on from there');
  k = new DIAL.Knob(); put(k, 0);
  eq([sweep(k, 0, DIAL.NOTCH - 1), sweep(k, DIAL.NOTCH - 1, DIAL.NOTCH + 1)], [0, 1], 'less than a click is kept for the next');
  k = new DIAL.Knob(); put(k, 0);
  eq([k.move(3, 4, 100), k.move(-5, -3, 100), k.move(0, 80, 100)], [0, 0, 90 / DIAL.NOTCH], 'over the middle it says nothing of a direction');
  k = new DIAL.Knob();
  eq(k.move(50, 50, 100), 0, 'a finger that was never put down turns nothing');
  k.click(2); eq(k.angle, 2 * DIAL.NOTCH, 'a wheel or a key turns the knob too');

  T('simplex');
  let t = tuner(), d = t.dial;
  eq([d.split, d.fixed, d.at.rx], [false, false, 434925000], 'as the radio is');
  ok(d.turn('rx', 1), 'it turns');
  eq([d.at, t.sent.length], [{ rx: 434937500, tx: 434937500, wide: false }, 0], 'transmit goes along, and nothing is sent yet');
  await clock.run(DIAL.REST - 100); d.turn('rx', 1); await clock.run(DIAL.REST - 1);
  eq(t.sent, [], 'not while it is turned');
  await clock.run(1);
  eq(t.sent, [{ rx: 434950000, tx: 434950000, wide: false }], 'once, when it rests');
  eq([d.busy, d.fixed, d.turn('rx', 1), d.at.rx], [true, true, false, 434950000], 'it stands still until there is an answer');
  t.answer({ ok: true, said: 'The radio is on the new channel, and keeps it.' }); await clock.run(0);
  eq([d.busy, d.to, d.on.rx, d.said], [false, null, 434950000, 'The radio is on the new channel, and keeps it.'], 'the radio has it');
  await clock.run(5000);
  eq(t.sent.length, 1, 'and it is not sent again');

  T('a finger that stays on it');
  t = tuner(); d = t.dial;
  d.hold(); d.turn('rx', 3); await clock.run(20000);
  eq(t.sent, [], 'nothing is sent while it is held');
  d.release(); await clock.run(DIAL.REST - 1); eq(t.sent.length, 0, 'nor at once');
  await clock.run(1); eq(t.sent.map((c) => c.rx), [434962500], 'but when it rests');

  T('turned back');
  t = tuner(); d = t.dial;
  d.turn('rx', 2); d.turn('rx', -2); await clock.run(5000);
  eq([t.sent, d.to, d.said], [[], null, ''], 'to where it was: nothing is sent');

  T('split');
  t = tuner({ rx: 438800000, tx: 431200000, wide: true }); d = t.dial;
  ok(d.split, 'two frequencies');
  d.turn('rx', 1); eq(d.at, { rx: 438812500, tx: 431200000, wide: true }, 'receive, by itself');
  d.turn('tx', -1); eq(d.at, { rx: 438812500, tx: 431187500, wide: true }, 'transmit, by itself');
  await clock.run(DIAL.REST);
  eq(t.sent, [{ rx: 438812500, tx: 431187500, wide: true }], 'both, with the width that the radio has');
  t.answer({ ok: true }); await clock.run(0);
  t = tuner({ rx: 434950000, tx: 434925000, wide: false }); d = t.dial;
  d.turn('tx', 2); eq([d.at.rx === d.at.tx, d.split], [true, true], 'turned to the same: they are still two');
  d.turn('tx', 1); eq(d.at, { rx: 434950000, tx: 434962500, wide: false }, '... and one can go on past the other');
  d.turn('tx', -1); await clock.run(DIAL.REST); t.answer({ ok: true }); await clock.run(0);
  eq(d.split, false, 'once the radio has them the same, it is simplex');

  T('how wide');
  t = tuner(); d = t.dial;
  d.width(true);
  eq(t.sent, [{ rx: 434925000, tx: 434925000, wide: true }], 'chosen from a list: at once');
  t.answer({ ok: true }); await clock.run(0); eq(d.on.wide, true, 'and it is so');
  d.turn('rx', 1); d.width(false);
  eq(t.sent[1], { rx: 434937500, tx: 434937500, wide: false }, 'with what was turned and not sent yet');
  await clock.run(5000); eq(t.sent.length, 2, '... which is not sent a second time');

  T('refused');
  t = tuner(); d = t.dial;
  d.turn('rx', 1); await clock.run(DIAL.REST); t.answer({ ok: false, error: 'the radio is transmitting' }); await clock.run(0);
  eq([d.failed, d.said, d.at.rx, d.on.rx], [true, 'Not saved: the radio is transmitting.', 434937500, 434925000], 'it is said, and what was turned is kept');
  await clock.run(60000); eq(t.sent.length, 1, 'it is not tried again by itself');
  d.go(); eq([t.sent.length, t.sent[1].rx], [2, 434937500], 'but when somebody says so');
  t.dies(new Error('x')); await clock.run(0); eq(d.said, 'Not saved: the unit did not answer.', 'no answer at all');
  d.back(); eq([d.at.rx, d.said, d.failed], [434925000, '', false], 'or it is left as it is');
  d.turn('rx', 1); await clock.run(DIAL.REST); t.answer({ ok: false, error: 'x' }); await clock.run(0); d.turn('rx', 1);
  eq([d.failed, d.said], [false, ''], 'turned on after that');
  await clock.run(DIAL.REST); eq(last(t.sent).rx, 434950000, '... it is sent when it rests, like any other');

  T('not now');
  t = tuner(null, null); d = t.dial;
  eq([d.fixed, d.turn('rx', 1), d.at], [true, false, null], 'nothing is known of the radio: it does not turn');
  d.width(true); d.go(); await clock.run(5000); eq(t.sent, [], '... and nothing is sent');
  d.has({ rx: 434925000, tx: 434925000, wide: false }, null); eq([d.fixed, d.turn('rx', 1)], [true, false], 'nor without limits');
  d.has({ rx: 434925000, tx: 434925000, wide: false }, [440000000, 430000000]); eq(d.fixed, true, 'nor when they leave nothing');
  t = tuner(); d = t.dial;
  d.turn('rx', 5); d.locked('Not while you talk.');
  eq([d.fixed, d.lock, d.at.rx, d.turn('rx', 1)], [true, 'Not while you talk.', 434925000, false], 'the key went down: what was not sent is not sent any more');
  await clock.run(5000); eq(t.sent, [], '... also not later');
  d.locked(''); ok(d.turn('rx', 1), 'and after that it turns again');
  t = tuner(); d = t.dial;
  d.turn('rx', 1); await clock.run(DIAL.REST); d.locked('Not while you talk.'); t.answer({ ok: true, said: 'set' }); await clock.run(0);
  eq([d.on.rx, d.said], [434937500, 'set'], 'what is on its way already stays, and its answer counts');

  T('another hand, and a lost connection');
  t = tuner(); d = t.dial;
  d.has({ rx: 433450000, tx: 433450000, wide: true }, BAND); eq(d.at.rx, 433450000, 'the channel was set elsewhere: it is shown');
  d.turn('rx', 1); d.has({ rx: 433462500, tx: 433462500, wide: true }, BAND); eq(d.to, null, '... to just this one: there is nothing left to send');
  await clock.run(5000); eq(t.sent, [], '... and nothing is');
  d.turn('rx', 1); d.has(null, null); await clock.run(5000);
  eq([t.sent, d.at], [[], null], 'the connection went: what was not sent is gone');
  t = tuner(); d = t.dial;
  d.turn('rx', 1); await clock.run(DIAL.REST); d.has(null, null); d.has({ rx: 434925000, tx: 434925000, wide: false }, BAND);
  t.answer({ ok: true, said: 'late' }); await clock.run(0);
  eq([d.on.rx, d.said, d.busy], [434925000, '', false], 'an answer from before that says nothing of now');

  T('a turn that was cut off');
  const two = { rx: 438800000, tx: 431200000, wide: true }, one = { rx: 434925000, tx: 434925000, wide: false };
  t = tuner(two); d = t.dial;
  d.hold(); d.turn('tx', 2); ok(d.held, 'a finger is on it'); d.has(null, null); d.has(two, BAND);
  eq([d.held, d.at], [false, two], 'the connection went, and is back: the finger that is still there turns nothing any more');
  d.release(); await clock.run(5000); eq(t.sent, [], '... and nothing is sent when it is lifted');
  d.hold(); ok(d.held && d.turn('tx', 1), 'put down again it turns');
  t = tuner(one); d = t.dial;
  d.hold(); d.turn('rx', 2); d.locked('Not while you talk.'); d.locked(''); eq([d.held, d.at], [false, one], 'the key went down under it: the same');
  t = tuner(one); d = t.dial;
  d.hold(); d.turn('rx', 2); d.has(two, BAND); eq([d.held, d.at], [false, two], 'another hand made two frequencies of it: what was turned as one is neither of them');
  d.hold(); d.turn('rx', 2); d.has(one, BAND); eq([d.held, d.at], [false, one], '... nor the other way round');
  d.hold(); d.turn('rx', 2); d.has({ ...one, rx: 433450000, tx: 433450000 }, BAND); eq([d.held, d.at.rx], [true, 434950000], 'only set to another one: the finger goes on, and the last of the two hands counts');
  d.release(); await clock.run(DIAL.REST); d.has(two, BAND); eq([d.busy, d.to.rx], [true, 434950000], 'while it is being set it is not cut off by what the radio says of itself');
  t.answer({ ok: true, said: 'set' }); await clock.run(0); eq([d.said, d.at.rx], ['set', 434950000], '... and the answer counts');
});
