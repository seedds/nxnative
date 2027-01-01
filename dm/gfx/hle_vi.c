// nn::vi (display layer): on a real device, the vi service is used to open the display, create a layer and get the native window handle; the handle is passed to NVN's window builder.
// Host: returns host static objects; when hooking up Metal, the native window corresponds to the front end's CAMetalLayer (front_metal_layer()).
#include "../host/hle.h"
#include "nvn/nvn_mtl.h"
#include <stdarg.h>
#include <stdatomic.h>

static struct { uint32_t magic; } g_display = {0x50534944}, g_layer = {0x5259414c}, g_rec_layer = {0x5259414c};
static struct { uint32_t magic; void *layer; } g_native = {0x4e49574e, 0};

HLE_FORCE("_ZN2nn2vi10InitializeEv", "display service init; the host has no vi service", void, h_vi_Init, void) {}
// The Switch 2 SDKs' variant with low frame rate compensation for a variable refresh rate display: nn::vi::Initialize's work through vi2::InitializeWithVrrLfcEnabled, whose
// VRR hooks ask the graphics system's user session, which the host never opens (Resident Evil 4 v131072, SDK 21.4.3: main+0xb180288 → sdk+0x5d8cf0, a null read in SdkMutexType::Lock).
// The host has no vi service and no VRR display (QueryDisplayVrrSupported below): the same as nn::vi::Initialize
HLE_FORCE("_ZN2nn2vi27InitializeWithVrrLfcEnabledEv", "display service init with VRR low frame rate compensation; the host has no vi service and no VRR", void, h_vi_InitVrrLfc, void) {}
HLE_FORCE("_ZN2nn2vi18OpenDefaultDisplayEPPNS0_7DisplayE", "open default display; the host returns a static object", Result, h_vi_OpenDisp, void **out) {
    *out = &g_display; return RES_OK;
}
// A display returned by ListDisplays can also be opened by name. The SDK's OpenDisplay still reaches the absent vi service even though Initialize is taken over
// (Alien: Isolation, SDK 8.2.0: null read at sdk+0x3b65e4). Share the default display object with OpenDefaultDisplay.
HLE_FORCE("_ZN2nn2vi11OpenDisplayEPPNS0_7DisplayEPKc", "open the named Default display; the host has no vi service", Result, h_vi_OpenNamedDisp, void **out, const char *name) {
    if (!name || strcmp(name, "Default")) return RES_FAIL;
    return h_vi_OpenDisp(out);
}
HLE_FORCE("_ZN2nn2vi11CreateLayerEPPNS0_5LayerEPNS0_7DisplayE", "create layer; the host returns a static object", Result, h_vi_CreateLayer, void **out, void *disp) {
    (void)disp; *out = &g_layer; return RES_OK;
}
// The overload with the layer's size (SDL3's Switch video driver, Absolum: 1920x1080 docked); the SDK's version calls through the vi service object the host never made (SIGSEGV at +0xe4).
// An NVN or Vulkan window's textures decide what is presented; an EGL window surface takes the layer's size (dm/gfx/gl/hle_gl.m: Digimon Story Cyber Sleuth sizes its layer
// itself and draws into the surface at that size)
// The present shows the picture in the layer's shape (nvn_mtl.m present_shape)
void mtl_present_layer(uint32_t w, uint32_t h);
static _Atomic uint32_t g_layer_wh;   // w | h << 16 of the last sized CreateLayer, 0 = none
void dm_vi_layer_size(int *w, int *h) { uint32_t v = g_layer_wh; *w = (int)(v & 0xffff); *h = (int)(v >> 16); }
HLE_FORCE("_ZN2nn2vi11CreateLayerEPPNS0_5LayerEPNS0_7DisplayEii", "create layer of a given size; the host returns a static object", Result, h_vi_CreateLayerWH, void **out, void *disp, int w, int h) {
    (void)disp; LOG("vi::CreateLayer %dx%d", w, h); *out = &g_layer;
    if (w > 0 && h > 0 && w < 0x10000 && h < 0x10000) { g_layer_wh = (uint32_t)w | (uint32_t)h << 16; mtl_present_layer((uint32_t)w, (uint32_t)h); }
    return RES_OK;
}
// SDK 22's overload with a LayerCreationSettings, which its constructor LayerCreationSettings(int w, int h) fills as {w, h, 2} (sdk+0x4526a0 in EA SPORTS FC 27; the SDK's own
// constructor runs). The SDK's CreateLayer goes to am::GetSelfController(), which the host never made (SIGSEGV at the load from it, sdk+0x44ea94)
HLE_FORCE("_ZN2nn2vi11CreateLayerEPPNS0_5LayerEPNS0_7DisplayEPKNS0_21LayerCreationSettingsE", "create layer from creation settings (SDK 22); the host returns a static object",
          Result, h_vi_CreateLayerSettings, void **out, void *disp, const int32_t *settings) {
    return h_vi_CreateLayerWH(out, disp, settings ? settings[0] : 0, settings ? settings[1] : 0);
}
// Recording layer (nn::vi::CreateRecordingLayer, SetRecordingLayerEnabled, SDK 17+ SetRecordingLayerCompositionEnabled): on Horizon OS, a game can create a separate 720p layer
// for system video capture (Everybody 1-2-Switch!, SDK 11.4.2, main+0x656694 -> sdk+0x3cc024). The SDK's versions all call nn::am::GetSelfController(), which the host never made
// (SIGSEGV reading address 0 at sdk+0x3cbbc4 in CreateLayerImpl). Return a distinct static layer whose native window is the host's off-screen window (dm_native_window_offscreen_handle),
// so NVN windows created on it drop their frames without touching the main display, and keep main-layer size, crop and pacing untouched.
HLE_FORCE("_ZN2nn2vi20CreateRecordingLayerEPPNS0_5LayerEPNS0_7DisplayEPKNS0_21LayerCreationSettingsE", "create recording layer; returns an off-screen layer (the host has no system video recording)",
          Result, h_vi_CreateRecordingLayer, void **out, void *disp, const int32_t *settings) {
    (void)disp;
    if (settings) LOG("vi::CreateRecordingLayer %dx%d (off-screen)", settings[0], settings[1]);
    else LOG("vi::CreateRecordingLayer (off-screen)");
    if (out) *out = &g_rec_layer;
    return RES_OK;
}
HLE_FORCE("_ZN2nn2vi24SetRecordingLayerEnabledEb", "toggle recording layer; the host has no system video recording", Result, h_vi_SetRecordingLayerEnabled, unsigned on) {
    (void)on; return RES_OK;
}
HLE_FORCE("_ZN2nn2vi35SetRecordingLayerCompositionEnabledEPNS0_5LayerEb", "toggle recording layer composition; the host has no system video recording", void, h_vi_SetRecordingLayerCompEnabled, void *layer, unsigned on) {
    (void)layer; (void)on;
}
HLE_FORCE("_ZN2nn2vi15GetNativeWindowEPPvPNS0_5LayerE", "native window handle, passed to the NVN window builder; the host returns a static object", Result, h_vi_GetNative, void **out, void *layer) {
    if (out) *out = layer == &g_rec_layer ? dm_native_window_offscreen_handle() : &g_native;
    return RES_OK;
}
// Link's Awakening also crops its layer and tears the display down on exit; the SDK's versions dereference the vi service objects the host never made (SetLayerCrop: SIGSEGV at +0x64).
// The crop is kept for the present: the Vulkan present (hle_vk.m), where Super Mario Galaxy keeps a 1920x1080 swapchain in handheld mode, draws into its top-left 1280x720 and
// crops the layer to that every frame; and the NVN present when the game sets no window crop of its own (nvnWindowSetCrop; present_crop in hle_nvn.c), where Link's Awakening
// draws 1280x720 into its 1920x1080 window textures in handheld mode and crops the layer to that. It only picks texels: the present stretches them to the layer's shape, as the
// Switch's compositor does (nvn_mtl.m present_shape). Logged only when it changes
static _Atomic uint64_t g_crop;   // x | y << 16 | w << 32 | h << 48, 0 = none
void dm_vi_layer_crop(int c[4]) { uint64_t v = g_crop; c[0] = (int)(v & 0xffff); c[1] = (int)(v >> 16 & 0xffff); c[2] = (int)(v >> 32 & 0xffff); c[3] = (int)(v >> 48); }
HLE_FORCE("_ZN2nn2vi12SetLayerCropEPNS0_5LayerEiiii", "layer crop; the host records it and the present crops by it", Result, h_vi_SetCrop, void *layer, int x, int y, int w, int h) {
    if (layer == &g_rec_layer) return RES_OK;
    uint64_t v = x < 0 || y < 0 || w <= 0 || h <= 0 || x > 0xffff || y > 0xffff || w > 0xffff || h > 0xffff ? 0 : (uint64_t)x | (uint64_t)y << 16 | (uint64_t)w << 32 | (uint64_t)h << 48;
    if (atomic_exchange(&g_crop, v) != v) LOG("vi::SetLayerCrop %d,%d %dx%d", x, y, w, h);
    return RES_OK;
}
// Super Mario Odyssey sets its layer's scaling mode; the SDK's version uses the vi service objects the host never made
HLE_FORCE("_ZN2nn2vi19SetLayerScalingModeEPNS0_5LayerENS0_11ScalingModeE", "layer scaling mode; the host present does its own scaling", Result, h_vi_SetScaling, void *layer, int mode) {
    (void)layer; LOG("vi::SetLayerScalingMode %d (ignored)", mode); return RES_OK;
}
// Unreal Engine paces its frames by the layer's frame number (Octopath Traveler 0, main+0x10140e8); the SDK's versions read the Android surface of the vi service the host never made
// (SIGSEGV in android::Surface::getQueuedFrameNumber). The host's frame number is the count of frames the game has presented
uint64_t dm_nvn_frame_count(void);
HLE_FORCE("_ZN2nn2vi20GetLatestFrameNumberEPmPKNS0_5LayerE", "the layer's latest frame number: the frames presented so far", Result, h_vi_FrameNo, uint64_t *out, const void *layer) {
    (void)layer; *out = dm_nvn_frame_count(); return RES_OK;
}
// The layer's frame history: the last 8 frames presented, newest first, each with whether it reached the screen. Unreal Engine 5's Switch RHI tracks its flips by it: its
// "Viewport Thread" (Minecraft Dungeons II main+0x142afb0) waits for each vsync, asks how many entries there are (a null buffer: the SDK answers 8, the history's size), reads them and
// takes the first one shown as the latest flip, which completes the frame-end fences that wait for the swap chain (r.GTSyncType 2). With no history no flip ever came, and the first
// FlushRenderingCommands, which waits for every fence (FFrameEndSync, main+0x15015f0), waited for ever right after the opening movie: the game thread polled its fence each ms, nothing
// was presented again. FrameInfo is 40 bytes, as the SDK's ListFrameHistory (sdk 20.5.15, sdk+0x4510a0) fills it from the compositor's records: status (2 shown with a present
// time, 1 queued and not shown yet), frame number (the numbering of GetLatestFrameNumber), the queue tick and the present tick twice; sorted by frame number, newest first.
// A frame is shown once the present queue has handed it on (nvn_mtl.m g_pq_done); its present time is the drawable's presented time when Metal reports one. Else (headless, before
// the handler runs, or a drawable the Mac never put on screen), when the host pacer drives a vsync grid, it is the first tick of that grid at or after both its present and the end
// of its GPU work, latched once reached so a frame never reverts to queued or shifts its flip tick. A game that times its frames by these flips (Star Fox's throttle,
// docs/reference/frame-rate.md) sees a fixed vsync grid, as on the Switch, instead of its own first-read time. Without a pacer grid (DM_DETCLOCK, display-link pacing, or unpaced
// presents), the time it was first seen handed on stays. A Switch's compositor shows every frame it is handed, in order, so a frame the Mac dropped (presentedTime 0) still counts
// as shown: listed as queued, the newest ones stayed so for ever when the game presented nothing more until their flip came (Orbitals, main+0x1540460: right after both players
// ready up the load stopped presenting, and its FFrameEndSync waited for the flip of a frame Metal had dropped, until Unreal aborted: "GameThread timed out waiting for …")
#define VFH 8
typedef struct { uint64_t frame, ticket, queued_ns, seen_ns, at, grid, tick, vsync_ns; uint8_t queued, enqueued; } vfh_ent;   // at, grid, tick, vsync_ns: present, pacer vsync, one vsync, latched flip (now_ns clock, ns); queued: game thread recorded it; enqueued: nq_worker assigned its physical ticket
static vfh_ent g_vfh[VFH]; static pthread_mutex_t g_vfh_mu = PTHREAD_MUTEX_INITIALIZER;
void mtl_present_progress(uint64_t *queued, uint64_t *done);   // nvn_mtl.m
double mtl_presented_time(uint64_t n);                         // nvn_mtl.m: CACurrentMediaTime seconds (the now_ns clock), 0 not yet, -1 dropped by the system
int mtl_gpu_done(uint64_t f, uint64_t *t1);                    // nvn_mtl.m: 1 the frame's GPU work completed (latest end, now_ns clock), 0 running, -1 no record
void dm_vi_frame_queued(uint64_t frame, uint64_t at, uint64_t grid, uint64_t tick) {   // hle_nvn.c, at each present the game queues: frame = GetLatestFrameNumber's count with it
    pthread_mutex_lock(&g_vfh_mu);
    vfh_ent *e = &g_vfh[frame % VFH];
    uint64_t tk = e->frame == frame && e->enqueued ? e->ticket : 0;
    uint8_t enq = e->frame == frame ? e->enqueued : 0;
    *e = (vfh_ent){frame, tk, guest_ns(), 0, at, grid, tick, 0, 1, enq};
    pthread_mutex_unlock(&g_vfh_mu);
}
void dm_vi_frame_ticket(uint64_t frame, uint64_t ticket) {   // nvn_queue.inc (nq_worker), when mtl_present assigns this frame's physical display ticket (0 if discarded/unsubmitted)
    pthread_mutex_lock(&g_vfh_mu);
    vfh_ent *e = &g_vfh[frame % VFH];
    if (e->frame == frame) { e->ticket = ticket; e->enqueued = 1; }
    else if (e->frame < frame) *e = (vfh_ent){frame, ticket, 0, 0, 0, 0, 0, 0, 0, 1};
    pthread_mutex_unlock(&g_vfh_mu);
}
// The vsync a display would show the frame at (now_ns clock): 1 with it, 0 not yet (its GPU work still running, or that vsync still to come), -1 no pacer grid.
// Once reached, e->vsync_ns latches the flip time so later reads stay monotonic. The frame's GPU work is tagged with the frame count before its present
// (nq_job.frame = dm_nvn_frame_count() when queued), one less than its number here.
static int vfh_vsync(vfh_ent *e, uint64_t hnow, uint64_t *at) {
    if (e->vsync_ns) { *at = e->vsync_ns; return 1; }
    if (!e->grid || !e->tick) return -1;
    uint64_t ready = e->at, end = 0; int g = mtl_gpu_done(e->frame - 1, &end);
    if (!g) return 0;
    if (g > 0 && end > ready) ready = end;
    uint64_t t = ready <= e->grid ? e->grid : e->grid + (ready - e->grid + e->tick - 1) / e->tick * e->tick;
    if (t > hnow) return 0;
    e->vsync_ns = t; *at = t; return 1;
}
static uint64_t vfh_ticks(uint64_t ns) { return dm_sdk_ounce() ? ns / 32 : ns * 12 / 625; }   // as guest_ticks (hle_os.c)
HLE_FORCE("_ZN2nn2vi16ListFrameHistoryEPNS0_9FrameInfoEiPKNS0_5LayerE", "the layer's frame history: the last 8 presents, newest first, shown once the present queue handed them on", int, h_vi_FrameHist, void *out, int n, const void *layer) {
    (void)layer;
    if (!out || n <= 0) return VFH;
    uint64_t q, d; mtl_present_progress(&q, &d); (void)q;
    uint64_t gnow = guest_ns(), hnow = now_ns(), latest = dm_nvn_frame_count();
    int k = 0;
    pthread_mutex_lock(&g_vfh_mu);
    for (uint64_t f = latest; f > 0 && latest - f < VFH && k < n; f--) {
        vfh_ent *e = &g_vfh[f % VFH]; if (e->frame != f || !e->queued) continue;
        uint64_t *o = (uint64_t *)out + 5 * k++, shown = 0;
        int handed = e->enqueued && e->ticket <= d;
        double pt = handed && e->ticket ? mtl_presented_time(e->ticket) : 0;
        if (pt > 0) { uint64_t ago = hnow > (uint64_t)(pt * 1e9) ? hnow - (uint64_t)(pt * 1e9) : 0; shown = gnow > ago ? gnow - ago : 1; }
        else if (handed) {
            uint64_t vs; int v = vfh_vsync(e, hnow, &vs);
            if (v > 0) { uint64_t ago = hnow > vs ? hnow - vs : 0; shown = gnow > ago ? gnow - ago : 1; }
            else if (v < 0) { if (!e->seen_ns) e->seen_ns = gnow; shown = e->seen_ns; }
        }
        o[0] = shown ? 2 : 1; o[1] = f; o[2] = vfh_ticks(e->queued_ns); o[3] = o[4] = shown ? vfh_ticks(shown) : 0;
    }
    pthread_mutex_unlock(&g_vfh_mu);
    static int once; if (k && !once++) LOG("vi::ListFrameHistory: %d of the last %d presents returned (up to frame %llu, the present queue at %llu)", k, VFH, (unsigned long long)latest, (unsigned long long)d);
    return k;
}
// Rhythm Heaven Groove (SDK 21) asks for the built-in panel's identity at start (main+0xa9a4); the SDK's version calls through the vi service object the host never made (SIGSEGV at +0x20).
//   The game reads a u32 kind and, when it is 2 or more, 0x14 more bytes that it hands on; any other answer makes it hand on zeros. The host has no panel: an all-zero identifier, kind 0
HLE_FORCE("_ZN2nn2vi32GetDefaultDisplayPanelIdentifierEPNS0_15PanelIdentifierE", "built-in panel identity; the host has no panel: all zero", Result, h_vi_PanelId, void *out) {
    memset(out, 0, 0x18); return RES_OK;
}
// Switch 2 BufferMaxResolution tiers. Handheld reports 1080p; docked takes DM_DISPLAY_RES (720, 1080, 1440 or 2160), else the largest tier the host display holds (1080p when unknown).
#ifndef DM_TEST_VI_FRONT
__attribute__((weak)) int front_display_pixels(int *w, int *h) { (void)w; (void)h; return 0; }   // front_mac.m, front_ios.m; graphics unit tests have none
#endif
static const int k_buf_max_res[4][2] = {{1280, 720}, {1920, 1080}, {2560, 1440}, {3840, 2160}};
static int display_res_override(void) {   // DM_DISPLAY_RES's tier in k_buf_max_res; -1 for auto, unset or an unknown value
    const char *e = getenv("DM_DISPLAY_RES");
    if (!e || !*e || !strcmp(e, "auto")) return -1;
    static const char *const k_names[4] = {"720", "1080", "1440", "2160"};
    for (int i = 0; i < 4; i++) if (!strcmp(e, k_names[i])) return i;
    static atomic_int bad;
    if (!atomic_exchange(&bad, 1)) LOG("[RED] DM_DISPLAY_RES=%s is not 720, 1080, 1440, 2160 or auto: using display size", e);
    return -1;
}
static uint32_t buf_max_res(int *w, int *h, int *fixed) {
    *w = *h = 0;
    if (fixed) *fixed = 0;
    if (dm_opmode() != 1) return 1;
    int ov = display_res_override();
    if (ov >= 0) { if (fixed) *fixed = 1; return (uint32_t)ov; }
    if (!front_display_pixels(w, h)) return 1;
    if (*w < *h) { int t = *w; *w = *h; *h = t; }
    uint32_t r = 0;
    for (uint32_t i = 1; i < 4; i++) if (*w >= k_buf_max_res[i][0] && *h >= k_buf_max_res[i][1]) r = i;
    return r;
}
// The docked TV's resolution for a Switch 2 game (nn::oe::GetDefaultDisplayResolution, hle_oe.c): the tier QueryDisplayBufferMaxResolution and ListDisplays report. 0 when not docked.
int dm_vi_docked_res(int *w, int *h) {
    if (dm_opmode() != 1) return 0;
    int dw, dh, fixed; uint32_t r = buf_max_res(&dw, &dh, &fixed);
    if (r > 3) return 0;
    if (w) *w = k_buf_max_res[r][0]; if (h) *h = k_buf_max_res[r][1]; return 1;
}
// The Great Ace Attorney Chronicles (SDK 10) lists up to 10 displays before opening the default one (main+0x808f08) and does not read the list. DisplayInfo is 0x60 bytes:
//   name[0x40], bool has a layer limit at +0x40, then u64 layer count limit, largest layer width and height. One display, "Default", as Horizon lists for an application.
// Star Fox sizes its docked window from the largest layer and clamps it to QueryDisplayBufferMaxResolution. Both replies use the same tier for Switch 2.
HLE_FORCE("_ZN2nn2vi12ListDisplaysEPNS0_11DisplayInfoEi", "list the Default display and its largest layer", int, h_vi_ListDisp, void *out, int n) {
    if (n <= 0 || !out) return 0;
    int w, h, fixed = 0;
    uint32_t r = dm_sdk_ounce() ? buf_max_res(&w, &h, &fixed) : 1;
    uint8_t *p = out; memset(p, 0, 0x60); strcpy((char *)p, "Default");
    p[0x40] = 1; uint64_t lim[3] = {1, (uint64_t)k_buf_max_res[r][0], (uint64_t)k_buf_max_res[r][1]}; memcpy(p + 0x48, lim, sizeof lim);
    static atomic_int once;
    if (!atomic_exchange(&once, 1)) LOG("vi::ListDisplays: \"Default\", largest layer %dx%d%s", k_buf_max_res[r][0], k_buf_max_res[r][1], fixed ? " (DM_DISPLAY_RES)" : "");
    return 1;
}
HLE_FORCE("_ZN2nn2vi12DestroyLayerEPNS0_5LayerE", "destroy layer; host static object", void, h_vi_DestroyLayer, void *layer) { (void)layer; }
HLE_FORCE("_ZN2nn2vi12CloseDisplayEPNS0_7DisplayE", "close display; host static object", void, h_vi_CloseDisp, void *disp) { (void)disp; }
HLE_FORCE("_ZN2nn2vi8FinalizeEv", "display service shutdown; the host has no vi service", void, h_vi_Fini, void) {}

