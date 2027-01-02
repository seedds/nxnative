// Online-mode nn::ssl (DM_NETWORK=online, hle_ssl.c / hle_ssl_apple.m) through the game's own entry points, on the guest's own sockets (hle_net.c / hle_net_backend.c)
// against a real local TLS server. test_ssl_transport.py makes an ephemeral test CA and server certificate, serves TLS 1.2 on loopback and runs this; nothing reaches the
// user's keychain or the system's trust settings. The same CA checks local context setup in offline and LAN modes.
#include "../hle_net.c"
#include "../hle_ssl.c"
#import <Foundation/Foundation.h>
#include <assert.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>

__thread _Atomic int dm_host_work;
void dm_guest_sleep_ns(int64_t ns) { struct timespec ts = {ns / 1000000000, ns % 1000000000}; nanosleep(&ts, NULL); }
void dm_guest_cond_wait_ns(pthread_cond_t *c, pthread_mutex_t *m, int64_t ns) { struct timespec ts = {ns / 1000000000, ns % 1000000000}; pthread_cond_timedwait_relative_np(c, m, &ts); }
uint64_t guest_ns(void) { struct timespec ts; clock_gettime(CLOCK_MONOTONIC, &ts); return (uint64_t)ts.tv_sec * 1000000000u + (uint64_t)ts.tv_nsec; }
int dm_detclock_enabled(void) { return 0; }

// Tracks guest-buffer write preparation (dirty-page unprotect before writing guest memory)
static _Atomic int g_prep_count;
static _Atomic(void *) g_prep_addr;
void dm_guest_write_prepare(void *addr, size_t len) { (void)len; atomic_store(&g_prep_addr, addr); atomic_fetch_add(&g_prep_count, 1); }

// Every TLS wait releases the guest core, and the calls balance
static _Atomic int g_wait_depth, g_wait_entries;
void dm_thread_native_wait(int entering) {
    if (entering) { atomic_fetch_add(&g_wait_depth, 1); atomic_fetch_add(&g_wait_entries, 1); }
    else assert(atomic_fetch_sub(&g_wait_depth, 1) > 0);
}

// Guest C-library errno (__errno_location): SSL calls must never clobber it
static __thread int g_game_errno;
static int *game_errno_location(void) { return &g_game_errno; }
void *guest_sym(const char *name) { return !strcmp(name, "__errno_location") ? (void *)game_errno_location : NULL; }

static int checks, failed;
#define CHECK(c, what) do { checks++; if (!(c)) { failed++; fprintf(stderr, "FAIL %s:%d %s\n", __FILE__, __LINE__, what); } } while (0)
static uint64_t ms_now(void) { return guest_ns() / 1000000; }
static NSData *g_ca_pem;
static unsigned g_port;
static char g_ctx[64], g_conn[64];   // stand-ins for the game's nn::ssl::Context / Connection objects: the backend must never write them

static int connected(int type) {   // a guest socket connected to the test server, through the game's own socket entry points
    int s = h_sk_Socket(2, type, 0);
    uint8_t a[16] = {16, 2, (uint8_t)(g_port >> 8), (uint8_t)g_port, 127, 0, 0, 1};
    return s >= 0 && h_sk_Connect(s, a, 16) == 0 ? s : -1;
}
static int socket_open(int s) { uint8_t a[16]; unsigned n = 16; return h_sk_GetSockName(s, a, &n) == 0; }

static int open_tls_ver(int import_ca, const char *host, unsigned version) {
    memset(g_ctx, 0xa5, sizeof g_ctx); memset(g_conn, 0x5a, sizeof g_conn);
    CHECK(h_nssl_CtxCreate(g_ctx, version) == 0, "C context create");
    if (import_ca) {
        uint64_t id = 0;
        // Prepend a UTF-8 comment before the PEM block to verify non-ASCII PEM comments are accepted
        NSMutableData *pem = [NSMutableData dataWithBytes:"# caf\xC3\xA9 CA\n" length:11];
        [pem appendData:g_ca_pem];
        CHECK(h_ssl_ImpSrv(g_ctx, &id, pem.bytes, (unsigned)pem.length, 1) == 0 && id, "ImportServerPki takes the test CA (PEM with UTF-8 comment) into this context only");
    }
    CHECK(h_nssl_CnCreate(g_conn, g_ctx) == 0, "C connection create in that context");
    CHECK(h_ssl_CtxDestroy(g_ctx) != 0, "a context with a live connection is not destroyed");
    int s = connected(1);
    CHECK(s >= DM_NET_FD_BASE, "the guest's TCP socket connects to the local TLS server");
    CHECK(h_nssl_CnSock(g_conn, s) == 0, "SetSocketDescriptor takes the guest's connected socket");
    if (host) CHECK(h_nssl_CnHost(g_conn, host, (unsigned)strlen(host) + 1) == 0, "SetHostName (with its NUL, as games pass it)");
    return s;
}
static int open_tls(int import_ca, const char *host) { return open_tls_ver(import_ca, host, 32); }

