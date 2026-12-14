// Network-mode nn::socket transport: the guest's BSD socket calls on real Darwin IPv4 TCP/UDP sockets (net_socket.h). Off by default.
// DM_NETWORK=lan turns on on-link LAN-isolated IPv4 sockets: IP_TTL=1, off-subnet destinations fail with ENETUNREACH, egress is pinned to the peer's interface (IP_PKTINFO /
// IP_BOUND_IF), inbound UDP datagrams and accepted TCP connections are admitted on interface/endpoints, and UDP broadcasts transmit a real IPv4 broadcast on the LAN interface
// (preserving Mac–Switch LAN play) while also fanning out unicast copies to discovered/manual peers via optional LAN hooks (dm_net_set_lan_hooks, tolerating unentitled iOS
// broadcast refusal). DM_NETWORK=online enables unrestricted IPv4 sockets without the on-link firewall or LAN discovery.
// ABI references: Atmosphere-NX socket_types.hpp / socket_errno.hpp; switchbrew/libnx socket.c. Horizon uses the BSD sockaddr (u8 length, u8 family), Linux errno numbers
// (nn::socket::Errno: EAGAIN 11, as Mario Kart 8 Deluxe's receive loop compares it), O_NONBLOCK 0x800, SOCK_NONBLOCK 0x20000000 and FreeBSD option numbers, some of which Darwin
// numbers differently (SO_NOSIGPIPE is 0x800 on Horizon, 0x1022 here). Guest structures are always copied field by field, never cast to Darwin's.
// Name resolution (hle_net_resolve.c), TLS (hle_ssl_apple.m, via dm_net_dup_native and dm_net_close_generation), LDN (hle_ldn.c) and the online services live in their own files.
#include "hle.h"
#include "online.h"
#include "hle_net.h"
#include "net_socket.h"
#include "net_vlan.h"
#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <ifaddrs.h>
#include <limits.h>
#include <net/if.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <poll.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/event.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>
__attribute__((weak)) void dm_end_on(int stage, const char *what, void (*fn)(void)) { (void)stage; (void)what; (void)fn; }   // hle_dormant.c; the net tests link this file alone
static void net_end(void);

// A blocking call waits in slices of this length, so a Close on another thread ends it with EBADF within one slice even when the socket gives no wakeup (UDP)
enum { NET_SLOTS = DM_NET_FD_END - DM_NET_FD_BASE, NX_NONBLOCK = 0x800, NX_SOCK_NONBLOCK = 0x20000000, NX_SOCK_CLOEXEC = 0x10000000, NET_SLICE_MS = 100 };
enum { NX_MSG_OOB = 1, NX_MSG_PEEK = 2, NX_MSG_DONTROUTE = 4, NX_MSG_WAITALL = 0x40, NX_MSG_DONTWAIT = 0x80, NX_MSG_NOSIGNAL = 0x20000 };
enum { NET_EVENT = 0x10, NET_UDP_MAX = 65507, NET_DROP_BATCH = 16 };
typedef struct { uint8_t len, family; uint16_t port; uint32_t address; uint8_t zero[8]; } nx_addr;
typedef struct { int64_t sec, usec; } nx_timeval;
typedef struct { int32_t fd; int16_t events, revents; } nx_pollfd;
_Static_assert(sizeof(nx_addr) == 16, "Horizon sockaddr_in");
_Static_assert(sizeof(nx_pollfd) == 8, "Horizon pollfd");

typedef enum { NET_UNCONNECTED, NET_NATIVE_PEER, NET_BROADCAST_PEER } net_connection;
// The native descriptor stays open while a guest slot is used. A call borrows a duplicate under the lock, so a Close on another thread never closes a descriptor that is in use,
// and the slot's generation tells a waiter that its socket was closed (or the slot reused) while it waited.
// type is the socket's (1 stream, 2 datagram) or NET_EVENT for an event descriptor (dm_net_eventfd below): native is then the read end of a local socket pair, peer its write
// end, and count / efd_flags the counter and its Horizon flags.
typedef struct {
    int native, used, nonblock, type, peer, efd_flags;
    uint64_t generation, count;
    int64_t send_ms, recv_ms;
    int broadcast, dontroute, ttl, connecting, connect_error;
    net_connection connection;
    uint32_t bound_addr, conn_addr;
    uint16_t conn_port;
    unsigned scope;   // the interface IP_BOUND_IF pins in LAN mode, 0 for none
    int listener;
    int no_offload;   // SO_NO_OFFLOAD (0x4000) | SO_NO_DDP (0x8000) as set: FreeBSD's offload hints, which macOS does not have (dm_net_sockopt)
} net_slot;
typedef struct { int fd, slot, nonblock, type; uint64_t generation; int64_t send_ms, recv_ms; } net_ref;
static net_slot g_net[NET_SLOTS];
static pthread_mutex_t g_net_lock = PTHREAD_MUTEX_INITIALIZER;

static dm_net_mode_t g_net_mode;
static _Atomic int g_net_known;
static pthread_once_t g_net_once = PTHREAD_ONCE_INIT;
static _Atomic(const dm_lan_hooks_t *) g_lan_hooks;
static _Atomic(dm_ldn_peers_fn) g_ldn_peers;

void dm_net_set_lan_hooks(const dm_lan_hooks_t *hooks) {
    atomic_store_explicit(&g_lan_hooks, hooks, memory_order_release);
}
void dm_net_set_ldn_peers(dm_ldn_peers_fn fn) {
    atomic_store_explicit(&g_ldn_peers, fn, memory_order_release);
}
static const dm_lan_hooks_t *net_lan_hooks(void) {
    return atomic_load_explicit(&g_lan_hooks, memory_order_acquire);
}
static void net_read_mode(void) {
    const char *s = getenv("DM_NETWORK");
    if (s && !strcmp(s, "lan")) g_net_mode = DM_NET_LAN;
    else if (s && !strcmp(s, "online")) g_net_mode = DM_NET_ONLINE;
    else if (s && !strcmp(s, "vlan") && !dm_vlan_config(NULL, NULL)) g_net_mode = DM_NET_VLAN;
    else g_net_mode = DM_NET_OFF;
    if (s && !strcmp(s, "vlan") && g_net_mode != DM_NET_VLAN) fprintf(stderr, "[dm] DM_NETWORK=vlan needs DM_VLAN_IP and DM_VLAN_RELAY: network off\n");
    if (g_net_mode == DM_NET_LAN) {
        const dm_lan_hooks_t *h = net_lan_hooks();
        if (h && h->start) h->start();
    }
    atomic_store_explicit(&g_net_known, 1, memory_order_release);
}
dm_net_mode_t dm_net_mode(void) {
    if (atomic_load_explicit(&g_net_known, memory_order_acquire)) return g_net_mode;
    pthread_once(&g_net_once, net_read_mode);
    return g_net_mode;
}
int dm_net_enabled(void) { return dm_net_mode() != DM_NET_OFF; }
int dm_net_room_gone(void) { return dm_net_vlan() && dm_vlan_config(NULL, NULL); }

// Never call net_error while holding a host mutex: dm_sk_set_errno writes guest *__errno_location().
static int net_error(int e) { dm_sk_set_errno(e); return -1; }
static int net_errno(int e) {   // Darwin's errno as Horizon's (Linux's) number
    switch (e) {
        case 0: return 0;
        case EPERM: return 1; case ENOENT: return 2; case EINTR: return 4; case EIO: return 5;
        case ENXIO: return 6; case EBADF: return 9; case EAGAIN: return 11; case ENOMEM: return 12;
        case EACCES: return 13; case EFAULT: return 14; case EBUSY: return 16; case EEXIST: return 17;
        case ENODEV: return 19; case EINVAL: return 22; case ENFILE: return 23; case EMFILE: return 24;
        case EPIPE: return 32; case ENAMETOOLONG: return 36; case ENOSYS: return 38; case EOVERFLOW: return 75;
        case ENOTSOCK: return 88; case EDESTADDRREQ: return 89; case EMSGSIZE: return 90;
        case EPROTOTYPE: return 91; case ENOPROTOOPT: return 92; case EPROTONOSUPPORT: return 93;
        case ESOCKTNOSUPPORT: return 94; case EOPNOTSUPP: return 95; case EPFNOSUPPORT: return 96;
        case EAFNOSUPPORT: return 97; case EADDRINUSE: return 98; case EADDRNOTAVAIL: return 99;
        case ENETDOWN: return 100; case ENETUNREACH: return 101; case ENETRESET: return 102;
        case ECONNABORTED: return 103; case ECONNRESET: return 104; case ENOBUFS: return 105;
        case EISCONN: return 106; case ENOTCONN: return 107; case ESHUTDOWN: return 108;
        case ETIMEDOUT: return 110; case ECONNREFUSED: return 111; case EHOSTDOWN: return 112;
        case EHOSTUNREACH: return 113; case EALREADY: return 114; case EINPROGRESS: return 115;
        case ECANCELED: return 125; default: return 5;
    }
}
static int net_host_result(int result, int err) { return result < 0 ? net_error(net_errno(err)) : result; }
static uint64_t net_ms(void) { struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t); return (uint64_t)t.tv_sec * 1000 + (uint64_t)t.tv_nsec / 1000000; }

// Returns 0 on success or a Horizon errno without setting the caller's errno (used directly by dm_net_poll for POLLNVAL, where poll itself succeeds).
// Poll, Fcntl and the event descriptor's own waits take any descriptor (any=1); socket operations take only a socket and fail on an event descriptor with ENOTSOCK (88).
static int net_borrow_raw(int guest, net_ref *r, int any) {
    if (!dm_net_owns(guest)) return 9;
    int slot = guest - DM_NET_FD_BASE;
    dm_host_mutex_lock(&g_net_lock);
    if (!g_net[slot].used) { pthread_mutex_unlock(&g_net_lock); return 9; }
    if (!any && g_net[slot].type == NET_EVENT) { pthread_mutex_unlock(&g_net_lock); return 88; }
    net_slot s = g_net[slot];
    int fd = fcntl(s.native, F_DUPFD_CLOEXEC, 0), err = errno;
    pthread_mutex_unlock(&g_net_lock);
    if (fd < 0) { int e = net_errno(err); return e ? e : 5; }
    *r = (net_ref){.fd = fd, .slot = slot, .nonblock = s.nonblock, .type = s.type,
        .generation = s.generation, .send_ms = s.send_ms, .recv_ms = s.recv_ms}; return 0;
}
static int net_borrow(int guest, net_ref *r) { int e = net_borrow_raw(guest, r, 0); return e ? net_error(e) : 0; }
static int net_borrow_any(int guest, net_ref *r) { int e = net_borrow_raw(guest, r, 1); return e ? net_error(e) : 0; }
// Hold g_net_lock only across non-blocking operations, never across readiness waits or net_error().
static net_slot *net_lock_slot(const net_ref *r) {
    dm_host_mutex_lock(&g_net_lock);
    net_slot *s = &g_net[r->slot];
    if (s->used && s->generation == r->generation) return s;
    pthread_mutex_unlock(&g_net_lock);
    net_error(9);
    return NULL;
}
static int net_live(const net_ref *r) {
    dm_host_mutex_lock(&g_net_lock);
    int live = g_net[r->slot].used && g_net[r->slot].generation == r->generation;
    pthread_mutex_unlock(&g_net_lock); return live;
}

