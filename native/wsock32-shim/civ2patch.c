/*
 * Memory patches against civ2.exe (MGE 5.4.0f Patch 3), applied when the DLL
 * is loaded. wsock32.dll is pulled in via XDaemon.dll's import table, i.e. before
 * the game's entry point runs – the same point at which UIA's launcher patches.
 *
 * The editbox fix is a port of PatchEditBox64Bit from Civ2-UI-Additions
 * (src/Patches/UiaPatch64Bit.pas, MIT, (c) FoxAhead). The game's window procedure
 * for text fields fetches its pointers with GetWindowLong at a fixed offset (10) that
 * is only correct for the Win9x/32-bit EDIT class. The fix computes the offset from
 * GCL_CBWNDEXTRA. Without it the text fields lose their own key handling –
 * among other things Enter = OK does not work.
 *
 * Hardly anyone plays with an unmodified civ2.exe, so the patches are applied per site against a
 * table of known variants of the bytes there (civ2patch_status reports the outcome). Only the version check is
 * mandatory: without 5.4.0f Patch 3 none of the project's addresses apply and the DLL does nothing at all.
 */
#include <windows.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "civ2bot.h"

#define EDITBOX_SITE 0x005D2A0A
#define ATTITUDE_SITE 0x00560DA6    /* in the AI's change of attitude: the call to CalcViolation (thunk 0x4031CF) */
#define CITY0_SEA_SITE 0x0058074F   /* the defence's Coastal Fortress branch: cmp [0x6ACB08],0 / jle past it */
#define CITY0_AIR_SITE 0x005807F0   /* the defence's SAM/SDI branch: the same test */
#define VERSION_SITE 0x0062806C     /* "5.4.0f Multiplayer 26-March-99\0\0Patch 3" in .data */

static const char *editbox_status = "none", *cpufix_status = "none", *stackwalk_status = "none",
                  *attitude_status = "none", *city0_status = "none";
static unsigned long stackwalk_breaks;      /* walks the bound ended: cycles met in the client's copy of the units */

__attribute__((naked)) static void editbox_fix(void)
{
    __asm__(
        "push $-18\n"               /* GCL_CBWNDEXTRA */
        "mov 8(%ebp), %eax\n"
        "push %eax\n"
        "call *0x006E7E9C\n"        /* GetClassLongA */
        "mov %eax, %ebx\n"
        "sub $4, %al\n"
        "push %eax\n"
        "mov 8(%ebp), %eax\n"
        "push %eax\n"
        "call *0x006E7E2C\n"        /* GetWindowLongA(hwnd, cbWndExtra-4) */
        "sub $8, %ebx\n"
        "mov %eax, -0x08(%ebp)\n"
        "push %ebx\n"
        "mov 8(%ebp), %eax\n"
        "push %eax\n"
        "call *0x006E7E2C\n"        /* GetWindowLongA(hwnd, cbWndExtra-8) */
        "mov %eax, -0x14(%ebp)\n"
        "mov 0x0c(%ebp), %eax\n"
        "mov %eax, -0x1c(%ebp)\n"   /* msg → the switch variable */
        "push $0x005D2C94\n"
        "ret\n");
}

int civ2_write_code(unsigned long site, const unsigned char *code, size_t len)
{
    DWORD old;

    if (!VirtualProtect((void *)site, len, PAGE_EXECUTE_READWRITE, &old))
        return 0;
    memcpy((void *)site, code, len);
    VirtualProtect((void *)site, len, old, &old);
    FlushInstructionCache(GetCurrentProcess(), (void *)site, len);
    return 1;
}

static int write_jmp(DWORD site, const void *target)
{
    unsigned char code[5] = { 0xE9 };
    DWORD rel = (DWORD)target - (site + 5);

    memcpy(code + 1, &rel, 4);
    return civ2_write_code(site, code, sizeof(code));
}

/*
 * Hooks a call thunk (`jmp rel32`, MSVC's incremental linking – all calls
 * in civ2.exe go through such thunks). Returns the thunk's original target.
 */
void *civ2_hook_thunk(unsigned long thunk, const void *hook)
{
    const unsigned char *p = (const unsigned char *)thunk;
    DWORD rel;

    if (p[0] != 0xE9)
        return NULL;
    memcpy(&rel, p + 1, 4);
    if (!write_jmp(thunk, hook))
        return NULL;
    return (void *)(thunk + 5 + rel);
}

/*
 * Stack walk fix. The game finds the first unit of a tile's stack by following `prev_in_stack` (units[i] + 0x16)
 * from a unit until it is -1 or the unit itself (GetTopUnitInStack at 0x5B2D39, reached through the thunk
 * 0x403391, after CheckAndRepairUnitStack through the thunk 0x403869 - a repair that returns at once in a network
 * role, so a client's cycle is never mended). A network client's copy of the units
 * table is not always consistent - it receives the host's state in pieces - and a cycle of two or more in the
 * chain holds the game's thread in that walk for ever: it stops reading its network, the host's send to it
 * blocks on its full window, and the whole match waits (the campaign's "deaf" client, three cases in a day,
 * every one with the thread standing in this walk in three samples). The replacement walks the same way and
 * gives up after as many steps as there are unit slots, returning the unit it stands on - what a consistent
 * chain of that length would have given. The count of walks so ended is in the status.
 */
#define STACK_TOP_THUNK    0x00403391ul     /* GetTopUnitInStack: prev_in_stack to the end */
#define STACK_TOP_FUNC     0x005B2D39ul
#define STACK_BOTTOM_THUNK 0x00402D29ul     /* GetBottomUnitInStack: next_in_stack to the end */
#define STACK_BOTTOM_FUNC  0x005B2CC3ul
#define STACK_NEXT_THUNK   0x00402E23ul     /* NextInStack: one step, in the game's own loops over a stack */
#define STACK_NEXT_FUNC    0x005B2C82ul
#define UNIT_CHECK_THUNK   0x00403869ul     /* CheckAndRepairUnitStack */
#define UNIT_CHECK_FUNC    0x005B2590ul
#define UNITS_BASE         0x006560F0ul
#define UNIT_STRIDE        0x20ul
#define UNIT_SLOTS         2048
#define PREV_IN_STACK      0x16ul
#define NEXT_IN_STACK      0x18ul

static short stack_link(int unit, unsigned long field)
{
    return *(const short *)(UNITS_BASE + (unsigned long)unit * UNIT_STRIDE + field);
}

/* Whether a chain from `unit` along `field` reaches -1 within the table's size - the one end the repair's walks
 * test for (0x5B26CA: `jl` on the link alone). A unit linked to itself or a chain back to its start holds those
 * walks for ever like any other cycle (the first guard took a return to the start for an end and b064's second
 * seat stood in the repair's prev walk with it in place, stackwalk=ours(10); the second took a self-link for one). */
static int chain_ends(int unit, unsigned long field)
{
    int u = unit, steps = 0;

    while (u >= 0 && u < UNIT_SLOTS) {
        short link = stack_link(u, field);

        if (link < 0)
            return 1;
        if (++steps > UNIT_SLOTS)
            return 0;
        u = link;
    }
    return 1;
}

