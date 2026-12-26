'use strict';
/* The PTT button of /app/: whether it is down, and what the hotspot says to that (docs/API.md 7.2). The hotspot decides: a
   press asks for the key, and nothing counts as on the air before the answer. A press that was refused, or that lost the key,
   is over: whoever wants to talk after that lets go and presses again, so that nobody is put on the air when they do not
   expect it. Nothing of the page is in here (that is app.js); tests/web/ptt_test.js runs it as it is. */
const PTT = (() => {
  const WHO = { rf: 'Somebody is on the radio', net: 'A link is talking', remote: 'Another operator is talking', unit: 'The hotspot is speaking' };
  const NOT_NOW = {                                         /* what a key-down can be answered */
    'busy: rf': WHO.rf, 'busy: net': WHO.net, 'busy: remote': WHO.remote, 'busy: unit': WHO.unit,
    'busy: radio': 'The radio is being set, or cannot be used now',
    'busy: parrot': 'The internal parrot is armed',
    'busy: tuning': 'The input level is being tuned',
    'busy: power': 'A power action waits for its confirmation on the radio',
    timeout: 'The hotspot did not answer',
  };
  const TAKEN = {                                           /* the why of a ptt event */
    rf: 'Somebody came in on the radio', radio: 'The radio is being set', quiet: 'No sound came from here for two seconds', time: 'That was five minutes, the longest there is',
  };

  /* ptt(on)   ask the hotspot for the key, or give it back: a promise of {ok, error?}
     mic(on)   the microphone; mic(false) is a promise that is kept when the last of the sound has been sent
     show()    after every change */
  class Button {
    constructor({ ptt, mic, show, toggle = false }) {
      Object.assign(this, { ptt, mic, show, toggle, can: false, off: '', down: false, asked: false, mine: false, owner: 'none', no: '', note: '', turn: 0, since: 0 });
    }
    /* off      there is nothing to talk to, or with
       free     nobody has the channel
       busy     somebody else has it
       asking   pressed, and no answer yet
       talking  the key is ours
       ending   let go, and the end of what was said is on its way out
       refused  still pressed, for nothing */
    get state() {
      if (!this.can) return 'off';
      if (this.no) return 'refused';
      if (this.asked) return 'asking';
      if (this.mine) return this.down ? 'talking' : 'ending';
      return this.owner === 'none' ? 'free' : 'busy';
    }
    get text() {
      const s = this.state;
      return s === 'off' ? [this.off, ''] : s === 'free' ? [this.toggle ? 'Tap to talk' : 'Hold to talk', ''] : s === 'busy' ? ['Busy', WHO[this.owner] || ''] :
        s === 'asking' ? ['One moment\u2026', ''] : s === 'talking' ? ['On the air', ''] : s === 'ending' ? ['Sending the end\u2026', ''] : ['Not now', this.no];
    }
    /* There is a session to talk in, and a microphone; or why not. */
    ready(can, off) {
      this.off = can ? '' : off;
      if (this.can === can) { this.show(); return; }
      this.can = can;
      if (!can) { this.owner = 'none'; if (this.asked || this.mine) this.lose('The connection to the hotspot was lost'); }
      this.show();
    }
    switchMode() {
      this.toggle = !this.toggle;
      if (this.down) this.drop();                           /* never carry a latched key into hold mode */
      else this.show();
    }
    press() {
      if (this.toggle && this.down) { this.release(); return; }
      if (!this.can || this.down) return;
      const turn = ++this.turn;
      Object.assign(this, { down: true, asked: true, mine: false, no: '', note: '' });
      this.mic(true);
      this.show();
      this.answer = this.ptt(true).then((r) => {
        if (turn !== this.turn || !this.asked) return;      /* another press, or lost meanwhile */
        this.asked = false;
        if (r.ok) { this.mine = true; this.since = Date.now(); }
        else {
          if (r.error === 'timeout') this.ptt(false);       /* should it have it all the same */
          const why = NOT_NOW[r.error] || r.error || 'That did not work';
          this.lose(why, Object.values(WHO).includes(why) ? '' : why);      /* who talks is on the button for as long as it is so */
        }
        this.show();
      });
    }
    release() {
      if (!this.down) return;
      const turn = this.turn;
      this.down = false; this.no = '';
      /* The last word first, and then the key; and never before it is known to be ours. Pressed again meanwhile: the same
         over goes on, and it is not given back. */
      if (this.asked || this.mine) Promise.all([this.mic(false), this.answer]).then(() => { if (turn === this.turn && this.mine) this.ptt(false); });
      this.show();
    }
    /* The page goes out of sight, where a browser may stop it at any moment: the key first, and what was not sent yet is lost. */
    drop() {
      const had = this.asked || this.mine;
      if (this.mine) this.owner = 'none';                   /* (that was us) */
      this.turn++;
      this.down = this.asked = this.mine = false; this.no = '';
      if (had) { this.ptt(false); this.mic(false); }
      this.show();
    }
    lose(why, note = why) {                                 /* no key: refused, or taken away */
      this.asked = this.mine = false;
      this.note = note;
      if (this.toggle) { this.down = false; this.note = why; }
      else if (this.down) this.no = why;
      this.mic(false);
    }
    /* {"type":"ptt"} */
    event(m) {
      if (m.granted && !this.asked && !this.mine) return;    /* a grant still on its way when the page dropped the key */
      this.owner = m.owner;
      if (!m.granted && this.mine) {
        this.mine = false;
        if (m.why || this.down) this.lose(TAKEN[m.why] || 'The hotspot took the key back');
      }
      this.show();
    }
  }
  return { WHO, NOT_NOW, TAKEN, Button };
})();
