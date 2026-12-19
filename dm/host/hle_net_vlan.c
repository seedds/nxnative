#define DM_VLAN_IMPL
#include "net_vlan.h"
#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>

enum { VLAN_MAGIC0 = 'N', VLAN_MAGIC1 = 'V', VLAN_MAX_DATAGRAM = 65535 };

static pthread_once_t g_vlan_once = PTHREAD_ONCE_INIT;
static _Atomic uint64_t g_vlan_net;      // mask << 32 | address, the game's own on the room's network; 0 with no network
static _Atomic uint16_t g_vlan_relay;    // the room bridge's port on 127.0.0.1; 0 with no network

enum { VLAN_ARRIVALS = 64 };
static pthread_mutex_t g_vlan_lock = PTHREAD_MUTEX_INITIALIZER;
static int g_vlan_inbox = -1;
static struct { uint16_t from, port; uint32_t address; } g_vlan_arrivals[VLAN_ARRIVALS];
static unsigned g_vlan_next;

static void vlan_hello(void);
static int vlan_drain(void);

__attribute__((weak)) void dm_ldn_leave(const char *why) { (void)why; }
// The session's end (hle_dormant.c; t_vlan links this file alone, without dm.h, which session_end.h stands in for)
#include "session_end.h"
__attribute__((weak)) int dm_dormant(void) { return 0; }
__attribute__((weak)) void dm_end_on(int stage, const char *what, void (*fn)(void)) { (void)stage; (void)what; (void)fn; }
// DM_END_RELEASE: the threads of the image are suspended, one of them maybe inside the inbox's lock, so no lock is taken: the inbox goes back
static void vlan_end(void) { int fd = g_vlan_inbox; g_vlan_inbox = -1; if (fd >= 0) close(fd); }

static void *vlan_leave_room(void *unused) {
    (void)unused;
    dm_ldn_leave("the game's network changed");
    return NULL;
}

// Local wireless leaves on a thread of its own: the access point's thread may be the one reading the inbox (dm_vlan_accepted), and the leave joins it
static void vlan_leave_room_later(void) {
    pthread_t leaver;
    if (pthread_create(&leaver, NULL, vlan_leave_room, NULL) == 0) pthread_detach(leaver);
}

static void *vlan_inbox_reader(void *unused) {
    (void)unused;
    for (;;) {
        struct pollfd p = {.fd = g_vlan_inbox, .events = POLLIN};
        if (poll(&p, 1, -1) < 0 && errno != EINTR) return NULL;
        if (dm_dormant()) return NULL;   // the session has ended: nothing arriving is read, no room is left
        pthread_mutex_lock(&g_vlan_lock);
        int left = vlan_drain();
        pthread_mutex_unlock(&g_vlan_lock);
        if (left) vlan_leave_room_later();
    }
}

// The game's network: its address on the room's network with the prefix's mask and the bridge's port, or none (address 0). Says whether a room was left
static int vlan_set(uint32_t address, long prefix, uint16_t relay) {
    uint64_t net = address && relay && prefix >= 8 && prefix <= 30 ? (uint64_t)htonl(0xffffffffu << (32 - prefix)) << 32 | address : 0;
    uint64_t was = atomic_exchange(&g_vlan_net, net);
    uint16_t was_relay = atomic_exchange(&g_vlan_relay, net ? relay : 0);
    return was && (was != net || was_relay != relay);
}

static void vlan_read(void) {
    uint32_t address = 0;
    long prefix = 24;
    const char *ip = getenv("DM_VLAN_IP");
    if (ip) {
        char text[32] = {0};
        strncpy(text, ip, sizeof text - 1);
        char *slash = strchr(text, '/');
        if (slash) { prefix = strtol(slash + 1, NULL, 10); *slash = 0; }
        struct in_addr a;
        if (inet_pton(AF_INET, text, &a) == 1) address = a.s_addr;
    }
    const char *relay = getenv("DM_VLAN_RELAY");
    const char *port = relay ? strrchr(relay, ':') : NULL;
    long p = port ? strtol(port + 1, NULL, 10) : relay ? strtol(relay, NULL, 10) : 0;
    (void)vlan_set(address, prefix, p > 0 && p < 65536 ? htons((uint16_t)p) : 0);
    if (atomic_load(&g_vlan_net)) {
        pthread_mutex_lock(&g_vlan_lock);
        vlan_hello();
        pthread_mutex_unlock(&g_vlan_lock);
    }
}