static void close_tls(int s, int guest_closed) {
    g_game_errno = 42;
    CHECK(h_nssl_CnDestroy(g_conn) == 0, "connection destroy");
    CHECK(g_game_errno == 42, "Connection::Destroy never clobbers guest errno");
    if (!guest_closed) CHECK(!socket_open(s), "Destroy closes the guest's socket (DoNotCloseSocket not set)");
    CHECK(h_nssl_CtxDestroy(g_ctx) == 0, "context destroy after its connection");
    CHECK((unsigned char)g_ctx[0] == 0xa5 && (unsigned char)g_conn[0] == 0x5a, "the game's objects are never written");
}
static uint32_t handshake(int nonblock) {
    CHECK(h_nssl_CnIoMode(g_conn, nonblock ? 2 : 1) == 0, "SetIoMode");
    uint64_t deadline = ms_now() + 5000; unsigned blocked = 0;
    for (;;) {
        uint32_t r = h_nssl_CnHandshake(g_conn);
        if (r != DM_SSL_WOULD_BLOCK) { if (nonblock) CHECK(blocked > 0, "a non-blocking handshake returns WouldBlock while the server is slow"); return r; }
        blocked++; if (ms_now() > deadline) return DM_SSL_TIMEOUT;
        unsigned want = 1, ready = 0; h_nssl_CnPoll(g_conn, &ready, &want, 100);
    }
}
static uint32_t read_some(void *buf, int *n, unsigned cap, int peek) {
    uint64_t deadline = ms_now() + 5000;
    for (;;) {
        uint32_t r = peek ? h_nssl_CnPeek(g_conn, buf, n, cap) : h_nssl_CnReadN(g_conn, buf, n, cap);
        if (r != DM_SSL_WOULD_BLOCK) return r;
        if (ms_now() > deadline) return DM_SSL_TIMEOUT;
        unsigned want = 1, ready = 0; h_nssl_CnPoll(g_conn, &ready, &want, 100);
    }
}
static int greeting(void) { char b[8]; int n = 0; return read_some(b, &n, 5, 0) == 0 && n == 5 && !memcmp(b, "HELLO", 5); }
static int say(const char *what) { int n = 0; return h_nssl_CnWriteN(g_conn, what, &n, 4) == 0 && n == 4; }

