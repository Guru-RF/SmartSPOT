'use strict';
/* SmartSPOT control dashboard — talks the [control] JSON protocol (docs/API.md)
   to the daemon over the same-origin WebSocket: ws://<host>:9999/ when the daemon
   serves this page itself, <this origin>/dashboard/ws when the unit's setup pages
   serve it (image/README.md: signed in there, plain ws or wss as the page is).

   Behind the setup pages (PROXIED) there are two ways to be here:
     - not signed in (GUEST): to look only. No WebSocket: the page asks the unit for
       /dashboard/monitor, a small read model, every GUEST_POLL ms, and shows it. It
       has no controls, and the unit takes none from it whatever this script does.
     - signed in with the unit's setup code (and then the Links tab: LINKS below): the WebSocket, and the controls the
       hotspot gives without a login of its own.
   The hotspot's own username/password login is not used there at all: its form is
   taken out of the page, nothing is read from or kept in sessionStorage, no auth
   message is sent, and the System tab, which needs it, is not shown. */

const $ = (id) => document.getElementById(id);
const esc = (s) => String(s).replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const PROXIED = location.pathname.indexOf('/dashboard/') === 0;   /* behind the unit's setup pages */
/* A page with no host (opened as a file) tries the control port's default bind on this machine. */
const WS_URL = (location.protocol === 'https:' ? 'wss://' : 'ws://') + (location.host || '127.0.0.1:9999') + (PROXIED ? '/dashboard/ws' : '/');
const TOKEN = new URLSearchParams(location.search).get('token') || '';

let ws = null, S = null, backoff = 500, idc = 0, authed = false;
let linksExpanded = false;   /* Links panel: collapsed (active link only) by default */
let creds = null;
let GUEST = false;                                 /* behind the setup pages and not signed in: look only */
const GUEST_POLL = 1500;
if (!PROXIED) { try { creds = JSON.parse(sessionStorage.getItem('ah_auth') || 'null'); } catch (_) {} }
const pending = new Map();

if (PROXIED) {
  $('surfNav').hidden = false;                     /* Dashboard | System: only where there is a setup page */
  document.body.classList.add('portal');           /* no System tab: it needs the hotspot's own login */
  $('login').remove();                             /* ... and that login's form is not in this page */
  try { sessionStorage.removeItem('ah_auth'); } catch (_) {}   /* what an older page may have kept there */
}

/* ---- connection ---- */
function setConn(s) {
  $('connDot').className = 'dot ' + (s === 'connected' ? 'ok' : s === 'down' ? 'bad' : '');
  $('conn').textContent = s === 'connected' ? 'connected' : s === 'down' ? 'disconnected — retrying' : 'connecting…';
}
function connect() {
  setConn('connecting');
  ws = new WebSocket(WS_URL);
  ws.binaryType = 'arraybuffer';                         /* sound, and only while somebody listens: audBlock() */
  ws.onopen = () => {
    backoff = 500;
    if (PROXIED) return;                                 /* the setup code is the one sign-in there */
    if (creds) doLogin(creds.user, creds.pass, false);   /* re-elevate silently */
    else if (TOKEN) sendRaw({ id: 'auth0', type: 'auth', token: TOKEN });
  };
  ws.onmessage = (e) => { if (typeof e.data !== 'string') { audBlock(e.data); return; } let m; try { m = JSON.parse(e.data); } catch { return; } onMsg(m); };
  ws.onclose = () => {
    audLost(); airLost();
    if (PROXIED) { testStop(true); testHint.on = null; }
    setConn('down'); setAuthed(false);              /* the panel stays open; just re-connect */
    if (PROXIED)                                    /* signed out of the setup pages meanwhile? then their sign-in page */
      fetch('/dashboard/session', { cache: 'no-store', credentials: 'same-origin' })
        .then(r => { if (r.status === 401) linksGone(); }).catch(() => {});
    backoff = Math.min(backoff * 1.7, 10000); setTimeout(connect, backoff);
  };
  ws.onerror = () => { try { ws.close(); } catch (_) {} };
}
function sendRaw(o) { if (ws && ws.readyState === 1) ws.send(JSON.stringify(o)); }
function cmd(name, extra) {
  if (GUEST) return Promise.resolve({ ok: false, error: 'read-only' });   /* nothing to send it on, either */
  return new Promise((resolve) => {
    const id = 'c' + (++idc);
    pending.set(id, resolve);
    sendRaw(Object.assign({ id, cmd: name }, extra || {}));
    setTimeout(() => { if (pending.delete(id)) resolve({ ok: false, error: 'timeout' }); }, 4000);
  });
}
/* ---- a guest's Monitor: the unit's read model, asked again and again ---- */
let guestSeq = 0;
function guestDown(why) {
  $('connDot').className = 'dot bad';
  $('conn').textContent = (why || 'not available') + ' — retrying';
  airLost();
}
function guestPoll() {
  fetch('/dashboard/monitor', { cache: 'no-store', credentials: 'omit' })
    .then(r => r.json().then(m => [r.status, m]))
    .then(([status, m]) => {
      if (status !== 200 || !m || !m.ok || !m.state) { guestDown(m && typeof m.why === 'string' ? m.why : ''); return; }
      if (m.hello) onMsg(Object.assign({}, m.hello, { type: 'hello' }));
      if (m.seq < guestSeq) guestSeq = 0;              /* the unit's pages started again */
      (m.events || []).forEach(e => { if (e.seq > guestSeq) { guestSeq = e.seq; onMsg(e); } });
      airState(m.state); renderAll(); setConn('connected');
    })
    .catch(() => guestDown(''))
    .then(() => setTimeout(guestPoll, GUEST_POLL));
}
function guestStart() {
  GUEST = true;
  document.body.classList.add('guest');
  ['page-links'].forEach(id => $(id).remove());    /* the Links tab is for who is signed in: not in a guest's page at all */
  document.querySelectorAll('.tab[data-page=links]').forEach(t => t.remove());
  $('page-radio').remove();                        /* nor is the Radio tab */
  document.querySelector('.tab[data-page=radio]').remove();
  $('page-ctcss').remove();                        /* nor the CTCSS tab, which is for whom the Radio tab is */
  document.querySelector('.tab[data-page=ctcss]').remove();
  buttonsNone();                                   /* nor are the owner's buttons */
  $('navSign').hidden = false; $('guestNote').hidden = false;
  ['chipLock', 'chipHard', 'chipFollow'].forEach(id => {
    const c = $(id); c.classList.remove('clickable'); c.removeAttribute('role'); c.removeAttribute('tabindex'); c.removeAttribute('title');
  });
  $('btnListen').remove(); $('audSign').hidden = false;      /* ... nor listening: a guest sees the meter */
  setConn('connecting');
  guestPoll();
  audPoll();
}

function refresh() { cmd('get_state').then(r => { if (r.ok && r.result) { airState(r.result); renderAll(); } }); }

/* ---- what is on the air now ----
   Whether there is a carrier is said by what tells of the squelch itself (`tx`, the state, a reading of the sound, a guest's `now`). How strong it is
   is an answer of the radio module, which can be about a carrier that is gone meanwhile: without one there is no level, whatever is said. */
const AIR_GUEST = 3000;                            /* ms without a word of the unit: it is not there for this guest */
let airAt = performance.now();                     /* when it gave the last one */
function airNow(open, rssi) {
  if (!S || !S.radio) return;
  S.radio.cos_open = open === true;
  S.radio.rssi = S.radio.cos_open && Number.isInteger(rssi) && rssi >= 0 && rssi <= 255 ? rssi : -1;
}
function airState(state) {
  S = state; S._talker = S.talker || null; airAt = performance.now();
  if (S.radio) airNow(S.radio.cos_open, S.radio.rssi);
}
function airGuest(n) {                             /* comes with every reading of the meter, which is asked for more often than the state */
  if (!S || !n) return;
  airAt = performance.now();
  if (typeof n.state === 'string') S.engine.state = n.state;
  airNow(n.cos_open, n.rssi); renderNow();
}
function airLost() {                               /* nobody tells any more: nothing stays here as if it were so now */
  if (!S) return;
  S._talker = null; S.engine.state = '—';
  airNow(false); renderNow();
}
/* Where an over is: "svxlink TG 9990", or the network alone when it did not say for which. */
function airWhere(m) {
  if (!m.target) return m.network;
  const kind = DTMF_TARGET[m.network], L = S && (S.links || []).find(x => x.slot === m.slot);
  const mods = L && L.modules && L.modules.length ? L.modules.map(x => [x.letter, x.code]) : DSTAR_MODULES;
  const mod = kind === 'module' && mods.find(([, code]) => code === m.target);
  return `${m.network} ${kind && kind !== 'tg' ? kind : 'TG'} ${mod ? mod[0] : m.target}`;
}

/* ---- inbound dispatch ---- */
function onMsg(m) {
  if (m.type === 'ping') { sendRaw({ type: 'pong' }); return; }
  if (m.id === 'meter') { if (!m.ok) { audOff = true; audNone(null); } return; }      /* not here: an older hotspot program, no sound card */
  if (m.id && pending.has(m.id)) {
    const r = pending.get(m.id); pending.delete(m.id);
    if (!m.ok && !String(m.id).startsWith('auth')) flash(m.error || 'rejected');
    r(m); return;
  }
  switch (m.type) {
    case 'hello':
      $('callsign').textContent = (m.node && m.node.callsign) || '—';
      $('operator').textContent = (m.node && m.node.operator) || '';
      $('fw').textContent = m.fw || ''; $('proto').textContent = m.proto != null ? m.proto : '';
      setConn('connected'); audLook(); buttonsLoad(); break;
    case 'state':
      airState(m); renderAll(); setConn('connected'); testHint(S.engine.state);
      if (S.engine && typeof S.engine.parrot === 'boolean') parrotSaid(S.engine.parrot);
      parrotPlaying(S.engine.state); break;
    case 'tx':
      if (S) { S.engine.state = m.state; S.engine.rx_link = m.rx_link; airNow(m.cos_open, S.radio && S.radio.rssi); renderNow(); }
      testHint(m.state); parrotPlaying(m.state); break;
    case 'parrot': parrotSaid(m.armed); logLine(m, 'parrot', m.armed ? 'armed' : 'off'); break;
    case 'rssi':
      if (S && S.radio) { airNow(S.radio.cos_open, m.cos_open ? m.rssi : -1); renderSmeter(); }
      break;
    case 'select':
      if (S) { Object.assign(S.engine.selected, { slot: m.slot, network: m.network, target: m.target, label: m.label, locked: m.locked }); renderNow(); renderLinks(); }
      logLine(m, 'select', airWhere(m) + (m.source ? ` (${m.source})` : '')); break;
    case 'follow':
      if (S) { Object.assign(S.engine.selected, { slot: m.slot, network: m.network, target: m.target }); S.engine.follow.active = true; renderNow(); renderLinks(); }
      logLine(m, 'follow', airWhere(m) + (m.callsign ? ` ${m.callsign}` : '')); break;
    case 'revert':
      if (S) { Object.assign(S.engine.selected, { slot: m.slot, network: m.network, target: m.target }); S.engine.follow.active = false; renderNow(); renderLinks(); }
      logLine(m, 'revert', `home TG ${m.target}`); break;
    case 'talker': {
      if (S) { S._talker = m.active ? m : null; renderNow(); }
      const said = m.active ? airWhere(m) + (talkerWho(m) ? ` ${talkerWho(m)}` : '') : 'stop';
      if (m.active && m.update && talkerRow && talkerRow.slot === m.slot && talkerRow.target === m.target) {
        talkerRow.line.innerHTML = logHtml(talkerRow.line.dataset.t, 'talker', said);   /* more of who the same over is: no new line */
        break;
      }
      const line = logLine(m, 'talker', said);
      talkerRow = m.active ? { slot: m.slot, target: m.target, line } : null;
      break;
    }
    case 'over': logLine(m, 'over', `${m.dir} ${m.seconds}s · ${airWhere(m)}`); break;
    case 'link':
      if (S) { const L = S.links.find(x => x.slot === m.slot); if (L) L.connected = m.connected; renderLinks(); }
      logLine(m, 'link', `${m.network} ${m.connected ? 'up' : 'down'}`); break;
    case 'lock':
      refresh();  /* re-pull muted[] + lock flags */
      logLine(m, 'lock', `${m.kind} ${m.on ? 'on' : 'off'}` + (m.target ? ` TG ${m.target}` : '')); break;
    case 'call':
      if (S) { S.engine.call.ringing = m.event === 'ringing'; S.engine.call.in_call = m.event === 'answered'; renderNow(); }
      logLine(m, 'call', m.event + (m.caller ? ` from ${m.caller}` : '')); break;
    case 'level': radioLevel(m); break;
    case 'meter': audMeter(m); break;
    case 'listen': if (audPlay && m.on === false && m.stream === audPlay.stream) audMute('Not listening any more: ' + m.why + '.'); break;
    case 'announce': logLine(m, 'announce', m.text); break;
    case 'config': logLine(m, 'config', `${m.key} = ${m.value}`); break;
  }
}

/* ---- rendering ---- */
function fmtFreq(hz) { return (hz / 1e6).toFixed(4) + ' MHz'; }
function chip(id, on) { $(id).classList.toggle('on', !!on); }

/* RX S-meter. The SA818 RSSI is a raw, uncalibrated 0..255 magnitude. What it is read for is one of two
   (the Radio tab; smeter_notenna2 in [radio.*], snapshot S.radio.smeter_*), and the raw value is shown
   alongside for honesty. -1/squelch-closed = empty. */
const SM_SEGS = 15;   /* S1..S9 (levels 1..9) + S9+10..+60 (levels 10..15) */
const SM_EXT = { lo: 79, hi: 100 };   /* External antenna: S1 and S9+60 as a TailChaser simplex station has them (its
                                         [status] rssi_lo and rssi_hi); no calibration of this unit */
function smLevel(rssi) {                /* number of lit segments, -1 = none */
  if (rssi == null || rssi < 0) return -1;
  const r = (S && S.radio) || {};
  if (r.smeter_notenna2 === false)
    return Math.max(1, Math.min(SM_SEGS, Math.round(1 + (rssi - SM_EXT.lo) / (SM_EXT.hi - SM_EXT.lo) * (SM_SEGS - 1))));
  /* Dummy load (NoTenna2, a low-power dummy-load antenna): the [lo..hi] RSSI band maps to
     S1..S9+40, i.e. lo->S1 (100mW), hi->S9+40 (5W, level 13). */
  const lo = r.smeter_rssi_lo != null ? r.smeter_rssi_lo : 79;
  const hi = r.smeter_rssi_hi != null ? r.smeter_rssi_hi : 100;
  if (hi <= lo) return 0;
  const lvl = 1 + (rssi - lo) / (hi - lo) * 12;   /* lo->1 (S1), hi->13 (S9+40) */
  return Math.max(0, Math.min(SM_SEGS, Math.round(lvl)));
}
function smLabel(rssi, lvl) {
  if (lvl < 0) return '—';
  return (lvl <= 9 ? 'S' + lvl : 'S9+' + ((lvl - 9) * 10)) + ' · ' + rssi;
}
function renderSmeter() {
  const box = $('smeter'); if (!box) return;
  if (!box.childElementCount)          /* build the segment cells once */
    for (let i = 0; i < SM_SEGS; i++) {
      const seg = document.createElement('span');
      /* S1-S4 green, S5-S9 yellow, S9+ (over-range) red (segment i = S-level i+1) */
      seg.className = 'seg ' + (i < 4 ? 'z-green' : i < 9 ? 'z-yellow' : 'z-red');
      box.appendChild(seg);
    }
  const r = (S && S.radio) || {};
  const rssi = r.cos_open ? r.rssi : -1;   /* only meaningful while the squelch is open */
  const lvl = smLevel(rssi);
  const segs = box.children;
  for (let i = 0; i < segs.length; i++) segs[i].classList.toggle('on', lvl > i);
  $('smeterVal').textContent = smLabel(rssi, lvl);
}

function renderNow() {
  if (!S) return;
  const e = S.engine, sel = e.selected, st = e.state || 'idle';
  const b = $('engState'); b.textContent = st.toUpperCase(); b.className = 'state-badge ' + st;
  $('selTg').textContent = sel.target ? ('TG ' + sel.target) : (st === 'idle' ? 'PARKED' : '—');
  $('selNet').textContent = sel.network ? (sel.network + (sel.label ? ' · ' + sel.label : '')) : '';
  const tk = S._talker, here = !!tk && !!tk.target && tk.slot === sel.slot && tk.target === sel.target;      /* where the line above says */
  const who = !tk ? '' : tk.alias || (tk.callsign ? tk.callsign + (tk.name ? ' · ' + tk.name : '') : tk.dmr_id ? `DMR ID ${tk.dmr_id}` : '');
  $('talker').textContent = !tk ? '' : '▶ ' + (who ? who + (here ? '' : ' · ' + airWhere(tk)) : airWhere(tk));
  /* station-heard */
  {
    /* Who is on the air here, as the station itself says it with a data frame under its voice ([subaudio] input). For this
       opening of the squelch only: the next one is nobody's until the unit says whose it is. No frame: nothing. The map is
       a link, and nothing of it is loaded here. */
    if (!S.radio || !S.radio.cos_open) S.station = null;
    const s = S.station && S.station.call ? S.station : null, p = s && s.position, link = $('stationWhere');
    $('stationHeard').hidden = !s; link.hidden = !p;
    if (s) {
      const radio = [s.radio || (s.type ? 'type ' + s.type : ''), s.firmware ? 'fw ' + s.firmware : ''].filter(Boolean).join(' ');
      const says = [radio, s.power_w ? s.power_w + ' W' : ''].filter(Boolean).join(', ');
      $('stationWho').textContent = `${s.call}${says ? ' — ' + says : ''} · level ${audDb(s.level_db)} · ${s.frames} frame${s.frames === 1 ? '' : 's'}${p ? ' ·' : ''}`;
    }
    if (p) {                                         /* ambiguity 0..4: how much the station took off, so that many digits fewer, and further out */
      const [digits, zoom] = [[5, 15], [3, 14], [2, 12], [1, 9], [0, 6]][p.ambiguity] || [0, 6];
      const lat = p.lat.toFixed(digits), lon = p.lon.toFixed(digits), of = (v, plus, minus) => v.replace('-', '') + (v < 0 ? minus : plus);
      link.textContent = `${of(lat, ' N', ' S')}, ${of(lon, ' E', ' W')}`;
      link.href = `https://www.openstreetmap.org/?mlat=${lat}&mlon=${lon}#map=${zoom}/${lat}/${lon}`;
    }
  }
  /* station-heard */
  $('freq').textContent = (S.radio && S.radio.freq_hz)
    ? `${fmtFreq(S.radio.freq_hz)}${S.radio.freq_tx_hz && S.radio.freq_tx_hz !== S.radio.freq_hz ? ' RX / ' + fmtFreq(S.radio.freq_tx_hz) + ' TX' : ''} · ${(S.radio.bandwidth || '').replace(/^./, c => c.toUpperCase())}${S.radio.ctcss_tx && S.radio.ctcss_tx !== 'off' ? ' · TX tone ' + S.radio.ctcss_tx + ' Hz' : ''}`
    : '';
  /* LOCK = link locked (soft *0# OR exclusive); EXCL = TG locked (exclusive only).
     So exclusive lights BOTH: it locks the link AND the TG. */
  chip('chipLock', sel.locked);
  chip('chipHard', sel.hard_locked);
  chip('chipFollow', e.follow && e.follow.active);
  chip('chipCall', e.call && (e.call.ringing || e.call.in_call));
  renderSmeter();
}

/* Optional TG -> friendly-name map. Empty until a name source is wired; populate as { "<tg>": "Name" } (or per-network)
   to show "Name · <tg>" in the menu. (The links had aliases of their own once; they are retired: the Buttons tab.) */
const TG_NAMES = {};
function tgName(L, t) {
  return TG_NAMES[(L ? L.network : '') + ':' + t] || TG_NAMES[t] || null;
}

/* D-STAR modules <-> the numeric DTMF/TG code that selects them (mirrors
   dstar_module_letter() in src/dstar/dstar.c: 1=A 2=B 3=Q). The dropdown shows
   both so the operator can see which *<slot><n># digit maps to which module. */
/* D-STAR modules 1=A..26=Z. Fallback for snapshots that predate L.modules. */
const DSTAR_MODULES = Array.from({ length: 26 }, (_, i) => [String.fromCharCode(65 + i), i + 1]);
const dstarLetter = (code, mods) => ((mods || DSTAR_MODULES).find(([, c]) => c === code) || ['B'])[0];

/* Short click vs long press (~450 ms) on one element, unified across mouse/touch
   via pointer events. Long press cancels the short action. */