// ---------- Switch 2 SDKs: HDR, VRR and extended swap intervals ----------
// The SDK's versions check the display against its own default display object and forward the layer to vi2, whose layer object the host never made (Donkey Kong Bananza: a call
// through null from SetLayerNextHdrContentGamutMetadata, main+0x2036f4). The host has no VRR, and the layer metadata has nothing to apply to: the present's HDR layer takes no
// metadata (nvn_mtl.m, HDR output). HdrOutputFormat 0 is SDR; paper white is the BT.2408 reference, MTL_HDR_PAPER_WHITE nits, read only when HDR is on.
// The SDK's DefaultDisplay::QueryHdrStatus (SDK 22.2.8, sdk+0x5de630) writes the format as a u32, the flag as format == 1 (a format above 1 fails with 0x272) and the peak as a u16 in nits.
// The answer is the present's (mtl_hdr_vi): HDR output (format 1) with DM_HDR=2 (Game's HDR) on a screen with EDR headroom, the peak being the screen's live headroom x the paper
// white, so a game that renders HDR when the display has it takes that path and tone maps to the range the screen has; SDR otherwise, and with DM_HDR=1 (BT.2446, the inverse tone
// map for every game).
// Ocarina of Time queries it every frame and follows a new peak on the same frame. Read at every call, so DM_CTL's env changes DM_HDR while the game runs. With DM_HDR set, the
// answer is logged when it changes, at most once a second (vi_hdr_log, below); with DM_HDR off nothing is logged
typedef struct { pthread_mutex_t mu; uint32_t v[3]; int seen; uint64_t at_ns; unsigned skipped; } vi_hdr_track;
static void vi_hdr_log(vi_hdr_track *t, const uint32_t v[3], const char *what, const char *fmt, ...) __attribute__((format(printf, 4, 5)));
#define VI_HDR_TRACK {PTHREAD_MUTEX_INITIALIZER, {0}, 0, 0, 0}
HLE_FORCE("_ZN2nn2vi21QueryDisplayHdrStatusEPbPNS0_15HdrOutputFormatEPtPKNS0_7DisplayE", "display HDR status: HDR with DM_HDR=2 on a screen with EDR headroom, else SDR", Result, h_vi_HdrStatus,
          uint8_t *on, uint32_t *fmt, uint16_t *peak, const void *disp) {
    (void)disp; static _Atomic uint64_t calls; static vi_hdr_track t = VI_HDR_TRACK;
    uint16_t p; int hdr = mtl_hdr_vi(&p); uint64_t n = ++calls; uint32_t v[3] = {(uint32_t)hdr, p};
    vi_hdr_log(&t, v, "QueryDisplayHdrStatus", "%s, format %d, peak %u nits, call %llu", hdr ? "HDR" : "SDR", hdr, p, (unsigned long long)n);
    if (on) *on = (uint8_t)hdr; if (fmt) *fmt = (uint32_t)hdr; if (peak) *peak = p; return RES_OK; }
