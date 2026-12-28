# Offline tests of the radio side: the voice gate between receiver and network, the
# one level everybody goes to the links with, the codec levels, the Radio page's socket,
# the checked change of channel, the output test, the calibration of the input gain, and the
# tones and the emphasis that are made here while the module passes the audio flat, the data frame under the voice, and
# an operator over the network in place of the radio.
# Run from the repo root with `make test-radio`.
#
# No sound card, GPIO line, radio module or link is touched: see rig.h.
#
#   make test            SAN=1: ASan + UBSan, TSAN=1: ThreadSanitizer
#   make gate-red BASELINE_SRC=/some/old/src
#                        the gate's checks on a source tree from before it
#   make norm-red BASELINE_SRC=/some/old/src
#                        the normaliser's checks on one from before that
#   make meter-red BASELINE_SRC=/some/old/src
#                        what the control port says of the audio, asked of one from before the meter
#   make auto-red BASELINE_SRC=/some/old/src
#                        what the meter measures, how often it tells and one Listen for both sides, the same way
#   make rail-red BASELINE_SRC=/some/old/src
#                        when what goes to the transmitter counts as clipped, asked of one where that began at 32700
#   make over-red BASELINE_SRC=/some/old/src
#                        whose over it is and where the answer goes, on one from before that was put right
#   make rssi-red BASELINE_SRC=/some/old/src
#                        the S-meter's readings around the squelch, the same way
#   make monitors-red BASELINE_SRC=/some/old/src
#                        the monitor list, asked of one that had only the first reflector's
#   make linger-red BASELINE_SRC=/some/old/src
#                        the time a selection stays in focus, asked of one where it was thirty seconds
#   make band-red BASELINE_SRC=/some/old/src
#                        the band and the module's identity, asked of one that took them from a pin and a name
#   make rev6-red BASELINE_SRC=/some/old/src
#                        the band of a revision 6 board, asked of one that took the external PTT for a strap
#   make select-red BASELINE_SRC=/some/old/src
#                        a selection that says for which link it is, asked of one that only looked at the digit
#   make codes-red BASELINE_SRC=/some/old/src
#                        the feature codes, asked of one where #1# was the input level's and #6# the mute
#   make tone-red BASELINE_SRC=/some/old/src
#                        the two test tones and their five minutes, asked of one that had a single one of five seconds
#   make loud-red BASELINE_SRC=/some/old/src
#                        one speech level for what the links give the transmitter, asked of one that passed it as it came
#   make parrot-red BASELINE_SRC=/some/old/src
#                        who arms the internal parrot, asked of one where the control port did
#   make live-red BASELINE_SRC=/some/old/src
#                        the Radio page while somebody is received, asked of one that waited for a quiet channel
#   make onset-red BASELINE_SRC=/some/old/src
#                        a word whose squelch line came a little late, asked of one that dropped all from before the line
#   make reply-red BASELINE_SRC=/some/old/src
#                        answer after answer of a talker on SvxLink, asked of one that ended an over with frames still queued
#   make cut-red BASELINE_SRC=/some/old/src
#                        when what goes to the transmitter counts as clipped, asked of one where a sample at the end of the scale did
#   make squelch-red BASELINE_SRC=/some/old/src
#                        the squelch level from the Radio page, asked of one that had no such thing (and 1 when not said)
#   make defaults-red BASELINE_SRC=/some/old/src
#                        both codec levels at once or neither (the radio defaults), asked of one that set them one by one
#   make norm-parity TAILCHASER=/path/to/TailChaser
#                        what reaches the encoder, sample by sample, against the normaliser of a
#                        TailChaser checkout YOU provide (nothing of it is in this repository)
#   make tx-parity TAILCHASER=/path/to/TailChaser
#                        what goes to the transmitter, sample by sample: the level of the links with its
#                        look-ahead, the ceiling and the announcements, against those of a TailChaser
#                        checkout YOU provide (nothing of it is in this repository)
ROOT   := ../..
SRC    ?= $(ROOT)/src
BUILD  ?= $(ROOT)/build/tests-radio
CC     ?= cc
PKG_CONFIG ?= pkg-config
PKGS   := opus alsa openssl

WARN   := -Wall -Wextra -Wpedantic -Wshadow -Wstrict-prototypes -Wno-unused-parameter
CFLAGS := -std=c11 -D_GNU_SOURCE $(WARN) -O2 -g -DAH_VERSION='"test"' -I../vocoder \
          $(shell $(PKG_CONFIG) --cflags $(PKGS) 2>/dev/null)