// ---------- LAN interface and on-link admission helpers (used when dm_net_lan_isolated() holds) ----------
static int net_loopback(uint32_t addr) { return (ntohl(addr) >> 24) == 127; }
// lo0's index never changes, and if_nametoindex walks every interface: loopback traffic looks it up once
static unsigned net_lo0(void) {
    static _Atomic unsigned index;
    unsigned i = atomic_load_explicit(&index, memory_order_relaxed);
    if (!i) { i = if_nametoindex("lo0"); atomic_store_explicit(&index, i, memory_order_relaxed); }
    return i;
}
static int net_lan_name(const char *name) {
    return name && strncmp(name, "pdp", 3) && strncmp(name, "utun", 4) && strncmp(name, "ipsec", 5) &&
        strncmp(name, "awdl", 4) && strncmp(name, "llw", 3);
}
static int net_lan_address(const struct ifaddrs *p) {
    unsigned need = IFF_UP | IFF_RUNNING | IFF_BROADCAST;
    return p->ifa_addr && p->ifa_addr->sa_family == AF_INET && (p->ifa_flags & need) == need &&
        !(p->ifa_flags & (IFF_LOOPBACK | IFF_POINTOPOINT)) && net_lan_name(p->ifa_name);
}
// Exact local addresses are used for bind and for revalidating a connected socket's source.
// Directed broadcasts are recognized from current interfaces, including ones other than nifm's.
static unsigned net_local_interface(uint32_t addr, int directed) {
    if (!addr) return 0;
    if (net_loopback(addr)) return directed ? 0 : net_lo0();
    struct ifaddrs *list = NULL;
    if (getifaddrs(&list)) return 0;
    unsigned index = 0;
    for (const struct ifaddrs *p = list; p && !index; p = p->ifa_next) {
        if (!net_lan_address(p)) continue;
        uint32_t ip = ((const struct sockaddr_in *)p->ifa_addr)->sin_addr.s_addr;
        if (directed) {
            if (!p->ifa_netmask || p->ifa_netmask->sa_family != AF_INET) continue;
            uint32_t mask = ((const struct sockaddr_in *)p->ifa_netmask)->sin_addr.s_addr;
            if (!mask || ntohl(~mask) <= 1) continue;
            ip |= ~mask;
        }
        if (ip == addr) index = if_nametoindex(p->ifa_name);
    }
    freeifaddrs(list);
    return index;
}
static int net_broadcast_addr(uint32_t addr) {
    return addr == INADDR_BROADCAST || net_local_interface(addr, 1);
}
// Pure-C fallback for on-link peer interface lookup when no LAN discovery hooks are registered (e.g. unit tests or bare host).
// Excludes multicast, zero, broadcast, this device's own eligible addresses, and subnet network/broadcast addresses; prefers longest prefix.
static unsigned net_peer_interface_scan(uint32_t addr) {
    uint32_t host = ntohl(addr);
    if (!addr || addr == INADDR_BROADCAST || (host >> 28) == 0xe) return 0;
    struct ifaddrs *list = NULL;
    if (getifaddrs(&list)) return 0;
    unsigned best = 0;
    uint32_t best_mask = 0;
    int is_self = 0;
    for (const struct ifaddrs *p = list; p; p = p->ifa_next) {
        if (!net_lan_address(p)) continue;
        uint32_t ip = ((const struct sockaddr_in *)p->ifa_addr)->sin_addr.s_addr;
        if (ip == addr) { is_self = 1; break; }
        if (!p->ifa_netmask || p->ifa_netmask->sa_family != AF_INET) continue;
        uint32_t mask = ((const struct sockaddr_in *)p->ifa_netmask)->sin_addr.s_addr;
        uint32_t hmask = ntohl(mask);
        if (!mask || (~hmask) <= 1) continue;
        if ((addr & mask) != (ip & mask)) continue;
        if (addr == (ip & mask) || addr == (ip | ~mask)) continue;
        if (!best || hmask > best_mask) { best = if_nametoindex(p->ifa_name); best_mask = hmask; }
    }
    freeifaddrs(list);
    return is_self ? 0 : best;
}
// The interface traffic with addr uses in LAN mode: lo0 for loopback, otherwise the registered discovery hook's snapshot (or getifaddrs fallback).
// 0 when addr is no direct LAN peer (off-subnet, own LAN address, broadcast, multicast).
static unsigned net_peer_interface(uint32_t addr) {
    if (net_loopback(addr)) return net_lo0();
    const dm_lan_hooks_t *h = net_lan_hooks();
    if (h && h->peer_interface) return h->peer_interface(addr);
    return net_peer_interface_scan(addr);
}
static size_t net_peer_addresses(uint32_t *out, size_t capacity) {
    const dm_lan_hooks_t *h = net_lan_hooks();
    return h && h->peer_addresses ? h->peer_addresses(out, capacity) : 0;
}
// Merge discovered/manual LAN peers with active LDN room members (deduplicated) for UDP broadcast fanout.
static size_t net_fanout_peers(uint32_t *out, size_t capacity) {
    size_t n = net_peer_addresses(out, capacity);
    dm_ldn_peers_fn fn = atomic_load_explicit(&g_ldn_peers, memory_order_acquire);
    if (!fn || n >= capacity) return n;
    uint32_t extra[DM_NET_LAN_PEER_CAP];
    size_t m = fn(extra, DM_NET_LAN_PEER_CAP);
    for (size_t i = 0; i < m && n < capacity; i++) {
        uint32_t ip = extra[i];
        if (!ip) continue;
        int dup = 0;
        for (size_t j = 0; j < n; j++) if (out[j] == ip) { dup = 1; break; }
        if (!dup) out[n++] = ip;
    }
    return n;
}
unsigned dm_net_lan_peer_interface(uint32_t network_order_addr) { return net_peer_interface(network_order_addr); }
size_t dm_net_lan_peer_addresses(uint32_t *out, size_t capacity) { return net_peer_addresses(out, capacity); }
static int net_set_scope(int fd, net_slot *s, unsigned index) {
    if (s->scope == index) return 0;
    if (setsockopt(fd, IPPROTO_IP, IP_BOUND_IF, &index, sizeof index) < 0) return errno;
    s->scope = index;
    return 0;
}
static uint32_t net_source(int fd) {
    struct sockaddr_in local = {0};
    socklen_t n = sizeof local;
    return getsockname(fd, (struct sockaddr *)&local, &n) ? 0 : local.sin_addr.s_addr;
}
static int net_native_onlink(const net_slot *s) { return s->scope && net_peer_interface(s->conn_addr) == s->scope; }

// The native descriptor is always non-blocking: guest blocking calls wait here, in slices, with the guest core released (dm_thread_native_wait), as main's offline waits do.
// Every socket gets SO_NOSIGPIPE: Darwin has no MSG_NOSIGNAL, and a send to a peer that closed would otherwise raise SIGPIPE and end the process instead of returning EPIPE.
// In LAN mode, IP_TTL=1 caps egress to a single hop and IP_RECVPKTINFO delivers each UDP datagram's arrival interface for admission.
static int net_register_slot(int fd, net_slot s) {
    int one = 1, lan = dm_net_lan_isolated();
    if (fcntl(fd, F_SETFL, O_NONBLOCK) < 0 || fcntl(fd, F_SETFD, FD_CLOEXEC) < 0 ||
        setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &one, sizeof one) < 0 ||
        (lan && s.type != NET_EVENT && setsockopt(fd, IPPROTO_IP, IP_TTL, &one, sizeof one) < 0) ||
        (lan && s.type == 2 && setsockopt(fd, IPPROTO_IP, IP_RECVPKTINFO, &one, sizeof one) < 0)) {
        int e = errno; close(fd); return net_error(net_errno(e));
    }
    dm_end_on(DM_END_STOP, "the game's sockets", net_end);   // once: dm_end_on skips a function it has
    dm_host_mutex_lock(&g_net_lock);
    int i = 0; while (i < NET_SLOTS && g_net[i].used) i++;
    if (i < NET_SLOTS) {
        s.native = fd; s.used = 1; s.generation = g_net[i].generation + 1;
        s.send_ms = -1; s.recv_ms = -1;
        g_net[i] = s;
    }
    pthread_mutex_unlock(&g_net_lock);
    if (i == NET_SLOTS) { close(fd); return net_error(24); }   // EMFILE
    return DM_NET_FD_BASE + i;
}
static int net_register(int fd, int type, int nonblock) {
    return net_register_slot(fd, (net_slot){.type = type, .nonblock = nonblock, .peer = -1, .ttl = 64});
}
// Returns 0 when ready or a Horizon errno without setting the caller's errno (a partial MSG_WAITALL receive returns what it already read without clobbering errno)
static int net_wait(const net_ref *r, short events, int64_t timeout, uint64_t start) {
    int lan = dm_net_lan_isolated();
    for (;;) {
        if (lan && r->type != NET_EVENT) {
            dm_host_mutex_lock(&g_net_lock);
            net_slot *s = &g_net[r->slot];
            int live = s->used && s->generation == r->generation;
            net_connection conn = live ? s->connection : NET_UNCONNECTED;
            uint32_t conn_addr = live ? s->conn_addr : 0;
            unsigned scope = live ? s->scope : 0;
            pthread_mutex_unlock(&g_net_lock);
            if (!live) return 9;
            if (conn == NET_NATIVE_PEER && (!scope || net_peer_interface(conn_addr) != scope)) return 101;   // ENETUNREACH
        } else if (!net_live(r)) return 9;
        int slice = NET_SLICE_MS;
        if (timeout >= 0) {
            uint64_t elapsed = net_ms() - start;
            if (elapsed >= (uint64_t)timeout) return 11;
            if ((uint64_t)slice > (uint64_t)timeout - elapsed) slice = (int)((uint64_t)timeout - elapsed);
        }
        struct pollfd p = {.fd = r->fd, .events = events};
        dm_thread_native_wait(1); int count = poll(&p, 1, slice), err = errno; dm_thread_native_wait(0);
        if (count < 0 && err == EINTR) continue;   // the host's pause and lifecycle signals are not the guest's interrupts
        if (count < 0) { int e = net_errno(err); return e ? e : 5; }
        if (!net_live(r)) return 9;
        if (count) return 0;
    }
}

