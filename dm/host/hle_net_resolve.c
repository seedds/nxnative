// Network-mode name resolution (net_socket.h): the guest's GetAddrInfo / GetHostByName on the system's DNS, IPv4 only.
// Off by default: with DM_NETWORK off, hle_net.c and hle_offline.c keep their offline answers (EAI_FAIL, NULL with ENETDOWN) and never enter here.
// With DM_NETWORK=lan, numeric IPv4 literals and null-host passive/loopback queries resolve without external DNS traffic; hostnames fail with EAI_FAIL / ENETDOWN.
// With DM_NETWORK=online, non-numeric hostnames run one IPv4 DNSServiceGetAddrInfo query (kDNSServiceFlagsTimeout: the system's own finite deadline) created, run, and
// deallocated on one serial queue so the SDK's cancellable GetHostByName (RequestCancelHandle / Cancel) can retire it while the caller releases its guest core
// (dm_thread_native_wait). Guest structures are copied field by field: Horizon's AddrInfo puts addr before canonname; SDK 4's plain addrinfo puts canonname first
// (Mario Kart 8 Deluxe 3.0.5's DNSSerializer at sdk+0xafa94); hostent is {name, aliases, s32 family, s32 length, addresses}.
#include "hle.h"
#include "online.h"
#include "hle_net.h"
#include "net_socket.h"
#include <arpa/inet.h>
#include <dispatch/dispatch.h>
#include <dns_sd.h>
#include <netdb.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

// Horizon's AiErrno (FreeBSD's numbers) and the Linux errno numbers the resolver reports
enum { NX_EAI_AGAIN = 2, NX_EAI_BADFLAGS = 3, NX_EAI_FAIL = 4, NX_EAI_FAMILY = 5, NX_EAI_MEMORY = 6, NX_EAI_NONAME = 8, NX_EAI_SERVICE = 9, NX_EAI_SOCKTYPE = 10,
       NX_EAI_SYSTEM = 11, NX_EAI_PROTOCOL = 13 };
enum { NX_EIO = 5, NX_EAGAIN = 11, NX_ENOMEM = 12, NX_EACCES = 13, NX_EFAULT = 14, NX_EINVAL = 22, NX_EOVERFLOW = 75, NX_EOPNOTSUPP = 95,
       NX_ENETDOWN = 100, NX_ENETDOWN_OFFLINE = 50, NX_ETIMEDOUT = 110, NX_ECANCELED = 125 };
enum { NX_AI_PASSIVE = 1, NX_AI_CANONNAME = 2, NX_AI_NUMERICHOST = 4, NX_AI_NUMERICSERV = 8, NX_AI_ADDRCONFIG = 0x400 };
enum { RES_ADDRESSES = 64, RES_JOBS = 64, RES_NO_ADDRESS = -1 };

typedef struct { uint8_t len, family; uint16_t port; uint32_t address; uint8_t zero[8]; } nx_addr;
typedef struct { int32_t flags, family, type, protocol; uint32_t addrlen, pad; void *addr; char *canonname; void *next; } nx_addrinfo;          // nn::socket::AddrInfo
typedef struct { int32_t flags, family, type, protocol; uint32_t addrlen, pad; char *canonname; void *addr; void *next; } nx_addrinfo_sdk4;     // SDK 4's addrinfo
typedef struct { char *name; char **aliases; int32_t family, length; char **addresses; } nx_hostent;
_Static_assert(sizeof(nx_addr) == 16, "Horizon sockaddr_in");
_Static_assert(sizeof(nx_addrinfo) == 48 && offsetof(nx_addrinfo, addr) == 24 && offsetof(nx_addrinfo, next) == 40, "Horizon AddrInfo");
_Static_assert(sizeof(nx_addrinfo_sdk4) == 48 && offsetof(nx_addrinfo_sdk4, addr) == 32, "SDK 4 addrinfo");
_Static_assert(sizeof(nx_hostent) == 32 && offsetof(nx_hostent, addresses) == 24, "Horizon hostent");

