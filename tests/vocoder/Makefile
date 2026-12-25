# Offline tests for the vocoder seam (src/vocoder) and the digital-voice
# backends that sit on it. Run from the repo root with `make test`.
#
# Nothing here touches a serial device, a radio or the network: the AMBE stick
# is a thread on a pseudo-terminal (fake_stick.c), plugins are fixtures built
# from toy_codec.c (a pitch-only test codec, not a vocoder), and the reflectors
# are sockets on 127.0.0.1. libgpiod and ALSA are not needed.
#
#   make test                         all suites
#   make test SAN=1                   the same under ASan + UBSan
#   make test TSAN=1                  the same under ThreadSanitizer
#   make test MBELIB_NEO_DIR=/path PFFFT_DIR=/path
#                                     also build the default software vocoder
#                                     (mbelib-neo plugin) from the pinned source
#                                     trees you provide and run the real codec
#                                     through every digital mode (test_mbeneo)
#   make test MBELIB_DIR=/path        also test the optional decode-only mbelib
#                                     adapter against an mbelib checkout you provide
#   make test BUILD=/some/dir         build somewhere else (default: build/)

ROOT   := ../..
SRC    := $(ROOT)/src
comma  := ,
BUILD  ?= $(ROOT)/build/tests-vocoder
CC     ?= cc
PKGS   := opus openssl
PKG_CONFIG ?= pkg-config

WARN   := -Wall -Wextra -Wpedantic -Wshadow -Wstrict-prototypes -Wno-unused-parameter
CFLAGS := -std=c11 -D_GNU_SOURCE $(WARN) -O1 -g -DAH_VERSION='"test"' \
          $(shell $(PKG_CONFIG) --cflags $(PKGS) 2>/dev/null)
ifeq ($(SAN),1)
CFLAGS += -fsanitize=address,undefined -fno-sanitize-recover=undefined -fno-omit-frame-pointer
endif
ifeq ($(TSAN),1)
CFLAGS += -fsanitize=thread -fno-omit-frame-pointer
endif
LIBS   := -lpthread -lm
DVLIBS := $(shell $(PKG_CONFIG) --libs $(PKGS) 2>/dev/null) -lresolv

HARNESS := t_log.c
TOY     := toy_codec.c toy_plugin.c
SEAM    := $(SRC)/vocoder/vocoder.c $(SRC)/vocoder/vocoder_soft.c \
           $(SRC)/vocoder/vocoder_kat.c $(SRC)/vocoder/ambe_fec.c \
           $(SRC)/bm/ambe.c $(SRC)/bm/ambe_shared.c $(SRC)/util.c
WORKERS := $(SRC)/bm/brandmeister.c $(SRC)/bm/homebrew.c $(SRC)/bm/dmr.c \
           $(SRC)/bm/dmrtx.c $(SRC)/bm/talker.c $(SRC)/bm/resample.c \
           $(SRC)/dstar/dstar.c $(SRC)/dstar/dcs.c $(SRC)/dstar/dstar_frame.c \
           $(SRC)/ysf/ysf.c $(SRC)/ysf/ysf_proto.c $(SRC)/ysf/ysf_frame.c \
           $(SRC)/opus_codec.c
