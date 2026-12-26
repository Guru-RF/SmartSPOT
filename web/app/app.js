'use strict';
/* /app/: the hotspot from a phone or a computer. Here is the page: who is signed in, the connection, and what is shown and
   pressed. The dial is dial.js, the key ptt.js, the sound sound.js. It works the hotspot as any other program can
   (docs/API.md, sections 7.2 and 11), and has no settings of its own: the channel is the one of the Radio tab.

   It is given out by one of two, and signs in as the dashboard there does: the setup pages of the card image (`card`), with
   the unit's setup code; or the hotspot program itself (`daemon`), with the login of its configuration. */
(() => {
const $ = (id) => document.getElementById(id);
const text = (id, t) => { const e = $(id); if (e.textContent !== t) e.textContent = t; };
const said = (id, t, bad) => { text(id, t); $(id).classList.toggle('bad', !!bad); };

/* ---- the socket ---- */
let host = null;                                   /* card or daemon; null: not known yet */
let ws = null, up = false;                         /* up: connected, and signed in */
let wait = 1000, again = null, ids = 0, word = 0;  /* word: when the last one came */
const asked = new Map();                           /* what was asked and is not answered yet */

const sendRaw = (m) => { if (ws && ws.readyState === 1) ws.send(typeof m === 'string' || m instanceof Uint8Array ? m : JSON.stringify(m)); };
function ask(m, ms = 8000) {
  return new Promise((done) => {
    if (!ws || ws.readyState !== 1) { done({ ok: false, error: 'there is no connection to the hotspot' }); return; }
    const id = 'app' + (++ids), t = setTimeout(() => { asked.delete(id); done({ ok: false, error: 'timeout' }); }, ms);
    asked.set(id, (r) => { clearTimeout(t); asked.delete(id); done(r); });
    sendRaw({ id, ...m });
  });
}
const cmd = (name, args) => ask({ cmd: name, ...args });
const AWAY = 'the unit did not answer';
/* A phone goes from one network to another, and nobody tells the socket. No answer within ms: it is gone. */
function alive(ms) {
  const s = ws, now = performance.now();
  if (!s || s.readyState !== 1) return;
  sendRaw({ type: 'ping' });
  setTimeout(() => { if (s === ws && word < now) lost(); }, ms);
}
function lost() {
  const s = ws;
  ws = null; down();
  if (s) s.close();
  connect();
}

/* ---- where this page is from ---- */
const own = { cache: 'no-store', credentials: 'same-origin' };
const post = (path, fields) => fetch(path, { ...own, method: 'POST', redirect: 'manual', body: new URLSearchParams(fields) });
const channelOf = (r) => ({ rx: r.rx_hz, tx: r.tx_hz, wide: r.wide });
const limitsOf = (r) => r.min_hz <= r.max_hz ? [r.min_hz, r.max_hz] : null;

const card = {
  dash: '/dashboard/', token: '', tone: 'off',
  url: () => location.origin.replace(/^http/, 'ws') + '/dashboard/ws',
  passName: 'Setup code',
  why: 'The setup code of this unit is asked for here, as on the dashboard. It is in SMARTSPOT-ACCESS.txt on the SD card.',
  signedIn: () => fetch('/dashboard/session', own).then((r) => r.status === 204),
  enter: () => Promise.resolve(true),
  signIn(_user, code) {
    return post('/app/signin', { code }).then((r) => r.json()).then((m) => { this.token = m.token || ''; return m.ok ? '' : m.error; }, () => AWAY);
  },
  async signOut() { if (!this.token) await this.radio(); await post('/logout', { token: this.token }).catch(() => {}); this.token = ''; },
  radio() {                                        /* the channel, and what it may be set to */
    return fetch('/dashboard/radio', own).then((r) => { if (r.status === 401) { signedOut(); return { ok: false }; } return r.json(); }).then((m) => {
      if (!m.ok || !m.radio) return { ok: false, error: m.error || 'try again in a moment' };
      this.token = m.token; this.tone = m.radio.tx_tone;
      return { ok: true, on: channelOf(m.radio), lim: limitsOf(m.radio), band: m.radio.band, own: m.radio.own_limits };
    }).catch(() => ({ ok: false, error: AWAY }));
  },
  send(op, data, last) {
    return post('/dashboard/radio', { token: this.token, op, data: JSON.stringify(data) }).then((r) => {
      if (r.status !== 401 && r.status !== 403) return r.json();
      if (last) { signedOut(); return { ok: false, error: 'you are signed out' }; }
      return this.radio().then((got) => got.ok ? this.send(op, data, true) : got);      /* signed in anew elsewhere in this browser: another token */
    }).catch(() => ({ ok: false, error: AWAY }));
  },
  ticket(op) { return this.send(op, {}).then((m) => m.ok ? { ok: true, args: { ticket: m.id } } : m); },
  async set(c) {
    const now = await this.radio();                /* the tone goes with a channel, and can be another one meanwhile */
    if (!now.ok) return now;
    const m = await this.send('channel', { rx: DIAL.mhz(c.rx), tx: DIAL.mhz(c.tx), wide: c.wide, tone: this.tone });
    if (!m.ok) return m;
    return { ok: true, said: m.changed === false ? 'No changes: the radio has it so already.' : 'The radio is on the new channel, and keeps it.' +
      (m.read_back === false ? ' This module took it, but cannot be read back to make sure.' : '') +
      (m.output_followed === false ? ' The output level for this bandwidth could not be set.' : '') };
  },
};

const daemon = {
  dash: '/',
  url: () => location.origin.replace(/^http/, 'ws') + '/',
  passName: 'Password',
  why: 'The login of the hotspot, as on the dashboard: [control] username and password in its configuration.',
  signedIn: () => Promise.resolve(true),           /* the socket is open to anybody, and the login goes over it */
  enter() {
    let was = null;
    try { was = JSON.parse(sessionStorage.getItem('ah_auth')); } catch (_) {}
    return was ? this.signIn(was.user, was.pass).then((no) => !no) : Promise.resolve(false);
  },
  signIn(user, pass) {
    return ask({ type: 'auth', user, pass }).then((r) => {
      if (r.ok) sessionStorage.setItem('ah_auth', JSON.stringify({ user, pass })); else sessionStorage.removeItem('ah_auth');
      return r.ok ? '' : r.error || 'login failed';
    });
  },
  signOut() { sessionStorage.removeItem('ah_auth'); return Promise.resolve(); },
  radio() {
    return cmd('get_config', { section: 'radio' }).then((r) => {
      const c = r.ok && r.result.radio, s = S && S.radio;
      if (!c || !s) return { ok: false, error: r.error || 'it has no radio' };
      return { ok: true, on: { rx: s.freq_hz, tx: s.freq_tx_hz, wide: s.bandwidth === 'wide' }, lim: limitsOf(c), band: s.freq_hz < 3e8 ? 'vhf' : 'uhf', own: c.own_limits };
    });
  },
  ticket: () => Promise.resolve({ ok: true, args: {} }),
  async set(c, was) {
    const sets = [['freq_rx', DIAL.mhz(c.rx), c.rx !== was.rx], ['freq_tx', DIAL.mhz(c.tx), c.tx !== was.tx], ['bandwidth', c.wide ? 'wide' : 'narrow', c.wide !== was.wide]];
    for (const [key, value, other] of sets) {
      const r = other ? await cmd('set_config', { section: 'radio', key, value }) : { ok: true };
      if (!r.ok) { sendRaw({ id: 'look', cmd: 'get_state' }); return r; }      /* (one of them can be changed already) */
    }
    return { ok: true, said: 'Saved. It needs a Restart (System panel) to take effect.' };
  },
};

/* ---- signing in, and the connection ---- */
function show(what) {
  $('signin').hidden = what !== 'signin';
  $('work').hidden = $('foot').hidden = what !== 'work';
}
function conn(t, how) { text('connText', t); $('dot').className = 'dot ' + (how || ''); }

function signIn() {
  show('signin');
  $('userRow').hidden = host !== daemon;
  text('passName', host.passName); text('signWhy', host.why);
  conn(host === daemon ? 'connected' : 'not signed in', '');
}
function signedOut() {                             /* the session is over: here, or on the unit */
  down();
  const s = ws; ws = null;
  if (s) s.close();
  clearTimeout(again);
  if (host === daemon) connect(); else signIn();
}
$('form').onsubmit = (e) => {
  e.preventDefault();
  said('signSaid', 'signing in\u2026'); $('signGo').disabled = true;
  host.signIn($('user').value.trim(), $('pass').value).then((no) => {
    $('signGo').disabled = false;
    said('signSaid', no, true);
    if (no) return;
    $('pass').value = '';
    if (host === daemon) enter(); else connect();
  });
};
$('out').onclick = () => host.signOut().then(signedOut);

function later() {
  conn('no connection: trying again', 'bad');
  clearTimeout(again);
  again = setTimeout(connect, wait);
  wait = Math.min(wait * 2, 15000);
}
/* Who gave out this page? The setup pages know whether somebody is signed in; the hotspot program has no such address. */
function look() {
  if (host) return Promise.resolve(true);
  return fetch('/dashboard/session', own).then((r) => { host = r.status === 204 || r.status === 401 ? card : r.status === 404 ? daemon : null; return !!host; });
}
function connect() {
  clearTimeout(again); again = null;
  look().then((known) => known && host.signedIn().then((yes) => { if (yes) open(); else signIn(); return true; })).then((ok) => { if (!ok) later(); }, later);
}
function open() {
  if (ws) return;
  $('dash').href = host.dash;
  const s = ws = new WebSocket(host.url());
  s.binaryType = 'arraybuffer';
  s.onopen = () => { if (s === ws) enter(); };
  s.onmessage = (e) => {
    if (s !== ws) return;
    word = performance.now();
    if (typeof e.data !== 'string') { heard(e.data); return; }
    let m = null;
    try { m = JSON.parse(e.data); } catch (_) { return; }
    if (m.id && asked.has(m.id)) asked.get(m.id)(m); else event(m.result && m.id === 'look' ? { ...m.result, type: 'state' } : m);
  };
  s.onclose = () => { if (s !== ws) return; ws = null; down(); later(); };
}
function enter() {
  const s = ws;
  host.enter().then((ok) => {
    if (s !== ws) return;
    if (!ok) { signIn(); return; }
    up = true; wait = 1000;
    show('work'); conn('connected', 'ok');
    channel(); session();
  });
}
function down() {                                  /* nothing stays here as if it were so now */
  up = false; talkIn = 0; stream = -1; S = talker = facts = null; picked = -1;
  asked.forEach((done) => done({ ok: false, error: 'the connection was lost' }));
  clearTimeout(channelAgain); clearTimeout(soundAgain); tuner.has(null, null); said('chanSaid', '');
  if (ears) ears.hush();
  key.ready(false, 'No connection'); links();
}

/* ---- the state of the hotspot ---- */
let S = null, talker = null;
function event(m) {
  switch (m.type) {
    case 'ping': sendRaw({ type: 'pong' }); break;
    case 'hello': text('callsign', (m.node && m.node.callsign) || ''); break;
    case 'state': {
      S = m; talker = m.talker || null;
      const r = m.radio, on = tuner.on;
      if (up && r && on && (r.freq_hz !== on.rx || r.freq_tx_hz !== on.tx || (r.bandwidth === 'wide') !== on.wide)) channel();      /* another hand set it */
      links(); break;
    }
    case 'select': case 'follow': case 'revert':
      if (S) { Object.assign(S.engine.selected, { slot: m.slot, network: m.network, target: m.target }); links(); }
      break;
    case 'link':
      if (S) { S.links.filter((l) => l.slot === m.slot).forEach((l) => { l.connected = m.connected; }); links(); }
      break;
    case 'talker': talker = m.active ? m : null; links(); break;
    case 'ptt': if (m.session === talkIn) key.event(m); break;
    case 'listen': if (m.on === false && m.stream === stream) { stream = -1; silent(m.why); } break;
  }
}

/* ---- the channel ---- */
let which = 'rx', facts = null, channelAgain = null;
const knob = new DIAL.Knob();
const tuner = new DIAL.Tuner({ send: (c) => host.set(c, tuner.on), show: dialShow });

function channel() {
  clearTimeout(channelAgain); channelAgain = null;
  const s = ws;
  host.radio().then((r) => {
    if (s !== ws || !up) return;
    facts = r.ok ? r : null;
    tuner.has(r.ok ? r.on : null, r.ok ? r.lim : null);
    if (!r.ok) { said('chanSaid', 'The radio could not be read: ' + (r.error || AWAY) + '.', true); channelAgain = setTimeout(channel, 3000); }
  });
}
function dialShow() {
  const c = tuner.at, split = tuner.split, lim = c && DIAL.bounds(tuner.lim), d = $('dial');
  if (c && !split) which = 'rx';                   /* (while nothing is known of it, what was chosen stays chosen) */
  if (!tuner.held) delete d.dataset.held;
  $('channel').classList.toggle('split', split); $('channel').classList.toggle('unsent', !!tuner.to);
  $('readTx').hidden = !split;
  text('capRx', split ? 'RX' : 'RX / TX');
  text('mhzRx', c ? DIAL.mhz(c.rx) : '\u2014'); text('mhzTx', c ? DIAL.mhz(c.tx) : '\u2014');
  [['readRx', 'rx'], ['readTx', 'tx']].forEach(([id, k]) => { $(id).classList.toggle('on', which === k); $(id).setAttribute('aria-pressed', String(which === k)); });
  d.setAttribute('aria-disabled', String(tuner.fixed));
  d.setAttribute('aria-label', split ? (which === 'rx' ? 'Receive frequency' : 'Transmit frequency') : 'Frequency');
  if (c) {
    d.setAttribute('aria-valuemin', String((lim ? lim[0] : c[which]) / 1e6)); d.setAttribute('aria-valuemax', String((lim ? lim[1] : c[which]) / 1e6));
    d.setAttribute('aria-valuenow', String(c[which] / 1e6)); d.setAttribute('aria-valuetext', DIAL.mhz(c[which]) + ' MHz');
    $('width').value = c.wide ? 'wide' : 'narrow';
  }
  $('knob').setAttribute('transform', `rotate(${knob.angle.toFixed(1)})`);
  $('width').disabled = tuner.fixed;
  const B = facts && facts.band.toUpperCase();
  if (facts) {
    const now = tuner.busy ? 'Setting the radio\u2026' : tuner.said || (tuner.to ? 'It is set when the dial rests.' : tuner.lock);
    said('chanSaid', now || (!lim ? `The limits in this unit\u2019s configuration leave no frequency to set in ${B}.` :
      `${B} may be set from ${DIAL.mhz(facts.lim[0])} to ${DIAL.mhz(facts.lim[1])} MHz, ${facts.own ? 'the limits in this unit\u2019s configuration' : 'the amateur band'}.`), tuner.failed);
    $('chanSaid').classList.toggle('quiet', !now);
  }
  $('chanAsk').hidden = !tuner.failed;
}
function clicks(n) { if (tuner.turn(which, n)) { knob.click(n); dialShow(); } }
$('readRx').onclick = () => { which = 'rx'; dialShow(); };
$('readTx').onclick = () => { which = 'tx'; dialShow(); };
$('width').onchange = () => tuner.width($('width').value === 'wide');
$('chanAgain').onclick = () => tuner.go();
$('chanBack').onclick = () => tuner.back();
{
  const d = $('dial'), svg = 'http://www.w3.org/2000/svg';
  let finger = null, rolled = 0;
  for (let a = 0; a < 360; a += DIAL.NOTCH) {
    const l = document.createElementNS(svg, 'line');
    l.setAttribute('y1', '-93'); l.setAttribute('y2', a % 90 ? '-86' : '-82'); l.setAttribute('transform', `rotate(${a})`);
    $('notches').appendChild(l);
  }
  const at = (e) => { const b = d.getBoundingClientRect(); return [e.clientX - b.left - b.width / 2, e.clientY - b.top - b.height / 2, b.width / 2]; };
  d.onpointerdown = (e) => {
    if (finger !== null || e.button || tuner.fixed) return;
    finger = e.pointerId; d.setPointerCapture(finger); d.dataset.held = '1';
    knob.put(...at(e)); tuner.hold();
  };
  d.onpointermove = (e) => {
    if (e.pointerId !== finger || !tuner.held) return;
    const n = knob.move(...at(e));
    if (n) tuner.turn(which, n);
    dialShow();
  };
  d.onpointerup = d.onpointercancel = d.onlostpointercapture = (e) => {
    if (e.pointerId !== finger) return;
    finger = null; delete d.dataset.held;
    knob.lift(); tuner.release();
  };
  d.addEventListener('wheel', (e) => {
    if (tuner.fixed) return;
    e.preventDefault();
    rolled += e.deltaMode ? Math.sign(e.deltaY) * 60 : e.deltaY;      /* a notch of a wheel, or so much of a touchpad */
    const n = Math.trunc(rolled / 60);
    rolled -= n * 60;
    if (n) clicks(-n);
  }, { passive: false });
  d.onkeydown = (e) => {
    const n = { ArrowUp: 1, ArrowRight: 1, ArrowDown: -1, ArrowLeft: -1, PageUp: 10, PageDown: -10 }[e.key];
    if (!n || tuner.fixed) return;
    e.preventDefault(); clicks(n);
  };
  DIAL.STEPS.forEach((hz) => {
    const l = document.createElement('label'), i = document.createElement('input'), s = document.createElement('span');
    i.type = 'radio'; i.name = 'step'; i.value = String(hz); i.checked = hz === tuner.step;
    i.onchange = () => { tuner.step = hz; };
    s.textContent = DIAL.step(hz);
    l.append(i, s); $('steps').appendChild(l);
  });
}

/* ---- the link and the talkgroup ---- */
let picked = -1;                                   /* the slot chosen in the list and not selected yet; -1: the list goes with the selection */
const drawn = {};
const redraw = (id, now, make) => { if (drawn[id] === now) return; drawn[id] = now; $(id).replaceChildren(...make()); };      /* what is pressed just now stays when nothing of it changed */
const NAMES = { reflector: 'SvxLink', svxlink: 'SvxLink', dstar: 'D-STAR', fusion: 'Fusion', brandmeister: 'BrandMeister', allstar: 'AllStar', echolink: 'EchoLink' };
const WHAT = { svxlink: 'Talkgroup', brandmeister: 'Talkgroup', allstar: 'Node', dstar: 'Module', echolink: 'Callsign or node', fusion: 'DG-ID' };
const letters = (l) => l && l.modules && l.modules.length ? l.modules.map((m) => [m.letter, m.code]) : Array.from({ length: 26 }, (_, i) => [String.fromCharCode(65 + i), i + 1]);
function title(l) {                                /* as the Links tab calls it: SvxLink 1, BrandMeister */
  const many = /^(reflector|svxlink|dstar|fusion)([2-9]|10)?$/.exec(l.link || '');
  const name = many ? `${NAMES[many[1]]} ${many[2] || 1}` : NAMES[l.network] || l.network;
  return name + (l.label ? ` \u00b7 ${l.label}` : '');
}
function place(network, target, l) {
  const mod = network === 'dstar' && letters(l).find(([, code]) => code === target);
  return mod ? `Module ${mod[0]}` : `${{ allstar: 'node', echolink: 'node', fusion: 'DG-ID', dstar: 'module' }[network] || 'TG'} ${target}`;
}
const who = (t) => t.alias || (t.callsign ? t.callsign + (t.name ? ` (${t.name})` : '') : t.dmr_id ? `DMR ID ${t.dmr_id}` : '');

function links() {
  const all = S ? S.links.filter((l) => l.slot >= 0) : [], sel = S ? S.engine.selected : {};
  const at = (slot) => all.find((l) => l.slot === slot);
  if (!at(picked)) picked = -1;
  const l = at(picked) || at(sel.slot) || all[0], here = at(sel.slot);
  text('sel', !S ? '\u2014' : sel.target ? `${here ? title(here) : sel.network} \u00b7 ${place(sel.network, sel.target, here)}` : 'Parked');
  const t = talker, on = t && at(t.slot);
  text('talker', !t ? '' : '\u25b6 ' + [who(t), t.slot === sel.slot && t.target === sel.target ? '' : `${on ? title(on) : t.network}${t.target ? ' ' + place(t.network, t.target, on) : ''}`].filter(Boolean).join(' \u00b7 '));

  const names = all.map((x) => [title(x) + (x.connected ? '' : ' (no connection)'), String(x.slot)]);
  redraw('link', JSON.stringify(names), () => names.map(([t, v]) => new Option(t, v)));
  if (l) $('link').value = String(l.slot);
  $('link').disabled = !l;
  const mod = !!l && l.network === 'dstar', many = l && /^(svxlink|brandmeister|allstar)$/.test(l.network) ? [...new Set([l.default_tg, ...(l.monitor || [])].filter(Boolean))] : [];
  text('pickName', l ? WHAT[l.network] || 'Target' : 'Talkgroup');
  $('target').hidden = mod; $('module').hidden = !mod;
  $('target').inputMode = l && l.network === 'echolink' ? 'text' : 'numeric';
  $('target').disabled = $('pickGo').disabled = !l; $('park').disabled = !S;
  if (mod) redraw('module', JSON.stringify(letters(l)), () => letters(l).map(([a]) => new Option(a, a)));
  const slot = l ? l.slot : -1, mine = slot === sel.slot ? sel.target : 0;
  redraw('chips', JSON.stringify([slot, mine, many]), () => many.map((tg) => {
    const b = document.createElement('button');
    b.type = 'button'; b.textContent = String(tg); b.className = tg === mine ? 'on' : ''; b.setAttribute('aria-pressed', String(tg === mine));
    b.onclick = () => pick('select', { slot, target: tg });
    return b;
  }));
}
function pick(name, args) {
  cmd(name, args).then((r) => {
    said('pickSaid', r.ok ? '' : `Not selected: ${r.error}.`, true);
    if (r.ok) { picked = -1; $('target').value = ''; links(); }
  });
}
$('link').onchange = () => { picked = +$('link').value; said('pickSaid', ''); links(); };
$('pick').onsubmit = (e) => {
  e.preventDefault();
  const l = S && S.links.find((x) => x.slot === +$('link').value), v = $('target').value.trim();
  if (!l) return;
  if (l.network === 'dstar') pick('module', { slot: l.slot, module: $('module').value });
  else if (/^\d{1,9}$/.test(v)) pick('select', { slot: l.slot, target: +v });
  else if (l.network === 'echolink' && v) pick('select', { slot: l.slot, call: v.toUpperCase() });
  else said('pickSaid', l.network === 'echolink' ? 'Give a callsign or a node number.' : 'Give a number.', true);
};
$('park').onclick = () => pick('park', {});

/* ---- to hear and to talk ---- */
const WHY = {                                      /* why it is listening only: on the button, and in full */
  insecure: ['Talking needs HTTPS', ''],
  'no encoder': ['Not with this browser', 'This browser cannot code speech as the hotspot takes it (Opus, with WebCodecs). Chrome and Edge can, Firefox on a computer, and Safari from version 26.'],
  'no microphone': ['Press to try the microphone again', 'No microphone was found.'],
  denied: ['Press to try the microphone again', 'The microphone is not allowed: allow it for this page in the browser.'],
};
let started = '', no = '';                         /* started: '', 'asking' for the microphone, or 'yes'; no: why nobody can talk here, one of WHY */
let ears = null, mic = null, muted = false;
let talkIn = 0, number = 0, came = 0, stream = -1; /* the session, and the frames of it each way; or, without Opus here, the stream of `listen` */
let trouble = '', soundAgain = null;               /* why there is no sound, for now */
let early = [], keyWas = '', noteOff = null;
const opus = () => SOUND.Ears.can();

const key = new PTT.Button({
  ptt: (on) => { if (!on) talk(null); return ask({ cmd: 'ptt', on }, 4000).then((r) => { if (r.error === 'timeout') lost(); return r; }); },
  mic: (on) => { if (!on) return mic ? mic.stop() : Promise.resolve(); early = []; mic.start(); return Promise.resolve(); },
  show: keyShow,
});
/* 20 ms of what is said; null: no more will come. Until the answer about the key is there, the last 100 ms are kept. */
function talk(packet) {
  if (packet) early.push(packet);
  if (key.asked) { if (early.length > 5) early.shift(); return; }
  if (key.mine && ws && ws.bufferedAmount < 8192) early.forEach((p) => sendRaw(SOUND.pack(talkIn, ++number, p)));      /* (more on its way than that is late already) */
  early = [];
}
function note(t) {
  text('pttNote', t);
  clearTimeout(noteOff);
  if (t) noteOff = setTimeout(() => { key.note = ''; text('pttNote', ''); }, 10000);
}
function keyShow() {
  const s = started === 'yes' ? key.state : started || 'start', b = $('ptt'), was = keyWas;
  keyWas = s;
  b.dataset.state = s;
  const [a, more] = s === 'start' ? (window.isSecureContext ? ['Start', 'Sound and microphone'] : ['Listen', WHY.insecure[0]]) :
    started === 'asking' ? ['One moment\u2026', 'The browser asks for the microphone'] : key.text;
  text('pttText', a);
  text('pttMore', s === 'talking' ? clock() : s === 'off' && up ? trouble || (no ? WHY[no][0] : '') : more);
  b.disabled = started === 'asking';
  const mine = s === 'asking' || s === 'talking' || s === 'ending';
  if (ears) ears.mute(muted || mine);              /* what was on its way when the button went down is not heard into the microphone */
  tuner.locked(mine ? 'Not while you talk.' : '');
  if (key.note && s !== 'refused' && key.note !== $('pttNote').textContent) note(key.note);
  else if (!key.note && mine) note('');
  if (navigator.vibrate && s !== was && (s === 'talking' || s === 'refused')) navigator.vibrate(s === 'talking' ? 40 : [60, 60, 60]);
}
const clock = () => { const s = Math.floor((Date.now() - key.since) / 1000); return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`; };
setInterval(() => { if (key.state === 'talking') text('pttMore', clock()); }, 500);

function why() {                                   /* what somebody has to know about the sound here */
  const s = $('soundSaid');
  $('mute').hidden = started !== 'yes';
  text('mute', muted ? 'Sound on' : 'Mute');
  s.textContent = no ? WHY[no][1] : started === 'yes' ? 'The microphone is open while this page is. Nothing of it is sent but while the button is held.' : '';
  if (window.isSecureContext) return;
  if (host !== card) { s.textContent = 'A browser gives the microphone, and lets a page be installed, on HTTPS only (or on the machine itself, at localhost).'; return; }
  const a = document.createElement('a');
  a.href = '/setup/'; a.textContent = 'System page';
  s.replaceChildren('A browser gives the microphone, and lets a page be installed, on HTTPS only. Switch on Private HTTPS on the ', a, ', and open this page at that address.');
}
async function start() {                           /* on a press: a browser gives no sound and no microphone without one */
  const Sound = window.AudioContext || window.webkitAudioContext;
  if (!Sound) { note('This browser has no sound for a page.'); return; }
  started = 'asking'; note(''); keyShow();
  if (!ears) ears = new SOUND.Ears(new Sound());
  ears.ctx.resume().catch(() => {});
  no = opus() ? SOUND.Mic.not() : window.isSecureContext ? 'no encoder' : 'insecure';
  if (!no && !mic) {
    const m = new SOUND.Mic(ears.ctx, { packet: talk, level: (v) => { $('level').style.transform = `scaleX(${v > 0 ? Math.max(0, Math.min(1, 1 + Math.log10(v) / 2.5)) : 0})`; },
                                        gone: () => { mic = null; no = 'no microphone'; key.ready(false, 'Listening only'); why(); } });
    try { await m.open(); mic = m; } catch (e) { no = WHY[e.message] ? e.message : 'no microphone'; }
  }
  started = 'yes';
  why(); keyShow(); session();
}
/* A session to hear and talk in (docs/API.md 7.2); in a browser that has no Opus the samples, to hear only (7.1). */
async function session() {
  const s = ws, name = opus() ? 'remote' : 'listen';
  if (!up || started !== 'yes') return;
  clearTimeout(soundAgain);
  if (!talkIn && stream < 0) {
    const t = await host.ticket(name);
    const r = t.ok && s === ws ? await cmd(name, { on: true, ...(opus() ? {} : { src: 'auto' }), ...t.args }) : t;
    if (s !== ws) return;
    if (!r.ok) { silent(r.error); return; }
    if (opus()) { talkIn = r.result.session; number = came = 0; } else stream = r.result.stream;
  }
  trouble = '';
  key.ready(!!talkIn && !!mic, 'Listening only');
}
function silent(reason) {                          /* it is tried again by itself */
  trouble = reason;
  key.ready(false, 'No sound');
  clearTimeout(soundAgain); soundAgain = setTimeout(session, 5000);
}
function heard(buf) {
  const f = SOUND.unpack(buf);
  if (f) {
    if (f.session !== talkIn) return;
    if (++came % 10 === 0) sendRaw({ cmd: 'heard', session: talkIn, seq: f.seq });
    if (ears) ears.packet(f.flags, f.opus);
    return;
  }
  const v = new DataView(buf), n = (buf.byteLength - 8) >> 1;
  if (n < 1 || v.getUint8(0) !== 1 || v.getUint16(2, true) !== stream) return;
  sendRaw({ cmd: 'heard', stream, n: v.getUint32(4, true) });
  if (ears) ears.play(Float32Array.from({ length: n }, (_, i) => v.getInt16(8 + 2 * i, true) / 32768), SOUND.RATE, 'pcm');
}
{
  const b = $('ptt');
  let finger = null, space = false;
  const first = () => started !== 'yes' || no === 'denied' || no === 'no microphone';      /* it is not a PTT yet */
  const release = () => { finger = null; space = false; key.release(); };
  const gone = () => { finger = null; space = false; key.drop(); };
  b.onclick = () => { if (started !== 'asking' && first()) start(); };
  b.oncontextmenu = (e) => e.preventDefault();     /* a finger that stays is no question about the button */
  b.onpointerdown = (e) => {
    if (finger !== null || e.button || started !== 'yes') return;
    finger = e.pointerId; b.setPointerCapture(finger);
    ears.ctx.resume().catch(() => {});
    key.press();
  };
  b.onpointerup = b.onpointercancel = b.onlostpointercapture = (e) => { if (e.pointerId === finger) release(); };
  /* the space bar, where it has nothing else to do */
  const free = (e) => e.code === 'Space' && !first() && !(e.target.closest && e.target.closest('input, select, a, button:not(#ptt)'));
  document.addEventListener('keydown', (e) => { if (!free(e)) return; e.preventDefault(); if (!e.repeat && !space) { space = true; key.press(); } });
  document.addEventListener('keyup', (e) => { if (e.code !== 'Space' || !space) return; e.preventDefault(); release(); });
  /* nobody holds a button of a page that is not there */
  window.addEventListener('blur', release);
  window.addEventListener('pagehide', gone);
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) { gone(); return; }
    if (ears) ears.ctx.resume().catch(() => {});
    if (!ws && again) connect(); else alive(3000);
  });
  window.addEventListener('online', () => { if (!ws && again) connect(); else alive(3000); });
  setInterval(() => alive(10000), 25000);
}
$('mute').onclick = () => { muted = !muted; why(); keyShow(); };

/* ---- to have it on the home screen or the desktop ---- */
let offer = null;
window.addEventListener('beforeinstallprompt', (e) => { e.preventDefault(); offer = e; $('install').hidden = false; });
window.addEventListener('appinstalled', () => { $('install').hidden = true; });
$('install').onclick = () => { const o = offer; offer = null; $('install').hidden = true; if (o) o.prompt(); };
$('keep').hidden = navigator.standalone !== false;           /* an iPhone or an iPad, in its browser: there it goes by hand */
if (navigator.serviceWorker) navigator.serviceWorker.register('sw.js').catch(() => {});

keyShow(); links(); connect();
})();