// ---------- the query: one job per lookup ----------
// The job lives until the waiting caller and the queue have both let go of it. Only the queue touches the service reference and the answers before `done`; the caller reads
// them after `done`, under the job's mutex. A cancel ID is not a socket and occupies nothing until a lookup with it starts.
typedef struct res_job {
    pthread_mutex_t lock;
    pthread_cond_t changed;
    _Atomic unsigned references;
    uint32_t id, addresses[RES_ADDRESSES];
    size_t count;
    int done, error, finished;
    DNSServiceRef service;
    char name[NI_MAXHOST];
} res_job;
static pthread_mutex_t g_res_lock = PTHREAD_MUTEX_INITIALIZER;
static res_job *g_res_jobs[RES_JOBS];
static _Atomic uint64_t g_res_next_id = 1;
static pthread_once_t g_res_once = PTHREAD_ONCE_INIT;
static dispatch_queue_t g_res_queue;
__attribute__((weak)) void dm_end_on(int stage, const char *what, void (*fn)(void)) { (void)stage; (void)what; (void)fn; }   // hle_dormant.c; the net tests link this file alone
static void res_wake(void);
static void res_end(void);
static void res_queue_init(void) {
    g_res_queue = dispatch_queue_create("org.nxnative.resolver", DISPATCH_QUEUE_SERIAL);
    if (g_res_queue) { dm_end_on(DM_END_WAKE, "the name resolver", res_wake); dm_end_on(DM_END_STOP, "the name resolver", res_end); }
}
static dispatch_queue_t res_queue(void) { pthread_once(&g_res_once, res_queue_init); return g_res_queue; }

static void res_release(res_job *job) {
    if (atomic_fetch_sub(&job->references, 1) == 1) { pthread_cond_destroy(&job->changed); pthread_mutex_destroy(&job->lock); free(job); }
}
static void res_finish(res_job *job, int error) {   // on the queue
    if (job->finished) return;
    job->finished = 1;
    if (job->service) { DNSServiceRefDeallocate(job->service); job->service = NULL; }
    pthread_mutex_lock(&g_res_lock);
    for (unsigned i = 0; i < RES_JOBS; i++) if (g_res_jobs[i] == job) { g_res_jobs[i] = NULL; break; }
    pthread_mutex_unlock(&g_res_lock);
    pthread_mutex_lock(&job->lock); job->error = error; job->done = 1; pthread_cond_broadcast(&job->changed); pthread_mutex_unlock(&job->lock);
    res_release(job);   // the queue's reference
}
static int res_error(DNSServiceErrorType error) {
    switch (error) {
        case kDNSServiceErr_NoSuchRecord: case kDNSServiceErr_NoSuchName: return RES_NO_ADDRESS;   // a negative answer, not a system error
        case kDNSServiceErr_NoMemory: return NX_ENOMEM;
        case kDNSServiceErr_BadParam: case kDNSServiceErr_BadFlags: return NX_EINVAL;
        case kDNSServiceErr_Unsupported: return NX_EOPNOTSUPP;
        case kDNSServiceErr_ServiceNotRunning: return NX_ENETDOWN;
        case kDNSServiceErr_Timeout: return NX_ETIMEDOUT;
        case kDNSServiceErr_PolicyDenied: case kDNSServiceErr_NotPermitted: return NX_EACCES;
        default: return NX_EIO;
    }
}
static void res_reply(DNSServiceRef service, DNSServiceFlags flags, uint32_t interface, DNSServiceErrorType error, const char *name, const struct sockaddr *address,
                      uint32_t ttl, void *context) {
    (void)service; (void)interface; (void)name; (void)ttl;
    res_job *job = context;
    if (job->finished) return;
    if (error) { res_finish(job, res_error(error)); return; }
    if (!address || address->sa_family != AF_INET || address->sa_len < sizeof(struct sockaddr_in)) { res_finish(job, NX_EINVAL); return; }
    uint32_t value = ((const struct sockaddr_in *)address)->sin_addr.s_addr;
    size_t i = 0; while (i < job->count && job->addresses[i] != value) i++;
    if (flags & kDNSServiceFlagsAdd) {
        if (i == job->count) { if (job->count == RES_ADDRESSES) { res_finish(job, NX_EOVERFLOW); return; } job->addresses[job->count++] = value; }
    } else if (i < job->count) job->addresses[i] = job->addresses[--job->count];
    if (!(flags & kDNSServiceFlagsMoreComing)) res_finish(job, job->count ? 0 : RES_NO_ADDRESS);
}
static void res_start(void *context) {   // on the queue
    res_job *job = context;
    DNSServiceErrorType error = DNSServiceGetAddrInfo(&job->service, kDNSServiceFlagsTimeout, 0, kDNSServiceProtocol_IPv4, job->name, res_reply, job);
    if (error) { job->service = NULL; res_finish(job, res_error(error)); return; }   // the reference is the caller's only on success
    if (!job->service) { res_finish(job, NX_EINVAL); return; }
    if ((error = DNSServiceSetDispatchQueue(job->service, g_res_queue))) res_finish(job, res_error(error));
}
static void res_cancel_job(void *context) {   // on the queue
    res_job *job = context;
    res_finish(job, NX_ECANCELED);
    res_release(job);   // the reference dm_net_cancel took
}
static void res_cancel_all(void *unused) {   // on the queue
    (void)unused;
    for (unsigned i = 0; i < RES_JOBS; i++) {
        pthread_mutex_lock(&g_res_lock); res_job *job = g_res_jobs[i]; if (job) atomic_fetch_add(&job->references, 1); pthread_mutex_unlock(&g_res_lock);
        if (job) res_cancel_job(job);
    }
}

