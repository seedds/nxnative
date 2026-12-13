#define DM_ONLINE_IMPL
#include "online.h"
#include "net_socket.h"
#include "hle.h"
#include "account_users.h"
#include <ctype.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

// The room CA (nxroomserver's ca/room-ca.pem), handed to the game as its built-in authorities for every id it asks for. The room server signs a
// certificate for each name with it. Games whose own TLS stack checks the chain against these authorities need it: Pokémon Scarlet's NPLN client
// (gRPC with its own TLS) closed every handshake against a certificate nothing here vouched for. Its key is public: the room's links authenticate
// members, and nn::ssl connections to the room server are trusted without it (dm_online_trusts). The host has none of the console's real
// authorities to hand out beside it.
static const char k_builtin_ca[] =
    "-----BEGIN CERTIFICATE-----\n"
    "MIIBszCCAVigAwIBAgIUfX6pAXSqwBLaCIkr0BPEh5+6d70wCgYIKoZIzj0EAwIw\n"
    "NjEVMBMGA1UECgwMbnhyb29tc2VydmVyMR0wGwYDVQQDDBRueHJvb21zZXJ2ZXIg\n"
    "cm9vbSBDQTAgFw0yMDAxMDEwMDAwMDBaGA8yMDk5MTIzMTAwMDAwMFowNjEVMBMG\n"
    "A1UECgwMbnhyb29tc2VydmVyMR0wGwYDVQQDDBRueHJvb21zZXJ2ZXIgcm9vbSBD\n"
    "QTBZMBMGByqGSM49AgEGCCqGSM49AwEHA0IABE3Xd0YgQnm0waft+xLmciAlMT5+\n"
    "qx0ktOsWkrVIn5+aZZmjsOydIZtaEXDPYCQCuOvebwl8fZIP9akSYFTtzFOjQjBA\n"
    "MA4GA1UdDwEB/wQEAwIBhjAdBgNVHQ4EFgQUIrmUsvm4ljmmnKmtzEt0nRU3f4Ew\n"
    "DwYDVR0TAQH/BAUwAwEB/zAKBggqhkjOPQQDAgNJADBGAiEAtc3+Eh21/jtUUrdq\n"
    "SfcLCkcDCzLrKfWzTKK3HcDh5FgCIQCA767PCoRj+X6qySaxQpLzoY+pcETuPh4W\n"
    "hWT177l+6A==\n"
    "-----END CERTIFICATE-----\n";

static const char *env_or(const char *name, const char *fallback) {
    const char *v = getenv(name);
    return v && *v ? v : fallback;
}

// In-game online play goes to the room's own server (the room host's app runs it, DM_ROOM_SERVER on the room's
// virtual LAN): the network service account, its id token, the friend list, nsd and the network clock are available in a
// room that has one, and the names of Nintendo's servers resolve to it. TLS to those names accepts the room server's own
// certificate: the room's links already authenticate every member.
int dm_online_enabled(void) {
    static _Atomic int known = -1;
    int v = atomic_load(&known);
    if (v < 0) {
        const char *server = getenv("DM_ROOM_SERVER");
        v = server && *server && dm_net_vlan();
        if (v) LOG("[net] online: in-game online goes to the room server at %s", server);
        atomic_store(&known, v);
    }
    return v && !dm_net_room_gone();
}

static int under(const char *s, size_t n, const char *domain) {
    size_t k = strlen(domain);
    return n >= k && !memcmp(s + n - k, domain, k) && (n == k || s[n - k - 1] == '.');
}

// The name lowercased, the environment placeholder filled ("%" is lp1) and a trailing dot dropped; 1 when it is one of Nintendo's
// A server name as nsd hands it on: "%" is the environment (lp1), lower case, no trailing dot
static size_t expand(const char *name, char *low, size_t cap) {
    size_t n = 0;
    for (const char *c = name; *c && n + 4 < cap; c++) {
        if (*c == '%') { memcpy(low + n, "lp1", 3); n += 3; }
        else low[n++] = (char)tolower((unsigned char)*c);
    }
    while (n && low[n - 1] == '.') n--;
    low[n] = 0;
    return n;
}

static int nintendo_name(const char *name, char *low, size_t cap, size_t *len) {
    size_t n = expand(name, low, cap);
    *len = n;
    return under(low, n, "nintendo.net") || under(low, n, "nintendo.com") || under(low, n, "nintendo.co.jp");
}

