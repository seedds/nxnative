// nn::ldn (local wireless): outside DM_NETWORK=lan or vlan (or after the room is gone), the answers of a console whose wireless communication is off (airplane mode): every call returns
// 0x2ECB (2203-0023), the state stays 0/None, nifm and settings report wireless off, and no sockets or threads are made. That Result is the one a game's local
// play layer tells apart and shows its own "local communication is unavailable" message for (Clubhouse Games: 51 Worldwide Classics checks Initialize's
// result for 0x2ECB and 0x30CB and sends any other failure to the error applet). yuzu and its successors answer it for no network interface.
// Under DM_NETWORK=lan, runs both Access Point (host) and Station (joiner) roles over the standard ldn_mitm LAN protocol (UDP/TCP port 11452, 12-byte magic 0x11451400 header,
// zero-run compression, Scan/ScanResp/Connect/SyncNetwork). Interoperates with other nxnative instances on Wi-Fi (discovered via lan_discovery.m or DM_LAN_PEERS) and with
// Switches running spacemeowx2/ldn_mitm. On-link LAN isolation (IP_TTL=1, IP_BOUND_IF / IP_PKTINFO interface pinning, on-link peer admission via dm_net_lan_peer_interface) matches hle_net_backend.c.
//
// Station wire verification and ACNH 3.0.3 diagnosis (pctl, nifm local mode, friends PlayHistoryRegistrationKey): PR #871 (Skeletron72).
#include "hle.h"
#include "net_socket.h"
#include "net_vlan.h"
#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <netinet/in.h>
#include <poll.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <unistd.h>
__attribute__((weak)) void dm_end_on(int stage, const char *what, void (*fn)(void)) { (void)stage; (void)what; (void)fn; }   // hle_dormant.c; t_ldn links this file alone
static void ldn_wake(void);
static void ldn_end(void);

// Horizon nn::ldn ABI layouts (switchbrew / libnx / ldn_mitm)
typedef struct { uint8_t raw[6]; } ldn_mac;
typedef struct { uint8_t length; char raw[33]; } ldn_ssid;
typedef struct {
    ldn_mac bssid;
    ldn_ssid ssid;
    int16_t channel;
    int8_t link_level;
    uint8_t network_type;
    uint32_t reserved;
} ldn_common;
typedef struct {
    uint32_t ipv4;   // host byte order, as Horizon nn::ldn::Ipv4Address and ldn_mitm report it
    ldn_mac mac;
    int8_t node_id;
    int8_t is_connected;
    char user_name[33];
    uint8_t reserved1;
    int16_t lc_version;
    uint8_t reserved2[16];
} ldn_node;
typedef struct {
    uint8_t security_param[16];
    uint16_t security_mode;
    uint8_t accept_policy;
    uint8_t reserved1[3];
    uint8_t node_count_max;
    uint8_t node_count;
    ldn_node nodes[8];
    uint16_t reserved2;
    uint16_t adv_size;
    uint8_t adv[384];
    uint8_t reserved3[148];
} ldn_ldn;
typedef struct { uint64_t lcid; uint8_t reserved1[2]; uint16_t scene_id; uint8_t reserved2[4]; } ldn_intent;
typedef struct { uint64_t high, low; } ldn_session;
typedef struct { ldn_intent intent; ldn_session session; } ldn_netid;
typedef struct { ldn_netid id; ldn_common common; ldn_ldn ldn; } ldn_netinfo;
typedef struct {
    ldn_netid id;
    uint32_t network_type;
    ldn_mac bssid;
    ldn_ssid ssid;
    uint8_t reserved[16];
    uint32_t flag;
} ldn_filter;
typedef struct {
    ldn_intent intent;
    int16_t channel;
    int8_t node_count_max;
    uint8_t reserved1;
    uint16_t lc_version;
    uint8_t reserved2[10];
} ldn_netcfg;
typedef struct { uint16_t security_mode, passphrase_size; uint8_t passphrase[64]; } ldn_seccfg;
typedef struct { uint8_t data[16]; ldn_session session; } ldn_secprm;
typedef struct { char user_name[33]; uint8_t reserved[15]; } ldn_usercfg;
typedef struct { uint8_t state_change; uint8_t reserved[7]; } ldn_node_update;

_Static_assert(sizeof(ldn_mac) == 6, "MacAddress");
_Static_assert(sizeof(ldn_ssid) == 34, "Ssid");
_Static_assert(sizeof(ldn_common) == 0x30, "CommonNetworkInfo");
_Static_assert(sizeof(ldn_node) == 0x40, "NodeInfo");
_Static_assert(sizeof(ldn_ldn) == 0x430, "LdnNetworkInfo");
_Static_assert(sizeof(ldn_netinfo) == 0x480, "NetworkInfo");
_Static_assert(sizeof(ldn_filter) == 0x60, "ScanFilter");
_Static_assert(sizeof(ldn_netcfg) == 0x20, "NetworkConfig");
_Static_assert(sizeof(ldn_seccfg) == 0x44, "SecurityConfig");
_Static_assert(sizeof(ldn_secprm) == 0x20, "SecurityParameter");
_Static_assert(sizeof(ldn_usercfg) == 0x30, "UserConfig");
_Static_assert(sizeof(ldn_node_update) == 8, "NodeLatestUpdate");

enum {
    LDN_NONE = 0,
    LDN_INIT = 1,
    LDN_AP = 2,
    LDN_AP_CREATED = 3,
    LDN_STA = 4,
    LDN_STA_CONNECTED = 5,
};
enum { LDN_PKT_SCAN = 0, LDN_PKT_SCANRESP = 1, LDN_PKT_CONNECT = 2, LDN_PKT_SYNC = 3 };
enum { LDN_PORT = 11452, LDN_HDR = 12, LDN_BUF = 2048, LDN_MAX_PAYLOAD = 1536, LDN_MAX_FILTER = 8, LDN_MAX_CLIENTS = 7 };
enum { LDN_MAGIC = 0x11451400u };
enum { LDN_FILTER_LCID = 1, LDN_FILTER_SESSION = 2, LDN_FILTER_NETTYPE = 4, LDN_FILTER_BSSID = 8, LDN_FILTER_SSID = 16, LDN_FILTER_SCENE = 32 };
enum { LDN_POLICY_ACCEPT = 0, LDN_POLICY_DENY = 1, LDN_POLICY_BLACKLIST = 2, LDN_POLICY_WHITELIST = 3 };
enum { LDN_CHANGE_NONE = 0, LDN_CHANGE_CONNECT = 1, LDN_CHANGE_DISCONNECT = 2, LDN_CHANGE_BOTH = 3 };
enum {
    LDN_RES_INVALID_STATE = (32u << 9) | 203u,   // 0x40CB
    LDN_RES_CONNECT_FAILED = (65u << 9) | 203u,  // 0x82CB
    LDN_RES_INVALID_ARG = (96u << 9) | 203u,     // 0xC0CB
    LDN_RES_WIRELESS_OFF = (23u << 9) | 203u,    // 0x2ECB, 2203-0023: wireless communication is off (airplane mode)
};

typedef struct {
    int fd;
    int accepted;
    int node_slot;   // 1..7 once accepted, else -1
    uint32_t peer_ip_n;
    uint64_t opened_ms;
    uint8_t rb[LDN_BUF * 2];
    size_t rn;
} ldn_client;

typedef struct {
    pthread_mutex_t mu;
    pthread_cond_t cond;
    int state;
    int disconnect_reason;
    int controller_restriction;
    void *state_ev;
    ldn_netinfo info;
    uint8_t node_changes[8];
    ldn_mac accept_filter[LDN_MAX_FILTER];
    int accept_filter_count;
    // AP server state (all sockets owned exclusively by ap_thread while ap_running != 0)
    int ap_running, ap_stop, ap_sync_dirty;
    int ap_wake[2];
    pthread_t ap_thread;
    uint8_t ap_reject_mask;
    uint16_t bound_port;   // actual port bound by AP (LDN_PORT in production, ephemeral or configured in tests)
    // Station reader state (sta_fd owned exclusively by sta_thread while sta_running != 0)
    int sta_running, sta_stop, sta_fd;
    int sta_wake[2];
    pthread_t sta_thread;
    // Test overrides (0 in production)
    int test_loopback;
    int test_no_broadcast;
    uint16_t test_port;
    uint32_t test_local_ip_n, test_mask_n, test_scan_ip_n;
    uint64_t test_default_lcid;
    int test_scan_ms;
    // Bounded runtime diagnostic budgets (reset on Initialize)
    _Atomic int log_scan, log_ap_scan, log_adv;
} ldn_ctx;

static ldn_ctx g_ldn = {
    .mu = PTHREAD_MUTEX_INITIALIZER,
    .cond = PTHREAD_COND_INITIALIZER,
    .ap_wake = {-1, -1},
    .sta_fd = -1,
    .sta_wake = {-1, -1},
};

static uint64_t ldn_now_ms(void) {
    struct timeval tv;
    gettimeofday(&tv, NULL);
    return (uint64_t)tv.tv_sec * 1000ull + (uint64_t)tv.tv_usec / 1000ull;
}

static void ldn_make_mac(uint32_t ip_h, ldn_mac *out) {
    out->raw[0] = 0x02;
    out->raw[1] = 0x00;
    out->raw[2] = (uint8_t)(ip_h >> 24);
    out->raw[3] = (uint8_t)(ip_h >> 16);
    out->raw[4] = (uint8_t)(ip_h >> 8);
    out->raw[5] = (uint8_t)ip_h;
}

static int ldn_mac_zero(const ldn_mac *m) {
    for (int i = 0; i < 6; i++) if (m->raw[i]) return 0;
    return 1;
}

static void ldn_mark_change(uint8_t *slot, uint8_t bit) {
    *slot = (uint8_t)((*slot | bit) & 3u);
}

static void ldn_wake_pipe(int fd) {
    if (fd >= 0) { uint8_t b = 1; (void)write(fd, &b, 1); }
}

static void ldn_drain_pipe(int fd) {
    uint8_t buf[64];
    while (read(fd, buf, sizeof buf) > 0) {}
}

static int ldn_open_pipe(int p[2]) {
    if (pipe(p) < 0) return -1;
    for (int i = 0; i < 2; i++) {
        int fl = fcntl(p[i], F_GETFL);
        if (fl < 0 || fcntl(p[i], F_SETFL, fl | O_NONBLOCK) < 0 || fcntl(p[i], F_SETFD, FD_CLOEXEC) < 0) {
            close(p[0]); close(p[1]); p[0] = p[1] = -1; return -1;
        }
    }
    return 0;
}

static void ldn_close_pipe(int p[2]) {
    if (p[0] >= 0) { close(p[0]); p[0] = -1; }
    if (p[1] >= 0) { close(p[1]); p[1] = -1; }
}

static int ldn_set_sock_defaults(int fd, int is_tcp) {
    int one = 1;
    int fl = fcntl(fd, F_GETFL);
    if (fl < 0 || fcntl(fd, F_SETFL, fl | O_NONBLOCK) < 0 || fcntl(fd, F_SETFD, FD_CLOEXEC) < 0) return -1;
    if (setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &one, sizeof one) < 0) return -1;
    if (setsockopt(fd, IPPROTO_IP, IP_TTL, &one, sizeof one) < 0) return -1;
    (void)is_tcp;
    return 0;
}

