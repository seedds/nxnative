// Network services stay offline by default. The BSD service additionally supplies process-local TCP/UDP and EventFd transports, which offline engines use for their own threads.
// DM_NETWORK=lan / online (net_socket.h) puts the game's sockets and event descriptors on the host instead (hle_net_backend.c), and nifm reports the interface.
#include "hle.h"
#include "hle_net.h"
#include "net_socket.h"
#include <pthread.h>
#include <stdatomic.h>

HLE_FORCE("_ZN2nn6socket10InitializeERKNS0_6ConfigE", "connects to the bsd socket service; offline, creates no session (cut)", Result, h_socket_Initialize, const void *cfg) { (void)cfg; return RES_OK; }
// SDK 21 (Star Fox) inlines nn::socket::Initialize(const Config &) into the game, and the service connection is this call
HLE_FORCE("_ZN2nn6socket8internal10InitializeEi", "connects to the bsd socket service; offline, creates no session (cut)", Result, h_socket_InitializeInternal, int n) { (void)n; return RES_OK; }
HLE_FORCE("_ZN2nn4nifm10InitializeEv", "connects to the nifm network management service; offline (cut)", Result, h_nifm_Initialize, void) { return RES_OK; }
// The request is asynchronous on Horizon: SubmitNetworkRequest only hands it to the nifm service, and IsNetworkRequestOnHold stays true until the service has evaluated it, so a query
// right after the submission finds it on hold. Pikmin 4 (Unreal Engine 4.26, main+0x203f3b0) relies on that: it starts its BCAT thread, whose Run (main+0x203f510) sets its status
// to 2, submits, waits while on hold and sets 6 (done, offline), and only then stores status 1 itself; answered at once, a thread that ran first finished before that store, the 1 stayed,
// and the boot state machine (main+0x1f2f764, state 7) waited for the status forever at the black loading screen (about 1 boot in 6, 3 in 4 with four at once). Pikmin 4 sleeps 10 ms
// between its queries, so a request that is on hold at the first query is all it needs.
// Each query is an IPC to the nifm service on Horizon, which evaluates the request as it serves them (offline, a rejection), so the request is on hold for the first query after
// the submission and settled at the next. The hold used to be 50 ms of host time: Hades' NetworkPollThread (main+0x27aaa0) polls with SleepThread(0) and cancels after 2,000
// queries, 2,000 IPCs on the Switch but 0.1 ms here, so it cancelled and submitted again forever (1.17 billion queries a minute, a host core). Its stamp, now_ns() | 1, also read
// as settled at once whenever the next query came within the same 42 ns clock tick (30% of Hades' submissions)
// IsNetworkAvailable reads the same request state (IRequest GetRequestState: 2 on hold, 3 accepted), and the service moves the request on whichever of the two a game asks. So in
// network mode it settles the request too, at its own second query; a game that asked nothing else stayed offline for good. Its first query leaves the request on hold for
// IsNetworkRequestOnHold: "not available" and then "not on hold" would tell a game that asks both that an acceptable request was refused
static _Atomic int g_nifm_hold;   // the pending request: 2 = on hold, 1 = on hold and IsNetworkAvailable has asked once, 0 = none, or settled
static _Atomic int g_nifm_submitted;   // a request is pending; in online mode, or in lan mode with local network mode enabled, it settles as accepted when the host has an interface
static _Atomic int g_nifm_local_mode;   // SetLocalNetworkMode(true): on Horizon sets ConnectionConfirmationOption=1 (local LAN without internet check), vs 4 (internet)
HLE_FORCE("_ZN2nn4nifm20SubmitNetworkRequestEv", "the request is on hold for the first query, then settles: unavailable offline, local-mode only in lan, full in online", void, h_nifm_Submit, void) {
    if (dm_net_enabled()) {
        atomic_store(&g_nifm_submitted, 1);
        if (atomic_load(&g_nifm_hold)) return;   // still on hold: a game that submits again after each "not available" must not start the hold over
    }
    atomic_store(&g_nifm_hold, 2);
}
HLE_FORCE("_ZN2nn4nifm20CancelNetworkRequestEv", "drops the pending request", void, h_nifm_Cancel, void) {
    if (dm_net_enabled()) atomic_store(&g_nifm_submitted, 0);
    atomic_store(&g_nifm_hold, 0);
}
HLE_FORCE("_ZN2nn4nifm22IsNetworkRequestOnHoldEv", "offline: on hold for the first query after the submission", int, h_nifm_OnHold, void) {
    return atomic_load(&g_nifm_hold) && atomic_exchange(&g_nifm_hold, 0);
}
void dm_nifm_set_local_mode(int on) {
    if (dm_net_enabled()) atomic_store(&g_nifm_local_mode, !!on);
}
// Horizon's SetLocalNetworkMode(true) sets ConnectionConfirmationOption=1 (no internet confirmation; Mario Kart 8 Deluxe LAN play, Animal Crossing local play), while false/default
// sets 4 (internet required). DM_NETWORK=lan provides LAN without internet (DNS, TLS and off-subnet traffic are blocked), so only local-mode requests settle as available there;
// DM_NETWORK=online accepts both, and offline rejects both. SetLocalNetworkMode configures the request and does not satisfy IsNetworkAvailable without a submitted request.
static int nifm_ready(void) {
    if (!dm_net_enabled()) return 0;
    if (!atomic_load(&g_nifm_submitted) || atomic_load(&g_nifm_hold)) return 0;
    return dm_net_online_enabled() || atomic_load(&g_nifm_local_mode);
}
static int nifm_available(void) { return nifm_ready() && !dm_net_ipconfig(NULL, NULL); }
void dm_nifm_submit_wait(void) {
    if (!dm_net_enabled()) return;
    atomic_store(&g_nifm_submitted, 1);
    atomic_store(&g_nifm_hold, 0);   // SubmitNetworkRequestAndWait evaluates the request before returning
}
uint32_t dm_nifm_config(uint32_t *ip, uint32_t *mask, uint32_t *gateway, uint32_t *dns0, uint32_t *dns1) {
    uint32_t *p[5] = {ip, mask, gateway, dns0, dns1}; for (int i = 0; i < 5; i++) if (p[i]) *p[i] = 0;
    uint32_t a = 0, m = 0;
    if (dm_net_ipconfig(&a, &m)) return RES_FAIL;
    if (ip) *ip = a;
    if (mask) *mask = m;
    return RES_OK;
}
uint32_t dm_nifm_primary(uint32_t *ip) {
    if (ip) *ip = 0;
    uint32_t a = 0;
    if (!ip || dm_net_ipconfig(&a, NULL)) return RES_FAIL;
    *ip = a; return RES_OK;
}
HLE_FORCE("_ZN2nn4nifm18IsNetworkAvailableEv", "offline: the network is always unavailable; network mode: the settled request and the host interface", int, h_nifm_Available, void) {
    if (!dm_net_enabled()) return 0;
    int h = atomic_load(&g_nifm_hold);
    while (h > 0 && !atomic_compare_exchange_weak(&g_nifm_hold, &h, h - 1)) {}
    return nifm_available();
}
// Returns bool (`and w0, w0, #1`, Metroid Dread's sdk+0x336210): whether the system's network screen resolved the error
HLE_FORCE("_ZN2nn4nifm31HandleNetworkRequestErrorResultEv", "not resolved offline, shows no system network screen; network mode: resolved when available", unsigned, h_nifm_HandleErr, void) { return (unsigned)nifm_available(); }
HLE_FORCE("_ZN2nn4nifm26GetCurrentPrimaryIpAddressEPNS_6socket6InAddrE", "offline: no IP; network mode: the host interface's IPv4 address", Result, h_nifm_GetIp, uint32_t *a) { return dm_nifm_primary(a); }
HLE_FORCE("_ZN2nn4nifm22GetCurrentProxySettingEPNS0_12ProxySettingE", "offline: no proxy setting", Result, h_nifm_GetProxy, void *p) { (void)p; return RES_FAIL; }

// The C entry points forward to the C++ library on Horizon. A repeated Initialize still takes a reference, and Finalize returns NotInitialized once they have all been released.
// Shadow Generations drains these references before reinitializing SSL (main+0x12bf4e0); returning success from every Finalize leaves it spinning before the title screen.
// Releasing the last reference tears down the TLS backend's contexts and connections (hle_ssl_apple.m; weak no-op for tests without it).
enum { SSL_NOT_INITIALIZED = 0xca7b, SSL_ALREADY_INITIALIZED = 0x1927b };
__attribute__((weak)) uint32_t dm_ssl_finalize(void) { return RES_OK; }
static _Atomic uint64_t g_ssl_refs;
static Result ssl_init(void) {
    return atomic_fetch_add(&g_ssl_refs, 1) ? SSL_ALREADY_INITIALIZED : RES_OK;
}
static Result ssl_finalize(void) {
    uint64_t refs = atomic_load(&g_ssl_refs);
    while (refs && !atomic_compare_exchange_weak(&g_ssl_refs, &refs, refs - 1)) {}
    if (!refs) return SSL_NOT_INITIALIZED;
    if (refs == 1) (void)dm_ssl_finalize();
    return RES_OK;
}
HLE_FORCE("nnsslInitialize", "offline ssl initialization reference", Result, h_ssl_Initialize, void) { return ssl_init(); }
HLE_FORCE("nnsslInitializeWithConcurrencyLimit", "offline ssl initialization reference", Result, h_ssl_InitializeLimit, unsigned limit) { (void)limit; return ssl_init(); }
HLE_FORCE("nnsslFinalize", "releases an offline ssl initialization reference", Result, h_ssl_Finalize, void) { return ssl_finalize(); }

