/*
 * Bot server: a thin primitive layer in the game process. All interpretation of the
 * game's data structures is done by the client (python/civ2bot).
 *
 * Line-based text protocol over TCP (port CIV2BOT_PORT, default 4950):
 *   PING                 → OK civ2bot <version> pid=<pid> <patch status> clients=<n>   (n: connections open, this one
 *                          included - a seat's referee and its bot make two)
 *   READ <hexaddr> <len> → OK <hexdata>          (len decimal, max 64 KiB)
 *   DIALOG               → OK <seq> <depth> <section>   active modal dialog ("-" = none, "?" = built in code);
 *                          seq increases every time a dialog opens or closes
 *   DLGINFO              → OK <n>, followed by n lines "<key> <value>": what the player sees in the active
 *                          dialog – section, title, flags, selected, text*, item* (index hwnd text),
 *                          button* (no stdtype hwnd text), checkbox* (no hwnd checked), edit (hwnd text)
 *   CLICK <hwnd> [x y [wait]] → OK [1|0]  left click in one of the game's windows/controls (default: the centre); with
 *                          `wait` (ms) the reply comes once the game has handled the click (1), or after wait ms (0)
 *   DBLCLICK <hwnd> [x y]
 *   SCROLLBAR <hwnd>     → OK <position> <min> <max>   the position of a scrollbar/slider
 *   SCROLL <hwnd> <position> → OK   drags the thumb to a position (WM_H/VSCROLL SB_THUMBPOSITION to the owner,
 *                          the same message as when a player drags the slider)
 *   TEXT <text>          → OK   types text (WM_CHAR) into the focused window
 *   TEXTIN <hwnd> [text] → OK   the same, only where that window, one inside it or the dialog around it (not the
 *                          main window) has the focus - else ERR, and
 *                          nothing typed: a line meant for a field must never reach the map as orders (1.2);
 *                          without text, only the answer whether it has the focus
 *   PIXEL <hwnd> <x> <y> → OK <rrggbb>: the colour on screen at a point of a visible window (client coordinates) -
 *                          what the player sees there; the game draws some buttons into its pictures
 *   SCREENTEXT <hwnd>    → OK <n>, followed by n lines "<x> <y> <w> <h> <rgb hex> <text>": all text currently
 *                          drawn in the window/control (client coordinates) and the colour it is drawn in –
 *                          what the player can read there, and how it looks
 *   MAPXY <x> <y>        → OK <hwnd> <wx> <wy> <cw> <ch> <visible> <vw> <vh>   the map tile's position in the map window
 *                          (client coordinates of the tile's top left corner, tile size, 1 if its centre is in view,
 *                          the size of the view)
 *   DRAG <hwnd> <x1> <y1> <x2> <y2> → OK <held> <how>   waits for the map to take a press (3 s at most), holds Shift
 *                          and the left button down at (x1, y1) until the cursor shows Go To (2 s at most), drags to
 *                          (x2, y2), releases (the GUI's Go To to an arbitrary tile: hold on the unit, drag to the
 *                          target); held 1 when the Go To cursor came, 0 when the press stayed a click; <how> the
 *                          press's gates, wait and second press (cmd_drag)
 *   INPUT                → OK <foreground> <active> <focus> <capture> <flags hex> <lbutton> <gate hex>   the game
 *                          thread's input state (GetGUIThreadInfo: GUI_INMENUMODE, GUI_INMOVESIZE... in flags), whether
 *                          the system holds the left button down - a diagnostic of the gesture: a game process could
 *                          stop taking dragged Go To for good (timerdll's race, civ2patch.c timerfix) - and the map's
 *                          gates that drop a press or key now (map_press_gate; ff where the exe is not the known one)
 *   AUTH <token>         → OK   required first on every connection when CIV2BOT_TOKEN is set in the game's environment.
 *                          CIV2BOT_REFEREE names a second token: a connection that gives it may save and load in a
 *                          network game, where an ordinary one may not - the checkpoints are the referee's business,
 *                          and a bot with the file dialog in hand could overwrite them
 *   SCORE                → OK <turn> <scenario 0|1> <n> and n groups "civ,total,citizens,wonders,future,peace,pollution,
 *                          barbarians,conquest,landed,cities": every living civilization's score as the game reckons
 *                          it, and the cities it holds (score.c; cities since 1.5). Only for CIV2BOT_REFEREE's token or with CIV2BOT_DEBUG=1: no player sees it
 *   GAMEDIR              → OK <path>   the directory civ2.exe was started from; a file dialog's own folder drifts
 *                          as files are opened, so a name is only unambiguous under this one
 *   THREADS              → OK <n> + n lines "<tid> <module+offset at its instruction pointer>;<return addresses on
 *                          its stack that fall in a module>": where each of the game's threads stands - for a game
 *                          that has stopped reading its network, without a debugger (none can attach in its container)
 *   NETSTAT              → OK <peers> <quiet ms> <unread>   how the game's own network is doing: peer connections
 *                          open, how long since anything came in (0 = nothing ever has), and bytes arrived that the
 *                          game has not read (a game that stops reading is stuck, whatever it shows). A seat whose
 *                          game has died is not announced to the others, so this is what tells a referee one is gone
 *   CHANGES              → OK <n>    how many changes a player would notice the game has made (windows made, gone,
 *                          shown, hidden or retitled, dialogs up or down, the turn, whose move); ERR while not
 *                          counted (the CPU fix not installed: then ask again and again as before)       (1.1)
 *   WAIT <n> <ms>        → OK <n'>   answers once the count is no longer n, or after ms (at most 30 000): a client
 *                          waits for the game instead of asking it; n' = n means nothing happened         (1.1)
 *   IDLE                 → OK <ms>   how long the game has been in its wait loop; 0 = the game is working (do not read now)
 *   CHECKED <hwnd>       → OK 0|1   is the checkbox checked (the tick that is visible)
 *   SELECTED <hwnd>      → OK <n>   selected choice in the radio button's group (0 = first)
 *   WINTEXT <hwnd>       → OK <text>   the whole text of a text field; line break = 0x1E
 *   MENU                 → OK <n>, followed by n lines: <depth> <id hex> <flags> <text>
 *                          the main window's menu bar as the player sees it; flags: G=greyed,
 *                          C=checked, P=submenu, S=separator, -=none
 *   COMMAND <id hex>     → OK   posts WM_COMMAND for a menu item (the same path as a click in the menu);
 *                          refused if the item is greyed or does not exist
 *   KEY <vk-code hex>    → OK   posts WM_KEYDOWN/WM_KEYUP to the window with keyboard focus
 *                          (the same path as a real keystroke, without X/xdotool)
 *   WINDOWS              → OK <n>, followed by n lines: <hwnd> <parent> <class> <x> <y> <w> <h> <title>
 *                          (the process's visible windows incl. children; the same thing that is on screen)
 *   WINDOWS ROLES        → the same with each window's role before its title: map, status, world, city, dialog (the
 *                          topmost dialog, the one DLGINFO describes), dialog-below, or "-" - known by the graphics
 *                          object the window draws through (window_role)                                       (1.6)
 *   QUIT                 → closes the connection
 * Errors are answered with "ERR <text>"; "ERR gone: ..." when the window asked about has left the screen since the
 * client looked (a dialog closing). Several clients at once (one thread per connection).
 *
 * Reads are done from the server thread without synchronisation against the game's thread; a
 * snapshot can thus be inconsistent if the game is writing at the same time.
 */
#include <winsock2.h>
#include <windows.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "civ2bot.h"

/* 1.5: SCORE gives each civilization's cities. 1.4: SCORE, for the referee. 1.0: IDLE says how long the game has been resting rather than nought; reads are made by the game's own thread;
 * SCREENTEXT carries the colour; GAMEDIR, NETSTAT. A client that waits for the game to rest must know whether the
 * shim it is talking to can say so (see Civ2Client.settled). */
#define BOT_VERSION   "1.6"
#define DEFAULT_PORT  4950
#define MAX_READ      (1u << 16)      /* 64 KB per call: keeps every reply small and cheap */
#define IN_GAME_READ_MS 40            /* how long a read waits for the game's own thread before taking it itself */
#define LINE_MAX_LEN  256
#define MAX_CLIENTS    16
#define WINTEXT_MAX         16384
#define CTRL_INNER          0x04     /* control object → inner object */
#define CTRL_INNER_CHECKED  0x30     /* inner object: checkbox checked */
#define CTRL_INNER_SELECTED 0x40     /* inner object (shared by the group): selected radio button */
#define DRAG_HOLD_MS   400      /* without Shift, the game switches to the Go To cursor only after a hold (its timer) */
#define DRAG_HOLD_MAX_MS 2000   /* how long the hand holds on, at most, waiting for the Go To cursor */
#define DRAG_POLL_MS   10
#define GOTO_CURSOR    510      /* the map's Go To cursor (a cursor resource of civ2.exe), shown once the hold is taken */
#define MAP_HELD_WINDOW 0x00624F58  /* the map window whose press holds a unit (-1 none): the press sets it */
#define MAP_STATES     0x0066CB00   /* each map window's state (stride MAP_STATE_STRIDE); MAP_GOTO_STATE shows cursor 510 */
#define MAP_STATE_STRIDE 0x3F0
#define MAP_WINDOWS_MAX 8
#define MAP_GOTO_STATE 0x1FE
#define DRAG_STEPS     5
#define DRAG_STEP_MS   40
#define DRAG_GATE_MAX_MS 3000   /* how long the hand waits in all, at most, for the map to take a press (map_press_gate) */
#define MAP_MODAL      0x0062EDF8   /* nonzero: the map's press returns at once (a modal of the game's own is up) */
#define GAME_KIND      0x00655B02   /* TGame+0x1A (byte): nonzero in a multiplayer game ... */
#define MAP_HANDLING   0x006AD8D4   /* ... where a map press, release or key is dropped while another one's handler runs */
#define MOVE_PIECES    0x006D1DA8   /* 1 = Move Pieces; in View Pieces the press starts nothing */
#define MAP_BUSY_A     0x202        /* the first map window's states in which the press returns at once */
#define MAP_BUSY_B     0x203

#define readable civ2_readable
#define rd32 civ2_rd32

static volatile LONG clients;                /* connections open: client_thread counts them */