static int ldn_local_ip(const ldn_ctx *ctx, uint32_t *ip_n, uint32_t *mask_n) {
    if (ctx->test_loopback) {
        if (ip_n) *ip_n = ctx->test_local_ip_n ? ctx->test_local_ip_n : htonl(INADDR_LOOPBACK);
        if (mask_n) *mask_n = ctx->test_mask_n ? ctx->test_mask_n : htonl(0xff000000u);
        return 0;
    }
    if (dm_net_vlan()) return dm_vlan_config(ip_n, mask_n);
    uint32_t ip = 0, mask = 0;
    if (dm_net_ipconfig(&ip, &mask) || !ip) return -1;
    if (ip_n) *ip_n = ip;
    if (mask_n) *mask_n = mask ? mask : htonl(0xffffff00u);
    return 0;
}

static int ldn_peer_allowed(const ldn_ctx *ctx, uint32_t ip_n) {
    if (ctx->test_loopback) return (ntohl(ip_n) >> 24) == 127;
    if (dm_net_vlan()) return dm_vlan_member(ip_n) && !dm_vlan_broadcast(ip_n);
    return dm_net_lan_peer_interface(ip_n) != 0;
}

// ApplicationControlProperty::LocalCommunicationId[0] (control.nacp +0x30B0, little-endian u64):
// Horizon resolves nn::ldn AutoLocalCommunicationId (-1) to this entry so cross-version titles
// advertise and filter on their shared ID; falls back to DM_GAME_PROGRAM_ID when absent or zero.
enum { NACP_LOCAL_COMM_ID = 0x30b0 };

static uint64_t ldn_resolve_lcid(const ldn_ctx *ctx, uint64_t lcid) {
    if (lcid != UINT64_MAX) return lcid;
    if (ctx->test_default_lcid) return ctx->test_default_lcid;
    uint64_t nacp_lcid = 0;
    if (dm_control_read(NACP_LOCAL_COMM_ID, &nacp_lcid, sizeof nacp_lcid, NULL, 0) == 0 && nacp_lcid)
        return nacp_lcid;
    return DM_GAME_PROGRAM_ID;
}

static const char *ldn_ip_str(uint32_t ip_n, char buf[INET_ADDRSTRLEN]) {
    struct in_addr a = {.s_addr = ip_n};
    return inet_ntop(AF_INET, &a, buf, INET_ADDRSTRLEN) ? buf : "?";
}

// ---------- ldn_mitm LAN wire codec (12-byte header + zero-run compression) ----------
static int ldn_compress(const uint8_t *in, size_t n, uint8_t *out, size_t *on) {
    size_t i = 0, o = 0, cap = *on;
    while (i < n) {
        uint8_t c = in[i++];
        if (c) {
            if (o >= cap) return -1;
            out[o++] = c;
        } else {
            unsigned cnt = 0;
            while (i < n && !in[i] && cnt < 255) { cnt++; i++; }
            if (o + 2 > cap) return -1;
            out[o++] = 0;
            out[o++] = (uint8_t)cnt;
        }
    }
    *on = o;
    return 0;
}

static int ldn_decompress(const uint8_t *in, size_t n, uint8_t *out, size_t *on) {
    size_t i = 0, o = 0, cap = *on;
    while (i < n) {
        if (o >= cap) return -1;
        uint8_t c = in[i++];
        out[o++] = c;
        if (!c) {
            if (i >= n) return -1;
            unsigned cnt = in[i++];
            if (cnt > cap - o) return -1;
            if (cnt) { memset(out + o, 0, cnt); o += cnt; }
        }
    }
    *on = o;
    return 0;
}

static int ldn_encode(int type, const void *data, size_t size, uint8_t *out, size_t cap, size_t *out_len) {
    if (size > LDN_MAX_PAYLOAD || cap < LDN_HDR) return -1;
    uint8_t body[LDN_BUF];
    size_t blen = size;
    uint8_t comp = 0;
    if (size) {
        size_t on = sizeof body;
        if (!ldn_compress(data, size, body, &on) && on < size && on <= LDN_BUF - LDN_HDR) {
            comp = 1;
            blen = on;
        } else if (size <= LDN_BUF - LDN_HDR) {
            memcpy(body, data, size);
        } else {
            return -1;
        }
    }
    if (LDN_HDR + blen > cap) return -1;
    uint32_t magic = LDN_MAGIC;
    uint16_t len = (uint16_t)blen;
    uint16_t dlen = comp ? (uint16_t)size : 0;
    memcpy(out, &magic, 4);
    out[4] = (uint8_t)type;
    out[5] = comp;
    memcpy(out + 6, &len, 2);
    memcpy(out + 8, &dlen, 2);
    out[10] = 0;
    out[11] = 0;
    if (blen) memcpy(out + LDN_HDR, body, blen);
    *out_len = LDN_HDR + blen;
    return 0;
}

// Returns >0 bytes consumed, 0 if more bytes are needed, -1 on malformed packet.
static int ldn_parse(const uint8_t *buf, size_t n, int *type, uint8_t *out, size_t out_cap, size_t *out_len) {
    if (n < LDN_HDR) return 0;
    uint32_t magic = 0;
    uint16_t len = 0, dlen = 0;
    memcpy(&magic, buf, 4);
    if (magic != LDN_MAGIC) return -1;
    memcpy(&len, buf + 6, 2);
    memcpy(&dlen, buf + 8, 2);
    if (len > LDN_BUF - LDN_HDR) return -1;
    if (n < LDN_HDR + (size_t)len) return 0;
    uint8_t comp = buf[5];
    if (comp > 1) return -1;
    if (comp) {
        if (dlen > LDN_MAX_PAYLOAD || dlen > out_cap) return -1;
        size_t on = out_cap;
        if (ldn_decompress(buf + LDN_HDR, len, out, &on) || on != dlen) return -1;
        *out_len = on;
    } else {
        if (len > LDN_MAX_PAYLOAD || len > out_cap) return -1;
        if (len) memcpy(out, buf + LDN_HDR, len);
        *out_len = len;
    }
    *type = buf[4];
    return (int)(LDN_HDR + len);
}

static int ldn_send_tcp(int fd, int type, const void *data, size_t size, int guest_wait) {
    uint8_t pkt[LDN_BUF];
    size_t plen = 0;
    if (ldn_encode(type, data, size, pkt, sizeof pkt, &plen)) return -1;
    size_t sent = 0;
    uint64_t deadline = ldn_now_ms() + 500;
    while (sent < plen) {
        ssize_t w = send(fd, pkt + sent, plen - sent, MSG_DONTWAIT);
        if (w > 0) { sent += (size_t)w; continue; }
        if (w < 0 && errno == EINTR) continue;
        if (w < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) {
            uint64_t now = ldn_now_ms();
            if (now >= deadline) return -1;
            struct pollfd p = {.fd = fd, .events = POLLOUT};
            int wait_ms = (int)(deadline - now < 50 ? deadline - now : 50);
            if (guest_wait) dm_thread_native_wait(1);
            int r = poll(&p, 1, wait_ms);
            if (guest_wait) dm_thread_native_wait(0);
            if (r < 0 && errno != EINTR) return -1;
            continue;
        }
        return -1;
    }
    return 0;
}

typedef union {
    struct cmsghdr align;
    unsigned char bytes[CMSG_SPACE(sizeof(struct in_pktinfo))];
} ldn_pktinfo;

static ssize_t ldn_recvfrom(const ldn_ctx *ctx, int fd, void *buf, size_t size, struct sockaddr_in *from, socklen_t *flen) {
    if (ctx->test_loopback || !dm_net_vlan()) return recvfrom(fd, buf, size, MSG_DONTWAIT, (struct sockaddr *)from, flen);
    *from = (struct sockaddr_in){.sin_len = sizeof *from, .sin_family = AF_INET};
    *flen = sizeof *from;
    return dm_vlan_recvfrom(fd, buf, size, MSG_DONTWAIT, &from->sin_addr.s_addr, &from->sin_port);
}

static int ldn_send_udp(const ldn_ctx *ctx, int fd, int type, const void *data, size_t size,
                        const struct sockaddr_in *to, unsigned ifindex, uint32_t src_ip_n) {
    uint8_t pkt[LDN_BUF];
    size_t plen = 0;
    if (ldn_encode(type, data, size, pkt, sizeof pkt, &plen)) { errno = EINVAL; return -1; }
    if (!ctx->test_loopback && dm_net_vlan()) return dm_vlan_sendto(fd, pkt, plen, MSG_DONTWAIT, to->sin_addr.s_addr, to->sin_port) < 0 ? -1 : 0;
    if (!ctx->test_loopback && (ifindex || src_ip_n)) {
        struct iovec io = {pkt, plen};
        ldn_pktinfo control = {0};
        struct msghdr msg = {
            .msg_name = (void *)to,
            .msg_namelen = sizeof *to,
            .msg_iov = &io,
            .msg_iovlen = 1,
            .msg_control = control.bytes,
            .msg_controllen = sizeof control.bytes,
        };
        struct cmsghdr *cmsg = CMSG_FIRSTHDR(&msg);
        cmsg->cmsg_len = CMSG_LEN(sizeof(struct in_pktinfo));
        cmsg->cmsg_level = IPPROTO_IP;
        cmsg->cmsg_type = IP_PKTINFO;
        struct in_pktinfo info = {.ipi_ifindex = ifindex, .ipi_spec_dst.s_addr = ifindex ? 0u : src_ip_n};
        memcpy(CMSG_DATA(cmsg), &info, sizeof info);
        return sendmsg(fd, &msg, MSG_DONTWAIT) < 0 ? -1 : 0;
    }
    return sendto(fd, pkt, plen, MSG_DONTWAIT, (const struct sockaddr *)to, sizeof *to) < 0 ? -1 : 0;
}

static void ldn_sanitize_netinfo(ldn_netinfo *ni, uint32_t fallback_host_ip_h) {
    if (ni->common.ssid.length > 32) ni->common.ssid.length = 32;
    ni->common.ssid.raw[32] = 0;
    if (ni->ldn.node_count_max > 8) ni->ldn.node_count_max = 8;
    if (ni->ldn.node_count > 8) ni->ldn.node_count = 8;
    if (ni->ldn.adv_size > sizeof ni->ldn.adv) ni->ldn.adv_size = sizeof ni->ldn.adv;
    for (int i = 0; i < 8; i++) ni->ldn.nodes[i].user_name[32] = 0;
    if (fallback_host_ip_h && ni->ldn.node_count > 0 && !ni->ldn.nodes[0].ipv4) ni->ldn.nodes[0].ipv4 = fallback_host_ip_h;
}

static int ldn_filter_matches(const ldn_ctx *ctx, const ldn_filter *f, const ldn_netinfo *ni, int is_private) {
    if (!f) return 1;
    uint32_t flag = is_private ? f->flag : (f->flag & ~(uint32_t)LDN_FILTER_BSSID);
    if ((flag & LDN_FILTER_LCID) && ldn_resolve_lcid(ctx, f->id.intent.lcid) != ldn_resolve_lcid(ctx, ni->id.intent.lcid)) return 0;
    if ((flag & LDN_FILTER_SESSION) &&
        (f->id.session.high != ni->id.session.high || f->id.session.low != ni->id.session.low)) return 0;
    if ((flag & LDN_FILTER_NETTYPE) && !(f->network_type & ni->common.network_type)) return 0;
    if ((flag & LDN_FILTER_BSSID) && memcmp(f->bssid.raw, ni->common.bssid.raw, 6)) return 0;
    if (flag & LDN_FILTER_SSID) {
        size_t slen = f->ssid.length <= 32 ? f->ssid.length : 32;
        if (f->ssid.length != ni->common.ssid.length || memcmp(f->ssid.raw, ni->common.ssid.raw, slen)) return 0;
    }
    if ((flag & LDN_FILTER_SCENE) && f->id.intent.scene_id != ni->id.intent.scene_id) return 0;
    return 1;
}

