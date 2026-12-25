# Builds smartspot-vocoder-mbelib.so: a RECEIVE-ONLY software vocoder plugin
# for smartspotd, around a copy of mbelib that YOU supply. Read README.md first.
#
#   make MBELIB_DIR=/path/to/mbelib            # checks the files, then builds
#   make MBELIB_DIR=... OUT=/some/dir          # where the .so goes (default ./build)
#
# Nothing here is run by the top-level Makefile, nothing is downloaded, and no
# file of mbelib is in this repository.
#
# The files are compared with the checksums of the revision this adapter was
# written against and reviewed with (szechyjs/mbelib 9a04ed5c, release 1.3.0).
# A different revision is refused unless you say PIN_CHECK=0 — then the plugin
# reports itself as built from unverified source.

ROOT       ?= ../../..
MBELIB_DIR ?=
OUT        ?= build
OBJ        ?= $(OUT)/obj
CC         ?= cc
OPT        ?= -O2 -g
PIN_CHECK  ?= 1
# extra flags for every object and for the link (the test suite passes its
# sanitizer flags here)
EXTRA      ?=

PIN      := 9a04ed5c78176a9965f3d43f7aa1b1f5330e771f
MBE_SRC  := mbelib.c ambe3600x2450.c ecc.c
MBE_HDR  := mbelib.h mbelib_const.h ambe3600x2450_const.h ecc_const.h
DEFS     :=
SUMS     := mbelib-9a04ed5c.sha256

# D-STAR (AMBE 3600x2400) is decoded too when that file is there. Some
# vendored copies of mbelib leave it out; then the plugin is AMBE+2 only.
ifneq ($(wildcard $(MBELIB_DIR)/ambe3600x2400.c),)
MBE_SRC  += ambe3600x2400.c
MBE_HDR  += ambe3600x2400_const.h
DEFS     += -DMBEPLUG_DSTAR
SUMS     += mbelib-9a04ed5c-dstar.sha256
CODECS   := AMBE+2 3600x2450 and AMBE 3600x2400 (D-STAR)
else
CODECS   := AMBE+2 3600x2450 only
endif

ifeq ($(PIN_CHECK),1)
ORIGIN := szechyjs/mbelib $(PIN) (files match the reviewed revision), decode only
else
ORIGIN := mbelib, UNVERIFIED source (built with PIN_CHECK=0), decode only
endif

CFLAGS_ALL := -std=c11 -D_GNU_SOURCE -fPIC -fvisibility=hidden $(OPT) $(EXTRA)
# mbelib is compiled as it is, warnings off: it is not ours to tidy.
MBE_OBJS := $(addprefix $(OBJ)/mbe_,$(MBE_SRC:.c=.o))
TARGET   := $(OUT)/smartspot-vocoder-mbelib.so

.PHONY: all check-dir verify clean
all: $(TARGET)

check-dir:
	@test -n "$(MBELIB_DIR)" -a -f "$(MBELIB_DIR)/mbelib.h" -a -f "$(MBELIB_DIR)/ambe3600x2450.c" || { \
	  echo "mbelib plugin: set MBELIB_DIR to a directory holding mbelib's source files"; \
	  echo "  (mbelib.h, mbelib.c, ambe3600x2450.c, ecc.c and their *_const.h)"; exit 2; }

verify: check-dir
ifeq ($(PIN_CHECK),1)
	@cat $(SUMS) | ( cd "$(MBELIB_DIR)" && sha256sum --check --quiet --strict - ) || { \
	  echo "mbelib plugin: the files in $(MBELIB_DIR) are not those of mbelib $(PIN)."; \
	  echo "  Review what you have; to build from it anyway: make PIN_CHECK=0 ..."; exit 2; }
	@echo "mbelib plugin: source matches mbelib $(PIN) — $(CODECS)"
else
	@echo "mbelib plugin: PIN_CHECK=0 — source NOT compared with the reviewed revision — $(CODECS)"
endif

$(OBJ)/.dir:
	@mkdir -p $(OBJ) && touch $@

$(OBJ)/mbe_%.o: $(MBELIB_DIR)/%.c $(addprefix $(MBELIB_DIR)/,$(MBE_HDR)) | verify $(OBJ)/.dir
	$(CC) $(CFLAGS_ALL) -w -I$(MBELIB_DIR) -c -o $@ $<

$(OBJ)/ambe_fec.o: $(ROOT)/src/vocoder/ambe_fec.c $(ROOT)/src/vocoder/ambe_fec.h | $(OBJ)/.dir
	$(CC) $(CFLAGS_ALL) -Wall -Wextra -I$(ROOT)/src/vocoder -c -o $@ $<

$(OBJ)/mbelib_plugin.o: mbelib_plugin.c $(ROOT)/src/vocoder/vocoder_plugin.h \
		$(ROOT)/src/vocoder/ambe_fec.h $(MBELIB_DIR)/mbelib.h | verify $(OBJ)/.dir
	$(CC) $(CFLAGS_ALL) -Wall -Wextra $(DEFS) -DMBEPLUG_ORIGIN='"$(ORIGIN)"' \
	  -I$(ROOT)/src -I$(MBELIB_DIR) -c -o $@ $<

$(TARGET): $(OBJ)/mbelib_plugin.o $(OBJ)/ambe_fec.o $(MBE_OBJS)
	$(CC) -shared $(EXTRA) -o $@ $^ -lm -lpthread
	@echo "built $@ ($(CODECS), decode only)"

clean:
	rm -rf $(OBJ) $(TARGET)