static int send_all(SOCKET s, const char *buf, int len)
{
    while (len > 0) {
        int n = send(s, buf, len, 0);
        if (n <= 0)
            return 0;
        buf += n;
        len -= n;
    }
    return 1;
}

/* One send for the text and its newline: sent in two, the second waited for the first's acknowledgement (Nagle) and the
 * client's kernel delayed that - 40 ms on every reply (TCP_NODELAY is set as well, in client_thread). */
static int reply(SOCKET s, const char *text)
{
    size_t n = strlen(text);
    char small[1024];
    char *buf = n + 1 <= sizeof(small) ? small : malloc(n + 1);
    int ok;

    if (!buf)
        return send_all(s, text, (int)n) && send_all(s, "\n", 1);
    memcpy(buf, text, n);
    buf[n] = '\n';
    ok = send_all(s, buf, (int)(n + 1));
    if (buf != small)
        free(buf);
    return ok;
}

static int cmd_read(SOCKET s, const char *args)
{
    static const char hex[] = "0123456789abcdef";
    unsigned long addr, len, i;
    unsigned char *data;
    char *out;
    int ok;

    if (sscanf(args, "%lx %lu", &addr, &len) != 2 || len == 0 || len > MAX_READ)
        return reply(s, "ERR usage: READ <hexaddr> <len 1..65536>");
    if (!readable((void *)addr, len))
        return reply(s, "ERR unreadable memory");
    out = malloc(3 + len * 2 + 1);
    data = malloc(len);
    if (!out || !data) {
        free(out);
        free(data);
        return reply(s, "ERR out of memory");
    }
    /* The game's own thread makes the copy where it can: a read taken while the game is halfway through writing a
     * record is a state that never existed. -1 means it did not come in time, and then reading from this thread is
     * still better than refusing - it is what always used to happen. */
    ok = civ2_read_in_game(addr, len, data, IN_GAME_READ_MS);
    if (ok < 0)
        ok = view_read(addr, len, data);
    if (!ok) {                                        /* sanitised copy; see viewfilter.c */
        free(out);
        free(data);
        return reply(s, "ERR not visible to the player (set CIV2BOT_DEBUG=1 for raw memory)");
    }
    memcpy(out, "OK ", 3);
    for (i = 0; i < len; i++) {
        unsigned char b = data[i];
        out[3 + i * 2] = hex[b >> 4];
        out[4 + i * 2] = hex[b & 15];
    }
    out[3 + len * 2] = '\n';
    ok = send_all(s, out, (int)(3 + len * 2 + 1));
    free(out);
    free(data);
    return ok;
}

struct winlist {
    char *buf;
    size_t used, cap;
    int count;
    int roles;                         /* WINDOWS ROLES: each window's role before its title */
};

static void wl_add(struct winlist *wl, const char *fmt, ...)
{
    va_list ap;
    int n;

    if (wl->used + 700 > wl->cap) {
        char *nb = realloc(wl->buf, wl->cap * 2);
        if (!nb)
            return;
        wl->buf = nb;
        wl->cap *= 2;
    }
    va_start(ap, fmt);
    n = vsnprintf(wl->buf + wl->used, 690, fmt, ap);
    va_end(ap);
    if (n > 689)
        n = 689;
    wl->used += n;
    wl->buf[wl->used++] = '\n';
    wl->count++;
}

/* Text fields keep their contents in the control, not in the window's title: those are asked with WM_GETTEXT. */
static int is_text_field(const char *cls)
{
    return !_stricmp(cls, "Edit") || !_strnicmp(cls, "ComboBox", 8) || !_stricmp(cls, "MSEditBoxClass")
        || !_strnicmp(cls, "RichEdit", 8);
}

/* A window the player can see: ours, alive and drawn. A hidden window holds text and controls of its own - the
 * dialog that was up a moment ago keeps everything it had - but none of it is on the screen, so none of it is the
 * player's to read. `usable` adds what a click needs: a greyed control refuses the player too. */
/* A window that has left the screen between a client's look and its request - a dialog closing - is answered so, apart
 * from a malformed request, so that the client can look again rather than take it for a mistake of its own. */
#define GONE "ERR gone: the window is no longer on screen"

static int on_screen(HWND hwnd)
{
    DWORD pid = 0;

    if (!IsWindow(hwnd) || !IsWindowVisible(hwnd))
        return 0;
    GetWindowThreadProcessId(hwnd, &pid);
    return pid == GetCurrentProcessId();
}

static int usable(HWND hwnd)
{
    return on_screen(hwnd) && IsWindowEnabled(hwnd);
}

/* A password field draws asterisks, and asterisks are all that is on the screen to read. WM_GETTEXT would hand out
 * what was typed, so a field that hides its contents hands out nothing. */
static int is_secret(HWND hwnd)
{
    char cls[64] = "";

    GetClassNameA(hwnd, cls, sizeof(cls));
    return !_stricmp(cls, "Edit") && (GetWindowLongA(hwnd, GWL_STYLE) & ES_PASSWORD) != 0;
}

/* One line per window. The title is read with InternalGetWindowText: it takes the text the window keeps, without
 * sending WM_GETTEXT into the game's GUI thread - a synchronous round trip per window that made WINDOWS cost
 * 20-130 ms, more while the game was busy. Text fields are the exception (is_text_field). */
/* The game's windows draw through a graphics object kept at GetWindowLong(hwnd, 0xC) (Civ2-UI-Additions, Civ2Types.pas:
 * "WindowProc2 - GetWindowLongA(hWnd, 0xC)"). The map, the status panel, the world panel and the city window draw
 * through objects at fixed places in the game's data, and a dialog through the object its TDialogWindow names first:
 * so each is known by what it is, not by elimination. */
#define GFX_MAP     0x0066C7A8u        /* TMapWindows[0] */
#define GFX_STATUS  0x006ABC68u        /* the status panel */
#define GFX_WORLD   0x0063C818u        /* the world panel */
#define GFX_CITY    0x006A91B8u        /* TCityWindow */

static const char *window_role(HWND hwnd, const char *cls)
{
    DWORD gfx;

    if (strcmp(cls, "MSWindowClass"))
        return "-";
    gfx = (DWORD)GetWindowLongA(hwnd, 0xC);
    switch (gfx) {
    case 0:          return "-";
    case GFX_MAP:    return "map";
    case GFX_STATUS: return "status";
    case GFX_WORLD:  return "world";
    case GFX_CITY:   return "city";
    }
    switch (dialogs_window_role(gfx)) {
    case 2:  return "dialog";
    case 1:  return "dialog-below";
    }
    return "-";
}

static void add_window_line(struct winlist *wl, HWND hwnd)
{
    char cls[64] = "", title[128] = "", *p;
    WCHAR wtitle[128];
    RECT r;
    int n;

    GetClassNameA(hwnd, cls, sizeof(cls));
    if (is_text_field(cls) && !is_secret(hwnd))
        /* WM_GETTEXT with timeout: the game's thread may be busy (AI turn) */
        SendMessageTimeoutA(hwnd, WM_GETTEXT, sizeof(title), (LPARAM)title, SMTO_ABORTIFHUNG, 200, NULL);
    else if (InternalGetWindowText(hwnd, wtitle, sizeof(wtitle) / sizeof(wtitle[0])) > 0)
        WideCharToMultiByte(CP_ACP, 0, wtitle, -1, title, sizeof(title), NULL, NULL);
    for (p = title; *p; p++)
        if (*p == '\n' || *p == '\r')
            *p = ' ';
    for (p = cls; *p; p++)
        if (*p == ' ')
            *p = '_';
    GetWindowRect(hwnd, &r);
    if (wl->used + 320 > wl->cap) {
        char *nb = realloc(wl->buf, wl->cap * 2);
        if (!nb)
            return;
        wl->buf = nb;
        wl->cap *= 2;
    }
    if (wl->roles)
        n = snprintf(wl->buf + wl->used, 320, "%lx %lx %s %ld %ld %ld %ld %s %s\n",
                     (unsigned long)hwnd, (unsigned long)GetParent(hwnd), cls,
                     r.left, r.top, r.right - r.left, r.bottom - r.top, window_role(hwnd, cls), title);
    else
        n = snprintf(wl->buf + wl->used, 320, "%lx %lx %s %ld %ld %ld %ld %s\n",
                     (unsigned long)hwnd, (unsigned long)GetParent(hwnd), cls,
                     r.left, r.top, r.right - r.left, r.bottom - r.top, title);
    wl->used += n;
    wl->count++;
}

/* EnumChildWindows already walks every descendant, so this callback does not recurse. */
static BOOL CALLBACK add_child(HWND hwnd, LPARAM lp)
{
    if (IsWindowVisible(hwnd))
        add_window_line((struct winlist *)lp, hwnd);
    return TRUE;
}

static BOOL CALLBACK add_window(HWND hwnd, LPARAM lp)
{
    DWORD pid = 0;

    GetWindowThreadProcessId(hwnd, &pid);
    if (pid != GetCurrentProcessId() || !IsWindowVisible(hwnd))
        return TRUE;
    /* A synchronisation point: WM_NULL returns once the game's thread has handled what was sent to it before (the
     * clicks and keys of the previous commands), so the listing shows their result. One per top-level window, not
     * one per window. */
    SendMessageTimeoutA(hwnd, WM_NULL, 0, 0, SMTO_ABORTIFHUNG, 200, NULL);
    add_window_line((struct winlist *)lp, hwnd);
    EnumChildWindows(hwnd, add_child, lp);
    return TRUE;
}

static int cmd_windows(SOCKET s, int roles)
{
    struct winlist wl = { malloc(4096), 0, 4096, 0, roles };
    char head[32];
    int ok;

    if (!wl.buf)
        return reply(s, "ERR out of memory");
    EnumWindows(add_window, (LPARAM)&wl);
    snprintf(head, sizeof(head), "OK %d", wl.count);
    ok = reply(s, head) && send_all(s, wl.buf, (int)wl.used);
    free(wl.buf);
    return ok;
}

/* Where each of the game's threads stands: the module and offset of its instruction pointer, and the return addresses
 * on its stack that fall in a module (a poor man's backtrace) - each thread suspended for the read and resumed. For
 * finding out why a game stops reading its network (the campaign's "deaf" clients) without a debugger, which cannot
 * attach in the game's container. */
