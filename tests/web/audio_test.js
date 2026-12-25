#!/usr/bin/env node
/* audio_test.js — the audio meter of the Control page and listening to it, as web/app.js does them: what it asks, what it
   shows and what it plays, for who is signed in, for a guest, and served by the hotspot program itself.

     node tests/web/audio_test.js

   The whole of app.js runs, as it is, with a stand-in for what a browser gives it: the document, the WebSocket, fetch, the
   sound output, and a clock that only moves when the test says so. No browser, no network, no sound: what would be played is
   kept and looked at. How it looks, and that a real browser does the same, this cannot say. */
'use strict';
const fs = require('fs'), path = require('path'), vm = require('vm');
const WEB = process.env.WEB_DIR || path.join(__dirname, '../../web');
const js = fs.readFileSync(path.join(WEB, 'app.js'), 'utf8'), html = fs.readFileSync(path.join(WEB, 'index.html'), 'utf8');

let checks = 0, failed = 0, what = '';
function ok(cond, text) { checks++; if (!cond) { failed++; if (failed <= 60) console.log(`FAIL [${what}] ${text}`); } return cond; }
function eq(got, want, text) { const a = JSON.stringify(got), b = JSON.stringify(want); return ok(a === b, `${text}: got ${a}, wanted ${b}`); }
const last = (a) => a[a.length - 1];

/* ---- what a browser gives a page ---- */
const RATE = 16000;
class El {
  constructor(id, dom) {
    Object.assign(this, { id, dom, style: {}, dataset: {}, hidden: false, kids: [], attrs: {}, names: new Set(), textContent: '', innerHTML: '', value: '', checked: false, disabled: false, gone: false, on: {}, drawn: [] });
    this.classList = { toggle: (c, on) => { if (on === undefined) on = !this.names.has(c); if (on) this.names.add(c); else this.names.delete(c); return on; }, add: (c) => this.names.add(c), remove: (c) => this.names.delete(c), contains: (c) => this.names.has(c) };
    this.clientWidth = 640; this.clientHeight = 80; this.isConnected = true;
  }
  set className(v) { this.names = new Set(String(v).split(' ').filter(Boolean)); } get className() { return [...this.names].join(' '); }
  get children() { return this.kids; } get childElementCount() { return this.kids.length; } get firstChild() { return this.kids[0] || null; }
  setAttribute(k, v) { this.attrs[k] = String(v); } getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; } removeAttribute(k) { delete this.attrs[k]; }
  appendChild(e) { this.kids.push(e); return e; } append(...e) { this.kids.push(...e); } prepend(...e) { this.kids.unshift(...e); } insertBefore(e) { this.kids.unshift(e); return e; }
  removeChild(e) { this.kids = this.kids.filter(k => k !== e); } replaceChildren(...e) { this.kids = e; } remove() { this.gone = true; }
  querySelector() { return new El('', this.dom); } querySelectorAll() { return []; } closest() { return null; } contains() { return false; } focus() {} setSelectionRange() {}
  addEventListener(t, f) { (this.on[t] = this.on[t] || []).push(f); }
  getBoundingClientRect() { return { width: this.clientWidth, height: this.clientHeight, left: 0, top: 0 }; }
  getContext() { return this.ctx || (this.ctx = pen(this)); }
}
/* a canvas's pen: what is filled in the colour of the spectrum, since it was cleared the last time */
function pen(el) {
  const p = { fillStyle: '', strokeStyle: '', font: '', textAlign: '', textBaseline: '', lineWidth: 1, globalAlpha: 1 };
  for (const k of ['setTransform', 'scale', 'save', 'restore', 'beginPath', 'moveTo', 'lineTo', 'closePath', 'stroke', 'strokeText', 'fill', 'rect', 'clip', 'measureText']) p[k] = () => ({ width: 10 });
  p.clearRect = () => { el.drawn = []; };
  p.fillRect = (x, y, w, h) => { el.drawn.push({ x, y, w, h, style: p.fillStyle }); };
  p.fillText = (t) => { el.drawn.push({ text: String(t) }); };
  return p;
}

