// Local LAN peers for DM_NETWORK=lan: HTTP service discovery on Wi-Fi, plus DM_LAN_PEERS (dm_lan_peers.h).
// Every host links this file (dm/host/Makefile) with Foundation and Network; so does the Mac launcher (dm/mac/pack_app.py).
// Interface walks and peer parsing happen on start and on path updates, never from a packet.
// Session state is touched only on the serial queue dm.lan. A callback captures its own object (connection, listener,
// browser, DNS-SD reference, timer) and does nothing once that object has been replaced.
#import <Foundation/Foundation.h>
#import <Network/Network.h>
#include "dm_lan_peers.h"
#if __has_include("game_profile.h")
#include "game_profile.h"   // the game host has a profile (DM_GAME_ID); the separate Mac launcher does not
#include "hle.h"            // dm_control_read: the game's control data
__attribute__((weak)) int dm_dormant(void) { return 0; }   // hle_dormant.c; t_lan_discovery links this file alone
__attribute__((weak)) void dm_end_on(int stage, const char *what, void (*fn)(void)) { (void)stage; (void)what; (void)fn; }
#define LAN_END_ON(fn) dm_end_on(DM_END_STOP, "local network discovery", fn)
#else
static int dm_dormant(void) { return 0; }   // the Mac launcher has no session to end
#define LAN_END_ON(fn) ((void)0)
#endif
#include <stdio.h>
#include <arpa/inet.h>
#include <dns_sd.h>
#include <ifaddrs.h>
#include <net/if.h>
#include <pthread.h>
#include <string.h>
#include <time.h>
#include <stdatomic.h>

enum {
    LAN_IF_MAX = 8,
    LAN_LOCAL_MAX = 32,
    LAN_SVC_MAX = 2 * DM_LAN_PEER_CAP,   // matching services tracked at once: a full roster, and as many failing or stale
    LAN_OUT_MAX = 4,                     // validations in flight
    LAN_IN_MAX = 8,                      // requests served at once; more are refused
    LAN_REQ_MAX = 2048,                  // request head read by the server
    LAN_RESP_MAX = 4096,                 // response read by the client
    LAN_IO_MS = 3000,                    // one validation, resolve to answer; also how long a replay of the browse runs
    LAN_RETRY_MS = 5000,                 // a failed validation waits this long times its failures in a row (at most 6)
    LAN_RECHECK_MS = 15000,              // a validated peer is asked again after this long; replays are this far apart
    LAN_FAILS = 2,                       // rechecks in a row that fail before a validated peer leaves the roster
    LAN_LCID_MAX = 8,                    // nn::ns::ApplicationControlProperty's u64 LocalCommunicationId[8]
    LAN_NACP_LCID = 0x30b0,              // ... at this offset of control.nacp
};

typedef struct { uint32_t index, addr, mask; int wifi; } lan_if;
typedef struct {
    lan_if ifs[LAN_IF_MAX];
    uint32_t local[LAN_LOCAL_MAX];
    uint32_t wifi_index;
    int nif, nlocal;
} lan_routes;
typedef struct {
    char name[64];      // Bonjour service name, the key; empty when unused
    char id[17];        // TXT nxid, which the resolve and the HTTP answer must repeat
    char title[17];     // TXT nxtitle, which they must repeat too: this game's, or another's that shares a LocalCommunicationId
    uint32_t addr;      // validated address in network order; 0 until the service answered
    uint16_t port;      // resolved port in network order
    int busy, fails, reconfirmed;
    int64_t due_ms;     // next validation, or the deadline of the one in flight
    DNSServiceRef resolve;
    nw_connection_t conn;
} lan_svc;

static pthread_mutex_t g_life = PTHREAD_MUTEX_INITIALIZER;
static dispatch_queue_t g_queue;
static const void *g_queue_key = &g_queue_key;
static int g_running, g_advertise;
static char g_instance[64], g_id[24], g_title[24];
static uint64_t g_lcid[LAN_LCID_MAX];           // this game's LocalCommunicationIds, each once
static int g_nlcid;
static char g_lcid_text[LAN_LCID_MAX * 17];     // TXT nxlcid: the same, 16 uppercase hex digits each, comma separated
// The socket path reads this snapshot without dispatching onto the discovery queue for each packet.
static pthread_mutex_t g_route_lock = PTHREAD_MUTEX_INITIALIZER;
static lan_routes g_routes;
static uint32_t g_explicit[DM_LAN_PEER_CAP];
static int g_nexplicit;
static char g_explicit_logged[256];        // the last "explicit peers" line, so each change logs once
static int g_explicit_said;
static uint32_t g_cached[DM_LAN_PEER_CAP];
static int g_ncached;
static nw_path_monitor_t g_monitor;
static nw_path_t g_path;                   // the last path update, for a probe started between updates
static nw_connection_t g_probe;
static lan_if g_probe_route;
static int g_probe_denied;                 // the probe last saw local network access denied
static int g_probe_fails;                  // probes on this route that failed in a row while watching for the grant
static int64_t g_probe_due;                // when a failed probe that still watches is opened again; 0 when none waits
static unsigned g_grant_epoch, g_http_epoch;   // grants the probe saw; that count when the HTTP session started
static int g_logged_peer, g_logged_wait, g_logged_title;

// HTTP discovery on the Wi-Fi interface. Nothing here exists until the game process starts discovery.
static nw_interface_t g_wifi;              // the interface everything below is bound to
static uint32_t g_wifi_index, g_wifi_addr, g_wifi_mask;
// Read together by the socket path, without dispatching each datagram onto the discovery queue.
static _Atomic uint64_t g_wifi_config;
static char g_wifi_name[IF_NAMESIZE];
static int g_wifi_said;                    // "no Wi-Fi" logged for the current state
static nw_listener_t g_listener;
static nw_browser_t g_browser, g_refill;   // the live browse, and a short replay of it (svc_kick)
static dispatch_source_t g_tick;
static int g_http_refused, g_access_wait, g_overflow;   // refused: stopped by an authorization failure, until a grant or a new Wi-Fi
static int g_logged_http_wait, g_logged_noauth, g_logged_full, g_logged_fail;
static int64_t g_http_due, g_refill_due, g_refill_after;
static lan_svc g_svc[LAN_SVC_MAX];
static nw_connection_t g_in_conn[LAN_IN_MAX];
static int64_t g_in_due[LAN_IN_MAX];

static int lan_wanted(void) {
    if (dm_dormant()) return 0;   // the session has ended: no entry point starts or asks anything
    const char *v = getenv("DM_NETWORK");
    return v && !strcmp(v, "lan");
}
static int on_queue(void) { return dispatch_get_specific(g_queue_key) != NULL; }
static int64_t now_ms(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (int64_t)t.tv_sec * 1000 + t.tv_nsec / 1000000;
}
static const char *ip_text(uint32_t addr_be, char *buf) {
    struct in_addr a = { addr_be };
    return inet_ntop(AF_INET, &a, buf, INET_ADDRSTRLEN) ? buf : "?";
}
static int prefix_of(uint32_t mask_be) { return __builtin_popcount(mask_be); }

static void lan_end(void);
static dispatch_queue_t lan_queue(void) {
    pthread_mutex_lock(&g_life);
    if (!g_queue) {
        g_queue = dispatch_queue_create("dm.lan", DISPATCH_QUEUE_SERIAL);
        dispatch_queue_set_specific(g_queue, g_queue_key, (void *)1, NULL);
        LAN_END_ON(lan_end);
    }
    dispatch_queue_t q = g_queue;
    pthread_mutex_unlock(&g_life);
    return q;
}
static dispatch_queue_t lan_queue_if_made(void) {
    pthread_mutex_lock(&g_life);
    dispatch_queue_t q = g_queue;
    pthread_mutex_unlock(&g_life);
    return q;
}
static void on_queue_sync(dispatch_queue_t q, void (^block)(void)) {
    if (on_queue()) block();
    else dispatch_sync(q, block);
}

