/*
 * Dialog parameters: the values the game inserts into the GAME.TXT templates' placeholders (%STRING0..9, %NUMBER0..9).
 *
 * "Cordoba builds Temple." is the template "%STRING0 %STRING3 %STRING1." – for a bot the city and the build are what
 * matters, not the sentence. The game puts the values in two global tables before the dialog is loaded; we take a copy
 * of them when the dialog is created and hand out exactly the placeholders the section's template uses (read from
 * GAME.TXT in the game directory).
 *
 * The tables are global and keep their last contents, so a copy only belongs to the dialog it was taken for. The
 * snapshot is therefore kept with that dialog's own object, and a reader asking about another dialog - the one
 * underneath, or one that has since closed - is given nothing rather than the neighbour's words.
 *
 * The values are exactly what the dialog's text says – just split up.
 *
 * A people's name is no key: a tribe may be named blank, or like another. So the game's own setter of a %STRING slot
 * (SetStringText, 0x40FF60, reached through the thunk 0x401E29) is watched, and where the text it is handed is the
 * very name a people's getter returns - its leader, its plural or its adjective, from the civilization's own names
 * (0x64BCF8 + civ x 0xF2) or from the rules' leader table through the game's string pool - the slot is marked with
 * that people (its leader id, the rules' index the library's People carry). The text a player reads is the same; the
 * mark only says which of the peoples so named the game meant. A slot the game writes directly afterwards (strcpy)
 * keeps no stale mark: the mark is handed out only while the slot still holds that name's text.
 *
 * In a network game another seat's act reaches this seat as a packet with ready-made texts (the sender's names): the
 * receiver's dispatcher (0x511BA2, reached only through the thunk 0x4030C1) handles one packet a call - the head of
 * the receive queue at 0x631130 - and copies the texts into the slots itself, so the getters above never run. The
 * thunk is watched: while a packet is handled, its message id (+4) and fields a5 (+0x10) / a6 (+0x14) are held, and
 * where the message's sender put a people in a field (PACKET_PEOPLE), a slot whose text is that people's own name is
 * marked with it. A slot only ever gets a mark where its text shows that people: what the packet knows of a people
 * the text does not name (SABOTAGEONE's actor) is not handed out. Where the message carries no people at all, the
 * slot that names the actor is marked unknown ("PEOPLE0 ?"): never a guess from the text.
 */
#include <stdio.h>
#include <stdlib.h>
#include "civ2bot.h"

#define GAME_NUMBERS  0x0063CC30           /* int[6]; written by the game's SetNumber (0x421DA0) */
#define GAME_STRINGS  0x0063CC48           /* char[12][260], the templates use ten; written by SetStringText (0x40FF60) and by the game directly */
#define GAME_STRING_SIZE 260
#define NUMBER_SLOTS 6
#define SLOTS    10
#define TEXT_LEN 96

#define THUNK_SET_STRING 0x00401E29ul        /* cdecl (int slot, const char *text) -> SetStringText 0x40FF60 */
#define SET_STRING       0x0040FF60ul
#define THUNK_GET_STRING 0x00403387ul        /* cdecl const char *(int id): the game's string pool -> 0x428B0C */
#define GET_STRING       0x00428B0Cul
#define CIV_NAMES        0x0064BCF8ul        /* per civ 0xF2: +0x02 leader, +0x1A plural, +0x32 adjective */
#define CIV_NAMES_SIZE   0xF2ul
#define CIV_LEADER       0x0064C6A6ul        /* short: the civ's leader id (TCiv.Leader), per civ 0x594 */
#define CIV_SIZE         0x594ul
#define RULES_LEADERS    0x006554FCul        /* per leader 0x30: +6 leader, +8 plural, +0xA adjective (string ids) */
#define RULES_LEADER_SIZE 0x30ul
#define LEADERS          21
#define CIVS             8

#define THUNK_DISPATCH   0x004030C1ul        /* cdecl void (void): handles the receive queue's head packet */
#define DISPATCH         0x00511BA2ul
#define RECEIVE_QUEUE    0x00631130ul        /* packet *: +4 message id, +0x10 a5, +0x14 a6 */
#define GET_LEADER       0x00493B10ul        /* cdecl const char *(int civ): the civ's leader, plural, adjective */
#define GET_PLURAL       0x00493C7Dul
#define GET_ADJECTIVE    0x00493D13ul
#define PEOPLE_UNKNOWN   (-2)                /* the slot names the actor, and the packet says no more than the text */