int dm_vlan_config(uint32_t *address, uint32_t *mask) {
    pthread_once(&g_vlan_once, vlan_read);
    uint64_t net = atomic_load(&g_vlan_net);
    if (!net) return -1;
    if (address) *address = (uint32_t)net;
    if (mask) *mask = (uint32_t)(net >> 32);
    return 0;
}

int dm_vlan_broadcast(uint32_t address) {
    uint32_t self, mask;
    if (address == INADDR_BROADCAST) return 1;
    return !dm_vlan_config(&self, &mask) && address == (self | ~mask);
}

int dm_vlan_member(uint32_t address) {
    uint32_t self, mask;
    if (address == INADDR_BROADCAST) return 1;
    return !dm_vlan_config(&self, &mask) && (address & mask) == (self & mask);
}

uint16_t dm_vlan_relay_port(void) {
    pthread_once(&g_vlan_once, vlan_read);
    return atomic_load(&g_vlan_relay);
}

struct sockaddr_in dm_vlan_loopback(uint16_t port_n) {
    return (struct sockaddr_in){.sin_len = sizeof(struct sockaddr_in), .sin_family = AF_INET, .sin_port = port_n,
                                .sin_addr.s_addr = htonl(INADDR_LOOPBACK)};
}

static struct sockaddr_in vlan_relay(void) { return dm_vlan_loopback(dm_vlan_relay_port()); }

static int vlan_player(uint32_t address) {
    uint32_t self;
    return !dm_vlan_config(&self, NULL) && address != self && dm_vlan_member(address) && !dm_vlan_broadcast(address);
}

void dm_vlan_header_write(uint8_t out[DM_VLAN_HEADER], int kind, uint32_t address, uint16_t port, uint16_t local_port) {
    out[0] = VLAN_MAGIC0;
    out[1] = VLAN_MAGIC1;
    out[2] = (uint8_t)kind;
    out[3] = 0;
    memcpy(out + 4, &address, 4);
    memcpy(out + 8, &port, 2);
    memcpy(out + 10, &local_port, 2);
}

int dm_vlan_header_read(const uint8_t in[DM_VLAN_HEADER], int *kind, uint32_t *address, uint16_t *port, uint16_t *local_port) {
    if (in[0] != VLAN_MAGIC0 || in[1] != VLAN_MAGIC1) return -1;
    if (kind) *kind = in[2];
    if (address) memcpy(address, in + 4, 4);
    if (port) memcpy(port, in + 8, 2);
    if (local_port) memcpy(local_port, in + 10, 2);
    return 0;
}

static uint16_t vlan_local_port(int fd) {
    struct sockaddr_in a = {0};
    socklen_t n = sizeof a;
    return getsockname(fd, (struct sockaddr *)&a, &n) ? 0 : a.sin_port;
}

int dm_vlan_bind(int fd, uint16_t port) {
    struct sockaddr_in a = dm_vlan_loopback(port);
    return bind(fd, (const struct sockaddr *)&a, sizeof a);
}

static void vlan_hello(void) {
    if (!atomic_load(&g_vlan_relay)) return;
    if (g_vlan_inbox < 0) {
        int fd = socket(AF_INET, SOCK_DGRAM, 0);
        if (fd < 0) return;
        struct sockaddr_in a = dm_vlan_loopback(0);
        if (bind(fd, (const struct sockaddr *)&a, sizeof a) < 0 || fcntl(fd, F_SETFD, FD_CLOEXEC) < 0) { close(fd); return; }
        g_vlan_inbox = fd;
        dm_end_on(DM_END_RELEASE, "the room's inbox", vlan_end);
        pthread_t reader;
        if (pthread_create(&reader, NULL, vlan_inbox_reader, NULL) == 0) pthread_detach(reader);
    }
    uint8_t header[DM_VLAN_HEADER];
    dm_vlan_header_write(header, DM_VLAN_HELLO, 0, 0, vlan_local_port(g_vlan_inbox));
    struct sockaddr_in relay = dm_vlan_loopback(g_vlan_relay);   // not vlan_relay(): this runs inside vlan_read's pthread_once
    (void)sendto(g_vlan_inbox, header, sizeof header, MSG_DONTWAIT, (const struct sockaddr *)&relay, sizeof relay);
}