// The IPv4 addresses (network order) of a host name. 0, a Linux errno number, or RES_NO_ADDRESS
static int res_lookup(const char *name, uint32_t id, uint32_t *addresses, size_t *count) {
    char routed[NI_MAXHOST];
    name = dm_online_route(name, routed, sizeof routed);
    struct in_addr literal;
    if (inet_pton(AF_INET, name, &literal) == 1) { addresses[0] = literal.s_addr; *count = 1; return 0; }
    if (!dm_net_online_enabled()) return NX_ENETDOWN;
    dispatch_queue_t queue = res_queue();
    res_job *job = queue ? calloc(1, sizeof *job) : NULL;
    if (!job) return NX_ENOMEM;
    if (pthread_mutex_init(&job->lock, NULL)) { free(job); return NX_ENOMEM; }
    if (pthread_cond_init(&job->changed, NULL)) { pthread_mutex_destroy(&job->lock); free(job); return NX_ENOMEM; }
    atomic_init(&job->references, 2);   // the caller's and the queue's
    job->id = id; snprintf(job->name, sizeof job->name, "%s", name);
    pthread_mutex_lock(&g_res_lock);
    unsigned slot = 0; while (slot < RES_JOBS && g_res_jobs[slot]) slot++;
    if (slot < RES_JOBS) { g_res_jobs[slot] = job; dispatch_async_f(queue, job, res_start); }
    pthread_mutex_unlock(&g_res_lock);
    if (slot == RES_JOBS) { pthread_cond_destroy(&job->changed); pthread_mutex_destroy(&job->lock); free(job); return NX_EAGAIN; }
    pthread_mutex_lock(&job->lock);
    if (!job->done) { dm_thread_native_wait(1); while (!job->done) pthread_cond_wait(&job->changed, &job->lock); dm_thread_native_wait(0); }
    int error = job->error;
    if (!error) { *count = job->count; memcpy(addresses, job->addresses, job->count * sizeof *addresses); }
    pthread_mutex_unlock(&job->lock);
    res_release(job);
    return error;
}

// The session's end. DM_END_WAKE: the lookups under way end as cancelled, so a guest thread waiting for an answer returns before the guest threads are paused (a lookup can wait seconds).
// DM_END_STOP: the same for one begun since, then the queue is suspended for good: nothing queued or answered through dns_sd runs in the image afterwards
static void res_wake(void) { dispatch_sync_f(g_res_queue, NULL, res_cancel_all); }
static void res_end(void) {
    dispatch_sync_f(g_res_queue, NULL, res_cancel_all);
    dispatch_suspend(g_res_queue);
}
uint32_t dm_net_request_cancel_handle(void) {
    if (!dm_net_servers()) { dm_sk_set_errno(dm_net_enabled() ? NX_ENETDOWN : NX_ENETDOWN_OFFLINE); return 0; }
    uint64_t id = atomic_load(&g_res_next_id);
    while (id <= UINT32_MAX) if (atomic_compare_exchange_weak(&g_res_next_id, &id, id + 1)) return (uint32_t)id;
    dm_sk_set_errno(NX_EAGAIN); return 0;   // 2^32 - 1 handles in one process
}
int dm_net_cancel(uint32_t id) {
    if (!dm_net_servers()) { dm_sk_set_errno(dm_net_enabled() ? NX_ENETDOWN : NX_ENETDOWN_OFFLINE); return -1; }
    if (!id) { dm_sk_set_errno(NX_EINVAL); return 0; }   // the SDK's Cancel(0): EINVAL, returns 0
    dispatch_queue_t queue = res_queue();
    if (!queue) { dm_sk_set_errno(NX_ENOMEM); return -1; }
    pthread_mutex_lock(&g_res_lock);
    for (unsigned i = 0; i < RES_JOBS; i++) {
        res_job *job = g_res_jobs[i];
        if (job && job->id == id) { atomic_fetch_add(&job->references, 1); dispatch_async_f(queue, job, res_cancel_job); }
    }
    pthread_mutex_unlock(&g_res_lock);
    return 0;
}

