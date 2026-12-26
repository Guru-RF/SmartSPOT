'use strict';
/* /app/: a phone or a computer in the place of a handheld. Its operator hears the radio and the network, and while the key is
   down the microphone goes to the selected link, and not out on the radio. Here is the page: who is signed in, the connection,
   and what is shown and pressed. The key is ptt.js, the sound sound.js. It works the hotspot as any other program can
   (docs/API.md, section 7.2), and it is no way to tune it: no channel, frequency or bandwidth is sent from here, and the
   hotspot stays on the channel of the Radio tab.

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
  down(); ws = null;                               /* try key-up while the socket still appears open */
  if (s) s.close();
  connect();
}

/* ---- where this page is from ---- */
const own = { cache: 'no-store', credentials: 'same-origin' };
const post = (path, fields) => fetch(path, { ...own, method: 'POST', redirect: 'manual', body: new URLSearchParams(fields) });

const card = {
  token: '',
  url: () => location.origin.replace(/^http/, 'ws') + '/dashboard/ws',
  passName: 'Setup code',
  why: 'The setup code of this unit is asked for here, as on the dashboard. It is in SMARTSPOT-ACCESS.txt on the SD card.',
  signedIn: () => fetch('/dashboard/session', own).then((r) => r.status === 204),
  enter() { this.renew(); return Promise.resolve(true); },
  signIn(_user, code) {
    return post('/app/signin', { code }).then((r) => r.json()).then((m) => { this.token = m.token || ''; return m.ok ? '' : m.error; }, () => AWAY);
  },
  async signOut() { if (!this.token) await this.renew(); await post('/logout', { token: this.token }).catch(() => {}); this.token = ''; },
  renew() {                                        /* the token that a form of this session is sent with. The radio's settings come with it: they are nothing to this page */
    return fetch('/dashboard/radio', own).then((r) => { if (r.status === 401) { signedOut(); return { ok: false }; } return r.json(); }).then((m) => {
      if (!m.ok) return { ok: false, error: m.error || 'try again in a moment' };
      this.token = m.token;
      return { ok: true };
    }).catch(() => ({ ok: false, error: AWAY }));
  },
  ticket(op, last) {                               /* leave for one session, `remote` or `listen`: a number that is good once */
    return post('/dashboard/radio', { token: this.token, op, data: '{}' }).then((r) => {
      if (r.status !== 401 && r.status !== 403) return r.json().then((m) => m.ok ? { ok: true, args: { ticket: m.id } } : m);
      if (last) { signedOut(); return { ok: false, error: 'you are signed out' }; }
      return this.renew().then((got) => got.ok ? this.ticket(op, true) : got);      /* signed in anew elsewhere in this browser: another token */
    }).catch(() => ({ ok: false, error: AWAY }));
  },
};

const daemon = {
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
  ticket: () => Promise.resolve({ ok: true, args: {} }),
};

/* ---- signing in, and the connection ---- */
function show(what) {
  $('signin').hidden = what !== 'signin';
  $('monitor').hidden = $('work').hidden = $('foot').hidden = what !== 'work';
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
$('out').onclick = () => {
  up = false;
  gone();                                          /* before waiting for the logout request */
  host.signOut().then(signedOut);
};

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
  const s = ws = new WebSocket(host.url());
  s.binaryType = 'arraybuffer';
  s.onopen = () => { if (s === ws) enter(); };
  s.onmessage = (e) => {
    if (s !== ws) return;
    word = performance.now();
    if (typeof e.data !== 'string') { heard(e.data); return; }
    let m = null;
    try { m = JSON.parse(e.data); } catch (_) { return; }
    if (m.id && asked.has(m.id)) asked.get(m.id)(m); else event(m);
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
    links(); loadButtons(); askMeter(); session();
  });
}
function down() {                                  /* nothing stays here as if it were so now */
  up = false; gone();
  talkIn = 0; stream = -1; S = talker = buttons = null; picked = -1; operator = false;
  asked.forEach((done) => done({ ok: false, error: 'the connection was lost' }));
  clearTimeout(soundAgain);
  if (ears) ears.hush();
  key.ready(false, 'No connection'); links(); signal(); stopMeter();
}

