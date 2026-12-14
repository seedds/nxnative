// Network-mode name resolution (hle_net_resolve.c) across DM_NET_OFF, DM_NET_LAN, and DM_NET_ONLINE on a synthetic DNSService: no DNS traffic.
// The three DNSService calls are replaced; replies run on the resolver's serial queue as the system delivers them. Covers offline/LAN gating
// (no resolver queue created, literals allowed in LAN mode), numeric answers without a query, batched answers, negative and failed lookups,
// timeout, cancellation, Horizon AddrInfo/SDK 4/C layouts and hostent, and concurrent out-of-order lookups.
#include <dispatch/dispatch.h>
#include <dns_sd.h>
#include <assert.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

struct _DNSServiceRef_t { DNSServiceGetAddrInfoReply callback; void *context; dispatch_queue_t queue; char name[256]; _Atomic int closed; };
static DNSServiceErrorType fake_start(DNSServiceRef *, DNSServiceFlags, uint32_t, DNSServiceProtocol, const char *, DNSServiceGetAddrInfoReply, void *);
static DNSServiceErrorType fake_queue(DNSServiceRef, dispatch_queue_t);
static void fake_deallocate(DNSServiceRef);
#define DNSServiceGetAddrInfo fake_start
#define DNSServiceSetDispatchQueue fake_queue
#define DNSServiceRefDeallocate fake_deallocate
#include "../hle_net_resolve.c"
#undef DNSServiceGetAddrInfo
#undef DNSServiceSetDispatchQueue
#undef DNSServiceRefDeallocate

static int checks, failed;
#define CHECK(c, what) do { checks++; if (!(c)) { failed++; fprintf(stderr, "FAIL %s:%d %s\n", __FILE__, __LINE__, what); } } while (0)

// ---------- host services the resolver calls ----------
static dm_net_mode_t g_test_mode = DM_NET_OFF;
dm_net_mode_t dm_net_mode(void) { return g_test_mode; }
int dm_net_enabled(void) { return g_test_mode != DM_NET_OFF; }

static __thread int t_errno;
void dm_sk_set_errno(int error) { t_errno = error; }
static _Atomic int g_wait_depth, g_wait_entries;
void dm_thread_native_wait(int entering) {
    if (entering) { atomic_fetch_add(&g_wait_depth, 1); atomic_fetch_add(&g_wait_entries, 1); }
    else assert(atomic_fetch_sub(&g_wait_depth, 1) > 0);
}
static int g_sdk4_import = 0, g_modern_import = 1;
void *guest_sym(const char *name) {
    if (!strcmp(name, "_ZN2nn6socket11GetAddrInfoEPKcS2_PK8addrinfoPPS3_")) return g_sdk4_import ? (void *)1 : NULL;
    if (!strcmp(name, "_ZN2nn6socket11GetAddrInfoEPKcS2_PKNS0_8AddrInfoEPPS3_")) return g_modern_import ? (void *)1 : NULL;
    return NULL;
}