// The directly attached interface for a unicast address: the discovery Wi-Fi first, then another Wi-Fi, then the wired
// subnet with the longest prefix. 0 for this device's own addresses, loopback, multicast, and a subnet's network or
// broadcast address. Caller holds g_route_lock or is on the discovery queue (the only writer).
static unsigned route_for(uint32_t addr) {
    unsigned octet = ntohl(addr) >> 24;
    if (!octet || octet == 127 || octet >= 224) return 0;
    for (int i = 0; i < g_routes.nlocal; i++) if (addr == g_routes.local[i]) return 0;
    const lan_if *best = NULL;
    for (int i = 0; i < g_routes.nif; i++) {
        const lan_if *iface = &g_routes.ifs[i];
        uint32_t net = iface->addr & iface->mask;
        if ((addr & iface->mask) != net) continue;
        if (ntohl(~iface->mask) > 1 && (addr == net || addr == (net | ~iface->mask))) return 0;
        if (!best || (iface->wifi && !best->wifi) ||
            (iface->wifi == best->wifi && best->index != g_routes.wifi_index &&
             prefix_of(iface->mask) > prefix_of(best->mask))) best = iface;
    }
    return best ? best->index : 0;
}
static int on_wifi(uint32_t addr) {
    return g_wifi && (addr & g_wifi_mask) == (g_wifi_addr & g_wifi_mask) && route_for(addr) == g_wifi_index;
}

unsigned dm_lan_peer_interface(uint32_t addr) {
    if (!lan_wanted()) return 0;
    pthread_mutex_lock(&g_route_lock);
    unsigned index = route_for(addr);
    pthread_mutex_unlock(&g_route_lock);
    return index;
}

static void republish(void) {
    g_ncached = 0;
    for (int i = 0; i < g_nexplicit + LAN_SVC_MAX && g_ncached < DM_LAN_PEER_CAP; i++) {
        uint32_t addr = i < g_nexplicit ? g_explicit[i] : g_svc[i - g_nexplicit].addr;
        int seen = !addr;
        for (int j = 0; j < g_ncached && !seen; j++) seen = g_cached[j] == addr;
        if (!seen) g_cached[g_ncached++] = addr;
    }
}

// The LocalCommunicationIds of the game's control data that name a network, each once, in their order: not 0 (an unused
// entry) and not -1 (AutoLocalCommunicationId, which stands for the first entry).
static void lcid_set(const uint64_t *ids, int n) {
    g_nlcid = 0;
    g_lcid_text[0] = 0;
    for (int i = 0; i < n && g_nlcid < LAN_LCID_MAX; i++) {
        int seen = !ids[i] || ids[i] == UINT64_MAX;
        for (int j = 0; j < g_nlcid && !seen; j++) seen = g_lcid[j] == ids[i];
        if (seen) continue;
        size_t len = strlen(g_lcid_text);
        snprintf(g_lcid_text + len, sizeof g_lcid_text - len, "%s%016llX", g_nlcid ? "," : "", (unsigned long long)ids[i]);
        g_lcid[g_nlcid++] = ids[i];
    }
}

// The instance name and TXT: a random ID for this process, the title ID the host was built for (DM_GAME_ID, the
// base game's, which the app's DMTitleID repeats; a bare dmhost on the Mac has no bundle), and the LocalCommunicationIds
// this game's nn::ldn can use: those of its control data, the first, which AutoLocalCommunicationId stands for, replaced
// by the program ID when it is 0 or there is no control data, as hle_ldn.c resolves it. Peers of another protocol
// version are not this room, nor those of another game unless the two share a LocalCommunicationId (lcid_shared). The
// Mac launcher has no profile: it only asks for access.
static void ensure_instance(void) {
    if (g_instance[0]) return;
    snprintf(g_id, sizeof g_id, "%08x%08x", arc4random(), arc4random());
    snprintf(g_instance, sizeof g_instance, "nxnative-%s", g_id);
    uint64_t ids[LAN_LCID_MAX] = { 0 };
#ifdef DM_GAME_ID
    snprintf(g_title, sizeof g_title, "%s", DM_GAME_ID);
    if (dm_control_read(LAN_NACP_LCID, ids, sizeof ids, NULL, 0)) memset(ids, 0, sizeof ids);
    if (!ids[0]) ids[0] = DM_GAME_PROGRAM_ID;
#endif
    lcid_set(ids, LAN_LCID_MAX);
    if (strlen(g_title) != 16 || strspn(g_title, "0123456789abcdefABCDEF") != 16) g_title[0] = 0;
    for (char *p = g_title; *p; p++) if (*p >= 'a' && *p <= 'f') *p -= 'a' - 'A';
}

static void parse_explicit(void) {
    g_nexplicit = 0;
    const char *s = getenv("DM_LAN_PEERS");
    if (s && *s) {
        char buf[256];
        snprintf(buf, sizeof buf, "%s", s);
        char *save = NULL;
        for (char *tok = strtok_r(buf, ",; \t", &save); tok && g_nexplicit < DM_LAN_PEER_CAP; tok = strtok_r(NULL, ",; \t", &save)) {
            struct in_addr a;
            if (inet_pton(AF_INET, tok, &a) != 1 || !route_for(a.s_addr)) {
                if (!g_logged_peer) fprintf(stderr, "lan: %s is not an address on this Wi-Fi or Ethernet\n", tok);
                g_logged_peer = 1;
                continue;
            }
            int seen = 0;
            for (int i = 0; i < g_nexplicit; i++) if (g_explicit[i] == a.s_addr) seen = 1;
            if (!seen) g_explicit[g_nexplicit++] = a.s_addr;
        }
    }
    char line[256];
    int n = snprintf(line, sizeof line, "%d", g_nexplicit);
    for (int i = 0; i < g_nexplicit && n > 0 && n < (int)sizeof line; i++) {
        char ip[INET_ADDRSTRLEN];
        n += snprintf(line + n, sizeof line - (size_t)n, "%s%s", i ? " " : ": ", ip_text(g_explicit[i], ip));
    }
    if (!g_explicit_said || strcmp(line, g_explicit_logged)) {
        fprintf(stderr, "lan: explicit peers %s\n", line);
        snprintf(g_explicit_logged, sizeof g_explicit_logged, "%s", line);
        g_explicit_said = 1;
    }
    republish();
}

static void svc_publish(lan_svc *k, uint32_t addr, const char *why) {
    if (k->addr == addr) return;
    char ip[INET_ADDRSTRLEN];
    if (addr) {
        fprintf(stderr, "lan: http peer %s instance=%s title=%s iface=%s%s\n", ip_text(addr, ip),
                k->id, k->title, g_wifi_name, k->addr ? " (address changed)" : "");
    } else if (why) {
        fprintf(stderr, "lan: http removed %s reason=%s\n", ip_text(k->addr, ip), why);
    }
    k->addr = addr;
    republish();
}

// ---------------------------------------------------------------- HTTP: parameters, local network access
static nw_parameters_t http_params(void) {
    nw_parameters_t p = nw_parameters_create_secure_tcp(NW_PARAMETERS_DISABLE_PROTOCOL, NW_PARAMETERS_DEFAULT_CONFIGURATION);
    if (!p) return nil;
    nw_parameters_require_interface(p, g_wifi);
    nw_parameters_set_include_peer_to_peer(p, false);
    nw_protocol_stack_t stack = nw_parameters_copy_default_protocol_stack(p);
    nw_protocol_options_t ip = stack ? nw_protocol_stack_copy_internet_protocol(stack) : nil;
    if (ip) nw_ip_options_set_version(ip, nw_ip_version_4);
    return p;
}
static void http_stop(const char *why);
static void http_start(void);
static nw_browser_t browse_start(void);
static void svc_kick(void);
static void schedule_work(void);
static void probe_start(lan_if route);
static void probe_open(void);

static void access_wait(void) {
    if (!g_logged_http_wait) fprintf(stderr, "lan: http discovery is waiting for local network access\n");
    g_logged_http_wait = 1;
    g_access_wait = 1;
}
// A browser, listener or the probe became ready after something waited for local network access: the grant. Discovery
// that stopped on a failure starts again and services that failed are asked again now, not after their backoff.
static void access_granted(void) {
    if (!g_access_wait) return;
    g_access_wait = 0;
    if (g_http_due) { g_http_due = 0; http_start(); }
    for (int i = 0; i < LAN_SVC_MAX; i++) {
        lan_svc *k = &g_svc[i];
        if (k->name[0] && !k->addr && !k->busy && k->fails) k->due_ms = 0;
    }
    svc_kick();
}

