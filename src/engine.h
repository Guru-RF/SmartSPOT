/* SmartSPOT — engine: the policy hub above radio + reflector.
 *
 * Converts RF events <-> network actions and owns the half-duplex state
 * machine for the hotspot radio. main.c feeds it events (squelch edges, radio
 * RX frames, network RX frames, decoded DTMF digits, reflector
 * connection/talker events, a periodic tick); the engine drives radio_mgr
 * (PTT keying, TX audio) and the reflector (forward RX audio, flush on
 * key-down, TG select).
 *
 * Half-duplex priority: the LOCAL user wins — while the squelch is open the
 * engine forwards radio audio to the network and refuses to play network audio
 * onto the radio.
 *
 * DTMF (Phase 3): when a '*'/'#' command sequence is being entered, the engine
 * stops forwarding radio audio (the tone blocks are already withheld by the
 * audio thread) and accumulates the command; on completion it acts (TG select,
 * park, ...) and discards the buffered audio so nothing leaks (req #6).
 */
#ifndef SMARTSPOT_ENGINE_H
#define SMARTSPOT_ENGINE_H

#include <stdbool.h>
#include <stdint.h>

#include "radio.h"
#include "reflector.h"
#include "bm/brandmeister.h"
#include "allstar/allstar.h"
#include "dstar/dstar.h"
#include "echolink/echolink.h"
#include "ysf/ysf.h"
#include "command.h"   /* net_kind_t */
#include "apply.h"     /* apply_note_t */
#include "config.h"   /* dtmf_config_t */
#include "announce_worker.h"

typedef enum {
    ENG_IDLE = 0,   /* squelch closed, not transmitting               */
    ENG_RX,         /* local squelch open -> streaming to the network */
    ENG_TX,         /* network audio -> radio (PTT keyed)             */
    ENG_ANNOUNCE,   /* local CW/voice clip -> radio (PTT keyed, no net) */
    ENG_PARROT,     /* local echo: replay the recorded over (PTT, no net) */
    ENG_TEST,       /* output test: a tone -> radio (PTT, no net)         */
} engine_state_t;

/* RF-confirmed power actions (control API `service` command). The request is
 * announced on the RF and only runs after the operator keys up to confirm. */
typedef enum {
    PWR_NONE = 0,
    PWR_RESTART,    /* restart the daemon  */
    PWR_REBOOT,     /* reboot the host     */
    PWR_POWEROFF,   /* power off the host  */
} power_action_t;

#define ENGINE_MAX_LINKS 10  /* 4 svxlink + brandmeister + allstar + dstar + echolink + fusion x2 */
#define ENGINE_MAX_PRIO_TGS 16  /* per-link priority-TG table (monitor_tgs '+' markers) */

/* One configured backend ("link"). main.c builds the table from the [slots] map
 * + the created backends and passes it to engine_new; the engine selects and
 * monitors by link index. Exactly one of refl/bm/allstar is non-NULL per type. */
typedef struct {
    slot_type_t     type;       /* SLOT_SVXLINK / SLOT_BRANDMEISTER / SLOT_ALLSTAR / SLOT_DSTAR */
    reflector_t    *refl;
    brandmeister_t *bm;
    allstar_t      *allstar;
    dstar_t        *dstar;
    echolink_t     *echolink;
    ysf_t          *ysf;
    int             index;      /* which one of its type: 0 = [reflector], 1 = [reflector2], ... */
    int             priority;   /* [slots] '+' count: per-LINK priority (higher wins) */
    /* per-TG priority from the reflector's monitor_tgs '+' markers (e.g. "8+,23"):
     * a higher-priority TG preempts the current selection immediately + holds it
     * until linger. Only TGs with priority > 0 are stored. */
    struct { uint32_t tg; int8_t prio; } tg_prio[ENGINE_MAX_PRIO_TGS];
    int             n_tg_prio;
    uint32_t        default_tg; /* home TG/node the link reverts to                 */
    const char     *name;       /* domain/host (svxlink) or "brandmeister"/"allstar"
                                 * — used in logs                                   */
    const char     *label;      /* spoken indicative name (config `name`); "" => use
                                 * the generic "SVX" in announces                   */
} engine_link_t;

typedef struct engine engine_t;

