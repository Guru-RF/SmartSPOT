#!/usr/bin/env node
/* lookup_test.js — the address lookup of the Links tab, as web/app.js does it behind the unit's setup pages: what is said before
   anything is asked and to whom it goes, what is sent and when, and what is done with what comes back. For a service of the
   owner's own, for OpenStreetMap's public one, and with none. With none chosen, OpenStreetMap (Nominatim) is offered, and
   switched on only with a tick of its own; off again; and what the unit's setup.conf says is not offered to be changed.

     node tests/web/lookup_test.js

   The whole of app.js runs, as it is, on the whole of index.html, with a stand-in for what a browser gives it: a document that
   reads the HTML the page writes, the WebSocket, fetch and a clock that only moves when the test says so. The unit's answers are
   those of image/setup/smartspot_setup/portal.py and lookup.py (image/tests/test_lookup.py). How it looks, and that a real browser
   does the same, this cannot say. No place in here exists. */
'use strict';
const fs = require('fs'), path = require('path'), vm = require('vm');
const WEB = process.env.WEB_DIR || path.join(__dirname, '../../web');
const js = fs.readFileSync(path.join(WEB, 'app.js'), 'utf8'), html = fs.readFileSync(path.join(WEB, 'index.html'), 'utf8');

let checks = 0, failed = 0, what = '';
function ok(cond, text) { checks++; if (!cond) { failed++; if (failed <= 60) console.log(`FAIL [${what}] ${text}`); } return cond; }
function eq(got, want, text) { const a = JSON.stringify(got), b = JSON.stringify(want); return ok(a === b, `${text}: got ${a}, wanted ${b}`); }

