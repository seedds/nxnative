// HTTP discovery's TXT rule (lan_discovery.m): which advertised services this game contacts and accepts as peers.
// The same title, or another title whose control data lists a LocalCommunicationId this game's lists (Pokemon Scarlet
// and Violet, #3807); never another protocol version, a malformed record or this process. No network: the records are
// built in memory, and the control data is a file named by DM_CONTROL_NACP.
#include "../lan_discovery.m"
#include <stdlib.h>

static int g_checks, g_fails;
#define CHECK(c) do { g_checks++; if (!(c)) { g_fails++; fprintf(stderr, "FAIL %s:%d: %s\n", __FILE__, __LINE__, #c); } } while (0)

#define SCARLET "0100A3D008C5C000"
#define VIOLET "01008F6008C5E000"
static const uint64_t SHARED = 0x0100a3d008c5c000ull, OTHER = 0x0100000000001234ull;

static nw_txt_record_t make_txt(const char *ver, const char *id, const char *title, const char *lcid) {
    nw_txt_record_t t = nw_txt_record_create_dictionary();
    const char *kv[][2] = { { "txtvers", "1" }, { "nxproto", DM_LAN_PROTO }, { "nxver", ver }, { "nxid", id }, { "nxtitle", title },
                            { "path", DM_LAN_HTTP_PATH }, { "nxlcid", lcid } };
    for (size_t i = 0; i < sizeof kv / sizeof kv[0]; i++)
        if (kv[i][1]) nw_txt_record_set_key(t, kv[i][0], (const uint8_t *)kv[i][1], strlen(kv[i][1]));
    return t;
}
// This process plays the game `title`, whose control data lists `ids`
static void become(const char *id, const char *title, const uint64_t *ids, int n) {
    snprintf(g_id, sizeof g_id, "%s", id);
    snprintf(g_title, sizeof g_title, "%s", title);
    lcid_set(ids, n);
}
static int matches(nw_txt_record_t txt, const char *name, const char *want_id, const char *want_title) {
    char id[17] = "", title[17] = "";
    int r = txt_match(txt, name, id, title);
    if (r && (strcmp(id, want_id) || strcmp(title, want_title))) return -1;
    return r;
}
static int answers(const char *json, const char *id, const char *title) {
    lan_svc k = { 0 };
    snprintf(k.id, sizeof k.id, "%s", id);
    snprintf(k.title, sizeof k.title, "%s", title);
    return answer_ok([NSData dataWithBytes:json length:strlen(json)], &k);
}

static void check_control_data(void) {
    char dir[] = "/tmp/t_lan_discovery.XXXXXX", path[256];
    CHECK(mkdtemp(dir) != NULL);
    snprintf(path, sizeof path, "%s/control.nacp", dir);
    static uint8_t nacp[0x4000];
    const uint64_t ids[LAN_LCID_MAX] = { SHARED, 0, UINT64_MAX, SHARED, OTHER, 0, 0, 0 };
    memcpy(nacp + LAN_NACP_LCID, ids, sizeof ids);
    FILE *f = fopen(path, "wb");
    CHECK(f && fwrite(nacp, 1, sizeof nacp, f) == sizeof nacp);
    if (f) fclose(f);
    setenv("DM_CONTROL_NACP", path, 1);
    g_instance[0] = 0;
    ensure_instance();
    char want[24] = "";
    snprintf(want, sizeof want, "%s", DM_GAME_APP_TITLE_ID);
    for (char *p = want; *p; p++) if (*p >= 'a' && *p <= 'f') *p -= 'a' - 'A';
    CHECK(!strcmp(g_title, want));
    // unused (0) and AutoLocalCommunicationId (-1) entries are no network; each ID once, in order
    CHECK(g_nlcid == 2 && g_lcid[0] == SHARED && g_lcid[1] == OTHER);
    CHECK(!strcmp(g_lcid_text, "0100A3D008C5C000,0100000000001234"));
    // advertised as nxlcid beside the title
    char v[LAN_LCID_MAX * 17];
    nw_txt_record_t ad = advert_txt();
    CHECK(txt_value(ad, "nxlcid", v, sizeof v) && !strcmp(v, g_lcid_text));
    CHECK(txt_value(ad, "nxtitle", v, sizeof v) && !strcmp(v, g_title));
    // an unused first entry stands for the program ID, as hle_ldn.c resolves AutoLocalCommunicationId
    char pid[17];
    snprintf(pid, sizeof pid, "%016llX", (unsigned long long)DM_GAME_PROGRAM_ID);
    const uint64_t later[LAN_LCID_MAX] = { 0, OTHER };
    memcpy(nacp + LAN_NACP_LCID, later, sizeof later);
    f = fopen(path, "wb");
    CHECK(f && fwrite(nacp, 1, sizeof nacp, f) == sizeof nacp);
    if (f) fclose(f);
    g_instance[0] = 0;
    ensure_instance();
    char want_list[40];
    snprintf(want_list, sizeof want_list, "%s,0100000000001234", pid);
    CHECK(g_nlcid == (DM_GAME_PROGRAM_ID == OTHER ? 1 : 2) && g_lcid[0] == DM_GAME_PROGRAM_ID);
    CHECK(DM_GAME_PROGRAM_ID == OTHER || !strcmp(g_lcid_text, want_list));
    // a short file is no control data: the program ID alone
    f = fopen(path, "wb");
    CHECK(f && fwrite(nacp, 1, LAN_NACP_LCID + 8, f) == LAN_NACP_LCID + 8);
    if (f) fclose(f);
    g_instance[0] = 0;
    ensure_instance();
    CHECK(g_nlcid == 1 && g_lcid[0] == DM_GAME_PROGRAM_ID && !strcmp(g_lcid_text, pid));
    ad = advert_txt();
    CHECK(txt_value(ad, "nxlcid", v, sizeof v) && !strcmp(v, pid));
    // with no control data at all, the same
    unlink(path);
    g_instance[0] = 0;
    ensure_instance();
    CHECK(g_nlcid == 1 && g_lcid[0] == DM_GAME_PROGRAM_ID);
    rmdir(dir);
    unsetenv("DM_CONTROL_NACP");
}

