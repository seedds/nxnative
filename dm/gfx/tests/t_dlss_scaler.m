// DLSS's MetalFX scalers outlive the submissions that encoded them (dlss_scaler_for): a Metal 4 command buffer does not retain what is encoded into it, so a scaler dropped before the
// submission completes is freed under its encoders, and the commit crashes (Fast Fusion, at its 8th network: "-[AGXG17XFamilyMLContext executable]: unrecognized selector" in
// -[_MTL4MachineLearningCommandEncoder encodeToCommandQueue:]). A network keeps a scaler for each input box it draws at (dynamic resolution steps between a few), and one going back
// to a kept scaler resets its history. A scaler whose slot another network or size takes, or whose network is finalized (nvnDlssNetworkFinalize), is held until the next fence
// completes; a newcomer past the slots takes the slot used least recently, not slot 0 (the network the game is drawing with). A network is named by the serial
// nvnDlssNetworkInitialize gives it, so one made again in the same memory takes a scaler of its own, with a new history. A bias mask's format is part of the scaler's key (PR #1904):
// a mask makes a scaler with a reactive mask
#include "../nvn/nvn_mtl.m"
uint64_t g_t0_ns;
int dm_guest_as_contains(uintptr_t address) { (void)address; return 0; }
void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }
#include <mach-o/getsect.h>
#include <mach-o/ldsyms.h>
static void *nvn_entry(const char *name) {   // hle_nvn.c's entry points, from the section its NVN_* macros fill
    unsigned long sz; const struct { const char *name; void *fn; } *im = (void *)getsectiondata(&_mh_execute_header, "__DATA", "swnvn", &sz);
    for (unsigned long i = 0; im && i < sz / sizeof *im; i++) if (!strcmp(im[i].name, name)) return im[i].fn;
    return NULL;
}
static int checks, fails;
static void check(int ok, const char *what) { checks++; fails += !ok; printf("%s %s\n", ok ? "ok  " : "FAIL", what); }

static id<MTLTexture> tex(MTLPixelFormat f, NSUInteger w, NSUInteger h) {
    MTLTextureDescriptor *d = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:f width:w height:h mipmapped:NO];
    d.usage = MTLTextureUsageShaderRead | MTLTextureUsageShaderWrite | MTLTextureUsageRenderTarget; d.storageMode = MTLStorageModePrivate;
    return [g_dev newTextureWithDescriptor:d];
}
static int held(id o) { int r = 0; pthread_mutex_lock(&g_deferred_mu); for (NvDeferredRelease *d in g_deferred) r |= d->object == o; pthread_mutex_unlock(&g_deferred_mu); return r; }