static void trusted(void) {
    int s = open_tls(1, "localhost");
    CHECK(h_nssl_CnOption(g_conn, 3, 1) == 0, "EnableAlpn");
    uint8_t alpn[] = {2, 'h', '2', 8, 'h', 't', 't', 'p', '/', '1', '.', '1'};
    CHECK(h_nssl_CnAlpn(g_conn, alpn, sizeof alpn) == 0, "SetNextAlpnProto");
    CHECK(handshake(1) == 0, "handshake checks the chain against the imported CA and the name");
    unsigned size = 99, count = 99;
    CHECK(h_nssl_CnHandshakeCerts(g_conn, &size, &count) == 0 && !size && !count, "DoHandshake(size, count) with no registered buffer exports nothing");
    uint8_t untouched = 0x7a;
    CHECK(h_nssl_CnHandshakeBuf(g_conn, &size, &count, (char *)&untouched, 0) == 0 && !size && untouched == 0x7a, "a zero-capacity buffer is the handshake-only overload");
    unsigned state = 0; uint8_t chosen[16] = {0}; size = 0;
    CHECK(h_nssl_CnGetAlpn(g_conn, &state, chosen, &size, sizeof chosen) == 0 && state == 1 && size == 8 && !memcmp(chosen, "http/1.1", 8), "the server's ALPN choice");
    char cipher[72] = {0};
    CHECK(h_ssl_CnCipher(g_conn, cipher) == 0 && !strcmp(cipher + 64, "TLSv1.2"), "GetCipherInfo reports the negotiated version");
    unsigned want = 1, ready = 99; uint64_t t0 = ms_now();
    CHECK(h_nssl_CnPoll(g_conn, &ready, &want, 10) == 0 && ready == 0 && ms_now() - t0 >= 8, "Poll waits its whole timeout with nothing to read");
    char b[64] = {0}; int n = 99;
    CHECK(h_nssl_CnReadN(g_conn, b, &n, sizeof b) == DM_SSL_WOULD_BLOCK && n == 0, "a non-blocking Read with nothing yet is WouldBlock");
    atomic_store(&g_prep_count, 0);
    CHECK(read_some(b, &n, 5, 1) == 0 && n == 5 && !memcmp(b, "HELLO", 5), "Peek decrypts without consuming");
    CHECK(atomic_load(&g_prep_count) >= 1 && atomic_load(&g_prep_addr) == b, "Peek prepares the guest output buffer");
    int pending = 0;
    CHECK(h_nssl_CnPendingN(g_conn, &pending) == 0 && pending >= 5, "the peeked bytes count as pending");
    atomic_store(&g_prep_count, 0);
    CHECK(read_some(b, &n, 5, 0) == 0 && n == 5 && !memcmp(b, "HELLO", 5), "Read returns the peeked bytes once");
    CHECK(atomic_load(&g_prep_count) >= 1 && atomic_load(&g_prep_addr) == b, "Read prepares the guest output buffer");
    CHECK(say("ECHO"), "Write");
    unsigned total = 0;
    while (total < 4) { n = 0; if (read_some(b + total, &n, 4 - total, 0) || n <= 0) break; total += (unsigned)n; }
    CHECK(total == 4 && !memcmp(b, "ABCD", 4), "two TLS records read back in order");
    static uint8_t certs[8193]; memset(certs, 0x7a, sizeof certs);
    atomic_store(&g_prep_count, 0);
    CHECK(h_nssl_CnHandshakeBuf(g_conn, &size, &count, (char *)certs, 8192) == 0 && size > 128 && count == 1 && certs[8192] == 0x7a, "the server certificate exported into the caller's buffer");
    CHECK(atomic_load(&g_prep_count) >= 1 && atomic_load(&g_prep_addr) == certs, "certificate export prepares the guest buffer");
    certs[0] = 0x7a;
    CHECK(h_nssl_CnHandshakeBuf(g_conn, &size, &count, (char *)certs, 1) != 0 && certs[0] == 0x7a, "a buffer too small fails without a partial write");
    CHECK(h_nssl_CnCertBuf(g_conn, (char *)certs, 8192) == 0 && h_nssl_CnHandshakeCerts(g_conn, &size, &count) == 0 && size > 128 && count == 1,
          "DoHandshake(size, count) exports into the registered buffer");
    CHECK(h_nssl_CnOption(g_conn, 1, 1) == 0, "GetServerCertChain");
    CHECK(h_nssl_CnHandshakeBuf(g_conn, &size, &count, (char *)certs, 8192) == 0 && count >= 1 && !memcmp(certs, "CertChMN", 8), "the chain comes in the SDK's envelope");
    struct { uint32_t size, pad; const uint8_t *data; } detail = {0};
    CHECK(h_nssl_CnCertDetail(g_conn, &detail, (const char *)certs, 0) == 0 && detail.size > 128 && detail.data >= certs && detail.data + detail.size <= certs + size,
          "GetServerCertDetail points inside the envelope");
    CHECK(read_some(b, &n, sizeof b, 0) == 0 && n == 0, "the server's close_notify is an orderly end (0 bytes)");
    // On Darwin, poll(POLLPRI) spuriously flags EOF as POLLPRI; nn::ssl::Connection::Poll must not report Except (4) on an orderly close.
    want = 1 | 4; ready = 99;
    CHECK(h_nssl_CnPoll(g_conn, &ready, &want, 20) == 0 && (ready & 1) && !(ready & 4), "Poll with Except does not spuriously flag Except on orderly EOF");
    close_tls(s, 0);
}

static void client_close_notify(void) {
    // SslVersion_Auto (1) defaults to TLS 1.2; server verifies it receives our TLS close_notify before TCP FIN on Connection::Destroy.
    int s = open_tls_ver(1, "localhost", 1);
    CHECK(handshake(0) == 0 && greeting(), "Auto context negotiates TLS 1.2");
    CHECK(say("CLOS"), "ask the server to verify our close_notify");
    close_tls(s, 0);
    // SDK 11+ SslVersion_Auto packs an API version tag in bits 16..31 (major in 24..31, e.g. 0x03000001; plus minor in 16..23 on SDK 20.5+, e.g. 0x05010001).
    s = open_tls_ver(1, "localhost", 0x03000001u);
    CHECK(handshake(0) == 0 && greeting(), "SDK 14-16 tagged Auto context (0x03000001) negotiates TLS 1.2");
    close_tls(s, 0);
    s = open_tls_ver(1, "localhost", 0x05010001u);
    CHECK(handshake(0) == 0 && greeting(), "SDK 20.5+ tagged Auto context (0x05010001) negotiates TLS 1.2");
    close_tls(s, 0);
}