static int ldn_mac_in_filter(const ldn_ctx *ctx, const ldn_mac *m) {
    for (int i = 0; i < ctx->accept_filter_count; i++)
        if (!memcmp(ctx->accept_filter[i].raw, m->raw, 6)) return 1;
    return 0;
}

// ---------- Room peer roster for hle_net_backend.c UDP broadcast fanout ----------
static size_t ldn_ctx_room_peers(ldn_ctx *ctx, uint32_t *out, size_t cap) {
    if (!out || !cap) return 0;
    uint32_t self_ip = 0;
    (void)ldn_local_ip(ctx, &self_ip, NULL);
    uint32_t self_h = ntohl(self_ip);
    size_t n = 0;
    dm_host_mutex_lock(&ctx->mu);
    if (ctx->state == LDN_AP_CREATED || ctx->state == LDN_STA_CONNECTED) {
        for (int i = 0; i < 8 && n < cap; i++) {
            const ldn_node *nd = &ctx->info.ldn.nodes[i];
            if (!nd->is_connected || !nd->ipv4 || nd->ipv4 == self_h) continue;
            uint32_t ip_n = htonl(nd->ipv4);
            int dup = 0;
            for (size_t j = 0; j < n; j++) if (out[j] == ip_n) { dup = 1; break; }
            if (!dup) out[n++] = ip_n;
        }
    }
    pthread_mutex_unlock(&ctx->mu);
    return n;
}

static size_t ldn_global_room_peers(uint32_t *out, size_t cap) {
    return ldn_ctx_room_peers(&g_ldn, out, cap);
}

// ---------- Access Point worker thread ----------
typedef struct {
    ldn_ctx *ctx;
    int udp_fd;
    int tcp_fd;
} ldn_ap_arg;

static void ldn_ap_broadcast_sync(ldn_client clients[LDN_MAX_CLIENTS], const ldn_netinfo *snap) {
    for (int i = 0; i < LDN_MAX_CLIENTS; i++) {
        if (clients[i].fd >= 0 && clients[i].accepted)
            (void)ldn_send_tcp(clients[i].fd, LDN_PKT_SYNC, snap, sizeof *snap, 0);
    }
}

static void ldn_ap_drop_client(ldn_ctx *ctx, ldn_client clients[LDN_MAX_CLIENTS], int ci) {
    ldn_client *c = &clients[ci];
    if (c->fd >= 0) { close(c->fd); c->fd = -1; }
    int slot = c->node_slot;
    int was_accepted = c->accepted;
    c->accepted = 0;
    c->node_slot = -1;
    c->rn = 0;
    if (!was_accepted || slot < 1 || slot > 7) return;
    ldn_netinfo snap;
    void *ev = NULL;
    pthread_mutex_lock(&ctx->mu);
    if (ctx->info.ldn.nodes[slot].is_connected) {
        memset(&ctx->info.ldn.nodes[slot], 0, sizeof ctx->info.ldn.nodes[slot]);
        ctx->info.ldn.nodes[slot].node_id = (int8_t)slot;
        if (ctx->info.ldn.node_count > 1) ctx->info.ldn.node_count--;
        ldn_mark_change(&ctx->node_changes[slot], LDN_CHANGE_DISCONNECT);
    }
    snap = ctx->info;
    ev = ctx->state_ev;
    pthread_mutex_unlock(&ctx->mu);
    ldn_ap_broadcast_sync(clients, &snap);
    if (ev) hle_signal_system_event(ev);
}

static int ldn_ap_accept_node(ldn_ctx *ctx, ldn_client clients[LDN_MAX_CLIENTS], int ci, const ldn_node *req) {
    ldn_client *c = &clients[ci];
    ldn_mac mac = req->mac;
    uint32_t ip_h = ctx->test_loopback && req->ipv4 ? req->ipv4 : ntohl(c->peer_ip_n);
    if (ldn_mac_zero(&mac)) ldn_make_mac(ip_h, &mac);

    ldn_netinfo snap;
    void *ev = NULL;
    int slot = -1;
    pthread_mutex_lock(&ctx->mu);
    if (ctx->state != LDN_AP_CREATED) { pthread_mutex_unlock(&ctx->mu); return -1; }
    uint8_t policy = ctx->info.ldn.accept_policy;
    int allowed = 1;
    if (policy == LDN_POLICY_DENY) allowed = 0;
    else if (policy == LDN_POLICY_BLACKLIST && ldn_mac_in_filter(ctx, &mac)) allowed = 0;
    else if (policy == LDN_POLICY_WHITELIST && !ldn_mac_in_filter(ctx, &mac)) allowed = 0;
    if (allowed && ctx->info.ldn.node_count < ctx->info.ldn.node_count_max) {
        int lim = ctx->info.ldn.node_count_max <= 8 ? ctx->info.ldn.node_count_max : 8;
        for (int i = 1; i < lim; i++) {
            if (!ctx->info.ldn.nodes[i].is_connected) { slot = i; break; }
        }
    }
    if (slot < 1) { pthread_mutex_unlock(&ctx->mu); return -1; }
    ldn_node *dst = &ctx->info.ldn.nodes[slot];
    memset(dst, 0, sizeof *dst);
    dst->ipv4 = ip_h;
    dst->mac = mac;
    dst->node_id = (int8_t)slot;
    dst->is_connected = 1;
    memcpy(dst->user_name, req->user_name, 32);
    dst->user_name[32] = 0;
    dst->lc_version = req->lc_version;
    ctx->info.ldn.node_count++;
    ldn_mark_change(&ctx->node_changes[slot], LDN_CHANGE_CONNECT);
    snap = ctx->info;
    ev = ctx->state_ev;
    pthread_mutex_unlock(&ctx->mu);

    c->accepted = 1;
    c->node_slot = slot;
    ldn_ap_broadcast_sync(clients, &snap);
    if (ev) hle_signal_system_event(ev);
    return 0;
}

static void *ldn_ap_thread(void *raw) {
    ldn_ap_arg *arg = raw;
    ldn_ctx *ctx = arg->ctx;
    int udp_fd = arg->udp_fd;
    int tcp_fd = arg->tcp_fd;
    free(arg);

    ldn_client clients[LDN_MAX_CLIENTS];
    for (int i = 0; i < LDN_MAX_CLIENTS; i++) {
        memset(&clients[i], 0, sizeof clients[i]);
        clients[i].fd = -1;
        clients[i].node_slot = -1;
    }

    uint8_t body[LDN_BUF];
    for (;;) {
        pthread_mutex_lock(&ctx->mu);
        int stop = ctx->ap_stop;
        int dirty = ctx->ap_sync_dirty;
        uint8_t reject_mask = ctx->ap_reject_mask;
        ctx->ap_sync_dirty = 0;
        ctx->ap_reject_mask = 0;
        ldn_netinfo snap = ctx->info;
        int wake_fd = ctx->ap_wake[0];
        pthread_mutex_unlock(&ctx->mu);
        if (stop) break;

        int dropped = 0;
        if (reject_mask) {
            for (int i = 0; i < LDN_MAX_CLIENTS; i++) {
                if (clients[i].fd >= 0 && clients[i].accepted && clients[i].node_slot >= 1 &&
                    (reject_mask & (1u << clients[i].node_slot))) {
                    ldn_ap_drop_client(ctx, clients, i);
                    dropped = 1;
                }
            }
        }
        if (dirty && !dropped) ldn_ap_broadcast_sync(clients, &snap);

        struct pollfd pfds[3 + LDN_MAX_CLIENTS];
        int map[LDN_MAX_CLIENTS];
        nfds_t nfds = 0;
        pfds[nfds++] = (struct pollfd){.fd = wake_fd, .events = POLLIN};
        pfds[nfds++] = (struct pollfd){.fd = udp_fd, .events = POLLIN};
        pfds[nfds++] = (struct pollfd){.fd = tcp_fd, .events = POLLIN};
        for (int i = 0; i < LDN_MAX_CLIENTS; i++) {
            if (clients[i].fd >= 0) {
                map[nfds - 3] = i;
                pfds[nfds++] = (struct pollfd){.fd = clients[i].fd, .events = POLLIN};
            }
        }
        int r = poll(pfds, nfds, 250);
        if (r < 0 && errno == EINTR) continue;
        if (r < 0) break;

        if (pfds[0].revents & POLLIN) ldn_drain_pipe(wake_fd);

        // UDP Scan listener -> reply with ScanResp
        if (pfds[1].revents & POLLIN) {
            for (int k = 0; k < 16; k++) {
                uint8_t dgram[LDN_BUF];
                struct sockaddr_in from = {0};
                socklen_t flen = sizeof from;
                ssize_t got = ldn_recvfrom(ctx, udp_fd, dgram, sizeof dgram, &from, &flen);
                if (got < 0) break;
                if (flen != sizeof from || from.sin_family != AF_INET || !ldn_peer_allowed(ctx, from.sin_addr.s_addr)) continue;
                int ptype = -1;
                size_t blen = 0;
                if (ldn_parse(dgram, (size_t)got, &ptype, body, sizeof body, &blen) > 0 && ptype == LDN_PKT_SCAN) {
                    pthread_mutex_lock(&ctx->mu);
                    int created = ctx->state == LDN_AP_CREATED;
                    snap = ctx->info;
                    pthread_mutex_unlock(&ctx->mu);
                    if (created) {
                        unsigned ifindex = ctx->test_loopback || dm_net_vlan() ? 0 : dm_net_lan_peer_interface(from.sin_addr.s_addr);
                        int rc = ldn_send_udp(ctx, udp_fd, LDN_PKT_SCANRESP, &snap, sizeof snap, &from, ifindex, 0);
                        int err = rc < 0 ? errno : 0;
                        if (!ctx->test_loopback && atomic_fetch_add(&ctx->log_ap_scan, 1) < 8) {
                            char ip[INET_ADDRSTRLEN];
                            LOG("ldn: ap scan reply to %s:%u %s (errno %d, if=%u, lcid %016llx, scene %u, adv %u bytes)",
                                ldn_ip_str(from.sin_addr.s_addr, ip), (unsigned)ntohs(from.sin_port),
                                rc == 0 ? "ok" : "failed", err, ifindex,
                                (unsigned long long)snap.id.intent.lcid, snap.id.intent.scene_id, snap.ldn.adv_size);
                        }
                    }
                }
            }
        }

        // TCP Accept
        if (pfds[2].revents & POLLIN) {
            for (;;) {
                struct sockaddr_in peer = {0};
                socklen_t plen = sizeof peer;
                int cfd = accept(tcp_fd, (struct sockaddr *)&peer, &plen);
                if (cfd < 0) break;
                int vlan = !ctx->test_loopback && dm_net_vlan();
                if (vlan && dm_vlan_accepted(cfd, &peer.sin_addr.s_addr, &peer.sin_port) < 0) { close(cfd); continue; }
                unsigned ifindex = ctx->test_loopback || vlan ? 0 : dm_net_lan_peer_interface(peer.sin_addr.s_addr);
                if (plen != sizeof peer || peer.sin_family != AF_INET || !ldn_peer_allowed(ctx, peer.sin_addr.s_addr) ||
                    ldn_set_sock_defaults(cfd, 1) ||
                    (!ctx->test_loopback && !vlan && (!ifindex || setsockopt(cfd, IPPROTO_IP, IP_BOUND_IF, &ifindex, sizeof ifindex) < 0))) {
                    close(cfd);
                    continue;
                }
                int slot = -1;
                for (int i = 0; i < LDN_MAX_CLIENTS; i++) if (clients[i].fd < 0) { slot = i; break; }
                if (slot < 0) { close(cfd); continue; }
                clients[slot].fd = cfd;
                clients[slot].accepted = 0;
                clients[slot].node_slot = -1;
                clients[slot].peer_ip_n = peer.sin_addr.s_addr;
                clients[slot].opened_ms = ldn_now_ms();
                clients[slot].rn = 0;
            }
        }

        // Client TCP traffic + handshake timeout
        uint64_t now = ldn_now_ms();
        for (nfds_t p = 3; p < nfds; p++) {
            int ci = map[p - 3];
            ldn_client *c = &clients[ci];
            if (c->fd < 0) continue;
            if (!c->accepted && now - c->opened_ms > 5000) { ldn_ap_drop_client(ctx, clients, ci); continue; }
            if (!(pfds[p].revents & (POLLIN | POLLHUP | POLLERR))) continue;
            if (c->rn >= sizeof c->rb) { ldn_ap_drop_client(ctx, clients, ci); continue; }
            ssize_t got = recv(c->fd, c->rb + c->rn, sizeof c->rb - c->rn, MSG_DONTWAIT);
            if (got <= 0) {
                if (got < 0 && (errno == EAGAIN || errno == EWOULDBLOCK || errno == EINTR)) continue;
                ldn_ap_drop_client(ctx, clients, ci);
                continue;
            }
            c->rn += (size_t)got;
            for (;;) {
                int ptype = -1;
                size_t blen = 0;
                int used = ldn_parse(c->rb, c->rn, &ptype, body, sizeof body, &blen);
                if (used < 0) { ldn_ap_drop_client(ctx, clients, ci); break; }
                if (used == 0) break;
                memmove(c->rb, c->rb + used, c->rn - (size_t)used);
                c->rn -= (size_t)used;
                if (ptype == LDN_PKT_CONNECT && !c->accepted && blen == sizeof(ldn_node)) {
                    ldn_node req;
                    memcpy(&req, body, sizeof req);
                    if (ldn_ap_accept_node(ctx, clients, ci, &req) < 0) {
                        ldn_ap_drop_client(ctx, clients, ci);
                        break;
                    }
                }
            }
        }
    }

    for (int i = 0; i < LDN_MAX_CLIENTS; i++) if (clients[i].fd >= 0) close(clients[i].fd);
    close(udp_fd);
    close(tcp_fd);
    return NULL;
}