static void vlan_log(const uint8_t *text, size_t len) {
    char line[DM_VLAN_LOG_MAX + 1];
    size_t n = len < DM_VLAN_LOG_MAX ? len : DM_VLAN_LOG_MAX;
    for (size_t i = 0; i < n; i++) line[i] = text[i] < 0x20 || text[i] == 0x7f ? '?' : (char)text[i];
    line[n] = 0;
    fprintf(stderr, "[dm] room: %s\n", line);
}

// A game's network changes while it runs (DM_VLAN_NETWORK): none when its room is left, or another room's. A new room's bridge introduces itself from the port it names
static int vlan_network(uint16_t from, uint32_t address, uint16_t relay, uint16_t prefix_n) {
    if (from != atomic_load(&g_vlan_relay) && !(address && from == relay)) return 0;
    long prefix = ntohs(prefix_n) ? ntohs(prefix_n) : 24;
    int left = vlan_set(address, prefix, relay);
    memset(g_vlan_arrivals, 0, sizeof g_vlan_arrivals);
    if (atomic_load(&g_vlan_net)) {
        char text[INET_ADDRSTRLEN] = "?";
        inet_ntop(AF_INET, &address, text, sizeof text);
        fprintf(stderr, "[dm] room: the game is on the room's network as %s/%ld\n", text, prefix);
        vlan_hello();
    } else {
        fprintf(stderr, "[dm] room: the game plays on with no network\n");
    }
    return left;
}

static int vlan_drain(void) {
    if (g_vlan_inbox < 0) return 0;
    int left = 0;
    for (;;) {
        uint8_t message[DM_VLAN_HEADER + DM_VLAN_LOG_MAX];
        uint8_t *header = message;
        struct sockaddr_in from = {0};
        socklen_t n = sizeof from;
        ssize_t got = recvfrom(g_vlan_inbox, message, sizeof message, MSG_DONTWAIT, (struct sockaddr *)&from, &n);
        if (got < 0 && errno == EINTR) continue;
        if (got < 0) return left;
        int kind;
        uint32_t address;
        uint16_t port, local_port;
        if (got < DM_VLAN_HEADER || from.sin_addr.s_addr != htonl(INADDR_LOOPBACK) || dm_vlan_header_read(header, &kind, &address, &port, &local_port)) continue;
        if (kind == DM_VLAN_NETWORK) {
            left |= vlan_network(from.sin_port, address, port, local_port);
            continue;
        }
        if (from.sin_port != atomic_load(&g_vlan_relay)) continue;
        if (kind == DM_VLAN_LOG) {
            vlan_log(message + DM_VLAN_HEADER, (size_t)got - DM_VLAN_HEADER);
            continue;
        }
        if (got != DM_VLAN_HEADER || kind != DM_VLAN_CONNECT || !local_port || !vlan_player(address)) continue;
        unsigned slot = g_vlan_next++ % VLAN_ARRIVALS;
        g_vlan_arrivals[slot].from = local_port;
        g_vlan_arrivals[slot].address = address;
        g_vlan_arrivals[slot].port = port;
    }
}

static int vlan_bound(int fd) {
    if (vlan_local_port(fd)) return 0;
    return dm_vlan_bind(fd, 0);
}