// ---------- BSD service: local TCP/UDP and EventFd work offline; remote networking stays unavailable ----------
// Local transports are used even by offline games: RakNet sends a startup datagram to itself in Divinity: Original Sin 2, Unity 6's baselib_Socket / UnityTransport uses
// loopback UDP for solo play in Chained Beasts, and libuv / socketpair shims (Star Fox's HTTP loop) use loopback TCP pairs (127.0.0.1) for wake-ups. No host socket is opened.
// Descriptors belong to this service, not Darwin's fd table, start at DM_LOCAL_FD_BASE (64..127) so they never collide with nnmusl stdio (0..2) or regular files, and stay inside
// 1024-bit fd_set arrays. Address and flag layouts follow Horizon's BSD ABI, while errno numbers are Horizon's Linux errno numbers (matching sdk's nn::socket::detail::GetLastError /
// GetLastErrno reading *__errno_location() directly, and hle_net_backend.c). IPv4 UDP retains packet boundaries (at most 256 packets / 1 MiB); IPv4 loopback TCP streams use
// per-direction bounded ring buffers allocated lazily up to SO_RCVBUF.
#define SK_ENETDOWN 100
static __thread int t_skerr = SK_ENETDOWN;
// The game's own errno, in both offline and network modes. On Horizon nn::socket's errno is the C library's: detail::GetLastError / GetLastErrno / SetLastErrno read and write
// *__errno_location(), and code such as gRPC (Super Mario Bros. Wonder) and Unity 6's baselib_Socket (Chained Beasts) reads errno directly after POSIX socket calls.
// Routing dm_sk_errno and dm_sk_set_errno through *__errno_location() keeps every socket hook in sync without per-hook wrappers; a game or unit test without __errno_location
// keeps the host's copy only. Never call while holding a host mutex.
static int *(*g_guest_errno)(void);
static _Atomic int g_guest_errno_ready;
static pthread_once_t g_guest_errno_once = PTHREAD_ONCE_INIT;
static void sk_find_guest_errno(void) {
    g_guest_errno = (int *(*)(void))guest_sym("__errno_location");
    atomic_store_explicit(&g_guest_errno_ready, 1, memory_order_release);
}
static int *sk_guest_errno(void) {
    if (!atomic_load_explicit(&g_guest_errno_ready, memory_order_acquire)) pthread_once(&g_guest_errno_once, sk_find_guest_errno);
    return g_guest_errno ? g_guest_errno() : NULL;
}
int dm_sk_errno(void) { int *e = sk_guest_errno(); return e ? *e : t_skerr; }
void dm_sk_set_errno(int error) { t_skerr = error; int *e = sk_guest_errno(); if (e) *e = error; }
static int sk_error(int error) { dm_sk_set_errno(error); return -1; }
static int sk_net_down(void) { return SK_ENETDOWN; }
static int sk_fail(void) { return sk_error(sk_net_down()); }
// Network mode owns DM_NET_FD_BASE..DM_NET_FD_END-1 (128..1023); offline local UDP / EventFd own DM_LOCAL_FD_BASE..DM_LOCAL_FD_BASE+EFD_MAX-1 (64..127); 0..63 stay nnmusl's.
static int sk_net(int fd) { return dm_net_owns(fd) && dm_net_enabled(); }
#define SKF(m, cname, ...) HLE_FORCE(m, "local BSD descriptor service; remote networking unavailable", int, cname, __VA_ARGS__)
void dm_guest_sleep_ns(int64_t ns);
void dm_guest_cond_wait_ns(pthread_cond_t *c, pthread_mutex_t *m, int64_t ns);
static int sk_idle(int64_t ms) { dm_guest_sleep_ns((ms < 0 ? 100 : ms) * 1000000); return 0; }
typedef struct { int32_t fd; int16_t events, revents; } sk_pollfd;
enum { EFD_MAX = 64, SK_POLLIN = 1, SK_POLLPRI = 2, SK_POLLOUT = 4, SK_POLLERR = 8, SK_POLLHUP = 0x10, SK_POLLNVAL = 0x20, SK_POLLRDNORM = 0x40, SK_POLLWRNORM = 4,
       SK_EBADF = 9, SK_EAGAIN = 11, SK_EINVAL = 22, SK_EPIPE = 32, SK_EDESTADDRREQ = 89, SK_EMSGSIZE = 90, SK_ENOPROTOOPT = 92, SK_EOPNOTSUPP = 95,
       SK_EADDRINUSE = 98, SK_ENOBUFS = 105, SK_EISCONN = 106, SK_ENOTCONN = 107, SK_ECONNREFUSED = 111,
       SK_NONBLOCK = 0x800, SK_MSG_PEEK = 2, SK_MSG_WAITALL = 0x40, SK_MSG_DONTWAIT = 0x80, SK_EFD = 1, SK_UDP = 2, SK_TCP = 3,
       SK_SOCK_NONBLOCK = 0x20000000, SK_SOCK_CLOEXEC = 0x10000000,   // in a socket() type, above its low four bits, as dm_net_socket reads them
       SK_NNMUSL_TAG_MASK = 0x7fff0000, SK_NNMUSL_SOCK_TAG = 0x03030000,   // SDK 21+ nnmusl tags POSIX socket() / accept() fds with 0x03030000 and strips & 0xffff on dispatch
       SK_UDP_MAX = 65507, SK_QUEUE_MAX = 1024 * 1024, SK_PACKET_MAX = 256, SK_DEFAULT_BUF = 256 * 1024, SK_BACKLOG_MAX = 16, SK_PIPE_INIT_CAP = 4096 };