static void check_lcid_set(void) {
    const uint64_t eight[LAN_LCID_MAX] = { 1, 2, 3, 4, 5, 6, 7, 0xFEDCBA9876543210ull };
    lcid_set(eight, LAN_LCID_MAX);
    CHECK(g_nlcid == 8 && strlen(g_lcid_text) == 8 * 16 + 7);
    CHECK(!strcmp(g_lcid_text + 7 * 17, "FEDCBA9876543210"));
    lcid_set(NULL, 0);
    CHECK(g_nlcid == 0 && !g_lcid_text[0]);
}

static void check_match(void) {
    const uint64_t shared[] = { SHARED }, other[] = { OTHER }, both[] = { OTHER, SHARED };
    char ver[8];
    snprintf(ver, sizeof ver, "%d", DM_LAN_VERSION);
    const char *violet_id = "1111111111111111", *name = "nxnative-1111111111111111";

    // Violet advertises; Scarlet browses
    become(violet_id, VIOLET, shared, 1);
    nw_txt_record_t violet = advert_txt();
    become("2222222222222222", SCARLET, shared, 1);
    CHECK(matches(violet, name, violet_id, VIOLET) == 1);              // one ID both list
    CHECK(matches(violet, "nxnative-1111111111111111 (2)", violet_id, VIOLET) == 1);
    become("2222222222222222", SCARLET, both, 2);
    CHECK(matches(violet, name, violet_id, VIOLET) == 1);              // any entry of either list
    become("2222222222222222", SCARLET, other, 1);
    CHECK(matches(violet, name, violet_id, VIOLET) == 0);              // no ID in common
    become("2222222222222222", SCARLET, NULL, 0);
    CHECK(matches(violet, name, violet_id, VIOLET) == 0);              // this game lists no ID
    become(violet_id, VIOLET, shared, 1);
    CHECK(matches(violet, name, violet_id, VIOLET) == 0);              // this process
    become("3333333333333333", VIOLET, NULL, 0);
    CHECK(matches(violet, name, violet_id, VIOLET) == 1);              // the same title needs no ID

    // Violet listing no ID advertises no nxlcid: only Violet meets it
    become(violet_id, VIOLET, NULL, 0);
    nw_txt_record_t bare = advert_txt();
    become("2222222222222222", SCARLET, shared, 1);
    CHECK(matches(bare, name, violet_id, VIOLET) == 0);
    become("3333333333333333", VIOLET, shared, 1);
    CHECK(matches(bare, name, violet_id, VIOLET) == 1);

    // Records that share nothing, seen by Scarlet
    become("2222222222222222", SCARLET, shared, 1);
    const char nine[] = "0000000000000001,0000000000000002,0000000000000003,0000000000000004,0000000000000005,"
                        "0000000000000006,0000000000000007,0000000000000008,0100A3D008C5C000";   // one more ID than LAN_LCID_MAX
    const char *bad[] = { "0100a3d008c5c000", "0100A3D008C5C00", "0100A3D008C5C0000", "0100A3D008C5C000,", ",0100A3D008C5C000",
                          "0100A3D008C5C000,XYZ", "0100A3D008C5C000;0100000000001234", "0100A3D008C5C000 ", "", nine };
    for (size_t i = 0; i < sizeof bad / sizeof bad[0]; i++) {
        int r = matches(make_txt(ver, violet_id, VIOLET, bad[i]), name, violet_id, VIOLET);
        if (r) fprintf(stderr, "FAIL nxlcid \"%s\" matched\n", bad[i]);
        CHECK(r == 0);
    }
    CHECK(matches(make_txt(ver, violet_id, VIOLET,
                           "0000000000000001,0000000000000002,0000000000000003,0000000000000004,0000000000000005,"
                           "0000000000000006,0000000000000007,0100A3D008C5C000"), name, violet_id, VIOLET) == 1);   // eight IDs
    CHECK(matches(make_txt(ver, violet_id, "01008f6008c5e000", "0100A3D008C5C000"), name, violet_id, VIOLET) == 0);    // title not uppercase hex
    CHECK(matches(make_txt(ver, violet_id, "VIOLET", "0100A3D008C5C000"), name, violet_id, VIOLET) == 0);
    CHECK(matches(make_txt("2", violet_id, VIOLET, "0100A3D008C5C000"), name, violet_id, VIOLET) == 0);               // another version
    CHECK(matches(make_txt(ver, violet_id, VIOLET, "0100A3D008C5C000"), "nxnative-4444444444444444", violet_id, VIOLET) == 0);   // name without the ID
}