HLE_FORCE("_ZN2nn2vi25QueryDisplayHdrPaperWhiteEPtPKNS0_7DisplayE", "display HDR paper white: 203 nits (BT.2408), read when HDR is reported on", Result, h_vi_PaperWhite, uint16_t *nits, const void *disp) {
    (void)disp; if (nits) *nits = MTL_HDR_PAPER_WHITE; return RES_OK; }
// VRR (DM_VRR=1 / auto / force; off by default): answered on the Mac when the window's screen is in a variable-refresh mode of at least 120 Hz (front_screen_variable_refresh && front_screen_max_fps >= 120),
// docked too (the Switch 2 has VRR handheld only); never on iOS (untested). When supported, vi::SetLayerExtendedSwapInterval(layer, 1, fps) paces presentation in place of NVN's present interval (hle_nvn.c).
#ifndef DM_TEST_VI_FRONT
__attribute__((weak)) int nvn_vrr_available(void) { return 0; }   // hle_nvn.c; builds without NVN have no VRR
__attribute__((weak)) void nvn_vrr_set(int fps) { (void)fps; }
__attribute__((weak)) void nvn_ext_swap_ticks_set(unsigned ticks) { (void)ticks; }
#endif
HLE_FORCE("_ZN2nn2vi24QueryDisplayVrrSupportedEPbPKNS0_7DisplayE", "display VRR: supported when DM_VRR is enabled on a >=120 Hz VRR Mac screen (or DM_VRR=force)", Result, h_vi_VrrSupported, uint8_t *on, const void *disp) {
    (void)disp;
    int v = nvn_vrr_available();
    static atomic_int was = -1;
    if (atomic_exchange(&was, v) != v) LOG("vi::QueryDisplayVrrSupported: %s", v ? "yes (DM_VRR)" : "no (fixed refresh rate)");
    if (on) *on = (uint8_t)v;
    return RES_OK; }