typedef struct sk_packet { struct sk_packet *next; uint32_t addr; uint16_t port; size_t size; uint8_t data[]; } sk_packet;
typedef struct sk_pipe {
    struct sk_pipe *accept_next;
    uint8_t *buf[2];
    size_t cap[2], max_cap[2], head[2], len[2];
    int shut_write[2], closed[2], refs;
    uint32_t addr[2];
    uint16_t port[2];
} sk_pipe;
static struct {
    uint64_t count, generation; int used, flags, fdflags;
    uint32_t addr, peer_addr; uint16_t port, peer_port;
    int connected, listening, accepted, backlog, accept_count, pipe_side;
    int shut_read, shut_write, reuse, broadcast, keepalive, nosigpipe, nodelay, linger_on, linger_sec;
    int rcvbuf, sndbuf, ip_tos, ip_ttl, mcast_ttl, mcast_loop;
    int no_offload;   // SO_NO_OFFLOAD (0x4000) | SO_NO_DDP (0x8000) as set: FreeBSD's offload hints, which a socket keeps and a local socket has no use for
    int64_t recv_timeout, send_timeout; sk_packet *head, *tail; size_t queued; unsigned packets;
    sk_pipe *pipe, *accept_head, *accept_tail;
} g_efd[EFD_MAX];
static uint64_t g_sk_generation;
static uint16_t g_sk_ephemeral = 49152;
static pthread_mutex_t g_efd_m = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t g_efd_c = PTHREAD_COND_INITIALIZER;
static int sk_slot(int fd) { return fd >= DM_LOCAL_FD_BASE && fd < DM_LOCAL_FD_BASE + EFD_MAX ? fd - DM_LOCAL_FD_BASE : -1; }
static int sk_untag(int fd) { return fd >= 0 && (fd & SK_NNMUSL_TAG_MASK) == SK_NNMUSL_SOCK_TAG ? (fd & 0xffff) : fd; }
static int sk_is_sock(int kind) { return kind == SK_UDP || kind == SK_TCP; }
static int sk_kind_locked(int fd) { int s = sk_slot(fd); return s >= 0 ? g_efd[s].used : 0; }
static int efd_used(int fd) { return sk_kind_locked(fd) == SK_EFD; }
static void sk_pipe_release_locked(sk_pipe *pipe, int side) {
    if (!pipe) return;
    pipe->shut_write[side] = 1;
    pipe->closed[side] = 1;
    if (--pipe->refs <= 0) { free(pipe->buf[0]); free(pipe->buf[1]); free(pipe); }
}
static long sk_pipe_write_locked(sk_pipe *pipe, int dst, const uint8_t *src, size_t n) {
    size_t avail = pipe->len[dst] < pipe->max_cap[dst] ? pipe->max_cap[dst] - pipe->len[dst] : 0;
    size_t take = n < avail ? n : avail;
    if (!take) return 0;
    size_t need = pipe->len[dst] + take;
    if (need > pipe->cap[dst]) {
        size_t ncap = pipe->cap[dst] ? pipe->cap[dst] : SK_PIPE_INIT_CAP;
        while (ncap < need && ncap < pipe->max_cap[dst]) ncap = ncap > pipe->max_cap[dst] / 2 ? pipe->max_cap[dst] : ncap * 2;
        if (ncap < need) ncap = need;
        uint8_t *nb = malloc(ncap);
        if (!nb) return -SK_ENOBUFS;
        if (pipe->len[dst]) {
            size_t first = pipe->cap[dst] - pipe->head[dst];
            if (first > pipe->len[dst]) first = pipe->len[dst];
            memcpy(nb, pipe->buf[dst] + pipe->head[dst], first);
            if (pipe->len[dst] > first) memcpy(nb + first, pipe->buf[dst], pipe->len[dst] - first);
        }
        free(pipe->buf[dst]); pipe->buf[dst] = nb; pipe->cap[dst] = ncap; pipe->head[dst] = 0;
    }
    size_t tail = (pipe->head[dst] + pipe->len[dst]) % pipe->cap[dst];
    size_t first = pipe->cap[dst] - tail;
    if (first > take) first = take;
    memcpy(pipe->buf[dst] + tail, src, first);
    if (take > first) memcpy(pipe->buf[dst], src + first, take - first);
    pipe->len[dst] += take;
    return (long)take;
}
static size_t sk_pipe_read_locked(sk_pipe *pipe, int src, uint8_t *dst, size_t n, int peek) {
    size_t take = n < pipe->len[src] ? n : pipe->len[src];
    if (!take) return 0;
    size_t first = pipe->cap[src] - pipe->head[src];
    if (first > take) first = take;
    memcpy(dst, pipe->buf[src] + pipe->head[src], first);
    if (take > first) memcpy(dst + first, pipe->buf[src], take - first);
    if (!peek) {
        pipe->head[src] = (pipe->head[src] + take) % pipe->cap[src];
        pipe->len[src] -= take;
        if (!pipe->len[src]) pipe->head[src] = 0;
    }
    return take;
}
static int sk_new_locked(int kind) {
    for (int i = 0; i < EFD_MAX; i++) if (!g_efd[i].used) {
        memset(&g_efd[i], 0, sizeof g_efd[i]); g_efd[i].used = kind; g_efd[i].generation = ++g_sk_generation;
        g_efd[i].rcvbuf = g_efd[i].sndbuf = SK_DEFAULT_BUF; g_efd[i].ip_ttl = 64; g_efd[i].mcast_ttl = 1; g_efd[i].mcast_loop = 1; return i;
    }
    return -24;   // EMFILE
}
static int sk_owns_open(int fd) {
    if (sk_net(fd)) return dm_net_is_open(fd);
    int s = sk_slot(fd);
    if (s < 0) return 0;
    dm_host_mutex_lock(&g_efd_m); int used = g_efd[s].used; pthread_mutex_unlock(&g_efd_m);
    return used != 0;
}
static int efd_create(uint64_t v, int flags) {
    dm_host_mutex_lock(&g_efd_m); int s = sk_new_locked(SK_EFD);
    if (s >= 0) { g_efd[s].count = v; g_efd[s].flags = flags; }
    pthread_mutex_unlock(&g_efd_m); return s < 0 ? sk_error(-s) : DM_LOCAL_FD_BASE + s;
}
// The type's SOCK_NONBLOCK and SOCK_CLOEXEC bits set O_NONBLOCK and FD_CLOEXEC from creation, as Fcntl(F_SETFL / F_SETFD) would. DOOM (2016) creates its lobby's
// UDP socket as SOCK_DGRAM | SOCK_NONBLOCK (main+0xa74f0); refused as an unknown type, it warned and retried 24 times a second from its title screen on.
int dm_sk_socket(int family, int type, int protocol) {
    if (dm_net_enabled()) return dm_net_socket(family, type, protocol);
    unsigned base = (unsigned)type & 0xf, flags = (unsigned)type & ~0xfu;
    if (family != 2 || (flags & ~(unsigned)(SK_SOCK_NONBLOCK | SK_SOCK_CLOEXEC))) return sk_fail();
    int kind = 0;
    if (base == 2 && (!protocol || protocol == 17)) kind = SK_UDP;
    else if (base == 1 && (!protocol || protocol == 6)) kind = SK_TCP;
    else return sk_fail();
    dm_host_mutex_lock(&g_efd_m); int s = sk_new_locked(kind);
    if (s >= 0) { g_efd[s].flags = flags & SK_SOCK_NONBLOCK ? SK_NONBLOCK : 0; g_efd[s].fdflags = flags & SK_SOCK_CLOEXEC ? 1 : 0; }
    pthread_mutex_unlock(&g_efd_m); return s < 0 ? sk_error(-s) : DM_LOCAL_FD_BASE + s;
}
int dm_sk_close(int fd) {
    if (sk_net(fd)) return dm_net_close(fd);
    int s = sk_slot(fd);
    if (s < 0) return sk_fail();
    dm_host_mutex_lock(&g_efd_m);
    if (!g_efd[s].used) { pthread_mutex_unlock(&g_efd_m); return sk_fail(); }
    sk_packet *p = g_efd[s].head;
    while (p) { sk_packet *next = p->next; free(p); p = next; }
    g_efd[s].head = g_efd[s].tail = NULL;
    if (g_efd[s].pipe) { sk_pipe_release_locked(g_efd[s].pipe, g_efd[s].pipe_side); g_efd[s].pipe = NULL; }
    for (sk_pipe *q = g_efd[s].accept_head; q;) { sk_pipe *next = q->accept_next; q->accept_next = NULL; sk_pipe_release_locked(q, 1); q = next; }
    g_efd[s].accept_head = g_efd[s].accept_tail = NULL; g_efd[s].accept_count = 0; g_efd[s].listening = 0;
    g_efd[s].used = 0; pthread_cond_broadcast(&g_efd_c);
    pthread_mutex_unlock(&g_efd_m); return 0;
}
static int efd_read(int fd, uint64_t *out) {
    int s = sk_slot(fd);
    if (s < 0) return sk_error(SK_EBADF);
    dm_host_mutex_lock(&g_efd_m); int r = -1, err = 0;
    uint64_t gen = g_efd[s].used == SK_EFD ? g_efd[s].generation : 0;
    for (;;) {
        if (g_efd[s].used != SK_EFD || g_efd[s].generation != gen) { err = SK_EBADF; break; }
        uint64_t *c = &g_efd[s].count; int f = g_efd[s].flags;
        if (*c) { if (f & 1) { *out = 1; *c -= 1; } else { *out = *c; *c = 0; } r = 0; break; }
        if (f & 6) { err = SK_EAGAIN; break; }
        dm_guest_cond_wait_ns(&g_efd_c, &g_efd_m, dm_detclock_enabled() ? 1000000 : 100000000);
    }
    pthread_mutex_unlock(&g_efd_m); return r < 0 ? sk_error(err) : 0;
}
static int efd_write(int fd, uint64_t v) {
    int s = sk_slot(fd);
    if (s < 0) return sk_error(SK_EBADF);
    dm_host_mutex_lock(&g_efd_m); int ok = g_efd[s].used == SK_EFD;
    if (ok) { g_efd[s].count += v; pthread_cond_broadcast(&g_efd_c); }
    pthread_mutex_unlock(&g_efd_m); return ok ? 0 : sk_error(SK_EBADF);
}
// sockaddr_in is {u8 length, u8 family, u16 port, u32 address, padding}, port/address in network byte order.
// The internal sin_len byte is ignored, matching Horizon's bsd service (FreeBSD's getsockaddr takes the caller's length argument) and hle_net_backend.c.
static int sk_addr_read(const void *a, unsigned n, uint32_t *addr, uint16_t *port) {
    if (!a || n < 16) return sk_error(SK_EINVAL);
    const uint8_t *b = a;
    if (b[1] != 2) return sk_error(SK_EINVAL);
    *port = (uint16_t)((unsigned)b[2] << 8 | b[3]);
    *addr = (uint32_t)b[4] << 24 | (uint32_t)b[5] << 16 | (uint32_t)b[6] << 8 | b[7];
    if (*addr && (*addr >> 24) != 127) return sk_fail();
    return 0;
}
static void sk_addr_write(void *a, unsigned *n, uint32_t addr, uint16_t port) {
    if (!a || !n) return;
    uint8_t b[16] = {16, 2, (uint8_t)(port >> 8), (uint8_t)port, (uint8_t)(addr >> 24), (uint8_t)(addr >> 16), (uint8_t)(addr >> 8), (uint8_t)addr};
    memcpy(a, b, *n < sizeof b ? *n : sizeof b); *n = sizeof b;
}
static int sk_port_free(int slot, uint32_t addr, uint16_t port) {
    int kind = g_efd[slot].used;
    for (int i = 0; i < EFD_MAX; i++) if (i != slot && g_efd[i].used == kind && !g_efd[i].accepted && g_efd[i].port == port && (!addr || !g_efd[i].addr || addr == g_efd[i].addr)) {
        int both = g_efd[i].reuse & g_efd[slot].reuse;
        if (!(both & 0x200) && !((both & 4) && addr != g_efd[i].addr)) return 0;
    }
    return 1;
}
static int sk_bind_locked(int slot, uint32_t addr, uint16_t port) {
    if (g_efd[slot].port) return SK_EINVAL;
    if (!port) {
        for (unsigned i = 0; i < 16384; i++) {
            uint16_t candidate = g_sk_ephemeral; g_sk_ephemeral = candidate == 65535 ? 49152 : (uint16_t)(candidate + 1);
            if (sk_port_free(slot, addr, candidate)) { port = candidate; break; }
        }
        if (!port) return SK_EADDRINUSE;
    } else if (!sk_port_free(slot, addr, port)) return SK_EADDRINUSE;
    g_efd[slot].addr = addr; g_efd[slot].port = port; return 0;
}
int dm_sk_bind(int fd, const void *a, unsigned n) {
    if (sk_net(fd)) return dm_net_bind(fd, a, n);
    uint32_t addr; uint16_t port; if (sk_addr_read(a, n, &addr, &port)) return -1;
    int s = sk_slot(fd);
    if (s < 0) return sk_error(SK_EBADF);
    dm_host_mutex_lock(&g_efd_m);
    int err = !sk_is_sock(g_efd[s].used) ? SK_EBADF : (g_efd[s].used == SK_TCP && (g_efd[s].listening || g_efd[s].connected)) ? SK_EINVAL : sk_bind_locked(s, addr, port);
    pthread_mutex_unlock(&g_efd_m);
    return err ? sk_error(err) : 0;
}
int dm_sk_connect(int fd, const void *a, unsigned n) {
    if (sk_net(fd)) return dm_net_connect(fd, a, n);
    uint32_t addr = 0; uint16_t port = 0; int disconnect = a && n >= 2 && ((const uint8_t *)a)[1] == 0;
    if (!disconnect && sk_addr_read(a, n, &addr, &port)) return -1;
    if (!disconnect && !port) return sk_error(SK_EINVAL);
    int s = sk_slot(fd);
    if (s < 0) return sk_error(SK_EBADF);
    dm_host_mutex_lock(&g_efd_m); int err = 0;
    if (g_efd[s].used == SK_UDP) {
        if (!g_efd[s].port && (err = sk_bind_locked(s, 0, 0))) {}
        else { g_efd[s].connected = !disconnect; g_efd[s].peer_addr = addr ? addr : 0x7f000001; g_efd[s].peer_port = port; }
    } else if (g_efd[s].used == SK_TCP) {
        if (disconnect || g_efd[s].listening) err = SK_EINVAL;
        else if (g_efd[s].connected) err = SK_EISCONN;
        else {
            uint32_t target_addr = addr ? addr : 0x7f000001;
            int listener = -1;
            for (int i = 0; i < EFD_MAX; i++) if (g_efd[i].used == SK_TCP && g_efd[i].listening && g_efd[i].port == port && (!g_efd[i].addr || g_efd[i].addr == target_addr)) {
                if (listener < 0 || (g_efd[i].addr && !g_efd[listener].addr)) listener = i;
            }
            if (listener < 0 || g_efd[listener].accept_count >= g_efd[listener].backlog) err = SK_ECONNREFUSED;
            else if (!g_efd[s].port && (err = sk_bind_locked(s, 0, 0))) {}
            else {
                sk_pipe *pipe = calloc(1, sizeof *pipe);
                if (!pipe) err = SK_ENOBUFS;
                else {
                    pipe->refs = 2;
                    pipe->max_cap[0] = (size_t)g_efd[s].rcvbuf;
                    pipe->max_cap[1] = (size_t)g_efd[listener].rcvbuf;
                    pipe->addr[0] = g_efd[s].addr ? g_efd[s].addr : 0x7f000001;
                    pipe->port[0] = g_efd[s].port;
                    pipe->addr[1] = g_efd[listener].addr ? g_efd[listener].addr : target_addr;
                    pipe->port[1] = g_efd[listener].port;
                    g_efd[s].pipe = pipe; g_efd[s].pipe_side = 0; g_efd[s].connected = 1;
                    g_efd[s].peer_addr = pipe->addr[1]; g_efd[s].peer_port = pipe->port[1];
                    if (g_efd[listener].accept_tail) g_efd[listener].accept_tail->accept_next = pipe;
                    else g_efd[listener].accept_head = pipe;
                    g_efd[listener].accept_tail = pipe; g_efd[listener].accept_count++;
                    pthread_cond_broadcast(&g_efd_c);
                }
            }
        }
    } else err = SK_EBADF;
    pthread_mutex_unlock(&g_efd_m); return err ? sk_error(err) : 0;
}
int dm_sk_name(int fd, void *a, unsigned *n, int peer) {
    if (sk_net(fd)) return dm_net_name(fd, a, n, peer);
    if (!a || !n) return sk_error(SK_EINVAL);
    int s = sk_slot(fd);
    if (s < 0) return sk_error(SK_EBADF);
    dm_host_mutex_lock(&g_efd_m); int err = 0;
    if (!sk_is_sock(g_efd[s].used)) err = SK_EBADF;
    else {
        if (peer && !g_efd[s].connected) err = SK_ENOTCONN;
        else sk_addr_write(a, n, peer ? g_efd[s].peer_addr : g_efd[s].addr, peer ? g_efd[s].peer_port : g_efd[s].port);
    }
    pthread_mutex_unlock(&g_efd_m); return err ? sk_error(err) : 0;
}
int dm_sk_shutdown(int fd, int how) {
    if (sk_net(fd)) return dm_net_shutdown(fd, how);
    int s = sk_slot(fd);
    if (s < 0) return sk_error(SK_EBADF);
    dm_host_mutex_lock(&g_efd_m); int err = 0;
    if (!sk_is_sock(g_efd[s].used)) err = SK_EBADF;
    else if (how < 0 || how > 2) err = SK_EINVAL;
    else {
        if (!g_efd[s].connected) err = SK_ENOTCONN;
        else {
            if (how != 1) g_efd[s].shut_read = 1;
            if (how != 0) {
                g_efd[s].shut_write = 1;
                if (g_efd[s].pipe) g_efd[s].pipe->shut_write[g_efd[s].pipe_side] = 1;
            }
            pthread_cond_broadcast(&g_efd_c);
        }
    }
    pthread_mutex_unlock(&g_efd_m); return err ? sk_error(err) : 0;
}
int dm_sk_fcntl(int fd, int cmd, int value) {
    if (sk_net(fd)) return dm_net_fcntl(fd, cmd, value);
    int s = sk_slot(fd);
    if (s < 0) return sk_error(SK_EBADF);
    dm_host_mutex_lock(&g_efd_m); int r = 0, err = 0;
    if (!g_efd[s].used) err = SK_EBADF;
    else {
        if (cmd == 1) r = g_efd[s].fdflags;
        else if (cmd == 2) g_efd[s].fdflags = value & 1;
        else if (cmd == 3) r = g_efd[s].used == SK_EFD ? (g_efd[s].flags & 6 ? SK_NONBLOCK : 0) : g_efd[s].flags;
        else if (cmd == 4) { if (g_efd[s].used == SK_EFD) g_efd[s].flags = (g_efd[s].flags & ~6) | (value & SK_NONBLOCK ? 2 : 0); else g_efd[s].flags = value & SK_NONBLOCK; }
        else err = SK_EINVAL;
    }
    pthread_mutex_unlock(&g_efd_m); return err ? sk_error(err) : r;
}
int dm_sk_setopt(int fd, int level, int option, const void *value, unsigned size) {
    if (sk_net(fd)) return dm_net_sockopt(fd, level, option, (void *)value, &size, 1);
    if (!value) return sk_error(SK_EINVAL);
    int s = sk_slot(fd);
    if (s < 0) return sk_error(SK_EBADF);
    dm_host_mutex_lock(&g_efd_m); int err = 0;
    if (!sk_is_sock(g_efd[s].used)) err = SK_EBADF;
    else if (level == 0xffff && (option == 0x1006 || option == 0x1005) && size >= 16) {
        int64_t tv[2]; memcpy(tv, value, sizeof tv);
        if (tv[0] < 0 || tv[0] > INT64_MAX / 1000000000 - 1 || tv[1] < 0 || tv[1] >= 1000000) err = SK_EINVAL;
        else if (option == 0x1006) g_efd[s].recv_timeout = tv[0] * 1000000000 + tv[1] * 1000;
        else g_efd[s].send_timeout = tv[0] * 1000000000 + tv[1] * 1000;
    } else if (level == 0xffff && option == 0x80) {
        if (size < 8) err = SK_EINVAL;
        else { int lg[2]; memcpy(lg, value, sizeof lg); g_efd[s].linger_on = !!lg[0]; g_efd[s].linger_sec = lg[1]; }
    } else if (level == 0xffff && size >= sizeof(int)) {
        int v; memcpy(&v, value, sizeof v);
        if (option == 4 || option == 0x200) { g_efd[s].reuse &= ~option; if (v) g_efd[s].reuse |= option; }
        // Horizon's sockets are FreeBSD's, where SO_NO_OFFLOAD and SO_NO_DDP are plain so_options bits any socket takes. Crysis 3 Remastered's CryNetwork sets
        // SO_NO_OFFLOAD on its two wake-up sockets at start-up (main+0x102666c) and gives up its socket manager for a null one when the call fails
        else if (option == 0x4000 || option == 0x8000) { g_efd[s].no_offload &= ~option; if (v) g_efd[s].no_offload |= option; }
        else if (option == 8) g_efd[s].keepalive = !!v;
        else if (option == 0x20) g_efd[s].broadcast = !!v;
        else if (option == 0x800) g_efd[s].nosigpipe = !!v;
        else if (option == 0x1001 || option == 0x1002) {
            if (v <= 0) err = SK_EINVAL;
            else {
                if (v > SK_QUEUE_MAX) v = SK_QUEUE_MAX;
                if (option == 0x1001) g_efd[s].sndbuf = v;
                else {
                    g_efd[s].rcvbuf = v;
                    if (g_efd[s].pipe) {
                        int side = g_efd[s].pipe_side;
                        size_t mc = (size_t)v;
                        if (mc < g_efd[s].pipe->len[side]) mc = g_efd[s].pipe->len[side];
                        g_efd[s].pipe->max_cap[side] = mc;
                        pthread_cond_broadcast(&g_efd_c);
                    }
                }
            }
        } else err = SK_ENOPROTOOPT;
    } else if (level == 6 && g_efd[s].used == SK_TCP) {
        if (option == 1) {
            if (size < sizeof(int)) err = SK_EINVAL;
            else { int v; memcpy(&v, value, sizeof v); g_efd[s].nodelay = !!v; }
        } else err = SK_ENOPROTOOPT;
    } else if (level == 0) {
        // Basic IPPROTO_IP options (IP_TOS, IP_TTL, IP_MULTICAST_TTL, IP_MULTICAST_LOOP) used by UE4 FUdpSocketBuilder on local UDP sockets.
        int v = 0;
        if (option == 3 || option == 4) {
            if (size < sizeof(int)) err = SK_EINVAL;
            else {
                memcpy(&v, value, sizeof v);
                if (option == 4 && (v < 0 || v > 255)) err = SK_EINVAL;
                else if (option == 3) g_efd[s].ip_tos = v;
                else g_efd[s].ip_ttl = v;
            }
        } else if (option == 10 || option == 11) {
            if (size == 1) v = *(const uint8_t *)value;
            else if (size >= sizeof(int)) memcpy(&v, value, sizeof v);
            else err = SK_EINVAL;
            if (!err) {
                if (option == 10) { if (v < 0 || v > 255) err = SK_EINVAL; else g_efd[s].mcast_ttl = v; }
                else g_efd[s].mcast_loop = !!v;
            }
        } else err = SK_ENOPROTOOPT;
    } else err = SK_ENOPROTOOPT;
    pthread_mutex_unlock(&g_efd_m); return err ? sk_error(err) : 0;
}
int dm_sk_getopt(int fd, int level, int option, void *value, unsigned *size) {
    if (sk_net(fd)) return dm_net_sockopt(fd, level, option, value, size, 0);
    if (!value || !size) return sk_error(SK_EINVAL);
    int s = sk_slot(fd);
    if (s < 0) return sk_error(SK_EBADF);
    dm_host_mutex_lock(&g_efd_m); int err = 0, v = 0;
    if (!sk_is_sock(g_efd[s].used)) err = SK_EBADF;
    else if (level == 0) {
        if (option == 3 || option == 4) {
            if (*size < sizeof v) err = SK_EINVAL;
            else { v = option == 3 ? g_efd[s].ip_tos : g_efd[s].ip_ttl; memcpy(value, &v, sizeof v); *size = sizeof v; }
        } else if (option == 10 || option == 11) {
            v = option == 10 ? g_efd[s].mcast_ttl : g_efd[s].mcast_loop;
            if (*size == 1) { *(uint8_t *)value = (uint8_t)v; *size = 1; }
            else if (*size >= sizeof v) { memcpy(value, &v, sizeof v); *size = sizeof v; }
            else err = SK_EINVAL;
        } else err = SK_ENOPROTOOPT;
    } else if (level == 6 && g_efd[s].used == SK_TCP) {
        if (option == 1) {
            if (*size < sizeof v) err = SK_EINVAL;
            else { v = g_efd[s].nodelay; memcpy(value, &v, sizeof v); *size = sizeof v; }
        } else err = SK_ENOPROTOOPT;
    } else if (level != 0xffff) err = SK_ENOPROTOOPT;
    else if ((option == 0x1006 || option == 0x1005) && *size >= 16) {
        int64_t ns = option == 0x1006 ? g_efd[s].recv_timeout : g_efd[s].send_timeout;
        int64_t tv[2] = {ns / 1000000000, ns % 1000000000 / 1000}; memcpy(value, tv, sizeof tv); *size = sizeof tv;
    } else if (option == 0x80) {
        if (*size < 8) err = SK_EINVAL;
        else { int lg[2] = {g_efd[s].linger_on, g_efd[s].linger_sec}; memcpy(value, lg, sizeof lg); *size = sizeof lg; }
    } else if (*size < sizeof v) err = SK_EINVAL;
    else {
        if (option == 0x1008) v = g_efd[s].used == SK_TCP ? 1 : 2;
        else if (option == 0x1007) v = 0;
        else if (option == 0x1016) v = g_efd[s].used == SK_TCP ? 6 : 17;
        else if (option == 2) v = !!g_efd[s].listening;
        else if (option == 4 || option == 0x200) v = !!(g_efd[s].reuse & option);
        else if (option == 8) v = g_efd[s].keepalive;
        else if (option == 0x4000 || option == 0x8000) v = g_efd[s].no_offload & option;   // FreeBSD returns the option's bit
        else if (option == 0x20) v = g_efd[s].broadcast;
        else if (option == 0x800) v = g_efd[s].nosigpipe;
        else if (option == 0x1001) v = g_efd[s].sndbuf; else if (option == 0x1002) v = g_efd[s].rcvbuf;
        else err = SK_ENOPROTOOPT;
        if (!err) { memcpy(value, &v, sizeof v); *size = sizeof v; }
    }
    pthread_mutex_unlock(&g_efd_m); return err ? sk_error(err) : 0;
}
long dm_sk_sendto(int fd, const void *data, unsigned long n, int flags, const void *a, unsigned al) {
    if (sk_net(fd)) return dm_net_send(fd, data, n, flags, a, al);
    if (!data && n) return sk_error(SK_EINVAL);
    if (flags & ~(SK_MSG_DONTWAIT | 4 | 0x20000)) return sk_error(SK_EOPNOTSUPP);
    uint32_t addr = 0; uint16_t port = 0; if (a && sk_addr_read(a, al, &addr, &port)) return -1;
    int s = sk_slot(fd);
    if (s < 0) return sk_error(SK_EBADF);
    dm_host_mutex_lock(&g_efd_m); long r = -1; int err = 0;
    if (g_efd[s].used == SK_TCP) {
        if (!g_efd[s].connected || !g_efd[s].pipe) { err = SK_ENOTCONN; goto done; }
        if (!n) { r = 0; goto done; }
        uint64_t gen = g_efd[s].generation, start = guest_ns();
        for (;;) {
            if (g_efd[s].used != SK_TCP || g_efd[s].generation != gen) { err = SK_EBADF; break; }
            sk_pipe *pipe = g_efd[s].pipe;
            int side = g_efd[s].pipe_side, peer = 1 - side;
            if (!pipe) { err = SK_ENOTCONN; break; }
            if (g_efd[s].shut_write || pipe->shut_write[side] || pipe->closed[peer]) { err = SK_EPIPE; break; }
            long wrote = sk_pipe_write_locked(pipe, peer, data, n);
            if (wrote < 0) { err = (int)-wrote; break; }
            if (wrote > 0) { pthread_cond_broadcast(&g_efd_c); r = wrote; break; }
            if (flags & SK_MSG_DONTWAIT || g_efd[s].flags & SK_NONBLOCK) { err = SK_EAGAIN; break; }
            int64_t left = g_efd[s].send_timeout ? g_efd[s].send_timeout - (int64_t)(guest_ns() - start) : 100000000;
            if (left <= 0) { err = SK_EAGAIN; break; }
            if (dm_detclock_enabled() && left > 1000000) left = 1000000;
            dm_guest_cond_wait_ns(&g_efd_c, &g_efd_m, left);
        }
        goto done;
    }
    if (g_efd[s].used != SK_UDP) { err = SK_EBADF; goto done; }
    if (n > SK_UDP_MAX) { err = SK_EMSGSIZE; goto done; }
    if (g_efd[s].shut_write) { err = SK_EPIPE; goto done; }
    if (!a) { if (!g_efd[s].connected) { err = SK_EDESTADDRREQ; goto done; } addr = g_efd[s].peer_addr; port = g_efd[s].peer_port; }
    if (!port) { err = SK_EINVAL; goto done; }
    if (!addr) addr = 0x7f000001;
    if (!g_efd[s].port && (err = sk_bind_locked(s, 0, 0))) goto done;
    uint32_t src = g_efd[s].addr ? g_efd[s].addr : 0x7f000001;
    int target = -1, specificity = -1;
    for (int i = 0; i < EFD_MAX; i++) if (g_efd[i].used == SK_UDP && !g_efd[i].shut_read && g_efd[i].port == port && (!g_efd[i].addr || g_efd[i].addr == addr)) {
        if (g_efd[i].connected && (g_efd[i].peer_addr != src || g_efd[i].peer_port != g_efd[s].port)) continue;
        int score = (g_efd[i].addr != 0) + 2 * g_efd[i].connected;
        if (score > specificity) { target = i; specificity = score; }
    }
    if (target >= 0) { int i = target;
        // UDP drops a datagram when the receive queue is full; the sender still succeeds, as it has no delivery acknowledgement.
        if (g_efd[i].packets < SK_PACKET_MAX && n <= (size_t)g_efd[i].rcvbuf && g_efd[i].queued <= (size_t)g_efd[i].rcvbuf - n) {
            sk_packet *p = malloc(sizeof *p + n);
            if (!p) { err = SK_ENOBUFS; goto done; }
            p->next = NULL; p->addr = src; p->port = g_efd[s].port; p->size = n; if (n) memcpy(p->data, data, n);
            if (g_efd[i].tail) g_efd[i].tail->next = p; else g_efd[i].head = p;
            g_efd[i].tail = p; g_efd[i].queued += n; g_efd[i].packets++; pthread_cond_broadcast(&g_efd_c);
        }
    }
    r = (long)n;
done:
    pthread_mutex_unlock(&g_efd_m); if (r < 0) dm_sk_set_errno(err); return r;
}
// Read / Write on an event descriptor move its 8-byte counter, in either mode
static long sk_net_read(int fd, void *data, unsigned long size) {
    if (!dm_net_is_event(fd)) return dm_net_recv(fd, data, size, 0, NULL, NULL);
    if (!data || size < sizeof(uint64_t)) return sk_error(SK_EINVAL);
    uint64_t v; if (dm_net_eventfd_read(fd, &v)) return -1;
    memcpy(data, &v, sizeof v); return sizeof v;
}
static long sk_net_write(int fd, const void *data, unsigned long size) {
    if (!dm_net_is_event(fd)) return dm_net_send(fd, data, size, 0, NULL, 0);
    if (!data || size < sizeof(uint64_t)) return sk_error(SK_EINVAL);
    uint64_t v; memcpy(&v, data, sizeof v); return dm_net_eventfd_write(fd, v) ? -1 : (long)sizeof v;
}
long dm_sk_read(int fd, void *data, unsigned long size) {
    if (sk_net(fd)) return sk_net_read(fd, data, size);
    dm_host_mutex_lock(&g_efd_m); int event = efd_used(fd); pthread_mutex_unlock(&g_efd_m);
    if (!event) return dm_sk_recvfrom(fd, data, size, 0, NULL, NULL);
    if (!data || size < sizeof(uint64_t)) return sk_error(SK_EINVAL);
    uint64_t v; if (efd_read(fd, &v)) return -1; memcpy(data, &v, sizeof v); return sizeof v;
}
long dm_sk_write(int fd, const void *data, unsigned long size) {
    if (sk_net(fd)) return sk_net_write(fd, data, size);
    dm_host_mutex_lock(&g_efd_m); int event = efd_used(fd); pthread_mutex_unlock(&g_efd_m);
    if (!event) return dm_sk_sendto(fd, data, size, 0, NULL, 0);
    if (!data || size < sizeof(uint64_t)) return sk_error(SK_EINVAL);
    uint64_t v; memcpy(&v, data, sizeof v); return efd_write(fd, v) ? -1 : (long)sizeof v;
}
long dm_sk_recvfrom(int fd, void *data, unsigned long n, int flags, void *a, unsigned *al) {
    if (sk_net(fd)) return dm_net_recv(fd, data, n, flags, a, al);
    if ((!data && n) || (a && !al)) return sk_error(SK_EINVAL);
    if (flags & ~(SK_MSG_DONTWAIT | SK_MSG_PEEK | SK_MSG_WAITALL)) return sk_error(SK_EOPNOTSUPP);
    int s = sk_slot(fd);
    if (s < 0) return sk_error(SK_EBADF);
    dm_host_mutex_lock(&g_efd_m); long r = -1; int err = 0;
    if (g_efd[s].used == SK_TCP) {
        if (!g_efd[s].connected || !g_efd[s].pipe) { err = SK_ENOTCONN; goto done; }
        if (!n) { r = 0; goto done; }
        uint64_t gen = g_efd[s].generation, start = guest_ns();
        size_t total = 0;
        for (;;) {
            if (g_efd[s].used != SK_TCP || g_efd[s].generation != gen) { err = SK_EBADF; break; }
            if (g_efd[s].shut_read) { r = (long)total; break; }
            sk_pipe *pipe = g_efd[s].pipe;
            int side = g_efd[s].pipe_side, peer = 1 - side;
            if (!pipe) { err = SK_ENOTCONN; break; }
            if (pipe->len[side]) {
                size_t got = sk_pipe_read_locked(pipe, side, (uint8_t *)data + total, n - total, !!(flags & SK_MSG_PEEK));
                total += got;
                if (!(flags & SK_MSG_PEEK)) pthread_cond_broadcast(&g_efd_c);
                if ((flags & SK_MSG_PEEK) || !(flags & SK_MSG_WAITALL) || total == n) {
                    if (al) *al = 0;
                    r = (long)total; break;
                }
                continue;
            }
            if (pipe->shut_write[peer] || pipe->closed[peer]) {
                if (total && al) *al = 0;
                r = (long)total; break;
            }
            if (flags & SK_MSG_DONTWAIT || g_efd[s].flags & SK_NONBLOCK) {
                if (total) { if (al) *al = 0; r = (long)total; }
                else err = SK_EAGAIN;
                break;
            }
            int64_t left = g_efd[s].recv_timeout ? g_efd[s].recv_timeout - (int64_t)(guest_ns() - start) : 100000000;
            if (left <= 0) {
                if (total) { if (al) *al = 0; r = (long)total; }
                else err = SK_EAGAIN;
                break;
            }
            if (dm_detclock_enabled() && left > 1000000) left = 1000000;
            dm_guest_cond_wait_ns(&g_efd_c, &g_efd_m, left);
        }
        goto done;
    }
    if (g_efd[s].used != SK_UDP) { err = SK_EBADF; goto done; }
    if (flags & SK_MSG_WAITALL) { err = SK_EOPNOTSUPP; goto done; }
    uint64_t gen = g_efd[s].generation, start = guest_ns();
    for (;;) {
        if (g_efd[s].used != SK_UDP || g_efd[s].generation != gen) { err = SK_EBADF; break; }
        sk_packet *p = g_efd[s].head;
        if (p) {
            size_t copied = n < p->size ? n : p->size; if (copied) memcpy(data, p->data, copied); sk_addr_write(a, al, p->addr, p->port); r = (long)copied;
            if (!(flags & SK_MSG_PEEK)) { g_efd[s].head = p->next; if (!p->next) g_efd[s].tail = NULL; g_efd[s].queued -= p->size; g_efd[s].packets--; free(p); }
            break;
        }
        if (g_efd[s].shut_read) { r = 0; break; }
        if (flags & SK_MSG_DONTWAIT || g_efd[s].flags & SK_NONBLOCK) { err = SK_EAGAIN; break; }
        int64_t left = g_efd[s].recv_timeout ? g_efd[s].recv_timeout - (int64_t)(guest_ns() - start) : 100000000;
        if (left <= 0) { err = SK_EAGAIN; break; }
        if (dm_detclock_enabled() && left > 1000000) left = 1000000;
        dm_guest_cond_wait_ns(&g_efd_c, &g_efd_m, left);
    }
done:
    pthread_mutex_unlock(&g_efd_m); if (r < 0) dm_sk_set_errno(err); return r;
}
// Closed/reused descriptors from this wait report POLLNVAL. Descriptors the host never made retain the prior offline behavior: nothing ready at the timeout.
static int efd_ready(sk_pollfd *p, uint64_t n, uint64_t open, const uint64_t generation[EFD_MAX]) {
    int ready = 0;
    for (uint64_t i = 0; i < n; i++) {
        p[i].revents = 0; int s = sk_slot(p[i].fd);
        if (s < 0 || !(open >> s & 1)) continue;
        if (!g_efd[s].used || g_efd[s].generation != generation[s]) { p[i].revents = SK_POLLNVAL; ready++; continue; }
        if (g_efd[s].used == SK_TCP) {
            if (g_efd[s].listening) {
                if (g_efd[s].accept_head) p[i].revents |= p[i].events & (SK_POLLIN | SK_POLLRDNORM);
            } else if (g_efd[s].connected && g_efd[s].pipe) {
                sk_pipe *pipe = g_efd[s].pipe;
                int side = g_efd[s].pipe_side, peer = 1 - side;
                if (pipe->len[side] || pipe->shut_write[peer] || pipe->closed[peer] || g_efd[s].shut_read)
                    p[i].revents |= p[i].events & (SK_POLLIN | SK_POLLRDNORM);
                if (!g_efd[s].shut_write && !pipe->shut_write[side] && !pipe->closed[peer] && pipe->len[peer] < pipe->max_cap[peer])
                    p[i].revents |= p[i].events & (SK_POLLOUT | SK_POLLWRNORM);
                if (pipe->closed[peer]) p[i].revents |= SK_POLLHUP;
            }
        } else {
            if (g_efd[s].used == SK_EFD ? g_efd[s].count != 0 : (g_efd[s].head != NULL || g_efd[s].shut_read)) p[i].revents |= p[i].events & (SK_POLLIN | SK_POLLRDNORM);
            if (g_efd[s].used == SK_EFD || !g_efd[s].shut_write) p[i].revents |= p[i].events & (SK_POLLOUT | SK_POLLWRNORM);
        }
        if (p[i].revents) ready++;
    }
    return ready;
}
static int sk_poll_local(void *fds, uint64_t n, int ms);
// Network mode: sockets and event descriptors are all the transport's, so one host poll waits on them (hle_net_backend.c). A descriptor below its range is none of this
// mode's and never becomes ready; an endless wait returns after 100 ms, as the local one below does
int dm_sk_poll(void *fds, uint64_t n, int ms) {
    if (n > DM_NET_FD_END) return sk_error(SK_EINVAL);
    sk_pollfd *p = fds; int net = 0;
    if ((p || !n) && dm_net_enabled()) for (uint64_t i = 0; i < n; i++) if (dm_net_owns(p[i].fd)) net = 1;
    if (!net) return sk_poll_local(fds, n, ms);
    for (uint64_t i = 0; i < n; i++) p[i].revents = 0;
    return dm_net_poll(fds, n, ms < 0 ? 100 : ms);
}
static int sk_poll_local(void *fds, uint64_t n, int ms) {
    sk_pollfd *p = fds; uint64_t open = 0, generation[EFD_MAX] = {0};
    if (!p && n) return sk_error(SK_EINVAL);
    dm_host_mutex_lock(&g_efd_m);
    for (uint64_t i = 0; i < n; i++) {
        int s = sk_slot(p[i].fd);
        if (s >= 0 && g_efd[s].used) { open |= 1ull << s; generation[s] = g_efd[s].generation; }
    }
    for (uint64_t i = 0; i < n; i++) p[i].revents = 0;
    if (!open) { pthread_mutex_unlock(&g_efd_m); return sk_idle(ms); }
    // Periodically return from an endless wait, as before, so guest garbage collection/shutdown can observe a thread outside the host hook.
    int64_t limit = (ms < 0 ? 100 : (int64_t)ms) * 1000000; uint64_t start = guest_ns(); int ready;
    while (!(ready = efd_ready(p, n, open, generation))) {
        int64_t left = limit - (int64_t)(guest_ns() - start); if (left <= 0) break;
        dm_guest_cond_wait_ns(&g_efd_c, &g_efd_m, dm_detclock_enabled() && left > 1000000 ? 1000000 : left);
    }
    pthread_mutex_unlock(&g_efd_m); return ready;
}
// fd_set is 1024 bits; timeval is {i64 seconds, i64 microseconds}. Offline, only this service's descriptors can become ready; network mode watches its descriptors too.
// The exception set is urgent data (POLLPRI), which only a network-mode TCP socket can have. As in BSD, the result counts every bit set across the three sets.
int dm_sk_select(int nfds, uint64_t *r, uint64_t *w, uint64_t *e, const int64_t *tv) {
    if (nfds < 0 || (tv && (tv[0] < 0 || tv[1] < 0 || tv[1] >= 1000000))) return sk_error(SK_EINVAL);
    if (nfds > 1024) nfds = 1024;
    int net = nfds > DM_NET_FD_BASE && dm_net_enabled(), first = net ? 0 : DM_LOCAL_FD_BASE, limit = net ? DM_NET_FD_END : DM_LOCAL_FD_BASE + EFD_MAX;
    uint64_t *sets[3] = {r, w, e}; static const int16_t ask[3] = {SK_POLLIN, SK_POLLOUT, SK_POLLPRI};
    sk_pollfd stack_p[EFD_MAX], *p = stack_p, *heap = NULL; int np = 0;
    if (net) { heap = calloc((size_t)DM_NET_FD_END, sizeof *heap); if (!heap) return sk_error(12); p = heap; }
    for (int fd = first; fd < nfds && fd < limit; fd++) { int in = 0; int16_t ev = 0;
        for (int k = 0; k < 3; k++) if (sets[k] && sets[k][fd >> 6] >> (fd & 63) & 1) { in = 1; ev |= ask[k]; }
        if (in) p[np++] = (sk_pollfd){fd, ev, 0};
    }
    int64_t ms = tv ? (tv[0] > 0x7fffffff / 1000 ? 0x7fffffff : tv[0] * 1000 + (tv[1] + 999) / 1000) : -1;
    if (ms > 0x7fffffff) ms = 0x7fffffff;
    if (dm_sk_poll(p, (uint64_t)np, (int)ms) < 0) { free(heap); return -1; }
    for (int i = 0; i < np; i++) if (p[i].revents & SK_POLLNVAL) { free(heap); return sk_error(SK_EBADF); }
    for (int k = 0; k < 3; k++) if (sets[k]) for (int fd = 0; fd < nfds; fd++) sets[k][fd >> 6] &= ~(1ull << (fd & 63));
    int n = 0;
    for (int i = 0; i < np; i++) {
        int16_t gone = (int16_t)(p[i].revents & (SK_POLLERR | SK_POLLHUP));   // an error or hangup makes a read or write return at once, so select reports it ready
        if ((p[i].revents & (SK_POLLIN | SK_POLLRDNORM) || (gone && p[i].events & SK_POLLIN)) && r) { r[p[i].fd >> 6] |= 1ull << (p[i].fd & 63); n++; }
        if ((p[i].revents & SK_POLLOUT || (gone && p[i].events & SK_POLLOUT)) && w) { w[p[i].fd >> 6] |= 1ull << (p[i].fd & 63); n++; }
        if (p[i].revents & SK_POLLPRI && e) { e[p[i].fd >> 6] |= 1ull << (p[i].fd & 63); n++; }
    }
    free(heap); return n;
}
SKF("_ZN2nn6socket6SocketENS0_6FamilyENS0_4TypeENS0_8ProtocolE", h_sk_Socket, int a, int b, int c) { return dm_sk_socket(a, b, c); }
SKF("_ZN2nn6socket4BindEiPKNS0_8SockAddrEj", h_sk_Bind, int s, const void *a, unsigned n) { return dm_sk_bind(s, a, n); }
SKF("_ZN2nn6socket7ConnectEiPKNS0_8SockAddrEj", h_sk_Connect, int s, const void *a, unsigned n) { return dm_sk_connect(s, a, n); }
int dm_sk_listen(int fd, int backlog) {
    if (sk_net(fd)) return dm_net_listen(fd, backlog);
    int s = sk_slot(fd);
    if (s < 0) return sk_error(SK_EBADF);
    dm_host_mutex_lock(&g_efd_m); int err = 0;
    if (g_efd[s].used != SK_TCP) err = g_efd[s].used == SK_UDP ? SK_EOPNOTSUPP : SK_EBADF;
    else if (g_efd[s].connected) err = SK_EINVAL;
    else if (!g_efd[s].port && (err = sk_bind_locked(s, 0, 0))) {}
    else {
        g_efd[s].listening = 1;
        g_efd[s].backlog = backlog <= 0 ? 1 : backlog > SK_BACKLOG_MAX ? SK_BACKLOG_MAX : backlog;
    }
    pthread_mutex_unlock(&g_efd_m); return err ? sk_error(err) : 0;
}
int dm_sk_accept(int fd, void *a, unsigned *n) {
    if (sk_net(fd)) return dm_net_accept(fd, a, n);
    if (a && !n) return sk_error(SK_EINVAL);
    int s = sk_slot(fd);
    if (s < 0) return sk_error(SK_EBADF);
    dm_host_mutex_lock(&g_efd_m); int r = -1, err = 0;
    if (g_efd[s].used != SK_TCP) { err = g_efd[s].used == SK_UDP ? SK_EOPNOTSUPP : SK_EBADF; goto done; }
    if (!g_efd[s].listening) { err = SK_EINVAL; goto done; }
    uint64_t gen = g_efd[s].generation, start = guest_ns();
    for (;;) {
        if (g_efd[s].used != SK_TCP || g_efd[s].generation != gen || !g_efd[s].listening) { err = SK_EBADF; break; }
        if (g_efd[s].accept_head) {
            int acc = sk_new_locked(SK_TCP);
            if (acc < 0) { err = -acc; break; }
            sk_pipe *pipe = g_efd[s].accept_head;
            g_efd[s].accept_head = pipe->accept_next;
            if (!g_efd[s].accept_head) g_efd[s].accept_tail = NULL;
            pipe->accept_next = NULL; g_efd[s].accept_count--;
            g_efd[acc].pipe = pipe; g_efd[acc].pipe_side = 1; g_efd[acc].connected = 1; g_efd[acc].accepted = 1;
            g_efd[acc].flags = g_efd[s].flags; g_efd[acc].reuse = g_efd[s].reuse;
            g_efd[acc].rcvbuf = g_efd[s].rcvbuf; g_efd[acc].sndbuf = g_efd[s].sndbuf;
            g_efd[acc].nodelay = g_efd[s].nodelay; g_efd[acc].keepalive = g_efd[s].keepalive;
            g_efd[acc].nosigpipe = g_efd[s].nosigpipe; g_efd[acc].no_offload = g_efd[s].no_offload;
            g_efd[acc].addr = pipe->addr[1]; g_efd[acc].port = pipe->port[1];
            g_efd[acc].peer_addr = pipe->addr[0]; g_efd[acc].peer_port = pipe->port[0];
            sk_addr_write(a, n, g_efd[acc].peer_addr, g_efd[acc].peer_port);
            r = DM_LOCAL_FD_BASE + acc; break;
        }
        if (g_efd[s].flags & SK_NONBLOCK) { err = SK_EAGAIN; break; }
        int64_t left = g_efd[s].recv_timeout ? g_efd[s].recv_timeout - (int64_t)(guest_ns() - start) : 100000000;
        if (left <= 0) { err = SK_EAGAIN; break; }
        if (dm_detclock_enabled() && left > 1000000) left = 1000000;
        dm_guest_cond_wait_ns(&g_efd_c, &g_efd_m, left);
    }
done:
    pthread_mutex_unlock(&g_efd_m); return r < 0 ? sk_error(err) : r;
}
SKF("_ZN2nn6socket6ListenEii", h_sk_Listen, int s, int n) { return dm_sk_listen(s, n); }
SKF("_ZN2nn6socket6AcceptEiPNS0_8SockAddrEPj", h_sk_Accept, int s, void *a, unsigned *n) { return dm_sk_accept(s, a, n); }
SKF("_ZN2nn6socket5CloseEi", h_sk_Close, int s) { return dm_sk_close(s); }
SKF("_ZN2nn6socket11GetPeerNameEiPNS0_8SockAddrEPj", h_sk_GetPeerName, int s, void *a, unsigned *n) { return dm_sk_name(s, a, n, 1); }
SKF("_ZN2nn6socket11GetSockNameEiPNS0_8SockAddrEPj", h_sk_GetSockName, int s, void *a, unsigned *n) { return dm_sk_name(s, a, n, 0); }
SKF("_ZN2nn6socket10GetSockOptEiNS0_5LevelENS0_6OptionEPvPj", h_sk_GetSockOpt, int s, int l, int o, void *v, unsigned *n) { return dm_sk_getopt(s, l, o, v, n); }
SKF("_ZN2nn6socket10SetSockOptEiNS0_5LevelENS0_6OptionEPKvj", h_sk_SetSockOpt, int s, int l, int o, const void *v, unsigned n) { return dm_sk_setopt(s, l, o, v, n); }
SKF("_ZN2nn6socket5FcntlEiNS0_12FcntlCommandEz", h_sk_Fcntl, int s, int c, int v) { return dm_sk_fcntl(s, c, v); }
// SDK 21 overloads Star Fox imports: plain sockaddr, the ShutdownMethod enum, Read / Write and a name lookup without options; SetAllocator keeps nothing, as no session is created
SKF("_ZN2nn6socket11GetPeerNameEiP8sockaddrPj", h_sk_GetPeerName21, int s, void *a, unsigned *n) { return dm_sk_name(s, a, n, 1); }
SKF("_ZN2nn6socket8ShutdownEiNS0_14ShutdownMethodE", h_sk_Shutdown21, int s, int how) { return dm_sk_shutdown(s, how); }
HLE_FORCE("_ZN2nn6socket4ReadEiPvm", "local UDP/EventFd (offline BSD service)", long, h_sk_Read, int s, void *b, unsigned long n) { return dm_sk_read(s, b, n); }
HLE_FORCE("_ZN2nn6socket5WriteEiPKvm", "local UDP/EventFd (offline BSD service)", long, h_sk_Write, int s, const void *b, unsigned long n) { return dm_sk_write(s, b, n); }
HLE_FORCE("_ZN2nn6socket16GetHostEntByNameEPKc", "name resolution: IPv4 literals locally, DNS in online mode", void *, h_sk_GetHostEnt21, const char *n) { return dm_net_gethostbyname(n, 0); }
// No guest BSD session needs the allocator, but the caller checks the SDK Result.
HLE_FORCE("_ZN2nn6socket12SetAllocatorEPNS_14MemoryResourceE", "socket library allocator; no guest session", Result, h_sk_SetAlloc, void *r) { (void)r; return RES_OK; }
SKF("_ZN2nn6socket4PollEPNS0_6PollFdEmi", h_sk_Poll, void *f, unsigned long n, int t) { return dm_sk_poll(f, n, t); }
// The C library's poll (SDK 21's nnmusl, Star Fox): it needs the socket state of the initialization cut above and fails with EFAULT without it, which the game's loop takes as fatal, so it goes
// to the host's Poll too. SDK 21+ nnmusl socket()/accept() tag returned fds with 0x03030000 and nnmusl poll() strips & 0xffff before calling nn::socket::Poll; strip the tag on a scratch copy
// so caller pollfd.fd stays intact and both tagged (nnmusl socket) and untagged (nn::socket::*) descriptors work in offline and network modes.
SKF("poll", h_libc_Poll, void *f, unsigned long n, int t) {
    sk_pollfd *p = f;
    if (!p || !n || n > DM_NET_FD_END) return dm_sk_poll(f, n, t);
    int tagged = 0;
    for (unsigned long i = 0; i < n; i++) if (p[i].fd >= 0 && (p[i].fd & SK_NNMUSL_TAG_MASK) == SK_NNMUSL_SOCK_TAG) { tagged = 1; break; }
    if (!tagged) return dm_sk_poll(f, n, t);
    sk_pollfd stack_tmp[EFD_MAX], *tmp = stack_tmp, *heap = NULL;
    if (n > EFD_MAX) { heap = malloc(n * sizeof *heap); if (!heap) return sk_error(12); tmp = heap; }
    for (unsigned long i = 0; i < n; i++) tmp[i] = (sk_pollfd){sk_untag(p[i].fd), p[i].events, 0};
    int r = dm_sk_poll(tmp, n, t);
    if (r >= 0) for (unsigned long i = 0; i < n; i++) p[i].revents = tmp[i].revents;
    free(heap);
    return r;
}
// SDK nnmusl's multi-purpose POSIX descriptor operations (close, fcntl, read, write) consult nnmusl's internal fd table (kind == 4 for sockets, e.g. SDK 22 sdk+0x9e040) before
// forwarding to nn::socket, or (SDK 21) strip the 0x03030000 socket tag. Because dm_sk_socket / dm_net_socket replace nn::socket::Socket without populating nnmusl's table, calling
// POSIX fcntl/close/read/write on a host socket (Unity 6 baselib_Socket / UnityTransport in Chained Beasts, main+0x1c92238) fails with EBADF in nnmusl. Route open host socket
// descriptors (raw or 0x03030000-tagged) to dm_sk_* and forward all other descriptors (stdio and regular open() files in 0..63) to the SDK's own C library function.
// h_libc_Fcntl is non-variadic because AAPCS64 passes the 3rd arg in x2.
static void *sk_orig_sym(_Atomic uintptr_t *slot, const char *name) {
    uintptr_t p = atomic_load_explicit(slot, memory_order_acquire);
    if (!p) {
        void *sym = guest_sym(name);
        p = sym ? (uintptr_t)sym : 1;
        atomic_store_explicit(slot, p, memory_order_release);
    }
    return p == 1 ? NULL : (void *)p;
}
HLE_FORCE("close", "host socket close when fd is a host socket, else SDK nnmusl close", int, h_libc_Close, int fd) {
    int u = sk_untag(fd);
    if (sk_owns_open(u)) return dm_sk_close(u);
    static _Atomic uintptr_t orig; int (*fn)(int) = sk_orig_sym(&orig, "close");
    return fn ? fn(fd) : sk_error(SK_EBADF);
}
HLE_FORCE("fcntl", "host socket fcntl when fd is a host socket, else SDK nnmusl fcntl", int, h_libc_Fcntl, int fd, int cmd, intptr_t arg) {
    int u = sk_untag(fd);
    if (sk_owns_open(u)) return dm_sk_fcntl(u, cmd, (int)arg);
    static _Atomic uintptr_t orig; int (*fn)(int, int, intptr_t) = sk_orig_sym(&orig, "fcntl");
    return fn ? fn(fd, cmd, arg) : sk_error(SK_EBADF);
}
HLE_FORCE("read", "host socket/EventFd read when fd is a host socket, else SDK nnmusl read", long, h_libc_Read, int fd, void *buf, unsigned long n) {
    int u = sk_untag(fd);
    if (sk_owns_open(u)) return dm_sk_read(u, buf, n);
    static _Atomic uintptr_t orig; long (*fn)(int, void *, unsigned long) = sk_orig_sym(&orig, "read");
    return fn ? fn(fd, buf, n) : sk_error(SK_EBADF);
}
HLE_FORCE("write", "host socket/EventFd write when fd is a host socket, else SDK nnmusl write", long, h_libc_Write, int fd, const void *buf, unsigned long n) {
    int u = sk_untag(fd);
    if (sk_owns_open(u)) return dm_sk_write(u, buf, n);
    static _Atomic uintptr_t orig; long (*fn)(int, const void *, unsigned long) = sk_orig_sym(&orig, "write");
    return fn ? fn(fd, buf, n) : sk_error(SK_EBADF);
}
SKF("_ZN2nn6socket6SelectEiPNS0_5FdSetES2_S2_PNS0_7TimeValE", h_sk_Select, int n, void *r, void *w, void *e, void *t) { return dm_sk_select(n, r, w, e, t); }
// A host counter in either mode: offline this service's table, in network mode a slot of the transport's socket table, so its Poll sees the counter beside the sockets
HLE_FORCE("_ZN2nn6socket7EventFdEmNS0_12EventFdFlagsE", "a host counter descriptor: the offline service's, or the transport's in network mode", int, h_sk_EventFd, unsigned long v, int f) {
    return dm_net_enabled() ? dm_net_eventfd(v, f) : efd_create(v, f);
}
HLE_FORCE("_ZN2nn6socket11EventFdReadEiPm", "reads the host counter", int, h_sk_EventFdRead, int s, unsigned long *v) {
    uint64_t c = 0; int r = dm_net_enabled() ? dm_net_eventfd_read(s, &c) : efd_read(s, &c); if (!r && v) *v = c; return r;
}
HLE_FORCE("_ZN2nn6socket12EventFdWriteEim", "adds to the host counter and wakes its pollers", int, h_sk_EventFdWrite, int s, unsigned long v) {
    return dm_net_enabled() ? dm_net_eventfd_write(s, v) : efd_write(s, v);
}
SKF("_ZN2nn6socket17ResolverGetOptionEPNS0_14ResolverOptionENS0_17ResolverOptionKeyE", h_sk_ResGet, void *o, int k) { (void)o; (void)k; return sk_fail(); }
SKF("_ZN2nn6socket17ResolverSetOptionERKNS0_14ResolverOptionE", h_sk_ResSet, const void *o) { (void)o; return sk_fail(); }
HLE_FORCE("_ZN2nn6socket4RecvEiPvmNS0_7MsgFlagE", "local UDP (offline BSD service)", long, h_sk_Recv, int s, void *b, unsigned long n, int f) { return dm_sk_recvfrom(s, b, n, f, NULL, NULL); }
HLE_FORCE("_ZN2nn6socket8RecvFromEiPvmNS0_7MsgFlagEPNS0_8SockAddrEPj", "local UDP (offline BSD service)", long, h_sk_RecvFrom, int s, void *b, unsigned long n, int f, void *a, unsigned *al) { return dm_sk_recvfrom(s, b, n, f, a, al); }
HLE_FORCE("_ZN2nn6socket4SendEiPKvmNS0_7MsgFlagE", "local UDP (offline BSD service)", long, h_sk_Send, int s, const void *b, unsigned long n, int f) { return dm_sk_sendto(s, b, n, f, NULL, 0); }
HLE_FORCE("_ZN2nn6socket11GetAddrInfoEPKcS2_PKNS0_8AddrInfoEPPS3_", "name resolution: offline EAI_FAIL; network mode literals / DNS in online mode", int, h_sk_GetAddrInfo, const char *h, const char *s, const void *hint, void **res) {
    if (dm_net_enabled()) return dm_net_getaddrinfo(h, s, hint, res, DM_NET_AI_MODERN);
    if (res) *res = NULL; return 4;   // EAI_FAIL
}
HLE_FORCE("_ZN2nn6socket12FreeAddrInfoEPNS0_8AddrInfoE", "pairs with GetAddrInfo", void, h_sk_FreeAddrInfo, void *ai) { if (dm_net_enabled()) dm_net_freeaddrinfo(ai); }
HLE_FORCE("_ZN2nn6socket16GetHostEntByNameEPKcPKNS0_14ResolverOptionEm", "name resolution: IPv4 literals locally, DNS in online mode", void *, h_sk_GetHostEnt, const char *n, const void *o, unsigned long c) { (void)o; (void)c; return dm_net_gethostbyname(n, 0); }
// The SDK's cancellable host lookup (Splatoon 2 5.5.2, SDK 3.4.1): active only under DM_NETWORK=online; offline and LAN keep ENETDOWN without creating a resolver queue
HLE_FORCE("_ZN2nn6socket13GetHostByNameEPKc", "name resolution: IPv4 literals locally, DNS in online mode", void *, h_sk_GetHostByName, const char *n) { return dm_net_gethostbyname(n, 0); }
HLE_FORCE("_ZN2nn6socket13GetHostByNameEPKci", "cancellable name resolution: offline NULL; online system DNS", void *, h_sk_GetHostCancel, const char *n, uint32_t id) { return dm_net_online_enabled() ? dm_net_gethostbyname(n, id) : (dm_sk_set_errno(sk_net_down()), (void *)0); }
HLE_FORCE("_ZN2nn6socket19RequestCancelHandleEv", "offline/LAN: 0 with ENETDOWN; online: a nonzero resolver cancel ID", uint32_t, h_sk_RequestCancel, void) {
    if (!dm_net_online_enabled()) { dm_sk_set_errno(sk_net_down()); return 0; }
    return dm_net_request_cancel_handle();
}
HLE_FORCE("_ZN2nn6socket6CancelEi", "offline/LAN: -1 with ENETDOWN; online: cancels lookups using the ID", int, h_sk_Cancel, uint32_t id) {
    return dm_net_online_enabled() ? dm_net_cancel(id) : sk_fail();
}
HLE_FORCE("_ZN2nn6socket12GetLastErrorEv", "the game's errno in network mode; the host's copy offline", int, h_sk_GetLastError, void) { return dm_sk_errno(); }
// C interface
SKF("nnsocketSocket", h_nsk_Socket, int a, int b, int c) { return dm_sk_socket(a, b, c); }
SKF("nnsocketBind", h_nsk_Bind, int s, const void *a, unsigned n) { return dm_sk_bind(s, a, n); }
SKF("nnsocketConnect", h_nsk_Connect, int s, const void *a, unsigned n) { return dm_sk_connect(s, a, n); }
SKF("nnsocketClose", h_nsk_Close, int s) { return dm_sk_close(s); }
SKF("nnsocketGetPeerName", h_nsk_GetPeerName, int s, void *a, unsigned *n) { return dm_sk_name(s, a, n, 1); }
SKF("nnsocketGetSockName", h_nsk_GetSockName, int s, void *a, unsigned *n) { return dm_sk_name(s, a, n, 0); }
SKF("nnsocketGetSockOpt", h_nsk_GetSockOpt, int s, int l, int o, void *v, unsigned *n) { return dm_sk_getopt(s, l, o, v, n); }
SKF("nnsocketSetSockOpt", h_nsk_SetSockOpt, int s, int l, int o, const void *v, unsigned n) { return dm_sk_setopt(s, l, o, v, n); }
SKF("nnsocketFcntl", h_nsk_Fcntl, int s, int c, int v) { return dm_sk_fcntl(s, c, v); }
SKF("nnsocketPoll", h_nsk_Poll, void *f, unsigned long n, int t) { return dm_sk_poll(f, n, t); }
SKF("nnsocketResolverGetOption", h_nsk_ResGet, void *o, int k) { (void)o; (void)k; return sk_fail(); }
SKF("nnsocketResolverSetOption", h_nsk_ResSet, const void *o) { (void)o; return sk_fail(); }
HLE_FORCE("nnsocketRecv", "local UDP (offline BSD service)", long, h_nsk_Recv, int s, void *b, unsigned long n, int f) { return dm_sk_recvfrom(s, b, n, f, NULL, NULL); }
HLE_FORCE("nnsocketSend", "local UDP (offline BSD service)", long, h_nsk_Send, int s, const void *b, unsigned long n, int f) { return dm_sk_sendto(s, b, n, f, NULL, 0); }
HLE_FORCE("nnsocketSendTo", "local UDP (offline BSD service)", long, h_nsk_SendTo, int s, const void *b, unsigned long n, int f, const void *a, unsigned al) { return dm_sk_sendto(s, b, n, f, a, al); }
HLE_FORCE("nnsocketRecvFrom", "local UDP (offline BSD service)", long, h_nsk_RecvFrom, int s, void *b, unsigned long n, int f, void *a, unsigned *al) { return dm_sk_recvfrom(s, b, n, f, a, al); }
// RecvMsg / SendMsg, network mode only (offline they stay cut). gRPC's TCP endpoint does all its reads and writes with them (nn::npln: Super Mario Bros. Wonder). Horizon's
// msghdr is FreeBSD's, 0x30 bytes: name +0x00, namelen +0x08, iov +0x10, iovlen (int) +0x18, control +0x20, controllen +0x28, flags +0x2c; SDK 16's detail::RecvMsg (Wonder 1.2.1
// sdk+0x14cf70) copies those 0x30 bytes into an mmsghdr and calls RecvMMsg with one message. The data goes through one host buffer, gathered before a send and scattered after a
// receive. No ancillary data is carried: a receive reports none (controllen 0), and a send that has some fails with EOPNOTSUPP rather than drop it. The buffer holds at most
// SK_MSG_MAX bytes: on a stream a longer message moves in part, as a real socket may move less than asked, and a datagram that long fails with EMSGSIZE. A datagram longer than
// the iovecs is cut to them and reported with MSG_TRUNC (FreeBSD's 0x10): the receive asks for one byte more to see it
typedef struct { void *base; uint64_t len; } sk_iovec;
typedef struct { void *name; uint32_t namelen, pad0; sk_iovec *iov; int32_t iovlen, pad1; void *control; uint32_t controllen; int32_t flags; } sk_msghdr;
_Static_assert(sizeof(sk_msghdr) == 0x30 && offsetof(sk_msghdr, iov) == 0x10 && offsetof(sk_msghdr, controllen) == 0x28 && offsetof(sk_msghdr, flags) == 0x2c, "Horizon msghdr");
enum { SK_MSG_IOV_MAX = 1024, SK_MSG_MAX = 16 << 20, SK_MSG_TRUNC = 0x10 };
static int sk_datagram(int fd) { int type = 0; unsigned n = sizeof type; return !dm_sk_getopt(fd, 0xffff, 0x1008, &type, &n) && type == SK_UDP; }   // SO_TYPE
static long sk_msg_size(const sk_msghdr *m, int datagram) {
    if (!m) return sk_error(14);
    if (m->iovlen < 0 || m->iovlen > SK_MSG_IOV_MAX || (m->iovlen && !m->iov)) return sk_error(SK_EINVAL);
    uint64_t total = 0;   // stops at SK_MSG_MAX + 1, whatever the lengths add up to
    for (int i = 0; i < m->iovlen; i++) {
        if (m->iov[i].len && !m->iov[i].base) return sk_error(14);
        if (total <= SK_MSG_MAX) total = m->iov[i].len > SK_MSG_MAX - total ? SK_MSG_MAX + 1ull : total + m->iov[i].len;
    }
    if (total > SK_MSG_MAX) { if (datagram) return sk_error(90); total = SK_MSG_MAX; }   // EMSGSIZE, Linux's number as network mode uses
    return (long)total;
}
static long sk_recvmsg(int s, sk_msghdr *m, int f) {
    int datagram = sk_datagram(s); long total = sk_msg_size(m, datagram); if (total < 0) return -1;
    uint8_t *buffer = malloc((size_t)total + 1); if (!buffer) return sk_error(12);
    unsigned namelen = m->name ? m->namelen : 0;
    long got = dm_sk_recvfrom(s, buffer, (unsigned long)total + (unsigned long)datagram, f, m->name, m->name ? &namelen : NULL);
    if (got >= 0) {
        int cut = got > total; if (cut) got = total;
        long left = got;
        for (int i = 0; i < m->iovlen && left > 0; i++) {
            uint64_t n = m->iov[i].len < (uint64_t)left ? m->iov[i].len : (uint64_t)left;
            if (n) memcpy(m->iov[i].base, buffer + (got - left), n);
            left -= (long)n;
        }
        if (m->name) m->namelen = namelen;
        m->controllen = 0; m->flags = cut ? SK_MSG_TRUNC : 0;
    }
    free(buffer); return got;
}
static long sk_sendmsg(int s, const sk_msghdr *m, int f) {
    long total = sk_msg_size(m, sk_datagram(s)); if (total < 0) return -1;
    if (m->control && m->controllen) return sk_error(95);   // EOPNOTSUPP
    uint8_t *buffer = malloc(total ? (size_t)total : 1); if (!buffer) return sk_error(12);
    long at = 0;
    for (int i = 0; i < m->iovlen && at < total; i++) {
        long n = m->iov[i].len < (uint64_t)(total - at) ? (long)m->iov[i].len : total - at;
        if (n) memcpy(buffer + at, m->iov[i].base, (size_t)n);
        at += n;
    }
    long sent = dm_sk_sendto(s, buffer, (unsigned long)total, f, m->name, m->name ? m->namelen : 0);
    free(buffer); return sent;
}
HLE_FORCE("nnsocketRecvMsg", "network mode: scatter receive through one host buffer, no ancillary data; offline (cut)", long, h_nsk_RecvMsg, int s, sk_msghdr *m, int f) { return dm_net_enabled() ? sk_recvmsg(s, m, f) : -1; }
HLE_FORCE("nnsocketSendMsg", "network mode: gather send through one host buffer, ancillary data refused; offline (cut)", long, h_nsk_SendMsg, int s, const sk_msghdr *m, int f) { return dm_net_enabled() ? sk_sendmsg(s, m, f) : -1; }
HLE_FORCE("nnsocketRead", "local UDP/EventFd (offline BSD service)", long, h_nsk_Read, int s, void *b, unsigned long n) { return dm_sk_read(s, b, n); }
HLE_FORCE("nnsocketWrite", "local UDP/EventFd (offline BSD service)", long, h_nsk_Write, int s, const void *b, unsigned long n) { return dm_sk_write(s, b, n); }
HLE_FORCE("nnsocketGetHostByNameWithOptions", "name resolution: IPv4 literals locally, DNS in online mode", void *, h_nsk_GetHost, const char *n, const void *o, unsigned long c) { (void)o; (void)c; return dm_net_gethostbyname(n, 0); }
HLE_FORCE("nnsocketGetHostByNameCancel", "cancellable name resolution: offline NULL; online system DNS", void *, h_nsk_GetHostCancel, const char *n, uint32_t id) { return dm_net_online_enabled() ? dm_net_gethostbyname(n, id) : (dm_sk_set_errno(sk_net_down()), (void *)0); }
HLE_FORCE("nnsocketRequestCancelHandle", "offline/LAN: 0 with ENETDOWN; online: a nonzero resolver cancel ID", uint32_t, h_nsk_RequestCancel, void) {
    if (!dm_net_online_enabled()) { dm_sk_set_errno(sk_net_down()); return 0; }
    return dm_net_request_cancel_handle();
}
HLE_FORCE("nnsocketCancel", "offline/LAN: -1 with ENETDOWN; online: cancels lookups using the ID", int, h_nsk_Cancel, uint32_t id) {
    return dm_net_online_enabled() ? dm_net_cancel(id) : sk_fail();
}
HLE_FORCE("nnsocketGetLastErrno", "the game's errno in network mode, as GetLastErrno reads it; the host's copy offline", int, h_nsk_GetErrno, void) { return dm_sk_errno(); }
HLE_FORCE("nnsocketSetLastErrno", "the host's copy, and the game's errno in network mode", void, h_nsk_SetErrno, int e) { dm_sk_set_errno(e); }

