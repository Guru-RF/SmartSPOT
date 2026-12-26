/* app_rig.js — what the tests of /app/ share (ptt_test.js, sound_test.js, app_test.js): how something is checked,
   a clock that only moves when the test says so, and the scripts of web/app/ run as they are. No test by itself. */
'use strict';
const fs = require('fs'), path = require('path'), vm = require('vm');
const ROOT = path.join(__dirname, '../..');
const WEB = process.env.WEB_DIR || path.join(ROOT, 'web'), APP = path.join(WEB, 'app');

let checks = 0, failed = 0, what = '';
const T = (name) => { what = name; };
function ok(cond, text) { checks++; if (!cond) { failed++; if (failed <= 60) console.log(`FAIL [${what}] ${text}`); } return !!cond; }
function eq(got, want, text) { const a = JSON.stringify(got), b = JSON.stringify(want); return ok(a === b, `${text}: got ${a}, wanted ${b}`); }
function end(name) {
  console.log(`${name}: ${checks} checks, ${failed} failed${failed ? '' : ' — ok'}`);
  process.exit(failed ? 1 : 0);
}
/* The test itself; one that ends in the middle has failed. */
function main(name, run) { run().then(() => end(name), (e) => { console.log(`FAIL [${what}] ${e && e.stack || e}`); failed++; end(name); }); }

/* Everything that was only waiting for its turn (a promise that is kept) has had it. */
const settle = () => new Promise((r) => setImmediate(r));

class Clock {
  constructor(now = 0) { this.now = now; this.list = []; this.no = 0; }
  later(f, ms) { this.list.push({ id: ++this.no, at: this.now + Math.max(0, ms || 0), f }); return this.no; }
  /* what a page is given */
  api() {
    return {
      setTimeout: (f, ms, ...a) => this.later(() => f(...a), ms),
      setInterval: (f, ms) => {
        const id = ++this.no, next = () => this.list.push({ id, at: this.now + ms, f: () => { next(); f(); } });
        next();
        return id;
      },
      clearTimeout: (id) => { this.list = this.list.filter((t) => t.id !== id); },
      clearInterval: (id) => { this.list = this.list.filter((t) => t.id !== id); },
      performance: { now: () => this.now },
    };
  }
  async run(ms) {
    const till = this.now + ms;
    await settle();
    for (;;) {
      const t = this.list.filter((x) => x.at <= till).sort((a, b) => a.at - b.at || a.id - b.id)[0];
      if (!t) break;
      this.list.splice(this.list.indexOf(t), 1);
      this.now = Math.max(this.now, t.at);
      t.f();
      await settle();
    }
    this.now = till;
    await settle();
  }
}

/* The sound of a browser, for sound.js: the coder (a packet for every 20 ms, and in it which one it is and how loud: [TOC, n, loud
   in hundredths]), the output, and the microphone. W is what became of them, and how they shall be. */
const TOC = 0x48;                                  /* the first byte of a packet of 20 ms, mono, 16 kHz */
function sounds(clock) {
  const W = { toc: TOC, coders: [], decoders: [], secure: true, refuse: '', noOpus: false, wanted: null, track: null, modules: [], nodes: [], outputs: [],
              captures: 0, bins: [], branches: [] };
  class AudioData {
    constructor(o) { Object.assign(this, o); this.data = Float32Array.from(o.data); }
    close() { this.closed = true; }
  }
  class AudioEncoder {
    constructor({ output, error }) { Object.assign(this, { output, error, got: [], state: 'unconfigured' }); W.coders.push(this); }
    configure(c) { if (W.noOpus) throw new Error('NotSupportedError'); this.config = c; this.state = 'configured'; }
    encode(d) { this.got.push(d); const n = this.got.length; this.output({ byteLength: 3, copyTo: (to) => to.set([W.toc, n, Math.round(d.data[0] * 100)]) }); }
    flush() { this.flushed = true; return Promise.resolve(); }
    close() { this.state = 'closed'; }
  }
  class AudioDecoder {
    constructor({ output, error }) { Object.assign(this, { output, error, got: [] }); W.decoders.push(this); }
    configure(c) { this.config = c; }
    decode(c) { this.got.push(c); this.output({ numberOfFrames: 960, sampleRate: 48000, copyTo: (to) => to.fill(c.data[1] / 100), close() {} }); }
  }
  class EncodedAudioChunk { constructor(o) { Object.assign(this, o); this.data = Uint8Array.from(o.data); } }
  class AudioWorkletNode {
    constructor(ctx, name, o) { Object.assign(this, { ctx, name, o, said: [] }); this.port = { postMessage: (m) => this.said.push(m), onmessage: null }; W.nodes.push(this); }
    connect(x) { this.to = x; return x; }
  }
  class Output {
    constructor(rate = 48000) { Object.assign(this, { sampleRate: rate, state: 'running', destination: 'the speaker', played: [], born: clock.now }); this.audioWorklet = { addModule: (m) => { W.modules.push(m); return Promise.resolve(); } }; W.outputs.push(this); }
    get currentTime() { return (clock.now - this.born) / 1000; }
    resume() { this.state = 'running'; return Promise.resolve(); }
    createBuffer(ch, n, rate) { const d = new Float32Array(n); return { ch, n, rate, d, copyToChannel: (x) => d.set(x) }; }
    /* goes: all that it is connected to, to: the last of them. It says when it is over, also when it is stopped. */
    createBufferSource() {
      const o = this, over = () => { if (s.onended) s.onended(); };
      const s = { stopped: false, goes: [], onended: null, connect: (x) => { s.to = x; s.goes.push(x); }, disconnect: () => { s.to = null; s.goes = []; },
                  start: (at) => { s.at = at; o.played.push(s); clock.later(() => { if (!s.stopped) over(); }, (at - o.currentTime + s.buffer.n / s.buffer.rate) * 1000); },
                  stop: () => { s.stopped = true; clock.later(over, 0); } };
      return s;
    }
    createMediaStreamSource(stream) { return { stream, connect: (x) => { W.branches.push(x); return x; } }; }
    createAnalyser() {
      return {
        get frequencyBinCount() { return this.fftSize / 2; },
        getFloatFrequencyData(to) { to.fill(-Infinity); to.set(W.bins); },
      };
    }
  }
  const devices = { getUserMedia: (c) => {
    W.wanted = c; W.captures++;
    if (W.refuse) return Promise.reject(Object.assign(new Error('x'), { name: W.refuse }));
    W.track = { enabled: true, stopped: false, stop() { this.stopped = true; } };
    return Promise.resolve({ getAudioTracks: () => [W.track], getTracks: () => [W.track] });
  } };
  return { W, Output, devices, has: { AudioData, AudioEncoder, AudioDecoder, EncodedAudioChunk, AudioWorkletNode } };
}

/* The scripts of web/app/, one after the other, in a page that has what is in `has`; what they call `name` is the answer. */
function load(files, name, has) {
  const page = vm.createContext(has);
  for (const f of files) vm.runInContext(fs.readFileSync(path.join(APP, f), 'utf8'), page, { filename: `web/app/${f}` });
  return name ? vm.runInContext(name, page) : page;
}

module.exports = { ROOT, WEB, APP, TOC, T, ok, eq, main, settle, Clock, sounds, load, read: (...p) => fs.readFileSync(path.join(...p), 'utf8') };
