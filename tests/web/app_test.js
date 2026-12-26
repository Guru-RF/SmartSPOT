#!/usr/bin/env node
/* app_test.js — /app/, a phone or a computer in the place of a handheld (web/app/), as a whole: that nobody hears, talks or
   changes anything before the sign-in, each message it sends and when, what the talkgroup does, that it never sends a channel,
   a frequency or a bandwidth, what becomes of it when the connection goes, and what is kept for the home screen.

     node tests/web/app_test.js

   All of its scripts run as they are, on the elements of its own index.html, with a stand-in for what a browser gives them and
   for the unit: once as the setup pages of the card image give the page out (a session, a WebSocket that is passed on, the
   radio's own address), and once as the hotspot program does by itself. No browser, no network, no sound; the clock only moves
   when the test says so. What the unit says to these messages is asked in tests/radio/test_remote.c and image/tests/test_apppage.py. */
'use strict';
const path = require('path'), fs = require('fs');
const { WEB, APP, TOC, T, ok, eq, main, settle, Clock, sounds, load, read } = require('./app_rig.js');
const html = read(APP, 'index.html'), IDS = [...html.matchAll(/\sid="([^"]+)"/g)].map((m) => m[1]), SCRIPTS = [...html.matchAll(/<script src="([^"]+)"/g)].map((m) => m[1]);
const last = (a) => a[a.length - 1];
const PART = Object.fromEntries(IDS.map((id) => [id, ['signin', 'work', 'foot'].filter((p) => html.indexOf(` id="${p}"`) <= html.indexOf(` id="${id}"`)).pop()]));      /* what it is a part of, and hidden with */
const CODE = 'made-up-code-1', LOGIN = ['owner', 'made-up-pass-2'];

/* ---- a browser, as far as the page needs one ---- */
class El {
  constructor(tag = '') {
    Object.assign(this, { tag, hidden: false, disabled: false, value: '', dataset: {}, style: {}, kids: [], attrs: {}, names: new Set(), own: '' });
    this.classList = { toggle: (c, on) => { if (on) this.names.add(c); else this.names.delete(c); } };
  }
  get textContent() { return this.own + this.kids.map((k) => typeof k === 'string' ? k : k.textContent).join(''); } set textContent(t) { this.own = String(t); this.kids = []; }
  set className(v) { this.names = new Set(v.split(' ').filter(Boolean)); } get className() { return [...this.names].join(' '); }
  setAttribute(k, v) { this.attrs[k] = v; } append(...e) { this.kids.push(...e); } appendChild(e) { this.kids.push(e); } replaceChildren(...e) { this.own = ''; this.kids = e; }
  setPointerCapture(id) { this.held = id; } closest() { return null; }
}
const STATE = () => ({
  type: 'state', node: { callsign: 'ON0TST-HS' }, radio: { freq_hz: 434925000, freq_tx_hz: 434925000, bandwidth: 'narrow' }, talker: null,
  engine: { state: 'idle', selected: { slot: 1, network: 'svxlink', target: 9990 } },
  links: [{ slot: 1, link: 'reflector', network: 'svxlink', label: 'Synthetic', connected: true, default_tg: 9990, active_tg: 9990, monitor: [9990, 9991] },
          { slot: 2, link: 'dstar', network: 'dstar', label: '', connected: true, default_tg: 2, monitor: [], modules: [{ letter: 'A', code: 1 }, { letter: 'B', code: 2 }] },
          { slot: 3, link: 'echolink', network: 'echolink', label: '', connected: false, default_tg: 0, monitor: [] }],
});