HLE_FORCE("_ZN2nn2vi23SetDisplayVrrCapabilityEPNS0_7DisplayEb", "display VRR capability: off clears the extended swap interval rate", Result, h_vi_SetVrr, void *disp, unsigned on) {
    (void)disp; if (!(on & 0xff)) nvn_vrr_set(0);
    return RES_OK; }
// The largest display buffer (vi2 through the SDK, sdk+0x5e10c0, which the host does not serve: Result 0x272 and the output left as the game set it). BufferMaxResolution is
// 0 1280x720, 1 1920x1080, 2 2560x1440, 3 3840x2160 (Fire Emblem Fortune's Weave's own table, main+0x1abc2c0 / +0x1abc050). Fire Emblem Fortune's Weave sets 0 first, so the failed call
// told it 720p: it chose its 1280x720 DLSS network and rendered at 640x360, and the host scaled that to the window.
HLE_FORCE("_ZN2nn2vi31QueryDisplayBufferMaxResolutionEPNS0_19BufferMaxResolutionEPKNS0_7DisplayE", "largest display buffer: the Switch 2's screen handheld, DM_DISPLAY_RES or the host display's docked",
          Result, h_vi_BufMaxRes, uint32_t *out, const void *disp) {
    (void)disp; int w, h, fixed = 0; uint32_t r = buf_max_res(&w, &h, &fixed);
    static atomic_int once;
    if (!atomic_exchange(&once, 1)) {
        if (fixed) LOG("vi::QueryDisplayBufferMaxResolution: %dx%d (docked, DM_DISPLAY_RES)", k_buf_max_res[r][0], k_buf_max_res[r][1]);
        else LOG("vi::QueryDisplayBufferMaxResolution: %dx%d (%s, display %dx%d)", k_buf_max_res[r][0], k_buf_max_res[r][1], dm_opmode() == 1 ? "docked" : "handheld", w, h);
    }
    if (out) *out = r; return RES_OK;
}
// The SDK only accepts its own default display (SDK 20.5.3, sdk+0x55dbd0). Answer for the display OpenDefaultDisplay returns here,
// with the guest's fixed refresh rate in Hz. Cyberpunk 2077 treats a zero as VRR and keeps rebuilding its swap chain when trying to use four active textures.
int nvn_vsync_hz(void);   // hle_nvn.c, shared with GetDisplayVsyncEvent's nominal pacing
HLE_FORCE("_ZN2nn2vi30QueryDisplayCurrentRefreshRateEPNS0_11RefreshRateEPKNS0_7DisplayE", "display refresh rate in Hz from guest vsync", Result, h_vi_RefreshRate,
          uint32_t *out, const void *disp) {
    if (disp != &g_display) return 0x272;
    if (out) *out = (uint32_t)nvn_vsync_hz();
    return RES_OK;
}
// The extended swap interval requests one present every `a` ticks of a `b`-Hz base clock (rate `b / a` fps).
// Donkey Kong Bananza passes (1, fps) for 40..60 fps when VRR is enabled (main+0x2049a8, main+0x2038d0).
// FINAL FANTASY VII REMAKE INTERGRADE passes (syncInterval, 120) — e.g. (4, 120) for 30 fps — alongside nvnWindowSetPresentInterval(4)
// even when VRR and 120 Hz are off (main+0x64d4e0): without converting the 120 Hz base clock to 60 Hz vsyncs, NVN interval 4 paces at 15 fps.
// When VRR is supported, the rate `b / a` paces presentation; for fixed refresh keep the interval in 120 Hz ticks so (1,120) and (2,120) stay distinct
// until the screen rate is known (kept across SetDisplayVrrCapability(false), cleared by ClearLayerExtendedSwapInterval or b <= 60).
HLE_FORCE("_ZN2nn2vi28SetLayerExtendedSwapIntervalEPNS0_5LayerEii", "layer extended swap interval: paces VRR or fixed refresh in 120 Hz ticks", Result, h_vi_ExtSwap,
          void *layer, int a, int b) {
    if (layer == &g_rec_layer) return RES_OK;
    int avail = nvn_vrr_available();
    int vrr_fps = 0;
    if (avail && b > 0 && b <= 120 && (a == 1 || (b > 60 && a > 0 && b / a >= 1))) vrr_fps = b / a;
    unsigned ticks = (a > 0 && b > 60 && b <= 120) ? ((uint64_t)a * 120 + b - 1) / b : 0;
    static atomic_int once;
    if (!vrr_fps && !ticks && !atomic_exchange(&once, 1)) LOG("vi::SetLayerExtendedSwapInterval %d %d: not followed (%s), the NVN swap interval stays", a, b, avail ? "an unknown form" : "VRR off or unsupported on the host");
    nvn_vrr_set(vrr_fps);
    nvn_ext_swap_ticks_set(ticks);
    return RES_OK; }
