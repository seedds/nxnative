// Offline TCP/UDP loopback, EventFd, and SSL initialization.
#include "../hle_net.c"
__thread _Atomic int dm_host_work;
#include <assert.h>
#include <stdio.h>
#include <time.h>

void dm_guest_sleep_ns(int64_t ns) { struct timespec ts = {ns / 1000000000, ns % 1000000000}; nanosleep(&ts, NULL); }
void dm_guest_cond_wait_ns(pthread_cond_t *c, pthread_mutex_t *m, int64_t ns) { struct timespec ts = {ns / 1000000000, ns % 1000000000}; pthread_cond_timedwait_relative_np(c, m, &ts); }
uint64_t guest_ns(void) { struct timespec ts; clock_gettime(CLOCK_MONOTONIC, &ts); return (uint64_t)ts.tv_sec * 1000000000u + (uint64_t)ts.tv_nsec; }
int dm_detclock_enabled(void) { return 0; }

static void address(uint8_t out[16], uint32_t ip, unsigned port) {
    uint8_t b[16] = {16, 2, (uint8_t)(port >> 8), (uint8_t)port, (uint8_t)(ip >> 24), (uint8_t)(ip >> 16), (uint8_t)(ip >> 8), (uint8_t)ip}; memcpy(out, b, sizeof b);
}
static unsigned port_of(const uint8_t a[16]) { return (unsigned)a[2] << 8 | a[3]; }
static int bound(uint32_t ip, uint8_t a[16]) {
    int s = h_nsk_Socket(2, 2, 0); assert(s >= 0); address(a, ip, 0); assert(h_nsk_Bind(s, a, 16) == 0);
    unsigned n = 16; assert(h_nsk_GetSockName(s, a, &n) == 0 && n == 16 && port_of(a)); return s;
}
typedef struct { int fd; _Atomic int entered; long result; int error; } wait_arg;
static void *receiver(void *p) {
    wait_arg *a = p; uint32_t value; atomic_store(&a->entered, 1); a->result = h_sk_Recv(a->fd, &value, sizeof value, 0); a->error = h_sk_GetLastError(); return NULL;
}
static void *delayed_sender(void *p) {
    uint8_t *addr = p; dm_guest_sleep_ns(20000000); int s = h_nsk_Socket(2, 2, 17); assert(s >= 0);
    assert(dm_sk_sendto(s, "ping", 4, 0, addr, 16) == 4); assert(h_sk_Close(s) == 0); return NULL;
}
typedef struct { uint8_t addr[16]; int payload_size; } tcp_client_arg;
static void *tcp_delayed_client(void *p) {
    tcp_client_arg *a = p; dm_guest_sleep_ns(20000000);
    int c = h_sk_Socket(2, 1, 6); assert(c >= DM_LOCAL_FD_BASE);
    assert(h_sk_Connect(c, a->addr, 16) == 0);
    uint8_t *buf = malloc((size_t)a->payload_size); assert(buf);
    for (int i = 0; i < a->payload_size; i++) buf[i] = (uint8_t)(i * 31 + 7);
    int off = 0;
    while (off < a->payload_size) {
        long w = h_sk_Write(c, buf + off, (unsigned long)(a->payload_size - off));
        assert(w > 0); off += (int)w;
    }
    free(buf); assert(h_sk_Close(c) == 0); return NULL;
}

static void ssl_lifecycle(void) {
    assert(h_ssl_FinCpp() == 0xca7b);
    assert(h_ssl_Initialize() == 0);
    assert(h_ssl_InitCpp() == 0x1927b);
    assert(h_ssl_InitializeLimit(2) == 0x1927b);
    assert(h_ssl_InitLimitCpp(2) == 0x1927b);
    assert(h_ssl_Finalize() == 0);
    assert(h_ssl_FinCpp() == 0);
    assert(h_ssl_FinCpp() == 0);
    assert(h_ssl_Finalize() == 0);
    assert(h_ssl_Finalize() == 0xca7b);
    assert(h_ssl_InitCpp() == 0);
    assert(h_ssl_FinCpp() == 0);
    assert(h_ssl_FinCpp() == 0xca7b);
}