static void ip_literal_san(void) {
    // IP literal in SetHostName: SecPolicy validates IP SAN 127.0.0.1 while SNI is omitted per RFC 6066.
    int s = open_tls(1, "127.0.0.1");
    CHECK(handshake(0) == 0 && greeting(), "IP literal hostname validates against IP SAN without sending SNI");
    close_tls(s, 0);
}

static void session_resumption(void) {
    memset(g_ctx, 0xa5, sizeof g_ctx); memset(g_conn, 0x5a, sizeof g_conn);
    uint64_t pki_id = 0;
    CHECK(h_nssl_CtxCreate(g_ctx, 32) == 0, "resumption context");
    CHECK(h_ssl_ImpSrv(g_ctx, &pki_id, g_ca_pem.bytes, (unsigned)g_ca_pem.length, 1) == 0 && pki_id, "import CA for resumption");

    // First connection establishes and caches a TLS session
    int s1 = connected(1);
    CHECK(h_nssl_CnCreate(g_conn, g_ctx) == 0 && h_nssl_CnSock(g_conn, s1) == 0 && h_nssl_CnHost(g_conn, "localhost", 10) == 0, "first session conn");
    CHECK(h_nssl_CnCache(g_conn, 2) == 0, "SetSessionCacheMode(2) tickets");
    CHECK(handshake(0) == 0 && greeting(), "first handshake succeeds");
    CHECK(h_nssl_CnDestroy(g_conn) == 0, "destroy first conn");

    // Second connection in the same context resumes and re-verifies against the imported CA
    int s2 = connected(1);
    CHECK(h_nssl_CnCreate(g_conn, g_ctx) == 0 && h_nssl_CnSock(g_conn, s2) == 0 && h_nssl_CnHost(g_conn, "localhost", 10) == 0, "second session conn");
    CHECK(h_nssl_CnCache(g_conn, 2) == 0, "SetSessionCacheMode(2) on second conn");
    CHECK(handshake(0) == 0 && greeting(), "resumed handshake re-verifies and succeeds while CA is imported");
    CHECK(h_nssl_CnDestroy(g_conn) == 0, "destroy second conn");

    // After removing the CA from the context, a third connection (even if resumed) must fail trust re-verification
    CHECK(h_ssl_CtxRemovePki(g_ctx, pki_id) == 0, "RemovePki drops test CA");
    int s3 = connected(1);
    CHECK(h_nssl_CnCreate(g_conn, g_ctx) == 0 && h_nssl_CnSock(g_conn, s3) == 0 && h_nssl_CnHost(g_conn, "localhost", 10) == 0, "third session conn");
    CHECK(h_nssl_CnCache(g_conn, 2) == 0, "SetSessionCacheMode(2) on third conn");
    CHECK(handshake(0) != 0, "resumed handshake is rejected after RemovePki");
    CHECK(h_nssl_CnDestroy(g_conn) == 0 && h_ssl_CtxDestroy(g_ctx) == 0, "cleanup resumption context");
}

static void rejected(int import_ca, const char *host, const char *what) {
    int s = open_tls(import_ca, host);
    CHECK(handshake(0) != 0, what);
    uint32_t verify = 0;
    CHECK(h_nssl_CnVerifyErr(g_conn, &verify) == 0 && verify != 0, "GetVerifyCertError keeps the failure");
    CHECK(h_nssl_CnHandshake(g_conn) != 0, "a second DoHandshake does not get past a rejected certificate");
    unsigned size = 99, count = 99;
    CHECK(h_nssl_CnHandshakeCerts(g_conn, &size, &count) != 0 && !size && !count, "nor does the certificate-export overload");
    close_tls(s, 0);
}

static void ownership(void) {
    int s = open_tls(0, NULL);
    CHECK(h_sk_Close(s) == 0, "the game closes its socket while TLS holds a duplicate");
    int reused = h_sk_Socket(2, 2, 0);
    CHECK(reused == s, "the guest descriptor is reused");
    close_tls(s, 1);
    CHECK(socket_open(reused), "Destroy leaves the reused descriptor alone (its generation differs)");
    h_sk_Close(reused);
    CHECK(h_nssl_CtxCreate(g_ctx, 32) == 0 && h_nssl_CnCreate(g_conn, g_ctx) == 0, "second context and connection");
    CHECK(h_nssl_CnOption(g_conn, 0, 1) == 0, "DoNotCloseSocket before the socket is set");
    s = connected(1);
    CHECK(h_nssl_CnSock(g_conn, s) == 0 && h_nssl_CnDestroy(g_conn) == 0 && socket_open(s), "with DoNotCloseSocket, Destroy leaves the game's socket open");
    h_sk_Close(s); h_nssl_CtxDestroy(g_ctx);
    CHECK(h_nssl_CtxCreate(g_ctx, 32) == 0 && h_nssl_CnCreate(g_conn, g_ctx) == 0, "third context and connection");
    s = connected(2);
    g_game_errno = 77;
    CHECK(s >= 0 && h_nssl_CnSock(g_conn, s) == DM_SSL_BAD_SOCKET, "a connected UDP socket is refused");
    CHECK(h_nssl_CnSock(g_conn, 999) == DM_SSL_BAD_SOCKET && h_nssl_CnSock(g_conn, 3) == DM_SSL_BAD_SOCKET, "so are descriptors that are not the transport's");
    CHECK(g_game_errno == 77, "refused SetSocketDescriptor never clobbers guest errno");
    CHECK(h_nssl_CnDestroy(g_conn) == 0 && socket_open(s), "a refused socket stays the game's");
    h_sk_Close(s); h_nssl_CtxDestroy(g_ctx);
}