ifeq ($(SAN),1)
CFLAGS += -fsanitize=address,undefined -fno-sanitize-recover=undefined -fno-omit-frame-pointer
endif
ifeq ($(TSAN),1)
CFLAGS += -fsanitize=thread -fno-omit-frame-pointer
endif
LIBS   := $(shell $(PKG_CONFIG) --libs $(PKGS) 2>/dev/null) -lpthread -lm -Wl,--wrap=mono_ms -Wl,--wrap=opus_chan_encode

# audio.c is part of rig.c
PARTS  := engine radio opus_codec dtmf txfilter command config announce util serial_worker sa818 mixer tg
NEW    := voicegate levels radioctl control calibrate rxnorm meter txlevel
OLD    := $(filter-out txlevel,$(NEW))     # what the trees of the *-red targets have: they are older
# the tones in software, the voice beside them, the data frame under it and who talks over the network: of this tree only, the old ones of the *-red runs below have no such parts
SOFT   := ctcss emphasis subaudio remote
HDRS   := $(wildcard *.h) $(wildcard $(SRC)/*.h)

.PHONY: test gate-red norm-red norm-parity tx-parity meter-red auto-red rail-red over-red rssi-red monitors-red linger-red band-red rev6-red select-red codes-red tone-red loud-red parrot-red live-red onset-red squelch-red reply-red cut-red defaults-red clean standin
standin: $(BUILD)/standin
test: $(BUILD)/test_gate $(BUILD)/test_radio $(BUILD)/test_cal $(BUILD)/test_norm $(BUILD)/test_smeter $(BUILD)/test_meter $(BUILD)/test_tap $(BUILD)/test_over $(BUILD)/test_rssi $(BUILD)/test_monitors $(BUILD)/test_linger $(BUILD)/test_band $(BUILD)/test_select $(BUILD)/test_codes $(BUILD)/test_tone $(BUILD)/test_together $(BUILD)/test_loud $(BUILD)/test_parrot $(BUILD)/test_live $(BUILD)/test_onset $(BUILD)/test_squelch $(BUILD)/test_reply $(BUILD)/test_defaults $(BUILD)/test_ctcss $(BUILD)/test_emphasis $(BUILD)/test_subaudio $(BUILD)/test_station $(BUILD)/test_remote
	@mkdir -p $(BUILD)/tmp
	T_TMPDIR=$(BUILD)/tmp $(TEST_WRAP) $(BUILD)/test_gate
	T_TMPDIR=$(BUILD)/tmp $(TEST_WRAP) $(BUILD)/test_radio
	T_TMPDIR=$(BUILD)/tmp $(TEST_WRAP) $(BUILD)/test_cal
	T_TMPDIR=$(BUILD)/tmp $(TEST_WRAP) $(BUILD)/test_norm
	T_TMPDIR=$(BUILD)/tmp $(TEST_WRAP) $(BUILD)/test_smeter
	T_TMPDIR=$(BUILD)/tmp $(TEST_WRAP) $(BUILD)/test_meter
	T_TMPDIR=$(BUILD)/tmp $(TEST_WRAP) $(BUILD)/test_tap
	T_TMPDIR=$(BUILD)/tmp $(TEST_WRAP) $(BUILD)/test_over
	T_TMPDIR=$(BUILD)/tmp $(TEST_WRAP) $(BUILD)/test_rssi
	T_TMPDIR=$(BUILD)/tmp $(TEST_WRAP) $(BUILD)/test_monitors
	T_TMPDIR=$(BUILD)/tmp $(TEST_WRAP) $(BUILD)/test_linger
	T_TMPDIR=$(BUILD)/tmp $(TEST_WRAP) $(BUILD)/test_band
	T_TMPDIR=$(BUILD)/tmp $(TEST_WRAP) $(BUILD)/test_select
	T_TMPDIR=$(BUILD)/tmp $(TEST_WRAP) $(BUILD)/test_codes
	T_TMPDIR=$(BUILD)/tmp $(TEST_WRAP) $(BUILD)/test_tone
	T_TMPDIR=$(BUILD)/tmp $(TEST_WRAP) $(BUILD)/test_together
	T_TMPDIR=$(BUILD)/tmp $(TEST_WRAP) $(BUILD)/test_loud
	T_TMPDIR=$(BUILD)/tmp $(TEST_WRAP) $(BUILD)/test_parrot
	T_TMPDIR=$(BUILD)/tmp $(TEST_WRAP) $(BUILD)/test_live
	T_TMPDIR=$(BUILD)/tmp $(TEST_WRAP) $(BUILD)/test_onset
	T_TMPDIR=$(BUILD)/tmp $(TEST_WRAP) $(BUILD)/test_squelch
	T_TMPDIR=$(BUILD)/tmp $(TEST_WRAP) $(BUILD)/test_reply
	T_TMPDIR=$(BUILD)/tmp $(TEST_WRAP) $(BUILD)/test_defaults
	T_TMPDIR=$(BUILD)/tmp $(TEST_WRAP) $(BUILD)/test_ctcss
	T_TMPDIR=$(BUILD)/tmp $(TEST_WRAP) $(BUILD)/test_emphasis
	T_TMPDIR=$(BUILD)/tmp $(TEST_WRAP) $(BUILD)/test_subaudio
	T_TMPDIR=$(BUILD)/tmp $(TEST_WRAP) $(BUILD)/test_station
	T_TMPDIR=$(BUILD)/tmp $(TEST_WRAP) $(BUILD)/test_remote

# Only test_select gives a stand-in reflector real files to remove.
$(BUILD)/test_select: $(SRC)/pki.c
$(BUILD)/test_select: LIBS += $(SRC)/pki.c -Wl,--wrap=reflector_uses_cert,--wrap=reflector_reset_cert_files,--wrap=reflector_stop,--wrap=reflector_start

# test_gate, test_radio, test_cal, test_norm, test_smeter, test_meter, test_tap, test_over, test_rssi, test_monitors, test_linger, test_band, test_select, test_codes, test_tone, test_together, test_loud, test_parrot, test_live, test_onset, test_squelch, test_reply, test_defaults, test_ctcss, test_emphasis, test_subaudio, test_station, test_remote, and standin: the same parts running in real time, for the pages
$(BUILD)/%: %.c rig.c ../vocoder/t_log.c $(SRC)/audio.c $(addprefix $(SRC)/,$(addsuffix .c,$(PARTS) $(NEW) $(SOFT))) $(HDRS)
	@mkdir -p $(BUILD)
	$(CC) $(CFLAGS) -I$(SRC) -o $@ $< rig.c ../vocoder/t_log.c $(addprefix $(SRC)/,$(addsuffix .c,$(PARTS) $(NEW) $(SOFT))) $(LIBS)

gate-red:
	@test -f "$(BASELINE_SRC)/engine.c" || { echo "gate-red: set BASELINE_SRC to an old src/ directory"; exit 2; }
	@mkdir -p $(BUILD)/tmp
	$(CC) $(CFLAGS) -DT_BASELINE -I$(BASELINE_SRC) -o $(BUILD)/gate_baseline test_gate.c rig.c ../vocoder/t_log.c \
	  $(addprefix $(BASELINE_SRC)/,$(addsuffix .c,$(PARTS))) $(LIBS)
	@if T_TMPDIR=$(BUILD)/tmp $(BUILD)/gate_baseline; then \
	   echo "gate-red: UNEXPECTED — the old source passes every check"; exit 1; \
	 else echo "gate-red: the old source fails the checks above, as expected"; fi

norm-red:
	@test -f "$(BASELINE_SRC)/voicegate.c" || { echo "norm-red: set BASELINE_SRC to a src/ directory from before the normaliser"; exit 2; }
	@mkdir -p $(BUILD)/tmp
	$(CC) $(CFLAGS) -DT_NO_NORM -I$(BASELINE_SRC) -o $(BUILD)/norm_baseline test_norm.c rig.c ../vocoder/t_log.c \
	  $(addprefix $(BASELINE_SRC)/,$(addsuffix .c,$(PARTS) $(filter-out rxnorm meter,$(OLD)))) $(LIBS)
	@if T_TMPDIR=$(BUILD)/tmp $(BUILD)/norm_baseline; then \
	   echo "norm-red: UNEXPECTED — the old source passes every check"; exit 1; \
	 else echo "norm-red: the old source fails the checks above, as expected"; fi

meter-red:
	@test -f "$(BASELINE_SRC)/rxnorm.c" || { echo "meter-red: set BASELINE_SRC to a src/ directory from before the meter"; exit 2; }
	@mkdir -p $(BUILD)/tmp
	$(CC) $(CFLAGS) -DT_NO_METER -I$(BASELINE_SRC) -o $(BUILD)/meter_baseline test_meter.c rig.c ../vocoder/t_log.c \
	  $(addprefix $(BASELINE_SRC)/,$(addsuffix .c,$(PARTS) $(filter-out meter,$(OLD)))) $(LIBS)
	@if T_TMPDIR=$(BUILD)/tmp $(BUILD)/meter_baseline; then \
	   echo "meter-red: UNEXPECTED — the old source passes every check"; exit 1; \
	 else echo "meter-red: the old source fails the checks above, as expected"; fi

# the meter as it was first: what it measures, how often it tells, and one click for both sides
auto-red:
	@test -f "$(BASELINE_SRC)/meter.c" || { echo "auto-red: set BASELINE_SRC to a src/ directory with the meter, from before this"; exit 2; }
	@mkdir -p $(BUILD)/tmp
	$(CC) $(CFLAGS) -DT_OLD_METER -I$(BASELINE_SRC) -o $(BUILD)/auto_baseline test_meter.c rig.c ../vocoder/t_log.c \
	  $(addprefix $(BASELINE_SRC)/,$(addsuffix .c,$(PARTS) $(OLD))) $(LIBS)
	@if T_TMPDIR=$(BUILD)/tmp $(BUILD)/auto_baseline; then \
	   echo "auto-red: UNEXPECTED — the old source passes every check"; exit 1; \
	 else echo "auto-red: the old source fails the checks above, as expected"; fi

# only at the two ends of 16 bits, and what comes in as before: an exit of 1 is a check that fails, anything else says nothing
rail-red:
	@test -f "$(BASELINE_SRC)/meter.c" || { echo "rail-red: set BASELINE_SRC to the src/ directory from just before it"; exit 2; }
	@mkdir -p $(BUILD)/tmp
	$(CC) $(CFLAGS) -DT_OLD_CLIP -I$(BASELINE_SRC) -o $(BUILD)/rail_baseline test_meter.c rig.c ../vocoder/t_log.c \
	  $(addprefix $(BASELINE_SRC)/,$(addsuffix .c,$(PARTS) $(OLD))) $(LIBS)
	@T_TMPDIR=$(BUILD)/tmp $(BUILD)/rail_baseline; rc=$$?; \
	 if [ $$rc = 0 ]; then echo "rail-red: UNEXPECTED — the old source passes every check"; exit 1; \
	 elif [ $$rc != 1 ]; then echo "rail-red: it broke off (exit $$rc): that says nothing"; exit 1; \
	 else echo "rail-red: the old source fails the checks above, as expected"; fi

over-red:
	@test -f "$(BASELINE_SRC)/meter.c" || { echo "over-red: set BASELINE_SRC to a src/ directory with the meter, from before this"; exit 2; }
	@mkdir -p $(BUILD)/tmp
	$(CC) $(CFLAGS) -DT_NO_REPORT -I$(BASELINE_SRC) -o $(BUILD)/over_baseline test_over.c rig.c ../vocoder/t_log.c \
	  $(addprefix $(BASELINE_SRC)/,$(addsuffix .c,$(PARTS) $(OLD))) $(LIBS)
	@if T_TMPDIR=$(BUILD)/tmp $(BUILD)/over_baseline; then \
	   echo "over-red: UNEXPECTED — the old source passes every check"; exit 1; \
	 else echo "over-red: the old source fails the checks above, as expected"; fi

rssi-red:
	@test -f "$(BASELINE_SRC)/meter.c" || { echo "rssi-red: set BASELINE_SRC to a src/ directory with the meter, from before this"; exit 2; }
	@mkdir -p $(BUILD)/tmp
	$(CC) $(CFLAGS) -DT_OLD_RSSI -I$(BASELINE_SRC) -o $(BUILD)/rssi_baseline test_rssi.c rig.c ../vocoder/t_log.c \
	  $(addprefix $(BASELINE_SRC)/,$(addsuffix .c,$(PARTS) $(OLD))) $(LIBS)
	@if T_TMPDIR=$(BUILD)/tmp $(BUILD)/rssi_baseline; then \
	   echo "rssi-red: UNEXPECTED — the old source passes every check"; exit 1; \
	 else echo "rssi-red: the old source fails the checks above, as expected"; fi

monitors-red:
	@test -f "$(BASELINE_SRC)/meter.c" || { echo "monitors-red: set BASELINE_SRC to the src/ directory from just before it"; exit 2; }
	@mkdir -p $(BUILD)/tmp
	$(CC) $(CFLAGS) -I$(BASELINE_SRC) -o $(BUILD)/monitors_baseline test_monitors.c rig.c ../vocoder/t_log.c \
	  $(addprefix $(BASELINE_SRC)/,$(addsuffix .c,$(PARTS) $(OLD))) $(LIBS)
	@if T_TMPDIR=$(BUILD)/tmp $(BUILD)/monitors_baseline; then \
	   echo "monitors-red: UNEXPECTED — the old source passes every check"; exit 1; \
	 else echo "monitors-red: the old source fails the checks above, as expected"; fi

linger-red:
	@test -f "$(BASELINE_SRC)/meter.c" || { echo "linger-red: set BASELINE_SRC to the src/ directory from just before it"; exit 2; }
	@mkdir -p $(BUILD)/tmp
	$(CC) $(CFLAGS) -I$(BASELINE_SRC) -o $(BUILD)/linger_baseline test_linger.c rig.c ../vocoder/t_log.c \
	  $(addprefix $(BASELINE_SRC)/,$(addsuffix .c,$(PARTS) $(OLD))) $(LIBS)
	@if T_TMPDIR=$(BUILD)/tmp $(BUILD)/linger_baseline; then \
	   echo "linger-red: UNEXPECTED — the old source passes every check"; exit 1; \
	 else echo "linger-red: the old source fails the checks above, as expected"; fi

band-red:
	@test -f "$(BASELINE_SRC)/meter.c" || { echo "band-red: set BASELINE_SRC to the src/ directory from just before it"; exit 2; }
	@mkdir -p $(BUILD)/tmp
	$(CC) $(CFLAGS) -DT_NO_BAND -DT_NO_REV6 -I$(BASELINE_SRC) -o $(BUILD)/band_baseline test_band.c rig.c ../vocoder/t_log.c \
	  $(addprefix $(BASELINE_SRC)/,$(addsuffix .c,$(PARTS) $(OLD))) $(LIBS)
	@if T_TMPDIR=$(BUILD)/tmp $(BUILD)/band_baseline; then \
	   echo "band-red: UNEXPECTED — the old source passes every check"; exit 1; \
	 else echo "band-red: the old source fails the checks above, as expected"; fi

select-red:
	@test -f "$(BASELINE_SRC)/meter.c" || { echo "select-red: set BASELINE_SRC to the src/ directory from just before it"; exit 2; }
	@mkdir -p $(BUILD)/tmp
	$(CC) $(CFLAGS) -DT_NO_DEST -I$(BASELINE_SRC) -o $(BUILD)/select_baseline test_select.c rig.c ../vocoder/t_log.c \
	  $(addprefix $(BASELINE_SRC)/,$(addsuffix .c,$(PARTS) $(OLD))) $(LIBS)
	@if T_TMPDIR=$(BUILD)/tmp $(BUILD)/select_baseline; then \
	   echo "select-red: UNEXPECTED — the old source passes every check"; exit 1; \
	 else echo "select-red: the old source fails the checks above, as expected"; fi

codes-red:
	@test -f "$(BASELINE_SRC)/meter.c" || { echo "codes-red: set BASELINE_SRC to the src/ directory from just before it"; exit 2; }
	@mkdir -p $(BUILD)/tmp
	$(CC) $(CFLAGS) -I$(BASELINE_SRC) -o $(BUILD)/codes_baseline test_codes.c rig.c ../vocoder/t_log.c \
	  $(addprefix $(BASELINE_SRC)/,$(addsuffix .c,$(PARTS) $(OLD))) $(LIBS)
	@if T_TMPDIR=$(BUILD)/tmp $(BUILD)/codes_baseline; then \
	   echo "codes-red: UNEXPECTED — the old source passes every check"; exit 1; \
	 else echo "codes-red: the old source fails the checks above, as expected"; fi

tone-red:
	@test -f "$(BASELINE_SRC)/meter.c" || { echo "tone-red: set BASELINE_SRC to the src/ directory from just before it"; exit 2; }
	@mkdir -p $(BUILD)/tmp
	$(CC) $(CFLAGS) -I$(BASELINE_SRC) -o $(BUILD)/tone_baseline test_tone.c rig.c ../vocoder/t_log.c \
	  $(addprefix $(BASELINE_SRC)/,$(addsuffix .c,$(PARTS) $(OLD))) $(LIBS)
	@if T_TMPDIR=$(BUILD)/tmp $(BUILD)/tone_baseline; then \
	   echo "tone-red: UNEXPECTED — the old source passes every check"; exit 1; \
	 else echo "tone-red: the old source fails the checks above, as expected"; fi

loud-red:
	@test -f "$(BASELINE_SRC)/meter.c" || { echo "loud-red: set BASELINE_SRC to the src/ directory from just before it"; exit 2; }
	@mkdir -p $(BUILD)/tmp
	$(CC) $(CFLAGS) -DT_NO_LOUD -I$(BASELINE_SRC) -o $(BUILD)/loud_baseline test_loud.c rig.c ../vocoder/t_log.c \
	  $(addprefix $(BASELINE_SRC)/,$(addsuffix .c,$(PARTS) $(OLD))) $(LIBS)
	@if T_TMPDIR=$(BUILD)/tmp $(BUILD)/loud_baseline; then \
	   echo "loud-red: UNEXPECTED — the old source passes every check"; exit 1; \
	 else echo "loud-red: the old source fails the checks above, as expected"; fi

parrot-red:
	@test -f "$(BASELINE_SRC)/meter.c" || { echo "parrot-red: set BASELINE_SRC to the src/ directory from just before it"; exit 2; }
	@mkdir -p $(BUILD)/tmp
	$(CC) $(CFLAGS) -I$(BASELINE_SRC) -o $(BUILD)/parrot_baseline test_parrot.c rig.c ../vocoder/t_log.c \
	  $(addprefix $(BASELINE_SRC)/,$(addsuffix .c,$(PARTS) $(OLD))) $(LIBS)
	@T_TMPDIR=$(BUILD)/tmp $(BUILD)/parrot_baseline; rc=$$?; \
	 if [ $$rc = 0 ]; then echo "parrot-red: UNEXPECTED — the old source passes every check"; exit 1; \
	 elif [ $$rc != 1 ]; then echo "parrot-red: it broke off (exit $$rc): that says nothing"; exit 1; \
	 else echo "parrot-red: the old source fails the checks above, as expected"; fi

live-red:
	@test -f "$(BASELINE_SRC)/radioctl.c" || { echo "live-red: set BASELINE_SRC to the src/ directory from just before it"; exit 2; }
	@mkdir -p $(BUILD)/tmp
	$(CC) $(CFLAGS) -DT_OLD_GATE -I$(BASELINE_SRC) -o $(BUILD)/live_baseline test_live.c rig.c ../vocoder/t_log.c \
	  $(addprefix $(BASELINE_SRC)/,$(addsuffix .c,$(PARTS) $(OLD))) $(LIBS)
	@T_TMPDIR=$(BUILD)/tmp $(BUILD)/live_baseline; rc=$$?; \
	 if [ $$rc = 0 ]; then echo "live-red: UNEXPECTED — the old source passes every check"; exit 1; \
	 elif [ $$rc != 1 ]; then echo "live-red: it broke off (exit $$rc): that says nothing"; exit 1; \
	 else echo "live-red: the old source fails the checks above, as expected"; fi

onset-red:
	@test -f "$(BASELINE_SRC)/radioctl.c" || { echo "onset-red: set BASELINE_SRC to the src/ directory from just before it"; exit 2; }
	@mkdir -p $(BUILD)/tmp
	$(CC) $(CFLAGS) -DT_OLD_ONSET -I$(BASELINE_SRC) -o $(BUILD)/onset_baseline test_onset.c rig.c ../vocoder/t_log.c \
	  $(addprefix $(BASELINE_SRC)/,$(addsuffix .c,$(PARTS) $(OLD))) $(LIBS)
	@T_TMPDIR=$(BUILD)/tmp $(BUILD)/onset_baseline; rc=$$?; \
	 if [ $$rc = 0 ]; then echo "onset-red: UNEXPECTED — the old source passes every check"; exit 1; \
	 elif [ $$rc != 1 ]; then echo "onset-red: it broke off (exit $$rc): that says nothing"; exit 1; \
	 else echo "onset-red: the old source fails the checks above, as expected"; fi

squelch-red:
	@test -f "$(BASELINE_SRC)/radioctl.c" || { echo "squelch-red: set BASELINE_SRC to the src/ directory from just before it"; exit 2; }
	@mkdir -p $(BUILD)/tmp
	$(CC) $(CFLAGS) -I$(BASELINE_SRC) -o $(BUILD)/squelch_baseline test_squelch.c rig.c ../vocoder/t_log.c \
	  $(addprefix $(BASELINE_SRC)/,$(addsuffix .c,$(PARTS) $(OLD))) $(LIBS)
	@T_TMPDIR=$(BUILD)/tmp $(BUILD)/squelch_baseline; rc=$$?; \
	 if [ $$rc = 0 ]; then echo "squelch-red: UNEXPECTED — the old source passes every check"; exit 1; \
	 elif [ $$rc != 1 ]; then echo "squelch-red: it broke off (exit $$rc): that says nothing"; exit 1; \
	 else echo "squelch-red: the old source fails the checks above, as expected"; fi

reply-red:
	@test -f "$(BASELINE_SRC)/radioctl.c" || { echo "reply-red: set BASELINE_SRC to the src/ directory from just before it"; exit 2; }
	@mkdir -p $(BUILD)/tmp
	$(CC) $(CFLAGS) -I$(BASELINE_SRC) -o $(BUILD)/reply_baseline test_reply.c rig.c ../vocoder/t_log.c \
	  $(addprefix $(BASELINE_SRC)/,$(addsuffix .c,$(PARTS) $(OLD))) $(LIBS)
	@T_TMPDIR=$(BUILD)/tmp $(BUILD)/reply_baseline; rc=$$?; \
	 if [ $$rc = 0 ]; then echo "reply-red: UNEXPECTED — the old source passes every check"; exit 1; \
	 elif [ $$rc != 1 ]; then echo "reply-red: it broke off (exit $$rc): that says nothing"; exit 1; \
	 else echo "reply-red: the old source fails the checks above, as expected"; fi

rev6-red:
	@test -f "$(BASELINE_SRC)/detect.c" || { echo "rev6-red: set BASELINE_SRC to the src/ directory from just before it"; exit 2; }
	@mkdir -p $(BUILD)/tmp
	$(CC) $(CFLAGS) -DT_NO_REV6 -I$(BASELINE_SRC) -o $(BUILD)/rev6_baseline test_band.c rig.c ../vocoder/t_log.c \
	  $(addprefix $(BASELINE_SRC)/,$(addsuffix .c,$(PARTS) $(OLD))) $(LIBS)
	@T_TMPDIR=$(BUILD)/tmp $(BUILD)/rev6_baseline; rc=$$?; \
	 if [ $$rc = 0 ]; then echo "rev6-red: UNEXPECTED — the old source passes every check"; exit 1; \
	 elif [ $$rc != 1 ]; then echo "rev6-red: it broke off (exit $$rc): that says nothing"; exit 1; \
	 else echo "rev6-red: the old source fails the checks above, as expected"; fi

defaults-red:
	@test -f "$(BASELINE_SRC)/radioctl.c" || { echo "defaults-red: set BASELINE_SRC to the src/ directory from just before it"; exit 2; }
	@mkdir -p $(BUILD)/tmp
	$(CC) $(CFLAGS) -I$(BASELINE_SRC) -o $(BUILD)/defaults_baseline test_defaults.c rig.c ../vocoder/t_log.c \
	  $(addprefix $(BASELINE_SRC)/,$(addsuffix .c,$(PARTS) $(OLD))) $(LIBS)
	@T_TMPDIR=$(BUILD)/tmp $(BUILD)/defaults_baseline; rc=$$?; \
	 if [ $$rc = 0 ]; then echo "defaults-red: UNEXPECTED — the old source passes every check"; exit 1; \
	 elif [ $$rc != 1 ]; then echo "defaults-red: it broke off (exit $$rc): that says nothing"; exit 1; \
	 else echo "defaults-red: the old source fails the checks above, as expected"; fi

# what this unit cut, and not a sample that came at the end of the scale: test_meter.c, as it is, on the source from just before
cut-red:
	@test -f "$(BASELINE_SRC)/radioctl.c" || { echo "cut-red: set BASELINE_SRC to the src/ directory from just before it"; exit 2; }
	@mkdir -p $(BUILD)/tmp
	$(CC) $(CFLAGS) -I$(BASELINE_SRC) -o $(BUILD)/cut_baseline test_meter.c rig.c ../vocoder/t_log.c \
	  $(addprefix $(BASELINE_SRC)/,$(addsuffix .c,$(PARTS) $(OLD))) $(LIBS)
	@T_TMPDIR=$(BUILD)/tmp $(BUILD)/cut_baseline; rc=$$?; \
	 if [ $$rc = 0 ]; then echo "cut-red: UNEXPECTED — the old source passes every check"; exit 1; \
	 elif [ $$rc != 1 ]; then echo "cut-red: it broke off (exit $$rc): that says nothing"; exit 1; \
	 else echo "cut-red: the old source fails the checks above, as expected"; fi

# TailChaser's file is compiled from where it is, by its own header; GPL-3.0-or-later, its LICENSE.
norm-parity:
	@test -f "$(TAILCHASER)/src/audioproc.c" || { echo "norm-parity: set TAILCHASER to a checkout of it"; exit 2; }
	@mkdir -p $(BUILD)/tmp
	$(CC) -std=c11 -D_GNU_SOURCE -O2 -g -c -o $(BUILD)/tailchaser_audioproc.o $(TAILCHASER)/src/audioproc.c
	$(CC) $(CFLAGS) -I$(SRC) -DTAILCHASER_AUDIOPROC='"$(TAILCHASER)/src/audioproc.h"' -o $(BUILD)/norm_parity norm_parity.c rig.c ../vocoder/t_log.c $(BUILD)/tailchaser_audioproc.o \
	  $(addprefix $(SRC)/,$(addsuffix .c,$(PARTS) $(NEW) $(SOFT))) $(LIBS)
	T_TMPDIR=$(BUILD)/tmp $(TEST_WRAP) $(BUILD)/norm_parity

# The same for what goes to the transmitter. Its src/audioproc.c is compiled from where it is, as above. The limiter of
# its announcements (announce_begin(), with sat16()) is cut out of its src/engine.c into $(BUILD)/tailchaser_tx.c and
# compiled the same way; NET_LOOK and the defaults compared are cut out of its src/engine.c and src/config.c into
# $(BUILD)/tailchaser_tx.h. A checkout where they are not where they were is refused, not guessed at.
TC_CUT := -e 's/e->cfg->audio\.sample_rate/tc_rate/g' -e 's/e->frame/tc_frame/g' -e 's/an->level_db/tc_level_db/g' \
          -e 's/return;/return NULL;/g' -e 's/sat16(/tc_sat16(/g'
tx-parity:
	@test -f "$(TAILCHASER)/src/audioproc.c" -a -f "$(TAILCHASER)/src/engine.c" -a -f "$(TAILCHASER)/src/config.c" || \
	  { echo "tx-parity: set TAILCHASER to a checkout of it"; exit 2; }
	@mkdir -p $(BUILD)/tmp
	$(CC) -std=c11 -D_GNU_SOURCE -O2 -g -c -o $(BUILD)/tailchaser_audioproc.o $(TAILCHASER)/src/audioproc.c
	@{ echo '/* cut out of $(TAILCHASER)/src by make tx-parity: GPL-3.0-or-later, its LICENSE; not part of this repository */'; \
	   sed -n 's/^#define NET_LOOK[[:space:]]*\([0-9][0-9]*\).*/#define TC_NET_LOOK \1/p' $(TAILCHASER)/src/engine.c; \
	   sed -n 's/^[[:space:]]*cfg->tx\.normalize[[:space:]]*=[[:space:]]*\([^;]*\);.*/#define TC_TX_NORMALIZE (\1)/p' $(TAILCHASER)/src/config.c; \
	   sed -n 's/^[[:space:]]*cfg->tx\.normalize_max_gain_db[[:space:]]*=[[:space:]]*\([^;]*\);.*/#define TC_TX_MOST (\1)/p' $(TAILCHASER)/src/config.c; \
	   sed -n 's/^[[:space:]]*cfg->tx\.limit_db[[:space:]]*=[[:space:]]*\([^;]*\);.*/#define TC_TX_LIMIT (\1)/p' $(TAILCHASER)/src/config.c; \
	   sed -n 's/^[[:space:]]*cfg->announce\.level_db[[:space:]]*=[[:space:]]*\([^;]*\);.*/#define TC_ANN_LEVEL (\1)/p' $(TAILCHASER)/src/config.c; \
	   echo '#include <stdint.h>'; \
	   echo '/* announce_begin(): the clip (malloc, taken) at its level, its peaks limited; calloc, whole frames */'; \
	   echo 'int16_t *tc_announce(int16_t *pcm, int n, int tc_rate, int tc_frame, float tc_level_db);'; \
	 } > $(BUILD)/tailchaser_tx.h
	@{ echo '/* cut out of $(TAILCHASER)/src/engine.c by make tx-parity: GPL-3.0-or-later, its LICENSE; not part of this repository */'; \
	   echo '#include "audioproc.h"'; echo '#include <math.h>'; echo '#include <stdint.h>'; echo '#include <stdlib.h>'; \
	   sed -n '/^static inline int16_t sat16(float v)$$/,/^}$$/p' $(TAILCHASER)/src/engine.c | sed 's/sat16(float v)/tc_sat16(float v)/'; \
	   echo 'int16_t *tc_announce(int16_t *pcm, int n, int tc_rate, int tc_frame, float tc_level_db);'; \
	   echo 'int16_t *tc_announce(int16_t *pcm, int n, int tc_rate, int tc_frame, float tc_level_db)'; echo '{'; \
	   sed -n '/^    lvl_t l;$$/,/^    free(pcm);$$/p' $(TAILCHASER)/src/engine.c | sed $(TC_CUT); \
	   echo '    return whole;'; echo '}'; \
	 } > $(BUILD)/tailchaser_tx.c
	@test "$$(grep -c '^#define TC_' $(BUILD)/tailchaser_tx.h)" = 5 && grep -q 'tc_sat16(float v)' $(BUILD)/tailchaser_tx.c && \
	  grep -q 'bm\[b0\]' $(BUILD)/tailchaser_tx.c && grep -q 'lvl_add(&l, pcm + off, tc_frame)' $(BUILD)/tailchaser_tx.c && \
	  ! grep -q 'e->\|an->' $(BUILD)/tailchaser_tx.c || \
	  { echo "tx-parity: $(TAILCHASER) is not where it was: see $(BUILD)/tailchaser_tx.h and .c"; exit 2; }
	$(CC) -std=c11 -D_GNU_SOURCE -O2 -g -I$(TAILCHASER)/src -c -o $(BUILD)/tailchaser_tx.o $(BUILD)/tailchaser_tx.c
	$(CC) $(CFLAGS) -I$(SRC) -DTAILCHASER_AUDIOPROC='"$(TAILCHASER)/src/audioproc.h"' -DTAILCHASER_TX='"$(BUILD)/tailchaser_tx.h"' \
	  -o $(BUILD)/tx_parity tx_parity.c rig.c ../vocoder/t_log.c $(BUILD)/tailchaser_audioproc.o $(BUILD)/tailchaser_tx.o \
	  $(addprefix $(SRC)/,$(addsuffix .c,$(PARTS) $(NEW) $(SOFT))) $(LIBS)
	T_TMPDIR=$(BUILD)/tmp $(TEST_WRAP) $(BUILD)/tx_parity

clean:
	rm -rf $(BUILD)