function browser({ at = '/dashboard/', session = 204, reply = {}, sound = true, asleep = false } = {}) {
  const B = { now: 5000, timers: [], frames: [], sockets: [], asked: [], played: [], contexts: [], els: {}, hidden: false, win: {}, doc: {}, wanted: new Set(), reloads: 0, ticket: 0 };
  let no = 0;
  const el = (id) => B.els[id] || (B.els[id] = new El(id, B));
  const tabs = ['control', 'links', 'buttons', 'dtmf', 'ctcss', 'radio', 'system'].map(p => { const t = new El('', B); t.dataset.page = p; return t; });
  B.tab = (p) => { const t = tabs.find(x => x.dataset.page === p); if (t && t.onclick && !t.gone) t.onclick({ isTrusted: true, target: t }); };
  el('login').hidden = true;
  const document = {
    body: new El('body', B), documentElement: new El('html', B), activeElement: null,
    get hidden() { return B.hidden; }, get visibilityState() { return B.hidden ? 'hidden' : 'visible'; },
    getElementById: (id) => { B.wanted.add(id); const e = el(id); return e.gone ? null : e; },
    createElement: () => new El('', B), createTextNode: (t) => ({ textContent: t }),
    querySelectorAll: (q) => q === '.tab' ? tabs.filter(t => !t.gone) : q.startsWith('.tab[data-page=') ? tabs.filter(t => !t.gone && q === `.tab[data-page=${t.dataset.page}]`) : [],
    querySelector: (q) => document.querySelectorAll(q)[0] || null,
    addEventListener: (t, f) => { (B.doc[t] = B.doc[t] || []).push(f); },
  };
  class Socket {
    constructor(url) { this.url = url; this.readyState = 0; this.sent = []; this.raw = 0; B.sockets.push(this); B.later(5, () => { if (this.readyState === 0) { this.readyState = 1; this.onopen && this.onopen({}); } }); }
    send(t) { if (this.readyState !== 1) throw new Error('not open'); const m = JSON.parse(t); this.sent.push(m); B.heard && B.heard(m, this); }
    say(m) { this.onmessage({ data: m instanceof ArrayBuffer ? m : JSON.stringify(m) }); }
    close() { if (this.readyState > 1) return; this.readyState = 3; B.later(1, () => this.onclose && this.onclose({})); }
  }
  class Sound {
    constructor(o) { if (!sound) throw new Error('no sound here'); this.state = asleep ? 'suspended' : 'running'; this.born = B.now; this.inClick = !!B.clicking; this.sampleRate = (o && o.sampleRate) || 48000; this.destination = { end: true }; B.contexts.push(this); }
    get currentTime() { return this.state === 'closed' ? this.over : this.state === 'running' ? (B.now - this.born) / 1000 : 0; }
    createBuffer(ch, n, rate) { const d = new Float32Array(n); return { length: n, duration: n / rate, sampleRate: rate, getChannelData: () => d, copyToChannel: (x) => d.set(x) }; }
    createBufferSource() { const c = this, s = { ctx: c, to: null, stopped: null, connect: (x) => { s.to = x; return x; }, disconnect: () => { s.to = null; }, start: (t) => { s.at = t === undefined ? c.currentTime : t; s.made = B.now; B.played.push(s); }, stop: () => { if (s.stopped == null) s.stopped = c.currentTime; } }; return s; }
    createGain() { const g = { gain: { value: 1, setValueAtTime() {}, linearRampToValueAtTime() {} }, connect: (x) => x, disconnect() {} }; return g; }
    resume() { if (B.clicking && this.state === 'suspended') { this.state = 'running'; this.born = B.now; } return Promise.resolve(); } suspend() { this.state = 'suspended'; return Promise.resolve(); }
    close() { this.over = this.currentTime; this.state = 'closed'; return Promise.resolve(); }
  }
  const answer = (status, body) => ({ status, ok: status < 400, text: () => Promise.resolve(typeof body === 'string' ? body : JSON.stringify(body)), json: () => Promise.resolve(body) });
  function fetch(url, o = {}) {
    const q = { url: String(url), method: o.method || 'GET', credentials: o.credentials, keepalive: !!o.keepalive, at: B.now };
    if (o.body) for (const p of o.body.split('&')) { const [k, v] = p.split('='); q[k] = decodeURIComponent(v); }
    B.asked.push(q);
    const key = q.method === 'POST' ? q.op : q.url;
    let a = key in reply ? reply[key] : undefined;
    if (typeof a === 'function') a = a(q, B);
    if (a === undefined) a = q.url === '/dashboard/session' ? [session, ''] : q.url === '/dashboard/links' ? [200, { ok: true, token: 'the-token', config: {}, apply: null }] :
      q.op === 'listen' ? [200, { ok: true, id: String(++B.ticket).padStart(32, '0') }] : q.url === '/dashboard/monitor' ? [200, { ok: true, seq: 0, state: STATE(), hello: HELLO, events: [] }] : [404, ''];
    return new Promise((res, rej) => B.later(a[2] || 20, () => a[0] ? res(answer(a[0], a[1])) : rej(new Error('away'))));
  }
  B.later = (ms, f, every) => { const t = { id: ++no, at: B.now + Math.max(0, ms || 0), f, every }; B.timers.push(t); return t.id; };
  const clear = (id) => { B.timers = B.timers.filter(t => t.id !== id); };
  const sandbox = {
    document, fetch, WebSocket: Socket, console, Math, JSON, Map, Set, Array, Object, String, Number, Date: class extends Date { constructor(...a) { super(...(a.length ? a : [1797000000000 + B.now])); } static now() { return 1797000000000 + B.now; } }, Promise, URLSearchParams, DataView, ArrayBuffer, Float32Array, Int16Array, Uint8Array, isNaN, parseInt, parseFloat, encodeURIComponent, decodeURIComponent,
    performance: { now: () => B.now }, AudioContext: Sound, devicePixelRatio: 1, getComputedStyle: () => ({ getPropertyValue: (k) => ({ '--amber': '#f9b934' }[k] || '#222') }),
    location: { pathname: at, protocol: 'http:', host: 'smartspot.local', search: '', reload: () => { B.reloads++; }, assign: (u) => { B.went = u; } },
    sessionStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    setTimeout: (f, ms) => B.later(ms, f), setInterval: (f, ms) => B.later(ms, f, ms), clearTimeout: clear, clearInterval: clear,
    requestAnimationFrame: (f) => { B.frames.push({ id: ++no, f }); return no; }, cancelAnimationFrame: (id) => { B.frames = B.frames.filter(x => x.id !== id); },
    matchMedia: () => ({ matches: false, addEventListener() {} }), ResizeObserver: class { observe() {} disconnect() {} }, confirm: () => false,
    addEventListener: (t, f) => { (B.win[t] = B.win[t] || []).push(f); },
  };
  sandbox.window = sandbox; sandbox.globalThis = sandbox;
  B.box = vm.createContext(sandbox);
  B.settle = async () => { for (let i = 0; i < 30; i++) await Promise.resolve(); };
  /* the clock: everything that is due until then, in its order, a picture every 20 ms while the page is in view */
  B.run = async (ms, each) => {
    const end = B.now + ms;
    while (B.now < end) {
      B.now = Math.min(end, B.now + 5);
      for (;;) {
        const t = B.timers.filter(x => x.at <= B.now).sort((a, b) => a.at - b.at || a.id - b.id)[0];
        if (!t) break;
        if (t.every) t.at += Math.max(1, t.every); else B.timers = B.timers.filter(x => x !== t);
        t.f(); await B.settle();
      }
      if (B.now % 20 === 0 && !B.hidden) { const f = B.frames; B.frames = []; f.forEach(x => x.f(B.now)); }
      if (each) each(B.now);
      await B.settle();
    }
  };
  B.click = (id, trusted = true) => { const e = el(id); if (e.gone || e.disabled || e.hidden || !e.onclick) return false; B.clicking = trusted; e.onclick({ isTrusted: trusted, target: e, preventDefault() {} }); B.clicking = false; return true; };
  B.see = (hidden) => { B.hidden = hidden; (B.doc.visibilitychange || []).forEach(f => f({})); };
  B.leave = () => (B.win.pagehide || []).forEach(f => f({}));
  B.el = el;
  B.ws = () => last(B.sockets);
  B.sent = (cmd) => B.sockets.flatMap(s => s.sent).filter(m => m.cmd === cmd);
  B.posts = () => B.asked.filter(q => q.method === 'POST');
  /* sound that is heard now or will be: started, not stopped, not over, and connected to the end */
  B.sounding = () => B.played.filter(s => s.stopped == null && s.to && s.ctx.state === 'running' && s.at + s.buffer.duration > s.ctx.currentTime);
  return B;
}
const HELLO = { type: 'hello', fw: 'test', proto: 1, node: { callsign: 'N0TEST', operator: 'N0TEST' } };
const STATE = () => ({ type: 'state', radio: { freq_hz: 434925000, freq_tx_hz: 434925000, bandwidth: 'narrow', cos_open: false, rssi: -1, smeter_notenna2: true, smeter_rssi_lo: 79, smeter_rssi_hi: 100 },
  engine: { state: 'idle', rx_link: -1, selected: { slot: 1, network: 'svxlink', target: 8, label: '' }, follow: { active: false }, call: {} }, links: [], muted: [], talker: null, dtmf: [] });

