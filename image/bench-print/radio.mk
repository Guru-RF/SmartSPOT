# SPDX-License-Identifier: GPL-3.0-or-later
# Link a disposable radio executable. Only the two modules with the private
# prompts differ. Neither the installed smartspotd nor its source is changed.
.PHONY: bench-radio
bench-radio: $(OBJ)
	cp -r src $(BENCH)/src
	cd $(BENCH)/src && git apply ../prompts.patch
	$(CC) $(CFLAGS) -I$(BENCH)/src $(BENCH)/src/engine.c $(BENCH)/src/radioctl.c \
	    $(filter-out src/engine.o src/radioctl.o,$(OBJ)) -o $(BENCH)/radio $(LDLIBS)
