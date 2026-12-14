// Public NFC hooks must stop an older SDK from opening nfc:user, while preserving
// the existing NFP no-tag path. Exercise the real forced registrations, no guest SDK.
#include "../hle_sdk16.c"
#include <ftw.h>

static int checks, fails, lookups;
#define CHECK(c, msg) do { checks++; if (!(c)) { fails++; fprintf(stderr, "FAIL: %s\n", msg); } } while (0)
void *guest_sym(const char *name) { (void)name; lookups++; return NULL; }
module_t *g_mod;
int g_nmod;
uint64_t g_t0_ns;
static _Atomic uint64_t test_now = 1000000000ull;
static _Atomic int test_real_clock;
uint64_t now_ns(void) {
    if (atomic_load(&test_real_clock)) return clock_gettime_nsec_np(CLOCK_UPTIME_RAW);
    return atomic_load(&test_now);
}
int dm_sdk_major(void) { return 3; }
int dm_game_imports(const char *prefix) { (void)prefix; return 0; }
module_t *module_of(const void *p) { (void)p; return NULL; }
void dm_backtrace(uint64_t fp) { (void)fp; }
void hle_bind_system_event(void *ev, int autoclear) { (void)ev; (void)autoclear; }
void hle_signal_system_event(void *ev) { (void)ev; }
// The included SDK source also registers vsync hooks; NFC must never enter them.
static uint64_t next_binding = 100;
static _Atomic uint64_t last_signalled;
static _Atomic int signal_count, signal_held_lock;
uint64_t hle_system_event_binding(void *ev) { (void)ev; return ++next_binding; }
int hle_signal_system_event_binding(uint64_t binding) {
    if (pthread_mutex_trylock(&g_nfp_mu) == 0) pthread_mutex_unlock(&g_nfp_mu); else atomic_fetch_add(&signal_held_lock, 1);
    atomic_store(&last_signalled, binding); atomic_fetch_add(&signal_count, 1); return 1;
}
uint32_t hle_hid_connected_npad(void) { return 0; }
void dm_host_helper_qos(qos_class_t q) { (void)q; }

typedef struct { const char *path; NfpDeviceHandle h; _Atomic int stop; } nfc_race_ctx;
static void *nfc_race_worker(void *arg) {
    nfc_race_ctx *c = arg; char name[128];
    while (!atomic_load(&c->stop)) {
        dm_amiibo_name(name, sizeof name);
        (void)h_nfp_State(&c->h);
    }
    return NULL;
}
static void *forced(const hle_force_ent *e, const char *name) {
    // ASan places redzones between section globals; inspect the emitted registration
    // objects individually instead of treating the Mach-O section as a packed array.
    CHECK(!strcmp(e->name, name) && e->fn, "forced registration has the exact public symbol and a function");
    CHECK(e->why && e->why[0], "forced hook has a reason");
    return e->fn;
}

static int rm_entry(const char *p, const struct stat *sb, int type, struct FTW *ftw) {
    (void)sb; (void)type; (void)ftw;
    return remove(p);
}

