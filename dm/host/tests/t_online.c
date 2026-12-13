#include <stdint.h>
#include <unistd.h>
#include <stdlib.h>
#include <stdio.h>
#include "../hle_online.c"

static dm_net_mode_t g_mode = DM_NET_VLAN;
dm_net_mode_t dm_net_mode(void) { return g_mode; }
static int g_room_gone;
int dm_net_room_gone(void) { return g_room_gone; }

uint64_t dm_account_identity(void) { const char *s = getenv("DM_NSA_ID"); return s ? strtoull(s, NULL, 16) : 0; }
static int checks, fails;
#define CHECK(c, s) do { checks++; int ok = !!(c); fails += !ok; printf("%s %s\n", ok ? "✓" : "✗", s); } while (0)

static const char *route(const char *name) {
    static char buf[256];
    return dm_online_route(name, buf, sizeof buf);
}

static size_t unb64url(const char *in, size_t n, char *out) {
    size_t len = 0;
    unsigned acc = 0;
    int bits = 0;
    for (size_t i = 0; i < n; i++) {
        const char *k = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_", *at = strchr(k, in[i]);
        if (!at || !in[i]) return 0;
        acc = acc << 6 | (unsigned)(at - k);
        bits += 6;
        if (bits >= 8) { bits -= 8; out[len++] = (char)(acc >> bits & 0xff); }
    }
    out[len] = 0;
    return len;
}

static int claims_have(const char *jwt, const char *want) {
    const char *a = strchr(jwt, '.'), *b = a ? strchr(a + 1, '.') : NULL;
    char claims[4096];
    return a && b && (size_t)(b - a - 1) < sizeof claims * 3 / 4 && unb64url(a + 1, (size_t)(b - a - 1), claims) && strstr(claims, want);
}