const char *dm_online_fqdn(const char *name, char *buf, size_t cap) {
    if (!name || !buf || cap < 5 || !dm_online_enabled() || !strchr(name, '%')) return name;
    expand(name, buf, cap);
    return buf;
}

int dm_online_trusts(const char *host) {
    char low[256];
    size_t n;
    return host && dm_online_enabled() && nintendo_name(host, low, sizeof low, &n);
}

const char *dm_online_route(const char *name, char *buf, size_t cap) {
    if (!name || !buf || !cap || !dm_online_enabled()) return name;
    char low[256];
    size_t n;
    if (!nintendo_name(name, low, sizeof low, &n)) {
        if (!strchr(name, '%')) return name;
        snprintf(buf, cap, "%s", low);
        return buf;
    }
    // The NAT check's two servers have addresses no player has (DM_ROOM_NAT, DM_ROOM_NAT_ALT): every device's bridge answers them,
    // the second from another address so the game can tell an open NAT, and the room's own address would drop replies on the host
    int nat = under(low, n, "n.n.srv.nintendo.net") && !strncmp(low, "nncs", 4) && (low[4] == '1' || low[4] == '2') && (low[5] == '-' || low[5] == '.');
    const char *server = nat ? getenv(low[4] == '1' ? "DM_ROOM_NAT" : "DM_ROOM_NAT_ALT") : NULL;
    snprintf(buf, cap, "%s", server && *server ? server : getenv("DM_ROOM_SERVER"));
    static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
    static char seen[32][96];
    static int nseen;
    pthread_mutex_lock(&lock);
    int fresh = 1;
    for (int i = 0; i < nseen && fresh; i++) fresh = strncmp(seen[i], low, sizeof seen[i] - 1) != 0;
    if (fresh && nseen < 32) snprintf(seen[nseen++], sizeof seen[0], "%s", low);
    pthread_mutex_unlock(&lock);
    if (fresh) LOG("[net] online: %s goes to the room server at %s", low, buf);
    return buf;
}

static uint8_t g_ca[4096];
static size_t g_ca_len;
static pthread_once_t g_ca_once = PTHREAD_ONCE_INIT;

static size_t pem_to_der(const char *pem, uint8_t *out, size_t cap) {
    const char *p = strstr(pem, "-----BEGIN CERTIFICATE-----"), *q = p ? strstr(p, "-----END CERTIFICATE-----") : NULL;
    if (!p || !q) return 0;
    size_t len = 0;
    unsigned acc = 0;
    int bits = 0;
    for (p += 27; p < q && len < cap; p++) {
        int v = *p >= 'A' && *p <= 'Z' ? *p - 'A' : *p >= 'a' && *p <= 'z' ? *p - 'a' + 26 : *p >= '0' && *p <= '9' ? *p - '0' + 52 : *p == '+' ? 62 : *p == '/' ? 63 : -1;
        if (v < 0) continue;
        acc = (acc << 6 | (unsigned)v) & 0xffffff;
        bits += 6;
        if (bits >= 8) { bits -= 8; out[len++] = (uint8_t)(acc >> bits); }
    }
    return len;
}

static void load_ca(void) { g_ca_len = pem_to_der(k_builtin_ca, g_ca, sizeof g_ca); }

size_t dm_online_ca_der(const uint8_t **der) {
    if (der) *der = NULL;
    if (!dm_online_enabled()) return 0;
    pthread_once(&g_ca_once, load_ca);
    if (der) *der = g_ca;
    return g_ca_len;
}

typedef struct { uint32_t id, status, size, pad; const uint8_t *data; } online_cert_info;

static size_t builtin_entries(unsigned count) { return (size_t)(count ? count : 1) + 1; }

uint32_t dm_online_builtin_size(uint32_t *out, unsigned count) {
    const uint8_t *der;
    size_t n = dm_online_ca_der(&der);
    if (out) *out = n ? (uint32_t)(builtin_entries(count) * sizeof(online_cert_info) + n) : 0;
    return n ? 0 : 1;
}