static void lifecycle_and_finalize(void) {
    // Connection::~Connection cleans up an un-Destroyed connection so its address can be reused
    int s = open_tls(0, "localhost");
    h_ssl_CnD1(g_conn);
    CHECK(!socket_open(s), "Connection::~Connection tears down and closes the guest socket");
    CHECK(h_nssl_CnCreate(g_conn, g_ctx) == 0, "reusing the connection address succeeds after ~Connection");
    CHECK(h_nssl_CnDestroy(g_conn) == 0 && h_ssl_CtxDestroy(g_ctx) == 0, "cleanup after ~Connection");

    // nn::ssl::Finalize releasing the last reference tears down live contexts and connections
    CHECK(h_ssl_InitCpp() == 0, "Initialize takes ref 1");
    CHECK(h_ssl_Initialize() == SSL_ALREADY_INITIALIZED, "second Initialize takes ref 2");
    s = open_tls(1, "localhost");
    CHECK(h_ssl_Finalize() == 0, "first Finalize releases ref 2 without tearing down");
    uint64_t id = 0;
    CHECK(h_ssl_CnId(g_conn, &id) == 0 && id != 0 && socket_open(s), "connection stays alive while a reference remains");
    CHECK(h_ssl_FinCpp() == 0, "last Finalize calls dm_ssl_finalize and tears down");
    CHECK(!socket_open(s), "last Finalize closes the live connection's guest socket");
    CHECK(h_ssl_CnId(g_conn, &id) == 0 && id == 0, "connection entry is gone after last Finalize");
    CHECK(h_ssl_CtxId(g_ctx, &id) == 0 && id == 0, "context entry is gone after last Finalize");
    CHECK(h_ssl_FinCpp() == SSL_NOT_INITIALIZED, "extra Finalize reports NotInitialized");
    CHECK(h_nssl_CtxCreate(g_ctx, 32) == 0 && h_ssl_CtxDestroy(g_ctx) == 0, "context address can be reused after Finalize");
}

static void tls_eof_poll_before_fin(void) {
    int s = open_tls(1, "localhost");
    CHECK(handshake(0) == 0 && greeting(), "handshake and greeting");
    CHECK(say("HALF"), "ask the server to send close_notify and hold TCP open briefly");
    char b[16]; int n = 99;
    CHECK(read_some(b, &n, sizeof b, 0) == 0 && n == 0, "close_notify while TCP stays open is orderly EOF");
    unsigned want = 1 | 4, ready = 99;
    CHECK(h_nssl_CnPoll(g_conn, &ready, &want, 20) == 0 && (ready & 1) && !(ready & 4), "Poll reports Read (not Except) on TLS EOF before TCP FIN");
    n = 99;
    CHECK(h_nssl_CnReadN(g_conn, b, &n, sizeof b) == 0 && n == 0, "subsequent Read after close_notify still reports orderly EOF");
    close_tls(s, 0);
}

static void truncated(void) {
    int s = open_tls(1, "localhost");
    CHECK(handshake(0) == 0 && greeting(), "handshake and greeting");
    CHECK(say("ABRT"), "ask the server to drop TCP without close_notify");
    char b[16]; int n = 0;
    CHECK(read_some(b, &n, sizeof b, 0) != 0 && n == 0, "a TCP end without close_notify is an error, not an end of stream");
    close_tls(s, 0);
}

