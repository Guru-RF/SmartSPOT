# Data under the voice

While the hotspot transmits, it can send a short data frame under the voice, the way
RDS sits under broadcast FM. A frame says who the hotspot is, which mode and talkgroup
are on, and which station is heard. A radio with no decoder hears the voice as before.

This is a new on-air format. It is this project's own: nothing of it was taken from
another program or firmware. This document is meant to be enough to build a receiver
or another transmitter from. The transmitter is `src/subaudio.c`. The daemon has no
receiver for this frame; the one in `tests/radio/test_subaudio.c` was written from this
text. What the daemon can receive is the frame a station sends about itself, on the same
signal: [A station's own frame](#a-stations-own-frame).

**Status.** PortaRF decoded a frame sent on the air on 2026-12-25. The hotspot sends
the frame by default unless `[subaudio] enable = false`. It reads a station's own frame by
default unless `[subaudio] input = false`. On 2026-12-26 the hotspot decoded
frames PortaRF sent on the air. Run the software tests with `make -C tests/radio test`. See
[What is not known](#what-is-not-known) for open checks.

## In short

| | |
|---|---|
| Where | 260.5 to 299.5 Hz: above the highest CTCSS tone (254.1 Hz), below the voice (300 Hz) |
| Carrier | 280 Hz, suppressed |
| Modulation | π/4-DQPSK, 31.25 symbols a second, root raised cosine pulse, roll-off 0.25 |
| Bit rate | 62.5 bit/s on the air; 27.7 bit/s of content in the longest frame |
| Level | -30 dBFS RMS as it comes (peak never over -22 dBFS): 11 dB under a CTCSS tone at this product's default |
| Protection | extended Golay (24,12) on every 12 bits, interleaved; CRC-16 over the frame |
| Frame | 3.3 to 5.6 s of symbols, by what it carries |
| How often | the first 300 ms into a transmission, the next one a second after each ends: one every 4.7 to 7.0 s |

## Where it is, and why there

A voice channel on FM has three users of its audio band:

- CTCSS tones, 67.0 to 254.1 Hz. This product makes and finds them in software on the
  same audio (`src/ctcss.c`), 38 of them, up to 250.3 Hz.
- The voice, 300 to 3000 Hz.
- A gap of 46 Hz between the two that nothing uses.

The data goes in the gap. That decides the rest:

- **No CTCSS tone is touched.** No energy of the data is put on any tone frequency. A
  decoder for the highest tone, 254.1 Hz, that takes two percent either side listens up
  to 259.2 Hz. The data begins at 260.5 Hz.
- **It is not a tone.** The carrier is suppressed and every bit is scrambled, so the
  energy is spread evenly over 39 Hz for as long as a frame lasts. Nothing in it stands
  still for the 300 ms a tone detector needs, here or anywhere else in the band.
- **It is at the edge of the voice channel, not far under it.** A receiver that cuts off
  below 300 Hz has let go of very little at 280 Hz: a fourth-order high-pass at 300 Hz
  takes 4.4 dB there, where it takes 24 dB at 150 Hz and 52 dB at 67 Hz. So what is left
  at an ordinary radio's speaker or headphone jack is still data. A radio that has its
  high-pass open, as this one has, gets all of it.
- **The voice can be kept out of it.** The transmitter takes the voice away below 300 Hz
  before it limits it (below). The data is then the only thing in its 39 Hz, whoever is
  talking and however loud. That is what makes it work under a talker; the code is for
  the receiver's noise and fading.
- **Noise is low there.** After an FM demodulator the noise rises with frequency. At
  280 Hz it is 17 dB less in each hertz than at 2 kHz.

Two frequencies are named here only to say they are not used: 180 Hz and 240 Hz are
inside the CTCSS range, a few hertz from 179.9 and 241.8 Hz. A steady tone on either
opens the wrong radio.

## The signal

Sample this at any rate; the numbers below do not depend on it.

    s(t) = A · √2 · Re{ e^(j 2π · 280 · t) · Σ_k e^(j φ_k) · h(t − k·T) }

- `T` = 32 ms: 31.25 symbols a second.
- `h` is the root raised cosine pulse with roll-off 0.25, `h(0) = 1 − 0.25 + 1/π`, of
  unit energy in a symbol. The transmitter makes 12 symbols of it (6 either side of the
  middle); a receiver filters with the same pulse.
- `A` is the RMS of the signal. The peak is at most 8.0 dB above it, whatever the
  symbols are.
- `φ_k` is the phase of symbol `k`. Each symbol carries two bits as the turn from the
  symbol before it:

  | bits (first, second) | turn |
  |---|---|
  | 00 | +45° |
  | 01 | +135° |
  | 11 | −135° |
  | 10 | −45° |

  The phase before the first symbol is 0. The phase of the carrier itself means nothing:
  a receiver compares each symbol with the one before. Every symbol turns the carrier by
  an odd number of 45° steps, so the signal never stands still.

Occupied band: 280 ± 19.53 Hz, 260.5 to 299.5 Hz. With the pulse cut to 12 symbols, what
lies below 257.9 Hz is about 51 dB under the signal and what lies above 300 Hz about
47 dB.

The transmitter needs a whole number of samples in a symbol: 256 at 8 kHz, 512 at 16 kHz,
1536 at 48 kHz. At 44.1 kHz this implementation sends nothing.

## The frame

Everything is sent most significant bit first.

    run-in     4 symbols    bit pairs 00 11 00 11; carries nothing
    sync      16 symbols    0x7C5BC622
    header    12 symbols    one Golay word
    body    12·N symbols    N Golay words, interleaved; N = 6, 8, 10 or 12

The sync word as turns per symbol, in the order sent: `01 11 11 00 01 01 10 11 11 00 01
10 00 10 00 10`. Its own shifted copies never agree with it in more than 2.3 of 16
symbols' worth, so a receiver finds the frame by looking for these 16 turns. The run-in
is there so that the first symbol of the sync word has a symbol before it.

### Header: 12 bits

    v v  m m m  T  R  C  X  F  W  P

| bits | |
|---|---|
| `vv` | version: 0. A receiver drops a frame of a version it does not know. Version 1 is [a station's own frame](#a-stations-own-frame). |
| `mmm` | mode: 0 idle, 1 SvxLink, 2 D-STAR, 3 DMR, 4 YSF, 5 EchoLink, 6 AllStar, 7 another |
| `T` | a talkgroup follows |
| `R` | a signal report follows |
| `C` | the callsign of the station that is heard follows |
| `X` (`0x8`) | the station on the sender's own input clipped at the sender's sound card |
| `F` (`0x4`) | that station is off frequency |
| `W` (`0x2`) | that station's deviation is too wide |
| `P` (`0x1`) | the sender repeats its own input (a repeater) |

`X`, `F` and `W` describe the station being repeated. They can be set only with `P`,
while the repeater is retransmitting its own input and during the tail that follows.
All three are 0 for a talker from a link. A sender that cannot tell whether
a condition occurred sends 0 for it. A 0 means “not seen” and gives no assurance that
all is well.

This hotspot sends `0000`. TailChaser (`tailchaser-duplex`) sets `P`. It also sets `X`
when at least 8 samples on its own input reach full scale in an over with speech at
-20 dBFS or more. It sets `X` as soon as both conditions are known and keeps it set
through the end of the tail. `F` and `W` are defined but no sender sets them yet.

The version stays 0. Older receivers ignore these flags and still accept every frame.
An older sender's `0000` means “nothing to say”.

### Body: whole bytes, in this order

| bytes | | when |
|---|---|---|
| 6 | the hotspot's own callsign | always |
| 3 | talkgroup, 0 to 16 777 215 | `T` |
| 1 | signal report | `R` |
| 6 | callsign of the station that is heard | `C` |
| 2 | CRC | always |

So the body is 8 to 18 bytes. It is filled with 0 bits to a whole number of 12-bit words:

| carries | bytes | words N | symbols in the frame | seconds |
|---|---|---|---|---|
| callsign | 8 | 6 | 104 | 3.33 |
| callsign, report | 9 | 6 | 104 | 3.33 |
| callsign, talkgroup | 11 | 8 | 128 | 4.10 |
| callsign, talkgroup, report | 12 | 8 | 128 | 4.10 |
| callsign, station | 14 | 10 | 152 | 4.86 |
| callsign, report, station | 15 | 10 | 152 | 4.86 |
| callsign, talkgroup, station | 17 | 12 | 176 | 5.63 |
| all of it | 18 | 12 | 176 | 5.63 |

**A callsign** is up to nine characters as one number to the base of 40, in 48 bits. The
alphabet, by value: 0 is no character (the end of a short callsign), 1 to 26 are `A` to
`Z`, 27 to 36 are `0` to `9`, 37 is `/`, 38 is `-`, 39 is any other character. The first
character counts most: `value = c1·40^8 + c2·40^7 + … + c9`. Small letters are sent as
capitals; a longer callsign is cut after nine. `OR7F` is `0x5C3765A70000`.

**A talkgroup** is whatever the mode numbers its destinations with: a talkgroup, a node
number, a module as a number, a DG-ID. A number that does not fit in 24 bits is not sent.

**A signal report** is one byte. The low four bits are the strength: 0 to 9 for S0 to S9,
10 to 15 for S9+10 dB to S9+60 dB. The high four bits are the readability, 1 to 5, or 0
when the sender says nothing of it. `0x59` is 5 and 9; `0x0D` is S9+40 with no readability.

**The CRC** is CRC-16/CCITT-FALSE: polynomial `0x1021`, begun at `0xFFFF`, nothing
reflected, nothing inverted at the end (`"123456789"` gives `0x29B1`). It is taken over
the two bytes that hold the header (`0000vvmm mTRCXFWP`) and then the body up to the CRC.
The low nibble of the second byte holds the flags, all 0 from this hotspot.

### Protection

Each 12 bits, the header and every word of the body, become 24 with the extended Golay
code: the 12 bits, then 11 check bits, then one parity bit.

- The check bits are the remainder of `word · x^11` divided by
  `x^11 + x^10 + x^6 + x^5 + x^4 + x^2 + 1` (`0xC75`).
- The parity bit makes the number of ones in the 24 even.

`0x001` becomes `0x0018EB`, `0x800` becomes `0x800C75`, `0xABC` becomes `0xABC23C`. Any
two code words differ in at least 8 bits, so three wrong bits in a word are put right.

The header's 24 bits are sent as they are, first. The body's words are interleaved: the
first bit of every word in turn, then the second bit of every word, and so on. Bit `b`
(0 to 23) of word `w` (0 to N−1) is the body's bit number `b·N + w`. A burst of up to
`3·N` wrong bits in a row is put right.

A receiver decodes the header first. Its `T`, `R` and `C` say how many words follow.

### Scrambling

Every bit after the sync word, the header's and the body's, is added modulo 2 to the next
bit of a fixed sequence. The sequence comes from a nine-bit register that starts as
`0x1FF` at the first bit of the header:

    out = reg & 1
    reg = (reg >> 1) | (((reg ^ (reg >> 5)) & 1) << 8)

It begins `1111 1111 1000 0111 1011 1000 0101 1001`. The receiver does the same.

Then the bits go out in pairs, the first bit of a pair first in the table of turns above.

### Frames to check an implementation against

As turns per symbol: `0` is 00, `1` is 01, `2` is 10, `3` is 11.

`OR7F`, SvxLink, talkgroup 26, report `0x09`, station `ON6URE`. Header `0x0F0`, as Golay
`0x0F0BE9`. Body `5C3765A70000 00001A 09 5B9E39548200 E5D6`. Words `5C3E19 7657CF A70B2E
000000 000000 01A79F 0952C1 B9EA7B 395A1D 482CDF 00EE6F 5D6F02`. 176 symbols:

    0303 1330112330120202
    330020301101132023232210223122201032313121112131123232232103111100322011030112
    132132010122012312000102302202000323210122130203001100023302332311023010232123

`OR7F`, idle, nothing else. Header `0x000`. Body `5C3765A70000 FCE8`. Words `5C3E19 7657CF
A70B2E 000000 FCE2BE 800C75`. 104 symbols:

    0303 1330112330120202
    333320132320131221010103101320021133111312030230222133131302012103201131113122310013

`ON6URE/P`, DMR, talkgroup 2062. Header `0x1C0`, as Golay `0x1C09F7`. Body `5B9E39556BC0
00080E A3E4`. 128 symbols:

    0303 1330112330120202
    320320321033003311123303133023101213213022211122022030330222120210230223331032210010320133223012321200332202

These were made by a second implementation of this text, in another language, and
`tests/radio/test_subaudio.c` holds the transmitter to them.

The test also checks a repeater frame from `ON0TST`, SvxLink, talkgroup 8670, with
`X` and `P` set. Header `0x0C9`, as Golay `0x0C9B6E`. 128 symbols.

    0303 1330112330120202
    330301303112022303112203122322000303233022311322002020131022122201330133213333320000303120022331232111103111

## The bit rate, and why it is enough

62.5 bit/s is what 39 Hz carries at two bits a symbol. Half of it is the code.

The longest frame is 156 bits of content: the header's 12 and 18 bytes. With the code,
the sync word and the run-in that is 176 symbols, 5.63 s. What changes on a hotspot
changes slowly: a talker holds the channel for several seconds, the talkgroup for
minutes, the callsign never. A frame of 3.3 to 5.6 s, repeated a second after it ends,
gives a listener who tunes in everything within 14 s at the worst and usually within 7.

It cannot be much faster where it is. A wider signal would reach a CTCSS tone or the
voice. More bits a symbol would need a cleaner channel than a handheld at the edge of
coverage gives.

## The level, and what the transmitter does around it

The data is added where the CTCSS tone is added: after the leveller, after the
pre-emphasis and after the limiter (`build_playback()` in `src/audio.c`). The emphasis
does not bend it and the limiter does not see it.

- **Level.** `[subaudio] level_db`, the RMS of the data in dBFS, -45 to -20, -30 as it
  comes. A CTCSS tone at this product's default is -16 dBFS at its peak, -19 dBFS RMS: the
  data is 11 dB under it.
- **Peak.** At most 8.0 dB over the RMS: -22 dBFS as it comes. That much is taken off
  the speech ceiling for the whole transmission, beside the room for the tone, so the sum
  never clips and the voice is as loud between two frames as under one. It costs the
  voice 0.7 dB of its peak.
- **The voice below 300 Hz.** While data is on, the voice passes a tenth-order inverse
  Chebyshev high-pass before its limiter: 40 dB down at 300 Hz and everywhere below, 3 dB
  down at 343 Hz. Without it a voice would put as much into 260 to 300 Hz as the data
  has: a woman's pitch is often there. The limiter makes a little of it again. On four
  speakers at -16 dBFS, hard into the limiter, the worst second left -58.5 dBFS of voice
  in 262 to 298 Hz: 28 dB under the data.
- **What the voice loses.** 10.6 dB in 300 to 340 Hz. From 400 Hz up it is the same
  within 0.1 dB.

Any transmitter of this format has to do the same two things: keep its own voice out of
260 to 300 Hz, and add the data after its limiter.

A frame begins 300 ms after the transmitter's audio does, so that a receiver's squelch is
open. The next one begins one second after a frame's last pulse has ended. Each frame is
made from what is true at the moment it begins. These times are this transmitter's habit
and no part of the format: a receiver takes a frame whenever one comes.

## Why no CTCSS detector confirms a tone

For any decoder:

- There is no energy to speak of on any tone. Below 257.9 Hz the data has about 50 dB
  less than in its own band.
- Where it is, it is flat. A tone decoder asks for one frequency that stands out from
  what is around it. A scrambled, suppressed-carrier signal has no such frequency.
- It is 11 dB under a real tone. A real tone beside it is decoded as before.

For this product's detector (`src/ctcss.c`): it measures the last 300 ms at each wanted
tone and at ten frequencies around it, 3.33 Hz apart. A tone is there when it stands
15 dB over the eight outer ones and 6 dB over the two next to it, for 60 ms. The highest
tone it knows is 250.3 Hz. Its outer measurements for that tone reach 267 Hz, into the
lower edge of the data. That raises what it takes for the noise around 250.3 Hz, never
the tone itself.

Tested, with the detector looking for all 38 tones at once, over 36 s each:

| what it is given | tone told |
|---|---|
| the data alone at -30 dBFS | none; nothing stood out by more than 1.3 dB |
| the data alone at -20 dBFS, the loudest it can be set | none; 0.5 dB |
| the data under a loud voice, at -30 and at -20 dBFS | none |
| the data at -30 dBFS under a voice, after a 300 Hz high-pass and de-emphasis | none |
| the data, a voice and 250.3 Hz | 250.3 Hz within half a second, and no other |
| the data, a voice and 88.5 Hz | 88.5 Hz, and no other |
| each of the last two, 20 dB weaker | the same tone |
| the data at -20 dBFS, a voice and 250.3 Hz | 250.3 Hz all the time, never lost |

## Receiving it

1. Multiply by `e^(−j 2π · 280 · t)`.
2. Filter with the same root raised cosine pulse. That is also what keeps the voice from
   300 Hz up out: use at least 12 symbols of the pulse.
3. Take one value a symbol and multiply each by the conjugate of the one before. That is
   the turn.
4. Look for the 16 turns of the sync word, at each place in the symbol where the symbols
   may be. Where they fit best is the timing; the angle of what is left over is the
   error of the carrier.
5. Decide each turn for the nearest of ±45° and ±135°. Take the scrambling off. Decode
   the header's Golay word, then as many words as it says, with the interleaving undone.
6. Check the CRC. Drop the frame if it is wrong.

From an ordinary radio's speaker or headphone output the signal has passed the radio's
high-pass and de-emphasis. Both tilt 39 Hz very little and a differential receiver does
not mind. It is weaker there, by how steep that radio's high-pass is at 280 Hz. From a
discriminator or "9600" output it is as it was sent.

Tested with the receiver of `tests/radio/test_subaudio.c`:

| what it is given | frames |
|---|---|
| the frames alone, of every kind, at -45 and -20 dBFS, made at 8, 16 and 48 kHz | all, no bit wrong |
| under a voice at -16 dBFS and a CTCSS tone, 36 s | 5 of 5, no bit wrong |
| the same at half the level, after a fourth-order 300 Hz high-pass, de-emphasis and FM noise | 5 of 5, no bit wrong |
| the data in white noise 9 dB under it in its own band | 5 of 5, 33 bits put right |

## What a radio with no decoder hears

On a radio that cuts off below 300 Hz: the voice, and a low murmur at 280 Hz that its
high-pass has turned down further. Before that high-pass the murmur is 14 dB under a
voice at -16 dBFS and steady; it is the level and the pitch of a high CTCSS tone that
leaks through, which users of 250.3 Hz know. Small speakers give little at 280 Hz.

This was worked out, not listened to. If it is heard too much, `level_db` goes down to
-45; the receiver above still had every frame at that level without noise.

## A station's own frame

A station's radio can send a frame under its own voice while it talks to the hotspot. It
says who is talking, with what radio and how much power, and in another frame where the
station is. The format is TailChaser's, in its
[SUBAUDIO-INPUT.md](https://github.com/Guru-RF/TailChaser/blob/main/docs/SUBAUDIO-INPUT.md).
The signal is the one above, up to the header: the same carrier, pulse, sync word, Golay
code, interleaving, scrambling and CRC. The header has version 1, and from there on it is
another frame:

    v v  k k k  n n  f f f f f

| bits | |
|---|---|
| `vv` | version: `01` |
| `kkk` | kind: 0 is what the station is, 1 is where it is. A receiver drops the others. |
| `nn` | how many words N the body has: 0 is 6, 1 is 8, 2 is 10, 3 is 12 |
| `fffff` | not looked at |

The body is `3·N/2` bytes. The last two are the CRC, over two bytes that hold the header
(`0000vvkk knnfffff`) and the body up to the CRC.

| bytes of kind 0 | | in a frame of |
|---|---|---|
| 6 | the station's callsign, as above | 6, 8, 10, 12 words |
| 1 | its power, `eemmmmmm`: `m · 10^(e−2)` watts; `m` = 0 is not said | 6, 8, 10, 12 words |
| 1 | the type of its radio: 1 is PortaRF, 2 SmartSPOT, 3 RT-950 Pro (Ferrite), 0 is not said; any other is shown as a number | 8, 10, 12 words |
| 2 | its firmware, 5, 5 and 6 bits: major, minor, patch; 0.0.0 is not said | 8, 10, 12 words |
| 3 or 6 | for fields to come, not looked at | 10, 12 words |

| bytes of kind 1 | | in a frame of |
|---|---|---|
| 6 | the station's callsign | 10 words, and no other |
| 3 | latitude, two's complement: `v · 90 / 2^23` degrees, north positive | |
| 3 | longitude, two's complement: `v · 180 / 2^23` degrees, east positive | |
| 1 | low three bits: how much was taken off the position: 0 nothing, 1 a tenth of a minute, 2 a minute, 3 ten minutes, 4 to 7 a degree | |

A position of exactly 0 north, 0 east is dropped: that is a GPS receiver without a fix.

### What the hotspot does with it

Unless `[subaudio] input = false`:

- It looks for frames in what the sound card gives, before the tone squelch, the
  de-emphasis and the voice gate. It looks while the squelch is closed too, so a frame is
  whole when the squelch opened after it began. It does not look while it transmits.
- **A frame counts** when it ends while the squelch is open, or while the end of that over
  is still coming in. Any other is dropped. So is a frame of version 0: it is of another
  hotspot or a repeater, and names that and not the station.
- **What is known lasts for one opening of the squelch.** Who talks in the next one is
  somebody else until that station says who it is.
- **It is shown on the dashboard**, and is `station` in the status
  ([API.md](API.md#6-state-snapshot-state-event--get_state-result)): callsign, radio,
  firmware, power, level, how many frames, and a position as a link to a map. The page
  loads nothing for it. A guest who may look at the dashboard sees it as well.
- **It is not sent on.** What goes to the links, and what the parrot repeats, passes the
  high-pass that the voice passes when the hotspot transmits: 40 dB down at 300 Hz and
  everywhere below. It costs the voice what it costs there (above). *Listen* on the
  dashboard gives the receiver as the sound card has it, with the frame. With
  `input = false` there is no such high-pass: the voice goes on as it came, with any
  frame under it.

It goes nowhere else. It is not in the hotspot's own frame, whose four flags stay 0, not
in the log, and not sent to any network. Nothing in a frame proves who sent it, so
nothing in the hotspot depends on it.

The squelch is the radio module's. With software CTCSS a carrier without the right tone
opens it too, and a station that is not let through can be shown.

Tested with `tests/radio/test_station.c`, in software:

| what it is given | frames |
|---|---|
| the seven frames of SUBAUDIO-INPUT.md, at -45 and -20 dBFS, at 8, 16, 32 and 48 kHz | all, no bit wrong |
| ten frames under a voice, beside a CTCSS tone 12 dB over them, with noise 10 dB under them in their own band | 9 at least, none wrong |
| a minute of a voice with a tone, of an unfiltered voice, of noise, of silence, of a square wave, of the hotspot's own frames | none |
| a frame at -30 dBFS under a voice, in what goes to the links | none; 43 dB less in 262 to 298 Hz, the voice from 400 Hz up the same |

## What was not chosen

- **Below 67 Hz.** Free of tones and of voice, but it relies on a transmitter and a
  receiver passing 40 Hz, next to mains hum, and nothing of it reaches the speaker
  output of an ordinary radio.
- **Across the CTCSS band at a low level.** It would have room for a faster signal. It
  touches every tone, and coexists with them only by being weak.
- **Spread thinly over the voice band.** It survives every receiver. Under a talker it
  gets a bit or two a second through, or it is heard as hiss.
- **Two tones, as FSK.** Each tone stands for as long as the bits repeat.

## Configuration

    [subaudio]
    enable   = true     # on by default, set to false to send no frame
    level_db = -30      # RMS of the data, dBFS: -45 .. -20
    input    = true     # on by default, set to false to read no frame of a station

`enable` is what the hotspot sends, `input` what it reads. Neither needs the other.

The hotspot's own radio sends it. The callsign is `[node] callsign`; without one nothing
is sent. The output test's tones go out without it.

What a frame says, by what the hotspot is doing:

| | mode | talkgroup | report | station |
|---|---|---|---|---|
| an over from a link plays | that link's | the one it is for | the last local over's strength on the dashboard's S-meter, if one has been heard | the talker, when the link names one |
| an announcement | the selected link's | the selected one | the last local over's strength on the dashboard's S-meter, if one has been heard | |
| the parrot's echo | the selected link's | the selected one | how strong the receiver had the over, as the dashboard's S-meter reads it | |

Mode by link: SvxLink is 1, D-STAR 2, BrandMeister 3 (DMR), YSF/Fusion 4, EchoLink 5,
AllStar 6. With no link selected the mode is 0.

## What is not known

- **The module.** Whether an SA818 passes 260 to 300 Hz to the transmitter as flat as it
  passes a 250.3 Hz tone was not measured. With software CTCSS in use its filters are
  bypassed and it should. With the module's own filters on, its high-pass is in the way
  and the data goes out weaker by what that takes at 280 Hz.
- **Deviation.** -30 dBFS is a level on the sound card. What it is in hertz of deviation
  was not measured. By the one measurement of a test unit in `docs/STATUS.md` (full scale
  near 2.6 kHz, narrow channel) it would be some 85 Hz RMS, beside 420 Hz for a CTCSS
  tone at -16 dBFS. That is a straight line from one unit, not a measurement of this.
- **Other radios' decoders.** The reasoning above holds for a decoder that listens within
  two percent of its tone. A decoder for 254.1 Hz that is much wider than that was not
  tried. Handheld tone squelch still needs checking.
- **DCS.** Not looked at. This product sends none.
- **How it sounds.** See above.
- **A station's frame off the air.** On 2026-12-26 the hotspot decoded frames PortaRF sent
  on the air. What the module's own high-pass leaves of it was not measured: it is bypassed
  while software CTCSS is in use, and else as `filter_highpass` says. What the receiver
  takes of the processor of a Raspberry Pi was not measured either.
- **The licence to send it.** Whether data under voice is allowed on a given frequency is
  the operator's to check.
