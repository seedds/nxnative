// nn::ldn over DM_NETWORK=lan (hle_ldn.c): the wireless-off answers outside a room (ldn, nifm, settings), ldn_mitm wire codec / malformed-input bounds,
// and full loopback AP + multi-station lifecycle (Scan + ScanFilter, Connect + SyncNetwork, NodeLatestUpdate,
// SetAdvertiseData, AcceptPolicy / AcceptFilter, Reject, Disconnect, DestroyNetwork, and room peer roster).
#include "../hle_ldn.c"
#include <mach-o/getsect.h>
#include <net/if.h>

__thread _Atomic int dm_host_work;
static _Atomic int g_wait_depth;
static dm_net_mode_t g_test_mode = DM_NET_OFF;
static int g_unexpected;
static _Atomic int g_ap_signals, g_sta1_signals, g_sta2_signals;
static uint8_t g_ev_ap[0x40], g_ev_sta1[0x40], g_ev_sta2[0x40];

void dm_thread_native_wait(int entering) {
    if (entering) atomic_fetch_add(&g_wait_depth, 1);
    else atomic_fetch_sub(&g_wait_depth, 1);
}
static int g_room_gone;
dm_net_mode_t dm_net_mode(void) { return g_test_mode; }
int dm_net_room_gone(void) { return g_test_mode == DM_NET_VLAN && g_room_gone; }
int dm_net_enabled(void) { return g_test_mode != DM_NET_OFF; }
int dm_net_ipconfig(uint32_t *address, uint32_t *mask) {
    if (g_test_mode == DM_NET_OFF) { g_unexpected++; return -1; }
    if (address) *address = htonl(0xc0a8010au);
    if (mask) *mask = htonl(0xffffff00u);
    return 0;
}
unsigned dm_net_lan_peer_interface(uint32_t addr) { return (ntohl(addr) >> 24) == 127 ? 1 : 0; }
size_t dm_net_lan_peer_addresses(uint32_t *out, size_t cap) { (void)out; (void)cap; return 0; }
void dm_net_set_ldn_peers(dm_ldn_peers_fn fn) { (void)fn; }
void hle_bind_system_event(void *ev, int autoclear) { (void)ev; (void)autoclear; }
void hle_signal_system_event(void *ev) {
    if (ev == g_ev_ap) atomic_fetch_add(&g_ap_signals, 1);
    else if (ev == g_ev_sta1) atomic_fetch_add(&g_sta1_signals, 1);
    else if (ev == g_ev_sta2) atomic_fetch_add(&g_sta2_signals, 1);
}

extern const struct mach_header_64 _mh_execute_header;
static int checks, fails;
#define CHECK(c, msg) do { checks++; if (!(c)) { fails++; fprintf(stderr, "FAIL: %s\n", msg); } } while (0)

static void *hook(const char *name) {
    unsigned long bytes = 0;
    const hle_force_ent *e = (const hle_force_ent *)getsectiondata(&_mh_execute_header, "__DATA", "swforce", &bytes);
    void *fn = NULL;
    unsigned count = 0;
    for (size_t i = 0; e && i < bytes / sizeof *e; i++) {
        if (strcmp(e[i].name, name)) continue;
        count++; fn = e[i].fn;
        CHECK(e[i].why && e[i].why[0], "takeover has a reason");
    }
    CHECK(count == 1 && fn, name);
    return count == 1 ? fn : NULL;
}

static void init_loopback_ctx(ldn_ctx *ctx, uint16_t port, uint32_t ip_h) {
    memset(ctx, 0, sizeof *ctx);
    pthread_mutex_init(&ctx->mu, NULL);
    pthread_cond_init(&ctx->cond, NULL);
    ctx->ap_wake[0] = ctx->ap_wake[1] = -1;
    ctx->sta_wake[0] = ctx->sta_wake[1] = -1;
    ctx->sta_fd = -1;
    ctx->test_loopback = 1;
    ctx->test_port = port;
    ctx->test_local_ip_n = htonl(ip_h);
    ctx->test_mask_n = htonl(0xff000000u);
    ctx->test_scan_ip_n = htonl(INADDR_LOOPBACK);
    ctx->test_scan_ms = 120;
}

static void destroy_ctx(ldn_ctx *ctx) {
    ldn_fini(ctx);
    pthread_mutex_destroy(&ctx->mu);
    pthread_cond_destroy(&ctx->cond);
}

static int wait_for_nodes(ldn_ctx *ctx, uint8_t want_nodes) {
    for (int i = 0; i < 100; i++) {
        ldn_netinfo ni;
        if (ldn_get_netinfo(ctx, &ni, NULL, 0) == RES_OK && ni.ldn.node_count == want_nodes) return 1;
        usleep(10000);
    }
    return 0;
}

static int wait_for_state(ldn_ctx *ctx, int want_state) {
    for (int i = 0; i < 100; i++) {
        if (ldn_get_state(ctx) == want_state) return 1;
        usleep(10000);
    }
    return 0;
}

static int wait_for_adv(ldn_ctx *ctx, const void *want, size_t n) {
    for (int i = 0; i < 100; i++) {
        ldn_netinfo ni;
        if (ldn_get_netinfo(ctx, &ni, NULL, 0) == RES_OK && ni.ldn.adv_size == n && !memcmp(ni.ldn.adv, want, n)) return 1;
        usleep(10000);
    }
    return 0;
}