#include <tlhelp32.h>

static int where_in_modules(void *addr, char *out, size_t len)
{
    HMODULE mod = NULL;
    char path[MAX_PATH] = "";
    const char *base;

    if ((unsigned long)addr < 0x10000ul)                      /* a small number is no address; NULL would name the exe */
        return 0;
    if (!GetModuleHandleExA(GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS | GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT,
                            (LPCSTR)addr, &mod) || (char *)addr < (char *)mod
        || (char *)addr - (char *)mod > 0x4000000 || !GetModuleFileNameA(mod, path, sizeof(path)))
        return 0;
    base = strrchr(path, '\\');
    base = base ? base + 1 : path;
    snprintf(out, len, "%s+%lx", base, (unsigned long)((char *)addr - (char *)mod));
    return 1;
}

/* THREADS: how deep each thread's stack is searched for return addresses. The game thread's own frames lie under
 * the wait loop's (civ2.exe+1bbb97) and the network shim's: 64 dwords and 8 addresses never reached the caller of
 * the loop that holds a stalled host (b695 t250's dump), the turn loop (0x48A416) or a wait nested below it. */
#define THREAD_SCAN   4096
#define THREAD_FRAMES 32

static int cmd_threads(SOCKET s)
{
    HANDLE snap = CreateToolhelp32Snapshot(TH32CS_SNAPTHREAD, 0);
    THREADENTRY32 te;
    char *buf = malloc(65536), head[32];
    int used = 0, count = 0, ok;
    DWORD me = GetCurrentThreadId(), pid = GetCurrentProcessId();

    if (snap == INVALID_HANDLE_VALUE || !buf) {
        free(buf);
        if (snap != INVALID_HANDLE_VALUE)
            CloseHandle(snap);
        return reply(s, "ERR the threads could not be listed");
    }
    te.dwSize = sizeof(te);
    if (Thread32First(snap, &te)) {
        do {
            HANDLE h;
            char where[160] = "?", frames[THREAD_FRAMES * 40] = "";
            if (te.th32OwnerProcessID != pid)
                continue;
            if (te.th32ThreadID == me) {
                snprintf(where, sizeof(where), "(the bot server, this one)");
            } else if ((h = OpenThread(THREAD_GET_CONTEXT | THREAD_SUSPEND_RESUME | THREAD_QUERY_INFORMATION,
                                       FALSE, te.th32ThreadID)) != NULL) {
                if (SuspendThread(h) != (DWORD)-1) {
                    CONTEXT ctx;
                    memset(&ctx, 0, sizeof(ctx));
                    ctx.ContextFlags = CONTEXT_CONTROL;
                    if (GetThreadContext(h, &ctx)) {
                        unsigned long *sp = (unsigned long *)ctx.Esp;
                        int i, n = 0;
                        if (!where_in_modules((void *)ctx.Eip, where, sizeof(where)))
                            snprintf(where, sizeof(where), "%lx", (unsigned long)ctx.Eip);
                        for (i = 0; i < THREAD_SCAN && n < THREAD_FRAMES && !IsBadReadPtr(sp + i, sizeof(*sp)); i++) {
                            char at[80];
                            if (where_in_modules((void *)sp[i], at, sizeof(at))) {
                                size_t have = strlen(frames);
                                snprintf(frames + have, sizeof(frames) - have, " %s", at);
                                n++;
                            }
                        }
                    }
                    ResumeThread(h);
                }
                CloseHandle(h);
            }
            used += snprintf(buf + used, 65536 - used, "%lu %s;%s\n", (unsigned long)te.th32ThreadID, where, frames);
            count++;
        } while (used < 65536 - 2048 && Thread32Next(snap, &te));
    }
    CloseHandle(snap);
    snprintf(head, sizeof(head), "OK %d", count);
    ok = reply(s, head) && send_all(s, buf, used);
    free(buf);
    return ok;
}

/* --- dialog contents (TDialogWindow, layout per Civ2-UI-Additions Civ2Types.pas) --- */
#define DLG_NUM_LIST_ITEMS   0x2C
#define DLG_NUM_BUTTONS_STD  0x30
#define DLG_NUM_BUTTONS      0x34
#define DLG_SELECTED_LBITEM   0x220
#define DLG_FIRST_LBITEM      0x228
#define DLG_FLAGS            0x3C
#define DLG_SELECTED_ITEM    0xD8
#define DLG_TITLE            0x134
#define DLG_FIRST_TEXT_LINE  0x230
#define DLG_FIRST_LIST_ITEM  0x234
#define DLG_CHECKBOX_CTRLS   0x26C
#define DLG_EDIT_CTRLS       0x270
#define DLG_BUTTON_CTRLS     0x274
#define DLG_LISTITEM_CTRLS   0x280
#define DLG_BUTTON_TEXTS     0x294
#define DLG_BUTTONS          0x2AC
#define DLG_NUM_EDITS        0x24
#define CTRL_HWND            0x1C
#define CTRL_LISTITEM_SIZE   0x40
#define CTRL_BUTTON_SIZE     0x3C
#define CTRL_CHECKBOX_SIZE   0x3C
#define DLG_FLAG_CHECKBOXES  0x04

static const char *rdstr(const void *ptr, char *buf, size_t len)
{
    size_t i;

    buf[0] = 0;
    if (!ptr)
        return buf;
    for (i = 0; i + 1 < len; i++) {
        const char *p = (const char *)ptr + i;
        if (!readable(p, 1) || !*p)
            break;
        buf[i] = (*p == '\n' || *p == '\r') ? ' ' : *p;
    }
    buf[i] = 0;
    return buf;
}

/* Does the text already stand somewhere in what the dialog shows? The list holds every line, item and label
 * gathered above, so a search through it is a search through the dialog as the player reads it. */
static int among(const struct winlist *wl, const char *text)
{
    size_t n = strlen(text), i;

    if (!n)
        return 1;
    for (i = 0; i + n <= wl->used; i++)
        if (!memcmp(wl->buf + i, text, n))
            return 1;
    return 0;
}

/* A placeholder's value is handed out only where the dialog puts it in front of the player. The tables the values
 * come from are global, so a slot the template names but the game did not fill for this dialog would otherwise
 * carry an older sentence's words. Numbers are exempt: the dialog may write 1,000 for 1000. */
static void add_param(void *ctx, const char *name, const char *value)
{
    struct winlist *wl = (struct winlist *)ctx;

    if (name[0] == 'S' && !among(wl, value))
        return;
    wl_add(wl, "param %s %s", name, value);
}

static int cmd_dlginfo(SOCKET s)
{
    struct winlist wl = { malloc(8192), 0, 8192, 0 };
    void *dlg = dialogs_top_window();
    char name[48], buf[512], head[32];
    unsigned seq, i, n, flags;
    int depth, ok;
    const void *p;

    if (!wl.buf)
        return reply(s, "ERR out of memory");
    dialogs_current(&seq, &depth, name, sizeof(name));
    wl_add(&wl, "section %s", name);
    wl_add(&wl, "self %lx", (unsigned long)dlg);
    if (dlg) {
        flags = rd32(dlg, DLG_FLAGS);
        wl_add(&wl, "title %s", rdstr((void *)rd32(dlg, DLG_TITLE), buf, sizeof(buf)));
        wl_add(&wl, "flags %x", flags);
        {
            const void *sel = (void *)rd32(dlg, DLG_SELECTED_LBITEM);
            wl_add(&wl, "selected %d", sel ? (int)rd32(sel, 4) : (int)rd32(dlg, DLG_SELECTED_ITEM));
        }
        for (p = (void *)rd32(dlg, DLG_FIRST_TEXT_LINE), i = 0; p && i < 64; p = (void *)rd32(p, 0x1C), i++)
            wl_add(&wl, "text %s", rdstr((void *)rd32(p, 8), buf, sizeof(buf)));
        /* Selectable rows: radio buttons/lists live in the "listbox" chain (index +4, text +8, next +0x10) */
        for (p = (void *)rd32(dlg, DLG_FIRST_LBITEM), i = 0; p && i < 512; p = (void *)rd32(p, 0x10), i++) {
            if (flags & DLG_FLAG_CHECKBOXES) {   /* checkboxes: one control per row, checked = +0x30 != 0 */
                const void *ctl = (void *)rd32(dlg, DLG_CHECKBOX_CTRLS);
                wl_add(&wl, "checkbox %d %lx %d %s", (int)rd32(p, 4),
                       ctl ? rd32(ctl, i * CTRL_CHECKBOX_SIZE + CTRL_HWND) : 0,
                       ctl && rd32(ctl, i * CTRL_CHECKBOX_SIZE + 0x30) != 0,
                       rdstr((void *)rd32(p, 8), buf, sizeof(buf)));
            } else {
                wl_add(&wl, "item %d 0 %s", (int)rd32(p, 4), rdstr((void *)rd32(p, 8), buf, sizeof(buf)));
            }
        }
        /* ... or in the list item chain (checkboxes etc.: index +0, text +8, next +0x10) */
        n = rd32(dlg, DLG_NUM_LIST_ITEMS);
        for (p = (void *)rd32(dlg, DLG_FIRST_LIST_ITEM), i = 0; p && i < 256; p = (void *)rd32(p, 0x10), i++) {
            int boxes = (flags & DLG_FLAG_CHECKBOXES) != 0;
            const void *ctl = (void *)rd32(dlg, boxes ? DLG_CHECKBOX_CTRLS : DLG_LISTITEM_CTRLS);
            size_t csize = boxes ? CTRL_CHECKBOX_SIZE : CTRL_LISTITEM_SIZE;
            DWORD hwnd = ctl && i < n ? rd32(ctl, i * csize + CTRL_HWND) : 0;

            if (boxes)
                wl_add(&wl, "checkbox %d %lx %d %s", (int)rd32(p, 0), hwnd,
                       (int)(ctl ? rd32(ctl, i * csize + 0x30) : 0), rdstr((void *)rd32(p, 8), buf, sizeof(buf)));
            else
                wl_add(&wl, "item %d %lx %s", (int)rd32(p, 0), hwnd, rdstr((void *)rd32(p, 8), buf, sizeof(buf)));
        }
        /* Buttons: first the standard ones (type in Buttons[]: 0 OK, 1 Help, 2 Cancel), then custom ones (ButtonTexts[]) */
        {
            static const char *std_names[] = { "OK", "Help", "Cancel" };
            unsigned nstd = rd32(dlg, DLG_NUM_BUTTONS_STD);
            const void *ctl = (void *)rd32(dlg, DLG_BUTTON_CTRLS);

            n = nstd + rd32(dlg, DLG_NUM_BUTTONS);
            for (i = 0; i < n && i < 6; i++) {
                const char *label;

                if (i < nstd) {
                    DWORD t = rd32(dlg, DLG_BUTTONS + i * 8);
                    label = t < 3 ? std_names[t] : "?";
                } else {
                    label = rdstr((void *)rd32(dlg, DLG_BUTTON_TEXTS + (i - nstd) * 4), buf, sizeof(buf));
                }
                wl_add(&wl, "button %u %x %lx %s", i, ctl ? rd32(ctl, i * CTRL_BUTTON_SIZE + 4) : 0,
                       ctl ? rd32(ctl, i * CTRL_BUTTON_SIZE + CTRL_HWND) : 0, label);
            }
        }
        /* Last, so that the placeholders can be weighed against what the dialog has been seen to say. */
        dlgparams_emit(dlg, add_param, &wl);          /* the template's placeholders: "param STRING0 Cordoba" */
    }
    snprintf(head, sizeof(head), "OK %d", wl.count);
    ok = reply(s, head) && send_all(s, wl.buf, (int)wl.used);
    free(wl.buf);
    return ok;
}