// Network.framework keeps a browser or listener that waits for local network access and resumes it after the grant. One that
// fails with an authorization error (NoAuth, PolicyDenied, NotPermitted) stops discovery until something shows that access changed:
// the probe seeing it go from denied to allowed (probe_start), or a new Wi-Fi interface (take_interfaces). NoAuth means that the
// running app's NSBonjourServices lacks the type, or that access is off. The host cannot tell which: under LiveContainer the main
// bundle's Info.plist can be the guest's, not the list the system enforces. So a refusal never ends discovery for the session; a
// declaration that is really missing costs one attempt per grant or Wi-Fi change and arms no timer. A refusal of a session that
// started before the latest grant is stale and starts discovery again at once. Any other failure starts it again after LAN_RETRY_MS.
static void http_error(nw_error_t err, int failed) {
    int code = err && nw_error_get_error_domain(err) == nw_error_domain_dns ? nw_error_get_error_code(err) : 0;
    int refused = code == kDNSServiceErr_NoAuth || code == kDNSServiceErr_PolicyDenied || code == kDNSServiceErr_NotPermitted;
    if (code == kDNSServiceErr_NoAuth) {
        if (!g_logged_noauth) fprintf(stderr, "lan: http discovery refused (not authorized): local network access is off, or the app's NSBonjourServices lacks %s. Discovery starts again when access is allowed or Wi-Fi changes; typed addresses still work.\n", DM_LAN_SERVICE);
        g_logged_noauth = 1;
    } else if (refused) access_wait();
    if (!failed) return;
    http_stop(NULL);
    if (!refused) {
        g_http_due = now_ms() + LAN_RETRY_MS;
        schedule_work();
    } else if (g_http_epoch != g_grant_epoch) {
        http_start();
    } else {
        g_http_refused = 1;
        if (!g_probe && !g_probe_due && g_path) {   // the last path update's probe has ended: a new one watches for the grant
            g_probe_route = (lan_if){0};
            probe_start(g_routes.ifs[0]);
        }
    }
}

// ---------------------------------------------------------------- HTTP: the endpoint this game answers
static NSData *capabilities_body(void) {
    NSDictionary *d = @{ @"proto": @DM_LAN_PROTO, @"version": @(DM_LAN_VERSION), @"instance": @(g_id), @"title": @(g_title),
#if TARGET_OS_IPHONE
                         @"platform": @"iOS",
#else
                         @"platform": @"macOS",
#endif
                         @"capabilities": @[ @"udp-roster/1" ] };
    return [NSJSONSerialization dataWithJSONObject:d options:NSJSONWritingSortedKeys error:nil];
}

static void in_release(nw_connection_t c) {
    for (int i = 0; i < LAN_IN_MAX; i++) if (g_in_conn[i] == c) {
        g_in_conn[i] = nil;
        nw_connection_cancel(c);
        schedule_work();
        return;
    }
}

static void serve_reply(nw_connection_t c, NSData *head) {
    NSString *req = [[NSString alloc] initWithData:head encoding:NSISOLatin1StringEncoding];
    NSString *line = [req componentsSeparatedByString:@"\r\n"].firstObject ?: @"";
    NSArray<NSString *> *parts = [line componentsSeparatedByString:@" "];
    int ok = parts.count == 3 && [parts[0] isEqualToString:@"GET"] && [parts[1] isEqualToString:@DM_LAN_HTTP_PATH] && [parts[2] hasPrefix:@"HTTP/1."];
    NSData *body = ok ? capabilities_body() : [NSData dataWithBytes:"{}" length:2];
    NSMutableData *resp = [[NSString stringWithFormat:@"HTTP/1.1 %@\r\nContent-Type: application/json\r\nContent-Length: %lu\r\nConnection: close\r\n\r\n",
                                     ok ? @"200 OK" : (parts.count == 3 ? @"404 Not Found" : @"400 Bad Request"), (unsigned long)body.length]
                              dataUsingEncoding:NSASCIIStringEncoding].mutableCopy;
    [resp appendData:body];
    dispatch_data_t out = dispatch_data_create(resp.bytes, resp.length, g_queue, DISPATCH_DATA_DESTRUCTOR_DEFAULT);
    nw_connection_send(c, out, NW_CONNECTION_FINAL_MESSAGE_CONTEXT, true, ^(nw_error_t error) {
        (void)error;
        in_release(c);
    });
}

static void serve_read(nw_connection_t c, int slot, NSMutableData *acc) {
    nw_connection_receive(c, 1, (uint32_t)(LAN_REQ_MAX - acc.length), ^(dispatch_data_t content, nw_content_context_t context, bool complete, nw_error_t error) {
        (void)context;
        if (g_in_conn[slot] != c) return;
        if (content) dispatch_data_apply(content, ^bool(dispatch_data_t r, size_t o, const void *buf, size_t size) {
            (void)r; (void)o;
            [acc appendBytes:buf length:size];
            return true;
        });
        NSRange end = [acc rangeOfData:[NSData dataWithBytes:"\r\n\r\n" length:4] options:0 range:NSMakeRange(0, acc.length)];
        if (end.location != NSNotFound) { serve_reply(c, [acc subdataWithRange:NSMakeRange(0, end.location)]); return; }
        if (error || complete || acc.length >= LAN_REQ_MAX) { in_release(c); return; }
        serve_read(c, slot, acc);
    });
}

static void serve(nw_connection_t c) {
    int slot = -1;
    for (int i = 0; i < LAN_IN_MAX; i++) if (!g_in_conn[i]) { slot = i; break; }
    if (slot < 0) { nw_connection_cancel(c); return; }
    g_in_conn[slot] = c;
    g_in_due[slot] = now_ms() + LAN_IO_MS;
    nw_connection_set_queue(c, g_queue);
    nw_connection_set_state_changed_handler(c, ^(nw_connection_state_t state, nw_error_t error) {
        (void)error;
        if (g_in_conn[slot] != c) return;
        if (state == nw_connection_state_failed) { in_release(c); return; }
        if (state != nw_connection_state_ready) return;
        nw_endpoint_t ep = nw_connection_copy_endpoint(c);
        const struct sockaddr *sa = ep && nw_endpoint_get_type(ep) == nw_endpoint_type_address ? nw_endpoint_get_address(ep) : NULL;
        if (!sa || sa->sa_family != AF_INET || !on_wifi(((const struct sockaddr_in *)sa)->sin_addr.s_addr)) {
            in_release(c);
            return;
        }
        serve_read(c, slot, [NSMutableData data]);
    });
    nw_connection_start(c);
    schedule_work();
}

