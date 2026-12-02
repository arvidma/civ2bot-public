/*
 * Dialog tracking. The game's dialogs are loaded from GAME.TXT (and others) by section name
 * (@MAINMENU, @NETWAITING ...) via Dlg_LoadPopup and shown modally with
 * Dlg_CreateAndWait. We hook both call thunks and keep a stack of active
 * dialogs, so that the client can ask WHICH dialog is shown instead of
 * guessing from timing or screen contents. The basis of the dialog API (Phase 4).
 *
 * Addresses: Civ2-UI-Additions, Civ2ProcImplF.inc.
 */
#include <windows.h>
#include <string.h>
#include "civ2bot.h"

#define THUNK_DLG_LOAD_POPUP      0x0040314D   /* thiscall (this, FileName, SectionName, ...) */
#define THUNK_DLG_CREATE_AND_WAIT 0x00401118   /* thiscall (this, Timeout) */
#define THUNK_DLG_CREATE_DIALOG   0x004026D5   /* thiscall (this) – passed by ALL dialogs */
#define MAX_DEPTH 8
#define NAME_LEN  48

static CRITICAL_SECTION lock;
static char     loaded[NAME_LEN];              /* most recently loaded section, not yet shown */
static char     stack[MAX_DEPTH][NAME_LEN];
static void    *selves[MAX_DEPTH];             /* TDialogWindow* per active dialog */
static int      depth;
static unsigned seq;
static volatile LONG waiting;                  /* >0: a WAIT* dialog is shown (network wait) */                           /* increases every time a dialog opens or closes */

static int created_alive(void);
static void *top_dialog(const char **name);

void *orig_load_popup;                         /* used from the asm below */
static int (__thiscall *orig_create_and_wait)(void *self, int timeout);
static void (__thiscall *orig_create_dialog)(void *self);
static void    *last_created;                  /* most recently created dialog (may be closed; see dialogs_top_window) */
static char     last_created_name[NAME_LEN];
static unsigned stamp;                         /* counts the pushes and creations: which came after which */
static unsigned pushed[MAX_DEPTH];             /* each stacked dialog's stamp when it was pushed */
static unsigned created_stamp;                 /* last_created's stamp when it was created */
static HWND     last_button;                   /* its first button, read while the dialog is alive */

void __cdecl dialogs_record_section(const char *section)
{
    EnterCriticalSection(&lock);
    strncpy(loaded, section ? section : "", NAME_LEN - 1);
    LeaveCriticalSection(&lock);
}

/* Saves the section name and continues to the original with untouched registers/stack. */
__attribute__((naked)) static void hook_load_popup(void)
{
    __asm__(
        "push %ecx\n"
        "pushl 12(%esp)\n"                     /* SectionName: [esp+8] before our pushes */
        "call _dialogs_record_section\n"
        "add $4, %esp\n"
        "pop %ecx\n"
        "jmp *_orig_load_popup\n");
}

/*
 * Some dialogs (text input, research choice, lists) are not shown via
 * Dlg_CreateAndWait but run their own modal loop after Dlg_CreateDialog.
 */
static void __thiscall hook_create_dialog(void *self)
{
    char section[NAME_LEN];

    EnterCriticalSection(&lock);
    last_created = self;
    created_stamp = ++stamp;
    last_button = NULL;
    strcpy(last_created_name, loaded[0] ? loaded : "?");
    seq++;
    /* Dialogs via Dlg_CreateAndWait have already moved the section name to the stack (and cleared `loaded`). */
    strcpy(section, loaded[0] ? loaded : depth > 0 && depth <= MAX_DEPTH ? stack[depth - 1] : "?");
    /* Taken: a later dialog built in code (no section loaded of its own) must not inherit this one's name. */
    loaded[0] = 0;
    LeaveCriticalSection(&lock);
    dlgparams_snapshot(self, section);
    orig_create_dialog(self);
}

static int __thiscall hook_create_and_wait(void *self, int timeout)
{
    int result, d;

    EnterCriticalSection(&lock);
    d = depth++;
    if (d < MAX_DEPTH)
{
        strcpy(stack[d], loaded[0] ? loaded : "?");   /* "?" = dialog built in code, not from a text file */
        selves[d] = self;
        pushed[d] = ++stamp;
    }
    loaded[0] = 0;
    seq++;
    LeaveCriticalSection(&lock);
    d = d < MAX_DEPTH && !strncmp(stack[d], "WAIT", 4);
    if (d)
        InterlockedIncrement(&waiting);

    result = orig_create_and_wait(self, timeout);

    if (d)
        InterlockedDecrement(&waiting);
    EnterCriticalSection(&lock);
    depth--;
    seq++;
    LeaveCriticalSection(&lock);
    return result;
}

/* The CreateAndWait stack's depth alone, for the game's own thread (its wait loop): no look at a dialog's windows. */
int dialogs_depth(void)
{
    return *(volatile int *)&depth;
}

unsigned dialogs_seq(void)
{
    return *(volatile unsigned *)&seq;
}

void dialogs_current(unsigned *s, int *d, char *name, size_t name_len)
{
    const char *name_of;

    EnterCriticalSection(&lock);
    *s = seq;
    *d = depth;
    top_dialog(&name_of);
    strncpy(name, name_of, name_len - 1);
    name[name_len - 1] = 0;
    LeaveCriticalSection(&lock);
}