// ---------- Station reader thread ----------
static void *ldn_sta_thread(void *raw) {
    ldn_ctx *ctx = raw;
    pthread_mutex_lock(&ctx->mu);
    int fd = ctx->sta_fd;
    int wake_fd = ctx->sta_wake[0];
    pthread_mutex_unlock(&ctx->mu);

    uint8_t rb[LDN_BUF * 2], body[LDN_BUF];
    size_t rn = 0;
    for (;;) {
        pthread_mutex_lock(&ctx->mu);
        int stop = ctx->sta_stop;
        pthread_mutex_unlock(&ctx->mu);
        if (stop) break;

        struct pollfd pfds[2] = {
            {.fd = wake_fd, .events = POLLIN},
            {.fd = fd, .events = POLLIN},
        };
        int r = poll(pfds, 2, 250);
        if (r < 0 && errno == EINTR) continue;
        if (r < 0) break;
        if (pfds[0].revents & POLLIN) ldn_drain_pipe(wake_fd);
        if (!(pfds[1].revents & (POLLIN | POLLHUP | POLLERR))) continue;
        if (rn >= sizeof rb) break;
        ssize_t got = recv(fd, rb + rn, sizeof rb - rn, MSG_DONTWAIT);
        if (got <= 0) {
            if (got < 0 && (errno == EAGAIN || errno == EWOULDBLOCK || errno == EINTR)) continue;
            break;
        }
        rn += (size_t)got;
        int bad = 0;
        for (;;) {
            int ptype = -1;
            size_t blen = 0;
            int used = ldn_parse(rb, rn, &ptype, body, sizeof body, &blen);
            if (used < 0) { bad = 1; break; }
            if (used == 0) break;
            memmove(rb, rb + used, rn - (size_t)used);
            rn -= (size_t)used;
            if (ptype == LDN_PKT_SYNC && blen == sizeof(ldn_netinfo)) {
                ldn_netinfo next;
                memcpy(&next, body, sizeof next);
                ldn_sanitize_netinfo(&next, 0);
                void *ev = NULL;
                pthread_mutex_lock(&ctx->mu);
                int first = ctx->state == LDN_STA;
                for (int i = 0; i < 8; i++) {
                    int was = first ? 0 : !!ctx->info.ldn.nodes[i].is_connected;
                    int now_c = !!next.ldn.nodes[i].is_connected;
                    if (!was && now_c) ldn_mark_change(&ctx->node_changes[i], LDN_CHANGE_CONNECT);
                    else if (was && !now_c) ldn_mark_change(&ctx->node_changes[i], LDN_CHANGE_DISCONNECT);
                }
                ctx->info = next;
                if (ctx->state == LDN_STA) ctx->state = LDN_STA_CONNECTED;
                ev = ctx->state_ev;
                pthread_cond_broadcast(&ctx->cond);
                pthread_mutex_unlock(&ctx->mu);
                if (ev) hle_signal_system_event(ev);
            }
        }
        if (bad) break;
    }

    close(fd);
    void *ev = NULL;
    pthread_mutex_lock(&ctx->mu);
    ctx->sta_fd = -1;
    if (!ctx->sta_stop && ctx->state == LDN_STA_CONNECTED) {
        ctx->state = LDN_STA;
        ctx->disconnect_reason = 4;   // DisconnectedBySystem / AP closed
        ev = ctx->state_ev;
    }
    pthread_cond_broadcast(&ctx->cond);
    pthread_mutex_unlock(&ctx->mu);
    if (ev) hle_signal_system_event(ev);
    return NULL;
}

// ---------- Lifecycle helpers (called with ctx->mu held, release during join) ----------
static void ldn_stop_ap_locked(ldn_ctx *ctx) {
    if (!ctx->ap_running) return;
    ctx->ap_stop = 1;
    ldn_wake_pipe(ctx->ap_wake[1]);
    pthread_t th = ctx->ap_thread;
    ctx->ap_running = 0;
    pthread_mutex_unlock(&ctx->mu);
    dm_thread_native_wait(1);
    pthread_join(th, NULL);
    dm_thread_native_wait(0);
    dm_host_mutex_lock(&ctx->mu);
    ldn_close_pipe(ctx->ap_wake);
    ctx->ap_stop = 0;
    ctx->ap_sync_dirty = 0;
    ctx->ap_reject_mask = 0;
    ctx->bound_port = 0;
}

static void ldn_stop_sta_locked(ldn_ctx *ctx) {
    if (!ctx->sta_running) return;
    ctx->sta_stop = 1;
    ldn_wake_pipe(ctx->sta_wake[1]);
    pthread_t th = ctx->sta_thread;
    ctx->sta_running = 0;
    pthread_mutex_unlock(&ctx->mu);
    dm_thread_native_wait(1);
    pthread_join(th, NULL);
    dm_thread_native_wait(0);
    dm_host_mutex_lock(&ctx->mu);
    ldn_close_pipe(ctx->sta_wake);
    ctx->sta_stop = 0;
    ctx->sta_fd = -1;
}

// ---------- Core operations (used by HLE_FORCE hooks and unit tests) ----------
static Result ldn_init(ldn_ctx *ctx) {
    if (!ctx->test_loopback && !dm_net_local_play()) return LDN_RES_WIRELESS_OFF;
    if (ctx == &g_ldn) { dm_net_set_ldn_peers(ldn_global_room_peers); dm_end_on(DM_END_WAKE, "local wireless", ldn_wake); dm_end_on(DM_END_STOP, "local wireless", ldn_end); }
    dm_host_mutex_lock(&ctx->mu);
    if (ctx->state != LDN_NONE) { pthread_mutex_unlock(&ctx->mu); return LDN_RES_INVALID_STATE; }
    ctx->state = LDN_INIT;
    ctx->disconnect_reason = 0;
    ctx->controller_restriction = 0;
    ctx->accept_filter_count = 0;
    memset(&ctx->info, 0, sizeof ctx->info);
    memset(ctx->node_changes, 0, sizeof ctx->node_changes);
    atomic_store(&ctx->log_scan, 0);
    atomic_store(&ctx->log_ap_scan, 0);
    atomic_store(&ctx->log_adv, 0);
    pthread_mutex_unlock(&ctx->mu);
    return RES_OK;
}

static void ldn_fini(ldn_ctx *ctx) {
    dm_host_mutex_lock(&ctx->mu);
    ldn_stop_ap_locked(ctx);
    ldn_stop_sta_locked(ctx);
    ctx->state = LDN_NONE;
    ctx->state_ev = NULL;
    ctx->controller_restriction = 0;
    ctx->accept_filter_count = 0;
    memset(&ctx->info, 0, sizeof ctx->info);
    memset(ctx->node_changes, 0, sizeof ctx->node_changes);
    pthread_mutex_unlock(&ctx->mu);
}

static int ldn_get_state(ldn_ctx *ctx) {
    dm_host_mutex_lock(&ctx->mu);
    int st = ctx->state;
    pthread_mutex_unlock(&ctx->mu);
    return st;
}

static Result ldn_open_ap(ldn_ctx *ctx) {
    if (!ctx->test_loopback && !dm_net_local_play()) return LDN_RES_WIRELESS_OFF;
    dm_host_mutex_lock(&ctx->mu);
    if (ctx->state != LDN_INIT) { pthread_mutex_unlock(&ctx->mu); return LDN_RES_INVALID_STATE; }
    ctx->state = LDN_AP;
    ctx->disconnect_reason = 0;
    memset(&ctx->info, 0, sizeof ctx->info);
    ctx->info.ldn.accept_policy = LDN_POLICY_ACCEPT;
    memset(ctx->node_changes, 0, sizeof ctx->node_changes);
    void *ev = ctx->state_ev;
    pthread_mutex_unlock(&ctx->mu);
    if (ev) hle_signal_system_event(ev);
    return RES_OK;
}

static Result ldn_close_ap(ldn_ctx *ctx) {
    if (!ctx->test_loopback && !dm_net_local_play()) return LDN_RES_WIRELESS_OFF;
    dm_host_mutex_lock(&ctx->mu);
    if (ctx->state != LDN_AP && ctx->state != LDN_AP_CREATED) {
        pthread_mutex_unlock(&ctx->mu);
        return LDN_RES_INVALID_STATE;
    }
    ldn_stop_ap_locked(ctx);
    ctx->state = LDN_INIT;
    memset(&ctx->info, 0, sizeof ctx->info);
    memset(ctx->node_changes, 0, sizeof ctx->node_changes);
    void *ev = ctx->state_ev;
    pthread_mutex_unlock(&ctx->mu);
    if (ev) hle_signal_system_event(ev);
    return RES_OK;
}

static Result ldn_open_sta(ldn_ctx *ctx) {
    if (!ctx->test_loopback && !dm_net_local_play()) return LDN_RES_WIRELESS_OFF;
    dm_host_mutex_lock(&ctx->mu);
    if (ctx->state != LDN_INIT) { pthread_mutex_unlock(&ctx->mu); return LDN_RES_INVALID_STATE; }
    ctx->state = LDN_STA;
    ctx->disconnect_reason = 0;
    void *ev = ctx->state_ev;
    pthread_mutex_unlock(&ctx->mu);
    if (ev) hle_signal_system_event(ev);
    return RES_OK;
}