function pressHold(el, onShort, onLong, ms = 450) {
  let timer = null, longFired = false;
  const clear = () => { if (timer) { clearTimeout(timer); timer = null; } };
  el.addEventListener('pointerdown', (e) => {
    if (e.button && e.button !== 0) return;
    longFired = false;
    clear();
    timer = setTimeout(() => { longFired = true; timer = null; onLong(); }, ms);
  });
  el.addEventListener('pointerup', () => { if (timer) { clear(); if (!longFired) onShort(); } });
  el.addEventListener('pointerleave', clear);
  el.addEventListener('pointercancel', clear);
}
function renderLinks() {
  if (!S) return;
  const grid = $('linkGrid'); grid.innerHTML = '';
  const muted = new Set((S.muted || []).map(x => x.slot + ':' + x.target));
  const curSlot = S.engine.selected.slot;
  /* a soft *0# or #5# exclusive lock freezes the link: gray out the other links
     (they're suppressed / can't be switched to while the lock holds). */
  const locked = !!(S.engine.selected.locked || S.engine.selected.hard_locked);
  let shown = linksExpanded ? S.links : S.links.filter(L => L.slot === curSlot);
  if (!shown.length) shown = S.links;   /* nothing active -> show all */
  $('btnLinksToggle').textContent = linksExpanded ? 'Show active only' : `Show all (${S.links.length})`;
  for (const L of shown) {
    const isDstar = L.network === 'dstar';
    /* module letter<->code map: prefer the snapshot's per-link list, else the literal */
    const dmods = isDstar
      ? ((L.modules && L.modules.length) ? L.modules.map(m => [m.letter, m.code]) : DSTAR_MODULES)
      : null;
    const cur = (L.slot === curSlot) ? S.engine.selected.target : null;   /* active target on this link */
    const muteTg = L.active_tg || cur || L.default_tg;   /* mute the TG the link is on right now */
    const isMuted = muted.has(L.slot + ':' + muteTg);
    const homeTxt = isDstar ? `Module ${dstarLetter(L.default_tg, dmods)} · ${L.default_tg}` : L.default_tg;
    /* Monitored-TG list with per-TG mute state. Only SvxLink / BrandMeister have
       multi-TG monitoring; AllStar shows its single connected node for now (multi-
       node monitoring is on the roadmap — see TODO.md). D-STAR / Fusion / EchoLink
       don't monitor, so no list. Click a tag to mute/unmute that TG. */
    const isMon = (L.network === 'svxlink' || L.network === 'brandmeister' || L.network === 'allstar');
    const monTgs = [];
    if (isMon) {
      if (L.default_tg) monTgs.push(L.default_tg);
      (L.monitor || []).forEach(t => { if (!monTgs.includes(t)) monTgs.push(t); });
    }
    const monChips = monTgs.map(t => {
      const m = muted.has(L.slot + ':' + t), home = (t === L.default_tg), selCur = (t === cur), nm = tgName(L, t);
      const cls = 'montg' + (m ? ' muted' : '') + (home ? ' home' : '') + (selCur ? ' sel' : '');
      return `<span class="${cls}" data-tg="${t}" ` +
        `title="${nm ? esc(nm) + ' — ' : ''}${t}${home ? ' (home)' : ''}${m ? ' · MUTED' : ''}${GUEST ? '' : ' — click to switch, hold to mute'}">${nm ? esc(nm) : t}</span>`;
    }).join('');
    const nodeNote = L.network === 'allstar'
      ? '<span class="montg-note">Dial <code>*#</code> on your radio to disconnect. Connecting to another node replaces the current call without bridging the nodes.</span>'
      : '';
    const isEcho = L.network === 'echolink';

    /* D-STAR: a module dropdown (its "TGs" are modules A-Z, not a monitor list).
       Everything else uses the monitor tags above + an "other TG" type box below. */
    let opts = '';
    if (isDstar) {
      if (!dmods.some(([, code]) => code === cur)) opts += '<option value="" selected>module…</option>';
      opts += dmods.map(([m, code]) => `<option value="m:${m}"${cur === code ? ' selected' : ''}>Module ${m} · ${code}</option>`).join('');
    }
    /* controls differ by network: D-STAR module select + Mute; monitored nets get an
       "other TG" type box (mute is the tag long-press); EchoLink a callsign or node
       type box; Fusion type box + Mute. Shortcuts of the owner's own: the Buttons tab. */
    let ctrlsHtml;
    if (isDstar) {
      ctrlsHtml = `<select class="qsel">${opts}</select>` +
                  `<button class="act-mute ${isMuted ? 'on' : ''}">${isMuted ? 'Muted' : 'Mute'}</button>`;
    } else if (isEcho) {
      ctrlsHtml = `<input class="qtype" placeholder="callsign" title="Type an EchoLink callsign (e.g. ON0BEL-R) or a node number, then Enter">` +
                  `<button class="act-mute ${isMuted ? 'on' : ''}">${isMuted ? 'Muted' : 'Mute'}</button>`;
    } else {
      ctrlsHtml = `<input class="qtype" inputmode="numeric" placeholder="other TG…" title="Type a talkgroup / node not in the list, then Enter">`;
      if (!isMon) ctrlsHtml += `<button class="act-mute ${isMuted ? 'on' : ''}">${isMuted ? 'Muted' : 'Mute'}</button>`;
    }
    if (authed) {
      ctrlsHtml += '<button class="act-recon" title="Bounce this link\'s backend">Reconnect</button>';
      if (L.network === 'svxlink' && L.uses_cert === true && L.slot >= 0)
        ctrlsHtml += '<button class="act-remove-cert">Remove certificate</button>';
    }
    if (GUEST) ctrlsHtml = '';   /* to look only: no box to type in, no button */

    const row = document.createElement('div');
    row.className = 'linkrow' + (L.slot === curSlot ? ' active' : '')
                  + (locked && L.slot !== curSlot ? ' suppressed' : '');
    row.innerHTML = `
      <div class="slot">${L.slot}</div>
      <div>
        <div class="net">${esc(L.network)}${L.label ? '<span class="label">' + esc(L.label) + '</span>' : ''}</div>
        <div class="meta"><span class="conn ${L.connected ? 'up' : ''}">${L.connected ? '● up' : '○ down'}</span> · home ${homeTxt}</div>
        ${isMon ? `<div class="montgs"><span class="montgs-cap">monitor</span>${monChips || '<span class="montg-none">—</span>'}${nodeNote}</div>` : ''}
      </div>
      <div class="ctrls">${ctrlsHtml}</div>`;
    if (GUEST) { grid.appendChild(row); continue; }   /* ... and nothing happens on a click */
    const rbtn = row.querySelector('.act-recon');
    if (rbtn) rbtn.onclick = () => cmd('reconnect', { slot: L.slot }).then(r => { if (r.ok) flash(`reconnecting ${L.network}…`); });
    const removeCert = row.querySelector('.act-remove-cert');
    if (removeCert) removeCert.onclick = () => {
      if (!confirm(`Remove certificate for SvxLink slot ${L.slot}?\n\nThis deletes the current certificate and restarts the link. The link drops until the reflector sysop signs the new request.`)) return;
      cmd('reset_cert', { slot: L.slot }).then(r => flash(r.ok ? `Re-enrolling SvxLink slot ${L.slot}…` : (r.error || 'Certificate reset failed')));
    };
    const sel = row.querySelector('.qsel');   /* D-STAR module dropdown */
    if (sel) sel.onchange = () => { if (sel.value.startsWith('m:')) cmd('module', { slot: L.slot, module: sel.value.slice(2) }); };
    const qt = row.querySelector('.qtype');     /* type box: other TG, or an EchoLink callsign */
    if (qt) qt.onkeydown = (e) => {
      if (e.key !== 'Enter') return;
      const v = qt.value.trim();
      if (!v) return;
      if (/^\d+$/.test(v)) cmd('select', { slot: L.slot, target: parseInt(v, 10) });
      else if (isEcho)     cmd('select', { slot: L.slot, call: v.toUpperCase() });
      qt.value = '';
    };
    const mb = row.querySelector('.act-mute');
    if (mb) mb.onclick = () => cmd('mute', { slot: L.slot, target: muteTg, on: !isMuted });
    /* monitor TG tags: short press = switch, long press = mute/unmute */
    row.querySelectorAll('.montg[data-tg]').forEach(c => {
      const t = parseInt(c.dataset.tg, 10);
      pressHold(c, () => cmd('select', { slot: L.slot, target: t }),
                   () => cmd('mute', { slot: L.slot, target: t, on: !muted.has(L.slot + ':' + t) }));
    });
    grid.appendChild(row);
  }
  shortcuts();
}
/* ---- DTMF reference tab (built from the live snapshot: slot map + feature codes) ---- */
const DTMF_TARGET = { svxlink: 'tg', brandmeister: 'tg', allstar: 'node', dstar: 'module', echolink: 'node', fusion: 'DG-ID' };
const FEATURE_NAME = { manual_id: 'Manual station ID', tune_input: 'Auto-tune input level', parrot: 'Parrot / echo test (toggle)', announce_version: 'Announce firmware version', speak_ip: 'Speak IP address', lock_hard: 'Exclusive lock (toggle)', mute: 'Mute current TG (toggle)', announce_monitor_list: 'Announce monitor list' };
function renderDtmf() {
  const body = $('dtmfBody'); if (!body || !S) return;
  const links = (S.links || []).slice().sort((a, b) => a.slot - b.slot);
  let slotRows = links.map(L => {
    const tgt = DTMF_TARGET[L.network] || 'n';
    const label = L.label ? ' <span class="label">' + esc(L.label) + '</span>' : '';
    let r = `<tr><td><code>*${L.slot}&lt;${tgt}&gt;#</code></td><td>${esc(L.network)}${label}</td></tr>`;
    if (L.network === 'brandmeister')   /* private call = its own aligned row */
      r += `<tr><td><code>**${L.slot}&lt;id&gt;#</code></td><td>${esc(L.network)} private call</td></tr>`;
    return r;
  }).join('');
  if (!slotRows) slotRows = '<tr><td colspan="2" class="cfg-hint">no links mapped</td></tr>';
  const special =
    `<tr><td><code>*#</code></td><td>Park — leave the current TG</td></tr>` +
    `<tr><td><code>**#</code></td><td>Speak status</td></tr>` +
    `<tr><td><code>*0#</code></td><td>Soft lock the selection (toggle)</td></tr>`;
  const feats = (S.dtmf || []).map(d =>
    `<tr><td><code>#${esc(d.code)}#</code></td><td>${esc(FEATURE_NAME[d.action] || d.action)}</td></tr>`).join('')
    || '<tr><td colspan="2" class="cfg-hint">no feature codes</td></tr>';
  const ds = links.find(L => L.network === 'dstar');
  let modBlock = '';
  if (ds) {
    const mods = (ds.modules && ds.modules.length) ? ds.modules.map(m => [m.letter, m.code]) : DSTAR_MODULES;
    const cells = mods.map(([m, c]) => `<span><code>${c}</code> = ${m}</span>`).join('');
    const slots = links.filter(L => L.network === 'dstar').map(L => '*' + L.slot).join(' / ');
    modBlock = `<h3 class="settings-group">D-STAR modules (dial <code>${slots}&lt;n&gt;#</code>)</h3><div class="dtmf-mods">${cells}</div>`;
  }
  body.innerHTML =
    `<h3 class="settings-group">Select a talkgroup / node</h3><table class="dtmf-table">${slotRows}</table>` +
    `<h3 class="settings-group">Channel commands</h3><table class="dtmf-table">${special}</table>` +
    `<h3 class="settings-group">Feature codes</h3><table class="dtmf-table">${feats}</table>` +
    modBlock;
}
function renderAll() { renderNow(); renderLinks(); renderDtmf(); }

/* ---- activity log ---- */
/* Who talks, as well as it is known: what the station said it is (a DMR Talker Alias), else its callsign and name (the
   RadioID file), else its DMR id. Text: it is put in as text, never as HTML. */
function talkerWho(m) {
  if (m.alias) return m.alias;
  if (m.callsign) return m.callsign + (m.name ? ` (${m.name})` : '');
  return m.dmr_id ? `DMR ID ${m.dmr_id}` : '';
}
let talkerRow = null;                 /* the Activity line of the over that plays: {slot, target, line} */

function logLine(m, ev, msg) {
  const log = $('log');
  const d = (GUEST && m && m.ts) ? new Date(m.ts) : new Date();   /* a guest gets what happened before, too: its own time */
  const t = String(d.getHours()).padStart(2, '0') + ':' + String(d.getMinutes()).padStart(2, '0') + ':' + String(d.getSeconds()).padStart(2, '0');
  const line = document.createElement('div');
  line.className = 'line ' + ev;
  line.dataset.t = t;
  line.innerHTML = logHtml(t, ev, msg);
  log.prepend(line);
  while (log.childElementCount > 200) log.removeChild(log.lastChild);
  return line;
}
function logHtml(t, ev, msg) { return `<span class="t">${t}</span><span class="ev">${ev}</span><span class="msg">${esc(msg || '')}</span>`; }
function flash(msg) { logLine({}, 'error', '⚠ ' + msg); }

/* ---- toolbar ---- */
$('btnPark').onclick = () => cmd('park');
$('btnLock').onclick = () => cmd('lock', {});                       /* toggle soft lock */
$('btnExclusive').onclick = () => cmd('lock', { kind: 'hard' });   /* toggle hard (exclusive) lock */

/* The Control-tab state chips double as mode buttons. Soft/Exclusive toggle their
   own lock; Follow releases whichever lock is held (back to dynamic). The engine
   handles the mutual exclusion (a lock clears the linger; unlocking re-arms it). */
function chipAction(fn) { return (ev) => { if (GUEST) return; if (ev.type === 'keydown' && ev.key !== 'Enter' && ev.key !== ' ') return; ev.preventDefault(); if (S) fn(); }; }
const lockToggle = () => cmd('lock', {});
const exclToggle = () => cmd('lock', { kind: 'hard' });
const goDynamic  = () => { const s = S.engine.selected; if (s.hard_locked) cmd('lock', { kind: 'hard' }); else if (s.locked) cmd('lock', {}); };
$('chipLock').onclick   = chipAction(lockToggle); $('chipLock').onkeydown   = chipAction(lockToggle);
$('chipHard').onclick   = chipAction(exclToggle); $('chipHard').onkeydown   = chipAction(exclToggle);
$('chipFollow').onclick = chipAction(goDynamic);  $('chipFollow').onkeydown = chipAction(goDynamic);

/* ---- page tabs ---- */
let currentPage = 'control', leaving = false;
function pageEdited() {
  if (GUEST) return false;
  if (currentPage === 'ctcss') return ctUnsaved();
  // An address lookup is temporary. Picking a result edits the actual node fields.
  return currentPage === 'links' && linksEdited().length > 0;
}
window.addEventListener('beforeunload', e => {
  if (!pageEdited()) return;
  // Browsers own this prompt. Cancel keeps the editor open for an explicit save.
  e.preventDefault();
  e.returnValue = true;
});
document.querySelectorAll('.tab').forEach(t => t.onclick = async () => {
  if (leaving || (currentPage === 'links' && (linksBusy || t.dataset.page === 'links')) ||
      (currentPage === 'ctcss' && (ctBusy || t.dataset.page === 'ctcss'))) return;
  if (pageEdited()) {
    const tones = currentPage === 'ctcss';
    if (!confirm(`Save changes to ${tones ? 'CTCSS' : 'Links'} before leaving? Cancel to stay here.`)) return;
    leaving = true;
    try {
      const saved = tones ? await ctSave() : await saveAllLinks();
      if (!saved || pageEdited()) return;
    } finally { leaving = false; }
  }
  currentPage = t.dataset.page;
  document.querySelectorAll('.tab').forEach(x => x.classList.toggle('active', x === t));
  ['control', 'links', 'buttons', 'dtmf', 'ctcss', 'radio', 'system'].forEach(p => { const el = $('page-' + p); if (el) el.hidden = (t.dataset.page !== p); });
  if (t.dataset.page === 'dtmf') renderDtmf();
  if (PROXIED && t.dataset.page === 'links') loadConfig();   /* what the unit has now */
  if (t.dataset.page === 'buttons' || t.dataset.page === 'control') buttonsLoad();
  if (PROXIED && !GUEST) radioShown(t.dataset.page === 'radio');
  if (PROXIED && !GUEST) ctShown(t.dataset.page === 'ctcss');
  audShown(t.dataset.page === 'control');
});
$('btnSpeakIp').onclick = () => cmd('feature', { action: 'speak_ip' });
$('btnVersion').onclick = () => cmd('feature', { action: 'announce_version' });
$('btnMonitors').onclick = () => cmd('feature', { action: 'announce_monitor_list' });
$('btnRefresh').onclick = refresh;
$('btnLinksToggle').onclick = () => { linksExpanded = !linksExpanded; renderLinks(); };

/* ---- AUDIO: the meter under the S-meter, and listening ------------------------------------------
   The hotspot program looks at its sound in two places (docs/API.md, "meter"): `in` is what the receiver gives the sound
   card, with a carrier or without; `out` is what is given to the transmitter, with all that is mixed into it. One of the two
   is shown here, always, from when Control is open: how loud it is, and where between 0 and half the sample rate. Those are
   numbers and no sound. Who is signed in asks for them on the WebSocket, again every AUD_ASK (the hotspot stops telling by
   itself); a guest asks the unit for a coarser reading (/dashboard/meter). A reading that is not of just now is not shown.

   Which of the two is nobody's to pick. This radio sends and receives on one channel, one at a time: it is Output from the
   first reading in which the transmitter is fed, for as long as they say so, and Input else: audTurn(). That somebody talks
   on a network, or what state the hotspot is in, does not count here.

   Listening is another thing, and muted until somebody clicks on Listen: on every new page, and again after every
   connection that ended. For every start the unit is asked for leave (a POST like those of the Radio tab: the session, its
   token, this page); with the number it gives, the hotspot program plays to this page, once, the same side as is shown, one
   after the other as they turn. What comes is played now or not at all: no more than AUD_MOST seconds ever wait. Mute,
   another tab of this page, leaving it, signing out and the end of the connection end it. Nothing here keys, sets or
   records anything. */
const AUD_ASK = 2000, AUD_POLL = 350, AUD_HOLD = 1500;      /* ms: asking again; a guest's next question when there is no reading; how long a peak stays */
const AUD_UP = 25, AUD_DOWN = 60;                           /* ms in which the picture goes most of the way (63 %) to a reading */
const AUD_LEAD = 0.15, AUD_MOST = 0.4;                      /* s from when a block comes till it is heard: at first; at most */
const AUD_LOW = -90;                                        /* dBFS at the foot of the plot */
const AUD_FROM = 250;                                       /* Hz: what comes in is measured from 200 up (no hum, no CTCSS), so its bands under this one say nothing */
const AUD_TAP = { in: ['Input', 'Input: what the receiver gives this unit’s sound card, with a carrier or without, from 200 Hz up. It turns to Output by itself while this unit transmits.'],
                  out: ['Output', 'Output: what goes to the transmitter, everything mixed, before the output level. “clipping”: this unit had to cut what it mixed, because it did not fit the scale. Sound that a link gives at the end of the scale goes out as it came, and is no clipping here. Neither says what the codec or the deviation do.'] };
const AUD_CALM = window.matchMedia('(prefers-reduced-motion: reduce)');
let audSrc = 'in', audOpen = true;           /* what is shown: audTurn(); is Control open */
let audGot, audAt = 0, audTop = 8000;        /* the reading that is shown (undefined: none yet, null: none of just now), when it was made; half the sample rate */
let audOff = false;                          /* the hotspot program knows no meter, or has no sound card */
let audPeaks = [], audClipAt = -1e9;         /* [when, dBFS] of the last AUD_HOLD */
let audTo = [], audIs = [], audBar = 0;      /* 0..1: where the bands belong, where they are drawn now; the same of the average */
let audRaf = 0, audDrawn = 0, audAsked = 0, audBusy = false, audNext = null;
let audPlay = null;                          /* null: muted. Else {ctx, stream, rate, at, nodes} */