ssize_t dm_vlan_sendto(int fd, const void *buf, size_t len, int flags, uint32_t address, uint16_t port) {
    if (!dm_vlan_relay_port()) { errno = ENETUNREACH; return -1; }
    if (len > VLAN_MAX_DATAGRAM - DM_VLAN_HEADER) { errno = EMSGSIZE; return -1; }
    if (vlan_bound(fd) < 0) return -1;
    uint8_t header[DM_VLAN_HEADER];
    dm_vlan_header_write(header, DM_VLAN_DATA, address, port, vlan_local_port(fd));
    struct iovec io[2] = {{header, sizeof header}, {(void *)buf, len}};
    struct sockaddr_in relay = vlan_relay();
    struct msghdr msg = {.msg_name = &relay, .msg_namelen = sizeof relay, .msg_iov = io, .msg_iovlen = 2};
    ssize_t sent = sendmsg(fd, &msg, flags);
    return sent < 0 ? -1 : sent < DM_VLAN_HEADER ? 0 : sent - DM_VLAN_HEADER;
}

ssize_t dm_vlan_recvfrom(int fd, void *buf, size_t len, int flags, uint32_t *address, uint16_t *port) {
    uint16_t relay = dm_vlan_relay_port();
    for (;;) {
        uint8_t header[DM_VLAN_HEADER];
        struct sockaddr_in from = {0};
        struct iovec io[2] = {{header, sizeof header}, {buf, len}};
        struct msghdr msg = {.msg_name = &from, .msg_namelen = sizeof from, .msg_iov = io, .msg_iovlen = buf || len ? 2 : 1};
        ssize_t got = recvmsg(fd, &msg, flags);
        if (got < 0) return -1;
        int kind;
        uint32_t a;
        uint16_t p;
        int ours = msg.msg_namelen == sizeof from && from.sin_addr.s_addr == htonl(INADDR_LOOPBACK) && from.sin_port == relay &&
                   got >= DM_VLAN_HEADER && !dm_vlan_header_read(header, &kind, &a, &p, NULL) && kind == DM_VLAN_DATA && vlan_player(a);
        if (ours) {
            if (address) *address = a;
            if (port) *port = p;
            return got - DM_VLAN_HEADER;
        }
        if (flags & MSG_PEEK) {
            char drop;
            if (recv(fd, &drop, 1, MSG_DONTWAIT) < 0) return -1;
        }
    }
}

int dm_vlan_connect(int fd, uint32_t address, uint16_t port) {
    if (!dm_vlan_relay_port()) { errno = ENETUNREACH; return -1; }
    if (vlan_bound(fd) < 0) return -1;
    int control = socket(AF_INET, SOCK_DGRAM, 0);
    if (control < 0) return -1;
    uint8_t header[DM_VLAN_HEADER];
    dm_vlan_header_write(header, DM_VLAN_CONNECT, address, port, vlan_local_port(fd));
    struct sockaddr_in relay = vlan_relay();
    ssize_t sent = sendto(control, header, sizeof header, 0, (const struct sockaddr *)&relay, sizeof relay);
    int err = errno;
    close(control);
    if (sent != (ssize_t)sizeof header) { errno = sent < 0 ? err : EIO; return -1; }
    return connect(fd, (const struct sockaddr *)&relay, sizeof relay);
}

int dm_vlan_accepted(int fd, uint32_t *address, uint16_t *port) {
    struct sockaddr_in peer = {0};
    socklen_t n = sizeof peer;
    if (getpeername(fd, (struct sockaddr *)&peer, &n) < 0) return -1;
    int found = 0;
    pthread_mutex_lock(&g_vlan_lock);
    int left = vlan_drain();
    for (unsigned i = 0; i < VLAN_ARRIVALS && !found; i++) {
        if (peer.sin_addr.s_addr != htonl(INADDR_LOOPBACK) || g_vlan_arrivals[i].from != peer.sin_port) continue;
        if (address) *address = g_vlan_arrivals[i].address;
        if (port) *port = g_vlan_arrivals[i].port;
        g_vlan_arrivals[i].from = 0;
        found = 1;
    }
    if (!found) vlan_hello();
    pthread_mutex_unlock(&g_vlan_lock);
    if (left) vlan_leave_room_later();
    if (!found) { errno = ECONNABORTED; return -1; }
    return 0;
}