static Result ldn_close_sta(ldn_ctx *ctx) {
    if (!ctx->test_loopback && !dm_net_local_play()) return LDN_RES_WIRELESS_OFF;
    dm_host_mutex_lock(&ctx->mu);
    if (ctx->state != LDN_STA && ctx->state != LDN_STA_CONNECTED) {
        pthread_mutex_unlock(&ctx->mu);
        return LDN_RES_INVALID_STATE;
    }
    ldn_stop_sta_locked(ctx);
    ctx->state = LDN_INIT;
    memset(&ctx->info, 0, sizeof ctx->info);
    memset(ctx->node_changes, 0, sizeof ctx->node_changes);
    void *ev = ctx->state_ev;
    pthread_mutex_unlock(&ctx->mu);
    if (ev) hle_signal_system_event(ev);
    return RES_OK;
}

static Result ldn_create_network(ldn_ctx *ctx, const ldn_netcfg *cfg, const ldn_seccfg *sec,
                                 const ldn_secprm *secprm, const ldn_usercfg *user) {
    if (!ctx->test_loopback && !dm_net_local_play()) return LDN_RES_WIRELESS_OFF;
    if (!cfg || !sec || !user) return LDN_RES_INVALID_ARG;
    uint32_t ip_n = 0, mask_n = 0;
    if (ldn_local_ip(ctx, &ip_n, &mask_n)) return RES_FAIL;

    dm_host_mutex_lock(&ctx->mu);
    if (ctx->state != LDN_AP) { pthread_mutex_unlock(&ctx->mu); return LDN_RES_INVALID_STATE; }

    int tcp_fd = socket(AF_INET, SOCK_STREAM, 0);
    int udp_fd = socket(AF_INET, SOCK_DGRAM, 0);
    if (tcp_fd < 0 || udp_fd < 0) {
        if (tcp_fd >= 0) close(tcp_fd);
        if (udp_fd >= 0) close(udp_fd);
        pthread_mutex_unlock(&ctx->mu);
        return RES_FAIL;
    }
    int one = 1;
    uint16_t want_port = ctx->test_loopback ? ctx->test_port : LDN_PORT;
    struct sockaddr_in bind_addr = {
        .sin_len = sizeof bind_addr,
        .sin_family = AF_INET,
        .sin_port = htons(want_port),
        .sin_addr.s_addr = ctx->test_loopback || dm_net_vlan() ? htonl(INADDR_LOOPBACK) : htonl(INADDR_ANY),
    };
    if (ldn_set_sock_defaults(tcp_fd, 1) || ldn_set_sock_defaults(udp_fd, 0) ||
        setsockopt(tcp_fd, SOL_SOCKET, SO_REUSEADDR, &one, sizeof one) < 0 ||
        setsockopt(udp_fd, SOL_SOCKET, SO_REUSEADDR, &one, sizeof one) < 0 ||
        bind(tcp_fd, (const struct sockaddr *)&bind_addr, sizeof bind_addr) < 0 ||
        listen(tcp_fd, LDN_MAX_CLIENTS) < 0) {
        close(tcp_fd); close(udp_fd);
        pthread_mutex_unlock(&ctx->mu);
        return RES_FAIL;
    }
    struct sockaddr_in bound = {0};
    socklen_t blen = sizeof bound;
    if (getsockname(tcp_fd, (struct sockaddr *)&bound, &blen) < 0 || !bound.sin_port) {
        close(tcp_fd); close(udp_fd);
        pthread_mutex_unlock(&ctx->mu);
        return RES_FAIL;
    }
    bind_addr.sin_port = bound.sin_port;
    if (bind(udp_fd, (const struct sockaddr *)&bind_addr, sizeof bind_addr) < 0) {
        close(tcp_fd); close(udp_fd);
        pthread_mutex_unlock(&ctx->mu);
        return RES_FAIL;
    }
    if (ldn_open_pipe(ctx->ap_wake) < 0) {
        close(tcp_fd); close(udp_fd);
        pthread_mutex_unlock(&ctx->mu);
        return RES_FAIL;
    }

    uint32_t ip_h = ntohl(ip_n);
    ldn_mac mac;
    ldn_make_mac(ip_h, &mac);
    ldn_netinfo ni;
    memset(&ni, 0, sizeof ni);
    ni.id.intent = cfg->intent;
    ni.id.intent.lcid = ldn_resolve_lcid(ctx, cfg->intent.lcid);
    if (secprm) {
        ni.id.session = secprm->session;
        memcpy(ni.ldn.security_param, secprm->data, sizeof ni.ldn.security_param);
    } else {
        arc4random_buf(&ni.id.session, sizeof ni.id.session);
        arc4random_buf(ni.ldn.security_param, sizeof ni.ldn.security_param);
    }
    ni.common.bssid = mac;
    ni.common.ssid.length = 32;
    snprintf(ni.common.ssid.raw, sizeof ni.common.ssid.raw, "%016llx%016llx",
             (unsigned long long)ni.id.session.high, (unsigned long long)ni.id.session.low);
    ni.common.channel = cfg->channel ? cfg->channel : 6;
    ni.common.link_level = 3;
    ni.common.network_type = 2;   // NetworkType_Ldn
    ni.ldn.security_mode = sec->security_mode ? sec->security_mode : 1;   // Horizon retail normalizes Any (0) -> Product (1)
    // Preserve station accept policy and advertise data configured in LDN_AP before CreateNetwork.
    ni.ldn.accept_policy = ctx->info.ldn.accept_policy <= LDN_POLICY_WHITELIST ? ctx->info.ldn.accept_policy : LDN_POLICY_ACCEPT;
    uint16_t saved_adv = ctx->info.ldn.adv_size <= sizeof ni.ldn.adv ? ctx->info.ldn.adv_size : 0;
    ni.ldn.adv_size = saved_adv;
    if (saved_adv) memcpy(ni.ldn.adv, ctx->info.ldn.adv, saved_adv);
    ni.ldn.node_count_max = (cfg->node_count_max >= 1 && cfg->node_count_max <= 8) ? (uint8_t)cfg->node_count_max : 8;
    ni.ldn.node_count = 1;
    for (int i = 0; i < 8; i++) ni.ldn.nodes[i].node_id = (int8_t)i;
    ni.ldn.nodes[0].ipv4 = ip_h;
    ni.ldn.nodes[0].mac = mac;
    ni.ldn.nodes[0].is_connected = 1;
    memcpy(ni.ldn.nodes[0].user_name, user->user_name, 32);
    ni.ldn.nodes[0].user_name[32] = 0;
    ni.ldn.nodes[0].lc_version = (int16_t)cfg->lc_version;

    ldn_ap_arg *arg = malloc(sizeof *arg);
    if (!arg) {
        ldn_close_pipe(ctx->ap_wake);
        close(tcp_fd); close(udp_fd);
        pthread_mutex_unlock(&ctx->mu);
        return RES_FAIL;
    }
    *arg = (ldn_ap_arg){.ctx = ctx, .udp_fd = udp_fd, .tcp_fd = tcp_fd};
    ldn_netinfo prev_info = ctx->info;
    ctx->info = ni;
    memset(ctx->node_changes, 0, sizeof ctx->node_changes);
    ctx->node_changes[0] = LDN_CHANGE_CONNECT;
    ctx->ap_stop = 0;
    ctx->ap_sync_dirty = 0;
    ctx->ap_reject_mask = 0;
    uint16_t bound_port = ntohs(bound.sin_port);
    ctx->bound_port = bound_port;
    ctx->state = LDN_AP_CREATED;
    if (pthread_create(&ctx->ap_thread, NULL, ldn_ap_thread, arg) != 0) {
        free(arg);
        ldn_close_pipe(ctx->ap_wake);
        close(tcp_fd); close(udp_fd);
        ctx->info = prev_info;
        ctx->state = LDN_AP;
        ctx->bound_port = 0;
        pthread_mutex_unlock(&ctx->mu);
        return RES_FAIL;
    }
    ctx->ap_running = 1;
    void *ev = ctx->state_ev;
    pthread_mutex_unlock(&ctx->mu);
    if (ev) hle_signal_system_event(ev);
    LOG("ldn: created network on port %u (lcid %016llx, scene %u, max %u nodes, adv %u bytes)",
        bound_port, (unsigned long long)ni.id.intent.lcid, ni.id.intent.scene_id, ni.ldn.node_count_max, ni.ldn.adv_size);
    return RES_OK;
}

static Result ldn_destroy_network(ldn_ctx *ctx) {
    if (!ctx->test_loopback && !dm_net_local_play()) return LDN_RES_WIRELESS_OFF;
    dm_host_mutex_lock(&ctx->mu);
    if (ctx->state != LDN_AP_CREATED) { pthread_mutex_unlock(&ctx->mu); return LDN_RES_INVALID_STATE; }
    ldn_stop_ap_locked(ctx);
    ctx->state = LDN_AP;
    memset(&ctx->info, 0, sizeof ctx->info);
    memset(ctx->node_changes, 0, sizeof ctx->node_changes);
    void *ev = ctx->state_ev;
    pthread_mutex_unlock(&ctx->mu);
    if (ev) hle_signal_system_event(ev);
    return RES_OK;
}

static void ldn_send_scan_probes(const ldn_ctx *ctx, int fd, uint32_t local_ip_n, uint32_t mask_n, uint16_t port,
                                 int bcast_ok, size_t *out_peers, int *out_sent, int *out_err) {
    if (!ctx->test_loopback && dm_net_vlan()) {
        struct sockaddr_in to = {.sin_len = sizeof to, .sin_family = AF_INET, .sin_port = htons(port), .sin_addr.s_addr = INADDR_BROADCAST};
        if (ldn_send_udp(ctx, fd, LDN_PKT_SCAN, NULL, 0, &to, 0, 0) == 0) {
            if (out_sent) (*out_sent)++;
        } else if (out_err && !*out_err) {
            *out_err = errno;
        }
        return;
    }
    if (ctx->test_loopback) {
        struct sockaddr_in to = {
            .sin_len = sizeof to,
            .sin_family = AF_INET,
            .sin_port = htons(port),
            .sin_addr.s_addr = ctx->test_scan_ip_n ? ctx->test_scan_ip_n : htonl(INADDR_LOOPBACK),
        };
        if (ldn_send_udp(ctx, fd, LDN_PKT_SCAN, NULL, 0, &to, 0, 0) == 0) {
            if (out_sent) (*out_sent)++;
        } else if (out_err && !*out_err) {
            *out_err = errno;
        }
        return;
    }
    if (bcast_ok) {
        uint32_t directed = local_ip_n | ~mask_n;
        if (directed && directed != local_ip_n) {
            struct sockaddr_in b1 = {.sin_len = sizeof b1, .sin_family = AF_INET, .sin_port = htons(port), .sin_addr.s_addr = directed};
            if (ldn_send_udp(ctx, fd, LDN_PKT_SCAN, NULL, 0, &b1, 0, local_ip_n) == 0 && out_sent) (*out_sent)++;
        }
        struct sockaddr_in b2 = {.sin_len = sizeof b2, .sin_family = AF_INET, .sin_port = htons(port), .sin_addr.s_addr = INADDR_BROADCAST};
        if (ldn_send_udp(ctx, fd, LDN_PKT_SCAN, NULL, 0, &b2, 0, local_ip_n) == 0 && out_sent) (*out_sent)++;
    }

    uint32_t peers[DM_NET_LAN_PEER_CAP];
    size_t np = dm_net_lan_peer_addresses(peers, DM_NET_LAN_PEER_CAP);
    if (out_peers) *out_peers = np;
    for (size_t i = 0; i < np; i++) {
        if (!peers[i] || peers[i] == local_ip_n) continue;
        unsigned ifindex = dm_net_lan_peer_interface(peers[i]);
        if (!ifindex) continue;
        struct sockaddr_in p = {.sin_len = sizeof p, .sin_family = AF_INET, .sin_port = htons(port), .sin_addr.s_addr = peers[i]};
        if (ldn_send_udp(ctx, fd, LDN_PKT_SCAN, NULL, 0, &p, ifindex, 0) == 0) {
            if (out_sent) (*out_sent)++;
        } else if (out_err && !*out_err) {
            *out_err = errno;
        }
    }
}

