/*
 * The city window's Happiness Analysis: the mood of every citizen after each step of the calculation.
 *
 * The game keeps the result of the last city it worked out in one global scratch structure (TCityGlobals). Three of
 * its fields hold the panel's rows - how many citizens are happy, unhappy and angry after the base contentment,
 * after luxuries, after the city's improvements, after martial law, and after the wonders - and the game draws them
 * as rows of faces while the city window is open.
 *
 * The structure is a scratch buffer, so it also holds foreign cities: the game works them out for its own purposes
 * during its turn, and a client that read the memory directly could catch one. The boundary is therefore drawn at
 * the source rather than at the read: the calculation is hooked, and only a city WE own is ever copied into the
 * shim's own buffer. What is not copied cannot be handed out, whatever a client asks for and whenever it asks.
 *
 * READ of the structure's address is answered from that buffer (viewfilter.c), and only while the city window shows
 * the very city the buffer holds - so the numbers a bot reads are the numbers a player has in front of them.
 *
 * Addresses: Civ2-UI-Additions, Civ2ProcImplF.inc and Civ2Types.pas (TCityGlobals).
 */
#include <windows.h>
#include <string.h>
#include "civ2bot.h"

#define THUNK_CALC_CITY_GLOBALS 0x00402603     /* cdecl (int city_index, int do_calc) */
#define CITIES_ADDR             0x64F340ul
#define CITY_SIZE               0x58ul
#define MAX_CITIES              256
#define CITY_OWNER              0x08           /* the civilization the city belongs to */
#define GAME_ADDR               0x655AE8ul
#define GAME_HUMAN              0x1B

static CRITICAL_SECTION lock;
static int (__cdecl *orig_calc)(int city_index, int do_calc);
static unsigned char mine[CITY_GLOBALS_SIZE];  /* the last calculation for a city of ours */
static int mine_index = -1;

static int owner_of(int city_index)
{
    const unsigned char *c;

    if (city_index < 0 || city_index >= MAX_CITIES)
        return -1;
    c = (const unsigned char *)(CITIES_ADDR + (unsigned long)city_index * CITY_SIZE);
    if (!civ2_readable(c, CITY_SIZE) || !*(const int *)(c + 0x54))
        return -1;                             /* no city in that slot */
    return c[CITY_OWNER];
}

static int __cdecl hook_calc(int city_index, int do_calc)
{
    int result = orig_calc(city_index, do_calc);
    int me = *(const unsigned char *)(GAME_ADDR + GAME_HUMAN) & 7;

    if (owner_of(city_index) == me && civ2_readable((const void *)CITY_GLOBALS_ADDR, CITY_GLOBALS_SIZE)) {
        EnterCriticalSection(&lock);
        memcpy(mine, (const void *)CITY_GLOBALS_ADDR, CITY_GLOBALS_SIZE);
        mine_index = city_index;
        LeaveCriticalSection(&lock);
    }
    return result;
}

void cityglobals_install(void)
{
    InitializeCriticalSection(&lock);
    orig_calc = civ2_hook_thunk(THUNK_CALC_CITY_GLOBALS, hook_calc);
}

int cityglobals_copy(int city_index, unsigned char *out)
{
    int ok;

    if (!orig_calc)
        return 0;                              /* the hook is not in place: hand out nothing */
    EnterCriticalSection(&lock);
    ok = mine_index >= 0 && mine_index == city_index;
    if (ok)
        memcpy(out, mine, CITY_GLOBALS_SIZE);
    LeaveCriticalSection(&lock);
    return ok;
}