// ---------- the synthetic DNSService ----------
static pthread_mutex_t g_fake_lock = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t g_fake_changed = PTHREAD_COND_INITIALIZER;
static DNSServiceRef g_started[64];
static unsigned g_start_count, g_deallocations;
static DNSServiceErrorType g_start_error;
static DNSServiceErrorType fake_start(DNSServiceRef *out, DNSServiceFlags flags, uint32_t index, DNSServiceProtocol protocol, const char *name,
                                      DNSServiceGetAddrInfoReply callback, void *context) {
    assert(flags == kDNSServiceFlagsTimeout && index == 0 && protocol == kDNSServiceProtocol_IPv4 && name && callback);
    if (g_start_error) { *out = (DNSServiceRef)(uintptr_t)1; return g_start_error; }   // the output is not the caller's on an error
    DNSServiceRef s = calloc(1, sizeof *s); assert(s);
    s->callback = callback; s->context = context; snprintf(s->name, sizeof s->name, "%s", name); *out = s;
    return 0;
}
// A query counts as started once it has its queue, the point from which the system can answer it
static DNSServiceErrorType fake_queue(DNSServiceRef s, dispatch_queue_t queue) {
    pthread_mutex_lock(&g_fake_lock); s->queue = queue; assert(g_start_count < 64); g_started[g_start_count++] = s; pthread_cond_broadcast(&g_fake_changed); pthread_mutex_unlock(&g_fake_lock);
    return 0;
}
static void fake_deallocate(DNSServiceRef s) {
    assert(!atomic_exchange(&s->closed, 1));   // once
    pthread_mutex_lock(&g_fake_lock); g_deallocations++; pthread_mutex_unlock(&g_fake_lock);
}
static DNSServiceRef wait_started(unsigned n) {   // the n-th query (1-based) once it exists
    struct timespec until; clock_gettime(CLOCK_REALTIME, &until); until.tv_sec += 5;
    pthread_mutex_lock(&g_fake_lock);
    while (g_start_count < n) if (pthread_cond_timedwait(&g_fake_changed, &g_fake_lock, &until)) break;
    DNSServiceRef s = g_start_count >= n ? g_started[n - 1] : NULL;
    pthread_mutex_unlock(&g_fake_lock);
    return s;
}
static unsigned started_count(void) { pthread_mutex_lock(&g_fake_lock); unsigned n = g_start_count; pthread_mutex_unlock(&g_fake_lock); return n; }
static unsigned deallocation_count(void) { pthread_mutex_lock(&g_fake_lock); unsigned n = g_deallocations; pthread_mutex_unlock(&g_fake_lock); return n; }
static DNSServiceRef started_at(unsigned i) { pthread_mutex_lock(&g_fake_lock); DNSServiceRef s = g_started[i]; pthread_mutex_unlock(&g_fake_lock); return s; }
static void wait_waiting(int n) {   // until n lookups wait with the guest core released
    for (int i = 0; i < 5000 && atomic_load(&g_wait_depth) < n; i++) { struct timespec ms = {0, 1000000}; nanosleep(&ms, NULL); }
}
typedef struct { DNSServiceRef s; DNSServiceFlags flags; DNSServiceErrorType error; uint32_t address; } reply_arg;
static void reply_now(void *p) {
    reply_arg *r = p; struct sockaddr_in a = {.sin_len = sizeof a, .sin_family = AF_INET, .sin_addr.s_addr = r->address};
    if (!atomic_load(&r->s->closed)) r->s->callback(r->s, r->flags, 0, r->error, r->s->name, r->error ? NULL : (struct sockaddr *)&a, 60, r->s->context);
    free(r);
}
static void reply(DNSServiceRef s, DNSServiceFlags flags, DNSServiceErrorType error, uint32_t address_host_order) {   // delivered on the resolver's queue
    reply_arg *r = malloc(sizeof *r); assert(r); *r = (reply_arg){s, flags, error, htonl(address_host_order)};
    dispatch_sync_f(s->queue, r, reply_now);
}

static uint32_t entry_address(const nx_hostent *h, int i) { uint32_t v; memcpy(&v, h->addresses[i], 4); return ntohl(v); }
// The entry is the looking-up thread's own (valid until its next call or its exit, as on Horizon), so that thread copies what the checks read
typedef struct { const char *name; uint32_t id; int found, error, count; uint32_t address[4]; } lookup_arg;
static void *lookup(void *p) {
    lookup_arg *a = p; t_errno = 0;
    nx_hostent *h = dm_net_gethostbyname(a->name, a->id);
    a->error = t_errno; a->found = h != NULL;
    if (h) { while (a->count < 4 && h->addresses[a->count]) { a->address[a->count] = entry_address(h, a->count); a->count++; } }
    return NULL;
}
typedef struct { const char *host; int code; void *res; } gai_arg;
static void *gai(void *p) { gai_arg *g = p; g->code = dm_net_getaddrinfo(g->host, "53", NULL, &g->res, DM_NET_AI_MODERN); return NULL; }