// ---------- GetHostByName ----------
// The entry stays valid until the thread's next GetHostByName, as Horizon's does
void *dm_net_gethostbyname(const char *name, uint32_t cancel_id) {
    static __thread struct { nx_hostent entry; char name[NI_MAXHOST]; char *aliases[1], *addresses[RES_ADDRESSES + 1]; uint32_t data[RES_ADDRESSES]; } h;
    if (!dm_net_enabled()) { dm_sk_set_errno(NX_ENETDOWN_OFFLINE); return NULL; }
    if (!name || strnlen(name, NI_MAXHOST) == NI_MAXHOST) { dm_sk_set_errno(NX_EINVAL); return NULL; }
    uint32_t addresses[RES_ADDRESSES]; size_t count = 0;
    int error = res_lookup(name, cancel_id, addresses, &count);
    if (error) { if (error > 0) dm_sk_set_errno(error); return NULL; }   // a negative answer leaves the errno as it was
    memset(&h, 0, sizeof h); snprintf(h.name, sizeof h.name, "%s", name);
    for (size_t i = 0; i < count; i++) { h.data[i] = addresses[i]; h.addresses[i] = (char *)&h.data[i]; }
    h.entry = (nx_hostent){h.name, h.aliases, 2, 4, h.addresses};
    return &h.entry;
}