/* CheckAndRepairUnitStack (0x5B2590) as the game has it, guarded. It mends an "Infinite unit stack" along
 * next_in_stack and takes "Dead unit in unit stack" links out along prev_in_stack - walking both chains without a
 * bound. On a network client (the flag at 0x6AD918 clear) it runs, and a cycle among units the client cannot see
 * held its thread in the prev walk at 0x5B26CA (b064's second seat, with the three walks above already bounded:
 * stackwalk=ours(6)). Where either chain from the unit does not end, the repair is skipped - the game's own
 * answer where its flag is set - and the walks above, bounded, carry on. */
static int (__attribute__((cdecl)) *unit_check_original)(int) = NULL;

static int __attribute__((cdecl)) unit_check_guarded(int unit)
{
    if (unit >= 0 && unit < UNIT_SLOTS && (!chain_ends(unit, PREV_IN_STACK) || !chain_ends(unit, NEXT_IN_STACK))) {
        stackwalk_breaks++;
        return 1;
    }
    return unit_check_original ? unit_check_original(unit) : 1;
}

static void unit_check(int unit)
{
    unit_check_guarded(unit);
}

/* GetTopUnitInStack / GetBottomUnitInStack as the game has them, with a bound: after as many steps as there are
 * unit slots the walk is in a cycle, and the unit it stands on is returned. */
static int stack_end_bounded(int unit, unsigned long field)
{
    int steps = 0;

    if (unit < 0)
        return unit;
    unit_check(unit);
    for (;;) {
        short link = stack_link(unit, field);

        if (link < 0 || link == unit)
            return unit;
        if (++steps > UNIT_SLOTS) {
            stackwalk_breaks++;
            return unit;
        }
        unit = link;
    }
}

static int __attribute__((cdecl)) stack_top_bounded(int unit)    { return stack_end_bounded(unit, PREV_IN_STACK); }
static int __attribute__((cdecl)) stack_bottom_bounded(int unit) { return stack_end_bounded(unit, NEXT_IN_STACK); }

/* NextInStack: one step. The game's loops over a stack go `u = NextInStack(u)` until -1, and a cycle holds them
 * (b059's second seat: the top bounded, the thread stood in such a loop at 0x56BA0B instead). A chain of calls -
 * each one's unit the one the call before returned - longer than the unit slots is a cycle: the step then
 * answers -1, the end of the stack, and the loop ends. A call on another unit starts a new chain. */
static int chain_last = -2, chain_steps;

static int __attribute__((cdecl)) stack_next_bounded(int unit)
{
    short next;

    if (unit < 0)
        return unit;
    unit_check(unit);
    next = stack_link(unit, NEXT_IN_STACK);
    if (unit == chain_last) {
        if (++chain_steps > UNIT_SLOTS) {
            stackwalk_breaks++;
            chain_last = -2;
            chain_steps = 0;
            return -1;
        }
    } else
        chain_steps = 0;
    chain_last = next;
    return next;
}

static int thunk_leads_to(unsigned long thunk, unsigned long func, const unsigned char *entry, size_t len)
{
    const unsigned char *p = (const unsigned char *)thunk;
    DWORD rel;

    if (p[0] != 0xE9)
        return 0;
    memcpy(&rel, p + 1, 4);
    return thunk + 5 + rel == func && memcmp((const void *)func, entry, len) == 0;
}

static void patch_stack_walk(void)
{
    /* each function begins push ebp; mov ebp,esp; push ebx; push esi; push edi; cmp dword [ebp+8],0; and reads its
     * link as mov eax,[ebp+8]; shl eax,5; movsx eax,word [eax+0x656106 / 0x656108] */
    static const unsigned char entry[] = { 0x55, 0x8B, 0xEC, 0x53, 0x56, 0x57, 0x83, 0x7D, 0x08, 0x00 };
    static const unsigned char prev_read[] = { 0x8B, 0x45, 0x08, 0xC1, 0xE0, 0x05, 0x0F, 0xBF, 0x80, 0x06, 0x61, 0x65, 0x00 };
    static const unsigned char next_read[] = { 0x8B, 0x45, 0x08, 0xC1, 0xE0, 0x05, 0x0F, 0xBF, 0x80, 0x08, 0x61, 0x65, 0x00 };

    /* CheckAndRepairUnitStack: push ebp; mov ebp,esp; sub esp,0x20; push ebx; push esi; push edi; cmp [ebp+8],0 */
    static const unsigned char check_entry[] = { 0x55, 0x8B, 0xEC, 0x83, 0xEC, 0x20, 0x53, 0x56, 0x57, 0x83, 0x7D, 0x08, 0x00 };

    if (!thunk_leads_to(STACK_TOP_THUNK, STACK_TOP_FUNC, entry, sizeof(entry))
            || !thunk_leads_to(STACK_BOTTOM_THUNK, STACK_BOTTOM_FUNC, entry, sizeof(entry))
            || !thunk_leads_to(STACK_NEXT_THUNK, STACK_NEXT_FUNC, entry, sizeof(entry))
            || !thunk_leads_to(UNIT_CHECK_THUNK, UNIT_CHECK_FUNC, check_entry, sizeof(check_entry))
            || memcmp((const void *)(STACK_TOP_FUNC + 0x24), prev_read, sizeof(prev_read)) != 0
            || memcmp((const void *)(STACK_BOTTOM_FUNC + 0x24), next_read, sizeof(next_read)) != 0
            || memcmp((const void *)(STACK_NEXT_FUNC + 0x24), next_read, sizeof(next_read)) != 0)
        return;
    unit_check_original = (int (__attribute__((cdecl)) *)(int))civ2_hook_thunk(UNIT_CHECK_THUNK, (const void *)unit_check_guarded);
    if (unit_check_original != NULL
            && civ2_hook_thunk(STACK_TOP_THUNK, (const void *)stack_top_bounded) != NULL
            && civ2_hook_thunk(STACK_BOTTOM_THUNK, (const void *)stack_bottom_bounded) != NULL
            && civ2_hook_thunk(STACK_NEXT_THUNK, (const void *)stack_next_bounded) != NULL)
        stackwalk_status = "ours";
}

/*
 * CPU fix. The game waits for input by spinning on
 * PeekMessage(.., 957, 957, ..) and therefore uses 100 % of a core even when idle.
 * The four calls `call [PeekMessageA]` (6 bytes) are replaced with `nop; call rel32`
 * to a replacement that first blocks for a short while until something is in the
 * message queue (see peek_message_idle for the trade-off against network games).
 * Same attack point as civ2patch/UIA (UiaPatchCPUUsage), own implementation.
 */