uint32_t dm_online_builtin_certs(void **out, uint8_t *buf, unsigned cap, const void *ids, unsigned count) {
    const uint8_t *der;
    size_t n = dm_online_ca_der(&der);
    size_t entries = builtin_entries(ids ? count : 0), head = entries * sizeof(online_cert_info);
    if (!n || !out || !buf || cap < head + n) return 1;
    online_cert_info *info = (online_cert_info *)buf;
    memset(info, 0, head);
    memcpy(buf + head, der, n);
    for (size_t i = 0; i + 1 < entries; i++) {
        info[i].id = ids && count ? ((const uint32_t *)ids)[i] : 0;
        info[i].size = (uint32_t)n;
        info[i].data = buf + head;
    }
    *out = info;
    return 0;
}

static size_t b64url(const uint8_t *in, size_t n, char *out) {
    static const char k[] = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_";
    size_t o = 0;
    for (size_t i = 0; i < n; i += 3) {
        uint32_t v = (uint32_t)in[i] << 16 | (i + 1 < n ? (uint32_t)in[i + 1] << 8 : 0) | (i + 2 < n ? in[i + 2] : 0);
        out[o++] = k[v >> 18];
        out[o++] = k[v >> 12 & 63];
        if (i + 1 < n) out[o++] = k[v >> 6 & 63];
        if (i + 2 < n) out[o++] = k[v & 63];
    }
    out[o] = 0;
    return o;
}

static int json_safe(const char *s) {
    for (; *s; s++) if (*s == '"' || *s == '\\' || (unsigned char)*s < 0x20) return 0;
    return 1;
}

static void display_version(char out[17]) {
    memset(out, 0, 17);
    char nacp[16];
    if (!dm_control_read(0x3060, nacp, sizeof nacp, NULL, 0) && nacp[0]) memcpy(out, nacp, strnlen(nacp, 16));
    else snprintf(out, 17, "1.0.0");
}

// The network service account's id token, made here: its subject is the account id (the player, the same on all their
// devices), `di` this device (so one player on two devices is two players to the room server), its version the game's
// display version, and `nintendo.ai` the game's application id (NPLN tokens name the app, and two versions of one game
// share a room).
uint32_t dm_online_id_token(uint64_t id, uint64_t device, uint64_t *n, char *buf, uint64_t cap) {
    const char *token = "nx2.none", *aud = env_or("DM_ONLINE_AUD", "0000000000000000");
    char version[17];
    display_version(version);
    if (!json_safe(token)) token = "nx2.none";
    if (!json_safe(aud)) aud = "0000000000000000";
    if (!json_safe(version)) snprintf(version, sizeof version, "1.0.0");
    char claims[3072];
    uint64_t now = (uint64_t)time(NULL);
    int cn = snprintf(claims, sizeof claims,
                      "{\"iss\":\"https://e0d67c509fb203858ebcb2fe3f88c2aa.baas.nintendo.com\",\"aud\":\"%s\",\"typ\":\"id_token\",\"sub\":\"%016llx\","
                      "\"di\":\"%016llx\",\"sn\":\"XAW10000000000\",\"hm\":true,\"tv\":\"%s\",\"iat\":%llu,\"exp\":%llu,\"nnex\":\"%s\","
                      "\"nintendo\":{\"ai\":\"%016llx\",\"av\":\"%s\"}}",
                      aud, (unsigned long long)id, (unsigned long long)device, version, (unsigned long long)now, (unsigned long long)now + 3600, token,
                      (unsigned long long)DM_GAME_PROGRAM_ID, version);
    if (cn <= 0 || cn >= (int)sizeof claims) return 1;
    static const char header[] = "{\"alg\":\"RS256\",\"typ\":\"JWT\"}";
    uint8_t sig[64];
    arc4random_buf(sig, sizeof sig);
    char jwt[4600];
    size_t o = b64url((const uint8_t *)header, sizeof header - 1, jwt);
    jwt[o++] = '.';
    o += b64url((const uint8_t *)claims, (size_t)cn, jwt + o);
    jwt[o++] = '.';
    o += b64url(sig, sizeof sig, jwt + o);
    if (!buf || cap <= o) return 1;
    memcpy(buf, jwt, o + 1);
    if (n) *n = o;
    static _Atomic int said;
    if (!atomic_exchange(&said, 1))
        LOG("[net] online: id token for %016llx, version %s", (unsigned long long)id, version);
    return 0;
}

// The game's friend list in a room: the player's friends, from the file the front end writes (DM_ONLINE_FRIENDS), one per line:
// network service account id (hex), status (0 offline, 1 online, 2 in this room), favorite (0 or 1), nickname. Read at every call,
// so a friend who joins the room shows up. nn::friends::Friend is 0x200 bytes (SDK getters): account id at 0x10, nickname at 0x18,
// presence status at 0x58, same presence group at 0x5c, favorite at 0x120, valid at 0x128.
enum { FRIEND_SIZE = 0x200, FRIENDS_MAX = 300 };