static void *blocked_read(void *p) { char c; *(int *)p = h_ssl_CnRead(g_conn, &c, 1); return NULL; }
static void destroy_while_reading(void) {
    int s = open_tls(1, "localhost");
    CHECK(handshake(0) == 0 && greeting(), "handshake and greeting");
    CHECK(h_ssl_CnWrite(g_conn, "WAIT", 4) == 4, "the scalar Write returns the byte count");
    int result = 0; pthread_t t; pthread_create(&t, NULL, blocked_read, &result);
    struct timespec pause = {0, 30000000}; nanosleep(&pause, NULL);
    // Lock-free accessors must return immediately even while another thread is blocked in Read
    int got_fd = -1; uint32_t last = 99;
    CHECK(h_nssl_CnGetSock(g_conn, &got_fd) == 0 && got_fd == s, "GetSocketDescriptor succeeds while Read blocks");
    CHECK(h_ssl_CnLastErr(g_conn, &last) == 0, "GetLastError succeeds while Read blocks");
    uint64_t t0 = ms_now();
    CHECK(h_nssl_CnDestroy(g_conn) == 0, "Destroy while another thread blocks in Read");
    int reused = h_sk_Socket(2, 2, 0);
    CHECK(reused == s, "the slot is reused at once");
    pthread_join(t, NULL);
    CHECK(result == -1 && ms_now() - t0 < 1000, "the blocked Read ends with -1 within a wait slice");
    CHECK(socket_open(reused), "and does not touch the reused descriptor");
    h_sk_Close(reused); CHECK(h_nssl_CtxDestroy(g_ctx) == 0, "context destroy");
}

static void backpressure(int nonblock) {
    int s = open_tls(1, "localhost");
    CHECK(handshake(nonblock) == 0, "handshake");
    int small = 4096; CHECK(h_sk_SetSockOpt(s, 0xffff, 0x1001, &small, sizeof small) == 0, "a small TCP send buffer");
    CHECK(greeting() && say("BULK"), "the server starts reading late");
    unsigned size = 2 * 1024 * 1024, at = 0, blocked = 0; uint8_t *data = malloc(size);
    for (unsigned i = 0; i < size; i++) data[i] = (uint8_t)(i % 251);
    uint64_t deadline = ms_now() + 8000;
    while (at < size && ms_now() < deadline) {
        int n = 0; uint32_t r = h_nssl_CnWriteN(g_conn, (const char *)data + at, &n, size - at);
        if (r == DM_SSL_WOULD_BLOCK) { blocked++; if (n) break; unsigned want = 2, ready = 0; h_nssl_CnPoll(g_conn, &ready, &want, 100); }
        else if (r || n <= 0 || (unsigned)n > size - at) break;
        else at += (unsigned)n;
    }
    CHECK(at == size && (!nonblock || blocked > 0), nonblock ? "non-blocking writes resume after WouldBlock" : "blocking writes wait for the socket");
    char b[8]; int n = 0;
    CHECK(read_some(b, &n, 4, 0) == 0 && n == 4 && !memcmp(b, "GOOD", 4), "the server got every byte once, the last cached record included");
    free(data); close_tls(s, 0);
}

static void timeout(void) {
    int s = open_tls(1, "localhost");
    CHECK(handshake(0) == 0 && greeting() && say("WAIT"), "the server goes quiet");
    CHECK(h_ssl_CnTimeout(g_conn, 30) == 0, "SetIoTimeout 30 ms");
    char b[8]; int n = 0; uint64_t t0 = ms_now(); int waits = atomic_load(&g_wait_entries);
    uint32_t r = h_nssl_CnReadN(g_conn, b, &n, sizeof b);
    CHECK(r == DM_SSL_TIMEOUT && n == 0 && ms_now() - t0 >= 25 && ms_now() - t0 < 1000, "a blocking Read ends at its timeout with Horizon's Timeout result");
    CHECK(atomic_load(&g_wait_entries) > waits && atomic_load(&g_wait_depth) == 0, "it waited with the guest core released");
    close_tls(s, 0);
}

