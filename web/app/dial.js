'use strict';
/* The dial of /app/: how far a finger has turned it, what frequency that is, and when it is sent to the hotspot. The rules
   are those of the dashboard's Radio tab: the same limits, multiples of 6.25 kHz, and transmit goes along with receive for as
   long as the two are the same. Nothing of the page is in here (that is app.js); tests/web/dial_test.js runs it as it is. */
const DIAL = (() => {
  const RASTER = 6250;                                      /* Hz: the radio takes multiples of this */
  const STEPS = [6250, 12500, 25000, 100000, 1000000];      /* Hz: what one click of the dial can be */
  const NOTCH = 15;                                         /* degrees from one click to the next */
  const REST = 800;                                         /* ms that nobody touches it: then it is meant */

  const mhz = (hz) => (hz / 1e6).toFixed(6).replace(/0{1,2}$/, '');       /* 434.9250, 434.93125: as the Radio tab writes it */
  const step = (hz) => hz < 1e6 ? `${hz / 1000} kHz` : `${hz / 1e6} MHz`;

  /* What can be set within these limits; null: nothing. */
  function bounds(lim) {
    if (!lim) return null;
    const lo = Math.ceil(lim[0] / RASTER) * RASTER, hi = Math.floor(lim[1] / RASTER) * RASTER;
    return lo <= hi ? [lo, hi] : null;
  }

  /* n clicks of `by` Hz on from hz, down when n is negative. The channel that is set can be one the dial would not give (another
     hand wrote it): off the raster, the first click goes to the raster; outside the limits, only the way back to them is open. */
  function turned(hz, n, by, lim) {
    const b = bounds(lim), way = Math.sign(n);
    if (!b || !way || (hz <= b[0] && way < 0) || (hz >= b[1] && way > 0)) return hz;
    const on = (way > 0 ? Math.ceil(hz / RASTER) : Math.floor(hz / RASTER)) * RASTER;
    const to = on === hz ? hz + n * by : on + (n - way) * by;
    return Math.min(b[1], Math.max(b[0], to));
  }

  /* A finger on the knob, by where it is from the middle. What it turns is the way round, wherever it was put down. */
  class Knob {
    constructor() { this.at = null; this.rest = 0; this.angle = 0; }      /* angle: how the knob stands, for the drawing */
    put(x, y) { this.at = Math.atan2(y, x) * 180 / Math.PI; this.rest = 0; }
    /* clicks since the last time, clockwise is up; size: how far the edge is from the middle */
    move(x, y, size) {
      if (this.at === null || Math.hypot(x, y) < size * 0.15) return 0;   /* across the middle it says nothing of a direction */
      const now = Math.atan2(y, x) * 180 / Math.PI;
      const by = ((now - this.at + 540) % 360) - 180;                     /* the short way round */
      this.at = now;
      this.angle += by;
      this.rest += by;
      const n = Math.trunc(this.rest / NOTCH);
      this.rest -= n * NOTCH;
      return n;
    }
    lift() { this.at = null; }
    click(n) { this.angle += n * NOTCH; }                                 /* a wheel or a key turned it */
  }

  /* The channel under the dial.
       on    what the radio is on, {rx, tx, wide}; null: not known
       to    what it is being turned to, until the radio has it; null: nothing
       held  a finger is on it and turns it. When what it turned is dropped under it (the connection went, the key went down) that
             turn is over, and the finger turns nothing until it is put down again: it would go on from somewhere else
     send(channel) gives a promise of {ok, error?, said?}. show() is called after every change. */
  class Tuner {
    constructor({ send, show }) {
      Object.assign(this, { send, show, on: null, to: null, lim: null, step: 12500, held: false, busy: false, failed: false, lock: '', said: '', timer: null });
    }
    get at() { return this.to || this.on; }
    get split() { return !!this.on && this.on.rx !== this.on.tx; }      /* (not by where it is turned to: the two can meet on the way) */
    get fixed() { return !this.on || !bounds(this.lim) || this.busy || !!this.lock; }
    same(a, b) { return a.rx === b.rx && a.tx === b.tx && a.wide === b.wide; }

    /* The unit says what the radio is on, and what it may be set to. */
    has(on, lim) {
      const was = this.split, waits = this.to && !this.busy;
      this.on = on; this.lim = lim;
      if (!on || (waits && this.split !== was)) { this.held = false; this.drop(); }      /* (turned as one frequency, it says nothing of two) */
      else if (waits && this.same(this.to, on)) this.drop();
      this.show();
    }
    /* why: it cannot be turned now (''; it can). What was turned and not sent yet is not sent any more. */
    locked(why) {
      if (why === this.lock) return;
      this.lock = why;
      if (why) { this.held = false; if (!this.busy) this.drop(); }
      this.show();
    }
    turn(which, n) {
      if (this.fixed || !n) return false;
      const c = this.at, hz = turned(c[which], n, this.step, this.lim);
      if (hz === c[which]) { this.wait(); return false; }
      this.to = this.split ? Object.assign({}, c, { [which]: hz }) : Object.assign({}, c, { rx: hz, tx: hz });
      this.said = ''; this.failed = false;
      this.wait(); this.show();
      return true;
    }
    hold() { this.held = true; clearTimeout(this.timer); }
    release() { this.held = false; this.wait(); }
    wait() {                                                /* sent when it rests, not at every click on the way */
      clearTimeout(this.timer);
      if (this.to && !this.held && !this.failed) this.timer = setTimeout(() => this.go(), REST);
    }
    width(wide) {                                           /* chosen from a list: that is meant at once */
      if (this.fixed) return;
      this.to = Object.assign({}, this.at, { wide });
      this.go();
    }
    drop() { clearTimeout(this.timer); this.to = null; this.failed = false; }
    back() { this.drop(); this.said = ''; this.show(); }
    go() {
      clearTimeout(this.timer);
      if (!this.to || this.fixed) return;
      if (this.same(this.to, this.on)) { this.back(); return; }
      const to = this.to;
      this.busy = true; this.failed = false; this.said = ''; this.show();
      this.send(to).then((r) => r, () => ({ ok: false, error: 'the unit did not answer' })).then((r) => {
        this.busy = false;
        if (this.to === to) {                               /* else the connection went meanwhile: what the radio is on is asked again */
          if (r.ok) { this.on = to; this.drop(); this.said = r.said || ''; }
          else { this.failed = true; this.said = `Not saved: ${r.error || 'that did not work'}.`; }
        }
        this.show();
      });
    }
  }
  return { RASTER, STEPS, NOTCH, REST, mhz, step, bounds, turned, Knob, Tuner };
})();