static int net_addr_in(const void *p, unsigned n, struct sockaddr_in *out) {
    if (!p) return net_error(14);
    if (n < sizeof(nx_addr)) return net_error(22);
    nx_addr a; memcpy(&a, p, sizeof a);
    if (a.family != 2) return net_error(97);   // EAFNOSUPPORT
    // The length byte inside the sockaddr is not validated, as Horizon's bsd service (FreeBSD's bind/connect) takes the caller's length argument and ignores sa_len:
    // Portal 2's engine binds a sockaddr_in whose sin_len is an uninitialized stack byte (0x80 on the run that crashed), which real hardware accepts
    memset(out, 0, sizeof *out); out->sin_len = sizeof *out; out->sin_family = AF_INET;
    out->sin_port = a.port; out->sin_addr.s_addr = a.address; return 0;
}
// Copies at most the caller's capacity and returns the full length, as BSD does for a short buffer
static void net_addr_out(void *p, unsigned *n, const struct sockaddr_in *in) {
    if (!p || !n) return;
    nx_addr a = {.len = sizeof a, .family = 2, .port = in->sin_port, .address = in->sin_addr.s_addr};
    unsigned count = *n < sizeof a ? *n : (unsigned)sizeof a; memcpy(p, &a, count); *n = sizeof a;
}

static void net_vlan_out(void *addr, unsigned *len, uint32_t address, uint16_t port) {
    struct sockaddr_in a = {.sin_len = sizeof a, .sin_family = AF_INET, .sin_port = port, .sin_addr.s_addr = address};
    net_addr_out(addr, len, &a);
}
// What a room socket exchanged with each player: datagrams each way and when the last one came. A peer the game still sends to but has not heard for NET_QUIET_MS is
// logged once (and again when it is heard), and Close logs the totals, so a session that ended shows whether the game had stopped hearing the other side
#ifndef NET_QUIET_MS
#define NET_QUIET_MS 3000
#endif
enum { NET_PEERS = 8 };
typedef struct { uint32_t address; int quiet; uint64_t in, out, heard_ms; } net_peer;
static net_peer g_peers[NET_SLOTS][NET_PEERS];
static net_peer *net_peer_of(int slot, uint32_t address) {   // under g_net_lock
    net_peer *p = g_peers[slot];
    for (int i = 0; i < NET_PEERS; i++) if (p[i].address == address) return &p[i];
    for (int i = 0; i < NET_PEERS; i++) if (!p[i].address) { p[i] = (net_peer){.address = address}; return &p[i]; }
    return NULL;
}
static void net_ip_text(uint32_t address, char out[16]) {
    uint32_t h = ntohl(address);
    snprintf(out, 16, "%u.%u.%u.%u", h >> 24, h >> 16 & 255, h >> 8 & 255, h & 255);
}
static void net_peer_count(const net_ref *r, uint32_t address, int heard) {
    if (dm_vlan_broadcast(address)) return;
    uint64_t now = net_ms(), silent = 0, in = 0, out = 0;
    int told = 0;
    net_slot *s = net_lock_slot(r);
    if (!s) return;
    net_peer *p = net_peer_of(r->slot, address);
    if (p && heard) {
        if (p->quiet) { told = 2; silent = now - p->heard_ms; }
        p->in++; p->heard_ms = now; p->quiet = 0;
    } else if (p) {
        p->out++;
        if (p->in && !p->quiet && now - p->heard_ms > NET_QUIET_MS) { p->quiet = 1; told = 1; silent = now - p->heard_ms; }
    }
    if (p) { in = p->in; out = p->out; }
    pthread_mutex_unlock(&g_net_lock);
    if (!told) return;
    char ip[16]; net_ip_text(address, ip);
    if (told == 1) LOG("net: socket %d has heard nothing from %s for %.1f s while sending to it (%llu in, %llu out)", DM_NET_FD_BASE + r->slot, ip,
                       silent / 1000.0, (unsigned long long)in, (unsigned long long)out);
    else LOG("net: socket %d hears %s again after %.1f s", DM_NET_FD_BASE + r->slot, ip, silent / 1000.0);
}
static void net_peers_take(int slot, net_peer out[NET_PEERS]) {   // under g_net_lock
    memcpy(out, g_peers[slot], sizeof g_peers[slot]);
    memset(g_peers[slot], 0, sizeof g_peers[slot]);
}
static void net_peers_closed(int guest, const net_peer p[NET_PEERS]) {
    char line[640] = ""; uint64_t now = net_ms();
    for (int i = 0; i < NET_PEERS; i++) if (p[i].address) {
        char ip[16], heard[32] = "never", one[96];
        net_ip_text(p[i].address, ip);
        if (p[i].in) snprintf(heard, sizeof heard, "%.1f s before", (now - p[i].heard_ms) / 1000.0);
        snprintf(one, sizeof one, "%s%s %llu in, %llu out, last heard %s", *line ? "; " : "", ip, (unsigned long long)p[i].in,
                 (unsigned long long)p[i].out, heard);
        strlcat(line, one, sizeof line);
    }
    if (*line) LOG("net: socket %d closed: %s", guest, line);
}
static int net_vlan_bind(const net_ref *r, const struct sockaddr_in *a) {
    uint32_t self;
    if (dm_vlan_config(&self, NULL)) return ENETDOWN;
    if (a->sin_addr.s_addr && a->sin_addr.s_addr != self && !net_loopback(a->sin_addr.s_addr)) return EADDRNOTAVAIL;
    return dm_vlan_bind(r->fd, a->sin_port) < 0 ? errno : 0;
}
static int net_vlan_connect(const net_ref *r, const struct sockaddr_in *a) {
    if (!dm_vlan_member(a->sin_addr.s_addr)) return ENETUNREACH;
    if (r->type == 2) {
        net_slot *s = net_lock_slot(r);
        if (!s) return EBADF;
        s->connection = NET_BROADCAST_PEER; s->conn_addr = a->sin_addr.s_addr; s->conn_port = a->sin_port;
        pthread_mutex_unlock(&g_net_lock);
        return 0;
    }
    int err = dm_vlan_connect(r->fd, a->sin_addr.s_addr, a->sin_port) < 0 ? errno : 0;
    if (err == EINPROGRESS && !r->nonblock) {
        int w = net_wait(r, POLLOUT, r->send_ms, net_ms());
        if (w) return -w;
        socklen_t n = sizeof err;
        if (getsockopt(r->fd, SOL_SOCKET, SO_ERROR, &err, &n) < 0) err = errno;
    }
    if (!err || err == EINPROGRESS) {
        net_slot *s = net_lock_slot(r);
        if (!s) return EBADF;
        s->connection = NET_NATIVE_PEER; s->conn_addr = a->sin_addr.s_addr; s->conn_port = a->sin_port;
        pthread_mutex_unlock(&g_net_lock);
    }
    return err;
}
static int net_vlan_accept(const net_ref *r, void *addr, unsigned *len) {
    uint64_t start = net_ms();
    for (;;) {
        int fd = accept(r->fd, NULL, NULL), err = errno;
        if (fd >= 0) {
            uint32_t from = 0; uint16_t port = 0;
            if (dm_vlan_accepted(fd, &from, &port) < 0) { close(fd); continue; }
            net_slot child = {.type = 1, .nonblock = r->nonblock, .peer = -1, .ttl = 64, .connection = NET_NATIVE_PEER,
                .conn_addr = from, .conn_port = port};
            int result = net_register_slot(fd, child);
            if (result >= 0) net_vlan_out(addr, len, from, port);
            return result;
        }
        if (err != EAGAIN || r->nonblock) return net_error(net_errno(err));
        int w = net_wait(r, POLLIN, r->recv_ms, start);
        if (w) return net_error(w);
    }
}
static int net_vlan_name(const net_ref *r, void *addr, unsigned *len, int peer) {
    if (peer) {
        net_slot *s = net_lock_slot(r);
        if (!s) return -1;
        net_connection c = s->connection; uint32_t a = s->conn_addr; uint16_t p = s->conn_port;
        pthread_mutex_unlock(&g_net_lock);
        if (c == NET_UNCONNECTED) return net_error(107);   // ENOTCONN
        net_vlan_out(addr, len, a, p);
        return 0;
    }
    struct sockaddr_in a = {0}; socklen_t n = sizeof a;
    if (getsockname(r->fd, (struct sockaddr *)&a, &n) < 0) return net_error(net_errno(errno));
    uint32_t self = 0;
    (void)dm_vlan_config(&self, NULL);
    net_vlan_out(addr, len, a.sin_port ? self : 0, a.sin_port);
    return 0;
}
static long net_vlan_send(const net_ref *r, const void *buf, unsigned long len, int hostflags, int dontwait, const struct sockaddr_in *to) {
    uint32_t address; uint16_t port;
    if (to) { address = to->sin_addr.s_addr; port = to->sin_port; }
    else {
        net_slot *s = net_lock_slot(r);
        if (!s) return -1;
        net_connection c = s->connection; address = s->conn_addr; port = s->conn_port;
        pthread_mutex_unlock(&g_net_lock);
        if (c == NET_UNCONNECTED) return net_error(89);   // EDESTADDRREQ
    }
    if (!dm_vlan_member(address)) return net_error(101);   // ENETUNREACH
    uint64_t start = net_ms();
    for (;;) {
        ssize_t sent = dm_vlan_sendto(r->fd, buf, len, hostflags, address, port); int err = errno;
        if (sent >= 0) { net_peer_count(r, address, 0); return (long)sent; }
        if (err != EAGAIN || r->nonblock || dontwait) return net_error(net_errno(err));
        int w = net_wait(r, POLLOUT, r->send_ms, start);
        if (w) return net_error(w);
    }
}
static long net_vlan_recv(const net_ref *r, void *buf, unsigned long len, int hostflags, int dontwait, void *addr, unsigned *addrlen) {
    uint64_t start = net_ms();
    net_slot *s = net_lock_slot(r);
    if (!s) return -1;
    net_connection c = s->connection; uint32_t want = s->conn_addr; uint16_t want_port = s->conn_port;
    pthread_mutex_unlock(&g_net_lock);
    for (;;) {
        dm_guest_write_prepare(buf, len);
        uint32_t from = 0; uint16_t port = 0;
        ssize_t got = dm_vlan_recvfrom(r->fd, buf, len, hostflags | MSG_DONTWAIT, &from, &port); int err = errno;
        if (got >= 0) {
            if (c != NET_UNCONNECTED && !dm_vlan_broadcast(want) && (from != want || port != want_port)) {
                if (hostflags & MSG_PEEK) (void)dm_vlan_recvfrom(r->fd, NULL, 0, MSG_DONTWAIT, &from, &port);
                continue;
            }
            if (addr) net_vlan_out(addr, addrlen, from, port);
            if (!(hostflags & MSG_PEEK)) net_peer_count(r, from, 1);
            return (long)got;
        }
        if (err != EAGAIN || r->nonblock || dontwait) return net_error(net_errno(err));
        int w = net_wait(r, POLLIN, r->recv_ms, start);
        if (w) return net_error(w);
    }
}

