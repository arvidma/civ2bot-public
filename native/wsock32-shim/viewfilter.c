/*
 * The trust boundary: what the bot server's READ hands out.
 *
 * The principle is that the API only gives what the GUI shows a human player. The boundary lives here, in the game
 * process, so that even a bot talking directly to the server is held to it:
 *
 *   - READ is accepted only within known areas (below); everything else is refused.
 *   - Units, cities, civilizations, map tiles and the game header are handed out as SANITISED COPIES: own records
 *     whole, foreign ones only as far as the map/advisors show them, the rest zeroed. The Python library reads the
 *     structures and simply sees a world in which the hidden does not exist.
 *   - CIV2BOT_DEBUG=1 in the game's environment switches the boundary off (development, fixture building, leak tests).
 *
 * The rules mirror civ2bot/view.py – change them in both places:
 *   foreign unit      visible if its visibility bit for us is set, it is not in a city (the city is drawn over it) and
 *                     it is on top of its stack; then: position, type, owner, veteran, damage, order, and whether
 *                     units stand below it (the map draws a stack with a second shield behind the first)
 *   foreign city      if the game has marked it as known to us AND the tile is explored: position, owner, name, last
 *                     seen size
 *   other civ         leader; with an embassy also treasury, research, number of advances, government, treaties
 *   map tile          explored: terrain and river; last seen improvements live in our own layer
 */
#include <stdlib.h>
#include "civ2bot.h"

#define GAME_ADDR      0x655AE8ul
#define GAME_SIZE      0x14Aul
#define GAME_HUMAN     0x1B
#define UNITS_ADDR     0x6560F0ul
#define UNIT_SIZE      0x20ul
#define MAX_UNITS      2048ul
#define CITIES_ADDR    0x64F340ul
#define CITY_SIZE      0x58ul
#define MAX_CITIES     256ul
#define CIVS_ADDR      0x64C6A0ul
#define CIV_SIZE       0x594ul
#define MAX_CIVS       8ul
#define MAP_HEADER     0x6D1160ul
#define MAP_DATA_PTR   0x636598ul
#define MAP_CIV_PTRS   0x6365C0ul
#define TILE_SIZE      6ul
#define STRING_POOL_PTR 0x63E4C8ul
#define STRING_POOL_LEN 0x8000ul
#define TREATY_EMBASSY 0x80
#define CITY_WALLS_BIT 8                           /* improvement 8 in the bitmask at +0x34 */
#define UNIT_SIGHT 1                               /* tiles from one of our units within which a city is watched */
#define CITY_SIGHT 2                               /* ... and from one of our cities, whose area overlaps its own */
#define CITY_WINDOW_CITY (0x6A91B8ul + 0x159Cul)   /* which city the city window shows */

/* Public, static areas: rules (Civilopedia), the city window's position on screen, geometry. */
static const struct { unsigned long addr, len; } PUBLIC[] = {
    { MAP_HEADER, 14 }, { MAP_DATA_PTR, 4 }, { MAP_CIV_PTRS, 32 }, { STRING_POOL_PTR, 4 },
    { 0x64B1B8, 0x14 * 62 },                 /* unit types */
    { 0x64C488, 0x08 * 67 },                 /* improvements and wonders */
    { 0x64BA28, 28 },                        /* the advance each wonder expires with (the Civilopedia's "Expires with") */
    { 0x627680, 0x10 * 100 },                /* advances */
    { 0x6554F8, 0x30 * 21 },                 /* leaders and the names of the peoples (Civilopedia, the foreign minister) */
    { 0x64BCC8, 0x16 },                      /* basic rules ("cosmic"): rows in the build box, road factor ... */
    { 0x6A91B8 + 0x159C, 4 },                /* which city the city window shows */
    { 0x6A9490, 200 * 24 + 4 },              /* the city window's hit areas */
    { 0x628370, 48 }, { 0x6283A0, 48 },      /* the city radius spiral (dx, dy) */
    { 0x63C800, 0x3C },                      /* the World window: its scale, the part of the world it draws, the
                                              * rectangle it draws in - what the panel shows (game-internals) */
};