function audForget(got) { audGot = got; audAt = performance.now(); audPeaks = []; audClipAt = -1e9; audTo = []; audIs = []; audBar = 0; }
const audLate = () => GUEST ? 1500 : 1000;
function audTurn(src) {                      /* nothing of the one is in the picture of the other */
  if (src === audSrc) return;
  audSrc = src; audForget(undefined);
  [$('audSide').textContent, $('audTap').textContent] = AUD_TAP[src];
}
function audNone(got) { audTurn('in'); audForget(got); audShow(); }  /* got: null, there is none of now; undefined, there may be one in a moment */
/* one side of a reading; null when it is not what it should be */
function audSide(s) {
  const level = (v) => typeof v === 'number' && v >= -120 && v <= 0;
  if (!s || typeof s.state !== 'string') return null;
  if (s.state !== 'ok') return { state: s.state === 'idle' ? 'idle' : 'none' };
  const [peak, rms, clip] = GUEST ? [s.peak, s.rms, s.clip] : [s.peak_db, s.rms_db, s.clipped];
  if (!level(peak) || !level(rms)) return null;
  return { state: 'ok', peak, rms, clip: !!clip, carrier: s.carrier === true,
           bands: Array.isArray(s.bands) && s.bands.length && s.bands.length <= 256 && s.bands.every(level) ? s.bands : null };
}
function audTake(m, age) {                   /* a reading of both sides came, made `age` ms ago */
  const src = m.out && m.out.state === 'ok' ? 'out' : 'in', r = audSide(m[src]), now = performance.now();
  if (!audOpen || !r || !(m.rate >= 1000) || !(age < audLate())) return;
  audTurn(src);
  if (r.state !== 'ok') audForget(r);
  else {
    audGot = r; audTop = m.rate / 2;
    audPeaks = audPeaks.filter(p => now - p[0] < AUD_HOLD); audPeaks.push([now, r.peak]);
    if (r.clip) audClipAt = now;
    if (r.bands) audTo = r.bands.map(db => Math.max(0, 1 - db / AUD_LOW));
  }
  audAt = now - Math.max(0, age); audOff = false;
  audShow();
}
function audMeter(m) {                       /* t: this page's clock when it asked; dt: the time since, there */
  const age = performance.now() - m.t - m.dt, one = audSide(m.in);
  if (age < audLate() && one && one.state === 'ok' && S && S.radio && S.radio.cos_open !== one.carrier) { airNow(one.carrier); renderSmeter(); }
  audTake(m, age);
}
function audLook() {
  if (!audOpen || document.hidden || GUEST) return;
  audAsked = performance.now();
  sendRaw({ id: 'meter', cmd: 'meter', t: Math.round(audAsked) });
}
function audPoll() {                         /* a guest's question: the answer holds no sound and takes nothing along */
  clearTimeout(audNext);
  if (!GUEST || audBusy || document.hidden) return;
  const began = performance.now();
  audBusy = true;
  fetch('/dashboard/meter', { cache: 'no-store', credentials: 'omit' })
    .then(r => { if (!r.ok) throw new Error('away'); return r.json(); })
    .then(m => {
      const way = performance.now() - began;
      if (m) airGuest(m.now);
      if (!m || !m.in || !m.out) return AUD_POLL;
      audTake(m, m.age + way);
      return m.next >= 0 ? Math.min(1000, Math.max(50, m.next - way / 2)) : AUD_POLL;      /* just after the next one is made */
    })
    .catch(() => 1500)
    .then(ms => { audBusy = false; audNext = setTimeout(audPoll, ms); });
}
function audWatch() {                        /* what is not followed by another reading is not of now any more */
  const now = performance.now();
  if (document.hidden) return;
  if (GUEST && now - airAt > AIR_GUEST) { airAt = now; guestDown('no answer'); }
  if (!audOpen) return;
  if (audGot !== null && now - audAt > audLate()) {
    audNone(null);
    if (!GUEST && !audOff) { airNow(false); renderSmeter(); }        /* the carrier comes back with the next reading */
  }
  else if (now - audClipAt < 3000) audShow();
  if (now - audAsked >= AUD_ASK) audLook();
}
const audDb = (v) => { const t = Math.round(Math.abs(v)); return (t ? '−' : '') + t + ' dBFS'; };
function audWord() {
  if (audOff) return 'not available';
  if (!audGot) return audGot === undefined ? '' : 'no data';
  if (audGot.state !== 'ok') return 'no samples';
  return audSrc === 'out' ? 'transmitting' : audGot.carrier ? 'receiving' : 'no carrier';
}
function audShow() {
  const live = !!audGot && audGot.state === 'ok', word = audWord(), clip = live && performance.now() - audClipAt < 2000;
  const peak = live ? Math.max(...audPeaks.map(p => p[1])) : -60, bar = $('audBar'), side = AUD_TAP[audSrc][0];
  $('audRead').textContent = live ? audDb(audGot.rms) : '—';
  $('audNow').textContent = word; $('audClip').hidden = !clip;
  bar.classList.toggle('hot', clip);
  bar.setAttribute('aria-valuenow', live ? Math.max(-60, Math.round(audGot.rms)) : -60);
  bar.setAttribute('aria-valuetext', live ? `${side}, ${word}: average ${audDb(audGot.rms)}, highest peak ${audDb(peak)}${clip ? ', clipping' : ''}` : word || 'no data');
  $('audPeak').hidden = !live; $('audPeak').style.left = Math.max(0, (peak + 60) / 60 * 100) + '%';
  $('audKhz').textContent = audTop / 1000;
  $('audPlot').setAttribute('aria-label', `Spectrum of the ${side.toLowerCase()}, 0 to ${audTop / 1000} kHz` + (live ? '' : ': ' + (word || 'no data')));
  audPaint();
}
function audPaint() { if (!audRaf) audRaf = requestAnimationFrame(audDraw); }
/* The picture. Between two readings it glides there, quickly up and slower down; what is over is gone at once (audForget). */
function audDraw() {
  audRaf = 0;
  const c = $('audPlot'), w = c.clientWidth, h = c.clientHeight, k = window.devicePixelRatio || 1;
  if (!w || !h) return;                      /* Control is not open */
  const now = performance.now(), dt = Math.min(100, now - audDrawn), live = !!audGot && audGot.state === 'ok';
  let moves = false;
  const glide = (is, to) => {
    if (AUD_CALM.matches || Math.abs(to - is) < 0.002) return to;
    moves = true;
    return is + (to - is) * (1 - Math.exp(-dt / (to > is ? AUD_UP : AUD_DOWN)));
  };
  audDrawn = now;
  audIs = audTo.map((to, i) => glide(audIs[i] || 0, to));
  audBar = glide(audBar, live ? Math.max(0, (audGot.rms + 60) / 60) : 0);
  $('audRms').style.width = (live ? audBar * 100 : 0) + '%';
  if (c.width !== Math.round(w * k) || c.height !== Math.round(h * k)) { c.width = Math.round(w * k); c.height = Math.round(h * k); }
  const g = c.getContext('2d'), css = getComputedStyle(document.documentElement), colour = (n) => css.getPropertyValue(n).trim();
  const khz = audTop / 1000, step = [1, 2, 5, 10, 20].find(s => khz / s <= 10) || 50;
  const marks = [[0.3, '300']];              /* where a voice on the air begins; then every `step` */
  for (let f = step; f < khz; f += step) marks.push([f, f + 'k']);
  g.setTransform(k, 0, 0, k, 0, 0);
  g.clearRect(0, 0, w, h);
  g.fillStyle = colour('--border');
  for (const [f] of marks) g.fillRect(Math.round(f / khz * w), 0, 1, h);
  for (const db of [-30, -60]) g.fillRect(0, Math.round(db / AUD_LOW * h), w, 1);
  g.fillStyle = colour('--amber');
  const first = audSrc === 'in' ? Math.round(AUD_FROM / audTop * audIs.length) : 0;
  audIs.forEach((v, i) => {
    const x = Math.round(i / audIs.length * w), y = v * h;
    if (i >= first && y >= 0.5) g.fillRect(x, h - y, Math.round((i + 1) / audIs.length * w) - x, y);
  });
  g.strokeStyle = colour('--bg'); g.lineWidth = 3; g.lineJoin = 'round';
  const put = (t, x, y, size, across, down) => {            /* with an edge: it stays readable on a bar */
    g.font = size + 'px ' + colour('--sans'); g.textAlign = across; g.textBaseline = down;
    g.strokeText(t, x, y); g.fillStyle = colour('--muted'); g.fillText(t, x, y);
  };
  for (const [f, t] of marks) put(t, Math.round(f / khz * w) + 4, 4, 10, 'left', 'top');
  for (const db of [-30, -60]) put('−' + -db, w - 4, Math.round(db / AUD_LOW * h) - 1, 10, 'right', 'bottom');
  if (!live) put(audWord(), w / 2, h / 2, 13, 'center', 'middle');
  if (moves) audPaint();
}

/* ---- listening ---- */
function audPlayer(why) {
  $('audState').textContent = !audPlay ? 'muted' : audPlay.stream ? 'listening' : 'one moment…';
  $('audState').classList.toggle('on', !!audPlay && !!audPlay.stream);
  if ($('btnListen')) $('btnListen').textContent = audPlay ? 'Mute' : 'Listen';
  $('audSaid').textContent = why || '';
}
function audHush(p) {                        /* what waits to be heard is not heard any more */
  p.nodes.forEach(n => { n.onended = null; try { n.stop(); } catch (_) {} n.disconnect(); });
  p.nodes.clear();
}
function audMute(why) {
  const p = audPlay;
  if (!p) return;
  audPlay = null;
  audHush(p); p.ctx.close().catch(() => {});
  sendRaw({ cmd: 'listen', on: false });
  audPlayer(why);
}
/* Leave to listen, for one time, as a number. Served by the hotspot program itself its own login is that. */
function audLeave() {
  if (!PROXIED) return Promise.resolve('');
  const known = () => radioToken || linksToken;
  return (known() ? Promise.resolve() : radioLoad(true)).then(() => {        /* a click before the page has read anything */
    if (!known()) throw new Error('the unit did not answer');
    return radioPost('listen', {});
  }).then(m => {
    if (!m || !m.ok) throw new Error(m ? m.error : 'you are signed out');
    return m.id;
  });
}
function audListen(ctx) {
  const p = audPlay = { ctx, stream: 0, rate: 0, at: 0, nodes: new Set() };
  audPlayer();
  audLeave()
    .then(ticket => audPlay === p ? cmd('listen', { on: true, src: 'auto', ticket }) : null)
    .then(r => {
      if (audPlay !== p) return;             /* muted meanwhile */
      if (!r.ok || !r.result || !r.result.stream) throw new Error(r.error || 'that did not work');
      p.stream = r.result.stream; p.rate = r.result.rate;
      audPlayer();
    })
    .catch(e => { if (audPlay === p) audMute('Not listening: ' + e.message + '.'); });
}
/* A block of sound: a version, the side (no block has both, and they come as they were), the number of the stream (2 bytes), that
   of the block (4), then samples of 16 bits, the low byte first. Who says that it has a block gets more of them; who does not is
   left alone after a moment. */
function audBlock(buf) {
  const p = audPlay, v = new DataView(buf), n = (buf.byteLength - 8) >> 1;
  if (!p || !p.stream || n < 1 || v.getUint8(0) !== 1 || v.getUint16(2, true) !== p.stream || p.ctx.state !== 'running') return;
  sendRaw({ cmd: 'heard', stream: p.stream, n: v.getUint32(4, true) });
  const now = p.ctx.currentTime;
  if (p.at < now + 0.02) p.at = now + AUD_LEAD;                      /* the first one, or the one after a pause */
  if (p.at - now > AUD_MOST) return;                                 /* too much waits already: this one is left out */
  const b = p.ctx.createBuffer(1, n, p.rate), d = b.getChannelData(0), s = p.ctx.createBufferSource();
  for (let i = 0; i < n; i++) d[i] = v.getInt16(8 + 2 * i, true) / 32768;
  s.buffer = b; s.connect(p.ctx.destination);
  s.onended = () => p.nodes.delete(s);
  s.start(p.at); p.nodes.add(s); p.at += n / p.rate;
}
$('btnListen').onclick = (e) => {
  if (audPlay) { audMute(); return; }
  if (!e.isTrusted) return;
  if (!PROXIED && !authed) { showLogin(''); return; }
  let ctx = null;
  try { ctx = new AudioContext({ sampleRate: audTop * 2 }); } catch (_) { try { ctx = new AudioContext(); } catch (_) {} }
  if (!ctx) { audPlayer('This browser gives the page no sound output.'); return; }
  ctx.resume().catch(() => {});              /* some start it only when they are told to in the click */
  audListen(ctx);
};
function audShown(on) {                      /* another tab of this page, or back on Control */
  if (on === audOpen) return;
  audOpen = on;
  if (on) { audNone(); audLook(); } else audMute();
}
function audLost() { audMute(); audNone(null); }                      /* no connection: nothing is of now */
document.addEventListener('visibilitychange', () => {        /* nobody was told anything while the page was not in view */
  if (document.hidden) return;
  airAt = performance.now(); audNone(); audLook(); audPoll();
});
window.addEventListener('pagehide', () => audMute());
new ResizeObserver(audPaint).observe($('audPlot'));
[$('audSide').textContent, $('audTap').textContent] = AUD_TAP.in;
audPlayer(); audNone();
setInterval(audWatch, 250);

/* ---- auth: only ELEVATES for config + power; the panel itself is open ---- */
function setAuthed(on) {
  if (PROXIED) { authed = false; return; }   /* behind the setup pages nothing is ever elevated, and its pages are not there */
  authed = on;
  ['btnRestart', 'btnReboot', 'btnPoweroff'].forEach(b => { $(b).disabled = !on; });
  $('btnLogin').textContent = on ? 'Log out' : 'Log in';
  $('settings').hidden = !on;
  $('links-locked').hidden = on;    /* Links tab: locked prompt vs the editor */
  $('links-edit').hidden = !on;
  if (on) loadConfig();
  if (S) renderLinks();   /* show/hide the admin-only link controls */
}

/* ---- settings (config) — login-gated; saves persist to /etc ---- */
let cfgLoaded = {};
/* ---- LINKS: the Links tab behind the setup pages --------------------------------------------
   There the links are not asked of the hotspot program (that needs its own login, which this page
   does not have and never asks for): the unit's setup pages give and take them themselves, for
   the session of who signed in with the setup code. GET /dashboard/links: the links (no secret is
   in it, ever), the token a change has to carry, and where the last save is. POST /dashboard/links: one
   change, of one card, as a whole. Saved is not in use yet: the hotspot program that is running takes it
   over by itself when nobody is talking, and until then this page asks how far it is (linksApply). */
let linksToken = '', linksBusy = false, linksWait = 0;
/* Signed out meanwhile (in another tab, or the time is over). The page is the Monitor again, unless something was typed
   and not saved: then it stays and says so, and goes on once somebody has signed in again, here or in another tab. */
function linksGone() {
  audMute();
  if (!linksUnsaved() && !ctUnsaved()) { location.reload(); return; }
  $('linksOut').hidden = false;
  clearTimeout(linksWait); linksWait = setTimeout(() => linksLoad(true), 3000);
}
function linksOpen() {
  $('links-locked').remove();
  $('links-edit').hidden = false;
  $('linksHint').innerHTML = 'Each card has its own <b>Save</b>; this saves the slot map. The running hotspot takes over what is saved <b>by itself</b>, ' +
    'when nobody is talking. Names and slots change as it runs; for other settings the links are away for a few seconds.';
  $('linksHowtoRestart').textContent = 'What is saved is taken over by the running hotspot by itself, when nobody is talking.';
  loadConfig();
}
/* Where the last save is, as the unit says it: {id: which save, state, why}. The words are those of the setup
   pages' apply.py. A connection that comes back says nothing about it: only the unit knows what the hotspot
   program was started on. */
const LINKS_BUSY = {
  settling: 'The hotspot program takes it over in a few seconds.',
  still: 'The channel is free: it goes ahead in a moment.',
  receiving: 'It waits until nobody is talking: somebody is transmitting to the hotspot.',
  sending: 'It waits until nobody is talking: the hotspot is transmitting.',
  call: 'It waits until the call has ended.',
  power: 'It waits: a restart or a shutdown was asked for, and is to be confirmed on the radio.',
  tuning: 'It waits until the auto-tune of the input level is over.',
  echo: 'It waits until the echo test is over.',
  announcing: 'It waits until the announcement is over.',
  connecting: 'It waits until a link has connected.',
  radio: 'It waits until the radio is set or calibrated, or its output test is over.',
  selection: 'It waits until the hotspot has gone back from the talkgroup that was selected to its own.',
  quiet: 'It waits until nobody has used the hotspot for half a minute.',
  busy: 'It waits until the channel is free.',
  config: 'The hotspot program does not take it.',
};
const LINKS_APPLY = {
  waiting: (why) => ['wait', 'Saved, not in use yet.', LINKS_BUSY[why] || LINKS_BUSY.busy],
  starting: () => ['wait', 'Saved. The hotspot program is starting with it.', 'The links are away for a few seconds. What you typed and did not save stays here.'],
  active: () => ['good', 'Saved and in use.', 'Whether each network has let the hotspot in: the Control tab.'],
  manual: (why) => ['wait', 'Saved, not in use.', why === 'other'
    ? 'Other settings than links (the radio, the sound, ...) were changed in the configuration as well. A change of a link does not put those on the air: all of it is in use from the next start of the hotspot program or of the unit.'
    : 'The hotspot program that is running does not take over saved links by itself. It is in use from the next start of the hotspot program or of the unit.'],
  stopped: (why) => ['wait', 'Saved. The hotspot program is not running.', why === 'gate'
    ? 'The conditions of this unit for starting it are not met. It starts with what is saved.'
    : why === 'failed' ? 'It had failed, and is started again with what is saved.' : 'Somebody stopped it, so it is not started for this. It starts with what is saved.'],
  restored: (why) => ['bad', 'What you saved is not in use: the hotspot program did not stay up with it.',
    'The links from before are back' + (why === 'up' ? ', and in use.' : '; it is starting with them.')],
  failed: (why) => ['bad', 'The hotspot program does not stay up.', why === 'both'
    ? 'Not with what you saved, and not with the links from before either, which are back: it is probably something else. Nothing more is tried by itself; the unit\u2019s log says more.'
    : 'Nothing more is tried by itself. Put the links right and save them; the unit\u2019s log says more.'],
  unknown: () => ['wait', 'Saved.', 'Whether it is in use cannot be seen right now.'],
};
let linksAt = null, linksSeen = '', linksSince = 0, linksAsk = 0, linksTurn = 0;
function linksApply(a) {
  const el = $('linksApply'), was = linksAt;
  clearTimeout(linksAsk); linksTurn++;
  linksAt = a && LINKS_APPLY[a.state] ? a : null;
  if (!linksAt) { el.hidden = true; return; }
  const over = a.state === 'active' || (a.state === 'restored' && a.why === 'up');
  if (!was || was.id !== a.id || was.state !== a.state) linksSince = Date.now();
  if (!over) linksSeen = a.id;                                  /* from here on somebody waits for how it ends */
  const [kind, head, more] = LINKS_APPLY[a.state](a.why);
  if (el.textContent !== head + ' ' + more) {                   /* said once, not every time it is asked */
    const b = document.createElement('b'); b.textContent = head;
    el.replaceChildren(b, ' ' + more);
  }
  el.className = 'pwr-banner ' + kind;
  el.hidden = a.state === 'active' && (linksSeen !== a.id || Date.now() - linksSince > 30000);
  if (!over) linksAsk = setTimeout(linksPoll, Date.now() - linksSince < 60000 ? 2000 : 10000);
  else if (!el.hidden && a.state === 'active') linksAsk = setTimeout(() => { el.hidden = true; }, 30000);
}
function linksPoll() {
  const again = () => { linksAsk = setTimeout(linksPoll, 3000); }, turn = linksTurn, was = linksAt;
  if (document.hidden) { again(); return; }
  linksGet()
    .then(m => {
      if (!m || turn !== linksTurn) return;                     /* signed out, or something newer is known by now */
      if (!m.ok) { again(); return; }
      linksToken = m.token;
      linksApply(m.apply);
      /* another configuration than the one drawn here: the links from before are back, or somebody else saved */
      if (m.apply && (m.apply.id !== was.id || (m.apply.state === 'restored' && was.state !== 'restored'))) linksLoad(true);
    })
    .catch(() => { if (turn === linksTurn) again(); });
}
/* What the unit says; null when somebody has signed out meanwhile. */
const linksGet = () => fetch('/dashboard/links', { cache: 'no-store', credentials: 'same-origin' })
  .then(r => { if (r.status === 401) { linksGone(); return null; } return r.json(); });
/* Draws the editor from what the unit has now. keep: what is typed and not saved stays in its boxes. */
function linksLoad(keep) {
  return linksGet()
    .then(m => {
      if (!m) return;
      if (!m.ok || !m.config) { showLinks('The links could not be read: ' + (m.error || 'try again in a moment') + '.'); return; }
      linksToken = m.token; cfgLoaded = m.config; geoHost = m.lookup || null; geoBy = m.lookup_by || '';
      clearTimeout(linksWait); $('linksOut').hidden = true;
      linksApply(m.apply);
      if (!keep) geoClear();
      renderLinksConfig(keep || linksEdited().length > 0);
    })
    .catch(() => showLinks('The links could not be read: the unit did not answer.'));
}
const answerOf = (r) => r.text().then(t => { let m = null; try { m = JSON.parse(t); } catch (_) {} return [r.status, m]; });
/* One change, sent once: while it is under way no other is sent (a second click does nothing). */
function linksPost(op, data) {
  if (linksBusy) return Promise.resolve(null);
  linksBusy = true;
  document.querySelectorAll('#page-links button.go').forEach(b => { b.disabled = true; });
  const body = 'token=' + encodeURIComponent(linksToken) + '&op=' + encodeURIComponent(op) + '&data=' + encodeURIComponent(JSON.stringify(data));
  return fetch('/dashboard/links', { method: 'POST', cache: 'no-store', credentials: 'same-origin',
                                     headers: { 'Content-Type': 'application/x-www-form-urlencoded' }, body })
    .then(answerOf)
    .then(([status, m]) => {
      if (!m && (status === 403 || status === 401)) {                               /* no session (any more) */
        showLinks('Not saved: you are signed out of this unit. What you typed is still here.');
        linksGone(); return null;
      }
      return m || { ok: false, error: 'the unit did not answer as expected' };
    })
    .catch(() => ({ ok: false, error: 'the unit did not answer' }))
    .then(m => {
      linksBusy = false;
      document.querySelectorAll('#page-links button.go').forEach(b => { b.disabled = false; });
      if (m && m.ok) { linksApply(m.apply); buttonsLoad(); }
      return m;
    });
}
const BM_ID_HINT = 'In Radio ID, enter the 7-digit repeater ID without an SSID. This BrandMeister link is not a terminal connection.';
function linksSave(sets, what, part) {
  if (sets.some(s => s.section === 'brandmeister' && s.key === 'radio_id' && !/^[0-9]{7}$/.test(s.value))) {
    showLinks(BM_ID_HINT);
    return false;
  }
  if (!PROXIED) return saveDirectLinks(sets, what, part);
  const saved = linksSent(part);
  return linksPost('set', { sets }).then(m => {
    if (!m) return;
    if (!m.ok) { showLinks('Not saved: ' + (m.error || 'that did not work') + '. Nothing was changed.'); return; }
    showLinks(m.saved ? `Saved ${m.saved} ${what}(s).` : 'No changes: the unit has it so already.');
    saved();
    if (part.contains(geo)) geoClear();
    return linksLoad(true).then(() => true);
  });
}
/* What is typed and not saved yet. The editor is drawn anew after every save, from what the unit has then; what somebody
   has typed elsewhere in it meanwhile is put back. A box counts as typed in when it is not as it was drawn (_was), or as
   it was when it was saved. */