/* ---- the hotspot program at the other end of the WebSocket ---- */
const IN = { band: 8, db: -15 }, OUT = { band: 20, db: -9 };
const side = (s, more) => Object.assign({ state: 'ok', peak_db: s.db + 3, rms_db: s.db, clipped: 0, bands: Array.from({ length: 64 }, (_, i) => i === s.band ? s.db : -120) }, more);
function hotspot(B, o = {}) {
  const H = { look: null, stream: 0, listen: null, sent: 0, heard: 0, out: { state: 'idle' }, in: side(IN, { carrier: false }), n: 0, quiet: false, tickets: new Set(), refuse: '', slow: 0, log: [] };
  B.heard = (m, s) => {
    H.log.push(m);
    const say = (r) => B.later(2, () => { if (s.readyState === 1) s.say(r); });
    if (m.cmd === 'meter') { H.look = { t: m.t, at: B.now, s }; say(o.old ? { id: m.id, ok: false, error: 'unknown cmd' } : { id: m.id, ok: true, result: {} }); }
    if (m.cmd === 'listen' && !m.on) { H.listen = null; say({ id: m.id || '', ok: true, result: {} }); }
    if (m.cmd === 'listen' && m.on) {
      H.listen = null;
      if (H.refuse) { say({ id: m.id, ok: false, error: H.refuse }); return; }
      H.listen = { stream: ++H.stream, src: m.src, s, sent: 0, heard: 0, ticket: m.ticket };
      say({ id: m.id, ok: true, result: { stream: H.stream, src: m.src, rate: RATE } });
    }
    if (m.cmd === 'heard' && H.listen && m.stream === H.listen.stream) H.listen.heard = m.n;
  };
  /* called every 5 ms of the clock: a reading every 50 ms while somebody looks, a block every 40 ms to who listens: of what
     goes to the transmitter while it is fed, else of what comes in */
  H.tick = (now) => {
    if (H.quiet) return;
    if (H.look && H.look.s.readyState === 1 && now % 50 === 0 && now - H.look.at < 5000 && !o.old)
      H.look.s.say({ type: 'meter', t: H.look.t, dt: now - H.look.at - H.slow, rate: RATE, band_hz: 125, in: H.in, out: H.out });
    const l = H.listen;
    if (l && l.src === 'auto' && l.s.readyState === 1 && now % 40 === 0 && l.sent - l.heard < 20) l.s.say(H.block(l.stream, H.out.state === 'ok' ? 'out' : 'in', ++l.sent));
  };
  H.block = (stream, src, n, samples = 640) => {
    const b = new ArrayBuffer(8 + 2 * samples), v = new DataView(b);
    v.setUint8(0, 1); v.setUint8(1, src === 'out' ? 1 : 0); v.setUint16(2, stream, true); v.setUint32(4, n, true);
    for (let i = 0; i < samples; i++) v.setInt16(8 + 2 * i, (src === 'out' ? 2000 : 1000) + n % 100, true);      /* a value that says which */
    return b;
  };
  return H;
}
async function open(o = {}) {
  const B = browser(o), H = hotspot(B, o);
  B.H = H;
  vm.runInContext(js, B.box, { filename: 'app.js' });
  const run = B.run; B.run = (ms) => run(ms, H.tick);
  await B.run(30);
  if (B.ws()) { B.ws().say(HELLO); B.ws().say(STATE()); }
  await B.run(40);
  return B;
}
const AMBER = '#f9b934';
const bars = (B) => B.el('audPlot').drawn.filter(d => d.style === AMBER && d.h > 1);
const said = (B) => B.el('audPlot').drawn.filter(d => d.text && !/^-?−?\d/.test(d.text)).map(d => d.text).join(' ');
/* in which of the 64 bands the highest bar is, by its place in the picture */
const topBand = (B) => { const b = bars(B).sort((p, q) => q.h - p.h)[0]; return b ? Math.floor((b.x + b.w / 2) / B.el('audPlot').clientWidth * 64) : -1; };
const srcOf = (s) => s.buffer.getChannelData(0)[0] * 32768 >= 2000 ? 'out' : 'in';

const tests = [];
const T = (name, f) => tests.push([name, f]);

T('every element the meter uses is in the page', async () => {
  const B = await open();
  await B.run(300);
  for (const id of B.wanted) if (/^(aud|btnListen|sm[A-Z]|btnSm)/.test(id)) ok(html.includes(`id="${id}"`), `no element "${id}"`);
  for (const id of ['audPlot', 'audRead', 'audSide', 'audNow', 'btnListen', 'audState']) ok(html.includes(`id="${id}"`) && B.wanted.has(id), `"${id}" is not used`);
  ok(/<\/div>\s*<div class="aud"/.test(html.split('id="smeterVal"')[1] || ''), 'the meter does not follow on the S-meter');
});

T('there is nothing to pick between Input and Output: one Listen, one Mute', async () => {
  const card = (html.split('<div class="aud"')[1] || '').split('</section>')[0];
  ok(card.length > 500, 'the meter is not in the page');
  eq([(card.match(/<button/g) || []).length, /<(input|select|label)\b|role="(radio|radiogroup|tab|switch)"/.test(card)], [1, false], 'buttons in the meter, and anything else to work');
  ok(/id="audSide">Input</.test(card), 'it does not begin with Input');
  const B = await open();
  await B.run(200);
  ok(!B.wanted.has('audIn') && !B.wanted.has('audOut'), 'the script looks for buttons that are gone');
});

T('it starts by itself, muted, and shows what comes in', async () => {
  const B = await open();
  eq(B.sent('meter').length, 1, 'asked for the meter');
  await B.run(1000);
  eq([B.el('audSide').textContent, B.el('audRead').textContent], ['Input', '−15 dBFS'], 'the average now, in whole dB');
  eq(topBand(B), IN.band, 'the band of the tone');
  ok(/no carrier/i.test(B.el('audNow').textContent), 'says nothing about the carrier: ' + B.el('audNow').textContent);
  eq(B.el('audState').textContent, 'muted', 'the player');
  eq(B.el('btnListen').textContent, 'Listen', 'the button');
  ok(/^Input.*no carrier.*average −15 dBFS.*peak −12 dBFS/.test(B.el('audBar').getAttribute('aria-valuetext')), 'said aloud: ' + B.el('audBar').getAttribute('aria-valuetext'));
  eq(B.el('audBar').getAttribute('aria-valuenow'), '-15', 'the level for a screen reader');
  B.H.in = side(IN, { carrier: true });
  await B.run(300);
  ok(/receiving/i.test(B.el('audNow').textContent), 'a carrier is not said: ' + B.el('audNow').textContent);
  await B.run(9000);
  ok(B.sent('meter').length >= 4 && B.sent('meter').length <= 6, `asked ${B.sent('meter').length} times in ten seconds`);
  eq([B.contexts.length, B.posts().length, B.sent('listen').length, B.sent('heard').length], [0, 0, 0, 0], 'muted: no sound output, no request, nothing asked to be played');
});