static Result ldn_scan(ldn_ctx *ctx, ldn_netinfo *out, int *out_count, int max, const ldn_filter *f, int is_private) {
    if (out_count) *out_count = 0;
    if (!ctx->test_loopback && !dm_net_local_play()) return LDN_RES_WIRELESS_OFF;
    if (!out || !out_count || max <= 0) return LDN_RES_INVALID_ARG;
    if (ldn_get_state(ctx) == LDN_NONE) return LDN_RES_INVALID_STATE;

    uint32_t local_ip_n = 0, mask_n = 0;
    if (ldn_local_ip(ctx, &local_ip_n, &mask_n)) return RES_OK;

    int fd = socket(AF_INET, SOCK_DGRAM, 0);
    if (fd < 0) return RES_FAIL;
    if (ldn_set_sock_defaults(fd, 0)) {
        close(fd);
        return RES_FAIL;
    }
    // Tolerate SO_BROADCAST refusal on unentitled iOS builds so unicast peer probes still run.
    int one = 1;
    int bcast_ok = !ctx->test_no_broadcast && (setsockopt(fd, SOL_SOCKET, SO_BROADCAST, &one, sizeof one) == 0);
    struct sockaddr_in local_bind = {
        .sin_len = sizeof local_bind,
        .sin_family = AF_INET,
        .sin_port = 0,
        .sin_addr.s_addr = ctx->test_loopback || dm_net_vlan() ? htonl(INADDR_LOOPBACK) : htonl(INADDR_ANY),
    };
    if (bind(fd, (const struct sockaddr *)&local_bind, sizeof local_bind) < 0) {
        close(fd);
        return RES_FAIL;
    }

    uint16_t port = ctx->test_loopback && ctx->test_port ? ctx->test_port : LDN_PORT;
    int total_ms = ctx->test_scan_ms > 0 ? ctx->test_scan_ms : 800;
    uint64_t start = ldn_now_ms();
    uint64_t next_probe = start;

    ldn_netinfo found[16];
    int nfound = 0;
    size_t peer_count = 0;
    int probes_sent = 0, send_err = 0;
    uint8_t dgram[LDN_BUF], body[LDN_BUF];
    for (;;) {
        uint64_t now = ldn_now_ms();
        if (now >= next_probe) {
            ldn_send_scan_probes(ctx, fd, local_ip_n, mask_n, port, bcast_ok, &peer_count, &probes_sent, &send_err);
            next_probe = now + 200;
        }
        uint64_t elapsed = now - start;
        if ((int)elapsed >= total_ms) break;
        int wait_ms = total_ms - (int)elapsed;
        if (wait_ms > 50) wait_ms = 50;
        struct pollfd p = {.fd = fd, .events = POLLIN};
        dm_thread_native_wait(1);
        int r = poll(&p, 1, wait_ms);
        dm_thread_native_wait(0);
        if (r <= 0) continue;
        for (int k = 0; k < 16; k++) {
            struct sockaddr_in from = {0};
            socklen_t flen = sizeof from;
            ssize_t got = ldn_recvfrom(ctx, fd, dgram, sizeof dgram, &from, &flen);
            if (got < 0) break;
            if (flen != sizeof from || from.sin_family != AF_INET || !ldn_peer_allowed(ctx, from.sin_addr.s_addr)) continue;
            int ptype = -1;
            size_t blen = 0;
            if (ldn_parse(dgram, (size_t)got, &ptype, body, sizeof body, &blen) <= 0 ||
                ptype != LDN_PKT_SCANRESP || blen != sizeof(ldn_netinfo)) continue;
            ldn_netinfo ni;
            memcpy(&ni, body, sizeof ni);
            ldn_sanitize_netinfo(&ni, ntohl(from.sin_addr.s_addr));
            int dup = 0;
            for (int i = 0; i < nfound; i++) {
                if (found[i].id.session.high == ni.id.session.high &&
                    found[i].id.session.low == ni.id.session.low &&
                    found[i].ldn.nodes[0].ipv4 == ni.ldn.nodes[0].ipv4) {
                    found[i] = ni;
                    dup = 1;
                    break;
                }
            }
            if (!dup && nfound < (int)(sizeof found / sizeof *found)) found[nfound++] = ni;
        }
    }
    close(fd);

    int written = 0;
    for (int i = 0; i < nfound && written < max; i++) {
        if (ldn_filter_matches(ctx, f, &found[i], is_private)) out[written++] = found[i];
    }
    *out_count = written;
    if (!ctx->test_loopback && atomic_fetch_add(&ctx->log_scan, 1) < 16) {
        LOG("ldn: scan%s peers=%zu sent=%d bcast=%d rx=%d matched=%d (flag=0x%x lcid=%016llx scene=%u nettype=%u%s%d)",
            is_private ? "(private)" : "", peer_count, probes_sent, bcast_ok, nfound, written,
            f ? f->flag : 0u, (unsigned long long)(f ? ldn_resolve_lcid(ctx, f->id.intent.lcid) : 0ull),
            f ? f->id.intent.scene_id : 0u, f ? f->network_type : 0u,
            send_err ? " err=" : " ok=", send_err);
        if (nfound > 0 && written == 0) {
            LOG("ldn: scan filtered out %d network(s) (first: lcid=%016llx scene=%u nettype=%u adv=%u)",
                nfound, (unsigned long long)found[0].id.intent.lcid, found[0].id.intent.scene_id,
                found[0].common.network_type, found[0].ldn.adv_size);
        }
    }
    return RES_OK;
}

static Result ldn_connect(ldn_ctx *ctx, const ldn_netinfo *ni, const ldn_usercfg *user, int version) {
    if (!ctx->test_loopback && !dm_net_local_play()) return LDN_RES_WIRELESS_OFF;
    if (!ni || !user) return LDN_RES_INVALID_ARG;
    if (!ni->ldn.node_count || !ni->ldn.nodes[0].ipv4) return LDN_RES_CONNECT_FAILED;

    uint32_t local_ip_n = 0, mask_n = 0;
    if (ldn_local_ip(ctx, &local_ip_n, &mask_n)) return LDN_RES_CONNECT_FAILED;
    uint32_t host_n = ctx->test_loopback ? htonl(INADDR_LOOPBACK) : htonl(ni->ldn.nodes[0].ipv4);
    int vlan = !ctx->test_loopback && dm_net_vlan();
    unsigned ifindex = ctx->test_loopback || vlan ? 0 : dm_net_lan_peer_interface(host_n);
    if (!ldn_peer_allowed(ctx, host_n) || (!ctx->test_loopback && !vlan && !ifindex)) return LDN_RES_CONNECT_FAILED;

    dm_host_mutex_lock(&ctx->mu);
    if (ctx->state != LDN_STA) { pthread_mutex_unlock(&ctx->mu); return LDN_RES_INVALID_STATE; }
    ldn_stop_sta_locked(ctx);
    pthread_mutex_unlock(&ctx->mu);

    int fd = socket(AF_INET, SOCK_STREAM, 0);
    if (fd < 0) return LDN_RES_CONNECT_FAILED;
    if (ldn_set_sock_defaults(fd, 1) ||
        (!ctx->test_loopback && !vlan && setsockopt(fd, IPPROTO_IP, IP_BOUND_IF, &ifindex, sizeof ifindex) < 0)) {
        close(fd);
        return LDN_RES_CONNECT_FAILED;
    }

    uint16_t port = ctx->test_loopback && ctx->test_port ? ctx->test_port : LDN_PORT;
    struct sockaddr_in to = {.sin_len = sizeof to, .sin_family = AF_INET, .sin_port = htons(port), .sin_addr.s_addr = host_n};
    int rc = vlan ? dm_vlan_connect(fd, host_n, to.sin_port) : connect(fd, (const struct sockaddr *)&to, sizeof to);
    int err = rc ? errno : 0;
    if (rc && err == EINPROGRESS) {
        uint64_t deadline = ldn_now_ms() + 3000;
        for (;;) {
            uint64_t now = ldn_now_ms();
            if (now >= deadline) { err = ETIMEDOUT; break; }
            struct pollfd p = {.fd = fd, .events = POLLOUT};
            dm_thread_native_wait(1);
            int r = poll(&p, 1, (int)(deadline - now < 100 ? deadline - now : 100));
            dm_thread_native_wait(0);
            if (r < 0 && errno == EINTR) continue;
            if (r > 0) {
                socklen_t elen = sizeof err;
                err = 0;
                if (getsockopt(fd, SOL_SOCKET, SO_ERROR, &err, &elen) < 0) err = errno;
                break;
            }
        }
    }
    if (err) {
        if (!ctx->test_loopback) {
            char ip[INET_ADDRSTRLEN];
            LOG("ldn: connect to %s:%u failed (tcp errno %d, if=%u)", ldn_ip_str(host_n, ip), port, err, ifindex);
        }
        close(fd);
        return LDN_RES_CONNECT_FAILED;
    }

    ldn_node me;
    memset(&me, 0, sizeof me);
    uint32_t lh = ntohl(local_ip_n);
    me.ipv4 = lh;
    ldn_make_mac(lh, &me.mac);
    me.is_connected = 1;
    memcpy(me.user_name, user->user_name, 32);
    me.user_name[32] = 0;
    me.lc_version = (int16_t)version;
    if (ldn_send_tcp(fd, LDN_PKT_CONNECT, &me, sizeof me, 1) < 0) {
        if (!ctx->test_loopback) {
            char ip[INET_ADDRSTRLEN];
            LOG("ldn: connect to %s:%u failed (send Connect errno %d)", ldn_ip_str(host_n, ip), port, errno);
        }
        close(fd);
        return LDN_RES_CONNECT_FAILED;
    }

    dm_host_mutex_lock(&ctx->mu);
    if (ctx->state != LDN_STA) { close(fd); pthread_mutex_unlock(&ctx->mu); return LDN_RES_INVALID_STATE; }
    if (ldn_open_pipe(ctx->sta_wake) < 0) { close(fd); pthread_mutex_unlock(&ctx->mu); return LDN_RES_CONNECT_FAILED; }
    ctx->sta_fd = fd;
    ctx->sta_stop = 0;
    ctx->disconnect_reason = 0;
    memset(ctx->node_changes, 0, sizeof ctx->node_changes);
    if (pthread_create(&ctx->sta_thread, NULL, ldn_sta_thread, ctx) != 0) {
        ldn_close_pipe(ctx->sta_wake);
        close(fd);
        ctx->sta_fd = -1;
        pthread_mutex_unlock(&ctx->mu);
        return LDN_RES_CONNECT_FAILED;
    }
    ctx->sta_running = 1;

    // Wait up to 2 s for the host's first SyncNetwork
    struct timeval tv;
    gettimeofday(&tv, NULL);
    struct timespec ts = {.tv_sec = tv.tv_sec + 2, .tv_nsec = tv.tv_usec * 1000L};
    while (ctx->state == LDN_STA && ctx->sta_fd >= 0) {
        dm_thread_native_wait(1);
        int wr = pthread_cond_timedwait(&ctx->cond, &ctx->mu, &ts);
        dm_thread_native_wait(0);
        if (wr == ETIMEDOUT) break;
    }
    int connected = ctx->state == LDN_STA_CONNECTED;
    uint8_t ncnt = ctx->info.ldn.node_count, nmax = ctx->info.ldn.node_count_max;
    if (!connected) ldn_stop_sta_locked(ctx);
    pthread_mutex_unlock(&ctx->mu);
    if (!ctx->test_loopback) {
        char ip[INET_ADDRSTRLEN];
        if (connected) LOG("ldn: connected to %s:%u (%u/%u nodes)", ldn_ip_str(host_n, ip), port, ncnt, nmax);
        else LOG("ldn: connect to %s:%u failed (no SyncNetwork)", ldn_ip_str(host_n, ip), port);
    }
    return connected ? RES_OK : LDN_RES_CONNECT_FAILED;
}

