#!/usr/bin/env node
/* ctcss_test.js — the CTCSS tab, as web/app.js does it: where it is in the page, what it shows of the unit's map of
   tones to talkgroups and of the announcements, that it asks for nothing by itself, that Save sends all of it once and
   in the words the unit takes, and that a list the unit would refuse is not sent.

     node tests/web/ctcss_test.js

   All of app.js runs, with audio_test.js's stand-in for a browser. The unit's answers are those of
   image/setup/smartspot_setup/radio.py and portal.py; what the radio does with them is in tests/radio/test_ctcss.c. */
'use strict';
const fs = require('fs'), path = require('path');
const { open } = require('./audio_test.js');
const WEB = process.env.WEB_DIR || path.join(__dirname, '../../web');
const js = fs.readFileSync(path.join(WEB, 'app.js'), 'utf8'), html = fs.readFileSync(path.join(WEB, 'index.html'), 'utf8');
const css = fs.readFileSync(path.join(WEB, 'style.css'), 'utf8');

let checks = 0, failed = 0, what = '';
function ok(cond, text) { checks++; if (!cond) { failed++; if (failed <= 60) console.log(`FAIL [${what}] ${text}`); } return cond; }
function eq(got, want, text) { const a = JSON.stringify(got), b = JSON.stringify(want); return ok(a === b, `${text}: got ${a}, wanted ${b}`); }
const tests = [];
const T = (name, f) => tests.push([name, f]);

const TONES = ['67.0', '77.0', '88.5', '91.5', '100.0', '123.0'];
/* ---- the unit: what it has is its word, and it takes what radio.py takes ---- */
function unit(o = {}) {
  const U = Object.assign({ map: true, announce: true, announce_follow: false, announce_tone: 'radio', radio_tone: 'off', software: true, before: false, refuse: '', slow: 20, got: [],
    links: [{ link: 'svxlink', name: 'be.svx.link' }, { link: 'brandmeister', name: 'brandmeister' }],
    entries: [{ tone: '88.5', link: 'svxlink', tg: 26, name: 'Local' }, { tone: '100.0', link: 'brandmeister', tg: 206, name: 'Net' }] }, o);
  const level = (value, max, key) => ({ value, min: 0, max, unit: 'steps', key, db: null, db_step: null });
  U.reply = {
    '/dashboard/radio': () => [200, { ok: true, token: 'the-token', front: false, radio: { firmware: 'SA818PRO_V1.1', band: 'uhf', band_set: 'auto', band_from: 'default', board_band: 'none',
      limits: { uhf: [430000000, 440000000], vhf: [144000000, 146000000] }, rx_hz: U.rx ?? 434925000, tx_hz: U.tx ?? 434925000, wide: false, tx_tone: U.radio_tone, tones: TONES, rx_tone_set: false, own_limits: false,
      squelch: 8, min_hz: 430000000, max_hz: 440000000 }, audio: { codec: 'WM8960', input: level(20, 63, 'capture_pct'), output: level(97, 127, 'headphone_pct'), voice_gate: true },
      smeter: { profile: 'dummy', lo: 79, hi: 100 }, cal: false, cal_stuck: false, quiet: true, test: { allowed: true, max_ms: 300000, mode: '', left_ms: 0, ended: '' }, parrot: { armed: false, playing: false },
      ctcss: U.before ? null : { software: U.software, map: U.map, announce: U.announce, announce_follow: U.announce_follow,
        announce_tone: U.announce_tone, radio_tone: U.radio_tone, tones: TONES, links: U.links,
        entries: U.entries.map(e => Object.assign({}, e)) } }],
    ctcss: (q) => {
      const d = JSON.parse(q.data);
      U.got.push(d);
      if (Object.keys(d).sort().join() !== 'announce,announce_follow,announce_tone,entries,map') return [400, { ok: false, error: 'Bad request' }];
      if (U.refuse) return [400, { ok: false, error: U.refuse }];
      const same = Object.keys(d).every(k => JSON.stringify(U[k]) === JSON.stringify(d[k]));
      Object.assign(U, d);
      return [200, { ok: true, changed: !same }, U.slow];
    },
  };
  return U;
}
async function tab(U, o = {}) {
  const B = await open(Object.assign({ reply: U.reply }, o));
  B.tab('ctcss'); await B.run(100);
  return B;
}
const rows = (B) => B.el('ctRows').children.map(r => [r.tone.value, r.link.value, r.tg.value]);
const posts = (B) => B.posts().filter(q => q.op === 'ctcss');
const choices = (sel) => sel.children.map(o => [o.value, o.textContent]);
const type = (el, v) => { el.value = v; (el.oninput || el.onchange)({ target: el }); };