const boxVal = (e) => e.type === 'checkbox' ? e.checked : e.value;
const boxesIn = (root) => [...root.querySelectorAll('[data-sec][data-key], [data-slot]')];
const boxId = (e) => [(e.closest('.linkcard') || e.closest('#slotForms')).dataset.card, e.className, e.dataset.sec, e.dataset.key || e.dataset.slot].join('|');
const linksBoxes = () => ['setForms', 'netForms', 'slotForms'].flatMap(id => boxesIn($(id)));
const linksEdited = () => linksBoxes().filter(e => boxVal(e) !== e._was);
function linksSent(part) {                  /* what is in these boxes now is what the unit has, once the returned function is called */
  const now = boxesIn(part).map(e => [e, boxVal(e)]);
  return () => now.forEach(([e, v]) => { e._was = v; });
}
function linksUnsaved() {
  return linksEdited().length > 0 || !!(geo && geo.querySelector('.geo-addr').value);
}
function linksTyped() {
  const at = document.activeElement, box = at && at.closest('#setForms, #netForms, #slotForms') ? at : null;
  return { boxes: linksEdited().map(e => [boxId(e), boxVal(e)]),
           at: box, atId: box && (box.dataset.key || box.dataset.slot) ? boxId(box) : '',
           sel: box && typeof box.selectionStart === 'number' ? [box.selectionStart, box.selectionEnd] : null };
}
function linksDrawn(typed) {                /* after every drawing; typed: what linksTyped() gave before it, or null */
  const boxes = new Map(linksBoxes().map(e => { e._was = boxVal(e); return [boxId(e), e]; }));
  if (!typed) return;
  typed.boxes.forEach(([id, v]) => {
    const e = boxes.get(id); if (!e) return;
    if (e.type === 'checkbox') e.checked = v; else e.value = v;
    if (e.onchange) e.onchange();
  });
  const at = typed.at && (typed.at.isConnected ? typed.at : boxes.get(typed.atId));       /* and the cursor is where it was */
  if (!at || at === document.activeElement) return;
  at.focus({ preventScroll: true });
  if (typed.sel) { try { at.setSelectionRange(typed.sel[0], typed.sel[1]); } catch (_) {} }
}
/* ---- BUTTONS: the owner's shortcuts, behind the setup pages only --------------------------------
   GET /dashboard/buttons: the buttons this unit keeps, each with why it cannot be used (when it cannot), and the links there
   are to make one for; POST: make or change one, remove one, with the token that came with it. They are made in the Buttons
   tab and shown on Control, above the links. A click there is the selection that a click in the list of links is, and says
   for which link (and on EchoLink which station) the button was made: the hotspot program selects that or nothing (docs/API.md,
   "select"). Nothing is selected by loading this page, by making a button, or by anything else than that click. */
let BTN = null, buttonsToken = '', buttonsBusy = false, buttonPressed = false, shortcutsDrawn = '';
let buttonAt = '';                          /* the one that is being changed; '': a new one */
const buttonsHere = () => PROXIED && !GUEST;

function buttonsNone() {                    /* a guest, or the hotspot program's own page: no tab, no page, no place on Control */
  ['page-buttons', 'shortcutPanel'].forEach(id => $(id).remove());
  document.querySelectorAll('.tab[data-page=buttons]').forEach(t => t.remove());
}
function showButtons(msg) {
  const b = $('buttonsBanner'); b.hidden = false; b.textContent = msg;
  clearTimeout(showButtons._t); showButtons._t = setTimeout(() => { b.hidden = true; }, 15000);
}
function buttonsLoad() {                    /* when the unit does not answer, what is shown stays: a press is looked at again anyway */
  if (!buttonsHere()) return Promise.resolve();
  return fetch('/dashboard/buttons', { cache: 'no-store', credentials: 'same-origin' })
    .then(r => { if (r.status === 401) { linksGone(); return null; } return r.json(); })
    .then(m => {
      if (!m) return;
      if (!m.ok || !m.buttons) { if (!BTN) showButtons('The buttons could not be read: ' + (m.error || 'try again in a moment') + '.'); return; }
      buttonsToken = m.token; BTN = m;
      shortcuts(); buttonsList(); buttonChoices();
    })
    .catch(() => { if (!BTN) showButtons('The buttons could not be read: the unit did not answer.'); });
}
function buttonsPost(op, data) {            /* one at a time: a second click does nothing */
  if (buttonsBusy) return Promise.resolve(null);
  buttonsBusy = true; $('btSave').disabled = true;
  const body = 'token=' + encodeURIComponent(buttonsToken || linksToken) + '&op=' + encodeURIComponent(op) + '&data=' + encodeURIComponent(JSON.stringify(data));
  return fetch('/dashboard/buttons', { method: 'POST', cache: 'no-store', credentials: 'same-origin',
                                       headers: { 'Content-Type': 'application/x-www-form-urlencoded' }, body })
    .then(answerOf)
    .then(([status, m]) => {
      if (!m && (status === 403 || status === 401)) { linksGone(); return null; }
      return m || { ok: false, error: 'the unit did not answer as expected' };
    })
    .catch(() => ({ ok: false, error: 'the unit did not answer' }))
    .then(m => { buttonsBusy = false; $('btSave').disabled = false; return m; });
}

/* ---- what a button goes to, in words ---- */
const linkCalled = (section, name) => linkTitle(section) + (name ? ' \u00b7 ' + name : '');
function targetCalled(kind, b) {
  if (kind === 'echolink' && b.call) return b.name ? `${b.name} (${b.call})` : b.call;
  const n = kind === 'dstar' ? 'module ' + (b.target >= 1 && b.target <= 26 ? dstarLetter(b.target) : b.target)
    : kind === 'allstar' || kind === 'echolink' ? 'node ' + b.target : kind === 'fusion' ? 'DG-ID ' + b.target : 'TG ' + b.target;
  return b.name ? `${b.name} (${n})` : n;
}
const buttonLink = (section) => BTN.links.find(l => l.section === section);
const buttonCalled = (b) => linkCalled(b.section, (buttonLink(b.section) || {}).name) + ' \u00b7 ' + targetCalled(b.kind, b);
/* The link as the hotspot program runs it: {slot: the digit that leads there} or {why: nothing can be selected}. b.why is
   what the unit says of its configuration; a change there is in use a little later. */
function buttonNow(b) {
  if (b.why) return { why: b.why };
  if (!S) return { why: 'The hotspot program has not answered yet' };
  if (S.links.some(x => x.link === undefined)) return { why: 'The hotspot program that runs does not know buttons yet: it has to be started again' };
  if (!S.links.some(l => l.link === b.link)) return { why: 'The hotspot program does not run this link: what was saved is not taken over yet, or the link could not be started' };
  const x = S.links.find(l => l.link === b.link && l.dest === b.dest && l.slot >= 0);
  if (!x) return { why: 'The hotspot program has not taken over what was saved under Links yet' };
  return { slot: x.slot };
}

/* ---- on Control ---- */
function shortcuts() {
  if (!buttonsHere() || !BTN) return;
  const sel = S ? S.engine.selected : {}, locked = !!(sel.locked || sel.hard_locked);
  const now = BTN.buttons.map(b => {
    const n = buttonNow(b);
    return { b, why: n.why || '', to: buttonCalled(b), current: !n.why && n.slot === sel.slot && b.target === sel.target && !b.call,
             suppressed: !n.why && locked && n.slot !== sel.slot };
  });
  const what = JSON.stringify(now);
  if (what === shortcutsDrawn) return;      /* the state comes every few seconds: a click in between is not lost */
  shortcutsDrawn = what;
  $('shortcutPanel').hidden = !now.length;
  $('shortcuts').replaceChildren(...now.map(n => {
    const e = document.createElement('button'), title = document.createElement('b'), to = document.createElement('span');
    e.type = 'button';
    e.className = 'shortcut' + (n.current ? ' current' : '') + (n.suppressed ? ' suppressed' : '');
    title.textContent = n.b.title; to.textContent = n.to;
    e.append(title, to);
    if (n.why) { const w = document.createElement('span'); w.className = 'why'; w.textContent = n.why + '.'; e.append(w); e.setAttribute('aria-disabled', 'true'); }
    else e.setAttribute('aria-pressed', String(n.current));
    e.onclick = () => buttonPress(n.b);
    return e;
  }));
}
function shortcutSaid(text) {
  const p = $('shortcutSaid'); p.textContent = text; p.hidden = !text;
  clearTimeout(shortcutSaid._t); if (text) shortcutSaid._t = setTimeout(() => shortcutSaid(''), 15000);
}
function buttonPress(b) {
  const n = buttonNow(b);
  if (n.why || buttonPressed || b.by !== 'number') return;     /* one made from an alias that could not be put right: the unit says why */
  buttonPressed = true; shortcutSaid('');
  const to = { slot: n.slot, link: b.link, dest: b.dest };
  if (b.call) to.call = b.call; else to.target = b.target;
  cmd('select', to).then(r => {
    buttonPressed = false;
    if (r.ok) return;
    shortcutSaid(`${b.title}: ` + (r.error === 'timeout' ? 'the hotspot program did not answer' : r.error) + '.');
    buttonsLoad(); refresh();               /* something is not as it is shown here */
  });
}

/* ---- the Buttons tab ---- */
function buttonsList() {
  const none = document.createElement('p');
  none.className = 'cfg-hint'; none.textContent = 'There are none yet.';
  $('buttonList').replaceChildren(...(BTN.buttons.length ? BTN.buttons.map(b => {
    const row = document.createElement('div'), text = document.createElement('div'), title = document.createElement('b'), to = document.createElement('span');
    const tools = document.createElement('div'), edit = document.createElement('button'), gone = document.createElement('button');
    row.className = 'buttonrow'; tools.className = 'toolbar'; edit.type = gone.type = 'button';
    title.textContent = b.title; to.textContent = buttonCalled(b);
    text.append(title, to);
    if (b.why) { const w = document.createElement('span'); w.className = 'why'; w.textContent = b.why + '.'; text.append(w); }
    edit.textContent = 'Edit'; edit.setAttribute('aria-label', 'Edit ' + b.title); edit.onclick = () => buttonEdit(b);
    const ask = (on) => { clearTimeout(gone._t); gone.className = on ? 'danger' : ''; gone.textContent = on ? 'Remove it?' : 'Remove'; gone.setAttribute('aria-label', (on ? 'Really remove ' : 'Remove ') + b.title); };
    ask(false);
    gone.onclick = () => {
      if (gone.className !== 'danger') { ask(true); gone._t = setTimeout(() => ask(false), 5000); return; }
      ask(false);
      buttonsPost('remove', { id: b.id }).then(m => {
        if (!m) return;
        showButtons(m.ok ? 'Removed.' : 'Not removed: ' + m.error + '.');
        if (m.ok && buttonAt === b.id) buttonEdit(null);
        return buttonsLoad();
      });
    };
    tools.append(edit, gone); row.append(text, tools);
    return row;
  }) : [none]));
}
function option(value, text, off) { const o = document.createElement('option'); o.value = value; o.textContent = text; o.disabled = !!off; return o; }
/* The boxes of the form, as the link that is chosen has them. What is chosen and typed stays, as long as it is there. */
function buttonChoices() {
  const at = $('btLink').value, l = at && buttonLink(at);
  $('btLink').replaceChildren(option('', 'Choose a link\u2026'), ...BTN.links.map(x => option(x.section, x.why || linkCalled(x.section, x.name), x.why)));
  $('btLink').value = l && !l.why ? at : '';
  if (!$('btLink').value) { $('btNumberBox').hidden = true; $('btFor').textContent = ''; return; }
  $('btNumberBox').hidden = false;
  $('btNumberFor').textContent = { allstar: 'Node number', dstar: 'Module (A to Z)', echolink: 'Node number or callsign',
                                   fusion: `DG-ID (${l.low} to ${l.high})` }[l.kind] || 'Talkgroup number';
  $('btNumber').inputMode = l.kind === 'dstar' || l.kind === 'echolink' ? 'text' : 'numeric';
  $('btFor').textContent = `${linkCalled(l.section, l.name)}: ${l.dest}.`;
}
$('btLink').onchange = () => { $('btNumber').value = ''; buttonChoices(); };
function buttonEdit(b) {                    /* null: a new one */
  buttonAt = b ? b.id : '';
  $('buttonHead').textContent = b ? 'Change button' : 'New button';
  $('btSave').textContent = b ? 'Save button' : 'Add button'; $('btCancel').hidden = !b;
  $('btTitle').value = b ? b.title : ''; $('btLink').value = b ? b.section : '';
  /* one made from an alias that could not be put right: what it goes to is chosen again, and nothing is filled in for it */
  $('btNumber').value = !b || b.by !== 'number' ? '' : b.call || (b.kind === 'dstar' ? dstarLetter(b.target) : String(b.target));
  if (BTN) buttonChoices();
  if (b && b.by !== 'number') showButtons(`${b.title}: ${b.why || 'it was made from an alias'}.`);
  if (b) $('btTitle').focus();
}
$('btCancel').onclick = () => buttonEdit(null);
$('buttonForm').onsubmit = (e) => {
  e.preventDefault();
  const l = BTN && buttonLink($('btLink').value);
  if (!l) { showButtons('Choose a link.'); return; }
  if (!$('btNumber').value.trim()) { showButtons('Type where it goes.'); return; }
  buttonsPost('put', { id: buttonAt, title: $('btTitle').value, section: l.section, dest: l.dest, by: 'number',
                       target: $('btNumber').value, call: '' }).then(m => {
    if (!m) return;
    if (!m.ok) { showButtons('Not saved: ' + m.error + '.'); return buttonsLoad(); }
    showButtons(m.saved ? 'Saved. It is on Control, above the links.' : 'No changes: the unit has it so already.');
    buttonEdit(null);
    return buttonsLoad();
  });
};
/* ---- CTCSS: the tab before Radio, behind the setup pages only, for whom the Radio tab is ------------
   The hotspot makes the sub-audible tones itself and finds them in what it receives. Here: which tone
   stands for which talkgroup of which link (the same tone both ways), whether that map is on, whether
   anything is announced, and with which tone. GET /dashboard/radio gives it with the rest of the radio
   ("ctcss"); one POST there, op "ctcss", sets all of it at once. Nothing changes until Save CTCSS. */
let CT = null, ctOpen = false, ctBusy = false, ctList = [], ctAgain = null, ctSaved = '', ctRequest = 0;
const TG_TOP = 4294967295;
function showCtcss(msg) {
  const b = $('ctBanner'); b.hidden = false; b.textContent = msg;
  clearTimeout(showCtcss._t); showCtcss._t = setTimeout(() => { b.hidden = true; }, 15000);
}
/* the choices of a select, made as elements: a link's name is somebody's own words, and is never markup */
const ctChoices = (sel, list) => sel.replaceChildren(...list.map(([v, l]) => option(v, l)));
const ctLinkName = (l) => l.name && l.name !== l.link ? `${l.name} (${l.link})` : l.link;
function ctLoad() {
  const request = ++ctRequest;
  const lost = (why) => {
    if (!ctOpen || request !== ctRequest) return;
    CT = null; ctLock(); showCtcss('The tones could not be read: ' + why + '.');
    clearTimeout(ctAgain);
    ctAgain = setTimeout(() => { if (ctOpen && !CT && !document.hidden) ctLoad(); }, 3000);
  };
  return fetch('/dashboard/radio', { cache: 'no-store', credentials: 'same-origin' })
    .then(r => { if (r.status === 401) { linksGone(); return null; } return r.json(); })
    .then(m => {
      if (!m || !ctOpen || request !== ctRequest) return;
      if (!m.ok) { lost(m.error || 'try again in a moment'); return; }
      radioToken = m.token;
      if (!m.ctcss) { CT = null; ctLock(); showCtcss('The hotspot program that runs does not know these tones yet: it has to be started again.'); return; }
      if (/^The tones could not be read/.test($('ctBanner').textContent)) $('ctBanner').hidden = true;
      CT = m.ctcss;
      ctList = CT.entries.map(e => ({ tone: e.tone, link: e.link, tg: String(e.tg), name: e.name || '' }));
      ctRender();
      ctSaved = ctSnapshot();
      return m.radio;
    })
    .catch(() => lost('the unit did not answer'));
}
/* what is wrong with the list as it stands: '' when it can be saved */
function ctWrong() {
  const seen = new Set(), where = new Set(), known = CT ? CT.links.map(l => l.link) : [];
  for (const r of ctList) {
    if (!/^[0-9]{1,10}$/.test(r.tg) || +r.tg < 1 || +r.tg > TG_TOP) return `The talkgroup for ${r.tone} Hz is a whole number above 0.`;
    if (!known.includes(r.link)) return `${r.tone} Hz stands for a link this unit does not have (${r.link}): take it out, or pick another link.`;
    if (!r.name.trim()) return `Give the memory for ${r.tone} Hz a name.`;
    if (Array.from(r.name.trim()).length > 40) return `Use at most 40 characters for the name of ${r.tone} Hz.`;
    if (seen.has(r.tone)) return `${r.tone} Hz is there twice: a tone stands for one talkgroup.`;
    if (where.has(r.link + ' ' + +r.tg)) return `Talkgroup ${+r.tg} of ${r.link} is there twice: a talkgroup has one tone.`;
    seen.add(r.tone); where.add(r.link + ' ' + +r.tg);
  }
  return '';
}
function ctSay() {
  const why = CT ? ctWrong() : '';
  $('ctWhy').textContent = why; $('ctWhy').hidden = !why;
  ctLock();
}
function ctDraw() {
  const box = $('ctRows'), links = CT.links.map(l => [l.link, ctLinkName(l)]);
  box.replaceChildren();
  ctList.forEach((r, i) => {
    const row = document.createElement('div'); row.className = 'ct-row';
    const tone = document.createElement('select'), link = document.createElement('select'), tg = document.createElement('input'), del = document.createElement('button');
    const name = document.createElement('input');
    name.value = r.name; name.placeholder = 'Name'; name.autocomplete = 'off'; name.required = true; name.setAttribute('aria-label', 'Name');
    name.oninput = () => { r.name = name.value; ctSay(); };
    ctChoices(tone, CT.tones.map(t => [t, t + ' Hz'])); tone.value = r.tone; tone.setAttribute('aria-label', 'Tone');
    ctChoices(link, links.some(l => l[0] === r.link) ? links : links.concat([[r.link, r.link + ' (not on this unit)']])); link.value = r.link; link.setAttribute('aria-label', 'Link');
    tg.value = r.tg; tg.inputMode = 'numeric'; tg.autocomplete = 'off'; tg.placeholder = 'Talkgroup'; tg.setAttribute('aria-label', 'Talkgroup');
    del.type = 'button'; del.textContent = 'Remove';
    tone.onchange = () => { r.tone = tone.value; ctSay(); };
    link.onchange = () => { r.link = link.value; ctSay(); };
    tg.oninput = () => { r.tg = tg.value.trim(); ctSay(); };
    del.onclick = () => { if (ctBusy) return; ctList.splice(i, 1); ctDraw(); };
    row.memoryName = name; row.tone = tone; row.link = link; row.tg = tg; row.del = del;
    row.append(name, tone, link, tg, del);
    box.appendChild(row);
  });
  $('ctNone').hidden = ctList.length > 0;
  ctSay();
}
function ctRender() {
  $('ctMap').checked = CT.map; $('ctAnnounce').checked = CT.announce;
  $('ctAnnFollow').checked = CT.announce_follow === true;
  ctChoices($('ctAnnTone'), [['radio', 'The radio\u2019s own tone'], ['off', 'No tone']].concat(CT.tones.map(t => [t, t + ' Hz'])));
  $('ctAnnTone').value = CT.announce_tone;
  $('ctRadioTone').textContent = CT.radio_tone === 'off' ? 'None: nothing is sent with a tone unless it has one here, and everybody is heard.' : CT.radio_tone + ' Hz';
  $('ctSoft').textContent = CT.software ? 'The hotspot program, in software. The radio module is set to no tone.'
    : 'The radio module itself, as the configuration of this unit says ([ctcss] software = off): the list above and the tone for announcements do nothing until that is changed.';
  ctDraw();
}
function ctLock() {
  const on = !!CT && !ctBusy;
  ['ctMap', 'ctAnnounce', 'ctAnnFollow'].forEach(id => { $(id).disabled = !on; });
  $('ctAnnTone').disabled = !on || $('ctAnnFollow').checked;
  $('btnCtAdd').disabled = !(on && CT.links.length && ctList.length < CT.tones.length);
  $('btnCtcss').disabled = !(on && !ctWrong());
  for (const id of Object.keys(CT_FILES)) $(id).disabled = $('btnCtcss').disabled || !ctList.length;
  Array.from($('ctRows').children).forEach(row => { [row.memoryName, row.tone, row.link, row.tg, row.del].forEach(e => { if (e) e.disabled = !on; }); });
}
$('ctAnnFollow').onchange = ctLock;
$('btnCtAdd').onclick = () => {
  if (!CT || ctBusy || !CT.links.length) return;
  const free = CT.tones.find(t => !ctList.some(r => r.tone === t));
  if (!free) return;
  ctList.push({ tone: free, link: CT.links[0].link, tg: '', name: '' });
  ctDraw();
};
function ctOptions() {
  return { map: $('ctMap').checked, announce: $('ctAnnounce').checked, announce_tone: $('ctAnnTone').value,
           announce_follow: $('ctAnnFollow').checked };
}
function ctSnapshot() {
  // Keep the text as typed. Even an invalid talkgroup can coerce to the saved number.
  return JSON.stringify([ctOptions(), ctList]);
}
function ctUnsaved() {
  return ctOpen && !!CT && ctSnapshot() !== ctSaved;
}
async function ctSave(format) {
  if (!CT || ctBusy || ctWrong()) return false;
  const entries = ctList.map(r => ({ tone: r.tone, link: r.link, tg: +r.tg, name: r.name.trim() }));
  ctBusy = true; ctLock();
  try {
    const m = await radioPost('ctcss', { ...ctOptions(), entries });
    if (!m || !m.ok) {
      showCtcss('Not saved: ' + (m ? m.error || 'that did not work' : 'you are signed out of this unit') + '.');
      return false;
    }
    ctSaved = ctSnapshot();
    showCtcss(m.changed === false ? 'No changes: the unit has it so already.' : 'Saved. It counts from the next over on, and after a restart too.');
    const radio = await ctLoad();
    if (format && CT) {
      if (!radio || !Number.isInteger(radio.rx_hz) || !Number.isInteger(radio.tx_hz) || radio.rx_hz <= 0 || radio.tx_hz <= 0) {
        showCtcss('Saved, but the radio frequencies could not be read. Try the download again.');
      } else if (ctWrong() || ctList.length !== entries.length || entries.some(e =>
        !ctList.some(r => r.tone === e.tone && r.link === e.link && +r.tg === e.tg && r.name === e.name))) {
        showCtcss('The saved tones have changed. Check them before downloading.');
      } else {
        ctDownload(format, radio, ctList);
      }
    }
    return true;
  } finally {
    ctBusy = false; ctLock();
  }
}
$('btnCtcss').onclick = () => ctSave();
const CT_FILES = {
  ctChirp: 'smartspot-tones-chirp.csv', ctIcom: 'SMARTSPOT_RPTLIST.csv',
  ctYaesu: 'smartspot-tones-yaesu-adms14.csv', ctCsv: 'smartspot-tones.csv',
};
for (const id of Object.keys(CT_FILES)) $(id).onclick = () => ctSave(id);