static Result ldn_connect_private(ldn_ctx *ctx, const ldn_netcfg *cfg, const ldn_seccfg *sec,
                                  const ldn_secprm *secprm, const ldn_usercfg *user, int version) {
    if (!ctx->test_loopback && !dm_net_local_play()) return LDN_RES_WIRELESS_OFF;
    if (!cfg || !sec || !secprm || !user) return LDN_RES_INVALID_ARG;
    if (ldn_get_state(ctx) != LDN_STA) return LDN_RES_INVALID_STATE;
    ldn_filter f;
    memset(&f, 0, sizeof f);
    f.id.intent = cfg->intent;
    f.id.session = secprm->session;
    f.network_type = 2;
    f.flag = LDN_FILTER_LCID | LDN_FILTER_SCENE | LDN_FILTER_SESSION | LDN_FILTER_NETTYPE;
    ldn_netinfo target;
    int n = 0;
    Result r = ldn_scan(ctx, &target, &n, 1, &f, 1);
    if (r != RES_OK) return r == LDN_RES_INVALID_STATE ? LDN_RES_INVALID_STATE : LDN_RES_CONNECT_FAILED;
    if (n < 1) {
        if (!ctx->test_loopback) {
            LOG("ldn: private connect: no room matching lcid %016llx scene %u",
                (unsigned long long)ldn_resolve_lcid(ctx, cfg->intent.lcid), cfg->intent.scene_id);
        }
        return LDN_RES_CONNECT_FAILED;
    }
    if (!ctx->test_loopback) {
        LOG("ldn: private connect: matched room for lcid %016llx scene %u, joining",
            (unsigned long long)ldn_resolve_lcid(ctx, cfg->intent.lcid), cfg->intent.scene_id);
    }
    return ldn_connect(ctx, &target, user, version);
}

static Result ldn_disconnect(ldn_ctx *ctx) {
    if (!ctx->test_loopback && !dm_net_local_play()) return LDN_RES_WIRELESS_OFF;
    dm_host_mutex_lock(&ctx->mu);
    if (ctx->state != LDN_STA_CONNECTED) { pthread_mutex_unlock(&ctx->mu); return LDN_RES_INVALID_STATE; }
    ldn_stop_sta_locked(ctx);
    ctx->state = LDN_STA;
    ctx->disconnect_reason = 1;   // DisconnectedByUser
    memset(&ctx->info, 0, sizeof ctx->info);
    memset(ctx->node_changes, 0, sizeof ctx->node_changes);
    void *ev = ctx->state_ev;
    pthread_mutex_unlock(&ctx->mu);
    if (ev) hle_signal_system_event(ev);
    return RES_OK;
}

static Result ldn_get_netinfo(ldn_ctx *ctx, ldn_netinfo *out, ldn_node_update *updates, int update_count) {
    if (!ctx->test_loopback && !dm_net_local_play()) return LDN_RES_WIRELESS_OFF;
    if (!out || (updates && update_count < 0)) return LDN_RES_INVALID_ARG;
    dm_host_mutex_lock(&ctx->mu);
    if (ctx->state != LDN_AP_CREATED && ctx->state != LDN_STA_CONNECTED) {
        pthread_mutex_unlock(&ctx->mu);
        return LDN_RES_INVALID_STATE;
    }
    *out = ctx->info;
    if (updates && update_count > 0) {
        int n = update_count < 8 ? update_count : 8;
        for (int i = 0; i < n; i++) {
            memset(&updates[i], 0, sizeof updates[i]);
            updates[i].state_change = ctx->node_changes[i];
        }
        memset(ctx->node_changes, 0, sizeof ctx->node_changes);
    }
    pthread_mutex_unlock(&ctx->mu);
    return RES_OK;
}

static Result ldn_get_ipv4(ldn_ctx *ctx, uint32_t *ip_out, uint32_t *mask_out) {
    if (ip_out) *ip_out = 0;
    if (mask_out) *mask_out = 0;
    if (!ctx->test_loopback && !dm_net_local_play()) return LDN_RES_WIRELESS_OFF;
    if (ldn_get_state(ctx) == LDN_NONE) return LDN_RES_INVALID_STATE;
    uint32_t ip_n = 0, mask_n = 0;
    if (ldn_local_ip(ctx, &ip_n, &mask_n)) return RES_FAIL;
    if (ip_out) *ip_out = ntohl(ip_n);
    if (mask_out) *mask_out = ntohl(mask_n);
    return RES_OK;
}

static Result ldn_get_secprm(ldn_ctx *ctx, ldn_secprm *out) {
    if (!ctx->test_loopback && !dm_net_local_play()) return LDN_RES_WIRELESS_OFF;
    if (!out) return LDN_RES_INVALID_ARG;
    dm_host_mutex_lock(&ctx->mu);
    if (ctx->state != LDN_AP_CREATED && ctx->state != LDN_STA_CONNECTED) {
        pthread_mutex_unlock(&ctx->mu);
        return LDN_RES_INVALID_STATE;
    }
    memcpy(out->data, ctx->info.ldn.security_param, sizeof out->data);
    out->session = ctx->info.id.session;
    pthread_mutex_unlock(&ctx->mu);
    return RES_OK;
}

static Result ldn_get_netcfg(ldn_ctx *ctx, ldn_netcfg *out) {
    if (!ctx->test_loopback && !dm_net_local_play()) return LDN_RES_WIRELESS_OFF;
    if (!out) return LDN_RES_INVALID_ARG;
    dm_host_mutex_lock(&ctx->mu);
    if (ctx->state != LDN_AP_CREATED && ctx->state != LDN_STA_CONNECTED) {
        pthread_mutex_unlock(&ctx->mu);
        return LDN_RES_INVALID_STATE;
    }
    memset(out, 0, sizeof *out);
    out->intent = ctx->info.id.intent;
    out->channel = ctx->info.common.channel;
    out->node_count_max = (int8_t)ctx->info.ldn.node_count_max;
    out->lc_version = (uint16_t)ctx->info.ldn.nodes[0].lc_version;
    pthread_mutex_unlock(&ctx->mu);
    return RES_OK;
}

static Result ldn_set_adv(ldn_ctx *ctx, const void *data, uint64_t size) {
    if (!ctx->test_loopback && !dm_net_local_play()) return LDN_RES_WIRELESS_OFF;
    if ((size && !data) || size > sizeof ctx->info.ldn.adv) return LDN_RES_INVALID_ARG;
    dm_host_mutex_lock(&ctx->mu);
    int st = ctx->state;
    if (st != LDN_AP && st != LDN_AP_CREATED) { pthread_mutex_unlock(&ctx->mu); return LDN_RES_INVALID_STATE; }
    memset(ctx->info.ldn.adv, 0, sizeof ctx->info.ldn.adv);
    if (size) memcpy(ctx->info.ldn.adv, data, (size_t)size);
    ctx->info.ldn.adv_size = (uint16_t)size;
    void *ev = NULL;
    if (st == LDN_AP_CREATED) {
        ctx->ap_sync_dirty = 1;
        ldn_wake_pipe(ctx->ap_wake[1]);
        ev = ctx->state_ev;
    }
    pthread_mutex_unlock(&ctx->mu);
    if (ev) hle_signal_system_event(ev);
    if (!ctx->test_loopback && atomic_fetch_add(&ctx->log_adv, 1) < 8) {
        LOG("ldn: set advertise data (%llu bytes, state %d)", (unsigned long long)size, st);
    }
    return RES_OK;
}

static Result ldn_set_policy(ldn_ctx *ctx, int policy) {
    if (!ctx->test_loopback && !dm_net_local_play()) return LDN_RES_WIRELESS_OFF;
    if (policy < 0 || policy > 3) return LDN_RES_INVALID_ARG;
    dm_host_mutex_lock(&ctx->mu);
    if (ctx->state == LDN_NONE) { pthread_mutex_unlock(&ctx->mu); return LDN_RES_INVALID_STATE; }
    ctx->info.ldn.accept_policy = (uint8_t)policy;
    void *ev = NULL;
    if (ctx->state == LDN_AP_CREATED) {
        ctx->ap_sync_dirty = 1;
        ldn_wake_pipe(ctx->ap_wake[1]);
        ev = ctx->state_ev;
    }
    pthread_mutex_unlock(&ctx->mu);
    if (ev) hle_signal_system_event(ev);
    return RES_OK;
}

static Result ldn_add_filter(ldn_ctx *ctx, uint64_t mac_raw) {
    if (!ctx->test_loopback && !dm_net_local_play()) return LDN_RES_WIRELESS_OFF;
    ldn_mac mac;
    for (int i = 0; i < 6; i++) mac.raw[i] = (uint8_t)((mac_raw >> (8 * i)) & 0xffu);
    dm_host_mutex_lock(&ctx->mu);
    if (ctx->state == LDN_NONE) { pthread_mutex_unlock(&ctx->mu); return LDN_RES_INVALID_STATE; }
    if (!ldn_mac_in_filter(ctx, &mac)) {
        if (ctx->accept_filter_count >= LDN_MAX_FILTER) { pthread_mutex_unlock(&ctx->mu); return RES_FAIL; }
        ctx->accept_filter[ctx->accept_filter_count++] = mac;
    }
    pthread_mutex_unlock(&ctx->mu);
    return RES_OK;
}

static Result ldn_clear_filter(ldn_ctx *ctx) {
    if (!ctx->test_loopback && !dm_net_local_play()) return LDN_RES_WIRELESS_OFF;
    dm_host_mutex_lock(&ctx->mu);
    if (ctx->state == LDN_NONE) { pthread_mutex_unlock(&ctx->mu); return LDN_RES_INVALID_STATE; }
    ctx->accept_filter_count = 0;
    pthread_mutex_unlock(&ctx->mu);
    return RES_OK;
}

static Result ldn_reject(ldn_ctx *ctx, uint32_t ipv4_h) {
    if (!ctx->test_loopback && !dm_net_local_play()) return LDN_RES_WIRELESS_OFF;
    dm_host_mutex_lock(&ctx->mu);
    if (ctx->state != LDN_AP_CREATED) { pthread_mutex_unlock(&ctx->mu); return LDN_RES_INVALID_STATE; }
    int matched = 0;
    for (int i = 1; i < 8; i++) {
        if (ctx->info.ldn.nodes[i].is_connected && ctx->info.ldn.nodes[i].ipv4 == ipv4_h) {
            ctx->ap_reject_mask |= (uint8_t)(1u << i);
            matched = 1;
        }
    }
    if (matched) ldn_wake_pipe(ctx->ap_wake[1]);
    pthread_mutex_unlock(&ctx->mu);
    return RES_OK;
}

static Result ldn_set_wireless_controller_restriction(ldn_ctx *ctx, int restriction) {
    if (!ctx->test_loopback && !dm_net_local_play()) return LDN_RES_WIRELESS_OFF;
    if (restriction != 0 && restriction != 1) return LDN_RES_INVALID_ARG;
    dm_host_mutex_lock(&ctx->mu);
    if (ctx->state != LDN_INIT) { pthread_mutex_unlock(&ctx->mu); return LDN_RES_INVALID_STATE; }
    ctx->controller_restriction = restriction;
    pthread_mutex_unlock(&ctx->mu);
    return RES_OK;
}