T('the tab is in the page, right before Radio, and the radio keeps its own tone control', async () => {
  const nav = html.split('<nav class="tabs"')[1].split('</nav>')[0];
  eq([...nav.matchAll(/data-page="(\w+)"[^>]*>([^<]+)</g)].map(m => [m[1], m[2]]),
     [['control', 'Control'], ['links', 'Links'], ['buttons', 'Buttons'], ['dtmf', 'DTMF'], ['ctcss', 'CTCSS'], ['radio', 'Radio'], ['system', 'System'], ['update', 'Update']], 'the tabs');
  ok(html.indexOf('<div id="page-ctcss" hidden>') > 0 && html.indexOf('<div id="page-ctcss" hidden>') < html.indexOf('<div id="page-radio" hidden>'), 'its page, hidden, before the Radio page');
  const page = html.split('<div id="page-ctcss" hidden>')[1].split('<div id="page-radio" hidden>')[0];
  for (const id of ['ctBanner', 'ctMap', 'ctRows', 'ctNone', 'btnCtAdd', 'ctWhy', 'ctAnnounce', 'ctAnnFollow', 'ctAnnTone', 'ctRadioTone', 'ctSoft', 'btnCtcss'])
    ok(new RegExp(`id="${id}"`).test(page), `no ${id} in it`);
  ok(/<input type="checkbox" id="ctMap" disabled>/.test(page) && /<input type="checkbox" id="ctAnnounce" disabled>/.test(page) &&
     /<input type="checkbox" id="ctAnnFollow" disabled>/.test(page) && /id="btnCtcss" disabled/.test(page),
     'something of it can be used before the unit has said what is so');
  ok(!/type="password"|id="[^"]*[Ll]ogin/.test(page), 'a sign-in of its own');
  const radio = html.split('<div id="page-radio" hidden>')[1];
  ok(/<label>TX CTCSS<select id="chTone"><\/select><\/label>/.test(radio), 'the radio\'s own tone is not under Radio, Channel any more');
  ok(!/id="chTone"/.test(page), 'the radio\'s own tone is set here as well');
  const text = page.replace(/<[^>]*>/g, ' ').replace(/\s+/g, ' ');
  for (const word of ['one talkgroup', 'both ways', 'Switched off', 'no talkgroup is', 'nothing is announced at all']) ok(text.includes(word), `the page does not say "${word}"`);
  ok(/body\.guest \.tab\[data-page=ctcss\], body\.guest #page-ctcss \{ display: none !important; \}/.test(css), 'a guest is shown the tab by the style sheet');
});

T('opening it asks the unit once and sets nothing; it shows what the unit has', async () => {
  const U = unit({ announce_tone: '77.0', radio_tone: '91.5' }), B = await tab(U);
  await B.run(5000);
  eq(B.asked.filter(q => q.url === '/dashboard/radio' && q.method === 'GET').length, 1, 'questions');
  eq(B.posts().length, 0, 'it sent something');
  eq(B.el('page-ctcss').hidden, false, 'the page is shown');
  eq(B.el('page-radio').hidden, true, 'the Radio page is shown with it');
  eq([B.el('ctMap').checked, B.el('ctAnnounce').checked, B.el('ctAnnTone').value], [true, true, '77.0'], 'the switches');
  eq(rows(B), [['88.5', 'svxlink', '26'], ['100.0', 'brandmeister', '206']], 'the list');
  eq(B.el('ctNone').hidden, true, 'it says there is none');
  ok(/^91\.5 Hz/.test(B.el('ctRadioTone').textContent), B.el('ctRadioTone').textContent);
  ok(/in software/.test(B.el('ctSoft').textContent) && /no tone/.test(B.el('ctSoft').textContent), B.el('ctSoft').textContent);
  eq(choices(B.el('ctAnnTone')).map(c => c[0]), ['radio', 'off'].concat(TONES), 'the tones for an announcement');
  eq(choices(B.el('ctAnnTone'))[7], ['123.0', '123.0 Hz'], 'how a tone is called');
  const r = B.el('ctRows').children[0];
  eq(choices(r.tone).map(c => c[0]), TONES, 'the tones of a row are the unit\'s list, and nothing else');
  eq(choices(r.link), [['svxlink', 'be.svx.link (svxlink)'], ['brandmeister', 'brandmeister']], 'the links of a row');
  eq([B.el('btnCtcss').disabled, B.el('btnCtAdd').disabled, B.el('ctMap').disabled], [false, false, false], 'locked');
  B.tab('radio'); await B.run(200); B.tab('ctcss'); await B.run(200);
  eq(B.posts().filter(q => q.op === 'ctcss').length, 0, 'coming back sent something');
});

