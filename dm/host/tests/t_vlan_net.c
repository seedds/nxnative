#define DM_LOG_IMPL
#include "../hle_net.c"
#include "../net_vlan.h"
__thread _Atomic int dm_host_work;
#include <arpa/inet.h>
#include <poll.h>
#include <stdarg.h>
#include <unistd.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>

void dm_guest_sleep_ns(int64_t ns) { struct timespec ts = {ns / 1000000000, ns % 1000000000}; nanosleep(&ts, NULL); }
void dm_guest_cond_wait_ns(pthread_cond_t *c, pthread_mutex_t *m, int64_t ns) { struct timespec ts = {ns / 1000000000, ns % 1000000000}; pthread_cond_timedwait_relative_np(c, m, &ts); }
uint64_t guest_ns(void) { struct timespec ts; clock_gettime(CLOCK_MONOTONIC, &ts); return (uint64_t)ts.tv_sec * 1000000000u + (uint64_t)ts.tv_nsec; }
int dm_detclock_enabled(void) { return 0; }
void dm_thread_native_wait(int entering) { (void)entering; }
void dm_guest_write_prepare(void *addr, size_t len) { (void)addr; (void)len; }
static __thread int g_game_errno;
static int *game_errno_location(void) { return &g_game_errno; }
void *guest_sym(const char *name) { return !strcmp(name, "__errno_location") ? (void *)game_errno_location : NULL; }


static int checks, failed;
static char g_log[4096];
void dm_log(const char *fmt, ...) {
    size_t n = strlen(g_log);
    va_list ap; va_start(ap, fmt); vsnprintf(g_log + n, sizeof g_log - n, fmt, ap); va_end(ap);
    strlcat(g_log, "\n", sizeof g_log);
}
static int log_count(const char *what) { int k = 0; for (const char *p = g_log; (p = strstr(p, what)); p++) k++; return k; }
#define CHECK(c, what) do { checks++; if (!(c)) { failed++; fprintf(stderr, "FAIL %s:%d %s\n", __FILE__, __LINE__, what); } } while (0)

static void address(uint8_t out[16], const char *ip, uint16_t port_n) {
    memset(out, 0, 16); out[0] = 16; out[1] = 2; memcpy(out + 2, &port_n, 2);
    struct in_addr a; inet_pton(AF_INET, ip, &a); memcpy(out + 4, &a.s_addr, 4);
}
static uint32_t ip(const char *s) { struct in_addr a; inet_pton(AF_INET, s, &a); return a.s_addr; }
static uint32_t addr_of(const uint8_t a[16]) { uint32_t v; memcpy(&v, a + 4, 4); return v; }
static uint16_t port_n(const uint8_t a[16]) { uint16_t v; memcpy(&v, a + 2, 2); return v; }
static uint16_t host_port(int fd) { struct sockaddr_in a = {0}; socklen_t n = sizeof a; getsockname(fd, (struct sockaddr *)&a, &n); return a.sin_port; }
static int readable(int fd, int ms) { struct pollfd p = {.fd = fd, .events = POLLIN}; return poll(&p, 1, ms) == 1; }
static uint64_t ms_now(void) { return guest_ns() / 1000000; }

static int g_relay, g_relay_tcp;
static uint16_t g_inbox;

static void deliver(uint16_t to_n, const char *from, uint16_t from_port_n, const void *payload, size_t len) {
    uint8_t out[128];
    dm_vlan_header_write(out, DM_VLAN_DATA, ip(from), from_port_n, 0);
    memcpy(out + DM_VLAN_HEADER, payload, len);
    struct sockaddr_in to = dm_vlan_loopback(to_n);
    sendto(g_relay, out, DM_VLAN_HEADER + len, 0, (struct sockaddr *)&to, sizeof to);
}
static ssize_t heard(uint8_t *buf, size_t cap, struct sockaddr_in *from) {
    for (;;) {
        socklen_t n = sizeof *from; int kind;
        if (!readable(g_relay, 2000)) return -1;
        ssize_t got = recvfrom(g_relay, buf, cap, 0, (struct sockaddr *)from, &n);
        if (got == DM_VLAN_HEADER && !dm_vlan_header_read(buf, &kind, NULL, NULL, NULL) && kind == DM_VLAN_HELLO) continue;
        return got;
    }
}
static int connect_in(uint16_t listener_n, const char *who, uint16_t who_port_n) {
    int fd = socket(AF_INET, SOCK_STREAM, 0);
    struct sockaddr_in self = dm_vlan_loopback(0);
    bind(fd, (struct sockaddr *)&self, sizeof self);
    if (who) {
        uint8_t notice[DM_VLAN_HEADER];
        dm_vlan_header_write(notice, DM_VLAN_CONNECT, ip(who), who_port_n, host_port(fd));
        struct sockaddr_in inbox = dm_vlan_loopback(g_inbox);
        sendto(g_relay, notice, sizeof notice, 0, (struct sockaddr *)&inbox, sizeof inbox);
    }
    struct sockaddr_in to = dm_vlan_loopback(listener_n);
    connect(fd, (struct sockaddr *)&to, sizeof to);
    return fd;
}

