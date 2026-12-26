/* The microphone, 10 ms at a time, out of the browser's audio thread and into the page (sound.js), while it is asked for. */
class Mic extends AudioWorkletProcessor {
  constructor() {
    super();
    this.on = false; this.n = 0;
    this.block = new Float32Array(Math.round(sampleRate / 100));
    this.port.onmessage = (e) => { this.on = e.data; this.n = 0; };
  }
  process(inputs) {
    const x = inputs[0][0];
    if (!this.on || !x) return true;
    for (let i = 0; i < x.length; i++) {
      this.block[this.n++] = x[i];
      if (this.n === this.block.length) { this.port.postMessage(this.block.slice()); this.n = 0; }
    }
    return true;
  }
}
registerProcessor('mic', Mic);