int main(void) {
    setenv("DM_ROOM_SERVER", "10.13.0.1", 1);
    setenv("DM_ROOM_NAT", "10.13.255.253", 1);
    setenv("DM_ROOM_NAT_ALT", "10.13.255.254", 1);
    CHECK(dm_online_enabled(), "a room with a room server turns online on");
    g_room_gone = 1;
    CHECK(!dm_online_enabled(), "leaving the room while the game runs turns online off");
    g_room_gone = 0;
    CHECK(dm_online_enabled(), "and a room again turns it back on");
    CHECK(!strcmp(route("g1234abcd-lp1.s.n.srv.nintendo.net"), "10.13.0.1"), "a game server goes to the room server");
    CHECK(!strcmp(route("e0d67c509fb203858ebcb2fe3f88c2aa.baas.nintendo.com"), "10.13.0.1"), "the account server goes to the room server");
    CHECK(!strcmp(route("Accounts.Nintendo.co.jp."), "10.13.0.1"), "case and a trailing dot do not matter");
    CHECK(!strcmp(route("nncs1-lp1.n.n.srv.nintendo.net"), "10.13.255.253"), "the NAT check's first server has an address no player has");
    CHECK(!strcmp(route("nncs2-lp1.n.n.srv.nintendo.net"), "10.13.255.254"), "its second server answers from the other address");
    CHECK(!strcmp(route("nncs2.p01.lp1.n.n.srv.nintendo.net"), "10.13.255.254"), "the Switch 2 form of it too");
    CHECK(!strcmp(route("g%.s.n.srv.nintendo.net"), "10.13.0.1"), "a name with the environment placeholder is Nintendo's too");
    char fq[256];
    CHECK(!strcmp(dm_online_fqdn("g2035bb00-%.s.n.srv.nintendo.net", fq, sizeof fq), "g2035bb00-lp1.s.n.srv.nintendo.net"), "TLS gets the server name with the environment in place of %");
    CHECK(!strcmp(dm_online_fqdn("example.com", fq, sizeof fq), "example.com"), "a name without % stays as it is");
    char friends[] = "/tmp/t_online_friends_XXXXXX";
    int ffd = mkstemp(friends);
    FILE *ff = ffd >= 0 ? fdopen(ffd, "w") : NULL;
    if (ff) {
        fputs("a1b2c3d4e5f60718\t2\t1\tSelina\n00000000000000aa\t1\t0\tKaito\nbad\n00000000000000bb\t0\t0\t\n", ff);
        fclose(ff);
        setenv("DM_ONLINE_FRIENDS", friends, 1);
        setenv("DM_NSA_ID", "00000000000000a0", 1);
        static uint8_t list[4 * 0x200];
        uint8_t any[16] = {0}, in_room[16] = {2}, favorites[16] = {0};
        favorites[4] = 1;
        int count = -1;
        uint64_t id = 0;
        CHECK(!dm_online_friends(&count, list, 0, 4, any, 0) && count == 3, "the friend list has every friend in the file and skips a bad line");
        memcpy(&id, list + 0x10, 8);
        CHECK(id == 0xa1b2c3d4e5f60718ull && !strcmp((char *)list + 0x18, "Selina") && list[0x58] == 2 && list[0x5c] == 1 && list[0x120] == 1 && list[0x128] == 1,
              "a friend in the room: account id, nickname, in-room status, favorite, valid");
        CHECK(!dm_online_friends(&count, list, 0, 4, in_room, 0) && count == 1, "the online-play filter keeps friends in the room");
        CHECK(!dm_online_friends(&count, list, 0, 4, favorites, 0) && count == 1, "the favorite filter keeps favorites");
        CHECK(!dm_online_friends(&count, list, 1, 4, any, 1) && count == 2 && (memcpy(&id, list, 8), id == 0xaa), "account ids from an offset");
        CHECK(dm_online_owns("_ZN2nn7friends13GetFriendListEPiPNS0_6FriendERKNS_7account3UidEiiRKNS0_12FriendFilterE") && !dm_online_owns("_ZN2nn4nifm10InitializeEv"),
              "in a room the friend list is the room's, not the local play table's");
        static uint8_t profiles[2 * 0x100];
        uint64_t asked[2] = {0xa1b2c3d4e5f60718ull, 0x1234};
        CHECK(!dm_online_profiles(profiles, asked, 2) && (memcpy(&id, profiles, 8), id == asked[0]) && !strcmp((char *)profiles + 8, "Selina") && profiles[0xd0] == 1,
              "a friend's profile has their name");
        CHECK((memcpy(&id, profiles + 0x100, 8), id == 0x1234) && !profiles[0x108] && profiles[0x1d0] == 1, "someone who is not a friend gets a valid profile with no name");
        g_room_gone = 1;
        CHECK(!dm_online_enabled() && dm_account_identity() == 0xa0 && !dm_online_friends(&count, list, 0, 4, any, 0) && count == 3 &&
              dm_online_owns("_ZN2nn7friends13GetFriendListEPiPNS0_6FriendERKNS_7account3UidEiiRKNS0_12FriendFilterE"),
              "offline an online identity keeps the game's friend list");
        g_room_gone = 0;
        unsetenv("DM_ONLINE_FRIENDS");
        unsetenv("DM_NSA_ID");
        CHECK(!dm_account_identity() && !dm_online_owns("_ZN2nn7friends13GetFriendListEPiPNS0_6FriendEiiRKNS0_12FriendFilterE"), "a local-only player has no friend list");
        unlink(friends);
    }
    CHECK(!strcmp(route("cdn.%.example.org"), "cdn.lp1.example.org"), "another name gets the placeholder filled and keeps its host");
    CHECK(!strcmp(route("example.com"), "example.com"), "any other name is left alone");
    CHECK(!strcmp(route("notnintendo.net"), "notnintendo.net"), "a name that only ends like Nintendo's is left alone");
    CHECK(dm_online_trusts("g1234abcd-lp1.s.n.srv.nintendo.net") && !dm_online_trusts("example.com"), "TLS trusts the room server only for Nintendo's names");
    const uint8_t *der = NULL;
    size_t n = dm_online_ca_der(&der);
    CHECK(n > 300 && der && der[0] == 0x30 && der[1] == 0x82, "the built-in authority the game imports is a DER certificate");
    CHECK(memmem(der, n, "nxroomserver room CA", 20) != NULL, "it is the room CA the room server signs its certificates with");
    uint32_t size = 0;
    CHECK(dm_online_builtin_size(&size, 3) == 0 && size == 4 * sizeof(online_cert_info) + n, "the built-in certificates hold one entry per id asked for and an end");
    uint8_t buf[8192];
    void *info = NULL;
    uint32_t ids[3] = {7, 1, 0x3e8};
    CHECK(dm_online_builtin_certs(&info, buf, sizeof buf, ids, 3) == 0, "the game gets its authorities");
    online_cert_info *got = info;
    CHECK(got[0].id == 7 && got[1].id == 1 && got[2].id == 0x3e8 && got[3].id == 0 && got[3].data == NULL, "each under the id it asked for, then an empty entry");
    CHECK(got[0].status == 0 && got[2].size == n && got[2].data && !memcmp(got[2].data, der, n), "every entry is the room CA, enabled and trusted");
    uint32_t id = 7;
    CHECK(dm_online_builtin_certs(&info, buf, 16, &id, 1) == 1 && dm_online_builtin_certs(&info, buf, (unsigned)(2 * sizeof(online_cert_info) + n - 1), &id, 1) == 1, "a buffer too small is refused");
    setenv("DM_ONLINE_AUD", "ed9e2f05d286f7b8", 1);
    char jwt[8192];
    uint64_t len = 0;
    CHECK(dm_online_id_token(0x4e580000000004d2ull, 0xd15c0000000000abull, &len, jwt, sizeof jwt) == 0 && len == strlen(jwt), "an id token is made");
    CHECK(claims_have(jwt, "\"di\":\"d15c0000000000ab\""), "it names this device in di");
    CHECK(claims_have(jwt, "\"sub\":\"4e580000000004d2\""), "its subject is the account id");
    CHECK(claims_have(jwt, "\"aud\":\"ed9e2f05d286f7b8\""), "it names the game's audience");
    char app[64];
    snprintf(app, sizeof app, "\"nintendo\":{\"ai\":\"%016llx\"", (unsigned long long)DM_GAME_PROGRAM_ID);
    CHECK(claims_have(jwt, app), "it names the game's application id");
    CHECK(dm_online_id_token(1, 2, &len, jwt, 10) == 1, "a buffer too small for the token is refused");
    printf("online: %d checks, %d failed\n", checks, fails);
    return fails != 0;
}
