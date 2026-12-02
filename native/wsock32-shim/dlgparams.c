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

static CRITICAL_SECTION lock;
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
        const char *text = (const char *)(GAME_STRINGS + i * GAME_STRING_SIZE);
        if (i < NUMBER_SLOTS && civ2_readable((void *)(GAME_NUMBERS + i * 4), 4))
            snap_numbers[i] = *(int *)(GAME_NUMBERS + i * 4);
        if ((us >> i & 1) && civ2_readable(text, GAME_STRING_SIZE)) {
            size_t n = 0;
            while (n < TEXT_LEN - 1 && text[n]) {
                snap_strings[i][n] = text[n];
                n++;
            }
        }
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
        }
        if (snap_used_numbers >> i & 1) {
            snprintf(name, sizeof(name), "NUMBER%d", i);
            snprintf(value, sizeof(value), "%d", snap_numbers[i]);
            cb(ctx, name, value);
        }
    }
    LeaveCriticalSection(&lock);
}

void dlgparams_install(void)
{
    InitializeCriticalSection(&lock);
}