int dm_net_socket(int family, int type, int protocol) {
    if (family != 2) return net_error(97);
    unsigned flags = (unsigned)type & ~0xfu; int base = type & 0xf;
    if (flags & ~(unsigned)(NX_SOCK_NONBLOCK | NX_SOCK_CLOEXEC)) return net_error(22);
    if (base != 1 && base != 2) return net_error(94);   // ESOCKTNOSUPPORT: SOCK_STREAM and SOCK_DGRAM only
    if (protocol && protocol != (base == 1 ? 6 : 17)) return net_error(93);
    int fd = socket(AF_INET, base == 1 ? SOCK_STREAM : SOCK_DGRAM, protocol), err = errno;
    return fd < 0 ? net_error(net_errno(err)) : net_register(fd, base, !!(flags & NX_SOCK_NONBLOCK));
}
int dm_net_close(int guest) {
    if (!dm_net_owns(guest)) return net_error(9);
    int slot = guest - DM_NET_FD_BASE;
    dm_host_mutex_lock(&g_net_lock);
    if (!g_net[slot].used) { pthread_mutex_unlock(&g_net_lock); return net_error(9); }
    int fd = g_net[slot].native, peer = g_net[slot].peer; g_net[slot].used = 0;
    net_peer peers[NET_PEERS]; net_peers_take(slot, peers);
    pthread_mutex_unlock(&g_net_lock);
    net_peers_closed(guest, peers);
    if (peer >= 0) close(peer);   // an event descriptor's write end
    // shutdown reaches the socket under every duplicate: a TCP waiter on another thread wakes now rather than at its next slice
    shutdown(fd, SHUT_RDWR); int result = close(fd), err = errno;
    return net_host_result(result, err);
}
// The session's end (DM_END_STOP, the guest threads paused): every socket the game left open is closed as a Close would, which also ends a wait on it (shutdown). A TLS connection
// (hle_ssl_apple.m) runs on a duplicate of its own
static void net_end(void) {
    for (int i = 0; i < NET_SLOTS; i++) {
        pthread_mutex_lock(&g_net_lock); int used = g_net[i].used; pthread_mutex_unlock(&g_net_lock);
        if (used) dm_net_close(DM_NET_FD_BASE + i);
    }
}
// nn::ssl's Connection runs TLS on a duplicate of the socket's native descriptor, so a Close on another thread never closes a descriptor TLS is using, and Destroy closes
// the guest's socket only while its slot still holds that same socket generation. Neither helper clobbers guest socket errno.
int dm_net_dup_native(int guest, uint64_t *generation) {
    net_ref r;
    if (net_borrow_raw(guest, &r, 0)) return -1;
    if (generation) *generation = r.generation;
    return r.fd;
}
int dm_net_close_generation(int guest, uint64_t generation) {
    if (!dm_net_owns(guest)) return -1;
    int slot = guest - DM_NET_FD_BASE;
    dm_host_mutex_lock(&g_net_lock);
    if (!g_net[slot].used || g_net[slot].type == NET_EVENT || g_net[slot].generation != generation) {
        pthread_mutex_unlock(&g_net_lock);
        return -1;
    }
    int fd = g_net[slot].native; g_net[slot].used = 0;   // checked and released under one lock: a Close and reuse on another thread cannot come between
    net_peer peers[NET_PEERS]; net_peers_take(slot, peers);
    pthread_mutex_unlock(&g_net_lock);
    shutdown(fd, SHUT_RDWR);
    return close(fd) < 0 ? -1 : 0;
}
int dm_net_bind(int guest, const void *addr, unsigned len) {
    struct sockaddr_in a; if (net_addr_in(addr, len, &a)) return -1;
    net_ref r; if (net_borrow(guest, &r)) return -1;
    if (dm_net_vlan()) {
        int err = net_vlan_bind(&r, &a); close(r.fd);
        return err ? net_error(net_errno(err)) : 0;
    }
    if (!dm_net_lan_isolated()) {
        int result = bind(r.fd, (struct sockaddr *)&a, sizeof a), err = errno; close(r.fd);
        return net_host_result(result, err);
    }
    unsigned scope = net_local_interface(a.sin_addr.s_addr, 0);
    net_slot *s = net_lock_slot(&r);
    if (!s) { close(r.fd); return -1; }
    unsigned previous = s->scope;
    int err = a.sin_addr.s_addr && !scope ? EADDRNOTAVAIL : 0;
    if (!err && (s->connection == NET_NATIVE_PEER || s->listener)) err = EINVAL;
    if (!err) err = net_set_scope(r.fd, s, scope);
    if (!err && bind(r.fd, (struct sockaddr *)&a, sizeof a) < 0) err = errno;
    if (!err) s->bound_addr = a.sin_addr.s_addr;
    else (void)net_set_scope(r.fd, s, previous);
    pthread_mutex_unlock(&g_net_lock);
    close(r.fd);
    return err ? net_error(net_errno(err)) : 0;
}
// LAN-mode connect: index is the destination's on-link interface, or 0 for a virtual UDP broadcast peer
static int net_connect_lan_locked(int fd, net_slot *s, const struct sockaddr_in *a, unsigned index, int broadcast, unsigned local_scope) {
    if (s->listener) return EOPNOTSUPP;
    if (s->connecting) return EALREADY;
    if (!index && (!broadcast || s->type != 2)) return ENETUNREACH;
    uint32_t dest = a->sin_addr.s_addr;
    if (s->bound_addr && (!local_scope || (index && local_scope != index))) return EADDRNOTAVAIL;
    if (s->connection == NET_NATIVE_PEER) {
        if (s->type == 1) {
            struct tcp_connection_info info;
            socklen_t n = sizeof info;
            if (getsockopt(fd, IPPROTO_TCP, TCP_CONNECTION_INFO, &info, &n) < 0) return errno;
            enum { NET_TCPS_CLOSED = 0, NET_TCPS_SYN_SENT = 2, NET_TCPS_SYN_RECEIVED = 3 };
            if (info.tcpi_state == NET_TCPS_SYN_SENT || info.tcpi_state == NET_TCPS_SYN_RECEIVED) return EALREADY;
            if (info.tcpi_state != NET_TCPS_CLOSED) return EISCONN;
        } else {
            // AF_UNSPEC cannot disconnect IPv4 on Darwin. disconnectx keeps the port and clears the source.
            if (disconnectx(fd, SAE_ASSOCID_ANY, SAE_CONNID_ANY) < 0) return errno;
        }
        s->connection = NET_UNCONNECTED;
    }
    if (!index) {
        int err = net_set_scope(fd, s, local_scope);
        if (err) return err;
        s->connection = NET_BROADCAST_PEER;
        s->conn_addr = dest;
        s->conn_port = a->sin_port;
        return 0;
    }
    int err = net_set_scope(fd, s, index);
    if (err) return err;
    if (connect(fd, (const struct sockaddr *)a, sizeof *a) < 0) {
        err = errno;
        if (s->type != 1 || err != EINPROGRESS) {
            (void)net_set_scope(fd, s, local_scope);
            return err;
        }
    }
    s->connection = NET_NATIVE_PEER;
    s->conn_addr = dest;
    s->conn_port = a->sin_port;
    if (s->type == 2 && s->bound_addr && net_source(fd) != s->bound_addr) {
        if (!disconnectx(fd, SAE_ASSOCID_ANY, SAE_CONNID_ANY)) s->connection = NET_UNCONNECTED;
        return EADDRNOTAVAIL;
    }
    return err;
}
int dm_net_connect(int guest, const void *addr, unsigned len) {
    struct sockaddr_in a; if (net_addr_in(addr, len, &a)) return -1;
    net_ref r; if (net_borrow(guest, &r)) return -1;
    if (dm_net_vlan()) {
        int err = net_vlan_connect(&r, &a); close(r.fd);
        if (err < 0) return net_error(-err);
        return err ? net_error(net_errno(err)) : 0;
    }
    if (!dm_net_lan_isolated()) {
        uint64_t start = net_ms(); int result = connect(r.fd, (struct sockaddr *)&a, sizeof a), err = errno;
        if (result < 0 && err == EINPROGRESS && !r.nonblock) {   // a blocking connect: wait for the handshake, then report its own result
            int w = net_wait(&r, POLLOUT, r.send_ms, start);
            if (w) result = net_error(w);
            else {
                socklen_t n = sizeof err; if (getsockopt(r.fd, SOL_SOCKET, SO_ERROR, &err, &n) < 0) err = errno;
                result = err ? net_error(net_errno(err)) : 0;
            }
        } else result = net_host_result(result, err);
        close(r.fd); return result;
    }
    // Resolve destination and bound-interface scopes unlocked before locking g_net_lock
    unsigned index = net_peer_interface(a.sin_addr.s_addr);
    int broadcast = !index && net_broadcast_addr(a.sin_addr.s_addr);
    net_slot *s = net_lock_slot(&r);
    if (!s) { close(r.fd); return -1; }
    uint32_t bound_addr = s->bound_addr;
    pthread_mutex_unlock(&g_net_lock);
    unsigned local_scope = net_local_interface(bound_addr, 0);
    s = net_lock_slot(&r);
    if (!s) { close(r.fd); return -1; }
    int err = net_connect_lan_locked(r.fd, s, &a, index, broadcast, local_scope);
    int wait = err == EINPROGRESS && r.type == 1 && !r.nonblock;
    if (wait) { s->connecting = 1; s->connect_error = 0; }
    pthread_mutex_unlock(&g_net_lock);
    int wait_err = 0;
    if (wait) {
        wait_err = net_wait(&r, POLLOUT, r.send_ms, net_ms());
        s = net_lock_slot(&r);
        if (s) {
            uint32_t conn_addr = s->conn_addr;
            unsigned scope = s->scope;
            if (!wait_err) {
                socklen_t n = sizeof err;
                if (getsockopt(r.fd, SOL_SOCKET, SO_ERROR, &err, &n) < 0) err = errno;
                if (!err) err = s->connect_error;
                n = sizeof a;
                if (!err && getpeername(r.fd, (struct sockaddr *)&a, &n) < 0) err = errno;
            }
            s->connecting = 0;
            pthread_mutex_unlock(&g_net_lock);
            if (!wait_err && !err && (!scope || net_peer_interface(conn_addr) != scope)) err = ENETUNREACH;
            if (wait_err || err) {
                dm_host_mutex_lock(&g_net_lock);
                if (g_net[r.slot].used && g_net[r.slot].generation == r.generation) g_net[r.slot].connection = NET_UNCONNECTED;
                pthread_mutex_unlock(&g_net_lock);
            }
        } else { close(r.fd); return -1; }
    }
    close(r.fd);
    if (wait_err) return net_error(wait_err);
    return err ? net_error(net_errno(err)) : 0;
}
int dm_net_listen(int guest, int backlog) {
    net_ref r; if (net_borrow(guest, &r)) return -1;
    if (!dm_net_lan_isolated()) {
        int result = listen(r.fd, backlog), err = errno; close(r.fd); return net_host_result(result, err);
    }
    net_slot *s = net_lock_slot(&r);
    if (!s) { close(r.fd); return -1; }
    int err = s->type != 1 || s->connection != NET_UNCONNECTED ? EOPNOTSUPP : listen(r.fd, backlog) < 0 ? errno : 0;
    if (!err) s->listener = 1;
    pthread_mutex_unlock(&g_net_lock);
    close(r.fd); return err ? net_error(net_errno(err)) : 0;
}
// Admits an accepted TCP connection in LAN mode based on its peer and local endpoints (Darwin reports no arrival interface for TCP)
static unsigned net_inbound_interface(int fd, uint32_t peer) {
    unsigned index = net_peer_interface(peer);
    uint32_t local = index ? net_source(fd) : 0;
    return local && net_local_interface(local, 0) == index ? index : 0;
}
int dm_net_accept(int guest, void *addr, unsigned *len) {
    if (addr && !len) return net_error(14);
    net_ref r; if (net_borrow(guest, &r)) return -1;
    uint64_t start = net_ms();
    if (dm_net_vlan()) { int result = net_vlan_accept(&r, addr, len); close(r.fd); return result; }
    if (!dm_net_lan_isolated()) {
        int fd; struct sockaddr_in a = {0};
        for (;;) {
            socklen_t n = sizeof a; fd = accept(r.fd, (struct sockaddr *)&a, &n); int err = errno;
            if (fd >= 0) break;
            if (err != EAGAIN || r.nonblock) { net_error(net_errno(err)); break; }
            int w = net_wait(&r, POLLIN, r.recv_ms, start);
            if (w) { net_error(w); break; }
        }
        close(r.fd);
        if (fd < 0) return -1;
        int result = net_register(fd, 1, r.nonblock);
        if (result >= 0) net_addr_out(addr, len, &a);
        return result;
    }
    int result = -1;
    for (;;) {
        net_slot *s = net_lock_slot(&r);
        if (!s) break;
        net_slot child = {.type = 1, .nonblock = s->nonblock, .peer = -1, .connection = NET_NATIVE_PEER,
            .dontroute = s->dontroute, .ttl = s->ttl, .broadcast = s->broadcast, .no_offload = s->no_offload};
        pthread_mutex_unlock(&g_net_lock);
        struct sockaddr_in a = {0};
        socklen_t n = sizeof a;
        int fd = accept(r.fd, (struct sockaddr *)&a, &n), err = errno;
        if (fd >= 0) {
            unsigned index = n == sizeof a && a.sin_family == AF_INET ? net_inbound_interface(fd, a.sin_addr.s_addr) : 0;
            if (!index || setsockopt(fd, IPPROTO_IP, IP_BOUND_IF, &index, sizeof index) < 0) { close(fd); continue; }
            child.scope = index; child.conn_addr = a.sin_addr.s_addr; child.conn_port = a.sin_port;
            result = net_register_slot(fd, child);
            if (result >= 0) net_addr_out(addr, len, &a);
            break;
        }
        if (err != EAGAIN || child.nonblock) { net_error(net_errno(err)); break; }
        int w = net_wait(&r, POLLIN, r.recv_ms, start);
        if (w) { net_error(w); break; }
    }
    close(r.fd);
    return result;
}
int dm_net_name(int guest, void *addr, unsigned *len, int peer) {
    if (!addr || !len) return net_error(14);
    net_ref r; if (net_borrow(guest, &r)) return -1;
    if (dm_net_vlan()) { int result = net_vlan_name(&r, addr, len, peer); close(r.fd); return result; }
    if (!dm_net_lan_isolated()) {
        struct sockaddr_in a = {0}; socklen_t n = sizeof a;
        int result = peer ? getpeername(r.fd, (struct sockaddr *)&a, &n) : getsockname(r.fd, (struct sockaddr *)&a, &n), err = errno; close(r.fd);
        if (result >= 0) net_addr_out(addr, len, &a);
        return net_host_result(result, err);
    }
    net_slot *s = net_lock_slot(&r);
    if (!s) { close(r.fd); return -1; }
    struct sockaddr_in a = {0};
    socklen_t n = sizeof a;
    int err = 0;
    if (peer && r.type == 2) {
        if (s->connection == NET_UNCONNECTED) err = ENOTCONN;
        else { a.sin_addr.s_addr = s->conn_addr; a.sin_port = s->conn_port; }
    } else if (peer ? getpeername(r.fd, (struct sockaddr *)&a, &n) : getsockname(r.fd, (struct sockaddr *)&a, &n)) err = errno;
    else if (!peer && s->bound_addr) a.sin_addr.s_addr = s->bound_addr;
    pthread_mutex_unlock(&g_net_lock);
    close(r.fd);
    if (err) return net_error(net_errno(err));
    net_addr_out(addr, len, &a);
    return 0;
}
int dm_net_shutdown(int guest, int how) {
    if (how < 0 || how > 2) return net_error(22);
    net_ref r; if (net_borrow(guest, &r)) return -1;
    static const int methods[] = {SHUT_RD, SHUT_WR, SHUT_RDWR};
    if (dm_net_lan_isolated()) {
        // Under g_net_lock so a read shutdown never falls between a UDP receive's peek and consume (net_udp_head)
        net_slot *s = net_lock_slot(&r);
        if (!s) { close(r.fd); return -1; }
        int result = shutdown(r.fd, methods[how]), err = errno;
        pthread_mutex_unlock(&g_net_lock);
        close(r.fd); return net_host_result(result, err);
    }
    int result = shutdown(r.fd, methods[how]), err = errno; close(r.fd); return net_host_result(result, err);
}
// Commands as in main's offline service: 1 F_GETFD, 2 F_SETFD, 3 F_GETFL, 4 F_SETFL. Only O_NONBLOCK is a status flag here; the access-mode bits a caller carries over
// from F_GETFL (NEX passes O_RDWR | O_NONBLOCK, 0x802) are accepted and ignored
int dm_net_fcntl(int guest, int cmd, int value) {
    net_ref r; if (net_borrow_any(guest, &r)) return -1;
    close(r.fd);
    if (cmd == 1) return 1;   // FD_CLOEXEC
    if (cmd == 2) return 0;
    if (cmd == 3) return r.nonblock ? NX_NONBLOCK | 2 : 2;   // O_RDWR
    if (cmd != 4) return net_error(22);
    if ((unsigned)value & ~(unsigned)(NX_NONBLOCK | 3)) return net_error(22);
    dm_host_mutex_lock(&g_net_lock);
    int live = g_net[r.slot].used && g_net[r.slot].generation == r.generation;
    if (live) g_net[r.slot].nonblock = !!(value & NX_NONBLOCK);
    pthread_mutex_unlock(&g_net_lock); return live ? 0 : net_error(9);
}
static int net_message_flags(int flags, int sending) {
    if ((unsigned)flags & ~(unsigned)(NX_MSG_OOB | NX_MSG_PEEK | NX_MSG_DONTROUTE | NX_MSG_WAITALL | NX_MSG_DONTWAIT | (sending ? NX_MSG_NOSIGNAL : 0))) return net_error(95);
    if (sending && (flags & (NX_MSG_PEEK | NX_MSG_WAITALL))) return net_error(95);
    if ((flags & NX_MSG_PEEK) && (flags & NX_MSG_WAITALL)) return net_error(95);
    int out = 0;
    if (flags & NX_MSG_OOB) out |= MSG_OOB;
    if (flags & NX_MSG_PEEK) out |= MSG_PEEK;
    // In LAN mode, DONTROUTE is implicit (IP_TTL=1 + scoped routing); Darwin's MSG_DONTROUTE bypasses IP_BOUND_IF.
    if ((flags & NX_MSG_DONTROUTE) && !dm_net_lan_isolated()) out |= MSG_DONTROUTE;
    return out;   // DONTWAIT, WAITALL and blocking are handled around the non-blocking native call; NOSIGNAL always holds (SO_NOSIGPIPE)
}

