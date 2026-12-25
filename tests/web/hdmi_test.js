#!/usr/bin/env node
/* hdmi_test.js — the screen on HDMI (image/setup/smartspot_setup/hdmiview.py) words and counts things by the rules of
   this page: the S-meter, where an over is, who talks, a frequency, a level, what a link and a Button are called, and
   whether a Button can be pressed. They are written there once more, in Python. This holds the two together.

   The page's own functions are run, taken out of web/app.js as they are, on a list of cases; what they say is in
   tests/web/hdmi_rules.json. Here that file is compared with what the page says now: when the page changes one of these
   rules, this fails. image/tests/test_hdmiview.py compares the same file with what the screen says: when the screen
   differs from the page, that fails. No browser, no network.

     node tests/web/hdmi_test.js            compare
     node tests/web/hdmi_test.js --write    write hdmi_rules.json anew (after a rule of the page was changed on purpose;
                                            then the screen is brought in line until its test passes again) */
'use strict';
const fs = require('fs'), path = require('path'), vm = require('vm');
const js = fs.readFileSync(process.env.APP_JS || path.join(__dirname, '../../web/app.js'), 'utf8');
const FILE = path.join(__dirname, 'hdmi_rules.json');

let checks = 0, failed = 0;
function ok(cond, what) { checks++; if (!cond) { failed++; if (failed <= 40) console.log('FAIL ' + what); } }

/* a function, from its first line to the brace that ends it; a constant, its one line */
function fn(name) {
  const at = js.search(new RegExp('^function ' + name + '\\(', 'm'));
  ok(at >= 0, 'app.js has function ' + name);
  if (at < 0) return '';
  let depth = 0, i = js.indexOf('{', at);
  for (; i < js.length; i++) {
    if (js[i] === '{') depth++;
    else if (js[i] === '}' && --depth === 0) break;
  }
  return js.slice(at, i + 1) + '\n';
}
function one(name) {
  const m = new RegExp('^const ' + name + ' = .*$', 'm').exec(js);
  ok(!!m, 'app.js has const ' + name);
  return m ? m[0] + '\n' : '';
}
const from = js.indexOf('const SM_SEGS'), to = js.indexOf('function renderSmeter()');
ok(from > 0 && to > from, 'app.js has the S-meter where it was');
const names = ['smLevel', 'smLabel', 'airWhere', 'talkerWho', 'fmtFreq', 'audDb', 'linkTitle', 'targetCalled', 'buttonCalled', 'buttonNow'];
const page = vm.createContext({ S: null, BTN: null, Math });
vm.runInContext(js.slice(from, to) + one('DSTAR_MODULES') + one('dstarLetter') + one('DTMF_TARGET') + fn('airWhere') + fn('talkerWho') + fn('fmtFreq')
  + one('audDb') + one('LINK_NAMES') + one('LINK_NAMES_ONE') + fn('linkTitle') + one('linkCalled') + fn('targetCalled') + one('buttonLink')
  + one('buttonCalled') + fn('buttonNow') + names.map(n => `this.${n} = ${n};`).join(''), page);

/* ---- the cases ---- */
const RADIOS = [{ smeter_notenna2: true, smeter_rssi_lo: 79, smeter_rssi_hi: 100 }, { smeter_notenna2: false, smeter_rssi_lo: 79, smeter_rssi_hi: 100 },
                { smeter_notenna2: true, smeter_rssi_lo: 63, smeter_rssi_hi: 117 }, { smeter_notenna2: true, smeter_rssi_lo: 90, smeter_rssi_hi: 90 },
                { smeter_notenna2: true, smeter_rssi_lo: 100, smeter_rssi_hi: 79 }, { smeter_notenna2: false, smeter_rssi_lo: 0, smeter_rssi_hi: 255 }];
const LINKS = [{ slot: 1, network: 'svxlink' }, { slot: 2, network: 'brandmeister' },
               { slot: 4, network: 'dstar', modules: [{ letter: 'A', code: 1 }, { letter: 'C', code: 3 }] }, { slot: 5, network: 'dstar' }];
const OVERS = [{ slot: 1, network: 'svxlink', target: 9990 }, { slot: 1, network: 'svxlink' }, { slot: 1, network: 'svxlink', target: 0 },
               { slot: 2, network: 'brandmeister', target: 206 }, { slot: 3, network: 'allstar', target: 51234 }, { slot: 4, network: 'dstar', target: 3 },
               { slot: 4, network: 'dstar', target: 2 }, { slot: 5, network: 'dstar', target: 2 }, { slot: 5, network: 'dstar', target: 40 },
               { slot: 6, network: 'echolink', target: 123456 }, { slot: 7, network: 'fusion', target: 42 }, { slot: 9, network: 'something', target: 7 }];
const TALKERS = [{ callsign: 'ON0TST', name: 'Jan' }, { callsign: 'ON0TST', name: '' }, { callsign: 'ON0TST', name: 'Jan', alias: 'ON0TST Jan Test' },
                 { callsign: '', name: '', dmr_id: 2060000 }, { callsign: '', name: '' }, { callsign: '', name: 'Jan', dmr_id: 2060000 }];
const SECTIONS = ['reflector', 'reflector2', 'reflector10', 'reflector11', 'svxlink', 'svxlink3', 'dstar', 'dstar2', 'fusion', 'fusion10', 'brandmeister',
                  'brandmeister2', 'allstar', 'echolink', 'other', 'reflectorx', ''];
