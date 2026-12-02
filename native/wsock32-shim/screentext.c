/*
 * Screen text: captures all text the game draws, per window and with position.
 *
 * The game draws ALL text with USER32!DrawTextA against a memory DC per window
 * (TGraphicsInfo → TDrawPort → TDrawInfo.DeviceContext). Advisor windows,
 * the city window, the tax window, the status panel etc. have no other readable
 * structure – but the text they show is exactly what a human player sees, so we
 * capture it at drawing time instead of guessing from the game's internal state.
 *
 * An entry is removed when something new is drawn over it: new text (shadowed text
 * is drawn twice), FillRect, or the game's own FillColor/CopyToPort on the same surface.
 *
 * The colour the text is drawn in is kept with it. The game says things with colour that it says in no other way -
 * a choice it will not accept is written in grey, the row the player has marked in a list is written against its
 * highlight - and a reader that only had the words would be told less than the player is.
 */
#include <windows.h>
#include <string.h>
#include "civ2bot.h"

#define IAT_DRAWTEXTA   0x006E7E74
#define IAT_FILLRECT    0x006E7E7C
#define IAT_DELETEDC    0x006E7A08
#define IAT_BITBLT      0x006E7A7C
#define IAT_STRETCHBLT  0x006E7A78
#define IAT_CREATEWINDOWEXA 0x006E7D50
#define IAT_CREATECOMPATIBLEDC 0x006E79F8
#define THUNK_FILLCOLOR  0x004011B8      /* cdecl (PDrawPort, PRect, Color) */
#define THUNK_COPYTOPORT 0x00402081      /* cdecl (Src, Dst, XSrc, YSrc, XDst, YDst, W, H) */
#define PORT_DRAWINFO   0x40
#define DRAWINFO_HDC    0x04
#define MAX_ENTRIES     3072
#define TEXT_LEN        120
#define GC_STEP         512             /* clean up each time the table has grown this much */

struct entry {
    HDC  hdc;                    /* memory DC (the game's drawing surfaces) ... */
    HWND wnd;                    /* ... or the window, when the text is drawn directly on a window DC:
                                    such DC handles are reused between windows and do not work as a key */
    RECT r;
    COLORREF colour;             /* the text colour it was drawn in: grey for a choice the game will not take */
    int  label;                  /* the control's label: valid until the control disappears, regardless of repainting */
    char text[TEXT_LEN];
};

static struct entry entries[MAX_ENTRIES];
static HWND         pending_ctl;               /* most recently created control that has not yet received its label */
static HDC          label_dc;                  /* temporary DC that the control's label is drawn in */
static HWND         label_ctl;
static int          count;
static int          gc_at = GC_STEP;
static CRITICAL_SECTION lock;

static int  (WINAPI *real_DrawTextA)(HDC, LPCSTR, int, LPRECT, UINT);
static int  (WINAPI *real_FillRect)(HDC, const RECT *, HBRUSH);
static BOOL (WINAPI *real_DeleteDC)(HDC);
static BOOL (WINAPI *real_BitBlt)(HDC, int, int, int, int, HDC, int, int, DWORD);
static HDC  (WINAPI *real_CreateCompatibleDC)(HDC);
static HWND (WINAPI *real_CreateWindowExA)(DWORD, LPCSTR, LPCSTR, DWORD, int, int, int, int, HWND, HMENU, HINSTANCE, LPVOID);
static BOOL (WINAPI *real_StretchBlt)(HDC, int, int, int, int, HDC, int, int, int, int, DWORD);
static void (__cdecl *orig_fill_color)(void *port, RECT *r, int color);
static void (__cdecl *orig_copy_to_port)(void *src, void *dst, int xs, int ys, int xd, int yd, int w, int h);

static HDC port_hdc(const void *port)
{
    const void *di = (void *)civ2_rd32(port, PORT_DRAWINFO);
    return di ? (HDC)civ2_rd32(di, DRAWINFO_HDC) : NULL;
}

static int same_surface(const struct entry *e, HDC hdc, HWND wnd)
{
    return wnd ? e->wnd == wnd : (!e->wnd && e->hdc == hdc);
}

/* Removes entries on hdc whose centre lies in r (r == NULL: all) - only those reading `text`, when it is given.
   Called with the lock held. */
static void erase_text(HDC hdc, const RECT *r, const char *text)
{
    HWND wnd = WindowFromDC(hdc);
    int i, j = 0;

    for (i = 0; i < count; i++) {
        const struct entry *e = &entries[i];
        int cx = (e->r.left + e->r.right) / 2, cy = (e->r.top + e->r.bottom) / 2;
        int hit = !e->label && same_surface(e, hdc, wnd) && (!r || (cx >= r->left && cx < r->right && cy >= r->top && cy < r->bottom))
                  && (!text || !strcmp(e->text, text));

        if (!hit) {
            if (j != i)
                entries[j] = entries[i];
            j++;
        }
    }
    count = j;
}