/* on0 public-export layouts. Each mapped tone gets its own memory, even
   when two names match. The handheld receives the hotspot's output and
   transmits on its input. Do the split arithmetic in whole Hz. */
const CT_HEADERS = {
  ctChirp: 'Location,Name,Frequency,Duplex,Offset,Tone,rToneFreq,cToneFreq,DtcsCode,DtcsPolarity,RxDtcsCode,CrossMode,Mode,TStep,Skip,Power,Comment,URCALL,RPT1CALL,RPT2CALL,DVCODE',
  ctIcom: 'Group No,Group Name,Name,Sub Name,Repeater Call Sign,Gateway Call Sign,Frequency,Dup,Offset,Mode,TONE,Repeater Tone,RPT1USE,Position,Latitude,Longitude,UTC Offset',
  ctCsv: 'callsign,association,kind,direction,frequency_mhz,input_mhz,shift_mhz,mode,modulation,network,modes,ctcss_in_hz,ctcss_out_hz,tone_burst,squelch_only,symbol_rates,max_power_w,gain_dbd,polarisation,online,status_note,locator,town,latitude,longitude,altitude_m,antenna_height_m,antenna_pattern,solar_powered,receive_only,website,info',
};
function ctField(value) {
  const s = String(value);
  return /[",\r\n]/.test(s) ? '"' + s.replace(/"/g, '""') + '"' : s;
}
function ctFile(format, radio, entries) {
  const out = radio.tx_hz / 1e6, input = radio.rx_hz / 1e6, shift = (radio.rx_hz - radio.tx_hz) / 1e6;
  const offset = Math.abs(shift), sign = shift > 0 ? '+' : shift < 0 ? '-' : '';
  const rows = format === 'ctYaesu' ? [] : [CT_HEADERS[format]];
  const add = fields => rows.push(fields.map(ctField).join(','));
  entries.forEach((e, i) => {
    const name = Array.from(e.name).slice(0, 16).join(''), tg = 'TG ' + e.tg;
    switch (format) {
      case 'ctChirp':
        add([i, name, out.toFixed(6), sign, offset.toFixed(6), 'TSQL', e.tone, e.tone, '023', 'NN', '023', 'Tone->Tone',
             radio.wide ? 'FM' : 'NFM', '5.00', '', '', tg, '', '', '', '']);
        break;
      case 'ctIcom':
        add([1, 'SmartSPOT', name, tg, '', '', out.toFixed(4), sign ? 'DUP' + sign : 'OFF', offset,
             'FM', 'TSQL', e.tone + 'Hz', 'Yes', 'None', '', '', '']);
        break;
      case 'ctYaesu':
        add([i + 1, 'OFF', out, input, offset, sign ? sign + 'RPT' : 'OFF', 'ON', 'FM', 'FM', 'ON', name,
             'TONE SQL', e.tone + ' Hz', '023', 'RX Normal TX Normal', '1600 Hz', 'RX 00', 'TX 00', 'High (5W)',
             'OFF', 'ON', out < 146 ? '5.0KHz' : '12.5KHz', ...Array(30).fill('OFF'), '', 0]);
        break;
      case 'ctCsv':
        // Use the station name and info columns for the memory name and TG.
        add([/^[=+@-]/.test(e.name) ? "'" + e.name : e.name, '', '', 'OUTPUT', out, input, shift, 'FM', '', e.link, '',
             e.tone, e.tone, false, false, ...Array(14).fill(''), false, '', tg]);
        break;
    }
  });
  if (format === 'ctYaesu') {
    while (rows.length < 900) add([rows.length + 1, ...Array(52).fill(''), 0]);
  }
  return rows.join('\r\n') + '\r\n';
}
function ctDownload(format, radio, entries) {
  const file = new Blob([ctFile(format, radio, entries)], { type: 'text/csv;charset=utf-8' });
  const a = document.createElement('a');
  a.download = CT_FILES[format]; a.href = URL.createObjectURL(file);
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}
function ctShown(on) {
  if (on === ctOpen) return;
  ctOpen = on;
  if (on) { CT = null; ctList = []; $('ctRows').replaceChildren(); ctLock(); ctLoad(); }
}

/* ---- RADIO: the Radio tab, behind the setup pages only ------------------------------------------
   GET /dashboard/radio: what the radio has and what may be set; POST: one change, with the token
   that came with it. A slider or a field changes nothing by itself: only its button does. Loading
   this page, opening the tab and what comes in over the WebSocket send nothing but the question for
   the receive level; the transmitter is keyed by a click on one of the two test buttons alone, for
   tones which this page has to keep alive and the unit ends by its own clock. */
let radioToken = '', radioBusy = false, RAD = null, radioOpen = false, lookTimer = null, clipAt = 0;
let radioFilled = false, radioAgain = null, calLook = null;        /* filled: what there is to type in has the unit's values since the tab was opened */
const mhz = (hz) => { const s = (hz / 1e6).toFixed(6); return s.replace(/0{1,2}$/, ''); };

function showRadio(msg) {
  const b = $('radioBanner'); b.hidden = false; b.textContent = msg;
  clearTimeout(showRadio._t); showRadio._t = setTimeout(() => { b.hidden = true; }, 15000);
}
function radioLoad(keepForm) {
  const lost = (why) => {                          /* nothing to work until there is an answer; asked again while somebody looks */
    RAD = null; radioLock(); showRadio('The radio could not be read: ' + why + '.');
    clearTimeout(radioAgain);
    radioAgain = setTimeout(() => { if (radioOpen && !RAD && !document.hidden) radioLoad(keepForm); }, 3000);
  };
  return fetch('/dashboard/radio', { cache: 'no-store', credentials: 'same-origin' })
    .then(r => { if (r.status === 401) { linksGone(); return null; } return r.json(); })
    .then(m => {
      if (!m) return;
      if (!m.ok || !m.radio) { lost(m.error || 'try again in a moment'); return; }
      if (/^The radio could not be read/.test($('radioBanner').textContent)) $('radioBanner').hidden = true;
      radioToken = m.token; RAD = m; radioRender(keepForm && radioFilled);
    })
    .catch(() => lost('the unit did not answer'));
}
function radioPost(op, data, last) {                        /* the session has one token: both GETs give the same */
  const body = 'token=' + encodeURIComponent(radioToken || linksToken) + '&op=' + encodeURIComponent(op) + '&data=' + encodeURIComponent(JSON.stringify(data));
  return fetch('/dashboard/radio', { method: 'POST', cache: 'no-store', credentials: 'same-origin', keepalive: !!last,
                                     headers: { 'Content-Type': 'application/x-www-form-urlencoded' }, body })
    .then(r => r.text().then(t => { let m = null; try { m = JSON.parse(t); } catch (_) {} return [r.status, m]; }))
    .then(([status, m]) => {
      if (!m && (status === 403 || status === 401)) { linksGone(); return null; }
      return m || { ok: false, error: 'the unit did not answer as expected' };
    })
    .catch(() => ({ ok: false, lost: true, error: 'the unit did not answer' }));
}
function levelText(l, v) {
  if (l.db == null) return v + ' %';
  const db = l.db + (v - l.value) * l.db_step;
  return (db > 0 ? '+' : db < 0 ? '\u2212' : '') + Math.abs(db).toFixed(1) + ' dB';
}
/* the output level of the TI codec is the gain of its analog line-out driver; that of the WM8960 is a share of its range, and says nothing in dB */
const LINE_OUT = 'Each step is 1 dB of line-out gain. 0.0 dB is the default. +12.0 dB is the top, and past it the module compresses instead of deviating further.';
function radioLevels(keepForm) {
  [['input', 'inLevel', 'inVal'], ['output', 'outLevel', 'outVal']].forEach(([k, id, val]) => {
    const l = RAD && RAD.audio[k], s = $(id), was = s.value;
    if (!l) { $(val).textContent = RAD ? 'not known for this sound card' : ''; return; }
    s.min = l.min; s.max = Math.max(l.max, l.value); s.step = 1;
    s.value = keepForm && s.dataset.dirty ? was : l.value;
    if (!keepForm) delete s.dataset.dirty;
    const say = () => { const t = levelText(l, +s.value) + (+s.value !== l.value ? ' (now ' + levelText(l, l.value) + ')' : ''); $(val).textContent = t; s.setAttribute('aria-valuetext', t); };
    s.oninput = () => { s.dataset.dirty = '1'; say(); };
    say();
  });
  const o = RAD && RAD.audio.output, line = !!o && o.key === 'ti_lo_gain';
  $('outFor').textContent = line ? LINE_OUT : ''; $('outFor').hidden = !line;
}
/* the module's squelch level: 1..8 from here; 0 only when a configuration has it by hand, shown as it is, and not applied as 1 */
function radioSquelch(keepForm) {
  const s = $('sqLevel'), q = RAD && RAD.radio.squelch, was = s.value;
  if (q == null) {
    $('sqVal').textContent = RAD ? 'not known: the hotspot program that runs does not tell it, and has to be started again' : '';
    $('sqFor').textContent = ''; return;
  }
  s.min = 1; s.max = 8; s.step = 1;
  s.value = keepForm && s.dataset.dirty ? was : Math.max(1, q);
  if (!keepForm) delete s.dataset.dirty;
  const now = q === 0 ? '0, set by hand: always open' : String(q);
  const say = () => {
    const v = +s.value, t = !s.dataset.dirty ? now : v + (v !== q ? ' (now ' + now + ')' : '');
    $('sqVal').textContent = t; s.setAttribute('aria-valuetext', t);
  };
  s.oninput = () => { s.dataset.dirty = '1'; say(); radioLock(); };
  say();
  $('sqFor').textContent = q === 0 ? 'This unit\u2019s configuration has squelch 0: the module is always open, and the voice gate alone keeps noise off the network. It stays so until you choose a level from 1 to 8 and apply it.' : '';
}
const MODEL_UNKNOWN = $('radioModel').textContent;
function radioRender(keepForm) {
  const r = RAD.radio;
  radioFilled = true;
  radioLevels(keepForm);
  radioSquelch(keepForm);
  if (!keepForm) {
    $('chRx').value = mhz(r.rx_hz); $('chTx').value = mhz(r.tx_hz); $('chRx').dataset.prev = $('chRx').value;
    $('chWide').value = r.wide ? 'wide' : 'narrow';
    $('chTone').innerHTML = ['off'].concat(r.tones).map(t => `<option value="${esc(t)}">${t === 'off' ? 'Off' : esc(t) + ' Hz'}</option>`).join('');
    $('chTone').value = r.tx_tone;
    $('chBand').value = r.band_set || 'auto';
    $('smProfile').value = RAD.smeter ? RAD.smeter.profile : 'dummy';
  }
  smSay();
  $('radioFw').textContent = r.firmware || 'It did not say.';
  $('radioModel').textContent = r.model || MODEL_UNKNOWN;     /* named by the unit, by its owner's rule (radio.py), or not known */
  $('bandNow').textContent = r.band === 'vhf' ? 'VHF (2 m)' : 'UHF (70 cm)';
  $('bandFrom').textContent = BAND_FROM[r.band_from] || 'The channel that is set.';
  const warn = [r.band_set && r.board_band !== 'none' && r.board_band !== r.band ? `The board says ${r.board_band.toUpperCase()}.` : '',
                bandOf(r.rx_hz / 1e6) !== r.band || bandOf(r.tx_hz / 1e6) !== r.band ? 'The channel that is set is not in this band: correct one of the two.' : ''].filter(Boolean);
  $('bandWarn').textContent = warn.join(' '); $('bandWarn').hidden = !warn.length;
  chanSay();
  testRead();
  if (RAD.cal && !calId && !calAsked) {            /* look again until that one is over */
    calElse = true; calSaid(RAD.cal_stuck ? CAL_STUCK : 'The input gain is being calibrated from another page.', RAD.cal_stuck ? 'bad' : '');
    clearTimeout(calLook); calLook = setTimeout(() => { if (radioOpen && !calId && !calAsked) radioLoad(true); }, 3000);
  } else if (calElse) { calElse = false; calSaid('', ''); }
  radioLock();
}
/* the band: what says which one is in use (src/config.h), and what may be set for the one that is picked here, saved or not yet */
const BAND_FROM = { manual: 'Manual: it was chosen here, or in the configuration.', board: 'Board: it tells its band itself.',
  channel: 'Channel: in Auto, a VHF channel that is set stays as it is.', default: 'Default: the board does not tell its band, and Auto is UHF then.' };
const bandOf = (mhz) => { const f = parseFloat(String(mhz).replace(',', '.')); return f < 300 ? 'vhf' : f >= 300 ? 'uhf' : ''; };
function bandPicked() {
  const r = RAD.radio, pick = $('chBand').value;
  return !r.band_set ? r.band : pick !== 'auto' ? pick : r.board_band !== 'none' ? r.board_band :
    bandOf(r.rx_hz / 1e6) === 'vhf' && bandOf($('chRx').value) === 'vhf' ? 'vhf' : 'uhf';
}
function chanSay() {
  if (!RAD) { $('chanFor').textContent = ''; return; }
  const r = RAD.radio, b = bandPicked(), B = b.toUpperCase(), lim = r.band_set ? r.limits[b] : r.min_hz <= r.max_hz ? [r.min_hz, r.max_hz] : null;
  const fits = bandOf($('chRx').value) === b && bandOf($('chTx').value) === b;
  $('chanFor').textContent = (!r.band_set ? 'The band can be chosen once the hotspot program has been started again: the one that runs does not know this yet. ' : '') +
    (!lim ? `The limits in this unit\u2019s configuration leave no frequency to set in ${B}.` :
      `${B} may be set from ${mhz(lim[0])} to ${mhz(lim[1])} MHz, ${r.own_limits ? 'the limits in this unit\u2019s configuration' : 'the amateur band'}.` +
      (b !== r.band && !fits ? ` Give a receive and a transmit frequency for ${B}. The radio module has to be made for that band: one that does not take them stays on the channel it has.` : ''));
}
$('chBand').onchange = chanSay;
/* what the S-meter makes of the RSSI for the one that is picked here, saved or not yet (smLevel) */
function smSay() {
  const s = RAD && RAD.smeter;
  $('smFor').textContent = !RAD ? '' : !s ? 'The hotspot program that runs does not know this yet: it has to be started again.' :
    $('smProfile').value === 'external' ? `RSSI ${SM_EXT.lo} is S1 and ${SM_EXT.hi} is S9+60: the scale of a TailChaser simplex station, not calibrated for this unit.` :
      `RSSI ${s.lo} is S1 (100 mW) and ${s.hi} is S9+40 (5 W) into a dummy load: the two values in this unit\u2019s configuration. They are kept with External antenna too.`;
}
$('smProfile').onchange = smSay;
$('btnSmeter').onclick = () => radioSave('smeter', { profile: $('smProfile').value }, (m) =>
  `The S-meter is read for ${m.profile === 'external' ? 'an external antenna' : 'a dummy load'} now, and after a restart too.`);
function radioLock() {
  const on = !!RAD && !radioBusy && !testOn() && !calId && !calAsked && !RAD.cal;
  $('inLevel').disabled = $('btnInput').disabled = !(on && RAD.audio.input);
  $('outLevel').disabled = $('btnOutput').disabled = !(on && RAD.audio.output);
  ['chRx', 'chTx', 'chWide', 'chTone', 'btnChannel'].forEach(id => { $(id).disabled = !on; });
  const sq = on && RAD.radio.squelch != null;
  $('sqLevel').disabled = !sq;
  $('btnSquelch').disabled = !(sq && (RAD.radio.squelch !== 0 || $('sqLevel').dataset.dirty));
  $('chBand').disabled = !(on && RAD.radio.band_set);
  $('smProfile').disabled = $('btnSmeter').disabled = !(on && RAD.smeter);
  testShow(on);
  $('btnCal').textContent = calId || calAsked ? 'Cancel' : 'Calibrate';
  $('btnCal').className = calId || calAsked ? 'danger' : 'go';
  $('btnCal').disabled = calId || calAsked ? false : !(on && RAD.audio.input);
  parrotShow();
  defShow();
}
function radioSave(op, data, done) {
  if (radioBusy || testOn() || calId || calAsked) return;
  radioBusy = true; radioLock();
  radioPost(op, data).then(m => {
    radioBusy = false;
    if (!m) return;
    if (!m.ok) { radioLock(); showRadio('Not saved: ' + (m.error || 'that did not work') + '.'); if (op === 'squelch') radioLoad(true); return; }
    showRadio(m.changed === false ? 'No changes: the radio has it so already.' : done(m));
    return radioLoad(false);
  });
}
$('btnInput').onclick = () => radioSave('level', { which: 'input', value: +$('inLevel').value }, () => 'The input gain is set, and kept.');
$('btnOutput').onclick = () => radioSave('level', { which: 'output', value: +$('outLevel').value }, () => 'The output level is set, and kept.');
$('btnSquelch').onclick = () => radioSave('squelch', { level: +$('sqLevel').value, was: RAD.radio.squelch },
  (m) => 'The squelch is ' + m.squelch + ' now, and kept.' + (m.read_back === false ? ' This module took it, but cannot be read back to make sure.' : ''));
$('chRx').oninput = () => { const r = $('chRx'), t = $('chTx'); if (t.value === r.dataset.prev) t.value = r.value; r.dataset.prev = r.value; chanSay(); };   /* simplex: one goes with the other */
$('chTx').oninput = chanSay;
$('btnChannel').onclick = () => radioSave('channel', { rx: $('chRx').value.trim().replace(',', '.'), tx: $('chTx').value.trim().replace(',', '.'),
  wide: $('chWide').value === 'wide', tone: $('chTone').value, ...(RAD.radio.band_set ? { band: $('chBand').value } : {}) },
  (m) => m.retuned === false ? 'The band is kept. The radio stays on the channel it has.' : 'The radio is on the new channel, and keeps it.' +
  (m.read_back ? '' : ' This module took it, but cannot be read back to make sure.') + (m.output_followed ? '' : ' The output level for this bandwidth could not be set.'));

/* the receive level: asked for while this tab is open and in view, and not otherwise */
function radioLook() { if (radioOpen && !document.hidden) sendRaw({ cmd: 'level' }); }
function radioLevel(m) {
  if (!radioOpen) return;
  const pos = (db) => Math.max(0, Math.min(100, (db + 60) / 60 * 100));
  const now = Date.now();
  if (m.carrier && m.clipped > 0) clipAt = now;
  const own = !!calId || !!(RAD && RAD.cal);           /* it listens at a gain of its own: too loud there is no fault */
  const clip = now - clipAt < 2000 && !own;
  $('rxRms').style.width = (m.carrier ? pos(m.rms_db) : 0) + '%';
  $('rxPeak').style.left = (m.carrier ? pos(m.peak_db) : 0) + '%';
  $('rxMeter').classList.toggle('hot', clip); $('rxMeter').classList.toggle('none', !m.carrier);
  const t = m.carrier ? `peak ${(+m.peak_db).toFixed(1)} dBFS, average ${(+m.rms_db).toFixed(1)} dBFS` + (own ? ', at the gain it calibrates with' : '') : 'no carrier';
  $('rxRead').textContent = t; $('rxClip').hidden = !clip;
  $('rxMeter').setAttribute('aria-valuenow', m.carrier ? Math.max(-60, Math.round(m.peak_db)) : -60);
  $('rxMeter').setAttribute('aria-valuetext', t + (clip ? ', clipping' : ''));
}
function radioShown(on) {
  if (on === radioOpen) return;
  radioOpen = on;
  clearInterval(lookTimer); lookTimer = null;
  if (on) { RAD = null; radioFilled = false; radioLock();          /* nothing to work until the unit has said what it has now */
    radioLevel({ carrier: false }); radioLook(); lookTimer = setInterval(radioLook, 2500); radioLoad(false); }
  else { testStop(true); calStop(true); $('testReady').checked = false; testSaid = ''; calSaid('', ''); }
}

/* the calibration of the input gain. The unit listens, keeps the time and sets the gain; this page asks how far
   it is, and says so. The unit gives up by itself, with nothing changed, when nobody asks any more. */
let calId = '', calAsked = false, calTimer = null, calElse = false;
const CAL_STUCK = 'The codec did not take back the input gain it had: nothing is received or transmitted until it does. Restart the hotspot program.';
function calSaid(text, how) {
  const r = $('calResult'); r.textContent = text; r.hidden = !text; r.className = 'cal-result ' + how;
}
function calShow(m) {
  const run = m.phase === 'measure', s = Math.ceil(m.left_ms / 1000);
  $('calSay').textContent = run ? 'Keep talking normally into your radio.' :
    m.downs ? 'Keep talking: the input gain is being turned down to your voice.' : 'Press the PTT of your radio now and speak normally into it.';
  $('calLeft').textContent = run ? `${s} s to go` + (m.voice_ms < m.need_ms ? '' : ', your voice is heard well') : `waiting for your voice, ${s} s at most; then 20 seconds`;
  const done = run ? Math.max(0, 20 - m.left_ms / 1000) : 0;
  $('calDone').style.width = done * 5 + '%'; $('calBar').setAttribute('aria-valuenow', Math.round(done));
}
function calOver(text, how) {
  clearInterval(calTimer); calTimer = null; calId = ''; calAsked = false;
  $('calRun').hidden = true; calSaid(text, how); radioLock();
}
function calStop(last) {
  if (!calId && !calAsked) return;
  const id = calId;
  calOver('Cancelled. The input gain is what it was.', '');
  if (id) radioPost('cal-stop', { id }, last).then(() => { if (!last && radioOpen) radioLoad(true); });      /* it says whether the codec took its gain back */
}
function calResult(m) {
  if (m.stuck) { calOver(m.why + '.', 'bad'); radioLoad(false); return; }
  if (m.why) return calOver(m.why + '. The input gain was not changed.', 'bad');
  const at = (v, db) => db == null ? v + ' %' : levelText({ value: v, db, db_step: 0 }, v);
  const loud = m.loud_db == null ? '' : ` The loudest syllables were at ${levelText({ value: 0, db: m.loud_db, db_step: 0 }, 0)}FS.`;
  calOver((m.changed ? `Done: the input gain went from ${at(m.from, m.from_db)} to ${at(m.to, m.to_db)}, and is kept.`
                     : `Done: the input gain is right as it is, ${at(m.to, m.to_db)}.`) + loud, 'good');
  radioLoad(false);
}
function calKeep() {
  const id = calId;
  if (calKeep.busy) return;
  calKeep.busy = true;
  radioPost('cal-keep', { id }).then(m => {
    calKeep.busy = false;
    if (calId !== id) return;
    if (!m) { calOver('You are signed out. The input gain was not changed.', 'bad'); return; }
    if (!m.ok) { calOver('It did not work: ' + m.error + '.', 'bad'); radioPost('cal-stop', { id }); radioLoad(false); return; }
    if (m.phase === 'over') calResult(m); else calShow(m);
  });
}
$('btnCal').onclick = (e) => {
  if (calId || calAsked) { calStop(); return; }
  if (!e.isTrusted || radioBusy || testOn() || !RAD || RAD.cal || !RAD.audio.input) return;
  calAsked = true; calSaid('', ''); radioLock();
  radioPost('cal-start', {}).then(m => {
    if (!calAsked) { if (m && m.ok) radioPost('cal-stop', { id: m.id }, true); return; }      /* left or cancelled meanwhile */
    calAsked = false;
    if (!m || !m.ok) { calOver(m ? 'It was not started: ' + m.error + '.' : '', 'bad'); return; }
    calId = m.id; $('calRun').hidden = false; calShow(m); radioLock();
    calKeep.busy = false; calTimer = setInterval(calKeep, 500);
  });
};

/* the output test: one tone, or two at once. What is on, and for how long yet, is what the unit says: RAD.test, and its answer to
   every test-keep; the clock here only counts down in between. This page keeps on what was started on it and nothing else. A test
   from another page is shown and can be stopped. Nothing here starts one but the click on its button. */
const TONES = { one: ['btnTone', 'Send tone', '1 kHz'], two: ['btnTwoTone', 'Send 2 tone', '700 + 1900 Hz'] };
const TEST_KEEP = 600;                             /* ms; the unit ends it when it hears nothing for 2000 */
let testMode = '', testId = '', testAsked = false; /* the one that was started here, until the unit has said that it is over */
let testRun = 0, testEnd = 0, testNext = 0, testTimer = null, testKeeps = 0, testLook = null, testSaid = '';
const testOn = () => testMode || (RAD && RAD.test.mode) || '';       /* 'one', 'two' or '' */
const testPost = (op, data, ms, last) => Promise.race([radioPost(op, data, last),
  new Promise(r => setTimeout(() => r({ ok: false, lost: true, error: 'the unit did not answer' }), ms))]);

function testCount() {
  const s = testOn() && testEnd ? Math.max(0, Math.ceil((testEnd - performance.now()) / 1000)) : -1;
  $('testLeft').textContent = s < 0 ? '' : Math.floor(s / 60) + ':' + String(s % 60).padStart(2, '0') + ' left at most';
}
function testTick() {
  testCount();
  if (testId && performance.now() >= testNext) { testNext = performance.now() + TEST_KEEP; testKeep(); }
}
function testShow(on) {                            /* on: nothing else is at the radio now */
  const t = RAD && RAD.test, can = on && t.allowed && t.mode != null, now = testOn();
  Object.entries(TONES).forEach(([mode, [id, label]]) => {
    const b = $(id);
    b.textContent = now === mode ? 'Stop' : label;
    b.classList.toggle('stop', now === mode);
    b.disabled = now !== mode && !(can && $('testReady').checked);
  });
  $('testReady').disabled = !can;
  $('testState').textContent = testMode || !t ? testSaid : now ? `transmitting ${TONES[now][2]}, from another page` :
    !t.allowed ? (t.policy === 'default' ? 'Only from the unit\u2019s own network.' : 'Switched off on this unit.') :
      t.mode == null ? 'The hotspot program has to be started again first.' : testSaid;
  if (!now) { clearInterval(testTimer); testTimer = null; } else if (!testTimer) testTimer = setInterval(testTick, 200);
  testCount();
}
function testRead() {                              /* after every look at the radio; what was started here has answers of its own */
  clearTimeout(testLook);
  if (testMode) return;
  testEnd = RAD.test.mode ? performance.now() + RAD.test.left_ms : 0;
  if (RAD.test.mode) testLook = setTimeout(() => { if (radioOpen && !testMode && !document.hidden) radioLoad(true); }, 1500);
}
function testOver(why) {
  testMode = testId = ''; testAsked = false; testEnd = 0;
  $('testReady').checked = false;                  /* to be said again for another one */
  testSaid = why; radioLock();
}
/* Stops what is on, whoever started it. last: this page goes away or out of view, and ends only what is its own. */
function testStop(last) {
  if (last ? !testMode : !testOn()) return;
  const run = ++testRun, own = !!testMode;
  testMode = testOn(); testId = ''; testAsked = false; testEnd = 0; testSaid = 'stopping';
  $('testReady').checked = false; radioLock();
  testPost('test-stop', {}, 5000, last).then(m => {
    if (run !== testRun) return;
    if (m && m.ok && RAD) RAD.test.mode = '';      /* so it says */
    testOver(m && m.ok ? 'stopped' : m && own ? 'The unit did not answer. The tone ends by itself within 2 s.' : '');
    if (m && !m.ok && !own) showRadio('It was not stopped: ' + m.error + '.');
    if (m && radioOpen) radioLoad(true);
  });
}
function testKeep() {
  const id = testId;
  if (testKeeps > 2) return;                       /* there are enough under way */
  testKeeps++;
  testPost('test-keep', { id }, 3000).then(m => {
    testKeeps--;
    if (testId !== id) return;
    if (!m || !m.ok) { testStop(); return; }
    if (!m.left_ms) { testOver('ended: ' + (m.ended || 'done')); radioLoad(true); return; }
    testEnd = Math.min(testEnd, performance.now() + m.left_ms); testCount();
  });
}
function testClick(mode, e) {
  if (testOn() === mode) { testStop(); return; }
  if (!e.isTrusted || testOn() || radioBusy || calId || calAsked || !RAD || RAD.cal || !RAD.test.allowed || RAD.test.mode !== '' || !$('testReady').checked) return;
  const run = ++testRun;
  testMode = mode; testAsked = true; testEnd = 0; testSaid = 'asking the unit'; radioLock();
  testPost('test-start', { mode, ready: true }, 10000).then(m => {
    if (run !== testRun || !testAsked) { if (m && m.ok) radioPost('test-stop', {}, true); return; }      /* left or stopped meanwhile */
    if (m && m.lost) { testStop(); return; }       /* it may be on all the same */
    if (!m || !m.ok) { testOver(''); if (m) { showRadio('No test: ' + m.error + '.'); radioLoad(true); } return; }
    testAsked = false; testId = m.id; testEnd = performance.now() + m.left_ms; testNext = 0;
    testSaid = 'transmitting ' + TONES[mode][2]; radioLock(); testTick();
  });
}
$('testReady').onchange = radioLock;
$('btnTone').onclick = (e) => testClick('one', e);
$('btnTwoTone').onclick = (e) => testClick('two', e);
/* the engine's state, as the WebSocket tells it: when a test begins or ends somewhere, and when the connection is there again (with a
   hotspot program that was started anew, it may be), the unit is asked what there is now */
function testHint(state) {
  const on = state === 'test';
  if (on !== testHint.on && radioOpen && !testMode) radioLoad(true);
  testHint.on = on;
}
/* ---- the internal parrot: the same switch as #2# on the radio (tests/web/parrot_test.js). Whether it is armed is the unit's
   word: with every look at the radio, and over the WebSocket whenever #2# or this page switches it. A real click asks, once,
   for the other one of what is shown; nothing else asks for anything. Arming keys nothing: the next over on the radio is played
   back when it ends. It is not armed through the HTTPS frontend (portal.py), and not while something else has the radio. */
let parrotAsked = false;
function parrotShow() {
  if (!$('btnParrot')) return;                      /* no Radio tab in this page: the hotspot program's own, or a guest's */
  const p = RAD && RAD.parrot, playing = !!(p && p.armed && p.playing);
  $('parrotState').textContent = !RAD ? '' : !p ? 'The hotspot program that runs does not know this yet: it has to be started again.' :
    playing ? 'Playing your over back on the air now.' : p.armed ? 'Armed: your next over on the radio is played back when you unkey.' : 'Off.';
  const b = $('btnParrot');
  b.textContent = p && p.armed ? (playing ? 'Stop and disarm' : 'Disarm parrot') : 'Arm parrot';
  b.className = p && p.armed ? 'danger' : 'go';
  b.disabled = !p || parrotAsked || (!p.armed && (RAD.front || radioBusy || testOn() || !!calId || calAsked || !!RAD.cal));
  const far = !!(p && RAD.front && !p.armed);
  $('parrotWhy').hidden = !far;
  $('parrotWhy').textContent = far ? 'Through the HTTPS frontend it can be disarmed only: arm it from the local network.' : '';
  const codes = ((S && S.dtmf) || []).filter(x => x && x.action === 'parrot').map(x => '#' + x.code + '#');
  $('parrotCodes').textContent = codes.length ? 'On the radio: ' + codes.join(' or ') + '.' : '';
}
function parrotSaid(armed) {                        /* the unit's word, wherever it came from */
  if (!RAD || !RAD.parrot) return;                  /* the Radio tab has not read the radio (yet): it reads it when it opens */
  RAD.parrot.armed = !!armed;
  if (!armed) RAD.parrot.playing = false;
  parrotShow();
}
function parrotPlaying(state) {                     /* the engine's state: 'parrot' while an over is played back */
  if (!RAD || !RAD.parrot) return;
  RAD.parrot.playing = state === 'parrot';
  parrotShow();
}
$('btnParrot').onclick = (e) => {
  const p = RAD && RAD.parrot;
  if (!e.isTrusted || !p || parrotAsked || $('btnParrot').disabled) return;
  const on = !p.armed;
  parrotAsked = true; parrotShow();
  radioPost('parrot', { on }).then(m => {
    parrotAsked = false;
    if (!m) { parrotShow(); return; }
    if (!m.ok) { parrotShow(); showRadio((on ? 'Not armed: ' : 'Not disarmed: ') + (m.error || 'that did not work') + '.'); return; }
    parrotSaid(m.armed);
    showRadio(m.armed ? 'The internal parrot is armed: key up, talk, and unkey to hear yourself.' : 'The internal parrot is off.');
  });
};
document.addEventListener('visibilitychange', () => {
  if (document.hidden) { testStop(true); return; }
  radioLook(); if (radioOpen) radioLoad(true);
});
window.addEventListener('pagehide', () => testStop(true));
window.addEventListener('pagehide', () => calStop(true));

/* the radio defaults, in the Radio module card: the receive and the transmit level calibrated for the hardware the unit found
   (radio.py), and nothing else. The unit says whether there are any for it, and why not; this page shows that, asks before
   anything is set, and sends back only what it was shown: which defaults, and the two levels it showed. What is set, the unit
   chooses; what was moved or typed elsewhere on the tab stays as it was. */
let defOpen = false, defAsked = false;
const dbText = (db) => (db > 0 ? '+' : db < 0 ? '\u2212' : '') + Math.abs(db).toFixed(1) + ' dB';
const defPair = (i, o) => 'Receive ' + dbText(i) + ' \u00b7 Transmit ' + dbText(o);
const defCan = () => { const d = RAD && RAD.defaults; return !!(d && d.id && !d.why && !d.applied && d.input && d.output && RAD.audio.input && RAD.audio.output); };
function defShow() {
  if (!$('btnDefaults')) return;                    /* no Radio tab in this page: the hotspot program's own, or a guest's */
  const d = RAD && RAD.defaults, can = defCan();
  const free = can && !radioBusy && !defAsked && !testOn() && !calId && !calAsked && !RAD.cal;
  if (!can && !defAsked) defOpen = false;
  $('defFor').textContent = !RAD ? '' : !d ? 'This unit does not offer radio defaults.' : d.why ? d.why + (/[.!?]$/.test(d.why) ? '' : '.') :
    !d.input || !d.output ? '' : d.applied ? 'The radio has its defaults: ' + defPair(d.input.db, d.output.db) + '.' :
      defPair(d.input.db, d.output.db) + ', as calibrated for this hardware. Nothing else of the radio changes.';
  const b = $('btnDefaults');
  b.disabled = !free || defOpen;
  b.setAttribute('aria-expanded', defOpen ? 'true' : 'false');
  $('defAsk').hidden = !defOpen;
  $('btnDefYes').disabled = !(free && defOpen);
}
function defClose() { defOpen = false; defShow(); $('btnDefaults').focus(); }
$('btnDefaults').onclick = () => {
  if (!defCan() || defOpen || $('btnDefaults').disabled) return;
  const d = RAD.defaults, a = RAD.audio;
  const moved = [['inLevel', 'input gain slider'], ['outLevel', 'output level slider']].filter(([id]) => $(id).dataset.dirty).map(([, n]) => n);
  $('defWhat').textContent = defPair(d.input.db, d.output.db);
  $('defNow').textContent = 'Now: Receive ' + levelText(a.input, a.input.value) + ' \u00b7 Transmit ' + levelText(a.output, a.output.value) + '.' +
    (moved.length ? ' What the ' + moved.join(' and the ') + (moved.length > 1 ? ' show' : ' shows') + ' and was not applied is dropped.' : '');
  $('defResult').hidden = true;
  defOpen = true; defShow();
  $('btnDefNo').focus();
};
$('btnDefNo').onclick = defClose;
$('defAsk').onkeydown = (e) => { if (e.key === 'Escape' && defOpen && !defAsked) { e.preventDefault(); e.stopPropagation(); defClose(); } };
$('btnDefYes').onclick = (e) => {
  if (!e.isTrusted || !defOpen || defAsked || $('btnDefYes').disabled || !defCan()) return;
  const d = RAD.defaults;
  defAsked = true; radioBusy = true; radioLock();
  radioPost('defaults', { profile: d.id, was: { input: RAD.audio.input.value, output: RAD.audio.output.value } }).then(m => {
    defAsked = false; radioBusy = false; defOpen = false;
    if (!m) { radioLock(); return; }
    const r = $('defResult');
    r.className = 'cal-result ' + (m.ok ? 'good' : 'bad');
    r.textContent = !m.ok ? 'Not restored: ' + (m.error || 'that did not work') + '.' : m.changed === false ? 'No changes: the radio has its defaults already.' :
      'Radio defaults restored: ' + defPair(m.input.db, m.output.db) + ', read back and kept for the next start.';
    r.hidden = false;
    if (m.ok) { delete $('inLevel').dataset.dirty; delete $('outLevel').dataset.dirty; }     /* those two are the unit's now; nothing else */
    radioLock(); r.focus();
    return radioLoad(true);
  });
};

function loadConfig() {
  if (PROXIED) { if (!GUEST) linksLoad(); return; }
  cmd('get_config').then((r) => {
    if (!r.ok || !r.result) return;
    cfgLoaded = r.result;
    const n = cfgLoaded.node || {}, a = cfgLoaded.audio || {}, ct = cfgLoaded.control || {};
    $('cfg_sysop').value = n.sysop || '';
    $('cfg_location').value = n.location || '';
    $('cfg_auto_duck').checked = !!a.auto_duck;
    $('cfg_auto_duck_pct').value = a.auto_duck_pct != null ? a.auto_duck_pct : '';
    $('cfg_roger_beep').checked = !!a.roger_beep;
    $('cfg_roger_beep_min_sec').value = a.roger_beep_min_sec != null ? a.roger_beep_min_sec : '';
    $('cfg_output_delay_ms').value = a.output_delay_ms != null ? a.output_delay_ms : '';
    $('cfg_trim_end_ms').value = a.trim_end_ms != null ? a.trim_end_ms : '';
    $('cfg_username').value = ct.username || '';
    $('cfg_password').value = '';
    const rd = cfgLoaded.radio || {};
    $('cfg_freq_rx').value = rd.freq_rx || '';
    $('cfg_freq_tx').value = rd.freq_tx || '';
    /* Simplex convenience: while TX still matches RX, editing RX carries TX along;
       once the operator deliberately splits them, RX edits stop touching TX. */
    const _fr = $('cfg_freq_rx'), _ft = $('cfg_freq_tx');
    _fr.dataset.prev = _fr.value;
    _fr.oninput = () => { if (_ft.value === _fr.dataset.prev) _ft.value = _fr.value; _fr.dataset.prev = _fr.value; };
    $('cfg_band').value = rd.band || 'auto';
    /* Picking VHF/UHF fills the band's default freq into both fields (editable);
       Auto leaves them alone. */
    $('cfg_band').onchange = (ev) => {
      const def = ev.target.value === 'vhf' ? '145.9250' : ev.target.value === 'uhf' ? '434.9250' : '';
      if (def) { _fr.value = def; _ft.value = def; _fr.dataset.prev = def; }
    };
    $('cfg_smeter_notenna2').value = String(rd.smeter_notenna2 !== false);
    $('cfg_smeter_rssi_lo').value = rd.smeter_rssi_lo != null ? rd.smeter_rssi_lo : '';
    $('cfg_smeter_rssi_hi').value = rd.smeter_rssi_hi != null ? rd.smeter_rssi_hi : '';
    $('cfg_bandwidth').value = rd.bandwidth || 'wide';
    const ctopts = ['off'].concat(rd.ctcss_options || []);   /* the chip's tone list */
    fillCtcss('cfg_ctcss_tx', ctopts, rd.ctcss_tx || 'off');
    renderLinksConfig(true);   /* same get_config feeds the Links tab, keeping any other edits */
  });
}
function fillCtcss(id, opts, cur) {
  const sel = $(id);
  sel.innerHTML = opts.map(o =>
    `<option value="${o}">${o === 'off' ? 'off' : o + ' Hz'}</option>`).join('');
  sel.value = opts.indexOf(cur) >= 0 ? cur : 'off';
}
function showCfg(msg) {
  const b = $('cfgBanner'); b.hidden = false; b.textContent = msg;
  clearTimeout(showCfg._t); showCfg._t = setTimeout(() => { b.hidden = true; }, 15000);
}
async function saveConfig() {
  const n = cfgLoaded.node || {}, a = cfgLoaded.audio || {}, ct = cfgLoaded.control || {};
  const sets = [];
  const diff = (sec, key, cur, val) => { if (String(val) !== String(cur != null ? cur : '')) sets.push({ section: sec, key, value: String(val) }); };
  diff('node', 'sysop', n.sysop, $('cfg_sysop').value);
  diff('node', 'location', n.location, $('cfg_location').value);
  diff('audio', 'auto_duck', !!a.auto_duck, $('cfg_auto_duck').checked);
  diff('audio', 'auto_duck_pct', a.auto_duck_pct, $('cfg_auto_duck_pct').value);
  diff('audio', 'roger_beep', !!a.roger_beep, $('cfg_roger_beep').checked);
  diff('audio', 'roger_beep_min_sec', a.roger_beep_min_sec, $('cfg_roger_beep_min_sec').value);
  diff('audio', 'output_delay_ms', a.output_delay_ms, $('cfg_output_delay_ms').value);
  diff('audio', 'trim_end_ms', a.trim_end_ms, $('cfg_trim_end_ms').value);
  diff('control', 'username', ct.username, $('cfg_username').value);
  if ($('cfg_password').value) sets.push({ section: 'control', key: 'password', value: $('cfg_password').value });
  const rd = cfgLoaded.radio || {};
  /* a band is taken only with frequencies that are in it, and a frequency only in the band that was chosen: from one to the other by way of Auto */
  if (rd.band && rd.band !== 'auto' && $('cfg_band').value !== rd.band) sets.push({ section: 'radio', key: 'band', value: 'auto' });
  diff('radio', 'freq_rx', rd.freq_rx, $('cfg_freq_rx').value);   /* independent RX/TX (repeater split) */
  diff('radio', 'freq_tx', rd.freq_tx, $('cfg_freq_tx').value);
  if ($('cfg_band').value !== 'auto') diff('radio', 'band', rd.band || 'auto', $('cfg_band').value);
  diff('radio', 'bandwidth', rd.bandwidth, $('cfg_bandwidth').value);
  diff('radio', 'ctcss_tx', rd.ctcss_tx, $('cfg_ctcss_tx').value);
  diff('radio', 'smeter_notenna2', rd.smeter_notenna2 !== false, $('cfg_smeter_notenna2').value);
  diff('radio', 'smeter_rssi_lo', rd.smeter_rssi_lo, $('cfg_smeter_rssi_lo').value);
  diff('radio', 'smeter_rssi_hi', rd.smeter_rssi_hi, $('cfg_smeter_rssi_hi').value);
  if (!sets.length) { showCfg('No changes.'); return; }
  let restart = false, fails = 0, why = '';
  for (const s of sets) {
    const r = await cmd('set_config', s);
    if (!r.ok) { fails++; why = why || r.error || ''; }
    else if (r.result && r.result.restart_required) restart = true;
  }
  showCfg(`Saved ${sets.length - fails}/${sets.length} setting(s)` +
          (restart ? ' — some need a Restart (System panel) to take effect' : '') +
          (fails ? ` — ${fails} failed${why ? ` (${why})` : ''}` : '') + '.');
  loadConfig();
  refresh();   /* re-pull the snapshot so the S-meter recalibrates immediately */
}
$('btnSaveCfg').onclick = saveConfig;
$('btnReloadCfg').onclick = loadConfig;

/* ---- Links tab: full network + node config + DTMF slot map (admin, restart-required) ---- */
/* Up to 10 instances each of svxlink / dstar / fusion (token 1 has no suffix). */
const CFG_MAX_INSTANCES = 10;
const _instTokens = (base) => Array.from({ length: CFG_MAX_INSTANCES }, (_, i) => i === 0 ? base : base + (i + 1));
const SLOT_TARGETS = ['none', ..._instTokens('svxlink'), 'brandmeister', 'allstar',
                      ..._instTokens('dstar'), 'echolink', ..._instTokens('fusion')];
const NET_ORDER = SLOT_TARGETS.slice(1);
/* What a link is called wherever a person reads it (the cards, "+ Add node", the Buttons tab, the slot map). Takes a
   section of the configuration or a token of the slot map. Of the kinds there may be ten of, the first has no
   number in either ([reflector], svxlink): here it is number 1, there it stays as it is. */
const LINK_NAMES = { reflector: 'SvxLink', svxlink: 'SvxLink', dstar: 'D-STAR', fusion: 'Fusion' };
const LINK_NAMES_ONE = { brandmeister: 'BrandMeister', allstar: 'AllStar', echolink: 'EchoLink' };
function linkTitle(id) {
  const many = /^(reflector|svxlink|dstar|fusion)([2-9]|10)?$/.exec(id);
  if (many) return LINK_NAMES[many[1]] + ' ' + (many[2] || 1);
  return /^(brandmeister|allstar|echolink)$/.test(id) ? LINK_NAMES_ONE[id] : id;
}
const FIELD_LABEL = { name: 'Name', domain: 'Domain', host: 'Host', port: 'Port', username: 'Login callsign', auth_mode: 'Auth mode', auth_key: 'Auth key', default_tg: 'Default TG', monitor_tgs: 'Monitor TGs', state_dir: 'State dir', enabled: 'Enabled', callsign: 'Callsign', radio_id: 'Radio ID', node: 'Node ID', passphrase: 'Passphrase', master_host: 'Master host', master_port: 'Master port', color_code: 'Colour code', slot: 'Slot', power: 'Power', description: 'Description', url: 'URL', tx_level: 'TX level', register_host: 'Register host', register_port: 'Register port', bind_port: 'Bind port', default_node: 'Default node', reflector: 'Reflector', module: 'Module', local_module: 'Local module', my_suffix: 'MY suffix', directory_host: 'Directory host', directory_port: 'Directory port', allow_inbound: 'Allow inbound', default_call: 'Default call', cert_email: 'Cert email', sysop: 'Sysop', location: 'Location', latitude: 'Latitude', longitude: 'Longitude', locator: 'Locator' };
const SECRET_KEYS = new Set(['auth_key', 'passphrase', 'password']);
const NODE_FIELDS = ['callsign', 'cert_email', 'sysop', 'location', 'latitude', 'longitude', 'locator'];
const netKey = (s) => NET_ORDER.indexOf(s === 'reflector' ? 'svxlink' : s.startsWith('reflector') ? 'svxlink' + s.slice(9) : s);

let linksReveal = new Set();   /* empty reflector slots the operator chose to add */

function fieldInput(sec, k, v, cls) {
  const label = esc(k === 'default_tg' && sec.startsWith('fusion') ? 'Default DG-ID' : (FIELD_LABEL[k] || k));
  const c = cls ? ' ' + cls : '';
  if (k === 'auth_mode')
    return `<label class="am${c}">${label}<select data-sec="${sec}" data-key="${k}" class="authmode">` +
      `<option value="cert"${v === 'cert' ? ' selected' : ''}>cert</option>` +
      `<option value="authkey"${v === 'authkey' ? ' selected' : ''}>authkey</option></select></label>`;
  if (typeof v === 'boolean')
    return `<label class="chk toggle${c}"><input type="checkbox" data-sec="${sec}" data-key="${k}" data-type="bool"${v ? ' checked' : ''}><span class="sw"></span>${label}</label>`;
  if (SECRET_KEYS.has(k))
    return `<label class="${(cls || '').trim()}">${label}<input type="password" autocomplete="new-password" data-sec="${sec}" data-key="${k}" data-type="secret" placeholder="${v === '***' ? '•••• set — blank keeps it' : '(not set)'}"></label>`;
  const num = (typeof v === 'number');
  const hint = sec === 'brandmeister' && k === 'radio_id' ? `<span class="cfg-hint">${BM_ID_HINT}</span>` : '';
  return `<label class="${(cls || '').trim()}">${label}<input data-sec="${sec}" data-key="${k}"${num ? ' inputmode="numeric"' : ''} value="${esc(String(v))}">${hint}</label>`;
}
function moduleSelect(sec, key, cur, label) {
  const c = Number(cur);
  const opts = DSTAR_MODULES.map(([m, code]) => `<option value="${code}"${code === c ? ' selected' : ''}>${m} · ${code}</option>`).join('');
  return `<label>${esc(label || 'Boot module')}<select data-sec="${sec}" data-key="${key}">${opts}</select></label>`;
}
function netCard(title, sec, obj, keys) {
  let g = '';
  (keys || Object.keys(obj)).forEach(k => { if (k !== 'kind' && k in obj) g += fieldInput(sec, k, obj[k]); });
  const card = document.createElement('div'); card.className = 'linkcard';
  card.innerHTML = `<h3 class="settings-group">${esc(title)}</h3><div class="settings-grid">${g}</div>`;
  return card;
}
/* Maidenhead 6-char grid from lat/lon (matches Analog-HotSPOT-SVXLink's). */
function maidenhead(lat, lon) {
  const al = lat + 90, ao = lon + 180, A = 65, a = 97;
  return (
    String.fromCharCode(A + Math.floor(ao / 20)) +
    String.fromCharCode(A + Math.floor(al / 10)) +
    String(Math.floor((ao % 20) / 2)) +
    String(Math.floor(al % 10)) +
    String.fromCharCode(a + Math.floor((ao % 2) * 12)) +
    String.fromCharCode(a + Math.floor((al % 1) * 24))
  ).toUpperCase();
}
/* The one setting of the links that belongs to no network. The engine has one such time for all of them
   ([node] linger_sec); the running hotspot takes a new one over without a restart. */
function settingsCard(node) {
  const card = document.createElement('div'); card.className = 'linkcard'; card.dataset.card = 'settings';
  card.innerHTML = `<div class="settings-grid one"><label>Delay before returning to monitoring (seconds)` +
    `<input type="number" inputmode="numeric" min="0" max="3600" step="1" autocomplete="off" data-sec="node" data-key="linger_sec" aria-describedby="lingerFor" value="${esc(String(node.linger_sec))}"></label></div>` +
    `<p class="cfg-hint" id="lingerFor">How long the link and talkgroup that you selected, or that the hotspot followed, stay in focus while nobody talks there. ` +
    `Then it goes back to that link’s own talkgroup and monitors all links again. Every over starts the time anew, and a lock keeps the focus until it is released. ` +
    `<b>0</b>: nothing is kept in focus. This is not the delay of the sound or the meters on the Control tab.</p>`;
  addCardSave(card, 'settings');
  return card;
}
/* Node/identity card: callsign/email/sysop/location editable; lat/lon/locator are
   read-only and filled by an address lookup (Nominatim / OpenStreetMap, no key).
   Behind the setup pages: all of it can be typed in, and the lookup is the unit's own (geoBox). */
function nodeCard(node) {
  const card = document.createElement('div'); card.className = 'linkcard';
  if (PROXIED) {      /* the callsign is the System page's (it restarts the hotspot program) */
    const grid = (...keys) => `<div class="settings-grid">` + keys.map(k => fieldInput('node', k, node[k] || '')).join('') + `</div>`;
    card.innerHTML =
      `<h3 class="settings-group">Node / identity</h3>` +
      `<p class="node-fixed">Callsign <b>${esc(String(node.callsign || '—'))}</b> · it is changed on <a href="/setup/">System</a>.</p>` +
      grid('cert_email', 'sysop') + grid('location', 'latitude', 'longitude', 'locator');
    card.insertBefore(geoBox(), card.lastElementChild);
    return card;
  }
  const ro = (k) => `<label>${esc(FIELD_LABEL[k] || k)}<input data-sec="node" data-key="${k}" ` +
    `class="geo-${k}" value="${esc(String(node[k] || ''))}" readonly title="filled by the address lookup"></label>`;
  card.innerHTML =
    `<h3 class="settings-group">Node / identity</h3>` +
    `<div class="settings-grid">` +
      fieldInput('node', 'callsign', node.callsign || '') +
      fieldInput('node', 'cert_email', node.cert_email || '') +
      fieldInput('node', 'sysop', node.sysop || '') +
      fieldInput('node', 'location', node.location || '') +
    `</div>` +
    `<div class="geo-lookup">` +
      `<input class="geo-addr" placeholder="Look up an address — e.g. Grote Markt, Brussels, Belgium">` +
      `<button type="button" class="geo-btn">Look up</button>` +
      `<span class="geo-msg cfg-hint"></span>` +
    `</div>` +
    `<div class="settings-grid">${ro('latitude')}${ro('longitude')}${ro('locator')}</div>`;
  card.querySelector('.geo-btn').onclick = () => geoLookup(card);
  card.querySelector('.geo-addr').addEventListener('keydown', (ev) => { if (ev.key === 'Enter') { ev.preventDefault(); geoLookup(card); } });
  return card;
}
async function geoLookup(card) {
  const addr = card.querySelector('.geo-addr').value.trim();
  const msg = card.querySelector('.geo-msg');
  if (!addr) { msg.textContent = 'Type an address first.'; return; }
  msg.textContent = 'Looking up…';
  try {
    const url = 'https://nominatim.openstreetmap.org/search?format=json&limit=1&addressdetails=1&q=' + encodeURIComponent(addr);
    const r = await fetch(url, { headers: { Accept: 'application/json' } });
    const data = await r.json();
    if (!data || !data.length) { msg.textContent = 'No match — try a more specific address.'; return; }
    const e = data[0], lat = parseFloat(e.lat), lon = parseFloat(e.lon), grid = maidenhead(lat, lon);
    card.querySelector('.geo-latitude').value = lat.toFixed(7);
    card.querySelector('.geo-longitude').value = lon.toFixed(7);
    card.querySelector('.geo-locator').value = grid;
    const ad = e.address || {}, city = ad.city || ad.town || ad.village || ad.hamlet || ad.municipality || ad.county || '';
    if (city) { const li = card.querySelector('input[data-key="location"]'); if (li) li.value = city; }
    msg.textContent = `${lat.toFixed(5)}, ${lon.toFixed(5)} · ${grid}${city ? ' · ' + city : ''} — press Save node to keep.`;
  } catch (err) {
    msg.textContent = 'Lookup failed (no internet or blocked by the network).';
  }
}
/* ---- the address lookup behind the setup pages ----
   The page asks the unit, and the unit asks the one service its owner chose for it (image/README.md, geocoder_url);
   with none there is no lookup. One question for one press of the button, never while somebody types, opens the tab or
   saves. What comes of it is a list to choose from; the one that is chosen goes into the boxes of the card, to be changed
   by hand or saved like everything there. The address is sent with that question, and this page keeps it nowhere. With it
   goes whom this page has named: when the owner has chosen another service since, the unit asks nobody and says which.
   OpenStreetMap's public service is everybody's. There the box asks for towns and public places, and says who sees what is
   typed and whose data it is before anything is sent; nothing with a number in it goes there at all (lookup.py). */
const GEO_OSM = 'nominatim.openstreetmap.org';
const GEO_OSM_NAME = 'OpenStreetMap (Nominatim)', GEO_OSM_SEARCH = 'https://nominatim.openstreetmap.org/search';
const GEO_POLICY = 'https://operations.osmfoundation.org/policies/nominatim/';
const GEO_CREDIT = `Map data © <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener noreferrer">OpenStreetMap contributors</a> (ODbL); ` +
  `<a href="${GEO_POLICY}" target="_blank" rel="noopener noreferrer">usage policy of the public Nominatim</a>.`;
let geo = null;                    /* one element for as long as the page is there: every drawing of the card takes it in */
let geoHost = null;                /* whom the unit asks; null: nobody */
let geoBy = '';                    /* who chose it: 'conf' (the unit's setup.conf, which the page cannot change), 'page' (switched on here), '' nobody */
let geoSwitching = false;
let geoAsked = null;               /* the question that is under way, the last one: no other answer counts */
function geoBox() {
  if (!geo) {
    geo = document.createElement('div'); geo.className = 'geo-lookup';
    geo.innerHTML =
      `<label class="geo-label" for="geoAddr"></label>` +
      `<input class="geo-addr" id="geoAddr" type="text" maxlength="200" autocomplete="off" spellcheck="false" enterkeyhint="search" aria-describedby="geoWhere">` +
      `<button type="button" class="geo-btn">Look up</button>` +
      `<p class="geo-where cfg-hint" id="geoWhere"></p>` +
      `<p class="geo-msg cfg-hint" role="status" aria-live="polite"></p>` +
      `<ul class="geo-list" aria-label="Places found"></ul>` +
      `<p class="geo-credit cfg-hint"></p>` +
      `<div class="geo-offer" hidden>` +
        `<p class="cfg-hint">Or switch on <b>${GEO_OSM_NAME}</b>, OpenStreetMap’s public place search, at <b>${GEO_OSM_SEARCH}</b>. What that means:</p>` +
        `<ul class="geo-terms cfg-hint">` +
          `<li>The text you type goes to that service when you press Look up, and at no other moment: not while you type, not when this tab opens, not when you switch it on or save. Its operators see the text and the Internet address of your network, and may keep both.</li>` +
          `<li>Towns and public places only: text with a number or an @ in it is not sent, so no house number, postcode, callsign or e-mail address. Type no home address and no name. An exact position is typed in by hand.</li>` +
          `<li>It is for one private unit, under its usage policy: one lookup at a time with a pause after it, ten in a row and then one a minute, the same question answered from this unit’s memory for a day. The request names the application, SmartSPOT-setup, and nothing about you or this unit.</li>` +
          `<li>${GEO_CREDIT}</li>` +
        `</ul>` +
        `<label class="chk"><input type="checkbox" class="geo-agree">I have read this: this is my own unit, and its lookups may go to ${GEO_OSM_NAME}.</label>` +
        `<button type="button" class="geo-on" disabled>Switch on ${GEO_OSM_NAME}</button>` +
      `</div>` +
      `<button type="button" class="geo-off" hidden>Switch off the address lookup</button>`;
    geo.querySelector('.geo-btn').onclick = geoGo;
    geo.querySelector('.geo-agree').onchange = () => { geo.querySelector('.geo-on').disabled = geoSwitching || !geo.querySelector('.geo-agree').checked; };
    geo.querySelector('.geo-on').onclick = () => geoSwitch(true);
    geo.querySelector('.geo-off').onclick = () => geoSwitch(false);
    geo.querySelector('.geo-addr').addEventListener('keydown', (ev) => { if (ev.key === 'Enter' && !ev.isComposing) { ev.preventDefault(); geoGo(); } });
  }
  const osm = geoHost === GEO_OSM;
  geo.querySelector('.geo-label').textContent = osm ? 'Town or public place' : 'Address or place';
  geo.querySelector('.geo-addr').placeholder = osm ? 'Town or landmark, country' : 'Street and number, town, country';
  geo.querySelector('.geo-where').innerHTML = osm
    ? `<b>Towns and public places only.</b> Look up sends this text to <b>${GEO_OSM_NAME}</b>, OpenStreetMap’s public place search at <b>${GEO_OSM_SEARCH}</b>` +
      (geoBy === 'page' ? ', as it was switched on here. ' : ', as this unit’s setup.conf says. ') +
      `It also sees the Internet address of your network, and may keep both: type no home address, no name and nothing private. ` +
      `Text with a number or an @ in it is not sent. For an exact position, type the numbers in below by hand: no address service is asked then. ` +
      `Nothing is sent while you type, and nothing is saved until you press Save node. ` + GEO_CREDIT
    : geoHost
    ? `Look up sends this text to <b>${esc(geoHost)}</b>, the address service the owner of this unit chose, and nothing else. ` +
      `Nothing is sent while you type, and nothing is saved until you press Save node.`
    : geoBy === 'conf'
    ? `The address lookup is switched off in this unit’s setup.conf: type the position in by hand.`
    : `<b>Address lookup: off.</b> Type the position in by hand; nothing is sent anywhere then.`;
  geo.querySelectorAll('.geo-addr, .geo-btn').forEach(e => { e.disabled = !geoHost; });
  const offer = !geoHost && geoBy === '';
  geo.querySelector('.geo-offer').hidden = !offer;
  if (!offer) geo.querySelector('.geo-agree').checked = false;
  geo.querySelector('.geo-on').disabled = geoSwitching || !geo.querySelector('.geo-agree').checked;
  geo.querySelector('.geo-off').hidden = !(osm && geoBy === 'page');
  geo.querySelector('.geo-off').disabled = geoSwitching;
  return geo;
}
/* OpenStreetMap's public service switched on (only with the yes above) or off, for this unit: one request, as the Links tab's other
   changes go (linksPost), and nothing is looked up by it */
function geoSwitch(on) {
  if (geoSwitching || (on && !geo.querySelector('.geo-agree').checked)) return;
  geoSwitching = true; geoBox();
  if (geoAsked) { geoAsked.ctl.abort(); geoAsked = null; }
  geoList([]);
  linksPost('lookup', on ? { on: true, agree: true } : { on: false })
    .then(m => {
      geoSwitching = false;
      if (!m) { geoBox(); geoSay('Not changed.'); return; }       /* another change under way, or signed out (linksPost said so) */
      if (!m.ok) { geoBox(); geoSay('Not changed: ' + (m.error || 'the unit did not answer as expected') + '.'); return; }
      geoHost = m.lookup || null; geoBy = m.lookup_by || '';
      geoBox();
      geoSay(geoHost === GEO_OSM ? `${GEO_OSM_NAME} is switched on for this unit. Nothing has been sent: a lookup goes out only when you press Look up.`
        : geoHost ? 'This unit asks another address service, named above.' : 'The address lookup is off: nothing goes to an address service.');
    });
}
function geoSay(text) { geo.querySelector('.geo-msg').textContent = text; }
function geoList(places, credit) {
  const list = geo.querySelector('.geo-list');
  list.textContent = '';
  places.forEach(p => {
    const li = document.createElement('li');
    li.innerHTML = `<button type="button" class="geo-pick" aria-pressed="false"><span class="geo-name">${esc(p.name)}</span> ` +
      `<span class="geo-at">${esc([p.place, p.latitude + ', ' + p.longitude, p.locator].filter(Boolean).join(' · '))}</span></button>`;
    li.firstChild.onclick = () => geoTake(p, li.firstChild);
    list.appendChild(li);
  });
  geo.querySelector('.geo-credit').textContent = credit || '';
}
function geoClear() {              /* saved, or the tab opened again */
  if (!geo) return;
  if (geoAsked) { geoAsked.ctl.abort(); geoAsked = null; }
  geo.querySelector('.geo-addr').value = '';
  geoSay(''); geoList([]);
}
function geoGo() {
  const text = geo.querySelector('.geo-addr').value.trim();
  if (geoAsked && geoAsked.text === text) return;                  /* pressed twice */
  if (geoAsked) { geoAsked.ctl.abort(); geoAsked = null; }
  geoList([]);
  if (!text) { geoSay(`Type ${geoHost === GEO_OSM ? 'a town or a public place' : 'an address or a place'} first.`); return; }
  geoSay('Looking up…');
  const mine = geoAsked = { text, ctl: new AbortController() };
  const late = setTimeout(() => mine.ctl.abort(), 15000);          /* the unit itself answers in 9 s, whatever the service does */
  const not = (why) => geoSay(`Not looked up: ${why}. The boxes below are as they were.`);
  fetch('/dashboard/lookup', { method: 'POST', cache: 'no-store', credentials: 'same-origin', signal: mine.ctl.signal,
                               headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
                               body: 'token=' + encodeURIComponent(linksToken) + '&q=' + encodeURIComponent(text) + '&to=' + encodeURIComponent(geoHost) })
    .then(answerOf)
    .catch(() => [0, { ok: false, error: 'the unit did not answer' }])
    .then(([status, m]) => {
      clearTimeout(late);
      if (geoAsked !== mine) return;                               /* a newer question was asked meanwhile */
      geoAsked = null;
      if (!m && (status === 401 || status === 403)) { not('you are signed out of this unit'); linksGone(); return; }
      if (m && m.lookup) { geoHost = m.lookup; geoBox(); }          /* it asks another one by now: named here first, and then asked by another press */
      if (!m || !m.ok) { not((m && m.error) || 'the unit did not answer as expected'); return; }
      const n = m.results.length;
      geoSay(n ? `${n} place${n > 1 ? 's' : ''}. Choose ${n > 1 ? 'one' : 'it'} to have it in the boxes below.`
        : 'Nothing found. Try it with the town and the country, or type the position in by hand.');
      geoList(m.results, m.credit);
    });
}
function geoTake(p, button) {
  const put = (k, v) => { geo.closest('.linkcard').querySelector(`[data-sec="node"][data-key="${k}"]`).value = v; };
  if (p.place) put('location', p.place);
  put('latitude', p.latitude); put('longitude', p.longitude); put('locator', p.locator);
  geo.querySelectorAll('.geo-pick').forEach(b => b.setAttribute('aria-pressed', String(b === button)));
  geoSay((p.place ? 'Location, Latitude, Longitude and Locator are filled in.' : 'Latitude, Longitude and Locator are filled in; this place names no town, so Location is as it was.') +
         ' Not saved yet: change what you like, then press Save node.');
}
function slotForSection(sec) {
  const t = sec === 'reflector' ? 'svxlink' : sec.startsWith('reflector') ? 'svxlink' + sec.slice(9) : null;
  if (!t) return -1;
  const s = ((cfgLoaded && cfgLoaded.slots) || []).find(x => x.target === t);
  return s ? s.slot : -1;
}
function reflectorCard(sec, obj) {
  const cert = (obj.auth_mode || 'cert') === 'cert';
  const nodeEmail = ((cfgLoaded && cfgLoaded.node) || {}).cert_email || '';
  const slot = slotForSection(sec);
  let g = '';
  g += fieldInput(sec, 'name', obj.name || '');
  g += fieldInput(sec, 'domain', obj.domain || '');
  g += fieldInput(sec, 'host', obj.host || '');
  g += fieldInput(sec, 'port', obj.port != null ? obj.port : 5300);
  g += fieldInput(sec, 'username', obj.username || '');
  g += fieldInput(sec, 'auth_mode', obj.auth_mode || 'cert');
  g += fieldInput('node', 'cert_email', nodeEmail, 'cert-only' + (cert ? '' : ' hidden'));
  g += fieldInput(sec, 'state_dir', obj.state_dir || '', 'cert-only' + (cert ? '' : ' hidden'));
  g += fieldInput(sec, 'auth_key', obj.auth_key || '', 'authkey-only' + (cert ? ' hidden' : ''));
  g += fieldInput(sec, 'default_tg', obj.default_tg != null ? obj.default_tg : 0);
  g += fieldInput(sec, 'monitor_tgs', obj.monitor_tgs || '');
  const card = document.createElement('div'); card.className = 'linkcard';
  const reenroll = (cert && slot >= 0 && !PROXIED)     /* needs the hotspot's own login: not behind the setup pages */
    ? `<div class="toolbar" style="margin-top:8px"><button class="act-recon reenroll">Re-enroll cert</button></div>` : '';
  card.innerHTML = `<h3 class="settings-group">${esc(linkTitle(sec))}</h3><div class="settings-grid">${g}</div>${reenroll}`;
  const am = card.querySelector('.authmode');
  if (am) am.onchange = () => {
    const isCert = am.value === 'cert';
    card.querySelectorAll('.cert-only').forEach(x => x.classList.toggle('hidden', !isCert));
    card.querySelectorAll('.authkey-only').forEach(x => x.classList.toggle('hidden', isCert));
  };
  const rb = card.querySelector('.reenroll');
  if (rb) rb.onclick = () => {
    if (!confirm(`Re-enroll the certificate for ${obj.name || linkTitle(sec)}?\n\nThis deletes the current certificate and requests a new one — the link drops until your reflector sysop signs the new CSR. Do this AFTER restarting if you changed the login callsign or cert email.`)) return;
    cmd('reset_cert', { slot }).then(r => flash(r.ok ? `cert reset — re-enrolling ${linkTitle(sec)}` : (r.error || 'reset failed')));
  };
  return card;
}
function dstarCard(sec, obj) {
  let g = '';
  Object.keys(obj).forEach(k => {
    if (k === 'kind') return;
    if (k === 'default_tg') g += moduleSelect(sec, 'default_tg', obj[k], 'Boot module');
    else g += fieldInput(sec, k, obj[k]);
  });
  const card = document.createElement('div'); card.className = 'linkcard';
  card.innerHTML = `<h3 class="settings-group">${esc(linkTitle(sec))}</h3><div class="settings-grid">${g}</div>`;
  return card;
}
function echolinkCard(sec, obj) {
  let g = '';
  Object.keys(obj).forEach(k => { if (k !== 'kind') g += fieldInput(sec, k, obj[k]); });
  const card = document.createElement('div'); card.className = 'linkcard';
  card.innerHTML = `<h3 class="settings-group">${esc(linkTitle(sec))}</h3><div class="settings-grid">${g}</div>`;
  return card;
}
/* a link is "active" (shown) when it's configured/enabled; inactive ones are
   hidden and offered under "Add node" (svxlink = has domain/host; else enabled). */
function linkActive(obj) {
  return obj.kind === 'svxlink' ? !!(obj.domain || obj.host) : obj.enabled === true;
}
/* A link that is being added starts at a TX level of 100 %, wherever it has one: what the unit shows for one that nothing
   was written down for (links.py, src/config.c). Where its section has a 0 from a template of before, that 0 stands for the
   same (0 is unity): the form shows 100, and it is written when the link is saved, as every other box of it. A link in use
   keeps what it has. */
const NEW_LINK = { tx_level: 100 };
function newLink(obj) {
  const o = Object.assign({}, obj);
  Object.keys(NEW_LINK).forEach(k => { if (k in o && Number(o[k]) === 0) o[k] = NEW_LINK[k]; });
  return o;
}
function renderAddLink(nf, nets) {
  const addable = Object.keys(nets).filter(s => !linkActive(nets[s]) && !linksReveal.has(s))
    .sort((a, b) => netKey(a) - netKey(b));
  if (!addable.length) return;
  const wrap = document.createElement('div'); wrap.className = 'addlink';
  wrap.innerHTML = `<select class="addsel"><option value="">+ Add node…</option>` +
    addable.map(s => `<option value="${s}">${esc(linkTitle(s))}</option>`).join('') + `</select>`;
  wrap.querySelector('.addsel').onchange = (ev) => { if (ev.target.value) { linksReveal.add(ev.target.value); renderLinksConfig(true); } };
  nf.appendChild(wrap);
}
function renderSlots() {
  const sf = $('slotForms'); if (!sf) return;
  sf.innerHTML = '';
  const slots = (cfgLoaded && cfgLoaded.slots) || [];
  const grid = document.createElement('div'); grid.className = 'settings-grid';
  slots.forEach(s => {
    const opts = SLOT_TARGETS.map(t => `<option value="${t}"${t === s.target ? ' selected' : ''}>${esc(linkTitle(t))}</option>`).join('');
    grid.insertAdjacentHTML('beforeend',
      `<label>Slot *${s.slot}<span style="display:flex;gap:6px">` +
      `<select data-slot="${s.slot}" class="slot-t" style="flex:1">${opts}</select>` +
      `<input data-slot="${s.slot}" class="slot-p" type="number" min="0" max="9" value="${s.priority}" title="priority (preempt)" style="max-width:56px"></span></label>`);
  });
  sf.appendChild(grid);
}
function renderLinksConfig(keep) {
  const nf = $('netForms'); if (!nf) return;
  const typed = keep ? linksTyped() : null;
  const node = (cfgLoaded && cfgLoaded.node) || {};
  const nets = (cfgLoaded && cfgLoaded.networks) || {};
  nf.innerHTML = '';
  $('setForms').replaceChildren(...(node.linger_sec != null ? [settingsCard(node)] : []));
  if (Object.keys(node).length) { const nc = nodeCard(node); nc.dataset.card = 'node'; addCardSave(nc, 'node'); nf.appendChild(nc); }
  Object.keys(nets).sort((a, b) => netKey(a) - netKey(b)).forEach(sec => {
    const obj = linkActive(nets[sec]) ? nets[sec] : newLink(nets[sec]);
    if (!linkActive(nets[sec]) && !linksReveal.has(sec)) return;   /* hidden until "Add node" */
    let c;
    if (obj.kind === 'svxlink') c = reflectorCard(sec, obj);
    else if (obj.kind === 'dstar') c = dstarCard(sec, obj);
    else if (obj.kind === 'echolink') c = echolinkCard(sec, obj);
    else if (obj.kind === 'brandmeister') c = netCard(linkTitle(sec), sec, obj);
    else if (obj.kind === 'fusion') c = netCard(linkTitle(sec), sec, obj,
             ['enabled', 'host', 'port', 'callsign', 'name', 'default_tg', 'tx_level']);  /* show default TG; drop monitor_tgs (no monitoring) */
    else c = netCard(linkTitle(sec), sec, obj);
    c.dataset.card = sec;
    addCardSave(c, 'link');
    nf.appendChild(c);
  });
  renderAddLink(nf, nets);
  renderSlots();
  linksDrawn(typed);
}
function showLinks(msg) {
  const b = $('linksBanner'); b.hidden = false; b.textContent = msg;
  clearTimeout(showLinks._t); showLinks._t = setTimeout(() => { b.hidden = true; }, 15000);
}
/* Each field carries its section, including the node cert_email shared by
   the identity and reflector cards. */
function cardChanges(card) {
  const node = (cfgLoaded && cfgLoaded.node) || {};
  const nets = (cfgLoaded && cfgLoaded.networks) || {};
  const orig = (sec, k) => sec === 'node' ? node[k] : ((nets[sec] || {})[k]);
  const sets = [];
  card.querySelectorAll('input[data-sec][data-key], select[data-sec][data-key]').forEach(inp => {
    const sec = inp.dataset.sec, key = inp.dataset.key, type = inp.dataset.type;
    if (type === 'bool') { if (inp.checked !== !!orig(sec, key)) sets.push({ section: sec, key, value: inp.checked ? 'true' : 'false' }); }
    else if (type === 'secret') { if (inp.value) sets.push({ section: sec, key, value: inp.value }); }
    else { const cur = String(orig(sec, key) != null ? orig(sec, key) : ''); if (inp.value !== cur) sets.push({ section: sec, key, value: inp.value }); }
  });
  return sets;
}
async function saveCard(card) {
  const sets = cardChanges(card);
  const certChange = sets.some(s => (s.key === 'username' && s.section.startsWith('reflector')) || (s.section === 'node' && s.key === 'cert_email'));
  if (!PROXIED && certChange && !confirm('You changed a certificate identity (login callsign or cert email).\n\nAfter saving: RESTART (System tab), then "Re-enroll cert". Save now?')) return;
  if (!sets.length) { showLinks('No changes.'); return; }
  return linksSave(sets, 'setting', card);
}
function addCardSave(card, label) {
  card.insertAdjacentHTML('beforeend', `<div class="toolbar" style="margin-top:12px"><button class="go card-save">Save ${esc(label)}</button></div>`);
  card.querySelector('.card-save').onclick = () => saveCard(card);
}
/* Save just the DTMF slot map (each card saves its own fields). */
function slotChanges() {
  const slots = (cfgLoaded && cfgLoaded.slots) || [];
  const sets = [];
  document.querySelectorAll('#slotForms .slot-t').forEach(sel => {
    const slot = sel.dataset.slot;
    const pri = document.querySelector(`#slotForms .slot-p[data-slot="${slot}"]`);
    const priority = Math.max(0, Math.min(9, parseInt(pri.value, 10) || 0));
    const val = sel.value + '+'.repeat(priority);
    const o = slots.find(s => String(s.slot) === slot) || { target: 'none', priority: 0 };
    if (val !== (o.target || 'none') + '+'.repeat(o.priority || 0)) sets.push({ section: 'slots', key: slot, value: val });
  });
  return sets;
}
async function saveSlots() {
  const sets = slotChanges();
  if (!sets.length) { showLinks('No slot changes.'); return; }
  return linksSave(sets, 'slot', $('slotForms'));
}
$('btnSaveSlots').onclick = saveSlots;
/* One confirmation covers every edited card and the slot map. The setup
   service validates and applies them together, with each key present once. */
function saveAllLinks() {
  const cards = new Set(linksEdited().map(e => e.closest('.linkcard')));
  const changes = new Map();
  for (const card of cards) {
    if (!card) continue;  // slot map
    for (const s of cardChanges(card)) {
      const key = s.section + '.' + s.key;
      if (changes.has(key) && changes.get(key).value !== s.value) {
        showLinks('Not saved: the cards have different values for ' + key + '.');
        return false;
      }
      changes.set(key, s);
    }
  }
  const sets = [...changes.values(), ...slotChanges()];
  if (!sets.length) { showLinks('No changes to save. Check the edited values.'); return false; }
  return linksSave(sets, 'setting', $('page-links'));
}
/* The standalone dashboard's control socket takes one key at a time. */
async function saveDirectLinks(sets, what, part) {
  if (linksBusy) return false;
  linksBusy = true;
  const saved = linksSent(part);
  let restart = false, fails = 0;
  try {
    for (const s of sets) {
      const r = await cmd('set_config', s);
      if (!r.ok) fails++; else if (r.result && r.result.restart_required) restart = true;
    }
    showLinks(`Saved ${sets.length - fails}/${sets.length} ${what}(s)` +
              (restart ? ' — Restart (System tab) to apply' : '') +
              (fails ? ` — ${fails} failed` : '') + '.');
    if (!fails) saved();
    loadConfig();
    return !fails;
  } finally { linksBusy = false; }
}
function login(user, pass) {
  if (PROXIED) return Promise.resolve({ ok: false, error: 'not here' });   /* behind the setup pages: never */
  return new Promise((resolve) => {
    const id = 'auth' + (++idc);
    pending.set(id, resolve);
    sendRaw({ id, type: 'auth', user, pass });
    setTimeout(() => { if (pending.delete(id)) resolve({ ok: false, error: 'timeout' }); }, 4000);
  });
}
function doLogin(user, pass, fromForm) {
  if (PROXIED) return Promise.resolve({ ok: false, error: 'not here' });
  return login(user, pass).then((r) => {
    if (r.ok) {
      creds = { user, pass }; sessionStorage.setItem('ah_auth', JSON.stringify(creds));
      setAuthed(true); hideLogin();
    } else {
      setAuthed(false);
      if (fromForm) $('loginErr').textContent = r.error || 'login failed';
      else { creds = null; sessionStorage.removeItem('ah_auth'); }   /* stale stored creds */
    }
    return r;
  });
}
function showLogin(err) {
  if (PROXIED) { location.assign('/dashboard/signin'); return; }   /* the one sign-in there: the unit's setup code */
  $('login').hidden = false; $('loginErr').textContent = err || '';
  $('luser').value = (creds && creds.user) || 'hotspot'; $('lpass').value = ''; $('lpass').focus();
}
function hideLogin() { if (!PROXIED) $('login').hidden = true; }
if (!PROXIED) $('loginForm').onsubmit = (e) => { e.preventDefault(); $('loginErr').textContent = 'signing in…'; doLogin($('luser').value, $('lpass').value, true); };
$('btnLogin').onclick = () => {
  if (authed) { creds = null; sessionStorage.removeItem('ah_auth'); setAuthed(false); try { ws.close(); } catch (_) {} }  /* reconnect drops server-side elevation */
  else showLogin('');
};

/* ---- system / power (RF-confirmed) — buttons enabled only once authed ---- */
function showPwr(msg) {
  const b = $('pwrBanner'); b.hidden = false; b.textContent = msg;
  clearTimeout(showPwr._t); showPwr._t = setTimeout(() => { b.hidden = true; }, 20000);
}
function service(action, label) {
  cmd('service', { action }).then(r => showPwr(r.ok
    ? `${label} requested — press PTT on the radio within 15 s to confirm.`
    : 'Request failed: ' + (r.error || '')));
}
$('btnRestart').onclick = () => service('restart', 'Restart');
$('btnReboot').onclick = () => { if (confirm('Reboot the Pi? (still needs an RF keyup to confirm)')) service('reboot', 'Reboot'); };
$('btnPoweroff').onclick = () => { if (confirm('Power OFF the Pi? Without physical access it will not come back. (still needs an RF keyup to confirm)')) service('poweroff', 'Power off'); };

/* ---- start ---- */
if (PROXIED)                      /* what needs the hotspot's own login is not in this page: the System tab and its page */
  ['page-system'].forEach(id => $(id).remove()),
  document.querySelectorAll('.tab[data-page=system]').forEach(t => t.remove());
else                              /* the Radio tab and the Buttons are the setup pages' */
  $('page-radio').remove(), document.querySelector('.tab[data-page=radio]').remove(), buttonsNone();
if (!PROXIED) connect();          /* served by the hotspot itself: always connect; the panel is open, login only elevates */
else fetch('/dashboard/session', { cache: 'no-store', credentials: 'same-origin' })   /* signed in to the setup pages? */
  .then(r => { if (r.status === 204) { connect(); linksOpen(); } else guestStart(); })
  .catch(guestStart);