static void check_offline_hooks(void) {
    const char *names[] = {
        "_ZN2nn3ldn10InitializeEv",
        "_ZN2nn3ldn8FinalizeEv",
        "_ZN2nn3ldn8GetStateEv",
        "_ZN2nn3ldn22AttachStateChangeEventEPNS_2os15SystemEventTypeE",
        "_ZN2nn3ldn11OpenStationEv",
        "_ZN2nn3ldn12CloseStationEv",
        "_ZN2nn3ldn15OpenAccessPointEv",
        "_ZN2nn3ldn16CloseAccessPointEv",
        "_ZN2nn3ldn10DisconnectEv",
        "_ZN2nn3ldn14DestroyNetworkEv",
        "_ZN2nn3ldn4ScanEPNS0_11NetworkInfoEPiiRKNS0_10ScanFilterEi",
        "_ZN2nn3ldn11ScanPrivateEPNS0_11NetworkInfoEPiiRKNS0_10ScanFilterEi",
        "_ZN2nn3ldn13CreateNetworkERKNS0_13NetworkConfigERKNS0_14SecurityConfigERKNS0_10UserConfigE",
        "_ZN2nn3ldn20CreateNetworkPrivateERKNS0_13NetworkConfigERKNS0_14SecurityConfigERKNS0_17SecurityParameterERKNS0_10UserConfigEiPKNS0_12AddressEntryE",
        "_ZN2nn3ldn7ConnectERKNS0_11NetworkInfoERKNS0_14SecurityConfigERKNS0_10UserConfigEiNS0_13ConnectOptionE",
        "_ZN2nn3ldn14ConnectPrivateERKNS0_13NetworkConfigERKNS0_14SecurityConfigERKNS0_17SecurityParameterERKNS0_10UserConfigEiNS0_13ConnectOptionE",
        "_ZN2nn3ldn14GetNetworkInfoEPNS0_11NetworkInfoE",
        "_ZN2nn3ldn14GetNetworkInfoEPNS0_11NetworkInfoEPNS0_16NodeLatestUpdateEi",
        "_ZN2nn3ldn14GetIpv4AddressEPNS0_11Ipv4AddressEPNS0_10SubnetMaskE",
        "_ZN2nn3ldn20GetSecurityParameterEPNS0_17SecurityParameterE",
        "_ZN2nn3ldn16SetAdvertiseDataEPKvm",
        "_ZN2nn3ldn19GetDisconnectReasonEv",
        "_ZN2nn3ldn20AddAcceptFilterEntryENS0_10MacAddressE",
        "_ZN2nn3ldn17ClearAcceptFilterEv",
        "_ZN2nn3ldn22SetStationAcceptPolicyENS0_12AcceptPolicyE",
        "_ZN2nn3ldn6RejectENS0_11Ipv4AddressE",
        "_ZN2nn3ldn16GetNetworkConfigEPNS0_13NetworkConfigE",
        "_ZN2nn3ldn32SetWirelessControllerRestrictionENS0_29WirelessControllerRestrictionE",
    };
    for (size_t i = 0; i < sizeof names / sizeof *names; i++) (void)hook(names[i]);
    unsigned (*wireless_on)(void) = (unsigned (*)(void))hook("_ZN2nn4nifm30IsWirelessCommunicationEnabledEv");
    unsigned (*wlan_on)(void) = (unsigned (*)(void))hook("_ZN2nn8settings6system20IsWirelessLanEnabledEv");

    CHECK(LDN_RES_WIRELESS_OFF == 0x2ecbu, "wireless off is module 203, description 23");
    const dm_net_mode_t non_lan[] = {DM_NET_OFF, DM_NET_ONLINE};
    for (size_t i = 0; i < 2; i++) {
        g_test_mode = non_lan[i];
        int count = 7;
        uint32_t ip = 1, mask = 2;
        ldn_netinfo ni;
        ldn_netcfg cfg = {0};
        ldn_seccfg sec = {0};
        ldn_usercfg user = {0};
        ldn_secprm prm = {0};
        uint8_t adv[4] = {0};
        CHECK(h_ldn_Init() == LDN_RES_WIRELESS_OFF, "Initialize answers wireless off outside a room");
        CHECK(h_ldn_State() == 0, "GetState stays None outside a room");
        CHECK(h_ldn_OpenAp() == LDN_RES_WIRELESS_OFF && h_ldn_OpenSta() == LDN_RES_WIRELESS_OFF, "OpenAccessPoint and OpenStation answer wireless off");
        CHECK(h_ldn_CloseAp() == LDN_RES_WIRELESS_OFF && h_ldn_CloseSta() == LDN_RES_WIRELESS_OFF, "CloseAccessPoint and CloseStation answer wireless off");
        CHECK(h_ldn_Scan(&ni, &count, 1, NULL, 0) == LDN_RES_WIRELESS_OFF && count == 0, "Scan answers wireless off and finds nothing");
        count = 7;
        CHECK(h_ldn_ScanP(&ni, &count, 1, NULL, 0) == LDN_RES_WIRELESS_OFF && count == 0, "ScanPrivate answers wireless off and finds nothing");
        CHECK(h_ldn_Create(&cfg, &sec, &user) == LDN_RES_WIRELESS_OFF && h_ldn_CreateP(&cfg, &sec, &prm, &user, 0, NULL) == LDN_RES_WIRELESS_OFF,
              "CreateNetwork and CreateNetworkPrivate answer wireless off");
        CHECK(h_ldn_Connect(&ni, &sec, &user, 1, 0) == LDN_RES_WIRELESS_OFF && h_ldn_ConnectP(&cfg, &sec, &prm, &user, 1, 0) == LDN_RES_WIRELESS_OFF,
              "Connect and ConnectPrivate answer wireless off");
        CHECK(h_ldn_Disc() == LDN_RES_WIRELESS_OFF && h_ldn_Destroy() == LDN_RES_WIRELESS_OFF, "Disconnect and DestroyNetwork answer wireless off");
        CHECK(h_ldn_Ip(&ip, &mask) == LDN_RES_WIRELESS_OFF && ip == 0 && mask == 0, "GetIpv4Address answers wireless off and zeros outputs");
        CHECK(h_ldn_NetInfo(&ni) == LDN_RES_WIRELESS_OFF && h_ldn_NetInfoUpd(&ni, NULL, 0) == LDN_RES_WIRELESS_OFF, "GetNetworkInfo answers wireless off");
        CHECK(h_ldn_SecPrm(&prm) == LDN_RES_WIRELESS_OFF && h_ldn_NetCfg(&cfg) == LDN_RES_WIRELESS_OFF, "GetSecurityParameter and GetNetworkConfig answer wireless off");
        CHECK(h_ldn_Adv(adv, sizeof adv) == LDN_RES_WIRELESS_OFF && h_ldn_Policy(0) == LDN_RES_WIRELESS_OFF, "SetAdvertiseData and SetStationAcceptPolicy answer wireless off");
        CHECK(h_ldn_Filter(0) == LDN_RES_WIRELESS_OFF && h_ldn_ClearFilter() == LDN_RES_WIRELESS_OFF && h_ldn_Reject(0) == LDN_RES_WIRELESS_OFF,
              "accept filter calls and Reject answer wireless off");
        CHECK(h_ldn_DiscReason() == 0, "GetDisconnectReason is 0 outside a room");
        CHECK(h_ldn_WirelessControllerRestriction(0) == LDN_RES_WIRELESS_OFF, "SetWirelessControllerRestriction answers wireless off");
        CHECK(wireless_on && wireless_on() == 0 && wlan_on && wlan_on() == 0, "nifm and settings report wireless off outside a room");
        h_ldn_Fini();
        CHECK(h_ldn_State() == 0, "GetState stays None after Finalize");
    }
    CHECK(g_unexpected == 0, "offline LDN checks never touch ipconfig");
    const dm_net_mode_t rooms[] = {DM_NET_LAN, DM_NET_VLAN};
    for (size_t i = 0; i < 2; i++) {
        g_test_mode = rooms[i];
        CHECK(wireless_on && wireless_on() == 1 && wlan_on && wlan_on() == 1, "nifm and settings report wireless on in a room");
        CHECK(h_ldn_ConnectP(NULL, NULL, NULL, NULL, 1, 0) == LDN_RES_INVALID_ARG, "ConnectPrivate runs in a room (it checks its arguments)");
    }
    g_test_mode = DM_NET_VLAN;
    g_room_gone = 1;
    CHECK(h_ldn_Init() == LDN_RES_WIRELESS_OFF && h_ldn_State() == 0, "after the room is left while the game runs, Initialize answers wireless off");
    CHECK(wireless_on && wireless_on() == 0 && wlan_on && wlan_on() == 0, "and nifm and settings report wireless off");
    g_room_gone = 0;
    CHECK(wireless_on && wireless_on() == 1, "a room again turns wireless on");
    g_test_mode = DM_NET_LAN;
}