/* ---- a document ---- */
const VOID = new Set(['input', 'br', 'hr', 'img', 'meta', 'link', 'path', 'circle', 'rect', 'line', 'polyline']);
const plain = (t) => t.replace(/&(lt|gt|quot|amp|#39|nbsp|middot|times|mdash|ndash|hellip);/g, (_, n) => ({ lt: '<', gt: '>', quot: '"', amp: '&', '#39': '\'', nbsp: ' ', middot: '·', times: '×', mdash: '—', ndash: '–', hellip: '…' })[n]);
class Txt { constructor(t) { this.textContent = t; this.parentNode = null; } }
class El {
  constructor(tag) {
    Object.assign(this, { tagName: tag.toUpperCase(), attrs: {}, kids: [], parentNode: null, typed: null, ticked: null, on: {}, style: { setProperty() {} }, clientWidth: 640, clientHeight: 80, isConnected: true });
    this.dataset = new Proxy({}, { get: (_, k) => this.attrs['data-' + String(k).replace(/[A-Z]/g, c => '-' + c.toLowerCase())],
                                   set: (_, k, v) => { this.attrs['data-' + k.replace(/[A-Z]/g, c => '-' + c.toLowerCase())] = String(v); return true; } });
    const names = () => (this.attrs.class || '').split(/\s+/).filter(Boolean), put = (n) => { this.attrs.class = n.join(' '); };
    this.classList = { contains: (c) => names().includes(c), add: (...c) => put([...new Set([...names(), ...c])]), remove: (...c) => put(names().filter(x => !c.includes(x))),
                       toggle: (c, on) => { if (on === undefined) on = !names().includes(c); this.classList[on ? 'add' : 'remove'](c); return on; } };
  }
  get tag() { return this.tagName.toLowerCase(); }
  get id() { return this.attrs.id || ''; } set id(v) { this.attrs.id = v; }
  get type() { return this.attrs.type || (this.tag === 'input' ? 'text' : ''); } set type(v) { this.attrs.type = v; }
  get className() { return this.attrs.class || ''; } set className(v) { this.attrs.class = String(v); }
  get placeholder() { return this.attrs.placeholder || ''; } set placeholder(v) { this.attrs.placeholder = String(v); }
  get title() { return this.attrs.title || ''; } set title(v) { this.attrs.title = String(v); }
  get options() { return this.querySelectorAll('option'); }
  get value() {
    if (this.tag === 'select') { const o = this.options; const x = this.typed !== null ? o.find(y => y.value === this.typed) : o.find(y => 'selected' in y.attrs) || o[0]; return x ? x.value : ''; }
    if (this.tag === 'option') return 'value' in this.attrs ? this.attrs.value : this.textContent;
    return this.typed !== null ? this.typed : this.attrs.value || '';
  }
  set value(v) { this.typed = String(v); }
  get checked() { return this.ticked !== null ? this.ticked : 'checked' in this.attrs; } set checked(v) { this.ticked = !!v; }
  get children() { return this.kids.filter(k => k instanceof El); } get childNodes() { return this.kids; } get childElementCount() { return this.children.length; }
  get firstChild() { return this.kids[0] || null; } get lastChild() { return this.kids[this.kids.length - 1] || null; }
  get firstElementChild() { return this.children[0] || null; } get lastElementChild() { return this.children[this.children.length - 1] || null; }
  get textContent() { return this.kids.map(k => k.textContent).join(''); } set textContent(v) { this.replaceChildren(...(String(v) ? [String(v)] : [])); }
  get innerHTML() { return this.written || ''; } set innerHTML(v) { this.written = v; this.replaceChildren(...read(v)); }
  take(list, at) {
    for (let k of list) {
      if (!(k instanceof El || k instanceof Txt)) k = new Txt(String(k && k.textContent !== undefined ? k.textContent : k));
      if (k.parentNode) k.remove();
      const i = at ? this.kids.indexOf(at) : -1;
      k.parentNode = this; if (i < 0) this.kids.push(k); else this.kids.splice(i, 0, k);
    }
  }
  append(...k) { this.take(k); } prepend(...k) { this.take(k, this.kids[0]); } appendChild(k) { this.take([k]); return k; } insertBefore(k, at) { this.take([k], at); return k; }
  replaceChildren(...k) { this.kids.forEach(x => { x.parentNode = null; }); this.kids = []; this.take(k); }
  insertAdjacentHTML(where, text) { if (where !== 'beforeend') throw new Error(where); this.take(read(text)); }
  removeChild(k) { this.kids = this.kids.filter(x => x !== k); k.parentNode = null; return k; } remove() { if (this.parentNode) this.parentNode.removeChild(this); }
  setAttribute(k, v) { this.attrs[k] = String(v); } getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; } removeAttribute(k) { delete this.attrs[k]; } hasAttribute(k) { return k in this.attrs; }
  contains(e) { for (; e; e = e.parentNode) if (e === this) return true; return false; }
  matches(q) { return q.split(',').some(one => fits(this, one.trim().split(/\s+/))); }
  closest(q) { for (let e = this; e instanceof El; e = e.parentNode) if (e.matches(q)) return e; return null; }
  querySelectorAll(q) { const out = [], go = (e) => e.children.forEach(k => { if (k.matches(q)) out.push(k); go(k); }); go(this); return out; }
  querySelector(q) { return this.querySelectorAll(q)[0] || null; }
  addEventListener(t, f) { (this.on[t] = this.on[t] || []).push(f); } removeEventListener() {}
  focus() {} blur() {} select() {} setSelectionRange() {} scrollIntoView() {} getBoundingClientRect() { return { width: 640, height: 80, left: 0, top: 0 }; }
  getContext() { return new Proxy({}, { get: (o, k) => k in o ? o[k] : () => ({ width: 10, addColorStop() {} }), set: (o, k, v) => { o[k] = v; return true; } }); }
}
Object.defineProperty(Txt.prototype, 'remove', { value() { if (this.parentNode) this.parentNode.removeChild(this); } });
for (const k of ['hidden', 'disabled']) Object.defineProperty(El.prototype, k, { get() { return k in this.attrs; }, set(v) { if (v) this.attrs[k] = ''; else delete this.attrs[k]; } });
function fits(e, parts) {                                       /* "#page-links button.go", "[data-sec][data-key=\"x\"]" */
  const last = parts[parts.length - 1];
  const good = [...last.matchAll(/^[\w-]+|\*|#[\w-]+|\.[\w-]+|\[[^\]]+\]|:[\w-]+/g)].every(([p]) => {
    if (p === '*') return true;
    if (p[0] === '#') return e.id === p.slice(1);
    if (p[0] === '.') return e.classList.contains(p.slice(1));
    if (p[0] === '[') { const [, k, , v] = p.match(/^\[([\w-]+)(="?([^"\]]*)"?)?\]$/); return k in e.attrs && (v === undefined || e.attrs[k] === v); }
    if (p[0] === ':') throw new Error('selector ' + p);
    return e.tag === p;
  });
  if (!good) return false;
  if (parts.length === 1) return true;
  for (let up = e.parentNode; up instanceof El; up = up.parentNode) if (fits(up, parts.slice(0, -1))) return true;
  return false;
}
function read(text) {                                           /* the HTML of the page and what it writes itself: no more than that has to be understood */
  const top = new El('x'), open = [top];
  for (const m of text.matchAll(/<!--[^]*?-->|<!doctype[^>]*>|<\/([\w-]+)\s*>|<([\w-]+)((?:\s+[^\s=>/]+(?:\s*=\s*(?:"[^"]*"|'[^']*'|[^\s>]+))?)*)\s*(\/?)>|[^<]+/gi)) {
    if (m[1]) { const i = open.map(e => e.tag).lastIndexOf(m[1].toLowerCase()); if (i > 0) open.length = i; }
    else if (m[2]) {
      const e = new El(m[2].toLowerCase());
      for (const a of m[3].matchAll(/([^\s=>/]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+)))?/g)) e.attrs[a[1]] = plain(a[2] ?? a[3] ?? a[4] ?? '');
      open[open.length - 1].take([e]);
      if (!m[4] && !VOID.has(e.tag)) open.push(e);
    } else if (!m[0].startsWith('<')) open[open.length - 1].take([new Txt(plain(m[0]))]);
  }
  const kids = top.kids; kids.forEach(k => { k.parentNode = null; });
  return kids;
}

/* ---- what else a browser gives a page ---- */
const NODE = () => ({ callsign: 'ON0TST', cert_email: 'somebody@example.org', sysop: 'ON0TST', location: 'Nergens', latitude: '1.5', longitude: '3.5', locator: 'JJ11SM', linger_sec: 30 });
const PLACES = [{ name: 'Fictiedorp, Noordzee, Nergensland', place: 'Fictiedorp', latitude: '51.5', longitude: '2.5', locator: 'JO11GM' },
                { name: 'Vuurtoren <b>van</b> Fictiedorp', place: '', latitude: '51.6', longitude: '2.6', locator: 'JO11HO' }];
const CREDIT = 'Data © OpenStreetMap contributors, ODbL 1.0. http://osm.org/copyright';
const OSM = 'nominatim.openstreetmap.org', OWN = 'geocoder.example.net:8443';

function browser({ lookup, by, session = 204, networks = {}, slots = [], pathname = '/dashboard/' } = {}) {
  const B = { now: 5000, timers: [], asked: [], reloads: 0, lookup, by: by === undefined ? (lookup ? 'conf' : '') : by, dialog: false, opened: [], confirm: true, prompts: 0,
              answer: () => [200, { ok: true, results: PLACES, credit: CREDIT }] };
  B.switched = (q) => { const d = JSON.parse(q.form.data); B.lookup = d.on ? OSM : null; B.by = d.on ? 'page' : ''; return [200, { ok: true, changed: true, lookup: B.lookup, lookup_by: B.by, apply: null }]; };
  const top = new El('html');
  let no = 0;
  top.take(read(html));
  const body = top.querySelector('body');
  const document = {
    body, documentElement: top, activeElement: null, hidden: false, visibilityState: 'visible', title: '', addEventListener() {},
    getElementById: (id) => top.querySelector('#' + id), createElement: (t) => new El(t), createTextNode: (t) => new Txt(t),
    querySelectorAll: (q) => top.querySelectorAll(q), querySelector: (q) => top.querySelector(q),
  };
  B.el = document.getElementById;
  class Socket { constructor() { this.readyState = 0; } send() {} close() {} }
  const reply = (status, b) => ({ status, ok: status < 400, text: () => Promise.resolve(typeof b === 'string' ? b : JSON.stringify(b)), json: () => Promise.resolve(JSON.parse(JSON.stringify(b))) });
  function fetch(url, o = {}) {
    const q = { url: String(url), method: o.method || 'GET', credentials: o.credentials, cache: o.cache, form: {} };
    if (o.body) for (const p of o.body.split('&')) { const i = p.indexOf('='); q.form[p.slice(0, i)] = decodeURIComponent(p.slice(i + 1)); }
    B.asked.push(q);
    const a = q.url === '/dashboard/session' ? [session, ''] : q.url === '/dashboard/lookup' ? B.answer(q) :
      q.url === '/dashboard/links' && q.method === 'GET' ? [200, { ok: true, token: 'the-token', config: { node: NODE(), networks, slots }, apply: null, lookup: B.lookup, lookup_by: B.by }] :
      q.url === '/dashboard/links' && q.form.op === 'lookup' ? B.switched(q) :
      q.url === '/dashboard/links' && B.refuse ? [400, { ok: false, error: 'refused' }] :
      q.url === '/dashboard/links' ? [200, { ok: true, saved: JSON.parse(q.form.data).sets.length, apply: null }] : [404, ''];
    return new Promise((res, rej) => {
      if (o.signal) o.signal.addEventListener('abort', () => rej(new Error('given up')));
      B.later(B.slow || 20, () => a[0] ? res(reply(a[0], a[1])) : rej(new Error('away')));
    });
  }
  B.later = (ms, f, every) => { const t = { id: ++no, at: B.now + Math.max(0, ms || 0), f, every }; B.timers.push(t); return t.id; };
  const clear = (id) => { B.timers = B.timers.filter(t => t.id !== id); };
  const sandbox = {
    document, fetch, WebSocket: Socket, console, URLSearchParams, AbortController, DataView, ArrayBuffer, Float32Array, Int16Array, Uint8Array, encodeURIComponent, decodeURIComponent,
    performance: { now: () => B.now }, devicePixelRatio: 1, getComputedStyle: () => ({ getPropertyValue: () => '#222' }),
    location: { pathname, protocol: 'http:', host: 'smartspot.local', search: '', reload: () => { B.reloads++; }, assign: (u) => { B.opened.push(u); } },
    sessionStorage: { getItem: () => null, setItem() {}, removeItem() {} }, open: (u) => { B.opened.push(u); },
    setTimeout: (f, ms) => B.later(ms, f), setInterval: (f, ms) => B.later(ms, f, ms), clearTimeout: clear, clearInterval: clear,
    requestAnimationFrame: () => 1, cancelAnimationFrame() {}, matchMedia: () => ({ matches: false, addEventListener() {} }), ResizeObserver: class { observe() {} },
    confirm: () => { B.dialog = true; B.prompts++; return B.confirm; }, alert: () => { B.dialog = true; }, prompt: () => { B.dialog = true; return ''; },
    addEventListener(t, f) { if (t === 'beforeunload') B.beforeunload = f; },
  };
  sandbox.window = sandbox; sandbox.globalThis = sandbox;
  vm.runInContext(js, vm.createContext(sandbox), { filename: 'app.js' });
  B.window = sandbox;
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
  B.box = () => top.querySelector('#netForms .geo-lookup');
  B.in = (q) => B.box().querySelector(q);
  B.words = (q) => B.in(q).textContent.replace(/\s+/g, ' ').trim();
  B.seen = () => [...B.box().children].filter(e => !e.hidden && e.textContent.trim()).map(e => e.textContent.replace(/\s+/g, ' ').trim()).join('\n');
  B.shown = (q) => B.box().querySelectorAll(q).filter(e => { for (let up = e; up && up !== B.box(); up = up.parentNode) if (up.hidden) return false; return true; });
  B.tick = async (on) => { const c = B.in('.geo-agree'); c.checked = on; if (c.onchange) c.onchange({ target: c }); await B.run(5); };
  B.switches = () => B.asked.filter(q => q.url === '/dashboard/links' && q.method === 'POST' && q.form.op === 'lookup');
  B.click = async (e, ms = 60) => { if (!e.disabled && e.onclick) e.onclick({ isTrusted: true, target: e, preventDefault() {} }); await B.run(ms); };
  B.page = p => top.querySelector('.tab[data-page=' + p + ']');
  B.links = async () => { const t = top.querySelector('.tab[data-page=links]'); if (ok(t && t.onclick, 'there is no Links tab')) await B.click(t); };
  B.type = async (v) => { const e = B.in('.geo-addr'); for (let i = 1; i <= v.length; i++) { e.value = v.slice(0, i); (e.on.input || []).forEach(f => f({ target: e })); if (e.oninput) e.oninput({ target: e }); await B.run(5); } };
  B.key = async (key, o = {}) => { const e = B.in('.geo-addr'); (e.on.keydown || []).forEach(f => f(Object.assign({ key, target: e, isTrusted: true, preventDefault() {} }, o))); await B.run(60); };
  B.look = async (v, ms) => { if (v !== undefined) await B.type(v); await B.click(B.in('.geo-btn'), ms); };
  B.lookups = () => B.asked.filter(q => q.url === '/dashboard/lookup');
  B.saves = () => B.asked.filter(q => q.url === '/dashboard/links' && q.method === 'POST' && q.form.op !== 'lookup');
  B.boxes = () => ['location', 'latitude', 'longitude', 'locator'].map(k => top.querySelector(`#netForms [data-sec="node"][data-key="${k}"]`).value);
  return B;
}
async function there(lookup, o) { const B = browser(Object.assign({ lookup }, o)); await B.run(200); await B.links(); ok(B.box(), 'there is no lookup on the Links tab'); return B; }
const OSM_NAME = 'OpenStreetMap (Nominatim)', SEARCH = 'https://nominatim.openstreetmap.org/search', POLICY = 'https://operations.osmfoundation.org/policies/nominatim/';

/* ---- the tests ---- */
const tests = [];
const test = (name, f) => tests.push([name, f]);
const COPYRIGHT = 'https://www.openstreetmap.org/copyright';

test('OpenStreetMap\'s public service: what is said before anything is asked', async () => {
  const B = await there(OSM), say = B.words('.geo-where');
  ok(say.startsWith('Towns and public places only.'), `what may be typed is not the first thing that is said: ${say}`);
  ok(say.includes(`sends this text to ${OSM_NAME}, OpenStreetMap’s public place search at ${SEARCH}`), `whom it goes to: ${say}`);
  ok(/public place search/.test(say) && /address of your network/.test(say) && /keep/.test(say), `that others see it, and what they see: ${say}`);
  ok(say.includes('as this unit’s setup.conf says') && B.in('.geo-off').hidden && B.in('.geo-offer').hidden, `chosen in setup.conf, and not offered to be changed here: ${say}`);
  ok(/no home address/.test(say) && /nothing private/.test(say), `what not to type: ${say}`);
  ok(/number/.test(say) && /by hand|type the numbers/.test(say), `what can be done for an exact position: ${say}`);
  ok(/Nothing is sent while you type/.test(say) && /nothing is saved until you press Save node/.test(say), say);
  const a = B.in('.geo-where').querySelectorAll('a');
  eq(a.map(x => [x.getAttribute('href'), x.textContent, x.getAttribute('target'), x.getAttribute('rel')]), [[COPYRIGHT, 'OpenStreetMap contributors', '_blank', 'noopener noreferrer'],
    [POLICY, 'usage policy of the public Nominatim', '_blank', 'noopener noreferrer']], 'whose data it is, and its policy');
  ok(say.endsWith('Map data © OpenStreetMap contributors (ODbL); usage policy of the public Nominatim.'), `whose data it is, in words: ${say}`);
  eq([B.words('.geo-label'), B.in('.geo-addr').placeholder], ['Town or public place', 'Town or landmark, country'], 'what the box asks for');
  ok(!/street|number|home|house/i.test(B.in('.geo-addr').placeholder), 'the box invites an address');
  eq([B.in('.geo-addr').disabled, B.in('.geo-btn').disabled, B.in('.geo-addr').getAttribute('autocomplete'), B.in('.geo-addr').getAttribute('aria-describedby') === B.in('.geo-where').id], [false, false, 'off', true], 'the box');
  eq([B.lookups().length, B.saves().length], [0, 0], 'something was asked by opening the tab');
});
test('... asked by a press of the button or Enter, and at no other moment', async () => {
  const B = await there(OSM);
  await B.type('Fictiedorp, Nergensland'); await B.run(60000);
  eq(B.lookups().length, 0, 'asked while somebody types');
  await B.key('a'); await B.key('Enter', { isComposing: true });
  eq(B.lookups().length, 0, 'another key asks');
  await B.look();
  eq(B.lookups().map(q => [q.method, q.credentials, q.cache, q.form]), [['POST', 'same-origin', 'no-store', { token: 'the-token', q: 'Fictiedorp, Nergensland', to: OSM }]], 'what is sent');
  await B.key('Enter');
  eq(B.lookups().length, 2, 'Enter');
  await B.run(600000);
  eq(B.lookups().length, 2, 'it asks by itself');
  B.slow = 3000; await B.look('Fictiedorp', 5); await B.click(B.in('.geo-btn'), 5); await B.key('Enter');
  eq(B.lookups().length, 3, 'the same one, pressed again while it is under way');
  await B.run(5000);
  B.in('.geo-addr').value = '  '; await B.look();
  eq([B.lookups().length, B.words('.geo-msg')], [3, 'Type a town or a public place first.'], 'nothing typed');
  ok(B.asked.every(q => q.url.startsWith('/dashboard/')), `asked elsewhere: ${B.asked.map(q => q.url)}`);
  eq([B.opened, B.dialog, B.reloads], [[], false, 0], 'something else was opened');
});
test('... what it finds is a list to choose from, and nothing is saved by it', async () => {
  const B = await there(OSM), before = B.boxes();
  await B.look('Fictiedorp');
  eq([B.boxes(), B.saves().length], [before, 0], 'the boxes changed before somebody chose');
  eq(B.box().querySelectorAll('.geo-pick').map(e => [e.querySelector('.geo-name').textContent, e.querySelector('.geo-at').textContent]),
    [['Fictiedorp, Noordzee, Nergensland', 'Fictiedorp · 51.5, 2.5 · JO11GM'], ['Vuurtoren <b>van</b> Fictiedorp', '51.6, 2.6 · JO11HO']], 'the list');
  eq([B.words('.geo-credit'), B.in('.geo-where').querySelector('a').getAttribute('href')], [CREDIT, COPYRIGHT], 'whose data it is, beside what was found');
  await B.click(B.box().querySelectorAll('.geo-pick')[0]);
  eq(B.boxes(), ['Fictiedorp', '51.5', '2.5', 'JO11GM'], 'what was chosen');
  ok(/Not saved yet/.test(B.words('.geo-msg')), B.words('.geo-msg'));
  await B.run(60000);
  eq(B.saves().length, 0, 'it was saved by itself');
  await B.click(B.box().closest('.linkcard').querySelector('.card-save'));
  eq(B.saves().map(q => JSON.parse(q.form.data).sets), [[['location', 'Fictiedorp'], ['latitude', '51.5'], ['longitude', '2.5'], ['locator', 'JO11GM']].map(([key, value]) => ({ section: 'node', key, value }))], 'Save node');
});
test('... what the unit does not send is said, and nothing is changed', async () => {
  const B = await there(OSM), before = B.boxes(), why = 'this goes to a public service, so a town or a public place';
  B.answer = () => [400, { ok: false, error: why }];
  await B.look('Kade 1, Fictiedorp');
  eq([B.words('.geo-msg'), B.boxes(), B.box().querySelectorAll('.geo-pick').length, B.words('.geo-credit')], [`Not looked up: ${why}. The boxes below are as they were.`, before, 0, ''], 'refused');
  for (const a of [[429, { ok: false, error: 'one lookup at a time' }], [502, { ok: false, error: 'x' }], [504, { ok: false, error: 'x' }], [500, ''], [0]]) {
    B.answer = () => a; await B.look('Fictiedorp');
    ok(B.words('.geo-msg').startsWith('Not looked up: '), `${a[0]}: ${B.words('.geo-msg')}`);
  }
  const n = B.lookups().length; await B.run(600000);
  eq([B.lookups().length, B.boxes()], [n, before], 'asked again by itself');
  B.answer = () => [200, { ok: true, results: [], credit: '' }]; await B.look('Dorp');
  ok(/^Nothing found\./.test(B.words('.geo-msg')), B.words('.geo-msg'));
});
test('the owner chose another service since the page was opened: it is named before anything goes there', async () => {
  const B = await there(OWN);
  B.answer = (q) => q.form.to === OSM ? [200, { ok: true, results: PLACES, credit: CREDIT }] : [409, { ok: false, lookup: OSM, error: 'this unit asks another address service now' }];
  await B.look('Kade 1, Fictiedorp');
  eq([B.lookups().length, B.lookups()[0].form.to, B.box().querySelectorAll('.geo-pick').length], [1, OWN, 0], 'it asked again by itself');
  ok(B.words('.geo-msg').startsWith('Not looked up: this unit asks another address service now'), B.words('.geo-msg'));
  ok(B.words('.geo-where').startsWith('Towns and public places only.') && B.words('.geo-where').includes(OSM), `the words of the one before are still there: ${B.words('.geo-where')}`);
  eq([B.words('.geo-label'), B.in('.geo-addr').placeholder, B.in('.geo-addr').value], ['Town or public place', 'Town or landmark, country', 'Kade 1, Fictiedorp'], 'the box');
  await B.look('Fictiedorp');
  eq([B.lookups()[1].form.to, B.box().querySelectorAll('.geo-pick').length], [OSM, 2], 'then it is asked');
  /* and when the page reads the links anew, after a save: whoever is asked then */
  B.lookup = OWN; await B.click(B.box().querySelectorAll('.geo-pick')[0]); await B.click(B.box().closest('.linkcard').querySelector('.card-save'), 200);
  eq([B.in('.geo-addr').placeholder, B.shown('a').length], ['Street and number, town, country', 0], 'an own service again');
});
test('a service of the owner\'s own: as before, and no word of OpenStreetMap', async () => {
  const B = await there(OWN);
  eq(B.words('.geo-where'), `Look up sends this text to ${OWN}, the address service the owner of this unit chose, and nothing else. Nothing is sent while you type, and nothing is saved until you press Save node.`, 'what is said');
  eq([B.words('.geo-label'), B.in('.geo-addr').placeholder], ['Address or place', 'Street and number, town, country'], 'the box');
  ok(!/openstreetmap/i.test(B.seen()), B.seen());
  B.answer = () => [200, { ok: true, results: PLACES.slice(0, 1), credit: 'the maps of nowhere' }];
  await B.look('Kade 1, Fictiedorp');
  eq([B.lookups()[0].form, B.words('.geo-credit')], [{ token: 'the-token', q: 'Kade 1, Fictiedorp', to: OWN }, 'the maps of nowhere'], 'asked');
  B.in('.geo-addr').value = ''; await B.look();
  eq(B.words('.geo-msg'), 'Type an address or a place first.', 'nothing typed');
});
test('no service chosen: typed in by hand, and OpenStreetMap (Nominatim) offered with what it means', async () => {
  const B = await there(null);
  eq([B.in('.geo-addr').disabled, B.in('.geo-btn').disabled], [true, true], 'it can be pressed');
  eq(B.words('.geo-where'), 'Address lookup: off. Type the position in by hand; nothing is sent anywhere then.', 'what is said');
  await B.click(B.in('.geo-btn'));
  eq(B.lookups().length, 0, 'asked');
  const offer = B.words('.geo-offer');
  ok(!B.in('.geo-offer').hidden && offer.includes(`switch on ${OSM_NAME}, OpenStreetMap’s public place search, at ${SEARCH}`), `what is offered: ${offer}`);
  for (const must of ['when you press Look up, and at no other moment', 'not when you switch it on', 'Internet address of your network', 'Towns and public places only',
                      'no house number', 'one private unit', 'one lookup at a time', 'SmartSPOT-setup', 'nothing about you or this unit'])
    ok(offer.includes(must), `not said: ${must}`);
  ok(!/ssh|sudo|setup\.conf/i.test(B.seen()), `it asks for something nobody can do on the page: ${B.seen()}`);
  eq(B.in('.geo-offer').querySelectorAll('a').map(x => x.getAttribute('href')), [COPYRIGHT, POLICY], 'whose data it is, and its policy');
  eq([B.in('.geo-agree').checked, B.in('.geo-on').disabled, B.words('.geo-on'), B.in('.geo-off').hidden], [false, true, `Switch on ${OSM_NAME}`, true], 'not without a tick');
  await B.click(B.in('.geo-on'));
  eq(B.switches().length, 0, 'switched on without the tick');
  await B.tick(true);
  eq(B.in('.geo-on').disabled, false, 'the tick');
  await B.run(600000);
  eq([B.switches().length, B.lookups().length], [0, 0], 'something was sent by the tick, or by waiting');
  await B.click(B.in('.geo-on'));
  eq(B.switches().map(q => [q.method, q.credentials, q.cache, q.form]), [['POST', 'same-origin', 'no-store', { token: 'the-token', op: 'lookup', data: '{"on":true,"agree":true}' }]], 'switched on');
  eq(B.lookups().length, 0, 'switching it on looked something up');
  ok(B.words('.geo-msg').includes('Nothing has been sent'), B.words('.geo-msg'));
  ok(B.words('.geo-where').includes('as it was switched on here'), B.words('.geo-where'));
  eq([B.in('.geo-addr').disabled, B.words('.geo-label'), B.in('.geo-offer').hidden, B.in('.geo-off').hidden], [false, 'Town or public place', true, false], 'switched on');
  await B.run(600000);
  eq(B.lookups().length, 0, 'it asks by itself');
  await B.look('Fictiedorp');
  eq(B.lookups().map(q => q.form.to), [OSM], 'then a press asks it');
  await B.click(B.in('.geo-off'));
  eq(B.switches().map(q => q.form.data), ['{"on":true,"agree":true}', '{"on":false}'], 'switched off');
  eq([B.in('.geo-addr').disabled, B.in('.geo-offer').hidden, B.in('.geo-agree').checked, B.in('.geo-on').disabled], [true, false, false, true], 'off again: offered anew, and a new tick wanted');
  eq([B.opened, B.dialog, B.reloads, B.saves().length], [[], false, 0, 0], 'something else was done');
});
test('... the unit does not take it: said, and nothing changes', async () => {
  const B = await there(null);
  B.switched = () => [400, { ok: false, error: 'This unit\'s setup.conf says which address lookup it has (geocoder_url): the page cannot change that' }];
  await B.tick(true); await B.click(B.in('.geo-on'));
  ok(B.words('.geo-msg').startsWith('Not changed: This unit\'s setup.conf says'), B.words('.geo-msg'));
  eq([B.in('.geo-addr').disabled, B.in('.geo-offer').hidden, B.lookups().length], [true, false, 0], 'as it was');
});
test('off in the unit\'s setup.conf: typed in by hand, and nothing is offered', async () => {
  const B = await there(null, { by: 'conf' });
  eq(B.words('.geo-where'), 'The address lookup is switched off in this unit’s setup.conf: type the position in by hand.', 'what is said');
  eq([B.in('.geo-addr').disabled, B.in('.geo-offer').hidden, B.in('.geo-off').hidden, B.shown('a').length], [true, true, true, 0], 'nothing offered');
  ok(!/openstreetmap/i.test(B.seen()), B.seen());
});
test('BrandMeister Radio ID takes seven digits without an SSID', async () => {
  const B = await there(null, { networks: { brandmeister: { kind: 'brandmeister', enabled: true, radio_id: 2060000, node: 206000001 } } });
  const id = B.el('netForms').querySelector('[data-sec="brandmeister"][data-key="radio_id"]');
  const save = id.closest('.linkcard').querySelector('.card-save');
  const hint = id.closest('label').querySelector('.cfg-hint').textContent;
  ok(/7-digit repeater ID/.test(hint) && /without an SSID/.test(hint) && /not a terminal connection/.test(hint), hint);
  for (const value of ['2060001-01', '206000101', '20600A1', '206001']) {
    id.value = value;
    await B.click(save);
    eq([B.saves().length, B.el('linksBanner').textContent, id.value], [0, hint, value], 'refused ' + value);
  }
  id.value = '2060001-01';
  await B.click(B.page('control'));
  eq([B.saves().length, B.el('page-links').hidden], [0, false], 'save before leaving also refuses the SSID');
  id.value = '2060001';
  await B.click(save);
  eq(B.saves().map(q => JSON.parse(q.form.data).sets), [[{ section: 'brandmeister', key: 'radio_id', value: '2060001' }]], 'seven digits sent as typed');
});
test('Links asks once for cards and slots together, waits for success, and warns on reload', async () => {
  const B = await there(null, { slots: [{ slot: 1, target: 'svxlink', priority: 0 }] });
  const control = B.page('control'), edit = B.el('netForms').querySelector('[data-key="sysop"]');
  const warns = () => {
    const event = { preventDefault() { this.prevented = true; } };
    B.beforeunload(event);
    return !!event.prevented;
  };
  ok(!warns(), 'clean tab');
  edit.value = 'New';
  B.el('setForms').querySelector('[data-key="linger_sec"]').value = '120';
  B.el('slotForms').querySelector('.slot-p').value = '3';
  ok(warns(), 'unsaved warning');
  B.confirm = false;
  await B.links(); await B.click(control);
  eq([B.prompts, B.saves().length, B.el('page-links').hidden, edit.value], [1, 0, false, 'New'], 'cancel stays');
  B.confirm = true; B.refuse = true;
  await B.click(control);
  eq([B.prompts, B.saves().length, B.el('page-links').hidden, warns()], [2, 1, false, true], 'refusal stays');
  B.refuse = false;
  await B.click(control, 5); await B.click(control, 5);
  eq([B.prompts, B.saves().length, B.el('page-links').hidden], [3, 2, false], 'pending save');
  await B.run(100);
  eq(JSON.parse(B.saves()[1].form.data).sets, [
    { section: 'node', key: 'linger_sec', value: '120' }, { section: 'node', key: 'sysop', value: 'New' },
    { section: 'slots', key: '1', value: 'svxlink+++' },
  ], 'one change for both cards and the slot');
  eq([B.el('page-control').hidden, warns()], [false, false], 'success leaves');
  await B.links(); await B.click(control);
  eq(B.prompts, 3, 'no prompt on a clean tab');
});
test('new edits during the Links save stay on the tab', async () => {
  const B = await there(null);
  const field = () => B.el('netForms').querySelector('[data-key="sysop"]');
  field().value = 'First';
  await B.click(B.page('control'), 5);
  field().value = 'Second';
  await B.run(100);
  eq([B.prompts, B.saves().length, B.el('page-links').hidden, field().value], [1, 1, false, 'Second'], 'new edit kept');
});

test('standalone Links waits for the control socket and keeps refused edits', async () => {
  const B = browser({ pathname: '/' }), node = NODE(), writes = [];
  B.refuse = true;
  B.window.cmd = async (op, data) => {
    if (op === 'get_config') return { ok: true, result: { node: { ...node }, networks: {}, slots: [] } };
    if (op !== 'set_config') return { ok: false };
    writes.push(data);
    if (!B.refuse) node[data.key] = data.value;
    return { ok: !B.refuse };
  };
  B.window.setAuthed(true); await B.run(30); await B.links();
  const field = () => B.el('netForms').querySelector('[data-key="sysop"]');
  field().value = 'New';
  await B.click(B.page('control'));
  eq([B.prompts, B.el('page-links').hidden, field().value], [1, false, 'New'], 'refused');
  B.refuse = false;
  await B.click(B.page('control'));
  eq([B.prompts, B.el('page-links').hidden, node.sysop, writes.length], [2, true, 'New', 2], 'saved');
});
test('live Links offers one confirmed reset only for a signed-in certificate SvxLink', async () => {
  const links = ['svxlink', 'brandmeister', 'allstar', 'svxlink', 'echolink', 'dstar', 'svxlink', 'fusion']
    .map((network, i) => ({ slot: i + 1, network, default_tg: 1 }));
  links[0].uses_cert = false;
  links[3].uses_cert = true;
  // Slot 7 represents a snapshot without the flag. Slot -1 has no digit for reset_cert.
  links.push({ slot: -1, network: 'svxlink', uses_cert: true, default_tg: 1 });
  const show = async B => {
    B.window.onMsg({ type: 'state', engine: { selected: { slot: 1 } }, links });
    await B.click(B.el('btnLinksToggle'));
    eq(B.el('linkGrid').children.length, links.length, 'all rows shown');
  };
  const remove = B => B.el('linkGrid').querySelectorAll('button').filter(b => b.textContent === 'Remove certificate');
  const B = browser({ pathname: '/' }), sent = [], prompts = [];
  await show(B);
  eq(remove(B).length, 0, 'signed out');
  B.window.cmd = async (op, data) => { if (op !== 'get_config') sent.push([op, data]); return { ok: true }; };
  B.window.setAuthed(true);
  const slots = () => remove(B).map(b => b.closest('.linkrow').querySelector('.slot').textContent);
  eq(slots(), ['4'], 'certificate row only');
  const button = remove(B)[0];
  if (button) {
    B.window.confirm = text => { prompts.push(text); return prompts.length === 2; };
    await B.click(button);
    ok(/deletes the current certificate.*link drops until the reflector sysop signs the new request/is.test(prompts[0]), 'warn before deleting');
    eq(sent, [], 'cancel sends nothing');
    await B.click(button);
    eq(sent, [['reset_cert', { slot: 4 }]], 'only reset the clicked slot, with no second restart');
  }
  B.window.onMsg({ type: 'state', engine: { selected: { slot: 1 } }, links: [
    { slot: 0, network: 'svxlink', uses_cert: true }, links[3], { ...links[1], uses_cert: true }
  ] });
  eq(slots(), ['0', '4'], 'all certificate SvxLink rows, even slot zero, and never another network');
  B.window.setAuthed(false);
  eq(remove(B).length, 0, 'removed on logout');
  const guest = browser({ session: 401 });
  await guest.run(100);
  await show(guest);
  eq(remove(guest).length, 0, 'guest');
});
test('a guest has none of it', async () => {
  const B = browser({ lookup: OSM, session: 401 }); await B.run(3000);
  eq([B.el('page-links'), B.asked.some(q => /links|lookup/.test(q.url))], [null, false], 'a guest');
});

(async () => {
  for (const [name, f] of tests) { what = name; try { await f(); } catch (e) { failed++; checks++; console.log(`FAIL [${name}] ${e.stack}`); } }
  console.log(`lookup: ${checks} checks, ${failed} failed — ${failed ? 'FAILED' : 'ok'}`);
  process.exit(failed ? 1 : 0);
})();