T('Save sends all of it at once, with the token, in the unit\'s words', async () => {
  const U = unit(), B = await tab(U);
  ok(B.click('btnCtAdd'), 'a tone cannot be added');
  eq(rows(B)[2], ['67.0', 'svxlink', ''], 'the new row: the first tone that is free, the first link, no talkgroup');
  eq(B.el('btnCtcss').disabled, true, 'it can be saved without a talkgroup');
  ok(/67\.0 Hz/.test(B.el('ctWhy').textContent) && !B.el('ctWhy').hidden, 'why not: ' + B.el('ctWhy').textContent);
  const r = B.el('ctRows').children[2];
  type(r.tone, '123.0'); type(r.tg, '5'); type(r.memoryName, 'Five');
  eq([B.el('btnCtcss').disabled, B.el('ctWhy').hidden], [false, true], 'it cannot be saved now');
  B.el('ctAnnTone').value = '77.0';
  U.slow = 400;
  ok(B.click('btnCtcss'), 'Save cannot be pressed');
  eq(B.el('btnCtcss').disabled, true, 'while it is saved');
  ok(!B.click('btnCtcss'), 'a second click while the first is on its way');
  await B.run(700);
  eq(posts(B).length, 1, 'posts');
  eq([posts(B)[0].url, posts(B)[0].token], ['/dashboard/radio', 'the-token'], 'where, and with which token');
  eq(U.got[0], { map: true, announce: true, announce_tone: '77.0', announce_follow: false, entries: [{ tone: '88.5', link: 'svxlink', tg: 26, name: 'Local' }, { tone: '100.0', link: 'brandmeister', tg: 206, name: 'Net' }, { tone: '123.0', link: 'svxlink', tg: 5, name: 'Five' }] }, 'what');
  ok(/^Saved/.test(B.el('ctBanner').textContent), B.el('ctBanner').textContent);
  eq(rows(B).length, 3, 'the list as the unit has it now');
  eq(B.el('btnCtcss').disabled, false, 'it stays locked');
  B.click('btnCtcss'); await B.run(700);
  ok(/^No changes/.test(B.el('ctBanner').textContent), B.el('ctBanner').textContent);
});

const formats = ['ctChirp', 'ctIcom', 'ctYaesu', 'ctCsv'];
function downloads(B) {
  const files = [], create = B.box.document.createElement;
  B.box.Blob = Blob;
  B.box.URL = { createObjectURL: blob => blob, revokeObjectURL() {} };
  B.box.document.createElement = tag => {
    const el = create(tag);
    if (tag === 'a') el.click = () => files.push({ name: el.download, blob: el.href });
    return el;
  };
  return files;
}
function warns(B) {
  const event = { preventDefault() { this.prevented = true; } };
  B.win.beforeunload.forEach(f => f(event));
  return !!event.prevented;
}

T('old rows start blank and clean, every retained row needs a name', async () => {
  const U = unit({ entries: [{ tone: '67.0', link: 'svxlink', tg: 8 }] }), B = await tab(U);
  const name = B.el('ctRows').children[0].memoryName;
  eq([name.value, warns(B), B.el('btnCtcss').disabled], ['', false, true], 'unnamed row');
  type(name, '   ');
  ok(/name/.test(B.el('ctWhy').textContent), 'why a blank name cannot be saved');
  for (const id of formats) ok(!B.click(id), 'blocked ' + id);
  eq(posts(B).length, 0, 'nothing sent');
  type(name, 'Café, "A" #1'); B.click('btnCtcss'); await B.run(200);
  const reopened = await tab(U);
  eq(reopened.el('ctRows').children[0].memoryName.value, 'Café, "A" #1', 'memory name on reload');
  ok(!warns(reopened), 'clean after reload');
});

