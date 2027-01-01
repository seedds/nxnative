// pctl free communication offline policy (hle_misc.c, from PR #38): the hooks are looked up by their mangled names in the real swforce registrations, so a missing or misspelled
// takeover fails; no guest module, IPC session or system applet exists in this test
#include <dirent.h>
static struct dirent *aoc_readdir(DIR *d);   // the add-on content scan's readdir: a step of the test comes before its first entry
#define readdir aoc_readdir
#include "../hle_misc.c"
#undef readdir
void dm_applet_enter(const char *name) { (void)name; }   // hle_oe.c: the shop and error stand-ins hold the game out of focus
void dm_applet_leave(void) {}
#include <mach-o/getsect.h>
#include <fcntl.h>
#include <mach/mach.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <unistd.h>

static int unexpected, checks, fails, g_net_on;
int dm_net_enabled(void) { return g_net_on; }
void *guest_sym(const char *name) { (void)name; unexpected++; return NULL; }
module_t *module_of(const void *p) { (void)p; unexpected++; return NULL; }
static void *expect_ev, *bound_ev, *sig_ev; static int bound_ac = -1, bound_n, sig_n;
void hle_bind_system_event(void *g, int autoclear) {
    if (expect_ev && g == expect_ev) { bound_ev = g; bound_ac = autoclear; bound_n++; return; }
    (void)g; (void)autoclear; unexpected++;
}
void hle_signal_system_event(void *g) {
    if (expect_ev && g == expect_ev) { sig_ev = g; sig_n++; return; }
    (void)g; unexpected++;
}
// hle_codec_video.c: GameChat's camera images, recorded
static int blanks_live, blank_w, blank_h; static uint32_t blank_next = 0x80000000u;
uint32_t dm_native_image_blank(uint32_t w, uint32_t h) { blanks_live++; blank_w = (int)w; blank_h = (int)h; return ++blank_next; }
void dm_native_image_blank_free(uint32_t handle) { if (handle >> 31) blanks_live--; }
extern const struct mach_header_64 _mh_execute_header;
#define CHECK(c, msg) do { checks++; if (!(c)) { fails++; fprintf(stderr, "FAIL: %s\n", msg); } } while (0)
static void *hook(const char *name) {
    unsigned long bytes = 0;
    const hle_force_ent *e = (const hle_force_ent *)getsectiondata(&_mh_execute_header, "__DATA", "swforce", &bytes);
    void *fn = NULL; unsigned count = 0;
    for (size_t i = 0; e && i < bytes / sizeof *e; i++) {
        if (strcmp(e[i].name, name)) continue;
        count++; fn = (void *)e[i].fn;
        CHECK(e[i].why && e[i].why[0], "takeover has a reason");
    }
    CHECK(count == 1 && fn, name);
    return count == 1 ? fn : NULL;
}
// Two more threads that ask for the add-on content while the first query is still reading DM_AOC_DIR: one for the count, one for the list
typedef struct { pthread_t th; int list, n, out[1250]; _Atomic int asking, done; } aoc_asker;
static aoc_asker aoc_late[2] = {{.list = 0}, {.list = 1}};
static int aoc_hold;   // the next readdir starts them
static int (*aoc_count)(void), (*aoc_list)(int *, int, int);
static void *aoc_ask(void *p) {
    aoc_asker *a = p;
    a->asking = 1;
    a->n = a->list ? aoc_list(a->out, 0, 1250) : aoc_count();
    a->done = 1;
    return NULL;
}
// The scan goes on only once each of them has its answer or sleeps in its call, waiting for the scan: the order is the same in every run (under
// ThreadSanitizer, whose pthread_once spins instead of sleeping, the wait for each ends after 1 s)
static struct dirent *aoc_readdir(DIR *d) {
    if (aoc_hold) {
        aoc_hold = 0;
        for (int i = 0; i < 2; i++) if (pthread_create(&aoc_late[i].th, NULL, aoc_ask, &aoc_late[i])) abort();
        for (int i = 0; i < 2; i++) for (int ms = 0; ms < 1000 && !aoc_late[i].done; ms++) {
            thread_basic_info_data_t b; mach_msg_type_number_t n = THREAD_BASIC_INFO_COUNT;
            if (aoc_late[i].asking && !thread_info(pthread_mach_thread_np(aoc_late[i].th), THREAD_BASIC_INFO, (thread_info_t)&b, &n) && b.run_state == TH_STATE_WAITING) break;
            usleep(1000);
        }
    }
    return readdir(d);
}
static void aoc_checks(void) {
    int (*count)(void) = aoc_count = hook("_ZN2nn3aoc17CountAddOnContentEv");
    int (*list)(int *, int, int) = aoc_list = hook("_ZN2nn3aoc16ListAddOnContentEPiii");
    if (!count || !list) return;
    char dir[] = "/tmp/t_aoc.XXXXXX";
    if (!mkdtemp(dir)) { CHECK(0, "aoc: temp dir"); return; }
    int made = 1; char path[256];
    for (int k = 0; k < 1250; k++) {
        int idx = k < 1249 ? k + 1 : 2000;
        snprintf(path, sizeof path, "%s/%d", dir, idx);
        if (mkdir(path, 0700)) made = 0;
        snprintf(path, sizeof path, "%s/%d.img", dir, idx);
        int fd = open(path, O_CREAT | O_WRONLY, 0600);
        if (fd < 0) made = 0; else close(fd);
    }
    const char *bad[] = {"0", "0.img", "2001", "2001.img", "01", "1.img.bak", "abc"};
    for (size_t i = 0; i < sizeof bad / sizeof *bad; i++) {
        snprintf(path, sizeof path, "%s/%s", dir, bad[i]);
        int fd = open(path, O_CREAT | O_WRONLY, 0600);
        if (fd < 0) made = 0; else close(fd);
    }
    CHECK(made, "aoc: 1250 paired directory/image entries and rejected names created");
    setenv("DM_AOC_DIR", dir, 1);
    int page[4] = {0}, st = -1;
    // The owned list is fixed at a process's first query, so DM_AOC_OWNED=0 is asked in a process of its own
    pid_t none = fork();
    if (!none) { setenv("DM_AOC_OWNED", "0", 1); _exit(count() != 0 || list(page, 0, 2) != 0); }
    CHECK(none > 0 && waitpid(none, &st, 0) == none && st == 0, "aoc: DM_AOC_OWNED=0 reports none");
    unsetenv("DM_AOC_OWNED"); aoc_hold = 1;
    CHECK(count() == 1250, "aoc: 1250 unique indices across 2500 paired entries");
    CHECK(!aoc_hold, "aoc: the first query read DM_AOC_DIR");
    for (int i = 0; i < 2 && !aoc_hold; i++) {
        aoc_asker *a = &aoc_late[i]; pthread_join(a->th, NULL);
        int whole = a->n == 1250;
        for (int k = 0; k < 1250 && a->list; k++) whole &= a->out[k] == (k < 1249 ? k + 1 : 2000);
        CHECK(whole, a->list ? "aoc: a second thread's ListAddOnContent during the scan gets the whole list" : "aoc: a second thread's CountAddOnContent during the scan gets the whole count");
        if (!whole) fprintf(stderr, "      it got %d of 1250\n", a->n);
    }
    int out[1250] = {0}, order = list(out, 0, 1250) == 1250;
    for (int k = 0; k < 1250 && order; k++) order &= out[k] == (k < 1249 ? k + 1 : 2000);
    CHECK(order, "aoc: sorted 1..1249 and 2000, rejected names excluded");
    CHECK(list(page, 1248, 4) == 2 && page[0] == 1249 && page[1] == 2000, "aoc: pagination past end");
    CHECK(list(page, -5, 2) == 2 && page[0] == 1 && page[1] == 2, "aoc: negative offset starts at 0");
    unsetenv("DM_AOC_DIR");
    for (int k = 0; k < 1250; k++) {
        int idx = k < 1249 ? k + 1 : 2000;
        snprintf(path, sizeof path, "%s/%d.img", dir, idx); unlink(path);
        snprintf(path, sizeof path, "%s/%d", dir, idx); rmdir(path);
    }
    for (size_t i = 0; i < sizeof bad / sizeof *bad; i++) {
        snprintf(path, sizeof path, "%s/%s", dir, bad[i]); unlink(path);
    }
    rmdir(dir);
}
int main(void) {
    // Resolve the exact public SDK symbols: missing the getter let the guest open stpl:u from its input loop even after the Initialize takeover.
    void (*set_features)(uint32_t) = hook("_ZN2nn10streamplay25SetSupportedHidFeatureSetENS_4util10BitFlagSetILi32ENS0_13HidFeatureTagEEE");
    uint32_t (*get_features)(void) = hook("_ZN2nn10streamplay25GetSupportedHidFeatureSetEv");
    if (set_features && get_features) {
        CHECK(get_features() == 0, "no guest HID features configured initially");
        const uint32_t masks[] = {8, 1, 0, 0x80000000u, 0xffffffffu, 0};
        for (size_t i = 0; i < sizeof masks / sizeof *masks; i++) {
            set_features(masks[i]);
            CHECK(get_features() == masks[i], "HID feature mask round-trips, including clearing and high bits");
        }
        CHECK(unexpected == 0, "streamplay feature queries need no guest service or event");
    }
    // bool arguments are widened as hle.h requires (only the low 8 bits count); the returns are bools in w0, not nn::Result
    unsigned (*check)(unsigned) = hook("_ZN2nn4pctl32CheckFreeCommunicationPermissionEb");
    unsigned (*begin)(unsigned) = hook("_ZN2nn4pctl25TryBeginFreeCommunicationEb");
    unsigned (*available)(void) = hook("_ZN2nn4pctl28IsFreeCommunicationAvailableEv");
    void (*end)(void) = hook("_ZN2nn4pctl20EndFreeCommunicationEv");
    unsigned (*stereo)(unsigned) = hook("_ZN2nn4pctl27CheckStereoVisionPermissionEb");
    unsigned (*agc)(const void *) = hook("_ZN2nn4pctl33CheckAgcPermissionUnderMinimumAgeERKNS_7account3UidE");
    const uint64_t agc_uid[2] = {1, 2};
    CHECK(agc(agc_uid) == 0, "a user under the minimum age: not permitted, as the free communication queries answer");
    const unsigned args[] = {0, 1, 0x100, 0x101, ~0u};
    g_net_on = 0;
    if (available) CHECK(available() == 0, "communication unavailable offline before any permission query");
    for (size_t i = 0; i < sizeof args / sizeof *args; i++) {
        if (check) CHECK(check(args[i]) == 0, "permission query denies communication offline, with or without UI");
        if (begin) CHECK(begin(args[i]) == 0, "begin agrees with the permission query offline");
        if (stereo) CHECK(stereo(args[i]) == 0, "stereoscopic 3D not permitted: no VR display, as pl::BeginVrMode answers");
        if (end) end();
        if (check) CHECK(check(args[i]) == 0, "ending communication does not grant permission offline");
        if (available) CHECK(available() == 0, "permission queries do not make communication available offline");
    }
    // With opt-in networking enabled (DM_NETWORK=lan / online), free communication is permitted without parental controls, while VR and AGC stay denied.
    g_net_on = 1;
    if (available) CHECK(available() == 1, "communication available when DM_NETWORK is enabled");
    for (size_t i = 0; i < sizeof args / sizeof *args; i++) {
        if (check) CHECK(check(args[i]) == 1, "permission query allows communication in network mode");
        if (begin) CHECK(begin(args[i]) == 1, "begin allows communication in network mode");
        if (stereo) CHECK(stereo(args[i]) == 0, "stereoscopic 3D stays denied in network mode");
        if (end) end();
    }
    CHECK(agc(agc_uid) == 0, "under-minimum-age AGC stays denied in network mode");
    g_net_on = 0;
    // GameChat's camera video storage with no camera: blank images of the size, their handles in the 0xe0-byte storage type, released at Finalize; the game's buffer needs a page
    size_t (*lsize)(int, int, int) = hook("_ZN2nn4chat35CalculateLocalCameraVideoBufferSizeEiii");
    void (*linit)(void *, int, int, int, void *, size_t) = hook("_ZN2nn4chat33InitializeLocalCameraVideoStorageEPNS0_20LocalCameraVideoTypeEiiiPvm");
    uint32_t (*limg)(const void *, int) = hook("_ZN2nn4chat25GetLocalCameraImageHandleEPKNS0_20LocalCameraVideoTypeEi");
    void (*lfini)(void *) = hook("_ZN2nn4chat31FinalizeLocalCameraVideoStorageEPNS0_20LocalCameraVideoTypeE");
    void (*rinit)(void *, int, int, int, void *, size_t) = hook("_ZN2nn4chat34InitializeRemoteCameraVideoStorageEPNS0_21RemoteCameraVideoTypeEiiiPvm");
    uint32_t (*rimg)(const void *, int) = hook("_ZN2nn4chat26GetRemoteCameraImageHandleEPKNS0_21RemoteCameraVideoTypeEi");
    void (*rfini)(void *) = hook("_ZN2nn4chat32FinalizeRemoteCameraVideoStorageEPNS0_21RemoteCameraVideoTypeE");
    CHECK(hook("_ZN2nn4chat36CalculateRemoteCameraVideoBufferSizeEiii") && hook("_ZN2nn4chat28AttachToRoomInfoChangedEventEPNS_2os11SystemEventE"), "the other GameChat takeovers");
    if (lsize && linit && limg && lfini && rinit && rimg && rfini) {
        uint8_t local[0xe0 + 16], remote[0xe0];
        memset(local, 0xcc, sizeof local);
        size_t n = lsize(384, 216, 3);
        CHECK(n && n % 0x1000 == 0, "the buffer size is page-aligned, as the SDK checks");
        linit(local, 384, 216, 3, NULL, n);
        CHECK(blanks_live == 3 && blank_w == 384 && blank_h == 216, "three blank images of the size");
        CHECK(limg(local, 0) && limg(local, 2) && limg(local, 0) != limg(local, 2) && !limg(local, 3) && !limg(local, -1), "an image handle for each of the three, none past them");
        CHECK(local[0xe0] == 0xcc, "nothing written past the 0xe0-byte type");
        rinit(remote, 32, 32, 4, NULL, 0x1000);
        CHECK(blanks_live == 7 && rimg(remote, 3) && rimg(remote, 3) != limg(local, 0), "remote images apart from the local ones");
        lfini(local); rfini(remote);
        CHECK(blanks_live == 0 && !limg(local, 0) && !rimg(remote, 0), "Finalize releases the images");
        linit(local, 4000, 216, 3, NULL, n);
        CHECK(blanks_live == 0 && !limg(local, 0), "a size out of the SDK's range makes no image");
    }
    // GameChat's virtual camera window: the host's off-screen native window, not 0 (Star Fox passes it to NVN window creation without checking for 0)
    uint64_t (*vwin)(const void *) = hook("_ZN2nn4chat34GetVirtualCameraNativeWindowHandleEPKNS0_17VirtualCameraTypeE");
    void *offscreen = dm_native_window_offscreen_handle();
    CHECK(offscreen && dm_native_window_offscreen(offscreen), "shared off-screen native window handle is recognized as off-screen");
    if (vwin) { uint64_t nw = vwin(NULL); CHECK(nw && (const void *)(uintptr_t)nw == offscreen && dm_native_window_offscreen((const void *)(uintptr_t)nw), "the virtual camera's native window is the off-screen one"); }
    int other = 0;
    CHECK(!dm_native_window_offscreen(NULL) && !dm_native_window_offscreen(&other), "display or null native windows are not off-screen");
    // GameChat's local camera mode event and mode query (CameraImageProcessingMode is 1 byte, uint8_t)
    Result (*cam_mode_ev)(void *) = hook("_ZN2nn4chat50AttachToLocalCameraImageProcessingModeChangedEventEPNS_2os11SystemEventE");
    Result (*cam_mode_get)(uint8_t *) = hook("_ZN2nn4chat33GetLocalCameraImageProcessingModeEPNS0_25CameraImageProcessingModeE");
    if (cam_mode_ev) {
        uint8_t ev_storage[0x40] = {0};
        expect_ev = ev_storage; bound_ev = NULL; bound_ac = -1; bound_n = 0;
        CHECK(cam_mode_ev(ev_storage) == RES_OK && bound_n == 1 && bound_ev == ev_storage && bound_ac == 0,
              "local camera mode event binds manual-clear and succeeds");
        expect_ev = NULL;
    }
    if (cam_mode_get) {
        uint8_t mode_buf[4] = {0xaa, 0xbb, 0xcc, 0xdd};
        CHECK(cam_mode_get(mode_buf) == RES_OK && mode_buf[0] == 0 && mode_buf[1] == 0xbb && mode_buf[2] == 0xcc && mode_buf[3] == 0xdd,
              "local camera mode writes 1-byte default without clobbering adjacent bytes");
        CHECK(cam_mode_get(NULL) == RES_OK, "local camera mode tolerates null out pointer");
    }
    // The members a game keeps its screen from, with no chat: the SDK's own read the service object Initialize would have made
    void (*set_disallow)(const void *, int) = hook("_ZN2nn4chat28SetScreenSharingDisallowListEPKNS_7account23NetworkServiceAccountIdEi");
    void (*clear_disallow)(void) = hook("_ZN2nn4chat30ClearScreenSharingDisallowListEv");
    CHECK(set_disallow && clear_disallow, "the GameChat screen sharing disallow list takeovers");
    if (set_disallow && clear_disallow) { uint64_t ids[2] = {1, 2}; set_disallow(ids, 2); set_disallow(NULL, 0); clear_disallow(); }
    // GameChat's local camera zoom, the camera play support applet and the members' audio streams, with no camera and no chat
    Result (*zoom_ev)(void *) = hook("_ZN2nn4chat48AttachToLocalCameraZoomMagnificationChangedEventEPNS_2os11SystemEventE");
    float (*zoom_get)(void) = hook("_ZN2nn4chat31GetLocalCameraZoomMagnificationEv");
    Result (*zoom_set)(float) = hook("_ZN2nn4chat31SetLocalCameraZoomMagnificationEf");
    Result (*play_support)(int, unsigned) = hook("_ZN2nn4chat21ShowCameraPlaySupportENS0_25CameraImageProcessingModeEb");
    Result (*read_audio)(size_t *, void *, size_t, const void *) = hook("_ZN2nn4chat15ReadAudioStreamEPmPvmRKNS_7account23NetworkServiceAccountIdE");
    void (*stop_audio)(const void *) = hook("_ZN2nn4chat24StopAudioStreamRecordingERKNS_7account23NetworkServiceAccountIdE");
    void (*audio_buf_end)(void) = hook("_ZN2nn4chat28DestroyAudioStreamWorkBufferEv");
    if (zoom_ev) {
        uint8_t ev_storage[0x40] = {0};
        expect_ev = ev_storage; bound_ev = NULL; bound_ac = -1; bound_n = 0;
        CHECK(zoom_ev(ev_storage) == RES_OK && bound_n == 1 && bound_ev == ev_storage && bound_ac == 0, "local camera zoom event binds manual-clear and succeeds");
        expect_ev = NULL;
    }
    if (zoom_get && zoom_set) {
        CHECK(zoom_get() == 1.0f, "local camera zoom starts at 1.0");
        CHECK(zoom_set(2.5f) == RES_OK && zoom_get() == 2.5f, "local camera zoom returns what the game set");
        CHECK(zoom_set(1.0f) == RES_OK && zoom_get() == 1.0f, "local camera zoom set back");
    }
    if (play_support) CHECK(play_support(0, 1) == RES_OK, "camera play support applet: not shown, success");
    uint64_t member[2] = {1, 2}; uint8_t audio[64]; size_t got = 99;
    if (read_audio) {
        memset(audio, 0x5a, sizeof audio);
        CHECK(read_audio(&got, audio, sizeof audio, member) == RES_OK && got == 0 && audio[0] == 0x5a && audio[63] == 0x5a, "member audio stream: nothing read, buffer untouched");
        CHECK(read_audio(NULL, audio, sizeof audio, member) == RES_OK, "member audio stream tolerates a null size");
    }
    if (stop_audio) stop_audio(member);
    if (audio_buf_end) audio_buf_end();
    aoc_checks();
    // ShopServiceAccessor: local nim:eca handle initialization succeeds offline, Request fails with nn::ec::ResultInternetRequestNotAccepted (0x70a4),
    // and the full accessor / AsyncResponse surface stays host-handled so no caller reaches uninitialized SDK mutexes or handles.
    Result (*ssa_lib_init)(void *, size_t) = hook("_ZN2nn2ec33InitializeForShopServiceAccessorsEPvm");
    void (*ssa_lib_fini)(void) = hook("_ZN2nn2ec31FinalizeForShopServiceAccessorsEv");
    void (*ssa_ctor)(void *) = hook("_ZN2nn2ec19ShopServiceAccessorC1Ev");
    void (*ssa_dtor)(void *) = hook("_ZN2nn2ec19ShopServiceAccessorD1Ev");
    Result (*ssa_init)(void *, const void *) = hook("_ZN2nn2ec19ShopServiceAccessor10InitializeERKNS0_11ShopServiceE");
    Result (*ssa_fini)(void *) = hook("_ZN2nn2ec19ShopServiceAccessor8FinalizeEv");
    unsigned (*ssa_avail)(const void *) = hook("_ZNK2nn2ec19ShopServiceAccessor11IsAvailableEv");
    Result (*ssa_req)(void *, void *, const void *, int, const char *, const void *, int64_t) =
        hook("_ZN2nn2ec19ShopServiceAccessor7RequestEPNS1_13AsyncResponseERKNS_7account3UidENS0_11ShopService6MethodEPKcRKNS1_8PostDataENS_8TimeSpanE");
    void (*ar_ctor)(void *) = hook("_ZN2nn2ec19ShopServiceAccessor13AsyncResponseC1Ev");
    void (*ar_dtor)(void *) = hook("_ZN2nn2ec19ShopServiceAccessor13AsyncResponseD1Ev");
    void (*ar_fini)(void *) = hook("_ZN2nn2ec19ShopServiceAccessor13AsyncResponse8FinalizeEv");
    void (*ar_wait)(void *) = hook("_ZN2nn2ec19ShopServiceAccessor13AsyncResponse4WaitEv");
    unsigned (*ar_trywait)(void *) = hook("_ZN2nn2ec19ShopServiceAccessor13AsyncResponse7TryWaitEv");
    void *(*ar_getev)(void *) = hook("_ZN2nn2ec19ShopServiceAccessor13AsyncResponse8GetEventEv");
    Result (*ar_getsize)(void *, size_t *) = hook("_ZN2nn2ec19ShopServiceAccessor13AsyncResponse7GetSizeEPm");
    Result (*ar_get)(void *, void *, size_t) = hook("_ZN2nn2ec19ShopServiceAccessor13AsyncResponse3GetEPvm");
    void (*ar_cancel)(void *) = hook("_ZN2nn2ec19ShopServiceAccessor13AsyncResponse6CancelEv");
    uint64_t (*ar_err)(const void *) = hook("_ZNK2nn2ec19ShopServiceAccessor13AsyncResponse12GetErrorCodeEv");
    if (ssa_lib_init && ssa_lib_fini && ssa_ctor && ssa_dtor && ssa_init && ssa_fini && ssa_avail && ssa_req &&
        ar_ctor && ar_dtor && ar_fini && ar_wait && ar_trywait && ar_getev && ar_getsize && ar_get && ar_cancel && ar_err) {
        uint8_t ssa_a[0x48], ssa_b[0x48], ar[0x50];
        memset(ssa_a, 0xaa, sizeof ssa_a); memset(ssa_b, 0xbb, sizeof ssa_b); memset(ar, 0xcc, sizeof ar);
        int svc = 1; uint64_t uid[2] = {1, 2}; uint8_t post[16] = {0}; uint8_t buf[16] = {0};
        CHECK(ssa_lib_init(NULL, 0) == RES_OK, "shop accessor library init succeeds offline");
        ssa_ctor(ssa_a); ssa_ctor(ssa_b);
        CHECK(ssa_avail(ssa_a) == 0 && ssa_avail(ssa_b) == 0 && ssa_avail(NULL) == 0, "uninitialized accessors report unavailable");
        CHECK(ssa_init(NULL, &svc) == RES_FAIL, "null accessor init fails");
        CHECK(ssa_init(ssa_a, &svc) == RES_OK && ssa_avail(ssa_a) == 1 && ssa_avail(ssa_b) == 0, "Initialize succeeds offline and marks only that accessor available");
        CHECK(ssa_init(ssa_a, &svc) == RES_OK && ssa_init(ssa_b, &svc) == RES_OK && ssa_avail(ssa_a) == 1 && ssa_avail(ssa_b) == 1, "re-init is idempotent and multiple accessors track independently");
        CHECK(ssa_req(ssa_a, ar, uid, 0, "/v1/catalog", post, 0) == 0x70a4u, "Request fails offline with nn::ec::ResultInternetRequestNotAccepted (0x70a4)");
        CHECK(ssa_fini(ssa_a) == RES_OK && ssa_avail(ssa_a) == 0 && ssa_avail(ssa_b) == 1, "Finalize clears only that accessor");
        ssa_dtor(ssa_b);
        CHECK(ssa_avail(ssa_b) == 0, "destructor clears availability");
        CHECK(ssa_init(ssa_a, &svc) == RES_OK && ssa_init(ssa_b, &svc) == RES_OK, "accessors can re-initialize");
        ssa_ctor(ssa_a);
        CHECK(ssa_avail(ssa_a) == 0 && ssa_avail(ssa_b) == 1, "constructor clears stale availability on reused storage");
        CHECK(ssa_init(ssa_a, &svc) == RES_OK, "re-initialize before library finalize");
        ssa_lib_fini();
        CHECK(ssa_avail(ssa_a) == 0 && ssa_avail(ssa_b) == 0, "FinalizeForShopServiceAccessors clears all live accessors");
        ar_ctor(ar); ar_wait(ar);
        CHECK(ar_trywait(ar) == 1, "AsyncResponse::TryWait completes at once");
        expect_ev = g_ec_ar_event; sig_ev = NULL; sig_n = 0;
        CHECK(ar_getev(ar) == g_ec_ar_event && sig_n == 1 && sig_ev == g_ec_ar_event, "AsyncResponse::GetEvent returns signalled host event");
        expect_ev = NULL;
        size_t sz = 99;
        CHECK(ar_getsize(ar, &sz) == 0x190a4u && sz == 0, "AsyncResponse::GetSize zeroes size and returns unattached result 0x190a4");
        CHECK(ar_getsize(ar, NULL) == 0x190a4u && ar_get(ar, buf, sizeof buf) == 0x190a4u, "AsyncResponse::GetSize(NULL) and Get return 0x190a4");
        ar_cancel(ar);
        CHECK(ar_err(ar) == 0, "AsyncResponse::GetErrorCode returns 0");
        ar_fini(ar); ar_dtor(ar);
        CHECK(ssa_a[0] == 0xaa && ssa_b[0] == 0xbb && ar[0] == 0xcc, "guest accessor and response storage bytes stay untouched");
    }
    CHECK(unexpected == 0, "no guest symbol lookup or event binding");
    printf("pctl: %d checks, %d failed\n", checks, fails);
    return fails != 0;
}
