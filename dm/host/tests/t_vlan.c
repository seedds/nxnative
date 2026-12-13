#include "../net_vlan.h"
#include <arpa/inet.h>
#include <errno.h>
#include <stdatomic.h>
#include <poll.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>

static int failures, checks;
#define CHECK(cond, what) do { checks++; if (!(cond)) { failures++; printf("FAIL %s (line %d)\n", what, __LINE__); } } while (0)

static uint32_t ip(const char *s) { struct in_addr a; inet_pton(AF_INET, s, &a); return a.s_addr; }

static int udp_on(uint16_t port_n) {
    int fd = socket(AF_INET, SOCK_DGRAM, 0);
    return fd >= 0 && dm_vlan_bind(fd, port_n) == 0 ? fd : -1;
}

static uint16_t port_of(int fd) {
    struct sockaddr_in a = {0}; socklen_t n = sizeof a;
    getsockname(fd, (struct sockaddr *)&a, &n);
    return a.sin_port;
}

static int readable(int fd) { struct pollfd p = {.fd = fd, .events = POLLIN}; return poll(&p, 1, 2000) == 1; }

static _Atomic int g_left;
void dm_ldn_leave(const char *why) { (void)why; g_left++; }

static void network(int bridge, uint16_t inbox, const char *address, uint16_t relay_n, uint16_t prefix) {
    uint8_t h[DM_VLAN_HEADER];
    dm_vlan_header_write(h, DM_VLAN_NETWORK, address ? ip(address) : 0, relay_n, htons(prefix));
    struct sockaddr_in box = dm_vlan_loopback(inbox);
    sendto(bridge, h, sizeof h, 0, (struct sockaddr *)&box, sizeof box);
}

static int settles(int (*done)(void)) {
    for (int i = 0; i < 200; i++) { if (done()) return 1; usleep(10000); }
    return 0;
}
static int no_network(void) { return dm_vlan_config(NULL, NULL) < 0; }
static int on_network(void) { return dm_vlan_config(NULL, NULL) == 0; }
static int left_once(void) { return g_left == 1; }
static int left_twice(void) { return g_left == 2; }