int main(void) { @autoreleasepool {
    mtl_init();
    if (![MTLFXTemporalScalerDescriptor supportsMetal4FX:g_dev]) { printf("t_dlss_scaler: no Metal 4 MetalFX on this GPU, skipped\n"); return 0; }
    id<MTLTexture> col = tex(MTLPixelFormatRGBA16Float, 960, 540), dep = tex(MTLPixelFormatDepth32Float, 960, 540), mot = tex(MTLPixelFormatRG16Float, 960, 540);
    id<MTLTexture> out = tex(MTLPixelFormatRGBA16Float, 1920, 1080), out2 = tex(MTLPixelFormatRGBA16Float, 1920, 972);
    enum { N = DLSS_KEEP + 1 };
    p_dlss c[N + 1]; memset(c, 0, sizeof c); for (int i = 1; i <= N; i++) c[i].net = 0x1000 * i;
    id<MTL4FXTemporalScaler> sc[N + 1] = {nil};
    int all = 1;
    for (int i = 1; i < N; i++) { dlss_scaler *e = dlss_scaler_for(&c[i], col, dep, mot, out, nil, 960, 540); sc[i] = e ? e->sc : nil; all &= sc[i] != nil; }
    check(all, "each network takes a scaler while slots are free");
    check(dlss_scaler_for(&c[1], col, dep, mot, out, nil, 960, 540)->sc == sc[1], "the same network and sizes keep their scaler");

    // The game draws with network 1 (used last), then makes one network more than there are slots: the slot of network 2, the one used least recently, is taken
    for (int i = 3; i < N; i++) dlss_scaler_for(&c[i], col, dep, mot, out, nil, 960, 540);
    dlss_scaler_for(&c[1], col, dep, mot, out, nil, 960, 540);
    dlss_scaler *eN = dlss_scaler_for(&c[N], col, dep, mot, out, nil, 960, 540);
    check(eN && eN->sc && dlss_scaler_for(&c[1], col, dep, mot, out, nil, 960, 540)->sc == sc[1], "a network past the slots leaves the network drawn with last its scaler");
    check(held(sc[2]), "the scaler of the network it replaces is held until the submission completes");
    int others = 1; for (int i = 3; i < N; i++) others &= !held(sc[i]);
    check(!held(sc[1]) && others, "the other networks' scalers are not");

    // Dynamic resolution: network 1 steps to new sizes (Fast Fusion's 1920x972 output) and back. The new sizes take a scaler of their own and the first is kept, not
    // dropped; back at the first sizes, the network takes its first scaler again, with a reset (its history is from before the step)
    for (int i = 3; i < N; i++) dlss_scaler_for(&c[i], col, dep, mot, out, nil, 960, 540);   // network N's slot is now the least recently used: the new sizes take it
    dlss_scaler_for(&c[1], col, dep, mot, out, nil, 960, 540)->fresh = 0;
    dlss_scaler *e1 = dlss_scaler_for(&c[1], col, dep, mot, out2, nil, 960, 486);
    id<MTL4FXTemporalScaler> s972 = e1 ? e1->sc : nil;
    check(s972 && s972 != sc[1] && e1->fresh && !held(sc[1]), "new sizes make a new scaler and keep the old one");
    e1->fresh = 0;
    dlss_scaler *b1 = dlss_scaler_for(&c[1], col, dep, mot, out, nil, 960, 540);
    check(b1 && b1->sc == sc[1] && b1->fresh, "back at the first sizes, the first scaler again, with a reset");
    b1->fresh = 0;
    dlss_scaler *s1b = dlss_scaler_for(&c[1], col, dep, mot, out, nil, 960, 540);
    check(s1b == b1 && !s1b->fresh, "staying at the same sizes does not reset again");
    check(dlss_scaler_for(&c[1], col, dep, mot, out2, nil, 960, 486)->sc == s972, "and the second sizes' scaler is kept too");

    // A bias mask (Star Fox's: R8, the input's size): its format is in the scaler's key, so the network takes a scaler made with a reactive mask
    dlss_scaler *em = dlss_scaler_for(&c[3], col, dep, mot, out, tex(MTLPixelFormatR8Unorm, 960, 540), 960, 540);
    check(em && em->sc && em->sc != sc[3] && em->mask && em->fresh, "a bias mask makes a scaler with a reactive mask");

    // Once the fences complete, the held scalers are released
    __weak id<MTL4FXTemporalScaler> w2 = sc[2];
    sc[2] = nil;
    g_done = g_fence + 1; defer_drain();
    check(!held(w2), "a completed fence releases them");
    @autoreleasepool {} check(w2 == nil, "and nothing else keeps them alive");

    // A network made again in the same memory, with the same sizes: another serial, so another scaler, which starts a new history
    void (*b_def)(dlss_builder_t *) = (void (*)(dlss_builder_t *))nvn_entry("nvnDlssNetworkBuilderSetDefaults");
    void (*b_set_m)(dlss_builder_t *, int) = (void (*)(dlss_builder_t *, int))nvn_entry("nvnDlssNetworkBuilderSetMethod");
    int (*b_get_m)(const dlss_builder_t *) = (int (*)(const dlss_builder_t *))nvn_entry("nvnDlssNetworkBuilderGetMethod");
    void (*b_set_f)(dlss_builder_t *, uint32_t) = (void (*)(dlss_builder_t *, uint32_t))nvn_entry("nvnDlssNetworkBuilderSetFlags");
    uint32_t (*b_get_f)(const dlss_builder_t *) = (uint32_t (*)(const dlss_builder_t *))nvn_entry("nvnDlssNetworkBuilderGetFlags");
    int (*net_init)(dlss_net_t *, const dlss_builder_t *) = (int (*)(dlss_net_t *, const dlss_builder_t *))nvn_entry("nvnDlssNetworkInitialize");
    int (*net_resize)(dlss_net_t *, int, int) = (int (*)(dlss_net_t *, int, int))nvn_entry("nvnDlssNetworkResize");
    void (*net_fin)(dlss_net_t *) = (void (*)(dlss_net_t *))nvn_entry("nvnDlssNetworkFinalize");
    if (!b_def || !b_set_m || !b_get_m || !b_set_f || !b_get_f || !net_init || !net_resize || !net_fin) { check(0, "nvnDlssNetworkBuilder / Network entry points exist"); return 1; }
    NVNboolean (*optimal)(const dlss_builder_t *, int *, int *, int *, int *, int *, int *, float *) = (void *)nvn_entry("nvnDlssNetworkBuilderGetOptimalSettings");
    if (!optimal) { check(0, "DLSS optimal settings entry point exists"); return 1; }
    dlss_builder_t query = {.w = 1920, .h = 1080};
    const char *values[] = {"0", "720", "900", "1080", "720x"};
    const int heights[] = {0, 720, 900, 1080, 0};
    for (int i = 0; i < 5; i++) {
        setenv("DM_DLSS_RENDER_HEIGHT", values[i], 1);
        int w, h, lo_w, lo_h, hi_w, hi_h;
        float sharp;
        int y = DM_GAME_DLSS_RENDER_HEIGHT ? heights[i] : 0;
        check(optimal(&query, &w, &h, &lo_w, &lo_h, &hi_w, &hi_h, &sharp) && sharp == 0, "DLSS optimal settings");
        check(w == (y ? y * 16 / 9 : 960) && h == (y ? y : 540), "preferred resolution");
        check(lo_w == (y ? w : 640) && lo_h == (y ? h : 360) && hi_w == 1920 && hi_h == 1080, "input bounds");
    }
    setenv("DM_DLSS_RENDER_HEIGHT", "720", 1);
    int height;
    query.method = 1;
    optimal(&query, NULL, &height, NULL, NULL, NULL, NULL, NULL);
    check(height == 360, "other methods keep their preferred resolution");
    query = (dlss_builder_t){.w = 1536, .h = 864};
    optimal(&query, NULL, NULL, NULL, &height, NULL, NULL, NULL);
    check(height == 288, "other output sizes keep their lower bound");
    unsetenv("DM_DLSS_RENDER_HEIGHT");
    dlss_builder_t qb; b_def(&qb);
    check(b_get_m(&qb) == 0 && b_get_f(&qb) == 0, "nvnDlssNetworkBuilder defaults method and flags to 0");
    b_set_m(&qb, 2); b_set_f(&qb, 0x4au);
    check(b_get_m(&qb) == 2 && b_get_f(&qb) == 0x4au, "nvnDlssNetworkBuilderGetMethod / GetFlags return configured values");
    static uint8_t mem[0x800]; dlss_net_t *n = (dlss_net_t *)mem; const dlss_builder_t b = {.w = 1920, .h = 1080};
    net_init(n, &b); const uint64_t s1 = n->serial; net_init(n, &b); const uint64_t s2 = n->serial;
    check(s1 && s2 && s1 != s2 && n->b.w == 1920, "a network made again in the same memory has a serial of its own");
    net_resize(n, 1536, 864);
    check(n->b.w == 1536 && n->b.h == 864, "nvnDlssNetworkResize updates the network output dimensions");
    net_resize(n, 0, -1);
    check(n->b.w == 1536 && n->b.h == 864, "nvnDlssNetworkResize ignores non-positive dimensions");
    p_dlss ca = {.net = s1}, cb = {.net = s2};
    dlss_scaler *ea = dlss_scaler_for(&ca, col, dep, mot, out, nil, 960, 540); id<MTL4FXTemporalScaler> sa = ea ? ea->sc : nil; if (ea) ea->fresh = 0;
    dlss_scaler *eb = dlss_scaler_for(&cb, col, dep, mot, out, nil, 960, 540);
    check(sa && eb && eb->sc && eb->sc != sa && eb->fresh, "and takes a scaler of its own, which resets its history");

    // Finalizing a network retires all of its cached scalers behind the next fence and frees their slots
    dlss_scaler *eb2 = dlss_scaler_for(&cb, col, dep, mot, out2, nil, 960, 486);
    id<MTL4FXTemporalScaler> sb1 = eb ? eb->sc : nil, sb2 = eb2 ? eb2->sc : nil;
    net_fin(n);
    check(n->serial == 0, "nvnDlssNetworkFinalize clears the network serial");
    dlss_retire_drain();
    int left = 0; for (int i = 0; i < DLSS_KEEP; i++) if (g_dlss[i].net == s2) left++;
    check(left == 0 && held(sb1) && held(sb2), "finalizing a network frees its slots and holds its scalers until completion");
    __weak id<MTL4FXTemporalScaler> wb1 = sb1, wb2 = sb2;
    sb1 = sb2 = nil;
    g_done = g_fence + 1; defer_drain();
    @autoreleasepool {} check(wb1 == nil && wb2 == nil, "completed fence releases the finalized network's scalers");

    // A network can return to a supported input size while keeping the same textures.
    float max_scale = [MTLFXTemporalScalerDescriptor supportedInputContentMaxScaleForDevice:g_dev];
    NSUInteger min_width = (NSUInteger)ceil(out.width / (double)max_scale);
    NSUInteger min_height = (NSUInteger)ceil(out.height / (double)max_scale);
    p_dlss range = {.net = 0x20000};
    check(!dlss_scaler_for(&range, col, dep, mot, out, nil, min_width - 1, min_height), "an unsupported scale uses the fallback even on the first frame");
    dlss_scaler *in_range = dlss_scaler_for(&range, col, dep, mot, out, nil, min_width, min_height);
    check(in_range && in_range->sc, "a supported scale on the same textures still creates a scaler");
    if (in_range) {
        in_range->fresh = 0;
        check(!dlss_scaler_for(&range, col, dep, mot, out, nil, min_width, min_height - 1), "either axis can exceed the scale limit");
        dlss_scaler *resumed = dlss_scaler_for(&range, col, dep, mot, out, nil, min_width, min_height);
        check(resumed == in_range && resumed->fresh, "returning to the supported range reuses the scaler with reset history");
    }

    // Output subrectangle smaller than the backing output texture (Elden Ring handheld: 1536x864 network in 1920x1080 textures):
    // MetalFX must size the scaler and scale-limit checks to ow x oh rather than out.width x out.height.
    id<MTLTexture> big_col = tex(MTLPixelFormatRGBA16Float, 1920, 1080), big_dep = tex(MTLPixelFormatDepth32Float, 1920, 1080),
                   big_mot = tex(MTLPixelFormatRG16Float, 1920, 1080);
    p_dlss sub = {.net = 0x30000, .ow = 1536, .oh = 864, .flags = DLSS_F_MV_LOWRES};
    dlss_scaler *esub = dlss_scaler_for(&sub, big_col, big_dep, big_mot, out, nil, 1024, 576);
    check(esub && esub->sc && esub->sc.outputWidth == 1536 && esub->sc.outputHeight == 864, "sub-output network sizes the scaler to ow x oh inside a larger output texture");
    NSUInteger sub_min_w = (NSUInteger)ceil(1536.0 / (double)max_scale), sub_min_h = (NSUInteger)ceil(864.0 / (double)max_scale);
    dlss_scaler *esub_min = dlss_scaler_for(&sub, big_col, big_dep, big_mot, out, nil, sub_min_w, sub_min_h);
    check(esub_min == esub, "scale limit is checked against ow x oh rather than out.width x out.height");
    check(!dlss_scaler_for(&sub, big_col, big_dep, big_mot, out, nil, 1600, 900), "an input larger than ow x oh falls back cleanly without replacing the scaler");
    dlss_scaler *esub_back = dlss_scaler_for(&sub, big_col, big_dep, big_mot, out, nil, 1024, 576);
    check(esub_back == esub && esub_back->fresh, "returning from a downscale reuses the sub-output scaler with reset history");

    // Device flags getter (NVN2, queried by Unity's Switch 2 DLSS plugin for bit 10) and DLSS raster state resetters
    void (*db_def)(NVNdeviceBuilder *) = (void (*)(NVNdeviceBuilder *))nvn_entry("nvnDeviceBuilderSetDefaults");
    void (*db_set_f)(NVNdeviceBuilder *, int) = (void (*)(NVNdeviceBuilder *, int))nvn_entry("nvnDeviceBuilderSetFlags");
    int (*dev_init)(NVNdevice *, const NVNdeviceBuilder *) = (int (*)(NVNdevice *, const NVNdeviceBuilder *))nvn_entry("nvnDeviceInitialize");
    int (*dev_get_f)(const NVNdevice *) = (int (*)(const NVNdevice *))nvn_entry("nvnDeviceGetFlags");
    void (*dev_fin)(NVNdevice *) = (void (*)(NVNdevice *))nvn_entry("nvnDeviceFinalize");
    void (*cb_dilate)(NVNcommandBuffer *, float) = (void (*)(NVNcommandBuffer *, float))nvn_entry("nvnCommandBufferSetConservativeRasterDilate");
    void (*cb_subpix)(NVNcommandBuffer *, int, int) = (void (*)(NVNcommandBuffer *, int, int))nvn_entry("nvnCommandBufferSetSubpixelPrecisionBias");
    check(db_def && db_set_f && dev_init && dev_get_f && dev_fin && cb_dilate && cb_subpix, "nvnDeviceGetFlags and DLSS raster state resetters exist");
    if (db_def && db_set_f && dev_init && dev_get_f && dev_fin) {
        NVNdeviceBuilder db; NVNdevice dev;
        db_def(&db); db_set_f(&db, 0x400); dev_init(&dev, &db);
        check(dev_get_f(&dev) == 0x400, "nvnDeviceGetFlags returns the flags set on the device builder");
        dev_fin(&dev);
    }
    if (cb_dilate && cb_subpix) {
        cb_dilate(NULL, 0.0f);
        cb_subpix(NULL, 0, 0);
    }

    printf("t_dlss_scaler: %d checks, %s\n", checks, fails ? "FAILED" : "ok");
    return fails != 0;
} }