HLE_FORCE("_ZN2nn2vi30ClearLayerExtendedSwapIntervalEPNS0_5LayerE", "layer extended swap interval cleared: NVN's swap interval paces again", Result, h_vi_ExtSwapClear, void *layer) {
    if (layer == &g_rec_layer) return RES_OK;
    nvn_vrr_set(0); nvn_ext_swap_ticks_set(0); return RES_OK; }
// With DM_HDR set the HDR status answer and the layer HDR metadata setters are logged when their values change (games call them every frame). Each logs at most one line a second, with
// the number of changes left out since its last line; a value that changed while it could not log is logged at the next call after that second. The luminance ranges are (u16 min, u16 max) in nits:
// Ocarina of Time (v131072, main+0x570410) passes min 0 and its standard and extended maximums. The gamut and the tone mapping are enums (u32); the Bezier curve's floats are
// compared by their bits, so a NaN the game passes again is no change
static void vi_hdr_log(vi_hdr_track *t, const uint32_t v[3], const char *what, const char *fmt, ...) {
    if (!mtl_hdr_requested()) return;
    unsigned skipped;
    pthread_mutex_lock(&t->mu);
    uint64_t now = now_ns();   // inside the lock: a time read before it could be older than at_ns, and the difference would wrap
    int changed = !t->seen || memcmp(t->v, v, sizeof t->v), due = !t->at_ns || now - t->at_ns >= 1000000000ull;
    if (changed) { t->seen = 1; memcpy(t->v, v, sizeof t->v); }
    if (!due || (!changed && !t->skipped)) { t->skipped += (unsigned)changed; pthread_mutex_unlock(&t->mu); return; }
    skipped = t->skipped - (changed ? 0 : 1); t->skipped = 0; t->at_ns = now;   // an unchanged call that logs reports the last skipped change itself
    pthread_mutex_unlock(&t->mu);
    char b[160]; va_list ap; va_start(ap, fmt); vsnprintf(b, sizeof b, fmt, ap); va_end(ap);
    if (skipped) LOG("vi::%s: %s (frame %llu; %u changes not logged since the last line)", what, b, (unsigned long long)dm_nvn_frame_count(), skipped);
    else LOG("vi::%s: %s (frame %llu)", what, b, (unsigned long long)dm_nvn_frame_count());
}
HLE_FORCE("_ZN2nn2vi35SetLayerNextHdrContentGamutMetadataEPNS0_5LayerENS0_15HdrContentGamutE", "layer HDR metadata: nothing to apply (the HDR layer takes none); logged with DM_HDR set", Result, h_vi_HdrGamut,
          void *layer, uint32_t g) {
    (void)layer; static vi_hdr_track t = VI_HDR_TRACK; uint32_t v[3] = {g}; vi_hdr_log(&t, v, "SetLayerNextHdrContentGamutMetadata", "gamut %u", g); return RES_OK; }