/* ---- the state of the hotspot ---- */
let S = null, talker = null;
function event(m) {
  switch (m.type) {
    case 'ping': sendRaw({ type: 'pong' }); break;
    case 'hello': text('callsign', (m.node && m.node.callsign) || ''); break;
    case 'state': S = m; talker = m.talker || null; links(); signal(); break;
    case 'tx': case 'rssi':
      if (S && S.radio) {
        if (m.type === 'tx') S.radio.cos_open = m.cos_open;
        if (!m.cos_open) S.radio.rssi = -1;
        else if (m.type === 'rssi' && S.radio.cos_open) S.radio.rssi = m.rssi;
        signal();
      }
      break;
    case 'meter': receiveMeter(m); break;
    case 'lock':
      if (S && (m.kind === 'soft' || m.kind === 'hard')) {
        const sel = S.engine.selected, l = S.links.find((x) => x.slot === m.slot);
        if (m.on && l) Object.assign(sel, { slot: m.slot, network: l.network, target: m.target });
        sel.locked = m.on; sel.hard_locked = m.on && m.kind === 'hard';
        links();
      }
      break;
    case 'select': case 'follow': case 'revert':
      if (S) {
        const sel = S.engine.selected;
        Object.assign(sel, { slot: m.slot, network: m.network, target: m.target });
        if (m.type === 'select') { sel.locked = m.locked; if (!m.locked) sel.hard_locked = false; }
        links();
      }
      break;
    case 'link':
      if (S) { S.links.filter((l) => l.slot === m.slot).forEach((l) => { l.connected = m.connected; }); links(); }
      break;
    case 'talker': talker = m.active ? m : null; links(); break;
    case 'ptt': if (m.session === talkIn) { operator = m.owner === 'remote'; key.event(m); } break;
    case 'listen': if (m.on === false && m.stream === stream) { stream = -1; silent(m.why); } break;
  }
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
  for (const [id, on] of [['lock', sel.locked], ['excl', sel.hard_locked]]) {
    $(id).disabled = !up || !S;
    $(id).classList.toggle('on', !!on);
    $(id).setAttribute('aria-pressed', String(!!on));
  }
  shortcuts();
  channel = sel.target ? place(sel.network, sel.target, here) : '';
  text('sel', !S ? '\u2014' : channel ? `${here ? title(here) : sel.network} \u00b7 ${channel}` : 'Parked');
  meterOf();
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
  if (!up || !S) return;
  return cmd(name, args).then((r) => {
    said('pickSaid', r.ok ? '' : `Not selected: ${r.error}.`, true);
    if (r.ok) { picked = -1; $('target').value = ''; links(); }
    return r;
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
function lock(args) {
  if (up && S) cmd('lock', args).then((r) => said('pickSaid', r.ok ? '' : r.error, true));
}
$('lock').onclick = () => lock({});
$('excl').onclick = () => lock({ kind: 'hard' });

/* The card keeps the buttons. Only the running link with the same destination can give one its slot. */
let buttons = null, pressing = false;
async function loadButtons() {
  if (host !== card || !up) return;
  const s = ws;
  try {
    const r = await fetch('/dashboard/buttons', own);
    if (r.status === 401 && s === ws) { signedOut(); return; }
    const m = await r.json();
    if (s !== ws || !up || !m.ok || !Array.isArray(m.buttons)) return;
    buttons = m; delete drawn.shortcuts;
    shortcuts();
  } catch (_) { /* the link and the talkgroup still work without these */ }
}
function shortcut(b) {
  const sel = S ? S.engine.selected : {};
  const l = S && b.link && b.dest && S.links.find((x) => x.slot >= 0 && x.link === b.link && x.dest === b.dest);
  const usable = b.by === 'number' && (b.call || Number.isInteger(b.target));
  const why = b.why || (!usable ? 'Choose a new target' : !l ? 'Link unavailable' : '');
  const suppressed = !why && (sel.locked || sel.hard_locked) && l.slot !== sel.slot;
  const current = !why && !b.call && l.slot === sel.slot && b.target === sel.target;
  const saved = (buttons.links || []).find((x) => x.section === b.section);
  const link = title({ link: b.section || b.link, network: b.kind, label: saved ? saved.name : l && l.label });
  const target = b.call || place(b.kind, b.target, l);
  const to = link + ' · ' + (b.name ? `${b.name} (${target})` : target);
  return { b, to, current, suppressed, why: why || (suppressed ? 'Locked' : ''), slot: l && l.slot };
}
function shortcuts() {
  const rows = buttons ? buttons.buttons.map(shortcut) : [];
  $('shortcuts').hidden = !rows.length;
  redraw('shortcuts', JSON.stringify(rows), () => rows.map(({ b, to, current, suppressed, why }) => {
    const e = document.createElement('button'), dest = document.createElement('span');
    e.type = 'button'; e.disabled = !!why;
    e.className = 'shortcut' + (current ? ' current' : '') + (suppressed ? ' suppressed' : '');
    e.setAttribute('aria-pressed', String(current));
    e.textContent = b.title; dest.textContent = to; e.append(dest);
    if (why) { const w = document.createElement('span'); w.className = 'why'; w.textContent = why; e.append(w); }
    e.onclick = async () => {
      if (!up || !buttons || !buttons.buttons.includes(b) || pressing || e.disabled) return;
      const n = shortcut(b);
      if (n.why) return;
      pressing = true;
      const r = await pick('select', { slot: n.slot, link: b.link, dest: b.dest, ...(b.call ? { call: b.call } : { target: b.target }) });
      pressing = false;
      if (!r.ok) loadButtons();
    };
    return e;
  }));
}

/* ---- radio signal strength, received audio and the local microphone ---- */
const segments = Array.from({ length: 15 }, () => document.createElement('span'));
$('smeter').replaceChildren(...segments);
function signal() {
  const r = (S && S.radio) || {}, v = r.rssi;
  const ext = r.smeter_notenna2 === false;
  const lo = ext ? 79 : r.smeter_rssi_lo ?? 79, hi = ext ? 100 : r.smeter_rssi_hi ?? 100;
  const live = r.cos_open && Number.isInteger(v) && v >= 0 && v <= 255;
  /* The high calibration point is S9+40 on the dummy load and S9+60 on the external antenna. */
  const scaled = live && hi > lo ? Math.round(1 + (v - lo) / (hi - lo) * (ext ? 14 : 12)) : 0;
  const n = Math.max(live && ext ? 1 : 0, Math.min(15, scaled));
  segments.forEach((s, i) => s.classList.toggle('on', i < n));
  text('smeterVal', live ? (n <= 9 ? 'S' + n : 'S9+' + (n - 9) * 10) + ' · ' + v : '—');
}
/* What the level and the spectrum are of: the microphone while this page talks, the radio while that has a carrier, and else
   the selected channel, as it is played here. Parked it is nothing: a receiver without a carrier has only its noise. */
const MIC = 'Mic', RX = 'RX';
let talking = false, carrier = false, channel = '', shown = '';      /* channel: the selected one, '' when parked; shown: one of the three, or '' */
let operator = false;                             /* somebody at a page like this has the key: that is told as a carrier too, and the receiver has none */
function meterOf() {
  const now = talking ? MIC : carrier ? RX : channel;
  if (now === shown) return;
  shown = now;
  text('audSide', shown || RX);
  audio();                                        /* never carry readings across the change of source */
}
/* The subscription lasts five seconds. The echoed clock lets us discard a delayed reading
   and count only the rest of its lifetime after it arrives. */
let renewMeter = null, stale = null;
const FRESH = 1000;
function askMeter() {
  clearTimeout(renewMeter);
  if (!up || document.hidden) return;
  sendRaw({ id: 'meter', cmd: 'meter', t: Math.round(performance.now()) });
  renewMeter = setTimeout(askMeter, 2000);
}
function stopMeter() {
  clearTimeout(renewMeter);
  carrier = false; meterOf();
  audio();
}
function receiveMeter(m) {
  if (!up || document.hidden) return;
  const age = Math.max(0, performance.now() - m.t - m.dt);
  if (!(age < FRESH)) return;
  carrier = !!m.in && m.in.state === 'ok' && !!m.in.carrier && !operator;
  meterOf();
  if (shown === RX) audio(m.in, m.rate, FRESH - age);
}
let bars = [];
function audio(side, rate, lifetime = FRESH) {
  clearTimeout(stale);
  const valid = (v) => Number.isFinite(v) && v >= -120 && v <= 0;
  const db = side && side.rms_db, live = valid(db);
  text('audRead', (live ? String(Math.round(db)).replace('-', '−') : '—') + ' dBFS');
  $('audRms').style.width = (live ? Math.max(0, 1 + db / 60) * 100 : 0) + '%';
  const bins = side && side.bands;
  const bands = Number.isFinite(rate) && rate > 0 && Array.isArray(bins) && bins.length <= 256 && bins.every(valid) ? bins : [];
  /* The plot spans 8 kHz even on a 44.1 or 48 kHz microphone. Clip the last partial bin at the right edge. */
  const binHz = bands.length ? rate / (2 * bands.length) : 0;
  const count = binHz ? Math.min(bands.length, Math.ceil(8000 / binHz)) : 0;
  if (bars.length !== count) {
    bars = Array.from({ length: count }, () => document.createElement('span'));
    $('bands').replaceChildren(...bars);
  }
  $('bands').style.width = (count * binHz / 8000 * 100) + '%';
  bars.forEach((bar, i) => { bar.style.height = Math.max(0, 1 + bands[i] / 90) * 100 + '%'; });
  if (live || count) stale = setTimeout(audio, lifetime);
}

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

const MODE = 'smartspot.pttMode';
let toggle = false;
try { toggle = localStorage.getItem(MODE) === 'toggle'; } catch (_) {}
const key = new PTT.Button({
  toggle,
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
  text('pttMode', (key.toggle ? 'Toggle' : 'Hold') + (s === 'talking' ? (key.toggle ? ' · tap to stop' : ' · release to stop') : ' · ↔ swipe to switch'));
  text('pttMore', s === 'talking' ? clock() : s === 'off' && up ? trouble || (no ? WHY[no][0] : '') : more);
  b.disabled = started === 'asking';
  const mine = s === 'asking' || s === 'talking' || s === 'ending';
  talking = started === 'yes' && mine; meterOf();
  if (ears) ears.mute(muted || mine);              /* what was on its way when the button went down is not heard into the microphone */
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
  s.textContent = no ? WHY[no][1] : started === 'yes' ? 'The microphone stays open on this page. Audio is sent only while you transmit.' : '';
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
  if (!ears) ears = new SOUND.Ears(new Sound(), (reading, rate) => { if (channel && shown === channel && !document.hidden) audio(reading, rate); });
  ears.ctx.resume().catch(() => {});
  no = opus() ? SOUND.Mic.not() : window.isSecureContext ? 'no encoder' : 'insecure';
  if (!no && !mic) {
    const m = new SOUND.Mic(ears.ctx, {
      packet: talk,
      meter: (reading, rate) => { if (shown === MIC && !document.hidden) audio(reading, rate); },
      gone: () => { mic = null; no = 'no microphone'; gone(); key.ready(false, 'Listening only'); why(); },
    });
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
  if (ears) ears.play(Float32Array.from({ length: n }, (_, i) => v.getInt16(8 + 2 * i, true) / 32768), SOUND.RATE, 'pcm', v.getUint8(1) === 1);      /* 1: `out` */
}
let finger = null, space = false;
function gone() {
  if (finger) clearTimeout(finger.timer);
  finger = null; space = false; key.drop();
}
{
  const b = $('ptt');
  let swiped = false;
  const first = () => started !== 'yes' || no === 'denied' || no === 'no microphone';      /* it is not a PTT yet */
  const active = () => up && !document.hidden && key.can;
  b.onclick = () => { if (!swiped && up && started !== 'asking' && first()) start(); };
  b.oncontextmenu = (e) => e.preventDefault();     /* a finger that stays is no question about the button */
  /* A stationary press commits to hold after a short pause. Movement before then cancels the timer,
     even for a slow swipe. Once keyed, sliding a finger never changes mode. */
  b.onpointerdown = (e) => {
    if (finger || space || e.button || !up || document.hidden) return;
    swiped = false;
    b.setPointerCapture(e.pointerId);
    const f = finger = { id: e.pointerId, x: e.clientX, y: e.clientY, ready: active(), down: key.down };
    if (ears) ears.ctx.resume().catch(() => {});
    if (f.ready && !key.toggle) f.timer = setTimeout(() => {
      if (finger === f && active()) { f.held = true; key.press(); }
    }, 180);
  };
  b.onpointermove = (e) => {
    const f = finger;
    if (!f || f.id !== e.pointerId || f.held) return;
    const x = Math.abs(e.clientX - f.x), y = Math.abs(e.clientY - f.y);
    if (x > 12 || y > 12) { clearTimeout(f.timer); f.moved = true; }
    if (x >= 44 && x > 1.5 * y) swiped = true;
  };
  b.onpointerup = (e) => {
    const f = finger;
    if (!f || f.id !== e.pointerId) return;
    b.onpointermove(e);
    clearTimeout(f.timer); finger = null;
    if (f.held) key.release();
    else if (swiped) {
      key.switchMode();
      try { localStorage.setItem(MODE, key.toggle ? 'toggle' : 'hold'); } catch (_) {}
    } else if (key.toggle && f.ready && active() && !f.moved && f.down === key.down) key.press();
  };
  b.onpointercancel = b.onlostpointercapture = (e) => {
    if (!finger || finger.id !== e.pointerId) return;
    clearTimeout(finger.timer);
    if (finger.held) key.release();
    finger = null;
  };
  /* the space bar, where it has nothing else to do */
  const free = (e) => e.code === 'Space' && !first() && !(e.target.closest && e.target.closest('input, select, a, button:not(#ptt)'));
  document.addEventListener('keydown', (e) => {
    if (!free(e)) return;
    e.preventDefault();
    if (!e.repeat && !space && !finger && active()) { space = true; key.press(); }
  });
  document.addEventListener('keyup', (e) => {
    if (e.code !== 'Space' || !space) return;
    e.preventDefault(); space = false;
    if (!key.toggle) key.release();
  });
  /* nobody holds a button of a page that is not there */
  window.addEventListener('blur', gone);
  window.addEventListener('pagehide', () => { gone(); stopMeter(); });
  window.addEventListener('pageshow', (e) => { if (e.persisted) askMeter(); });
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) { gone(); stopMeter(); return; }
    askMeter();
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

keyShow(); links(); signal(); audio(); connect();
})();