// ---------- ssl: Initialize / Finalize reference counting and features not implemented by TLS. Contexts and connections are hle_ssl.c's (online mode TLS; offline/LAN as before) ----------
#define SSF(m, cname, ...) HLE_FORCE(m, "ssl service (cut): fails", Result, cname, __VA_ARGS__)
HLE_FORCE("_ZN2nn3ssl10InitializeEv", "ssl initialization reference", Result, h_ssl_InitCpp, void) { return ssl_init(); }
HLE_FORCE("_ZN2nn3ssl10InitializeEj", "ssl initialization reference", Result, h_ssl_InitLimitCpp, unsigned limit) { (void)limit; return ssl_init(); }
HLE_FORCE("_ZN2nn3ssl8FinalizeEv", "releases an ssl initialization reference", Result, h_ssl_FinCpp, void) { return ssl_finalize(); }
SSF("_ZN2nn3ssl7Context19RegisterInternalPkiEPmNS1_11InternalPkiE", h_ssl_CtxRegPki, void *self, uint64_t *id, int p) { (void)self; (void)id; (void)p; return RES_FAIL; }
SSF("_ZN2nn3ssl14BuiltInManager28GetBuiltInCertificateBufSizeEPjPNS0_15CaCertificateIdEj", h_ssl_BiBufSize, uint32_t *o, void *ids, unsigned n) { (void)ids; (void)n; if (o) *o = 0; return RES_FAIL; }
SSF("_ZN2nn3ssl14BuiltInManager22GetBuiltInCertificatesEPPNS1_22BuiltInCertificateInfoEPhjPNS0_15CaCertificateIdEj", h_ssl_BiCerts, void **o, uint8_t *b, unsigned bs, void *ids, unsigned n) { (void)o; (void)b; (void)bs; (void)ids; (void)n; return RES_FAIL; }
