# Built in the build container:  make -C native   (see docker/build)
CC      = i686-w64-mingw32-gcc
CFLAGS  = -O2 -Wall -Wextra -Wno-missing-field-initializers
LDFLAGS = -shared -static-libgcc -Wl,--enable-stdcall-fixup -s
OUT     = out

all: $(OUT)/wsock32.dll

$(OUT)/wsock32.dll: wsock32-shim/wsock32.c wsock32-shim/civ2patch.c wsock32-shim/config.c wsock32-shim/botserver.c wsock32-shim/dialogs.c wsock32-shim/screentext.c wsock32-shim/cityglobals.c wsock32-shim/viewfilter.c wsock32-shim/dlgparams.c wsock32-shim/score.c wsock32-shim/wsock32.def wsock32-shim/civ2bot.h
	@mkdir -p $(OUT)
	$(CC) $(CFLAGS) $(LDFLAGS) -o $@ $(filter-out %.h,$^) -lws2_32 -luser32 -lgdi32 -lwinmm

clean:
	rm -rf $(OUT)