typedef struct { uint64_t id; uint32_t status; uint8_t favorite; char name[33]; } room_friend;

static int read_friends(room_friend *list, int cap) {
    const char *path = getenv("DM_ONLINE_FRIENDS");
    FILE *f = path && *path ? fopen(path, "r") : NULL;
    if (!f) return 0;
    char line[256];
    int n = 0;
    while (n < cap && fgets(line, sizeof line, f)) {
        char *fields[4] = {0}, *save = NULL, *p = line;
        for (int i = 0; i < 4; i++) { fields[i] = strtok_r(p, i < 3 ? "\t" : "\n", &save); p = NULL; }
        if (!fields[0] || !fields[1] || !fields[2]) continue;
        room_friend *r = &list[n];
        memset(r, 0, sizeof *r);
        r->id = strtoull(fields[0], NULL, 16);
        r->status = (uint32_t)strtoul(fields[1], NULL, 10);
        r->favorite = fields[2][0] == '1';
        if (fields[3]) snprintf(r->name, sizeof r->name, "%s", fields[3]);
        if (r->id) n++;
    }
    fclose(f);
    return n;
}

static int friend_wanted(const room_friend *r, const uint8_t *filter) {
    if (!filter) return 1;
    uint32_t status;
    memcpy(&status, filter, sizeof status);
    if (status == 1 && r->status != 1) return 0;
    if (status == 2 && r->status != 2) return 0;
    if (status == 3 && r->status == 0) return 0;
    if (filter[4] && !r->favorite) return 0;
    if (filter[5] && r->status != 2) return 0;
    return 1;
}

uint32_t dm_online_friends(int *count, void *out, int offset, int max, const void *filter, int ids) {
    if (!count) return 1;
    *count = 0;
    static room_friend list[FRIENDS_MAX];
    static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
    pthread_mutex_lock(&lock);
    int total = read_friends(list, FRIENDS_MAX), seen = 0, written = 0;
    for (int i = 0; i < total && written < max; i++) {
        if (!friend_wanted(&list[i], filter)) continue;
        if (seen++ < offset) continue;
        if (!out) { written++; continue; }
        if (ids) {
            memcpy((uint8_t *)out + (size_t)written * 8, &list[i].id, 8);
        } else {
            uint8_t *f = (uint8_t *)out + (size_t)written * FRIEND_SIZE;
            memset(f, 0, FRIEND_SIZE);
            memcpy(f + 0x10, &list[i].id, 8);
            memcpy(f + 0x18, list[i].name, strlen(list[i].name));
            memcpy(f + 0x58, &list[i].status, 4);
            f[0x5c] = list[i].status == 2;
            f[0x120] = list[i].favorite;
            f[0x128] = 1;
        }
        written++;
    }
    static int told;
    if (!told) { told = 1; LOG("[net] the friend list: %d friends of the player's online identity", total); }
    pthread_mutex_unlock(&lock);
    *count = written;
    return 0;
}

// nn::friends::Profile is 0x100 bytes (SDK getters): account id at 0, nickname at 8, valid at 0xd0. A friend gets their name;
// anyone else (met in a room, not a friend) gets a valid profile with an empty name, as a console that cannot reach them
uint32_t dm_online_profiles(void *out, const uint64_t *ids, int count) {
    if (!out || !ids || count < 0) return 1;
    static room_friend list[FRIENDS_MAX];
    static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
    pthread_mutex_lock(&lock);
    int total = read_friends(list, FRIENDS_MAX);
    for (int i = 0; i < count; i++) {
        uint8_t *p = (uint8_t *)out + (size_t)i * 0x100;
        memset(p, 0, 0x100);
        memcpy(p, &ids[i], 8);
        for (int k = 0; k < total; k++)
            if (list[k].id == ids[i]) { memcpy(p + 8, list[k].name, strlen(list[k].name)); break; }
        p[0xd0] = ids[i] != 0;
    }
    pthread_mutex_unlock(&lock);
    return 0;
}

int dm_online_owns(const char *name) {
    static const char list[] = "_ZN2nn7friends13GetFriendList";
    return name && dm_account_identity() && !strncmp(name, list, sizeof list - 1);
}