/* The page, on a unit that gives it out one of the two ways. */
function browser({ from = 'card', signedIn = false, secure = true, opus = true, local = {} } = {}) {
  const clock = new Clock(1000), sound = sounds(clock);
  const B = { clock, W: sound.W, els: {}, sockets: [], asked: [], win: {}, doc: {}, hidden: false, kept: {}, workers: [], session: signedIn ? 'token-1' : '', tickets: 0, say: {},
              radio: { rx_hz: 434925000, tx_hz: 434925000, wide: false, tx_tone: '88.5' }, state: STATE(), granted: true, down: false };
  B.W.secure = secure;
  IDS.forEach((id) => { B.els[id] = new El(); });
  html.replace(/<[a-z]+[^>]*\sid="([^"]+)"[^>]*\shidden[^>]*>/g, (_, id) => { B.els[id].hidden = true; });
  const el = (id) => { if (!B.els[id]) throw new Error(`the page has no element ${id}`); return B.els[id]; };
  B.el = el; B.text = (id) => el(id).textContent;
  const origin = from === 'card' ? (secure ? 'https://unit.example' : 'http://smartspot.local') : 'http://127.0.0.1:9999';

  /* the unit over HTTP */
  const answer = (status, body) => ({ status, ok: status >= 200 && status < 300, json: () => body === undefined ? Promise.reject(new Error('no JSON')) : Promise.resolve(body) });
  const fetch = async (url, o = {}) => {
    const method = o.method || 'GET', f = o.body ? Object.fromEntries(new URLSearchParams(o.body)) : {}, was = { method, url, ...f };
    B.asked.push(was);
    if (B.away) throw new TypeError('no network');
    if (B.slow) await new Promise((r) => clock.api().setTimeout(r, B.slow));
    if (from !== 'card') return answer(404);
    if (url === '/dashboard/session') return answer(B.session ? 204 : 401);
    if (url === '/app/signin' && method === 'POST') { if (f.code !== CODE) return answer(403, { ok: false, error: 'That is not the setup code of this unit.' }); B.session = `token-${++B.tickets}`; return answer(200, { ok: true, token: B.session }); }
    if (!B.session) return url === '/dashboard/radio' && method === 'GET' ? answer(401) : answer(403);
    if (url === '/dashboard/buttons' && method === 'GET') return answer(200, { ok: true, buttons: B.buttons || [], links: [] });
    if (url === '/dashboard/radio' && method === 'GET') return B.unread ? answer(503, { ok: false, error: B.unread }) : answer(200, { ok: true, token: B.session, radio: { ...B.radio } });
    if (f.token !== B.session) return answer(403);
    if (url === '/logout') { B.session = ''; B.sockets.forEach((s) => s.close()); return answer(0); }
    if (url === '/dashboard/radio') {
      if (B.say[f.op]) return answer(400, { ok: false, error: B.say[f.op] });
      if (f.op === 'remote' || f.op === 'listen') { B.ticket = `${f.op}-${++B.tickets}`; return answer(200, { ok: true, id: B.ticket }); }
      if (f.op === 'channel') { const c = JSON.parse(f.data); Object.assign(B.radio, { rx_hz: Math.round(c.rx * 1e6), tx_hz: Math.round(c.tx * 1e6), wide: c.wide }); return answer(200, { ok: true, changed: true, read_back: true, output_followed: true }); }
    }
    return answer(400, { ok: false, error: 'Bad request' });
  };

  /* ... and its WebSocket: what docs/API.md says, and nothing for who has shown neither a login nor a number */
  class Socket {
    constructor(url) { Object.assign(this, { url, readyState: 0, bufferedAmount: 0, sent: [], frames: [], login: false, session: 0 }); B.sockets.push(this); clock.api().setTimeout(() => this.open(), 5); }
    open() { if (this.readyState || B.away) { if (!this.readyState) this.close(); return; } this.readyState = 1; this.onopen({}); this.say({ type: 'hello', node: B.state.node }); this.say(B.state); }
    say(m) { if (this.readyState === 1) this.onmessage({ data: m instanceof Uint8Array ? m.buffer.slice(m.byteOffset, m.byteOffset + m.length) : JSON.stringify(m) }); }
    close() { if (this.readyState === 3) return; this.readyState = 3; clock.api().setTimeout(() => this.onclose({}), 1); }
    send(d) {
      if (this.readyState !== 1) throw new Error('not open');
      if (typeof d !== 'string') { this.frames.push(Buffer.from(d)); return; }
      const m = JSON.parse(d); this.sent.push(m);
      if (!m.id) return;
      const yes = (result = {}) => this.say({ id: m.id, ok: true, result }), no = (error) => this.say({ id: m.id, ok: false, error });
      if (B.mute) return;
      if (m.type === 'auth') { this.login = m.user === LOGIN[0] && m.pass === LOGIN[1]; this.say(this.login ? { id: m.id, ok: true } : { id: m.id, ok: false, error: 'bad credentials' }); return; }
      if (m.cmd === 'remote' || m.cmd === 'listen') {
        if (!this.login && !(m.ticket && m.ticket === B.ticket && m.ticket.startsWith(m.cmd))) { no('not allowed: sign in'); return; }
        B.ticket = '';
        if (m.cmd === 'listen') { yes({ stream: 5, rate: 16000 }); return; }
        this.session = ++B.tickets; yes({ session: this.session, codec: 'opus', rate: 16000, channels: 1, frame_ms: 20, max_bytes: 512, ahead: 100 }); this.owner(false, 'none');
      } else if (m.cmd === 'ptt') {
        if (!this.session) { no('no session: remote first'); return; }
        if (B.slowKey) { clock.api().setTimeout(() => this.key(m, yes, no), B.slowKey); return; }
        this.key(m, yes, no);
      } else if (B.say[m.cmd]) no(B.say[m.cmd]);
      else yes();
    }
    key(m, yes, no) {
      if (m.on && B.busy) { no(`busy: ${B.busy}`); return; }
      B.down = m.on; yes(m.on ? { granted: true } : {}); this.owner(m.on, m.on ? 'remote' : 'none');
    }
    owner(granted, owner, why) { this.say({ type: 'ptt', ts: 1, session: this.session, granted, owner, ...(why ? { why } : {}) }); }
  }
  const document = { getElementById: el, createElement: (t) => new El(t), addEventListener: (t, f) => { B.doc[t] = f; }, get hidden() { return B.hidden; } };
  const window = { AudioContext: sound.Output, addEventListener: (t, f) => { B.win[t] = f; }, get isSecureContext() { return secure; } };
  const store = { getItem: (k) => B.kept[k] || null, setItem: (k, v) => { B.kept[k] = v; }, removeItem: (k) => { delete B.kept[k]; } };
  const has = { ...clock.api(), ...(opus ? sound.has : {}), Date: { now: () => clock.now }, document, window, fetch, WebSocket: Socket, URLSearchParams, sessionStorage: store,
                localStorage: { getItem: (k) => local[k], setItem: (k, v) => { local[k] = v; } }, location: { origin },
                Option: class extends El { constructor(t, v) { super('option'); this.textContent = t; this.value = v; } },
                navigator: { mediaDevices: sound.devices, serviceWorker: { register: (f) => { B.workers.push(f); return Promise.resolve(); } } } };
  B.page = load(SCRIPTS, null, has);

  /* what somebody does */
  const ev = (o) => ({ button: 0, preventDefault() { this.stopped = true; }, target: new El(), ...o });
  const there = (id) => !el(id).hidden && !el(id).disabled && !(PART[id] && el(PART[id]).hidden);
  B.click = (id) => { if (there(id)) el(id).onclick(ev({})); return there(id); };
  B.pointer = (kind, x = 0, y = 0) => { if (there('ptt')) el('ptt')['onpointer' + kind](ev({ pointerId: 1, clientX: x, clientY: y })); };
  B.press = () => B.pointer('down');
  B.lift = () => B.pointer('up');
  B.hold = async () => { B.press(); await clock.run(180); };
  B.tap = async () => { B.press(); B.lift(); await settle(); };
  B.swipe = (dx) => { B.press(); B.pointer('move', dx, 5); B.pointer('up', dx, 5); };
  B.space = (t, o = {}) => B.doc[t](ev({ code: 'Space', ...o }));
  B.signIn = async (code = CODE) => { if (from === 'card') el('pass').value = code; else [el('user').value, el('pass').value] = code === CODE ? LOGIN : ['x', code]; el('form').onsubmit(ev({})); await clock.run(20); };
  B.start = async () => { await clock.run(50); B.click('ptt'); await clock.run(50); };
  B.voice = async (ms) => { const node = last(B.W.nodes); for (let i = 0; i < ms; i += 10) { node.port.onmessage({ data: new Float32Array(480).fill(0.5) }); await clock.run(10); } };
  Object.defineProperty(B, 'ws', { get: () => last(B.sockets) });
  B.cmds = (...names) => B.sockets.flatMap((s) => s.sent).filter((m) => names.includes(m.cmd || m.type));
  /* all that it ever sent, each kind once: the forms, with what they ask for and what is in them, and the messages, with the names in them */
  const kinds = (l) => [...new Set(l)].sort();
  B.forms = () => kinds(B.asked.filter((a) => a.method === 'POST').map((a) => a.op === undefined ? a.url : `${a.url} ${a.op} ${a.data}`));
  B.says = () => kinds(B.sockets.flatMap((s) => s.sent).map((m) => Object.keys(m).filter((k) => !['id', 'cmd', 'type'].includes(k)).reduce((t, k) => `${t} ${k}`, m.cmd || m.type)));
  return B;
}
/* a frame of the hotspot with this much of loudness */
const rx = (session, seq, flags = 1, loud = 50) => Uint8Array.from([0xa7, 0x84, 0, flags, seq & 255, seq >> 8, session & 255, session >> 8, 2, 0, TOC, loud]);

