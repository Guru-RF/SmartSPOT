'use strict';
/* The sound of /app/: the microphone as Opus for the hotspot, and what the hotspot gives as something to hear. On the wire it
   is what docs/API.md 7.2 and docs/REMOTEPTT.md say, Opus at 16 kHz, mono, 20 ms a packet, and nothing here is needed by
   another program that speaks it. tests/web/sound_test.js runs what needs no browser. */
const SOUND = (() => {
  const RATE = 16000, FRAME = 320, MOST = 512;              /* samples a second, samples and bytes in a packet */
  const MAGIC = 0xA7, TX_AUDIO = 0x04, RX_AUDIO = 0x84;
  const RF = 1;                                             /* the flag of what comes from the receiver: another coder than the rest */

  /* ---- the frames ---- */
  /* {u8 magic, u8 op, u8 radio, u8 flags, u16 seq, u16 session} {u16 len, u8 opus[len]}, the low byte first */
  function pack(session, seq, opus) {
    const f = new Uint8Array(10 + opus.length), v = new DataView(f.buffer);
    f[0] = MAGIC; f[1] = TX_AUDIO;
    v.setUint16(4, seq & 0xFFFF, true); v.setUint16(6, session, true); v.setUint16(8, opus.length, true);
    f.set(opus, 10);
    return f;
  }
  function unpack(buf) {                                    /* null: not one of these */
    if (buf.byteLength < 11) return null;
    const v = new DataView(buf), n = v.getUint16(8, true);
    if (v.getUint8(0) !== MAGIC || v.getUint8(1) !== RX_AUDIO || buf.byteLength !== 10 + n) return null;
    return { flags: v.getUint8(3), seq: v.getUint16(4, true), session: v.getUint16(6, true), opus: new Uint8Array(buf, 10, n) };
  }
  /* A packet of 20 ms, mono? Its first byte says so (RFC 6716, 3.1). The hotspot takes no other. */
  function fits(p) {
    if (!p.length || p.length > MOST || p[0] & 4) return false;
    const c = p[0] >> 3, count = [1, 2, 2, p[1] & 63][p[0] & 3];
    const ms = c < 12 ? [10, 20, 40, 60][c & 3] : c < 16 ? [10, 20][c & 1] : [2.5, 5, 10, 20][c & 3];
    return ms * count === 20;
  }

  /* ---- another sample rate, for sound that comes in pieces ----
     A windowed sinc: what the lower rate cannot hold is taken out, and does not come back as another tone. */
  class Rate {
    constructor(from, to) {
      const gcd = (a, b) => b ? gcd(b, a % b) : a, g = gcd(from, to);
      this.up = to / g; this.down = from / g;
      const cut = 0.93 * Math.min(1, to / from), half = Math.ceil(16 / cut);
      this.half = half;
      this.taps = from === to ? null : Array.from({ length: this.up }, (_, p) => {
        const h = new Float32Array(2 * half);
        let sum = 0;
        for (let k = 0; k < 2 * half; k++) {
          const t = k - half + 1 - p / this.up, x = Math.PI * cut * t, w = t / half;
          h[k] = Math.abs(w) >= 1 ? 0 : (x ? Math.sin(x) / x : 1) * (0.42 + 0.5 * Math.cos(Math.PI * w) + 0.08 * Math.cos(2 * Math.PI * w));
          sum += h[k];
        }
        return h.map(v => v / sum);
      });
      this.kept = new Float32Array(2 * half - 1);
      this.at = half - 1; this.phase = 0;                   /* in what is kept: where the next sample of the other rate is */
    }
    push(x) {
      if (!this.taps) return x;
      const all = new Float32Array(this.kept.length + x.length), out = [];
      all.set(this.kept); all.set(x, this.kept.length);
      while (this.at + this.half < all.length) {
        const h = this.taps[this.phase], from = this.at - this.half + 1;
        let y = 0;
        for (let k = 0; k < h.length; k++) y += h[k] * all[from + k];
        out.push(y);
        this.phase += this.down;
        this.at += Math.floor(this.phase / this.up);
        this.phase %= this.up;
      }
      const drop = Math.min(all.length, this.at - this.half + 1);
      this.kept = all.slice(drop); this.at -= drop;
      return Float32Array.from(out);
    }
  }
  const rms = (x) => { let s = 0; for (const v of x) s += v * v; return Math.sqrt(s / (x.length || 1)); };

  /* ---- what a meter shows of a sound: its level, and its spectrum ----
     The sound goes to `analyser` as well as to where it is wanted. That branch leads nowhere: nothing of it is heard, and what
     is measured goes on as it is. */
  class Look {
    constructor(ctx) {
      this.ctx = ctx; this.next = 0;
      this.analyser = ctx.createAnalyser();
      this.analyser.fftSize = 512; this.analyser.smoothingTimeConstant = 0;
      this.bins = new Float32Array(this.analyser.frequencyBinCount);
    }
    /* level: the RMS of the last piece that went through; to(reading, rate): at most every 50 ms */
    at(level, to) {
      const now = performance.now(), db = (v) => Math.min(0, Math.max(-120, v));
      if (now < this.next) return;
      this.next = now + 50;
      this.analyser.getFloatFrequencyData(this.bins);
      to({ rms_db: db(20 * Math.log10(level)), bands: Array.from(this.bins, db) }, this.ctx.sampleRate);
    }
  }

  /* ---- when what comes is heard ----
     Pieces are played one after the other, a little later than they come, so that the next one is there in time. After a stall, and
     when the voice gate of the hotspot lets go of what it held back, much comes at once: the silence in it is left out then, until it
     is of now again. Times are seconds on the clock of the sound output, which runs at `rate` samples a second. */
  const LEAD = 0.12, BEHIND = 0.35, FAR = 2, QUIET = 0.003;
  class Queue {
    constructor() { this.end = 0; }
    /* when to play this piece of n samples; null: not at all */
    put(now, n, rate, loud) {
      if (this.end < now + 0.02) this.end = Math.ceil((now + LEAD) * rate) / rate;      /* the first one, or the one after a pause */
      const waits = this.end - now;
      if (waits > FAR || (waits > BEHIND && loud < QUIET)) return null;
      const at = this.end;
      this.end = Math.round(at * rate + n) / rate;          /* on a sample, so that there is no gap between two */
      return at;
    }
    clear() { this.end = 0; }
  }

  /* ---- to hear ---- */
  class Ears {
    /* meter(reading, rate), if there is one: of what is played of the channel, as it is heard. Not of the receiver: that one the
       hotspot measures itself. */
    constructor(ctx, meter) { Object.assign(this, { ctx, meter, queue: new Queue(), nodes: new Set(), decoders: {}, rates: {}, muted: false }); }
    static can() { return typeof AudioDecoder === 'function' && typeof EncodedAudioChunk === 'function'; }
    packet(flags, opus) {
      const kind = flags & RF ? 'rf' : 'tx';                /* two coders made them: each has its own decoder */
      const d = this.decoders[kind] || (this.decoders[kind] = this.decoder(kind));
      try { d.decode(new EncodedAudioChunk({ type: 'key', timestamp: this.stamp = (this.stamp || 0) + 20000, data: opus })); } catch (_) { delete this.decoders[kind]; }
    }
    decoder(kind) {
      const d = new AudioDecoder({
        output: (a) => {
          const x = new Float32Array(a.numberOfFrames), rate = a.sampleRate;
          a.copyTo(x, { planeIndex: 0, format: 'f32-planar' });
          a.close();
          this.play(x, rate, kind);
        },
        error: () => { if (this.decoders[kind] === d) delete this.decoders[kind]; },
      });
      d.configure({ codec: 'opus', sampleRate: 48000, numberOfChannels: 1 });
      return d;
    }
    play(x, rate, kind, channel = kind === 'tx') {
      if (this.muted || this.ctx.state !== 'running') return;
      const key = kind + rate, r = this.rates[key] || (this.rates[key] = new Rate(rate, this.ctx.sampleRate));
      const y = r.push(x), level = rms(y), at = y.length ? this.queue.put(this.ctx.currentTime, y.length, this.ctx.sampleRate, level) : null;
      if (at === null) return;
      const b = this.ctx.createBuffer(1, y.length, this.ctx.sampleRate), s = this.ctx.createBufferSource();
      const look = channel && this.meter ? this.look || (this.look = new Look(this.ctx)) : null;
      b.copyToChannel(y, 0);
      s.buffer = b;
      if (look) s.connect(look.analyser);
      s.connect(this.ctx.destination);
      s.onended = () => { this.nodes.delete(s); if (look) look.at(level, this.meter); };
      s.start(at); this.nodes.add(s);
    }
    hush() {                                                /* what waits to be heard is not heard any more */
      this.nodes.forEach((n) => { n.onended = null; try { n.stop(); } catch (_) {} n.disconnect(); });
      this.nodes.clear(); this.queue.clear();
    }
    mute(on) { this.muted = on; if (on) this.hush(); }
  }

  /* ---- to talk ---- */
  const CODER = { codec: 'opus', sampleRate: RATE, numberOfChannels: 1, bitrate: 20000,
                  opus: { application: 'voip', signal: 'voice', format: 'opus', frameDuration: 20000, complexity: 5 } };
  const TAIL = 100;                                         /* ms that are still taken after the button is let go: the end of the last word */
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

  class Mic {
    /* packet(opus) for every 20 ms, meter(reading, rate) while samples arrive, gone() when the microphone is taken away */
    constructor(ctx, { packet, meter, gone }) { Object.assign(this, { ctx, packet, meter, gone, on: false, turn: 0, stream: null, coder: null }); }

    /* Why somebody cannot talk with this browser, on this address; '': nothing speaks against it. */
    static not() {
      if (!window.isSecureContext) return 'insecure';
      if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia || typeof AudioWorkletNode !== 'function') return 'no microphone';
      return typeof AudioEncoder === 'function' && typeof AudioData === 'function' ? '' : 'no encoder';
    }
    encoder(packet) {
      const e = new AudioEncoder({ output: (c) => { const p = new Uint8Array(c.byteLength); c.copyTo(p); packet(p); }, error: () => { this.coder = null; } });
      e.configure(CODER);
      return e;
    }
    /* Asks for the microphone. Throws what is in not(), or 'denied'. */
    async open() {
      const no = Mic.not();
      if (no) throw new Error(no);
      const got = [];                                       /* does it make the packets that the hotspot takes? */
      try {
        const e = this.encoder((p) => got.push(p));
        for (let i = 0; i < 3; i++) this.code(e, new Float32Array(FRAME), i);
        await e.flush(); e.close();
      } catch (_) { got.length = 0; }
      if (!got.length || !got.every(fits)) throw new Error('no encoder');
      try {
        this.stream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true } });
      } catch (e) { throw new Error(e.name === 'NotFoundError' ? 'no microphone' : 'denied'); }
      const track = this.stream.getAudioTracks()[0];
      track.enabled = false;                                /* silence, but for the time that the button is down */
      try {
        await this.ctx.audioWorklet.addModule('worklet.js');
        this.node = new AudioWorkletNode(this.ctx, 'mic', { numberOfInputs: 1, numberOfOutputs: 1, channelCount: 1, channelCountMode: 'explicit' });
        this.source = this.ctx.createMediaStreamSource(this.stream);
      } catch (_) { this.close(); throw new Error('no microphone'); }
      this.node.port.onmessage = (e) => this.take(e.data);
      this.source.connect(this.node).connect(this.ctx.destination);      /* (it gives no sound: it only runs when it leads somewhere) */
      this.look = new Look(this.ctx);                       /* a second branch of this same microphone */
      this.source.connect(this.look.analyser);
      track.onended = () => { this.close(); this.gone(); };
    }
    code(e, x, n) { const d = new AudioData({ format: 'f32-planar', sampleRate: RATE, numberOfFrames: FRAME, numberOfChannels: 1, timestamp: n * 20000, data: x }); e.encode(d); d.close(); }
    start() {
      this.turn++;
      if (this.on) return;                                  /* pressed again before the end was out: the same over */
      this.on = true;
      this.look.next = 0;
      this.ctx.resume().catch(() => {});
      this.rate = new Rate(this.ctx.sampleRate, RATE); this.pcm = new Float32Array(0); this.n = 0;
      this.coder = this.encoder((p) => { if (fits(p)) this.packet(p); });
      this.stream.getAudioTracks()[0].enabled = true;
      this.node.port.postMessage(true);
    }
    take(x) {
      if (!this.on || !this.coder) return;
      const y = this.rate.push(x), all = new Float32Array(this.pcm.length + y.length);
      all.set(this.pcm); all.set(y, this.pcm.length);
      let at = 0;
      for (; at + FRAME <= all.length; at += FRAME) {
        const f = all.slice(at, at + FRAME);
        this.code(this.coder, f, this.n++);
        this.look.at(rms(f), this.meter);
      }
      this.pcm = all.slice(at);
    }
    /* Kept when the last packet has been given. */
    async stop() {
      const turn = this.turn;
      if (!this.on) return;
      await sleep(TAIL);
      if (turn !== this.turn || !this.on) return;
      this.on = false;
      this.node.port.postMessage(false);
      this.stream.getAudioTracks()[0].enabled = false;
      const e = this.coder;
      this.coder = null;
      if (e) { try { await Promise.race([e.flush(), sleep(300)]); e.close(); } catch (_) {} }
    }
    close() { this.on = false; this.coder = null; if (this.stream) this.stream.getTracks().forEach((t) => { t.onended = null; t.stop(); }); }
  }
  return { RATE, FRAME, RF, pack, unpack, fits, Rate, Queue, Ears, Mic, rms };
})();
