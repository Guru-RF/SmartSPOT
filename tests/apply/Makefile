# Offline test of how the daemon takes over saved links (src/apply.c). From the
# repository root: `make test` (all C tests), or `make -C tests/apply test`.
# Needs a C compiler and nothing else: no radio, sound card, network or systemd.
#
#   make -C tests/apply test SAN=1     the same under ASan + UBSan
#   make -C tests/apply test BUILD=/some/dir
#
# The other half, the whole hotspot under a real systemd with a pretended radio,
# is test_rig.py (see `run`); it needs root in a container of its own.

ROOT   := ../..
SRC    := $(ROOT)/src
BUILD  ?= $(ROOT)/build/tests-apply
CC     ?= cc
WARN   := -Wall -Wextra -Wpedantic -Wshadow -Wstrict-prototypes -Wno-unused-parameter
CFLAGS := -std=c11 -D_GNU_SOURCE $(WARN) -O1 -g
ifeq ($(SAN),1)
CFLAGS += -fsanitize=address,undefined -fno-sanitize-recover=undefined -fno-omit-frame-pointer
endif

.PHONY: test clean
test: $(BUILD)/test_apply
	@T_TMPDIR=$(abspath $(BUILD)) T_CONTROL_C=$(abspath $(SRC)/control.c) $(BUILD)/test_apply

$(BUILD)/test_apply: test_apply.c ../vocoder/t_log.c ../vocoder/t.h $(SRC)/apply.c $(SRC)/apply.h $(SRC)/config.c $(SRC)/config.h $(SRC)/sa818.c
	@mkdir -p $(BUILD)
	$(CC) $(CFLAGS) -o $@ $(filter %.c,$^) -lm

clean:
	$(RM) -r $(BUILD)