T('it moves in small steps between two readings, and stands still when nothing changes', async () => {
  const B = await open();
  await B.run(1000);
  const height = () => (bars(B).sort((p, q) => q.h - p.h)[0] || { h: 0 }).h;
  const from = height(), seen = [];
  B.H.in = side({ band: 8, db: -60 }, { carrier: false });
  for (let i = 0; i < 30; i++) { await B.run(20); seen.push(height()); }
  ok(seen.filter((h, i) => i && Math.abs(h - seen[i - 1]) > 0.5).length >= 5, 'it jumps: ' + seen.map(h => h.toFixed(0)).join(' '));
  ok(last(seen) < from * 0.6, 'it does not get there');
  await B.run(2500);
  const f = B.frames.length; await B.run(60);
  ok(f === 0 || B.frames.length === 0, 'it draws on and on although nothing changes');
});

/* what the bar shows, in dBFS; the line of the highest peak */
const barDb = (B) => parseFloat(B.el('audRms').style.width) / 100 * 60 - 60, lineDb = (B) => parseFloat(B.el('audPeak').style.left) / 100 * 60 - 60;
T('a short sound: the bar is up within a tenth of a second and down again as soon, the number with it; the line stays', async () => {
  const B = await open();
  B.H.in = side({ band: 8, db: -70 }, { carrier: true });
  await B.run(2000);
  ok(barDb(B) < -59.5, 'it is not down before: ' + barDb(B));
  const from = B.now, seen = [];
  B.H.in = side({ band: 8, db: -15 }, { carrier: true });
  const watch = async (ms) => { for (let i = 0; i < ms / 10; i++) { await B.run(10); seen.push([B.now - from, barDb(B), B.el('audRead').textContent]); } };
  await watch(150); B.H.in = side({ band: 8, db: -70 }, { carrier: true }); await watch(1000);
  const up = seen.find(x => x[1] > -21), end = seen.filter(x => x[1] > -51).pop(), number = seen.filter(x => x[2] === '−15 dBFS');
  ok(up && up[0] <= 110, `${up && up[0]} ms until the bar is there but for a tenth`);
  ok(end && end[0] - 150 <= 250, `${end && end[0] - 150} ms after its end the bar has still a sixth of the way to go`);
  ok(number.length && number[0][0] <= 60 && number[number.length - 1][0] - 150 <= 60, `the number: from ${number.length && number[0][0]} to ${number.length && number[number.length - 1][0]} ms`);
  ok(Math.abs(lineDb(B) + 12) < 0.1, 'the highest peak is gone: ' + lineDb(B));
  await B.run(700); ok(lineDb(B) < -59, 'the highest peak is there after a second and a half and more: ' + lineDb(B));
});

T('the spectrum begins where the receiver is measured, with marks that say something', async () => {
  const B = await open(), at = (hz) => hz / 8000 * B.el('audPlot').clientWidth;
  B.H.in = side(IN, { carrier: true, bands: Array.from({ length: 64 }, (_, i) => i < 2 ? -20 : i === 8 ? -15 : -120) });
  await B.run(500);
  ok(bars(B).length > 0 && bars(B).every(b => b.x >= at(250) - 1), 'something under 250 Hz is drawn of what comes in: ' + JSON.stringify(bars(B).map(b => b.x)));
  eq(B.el('audPlot').drawn.filter(d => d.text && /^\d/.test(d.text)).map(d => d.text), ['300', '1k', '2k', '3k', '4k', '5k', '6k', '7k'], 'the marks');
  B.H.out = side(OUT, { bands: Array.from({ length: 64 }, (_, i) => i < 2 ? -20 : i === 20 ? -9 : -120) });
  await B.run(500);
  eq([B.el('audSide').textContent, topBand(B), bars(B).filter(b => b.x < at(250) - 1).length], ['Output', OUT.band, 2], 'of what goes to the transmitter all is there');
});

T('too loud is said', async () => {
  const B = await open();
  await B.run(300);
  ok(B.el('audClip').hidden, 'clipping before anything did');
  B.H.in = side({ band: 8, db: -3 }, { carrier: true, clipped: 12 });
  await B.run(200);
  ok(!B.el('audClip').hidden, 'clipping is not said');
  B.H.in = side(IN, { carrier: true });
  await B.run(3000);
  ok(B.el('audClip').hidden, 'still clipping');
});

/* when the warning is there, looked at every 20 ms for so long: [first, last] ms from now, null when it never was */
const clipSeen = async (B, ms) => { const from = B.now; let got = null; for (let i = 0; i < ms / 20; i++) { if (!B.el('audClip').hidden) got = [got ? got[0] : B.now - from, B.now - from]; await B.run(20); } return got; };
T('Output: the warning is what the hotspot program counted there, not how high the peak is; one sample is enough, for two seconds', async () => {
  const B = await open();
  B.H.out = side(OUT, { peak_db: 0, rms_db: -3, clipped: 0 });
  await B.run(300);
  eq([B.el('audSide').textContent, await clipSeen(B, 3000)], ['Output', null], 'as loud as it can be and whole, and it warns');
  ok(!/clipping/.test(B.el('audBar').getAttribute('aria-valuetext')), 'said aloud: ' + B.el('audBar').getAttribute('aria-valuetext'));
  const once = async () => { B.H.out = side(OUT, { clipped: 1 }); await B.run(50 - B.now % 50); B.H.out = side(OUT); };      /* in one reading */
  await once();
  ok(/, clipping$/.test(B.el('audBar').getAttribute('aria-valuetext')) && B.el('audBar').names.has('hot'), 'it is not said aloud, or the bar is as before');
  let seen = await clipSeen(B, 3000);
  ok(seen && seen[0] <= 20 && seen[1] >= 1900 && seen[1] <= 2050, 'one sample in one reading is shown for (ms): ' + seen);
  await once(); await B.run(1500); await once();
  seen = await clipSeen(B, 3000);
  ok(seen && seen[0] <= 20 && seen[1] >= 1900 && seen[1] <= 2050, 'two seconds from the last one (ms): ' + seen);
  ok(B.el('audClip').hidden && !B.el('audBar').names.has('hot'), 'it stays');
});

T('the warning is of the side that is shown: it goes when the side turns, with the tab, and when no readings come', async () => {
  const start = async () => { const B = await open(); B.H.out = side(OUT, { clipped: 3 }); await B.run(300); ok(!B.el('audClip').hidden, 'no warning to begin with'); return B; };
  let B = await start();
  B.H.out = { state: 'idle' }; await B.run(60);
  eq([B.el('audSide').textContent, B.el('audClip').hidden, await clipSeen(B, 2500)], ['Input', true, null], 'what was transmitted warns of what comes in');
  B.H.in = side(IN, { carrier: true, clipped: 1 }); await B.run(100);
  ok(!B.el('audClip').hidden, 'what comes in is too loud, and it is not said');
  B.H.out = side(OUT); await B.run(60);
  eq([B.el('audSide').textContent, B.el('audClip').hidden, await clipSeen(B, 2500)], ['Output', true, null], 'what comes in is too loud, and it warns of what is transmitted');
  B = await start();
  B.tab('radio'); B.H.out = { state: 'idle' }; await B.run(200); B.tab('control'); await B.run(100);
  eq([B.el('audSide').textContent, await clipSeen(B, 2500)], ['Input', null], 'it is still there after another tab');
  B = await start(); B.H.quiet = true; await B.run(1400);
  ok(B.el('audClip').hidden, 'no readings, and it warns');
  B = await start(); B.ws().close(); await B.run(40);
  ok(B.el('audClip').hidden, 'no connection, and it warns');
});