typedef union {
    struct cmsghdr align;
    unsigned char bytes[CMSG_SPACE(sizeof(struct in_pktinfo))];
} net_pktinfo;

static inline ssize_t net_recv_nowait(int fd, void *buf, size_t len, int flags) {
    // clang-tidy treats recv as blocking even with MSG_DONTWAIT.
    return recv(fd, buf, len, flags | MSG_DONTWAIT);   // NOLINT(clang-analyzer-unix.BlockInCriticalSection): MSG_DONTWAIT makes this receive nonblocking
}

// LAN-mode UDP admission: peek source + IP_PKTINFO before copying into guest memory; drop ineligible datagrams.
// Returns 0 when an eligible datagram heads the queue, -1 at read-shutdown EOF, else a Darwin errno.
static int net_udp_head(int fd, const net_slot *s, struct sockaddr_in *from) {
    for (int i = 0; i < NET_DROP_BATCH; i++) {
        char byte; struct iovec io = {&byte, 1}; net_pktinfo control;
        struct msghdr msg = {.msg_name = from, .msg_namelen = sizeof *from, .msg_iov = &io, .msg_iovlen = 1,
            .msg_control = control.bytes, .msg_controllen = sizeof control.bytes};
        ssize_t got = recvmsg(fd, &msg, MSG_PEEK | MSG_DONTWAIT);
        if (got < 0) return errno;
        if (!got && !msg.msg_namelen && !msg.msg_controllen) return -1;
        struct cmsghdr *cmsg = CMSG_FIRSTHDR(&msg);
        if (msg.msg_namelen == sizeof *from && from->sin_family == AF_INET && !(msg.msg_flags & MSG_CTRUNC) &&
            cmsg && cmsg->cmsg_level == IPPROTO_IP && cmsg->cmsg_type == IP_PKTINFO &&
            cmsg->cmsg_len == CMSG_LEN(sizeof(struct in_pktinfo))) {
            struct in_pktinfo info; memcpy(&info, CMSG_DATA(cmsg), sizeof info);
            uint32_t source = from->sin_addr.s_addr;
            if (info.ipi_ifindex && info.ipi_ifindex == net_peer_interface(source) &&
                (!s->bound_addr || s->bound_addr == info.ipi_addr.s_addr) &&
                (s->connection != NET_NATIVE_PEER ||
                 (info.ipi_ifindex == s->scope && source == s->conn_addr && from->sin_port == s->conn_port))) return 0;
        }
        // Hold g_net_lock so peek + drop is atomic.
        if (net_recv_nowait(fd, &byte, sizeof byte, 0) < 0) return errno;
    }
    return EAGAIN;
}
long dm_net_recv(int guest, void *buf, unsigned long len, int flags, void *addr, unsigned *addrlen) {
    if ((!buf && len) || (addr && !addrlen)) return net_error(14);
    if (len > SSIZE_MAX) return net_error(22);
    int hostflags = net_message_flags(flags, 0); if (hostflags < 0) return -1;
    net_ref r; if (net_borrow(guest, &r)) return -1;
    uint64_t start = net_ms(); long result = -1; size_t total = 0; struct sockaddr_in a = {0};
    if (dm_net_vlan() && r.type == 2) {
        result = net_vlan_recv(&r, buf, len, hostflags, !!(flags & NX_MSG_DONTWAIT), addr, addrlen); close(r.fd); return result;
    }
    if (!dm_net_lan_isolated()) {
        int have_addr = 0;
        for (;;) {
            dm_guest_write_prepare(buf ? (char *)buf + total : NULL, len - total);
            socklen_t n = sizeof a;
            ssize_t got = recvfrom(r.fd, buf ? (char *)buf + total : NULL, len - total, hostflags, addr ? (struct sockaddr *)&a : NULL, addr ? &n : NULL); int err = errno;
            if (got >= 0) {
                total += (size_t)got; result = (long)total;
                if (addr && r.type == 2 && n == sizeof a && a.sin_family == AF_INET) have_addr = 1;
                if (!got || r.type != 1 || !(flags & NX_MSG_WAITALL) || r.nonblock || (flags & NX_MSG_DONTWAIT) || total == len) break;
                continue;
            }
            if (err != EAGAIN || r.nonblock || (flags & NX_MSG_DONTWAIT)) { if (!total) result = net_error(net_errno(err)); break; }
            int w = net_wait(&r, POLLIN, r.recv_ms, start);
            if (w) { if (!total) result = net_error(w); break; }
        }
        close(r.fd);
        if (addr && result >= 0) {
            if (have_addr) net_addr_out(addr, addrlen, &a);
            else *addrlen = 0;
        }
        return result;
    }
    int eof = 0;
    for (;;) {
        char *out = buf ? (char *)buf + total : NULL;
        dm_guest_write_prepare(out, len - total);
        net_slot *s = net_lock_slot(&r);
        if (!s) break;
        int err = 0;
        if (s->connection == NET_NATIVE_PEER && !net_native_onlink(s)) err = ENETUNREACH;
        if (!err && r.type == 2) err = net_udp_head(r.fd, s, &a);
        eof = err < 0;
        ssize_t got = eof ? 0 : -1;
        if (!err) {
            got = net_recv_nowait(r.fd, out, len - total, hostflags);
            if (got < 0) err = errno;
        }
        pthread_mutex_unlock(&g_net_lock);
        if (got >= 0) {
            total += (size_t)got; result = (long)total;
            if (!got || r.type != 1 || !(flags & NX_MSG_WAITALL) || r.nonblock || (flags & NX_MSG_DONTWAIT) || total == len) break;
            continue;
        }
        if (err != EAGAIN || r.nonblock || (flags & NX_MSG_DONTWAIT)) { if (!total) result = net_error(net_errno(err)); break; }
        int w = net_wait(&r, POLLIN, r.recv_ms, start);
        if (w) { if (!total) result = net_error(w); break; }
    }
    close(r.fd);
    if (addr && result >= 0) {
        if (r.type == 2 && !eof) net_addr_out(addr, addrlen, &a);
        else *addrlen = 0;
    }
    return result;
}
static ssize_t net_udp_output(int fd, const net_slot *s, const void *buf, size_t len, int flags,
                              const struct sockaddr_in *a, unsigned index) {
    if (s->bound_addr && index != s->scope) {
        errno = EADDRNOTAVAIL;
        return -1;
    }
    struct iovec io = {(void *)buf, len}; net_pktinfo control = {0};
    struct msghdr msg = {.msg_name = (void *)a, .msg_namelen = sizeof *a, .msg_iov = &io, .msg_iovlen = 1,
        .msg_control = control.bytes, .msg_controllen = sizeof control.bytes};
    struct cmsghdr *cmsg = CMSG_FIRSTHDR(&msg);
    cmsg->cmsg_len = CMSG_LEN(sizeof(struct in_pktinfo));
    cmsg->cmsg_level = IPPROTO_IP; cmsg->cmsg_type = IP_PKTINFO;
    struct in_pktinfo info = {.ipi_ifindex = s->bound_addr ? 0 : index, .ipi_spec_dst.s_addr = s->bound_addr};
    memcpy(CMSG_DATA(cmsg), &info, sizeof info);
    return sendmsg(fd, &msg, flags);
}
static int net_bcast_tolerable(int e) {
    return e == EACCES || e == EPERM || e == EHOSTUNREACH || e == ENETUNREACH || e == EADDRNOTAVAIL || e == ENETDOWN || e == EHOSTDOWN || e == ENOPROTOOPT;
}
// Additive LAN broadcast: first sends a real 1-hop IPv4 broadcast on the LAN interface (preserving Mac–Switch LAN play),
// then fans out unicast copies to discovered/manual peers (enabling unentitled iOS / LiveContainer, where real broadcast returns EACCES/EPERM).
static ssize_t net_fanout(int fd, const net_slot *s, const void *buf, size_t len, int flags, uint32_t bcast_addr, uint16_t port,
                          unsigned bcast_if, const uint32_t *peers, size_t n) {
    if (!s->broadcast) { errno = EACCES; return -1; }
    int sent = 0, err = 0;
    unsigned real_if = s->bound_addr ? s->scope : bcast_if;
    if (real_if && !net_loopback(s->bound_addr) && (bcast_addr == INADDR_BROADCAST || !s->bound_addr || bcast_if == s->scope)) {
        struct sockaddr_in ba = {.sin_len = sizeof ba, .sin_family = AF_INET, .sin_port = port, .sin_addr.s_addr = bcast_addr};
        if (net_udp_output(fd, s, buf, len, flags, &ba, real_if) >= 0) sent = 1;
        else if (!net_bcast_tolerable(errno)) err = errno;
    }
    for (size_t i = 0; i < n; i++) {
        unsigned index = net_peer_interface(peers[i]);
        if (!index || (s->bound_addr && index != s->scope)) continue;
        struct sockaddr_in pa = {.sin_len = sizeof pa, .sin_family = AF_INET, .sin_port = port, .sin_addr.s_addr = peers[i]};
        if (net_udp_output(fd, s, buf, len, flags, &pa, index) >= 0) sent = 1;
        else err = errno;
    }
    if (sent || !err) return (ssize_t)len;
    errno = err;
    return -1;
}
static ssize_t net_send_lan_locked(int fd, const net_slot *s, const void *buf, size_t len, int flags, const struct sockaddr_in *a,
                                   unsigned index, int broadcast, unsigned bcast_if, const uint32_t *peers, size_t npeers) {
    if (s->connection == NET_NATIVE_PEER) {
        if (a) { errno = EISCONN; return -1; }
        if (!net_native_onlink(s)) { errno = ENETUNREACH; return -1; }
        return send(fd, buf, len, flags);
    }
    if (s->type == 1) {
        if (a) { errno = ENOTCONN; return -1; }
        return send(fd, buf, len, flags);
    }
    if (!a) {
        if (s->connection == NET_BROADCAST_PEER) return net_fanout(fd, s, buf, len, flags, s->conn_addr, s->conn_port, bcast_if, peers, npeers);
        errno = EDESTADDRREQ;
        return -1;
    }
    if (index) return net_udp_output(fd, s, buf, len, flags, a, index);
    if (broadcast) return net_fanout(fd, s, buf, len, flags, a->sin_addr.s_addr, a->sin_port, bcast_if, peers, npeers);
    errno = ENETUNREACH;
    return -1;
}
static unsigned net_broadcast_interface(uint32_t bcast_addr) {
    if (bcast_addr != INADDR_BROADCAST) return net_local_interface(bcast_addr, 1);
    uint32_t lan_ip = 0;
    return !dm_net_ipconfig(&lan_ip, NULL) ? net_local_interface(lan_ip, 0) : 0;
}
long dm_net_send(int guest, const void *buf, unsigned long len, int flags, const void *addr, unsigned addrlen) {
    if (!buf && len) return net_error(14);
    if (len > SSIZE_MAX) return net_error(22);
    struct sockaddr_in a; if (addr && net_addr_in(addr, addrlen, &a)) return -1;
    int hostflags = net_message_flags(flags, 1); if (hostflags < 0) return -1;
    net_ref r; if (net_borrow(guest, &r)) return -1;
    if (r.type == 2 && len > NET_UDP_MAX) { close(r.fd); return net_error(90); }   // EMSGSIZE
    uint64_t start = net_ms();
    if (dm_net_vlan() && r.type == 2) {
        long result = net_vlan_send(&r, buf, len, hostflags, !!(flags & NX_MSG_DONTWAIT), addr ? &a : NULL); close(r.fd); return result;
    }
    if (!dm_net_lan_isolated()) {
        long result;
        for (;;) {
            result = addr ? sendto(r.fd, buf, len, hostflags, (struct sockaddr *)&a, sizeof a) : send(r.fd, buf, len, hostflags); int err = errno;
            if (result >= 0) break;
            if (err != EAGAIN || r.nonblock || (flags & NX_MSG_DONTWAIT)) { result = net_error(net_errno(err)); break; }
            int w = net_wait(&r, POLLOUT, r.send_ms, start);
            if (w) { result = net_error(w); break; }
        }
        close(r.fd); return result;
    }
    // Resolve interface scope, broadcast interface, and peer roster unlocked before locking g_net_lock
    unsigned index = addr ? net_peer_interface(a.sin_addr.s_addr) : 0;
    int broadcast = addr && !index && net_broadcast_addr(a.sin_addr.s_addr);
    unsigned bcast_if = broadcast ? net_broadcast_interface(a.sin_addr.s_addr) : 0;
    int want = broadcast, fetched = 0;
    uint32_t peers[DM_NET_LAN_PEER_CAP];
    size_t npeers = 0;
    long result = -1;
    for (;;) {
        if (want && !fetched) { npeers = net_fanout_peers(peers, DM_NET_LAN_PEER_CAP); fetched = 1; }
        net_slot *s = net_lock_slot(&r);
        if (!s) break;
        if (!addr && s->connection == NET_BROADCAST_PEER && !fetched) {
            uint32_t conn_bcast = s->conn_addr;
            pthread_mutex_unlock(&g_net_lock);
            bcast_if = net_broadcast_interface(conn_bcast);
            want = 1;
            continue;
        }
        result = net_send_lan_locked(r.fd, s, buf, len, hostflags, addr ? &a : NULL, index, broadcast, bcast_if, peers, npeers);
        int err = errno;
        pthread_mutex_unlock(&g_net_lock);
        if (result >= 0) break;
        if (err != EAGAIN || r.nonblock || (flags & NX_MSG_DONTWAIT)) { result = net_error(net_errno(err)); break; }
        int w = net_wait(&r, POLLOUT, r.send_ms, start);
        if (w) { result = net_error(w); break; }
    }
    close(r.fd); return result;
}