// The slot a browsed service takes, then its resolve and its HTTP answer, as the discovery path runs them
static void check_slot(void) {
    const uint64_t shared[] = { SHARED };
    char ver[8], id[17], title[17];
    snprintf(ver, sizeof ver, "%d", DM_LAN_VERSION);
    become("2222222222222222", SCARLET, shared, 1);
    const char *name = "nxnative-1111111111111111";
    nw_txt_record_t violet = make_txt(ver, "1111111111111111", VIOLET, "0100A3D008C5C000");
    CHECK(txt_match(violet, name, id, title) == 1);
    lan_svc k = { 0 };
    svc_admit(&k, name, id, title);
    CHECK(!strcmp(k.name, name) && !strcmp(k.id, "1111111111111111") && !strcmp(k.title, VIOLET));
    CHECK(svc_txt_same(&k, violet) == 1);
    CHECK(svc_txt_same(&k, make_txt(ver, "1111111111111111", "0100000000005678", "0100A3D008C5C000")) == 0);   // another title now
    CHECK(svc_txt_same(&k, make_txt(ver, "1111111111111111", VIOLET, "0100000000001234")) == 0);   // no longer shares
    char json[256];
    snprintf(json, sizeof json, "{\"proto\":\"%s\",\"version\":%d,\"instance\":\"1111111111111111\",\"title\":\"%s\"}", DM_LAN_PROTO, DM_LAN_VERSION, VIOLET);
    CHECK(answer_ok([NSData dataWithBytes:json length:strlen(json)], &k) == 1);
    // the same title, as before
    become("3333333333333333", VIOLET, NULL, 0);
    nw_txt_record_t same = make_txt(ver, "1111111111111111", VIOLET, NULL);
    lan_svc s = { 0 };
    CHECK(txt_match(same, name, id, title) == 1);
    svc_admit(&s, name, id, title);
    CHECK(svc_txt_same(&s, same) == 1);
    CHECK(answer_ok([NSData dataWithBytes:json length:strlen(json)], &s) == 1);
}

static void check_answer(void) {
    become("2222222222222222", SCARLET, NULL, 0);
    char json[256];
    snprintf(json, sizeof json, "{\"proto\":\"%s\",\"version\":%d,\"instance\":\"1111111111111111\",\"title\":\"%s\"}", DM_LAN_PROTO, DM_LAN_VERSION, VIOLET);
    CHECK(answers(json, "1111111111111111", VIOLET) == 1);      // repeats the TXT's title, another game's
    CHECK(answers(json, "1111111111111111", SCARLET) == 0);     // a title the TXT did not name
    CHECK(answers(json, "5555555555555555", VIOLET) == 0);
    snprintf(json, sizeof json, "{\"proto\":\"%s\",\"version\":%d,\"instance\":\"1111111111111111\",\"title\":\"%s\"}", DM_LAN_PROTO, DM_LAN_VERSION, SCARLET);
    CHECK(answers(json, "1111111111111111", VIOLET) == 0);
}

int main(void) {
    @autoreleasepool {
        check_control_data();
        check_lcid_set();
        check_match();
        check_slot();
        check_answer();
    }
    printf("t_lan_discovery: %d/%d checks passed\n", g_checks - g_fails, g_checks);
    return g_fails != 0;
}