/* cfg supplies DTMF config (cfg->dtmf; NULL or disabled => no DTMF), plus the
 * node/reflector/audio fields the announce subsystem reads (callsign, TGs,
 * announce_mode, ...). aw is the async voice render worker (may be NULL =>
 * CW-only announcements). quiet: this start is not spoken, neither the station ID
 * nor the links coming up (the daemon only started again for saved links). */
engine_t *engine_new(radio_mgr_t *mgr,
                     const engine_link_t *links, int n_links, const int slot_link[10],
                     int radio_idx, int net_idle_unkey_ms,
                     const config_t *cfg, ann_worker_t *aw, bool quiet);
void      engine_set_home(engine_t *e, int link, uint32_t tg);  /* default_call boot home */
void      engine_free(engine_t *e);

/* Announce-clip routing tags (the `tag` carried through the render worker):
 * NORMAL = play full-volume when idle; MIX = sum under the live feed (TG ID). */
#define ANN_TAG_NORMAL 0
#define ANN_TAG_MIX    1

/* A voice clip finished rendering (from the worker): the engine takes ownership
 * of `pcm` (mono S16, `n` samples) and plays it; `tag` is the ANN_TAG_* routing
 * value passed at submit. main.c calls this after ann_worker_take(). */
void engine_on_announce_clip(engine_t *e, int16_t *pcm, int n, int tag);

void engine_on_cos(engine_t *e, bool open);
void engine_on_radio_rx(engine_t *e, const uint8_t *opus, int len, uint8_t gen);
/* remote.c's: engine_on_cos() asks as a local over begins, before anything of it is heard. For an over that remote.c
 * opened itself (an operator over the network, who has the key) it takes the generation of that over's audio from the
 * one before, and lets it out without a tone and without the wait for a command. Any other over stays as it is. */
void remote_over(uint8_t prev_gen, bool *ct_ok, bool *holding);
/* Inbound network audio from the given link index. */
void engine_on_net_audio(engine_t *e, const uint8_t *opus, int len, int link);
void engine_on_digit(engine_t *e, char digit);
/* A reflector (svxlink) connection/talker event from the given link index. */
void engine_on_reflector_event(engine_t *e, const reflector_event_t *ev, int link);
/* Announce a link's connect/disconnect (svxlink/brandmeister/allstar). */
void engine_on_net_status(engine_t *e, int link, bool connected);

/* A talker became active on a monitored/static TG of the given link: follow it
 * so the operator can answer — point the TX selection at it and arm linger. */
void engine_on_net_talker(engine_t *e, int link, uint32_t tg);
/* A backend's word that a new stream begins on the link: BrandMeister a new stream id, D-STAR and Fusion a new header.
 * The level of what the links give the transmitter (audio.c, txlevel.h) starts from the stream's own with its first frame. */
void engine_on_net_stream(engine_t *e, int link);

/* Publish the active node's callsign for a link so announces speak it instead of
 * the bare node number (e.g. EchoLink "ON0WV-R" rather than "357361"). "" clears. */
void engine_set_link_call(engine_t *e, int link, const char *call);
/* Publish the talker's first name (BrandMeister radioid) for a link; "" clears. */
void engine_set_link_name(engine_t *e, int link, const char *name);
const char *engine_link_name(const engine_t *e, int link);
/* BrandMeister: the DMR id of the link's new talker (0: none), and no alias of it yet. */
#define ENGINE_ALIAS_LEN 112        /* DMR_TA_TEXT_MAX: an alias is never cut */
void engine_set_link_dmr(engine_t *e, int link, uint32_t id);
/* What that talker said it is (a DMR Talker Alias, checked by dmr.c; "" takes it back): taken only when id is the DMR
 * id of the talker the link has now. When its over plays already, it is told again, as more of the same talker. */
bool engine_set_link_alias(engine_t *e, int link, uint32_t id, const char *alias);

/* A node proved unmonitorable (it dropped the link within the short-uptime
 * threshold) — the daemon stopped auto-reconnecting; announce it on the RF. */
void engine_on_unmonitorable(engine_t *e, int link, uint32_t node, const char *call);

/* An inbound call/private-call is ringing on a link: the engine rings the RF
 * and answers when the operator keys up; then it's a private QSO until idle
 * (linger), after which it reverts to monitoring. caller = display name/id. */
void engine_on_incoming_call(engine_t *e, int link, const char *caller);