// ---------------------------------------------------------------- HTTP: validating a discovered service
// TXT before any connection: only this protocol and version, this game or one that shares a LocalCommunicationId with it,
// a well-formed ID that the service name carries, and not this process. Anything else on _http._tcp (printers, cameras,
// other apps) is never contacted.
static int txt_value(nw_txt_record_t txt, const char *key, char *out, size_t n) {
    __block int found = 0;
    out[0] = 0;
    nw_txt_record_access_key(txt, key, ^bool(const char *k, nw_txt_record_find_key_t kind, const uint8_t *value, size_t len) {
        (void)k;
        if (kind == nw_txt_record_find_key_non_empty_value && value && len < n && !memchr(value, 0, len)) {
            memcpy(out, value, len);
            out[len] = 0;
            found = 1;
        }
        return true;
    });
    return found;
}
// On Horizon a game's nn::ldn networks and scans name a LocalCommunicationId of its control data
// (AutoLocalCommunicationId the first, hle_ldn.c), so two games meet only on an ID both list, as Pokemon Scarlet and
// Violet are reported to (#3807). A peer's nxlcid that is not 1 to LAN_LCID_MAX IDs of 16 uppercase hex digits shares
// nothing.
static int lcid_shared(nw_txt_record_t txt) {
    char list[LAN_LCID_MAX * 17];
    if (!g_nlcid || !txt_value(txt, "nxlcid", list, sizeof list)) return 0;
    int shared = 0;
    for (const char *p = list;; p += 17) {
        if (strspn(p, "0123456789ABCDEF") != 16 || (p[16] && p[16] != ',')) return 0;
        uint64_t v = strtoull(p, NULL, 16);
        for (int j = 0; j < g_nlcid; j++) shared |= g_lcid[j] == v;
        if (!p[16]) return shared;
    }
}
static int txt_match(nw_txt_record_t txt, const char *name, char *id_out, char *title_out) {
    char proto[32], ver[8], want_ver[8], id[17], title[24], path[64];
    if (!txt || !txt_value(txt, "nxproto", proto, sizeof proto) || strcmp(proto, DM_LAN_PROTO)) return 0;
    snprintf(want_ver, sizeof want_ver, "%d", DM_LAN_VERSION);
    if (!txt_value(txt, "nxver", ver, sizeof ver) || strcmp(ver, want_ver)) return 0;
    if (!txt_value(txt, "nxid", id, sizeof id) || strlen(id) != 16 || strspn(id, "0123456789abcdef") != 16) return 0;
    if (!g_title[0] || !txt_value(txt, "nxtitle", title, sizeof title) || strlen(title) != 16 ||
        strspn(title, "0123456789ABCDEF") != 16 || !strcmp(id, g_id)) return 0;
    if (strcmp(title, g_title) && !lcid_shared(txt)) return 0;
    if (!txt_value(txt, "path", path, sizeof path) || strcmp(path, DM_LAN_HTTP_PATH)) return 0;
    char expect[32];
    snprintf(expect, sizeof expect, "nxnative-%s", id);
    size_t prefix = strlen(expect);
    if (strncmp(name, expect, prefix)) return 0;
    const char *suffix = name + prefix;
    if (*suffix) {   // Bonjour may append " (2)" on a name clash.
        if (strncmp(suffix, " (", 2)) return 0;
        size_t n = strspn(suffix + 2, "0123456789");
        if (!n || strcmp(suffix + 2 + n, ")")) return 0;
    }
    memcpy(id_out, id, sizeof id);
    memcpy(title_out, title, 17);
    return 1;
}

// A browsed service takes a slot under its name, with the ID and title its TXT gave.
static void svc_admit(lan_svc *k, const char *name, const char *id, const char *title) {
    snprintf(k->name, sizeof k->name, "%s", name);
    memcpy(k->id, id, sizeof k->id);
    memcpy(k->title, title, sizeof k->title);
}
// A later TXT of the service (its resolve) must still match and name the same ID and title.
static int svc_txt_same(const lan_svc *k, nw_txt_record_t txt) {
    char id[17], title[17];
    return txt_match(txt, k->name, id, title) && !strcmp(id, k->id) && !strcmp(title, k->title);
}

static void svc_release(lan_svc *k) {
    if (k->resolve) { DNSServiceRefDeallocate(k->resolve); k->resolve = NULL; }
    if (k->conn) { nw_connection_cancel(k->conn); k->conn = nil; }
    k->busy = 0;
}
static void svc_clear(lan_svc *k, const char *why) {
    svc_release(k);
    svc_publish(k, 0, why);
    *k = (lan_svc){0};
}

// A service that stops answering can be the cached record of a game that left without a goodbye. Reconfirming its PTR
// makes mDNSResponder flush it from every cache when nobody answers, and the browser then removes it. Once per service.
static void svc_reconfirm(lan_svc *k) {
    static const uint8_t tail[] = "\x05_http\x04_tcp\x05local";   // with the root label, the string's terminating zero
    uint8_t rdata[1 + sizeof k->name + sizeof tail];
    size_t n = strlen(k->name);   // under 64 bytes: one DNS label
    if (k->reconfirmed) return;
    k->reconfirmed = 1;
    rdata[0] = (uint8_t)n;
    memcpy(rdata + 1, k->name, n);
    memcpy(rdata + 1 + n, tail, sizeof tail);
    DNSServiceReconfirmRecord(0, g_wifi_index, DM_LAN_SERVICE ".local.", kDNSServiceType_PTR, kDNSServiceClass_IN,
                              (uint16_t)(1 + n + sizeof tail), rdata);
}

static void svc_done(lan_svc *k, uint32_t addr, const char *why) {
    svc_release(k);
    int64_t now = now_ms();
    if (addr) {
        k->fails = 0;
        svc_publish(k, addr, NULL);
        k->due_ms = now + LAN_RECHECK_MS;
        return;
    }
    if (!k->fails && !k->addr && g_logged_fail < LAN_SVC_MAX) {
        g_logged_fail++;
        fprintf(stderr, "lan: found %s on %s but HTTP validation failed (%s)\n", k->name, g_wifi_name, why);
    }
    if (k->fails < 6) k->fails++;
    if (k->fails >= LAN_FAILS) {
        if (k->addr) svc_publish(k, 0, why);
        svc_reconfirm(k);
    }
    k->due_ms = now + (int64_t)LAN_RETRY_MS * (k->addr ? 1 : k->fails);
}
static const char *dns_why(DNSServiceErrorType err) {
    if (err == kDNSServiceErr_PolicyDenied || err == kDNSServiceErr_NotPermitted) { access_wait(); return "access"; }
    return "resolve";
}

// Whole once Content-Length bytes of body arrived, or at the close when the head has none. Returns 0 while more is
// needed, else 1 with *body the body of an HTTP/1.x 200 answer, or nil for any other answer.
static int http_whole(NSData *acc, int closed, NSData **body) {
    *body = nil;
    NSRange end = [acc rangeOfData:[NSData dataWithBytes:"\r\n\r\n" length:4] options:0 range:NSMakeRange(0, acc.length)];
    if (end.location == NSNotFound) return closed;
    NSString *head = [[NSString alloc] initWithData:[acc subdataWithRange:NSMakeRange(0, end.location)] encoding:NSISOLatin1StringEncoding];
    NSArray<NSString *> *lines = [head componentsSeparatedByString:@"\r\n"];
    if (!([lines.firstObject hasPrefix:@"HTTP/1.1 200 "] || [lines.firstObject hasPrefix:@"HTTP/1.0 200 "])) return 1;
    long long length = -1;
    for (NSUInteger i = 1; i < lines.count; i++) {
        NSRange colon = [lines[i] rangeOfString:@":"];
        if (colon.location == NSNotFound) return 1;
        NSString *name = [lines[i] substringToIndex:colon.location];
        if ([name caseInsensitiveCompare:@"Transfer-Encoding"] == NSOrderedSame) return 1;   // this protocol's answers are never chunked
        if ([name caseInsensitiveCompare:@"Content-Length"] != NSOrderedSame) continue;
        NSScanner *scan = [NSScanner scannerWithString:[lines[i] substringFromIndex:colon.location + 1]];
        long long n;
        if (length >= 0 || ![scan scanLongLong:&n] || !scan.atEnd || n < 0) return 1;
        length = n;
    }
    NSUInteger start = end.location + 4, have = acc.length - start;
    if (length >= 0 && have >= (unsigned long long)length) {
        *body = [acc subdataWithRange:NSMakeRange(start, (NSUInteger)length)];
        return 1;
    }
    if (!closed) return 0;
    if (length < 0) *body = [acc subdataWithRange:NSMakeRange(start, have)];
    return 1;
}

// The answer must be this protocol's JSON naming the same instance and title as the TXT record.
static int answer_ok(NSData *body, const lan_svc *k) {
    id obj = body ? [NSJSONSerialization JSONObjectWithData:body options:0 error:nil] : nil;
    if (![obj isKindOfClass:NSDictionary.class]) return 0;
    NSDictionary *d = obj;
    id proto = d[@"proto"], version = d[@"version"], instance = d[@"instance"], title = d[@"title"];
    return [proto isKindOfClass:NSString.class] && [proto isEqualToString:@DM_LAN_PROTO]
        && [version isKindOfClass:NSNumber.class] && CFGetTypeID((__bridge CFTypeRef)version) != CFBooleanGetTypeID()
        && [version isEqualToNumber:@(DM_LAN_VERSION)]
        && [instance isKindOfClass:NSString.class] && [instance isEqualToString:@(k->id)]
        && [title isKindOfClass:NSString.class] && [title isEqualToString:@(k->title)];
}

