# Builds smartspot-vocoder-mbelib-neo.so: the software vocoder plugin smartspotd
# loads by default (encode + decode, AMBE+2 3600x2450 and AMBE 3600x2400). Read
# README.md first, including what has to go with a binary of it.
#
#   make MBELIB_NEO_DIR=/path/to/mbelib-neo PFFFT_DIR=/path/to/pffft-neo
#   make ... OUT=/some/dir          # where the .so goes (default ./build)
#   make ... CC=aarch64-linux-gnu-gcc
#
# Normally run by the top-level Makefile. Nothing is downloaded and no file of
# mbelib-neo or pffft-neo is in this repository: you supply both source trees.
#
# Every file that is compiled or can be included is compared with the digests
# of the reviewed revisions:
#   arancormonk/mbelib-neo  v2.6.15  ee5c8c3434079a4d8c892751b6ac18758df09eb5
#   arancormonk/pffft-neo            fd97fd6368c3fbf392b27671140aee0c95d9f587
# A different revision is refused unless PIN_CHECK=0 — then the plugin reports
# itself as built from unverified source.
#
# mbelib-neo's TETRA speech codec (src/tetra/*, src/internal/tetra_*) is NOT
# built: upstream has no switch for it, so this Makefile lists the units it
# needs and leaves those files out. The digest lists do not name them, and the
# build fails if any of them is read by the compiler or any symbol of them is
# in the plugin (see the checks under $(TARGET)).

ROOT           ?= ../../..
MBELIB_NEO_DIR ?=
PFFFT_DIR      ?=
OUT            ?= build
OBJ            ?= $(OUT)/obj
CC             ?= cc
NM             ?= $(if $(filter %gcc,$(CC)),$(patsubst %gcc,%nm,$(CC)),nm)
PIN_CHECK      ?= 1
# extra flags for every object and for the link (the tests pass sanitizer flags)
EXTRA          ?=

NEO_VERSION := 2.6.15
NEO_PIN     := ee5c8c3434079a4d8c892751b6ac18758df09eb5
PFFFT_PIN   := fd97fd6368c3fbf392b27671140aee0c95d9f587
NEO_SUMS    := $(CURDIR)/mbelib-neo-ee5c8c34.sha256
PFFFT_SUMS  := $(CURDIR)/pffft-neo-fd97fd63.sha256

# Upstream's MBELIB_FIRST_PARTY_SOURCES (CMakeLists.txt at the pin) minus the
# four src/tetra/* units.
NEO_UNITS := ambe/ambe3600x2400 ambe/ambe3600x2400_enc ambe/dstar_frame \
  ambe/ambe3600x2450 ambe/ambe3600x2450_enc ambe/ambe_common ambe/ambe_encoder \
  ambe/ambe_enc_search ecc/ecc_soft ecc/ecc_soft_search ecc/ecc_soft_search_avx2 \
  ecc/ecc ecc/ecc_const imbe/imbe7100x4400 imbe/imbe7200x4400 imbe/imbe7200x4400_enc \
  core/mbelib core/mbe_cpu core/mbe_voiced core/mbe_voiced_avx2 core/mbe_pcm_convert \
  core/mbe_adaptive core/mbe_encoder core/mbe_speech_analysis core/mbe_subframe \
  core/mbe_tone_detect core/mbe_tone_fit core/mbe_tone_fit_avx2 core/mbe_unvoiced_fft
PFFFT_UNITS := pffft pffft_common

ifeq ($(PIN_CHECK),1)
ORIGIN := arancormonk/mbelib-neo v$(NEO_VERSION) $(NEO_PIN) + pffft-neo fd97fd63 (files match the reviewed revisions), TETRA not built
else
ORIGIN := mbelib-neo, UNVERIFIED source (built with PIN_CHECK=0), TETRA not built
endif

# Upstream's Release settings for GCC (C99 GNU dialect, -O3,
# -fexcess-precision=fast, SIMD through pffft-neo's own selection). No
# -march=native and no AVX2 dispatch: the same portable code on every host of
# an architecture.
NEO_DEFS   := -DNDEBUG -DMBE_STATIC=1 -DMBELIB_ENABLE_SIMD=1 -DPFFFT_ENABLE_NEON=1 \
              -DPFFFT_SCALVEC_ENABLED=1 -DPFFFT_STATIC_DEFINE
