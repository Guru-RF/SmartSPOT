#!/usr/bin/env node
/* sound_test.js — the sound of /app/ (web/app/sound.js and worklet.js): the frames on the wire, byte for byte; what is made of
   the microphone and when none of it is; and when what comes is heard.

     node tests/web/sound_test.js

   The scripts run as they are, with stand-ins for what a browser gives them: the coder (a packet for every 20 ms, in which a
   test can read what went in), the sound output, the microphone, and a clock that only moves when the test says so. There is
   no Opus and no sound here; that the hotspot takes the frames is asked in tests/radio/test_remote.c. */
'use strict';
const { ROOT, TOC, T, ok, eq, main, settle, Clock, sounds, load, read } = require('./app_rig.js');

const clock = new Clock();
const hex = (b) => Buffer.from(b).toString('hex').replace(/../g, '$& ').trim();
const bytes = (...b) => new Uint8Array(b);

const S = sounds(clock), { W, Output } = S, { AudioEncoder } = S.has;
const page = load(['sound.js'], null, { ...clock.api(), ...S.has, window: { get isSecureContext() { return W.secure; } }, navigator: { mediaDevices: S.devices } });
const SOUND = require('vm').runInContext('SOUND', page);

const tone = (hz, rate, n, amp = 0.5) => Float32Array.from({ length: n }, (_, i) => amp * Math.sin(2 * Math.PI * hz * i / rate));
const level = (x, skip = 400) => { const y = x.slice(skip, x.length - skip); return Math.sqrt(y.reduce((s, v) => s + v * v, 0) / y.length); };
function through(rate, x, piece) { const out = []; for (let i = 0; i < x.length; i += piece) out.push(...rate.push(x.slice(i, i + piece))); return Float32Array.from(out); }