int main(void) {
    g_relay = socket(AF_INET, SOCK_DGRAM, 0);
    struct sockaddr_in any = dm_vlan_loopback(0);
    bind(g_relay, (struct sockaddr *)&any, sizeof any);
    g_relay_tcp = socket(AF_INET, SOCK_STREAM, 0);
    struct sockaddr_in same = dm_vlan_loopback(host_port(g_relay));
    CHECK(bind(g_relay_tcp, (struct sockaddr *)&same, sizeof same) == 0 && listen(g_relay_tcp, 4) == 0, "the relay's TCP port");
    char env[16]; snprintf(env, sizeof env, "%u", ntohs(host_port(g_relay)));
    setenv("DM_VLAN_RELAY", env, 1);
    setenv("DM_VLAN_IP", "10.13.0.2/16", 1);
    setenv("DM_NETWORK", "vlan", 1);
    CHECK(dm_net_vlan() && dm_net_local_play() && !dm_net_lan_isolated(), "DM_NETWORK=vlan with an address and a relay");

    uint8_t buf[128]; struct sockaddr_in from; int kind = -1; uint32_t a = 0; uint16_t p = 0, lp = 0;
    CHECK(readable(g_relay, 2000) && recv(g_relay, buf, sizeof buf, 0) == DM_VLAN_HEADER && !dm_vlan_header_read(buf, &kind, NULL, NULL, &lp) &&
          kind == DM_VLAN_HELLO && lp, "the inbox says hello");
    g_inbox = lp;

    uint8_t na[16], to[16], src[16]; unsigned n; char data[64];
    int u = h_sk_Socket(2, 2, 0);
    address(na, "0.0.0.0", 0);
    n = sizeof na;
    CHECK(u >= 0 && h_sk_Bind(u, na, 16) == 0 && h_sk_GetSockName(u, na, &n) == 0 && addr_of(na) == ip("10.13.0.2") && port_n(na), "GetSockName is the virtual LAN's address");
    uint16_t up = port_n(na);
    address(to, "10.13.0.9", htons(5000));
    CHECK(h_nsk_SendTo(u, "ping", 4, 0, to, 16) == 4, "SendTo another player");
    ssize_t got = heard(buf, sizeof buf, &from);
    CHECK(got == DM_VLAN_HEADER + 4 && !dm_vlan_header_read(buf, &kind, &a, &p, &lp) && kind == DM_VLAN_DATA && a == ip("10.13.0.9") && p == htons(5000) &&
          lp == up && !memcmp(buf + DM_VLAN_HEADER, "ping", 4), "the relay gets it with its destination");
    address(to, "192.168.1.2", htons(5000));
    CHECK(h_nsk_SendTo(u, "x", 1, 0, to, 16) == -1 && h_sk_GetLastError() == 101, "outside the virtual LAN is ENETUNREACH 101");

    deliver(up, "10.13.0.2", htons(1), "self", 4);
    deliver(up, "127.0.0.1", htons(1), "loop", 4);
    deliver(up, "10.13.255.255", htons(1), "bcst", 4);
    deliver(up, "192.168.1.2", htons(1), "away", 4);
    struct sockaddr_in game = dm_vlan_loopback(up);
    sendto(g_relay, "NV", 2, 0, (struct sockaddr *)&game, sizeof game);
    deliver(up, "10.13.0.9", htons(5000), "pong", 4);
    n = sizeof src; memset(data, 0, sizeof data);
    CHECK(h_sk_RecvFrom(u, data, sizeof data, 0x2, src, &n) == 4 && !memcmp(data, "pong", 4) && addr_of(src) == ip("10.13.0.9"), "MSG_PEEK sees the player's datagram past the others");
    n = sizeof src; memset(data, 0, sizeof data);
    CHECK(h_sk_RecvFrom(u, data, sizeof data, 0, src, &n) == 4 && !memcmp(data, "pong", 4) && addr_of(src) == ip("10.13.0.9") && port_n(src) == htons(5000),
          "RecvFrom gets it with its source on the virtual LAN");
    CHECK(h_sk_Recv(u, data, sizeof data, 0x80) == -1 && h_sk_GetLastError() == 11, "and nothing else is left");

    address(to, "10.13.0.9", htons(5000));
    CHECK(h_sk_Connect(u, to, 16) == 0, "connect UDP to a player");
    deliver(up, "10.13.0.7", htons(5000), "other", 5);
    deliver(up, "10.13.0.9", htons(5000), "peer", 4);
    memset(data, 0, sizeof data);
    CHECK(h_sk_Recv(u, data, sizeof data, 0) == 4 && !memcmp(data, "peer", 4), "the connected socket hears its peer alone");
    address(to, "10.13.255.255", htons(5000));
    CHECK(h_sk_Connect(u, to, 16) == 0, "connect UDP to the broadcast address");
    deliver(up, "10.13.0.7", htons(5000), "any", 3);
    memset(data, 0, sizeof data);
    CHECK(h_sk_Recv(u, data, sizeof data, 0) == 3 && !memcmp(data, "any", 3), "a socket connected to a broadcast address hears everyone");
    h_sk_Close(u);

    // A peer the game still sends to but has not heard from for 3 s is logged once, and again when it is heard; Close logs what each peer exchanged
    g_log[0] = 0;
    int q = h_sk_Socket(2, 2, 0);
    address(na, "0.0.0.0", 0); n = sizeof na;
    CHECK(q >= 0 && h_sk_Bind(q, na, 16) == 0 && h_sk_GetSockName(q, na, &n) == 0, "a second room socket");
    uint16_t qp = port_n(na);
    address(to, "10.13.0.9", htons(5000));
    CHECK(h_nsk_SendTo(q, "a", 1, 0, to, 16) == 1 && heard(buf, sizeof buf, &from) > 0, "it sends to a player");
    deliver(qp, "10.13.0.9", htons(5000), "b", 1);
    n = sizeof src;
    CHECK(h_sk_RecvFrom(q, data, sizeof data, 0, src, &n) == 1, "and hears them");
    usleep(3300 * 1000);   // past NET_QUIET_MS (3 s)
    CHECK(h_nsk_SendTo(q, "c", 1, 0, to, 16) == 1 && heard(buf, sizeof buf, &from) > 0 &&
          h_nsk_SendTo(q, "d", 1, 0, to, 16) == 1 && heard(buf, sizeof buf, &from) > 0, "it keeps sending");
    CHECK(log_count("has heard nothing from 10.13.0.9 for 3.") == 1 && strstr(g_log, "(1 in, 2 out)"), "a quiet player is told once, with the counts");
    deliver(qp, "10.13.0.9", htons(5000), "e", 1);
    n = sizeof src;
    CHECK(h_sk_RecvFrom(q, data, sizeof data, 0, src, &n) == 1 && log_count("hears 10.13.0.9 again after 3.") == 1, "and heard again");
    h_sk_Close(q);
    CHECK(strstr(g_log, "closed: 10.13.0.9 2 in, 3 out, last heard 0.0 s before") != NULL, "Close tells what each player exchanged");

    int c = h_sk_Socket(2, 1, 0);
    address(to, "10.13.0.9", htons(6000));
    CHECK(h_sk_Connect(c, to, 16) == 0, "Connect to another player");
    got = heard(buf, sizeof buf, &from);
    CHECK(got == DM_VLAN_HEADER && !dm_vlan_header_read(buf, &kind, &a, &p, &lp) && kind == DM_VLAN_CONNECT && a == ip("10.13.0.9") && p == htons(6000),
          "the relay hears where it goes");
    struct sockaddr_in peer; socklen_t pl = sizeof peer;
    int carried = accept(g_relay_tcp, (struct sockaddr *)&peer, &pl);
    CHECK(carried >= 0 && peer.sin_port == lp, "then the connection from the port it named");
    n = sizeof src;
    CHECK(h_sk_GetPeerName(c, src, &n) == 0 && addr_of(src) == ip("10.13.0.9") && port_n(src) == htons(6000), "GetPeerName is the player");
    CHECK(h_sk_Send(c, "hi", 2, 0) == 2 && recv(carried, data, 2, MSG_WAITALL) == 2, "bytes go through");
    close(carried); h_sk_Close(c);

    int l = h_sk_Socket(2, 1 | 0x20000000, 0);
    address(na, "0.0.0.0", 0); n = sizeof na;
    CHECK(l >= 0 && h_sk_Bind(l, na, 16) == 0 && h_sk_GetSockName(l, na, &n) == 0 && h_sk_Listen(l, 4) == 0, "a non-blocking listener");
    int silent = connect_in(port_n(na), NULL, 0);
    dm_guest_sleep_ns(20000000);
    uint64_t t0 = ms_now(); n = sizeof src;
    CHECK(h_sk_Accept(l, src, &n) == -1 && h_sk_GetLastError() == 11 && ms_now() - t0 < 100, "an unnamed connection is closed without waiting: EAGAIN");
    CHECK(readable(silent, 1000) && recv(silent, data, 1, 0) <= 0, "and the relay sees it closed");
    close(silent);
    int named = connect_in(port_n(na), "10.13.0.4", htons(7000));
    dm_guest_sleep_ns(20000000);
    n = sizeof src;
    int s = h_sk_Accept(l, src, &n);
    CHECK(s >= 0 && addr_of(src) == ip("10.13.0.4") && port_n(src) == htons(7000), "Accept names the player the relay named");
    n = sizeof src;
    CHECK(h_sk_GetPeerName(s, src, &n) == 0 && addr_of(src) == ip("10.13.0.4"), "and so does GetPeerName");
    send(named, "yo", 2, 0);
    memset(data, 0, sizeof data);
    CHECK(h_sk_Fcntl(s, 4, 0) == 0, "the accepted socket blocks, so the receive waits for the bytes on their way");
    CHECK(h_sk_Recv(s, data, 2, 0x40) == 2 && !memcmp(data, "yo", 2), "the stream is the player's bytes alone");
    close(named); h_sk_Close(s); h_sk_Close(l);

    struct sockaddr_in box = dm_vlan_loopback(g_inbox);
    uint8_t change[DM_VLAN_HEADER];
    dm_vlan_header_write(change, DM_VLAN_NETWORK, 0, 0, 0);
    sendto(g_relay, change, sizeof change, 0, (struct sockaddr *)&box, sizeof box);
    for (int i = 0; i < 200 && dm_net_local_play(); i++) dm_guest_sleep_ns(10000000);
    CHECK(dm_net_vlan() && dm_net_room_gone() && !dm_net_local_play(), "the room is left while the game runs: no local play");
    CHECK(dm_net_ipconfig(NULL, NULL) < 0 && !nifm_available(), "no interface, no network for nifm");
    u = h_sk_Socket(2, 2, 0);
    address(to, "10.13.0.9", htons(5000));
    CHECK(u >= 0 && h_nsk_SendTo(u, "gone", 4, 0, to, 16) == -1, "a send to a player fails");

    int bridge = socket(AF_INET, SOCK_DGRAM, 0);
    bind(bridge, (struct sockaddr *)&any, sizeof any);
    dm_vlan_header_write(change, DM_VLAN_NETWORK, ip("10.13.0.5"), host_port(bridge), htons(16));
    sendto(bridge, change, sizeof change, 0, (struct sockaddr *)&box, sizeof box);
    CHECK(readable(bridge, 2000) && recv(bridge, buf, sizeof buf, 0) == DM_VLAN_HEADER && !dm_vlan_header_read(buf, &kind, NULL, NULL, NULL) && kind == DM_VLAN_HELLO,
          "another room's bridge hears the inbox's hello");
    CHECK(dm_net_local_play() && !dm_net_room_gone(), "local play again, without restarting the game");
    address(na, "0.0.0.0", 0); n = sizeof na;
    CHECK(h_sk_Bind(u, na, 16) == 0 && h_sk_GetSockName(u, na, &n) == 0 && addr_of(na) == ip("10.13.0.5"), "the socket is on the new room's address");
    CHECK(h_nsk_SendTo(u, "back", 4, 0, to, 16) == 4 && readable(bridge, 2000) && recv(bridge, buf, sizeof buf, 0) == DM_VLAN_HEADER + 4 &&
          !dm_vlan_header_read(buf, &kind, &a, NULL, NULL) && kind == DM_VLAN_DATA && a == ip("10.13.0.9"), "and its datagrams go to the new bridge");
    h_sk_Close(u); close(bridge);

    printf("t_vlan_net: %d checks, %d failed\n", checks, failed);
    return failed != 0;
}