NEO_INC    := -I$(OBJ)/gen -I$(MBELIB_NEO_DIR)/include -I$(MBELIB_NEO_DIR) \
              -I$(MBELIB_NEO_DIR)/src/internal -I$(PFFFT_DIR)/include/pffft
NEO_CFLAGS := -std=gnu99 -O3 -fPIC -fvisibility=hidden -fexcess-precision=fast -w \
              $(NEO_DEFS) $(NEO_INC) $(EXTRA)
OWN_CFLAGS := -std=c11 -D_GNU_SOURCE -O2 -fPIC -fvisibility=hidden -Wall -Wextra $(EXTRA)

NEO_OBJS := $(foreach u,$(NEO_UNITS),$(OBJ)/neo_$(subst /,_,$(u)).o) \
            $(foreach u,$(PFFFT_UNITS),$(OBJ)/pffft_$(u).o)
TARGET   := $(OUT)/smartspot-vocoder-mbelib-neo.so

.PHONY: all check-dir verify clean
all: $(TARGET)

check-dir:
	@test -n "$(MBELIB_NEO_DIR)" -a -f "$(MBELIB_NEO_DIR)/include/mbelib-neo/mbelib.h" \
	      -a -f "$(MBELIB_NEO_DIR)/src/ambe/ambe3600x2450_enc.c" || { \
	  echo "mbelib-neo plugin: ERROR — the mbelib-neo source tree was not found."; \
	  echo "  MBELIB_NEO_DIR = '$(MBELIB_NEO_DIR)'"; \
	  echo "  The software vocoder (the default) is built from a checkout that you supply:"; \
	  echo "    git clone https://github.com/arancormonk/mbelib-neo <dir>"; \
	  echo "    git -C <dir> checkout --detach $(NEO_PIN)      # tag v$(NEO_VERSION)"; \
	  echo "  then: make MBELIB_NEO_DIR=<dir> PFFFT_DIR=<pffft-neo dir>"; \
	  echo "  See contrib/vocoder-plugins/mbelib-neo/README.md. To build the daemon"; \
	  echo "  without any vocoder plugin instead: make VOCODER_BACKEND=none"; \
	  exit 2; }
	@test -n "$(PFFFT_DIR)" -a -f "$(PFFFT_DIR)/src/pffft.c" \
	      -a -f "$(PFFFT_DIR)/include/pffft/pffft.h" || { \
	  echo "mbelib-neo plugin: ERROR — the pffft-neo source tree (mbelib-neo's FFT) was not found."; \
	  echo "  PFFFT_DIR = '$(PFFFT_DIR)'"; \
	  echo "  Get the archive mbelib-neo pins, check it, unpack it:"; \
	  echo "    https://codeload.github.com/arancormonk/pffft-neo/tar.gz/$(PFFFT_PIN)"; \
	  echo "    sha256 1bc556eba591b0d69c177e502c94eed0a9604c21fe5702d21e6c93726a6e4221"; \
	  echo "  then: make MBELIB_NEO_DIR=<mbelib-neo dir> PFFFT_DIR=<unpacked dir>"; \
	  echo "  See contrib/vocoder-plugins/mbelib-neo/README.md."; \
	  exit 2; }

verify: check-dir
ifeq ($(PIN_CHECK),1)
	@( cd "$(MBELIB_NEO_DIR)" && sha256sum --check --quiet --strict "$(NEO_SUMS)" ) || { \
	  echo "mbelib-neo plugin: ERROR — the files in $(MBELIB_NEO_DIR) are not those of"; \
	  echo "  mbelib-neo v$(NEO_VERSION) ($(NEO_PIN)), the revision this adapter was reviewed with."; \
	  echo "  Check out that commit; to build from other source anyway: PIN_CHECK=0"; exit 2; }
	@( cd "$(PFFFT_DIR)" && sha256sum --check --quiet --strict "$(PFFFT_SUMS)" ) || { \
	  echo "mbelib-neo plugin: ERROR — the files in $(PFFFT_DIR) are not those of"; \
	  echo "  pffft-neo $(PFFFT_PIN), the revision mbelib-neo v$(NEO_VERSION) pins."; exit 2; }
	@echo "mbelib-neo plugin: source matches mbelib-neo v$(NEO_VERSION) $(NEO_PIN) and pffft-neo $(PFFFT_PIN)"