// ---------- nn::ldn HLE_FORCE takeovers ----------
HLE_FORCE("_ZN2nn3ldn10InitializeEv", "local wireless: ldn_mitm LAN protocol under DM_NETWORK=lan or vlan, else wireless off (0x2ECB)", Result, h_ldn_Init, void) {
    Result r = ldn_init(&g_ldn);
    static atomic_int told;
    if (dm_net_local_play() && !atomic_exchange(&told, 1)) LOG("ldn: Initialize for local play (%s): 0x%x", dm_net_vlan() ? "vlan" : "lan", (unsigned)r);
    return r;
}
HLE_FORCE("_ZN2nn3ldn8FinalizeEv", "local wireless: closes active AP/station sessions", void, h_ldn_Fini, void) {
    ldn_fini(&g_ldn);
}
HLE_FORCE("_ZN2nn3ldn8GetStateEv", "local wireless: current nn::ldn::State (0 with wireless off)", int, h_ldn_State, void) {
    return ldn_get_state(&g_ldn);
}
HLE_FORCE("_ZN2nn3ldn22AttachStateChangeEventEPNS_2os15SystemEventTypeE", "local wireless state event: never fires with wireless off; autoclear signaled on state/node changes in DM_NETWORK=lan",
          void, h_ldn_Attach, void *ev) {
    int lan = dm_net_local_play();
    hle_bind_system_event(ev, lan ? 1 : 0);
    if (!lan) return;
    dm_host_mutex_lock(&g_ldn.mu);
    g_ldn.state_ev = ev;
    pthread_mutex_unlock(&g_ldn.mu);
}
HLE_FORCE("_ZN2nn3ldn11OpenStationEv", "local wireless: station role under DM_NETWORK=lan, else wireless off (0x2ECB)", Result, h_ldn_OpenSta, void) {
    return ldn_open_sta(&g_ldn);
}
HLE_FORCE("_ZN2nn3ldn12CloseStationEv", "local wireless: closes station role", Result, h_ldn_CloseSta, void) {
    return ldn_close_sta(&g_ldn);
}
HLE_FORCE("_ZN2nn3ldn15OpenAccessPointEv", "local wireless: access point role under DM_NETWORK=lan, else wireless off (0x2ECB)", Result, h_ldn_OpenAp, void) {
    return ldn_open_ap(&g_ldn);
}
HLE_FORCE("_ZN2nn3ldn16CloseAccessPointEv", "local wireless: closes access point role", Result, h_ldn_CloseAp, void) {
    return ldn_close_ap(&g_ldn);
}
HLE_FORCE("_ZN2nn3ldn10DisconnectEv", "local wireless: leaves joined network", Result, h_ldn_Disc, void) {
    return ldn_disconnect(&g_ldn);
}
HLE_FORCE("_ZN2nn3ldn14DestroyNetworkEv", "local wireless: tears down hosted network", Result, h_ldn_Destroy, void) {
    return ldn_destroy_network(&g_ldn);
}
HLE_FORCE("_ZN2nn3ldn4ScanEPNS0_11NetworkInfoEPiiRKNS0_10ScanFilterEi", "local wireless scan: ldn_mitm UDP Scan under DM_NETWORK=lan, else 0 found and wireless off (0x2ECB)",
          Result, h_ldn_Scan, void *out, int *n, int max, const void *f, int ch) {
    (void)ch;
    return ldn_scan(&g_ldn, out, n, max, f, 0);
}
HLE_FORCE("_ZN2nn3ldn11ScanPrivateEPNS0_11NetworkInfoEPiiRKNS0_10ScanFilterEi", "local wireless private scan: shares Scan under DM_NETWORK=lan, else 0 found and wireless off (0x2ECB)",
          Result, h_ldn_ScanP, void *out, int *n, int max, const void *f, int ch) {
    (void)ch;
    return ldn_scan(&g_ldn, out, n, max, f, 1);
}
HLE_FORCE("_ZN2nn3ldn13CreateNetworkERKNS0_13NetworkConfigERKNS0_14SecurityConfigERKNS0_10UserConfigE", "local wireless: creates hosted LAN room under DM_NETWORK=lan, else wireless off (0x2ECB)",
          Result, h_ldn_Create, const void *cfg, const void *sec, const void *user) {
    return ldn_create_network(&g_ldn, cfg, sec, NULL, user);
}
HLE_FORCE("_ZN2nn3ldn20CreateNetworkPrivateERKNS0_13NetworkConfigERKNS0_14SecurityConfigERKNS0_17SecurityParameterERKNS0_10UserConfigEiPKNS0_12AddressEntryE",
          "local wireless: creates hosted private LAN room under DM_NETWORK=lan, else wireless off (0x2ECB)",
          Result, h_ldn_CreateP, const void *cfg, const void *sec, const void *secprm, const void *user, int n, const void *addr_list) {
    (void)n; (void)addr_list;
    return ldn_create_network(&g_ldn, cfg, sec, secprm, user);
}
HLE_FORCE("_ZN2nn3ldn7ConnectERKNS0_11NetworkInfoERKNS0_14SecurityConfigERKNS0_10UserConfigEiNS0_13ConnectOptionE",
          "local wireless: connects to scanned host over TCP 11452 under DM_NETWORK=lan, else wireless off (0x2ECB)",
          Result, h_ldn_Connect, const void *ni, const void *sec, const void *user, int version, int opt) {
    (void)sec; (void)opt;
    return ldn_connect(&g_ldn, ni, user, version);
}
HLE_FORCE("_ZN2nn3ldn14ConnectPrivateERKNS0_13NetworkConfigERKNS0_14SecurityConfigERKNS0_17SecurityParameterERKNS0_10UserConfigEiNS0_13ConnectOptionE",
          "local wireless: connects to room matching NetworkConfig and SecurityParameter over TCP 11452 under DM_NETWORK=lan, else wireless off (0x2ECB)",
          Result, h_ldn_ConnectP, const void *cfg, const void *sec, const void *secprm, const void *user, int version, int opt) {
    (void)opt;
    return ldn_connect_private(&g_ldn, cfg, sec, secprm, user, version);
}
HLE_FORCE("_ZN2nn3ldn14GetNetworkInfoEPNS0_11NetworkInfoE", "local wireless: current NetworkInfo", Result, h_ldn_NetInfo, void *o) {
    return ldn_get_netinfo(&g_ldn, o, NULL, 0);
}
HLE_FORCE("_ZN2nn3ldn14GetNetworkInfoEPNS0_11NetworkInfoEPNS0_16NodeLatestUpdateEi", "local wireless: current NetworkInfo with per-node change tracking",
          Result, h_ldn_NetInfoUpd, void *o, void *upd, int count) {
    return ldn_get_netinfo(&g_ldn, o, upd, count);
}
HLE_FORCE("_ZN2nn3ldn14GetIpv4AddressEPNS0_11Ipv4AddressEPNS0_10SubnetMaskE", "local wireless: host IPv4 address and mask (host byte order)",
          Result, h_ldn_Ip, uint32_t *a, uint32_t *m) {
    return ldn_get_ipv4(&g_ldn, a, m);
}
HLE_FORCE("_ZN2nn3ldn20GetSecurityParameterEPNS0_17SecurityParameterE", "local wireless: security parameter of active room", Result, h_ldn_SecPrm, void *o) {
    return ldn_get_secprm(&g_ldn, o);
}
HLE_FORCE("_ZN2nn3ldn16SetAdvertiseDataEPKvm", "local wireless: updates AP advertise data and syncs stations", Result, h_ldn_Adv, const void *d, uint64_t n) {
    return ldn_set_adv(&g_ldn, d, n);
}
HLE_FORCE("_ZN2nn3ldn19GetDisconnectReasonEv", "local wireless: last disconnect reason", int, h_ldn_DiscReason, void) {
    dm_host_mutex_lock(&g_ldn.mu);
    int r = g_ldn.disconnect_reason;
    pthread_mutex_unlock(&g_ldn.mu);
    return r;
}
HLE_FORCE("_ZN2nn3ldn20AddAcceptFilterEntryENS0_10MacAddressE", "local wireless: adds MAC entry to AP accept filter", Result, h_ldn_Filter, uint64_t mac) {
    return ldn_add_filter(&g_ldn, mac);
}
HLE_FORCE("_ZN2nn3ldn17ClearAcceptFilterEv", "local wireless: clears AP accept filter", Result, h_ldn_ClearFilter, void) {
    return ldn_clear_filter(&g_ldn);
}
HLE_FORCE("_ZN2nn3ldn22SetStationAcceptPolicyENS0_12AcceptPolicyE", "local wireless: sets AP station accept policy", Result, h_ldn_Policy, int p) {
    return ldn_set_policy(&g_ldn, p);
}
HLE_FORCE("_ZN2nn3ldn6RejectENS0_11Ipv4AddressE", "local wireless: disconnects station matching IPv4 address", Result, h_ldn_Reject, uint32_t a) {
    return ldn_reject(&g_ldn, a);
}
HLE_FORCE("_ZN2nn3ldn16GetNetworkConfigEPNS0_13NetworkConfigE", "local wireless: network config of active room", Result, h_ldn_NetCfg, void *o) {
    return ldn_get_netcfg(&g_ldn, o);
}
HLE_FORCE("_ZN2nn3ldn32SetWirelessControllerRestrictionENS0_29WirelessControllerRestrictionE",
          "local wireless: records wireless controller restriction policy (no host controller limit)",
          Result, h_ldn_WirelessControllerRestriction, int restriction) {
    return ldn_set_wireless_controller_restriction(&g_ldn, restriction);
}
// The console's wireless switch, as nifm and the system settings report it: on where local wireless runs (DM_NETWORK=lan or vlan), else off as in airplane mode.
HLE_FORCE("_ZN2nn4nifm30IsWirelessCommunicationEnabledEv", "wireless communication: on under DM_NETWORK=lan or vlan, else off (airplane mode)", unsigned, h_nifm_WirelessOn, void) {
    return dm_net_local_play() ? 1u : 0u;
}
HLE_FORCE("_ZN2nn8settings6system20IsWirelessLanEnabledEv", "wireless LAN setting: on under DM_NETWORK=lan or vlan, else off (airplane mode)", unsigned, h_set_WlanOn, void) {
    return dm_net_local_play() ? 1u : 0u;
}
// The console leaves local play on its own, before the process ends (front_gpu_lost on iOS) or when its room is gone and the game plays on (DM_VLAN_OFFLINE): the access
// point's or the station's thread stops and closes its sockets, as DestroyNetwork and Disconnect do, so the other consoles see it leave instead of going quiet until they
// time out. The state event fires, the game reads None, and from then on every call answers wireless off, as a console switched to airplane mode
static void ldn_leave(ldn_ctx *ctx, const char *why) {
    dm_host_mutex_lock(&ctx->mu);
    int st = ctx->state;
    void *ev = ctx->state_ev;
    pthread_mutex_unlock(&ctx->mu);
    if (st == LDN_NONE) return;
    ldn_fini(ctx);
    if (ev) hle_signal_system_event(ev);
    LOG("local wireless: left (%s; it was %s)", why, st == LDN_AP_CREATED ? "hosting a network" : st == LDN_STA_CONNECTED ? "in a network" : "not in a network");
}
void dm_ldn_leave(const char *why) { ldn_leave(&g_ldn, why); }
// The session's end: the other consoles see this one leave, and the access point's or station's thread and sockets are given back. At DM_END_WAKE, so a guest thread waiting in a
// connect or a scan returns before the guest threads are paused; again at DM_END_STOP, for a network the game began in between (leaving one that is left does nothing)
static void ldn_wake(void) { ldn_leave(&g_ldn, "the session ended"); }
static void ldn_end(void) { ldn_leave(&g_ldn, "the session ended"); }