T('each export saves first, then uses the saved rows and current split from the radio', async () => {
  const U = unit({ slow: 200 }), B = await tab(U), files = downloads(B);
  eq([...html.matchAll(/<button type="button" id="ct\w+" disabled>([^<]+)<\/button>/g)].map(m => m[1]),
     ['CHIRP', 'Icom IC-705 / ID-52 / IC-9700', 'Yaesu FT5D (ADMS-14)', 'CSV'], 'button row');
  U.rx = 431325000; U.tx = 438925000;
  // Same name and frequencies must never collapse two different tones.
  for (const row of B.el('ctRows').children) type(row.memoryName, 'Test Net');
  for (const [i, id] of formats.entries()) {
    ok(B.click(id), id);
    await B.run(100);
    eq([posts(B).length, files.length, B.el('btnCtcss').disabled], [i + 1, i, true], id + ' still saving');
    ok(formats.every(f => !B.click(f)), 'no overlapping exports');
    await B.run(200);
    eq(files.length, i + 1, id + ' downloaded');
    const file = files[i], data = await file.blob.text(), lines = data.split('\r\n');
    eq(lines.pop(), '', 'trailing CRLF');
    ok(file.name.endsWith('.csv') && data.includes('Test Net') && data.includes('88.5') && data.includes('100.0'), id + ' name and both tones');
    const rows = lines.map(l => l.split(',')), first = rows[1];
    if (id === 'ctYaesu') {
      eq(rows.length, 900, 'ADMS channels');
      ok(rows.every(r => r.length === 54), 'ADMS field counts');
      eq(rows[0].slice(0, 13), ['1', 'OFF', '438.925', '431.325', '7.6', '-RPT', 'ON', 'FM', 'FM', 'ON', 'Test Net', 'TONE SQL', '88.5 Hz'], 'ADMS memory');
      eq(rows[2], ['3', ...Array(52).fill(''), '0'], 'first spare');
    } else {
      eq(rows.length, 3, 'header and two rows');
      ok(rows.every(r => r.length === rows[0].length), 'field counts');
      const fields = cols => cols.map(c => first[rows[0].indexOf(c)]);
      if (id === 'ctChirp') eq(fields(['Location', 'Name', 'Frequency', 'Duplex', 'Offset', 'Tone', 'rToneFreq', 'cToneFreq', 'Comment']),
        ['0', 'Test Net', '438.925000', '-', '7.600000', 'TSQL', '88.5', '88.5', 'TG 26'], 'CHIRP memory');
      if (id === 'ctIcom') eq(fields(['Name', 'Sub Name', 'Frequency', 'Dup', 'Offset', 'TONE', 'Repeater Tone']),
        ['Test Net', 'TG 26', '438.9250', 'DUP-', '7.6', 'TSQL', '88.5Hz'], 'Icom memory');
      if (id === 'ctCsv') eq(fields(['callsign', 'frequency_mhz', 'input_mhz', 'shift_mhz', 'network', 'ctcss_in_hz', 'ctcss_out_hz', 'info']),
        ['Test Net', '438.925', '431.325', '-7.6', 'svxlink', '88.5', '88.5', 'TG 26'], 'plain CSV');
    }
    ok(!warns(B), 'export cleared unsaved state');
  }
  type(B.el('ctRows').children[0].memoryName, '=A,"B"');
  B.click('ctCsv'); await B.run(300);
  ok((await files[4].blob.text()).includes('"\'=A,""B"""'), 'quotes and spreadsheet formulas');
});

T('no invented frequency or stale memory if the readback has changed', async () => {
  const U = unit(), B = await tab(U), files = downloads(B);
  U.tx = 0;
  B.click('ctIcom'); await B.run(200);
  eq(files.length, 0, 'unavailable channel');
  ok(B.el('ctBanner').textContent.includes('frequencies'), 'channel error shown');
  U.tx = U.rx = 145550000;
  B.click('ctChirp'); await B.run(200);
  ok((await files[0].blob.text()).includes('145.550000,,0.000000,TSQL'), 'simplex memory');
  B.click('ctCsv');
  U.entries[0].name = 'Changed elsewhere';
  await B.run(200);
  eq(files.length, 1, 'map no longer matches the saved rows');
});

T('a refused save never downloads or leaves, and the edited name survives', async () => {
  const U = unit({ refuse: 'No space' }), B = await tab(U), files = downloads(B);
  type(B.el('ctRows').children[0].memoryName, 'Edited');
  for (const id of formats) { B.click(id); await B.run(200); }
  eq([posts(B).length, files.length, warns(B)], [4, 0, true], 'nothing downloaded');
  B.box.confirm = () => true;
  B.tab('radio'); await B.run(100);
  eq([B.el('page-ctcss').hidden, B.el('ctRows').children[0].memoryName.value, warns(B)], [false, 'Edited', true], 'stays dirty');
  ok(B.el('ctBanner').textContent.includes('No space'), 'refusal visible');
});

