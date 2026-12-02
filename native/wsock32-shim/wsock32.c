/*
 * wsock32.dll shim for Civ2 MGE / XDaemon.dll.
 *
 * XDaemon assumes Win9x-era socket buffers of 0x2000 bytes. With modern
 * defaults (64 KB+ under Wine, regardless of sysctl) the connection gets
 * stuck at "waiting for the game machine to connect". The same fix as
 * UiaPatchMultiplayer in Civ2-UI-Additions, but without patching XDaemon.dll:
 * the DLL is placed in the game directory and loaded instead of the system's wsock32
 * (WINEDLLOVERRIDES=wsock32=n,b). Everything except socket()/getsockopt() is a pure
 * forwarder to ws2_32 (see wsock32.def).
 */
#include <winsock2.h>

#define XD_BUFSIZE 0x2000

/* The game's stream sockets, so that the bytes the kernel holds for the game and the game has not read can be asked
 * for (civ2_net_unread, NETSTAT): a client that stops reading its socket - the host's words piling up unread, the
 * host's send blocked on the full window - is the campaign's "deaf" client, and the unread bytes tell it apart from
 * one that merely hears nothing. */
#define MAX_SOCKETS 32
static SOCKET game_sockets[MAX_SOCKETS];
static CRITICAL_SECTION sockets_lock;
static int sockets_lock_ready;

static void sockets_note(SOCKET s, int open)
{
    int i;

    if (!sockets_lock_ready)
        return;
    EnterCriticalSection(&sockets_lock);
    if (open) {
        for (i = 0; i < MAX_SOCKETS && game_sockets[i]; i++)
            ;
        if (i < MAX_SOCKETS)
            game_sockets[i] = s;
    } else {
        for (i = 0; i < MAX_SOCKETS; i++)
            if (game_sockets[i] == s)
                game_sockets[i] = 0;
    }
    LeaveCriticalSection(&sockets_lock);
}

/* Bytes arrived for the game's sockets and not yet read by it (the kernel's receive queues, FIONREAD), summed. */
unsigned long civ2_net_unread(void)
{
    unsigned long total = 0;
    int i;

    if (!sockets_lock_ready)
        return 0;
    EnterCriticalSection(&sockets_lock);
    for (i = 0; i < MAX_SOCKETS; i++) {
        u_long pending = 0;
        if (game_sockets[i] && ioctlsocket(game_sockets[i], FIONREAD, &pending) == 0)
            total += pending;
    }
    LeaveCriticalSection(&sockets_lock);
    return total;
}

SOCKET WINAPI shim_socket(int af, int type, int protocol)
{
    SOCKET s = socket(af, type, protocol);
    if (s != INVALID_SOCKET) {
        int val = XD_BUFSIZE;
        setsockopt(s, SOL_SOCKET, SO_SNDBUF, (const char *)&val, sizeof(val));
        setsockopt(s, SOL_SOCKET, SO_RCVBUF, (const char *)&val, sizeof(val));
        if (type == SOCK_STREAM)
            sockets_note(s, 1);
    }
    return s;
}

/* The kernel may round the requested value up; XDaemon must always see 0x2000. */
int WINAPI shim_getsockopt(SOCKET s, int level, int optname, char *optval, int *optlen)
{
    int ret = getsockopt(s, level, optname, optval, optlen);
    if (ret == 0 && level == SOL_SOCKET &&
        (optname == SO_RCVBUF || optname == SO_SNDBUF) &&
        optval && optlen && *optlen >= (int)sizeof(int) &&
        *(int *)optval > XD_BUFSIZE)
        *(int *)optval = XD_BUFSIZE;
    return ret;
}

#include "civ2bot.h"

/*
 * A slow network, for testing (debug only; civ2_net_delay_ms). XDaemon exports test hooks of its own -
 * XD_SetPacketDelay, XD_SetDebugPacketDropRate - but they are compiled out of the shipped DLL: they return 0 and
 * change nothing, measured. The game talks TCP, where loss and reordering are the kernel's business and never
 * reach the game; what a bad network does to it is latency. So the shim holds each call back instead, which is
 * enough to ask the question the sync check asks: does a side ever act on a state the other has not reached?
 */
static void net_pause(void)
{
    unsigned ms = civ2_net_delay_ms();

    if (ms)
        Sleep(ms);
}

/* Incoming network traffic wakes the game's wait loop (see peek_message_idle): XDaemon receives on its own threads and
 * the game polls, so without a wake-up the loop has to spin tightly in order not to delay the network game. */
int WINAPI shim_recv(SOCKET s, char *buf, int len, int flags)
{
    int n = recv(s, buf, len, flags);
    if (n > 0) {
        civ2_net_activity();
        net_pause();
    }
    return n;
}

int WINAPI shim_recvfrom(SOCKET s, char *buf, int len, int flags, struct sockaddr *from, int *fromlen)
{
    int n = recvfrom(s, buf, len, flags, from, fromlen);
    if (n > 0)
        civ2_net_activity();
    return n;
}

/* Sending counts too: the host sends the game state in pieces, one per iteration of the loop – if the loop sleeps 10 ms
 * per iteration a game start takes minutes instead of seconds. */
int WINAPI shim_send(SOCKET s, const char *buf, int len, int flags)
{
    civ2_net_activity();
    net_pause();
    return send(s, buf, len, flags);
}

int WINAPI shim_sendto(SOCKET s, const char *buf, int len, int flags, const struct sockaddr *to, int tolen)
{
    civ2_net_activity();
    return sendto(s, buf, len, flags, to, tolen);
}

/* A peer at the other end - one the game accepted, or one it reached - makes this a network game (civ2_network_game). */
SOCKET WINAPI shim_accept(SOCKET s, struct sockaddr *addr, int *addrlen)
{
    SOCKET c = accept(s, addr, addrlen);
    if (c != INVALID_SOCKET) {
        civ2_net_activity();
        civ2_joined_network();
        civ2_net_peer(1);
        sockets_note(c, 1);
    }
    return c;
}

int WINAPI shim_connect(SOCKET s, const struct sockaddr *name, int namelen)
{
    int r = connect(s, name, namelen);
    if (r == 0 || WSAGetLastError() == WSAEWOULDBLOCK || WSAGetLastError() == WSAEINPROGRESS) {
        civ2_net_activity();
        civ2_joined_network();
        civ2_net_peer(1);
    }
    return r;

}

/* A socket put to listening is a host opening its game to others: a network game from then on, whether or not anyone
 * joins it (a match of one seat is played as a network game so that saving and loading are the referee's alone). */
int WINAPI shim_listen(SOCKET s, int backlog)
{
    int r = listen(s, backlog);
    if (r == 0) {
        civ2_joined_network();
        civ2_hosting();
    }
    return r;
}

int WINAPI shim_closesocket(SOCKET s)
{
    civ2_net_peer(-1);
    sockets_note(s, 0);
    return closesocket(s);
}

BOOL WINAPI DllMain(HINSTANCE inst, DWORD reason, LPVOID reserved)
{
    (void)reserved;
    if (reason == DLL_PROCESS_ATTACH) {
        DisableThreadLibraryCalls(inst);
        InitializeCriticalSection(&sockets_lock);
        sockets_lock_ready = 1;
        if (civ2patch_apply())
            botserver_start();
    }
    return TRUE;
}