int view_debug(void)
{
    static int cached = -1;

    if (cached < 0) {
        const char *env = getenv("CIV2BOT_DEBUG");
        cached = env && env[0] == '1';
    }
    return cached;
}

static int human(void)
{
    return *(const unsigned char *)(GAME_ADDR + GAME_HUMAN) & 7;
}

static int within(unsigned long addr, unsigned long len, unsigned long base, unsigned long size)
{
    return size && addr >= base && addr + len <= base + size && addr + len >= addr;
}

static unsigned long map_tiles(void)
{
    const short *hdr = (const short *)MAP_HEADER;
    long w = hdr[0], h = hdr[1];

    return w > 0 && h > 0 ? (unsigned long)(w / 2) * (unsigned long)h : 0;
}

static const unsigned char *tile_at(int x, int y)
{
    const short *hdr = (const short *)MAP_HEADER;
    const unsigned char *data = (const unsigned char *)civ2_rd32((void *)MAP_DATA_PTR, 0);
    unsigned long i;

    if (!data || x < 0 || y < 0 || x >= hdr[0] || y >= hdr[1])
        return NULL;
    i = ((unsigned long)y * (unsigned long)(hdr[0] / 2) + (unsigned long)(x / 2)) * TILE_SIZE;
    return civ2_readable(data + i, TILE_SIZE) ? data + i : NULL;
}

static int explored(int x, int y, int me)
{
    const unsigned char *t = tile_at(x, y);
    return t && (t[4] >> me & 1);
}

static int city_on(int x, int y)
{
    unsigned long i;

    for (i = 0; i < MAX_CITIES; i++) {
        const unsigned char *c = (const unsigned char *)(CITIES_ADDR + i * CITY_SIZE);
        if (*(const int *)(c + 0x54) && *(const short *)c == x && *(const short *)(c + 2) == y)
            return 1;
    }
    return 0;
}

/* Whether one of ours is near enough to be looking at the tile right now: a unit beside it, or a city whose own
 * area takes it in. What a player sees of a city that nobody watches is what they saw when they last looked. */
static int watched(int x, int y, int me)
{
    unsigned long i;

    for (i = 0; i < MAX_UNITS; i++) {
        const unsigned char *u = (const unsigned char *)(UNITS_ADDR + i * UNIT_SIZE);
        if (*(const int *)(u + 0x1A) && (signed char)u[7] == me
            && abs(*(const short *)u - x) <= UNIT_SIGHT * 2 && abs(*(const short *)(u + 2) - y) <= UNIT_SIGHT * 2)
            return 1;
    }
    for (i = 0; i < MAX_CITIES; i++) {
        const unsigned char *c = (const unsigned char *)(CITIES_ADDR + i * CITY_SIZE);
        if (*(const int *)(c + 0x54) && c[8] == me
            && abs(*(const short *)c - x) <= CITY_SIGHT * 2 && abs(*(const short *)(c + 2) - y) <= CITY_SIGHT * 2)
            return 1;
    }
    return 0;
}