T('one save prompt on leaving, cancel stays, and only unsaved edits warn on reload', async () => {
  const U = unit({ slow: 200 }), B = await tab(U);
  let prompts = 0, save = false;
  B.box.confirm = () => { prompts++; return save; };
  B.el('ctAnnounce').checked = false;
  ok(warns(B), 'announcement changed');
  B.el('ctAnnounce').checked = true;
  ok(!warns(B), 'edit reverted');
  type(B.el('ctRows').children[0].memoryName, 'Edited');
  B.tab('ctcss'); B.tab('control'); await B.run(100);
  eq([prompts, posts(B).length, B.el('page-ctcss').hidden], [1, 0, false], 'cancel');
  save = true; B.tab('control'); B.tab('radio'); await B.run(100);
  eq([prompts, posts(B).length, B.el('page-ctcss').hidden], [2, 1, false], 'waiting for save');
  await B.run(200);
  eq([B.el('page-control').hidden, U.entries[0].name, warns(B)], [false, 'Edited', false], 'left after saving');
});

T('following the selected talkgroup preserves the fixed tone across saves', async () => {
  const U = unit({ announce_tone: '100.0', radio_tone: '77.0' }), B = await tab(U);
  const follow = B.el('ctAnnFollow'), fixed = B.el('ctAnnTone');
  eq([follow.checked, follow.disabled, fixed.disabled], [false, false, false], 'off by default');
  follow.checked = true; follow.onchange();
  eq([fixed.disabled, posts(B).length], [true, 0], 'the fixed tone is inactive, nothing saved yet');
  B.click('btnCtcss');
  eq(follow.disabled, true, 'locked while saving');
  await B.run(300);
  eq([U.got[0].announce_follow, U.got[0].announce_tone], [true, '100.0'], 'the option and the fixed tone are independent');
  B.tab('radio'); await B.run(200); B.tab('ctcss'); await B.run(200);
  eq([follow.checked, fixed.disabled, fixed.value], [true, true, '100.0'], 'shown when reopened');
  follow.checked = false; follow.onchange();
  eq([fixed.disabled, fixed.value], [false, '100.0'], 'fixed tone available again');
  B.click('btnCtcss'); await B.run(300);
  eq([U.got[1].announce_follow, U.got[1].announce_tone], [false, '100.0'], 'back to the fixed tone');
});

T('the map off, and announcements off: the switches are sent as they stand, and the list is kept', async () => {
  const U = unit(), B = await tab(U);
  B.el('ctMap').checked = false;
  B.click('btnCtcss'); await B.run(300);
  eq([U.got[0].map, U.got[0].announce, U.got[0].entries.length], [false, true, 2], 'the map off');
  eq([B.el('ctMap').checked, rows(B).length], [false, 2], 'shown after it');
  B.el('ctAnnounce').checked = false;
  B.click('btnCtcss'); await B.run(300);
  eq([U.got[1].map, U.got[1].announce, U.got[1].announce_tone], [false, false, 'radio'], 'announcements off');
  eq(B.el('ctAnnounce').checked, false, 'shown after it');
});

T('a row is taken out, and what the unit would refuse is not sent', async () => {
  const U = unit(), B = await tab(U);
  const first = B.el('ctRows').children[0];
  type(first.tone, '100.0');
  ok(/100\.0 Hz is there twice/.test(B.el('ctWhy').textContent), B.el('ctWhy').textContent);
  eq(B.el('btnCtcss').disabled, true, 'a tone twice can be saved');
  ok(!B.click('btnCtcss'), 'it was pressed');
  type(first.tone, '88.5'); type(first.link, 'brandmeister'); type(first.tg, '206');
  ok(/Talkgroup 206 of brandmeister is there twice/.test(B.el('ctWhy').textContent), B.el('ctWhy').textContent);
  for (const bad of ['0', '-1', '1.5', 'nine', '4294967296', '']) { type(first.tg, bad); ok(B.el('btnCtcss').disabled, `a talkgroup "${bad}" can be saved`); }
  type(first.tg, '4294967295');
  eq(B.el('btnCtcss').disabled, false, 'the highest talkgroup there is cannot be saved');
  await B.run(200);
  eq(posts(B).length, 0, 'something was sent meanwhile');
  B.el('ctRows').children[1].del.onclick({});
  eq(rows(B), [['88.5', 'brandmeister', '4294967295']], 'after Remove');
  B.el('ctRows').children[0].del.onclick({});
  eq([rows(B).length, B.el('ctNone').hidden, B.el('btnCtcss').disabled], [0, false, false], 'an empty list');
  B.click('btnCtcss'); await B.run(300);
  eq(U.got[0].entries, [], 'what is sent');
  for (let i = 0; i < TONES.length; i++) B.click('btnCtAdd');
  eq(rows(B).map(r => r[0]), TONES, 'a tone for every row, each once');
  eq(B.el('btnCtAdd').disabled, true, 'more rows than there are tones');
});