/*
 * A dialog outside Dlg_CreateAndWait counts as active as long as its first button exists as a visible window.
 * The dialog object often lives on the stack of the function that shows it: once that returns, the memory is
 * reused and may hold anything - even a valid window handle. So the button is read from the object only until it
 * is found, and after that only the handle is checked; when the button is gone, the dialog is forgotten.
 */
/*
 * Whether the button `b` sits in the dialog's own window: its parent draws through the dialog's graphics object, the
 * first field of TDialogWindow (Civ2-UI-Additions, Civ2Types.pas), which the window keeps at GetWindowLong(hwnd, 0xC).
 * A dialog object that has gone (its memory on a stack since reused) can still name a live control of another window:
 * b1204 s1 t378 read a dialog "?" for 40 minutes whose buttons were the map window's two zoom buttons, so the map was
 * taken for a dialog, the game for waiting on a decision, and nothing was done.
 */
static int in_own_window(const void *dlg, HWND b)
{
    HWND owner = GetParent(b);
    DWORD gfx = civ2_rd32(dlg, 0);

    return owner && gfx && (DWORD)GetWindowLongA(owner, 0xC) == gfx;
}

static int created_alive(void)
{
    if (!last_created)
        return 0;
    if (!last_button) {
        const void *ctl = (void *)civ2_rd32(last_created, 0x274);      /* ButtonControls */
        HWND b = ctl ? (HWND)civ2_rd32(ctl, 0x1C) : NULL;
        DWORD pid = 0;
        if (!(b && IsWindow(b) && IsWindowVisible(b)))
            return 0;                                                  /* not built yet */
        GetWindowThreadProcessId(b, &pid);
        if (pid != GetCurrentProcessId() || !GetParent(b))
            return 0;                     /* a control always has a parent: anything else is stale memory */
        if (!in_own_window(last_created, b))
            return 0;                     /* a control of another window's: the map's zoom buttons (b1204 s1 t378) */
        last_button = b;
    }
    /* The object must still be the one that holds the button: once the function that showed it has returned, its
     * memory is reused while the button can linger for a moment, and reading the dialog then reads whatever the
     * memory holds - uninitialised fill, or pointers into the program's code. */
    {
        const void *ctl = (void *)civ2_rd32(last_created, 0x274);
        if (IsWindow(last_button) && IsWindowVisible(last_button) && ctl && (HWND)civ2_rd32(ctl, 0x1C) == last_button
            && in_own_window(last_created, last_button))
            return 1;
    }
    last_created = NULL;
    last_button = NULL;
    return 0;
}

/*
 * The topmost dialog standing (the lock held), and its section name into *name where asked: the CreateAndWait stack's
 * top - unless a dialog built through Dlg_CreateDialog after that top was pushed, and not the top itself, is still
 * alive: that one was opened over the stack and runs its own modal loop above it. (Made before the push it lies under
 * the top: not every CreateAndWait dialog passes the Dlg_CreateDialog thunk - lan_test's retire read its question as
 * an earlier HISTORY dialog until the order was kept.) b1216
 * s3 t571: Wildcat Valley's build list, opened under the host's standing CLIENTQUITWAIT, was never reported (the stack's
 * top always won), and the bot asked for it ~160 times in vain.
 */
static void *top_dialog(const char **name)
{
    void *top = depth > 0 && depth <= MAX_DEPTH ? selves[depth - 1] : NULL;

    if (last_created && (!top || (last_created != top && created_stamp > pushed[depth - 1])) && created_alive()) {
        if (name)
            *name = last_created_name;
        return last_created;
    }
    if (name)
        *name = top ? stack[depth - 1] : "-";
    return top;
}

void *dialogs_top_window(void)
{
    void *p;

    EnterCriticalSection(&lock);
    p = top_dialog(NULL);
    LeaveCriticalSection(&lock);
    return p;
}

/*
 * Which of the dialogs standing draws through the graphics object `gfx` (a window's GetWindowLong(hwnd, 0xC)): 2 the
 * topmost, the one DLGINFO describes; 1 one under it; 0 none - so a window is known as a dialog by what it is, not by
 * whatever controls the dialog record names.
 */
int dialogs_window_role(DWORD gfx)
{
    void *top;
    int i, role = 0;

    if (!gfx)
        return 0;
    EnterCriticalSection(&lock);
    top = top_dialog(NULL);
    if (top && civ2_rd32(top, 0) == gfx)
        role = 2;
    for (i = 0; !role && i < depth && i < MAX_DEPTH; i++)
        if (selves[i] && civ2_rd32(selves[i], 0) == gfx)
            role = 1;
    if (!role && depth > 0 && last_created && last_created != top && created_alive() && civ2_rd32(last_created, 0) == gfx)
        role = 1;
    LeaveCriticalSection(&lock);
    return role;
}

int dialogs_network_wait(void)
{
    return waiting > 0;
}

void dialogs_install(void)
{
    dlgparams_install();
    InitializeCriticalSection(&lock);
    orig_load_popup = civ2_hook_thunk(THUNK_DLG_LOAD_POPUP, hook_load_popup);
    orig_create_and_wait = civ2_hook_thunk(THUNK_DLG_CREATE_AND_WAIT, hook_create_and_wait);
    orig_create_dialog = civ2_hook_thunk(THUNK_DLG_CREATE_DIALOG, hook_create_dialog);
}