/* Each sanitiser builds a whole record in `rec` from the real record `src`. */
static void clean_unit(const unsigned char *src, unsigned char *rec, int me)
{
    short x = *(const short *)src, y = *(const short *)(src + 2);

    if (!*(const int *)(src + 0x1A) || (signed char)src[7] == me) {
        memcpy(rec, src, UNIT_SIZE);
        return;
    }
    memset(rec, 0, UNIT_SIZE);
    if (!(src[9] >> me & 1) || *(const short *)(src + 0x16) >= 0 || city_on(x, y))
        return;                                   /* unseen, under another unit, or inside a city */
    memcpy(rec, src, 4);                          /* x, y */
    rec[4] = 0;
    rec[5] = src[5] & 0x20;                       /* attributes: only the veteran bit (0x2000) */
    rec[6] = src[6];                              /* type */
    rec[7] = src[7];                              /* owner */
    rec[9] = (unsigned char)(1u << me);           /* visible to us */
    rec[0x0A] = src[0x0A];                        /* damage (the health bar) */
    rec[0x0F] = src[0x0F];                        /* order (the letter on the shield) */
    rec[0x10] = 0xFF;                             /* home city: unknown */
    *(short *)(rec + 0x12) = -1;                  /* Go To target: unknown */
    *(short *)(rec + 0x14) = -1;
    *(short *)(rec + 0x16) = -1;                  /* the stacking is not handed out ... */
    *(short *)(rec + 0x18) = *(const short *)(src + 0x18) >= 0 ? -2 : -1;
                                                  /* ... but that it is a stack is: the doubled shield (-2) */
    *(int *)(rec + 0x1A) = 1;                     /* "record in use" – the game's serial number is not handed out */
}

static void clean_city(const unsigned char *src, unsigned char *rec, int me)
{
    if (!*(const int *)(src + 0x54) || src[8] == me) {
        memcpy(rec, src, CITY_SIZE);
        return;
    }
    memset(rec, 0, CITY_SIZE);
    if (!(src[0x0C] >> me & 1) || !explored(*(const short *)src, *(const short *)(src + 2), me))
        return;
    memcpy(rec, src, 4);                          /* x, y */
    rec[8] = src[8];                              /* owner */
    rec[0x0C] = (unsigned char)(1u << me);
    rec[0x0D + me] = src[0x0D + me];              /* the size when we last saw it */
    memcpy(rec + 0x20, src + 0x20, 16);           /* name */
    /* City Walls, and nothing else of what the city holds. The game draws walls around a walled city - but only
     * where the player is looking: walls that go up behind the fog are not seen until something of ours is near
     * enough again. So the bit is handed out only while the city is watched, and a client that looks away learns
     * nothing new about it. (Walls from the Great Wall are drawn too but are not in this bit; that wonder is
     * public in Wonders of the World, which is where it would have to come from.) */
    if (watched(*(const short *)src, *(const short *)(src + 2), me))
        rec[0x34 + CITY_WALLS_BIT / 8] = src[0x34 + CITY_WALLS_BIT / 8] & (1u << (CITY_WALLS_BIT % 8));
    *(int *)(rec + 0x54) = 1;
}

static void clean_civ(const unsigned char *src, unsigned char *rec, int index, int me)
{
    const unsigned char *mine = (const unsigned char *)(CIVS_ADDR + (unsigned long)me * CIV_SIZE);
    int relation = *(const int *)(mine + 0x20 + 4 * index);

    if (index == me) {
        memcpy(rec, src, CIV_SIZE);
        return;
    }
    memset(rec, 0, CIV_SIZE);
    memcpy(rec + 6, src + 6, 2);                  /* leader (the name appears in every contact) */
    if (relation & TREATY_EMBASSY) {              /* the intelligence report */
        memcpy(rec + 0x02, src + 0x02, 4);        /* treasury */
        memcpy(rec + 0x0A, src + 0x0A, 2);        /* researching */
        rec[0x10] = src[0x10];                    /* number of advances */
        rec[0x15] = src[0x15];                    /* government */
        memcpy(rec + 0x20, src + 0x20, 32);       /* treaties with everyone ("At WAR with ...") */
    }
}

/*
 * What the player last saw of a tile's terrain.
 *
 * The game draws a tile the player is not looking at exactly as it was when they last looked: an enemy's engineers
 * turning a swamp into plains behind the fog changes nothing on the screen until something of ours comes near
 * again. The game has nowhere to keep that - its per-civilization map layer is one byte a tile and every bit of it
 * is spoken for by the improvements - so it simply never repaints what nobody watches. The shim therefore keeps
 * the memory itself: the terrain of a watched tile is recorded as it is seen, and an unwatched tile is handed out
 * as it was recorded. A tile never yet handed out is recorded on the spot, which is the first time the player
 * could have seen it.
 */