static void svc_read(lan_svc *k, nw_connection_t c, uint32_t addr, NSMutableData *acc) {
    nw_connection_receive(c, 1, (uint32_t)(LAN_RESP_MAX + 1 - acc.length), ^(dispatch_data_t content, nw_content_context_t context, bool complete, nw_error_t error) {
        (void)context;
        if (k->conn != c) return;
        if (content) dispatch_data_apply(content, ^bool(dispatch_data_t r, size_t o, const void *buf, size_t size) {
            (void)r; (void)o;
            [acc appendBytes:buf length:size];
            return true;
        });
        NSData *body = nil;
        const char *why;
        if (acc.length > LAN_RESP_MAX) why = "oversized";
        else if (http_whole(acc, complete && !error, &body)) why = body && answer_ok(body, k) && on_wifi(addr) ? NULL : "invalid";
        else if (error || complete) why = "unreachable";
        else { svc_read(k, c, addr, acc); return; }
        svc_done(k, why ? 0 : addr, why);
        svc_kick();
    });
}

// TCP to the numeric address the resolve approved, on the Wi-Fi interface only.
static void svc_connect(lan_svc *k, struct sockaddr_in sa) {
    uint32_t addr = sa.sin_addr.s_addr;
    sa.sin_port = k->port;
    nw_endpoint_t ep = nw_endpoint_create_address((const struct sockaddr *)&sa);
    nw_parameters_t p = http_params();
    nw_connection_t c = p && ep ? nw_connection_create(ep, p) : nil;
    if (!c) { svc_done(k, 0, "unreachable"); svc_kick(); return; }
    k->conn = c;
    nw_connection_set_queue(c, g_queue);
    nw_connection_set_state_changed_handler(c, ^(nw_connection_state_t state, nw_error_t error) {
        (void)error;
        if (k->conn != c) return;
        if (state == nw_connection_state_waiting || state == nw_connection_state_failed) {
            nw_path_t path = nw_connection_copy_current_path(c);
            int denied = path && nw_path_get_unsatisfied_reason(path) == nw_path_unsatisfied_reason_local_network_denied;
            if (denied) access_wait();
            svc_done(k, 0, denied ? "access" : "unreachable");
            svc_kick();
            return;
        }
        if (state != nw_connection_state_ready) return;
        char ip[INET_ADDRSTRLEN];
        NSString *req = [NSString stringWithFormat:@"GET %s HTTP/1.1\r\nHost: %s:%u\r\nAccept: application/json\r\nUser-Agent: nxnative-lan/%d\r\nConnection: close\r\n\r\n",
                                  DM_LAN_HTTP_PATH, ip_text(addr, ip), (unsigned)ntohs(k->port), DM_LAN_VERSION];
        NSData *bytes = [req dataUsingEncoding:NSASCIIStringEncoding];
        dispatch_data_t out = dispatch_data_create(bytes.bytes, bytes.length, g_queue, DISPATCH_DATA_DESTRUCTOR_DEFAULT);
        nw_connection_send(c, out, NW_CONNECTION_DEFAULT_MESSAGE_CONTEXT, true, ^(nw_error_t send_error) {
            if (send_error && k->conn == c) { svc_done(k, 0, "unreachable"); svc_kick(); }
        });
        svc_read(k, c, addr, [NSMutableData data]);
    });
    nw_connection_start(c);
}

// The host's mDNS IPv4 address on the Wi-Fi interface. Only an address on its subnet, not this device's, goes on to TCP.
static void svc_address(DNSServiceRef ref, DNSServiceFlags flags, uint32_t index, DNSServiceErrorType error,
                        const char *host, const struct sockaddr *sa, uint32_t ttl, void *context) {
    (void)host; (void)ttl;
    lan_svc *k = context;
    if (k->resolve != ref) return;
    if (!error && !(flags & kDNSServiceFlagsAdd)) return;
    if (!error && index == g_wifi_index && sa && sa->sa_family == AF_INET &&
        on_wifi(((const struct sockaddr_in *)sa)->sin_addr.s_addr)) {
        struct sockaddr_in addr = *(const struct sockaddr_in *)sa;
        DNSServiceRefDeallocate(ref);
        k->resolve = NULL;
        svc_connect(k, addr);
    } else if (error || !(flags & kDNSServiceFlagsMoreComing)) {
        svc_done(k, 0, error ? dns_why(error) : "off-subnet");
        svc_kick();
    }
}

// The service's current SRV and TXT, resolved on the Wi-Fi interface: the TXT must still match and name the same ID.
static void svc_service(DNSServiceRef ref, DNSServiceFlags flags, uint32_t index, DNSServiceErrorType error,
                        const char *fullname, const char *host, uint16_t port, uint16_t len,
                        const unsigned char *bytes, void *context) {
    (void)flags; (void)fullname;
    lan_svc *k = context;
    if (k->resolve != ref) return;
    size_t host_len = !error && host ? strlen(host) : 0;
    nw_txt_record_t txt = !error && len && bytes ? nw_txt_record_create_with_bytes(bytes, len) : nil;
    if (error || index != g_wifi_index || host_len <= 7 || strcasecmp(host + host_len - 7, ".local.") ||
        !port || !svc_txt_same(k, txt)) {
        svc_done(k, 0, error ? dns_why(error) : "resolve");
        svc_kick();
        return;
    }
    k->port = port;
    DNSServiceRef address = NULL;
    DNSServiceErrorType query_error = DNSServiceGetAddrInfo(&address, kDNSServiceFlagsForceMulticast, g_wifi_index,
                                                           kDNSServiceProtocol_IPv4, host, svc_address, k);
    if (!query_error && DNSServiceSetDispatchQueue(address, g_queue)) query_error = kDNSServiceErr_Unknown;
    DNSServiceRefDeallocate(ref);
    k->resolve = NULL;
    if (query_error) {
        if (address) DNSServiceRefDeallocate(address);
        svc_done(k, 0, dns_why(query_error));
        svc_kick();
        return;
    }
    k->resolve = address;
}

// One validation: resolve, approve the address, then one HTTP exchange, all within LAN_IO_MS.
static void svc_exchange(lan_svc *k, int64_t now) {
    k->busy = 1;
    k->due_ms = now + LAN_IO_MS;
    DNSServiceRef ref = NULL;
    DNSServiceErrorType err = DNSServiceResolve(&ref, kDNSServiceFlagsForceMulticast, g_wifi_index, k->name,
                                                DM_LAN_SERVICE, "local.", svc_service, k);
    if (!err && DNSServiceSetDispatchQueue(ref, g_queue)) err = kDNSServiceErr_Unknown;
    if (!err) { k->resolve = ref; return; }
    if (ref) DNSServiceRefDeallocate(ref);
    svc_done(k, 0, dns_why(err));
}

// A free entry, else the failing service that has waited longest for its next try. Validated services, services not
// tried yet and validations in flight keep their entries.
static lan_svc *svc_room(void) {
    lan_svc *victim = NULL;
    for (int i = 0; i < LAN_SVC_MAX; i++) {
        lan_svc *k = &g_svc[i];
        if (!k->name[0]) return k;
        if (!k->addr && !k->busy && k->fails && (!victim || k->due_ms > victim->due_ms)) victim = k;
    }
    return victim;
}

// Start due validations, at most LAN_OUT_MAX at once. Network.framework's C browser reports only changes, so a matching
// service that found no entry is not reported again: when one did not fit and there is room, a second short browse
// replays the current results beside the live one, at most once per LAN_RECHECK_MS.
static void svc_kick(void) {
    int64_t now = now_ms();
    int out = 0;
    for (int i = 0; i < LAN_SVC_MAX; i++) out += g_svc[i].busy;
    for (int i = 0; i < LAN_SVC_MAX && out < LAN_OUT_MAX; i++) {
        lan_svc *k = &g_svc[i];
        if (!k->name[0] || k->busy || k->due_ms > now) continue;
        svc_exchange(k, now);
        out += k->busy;
    }
    if (g_overflow && !g_refill && now >= g_refill_after && svc_room()) {
        g_refill_after = now + LAN_RECHECK_MS;
        g_refill = browse_start();
        if (g_refill) { g_overflow = 0; g_refill_due = now + LAN_IO_MS; }
    }
    schedule_work();
}