/* The inbound call ended on the network side (caller hung up): stop ringing or
 * leave the private QSO and return to monitoring. */
void engine_on_incoming_end(engine_t *e, int link);

/* An outbound call attempt was refused by the far node — announce it on the RF. */
void engine_on_call_reject(engine_t *e, int link, uint32_t node, int cause);
void engine_tick(engine_t *e, uint64_t now_ms);

engine_state_t engine_state(const engine_t *e);

/* ---- saved links taken over while the daemon runs (apply.h) ---------------- */

/* What is going on, in one word (the setup pages have a text for each): an over, a call, a
 * talkgroup that is being held, something spoken, the radio being set, ... NULL when nothing is and nothing has been
 * for half a minute: then starting the daemon again interrupts nobody. */
const char *engine_busy(engine_t *e, uint64_t now_ms);
/* What is selected, for the start after this one; and that start selecting it again: only on the
 * same link, and only while that goes to the same network. Nothing of it is spoken. */
void engine_selection(const engine_t *e, apply_note_t *out);
void engine_resume(engine_t *e, const apply_note_t *was);
/* Other DTMF slots for the links there are (links: for their priority). */
void engine_set_slots(engine_t *e, const engine_link_t *links, const int slot_link[10]);

/* ---- output test (radioctl.c: the Radio page of the setup pages) ----------------
 * One of the test tones (audio.h) on the transmitter, to set the output level by.
 * Nothing else starts it. The transmitter is off again max_ms after its start, and
 * that is ENGINE_TEST_MS at most: engine_test_keep() does not move it, and the tone
 * ends sooner by the transmitter's tail. It ends sooner when nobody said that for
 * ENGINE_TEST_LEASE_MS, and at once when the channel is wanted (squelch, a talker on
 * a link, an announcement). It is never started over or kept for later, and its
 * audio goes to the radio only. */
#define ENGINE_TEST_MS        300000
#define ENGINE_TEST_LOOK_MS   100       /* ... of which: the main loop looks every 30 ms meanwhile */
#define ENGINE_TEST_OLD_MS    5000      /* asked for without saying which tone: as it was when there was one */
#define ENGINE_TEST_LEASE_MS  2000
#define ENGINE_TEST_REST_MS   3000      /* after one, before the next */
typedef enum { TEST_OK = 0, TEST_OFF, TEST_BUSY, TEST_REST, TEST_FAILED } engine_test_result_t;
engine_test_result_t engine_test_start(engine_t *e, tone_t tone, int max_ms, uint64_t now_ms);     /* TEST_OFF: [audio] output_test */
bool        engine_test_keep(engine_t *e, uint64_t now_ms);     /* false: there is none (any more) */
void        engine_test_stop(engine_t *e, const char *why);
tone_t      engine_test_tone(const engine_t *e);                /* the one that is on; TONE_NONE */
int         engine_test_left_ms(const engine_t *e, uint64_t now_ms);    /* 0 = none */
const char *engine_test_why(const engine_t *e);                 /* how the last one ended, "" = none */
/* The module gets another channel: nothing is transmitted meanwhile, and an over that begins meanwhile goes to
 * nobody, to its end (as one in a calibration does). */
void        engine_set_retune(engine_t *e, bool on);
/* The receive level is measured, or is being set by what was measured (radioctl.c). The channel belongs to
 * that: nothing is transmitted, nothing received goes to a link, no call is answered and no command is taken.
 * An over that began meanwhile stays here to its end, whatever came of the measurement. */
void        engine_set_cal(engine_t *e, bool on);
/* Nothing goes on that a change of channel would break: engine_uses() is 0. */
bool        engine_quiet(const engine_t *e);
/* ... and what does go on, so that the Radio page waits only for what it has to, and says which (radioctl.h):
 * each of these is one or more of what engine_quiet() looks at, and together they are all of it. */