#define SPIN_FILTER   957           /* MM_WOM_DONE: the filter of the one site that is the idle wait (0x5BBB91) */
#define IDLE_WAIT_MS   1        /* while the network is active: the game polls XDaemon in the same loop */
#define IDLE_WAIT_MAX_MS 10     /* otherwise: input and network traffic wake the loop anyway */
#define NET_ACTIVE_US  500000   /* the network counts as active this long after the last packet */
#define SPIN_GRACE_US  20000    /* the loop must have spun empty this long before we start sleeping */
#define SPIN_GRACE_RESTED_US 2000   /* ... but only this long when the game is demonstrably resting. It costs: on a seat
                                     * waiting for another, ~15 empty loops after every message, 1,700 a second (2.6 % of
                                     * a core with its wineserver; 1.5 % without the grace). But without it a click on a
                                     * unit in a network game did not activate it (duel_test, three times of three): the
                                     * game wants a few quick turns of its loop after a click. */
#define REST_CREDIT_US      250000  /* rest credit required for the short empty spin and the long sleep */
#define REST_CREDIT_MAX_US  1000000
#define AI_PEEK_US    0        /* in an AI's move worked out here: look at the queue at most this often (0: always) */
#define BUSY_GAP_US   150      /* a longer gap between the calls than this = the game is working */

/*
 * The PeekMessageA call sites of the game's own message loop. The addresses are facts about civ2.exe; the same four
 * sites appear in UIA's UiaPatchCPUUsage.pas (MIT) and in civ2patch, which patch them for the same reason. The wait
 * logic behind them (peek_message_idle) is our own.
 */
static const DWORD peek_sites[] = { 0x005BBA64, 0x005BBB91, 0x005BD2F9, 0x005BD31D };

/* Microseconds since start. */
static unsigned long long now_us(void)
{
    static LARGE_INTEGER freq;
    LARGE_INTEGER t;

    if (!freq.QuadPart)
        QueryPerformanceFrequency(&freq);
    QueryPerformanceCounter(&t);
    return (unsigned long long)(t.QuadPart * 1000000 / freq.QuadPart);
}

static volatile unsigned long long last_exit, spin_start, last_work, last_net;
static HANDLE net_event;

static volatile LONG joined_network;
static volatile LONG net_delay_ms;          /* testing only: a slow network, set through NETSIM (debug) */
static volatile LONG net_peers;             /* peer connections open: accepted or reached, not yet closed */

/*
 * A read made by the game's own thread. The bot server answers from a thread of its own, so a copy taken while the
 * game is halfway through writing a record is a state that never existed. The game passes through its wait loop
 * constantly - measured: with a dialog up and during another player's turn alike - so a request left here is
 * picked up between two of the game's own steps.
 *
 * One request at a time, claimed with an interlocked exchange. The copy always lands in a buffer of ours, never in
 * the caller's: the game may still be inside the read when the caller gives up waiting, and must not write into
 * memory that has been let go of. Giving up is safe - the caller then reads for itself, which is what it always
 * used to do.
 */
static int (*in_game_reader)(unsigned long, unsigned long, unsigned char *);
static int (*read_fn)(unsigned long, unsigned long, unsigned char *);   /* the request's own: a read, or SCORE's reckoning */
static volatile LONG read_state;            /* 0 free, 4 being filled in, 1 asked, 2 answered, 3 the asker gave up */
static unsigned long read_addr, read_len;
static int read_ok;
static unsigned char read_buffer[MAX_IN_GAME_READ];
#define SPIN_FOR_READ 2000                  /* yields before sleeping: the loop comes round far quicker than a ms */
/* Measurement: how the reads were answered - by the game, or by the asker because the game did not come. */
volatile unsigned long civ2_read_stats[3];  /* [0] served by the game, [1] the game did not come, [2] busy */

void civ2_install_reader(int (*reader)(unsigned long, unsigned long, unsigned char *))
{
    in_game_reader = reader;
}

/* Called from the wait loop, on the game's thread. */
static void serve_read(void)
{
    LONG state = read_state;

    if (state == 1 && read_fn) {
        read_ok = read_fn(read_addr, read_len, read_buffer);
        if (InterlockedCompareExchange(&read_state, 2, 1) != 1)
            InterlockedExchange(&read_state, 0);            /* the asker gave up while we read: free the slot */
    } else if (state == 3) {
        InterlockedExchange(&read_state, 0);
    }
}

int civ2_read_in_game(unsigned long addr, unsigned long len, unsigned char *out, unsigned timeout_ms)
{
    return civ2_call_in_game(in_game_reader, addr, len, out, timeout_ms);
}

/* The same slot for any reckoning that must see the game between two of its own steps (botserver.c SCORE): `fn` runs
 * on the game's thread with (addr, len, buffer) and fills at most len bytes of the buffer. It may only read. */
int civ2_call_in_game(int (*fn)(unsigned long, unsigned long, unsigned char *), unsigned long addr, unsigned long len,
                      unsigned char *out, unsigned timeout_ms)
{
    unsigned long long end;

    if (!fn || len > MAX_IN_GAME_READ) {
        civ2_read_stats[1]++;
        return -1;
    }
    end = now_us() + (unsigned long long)timeout_ms * 1000;
    /* The slot is claimed as "being filled in" and only then asked for: claimed straight as "asked", the game's
     * thread could take it up before the address was written and read the previous asker's - a map header of zeros,
     * a city list that disagreed with the map (bulk runs b005, t123; api_test air combat). */
    while (InterlockedCompareExchange(&read_state, 4, 0) != 0) {
        /* Another connection is asking. Waiting our turn is better than reading for ourselves: the wait is a
         * fraction of a millisecond, and what comes back is then a state the game was actually in. */
        if (now_us() > end) {
            civ2_read_stats[2]++;
            return -1;
        }
        Sleep(0);
    }
    read_fn = fn;
    read_addr = addr;
    read_len = len;
    InterlockedExchange(&read_state, 1);        /* a full barrier: the game's thread sees the address with the ask */
    /* A game at rest sleeps in its loop for as long as it is allowed to; the same event the network shim uses to
     * wake it serves here, or the read would wait out the sleep. */
    if (net_event)
        SetEvent(net_event);
    /* The loop comes round every few tens of microseconds, so the answer is usually there at once: yield rather
     * than sleep for the first stretch, and only then fall back to sleeping, where a millisecond is the least the
     * system will give. */
    {
        int spins = SPIN_FOR_READ;
        while (read_state != 2 && spins-- > 0)
            Sleep(0);
    }
    while (read_state != 2) {
        if (now_us() > end) {
            if (InterlockedCompareExchange(&read_state, 3, 1) == 1) {
                civ2_read_stats[1]++;
                if (net_event)              /* wake it, or the slot stays claimed until the game stirs by itself */
                    SetEvent(net_event);
                return -1;
            }
            break;                          /* the game answered just as we gave up */
        }
        Sleep(1);
    }
    memcpy(out, read_buffer, len);
    InterlockedExchange(&read_state, 0);
    civ2_read_stats[0]++;
    return read_ok;
}

/* How the game's own network is doing. A seat whose game has died says nothing and is not announced to the others
 * (the game waits without a word), so what the referee has to go on is this: whether anyone is still connected,
 * and how long it is since anything arrived. */
void civ2_net_peer(int opened)
{
    if (opened > 0)
        InterlockedIncrement(&net_peers);
    else if (net_peers > 0)
        InterlockedDecrement(&net_peers);
}