HLE_FORCE("_ZN2nn2vi39SetLayerNextHdrToSdrToneMappingMetadataEPNS0_5LayerENS0_14HdrToneMappingE", "layer HDR metadata: nothing to apply (the HDR layer takes none); logged with DM_HDR set", Result, h_vi_HdrToneMap,
          void *layer, uint32_t m) {
    (void)layer; static vi_hdr_track t = VI_HDR_TRACK; uint32_t v[3] = {m}; vi_hdr_log(&t, v, "SetLayerNextHdrToSdrToneMappingMetadata", "tone mapping %u", m); return RES_OK; }
HLE_FORCE("_ZN2nn2vi52SetLayerNextHdrExtendedContentLuminanceRangeMetadataEPNS0_5LayerEtt", "layer HDR metadata: nothing to apply (the HDR layer takes none); logged with DM_HDR set", Result, h_vi_HdrExtLum,
          void *layer, uint32_t lo, uint32_t hi) {
    (void)layer; static vi_hdr_track t = VI_HDR_TRACK; uint32_t v[3] = {lo & 0xffff, hi & 0xffff};
    vi_hdr_log(&t, v, "SetLayerNextHdrExtendedContentLuminanceRangeMetadata", "min %u, max %u nits", v[0], v[1]); return RES_OK; }