// Horizon's (FreeBSD's) level and option numbers to Darwin's. Unlisted options fail with ENOPROTOOPT rather than reach Darwin under a number that means something else there
static int net_option(int level, int option, int *hostlevel, int *hostoption, unsigned *size) {
    *size = sizeof(int);
    if (level == 0xffff) {
        *hostlevel = SOL_SOCKET;
        switch (option) {
            case 1: *hostoption = SO_DEBUG; break; case 2: *hostoption = SO_ACCEPTCONN; break;
            case 4: *hostoption = SO_REUSEADDR; break; case 8: *hostoption = SO_KEEPALIVE; break;
            case 16: *hostoption = SO_DONTROUTE; break; case 32: *hostoption = SO_BROADCAST; break;
            case 128: *hostoption = SO_LINGER; *size = sizeof(struct linger); break;
            case 256: *hostoption = SO_OOBINLINE; break; case 512: *hostoption = SO_REUSEPORT; break;
            case 0x800: *hostoption = SO_NOSIGPIPE; break;
            case 0x1001: *hostoption = SO_SNDBUF; break; case 0x1002: *hostoption = SO_RCVBUF; break;
            case 0x1003: *hostoption = SO_SNDLOWAT; break; case 0x1004: *hostoption = SO_RCVLOWAT; break;
            case 0x1007: *hostoption = SO_ERROR; break; case 0x1008: *hostoption = SO_TYPE; break;
            default: return net_error(92);
        }
    } else if (level == 6) {
        *hostlevel = IPPROTO_TCP;
        if (option == 1) *hostoption = TCP_NODELAY;
        else if (option == 2) *hostoption = TCP_MAXSEG;
        else return net_error(92);
    } else if (level == 0) {
        *hostlevel = IPPROTO_IP;
        switch (option) {
            case 3: *hostoption = IP_TOS; break; case 4: *hostoption = IP_TTL; break;
            case 9: *hostoption = IP_MULTICAST_IF; *size = 4; break;
            case 10: *hostoption = IP_MULTICAST_TTL; *size = 1; break;
            case 11: *hostoption = IP_MULTICAST_LOOP; *size = 1; break;
            case 12: *hostoption = IP_ADD_MEMBERSHIP; *size = 8; break;
            case 13: *hostoption = IP_DROP_MEMBERSHIP; *size = 8; break;
            default: return net_error(92);
        }
    } else return net_error(92);
    return 0;
}
int dm_net_sockopt(int guest, int level, int option, void *value, unsigned *len, int set) {
    if (!value || !len) return net_error(14);
    net_ref r; if (net_borrow(guest, &r)) return -1;
    if (level == 0xffff && (option == 0x1005 || option == 0x1006)) {
        // SO_SNDTIMEO / SO_RCVTIMEO bound this transport's own waits (the native socket never blocks). Horizon's service takes a u32 of milliseconds; the SDK also passes
        // its 16-byte TimeVal. Zero means no timeout
        int64_t ms;
        if (set) {
            if (*len == 4) { uint32_t v; memcpy(&v, value, 4); ms = v ? (int64_t)v : -1; }
            else if (*len == sizeof(nx_timeval)) {
                nx_timeval v; memcpy(&v, value, sizeof v);
                if (v.sec < 0 || v.usec < 0 || v.usec >= 1000000 || v.sec > INT_MAX / 1000) { close(r.fd); return net_error(22); }
                ms = v.sec * 1000 + (v.usec + 999) / 1000; if (!ms) ms = -1;
            } else { close(r.fd); return net_error(22); }
            dm_host_mutex_lock(&g_net_lock);
            int live = g_net[r.slot].used && g_net[r.slot].generation == r.generation;
            if (live) { if (option == 0x1005) g_net[r.slot].send_ms = ms; else g_net[r.slot].recv_ms = ms; }
            pthread_mutex_unlock(&g_net_lock); close(r.fd); return live ? 0 : net_error(9);
        }
        ms = option == 0x1005 ? r.send_ms : r.recv_ms; if (ms < 0) ms = 0;
        if (*len >= sizeof(nx_timeval)) { nx_timeval v = {ms / 1000, ms % 1000 * 1000}; memcpy(value, &v, sizeof v); *len = sizeof v; }
        else if (*len >= 4) { uint32_t v = (uint32_t)ms; memcpy(value, &v, 4); *len = 4; }
        else { close(r.fd); return net_error(22); }
        close(r.fd); return 0;
    }
    if (level == 0xffff && (option == 0x4000 || option == 0x8000)) {
        // SO_NO_OFFLOAD / SO_NO_DDP: Horizon's sockets are FreeBSD's, where any socket takes these so_options bits. macOS has neither, so the slot keeps them
        // (hle_net.c dm_sk_setopt has the offline side and the game that sets one)
        if (*len < 4 || (set && *len != 4)) { close(r.fd); return net_error(22); }
        int v = 0; if (set) memcpy(&v, value, 4); else dm_guest_write_prepare(value, 4);
        dm_host_mutex_lock(&g_net_lock);
        int live = g_net[r.slot].used && g_net[r.slot].generation == r.generation;
        if (live && set) { g_net[r.slot].no_offload &= ~option; if (v) g_net[r.slot].no_offload |= option; }
        else if (live) v = g_net[r.slot].no_offload & option;
        pthread_mutex_unlock(&g_net_lock);
        if (live && !set) { memcpy(value, &v, 4); *len = 4; }
        close(r.fd); return live ? 0 : net_error(9);
    }
    int hl, ho; unsigned size;
    if (net_option(level, option, &hl, &ho, &size)) { close(r.fd); return -1; }
    if (set && level == 0xffff && (option == 2 || option == 0x1007 || option == 0x1008)) { close(r.fd); return net_error(92); }   // read-only
    if (*len < size || (set && *len != size)) { close(r.fd); return net_error(22); }
    int lan = dm_net_lan_isolated();
    if (lan && set && level == 0 && (option == 12 || option == 13)) {
        close(r.fd); return net_error(92);   // IGMP membership can emit traffic through interfaces outside LAN isolation
    }
    // Prepare guest output span before taking g_net_lock (and before getsockopt's kernel copyout)
    if (!set) dm_guest_write_prepare(value, size);
    net_slot *s = net_lock_slot(&r);
    if (!s) { close(r.fd); return -1; }
    socklen_t n = size;
    int result = 0, err = 0;
    int *shadow = NULL;
    if (lan) {
        // In LAN mode keep IP_TTL=1 and IP_BOUND_IF routing intact in the kernel while letting the guest read back its requested value
        if (hl == SOL_SOCKET && ho == SO_DONTROUTE) shadow = &s->dontroute;
        else if (hl == IPPROTO_IP && ho == IP_TTL) shadow = &s->ttl;
    }
    if (shadow) {
        if (set) {
            int v; memcpy(&v, value, sizeof v);
            if (ho == IP_TTL && (unsigned)v > UINT8_MAX) { result = -1; err = EINVAL; }
            else *shadow = ho == IP_TTL ? v : !!v;
        } else {
            memcpy(value, shadow, sizeof *shadow);
            *len = sizeof *shadow;
        }
    } else if (lan && !set && hl == SOL_SOCKET && ho == SO_BROADCAST) {
        memcpy(value, &s->broadcast, sizeof s->broadcast);
        *len = sizeof s->broadcast;
    } else {
        // Always keep SO_NOSIGPIPE on in the kernel: a guest that clears it gets EPIPE as Horizon gives, not a process-ending SIGPIPE.
        // SO_BROADCAST is applied to the real socket too (so macOS can transmit real IPv4 broadcasts), tolerating refusal on unentitled iOS in LAN mode.
        int one = 1; void *hostvalue = level == 0xffff && option == 0x800 ? &one : value;
        result = set ? setsockopt(r.fd, hl, ho, hostvalue, n) : getsockopt(r.fd, hl, ho, value, &n);
        err = errno;
        if (set && hl == SOL_SOCKET && ho == SO_BROADCAST) {
            if (result >= 0 || (lan && net_bcast_tolerable(err))) {
                int v; memcpy(&v, value, sizeof v);
                s->broadcast = !!v; result = 0; err = 0;
            }
        }
        if (!set && result >= 0) {
            *len = n;
            if (level == 0xffff && option == 0x1007 && n == 4) {
                int e; memcpy(&e, value, 4);
                if (s->connecting && e) s->connect_error = e;
                e = net_errno(e); memcpy(value, &e, 4);   // SO_ERROR is an errno too
            }
            if (level == 0xffff && option == 0x1008 && n == 4) { int t; memcpy(&t, value, 4); t = t == SOCK_STREAM ? 1 : t == SOCK_DGRAM ? 2 : t; memcpy(value, &t, 4); }
        }
    }
    pthread_mutex_unlock(&g_net_lock);
    close(r.fd); return net_host_result(result, err);
}