int civ2_net_peers(void)
{
    return (int)net_peers;
}

unsigned long civ2_net_quiet_ms(void)
{
    unsigned long long seen = last_net;

    return seen ? (unsigned long)((now_us() - seen) / 1000) : 0;
}

unsigned civ2_net_delay_ms(void)
{
    return (unsigned)net_delay_ms;
}

void civ2_set_net_delay_ms(unsigned ms)
{
    net_delay_ms = (LONG)ms;
}

/* A game with a peer on the other end, or a host listening for one, is a network game, and stays one: the seats belong
 * to a match from then on. Asking the sockets rather than the menu's greying means the answer holds however the game
 * was reached. */
void civ2_joined_network(void)
{
    joined_network = 1;
}

int civ2_network_game(void)
{
    return joined_network != 0;
}

void civ2_net_activity(void)
{
    last_net = now_us();
    if (net_event)
        SetEvent(net_event);
}

/* How long (ms) the game's thread has been in its wait loop without work and without messages; 0 = the game is working
 * (AI turn, combat, animation, world building). Reads of the game's state are only coherent when this is > 0. */
unsigned long civ2_idle_ms(void)
{
    unsigned long long now = now_us(), exit_ = last_exit, work = last_work;

    if (!exit_ || now - exit_ > 50000 || now < work)         /* the thread has not been in the loop for 50 ms: busy */
        return 0;
    return (unsigned long)((now - work) / 1000);             /* time since the last gap (= work between the calls) */
}

/*
 * The screen of a game at rest is not quite still: the cursor blinks, the panel redraws, and each of those is work
 * between two looks at the message queue. Counting every burst as work made the answer above never grow past the
 * blink - it stood at nought to two milliseconds whether the game was waiting for the player or building a world.
 *
 * What tells them apart is not how long a burst is but how often they come. Measured on a game at rest: some 25
 * bursts a second, most of them under a millisecond. During another player's turn: 190 a second, of much the same
 * lengths. So the loop counts bursts in a short window, and only a window with more than a few of them means the
 * game is working. A game at rest then shows the time it has been resting, which is what a reader wants to know.
 */
#define WORK_WINDOW_US 200000        /* how far back the count of bursts reaches */
#define BUSY_BURSTS    10            /* bursts within that window: the game is working, not resting */

/*
 * Is the game demonstrably waiting for the player? A dialog is open, or the map window exists (a game is in progress).
 * "Building World" in a network game is neither – there the loop looks idle (pumped tightly, no work in between) but
 * every iteration advances the build, and with a long sleep the game start never finished. The question is expensive,
 * so the answer is cached for 200 ms.
 */
static int dialog_up, map_up;

static void look_at_screen(unsigned long long now)
{
    static unsigned long long checked;

    if (!checked || now - checked > 200000) {
        dialog_up = dialogs_depth() > 0;
        map_up = botserver_map_window_exists();
        checked = now;
    }
}

static int waiting_for_player(unsigned long long now)
{
    look_at_screen(now);
    return dialog_up || map_up;
}

/*
 * Is the game working out an AI's move itself, with nothing up for the player? Then the wait loop is the pump of that
 * work and no rest: the AI's move comes in small steps - a unit's look round, a tile redrawn - each followed by a
 * call of the message pump (0x407FF0 → 0x5BBBCE, the 957 site), each step well under BUSY_GAP_US, so the loop looked
 * empty, built up rest credit and slept IDLE_WAIT_MAX_MS after each step. Measured (b769 t390, the Sioux, a large
 * archipelago at A.D. 1828): ~110 sleeps of 10 ms a second, no work gap, civ2.exe at 1-2 % of a core, and an AI phase
 * of 20-30 minutes; the barbarians' move in b805 the same. Whose move (the header's +0x1D) not among the humans
 * (+0x23) is an AI's; it is computed here in a game of one's own (not a network game) and on the network host (the
 * one that listens - the clients receive the AI's moves and wait for them on the network, which wakes the loop).
 * A dialog put up for us in the AI's move (an envoy, a demand) is a wait for the player and rests as before.
 */
static volatile LONG hosting;

void civ2_hosting(void)
{
    hosting = 1;
}

static int local_ai_moving(unsigned long long now)
{
    const unsigned char *hdr = (const unsigned char *)0x655AE8;     /* the game header: whose move, the humans */
    unsigned mover = hdr[0x1D];

    if (mover > 7 || (hdr[0x23] >> mover) & 1)
        return 0;
    if (civ2_network_game() && !hosting)
        return 0;
    look_at_screen(now);
    return !dialog_up;
}

volatile unsigned long civ2_peek_calls[4];       /* calls per call site (peek_sites), for measurement */
/* Gaps between the calls - what the game did between two looks at its message queue: <5, <15, <40, <80, <150 µs,
 * then <1, <5, ≥5 ms. The short ones are an empty loop; the long ones are work, and how long they are is what tells
 * a screen at rest (the cursor's blink) from a game that is thinking. */
volatile unsigned long civ2_gap_hist[8];
/* What each look at the queue came to, for measurement (PEEKSTATS): no sleep for a network wait's dialog, no sleep
 * within the grace, a long sleep, a short one; how the sleeps ended: the event, input in the queue, the time; and no
 * sleep in an AI's move worked out here (local_ai_moving), and the looks left out in it (ai_peek_us); the sleeps in the game's delay (delay_pump). */
volatile unsigned long civ2_wait_stats[10];

/*
 * Changes a player would notice, counted for WAIT (botserver.c). A waiting bot used to ask its game several times a
 * second whether anything had happened - most of a waiting seat's cost. Now it asks once and is answered when
 * something has: the game's own thread counts what it does to its windows (a hook on the messages sent to them) and,
 * in its wait loop, what it does to its dialogs and to the turn.
 */
static CRITICAL_SECTION change_lock;
static CONDITION_VARIABLE change_cv;
static volatile long change_seq = -1;        /* -1: not counting (the wait loop is not ours) */

static void changed(void)
{
    EnterCriticalSection(&change_lock);
    change_seq++;
    LeaveCriticalSection(&change_lock);
    WakeAllConditionVariable(&change_cv);
}

long civ2_change_seq(void)
{
    return change_seq;
}

long civ2_wait_change(long seq, unsigned long ms)
{
    DWORD end = GetTickCount() + ms;
    long now;

    if (change_seq < 0)                     /* not counting (yet): the lock is set up by the game's thread */
        return -1;
    EnterCriticalSection(&change_lock);
    while (change_seq == seq && change_seq >= 0) {
        DWORD left = end - GetTickCount();
        if ((LONG)left <= 0)
            break;
        SleepConditionVariableCS(&change_cv, &change_lock, left);
    }
    now = change_seq;
    LeaveCriticalSection(&change_lock);
    return now;
}