/* The pointer goes where the click goes. Some of the game's controls - the negotiation's lists among them - ask
 * Windows where the cursor is instead of reading the message's coordinates, and ignore a click that arrives from
 * somewhere else. A player's hand moves the pointer first, and so does this. */
static void point_at(HWND hwnd, int x, int y)
{
    POINT pt = { x, y };

    if (ClientToScreen(hwnd, &pt))
        SetCursorPos(pt.x, pt.y);
}

static int cmd_click(SOCKET s, const char *args, int dbl)
{
    unsigned long h, wait = 0;
    int x = -1, y = -1, n = sscanf(args, "%lx %d %d %lu", &h, &x, &y, &wait);
    HWND hwnd = (HWND)h;
    LPARAM lp;
    RECT r;

    if (n < 1)
        return reply(s, "ERR usage: CLICK <hwnd hex> [x y] (a visible window in the game process)");
    if (!on_screen(hwnd))
        return reply(s, GONE);
    if (!IsWindowEnabled(hwnd))
        return reply(s, "ERR the window is disabled (a dialog is up, or the control is not offered)");
    if (n < 3) {
        GetClientRect(hwnd, &r);
        x = r.right / 2;
        y = r.bottom / 2;
    }
    lp = MAKELPARAM(x, y);
    point_at(hwnd, x, y);
    PostMessageA(hwnd, WM_MOUSEMOVE, 0, lp);
    PostMessageA(hwnd, WM_LBUTTONDOWN, MK_LBUTTON, lp);
    PostMessageA(hwnd, WM_LBUTTONUP, 0, lp);
    if (dbl) {
        PostMessageA(hwnd, WM_LBUTTONDBLCLK, MK_LBUTTON, lp);
        PostMessageA(hwnd, WM_LBUTTONUP, 0, lp);
    }
    if (n == 4 && wait > 0) {
        /* the marker behind the click: handled (1) or not within the wait (0, the game busy or the loop not ours) */
        long seq = civ2_post_mark(hwnd);
        if (seq < 0)
            return reply(s, "OK");          /* nothing counted: the caller polls as it always did */
        return reply(s, civ2_wait_mark(seq, wait > 5000 ? 5000 : wait) ? "OK 1" : "OK 0");
    }
    return reply(s, "OK");
}

/* Whether the pointer shows the map's Go To cursor - what tells a player the hold has been taken. */
static int goto_cursor_shown(void)
{
    static HCURSOR goto_cursor;
    CURSORINFO ci = { sizeof(ci) };

    if (!goto_cursor)
        goto_cursor = LoadCursorA(GetModuleHandleA(NULL), MAKEINTRESOURCEA(GOTO_CURSOR));
    return goto_cursor && GetCursorInfo(&ci) && ci.hCursor == goto_cursor;
}

/* Whether the map took the hold: the cursor shows Go To, or the map is in the state whose cursor that is (MAP_GOTO_STATE,
 * what the press sets before it shows the cursor). A game process can show the cursor where GetCursorInfo does not
 * report it (a seat whose map took 110 holds in a row, its state Go To for the whole drag, and not one cursor seen),
 * so the state is read too - only where the exe is the one the patches know (`known`: shiftdrag in effect). */
static int goto_hold_taken(int known)
{
    int w;

    if (goto_cursor_shown())
        return 1;
    if (!known)
        return 0;
    w = (int)rd32((const void *)MAP_HELD_WINDOW, 0);
    return w >= 0 && w < MAP_WINDOWS_MAX
        && rd32((const void *)MAP_STATES, (size_t)w * MAP_STATE_STRIDE) == MAP_GOTO_STATE;
}

/* Why the map's press would return without reading anything (0: it takes the press) - the gates of its LButtonDown
 * (0x410BC3) before the Shift read: 1 a modal of the game's own (MAP_MODAL), 2 in a multiplayer game another press,
 * release or key of the map still being handled (MAP_HANDLING: the release that gave the last Go To runs the move and
 * waits on the network inside it), 4 View Pieces, 8 the map's busy states. What a player sees as the game not yet
 * answering the mouse; only where the exe is the one the patches know (`known`). */
static int map_press_gate(int known)
{
    int why = 0;
    DWORD state;

    if (!known)
        return 0;
    if (rd32((const void *)MAP_MODAL, 0))
        why |= 1;
    if ((rd32((const void *)GAME_KIND, 0) & 0xFF) && rd32((const void *)MAP_HANDLING, 0))
        why |= 2;
    if (rd32((const void *)MOVE_PIECES, 0) != 1)
        why |= 4;
    state = rd32((const void *)MAP_STATES, 0);
    if (state == MAP_BUSY_A || state == MAP_BUSY_B)
        why |= 8;
    return why;
}

/* The press and the hold: waits (`gate_ms` at most) for the map to take a press, presses with Shift armed and
 * holds on until the hold is taken (DRAG_HOLD_MAX_MS at most). `gate` gets the gates still shut at the press, `waited`
 * the milliseconds waited for them, `unread` whether the press never reached the Shift read, `handled` whether the
 * game's thread has handled it (a marker posted behind it taken; -1 the wait loop is not ours). */
static int drag_press(HWND hwnd, int x1, int y1, int gate_ms, int *gate, int *waited, int *unread, int *handled)
{
    int held, held_ms, shift = civ2_shift_press(0);
    long seq;

    for (*waited = 0; (*gate = map_press_gate(shift)) != 0 && *waited < gate_ms; *waited += DRAG_POLL_MS)
        Sleep(DRAG_POLL_MS);
    point_at(hwnd, x1, y1);                  /* the hand moves the pointer along, as for a click: where the game */
    PostMessageA(hwnd, WM_MOUSEMOVE, 0, MAKELPARAM(x1, y1));    /* asks for it, it is where the drag is */
    shift = civ2_shift_press(1);             /* Shift held as the button goes down: the Go To cursor at once */
    PostMessageA(hwnd, WM_LBUTTONDOWN, MK_LBUTTON | (shift ? MK_SHIFT : 0), MAKELPARAM(x1, y1));
    seq = civ2_post_mark(hwnd);
    held_ms = shift ? 0 : DRAG_HOLD_MS;
    Sleep(held_ms);
    for (; !(held = goto_hold_taken(shift)) && held_ms < DRAG_HOLD_MAX_MS; held_ms += DRAG_POLL_MS)
        Sleep(DRAG_POLL_MS);
    *unread = shift && civ2_shift_unread();
    civ2_shift_press(0);                     /* Shift let go before the drag (a press the game never read) */
    *handled = seq < 0 ? -1 : civ2_wait_mark(seq, 0);
    return held;
}

/* DRAG <hwnd> <x1> <y1> <x2> <y2>: hold the left button down at one point, drag to another and release.
 * This is how the GUI gives a unit Go To to an arbitrary tile: hold on the unit until the cursor becomes "Go", drag to
 * the target. The hand holds Shift as it presses, which the game offers for an immediate Go To cursor (civ2patch.c
 * shiftdrag); without it, the game's hold is a timer that runs from when it takes the button (DRAG_HOLD_MS). Either way
 * a game busy for a moment changes the cursor late: like a player, the hand holds on until the cursor has changed
 * (DRAG_HOLD_MAX_MS at most) - released before, the press is a click on the unit's tile. A player presses only once
 * the game answers the mouse again (the unit of the last Go To has walked: map_press_gate), and presses again when a
 * press the game handled was dropped at one of those gates (once). The reply says whether the cursor changed (1) or
 * not (0), then how: "gate=<bits at the last press> waited=<ms> unread=<0|1> handled=<0|1|-1> again=<0|1>". */
static int cmd_drag(SOCKET s, const char *args)
{
    unsigned long h;
    int x1, y1, x2, y2, i, held, gate, waited, unread, handled, again = 0, waited2;
    char out[128];
    HWND hwnd;

    if (sscanf(args, "%lx %d %d %d %d", &h, &x1, &y1, &x2, &y2) != 5)
        return reply(s, "ERR usage: DRAG <hwnd hex> <x1> <y1> <x2> <y2> (a visible, enabled window)");
    if (!on_screen((HWND)h))
        return reply(s, GONE);
    if (!usable((HWND)h))
        return reply(s, "ERR the window is disabled (a dialog is up, or the control is not offered)");
    hwnd = (HWND)h;
    held = drag_press(hwnd, x1, y1, DRAG_GATE_MAX_MS, &gate, &waited, &unread, &handled);
    if (!held && unread && handled == 1 && !(gate & 4) && waited < DRAG_GATE_MAX_MS) {
        /* handled and dropped at a gate that opened only after the hand looked: pressed again, as a player would */
        again = 1;
        held = drag_press(hwnd, x1, y1, DRAG_GATE_MAX_MS - waited, &gate, &waited2, &unread, &handled);
        waited += waited2;
    }
    for (i = 1; i <= DRAG_STEPS; i++) {
        int x = x1 + (x2 - x1) * i / DRAG_STEPS, y = y1 + (y2 - y1) * i / DRAG_STEPS;
        point_at(hwnd, x, y);
        PostMessageA(hwnd, WM_MOUSEMOVE, MK_LBUTTON, MAKELPARAM(x, y));
        Sleep(DRAG_STEP_MS);
    }
    PostMessageA(hwnd, WM_LBUTTONUP, 0, MAKELPARAM(x2, y2));
    snprintf(out, sizeof(out), "OK %d gate=%x waited=%d unread=%d handled=%d again=%d", held ? 1 : 0, gate, waited,
             unread, handled, again);
    return reply(s, out);
}