static void check_wire_codec(void) {
    // Round-trip a sparse 0x480 NetworkInfo (compresses heavily with zero-runs > 255)
    ldn_netinfo src;
    memset(&src, 0, sizeof src);
    src.id.intent.lcid = 0x01006f8002326000ull;
    src.id.intent.scene_id = 3;
    src.ldn.node_count_max = 8;
    src.ldn.node_count = 1;
    memcpy(src.ldn.nodes[0].user_name, "Orville", 8);
    src.ldn.adv_size = 4;
    memcpy(src.ldn.adv, "ACNH", 4);

    uint8_t pkt[LDN_BUF], out[LDN_BUF];
    size_t plen = 0, olen = 0;
    int type = -1;
    CHECK(ldn_encode(LDN_PKT_SCANRESP, &src, sizeof src, pkt, sizeof pkt, &plen) == 0 && plen < sizeof src, "sparse NetworkInfo compresses");
    CHECK(pkt[5] == 1, "compressed flag set");
    CHECK(ldn_parse(pkt, plen - 1, &type, out, sizeof out, &olen) == 0, "truncated body asks for more bytes");
    CHECK(ldn_parse(pkt, LDN_HDR - 1, &type, out, sizeof out, &olen) == 0, "truncated header asks for more bytes");
    CHECK(ldn_parse(pkt, plen, &type, out, sizeof out, &olen) == (int)plen && type == LDN_PKT_SCANRESP &&
          olen == sizeof src && !memcmp(out, &src, sizeof src), "compressed NetworkInfo round-trips");

    // Incompressible payload stays uncompressed
    uint8_t dense[128];
    for (size_t i = 0; i < sizeof dense; i++) dense[i] = (uint8_t)((i % 255) + 1);
    CHECK(ldn_encode(LDN_PKT_CONNECT, dense, sizeof dense, pkt, sizeof pkt, &plen) == 0 && pkt[5] == 0, "incompressible data sent raw");
    CHECK(ldn_parse(pkt, plen, &type, out, sizeof out, &olen) == (int)plen && olen == sizeof dense && !memcmp(out, dense, sizeof dense), "raw payload round-trips");

    // Malformed packets rejected
    pkt[0] ^= 0xff;
    CHECK(ldn_parse(pkt, plen, &type, out, sizeof out, &olen) == -1, "bad magic rejected");
    pkt[0] ^= 0xff;
    pkt[5] = 2;
    CHECK(ldn_parse(pkt, plen, &type, out, sizeof out, &olen) == -1, "invalid compressed flag rejected");
    // Corrupt zero-run: trailing 0 without count byte
    uint8_t bad_z[LDN_HDR + 1] = {0};
    uint32_t magic = LDN_MAGIC; uint16_t len = 1, dlen = 1;
    memcpy(bad_z, &magic, 4); bad_z[4] = LDN_PKT_SYNC; bad_z[5] = 1; memcpy(bad_z + 6, &len, 2); memcpy(bad_z + 8, &dlen, 2);
    CHECK(ldn_parse(bad_z, sizeof bad_z, &type, out, sizeof out, &olen) == -1, "truncated zero-run rejected");
    // Oversized length field
    uint16_t huge = LDN_BUF;
    memcpy(bad_z + 6, &huge, 2);
    CHECK(ldn_parse(bad_z, sizeof bad_z, &type, out, sizeof out, &olen) == -1, "oversized packet length rejected");
    // Decompressed length mismatch
    uint8_t bad_dlen[LDN_HDR + 2] = {0};
    len = 2; dlen = 10;
    memcpy(bad_dlen, &magic, 4); bad_dlen[4] = LDN_PKT_SYNC; bad_dlen[5] = 1; memcpy(bad_dlen + 6, &len, 2); memcpy(bad_dlen + 8, &dlen, 2);
    bad_dlen[LDN_HDR] = 0; bad_dlen[LDN_HDR + 1] = 2;   // decompresses to 3 zeros, not 10
    CHECK(ldn_parse(bad_dlen, sizeof bad_dlen, &type, out, sizeof out, &olen) == -1, "decompressed length mismatch rejected");
}