/*
 * A click's arrival (CLICK ... <wait ms>, botserver.c). The clicks are posted; the game's thread takes posted messages
 * in order and handles each before it fetches the next, so a marker posted behind a click is fetched only once the
 * click has been handled - the city window's citizen moved, or not. A WH_GETMESSAGE hook on the game's thread sees
 * the marker whichever loop pumps it (the game's own, a dialog's); the server thread waits for its number.
 */
#define CLICK_MARK (WM_APP + 0x7C)
static volatile long mark_posted, mark_seen;

static LRESULT CALLBACK mark_hook(int code, WPARAM wp, LPARAM lp)
{
    if (code == HC_ACTION && wp == PM_REMOVE) {
        const MSG *m = (const MSG *)lp;
        if (m->message == CLICK_MARK) {
            EnterCriticalSection(&change_lock);
            mark_seen = (long)m->wParam;
            LeaveCriticalSection(&change_lock);
            WakeAllConditionVariable(&change_cv);
        }
    }
    return CallNextHookEx(NULL, code, wp, lp);
}

long civ2_post_mark(HWND hwnd)
{
    long seq;

    if (change_seq < 0)                     /* the hook is not up (the wait loop is not ours) */
        return -1;
    EnterCriticalSection(&change_lock);
    seq = ++mark_posted;
    LeaveCriticalSection(&change_lock);
    PostMessageA(hwnd, CLICK_MARK, (WPARAM)seq, 0);
    return seq;
}

int civ2_wait_mark(long seq, unsigned long ms)
{
    DWORD end = GetTickCount() + ms;
    int seen;

    if (seq < 0)
        return 0;
    EnterCriticalSection(&change_lock);
    while (mark_seen < seq) {
        DWORD left = end - GetTickCount();
        if ((LONG)left <= 0)
            break;
        SleepConditionVariableCS(&change_cv, &change_lock, left);
    }
    seen = mark_seen >= seq;
    LeaveCriticalSection(&change_lock);
    return seen;
}

/* The messages the game's own thread sends its windows: made, gone, shown, hidden, retitled. */
static LRESULT CALLBACK change_hook(int code, WPARAM wp, LPARAM lp)
{
    if (code == HC_ACTION) {
        const CWPSTRUCT *m = (const CWPSTRUCT *)lp;
        switch (m->message) {
        case WM_CREATE: case WM_DESTROY: case WM_SHOWWINDOW: case WM_SETTEXT:
            changed();
            break;
        case WM_WINDOWPOSCHANGED:
            if (((const WINDOWPOS *)m->lParam)->flags & (SWP_SHOWWINDOW | SWP_HIDEWINDOW))
                changed();
            break;
        }
    }
    return CallNextHookEx(NULL, code, wp, lp);
}

/* On the game's thread, every time round its loop: the dialogs and the turn, cheap to compare. */
static void look_for_changes(void)
{
    static unsigned dialogs;
    static unsigned long long header;
    const unsigned char *game = (const unsigned char *)0x655AE8;   /* the game's header (viewfilter.c GAME_ADDR) */
    unsigned long long now = (unsigned long long)*(const unsigned short *)(game + 0x10)   /* turn */
                             | (unsigned long long)game[0x1D] << 16                       /* whose move */
                             | (unsigned long long)game[0x22] << 24                       /* peoples in play */
                             | (unsigned long long)game[0x23] << 32;                      /* ... and human */

    if (change_seq < 0) {                   /* the first time: start counting, from the game's own thread */
        InitializeCriticalSection(&change_lock);
        InitializeConditionVariable(&change_cv);
        SetWindowsHookExA(WH_CALLWNDPROC, change_hook, NULL, GetCurrentThreadId());
        SetWindowsHookExA(WH_GETMESSAGE, mark_hook, NULL, GetCurrentThreadId());
        dialogs = dialogs_seq();
        header = now;
        change_seq = 0;
        return;
    }
    if (dialogs_seq() != dialogs || now != header) {
        dialogs = dialogs_seq();
        header = now;
        changed();
    }
}