// Offline every request is refused, and only IsNetworkRequestOnHold moves it on: Pikmin 4 waits on hold once before it reads the answer, and other questions must not shorten that
static void nifm_offline(void) {
    assert(!h_nifm_OnHold() && !h_nifm_Available());
    for (int round = 0; round < 3; round++) {
        h_nifm_Submit();
        for (int i = 0; i < 5; i++) assert(!h_nifm_Available() && !h_nifm_HandleErr());
        if (round) h_nifm_Submit();   // again while on hold
        int first = h_nifm_OnHold(), second = h_nifm_OnHold();
        assert(first && !second);
        assert(!h_nifm_Available() && !h_nifm_HandleErr());
    }
    h_nifm_Submit(); h_nifm_Cancel();
    assert(!h_nifm_OnHold() && !h_nifm_Available());
}

int main(void) {
    ssl_lifecycle();
    nifm_offline();
    uint8_t a[16], b[16], from[16]; char data[64] = {0}; unsigned n;
    int event = h_sk_EventFd(0, 6); assert(event == DM_LOCAL_FD_BASE);
    int self = bound(0, a); assert(self == DM_LOCAL_FD_BASE + 1); unsigned port = port_of(a); address(a, 0x7f000001, port);
    // RakNet's offline startup: two UDP descriptors, ANY/loopback bind, four bytes sent to the sender itself.
    int other = bound(0x7f000001, b); assert(other == DM_LOCAL_FD_BASE + 2);
    assert(dm_sk_sendto(self, "test", 4, 0, a, 16) == 4);
    n = sizeof from; assert(h_sk_RecvFrom(self, data, sizeof data, SK_MSG_DONTWAIT, from, &n) == 4 && !memcmp(data, "test", 4));
    assert(n == 16 && from[4] == 127 && port_of(from) == port);
    assert(h_sk_Recv(self, data, sizeof data, SK_MSG_DONTWAIT) == -1 && h_sk_GetLastError() == SK_EAGAIN);

    // Both local endpoints can exchange datagrams. Peek leaves the entire packet queued; a short receive consumes the remainder.
    assert(dm_sk_sendto(self, "abcdef", 6, 0, b, 16) == 6);
    assert(h_sk_Recv(other, data, 2, SK_MSG_PEEK) == 2 && !memcmp(data, "ab", 2));
    assert(h_sk_Recv(other, data, 3, 0) == 3 && !memcmp(data, "abc", 3));
    assert(h_sk_Recv(other, data, sizeof data, SK_MSG_DONTWAIT) == -1 && h_sk_GetLastError() == SK_EAGAIN);
    assert(dm_sk_sendto(self, NULL, 0, 0, b, 16) == 0);
    sk_pollfd poll = {other, SK_POLLIN, 0}; assert(h_sk_Poll(&poll, 1, 0) == 1); assert(h_sk_Recv(other, data, sizeof data, 0) == 0);

    // Connect filters the incoming peer, and Send/Recv use the same queue. Fcntl flags use the guest ABI, not Darwin's O_NONBLOCK.
    assert(h_nsk_Connect(self, b, 16) == 0 && h_nsk_Connect(other, a, 16) == 0);
    assert(h_nsk_Send(self, "peer", 4, 0) == 4 && h_nsk_Recv(other, data, sizeof data, 0) == 4);
    assert(h_nsk_Fcntl(other, 4, SK_NONBLOCK) == 0 && h_nsk_Fcntl(other, 3, 0) == SK_NONBLOCK);
    assert(h_nsk_Recv(other, data, sizeof data, 0) == -1 && h_sk_GetLastError() == SK_EAGAIN);
    n = 16; assert(h_nsk_GetPeerName(other, from, &n) == 0 && !memcmp(from, a, 16));
    int stranger = h_nsk_Socket(2, 2, 0); assert(stranger >= 0 && dm_sk_sendto(stranger, "drop", 4, 0, b, 16) == 4);
    assert(h_nsk_Recv(other, data, sizeof data, 0) == -1 && h_sk_GetLastError() == SK_EAGAIN); assert(h_sk_Close(stranger) == 0);

    // Remote traffic and unsupported families never become host network activity.
    uint8_t remote[16]; address(remote, 0x08080808, 53);
    assert(dm_sk_sendto(self, "dns", 3, 0, remote, 16) == -1 && h_sk_GetLastError() == SK_ENETDOWN);
    assert(h_nsk_Connect(other, remote, 16) == -1 && h_sk_GetLastError() == SK_ENETDOWN);
    assert(h_nsk_Socket(10, 2, 0) == -1 && h_nsk_Socket(1, 1, 0) == -1 && h_nsk_Socket(2, 3, 0) == -1);
    assert(dm_sk_sendto(self, data, SK_UDP_MAX + 1, 0, a, 16) == -1 && h_sk_GetLastError() == SK_EMSGSIZE);

    // Poll and Select observe UDP and EventFd together, including an arrival after the wait starts.
    // Disconnect the receiver first, so a packet from a newly created endpoint is eligible: on a busy machine the sender can run before this thread goes on.
    uint8_t unspec[16] = {0}; assert(h_nsk_Fcntl(other, 4, 0) == 0 && h_nsk_Connect(other, unspec, 16) == 0);
    pthread_t thread; assert(pthread_create(&thread, NULL, delayed_sender, b) == 0);
    assert(h_sk_Poll(&poll, 1, 1000) == 1 && poll.revents == SK_POLLIN); pthread_join(thread, NULL);
    assert(h_sk_EventFdWrite(event, 1) == 0);
    uint64_t rs[16] = {0}; rs[event >> 6] |= 1ull << (event & 63); rs[other >> 6] |= 1ull << (other & 63); int64_t zero[2] = {0, 0};
    assert(h_sk_Select(other + 1, rs, NULL, NULL, zero) == 2 && (rs[event >> 6] >> (event & 63) & 1) && (rs[other >> 6] >> (other & 63) & 1));
    assert(h_sk_Recv(other, data, sizeof data, 0) == 4 && !memcmp(data, "ping", 4));
    unsigned long count; assert(h_sk_EventFdRead(event, &count) == 0 && count == 1);
    count = 7; assert(h_nsk_Write(event, &count, sizeof count) == sizeof count);
    count = 0; assert(h_nsk_Read(event, &count, sizeof count) == sizeof count && count == 7);

    // Excess datagrams are dropped at the receiver; bounded queue pressure never exposes an unbounded allocation or blocks a sender.
    for (unsigned i = 0; i < SK_PACKET_MAX + 10; i++) assert(h_nsk_Send(self, "q", 1, 0) == 1);
    unsigned received = 0;
    while (h_sk_Recv(other, data, sizeof data, SK_MSG_DONTWAIT) >= 0) received++;
    assert(received == SK_PACKET_MAX && h_sk_GetLastError() == SK_EAGAIN);

    // A closed receiver wakes with EBADF even when its descriptor number is immediately reused.
    wait_arg arg = {.fd = other}; assert(pthread_create(&thread, NULL, receiver, &arg) == 0);
    while (!atomic_load(&arg.entered)) dm_guest_sleep_ns(1000000);
    dm_guest_sleep_ns(20000000); assert(h_sk_Close(other) == 0); int reused = h_nsk_Socket(2, 2, 0); assert(reused == other);
    pthread_join(thread, NULL); assert(arg.result == -1 && arg.error == SK_EBADF);

    // Receive timeouts terminate a blocked wait; unsupported options are errors, not fictitious successful changes.
    int64_t timeout[2] = {0, 20000}; assert(h_nsk_SetSockOpt(reused, 0xffff, 0x1006, timeout, sizeof timeout) == 0);
    uint64_t start = guest_ns(); assert(h_sk_Recv(reused, data, sizeof data, 0) == -1 && h_sk_GetLastError() == SK_EAGAIN && guest_ns() - start >= 15000000);
    // IPPROTO_IP options used by UE4 FUdpSocketBuilder (byte and int forms) round-trip cleanly, while invalid sizes/ranges and unknown options fail.
    uint8_t bval = 9; n = 1; assert(h_nsk_GetSockOpt(reused, 0, 11, &bval, &n) == 0 && n == 1 && bval == 1);
    bval = 0; assert(h_nsk_SetSockOpt(reused, 0, 11, &bval, 1) == 0);
    bval = 9; n = 1; assert(h_nsk_GetSockOpt(reused, 0, 11, &bval, &n) == 0 && n == 1 && bval == 0);
    bval = 3; assert(h_nsk_SetSockOpt(reused, 0, 10, &bval, 1) == 0);
    bval = 0; n = 1; assert(h_nsk_GetSockOpt(reused, 0, 10, &bval, &n) == 0 && n == 1 && bval == 3);
    int v = 1; n = sizeof v; assert(h_nsk_GetSockOpt(reused, 0, 4, &v, &n) == 0 && n == sizeof v && v == 64);
    v = 32; assert(h_nsk_SetSockOpt(reused, 0, 4, &v, sizeof v) == 0);
    v = 0; n = sizeof v; assert(h_nsk_GetSockOpt(reused, 0, 4, &v, &n) == 0 && v == 32);
    v = 0x10; assert(h_nsk_SetSockOpt(reused, 0, 3, &v, sizeof v) == 0);
    v = 0; n = sizeof v; assert(h_nsk_GetSockOpt(reused, 0, 3, &v, &n) == 0 && v == 0x10);
    v = 256; assert(h_nsk_SetSockOpt(reused, 0, 4, &v, sizeof v) == -1 && h_sk_GetLastError() == SK_EINVAL);
    assert(h_nsk_SetSockOpt(reused, 0, 10, &v, sizeof v) == -1 && h_sk_GetLastError() == SK_EINVAL);
    uint16_t badsz = 1; assert(h_nsk_SetSockOpt(reused, 0, 11, &badsz, sizeof badsz) == -1 && h_sk_GetLastError() == SK_EINVAL);
    v = 1; assert(h_nsk_SetSockOpt(reused, 0, 0x123, &v, sizeof v) == -1 && h_sk_GetLastError() == SK_ENOPROTOOPT);
    assert(h_nsk_SetSockOpt(reused, 0xffff, 0x12345, &v, sizeof v) == -1);
    // SO_NO_OFFLOAD (0x4000) and SO_NO_DDP (0x8000): FreeBSD's offload hints, which any socket takes and reads back as the option's bit
    { int got = -1; unsigned gl = sizeof got;
      assert(h_nsk_GetSockOpt(reused, 0xffff, 0x4000, &got, &gl) == 0 && got == 0);
      v = 1; assert(h_nsk_SetSockOpt(reused, 0xffff, 0x4000, &v, sizeof v) == 0 && h_nsk_SetSockOpt(reused, 0xffff, 0x8000, &v, sizeof v) == 0);
      assert(h_nsk_GetSockOpt(reused, 0xffff, 0x4000, &got, &gl) == 0 && got == 0x4000 && h_nsk_GetSockOpt(reused, 0xffff, 0x8000, &got, &gl) == 0 && got == 0x8000);
      v = 0; assert(h_nsk_SetSockOpt(reused, 0xffff, 0x4000, &v, sizeof v) == 0 && h_nsk_GetSockOpt(reused, 0xffff, 0x4000, &got, &gl) == 0 && got == 0);
      assert(h_nsk_GetSockOpt(reused, 0xffff, 0x8000, &got, &gl) == 0 && got == 0x8000);
      v = 1; }
    assert(h_sk_Close(reused) == 0 && h_sk_Close(self) == 0 && h_sk_Close(event) == 0);

    // SO_REUSEADDR permits a wildcard/specific-address overlap. Delivery chooses the more specific local binding, not whichever fd was allocated first.
    int wildcard = bound(0, a), specific = h_nsk_Socket(2, 2, 0); assert(specific >= 0);
    v = 1; assert(h_nsk_SetSockOpt(wildcard, 0xffff, 4, &v, sizeof v) == 0 && h_nsk_SetSockOpt(specific, 0xffff, 4, &v, sizeof v) == 0);
    address(b, 0x7f000001, port_of(a)); assert(h_nsk_Bind(specific, b, 16) == 0);
    assert(dm_sk_sendto(wildcard, "specific", 8, 0, b, 16) == 8);
    assert(h_sk_Recv(specific, data, sizeof data, SK_MSG_DONTWAIT) == 8 && !memcmp(data, "specific", 8));
    assert(h_sk_Recv(wildcard, data, sizeof data, SK_MSG_DONTWAIT) == -1 && h_sk_GetLastError() == SK_EAGAIN);
    int clash = h_nsk_Socket(2, 2, 0); assert(clash >= 0 && h_nsk_Bind(clash, b, 16) == -1 && h_sk_GetLastError() == SK_EADDRINUSE);
    assert(h_sk_Close(clash) == 0 && h_sk_Close(specific) == 0 && h_sk_Close(wildcard) == 0);
    // Uninitialized nonzero sin_len is ignored offline too, matching FreeBSD/Horizon's bsd service and network mode.
    uint8_t junk_len[16]; address(junk_len, 0x7f000001, 0); junk_len[0] = 0x80;
    int junk = h_nsk_Socket(2, 2, 0); assert(junk >= 0 && h_nsk_Bind(junk, junk_len, 16) == 0 && h_sk_Close(junk) == 0);
    // SOCK_NONBLOCK and SOCK_CLOEXEC in the type (DOOM's lobby socket is SOCK_DGRAM | SOCK_NONBLOCK) set O_NONBLOCK and FD_CLOEXEC from creation; any other bit stays refused.
    int immediate = h_sk_Socket(2, SK_SOCK_NONBLOCK | 2, 0); assert(immediate >= 0);
    assert(h_sk_Fcntl(immediate, 1, 0) == 0 && h_sk_Fcntl(immediate, 3, 0) == SK_NONBLOCK && h_sk_Recv(immediate, data, sizeof data, 0) == -1 && h_sk_GetLastError() == SK_EAGAIN);
    assert(h_sk_Fcntl(immediate, 4, 0) == 0 && h_sk_Fcntl(immediate, 3, 0) == 0);
    int close_on_exec = h_sk_Socket(2, SK_SOCK_CLOEXEC | 2, 0); assert(close_on_exec >= 0 && h_sk_Fcntl(close_on_exec, 1, 0) == 1 && h_sk_Fcntl(close_on_exec, 3, 0) == 0);
    int both = h_sk_Socket(2, SK_SOCK_CLOEXEC | SK_SOCK_NONBLOCK | 2, 17); assert(both >= 0 && h_sk_Fcntl(both, 1, 0) == 1 && h_sk_Fcntl(both, 3, 0) == SK_NONBLOCK);
    assert(h_sk_Close(immediate) == 0 && h_sk_Close(close_on_exec) == 0 && h_sk_Close(both) == 0);
    assert(h_sk_Socket(2, 0x40000002, 0) == -1 && h_sk_Socket(2, 1, 17) == -1 && h_sk_Socket(2, 2, 6) == -1);
    int tcp_nb = h_sk_Socket(2, SK_SOCK_NONBLOCK | SK_SOCK_CLOEXEC | 1, 6); assert(tcp_nb >= DM_LOCAL_FD_BASE);
    assert(h_sk_Fcntl(tcp_nb, 1, 0) == 1 && h_sk_Fcntl(tcp_nb, 3, 0) == SK_NONBLOCK && h_sk_Close(tcp_nb) == 0);
    // Offline host entries accept IPv4 literals. DNS and cancel handles stay unavailable.
    void *ai_res = (void *)1;
    assert(h_sk_GetAddrInfo("127.0.0.1", "80", NULL, &ai_res) == 4 && ai_res == NULL);
    assert(h_sk_GetHostEnt21("127.0.0.1") && h_sk_GetHostByName("0.0.0.0"));
    dm_sk_set_errno(0); assert(h_sk_GetHostEnt21("example.test") == NULL && dm_sk_errno() == SK_ENETDOWN);
    dm_sk_set_errno(0); assert(h_sk_RequestCancel() == 0 && dm_sk_errno() == SK_ENETDOWN);
    dm_sk_set_errno(0); assert(h_sk_Cancel(0) == -1 && dm_sk_errno() == SK_ENETDOWN);
    // POSIX libc close / fcntl / read / write route open host sockets and EventFds through dm_sk_* without colliding with low nnmusl fds (0..63).
    int posix_sock = h_sk_Socket(2, 2, 17); assert(posix_sock >= DM_LOCAL_FD_BASE);
    assert(h_libc_Fcntl(posix_sock, 3, 0) == 0 && h_libc_Fcntl(posix_sock, 4, SK_NONBLOCK) == 0 && h_libc_Fcntl(posix_sock, 3, 0) == SK_NONBLOCK);
    assert(h_sk_Recv(posix_sock, data, sizeof data, 0) == -1 && h_sk_GetLastError() == 11);
    assert(h_libc_Close(posix_sock) == 0);
    assert(h_libc_Close(posix_sock) == -1 && h_sk_GetLastError() == SK_EBADF);
    assert(h_libc_Fcntl(0, 3, 0) == -1 && h_sk_GetLastError() == SK_EBADF);
    int posix_ev = h_sk_EventFd(0, 6); assert(posix_ev >= DM_LOCAL_FD_BASE);
    unsigned long ev_val = 5;
    assert(h_libc_Write(posix_ev, &ev_val, sizeof ev_val) == sizeof ev_val);
    ev_val = 0; assert(h_libc_Read(posix_ev, &ev_val, sizeof ev_val) == sizeof ev_val && ev_val == 5);
    assert(h_libc_Close(posix_ev) == 0);

    // Offline loopback TCP: single-threaded socketpair pattern (libuv / curl wakeup pipe), full-duplex streaming, half-close/EOF, backpressure, poll/select, and SDK 21 0x03030000 tags.
    int srv = h_sk_Socket(2, 1, 0); assert(srv >= DM_LOCAL_FD_BASE);
    int opt = 1; unsigned optlen = sizeof opt;
    assert(h_sk_GetSockOpt(srv, 0xffff, 0x1008, &opt, &optlen) == 0 && opt == 1);
    assert(h_sk_GetSockOpt(srv, 0xffff, 0x1016, &opt, &optlen) == 0 && opt == 6);
    assert(h_sk_GetSockOpt(srv, 0xffff, 2, &opt, &optlen) == 0 && opt == 0);
    opt = 1; assert(h_sk_SetSockOpt(srv, 6, 1, &opt, sizeof opt) == 0);
    opt = 0; assert(h_sk_GetSockOpt(srv, 6, 1, &opt, &optlen) == 0 && opt == 1);
    opt = 1; assert(h_sk_SetSockOpt(srv, 0xffff, 0x800, &opt, sizeof opt) == 0 && h_sk_SetSockOpt(srv, 0xffff, 8, &opt, sizeof opt) == 0);
    uint8_t lb[16]; address(lb, 0x7f000001, 0);
    assert(h_sk_Bind(srv, lb, 16) == 0 && h_sk_Listen(srv, 4) == 0);
    assert(h_sk_GetSockOpt(srv, 0xffff, 2, &opt, &optlen) == 0 && opt == 1);
    n = 16; assert(h_sk_GetSockName(srv, lb, &n) == 0 && n == 16 && port_of(lb));

    int cli = h_sk_Socket(2, 1, 0); assert(cli >= DM_LOCAL_FD_BASE);
    assert(h_sk_Connect(cli, remote, 16) == -1 && h_sk_GetLastError() == SK_ENETDOWN);
    uint8_t unused_lb[16]; address(unused_lb, 0x7f000001, (uint16_t)(port_of(lb) ^ 1));
    assert(h_sk_Connect(cli, unused_lb, 16) == -1 && h_sk_GetLastError() == SK_ECONNREFUSED);
    assert(h_sk_Connect(cli, lb, 16) == 0);
    assert(h_sk_Connect(cli, lb, 16) == -1 && h_sk_GetLastError() == SK_EISCONN);

    // Client can write before accept(), and listener reports POLLIN immediately.
    sk_pollfd lp = {srv, SK_POLLIN | SK_POLLOUT, 0};
    assert(h_sk_Poll(&lp, 1, 0) == 1 && lp.revents == SK_POLLIN);
    assert(h_sk_Write(cli, "hello ", 6) == 6);
    uint8_t peer_a[16]; n = sizeof peer_a;
    int acc = h_sk_Accept(srv, peer_a, &n); assert(acc >= DM_LOCAL_FD_BASE && n == 16 && peer_a[4] == 127 && port_of(peer_a));
    assert(h_sk_Poll(&lp, 1, 0) == 0 && lp.revents == 0);
    assert(h_sk_Close(srv) == 0);

    // Full-duplex streaming, MSG_PEEK, MSG_WAITALL, and SDK 21 nnmusl 0x03030000-tagged POSIX poll / read / write / fcntl / close.
    int tagged_acc = acc | SK_NNMUSL_SOCK_TAG, tagged_cli = cli | SK_NNMUSL_SOCK_TAG;
    assert(h_libc_Write(tagged_cli, "world", 5) == 5);
    sk_pollfd tp = {tagged_acc, SK_POLLIN, 0};
    assert(h_libc_Poll(&tp, 1, 0) == 1 && tp.fd == tagged_acc && tp.revents == SK_POLLIN);
    memset(data, 0, sizeof data);
    assert(h_sk_Recv(acc, data, 5, SK_MSG_PEEK) == 5 && !memcmp(data, "hello", 5));
    assert(h_libc_Read(tagged_acc, data, 11) == 11 && !memcmp(data, "hello world", 11));
    assert(h_libc_Fcntl(tagged_acc, 4, SK_NONBLOCK) == 0 && h_libc_Fcntl(tagged_acc, 3, 0) == SK_NONBLOCK);
    assert(h_libc_Read(tagged_acc, data, 4) == -1 && h_sk_GetLastError() == SK_EAGAIN);
    assert(h_libc_Write(tagged_acc, "reply", 5) == 5);
    assert(h_sk_Recv(cli, data, 5, SK_MSG_WAITALL) == 5 && !memcmp(data, "reply", 5));

    // Half-close (SHUT_WR) delivers EOF to the peer while the reverse direction stays writable; full close reports POLLHUP and EPIPE.
    assert(h_sk_Shutdown21(cli, 1) == 0);
    assert(h_sk_Write(cli, "x", 1) == -1 && h_sk_GetLastError() == SK_EPIPE);
    assert(h_libc_Poll(&tp, 1, 0) == 1 && (tp.revents & SK_POLLIN));
    assert(h_libc_Read(tagged_acc, data, 4) == 0);
    assert(h_libc_Write(tagged_acc, "ok", 2) == 2 && h_sk_Read(cli, data, 2) == 2 && !memcmp(data, "ok", 2));
    assert(h_libc_Close(tagged_cli) == 0);
    tp.events = SK_POLLIN | SK_POLLOUT;
    assert(h_libc_Poll(&tp, 1, 0) == 1 && (tp.revents & SK_POLLHUP) && !(tp.revents & SK_POLLOUT));
    assert(h_libc_Write(tagged_acc, "z", 1) == -1 && h_sk_GetLastError() == SK_EPIPE);
    assert(h_libc_Close(tagged_acc) == 0);

    // Closing a listener with an unaccepted client releases the queued pipe cleanly and reports EOF/POLLHUP to the client.
    int srv2 = h_sk_Socket(2, 1, 0), cli2 = h_sk_Socket(2, 1, 0);
    address(lb, 0x7f000001, 0);
    assert(h_sk_Bind(srv2, lb, 16) == 0 && h_sk_Listen(srv2, 1) == 0);
    n = 16; assert(h_sk_GetSockName(srv2, lb, &n) == 0);
    assert(h_sk_Connect(cli2, lb, 16) == 0);
    assert(h_sk_Close(srv2) == 0);
    sk_pollfd cp2 = {cli2, SK_POLLIN, 0};
    assert(h_sk_Poll(&cp2, 1, 0) == 1 && (cp2.revents & (SK_POLLIN | SK_POLLHUP)) == (SK_POLLIN | SK_POLLHUP));
    assert(h_sk_Read(cli2, data, 4) == 0 && h_sk_Close(cli2) == 0);

    // Blocking accept, concurrent streaming across ring growth and wraparound under small SO_RCVBUF backpressure.
    int srv3 = h_sk_Socket(2, 1, 6); assert(srv3 >= DM_LOCAL_FD_BASE);
    int small_buf = 2048; assert(h_sk_SetSockOpt(srv3, 0xffff, 0x1002, &small_buf, sizeof small_buf) == 0);
    tcp_client_arg tc = {.payload_size = 20000}; address(tc.addr, 0x7f000001, 0);
    assert(h_sk_Bind(srv3, tc.addr, 16) == 0 && h_sk_Listen(srv3, 2) == 0);
    n = 16; assert(h_sk_GetSockName(srv3, tc.addr, &n) == 0);
    assert(pthread_create(&thread, NULL, tcp_delayed_client, &tc) == 0);
    int acc3 = h_sk_Accept(srv3, NULL, NULL); assert(acc3 >= DM_LOCAL_FD_BASE);
    uint8_t *got = malloc((size_t)tc.payload_size); assert(got);
    int total = 0;
    for (;;) {
        long r3 = h_sk_Read(acc3, got + total, (unsigned long)(tc.payload_size - total < 137 ? tc.payload_size - total : 137));
        if (r3 == 0) break;
        assert(r3 > 0); total += (int)r3;
        if (total == tc.payload_size) { assert(h_sk_Read(acc3, data, 1) == 0); break; }
    }
    assert(total == tc.payload_size);
    for (int i = 0; i < tc.payload_size; i++) assert(got[i] == (uint8_t)(i * 31 + 7));
    free(got); pthread_join(thread, NULL);
    assert(h_sk_Close(acc3) == 0 && h_sk_Close(srv3) == 0);
    puts("ok t_net_loopback"); return 0;
}