enum {
    ENGINE_RECEIVING    = 1 << 0,   /* the squelch is open, a command is entered, the start of an over is held back,
                                     * or the end of one still goes out: somebody, or something, is received */
    ENGINE_WAITING      = 1 << 1,   /* an announcement waits for the channel                                      */
    ENGINE_TRANSMITTING = 1 << 2,   /* an over from a link, an announcement, an echo, the output test: keyed     */
    ENGINE_TUNING       = 1 << 3,   /* #09# is on                                                                 */
    ENGINE_CALL         = 1 << 4,   /* a call rings, or was answered and is on                                    */
    ENGINE_POWER        = 1 << 5,   /* a power action waits for the key-up that confirms it, or is carried out     */
    ENGINE_RETUNE       = 1 << 6,   /* the module is given a channel (engine_set_retune): radioctl.c's own          */
    ENGINE_CLOSED       = 1 << 7,   /* engine_set_cal: a calibration of radioctl.c's, or a channel held closed for
                                     * the unit that goes down (standby.h) or for a codec without its gain        */
};
unsigned    engine_uses(const engine_t *e);
/* The Radio page takes the receiver for something of its own, a calibration or another channel, which it has said
 * already (engine_set_cal, engine_set_retune), while an over may be on. For the links that over ends here, as it does
 * when the squelch closes; the rest of it goes to nobody up to where the squelch does close, as an over that begins
 * meanwhile does: no frame of it, no command, no confirmation of a power action, no answer to a call. A command that was
 * being entered is dropped; the parrot neither keeps nor plays back any of it. Nothing when no over is on. */
void        engine_end_over(engine_t *e);
/* A level was set: that counts as use, as a change of channel does (engine_busy), so that the program is
 * not started again for saved links before the setup service has written down what it set. */
void        engine_radio_set(engine_t *e);
/* The input gain was set elsewhere: go on from there, and keep it over a restart. */
bool        engine_set_capture_pct(engine_t *e, int pct);       /* false: it could not be written down */

/* ---- control/telemetry API surface (docs/API.md, src/control.c) ------------
 * The engine stays JSON-agnostic: it emits a small typed event via a single
 * callback (run on the main thread, like every other engine_* call), and the
 * control layer serializes + fans it out. State snapshots are built by the
 * control layer from the getters below. All of this is inert unless a callback
 * is registered (engine_set_event_cb) — zero overhead otherwise. */
typedef enum {
    EV_LINK = 0,   /* link connect/disconnect (i0 = connected)               */
    EV_TALKER,     /* talker start/stop (i0 = active, text = callsign; b0: more
                    * of the same talker of the same over, told again)        */
    EV_SELECT,     /* selection changed (text = source: dtmf/api/boot/...)    */
    EV_FOLLOW,     /* followed a monitored talker or a reflector QSY          */
    EV_REVERT,     /* idle revert to the home TG                              */
    EV_TX,         /* engine state-machine / cos change (i0 = state, b0=cos)  */
    EV_OVER,       /* over ended (text = "in"/"out", d0 = seconds)            */
    EV_CALL,       /* inbound call (text = ringing/answered/ended/rejected)   */
    EV_LOCK,       /* lock/mute toggle (text = soft/hard/mute, b0 = on)       */
    EV_ANNOUNCE,   /* something was spoken (text = the announce text)         */
    EV_PARROT,     /* the internal parrot was armed or disarmed (b0 = armed)  */
} engine_event_kind_t;

typedef struct {
    engine_event_kind_t kind;
    int      link;       /* link index, or -1                                */
    uint32_t target;     /* tg / node / dgid / module-code (selector value)   */
    int      i0;         /* connected/active/state/priority/cause             */
    bool     b0;         /* cos_open / locked / on                            */
    double   d0;         /* over seconds                                      */
    char     text[200];  /* callsign / event word / announce / kind / source  */
} engine_event_t;

typedef void (*engine_event_cb)(void *ud, const engine_event_t *ev);
void engine_set_event_cb(engine_t *e, engine_event_cb cb, void *ud);

/* Snapshot getters (read-only, main-thread). */
bool        engine_cos_open(const engine_t *e);
int         engine_cur_link(const engine_t *e);
uint32_t    engine_cur_tg(const engine_t *e);
int         engine_cur_prio(const engine_t *e);
int         engine_rx_link(const engine_t *e);
bool        engine_sel_locked(const engine_t *e);
bool        engine_hard_locked(const engine_t *e);
bool        engine_ringing(const engine_t *e);
bool        engine_in_call(const engine_t *e);
const char *engine_ring_from(const engine_t *e);
int         engine_n_links(const engine_t *e);
bool        engine_follow_active(const engine_t *e);   /* on a lingering (auto-revert) selection */
uint32_t    engine_link_active_tg(const engine_t *e, int idx);  /* the TG a link is currently on */
/* The live inbound talker while playing network audio (ENG_TX): *link, the *tg it is for
 * on that link (0 = not known; not the selected one), the resolved *call and *name (each ""
 * if none). False when not playing. NULL-safe. */