/* WINTEXT <hwnd>: the whole text of a text field (WINDOWS truncates to one line). Line breaks are sent as 0x1E. */
static int cmd_wintext(SOCKET s, const char *args)
{
    unsigned long h;
    char *buf, *p, *q;
    int ok;

    if (sscanf(args, "%lx", &h) != 1)
        return reply(s, "ERR usage: WINTEXT <hwnd hex> (a visible window)");
    if (!on_screen((HWND)h))
        return reply(s, GONE);
    if (is_secret((HWND)h))
        return reply(s, "ERR the field hides what it holds (the screen shows asterisks)");
    buf = calloc(1, WINTEXT_MAX + 4);
    if (!buf)
        return reply(s, "ERR out of memory");
    memcpy(buf, "OK ", 3);
    SendMessageTimeoutA((HWND)h, WM_GETTEXT, WINTEXT_MAX, (LPARAM)(buf + 3), SMTO_ABORTIFHUNG, 500, NULL);
    for (p = q = buf + 3; *p; p++)
        if (*p == '\n')
            *q++ = 0x1E;
        else if (*p != '\r')
            *q++ = *p;
    *q = 0;
    ok = reply(s, buf);
    free(buf);
    return ok;
}

/* Development tool (debug): WINLONG <hwnd> <index> → the window's extra data, where the game keeps the pointer to its object. */
static int cmd_winlong(SOCKET s, const char *args)
{
    unsigned long h;
    int idx;
    char out[32];

    if (sscanf(args, "%lx %d", &h, &idx) != 2 || !IsWindow((HWND)h))
        return reply(s, "ERR usage: WINLONG <hwnd hex> <index>");
    snprintf(out, sizeof(out), "OK %lx", (unsigned long)GetWindowLongA((HWND)h, idx));
    return reply(s, out);
}

/* CHECKED <hwnd>: is the checkbox checked? (what the player sees as a tick in the box) */
static int cmd_checked(SOCKET s, const char *args)
{
    unsigned long h;
    DWORD_PTR res = 0;

    if (sscanf(args, "%lx", &h) != 1)
        return reply(s, "ERR usage: CHECKED <hwnd hex> (a visible window)");
    if (!on_screen((HWND)h))
        return reply(s, GONE);
    /* The game's own controls do not answer BM_GETCHECK. The window's extra data (index 0) points to the control object,
     * which at +4 points to an inner object with the tick at +0x30 (found by comparing memory before/after a click). */
    {
        const void *obj = (const void *)(ULONG_PTR)GetWindowLongA((HWND)h, 0);
        const unsigned char *inner = obj ? (const unsigned char *)(ULONG_PTR)rd32(obj, CTRL_INNER) : NULL;

        if (!inner || !readable(inner + CTRL_INNER_CHECKED, 1))
            return reply(s, "ERR not a checkbox");
        res = inner[CTRL_INNER_CHECKED];
    }
    return reply(s, res ? "OK 1" : "OK 0");
}

/* SELECTED <hwnd>: which choice in the radio button's group is selected (0 = first). The buttons in a group share an inner
 * object with the selected index at +0x40 – found the same way as the checkbox's tick. */
static int cmd_selected(SOCKET s, const char *args)
{
    unsigned long h;
    const void *obj;
    const unsigned char *inner;
    char out[32];

    if (sscanf(args, "%lx", &h) != 1)
        return reply(s, "ERR usage: SELECTED <hwnd hex> (a visible window)");
    if (!on_screen((HWND)h))
        return reply(s, GONE);
    obj = (const void *)(ULONG_PTR)GetWindowLongA((HWND)h, 0);
    inner = obj ? (const unsigned char *)(ULONG_PTR)rd32(obj, CTRL_INNER) : NULL;
    if (!inner || !readable(inner + CTRL_INNER_SELECTED, 4))
        return reply(s, "ERR not a radio button");
    snprintf(out, sizeof(out), "OK %ld", (long)rd32(inner, CTRL_INNER_SELECTED));
    return reply(s, out);
}

static int scrollbar_arg(const char *args, HWND *bar, int *value)
{
    unsigned long h;
    int n = sscanf(args, "%lx %d", &h, value);

    if (n < 1 || !usable((HWND)h))
        return 0;
    *bar = (HWND)h;
    return n;
}

static int cmd_scrollbar(SOCKET s, const char *args)
{
    HWND bar;
    int dummy, lo = 0, hi = 0;
    DWORD_PTR pos = 0;
    char out[64];

    if (!scrollbar_arg(args, &bar, &dummy))
        return reply(s, "ERR usage: SCROLLBAR <hwnd hex>");
    SendMessageTimeoutA(bar, SBM_GETPOS, 0, 0, SMTO_ABORTIFHUNG, 500, &pos);
    SendMessageTimeoutA(bar, SBM_GETRANGE, (WPARAM)&lo, (LPARAM)&hi, SMTO_ABORTIFHUNG, 500, NULL);
    snprintf(out, sizeof(out), "OK %d %d %d", (int)pos, lo, hi);
    return reply(s, out);
}

static int cmd_scroll(SOCKET s, const char *args)
{
    HWND bar, owner;
    int pos;
    UINT msg;

    if (scrollbar_arg(args, &bar, &pos) != 2 || pos < 0 || pos > 0xFFFF)
        return reply(s, "ERR usage: SCROLL <hwnd hex> <position>");
    owner = GetParent(bar);
    msg = (GetWindowLongA(bar, GWL_STYLE) & SBS_VERT) ? WM_VSCROLL : WM_HSCROLL;
    PostMessageA(owner, msg, MAKEWPARAM(SB_THUMBPOSITION, pos), (LPARAM)bar);
    PostMessageA(owner, msg, MAKEWPARAM(SB_ENDSCROLL, 0), (LPARAM)bar);
    return reply(s, "OK");
}

/*
 * Development tool (debug): NETSIM <enable|delay|drop> <a> <b> - XDaemon's own test hooks, for seeing what a bad
 * network does to a match. The names are C++-mangled in XDAEMON.DLL and all three take two ints:
 *   XD_EnableDebugFunctions(on)      the others do nothing until this is on
 *   XD_SetPacketDelay(a, b)          packets are held back
 *   XD_SetDebugPacketDropRate(a, b)  ... and some are thrown away
 * Measured: they are compiled out of the shipped DLL - every one returns 0 and nothing changes, whatever the
 * arguments. `NETSIM ours <ms>` is the one that works: the shim holds each send and receive back by that long,
 * which is what a bad network does to a game that talks TCP (loss and reordering never reach it).
 */
static int cmd_netsim(SOCKET s, const char *args)
{
    typedef int (__cdecl *xd_fn)(int, int);
    char name[16] = "";
    int a = 0, b = 0;
    HMODULE xd;
    const char *symbol;
    xd_fn fn;
    char out[64];

    if (!view_debug())
        return reply(s, "ERR debug command (set CIV2BOT_DEBUG=1)");
    if (sscanf(args, "%15s %d %d", name, &a, &b) < 1)
        return reply(s, "ERR usage: NETSIM <enable|delay|drop> <a> <b>");
    if (!_stricmp(name, "ours")) {              /* our own: the game talks TCP, so a delay is what there is to simulate */
        civ2_set_net_delay_ms((unsigned)(a < 0 ? 0 : a));
        snprintf(out, sizeof(out), "OK %d", a);
        return reply(s, out);
    }
    xd = GetModuleHandleA("XDAEMON.DLL");
    if (!xd)
        return reply(s, "ERR XDaemon is not loaded (this game is not on a network)");
    symbol = !_stricmp(name, "enable") ? "?XD_EnableDebugFunctions@@YAHH@Z"
           : !_stricmp(name, "delay")  ? "?XD_SetPacketDelay@@YAHHH@Z"
           : !_stricmp(name, "drop")   ? "?XD_SetDebugPacketDropRate@@YAHHH@Z" : NULL;
    if (!symbol)
        return reply(s, "ERR usage: NETSIM <enable|delay|drop> <a> <b>");
    fn = (xd_fn)(void *)GetProcAddress(xd, symbol);
    if (!fn)
        return reply(s, "ERR XDaemon does not have that test hook");
    snprintf(out, sizeof(out), "OK %d", fn(a, b));
    return reply(s, out);
}

/* Development tool: POST|SEND <hwnd> <msg> <wparam> <lparam> (hex) – for investigating what the game listens to. */
static int cmd_message(SOCKET s, const char *args, int send)
{
    unsigned long h, msg, wp, lp;
    DWORD pid = 0;
    DWORD_PTR res = 0;
    char out[48];

    if (sscanf(args, "%lx %lx %lx %lx", &h, &msg, &wp, &lp) != 4 || !IsWindow((HWND)h) ||
        (GetWindowThreadProcessId((HWND)h, &pid), pid != GetCurrentProcessId()))
        return reply(s, "ERR usage: POST|SEND <hwnd> <msg> <wparam> <lparam> (hex)");
    if (send)
        SendMessageTimeoutA((HWND)h, msg, wp, lp, SMTO_ABORTIFHUNG, 1000, &res);
    else
        PostMessageA((HWND)h, msg, wp, lp);
    snprintf(out, sizeof(out), "OK %lx", (unsigned long)res);
    return reply(s, out);
}

static BOOL CALLBACK find_main(HWND hwnd, LPARAM lp)
{
    DWORD pid = 0, tid = GetWindowThreadProcessId(hwnd, &pid);
    char cls[32] = "";

    GetClassNameA(hwnd, cls, sizeof(cls));
    if (pid != GetCurrentProcessId() || strcmp(cls, "MSWindowClass"))
        return TRUE;
    *(DWORD *)lp = tid;
    return FALSE;
}