// A result of the live browse or of a replay. Both report removals; a replay's additions fill free entries, or take the
// place of a service that keeps failing.
static void svc_update(nw_browse_result_t old_r, nw_browse_result_t new_r) {
    nw_endpoint_t ep = nw_browse_result_copy_endpoint(new_r ?: old_r);
    if (!ep || nw_endpoint_get_type(ep) != nw_endpoint_type_bonjour_service) return;
    const char *name = nw_endpoint_get_bonjour_service_name(ep);
    const char *type = nw_endpoint_get_bonjour_service_type(ep), *domain = nw_endpoint_get_bonjour_service_domain(ep);
    if (!name || !type || !domain || strnlen(name, 64) == 64 ||
        (strcasecmp(type, DM_LAN_SERVICE) && strcasecmp(type, DM_LAN_SERVICE ".")) ||
        (strcasecmp(domain, "local.") && strcasecmp(domain, "local"))) return;
    __block int wifi = 0;
    if (new_r) nw_browse_result_enumerate_interfaces(new_r, ^bool(nw_interface_t iface) {
        wifi = nw_interface_get_index(iface) == g_wifi_index;
        return !wifi;
    });
    char id[17], title[17];
    nw_txt_record_t txt = wifi ? nw_browse_result_copy_txt_record_object(new_r) : nil;
    int eligible = txt_match(txt, name, id, title);
    for (int i = 0; i < LAN_SVC_MAX; i++) {
        lan_svc *k = &g_svc[i];
        if (strcmp(k->name, name)) continue;
        char proto[32];
        if (!eligible) svc_clear(k, txt && txt_value(txt, "nxproto", proto, sizeof proto) ? "txt" : "gone");
        return;
    }
    if (!eligible) return;
    lan_svc *k = svc_room();
    if (!k || k->name[0]) {   // full, or this takes a failing service's place: either way one is left for a replay
        if (!g_logged_full) fprintf(stderr, "lan: http peer table full (%d); services that do not fit wait for a replay of the browse\n", LAN_SVC_MAX);
        g_logged_full = 1;
        g_overflow = 1;
        if (!k) return;
        svc_clear(k, NULL);
    }
    svc_admit(k, name, id, title);
}

// ---------------------------------------------------------------- HTTP: start and stop on the Wi-Fi interface
static void http_stop(const char *why) {
    if (g_refill) { nw_browser_cancel(g_refill); g_refill = nil; }
    if (g_browser) { nw_browser_cancel(g_browser); g_browser = nil; }
    if (g_listener) { nw_listener_cancel(g_listener); g_listener = nil; }
    for (int i = 0; i < LAN_SVC_MAX; i++) svc_clear(&g_svc[i], why);
    for (int i = 0; i < LAN_IN_MAX; i++) if (g_in_conn[i]) { nw_connection_cancel(g_in_conn[i]); g_in_conn[i] = nil; }
    g_overflow = 0;
    g_http_due = g_refill_due = g_refill_after = 0;
    schedule_work();   // cancels the timer unless a failed probe waits to be opened again
}

static nw_browser_t browse_start(void) {
    nw_browse_descriptor_t bd = nw_browse_descriptor_create_bonjour_service(DM_LAN_SERVICE, "local.");
    nw_parameters_t params = http_params();
    if (!bd || !params) return nil;
    nw_browse_descriptor_set_include_txt_record(bd, true);
    nw_browser_t browser = nw_browser_create(bd, params);
    if (!browser) return nil;
    nw_browser_set_queue(browser, g_queue);
    nw_browser_set_browse_results_changed_handler(browser, ^(nw_browse_result_t old_r, nw_browse_result_t new_r, bool complete) {
        if (browser != g_browser && browser != g_refill) return;
        svc_update(old_r, new_r);
        if (complete) svc_kick();
    });
    nw_browser_set_state_changed_handler(browser, ^(nw_browser_state_t state, nw_error_t error) {
        if (browser == g_refill) {
            if (state != nw_browser_state_failed) return;
            nw_browser_cancel(browser);
            g_refill = nil;
            g_refill_due = 0;
            g_overflow = 1;   // the next replay comes LAN_RECHECK_MS after this one started
            schedule_work();
            return;
        }
        if (browser != g_browser) return;
        if (state == nw_browser_state_ready) access_granted();
        else if (state == nw_browser_state_failed || state == nw_browser_state_waiting)
            http_error(error, state == nw_browser_state_failed);
    });
    nw_browser_start(browser);
    return browser;
}

// The TXT this game advertises; nxlcid only when its control data lists an ID.
static nw_txt_record_t advert_txt(void) {
    nw_txt_record_t txt = nw_txt_record_create_dictionary();
    char ver[8];
    snprintf(ver, sizeof ver, "%d", DM_LAN_VERSION);
    const char *keys[][2] = { { "txtvers", "1" }, { "nxproto", DM_LAN_PROTO }, { "nxver", ver }, { "nxid", g_id }, { "nxtitle", g_title },
                              { "path", DM_LAN_HTTP_PATH }, { "nxlcid", g_lcid_text } };
    for (size_t k = 0; txt && k < sizeof keys / sizeof keys[0]; k++)
        if (keys[k][1][0]) nw_txt_record_set_key(txt, keys[k][0], (const uint8_t *)keys[k][1], strlen(keys[k][1]));
    return txt;
}

static void http_start(void) {
    if (!g_running || !g_advertise || !g_wifi || g_http_refused || g_listener || g_http_due) return;
    ensure_instance();
    if (!g_title[0]) {
        if (!g_logged_title) fprintf(stderr, "lan: http discovery disabled (missing game title ID)\n");
        g_logged_title = 1;
        return;
    }
    g_http_epoch = g_grant_epoch;
    nw_parameters_t lp = http_params();
    nw_listener_t listener = lp ? nw_listener_create(lp) : nil;
    nw_advertise_descriptor_t ad = nw_advertise_descriptor_create_bonjour_service(g_instance, DM_LAN_SERVICE, "local.");
    nw_txt_record_t txt = advert_txt();
    if (!listener || !ad || !txt) { http_error(nil, 1); return; }
    nw_advertise_descriptor_set_txt_record_object(ad, txt);
    nw_listener_set_advertise_descriptor(listener, ad);
    nw_listener_set_queue(listener, g_queue);
    nw_listener_set_new_connection_handler(listener, ^(nw_connection_t c) {
        if (g_listener != listener) { nw_connection_cancel(c); return; }
        serve(c);
    });
    nw_listener_set_state_changed_handler(listener, ^(nw_listener_state_t state, nw_error_t error) {
        if (g_listener != listener) return;
        if (state == nw_listener_state_ready) access_granted();
        else if (state == nw_listener_state_failed || state == nw_listener_state_waiting)
            http_error(error, state == nw_listener_state_failed);
    });
    g_listener = listener;
    nw_listener_start(listener);

    g_browser = browse_start();
    if (!g_browser) http_error(nil, 1);
}

// One deadline timer, re-armed to the earliest pending deadline and cancelled when nothing waits on time: an empty or
// settled browse has no wakeups; each validated peer has one recheck per LAN_RECHECK_MS.
static void schedule_work(void) {
    int64_t due = g_http_due ? g_http_due : INT64_MAX;
    if (g_probe_due && g_probe_due < due) due = g_probe_due;
    if (g_refill && g_refill_due < due) due = g_refill_due;
    for (int i = 0; i < LAN_IN_MAX; i++) if (g_in_conn[i] && g_in_due[i] < due) due = g_in_due[i];
    int out = 0;
    for (int i = 0; i < LAN_SVC_MAX; i++) out += g_svc[i].busy;
    for (int i = 0; i < LAN_SVC_MAX; i++) {
        lan_svc *k = &g_svc[i];
        if (k->name[0] && (k->busy || out < LAN_OUT_MAX) && k->due_ms < due) due = k->due_ms;
    }
    if (g_overflow && !g_refill && g_refill_after < due && svc_room()) due = g_refill_after;
    if (due == INT64_MAX) {
        if (g_tick) { dispatch_source_cancel(g_tick); g_tick = nil; }
        return;
    }
    if (!g_tick) {
        dispatch_source_t tick = dispatch_source_create(DISPATCH_SOURCE_TYPE_TIMER, 0, 0, g_queue);
        if (!tick) return;
        __weak dispatch_source_t weak = tick;
        dispatch_source_set_event_handler(tick, ^{
            if (!g_tick || g_tick != weak) return;
            int64_t now = now_ms();
            if (g_http_due && g_http_due <= now) { g_http_due = 0; http_start(); }
            if (g_probe_due && g_probe_due <= now) { g_probe_due = 0; probe_open(); }
            if (g_refill && g_refill_due <= now) {
                nw_browser_cancel(g_refill);
                g_refill = nil;
                g_refill_due = 0;
            }
            for (int i = 0; i < LAN_IN_MAX; i++) {
                if (g_in_conn[i] && g_in_due[i] <= now) in_release(g_in_conn[i]);
            }
            for (int i = 0; i < LAN_SVC_MAX; i++) {
                lan_svc *k = &g_svc[i];
                if (k->busy && k->due_ms <= now) svc_done(k, 0, "timeout");
            }
            svc_kick();
        });
        g_tick = tick;
        dispatch_resume(tick);
    }
    int64_t delay = due - now_ms();
    dispatch_source_set_timer(g_tick, dispatch_time(DISPATCH_TIME_NOW, (delay > 0 ? delay : 0) * NSEC_PER_MSEC),
                              DISPATCH_TIME_FOREVER, 100 * NSEC_PER_MSEC);
}