static void check_loopback_room(void) {
    ldn_ctx ap, sta1, sta2;
    init_loopback_ctx(&ap, 0, 0x7f000001u);
    ap.state_ev = g_ev_ap;

    CHECK(ldn_set_wireless_controller_restriction(&ap, 0) == LDN_RES_INVALID_STATE, "SetWirelessControllerRestriction rejected in LDN_NONE");
    CHECK(ldn_init(&ap) == RES_OK && ldn_get_state(&ap) == LDN_INIT, "AP Initialize enters LDN_INIT");
    CHECK(ldn_init(&ap) == LDN_RES_INVALID_STATE, "duplicate Initialize rejected");
    CHECK(ldn_set_wireless_controller_restriction(&ap, 1) == RES_OK && ap.controller_restriction == 1,
          "SetWirelessControllerRestriction accepts 1 in LDN_INIT");
    CHECK(ldn_set_wireless_controller_restriction(&ap, 0) == RES_OK && ap.controller_restriction == 0,
          "SetWirelessControllerRestriction accepts 0 in LDN_INIT");
    CHECK(ldn_set_wireless_controller_restriction(&ap, -1) == LDN_RES_INVALID_ARG &&
          ldn_set_wireless_controller_restriction(&ap, 2) == LDN_RES_INVALID_ARG,
          "SetWirelessControllerRestriction rejects invalid restriction values");
    CHECK(ldn_set_adv(&ap, "bad", 3) == LDN_RES_INVALID_STATE, "SetAdvertiseData rejected in LDN_INIT");
    int ap_sig_before = atomic_load(&g_ap_signals);
    CHECK(ldn_open_ap(&ap) == RES_OK && ldn_get_state(&ap) == LDN_AP && atomic_load(&g_ap_signals) > ap_sig_before,
          "OpenAccessPoint enters LDN_AP and signals state event");
    CHECK(ldn_set_wireless_controller_restriction(&ap, 1) == LDN_RES_INVALID_STATE,
          "SetWirelessControllerRestriction rejected in LDN_AP");

    // Horizon allows SetAdvertiseData and SetStationAcceptPolicy in LDN_AP and preserves them across CreateNetwork.
    const uint8_t adv1[] = {0xde, 0xad, 0xbe, 0xef, 0x42};
    CHECK(ldn_set_adv(&ap, adv1, sizeof adv1) == RES_OK, "SetAdvertiseData succeeds in LDN_AP before CreateNetwork");
    CHECK(ldn_set_policy(&ap, LDN_POLICY_DENY) == RES_OK, "SetStationAcceptPolicy succeeds in LDN_AP before CreateNetwork");

    ap.test_default_lcid = 0x01006f8002326000ull;
    ldn_netcfg cfg = {0};
    cfg.intent.lcid = UINT64_MAX;   // AutoLocalCommunicationId (-1) -> resolved to app's LocalCommunicationId
    cfg.intent.scene_id = 7;
    cfg.channel = 11;
    cfg.node_count_max = 4;
    cfg.lc_version = 3;
    ldn_seccfg sec = {.security_mode = 0, .passphrase_size = 4, .passphrase = "1234"};   // Any (0) -> normalized to Product (1)
    ldn_usercfg host_user = {.user_name = "HostIsland"};

    CHECK(ldn_create_network(&ap, &cfg, &sec, NULL, &host_user) == RES_OK && ldn_get_state(&ap) == LDN_AP_CREATED && ap.bound_port != 0,
          "CreateNetwork binds ephemeral loopback port and enters LDN_AP_CREATED");

    uint32_t ip = 0, mask = 0;
    CHECK(ldn_get_ipv4(&ap, &ip, &mask) == RES_OK && ip == 0x7f000001u && mask == 0xff000000u, "GetIpv4Address returns host byte order");
    ldn_secprm sp = {0};
    ldn_netcfg got_cfg = {0};
    ldn_netinfo ap_ni = {0};
    ldn_node_update ap_upd[8] = {0};
    CHECK(ldn_get_secprm(&ap, &sp) == RES_OK && ldn_get_netcfg(&ap, &got_cfg) == RES_OK &&
          got_cfg.intent.lcid == ap.test_default_lcid && got_cfg.channel == 11 && got_cfg.node_count_max == 4 && got_cfg.lc_version == 3,
          "GetSecurityParameter and GetNetworkConfig match created room with resolved AutoLocalCommunicationId");
    CHECK(ldn_get_netinfo(&ap, &ap_ni, ap_upd, 8) == RES_OK && ap_ni.ldn.node_count == 1 && ap_upd[0].state_change == LDN_CHANGE_CONNECT &&
          ap_ni.ldn.security_mode == 1 && ap_ni.ldn.accept_policy == LDN_POLICY_DENY &&
          ap_ni.ldn.adv_size == sizeof adv1 && !memcmp(ap_ni.ldn.adv, adv1, sizeof adv1),
          "CreateNetwork normalizes SecurityMode and preserves pre-set advertise data and accept policy");
    CHECK(ldn_get_netinfo(&ap, &ap_ni, ap_upd, 8) == RES_OK && ap_upd[0].state_change == LDN_CHANGE_NONE,
          "second GetNetworkInfo clears NodeLatestUpdate");

    // Station 1 scans with matching & non-matching ScanFilter (including AutoLocalCommunicationId, BSSID, and no-broadcast fallback)
    init_loopback_ctx(&sta1, ap.bound_port, 0x7f000002u);
    sta1.state_ev = g_ev_sta1;
    sta1.test_default_lcid = ap.test_default_lcid;
    sta1.test_no_broadcast = 1;
    int sta1_sig_before = atomic_load(&g_sta1_signals);
    ldn_usercfg u1 = {.user_name = "Visitor1"};
    CHECK(ldn_init(&sta1) == RES_OK, "Station 1 enters LDN_INIT");
    CHECK(ldn_connect_private(&sta1, NULL, &sec, &sp, &u1, 3) == LDN_RES_INVALID_ARG &&
          ldn_connect_private(&sta1, &cfg, NULL, &sp, &u1, 3) == LDN_RES_INVALID_ARG &&
          ldn_connect_private(&sta1, &cfg, &sec, NULL, &u1, 3) == LDN_RES_INVALID_ARG &&
          ldn_connect_private(&sta1, &cfg, &sec, &sp, NULL, 3) == LDN_RES_INVALID_ARG,
          "ConnectPrivate rejects null arguments");
    CHECK(ldn_connect_private(&sta1, &cfg, &sec, &sp, &u1, 3) == LDN_RES_INVALID_STATE,
          "ConnectPrivate rejected before OpenStation");
    CHECK(ldn_open_sta(&sta1) == RES_OK && atomic_load(&g_sta1_signals) > sta1_sig_before,
          "Station 1 enters LDN_STA and signals state event");
    CHECK(ldn_set_wireless_controller_restriction(&sta1, 1) == LDN_RES_INVALID_STATE,
          "SetWirelessControllerRestriction rejected in LDN_STA");

    ldn_filter miss = {0};
    miss.id.intent.lcid = 0xdeadbeefull;
    miss.flag = LDN_FILTER_LCID;
    ldn_netinfo scanned[4];
    int nscan = -1;
    CHECK(ldn_scan(&sta1, scanned, &nscan, 4, &miss, 0) == RES_OK && nscan == 0, "ScanFilter excludes non-matching lcid");

    // Public Scan ignores BSSID flag, while ScanPrivate enforces it; AutoLocalCommunicationId (-1) matches resolved AP lcid.
    ldn_filter match = {0};
    match.id.intent.lcid = UINT64_MAX;
    match.id.intent.scene_id = 7;
    match.network_type = 3;   // NetworkType_All bitmask includes NetworkType_Ldn (2)
    match.bssid.raw[0] = 0xfe;
    match.ssid = ap_ni.common.ssid;
    match.flag = LDN_FILTER_LCID | LDN_FILTER_SCENE | LDN_FILTER_NETTYPE | LDN_FILTER_BSSID | LDN_FILTER_SSID;
    CHECK(ldn_scan(&sta1, scanned, &nscan, 4, &match, 1) == RES_OK && nscan == 0, "ScanPrivate enforces BSSID filter");
    int found_ap = ldn_scan(&sta1, scanned, &nscan, 4, &match, 0) == RES_OK && nscan == 1;
    CHECK(found_ap, "Public Scan ignores BSSID flag, resolves AutoLocalCommunicationId, and succeeds without SO_BROADCAST");
    if (!found_ap) goto cleanup_sta1;
    CHECK(scanned[0].id.intent.lcid == ap.test_default_lcid &&
          scanned[0].ldn.adv_size == sizeof adv1 && !memcmp(scanned[0].ldn.adv, adv1, sizeof adv1),
          "Scan returns resolved lcid and pre-create advertise data");
    match.bssid = ap_ni.common.bssid;
    CHECK(ldn_scan(&sta1, scanned, &nscan, 4, &match, 1) == RES_OK && nscan == 1, "ScanPrivate matches AP BSSID");

    // Pre-create Deny policy blocks Station 1 until AP opens acceptance.
    CHECK(ldn_connect(&sta1, &scanned[0], &u1, 3) == LDN_RES_CONNECT_FAILED && ldn_get_state(&sta1) == LDN_STA,
          "pre-create Deny policy rejects Station 1");
    CHECK(ldn_set_policy(&ap, LDN_POLICY_ACCEPT) == RES_OK, "AP switches policy to Accept");
    ldn_secprm wrong_sp = sp;
    wrong_sp.session.low ^= 1ull;
    CHECK(ldn_connect_private(&sta1, &cfg, &sec, &wrong_sp, &u1, 3) == LDN_RES_CONNECT_FAILED &&
          ldn_get_state(&sta1) == LDN_STA,
          "ConnectPrivate rejects mismatched SessionId even when one room matches lcid/scene");
    CHECK(ldn_connect_private(&sta1, &cfg, &sec, &sp, &u1, 3) == RES_OK && ldn_get_state(&sta1) == LDN_STA_CONNECTED,
          "Station 1 connects via ConnectPrivate (AutoLocalCommunicationId + SessionId) and receives SyncNetwork");
    CHECK(ldn_connect_private(&sta1, &cfg, &sec, &sp, &u1, 3) == LDN_RES_INVALID_STATE,
          "ConnectPrivate rejected while already connected");
    CHECK(wait_for_nodes(&ap, 2), "AP sees 2 connected nodes after Station 1 joins");

    ldn_node_update sta1_upd[8] = {0};
    ldn_netinfo sta1_ni = {0};
    CHECK(ldn_get_netinfo(&sta1, &sta1_ni, sta1_upd, 8) == RES_OK && sta1_ni.ldn.node_count == 2 &&
          sta1_ni.ldn.nodes[1].ipv4 == 0x7f000002u && !strcmp(sta1_ni.ldn.nodes[1].user_name, "Visitor1") &&
          sta1_upd[0].state_change == LDN_CHANGE_CONNECT && sta1_upd[1].state_change == LDN_CHANGE_CONNECT,
          "Station 1 SyncNetwork carries both nodes and initial Connect updates");

    // AcceptPolicy checks before Station 2 joins
    init_loopback_ctx(&sta2, ap.bound_port, 0x7f000003u);
    sta2.state_ev = g_ev_sta2;
    CHECK(ldn_init(&sta2) == RES_OK && ldn_open_sta(&sta2) == RES_OK, "Station 2 enters LDN_STA");
    ldn_usercfg u2 = {.user_name = "Visitor2"};

    CHECK(ldn_set_policy(&ap, LDN_POLICY_DENY) == RES_OK, "AP sets Deny policy");
    CHECK(ldn_connect(&sta2, &scanned[0], &u2, 3) == LDN_RES_CONNECT_FAILED && ldn_get_state(&sta2) == LDN_STA,
          "Deny policy rejects Station 2 cleanly");

    ldn_mac mac2;
    ldn_make_mac(0x7f000003u, &mac2);
    uint64_t mac2_raw = 0;
    for (int i = 0; i < 6; i++) mac2_raw |= (uint64_t)mac2.raw[i] << (8 * i);
    CHECK(ldn_set_policy(&ap, LDN_POLICY_WHITELIST) == RES_OK && ldn_clear_filter(&ap) == RES_OK &&
          ldn_add_filter(&ap, mac2_raw) == RES_OK, "AP whitelists Station 2 MAC");
    CHECK(ldn_connect(&sta2, &scanned[0], &u2, 3) == RES_OK && ldn_get_state(&sta2) == LDN_STA_CONNECTED,
          "whitelisted Station 2 connects");
    CHECK(wait_for_nodes(&ap, 3) && wait_for_nodes(&sta1, 3) && wait_for_nodes(&sta2, 3),
          "all 3 participants sync to node_count == 3");

    // Room peer roster excludes self and lists the other two nodes
    uint32_t room_peers[8] = {0};
    size_t np = ldn_ctx_room_peers(&sta1, room_peers, 8);
    CHECK(np == 2 &&
          ((room_peers[0] == htonl(0x7f000001u) && room_peers[1] == htonl(0x7f000003u)) ||
           (room_peers[0] == htonl(0x7f000003u) && room_peers[1] == htonl(0x7f000001u))),
          "ldn_ctx_room_peers lists AP and Station 2 for Station 1");

    // Advertise update propagates to all stations
    const uint8_t adv2[] = "DODO-OPEN";
    CHECK(ldn_set_adv(&ap, adv2, sizeof adv2) == RES_OK, "AP updates advertise data");
    CHECK(wait_for_adv(&sta1, adv2, sizeof adv2) && wait_for_adv(&sta2, adv2, sizeof adv2),
          "advertise data update syncs to both stations");

    // AP rejects Station 2 -> Station 2 drops to LDN_STA, AP and Station 1 see node_count == 2 and Disconnect update
    CHECK(ldn_get_netinfo(&ap, &ap_ni, ap_upd, 8) == RES_OK, "consume AP pending updates before Reject");
    CHECK(ldn_reject(&ap, 0x7f000003u) == RES_OK, "AP rejects Station 2");
    CHECK(wait_for_state(&sta2, LDN_STA) && sta2.disconnect_reason == 4, "rejected Station 2 transitions to LDN_STA");
    CHECK(wait_for_nodes(&ap, 2) && wait_for_nodes(&sta1, 2), "AP and Station 1 drop to 2 nodes after Reject");
    CHECK(ldn_get_netinfo(&ap, &ap_ni, ap_upd, 8) == RES_OK && ap_upd[2].state_change == LDN_CHANGE_DISCONNECT,
          "AP NodeLatestUpdate marks node 2 disconnected");

    // Station 1 disconnects -> AP drops to 1 node
    CHECK(ldn_disconnect(&sta1) == RES_OK && ldn_get_state(&sta1) == LDN_STA, "Station 1 disconnects cleanly");
    CHECK(wait_for_nodes(&ap, 1), "AP drops to 1 node after Station 1 disconnects");
    CHECK(ldn_get_netinfo(&ap, &ap_ni, ap_upd, 8) == RES_OK && ap_upd[1].state_change == LDN_CHANGE_DISCONNECT,
          "AP NodeLatestUpdate marks node 1 disconnected");

    // Station 1 leaves on its own before its process ends (dm_ldn_leave, after the GPU was lost) -> the AP sees it go as for Disconnect
    CHECK(ldn_set_policy(&ap, LDN_POLICY_ACCEPT) == RES_OK && ldn_connect(&sta1, &scanned[0], &u1, 3) == RES_OK && wait_for_nodes(&ap, 2),
          "Station 1 joins again");
    int signals = atomic_load(&g_sta1_signals);
    ldn_leave(&sta1, "test");
    CHECK(ldn_get_state(&sta1) == LDN_NONE && wait_for_nodes(&ap, 1), "a station that leaves on its own drops the AP to 1 node");
    CHECK(atomic_load(&g_sta1_signals) > signals, "and its game hears the state change");
    CHECK(ldn_init(&sta1) == RES_OK && ldn_open_sta(&sta1) == RES_OK, "Station 1 opens its station again after leaving");

    CHECK(atomic_load(&g_ap_signals) > 0 && atomic_load(&g_sta1_signals) > 0 && atomic_load(&g_sta2_signals) > 0,
          "state change events fired for AP and both stations");

    CHECK(ldn_destroy_network(&ap) == RES_OK && ldn_get_state(&ap) == LDN_AP, "DestroyNetwork returns AP to LDN_AP");

    // CreateNetworkPrivate with an explicit SecurityParameter joined via ConnectPrivate
    ldn_secprm explicit_sp = {
        .data = {1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16},
        .session = {0x1122334455667788ull, 0x99aabbccddeeff00ull},
    };
    CHECK(ldn_create_network(&ap, &cfg, &sec, &explicit_sp, &host_user) == RES_OK && ldn_get_state(&ap) == LDN_AP_CREATED &&
          ap.bound_port != 0, "CreateNetworkPrivate binds loopback port with explicit SecurityParameter");
    sta1.test_port = ap.bound_port;
    CHECK(ldn_connect_private(&sta1, &cfg, &sec, &explicit_sp, &u1, 3) == RES_OK && ldn_get_state(&sta1) == LDN_STA_CONNECTED,
          "Station 1 joins CreateNetworkPrivate room with matching explicit SecurityParameter");
    ldn_secprm joined_sp = {0};
    CHECK(ldn_get_secprm(&sta1, &joined_sp) == RES_OK &&
          joined_sp.session.high == explicit_sp.session.high && joined_sp.session.low == explicit_sp.session.low &&
          !memcmp(joined_sp.data, explicit_sp.data, sizeof explicit_sp.data),
          "Station 1 receives explicit SecurityParameter from CreateNetworkPrivate room");
    CHECK(ldn_disconnect(&sta1) == RES_OK && ldn_destroy_network(&ap) == RES_OK,
          "teardown CreateNetworkPrivate room");

    CHECK(ldn_close_ap(&ap) == RES_OK && ldn_get_state(&ap) == LDN_INIT, "CloseAccessPoint returns AP to LDN_INIT");
    CHECK(ldn_close_sta(&sta1) == RES_OK && ldn_close_sta(&sta2) == RES_OK, "CloseStation returns stations to LDN_INIT");
    destroy_ctx(&sta2);
cleanup_sta1:
    destroy_ctx(&sta1);
    destroy_ctx(&ap);
    CHECK(atomic_load(&g_wait_depth) == 0, "no native wait left guest core released");
}