T('what is meant by it is said where it is shown, for Output', async () => {
  const B = await open();
  ok(!/clipping/.test(B.el('audTap').textContent), 'Input: ' + B.el('audTap').textContent);
  B.H.out = side(OUT); await B.run(300);
  const t = B.el('audTap').textContent;
  ok(/before the output level/.test(t) && /clipping/.test(t) && /end of the scale/.test(t) && /codec/.test(t) && /deviation/.test(t), 'Output: ' + t);
});

T('the side is the one of now, as the hotspot program says: nothing of the one is in the picture of the other', async () => {
  const B = await open();
  await B.run(1000);
  ok(bars(B).length > 0, 'nothing to see');
  const now = () => [B.el('audSide').textContent, topBand(B), B.el('audRead').textContent];
  for (let k = 0; k < 3; k++) {
    eq(now(), ['Input', IN.band, '−15 dBFS'], 'what comes in');
    const mixed = [];
    const none = async (ms, band, text) => {                /* looked at as a person can: after a picture is drawn, not in between */
      for (let i = 0; i < ms / 20; i++) {
        await B.run(20 - B.now % 20);
        const t = now();
        if (B.now % 50 && t[0] === text && bars(B).some(b => Math.abs(Math.floor((b.x + b.w / 2) / 10) - band) < 1)) mixed.push(t);
      }
    };
    B.H.out = side(OUT);
    await none(300, IN.band, 'Output');
    eq([now(), B.el('audNow').textContent.includes('transmitting')], [['Output', OUT.band, '−9 dBFS'], true], 'what is transmitted, within 300 ms');
    B.H.out = { state: 'idle' };
    await B.run(55);
    ok(now()[0] === 'Input' && !/transmitting/.test(B.el('audNow').textContent), 'still Output 55 ms after the end: ' + now());
    await none(300, OUT.band, 'Input');
    eq(mixed, [], 'one in the picture of the other');
  }
  eq([B.contexts.length, B.posts().length, B.sent('listen').length], [0, 0, 0], 'that opened something while muted');
  eq(B.el('audState').textContent, 'muted', 'the player');
  ok(/receiver/i.test(B.el('audTap').textContent), 'what it is: ' + B.el('audTap').textContent);
});

T('only what is fed to the transmitter makes it Output: no event of a network, no state, no frequency', async () => {
  const B = await open();
  await B.run(500);
  B.ws().say({ type: 'talker', ts: 1, slot: 1, network: 'svxlink', target: 8, callsign: 'N0AAA', name: '', active: true });
  B.ws().say({ type: 'tx', ts: 1, state: 'tx', cos_open: false, rx_link: 0 });
  await B.run(500);
  eq([B.el('audSide').textContent, topBand(B)], ['Input', IN.band], 'somebody talks there, and nothing is fed to the transmitter here');
  B.H.out = side(OUT); await B.run(200);
  eq(B.el('audSide').textContent, 'Output', 'it is fed');
});

T('a transmission of which the end is never told: back to Input all the same', async () => {
  const start = async () => { const B = await open(); B.H.out = side(OUT); await B.run(500); eq(B.el('audSide').textContent, 'Output', 'it transmits'); return B; };
  const none = (B, why) => eq([B.el('audSide').textContent, bars(B).length, B.el('audRead').textContent, /no data/i.test(said(B))], ['Input', 0, '—', true], why);
  let B = await start(); B.H.quiet = true; await B.run(1400); none(B, 'no readings any more');
  B = await start(); B.H.slow = 3000; await B.run(1400); none(B, 'three seconds late');
  B = await start(); B.ws().close(); await B.run(40); none(B, 'no connection');
  B = await start(); B.tab('radio'); await B.run(500); B.H.out = { state: 'idle' }; B.tab('control'); eq(B.el('audSide').textContent, 'Input', 'back on Control'); await B.run(20); ok(topBand(B) !== OUT.band, 'what was transmitted then is still in the picture'); await B.run(300); eq(topBand(B), IN.band, 'a moment later');
});

T('what is late or does not come is not shown as if it were now', async () => {
  const B = await open();
  await B.run(1000);
  B.H.quiet = true;
  await B.run(1400);
  eq([bars(B).length, B.el('audRead').textContent], [0, '—'], 'the last reading stays although no other came');
  ok(/no data/i.test(said(B)), 'does not say so: ' + said(B));
  ok(/no data/i.test(B.el('audBar').getAttribute('aria-valuetext')), 'a screen reader is told something else');
  B.H.quiet = false;
  await B.run(2600);
  ok(bars(B).length > 0, 'it does not come back');
  B.H.slow = 3000;                                    /* three seconds on the way */
  await B.run(1500);
  eq([bars(B).length, B.el('audRead').textContent], [0, '—'], 'three seconds late, and shown');
  B.H.slow = 0;
  B.H.in = { state: 'none' }; B.H.out = { state: 'none' };
  await B.run(600);
  ok(/no samples/i.test(said(B)), 'the sound card stands still, and it says: ' + said(B));
  eq(bars(B).length, 0, 'bars without samples');
});

T('nonsense changes nothing', async () => {
  const B = await open();
  await B.run(500);
  const t = B.sent('meter')[0].t;
  for (const m of [{ type: 'meter' }, { type: 'meter', t, dt: 1, in: 5, out: 'x' }, { type: 'meter', t, dt: 1, rate: 0, in: { state: 'ok' }, out: {} }, { type: 'meter', t, dt: 'x', rate: 16000, in: side(IN), out: null },
    { type: 'meter', t, dt: 1, rate: 16000, in: side(IN, { bands: ['<b>', null, {}] }), out: null }, { type: 'meter', t, dt: 1, rate: 16000, in: side(IN, { peak_db: '<img>', rms_db: null }), out: null }]) B.ws().say(m);
  for (const n of [0, 4, 8, 9]) B.ws().say(new ArrayBuffer(n));
  B.ws().say(B.H.block(1, 'in', 1));
  await B.run(300);
  ok(!/[<>]|NaN|undefined|null/.test(B.el('audRead').textContent + B.el('audNow').textContent + said(B)), 'nonsense is shown: ' + B.el('audRead').textContent);
  eq([B.played.length, B.contexts.length], [0, 0], 'sound that nobody asked for');
});