static void erase(HDC hdc, const RECT *r)
{
    erase_text(hdc, r, NULL);
}

/* Text copied between surfaces comes along: entries in the source rectangle are duplicated to the target. Lock held. */
static void transfer(HDC src, int xs, int ys, HDC dst, int xd, int yd, int w, int h)
{
    HWND swnd = WindowFromDC(src), dwnd = WindowFromDC(dst);
    int i, n = count;

    if (!src || !dst || src == dst)
        return;
    for (i = 0; i < n && count < MAX_ENTRIES; i++) {
        const struct entry *e = &entries[i];
        int cx = (e->r.left + e->r.right) / 2, cy = (e->r.top + e->r.bottom) / 2;

        if (!same_surface(e, src, swnd) || cx < xs || cx >= xs + w || cy < ys || cy >= ys + h)
            continue;
        entries[count] = *e;
        entries[count].hdc = dst;
        entries[count].wnd = dwnd;
        OffsetRect(&entries[count].r, xd - xs, yd - ys);
        count++;
    }
}

/* Removes all entries belonging to a window/control. Lock held. */
static void erase_window(HWND wnd)
{
    int i, j = 0;

    for (i = 0; i < count; i++)
        if (entries[i].wnd != wnd)
            entries[j++] = entries[i];
    count = j;
}

/*
 * Dialogs and their buttons are destroyed without us seeing it (no hook on DestroyWindow), and so are the game's
 * temporary drawing surfaces. Without cleanup the table fills up in a few dozen turns. Only entries for dead windows
 * and surfaces are discarded: live text ("Status", the city window's button labels) must remain so the windows can be
 * recognised. Called with the lock held.
 */
static void collect_garbage(void)
{
    int i, j = 0;

    for (i = 0; i < count; i++) {
        const struct entry *e = &entries[i];
        int alive = e->wnd ? IsWindow(e->wnd) : GetObjectType(e->hdc) != 0;

        if (alive)
            entries[j++] = entries[i];
    }
    count = j;
}

/*
 * The table is full of live text. Most of it is then the map's: its labels pile up as the view moves. Dropping the
 * oldest half of everything took the status panel's heading and the Civilopedia's button labels with it - text drawn
 * once and never again - and the windows were no longer recognised. So the oldest half of the surface holding the
 * most goes, and a control's label never does. Called with the lock held.
 */
static void make_room(void)
{
    int i, k, best = -1, most = 0, drop, j = 0;

    for (i = 0; i < count; i++) {                  /* the owner with the most entries (rare: only when full) */
        int n = 0, seen = 0;

        if (entries[i].label)
            continue;
        for (k = 0; k < i && !seen; k++)
            seen = !entries[k].label && same_surface(&entries[k], entries[i].hdc, entries[i].wnd);
        if (seen)
            continue;
        for (k = i; k < count; k++)
            n += !entries[k].label && same_surface(&entries[k], entries[i].hdc, entries[i].wnd);
        if (n > most) {
            most = n;
            best = i;
        }
    }
    if (best < 0)
        return;
    {
        HDC hdc = entries[best].hdc;
        HWND wnd = entries[best].wnd;

        drop = most > MAX_ENTRIES / 4 ? most / 2 : most;
        for (i = 0; i < count; i++) {
            if (drop > 0 && !entries[i].label && same_surface(&entries[i], hdc, wnd)) {
                drop--;
                continue;
            }
            entries[j++] = entries[i];
        }
        count = j;
    }
}

