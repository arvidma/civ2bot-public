/*
 * The game instance's settings: civ2bot.cfg next to civ2.exe (config/civ2bot.cfg in the repository, copied there by
 * civ2ctl at every start). `key = value` lines, `#` starts a comment, keys are case-insensitive. The environment
 * variable CIV2BOT_CFG_<KEY> (upper case) overrides a key for one instance. Every key has its default in the file;
 * a missing file or key leaves the caller's default.
 */
#include <ctype.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <windows.h>
#include "civ2bot.h"

#define MAX_ENTRIES 32

static struct { char key[32], value[64]; } entries[MAX_ENTRIES];
static int count = -1;                      /* -1: not read yet */
static const char *status = "none";

static char *trim(char *s)
{
    char *end;

    while (isspace((unsigned char)*s))
        s++;
    end = s + strlen(s);
    while (end > s && isspace((unsigned char)end[-1]))
        *--end = 0;
    return s;
}

static void lower(char *s)
{
    for (; *s; s++)
        *s = (char)tolower((unsigned char)*s);
}

static void load(void)
{
    char path[MAX_PATH], line[256], *slash;
    FILE *f;

    count = 0;
    if (!GetModuleFileNameA(NULL, path, sizeof(path)))      /* the game's own directory, wherever it was started from */
        return;
    slash = strrchr(path, '\\');
    if (!slash || (size_t)(slash + 1 - path) + sizeof("civ2bot.cfg") > sizeof(path))
        return;
    strcpy(slash + 1, "civ2bot.cfg");
    f = fopen(path, "r");
    if (!f)
        return;
    status = "file";
    while (fgets(line, sizeof(line), f) && count < MAX_ENTRIES) {
        char *hash = strchr(line, '#'), *eq, *key, *value;

        if (hash)
            *hash = 0;
        eq = strchr(line, '=');
        if (!eq)
            continue;
        *eq = 0;
        key = trim(line);
        value = trim(eq + 1);
        if (!*key)
            continue;
        lower(key);
        snprintf(entries[count].key, sizeof(entries[count].key), "%s", key);
        snprintf(entries[count].value, sizeof(entries[count].value), "%s", value);
        count++;
    }
    fclose(f);
}

const char *civ2cfg_status(void)
{
    if (count < 0)
        load();
    return status;
}

const char *civ2cfg(const char *key)
{
    char name[64];
    const char *env;
    int i;

    if (count < 0)
        load();
    snprintf(name, sizeof(name), "CIV2BOT_CFG_%s", key);
    for (i = 0; name[i]; i++)
        name[i] = (char)toupper((unsigned char)name[i]);
    env = getenv(name);
    if (env && *env)
        return env;
    for (i = 0; i < count; i++)
        if (!strcmp(entries[i].key, key))
            return entries[i].value;
    return NULL;
}

int civ2cfg_on(const char *key, int dflt)
{
    const char *v = civ2cfg(key);

    if (!v || !*v)
        return dflt;
    return !(!_stricmp(v, "off") || !strcmp(v, "0") || !_stricmp(v, "no") || !_stricmp(v, "false"));
}

long civ2cfg_long(const char *key, long dflt)
{
    const char *v = civ2cfg(key);
    char *end;
    long n;

    if (!v || !*v)
        return dflt;
    n = strtol(v, &end, 10);
    return end == v ? dflt : n;
}