T('listening: only a real click, with leave of the unit, and what comes in is played without a hole', async () => {
  const B = await open();
  await B.run(300);
  B.click('btnListen', false);
  await B.run(300);
  eq([B.contexts.length, B.posts().length, B.sent('listen').length], [0, 0, 0], 'a click of a script opened something');
  B.click('btnListen');
  eq([B.contexts.length, B.contexts[0] && B.contexts[0].inClick], [1, true], 'the sound output is made in the click');
  ok(B.el('audState').textContent !== 'muted' && B.el('btnListen').textContent === 'Mute', 'the player says ' + B.el('audState').textContent);
  await B.run(100);
  const p = B.posts();
  eq(p.map(q => [q.url, q.op, q.data, q.token, q.credentials]), [['/dashboard/radio', 'listen', '{}', 'the-token', 'same-origin']], 'the question for leave');
  eq(B.sent('listen').map(m => [m.on, m.src, m.ticket]), [[true, 'auto', '1'.padStart(32, '0')]], 'what the hotspot program is asked');
  await B.run(2000);
  ok(/listening/i.test(B.el('audState').textContent), 'the player says ' + B.el('audState').textContent);
  ok(B.played.length >= 45 && B.played.every(s => srcOf(s) === 'in' && s.buffer.sampleRate === RATE && s.to && s.to.end), `${B.played.length} blocks, or something else`);
  for (let i = 1; i < B.played.length; i++) ok(Math.abs(B.played[i].at - B.played[i - 1].at - 0.04) < 1e-6, `a hole or an overlap after block ${i}`);
  const lead = B.played.map(s => s.at - (s.made - s.ctx.born) / 1000);
  ok(Math.min(...lead) > 0.02 && Math.max(...lead) < 0.45, `${Math.min(...lead).toFixed(3)} to ${Math.max(...lead).toFixed(3)} s between coming and being heard`);
  ok(B.H.listen && B.H.listen.sent - B.H.listen.heard <= 10, 'the page does not say what it has');
  ok(bars(B).length > 0, 'the meter stopped');
  eq(B.contexts.length, 1, 'sound outputs');
  B.click('btnListen');
  eq(B.sounding().length, 0, 'still heard after Mute');
  eq([B.el('audState').textContent, B.el('btnListen').textContent, B.contexts[0].state], ['muted', 'Listen', 'closed'], 'after Mute');
  await B.run(20);
  ok(last(B.sent('listen')).on === false && !B.H.listen, 'the hotspot program is not told');
  const n = B.played.length;
  B.ws().say(B.H.block(B.H.stream, 'in', 999));
  await B.run(1000);
  eq(B.played.length, n, 'something more is played');
  eq(B.posts().length, 1, 'requests');
});

T('a connection that stutters leaves no queue behind', async () => {
  const B = await open();
  B.click('btnListen'); await B.run(600);
  const l = B.H.listen, n = B.played.length;
  B.H.quiet = true; await B.run(900);
  for (let i = 0; i < 100; i++) B.ws().say(B.H.block(l.stream, 'in', l.sent + 1 + i));       /* four seconds of it at once */
  const c = B.contexts[0], end = Math.max(...B.sounding().map(s => s.at + 0.04)) - c.currentTime;
  ok(end > 0.1 && end < 0.6, `${end.toFixed(2)} s are waiting to be heard`);
  ok(B.played.length - n < 16, `${B.played.length - n} blocks were kept`);
  l.sent += 100; B.H.quiet = false;
  await B.run(1500);
  const now = B.sounding();
  ok(now.length && Math.max(...now.map(s => s.at + 0.04)) - c.currentTime < 0.5, 'it does not catch up with now');
  ok(/listening/i.test(B.el('audState').textContent), 'the player says ' + B.el('audState').textContent);
});

T('the side turns while listening: it is heard one after the other, on one click and one leave', async () => {
  const B = await open();
  B.click('btnListen'); await B.run(1000);
  const part = async (ms) => { const n = B.played.length; await B.run(ms); return B.played.slice(n).map(srcOf); };
  ok(B.played.length > 10 && B.played.every(s => srcOf(s) === 'in'), 'what comes in is not heard');
  B.H.out = side(OUT);
  let p = await part(1000);
  ok(p.length > 20 && p.slice(1).every(s => s === 'out'), 'not only what goes out: ' + p.join(' '));
  B.H.out = { state: 'idle' };
  p = await part(1000);
  ok(p.length > 20 && p.slice(1).every(s => s === 'in'), 'not only what comes in again: ' + p.join(' '));
  for (let i = 1; i < B.played.length; i++) ok(Math.abs(B.played[i].at - B.played[i - 1].at - 0.04) < 1e-6, `both at once, or a hole, after block ${i}`);
  eq([B.sent('listen').length, B.posts().length, B.contexts.length, B.el('audState').textContent], [1, 1, 1, 'listening'], 'asked once, for all of it');
  B.click('btnListen'); B.H.out = side(OUT); await B.run(500);
  eq([B.sounding().length, B.el('audState').textContent, B.el('audSide').textContent], [0, 'muted', 'Output'], 'muted: the next transmission is seen and not heard');
});

T('quick fingers: what was asked for and is not wanted any more does not start', async () => {
  const B = await open({ reply: { listen: (q, b) => [200, { ok: true, id: String(++b.ticket).padStart(32, '0') }, 400] } });
  B.click('btnListen'); await B.run(100); B.click('btnListen'); await B.run(1500);
  eq([B.sent('listen').filter(m => m.on).length, B.played.length, B.el('audState').textContent], [0, 0, 'muted'], 'started after Mute');
  for (let i = 0; i < 5; i++) { B.click('btnListen'); await B.run(30); }                    /* on, off, on, off, on */
  await B.run(1500);
  eq(B.sent('listen').filter(m => m.on).map(m => m.src), ['auto'], 'what was asked of the hotspot program');
  ok(B.sounding().length > 0, 'the last click was Listen, and nothing is heard');
  eq(B.contexts.filter(c => c.state === 'running').length, 1, 'sound outputs left open');
});