int main(void) {
    int relay = udp_on(0);
    CHECK(relay >= 0, "the relay's socket");
    char env[16];
    snprintf(env, sizeof env, "%u", ntohs(port_of(relay)));
    setenv("DM_VLAN_RELAY", env, 1);
    setenv("DM_VLAN_IP", "10.13.0.2/16", 1);

    uint32_t self, mask;
    CHECK(dm_vlan_config(&self, &mask) == 0 && self == ip("10.13.0.2") && mask == ip("255.255.0.0"), "the address and mask");
    CHECK(dm_vlan_member(ip("10.13.200.7")) && !dm_vlan_member(ip("192.168.1.2")), "who is on the virtual LAN");
    CHECK(dm_vlan_broadcast(ip("10.13.255.255")) && dm_vlan_broadcast(INADDR_BROADCAST) && !dm_vlan_broadcast(ip("10.13.0.3")), "its broadcasts");
    CHECK(dm_vlan_relay_port() == port_of(relay), "the relay's port");
    uint8_t hello[64]; int hk; uint16_t inbox = 0;
    CHECK(readable(relay) && recv(relay, hello, sizeof hello, 0) == DM_VLAN_HEADER && !dm_vlan_header_read(hello, &hk, NULL, NULL, &inbox) &&
          hk == DM_VLAN_HELLO && inbox, "the inbox says hello to the relay");

    uint8_t h[DM_VLAN_HEADER]; int kind; uint32_t a; uint16_t p, lp;
    dm_vlan_header_write(h, DM_VLAN_CONNECT, ip("10.13.0.9"), htons(11452), htons(4000));
    CHECK(dm_vlan_header_read(h, &kind, &a, &p, &lp) == 0 && kind == DM_VLAN_CONNECT && a == ip("10.13.0.9") && p == htons(11452) && lp == htons(4000), "a header reads back");
    h[0] = 'X';
    CHECK(dm_vlan_header_read(h, NULL, NULL, NULL, NULL) < 0, "a header without the magic is refused");

    int game = socket(AF_INET, SOCK_DGRAM, 0);
    CHECK(dm_vlan_sendto(game, "scan", 4, 0, ip("10.13.255.255"), htons(11452)) == 4, "a datagram out from an unbound socket");
    CHECK(port_of(game) != 0, "the socket got a port on 127.0.0.1");
    uint8_t got[64]; struct sockaddr_in from = {0}; socklen_t fl = sizeof from;
    CHECK(readable(relay), "the relay hears it");
    ssize_t n = recvfrom(relay, got, sizeof got, 0, (struct sockaddr *)&from, &fl);
    CHECK(n == DM_VLAN_HEADER + 4 && !memcmp(got + DM_VLAN_HEADER, "scan", 4), "the payload behind the header");
    CHECK(dm_vlan_header_read(got, &kind, &a, &p, &lp) == 0 && kind == DM_VLAN_DATA && a == ip("10.13.255.255") && p == htons(11452) && lp == port_of(game), "the destination and the sender's port");
    CHECK(from.sin_port == port_of(game), "it came from the game's socket");

    uint8_t in[DM_VLAN_HEADER + 5];
    dm_vlan_header_write(in, DM_VLAN_DATA, ip("10.13.0.3"), htons(5000), port_of(game));
    memcpy(in + DM_VLAN_HEADER, "reply", 5);
    struct sockaddr_in to = dm_vlan_loopback(port_of(game));
    int stranger = udp_on(0);
    sendto(stranger, "noise", 5, 0, (struct sockaddr *)&to, sizeof to);
    sendto(relay, in, sizeof in, 0, (struct sockaddr *)&to, sizeof to);
    CHECK(readable(game), "the game hears it");
    char buf[16] = {0};
    n = dm_vlan_recvfrom(game, buf, sizeof buf, 0, &a, &p);
    CHECK(n == 5 && !memcmp(buf, "reply", 5) && a == ip("10.13.0.3") && p == htons(5000), "the payload and its source, the stranger's dropped");

    int listener = socket(AF_INET, SOCK_STREAM, 0), one = 1;
    setsockopt(listener, SOL_SOCKET, SO_REUSEADDR, &one, sizeof one);
    CHECK(dm_vlan_bind(listener, port_of(relay)) == 0 && listen(listener, 4) == 0, "the relay's TCP port");
    int out = socket(AF_INET, SOCK_STREAM, 0);
    CHECK(dm_vlan_connect(out, ip("10.13.0.9"), htons(11452)) == 0, "a connection out");
    CHECK(readable(relay), "the relay hears the announce");
    n = recv(relay, got, sizeof got, 0);
    CHECK(n == DM_VLAN_HEADER && dm_vlan_header_read(got, &kind, &a, &p, &lp) == 0 && kind == DM_VLAN_CONNECT &&
          a == ip("10.13.0.9") && p == htons(11452) && lp == port_of(out), "the announce names the destination and the socket");
    int carried = accept(listener, NULL, NULL);
    CHECK(carried >= 0, "the relay takes the connection");

    int game_listener = socket(AF_INET, SOCK_STREAM, 0);
    CHECK(dm_vlan_bind(game_listener, 0) == 0 && listen(game_listener, 4) == 0, "the game listens");
    struct sockaddr_in gl = dm_vlan_loopback(port_of(game_listener)), box = dm_vlan_loopback(inbox);
    int incoming = socket(AF_INET, SOCK_STREAM, 0);
    CHECK(dm_vlan_bind(incoming, 0) == 0, "the relay's side of it");
    dm_vlan_header_write(h, DM_VLAN_CONNECT, ip("10.13.0.4"), htons(6000), port_of(incoming));
    sendto(relay, h, sizeof h, 0, (struct sockaddr *)&box, sizeof box);
    CHECK(connect(incoming, (struct sockaddr *)&gl, sizeof gl) == 0, "the relay connects");
    send(incoming, "hi", 2, 0);
    int accepted = accept(game_listener, NULL, NULL);
    CHECK(dm_vlan_accepted(accepted, &a, &p) == 0 && a == ip("10.13.0.4") && p == htons(6000), "the accepted connection's source");
    CHECK(recv(accepted, buf, 2, MSG_WAITALL) == 2 && !memcmp(buf, "hi", 2), "the stream is the player's bytes alone");
    CHECK(dm_vlan_accepted(accepted, &a, &p) < 0, "a name is used once");
    int silent = socket(AF_INET, SOCK_STREAM, 0);
    connect(silent, (struct sockaddr *)&gl, sizeof gl);
    int unnamed = accept(game_listener, NULL, NULL);
    CHECK(dm_vlan_accepted(unnamed, &a, &p) < 0 && errno == ECONNABORTED, "a connection nobody named is refused at once");
    CHECK(readable(relay) && recv(relay, hello, sizeof hello, 0) == DM_VLAN_HEADER && !dm_vlan_header_read(hello, &hk, NULL, NULL, NULL) && hk == DM_VLAN_HELLO,
          "and the inbox says hello again");
    int liar = socket(AF_INET, SOCK_STREAM, 0);
    dm_vlan_bind(liar, 0);
    dm_vlan_header_write(h, DM_VLAN_CONNECT, ip("10.13.0.2"), htons(6000), port_of(liar));
    sendto(relay, h, sizeof h, 0, (struct sockaddr *)&box, sizeof box);
    connect(liar, (struct sockaddr *)&gl, sizeof gl);
    int itself = accept(game_listener, NULL, NULL);
    CHECK(dm_vlan_accepted(itself, &a, &p) < 0, "a name that is this player is not taken");

    fflush(stderr);
    char path[] = "/tmp/t_vlan_log_XXXXXX";
    int logfd = mkstemp(path), saved = dup(2);
    CHECK(logfd >= 0 && saved >= 0 && dup2(logfd, 2) == 2, "stderr to a file");
    uint8_t line[DM_VLAN_HEADER + 16];
    dm_vlan_header_write(line, DM_VLAN_LOG, 0, 0, 0);
    memcpy(line + DM_VLAN_HEADER, "Kaito is back\x01", 14);
    sendto(relay, line, DM_VLAN_HEADER + 14, 0, (struct sockaddr *)&box, sizeof box);
    char logged[256] = {0};
    for (int i = 0; i < 100 && !strstr(logged, "\n"); i++) {
        usleep(10000);
        pread(logfd, logged, sizeof logged - 1, 0);
    }
    fflush(stderr);
    dup2(saved, 2);
    close(saved); close(logfd); unlink(path);
    CHECK(!strcmp(logged, "[dm] room: Kaito is back?\n"), "the line in the log");

    int other = udp_on(0);
    network(other, inbox, NULL, 0, 0);
    usleep(50000);
    CHECK(on_network() && g_left == 0, "only the game's own bridge takes it off the network");
    network(other, inbox, "10.13.0.7", port_of(other), 16);
    CHECK(readable(other) && recv(other, hello, sizeof hello, 0) == DM_VLAN_HEADER && !dm_vlan_header_read(hello, &hk, NULL, NULL, &lp) && hk == DM_VLAN_HELLO && lp == inbox,
          "another room's bridge introduces itself and the inbox says hello to it");
    CHECK(dm_vlan_config(&self, &mask) == 0 && self == ip("10.13.0.7") && mask == ip("255.255.0.0") && dm_vlan_relay_port() == port_of(other),
          "the game has that room's address and bridge");
    CHECK(settles(left_once), "local wireless leaves the old room's network");
    network(relay, inbox, "10.13.0.9", port_of(other), 16);
    usleep(50000);
    CHECK(dm_vlan_config(&self, NULL) == 0 && self == ip("10.13.0.7"), "a bridge that is not the game's and names another's port changes nothing");

    network(other, inbox, NULL, 0, 0);
    CHECK(settles(no_network), "the game's bridge says the room is left: no network");
    CHECK(dm_vlan_relay_port() == 0 && !dm_vlan_member(ip("10.13.0.9")) && !dm_vlan_broadcast(ip("10.13.255.255")), "no room, no players, no broadcasts");
    errno = 0;
    CHECK(dm_vlan_sendto(game, "late", 4, 0, ip("10.13.0.9"), htons(5000)) < 0 && errno == ENETUNREACH, "sending fails as with no network");
    CHECK(settles(left_twice), "local wireless leaves again");
    network(other, inbox, NULL, 0, 0);
    usleep(50000);
    CHECK(g_left == 2, "leaving twice is leaving once");

    network(relay, inbox, "10.13.0.2", port_of(relay), 16);
    CHECK(settles(on_network) && dm_vlan_relay_port() == port_of(relay), "a room again while the game runs");
    CHECK(readable(relay) && recv(relay, hello, sizeof hello, 0) == DM_VLAN_HEADER && !dm_vlan_header_read(hello, &hk, NULL, NULL, NULL) && hk == DM_VLAN_HELLO,
          "and the inbox says hello to its bridge");
    usleep(50000);
    CHECK(g_left == 2, "coming back from no network leaves nothing");

    printf("t_vlan: %d checks, %d failed\n", checks, failures);
    return failures != 0;
}