static int WINAPI hook_DrawTextA(HDC hdc, LPCSTR str, int n, LPRECT rc, UINT fmt)
{
    if (str && rc && !(fmt & DT_CALCRECT) && n != 0 && str[0]) {
        RECT m = *rc, grow;
        char text[TEXT_LEN];
        int w, h;

        real_DrawTextA(hdc, str, n, &m, (fmt & ~(DT_RIGHT | DT_CENTER | DT_VCENTER | DT_BOTTOM)) | DT_CALCRECT);
        w = m.right - m.left;
        h = m.bottom - m.top;
        if (fmt & DT_RIGHT)       m.left = rc->right - w;
        else if (fmt & DT_CENTER) m.left = (rc->left + rc->right - w) / 2;
        if (fmt & DT_VCENTER)     m.top = (rc->top + rc->bottom - h) / 2;
        else if (fmt & DT_BOTTOM) m.top = rc->bottom - h;
        m.right = m.left + w;
        m.bottom = m.top + h;
        grow = m;
        InflateRect(&grow, 2, 2);                  /* shadow/outline is drawn offset by 1–2 px */
        if (n < 0 || n >= TEXT_LEN)
            n = (int)strnlen(str, TEXT_LEN - 1);
        memcpy(text, str, n);
        text[n] = 0;

        EnterCriticalSection(&lock);
        if (hdc == label_dc)
            erase_window(label_ctl);               /* the label is drawn several times (relief); keep one */
        else {
            /* New text replaces what lies under it, and its own shadow a pixel or two off. Only the same words are
               cleared from the margin: text drawn a letter at a time (the spaceship report) puts each letter within
               two pixels of the last, and a narrow "i" or "l" was cleared by the letter after it. */
            erase(hdc, &m);
            erase_text(hdc, &grow, text);
        }
        if (count >= gc_at) {                      /* clean out text for windows and surfaces that no longer exist */
            collect_garbage();
            gc_at = count + GC_STEP < MAX_ENTRIES ? count + GC_STEP : MAX_ENTRIES;
        }
        if (count == MAX_ENTRIES)                  /* still full of live text: make room where most of it is */
            make_room();
        if (count == MAX_ENTRIES) {                /* nothing to drop but labels (should not happen): the oldest half */
            memmove(entries, entries + MAX_ENTRIES / 2, sizeof(entries[0]) * (MAX_ENTRIES / 2));
            count = MAX_ENTRIES / 2;
        }
        entries[count].hdc = hdc;
        entries[count].wnd = hdc == label_dc ? label_ctl : WindowFromDC(hdc);
        entries[count].label = hdc == label_dc;
        entries[count].r = m;
        entries[count].colour = GetTextColor(hdc);
        memcpy(entries[count].text, text, sizeof(text));
        count++;
        LeaveCriticalSection(&lock);
    }
    return real_DrawTextA(hdc, str, n, rc, fmt);
}

static int WINAPI hook_FillRect(HDC hdc, const RECT *r, HBRUSH br)
{
    if (r) {
        EnterCriticalSection(&lock);
        erase(hdc, r);
        LeaveCriticalSection(&lock);
    }
    return real_FillRect(hdc, r, br);
}

static BOOL WINAPI hook_DeleteDC(HDC hdc)
{
    EnterCriticalSection(&lock);
    if (hdc == label_dc)
        label_dc = NULL;
    erase(hdc, NULL);
    LeaveCriticalSection(&lock);
    return real_DeleteDC(hdc);
}

static void __cdecl hook_fill_color(void *port, RECT *r, int color)
{
    HDC hdc = port_hdc(port);

    if (hdc && r && civ2_readable(r, sizeof(*r))) {
        EnterCriticalSection(&lock);
        erase(hdc, r);
        LeaveCriticalSection(&lock);
    }
    orig_fill_color(port, r, color);
}

static void __cdecl hook_copy_to_port(void *src, void *dst, int xs, int ys, int xd, int yd, int w, int h)
{
    HDC hdc = port_hdc(dst);

    if (hdc) {
        RECT r = { xd, yd, xd + w, yd + h };
        EnterCriticalSection(&lock);
        erase(hdc, &r);
        transfer(port_hdc(src), xs, ys, hdc, xd, yd, w, h);
        LeaveCriticalSection(&lock);
    }
    orig_copy_to_port(src, dst, xs, ys, xd, yd, w, h);
}

static BOOL WINAPI hook_BitBlt(HDC dst, int xd, int yd, int w, int h, HDC src, int xs, int ys, DWORD rop)
{
    RECT r = { xd, yd, xd + w, yd + h };


    EnterCriticalSection(&lock);
    erase(dst, &r);
    transfer(src, xs, ys, dst, xd, yd, w, h);
    LeaveCriticalSection(&lock);
    return real_BitBlt(dst, xd, yd, w, h, src, xs, ys, rop);
}

static BOOL WINAPI hook_StretchBlt(HDC dst, int xd, int yd, int wd, int hd, HDC src, int xs, int ys, int ws, int hs, DWORD rop)
{
    RECT r = { xd, yd, xd + wd, yd + hd };

    EnterCriticalSection(&lock);
    erase(dst, &r);
    if (wd == ws && hd == hs)                      /* 1:1 – the game uses StretchBlt even without scaling */
        transfer(src, xs, ys, dst, xd, yd, ws, hs);
    LeaveCriticalSection(&lock);
    return real_StretchBlt(dst, xd, yd, wd, hd, src, xs, ys, ws, hs, rop);
}