HLE_FORCE("_ZN2nn2vi52SetLayerNextHdrStandardContentLuminanceRangeMetadataEPNS0_5LayerEtt", "layer HDR metadata: nothing to apply (the HDR layer takes none); logged with DM_HDR set", Result, h_vi_HdrStdLum,
          void *layer, uint32_t lo, uint32_t hi) {
    (void)layer; static vi_hdr_track t = VI_HDR_TRACK; uint32_t v[3] = {lo & 0xffff, hi & 0xffff};
    vi_hdr_log(&t, v, "SetLayerNextHdrStandardContentLuminanceRangeMetadata", "min %u, max %u nits", v[0], v[1]); return RES_OK; }
// The rest of SDK 22's layer HDR metadata calls (the Bezier tone curve and the clears): the SDK forwards them through a table its graphics system fills, which is null on the host, so
// unanswered they call through null (Mario Kart World 1.8.0 sets the curve every frame, by pull request #1116)
HLE_FORCE("_ZN2nn2vi39SetLayerNextHdrAdjustableBezierMetadataEPNS0_5LayerEfff", "layer HDR metadata: nothing to apply (the HDR layer takes none); logged with DM_HDR set", Result, h_vi_HdrBezier,
          void *layer, float a, float b, float c) {
    (void)layer; static vi_hdr_track t = VI_HDR_TRACK; float f[3] = {a, b, c}; uint32_t v[3]; memcpy(v, f, sizeof v);
    vi_hdr_log(&t, v, "SetLayerNextHdrAdjustableBezierMetadata", "%g %g %g", (double)a, (double)b, (double)c); return RES_OK; }
HLE_FORCE("_ZN2nn2vi41ClearLayerNextHdrAdjustableBezierMetadataEPNS0_5LayerE", "layer HDR metadata cleared: nothing to apply", Result, h_vi_HdrBezierClear, void *layer) { (void)layer; return RES_OK; }
HLE_FORCE("_ZN2nn2vi37ClearLayerNextHdrContentGamutMetadataEPNS0_5LayerE", "layer HDR metadata cleared: nothing to apply", Result, h_vi_HdrGamutClear, void *layer) { (void)layer; return RES_OK; }
HLE_FORCE("_ZN2nn2vi41ClearLayerNextHdrToSdrToneMappingMetadataEPNS0_5LayerE", "layer HDR metadata cleared: nothing to apply", Result, h_vi_HdrToneMapClear, void *layer) { (void)layer; return RES_OK; }