main('app_test', async () => {
  T('nobody is signed in');
  let b = browser(); await b.clock.run(100);
  ok(!IDS.includes('dash') && !/Dashboard/.test(html), 'no Dashboard link');
  eq([b.el('signin').hidden, b.el('work').hidden, b.el('foot').hidden, b.text('passName')], [false, true, true, 'Setup code'], 'it asks for the setup code, and shows nothing else');
  b.click('ptt'); b.press(); b.space('keydown'); await b.clock.run(3000); b.space('keyup'); b.lift();
  b.click('park'); b.click('pickGo'); b.click('lock'); b.click('excl');
  await b.clock.run(60000);
  eq([b.sockets.length, b.asked.every((a) => a.method === 'GET' && a.url === '/dashboard/session'), b.W.wanted], [0, true, null], 'whatever is pressed: no connection to the hotspot, nothing asked of the unit, no microphone');

  T('signing in');
  await b.signIn('not-the-code');
  eq([b.text('signSaid'), b.sockets.length, b.el('work').hidden], ['That is not the setup code of this unit.', 0, true], 'a wrong code');
  await b.signIn();
  eq(b.asked.filter((a) => a.method === 'POST').map((a) => [a.url, a.code]), [['/app/signin', 'not-the-code'], ['/app/signin', CODE]], 'it is sent to the unit, as a form');
  eq([b.ws.url, b.el('signin').hidden, b.el('work').hidden, b.el('pass').value], ['wss://unit.example/dashboard/ws', true, false, ''], 'the right one: the dashboard\u2019s WebSocket, and the page');
  await b.clock.run(50);
  eq([b.text('callsign'), b.text('connText')], ['ON0TST-HS', 'connected'], 'whose it is');
  eq([b.cmds('remote', 'ptt').length, b.text('pttText')], [0, 'Start'], 'there is no sound before somebody asks for it: a browser gives none without a press');

  T('starting');
  await b.start();
  eq(b.cmds('remote'), [{ id: b.cmds('remote')[0].id, cmd: 'remote', on: true, ticket: 'remote-2' }], 'a session, with the number that the unit gave for it');
  eq([b.el('ptt').dataset.state, b.text('pttText'), b.W.track.enabled], ['free', 'Hold to talk', false], 'the button is a PTT now, and the microphone is silent');
  eq(b.cmds('ptt'), [], 'and nothing is keyed');

  T('an over');
  let ws = b.ws; b.slowKey = 60; await b.hold();
  eq([b.cmds('ptt').map(({ id, ...m }) => m), b.el('ptt').dataset.state], [[{ cmd: 'ptt', on: true }], 'asking'], 'the key goes down');
  await b.voice(50);
  eq([ws.frames.length, b.W.track.enabled], [0, true], 'nothing that is said goes out before the hotspot has said yes');
  await b.voice(500);
  eq([b.el('ptt').dataset.state, b.text('pttText')], ['talking', 'On the air'], 'it did');
  ok(ws.frames.length >= 24 && ws.frames.length <= 28, `and it goes, with what was said meanwhile (${ws.frames.length} frames)`);
  const head = (f) => [f[0], f[1], f[2], f[3], f.readUInt16LE(4), f.readUInt16LE(6), f.readUInt16LE(8), f.length];
  eq(ws.frames.slice(0, 2).map(head), [[0xa7, 4, 0, 0, 1, ws.session, 3, 13], [0xa7, 4, 0, 0, 2, ws.session, 3, 13]], 'each with its number and that of the session');
  ok(ws.frames.every((f, i) => f.readUInt16LE(4) === i + 1 && f[11] === i + 1), 'all of them, one after the other, from the first word on');
  b.lift(); await b.voice(90);
  eq(b.cmds('ptt').length, 1, 'let go: the end of the last word goes first');
  await b.voice(30);
  eq(b.cmds('ptt').map(({ id, ...m }) => m), [{ cmd: 'ptt', on: true }, { cmd: 'ptt', on: false }], 'and then the key');
  const n = ws.frames.length; await b.voice(500); await b.clock.run(100);
  eq([ws.frames.length, b.W.track.enabled, b.el('ptt').dataset.state], [n, false, 'free'], 'nothing goes out after it');
  b.slowKey = 0;
  b.space('keydown'); await b.voice(100); b.space('keydown', { repeat: true }); await b.voice(100); eq(b.el('ptt').dataset.state, 'talking', 'the space bar does the same'); b.space('keyup'); await b.voice(200);
  eq(b.cmds('ptt').slice(2).map((m) => m.on), [true, false], '... once, however long it is held');
  b.space('keydown', { target: { closest: () => ({}) } }); await settle(); eq(b.cmds('ptt').length, 4, 'but not while something is typed');

  T('somebody else has the channel');
  ws.owner(false, 'rf'); eq([b.el('ptt').dataset.state, b.text('pttMore')], ['busy', 'Somebody is on the radio'], 'it is on the button');
  b.busy = 'rf'; await b.hold(); await b.voice(500);
  eq([b.el('ptt').dataset.state, ws.frames.length > n, b.W.track.enabled], ['refused', true, false], 'refused, and the microphone is off');
  const m1 = ws.frames.length; await b.voice(300); eq(ws.frames.length, m1, 'nothing of it went'); b.lift(); b.busy = ''; ws.owner(false, 'none');
  await b.hold(); await b.voice(200); ws.owner(false, 'rf', 'rf'); const m2 = ws.frames.length; await b.voice(300);
  eq([ws.frames.length, b.el('ptt').dataset.state, b.text('pttMore')], [m2, 'refused', 'Somebody came in on the radio'], 'the radio comes first: from then on nothing goes'); b.lift(); ws.owner(false, 'none'); await b.clock.run(200);

  T('a hand that is not there any more');
  await b.hold(); await b.voice(100); b.win.blur(); await b.voice(200); eq(last(b.cmds('ptt')).on, false, 'the window is left');
  await b.hold(); await b.voice(100); const k = b.cmds('ptt').length; b.hidden = true; b.doc.visibilitychange();
  eq([b.cmds('ptt').length, last(b.cmds('ptt')).on], [k + 1, false], 'the page is put away: the key goes up at once'); b.hidden = false; b.doc.visibilitychange(); await b.clock.run(200);

  T('what is heard');
  const out = b.W.outputs[0], s = ws.session;
  for (let i = 1; i <= 25; i++) { ws.say(rx(s, i)); await b.clock.run(20); }
  eq([out.played.length, b.cmds('heard').map(({ id, ...m }) => m)], [25, [{ cmd: 'heard', session: s, seq: 10 }, { cmd: 'heard', session: s, seq: 20 }]], 'it is played, and the hotspot is told how far');
  ws.say(rx(s + 1, 1)); ws.say(Uint8Array.from([1, 2, 3])); eq(out.played.length, 25, 'what is not of this session is nothing');
  b.click('mute'); ws.say(rx(s, 26)); eq([out.played.length, b.text('mute')], [25, 'Sound on'], 'muted'); b.click('mute'); ws.say(rx(s, 27)); eq(out.played.length, 26, 'and not any more');
  await b.hold(); await b.voice(60); ws.say(rx(s, 28)); eq(out.played.length, 26, 'nothing is played while somebody talks here'); b.lift(); await b.voice(200);

  T('the link and the talkgroup');
  eq([b.text('sel'), b.el('link').kids.map((o) => o.textContent)], ['SvxLink 1 \u00b7 Synthetic \u00b7 TG 9990', ['SvxLink 1 \u00b7 Synthetic', 'D-STAR 1', 'EchoLink (no connection)']], 'named as in the dashboard');
  const sent = () => { const c = { ...last(b.cmds('select', 'module', 'park')) }; delete c.id; return c; };
  b.el('chips').kids[1].onclick(); await settle(); eq(sent(), { cmd: 'select', slot: 1, target: 9991 }, 'a talkgroup of this link, with one press');
  const pick = async (slot, v, mod) => { b.el('link').value = String(slot); b.el('link').onchange(); b.el(mod ? 'module' : 'target').value = v; b.el('pick').onsubmit({ preventDefault() {} }); await settle(); };
  await pick(1, '206'); eq(sent(), { cmd: 'select', slot: 1, target: 206 }, 'one by its number');
  await pick(2, 'B', true); eq(sent(), { cmd: 'module', slot: 2, module: 'B' }, 'a module of D-STAR');
  await pick(3, 'on0tst-l'); eq(sent(), { cmd: 'select', slot: 3, call: 'ON0TST-L' }, 'a station of EchoLink');
  const c0 = b.cmds('select').length; await pick(1, 'x'); eq([b.cmds('select').length, b.text('pickSaid')], [c0, 'Give a number.'], 'what is no number is not sent');
  b.click('park'); await settle(); eq(sent(), { cmd: 'park' }, 'none of them');
  b.say.select = 'locked'; await pick(1, '1'); eq(b.text('pickSaid'), 'Not selected: locked.', 'and what the hotspot says to it'); b.say = {};
  ws.say({ type: 'talker', active: true, slot: 1, network: 'svxlink', target: 9991, callsign: 'ON1ABC', name: 'Test' });
  ok(b.text('talker').includes('ON1ABC (Test)'), `who talks (${b.text('talker')})`);

  T('the channel is the hotspot\u2019s');
  eq([...html.matchAll(/<(?:input|select|textarea)\b[^>]*\sid="([^"]+)"/g)].map((m) => m[1]).sort(), ['link', 'module', 'pass', 'target', 'user'], 'the sign-in, the link and the talkgroup are all that can be filled in or chosen');
  ok(!/dial|slider|frequen|width|[kM]Hz/i.test(html.replace(/<(?:meta|img)[^>]*>/g, '')), 'nothing on the page is a dial, a frequency or a width');
  const before = b.asked.length, said = ws.sent.length;
  Object.assign(b.state.radio, { freq_hz: 433450000, freq_tx_hz: 431200000, bandwidth: 'wide' }); ws.say(b.state); await b.clock.run(2000);
  eq([b.asked.length - before, ws.sent.slice(said).filter((m) => m.cmd !== 'meter').length, b.el('ptt').dataset.state], [0, 0, 'free'], 'it is set on the Radio tab: that is nothing to this page, which is there as before');
  eq(b.forms(), ['/app/signin', '/dashboard/radio remote {}'], 'of all that was pressed here the unit was asked for the sign-in and the leave for a session');
  eq(b.says(), ['heard session seq', 'meter t', 'module slot module', 'park', 'ping', 'ptt on', 'remote on ticket', 'select slot call', 'select slot target'], '... and the hotspot for the key, the sound and the link: never for a channel, a frequency or a bandwidth');
  eq(b.radio, { rx_hz: 434925000, tx_hz: 434925000, wide: false, tx_tone: '88.5' }, 'and the radio is as it was');

  T('signed out');
  b.click('out'); await b.clock.run(100);
  eq([b.asked.some((a) => a.url === '/logout' && a.method === 'POST'), ws.readyState, b.el('signin').hidden, b.el('work').hidden], [true, 3, false, true], 'the session ends on the unit too');
  const socks = b.sockets.length; b.press(); await b.clock.run(30000); eq(b.sockets.length, socks, 'and nothing is done after it');

  T('signed out by somebody else');
  b = browser({ signedIn: true }); await b.start(); b.session = ''; b.ws.close(); await b.clock.run(1500);
  eq([b.el('signin').hidden, b.el('work').hidden, b.sockets.length], [false, true, 1], 'a new setup code, or the time: the unit closes the WebSocket, and it asks for the code again');
  b = browser({ signedIn: true }); await b.clock.run(50); b.session = 'token-9'; await b.start();
  eq([b.asked.filter((a) => a.op === 'remote').map((a) => a.token), b.el('ptt').dataset.state], [['token-1', 'token-9'], 'free'], 'signed in anew in another tab: with the token of now, and nothing is asked of anybody');
  b = browser({ signedIn: true }); await b.clock.run(50); b.session = ''; await b.start();
  eq([b.asked.filter((a) => a.op === 'remote').length, b.cmds('remote'), b.el('signin').hidden, b.ws.readyState], [1, [], false, 3], 'and signed out before there was a session: no number, no session, and it says so');

  T('opened by who is signed in already');
  b = browser({ signedIn: true }); await b.start();
  eq([b.asked.map((a) => [a.method, a.url, a.token]), b.el('ptt').dataset.state], [[['GET', '/dashboard/session', undefined], ['GET', '/dashboard/session', undefined], ['GET', '/dashboard/radio', undefined], ['GET', '/dashboard/buttons', undefined], ['POST', '/dashboard/radio', 'token-1']], 'free'], 'the token of that sign-in is asked for, and then the leave for a session');
  b = browser({ signedIn: true }); await b.clock.run(50); b.click('out'); await b.clock.run(100);
  eq([last(b.asked).url, last(b.asked).token, b.session, b.el('signin').hidden], ['/logout', 'token-1', '', false], 'signed out from here, without a start: it ends on the unit');
  b = browser({ signedIn: true }); b.unread = 'The unit did not answer. Try again in a moment.'; await b.start();
  eq([b.text('connText'), b.text('pttText'), b.text('pttMore'), b.cmds('remote')], ['connected', 'No sound', b.unread, []], 'the unit has no answer for now: it says so');
  b.unread = ''; await b.clock.run(5100); eq([b.el('ptt').dataset.state, b.cmds('remote').length], ['free', 1], '... and it is tried again by itself');

  T('the connection goes');
  b = browser({ signedIn: true }); await b.start(); ws = b.ws; await b.hold(); await b.voice(100); ws.close(); await b.clock.run(5);
  eq([b.el('ptt').dataset.state, b.text('connText'), b.text('sel'), b.W.track.enabled], ['off', 'no connection: trying again', '\u2014', true], 'nothing is shown as if it were so now');
  await b.clock.run(200); eq(b.W.track.enabled, false, 'and the microphone is off'); b.lift();
  await b.clock.run(1500);
  eq([b.sockets.length, b.cmds('remote').length, last(b.cmds('remote')).ticket !== b.cmds('remote')[0].ticket, b.el('ptt').dataset.state], [2, 2, true, 'free'], 'it comes back by itself, with a session of its own, and nobody talks');
  b.away = true; b.ws.close(); const was = b.asked.length; await b.clock.run(60000); const tries = b.asked.length - was; ok(tries >= 4 && tries <= 10, `it is tried less often when nobody answers (${tries} times in a minute)`);
  b.away = false; await b.clock.run(16000); eq(b.text('connText'), 'connected', 'and found again');
  b.mute = true; const old = b.ws; await b.clock.run(60000); ok(old !== b.ws, 'a socket on which nobody says a word is given up'); b.mute = false;

  T('over plain HTTP');
  b = browser({ signedIn: true, secure: false, opus: false }); await b.clock.run(50);
  eq([b.text('pttText'), b.text('pttMore')], ['Listen', 'Talking needs HTTPS'], 'it says so before anything is pressed');
  await b.start();
  eq([b.cmds('listen').map(({ id, ...m }) => m), b.cmds('remote'), b.W.wanted], [[{ cmd: 'listen', on: true, src: 'auto', ticket: 'listen-1' }], [], null], 'it listens, and does not ask for a microphone');
  const pcm = new Uint8Array(8 + 640); pcm[0] = 1; pcm[2] = 5; pcm[4] = 9; b.ws.say(pcm);
  eq([b.W.outputs[0].played.length, last(b.cmds('heard'))], [1, { cmd: 'heard', stream: 5, n: 9 }], 'and is heard');
  b.press(); b.space('keydown'); await b.clock.run(500); eq([b.cmds('ptt'), b.el('ptt').dataset.state], [[], 'off'], 'the button keys nothing');
  b.lift(); b.swipe(90); await b.tap(); eq(b.cmds('ptt'), [], 'toggle also needs HTTPS');
  ok(b.text('soundSaid').includes('Switch on Private HTTPS on the System page'), 'and what to do about it');

  T('given out by the hotspot program itself');
  b = browser({ from: 'daemon' }); await b.clock.run(100);
  eq([b.ws.url, b.el('signin').hidden, b.el('userRow').hidden, b.text('passName')], ['ws://127.0.0.1:9999/', false, false, 'Password'], 'its own login is asked for');
  b.el('lock').onclick(); b.el('excl').onclick();
  b.click('ptt'); b.press(); b.space('keydown'); await b.clock.run(1000);
  eq(b.ws.sent.filter((m) => m.type !== 'ping' && m.type !== 'pong'), [], 'and nothing is sent before it');
  await b.signIn('wrong'); eq([b.text('signSaid'), b.el('work').hidden, b.kept], ['bad credentials', true, {}], 'a wrong one');
  await b.signIn(); await b.clock.run(50);
  eq([b.el('work').hidden, Object.keys(b.kept)], [false, ['ah_auth']], 'the right one, kept as the dashboard keeps it');
  await b.start(); await b.hold(); await b.voice(200);
  eq([b.cmds('remote').map(({ id, ...m }) => m), b.el('ptt').dataset.state], [[{ cmd: 'remote', on: true }], 'talking'], 'a login needs no number'); b.lift(); await b.voice(200);
  eq(b.says(), ['auth user pass', 'meter t', 'ptt on', 'remote on'], 'and that is all it says there: its configuration is neither read nor changed');

  T('locks and saved buttons');
  ok(!b.asked.some((a) => a.url === '/dashboard/buttons'), 'the daemon has no Buttons tab');
  b = browser({ signedIn: true }); await b.clock.run(50);
  ok(b.el('shortcuts').hidden, 'no buttons, no row');
  b = browser({ signedIn: true });
  const home = { title: 'Home', link: 'reflector', kind: 'svxlink', dest: 'test.example', by: 'number', target: 9990 };
  const echo = { title: 'Peer', link: 'echolink', kind: 'echolink', dest: 'EchoLink', by: 'number', call: 'ON0TST-R' };
  b.buttons = [home, echo, { ...home, why: 'Disabled link' }, { ...home, by: 'alias' }, { ...home, dest: 'old.example' }];
  b.state.links[0].dest = home.dest; b.state.links[2].dest = echo.dest;
  await b.clock.run(50); ws = b.ws;
  const row = () => b.el('shortcuts').kids, locked = () => ['lock', 'excl'].map((id) => b.el(id).attrs['aria-pressed']);
  ok(!b.el('shortcuts').hidden && row()[0].names.has('current') && /Home.*SvxLink 1.*TG 9990/.test(row()[0].textContent), 'title, destination and current selection');
  ok(row()[1].textContent.includes(echo.call) && row()[2].textContent.includes('Disabled link'), 'callsign and unusable reason');
  for (const e of row().slice(2)) { ok(e.disabled, 'unusable'); await e.onclick(); }
  const previous = row()[1];
  b.click('lock'); await settle();
  eq(locked(), ['false', 'false'], 'wait for the hotspot');
  ws.say({ type: 'lock', kind: 'soft', on: true, slot: 1, target: 9990 });
  eq(locked(), ['true', 'false'], 'link locked');
  ok(row()[1].names.has('suppressed') && row()[1].disabled, 'the other link is suppressed');
  await row()[1].onclick(); await previous.onclick();
  eq(b.cmds('select'), [], 'even a press that began before the lock does nothing');
  b.click('lock'); ws.say(b.state);
  b.click('excl'); Object.assign(b.state.engine.selected, { locked: true, hard_locked: true }); ws.say(b.state);
  eq(locked(), ['true', 'true'], 'exclusive locks the link and target, as on Control');
  b.click('excl'); ws.say({ type: 'lock', kind: 'hard', on: false, slot: 1, target: 9990 });
  eq(locked(), ['false', 'false'], 'both released');
  eq(b.cmds('lock').map(({ id, ...m }) => m), [{ cmd: 'lock' }, { cmd: 'lock' }, { cmd: 'lock', kind: 'hard' }, { cmd: 'lock', kind: 'hard' }], 'the same command to engage and release');
  await row()[0].onclick(); await row()[1].onclick();
  eq(b.cmds('select').map(({ id, ...m }) => m), [
    { cmd: 'select', slot: 1, link: home.link, dest: home.dest, target: home.target },
    { cmd: 'select', slot: 3, link: echo.link, dest: echo.dest, call: echo.call },
  ], 'number and callsign with the running slot and saved destination');
  ws.say({ type: 'follow', slot: 1, network: 'svxlink', target: 9991 });
  ok(!row()[0].names.has('current'), 'the highlight follows the selection');
  b.click('out'); await b.clock.run(50);
  ok(b.el('shortcuts').hidden && !row().length, 'no saved buttons after sign-out');

  T('the top stays in view');
  const css = read(APP, 'style.css'), top = html.slice(html.indexOf('<div id="top">'), html.indexOf('<main'));
  ok(!IDS.includes('level') && !html.includes('class="level"') && !css.includes('.level'), 'no microphone bar above the button');
  ok(top.includes('<header>') && ['sel', 'talker', 'smeter', 'audRead', 'bands'].every((id) => top.includes('id="' + id + '"')), 'the header, selection and both meters stay together');
  ok(/#top\s*\{[^}]*position:\s*sticky;[^}]*top:\s*0/.test(css), 'sticky top');
  ok(/main\s*\{[^}]*min-height:\s*0;[^}]*overflow-y:\s*auto/.test(css) &&
     /<main id="work"[^>]*>\s*<section[^>]*>\s*<div[^>]*>\s*<label[^>]*>Mode \(link\)[^]*id="shortcuts"[^]*id="out"[^]*<\/main>\s*<footer[^]*id="ptt"/.test(html),
     'Mode through Sign out can scroll between the top and the key');

  T('the small meter');
  b = browser({ signedIn: true }); await b.clock.run(50); ws = b.ws;
  const meter = () => [b.el('smeter').kids.filter((e) => e.names.has('on')).length, b.text('smeterVal'), b.text('audRead'), b.el('audRms').style.width, b.el('bands').kids.length];
  const empty = [0, '—', '— dBFS', '0%', 0];
  eq(meter(), empty, 'no readings');
  eq(b.el('smeter').kids.length, 15, 'all S segments');
  for (const mark of ['300', '1k', '2k', '3k', '4k', '5k', '6k', '7k', '−30', '−60']) ok(html.includes('>' + mark + '<'), mark);
  Object.assign(b.state.radio, { cos_open: true, rssi: 90, smeter_rssi_lo: 80, smeter_rssi_hi: 100 }); ws.say(b.state);
  eq(meter(), [7, 'S7 · 90', '— dBFS', '0%', 0], 'configured S scale alone');
  const asks = () => b.cmds('meter');
  eq(asks(), [{ id: 'meter', cmd: 'meter', t: 1005 }], 'the visible page asks for meter readings using its own clock');
  const incoming = (extra = {}) => {
    const t = last(asks()).t;
    ws.say({ type: 'meter', rate: 16000, t, dt: b.clock.now - t, in: { state: 'ok', carrier: true, rms_db: -15, bands: [-90, -45, 0] },
             out: { state: 'ok', rms_db: -3, bands: [-10, -5] }, ...extra });
  };
  const NOISE = { state: 'ok', carrier: false, rms_db: -48, bands: [-60, -50, -55] }, noise = () => incoming({ in: NOISE });      /* the receiver without a carrier */
  ws.say({ type: 'rssi', cos_open: true, rssi: 100 });
  incoming({ in: { state: 'none' } });
  eq(meter(), [13, 'S9+40 · 100', '— dBFS', '0%', 0], 'no input means empty even when the transmitter is active');
  incoming(); ws.say({ type: 'level', carrier: true, rms_db: -30 });
  eq(meter(), [13, 'S9+40 · 100', '−15 dBFS', '75%', 3], 'only the input side drives level and bands');
  eq(b.el('bands').kids.map((e) => e.style.height), ['0%', '50%', '100%'], 'the spectrum scale');
  incoming({ rate: 48000 });
  eq(b.el('bands').kids.length, 1, 'a higher sample rate is cropped at 8 kHz');
  ws.say({ type: 'tx', cos_open: false }); await b.clock.run(1100);
  eq(meter(), empty, 'closed squelch and old audio');
  incoming({ dt: 0 }); eq(meter(), empty, 'a late reading cannot bring the picture back');
  incoming({ dt: 300 }); await b.clock.run(200); eq(meter(), empty, 'time in transit counts toward expiry');
  await b.clock.run(1000);
  eq([asks().length, b.says(), b.W.wanted], [2, ['meter t'], null], 'renewed well before five seconds, without capture');
  incoming(); b.hidden = true; b.doc.visibilitychange(); incoming(); await b.clock.run(6000);
  eq([asks().length, meter()], [2, empty], 'hidden, no new requests or readings');
  b.hidden = false; b.doc.visibilitychange();
  eq(asks().length, 3, 'immediate renewal on return');

  T('the microphone replaces the received meter');
  await b.start(); incoming(); b.slowKey = 120; b.W.bins = [-45, -90, -120];
  await b.hold(); incoming();
  eq([b.text('audSide'), meter()], ['Mic', empty], 'asking clears received audio before the first microphone frame');
  await b.voice(80); incoming();
  eq([b.el('ptt').dataset.state, b.text('audRead'), b.el('bands').kids.length], ['asking', '−6 dBFS', 86], 'half-scale microphone at 48 kHz while asking');
  eq(b.el('bands').kids.slice(0, 3).map((e) => e.style.height), ['50%', '0%', '0%'], 'microphone analyser supplies the spectrum');
  await b.voice(160); incoming();
  eq([b.el('ptt').dataset.state, b.text('audRead'), b.W.captures], ['talking', '−6 dBFS', 1], 'same microphone as the talk button, no second capture');
  await b.clock.run(1100); incoming(); eq(meter(), empty, 'no fresh microphone samples, no readings from either side');
  await b.voice(100); b.lift(); await b.voice(110); incoming();
  eq([b.el('ptt').dataset.state, b.text('audRead')], ['ending', '−6 dBFS'], 'still the microphone during the tail');
  await b.clock.run(150);
  eq([b.text('audSide'), meter()], ['TG 9990', empty], 'no microphone spectrum left after key-up');
  incoming(); eq([b.text('audSide'), b.text('audRead')], ['RX', '−15 dBFS'], 'the next received reading is shown');
  b.slowKey = 0; await b.hold(); await b.voice(100); b.win.blur(); incoming(); await b.voice(80);
  eq([b.text('audSide'), b.text('audRead'), b.el('bands').kids.length], ['RX', '−15 dBFS', 3], 'late microphone frames after a drop cannot overwrite RX');
  ws.close(); await b.clock.run(10); eq(meter(), empty, 'socket loss clears the meter immediately');

  T('the channel is shown while the radio is quiet');
  b = browser({ signedIn: true }); await b.clock.run(50); ws = b.ws; b.W.bins = [-45, -90, -120];
  const shows = () => [b.text('audSide'), b.text('audRead'), b.el('bands').kids.length], nothing = (name) => [name, '— dBFS', 0], played = ['TG 9990', '−20 dBFS', 86];
  /* so long a sound of the hotspot, with the readings of its receiver meanwhile */
  let seq = 0; const sound = async (ms, reading = noise, flags = 2) => { for (let i = 0; i < ms; i += 20) { ws.say(rx(ws.session, ++seq, flags, 10)); if (i % 60 === 0) reading(); await b.clock.run(20); } };
  noise(); eq(shows(), nothing('TG 9990'), 'not started: nothing is played, and the noise of the receiver is not drawn for it');
  await b.start(); await sound(400);
  eq([shows(), b.el('bands').kids.slice(0, 3).map((e) => e.style.height)], [played, ['50%', '0%', '0%']], 'no carrier and a selection: what is played here of the channel, with its name');
  ok(b.W.outputs[0].played.every((s) => last(s.goes) === 'the speaker' && s.buffer.d.every((v) => v === Math.fround(0.1))), 'and it is played as it came');
  incoming(); eq(shows(), ['RX', '−15 dBFS', 3], 'a carrier: the receiver');
  await sound(200, incoming); eq(shows(), ['RX', '−15 dBFS', 3], '... also while the end of the channel is still heard');
  await sound(300, incoming, 1); eq(shows(), ['RX', '−15 dBFS', 3], '... as the hotspot measures it, and not as it is played here');
  noise(); eq(shows(), nothing('TG 9990'), 'the carrier goes: nothing of the receiver is left');
  await b.clock.run(300); await sound(400, noise, 1); eq(shows(), nothing('TG 9990'), 'what the receiver still gives is not the channel');
  await sound(400); eq(shows(), played, 'the channel again');
  for (let i = 0; i < 20; i++) { noise(); await b.clock.run(100); }
  eq(shows(), nothing('TG 9990'), 'and when it is silent: nothing, and no noise in its place');

  T('parked, with no carrier: an empty meter');
  await sound(400); const parked = STATE(); parked.engine.selected = { slot: 1, network: 'svxlink', target: 0 }; ws.say(parked);
  eq([b.text('sel'), shows()], ['Parked', nothing('RX')], 'cleared at once');
  await sound(600); eq(shows(), nothing('RX'), 'neither the noise of the receiver nor anything else');
  incoming(); eq(shows(), ['RX', '−15 dBFS', 3], 'a carrier is shown there too');
  noise(); eq(shows(), nothing('RX'), 'and gone with it');

  T('it has the name of the channel');
  ws.say(b.state); await sound(400); eq(shows(), played, 'selected again');
  ws.say({ type: 'follow', slot: 1, network: 'svxlink', target: 9991 }); eq(shows(), nothing('TG 9991'), 'another talkgroup: nothing of the one before');
  await sound(400); eq(shows(), ['TG 9991', '−20 dBFS', 86], '... and then its own');
  const dstar = STATE(); dstar.engine.selected = { slot: 2, network: 'dstar', target: 2 }; ws.say(dstar); await sound(400);
  eq(shows(), ['Module B', '−20 dBFS', 86], 'a module of D-STAR');
  ws.say(b.state); b.click('mute'); await sound(400); eq(shows(), nothing('TG 9990'), 'muted: nothing is played, so there is nothing to show'); b.click('mute');
  await sound(400); b.hidden = true; b.doc.visibilitychange(); await sound(400); eq(meter(), empty, 'nor while the page is hidden'); b.hidden = false; b.doc.visibilitychange();

  T('an operator who talks is no carrier');
  await sound(400); ws.owner(false, 'remote'); incoming(); eq(shows(), played, 'another one has the key: the hotspot calls that a carrier, and the receiver has none');
  ws.owner(false, 'none'); noise(); ws.owner(false, 'rf'); incoming(); eq(shows(), ['RX', '−15 dBFS', 3], 'somebody on the radio is one');
  ws.owner(false, 'none'); noise(); await b.clock.run(300);
  await b.hold(); await b.voice(100); incoming(); eq(shows(), ['Mic', '−6 dBFS', 86], 'this one: the microphone');
  b.slowKey = 100; b.win.blur(); incoming(); eq(shows(), nothing('TG 9990'), 'let go because the page is left: the hotspot does not know it yet, and that is no carrier either');
  await b.voice(200); b.slowKey = 0; noise(); await sound(400); eq(shows(), played, 'and then the channel');

  T('without Opus here');
  b = browser({ signedIn: true, secure: false, opus: false }); await b.start(); ws = b.ws; b.W.bins = [-45, -90, -120];
  const pieces = async (side) => { for (let i = 0; i < 10; i++) { const p = new Uint8Array(8 + 1280), v = new DataView(p.buffer); p[0] = 1; p[1] = side; p[2] = 5; p[4] = i + 1; for (let k = 0; k < 640; k++) v.setInt16(8 + 2 * k, 3277, true); ws.say(p); noise(); await b.clock.run(40); } };
  await pieces(1); eq(shows(), played, 'what goes out is the channel');
  await b.clock.run(1500); await pieces(0); eq([b.W.outputs[0].played.length, shows()], [20, nothing('TG 9990')], 'what comes in is not');

  T('swipe and toggle');
  const local = {}, keys = () => b.cmds('ptt').map((m) => m.on);
  b = browser({ signedIn: true, local }); await b.start();
  ok(b.text('pttMode').includes('Hold'), 'hold by default');
  b.press(); b.pointer('move', 20); await b.clock.run(400); b.pointer('up', 90);
  eq([keys(), b.text('pttText'), b.W.track.enabled], [[], 'Tap to talk', false], 'even a slow swipe sends no key-down');
  ok(b.text('pttMode').includes('Toggle'), 'the mode is on the button');
  b.swipe(-100); await b.clock.run(500);
  eq([keys(), b.text('pttText')], [[], 'Hold to talk'], 'back without keying');
  b.press(); b.pointer('cancel'); await b.clock.run(500);
  b.swipe(90); b.press(); b.pointer('cancel'); b.press(); b.pointer('up', 4, 60);
  eq(keys(), [], 'neither cancellation nor a vertical drag is a tap');
  b.press(); await b.clock.run(300); eq(keys(), [], 'toggle waits until the finger lifts');
  b.lift(); await b.voice(500);
  eq([keys(), b.el('ptt').dataset.state, b.W.track.enabled], [[true], 'talking', true], 'one tap keeps talking');
  b.ws.say(rx(b.ws.session, 1));
  ok(b.ws.frames.length && !b.W.outputs[0].played.length, 'the microphone goes out and nothing is played back');
  await b.tap(); await b.clock.run(200);
  eq([keys(), b.W.track.enabled], [[true, false], false], 'second tap ends the over');
  await b.tap(); b.swipe(-90);
  eq([keys(), b.text('pttText')], [[true, false, true, false], 'Hold to talk'], 'return to hold immediately drops a live toggle');
  await b.hold(); b.lift(); await b.clock.run(200);
  eq(keys().slice(4), [true, false], 'hold again releases on lift');
  b.swipe(90);

  T('a toggle never restarts by itself');
  b = browser({ signedIn: true, local }); await b.start();
  eq([b.text('pttText'), keys()], ['Tap to talk', []], 'only the mode survives a new page');
  b.busy = 'rf'; await b.tap(); await b.clock.run(200);
  eq([keys(), b.W.track.enabled, b.text('pttNote')], [[true], false, 'Somebody is on the radio'], 'a refusal ends the tap');
  b.busy = ''; await b.tap(); b.ws.owner(false, 'rf', 'rf'); await b.clock.run(200);
  eq([keys(), b.W.track.enabled], [[true, true], false], 'a fresh tap can ask again and RF takes the key');
  b.ws.owner(false, 'none'); await b.tap(); b.hidden = true; b.doc.visibilitychange();
  eq(keys().slice(-2), [true, false], 'hidden, unkey at once');
  b.hidden = false; b.doc.visibilitychange(); await b.clock.run(200);
  await b.tap(); ok(b.down, 'keyed again'); b.win.pagehide();
  eq([b.down, keys().slice(-2)], [false, [true, false]], 'leaving the page unkeys');
  await b.tap(); ok(b.down, 'keyed before socket loss'); ws = b.ws; ws.close(); await b.clock.run(1500);
  eq([b.W.track.enabled, b.el('ptt').dataset.state, b.ws !== ws, b.ws.sent.some((m) => m.cmd === 'ptt')], [false, 'free', true, false], 'lost socket stops the mic, reconnect leaves the key up');
  await b.tap(); ok(b.down, 'keyed on the new socket'); b.slow = 500; b.click('out');
  eq([b.down, keys().slice(-2)], [false, [true, false]], 'unkey before the sign-out request finishes');
  await b.clock.run(600);
  ok(b.el('work').hidden && !b.W.track.enabled, 'signed out and silent');
  b = browser({ signedIn: true, local }); await b.start(); await b.tap();
  ws = b.ws; b.mute = true; await b.clock.run(50); b.win.online(); await b.clock.run(3200);
  eq([keys(), ws.readyState, b.W.track.enabled], [[true, false], 3, false], 'a stalled socket still gets a key-up before it is closed');
  b = browser({ signedIn: true }); await b.start();
  b.press(); b.hidden = true; b.doc.visibilitychange(); await b.clock.run(500);
  eq(keys(), [], 'hiding cancels a pending hold');

  T('what a unit is asked');
  const urls = [...read(APP, 'app.js').matchAll(/(?:fetch|post)\('([^']+)'/g)].map((m) => m[1]);
  eq([...new Set(urls)].sort(), ['/app/signin', '/dashboard/buttons', '/dashboard/radio', '/dashboard/session', '/logout'], 'these, and no other');
  for (const f of fs.readdirSync(APP).filter((x) => x.endsWith('.js'))) ok(!/set_config|get_config|channel'|freq|bandwidth|[rt]x_hz|\bwide\b/i.test(read(APP, f).replace(/\/\*[^]*?\*\//g, '').replace(/\.analyser\.(getFloatFrequencyData|frequencyBinCount)\b/g, '')), `${f} has no word for a channel to set`);

  T('to have it on the home screen');
  eq(b.workers, ['sw.js'], 'the service worker is registered');
  eq(b.el('install').hidden, true, 'there is no button before the browser offers it');
  let asked = 0; b.win.beforeinstallprompt({ preventDefault() {}, prompt: () => { asked++; } }); eq(b.el('install').hidden, false, 'then there is'); b.click('install');
  eq([asked, b.el('install').hidden], [1, true], 'and it asks, once');
  const man = JSON.parse(read(APP, 'manifest.webmanifest'));
  eq([man.display, man.start_url, man.scope, man.id], ['standalone', '/app/', '/app/', '/app/'], 'a page of its own, opened at /app/');
  for (const i of man.icons.filter((x) => x.type === 'image/png')) { const p = fs.readFileSync(path.join(APP, i.src)); eq(`${p.readUInt32BE(16)}x${p.readUInt32BE(20)}`, i.sizes, i.src); }
  ok(man.icons.some((i) => i.sizes === '192x192') && man.icons.some((i) => i.sizes === '512x512' && !i.purpose) && man.icons.some((i) => i.purpose === 'maskable'), 'with the icons that a browser wants');

  T('what is kept there');
  const dir = fs.readdirSync(APP).sort(), base = 'https://unit.example/app/', W = {}, box = { 'smartspot-app-1': new Map([[base + 'dial.js', {}]]), other: new Map() };
  let net = null; const went = [], wait = new Clock();
  const R = (text, o = {}) => ({ ok: true, redirected: false, text, clone() { return this; }, ...o });
  const cacheOf = (m) => ({ match: async (u) => m.get(u), put: async (u, r) => { m.set(u, r); }, addAll: async (l) => { for (const q of l) m.set(q.url, R(`first ${q.url}`)); } });
  load(['sw.js'], null, { ...wait.api(), URL, Request: class { constructor(url, o) { Object.assign(this, { url, ...o }); } }, fetch: (u, o) => { went.push([u, o.cache]); return net(u); },
    caches: { open: async (n) => cacheOf(box[n] = box[n] || new Map()), keys: async () => Object.keys(box), delete: async (n) => delete box[n] },
    self: { registration: { scope: base }, skipWaiting: async () => {}, clients: { claim: async () => {} }, addEventListener: (t, f) => { W[t] = f; } } });
  const until = async (f) => { let p = null; f({ waitUntil: (x) => { p = x; } }); await p; };
  await until(W.install); await until(W.activate);
  eq([...box['smartspot-app-4'].keys()].map((u) => u.slice(base.length) || 'index.html').sort(), dir.filter((f) => f !== 'sw.js'), 'the page\u2019s own files, all of them');
  eq(Object.keys(box).sort(), ['other', 'smartspot-app-4'], 'what the page before it kept is gone, its dial too, and what is not its own stays');
  const get = (url, method = 'GET') => { let p = null; W.fetch({ request: { url, method }, respondWith: (x) => { p = x; } }); return p; };
  for (const u of ['/dashboard/session', '/dashboard/buttons', '/dashboard/radio', '/dashboard/ws', '/dashboard/', '/dashboard/app.js', '/', '/logout', '/app/signin', '/app/sw.js', '/app/dial.js', '/app/x', '/app/app.js/x']) eq(get('https://unit.example' + u), null, `${u} is not touched`);
  eq([get(base, 'POST'), get('https://unit.example/app/signin', 'POST')], [null, null], 'nor anything that is sent');
  net = async (u) => R(`now ${u}`); eq([(await get(base + 'app.js')).text, went], [`now ${base}app.js`, [[base + 'app.js', 'no-store']]], 'the unit is asked first');
  net = async () => { throw new TypeError('no network'); }; eq((await get(base + '?from=home#x')).text, `first ${base}`, 'no network: the page is there'); eq((await get(base + 'app.js')).text, `now ${base}app.js`, '... as it was last');
  net = async () => R('gone', { ok: false }); eq((await get(base + 'app.js')).text, `now ${base}app.js`, 'an error is not the page');
  net = async () => R('elsewhere', { redirected: true }); eq((await get(base + 'app.js')).text, `now ${base}app.js`, 'nor is another page');
  net = () => new Promise(() => {}); let slow = null; get(base + 'app.js').then((r) => { slow = r.text; }); await wait.run(2900); eq(slow, null, 'a slow one is waited for'); await wait.run(200); eq(slow, `now ${base}app.js`, '... for three seconds');
  eq(box['smartspot-app-4'].size, dir.length - 1, 'and nothing was added');

  T('the dashboard');
  const page = read(WEB, 'index.html'), block = page.split('<!-- remote-app -->');
  eq(block.length, 2, 'one marked place'); eq((page.match(/\/app\//g) || []).length, 1, 'one link'); ok(block[1].split('<!-- /remote-app -->')[0].includes('<a href="/app/"'), 'which is in it');
});