static void ids_and_validation(void) {
    uint64_t id = 7;
    CHECK(h_ssl_CtxId(g_ctx, &id) == 0 && id == 0, "a context never created has ID 0");
    CHECK(h_nssl_CtxCreate(g_ctx, 32) == 0 && h_ssl_CtxId(g_ctx, &id) == 0 && id, "a created context has an ID");
    uint64_t ctx = id;
    CHECK(h_nssl_CnCreate(g_conn, g_ctx) == 0 && h_ssl_CnId(g_conn, &id) == 0 && id && id != ctx, "a connection has its own ID");
    CHECK(h_ssl_CnCtxId(g_conn, &id) == 0 && id == ctx, "and its context's");
    CHECK(h_nssl_CnHost(g_conn, "bad\nhost", 8) != 0, "SetHostName rejects control characters");
    CHECK(h_nssl_CnDestroy(g_conn) == 0 && h_ssl_CnId(g_conn, &id) == 0 && id == 0, "a destroyed connection has ID 0 again");
    CHECK(h_nssl_CtxDestroy(g_ctx) == 0 && h_ssl_CtxId(g_ctx, &id) == 0 && id == 0, "so does a destroyed context");
    CHECK(h_nssl_CtxCreate(g_ctx, 64) != 0, "a TLS 1.3-only context fails instead of being downgraded to 1.2");
    CHECK(h_nssl_CtxCreate(g_ctx, 0x03000040u) != 0, "tagged TLS 1.3-only context still fails");
    CHECK(h_nssl_CtxCreate(g_ctx, 0x05010040u) != 0, "SDK 20.5+ tagged TLS 1.3-only context still fails");
    CHECK(h_nssl_CtxCreate(g_ctx, 0x03000000u) != 0, "API version tag without protocol flags is rejected");
    CHECK(h_nssl_CtxCreate(g_ctx, 0x05010000u) != 0, "SDK 20.5+ API version tag without protocol flags is rejected");
    CHECK(h_nssl_CtxCreate(g_ctx, 0x100u | 32u) != 0, "unknown protocol SslVersion bits are rejected");
    CHECK(h_nssl_CtxCreate(g_ctx, 0x03000101u) != 0, "tagged SslVersion with unknown protocol bit is rejected");
    CHECK(h_nssl_CtxCreate(g_ctx, 0x05010101u) != 0, "SDK 20.5+ tagged SslVersion with unknown protocol bit is rejected");
    CHECK(h_nssl_CtxCreate(g_ctx, 0x00000002u) != 0, "unknown low protocol bit is rejected");
    CHECK(h_nssl_CtxCreate(g_ctx, 0x03000001u) == 0 && h_nssl_CtxDestroy(g_ctx) == 0, "SDK 14-16 SslVersion::Auto with API version tag 3 succeeds");
    CHECK(h_nssl_CtxCreate(g_ctx, 0x05010001u) == 0 && h_nssl_CtxDestroy(g_ctx) == 0, "SDK 20.5+ SslVersion::Auto with major/minor tag (0x05010001) succeeds");
    CHECK(h_nssl_CtxCreate(g_ctx, 0x01000020u) == 0 && h_nssl_CtxDestroy(g_ctx) == 0, "tagged explicit TlsV12 succeeds");
    CHECK(h_nssl_CtxCreate(g_ctx, 0xff000001u) == 0 && h_nssl_CtxDestroy(g_ctx) == 0, "max 8-bit API major tag with Auto succeeds");
    CHECK(h_nssl_CtxCreate(g_ctx, 0xffff0001u) == 0 && h_nssl_CtxDestroy(g_ctx) == 0, "max 16-bit API version tag with Auto succeeds");
}

