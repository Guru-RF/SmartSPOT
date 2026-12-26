#!/usr/bin/env node
/* buttons_test.js — the Buttons tab and the buttons on Control, as web/app.js does them: what is shown, what a click sends to
   the hotspot program, and what is sent to the unit when one is made, changed or removed.

     node tests/web/buttons_test.js

   The whole of app.js runs, as it is, with a stand-in for what a browser gives it: the document, the WebSocket, fetch and a
   clock that only moves when the test says so. The unit's answers are those of image/setup/smartspot_setup/buttons.py. How it
   looks, and that a real browser, the real unit and the real hotspot program do the same, this cannot say. */
'use strict';
const fs = require('fs'), path = require('path'), vm = require('vm');
const WEB = process.env.WEB_DIR || path.join(__dirname, '../../web');
const js = fs.readFileSync(path.join(WEB, 'app.js'), 'utf8'), html = fs.readFileSync(path.join(WEB, 'index.html'), 'utf8');

let checks = 0, failed = 0, what = '';
function ok(cond, text) { checks++; if (!cond) { failed++; if (failed <= 60) console.log(`FAIL [${what}] ${text}`); } return cond; }
function eq(got, want, text) { const a = JSON.stringify(got), b = JSON.stringify(want); return ok(a === b, `${text}: got ${a}, wanted ${b}`); }