T('the unit says no: it is said, and nothing is shown as saved', async () => {
  const U = unit({ refuse: 'A tone stands for a talkgroup of a link this unit has' }), B = await tab(U);
  B.el('ctMap').checked = false;
  B.click('btnCtcss'); await B.run(300);
  ok(/^Not saved: A tone stands for/.test(B.el('ctBanner').textContent), B.el('ctBanner').textContent);
  eq([B.el('btnCtcss').disabled, B.el('ctMap').checked], [false, false], 'what was typed is gone, or it is locked');
});

T('a link the unit does not have (any more) is shown, and has to go before anything is saved', async () => {
  const U = unit({ entries: [{ tone: '88.5', link: 'dstar', tg: 2 }] }), B = await tab(U);
  eq(rows(B), [['88.5', 'dstar', '2']], 'the list');
  eq(choices(B.el('ctRows').children[0].link)[2], ['dstar', 'dstar (not on this unit)'], 'it is not said');
  ok(B.el('btnCtcss').disabled && /does not have \(dstar\)/.test(B.el('ctWhy').textContent), B.el('ctWhy').textContent);
});

T('a name that somebody typed is shown as it was typed, and is never markup', async () => {
  const name = '<img src=x onerror=alert(1)>';
  const U = unit({ links: [{ link: 'svxlink', name }] , entries: [{ tone: '88.5', link: 'svxlink', tg: 26 }] }), B = await tab(U);
  eq(choices(B.el('ctRows').children[0].link), [['svxlink', name + ' (svxlink)']], 'the name');
  const part = js.slice(js.indexOf('/* ---- CTCSS:'), js.indexOf('/* ---- RADIO:'));
  ok(part.length > 2000, 'the part of app.js that is the tab');
  for (const word of ['innerHTML', 'insertAdjacentHTML', 'outerHTML', 'document.write', 'eval(']) ok(!part.includes(word), `the tab uses ${word}`);
});

T('tones made by the module, and a hotspot program from before this', async () => {
  let U = unit({ software: false }), B = await tab(U);
  ok(/software = off/.test(B.el('ctSoft').textContent), B.el('ctSoft').textContent);
  U = unit({ before: true }); B = await tab(U);
  ok(/started again/.test(B.el('ctBanner').textContent), B.el('ctBanner').textContent);
  eq([B.el('btnCtcss').disabled, B.el('btnCtAdd').disabled, B.el('ctMap').disabled, B.el('ctAnnounce').disabled], [true, true, true, true], 'something can be used');
  ok(!B.click('btnCtcss'), 'Save');
  eq(B.posts().length, 0, 'posts');
});

T('a guest has none of it, and nor has a page that the hotspot program serves itself', async () => {
  const U = unit();
  let B = await open({ reply: U.reply, session: 401 });
  B.tab('ctcss'); await B.run(3000);
  eq([B.asked.filter(q => /\/dashboard\/radio/.test(q.url)).length, B.posts().length], [0, 0], 'a guest asked');
  ok(B.el('page-ctcss').gone, 'a guest has the page');
  ok(B.el('page-radio').gone, 'a guest has the Radio page');
  B = await open({ reply: U.reply, at: '/' });
  B.tab('ctcss'); await B.run(3000);
  eq(B.asked.filter(q => /\/dashboard\/radio/.test(q.url)).length, 0, 'asked without the setup pages');
  ok(/PROXIED && !GUEST\) ctShown/.test(js), 'the tab is read under other rules than the Radio tab');
});

(async () => {
  for (const [name, f] of tests) {
    what = name;
    try { await f(); } catch (e) { ok(false, `it stopped: ${e && e.stack ? e.stack.split('\n').slice(0, 4).join(' | ') : e}`); }
  }
  console.log(`ctcss: ${checks} checks, ${failed} failed — ${failed ? 'FAIL' : 'ok'}`);
  process.exit(failed ? 1 : 0);
})();