static CRITICAL_SECTION lock;
static void (__cdecl *orig_set_string)(int slot, const char *text);
static const char *(__cdecl *get_string)(int id);
static int  slot_people[SLOTS];                             /* the leader id the slot's text names, -1 for none */
static char slot_named[SLOTS][TEXT_LEN];                    /* ... and that text, to see that the slot still holds it */
static int  snap_people[SLOTS];

/* The packet being handled (msg -1: none), and what each message's sender put where (L35 / L38, decoded at the
   send sites): the field that holds a people, or the slot that names one the packet does not carry. */
static struct packet { int msg, a5, a6; } packet = { -1, 0, 0 };
static void (__cdecl *orig_dispatch)(void);
static const char *(__cdecl *civ_name[3])(int civ);
static const struct packet_people {
    int msg;
    const char *section;
    int field;          /* 5: a5 holds the people, 6: a6, 0: none - `unknown_slot` names the actor */
    int unknown_slot;
} PACKET_PEOPLE[] = {
    { 27, "CITYCAPTURE",      5, -1 },      /* the city's new owner (captured, incited or dropped on) */
    { 28, "CITYWINALLY",      5, -1 },
    { 29, "CITYLOSEALLY",     5, -1 },
    { 30, "CITYCAPTURE2",     5, -1 },
    { 89, "SABOTAGEONE",      6, -1 },      /* a5 the building */
    { 90, "SABOTAGETWO",      5, -1 },
    { 85, "ENEMYEMBASSY",     0,  0 },
    { 86, "ENEMYINVESTIGATE", 0,  0 },
    { 87, "STEAL",            0,  0 },
    { 34, "DESERTED",         0,  2 },      /* a5 the unit */
    { 94, "CIVILWAR",         0,  2 },      /* an incite's first notice: a5 = a6 = 0, the inciter only in the text */
};
/* Not in the table (L39, static reading only): ABANDONWONDER, STILLWONDER1/2, LOSTWONDER, CANESCAPE and ESCAPE carry a
   wonder, this machine's civ or a local in their fields - no verified actor, so their slots are left unmarked. */
static int  snap_numbers[SLOTS];
static char snap_strings[SLOTS][TEXT_LEN];
static unsigned snap_used_strings, snap_used_numbers;       /* bitmasks: which placeholders the template uses */
static void *snap_owner;                                    /* the dialog the copy was taken for */

/* GAME.TXT sits next to civ2.exe; the working directory is not always the game directory (file dialogs change it). */
static const char *game_txt_path(void)
{
    static char path[MAX_PATH];

    if (!path[0]) {
        char *slash;
        GetModuleFileNameA(NULL, path, sizeof(path) - 16);
        slash = strrchr(path, '\\');
        strcpy(slash ? slash + 1 : path, "GAME.TXT");
    }
    return path;
}

/* Which placeholders does the section's template use? Reads GAME.TXT (working directory = game directory). */
static void template_usage(const char *section, unsigned *used_strings, unsigned *used_numbers)
{
    FILE *f = fopen(game_txt_path(), "rb");
    char line[512], header[64];
    int inside = 0;

    *used_strings = *used_numbers = 0;
    if (!f || !section || !section[0] || section[0] == '?')
        goto done;
    snprintf(header, sizeof(header), "@%s", section);
    while (fgets(line, sizeof(line), f)) {
        size_t n = strcspn(line, "\r\n");
        const char *p;

        line[n] = 0;
        /* "@NAME" starts a section; a directive in lower case belongs to it - "@width=...", "@options" before the
           option lines, "@checkbox", "@listbox", and GAME.TXT's own "@width-320" in PERHAPSSECRET0/1, which ended
           the section before its text and left the sweetener's advance (%STRING3) out */
        if (line[0] == '@' && !strchr(line, '=') && !(line[1] >= 'a' && line[1] <= 'z')) {
            if (inside)
                break;
            inside = !strcmp(line, header);
            continue;
        }
        if (!inside)
            continue;
        for (p = line; (p = strchr(p, '%')) != NULL; p++) {
            if (!strncmp(p, "%STRING", 7) && p[7] >= '0' && p[7] <= '9')
                *used_strings |= 1u << (p[7] - '0');
            else if (!strncmp(p, "%NUMBER", 7) && p[7] >= '0' && p[7] <= '9')
                *used_numbers |= 1u << (p[7] - '0');
        }
    }
done:
    if (f)
        fclose(f);
}