static int view_read_locked(unsigned long addr, unsigned long len, unsigned char *out);

static unsigned short *seen_terrain;             /* RECORDED | the terrain byte; 0 = nothing recorded yet */
static unsigned long seen_tiles;
static unsigned long seen_map;                     /* the map these memories belong to: a new game starts afresh */
#define RECORDED 0x100u                            /* apart from the byte: a desert without river or flags is 0 */

static void forget_on_a_new_map(unsigned long map, unsigned long tiles)
{
    if (map == seen_map && tiles == seen_tiles)
        return;
    free(seen_terrain);
    seen_terrain = tiles ? calloc(tiles, sizeof *seen_terrain) : NULL;
    seen_tiles = seen_terrain ? tiles : 0;
    seen_map = map;
}

static unsigned char remembered(unsigned long index, unsigned char live, int watching)
{
    if (!seen_terrain || index >= seen_tiles)
        return live;
    if (watching || !seen_terrain[index])
        seen_terrain[index] = (unsigned short)(RECORDED | live);
    return (unsigned char)(seen_terrain[index] & 0xFFu);
}

static void clean_tile(const unsigned char *src, unsigned char *rec, int me)
{
    memset(rec, 0, TILE_SIZE);
    if (src[4] >> me & 1) {
        const unsigned char *data = (const unsigned char *)civ2_rd32((void *)MAP_DATA_PTR, 0);
        const short *hdr = (const short *)MAP_HEADER;
        unsigned long i = data && src >= data ? (unsigned long)(src - data) / TILE_SIZE : 0;
        int x = hdr[0] > 0 ? (int)((i % (unsigned long)(hdr[0] / 2)) * 2) : 0;
        int y = hdr[0] > 0 ? (int)(i / (unsigned long)(hdr[0] / 2)) : 0;
        rec[0] = remembered(i, src[0], watched(x + (y & 1), y, me));   /* terrain, river */
        rec[4] = (unsigned char)(1u << me);
    }
}

static void clean_game(const unsigned char *src, unsigned char *rec)
{
    static const struct { int off, len; } KEEP[] = {
        { 0x00, 2 },                          /* the custom rules the game was started with (Bloodlust ...) */
        { 0x10, 4 }, { 0x16, 2 }, { 0x1A, 2 }, { 0x1D, 1 }, { 0x20, 4 }, { 0x2E, 4 },
    };
    size_t i;

    memset(rec, 0, GAME_SIZE);
    for (i = 0; i < sizeof(KEEP) / sizeof(KEEP[0]); i++)
        memcpy(rec + KEEP[i].off, src + KEEP[i].off, (size_t)KEEP[i].len);
}

/* Copies the part of the sanitised records that falls within [addr, addr+len) to out. */
static void copy_records(unsigned long addr, unsigned long len, unsigned char *out, unsigned long base,
                         unsigned long size, int me, int kind)
{
    unsigned long first = (addr - base) / size, last = (addr + len - 1 - base) / size, i;
    unsigned char rec[CIV_SIZE];

    for (i = first; i <= last; i++) {
        const unsigned char *src = (const unsigned char *)(base + i * size);
        unsigned long lo = base + i * size, hi = lo + size;
        unsigned long from = lo > addr ? lo : addr, to = hi < addr + len ? hi : addr + len;

        if (kind == 0)      clean_unit(src, rec, me);
        else if (kind == 1) clean_city(src, rec, me);
        else if (kind == 2) clean_civ(src, rec, (int)i, me);
        else                clean_tile(src, rec, me);
        memcpy(out + (from - addr), rec + (from - lo), to - from);
    }
}

