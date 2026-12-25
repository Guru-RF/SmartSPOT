#!/usr/bin/env node
/* pick_test.js — the one script of the setup pages (PICK_JS in image/setup/smartspot_setup/portal.py): what picking a Wi-Fi network
   and typing a name do to the two fields, and which network is joined then.

     node tests/web/pick_test.js

   The script runs as it is, with stand-ins for the list, the name field and their form. They have what is named below and nothing
   else: a script that reached for anything more (another field, the focus, a request) would end the test. That a real browser does
   the same, and that the page's policy lets the script run, this cannot say. */
'use strict';
const fs = require('fs'), path = require('path'), vm = require('vm');
const portal = fs.readFileSync(process.env.PORTAL_PY || path.join(__dirname, '../../image/setup/smartspot_setup/portal.py'), 'utf8');
const script = portal.match(/^PICK_JS = """(.*?)"""$/ms)[1];

let checks = 0, failed = 0;
function eq(got, want, what) { checks++; const a = JSON.stringify(got), b = JSON.stringify(want); if (a !== b) { failed++; console.log(`FAIL ${what}: got ${a}, wanted ${b}`); } }

const only = (o) => new Proxy(o, {
  get(t, k) { if (!(k in t)) throw new Error(`the script uses ${String(k)}`); return t[k]; },
  set(t, k, v) { if (!(k in t)) throw new Error(`the script sets ${String(k)}`); t[k] = v; return true; } });

const NAMES = ['Synthetic Lab', 'synthetic lab', '  Edge ', 'in   the   middle', '<b>"x"</b> & \'y\'', 'Zoë ☕ 東京', '0', ' '];

function page() {
  const on = {}, hears = (who) => ({ addEventListener: (what, f) => { on[who + ' ' + what] = f; } });
  const form = only(hears('form')), ssid = only({ value: '', name: 'ssid', form, ...hears('ssid') });
  let line = 0;                                        /* as a list is: on one of its lines, the first one has no name */
  const pick = only(Object.defineProperty(hears('pick'), 'value', { get: () => ['', ...NAMES][line], set: (v) => { line = ['', ...NAMES].indexOf(v); } }));
  vm.runInNewContext(script, { document: only({ getElementById: (id) => ({ pick, ssid })[id] }) });
  return {
    picks(name) { pick.value = name; on['pick change'](); return this; },
    types(text) { ssid.value = text; on['ssid input'](); return this; },
    get shows() { return [pick.value, ssid.value]; },
    /* Join: a field without a name is not sent; then do_POST: what is typed, without the spaces at its ends, or else what was picked */
    get joins() { on['form submit'](); return (ssid.name === 'ssid' ? ssid.value.trim() : '') || pick.value; },
  };
}

for (const name of NAMES) {
  eq(page().picks(name).shows, [name, name], 'picked: exactly that name is in the field');
  eq(page().picks(name).joins, name, 'picked: exactly that one is joined');
  eq(page().picks(NAMES[0]).picks(name).shows, [name, name], 'another one picked: that one is there instead');
  eq(page().types('By Hand').picks(name).shows, [name, name], 'picked after something was typed');
  eq(page().picks(name).picks('').shows, ['', name], 'the line without a name: the field keeps what is in it');
  eq(page().picks(name).types('By Hand').shows, ['', 'By Hand'], 'changed by hand: nothing is picked any more');
  eq(page().picks(name).types('By Hand').picks(name).joins, name, 'and the same one picked again');
  eq(page().picks(name).types('By Hand').joins, 'By Hand', 'typed over it: what was typed is joined');
  eq(page().picks(name).types('').joins, '', 'emptied by hand: what was picked before is not joined');
  const back = page().picks(name);
  back.joins; back.types('By Hand');                   /* Join, and the browser's Back button */
  eq(back.joins, 'By Hand', 'joined, back, and another name typed');
}
eq(page().types('By Hand').picks('').shows, ['', 'By Hand'], 'typed, then the line without a name: what was typed stays');
eq(page().types(' By Hand ').joins, 'By Hand', 'typed only');
eq(page().joins, '', 'nothing at all');

console.log(`pick: ${checks} checks, ${failed} failed`);
process.exit(failed ? 1 : 0);