static BOOL WINAPI peek_message_idle(MSG *msg, HWND hwnd, UINT min, UINT max, UINT remove)
{
    BOOL ret;

    serve_read();                           /* a read left for the game's own thread, taken between its own steps */
    look_for_changes();
    DWORD site = (DWORD)(ULONG_PTR)__builtin_return_address(0) - 6;
    int which = site == peek_sites[0] ? 0 : site == peek_sites[1] ? 1 : site == peek_sites[2] ? 2 : 3;

    civ2_peek_calls[which]++;

    /*
     * An AI's move worked out here calls the pump after every small step of its own - ~140k looks a second at the two
     * sites (0x5BBA64 with every message, then the 957 site), each step under 5 us (b769 t413), the game thread nine
     * tenths of its time inside PeekMessage, a call into wineserver. The look is the dear part, not the step: a wait
     * between the looks only slowed the move (a 1 ms wait after 200 us of such a run: the AI phase from 88 s to over
     * 250 s, h231). So in such a move the queue is looked at no more often than every ai_peek_us (civ2bot.cfg); the
     * looks between say "no message" at once. Messages wait that long at most; the network is the shim's threads'.
     */
    if (which <= 1) {
        static long ai_peek = -1;

        if (ai_peek < 0) {
            ai_peek = civ2cfg_long("ai_peek_us", AI_PEEK_US);
            if (ai_peek < 0)
                ai_peek = AI_PEEK_US;
        }
        if (ai_peek > 0) {
            static unsigned long long last_look;
            unsigned long long now = now_us();

            if (local_ai_moving(now) && !dialogs_network_wait()) {
                if (now - last_look < (unsigned long long)ai_peek) {
                    civ2_wait_stats[8]++;
                    last_exit = now;
                    return FALSE;
                }
                last_look = now;
            }
        }
    }

    if (min == SPIN_FILTER) {
        unsigned long long now = now_us();

        /*
         * The same loop is both the idle wait and "pump + poll the network" during
         * work (world generation, AI turns, transfer of game state).
         * XDaemon delivers packets via its own threads, not window messages, so
         * every sleep period delays the network. Hence: sleep only 1 ms at a time,
         * and only once the loop has spun completely empty for SPIN_GRACE_US – i.e. no
         * work between the calls (gap) and no messages.
         */
        /*
         * "Rest credit": time in an empty loop builds it up, work between the calls deducts twentyfold. The game's
         * screen at rest does short bursts of work (the cursor blinks every ~150 ms) and keeps the credit; world
         * building, AI turns and transfer of game state pump the loop tightly BUT work in between and never get any.
         * Only with credit are the short empty spin and the long sleep allowed – otherwise the old, cautious behaviour
         * applies. (A fixed short limit without credit made world building in network games so slow that the game
         * start never finished.)
         */
        {
            static unsigned long long prev, credit;
            unsigned long long gap = now - last_exit;

            civ2_gap_hist[gap < 5 ? 0 : gap < 15 ? 1 : gap < 40 ? 2 : gap < 80 ? 3 : gap < 150 ? 4
                          : gap < 1000 ? 5 : gap < 5000 ? 6 : 7]++;

            if (gap >= BUSY_GAP_US) {
                static unsigned long long window_start;
                static unsigned bursts;

                credit = credit > 20 * gap ? credit - 20 * gap : 0;
                spin_start = now;
                if (now - window_start >= WORK_WINDOW_US) {
                    window_start = now;
                    bursts = 0;
                }
                if (++bursts >= BUSY_BURSTS)
                    last_work = now;
            } else if (prev && credit < REST_CREDIT_MAX_US) {
                credit += now - prev;
            }
            prev = now;
            if (dialogs_network_wait())
                civ2_wait_stats[0]++;
            else if (local_ai_moving(now))
                civ2_wait_stats[7]++;   /* an AI's move worked out here: no sleep, whatever the credit */
            else {
                int net_busy = last_net && now - last_net < NET_ACTIVE_US;
                /* Resting in another power's turn: the game waits and does no work. Then the short empty spin is
                 * enough, the network busy or not - a network game's peers trade a few packets a second all through
                 * another power's turn, and with the long spin every waiting seat turned its loop thousands of times
                 * a second (measured on a 3-seat match: 4,000-8,000 empty turns a second a waiting seat, while the
                 * seat whose turn it was waited for a processor as long as it ran). Not in our own turn: there the
                 * bot's own traffic counts as the network's, and its flows want the long spin after each step
                 * (api_test's refusals failed without it). The sleep stays 1 ms while the network is busy: the
                 * rule below. */
                const unsigned char *hdr = (const unsigned char *)0x655AE8;     /* whose move, and ours */
                int resting = credit >= REST_CREDIT_US && waiting_for_player(now);
                int others_rest = resting && hdr[0x1D] != hdr[0x1B];
                int rested = resting && !net_busy;    /* network phases: one packet per iteration – do not sleep needlessly */

                static long rest_grace = -1;

                if (rest_grace < 0) {                  /* civ2bot.cfg rest_grace_us: for measurement */
                    rest_grace = civ2cfg_long("rest_grace_us", SPIN_GRACE_RESTED_US);
                    if (rest_grace < 0)
                        rest_grace = SPIN_GRACE_RESTED_US;
                }
                if (now - spin_start < (rested || others_rest ? (unsigned long long)rest_grace : SPIN_GRACE_US))
                    civ2_wait_stats[1]++;
                else {
                    /* Measured: the 1 ms loop cost ~35 % of a core in the game and ~20 % in wineserver per idle
                     * instance. The Winsock shim signals net_event when data has arrived, so a longer sleep does not
                     * delay the network game. */
                    static DWORD max_wait;
                    DWORD wait;

                    if (!max_wait) {                   /* civ2bot.cfg idle_max_ms: for measurement and debugging */
                        long ms = civ2cfg_long("idle_max_ms", IDLE_WAIT_MAX_MS);
                        max_wait = ms > 0 ? (DWORD)ms : IDLE_WAIT_MAX_MS;
                    }
                    wait = rested ? max_wait : IDLE_WAIT_MS;

                    if (!net_event)
                        net_event = CreateEventA(NULL, FALSE, FALSE, NULL);
                    civ2_wait_stats[rested ? 2 : 3]++;
                    {
                        DWORD r = MsgWaitForMultipleObjectsEx(net_event ? 1 : 0, &net_event, wait, QS_ALLINPUT,
                                                              MWMO_INPUTAVAILABLE);
                        civ2_wait_stats[r == WAIT_TIMEOUT ? 6 : net_event && r == WAIT_OBJECT_0 ? 4 : 5]++;
                    }
                }
            }
        }
    }
    ret = PeekMessageA(msg, hwnd, min, max, remove);
    last_exit = now_us();
    /* A message starts the grace again - but not a timer's during another power's turn: the game's own timers tick all
     * the time, and each cost ~15 empty turns of the loop (1,700 a second on a seat waiting for another). In our own
     * turn every message does, timers too: without that the city window check failed two times of four (a click
     * there wants its quick turns after the timer as well). */
    if (ret && !(msg && (msg->message == WM_TIMER || msg->message == 0x0118 /* WM_SYSTIMER */)
                 && ((const unsigned char *)0x655AE8)[0x1D] != ((const unsigned char *)0x655AE8)[0x1B]))
        spin_start = last_exit;                 /* (the game header: whose move, and ours - see look_for_changes) */
    return ret;
}

/*
 * The game's delay (0x46E287, `delay(n)`: n x 50 / 3 ms) spins on timeGetTime with only the 957 pump between its
 * looks at the clock (0x46E2AF), and the network's poll in a network game - a whole core for the length of the wait,
 * in every AI move it paces (b769 t413: a fifth of the game thread's samples in an AI's move). In an AI's move
 * worked out here (local_ai_moving) the pump is followed by a sleep of 1 ms while at least 2 ms of the wait are left
 * (the delay's frame: the start at [ebp-8], the length at [ebp+8]); 1 ms, so the network is polled as often as the
 * wait loop's rule wants. Not in a human's move: there the sleeps broke lan_test's rejoin and retire (3 of 8 runs).
 */
#define DELAY_PUMP_SITE 0x0046E2AF      /* call 0x401AD7 (the pump's thunk) in the delay's loop */

__attribute__((used)) void __cdecl delay_pump(const unsigned char *frame);
__attribute__((used)) void __cdecl delay_pump(const unsigned char *frame)
{
    DWORD start = *(const DWORD *)(frame - 8), length = *(const DWORD *)(frame + 8);

    ((void (*)(void))0x00401AD7)();
    if ((LONG)(length - (timeGetTime() - start)) >= 2 && local_ai_moving(now_us())) {
        civ2_wait_stats[9]++;
        Sleep(1);
    }
}

__attribute__((naked)) static void delay_pump_thunk(void)
{
    __asm__(
        "push %ebp\n"               /* the delay's frame */
        "call _delay_pump\n"
        "add $4, %esp\n"
        "ret\n");
}

static void patch_delay(void)
{
    static const unsigned char expect[] = { 0xE8, 0x23, 0x38, 0xF9, 0xFF, 0xFF, 0x15, 0x58, 0x7F, 0x6E, 0x00 };
    unsigned char code[5] = { 0xE8 };
    DWORD rel = (DWORD)delay_pump_thunk - (DELAY_PUMP_SITE + 5);

    if (memcmp((void *)DELAY_PUMP_SITE, expect, sizeof(expect)) || !civ2cfg_on("delaysleep", 1))
        return;
    memcpy(code + 1, &rel, 4);
    civ2_write_code(DELAY_PUMP_SITE, code, sizeof(code));
}

static void patch_cpu_usage(void)
{
    static const unsigned char expect[] = { 0xFF, 0x15, 0x04, 0x7E, 0x6E, 0x00 }; /* call [PeekMessageA] */
    size_t i;

    for (i = 0; i < sizeof(peek_sites) / sizeof(peek_sites[0]); i++)
        if (memcmp((void *)peek_sites[i], expect, sizeof(expect)) != 0)
            return;
    for (i = 0; i < sizeof(peek_sites) / sizeof(peek_sites[0]); i++) {
        unsigned char code[6] = { 0x90, 0xE8 };
        DWORD rel = (DWORD)peek_message_idle - (peek_sites[i] + 6);

        memcpy(code + 2, &rel, 4);
        civ2_write_code(peek_sites[i], code, sizeof(code));
    }
    cpufix_status = "ours";
    patch_delay();
}