// ---------------------------------------------------------------- local network access probe
// One probe per route a path update offers (or that a refusal asks to watch). It ends once ready. A probe that fails
// while something waits for the grant (a refused discovery, or access seen denied) is opened again on the same route
// after LAN_RETRY_MS times its failures in a row (at most 6): with no path update on an unchanged Wi-Fi, nothing else
// would notice the grant. A new route, or the session's end, drops a pending retry. A probe that fails while nothing
// watches is opened again on the next path update.
static void probe_failed(void) {
    if (g_http_refused || g_probe_denied) {
        if (g_probe_fails < 6) g_probe_fails++;
        g_probe_due = now_ms() + (int64_t)LAN_RETRY_MS * g_probe_fails;
        schedule_work();
    } else {
        g_probe_route = (lan_if){0};
    }
}

// The probe for g_probe_route on the last path update's interface.
static void probe_open(void) {
    lan_if route = g_probe_route;
    if (!route.index || !g_path || g_probe) return;
    uint32_t ip = ntohl(route.addr), mask = ntohl(route.mask);
    uint32_t net = ip & mask, bcast = net | ~mask, dest = net + 1;
    if (dest == ip) dest++;
    if (dest >= bcast) return;   // no other address on this subnet to ask: only a new route can change that
    __block nw_interface_t iface = nil;
    nw_path_enumerate_interfaces(g_path, ^bool(nw_interface_t it) {
        if (nw_interface_get_index(it) == route.index) iface = it;
        return !iface;
    });
    nw_parameters_t params = iface ? nw_parameters_create_secure_udp(NW_PARAMETERS_DISABLE_PROTOCOL, NW_PARAMETERS_DEFAULT_CONFIGURATION) : nil;
    if (params) {
        nw_parameters_require_interface(params, iface);
        nw_parameters_set_include_peer_to_peer(params, false);
    }
    struct sockaddr_in sa = { .sin_len = sizeof sa, .sin_family = AF_INET, .sin_port = htons(9), .sin_addr.s_addr = htonl(dest) };
    nw_endpoint_t endpoint = params ? nw_endpoint_create_address((const struct sockaddr *)&sa) : nil;
    nw_connection_t probe = endpoint ? nw_connection_create(endpoint, params) : nil;
    if (!probe) { probe_failed(); return; }
    g_probe = probe;
    nw_connection_set_queue(probe, g_queue);
    nw_connection_set_state_changed_handler(probe, ^(nw_connection_state_t state, nw_error_t error) {
        (void)error;
        if (g_probe != probe) return;
        if (state == nw_connection_state_waiting || state == nw_connection_state_failed) {
            // The system can fail the first operation while the alert is on screen. Leaving the
            // connection in waiting is what retries it once the player allows access.
            nw_path_t current = nw_connection_copy_current_path(probe);
            if (current && nw_path_get_unsatisfied_reason(current) == nw_path_unsatisfied_reason_local_network_denied) {
                if (!g_logged_wait) fprintf(stderr, "lan: waiting for local network access\n");
                g_logged_wait = 1;
                g_access_wait = 1;
                g_probe_denied = 1;
            }
        }
        if (state == nw_connection_state_waiting) return;
        if (state == nw_connection_state_failed) {
            g_probe = nil;
            nw_connection_cancel(probe);
            probe_failed();
            return;
        }
        if (state != nw_connection_state_ready) return;
        g_probe_fails = 0;
        // Ready after the probe saw access denied is the grant. Only this counts: a probe that is ready at once, access already allowed, starts
        // nothing, so a missing declaration does not turn each refusal into another attempt.
        if (g_probe_denied) {
            g_probe_denied = 0;
            g_grant_epoch++;
            g_logged_wait = g_logged_http_wait = g_logged_noauth = 0;
            fprintf(stderr, "lan: local network access allowed\n");
            if (g_http_refused) { g_http_refused = 0; http_start(); }
        }
        access_granted();
        dispatch_data_t byte = dispatch_data_create(".", 1, g_queue, DISPATCH_DATA_DESTRUCTOR_DEFAULT);
        nw_connection_send(probe, byte, NW_CONNECTION_DEFAULT_MESSAGE_CONTEXT, true, ^(nw_error_t send_error) {
            (void)send_error;
            if (g_probe != probe) return;
            g_probe = nil;
            nw_connection_cancel(probe);
        });
    });
    nw_connection_start(probe);
}

static void probe_start(lan_if route) {
    if (route.index == g_probe_route.index && route.addr == g_probe_route.addr && route.mask == g_probe_route.mask) return;
    if (g_probe) { nw_connection_cancel(g_probe); g_probe = nil; }
    g_probe_route = route;
    g_probe_fails = 0;
    if (g_probe_due) { g_probe_due = 0; schedule_work(); }
    probe_open();
}

// ---------------------------------------------------------------- interfaces
// The routes the transport may use: this device's IPv4 subnets on the Wi-Fi and wired interfaces the path offers.
// Discovery uses the first Wi-Fi interface in the path's order.
static void take_interfaces(nw_path_t path, const lan_if *eligible, int neligible) {
    struct ifaddrs *list = NULL;
    lan_routes next = {0};
    lan_if wifi_route = {0};
    char wifi_name[IF_NAMESIZE] = "";
    int wifi_priority = neligible;
    if (!getifaddrs(&list)) {
        for (struct ifaddrs *p = list; p; p = p->ifa_next) {
            if (!p->ifa_addr || p->ifa_addr->sa_family != AF_INET) continue;
            uint32_t addr = ((struct sockaddr_in *)p->ifa_addr)->sin_addr.s_addr;
            // Every own address must be known to refuse it as a peer; with too many, no route at all.
            if (next.nlocal == LAN_LOCAL_MAX) { next = (lan_routes){0}; wifi_route = (lan_if){0}; break; }
            next.local[next.nlocal++] = addr;
            if (!addr || !p->ifa_name || !p->ifa_netmask || !(p->ifa_flags & IFF_UP) ||
                (p->ifa_flags & (IFF_LOOPBACK | IFF_POINTOPOINT))) continue;
            unsigned idx = if_nametoindex(p->ifa_name);
            int i = 0;
            while (i < neligible && eligible[i].index != idx) i++;
            if (!idx || i == neligible) continue;
            uint32_t mask = ((struct sockaddr_in *)p->ifa_netmask)->sin_addr.s_addr;
            if (!mask) continue;
            lan_if route = {idx, addr, mask, eligible[i].wifi};
            if (next.nif < LAN_IF_MAX) next.ifs[next.nif++] = route;
            if (route.wifi && i < wifi_priority) {
                wifi_priority = i;
                wifi_route = route;
                snprintf(wifi_name, sizeof wifi_name, "%s", p->ifa_name);
            }
        }
        freeifaddrs(list);
    }
    if (wifi_route.index) {
        // Discovery's Wi-Fi route goes first, even if aliases filled the snapshot before it.
        int i = 0;
        while (i < next.nif && (next.ifs[i].index != wifi_route.index || next.ifs[i].addr != wifi_route.addr)) i++;
        if (i == LAN_IF_MAX) i--;
        else if (i == next.nif) next.nif++;
        next.ifs[i] = next.ifs[0];
        next.ifs[0] = wifi_route;
        next.wifi_index = wifi_route.index;
    }
    pthread_mutex_lock(&g_route_lock);
    g_routes = next;
    pthread_mutex_unlock(&g_route_lock);
    int wifi_same = wifi_route.addr == g_wifi_addr && wifi_route.mask == g_wifi_mask && wifi_route.index == g_wifi_index;
    if (!wifi_same) {
        if (g_wifi) http_stop("interface");
        g_http_refused = g_logged_noauth = 0;   // a new interface gets one new attempt
        g_wifi = nil;
        if (wifi_route.index) nw_path_enumerate_interfaces(path, ^bool(nw_interface_t iface) {
            if (nw_interface_get_index(iface) == wifi_route.index) g_wifi = iface;
            return !g_wifi;
        });
        g_wifi_index = g_wifi ? wifi_route.index : 0;
        g_wifi_addr = g_wifi ? wifi_route.addr : 0;
        g_wifi_mask = g_wifi ? wifi_route.mask : 0;
        atomic_store(&g_wifi_config, ((uint64_t)g_wifi_addr << 32) | g_wifi_mask);
        snprintf(g_wifi_name, sizeof g_wifi_name, "%s", g_wifi ? wifi_name : "");
        if (g_wifi) {
            char ip[INET_ADDRSTRLEN];
            if (g_advertise) fprintf(stderr, "lan: on-link %s %s/%d wifi\n", g_wifi_name, ip_text(g_wifi_addr, ip), prefix_of(g_wifi_mask));   // the launcher's access-only session does not discover
            g_wifi_said = 0;
        } else if (g_advertise && !g_wifi_said) {
            fprintf(stderr, "lan: on-link none (no Wi-Fi IPv4 address); http discovery waits for one\n");
            g_wifi_said = 1;
        }
    }
    for (int i = 0; i < LAN_SVC_MAX; i++) {
        if (g_svc[i].addr && !on_wifi(g_svc[i].addr)) svc_publish(&g_svc[i], 0, "interface");
    }
    parse_explicit();
    http_start();
    probe_start(next.ifs[0]);
}

