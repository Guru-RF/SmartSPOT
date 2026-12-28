/* SmartSPOT — SvxReflector v3 client.
 *
 * Ties together srv + tls + pki + refmsg + refcrypto into the full client:
 * SRV resolve -> TCP connect -> ProtoVer -> CA bundle -> STARTTLS -> (cert
 * enrollment via CSR if needed) -> auth -> ServerInfo -> NodeInfo ->
 * StartUDPEncryption -> UDP audio. Mirrors SVXConnect-OSX/ReflectorClient.swift.
 *
 * Runs a network thread (TCP control over TLS) and, once UDP is up, a UDP
 * receive thread. The main loop drives it through the thread-safe API below:
 * it sends captured RX audio out (reflector_send_audio), drains decoded
 * network audio (reflector_rx_audio_pop) and connection/talker events
 * (reflector_get_event), and switches talkgroups (reflector_select_tg).
 */
#ifndef SMARTSPOT_REFLECTOR_H
#define SMARTSPOT_REFLECTOR_H

#include <stdint.h>
#include <stdbool.h>

#define REFLECTOR_MAX_MONITOR 64

typedef struct {
    char     domain[128];
    char     host[256];          /* static fallback "h:p,h:p" (or empty) */
    int      port;
    char     callsign[32];
    char     auth_key[128];      /* authkey-mode shared secret ("" = cert auth) */
    bool     use_authkey;        /* true: auth via HMAC-SHA1(auth_key, challenge) */
    char     email[96];
    char     state_dir[256];
    char     location[64];
    char     sysop[32];
    char     latitude[24];       /* POSIX decimal string; empty = no fix */
    char     longitude[24];
    char     locator[16];
    uint32_t default_tg;
    uint32_t monitor_tgs[REFLECTOR_MAX_MONITOR];
    int      n_monitor;
    int      tcp_heartbeat_ms;
    int      udp_heartbeat_ms;
    int      reconnect_max_ms;
} reflector_cfg_t;

typedef enum {
    RE_CONNECTED,
    RE_DISCONNECTED,
    RE_TALKER_START,
    RE_TALKER_STOP,
    RE_REQUEST_QSY,
} reflector_event_type_t;

typedef struct {
    reflector_event_type_t type;
    uint32_t               tg;
    char                   callsign[32];
} reflector_event_t;

typedef struct reflector reflector_t;

reflector_t *reflector_new(const reflector_cfg_t *cfg);
void         reflector_free(reflector_t *r);

int  reflector_start(reflector_t *r);   /* spawns the network thread */
void reflector_stop(reflector_t *r);    /* joins all threads */

bool reflector_connected(const reflector_t *r);
bool reflector_uses_cert(const reflector_t *r);     /* auth_mode == cert */
int  reflector_reset_cert_files(reflector_t *r);    /* delete .key/.csr/.crt (thread stopped) */

/* TX: send one captured Opus frame as MsgUdpAudio on the selected TG. 0/-1. */
int  reflector_send_audio(reflector_t *r, const uint8_t *opus, int len);
/* Tell the server we stopped transmitting (MsgUdpFlushSamples). */
void reflector_tx_stop(reflector_t *r);
/* Switch the selected talkgroup (+re-send the monitor list, +UDP heartbeat). */
void reflector_select_tg(reflector_t *r, uint32_t tg);
/* The one it has now: what reflector_rx_audio_pop() gives is for this TG. A reflector sends a client the audio of
 * no other; of the monitored ones it only tells who talks (RE_TALKER_*). */
uint32_t reflector_selected_tg(const reflector_t *r);

/* Permanently add a TG to the monitored set (the "lock channel" command) and
 * re-send the monitor list. Returns 0 (added or already present), -1 if the
 * monitor set is full or tg is 0. Lasts for the session (not persisted). */
int  reflector_add_monitor(reflector_t *r, uint32_t tg);

/* #5# exclusive lock: park the configured monitor set and monitor ONLY `only_tg`
 * (0 => nothing), so no other TG on this link streams; restore it on unlock.
 * Idempotent while held. Not persisted (re-applied at boot from the mutelock). */
void reflector_monitor_hold(reflector_t *r, uint32_t only_tg);
void reflector_monitor_restore(reflector_t *r);

/* Events (network thread -> main). Add the fd to poll(); drain with get_event. */
int  reflector_event_fd(const reflector_t *r);
int  reflector_get_event(reflector_t *r, reflector_event_t *out);   /* 0/-1 */

/* Decoded network audio (UDP thread -> main). */
int  reflector_rx_audio_fd(const reflector_t *r);
int  reflector_rx_audio_pop(reflector_t *r, uint8_t *out, int cap); /* len/-1 */

#endif /* SMARTSPOT_REFLECTOR_H */