/*
 * The editbox site in the known variants of civ2.exe:
 *   - unmodified: push 0Ah; mov eax,[ebp+8] – our port is installed;
 *   - FoxAhead's Civ2x64EditboxPatcher (common in fan distributions) has written the same fix in place
 *     (push -18 = GCL_CBWNDEXTRA; mov eax,[ebp+8]; push eax; call [GetClassLongA]) – nothing to do.
 * Anything else is left alone: the text fields may then lack Enter = OK, but the rest of the DLL works.
 */
static void patch_editbox(void)
{
    static const unsigned char original[] = { 0x6A, 0x0A, 0x8B, 0x45, 0x08 };
    static const unsigned char x64_patcher[] = { 0x6A, 0xEE, 0x8B, 0x45, 0x08, 0x50, 0xFF, 0x15, 0x9C, 0x7E, 0x6E, 0x00 };

    if (!memcmp((void *)EDITBOX_SITE, original, sizeof(original))) {
        if (write_jmp(EDITBOX_SITE, editbox_fix))
            editbox_status = "ours";
    } else if (!memcmp((void *)EDITBOX_SITE, x64_patcher, sizeof(x64_patcher))) {
        editbox_status = "exe";
    }
}

/*
 * MGE's attitude bug. The AI's change of attitude towards a player (sub_560D40) keeps the change in a local
 * ([ebp-0x30]) that nothing initialises before CalcViolation is called; the garbage there sets the attitude to the
 * worst value every turn for every power the player has negotiated with - the reason MGE's AI turns Hostile within a
 * turn or two and its alliances seldom hold. The fix zeroes the local before the call (the same as Civ2-UI-Additions'
 * no. 44, src/Patches/UiaPatchAI.pas, MIT, (c) FoxAhead; written independently). Only the unmodified call is patched:
 * a site changed by some other patcher is left alone (attitudefix=none).
 */
__attribute__((naked)) static void attitude_fix(void)
{
    __asm__(
        "movl $0, -0x30(%ebp)\n"       /* the change of attitude, as the algorithm meant it to start */
        "mov $0x004031CF, %eax\n"      /* the call the jmp replaced: the thunk to CalcViolation */
        "call *%eax\n"
        "push $0x00560DAB\n"
        "ret\n");
}

static void patch_attitude(void)
{
    static const unsigned char original[] = { 0xE8, 0x24, 0x24, 0xEA, 0xFF };   /* call 0x4031CF */

    if (!memcmp((void *)ATTITUDE_SITE, original, sizeof(original)) && write_jmp(ATTITUDE_SITE, attitude_fix))
        attitude_status = "ours";
}

/*
 * The first city record's missing defences. The unit's defence (sub_580341) reads the defending city's index from
 * 0x6ACB08 (-1: no city) and skips the Coastal Fortress branch and the SAM/SDI branch with `jle` - so the city in
 * record 0 of the cities' table, one city in the whole game, gets none of the three multipliers, while every other
 * test of 0x6ACB08 in the combat code is `jl` (City Walls, the Great Wall, healing and the SDI's stop of a nuclear
 * missile act in record 0; measured in the combat lab, game-internals "Combat, measured"; players have reported it
 * on Apolyton and CivFanatics). The fix turns the two `jle` into `jl` (0F 8E -> 0F 8C); a copy with both already `jl` is
 * left alone (city0fix=exe), any other bytes too (city0fix=none). Every seat of a network game should run the same
 * setting.
 */
static void patch_city0(void)
{
    static const unsigned char original[] = { 0x83, 0x3D, 0x08, 0xCB, 0x6A, 0x00, 0x00, 0x0F, 0x8E };  /* jle */
    static const unsigned char fixed[] = { 0x83, 0x3D, 0x08, 0xCB, 0x6A, 0x00, 0x00, 0x0F, 0x8C };     /* jl */
    static const unsigned char jl[] = { 0x0F, 0x8C };

    if (!memcmp((void *)CITY0_SEA_SITE, fixed, sizeof(fixed)) && !memcmp((void *)CITY0_AIR_SITE, fixed, sizeof(fixed))) {
        city0_status = "exe";
        return;
    }
    if (memcmp((void *)CITY0_SEA_SITE, original, sizeof(original))
        || memcmp((void *)CITY0_AIR_SITE, original, sizeof(original)))
        return;
    if (civ2_write_code(CITY0_SEA_SITE + 7, jl, sizeof(jl)) && civ2_write_code(CITY0_AIR_SITE + 7, jl, sizeof(jl)))
        city0_status = "ours";
}

/*
 * The timer race in timerdll.dll. MGE's timers (the hidden MrTimer window's manager, sixteen slots, the lowest free
 * one taken) run on multimedia timers whose callback is timerdll's TimerCallBack: it posts the slot's message 0x52C
 * to MrTimer and only then marks the slot notified, a mark the game's thread clears (ResetTimerNotified) once it has
 * run the slot's work. When the game's thread handles the message before the timer's thread is back from the post,
 * the clear comes first and the mark stays: the slot never posts again in that process. The hold that turns a press
 * on a unit into a dragged Go To is such a timer (400 ms, `0x410CCD`, the slot after the two animation timers'), so
 * from then on every drag is read as a click on the unit's tile - for good, until the game is started again (seen in
 * the campaign as Go To drags stopping in a process; a dev game reached it after 34 holds in a row). The fix is a
 * callback of our own that marks the slot before it posts, atomically, and takes the mark back if the post fails:
 * installed when the game loads the DLL (`0x5D4251`), on timerdll's thunk TimerCallBack, after its bytes are checked.
 */
#define TIMERDLL_LOAD_SITE 0x005D4251   /* call [LoadLibraryA] with "timerdll.dll" (0x6383C0) */
#define TIMERDLL_THUNK     0x1000ul     /* TimerCallBack's thunk in timerdll: jmp to the function at +0x10F1 */
#define TIMERDLL_IDS       0x1F380ul    /* the multimedia timer's id per slot (GetTimerIndex scans 16 from 0) */
#define TIMERDLL_NOTIFIED  0x1F3F0ul    /* the slot's message is on its way */
#define TIMERDLL_SLOTS     16
#define TIMER_MESSAGE      0x052C

static const char *timer_status = "none";
static const volatile UINT *timer_ids;
static volatile LONG *timer_notified;

static void CALLBACK timer_callback(UINT id, UINT msg, DWORD_PTR window, DWORD_PTR dw1, DWORD_PTR dw2)
{
    int slot;

    (void)msg, (void)dw1, (void)dw2;
    for (slot = 0; slot < TIMERDLL_SLOTS && timer_ids[slot] != id; slot++)
        ;
    if (slot == 0 || slot == TIMERDLL_SLOTS)         /* as timerdll's: slot 0 is "not found" */
        return;
    if (InterlockedCompareExchange(&timer_notified[slot], 1, 0) == 0
        && !PostMessageA((HWND)window, TIMER_MESSAGE, slot, timeGetTime()))
        InterlockedExchange(&timer_notified[slot], 0);
}