// ---------- GetAddrInfo ----------
// One allocation per answer: its nodes, their addresses, then the canonical name. The host keeps the list of the answers it gave, so FreeAddrInfo of any other pointer is ignored
typedef struct res_answer { struct res_answer *next; void *root; } res_answer;
static res_answer *g_answers;
static int res_port(const char *service, int flags, int type, uint16_t *port) {
    *port = 0;
    if (!service || !*service) return 0;
    char *end; unsigned long value = strtoul(service, &end, 10);
    if (!*end && value <= 65535 && service[0] >= '0' && service[0] <= '9') { *port = htons((uint16_t)value); return 0; }
    if (flags & NX_AI_NUMERICSERV) return NX_EAI_NONAME;
    struct servent *s = getservbyname(service, type == 2 ? "udp" : "tcp");   // /etc/services, no network
    if (!s) return NX_EAI_SERVICE;
    *port = (uint16_t)s->s_port; return 0;
}
static int res_layout_sdk4(int layout) {
    if (layout != DM_NET_AI_C) return layout == DM_NET_AI_SDK4;
    // The C interface takes the C struct addrinfo, the type of the plain-addrinfo C++ overload, so it gets that layout whenever the SDK has that overload. An SDK can have both:
    // in Super Mario Bros. Wonder 1.2.1's, nnsocketGetAddrInfo (sdk+0x1481c0) branches straight to GetAddrInfo(const char *, const char *, const addrinfo *, addrinfo **,
    // const ResolverOption *, size_t), and DNSSerializer::FromBufferInternal<addrinfo> (sdk+0x1493f0) puts the address at +0x20, where the nn::socket::AddrInfo one
    // (sdk+0x148f60) puts it at +0x18. The AddrInfo layout only when the SDK has no plain overload; with neither there is nothing to go by
    int sdk4 = guest_sym("_ZN2nn6socket11GetAddrInfoEPKcS2_PK8addrinfoPPS3_") != NULL, modern = guest_sym("_ZN2nn6socket11GetAddrInfoEPKcS2_PKNS0_8AddrInfoEPPS3_") != NULL;
    return sdk4 ? 1 : modern ? 0 : -1;
}
int dm_net_getaddrinfo(const char *host, const char *service, const void *hints, void **result, int layout) {
    if (!result) { dm_sk_set_errno(NX_EFAULT); return NX_EAI_SYSTEM; }
    *result = NULL;
    if (!dm_net_enabled()) return NX_EAI_FAIL;
    int sdk4 = res_layout_sdk4(layout);
    if (sdk4 < 0) return NX_EAI_FAIL;
    nx_addrinfo in = {0};
    if (hints) memcpy(&in, hints, offsetof(nx_addrinfo, addrlen));   // flags, family, type and protocol lie at the same offsets in both layouts
    if (in.family != 0 && in.family != 2) return NX_EAI_FAMILY;
    if (in.type && in.type != 1 && in.type != 2) return NX_EAI_SOCKTYPE;
    if (in.protocol && in.protocol != 6 && in.protocol != 17) return NX_EAI_PROTOCOL;
    if ((in.type == 1 && in.protocol == 17) || (in.type == 2 && in.protocol == 6)) return NX_EAI_SOCKTYPE;
    if ((unsigned)in.flags & ~(unsigned)(NX_AI_PASSIVE | NX_AI_CANONNAME | NX_AI_NUMERICHOST | NX_AI_NUMERICSERV | NX_AI_ADDRCONFIG)) return NX_EAI_BADFLAGS;
    if (!host && !service) return NX_EAI_NONAME;
    if (!host && (in.flags & NX_AI_CANONNAME)) return NX_EAI_BADFLAGS;
    uint16_t port; int code = res_port(service, in.flags, in.type, &port);
    if (code) return code;
    uint32_t addresses[RES_ADDRESSES]; size_t count = 1;
    if (!host) addresses[0] = htonl(in.flags & NX_AI_PASSIVE ? INADDR_ANY : INADDR_LOOPBACK);
    else if (strnlen(host, NI_MAXHOST) == NI_MAXHOST) return NX_EAI_NONAME;
    else {
        struct in_addr literal;
        if (inet_pton(AF_INET, host, &literal) == 1) addresses[0] = literal.s_addr;
        else if (in.flags & NX_AI_NUMERICHOST) return NX_EAI_NONAME;
        else if (!dm_net_servers()) return NX_EAI_FAIL;
        else {
            int error = res_lookup(host, 0, addresses, &count);
            if (error == RES_NO_ADDRESS) return NX_EAI_NONAME;
            if (error == NX_ENETDOWN) return NX_EAI_FAIL;
            if (error == NX_ETIMEDOUT || error == NX_EAGAIN) return NX_EAI_AGAIN;
            if (error == NX_ENOMEM) return NX_EAI_MEMORY;
            if (error) { dm_sk_set_errno(error); return NX_EAI_SYSTEM; }
        }
    }
    // As the system's getaddrinfo: with no socket type, one stream and one datagram answer per address
    static const int types[2] = {1, 2};
    size_t per = in.type ? 1 : 2, nodes = count * per, name_size = host && (in.flags & NX_AI_CANONNAME) ? strlen(host) + 1 : 0;
    res_answer *answer = calloc(1, sizeof *answer + nodes * (sizeof(nx_addrinfo) + sizeof(nx_addr)) + name_size);
    if (!answer) return NX_EAI_MEMORY;
    nx_addrinfo *node = (nx_addrinfo *)(answer + 1);
    nx_addr *addr = (nx_addr *)(node + nodes);
    char *canonical = name_size ? memcpy((char *)(addr + nodes), host, name_size) : NULL;
    for (size_t i = 0; i < nodes; i++) {
        int type = in.type ? in.type : types[i % 2];
        addr[i] = (nx_addr){.len = sizeof(nx_addr), .family = 2, .port = port, .address = addresses[i / per]};
        nx_addrinfo n = {.flags = in.flags, .family = 2, .type = type, .protocol = in.protocol ? in.protocol : type == 1 ? 6 : 17, .addrlen = sizeof(nx_addr),
                         .addr = &addr[i], .canonname = i ? NULL : canonical, .next = i + 1 < nodes ? &node[i + 1] : NULL};
        if (sdk4) { nx_addrinfo_sdk4 *o = (nx_addrinfo_sdk4 *)&node[i]; *o = (nx_addrinfo_sdk4){n.flags, n.family, n.type, n.protocol, n.addrlen, 0, n.canonname, n.addr, n.next}; }
        else node[i] = n;
    }
    answer->root = node;
    pthread_mutex_lock(&g_res_lock); answer->next = g_answers; g_answers = answer; pthread_mutex_unlock(&g_res_lock);
    *result = node; return 0;
}
void dm_net_freeaddrinfo(void *result) {
    if (!result) return;
    pthread_mutex_lock(&g_res_lock);
    res_answer **link = &g_answers; while (*link && (*link)->root != result) link = &(*link)->next;
    res_answer *found = *link; if (found) *link = found->next;
    pthread_mutex_unlock(&g_res_lock);
    free(found);
}
const char *dm_net_gai_strerror(int code) {
    switch (code) {
        case 0: return "Success"; case NX_EAI_AGAIN: return "Temporary failure in name resolution"; case NX_EAI_BADFLAGS: return "Invalid value for ai_flags";
        case NX_EAI_FAIL: return "Non-recoverable failure in name resolution"; case NX_EAI_FAMILY: return "ai_family not supported"; case NX_EAI_MEMORY: return "Memory allocation failure";
        case NX_EAI_NONAME: return "hostname nor servname provided, or not known"; case NX_EAI_SERVICE: return "servname not supported for ai_socktype";
        case NX_EAI_SOCKTYPE: return "ai_socktype not supported"; case NX_EAI_SYSTEM: return "System error returned in errno"; case NX_EAI_PROTOCOL: return "Resolved protocol is unknown";
        default: return "Unknown error";
    }
}