/*
 * Button labels are not drawn in the window but in a temporary DC created right after
 * the control (CreateWindowExA → CreateCompatibleDC → DrawTextA ×4 → DeleteDC) and then
 * copied with the game's own memory routines. We therefore tie the text to the control by order.
 */
static HWND WINAPI hook_CreateWindowExA(DWORD ex, LPCSTR cls, LPCSTR name, DWORD style, int x, int y, int w, int h,
                                        HWND parent, HMENU menu, HINSTANCE inst, LPVOID param)
{
    HWND hwnd = real_CreateWindowExA(ex, cls, name, style, x, y, w, h, parent, menu, inst, param);

    EnterCriticalSection(&lock);
    erase_window(hwnd);                            /* reused window handle */
    pending_ctl = ((ULONG_PTR)cls >> 16) && !strcmp(cls, "MSControlClass") ? hwnd : NULL;
    label_dc = NULL;
    LeaveCriticalSection(&lock);
    return hwnd;
}

static HDC WINAPI hook_CreateCompatibleDC(HDC ref)
{
    HDC hdc = real_CreateCompatibleDC(ref);

    EnterCriticalSection(&lock);
    erase(hdc, NULL);                              /* reused handle: start empty */
    if (pending_ctl) {
        label_dc = hdc;
        label_ctl = pending_ctl;
        pending_ctl = NULL;
    }
    LeaveCriticalSection(&lock);
    return hdc;
}

static void *patch_iat(unsigned long slot, void *hook)
{
    void *old;
    DWORD prot;

    if (!civ2_readable((void *)slot, 4))
        return NULL;
    old = *(void **)slot;
    if (!old || !VirtualProtect((void *)slot, 4, PAGE_READWRITE, &prot))
        return NULL;
    *(void **)slot = hook;
    VirtualProtect((void *)slot, 4, prot, &prot);
    return old;
}

/* Text in the window hwnd (the game's MS windows/controls): lines "x y w h text" via cb. */
int screentext_query(HWND hwnd, void (*cb)(void *ctx, const RECT *r, COLORREF colour, const char *text), void *ctx)
{
    const void *gi = hwnd ? (void *)(ULONG_PTR)GetWindowLongA(hwnd, 0xC) : NULL;   /* TGraphicsInfo*, starts with TDrawPort */
    HDC hdc = gi ? port_hdc(gi) : NULL;
    RECT client;
    int i, n = 0;

    if (!hwnd) {                                  /* debugging: all entries, x = hdc */
        EnterCriticalSection(&lock);
        for (i = 0; i < count; i++) {
            RECT r = entries[i].r;
            r.left = (LONG)(LONG_PTR)entries[i].hdc;
            cb(ctx, &r, entries[i].colour, entries[i].text);
        }
        LeaveCriticalSection(&lock);
        return count;
    }
    /* What the window shows is what fits inside it. A string wider than its control is drawn whole and measured
     * whole, but the player sees it cut off at the edge; text drawn past the window's own area is not seen at all.
     * Both are answered by clipping every entry to the client rect and dropping what falls outside it. */
    if (!GetClientRect(hwnd, &client))
        SetRect(&client, 0, 0, 0, 0);
    EnterCriticalSection(&lock);
    for (i = 0; i < count; i++)
        if (entries[i].wnd == hwnd || (!entries[i].wnd && hdc && entries[i].hdc == hdc)) {
            RECT shown;
            if (IsRectEmpty(&client))
                shown = entries[i].r;
            else if (!IntersectRect(&shown, &entries[i].r, &client))
                continue;                         /* drawn outside the window: not on screen */
            cb(ctx, &shown, entries[i].colour, entries[i].text);
            n++;
        }
    LeaveCriticalSection(&lock);
    return n;
}

void screentext_install(void)
{
    InitializeCriticalSection(&lock);
    real_DrawTextA = patch_iat(IAT_DRAWTEXTA, hook_DrawTextA);
    real_FillRect = patch_iat(IAT_FILLRECT, hook_FillRect);
    real_DeleteDC = patch_iat(IAT_DELETEDC, hook_DeleteDC);
    real_BitBlt = patch_iat(IAT_BITBLT, hook_BitBlt);
    real_StretchBlt = patch_iat(IAT_STRETCHBLT, hook_StretchBlt);
    real_CreateWindowExA = patch_iat(IAT_CREATEWINDOWEXA, hook_CreateWindowExA);
    real_CreateCompatibleDC = patch_iat(IAT_CREATECOMPATIBLEDC, hook_CreateCompatibleDC);
    orig_fill_color = civ2_hook_thunk(THUNK_FILLCOLOR, hook_fill_color);
    orig_copy_to_port = civ2_hook_thunk(THUNK_COPYTOPORT, hook_copy_to_port);
}