int main(void) {
    void *res = NULL;
    // Offline mode: numeric host entries work without a resolver queue
    g_test_mode = DM_NET_OFF;
    t_errno = 0; CHECK(dm_net_request_cancel_handle() == 0 && t_errno == NX_ENETDOWN_OFFLINE, "offline RequestCancelHandle returns 0 with ENETDOWN");
    t_errno = 0; CHECK(dm_net_cancel(0) == -1 && t_errno == NX_ENETDOWN_OFFLINE, "offline Cancel(0) returns -1 with ENETDOWN (never EINVAL)");
    t_errno = 0; CHECK(dm_net_cancel(1) == -1 && t_errno == NX_ENETDOWN_OFFLINE, "offline Cancel(1) returns -1 with ENETDOWN");
    nx_hostent *h = dm_net_gethostbyname("0.0.0.0", 0);
    CHECK(h && h->addresses[0] && entry_address(h, 0) == 0 && !h->addresses[1], "offline wildcard address for bind");
    h = dm_net_gethostbyname("127.0.0.1", 0);
    CHECK(h && entry_address(h, 0) == 0x7f000001, "offline loopback address");
    t_errno = 0; CHECK(!dm_net_gethostbyname("example.test", 0) && t_errno == NX_ENETDOWN_OFFLINE, "offline hostname fails with ENETDOWN");
    CHECK(dm_net_getaddrinfo("127.0.0.1", NULL, NULL, &res, DM_NET_AI_MODERN) == NX_EAI_FAIL && !res, "offline GetAddrInfo fails with EAI_FAIL");
    CHECK(g_res_queue == NULL && g_start_count == 0, "offline creates no resolver queue or DNS query");

    // LAN mode: numeric literals and null-host queries resolve locally; external hostnames and cancel handles fail without creating a queue
    g_test_mode = DM_NET_LAN;
    h = dm_net_gethostbyname("192.168.1.20", 0);
    CHECK(h && entry_address(h, 0) == 0xc0a80114, "LAN numeric hostent");
    CHECK(dm_net_getaddrinfo("192.168.1.20", "8080", NULL, &res, DM_NET_AI_MODERN) == 0 && res, "LAN numeric GetAddrInfo");
    dm_net_freeaddrinfo(res);
    CHECK(dm_net_getaddrinfo(NULL, "443", NULL, &res, DM_NET_AI_MODERN) == 0 && res, "LAN null-host GetAddrInfo");
    dm_net_freeaddrinfo(res);
    t_errno = 0; CHECK(!dm_net_gethostbyname("example.test", 0) && t_errno == NX_ENETDOWN, "LAN rejects external hostname lookup with ENETDOWN 100");
    CHECK(dm_net_getaddrinfo("example.test", "53", NULL, &res, DM_NET_AI_MODERN) == NX_EAI_FAIL && !res, "LAN rejects external GetAddrInfo with EAI_FAIL");
    t_errno = 0; CHECK(dm_net_request_cancel_handle() == 0 && t_errno == NX_ENETDOWN, "LAN RequestCancelHandle fails with ENETDOWN 100");
    t_errno = 0; CHECK(dm_net_cancel(1) == -1 && t_errno == NX_ENETDOWN, "LAN Cancel fails with ENETDOWN 100");
    CHECK(g_res_queue == NULL && g_start_count == 0, "LAN creates no resolver queue or DNS query");

    // Online mode: numeric address answers without a query, in Horizon's hostent
    g_test_mode = DM_NET_ONLINE;
    h = dm_net_gethostbyname("192.168.1.20", 0);
    CHECK(h && h->family == 2 && h->length == 4 && entry_address(h, 0) == 0xc0a80114 && !h->addresses[1] && !strcmp(h->name, "192.168.1.20") && !h->aliases[0], "numeric hostent");
    CHECK(g_start_count == 0 && g_wait_entries == 0, "a numeric address starts no query and no wait");

    // A name: the answers of one batch, the guest core released while waiting
    lookup_arg a = {"example.test", 0}; pthread_t t; pthread_create(&t, NULL, lookup, &a);
    DNSServiceRef s = wait_started(1);
    CHECK(s && !strcmp(s->name, "example.test"), "a name starts one IPv4 query with the system's timeout");
    wait_waiting(1);
    reply(s, kDNSServiceFlagsAdd | kDNSServiceFlagsMoreComing, 0, 0x0a000001);
    reply(s, kDNSServiceFlagsAdd | kDNSServiceFlagsMoreComing, 0, 0x0a000001);   // a repeated answer is kept once
    reply(s, kDNSServiceFlagsAdd, 0, 0x0a000002);
    pthread_join(t, NULL);
    CHECK(a.found && a.count == 2 && a.address[0] == 0x0a000001 && a.address[1] == 0x0a000002, "the batch's two addresses");
    CHECK(deallocation_count() == 1 && g_wait_entries == 1 && g_wait_depth == 0, "the query is deallocated once and the wait balances");

    // A negative answer fails and leaves the errno as it was; a timeout is ETIMEDOUT
    a = (lookup_arg){"missing.test", 0}; pthread_create(&t, NULL, lookup, &a);
    reply(wait_started(2), 0, kDNSServiceErr_NoSuchRecord, 0); pthread_join(t, NULL);
    CHECK(!a.found && a.error == 0, "no such record: NULL, errno untouched");
    a = (lookup_arg){"slow.test", 0}; pthread_create(&t, NULL, lookup, &a);
    reply(wait_started(3), 0, kDNSServiceErr_Timeout, 0); pthread_join(t, NULL);
    CHECK(!a.found && a.error == NX_ETIMEDOUT, "the system's timeout: ETIMEDOUT 110");
    g_start_error = kDNSServiceErr_ServiceNotRunning; t_errno = 0;
    CHECK(!dm_net_gethostbyname("down.test", 0) && t_errno == NX_ENETDOWN, "no DNS service: ENETDOWN");
    g_start_error = 0;

    // Cancellation: IDs are nonzero and distinct; Cancel ends the lookup that uses one with ECANCELED, and not another
    uint32_t id1 = dm_net_request_cancel_handle(), id2 = dm_net_request_cancel_handle();
    CHECK(id1 && id2 && id1 != id2, "cancel IDs are nonzero and distinct");
    t_errno = 0; CHECK(dm_net_cancel(0) == 0 && t_errno == NX_EINVAL, "Cancel(0): EINVAL, returns 0");
    CHECK(dm_net_cancel(id1) == 0, "Cancel of an ID no lookup uses");
    lookup_arg c1 = {"cancel.test", id1}, c2 = {"keep.test", id2}; pthread_t t1, t2;
    pthread_create(&t1, NULL, lookup, &c1); DNSServiceRef s1 = wait_started(4);
    pthread_create(&t2, NULL, lookup, &c2); DNSServiceRef s2 = wait_started(5);
    CHECK(s1 && s2, "both lookups started");
    CHECK(dm_net_cancel(id1) == 0, "Cancel of a running lookup"); pthread_join(t1, NULL);
    CHECK(!c1.found && c1.error == NX_ECANCELED && atomic_load(&s1->closed), "the cancelled lookup: NULL, ECANCELED 125, its query deallocated");
    reply(s2, kDNSServiceFlagsAdd, 0, 0x0a000003); pthread_join(t2, NULL);
    CHECK(c2.found && c2.address[0] == 0x0a000003, "the other lookup is not cancelled");
    reply(s1, kDNSServiceFlagsAdd, 0, 0x0a000009);   // a late answer to the cancelled query is not delivered (closed) and changes nothing
    CHECK(deallocation_count() == 5 && g_wait_depth == 0, "every query deallocated once");

    // Concurrent lookups answered in reverse order
    enum { N = 8 }; lookup_arg many[N]; pthread_t th[N]; char names[N][16];
    unsigned first = started_count() + 1;
    for (int i = 0; i < N; i++) { snprintf(names[i], sizeof names[i], "host%d.test", i); many[i] = (lookup_arg){names[i], 0}; }
    for (int i = 0; i < N; i++) pthread_create(&th[i], NULL, lookup, &many[i]);
    wait_started(first + N - 1);
    for (int i = N - 1; i >= 0; i--) { DNSServiceRef q = started_at(first - 1 + i); reply(q, kDNSServiceFlagsAdd, 0, 0x0b000000u + (uint32_t)(q->name[4] - '0')); }
    int all = 1;
    for (int i = 0; i < N; i++) { pthread_join(th[i], NULL); all &= many[i].found && many[i].address[0] == 0x0b000000u + (uint32_t)i; }
    CHECK(all, "each concurrent lookup gets its own answer");

    // GetAddrInfo: Horizon's AddrInfo, one stream and one datagram answer per address when no type is asked
    nx_addrinfo hints = {.family = 2}; res = NULL;
    CHECK(dm_net_getaddrinfo("10.1.2.3", "8080", &hints, &res, DM_NET_AI_MODERN) == 0 && res, "numeric GetAddrInfo");
    nx_addrinfo *ai = res, *ai2 = ai ? ai->next : NULL;
    nx_addr *ad = ai ? ai->addr : NULL;
    CHECK(ai && ai2 && !ai2->next && ai->type == 1 && ai->protocol == 6 && ai2->type == 2 && ai2->protocol == 17, "a stream and a datagram answer");
    CHECK(ad && ad->len == 16 && ad->family == 2 && ntohs(ad->port) == 8080 && ntohl(ad->address) == 0x0a010203 && ai->addrlen == 16 && !ai->canonname, "the answer's sockaddr");
    dm_net_freeaddrinfo(res); dm_net_freeaddrinfo(res);   // a second free of the same answer is ignored
    hints = (nx_addrinfo){.family = 2, .type = 2, .flags = NX_AI_CANONNAME}; res = NULL;
    CHECK(dm_net_getaddrinfo("10.1.2.3", NULL, &hints, &res, DM_NET_AI_SDK4) == 0, "SDK 4 GetAddrInfo");
    nx_addrinfo_sdk4 *old = res;
    CHECK(old && !old->next && old->type == 2 && old->canonname && !strcmp(old->canonname, "10.1.2.3") && ntohl(((nx_addr *)old->addr)->address) == 0x0a010203,
          "SDK 4 layout: canonname before addr");
    dm_net_freeaddrinfo(res);
    hints = (nx_addrinfo){.flags = NX_AI_PASSIVE, .type = 1}; res = NULL;
    CHECK(dm_net_getaddrinfo(NULL, "443", &hints, &res, DM_NET_AI_MODERN) == 0 && res && ((nx_addr *)((nx_addrinfo *)res)->addr)->address == 0, "passive with no host: 0.0.0.0");
    dm_net_freeaddrinfo(res);
    hints = (nx_addrinfo){.type = 1}; res = NULL;
    CHECK(dm_net_getaddrinfo(NULL, "http", &hints, &res, DM_NET_AI_MODERN) == 0 && res, "a service name");
    nx_addr *lo = res ? ((nx_addrinfo *)res)->addr : NULL;
    CHECK(lo && ntohl(lo->address) == 0x7f000001 && ntohs(lo->port) == 80, "no host: loopback; http is port 80");
    dm_net_freeaddrinfo(res);
    int dummy; dm_net_freeaddrinfo(&dummy);   // not an answer of the host's: ignored
    unsigned before = started_count();
    hints = (nx_addrinfo){.flags = NX_AI_NUMERICHOST};
    CHECK(dm_net_getaddrinfo("name.test", NULL, &hints, &res, DM_NET_AI_MODERN) == NX_EAI_NONAME && !res && started_count() == before, "NUMERICHOST with a name: EAI_NONAME, no query");
    hints = (nx_addrinfo){.flags = NX_AI_NUMERICSERV};
    CHECK(dm_net_getaddrinfo("1.2.3.4", "http", &hints, &res, DM_NET_AI_MODERN) == NX_EAI_NONAME, "NUMERICSERV with a name: EAI_NONAME");
    hints = (nx_addrinfo){.family = 10};
    CHECK(dm_net_getaddrinfo("1.2.3.4", NULL, &hints, &res, DM_NET_AI_MODERN) == NX_EAI_FAMILY, "IPv6: EAI_FAMILY");
    hints = (nx_addrinfo){.type = 1, .protocol = 17};
    CHECK(dm_net_getaddrinfo("1.2.3.4", NULL, &hints, &res, DM_NET_AI_MODERN) == NX_EAI_SOCKTYPE, "stream over UDP: EAI_SOCKTYPE");
    CHECK(dm_net_getaddrinfo(NULL, NULL, NULL, &res, DM_NET_AI_MODERN) == NX_EAI_NONAME, "no host and no service: EAI_NONAME");
    CHECK(dm_net_getaddrinfo("1.2.3.4", NULL, NULL, NULL, DM_NET_AI_MODERN) == NX_EAI_SYSTEM, "no result pointer: EAI_SYSTEM");

    // A name through DNS, and its failures as AiErrno
    unsigned next = started_count() + 1;
    gai_arg g = {"dns.test", -1, NULL};
    pthread_create(&t, NULL, gai, &g); s = wait_started(next);
    reply(s, kDNSServiceFlagsAdd, 0, 0x0c000001); pthread_join(t, NULL);
    CHECK(g.code == 0 && g.res && ntohl(((nx_addr *)((nx_addrinfo *)g.res)->addr)->address) == 0x0c000001, "GetAddrInfo through DNS");
    dm_net_freeaddrinfo(g.res);
    next = started_count() + 1; g = (gai_arg){"nx.test", -1, NULL}; pthread_create(&t, NULL, gai, &g);
    reply(wait_started(next), 0, kDNSServiceErr_NoSuchName, 0); pthread_join(t, NULL);
    CHECK(g.code == NX_EAI_NONAME && !g.res, "no such name: EAI_NONAME");
    next = started_count() + 1; g = (gai_arg){"late.test", -1, NULL}; pthread_create(&t, NULL, gai, &g);
    reply(wait_started(next), 0, kDNSServiceErr_Timeout, 0); pthread_join(t, NULL);
    CHECK(g.code == NX_EAI_AGAIN, "a timeout: EAI_AGAIN");

    // The C interface takes the plain-addrinfo (SDK 4) layout whenever the game imports that overload, the AddrInfo one when it imports only that, and fails with neither
    hints = (nx_addrinfo){.type = 2, .flags = NX_AI_CANONNAME}; res = NULL;
    g_sdk4_import = 1; g_modern_import = 0;
    CHECK(dm_net_getaddrinfo("10.0.0.7", NULL, &hints, &res, DM_NET_AI_C) == 0 && res && ((nx_addrinfo_sdk4 *)res)->canonname && !strcmp(((nx_addrinfo_sdk4 *)res)->canonname, "10.0.0.7"),
          "C interface of an SDK 4 game: SDK 4 layout");
    dm_net_freeaddrinfo(res);
    g_sdk4_import = 1; g_modern_import = 1;
    CHECK(dm_net_getaddrinfo("10.0.0.7", NULL, &hints, &res, DM_NET_AI_C) == 0 && res && ((nx_addrinfo_sdk4 *)res)->canonname && !strcmp(((nx_addrinfo_sdk4 *)res)->canonname, "10.0.0.7"),
          "both imported (Super Mario Bros. Wonder 1.2.1): the C interface's own plain addrinfo layout");
    dm_net_freeaddrinfo(res);
    g_sdk4_import = 0; g_modern_import = 1;
    CHECK(dm_net_getaddrinfo("10.0.0.7", NULL, &hints, &res, DM_NET_AI_C) == 0 && res && ((nx_addrinfo *)res)->canonname && !strcmp(((nx_addrinfo *)res)->canonname, "10.0.0.7"),
          "only the AddrInfo overload imported: AddrInfo layout");
    dm_net_freeaddrinfo(res);
    g_sdk4_import = 0; g_modern_import = 0;
    CHECK(dm_net_getaddrinfo("10.0.0.7", NULL, &hints, &res, DM_NET_AI_C) == NX_EAI_FAIL && !res, "neither imported: EAI_FAIL rather than a guessed layout");
    g_sdk4_import = 0; g_modern_import = 1;
    CHECK(!strcmp(dm_net_gai_strerror(NX_EAI_NONAME), "hostname nor servname provided, or not known"), "GAIStrError text");

    CHECK(g_wait_depth == 0, "every wait balanced");
    printf("t_net_resolve: %d checks, %d failed\n", checks, failed);
    return failed != 0;
}