static void check_pktinfo_send(void) {
    unsigned lo0 = if_nametoindex("lo0");
    CHECK(lo0 != 0, "lo0 interface exists for IP_PKTINFO send check");
    if (!lo0) return;

    int rx = socket(AF_INET, SOCK_DGRAM, 0);
    int tx = socket(AF_INET, SOCK_DGRAM, 0);
    CHECK(rx >= 0 && tx >= 0, "open UDP sockets for IP_PKTINFO send check");
    if (rx < 0 || tx < 0) { if (rx >= 0) close(rx); if (tx >= 0) close(tx); return; }

    struct sockaddr_in bound = {.sin_len = sizeof bound, .sin_family = AF_INET, .sin_addr.s_addr = htonl(INADDR_LOOPBACK)};
    socklen_t blen = sizeof bound;
    CHECK(ldn_set_sock_defaults(rx, 0) == 0 && ldn_set_sock_defaults(tx, 0) == 0 &&
          bind(rx, (const struct sockaddr *)&bound, sizeof bound) == 0 &&
          getsockname(rx, (struct sockaddr *)&bound, &blen) == 0,
          "bind loopback UDP receiver for IP_PKTINFO check");

    // Non-loopback ctx triggers the real Darwin sendmsg + IP_PKTINFO path.
    ldn_ctx real_ctx = {0};
    int sent_ok = ldn_send_udp(&real_ctx, tx, LDN_PKT_SCAN, NULL, 0, &bound, lo0, 0) == 0;
    struct pollfd p = {.fd = rx, .events = POLLIN};
    uint8_t dgram[LDN_BUF], body[LDN_BUF];
    int ptype = -1;
    size_t blen_out = 0;
    ssize_t got = (sent_ok && poll(&p, 1, 200) > 0) ? recv(rx, dgram, sizeof dgram, MSG_DONTWAIT) : -1;
    CHECK(sent_ok && got > 0 && ldn_parse(dgram, (size_t)got, &ptype, body, sizeof body, &blen_out) > 0 && ptype == LDN_PKT_SCAN,
          "ldn_send_udp delivers packet via Darwin IP_PKTINFO sendmsg");
    close(rx);
    close(tx);
}