bool        engine_talker(const engine_t *e, int *link, uint32_t *tg,
                          const char **call, const char **name);
/* Of the talker that was told last: its DMR id (0: none) and alias ("": none). NULL-safe. */
void        engine_talker_dmr(const engine_t *e, uint32_t *id, const char **alias);
/* Per-link info; returns false for an out-of-range idx. Any out-pointer may be NULL. */
bool        engine_link_info(const engine_t *e, int idx, slot_type_t *type,
                             const char **name, const char **label,
                             uint32_t *default_tg, int *priority);
/* Which link that is: its token in [slots], and where it went when the program started (config_link_dest()). */
bool        engine_link_id(const engine_t *e, int idx, char *token, size_t cap, const char **dest);
bool        engine_link_connected(const engine_t *e, int idx);
bool        engine_link_uses_cert(const engine_t *e, int idx);
int         engine_slot_for_link(const engine_t *e, int link);   /* DTMF digit, or -1 */
int         engine_muted_list(const engine_t *e, int *links, uint32_t *tgs, int max);

/* Run an operator command from the control API (same path as the DTMF decoder).
 * `src` tags the resulting EV_SELECT source ("api"); returns false on a rejected/
 * invalid action. engine_api_feature drives the #-code feature path (tune, lock_hard,
 * mute, manual_id, speak_ip, announce_version, announce_monitor_list), and refuses
 * every other name, the internal parrot's among them.
 * engine_api_mute sets an explicit (link,tg) mute on/off. */
bool engine_api_command(engine_t *e, const command_action_t *a, const char *src);
bool engine_api_feature(engine_t *e, const char *action);
/* The internal parrot, from the Radio page (radioctl.c): the same state as #2# (and any other code the owner gave it),
 * switched by the same action, but without the words #2# says on the air: this keys nothing. Those two are the only ways
 * to it: the control port is none, because it cannot tell who is far away. The next over is recorded and played back when
 * it ends, as with #2#, and the over that is under way, if any, is never the one: armed while something is received (the
 * squelch is open, the end of an over still goes out), that goes on as it was, to whom it went, and the parrot begins
 * with the over after it, the receiver as it is set for the parrot from then on too. Armed only while nothing else has
 * the radio (PARROT_BUSY): nothing is transmitted, no call or power action is on, nothing is tuned, calibrated or set.
 * Disarmed at any time: what was not played back yet is dropped, and so is the rest of an over that is being recorded. */
typedef enum { PARROT_SET = 0, PARROT_ALREADY, PARROT_BUSY } engine_parrot_result_t;
engine_parrot_result_t engine_parrot_arm(engine_t *e, bool on);
bool engine_parrot_armed(const engine_t *e);
bool engine_parrot_playing(const engine_t *e);
/* Select an EchoLink node by callsign (resolved against the directory). */
bool engine_api_select_call(engine_t *e, int slot, const char *call);
bool engine_api_mute(engine_t *e, int link, uint32_t tg, bool on);

/* Request an RF-confirmed power action ("restart"/"reboot"/"poweroff"): announce
 * the prompt + arm a confirm window. Returns false for an unknown action. The
 * operator's next RF keyup within the window confirms; otherwise it auto-cancels. */
bool engine_api_service(engine_t *e, const char *action);
/* Bounce one link's backend (stop+start on a detached thread) — the slot's link
 * reconnects. Returns false for an unmapped slot or if a bounce is already running. */
bool engine_api_reconnect(engine_t *e, int slot);
/* Re-enroll a cert-auth svxlink link: delete its cert files + bounce so it re-CSRs.
 * False for a non-svxlink/authkey/unmapped slot or an in-flight bounce. */
bool engine_api_reset_cert(engine_t *e, int slot);
/* main.c polls this after engine_tick: returns a confirmed+due action to execute
 * (and clears it), or PWR_NONE. */
power_action_t engine_take_power_action(engine_t *e);

#endif /* SMARTSPOT_ENGINE_H */