else
	@echo "mbelib-neo plugin: PIN_CHECK=0 — source NOT compared with the reviewed revisions"
endif

$(OBJ)/.dir:
	@mkdir -p $(OBJ)/gen/mbelib-neo && touch $@

# mbelib-neo's CMake writes this header from version.h.in; it only names the
# version, which here is the pin.
$(OBJ)/gen/mbelib-neo/version.h: | $(OBJ)/.dir
	@printf '%s\n' '/* written by contrib/vocoder-plugins/mbelib-neo/Makefile */' \
	  '#ifndef MBELIB_NEO_PUBLIC_VERSION_H' '#define MBELIB_NEO_PUBLIC_VERSION_H' \
	  '#define MBELIB_VERSION "$(NEO_VERSION)"' '#endif' > $@

# The library is compiled as it is, warnings off: it is not ours to tidy.
define NEO_RULE
$(OBJ)/neo_$(subst /,_,$(1)).o: $(MBELIB_NEO_DIR)/src/$(1).c $(OBJ)/gen/mbelib-neo/version.h | verify $(OBJ)/.dir
	$$(CC) $$(NEO_CFLAGS) -MMD -MP -c -o $$@ $$<
endef
$(foreach u,$(NEO_UNITS),$(eval $(call NEO_RULE,$(u))))

$(OBJ)/pffft_%.o: $(PFFFT_DIR)/src/%.c | verify $(OBJ)/.dir
	$(CC) $(NEO_CFLAGS) -MMD -MP -c -o $@ $<

$(OBJ)/ambe_fec.o: $(ROOT)/src/vocoder/ambe_fec.c $(ROOT)/src/vocoder/ambe_fec.h | $(OBJ)/.dir
	$(CC) $(OWN_CFLAGS) -I$(ROOT)/src/vocoder -c -o $@ $<

$(OBJ)/mbelib_neo_plugin.o: mbelib_neo_plugin.c $(ROOT)/src/vocoder/vocoder_plugin.h \
		$(ROOT)/src/vocoder/ambe_fec.h $(OBJ)/gen/mbelib-neo/version.h | verify $(OBJ)/.dir
	$(CC) $(OWN_CFLAGS) -DMBE_STATIC=1 -DNEOPLUG_VERSION='"$(NEO_VERSION)"' \
	  -DNEOPLUG_ORIGIN='"$(ORIGIN)"' -I$(ROOT)/src -I$(OBJ)/gen -I$(MBELIB_NEO_DIR)/include \
	  -MMD -MP -c -o $@ $<

# Link with nothing left undefined, export the one plugin symbol, then prove
# what is and is not in the result. A failed check removes the plugin.
$(TARGET): $(OBJ)/mbelib_neo_plugin.o $(OBJ)/ambe_fec.o $(NEO_OBJS) plugin.map
	$(CC) -shared $(EXTRA) -Wl,--no-undefined -Wl,--version-script=plugin.map \
	  -o $@ $(filter %.o,$^) -lm
	@if grep -l -i 'tetra' $(OBJ)/*.d >/dev/null 2>&1; then \
	   echo "mbelib-neo plugin: FAIL — a TETRA file was read by the compiler:"; \
	   grep -l -i 'tetra' $(OBJ)/*.d; $(RM) $@; exit 1; fi
	@if $(NM) $@ | grep -i -E 'tetra|acelp' >/dev/null; then \
	   echo "mbelib-neo plugin: FAIL — TETRA symbols in $@"; $(RM) $@; exit 1; fi
	@test "$$($(NM) -D --defined-only $@ | awk '{print $$NF}' | LC_ALL=C sort | tr '\n' ' ')" = "smartspot_vocoder_plugin_v1 " || { \
	   echo "mbelib-neo plugin: FAIL — $@ exports more than smartspot_vocoder_plugin_v1"; $(RM) $@; exit 1; }
	@echo "built $@ — encode + decode, AMBE+2 3600x2450 and AMBE 3600x2400; no TETRA file read, no TETRA symbol, one export"

clean:
	$(RM) -r $(OBJ) $(TARGET)