static void check_nacp_lcid(void) {
    char nacp_path[128];
    snprintf(nacp_path, sizeof nacp_path, "/tmp/t_ldn_nacp_%d.nacp", (int)getpid());
    const uint64_t shared_lcid = (DM_GAME_PROGRAM_ID ^ 0x0000123400002000ull) | 0x0100000000000000ull;

    // 1. Valid control.nacp with non-zero LocalCommunicationId[0] at +0x30B0 overrides DM_GAME_PROGRAM_ID
    uint8_t nacp[0x4000];
    memset(nacp, 0, sizeof nacp);
    memcpy(nacp + NACP_LOCAL_COMM_ID, &shared_lcid, sizeof shared_lcid);
    FILE *f = fopen(nacp_path, "wb");
    CHECK(f != NULL && fwrite(nacp, 1, sizeof nacp, f) == sizeof nacp, "write synthetic control.nacp");
    if (f) fclose(f);
    setenv("DM_CONTROL_NACP", nacp_path, 1);

    ldn_ctx ctx = {0};
    CHECK(ldn_resolve_lcid(&ctx, UINT64_MAX) == shared_lcid, "AutoLocalCommunicationId resolves to control.nacp LocalCommunicationId[0]");
    CHECK(ldn_resolve_lcid(&ctx, 0x0100deadbeef0000ull) == 0x0100deadbeef0000ull, "explicit LocalCommunicationId passes through unchanged");

    // Loopback AP + Station both using AutoLocalCommunicationId resolve through control.nacp (shared cross-version ID)
    ldn_ctx ap, sta;
    init_loopback_ctx(&ap, 0, 0x7f000001u);
    CHECK(ldn_init(&ap) == RES_OK && ldn_open_ap(&ap) == RES_OK, "NACP AP init");
    ldn_netcfg cfg = {0};
    cfg.intent.lcid = UINT64_MAX;
    cfg.intent.scene_id = 4;
    cfg.node_count_max = 2;
    ldn_seccfg sec = {.security_mode = 1};
    ldn_usercfg u = {.user_name = "Scarlet"};
    CHECK(ldn_create_network(&ap, &cfg, &sec, NULL, &u) == RES_OK && ap.bound_port != 0, "NACP AP CreateNetwork succeeds");
    ldn_netcfg got_cfg = {0};
    CHECK(ldn_get_netcfg(&ap, &got_cfg) == RES_OK && got_cfg.intent.lcid == shared_lcid,
          "NACP AP advertises control.nacp LocalCommunicationId[0]");

    init_loopback_ctx(&sta, ap.bound_port, 0x7f000002u);
    CHECK(ldn_init(&sta) == RES_OK && ldn_open_sta(&sta) == RES_OK, "NACP Station init");
    ldn_filter flt = {0};
    flt.id.intent.lcid = UINT64_MAX;
    flt.id.intent.scene_id = 4;
    flt.network_type = 2;
    flt.flag = LDN_FILTER_LCID | LDN_FILTER_NETTYPE | LDN_FILTER_SCENE;
    ldn_netinfo scanned[4];
    int nscan = -1;
    CHECK(ldn_scan(&sta, scanned, &nscan, 4, &flt, 0) == RES_OK && nscan == 1 && scanned[0].id.intent.lcid == shared_lcid,
          "NACP Station Scan with AutoLocalCommunicationId matches shared LocalCommunicationId[0]");
    destroy_ctx(&sta);
    destroy_ctx(&ap);

    // 2. Zero LocalCommunicationId[0] (even with non-zero [1]) falls back to DM_GAME_PROGRAM_ID
    memset(nacp, 0, sizeof nacp);
    memcpy(nacp + NACP_LOCAL_COMM_ID + 8, &shared_lcid, sizeof shared_lcid);
    f = fopen(nacp_path, "wb");
    if (f) { fwrite(nacp, 1, sizeof nacp, f); fclose(f); }
    CHECK(ldn_resolve_lcid(&ctx, UINT64_MAX) == DM_GAME_PROGRAM_ID, "zero LocalCommunicationId[0] falls back to DM_GAME_PROGRAM_ID");

    // 3. Truncated control.nacp falls back to DM_GAME_PROGRAM_ID
    f = fopen(nacp_path, "wb");
    if (f) { fwrite(nacp, 1, NACP_LOCAL_COMM_ID + 4, f); fclose(f); }
    CHECK(ldn_resolve_lcid(&ctx, UINT64_MAX) == DM_GAME_PROGRAM_ID, "short control.nacp falls back to DM_GAME_PROGRAM_ID");

    // 4. Missing control.nacp falls back to DM_GAME_PROGRAM_ID
    unlink(nacp_path);
    setenv("DM_CONTROL_NACP", "/nonexistent/t_ldn/control.nacp", 1);
    CHECK(ldn_resolve_lcid(&ctx, UINT64_MAX) == DM_GAME_PROGRAM_ID, "missing control.nacp falls back to DM_GAME_PROGRAM_ID");
    unsetenv("DM_CONTROL_NACP");
}

int main(void) {
    check_offline_hooks();
    check_wire_codec();
    check_pktinfo_send();
    check_nacp_lcid();
    check_loopback_room();
    printf("t_ldn: %d checks, %d failed\n", checks, fails);
    return fails != 0;
}
