# Offline test of how the daemon closes the channel before the unit goes down
# (src/standby.c). From the repository root: `make test` (all C tests), or
# `make -C tests/power test`. Needs a C compiler and nothing else.
#
#   make -C tests/power test SAN=1     the same under ASan + UBSan
#   make -C tests/power test BUILD=/some/dir
#
# The other half, the whole hotspot and the setup pages under a real systemd, is
# test_down.py (see `run`). What would switch the unit off is a stand-in in both.

ROOT   := ../..
SRC    := $(ROOT)/src
BUILD  ?= $(ROOT)/build/tests-power
CC     ?= cc
WARN   := -Wall -Wextra -Wpedantic -Wshadow -Wstrict-prototypes -Wno-unused-parameter
CFLAGS := -std=c11 -D_GNU_SOURCE $(WARN) -O1 -g
ifeq ($(SAN),1)
CFLAGS += -fsanitize=address,undefined -fno-sanitize-recover=undefined -fno-omit-frame-pointer
endif

.PHONY: test clean
test: $(BUILD)/test_standby
	@T_TMPDIR=$(abspath $(BUILD)) $(BUILD)/test_standby

$(BUILD)/test_standby: test_standby.c ../vocoder/t_log.c ../vocoder/t.h $(SRC)/standby.c $(SRC)/standby.h
	@mkdir -p $(BUILD)
	$(CC) $(CFLAGS) -o $@ $(filter %.c,$^)

clean:
	$(RM) -r $(BUILD)
