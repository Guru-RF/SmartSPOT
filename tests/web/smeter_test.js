#!/usr/bin/env node
/* smeter_test.js — what the S-meter of web/app.js shows for every RSSI there is, for its two readings:
   Dummy load (the NoTenna2 one, as it always was) and External antenna (the scale of a TailChaser simplex
   station). The page's own functions are run, taken out of app.js as they are; no browser, no network.

     node tests/web/smeter_test.js
     TAILCHASER=/path/to/TailChaser node tests/web/smeter_test.js
         ... and compared, value by value, with what that checkout itself makes of it at the commit the scale
         was read from: its page's own function, with the two ends its own source has as default. Nothing of
         TailChaser is in this repository. */
'use strict';
const fs = require('fs'), path = require('path'), vm = require('vm'), { execFileSync } = require('child_process');
const COMMIT = 'd18734d91e49c8f0c642d0dac0f4bd4ff30e1eea';
const js = fs.readFileSync(process.env.APP_JS || path.join(__dirname, '../../web/app.js'), 'utf8');

let checks = 0, failed = 0;
function ok(cond, what) { checks++; if (!cond) { failed++; if (failed <= 40) console.log('FAIL ' + what); } }
function eq(got, want, what) { ok(Object.is(got, want), `${what}: got ${got}, wanted ${want}`); }

/* the functions, from their first line to the brace that ends them, and the constants before them */
const from = js.indexOf('const SM_SEGS'), to = js.indexOf('function renderSmeter()');
ok(from > 0 && to > from, 'app.js has the S-meter where it was');
const page = vm.createContext({ S: null, Math });
vm.runInContext(js.slice(from, to) + '\nthis.smLevel = smLevel; this.smLabel = smLabel; this.SM_SEGS = SM_SEGS;', page);
const at = (radio, rssi) => { page.S = radio === undefined ? null : { radio }; return page.smLevel(rssi); };
const DUMMY = { smeter_notenna2: true, smeter_rssi_lo: 79, smeter_rssi_hi: 100 };
const EXTERNAL = { smeter_notenna2: false, smeter_rssi_lo: 79, smeter_rssi_hi: 100 };

eq(page.SM_SEGS, 15, 'S1 to S9, then +10 to +60: 15 segments');

/* ---- Dummy load: exactly what it was before there was a choice (the earlier arithmetic, written out again) ---- */
const was = (rssi, lo, hi) => hi <= lo ? 0 : Math.max(0, Math.min(15, Math.round(1 + (rssi - lo) / (hi - lo) * 12)));
for (const [lo, hi] of [[79, 100], [63, 117], [0, 255], [80, 81], [100, 79], [90, 90]])
  for (let v = 0; v <= 255; v++) eq(at({ smeter_notenna2: true, smeter_rssi_lo: lo, smeter_rssi_hi: hi }, v), was(v, lo, hi), `dummy load ${lo}..${hi}, RSSI ${v}`);
eq(at(DUMMY, 79), 1, 'dummy load, 100 mW'); eq(at(DUMMY, 100), 13, 'dummy load, 5 W: S9+40');
eq(at({}, 100), 13, 'a hotspot program that does not say which: the dummy load, 79 to 100');

/* ---- External antenna: 79 is S1 and 100 is S9+60, rounded, never under S1 nor over S9+60 ---- */
const table = { 0: 1, 78: 1, 79: 1, 80: 2, 81: 2, 82: 3, 83: 4, 84: 4, 85: 5, 86: 6, 87: 6, 88: 7, 89: 8, 90: 8, 91: 9, 92: 10, 93: 10,
                94: 11, 95: 12, 96: 12, 97: 13, 98: 14, 99: 14, 100: 15, 101: 15, 255: 15 };       /* worked out by hand */
for (const [v, l] of Object.entries(table)) eq(at(EXTERNAL, +v), l, `external antenna, RSSI ${v}`);
for (let v = 1; v <= 255; v++) ok(at(EXTERNAL, v) >= at(EXTERNAL, v - 1), `external antenna: RSSI ${v} is not less than ${v - 1}`);
eq(page.smLabel(100, at(EXTERNAL, 100)), 'S9+60 · 100', 'what it says at the top');
eq(page.smLabel(79, at(EXTERNAL, 79)), 'S1 · 79', 'what it says at the bottom');
eq(page.smLabel(91, at(EXTERNAL, 91)), 'S9 · 91', 'what it says at S9');
/* the ends the owner gave the dummy load are the dummy load's */
for (const [lo, hi] of [[63, 117], [0, 255], [100, 79], [90, 90], [undefined, undefined]])
  for (let v = 0; v <= 255; v++)
    eq(at({ smeter_notenna2: false, smeter_rssi_lo: lo, smeter_rssi_hi: hi }, v), at(EXTERNAL, v), `external antenna with a dummy load of ${lo}..${hi}, RSSI ${v}`);
ok([...Array(256).keys()].some(v => at(EXTERNAL, v) !== Math.round(v / 255 * 15)), 'it is not the raw 0 to 255 any more');

/* ---- no reading is no reading ---- */
for (const r of [DUMMY, EXTERNAL, {}, undefined]) { eq(at(r, -1), -1, 'nothing received'); eq(at(r, null), -1, 'no reading'); eq(at(r, undefined), -1, 'no reading'); }
eq(page.smLabel(-1, -1), '—', 'and it says so');

/* ---- against TailChaser itself ---- */
if (process.env.TAILCHASER) {
  const show = (f) => execFileSync('git', ['-C', process.env.TAILCHASER, 'show', `${COMMIT}:${f}`], { encoding: 'utf8', maxBuffer: 1 << 26 });
  const status = show('src/status.c'), config = show('src/config.c'), simplex = show('config/simplex.conf.example');
  const fn = status.match(/function sl\(g,r\)\{[^}]*\}/), name = status.match(/function sn\(l\)\{[^}]*\}/);
  const lo = config.match(/rssi_lo\s*=\s*(\d+)/), hi = config.match(/rssi_hi\s*=\s*(\d+)/);
  ok(fn && name && lo && hi, 'its source has the two functions and the two ends');
  eq(+lo[1], 79, 'its S1'); eq(+hi[1], 100, 'its S9+60');
  const said = simplex.split('\n').filter(l => /^\s*rssi_(lo|hi)\s*=/.test(l));
  eq(said.length, 0, 'its simplex example sets no other ones');
  const its = vm.createContext({ Math });
  vm.runInContext(fn[0] + name[0] + ';this.sl=sl;this.sn=sn', its);
  const g = { rssi_lo: +lo[1], rssi_hi: +hi[1] };
  for (let v = 0; v <= 255; v++) {
    eq(at(EXTERNAL, v), its.sl(g, v), `RSSI ${v} against TailChaser ${COMMIT.slice(0, 7)}`);
    eq(page.smLabel(v, at(EXTERNAL, v)), its.sn(its.sl(g, v)) + ' · ' + v, `the name at RSSI ${v}`);
  }
  console.log(`smeter: compared with TailChaser ${COMMIT}: rssi_lo ${lo[1]}, rssi_hi ${hi[1]}, 256 values`);
} else console.log('smeter: TAILCHASER is not set: only the values written down here');

console.log(`smeter: ${checks} checks, ${failed} failed`);
process.exit(failed ? 1 : 0);