/* Whether 4 bytes at p hold the address `want` (the DLL relocated: XDaemon.dll holds its preferred base). */
static int holds_address(const unsigned char *p, unsigned long want)
{
    DWORD v;

    memcpy(&v, p, 4);
    return v == want;
}

static void patch_timerdll(HMODULE module)
{
    static const unsigned char thunk[] = { 0xE9, 0xEC, 0x00, 0x00, 0x00 };        /* jmp TimerCallBack's body */
    const unsigned char *m = (const unsigned char *)module;
    unsigned long base = (unsigned long)module;

    timer_status = "none";                          /* an unknown timerdll is left alone */
    if (!civ2_readable(m + TIMERDLL_THUNK, 0x160) || memcmp(m + TIMERDLL_THUNK, thunk, sizeof(thunk))
        /* GetTimerIndex: cmp [ecx*4+ids], ecx; TimerCallBack: cmp [eax*4+notified], 0 ... mov [eax*4+notified], 1 */
        || memcmp(m + 0x10AE, "\x39\x0C\x85", 3) || !holds_address(m + 0x10B1, base + TIMERDLL_IDS)
        || memcmp(m + 0x1118, "\x83\x3C\x85", 3) || !holds_address(m + 0x111B, base + TIMERDLL_NOTIFIED)
        || memcmp(m + 0x1149, "\xC7\x04\x85", 3) || !holds_address(m + 0x114C, base + TIMERDLL_NOTIFIED))
        return;
    timer_ids = (const volatile UINT *)(m + TIMERDLL_IDS);
    timer_notified = (volatile LONG *)(m + TIMERDLL_NOTIFIED);
    if (write_jmp(base + TIMERDLL_THUNK, timer_callback))
        timer_status = "ours";
}

static HMODULE WINAPI load_timerdll(LPCSTR name)
{
    HMODULE module = LoadLibraryA(name);

    if (module)
        patch_timerdll(module);
    else
        timer_status = "absent";                    /* the game's timers run on WM_TIMER, which has no such race */
    return module;
}

static void patch_timer(void)
{
    static const unsigned char expect[] = { 0xFF, 0x15, 0x30, 0x7C, 0x6E, 0x00 };   /* call [LoadLibraryA] */
    unsigned char code[6] = { 0x90, 0xE8 };
    DWORD rel = (DWORD)load_timerdll - (TIMERDLL_LOAD_SITE + 6);

    if (memcmp((void *)TIMERDLL_LOAD_SITE, expect, sizeof(expect)))
        return;
    memcpy(code + 2, &rel, 4);
    if (civ2_write_code(TIMERDLL_LOAD_SITE, code, sizeof(code)))
        timer_status = "loading";                   /* "ours" once timerdll is loaded and patched */
}

/*
 * Shift-drag. A player who holds Shift while pressing on a unit gets the Go To cursor at once: the map's LButtonDown
 * (0x410BC3) reads GetAsyncKeyState(VK_SHIFT) at 0x410C5F and, with Shift down, does what the hold timer's callback
 * does 400 ms later (map state 0x1FE, cursor 510, capture). The bot server's DRAG holds Shift this way:
 * civ2_shift_press() arms the next read at that call site, which answers Shift down; every other read of the key
 * goes to Windows. (Wine's key state does not follow SendInput's Shift here.)
 */
#define SHIFT_READ_SITE 0x00410C5F      /* call [GetAsyncKeyState] after push VK_SHIFT */

static const char *shiftdrag_status = "none";
static volatile LONG shift_armed;

static SHORT WINAPI map_press_key(int key)
{
    if (key == VK_SHIFT && InterlockedExchange(&shift_armed, 0))
        return (SHORT)0x8000;
    return GetAsyncKeyState(key);
}

int civ2_shift_press(int armed)
{
    if (strcmp(shiftdrag_status, "ours"))
        return 0;
    InterlockedExchange(&shift_armed, armed);
    return 1;
}

/* Whether the Shift-drag is in effect: the exe is the one whose map press the patches know. */
int civ2_shiftdrag_ours(void)
{
    return !strcmp(shiftdrag_status, "ours");
}

/* Whether the press armed by civ2_shift_press(1) has not yet reached the Shift read (the map never got that far). */
int civ2_shift_unread(void)
{
    return shift_armed != 0;
}

static void patch_shift_drag(void)
{
    static const unsigned char expect[] = { 0x6A, 0x10, 0xFF, 0x15, 0x64, 0x7D, 0x6E, 0x00 };  /* push 10h; call [GetAsyncKeyState] */
    unsigned char code[6] = { 0x90, 0xE8 };
    DWORD rel = (DWORD)map_press_key - (SHIFT_READ_SITE + 6);

    if (memcmp((void *)(SHIFT_READ_SITE - 2), expect, sizeof(expect)))
        return;
    memcpy(code + 2, &rel, 4);
    if (civ2_write_code(SHIFT_READ_SITE, code, sizeof(code)))
        shiftdrag_status = "ours";
}

int civ2patch_apply(void)
{
    static const char version[] = "5.4.0f Multiplayer 26-March-99\0\0Patch 3";

    if (GetModuleHandleA(NULL) != (HMODULE)0x00400000)
        return 0;
    if (!civ2_readable((void *)VERSION_SITE, sizeof(version)) || memcmp((void *)VERSION_SITE, version, sizeof(version)))
        return 0;
    patch_editbox();
    if (!civ2cfg_on("cpufix", 1))           /* civ2bot.cfg: off for measurement/debugging */
        cpufix_status = "off";
    else
        patch_cpu_usage();
    if (!civ2cfg_on("stackwalkfix", 1))
        stackwalk_status = "off";
    else
        patch_stack_walk();
    if (!civ2cfg_on("attitudefix", 1))
        attitude_status = "off";
    else
        patch_attitude();
    if (!civ2cfg_on("city0fix", 1))
        city0_status = "off";
    else
        patch_city0();
    if (!civ2cfg_on("timerfix", 1))
        timer_status = "off";
    else
        patch_timer();
    if (!civ2cfg_on("shiftdrag", 1))
        shiftdrag_status = "off";
    else
        patch_shift_drag();
    dialogs_install();
    screentext_install();
    cityglobals_install();
    return 1;
}

const char *civ2patch_status(void)
{
    static char text[200];
    char breaks[24] = "";

    if (stackwalk_breaks)
        snprintf(breaks, sizeof(breaks), "(%lu)", stackwalk_breaks);
    snprintf(text, sizeof(text),
             "editbox=%s cpufix=%s stackwalk=%s%s attitudefix=%s city0fix=%s timerfix=%s shiftdrag=%s config=%s",
             editbox_status, cpufix_status, stackwalk_status, breaks, attitude_status, city0_status, timer_status,
             shiftdrag_status, civ2cfg_status());
    return text;
}
