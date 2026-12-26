# SmartSPOT — smartspotd
#
# Build:   make            (release)
#          make debug      (ASan/UBSan, -Og -g)
#          make pkgcheck   (verify deps + print resolved libgpiod version)
#          make ah-test    (standalone hardware self-test)
#          make test       (offline tests in C; needs no radio, stick or libgpiod)
#          make test-radio (offline tests of the radio side: voice gate, levels, meters, output test)
#          make test-web   (offline tests of the dashboard's script; needs node)
#          make test-dstar (offline regression of the D-STAR framing; also run by make test)
#          make test-update (makes a software update of this tree and puts it on a unit in a directory; needs python3)
#          sudo make install
#          make update-blob VERSION=1.2.0   (the software update for a unit that is running: docs/UPDATE.md)
#
# Software vocoder (docs/VOCODER.md) — the default, no DV stick needed. `make`
# builds the daemon AND the mbelib-neo vocoder plugin, from pinned source trees
# that you supply (nothing of them is in this repository, nothing is fetched):
#          make MBELIB_NEO_DIR=/path/to/mbelib-neo PFFFT_DIR=/path/to/pffft-neo
# or put them at the default places below. Without them `make` stops and says
# what to get. Other builds:
#          make VOCODER_BACKEND=none   (daemon with the plugin loader, no plugin built)
#          make VOCODER_PLUGIN=0 VOCODER_BACKEND=none
#                                      (legacy: no loader at all; the digital modes
#                                       then need [vocoder] backend = hardware)
# Cross build: CC=aarch64-linux-gnu-gcc PKG_CONFIG=aarch64-linux-gnu-pkg-config
#
# Target platform: Raspberry Pi OS (aarch64). src/gpio.c targets libgpiod *v2*
# (current RPi OS / Trixie). Older Bookworm images have v1.6 — see README.md.
#
# openssl/libresolv are listed now because the SvxReflector client (Phase 1)
# needs them; the Phase-0 scaffold compiles and links without using them yet.

CC      ?= cc
CSTD    := -std=c11
WARN    := -Wall -Wextra -Wpedantic -Wshadow -Wstrict-prototypes -Wno-unused-parameter
OPT     ?= -O2
PKGS    := alsa opus libgpiod openssl
PKG_CONFIG ?= pkg-config

PKG_CFLAGS := $(shell $(PKG_CONFIG) --cflags $(PKGS) 2>/dev/null)
PKG_LIBS   := $(shell $(PKG_CONFIG) --libs   $(PKGS) 2>/dev/null)

CFLAGS  := $(CSTD) $(WARN) $(OPT) -D_GNU_SOURCE $(PKG_CFLAGS)
# Firmware version reported by the control API `hello.fw` (git describe; "dev" if
# there's no git checkout). The trailing "-dirty" flags an uncommitted/rsynced build.
VERSION := $(shell git describe --tags --always --dirty 2>/dev/null || echo dev)
CFLAGS  += -DAH_VERSION='"$(VERSION)"'
# -lgsm (libgsm1-dev): EchoLink GSM 06.10 codec. No pkg-config file, link directly.
LDLIBS  := $(PKG_LIBS) -lpthread -lm -lresolv -lgsm