/* ---- what a browser gives a page ---- */
class El {
  constructor(tag = 'div', id = '') {
    Object.assign(this, { tag, id, style: {}, dataset: {}, hidden: false, kids: [], attrs: {}, names: new Set(), text: '', typed: '', picked: null, checked: false, disabled: false, gone: false, on: {}, html: '' });
    this.classList = { toggle: (c, on) => { if (on === undefined) on = !this.names.has(c); if (on) this.names.add(c); else this.names.delete(c); return on; }, add: (c) => this.names.add(c), remove: (c) => this.names.delete(c), contains: (c) => this.names.has(c) };
    this.clientWidth = 640; this.clientHeight = 80; this.isConnected = true;
  }
  set className(v) { this.names = new Set(String(v).split(' ').filter(Boolean)); } get className() { return [...this.names].join(' '); }
  set textContent(v) { this.kids = []; this.text = String(v); } get textContent() { return this.text + this.kids.map(k => typeof k === 'string' ? k : k.textContent).join(''); }
  set innerHTML(v) { this.html = v; this.text = ''; this.holds(this.tag === 'select' ? [...v.matchAll(/<option value="([^"]*)"/g)].map(m => Object.assign(new El('option'), { value: m[1] })) : []); } get innerHTML() { return this.html; }
  /* a list is on one of its choices, or on none: what is not among them is not taken; with other choices it is on the first that can be had */
  set value(v) { if (this.tag === 'select') this.picked = this.kids.find(o => o.value === String(v)) || null; else this.typed = String(v); }
  get value() { return this.tag !== 'select' ? this.typed : this.picked ? this.picked.value : ''; }
  holds(kids) { this.kids = kids; if (this.tag === 'select' && !kids.includes(this.picked)) this.picked = kids.find(o => !o.disabled) || null; }
  get children() { return this.kids.filter(k => k instanceof El); } get options() { return this.children; } get childElementCount() { return this.children.length; } get firstChild() { return this.kids[0] || null; } get lastChild() { return this.kids[this.kids.length - 1] || null; }
  setAttribute(k, v) { this.attrs[k] = String(v); } getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; } removeAttribute(k) { delete this.attrs[k]; } insertAdjacentHTML() {}
  appendChild(e) { this.kids.push(e); return e; } append(...e) { this.kids.push(...e); } prepend(...e) { this.kids.unshift(...e); } insertBefore(e) { this.kids.unshift(e); return e; }
  removeChild(e) { this.kids = this.kids.filter(k => k !== e); } replaceChildren(...e) { this.text = ''; this.holds(e); } remove() { this.gone = true; }
  querySelector() { return new El(); } querySelectorAll() { return []; } closest() { return null; } contains() { return false; } focus() { this.focused = true; } setSelectionRange() {} select() {} scrollIntoView() {}
  addEventListener(t, f) { (this.on[t] = this.on[t] || []).push(f); }
  getBoundingClientRect() { return { width: 640, height: 80, left: 0, top: 0 }; }
  getContext() { return new Proxy({}, { get: (o, k) => k in o ? o[k] : () => ({ width: 10 }), set: (o, k, v) => { o[k] = v; return true; } }); }
}
const TABS = [...html.matchAll(/<button class="tab[^"]*" data-page="(\w+)">/g)].map(m => m[1]);

function browser({ at = '/dashboard/', session = 204, unit = UNIT() } = {}) {
  const B = { now: 5000, timers: [], sockets: [], asked: [], els: {}, wanted: new Set(), reloads: 0, unit, slow: {}, heard: [], refuse: '', mute: false };
  let no = 0;
  const el = (id) => B.els[id] || (B.els[id] = new El('div', id));
  for (const m of html.matchAll(/<(\w+)[^>]*\bid="(\w+)"([^>]*)>/g)) { const e = el(m[2]); e.tag = m[1]; e.hidden = /\bhidden\b/.test(m[0]); }
  for (const m of html.matchAll(/<select id="(\w+)">(.*?)<\/select>/g)) el(m[1]).innerHTML = m[2];
  const tabs = TABS.map(p => { const t = new El('button'); t.dataset.page = p; return t; });
  B.tabs = () => tabs.filter(t => !t.gone).map(t => t.dataset.page);
  B.tab = async (p) => { const t = tabs.find(x => x.dataset.page === p && !x.gone); if (!ok(t && t.onclick, `no tab ${p}`)) return; t.onclick({ isTrusted: true, target: t }); await B.run(60); };
  const document = {
    body: new El('body'), documentElement: new El('html'), activeElement: null, hidden: false, visibilityState: 'visible',
    getElementById: (id) => { B.wanted.add(id); const e = el(id); return e.gone ? null : e; },
    createElement: (t) => new El(t), createTextNode: (t) => ({ textContent: t }),
    querySelectorAll: (q) => q === '.tab' ? tabs.filter(t => !t.gone) : q.startsWith('.tab[data-page=') ? tabs.filter(t => !t.gone && q === `.tab[data-page=${t.dataset.page}]`) : [],
    querySelector: (q) => document.querySelectorAll(q)[0] || null, addEventListener() {},
  };
  class Socket {
    constructor() { this.readyState = 0; B.sockets.push(this); B.later(5, () => { this.readyState = 1; this.onopen && this.onopen({}); }); }
    send(t) {
      if (this.readyState !== 1) throw new Error('not open');
      const m = JSON.parse(t); B.heard.push(m);
      if (m.cmd === 'select' && !B.mute) B.later(2, () => this.say(B.refuse ? { id: m.id, ok: false, error: B.refuse } : { id: m.id, ok: true, result: {} }));
      if (m.cmd === 'get_state') B.later(2, () => this.say({ id: m.id, ok: true, result: B.state }));
    }
    say(m) { this.onmessage({ data: JSON.stringify(m) }); }
    close() { if (this.readyState > 1) return; this.readyState = 3; B.later(1, () => this.onclose && this.onclose({})); }
  }
  const answer = (status, body) => ({ status, ok: status < 400, text: () => Promise.resolve(typeof body === 'string' ? body : JSON.stringify(body)), json: () => Promise.resolve(JSON.parse(JSON.stringify(body))) });
  function fetch(url, o = {}) {
    const q = { url: String(url), method: o.method || 'GET', credentials: o.credentials };
    if (o.body) for (const p of o.body.split('&')) { const [k, v] = p.split('='); q[k] = decodeURIComponent(v); }
    if (q.data) q.data = JSON.parse(q.data);
    B.asked.push(q);
    const a = q.url === '/dashboard/session' ? [session, ''] : q.url === '/dashboard/buttons' ? B.unit(q, B) : q.url === '/dashboard/links' ? [200, { ok: true, token: 'the-token', config: {}, apply: null, saved: 1 }] :
      q.url === '/dashboard/monitor' ? [200, { ok: true, seq: 0, state: STATE(), hello: HELLO, events: [] }] : [404, ''];
    return new Promise((res, rej) => B.later(20, () => a[0] ? res(answer(a[0], a[1])) : rej(new Error('away'))));
  }
  B.later = (ms, f, every) => { const t = { id: ++no, at: B.now + Math.max(0, ms || 0), f, every }; B.timers.push(t); return t.id; };
  const clear = (id) => { B.timers = B.timers.filter(t => t.id !== id); };
  const sandbox = {
    document, fetch, WebSocket: Socket, console, URLSearchParams, DataView, ArrayBuffer, Float32Array, Int16Array, Uint8Array, encodeURIComponent, decodeURIComponent,
    performance: { now: () => B.now }, devicePixelRatio: 1, getComputedStyle: () => ({ getPropertyValue: () => '#222' }),
    location: { pathname: at, protocol: 'http:', host: 'smartspot.local', search: '', reload: () => { B.reloads++; }, assign() {} },
    sessionStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    setTimeout: (f, ms) => B.later(ms, f), setInterval: (f, ms) => B.later(ms, f, ms), clearTimeout: clear, clearInterval: clear,
    requestAnimationFrame: () => 1, cancelAnimationFrame() {}, matchMedia: () => ({ matches: false, addEventListener() {} }), ResizeObserver: class { observe() {} },
    confirm: () => { B.dialog = true; return true; }, alert: () => { B.dialog = true; }, prompt: () => { B.dialog = true; return ''; }, addEventListener() {},
  };
  sandbox.window = sandbox; sandbox.globalThis = sandbox;
  B.box = vm.createContext(sandbox);
  const settle = async () => { for (let i = 0; i < 30; i++) await Promise.resolve(); };
  B.run = async (ms) => {
    const end = B.now + ms;
    while (B.now < end) {
      B.now = Math.min(end, B.now + 5);
      for (;;) {
        const t = B.timers.filter(x => x.at <= B.now).sort((a, b) => a.at - b.at || a.id - b.id)[0];
        if (!t) break;
        if (t.every) t.at += Math.max(1, t.every); else clear(t.id);
        t.f(); await settle();
      }
      await settle();
    }
  };
  B.el = el;
  B.click = async (e, ms = 60) => { if (typeof e === 'string') e = el(e); if (!e.disabled && !e.gone && e.onclick) e.onclick({ isTrusted: true, target: e, preventDefault() {} }); await B.run(ms); };
  B.send = async (ms = 60) => { let kept = false; el('buttonForm').onsubmit({ preventDefault() { kept = true; } }); ok(kept, 'the form goes to another page'); await B.run(ms); };
  B.choose = async (id, v) => { const e = el(id); ok(e.options.some(o => o.value === v && !o.disabled), `${id} has no choice ${v}`); e.value = v; if (e.onchange) e.onchange({ target: e }); await B.run(5); };
  B.type = async (id, v) => { el(id).value = v; if (el(id).oninput) el(id).oninput({ target: el(id) }); await B.run(5); };
  B.selected = () => B.heard.filter(m => m.cmd === 'select').map(m => { const o = Object.assign({}, m); delete o.id; delete o.cmd; return o; });
  B.gets = () => B.asked.filter(q => q.url === '/dashboard/buttons' && q.method === 'GET').length;
  B.posts = () => B.asked.filter(q => q.url === '/dashboard/buttons' && q.method === 'POST');
  B.shown = () => el('shortcuts').children;
  B.rows = () => el('buttonList').children;
  B.say = (m) => { B.sockets[B.sockets.length - 1].say(m); };
  B.be = async (state) => { B.state = state; B.say(state); await B.run(10); };
  return B;
}

/* ---- the unit ---- */
const UKD = 'uk.svx.example port 5301', BED = 'be.svx.example', DSD = 'DCS011 dcs011.example port 30051', YSFD = 'ysf.example port 42000';
const LINKS = () => [
  { section: 'reflector', link: 'svxlink', kind: 'svxlink', name: 'Belgium', dest: BED, slot: 1, why: '', low: 1, high: 4294967295 },
  { section: 'reflector2', link: 'svxlink2', kind: 'svxlink', name: 'UK', dest: UKD, slot: 4, why: '', low: 1, high: 4294967295 },
  { section: 'reflector3', link: 'svxlink3', kind: 'svxlink', name: '', dest: 'late.example port 5300', slot: null, why: 'SvxLink 3 has no digit in the DTMF slot map, so it cannot be selected', low: 1, high: 4294967295 },
  { section: 'allstar', link: 'allstar', kind: 'allstar', name: '', dest: 'AllStar', slot: 3, why: '', low: 1, high: 4294967295 },
  { section: 'dstar', link: 'dstar', kind: 'dstar', name: 'DCS011', dest: DSD, slot: 5, why: '', low: 1, high: 26 },
  { section: 'echolink', link: 'echolink', kind: 'echolink', name: '', dest: 'EchoLink', slot: 7, why: '', low: 1, high: 9999999 },
  { section: 'fusion2', link: 'fusion2', kind: 'fusion', name: 'Room net', dest: YSFD, slot: 8, why: '', low: 0, high: 99 },
];
/* one made from an alias before the aliases were retired, that could not be put right (retire.py): as buttons.py shows it */
const LEGACY_WHY = 'It was made from the alias Repeaters (8) of SvxLink 2, and the aliases are no more: change it, choose the talkgroup again, and save it';
const LEGACY = (o) => BUTTON(Object.assign({ by: 'alias', name: 'Repeaters', why: LEGACY_WHY }, o));
const BUTTON = (o) => Object.assign({ id: '0000000a', title: 'SVX Repeaters', section: 'reflector2', link: 'svxlink2', kind: 'svxlink', dest: UKD, by: 'number', target: 8, call: '', name: '', why: '' }, o);
const EL = { section: 'echolink', link: 'echolink', kind: 'echolink', dest: 'EchoLink' };
const UNIT = (buttons = [], o = {}) => {
  const f = (q) => f.next ? f.next(q) : q.method === 'GET' ? [200, { ok: true, token: 'the-token', most: 24, links: f.links, buttons: f.buttons }] : [200, { ok: true, saved: 1, id: '0000000f' }];
  return Object.assign(f, { buttons, links: LINKS() }, o);
};
/* ---- the hotspot program ---- */
const HELLO = { type: 'hello', fw: 'test', proto: 1, node: { callsign: 'N0TEST', operator: 'N0TEST' } };
const L = (slot, link, dest, network, o) => Object.assign({ slot, link, dest, network, name: link, label: '', connected: true, priority: 0, default_tg: 9, active_tg: 0, monitor: [] }, o);
const STATE = (o = {}) => ({ type: 'state', radio: { freq_hz: 434925000, freq_tx_hz: 434925000, bandwidth: 'narrow', cos_open: false, rssi: -1 },
  engine: { state: 'idle', rx_link: -1, selected: Object.assign({ slot: 1, network: 'svxlink', target: 9, label: '', locked: false, hard_locked: false }, o.selected), follow: { active: false }, call: {} },
  links: o.links || [L(1, 'svxlink', BED, 'svxlink'), L(3, 'allstar', 'AllStar', 'allstar'), L(4, 'svxlink2', UKD, 'svxlink', { label: 'UK' }), L(5, 'dstar', DSD, 'dstar'),
    L(7, 'echolink', 'EchoLink', 'echolink'), L(8, 'fusion2', YSFD, 'fusion')],
  muted: [], talker: null, dtmf: [] });

async function open(buttons, o = {}) {
  const B = browser(Object.assign({ unit: UNIT(buttons) }, o));
  B.state = o.state || STATE();
  vm.runInContext(js, B.box, { filename: 'app.js' });
  await B.run(40);
  if (B.sockets.length && !o.silent) { B.say(HELLO); B.say(B.state); }
  await B.run(60);
  return B;
}
const off = (e) => e.getAttribute('aria-disabled') === 'true' || e.disabled;
const tests = [];
const T = (name, f) => tests.push([name, f]);

T('the tab is there, between Links and DTMF, with every element the script looks for', async () => {
  const B = await open([BUTTON()]);
  eq(B.tabs(), ['control', 'links', 'buttons', 'dtmf', 'ctcss', 'radio', 'update'], 'the tabs of who is signed in');
  await B.tab('buttons');
  eq([B.el('page-buttons').hidden, B.el('page-control').hidden, B.el('page-links').hidden], [false, true, true], 'which page is shown');
  await B.tab('dtmf'); ok(B.el('page-buttons').hidden, 'the page stays when another tab is opened');
  const there = new Set([...html.matchAll(/\bid="(\w+)"/g)].map(m => m[1]));
  for (const id of ['shortcutPanel', 'shortcuts', 'buttonList', 'buttonForm', 'page-buttons']) ok(html.includes(`id="${id}"`), `${id} is not in the page`);
  const part = js.slice(js.indexOf('/* ---- BUTTONS:'), js.indexOf('/* ---- RADIO:'));
  for (const m of part.matchAll(/\$\('([\w-]+)'\)/g)) ok(there.has(m[1]) || html.includes(`id="${m[1]}"`), `$('${m[1]}') is not in the page`);
});

T('nothing is selected by opening the page, its tabs, or making a button', async () => {
  const B = await open([BUTTON(), BUTTON(Object.assign({ id: '0000000b', target: 0, call: 'ON0AAA-R' }, EL)), LEGACY({ id: '0000000c' })]);
  for (const p of ['links', 'buttons', 'dtmf', 'control', 'buttons']) await B.tab(p);
  await B.type('btTitle', 'New'); await B.choose('btLink', 'reflector2'); await B.type('btNumber', '8'); await B.send();
  eq(B.posts().length, 1, 'saved');
  B.sockets[0].close(); await B.run(2000); B.say(HELLO); B.say(B.state); await B.run(3000);
  eq([B.selected(), B.heard.map(m => m.cmd || m.type).filter(c => !['meter', 'get_state', 'level', 'pong'].includes(c))], [[], []], 'what the hotspot program was told');
});

T('a button says what it is called and where it goes, as text', async () => {
  const evil = '<img src=x onerror=alert(1)>';
  const B = await open([LEGACY({ title: evil, name: evil }), BUTTON({ id: '0000000b', title: 'Two' })]);
  eq([B.el('shortcutPanel').hidden, B.shown().length], [false, 2], 'shown');
  ok(B.shown()[0].textContent.includes(evil), 'the title as it was typed: ' + B.shown()[0].textContent);
  const all = (e) => [e, ...e.children.flatMap(all)];
  eq(all(B.el('shortcuts')).filter(e => e.html).length, 0, 'markup on Control');
  await B.tab('buttons');
  eq(all(B.el('buttonList')).filter(e => e.html).length, 0, 'markup in the list');
  ok(B.rows()[0].textContent.includes(evil), 'the list');
  for (const [b, want] of [[BUTTON(), /SvxLink 2 · UK · TG 8/], [LEGACY(), /SvxLink 2 · UK · Repeaters \(TG 8\).*aliases are no more/],
    [LEGACY(Object.assign({ target: 61, call: 'ON0AAA-R', name: 'Antwerpen' }, EL)), /EchoLink · Antwerpen \(ON0AAA-R\)/], [BUTTON(Object.assign({ target: 0, call: 'ON0XYZ-L' }, EL)), /EchoLink · ON0XYZ-L/],
    [BUTTON(Object.assign({ target: 9999 }, EL)), /EchoLink · node 9999/], [BUTTON({ section: 'dstar', link: 'dstar', kind: 'dstar', dest: DSD, target: 3 }), /D-STAR 1 · DCS011 · module C/],
    [BUTTON({ section: 'fusion2', link: 'fusion2', kind: 'fusion', dest: YSFD, target: 0 }), /Fusion 2 · Room net · DG-ID 0/], [BUTTON({ section: 'allstar', link: 'allstar', kind: 'allstar', dest: 'AllStar', target: 29999 }), /AllStar · node 29999/]]) {
    const C = await open([b]);
    ok(want.test(C.shown()[0].textContent), `${b.kind}: ${C.shown()[0].textContent}`);
  }
  const C = await open([]);
  ok(C.el('shortcutPanel').hidden, 'a panel without a button');
});

T('a click selects that link and that target, and says which ones it means', async () => {
  for (const [b, want] of [
    [BUTTON(), { slot: 4, link: 'svxlink2', dest: UKD, target: 8 }],
    [BUTTON({ section: 'reflector', link: 'svxlink', dest: BED }), { slot: 1, link: 'svxlink', dest: BED, target: 8 }],
    [BUTTON({ section: 'allstar', link: 'allstar', kind: 'allstar', dest: 'AllStar', target: 29999 }), { slot: 3, link: 'allstar', dest: 'AllStar', target: 29999 }],
    [BUTTON({ section: 'dstar', link: 'dstar', kind: 'dstar', dest: DSD, target: 3 }), { slot: 5, link: 'dstar', dest: DSD, target: 3 }],
    [BUTTON({ section: 'fusion2', link: 'fusion2', kind: 'fusion', dest: YSFD, target: 0 }), { slot: 8, link: 'fusion2', dest: YSFD, target: 0 }],
    [BUTTON(Object.assign({ target: 61 }, EL)), { slot: 7, link: 'echolink', dest: 'EchoLink', target: 61 }],
    [BUTTON(Object.assign({ target: 9999 }, EL)), { slot: 7, link: 'echolink', dest: 'EchoLink', target: 9999 }],
    [BUTTON(Object.assign({ target: 0, call: 'ON0XYZ-L' }, EL)), { slot: 7, link: 'echolink', dest: 'EchoLink', call: 'ON0XYZ-L' }]]) {
    const B = await open([b]);
    ok(!off(B.shown()[0]), `${b.kind} cannot be pressed`);
    await B.click(B.shown()[0]);
    eq(B.selected(), [want], b.kind);
    eq([B.posts().length, B.heard.filter(m => m.cmd && !['select', 'meter', 'get_state'].includes(m.cmd)).length], [0, 0], 'something else was sent');
  }
  const B = await open([BUTTON()]);
  B.mute = true; B.click(B.shown()[0]); B.click(B.shown()[0]); await B.run(100);
  eq(B.selected().length, 1, 'a double click');
  await B.run(5000);
  ok(/did not answer/.test(B.el('shortcutSaid').textContent), 'no answer, and it says: ' + B.el('shortcutSaid').textContent);
  B.mute = false; await B.click(B.shown()[0]); eq(B.selected().length, 2, 'it can be pressed again');
});

T('the digit is the one the link has now', async () => {
  const B = await open([BUTTON()]);
  await B.be(STATE({ links: [L(4, 'svxlink', BED, 'svxlink'), L(2, 'svxlink2', UKD, 'svxlink')] }));
  await B.click(B.shown()[0]);
  eq(B.selected().map(m => m.slot), [2], 'the digit');
});

T('what cannot be used is there, says why, and does nothing', async () => {
  const WHY = 'SvxLink 2 goes to nl.example now, and this button is for uk.svx.example port 5301';
  let B = await open([BUTTON({ why: WHY })]);
  ok(off(B.shown()[0]) && B.shown()[0].textContent.includes(WHY), B.shown()[0].textContent);
  await B.click(B.shown()[0]); eq(B.selected(), [], 'it was pressed all the same');
  await B.tab('buttons'); ok(B.rows()[0].textContent.includes(WHY), 'the list does not say why');
  /* the unit's configuration has that link, and the program that runs is not there yet */
  for (const [links, word, b] of [
    [[L(1, 'svxlink', BED, 'svxlink')], /does not run this link.*not taken over yet.*could not be started/, BUTTON()], [[L(4, 'svxlink2', 'old.example port 5301', 'svxlink')], /not taken over/, BUTTON()],
    [[L(-1, 'svxlink2', UKD, 'svxlink')], /not taken over/, BUTTON()],
    [[{ slot: 4, network: 'svxlink', name: 'uk.svx.example', label: 'UK', connected: true, default_tg: 9, monitor: [] }], /started again/, BUTTON()]]) {
    B = await open([b], { state: STATE({ links }) });
    ok(off(B.shown()[0]) && word.test(B.shown()[0].textContent), `${word}: ${B.shown()[0].textContent}`);
    await B.click(B.shown()[0]); eq(B.selected(), [], 'it was pressed all the same');
    await B.be(STATE()); ok(!off(B.shown()[0]), 'it does not come back when the hotspot program is there');
  }
  B = await open([BUTTON()], { silent: true });
  await B.tab('buttons'); await B.tab('control');
  ok(B.shown().length === 1 && off(B.shown()[0]), 'before the hotspot program has said anything');
  /* one made from an alias that could not be put right: shown, says how to put it right, and is never pressed, whatever
     the hotspot program has (an old snapshot with aliases of the link included) */
  for (const links of [STATE().links, [L(4, 'svxlink2', UKD, 'svxlink', { aliases: [{ key: 8, call: '', name: 'Repeaters' }] })]]) {
    B = await open([LEGACY(), LEGACY(Object.assign({ id: '0000000b', target: 61, call: 'ON0AAA-R', name: 'Antwerpen', why: 'It was made from the alias Antwerpen (61) of EchoLink' }, EL))],
                   { state: STATE({ links }) });
    ok(B.shown().every(off) && /aliases are no more.*change it/.test(B.shown()[0].textContent), B.shown()[0].textContent);
    await B.click(B.shown()[0]); await B.click(B.shown()[1]); eq(B.selected(), [], 'it was pressed all the same');
    await B.be(STATE({ links, selected: { slot: 4, target: 8 } }));
    ok(!B.shown()[0].classList.contains('current'), 'shown as the one that is on');
  }
  /* and not even when nobody says why: the number it has was the code of an alias, which is another station now */
  B = await open([LEGACY({ why: '' }), LEGACY(Object.assign({ id: '0000000b', target: 61, call: 'ON0AAA-R', name: 'Antwerpen', why: '' }, EL))]);
  await B.click(B.shown()[0]); await B.click(B.shown()[1]); eq(B.selected(), [], 'pressed without a word why not');
});

T('refused by the hotspot program: said where it was pressed, and looked at again', async () => {
  const B = await open([BUTTON()]);
  B.refuse = 'nothing was selected: there is another link than the one this button is for';
  const n = B.gets(); B.unit.buttons = [BUTTON({ why: 'SvxLink 2 is not set up under Links' })];
  await B.click(B.shown()[0], 200);
  ok(/another link/.test(B.el('shortcutSaid').textContent) && !B.el('shortcutSaid').hidden, B.el('shortcutSaid').textContent);
  ok(B.gets() > n && B.shown()[0].textContent.includes('not set up'), 'the list is the old one');
});

T('which one is on, and what a lock does to the others', async () => {
  const B = await open([BUTTON(), BUTTON({ id: '0000000b', section: 'reflector', link: 'svxlink', dest: BED }), BUTTON({ id: '0000000c', target: 9 })]);
  const now = () => B.shown().map(e => [e.classList.contains('current'), e.getAttribute('aria-pressed'), e.classList.contains('suppressed')]);
  eq(now(), [[false, 'false', false], [false, 'false', false], [false, 'false', false]], 'none of them');
  await B.be(STATE({ selected: { slot: 4, target: 8 } }));
  eq(now(), [[true, 'true', false], [false, 'false', false], [false, 'false', false]], 'the one, and not the same number elsewhere');
  await B.be(STATE({ selected: { slot: 4, target: 8, locked: true } }));
  eq(now().map(x => x[2]), [false, true, false], 'locked: the other link, as in the list of links');
  await B.click(B.shown()[1]); eq(B.selected().length, 1, 'and a click there still selects it, as in the list of links');
  /* a station of EchoLink by its callsign has no number to tell it by: it is not the one that is on because nothing is */
  const E = await open([BUTTON(Object.assign({ target: 0, call: 'ON0AAA-R' }, EL))]), at = STATE().links.find(l => l.link === 'echolink').slot;
  await E.be(STATE({ selected: { slot: at, target: 0 } }));
  ok(!off(E.shown()[0]) && !E.shown()[0].classList.contains('current'), 'a callsign, lit for the number 0');
  const first = B.shown()[0]; await B.be(STATE({ selected: { slot: 4, target: 8, locked: true } }));
  ok(B.shown()[0] === first, 'drawn anew although nothing is different: a click in between is lost');
});

T('making one: a link, then a number (on EchoLink also a callsign); no alias to choose from', async () => {
  const B = await open([]);
  await B.tab('buttons');
  const choices = (id) => B.el(id).options.map(o => [o.value, o.textContent, !!o.disabled]);
  const links = choices('btLink');
  eq(links.map(x => x[0]), ['', 'reflector', 'reflector2', 'reflector3', 'allstar', 'dstar', 'echolink', 'fusion2'], 'the links');
  ok(/SvxLink 2 · UK/.test(links[2][1]) && links[3][2] && /no digit/.test(links[3][1]), JSON.stringify(links));
  ok(!html.includes('btAlias') && !js.includes("'btAlias'"), 'a list of aliases in the form');
  eq(B.el('btNumberBox').hidden, true, 'a box for a number, before a link is chosen');
  await B.type('btTitle', '  SVX Repeaters '); await B.choose('btLink', 'reflector2');
  ok(!B.el('btNumberBox').hidden && /[Tt]alkgroup/.test(B.el('btNumberFor').textContent), B.el('btNumberFor').textContent);
  ok(B.el('btFor').textContent.includes(UKD), 'where that link goes: ' + B.el('btFor').textContent);
  await B.send(); eq(B.posts().length, 0, 'sent without a target'); ok(/where it goes/.test(B.el('buttonsBanner').textContent), 'and it does not say so');
  await B.type('btNumber', '8'); await B.send();
  eq(B.posts().map(q => [q.op, q.token, q.data]), [['put', 'the-token', { id: '', title: '  SVX Repeaters ', section: 'reflector2', dest: UKD, by: 'number', target: '8', call: '' }]], 'what the unit is asked');
  eq([B.el('btTitle').value, B.el('btLink').value, B.el('btNumber').value], ['', '', ''], 'the form after it');
  await B.type('btTitle', 'x'); await B.choose('btLink', 'reflector2'); await B.type('btNumber', '4711'); await B.send();
  eq(B.posts()[1].data, { id: '', title: 'x', section: 'reflector2', dest: UKD, by: 'number', target: '4711', call: '' }, 'a number');
  await B.type('btTitle', 'x'); await B.choose('btLink', 'echolink'); await B.type('btNumber', 'on0aaa-r'); await B.send();
  eq(B.posts()[2].data, { id: '', title: 'x', section: 'echolink', dest: 'EchoLink', by: 'number', target: 'on0aaa-r', call: '' }, 'a station of EchoLink by its callsign');
  await B.type('btTitle', 'x'); await B.choose('btLink', 'echolink'); await B.type('btNumber', '61'); await B.send();
  eq(B.posts()[3].data, { id: '', title: 'x', section: 'echolink', dest: 'EchoLink', by: 'number', target: '61', call: '' }, 'node 61: no alias code any more');
  for (const [link, word] of [['allstar', /[Nn]ode/], ['dstar', /[Mm]odule.*A.*Z/], ['echolink', /callsign/], ['fusion2', /DG-ID.*0.*99/]]) {
    await B.choose('btLink', link);
    ok(!B.el('btNumberBox').hidden && word.test(B.el('btNumberFor').textContent), `${link}: ${B.el('btNumberFor').textContent}`);
  }
  ok(!B.dialog, 'a dialog of the browser');
});

T('not saved: it says why, and what was typed is still there', async () => {
  const B = await open([]);
  await B.tab('buttons');
  await B.type('btTitle', 'Mine'); await B.choose('btLink', 'reflector'); await B.type('btNumber', '0');
  const typed = () => ['btTitle', 'btLink', 'btNumber'].map(id => B.el(id).value);
  B.unit.next = (q) => { B.unit.next = null; return [400, { ok: false, error: 'Talkgroup: a number from 1 to 4294967295' }]; };
  await B.send(200);
  ok(/Not saved.*Talkgroup: a number from 1/.test(B.el('buttonsBanner').textContent), B.el('buttonsBanner').textContent);
  eq(typed(), ['Mine', 'reflector', '0'], 'refused');
  B.unit.next = () => { B.unit.next = null; return [0]; };
  await B.send(200); ok(/did not answer/.test(B.el('buttonsBanner').textContent), B.el('buttonsBanner').textContent); eq(typed(), ['Mine', 'reflector', '0'], 'no answer');
  B.unit.next = () => [503, { ok: false, error: 'The unit did not answer. Try again in a moment.' }];
  await B.tab('links'); await B.tab('buttons'); eq(typed(), ['Mine', 'reflector', '0'], 'another tab in between');
  B.unit.next = null; const n = B.posts().length;
  B.send(0); B.send(0); await B.run(100); eq(B.posts().length, n + 1, 'a double click');
  B.unit.next = () => [403, ''];
  await B.type('btTitle', 'x'); await B.choose('btLink', 'allstar'); await B.type('btNumber', '1'); await B.send(200); eq(B.reloads, 1, 'signed out meanwhile');
});

T('changing one, and leaving it as it was', async () => {
  const B = await open([LEGACY(), BUTTON({ id: '0000000b', title: 'Node', section: 'allstar', link: 'allstar', kind: 'allstar', dest: 'AllStar', target: 29999 }),
    BUTTON({ id: '0000000c', title: 'Module', section: 'dstar', link: 'dstar', kind: 'dstar', dest: DSD, target: 5 }), BUTTON(Object.assign({ id: '0000000d', title: 'Station', target: 0, call: 'ON0XYZ-L' }, EL)),
    BUTTON({ id: '0000000e', title: 'Gone', section: 'reflector7', link: 'svxlink7', dest: 'gone.example port 5300', why: 'SvxLink 7 is not set up under Links' })]);
  await B.tab('buttons');
  const form = () => ['btTitle', 'btLink', 'btNumber'].map(id => B.el(id).value), edit = (i) => B.rows()[i].find('Edit');
  await B.click(edit(0)); eq(form(), ['SVX Repeaters', 'reflector2', ''], 'one made from an alias: the talkgroup is typed again');
  ok(/aliases are no more/.test(B.el('buttonsBanner').textContent), 'and it says why: ' + B.el('buttonsBanner').textContent);
  ok(!B.el('btCancel').hidden && /Change/.test(B.el('buttonHead').textContent), B.el('buttonHead').textContent);
  await B.click('btCancel'); eq([form().slice(0, 2), B.el('btCancel').hidden, B.posts().length], [['', ''], true, 0], 'cancelled');
  await B.click(edit(1)); eq(form(), ['Node', 'allstar', '29999'], 'a number');
  await B.click(edit(2)); eq(form(), ['Module', 'dstar', 'E'], 'a module');
  await B.click(edit(3)); eq(form(), ['Station', 'echolink', 'ON0XYZ-L'], 'a station');
  await B.click(edit(4)); eq(form().slice(0, 2), ['Gone', ''], 'a link that is not there: somebody has to choose another one');
  await B.click(edit(0)); await B.type('btTitle', 'Other'); await B.send(); eq(B.posts().length, 0, 'saved without where it goes');
  await B.type('btNumber', '8'); await B.send();
  eq(B.posts().map(q => q.data), [{ id: '0000000a', title: 'Other', section: 'reflector2', dest: UKD, by: 'number', target: '8', call: '' }], 'what the unit is asked');
  ok(B.el('btCancel').hidden && B.gets() > 1, 'it goes on with a new one, and the list is read again');
});

T('removing one takes two clicks, and no dialog', async () => {
  const B = await open([BUTTON(), BUTTON({ id: '0000000b', title: 'Two' })]);
  await B.tab('buttons');
  const button = (i) => B.rows()[i].find('Remove');
  await B.click(button(1)); eq(B.posts().length, 0, 'removed with one click');
  ok(/really|sure|\?/i.test(button(1).textContent), button(1).textContent);
  await B.run(8000); eq(button(1).textContent, 'Remove', 'it does not forget the first click');
  await B.click(button(1)); await B.click(button(0)); eq(B.posts().length, 0, 'the second click was on another one');
  await B.click(button(0)); eq([B.posts().map(q => [q.op, q.data]), !!B.dialog], [[['remove', { id: '0000000a' }]], false], 'what the unit is asked');
});

T('read again when it may be different', async () => {
  const B = await open([BUTTON()]);
  let n = B.gets(); await B.tab('buttons'); ok(B.gets() > n, 'the tab'); n = B.gets(); await B.tab('control'); ok(B.gets() > n, 'Control');
  n = B.gets(); vm.runInContext("linksPost('set', { sets: [] })", B.box); await B.run(100); ok(B.gets() > n, 'something was saved under Links');
  n = B.gets(); B.sockets[0].close(); await B.run(2000); B.say(HELLO); await B.run(60); ok(B.gets() > n, 'the hotspot program was started again');
  B.unit.next = () => [0]; await B.tab('buttons'); await B.tab('control'); eq(B.shown().length, 1, 'no answer: what was there stays');
  B.unit.next = () => [401, '']; await B.tab('buttons'); eq(B.reloads, 1, 'signed out meanwhile');
});

T('a guest has none of it, and neither has the page of the hotspot program itself', async () => {
  for (const o of [{ session: 401 }, { at: '/' }]) {
    const B = await open([BUTTON()], o), who = o.at ? 'its own page' : 'a guest';
    eq(B.asked.filter(q => q.url === '/dashboard/buttons').length, 0, `${who} asks for the buttons`);
    ok(!B.tabs().includes('buttons'), `${who} has the tab`);
    ok(B.el('page-buttons').gone && B.el('shortcutPanel').gone, `${who} has the page, or the place on Control`);
    await B.run(4000); eq(B.selected(), [], `${who} selects something`);
  }
});

/* the button with that text in an element */
El.prototype.find = function (text) { if (this.tag === 'button' && this.textContent.startsWith(text)) return this; if (this.tag === 'button' && text === 'Remove' && /\?$/.test(this.textContent)) return this; for (const k of this.children) { const f = k.find(text); if (f) return f; } return null; };

(async () => {
  for (const [name, f] of tests) {
    what = name;
    try { await f(); } catch (e) { ok(false, `it stopped: ${e.stack.split('\n').slice(0, 4).join(' | ')}`); }
  }
  console.log(`buttons: ${checks} checks, ${failed} failed`);
  process.exit(failed ? 1 : 0);
})();