// Horizon's poll bits: POLLIN 1, PRI 2, OUT 4, ERR 8, HUP 0x10, NVAL 0x20, RDNORM 0x40, RDBAND 0x80, WRBAND 0x100 (WRNORM = OUT)
static short net_poll_events(uint16_t e) {
    short h = 0;
    if (e & 1) h |= POLLIN; if (e & 2) h |= POLLPRI; if (e & 4) h |= POLLOUT;
    if (e & 0x40) h |= POLLRDNORM; if (e & 0x80) h |= POLLRDBAND; if (e & 0x100) h |= POLLWRBAND;
    return h;
}
static int16_t net_poll_revents(short h) {
    int16_t e = 0;
    if (h & POLLIN) e |= 1; if (h & POLLPRI) e |= 2; if (h & POLLOUT) e |= 4;
    if (h & POLLERR) e |= 8; if (h & POLLHUP) e |= 0x10; if (h & POLLNVAL) e |= 0x20;
    if (h & POLLRDNORM) e |= 0x40; if (h & POLLRDBAND) e |= 0x80; if (h & POLLWRBAND) e |= 0x100;
    return e;
}
// Urgent data (guest POLLPRI / POLLRDBAND) is not asked of Darwin's poll: Darwin poll never reports TCP urgent data and reports both bits at every EOF (TCP and UDP alike).
// A stream asking for them is watched on a kqueue instead (EVFILT_EXCEPT with NOTE_OOB), whose fd is the host poll's last entry so an arrival ends the wait.
int dm_net_poll(void *fds, uint64_t count, int timeout_ms) {
    if (count > DM_NET_FD_END) return net_error(22);
    if (count && !fds) return net_error(14);
    nx_pollfd *guest = fds; size_t cap = (size_t)count + 1;
    struct pollfd *host = calloc(cap, sizeof *host); net_ref *refs = calloc(cap, sizeof *refs); short *urgent = calloc(cap, sizeof *urgent);
    if (!host || !refs || !urgent) { free(host); free(refs); free(urgent); return net_error(12); }
    for (size_t i = 0; i < cap; i++) refs[i].fd = host[i].fd = -1;
    int result = 0, invalid = 0, kq = -1;
    for (uint64_t i = 0; i < count; i++) {
        // The game's own array: snapshot fd and events once, so a concurrent edit cannot change which descriptor a borrowed duplicate stands for
        int fd = guest[i].fd; uint16_t events = (uint16_t)guest[i].events;
        if (!dm_net_owns(fd)) continue;
        guest[i].revents = 0;
        if (net_borrow_raw(fd, &refs[i], 1)) { refs[i].fd = -1; guest[i].revents = 0x20; invalid++; continue; }   // POLLNVAL (never clobbers errno)
        short asked = net_poll_events(events);
        host[i].fd = refs[i].fd; host[i].events = asked & ~(POLLPRI | POLLRDBAND);
        if (refs[i].type != 1 || !(asked & (POLLPRI | POLLRDBAND))) continue;
        urgent[i] = asked & (POLLPRI | POLLRDBAND);
        if (kq < 0 && (kq = host[count].fd = kqueue()) < 0) { result = net_error(net_errno(errno)); goto out; }
        struct kevent watch; EV_SET(&watch, refs[i].fd, EVFILT_EXCEPT, EV_ADD | EV_CLEAR, NOTE_OOB, 0, (void *)(uintptr_t)i);
        if (kevent(kq, &watch, 1, NULL, 0, NULL) < 0) { result = net_error(net_errno(errno)); goto out; }
        host[count].events = POLLIN;
    }
    nfds_t nfds = kq >= 0 ? (nfds_t)cap : (nfds_t)count;
    uint64_t start = net_ms();
    for (;;) {
        int wait = invalid ? 0 : NET_SLICE_MS;
        if (timeout_ms >= 0) { uint64_t elapsed = net_ms() - start, left = elapsed < (uint64_t)timeout_ms ? (uint64_t)timeout_ms - elapsed : 0; if ((uint64_t)wait > left) wait = (int)left; }
        dm_thread_native_wait(1); int ready = poll(host, nfds, wait), err = errno; dm_thread_native_wait(0);
        if (ready < 0 && err == EINTR) continue;
        if (ready < 0) { result = net_error(net_errno(err)); break; }
        if (kq >= 0 && host[count].revents) {
            struct kevent got[16]; const struct timespec now = {0, 0}; int n;
            while ((n = kevent(kq, NULL, 0, got, 16, &now)) > 0)
                for (int k = 0; k < n; k++) {
                    if (got[k].flags & (EV_EOF | EV_ERROR)) continue;
                    if (got[k].fflags & NOTE_OOB) {
                        uintptr_t idx = (uintptr_t)got[k].udata;
                        if (idx < count) host[idx].revents |= urgent[idx];
                    }
                }
        }
        result = invalid;
        for (uint64_t i = 0; i < count; i++) if (refs[i].fd >= 0) {
            int16_t revents = net_live(&refs[i]) ? net_poll_revents(host[i].revents) : 0x20;   // closed during the wait
            guest[i].revents = revents; if (revents) result++;
        }
        if (result || timeout_ms == 0 || (timeout_ms > 0 && net_ms() - start >= (uint64_t)timeout_ms)) break;
    }
out:
    for (uint64_t i = 0; i < count; i++) if (refs[i].fd >= 0) close(refs[i].fd);
    if (kq >= 0) close(kq);
    free(host); free(refs); free(urgent); return result;
}