SRCDIR  := src
SRC     := $(wildcard $(SRCDIR)/*.c) $(wildcard $(SRCDIR)/bm/*.c) $(wildcard $(SRCDIR)/allstar/*.c) $(wildcard $(SRCDIR)/dstar/*.c) $(wildcard $(SRCDIR)/echolink/*.c) $(wildcard $(SRCDIR)/ysf/*.c) $(wildcard $(SRCDIR)/vocoder/*.c)

PREFIX  ?= /usr/local
DESTDIR ?=

# Software vocoder (docs/VOCODER.md). The default: the plugin loader is compiled
# in, the mbelib-neo plugin is built next to the daemon, and a config with no
# [vocoder] section uses it — no DV stick. No vocoder code is in this repository:
# the plugin is built from the two pinned source trees named here, which the
# builder supplies and the plugin's Makefile checks file by file.
VOCODER_PLUGIN  ?= 1
VOCODER_BACKEND ?= mbelib-neo
MBELIB_NEO_DIR  ?= /usr/local/src/smartspot-vocoder/mbelib-neo
PFFFT_DIR       ?= /usr/local/src/smartspot-vocoder/pffft-neo
# Where the daemon looks for the plugin when the config names none. The loader
# only accepts a root-owned file in directories nobody else can write to.
VOCODER_PLUGIN_FILE := smartspot-vocoder-mbelib-neo.so
VOCODER_PLUGIN_PATH ?= $(PREFIX)/lib/smartspotd/$(VOCODER_PLUGIN_FILE)
VOCODER_OUT         ?= build/vocoder-plugin
ifeq ($(VOCODER_PLUGIN),1)
CFLAGS  += -DSMARTSPOT_VOCODER_PLUGIN=1
LDLIBS  += -ldl
endif
CFLAGS  += -DSMARTSPOT_VOCODER_DEFAULT_PLUGIN='"$(VOCODER_PLUGIN_PATH)"'
ifeq ($(VOCODER_BACKEND),mbelib-neo)
ifneq ($(VOCODER_PLUGIN),1)
$(error VOCODER_BACKEND=mbelib-neo needs the plugin loader: drop VOCODER_PLUGIN=0, or add VOCODER_BACKEND=none for the legacy stick-only build)
endif
VOCODER_SO := $(VOCODER_OUT)/$(VOCODER_PLUGIN_FILE)
else ifeq ($(VOCODER_BACKEND),none)
VOCODER_SO :=
else
$(error VOCODER_BACKEND must be 'mbelib-neo' (default) or 'none', not '$(VOCODER_BACKEND)')
endif
OBJ     := $(SRC:.c=.o)
DEP     := $(OBJ:.o=.d)
BIN     := smartspotd

# Standalone hardware self-test (reuses a few daemon modules).
TEST_BIN := ah-test
TEST_SRC := tools/ah-test.c src/sa818.c src/gpio.c src/mixer.c src/log.c

.PHONY: all debug clean install uninstall pkgcheck test-app test test-clean vocoder-plugin vocoder-check test-ysf test-dstar test-radio test-web update-blob test-update

all: pkgcheck vocoder-check $(BIN) $(if $(VOCODER_SO),vocoder-plugin)

# Stop before compiling anything when the default software vocoder cannot be
# built, and say what is missing.
vocoder-check:
ifneq ($(VOCODER_SO),)
	@$(MAKE) --no-print-directory -C contrib/vocoder-plugins/mbelib-neo check-dir \
	  MBELIB_NEO_DIR="$(MBELIB_NEO_DIR)" PFFFT_DIR="$(PFFFT_DIR)"
else
	@echo "vocoder: VOCODER_BACKEND=none — no vocoder plugin is built; the digital modes need a"
	@echo "         plugin at $(VOCODER_PLUGIN_PATH) or [vocoder] backend = hardware"
endif

# What this invocation would build (read by the tests).
.PHONY: print-vocoder-config
print-vocoder-config:
	@echo "VOCODER_PLUGIN=$(VOCODER_PLUGIN)"
	@echo "VOCODER_BACKEND=$(VOCODER_BACKEND)"
	@echo "PLUGIN_BUILT=$(VOCODER_SO)"
	@echo "PLUGIN_INSTALLED=$(if $(VOCODER_SO),$(VOCODER_PLUGIN_PATH))"
	@echo 'CFLAGS=$(filter -DSMARTSPOT_VOCODER%,$(CFLAGS))'

vocoder-plugin: vocoder-check
	@$(MAKE) --no-print-directory -C contrib/vocoder-plugins/mbelib-neo \
	  MBELIB_NEO_DIR="$(MBELIB_NEO_DIR)" PFFFT_DIR="$(PFFFT_DIR)" \
	  OUT="$(abspath $(VOCODER_OUT))" CC="$(CC)"

debug: OPT := -Og -g -fsanitize=address,undefined
debug: clean $(BIN)

$(BIN): $(OBJ)
	$(CC) $(CFLAGS) $(OBJ) -o $@ $(LDLIBS)

$(SRCDIR)/%.o: $(SRCDIR)/%.c
	$(CC) $(CFLAGS) -MMD -MP -c $< -o $@

-include $(DEP)

# Hardware self-test: build with `make ah-test`, run with `sudo ./ah-test`.
test-app: $(TEST_BIN)
$(TEST_BIN): $(TEST_SRC)
	$(CC) $(CFLAGS) -Isrc $(TEST_SRC) -o $@ $(LDLIBS)

# Offline regression test for the YSF frame coding (no hardware, no network,
# no external libraries): pins every transmitted bit and the decoders' behaviour.
YSF_TEST_BIN := tests/ysf/ysf_golden_test
test-ysf:
	$(CC) -std=c11 -Wall -Wextra -O2 -g -fsanitize=address,undefined -Isrc \
	  tests/ysf/ysf_golden_test.c src/ysf/ysf_frame.c -o $(YSF_TEST_BIN)
	./$(YSF_TEST_BIN)

# Offline regression test for the D-STAR framing (no hardware, no network, no
# external libraries): pins every byte src/dstar/dstar_frame.c produces.
DSTAR_TEST_BIN := build/tests/dstar_frame_test
test-dstar:
	@mkdir -p $(dir $(DSTAR_TEST_BIN))
	$(CC) -std=c11 -Wall -Wextra -O2 -g -fsanitize=address,undefined -Isrc \
	  tests/dstar/dstar_frame_test.c src/dstar/dstar_frame.c -o $(DSTAR_TEST_BIN)
	./$(DSTAR_TEST_BIN)

# Fail loudly if a dependency is missing, and surface the libgpiod version so a
# v1/v2 mismatch is caught at build time rather than at runtime.
pkgcheck:
	@$(PKG_CONFIG) --exists $(PKGS) || { \
	  echo "ERROR: missing dev packages. Install: libasound2-dev libopus-dev libgpiod-dev libssl-dev"; \
	  exit 1; }
	@echo '#include <gsm/gsm.h>' | $(CC) -E -xc - >/dev/null 2>&1 || { \
	  echo "ERROR: libgsm headers missing (EchoLink). Install: libgsm1-dev"; \
	  exit 1; }
	@echo "libgpiod: $$($(PKG_CONFIG) --modversion libgpiod)  (expect 2.x; v1.6 needs the v1 gpio.c)"
	@echo "opus:     $$($(PKG_CONFIG) --modversion opus)"
	@echo "alsa:     $$($(PKG_CONFIG) --modversion alsa)"
	@echo "openssl:  $$($(PKG_CONFIG) --modversion openssl)"

# Offline tests: the D-STAR framing (test-dstar), how saved links are taken
# over (tests/apply/Makefile), how the channel is closed before the unit goes
# down (tests/power/Makefile), and the vocoders (tests/vocoder/Makefile): fake
# AMBE stick on a pty, fake plugins, loopback fake reflectors. They touch no
# serial device, radio or network.
# With the pinned mbelib-neo sources present, the real codec is tested through
# every digital mode as well; without them that suite says it was skipped.
test:
	$(MAKE) test-dstar
	$(MAKE) -C tests/apply test
	$(MAKE) -C tests/power test
	$(MAKE) -C tests/vocoder test \
	  $(if $(wildcard $(MBELIB_NEO_DIR)/include/mbelib-neo/mbelib.h),MBELIB_NEO_DIR="$(MBELIB_NEO_DIR)" PFFFT_DIR="$(PFFFT_DIR)")

# The receive and transmit path on a stand-in sound card, module and links (tests/radio).
test-radio:
	$(MAKE) -C tests/radio test

# The dashboard's script with a stand-in browser: what the S-meter and the audio meter show, when sound is played, what the
# owner's buttons select, and the Radio tab's output test and internal parrot (tests/web). And the one script of the setup pages:
# a picked Wi-Fi network goes into the name field. And /app/ (web/app): its dial, its PTT button, its sound, and all of it together.
test-web:
	node tests/web/smeter_test.js
	node tests/web/status_test.js
	node tests/web/audio_test.js
	node tests/web/buttons_test.js
	node tests/web/pick_test.js
	node tests/web/tone_test.js
	node tests/web/parrot_test.js
	node tests/web/ctcss_test.js
	node tests/web/lookup_test.js
	node tests/web/defaults_test.js
	node tests/web/hdmi_test.js
	node tests/web/wsurl_test.js
	node tests/web/update_test.js
	node tests/web/dial_test.js
	node tests/web/ptt_test.js
	node tests/web/sound_test.js
	node tests/web/app_test.js

# The software update from one end to the other: made by the target below out of this tree, with a stand-in for the program, then looked through,
# refused when anything is wrong with it, and put on a unit that is a directory (tests/update). Nothing of this machine is changed.
test-update:
	python3 -I -B tests/update/update_test.py

test-clean:
	$(MAKE) -C tests/apply clean
	$(MAKE) -C tests/power clean
	$(MAKE) -C tests/vocoder clean
	$(MAKE) -C tests/radio clean

clean:
	$(RM) $(OBJ) $(DEP) $(BIN) $(TEST_BIN) $(YSF_TEST_BIN) $(DSTAR_TEST_BIN)

install: $(BIN)
	install -Dm755 $(BIN) $(DESTDIR)$(PREFIX)/sbin/smartspotd
ifneq ($(VOCODER_SO),)
	@test -f $(VOCODER_SO) || { echo "ERROR: $(VOCODER_SO) is not built — run 'make' first"; exit 1; }
	install -d -m755 $(DESTDIR)$(dir $(VOCODER_PLUGIN_PATH))
	install -m644 $(VOCODER_SO) $(DESTDIR)$(VOCODER_PLUGIN_PATH)
endif
	install -Dm644 systemd/smartspotd.service $(DESTDIR)/etc/systemd/system/smartspotd.service
	install -Dm644 config/smartspotd.conf.example $(DESTDIR)/etc/smartspotd/smartspotd.conf.example
	install -d $(DESTDIR)$(PREFIX)/share/smartspotd/web/app
	install -m644 web/*.html web/*.js web/*.css $(DESTDIR)$(PREFIX)/share/smartspotd/web/
	install -m644 web/app/* $(DESTDIR)$(PREFIX)/share/smartspotd/web/app/
	@echo "Installed. Create the service user, copy the example config, then enable:"
	@echo "  sudo useradd --system --no-create-home --shell /usr/sbin/nologin smartspot"
	@echo "  sudo usermod -aG audio,gpio,dialout smartspot"
	@echo "  sudo cp /etc/smartspotd/smartspotd.conf.example /etc/smartspotd/smartspotd.conf"
	@echo "  sudo systemctl daemon-reload && sudo systemctl enable --now smartspotd"

# The software update for a unit that is running (docs/UPDATE.md): what `make install` puts on a unit, as one archive, and beside it the list of its
# sha256 sums with the version. For the machine this build is for, which for the images is arm64 with the libraries of their Debian. Nothing is uploaded.
UPDATE_OUT ?= build/update
update-blob: all
	@set -e; root=$$(mktemp -d); trap 'rm -rf "$$root"' EXIT; \
	  $(MAKE) --no-print-directory install DESTDIR="$$root" >/dev/null; \
	  python3 -I -B tools/update_blob.py --version "$(VERSION)" --root "$$root" --out "$(UPDATE_OUT)"

uninstall:
	$(RM) $(DESTDIR)$(PREFIX)/sbin/smartspotd
	$(RM) $(DESTDIR)$(VOCODER_PLUGIN_PATH)
	$(RM) $(DESTDIR)/etc/systemd/system/smartspotd.service