HDRS    := $(wildcard *.h) $(wildcard $(SRC)/vocoder/*.h) $(wildcard $(SRC)/bm/*.h) $(SRC)/config.h

# Plugin fixtures for the loader tests: one shared object per behaviour.
PLUGIN_VARIANTS := FULL DECODE_ONLY SERIAL BAD_ABI BAD_SIZE ENC_BADFEC ENC_SILENT \
                   DEC_LOUD DEC_DEAF DEC_SHORT DEC_FLAT MISLABEL HWNAME NO_LICENSE \
                   CAPS_NOFN CAPS_UNKNOWN NO_CAPS NULL
PLUGINS := $(foreach v,$(PLUGIN_VARIANTS),$(BUILD)/plugins/toy_$(v).so) $(BUILD)/plugins/nosym.so

TESTS := test_ambe_fec test_config test_seam test_hardware test_plugin_load \
         test_noloader test_default test_workers test_ta
BINS  := $(addprefix $(BUILD)/,$(TESTS))

# test_default.c: where "the plugin installed with the daemon" lives in this
# build — a file the test puts there and takes away again.
DEFPLUG := $(abspath $(BUILD))/defplug/smartspot-vocoder-default.so

.PHONY: all test clean check-default-build mbelib mbeneo
all: $(BINS) $(PLUGINS)

$(BUILD)/.dir:
	@mkdir -p $(BUILD)/plugins $(BUILD)/tmp $(BUILD)/defplug
	@touch $@

$(BUILD)/test_default: test_default.c $(HARNESS) $(TOY) fake_stick.c $(SEAM) $(SRC)/config.c $(SRC)/sa818.c \
		$(HDRS) $(PLUGINS) | $(BUILD)/.dir
	$(CC) $(CFLAGS) -DSMARTSPOT_VOCODER_PLUGIN=1 -DSMARTSPOT_VOCODER_DEFAULT_PLUGIN='"$(DEFPLUG)"' \
		-o $@ $(filter %.c,$^) $(LIBS) -ldl

# test_default.c built against the tree as it was BEFORE the software default
# (the stick was the default then), to show its checks fail there ("red").
# Not part of `make test`. Give it an unpacked copy of that src/ directory:
#   make -C tests/vocoder default-red PRECHANGE_SRC=/some/scratch/dir/src
.PHONY: default-red
default-red: $(PLUGINS) | $(BUILD)/.dir
	@test -n "$(PRECHANGE_SRC)" -a -f "$(PRECHANGE_SRC)/vocoder/vocoder.c" || { \
	  echo "default-red: set PRECHANGE_SRC to an unpacked src/ directory from before the change"; exit 2; }
	sed -e 's|"../../src/|"$(abspath $(PRECHANGE_SRC))/|' test_default.c > $(BUILD)/test_default_prechange.c
	$(CC) $(CFLAGS) -DT_PRECHANGE -DSMARTSPOT_VOCODER_PLUGIN=1 -DSMARTSPOT_VOCODER_DEFAULT_PLUGIN='"$(DEFPLUG)"' \
	  -I. -o $(BUILD)/test_default_prechange $(BUILD)/test_default_prechange.c t_log.c toy_codec.c toy_plugin.c fake_stick.c \
	  $(addprefix $(PRECHANGE_SRC)/, vocoder/vocoder.c vocoder/vocoder_soft.c vocoder/vocoder_kat.c vocoder/ambe_fec.c \
	    bm/ambe.c bm/ambe_shared.c util.c config.c sa818.c) $(LIBS) -ldl
	@if T_TMPDIR=$(abspath $(BUILD))/tmp T_PLUGIN_DIR=$(abspath $(BUILD))/plugins $(BUILD)/test_default_prechange; then \
	   echo "default-red: UNEXPECTED — the tree before the change passes every check"; exit 1; \
	 else echo "default-red: the tree before the change fails the checks above, as expected"; fi

$(BUILD)/test_ambe_fec: test_ambe_fec.c $(HARNESS) $(SRC)/vocoder/ambe_fec.c \
		$(SRC)/vocoder/vocoder_kat.c $(SRC)/ysf/ysf_frame.c $(SRC)/dstar/dstar_frame.c $(HDRS) | $(BUILD)/.dir
	$(CC) $(CFLAGS) -o $@ $(filter %.c,$^) $(LIBS)

$(BUILD)/test_config: test_config.c $(HARNESS) $(SRC)/config.c $(SRC)/sa818.c $(HDRS) | $(BUILD)/.dir
	$(CC) $(CFLAGS) -o $@ $(filter %.c,$^) $(LIBS)

# Received DMR embedded signalling: embedded LC and Talker Alias (bm/dmr.c);
# dmrtx.c only for the cross-check against what this daemon itself sends.
$(BUILD)/test_ta: test_ta.c $(HARNESS) $(SRC)/bm/dmr.c $(SRC)/bm/dmrtx.c $(HDRS) | $(BUILD)/.dir
	$(CC) $(CFLAGS) -o $@ $(filter %.c,$^) $(LIBS)

$(BUILD)/test_seam: test_seam.c $(HARNESS) $(TOY) fake_stick.c $(SEAM) $(HDRS) | $(BUILD)/.dir
	$(CC) $(CFLAGS) -DSMARTSPOT_VOCODER_PLUGIN=1 -o $@ $(filter %.c,$^) $(LIBS) -ldl

$(BUILD)/test_hardware: test_hardware.c $(HARNESS) $(TOY) fake_stick.c $(SEAM) $(HDRS) | $(BUILD)/.dir
	$(CC) $(CFLAGS) -DSMARTSPOT_VOCODER_PLUGIN=1 -o $@ $(filter %.c,$^) $(LIBS) -ldl

$(BUILD)/test_plugin_load: test_plugin_load.c $(HARNESS) $(TOY) fake_stick.c $(SEAM) $(HDRS) | $(BUILD)/.dir
	$(CC) $(CFLAGS) -DSMARTSPOT_VOCODER_PLUGIN=1 -o $@ $(filter %.c,$^) $(LIBS) -ldl

# The same seam built the legacy way (make VOCODER_PLUGIN=0 VOCODER_BACKEND=none):
# no plugin loader in the binary at all.
$(BUILD)/test_noloader: test_noloader.c $(HARNESS) $(TOY) fake_stick.c $(SEAM) $(HDRS) | $(BUILD)/.dir
	$(CC) $(CFLAGS) -o $@ $(filter %.c,$^) $(LIBS)

$(BUILD)/test_workers: test_workers.c netrig.c $(HARNESS) $(TOY) fake_stick.c $(SEAM) $(WORKERS) \
		$(SRC)/config.c $(SRC)/sa818.c $(HDRS) | $(BUILD)/.dir
	$(CC) $(CFLAGS) -I$(SRC) -o $@ $(filter %.c,$^) $(LIBS) $(DVLIBS)

# The regression checks of test_workers.c, built against ANOTHER source tree —
# the baseline this change set started from — to show them fail there ("red").
# Not part of `make test`. Give it an unpacked copy of the old src/ directory:
#   git archive <baseline-commit> src | tar -x -C /some/scratch/dir
#   make -C tests/vocoder baseline-red BASELINE_SRC=/some/scratch/dir/src
BASE_SRCS = $(addprefix $(BASELINE_SRC)/, bm/brandmeister.c bm/homebrew.c bm/dmr.c bm/dmrtx.c \
            bm/talker.c bm/resample.c bm/ambe.c bm/ambe_shared.c dstar/dstar.c dstar/dcs.c \
            dstar/dstar_frame.c ysf/ysf.c ysf/ysf_proto.c ysf/ysf_frame.c opus_codec.c util.c \
            config.c sa818.c)
.PHONY: baseline-red
baseline-red: | $(BUILD)/.dir
	@test -n "$(BASELINE_SRC)" -a -f "$(BASELINE_SRC)/bm/brandmeister.c" || { \
	  echo "baseline-red: set BASELINE_SRC to an unpacked baseline src/ directory"; exit 2; }
	$(CC) $(CFLAGS) -DT_BASELINE -I$(BASELINE_SRC) -I$(SRC) -o $(BUILD)/test_workers_baseline \
	  test_workers.c netrig.c t_log.c toy_codec.c fake_stick.c $(SRC)/vocoder/ambe_fec.c $(BASE_SRCS) \
	  $(LIBS) $(DVLIBS)
	@if $(BUILD)/test_workers_baseline; then \
	   echo "baseline-red: UNEXPECTED — the baseline passes every regression check"; exit 1; \
	 else echo "baseline-red: the baseline fails the regression checks above, as expected"; fi

$(BUILD)/plugins/toy_%.so: toy_so.c $(TOY) $(SRC)/vocoder/ambe_fec.c $(HDRS) | $(BUILD)/.dir
	$(CC) $(CFLAGS) -fPIC -shared -fvisibility=hidden -DTOY_VARIANT=TOYV_$* -o $@ $(filter %.c,$^) $(LIBS)

$(BUILD)/plugins/nosym.so: nosym_so.c | $(BUILD)/.dir
	$(CC) $(CFLAGS) -fPIC -shared -o $@ $<

# What the top-level Makefile builds by default: the plugin loader compiled in,
# the mbelib-neo plugin as the backend, and its install path as the daemon's
# default plugin. And the legacy switch still leaves the loader out entirely.
NM ?= $(if $(filter %gcc,$(CC)),$(patsubst %gcc,%nm,$(CC)),nm)
check-default-build: | $(BUILD)/.dir
	@$(MAKE) --no-print-directory -C $(ROOT) print-vocoder-config > $(BUILD)/vocoder-config.default.txt
	@$(MAKE) --no-print-directory -C $(ROOT) print-vocoder-config VOCODER_PLUGIN=0 VOCODER_BACKEND=none > $(BUILD)/vocoder-config.legacy.txt
	@if grep -q -- '-DSMARTSPOT_VOCODER_PLUGIN=1' $(BUILD)/vocoder-config.default.txt && \
	    grep -q '^VOCODER_BACKEND=mbelib-neo$$' $(BUILD)/vocoder-config.default.txt && \
	    grep -q -- '-DSMARTSPOT_VOCODER_DEFAULT_PLUGIN=.*/lib/smartspotd/smartspot-vocoder-mbelib-neo.so' $(BUILD)/vocoder-config.default.txt && \
	    grep -q '^PLUGIN_BUILT=.*smartspot-vocoder-mbelib-neo.so$$' $(BUILD)/vocoder-config.default.txt; then \
	   echo "check-default-build: ok — plain 'make' compiles the loader in, builds the mbelib-neo plugin and makes it the default"; \
	 else echo "check-default-build: FAIL — plain 'make' does not build the software vocoder by default:"; \
	   cat $(BUILD)/vocoder-config.default.txt; exit 1; fi
	@if grep -q -- '-DSMARTSPOT_VOCODER_PLUGIN=1' $(BUILD)/vocoder-config.legacy.txt || \
	    ! grep -q '^PLUGIN_BUILT=$$' $(BUILD)/vocoder-config.legacy.txt; then \
	   echo "check-default-build: FAIL — VOCODER_PLUGIN=0 VOCODER_BACKEND=none still builds a loader or a plugin"; exit 1; \
	 else echo "check-default-build: ok — VOCODER_PLUGIN=0 VOCODER_BACKEND=none builds neither loader nor plugin"; fi
	$(CC) $(CFLAGS) -DSMARTSPOT_VOCODER_PLUGIN=1 -c $(SRC)/vocoder/vocoder_soft.c -o $(BUILD)/vocoder_soft.plugin.o
	@if $(NM) -u $(BUILD)/vocoder_soft.plugin.o | grep -Eq ' dlopen'; then \
	   echo "check-default-build: ok — the default build contains the loader"; \
	 else echo "check-default-build: FAIL — the default flags did not compile the loader in"; exit 1; fi
	$(CC) $(CFLAGS) -c $(SRC)/vocoder/vocoder_soft.c -o $(BUILD)/vocoder_soft.legacy.o
	@if $(NM) -u $(BUILD)/vocoder_soft.legacy.o | grep -Eq ' (dlopen|dlsym|dlclose)'; then \
	   echo "check-default-build: FAIL — the legacy build references the dynamic loader"; exit 1; \
	 else echo "check-default-build: ok — the legacy build references no dlopen/dlsym/dlclose"; fi

# The default software vocoder, from the pinned source trees YOU provide
# (nothing of mbelib-neo is in this repository, and nothing is fetched):
#   make test MBELIB_NEO_DIR=/path/to/mbelib-neo PFFFT_DIR=/path/to/pffft-neo
# The plugin's own Makefile checks every file against the reviewed revisions.
MBENEO_OUT    := $(BUILD)/mbelib-neo
MBENEO_PLUGIN := $(MBENEO_OUT)/smartspot-vocoder-mbelib-neo.so
MBENEO_EXTRA  := $(if $(filter 1,$(SAN)),-fsanitize=address$(comma)undefined -fno-sanitize-recover=undefined -fno-omit-frame-pointer) \
                 $(if $(filter 1,$(TSAN)),-fsanitize=thread -fno-omit-frame-pointer)
mbeneo: $(BUILD)/test_mbeneo
.PHONY: mbeneo-plugin
mbeneo-plugin: | $(BUILD)/.dir
	$(MAKE) -C $(ROOT)/contrib/vocoder-plugins/mbelib-neo MBELIB_NEO_DIR=$(abspath $(MBELIB_NEO_DIR)) \
		PFFFT_DIR=$(abspath $(PFFFT_DIR)) OUT=$(abspath $(MBENEO_OUT)) CC="$(CC)" EXTRA="$(strip $(MBENEO_EXTRA))"
$(BUILD)/test_mbeneo: test_mbeneo.c netrig.c $(HARNESS) toy_codec.c $(SEAM) $(WORKERS) \
		$(SRC)/config.c $(SRC)/sa818.c $(HDRS) mbeneo-plugin | $(BUILD)/.dir
	$(CC) $(CFLAGS) -DSMARTSPOT_VOCODER_PLUGIN=1 -I$(SRC) \
		-o $@ $(filter %.c,$^) $(LIBS) $(DVLIBS) -ldl

# Optional: the out-of-tree mbelib adapter, against an mbelib checkout YOU
# provide (nothing of mbelib is in this repository, and nothing is fetched):
#   make test MBELIB_DIR=/path/to/mbelib
# The adapter's own Makefile checks the files against the reviewed revision.
MBELIB_OUT    := $(BUILD)/mbelib
MBELIB_PLUGIN := $(MBELIB_OUT)/smartspot-vocoder-mbelib.so
MBELIB_DSTAR  := $(if $(wildcard $(MBELIB_DIR)/ambe3600x2400.c),1,0)
# mbelib 1.3.0 reads one float past an array inside its own parameter struct
# (see docs/VOCODER.md); the sanitizer build keeps every check but that one.
MBELIB_EXTRA := $(if $(filter 1,$(SAN)),-fsanitize=address$(comma)undefined -fno-sanitize=bounds -fno-sanitize-recover=undefined -fno-omit-frame-pointer) \
                 $(if $(filter 1,$(TSAN)),-fsanitize=thread -fno-omit-frame-pointer)
mbelib: $(BUILD)/test_mbelib
.PHONY: mbelib-plugin
mbelib-plugin: | $(BUILD)/.dir
	$(MAKE) -C $(ROOT)/contrib/vocoder-plugins/mbelib MBELIB_DIR=$(abspath $(MBELIB_DIR)) \
		OUT=$(abspath $(MBELIB_OUT)) EXTRA="$(strip $(MBELIB_EXTRA))" $(if $(MBELIB_PIN_CHECK),PIN_CHECK=$(MBELIB_PIN_CHECK))
$(BUILD)/test_mbelib: test_mbelib.c netrig.c $(HARNESS) toy_codec.c $(SEAM) $(WORKERS) \
		$(SRC)/config.c $(SRC)/sa818.c $(HDRS) mbelib-plugin | $(BUILD)/.dir
	$(CC) $(CFLAGS) -DSMARTSPOT_VOCODER_PLUGIN=1 -DT_MBELIB_DSTAR=$(MBELIB_DSTAR) -I$(SRC) \
		-o $@ $(filter %.c,$^) $(LIBS) $(DVLIBS) -ldl

# TEST_WRAP runs each suite through a wrapper (an emulator for a cross build,
# e.g. TEST_WRAP="qemu-aarch64-static -L /usr/aarch64-linux-gnu").
TEST_WRAP ?=
test: all check-default-build $(if $(MBELIB_NEO_DIR),mbeneo) $(if $(MBELIB_DIR),mbelib)
	@fail=0; n=0; \
	 for t in $(TESTS) $(if $(MBELIB_NEO_DIR),test_mbeneo) $(if $(MBELIB_DIR),test_mbelib); do \
	   n=$$((n+1)); \
	   case $$t in test_mbeneo) lsan="suppressions=$(abspath lsan-mbeneo.supp):print_suppressions=1";; *) lsan="";; esac; \
	   LSAN_OPTIONS="$$lsan" \
	   T_TMPDIR=$(abspath $(BUILD))/tmp T_PLUGIN_DIR=$(abspath $(BUILD))/plugins \
	   T_MBELIB_PLUGIN=$(abspath $(MBELIB_PLUGIN)) T_MBENEO_PLUGIN=$(abspath $(MBENEO_PLUGIN)) \
	     $(TEST_WRAP) $(BUILD)/$$t || { fail=$$((fail+1)); echo "  ^^^ $$t FAILED"; }; \
	 done; \
	 $(if $(MBELIB_NEO_DIR),,echo "test_mbeneo: SKIPPED — no MBELIB_NEO_DIR given: the default software vocoder was NOT built or tested";) \
	 $(if $(MBELIB_DIR),,echo "test_mbelib: SKIPPED — no MBELIB_DIR given (optional external adapter not built)";) \
	 if [ $$fail -eq 0 ]; then echo "vocoder tests: $$n suites, all passed"; \
	 else echo "vocoder tests: $$fail of $$n suites FAILED"; exit 1; fi

clean:
	$(RM) -r $(BUILD)