main('sound_test', async () => {
  T('the frames on the wire');
  eq(hex(SOUND.pack(7, 1, bytes(TOC, 0xaa, 0xbb))), 'a7 04 00 00 01 00 07 00 03 00 48 aa bb', 'what goes: magic, op, radio, flags, number, session, length, Opus');
  eq(hex(SOUND.pack(0x1234, 0x15678, bytes(1))), 'a7 04 00 00 78 56 34 12 01 00 01', 'the low byte first, and the number starts again after 65535');
  const h = read(ROOT, 'src/remote.h'), def = (n) => +h.match(new RegExp(`#define ${n} +(\\S+)`))[1];
  const f = SOUND.pack(7, 1, bytes(TOC));
  eq([f[0], f[1], f.length], [def('REMOTE_MAGIC'), def('REMOTE_TX_AUDIO'), def('REMOTE_HEAD') + 3], 'as src/remote.h has it');
  const came = bytes(0xa7, def('REMOTE_RX_AUDIO'), 0, 1, 0x02, 0x01, 7, 0, 2, 0, 9, 8);
  const u = SOUND.unpack(came.buffer);
  eq([u.flags, u.seq, u.session, [...u.opus]], [1, 0x102, 7, [9, 8]], 'what comes');
  const bad = (at, v) => { const b = came.slice(); b[at] = v; return SOUND.unpack(b.buffer); };
  eq([bad(0, 1), bad(1, 4), bad(1, 0x82), bad(8, 3), bad(8, 1), SOUND.unpack(came.slice(0, 11).buffer), SOUND.unpack(new ArrayBuffer(10)), SOUND.unpack(new ArrayBuffer(0))],
     [null, null, null, null, null, null, null, null], 'another program\u2019s, another op, a length that is not so, or cut off: nothing');
  eq(+read(ROOT, 'src/audio.h').match(/#define AH_MAX_OPUS (\d+)/)[1], 512, 'the longest packet');

  T('a packet of 20 ms, mono');
  eq([[0x48], [0x08], [0x68], [0xb8], [0xf8], [0x41, 0], [0xe3, 8]].map((p) => SOUND.fits(bytes(...p))), Array(7).fill(true), 'one of 20 in each of its kinds, two of 10, eight of 2.5');
  eq([[], [0x4c], [0x50], [0x58], [0x40], [0x49, 0], [0xe3, 7], [0x82, 0, 0]].map((p) => SOUND.fits(bytes(...p))), Array(8).fill(false), 'none, stereo, 40, 60, 10, two of 20, seven and two of 2.5');
  eq([SOUND.fits(new Uint8Array(512).fill(TOC)), SOUND.fits(new Uint8Array(513).fill(TOC))], [true, false], 'and no more than 512 bytes');

  T('another sample rate');
  for (const [from, to] of [[48000, 16000], [44100, 16000], [16000, 48000], [48000, 44100], [16000, 44100]]) {
    const x = tone(1000, from, from), whole = through(new SOUND.Rate(from, to), x, from);
    ok(Math.abs(whole.length - to) <= 40 * Math.max(1, to / from), `${from} to ${to}: a second is a second (${whole.length})`);
    for (const piece of [128, 441, 1000]) eq(Buffer.compare(Buffer.from(through(new SOUND.Rate(from, to), x, piece).buffer), Buffer.from(whole.buffer)), 0, `${from} to ${to}, ${piece} at a time: the same to the last bit`);
    ok(Math.abs(level(whole) - 0.5 / Math.SQRT2) < 0.005, `${from} to ${to}: 1 kHz is as loud as it was (${level(whole).toFixed(4)})`);
  }
  for (const hz of [8600, 10000, 15000, 17000, 23000]) ok(level(through(new SOUND.Rate(48000, 16000), tone(hz, 48000, 48000), 480)) < 0.001, `${hz} Hz has no place in 16 kHz, and does not come back as another tone`);
  const same = tone(1000, 16000, 320); eq(new SOUND.Rate(16000, 16000).push(same), same, 'the same rate: as it is');

  T('when it is heard');
  let q = new SOUND.Queue(), at = [], N = 960, R = 48000;
  for (let i = 0; i < 100; i++) at.push(q.put(i * 0.02 + (i % 7) * 0.004, N, R, 0.1));
  ok(at.every((t) => t !== null) && at.every((t, i) => !i || Math.abs(t - at[i - 1] - 0.02) < 1e-9), 'pieces that come unevenly are played one after the other');
  ok(at[0] > 0.05 && at[0] < 0.2, `a little later than they come (${at[0]} s)`);
  eq(q.put(10, N, R, 0.1) > 10, true, 'after a pause it starts anew');
  q = new SOUND.Queue(); at = [];
  for (let i = 0; i < 50; i++) at.push(q.put(0, N, R, i < 25 ? 0.0001 : 0.1));      /* a second at once: half a second of silence, and then a word */
  ok(at.slice(0, 5).every((t) => t !== null) && at.slice(15, 25).every((t) => t === null) && at.slice(25).every((t) => t !== null), 'much at once: the silence is left out, no word is');
  ok(q.end < 0.95, `... so it is of now sooner (${q.end.toFixed(2)} s instead of 1.12)`);
  q = new SOUND.Queue(); at = [];
  for (let i = 0; i < 300; i++) at.push(q.put(0, N, R, 0.1));
  eq([at.filter((t) => t === null).length > 100, q.end < 2.2], [true, true], 'and never more than two seconds behind');

  T('to hear');
  let out = new Output(), ears = new SOUND.Ears(out);
  ok(SOUND.Ears.can(), 'this browser can');
  ears.packet(1, bytes(TOC, 50)); ears.packet(1, bytes(TOC, 50)); ears.packet(2, bytes(TOC, 20)); ears.packet(0, bytes(TOC, 20)); ears.packet(4, bytes(TOC, 20));
  eq(W.decoders.map((d) => d.got.length), [2, 3], 'two coders made it, the receiver\u2019s and one for all the rest: so there are two decoders');
  eq([W.decoders[0].config.codec, W.decoders[0].config.numberOfChannels, W.decoders[0].config.description === undefined], ['opus', 1, true], 'for plain Opus packets, mono');
  eq([out.played.length, out.played[0].to, out.played[0].buffer.n, Math.round(out.played[0].buffer.d[100] * 100)], [5, 'the speaker', 960, 50], 'what comes out of them is played');
  ears.mute(true); ok(out.played.every((s) => s.stopped && !s.to), 'muted: what was waiting is not heard any more');
  ears.packet(1, bytes(TOC, 50)); eq(out.played.length, 5, 'and nothing after it');
  ears.mute(false); ears.packet(1, bytes(TOC, 50)); eq(out.played.length, 6, 'until it is not muted');
  W.decoders[0].error(new Error('x')); ears.packet(1, bytes(TOC, 50)); eq(W.decoders.length, 3, 'a decoder that gave up is replaced');
  out.state = 'suspended'; ears.packet(1, bytes(TOC, 50)); eq(out.played.length, 7, 'a browser that does not play yet is not given a heap for later');
  out = new Output(); ears = new SOUND.Ears(out);
  const samples = Float32Array.of(-1, -0.5, 0, 0.25, 0.999);
  ears.play(samples, out.sampleRate, 'pcm');
  eq([out.played[0].to, [...out.played[0].buffer.d]], [out.destination, [...samples]], 'unity through to the speaker, including near full scale');

  T('what a meter shows of the channel');
  const shown = [], loud = (n, v = 0.1) => new Float32Array(n).fill(v), hear = async (flags, n = 1, v = 10) => { for (let i = 0; i < n; i++) { ears.packet(flags, bytes(TOC, v)); await clock.run(20); } };
  out = new Output(); ears = new SOUND.Ears(out, (r, rate) => shown.push({ ...r, rate, at: clock.now })); W.bins = [-90, -45, -12];
  await hear(2); await clock.run(80); eq(shown.length, 0, 'nothing before it is heard');
  await hear(2, 1); await clock.run(200); shown.length = 0;
  await hear(2, 100); await clock.run(200);
  ok(shown.length >= 30 && shown.length <= 40 && shown.every((r, i) => !i || r.at - shown[i - 1].at >= 50 && r.at - shown[i - 1].at <= 80), `about every 50 ms (${shown.length} in two seconds)`);
  eq([shown[0].rate, Math.round(shown[0].rms_db), shown[0].bands.slice(0, 4), shown[0].bands.length], [48000, -20, [-90, -45, -12, -120], 256], 'the level and the spectrum of what is played');
  eq([out.played.every((s) => s.goes.length === 2 && s.goes[0].getFloatFrequencyData && s.goes[1] === out.destination), new Set(out.played.map((s) => s.goes[0])).size, out.played.every((s) => s.buffer.d.every((v) => v === Math.fround(0.1)))],
     [true, 1, true], 'it goes to the speaker as it came, and past the one analyser, which leads nowhere');
  shown.length = 0; await hear(1, 25); await clock.run(300);
  eq([shown.length, out.played.slice(-25).every((s) => s.goes.length === 1 && s.goes[0] === out.destination)], [0, true], 'nothing of the receiver: that is the other coder');
  for (const flags of [0, 4]) { shown.length = 0; await hear(flags, 10); await clock.run(300); ok(shown.length >= 3, `flags ${flags}: the coder of the channel`); }
  shown.length = 0; ears.play(loud(640), 16000, 'pcm', true); await clock.run(300); ears.play(loud(640), 16000, 'pcm'); await clock.run(300);
  eq(shown.length, 1, 'without Opus: only what is said to be of the channel');
  shown.length = 0; await hear(2, 5); const heardOf = shown.length; ears.mute(true); await clock.run(500); await hear(2, 5); await clock.run(500);
  eq([heardOf, shown.length], [0, 0], 'muted: what is not heard is not shown'); ears.mute(false);
  shown.length = 0; await hear(2, 10, 0); await clock.run(300); eq(shown[0].rms_db, -120, 'silence is a level too');
  shown.length = 0; await hear(2, 10, 50); await clock.run(300); const asHeard = shown[0];

  T('who can talk');
  const M = SOUND.Mic, made = () => {
    const m = new M(new Output(), { packet: (p) => m.packets.push(hex(p)), meter: (r, rate) => m.readings.push({ ...r, rate }), gone: () => { m.went = true; } });
    m.packets = []; m.readings = []; return m;
  };
  const opens = async (m) => { try { await m.open(); return ''; } catch (e) { return e.message; } };
  eq(M.not(), '', 'here: yes');
  W.secure = false; eq([M.not(), await opens(made())], ['insecure', 'insecure'], 'not on plain HTTP'); W.secure = true;
  W.refuse = 'NotAllowedError'; eq(await opens(made()), 'denied', 'the browser, or somebody, said no');
  W.refuse = 'NotFoundError'; eq(await opens(made()), 'no microphone', 'there is none'); W.refuse = '';
  W.wanted = null; W.toc = 0x58; eq([await opens(made()), W.wanted], ['no encoder', null], 'packets of 60 ms: the hotspot does not take them, and the microphone is not even asked for');
  W.noOpus = true; eq(await opens(made()), 'no encoder', 'a coder that knows no Opus'); W.noOpus = false; W.toc = TOC;
  delete page.AudioEncoder; eq(M.not(), 'no encoder', 'no WebCodecs'); page.AudioEncoder = AudioEncoder;

  T('to talk');
  const m = made(); eq(await opens(m), '', 'the microphone is there');
  const node = W.nodes[W.nodes.length - 1], block = (v = 0.5) => new Float32Array(480).fill(v), give = (n, v) => { for (let i = 0; i < n; i++) node.port.onmessage({ data: block(v) }); };
  eq([W.track.enabled, node.said, W.modules.includes('worklet.js')], [false, [], true], 'open, and silent: the button is not down');
  give(20); eq([m.packets, m.readings], [[], []], 'nothing that comes then is coded or shown');
  ok(W.branches.length === 2 && W.branches.includes(node) && W.branches.includes(m.look.analyser), 'one microphone feeds the encoder and the analyser');
  W.bins = [-90, -45, -12];
  m.start();
  eq([W.track.enabled, node.said], [true, [true]], 'the button goes down');
  give(100);
  const coder = W.coders[W.coders.length - 1];
  ok(m.packets.length >= 48 && m.packets.length <= 50, `a second is 50 packets, but for what the filter holds (${m.packets.length})`);
  eq([coder.got.every((d) => d.numberOfFrames === 320 && d.data.length === 320 && d.sampleRate === 16000 && d.numberOfChannels === 1), coder.got.slice(0, 3).map((d) => d.timestamp)], [true, [0, 20000, 40000]], 'of 320 samples at 16 kHz, one after the other');
  eq([coder.config.codec, coder.config.sampleRate, coder.config.numberOfChannels, coder.config.opus.frameDuration, coder.config.opus.format], ['opus', 16000, 1, 20000, 'opus'], 'by a coder that was asked for just that');
  ok(coder.got.every((d) => d.closed), 'and what was coded is given back');
  const reading = m.readings[0];
  eq([reading.rate, Math.round(reading.rms_db), reading.bands.slice(0, 4)], [48000, -6, [-90, -45, -12, -120]], 'microphone RMS and spectrum, including silent bins');
  eq([asHeard.rate, Math.round(asHeard.rms_db), asHeard.bands], [reading.rate, Math.round(reading.rms_db), reading.bands], 'and as loud when it is heard as when it is said');
  const before = m.packets.length;
  const over = m.stop(); give(10);
  ok(m.packets.length >= before + 4, 'let go: the end of the last word is still taken');
  await clock.run(99); eq(W.track.enabled, true, '... for 100 ms');
  await clock.run(1); await over;
  eq([W.track.enabled, node.said, coder.flushed, coder.state], [false, [true, false], true, 'closed'], 'then it is silent again, and all of it is out');
  const n = m.packets.length, count = m.readings.length; give(20); eq([m.packets.length, m.readings.length], [n, count], 'no sound or readings after that');
  m.start(); const one = W.coders[W.coders.length - 1]; m.stop(); await clock.run(50); m.start(); await clock.run(500); give(10);
  eq([one !== coder, W.coders[W.coders.length - 1] === one, W.track.enabled, one.got.length > 0], [true, true, true, true], 'each over has a coder of its own; pressed again before the end was out, it goes on');
  W.toc = 0x58; const k = m.packets.length; give(10); eq(m.packets.length, k, 'a packet that is not 20 ms is not sent'); W.toc = TOC;
  W.track.onended(); eq([m.went, W.track.stopped, m.on], [true, true, false], 'the microphone was pulled out');

  T('in the audio thread');
  let Proc = null;
  load(['worklet.js'], null, { sampleRate: 48000, AudioWorkletProcessor: class { constructor() { this.port = { said: [], postMessage: (x) => this.port.said.push(x), onmessage: null }; } }, registerProcessor: (name, c) => { eq(name, 'mic', 'its name'); Proc = c; } });
  const p = new Proc(), run = (x) => p.process([[x]]);
  for (let i = 0; i < 10; i++) ok(run(new Float32Array(128).fill(0.1)) === true, 'it stays');
  eq(p.port.said.length, 0, 'nothing leaves it while nobody asks for it');
  p.port.onmessage({ data: true });
  const all = Float32Array.from({ length: 128 * 30 }, (_, i) => i); for (let i = 0; i < 30; i++) run(all.slice(i * 128, i * 128 + 128));
  eq([p.port.said.length, p.port.said.every((b) => b.length === 480), [].concat(...p.port.said.map((b) => [...b])).every((v, i) => v === i)], [8, true, true], '10 ms at a time, and every sample once');
  p.port.onmessage({ data: false }); run(new Float32Array(1280)); eq(p.port.said.length, 8, 'let go: nothing more');
  ok(p.process([[]]) === true, 'no microphone connected yet: it waits');
  await settle();
});
