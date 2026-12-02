/*
 * Every civilization's score, as the game's own score routine reckons it - for the referee's record of a match, never
 * for a player: the game shows no other people's score anywhere, so botserver.c hands SCORE only to the umpire's
 * token (or in debug mode).
 *
 * The routine is 0x4A28B0 (cdecl int score(int civ); game-internals "The score routine"). It is not called: it first
 * runs the spaceship statistics (0x596EEC), which write into the civilization's record. The parts are reckoned here
 * from the same fields instead, read only, on the game's own thread (civ2_call_in_game) so that no record is caught
 * halfway through a write:
 *   citizens   = over the civilization's cities: size + happy - unhappy (TCity +0x09, +0x52, +0x53, stored)
 *   wonders    = 20 for each wonder in a city of its own (the wonders' cities, 0x655BE6)
 *   future     = 5 x the future advances (TCiv +0x11)
 *   peace      = from turn 200: 3 x the peace turns (0x655B14), at most 100 - shared by every civilization
 *   pollution  = -10 x (0x655B12 - 0x655B10) - shared
 *   barbarians = 25 x the barbarians' level (0x655B09) - 50 - shared
 *   conquest   = the sole survivor's bonus: 100 x difficulty + 2 x (570 - turn, the turn at least 250 with flag 0x100
 *                of 0x655AE8) + 400, x 5/4 or x 4/5 with the game's flags 4 and 8 of 0x655AF0; 0 for anyone else
 * The total is the sum of the first six, at least 0, or the conquest bonus where that is larger. A ship that has
 * landed (TCiv +0x400 flag 0x10) adds its colonists x the ship's success figure, which needs the statistics routine:
 * it is left out and the line says `landed` 1 - the game is over by then and the closing page has it. A scenario with
 * its own objectives (0x655AF0 flag 0x80 and 0x64BC60 flag 2) scores by them instead: the line says `scenario` 1.
 */
#include <windows.h>
#include <stdio.h>
#include <string.h>
#include "civ2bot.h"

#define CITIES_ADDR     0x64F340ul
#define CITY_SIZE       0x58ul
#define CITY_OWNER      0x08
#define CITY_CITIZENS   0x09
#define CITY_HAPPY      0x52
#define CITY_UNHAPPY    0x53
#define CITY_ID         0x54     /* 0: the slot is free */
#define CITY_SLOTS      0x655B18ul
#define CIVS_ADDR       0x64C6A0ul
#define CIV_SIZE        0x594ul
#define CIV_FUTURE      0x11
#define CIV_SHIP_FLAGS  0x400
#define SHIP_LANDED     0x10
#define WONDER_CITIES   0x655BE6ul
#define WONDERS         28
#define GAME_FLAGS      0x655AE8ul
#define GAME_RULES      0x655AF0ul
#define GAME_TURN       0x655AF8ul
#define BARBARIAN_LEVEL 0x655B09ul
#define CIVS_ALIVE      0x655B0Aul
#define DIFFICULTY      0x655B0Dul
#define POLLUTION_A     0x655B10ul
#define POLLUTION_B     0x655B12ul
#define PEACE_TURNS     0x655B14ul
#define SCENARIO_FLAGS  0x64BC60ul
#define MAX_CITIES      256

static int s8(unsigned long a)  { return *(const signed char *)a; }
static int u8(unsigned long a)  { return *(const unsigned char *)a; }
static int s16(unsigned long a) { return *(const short *)a; }
static int u16(unsigned long a) { return *(const unsigned short *)a; }

static int clamp(int v, int lo, int hi) { return v < lo ? lo : v > hi ? hi : v; }

struct parts { int total, citizens, wonders, future, peace, pollution, barbarians, conquest, landed, cities; };

static void reckon(int civ, struct parts *p)
{
    int i, cities = clamp(s16(CITY_SLOTS), 0, MAX_CITIES), turn = s16(GAME_TURN), sum;
    unsigned long me = CIVS_ADDR + (unsigned long)civ * CIV_SIZE;

    memset(p, 0, sizeof(*p));
    for (i = 0; i < cities; i++) {
        unsigned long c = CITIES_ADDR + (unsigned long)i * CITY_SIZE;
        if (*(const DWORD *)(c + CITY_ID) == 0 || s8(c + CITY_OWNER) != civ)
            continue;
        p->cities++;
        p->citizens += s8(c + CITY_CITIZENS) + s8(c + CITY_HAPPY) - s8(c + CITY_UNHAPPY);
    }
    for (i = 0; i < WONDERS; i++) {
        int city = s16(WONDER_CITIES + 2ul * i);
        if (city >= 0 && city < MAX_CITIES && s8(CITIES_ADDR + (unsigned long)city * CITY_SIZE + CITY_OWNER) == civ)
            p->wonders += 20;
    }
    p->landed = (u8(me + CIV_SHIP_FLAGS) & SHIP_LANDED) != 0;
    p->pollution = -10 * (s16(POLLUTION_B) - s16(POLLUTION_A));
    p->peace = turn >= 200 ? clamp(3 * s16(PEACE_TURNS), 0, 100) : 0;
    p->future = 5 * u8(me + CIV_FUTURE);
    p->barbarians = 25 * u8(BARBARIAN_LEVEL) - 50;
    sum = p->peace + p->pollution + p->wonders + p->citizens + p->barbarians + p->future;
    p->total = sum < 0 ? 0 : sum;
    if ((u8(CIVS_ALIVE) & ~1) == (1 << civ)) {
        int t = turn;
        if ((u16(GAME_FLAGS) & 0x100) && t <= 250)
            t = 250;
        p->conquest = 100 * u8(DIFFICULTY) + 2 * (570 - t) + 400;
        if (u16(GAME_RULES) & 4)
            p->conquest = p->conquest * 5 / 4;
        if (u16(GAME_RULES) & 8)
            p->conquest = p->conquest * 4 / 5;
        if (p->conquest > p->total)
            p->total = p->conquest;
    }
}

/* "<turn> <scenario> <n>" and then n groups "civ,total,citizens,wonders,future,peace,pollution,barbarians,conquest,
 * landed,cities" - every living civilization (barbarians aside), on the game's thread; 0 when the game is not in
 * memory. `cities` (no part of the score) is how many cities the civilization holds: the referee's truth to measure a
 * bot's estimate of a rival's realm against (H108) - a player sees only the cities it has found. */
int score_reckon(unsigned long unused, unsigned long len, unsigned char *out)
{
    char *text = (char *)out;
    int civ, n = 0, used;
    int alive = u8(CIVS_ALIVE);
    int scenario = (u16(GAME_RULES) & 0x80) && (s16(SCENARIO_FLAGS) & 2);

    (void)unused;
    if (len < SCORE_TEXT_MAX)
        return 0;
    for (civ = 1; civ < 8; civ++)
        n += (alive >> civ) & 1;
    used = snprintf(text, len, "%d %d %d", s16(GAME_TURN), scenario, n);
    for (civ = 1; civ < 8 && used > 0 && (unsigned long)used < len; civ++) {
        struct parts p;
        if (!((alive >> civ) & 1))
            continue;
        reckon(civ, &p);
        used += snprintf(text + used, len - used, " %d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d", civ, p.total, p.citizens,
                         p.wonders, p.future, p.peace, p.pollution, p.barbarians, p.conquest, p.landed, p.cities);
    }
    return used > 0 && (unsigned long)used < len;
}