// An event descriptor in network mode (nn::socket::EventFd; gRPC wakes its pollers with one while they poll its sockets, nn::npln). It takes a slot of the socket table, so sockets
// and event descriptors share one numbering and one host poll, and Poll, Select, Fcntl, Close and the generation checks treat it as any descriptor. Its host descriptor is the read
// end of a local socket pair that holds one byte while the counter is above zero, so a poll sees it readable exactly then; it is always writable. The flags are Horizon's: bit 0
// reads one at a time (a semaphore), bits 1 and 2 never block. The counter's lock is the table's; errors are reported through net_error only after unlocking g_net_lock.
static net_slot *net_event(int guest, uint64_t generation, int *err) {   // with g_net_lock held
    if (!dm_net_owns(guest)) { *err = 9; return NULL; }
    net_slot *e = &g_net[guest - DM_NET_FD_BASE];
    if (!e->used || (generation && e->generation != generation)) { *err = 9; return NULL; }
    if (e->type != NET_EVENT) { *err = 22; return NULL; }
    return e;
}
int dm_net_is_event(int guest) {
    if (!dm_net_owns(guest)) return 0;
    dm_host_mutex_lock(&g_net_lock);
    const net_slot *e = &g_net[guest - DM_NET_FD_BASE]; int event = e->used && e->type == NET_EVENT;
    pthread_mutex_unlock(&g_net_lock); return event;
}
int dm_net_eventfd(uint64_t initial, int flags) {
    int pair[2], one = 1;
    if (socketpair(AF_UNIX, SOCK_STREAM, 0, pair) < 0) return net_error(net_errno(errno));
    if (fcntl(pair[1], F_SETFL, O_NONBLOCK) < 0 || fcntl(pair[1], F_SETFD, FD_CLOEXEC) < 0 || setsockopt(pair[1], SOL_SOCKET, SO_NOSIGPIPE, &one, sizeof one) < 0) {
        int e = errno; close(pair[0]); close(pair[1]); return net_error(net_errno(e));
    }
    if (initial) (void)send(pair[1], "", 1, MSG_DONTWAIT);   // signal before publishing the slot so no concurrent reader/closer sees half-initialized state
    int guest = net_register_slot(pair[0], (net_slot){.type = NET_EVENT, .nonblock = !!(flags & 6), .peer = pair[1], .count = initial, .efd_flags = flags});
    if (guest < 0) { close(pair[1]); return -1; }
    return guest;
}
int dm_net_eventfd_read(int guest, uint64_t *value) {
    uint64_t generation = 0;
    for (;;) {
        int err = 0;
        dm_host_mutex_lock(&g_net_lock);
        net_slot *e = net_event(guest, generation, &err); if (!e) { pthread_mutex_unlock(&g_net_lock); return net_error(err); }
        generation = e->generation;
        if (e->count) {
            uint64_t take = e->efd_flags & 1 ? 1 : e->count; e->count -= take;
            // Drain under the lock so it cannot consume a subsequent writer's wakeup byte.
            if (!e->count) { char bytes[16]; while (net_recv_nowait(e->native, bytes, sizeof bytes, 0) > 0) {} }
            pthread_mutex_unlock(&g_net_lock);
            if (value) *value = take;
            return 0;
        }
        int nonblock = e->nonblock; pthread_mutex_unlock(&g_net_lock);
        if (nonblock) return net_error(11);
        net_ref r; if (net_borrow_any(guest, &r)) return -1;
        if (r.generation != generation) { close(r.fd); return net_error(9); }
        int w = net_wait(&r, POLLIN, -1, net_ms()); close(r.fd);
        if (w) return net_error(w);   // closed while waiting: EBADF
    }
}
int dm_net_eventfd_write(int guest, uint64_t value) {
    if (value == UINT64_MAX) return net_error(22);
    uint64_t generation = 0;
    for (;;) {
        int err = 0;
        dm_host_mutex_lock(&g_net_lock);
        net_slot *e = net_event(guest, generation, &err); if (!e) { pthread_mutex_unlock(&g_net_lock); return net_error(err); }
        generation = e->generation;
        if (value <= UINT64_MAX - 1 - e->count) {   // the counter's largest value is UINT64_MAX - 1
            if (!e->count && value) (void)send(e->peer, "", 1, MSG_DONTWAIT);
            e->count += value; pthread_mutex_unlock(&g_net_lock); return 0;
        }
        int nonblock = e->nonblock; pthread_mutex_unlock(&g_net_lock);
        if (nonblock) return net_error(11);
        dm_thread_native_wait(1); (void)poll(NULL, 0, NET_SLICE_MS); dm_thread_native_wait(0);   // a full counter waits for a read
    }
}

// Read again at most once a second: games ask nifm in loops (Hades queries about once a millisecond), and getifaddrs walks every interface
static pthread_mutex_t g_ip_lock = PTHREAD_MUTEX_INITIALIZER;
static uint64_t g_ip_at; static int g_ip_found = -1; static uint32_t g_ip_address, g_ip_mask;
// The address the system sends from to the internet: a UDP socket connected to an address past the local networks (192.0.2.1, a documentation address, so the default route
// takes it; connect sends nothing) has the route's source as its own address. 0 when there is no IPv4 route
static uint32_t net_route_source(void) {
    int s = socket(AF_INET, SOCK_DGRAM, 0); if (s < 0) return 0;
    struct sockaddr_in to = {.sin_len = sizeof to, .sin_family = AF_INET, .sin_port = htons(9)}, me = {0}; socklen_t n = sizeof me; uint32_t a = 0;
    to.sin_addr.s_addr = htonl(0xc0000201);
    if (!connect(s, (struct sockaddr *)&to, sizeof to) && !getsockname(s, (struct sockaddr *)&me, &n) && me.sin_family == AF_INET) a = me.sin_addr.s_addr;
    close(s); return a;
}
// Of the eligible interfaces, the one the default route leaves by. getifaddrs' order is not the route's: with Wi-Fi and Ethernet both up, or an iPhone's hotspot bridge beside
// its Wi-Fi, the first listed can be the other one, and a game offers the address nifm gives to other players for a direct link (Pia). The first eligible one when none
// carries the route (no route, or it leaves by an interface that is not eligible, such as a VPN tunnel)
static int net_ip_scan(uint32_t *address, uint32_t *mask) {
    struct ifaddrs *list = NULL; if (getifaddrs(&list)) return -1;
    uint32_t source = net_route_source(); int found = -1;
    for (int pass = source ? 0 : 1; pass < 2 && found; pass++) for (struct ifaddrs *p = list; p; p = p->ifa_next) {
        if (!net_lan_address(p)) continue;
        if (!pass && ((struct sockaddr_in *)p->ifa_addr)->sin_addr.s_addr != source) continue;
        *address = ((struct sockaddr_in *)p->ifa_addr)->sin_addr.s_addr;
        *mask = p->ifa_netmask && p->ifa_netmask->sa_family == AF_INET ? ((struct sockaddr_in *)p->ifa_netmask)->sin_addr.s_addr : 0;
        found = 0; break;
    }
    freeifaddrs(list); return found;
}
int dm_net_ipconfig(uint32_t *address, uint32_t *mask) {
    if (address) *address = 0;
    if (mask) *mask = 0;
    if (!dm_net_enabled()) return -1;
    if (dm_net_vlan()) return dm_vlan_config(address, mask);
    if (dm_net_lan_isolated()) {
        const dm_lan_hooks_t *h = net_lan_hooks();
        if (h && h->wifi_ipconfig && !h->wifi_ipconfig(address, mask)) return 0;
    }
    dm_host_mutex_lock(&g_ip_lock);
    uint64_t now = net_ms();
    if (!g_ip_at || now - g_ip_at >= 1000) { g_ip_address = g_ip_mask = 0; g_ip_found = net_ip_scan(&g_ip_address, &g_ip_mask); g_ip_at = now ? now : 1; }
    int found = g_ip_found;
    if (!found && address) *address = g_ip_address;
    if (!found && mask) *mask = g_ip_mask;
    pthread_mutex_unlock(&g_ip_lock); return found;
}