/* The leader id of the people whose name `text` is (the very pointer a name getter returns), else -1. */
static int people_of(const char *text)
{
    static const unsigned long names[3] = { 0x02, 0x1A, 0x32 }, ids[3] = { 6, 8, 10 };
    int civ, k;

    for (civ = 1; civ < CIVS; civ++) {
        unsigned long own = CIV_NAMES + (unsigned long)civ * CIV_NAMES_SIZE;
        const short *leader = (const short *)(CIV_LEADER + (unsigned long)civ * CIV_SIZE);
        int l;

        if (!civ2_readable(leader, 2))
            return -1;
        l = *leader;
        if (l < 0 || l >= LEADERS)
            continue;
        for (k = 0; k < 3; k++)
            if (text == (const char *)(own + names[k]))
                return l;
        for (k = 0; k < 3 && get_string; k++) {
            const short *id = (const short *)(RULES_LEADERS + (unsigned long)l * RULES_LEADER_SIZE + ids[k]);
            if (civ2_readable(id, 2) && *id >= 0 && get_string(*id) == text)
                return l;
        }
    }
    return -1;
}

static void __cdecl hook_set_string(int slot, const char *text)
{
    orig_set_string(slot, text);
    if (slot < 0 || slot >= SLOTS)
        return;
    EnterCriticalSection(&lock);
    slot_people[slot] = text ? people_of(text) : -1;
    slot_named[slot][0] = 0;
    if (slot_people[slot] >= 0)
        strncpy(slot_named[slot], (const char *)(GAME_STRINGS + slot * GAME_STRING_SIZE), TEXT_LEN - 1);
    LeaveCriticalSection(&lock);
}

/* The leader id of the civ (1..7), -1 for none. */
static int leader_of(int civ)
{
    const short *leader = (const short *)(CIV_LEADER + (unsigned long)civ * CIV_SIZE);

    if (civ < 1 || civ >= CIVS || !civ2_readable(leader, 2) || *leader < 0 || *leader >= LEADERS)
        return -1;
    return *leader;
}

/* The packet's marks for the dialog `section` opened while it is handled (snap_people), if the message is one the
   table knows and the dialog is its notice. */
static void packet_marks(const char *section, unsigned used)
{
    const struct packet_people *m = NULL;
    size_t k;
    int i, civ, leader;

    for (k = 0; k < sizeof(PACKET_PEOPLE) / sizeof(PACKET_PEOPLE[0]); k++)
        if (PACKET_PEOPLE[k].msg == packet.msg && section && !strcmp(section, PACKET_PEOPLE[k].section))
            m = &PACKET_PEOPLE[k];
    if (!m)
        return;
    if (!m->field) {
        if (m->unknown_slot >= 0 && (used >> m->unknown_slot & 1))
            snap_people[m->unknown_slot] = PEOPLE_UNKNOWN;
        return;
    }
    civ = m->field == 5 ? packet.a5 : packet.a6;
    if ((leader = leader_of(civ)) < 0 || !civ_name[0])
        return;
    for (i = 0; i < SLOTS; i++)
        for (k = 0; k < 3 && (used >> i & 1); k++) {
            const char *name = civ_name[k](civ);
            if (name && name[0] && civ2_readable(name, 1) && !strcmp(snap_strings[i], name))
                snap_people[i] = leader;
        }
}

/* The thunk to the network dispatcher: the head packet's message and fields held while it is handled (a dialog it
   opens may wait in a loop that handles the next packet: the outer one's are put back after). */
static void __cdecl hook_dispatch(void)
{
    struct packet outer = packet;
    const unsigned char *head = NULL;
    int i;

    EnterCriticalSection(&lock);
    if (civ2_readable((const void *)RECEIVE_QUEUE, 4))
        head = *(const unsigned char **)RECEIVE_QUEUE;
    if (head && civ2_readable(head, 0x18)) {
        packet.msg = *(const int *)(head + 4);
        packet.a5 = *(const int *)(head + 0x10);
        packet.a6 = *(const int *)(head + 0x14);
    } else
        packet.msg = -1;
    for (i = 0; i < SLOTS; i++)          /* the packet writes the slots itself: a getter's mark is no longer theirs */
        slot_people[i] = -1;
    LeaveCriticalSection(&lock);
    orig_dispatch();
    EnterCriticalSection(&lock);
    packet = outer;
    LeaveCriticalSection(&lock);
}