const TARGETS = [['svxlink', { target: 9990, name: '' }], ['svxlink', { target: 9990, name: 'Parrot' }], ['brandmeister', { target: 206, name: '' }],
                 ['dstar', { target: 3, name: '' }], ['dstar', { target: 26, name: 'Last' }], ['dstar', { target: 27, name: '' }], ['dstar', { target: 0, name: '' }],
                 ['allstar', { target: 51234, name: '' }], ['echolink', { target: 123456, name: '' }], ['echolink', { target: 0, call: 'ON0TST-L', name: '' }],
                 ['echolink', { target: 0, call: 'ON0TST-L', name: 'Club' }], ['fusion', { target: 42, name: 'Room' }], ['other', { target: 1, name: '' }]];
const BTN_LINKS = [{ section: 'reflector', name: 'Test' }, { section: 'brandmeister', name: '' }, { section: 'dstar2', name: 'REF 001' }];
const BUTTONS = [{ section: 'reflector', kind: 'svxlink', link: 'svxlink', dest: 'svx.test.example', target: 9990, call: '', name: '', why: '' },
                 { section: 'brandmeister', kind: 'brandmeister', link: 'brandmeister', dest: 'BrandMeister', target: 206, call: '', name: 'Belgium', why: '' },
                 { section: 'dstar2', kind: 'dstar', link: 'dstar2', dest: 'REF001 ref.test.example port 20001', target: 3, call: '', name: '', why: '' },
                 { section: 'echolink', kind: 'echolink', link: 'echolink', dest: 'EchoLink', target: 0, call: 'ON0TST-L', name: '', why: '' },
                 { section: 'fusion', kind: 'fusion', link: 'fusion', dest: 'ysf.test.example port 42000', target: 5, call: '', name: '', why: 'Fusion 1 is switched off under Links' }];
const RUNNING = [null, [],
                 [{ slot: 1, link: 'svxlink', dest: 'svx.test.example' }, { slot: 2, link: 'brandmeister', dest: 'BrandMeister' }],
                 [{ slot: 3, link: 'svxlink', dest: 'svx.test.example' }, { slot: -1, link: 'brandmeister', dest: 'BrandMeister' }],
                 [{ slot: 1, link: 'svxlink', dest: 'elsewhere.test.example' }, { slot: 2, link: 'dstar2', dest: 'REF001 ref.test.example port 20001' }],
                 [{ slot: 1 }, { slot: 2 }],
                 [{ slot: 1, link: 'svxlink', dest: 'svx.test.example' }, { slot: 2 }],
                 [{ slot: -1, link: 'svxlink', dest: 'svx.test.example' }, { slot: 5, link: 'svxlink', dest: 'svx.test.example' }, { slot: 0, link: 'echolink', dest: 'EchoLink' }]];

const now = { smeter: [], air: [], talker: [], freq: [], db: [], title: [], target: [], called: [], now: [] };
for (const radio of RADIOS)
  for (const rssi of [-1, 0, 1, 50, 62, 63, 70, 78, 79, 80, 81, 84, 85, 88, 89, 90, 91, 92, 93, 95, 97, 99, 100, 101, 110, 117, 118, 150, 200, 254, 255]) {
    page.S = { radio };
    const lvl = page.smLevel(rssi);
    now.smeter.push([radio, rssi, lvl, page.smLabel(rssi, lvl)]);
  }
page.S = { links: LINKS };
for (const m of OVERS) now.air.push([LINKS, m, page.airWhere(m)]);
page.S = { links: [] };
for (const m of OVERS) now.air.push([[], m, page.airWhere(m)]);
for (const m of TALKERS) now.talker.push([m, page.talkerWho(m)]);
for (const hz of [434925000, 145500000, 430000000, 439999950, 1297500000, 144000000, 433500050]) now.freq.push([hz, page.fmtFreq(hz)]);
for (const v of [0, -0.4, -0.5, -0.6, -1, -9, -23, -23.5, -59.6, -60, -90, -120]) now.db.push([v, page.audDb(v)]);
for (const s of SECTIONS) now.title.push([s, page.linkTitle(s)]);
for (const [kind, b] of TARGETS) now.target.push([kind, b, page.targetCalled(kind, b)]);
page.BTN = { links: BTN_LINKS };
for (const b of BUTTONS) now.called.push([b, BTN_LINKS, page.buttonCalled(b)]);
for (const links of RUNNING)
  for (const b of BUTTONS) {
    page.S = links === null ? null : { links };
    now.now.push([b, links, page.buttonNow(b)]);
  }

const text = JSON.stringify(now, null, 0).replace(/\],\[/g, '],\n[') + '\n';
if (process.argv[2] === '--write') {
  fs.writeFileSync(FILE, text);
  console.log(`hdmi_rules.json written: ${Object.values(now).reduce((n, v) => n + v.length, 0)} cases`);
} else {
  let was = null;
  try { was = JSON.parse(fs.readFileSync(FILE, 'utf8')); } catch (e) { ok(false, 'tests/web/hdmi_rules.json can be read: ' + e.message); }
  if (was)
    for (const [kind, cases] of Object.entries(now)) {
      ok(Array.isArray(was[kind]) && was[kind].length === cases.length, `${kind}: the same cases as in hdmi_rules.json`);
      cases.forEach((c, i) => ok(was[kind] && JSON.stringify(was[kind][i]) === JSON.stringify(c),
                                 `${kind} ${i}: the page says ${JSON.stringify(c[c.length - 1])} for ${JSON.stringify(c.slice(0, -1))}, hdmi_rules.json has ${JSON.stringify(was[kind] && was[kind][i] && was[kind][i][c.length - 1])}`));
    }
  ok(Object.values(now).every(v => v.length > 0), 'every rule has cases');
}
console.log(`hdmi: ${checks} checks, ${failed} failed`);
process.exit(failed ? 1 : 0);