T('it is over with the page, the tab, the connection, the session, and when the unit says so', async () => {
  const start = async (o) => { const B = await open(o); B.click('btnListen'); await B.run(600); ok(B.sounding().length > 0, 'nothing is heard'); return B; };
  const over = (B, why) => { eq([B.sounding().length, B.el('audState').textContent, B.contexts.filter(c => c.state === 'running').length], [0, 'muted', 0], why); };
  let B = await start();
  B.tab('radio'); over(B, 'another tab'); await B.run(3000);
  const n = B.sent('meter').length; await B.run(5000); eq(B.sent('meter').length, n, 'the meter is asked for although Control is not open');
  B.tab('control'); await B.run(400);
  over(B, 'back on Control'); ok(B.sent('meter').length > n && bars(B).length > 0, 'the meter does not come back'); eq(B.posts().filter(q => q.op === 'listen').length, 1, 'listens again by itself');
  B = await start(); B.leave(); over(B, 'the page is left');
  B = await start(); B.ws().close(); await B.run(5); over(B, 'the connection is gone'); await B.run(30);
  ok(/no data/i.test(said(B)) && bars(B).length === 0, 'the meter goes on without a connection');
  await B.run(3000); B.ws().say(HELLO); B.ws().say(STATE()); await B.run(1500);
  ok(B.sockets.length === 2 && bars(B).length > 0, 'the meter does not come back'); over(B, 'connected again');
  eq([B.sent('listen').filter(m => m.on).length, B.posts().length], [1, 1], 'listens again by itself');
  B = await start(); B.ws().say({ type: 'listen', on: false, stream: B.H.stream, why: 'the page did not say any more that it plays this' }); over(B, 'the hotspot program ended it');
  ok(/did not say/.test(B.el('audSaid').textContent), 'why is not said: ' + B.el('audSaid').textContent);
  B = await start(); B.box.linksUnsaved = () => true; B.box.linksGone(); over(B, 'signed out, with something on the Links tab that is not saved');
  eq([B.reloads, B.el('linksOut').hidden, B.ws().readyState], [0, false, 1], 'this was about a page that stays, and a connection that is still there');
  B = await start(); B.ws().say({ type: 'listen', on: false, stream: 77, why: 'another one' }); await B.run(50); ok(B.sounding().length > 0, 'the end of another stream ended this one');
});

T('refused: it says why, and stays muted', async () => {
  let B = await open({ reply: { listen: [400, { ok: false, error: 'There is nothing to listen to' }] } });
  B.click('btnListen'); await B.run(300);
  eq([B.el('audState').textContent, B.contexts[0].state, B.sent('listen').filter(m => m.on).length], ['muted', 'closed', 0], 'refused by the unit');
  ok(/nothing to listen to/.test(B.el('audSaid').textContent), B.el('audSaid').textContent);
  B = await open(); B.H.refuse = 'too many listen already'; B.click('btnListen'); await B.run(300);
  eq([B.el('audState').textContent, B.contexts[0].state], ['muted', 'closed'], 'refused by the hotspot program');
  ok(/too many/.test(B.el('audSaid').textContent), B.el('audSaid').textContent);
  B.H.refuse = ''; B.click('btnListen'); await B.run(600);
  ok(B.sounding().length > 0 && !B.el('audSaid').textContent, 'it does not work afterwards, or goes on complaining');
  B = await open({ reply: { listen: [403, ''] } }); B.click('btnListen'); await B.run(300);
  eq([B.el('audState').textContent, B.contexts[0].state, B.reloads], ['muted', 'closed', 1], 'signed out meanwhile');
  B = await open({ reply: { listen: [0, ''] } }); B.click('btnListen'); await B.run(300);
  eq([B.el('audState').textContent, B.contexts[0].state], ['muted', 'closed'], 'no answer');
  B = await open({ sound: false }); B.click('btnListen'); await B.run(300);
  eq([B.el('audState').textContent, B.posts().length], ['muted', 0], 'a browser without sound');
  ok(B.el('audSaid').textContent.length > 10, 'it does not say so');
});

T('a click before the page has read anything of the unit', async () => {
  const RADIO = { ok: true, token: 'the-token', radio: {}, audio: {}, test: {}, cal: {} };
  let B = await open({ reply: { '/dashboard/links': [200, { ok: true, token: 'the-token', config: {}, apply: null }, 3000], '/dashboard/radio': [200, RADIO] } });
  B.click('btnListen'); await B.run(600);
  eq(B.posts().map(q => [q.op, q.token]), [['listen', 'the-token']], 'leave is asked with the token of the session');
  ok(B.sounding().length > 0 && B.reloads === 0, 'nothing is heard, or it looks signed out: ' + B.el('audSaid').textContent);
  B = await open({ reply: { '/dashboard/links': [0, ''], '/dashboard/radio': [0, ''] } });
  B.click('btnListen'); await B.run(600);
  eq([B.posts().length, B.reloads, B.el('audState').textContent], [0, 0, 'muted'], 'the unit does not answer');
  ok(/did not answer/.test(B.el('audSaid').textContent), 'it says: ' + B.el('audSaid').textContent);
});

T('a browser that starts sound only when it is told to in the click', async () => {
  const B = await open({ asleep: true });
  B.click('btnListen'); await B.run(600);
  eq(B.contexts.map(c => c.state), ['running'], 'the sound output');
  ok(B.sounding().length > 0, 'nothing is heard');
});

T('not in view: the meter rests, what is listened to goes on', async () => {
  const B = await open();
  B.click('btnListen'); await B.run(600);
  B.see(true);
  await B.run(2500);
  const n = B.sent('meter').length;
  await B.run(6000);
  eq(B.sent('meter').length, n, 'the meter is asked for although nobody sees it');
  ok(B.sounding().length > 0, 'it went silent');
  B.see(false); await B.run(300);
  ok(B.sent('meter').length > n && bars(B).length > 0, 'the meter does not come back');
});

T('a hotspot program from before this says so', async () => {
  const B = await open({ old: true });
  await B.run(1500);
  ok(/not available/i.test(said(B)), 'it says: ' + said(B));
  eq([bars(B).length, B.el('audRead').textContent], [0, '—'], 'a reading of nothing');
});

/* the unit's own read model of the meter (dash.Feed): a reading every 250 ms, of all that the hotspot program said meanwhile, and when the next one is due */
const coarse = (s, more) => Object.assign({ state: 'ok', peak: s.db + 3, rms: s.db, clip: false, bands: Array.from({ length: 32 }, (_, i) => i === s.band >> 1 ? s.db : -120) }, more);
function unit(o = {}) {
  const U = { in: coarse(IN, { carrier: true }), out: { state: 'idle' }, old: 0, away: false, no: 0, at: -1 };
  U.answer = (q, B) => {
    const n = Math.floor(B.now / 250);
    if (n !== U.at) { U.at = n; U.no++; U.kept = { in: U.in, out: U.out }; }
    const age = B.now % 250 + U.old;
    return U.away ? [503, ''] : [200, Object.assign({ v: 1, seq: U.no, age, next: age < 250 ? 270 - age : 350, rate: 16000 }, U.kept), o.way || 20];
  };
  return U;
}
T('a guest: to look at only, from the unit and not over a WebSocket', async () => {
  const U = unit(), B = await open({ session: 401, reply: { '/dashboard/meter': (q, b) => U.answer(q, b) } });
  await B.run(1500);
  const polls = () => B.asked.filter(q => q.url === '/dashboard/meter');
  eq(B.sockets.length, 0, 'WebSockets');
  ok(polls().length >= 5 && polls().length <= 8 && polls().every(q => q.method === 'GET' && q.credentials === 'omit'), `${polls().length} questions in 1.5 s`);
  eq([B.el('audSide').textContent, B.el('audRead').textContent, topBand(B) >> 1], ['Input', '−15 dBFS', 4], 'what it shows');
  ok(/receiving/i.test(B.el('audNow').textContent), B.el('audNow').textContent);
  ok(B.el('btnListen').gone, 'a guest has the button');
  ok(!B.el('audSign').hidden, 'a guest is not told how to listen');
  eq(B.el('audState').textContent, 'muted', 'the player');
  eq([B.contexts.length, B.posts().length], [0, 0], 'a guest opened something');
  U.out = coarse(OUT, { clip: true });
  await B.run(600);
  eq([B.el('audSide').textContent, topBand(B) >> 1, B.el('audRead').textContent, B.el('audClip').hidden], ['Output', 10, '−9 dBFS', false], 'what is transmitted');
  ok(bars(B).every(b => Math.floor((b.x + b.w / 2) / 20) === 10), 'something of what comes in is in the picture');
  U.out = { state: 'idle' };
  await B.run(600);
  eq([B.el('audSide').textContent, topBand(B) >> 1], ['Input', 4], 'and what comes in again');
  U.old = 3000; await B.run(1800);
  ok(/no data/i.test(said(B)) && bars(B).length === 0, 'three seconds old, and shown');
  U.old = 0; await B.run(900); ok(bars(B).length > 0, 'it does not come back');
  U.in = null; U.out = null; await B.run(1900);
  ok(/no data/i.test(said(B)) && bars(B).length === 0, 'the unit knows of none, and it shows ' + said(B));
  U.away = true; const was = polls().length; await B.run(6000);
  ok(polls().length - was <= 6, `${polls().length - was} questions in six seconds to a unit that does not answer`);
  U.away = false; B.see(true); await B.run(1000); const n = polls().length; await B.run(4000);
  eq(polls().length, n, 'asks although nobody sees it');
  B.see(false); await B.run(500); ok(polls().length > n, 'does not go on');
  eq([B.sockets.length, B.contexts.length, B.posts().length], [0, 0, 0], 'a guest opened something');
});