static HWND main_window(void)
{
    DWORD tid = 0;
    GUITHREADINFO gti = { sizeof(gti) };
    HWND h;

    EnumWindows(find_main, (LPARAM)&tid);
    if (!tid)
        return NULL;
    /* the main window = the top-level window in the game's thread that has a menu bar */
    for (h = GetTopWindow(NULL); h; h = GetWindow(h, GW_HWNDNEXT))
        if (GetWindowThreadProcessId(h, NULL) == tid && GetMenu(h))
            return h;
    return NULL;
}

static void dump_menu(HMENU menu, int depth, struct winlist *wl)
{
    int i, n = GetMenuItemCount(menu);

    for (i = 0; i < n; i++) {
        MENUITEMINFOA mi = { sizeof(mi) };
        char text[128] = "", flags[5], *f = flags, *p;

        mi.fMask = MIIM_ID | MIIM_STATE | MIIM_SUBMENU | MIIM_FTYPE | MIIM_STRING;
        mi.dwTypeData = text;
        mi.cch = sizeof(text);
        if (!GetMenuItemInfoA(menu, i, TRUE, &mi))
            continue;
        if (mi.fType & MFT_SEPARATOR) *f++ = 'S';
        if (mi.fState & (MFS_GRAYED | MFS_DISABLED)) *f++ = 'G';
        if (mi.fState & MFS_CHECKED) *f++ = 'C';
        if (mi.hSubMenu) *f++ = 'P';
        if (f == flags) *f++ = '-';
        *f = 0;
        for (p = text; *p; p++)
            if (*p == '\t' || *p == '\n')
                *p = '|';
        if (wl->used + 200 > wl->cap) {
            char *nb = realloc(wl->buf, wl->cap * 2);
            if (!nb)
                return;
            wl->buf = nb;
            wl->cap *= 2;
        }
        wl->used += snprintf(wl->buf + wl->used, 200, "%d %x %s %s\n", depth, mi.wID, flags, text);
        wl->count++;
        if (mi.hSubMenu)
            dump_menu(mi.hSubMenu, depth + 1, wl);
    }
}

/*
 * The game sets greyed/checked only when a menu is opened. Send the same messages
 * Windows does then, so that the state is what the player would see right now.
 */
static void refresh_menu(HWND mw)
{
    HMENU bar = GetMenu(mw);
    int i, n = GetMenuItemCount(bar);
    DWORD_PTR res;

    SendMessageTimeoutA(mw, WM_INITMENU, (WPARAM)bar, 0, SMTO_ABORTIFHUNG, 500, &res);
    for (i = 0; i < n; i++) {
        HMENU sub = GetSubMenu(bar, i);
        if (sub)
            SendMessageTimeoutA(mw, WM_INITMENUPOPUP, (WPARAM)sub, MAKELPARAM(i, 0), SMTO_ABORTIFHUNG, 500, &res);
    }
}

static int cmd_menu(SOCKET s)
{
    struct winlist wl = { malloc(4096), 0, 4096, 0 };
    HWND mw = main_window();
    char head[32];
    int ok;

    if (!wl.buf)
        return reply(s, "ERR out of memory");
    if (mw) {
        refresh_menu(mw);
        dump_menu(GetMenu(mw), 0, &wl);
    }
    snprintf(head, sizeof(head), "OK %d", wl.count);
    ok = reply(s, head) && send_all(s, wl.buf, (int)wl.used);
    free(wl.buf);
    return ok;
}

/* Does the menu item belong to the Cheat or Editor menu? A human opponent sees cheating in the score; a bot must not be able to. */
static int cheat_menu_item(HMENU bar, unsigned id)
{
    int i, n = GetMenuItemCount(bar);

    for (i = 0; i < n; i++) {
        char name[32] = "";
        HMENU sub = GetSubMenu(bar, i);

        GetMenuStringA(bar, (UINT)i, name, sizeof(name), MF_BYPOSITION);
        if (sub && (strstr(name, "Cheat") || strstr(name, "Editor")) &&
            GetMenuState(sub, id, MF_BYCOMMAND) != (UINT)-1)
            return 1;
    }
    return 0;
}

/* Save Game and Load Game in a network game. In a single-player game they are the most useful button there is while
 * a bot is being written; in a match they are the referee's, who keeps the checkpoints. Recognised by the item's own
 * text, because the ids move about. */
static int referees_business(HMENU bar, unsigned id)
{
    char text[64] = "";
    char *p, *q;

    if (!GetMenuStringA(bar, id, text, sizeof(text), MF_BYCOMMAND))
        return 0;
    for (p = q = text; *p && *p != '\t'; p++)        /* "&Save Game\tCtrl+S" → "Save Game" */
        if (*p != '&')
            *q++ = *p;
    *q = 0;
    return !_stricmp(text, "Save Game") || !_stricmp(text, "Load Game");
}

static int cmd_command(SOCKET s, const char *args, int referee)
{
    HWND mw = main_window();
    unsigned id;
    UINT state;

    if (sscanf(args, "%x", &id) != 1)
        return reply(s, "ERR usage: COMMAND <id hex>");
    if (!mw)
        return reply(s, "ERR no game window");
    refresh_menu(mw);
    state = GetMenuState(GetMenu(mw), id, MF_BYCOMMAND);
    if (state == (UINT)-1)
        return reply(s, "ERR no such menu item");
    if (state & (MF_GRAYED | MF_DISABLED))
        return reply(s, "ERR menu item is disabled");
    if (!view_debug() && cheat_menu_item(GetMenu(mw), id))
        return reply(s, "ERR the Cheat and Editor menus are not part of the bot API (CIV2BOT_DEBUG=1 allows them)");
    if (!referee && civ2_network_game() && referees_business(GetMenu(mw), id))
        return reply(s, "ERR saving and loading are the referee's business in a network game");
    PostMessageA(mw, WM_COMMAND, id, 0);
    return reply(s, "OK");
}

#define MAP_WINDOW0        ((void *)0x0066C7A8)    /* TMapWindows[0] */
#define MAPWIN_ORIGIN      0x2E8               /* the view's first tile (x, y): no row above it is drawn */
#define MAPWIN_CELL_SIZE   0x308
#define MAPWIN_CLIENT_SIZE 0x328
static void (__thiscall *map_to_window)(void *self, int *wx, int *wy, int mx, int my) = (void *)0x004018DE;

static BOOL CALLBACK find_map_window(HWND hwnd, LPARAM lp)
{
    HWND *best = (HWND *)lp;
    char cls[32] = "";
    RECT r, br;

    GetClassNameA(hwnd, cls, sizeof(cls));
    if (strcmp(cls, "MSWindowClass") || !IsWindowVisible(hwnd))
        return TRUE;
    GetWindowRect(hwnd, &r);
    if (*best) {
        GetWindowRect(*best, &br);
        if ((r.right - r.left) * (r.bottom - r.top) <= (br.right - br.left) * (br.bottom - br.top))
            return TRUE;
    }
    *best = hwnd;                          /* the map is the main window's largest child window */
    return TRUE;
}

/* Does the map window exist? (= a game is in progress; during world building and in the menus it does not) */
int botserver_map_window_exists(void)
{
    HWND mw = main_window(), map = NULL;

    if (mw)
        EnumChildWindows(mw, find_map_window, (LPARAM)&map);
    return map != NULL;
}

static BOOL CALLBACK find_city_window(HWND hwnd, LPARAM lp)
{
    char cls[32] = "";

    GetClassNameA(hwnd, cls, sizeof(cls));
    if (!strcmp(cls, "MSWindowClass") && IsWindowVisible(hwnd) && (DWORD)GetWindowLongA(hwnd, 0xC) == GFX_CITY) {
        *(int *)lp = 1;
        return FALSE;
    }
    return TRUE;
}

/* Is the city window on screen? (viewfilter.c: the citizens row of the city it shows is in front of the player) */
int botserver_city_window_shown(void)
{
    HWND mw = main_window();
    int shown = 0;

    if (mw)
        EnumChildWindows(mw, find_city_window, (LPARAM)&shown);
    return shown;
}

static int cmd_mapxy(SOCKET s, const char *args)
{
    HWND mw = main_window(), map = NULL;
    int mx, my, wx = 0, wy = 0, cw, ch, vw, vh, top;
    char out[96];

    if (sscanf(args, "%d %d", &mx, &my) != 2)
        return reply(s, "ERR usage: MAPXY <x> <y>");
    if (!mw)
        return reply(s, "ERR no game window");
    EnumChildWindows(mw, find_map_window, (LPARAM)&map);
    if (!map)
        return reply(s, "ERR no map window");
    map_to_window(MAP_WINDOW0, &wx, &wy, mx, my);
    cw = (int)rd32(MAP_WINDOW0, MAPWIN_CELL_SIZE);
    ch = (int)rd32(MAP_WINDOW0, MAPWIN_CELL_SIZE + 4);
    vw = (int)rd32(MAP_WINDOW0, MAPWIN_CLIENT_SIZE);
    vh = (int)rd32(MAP_WINDOW0, MAPWIN_CLIENT_SIZE + 4);
    top = (int)rd32(MAP_WINDOW0, MAPWIN_ORIGIN + 4);
    /* "visible" = its centre is in view, so a click or a drag there lands on it: the map does not scroll past its
     * edges, and the last row of a world is never shown whole. A world less high than the window is drawn in a band
     * across its middle from the view's first row: a row above that one is given a place in the window but is not
     * drawn there, and a click on it lands on nothing (a city on row 1 under a view from row 2 never opened) */
    snprintf(out, sizeof(out), "OK %lx %d %d %d %d %d %d %d", (unsigned long)map, wx, wy, cw, ch,
             wx + cw / 2 >= 0 && wy + ch / 2 >= 0 && wx + cw / 2 < vw && wy + ch / 2 < vh && my >= top, vw, vh);
    return reply(s, out);
}

