# SPDX-License-Identifier: GPL-3.0-or-later
# Link the separate bench radio. The PTT gate and prompts are private.
# Neither the installed smartspotd nor its source is changed.
.PHONY: bench-radio
bench-radio: $(OBJ)
	cp -r src $(BENCH)/src
	cd $(BENCH)/src && git apply ../prompts.patch
	$(CC) $(CFLAGS) -I$(BENCH)/src $(addprefix $(BENCH)/src/,main.c audio.c engine.c levels.c radio.c radioctl.c) \
	    $(filter-out src/main.o src/audio.o src/engine.o src/levels.o src/radio.o src/radioctl.o,$(OBJ)) -o $(BENCH)/radio $(LDLIBS)