int main(void) {
    void (*init)(void) = forced(&hle_force_h_nfc_Init, "_ZN2nn3nfc10InitializeEv");
    void (*fini)(void) = forced(&hle_force_h_nfc_Fini, "_ZN2nn3nfc8FinalizeEv");
    int (*state)(void) = forced(&hle_force_h_nfc_State, "_ZN2nn3nfc8GetStateEv");
    unsigned (*enabled)(void) = forced(&hle_force_h_nfc_Enabled, "_ZN2nn3nfc12IsNfcEnabledEv");
    void (*nfp_init)(void) = forced(&hle_force_h_nfp_Init, "_ZN2nn3nfp10InitializeEv");
    void (*nfp_fini)(void) = forced(&hle_force_h_nfp_Fini, "_ZN2nn3nfp8FinalizeEv");
    Result (*list)(NfpDeviceHandle *, int *, int) = forced(&hle_force_h_nfp_List, "_ZN2nn3nfp11ListDevicesEPNS0_12DeviceHandleEPii");
    Result (*start)(const NfpDeviceHandle *) = forced(&hle_force_h_nfp_Start, "_ZN2nn3nfp14StartDetectionERKNS0_12DeviceHandleE");
    Result (*stop)(const NfpDeviceHandle *) = forced(&hle_force_h_nfp_Stop, "_ZN2nn3nfp13StopDetectionERKNS0_12DeviceHandleE");
    int (*device_state)(const NfpDeviceHandle *) = forced(&hle_force_h_nfp_State, "_ZN2nn3nfp14GetDeviceStateERKNS0_12DeviceHandleE");
    Result (*tag_info)(void *, const NfpDeviceHandle *) = forced(&hle_force_h_nfp_TagInfo, "_ZN2nn3nfp10GetTagInfoEPNS0_7TagInfoERKNS0_12DeviceHandleE");
    int (*nfp_lib)(void) = forced(&hle_force_h_nfp_LibState, "_ZN2nn3nfp8GetStateEv");
    void (*nfp_init_ext)(void) = forced(&hle_force_h_nfp_InitExt, "_ZN2nn3nfp37InitializeWithExtendedApplicationAreaEv");
    if (fails) return 1;
    // The amiibo library's own state: Breath of the Wild and Tears of the Kingdom initialize it and attach their availability event only when it is not 1 (#613).
    CHECK(nfp_lib() == 0, "NFP begins uninitialized");
    nfp_init_ext();
    CHECK(nfp_lib() == 1, "NFP initialization with the extended application area is observable");
    nfp_fini();
    CHECK(nfp_lib() == 0, "NFP finalization ends it");
    CHECK(state() == 0, "NFC begins uninitialized");
    CHECK(enabled() == 0, "NFC has no physical reader before initialization");
    nfp_init();
    CHECK(nfp_lib() == 1, "NFP initialization is observable");
    struct { uint64_t before; NfpDeviceHandle handle; uint64_t after; } device;
    memset(&device, 0xa5, sizeof device);
    int count = -1;
    CHECK(list(&device.handle, &count, 1) == RES_OK && count == 1, "existing NFP device remains available");
    CHECK(device.before == UINT64_C(0xa5a5a5a5a5a5a5a5) && device.after == UINT64_C(0xa5a5a5a5a5a5a5a5), "device enumeration respects output bounds");
    CHECK(start(&device.handle) == RES_OK && device_state(&device.handle) == NFP_STATE_SEARCH, "existing NFP detection can search without a tag");
    // Repeated entry/dismissal follows the caller's state check, init, disabled branch,
    // and conditional finalization. A missing forced export fails before this sequence.
    for (int pass = 0; pass < 3; pass++) {
        CHECK(state() == 0, "NFC entry starts finalized");
        if (state() != 1) init();
        CHECK(state() == 1, "NFC initialization is observable");
        CHECK(enabled() == 0, "initialization cannot fabricate physical NFC support");
        CHECK(device_state(&device.handle) == NFP_STATE_SEARCH, "NFC initialization preserves NFP detection");
        unsigned char output[0x80]; memset(output, 0x5a, sizeof output);
        CHECK(tag_info(output + 16, &device.handle) == (115u | 97u << 9), "tag access still returns tag-not-found");
        int unchanged = 1; for (unsigned i = 0; i < sizeof output; i++) if (output[i] != 0x5a) unchanged = 0;
        CHECK(unchanged, "no-tag result neither fabricates tag data nor overwrites guards");
        if (state()) fini();
        CHECK(state() == 0 && enabled() == 0, "dismissal finalizes NFC and keeps it disabled");
        CHECK(device_state(&device.handle) == NFP_STATE_SEARCH, "NFC finalization preserves NFP detection");
    }
    CHECK(stop(&device.handle) == RES_OK && device_state(&device.handle) == NFP_STATE_INIT, "NFP detection stops normally");
    nfp_fini();
    CHECK(nfp_lib() == 0, "NFP finalization is observable");
    CHECK(state() == 0, "NFP finalization leaves NFC finalized");
    nfp_init();
    CHECK(nfp_lib() == 1, "NFP initializes again after finalization");
    nfp_fini();
    {   // A scanned amiibo file: found by a running or a later detection, read from the dump's plain blocks, its application area kept under DM_SYSTEM_DIR/host/amiibo
        Result (*attach_act)(void *, const NfpDeviceHandle *) = forced(&hle_force_h_nfp_AttachAct, "_ZN2nn3nfp19AttachActivateEventEPNS_2os15SystemEventTypeERKNS0_12DeviceHandleE");
        Result (*attach_deact)(void *, const NfpDeviceHandle *) = forced(&hle_force_h_nfp_AttachDeact, "_ZN2nn3nfp21AttachDeactivateEventEPNS_2os15SystemEventTypeERKNS0_12DeviceHandleE");
        Result (*model_info)(uint8_t *, const NfpDeviceHandle *) = forced(&hle_force_h_nfp_ModelInfo, "_ZN2nn3nfp12GetModelInfoEPNS0_9ModelInfoERKNS0_12DeviceHandleE");
        Result (*mount)(const NfpDeviceHandle *, int, int) = forced(&hle_force_h_nfp_Mount, "_ZN2nn3nfp5MountERKNS0_12DeviceHandleENS0_9ModelTypeENS0_11MountTargetE");
        Result (*unmount)(const NfpDeviceHandle *) = forced(&hle_force_h_nfp_Unmount, "_ZN2nn3nfp7UnmountERKNS0_12DeviceHandleE");
        Result (*common)(uint8_t *, const NfpDeviceHandle *) = forced(&hle_force_h_nfp_CommonInfo, "_ZN2nn3nfp13GetCommonInfoEPNS0_10CommonInfoERKNS0_12DeviceHandleE");
        Result (*reg)(uint8_t *, const NfpDeviceHandle *) = forced(&hle_force_h_nfp_RegInfo, "_ZN2nn3nfp15GetRegisterInfoEPNS0_12RegisterInfoERKNS0_12DeviceHandleE");
        Result (*flush)(const NfpDeviceHandle *) = forced(&hle_force_h_nfp_Flush, "_ZN2nn3nfp5FlushERKNS0_12DeviceHandleE");
        Result (*open_area)(const NfpDeviceHandle *, uint32_t) = forced(&hle_force_h_nfp_OpenArea, "_ZN2nn3nfp19OpenApplicationAreaERKNS0_12DeviceHandleEj");
        Result (*create_area)(const NfpDeviceHandle *, const uint8_t *) = forced(&hle_force_h_nfp_CreateArea, "_ZN2nn3nfp21CreateApplicationAreaERKNS0_12DeviceHandleERKNS0_25ApplicationAreaCreateInfoE");
        Result (*recreate_area)(const NfpDeviceHandle *, const uint8_t *) = forced(&hle_force_h_nfp_RecreateArea, "_ZN2nn3nfp23RecreateApplicationAreaERKNS0_12DeviceHandleERKNS0_25ApplicationAreaCreateInfoE");
        Result (*get_area)(void *, uint64_t *, const NfpDeviceHandle *, uint64_t) = forced(&hle_force_h_nfp_GetArea, "_ZN2nn3nfp18GetApplicationAreaEPvPmRKNS0_12DeviceHandleEm");
        Result (*set_area)(const NfpDeviceHandle *, const void *, uint64_t) = forced(&hle_force_h_nfp_SetArea, "_ZN2nn3nfp18SetApplicationAreaERKNS0_12DeviceHandleEPKvm");
        char root[512], sys[560], path[600], bad[600], name[128]; const char *tmp = getenv("TMPDIR");
        snprintf(root, sizeof root, "%s/t_nfc.%d", tmp && *tmp ? tmp : "/tmp", (int)getpid()); mkdir(root, 0755);
        snprintf(sys, sizeof sys, "%s/sys", root);
        unsetenv("DM_ROOT"); setenv("DM_SYSTEM_DIR", sys, 1);   // works with DM_SYSTEM_DIR alone (as on iOS, where DM_ROOT is unset)
        uint8_t dump[540]; memset(dump, 0, sizeof dump);
        static const uint8_t head[] = {0x04, 0x11, 0x22, 0xBF, 0x33, 0x44, 0x55, 0x66, 0x44, 0x48, 0x0F, 0xE0, 0xF1, 0x10, 0xFF, 0xEE, 0xA5, 0x01, 0x02};
        static const uint8_t model[] = {0x01, 0x00, 0x00, 0x01, 0x03, 0x4B, 0x09, 0x02};   // character 0x0100, variant 0, figure type 1 (card), model 0x034B, series 9 (The Legend of Zelda)
        memcpy(dump, head, sizeof head); memcpy(dump + 0x54, model, sizeof model);
        snprintf(path, sizeof path, "%s/Link.bin", root);
        FILE *f = fopen(path, "wb"); fwrite(dump, 1, sizeof dump, f); fclose(f);
        snprintf(bad, sizeof bad, "%s/short.bin", root); f = fopen(bad, "wb"); fwrite(dump, 1, 100, f); fclose(f);
        CHECK(dm_amiibo_scan(bad) == 0 && !dm_amiibo_name(name, sizeof name) && !name[0], "a file that is no amiibo dump is refused");
        nfp_init();
        NfpDeviceHandle h = {NFP_DEVICE_ID, {0}}; uint8_t out[0x100], ev_on[0x30] = {0}, ev_off[0x30] = {0};
        CHECK(attach_act(ev_on, &h) == RES_OK && attach_deact(ev_off, &h) == RES_OK, "activate and deactivate events attach");
        uint64_t b_on = next_binding - 1, b_off = next_binding;
        CHECK(dm_amiibo_scan(path) == 1 && dm_amiibo_name(name, sizeof name) && !strcmp(name, "Link"), "an amiibo dump goes on the reader");
        CHECK(enabled() == 1, "NFC reports enabled while an amiibo is on the reader");
        CHECK(device_state(&h) == NFP_STATE_INIT, "no detection runs: the game sees nothing yet");
        atomic_store(&signal_count, 0); atomic_store(&last_signalled, 0);
        start(&h);
        CHECK(device_state(&h) == NFP_STATE_FOUND && atomic_load(&signal_count) == 1 && atomic_load(&last_signalled) == b_on, "a detection finds the staged amiibo and signals activate");
        CHECK(dm_amiibo_scan(path) == -1, "scanning another amiibo while one is active is refused");
        CHECK(model_info(out, &h) == NFP_RES_WRONG_STATE, "model info needs a mounted tag");
        CHECK(tag_info(out, &h) == RES_OK && !memcmp(out, "\x04\x11\x22\x33\x44\x55\x66", 7) && out[0x0A] == 7 && out[0x20] == 1 && out[0x24] == 2, "tag info: the 7-byte UID without its check byte, NFC-A type 2");
        CHECK(mount(&h, 0, 3) == RES_OK && device_state(&h) == NFP_STATE_MOUNTED, "mount");
        CHECK(dm_amiibo_scan(path) == -1, "scanning while mounted is refused without corrupting the active tag");
        CHECK(model_info(out, &h) == RES_OK && !memcmp(out, "\x01\x00\x00\x09\x4B\x03\x01", 7), "model info: the series at +3, the model number in host byte order at +4, the figure type at +6");
        CHECK(common(out, &h) == RES_OK && out[4] == 0x02 && out[5] == 0x01 && out[8] == 0xD8, "common info: the write counter and the application area size");
        CHECK(reg(out, &h) == RES_OK && !strcmp((char *)out + 0x5C, "nxnative"), "register info: the host's owner");
        CHECK(open_area(&h, 0x1019C800) == NFP_RES_AREA_NOT_CREATED, "a fresh amiibo has no application area");
        uint8_t info[0x48] = {0}, data[4] = {1, 2, 3, 4}; uint32_t id = 0x1019C800; uint64_t size = 4, huge = (1ull << 32) | 4ull; const void *dp = data;
        memcpy(info, &id, 4); memcpy(info + 8, &dp, 8); memcpy(info + 0x10, &huge, 8);
        CHECK(create_area(&h, info) == NFP_RES_WRONG_AREA_SIZE && create_area(&h, NULL) == NFP_RES_WRONG_AREA_SIZE, "64-bit size overflow and null create info are rejected");
        memcpy(info + 0x10, &size, 8);
        CHECK(create_area(&h, info) == RES_OK, "the application area is created");
        CHECK(create_area(&h, info) == NFP_RES_AREA_EXISTS, "creating the application area twice is refused");
        uint64_t got = 0; uint8_t area[0xD8];
        CHECK(get_area(area, &got, &h, sizeof area) == NFP_RES_AREA_NOT_CREATED && got == 0, "a newly created area must be opened before reading");
        CHECK(open_area(&h, 0x1019C800) == RES_OK, "newly created area opens by its access ID");
        // SetApplicationArea without Flush must be discarded at Unmount
        uint8_t unsaved[4] = {9, 9, 9, 9};
        CHECK(set_area(&h, unsaved, sizeof unsaved) == RES_OK, "unflushed write accepted in memory");
        CHECK(unmount(&h) == RES_OK && device_state(&h) == NFP_STATE_FOUND, "unmount drops unflushed changes and leaves the amiibo on the reader");
        CHECK(mount(&h, 0, 3) == RES_OK && open_area(&h, 0x1019C800) == RES_OK && get_area(area, &got, &h, sizeof area) == RES_OK && !memcmp(area, data, 4), "unflushed write was discarded at unmount");
        // SetApplicationArea + Flush commits to disk and zeroes trailing bytes
        uint8_t five = 5;
        CHECK(set_area(&h, &five, 1) == RES_OK && flush(&h) == RES_OK, "flush commits the application area");
        char area_file[640]; struct stat area_st;
        snprintf(area_file, sizeof area_file, "%s/host/amiibo/04112233445566.area", sys);
        CHECK(stat(area_file, &area_st) == 0 && area_st.st_size == (off_t)(4 + NFP_AREA_SIZE), "the application area file lives under DM_SYSTEM_DIR/host/amiibo");
        setenv("DM_SYSTEM_DIR", "", 1);
        CHECK(!nfp_area_path(area_file, sizeof area_file, 0), "an empty DM_SYSTEM_DIR does not resolve to /host/amiibo");
        setenv("DM_SYSTEM_DIR", sys, 1);
        CHECK(unmount(&h) == RES_OK && stop(&h) == RES_OK, "unmount and stop");
        CHECK(!dm_amiibo_name(name, sizeof name) && enabled() == 0, "the detection that found it ends the scan and turns NFC off again");
        start(&h);
        CHECK(device_state(&h) == NFP_STATE_SEARCH, "the next detection needs a new scan");
        atomic_store(&signal_count, 0);
        CHECK(dm_amiibo_scan(path) == 1 && device_state(&h) == NFP_STATE_FOUND && atomic_load(&signal_count) == 1 && atomic_load(&last_signalled) == b_on, "a scan during a detection is found at once and signals activate");
        CHECK(mount(&h, 0, 3) == RES_OK && open_area(&h, 1) == NFP_RES_WRONG_AREA_ID && open_area(&h, 0x1019C800) == RES_OK, "the saved application area opens by its access ID only");
        CHECK(get_area(area, &got, &h, sizeof area) == RES_OK && got == 0xD8 && area[0] == 5 && area[1] == 0 && area[3] == 0, "the flushed application area comes back from DM_SYSTEM_DIR/host/amiibo with trailing bytes zeroed");
        uint32_t id2 = 0x20202020; memcpy(info, &id2, 4);
        CHECK(recreate_area(&h, info) == RES_OK && open_area(&h, 0x1019C800) == NFP_RES_WRONG_AREA_ID && open_area(&h, id2) == RES_OK, "recreate replaces another game's area");
        atomic_store(&signal_count, 0);
        dm_amiibo_remove();
        CHECK(device_state(&h) == NFP_STATE_REMOVED && atomic_load(&signal_count) == 1 && atomic_load(&last_signalled) == b_off && tag_info(out, &h) == NFP_RES_TAG_NOT_FOUND, "taking the amiibo away signals deactivate and moves to removed");
        CHECK(dm_amiibo_scan(path) == 1 && device_state(&h) == NFP_STATE_FOUND, "scanning again after removal during detection finds the new tag");
        uint8_t own_uid[7], uid[7]; nfp_uid(own_uid);
        dm_amiibo_remove();
        setenv("DM_AMIIBO_RANDOM_UID", "1", 1);
        CHECK(dm_amiibo_scan(path) == 1 && device_state(&h) == NFP_STATE_FOUND, "a scan with random amiibo IDs is found");
        nfp_uid(uid);
        CHECK(memcmp(uid, own_uid, 7) && uid[0] == 0x04 && g_tag.dump[3] == (0x88 ^ uid[0] ^ uid[1] ^ uid[2]) && g_tag.dump[8] == (uid[3] ^ uid[4] ^ uid[5] ^ uid[6]),
              "DM_AMIIBO_RANDOM_UID=1: the scan is a new NXP tag, its two check bytes recomputed");
        unsetenv("DM_AMIIBO_RANDOM_UID");
        dm_amiibo_remove();
        CHECK(dm_amiibo_scan(path) == 1 && device_state(&h) == NFP_STATE_FOUND, "a scan without the switch is found");
        nfp_uid(uid);
        CHECK(!memcmp(uid, own_uid, 7), "without the switch the scan keeps the dump's own UID");
        // Timed virtual tap lifecycle and Horizon Mount state contract
        atomic_store(&signal_count, 0);
        atomic_fetch_add(&test_now, 10 * NFP_TAP_HOLD_NS);
        CHECK(device_state(&h) == NFP_STATE_FOUND && atomic_load(&signal_count) == 0, "an unmounted amiibo waits indefinitely until the game mounts it");
        CHECK(mount(&h, 0, 3) == RES_OK && device_state(&h) == NFP_STATE_MOUNTED, "first Mount enters mounted and arms the tap window");
        CHECK(mount(&h, 0, 3) == NFP_RES_WRONG_STATE && device_state(&h) == NFP_STATE_MOUNTED && atomic_load(&signal_count) == 0, "a second Mount while already mounted returns WrongDeviceState (Horizon contract)");
        atomic_fetch_add(&test_now, NFP_TAP_HOLD_NS);
        CHECK(mount(&h, 0, 3) == NFP_RES_TAG_NOT_FOUND && device_state(&h) == NFP_STATE_REMOVED && atomic_load(&signal_count) == 1 && atomic_load(&last_signalled) == b_off && !dm_amiibo_name(name, sizeof name) && enabled() == 0, "after the tap window, Mount lifts the tag and signals deactivate");
        // Mount / Unmount pairs within the tap window work and do not restart the tap window from first Mount
        CHECK(dm_amiibo_scan(path) == 1 && device_state(&h) == NFP_STATE_FOUND, "a lifted amiibo can be scanned again in the same detection");
        atomic_store(&signal_count, 0);
        CHECK(mount(&h, 0, 3) == RES_OK, "mount starts tap window");
        atomic_fetch_add(&test_now, NFP_TAP_HOLD_NS * 6 / 10);
        CHECK(unmount(&h) == RES_OK && device_state(&h) == NFP_STATE_FOUND && mount(&h, 0, 3) == RES_OK && atomic_load(&signal_count) == 0, "Unmount/Mount within the tap window succeeds without lifting");
        atomic_fetch_add(&test_now, NFP_TAP_HOLD_NS * 5 / 10);
        CHECK(device_state(&h) == NFP_STATE_REMOVED && atomic_load(&signal_count) == 1 && atomic_load(&last_signalled) == b_off, "GetDeviceState observes tap expiry counted from first Mount, not the last");
        // OpenApplicationArea lifts after the tap window both when already open and when opening fails (area_open == 0)
        CHECK(dm_amiibo_scan(path) == 1 && mount(&h, 0, 3) == RES_OK, "scan and mount for OpenApplicationArea expiry (unopened/wrong ID)");
        atomic_store(&signal_count, 0);
        CHECK(open_area(&h, 0x1019C800) == NFP_RES_WRONG_AREA_ID && atomic_load(&signal_count) == 0, "wrong access ID leaves area_open == 0 within the tap window");
        atomic_fetch_add(&test_now, NFP_TAP_HOLD_NS);
        CHECK(open_area(&h, 0x1019C800) == NFP_RES_TAG_NOT_FOUND && device_state(&h) == NFP_STATE_REMOVED && atomic_load(&signal_count) == 1 && atomic_load(&last_signalled) == b_off, "OpenApplicationArea lifts after tap expiry even when area_open was 0");
        CHECK(dm_amiibo_scan(path) == 1 && mount(&h, 0, 3) == RES_OK, "scan and mount for OpenApplicationArea expiry (already open)");
        atomic_store(&signal_count, 0);
        CHECK(open_area(&h, id2) == RES_OK && open_area(&h, id2) == RES_OK && atomic_load(&signal_count) == 0, "reopening an open area within the tap window succeeds");
        atomic_fetch_add(&test_now, NFP_TAP_HOLD_NS);
        CHECK(open_area(&h, id2) == NFP_RES_TAG_NOT_FOUND && device_state(&h) == NFP_STATE_REMOVED && atomic_load(&signal_count) == 1, "OpenApplicationArea on an open area lifts after tap expiry");
        // Scanning a second amiibo directly after the previous tap expires succeeds (signals deactivate then activate)
        CHECK(dm_amiibo_scan(path) == 1 && mount(&h, 0, 3) == RES_OK, "scan and mount before back-to-back scan");
        atomic_store(&signal_count, 0);
        atomic_fetch_add(&test_now, NFP_TAP_HOLD_NS);
        CHECK(dm_amiibo_scan(path) == 1 && device_state(&h) == NFP_STATE_FOUND && atomic_load(&signal_count) == 2 && atomic_load(&last_signalled) == b_on, "scanning another amiibo after tap expiry lifts the expired tag and activates the new one");
        // Unflushed SetApplicationArea defers lifting until Flush (which re-arms for Unmount) or Unmount (which discards and lifts)
        CHECK(mount(&h, 0, 3) == RES_OK && open_area(&h, id2) == RES_OK, "mount and open area for dirty-write deferral");
        uint8_t six = 6;
        atomic_store(&signal_count, 0);
        CHECK(set_area(&h, &six, 1) == RES_OK, "dirty area write accepted");
        atomic_fetch_add(&test_now, 10 * NFP_TAP_HOLD_NS);
        CHECK(device_state(&h) == NFP_STATE_MOUNTED && atomic_load(&signal_count) == 0, "dirty area write defers tap expiry");
        CHECK(flush(&h) == RES_OK && unmount(&h) == RES_OK && device_state(&h) == NFP_STATE_FOUND && atomic_load(&signal_count) == 0, "Flush commits and re-arms the tap window so Unmount succeeds");
        atomic_fetch_add(&test_now, NFP_TAP_HOLD_NS);
        CHECK(device_state(&h) == NFP_STATE_REMOVED && atomic_load(&signal_count) == 1 && atomic_load(&last_signalled) == b_off, "tag lifts cleanly after Flush's follow-up window");
        CHECK(dm_amiibo_scan(path) == 1 && mount(&h, 0, 3) == RES_OK && open_area(&h, id2) == RES_OK, "scan and mount for dirty-write Unmount discard");
        uint8_t seven = 7;
        atomic_store(&signal_count, 0);
        CHECK(set_area(&h, &seven, 1) == RES_OK, "dirty area write accepted before Unmount");
        atomic_fetch_add(&test_now, 10 * NFP_TAP_HOLD_NS);
        CHECK(unmount(&h) == RES_OK && device_state(&h) == NFP_STATE_REMOVED && atomic_load(&signal_count) == 1 && atomic_load(&last_signalled) == b_off, "Unmount after an overdue dirty write succeeds, discards, and lifts immediately");
        CHECK(dm_amiibo_scan(path) == 1 && mount(&h, 0, 3) == RES_OK && open_area(&h, id2) == RES_OK && get_area(area, &got, &h, sizeof area) == RES_OK && area[0] == 6, "overdue dirty write discarded at Unmount did not overwrite the flushed area");
        dm_amiibo_remove();
        // Async dispatch_after_f timer wakes games waiting on DeactivateEvent without any NFP call
        g_nfp_tap_hold_ns = 20000000ull;   // 20 ms for a fast real-clock timer check
        atomic_store(&test_real_clock, 1);
        CHECK(dm_amiibo_scan(path) == 1 && mount(&h, 0, 3) == RES_OK, "scan and mount for async tap timer");
        atomic_store(&signal_count, 0);
        for (int i = 0; i < 100 && atomic_load(&signal_count) == 0; i++) usleep(5000);
        CHECK(atomic_load(&signal_count) == 1 && atomic_load(&last_signalled) == b_off && device_state(&h) == NFP_STATE_REMOVED && !dm_amiibo_name(name, sizeof name), "async tap timer signals DeactivateEvent and lifts without any guest NFP call");
        atomic_store(&test_real_clock, 0);
        g_nfp_tap_hold_ns = NFP_TAP_HOLD_NS;
        // Finalize resets device state, clears active tag and event bindings
        nfp_fini();
        CHECK(device_state(&h) == NFP_STATE_INIT && !dm_amiibo_name(name, sizeof name), "finalize clears device state and active tag");
        nfp_init(); atomic_store(&signal_count, 0);
        CHECK(dm_amiibo_scan(path) == 1 && start(&h) == RES_OK && atomic_load(&signal_count) == 0, "finalize cleared old event bindings so later scans do not signal them");
        stop(&h);
        // Concurrent reader/writer check (exercised under TSan as well)
        nfc_race_ctx rc = {path, h, 0}; pthread_t th;
        CHECK(!pthread_create(&th, NULL, nfc_race_worker, &rc), "start concurrent amiibo reader thread");
        for (int i = 0; i < 30; i++) { start(&h); dm_amiibo_scan(path); (void)mount(&h, 0, 3); dm_amiibo_remove(); stop(&h); }
        atomic_store(&rc.stop, 1); pthread_join(th, NULL);
        nfp_fini();
        CHECK(atomic_load(&signal_held_lock) == 0, "system events are never signalled while holding the NFP mutex");
        unsetenv("DM_SYSTEM_DIR");
        CHECK(nftw(root, rm_entry, 16, FTW_DEPTH | FTW_PHYS) == 0, "temp directory removed");
    }
    CHECK(lookups == 0, "NFC and NFP hooks do not call an original SDK service path");
    printf("NFC availability: %d checks, %d failed\n", checks, fails);
    return fails != 0;
}

void dm_applet_enter(const char *name) { (void)name; }
void dm_applet_leave(void) {}