/* 1 = out filled with what the player may see; 0 = the area is not handed out. The caller has checked that it is readable. */
/*
 * One filtered read at a time. The memory of what each tile last showed is a table that is grown and thrown away
 * as the map changes, and two readers at once could free it under each other. There was always more than one
 * reader - a client per connection - and now the game's own thread reads here too (civ2_read_in_game).
 */
static CRITICAL_SECTION view_lock;

void view_install(void)
{
    InitializeCriticalSection(&view_lock);
}

int view_read(unsigned long addr, unsigned long len, unsigned char *out)
{
    int answer;

    EnterCriticalSection(&view_lock);
    answer = view_read_locked(addr, len, out);
    LeaveCriticalSection(&view_lock);
    return answer;
}

static int view_read_locked(unsigned long addr, unsigned long len, unsigned char *out)
{
    unsigned long map = civ2_rd32((void *)MAP_DATA_PTR, 0), tiles = map_tiles();
    unsigned long pool = civ2_rd32((void *)STRING_POOL_PTR, 0);
    int me = human();
    size_t i;

    if (view_debug()) {
        memcpy(out, (const void *)addr, len);
        return 1;
    }
    if (within(addr, len, GAME_ADDR, GAME_SIZE)) {
        unsigned char rec[GAME_SIZE];
        clean_game((const unsigned char *)GAME_ADDR, rec);
        memcpy(out, rec + (addr - GAME_ADDR), len);
        return 1;
    }
    if (within(addr, len, UNITS_ADDR, UNIT_SIZE * MAX_UNITS)) {
        copy_records(addr, len, out, UNITS_ADDR, UNIT_SIZE, me, 0);
        return 1;
    }
    if (within(addr, len, CITIES_ADDR, CITY_SIZE * MAX_CITIES)) {
        copy_records(addr, len, out, CITIES_ADDR, CITY_SIZE, me, 1);
        return 1;
    }
    if (within(addr, len, CIVS_ADDR, CIV_SIZE * MAX_CIVS)) {
        copy_records(addr, len, out, CIVS_ADDR, CIV_SIZE, me, 2);
        return 1;
    }
    if (map && within(addr, len, map, tiles * TILE_SIZE)) {
        forget_on_a_new_map(map, tiles);
        copy_records(addr, len, out, map, TILE_SIZE, me, 3);
        return 1;
    }
    for (i = 0; i < MAX_CIVS; i++) {              /* last seen improvements: only our own layer */
        unsigned long layer = civ2_rd32((void *)MAP_CIV_PTRS, 4 * i);
        if (layer && within(addr, len, layer, tiles)) {
            if ((int)i == me)
                memcpy(out, (const void *)addr, len);
            else
                memset(out, 0, len);
            return 1;
        }
    }
    if (pool && within(addr, len, pool, STRING_POOL_LEN)) {
        memcpy(out, (const void *)addr, len);
        return 1;
    }
    if (within(addr, len, CITY_GLOBALS_ADDR, CITY_GLOBALS_SIZE)) {
        /* The city window's Happiness Analysis. The scratch structure itself also holds foreign cities, so the answer
         * comes from the copy the shim keeps of our own (cityglobals.c) - and only while the city window shows that
         * very city, which is when a player has the rows in front of them. */
        unsigned char rec[CITY_GLOBALS_SIZE];
        int shown = *(const int *)CITY_WINDOW_CITY;
        if (!cityglobals_copy(shown, rec))
            return 0;
        memcpy(out, rec + (addr - CITY_GLOBALS_ADDR), len);
        return 1;
    }
    for (i = 0; i < sizeof(PUBLIC) / sizeof(PUBLIC[0]); i++)
        if (within(addr, len, PUBLIC[i].addr, PUBLIC[i].len)) {
            memcpy(out, (const void *)addr, len);
            return 1;
        }
    return 0;
}