static int offline_checks(const char *label, int lan, NSData *client_pki) {
    if (lan) setenv("DM_NETWORK", "lan", 1);
    else unsetenv("DM_NETWORK");
    CHECK(lan ? (dm_net_enabled() && !dm_net_online_enabled()) : !dm_net_enabled(), lan ? "DM_NETWORK=lan keeps TLS offline" : "no DM_NETWORK: offline");
    uint64_t id = 7; uint32_t r = 7; int n = 7; char b[4];
    CHECK(h_ssl_Initialize() == RES_OK, "initialize the local SSL service");
    CHECK(h_ssl_CtxCreate(g_ctx, 32) == RES_OK, "create a context without network access");
    uint64_t cpp_id = 0;
    CHECK(h_ssl_CtxId(g_ctx, &cpp_id) == RES_OK && cpp_id && h_nssl_CtxId(g_ctx, &id) == RES_OK && id == cpp_id, "both interfaces report the same live context ID");
    uint64_t pki = 0;
    CHECK(h_ssl_ImpSrv(g_ctx, &pki, g_ca_pem.bytes, (unsigned)g_ca_pem.length, 1) == RES_OK && pki, "register a valid CA locally");
    CHECK(h_ssl_CtxRemovePki(g_ctx, pki) == RES_OK, "remove the certificate registration");
    CHECK(h_ssl_CtxRemovePki(g_ctx, pki) == RES_FAIL, "the removed certificate ID is invalid");
    id = 7; CHECK(h_ssl_ImpSrv(g_ctx, &id, "x", 1, 1) == RES_FAIL && id == 0, "reject malformed certificates");
    const char *password = "nxnative-test";
    unsigned client_size = (unsigned)client_pki.length, password_size = (unsigned)strlen(password);
    id = 7; CHECK(h_ssl_ImpCli(g_ctx, &id, client_pki.bytes, "wrong", client_size, 5) == RES_FAIL && id == 0, "reject a wrong PKCS#12 password");
    uint64_t client_id = 0;
    CHECK(h_ssl_ImpCli(g_ctx, &client_id, client_pki.bytes, password, client_size, password_size) == RES_OK && client_id, "register a client identity in memory");
    CHECK(h_ssl_ImpCli(g_ctx, &id, client_pki.bytes, password, client_size, password_size) == RES_FAIL && id == 0, "a context holds one client identity");
    CHECK(h_ssl_CtxRemovePki(g_ctx, client_id) == RES_OK, "remove the client identity");
    CHECK(h_ssl_CtxRemovePki(g_ctx, client_id) == RES_FAIL, "the removed client identity ID is invalid");
    CHECK(h_ssl_ImpCli(g_ctx, NULL, client_pki.bytes, password, client_size, password_size) == RES_OK, "a client identity has an optional output ID");
    CHECK(h_ssl_CnCreate(g_conn, g_ctx) == RES_FAIL && h_nssl_CnCreate(g_conn, g_ctx) == RES_FAIL, "Connection::Create fails, as before");
    CHECK(h_ssl_CnRead(g_conn, b, 4) == -1 && h_ssl_CnWrite(g_conn, b, 4) == -1, "the scalar Read / Write return -1, as before");
    CHECK(h_ssl_CnLastErr(g_conn, &r) == RES_FAIL && r == RES_FAIL, "GetLastError writes and returns the cut result, as before");
    CHECK(h_ssl_CnPeek(g_conn, b, &n, 4) == RES_FAIL && n == 0, "Peek fails with 0 bytes, as before");
    r = 7; CHECK(h_nssl_CnVerifyErr(g_conn, &r) == RES_FAIL && r == 7, "the C interface fails without writing, as before");
    CHECK(h_nssl_CnSock(g_conn, 64) == RES_FAIL && h_nssl_CnHandshake(g_conn) == RES_FAIL, "SetSocketDescriptor / DoHandshake fail");
    CHECK(h_ssl_CtxDestroy(g_ctx) == RES_OK && h_nssl_CtxCreate(g_ctx, 32) == RES_OK && h_nssl_CtxDestroy(g_ctx) == RES_OK, "destroy and recreate through either interface");
    CHECK(h_ssl_CtxPrivCreate(g_ctx, 32) == RES_OK, "the private Create uses the same backend");
    h_ssl_CtxD1(g_ctx);
    CHECK(h_ssl_CtxId(g_ctx, &id) == RES_OK && id == 0 && h_ssl_CtxCreate(g_ctx, 32) == RES_OK, "destruction clears the context and the address can be reused");
    CHECK(h_ssl_Finalize() == RES_OK && h_nssl_CtxId(g_ctx, &id) == RES_OK && id == 0, "the last Finalize clears live contexts offline");
    printf("t_ssl %s: %d checks, %d failed\n", label, checks, failed);
    return failed != 0;
}

int main(int argc, char **argv) { @autoreleasepool {
    if (argc != 3 && argc != 4) { fprintf(stderr, "usage: t_ssl <ca.pem> <port> | t_ssl <ca.pem> <offline|lan> <client.p12>\n"); return 2; }
    NSString *ca_path = [NSString stringWithUTF8String:argv[1]];
    if (!ca_path) return 2;
    g_ca_pem = [NSData dataWithContentsOfFile:ca_path];
    if (!g_ca_pem.length) return 2;
    if (argc == 4) {
        NSString *client_path = [NSString stringWithUTF8String:argv[3]];
        NSData *client_pki = client_path ? [NSData dataWithContentsOfFile:client_path] : nil;
        bool lan = !strcmp(argv[2], "lan");
        if (!client_pki.length || (!lan && strcmp(argv[2], "offline"))) return 2;
        return offline_checks(argv[2], lan, client_pki);
    }
    g_port = (unsigned)strtoul(argv[2], NULL, 10);
    if (!g_port) return 2;
    setenv("DM_NETWORK", "online", 1);
    CHECK(dm_net_online_enabled(), "DM_NETWORK=online");
    ids_and_validation();
    trusted();
    client_close_notify();
    ip_literal_san();
    session_resumption();
    rejected(0, "localhost", "the test CA is not trusted without ImportServerPki (system roots only)");
    rejected(1, "wrong.invalid", "a trusted chain with the wrong name is rejected");
    ownership();
    lifecycle_and_finalize();
    tls_eof_poll_before_fin();
    truncated();
    destroy_while_reading();
    backpressure(1);
    backpressure(0);
    timeout();
    CHECK(atomic_load(&g_wait_entries) > 0 && atomic_load(&g_wait_depth) == 0, "blocking waits released the guest core and balanced");
    printf("t_ssl: %d checks, %d failed\n", checks, failed);
    return failed != 0;
} }