T('a guest: the same warning, of the same side, for as long', async () => {
  const U = unit(), B = await open({ session: 401, reply: { '/dashboard/meter': (q, b) => U.answer(q, b) } });
  U.out = coarse(OUT, { peak: 0, rms: -3 }); await B.run(1000);
  eq([B.el('audSide').textContent, await clipSeen(B, 3000)], ['Output', null], 'as loud as it can be and whole, and it warns');
  const once = async () => { U.out = coarse(OUT, { clip: true }); await B.run(250 - B.now % 250 + 120); U.out = coarse(OUT); };      /* in one reading: it is made when the page asks, just after it is due */
  await once();
  const seen = await clipSeen(B, 3000);
  ok(seen && seen[0] <= 20 && seen[1] >= 1800 && seen[1] <= 2050, 'one reading with it is shown for (ms): ' + seen);
  await once(); ok(!B.el('audClip').hidden, 'not again');
  U.out = { state: 'idle' }; await B.run(400);
  eq([B.el('audSide').textContent, B.el('audClip').hidden, await clipSeen(B, 2500)], ['Input', true, null], 'what was transmitted warns of what comes in');
});

T('a guest: one question for every reading, just after it is made; and no hurry when there is none', async () => {
  for (const way of [20, 80, 200]) {
    const U = unit({ way }), B = await open({ session: 401, reply: { '/dashboard/meter': (q, b) => U.answer(q, b) } });
    await B.run(2000);
    const n = B.asked.length, at = U.no; await B.run(10000);
    const asked = B.asked.slice(n).filter(q => q.url === '/dashboard/meter'), made = U.no - at;
    ok(asked.length <= 42 && asked.length >= (way < 100 ? 38 : 30), `${asked.length} questions and ${made} readings in ten seconds, ${way} ms each way and back`);
    if (way === 20) ok(asked.every(q => q.at % 250 <= 60), 'not just after a reading is made: ' + asked.map(q => q.at % 250).join(' '));
  }
  const U = unit(), B = await open({ session: 401, reply: { '/dashboard/meter': () => [200, { v: 1, seq: 0, in: null, out: null, next: 1 }] } });
  await B.run(1000); const n = B.asked.length; await B.run(5000);
  ok(B.asked.length - n <= 110, `${B.asked.length - n} questions in five seconds, because the unit said 1 ms`);
});

T('a guest: a short sound is seen within half a second, and is over as soon', async () => {
  for (let k = 0; k < 5; k++) {
    const U = unit(), B = await open({ session: 401, reply: { '/dashboard/meter': (q, b) => U.answer(q, b) } });
    U.in = coarse({ band: 8, db: -70 }, { carrier: true }); await B.run(3000 + 50 * k);
    const from = B.now; let up = 0, down = 0;
    U.in = coarse(IN, { carrier: true });
    for (let i = 0; i < 80; i++) { await B.run(10); if (!up && barDb(B) > -21) up = B.now - from; }
    U.in = coarse({ band: 8, db: -70 }, { carrier: true }); const end = B.now;
    for (let i = 0; i < 100; i++) { await B.run(10); if (barDb(B) > -51) down = B.now - end; }
    ok(up && up <= 400 && down <= 500, `${up} ms up, ${down} ms down, begun ${from % 250} ms after a reading`);
  }
});

T('served by the hotspot program itself: its own login, and no ticket', async () => {
  const B = await open({ at: '/' });
  await B.run(500);
  ok(bars(B).length > 0 && B.asked.length === 0, 'the meter');
  B.click('btnListen'); await B.run(200);
  eq([B.contexts.length, B.sent('listen').length, B.el('login').hidden], [0, 0, false], 'without a login it asks for that');
  B.el('luser').value = 'owner'; B.el('lpass').value = 'made-up-word';
  B.el('loginForm').onsubmit({ preventDefault() {} }); await B.run(10);
  const a = last(B.ws().sent.filter(m => m.type === 'auth')); B.ws().say({ id: a.id, ok: true, authed: true });
  await B.run(100);
  eq(B.sent('listen').length, 0, 'logging in is no click on Listen');
  B.click('btnListen'); await B.run(600);
  eq(B.sent('listen').map(m => [m.on, m.src]), [[true, 'auto']], 'what the hotspot program was asked');
  ok(B.sounding().length > 0 && B.posts().length === 0 && !B.asked.some(q => /dashboard/.test(q.url)), 'not heard, or the setup pages were asked');
  B.ws().close(); await B.run(50);
  eq([B.sounding().length, B.el('audState').textContent], [0, 'muted'], 'the connection is gone');
});

module.exports = { open, side, IN, OUT, HELLO, STATE };      /* status_test.js and tone_test.js use the stand-in for a browser too */
if (require.main === module) (async () => {
  for (const [name, f] of tests) {
    what = name;
    try { await f(); } catch (e) { failed++; checks++; console.log(`FAIL [${name}] ${e && e.stack ? e.stack.split('\n').slice(0, 3).join(' | ') : e}`); }
  }
  console.log(`audio: ${checks} checks, ${failed} failed — ${failed ? 'FAIL' : 'ok'}`);
  process.exit(failed ? 1 : 0);
})();