static void add_text(void *ctx, const RECT *r, COLORREF colour, const char *text)
{
    char clean[128];
    size_t i;

    for (i = 0; text[i] && i + 1 < sizeof(clean); i++)
        clean[i] = (text[i] == '\n' || text[i] == '\r') ? ' ' : text[i];
    clean[i] = 0;
    /* The colour is written the way a page does, red first, so that a reader recognises it: 0xRRGGBB. */
    wl_add(ctx, "%ld %ld %ld %ld %06lx %s", r->left, r->top, r->right - r->left, r->bottom - r->top,
           (unsigned long)(((colour & 0xFF) << 16) | (colour & 0xFF00) | ((colour >> 16) & 0xFF)), clean);
}

/* GAMEDIR: where civ2.exe sits. The game's working directory follows the file dialogs about, so a bare file name
 * means different things at different times; this is the one fixed point the player also navigates from. */
static int cmd_gamedir(SOCKET s)
{
    char path[MAX_PATH + 4] = "OK ", *slash;

    if (!GetModuleFileNameA(NULL, path + 3, MAX_PATH))
        return reply(s, "ERR the game's own path is not available");
    slash = strrchr(path + 3, '\\');
    if (slash)
        *slash = 0;
    return reply(s, path);
}

static int cmd_screentext(SOCKET s, const char *args)
{
    struct winlist wl = { malloc(8192), 0, 8192, 0 };
    unsigned long h;
    char head[32];
    int ok;

    if (!wl.buf)
        return reply(s, "ERR out of memory");
    /* The handle decides whether this is the debug form: 0 asks for every surface at once, the drawings that belong
     * to no window among them. Judging that by the spelling of the line would let "00" or a trailing space past. */
    if (sscanf(args, "%lx", &h) != 1) {
        free(wl.buf);
        return reply(s, "ERR usage: SCREENTEXT <hwnd hex>");
    }
    if (!h && !view_debug()) {
        free(wl.buf);
        return reply(s, "ERR debug command (set CIV2BOT_DEBUG=1)");
    }
    if (h && !on_screen((HWND)h)) {
        free(wl.buf);
        return reply(s, GONE);
    }
    screentext_query((HWND)h, add_text, &wl);
    snprintf(head, sizeof(head), "OK %d", wl.count);
    ok = reply(s, head) && send_all(s, wl.buf, (int)wl.used);
    free(wl.buf);
    return ok;
}

static HWND focus_window(void)
{
    GUITHREADINFO gti = { sizeof(gti) };
    DWORD tid = 0;

    EnumWindows(find_main, (LPARAM)&tid);
    if (!tid || !GetGUIThreadInfo(tid, &gti))
        return NULL;
    return gti.hwndFocus ? gti.hwndFocus : gti.hwndActive;
}

/*
 * The game can be left with no window active and none focused (seen once, late in a network game, after a report
 * window failed to open): keys then have nowhere to go, and a player would click the game's window to take it up
 * again. That is what this does - the main window is activated and focused, from the game's thread's input state.
 */
static int cmd_input(SOCKET s)
{
    GUITHREADINFO gti = { sizeof(gti) };
    DWORD tid = 0;
    char out[160];

    EnumWindows(find_main, (LPARAM)&tid);
    if (!tid || !GetGUIThreadInfo(tid, &gti))
        return reply(s, "ERR the game's thread has no input state");
    snprintf(out, sizeof(out), "OK %lx %lx %lx %lx %lx %d %x", (unsigned long)(UINT_PTR)GetForegroundWindow(),
             (unsigned long)(UINT_PTR)gti.hwndActive, (unsigned long)(UINT_PTR)gti.hwndFocus,
             (unsigned long)(UINT_PTR)gti.hwndCapture, (unsigned long)gti.flags,
             (GetAsyncKeyState(VK_LBUTTON) & 0x8000) ? 1 : 0, civ2_shiftdrag_ours() ? map_press_gate(1) : 0xFF);
    return reply(s, out);
}

static HWND refocus(void)
{
    HWND main = main_window(), target;
    DWORD me = GetCurrentThreadId(), game;

    if (!main)
        return NULL;
    game = GetWindowThreadProcessId(main, NULL);
    AttachThreadInput(me, game, TRUE);
    SetForegroundWindow(main);
    SetActiveWindow(main);
    SetFocus(main);
    AttachThreadInput(me, game, FALSE);
    target = focus_window();
    return target ? target : main;
}

static int cmd_pixel(SOCKET s, const char *args)
{
    unsigned long h;
    int x, y;
    HDC dc;
    COLORREF c;
    char out[32];

    if (sscanf(args, "%lx %d %d", &h, &x, &y) != 3 || !h)
        return reply(s, "ERR usage: PIXEL <hwnd hex> <x> <y> (a visible window)");
    if (!on_screen((HWND)h))
        return reply(s, GONE);
    dc = GetDC((HWND)h);
    if (!dc)
        return reply(s, "ERR no device context");
    c = GetPixel(dc, x, y);
    ReleaseDC((HWND)h, dc);
    if (c == CLR_INVALID)
        return reply(s, "ERR outside the window");
    snprintf(out, sizeof(out), "OK %02x%02x%02x", GetRValue(c), GetGValue(c), GetBValue(c));
    return reply(s, out);
}

static int cmd_text(SOCKET s, const char *text)
{
    HWND target = focus_window();

    if (!target)
        target = refocus();

    if (!target)
        return reply(s, "ERR no focused window");
    for (; *text; text++)
        PostMessageA(target, WM_CHAR, (unsigned char)*text, 1);
    return reply(s, "OK");
}

/* TEXTIN <hwnd> <text>: types only into the field asked for. A chat line typed while the field had lost the focus
 * went to the map instead, a letter an order each (b143: "That function can only be performed by Settlers"). */
static int cmd_textin(SOCKET s, const char *args)
{
    HWND field, target;
    char *end;

    field = (HWND)(uintptr_t)strtoul(args, &end, 16);
    if (end == args || (*end != ' ' && *end != '\0') || !IsWindow(field))
        return reply(s, "ERR usage: TEXTIN <hwnd hex> [text]");
    target = focus_window();
    /* the field itself, a window inside it, or the dialog around it (the game's own text boxes leave the keyboard
     * with their dialog) - never the main window, where the map takes keys as orders */
    if (!target || (target != field && !IsChild(field, target)
                    && !(IsChild(target, field) && target != main_window())))
        return reply(s, "ERR the field does not have the focus");
    if (*end)                                   /* no text: only whether the field has the focus */
        for (end++; *end; end++)
            PostMessageA(target, WM_CHAR, (unsigned char)*end, 1);
    return reply(s, "OK");
}

static int cmd_key(SOCKET s, const char *args)
{
    GUITHREADINFO gti = { sizeof(gti) };
    unsigned vk;
    DWORD tid = 0;
    UINT scan;
    HWND target;

    if (sscanf(args, "%x", &vk) != 1 || vk == 0 || vk > 0xFF)
        return reply(s, "ERR usage: KEY <vk hex>");
    EnumWindows(find_main, (LPARAM)&tid);
    if (!tid || !GetGUIThreadInfo(tid, &gti))
        return reply(s, "ERR no game window");
    target = gti.hwndFocus ? gti.hwndFocus : gti.hwndActive;
    if (!target)
        target = refocus();
    if (!target)
        return reply(s, "ERR no focused window");
    scan = MapVirtualKeyA(vk, MAPVK_VK_TO_VSC);
    PostMessageA(target, WM_KEYDOWN, vk, 1 | (scan << 16));
    PostMessageA(target, WM_KEYUP, vk, 1 | (scan << 16) | 0xC0000000u);
    return reply(s, "OK");
}

/* Every civilization's score (score.c), reckoned on the game's thread. Only for the umpire - the arena's referee,
 * keeping the match's record - or in debug mode: the game shows a player no other people's score, so a bot must not
 * get it, and a connection with no token at all (a bot being written, which also runs its game) is no umpire. */
static int cmd_score(SOCKET s, int umpire)
{
    static char text[SCORE_TEXT_MAX];
    static char out[SCORE_TEXT_MAX + 4];
    static CRITICAL_SECTION one;
    static volatile LONG made;
    int ok;

    if (!umpire && !view_debug())
        return reply(s, "ERR the score of other peoples is not shown to a player: the referee's only");
    if (InterlockedCompareExchange(&made, 1, 0) == 0)
        InitializeCriticalSection(&one), InterlockedExchange(&made, 2);
    while (made != 2)
        Sleep(0);
    EnterCriticalSection(&one);
    ok = civ2_call_in_game(score_reckon, 0, sizeof(text), (unsigned char *)text, 2000);
    if (ok > 0)
        snprintf(out, sizeof(out), "OK %s", text);
    LeaveCriticalSection(&one);
    if (ok < 0)
        return reply(s, "ERR the game did not come to its wait loop in time: ask again");
    if (ok == 0)
        return reply(s, "ERR the score could not be reckoned");
    return reply(s, out);
}