/* Called when a dialog is created: freeze the values that apply to that one. */
void dlgparams_snapshot(void *dialog, const char *section)
{
    unsigned us, un;
    int i;

    template_usage(section, &us, &un);
    EnterCriticalSection(&lock);
    snap_owner = dialog;
    memset(snap_numbers, 0, sizeof(snap_numbers));
    memset(snap_strings, 0, sizeof(snap_strings));
    for (i = 0; i < SLOTS; i++) {
        snap_people[i] = -1;
        const char *text = (const char *)(GAME_STRINGS + i * GAME_STRING_SIZE);
        if (i < NUMBER_SLOTS && civ2_readable((void *)(GAME_NUMBERS + i * 4), 4))
            snap_numbers[i] = *(int *)(GAME_NUMBERS + i * 4);
        if ((us >> i & 1) && civ2_readable(text, GAME_STRING_SIZE)) {
            size_t n = 0;
            while (n < TEXT_LEN - 1 && text[n]) {
                snap_strings[i][n] = text[n];
                n++;
            }
            if (slot_people[i] >= 0 && !strcmp(snap_strings[i], slot_named[i]))
                snap_people[i] = slot_people[i];
        }
    }
    if (packet.msg >= 0) {                   /* a notice another seat's act sent: the packet's marks, not the getters' */
        for (i = 0; i < SLOTS; i++)
            snap_people[i] = -1;
        packet_marks(section, us);
    }
    snap_used_strings = us;
    snap_used_numbers = un;
    LeaveCriticalSection(&lock);
}

/* That dialog's parameters: cb("STRING0", text) / cb("NUMBER0", "12"). Another dialog is given nothing. */
void dlgparams_emit(void *dialog, void (*cb)(void *ctx, const char *name, const char *value), void *ctx)
{
    char name[16], value[TEXT_LEN];
    int i;

    EnterCriticalSection(&lock);
    if (dialog != snap_owner) {
        LeaveCriticalSection(&lock);
        return;
    }
    for (i = 0; i < SLOTS; i++) {
        if (snap_used_strings >> i & 1) {
            snprintf(name, sizeof(name), "STRING%d", i);
            cb(ctx, name, snap_strings[i]);
            if (snap_people[i] != -1) {          /* "param PEOPLE0 5": the slot names that people; "?": unknown */
                snprintf(name, sizeof(name), "PEOPLE%d", i);
                if (snap_people[i] == PEOPLE_UNKNOWN)
                    strcpy(value, "?");
                else
                    snprintf(value, sizeof(value), "%d", snap_people[i]);
                cb(ctx, name, value);
            }
        }
        if (snap_used_numbers >> i & 1) {
            snprintf(name, sizeof(name), "NUMBER%d", i);
            snprintf(value, sizeof(value), "%d", snap_numbers[i]);
            cb(ctx, name, value);
        }
    }
    LeaveCriticalSection(&lock);
}

/* The thunk's jump, where it goes (0 where it is no jump: another build of the game). */
static unsigned long thunk_target(unsigned long thunk)
{
    const unsigned char *p = (const unsigned char *)thunk;
    DWORD rel;

    if (!civ2_readable(p, 5) || p[0] != 0xE9)
        return 0;
    memcpy(&rel, p + 1, 4);
    return thunk + 5 + rel;
}

/* Whether a known getter's entry is where it is in the build these addresses were read from (push ebp; mov ebp,esp;
   sub esp,8). */
static int is_function(unsigned long at)
{
    static const unsigned char prologue[6] = { 0x55, 0x8B, 0xEC, 0x83, 0xEC, 0x08 };

    return civ2_readable((const void *)at, sizeof(prologue)) && !memcmp((const void *)at, prologue, sizeof(prologue));
}

void dlgparams_install(void)
{
    int i;

    InitializeCriticalSection(&lock);
    for (i = 0; i < SLOTS; i++)
        slot_people[i] = snap_people[i] = -1;
    if (thunk_target(THUNK_DISPATCH) == DISPATCH && is_function(GET_LEADER) && is_function(GET_PLURAL)
            && is_function(GET_ADJECTIVE)) {
        civ_name[0] = (const char *(__cdecl *)(int))GET_LEADER;
        civ_name[1] = (const char *(__cdecl *)(int))GET_PLURAL;
        civ_name[2] = (const char *(__cdecl *)(int))GET_ADJECTIVE;
        orig_dispatch = (void (__cdecl *)(void))civ2_hook_thunk(THUNK_DISPATCH, (const void *)hook_dispatch);
    }
    /* only on the build whose sites are known: elsewhere the slots are simply not marked */
    if (thunk_target(THUNK_SET_STRING) != SET_STRING)
        return;
    if (thunk_target(THUNK_GET_STRING) == GET_STRING)
        get_string = (const char *(__cdecl *)(int))GET_STRING;
    orig_set_string = (void (__cdecl *)(int, const char *))civ2_hook_thunk(THUNK_SET_STRING, (const void *)hook_set_string);
}
