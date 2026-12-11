/* Shared declarations for the DLL's parts. */
#ifndef CIV2BOT_H
#define CIV2BOT_H

#include <stddef.h>
#include <string.h>
#include <windows.h>

/* civ2patch.c */
int  civ2patch_apply(void);                 /* 1 = civ2.exe is 5.4.0f Patch 3 (patched as far as its variant allows) */
const char *civ2patch_status(void);         /* which patches are in effect, e.g. "editbox=ours cpufix=ours" */
int  civ2_write_code(unsigned long site, const unsigned char *code, size_t len);
void *civ2_hook_thunk(unsigned long thunk, const void *hook);   /* → original target, NULL on error */
int  civ2_shift_press(int armed);           /* the map's next press reads Shift down; 0 = shiftdrag not in effect */
int  civ2_shift_unread(void);               /* 1 while the armed press has not reached the Shift read */
int  civ2_shiftdrag_ours(void);             /* 1 where the map press's addresses are known (shiftdrag in effect) */
void civ2_net_activity(void);               /* called by the Winsock shim when data has arrived: wakes the wait loop */
unsigned civ2_net_delay_ms(void);           /* testing: milliseconds each send and receive is held back */
void civ2_net_peer(int opened);             /* a peer connection was made (+1) or closed (-1) */
int  civ2_net_peers(void);                  /* how many are open now */
unsigned long civ2_net_quiet_ms(void);      /* how long since anything came from the network; 0 = never any */
unsigned long civ2_net_unread(void);        /* wsock32.c: bytes arrived for the game and not read by it (FIONREAD) */

/* Reads made by the game's own thread. The server answers from a thread of its own, so a copy taken while the
 * game is in the middle of writing is a state that never existed. The game visits its wait loop constantly - even
 * with a dialog up, even during another player's turn - so a read handed to it there is taken between two of its
 * own steps instead. -1 means the game did not get to it in time and the caller should read for itself. */
#define MAX_IN_GAME_READ (1u << 16)         /* the same 64 KB a READ may ask for */
int  civ2_read_in_game(unsigned long addr, unsigned long len, unsigned char *out, unsigned timeout_ms);
int  civ2_call_in_game(int (*fn)(unsigned long, unsigned long, unsigned char *), unsigned long addr, unsigned long len,
                       unsigned char *out, unsigned timeout_ms);      /* -1: the game did not come in time */
void civ2_install_reader(int (*reader)(unsigned long, unsigned long, unsigned char *));
void civ2_set_net_delay_ms(unsigned ms);
void civ2_joined_network(void);             /* ... and when a peer is connected: this game is played over a network */
int  civ2_network_game(void);               /* 1 once a peer has been connected or a host listens; 1 for the process's life */
void civ2_hosting(void);                    /* the game listens for peers: the network host, which works out the AIs' moves */
unsigned long civ2_idle_ms(void);           /* ms in the wait loop without work; 0 = the game is working */
/* What a player would notice changed - a window made, shown, hidden, gone or retitled, a dialog up or down, the turn or
 * whose move it is - counted, so that a client can wait for it instead of asking again and again. Counted only while
 * the game goes through our wait loop (the CPU fix installed): -1 otherwise, and the client polls as before. */
long civ2_change_seq(void);
long civ2_wait_change(long seq, unsigned long ms);   /* returns once the count is not `seq`, or after ms: the count */
long civ2_post_mark(HWND hwnd);              /* a marker behind the messages posted to the window; -1 = none counted */
int civ2_wait_mark(long seq, unsigned long ms);     /* 1 once the game's thread has taken the marker, 0 after ms */

/* config.c - civ2bot.cfg next to civ2.exe (config/civ2bot.cfg), overridden per key by CIV2BOT_CFG_<KEY> */
const char *civ2cfg(const char *key);        /* the value, or NULL when neither the file nor the environment has it */
int  civ2cfg_on(const char *key, int dflt);  /* a switch: on/off, 1/0, yes/no, true/false */
long civ2cfg_long(const char *key, long dflt);
const char *civ2cfg_status(void);            /* "file" or "none" */

/* dialogs.c */
unsigned dialogs_seq(void);                  /* counts every dialog that opens or closes */

/* dialogs.c */
void dialogs_install(void);
int  dialogs_network_wait(void);             /* 1 = the game is waiting for the network; do not sleep */
void *dialogs_top_window(void);              /* TDialogWindow* for the topmost active dialog, or NULL */
int  dialogs_window_role(DWORD gfx);          /* 2 = the topmost dialog draws through gfx, 1 = one below, 0 = none */
void dialogs_current(unsigned *seq, int *depth, char *name, size_t name_len);
int  dialogs_depth(void);                     /* the CreateAndWait stack's depth (no window looked at) */

/* dlgparams.c – the values in the dialog templates' placeholders (%STRING0, %NUMBER0 ...) */
void dlgparams_install(void);
void dlgparams_snapshot(void *dialog, const char *section);
void dlgparams_emit(void *dialog, void (*cb)(void *ctx, const char *name, const char *value), void *ctx);

/* cityglobals.c – the city window's Happiness Analysis, captured for our own cities only */
#define CITY_GLOBALS_ADDR 0x6A6528ul
#define CITY_GLOBALS_SIZE 0x140ul
void cityglobals_install(void);
int  cityglobals_copy(int city_index, unsigned char *out);   /* 0 = nothing held for that city */

/* screentext.c */
void screentext_install(void);
int  screentext_query(HWND hwnd, void (*cb)(void *ctx, const RECT *r, COLORREF colour, const char *text), void *ctx);

/* viewfilter.c – the trust boundary: what READ hands out without CIV2BOT_DEBUG=1 */
int  view_debug(void);
void view_install(void);                     /* one filtered read at a time: see viewfilter.c */
int  view_read(unsigned long addr, unsigned long len, unsigned char *out);   /* 0 = the area is not handed out */

/* Safe reading from the game's memory (pointers may be stale). */
static inline int civ2_readable(const void *addr, size_t len)
{
    const char *p = addr, *end = p + len;

    while (p < end) {
        MEMORY_BASIC_INFORMATION mbi;

        if (!VirtualQuery(p, &mbi, sizeof(mbi)) || mbi.State != MEM_COMMIT ||
            (mbi.Protect & (PAGE_NOACCESS | PAGE_GUARD)))
            return 0;
        p = (const char *)mbi.BaseAddress + mbi.RegionSize;
    }
    return 1;
}

static inline DWORD civ2_rd32(const void *base, size_t off)
{
    const char *p = (const char *)base + off;
    DWORD v = 0;

    if (base && civ2_readable(p, 4))
        memcpy(&v, p, 4);
    return v;
}

/* score.c – every civilization's score, for the referee only (botserver.c SCORE) */
#define SCORE_TEXT_MAX 1024
int  score_reckon(unsigned long unused, unsigned long len, unsigned char *out);   /* on the game's thread: text into out */

/* botserver.c */
void botserver_start(void);
int  botserver_map_window_exists(void);
int  botserver_city_window_shown(void);   /* 1 = the city window is on screen */

#endif