static int handle_line(SOCKET s, char *line, int referee, int umpire)
{
    char text[224];

    if (!strcmp(line, "PING")) {
        snprintf(text, sizeof(text), "OK civ2bot %s pid=%lu %s clients=%ld", BOT_VERSION, GetCurrentProcessId(),
                 civ2patch_status(), (long)clients);
        return reply(s, text);
    }
    if (!strncmp(line, "READ ", 5))
        return cmd_read(s, line + 5);
    if (!strcmp(line, "SCORE"))
        return cmd_score(s, umpire);
    if (!strcmp(line, "PEEKSTATS")) {                   /* measurement: how long the game works between two looks,
                                                         * and who made the memory copies */
        char out[256];
        extern volatile unsigned long civ2_gap_hist[8];
        extern volatile unsigned long civ2_read_stats[3];
        extern volatile unsigned long civ2_wait_stats[10];
        extern volatile unsigned long civ2_peek_calls[4];
        snprintf(out, sizeof(out), "OK %lu %lu %lu %lu %lu %lu %lu %lu reads %lu %lu %lu waits %lu %lu %lu %lu %lu %lu %lu "
                 "sites %lu %lu %lu %lu ai %lu %lu delay %lu",
                 civ2_gap_hist[0], civ2_gap_hist[1], civ2_gap_hist[2], civ2_gap_hist[3], civ2_gap_hist[4],
                 civ2_gap_hist[5], civ2_gap_hist[6], civ2_gap_hist[7], civ2_read_stats[0], civ2_read_stats[1],
                 civ2_read_stats[2], civ2_wait_stats[0], civ2_wait_stats[1], civ2_wait_stats[2], civ2_wait_stats[3],
                 civ2_wait_stats[4], civ2_wait_stats[5], civ2_wait_stats[6], civ2_peek_calls[0], civ2_peek_calls[1],
                 civ2_peek_calls[2], civ2_peek_calls[3], civ2_wait_stats[7], civ2_wait_stats[8], civ2_wait_stats[9]);
        return reply(s, out);
    }
    if (!strcmp(line, "CHANGES")) {
        char out[32];
        long n = civ2_change_seq();
        if (n < 0)
            return reply(s, "ERR changes are not counted (the game's wait loop is not ours)");
        snprintf(out, sizeof(out), "OK %ld", n);
        return reply(s, out);
    }
    if (!strncmp(line, "WAIT ", 5)) {
        char out[32];
        long seq, n;
        unsigned long ms;
        if (sscanf(line + 5, "%ld %lu", &seq, &ms) != 2)
            return reply(s, "ERR usage: WAIT <count> <ms>");
        if (civ2_change_seq() < 0)
            return reply(s, "ERR changes are not counted (the game's wait loop is not ours)");
        n = civ2_wait_change(seq, ms > 30000 ? 30000 : ms);
        snprintf(out, sizeof(out), "OK %ld", n);
        return reply(s, out);
    }
    if (!strcmp(line, "IDLE")) {
        char out[32];
        snprintf(out, sizeof(out), "OK %lu", civ2_idle_ms());
        return reply(s, out);
    }
    if (!strcmp(line, "DIALOG")) {
        char name[48], out[96];
        unsigned seq;
        int depth;

        dialogs_current(&seq, &depth, name, sizeof(name));
        snprintf(out, sizeof(out), "OK %u %d %s", seq, depth, name);
        return reply(s, out);
    }
    if (!strcmp(line, "DLGINFO"))
        return cmd_dlginfo(s);
    if (!strcmp(line, "THREADS"))
        return cmd_threads(s);
    if (!strcmp(line, "NETSTAT")) {
        char out[64];
        snprintf(out, sizeof(out), "OK %d %lu %lu", civ2_net_peers(), civ2_net_quiet_ms(), civ2_net_unread());
        return reply(s, out);
    }
    if (!strncmp(line, "NETSIM ", 7))
        return cmd_netsim(s, line + 7);
    if (!strcmp(line, "GAMEDIR"))
        return cmd_gamedir(s);
    if (!strncmp(line, "CLICK ", 6))
        return cmd_click(s, line + 6, 0);
    if (!strncmp(line, "WINTEXT ", 8))
        return cmd_wintext(s, line + 8);
    if (!strncmp(line, "WINLONG ", 8))
        return view_debug() ? cmd_winlong(s, line + 8) : reply(s, "ERR debug command (set CIV2BOT_DEBUG=1)");
    if (!strncmp(line, "SELECTED ", 9))
        return cmd_selected(s, line + 9);
    if (!strncmp(line, "CHECKED ", 8))
        return cmd_checked(s, line + 8);
    if (!strncmp(line, "DRAG ", 5))
        return cmd_drag(s, line + 5);
    if (!strcmp(line, "INPUT"))
        return cmd_input(s);
    if (!strncmp(line, "DBLCLICK ", 9))
        return cmd_click(s, line + 9, 1);
    if ((!strncmp(line, "POST ", 5) || !strncmp(line, "SEND ", 5)) && !view_debug())
        return reply(s, "ERR debug command (set CIV2BOT_DEBUG=1)");   /* SCREENTEXT judges its own argument */
    if (!strncmp(line, "POST ", 5))
        return cmd_message(s, line + 5, 0);
    if (!strncmp(line, "SEND ", 5))
        return cmd_message(s, line + 5, 1);
    if (!strncmp(line, "SCROLLBAR ", 10))
        return cmd_scrollbar(s, line + 10);
    if (!strncmp(line, "SCROLL ", 7))
        return cmd_scroll(s, line + 7);
    if (!strncmp(line, "TEXT ", 5))
        return cmd_text(s, line + 5);
    if (!strncmp(line, "TEXTIN ", 7))
        return cmd_textin(s, line + 7);
    if (!strncmp(line, "SCREENTEXT ", 11))
        return cmd_screentext(s, line + 11);
    if (!strncmp(line, "PIXEL ", 6))
        return cmd_pixel(s, line + 6);
    if (!strncmp(line, "MAPXY ", 6))
        return cmd_mapxy(s, line + 6);
    if (!strcmp(line, "MENU"))
        return cmd_menu(s);
    if (!strncmp(line, "COMMAND ", 8))
        return cmd_command(s, line + 8, referee);
    if (!strncmp(line, "KEY ", 4))
        return cmd_key(s, line + 4);
    if (!strcmp(line, "WINDOWS"))
        return cmd_windows(s, 0);
    if (!strcmp(line, "WINDOWS ROLES"))
        return cmd_windows(s, 1);
    if (!strcmp(line, "QUIT"))
        return 0;
    return reply(s, "ERR unknown command");
}

/* Compares without revealing through timing how many characters matched. */
static int same_token(const char *a, const char *b)
{
    size_t la = strlen(a), lb = strlen(b), i;
    unsigned diff = (unsigned)(la ^ lb);

    for (i = 0; i < la; i++)
        diff |= (unsigned char)a[i] ^ (unsigned char)b[i % (lb ? lb : 1)];
    return diff == 0;
}

static void serve_client(SOCKET s)
{
    char line[LINE_MAX_LEN];
    size_t used = 0;
    const char *token = getenv("CIV2BOT_TOKEN");    /* set = every connection must start with AUTH <token> */
    const char *umpire = getenv("CIV2BOT_REFEREE"); /* ... and this one may also save and load in a network game */
    int trusted = !(token && token[0]);
    /* Where no token is set nothing is being kept apart, and the bot that plays is also the one that runs the game:
     * the referee's lock would only get in the way of writing bots. */
    int referee = trusted;
    int is_umpire = 0;                              /* gave CIV2BOT_REFEREE's token: the arena's referee itself */

    for (;;) {
        char c;
        int n = recv(s, &c, 1, 0);

        if (n <= 0)
            return;
        if (c == '\r')
            continue;
        if (c != '\n') {
            if (used + 1 < sizeof(line))
                line[used++] = c;
            continue;
        }
        line[used] = 0;
        used = 0;
        if (!trusted) {
            int as_umpire = umpire && umpire[0] && !strncmp(line, "AUTH ", 5) && same_token(line + 5, umpire);

            if (!as_umpire && (strncmp(line, "AUTH ", 5) || !same_token(line + 5, token))) {
                reply(s, "ERR authentication required: AUTH <token>");
                return;                                /* close: one attempt per connection */
            }
            trusted = 1;
            referee = is_umpire = as_umpire;
            if (!reply(s, "OK"))
                return;
            continue;
        }
        if (!strncmp(line, "AUTH ", 5)) {              /* no token required here: accept so that clients can behave the same */
            if (!reply(s, "OK"))
                return;
            continue;
        }
        if (!handle_line(s, line, referee, is_umpire))
            return;
    }
}

static DWORD WINAPI client_thread(void *arg)
{
    SOCKET s = (SOCKET)(UINT_PTR)arg;
    DWORD send_timeout_ms = 5000;
    BOOL keepalive = TRUE, nodelay = TRUE;

    /* A client that disappears in the middle of a large reply must not hold the thread (and a slot under MAX_CLIENTS) in send():
     * measured, a hundred aborted 1 MB replies locked the server for several seconds. */
    setsockopt(s, SOL_SOCKET, SO_SNDTIMEO, (const char *)&send_timeout_ms, sizeof(send_timeout_ms));
    setsockopt(s, SOL_SOCKET, SO_KEEPALIVE, (const char *)&keepalive, sizeof(keepalive));
    /* A reply goes out whole at once: with Nagle, a reply written in pieces waited for the client's delayed
     * acknowledgement (40 ms) - most of a unit's step in a large game. */
    setsockopt(s, IPPROTO_TCP, TCP_NODELAY, (const char *)&nodelay, sizeof(nodelay));

    serve_client(s);
    closesocket(s);
    InterlockedDecrement(&clients);
    return 0;
}

static DWORD WINAPI server_thread(void *arg)
{
    struct sockaddr_in sa;
    const char *env = getenv("CIV2BOT_PORT");
    int port = env ? atoi(env) : DEFAULT_PORT, on = 1;
    WSADATA wsa;
    SOCKET ls;

    (void)arg;
    if (port <= 0 || WSAStartup(MAKEWORD(2, 2), &wsa) != 0)
        return 1;
    ls = socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
    if (ls == INVALID_SOCKET)
        return 1;
    setsockopt(ls, SOL_SOCKET, SO_REUSEADDR, (const char *)&on, sizeof(on));
    memset(&sa, 0, sizeof(sa));
    sa.sin_family = AF_INET;
    sa.sin_addr.s_addr = htonl(INADDR_ANY);
    sa.sin_port = htons((u_short)port);
    if (bind(ls, (struct sockaddr *)&sa, sizeof(sa)) != 0 || listen(ls, 8) != 0) {
        closesocket(ls);
        return 1;
    }
    for (;;) {
        SOCKET s = accept(ls, NULL, NULL);

        HANDLE h;

        if (s == INVALID_SOCKET)
            continue;
        if (InterlockedIncrement(&clients) > MAX_CLIENTS) {   /* one thread per connection: cap it */
            InterlockedDecrement(&clients);
            closesocket(s);
            continue;
        }
        h = CreateThread(NULL, 0, client_thread, (void *)(UINT_PTR)s, 0, NULL);
        if (h) {
            CloseHandle(h);
        } else {
            InterlockedDecrement(&clients);
            closesocket(s);
        }
    }
}

void botserver_start(void)
{
    view_install();
    civ2_install_reader(view_read);              /* the game's own thread makes the copies (civ2_read_in_game) */
    /* The thread starts running only after the loader lock is released, so this is safe from DllMain. */
    HANDLE h = CreateThread(NULL, 0, server_thread, NULL, 0, NULL);

    if (h)
        CloseHandle(h);
}