static void apply_path(nw_path_t path) {
    g_path = path;
    __block struct { lan_if ifs[LAN_IF_MAX]; int n; } box = {0};
    nw_path_enumerate_interfaces(path, ^bool(nw_interface_t iface) {
        nw_interface_type_t kind = nw_interface_get_type(iface);
        if ((kind == nw_interface_type_wifi || kind == nw_interface_type_wired) && box.n < LAN_IF_MAX)
            box.ifs[box.n++] = (lan_if){.index = nw_interface_get_index(iface), .wifi = kind == nw_interface_type_wifi};
        return true;
    });
    take_interfaces(path, box.ifs, box.n);
}

// ---------------------------------------------------------------- session
static void session_stop(void) {
    if (!g_running && !g_monitor && !g_probe) return;
    g_running = 0;
    g_advertise = 0;
    g_probe_fails = 0;
    g_probe_due = 0;
    http_stop(NULL);   // and with nothing else due, the timer
    g_wifi = nil;
    g_wifi_index = g_wifi_addr = g_wifi_mask = 0;
    atomic_store(&g_wifi_config, 0);
    g_wifi_name[0] = 0;
    g_http_refused = g_access_wait = g_probe_denied = 0;
    g_path = nil;
    nw_connection_t probe = g_probe;
    g_probe = nil;
    if (probe) nw_connection_cancel(probe);
    g_probe_route = (lan_if){0};
    if (g_monitor) { nw_path_monitor_cancel(g_monitor); g_monitor = nil; }
    g_nexplicit = g_ncached = 0;
    pthread_mutex_lock(&g_route_lock);
    g_routes = (lan_routes){0};
    pthread_mutex_unlock(&g_route_lock);
}

static void session_begin(int advertise) {
    if (!lan_wanted()) return;
    if (g_running) {
        if (advertise && !g_advertise) {   // the iOS launcher's session, which the game takes over
            g_advertise = 1;
            fprintf(stderr, "lan: discovery http\n");
            if (g_wifi) {
                char ip[INET_ADDRSTRLEN];
                fprintf(stderr, "lan: on-link %s %s/%d wifi\n", g_wifi_name, ip_text(g_wifi_addr, ip), prefix_of(g_wifi_mask));
            }
            http_start();
        }
        return;
    }
    nw_path_monitor_t mon = nw_path_monitor_create();
    if (!mon) return;
    g_running = 1;
    g_advertise = advertise;
    g_http_refused = g_access_wait = g_probe_denied = 0;
    g_grant_epoch = g_http_epoch = 0;
    g_logged_peer = g_logged_noauth = g_logged_http_wait = g_logged_wait = g_logged_title = g_logged_full = g_logged_fail = 0;
    g_wifi_said = g_explicit_said = 0;
    if (advertise) fprintf(stderr, "lan: discovery http\n");
    g_monitor = mon;
    nw_path_monitor_set_queue(mon, g_queue);
    nw_path_monitor_set_update_handler(mon, ^(nw_path_t path) {
        if (!g_running || g_monitor != mon) return;
        apply_path(path);
    });
    nw_path_monitor_start(mon);
}

void dm_lan_discovery_start(void) { if (lan_wanted()) on_queue_sync(lan_queue(), ^{ session_begin(1); }); }
void dm_lan_request_access(void) { if (lan_wanted()) on_queue_sync(lan_queue(), ^{ session_begin(0); }); }
void dm_lan_discovery_stop(void) {
    dispatch_queue_t q = lan_queue_if_made();
    if (q) on_queue_sync(q, ^{ session_stop(); });
}

// The session's end (DM_END_STOP): the discovery stops as dm_lan_discovery_stop does, then its queue is suspended for good: the cancelled
// connections, browsers and DNS-SD references still answer on it (their cancelled state), and none of that runs in the image once it is dormant
static void lan_end(void) {
    dm_lan_discovery_stop();
    dispatch_queue_t q = lan_queue_if_made();
    if (q) dispatch_suspend(q);
}

int dm_lan_wifi_ipconfig(uint32_t *address, uint32_t *mask) {
    uint64_t config = atomic_load(&g_wifi_config);
    if (!config) return -1;
    if (address) *address = (uint32_t)(config >> 32);
    if (mask) *mask = (uint32_t)config;
    return 0;
}

size_t dm_lan_peer_addresses(uint32_t *out, size_t capacity) {
    if (capacity && !out) return 0;
    if (!lan_wanted()) return 0;
    dispatch_queue_t q = lan_queue_if_made();
    if (!q) return 0;
    __block size_t n = 0;
    on_queue_sync(q, ^{
        if (!g_running) return;
        size_t have = (size_t)g_ncached;
        n = capacity && capacity < have ? capacity : have;
        if (capacity) for (size_t i = 0; i < n; i++) out[i] = g_cached[i];
    });
    return n;
}

void dm_lan_apply_saved_peers(void) {
    if (!lan_wanted()) return;
    if (!getenv("DM_LAN_PEERS")) {
        const char *ignore = getenv("DM_SAVED_CHOICES");
        CFBundleRef bundle = CFBundleGetMainBundle();
        CFStringRef domain = bundle ? CFBundleGetIdentifier(bundle) : NULL;
        if (!(ignore && !strcmp(ignore, "0")) && domain) {
            CFPreferencesAppSynchronize(domain);
            CFPropertyListRef value = CFPreferencesCopyAppValue(CFSTR("launcher.DM_LAN_PEERS"), domain);
            if (value) {
                if (CFGetTypeID(value) == CFStringGetTypeID()) {
                    char buf[256];
                    if (CFStringGetCString((CFStringRef)value, buf, sizeof buf, kCFStringEncodingUTF8) && buf[0]) setenv("DM_LAN_PEERS", buf, 0);
                }
                CFRelease(value);
            }
        }
    }
    dispatch_queue_t q = lan_queue_if_made();
    if (q) on_queue_sync(q, ^{ if (g_running) parse_explicit(); });
}

const dm_lan_hooks_t *dm_lan_hooks(void) {
    static const dm_lan_hooks_t hooks = {
        .start = dm_lan_discovery_start,
        .peer_interface = dm_lan_peer_interface,
        .peer_addresses = dm_lan_peer_addresses,
        .wifi_ipconfig = dm_lan_wifi_ipconfig,
    };
    return &hooks;
}
