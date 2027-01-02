// NVN interface layer: takes over the nvnBootstrapLoader imported by main; the NVN driver in sdk is not executed at all.
// All NVN_NFUNC (743) NVN names return generated thunks (nvn_thunks.S) — uncounted by default (nvn_thunk_fast), or counting (nvn_thunk) when DM_NVN_COUNT=1 or DM_NVN_TSV (without DM_NVN_TSV_CALLS=0) is set — forwarding to the implementations here:
//   - those with semantics (device / memory pools / textures and samplers / queue / window / sync / events / command buffer memory) are implemented per NVN semantics, and the objects are real;
//   - those that only change GPU state and have no CPU-visible result (state objects, bindings, draws, clears...) are recorded as commands and replayed at submit;
//   - the rest (names with no registered implementation) go to nvn_unimpl_entry: reports a failure and prints the name when called.
// GPU address = CPU address (memory pools use the real memory given by the game, also built as zero-copy MTLBuffer). Commands are recorded into the command memory given by the game and replayed at submit into a
// Metal command buffer (nvn_mtl.m): buffer copies / uniform updates go through blit (GPU ordering), event value writes / counters are written after the GPU completes;
// sync object = submit fence value, and waits are released only after the GPU completes.
// Every implementation gets a compile-time signature check against the prototypes in nvn_protos.h (NVNboolean parameters are received as uint32_t, only the low 8 bits are looked at).
// Environment switches: DM_NVN_FRAMES=N prints the call table per frame for the first N frames (default 3); DM_NVN_TSV=path writes the per-frame call table and timing to a TSV (DM_NVN_TSV_CALLS=0 writes timing only); DM_SLOWFRAME=1 writes only the per-frame breakdown of dropped frames to the log; DM_NVN_LOG=1 logs object creation.
#include "../../host/hle.h"
#include "nvn_protos.h"
#include "nvn_count.h"
#include "nvn_tex.h"
#include "../tex/nvn_deswizzle.h"
#include "nvn_mtl.h"
#include "nvn_pace.h"
#include "nvn_fstep.h"
#include "nvn_rt.h"
#include "nvn_raytrace.h"
#include "nvn_timestamp.h"
#include "../../host/front.h"
#include "nvn_dirty.h"
#include "nvn_hmap.h"
#include "nvn_ft_hash.h"
#include <mach/mach_time.h>
#include <CommonCrypto/CommonDigest.h>
#include <CoreFoundation/CoreFoundation.h>
#include <dispatch/dispatch.h>
#include <mach/mach.h>
#include <TargetConditionals.h>
#include <unistd.h>
#include <sys/mman.h>
#include <errno.h>
#if TARGET_OS_OSX
#define DM_MEM_CAP_DEFAULT_GB 24
#else
#define DM_MEM_CAP_DEFAULT_GB 0
#endif
#include <pthread/qos.h>
#include <sys/resource.h>
#include <sys/sysctl.h>
#include <mach/thread_policy.h>
#include <assert.h>
#include <os/lock.h>
#include <stdatomic.h>

// ---------- Slot table, thunks, unimplemented stubs ----------
typedef struct { _Atomic uint64_t cnt; void *fn; } nvn_slot_t;
nvn_slot_t nvn_slot[NVN_NFUNC];                 // The thunk accesses it by i*16; the layout must not change
_Static_assert(sizeof(nvn_slot_t) == 16, "the trampolines are addressed in 16-byte steps");
extern void *nvn_thunk[NVN_NFUNC], *nvn_thunk_fast[NVN_NFUNC];
// Call counts (the counting trampolines, nvn_thunks.S): only when asked for (DM_NVN_COUNT=1, or a non-empty per-frame table DM_NVN_TSV with its call rows: DM_NVN_TSV_CALLS=0 writes only timing), as
// each count is an atomic add on a cache line all recording threads share. Otherwise the game gets the uncounted trampolines and the per-frame call lines are not written
static int nvn_counting(void) {
    static int v = -1;
    if (v < 0) { const char *e = getenv("DM_NVN_COUNT"), *c = getenv("DM_NVN_TSV_CALLS"), *t = getenv("DM_NVN_TSV"); v = (e && atoi(e)) || (t && *t && !(c && !atoi(c))); }
    return v;
}
extern const char *nvn_names[NVN_NFUNC];
extern void nvn_unimpl_entry(void);
extern void nvn_prof_entry(void);
extern void nvn_big_entry(void);
void *nvn_big_real[NVN_NFUNC];            // the real implementation of functions that run on the big host stack (nvn_entry.S nvn_big_entry)
void *nvn_real[NVN_NFUNC];               // DM_NVN_PROF: the real implementation called by the timing wrapper
_Atomic uint64_t nvn_prof_ticks[NVN_NFUNC]; // DM_NVN_PROF: cumulative time of each function (cntvct counts)
static uint8_t g_unimpl_seen[NVN_NFUNC];

uint64_t nvn_unimpl_c(nvn_slot_t *slot, uint64_t x0, uint64_t x1, uint64_t x2) {
    unsigned i = (unsigned)(slot - nvn_slot);
    if (!g_unimpl_seen[i]) {   // a flag, not a count (nvn_slot counts the calls): one byte counted up wrapped at 256, and a function called every few frames printed its "once" line again and again (Super Mario RPG: 15 times in six minutes)
        g_unimpl_seen[i] = 1;
        LOG("[RED] NVN unimplemented function called: %s (x0=%#llx x1=%#llx x2=%#llx)", nvn_names[i], x0, x1, x2);
    }
    return 0;
}

typedef struct { const char *name; void *fn; } nvn_impl;
#define NVN(name, ret, ...)                                                                       \
    static ret h_##name(__VA_ARGS__);                                                             \
    static const NVNT_##name chk_##name __attribute__((unused)) = h_##name;                       \
    DM_REGISTER("swnvn", nvn_impl, e_##name, {#name, (void *)h_##name}); \
    static ret h_##name(__VA_ARGS__)
// Newer interfaces without prototypes: no signature check
#define NVN_NOPROTO(name, ret, ...)                                                               \
    static ret h_##name(__VA_ARGS__);                                                             \
    DM_REGISTER("swnvn", nvn_impl, e_##name, {#name, (void *)h_##name}); \
    static ret h_##name(__VA_ARGS__)

static int g_log;
static pthread_mutex_t g_sub_mu = PTHREAD_MUTEX_INITIALIZER;
static _Atomic uint64_t g_serial;
uint64_t nvn_new_serial(void) { return ++g_serial; }
void nvn_serial_floor(uint64_t s) { uint64_t c = atomic_load(&g_serial); while (c < s && !atomic_compare_exchange_weak(&g_serial, &c, s)) {} }
static unsigned g_nsem;                          // Number of semantic implementations (filled by nvn_init_slots)
#define OLOG(...) do { if (g_log) LOG("[nvn] " __VA_ARGS__); } while (0)

static void nvn_init_slots(void) {
    static int done; if (done) return; done = 1;
    g_log = getenv("DM_NVN_LOG") != NULL;
    unsigned long sz;
    const nvn_impl *im = (const nvn_impl *)getsectiondata(DM_HOST_IMAGE, "__DATA", "swnvn", &sz);
    unsigned nim = im ? (unsigned)(sz / sizeof *im) : 0, hit = 0;
    for (unsigned i = 0; i < NVN_NFUNC; i++) nvn_slot[i].fn = (void *)nvn_unimpl_entry;
    for (unsigned k = 0; k < nim; k++) {
        unsigned i = 0;
        while (i < NVN_NFUNC && strcmp(nvn_names[i], im[k].name)) i++;
        if (i == NVN_NFUNC) die("NVN implementation %s is not in main's name table", im[k].name);
        nvn_slot[i].fn = im[k].fn; hit++;
    }
    g_nsem = hit;
}

static void *nvn_lookup(const char *name) {
    nvn_init_slots();
    for (unsigned i = 0; i < NVN_NFUNC; i++)
        if (!strcmp(nvn_names[i], name)) return nvn_counting() ? nvn_thunk[i] : nvn_thunk_fast[i];
    LOG("[RED] NVN address lookup of an unknown name: %s", name ? name : "(null)");
    return NULL;
}

// nvnBootstrapLoader is imported by main (defined in sdk); after it is forcibly taken over, the NVN driver in sdk is no longer referenced
HLE_FORCE("nvnBootstrapLoader", "the NVN graphics API is replaced wholesale with a host null device (Metal behind it); the SDK's NVN driver does not run",
          void *, h_nvnBootstrapLoader, const char *name) { return nvn_lookup(name); }

// ---------- Boolean parameters: Switch callers do not extend them, only look at the low 8 bits ----------
#define B(x) ((x) & 0xff)

#include "nvn_obj.h"
#include "nvn_queue.h"
#include "nvn_capture.h"   // DM_NVN_CAPTURE hooks

// ---------- Device ----------
NVN(nvnDeviceBuilderSetDefaults, void, NVNdeviceBuilder *b) { memset(b, 0, sizeof(dev_builder_t)); }
NVN(nvnDeviceBuilderSetFlags, void, NVNdeviceBuilder *b, int f) { ((dev_builder_t *)b)->flags = f; }
NVN(nvnDeviceBuilderGetFlags, int, const NVNdeviceBuilder *b) { return (int)((const dev_builder_t *)b)->flags; }
NVN(nvnDeviceInitialize, NVNboolean, NVNdevice *d, const NVNdeviceBuilder *b) {
    dev_t_ *o = (dev_t_ *)d; memset(o, 0, sizeof *o);
    o->magic = MAGIC('D', 'E', 'V', 0); o->flags = ((const dev_builder_t *)b)->flags;
    nvn_timestamp_ns = dm_sdk_ounce();   // NVN2's counter reports record nanoseconds (nvn_timestamp.h)
    o->origin = NVN_WINDOW_ORIGIN_MODE_LOWER_LEFT; mtl_set_origin_lower_left(1);   // NVN's default; every game so far switched to upper-left right away, Link's Awakening keeps it
    mtl_device_reset_depth();   // NVN's default depth mode: near = -w (GL), fresh per-device shader count
    OLOG("DeviceInitialize %p flags=%#x", (void *)d, o->flags);
    return 1;
}
NVN(nvnDeviceFinalize, void, NVNdevice *d) { ((dev_t_ *)d)->magic = 0; }
NVN(nvnDeviceGetProcAddress, PFNNVNGENERICFUNCPTRPROC, const NVNdevice *d, const char *name) {
    (void)d; return (PFNNVNGENERICFUNCPTRPROC)nvn_lookup(name);
}

// Device properties: values measured on Tegra X1 (nnheaders nvn_DeviceConstantsNX.h, obtained by calling nvnDeviceGetInteger item by item on SMO), through 0x5E. 0x5F to 0x68, newer
// than SMO's SDK, are the Switch's own driver's: the NVN linked into a game's sdk answers the items it does not read from the device from a table of constants (SDK 19.3: Metroid Prime 4
// sdk+0x4a3cb0, Pokemon Legends: Z-A sdk+0x4a3820, read statically; items 2 to 0x68, and 0 past them), which agrees with the measured items. 0x5F, separate sampler bindings per stage, is 32:
// Frostpunk sizes its renderer's 32-slot binding table per stage to min(0x5E, 0x5F) and clears that many slots each frame, so a larger answer runs past the table into a crash.
// 0x62 is read from the device (+0xbc, copied at nvnDeviceInitialize from the GPU description the system gives, +0x228: sdk+0x4b7f30, sdk+0x4b34e4), and the table answers 32 for it.
// The table's answer is the X1's: where it and the device both answer (0x2B, 0x2D, 0x38), the table holds the measured values
enum { DEVINFO_RT = -1 };   // g_devinfo2: an item NVN2 reads from the GPU at run time
static const int g_devinfo[] = {
    // API version: 55.15 here, 53 with an SDK-dependent minor for SDK 10 and older (nvn_api below; the profile's device_api overrides): SMBW (SDK 16) requires major == 55 and minor >= 15 (main 0x5a7b48); Super Mario 3D World + Bowser's Fury (SDK 10) requires major == 53 and minor >= 313 (main+0x711c88),
    // and on a mismatch it creates no device and leaves the device pointer null, which crashes in nnMain right after. DM_NVN_API=major.minor overrides
    [0x00] = 55, [0x01] = 15,
    [0x02] = 14, [0x03] = 65536, [0x04] = 256, [0x05] = 8, [0x06] = 16, [0x07] = 4, [0x08] = 16, [0x09] = 32,
    [0x0A] = 16, [0x0B] = 4, [0x0C] = 4, [0x0D] = 4, [0x0E] = 16, [0x0F] = 32, [0x10] = 32, [0x11] = 256, [0x12] = 256,
    [0x13] = 4, [0x14] = 8, [0x15] = 512, [0x16] = 256, [0x17] = 2, [0x18] = 256, [0x19] = 4096, [0x1A] = 131072,
    [0x1B] = 16, [0x1C] = 1536, [0x1D] = 1024, [0x1E] = 64, [0x1F] = 1536, [0x20] = 65535, [0x21] = 65535, [0x22] = 65535,
    [0x23] = 8, [0x24] = 1048576, [0x25] = 4096, [0x26] = 16, [0x27] = 4096, [0x28] = 1, [0x29] = 1, [0x2A] = 1,
    [0x2B] = 262144, [0x2C] = 15, [0x2D] = 2048, [0x2E] = 1, [0x2F] = 1, [0x30] = 14, [0x31] = 5, [0x32] = 1, [0x33] = 8,
    [0x34] = 8, [0x35] = 4, [0x36] = 32, [0x37] = 128, [0x38] = 32, [0x39] = 128, [0x3A] = 65536, [0x3B] = 1, [0x3C] = 4,
    [0x3D] = 16384, [0x3E] = 134217728, [0x3F] = 2048, [0x40] = 16384, [0x41] = 16384, [0x42] = 1, [0x43] = 1, [0x44] = 1,
    [0x45] = 1, [0x46] = 5, [0x47] = 1, [0x48] = 1, [0x49] = 1, [0x4A] = 1, [0x4B] = 1, [0x4C] = 1, [0x4D] = 16,
    [0x4E] = 1024, [0x4F] = 32, [0x50] = 4096, [0x51] = 65536, [0x52] = 65536, [0x53] = 256, [0x54] = 16384,
    [0x55] = 262144, [0x56] = 4096, [0x57] = 1, [0x58] = 4, [0x59] = 2, [0x5A] = 0, [0x5B] = 4096, [0x5C] = 16384,
    [0x5D] = 4096, [0x5E] = 128, [0x5F] = 32, [0x60] = 65535, [0x61] = 1, [0x62] = 32, [0x63] = 256, [0x64] = 16,
    [0x65] = 65535, [0x66] = 65535, [0x67] = 256, [0x68] = 16383,
};
// The Switch 2's values: NVN2 compiled into the game's own sdk answers from constants (Donkey Kong Bananza, sdk 20.5.19: the switch at sdk+0x5d9960 and its table lookup
// sdk+0x5c0a20, read statically; the switch's own constants, among them the versions, are read from the game's sdk at run time, dm_sdk_nvn2_item, and this table has the newest seen, SDK 21.4.4's).
// The item numbers are NVN's: API 231.39 at 0 / 1 and GPU code 201.0-201.20 at 0x2E-0x31 (0xc9 = the version of its shaders' control sections).
// Ampere differs from the X1 in: 32 vertex bindings (the host keeps 16, all its tables hold) and attributes, 1,024 compute threads, an unbounded dispatch width, 16 texture
// levels, 16 KB scratch granularity, 2 KB shader code padding, and items up to 0xA9 (both answer 32 separate sampler bindings). DEVINFO_RT: items NVN2 reads from the device's own GPU
// description at run time (scratch scale factors, L2 size, layers, texture sizes, linear stride alignment, pool page size, …), not knowable from the binary: these take the X1 table's
// value where it has one, and otherwise answer 0 with a red line
static const int g_devinfo2[] = {
    [0x00] = 231, [0x01] = 39, [0x02] = 14, [0x03] = 65536, [0x04] = 256, [0x05] = 8, [0x06] = 16 /* NVN2 32 */, [0x07] = 4, [0x08] = 16, [0x09] = 32, [0x0A] = 16, [0x0B] = 4,
    [0x0C] = 4, [0x0D] = 4, [0x0E] = 32, [0x0F] = 32, [0x10] = 32, [0x11] = 256, [0x12] = 256, [0x13] = 4, [0x14] = 8, [0x15] = 512, [0x16] = 256, [0x17] = DEVINFO_RT,
    [0x18] = DEVINFO_RT, [0x19] = 4096, [0x1A] = 16384, [0x1B] = 16, [0x1C] = 1024, [0x1D] = 1024, [0x1E] = 64, [0x1F] = 1024, [0x20] = 2147483647, [0x21] = 65535, [0x22] = 65535,
    [0x23] = 8, [0x24] = 1048576, [0x25] = 4096, [0x26] = 16, [0x27] = 4096, [0x28] = 1, [0x29] = 1, [0x2A] = 1, [0x2B] = DEVINFO_RT, [0x2C] = 16, [0x2D] = DEVINFO_RT,
    [0x2E] = 201, [0x2F] = 201, [0x30] = 20, [0x31] = 0, [0x32] = 1, [0x33] = 8, [0x34] = 8, [0x35] = 4, [0x36] = 32, [0x37] = DEVINFO_RT, [0x38] = DEVINFO_RT, [0x39] = 128,
    [0x3A] = DEVINFO_RT, [0x3B] = 1, [0x3C] = 4, [0x3D] = DEVINFO_RT, [0x3E] = DEVINFO_RT, [0x3F] = DEVINFO_RT, [0x40] = DEVINFO_RT, [0x41] = DEVINFO_RT, [0x42] = 1, [0x43] = 1,
    [0x44] = 1, [0x45] = 1, [0x46] = 5, [0x47] = 1, [0x48] = 1, [0x49] = 1, [0x4A] = 1, [0x4B] = 1, [0x4C] = 1, [0x4D] = 16, [0x4E] = 2048, [0x4F] = 32, [0x50] = 4096,
    [0x51] = 65536, [0x52] = 65536, [0x53] = 256, [0x54] = 16384, [0x55] = 262144, [0x56] = 4096, [0x57] = 1, [0x58] = 4, [0x59] = 2, [0x5A] = 0, [0x5B] = 4096, [0x5C] = 16384,
    [0x5D] = 4096, [0x5E] = 128, [0x5F] = 32, [0x60] = 65535, [0x61] = 1, [0x62] = DEVINFO_RT, [0x63] = 256, [0x64] = 16, [0x65] = 65535, [0x66] = 65535, [0x67] = 256,
    [0x68] = 1, [0x69] = 16, [0x6A] = 16, [0x6B] = 16, [0x6C] = 1, [0x6D] = 1, [0x6E] = 1, [0x6F] = 256, [0x70] = 0, [0x71] = 16, [0x72] = 8, [0x73] = 16, [0x74] = 32,
    [0x75] = 31, [0x76] = 536870912, [0x77] = 16777216, [0x78] = 16777216, [0x79] = 1073741824, [0x7A] = 32, [0x7B] = 1, [0x7C] = 64, [0x7D] = DEVINFO_RT, [0x7E] = 1,
    [0x7F] = 2147483647, [0x80] = 32, [0x81] = 32, [0x82] = 4194303, [0x83] = 512, [0x84] = 256, [0x85] = 32, [0x86] = 16383, [0x87] = DEVINFO_RT, [0x88] = 8, [0x89] = 0,
    [0x8A] = 0, [0x8B] = 4, [0x8C] = 256, [0x8D] = 16, [0x8E] = 0, [0x8F] = 1, [0x90] = 31, [0x91] = 0, [0x92] = 64, [0x93] = 1, [0x94] = 58368, [0x95] = 24576, [0x96] = 0,
    [0x97] = 256, [0x98] = 262144, [0x99] = DEVINFO_RT, [0x9A] = DEVINFO_RT, [0x9B] = 0, [0x9C] = 201, [0x9D] = 14, [0x9E] = 201, [0x9F] = 20, [0xA0] = 163840, [0xA1] = 8,
    [0xA2] = 4, [0xA3] = 256, [0xA4] = 256, [0xA5] = 4, [0xA6] = 65536, [0xA7] = 201, [0xA8] = 5, [0xA9] = 1,
};
// The NVN API version the game's own driver would report follows its SDK: games check it and create no device on a mismatch. SDK 10 and older are API 53 (Super Mario 3D World 10.4,
// Age of Calamity 9.6, Link's Awakening 8, Odyssey 7.3, Three Houses 6.5); SDK 11 and later take 55.15
__attribute__((weak)) int dm_sdk_major(void) { return -1; }   // loader.c; graphics unit tests have no loader
__attribute__((weak)) int dm_sdk_ounce(void) { return 0; }
__attribute__((weak)) int dm_sdk_nvn1_minor(void) { return -1; }
__attribute__((weak)) int dm_sdk_nvn2_item(unsigned item, int *out) { (void)item; (void)out; return 0; }
__attribute__((weak)) int dm_glslc_gpu_code(int *major, int *minor) { *major = *minor = 0; return 0; }   // hle_glslc.c: the game's own GLSLC's GPU code version
static void nvn_api(int api[2]) {
    if (DM_GAME_NVN_API_MAJOR > 0) {
        api[0] = DM_GAME_NVN_API_MAJOR; api[1] = DM_GAME_NVN_API_MINOR; LOG("[nvn] device API %d.%d (game profile device_api)", api[0], api[1]);
        return;
    }
    // The Switch 2's NVN2 is API 231, and its minor moves with the SDK: the game's sdk holds the answer of its own driver (dm_sdk_nvn2_item). Games require it and create their graphics system
    // only then: Donkey Kong Bananza (SDK 20.5.19) major == 231 and minor >= 30 (main+0x5c61a4), Splatoon Raiders (SDK 21.4.4) minor >= 39 (main+0x31b86b0)
    int m = dm_sdk_major();
    if (dm_sdk_ounce()) { api[0] = 231; if (!dm_sdk_nvn2_item(1, &api[1])) api[1] = g_devinfo2[1]; }
    else if (DM_SDK_OLD(m)) { api[0] = 53; int minor = dm_sdk_nvn1_minor(); api[1] = minor >= 0 ? minor : 313; }
    else { api[0] = g_devinfo[0]; api[1] = g_devinfo[1]; }
    if (m < 0) LOG("[nvn] device API %d.%d (SDK unknown%s)", api[0], api[1], dm_sdk_ounce() ? ", Switch 2" : "");
    else LOG("[nvn] device API %d.%d (SDK %d%s)", api[0], api[1], m, dm_sdk_ounce() ? ", Switch 2" : "");
}
NVN(nvnDeviceGetInteger, void, const NVNdevice *d, NVNdeviceInfo what, int *out) {
    (void)d;
    unsigned w = (unsigned)what;
    // The versions (0 / 1) are answered below for both consoles. 0x67, the alignment of shader code in a memory pool (256 on both): FINAL FANTASY TACTICS - The Ivalice Chronicles (SDK 19)
    // reads it before every program it loads and aligns its copies of the shader's control section and code to it (main+0x49800); the host reads shaders by key, so the value only has to be valid
    const unsigned n1 = sizeof g_devinfo / sizeof *g_devinfo, n2 = sizeof g_devinfo2 / sizeof *g_devinfo2;
    if (dm_sdk_ounce() && w > 1 && w < n2 && g_devinfo2[w] != DEVINFO_RT) {   // the sdk's own constant where its switch has one: the GPU code versions move with the SDK
        *out = g_devinfo2[w]; dm_sdk_nvn2_item(w, out); OLOG("DeviceGetInteger %#x -> %d (NVN2)", w, *out); return;
    }
    if (w >= n1) {   // past the X1's items: one NVN2 reads from the GPU at run time, or unknown
        int rt = dm_sdk_ounce() && w < n2 && g_devinfo2[w] == DEVINFO_RT;
        LOG("[RED] nvnDeviceGetInteger item %#x: %s; returning 0", w, rt ? "NVN2 reads it from the GPU at run time, not known here" : "unknown item");
        *out = 0; return;
    }
    *out = g_devinfo[w];
    // 0x2E / 0x30 describe the GPU code the host can translate, not the linked SDK's driver. Precompiled shaders can come from a newer compiler: ASTRAL CHAIN links SDK 6.4 but its
    // hwfillcolor.vso is 1.15; main+0x9e97d0 rejects the old SDK-based answer 1.14 and initialization unwinds into a null read at main+0x9c0d1c. Our chain translates through 1.16
    // (Bayonetta 3), so advertise that range for every SDK. Retain the floor from a game's own run-time GLSLC (Catherine: Full Body), whose outputs the build also translates.
    if (w == 0x2E || w == 0x30) {
        int gv[2], cur[2] = {1, 16};
        if (dm_glslc_gpu_code(&gv[0], &gv[1]) && (gv[0] > cur[0] || (gv[0] == cur[0] && gv[1] > cur[1]))) { cur[0] = gv[0]; cur[1] = gv[1]; }
        *out = w == 0x2E ? cur[0] : cur[1];
    }
    if (w <= 1) { static int api[2] = {-1, -1}; if (api[0] < 0) { nvn_api(api); const char *e = getenv("DM_NVN_API"); if (e) sscanf(e, "%d.%d", &api[0], &api[1]); } *out = api[w]; }
    OLOG("DeviceGetInteger %#x -> %d", w, *out);
}
NVN(nvnDeviceGetImageHandle, NVNimageHandle, const NVNdevice *d, int id) { (void)d; return (NVNimageHandle)id; }
// NVN2's bindless uniform buffer handle: Ampere's hardware bindless constant buffer descriptor (as NVK's nvk_bindless_cbuf and nvn_mtl.m ucb_handle):
// bits 0..44 = address >> 4, bits 45..63 = (size + 15) >> 4 (clamped to 19 bits). Shaders decode it via (handle & (2^45 - 1)) << 4 (InstEmitAmpere.cs ABindlessConstant);
// returning raw addr shifted every bindless UBO read by 16x and missed gmem (Assassin's Creed Shadows: swapchain composite read 0 for contrast/gamma, rendering solid white).
NVN_NOPROTO(nvnDeviceGetUniformBufferHandle, uint64_t, const NVNdevice *d, NVNbufferAddress addr, size_t size) {
    (void)d;
    static int once; if (!once++) LOG("[nvn] DeviceGetUniformBufferHandle address %#llx size %#zx (first call)", (unsigned long long)addr, size);
    uint64_t s = ((uint64_t)size + 15ull) >> 4;
    return (((uint64_t)addr >> 4) & ((1ull << 45) - 1)) | ((s < (1u << 19) ? s : (1u << 19) - 1) << 45);
}
// Separate texture / sampler handles: value = descriptor index (the sampler index goes in bit 20 and above, consistent with the bit layout of combined handles)
NVN(nvnDeviceGetSeparateTextureHandle, NVNseparateTextureHandle, const NVNdevice *d, int id) { (void)d; return (NVNseparateTextureHandle){(uint64_t)id}; }
NVN(nvnDeviceGetSeparateSamplerHandle, NVNseparateSamplerHandle, const NVNdevice *d, int id) { (void)d; return (NVNseparateSamplerHandle){(uint64_t)id << 20}; }
NVN(nvnDeviceInstallDebugCallback, void, NVNdevice *d, const PFNNVNDEBUGCALLBACKPROC cb, void *data, uint32_t enable) {
    dev_t_ *o = (dev_t_ *)d; o->dbg_cb = B(enable) ? (void *)cb : NULL; o->dbg_data = data;
}
NVN(nvnDeviceSetWindowOriginMode, void, NVNdevice *d, NVNwindowOriginMode m) { ((dev_t_ *)d)->origin = m; mtl_set_origin_lower_left(m == NVN_WINDOW_ORIGIN_MODE_LOWER_LEFT); LOG("[nvn] window origin %s", m ? "upper left (as D3D / Metal)" : "lower left (GL)"); }
NVN(nvnDeviceSetDepthMode, void, NVNdevice *d, NVNdepthMode m) { ((dev_t_ *)d)->depth_mode = m; mtl_set_depth_zero(m != 0); LOG("[nvn] depth mode %s", m ? "near=0 (as D3D / Metal)" : "near=-w (GL)"); }
// Pokémon Sword sets neither mode and reads both, keeping NVN's defaults (lower-left origin, near = -w); the two were red stubs
NVN(nvnDeviceGetWindowOriginMode, NVNwindowOriginMode, const NVNdevice *d) { return ((const dev_t_ *)d)->origin; }
NVN(nvnDeviceGetDepthMode, NVNdepthMode, const NVNdevice *d) { return ((const dev_t_ *)d)->depth_mode; }
// NVN2 getter returning the flags captured at nvnDeviceInitialize (e.g. Unity's Switch 2 DLSS plugin queries bit 10 in Starsand Island)
NVN_NOPROTO(nvnDeviceGetFlags, int, const NVNdevice *d) { return (int)((const dev_t_ *)d)->flags; }
NVN(nvnDeviceFinalizeCommandHandle, void, NVNdevice *d, NVNcommandHandle h) { (void)d; (void)h; }
// A new ID for a debug domain's name, which only the debug groups take (empty implementations here): any distinct nonzero number serves. Sonic Frontiers Definitive Edition calls it once at boot
NVN(nvnDeviceGenerateDebugDomainId, NVNdebugDomainId, const NVNdevice *d, const char *name) { static atomic_int next; (void)d; (void)name; return atomic_fetch_add(&next, 1) + 1; }

// ---------- Memory pools ----------
NVN(nvnMemoryPoolBuilderSetDefaults, void, NVNmemoryPoolBuilder *b) {
    // SetDefaults preserves SetDevice; NVN defaults to CPU_NO_ACCESS | GPU_CACHED.
    pool_builder_t *o = (pool_builder_t *)b; o->mem = NULL; o->size = 0;
    o->flags = NVN_MEMORY_POOL_FLAGS_CPU_NO_ACCESS | NVN_MEMORY_POOL_FLAGS_GPU_CACHED;
}
NVN(nvnMemoryPoolBuilderSetDevice, void, NVNmemoryPoolBuilder *b, NVNdevice *d) { ((pool_builder_t *)b)->dev = d; }
NVN(nvnMemoryPoolBuilderSetStorage, void, NVNmemoryPoolBuilder *b, void *m, size_t n) { ((pool_builder_t *)b)->mem = m; ((pool_builder_t *)b)->size = n; }
NVN(nvnMemoryPoolBuilderSetFlags, void, NVNmemoryPoolBuilder *b, int f) { ((pool_builder_t *)b)->flags = f; }
NVN(nvnMemoryPoolBuilderGetDevice, NVNdevice *, const NVNmemoryPoolBuilder *b) { return ((const pool_builder_t *)b)->dev; }
NVN(nvnMemoryPoolBuilderGetMemory, void *, const NVNmemoryPoolBuilder *b) { return ((const pool_builder_t *)b)->mem; }
NVN(nvnMemoryPoolBuilderGetSize, size_t, const NVNmemoryPoolBuilder *b) { return (size_t)((const pool_builder_t *)b)->size; }
NVN(nvnMemoryPoolBuilderGetFlags, NVNmemoryPoolFlags, const NVNmemoryPoolBuilder *b) { return (NVNmemoryPoolFlags)((const pool_builder_t *)b)->flags; }
static uint8_t *pool_cpu_map(const pool_t *p) {
    // A host address also represents GPU-only storage and virtual GPU ranges.
    // Neither is a CPU mapping in NVN, even after a virtual pool aliases physical pages.
    return (p->flags & (NVN_MEMORY_POOL_FLAGS_CPU_NO_ACCESS | NVN_MEMORY_POOL_FLAGS_VIRTUAL)) ? NULL : p->mem;
}
static uint8_t *vpool_reserve(pool_t *o); static void vpool_release(pool_t *o); static void vpool_taken(const pool_t *o); static void vshadow_drop_phys(const uint8_t *mem, uint64_t size);   // sparse virtual pools, see MapVirtual
static void *grow_pool_table(void *table, size_t *cap, size_t elem_size, size_t initial, const char *name) {
    if (*cap > SIZE_MAX / elem_size / 2) die("%s table capacity overflow", name);
    size_t next = *cap ? 2 * *cap : initial;
    void *grown = realloc(table, next * elem_size);
    if (!grown) die("%s table allocation failed", name);
    *cap = next;
    return grown;
}
// Host-page-aligned re-backing records for misaligned PHYSICAL|CPU_NO_ACCESS pools (kept out of pool_t so pool_t stays 40 bytes for nvn_capture)
typedef struct { uint8_t *mem, *orig; size_t alen; } reback_t;
static reback_t *g_reback; static size_t g_nreback, g_creback; static pthread_mutex_t g_reback_mu = PTHREAD_MUTEX_INITIALIZER;
static void reback_add(uint8_t *mem, uint8_t *orig, size_t alen) {
    pthread_mutex_lock(&g_reback_mu);
    if (g_nreback == g_creback) g_reback = grow_pool_table(g_reback, &g_creback, sizeof *g_reback, 16, "reback");
    g_reback[g_nreback++] = (reback_t){mem, orig, alen};
    pthread_mutex_unlock(&g_reback_mu);
}
static uint8_t *reback_take(const uint8_t *mem, size_t *alen_out) {
    uint8_t *orig = NULL;
    pthread_mutex_lock(&g_reback_mu);
    for (size_t i = 0; i < g_nreback; i++) if (g_reback[i].mem == mem) { orig = g_reback[i].orig; if (alen_out) *alen_out = g_reback[i].alen; g_reback[i] = g_reback[--g_nreback]; break; }
    pthread_mutex_unlock(&g_reback_mu);
    return orig;
}
NVN(nvnMemoryPoolInitialize, NVNboolean, NVNmemoryPool *p, const NVNmemoryPoolBuilder *b) {
    const pool_builder_t *s = (const pool_builder_t *)b; pool_t *o = (pool_t *)p;
    o->magic = MAGIC('P', 'O', 'O', 'L'); o->flags = s->flags; o->mem = s->mem; o->size = s->size; o->vp = NULL; o->vmode = 0; o->asked = 0; o->addr_whole = 0; o->has_buf = 0;
    uint8_t *share_mem = o->mem;
    // Physical pool the CPU cannot access, starting inside a host page (4 KB Switch alignment under a 16 KB host page): back with host-page-aligned storage so vm_remap into sparse virtual pools is zero-copy
    if (o->mem && (o->flags & NVN_MEMORY_POOL_FLAGS_PHYSICAL) && (o->flags & NVN_MEMORY_POOL_FLAGS_CPU_NO_ACCESS)) {
        uint64_t pg = (uint64_t)getpagesize();
        if (((uintptr_t)o->mem) & (pg - 1)) {
            size_t alen = (size_t)((o->size + pg - 1) & ~(pg - 1));
            void *al = mmap(NULL, alen, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
            if (al != MAP_FAILED) { memcpy(al, o->mem, o->size); reback_add(al, o->mem, alen); o->mem = al; }
        }
    }
    if (!o->mem && (o->flags & 0x200)) { uint8_t *vr = vpool_reserve(o); if (vr) o->mem = vr; }   // a virtual pool's own address range until its first mapping decides (see MapVirtual)
    else if (o->mem) { mtl_pool_add_flags(o->mem, o->size, o->flags); nvn_dirty_add_range(o->mem, o->size); }
    if (o->mem && !(o->flags & 0x200)) dm_device_share(share_mem, o->size, 1);   // the GPU maps the storage: the host refuses to unmap it until Finalize, as Horizon does (hle_svc.c)
    if (!o->mem && !(o->flags & 0x200)) LOG("[RED] MemoryPoolInitialize: non-virtual pool has no storage flags=%#x size=%#llx", o->flags, o->size);
    if (getenv("DM_NVN_VLOG")) { LOG("[nvn] MemoryPool %p mem=%p size=%#llx flags=%#x", (void *)p, (void *)o->mem, (unsigned long long)o->size, o->flags); void dm_backtrace(uint64_t fp); dm_backtrace((uint64_t)__builtin_frame_address(0)); }
    OLOG("MemoryPool %p mem=%p size=%#llx flags=%#x", (void *)p, (void *)o->mem, o->size, o->flags);
    return 1;
}
static void fl_add(const uint8_t *a, uint64_t n); static void fl_drop(const uint8_t *a, uint64_t n);   // flushed ranges, see nvn_flushed
static void ft_drop_pool(const void *pool);
NVN(nvnMemoryPoolFinalize, void, NVNmemoryPool *p) {
    // Dead to the replay first (the magic cleared and its IDs marked gone under g_rmu before owner teardown), then torn down: a texture resolving on the submit thread must not find the page table or the storage already gone, nor resurrect a host texture on a finalizing pool
    pool_t *o = (pool_t *)p;
    ft_drop_pool(p);
    o->magic = 0;
    mtl_alias_drop_pool(p);
    if (o->flags & NVN_MEMORY_POOL_FLAGS_VIRTUAL) mtl_vbuf_drop_pool(p);
    else if (o->size >= MTL_BIG_POOL_MIN) mtl_bbuf_drop_pool(p);
    mtl_vtex_drop_pool(p);
    if (o->flags & 0x200 && o->vp) vpool_release(o);
    if (o->mem && !(o->flags & 0x200)) {   // A virtual pool's storage is borrowed from a physical pool; do not unregister it
        vshadow_drop_phys(o->mem, o->size);
        mtl_pkg_hot_drop_mem(o->mem, o->size);
        nvn_dirty_remove_range(o->mem); mtl_pool_del(o->mem); mtl_sp_phys_gone(o->mem, o->size); fl_drop(o->mem, o->size);
        size_t alen = 0; uint8_t *orig = ((o->flags & (NVN_MEMORY_POOL_FLAGS_PHYSICAL | NVN_MEMORY_POOL_FLAGS_CPU_NO_ACCESS)) == (NVN_MEMORY_POOL_FLAGS_PHYSICAL | NVN_MEMORY_POOL_FLAGS_CPU_NO_ACCESS)) ? reback_take(o->mem, &alen) : NULL;
        dm_device_share(orig ? orig : o->mem, o->size, 0);
        if (orig) { mtl_finish(); munmap(o->mem, alen); o->mem = orig; }
    }
}
static void ft_flush(const uint8_t *a, uint64_t n);
NVN(nvnMemoryPoolFlushMappedRange, void, const NVNmemoryPool *p, ptrdiff_t off, size_t n) {   // see ft_add and nvn_flushed
    const pool_t *o = (const pool_t *)p;
    if (!o->mem) return;
    if (!(o->flags & 0x200)) fl_add(o->mem + off, n);
    ft_flush(o->mem + off, n);
}
// A GPU address exists only once the driver has given one: here, by a buffer (nvnBufferInitialize) or by a texture (nvnTextureGetTextureAddress). Raw global memory can reach only what these name (mtl_pool_addressed)
static _Atomic uint64_t g_unaddr_gen;   // bumped when a virtual reservation is munmapped and removed from g_addr, so reused VA space is never skipped by the per-thread cache below
static void pool_mark_addressed(const pool_t *o) {
    if (!(o->flags & NVN_MEMORY_POOL_FLAGS_VIRTUAL)) {
        if (__atomic_load_n(&o->addr_whole, __ATOMIC_ACQUIRE)) return;
        __atomic_store_n(&((pool_t *)o)->asked, 1, __ATOMIC_RELAXED);
        if (o->mem) mtl_pool_addressed(o->mem, o->size);
        __atomic_store_n(&((pool_t *)o)->addr_whole, 1, __ATOMIC_RELEASE);
        return;
    }
    vpool_taken(o); ((pool_t *)o)->asked = 1;
    uint64_t gen = atomic_load_explicit(&g_unaddr_gen, memory_order_relaxed);
    static __thread const uint8_t *last; static __thread uint64_t last_gen;
    if (o->mem && (o->mem != last || gen != last_gen)) { last = o->mem; last_gen = gen; mtl_pool_addressed(o->mem, o->size); }
}
// nvnMemoryPoolGetBufferAddress hands the guest a GPU virtual address for the pool, so raw global memory (gmem_map) may reach it.
// Engines routinely set NVN_MEMORY_POOL_FLAGS_SHADER_CODE on general GPU pools and sub-allocate buffers from GetBufferAddress without
// nvnBufferInitialize (UE 4.27 Persona 3 Reload uses 0xe2 with COMPRESSIBLE; UE 4.26 FF7 Rebirth uses 0x64 CPU_CACHED | GPU_CACHED | SHADER_CODE
// for GI probe volumes and structured buffers read via indexed raw pointers). Dedicated shader-code-only pools (such as Ocarina of Time's 223
// 0x62 pools, 317 MB) are kept out of gmem_map by nvnProgramSetShaders -> mtl_pool_shcode once shader code is placed in them and nothing uses
// them for GPU data.
NVN(nvnMemoryPoolGetBufferAddress, NVNbufferAddress, const NVNmemoryPool *p) {
    const pool_t *o = (const pool_t *)p;
    pool_mark_addressed(o);
    return (NVNbufferAddress)o->mem;
}

// ---------- Descriptor pools ----------
// One ID space per pool. In NVN a texture or sampler ID indexes the pool the command buffer has bound (SetTexturePool / SetSamplerPool), and two pools may use the same IDs. The replay keeps
// one table for each kind, so every live pool gets a distinct base: registrations go to base + ID, and handles take the active pool's base when consumed at execution.
// A game with one pool of each kind is unchanged (base 0).
// Fire Emblem: Three Houses: a 12,544-entry texture pool and a 3,856-entry sampler pool for the scene, and 4,096-entry ones its 2D UI command buffer binds. Both fill IDs from 256 up; the scene's
// default 8×8 white texture overwrote the UI's textures, and the title menu's labels, the name entry and other menus drew as plain bars or not at all. The scene also registers each draw's
// textures into fresh IDs of a ring in its large pool (8,729 and up a few seconds in); with the table's capacity taken from the last pool alone, those all read as empty slots and the screen was black
// Wargroove creates a pair of small pools per texture batch and passes 16 pools during its first campaign scene. Recycling ranges keeps the descriptor tables bounded as batches retire.
// A texture pool may have 2^20 entries (MAX_TEXTURE_POOL_SIZE), as many as the whole table, and a game may have several: Ys X: Nordics makes three, binds one a frame in turn and registers fewer than 500 IDs
// in each. The second and third were refused, and their frames drew with the first pool's textures. So a texture pool that does not fit whole beside the others, or would leave no room for another,
// gets a part range: DPOOL_PART IDs, more as the game registers higher ones, in place while the IDs after the range are free, else in another place. The pool object holds the number of its g_dpool_part
// entry, which has the base and the size of the moment
typedef struct { int base, size, used; } dpool_range;
typedef struct { dpool_range *ranges; size_t count, cap; int next, end; } dpool_table;
enum { DPOOL_IDS = 1 << 20, DPOOL_PART = 4096, DPOOL_PARTS = 64, DPOOL_BASE_PART = 1 << 30, DPOOL_MOVE = -2 };
static dpool_table g_tpb, g_spb;
static struct { _Atomic int base; int size; } g_dpool_part[DPOOL_PARTS];   // size 0: unused. The base of a pool in use changes only under g_sub_mu, so a submission is replayed with one base
static pthread_mutex_t g_dpool_mu = PTHREAD_MUTEX_INITIALIZER;   // the tables and the part ranges; a registration into a part range holds it too, so that a move misses none. After g_sub_mu
static void dpool_add(dpool_table *t, int b, int size) {
    if (t->count == t->cap) t->ranges = grow_pool_table(t->ranges, &t->cap, sizeof *t->ranges, 16, "descriptor pool");
    t->ranges[t->count++] = (dpool_range){.base = b, .size = size, .used = 1};
    if (b + size > t->next) t->next = b + size;
}
static void dpool_set_end(dpool_table *t, int end, int tex) {
    if (end <= t->end) return;
    t->end = end;
    if (tex) mtl_set_tex_pool_n(end); else mtl_set_samp_pool_n(end);
}
// The next five are for part ranges only
static dpool_range *dpool_hit(const dpool_table *t, int b, int size, const dpool_range *but) {   // a range in use, other than but, that holds one of the IDs from b on
    for (size_t i = 0; i < t->count; i++) { dpool_range *r = &t->ranges[i]; if (r != but && r->used && r->base < b + size && b < r->base + r->size) return r; }
    return NULL;
}
static void dpool_drop_free(dpool_table *t, int b, int size) {   // the free ranges among these IDs go
    t->next = 0;
    for (size_t i = 0; i < t->count;) {
        const dpool_range *r = &t->ranges[i];
        if (!r->used && r->base < b + size && b < r->base + r->size) { t->ranges[i] = t->ranges[--t->count]; continue; }
        if (r->base + r->size > t->next) t->next = r->base + r->size;
        i++;
    }
}
static int dpool_find(const dpool_table *t, int size) {   // lowest base with size IDs free; -1: none
    int b = 0;
    for (const dpool_range *r; (r = dpool_hit(t, b, size, NULL));) b = r->base + r->size;
    return b > DPOOL_IDS - size ? -1 : b;
}
static int dpool_place(dpool_table *t, int size) {   // a range at the lowest base with that many IDs free, as g_treg is as long as the highest ID registered; -1: none
    int b = dpool_find(t, size);
    if (b < 0) return -1;
    dpool_drop_free(t, b, size); dpool_add(t, b, size);
    return b;
}
// The host ID of an ID of a pool with a part range, which grows to hold it: to twice its size or more, or if that has no room to just the size it needs. -1: no room. DPOOL_MOVE: the range has to move,
// which takes g_sub_mu (sub_held). Caller holds g_dpool_mu
static int dpool_reach(const dpool_t *p, int id, int sub_held) {
    dpool_table *t = &g_tpb; const int k = p->base & (DPOOL_PARTS - 1), had = g_dpool_part[k].size, least = (id + 256) & ~255;
    int b = g_dpool_part[k].base, size = had;
    while (size <= id) size *= 2;
    for (size = MIN(size, (p->n + 255) & ~255); size > had; size = least) {
        const int here = MIN(size, DPOOL_IDS - b);
        dpool_range *r = dpool_hit(t, b, 1, NULL);
        if (id < here && !(b && b + id >= DPOOL_IDS - 1) && !dpool_hit(t, b, here, r)) { r->size = g_dpool_part[k].size = here; dpool_drop_free(t, b, here); break; }
        if (!sub_held) return DPOOL_MOVE;
        const int to = dpool_find(t, size);
        if (to >= 0 && !(to && to + id >= DPOOL_IDS - 1)) {
            dpool_drop_free(t, to, size); dpool_add(t, to, size);
            mtl_tex_pool_move(b, to, had);
            dpool_hit(t, b, 1, NULL)->used = 0; dpool_drop_free(t, b, had);   // looked up again: dpool_add may have moved the array
            g_dpool_part[k].base = b = to; g_dpool_part[k].size = size;
            dpool_set_end(t, MIN(b + p->n, b ? DPOOL_IDS - 1 : DPOOL_IDS), 1);
            break;
        }
        if (size == least) return -1;
    }
    return b && b + id >= DPOOL_IDS - 1 ? -1 : b + id;   // 0xfffff: see dpool_init
}
static NVNboolean dpool_init(dpool_t *pool, const pool_t *storage, ptrdiff_t off, int n, int tex) {
    // Write an empty pool up front: guest storage is not zeroed, so any refusal path must not leave a stale host base behind
    // (Pokémon FireRed ignored a refused pool and its first registration ID 256 became ID 0x684b6909, growing g_treg past 100 GB).
    *pool = (dpool_t){storage, off, 0, tex ? 0 : ~0};
    // Keep the all-ones texture ID (0xfffff) outside multi-pool ranges because bound_handle clamps overflow to 0xfffff.
    // A single texture pool at base 0 cannot overflow 20 bits, so it accepts the full 2^20 entries that MAX_TEXTURE_POOL_SIZE (0x24) reports.
    const int limit = DPOOL_IDS - 1, max_n = tex ? DPOOL_IDS : limit;
    if (n <= 0 || n > max_n) {
        LOG("[RED] %s pool of %d entries refused", tex ? "texture" : "sampler", n);
        return 0;
    }
    int size = (n + 255) & ~255, b = -1, part = -1;
    dpool_table *t = tex ? &g_tpb : &g_spb;
    pthread_mutex_lock(&g_dpool_mu);
    if (!tex || n <= limit - DPOOL_PART) {
        size_t i = 0;
        while (i < t->count && (t->ranges[i].used || t->ranges[i].size < size ||
                                (t->ranges[i].base && n > limit - t->ranges[i].base))) i++;
        if (i < t->count) { b = t->ranges[i].base; t->ranges[i].used = 1; }
        else if (n <= limit - t->next) { b = t->next; dpool_add(t, b, size); }
    }
    if (b < 0 && tex) {
        for (part = DPOOL_PARTS - 1; part >= 0 && g_dpool_part[part].size; part--) {}
        if (part >= 0 && (b = dpool_place(t, MIN(size, DPOOL_PART))) >= 0) {
            g_dpool_part[part].size = MIN(size, DPOOL_PART); g_dpool_part[part].base = b;
        }
    }
    if (b < 0) {
        pthread_mutex_unlock(&g_dpool_mu);
        LOG("[RED] %s descriptor table has no range for %d entries", tex ? "texture" : "sampler", n);
        return 0;
    }
    dpool_set_end(t, MIN(b + n, b ? limit : DPOOL_IDS), tex);
    *pool = (dpool_t){storage, off, n, part >= 0 ? DPOOL_BASE_PART | part : tex ? b : ~b};
    pthread_mutex_unlock(&g_dpool_mu);
    OLOG("%s pool n=%d, host base=%d%s", tex ? "texture" : "sampler", n, b, part >= 0 ? ", part range" : "");
    return 1;
}
int nvn_dpool_base(const void *pool, int tex) {   // bound pools at replay, and their original base in captures
    int base = pool ? ((const dpool_t *)pool)->base : 0;
    if (tex && base >= 0 && base & DPOOL_BASE_PART) return g_dpool_part[base & (DPOOL_PARTS - 1)].base;
    return tex ? (base >= 0 ? base : 0) : (base < 0 ? ~base : 0);
}
static int dpool_slot(const void *pool, int id, int tex) {
    const dpool_t *p = (const dpool_t *)pool;
    if (!p || !p->n || id < 0 || id >= p->n) {
        static _Atomic int once[2];
        if (!atomic_fetch_add(&once[tex != 0], 1))
            LOG("[RED] %s ID %d registered into %s (pool size %d): dropped",
                tex ? "texture" : "sampler", id, !p || !p->n ? "a refused pool" : "an out-of-range slot", p ? p->n : 0);
        return -1;
    }
    return nvn_dpool_base(p, tex) + id;
}
static int dpool_is_part(const dpool_t *p) { return p && p->n && p->base >= 0 && p->base & DPOOL_BASE_PART; }
static void dpool_reg_tex(const void *pool, int id, const tex_t *t, const view_t *v, void (*reg)(int, const tex_t *, const view_t *)) {
    int slot = dpool_slot(pool, id, 1); if (slot < 0) return;
    if (!dpool_is_part(pool)) { reg(slot, t, v); return; }
    for (int sub_held = 0;; sub_held = 1) {
        if (sub_held) dm_host_mutex_lock(&g_sub_mu);
        dm_host_mutex_lock(&g_dpool_mu);
        slot = dpool_reach(pool, id, sub_held);
        if (slot >= 0) reg(slot, t, v);
        pthread_mutex_unlock(&g_dpool_mu);
        if (sub_held) pthread_mutex_unlock(&g_sub_mu);
        if (slot != DPOOL_MOVE) break;
    }
    static _Atomic int once;
    if (slot < 0 && !atomic_fetch_add(&once, 1)) LOG("[RED] texture descriptor table has no room for ID %d of a pool of %d entries: dropped", id, ((const dpool_t *)pool)->n);
}
static void dpool_finalize(dpool_t *pool, int tex) {
    if (!pool->n) return;
    dpool_table *t = tex ? &g_tpb : &g_spb;
    const int b = nvn_dpool_base(pool, tex), part = tex && dpool_is_part(pool), k = pool->base & (DPOOL_PARTS - 1);
    pthread_mutex_lock(&g_dpool_mu);
    const int n = part ? g_dpool_part[k].size : pool->n;   // the IDs past a part range are other pools'
    pthread_mutex_unlock(&g_dpool_mu);
    // NVN requires the game to finish using the pool before finalizing it. Retire its registrations before the range can be reused.
    if (tex) mtl_unreg_tex_range(b, n); else mtl_unreg_samp_range(b, n);
    pool->n = 0;
    pool->base = tex ? 0 : ~0;
    pthread_mutex_lock(&g_dpool_mu);
    for (size_t i = 0; i < t->count; i++) if (t->ranges[i].base == b) { t->ranges[i].used = 0; break; }
    if (part) { dpool_drop_free(t, b, n); g_dpool_part[k].size = 0; }
    pthread_mutex_unlock(&g_dpool_mu);
}
// Pool selection is queue state at execution (nvn_mtl.m state_op), inherited by command lists that bind no pool of their own.
NVN(nvnTexturePoolInitialize, NVNboolean, NVNtexturePool *tp, const NVNmemoryPool *p, ptrdiff_t off, int n) {
    return dpool_init((dpool_t *)tp, (const pool_t *)p, off, n, 1);
}
NVN(nvnTexturePoolFinalize, void, NVNtexturePool *tp) { dpool_finalize((dpool_t *)tp, 1); }
NVN(nvnTexturePoolRegisterTexture, void, const NVNtexturePool *tp, int id, const NVNtexture *t, const NVNtextureView *v) {
    dpool_reg_tex(tp, id, (const tex_t *)t, (const view_t *)v, mtl_reg_tex);
}
// Image descriptors live in the same pool index space as texture descriptors, and image handles are pool indices (nvnDeviceGetImageHandle; BindImages below), so an image
// registers into the same table. Hyrule Warriors: Age of Calamity registers the images its compute shaders write in the first battle (earlier games registered only textures)
NVN(nvnTexturePoolRegisterImage, void, const NVNtexturePool *tp, int id, const NVNtexture *t, const NVNtextureView *v) {
    dpool_reg_tex(tp, id, (const tex_t *)t, (const view_t *)v, mtl_reg_image);
}
NVN(nvnSamplerPoolInitialize, NVNboolean, NVNsamplerPool *sp, const NVNmemoryPool *p, ptrdiff_t off, int n) {
    return dpool_init((dpool_t *)sp, (const pool_t *)p, off, n, 0);
}
NVN(nvnSamplerPoolFinalize, void, NVNsamplerPool *sp) { dpool_finalize((dpool_t *)sp, 0); }
NVN(nvnSamplerPoolRegisterSampler, void, const NVNsamplerPool *sp, int id, const NVNsampler *s) {
    int slot = dpool_slot(sp, id, 0);
    if (slot >= 0) mtl_reg_samp(slot, &((const samp_t *)s)->p);
}
// straight from a builder, without a sampler object (FINAL FANTASY TACTICS - The Ivalice Chronicles registers its samplers this way)
NVN(nvnSamplerPoolRegisterSamplerBuilder, void, const NVNsamplerPool *sp, int id, const NVNsamplerBuilder *b) {
    int slot = dpool_slot(sp, id, 0);
    if (slot >= 0) mtl_reg_samp(slot, &((const samp_builder_t *)b)->p);
}
// Unreal Engine reads a descriptor pool's size back at device setup (Octopath Traveler 0)
NVN(nvnTexturePoolGetMemoryPool, const NVNmemoryPool *, const NVNtexturePool *tp) { return (const NVNmemoryPool *)((const dpool_t *)tp)->pool; }
NVN(nvnTexturePoolGetMemoryOffset, ptrdiff_t, const NVNtexturePool *tp) { return (ptrdiff_t)((const dpool_t *)tp)->off; }
NVN(nvnTexturePoolGetSize, int, const NVNtexturePool *tp) { return ((const dpool_t *)tp)->n; }
NVN(nvnSamplerPoolGetMemoryPool, const NVNmemoryPool *, const NVNsamplerPool *sp) { return (const NVNmemoryPool *)((const dpool_t *)sp)->pool; }
NVN(nvnSamplerPoolGetMemoryOffset, ptrdiff_t, const NVNsamplerPool *sp) { return (ptrdiff_t)((const dpool_t *)sp)->off; }
NVN(nvnSamplerPoolGetSize, int, const NVNsamplerPool *sp) { return ((const dpool_t *)sp)->n; }

// ---------- Textures ----------
#define TB(b) ((tex_builder_t *)(b))
NVN(nvnTextureBuilderSetDefaults, void, NVNtextureBuilder *b) {
    NVNdevice *dev = TB(b)->dev; memset(b, 0, sizeof(tex_builder_t)); TB(b)->dev = dev;
    TB(b)->d.target = NVN_TEXTURE_TARGET_2D; TB(b)->d.levels = 1;   // dimensions remain unset (zero)
}
NVN(nvnTextureBuilderSetDevice, void, NVNtextureBuilder *b, NVNdevice *d) { TB(b)->dev = d; }
NVN(nvnTextureBuilderGetDevice, NVNdevice *, const NVNtextureBuilder *b) { return ((const tex_builder_t *)b)->dev; }
NVN(nvnTextureBuilderSetFlags, void, NVNtextureBuilder *b, int f) { TB(b)->d.flags = f; }
NVN(nvnTextureBuilderSetTarget, void, NVNtextureBuilder *b, NVNtextureTarget t) { TB(b)->d.target = t; }
NVN(nvnTextureBuilderSetWidth, void, NVNtextureBuilder *b, int v) { TB(b)->d.width = v; }
NVN(nvnTextureBuilderSetHeight, void, NVNtextureBuilder *b, int v) { TB(b)->d.height = v; }
NVN(nvnTextureBuilderSetDepth, void, NVNtextureBuilder *b, int v) { TB(b)->d.depth = v; }
NVN(nvnTextureBuilderSetSize1D, void, NVNtextureBuilder *b, int w) { TB(b)->d.width = w; TB(b)->d.height = TB(b)->d.depth = 1; }
NVN(nvnTextureBuilderSetLevels, void, NVNtextureBuilder *b, int v) { TB(b)->d.levels = v; }
NVN(nvnTextureBuilderSetFormat, void, NVNtextureBuilder *b, NVNformat f) { TB(b)->d.format = f; }
NVN(nvnTextureBuilderSetGLTextureName, void, NVNtextureBuilder *b, uint32_t name) { TB(b)->gl_name = name; }
NVN(nvnTextureBuilderGetGLTextureName, uint32_t, const NVNtextureBuilder *b) { return ((const tex_builder_t *)b)->gl_name; }
NVN(nvnTextureBuilderSetSamples, void, NVNtextureBuilder *b, int s) { TB(b)->d.samples = s; }
NVN(nvnTextureBuilderSetStride, void, NVNtextureBuilder *b, ptrdiff_t s) { TB(b)->d.stride = (uint32_t)s; }
NVN(nvnTextureBuilderSetStorage, void, NVNtextureBuilder *b, NVNmemoryPool *p, ptrdiff_t off) { TB(b)->pool = (pool_t *)p; TB(b)->off = off; }
NVN(nvnTextureBuilderSetPackagedTextureLayout, void, NVNtextureBuilder *b, const NVNpackagedTextureLayout *l) {
    TB(b)->has_layout = l != NULL; if (l) memcpy(TB(b)->layout, l->layout, 8);
    TB(b)->d.pkg_layout = l ? (l->layout[0] | (l->layout[1] & 0xf) << 8) + 1 : 0;
}
NVN(nvnTextureBuilderGetFlags, NVNtextureFlags, const NVNtextureBuilder *b) { return (NVNtextureFlags)((const tex_builder_t *)b)->d.flags; }
static uint64_t g_layout_logged;
static void log_layout(const tex_builder_t *b, const nvn_texlayout *L) {
    if (b->has_layout && g_layout_logged++ < 16)
        LOG("[nvn] packaged texture %ux%ux%u levels %u format %#x target %d layout bytes %02x%02x%02x%02x%02x%02x%02x%02x → block height log2=%u width alignment log2=%u size %#llx",
            b->d.width, b->d.height, b->d.depth, b->d.levels, b->d.format, b->d.target, b->layout[0], b->layout[1], b->layout[2],
            b->layout[3], b->layout[4], b->layout[5], b->layout[6], b->layout[7], L->tileH, b->layout[1] & 0xf, L->size);
}
NVN(nvnTextureBuilderGetStorageSize, size_t, const NVNtextureBuilder *b) {
    nvn_texlayout L; nvn_tex_layout(&((const tex_builder_t *)b)->d, &L);
    if (!L.bpb) LOG("[RED] TextureBuilderGetStorageSize unknown format %#x", ((const tex_builder_t *)b)->d.format);
    log_layout((const tex_builder_t *)b, &L);
    return L.size;
}
NVN(nvnTextureBuilderGetStorageAlignment, size_t, const NVNtextureBuilder *b) {
    nvn_texlayout L; nvn_tex_layout(&((const tex_builder_t *)b)->d, &L); return L.align;
}
// The tiled levels of a sparse texture and its tile size (nvn_tex_sparse_tiles). OCTOPATH TRAVELER (Unreal Engine 4 on SDK 3.5.1) sizes a sparse texture's mip tail as storage(all
// levels) − storage(numTiledLevels levels) and allocates it from its heap at boot (main+0x1f1a688); unimplemented, the count was stack garbage and it asked for the whole 1.75 GB texture twice
static void sparse_layout(const nvn_texdesc *d, NVNtextureSparseTileLayout *o) {
    uint32_t tw, th, td; memset(o, 0, sizeof *o);
    o->numTiledLevels = nvn_tex_sparse_tiles(d, &tw, &th, &td); o->tileWidth = (int)tw; o->tileHeight = (int)th; o->tileDepth = (int)td;
}
NVN(nvnTextureBuilderGetSparseTileLayout, void, const NVNtextureBuilder *b, NVNtextureSparseTileLayout *o) { sparse_layout(&((const tex_builder_t *)b)->d, o); }
#define TX(t) ((tex_t *)(t))
#define CTX(t) ((const tex_t *)(t))
// Textures the CPU fills in place (DM_NVN_FLUSH_UPLOAD / DM_NVN_DIRTY_UPLOAD, both on by default):
// Games stream textures straight into CPU-visible memory pools without SetPackagedTextureLayout or WriteTexels — publishing via nvnMemoryPoolFlushMappedRange
// (Tears of the Kingdom TexToGo, Age of Calamity movies) or with no NVN flush at all (CPU_UNCACHED pools, native os::FlushDataCache, or coherent writes: TOTK ASTC
// arrays and BC4 roughness atlas, Ocarina of Time terrain tiles, FFT, GAAC, Yoshi's Crafted World, RE Engine UI, Kirby Air Riders). Eligible textures are registered
// in g_ft, indexed by serial (g_ft_by_ser) and 256 KB address cell (g_ft_cells / g_ft_large / g_ft_nospan). When DM_NVN_DIRTY_UPLOAD is enabled, their storage pages
// are write-protected at registration and nvn_ft_poll inspects only entries overlapping host pages reported by nvn_dirty_log_take (falling back to a bounded scan on
// ring overflow). Shared edge pages written repeatedly by neighboring CPU data without changing the texture's own bytes (FT_HOT_EDGE_THRESH
// consecutive neighbor-only faults) are demoted to writable hash-checked edge slices (g_ft_hot) to eliminate fault storms on mixed pools, and GPU-owned textures with
// interior whole pages (MTL_REWRITE_GPU_NOW) watch only their interior pages.
enum {
    FT_CELL_SHIFT = 18,
    FT_LARGE_BYTES = 16u << 20,
    FT_POLL_BYTES = 128u << 20,
    FT_HOT_POLL_BYTES = 64u << 10,
    FT_HOT_EDGE_THRESH = 2,
};
typedef struct {
    const uint8_t *mem;
    uint64_t size;
    tex_t t;
    uint64_t stamp;
    const void *span;
    uint64_t edge_h[2];
    uint64_t poll_mark;
    uint32_t all_pos;
    uint32_t aux_pos;
    uint32_t hot_pos;
    uint32_t pend_pos;
    uint8_t edged;
    uint8_t edge_skips[2];
    uint8_t hot_edge;
    uint8_t interior_only;
    uint8_t aux_kind;   // 0 = cell-indexed, 1 = g_ft_large, 2 = g_ft_nospan
} flush_tex;
typedef struct { flush_tex **items; uint32_t n, cap; } ft_cell;
static flush_tex **g_ft; static size_t g_nft, g_cft;
static flush_tex **g_ft_large; static size_t g_nft_large, g_cft_large;
static flush_tex **g_ft_nospan; static size_t g_nft_nospan, g_cft_nospan;
static flush_tex **g_ft_hot; static size_t g_nft_hot, g_cft_hot;
static flush_tex **g_ft_pend; static size_t g_nft_pend, g_cft_pend;
static nvn_hmap g_ft_by_ser = {.klen = 8}, g_ft_cells = {.klen = 8};
static _Atomic size_t g_ft_n, g_ft_hot_n, g_ft_pend_n;
static pthread_mutex_t g_ft_mu = PTHREAD_MUTEX_INITIALIZER;
// Serializes nvn_ft_poll / ft_flush / nvn_ft_written's out-of-lock rewrite pass with nvnMemoryPoolFinalize (ft_drop_pool), so a pass never reads freed pool memory or resurrects g_cpu_pools after finalize. Lock order: g_ft_poll_mu → g_ft_mu / g_smu
static pthread_mutex_t g_ft_poll_mu = PTHREAD_MUTEX_INITIALIZER;
static int flush_upload_on(void) {
    static int v = -1;
    if (__builtin_expect(v < 0, 0)) {
        const char *e = getenv("DM_NVN_FLUSH_UPLOAD");
        v = !(e && !strcmp(e, "0"));
    }
    return v;
}
static int dirty_upload_on(void) {
    static int v = -1;
    if (__builtin_expect(v < 0, 0)) {
        const char *e = getenv("DM_NVN_DIRTY_UPLOAD");
        v = !(e && !strcmp(e, "0"));
    }
    return v;
}
static uintptr_t ft_page_size(void) {
    static uintptr_t pg;
    if (__builtin_expect(!pg, 0)) pg = (uintptr_t)getpagesize();
    return pg;
}
// Writes beside a registered texture. The tracker marks whole host pages (16 KB) dirty, and a texture's storage need not start or end on one: its first and last pages
// are shared with whatever lies beside it, as for the packaged textures' re-uploads (pkg_edges_clean in nvn_mtl.m). The Great Ace Attorney Chronicles keeps its window textures and render
// targets in its 1000 MB CPU_CACHED pool at 0x200 past a page, beside textures it fills from the CPU (ser=262, 256x256, shares the first window texture's last page): every 1920x1080 one,
// no page wholly inside it written, came out CPU-written at the first poll, and the present thread then re-uploaded a window texture from its storage ([RED] "up_begin called on thread
// 'nvn-present'", abort about a second into boot). So hashes of the texture's bytes in its edge pages are kept at the stamp, and a texture whose only written pages are its edges, with
// those bytes unchanged, is stamped and protected again instead of taken as written. The edges are the whole storage when it lies within two pages (no page wholly inside).
static void ft_edge_ranges(const uint8_t *mem, uint64_t size, uintptr_t r[2][2], uintptr_t *ia, uintptr_t *ie) {   // as pkg_edge_ranges
    uintptr_t pg = ft_page_size(), a = (uintptr_t)mem, e = a + size;
    *ia = (a + pg - 1) & ~(pg - 1); *ie = e & ~(pg - 1);
    if (*ie <= *ia) { r[0][0] = a; r[0][1] = e; r[1][0] = r[1][1] = 0; *ia = *ie = 0; return; }
    r[0][0] = a; r[0][1] = *ia; r[1][0] = *ie; r[1][1] = e;
}
static uint64_t ft_hash(uintptr_t lo, uintptr_t hi) { return nvn_ft_hash((const uint8_t *)lo, hi - lo); }   // nvn_ft_hash.h: eight chains, as a hot edge is hashed at every submission
static void ft_prot_span(const flush_tex *f, uintptr_t *plo, uintptr_t *phi) {
    uintptr_t r[2][2], ia, ie;
    ft_edge_ranges(f->mem, f->size, r, &ia, &ie);
    if (f->interior_only) { *plo = ia; *phi = ie; return; }
    if (ie <= ia) {
        if (f->hot_edge & 1u) { *plo = *phi = 0; return; }
        *plo = (uintptr_t)f->mem; *phi = *plo + f->size; return;
    }
    uintptr_t a = (uintptr_t)f->mem, e = a + f->size;
    *plo = (f->hot_edge & 1u) ? ia : a;
    *phi = (f->hot_edge & 2u) ? ie : e;
}
static void ft_edges_take(flush_tex *f) {   // right after the stamp and the protection: read after them, then dropped if a write reached them meanwhile
    uintptr_t r[2][2], ia, ie; ft_edge_ranges(f->mem, f->size, r, &ia, &ie);
    for (int i = 0; i < 2; i++) f->edge_h[i] = r[i][1] > r[i][0] ? ft_hash(r[i][0], r[i][1]) : 0;
    uintptr_t plo, phi; ft_prot_span(f, &plo, &phi);
    f->edged = (phi <= plo) || !nvn_dirty_since_span(f->span, (const void *)plo, phi - plo, f->stamp);
}
static void ft_vec_push(flush_tex ***vec, size_t *n, size_t *cap, flush_tex *f, uint32_t *pos_out) {
    if (*n == *cap) {
        size_t next = *cap ? *cap * 2 : 64;
        flush_tex **grown = realloc(*vec, next * sizeof **vec);
        if (!grown) die("flush_tex index allocation failed");
        *vec = grown; *cap = next;
    }
    *pos_out = (uint32_t)*n;
    (*vec)[(*n)++] = f;
}
static void ft_hot_add(flush_tex *f) {   // g_ft_mu held
    if (f->hot_pos != UINT32_MAX) return;
    ft_vec_push(&g_ft_hot, &g_nft_hot, &g_cft_hot, f, &f->hot_pos);
    atomic_store_explicit(&g_ft_hot_n, g_nft_hot, memory_order_release);
}
static void ft_hot_del(flush_tex *f) {   // g_ft_mu held
    if (f->hot_pos == UINT32_MAX) return;
    uint32_t p = f->hot_pos;
    flush_tex *last = g_ft_hot[--g_nft_hot];
    if (p < g_nft_hot) { g_ft_hot[p] = last; last->hot_pos = p; }
    f->hot_pos = UINT32_MAX;
    atomic_store_explicit(&g_ft_hot_n, g_nft_hot, memory_order_release);
}
static void ft_pend_add(flush_tex *f) {   // g_ft_mu held: deferred while an overlapping GPU write is still queued or in flight
    if (f->pend_pos != UINT32_MAX) return;
    ft_vec_push(&g_ft_pend, &g_nft_pend, &g_cft_pend, f, &f->pend_pos);
    atomic_store_explicit(&g_ft_pend_n, g_nft_pend, memory_order_release);
}
static void ft_pend_del(flush_tex *f) {   // g_ft_mu held
    if (f->pend_pos == UINT32_MAX) return;
    uint32_t p = f->pend_pos;
    flush_tex *last = g_ft_pend[--g_nft_pend];
    if (p < g_nft_pend) { g_ft_pend[p] = last; last->pend_pos = p; }
    f->pend_pos = UINT32_MAX;
    atomic_store_explicit(&g_ft_pend_n, g_nft_pend, memory_order_release);
}
static void ft_cell_add(uint64_t cell, flush_tex *f) {   // g_ft_mu held
    ft_cell *c = nvn_hm_get(&g_ft_cells, &cell);
    if (!c) {
        c = calloc(1, sizeof *c);
        if (!c) die("flush_tex cell allocation failed");
        nvn_hm_put(&g_ft_cells, &cell, c);
    }
    if (c->n == c->cap) {
        uint32_t next = c->cap ? c->cap * 2 : 8;
        flush_tex **grown = realloc(c->items, next * sizeof *c->items);
        if (!grown) die("flush_tex cell item allocation failed");
        c->items = grown; c->cap = next;
    }
    c->items[c->n++] = f;
}
static void ft_cell_del(uint64_t cell, flush_tex *f) {   // g_ft_mu held
    ft_cell *c = nvn_hm_get(&g_ft_cells, &cell);
    if (!c) return;
    for (uint32_t i = 0; i < c->n; i++) {
        if (c->items[i] != f) continue;
        c->items[i] = c->items[--c->n];
        if (!c->n) { nvn_hm_del(&g_ft_cells, &cell); free(c->items); free(c); }
        return;
    }
}
static void ft_insert_locked(flush_tex *f) {   // g_ft_mu held
    f->hot_pos = UINT32_MAX;
    f->pend_pos = UINT32_MAX;
    f->aux_pos = UINT32_MAX;
    ft_vec_push(&g_ft, &g_nft, &g_cft, f, &f->all_pos);
    nvn_hm_put(&g_ft_by_ser, &f->t.serial, f);
    if (!f->span) {
        f->aux_kind = 2;
        ft_vec_push(&g_ft_nospan, &g_nft_nospan, &g_cft_nospan, f, &f->aux_pos);
    } else if (f->size > FT_LARGE_BYTES) {
        f->aux_kind = 1;
        ft_vec_push(&g_ft_large, &g_nft_large, &g_cft_large, f, &f->aux_pos);
    } else {
        f->aux_kind = 0;
        uint64_t c0 = (uint64_t)((uintptr_t)f->mem >> FT_CELL_SHIFT);
        uint64_t c1 = (uint64_t)(((uintptr_t)f->mem + f->size - 1) >> FT_CELL_SHIFT);
        for (uint64_t cell = c0; cell <= c1; cell++) ft_cell_add(cell, f);
    }
    atomic_store_explicit(&g_ft_n, g_nft, memory_order_release);
}
static void ft_remove_locked(flush_tex *f) {   // g_ft_mu held
    nvn_hm_del(&g_ft_by_ser, &f->t.serial);
    ft_hot_del(f);
    ft_pend_del(f);
    if (f->aux_kind == 2) {
        uint32_t p = f->aux_pos;
        flush_tex *last = g_ft_nospan[--g_nft_nospan];
        if (p < g_nft_nospan) { g_ft_nospan[p] = last; last->aux_pos = p; }
    } else if (f->aux_kind == 1) {
        uint32_t p = f->aux_pos;
        flush_tex *last = g_ft_large[--g_nft_large];
        if (p < g_nft_large) { g_ft_large[p] = last; last->aux_pos = p; }
    } else {
        uint64_t c0 = (uint64_t)((uintptr_t)f->mem >> FT_CELL_SHIFT);
        uint64_t c1 = (uint64_t)(((uintptr_t)f->mem + f->size - 1) >> FT_CELL_SHIFT);
        for (uint64_t cell = c0; cell <= c1; cell++) ft_cell_del(cell, f);
    }
    uint32_t p = f->all_pos;
    flush_tex *last = g_ft[--g_nft];
    if (p < g_nft) { g_ft[p] = last; last->all_pos = p; }
    atomic_store_explicit(&g_ft_n, g_nft, memory_order_release);
    free(f);
}
static int ft_hot_changed(const flush_tex *f, uint64_t *bytes_out) {
    if (!f->hot_edge || !f->edged || f->interior_only) return 0;
    uintptr_t r[2][2], ia, ie;
    ft_edge_ranges(f->mem, f->size, r, &ia, &ie);
    for (int i = 0; i < 2; i++) {
        if (!(f->hot_edge & (1u << i)) || r[i][1] <= r[i][0]) continue;
        if (bytes_out) *bytes_out += (uint64_t)(r[i][1] - r[i][0]);
        if (ft_hash(r[i][0], r[i][1]) != f->edge_h[i]) return 1;
    }
    return 0;
}
static uint64_t g_ft_edge_skips;
static int ft_written(flush_tex *f) {   // g_ft_mu held: the CPU wrote the texture's bytes since its stamp. Only its edge pages written, with its bytes there unchanged: stamped again (or demoted to g_ft_hot), 0
    if (ft_hot_changed(f, NULL)) return 1;
    uintptr_t plo, phi;
    ft_prot_span(f, &plo, &phi);
    if (phi <= plo || !nvn_dirty_since_span(f->span, (const void *)plo, phi - plo, f->stamp)) return 0;
    if (f->interior_only || !f->edged) return 1;
    uintptr_t r[2][2], ia, ie; ft_edge_ranges(f->mem, f->size, r, &ia, &ie);
    if (ie > ia && nvn_dirty_since_span(f->span, (const void *)ia, ie - ia, f->stamp)) return 1;
    int d[2] = {0, 0};
    for (int i = 0; i < 2; i++)
        if (!(f->hot_edge & (1u << i)) && r[i][1] > r[i][0] &&
            nvn_dirty_since_span(f->span, (const void *)r[i][0], r[i][1] - r[i][0], f->stamp)) d[i] = 1;
    for (int i = 0; i < 2; i++) if (r[i][1] > r[i][0] && ft_hash(r[i][0], r[i][1]) != f->edge_h[i]) return 1;
    // Never skip edge pages or advance f->stamp while a queued or in-flight GPU write overlaps f's storage:
    // ft_hash would read pre-copy bytes and permanently drop the GPU write.
    if (mtl_gpu_write_pending_range((uint64_t)(uintptr_t)f->mem, f->size)) return 1;
    for (int i = 0; i < 2; i++) {
        if (d[i] && ++f->edge_skips[i] >= FT_HOT_EDGE_THRESH) {
            f->hot_edge |= (uint8_t)(1u << i);
            ft_hot_add(f);
        }
    }
    ft_prot_span(f, &plo, &phi);
    uint64_t st = nvn_dirty_now();
    if (phi > plo) nvn_dirty_protect((const void *)plo, phi - plo);   // take the stamp, protect, then read: a later write is seen at the next check
    if (ie > ia && nvn_dirty_since_span(f->span, (const void *)ia, ie - ia, f->stamp)) return 1;
    for (int i = 0; i < 2; i++) if (r[i][1] > r[i][0] && ft_hash(r[i][0], r[i][1]) != f->edge_h[i]) return 1;
    f->stamp = st;
    if (++g_ft_edge_skips <= 4) LOG("[nvn] registered texture: only the pages it shares with other data were written, its bytes there unchanged: not taken as written (ser=%llu %ux%u format %#x, %llu so far)",
                                    (unsigned long long)f->t.serial, f->t.d.width, f->t.d.height, f->t.d.format, (unsigned long long)g_ft_edge_skips);
    return 0;
}
static void ft_add(const tex_t *t) {
    // Buffer textures are views onto the pool buffer the GPU reads directly (tex_mtl in nvn_mtl.m); an upload would push Age of Calamity's 1,048,576-texel R32F one through tex_desc, past Metal's 2D limit
    // COMPRESSIBLE is a memory-compression hint, not a data format: a game that sets it on every texture it creates (SD GUNDAM G GENERATION CROSS RAYS,
    // SDK 9.4.1) still writes plain texels, so those textures must be registered too or the CPU writes that follow stay invisible (its tutorial overlay's
    // background never appeared). A CPU_NO_ACCESS pool keeps the exclusion: there the compression tags may really be there.
    // A sparse pool's addresses are no memory the CPU writes or flushes, and no range nvn_dirty tracks, so they read as dirty at once. What the CPU wrote into the physical pages behind one is seen through the page table instead (tex_from_storage, sparse_look).
    int du = dirty_upload_on();
    if ((!flush_upload_on() && !du) || !t->mem || !t->L.size || !t->pool || t->pool->vp || t->has_layout || t->d.target == NVN_TEXTURE_TARGET_BUFFER ||
        t->d.samples > 1 || (t->pool->flags & NVN_MEMORY_POOL_FLAGS_CPU_NO_ACCESS) ||
        (t->d.format >= 0x31 && t->d.format <= 0x36) ||
        (t->d.flags & (NVN_TEXTURE_FLAGS_LINEAR | NVN_TEXTURE_FLAGS_LINEAR_RENDER_TARGET | NVN_TEXTURE_FLAGS_DISPLAY | NVN_TEXTURE_FLAGS_VIDEO_DECODE))) return;
    // An uncompressed IMAGE texture is registered too: the CPU may fill one that is only sampled. Whether the GPU owns it is asked when its pages were written (mtl_tex_cpu_rewritten).
    flush_tex *f = calloc(1, sizeof *f);
    if (!f) die("flush_tex allocation failed");
    f->mem = t->mem; f->size = t->L.size; f->t = *t; f->stamp = nvn_dirty_now();
    if (du) nvn_dirty_protect(t->mem, t->L.size);   // see nvn_ft_written
    f->span = nvn_dirty_span(t->mem, t->L.size);
    if (du) ft_edges_take(f);
    pthread_mutex_lock(&g_ft_mu);
    ft_insert_locked(f);
    pthread_mutex_unlock(&g_ft_mu);
}
static void ft_del(uint64_t serial) {
    if ((!flush_upload_on() && !dirty_upload_on()) || !serial || !atomic_load_explicit(&g_ft_n, memory_order_acquire)) return;
    pthread_mutex_lock(&g_ft_mu);
    flush_tex *f = nvn_hm_get(&g_ft_by_ser, &serial);
    if (f) ft_remove_locked(f);
    pthread_mutex_unlock(&g_ft_mu);
}
// A memory pool's Finalize ends every texture made on its storage, whether or not its texture objects have been finalized yet: drop them from g_ft before the pool's dirty range and
// backing memory go, so nvn_ft_poll / ft_flush / nvn_ft_written never reads unmapped pages (ft_hash / mem_any) or hands a dangling t->pool to mtl_tex_cpu_rewritten / mtl_tex_cpu_flushed
static void ft_drop_pool(const void *pool) {
    if ((!flush_upload_on() && !dirty_upload_on()) || !pool || !atomic_load_explicit(&g_ft_n, memory_order_acquire)) return;
    pthread_mutex_lock(&g_ft_poll_mu);
    pthread_mutex_lock(&g_ft_mu);
    for (size_t i = g_nft; i-- > 0;)
        if (g_ft[i]->t.pool == pool) ft_remove_locked(g_ft[i]);
    pthread_mutex_unlock(&g_ft_mu);
    pthread_mutex_unlock(&g_ft_poll_mu);
}
static void ft_apply_rewrite_locked(flush_tex *f, int how, uint64_t st) {   // g_ft_mu held
    if (how == MTL_REWRITE_PENDING) {
        ft_pend_add(f);
        return;
    }
    if (how == MTL_REWRITE_GPU_NOW || how == MTL_REWRITE_ZERO) {
        ft_pend_del(f);
        if (how == MTL_REWRITE_GPU_NOW) {
            uintptr_t r[2][2], ia, ie;
            ft_edge_ranges(f->mem, f->size, r, &ia, &ie);
            if (ie > ia) { f->interior_only = 1; ft_hot_del(f); }
        }
        f->stamp = st;
        if (!f->interior_only) ft_edges_take(f);
    } else {
        ft_remove_locked(f);
    }
}
// First-use dirty check (tex_mtl_resolve / mtl_read_texels): a registered texture written by the CPU since registration without a flush is classified through mtl_tex_cpu_rewritten
// so GPU-owned storage (gws_owned) and unresolved all-zero writes stay GPU textures while real CPU writes upload cleanly.
int nvn_ft_written(const tex_t *t) {
    if (!dirty_upload_on() || !t->serial || !atomic_load_explicit(&g_ft_n, memory_order_acquire)) return 0;
    pthread_mutex_lock(&g_ft_mu);
    flush_tex *f = nvn_hm_get(&g_ft_by_ser, &t->serial);
    int hit = f && ft_written(f);
    pthread_mutex_unlock(&g_ft_mu);
    if (!hit) return 0;
    pthread_mutex_lock(&g_ft_poll_mu);
    pthread_mutex_lock(&g_ft_mu);
    f = nvn_hm_get(&g_ft_by_ser, &t->serial);
    tex_t snap = {0};
    uintptr_t plo = 0, phi = 0;
    int still = f && ft_written(f);
    if (still) { snap = f->t; ft_prot_span(f, &plo, &phi); }
    pthread_mutex_unlock(&g_ft_mu);
    if (!still) { pthread_mutex_unlock(&g_ft_poll_mu); return 0; }
    uint64_t st = nvn_dirty_now();
    if (phi > plo) nvn_dirty_protect((const void *)plo, phi - plo);
    int how = mtl_tex_cpu_rewritten(&snap);
    if (how == MTL_REWRITE_PENDING) {
        mtl_gpu_write_wait_tex(&snap);
        st = nvn_dirty_now();
        if (phi > plo) nvn_dirty_protect((const void *)plo, phi - plo);
        how = mtl_tex_cpu_rewritten(&snap);
    }
    pthread_mutex_lock(&g_ft_mu);
    f = nvn_hm_get(&g_ft_by_ser, &t->serial);
    if (f) ft_apply_rewrite_locked(f, how, st);
    pthread_mutex_unlock(&g_ft_mu);
    pthread_mutex_unlock(&g_ft_poll_mu);
    return how == MTL_REWRITE_UPLOADED;
}
int nvn_ft_tracked(uint64_t serial) {   // registered and not resolved yet: its storage holds whatever the CPU has written, and the GPU's writes (nvn_mtl.m gsb_store)
    if ((!flush_upload_on() && !dirty_upload_on()) || !serial || !atomic_load_explicit(&g_ft_n, memory_order_acquire)) return 0;
    pthread_mutex_lock(&g_ft_mu);
    int r = nvn_hm_get(&g_ft_by_ser, &serial) != NULL;
    pthread_mutex_unlock(&g_ft_mu);
    return r;
}
static int ft_pg_cmp(const void *a, const void *b) {
    uintptr_t x = *(const uintptr_t *)a, y = *(const uintptr_t *)b;
    return (x > y) - (x < y);
}
typedef struct { tex_t t; uintptr_t plo, phi; int how; } ft_poll_hit;
static void ft_poll_hit_push(ft_poll_hit **hit, size_t *nhit, size_t *chit, const flush_tex *f) {
    if (*nhit == *chit) {
        size_t next = *chit ? *chit * 2 : 64;
        ft_poll_hit *grown = realloc(*hit, next * sizeof **hit);
        if (!grown) die("nvn_ft_poll allocation failed");
        *hit = grown; *chit = next;
    }
    (*hit)[*nhit].t = f->t;
    ft_prot_span(f, &(*hit)[*nhit].plo, &(*hit)[*nhit].phi);
    (*nhit)++;
}
// Later writes (DM_NVN_DIRTY_UPLOAD): once per submission, inspect registered textures whose pages appeared in the dirty-page log ring (or whose demoted hot edge slice changed),
// falling back to a bounded FT_POLL_BYTES scan on ring overflow.
void nvn_ft_poll(void) {
    if (!dirty_upload_on() || !atomic_load_explicit(&g_ft_n, memory_order_acquire)) return;
    static uint64_t checked_dirty, dlog_cur, poll_seq;
    static size_t full_cur, full_left, hot_cur;
    uint64_t dirty = nvn_dirty_now(), log_now = nvn_dirty_log_now();
    int need_dirty = dirty != checked_dirty || log_now != dlog_cur || full_left != 0;
    int need_hot = atomic_load_explicit(&g_ft_hot_n, memory_order_acquire) != 0;
    int need_pend = atomic_load_explicit(&g_ft_pend_n, memory_order_acquire) != 0;
    if (!need_dirty && !need_hot && !need_pend) return;
    static ft_poll_hit *hit; static size_t chit; size_t nhit = 0;
    enum { FT_DLOG_BATCH = 512 };
    uintptr_t pgs[FT_DLOG_BATCH];
    int npg = 0, full = 0;
    if (need_dirty) {
        checked_dirty = dirty;
        npg = nvn_dirty_log_take(&dlog_cur, pgs, FT_DLOG_BATCH);
        if (npg < 0) full = 1;
    }
    int u = 0;
    if (!full && npg > 0) {
        if (npg > 1) qsort(pgs, (size_t)npg, sizeof pgs[0], ft_pg_cmp);
        for (int k = 0; k < npg; k++) if (!u || pgs[k] != pgs[u - 1]) pgs[u++] = pgs[k];
    }
    uint64_t seq = ++poll_seq;
    pthread_mutex_lock(&g_ft_mu);
    // 0. Re-check entries deferred while a GPU write overlapped their storage once that write has landed.
    if (g_nft_pend) {
        for (size_t i = 0; i < g_nft_pend; ) {
            flush_tex *f = g_ft_pend[i];
            if (mtl_gpu_write_pending_range((uint64_t)(uintptr_t)f->mem, f->size)) { i++; continue; }
            ft_pend_del(f);
            if (f->poll_mark == seq) continue;
            f->poll_mark = seq;
            if (ft_written(f)) ft_poll_hit_push(&hit, &nhit, &chit, f);
        }
    }
    // 1. Bounded hash check of demoted hot shared edge slices (zero faults, zero mprotect).
    if (g_nft_hot) {
        size_t todo = g_nft_hot;
        uint64_t hbytes = 0;
        while (todo && hbytes < FT_HOT_POLL_BYTES) {
            if (hot_cur >= g_nft_hot) hot_cur = 0;
            flush_tex *f = g_ft_hot[hot_cur++];
            todo--;
            if (ft_hot_changed(f, &hbytes)) {
                f->poll_mark = seq;
                ft_poll_hit_push(&hit, &nhit, &chit, f);
            }
        }
    }
    // 2. Dirty-page ring pass (always process newly dirtied pages even while finishing a prior overflow fallback scan; poll_mark deduplicates).
    if (full) full_left = g_nft;
    if (full_left > g_nft) full_left = g_nft;
    if (!full && need_dirty) {
        for (size_t i = 0; i < g_nft_nospan; i++) {
            flush_tex *f = g_ft_nospan[i];
            if (f->poll_mark == seq) continue;
            f->poll_mark = seq;
            if (ft_written(f)) ft_poll_hit_push(&hit, &nhit, &chit, f);
        }
        if (u > 0) {
            uintptr_t host_pg = ft_page_size();
            for (size_t i = 0; i < g_nft_large; i++) {
                flush_tex *f = g_ft_large[i];
                if (f->poll_mark == seq) continue;
                uintptr_t lo = (uintptr_t)f->mem, hi = lo + f->size;
                int a = 0, b = u;
                while (a < b) { int m = (a + b) / 2; if (pgs[m] + host_pg <= lo) a = m + 1; else b = m; }
                if (a >= u || pgs[a] >= hi) continue;
                f->poll_mark = seq;
                if (ft_written(f)) ft_poll_hit_push(&hit, &nhit, &chit, f);
            }
            for (int p0 = 0; p0 < u; ) {
                uint64_t cell = (uint64_t)(pgs[p0] >> FT_CELL_SHIFT);
                int p1 = p0 + 1;
                while (p1 < u && (uint64_t)(pgs[p1] >> FT_CELL_SHIFT) == cell) p1++;
                ft_cell *c = nvn_hm_get(&g_ft_cells, &cell);
                if (c) {
                    for (uint32_t j = 0; j < c->n; j++) {
                        flush_tex *f = c->items[j];
                        if (f->poll_mark == seq) continue;
                        uintptr_t lo = (uintptr_t)f->mem, hi = lo + f->size;
                        int ov = 0;
                        for (int k = p0; k < p1; k++) if (pgs[k] < hi && pgs[k] + host_pg > lo) { ov = 1; break; }
                        if (!ov) continue;
                        f->poll_mark = seq;
                        if (ft_written(f)) ft_poll_hit_push(&hit, &nhit, &chit, f);
                    }
                }
                p0 = p1;
            }
        }
    }
    // 3. Bounded fallback scan after dirty-page ring overflow.
    if (full_left) {
        uint64_t scanned = 0;
        while (full_left && g_nft && scanned < FT_POLL_BYTES) {
            if (full_cur >= g_nft) full_cur = 0;
            flush_tex *f = g_ft[full_cur++];
            scanned += f->size; full_left--;
            if (f->poll_mark == seq) continue;
            f->poll_mark = seq;
            if (ft_written(f)) ft_poll_hit_push(&hit, &nhit, &chit, f);
        }
    }
    pthread_mutex_unlock(&g_ft_mu);
    if (!nhit) return;
    // Serialize the out-of-lock rewrite pass with ft_drop_pool (lock order: g_ft_poll_mu -> g_ft_mu -> g_smu), re-checking that each entry is still live.
    pthread_mutex_lock(&g_ft_poll_mu);
    pthread_mutex_lock(&g_ft_mu);
    size_t alive = 0;
    for (size_t i = 0; i < nhit; i++) {
        flush_tex *f = nvn_hm_get(&g_ft_by_ser, &hit[i].t.serial);
        if (!f) continue;
        hit[alive].t = f->t;
        ft_prot_span(f, &hit[alive].plo, &hit[alive].phi);
        alive++;
    }
    pthread_mutex_unlock(&g_ft_mu);
    nhit = alive;
    if (!nhit) { pthread_mutex_unlock(&g_ft_poll_mu); return; }
    uint64_t st = nvn_dirty_now();
    for (size_t i = 0; i < nhit; i++) if (hit[i].phi > hit[i].plo) nvn_dirty_protect((const void *)hit[i].plo, hit[i].phi - hit[i].plo);
    static uint64_t up, kept;
    for (size_t i = 0; i < nhit; i++) {   // outside g_ft_mu: the question takes the serial table's and the storage spans' locks
        const tex_t *t = &hit[i].t;
        hit[i].how = mtl_tex_cpu_rewritten(t);
        if (hit[i].how == MTL_REWRITE_UPLOADED && ++up <= 4)
            LOG("[nvn] registered texture written by the CPU after its first use: uploaded from its storage (ser=%llu %ux%ux%u format %#x levels %u, %llu bytes; %llu so far)",
                (unsigned long long)t->serial, t->d.width, t->d.height, t->d.depth, t->d.format, t->d.levels, (unsigned long long)t->L.size, (unsigned long long)up);
        if (hit[i].how == MTL_REWRITE_GPU_NOW && ++kept <= 4)
            LOG("[nvn] registered texture written by the CPU after its first use, left to the GPU until the CPU rewrites it (the GPU wrote its storage after the CPU): ser=%llu %ux%ux%u format %#x levels %u, %llu bytes (%llu so far, %llu uploaded)",
                (unsigned long long)t->serial, t->d.width, t->d.height, t->d.depth, t->d.format, t->d.levels, (unsigned long long)t->L.size, (unsigned long long)kept, (unsigned long long)up);
    }
    pthread_mutex_lock(&g_ft_mu);
    for (size_t i = 0; i < nhit; i++) {
        flush_tex *f = nvn_hm_get(&g_ft_by_ser, &hit[i].t.serial);
        if (f) ft_apply_rewrite_locked(f, hit[i].how, st);
    }
    pthread_mutex_unlock(&g_ft_mu);
    pthread_mutex_unlock(&g_ft_poll_mu);
}
static void ft_flush(const uint8_t *a, uint64_t n) {
    if (!flush_upload_on() || !a || !n || !atomic_load_explicit(&g_ft_n, memory_order_acquire)) return;
    pthread_mutex_lock(&g_ft_poll_mu);
    tex_t local[16], *hits = local; size_t nhit = 0, chit = sizeof local / sizeof local[0];
    pthread_mutex_lock(&g_ft_mu);
    for (size_t i = 0; i < g_nft; i++) {
        if (!(g_ft[i]->mem < a + n && a < g_ft[i]->mem + g_ft[i]->size)) continue;
        if (nhit == chit) {
            size_t next = chit * 2;
            tex_t *grown = hits == local ? malloc(next * sizeof *grown) : realloc(hits, next * sizeof *grown);
            if (!grown) die("ft_flush allocation failed");
            if (hits == local) memcpy(grown, local, nhit * sizeof *grown);
            hits = grown; chit = next;
        }
        hits[nhit++] = g_ft[i]->t;
    }
    pthread_mutex_unlock(&g_ft_mu);
    if (nhit) {
        int how_buf[16], *hows = nhit <= 16 ? how_buf : malloc(nhit * sizeof *hows);
        if (!hows) die("ft_flush status allocation failed");
        for (size_t i = 0; i < nhit; i++) hows[i] = mtl_tex_cpu_flushed(&hits[i]);
        pthread_mutex_lock(&g_ft_mu);
        for (size_t i = 0; i < nhit; i++) {
            if (hows[i] == MTL_REWRITE_GPU_NOW || hows[i] == MTL_REWRITE_ZERO) continue;
            flush_tex *f = nvn_hm_get(&g_ft_by_ser, &hits[i].serial);
            if (f) ft_remove_locked(f);
        }
        pthread_mutex_unlock(&g_ft_mu);
        if (hows != how_buf) free(hows);
    }
    if (hits != local) free(hits);
    pthread_mutex_unlock(&g_ft_poll_mu);
}
// Flushed ranges (every game): what the CPU published with nvnMemoryPoolFlushMappedRange, as disjoint [lo, hi) spans sorted by start (touching spans merge), dropped with their pool.
// Until the GPU first uses a texture it has not written it, so storage the game flushed before that first use is the texture's content: tex_init_fill (nvn_mtl.m) fills the new GPU
// texture from it once, as it does for a pool the CPU cannot access. Breath of the Wild copies its precomputed sky scattering tables (System/KSys/sky.skybin: a 256x32x16 RGBA16F 3D
// texture and two 2D ones) into CPU_CACHED pools of their own with memcpy and flushes them (main+0x1257d50); as GPU textures of zeros the sky had no scattered light and came out
// brownish grey instead of blue (GitHub issue #52). Textures the CPU writes after their first use upload via host flush tracking (ft_flush) or tex_dirty_upload
typedef struct { const uint8_t *lo, *hi; } fl_span;
static fl_span *g_fl; static size_t g_nfl, g_cfl; static pthread_mutex_t g_fl_mu = PTHREAD_MUTEX_INITIALIZER;
static size_t fl_find(const uint8_t *a, int touch) {   // the first span that ends after a (touch: or at a); g_fl_mu held
    size_t l = 0, h = g_nfl;
    while (l < h) { size_t m = (l + h) / 2; if (g_fl[m].hi < a || (!touch && g_fl[m].hi == a)) l = m + 1; else h = m; }
    return l;
}
static void fl_add(const uint8_t *a, uint64_t n) {
    if (!a || !n) return;
    const uint8_t *b = a + n;
    pthread_mutex_lock(&g_fl_mu);
    size_t i = fl_find(a, 1), j = i;
    if (i < g_nfl && g_fl[i].lo <= a && b <= g_fl[i].hi) { pthread_mutex_unlock(&g_fl_mu); return; }   // already covered (a buffer flushed every frame)
    while (j < g_nfl && g_fl[j].lo <= b) { if (g_fl[j].lo < a) a = g_fl[j].lo; if (g_fl[j].hi > b) b = g_fl[j].hi; j++; }   // spans i .. j-1 overlap or touch [a, b): merged into one
    if (i == j) {
        if (g_nfl == g_cfl && !(g_fl = realloc(g_fl, (g_cfl = g_cfl ? 2 * g_cfl : 256) * sizeof *g_fl))) die("flushed range allocation failed");
        memmove(g_fl + i + 1, g_fl + i, (g_nfl - i) * sizeof *g_fl); g_nfl++;
    } else if (j > i + 1) { memmove(g_fl + i + 1, g_fl + j, (g_nfl - j) * sizeof *g_fl); g_nfl -= j - i - 1; }
    g_fl[i] = (fl_span){a, b};
    pthread_mutex_unlock(&g_fl_mu);
}
static void fl_drop(const uint8_t *a, uint64_t n) {   // a pool goes: its part of every span (spans of neighbouring pools may have merged with it)
    const uint8_t *b = a + n;
    pthread_mutex_lock(&g_fl_mu);
    for (size_t i = fl_find(a, 0); i < g_nfl && g_fl[i].lo < b;) {
        fl_span s = g_fl[i];
        if (s.lo < a && s.hi > b) {   // the pool lies inside the span: split it
            if (g_nfl == g_cfl && !(g_fl = realloc(g_fl, (g_cfl = 2 * g_cfl) * sizeof *g_fl))) die("flushed range allocation failed");
            memmove(g_fl + i + 2, g_fl + i + 1, (g_nfl - i - 1) * sizeof *g_fl); g_nfl++;
            g_fl[i].hi = a; g_fl[i + 1] = (fl_span){b, s.hi}; break;
        }
        if (s.lo < a) { g_fl[i].hi = a; i++; }
        else if (s.hi > b) { g_fl[i].lo = b; break; }
        else { memmove(g_fl + i, g_fl + i + 1, (g_nfl - i - 1) * sizeof *g_fl); g_nfl--; }
    }
    pthread_mutex_unlock(&g_fl_mu);
}
int nvn_flushed(const void *p, uint64_t n) {   // whether the CPU flushed any of [p, p + n)
    const uint8_t *a = p;
    pthread_mutex_lock(&g_fl_mu);
    size_t i = fl_find(a, 0); int r = i < g_nfl && g_fl[i].lo < a + n;
    pthread_mutex_unlock(&g_fl_mu);
    return r;
}
NVN(nvnTextureInitialize, NVNboolean, NVNtexture *t, const NVNtextureBuilder *b) {
    const tex_builder_t *s = (const tex_builder_t *)b; tex_t *o = TX(t);
    // Re-initializing a texture object that is still live (without a Finalize first): release the host texture of the old serial first. SMBW re-initializes its transient render targets on the same object every frame and never Finalizes them;
    //   previously every init created a new private MTLTexture and the old one stayed in the serial table forever, so GPU memory grew about 13 MB per frame (killed by the memory watchdog at 24 GB)
    if (o->magic == MAGIC('T', 'E', 'X', 0) && o->serial) { static uint64_t n; if (!n++) LOG("[nvn] TextureInitialize on a texture object that is still live (no Finalize): releasing the old host texture (first case ser=%llu)", (unsigned long long)o->serial); uint64_t old = o->serial; if (mtl_tex_release(o)) ft_del(old); }   // and its registration, when that ends the texture (nvnTextureFinalize)
    memset(o, 0, sizeof *o);
    if (s->gl_name) {
        o->magic = MAGIC('T', 'E', 'X', 0); o->serial = nvn_new_serial();
        if (mtl_tex_init_gl(o, s->gl_name)) return 1;
        memset(o, 0, sizeof *o);
        return 0;
    }
    o->magic = MAGIC('T', 'E', 'X', 0); o->d = s->d; o->pool = s->pool; o->off = s->off;
    // NVN2 device flag bit 16 selects X1 order in CPU copies and descriptor word 2 bit 24. Keep the owning device's order in the texture snapshot.
    if (dm_sdk_ounce()) {
        const dev_t_ *device = (const dev_t_ *)s->dev;
        o->d.gob_order = !device || !(device->flags & 0x10000);
    }
    o->has_layout = s->has_layout; memcpy(o->layout, s->layout, 8); o->set_swz = s->set_swz; o->stencil = s->stencil; o->swz = s->swz;
    nvn_tex_layout(&o->d, &o->L);
    // Grand Bazaar puts complete sparse mip chains in non-virtual pools sized without the final 64 KiB tile padding.
    // Limit the backed span to the chain's end if it fits. The sparse flag and every mip's layout still describe the guest bytes.
    // A compressible texture's padding after its last layer (nvn_tex.c compressible_of) holds no texels either: without room for it the span ends with the layers.
    if (s->pool && s->pool->mem &&
        !(s->pool->flags & NVN_MEMORY_POOL_FLAGS_VIRTUAL) && s->off >= 0 && (uint64_t)s->off < s->pool->size) {
        uint64_t available = s->pool->size - (uint64_t)s->off;
        if (o->L.size > available && nvn_tex_data_size(&o->L) <= available) o->L.size = nvn_tex_data_size(&o->L);
        if (o->L.size > available && (o->d.flags & NVN_TEXTURE_FLAGS_SPARSE) && o->L.layers == 1) {
            unsigned levels = o->d.levels ? o->d.levels : 1;
            uint64_t mip_end = nvn_tex_level_offset(&o->d, levels);
            if (mip_end && mip_end <= available) o->L.size = o->L.layer_size = mip_end;
        }
    }
    if (s->pool) vpool_taken(s->pool);
    o->mem = s->pool && s->pool->mem ? s->pool->mem + s->off : NULL;
    o->serial = nvn_new_serial(); mtl_tex_init(o);
    {   // DM_NVN_TEXINFO=WxH also logs every texture of that size as it is initialized (render targets included): which ones share storage, and how their descriptions differ
        static int ti = -1; static uint32_t tw, th;
        if (ti < 0) { const char *e = getenv("DM_NVN_TEXINFO"); ti = e && sscanf(e, "%ux%u", &tw, &th) == 2; }
        if (ti && o->d.width == tw && o->d.height == th) { static uint64_t n; if (n++ < 200) LOG("[nvn] TEXINFO init ser=%llu mem=%p pool=%p(mem %p size %#llx flags %#x) off=%#llx target=%d format=%#x flags=%#x samples=%d %ux%ux%u levels=%u stride=%u size=%#llx",
            (unsigned long long)o->serial, (void *)o->mem, (void *)o->pool, o->pool ? (void *)o->pool->mem : NULL, o->pool ? (unsigned long long)o->pool->size : 0ull, o->pool ? o->pool->flags : 0,
            (unsigned long long)o->off, o->d.target, o->d.format, o->d.flags, o->d.samples, o->d.width, o->d.height, o->d.depth, o->d.levels, o->d.stride, (unsigned long long)o->L.size); }
    }
    // See SetPackagedTextureData. Linear textures are not re-uploaded as packaged: they are created on the pool buffer (tex_linear), whatever the pool's CPU access, and read what was copied in
    if (s->pkg_data && o->mem) {
        memcpy(o->mem, s->pkg_data, nvn_tex_data_size(&o->L));   // the packaged bytes end with the last layer
        mtl_tex_storage_cpu_written(o);
        if (!(o->d.flags & (NVN_TEXTURE_FLAGS_LINEAR | NVN_TEXTURE_FLAGS_LINEAR_RENDER_TARGET))) mtl_tex_cpu_written(o);
    }
    OLOG("Texture %p %ux%ux%u lv%u fmt=%#x tgt=%d flags=%#x size=%#llx", (void *)t, o->d.width, o->d.height, o->d.depth,
         o->d.levels, o->d.format, o->d.target, o->d.flags, o->L.size);
    ft_add(o);
    return 1;
}
// The texture's registration for the CPU's writes (ft_add) goes only when this Finalize ends the texture. NVNtexture is plain data and engines finalize copies of it while the
// object it was initialized in lives on (own_tex_end_locked: Breath of the Wild about 100 a frame, Ocarina of Time every few frames): taken out first, at any copy's Finalize,
// the texture left the poll and its first-use check, so the CPU's later writes to it were never uploaded (GitHub issue #2975)
NVN(nvnTextureFinalize, void, NVNtexture *t) { uint64_t serial = TX(t)->serial; if (mtl_tex_release(TX(t))) ft_del(serial); TX(t)->magic = 0; }
NVN(nvnTextureGetFlags, NVNtextureFlags, const NVNtexture *t) { return (NVNtextureFlags)CTX(t)->d.flags; }
NVN(nvnTextureGetWidth, int, const NVNtexture *t) { return (int)CTX(t)->d.width; }
NVN(nvnTextureGetHeight, int, const NVNtexture *t) { return (int)CTX(t)->d.height; }
NVN(nvnTextureGetDepth, int, const NVNtexture *t) { return (int)CTX(t)->d.depth; }
NVN(nvnTextureGetStorageSize, int, const NVNtexture *t) { return (int)CTX(t)->L.size; }
NVN(nvnTextureGetStride, ptrdiff_t, const NVNtexture *t) { return (ptrdiff_t)CTX(t)->d.stride; }   // the row stride of a linear texture as built (0 for block-linear ones)
// The queries below are used by Engage (Unity) at startup: it calls MemoryPoolMap on "the pool the texture / buffer lives in", and with a stub returning 0 it dereferenced a null pool and crashed
NVN(nvnTextureGetLevels, int, const NVNtexture *t) { return (int)CTX(t)->d.levels; }
NVN(nvnTextureGetSparseTileLayout, void, const NVNtexture *t, NVNtextureSparseTileLayout *o) { sparse_layout(&CTX(t)->d, o); }
NVN(nvnTextureGetSamples, int, const NVNtexture *t) { return CTX(t)->d.samples; }
NVN(nvnTextureGetMemoryPool, NVNmemoryPool *, const NVNtexture *t) { return (NVNmemoryPool *)CTX(t)->pool; }
NVN(nvnTextureGetMemoryOffset, ptrdiff_t, const NVNtexture *t) { return (ptrdiff_t)CTX(t)->off; }
// The GPU address of the texture's storage (DRAGON QUEST XI S, Unreal Engine 4.18, asks for it at start): pool address + offset, the same address space as nvnMemoryPoolGetBufferAddress.
// A block-linear non-buffer texture in CPU_NO_ACCESS or CPU_UNCACHED (write-combined) storage, or one marked COMPRESSIBLE or uncompressed IMAGE in CPU_CACHED storage, keeps its texels
// in a private Metal texture (never read from guest pool bytes by raw global memory), so its address does not put the pool into gmem_map or g_vtouch. Ocarina of Time asks for its render
// targets' addresses over a 305 MB physical pool; Indiana Jones asks for its textures' addresses over 241 pools (735 MB) and its 1,520 MB CPU_UNCACHED texture heap.
static int tex_bytes_elsewhere(const tex_t *o) {
    if (!o->pool || o->d.target == NVN_TEXTURE_TARGET_BUFFER ||
        (o->d.flags & (NVN_TEXTURE_FLAGS_LINEAR | NVN_TEXTURE_FLAGS_LINEAR_RENDER_TARGET)))
        return 0;
    if (o->pool->flags & (NVN_MEMORY_POOL_FLAGS_CPU_NO_ACCESS | NVN_MEMORY_POOL_FLAGS_CPU_UNCACHED)) return 1;
    if (o->d.flags & NVN_TEXTURE_FLAGS_COMPRESSIBLE) return 1;
    if (o->d.flags & NVN_TEXTURE_FLAGS_IMAGE) {
        int bw = 1, bh = 1;
        nvn_fmt_bpb(o->d.format, &bw, &bh);
        if (bw == 1 && bh == 1) return 1;
    }
    return 0;
}
NVN(nvnTextureGetTextureAddress, NVNtextureAddress, const NVNtexture *t) {
    const tex_t *o = CTX(t);
    if (o->pool) {
        vpool_taken(o->pool);
        if (!tex_bytes_elsewhere(o)) {
            ((pool_t *)o->pool)->asked = 1;
            uint64_t tsz = o->L.size ? o->L.size : 1;
            mtl_pool_addressed(o->pool->mem + o->off, tsz);
            mtl_vtouch_add(o->pool->mem + o->off, tsz);
        }
    }
    return o->pool ? (NVNtextureAddress)(o->pool->mem + o->off) : 0;
}
// The size of a texture's ZCull save area (SaveZCullData / RestoreZCullData). The host does no ZCull and never touches the area, but games allocate it from their own pools.
// Matches NVN's non-adaptive ZCull calculation (Switch 1 SDK 17.5.9 sdk+0x468fa0 / 0x49a010, Switch 2 SDK 21 sdk+0x5ec120) with Tegra X1 GM20B parameters
// (width_align=32, height_align=32, pixel_squares_by_aliquots=1024, region_byte_multiplier=32, region_header_size=32, subregion_header_size=192):
//   aliquots = ceil(align32(w) * align32(h) / 1024) * layers = ceil(w / 32) * ceil(h / 32) * layers
//   size     = aliquots * 32 + 224   (0 for non-depth/stencil formats; STENCIL8 requires NVN_TEXTURE_FLAGS_ZCULL_SUPPORT_STENCIL)
// Cuphead (Unity 2017.4) broke when this returned 0 (its pool allocator gave a zero-size block the offset of a live block). SULFUR (Unity, SDK 22.2.13) broke when the
// previous 8-byte/tile placeholder returned 0x4000 for 1920x1080 instead of 0xffe0: Unity sized its swapchain pool to 4 * 0x870000 + align_4k(zcull) = 0x21c4000, then
// allocated depth (+0), ZCull (+0x870000..0x874000), and three 64 KiB-aligned compressible color targets (+0x880000, +0x10f0000, third overflows -> offset -1). With 0xffe0
// Unity sizes the pool to 0x21d0000 and all three color targets fit exactly.
static size_t zcull_size(const nvn_texdesc *d) {
    int has_depth = d->format >= NVN_FORMAT_DEPTH16 && d->format <= NVN_FORMAT_DEPTH32F_STENCIL8;
    int has_stencil = d->format == NVN_FORMAT_STENCIL8 && (d->flags & NVN_TEXTURE_FLAGS_ZCULL_SUPPORT_STENCIL);
    if (!has_depth && !has_stencil) return 0;
    uint64_t aliquots = (((uint64_t)d->width + 31) / 32) * (((uint64_t)d->height + 31) / 32) * (d->depth ? d->depth : 1);
    return (size_t)(aliquots * 32 + 32 + 192);
}
NVN(nvnTextureGetZCullStorageSize, size_t, const NVNtexture *t) { return zcull_size(&CTX(t)->d); }
static unsigned tex_swz(const tex_t *t) { return t->set_swz ? t->swz : 2u | 3u << 3 | 4u << 6 | 5u << 9; }   // the channel mapping: identity R G B A when TextureBuilderSetSwizzle was not called
// The mapping counts: BotW and Odyssey rebuild layout captures on the same storage with a new mapping, and replace the registered descriptor only if the two compare different (BotW main+0xec33f0)
NVN(nvnTextureCompare, NVNboolean, const NVNtexture *a, const NVNtexture *b) {
    const tex_t *x = CTX(a), *y = CTX(b);
    return !memcmp(&x->d, &y->d, sizeof x->d) && x->mem == y->mem && tex_swz(x) == tex_swz(y);
}
// No prototype in the header; call sites such as main 0x174899c compare the return value with 1 and set some status bit 0x100 if not equal. Meaning unverified; return 1 for now
NVN_NOPROTO(nvnTextureGetRawStorageClass, int, const NVNtexture *t) { (void)t; return 1; }
// The class a texture from this builder would report, so the two agree: EA SPORTS FC 27's Frostbite renderer asks the builder (the class names the page kind a virtual pool maps,
// NVNmappingRequest.storageClass, which the host's virtual pools do not distinguish)
NVN_NOPROTO(nvnTextureBuilderGetRawStorageClass, int, const NVNtextureBuilder *b) { (void)b; return 1; }
#define VW(v) ((view_t *)(v))
NVN(nvnTextureViewSetDefaults, void, NVNtextureView *v) { memset(v, 0, sizeof(view_t)); }
NVN(nvnTextureViewSetLevels, void, NVNtextureView *v, int base, int n) { VW(v)->set_levels = 1; VW(v)->base_level = base; VW(v)->nlevels = n; }
NVN(nvnTextureViewSetLayers, void, NVNtextureView *v, int min, int n) { VW(v)->set_layers = 1; VW(v)->min_layer = min; VW(v)->nlayers = n; }
NVN(nvnTextureViewSetFormat, void, NVNtextureView *v, NVNformat f) { VW(v)->set_format = 1; VW(v)->format = f; }
NVN(nvnTextureViewSetTarget, void, NVNtextureView *v, NVNtextureTarget t) { VW(v)->set_target = 1; VW(v)->target = t; }
// Whether two views select the same thing (what each sets, and each set value). What the return value means is taken from the name: no caller in main was found to confirm it (Kirby Air Riders calls it)
NVN(nvnTextureViewCompare, NVNboolean, const NVNtextureView *a, const NVNtextureView *b) {
    const view_t *x = (const view_t *)a, *y = (const view_t *)b;
    return x->set_levels == y->set_levels && x->set_layers == y->set_layers && x->set_format == y->set_format && x->set_target == y->set_target && x->set_swizzle == y->set_swizzle && x->set_dsmode == y->set_dsmode
        && (!x->set_levels || (x->base_level == y->base_level && x->nlevels == y->nlevels)) && (!x->set_layers || (x->min_layer == y->min_layer && x->nlayers == y->nlayers))
        && (!x->set_format || x->format == y->format) && (!x->set_target || x->target == y->target) && (!x->set_swizzle || !memcmp(x->swz, y->swz, sizeof x->swz)) && (!x->set_dsmode || x->dsmode == y->dsmode);
}
NVN(nvnTextureViewGetLayers, NVNboolean, const NVNtextureView *v, int *min, int *n) {
    const view_t *o = (const view_t *)v; *min = o->min_layer; *n = o->nlayers; return o->set_layers;
}
static ptrdiff_t view_offset(const nvn_texdesc *d, uint64_t layer_size, const view_t *w) {
    if (!w) return 0;
    uint64_t off = w->set_levels ? nvn_tex_level_offset(d, (unsigned)w->base_level) : 0;
    if (w->set_layers) off += (uint64_t)w->min_layer * layer_size;
    return (ptrdiff_t)off;
}
NVN(nvnTextureGetViewOffset, ptrdiff_t, const NVNtexture *t, const NVNtextureView *v) {
    const tex_t *o = CTX(t); return view_offset(&o->d, o->L.layer_size, (const view_t *)v);
}
// The same offset before the texture exists (Kirby Air Riders asks at boot); nvn.h of this API has no prototype for it
NVN_NOPROTO(nvnTextureBuilderGetViewOffset, ptrdiff_t, const NVNtextureBuilder *b, const NVNtextureView *v) {
    const nvn_texdesc *d = &((const tex_builder_t *)b)->d; nvn_texlayout L; nvn_tex_layout(d, &L);
    return view_offset(d, L.layer_size, (const view_t *)v);
}
// CPU texture read (NVN ReadTexels): for packaged textures the pool memory is the ground truth (de-layout and read directly); GPU-written textures are read back from the MTLTexture (nvn_mtl.m)
static void read_texels(const tex_t *o, const view_t *v, const NVNcopyRegion *r, uint8_t *dst, ptrdiff_t row, ptrdiff_t img) {
    int bw, bh, bpb = nvn_fmt_bpb(o->d.format, &bw, &bh);
    uint32_t wb = (uint32_t)((r->width + bw - 1) / bw) * bpb, hb = (uint32_t)(r->height + bh - 1) / bh;
    if (!row) row = wb;
    if (!img) img = row * hb;
    unsigned level = v && v->set_levels ? (unsigned)v->base_level : 0, layer0 = v && v->set_layers ? (unsigned)v->min_layer : 0;
    mtl_read_texels(o, level, layer0, r, dst, (size_t)row, (size_t)img);
}
NVN(nvnTextureReadTexels, void, const NVNtexture *t, const NVNtextureView *v, const NVNcopyRegion *r, void *dst) {
    read_texels(CTX(t), (const view_t *)v, r, dst, 0, 0);
}
NVN(nvnTextureReadTexelsStrided, void, const NVNtexture *t, const NVNtextureView *v, const NVNcopyRegion *r, void *dst, ptrdiff_t row, ptrdiff_t img) {
    read_texels(CTX(t), (const view_t *)v, r, dst, row, img);
}
NVN(nvnTextureInvalidateTexels, void, const NVNtexture *t, const NVNtextureView *v, const NVNcopyRegion *r) { (void)t; (void)v; (void)r; }

// ---------- Samplers ----------
#define SB(b) (&((samp_builder_t *)(b))->p)
NVN(nvnSamplerBuilderSetDefaults, void, NVNsamplerBuilder *b) {
    NVNdevice *dev = ((samp_builder_t *)b)->dev; memset(b, 0, sizeof(samp_builder_t)); ((samp_builder_t *)b)->dev = dev;
    samp_par *o = SB(b);
    o->minf = NVN_MIN_FILTER_LINEAR; o->magf = NVN_MAG_FILTER_LINEAR;   // NVN defaults: no mip filtering
    o->ws = o->wt = o->wr = NVN_WRAP_MODE_REPEAT; o->cmp_func = NVN_COMPARE_FUNC_LESS;
    o->lod_min = 0.f; o->lod_max = 1000.f; o->aniso = 1.f;
}
NVN(nvnSamplerBuilderSetDevice, void, NVNsamplerBuilder *b, NVNdevice *d) { ((samp_builder_t *)b)->dev = d; }
NVN(nvnSamplerBuilderGetDevice, NVNdevice *, const NVNsamplerBuilder *b) { return ((const samp_builder_t *)b)->dev; }
NVN(nvnSamplerBuilderSetMinMagFilter, void, NVNsamplerBuilder *b, NVNminFilter mi, NVNmagFilter ma) { SB(b)->minf = mi; SB(b)->magf = ma; }
NVN(nvnSamplerBuilderSetWrapMode, void, NVNsamplerBuilder *b, NVNwrapMode s, NVNwrapMode t, NVNwrapMode r) { SB(b)->ws = s; SB(b)->wt = t; SB(b)->wr = r; }
NVN(nvnSamplerBuilderSetLodClamp, void, NVNsamplerBuilder *b, float lo, float hi) { SB(b)->lod_min = lo; SB(b)->lod_max = hi; }
NVN(nvnSamplerBuilderSetLodBias, void, NVNsamplerBuilder *b, float v) { SB(b)->lod_bias = v; }
NVN(nvnSamplerBuilderSetCompare, void, NVNsamplerBuilder *b, NVNcompareMode m, NVNcompareFunc f) { SB(b)->cmp_mode = m; SB(b)->cmp_func = f; }
NVN(nvnSamplerBuilderSetBorderColor, void, NVNsamplerBuilder *b, const float *c) { memcpy(SB(b)->border, c, 16); }
// Metal's fixed border colours are selected numerically, also for integer textures. Bit-casting integer 1 to float would select transparent black instead of opaque black/white.
NVN(nvnSamplerBuilderSetBorderColori, void, NVNsamplerBuilder *b, const int *c) { for (int i = 0; i < 4; i++) SB(b)->border[i] = (float)c[i]; }
NVN(nvnSamplerBuilderSetBorderColorui, void, NVNsamplerBuilder *b, const uint32_t *c) { for (int i = 0; i < 4; i++) SB(b)->border[i] = (float)c[i]; }
NVN(nvnSamplerBuilderSetMaxAnisotropy, void, NVNsamplerBuilder *b, float v) { SB(b)->aniso = v; }
NVN(nvnSamplerBuilderSetLodSnap, void, NVNsamplerBuilder *b, float v) { (void)b; (void)v; }   // No Metal equivalent, ignored
NVN(nvnSamplerBuilderGetMinMagFilter, void, const NVNsamplerBuilder *b, NVNminFilter *mi, NVNmagFilter *ma) {
    const samp_par *o = &((const samp_builder_t *)b)->p; *mi = (NVNminFilter)o->minf; *ma = (NVNmagFilter)o->magf;
}
NVN(nvnSamplerBuilderGetWrapMode, void, const NVNsamplerBuilder *b, NVNwrapMode *s, NVNwrapMode *t, NVNwrapMode *r) {
    const samp_par *o = &((const samp_builder_t *)b)->p; *s = (NVNwrapMode)o->ws; *t = (NVNwrapMode)o->wt; *r = (NVNwrapMode)o->wr;
}
NVN(nvnSamplerBuilderGetLodClamp, void, const NVNsamplerBuilder *b, float *lo, float *hi) {   // Bayonetta 3 reads it back while building its samplers
    const samp_par *o = &((const samp_builder_t *)b)->p; *lo = o->lod_min; *hi = o->lod_max;
}
NVN(nvnSamplerBuilderGetLodBias, float, const NVNsamplerBuilder *b) { return ((const samp_builder_t *)b)->p.lod_bias; }
NVN(nvnSamplerBuilderGetCompare, void, const NVNsamplerBuilder *b, NVNcompareMode *mode, NVNcompareFunc *func) {
    const samp_par *o = &((const samp_builder_t *)b)->p; *mode = (NVNcompareMode)o->cmp_mode; *func = (NVNcompareFunc)o->cmp_func;
}
NVN(nvnSamplerBuilderGetBorderColor, void, const NVNsamplerBuilder *b, float *c) { memcpy(c, ((const samp_builder_t *)b)->p.border, 16); }
NVN(nvnSamplerBuilderGetMaxAnisotropy, float, const NVNsamplerBuilder *b) { return ((const samp_builder_t *)b)->p.aniso; }
NVN(nvnSamplerBuilderGetReductionFilter, NVNsamplerReduction, const NVNsamplerBuilder *b) { return (NVNsamplerReduction)((const samp_builder_t *)b)->p.reduction; }
NVN(nvnSamplerInitialize, NVNboolean, NVNsampler *s, const NVNsamplerBuilder *b) {
    samp_t *o = (samp_t *)s; memset(o, 0, sizeof *o); o->magic = MAGIC('S', 'M', 'P', 0); o->p = ((const samp_builder_t *)b)->p; return 1;   // nvn_obj.h samp_t: games hash the bytes
}
NVN(nvnSamplerFinalize, void, NVNsampler *s) { ((samp_t *)s)->magic = 0; }

// ---------- Programs ----------
static pthread_mutex_t g_pk_mu = PTHREAD_MUTEX_INITIALIZER;
static CFMutableDictionaryRef g_pk, g_program_devices;   // shader serial → keys; program address awaiting its first SetShaders → creating device
static void program_track_device(const NVNprogram *p, const NVNdevice *d) {
    pthread_mutex_lock(&g_pk_mu);
    if (d) {
        if (!g_program_devices) g_program_devices = CFDictionaryCreateMutable(NULL, 0, NULL, NULL);
        CFDictionarySetValue(g_program_devices, p, d);
    } else if (g_program_devices) CFDictionaryRemoveValue(g_program_devices, p);
    pthread_mutex_unlock(&g_pk_mu);
}
NVN(nvnProgramInitialize, NVNboolean, NVNprogram *p, NVNdevice *d) {
    memset(p, 0, sizeof(prog_t)); ((prog_t *)p)->magic = MAGIC('P', 'R', 'O', 'G');
    program_track_device(p, d);
    return 1;
}
NVN(nvnProgramFinalize, void, NVNprogram *p) {
    pthread_mutex_lock(&g_sub_mu); mtl_prog_forget((const prog_t *)p); mtl_prog_release((prog_t *)p); pthread_mutex_unlock(&g_sub_mu);
    program_track_device(p, NULL);
    ((prog_t *)p)->magic = 0;
}
// A program's per-stage keys, one record per SetShaders, found by prog_t.serial (bit i of ok = stage i computed). A game may copy an NVNprogram after SetShaders and draw with
// the copy, as on the console the struct holds the whole program: Unity does (Ori and the Will of the Wisps: 135 single-stage programs a boot). The copy carries the serial
// but not the address; looked up by address, a copy had no record, so its stages were keyed at the first draw from the control section, which the game had freed by then:
// random keys, "not in the shader map", draws skipped and a picture of noise. A record stays as long as the process: a copy can
// outlive the program it was made from, and the host cannot see when the last copy goes. The Metal side finds a program's translation by its serial too (prog_get)
typedef struct { uint8_t key[6][8]; uint32_t ncode[6]; uint8_t ok, ncode_ok; const dev_t_ *device; } prog_keys_t;
static const dev_t_ *program_device(const NVNprogram *p, uint64_t serial) {
    pthread_mutex_lock(&g_pk_mu);
    const dev_t_ *d = g_program_devices ? CFDictionaryGetValue(g_program_devices, p) : NULL;
    if (d) CFDictionaryRemoveValue(g_program_devices, p);   // ownership follows the new shader serial from here on
    else if (g_pk && serial) {   // this program or a by-value copy already has a shader record
        const prog_keys_t *old = CFDictionaryGetValue(g_pk, (const void *)(uintptr_t)serial);
        if (old) d = old->device;
    }
    pthread_mutex_unlock(&g_pk_mu);
    return d;
}
static prog_keys_t *pk_get(uint64_t serial) {
    pthread_mutex_lock(&g_pk_mu);
    if (!g_pk) g_pk = CFDictionaryCreateMutable(NULL, 0, NULL, NULL);
    prog_keys_t *k = (prog_keys_t *)CFDictionaryGetValue(g_pk, (const void *)(uintptr_t)serial);
    if (!k) { k = calloc(1, sizeof *k); CFDictionarySetValue(g_pk, (const void *)(uintptr_t)serial, k); }
    pthread_mutex_unlock(&g_pk_mu);
    return k;
}
// mapped = 1: computed only when the code area is in a registered memory pool (at SetShaders: Mario sets some programs with an unmapped address first and fills it in before the first draw)
// The control section's bytes in the key and the code area's length. NVN: +0x704 is the code area's length; +0x20 holds the section's own length: sections of at least
// 0x880 bytes (all of Mario's, Engage's, Dread's and 13 Sentinels') use the first 0x880; SDK 10's 3D World has 0x850-byte ones followed by other data, so only their own
// length is used (shader_split.py ctl_len). NVN2 (Switch 2, version 0xc9 at +4): the code area's length at +0x44; the key takes the first 0x48 bytes (through the shader's
// own hash at +0x20 and the code lengths), +0x30 hashed as zero: Donkey Kong Bananza's BNSH files hold the section's length there (0xd8, 0xd0 in effects), agl's BAHS 0, also in memory
#define NVN2_KEY_CTL 0x48
static int nvn2_ctl(const uint8_t *c) { if (!c) return 0; uint32_t magic, ver; memcpy(&magic, c, 4); memcpy(&ver, c + 4, 4); return magic == 0x98761234u && ver == 0xc9; }
void nvn_ctl_lens(const void *control, uint32_t *nctl, uint32_t *ncode) {
    if (!control) { *nctl = 0; *ncode = 0; return; }
    const uint8_t *c = control; uint32_t own;
    if (nvn2_ctl(c)) { memcpy(ncode, c + 0x44, 4); *nctl = NVN2_KEY_CTL; return; }
    memcpy(ncode, c + 0x704, 4);
    memcpy(&own, c + 0x20, 4);
    *nctl = own >= 0x760 && own < 0x880 ? own : 0x880;
}
static int keys_hash(const NVNshaderData *sd, int mapped, uint8_t out[8]) {
    uint32_t ncode = 0, nctl;
    if (!sd->control) return 0;
    nvn_ctl_lens(sd->control, &nctl, &ncode);
    int code = sd->data && ncode && ncode < (1u << 24);
    if (mapped && !(code && mtl_addr_known(sd->data, ncode))) return 0;   // its code in a memory pool; the pool is not made resident for that (the GPU runs the translated shader)
    uint8_t md[CC_SHA256_DIGEST_LENGTH]; CC_SHA256_CTX hc; CC_SHA256_Init(&hc);
    // Profile key shader_key_skip: bytes of the control section hashed as zeros (shader_split.py key_ctl). Batman: Arkham Knight's engine shares one control section among shaders whose
    // sections differ only in GLSLC's compile information (+0x778..+0x791, +0x7d0..+0x7e7): it hands a program the section of an earlier shader with the same rest, so the bytes there name another shader
    if (nvn2_ctl(sd->control)) {
        uint8_t ctl[NVN2_KEY_CTL]; memcpy(ctl, sd->control, NVN2_KEY_CTL); memset(ctl + 0x30, 0, 4);
        CC_SHA256_Update(&hc, ctl, NVN2_KEY_CTL);
    } else if (DM_GAME_SHADER_KEY_SKIP_LEN && DM_GAME_SHADER_KEY_SKIP_OFF + DM_GAME_SHADER_KEY_SKIP_LEN <= nctl) {
        uint8_t ctl[0x880]; memcpy(ctl, sd->control, nctl); memset(ctl + DM_GAME_SHADER_KEY_SKIP_OFF, 0, DM_GAME_SHADER_KEY_SKIP_LEN);
        CC_SHA256_Update(&hc, ctl, nctl);
    } else CC_SHA256_Update(&hc, sd->control, nctl);
    if (code) CC_SHA256_Update(&hc, (const void *)(uintptr_t)sd->data, ncode);
    CC_SHA256_Final(md, &hc); memcpy(out, md, 8);
    return 1;
}
int nvn_shader_key(const NVNshaderData *sd, uint8_t key[8]) { return keys_hash(sd, 0, key); }
int prog_key(const prog_t *p, unsigned st, uint8_t key[8]) {
    if (st >= p->nstage) return 0;
    if (!p->serial) return keys_hash(&p->sd[st], 0, key);   // not set by SetShaders (the game wrote the struct itself): no record to keep the key in
    prog_keys_t *k = pk_get(p->serial);
    if (!(k->ok >> st & 1)) { if (!keys_hash(&p->sd[st], 0, k->key[st])) return 0; k->ok |= (uint8_t)(1u << st); }
    memcpy(key, k->key[st], 8);
    return 1;
}
uint32_t prog_code_len(const prog_t *p, unsigned st) {
    if (st >= p->nstage) return 0;
    if (p->serial) {
        prog_keys_t *k = pk_get(p->serial);
        if (k->ncode_ok >> st & 1) return k->ncode[st];
    }
    uint32_t nctl, ncode = 0;
    if (p->sd[st].control) nvn_ctl_lens(p->sd[st].control, &nctl, &ncode);
    return ncode;
}
NVN(nvnProgramSetShaders, NVNboolean, NVNprogram *p, int n, const NVNshaderData *sd) {
    prog_t *o = (prog_t *)p;
    if (n < 0 || n > 6) { LOG("[RED] ProgramSetShaders stage count %d", n); return 0; }
    const dev_t_ *device = program_device(p, o->serial);
    pthread_mutex_lock(&g_sub_mu); mtl_prog_release(o); pthread_mutex_unlock(&g_sub_mu);
    o->nstage = n; memcpy(o->sd, sd, n * sizeof *sd); o->serial = nvn_new_serial();
    if (device) o->depth = device->depth_mode == NVN_DEPTH_MODE_NEAR_IS_ZERO ? PROG_DEPTH_ZERO : PROG_DEPTH_MINUS_W;
    // The keys are computed here (see prog_key in nvn_obj.h): the control section is only guaranteed valid during this call; the code area lives in a memory pool and stays valid while the program is in use
    static int dump = -1; if (dump < 0) dump = getenv("DM_NVN_SHDUMP") != NULL;
    static const char *trace; static int trace_init;
    if (!trace_init) { trace = getenv("DM_NVN_PROGTRACE"); trace_init = 1; }
    prog_keys_t *k = pk_get(o->serial);   // a new serial: a new record
    k->device = device;
    for (int i = 0; i < n; i++) {
        if (sd[i].data) mtl_pool_shcode((uint64_t)sd[i].data);
        if (sd[i].control) {
            uint32_t nctl, ncode; nvn_ctl_lens(sd[i].control, &nctl, &ncode);
            k->ncode[i] = ncode; k->ncode_ok |= (uint8_t)(1u << i);
        }
        if (keys_hash(&sd[i], 1, k->key[i])) k->ok |= (uint8_t)(1u << i);
        // A stage keyed later (its code area is in no memory pool yet) is keyed from the host's copy of its control section's key bytes, as NVN lets the game free its own
        // once this call returns; DM_NVN_SHDUMP keeps a copy of every stage, for the replay layer to save shaders missing from the map (it writes the same bytes). The program
        // and its copies point at it, so it stays as long as the process, as the record does. nvn_ctl_lens reads it again: NVN's key bytes hold +0x20 and +0x704, NVN2's +0x44
        if (sd[i].control && (dump || !(k->ok >> i & 1))) {
            uint32_t nctl, ncode; nvn_ctl_lens(sd[i].control, &nctl, &ncode);
            void *c = malloc(nctl); memcpy(c, sd[i].control, nctl); o->sd[i].control = c;
        }
        // Diagnostic: trace the loader of selected shader keys (comma-separated hex).
        if (trace && (k->ok & (1u << i))) {
            char key[17]; for (int j = 0; j < 8; j++) snprintf(key + j * 2, 3, "%02x", k->key[i][j]);
            if (strstr(trace, key)) {
                LOG("[nvn] ProgramSetShaders key=%s control=%p code=%#llx", key, sd[i].control, (unsigned long long)sd[i].data);
                dm_backtrace((uint64_t)__builtin_frame_address(0));
            }
        }
    }
    own_prog_record(o);   // publish immutable host descriptor (with final host control copies) before BindProgram
    OLOG("ProgramSetShaders %p n=%d data0=%#llx", (void *)p, n, n ? (unsigned long long)sd[0].data : 0ull);
    mtl_prog_prefetch(o);   // its libraries load in the background now, not at its first draw
    return 1;
}

// ---------- Sync / events ----------
NVN(nvnSyncInitialize, NVNboolean, NVNsync *s, NVNdevice *d) { (void)d; *(sync_t *)s = (sync_t){MAGIC('S', 'Y', 'N', 'C'), 0, 0}; return 1; }
NVN(nvnSyncFinalize, void, NVNsync *s) { nvn_sync_release((sync_t *)s); ((sync_t *)s)->magic = 0; }
NVN(nvnSyncSetDebugLabel, void, NVNsync *s, const char *l) { (void)s; (void)l; }
// Fence = "all commands previously submitted to the queue have completed": record the fence value of the most recent submit
NVN(nvnQueueFenceSync, void, NVNqueue *q, NVNsync *s, NVNsyncCondition c, int f) { (void)c; (void)f; nvn_queue_fence((queue_t *)q,(sync_t *)s); }
// A sync object that was never fenced has nothing pending: SyncWait answers ALREADY_SIGNALED (below); a fenced one is released only after the GPU has actually completed up to that fence value
// Queue dependencies capture the current logical receipt; later re-fencing or finalizing the sync cannot retarget work already queued.
NVN(nvnQueueWaitSync, NVNboolean, NVNqueue *q, const NVNsync *s) { nvn_queue_wait_sync((queue_t *)q,(const sync_t *)s); return 1; }
// ZCull data: the host does no ZCull, so there is nothing to save / restore
NVN(nvnCommandBufferRestoreZCullData, void, NVNcommandBuffer *c, NVNbufferAddress a, size_t n) { (void)c; (void)a; (void)n; }
NVN(nvnCommandBufferSaveZCullData, void, NVNcommandBuffer *c, NVNbufferAddress a, size_t n) { (void)c; (void)a; (void)n; }
// The stencil test ZCull's stencil cull assumes (a stencil function, then its reference and mask): only a hint for culling ahead of the real stencil test, which the draws'
// depth-stencil state still does. The host does no ZCull, so there is nothing to set (Donkey Kong Bananza: EQUAL, 0xff)
NVN_NOPROTO(nvnCommandBufferSetStencilCullCriteria, void, NVNcommandBuffer *c, int func, int ref) { (void)c; (void)func; (void)ref; }
static _Atomic uint64_t g_sync_ns;
__attribute__((weak)) void *dm_gl_event(void) { return NULL; }
__attribute__((weak)) void *dm_gl_sync_publish(uint64_t serial, int from_nvn) { (void)serial; (void)from_nvn; return NULL; }
__attribute__((weak)) int dm_gl_sync_serial(const void *sync, uint64_t *serial, int *from_nvn) { (void)sync; (void)serial; (void)from_nvn; return 0; }
__attribute__((weak)) int dm_gl_wait_serial(uint64_t serial, uint64_t timeout_ns) { (void)serial; (void)timeout_ns; return 0; }
static int nvn_sync_gpu_point(const sync_t *s, uint64_t *serial, int *from_nvn);
// The SDK uses two arguments for export and a fourth, status out, for import.
// 0 is success, 4 means that the interop operation could not be performed.
NVN_NOPROTO(nvnSyncCreateGLSync, int, const NVNsync *s, void **gl_sync) {
    uint64_t serial = 0;
    int from_nvn = 0;
    if (!gl_sync) return 4;
    *gl_sync = nvn_sync_gpu_point((const sync_t *)s, &serial, &from_nvn) ? dm_gl_sync_publish(serial, from_nvn) : NULL;
    return *gl_sync ? 0 : 4;
}
NVN_NOPROTO(nvnSyncInitializeFromFencedGLSync, NVNboolean, NVNsync *s, NVNdevice *d, const void *gl_sync, int *status) {
    (void)d;
    int from_nvn = 0;
    uint64_t serial = 0;
    int valid = dm_gl_sync_serial(gl_sync, &serial, &from_nvn);
    if (status) *status = valid ? 0 : 4;
    if (!valid) return 0;
    *(sync_t *)s = (sync_t){MAGIC('S', 'Y', 'N', 'C'), from_nvn ? 1 : NVN_SYNC_GL, serial};
    return 1;
}
typedef struct acq_wait acq_wait_t;
static int acq_wait_run(acq_wait_t *aw, uint64_t timeout_ns, int *waited);
static void acq_wait_unref(acq_wait_t *aw);
// A long wait that expires is what a game's GPU watchdog acts on (PRAGMATA aborts when its 15 s wait for the previous frame's sync does): said with the sync's state
static NVNsyncWaitResult sync_expired(const sync_t *o, uint64_t timeout, uint64_t waited) {
    static _Atomic int n;
    if (timeout >= 1000000000ull && atomic_fetch_add(&n, 1) < 8)
        LOG("[RED] nvnSyncWait: a %.1f s wait on sync %p expired after %.1f s (%s, fence %#llx)", timeout / 1e9, (const void *)o, waited / 1e9,
            o->fenced == 0 ? "never fenced since its Initialize" : o->fenced == 3 ? "its queue receipt not published" : o->fenced == 4 ? "its acquire wait not satisfied" : "its fence not reached", (unsigned long long)o->fence);
    return NVN_SYNC_WAIT_RESULT_TIMEOUT_EXPIRED;
}
NVN(nvnSyncWait, NVNsyncWaitResult, const NVNsync *s, uint64_t timeout) {
    const sync_t *o = (const sync_t *)s;
    // Recorded into a command buffer with nvnCommandBufferFenceSync, but that command list has not been submitted to a queue yet: waiting cannot complete until the app submits it.
    // Real NVN returns FAILED so callers either leave the guarded buffer in use (CryEngine CDeviceBufferManager / SBufferPool on Kingdom Come: Deliverance, main+0x1d30450) or flush the
    // command buffer and retry (main+0x1d3b2ac). Returning ALREADY_SIGNALED here let the next frame overwrite dynamic vertex/index/uniform buffers while the previous frame still ran on the GPU
    if (o->fenced == NVN_SYNC_RECORDED) return NVN_SYNC_WAIT_RESULT_FAILED;
    // Never fenced since its Initialize: no GPU work stands behind it, so it is signalled. PRAGMATA initializes its two frame syncs again at a screen change (the Initial Settings
    // menu's Next) and then waits 15 s on the one it has not fenced yet, aborting on TIMEOUT_EXPIRED or FAILED (main+0x4a8cf0) once two frames are in flight: a shipped path,
    // so on the console that wait does not expire. Answered as a timeout (the host's rule from its first version, with no game behind it), the game aborted at once
    if (!o->fenced) return NVN_SYNC_WAIT_RESULT_ALREADY_SIGNALED;
    if (o->fenced == NVN_SYNC_GL) {
        if (dm_gl_wait_serial(o->fence, 0)) return NVN_SYNC_WAIT_RESULT_ALREADY_SIGNALED;
        if (!timeout) return sync_expired(o, timeout, 0);
        uint64_t t0 = now_ns();
        dm_thread_native_wait(1);
        int ok = dm_gl_wait_serial(o->fence, timeout);
        dm_thread_native_wait(0);
        atomic_fetch_add(&g_sync_ns, now_ns() - t0);
        return ok ? NVN_SYNC_WAIT_RESULT_CONDITION_SATISFIED : sync_expired(o, timeout, now_ns() - t0);
    }
    if (o->fenced == 4) {
        uint64_t ah = nvn_sync_ref_acq(o);
        if (!ah) return NVN_SYNC_WAIT_RESULT_ALREADY_SIGNALED;
        uint64_t t0 = now_ns(); int waited = 0;
        int ok = acq_wait_run((acq_wait_t *)(uintptr_t)ah, timeout, &waited);
        acq_wait_unref((acq_wait_t *)(uintptr_t)ah);
        if (!ok) return sync_expired(o, timeout, now_ns() - t0);
        return waited ? NVN_SYNC_WAIT_RESULT_CONDITION_SATISFIED : NVN_SYNC_WAIT_RESULT_ALREADY_SIGNALED;
    }
    if (o->fenced == 3) {
        if (nvn_sync_wait(o, 0)) return NVN_SYNC_WAIT_RESULT_ALREADY_SIGNALED;
        if (!timeout) return sync_expired(o, timeout, 0);
        uint64_t t0 = now_ns();
        dm_thread_native_wait(1);
        int ok = nvn_sync_wait(o, timeout);
        dm_thread_native_wait(0);
        atomic_fetch_add(&g_sync_ns, now_ns() - t0);
        return ok ? NVN_SYNC_WAIT_RESULT_CONDITION_SATISFIED : sync_expired(o, timeout, now_ns() - t0);
    }
    int (*w)(uint64_t, uint64_t) = o->fenced == 2 ? mtl_wait_acq : mtl_wait;
    if (w(o->fence, 0)) return NVN_SYNC_WAIT_RESULT_ALREADY_SIGNALED;
    if (!timeout) return sync_expired(o, timeout, 0);
    uint64_t t0 = now_ns();
    dm_thread_native_wait(1);
    int ok = w(o->fence, timeout);
    dm_thread_native_wait(0);
    atomic_fetch_add(&g_sync_ns, now_ns() - t0);   // the frame's blocked SyncWait time (@sync_ms)
    return ok ? NVN_SYNC_WAIT_RESULT_CONDITION_SATISFIED : sync_expired(o, timeout, now_ns() - t0);
}
NVN(nvnEventBuilderSetDefaults, void, NVNeventBuilder *b) { memset(b, 0, sizeof(ev_builder_t)); }
NVN(nvnEventBuilderSetStorage, void, NVNeventBuilder *b, const NVNmemoryPool *p, int64_t off) { *(ev_builder_t *)b = (ev_builder_t){(const pool_t *)p, off}; }
NVN(nvnEventInitialize, NVNboolean, NVNevent *e, const NVNeventBuilder *b) {
    const ev_builder_t *s = (const ev_builder_t *)b;
    if (!s->pool || !s->pool->mem) { LOG("[RED] EventInitialize has no storage"); return 0; }
    vpool_taken(s->pool); *(ev_t *)e = (ev_t){MAGIC('E', 'V', 'N', 'T'), (volatile uint32_t *)(s->pool->mem + s->off), s->pool, s->off}; return 1;
}
// Assassin's Creed Revelations asks an event for its storage and maps that pool at start-up; a null pool crashed it in MemoryPoolMap
NVN_NOPROTO(nvnEventGetMemoryPool, NVNmemoryPool *, const NVNevent *e) { return (NVNmemoryPool *)((const ev_t *)e)->pool; }
NVN_NOPROTO(nvnEventGetMemoryOffset, int64_t, const NVNevent *e) { return ((const ev_t *)e)->off; }
NVN(nvnEventFinalize, void, NVNevent *e) { ((ev_t *)e)->magic = 0; }
NVN(nvnEventGetValue, uint32_t, const NVNevent *e) { return atomic_load_explicit((_Atomic uint32_t *)((const ev_t *)e)->val,memory_order_acquire); }
static void ev_signal(const ev_t *e, int mode, uint32_t v) { nvn_event_publish(e->val,mode,v); }
NVN(nvnEventSignal, void, NVNevent *e, NVNeventSignalMode m, uint32_t v) { ev_signal((const ev_t *)e, m, v); }

// ---------- Queue ----------
#define QB(b) ((queue_builder_t *)(b))
// The memory sizes start unset (0) and a setter marks its size set, as in NVN2's driver (PRAGMATA's sdk: SetDefaults 0x5e70e0 clears the sizes at +0x2c..+0x38 and their flags at
// +0x24..+0x27; SetCommandMemorySize 0x5e7120 stores the size and sets its flag); the queue takes its defaults for those left unset (qb_size)
NVN(nvnQueueBuilderSetDefaults, void, NVNqueueBuilder *b) {
    NVNdevice *dev = QB(b)->dev; memset(b, 0, sizeof(queue_builder_t)); QB(b)->dev = dev;
}
static void qb_set(NVNqueueBuilder *b, int k, size_t n) { QB(b)->sz[k] = (uint32_t)n; QB(b)->set[k] = 1; }
static uint64_t qb_size(const queue_builder_t *o, int k) { static const uint32_t def[QB_COUNT] = {65536, 262144, 16384}; return o->set[k] ? o->sz[k] : def[k]; }   // Device defaults
NVN(nvnQueueBuilderSetDevice, void, NVNqueueBuilder *b, NVNdevice *d) { QB(b)->dev = d; }
NVN(nvnQueueBuilderSetFlags, void, NVNqueueBuilder *b, int f) { QB(b)->flags = f; }
NVN(nvnQueueBuilderSetCommandMemorySize, void, NVNqueueBuilder *b, size_t n) { qb_set(b, QB_CMD, n); }
NVN(nvnQueueBuilderSetComputeMemorySize, void, NVNqueueBuilder *b, size_t n) { qb_set(b, QB_COMP, n); }
NVN(nvnQueueBuilderSetControlMemorySize, void, NVNqueueBuilder *b, size_t n) { qb_set(b, QB_CTL, n); }
NVN_NOPROTO(nvnQueueBuilderSetRayTracingMemorySize, void, NVNqueueBuilder *b, size_t n) { qb_set(b, QB_RT, n); }   // NVN2; the host traces no rays, and only reports it back
NVN(nvnQueueBuilderSetCommandFlushThreshold, void, NVNqueueBuilder *b, size_t n) { qb_set(b, QB_FLUSH, n); }
// The getters write the size and return whether it was set (0x5e7450 and on: ldr w8, [x0, #0x2c]; str w8, [x1]; ldrb w0, [x0, #0x24]). PRAGMATA reads all four into its own
// queue description after SetDefaults and the setters; unimplemented, they left its fields as they were
static NVNboolean qb_get(const NVNqueueBuilder *b, int k, int *size) { *size = (int)QB(b)->sz[k]; return QB(b)->set[k]; }
NVN_NOPROTO(nvnQueueBuilderGetCommandMemorySize, NVNboolean, const NVNqueueBuilder *b, int *size) { return qb_get(b, QB_CMD, size); }
NVN_NOPROTO(nvnQueueBuilderGetComputeMemorySize, NVNboolean, const NVNqueueBuilder *b, int *size) { return qb_get(b, QB_COMP, size); }
NVN_NOPROTO(nvnQueueBuilderGetControlMemorySize, NVNboolean, const NVNqueueBuilder *b, int *size) { return qb_get(b, QB_CTL, size); }
NVN_NOPROTO(nvnQueueBuilderGetRayTracingMemorySize, NVNboolean, const NVNqueueBuilder *b, int *size) { return qb_get(b, QB_RT, size); }
// SDK 20.5.14: the flush threshold has its own value (+0x40) and set flag (+0x28), independent of command memory.
NVN_NOPROTO(nvnQueueBuilderGetCommandFlushThreshold, NVNboolean, const NVNqueueBuilder *b, int *size) { return qb_get(b, QB_FLUSH, size); }
// Queue memory: the sum of the command + compute + control blocks rounded to 4 KiB (the host does not use it; the game only needs to allocate this size)
NVN(nvnQueueBuilderGetQueueMemorySize, size_t, const NVNqueueBuilder *b) {
    const queue_builder_t *o = (const queue_builder_t *)b;
    return (qb_size(o, QB_CMD) + qb_size(o, QB_COMP) + qb_size(o, QB_CTL) + 4095) & ~(size_t)4095;
}
NVN(nvnQueueBuilderSetQueueMemory, void, NVNqueueBuilder *b, void *m, size_t n) { QB(b)->mem = m; QB(b)->mem_sz = n; }
// GetMemorySize returns the supplied size (SDK 18.3.2 stores and loads a word), unlike the required size above.
NVN_NOPROTO(nvnQueueBuilderGetMemorySize, uint32_t, const NVNqueueBuilder *b) { return (uint32_t)QB(b)->mem_sz; }
NVN(nvnQueueInitialize, NVNboolean, NVNqueue *q, const NVNqueueBuilder *b) {
    NVNdevice *d = ((const queue_builder_t *)b)->dev;
    // NVN emits SET_WINDOW_ORIGIN / FLIP_Y into the queue's initial GPU state.
    // Changing the device origin later changes viewport construction, but does
    // not rewrite that queue state (Xenoblade 2 creates its queue first).
    *(queue_t *)q = (queue_t){MAGIC('Q', 'U', 'E', 'U'), d, 0,
                            !d || ((const dev_t_ *)d)->origin == NVN_WINDOW_ORIGIN_MODE_LOWER_LEFT, nvn_new_serial()};
    OLOG("QueueInitialize %p", (void *)q); return 1;
}
NVN(nvnQueueFinalize, void, NVNqueue *q) {
    nvn_queue_forget((queue_t *)q);
    pthread_mutex_lock(&g_sub_mu); mtl_queue_forget(((queue_t *)q)->serial); ((queue_t *)q)->magic = 0; pthread_mutex_unlock(&g_sub_mu);
}
NVN(nvnQueueGetError, NVNqueueGetErrorResult, NVNqueue *q, NVNqueueErrorInfo *info) {
    (void)q; if (info) memset(info, 0, sizeof *info); return NVN_QUEUE_GET_ERROR_RESULT_GPU_NO_ERROR;
}
// The queue's usage counters: what of its command, control, compute and ray-tracing memory the driver used since the last reset. The host keeps its queue state in Metal and
// writes nothing into that memory (nvnQueueBuilderGetQueueMemorySize), so all four are 0. Indiana Jones and the Great Circle and Super Mario Party Jamboree read them for statistics
NVN(nvnQueueGetTotalCommandMemoryUsed, size_t, NVNqueue *q) { (void)q; return 0; }
NVN(nvnQueueGetTotalControlMemoryUsed, size_t, NVNqueue *q) { (void)q; return 0; }
NVN(nvnQueueGetTotalComputeMemoryUsed, size_t, NVNqueue *q) { (void)q; return 0; }
NVN_NOPROTO(nvnQueueGetTotalRayTracingMemoryUsed, size_t, NVNqueue *q) { (void)q; return 0; }
NVN(nvnQueueResetMemoryUsageCounts, void, NVNqueue *q) { (void)q; }
NVN(nvnQueueFlush, void, NVNqueue *q) { (void)q; }
NVN(nvnQueueFinish, void, NVNqueue *q) { dm_thread_native_wait(1); nvn_queue_finish((queue_t *)q); dm_thread_native_wait(0); }

// ---------- Command buffer: record into the game's command memory, perform CPU-visible side effects at submit ----------
#define CB(c) ((cmd_t *)(c))
#define SNAP_OFF(T) ((sizeof(T) + 7) & ~(size_t)7)
// Command memory holds only the records; what strings them together is in the game's control memory (nvn_obj.h ctl_e), as NVN keeps a recording's end, the links between its
// pieces of command memory and its calls of other recordings in control memory (the device reports control memory aligned to 8 bytes, item 0x14, and at least 256 of it, 0x16).
// So nothing is ever written past what GetCommandMemoryUsed reported, which games size and place their command memory by:
// - Tears of the Kingdom (GitHub issue #61) gives each model's prerecorded lists fixed slots of the size a recording of that list measured, slot k at base + size × k, and passes
//   AddCommandMemory max(size, 512) (main+0xbb120). A JUMP written after the last record that fit reached 8 bytes into the next slot, whose first record overwrote its target,
//   and the replay jumped to 0x1000000003 (that CALL record's header) after 8 to 30 minutes of play.
// - Engines that measure scratch recordings to size a model's prerecorded commands against a fixed resource budget (Breath of the Wild, Super Mario Bros. Wonder and its Nintendo
//   Switch 2 Edition, Drag x Drive) counted 8 bytes of END per recording, and 16 per call and per link, that the driver puts in control memory (docs/reference/memory.md,
//   "Model heaps sized by the host's command record sizes").

NVN(nvnCommandBufferInitialize, NVNboolean, NVNcommandBuffer *c, NVNdevice *d) {
    memset(c, 0, sizeof(cmd_t)); CB(c)->magic = MAGIC('C', 'M', 'D', 'B'); CB(c)->dev = d; return 1;
}
NVN(nvnCommandBufferFinalize, void, NVNcommandBuffer *c) { CB(c)->magic = 0; }
NVN(nvnCommandBufferSetMemoryCallback, void, NVNcommandBuffer *c, PFNNVNCOMMANDBUFFERMEMORYCALLBACKPROC cb) { CB(c)->cb = cb; }
NVN(nvnCommandBufferSetMemoryCallbackData, void, NVNcommandBuffer *c, void *d) { CB(c)->cb_data = d; }
static uint8_t *align8(uint8_t *p) { return (uint8_t *)(((uintptr_t)p + 7) & ~(uintptr_t)7); }
// Diagnostic DM_NVN_CMDSTAT=1: every 300 frames log one line of command recording usage -- how many bytes / records were recorded per frame, how large a command memory segment the game gives each time, how many out-of-memory callbacks per frame, how many host-supplied segments,
// and the count and bytes of each command type (to find "how much larger our records are than real-device commands"). Counts only; does not change recording / replay
static struct { int on; uint64_t bytes, recs, grants, grant_bytes, grant_min, grant_max, cbs, hostseg, op_n[256], op_b[256], frame0, waste; } g_cs = { .on = -1 };
static pthread_mutex_t g_cs_mu = PTHREAD_MUTEX_INITIALIZER;
uint64_t dm_nvn_frame_count(void);
static __attribute__((noinline, cold)) int cs_init(void) { g_cs.on = getenv("DM_NVN_CMDSTAT") != NULL; return g_cs.on; }
static inline int cs_on(void) { return __builtin_expect(g_cs.on >= 0, 1) ? g_cs.on : cs_init(); }
static __attribute__((noinline, cold)) void cs_op_on(uint32_t op, uint32_t size) { op &= 0xff; pthread_mutex_lock(&g_cs_mu); g_cs.op_n[op]++; g_cs.op_b[op] += size; pthread_mutex_unlock(&g_cs_mu); }
static inline void cs_op(uint32_t op, uint32_t size) { if (__builtin_expect(cs_on(), 0)) cs_op_on(op, size); }
static void cs_dump(void) {   // Called once per frame (at present)
    if (!cs_on()) return; uint64_t f = dm_nvn_frame_count(); if (f - g_cs.frame0 < 300) return;
    pthread_mutex_lock(&g_cs_mu); double n = (double)(f - g_cs.frame0); char top[700]; int k = 0; uint8_t used[256] = {0};
    for (int r = 0; r < 8; r++) { int bi = -1; for (int i = 0; i < 256; i++) if (!used[i] && g_cs.op_b[i] && (bi < 0 || g_cs.op_b[i] > g_cs.op_b[bi])) bi = i; if (bi < 0) break; used[bi] = 1;
        k += snprintf(top + k, sizeof top - k, " op %d: %.0f × %.0f bytes = %.1f KB;", bi, g_cs.op_n[bi] / n, (double)g_cs.op_b[bi] / (double)g_cs.op_n[bi], g_cs.op_b[bi] / n / 1024.0); }
    LOG("[nvn] command memory up to frame %llu: recorded per frame %.1f KB / %.0f records; segments from the game per frame %.2f, mean %.1f KB each (min %.1f / max %.1f); out-of-memory callbacks per frame %.2f; host-lent segments per frame %.3f; segment tails dropped on a switch per frame %.1f KB | per frame%s",
        (unsigned long long)f, g_cs.bytes / n / 1024.0, g_cs.recs / n, g_cs.grants / n, g_cs.grants ? g_cs.grant_bytes / (double)g_cs.grants / 1024.0 : 0, g_cs.grant_min / 1024.0, g_cs.grant_max / 1024.0, g_cs.cbs / n, g_cs.hostseg / n, g_cs.waste / n / 1024.0, top);
    int on = g_cs.on; memset(&g_cs, 0, sizeof g_cs); g_cs.on = on; g_cs.frame0 = f; pthread_mutex_unlock(&g_cs_mu);
}
static inline __attribute__((always_inline)) void put_hdr(uint8_t *p, uint32_t op, uint32_t size) { op_hdr h = {op, size}; memcpy(p, &h, sizeof h); if (__builtin_expect(op && cs_on(), 0)) cs_op_on(op, size); }
static void ctl_chunk_close(cmd_t *o);
// The recording's first byte in the current segment (cmd_t own_back), and setting it to p when it has none yet
static uint8_t *cmd_own(const cmd_t *o) { return o->own_back ? o->end - o->own_back : NULL; }
static void cmd_own_at(cmd_t *o, uint8_t *p) { if (!o->own_back && p < o->end && (uint64_t)(o->end - p) <= UINT32_MAX) o->own_back = (uint32_t)(o->end - p); }
// New segment: the records the recording in progress has in the old segment become one piece of its control list (written at its next record: ctl_push), and its next record
// opens a piece in the new one
static void cmd_new_segment(cmd_t *o, uint8_t *mem, size_t n) {
    uint8_t *start = align8(mem), *end = mem + n;
    if (o->recording == 1 && o->cur && cs_on() && o->end > o->cur) { pthread_mutex_lock(&g_cs_mu); g_cs.waste += (uint64_t)(o->end - o->cur); pthread_mutex_unlock(&g_cs_mu); }
    if (o->recording) ctl_chunk_close(o);
    o->cur = start; o->end = end; o->own_back = 0;
}
// Host-supplied segment when the game's own command memory runs out: when the game's out-of-memory callback cannot allocate from its command memory pool, it calls AddCommandMemory with an empty pool (p = NULL, n = 0)
// (opening the advanced stats page on the level 88 sorceress save: many list items in one frame, and the original implementation segfaulted here reading NULL+8). Our records are larger than real-device NVN commands, so the budget the game reserved for real-device usage is not necessarily enough,
// so this is not an error state of the game but something we must catch: provide a segment of host memory to keep recording. The segment is replayed in place at submit and reclaimed after being kept for 8 frames (submit is in the same frame as recording or the next one).
// (Do not use the whole game chunk as the range: SMBW sub-allocates many recordings out of one big chunk, and a later grant inside that chunk freed segments still in use.)
// Reclaim follows the game's command memory chunks, not a frame count: the game caches recorded command handles and CALLs them every frame until it re-records them itself (SMBW's object setup handles);
// once a handle was recorded into a host segment, the old "reclaim 8 frames after lending" rewrote the segment while the game still CALLed it (with overflow forced on the Mac, the replay read garbage commands: RGBA16F used as a depth format for a pipeline).
// A segment hangs off the recording that overflowed into it, by that recording's bytes in the game's memory it ran short in: [its first record there, the write position), or, when it
// wrote nothing there, the byte at the write position (cmd_t own). The game only lets a recording write at a position once the list there is dead (when it re-records that
// material in place; packing the next recording right behind by used never touches them). So a segment remembers that guest range and is reclaimed when another recording writes
// records over it, or tries to write a record at a position in it and the record does not fit there (hostseg_written; cmd_alloc): in the game's count (GetCommandMemoryUsed) the record
// goes there, so the list there is dead. Segments overflowing from a host segment keep the same range.
// - A grant over the range is not enough: games grant at least 512 bytes for a list measured smaller and write only its records (Tears of the Kingdom's model lists, max(S, 512); the
//   same pattern in Splatoon Raiders' agl), so a grant for one list can cover the next list, still called. Freeing at the grant lent that list's tail to the next overflow.
// - A record that does not fit claims its position: Pokémon Legends: Z-A, Legends: Arceus and Violet grant 1 KB blocks, and a recording that opens with a 1,400-byte SET_RT overflows
//   before it writes anything; the next recording given that block does the same, so only its attempt shows that the block was given out again (with writes alone, 4,096 segments).
// - The range is in the one segment the recording ran short in: a recording whose callback added memory elsewhere does not own the memory between its first segment and that one.
// The segment pool grows on demand (SMBW opening course: many small command buffers each overflow once per frame, and the old fixed 64 segments × 1 MB ran out within 8 frames); abort only beyond HOSTSEG_CAP in total.
// A segment is HOSTSEG_SZ, with two exceptions (hostseg_size): an empty pool with a length of at most HOSTSEG_SMALL outside a recording gets that much rounded up to HOSTSEG_SMALL
// (Super Mario Odyssey hands out many such 512-byte grants before recording; at 256 KB each, and with no recording to reclaim them by, they reached the cap entering the Wooded
// Kingdom), and a record larger than HOSTSEG_SZ gets a segment that holds it. A free segment is taken again only for a request of its own size; the cap counts every segment's bytes.
// An empty-pool grant outside a recording means the game's own allocator for command memory came back empty. On hardware a null pool cannot be written to, so a game only gets here
// when the host's records outgrew what it measured for them (Odyssey's "DisplayList" heap: docs/reference/memory.md, "Model heaps sized by the host's command record sizes").
// Those segments have no guest range to be reclaimed by, so they are not reclaimed; the cap's abort names the state, and the fix belongs in the record sizes
#define HOSTSEG_SZ (256u << 10)
#define HOSTSEG_SMALL (4u << 10)
#define HOSTSEG_CAP (1u << 30)
uint64_t dm_nvn_frame_count(void);
typedef struct { uint8_t *mem; size_t n; uint64_t frame; int busy; uintptr_t org_lo, org_hi; uint32_t rec_id; } hostseg_t;   // org: the guest range of the recording it hangs off (0 = unknown, never reclaimed); rec_id: the recording that took it
static hostseg_t *g_hostseg; static size_t g_nhostseg, g_caphostseg; static uint64_t g_hostseg_bytes;
static _Atomic int g_hostseg_held;   // busy segments with a guest range: 0 lets hostseg_written return without the lock (no game seen so far lends one from its own pool)
static _Atomic uint32_t g_rec_serial;   // BeginRecording's serials (cmd_t rec_id; one that wraps around to a recording whose segment is still lent only keeps that segment lent)
static pthread_mutex_t g_hostseg_mu = PTHREAD_MUTEX_INITIALIZER;
static size_t hostseg_size(const cmd_t *o, int empty_pool, size_t want) {
    if (empty_pool) return want && want <= HOSTSEG_SMALL && !o->recording ? HOSTSEG_SMALL : HOSTSEG_SZ;
    return want > HOSTSEG_SZ ? (want + 0xfff) & ~(size_t)0xfff : HOSTSEG_SZ;
}
// Take a segment of n bytes: origin = the current recording's guest bytes in the segment it ran short in, [own, write position), at least the byte at own; if the write pointer is already
// in a host segment (overflowing again), keep that segment's origin. A recording that owns no byte there (it starts at the very end of the game's memory, and the game's callback added
// none) has no range, and its segment is not reclaimed. An explicit anchor is the guest command slot for an expanded record kept in host memory.
static uint8_t *hostseg_take(cmd_t *o, size_t n, const uint8_t *anchor, size_t anchor_size) {
    static unsigned total; uint64_t f = dm_nvn_frame_count(); uint8_t *m = NULL;
    if (o && o->recording && !anchor) ctl_chunk_close(o);   // the records written so far count as written before a free segment is chosen
    uintptr_t lo = 0, hi = 0, cur = o ? (uintptr_t)o->cur : 0;
    pthread_mutex_lock(&g_hostseg_mu);
    int in_seg = 0;   // by the segment's end too: a small segment can end where another one starts
    for (size_t i = 0; i < g_nhostseg && cur; i++) if (cur >= (uintptr_t)g_hostseg[i].mem && o->end == g_hostseg[i].mem + g_hostseg[i].n) { lo = g_hostseg[i].org_lo; hi = g_hostseg[i].org_hi; in_seg = 1; break; }
    if (!in_seg && o && o->recording && cur) {
        uintptr_t own = anchor ? (uintptr_t)anchor : cmd_own(o) && (uintptr_t)cmd_own(o) <= cur ? (uintptr_t)cmd_own(o) : cur < (uintptr_t)o->end ? cur : 0;
        if (own) { lo = own; hi = anchor ? lo + anchor_size : cur > lo ? cur : lo + 1; }
        else { static int once; if (!once++) LOG("[RED] NVN command memory: a recording ran short at the very end of the game's memory with no byte of its own there; the segment the host lends it is never reclaimed"); }
    }
    for (size_t i = 0; i < g_nhostseg && !m; i++)
        if (!g_hostseg[i].busy && g_hostseg[i].n == n) { g_hostseg[i] = (hostseg_t){ g_hostseg[i].mem, n, f, 1, lo, hi, o ? o->rec_id : 0 }; m = g_hostseg[i].mem; }
    if (!m && g_hostseg_bytes + n <= HOSTSEG_CAP && (m = malloc(n))) {
        if (g_nhostseg == g_caphostseg) g_hostseg = grow_pool_table(g_hostseg, &g_caphostseg, sizeof *g_hostseg, 64, "host command segment");
        g_hostseg[g_nhostseg++] = (hostseg_t){ m, n, f, 1, lo, hi, o ? o->rec_id : 0 }; g_hostseg_bytes += n;
    }
    if (m && hi > lo) atomic_fetch_add_explicit(&g_hostseg_held, 1, memory_order_relaxed);
    unsigned t = anchor ? 0 : ++total; size_t ns = g_nhostseg; uint64_t bytes = g_hostseg_bytes;
    pthread_mutex_unlock(&g_hostseg_mu);
    if (!m) die("NVN command memory: the game's pool is empty and host-lent segments reached %u MB without being reclaimed by the game's blocks", HOSTSEG_CAP >> 20);
    if (t && (t == 1 || t % 1024 == 0)) LOG("[nvn] the game's command memory ran short, the host lends a segment of %zu KB (%u times so far, frame %llu, segment pool %zu segments, %llu KB)", n >> 10, t, (unsigned long long)f, ns, (unsigned long long)(bytes >> 10));
    return m;
}
// Recording o wrote records at [p, p + n) (a piece it closes: ctl_chunk_close, cmd_alloc), or tried to write one at p (n = 1: cmd_alloc): segments of other recordings whose guest bytes
// these overlap are dead, reclaim them
static void hostseg_written(const cmd_t *o, const uint8_t *p, uint64_t n) {
    if (!n || !atomic_load_explicit(&g_hostseg_held, memory_order_relaxed)) return;
    uintptr_t lo = (uintptr_t)p, hi = lo + n;
    pthread_mutex_lock(&g_hostseg_mu);
    for (size_t i = 0; i < g_nhostseg; i++) {
        hostseg_t *s = &g_hostseg[i];
        if (s->busy && s->org_hi > s->org_lo && s->rec_id != o->rec_id && s->org_hi > lo && s->org_lo < hi) { s->busy = 0; atomic_fetch_sub_explicit(&g_hostseg_held, 1, memory_order_relaxed); }
    }
    pthread_mutex_unlock(&g_hostseg_mu);
}
NVN(nvnCommandBufferAddCommandMemory, void, NVNcommandBuffer *c, const NVNmemoryPool *p, ptrdiff_t off, size_t n) {
    const pool_t *pl = (const pool_t *)p;
    if (pl) __atomic_store_n(&CB(c)->cmd_size, n, __ATOMIC_RELAXED);   // GetCommandMemorySize: the memory the game added, whether the host records into it or into a segment it lends
    // Real grants may be only 40/56 bytes. Keep their guest storage so overflow has an origin to reclaim when another recording writes there, not merely on a regrant.
    // Accept a record header; cmd_alloc checks whether each full record fits.
    if (!pl || n < sizeof(op_hdr)) { if (cs_on()) { pthread_mutex_lock(&g_cs_mu); g_cs.hostseg++; pthread_mutex_unlock(&g_cs_mu); } size_t sz = hostseg_size(CB(c), !pl, n); cmd_new_segment(CB(c), hostseg_take(CB(c), sz, NULL, 0), sz); return; }
    if (!pl->mem) { LOG("[RED] AddCommandMemory: pool has no CPU storage"); return; }
    vpool_taken(pl);
    if (cs_on()) { pthread_mutex_lock(&g_cs_mu); g_cs.grants++; g_cs.grant_bytes += n; if (!g_cs.grant_min || n < g_cs.grant_min) g_cs.grant_min = n; if (n > g_cs.grant_max) g_cs.grant_max = n; pthread_mutex_unlock(&g_cs_mu); }
    { static int cblog = -1; if (cblog < 0) cblog = getenv("DM_NVN_CBLOG") != NULL; static uint64_t ng; if (cblog && (++ng <= 60 || ng % 500 == 0)) LOG("[nvn] AddCommandMemory #%llu cmd=%p pool %p +%#lx length %#zx (recording %d)", (unsigned long long)ng, (void *)c, (const void *)pl, (long)off, n, CB(c)->recording); }
    cmd_new_segment(CB(c), pl->mem + off, n);
    CB(c)->used = 0;   // GetCommandMemoryUsed counts from the start of the memory the game last added, across recordings (see there)
}
// Control memory: each recording's control list (nvn_obj.h ctl_e). A non-final entry is written only with 8 bytes left after it, so a list cut off by new control memory can always
// be linked on (CTL_LINK) from where it stopped, whether the game added the memory from its callback or on its own.
static void ctl_set(cmd_t *o, uint8_t *m, size_t n) {
    uint8_t *a = m ? align8(m) : NULL; size_t pad = (size_t)(a - m); n = a && n > pad ? (n - pad) & ~(size_t)7 : 0;
    if (n > 0xfffffff8u) n = 0xfffffff8u;
    if (o->ctl_list && o->ctl_mem) {
        if (n < 8) return;   // nothing to link to: the list goes on in the old block's reserved bytes, and the next entry asks for memory again
        uint64_t e = ctl_e(CTL_LINK, a, 0); memcpy(o->ctl_mem + o->ctl_used, &e, 8);
    }
    o->ctl_mem = a; o->ctl_size = (uint32_t)n; o->ctl_used = 0;
}
// Control memory the host lends when the game's callback gives none (or none is set): never reclaimed, as nothing tells when the game is done with the handles listed in it. On hardware
// recording stops there, so a game only gets here if the host needs more control memory than the driver would
#define CTLSEG_SZ (64u << 10)
static uint8_t *ctlseg_take(void) {
    static uint64_t bytes; static pthread_mutex_t mu = PTHREAD_MUTEX_INITIALIZER;
    pthread_mutex_lock(&mu); uint64_t b = bytes += CTLSEG_SZ; pthread_mutex_unlock(&mu);
    if (b > (256u << 20)) die("NVN control memory: the game gives none and host-lent control memory reached 256 MB");
    uint8_t *m = malloc(CTLSEG_SZ); if (!m) die("NVN control memory: cannot lend a block");
    if (b == CTLSEG_SZ || b % (16u << 20) == 0) LOG("[nvn] the game gave no control memory when asked, the host lends a block (%llu KB so far)", (unsigned long long)(b >> 10));
    return m;
}
static void ctl_put(cmd_t *o, uint64_t e) {
    uint32_t need = e & CTL_LAST ? 8 : 16;
    for (int tries = 0; !o->ctl_mem || o->ctl_size - o->ctl_used < need; tries++) {
        if (!o->cb || tries == 2) { ctl_set(o, ctlseg_take(), CTLSEG_SZ); break; }
        o->cb((NVNcommandBuffer *)o, NVN_COMMAND_BUFFER_MEMORY_EVENT_OUT_OF_CONTROL_MEMORY, need, o->cb_data);
    }
    uint8_t *p = o->ctl_mem + o->ctl_used;
    // ctlseg_take aborts on allocation failure; otherwise the loop requires non-null ctl_mem with room for this entry. The analyzer loses the allocator's check in the SBT test.
    memcpy(p, &e, 8);   // NOLINT(clang-analyzer-unix.cstring.NullArg)
    o->ctl_used += 8;
    if (!o->ctl_list) o->ctl_list = p;   // the list's first entry is the recording's handle
}
// Entries wait in ctl_q: the newest until the next one shows whether it is the last; one closed by a segment switch until host code writes it (ctl_flush), not inside AddCommandMemory
static void ctl_push(cmd_t *o, uint64_t e) {
    if (o->ctl_q[1]) { ctl_put(o, o->ctl_q[0]); o->ctl_q[0] = o->ctl_q[1]; o->ctl_q[1] = 0; }
    o->ctl_q[o->ctl_q[0] ? 1 : 0] = e;
}
static void ctl_flush(cmd_t *o) { if (o->ctl_q[1]) { ctl_put(o, o->ctl_q[0]); o->ctl_q[0] = o->ctl_q[1]; o->ctl_q[1] = 0; } }
static void ctl_chunk_close(cmd_t *o) {
    if (o->chunk && o->cur > o->chunk) { hostseg_written(o, o->chunk, (uint64_t)(o->cur - o->chunk)); ctl_push(o, ctl_e(CTL_CHUNK, o->chunk, (uint64_t)(o->cur - o->chunk))); }
    o->chunk = NULL;
}
NVN(nvnCommandBufferAddControlMemory, void, NVNcommandBuffer *c, void *m, size_t n) { ctl_set(CB(c), m, n); }
// Get space for one record; if not enough, call back into the game per the NVN convention to add command memory. The record joins the recording's open piece of the control list
static __attribute__((noinline, cold)) uint8_t *cmd_alloc_slow(cmd_t *o, uint32_t size) {
    for (int tries = 0; !o->cur || o->cur + size > o->end; tries++) {
        // The record goes here in the game's count, though it does not fit: a lent segment hanging off this position belongs to a dead list (see hostseg_take)
        if (o->recording && o->cur && o->cur < o->end) { cmd_own_at(o, o->cur); hostseg_written(o, o->cur, 1); }
        // The game's callback cannot supply enough (newer-SDK games hand out small chunks sized for real-device commands, or disable the callback and manage memory themselves): continue recording in a host segment instead of aborting
        if (!o->cb || tries == 2) {
            static int once; if (!once++) LOG("[nvn] command memory: the game's callback did not add enough (cb=%p, need %u bytes), using a host-lent segment", (void *)o->cb, size);
            size_t sz = hostseg_size(o, 0, size); cmd_new_segment(o, hostseg_take(o, sz, NULL, 0), sz); break;
        }
        if (cs_on()) { pthread_mutex_lock(&g_cs_mu); g_cs.cbs++; pthread_mutex_unlock(&g_cs_mu); }
        { static int cblog = -1; if (cblog < 0) cblog = getenv("DM_NVN_CBLOG") != NULL; static uint64_t ncb;
          if (cblog && (++ncb <= 40 || ncb % 1000 == 0)) LOG("[nvn] command memory callback #%llu cmd=%p need %u (used in this segment %ld)", (unsigned long long)ncb, (void *)o, size, o->cur && o->end ? (long)(o->cur - (o->end - 1)) : -1L); }
        o->cb((NVNcommandBuffer *)o, NVN_COMMAND_BUFFER_MEMORY_EVENT_OUT_OF_COMMAND_MEMORY, size, o->cb_data);
    }
    if (cs_on()) { pthread_mutex_lock(&g_cs_mu); g_cs.bytes += size; g_cs.recs++; pthread_mutex_unlock(&g_cs_mu); }
    uint8_t *p = o->cur; o->cur += size; o->used += size; put_hdr(p, 0, size);
    if (o->recording == 2) { o->begin = p; o->recording = 1; }
    if (o->recording) cmd_own_at(o, p);
    if (o->recording) {
        if (o->chunk && (uint64_t)(o->cur - o->chunk) > CTL_CHUNK_MAX) { if (p > o->chunk) { hostseg_written(o, o->chunk, (uint64_t)(p - o->chunk)); ctl_push(o, ctl_e(CTL_CHUNK, o->chunk, (uint64_t)(p - o->chunk))); } o->chunk = NULL; }
        if (size > CTL_CHUNK_MAX) { hostseg_written(o, p, size); ctl_push(o, ctl_e(CTL_CHUNK, p, CTL_ONE)); }   // a record longer than a piece can say gets an entry of its own
        else if (!o->chunk) o->chunk = p;
        ctl_flush(o);
    }
    return p;
}
static inline __attribute__((always_inline)) uint8_t *cmd_alloc(cmd_t *o, uint32_t size) {
    size = (size + 7) & ~7u;
    uint8_t *p = o->cur;
    if (__builtin_expect(o->recording == 1 && p && p < o->end && (size_t)(o->end - p) >= size && o->chunk && o->own_back && !o->ctl_q[1] && !cs_on() && (uint64_t)(p - o->chunk) + size <= CTL_CHUNK_MAX, 1)) {
        o->cur = p + size;
        o->used += size;
        return p;
    }
    return cmd_alloc_slow(o, size);
}
// A recording starts with its first command, as in NVN: no BEGIN record, and an empty recording takes no command memory, only its control entry. Games size command memory by
// GetCommandMemoryUsed (nvn_obj.h draw_rec): Breath of the Wild sums one scratch recording per mesh and per shape and render pass into each model's prerecorded commands, and with an
// 8-byte BEGIN on each of several hundred recordings a model came out a 4 KB page over its resource size table entry
NVN(nvnCommandBufferBeginRecording, void, NVNcommandBuffer *c) {
    cmd_t *o = CB(c);
    if (o->recording) LOG("[RED] BeginRecording re-entered");
    o->recording = 2;   // 2: recording, no command yet (cmd_alloc sets begin)
    o->rec_id = atomic_fetch_add_explicit(&g_rec_serial, 1, memory_order_relaxed) + 1;
    o->chunk = NULL; o->ctl_list = NULL; o->ctl_q[0] = o->ctl_q[1] = 0; o->own_back = 0;
}
// The recording's last entry carries CTL_LAST; an empty recording's list is one empty piece. The handle is the list's first entry
NVN(nvnCommandBufferEndRecording, NVNcommandHandle, NVNcommandBuffer *c) {
    cmd_t *o = CB(c);
    ctl_chunk_close(o);
    if (!o->ctl_q[0]) o->ctl_q[0] = ctl_e(CTL_CHUNK, NULL, 0);
    ctl_flush(o); ctl_put(o, o->ctl_q[0] | CTL_LAST); o->ctl_q[0] = 0;
    uint8_t *h = o->ctl_list; o->ctl_list = NULL; o->recording = 0;
    return (NVNcommandHandle)h;
}
NVN(nvnCommandBufferIsRecording, NVNboolean, const NVNcommandBuffer *c) { return ((const cmd_t *)c)->recording != 0; }
// The pieces of a recording's control list in order (CTL_CHUNK entries, following links); NULL past the last. A handle that is not a list gives a red line and no pieces
typedef struct { const uint8_t *e; int done; } ctl_iter;
static int ctl_next(ctl_iter *it, uint64_t *out) {
    for (int links = 0; !it->done && links < 1024; links++) {
        uint64_t v; memcpy(&v, it->e, 8);
        if (ctl_kind(v) == CTL_LINK) { it->e = ctl_addr(v); continue; }
        if (ctl_kind(v) != CTL_CHUNK && ctl_kind(v) != CTL_SYNC) { LOG("[RED] NVN command list: control entry %#llx at %p is no piece", (unsigned long long)v, (const void *)it->e); it->done = 1; return 0; }
        it->e += 8; it->done = !!(v & CTL_LAST); *out = v & ~CTL_LAST; return 1;
    }
    if (!it->done) { LOG("[RED] NVN command list: more than 1024 links in a row at %p", (const void *)it->e); it->done = 1; }
    return 0;
}
static int ctl_handle_ok(NVNcommandHandle h) {
    if (h && !(h & 7) && !(h >> 47)) return 1;
    LOG("[RED] CallCommands / CopyCommands: handle %#llx is no command list", (unsigned long long)h); return 0;
}
// The record at p in a piece [ctl_addr(v), pe) of list, into h; 0 at the piece's end, or when the record there does not fit in what is left of the piece. A piece's bytes are
// what its command memory holds when they are read, as the GPU runs a command set's bytes at submit: a game may record over a called recording before the list that called it is
// submitted, and then the piece holds the head of other records. Advance Wars 1+2's Unity rendering plugin (main+0x1545800) rotates three command buffers, each re-adding its own
// block from the start for every render event after a SyncWait on the fence it recorded there last; with four events in a frame the wait is on a fence in the frame's list, not
// submitted yet, so it returns (on the console too: Unity does not submit between events, and a wait that held would stop the game) and the block's 16-byte fence-only recording
// became the head of a 504-byte SET_RT. The records that fit run and the piece ends at the first that does not, where the GPU would run part of it (docs/reference/nvn-objects.md,
// "A called recording recorded over before its caller is submitted")
static __attribute__((noinline, cold)) int nvn_piece_record_bad(const void *list, uint64_t v, const uint8_t *p, const uint8_t *pe, const op_hdr *h) {
    static _Atomic uint64_t n; uint64_t k = atomic_fetch_add(&n, 1) + 1;
    if (k <= 8 || k % 1000 == 0)
        LOG("[RED] NVN command list %p: record {op %u, size %u} at %p, %zu bytes into its piece of %zu at %p, does not fit: the piece was recorded over after it was called; the rest of the piece is skipped (%llu so far)",
            list, h->op, h->size, (const void *)p, (size_t)(p - ctl_addr(v)), (size_t)(pe - ctl_addr(v)), (const void *)ctl_addr(v), (unsigned long long)k);
    return 0;
}
static inline __attribute__((always_inline)) int nvn_piece_record(const void *list, uint64_t v, const uint8_t *p, const uint8_t *pe, op_hdr *h) {
    if (__builtin_expect(p >= pe, 0)) return 0;
    size_t rem = (size_t)(pe - p);
    if (__builtin_expect(rem < 8u, 0)) { memset(h, 0, sizeof *h); return nvn_piece_record_bad(list, v, p, pe, h); }
    memcpy(h, p, sizeof *h);
    uint32_t sz = h->size;
    if (__builtin_expect((size_t)(sz - 8u) <= rem - 8u && !(sz & 7u), 1)) return 1;
    return nvn_piece_record_bad(list, v, p, pe, h);
}
// In real NVN (verified in SDK 1.6.0 subsdk1: 0x7c3ec / 0x7c668), FenceSync and WaitSync write control-memory tokens (opcodes 5 / 6), never command memory.
// Recording them as CTL_SYNC entries keeps command memory untouched, so a game that fences its command buffer inside its OUT_OF_COMMAND_MEMORY callback before adding memory
// (Cars 3: Driven to Win, main+0x556e8) does not re-enter the callback in infinite recursion.
static void cmd_emit_sync(cmd_t *o, uint32_t op, const NVNsync *s) {
    uintptr_t a = (uintptr_t)s;
    if (o->recording && !(a & 7) && !(a >> 47)) {
        ctl_chunk_close(o);
        ctl_push(o, ctl_e(CTL_SYNC, s, op == OP_WAIT_SYNC ? CTL_SYNC_WAIT : CTL_SYNC_FENCE));
        ctl_flush(o);
        return;
    }
    uint8_t *p = cmd_alloc(o, 16); put_hdr(p, op, 16); memcpy(p + 8, &s, 8);
}
// CallCommands: the called recording's pieces join the caller's list (its records run in place at submit: what its command memory holds then, nvn_piece_record; its control
// memory may be given out again at once). It takes no command memory
NVN(nvnCommandBufferCallCommands, void, NVNcommandBuffer *c, int n, const NVNcommandHandle *h) {
    cmd_t *o = CB(c);
    if (__builtin_expect(!o->recording, 0)) { LOG("[RED] CallCommands outside a recording"); return; }
    if (n <= 0) return;
    ctl_chunk_close(o);
    for (int i = 0; i < n; i++) {
        NVNcommandHandle hi = h[i];
        if (__builtin_expect(!hi || (hi & 7) || (hi >> 47), 0)) { ctl_handle_ok(hi); continue; }
        uint64_t v0; memcpy(&v0, (const uint8_t *)(uintptr_t)hi, 8);
        if (__builtin_expect((v0 & CTL_LAST) && ctl_kind(v0) == CTL_CHUNK, 1)) {
            uint64_t e = v0 & ~CTL_LAST;
            if (ctl_len(e)) {
                if (__builtin_expect(o->ctl_q[0] && !o->ctl_q[1] && o->ctl_mem && o->ctl_size - o->ctl_used >= 16, 1)) {
                    uint8_t *dst = o->ctl_mem + o->ctl_used;
                    memcpy(dst, &o->ctl_q[0], 8);
                    o->ctl_used += 8;
                    if (!o->ctl_list) o->ctl_list = dst;
                    o->ctl_q[0] = e;
                } else {
                    ctl_push(o, e); ctl_flush(o);
                }
            }
            continue;
        }
        ctl_iter it = { (const uint8_t *)(uintptr_t)hi, 0 }; uint64_t v;
        while (ctl_next(&it, &v)) if (ctl_kind(v) == CTL_SYNC || ctl_len(v)) { ctl_push(o, v); ctl_flush(o); }
    }
}
// CopyCommands: the called recording's records are copied into the caller's command memory, as the driver copies the GPU commands; the source may be recorded over at once
NVN(nvnCommandBufferCopyCommands, void, NVNcommandBuffer *c, int n, const NVNcommandHandle *h) {
    cmd_t *o = CB(c);
    if (!o->recording) { LOG("[RED] CopyCommands outside a recording"); return; }
    for (int i = 0; i < n; i++) {
        if (!ctl_handle_ok(h[i])) continue;
        ctl_iter it = { (const uint8_t *)(uintptr_t)h[i], 0 }; uint64_t v; op_hdr r;
        while (ctl_next(&it, &v)) {
            if (ctl_kind(v) == CTL_SYNC) { cmd_emit_sync(o, ctl_len(v) == CTL_SYNC_WAIT ? OP_WAIT_SYNC : OP_FENCE_SYNC, (const NVNsync *)ctl_addr(v)); continue; }
            for (const uint8_t *p = ctl_addr(v), *pe = p + ctl_chunk_bytes(v); nvn_piece_record((const void *)(uintptr_t)h[i], v, p, pe, &r); p += r.size) {
                uint8_t *d = cmd_alloc(o, r.size); memcpy(d, p, r.size); cs_op(r.op, r.size);
            }
        }
    }
}
static size_t rec_expand(const uint8_t *rec_, uint8_t *out);
// Its records in order, ending in OP_END
uint8_t *nvn_rec_linear(uint64_t handle, size_t *len) {
    size_t n = 0, cap = 4096; uint8_t *buf = malloc(cap);
    if (!buf) die("NVN command list: out of memory for a linear copy");
    ctl_iter it = { (const uint8_t *)(uintptr_t)handle, 0 }; uint64_t v;
    while (ctl_next(&it, &v)) {
        if (ctl_kind(v) == CTL_SYNC) {
            if (n + 24 > cap) { uint8_t *nb = realloc(buf, cap = (n + 24) * 2); if (!nb) die("NVN command list: out of memory for a linear copy"); buf = nb; }
            const void *s = ctl_addr(v);
            put_hdr(buf + n, ctl_len(v) == CTL_SYNC_WAIT ? OP_WAIT_SYNC : OP_FENCE_SYNC, 16);
            memcpy(buf + n + 8, &s, 8); n += 16;
            continue;
        }
        size_t k = ctl_chunk_bytes(v), want = n + k + 8;
        if (want > cap) { uint8_t *nb = realloc(buf, cap = want * 2); if (!nb) die("NVN command list: out of memory for a linear copy"); buf = nb; }
        if (!k) continue;
        op_hdr h;
        for (const uint8_t *p = ctl_addr(v), *pe = p + k; nvn_piece_record((const void *)(uintptr_t)handle, v, p, pe, &h); ) {   // compact records expanded, as the queue's flatten does
            uint8_t x[REC_EXPAND_MAX] __attribute__((aligned(8))); const uint8_t *src = p; size_t m = h.size;
            if (rec_compact(h.op)) { m = rec_expand(p, x); src = x; }
            if (n + m + 8 > cap) { uint8_t *nb = realloc(buf, cap = (n + m + 8) * 2); if (!nb) die("NVN command list: out of memory for a linear copy"); buf = nb; }
            memcpy(buf + n, src, m); n += m; p += h.size;
        }
    }
    put_hdr(buf + n, OP_END, 8); n += 8;
    if (len) *len = n;
    return buf;
}
NVN(nvnCommandBufferWaitEvent, void, NVNcommandBuffer *c, const NVNevent *e, NVNeventWaitMode mode, uint32_t value) {
    uint8_t *p=cmd_alloc(CB(c),24); put_hdr(p,OP_WAIT_EVENT,24); volatile uint32_t *word=((const ev_t *)e)->val; uint32_t m=mode;
    memcpy(p+8,&word,8); memcpy(p+16,&m,4); memcpy(p+20,&value,4);
}
NVN(nvnCommandBufferWaitSync, void, NVNcommandBuffer *c, const NVNsync *s) {
    cmd_emit_sync(CB(c), OP_WAIT_SYNC, s);
}
NVN(nvnCommandBufferSignalEvent, void, NVNcommandBuffer *c, const NVNevent *e, NVNeventSignalMode m, NVNeventSignalLocation loc, int flags, uint32_t v) {
    (void)loc; (void)flags;
    uint8_t *p = cmd_alloc(CB(c), 24); put_hdr(p, OP_SIGNAL_EVENT, 24);
    const ev_t *ev = (const ev_t *)e; volatile uint32_t *val = ev->val; uint32_t mm = m;
    memcpy(p + 8, &val, 8); memcpy(p + 16, &mm, 4); memcpy(p + 20, &v, 4);
}
// A fence recorded in a command buffer: mark the sync recorded (so SyncWait before submit returns FAILED rather than ALREADY_SIGNALED); submission replaces it with a logical receipt (OP_FENCE_SYNC)
// Unreal Engine's NVN RHI fences its command buffers this way (Octopath Traveler 0); Pokémon Legends: Z-A fences once a frame this way and waits on it; CryEngine's SBufferPool polls it before submit
NVN(nvnCommandBufferFenceSync, void, NVNcommandBuffer *c, NVNsync *s, NVNsyncCondition cond, int flags) {
    (void)cond; (void)flags;
    nvn_sync_record((sync_t *)s);
    cmd_emit_sync(CB(c), OP_FENCE_SYNC, s);
}
NVN(nvnCommandBufferResetCounter, void, NVNcommandBuffer *c, NVNcounterType t) {
    uint8_t *p = cmd_alloc(CB(c), 16); put_hdr(p, OP_RESET_COUNTER, 16); uint64_t tt = t; memcpy(p + 8, &tt, 8);
}
NVN(nvnCommandBufferReportCounter, void, NVNcommandBuffer *c, NVNcounterType t, NVNbufferAddress a) {
    uint8_t *p = cmd_alloc(CB(c), 24); put_hdr(p, OP_REPORT_COUNTER, 24); uint64_t tt = t; memcpy(p + 8, &tt, 8); memcpy(p + 16, &a, 8);
}
NVN(nvnCommandBufferCopyBufferToBuffer, void, NVNcommandBuffer *c, NVNbufferAddress src, NVNbufferAddress dst, size_t n, int flags) {
    (void)flags;
    uint8_t *p = cmd_alloc(CB(c), 32); put_hdr(p, OP_COPY_B2B, 32); uint64_t nn = n;
    memcpy(p + 8, &src, 8); memcpy(p + 16, &dst, 8); memcpy(p + 24, &nn, 8);
}
// uniform update: the data is copied into command memory at record time (NVN semantics: the caller may modify the original data after recording) and written into the buffer at submit.
// Split an overflowing update so no single cmd_alloc exceeds NVN_DEVICE_INFO_COMMAND_BUFFER_MIN_COMMAND_SIZE (512 B): real NVN splits inline pushbuffer data, and games whose
// OUT_OF_COMMAND_MEMORY callback wraps only when remaining < minCommandSize (Cars 3: Driven to Win, main+0x55764) re-grant a 512..1879 B tail instead of wrapping if asked for more.
NVN(nvnCommandBufferUpdateUniformBuffer, void, NVNcommandBuffer *c, NVNbufferAddress buf, size_t bufsz, ptrdiff_t off, size_t n, const void *data) {
    (void)bufsz;
    cmd_t *o = CB(c);
    const uint8_t *src = (const uint8_t *)data;
    uint64_t dst = buf + (uint64_t)off;
    do {
        size_t chunk = n;
        size_t avail = o->cur && o->end > o->cur ? (size_t)(o->end - o->cur) : 0;
        if (o->cb && chunk > 480 && (24 + ((chunk + 7) & ~(size_t)7)) > avail)
            chunk = avail >= 512 ? ((avail - 24) & ~(size_t)7) : 480;
        uint32_t sz = (uint32_t)((24 + chunk + 7) & ~(size_t)7);
        uint8_t *p = cmd_alloc(o, sz); put_hdr(p, OP_UPDATE_UB, sz);
        uint64_t nn = chunk;
        memcpy(p + 8, &dst, 8); memcpy(p + 16, &nn, 8);
        if (chunk) memcpy(p + 24, src, chunk);
        dst += chunk; src += chunk; n -= chunk;
    } while (n);
}

// ---------- Render commands: parameters are recorded into command memory in the payload format of nvn_obj.h; for replay see nvn_mtl.m ----------
static void *rec(NVNcommandBuffer *c, uint32_t op, size_t payload) {
    uint32_t sz = (uint32_t)((8 + payload + 7) & ~(size_t)7);
    uint8_t *p = cmd_alloc(CB(c), sz); put_hdr(p, op, sz);
    memset(p + 8, 0, sz - 8);
    return p + 8;
}
#define REC(c, OP, T) ((T *)rec((c), (OP), sizeof(T)))
// Binding records with arrays are allocated by the actual count: prefix fields + n elements (the replay side reads only the first n). Previously they were recorded at fixed length for the maximum count (bind vertex buffers 272 bytes, bind textures / samplers 280 bytes,
// while there are usually only 1–2 in practice), and the empty tail took 40–50% of the command bytes per frame; the advanced stats page of the level 88 sorceress recorded 12.5 MB per frame, using up the game's own command memory pool (about 105 segments x 128 KB per frame)
#define RECN(c, OP, T, ARR, N) ((T *)rec((c), (OP), offsetof(T, ARR) + sizeof(((T *)0)->ARR[0]) * (size_t)(N)))
// Compact records (nvn_obj.h OPC_*): what a game records per mesh and per pass, in no more bytes than the driver's command where the 8-byte header allows. Measured against the NVN2
// driver of Ocarina of Time's sdk, run in an emulator on a command buffer of its own layout (bytes of command memory, driver / canonical host record → compact):
//   DrawArrays 16 / 32 → 16, DrawElements 24 / 40 → 24, DrawElementsBaseVertex 48-72 / 40 → 24, DrawArraysInstanced 24 / 32 → 24, DrawElementsInstanced 48 / 40 → 32,
//   DrawElementsIndirect 36 / 64 → 24, SetViewports (one) 36 / 400 → 24, SetStencilRef 8 / 32 → 8, BindImage 20 / 40 → 16, BindTextures (two) 28 / 48 → 16,
//   BindStorageBuffer 20 / 32 → 24, BindUniformBuffers (two) 24 / 48 → 32, BindVertexBuffers (two) 40 / 48 → 32, BindVertexAttribState (four) 24 / 32 → 24,
//   BindVertexStreamState (two) 24 / 32 → 24.
// Not compact, as their canonical record is at the header's floor or must keep its layout: BindTexture (24, its handle 16 bytes in for engines that patch it, see there; driver 16),
// BindUniformBuffer (24; 20), BindDepthStencilState (16 + 8; 8), BindColorState (16; 12), SetScissor (24; 12), SetPrimitiveRestart (16; 12), SetBlendColor (24; 20).
// Tests set g_rec_compact to 0 to record the canonical forms and compare them with the expanded compact ones
static int g_rec_compact = 1;
static inline __attribute__((always_inline)) uint8_t *crec_raw(NVNcommandBuffer *c, uint32_t opc, uint32_t args, size_t payload) {
    uint32_t sz = (uint32_t)((8 + payload + 7) & ~(size_t)7);
    uint8_t *p = cmd_alloc(CB(c), sz); put_hdr(p, opc | args << 8, sz);
    size_t pad = (size_t)sz - 8 - payload;
    if (pad) memset(p + 8 + payload, 0, pad);
    return p + 8;
}
static inline __attribute__((always_inline)) void put32(uint8_t **q, uint32_t v) { memcpy(*q, &v, 4); *q += 4; }
static inline __attribute__((always_inline)) void put64(uint8_t **q, uint64_t v) { memcpy(*q, &v, 8); *q += 8; }
// Draws carry the indirect / multi-draw fields (ind onwards) only when they use them: a plain indexed draw record is 0x28 bytes instead of 0x40 (nvn_obj.h draw_rec)
static void rec_draw(NVNcommandBuffer *c, p_draw d) {
    if (g_rec_compact && !d.mdi_cnt && (uint32_t)d.prim < 0x100) {
        uint8_t *q;
        if (d.ind) { q = crec_raw(c, OPC_DRAW_IND, (uint32_t)d.prim, 8); put64(&q, d.ind); return; }
        if (d.instances == 1 && !d.base_instance) { q = crec_raw(c, OPC_DRAW, (uint32_t)d.prim, 8); put32(&q, (uint32_t)d.first); put32(&q, (uint32_t)d.count); return; }
        q = crec_raw(c, OPC_DRAW_INST, (uint32_t)d.prim, 16); put32(&q, (uint32_t)d.first); put32(&q, (uint32_t)d.count); put32(&q, (uint32_t)d.base_instance); put32(&q, (uint32_t)d.instances); return;
    }
    size_t n = d.ind || d.mdi_cnt ? sizeof d : offsetof(p_draw, ind); memcpy(rec(c, OP_DRAW, n), &d, n);
}
static void rec_draw_idx(NVNcommandBuffer *c, p_draw_idx d) {
    if (g_rec_compact && !d.mdi_cnt && (uint32_t)d.prim < 0x100 && (uint32_t)d.itype < 0x100) {
        uint32_t a = (uint32_t)d.prim | (uint32_t)d.itype << 8; uint8_t *q;
        if (d.ind) { if (d.count || d.base_vertex || d.base_instance || d.instances != 1) goto full; q = crec_raw(c, OPC_DRAW_IDX_IND, a, 16); put64(&q, d.ibuf); put64(&q, d.ind); return; }
        if (d.instances == 1 && !d.base_instance) { q = crec_raw(c, OPC_DRAW_IDX, a, 16); put32(&q, (uint32_t)d.count); put32(&q, (uint32_t)d.base_vertex); put64(&q, d.ibuf); return; }
        q = crec_raw(c, OPC_DRAW_IDX_INST, a, 24); put32(&q, (uint32_t)d.count); put32(&q, (uint32_t)d.base_vertex); put32(&q, (uint32_t)d.base_instance); put32(&q, (uint32_t)d.instances); put64(&q, d.ibuf); return;
    }
full:;
    size_t n = d.ind || d.mdi_cnt ? sizeof d : offsetof(p_draw_idx, ind); memcpy(rec(c, OP_DRAW_IDX, n), &d, n);
}
// A compact record's canonical records, written to out (at least REC_EXPAND_MAX bytes); returns their bytes
static inline uint8_t *xrec_raw(uint8_t *out, size_t *n, uint32_t op, size_t payload) {
    uint32_t sz = (uint32_t)((8 + payload + 7) & ~(size_t)7); uint8_t *p = out + *n;
    if (__builtin_expect(*n + sz > REC_EXPAND_MAX, 0)) die("NVN compact record: its expansion exceeds REC_EXPAND_MAX");
    op_hdr h = {op, sz}; memcpy(p, &h, 8); *n += sz; return p + 8;
}
static inline uint8_t *xrec(uint8_t *out, size_t *n, uint32_t op, size_t payload) {
    uint32_t sz = (uint32_t)((8 + payload + 7) & ~(size_t)7); uint8_t *p = out + *n;
    if (__builtin_expect(*n + sz > REC_EXPAND_MAX, 0)) die("NVN compact record: its expansion exceeds REC_EXPAND_MAX");
    op_hdr h = {op, sz}; memcpy(p, &h, 8); memset(p + 8, 0, sz - 8); *n += sz; return p + 8;
}
static inline uint32_t get32(const uint8_t **q) { uint32_t v; memcpy(&v, *q, 4); *q += 4; return v; }
static inline uint64_t get64(const uint8_t **q) { uint64_t v; memcpy(&v, *q, 8); *q += 8; return v; }
static __attribute__((noinline)) size_t rec_expand_other(op_hdr h, const uint8_t *rec_, uint8_t *out) {
    uint32_t a = h.op >> 8; const uint8_t *q = rec_ + 8; size_t n = 0;
    switch (h.op & 0xff) {
    case OPC_DRAW: case OPC_DRAW_INST: case OPC_DRAW_IND: {
        p_draw d = { .prim = (int32_t)(a & 0xff), .instances = 1 };
        if ((h.op & 0xff) == OPC_DRAW_IND) d.ind = get64(&q);
        else { d.first = (int32_t)get32(&q); d.count = (int32_t)get32(&q); if ((h.op & 0xff) == OPC_DRAW_INST) { d.base_instance = (int32_t)get32(&q); d.instances = (int32_t)get32(&q); } }
        size_t k = d.ind ? sizeof d : offsetof(p_draw, ind); memcpy(xrec_raw(out, &n, OP_DRAW, k), &d, k); break; }
    case OPC_DRAW_IDX: case OPC_DRAW_IDX_INST: case OPC_DRAW_IDX_IND: {
        p_draw_idx d = { .prim = (int32_t)(a & 0xff), .itype = (int32_t)(a >> 8 & 0xff), .instances = 1 };
        if ((h.op & 0xff) == OPC_DRAW_IDX_IND) { d.ibuf = get64(&q); d.ind = get64(&q); }
        else { d.count = (int32_t)get32(&q); d.base_vertex = (int32_t)get32(&q); if ((h.op & 0xff) == OPC_DRAW_IDX_INST) { d.base_instance = (int32_t)get32(&q); d.instances = (int32_t)get32(&q); } d.ibuf = get64(&q); }
        size_t k = d.ind ? sizeof d : offsetof(p_draw_idx, ind); memcpy(xrec_raw(out, &n, OP_DRAW_IDX, k), &d, k); break; }
    case OPC_VIEWPORTS: {
        p_viewports *r = (p_viewports *)xrec(out, &n, OP_VIEWPORTS, sizeof *r); r->first = (int32_t)(a & 0xff); r->n = (int32_t)(a >> 8 & 0xff); r->origin = (uint8_t)(a >> 16 & 3);
        for (int i = 0; i < r->n; i++) { memcpy(r->v[i], q, 16); q += 16; }
        break; }
    case OPC_STENCIL: {
        p_stencil s = { .face = (int32_t)(a & 3), .which = (int32_t)(a >> 2 & 3) }; int32_t v = (int32_t)(a >> 4);
        if (s.which == 0) s.value_mask = v; else if (s.which == 1) s.mask = v; else s.ref = v;
        uint8_t *dst = xrec_raw(out, &n, OP_STENCIL, sizeof s); memcpy(dst, &s, sizeof s); memset(dst + sizeof s, 0, 4); break; }
    case OPC_HANDLES: {
        int cnt = (int)(a >> 17 & 0x3f);
        p_bind_handles *r = (p_bind_handles *)xrec_raw(out, &n, a & 0x3f, offsetof(p_bind_handles, h) + 8 * (size_t)cnt);
        r->stage = (int32_t)(a >> 6 & 7); r->first = (int32_t)(a >> 9 & 0xff); r->n = cnt; r->defer = 0; r->src = 0;
        for (int i = 0; i < cnt; i++) r->h[i] = get32(&q);
        break; }
    case OPC_BUFS: {
        uint32_t op = a & 0x3f, st = a >> 6 & 7, first = a >> 9 & 0xff, cnt = a >> 17 & 0x3f;
        for (uint32_t i = 0; i < cnt; i++) {
            uint64_t addr = get64(&q); uint32_t size = get32(&q);
            if (op == OP_BIND_UBO_SMALL) *(p_bind_ubo_small *)xrec_raw(out, &n, op, sizeof(p_bind_ubo_small)) = (p_bind_ubo_small){(uint16_t)st, (uint16_t)(first + i), size, addr};
            else *(p_bind_buf *)xrec_raw(out, &n, op, sizeof(p_bind_buf)) = (p_bind_buf){(int32_t)st, (int32_t)(first + i), addr, size};
        }
        break; }
    case OPC_VBUFS: {
        int cnt = (int)(a >> 8 & 0xff);
        p_bind_vbuf *r = (p_bind_vbuf *)xrec_raw(out, &n, OP_BIND_VBUF, offsetof(p_bind_vbuf, r) + sizeof(NVNbufferRange) * (size_t)cnt); r->first = (int32_t)(a & 0xff); r->n = cnt;
        for (int i = 0; i < cnt; i++) { r->r[i].address = get64(&q); r->r[i].size = get32(&q); }
        break; }
    case OPC_VATTR: {
        int cnt = (int)(a & 0xff);
        p_bind_vattr *r = (p_bind_vattr *)xrec_raw(out, &n, OP_BIND_VATTR, offsetof(p_bind_vattr, st) + 4 * (size_t)cnt); r->first = 0; r->n = cnt; memcpy(r->st, q, 4 * (size_t)cnt);
        if (cnt & 1) r->st[cnt] = 0;
        break; }
    case OPC_VSTREAM: {
        int cnt = (int)(a & 0xff);
        p_bind_vstream *r = (p_bind_vstream *)xrec_raw(out, &n, OP_BIND_VSTREAM, offsetof(p_bind_vstream, st) + 8 * (size_t)cnt); r->first = 0; r->n = cnt; memcpy(r->st, q, 8 * (size_t)cnt);
        break; }
    case OPC_UBO: {
        uint32_t st = a & 7, first = a >> 3 & 0xf, cnt = a >> 7 & 0x1f;
        for (uint32_t i = 0; i < cnt; i++) { uint64_t v = get64(&q); *(p_bind_ubo_small *)xrec_raw(out, &n, OP_BIND_UBO_SMALL, sizeof(p_bind_ubo_small)) = (p_bind_ubo_small){(uint16_t)st, (uint16_t)(first + i), (uint32_t)(v >> 40), (v & ((UINT64_C(1) << 40) - 1)) << 8}; }
        break; }
    case OPC_STATE: case OPC_STATE8: {
        size_t k = (h.op & 0xff) == OPC_STATE ? 4 : 8;
        p_bind_state *r = (p_bind_state *)xrec_raw(out, &n, OP_BIND_STATE, offsetof(p_bind_state, bytes) + k); r->kind = (int32_t)(a & 7);
        if (k == 4) { uint32_t v = a >> 3; memcpy(r->bytes, &v, 4); } else { memcpy(r->bytes, q, 8); memset(r->bytes + 8, 0, 4); }
        break; }
    case OPC_BARRIER: { uint64_t b = (uint32_t)a; memcpy(xrec_raw(out, &n, OP_BARRIER, 8), &b, 8); break; }
    case OPC_PRIM_RESTART: *(p_prim_restart *)xrec_raw(out, &n, OP_PRIM_RESTART, sizeof(p_prim_restart)) = (p_prim_restart){a & 1, a & 2 ? UINT32_MAX : a >> 2}; break;
    case OPC_SCISSOR: { uint16_t v[4]; memcpy(v, q, 8); *(p_scissor *)xrec_raw(out, &n, OP_SCISSOR, sizeof(p_scissor)) = (p_scissor){v[0], v[1], v[2], v[3]}; break; }
    default: die("NVN command list: unknown compact record %#x", h.op);
    }
    return n;
}
static inline __attribute__((always_inline)) size_t rec_expand_h(op_hdr h, const uint8_t *rec_, uint8_t *out) {
    uint32_t opc = h.op & 0xff, a = h.op >> 8;
    if (opc == OPC_UBO) {
        const uint8_t *q = rec_ + 8;
        uint32_t st = a & 7, first = a >> 3 & 0xf, cnt = a >> 7 & 0x1f;
        size_t n = 0;
        for (uint32_t i = 0; i < cnt; i++) {
            uint64_t v = get64(&q);
            *(p_bind_ubo_small *)xrec_raw(out, &n, OP_BIND_UBO_SMALL, sizeof(p_bind_ubo_small)) = (p_bind_ubo_small){(uint16_t)st, (uint16_t)(first + i), (uint32_t)(v >> 40), (v & ((UINT64_C(1) << 40) - 1)) << 8};
        }
        return n;
    }
    if (opc == OPC_DRAW_IDX) {
        const uint8_t *q = rec_ + 8;
        p_draw_idx d = { .prim = (int32_t)(a & 0xff), .itype = (int32_t)(a >> 8 & 0xff), .count = (int32_t)get32(&q), .base_vertex = (int32_t)get32(&q), .instances = 1, .ibuf = get64(&q) };
        size_t n = 0;
        memcpy(xrec_raw(out, &n, OP_DRAW_IDX, offsetof(p_draw_idx, ind)), &d, offsetof(p_draw_idx, ind));
        return n;
    }
    if (opc == OPC_STATE) {
        size_t n = 0;
        p_bind_state *r = (p_bind_state *)xrec_raw(out, &n, OP_BIND_STATE, offsetof(p_bind_state, bytes) + 4);
        r->kind = (int32_t)(a & 7);
        uint32_t v = a >> 3; memcpy(r->bytes, &v, 4);
        return n;
    }
    return rec_expand_other(h, rec_, out);
}
static size_t rec_expand(const uint8_t *rec_, uint8_t *out) {
    op_hdr h; memcpy(&h, rec_, 8);
    return rec_expand_h(h, rec_, out);
}
static void copy_view(view_t *dst, uint8_t *has, const NVNtextureView *v) { *has = v != NULL; if (v) *dst = *(const view_t *)v; }
// Records with textures snapshot the texture objects (0x80 bytes each, after the record struct) and replay reads the snapshots: an NVN command no longer depends on the API object once recorded, and the game may finalize, free or reuse it before submitting.
// Unity (Engage) does so when it changes scenes; only the object pointer used to be recorded, and replay read other data (a texture 1869367126 high, a Metal assertion abort).
#define REC_SNAP(c, OP, T, K) ((T *)rec((c), (OP), SNAP_OFF(T) + (size_t)(K) * sizeof(tex_t)))
static const tex_t *tex_snap(void *rec_, size_t off, int k, const NVNtexture *t, uint64_t ra) {
    if (!t) return NULL;
    tex_t *s = (tex_t *)((uint8_t *)rec_ + off) + k;
    memcpy(s, t, sizeof *s);
    // The object is invalid at record time (Unity finalizes and re-initializes the same render target object between recording and submitting): keep the object pointer as before and read it at submit, when it is usually valid again; replay still checks the magic
    if (s->magic != MAGIC('T', 'E', 'X', 0)) {
        static int red;
        if (red++ < 4) {   // the first 4 log the call site and the start of the object, to tell what the game passed
            module_t *m = module_of((void *)ra); const uint64_t *q = (const uint64_t *)t;
            LOG("[RED] texture object invalid while recording (uninitialized or already finalized): %p index %d, call site %s+%#llx, object start %llx %llx %llx %llx %llx %llx; read again at submit", (const void *)t, k,
                m ? m->name : "?", m ? (unsigned long long)(ra - (uint64_t)m->base) : (unsigned long long)ra,
                (unsigned long long)q[0], (unsigned long long)q[1], (unsigned long long)q[2], (unsigned long long)q[3], (unsigned long long)q[4], (unsigned long long)q[5]);
        }
        return (const tex_t *)t;
    }
    return s;
}
NVN(nvnCommandBufferSetRenderTargets, void, NVNcommandBuffer *c, int n, const NVNtexture *const *ct, const NVNtextureView *const *cv,
    const NVNtexture *dt, const NVNtextureView *dv) {
    if (n < 0 || n > 8) { LOG("[RED] SetRenderTargets count %d", n); n = n < 0 ? 0 : 8; }
    p_set_rt *r = REC_SNAP(c, OP_SET_RT, p_set_rt, n + 1); r->n = n;
    for (int i = 0; i < n; i++) { r->color[i] = ct ? tex_snap(r, SNAP_OFF(p_set_rt), i, ct[i], (uint64_t)__builtin_return_address(0)) : NULL; copy_view(&r->cview[i], &r->has_cview[i], cv ? cv[i] : NULL); }
    r->depth = tex_snap(r, SNAP_OFF(p_set_rt), n, dt, (uint64_t)__builtin_return_address(0)); copy_view(&r->dview, &r->has_dview, dv);
    for (int i = 0; i < n; i++) if (r->color[i]) mtl_tex_gpu_written(r->color[i]);
    if (r->depth) mtl_tex_gpu_written(r->depth);
}
NVN(nvnCommandBufferClearColor, void, NVNcommandBuffer *c, int index, const float *rgba, int mask) {
    p_clear_color *r = REC(c, OP_CLEAR_COLOR, p_clear_color); r->index = index; r->mask = mask; memcpy(r->rgba, rgba, 16);
}
// Clears of integer targets (Paper Mario: The Thousand-Year Door): recorded as floats, which both replay paths convert to the attachment's integer type (the load action's MTLClearColor,
// clear_color_tri); exact up to 2^24 in magnitude, and 0xffffffff rounds to 2^32, which converts back to it
NVN(nvnCommandBufferClearColori, void, NVNcommandBuffer *c, int index, const int *rgba, int mask) {
    p_clear_color *r = REC(c, OP_CLEAR_COLOR, p_clear_color); r->index = index; r->mask = mask; for (int i = 0; i < 4; i++) r->rgba[i] = (float)rgba[i];
}
NVN(nvnCommandBufferClearColorui, void, NVNcommandBuffer *c, int index, const uint32_t *rgba, int mask) {
    p_clear_color *r = REC(c, OP_CLEAR_COLOR, p_clear_color); r->index = index; r->mask = mask; for (int i = 0; i < 4; i++) r->rgba[i] = (float)rgba[i];
}
NVN(nvnCommandBufferClearDepthStencil, void, NVNcommandBuffer *c, float depth, uint32_t dmask, int stencil, int smask) {
    p_clear_ds *r = REC(c, OP_CLEAR_DS, p_clear_ds); *r = (p_clear_ds){depth, (int)B(dmask), stencil, smask};
}
// The leading slots of a guest's range [first, first + n) that lie in a stage's resource table of `slots`: 0 for an unsupported stage or a negative first or count (the replay
// would index before its table: SetViewports with first -1 wrote S.vp[-1]); computed without forming first + n, which a first near INT_MAX overflows. st 0 for state without a stage
static inline int slots_fit(int st, int first, int n, int slots) { return (unsigned)st >= NVN_RESOURCE_STAGES || first < 0 || n < 0 || first >= slots ? 0 : n < slots - first ? n : slots - first; }
// A bind whose range leaves its table binds the slots inside it (the replay dropped the others before, without a word): named in a red line
static int slots_bound(const char *what, int st, int first, int n, int slots) {
    int k = slots_fit(st, first, n, slots);
    if (k != n) { static _Atomic int red; if (red++ < 16) LOG("[RED] %s stage %d first=%d n=%d: the host keeps %d slots a stage (%d resource stages), %d bound", what, st, first, n, slots, NVN_RESOURCE_STAGES, k); }
    return k;
}
NVN(nvnCommandBufferSetViewports, void, NVNcommandBuffer *c, int first, int n, const float *v) {
    if (slots_fit(0, first, n, 16) != n) { LOG("[RED] SetViewports first=%d n=%d", first, n); return; }
    if (g_rec_compact && first >= 0) { uint8_t *q = crec_raw(c, OPC_VIEWPORTS, (uint32_t)first | (uint32_t)n << 8 | (uint32_t)(((dev_t_ *)CB(c)->dev)->origin + 1) << 16, 16 * (size_t)n); memcpy(q, v, 16 * (size_t)n); return; }
    p_viewports *r = REC(c, OP_VIEWPORTS, p_viewports); r->first = first; r->n = n;
    for (int i = 0; i < n; i++) memcpy(r->v[i], v + 4 * i, 16);
    r->origin = ((dev_t_ *)CB(c)->dev)->origin + 1;
}
NVN(nvnCommandBufferSetScissor, void, NVNcommandBuffer *c, int x, int y, int w, int h) {
    if (g_rec_compact && (unsigned)x < 0x10000 && (unsigned)y < 0x10000 && (unsigned)w < 0x10000 && (unsigned)h < 0x10000) {
        uint16_t v[4] = {(uint16_t)x, (uint16_t)y, (uint16_t)w, (uint16_t)h}; memcpy(crec_raw(c, OPC_SCISSOR, 0, 8), v, 8); return;
    }
    *REC(c, OP_SCISSOR, p_scissor) = (p_scissor){x, y, w, h};
}
NVN(nvnCommandBufferSetDepthRange, void, NVNcommandBuffer *c, float n, float f) { *REC(c, OP_DEPTH_RANGE, p_depth_range) = (p_depth_range){n, f}; }
NVN(nvnCommandBufferBindProgram, void, NVNcommandBuffer *c, const NVNprogram *p, int stages) {
    *REC(c, OP_BIND_PROGRAM, p_bind_program) = (p_bind_program){own_prog_record((const prog_t *)p), stages};
}
static inline void bind_state(NVNcommandBuffer *c, int kind, const void *st, size_t n) {
    if (g_rec_compact && (unsigned)kind < 8 && n == 4) { uint32_t v; memcpy(&v, st, 4); if (v < (1u << 21)) { crec_raw(c, OPC_STATE, (uint32_t)kind | v << 3, 0); return; } }
    if (g_rec_compact && (unsigned)kind < 8 && n == 8) { memcpy(crec_raw(c, OPC_STATE8, (uint32_t)kind, 8), st, 8); return; }
    p_bind_state *r = rec(c, OP_BIND_STATE, offsetof(p_bind_state, bytes) + n); r->kind = kind; memcpy(r->bytes, st, n); }   // only the state's own bytes (nvn_obj.h p_bind_state)
NVN(nvnCommandBufferBindBlendState, void, NVNcommandBuffer *c, const NVNblendState *st) { bind_state(c, 0, st, sizeof(blend_st)); }
NVN(nvnCommandBufferBindColorState, void, NVNcommandBuffer *c, const NVNcolorState *st) { bind_state(c, 1, st, sizeof(color_st)); }
NVN(nvnCommandBufferBindChannelMaskState, void, NVNcommandBuffer *c, const NVNchannelMaskState *st) { bind_state(c, 2, st, sizeof(chmask_st)); }
NVN(nvnCommandBufferBindMultisampleState, void, NVNcommandBuffer *c, const NVNmultisampleState *st) { bind_state(c, 3, st, sizeof(ms_st)); }
NVN(nvnCommandBufferBindPolygonState, void, NVNcommandBuffer *c, const NVNpolygonState *st) { bind_state(c, 4, st, sizeof(poly_st)); }
NVN(nvnCommandBufferBindDepthStencilState, void, NVNcommandBuffer *c, const NVNdepthStencilState *st) { bind_state(c, 5, st, sizeof(ds_st)); }
NVN(nvnCommandBufferBindVertexAttribState, void, NVNcommandBuffer *c, int n, const NVNvertexAttribState *st) {
    // 32 on NVN2 (16 on NVN): Yoshi and the Mysterious Book's Unreal Engine 5.4 binds 17, the last on its own stream, and refusing the bind left the scene's draws without vertex layouts: a black scene
    if (n < 0 || n > 32) { LOG("[RED] BindVertexAttribState n=%d", n); return; }
    if (g_rec_compact) { memcpy(crec_raw(c, OPC_VATTR, (uint32_t)n, 4 * (size_t)n), st, 4 * (size_t)n); return; }
    p_bind_vattr *r = RECN(c, OP_BIND_VATTR, p_bind_vattr, st, n); r->first = 0; r->n = n; memcpy(r->st, st, 4 * n);
}
NVN(nvnCommandBufferBindVertexStreamState, void, NVNcommandBuffer *c, int n, const NVNvertexStreamState *st) {
    if (n < 0 || n > 16) { LOG("[RED] BindVertexStreamState n=%d", n); return; }
    if (g_rec_compact) { memcpy(crec_raw(c, OPC_VSTREAM, (uint32_t)n, 8 * (size_t)n), st, 8 * (size_t)n); return; }
    p_bind_vstream *r = RECN(c, OP_BIND_VSTREAM, p_bind_vstream, st, n); r->first = 0; r->n = n; memcpy(r->st, st, 8 * n);
}
NVN(nvnCommandBufferBindVertexBuffers, void, NVNcommandBuffer *c, int first, int n, const NVNbufferRange *rg) {
    // NVN has 16 streams. Mario Tennis Fever clears 32 before each model (first = 16 to 31 with a null range, thousands of times a run): nothing can read those, so only a real range past the limit is wrong
    if (first >= 16 && n == 1 && !rg[0].address && !rg[0].size) return;
    if (slots_fit(0, first, n, 16) != n) { static int red; if (red++ < 8) LOG("[RED] BindVertexBuffers first=%d n=%d", first, n); return; }
    if (n == 1 && (unsigned)first < 16 && rg[0].size <= UINT32_MAX) {
        *REC(c, OP_BIND_VBUF1, p_bind_vbuf1) = (p_bind_vbuf1){(uint32_t)first, (uint32_t)rg[0].size, rg[0].address}; return;
    }
    int fit = g_rec_compact && first >= 0; for (int i = 0; i < n && fit; i++) fit = rg[i].size <= UINT32_MAX;
    if (fit) { uint8_t *q = crec_raw(c, OPC_VBUFS, (uint32_t)first | (uint32_t)n << 8, 12 * (size_t)n); for (int i = 0; i < n; i++) { put64(&q, rg[i].address); put32(&q, (uint32_t)rg[i].size); } return; }
    p_bind_vbuf *r = RECN(c, OP_BIND_VBUF, p_bind_vbuf, r, n); r->first = first; r->n = n; memcpy(r->r, rg, sizeof *rg * n);
}
// NVN2 task/mesh resources share hull/domain (programs use one pair or the
// other). Ray tracing has a separate resource table, apart from compute5.
// Only public entry points normalize: internal record helpers take host slots.
static inline NVNshaderStage st_host(NVNshaderStage st) { return (unsigned)st == 6 ? 3 : (unsigned)st == 7 ? 4 : (unsigned)st == 8 ? NVN_RT_RESOURCE_STAGE : st; }
// Uniform bindings with a 256-aligned address (the device's uniform buffer alignment) and a size below 2^18 (NVN's limit is 64 KB) take 8 bytes each after one header (OPC_UBO)
static inline int rec_ubo(NVNcommandBuffer *c, int st, int first, int n, const NVNbufferRange *rg) {
    if (!g_rec_compact || (unsigned)st >= NVN_RESOURCE_STAGES || first < 0 || n < 1 || first >= 16 || n > 16 - first) return 0;
    for (int i = 0; i < n; i++) if ((rg[i].address & 0xff) || rg[i].address >> 48 || rg[i].size >= (1u << 18)) return 0;
    uint8_t *q = crec_raw(c, OPC_UBO, (uint32_t)st | (uint32_t)first << 3 | (uint32_t)n << 7, 8 * (size_t)n);
    for (int i = 0; i < n; i++) put64(&q, rg[i].address >> 8 | (uint64_t)rg[i].size << 40);
    return 1;
}
static inline void record_uniform_buffer(NVNcommandBuffer *c, int st, int i, NVNbufferAddress a, size_t n) {
    NVNbufferRange r = {a, n}; if (rec_ubo(c, st, i, 1, &r)) return;
    if (n <= UINT32_MAX) {
        *REC(c, OP_BIND_UBO_SMALL, p_bind_ubo_small) = (p_bind_ubo_small){(uint16_t)st, (uint16_t)i, (uint32_t)n, a}; return;
    }
    *REC(c, OP_BIND_UBO, p_bind_buf) = (p_bind_buf){st, i, a, n};
}
NVN(nvnCommandBufferBindUniformBuffer, void, NVNcommandBuffer *c, NVNshaderStage st, int i, NVNbufferAddress a, size_t n) { st = st_host(st);
    if (slots_bound("BindUniformBuffer", st, i, 1, 16)) record_uniform_buffer(c, st, i, a, n);
}
// Several uniform or storage buffer bindings in one compact record (OPC_BUFS), when each fits its canonical record's compact form
static inline int rec_bufs(NVNcommandBuffer *c, uint32_t op, int st, int first, int n, const NVNbufferRange *rg, int slots) {
    if (!g_rec_compact || n < 1 || n > 63 || (unsigned)st >= NVN_RESOURCE_STAGES || first < 0 || first > 0xff || first >= slots || n > slots - first) return 0;
    for (int i = 0; i < n; i++) if (rg[i].size > UINT32_MAX) return 0;
    uint8_t *q = crec_raw(c, OPC_BUFS, op | (uint32_t)st << 6 | (uint32_t)first << 9 | (uint32_t)n << 17, 12 * (size_t)n);
    for (int i = 0; i < n; i++) { put64(&q, rg[i].address); put32(&q, (uint32_t)rg[i].size); }
    return 1;
}
NVN(nvnCommandBufferBindUniformBuffers, void, NVNcommandBuffer *c, NVNshaderStage st, int first, int n, const NVNbufferRange *rg) { st = st_host(st);
    n = slots_bound("BindUniformBuffers", st, first, n, 16);
    if (n >= 2 && (rec_ubo(c, st, first, n, rg) || rec_bufs(c, OP_BIND_UBO_SMALL, st, first, n, rg, 16))) return;
    for (int i = 0; i < n; i++) record_uniform_buffer(c, st, first + i, rg[i].address, rg[i].size);
}
NVN(nvnCommandBufferBindStorageBuffer, void, NVNcommandBuffer *c, NVNshaderStage st, int i, NVNbufferAddress a, size_t n) { st = st_host(st);
    if (!slots_bound("BindStorageBuffer", st, i, 1, 16)) return;   // the replay keeps 16 storage buffer slots a stage (NVN's limit)
    NVNbufferRange r = {a, n}; if (rec_bufs(c, OP_BIND_SSBO, st, i, 1, &r, 256)) return;
    *REC(c, OP_BIND_SSBO, p_bind_buf) = (p_bind_buf){st, i, a, n};
}
NVN(nvnCommandBufferBindStorageBuffers, void, NVNcommandBuffer *c, NVNshaderStage st, int first, int n, const NVNbufferRange *rg) { st = st_host(st);
    n = slots_bound("BindStorageBuffers", st, first, n, 16);
    if (rec_bufs(c, OP_BIND_SSBO, st, first, n, rg, 256)) return;
    for (int i = 0; i < n; i++) *REC(c, OP_BIND_SSBO, p_bind_buf) = (p_bind_buf){st, first + i, rg[i].address, rg[i].size};
}
// compact: as one OPC_HANDLES record (the handles' final values; BindTexturesDeferred edits its record afterwards, so it takes the canonical one)
enum { BIND_REC_MAX = 32 };   // the handles one record holds
static p_bind_handles *bind_handles_chunk(NVNcommandBuffer *c, int op, int st, int first, int n, const uint64_t *h, int compact) {
    // The driver writes each handle into the c2 table as a 32-bit word (texture ID in bits 0-19, sampler ID in bits 20-31), so the GPU never sees the upper half of the 64-bit handle.
    // EA SPORTS FC 27 binds separate textures with bit 32 set (0x1000001d1): read whole, its sampler ID was 4096, beyond any pool, where the GPU reads sampler 0
    // Descriptor indices belong to the pools active at execution, including pools inherited from a caller or an earlier submission. Keep the hardware's relative handles.
    if (__builtin_expect(compact && g_rec_compact && (unsigned)st < NVN_RESOURCE_STAGES && first >= 0 && first <= 0xff && n >= 1, 1)) {
        uint8_t *q = crec_raw(c, OPC_HANDLES, (uint32_t)op | (uint32_t)st << 6 | (uint32_t)first << 9 | (uint32_t)n << 17, 4 * (size_t)n);
        for (int i = 0; i < n; i++) put32(&q, (uint32_t)h[i]);
        return NULL;
    }
    p_bind_handles *r = RECN(c, op, p_bind_handles, h, n);
    r->stage = st; r->first = first; r->n = n; r->defer = 0; r->src = 0;
    for (int i = 0; i < n; i++) r->h[i] = (uint32_t)h[i];
    return r;
}
static void bind_handles_ex(NVNcommandBuffer *c, int op, int st, int first, int n, const uint64_t *h, int compact, int defer) {
    if (n < 0) { LOG("[RED] bind handle count %d", n); return; }
    // the replay's tables: textures 0-255 (separate texture r at 128 + r), samplers 0-127, images 0-31
    n = slots_bound(op == OP_BIND_SAMP ? "BindSamplers" : op == OP_BIND_IMG ? "BindImages" : "BindTextures", st, first, n,
                    op == OP_BIND_SAMP ? DMSH_C2_SEP_SLOTS : op == OP_BIND_IMG ? 32 : NVN_SEPTEX_SLOT0 + DMSH_C2_SEP_SLOTS);
    if (!n || !h) return;
    // More handles than a record holds go in records of 32 each, in slot order: NVN binds up to the stage's slot count in one call (Immortals Fenyx Rising binds 49 textures at once)
    for (int k = 0; k < n; k += BIND_REC_MAX) {
        int m = n - k < BIND_REC_MAX ? n - k : BIND_REC_MAX;
        p_bind_handles *r = bind_handles_chunk(c, op, st, first + k, m, h + k, compact);
        if (defer && r) { r->defer = 1; r->src = (uint64_t)(uintptr_t)(h + k); }
    }
}
static void bind_handles(NVNcommandBuffer *c, int op, int st, int first, int n, const uint64_t *h) { bind_handles_ex(c, op, st, first, n, h, 1, 0); }
// Image (writable texture): handle = texture pool index (GetImageHandle returns it as-is; RegisterImage writes the same table as RegisterTexture)
NVN(nvnCommandBufferBindImages, void, NVNcommandBuffer *c, NVNshaderStage st, int first, int n, const NVNimageHandle *h) { st = st_host(st);
    bind_handles(c, OP_BIND_IMG, st, first, n, (const uint64_t *)h);
}
// Separate texture binds: on hardware they fill their own handle table (c2 0x168 + 8 slot), apart from BindTexture's, so they go to slots 128 + n (NVN_SEPTEX_SLOT0)
NVN(nvnCommandBufferBindSeparateTextures, void, NVNcommandBuffer *c, NVNshaderStage st, int first, int n, const NVNseparateTextureHandle *h) { st = st_host(st);
    bind_handles(c, OP_BIND_TEX, st, NVN_SEPTEX_SLOT0 + first, n, (const uint64_t *)h);
}
NVN(nvnCommandBufferBindSeparateTexture, void, NVNcommandBuffer *c, NVNshaderStage st, int i, NVNseparateTextureHandle h) { st = st_host(st); uint64_t v; memcpy(&v, &h, 8); bind_handles(c, OP_BIND_TEX, st, NVN_SEPTEX_SLOT0 + i, 1, &v); }   // single (Engage): as the plural version
NVN(nvnCommandBufferBindSeparateSamplers, void, NVNcommandBuffer *c, NVNshaderStage st, int first, int n, const NVNseparateSamplerHandle *h) { st = st_host(st);
    bind_handles(c, OP_BIND_SAMP, st, first, n, (const uint64_t *)h);
}
NVN(nvnCommandBufferBindSeparateSampler, void, NVNcommandBuffer *c, NVNshaderStage st, int i, NVNseparateSamplerHandle h) { st = st_host(st);
    bind_handles(c, OP_BIND_SAMP, st, i, 1, &h.value);
}
// which: 0 value mask, 1 write mask, 2 reference value (p_stencil)
static inline void rec_stencil(NVNcommandBuffer *c, NVNface f, int which, int v) {
    if (g_rec_compact && (unsigned)f < 4 && (unsigned)v < (1u << 20)) { crec_raw(c, OPC_STENCIL, (uint32_t)f | (uint32_t)which << 2 | (uint32_t)v << 4, 0); return; }
    *REC(c, OP_STENCIL, p_stencil) = (p_stencil){f, which == 0 ? v : 0, which == 1 ? v : 0, which == 2 ? v : 0, which};
}
NVN(nvnCommandBufferSetStencilValueMask, void, NVNcommandBuffer *c, NVNface f, int m) { rec_stencil(c, f, 0, m); }
NVN(nvnCommandBufferSetStencilMask, void, NVNcommandBuffer *c, NVNface f, int m) { rec_stencil(c, f, 1, m); }
NVN(nvnCommandBufferSetStencilRef, void, NVNcommandBuffer *c, NVNface f, int v) { rec_stencil(c, f, 2, v); }
NVN(nvnCommandBufferSetPolygonOffsetClamp, void, NVNcommandBuffer *c, float fa, float un, float cl) {
    *REC(c, OP_POLY_OFFSET, p_poly_offset) = (p_poly_offset){fa, un, cl};
}
NVN(nvnCommandBufferDrawArrays, void, NVNcommandBuffer *c, NVNdrawPrimitive pr, int first, int n) { rec_draw(c, (p_draw){pr, first, n, 1, 0, 0}); }
// Indirect: the {count, instances, first, base instance} record at ind is usually written by the GPU earlier in the frame (Hyrule Warriors: Age of Calamity's first battle), so the replay
// issues a Metal indirect draw from the pool buffer instead of reading it at record or replay time (nvn_mtl.m draw)
// NVN2 mesh shading: count task workgroups from first, or mesh workgroups in a program with no task shader (nvn_geometry.inc mesh_tasks_draw)
NVN_NOPROTO(nvnCommandBufferDrawMeshTasks, void, NVNcommandBuffer *c, int first, int count) { rec_draw(c, (p_draw){DM_PRIM_MESH_TASKS, first, count, 1, 0, 0}); }
// Indirect: the record {count, first} is written by the GPU's culling earlier in the frame (Ocarina of Time: zeros at record time): nvn_geometry.inc mesh_tasks_draw
NVN_NOPROTO(nvnCommandBufferDrawMeshTasksIndirect, void, NVNcommandBuffer *c, NVNbufferAddress ind) { rec_draw(c, (p_draw){DM_PRIM_MESH_TASKS, 0, 0, 1, 0, ind}); }
// 3D mesh shading (FINAL FANTASY VII REBIRTH): direct {x, y, z} or indirect {x, y, z} (12 bytes) with first = 0; linearized on the GPU and {x, y, z} supplied at c0[0x8e0]
NVN_NOPROTO(nvnCommandBufferDrawMeshTasks3D, void, NVNcommandBuffer *c, int x, int y, int z) {
    if (x <= 0 || y <= 0 || z <= 0) return;
    if (y > 1 || z > 1) { static int once; if (!once++) LOG("[nvn] DrawMeshTasks3D %dx%dx%d: linearized to %lld 1D workgroups", x, y, z, (long long)x * y * z); }
    rec_draw(c, (p_draw){DM_PRIM_MESH_TASKS_3D, 0, x, y, z, 0});
}
NVN_NOPROTO(nvnCommandBufferDrawMeshTasks3DIndirect, void, NVNcommandBuffer *c, NVNbufferAddress ind) { rec_draw(c, (p_draw){DM_PRIM_MESH_TASKS_3D, 0, 0, 1, 0, ind}); }
// Multi-draw indirect mesh tasks (Assassin's Creed Shadows calls MultiDrawMeshTasks3DIndirect with stride 0x10): expand into per-record indirect mesh task draws (tightly packed stride is 12 for 3D {x,y,z} and 8 for 1D {count,first})
NVN_NOPROTO(nvnCommandBufferMultiDrawMeshTasks3DIndirect, void, NVNcommandBuffer *c, NVNbufferAddress ind, int count, ptrdiff_t stride) {
    uint64_t step = stride ? (uint64_t)stride : 12u;
    for (int i = 0; i < count; i++) rec_draw(c, (p_draw){DM_PRIM_MESH_TASKS_3D, 0, 0, 1, 0, ind + (uint64_t)i * step});
}
NVN_NOPROTO(nvnCommandBufferMultiDrawMeshTasksIndirect, void, NVNcommandBuffer *c, NVNbufferAddress ind, int count, ptrdiff_t stride) {
    uint64_t step = stride ? (uint64_t)stride : 8u;
    for (int i = 0; i < count; i++) rec_draw(c, (p_draw){DM_PRIM_MESH_TASKS, 0, 0, 1, 0, ind + (uint64_t)i * step});
}
// Variable rate shading: the image, its palettes and their mode ask the hardware to shade some tiles at a coarser rate. Metal's render passes have no per-tile rate (a rasterization rate
// map resamples the whole target), and shading every pixel is the most a rate can ask, so these change no result but its sharpness: nothing is recorded
NVN_NOPROTO(nvnCommandBufferBindShadingRateImage, void, NVNcommandBuffer *c, const void *view, const void *tex) { (void)c; (void)view; (void)tex; }
NVN_NOPROTO(nvnCommandBufferShadingRateImagePalette, void, NVNcommandBuffer *c, int first, int n, const void *entries) { (void)c; (void)first; (void)n; (void)entries; }
NVN_NOPROTO(nvnCommandBufferSetShadingRatePaletteMode, void, NVNcommandBuffer *c, int mode) { (void)c; (void)mode; }
NVN(nvnCommandBufferDrawArraysIndirect, void, NVNcommandBuffer *c, NVNdrawPrimitive pr, NVNbufferAddress ind) { rec_draw(c, (p_draw){pr, 0, 0, 1, 0, ind}); }
NVN(nvnCommandBufferDrawElementsInstanced, void, NVNcommandBuffer *c, NVNdrawPrimitive pr, NVNindexType it, int n, NVNbufferAddress ib,
    int bv, int bi, int inst) {
    rec_draw_idx(c, (p_draw_idx){pr, it, n, bv, bi, inst, ib});
}
NVN(nvnCommandBufferDispatchCompute, void, NVNcommandBuffer *c, int x, int y, int z) {
    // The thunk is a tail jump (br), so the return address here is the call site in the game
    *REC(c, OP_DISPATCH, p_dispatch) = (p_dispatch){x, y, z, (uint64_t)__builtin_return_address(0)};
}
// Indirect: the three group counts at ind are read by the GPU when the dispatch runs (nvn_mtl.m dispatch)
NVN(nvnCommandBufferDispatchComputeIndirect, void, NVNcommandBuffer *c, NVNbufferAddress ind) {
    *REC(c, OP_DISPATCH, p_dispatch) = (p_dispatch){0, 0, 0, (uint64_t)__builtin_return_address(0), ind};
}
// NVN2 ray dispatch: unlike AS build arrays, the SDK snapshots these three CPU
// descriptions while recording. Table bytes themselves remain GPU-time inputs.
static unsigned rt_ceil_log2(uint32_t n) { return n > 1 ? 32u - (unsigned)__builtin_clz(n - 1) : 0; }
static void rt_dispatch_dimensions(uint32_t w, uint32_t h, uint32_t d) {
    if (!w || !h || !d) return; // The recorded zero dispatch becomes a replay no-op.
    const uint64_t limit = UINT64_C(0x40000000);
    uint64_t xy = (uint64_t)w * h;
    if (w > limit || h > limit || d > limit || xy > limit || xy * d > limit ||
        rt_ceil_log2(w) + rt_ceil_log2(h) + rt_ceil_log2(d) > 32)
        die("[RED] unsupported RT dispatch dimensions %u x %u x %u", w, h, d);
}
NVN(nvnCommandBufferDispatchRays, void, NVNcommandBuffer *c, uint64_t raygen,
    const nvn_rt_table *miss, const nvn_rt_table *hit, const nvn_rt_table *callable, uint32_t w, uint32_t h, uint32_t d) {
    rt_dispatch_dimensions(w,h,d);
    if (!miss || !hit || !callable) die("[RED] RT dispatch requires three CPU table descriptions");
    p_rt_dispatch *p=REC(c,OP_RT_DISPATCH,p_rt_dispatch);
    *p=(p_rt_dispatch){raygen,*miss,*hit,*callable,w,h,d,0};
}
NVN(nvnCommandBufferDispatchRaysIndirect, void, NVNcommandBuffer *c, uint64_t raygen,
    const nvn_rt_table *miss, const nvn_rt_table *hit, const nvn_rt_table *callable, uint64_t indirect) {
    (void)c;(void)raygen;(void)miss;(void)hit;(void)callable;(void)indirect;
    die("[RED] RT indirect-dispatch GPU command payload is not implemented");
}
NVN(nvnCommandBufferBarrier, void, NVNcommandBuffer *c, int bits) {
    if (g_rec_compact && (unsigned)bits < (1u << 24)) { crec_raw(c, OPC_BARRIER, (uint32_t)bits, 0); return; }
    *(int32_t *)rec(c, OP_BARRIER, 8) = bits;
}
NVN(nvnCommandBufferSetTexturePool, void, NVNcommandBuffer *c, const NVNtexturePool *p) { REC(c, OP_SET_TEX_POOL, p_set_pool)->pool = (const dpool_t *)p; }
NVN(nvnCommandBufferSetSamplerPool, void, NVNcommandBuffer *c, const NVNsamplerPool *p) { REC(c, OP_SET_SAMP_POOL, p_set_pool)->pool = (const dpool_t *)p; }

// A buffer <-> texture copy: the record, its texture snapshot, and the command buffer's copy strides after them when one is set (p_copy_strides in nvn_obj.h)
static p_copy_b2t *rec_copy(NVNcommandBuffer *c, uint32_t op) {
    const cmd_t *o = CB(c); int st = o->copy_row || o->copy_image;
    p_copy_b2t *r = (p_copy_b2t *)rec(c, op, COPY_STRIDES_OFF + (st ? sizeof(p_copy_strides) : 0));
    if (st) { p_copy_strides cs = { o->copy_row, o->copy_image }; memcpy((uint8_t *)r + COPY_STRIDES_OFF, &cs, sizeof cs); }
    return r;
}
NVN(nvnCommandBufferCopyBufferToTexture, void, NVNcommandBuffer *c, NVNbufferAddress src, const NVNtexture *t, const NVNtextureView *v,
    const NVNcopyRegion *r, int flags) {
    p_copy_b2t *o = rec_copy(c, OP_COPY_B2T); o->src = src; o->tex = tex_snap(o, SNAP_OFF(p_copy_b2t), 0, t, (uint64_t)__builtin_return_address(0)); copy_view(&o->view, &o->has_view, v); o->r = *r; o->flags = flags;
    if (o->tex) mtl_tex_gpu_written(o->tex);
}
NVN(nvnCommandBufferCopyTextureToBuffer, void, NVNcommandBuffer *c, const NVNtexture *t, const NVNtextureView *v, const NVNcopyRegion *r,
    NVNbufferAddress dst, int flags) {
    p_copy_b2t *o = rec_copy(c, OP_COPY_T2B); o->src = dst; o->tex = tex_snap(o, SNAP_OFF(p_copy_b2t), 0, t, (uint64_t)__builtin_return_address(0)); copy_view(&o->view, &o->has_view, v); o->r = *r; o->flags = flags;
}
// Clear a texture region with the given value (float / unsigned integer versions; mask = channel write mask)
NVN(nvnCommandBufferClearTexture, void, NVNcommandBuffer *c, const NVNtexture *t, const NVNtextureView *v, const NVNcopyRegion *r, const float *rgba, int mask) {
    p_clear_tex *o = REC_SNAP(c, OP_CLEAR_TEX, p_clear_tex, 1); o->tex = tex_snap(o, SNAP_OFF(p_clear_tex), 0, t, (uint64_t)__builtin_return_address(0)); if (o->tex) mtl_tex_gpu_written(o->tex); copy_view(&o->view, &o->has_view, v); o->r = *r; o->mask = mask; o->is_uint = 0; memcpy(o->c.f, rgba, 16);
}
NVN(nvnCommandBufferClearTextureui, void, NVNcommandBuffer *c, const NVNtexture *t, const NVNtextureView *v, const NVNcopyRegion *r, const uint32_t *rgba, int mask) {
    p_clear_tex *o = REC_SNAP(c, OP_CLEAR_TEX, p_clear_tex, 1); o->tex = tex_snap(o, SNAP_OFF(p_clear_tex), 0, t, (uint64_t)__builtin_return_address(0)); if (o->tex) mtl_tex_gpu_written(o->tex); copy_view(&o->view, &o->has_view, v); o->r = *r; o->mask = mask; o->is_uint = 1; memcpy(o->c.u, rgba, 16);
}
NVN(nvnCommandBufferCopyTextureToTexture, void, NVNcommandBuffer *c, const NVNtexture *s, const NVNtextureView *sv, const NVNcopyRegion *sr,
    const NVNtexture *d, const NVNtextureView *dv, const NVNcopyRegion *dr, int flags) {
    p_copy_t2t *o = REC_SNAP(c, OP_COPY_T2T, p_copy_t2t, 2); o->src = tex_snap(o, SNAP_OFF(p_copy_t2t), 0, s, (uint64_t)__builtin_return_address(0)); o->dst = tex_snap(o, SNAP_OFF(p_copy_t2t), 1, d, (uint64_t)__builtin_return_address(0));
    copy_view(&o->sv, &o->has_sv, sv); copy_view(&o->dv, &o->has_dv, dv); o->sr = *sr; o->dr = *dr; o->flags = flags;
    if (o->dst) mtl_tex_gpu_written(o->dst);
}
// A textured rectangle into the bound colour targets, replayed as draw_tex (nvn_mtl.m), using the pools active at execution. Only the handle's lower 32 bits reach the GPU.
NVN(nvnCommandBufferDrawTexture, void, NVNcommandBuffer *c, NVNtextureHandle h, const NVNdrawTextureRegion *d, const NVNdrawTextureRegion *s) {
    *REC(c, OP_DRAW_TEX, p_draw_tex) = (p_draw_tex){(uint32_t)h, *d, *s};
}
// Copy strides are command buffer state, as in NVN: they take no command memory, and each copy recorded after them carries them (rec_copy). Link's Awakening sets the image stride
NVN(nvnCommandBufferSetCopyRowStride, void, NVNcommandBuffer *c, ptrdiff_t st) { CB(c)->copy_row = st; }
NVN(nvnCommandBufferSetCopyImageStride, void, NVNcommandBuffer *c, ptrdiff_t st) { CB(c)->copy_image = st; }
NVN(nvnCommandBufferGetCopyRowStride, ptrdiff_t, const NVNcommandBuffer *c) { return ((const cmd_t *)c)->copy_row; }
NVN(nvnCommandBufferGetCopyImageStride, ptrdiff_t, const NVNcommandBuffer *c) { return ((const cmd_t *)c)->copy_image; }
NVN(nvnCommandBufferSetBlendColor, void, NVNcommandBuffer *c, const float *v) { memcpy(REC(c, OP_BLEND_COLOR, p_blend_color)->rgba, v, 16); }

// ---------- State objects: packed in place (nvn_obj.h) ----------
#define ST(T, x) ((T *)(x))
NVN(nvnBlendStateSetDefaults, void, NVNblendState *s) { *ST(blend_st, s) = (blend_st){0, NVN_BLEND_FUNC_ONE, NVN_BLEND_FUNC_ZERO, NVN_BLEND_FUNC_ONE, NVN_BLEND_FUNC_ZERO, NVN_BLEND_EQUATION_ADD, NVN_BLEND_EQUATION_ADD}; }
NVN(nvnBlendStateSetBlendTarget, void, NVNblendState *s, int t) { ST(blend_st, s)->target = t; }
NVN(nvnBlendStateSetBlendFunc, void, NVNblendState *s, NVNblendFunc sr, NVNblendFunc dr, NVNblendFunc sa, NVNblendFunc da) {
    blend_st *o = ST(blend_st, s); o->src_rgb = sr; o->dst_rgb = dr; o->src_a = sa; o->dst_a = da;
}
NVN(nvnBlendStateSetBlendEquation, void, NVNblendState *s, NVNblendEquation er, NVNblendEquation ea) { ST(blend_st, s)->eq_rgb = er; ST(blend_st, s)->eq_a = ea; }
// Advanced blend modes (NV_blend_equation_advanced): kept in the state, and while one is set the hardware ignores the blend functions. The replay blends the Porter-Duff modes with
// the fixed-function factors they amount to (adv_blend in nvn_mtl.m); multiply, screen, overlay and the rest have no Metal blend state. Mode 0 (none, which Luigi's Mansion 3 sets
// on every blend state) is the default; Mario vs. Donkey Kong 1.0.1 sets SRC_OVER (8) on one state in its levels
NVN(nvnBlendStateSetAdvancedMode, void, NVNblendState *s, NVNblendAdvancedMode mode) { ST(blend_st, s)->adv = (unsigned)mode <= NVN_BLEND_ADVANCED_MODE_HSL_LUMINOSITY ? mode : 0; }
NVN(nvnBlendStateSetAdvancedPremultipliedSrc, void, NVNblendState *s, uint32_t pm) { ST(blend_st, s)->adv_npm = !B(pm); }
NVN(nvnBlendStateSetAdvancedNormalizedDst, void, NVNblendState *s, uint32_t n) { ST(blend_st, s)->adv_dst_free = !B(n); }   // whether the equation clamps the destination to 0..1: kept for the getter; the fixed-function factors the replay uses read a normalized target as it is (Kirby Air Riders sets it to true, the default)
NVN(nvnBlendStateSetAdvancedOverlap, void, NVNblendState *s, NVNblendAdvancedOverlap o) { ST(blend_st, s)->adv_ovl = (unsigned)o & 3; }
NVN(nvnColorStateSetDefaults, void, NVNcolorState *s) { *ST(color_st, s) = (color_st){0, NVN_LOGIC_OP_COPY, NVN_ALPHA_FUNC_ALWAYS}; }
NVN(nvnColorStateSetBlendEnable, void, NVNcolorState *s, int i, uint32_t en) {
    color_st *o = ST(color_st, s); if (i < 0 || i > 7) return;
    o->blend_en = B(en) ? (o->blend_en | 1u << i) : (o->blend_en & ~(1u << i));
}
NVN(nvnChannelMaskStateSetDefaults, void, NVNchannelMaskState *s) { ST(chmask_st, s)->mask = 0xffffffffu; }
NVN(nvnChannelMaskStateSetChannelMask, void, NVNchannelMaskState *s, int i, uint32_t r, uint32_t g, uint32_t b, uint32_t a) {
    if (i < 0 || i > 7) return;
    uint32_t m = (B(r) ? 1 : 0) | (B(g) ? 2 : 0) | (B(b) ? 4 : 0) | (B(a) ? 8 : 0);
    chmask_st *o = ST(chmask_st, s); o->mask = (o->mask & ~(0xfu << (4 * i))) | m << (4 * i);
}
NVN(nvnMultisampleStateSetDefaults, void, NVNmultisampleState *s) { memset(s, 0, sizeof(ms_st)); ST(ms_st, s)->enable = ST(ms_st, s)->a2c_dither = 1; }
NVN(nvnMultisampleStateSetMultisampleEnable, void, NVNmultisampleState *s, uint32_t e) { ST(ms_st, s)->enable = B(e) != 0; }
NVN(nvnMultisampleStateSetSamples, void, NVNmultisampleState *s, int n) { ST(ms_st, s)->samples = (uint8_t)n; }
NVN(nvnMultisampleStateSetAlphaToCoverageEnable, void, NVNmultisampleState *s, uint32_t e) { ST(ms_st, s)->a2c = B(e) != 0; }
NVN(nvnMultisampleStateSetSampleLocationsEnable, void, NVNmultisampleState *s, uint32_t e) { ST(ms_st, s)->sl_en = B(e) != 0; }
NVN(nvnMultisampleStateSetSampleLocations, void, NVNmultisampleState *s, int start, int n, const float *v) { (void)s; (void)start; (void)n; (void)v; }
NVN(nvnMultisampleStateGetSamples, int, const NVNmultisampleState *s) { return ((const ms_st *)s)->samples; }
NVN(nvnMultisampleStateGetMultisampleEnable, NVNboolean, const NVNmultisampleState *s) { return ((const ms_st *)s)->enable; }
NVN(nvnPolygonStateSetDefaults, void, NVNpolygonState *s) { *ST(poly_st, s) = (poly_st){NVN_FACE_NONE, NVN_FRONT_FACE_CCW, NVN_POLYGON_MODE_FILL, 0}; }
NVN(nvnPolygonStateSetCullFace, void, NVNpolygonState *s, NVNface f) { ST(poly_st, s)->cull = f; }
NVN(nvnPolygonStateSetFrontFace, void, NVNpolygonState *s, NVNfrontFace f) { ST(poly_st, s)->front = f; }
NVN(nvnPolygonStateSetPolygonMode, void, NVNpolygonState *s, NVNpolygonMode m) { ST(poly_st, s)->mode = m; }
NVN(nvnPolygonStateSetPolygonOffsetEnables, void, NVNpolygonState *s, int e) { ST(poly_st, s)->offset_en = e; }
NVN(nvnDepthStencilStateSetDefaults, void, NVNdepthStencilState *s) {
    *ST(ds_st, s) = (ds_st){0, 1, NVN_DEPTH_FUNC_LESS, 0, NVN_STENCIL_FUNC_ALWAYS, NVN_STENCIL_FUNC_ALWAYS,
                            NVN_STENCIL_OP_KEEP, NVN_STENCIL_OP_KEEP, NVN_STENCIL_OP_KEEP, NVN_STENCIL_OP_KEEP, NVN_STENCIL_OP_KEEP, NVN_STENCIL_OP_KEEP};
}
NVN(nvnDepthStencilStateSetDepthTestEnable, void, NVNdepthStencilState *s, uint32_t e) { ST(ds_st, s)->dt = B(e) != 0; }
NVN(nvnDepthStencilStateSetDepthWriteEnable, void, NVNdepthStencilState *s, uint32_t e) { ST(ds_st, s)->dw = B(e) != 0; }
NVN(nvnDepthStencilStateSetDepthFunc, void, NVNdepthStencilState *s, NVNdepthFunc f) { ST(ds_st, s)->df = f; }
NVN(nvnDepthStencilStateSetStencilTestEnable, void, NVNdepthStencilState *s, uint32_t e) { ST(ds_st, s)->st = B(e) != 0; }
NVN(nvnDepthStencilStateSetStencilFunc, void, NVNdepthStencilState *s, NVNface f, NVNstencilFunc fn) {
    ds_st *o = ST(ds_st, s); if (f & NVN_FACE_FRONT) o->sf_f = fn; if (f & NVN_FACE_BACK) o->sf_b = fn;
}
NVN(nvnDepthStencilStateSetStencilOp, void, NVNdepthStencilState *s, NVNface f, NVNstencilOp fail, NVNstencilOp zfail, NVNstencilOp zpass) {
    ds_st *o = ST(ds_st, s);
    if (f & NVN_FACE_FRONT) { o->fail_f = fail; o->zfail_f = zfail; o->zpass_f = zpass; }
    if (f & NVN_FACE_BACK) { o->fail_b = fail; o->zfail_b = zfail; o->zpass_b = zpass; }
}
NVN(nvnVertexAttribStateSetDefaults, void, NVNvertexAttribState *s) { *ST(va_st, s) = (va_st){0, 0, 0}; }
NVN(nvnVertexAttribStateSetFormat, void, NVNvertexAttribState *s, NVNformat f, ptrdiff_t off) {
    if (off < 0 || off >= (1 << 19)) LOG("[RED] vertex attribute offset %td exceeds the packed range", off);
    ST(va_st, s)->fmt = f; ST(va_st, s)->offset = (uint32_t)off;
}
NVN(nvnVertexAttribStateSetStreamIndex, void, NVNvertexAttribState *s, int i) { ST(va_st, s)->stream = i; }
NVN(nvnVertexStreamStateSetDefaults, void, NVNvertexStreamState *s) { *ST(vs_st, s) = (vs_st){0, 0}; }
NVN(nvnVertexStreamStateSetStride, void, NVNvertexStreamState *s, ptrdiff_t st) { ST(vs_st, s)->stride = (uint32_t)st; }
NVN(nvnVertexStreamStateSetDivisor, void, NVNvertexStreamState *s, int d) { ST(vs_st, s)->divisor = d; }
// Getters: Monster Hunter Rise reads its stream states back when it builds a draw (about 24,000 calls in its character creation)
NVN(nvnVertexStreamStateGetStride, ptrdiff_t, const NVNvertexStreamState *s) { return (ptrdiff_t)((const vs_st *)s)->stride; }
NVN(nvnVertexStreamStateGetDivisor, int, const NVNvertexStreamState *s) { return ((const vs_st *)s)->divisor; }
NVN(nvnVertexAttribStateGetFormat, void, const NVNvertexAttribState *s, NVNformat *f, ptrdiff_t *off) { const va_st *o = (const va_st *)s; if (f) *f = (NVNformat)o->fmt; if (off) *off = (ptrdiff_t)o->offset; }
NVN(nvnVertexAttribStateGetStreamIndex, int, const NVNvertexAttribState *s) { return ((const va_st *)s)->stream; }

static _Atomic uint64_t g_sub_wall_ns, g_sub_cpu_ns, g_sub_instr;   // Per-frame cost of flattening submits and replaying the queue, including present replay
static _Atomic uint64_t g_cum_sub_instr, g_cum_sub_cpu_ns;   // Cumulative versions of the above (the "translation" summary row every 300 frames takes the difference; on a real device read through the log port: instructions per draw / submit CPU per frame)
extern int thread_selfcounts(int type, void *buf, size_t nbytes);   // This thread's cumulative {instructions, cycles} (libSystem private interface, present on both Mac and iOS)
// Supplementary readings for the submit path (on a real device Metal 4 instruction count is -18% while submit CPU time is +49%; need to tell apart kernel mode, execution efficiency, or frequency throttling):
// this thread's cycle count (the second item of the same interface), kernel-mode CPU time (THREAD_BASIC_INFO), wall clock
static void thr_counts(uint64_t *instr, uint64_t *cyc) { uint64_t c[2] = {0, 0}; thread_selfcounts(1, c, sizeof c); *instr = c[0]; *cyc = c[1]; }
// The thread's own port from pthread: mach_thread_self took a port reference and mach_port_deallocate dropped it, two more kernel calls each time (780 → 445 ns a call on an
// M3 Max, dev/tools/thrsys.c); the replay reads this twice per job (nq_cost_begin / nq_cost_end), about 6,000 times a second in Mario Kart World at its 60 fps cap
static uint64_t thr_sys_ns(void) {
    thread_basic_info_data_t bi; mach_msg_type_number_t n = THREAD_BASIC_INFO_COUNT; uint64_t r = 0;
    if (thread_info(pthread_mach_thread_np(pthread_self()), THREAD_BASIC_INFO, (thread_info_t)&bi, &n) == KERN_SUCCESS) r = (uint64_t)bi.system_time.seconds * 1000000000ull + (uint64_t)bi.system_time.microseconds * 1000ull;
    return r;
}
static _Atomic uint64_t g_cum_sub_cyc, g_cum_sub_sys_ns, g_cum_sub_wall_ns;
static int frame_rec(void);
static _Atomic uint64_t g_nvn_ns;   // Host time spent in submit / present this frame (replay encoding + present), used by the timing instrumentation

// ---------- Lifecycle: dm_gfx_suspend (called before iOS goes to the background; equivalent to Switch suspend) ----------
// Close admission immediately. One worker owns each closed interval, even if another lifecycle request arrives before the GPU drains.
static pthread_mutex_t g_susp_mu = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t g_susp_cv = PTHREAD_COND_INITIALIZER;
static int g_susp, g_inflight_api;
static int g_background, g_draining;
static uint64_t g_drain_generation;
static _Atomic int g_archive_handoff;
static _Atomic(const char *) g_drain_step;
__thread _Atomic int dm_host_work;   // see dm.h (defined here: the graphics unit tests compile this file but not hle_thread.c)
__attribute__((weak)) void dm_thread_native_wait(int entering) { (void)entering; }   // hle_thread.c; graphics unit tests have no guest scheduler
static void gfx_enter(void) { pthread_mutex_lock(&g_susp_mu); while (g_susp) pthread_cond_wait(&g_susp_cv, &g_susp_mu); g_inflight_api++; pthread_mutex_unlock(&g_susp_mu); dm_host_work++; }
static void gfx_leave(void) { dm_host_work--; pthread_mutex_lock(&g_susp_mu); g_inflight_api--; pthread_cond_broadcast(&g_susp_cv); pthread_mutex_unlock(&g_susp_mu); }
void dm_gfx_enter(void) { gfx_enter(); }   // the same gate for the Vulkan layer's submits and presents (dm/gfx/vk)
void dm_gfx_leave(void) { gfx_leave(); }
__attribute__((weak)) void dm_vk_drain(void) {}   // dm/gfx/vk/hle_vk.m: wait for the Vulkan layer's queue (the graphics unit tests do not link it)
__attribute__((weak)) void dm_gl_drain(void) {}   // dm/gfx/gl/hle_gl.m: the same for the GL layer
static void gfx_resume_locked(void) {
    mtl_set_present_suspended(0);
    g_susp = 0;
    dm_fstep_settle();
    pthread_cond_broadcast(&g_susp_cv);
}
static void gfx_drain_worker(void *unused) {
    (void)unused;
    mtl_drop_queued_presents();
    pthread_mutex_lock(&g_susp_mu);
    while (g_inflight_api) pthread_cond_wait(&g_susp_cv, &g_susp_mu);
    pthread_mutex_unlock(&g_susp_mu);

    // A present on the NVN queue can depend on work from either of these backends.
    atomic_store(&g_drain_step, "the Vulkan queue");
    dm_vk_drain();
    atomic_store(&g_drain_step, "the OpenGL queue");
    dm_gl_drain();
    atomic_store(&g_drain_step, "Metal presents, copies or submissions");
    mtl_suspend_drain();

    pthread_mutex_lock(&g_susp_mu);
    g_draining = 0;
    int background = g_background;
    if (background) pthread_cond_broadcast(&g_susp_cv);
    else gfx_resume_locked();
    pthread_mutex_unlock(&g_susp_mu);
    if (background) LOG("[nvn] graphics suspended: in-flight GPU work drained");
    else LOG("[nvn] graphics resumed: in-flight GPU work drained");
}
static void gfx_archive_worker(void *unused) {
    (void)unused;
    mtl_arch_save(0, 0);
    atomic_store(&g_archive_handoff, 0);
}
static void gfx_suspend_timeout(void *step) {
    LOG("[RED] suspend: graphics did not drain in 3 s while waiting for %s; new work stays paused until the drain finishes and the app is in the foreground", (const char *)step);
}
void dm_gfx_suspend(int on) {
    const uint64_t deadline = clock_gettime_nsec_np(CLOCK_UPTIME_RAW) + 3000000000ull;
    pthread_mutex_lock(&g_susp_mu);
    if (!on) {
        g_background = 0;
        int resumed = g_susp && !g_draining;
        if (resumed) gfx_resume_locked();
        else pthread_cond_broadcast(&g_susp_cv);
        pthread_mutex_unlock(&g_susp_mu);
        if (resumed) LOG("[nvn] graphics resumed");
        return;
    }
    if (!g_background && !atomic_exchange(&g_archive_handoff, 1))
        dispatch_async_f(dispatch_get_global_queue(QOS_CLASS_UTILITY, 0), NULL, gfx_archive_worker);
    g_background = 1;
    if (!g_susp) {
        g_susp = g_draining = 1;
        g_drain_generation++;
        mtl_set_present_suspended(1);
        atomic_store(&g_drain_step, "queued presents or graphics calls already in progress");
        dispatch_async_f(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), NULL, gfx_drain_worker);
    }
    uint64_t generation = g_drain_generation;
    const char *timed_out = NULL;
    while (g_draining && g_background && generation == g_drain_generation) {
        uint64_t now = clock_gettime_nsec_np(CLOCK_UPTIME_RAW);
        if (now >= deadline) { timed_out = atomic_load(&g_drain_step); break; }
        uint64_t left = deadline - now;
        struct timespec timeout = {(time_t)(left / 1000000000ull), (long)(left % 1000000000ull)};
        pthread_cond_timedwait_relative_np(&g_susp_cv, &g_susp_mu, &timeout);
    }
    pthread_mutex_unlock(&g_susp_mu);
    if (timed_out) dispatch_async_f(dispatch_get_global_queue(QOS_CLASS_UTILITY, 0), (void *)timed_out, gfx_suspend_timeout);
}
void dm_gfx_quit(int wait_ms) { mtl_arch_save(wait_ms, 1); }
void dm_gfx_quit_begin(void) { mtl_warm_stop(); mtl_arch_save(0, 0); }   // the end's first step: no more prewarm compiles, and what the archive holds starts writing beside the drain (which can wait on a draw that compiles)
_Static_assert(DM_QUIT_ARCH_MS == MTL_QUIT_ARCH_MS, "a graceful exit gives the pipeline archive the time a quit does");
// One submission at a time: the Metal replay keeps one command buffer and one upload batch for the submission in progress (nvn_mtl.m g_cb). Fire Emblem: Three Houses initializes two queues and
// submits on both from two threads; the second submission arrived while the first was replaying and the host stopped with "submit re-entered" at the ninth frame. NVN orders work on different queues only
// through syncs and events. The continuation scheduler parks unresolved queues and serializes only ready prefixes onto this Metal queue.
// The first submission's prepare step (mtl_prepare: the prewarm and the pipeline prebuild) loads shaders and builds pipelines and submits no GPU work, so it runs under the lock but outside the
// graphics gate: inside it, going to the background meanwhile (dm_gfx_suspend, on the main thread) waited for it, minutes on a first start. It stays host work for the guest scheduler. The lock
// comes before the gate: a second submission waiting for it must not count as in flight, or the suspend waits for it while the first waits to enter the closed gate holding the lock
static void sleep_until_ns(uint64_t dl);
static void nvn_acq_ref(uint64_t handle);
static uint64_t nvn_acq_unref_take_ticket(uint64_t handle, uint64_t *next);
static void nvn_acq_snapshot(uint64_t handle, uint64_t *ticket, uint64_t *next);
#include "nvn_queue.inc"
NVN(nvnQueueSubmitCommands, void, NVNqueue *q, int n, const NVNcommandHandle *h) {
    ((queue_t *)q)->submits++;
    nvn_queue_submit((queue_t *)q,n,(const uint64_t *)h);
}

// Commands that only affect GPU state / only execute on the GPU: the null device only counts them (the thunk has already counted)
static void nvn_nop(void) {}
static const char *const g_nops[] = {
    "nvnCommandBufferSetShaderScratchMemory",
    "nvnCommandBufferPushDebugGroupDynamic",
    "nvnCommandBufferPopDebugGroup",
    "nvnCommandBufferInsertDebugMarkerDynamic",
    "nvnCommandBufferInsertDebugMarker",   // 13 Sentinels
    "nvnCommandBufferPushDebugGroup",      // Super Mario 3D World + Bowser's Fury (NVN 53)
    "nvnCommandBufferPushDebugGroupStatic",
    "nvnCommandBufferPopDebugGroupId",
    "nvnCommandBufferInsertDebugMarkerStatic",
    // NVN2 separates graphics and compute annotations. Like the shared markers above, these only label work for debugging tools.
    "nvnCommandBufferPushDebugGroupGraphics",
    "nvnCommandBufferPopDebugGroupGraphics",
    "nvnCommandBufferInsertDebugMarkerGraphics",
    "nvnCommandBufferPushDebugGroupCompute",
    "nvnCommandBufferPopDebugGroupCompute",
    "nvnCommandBufferInsertDebugMarkerCompute",
};
__attribute__((constructor)) static void nvn_nops_register(void) {
    // Empty implementations overwrite the unimplemented stubs after the slot table is initialized; a misspelled name (not in main's name table) reports a failure and aborts at startup
    nvn_init_slots();
    for (unsigned k = 0; k < sizeof g_nops / sizeof *g_nops; k++) {
        unsigned i = 0;
        while (i < NVN_NFUNC && strcmp(nvn_names[i], g_nops[k])) i++;
        if (i == NVN_NFUNC) die("NVN empty implementation %s is not in main's name table", g_nops[k]);
        if (nvn_slot[i].fn != (void *)nvn_unimpl_entry) die("NVN %s has an implementation and is also listed as an empty implementation", g_nops[k]);
        nvn_slot[i].fn = (void *)nvn_nop;
    }
    unsigned nnop = sizeof g_nops / sizeof *g_nops;
    // Implemented functions other than command recording (nvnCommandBuffer*, tens of thousands per frame, where the host only appends records) run on the big host stack: submit / present / object creation do Metal work, and a game thread's stack may be too small (see nvn_entry.S nvn_big_entry)
    unsigned nbig = 0;
    for (unsigned i = 0; i < NVN_NFUNC; i++)
        if (nvn_slot[i].fn != (void *)nvn_unimpl_entry && nvn_slot[i].fn != (void *)nvn_nop && strncmp(nvn_names[i], "nvnCommandBuffer", 16)) {
            nvn_big_real[i] = nvn_slot[i].fn; nvn_slot[i].fn = (void *)nvn_big_entry; nbig++;
        }
    // DM_NVN_PROF=1: implemented functions (except unimplemented stubs and present: present includes the display-link wait and is counted separately) get a timing wrapper, used to break down the time spent in the "translation layer recording phase"
    if (getenv("DM_NVN_PROF"))
        for (unsigned i = 0; i < NVN_NFUNC; i++)
            if (nvn_slot[i].fn != (void *)nvn_unimpl_entry && strcmp(nvn_names[i], "nvnQueuePresentTexture")) { nvn_real[i] = nvn_slot[i].fn; nvn_slot[i].fn = (void *)nvn_prof_entry; }
    LOG("[nvn] null device: %u names, %u implemented (%u semantic + %u empty, %u of them on the large host stack), the other %u go to the red-reporting stub",
        NVN_NFUNC, g_nsem + nnop, g_nsem, nnop, nbig, NVN_NFUNC - g_nsem - nnop);
}

// ---------- Window / present ----------
#define WB(b) ((win_builder_t *)(b))
NVN(nvnWindowBuilderSetDefaults, void, NVNwindowBuilder *b) { NVNdevice *dev = WB(b)->dev; memset(b, 0, sizeof(win_builder_t)); WB(b)->dev = dev; WB(b)->interval = 1; }
NVN(nvnWindowBuilderSetDevice, void, NVNwindowBuilder *b, NVNdevice *d) { WB(b)->dev = d; }
NVN(nvnWindowBuilderSetNativeWindow, void, NVNwindowBuilder *b, NVNnativeWindow w) { WB(b)->native = w; }
NVN(nvnWindowBuilderSetTextures, void, NVNwindowBuilder *b, int n, NVNtexture *const *t) {
    if (n < 0 || n > 4) { LOG("[RED] WindowBuilderSetTextures count %d", n); n = n < 0 ? 0 : 4; }
    WB(b)->ntex = n; for (int i = 0; i < n; i++) WB(b)->tex[i] = t[i];
}
NVN(nvnWindowBuilderSetPresentInterval, void, NVNwindowBuilder *b, int v) { WB(b)->interval = v; }
NVN(nvnWindowBuilderGetPresentInterval, int, const NVNwindowBuilder *b) { return WB(b)->interval; }   // Yoshi and the Mysterious Book (Unreal Engine 5.4) reads it back
// The swap chain's textures AcquireTexture hands out: the first nactive (SetNumActiveTextures; the rest stay the game's, unused), or all of them. Super Mario Bros. Wonder sets 2 of its 3
// (reported by the S2Arm project), which keeps one frame fewer queued than rotating through all three
static int window_active(const win_t *o) { return o->nactive > 0 && o->nactive < o->ntex ? o->nactive : o->ntex; }
// Pick the least recently acquired active texture in [0, n) and move it to the back of lru.
// Unlike a modular counter (next++ % n), changing n never collides with the just-presented image
// and always yields the oldest active slot (minimum ticket / next_ticket / avail).
static int window_image(win_t *o, int n) {
    if (n <= 0) return 0;
    int pos = 0;
    while (pos < 3 && o->lru[pos] >= n) pos++;
    int idx = o->lru[pos];
    for (int i = pos; i < 3; i++) o->lru[i] = o->lru[i + 1];
    o->lru[3] = (uint8_t)idx;
    return idx;
}
NVN(nvnWindowInitialize, NVNboolean, NVNwindow *w, const NVNwindowBuilder *b) {
    const win_builder_t *s = (const win_builder_t *)b; win_t *o = (win_t *)w;
    memset(o, 0, sizeof *o); o->magic = MAGIC('W', 'I', 'N', 'D'); o->ntex = s->ntex; o->interval = s->interval; o->nactive = s->nactive;
    for (int i = 0; i < 4; i++) o->lru[i] = (uint8_t)i;
    // The SDK passes the device's current flip to NvWsiWindowCreate. Later changes to the device leave that window's transform alone.
    const dev_t_ *dev = (const dev_t_ *)s->dev;
    o->origin_ll = dev ? dev->origin == NVN_WINDOW_ORIGIN_MODE_LOWER_LEFT : -1;
    o->offscreen = dm_native_window_offscreen(s->native);
    memcpy(o->tex, s->tex, sizeof o->tex);
    LOG("[nvn] WindowInitialize %sswap chain %d textures (%d active), interval %d, first %dx%d format %#x", o->offscreen ? "off-screen " : "", o->ntex, window_active(o), o->interval,
        o->ntex && o->tex[0] ? (int)CTX(o->tex[0])->d.width : 0, o->ntex && o->tex[0] ? (int)CTX(o->tex[0])->d.height : 0, o->ntex && o->tex[0] ? CTX(o->tex[0])->d.format : 0);
    return 1;
}
static int window_interval(const win_t *o);
NVN(nvnWindowGetPresentInterval, int, const NVNwindow *w) { return window_interval((const win_t *)w); }   // Link's Awakening reads it back every frame
// Changes of the present interval by the game. Not a line for each: Mario Kart World 1.8.0, once it cannot hold 60 fps on an iPhone, sets 1 → 2 → 1 on alternate frames (about 30
// changes a second, 11,614 in a 7-minute race), and with the policy line each one brought that was 23,307 of the log's 27,529 lines (rt_declare now limits that line itself). The first 8
// changes are written, then each whose count is a power of two, and tsummary writes how many there were in its 300 frames
static _Atomic uint64_t g_itv_changes;
static int itv_log(uint64_t n) { return n <= 8 || !(n & (n - 1)); }
NVN(nvnWindowSetPresentInterval, void, NVNwindow *w, int v) {
    if (((win_t *)w)->interval != v) { uint64_t n = atomic_fetch_add(&g_itv_changes, 1) + 1;
        if (itv_log(n)) { module_t *m = module_of(__builtin_return_address(0)); char nth[48] = ""; if (n > 8) snprintf(nth, sizeof nth, ", change %llu", (unsigned long long)n);
            LOG("[nvn] the game sets present interval %d → %d (from %s+%#llx%s)", ((win_t *)w)->interval, v, m ? m->name : "?", m ? (unsigned long long)((uint64_t)__builtin_return_address(0) - (uint64_t)m->base) : 0ULL, nth); } }
    ((win_t *)w)->interval = v;
}
NVN(nvnWindowSetCrop, void, NVNwindow *w, int x, int y, int ww, int hh) {
    win_t *o = (win_t *)w; int v[4] = {x, y, ww, hh};
    if (memcmp(o->crop, v, sizeof v)) LOG("[nvn] WindowCrop %d,%d %dx%d", x, y, ww, hh);
    memcpy(o->crop, v, sizeof v);
}
NVN(nvnWindowGetCrop, void, const NVNwindow *w, NVNrectangle *r) {   // Bayonetta 3 reads it back every few frames; before any SetCrop it is the whole first texture, as NVN starts it
    const win_t *o = (const win_t *)w;
    if (o->crop[2] > 0 && o->crop[3] > 0) { r->x = o->crop[0]; r->y = o->crop[1]; r->width = o->crop[2]; r->height = o->crop[3]; return; }
    r->x = r->y = 0; r->width = o->ntex && o->tex[0] ? (int)CTX(o->tex[0])->d.width : 0; r->height = o->ntex && o->tex[0] ? (int)CTX(o->tex[0])->d.height : 0;
}
static void trow(uint64_t f, const char *name, double v);
static void rt_acquire(uint64_t period_ns);
static void rt_line(char *b, size_t n);
static double g_rt_comp_ms;   // The computation the acquire thread declares (ms; 0 = not declared)
static void sleep_until_ns(uint64_t dl);
static uint64_t present_period(const win_t *o);
static uint64_t rt_period_ns(const win_t *o, uint64_t period);
static int present_itv(const win_t *o);
static int present_unpaced(const win_t *o);
static int link_ready(const win_t *o);
static int link_wait(const win_t *o, uint64_t timeout_ns);
__attribute__((weak)) void dm_main_yield_stats(uint64_t *n, uint64_t *ns) { *n = 0; *ns = 0; }   // The host's hle_thread.c provides the ground truth; 0 in graphics unit tests
__attribute__((weak)) uint32_t dm_guest_work_qos(unsigned *count) { if (count) *count = 0; return QOS_CLASS_UNSPECIFIED; }
// Frame-step probe ramp is always enabled (nvn_fstep.h FSTEP_RAMP).
__attribute__((weak)) void dm_yield_top(char *out, size_t n) { if (n) snprintf(out, n, "-"); }   // hle_thread.c: the threads that yielded most since the last call; none in graphics unit tests
__attribute__((weak)) void dm_thread_cpu(char *out, size_t n, double secs) { (void)secs; if (n) snprintf(out, n, "-"); }   // hle_thread.c: guest-thread CPU by Switch priority band since the last call
void mtl_res_stats(char *out, size_t n);
void mtl_barrier_stats(uint64_t *skip, uint64_t *full);
extern uint32_t mtl_present_qos(void);
static _Atomic uint64_t g_frame;
static _Atomic uint64_t g_acq_wait_ns, g_pq_wait_ns;   // Accumulated display-link wait / wait for the present queue to return inside acquire, recorded per frame at present (there can be several acquires within one frame)
static uint64_t g_fs_start, g_fs_wait;   // frame step (fstep_tick): when the first acquire after a present returned (the frame's start, 0 = none yet), and its pacing wait
// Host-known pauses and window transitions (nvn_fstep.h settle): focus regained (hle_oe.c dm_focus_in_since; weak 0 in nvn_mtl.m for graphics unit tests), graphics resumed,
// or front-end window size/visibility/screen/fullscreen changes (dm_fstep_settle). Snapshotted at g_fs_start alongside the frame's start time so a pause between AcquireTexture
// and Present lands on the frame whose [prev, st] span actually covers it instead of being consumed on the prior on-time frame
uint64_t dm_focus_in_since(void);
static _Atomic uint64_t g_fs_settle_seq;
static uint64_t g_fs_focus_at, g_fs_settle_at;
void dm_fstep_settle(void) { atomic_fetch_add(&g_fs_settle_seq, 1); }
// The acquire's two waits for the screen, which the frame step and the pacer read differently:
// - a drain of frames standing in the display link's queue (nvn_mtl.m mtl_link_drain_take_ns, nvn_link_drain.h) is extra: the screen showed every queued frame for its hold
//   meanwhile, so the part that made the frame longer than its hold is neither late nor time the game owes (fstep_tick, nvn_fstep_drain_cut). g_fs_drain: in the acquire that
//   starts the frame (part of g_fs_wait and of the time since the previous start); g_fs_drain_late: in a later acquire of the same frame (part of the time to the next start only)
// - without the link, the wait until the screen shows the game's present of DM_PRESENT_DEPTH frames back (mtl_present_screen_wait) is the pacing itself, on nearly every frame
//   at a cap the game holds, and a frame it lengthens past its hold is one the screen showed late: it stays in the frame's time (taken out, as for a drain, it threw away the
//   screen's missed refreshes: Mario Kart World without the link ran 0.983-0.992 of real time against 1.000). The pacer starts again from its release (g_screen_at,
//   nvnQueuePresentTexture) instead of paying the wait back with short frames
static uint64_t g_fs_drain, g_fs_drain_late;
static _Atomic uint64_t g_screen_at;   // when the screen wait released the acquire of the frame being made (0 = it did not wait since the last present): the pacer takes the screen's phase
uint64_t dm_nvn_frame_count(void) { return g_frame; }
extern uint64_t g_t0_ns;   // Host process start point (main.c; same base as the UIMSG timestamps)
uint64_t mtl_present_screen_wait(double period);   // nvn_mtl.m
int mtl_present_screen_wait_timeout(double period, uint64_t timeout_ns, uint64_t *waited_ns);   // nvn_mtl.m

// Deferred acquire wait (NVN semantics): nvnWindowAcquireTexture returns the texture index immediately and binds the display-release pacing wait and previous-present ticket wait
// to the returned NVNsync (fenced == 4). Games that record draw work between AcquireTexture and nvnSyncWait (Super Mario Bros. Wonder – Nintendo Switch 2 Edition measures its CPU
// time across procCalc_ + AcquireTexture + procDraw_ before calling nvnSyncWait(acquire_sync, -1) in waitDrawDone_) otherwise saw the vsync wait inside their CPU time and could
// never step back from interval 2 to 1. Games that never call nvnSyncWait (only nvnQueueWaitSync) have the previous pending acquire drained at the next AcquireTexture, while
// nvnQueueWaitSync snapshots the ticket onto the queue continuation so the GPU never draws into a texture whose previous present has not finished. Lock order: strictly nq_mu -> acq_mu.
struct acq_wait {
    win_t *win;           // NULL once finalized or wait completed
    uint64_t avail;       // snapshotted o->avail[*idx] at acquire time
    uint64_t ticket;      // snapshotted o->ticket[*idx] at acquire time (owned until completed, finalized, or freed)
    uint64_t next;        // snapshotted o->next_ticket[*idx] at acquire time: the first present after this image's last one (Horizon returns the image once that present has run)
    unsigned refs;        // held by win->pending_acq, sync_t (fenced == 4), and active waiters
    int paced;            // 1 once pacing (link / sleep / screen / detclock / snap) has completed
    int done;             // 0 = pending, 1 = wait in progress, 2 = completed or abandoned
};
static pthread_mutex_t acq_mu = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t acq_cv = PTHREAD_COND_INITIALIZER;
static int g_det_pace = -1;
static uint64_t g_det_step, g_det_last;
static int fps_step_cap(void);
// Under DM_DETCLOCK_PACE, each present paces by one 60 Hz step, scaled by 60 / cap when a frame-step cap below 60 fps holds multiple vsyncs per present.
static uint64_t det_pace_ns(void) {
    int c = fps_step_cap();
    return c > 0 && c < 60 ? g_det_step * 60 / (uint64_t)c : g_det_step;
}
static void det_pace_init(void) {
    if (g_det_pace >= 0) return;
    const char *e = getenv("DM_DETCLOCK_PACE"), *d = getenv("DM_DETCLOCK");
    g_det_step = d ? strtoull(d, 0, 0) : 0;
    g_det_pace = e && atoi(e) && g_det_step;
}
static void nvn_acq_ref(uint64_t handle) {
    if (!handle) return;
    acq_wait_t *aw = (acq_wait_t *)(uintptr_t)handle;
    pthread_mutex_lock(&acq_mu);
    aw->refs++;   // NOLINT(clang-analyzer-unix.Malloc): nq_mu protects the sync's reference while the waiter adds its own; ending a wait only drops the waiter's reference
    pthread_mutex_unlock(&acq_mu);
}
static uint64_t nvn_acq_unref_take_ticket(uint64_t handle, uint64_t *next) {
    *next = 0;
    if (!handle) return 0;
    acq_wait_t *aw = (acq_wait_t *)(uintptr_t)handle;
    uint64_t tk = 0;
    pthread_mutex_lock(&acq_mu);
    if (!--aw->refs) { tk = aw->ticket; *next = aw->next; free(aw); }
    pthread_mutex_unlock(&acq_mu);
    return tk;
}
static void nvn_acq_snapshot(uint64_t handle, uint64_t *ticket, uint64_t *next) {
    if (!handle) { *ticket = 0; *next = 0; return; }
    acq_wait_t *aw = (acq_wait_t *)(uintptr_t)handle;
    pthread_mutex_lock(&acq_mu);
    *ticket = aw->ticket;
    *next = aw->next;
    pthread_mutex_unlock(&acq_mu);
}
static void acq_wait_unref(acq_wait_t *aw) {
    uint64_t nx, tk = nvn_acq_unref_take_ticket((uintptr_t)aw, &nx);
    if (tk) nvn_queue_present_release(tk);
    if (nx) nvn_queue_present_release(nx);
}
static int link_paces(const win_t *o) {
    if (!mtl_link_active()) return 0;
    uint64_t period = present_period(o);
    int rate = period ? (int)(1e9 / (double)period + 0.5) : 0;
    return !mtl_link_screen_slow(rate);
}
static int acq_pace_ready(const win_t *o, uint64_t at) {
    if (!dm_detclock_enabled()) {
        int snap = mtl_snap_on();
        if (present_unpaced(o)) {}
        else if (snap && mtl_link_active() && mtl_link_stalled()) { if (at > now_ns()) return 0; }
        else if (link_paces(o)) { if (!link_ready(o)) return 0; }
        else { if (at > now_ns()) return 0; }
        if (!present_unpaced(o) && !mtl_present_screen_ready()) return 0;
    } else {
        det_pace_init();
        if (g_det_pace && g_det_last && now_ns() < g_det_last + det_pace_ns()) return 0;
    }
    return mtl_snap_acquire_ready();
}
static inline uint64_t acq_rem_ns(uint64_t timeout_ns, uint64_t deadline) {
    if (timeout_ns == UINT64_MAX) return UINT64_MAX;
    if (!timeout_ns) return 0;
    uint64_t now = now_ns();
    return now >= deadline ? 0 : deadline - now;
}
static int acq_pace_do(win_t *o, uint64_t at, uint64_t timeout_ns, uint64_t deadline, int *waited) {
    uint64_t now = dm_detclock_enabled() ? guest_ns() : now_ns(), wait = at > now ? at - now : 0, pace_ns = 0, drain_ns = 0;
    int follow = 1;
    if (!dm_detclock_enabled()) {
        uint64_t period = present_period(o), p0 = now_ns(); int snap = mtl_snap_on();
        if (present_unpaced(o)) {}   // present interval 0: no vsync wait (below); only the free texture the ticket wait below gives
        else if (snap && mtl_link_active() && mtl_link_stalled()) {   // present snapshots (nvn_mtl.m) while the display link is silent (the window in the background or covered):
            // frames are dropped as fast as they come and nothing frees a ring slot later, so the texture's slot time paces the game: unpaced, Breath of the Wild ran 3 to 4.5 times real time there.
            // Otherwise snapshots take the display link's wait below like any present. The wait for a free ring slot (mtl_snap_acquire_wait) alone did not pace: the link takes frames in
            // order and drops all but the newest two, and a dropped frame frees its slot, so Donkey Kong Bananza at the 30 fps cap ran 43-65 fps of game time and dropped about 110 of every 300 frames
            follow = 0;
            if (wait) { *waited = 1; if (deadline < at) { sleep_until_ns(deadline); return 0; } sleep_until_ns(at); }
        } else if (link_paces(o)) {   // DM_PRESENT_LINK: pacing fully follows the display link (wait for the present interval's display-link ticks when running fast, go immediately when behind); our own 60 Hz clock is only the fallback when no display-link tick arrives (or when the screen is too slow to supply the game's rate, e.g. a 30 Hz AirPlay TV at 60 fps)
            // The fallback is for a link that has gone silent, not for one callback the system moved: in a window on a ProMotion screen the next callback comes 17-29 ms after the
            // previous one (three refreshes of a 120 Hz link at the most). Two present periods are 33.3 ms for a 60 Hz game and 16.7 ms at 120 fps, and a wait that gave up there
            // released its frame on the fallback clock with the tick count a tick behind: the next acquire returned at once, as after a late frame, and a second frame stood in the
            // present queue until a drain (docs/reference/frame-rate.md, "A callback the system moved was taken for a silent link at 120 fps"). Never less than two 60 Hz periods
            uint64_t lt = period > 1000000000ull / 60 ? 2 * period : 2 * (1000000000ull / 60);
            if (!link_ready(o)) *waited = 1;
            if (timeout_ns < lt && (!mtl_link_silent() || link_ready(o))) {
                if (!link_wait(o, timeout_ns)) return 0;
            } else if (timeout_ns < lt || !link_wait(o, lt)) {
                follow = 0;
                uint64_t n2 = now_ns();
                if (at > n2) { *waited = 1; if (deadline < at) { sleep_until_ns(deadline); return 0; } sleep_until_ns(at); }
            }
        } else {
            follow = 0;
            if (wait) { *waited = 1; if (deadline < at) { sleep_until_ns(deadline); return 0; } sleep_until_ns(at); }
        }
        if (!present_unpaced(o)) {
            uint64_t sw = 0;
            if (!mtl_present_screen_wait_timeout(period / 1e9, acq_rem_ns(timeout_ns, deadline), &sw)) return 0;   // without the display link: until the screen has caught up (nvn_mtl.m, DM_PRESENT_DEPTH)
            if (sw) { *waited = 1; atomic_store(&g_screen_at, now_ns()); }
        }
        drain_ns = mtl_link_drain_take_ns();   // with it: the ticks a drain of standing frames added to the link's wait
        pace_ns = now_ns() - p0;
    } else {   // DM_DETCLOCK_PACE=1 (used by the screenshot gate): while the guest clock advances per frame, each frame's wall clock is no shorter than one step -- frame count and in-game time are deterministic, and the background loading thread has at least one step of wall clock available per frame;
               // When the machine is fully loaded frames only get slower and the background only gets more wall clock, so the picture captured at "the Nth frame after the message" is independent of load
        det_pace_init();
        if (g_det_pace) {
            uint64_t t = now_ns(), step = det_pace_ns();
            if (g_det_last && t < g_det_last + step) {
                uint64_t target = g_det_last + step;
                *waited = 1;
                if (deadline < target) { sleep_until_ns(deadline); return 0; }
                sleep_until_ns(target);
            }
            g_det_last = now_ns();
        }
    }
    {
        uint64_t sa = 0;
        if (!mtl_snap_acquire_wait_timeout(acq_rem_ns(timeout_ns, deadline), &sa)) return 0;   // ring capacity is waited for before drawing, where the game does not hold its present lock
        if (sa) *waited = 1;
        pace_ns += sa;
    }
    atomic_fetch_add(&g_acq_wait_ns, pace_ns);
    uint64_t woke = wait ? now_ns() : at;
    trow(g_frame, "@late_ms", woke > at ? (woke - at) / 1e6 : 0);   // a display-link tick can wake the acquire before the slot
    pthread_mutex_lock(&acq_mu);
    o->follow = follow;   // the beat paces this frame only where the branches above waited for the slot time (nvn_pace_follow)
    if (!g_fs_start) { g_fs_start = now_ns(); g_fs_wait = pace_ns; g_fs_drain += drain_ns; g_fs_focus_at = dm_focus_in_since(); g_fs_settle_at = atomic_load(&g_fs_settle_seq); }   // the frame starts when the first acquire wait after a present finishes: on a display-link tick when on time
    else g_fs_drain_late += drain_ns;
    pthread_mutex_unlock(&acq_mu);
    return 1;
}
static int acq_wait_run(acq_wait_t *aw, uint64_t timeout_ns, int *waited) {
    uint64_t start = now_ns();
    uint64_t deadline = timeout_ns == UINT64_MAX || timeout_ns > UINT64_MAX - start ? UINT64_MAX : start + timeout_ns;
    pthread_mutex_lock(&acq_mu);
    for (;;) {
        if (aw->done == 2) {
            pthread_mutex_unlock(&acq_mu);
            return 1;
        }
        if (aw->done == 0) break;
        if (!timeout_ns) { pthread_mutex_unlock(&acq_mu); return 0; }
        *waited = 1;
        if (timeout_ns == UINT64_MAX) {
            dm_thread_native_wait(1);
            pthread_cond_wait(&acq_cv, &acq_mu);
            dm_thread_native_wait(0);
        } else {
            uint64_t now = now_ns();
            if (now >= deadline) { pthread_mutex_unlock(&acq_mu); return 0; }
            uint64_t left = deadline - now;
            struct timespec ts = {(time_t)(left / 1000000000ull), (long)(left % 1000000000ull)};
            dm_thread_native_wait(1);
            pthread_cond_timedwait_relative_np(&acq_cv, &acq_mu, &ts);
            dm_thread_native_wait(0);
        }
    }
    aw->done = 1;
    win_t *o = aw->win;
    uint64_t at = aw->avail, tk = aw->ticket, nx = aw->next;
    int paced = aw->paced;
    pthread_mutex_unlock(&acq_mu);

    if (!o) {
        pthread_mutex_lock(&acq_mu);
        uint64_t drop = aw->ticket, dnx = aw->next; aw->ticket = 0; aw->next = 0; aw->done = 2;
        pthread_cond_broadcast(&acq_cv);
        pthread_mutex_unlock(&acq_mu);
        if (drop) nvn_queue_present_release(drop);
        if (dnx) nvn_queue_present_release(dnx);
        return 1;
    }
    if (!timeout_ns && ((!paced && !acq_pace_ready(o, at))
                        || (tk && !nvn_queue_present_gpu_ready(tk, 1))
                        || (nx && !nvn_queue_present_gpu_ready(nx, 0)))) {
        pthread_mutex_lock(&acq_mu);
        aw->done = 0;
        pthread_cond_broadcast(&acq_cv);
        pthread_mutex_unlock(&acq_mu);
        return 0;
    }

    int ok = 1;
    // Release the guest core while blocked on display pacing or GPU present completion, so a same-core lower-priority thread
    // waiting in dm_yield_to_core_peers wakes immediately instead of spinning on the 50 us handoff backstop.
    if (timeout_ns) dm_thread_native_wait(1);
    if (!paced) {
        uint64_t rem = acq_rem_ns(timeout_ns, deadline);
        ok = acq_pace_do(o, at, rem, deadline, waited);
        if (ok) {
            pthread_mutex_lock(&acq_mu);
            aw->paced = 1;
            pthread_mutex_unlock(&acq_mu);
        }
    }
    if (ok && tk) {
        if (!nvn_queue_present_gpu_ready(tk, 1)) *waited = 1;
        uint64_t rem = acq_rem_ns(timeout_ns, deadline);
        uint64_t w0 = now_ns();
        ok = nvn_queue_present_gpu_wait_timeout(tk, rem, 1);
        if (ok) atomic_fetch_add(&g_pq_wait_ns, now_ns() - w0);
    }
    if (ok && nx) {
        if (!nvn_queue_present_gpu_ready(nx, 0)) *waited = 1;
        uint64_t rem = acq_rem_ns(timeout_ns, deadline);
        uint64_t w0 = now_ns();
        ok = nvn_queue_present_gpu_wait_timeout(nx, rem, 0);
        if (ok) atomic_fetch_add(&g_pq_wait_ns, now_ns() - w0);
    }
    if (timeout_ns) dm_thread_native_wait(0);

    uint64_t release_tk = 0, release_nx = 0;
    pthread_mutex_lock(&acq_mu);
    if (ok) { release_tk = aw->ticket; aw->ticket = 0; release_nx = aw->next; aw->next = 0; aw->win = NULL; aw->done = 2; }
    else aw->done = 0;
    pthread_cond_broadcast(&acq_cv);
    pthread_mutex_unlock(&acq_mu);
    if (release_tk) nvn_queue_present_release(release_tk);
    if (release_nx) nvn_queue_present_release(release_nx);
    return ok;
}
NVN(nvnWindowAcquireTexture, NVNwindowAcquireTextureResult, NVNwindow *w, NVNsync *s, int *idx) {
    win_t *o = (win_t *)w;
    if (o->offscreen) {   // nothing shows its frames, so nothing holds a texture: free once the commands before this point are done
        *idx = window_image(o, window_active(o));
        if (s) nvn_sync_set_acq_fence((sync_t *)s, mtl_last_fence());
        return NVN_WINDOW_ACQUIRE_TEXTURE_RESULT_SUCCESS;
    }
    // If a prior deferred acquire on this window was never waited on via CPU nvnSyncWait (e.g. only nvnQueueWaitSync), drain its pacing & ticket wait now so pacing stays one wait per frame
    pthread_mutex_lock(&acq_mu);
    acq_wait_t *prev = (acq_wait_t *)o->pending_acq;
    o->pending_acq = NULL;
    pthread_mutex_unlock(&acq_mu);
    if (prev) { int dummy = 0; acq_wait_run(prev, UINT64_MAX, &dummy); acq_wait_unref(prev); }

    if (!dm_detclock_enabled()) {   // Register the acquire thread as a time-constraint thread (no longer registered only when it "arrived early": it must also declare itself when it is constantly behind in the hot state)
        uint64_t period = present_period(o);
        rt_acquire(rt_period_ns(o, period));
    }
    // Select the least recently acquired active texture and snapshot its earliest display-release time and previous/successor present receipts atomically,
    // before a concurrent present thread can enqueue a new present for *idx. Horizon hands an image back once the compositor has taken the next present
    // in its place, so the GPU has finished that later frame: games pace their CPU-written per-frame data by the acquire's sync alone (Xenoblade DE/3/2).
    uint64_t at = 0, tk = 0, nx = 0;
    pthread_mutex_lock(&acq_mu);
    *idx = window_image(o, window_active(o));
    if (*idx >= 0 && *idx < 4) {
        at = o->avail[*idx];
        tk = o->ticket[*idx]; o->ticket[*idx] = 0;
        nx = o->next_ticket[*idx]; o->next_ticket[*idx] = 0;
    }
    pthread_mutex_unlock(&acq_mu);

    if (!s) {
        int dummy = 0;
        dm_thread_native_wait(1);
        acq_pace_do(o, at, UINT64_MAX, UINT64_MAX, &dummy);
        if (tk) {
            uint64_t w0 = now_ns();
            nvn_queue_present_gpu_wait_timeout(tk, UINT64_MAX, 1);
            nvn_queue_present_release(tk);
            atomic_fetch_add(&g_pq_wait_ns, now_ns() - w0);
        }
        if (nx) {
            uint64_t w0 = now_ns();
            nvn_queue_present_gpu_wait_timeout(nx, UINT64_MAX, 0);
            nvn_queue_present_release(nx);
            atomic_fetch_add(&g_pq_wait_ns, now_ns() - w0);
        }
        dm_thread_native_wait(0);
        return NVN_WINDOW_ACQUIRE_TEXTURE_RESULT_SUCCESS;
    }

    acq_wait_t *aw = calloc(1, sizeof *aw);
    if (!aw) die("acquire wait allocation failed");
    aw->win = o;
    aw->avail = at;
    aw->ticket = tk;
    aw->next = nx;
    aw->refs = 2;   // 1 for win->pending_acq, 1 for sync_t
    pthread_mutex_lock(&acq_mu);
    o->pending_acq = aw;
    pthread_mutex_unlock(&acq_mu);
    nvn_sync_set_acq((sync_t *)s, (uintptr_t)aw);
    return NVN_WINDOW_ACQUIRE_TEXTURE_RESULT_SUCCESS;
}
// The older API (NVN 53, Super Mario 3D World + Bowser's Fury): the queue waits for the texture on the GPU and no sync object is handed out. The host replays in submission order, so later commands already come after earlier presents; the same as WindowAcquireTexture without a sync object
NVN(nvnWindowFinalize, void, NVNwindow *w) {
    win_t *o = (win_t *)w;
    uint64_t drop[10] = {0}; int nd = 0;
    pthread_mutex_lock(&acq_mu);
    acq_wait_t *aw = (acq_wait_t *)o->pending_acq;
    if (aw) {
        while (aw->done == 1) pthread_cond_wait(&acq_cv, &acq_mu);
        if (aw->done == 0) {
            aw->done = 2; aw->win = NULL;
            if (aw->ticket) { drop[nd++] = aw->ticket; aw->ticket = 0; }
            if (aw->next) { drop[nd++] = aw->next; aw->next = 0; }
            pthread_cond_broadcast(&acq_cv);
        }
        o->pending_acq = NULL;
    }
    for (int i = 0; i < 4; i++) {
        if (o->ticket[i]) { drop[nd++] = o->ticket[i]; o->ticket[i] = 0; }
        if (o->next_ticket[i]) { drop[nd++] = o->next_ticket[i]; o->next_ticket[i] = 0; }
    }
    o->last_pres = 0;
    pthread_mutex_unlock(&acq_mu);
    if (aw) acq_wait_unref(aw);
    for (int i = 0; i < nd; i++) nvn_queue_present_release(drop[i]);
}
NVN(nvnQueueAcquireTexture, NVNqueueAcquireTextureResult, NVNqueue *q, NVNwindow *w, int *idx) {
    (void)q; return h_nvnWindowAcquireTexture(w, NULL, idx) == NVN_WINDOW_ACQUIRE_TEXTURE_RESULT_SUCCESS ? (NVNqueueAcquireTextureResult)0 : (NVNqueueAcquireTextureResult)1;
}

// Frame boundary: on each present, print / write to disk the call count of each NVN function for this frame
static uint64_t g_prev[NVN_NFUNC];
static FILE *g_tsv;
__attribute__((weak)) void dm_session_events_end_crash_exit(int exit_code) { (void)exit_code; }
static void dump_frame(void) {
    static int inited, nframes = 3, calls = 1;
    if (!inited) {
        inited = 1;
        const char *e = getenv("DM_NVN_FRAMES"); if (e) nframes = atoi(e);
        const char *c = getenv("DM_NVN_TSV_CALLS"); if (c) calls = atoi(c);   // 0 = write only the @ timing rows (pulling files from a real device has a size limit, and the call-count rows take about 2/3)
        const char *t = getenv("DM_NVN_TSV"); if (t && *t && !(g_tsv = fopen(t, "w"))) LOG("[RED] cannot open %s", t);   // an empty value (set but empty) is off: no fopen("") attempt
        if (g_tsv) fprintf(g_tsv, "# kind: nvn-per-frame  value = call count when name is an NVN function name; names starting with @ are timing probes (ms / count)\nframe\tname\tvalue\n");
    }
    uint64_t total = 0; unsigned nfn = 0;
    char line[8192]; size_t o = 0; line[0] = 0;
    if (!nvn_counting()) { if (!g_frame) LOG("[nvn] call counts off (DM_NVN_COUNT=1 turns them on)"); goto counts_done; }
    for (unsigned i = 0; i < NVN_NFUNC; i++) {
        uint64_t c = atomic_load(&nvn_slot[i].cnt), d = c - g_prev[i];
        g_prev[i] = c;
        if (!d) continue;
        total += d; nfn++;
        if (g_tsv && calls) fprintf(g_tsv, "%llu\t%s\t%llu\n", g_frame, nvn_names[i], d);
        if (g_frame <= (uint64_t)nframes && o < sizeof line - 96) o += snprintf(line + o, sizeof line - o, " %s=%llu", nvn_names[i] + 3, d);
    }
    if (g_frame <= (uint64_t)nframes) LOG("[nvn] %s %llu: %u functions %llu calls |%s", g_frame ? "frame" : "init", g_frame, nfn, total, line);
    else if (g_frame % 300 == 0) LOG("[nvn] frame %llu: %u functions %llu calls", g_frame, nfn, total);
counts_done:
    if (g_tsv) fflush(g_tsv);   // regress.py reads @t_s live even with call counts off.
    g_frame++; cs_dump();
    // Every 300 frames read resident memory for the graphics layer's memory report (mtl_mem_stat). Memory watchdog: when resident memory exceeds the cap, log a failure and exit on its own. On by default only on the Mac host (24 GB: runaway host memory
    // drags the whole machine into a kernel panic, which happened twice with other programs on the same machine), or set for tests with DM_MEM_CAP_GB=<integer>; the player's iOS app has no cap (exiting before the system kills it is pointless and only adds another kind of crash)
    if (g_frame % 300 == 0) { task_vm_info_data_t vi; mach_msg_type_number_t cnt = TASK_VM_INFO_COUNT;
        if (task_info(mach_task_self(), TASK_VM_INFO, (task_info_t)&vi, &cnt) == KERN_SUCCESS) { unsigned long long mb = (unsigned long long)(vi.phys_footprint >> 20); void mtl_mem_stat(unsigned long long, unsigned long long); mtl_mem_stat(g_frame, mb);
            static long cap = -1; if (cap < 0) { const char *e = getenv("DM_MEM_CAP_GB"); cap = e ? atol(e) : DM_MEM_CAP_DEFAULT_GB; }
            if (cap > 0 && mb > (unsigned long long)cap * 1024) { LOG("[RED] memory watchdog: resident %llu MB over the limit of %ld GB (frame %llu), exiting", mb, cap, (unsigned long long)g_frame); dm_session_events_end_crash_exit(86); _exit(86); } } }
    dm_guest_frame_tick();   // Deterministic guest clock (DM_DETCLOCK, hle_os.c) and per-frame cheats (dm_cheats_present)
}
// ---------- Timing instrumentation (per-frame rows written to DM_NVN_TSV: frame / @metric / value; every 300 frames a summary of p50 / p95 / max) ----------
#define TWIN 300
static double g_tw[6][TWIN]; static unsigned g_tn[6];
static double g_pres_iv[TWIN]; static unsigned g_presn;   // Present interval (ms; -1 = dropped by the system, 0 = no reading)
static double g_pres_exp[TWIN], g_pres_exp_last;   // how long that frame should have stayed on screen (ms, pres_expect_ms); the last one for slow_emit
// The hold (60 Hz vsyncs) each present was given, by present number, and the extended swap period in ms when set by vi::SetLayerExtendedSwapInterval (0 = none).
// On-screen intervals are read 8 presents late, so each is judged against the holds/periods of its own presents:
// with the frame step at 2 vsyncs every frame stays 33.3 ms, and at 40 fps VRR 25.0 ms, neither of which is a dropped frame
static uint8_t g_hold_ring[16];
static double g_ext_ms_ring[16];
static _Atomic int g_fs_fine;   // nvn_fstep.fine (fstep_tick): frames late at hold 2, the longest a 30 fps cap allows, each shown at the next vsync after its hold (nvn_game_fps)
static int fstep_hz(void);
static double pres_expect_ms(uint64_t n) {   // the interval between presents n - 1 and n shows frame n - 1: the display link holds it for its own present's hold, the Mac pacer spaces present n by n's, so the larger of the two
    int k = g_hold_ring[n % 16] > g_hold_ring[(n - 1) % 16] ? g_hold_ring[n % 16] : g_hold_ring[(n - 1) % 16];
    double held = (k ? k : 1) * 1000.0 / fstep_hz(), tgt = 1000.0 / mtl_fps_target();   // at least one frame period of the target (33.3 ms when the game itself asks for 30)
    double a = g_ext_ms_ring[(n - 1) % 16], b = g_ext_ms_ring[n % 16];
    if (a && b) return a > b ? a : b;   // the extended rate can be faster than one 60 Hz vsync
    double exp = held > tgt ? held : tgt;
    return a > exp ? a : b > exp ? b : exp;
}
__attribute__((weak)) double dm_brightness_now(void) { return -1; }
__attribute__((weak)) void dm_perf_present(double iv_ms) { (void)iv_ms; }   // Default (unit tests); strong definition in the host's diag.c: always-on performance record perf.txt
uint64_t dm_nvn_sub_cpu_ns(void) { return atomic_load(&g_cum_sub_cpu_ns); }   // Cumulative CPU nanoseconds for submit and queue replay, including present replay
__attribute__((weak)) int dm_thermal_now(void) { return -1; }   // Default (Mac); overridden by iOS front_ios.m   // default (Mac); the strong definition in the iOS front end front_ios.m overrides it
__attribute__((weak)) int dm_low_power_now(void) { return 0; }   // Low Power Mode (iOS front_ios.m); off on the Mac
// Per-frame ring for the long-frame log (GPU time only arrives 8 frames late, so store first and judge later)
#define LFN 16
typedef struct { uint64_t f; double fr, nv, t_s, make_ms, up_mb, up_ms; unsigned pso, lib, up, rup, hy; } lf_rec;   // hy: draws with a hybrid (pulling) pipeline
static lf_rec g_lf[LFN];
__attribute__((weak)) void dm_longframe_note(const char *what) { LOG("[longframe] %s", what); }   // Default (graphics unit tests); the strong definition in the host's diag.c adds scene context and writes perf.txt
extern void mtl_create_ns(uint64_t *lib_ns, uint64_t *pso_ns); extern void mtl_hybrid_stats(uint64_t *draws, uint64_t *made, uint64_t *none); extern uint64_t mtl_upload_bytes(void); extern void mtl_pkg_stats(uint64_t *uploads, uint64_t *reuploads);
static const char *const g_tname[6] = {"frame time", "frame work", "NVN submit+present", "GPU", "translation layer recording", "translation layer submit"};
static void tpush(int k, double v) { g_tw[k][g_tn[k]++ % TWIN] = v; }
// Thermal attribution (iOS DM_HEAT): per-frame GPU milliseconds are kept in a separate ring, taking the mean / p95 "since the last read" (at most the last HRN frames), without interfering with the timing summary's 300-frame window
#define HRN 1024
static double g_hr[HRN]; static uint64_t g_hn, g_hn_read;
static int dcmp(const void *a, const void *b);
void nvn_gpu_recent(double *avg, double *p95, unsigned *n) {
    uint64_t hi = g_hn, lo = g_hn_read > hi ? hi : g_hn_read; if (hi - lo > HRN) lo = hi - HRN; g_hn_read = hi;
    unsigned c = (unsigned)(hi - lo); static double v[HRN]; double s = 0;
    for (unsigned i = 0; i < c; i++) { v[i] = g_hr[(lo + i) % HRN]; s += v[i]; }
    qsort(v, c, sizeof *v, dcmp); *n = c; *avg = c ? s / c : -1; *p95 = c ? v[(c * 95) / 100 < c ? (c * 95) / 100 : c - 1] : -1;
}
static int dcmp(const void *a, const void *b) { double x = *(const double *)a, y = *(const double *)b; return (x > y) - (x < y); }
// Power over the window since the last summary, for the whole process: CPU energy (task_energy in nJ, Apple silicon), CPU time (100% = one core) and the share of it on performance cores,
// wakeups per second (interrupt / out of platform idle), GPU time per second (task_gpu_utilisation), thermal state, and the guest threads that yielded most (hle_thread.c);
// then render-target traffic per frame (attachment load / store bytes, passes that load and store everything, unwritten attachment stores saved) and guest-thread CPU by Switch priority
static void power_line(uint64_t frame) {
    static uint64_t pt, pe, pcpu, pp, piw, ppw, pg, pf, pld, pst, pfu, pudc; static mach_timebase_info_data_t tb; if (!tb.denom) mach_timebase_info(&tb);
    task_power_info_v2_data_t pw; mach_msg_type_number_t n = TASK_POWER_INFO_V2_COUNT;
    if (task_info(mach_task_self(), TASK_POWER_INFO_V2, (task_info_t)&pw, &n) != KERN_SUCCESS) return;
    uint64_t t = now_ns(), cpu = (pw.cpu_energy.total_user + pw.cpu_energy.total_system) * tb.numer / tb.denom, p = pw.task_ptime * tb.numer / tb.denom;
#if defined(__arm64__)
    uint64_t e = pw.task_energy;
#else
    uint64_t e = 0;
#endif
    uint64_t iw = pw.cpu_energy.task_interrupt_wakeups, idw = pw.cpu_energy.task_platform_idle_wakeups, g = pw.gpu_energy.task_gpu_utilisation;
    if (pt && t > pt) { double s = (t - pt) / 1e9; char yt[320]; dm_yield_top(yt, sizeof yt);
        double nf = frame > pf ? (double)(frame - pf) : 1;   // per frame: the fair comparison when one build holds the frame rate better than another
        LOG("[nvn] power up to frame %llu: CPU energy %.2f W, %.1f mJ per frame (%.1f fps); CPU %.0f%% (100 = one core), %.0f%% of it on performance cores; wakeups %.0f/s (out of platform idle %.0f); GPU %.1f ms/s; thermal %d; top yielders: %s", frame,
            (e - pe) / 1e9 / s, (e - pe) / 1e6 / nf, nf / s, (cpu - pcpu) / 1e7 / s, cpu > pcpu ? 100.0 * (double)(p - pp) / (double)(cpu - pcpu) : 0, (iw - piw) / s, (idw - ppw) / s, (g - pg) / 1e6 / s, dm_thermal_now(), yt);
        void mtl_dispatch_barrier_stats(uint64_t *, uint64_t *, uint64_t *, uint64_t *); static uint64_t pdg, pdc, pdu, pdn; uint64_t dg, dc, du, dn; mtl_dispatch_barrier_stats(&dg, &dc, &du, &dn);
        if (dg + dc + du + dn != pdg + pdc + pdu + pdn) LOG("[nvn] compute dispatches up to frame %llu: %llu after a barrier of the game's, %llu after a copy's range, %llu in the full order (a binding with no range), %llu with no barrier (DM_NVN_DISPATCH_BARRIER)", frame,
            (unsigned long long)(dg - pdg), (unsigned long long)(dc - pdc), (unsigned long long)(du - pdu), (unsigned long long)(dn - pdn));
        pdg = dg; pdc = dc; pdu = du; pdn = dn;
        { void mtl_tf_stats(uint64_t v[4]); static uint64_t ptf[4]; uint64_t tf[4]; mtl_tf_stats(tf);
          if (tf[0] + tf[1] > ptf[0] + ptf[1]) LOG("[nvn] transform feedback up to frame %llu, per frame: %.1f captures with the state on the CPU, %.1f through tf_prepare, in %.1f passes with %.1f barriers inside them", frame, (tf[0] - ptf[0]) / nf, (tf[1] - ptf[1]) / nf, (tf[2] - ptf[2]) / nf, (tf[3] - ptf[3]) / nf);
          memcpy(ptf, tf, sizeof ptf); }
        char rs[400]; mtl_res_stats(rs, sizeof rs); static uint64_t pbs, pbf; uint64_t bs, bf; mtl_barrier_stats(&bs, &bf);
        uint64_t mtl_cut_count(void), mtl_copy_cut_count(void), mtl_blit_splits(void); void mtl_ubd_stats(uint64_t *, uint64_t *); static uint64_t pcut, pccut, pbsp, pud, puc; uint64_t cut = mtl_cut_count(), ccut = mtl_copy_cut_count(), bsp = mtl_blit_splits(), ud, uc; mtl_ubd_stats(&ud, &uc);
        void mtl_ubp_stats(uint64_t *, uint64_t *, uint64_t *); static uint64_t ppm, ppr, ppf; uint64_t pm, pr, pf_; mtl_ubp_stats(&pm, &pr, &pf_);
        void mtl_lc_stats(uint64_t *, uint64_t *); static uint64_t plt, pll; uint64_t lt, ll; mtl_lc_stats(&lt, &ll);
        void mtl_ubp_why(uint64_t w[6]); static uint64_t pw5[6]; uint64_t w5[6]; mtl_ubp_why(w5);
        uint64_t ld, st, fu, udc = mtl_udc_saved_bytes(); mtl_bw(&ld, &st, &fu);
        void mtl_sm_stats(uint64_t *, uint64_t *, uint64_t *); static uint64_t psmp, psmc, psmw; uint64_t smp, smc, smw; mtl_sm_stats(&smp, &smc, &smw);
        void mtl_cshoist_stats(uint64_t *, uint64_t *, uint64_t *); static uint64_t pchm, pchd, pchs[8]; uint64_t chm, chd, chs[8]; mtl_cshoist_stats(&chm, &chd, chs);
        LOG("[nvn] residency set up to frame %llu: %s; draw-pass entry barriers full %llu / saved %llu; split submits %llu (%llu after buffer → texture copies); passes broken by copies / buffer updates %llu; in-pass uniform updates deferred %llu, passes ended to land them for a read %llu, partly covered blocks read from memory %llu (cached %llu, refused %llu: other GPU writes %llu, earlier submission running %llu, a report still to land %llu, copy or fill queued %llu, size %llu, unreadable %llu); waiting clears taken by a later pass %llu, landed in passes of their own %llu; slice-merged passes %llu (layer switches taken in %llu, waits for an amplified pipeline %llu); compute dispatches moved ahead of their pass %llu (sampling its depth %llu; "
            "scans stopped by a draw %llu, a dispatch %llu, a read of its writes %llu, depth written before it %llu, another op %llu); attachments per frame load %.0f MB / store %.0f MB, load-all store-all passes %.0f, saved by not storing unwritten attachments %.1f MB", frame, rs, (unsigned long long)(bf - pbf), (unsigned long long)(bs - pbs),
            (unsigned long long)(cut - pcut), (unsigned long long)(ccut - pccut), (unsigned long long)(bsp - pbsp), (unsigned long long)(ud - pud), (unsigned long long)(uc - puc), (unsigned long long)(pm - ppm), (unsigned long long)(pr - ppr), (unsigned long long)(pf_ - ppf), (unsigned long long)(w5[1] - pw5[1]), (unsigned long long)(w5[2] - pw5[2]), (unsigned long long)(w5[5] - pw5[5]), (unsigned long long)(w5[3] - pw5[3]), (unsigned long long)(w5[0] - pw5[0]), (unsigned long long)(w5[4] - pw5[4]), (unsigned long long)(lt - plt), (unsigned long long)(ll - pll), (unsigned long long)(smp - psmp), (unsigned long long)(smc - psmc), (unsigned long long)(smw - psmw), (unsigned long long)(chm - pchm), (unsigned long long)(chd - pchd),
            (unsigned long long)(chs[1] - pchs[1]), (unsigned long long)(chs[2] - pchs[2]), (unsigned long long)(chs[3] - pchs[3]), (unsigned long long)(chs[7] - pchs[7]), (unsigned long long)(chs[5] - pchs[5]),
            (ld - pld) / 1048576.0 / nf, (st - pst) / 1048576.0 / nf, (fu - pfu) / nf, (udc - pudc) / 1048576.0 / nf); pbs = bs; pbf = bf; pcut = cut; pccut = ccut; pbsp = bsp; pud = ud; puc = uc; ppm = pm; ppr = pr; ppf = pf_; memcpy(pw5, w5, sizeof pw5); plt = lt; pll = ll; psmp = smp; psmc = smc; psmw = smw; pchm = chm; pchd = chd; memcpy(pchs, chs, sizeof pchs);
        void mtl_geohoist_stats(uint64_t *, uint64_t *, uint64_t *); static uint64_t pgh, pgr, pgs[6]; uint64_t gh, gr, gs[6]; mtl_geohoist_stats(&gh, &gr, gs);
        if (gh != pgh || gr != pgr) LOG("[nvn] geometry hoist up to frame %llu: %llu draws prepared ahead of their pass in %llu runs; runs ended by a raster read %llu, a draw that cannot be passed %llu, the table %llu, a kernel or capture hazard %llu, a draw not lean %llu, another op %llu",
            frame, (unsigned long long)(gh - pgh), (unsigned long long)(gr - pgr), (unsigned long long)(gs[0] - pgs[0]), (unsigned long long)(gs[1] - pgs[1]), (unsigned long long)(gs[2] - pgs[2]),
            (unsigned long long)(gs[3] - pgs[3]), (unsigned long long)(gs[4] - pgs[4]), (unsigned long long)(gs[5] - pgs[5]));
        pgh = gh; pgr = gr; memcpy(pgs, gs, sizeof pgs);
        void mtl_geomesh_stats(uint64_t *, uint64_t *, uint64_t *, uint64_t *, uint64_t *); static uint64_t pmn, pmw, prd, prn, pre[5]; uint64_t mn, mw, rd, rn, re[5]; mtl_geomesh_stats(&mn, &mw, &rd, &rn, re);
        if (mn != pmn || mw != pmw) LOG("[nvn] geometry mesh draws up to frame %llu: %llu, and %llu through the compute path while their pipelines were built; %llu of them in %llu runs (one dispatch each), ended by an operation %llu, another draw %llu, the pass end %llu, a full table %llu, a fragment binding change %llu",
            frame, (unsigned long long)(mn - pmn), (unsigned long long)(mw - pmw), (unsigned long long)(rd - prd), (unsigned long long)(rn - prn),
            (unsigned long long)(re[0] - pre[0]), (unsigned long long)(re[1] - pre[1]), (unsigned long long)(re[2] - pre[2]), (unsigned long long)(re[3] - pre[3]), (unsigned long long)(re[4] - pre[4]));
        pmn = mn; pmw = mw; prd = rd; prn = rn; memcpy(pre, re, sizeof pre);
        uint64_t mtl_geocomp_stats(char *, size_t); char gc[768]; uint64_t gcn = mtl_geocomp_stats(gc, sizeof gc);   // why geometry draws took the compute path (nvn_geometry.inc GCP_*)
        if (gcn) LOG("[nvn] geometry compute path up to frame %llu: %s", frame, gc);
        void mtl_fb_stats(uint64_t *, uint64_t *, uint64_t *, uint64_t *); static uint64_t pfs, pfr, pft, pfw; uint64_t fs_, fr, ft, fw; mtl_fb_stats(&fs_, &fr, &ft, &fw);   // same-pass feedback (nvn_mtl.m fb_prepare)
        if (fs_ != pfs || fr != pfr || ft != pft) LOG("[nvn] same-pass feedback up to frame %llu, per frame: %.1f snapshots taken, %.1f draws reused one, %.1f read the tile (%.1f waited for their pipeline)",
            frame, (fs_ - pfs) / nf, (fr - pfr) / nf, (ft - pft) / nf, (fw - pfw) / nf);
        pfs = fs_; pfr = fr; pft = ft; pfw = fw;
        void mtl_dbnd_stats(uint64_t *, uint64_t *, uint64_t *, uint64_t *); static uint64_t pdbo, pdbd, pdbc, pdbe; uint64_t dbo, dbd, dbc, dbe; mtl_dbnd_stats(&dbo, &dbd, &dbc, &dbe);
        if (dbo != pdbo || dbd != pdbd || dbe != pdbe) LOG("[nvn] depth bounds up to frame %llu, per frame: %.1f ops, %.1f tested draws, %.1f encoder calls, %.1f empty skipped",
            frame, (dbo - pdbo) / nf, (dbd - pdbd) / nf, (dbc - pdbc) / nf, (dbe - pdbe) / nf);
        pdbo = dbo; pdbd = dbd; pdbc = dbc; pdbe = dbe;
        static uint64_t pps[POOL_STATS]; uint64_t ps[POOL_STATS]; mtl_pool_stats(ps);   // the tables of handles traced to no slot (nvn_mtl.m pool_gpu)
        if (ps[0] != pps[0] || ps[2] != pps[2] || ps[3] != pps[3]) {
            uint64_t into = ps[6] - pps[6], whole = ps[8] - pps[8] + ps[9] - pps[9] + ps[10] - pps[10];
            LOG("[nvn] pool tables up to frame %llu, per frame: %.2f built whole (%.2f ms), %.2f patched, %.2f kept; of these two %.2f over memory pool changes, %.2f over a new submission; "
                "patches into a spare of their table %.2f (%.0f entries written each), copied whole %.2f (no spare of the table %.2f, none finished %.2f, the log past them %.2f), %.3f ms; buffers %.1f MB in tables, %.1f MB spare",
                frame, (ps[0] - pps[0]) / nf, (ps[1] - pps[1]) / 1e3 / nf, (ps[2] - pps[2]) / nf, (ps[3] - pps[3]) / nf, (ps[4] - pps[4]) / nf, (ps[5] - pps[5]) / nf,
                into / nf, into ? (double)(ps[7] - pps[7]) / (double)into : 0.0, whole / nf, (ps[8] - pps[8]) / nf, (ps[9] - pps[9]) / nf, (ps[10] - pps[10]) / nf, (ps[11] - pps[11]) / 1e3 / nf, ps[12] / 1048576.0, ps[13] / 1048576.0); }
        memcpy(pps, ps, sizeof pps);
        void mtl_gsb_stats(uint64_t *, uint64_t *); static uint64_t pgn, pgb; uint64_t gn, gb; mtl_gsb_stats(&gn, &gb);   // GPU textures' writes stored into their storage (nvn_mtl.m gsb_store)
        if (gn != pgn) LOG("[nvn] GPU texture storage up to frame %llu: %llu regions, %.1f MB written into their storage on the GPU (%.2f regions, %.2f MB per frame)",
            frame, (unsigned long long)(gn - pgn), (gb - pgb) / 1048576.0, (gn - pgn) / nf, (gb - pgb) / 1048576.0 / nf);
        pgn = gn; pgb = gb;
        char tc[400]; dm_thread_cpu(tc, sizeof tc, s);
        LOG("[nvn] threads up to frame %llu: CPU %s", frame, tc); }
    else { char yt[320], rs[400], tc[400]; dm_yield_top(yt, sizeof yt); mtl_res_stats(rs, sizeof rs); dm_thread_cpu(tc, sizeof tc, 1); }   // the first call only takes the baselines
    pt = t; pe = e; pcpu = cpu; pp = p; piw = iw; ppw = idw; pg = g; pf = frame; mtl_bw(&pld, &pst, &pfu); pudc = mtl_udc_saved_bytes();
}
static void pkg_miss_fmt(char *buf, size_t n) {
    uint64_t mi = 0;
    if (mtl_pkg_miss(&mi)) snprintf(buf, n, "missed %llu (cumulative)", (unsigned long long)mi);
    else snprintf(buf, n, "missed not checked (DM_NVN_DIRTYCHECK off)");
}
static void tsummary(uint64_t frame) {
    char line[1024]; size_t o = 0;
    for (int k = 0; k < 6; k++) {
        unsigned n = g_tn[k] < TWIN ? g_tn[k] : TWIN; if (!n) continue;
        double v[TWIN]; memcpy(v, g_tw[k], n * sizeof *v); qsort(v, n, sizeof *v, dcmp);
        o += snprintf(line + o, sizeof line - o, " %s p50 %.2f / p95 %.2f / max %.2f ms (%u frames);", g_tname[k], v[n / 2], v[(n * 95) / 100 < n ? (n * 95) / 100 : n - 1], v[n - 1], n);
    }
    LOG("[nvn] timing up to frame %llu:%s", frame, line);
    { static uint64_t pic; uint64_t ic = atomic_load(&g_itv_changes);   // the game's own pacing at work: a game that drops to its half rate and back does it here
      if (ic != pic) LOG("[nvn] present interval up to frame %llu: the game changed it %llu times (%llu since the start)", frame, (unsigned long long)(ic - pic), (unsigned long long)ic); pic = ic; }
    { void mtl_pso_line(char *, size_t); char pl[1024]; mtl_pso_line(pl, sizeof pl); LOG("[nvn] pipelines up to frame %llu: %s", frame, pl); }
    double tgt = 1000.0 / (atomic_load(&g_fs_fine) ? 30 : mtl_fps_target());   // milliseconds one frame should take: 16.7 at 60 fps, 33.3 when the game itself asks for 30 or at a 30 cap whose late frames the 60 Hz link shows (the over-time / dropped-frame counts below use it)
    { unsigned n = g_tn[0] < TWIN ? g_tn[0] : TWIN, over = 0; double v[TWIN];   // frame interval gets its own line (M1 baseline): number of frames longer than one frame period in this window and p99
      if (n) { memcpy(v, g_tw[0], n * sizeof *v); qsort(v, n, sizeof *v, dcmp); for (unsigned i = 0; i < n; i++) over += v[i] > tgt;
        LOG("[nvn] frame interval up to frame %llu: >%.1fms %u / %u frames, p99 %.2f ms", frame, tgt, over, n, v[(n * 99) / 100 < n ? (n * 99) / 100 : n - 1]); } }
    { unsigned n = g_presn < TWIN ? g_presn : TWIN, k = 0, drop = 0, discard = 0, over[3] = {0}; double v[TWIN], vs = 1000.0 / fstep_hz();   // on-screen present: dropped frame = on screen longer than its hold × 1.5 (pres_expect_ms) or discarded
      // over: intervals at their hold, one vsync longer and two or more longer (at hold 2: 33.3 / 50 / 66.7 ms and more; a frame late at hold 2 shows 50 ms on the 60 Hz link, 66.7 on the 30 Hz one)
      for (unsigned i = 0; i < n; i++) { double x = g_pres_iv[i]; if (x < 0) { drop++; discard++; } else if (x > 0) { v[k++] = x; drop += x > g_pres_exp[i] * 1.5; over[x < g_pres_exp[i] + 0.5 * vs ? 0 : x < g_pres_exp[i] + 1.5 * vs ? 1 : 2]++; } }
      task_vm_info_data_t vi; mach_msg_type_number_t vc = TASK_VM_INFO_COUNT; double fp = task_info(mach_task_self(), TASK_VM_INFO, (task_info_t)&vi, &vc) == KERN_SUCCESS ? vi.phys_footprint / 1048576.0 : -1;
      double br = dm_brightness_now();   // footprint / brightness are carried on the on-screen present row: does not depend on the tick-entry observation gate (camp runs have it too)
      if (k) { qsort(v, k, sizeof *v, dcmp); LOG("[nvn] on-screen up to frame %llu: %u frames, dropped %u (discarded %u), p99 %.2f ms; intervals at the hold / one vsync longer / two or more %u / %u / %u; footprint %.0f MiB; brightness %.2f; thermal %d", frame, k + discard, drop, discard, v[(k * 99) / 100 < k ? (k * 99) / 100 : k - 1], over[0], over[1], over[2], fp, br, dm_thermal_now()); }
      g_presn = 0; }
    power_line(frame);
    { static uint64_t prev[6], pf; uint64_t v[6]; mtl_vbuf_stats(&v[0], &v[1], &v[2], &v[3], &v[4], &v[5]);
      if (pf && frame > pf) { double nf = (double)(frame - pf);
          LOG("[nvn] vertex bindings up to frame %llu: per frame address lookups %.0f / reused %.0f, vertex table writes %.0f / skipped %.0f, streams not 4-byte aligned copied %.1f (%.2f MB)", frame,
              (v[0] - prev[0]) / nf, (v[1] - prev[1]) / nf, (v[2] - prev[2]) / nf, (v[3] - prev[3]) / nf, (v[4] - prev[4]) / nf, (v[5] - prev[5]) / nf / 1048576.0); }
      memcpy(prev, v, sizeof prev); pf = frame; }
    { static uint64_t pi, pc, pd, pf; uint64_t ci = atomic_load(&g_cum_sub_instr), cc = atomic_load(&g_cum_sub_cpu_ns), ps_, dr_; mtl_stats(&ps_, &dr_);   // translation layer
      if (pf && frame > pf && dr_ > pd) LOG("[nvn] translation up to frame %llu: %.0f instructions per draw, submit per frame %.2f M instructions / CPU %.3f ms, %.0f draws per frame", frame,
          (double)(ci - pi) / (double)(dr_ - pd), (ci - pi) / 1e6 / (double)(frame - pf), (cc - pc) / 1e6 / (double)(frame - pf), (double)(dr_ - pd) / (double)(frame - pf));
      { static uint64_t py, pk, pw; uint64_t cy = atomic_load(&g_cum_sub_cyc), ck = atomic_load(&g_cum_sub_sys_ns), cw = atomic_load(&g_cum_sub_wall_ns);
        if (pf && frame > pf && ci > pi && cy > py) { double nf = (double)(frame - pf), cyc = (double)(cy - py), cpu = (double)(cc - pc);
          qos_class_t qc = QOS_CLASS_UNSPECIFIED; int rp = 0; pthread_get_qos_class_np(pthread_self(), &qc, &rp);
          uint64_t aw = 0, ag = 0; int an = 0; void mtl_alloc_stats(uint64_t *, uint64_t *, int *); mtl_alloc_stats(&aw, &ag, &an);
          static uint64_t pyn, pyns; uint64_t yn = 0, yns = 0; dm_main_yield_stats(&yn, &yns);
          LOG("[nvn] translation detail up to frame %llu: submit per frame %.2f M cycles (%.2f cycles per instruction), CPU %.3f ms of which kernel %.3f ms, wall clock %.3f ms; mean clock %.2f GHz (cycles / CPU time); this thread's QoS %#x; allocator pools %d, GPU waits so far %llu; real-time declared computation %.2f ms; main thread yields per frame %.0f / %.3f ms", frame,
              cyc / 1e6 / nf, cyc / (double)(ci - pi), cpu / 1e6 / nf, (double)(ck - pk) / 1e6 / nf, (double)(cw - pw) / 1e6 / nf, cpu > 0 ? cyc / cpu : 0, (unsigned)qc, an, (unsigned long long)aw, g_rt_comp_ms, (double)(yn - pyn) / nf, (double)(yns - pyns) / 1e6 / nf); pyn = yn; pyns = yns; }
        if (frame % 300 == 0) { unsigned wn = 0; uint32_t wq = dm_guest_work_qos(&wn); char rl[1024]; rt_line(rl, sizeof rl);   // the declaring threads themselves, not the thread presenting (the game may present from another)
            LOG("[nvn] thread policy: %s; %u guest worker threads QoS %#x; present QoS %#x", rl, wn, wq, mtl_present_qos()); }
        py = cy; pk = ck; pw = cw; }
      { static uint64_t pwr[6]; uint64_t wr[6]; nq_wait_range_stats(wr);   // InvalidateMappedRange's wait for queued GPU writes (nvn_queue.inc)
        if (pf && frame > pf && wr[0] > pwr[0]) { double nf = (double)(frame - pf);
            LOG("[nvn] readback waits up to frame %llu (InvalidateMappedRange), per frame: %.1f calls, %.2f waited for a writer's translation (%.3f ms), %.2f for the GPU to run it (%.3f ms); longest call %.3f ms", frame,
                (double)(wr[0] - pwr[0]) / nf, (double)(wr[1] - pwr[1]) / nf, (double)(wr[3] - pwr[3]) / 1e6 / nf, (double)(wr[2] - pwr[2]) / nf, (double)(wr[4] - pwr[4]) / 1e6 / nf, (double)wr[5] / 1e6); }
        memcpy(pwr, wr, sizeof pwr); }
      pi = ci; pc = cc; pd = dr_; pf = frame; }
    uint64_t up, re, es = mtl_pkg_edge_skips(), fa, pr, op, oc, ea, eb, ep, ef, efb, wtb, wtn; mtl_pkg_stats(&up, &re); mtl_pkg_edge_stats(&ea, &eb, &ep, &ef, &efb); mtl_wt_stats(&wtb, &wtn); nvn_dirty_stats(&fa, &pr); nvn_dirty_open_stats(&op, &oc);
    { uint64_t sh, st, sm; mtl_spare_stats(&sh, &st, &sm); LOG("[nvn] packaged textures' spares: held %llu, retired idle or at memory pressure %llu, %llu MB", (unsigned long long)sh, (unsigned long long)st, (unsigned long long)sm); }
    char mib[64]; pkg_miss_fmt(mib, sizeof mib);
    LOG("[nvn] packaged textures: first uploads %llu, re-uploads on pool content change %llu, sub-region blits %llu (%llu KB), writes beside a texture only (not re-uploaded) %llu, edge snapshots %llu (%llu KB, peak %llu KB, failed %llu / %llu KB); write-protection faults %llu, pages unprotected before host writes %llu, opened for pool buffers %llu (changed while open %llu); %s; CPU-written textures alive %u", up, re, (unsigned long long)wtb, (unsigned long long)(wtn >> 10), es, (unsigned long long)ea, (unsigned long long)(eb >> 10), (unsigned long long)(ep >> 10), (unsigned long long)ef, (unsigned long long)(efb >> 10), fa, pr, op, oc, mib, mtl_cpu_tex_count());
    memset(g_tn, 0, sizeof g_tn);
}
// DM_SLOWFRAME=1 (test switch, read over the log port on a real device): per-frame timings are first stored in a ring of the last 16 frames; dropped frames are judged 8 frames late (GPU / on-screen present times are back by then),
// and only for dropped frames is one line "[slowframe]\t<frame number>\t@<name>=<value>..." written to the log, plus one denominator line every 300 frames. No per-frame file is written: the log tee fsyncs every line, and writing line by line would disturb the readings
#define SRN 16
static struct { uint64_t f; int n; const char *k[64]; double v[64]; } g_sr[SRN];
static int g_slow = -1;
static int slow_on(void) {
    if (g_slow < 0) { const char *e = getenv("DM_SLOWFRAME"); g_slow = e && *e && strcmp(e, "0") && strcmp(e, "off"); }
    return g_slow;
}
static int frame_rec(void) { return g_tsv || slow_on(); }
static void trow(uint64_t f, const char *name, double v) {
    if (g_tsv) fprintf(g_tsv, "%llu\t%s\t%.3f\n", f, name, v);
    if (slow_on()) { __typeof__(g_sr[0]) *r = &g_sr[f % SRN]; if (r->f != f) { r->f = f; r->n = 0; } if (r->n < 64) { r->k[r->n] = name; r->v[r->n++] = v; } }
}
static double srow(uint64_t f, const char *name, double dflt) {
    __typeof__(g_sr[0]) *r = &g_sr[f % SRN];
    if (r->f == f) for (int i = 0; i < r->n; i++) if (!strcmp(r->k[i], name)) return r->v[i];
    return dflt;
}
// Dropped-frame definition: on-screen present interval > the frame's hold (pres_expect_ms: 16.7 ms at 60 fps, 33.3 ms at 30 or with the frame step at 2 vsyncs) ×1.5 or −1; without a window (no on-screen present time) fall back to the present call interval
static void slow_emit(uint64_t f) {
    static uint64_t judged, slow;
    double pm = srow(f, "@presented_ms", 0), fr = srow(f, "@frame_ms", 0), lim = (g_pres_exp_last > 0 ? g_pres_exp_last : 1000.0 / mtl_fps_target()) * 1.5;   // called right after that frame's interval was recorded
    int has = mtl_has_window(), bad = has ? (pm > lim || pm < 0) : fr > lim;
    if (has ? pm != 0 : fr != 0) judged++;
    if (bad) {
        slow++;
        char b[4096]; size_t o = snprintf(b, sizeof b, "[slowframe]\t%llu", f);
        __typeof__(g_sr[0]) *r = &g_sr[f % SRN];
        for (int i = 0; i < r->n && o < sizeof b - 64; i++) o += snprintf(b + o, sizeof b - o, "\t%s=%.3f", r->k[i], r->v[i]);
        double m = 0; for (uint64_t p = f >= 3 ? f - 3 : 0; p < f; p++) { double x = srow(p, "@frame_ms", 0); if (x > m) m = x; }
        snprintf(b + o, sizeof b - o, "\t@prev3_max_frame_ms=%.3f", m);
        fprintf(stderr, "%s\n", b);
    }
    if (f % 300 == 0) fprintf(stderr, "[slowframe]\t#\tup to frame %llu\tjudged=%llu\tslow=%llu\tcriterion=%s\n", f, judged, slow, has ? "on-screen interval" : "present call interval (no window)");
}
// Time-constraint (real-time) policies: period = the frame's deadline (rt_period_ns, the present period), constraint = the period, computation = the CPU time the thread needs
// per frame (nvn_rt.h: the larger of 1.25 x the p90 and 1.1 x the peak of the last 120 frames, re-declared when it moves by more than 15%). The declaration is how the scheduler
// and the performance controller learn the frame deadline: on an iPhone the controller sets the clock and the core type so that each declared thread fits its period, and a
// thread with no declaration has no deadline for it. The acquire thread declares it, and so do the host threads that carry the rest of a frame's CPU work, the queue replay
// (nvn_queue.inc nq_worker) and the encode thread (nvn_rec.h rec_thread), each with its own computation once a first window of frames has measured it (declared too low,
// a thread is held up every frame it needs more). At Ocarina of Time's 30 fps cap on an iPhone 17 only the acquire thread (the guest's main thread) declared: it fit its
// 33 ms on the efficiency cores, the replay thread took 23 ms of CPU a frame at 1.55 GHz behind it, and the process ran 1-5% of its CPU time on performance cores at 25 fps.
// DM_RT=0 leaves every thread on its QoS (for power A/B); DM_RT_FRAME=0 declares on the acquire thread only; DM_RT_COMP=<ms> fixes the acquire thread's computation
// (default auto). The acquire thread declares 2 ms at its first period, before any window, as it always has.
static int rt_on(void) { static int v = -1; if (v < 0) { const char *e = getenv("DM_RT"); v = !(e && !strcmp(e, "0")); if (!v) LOG("[nvn] DM_RT=0: no thread gets a time-constraint policy (QoS only)"); } return v; }
static int rt_frame_on(void) { static int v = -1; if (v < 0) { const char *e = getenv("DM_RT_FRAME"); v = !(e && !strcmp(e, "0")); if (!v && rt_on()) LOG("[nvn] DM_RT_FRAME=0: only the acquire thread declares a time-constraint policy"); } return v; }
static int rt_comp_fixed_ms(void) { static int v = -2; if (v == -2) { const char *e = getenv("DM_RT_COMP"); v = e && *e && strcmp(e, "auto") ? atoi(e) : -1; } return v; }   // −1 = auto
#define RT_THREADS 8
typedef struct {
    const char *name; mach_port_t port; uint64_t tid; int acq;   // tid: the thread's ID (pthread_threadid_np), which the port is checked against before another thread acts on it; acq: an acquire thread
    nvn_rt r; uint64_t cyc;   // the thread's cycles at its last sample
    _Atomic uint64_t period_ns, comp_us;   // the period and computation declared (0: none), read by the thread policy line
    unsigned ndecl; int retired;   // retired: an acquire thread that stopped acquiring, put back on the standard policy (rt_retire); the slot may go to the next acquire thread
    _Atomic uint64_t seen_ns;   // an acquire thread's last acquire (now_ns), which rt_stall_check reads: wall time, as the frame count stands still while the only acquire thread is away
    _Atomic int ready, pri, base, pol;   // the thread's priority, base priority and policy at its last sample (thread_info)
    _Atomic uint64_t frames, demoted, cpu_ns, cycles;   // since the last thread policy line: frames sampled, of them declared but below real-time priority (the kernel's fail-safe demotes
                                                        // a real-time thread that runs about 1.5 s without blocking), and the thread's CPU time and cycles
} rt_thr;
static rt_thr g_rtt[RT_THREADS]; static _Atomic int g_rtt_n;
static _Atomic uint64_t g_rt_frame_ns;   // the period the acquire thread declares; the frame threads follow it
static pthread_mutex_t g_rt_mu = PTHREAD_MUTEX_INITIALIZER;   // the acquire threads' slots (rt_acquire): several threads may acquire, and one retires another's
static void rt_init(rt_thr *t, const char *name, int acq, uint64_t tid) {   // on the thread itself
    t->name = name; t->acq = acq; t->tid = tid; t->port = pthread_mach_thread_np(pthread_self());
    memset(&t->r, 0, sizeof t->r); t->cyc = 0; t->ndecl = 0; t->retired = 0; atomic_store(&t->period_ns, 0); atomic_store(&t->comp_us, 0);
    atomic_store(&t->seen_ns, 0);
    atomic_store(&t->frames, 0); atomic_store(&t->demoted, 0); atomic_store(&t->cpu_ns, 0); atomic_store(&t->cycles, 0); atomic_store(&t->ready, 1);
}
static uint64_t rt_self_tid(void) { uint64_t id = 0; pthread_threadid_np(NULL, &id); return id; }
static rt_thr *rt_register(const char *name, int acq) {   // on the thread itself
    int i = atomic_fetch_add(&g_rtt_n, 1); if (i >= RT_THREADS) { atomic_fetch_sub(&g_rtt_n, 1); return NULL; }
    rt_thr *t = &g_rtt[i]; rt_init(t, name, acq, rt_self_tid()); return t;
}
static int rt_allowed(const rt_thr *t) { return rt_on() && (t->acq || rt_frame_on()); }
static void rt_declare(rt_thr *t, uint64_t period_ns, double comp_ms) {
    static mach_timebase_info_data_t tb; if (!tb.denom) mach_timebase_info(&tb);
    double cap = period_ns * 0.9 / 1e6; if (comp_ms > cap) comp_ms = cap; if (comp_ms < 1) comp_ms = 1;
    uint64_t comp_ns = (uint64_t)(comp_ms * 1e6);
    thread_time_constraint_policy_data_t p = {
        .period = (uint32_t)(period_ns * tb.denom / tb.numer), .computation = (uint32_t)(comp_ns * tb.denom / tb.numer),
        .constraint = (uint32_t)(period_ns * tb.denom / tb.numer), .preemptible = 1};
    kern_return_t kr = thread_policy_set(t->port, THREAD_TIME_CONSTRAINT_POLICY, (thread_policy_t)&p, THREAD_TIME_CONSTRAINT_POLICY_COUNT);
    if (kr == KERN_SUCCESS) { t->r.comp_ms = comp_ms; atomic_store(&t->period_ns, period_ns); atomic_store(&t->comp_us, comp_ns / 1000); if (t->acq) g_rt_comp_ms = comp_ms; }
    if (++t->ndecl <= 20 || kr != KERN_SUCCESS)
        LOG("[nvn] %s time-constraint policy (period %.3f ms, computation %.3f ms) %s%s", t->name, period_ns / 1e6, comp_ms, kr == KERN_SUCCESS ? "set" : "failed to set", t->ndecl == 20 ? "; further declarations of this thread only in the thread policy line" : "");
}
// On the thread itself, before each piece of its work: one sample a presented frame (its CPU and cycles, its priority), and the declaration when the period or the need moved
static void rt_tick(rt_thr *t, uint64_t period_ns) {
    uint64_t f = atomic_load_explicit(&g_frame, memory_order_relaxed), declared = atomic_load_explicit(&t->period_ns, memory_order_relaxed);
    int period_moved = period_ns && period_ns != declared && (t->acq || t->r.comp_ms > 0);
    if (f == t->r.frame && !period_moved) return;
    if (f != t->r.frame) {
        uint64_t cpu = clock_gettime_nsec_np(CLOCK_THREAD_CPUTIME_ID), ins, cyc; thr_counts(&ins, &cyc);
        if (t->r.frame && f > t->r.frame) {
            thread_extended_info_data_t xi; mach_msg_type_number_t xc = THREAD_EXTENDED_INFO_COUNT;
            if (thread_info(t->port, THREAD_EXTENDED_INFO, (thread_info_t)&xi, &xc) == KERN_SUCCESS) {
                atomic_store(&t->pri, xi.pth_curpri); atomic_store(&t->base, xi.pth_priority); atomic_store(&t->pol, xi.pth_policy);
                if (declared && xi.pth_curpri < 97) atomic_fetch_add(&t->demoted, 1);   // 97: BASEPRI_RTQUEUES, where a time-constraint thread runs
            }
            atomic_fetch_add(&t->frames, 1); atomic_fetch_add(&t->cpu_ns, cpu - t->r.cpu); atomic_fetch_add(&t->cycles, cyc - t->cyc);
        }
        t->cyc = cyc;
        double c = nvn_rt_sample(&t->r, f, cpu, (double)(period_ns ? period_ns : declared) / 1e6);
        if (c > 0 && period_ns && rt_allowed(t) && !(t->acq && rt_comp_fixed_ms() > 0) && (declared || !t->acq)) { rt_declare(t, period_ns, c); return; }
    }
    if (period_moved && rt_allowed(t)) {   // a new period: the acquire thread declares at once (DM_RT_COMP, what it declared so far, or 2 ms the first time), a frame thread with what it measured
        int fx = t->acq ? rt_comp_fixed_ms() : -1;
        rt_declare(t, period_ns, fx > 0 ? fx : t->r.comp_ms > 0 ? t->r.comp_ms : 2);
    }
}
// Back from a time-constraint policy, set from another thread. That policy took the thread's QoS away, which the standard policy does not restore and the thread cannot set again
// itself (EPERM), so it would run at priority 31 beside guest threads at user-interactive (47). Importance 15 gives it 46; its next time-constraint declaration replaces it
static void rt_standard(thread_act_t port) {
    thread_standard_policy_data_t st = {0}; thread_policy_set(port, THREAD_STANDARD_POLICY, (thread_policy_t)&st, THREAD_STANDARD_POLICY_COUNT);
    thread_precedence_policy_data_t pr = {15}; thread_policy_set(port, THREAD_PRECEDENCE_POLICY, (thread_policy_t)&pr, THREAD_PRECEDENCE_POLICY_COUNT);
}
// Under g_rt_mu, on the acquire thread `self`: another acquire thread that has not acquired for a whole window of frames goes back to the standard policy. It no longer carries
// the frame, and a time-constraint policy left on it would keep the deadline and the computation it declared for whatever it runs now. Its port is used only while it still
// names that thread (a thread that ended leaves its port name free for reuse). The slot is reused for the next new acquire thread, or by its own thread when it acquires again
static void rt_retire(const rt_thr *self) {
    uint64_t f = atomic_load_explicit(&g_frame, memory_order_relaxed); int nt = atomic_load(&g_rtt_n); if (nt > RT_THREADS) nt = RT_THREADS;
    for (int i = 0; i < nt; i++) { rt_thr *o = &g_rtt[i];
        if (o == self || !atomic_load(&o->ready) || !o->acq || o->retired || f < o->r.frame + RT_WIN) continue;
        thread_identifier_info_data_t ii; mach_msg_type_number_t ic = THREAD_IDENTIFIER_INFO_COUNT; int same = thread_info(o->port, THREAD_IDENTIFIER_INFO, (thread_info_t)&ii, &ic) == KERN_SUCCESS && ii.thread_id == o->tid;
        if (same && atomic_load(&o->period_ns)) rt_standard(o->port);
        LOG("[nvn] acquire thread %llu stopped acquiring %llu frames ago%s", (unsigned long long)o->tid, (unsigned long long)(f - o->r.frame), same ? (atomic_load(&o->period_ns) ? ": back to the standard policy" : "") : " and has ended");
        o->retired = 1; atomic_store(&o->period_ns, 0); atomic_store(&o->comp_us, 0);
    }
}
// An acquire thread that stops acquiring for RT_STALL_NS of wall time (and 8 of its periods) goes back to the standard policy, whether or not another thread acquires.
// rt_retire counts presented frames and runs on another acquire thread, so it never acts for the only acquire thread: when the game's main thread leaves the frame loop
// for one long piece of CPU work (Mario Kart World at the end of a race, GitHub issue #1859), no frame is presented and the policy stayed. The kernel's fail-safe demotes a
// time-constraint thread that computes about 0.9 s without blocking to priority 0 until it blocks, which puts the rest of the work on the efficiency cores. Measured on an M2 Max
// with a fixed burst: 13-18% of it on performance cores and 2.1-2.7 times its wall time on an idle Mac, and 32.7 s against 3.5 s beside 12 busy user-interactive threads; back
// on the standard policy, also when that comes after the demotion, 100% and its own time. A timer on a host queue looks every 100 ms, as the thread itself runs guest code.
// Its next acquire declares at once what it had (rt_acquire). The caller holds no lock
#define RT_STALL_NS 250000000ull
static uint64_t rt_stall_wait(uint64_t pn) { return pn * 8 > RT_STALL_NS ? pn * 8 : RT_STALL_NS; }
static int rt_any_stalled(uint64_t now) {   // lock-free fast path so the utility timer does not take g_rt_mu against the RT acquire thread during normal frames
    int nt = atomic_load(&g_rtt_n); if (nt > RT_THREADS) nt = RT_THREADS;
    for (int i = 0; i < nt; i++) { rt_thr *o = &g_rtt[i];
        if (!atomic_load(&o->ready)) continue;
        uint64_t pn = atomic_load(&o->period_ns), seen = atomic_load(&o->seen_ns);
        if (pn && seen && now >= seen + rt_stall_wait(pn)) return 1;
    }
    return 0;
}
static void rt_stall_check(uint64_t now) {
    if (!rt_any_stalled(now)) return;
    pthread_mutex_lock(&g_rt_mu);
    int nt = atomic_load(&g_rtt_n); if (nt > RT_THREADS) nt = RT_THREADS;
    for (int i = 0; i < nt; i++) { rt_thr *o = &g_rtt[i];
        if (!atomic_load(&o->ready) || !o->acq || o->retired) continue;
        uint64_t pn = atomic_load(&o->period_ns), seen = atomic_load(&o->seen_ns);
        if (!pn || !seen || now < seen + rt_stall_wait(pn)) continue;
        thread_identifier_info_data_t ii; mach_msg_type_number_t ic = THREAD_IDENTIFIER_INFO_COUNT; int same = thread_info(o->port, THREAD_IDENTIFIER_INFO, (thread_info_t)&ii, &ic) == KERN_SUCCESS && ii.thread_id == o->tid;
        if (same) rt_standard(o->port);
        static int nl; if (nl++ < 8) LOG("[nvn] acquire thread %llu has not acquired for %.0f ms%s", (unsigned long long)o->tid, (now - seen) / 1e6, same ? ": back to the standard policy until it acquires again" : " and has ended");
        o->retired = 1; atomic_store(&o->period_ns, 0); atomic_store(&o->comp_us, 0);
    }
    pthread_mutex_unlock(&g_rt_mu);
}
#ifndef RT_STALL_NO_TIMER   // t_rt_comp and t_rt_stall drive rt_stall_check themselves: a late timer on a loaded machine would change the policy counts they check
static void rt_stall_tick(void *unused) { (void)unused; rt_stall_check(now_ns()); }
static dispatch_source_t g_rt_stall_timer;   // held for good: this file is also built under ARC by tests that include it, where a local would end the timer
static void rt_stall_init(void *unused) {
    (void)unused; g_rt_stall_timer = dispatch_source_create(DISPATCH_SOURCE_TYPE_TIMER, 0, 0, dispatch_get_global_queue(QOS_CLASS_UTILITY, 0));
    dispatch_source_set_timer(g_rt_stall_timer, dispatch_time(DISPATCH_TIME_NOW, 100 * NSEC_PER_MSEC), 100 * NSEC_PER_MSEC, 20 * NSEC_PER_MSEC);
    dispatch_source_set_event_handler_f(g_rt_stall_timer, rt_stall_tick); dispatch_resume(g_rt_stall_timer);
}
#endif
// The acquire threads, every acquire. Each thread that acquires has its own slot: a thread's CPU clock and its policy are its own, so a game that acquires from a new thread
// (or from two in turn) gets each thread's computation measured on that thread and declared on it, not one thread's clock subtracted from another's and the policy left on the
// first (PR #2137). Sampling once per presented frame (rt_tick) covers a frame acquired in several calls with its whole work
static void rt_acquire(uint64_t period_ns) {
    static _Thread_local rt_thr *t; static _Thread_local uint64_t tid; static int full;
    if (!tid) tid = rt_self_tid();
    atomic_store_explicit(&g_rt_frame_ns, period_ns, memory_order_relaxed);
    pthread_mutex_lock(&g_rt_mu);
    if (t && t->tid != tid) t = NULL;   // its slot went to another acquire thread after it stopped acquiring
    if (!t) {   // this thread's first acquire, or its first since its slot was reused: a retired slot, else a new one
        int nt = atomic_load(&g_rtt_n); if (nt > RT_THREADS) nt = RT_THREADS;
        for (int i = 0; i < nt && !t; i++) if (atomic_load(&g_rtt[i].ready) && g_rtt[i].acq && g_rtt[i].retired) { t = &g_rtt[i]; rt_init(t, "acquire thread", 1, tid); }
        if (!t && !(t = rt_register("acquire thread", 1)) && !full) { full = 1; LOG("[nvn] [RED] no time-constraint slot is left for another acquire thread (%d slots)", RT_THREADS); }
    } else if (t->retired) { t->r.frame = 0; t->retired = 0; }   // acquiring again: the computation it had, declared at once, and a new baseline, so the time away is no sample. The window stays: a thread away once in every 120 frames would never finish one
    if (t) { atomic_store(&t->seen_ns, now_ns()); rt_tick(t, period_ns); rt_retire(t); }
    pthread_mutex_unlock(&g_rt_mu);
#ifndef RT_STALL_NO_TIMER
    if (rt_on()) { static dispatch_once_t once; dispatch_once_f(&once, NULL, rt_stall_init); }
#endif
}
void *nvn_rt_join(const char *name) { return rt_register(name, 0); }
void nvn_rt_tick(void *h) { if (h) rt_tick(h, atomic_load_explicit(&g_rt_frame_ns, memory_order_relaxed)); }
// The thread policy line: each registered thread's declaration, priority and policy, the frames it was demoted in, and its CPU per frame with its mean clock (cycles per CPU
// second: an efficiency core runs below about 2.6 GHz on the A19, a performance core up to 4.3)
static void rt_line(char *b, size_t n) {
    size_t o = 0; int nt = atomic_load(&g_rtt_n); if (nt > RT_THREADS) nt = RT_THREADS; b[0] = 0;
    for (int i = 0; i < nt && o < n; i++) { rt_thr *t = &g_rtt[i]; if (!atomic_load(&t->ready)) continue;
        uint64_t fr = atomic_exchange(&t->frames, 0), de = atomic_exchange(&t->demoted, 0), cn = atomic_exchange(&t->cpu_ns, 0), cy = atomic_exchange(&t->cycles, 0);
        uint64_t pn = atomic_load(&t->period_ns), cu = atomic_load(&t->comp_us);
        int w = pn ? snprintf(b + o, n - o, "%s%s time-constraint computation %.2f ms / period %.2f ms", o ? "; " : "", t->name, cu / 1e3, pn / 1e6)
                             : snprintf(b + o, n - o, "%s%s no time-constraint policy", o ? "; " : "", t->name);
        if (w > 0) o += (size_t)w; if (o >= n) break;
        w = snprintf(b + o, n - o, ", priority %d (base %d, policy %d), demoted in %llu of %llu frames, CPU %.2f ms a frame at %.2f GHz", atomic_load(&t->pri), atomic_load(&t->base), atomic_load(&t->pol),
                     (unsigned long long)de, (unsigned long long)fr, fr ? cn / 1e6 / fr : 0, cn ? (double)cy / cn : 0);
        if (w > 0) o += (size_t)w;
    }
    if (!o) snprintf(b, n, "no thread registered");
}
static void sleep_until_ns(uint64_t dl) {   // absolute time on the monotonic clock
    static mach_timebase_info_data_t tb; if (!tb.denom) mach_timebase_info(&tb);
    uint64_t now = now_ns(); if (dl <= now) return;
    mach_wait_until(mach_absolute_time() + (dl - now) * tb.denom / tb.numer);
}
// Present is fixed at 60 Hz: the adaptive mechanism stepped down at frame 60 in 24/24 real-device logs and never came back up, so for this phase 60 fps is the hard floor.
// DM_PRESENT_HZ=0 (uncapped frame rate) serves only as an explicit performance profiling switch: some of the game's UI logic counts frames (with the same save, uncapped gives
// 4181 SaveIndicatorPanel entries and capped at 60 fps gives 0, which matches the ground truth), so uncapped is a semantically wrong way to run and must not be used as a criterion / cross-check / default. Unit tests set it directly with nvn_present_config
static int g_hz = -1, g_display_mode;
static _Atomic int g_game_itv = 1;   // when pacing by the game's interval, the interval the game currently sets (in game mode 2 = 30 fps; nvn_game_fps reports it to the graphics layer, which sets the display link from it)
void nvn_present_config(int hz, int display_mode) { g_hz = hz; g_display_mode = display_mode; }
static _Atomic uint64_t g_itv2_since;   // start of the game's current run of even intervals >= 2 (now_ns; 0 = it is 1 or odd now)
// The frame rate the game itself asks for: 30 in game mode when the present interval has been 2 (or another even interval) for a full second (the display link follows at 30 Hz, mtl_fps_target), otherwise 60; back to 60 at once when the interval returns to 1 or turns odd.
// An odd interval has no whole number of 30 Hz ticks: interval 3 took (3 + 1) / 2 = 2 ticks (mtl_link_wait_tick), 66.7 ms a frame where the game asked for 50 (Donkey Kong Bananza, which steps 2 → 3 when its GPU
// time passes 33 ms, ran at 15 fps for 20). On the 60 Hz link it takes its 3 ticks.
// The one-second hold: Mario 1.2.1 picks the interval from the previous frame's time (main+0xcfd24), setting 2 for the frame after a slow one and then 1 again (123 times in two minutes on an iPhone). Following that frame by frame would flap the display-link mode;
//   a single interval-2 frame is instead kept on screen for its own period by the display-link callback, and the next acquire waits as many ticks (mtl_link_wait_tick, nvn_mtl.m), without changing the mode
// Frame step (patch_nso.py FRAME_STEP: Tears of the Kingdom 1.4.3, Breath of the Wild 1.9.0): the game no longer picks an interval. The host hands it each frame's step in whole vsyncs
// (fstep_tick, nvn_fstep.h) and presents follow the hold k it decides with it
__attribute__((weak)) uint8_t *dm_fps_state;   // loader.c; graphics unit tests have no loader
__attribute__((weak)) int dm_fps_step_max;   // loader.c: the largest step the stubs give the game (0 = FSTEP_MAX)
__attribute__((weak)) void dm_fps_lock_tick(void) {}   // hle_fpslock.c: engine frame limits in game memory (Monster Hunter Rise); graphics unit tests have no host
static int g_engine_stub = 1;   // the weak dm_fps_lock_engine's answer, for graphics unit tests (t_nvn sets it)
__attribute__((weak)) int dm_fps_lock_engine(void) { return g_engine_stub; }   // hle_fpslock.c: the host writes fps_target into an engine limiter of this main
__attribute__((weak)) int dm_fps_cut_active(void) { return 0; }   // loader.c: runtime-switched 60 fps MATCH_CUTS on TIMING_PAGE (the game sets its own present interval)
__attribute__((weak)) void dm_ue_cvar_tick(void) {}   // hle_uecvar.c: Unreal's texture streaming pool (profile ue_texture_pool)
__attribute__((weak)) int dm_movie_hz(void) { return 0; }   // hle_movie.c: the picture rate of the movie playing, 0 when none; graphics unit tests have no movie decoder
__attribute__((weak)) void dm_movie_present(uint64_t presents, int target) { (void)presents; (void)target; }
// Thermal cap (iOS): while the device is thermally serious or worse (NSProcessInfo thermalState >= 2) the frame step holds 30 fps, and it goes back to the cap after the device
// has been fair or better for THERMAL_CALM_NS, so it does not flap. At "serious" iOS caps the GPU clock to about a third: Breath of the Wild's vistas (about 3,000 G-buffer draws)
// then took 17-26 ms a frame and dropped a frame in most windows; a steady 30 instead also lets the device cool. DM_THERMAL_CAP=0 turns it off; the Mac reports no thermal state
#define THERMAL_CALM_NS 30000000000ull
static int thermal_capped(void) {
    // Acquire, present and the display-link configuration can ask on different
    // threads. Serialize the sample and its recovery timer as one transition;
    // take the clock inside the lock so samples cannot arrive out of order.
    static pthread_mutex_t mu = PTHREAD_MUTEX_INITIALIZER;
    static int on = -1, capped; static uint64_t last, calm_since;
    pthread_mutex_lock(&mu);
    if (on < 0) { const char *e = getenv("DM_THERMAL_CAP"); on = !(e && !strcmp(e, "0")); }
    if (on) {
        uint64_t now = now_ns();
        if (now - last >= 1000000000ull) {   // the thermal state is read once a second
            last = now;
            int th = dm_thermal_now();
            if (th >= 2) { calm_since = 0; if (!capped) { capped = 1; LOG("[nvn] thermal state %d: the frame step holds 30 fps until the device is fair again for %llu s (DM_THERMAL_CAP=0 turns this off)", th, THERMAL_CALM_NS / 1000000000ull); } }
            else if (capped) { if (!calm_since) calm_since = now; else if (now - calm_since >= THERMAL_CALM_NS) { capped = 0; LOG("[nvn] thermal state %d for %llu s: back to the frame rate cap", th, THERMAL_CALM_NS / 1000000000ull); } }
        }
    }
    int result = capped;
    pthread_mutex_unlock(&mu);
    return result;
}
// 120 fps (profile fps_max 120, DM_FPS_TARGET=120): an engine limiter the host writes (hle_fpslock.c) follows the frame step, counted here in ticks of 1/120 s: hold 1 is 120 fps, hold 2 is 60.
// A game may step by its target whatever the frames really take (Fire Emblem Fortune's Weave: 60.0 / target a frame), so a target of 120 at 70 frames a second is a game at 58% speed, and
// on a 60 Hz screen at half speed: late frames step the hold up (nvn_fstep.h), the target follows the hold, and the game's step stays what the screen shows. The cap is 60 on a screen
// below 120 Hz, while a movie plays (its pictures are paced for the Switch's 30 and 60) and under the thermal cap. No window (headless): nothing limits the rate but the pacer's clock.
// A game with a frame step state page is out: its stubs hand the game whole vsyncs of 1/60 s
// A game whose present interval is its only limit needs no limiter: display mode (present_interval display) declares that it steps by the time that passed (fps_present_cap below), so
// there the holds pace the screen alone and there is no target to write (TowerFall: MonoGame with its fixed time step off, 120 and 60 at the same game time)
static int display_mode(void);
static int g_fps_high = -1;
static _Atomic int g_high_cap = 60;
static int fps_high(void) {
    int v = __atomic_load_n(&g_fps_high, __ATOMIC_RELAXED);
    if (v < 0) {
        const char *e = getenv("DM_FPS_TARGET"); int t = e ? atoi(e) : DM_GAME_FPS_TARGET;
        v = t == 120 && DM_GAME_FPS_MAX >= 120 && !dm_fps_state && (dm_fps_lock_engine() || display_mode());
        if (t == 120 && DM_GAME_FPS_MAX >= 120 && !v) LOG("[RED] [nvn] 120 fps: this main has %s, so it runs at 60", dm_fps_state ? "a frame step in whole vsyncs" : "no engine frame limit the host writes, and display mode is off");
        __atomic_store_n(&g_fps_high, v, __ATOMIC_RELAXED);
    }
    return v;
}
// Ticks of 1/120 s for a frame step state page in that unit (nvn_fstep.h FSTEP_UNIT_OFF: a FRAME_STEP_120 stub, written by the loader before the game runs, fixed
// for the run) while the host steps the game (target above 0): steps and holds are counted in them at every cap, 2 / 3 / 4 at 60 / 40 / 30 fps (nvn_fstep.t120),
// and presentation follows them. At a target of 0 the game's own interval logic runs, in vsyncs as before
static int fstep_t120(void) { return nvn_fstep_t120(dm_fps_state) && nvn_fstep_target(dm_fps_state) > 0; }
static int fstep_hz(void) { return fps_high() || fstep_t120() ? 120 : 60; }   // the ticks the frame step counts in
// Once per present: what the screen and the game's state allow now, and a display link at the rate the screen can show (DM_PRESENT_LINK keeps its own choice)
static void high_cap_tick(void) {
    static int win = -1, link_env = -1;
    if (win < 0) { win = mtl_display_hz() != 0; link_env = getenv("DM_PRESENT_LINK") != NULL; }
    int ok = !win || front_screen_max_fps() >= 120, movie = dm_movie_hz(), cap = ok && !movie && !thermal_capped() ? 120 : 60;
    static int was; if (cap != was) { LOG("[nvn] 120 fps: cap %d → %d fps (%s)", was, cap, cap == 120 ? "the screen shows it" : !ok ? "the screen is below 120 Hz" : movie ? "movie playing" : "thermal state serious"); was = cap; }
    atomic_store(&g_high_cap, cap);
    if (!link_env) mtl_link_mode_set(ok ? 2 : 1);
}
// 40 fps (a target of 40 in a page in ticks of 1/120 s): each frame 3 ticks of a 120 Hz link, 25 ms, which only a screen at a multiple of 120 Hz shows evenly (on a 60 Hz link it
// would be 1 or 2 refreshes, 16.7 or 33.3 ms). Elsewhere the cap is 30, with a line. No window (headless): the pacer's clock holds 25 ms. Uses front_screen_capable_fps() so a
// Mac ProMotion screen temporarily switched to fixed 60 Hz by front_screen_match during a movie still returns to 40 fps afterwards. Checks Low Power Mode first because iOS
// front_screen_max_fps() already clamps ProMotion to 60 Hz in Low Power Mode
static const char *fps40_refused(void) {
    if (!fstep_t120()) return "this build's frame step takes whole vsyncs of 1/60 s only";
    if (!mtl_has_window()) return NULL;
    const char *le = getenv("DM_PRESENT_LINK");
    if (le && atoi(le) != 0 && atoi(le) != 2) return "DM_PRESENT_LINK=1 pins the display link to 60 Hz";
    if (dm_low_power_now()) return "Low Power Mode limits the screen to 60 Hz";
    int hz = front_screen_capable_fps();
    if (hz <= 0) hz = mtl_display_hz();
    if (hz < 120 || hz % 120) return "the screen does not run at a multiple of 120 Hz";
    return NULL;
}
static int fps_step_cap(void) {
    if (!dm_fps_state) return fps_high() ? atomic_load(&g_high_cap) : 0;
    float t = nvn_fstep_target(dm_fps_state);
    if (t <= 0) return 0;
    // Movies and a 30 fps target still need thermal samples: heat must reset the
    // calm interval, and cooling during those caps counts towards recovery.
    int c = nvn_fstep_cap(t, dm_movie_hz(), thermal_capped());   // a movie: its player takes a picture per game frame, so the step follows its pictures whatever the target, the thermal cap aside (hle_movie.c dm_movie_hz)
    if (c == 40) {
        const char *why = fps40_refused(); static _Atomic(const char *) why_was;
        if (why != atomic_exchange(&why_was, why) && why) LOG("[nvn] 40 fps: %s, so the frame step holds 30", why);
        if (why) c = 30;
    }
    if (c > 30 && !dm_movie_hz() && mtl_has_window()) {
        int hz = front_screen_max_fps();
        static _Atomic int slow_was;
        if (hz > 0 && hz <= 30) {
            if (atomic_exchange(&slow_was, hz) != hz) LOG("[nvn] frame step: screen runs at %d Hz, holding 30 fps at real speed", hz);
            c = 30;
        } else if (hz > 30) {
            atomic_store(&slow_was, 0);
        }
    }
    return c;
}
static int fstep_on(void) { return fps_step_cap() != 0; }   // the host decides the steps in whole vsyncs
// Engine-native frame limiters have no frame-step state page. Their requested
// cap still governs presentation, even when the profile uses display pacing.
// Without a limiter the host writes (dm_fps_lock_engine) nothing makes the game
// follow the cap, so in game mode the game's own present interval stays: a fixed-step
// game presented at a cap it does not step by runs fast or slow. Display mode already
// declares that the game steps by the time that passed (its present interval is its
// only limit), so there the cap is applied as the present interval alone: Red Dead
// Redemption asks for interval 2 once and steps by time, and its 60 needs no limiter.
static int g_present_cap = -1;
static int display_mode(void) {   // present_cfg's choice, also before its first call (the cap can be asked for before the window's first interval)
    if (g_hz >= 0) return g_display_mode;
    const char *m = getenv("DM_PRESENT_INTERVAL"); return m ? !strcmp(m, "display") : DM_GAME_PRESENT_DISPLAY;
}
static int fps_present_cap(void) {
    if (dm_fps_state || fps_high()) return fps_step_cap();
    if (g_present_cap < 0) {
        const char *e=getenv("DM_FPS_TARGET");int t=e?atoi(e):DM_GAME_FPS_TARGET;
        g_present_cap=t==30||t==60?t:t==120?60:0;   // 120 here: not this game's (fps_high), so it runs at 60
        if (g_present_cap && dm_fps_cut_active()) {
            LOG("[nvn] present interval stays the game's own (runtime frame-rate patch target %d fps; %s)", g_present_cap, e ? "DM_FPS_TARGET" : "game profile fps_target");
            g_present_cap=0;
        } else if (g_present_cap && !dm_fps_lock_engine() && display_mode())
            LOG("[nvn] present cap %d fps (%s) applied by the present interval alone: display mode, and this main has no engine frame limit the host writes", g_present_cap, e ? "DM_FPS_TARGET" : "game profile fps_target");
        else if (g_present_cap && !dm_fps_lock_engine()) {
            LOG("[nvn] present cap %d fps (%s) not applied: this main has neither a frame step nor an engine frame limit the host writes, so the game's own present interval stays", g_present_cap, e ? "DM_FPS_TARGET" : "game profile fps_target");
            g_present_cap=0;
        }
    }
    return g_present_cap;
}
static nvn_fstep g_fs;   // present thread only
static nvn_fgpu g_fg;   // the GPU time at kmin and at the current hold (nvn_fstep_gpu_slowed)
static nvn_fstep_screen g_fscr;   // present snapshots' on-screen lateness judge and hold-change epoch (nvn_fstep_screen_verdict)
static _Atomic int g_fs_k;   // the hold presentation follows (0 = not decided yet)
// The display link runs at 30 Hz at a 30 cap, except while the game fixes its own step at 1 (BotW's VFR override) and while frames are late at hold 2 (nvn_fstep.h fine): the 30 Hz link
// shows a late frame only on its next tick, 66.7 ms after the one before, where the 60 Hz link, which holds each frame its two vsyncs (g_link_hold_until, nvn_mtl.m), shows it at the next
// vsync, 50 ms. Ocarina of Time on an iPhone at the launcher's 30 fps cap (frames 36.5 ms) got 33 intervals of 66.7 ms in each 300 on the 30 Hz link
int nvn_fps_high_now(void) { return atomic_load(&g_fs_k) == 1 ? 120 : 60; }   // hle_fpslock.c: the target of the next game frame, from the hold in force (120 fps games only: no state page)
// The rate of vi::GetDisplayVsyncEvent (hle_sdk16.c, nvn_mtl.m mtl_link_wait_vsync): the Switch's 60 Hz, or 120 while 120 fps is on and its hold is one tick of 1/120 s. A game that
// waits for the next vblank each frame is held to the event's rate whatever the present cap: Unity's NVN device waits until its vblank time (set from the event) passes
// (The Rogue Prince of Persia: main+0x14f65f0), so at 120 every frame came two ticks late and the hold fell back to 60. The hold's trial at 120 must already have the event at 120
static int native_120(void);
int nvn_vsync_hz(void) { return (fps_high() && atomic_load(&g_fs_k) == 1 && atomic_load(&g_high_cap) == 120) || native_120() ? 120 : 60; }
// Host VRR (DM_VRR=0/off, 1/auto, force; off by default): a Switch 2 game told that the display supports variable refresh (vi::QueryDisplayVrrSupported, hle_vi.c) asks for a
// presentation rate between whole vsyncs with vi::SetLayerExtendedSwapInterval(layer, 1, fps) and may leave NVN's present interval at 2 when stepping up out of 30 fps.
// While a rate is set it replaces the present interval: present_period is 1 / fps, nvn_game_fps stays 60 (no 30 Hz link), and link_ready / link_wait pace acquires in fractional ticks
// of the 120 Hz display link (40 and 60 fps are exact at 3 and 2 ticks of 8.33 ms; 42-58 fps, including 48, alternate 2 and 3 ticks). Link selection lives in nvn_mtl.m link_sync()
// so g_dm_present_link and fullscreen front_screen_match are undisturbed. Answered on the Mac only when the current screen mode is variable-refresh and >= 120 Hz (unless DM_VRR=force),
// docked too (Switch 2 VRR is handheld only); never on iOS (untested); suppressed whenever a frame step, 120 fps mode, present cap or elapsed-time pacer owns the frame rate.
static _Atomic int g_vrr_fps;   // rate set by vi::SetLayerExtendedSwapInterval (1..120), 0 = none (cleared or VRR capability off)
static _Atomic unsigned g_ext_ticks;   // fixed extended interval in 120 Hz ticks, 0 = use NVN
#if TARGET_OS_OSX
static int vrr_env(void) {   // 0 = off (default), 1 = auto (true >= 120 Hz VRR display), 2 = force (any display / headless)
    const char *e = getenv("DM_VRR");
    if (!e || !*e || !strcmp(e, "0") || !strcmp(e, "off")) return 0;
    if (!strcmp(e, "1") || !strcmp(e, "auto")) return 1;
    if (!strcmp(e, "force")) return 2;
    static atomic_int bad;
    if (!atomic_exchange(&bad, 1)) LOG("[RED] DM_VRR=%s: 0, 1, auto, off or force; using off", e);
    return 0;
}
#endif
static int link_pinned_below_120(void) {
    const char *e = getenv("DM_PRESENT_LINK");
    if (!e || !*e) return 0;
    int m = atoi(e);
    return m != 0 && m != 2;
}
// A fixed (1, 120) request is independent of VRR. Mina recreates its window when the player changes rates.
// Keep the request across screen moves, and let a host frame cap or frame step retain control.
static int native_120(void) {
    return atomic_load_explicit(&g_ext_ticks, memory_order_relaxed) == 1 && !dm_fps_state && !fps_present_cap()
        && !display_mode() && front_screen_max_fps() >= 120 && !link_pinned_below_120();
}
int nvn_vrr_available(void) {   // hle_vi.c: what vi::QueryDisplayVrrSupported answers
#if TARGET_OS_OSX
    int m = vrr_env();
    if (!m || dm_fps_state || fps_high() || fps_present_cap()) return 0;
    if (m == 2) return 1;
    if (link_pinned_below_120()) return 0;
    return front_screen_variable_refresh() && front_screen_max_fps() >= 120;
#else
    return 0;   // iOS: VRR untested there, so the game keeps its whole present intervals
#endif
}
int nvn_vrr_fps(void) {   // active VRR rate (also synced to nvn_mtl.m link_sync / gpu_keep); off path is relaxed loads only
    int v = atomic_load_explicit(&g_vrr_fps, memory_order_relaxed);
    int active = v > 0 && nvn_vrr_available() ? v : 0;
    mtl_set_vrr_fps(active);
    return active;
}
void nvn_vrr_set(int fps) {   // hle_vi.c: the extended swap interval's rate, 0 to clear it
    if (fps < 0) fps = 0;
    if (fps > 120) fps = 120;
    int was = atomic_exchange(&g_vrr_fps, fps);
    if (was != fps) {
        static _Atomic unsigned changes;
        unsigned n = atomic_fetch_add(&changes, 1) + 1;
        if (n <= 40 || n % 200 == 0) LOG("[nvn] VRR: %d → %d fps (change %u)%s", was, fps, n, fps ? "" : ": the present interval paces again");
    }
    (void)nvn_vrr_fps();   // push state change to nvn_mtl.m immediately
}
void nvn_ext_swap_ticks_set(unsigned ticks) {
    unsigned was = atomic_exchange(&g_ext_ticks, ticks);
    if (was != ticks) {
        static _Atomic unsigned changes;
        unsigned n = atomic_fetch_add(&changes, 1) + 1;
        if (n <= 40 || n % 200 == 0) LOG("[nvn] extended swap interval (120 Hz ticks): %u → %u (change %u)%s", was, ticks, n, ticks ? "" : ": the NVN present interval paces again");
    }
}
static int game_itv(const win_t *o) {
    unsigned ticks = atomic_load_explicit(&g_ext_ticks, memory_order_relaxed);
    return ticks ? (int)((ticks + 1) / 2) : (o->interval > 0 ? o->interval : 1);   // whole 60 Hz vsyncs, rounding up
}
int nvn_game_fps(void) {
    int c = fps_present_cap();
    if (c) return c == 30 && (atomic_load(&g_fs_k) == fstep_hz() / 60 || atomic_load(&g_fs_fine)) && fstep_on() ? 60 : c;
    if (native_120()) return 120;
    if (nvn_vrr_fps()) return 60;
    uint64_t s = atomic_load(&g_itv2_since);
    return g_hz > 0 && !g_display_mode && s && now_ns() >= s + 1000000000ull ? 30 : 60;
}
static void present_cfg(const win_t *o) {
    if (g_hz >= 0) return;
    // The interval mode comes from the game profile (present_interval, default game): whether frames follow the present interval the game sets depends on whether the game's logic counts frames, which differs per game. Environment variables override it, and can override the fixed 60 Hz.
    int scr = mtl_display_hz();
    const char *e = getenv("DM_PRESENT_HZ"); g_hz = e ? atoi(e) : fstep_hz();
    if (!g_hz) LOG("[nvn] [WARNING] DM_PRESENT_HZ=0: frame rate uncapped, frame pacing unlike the device, UI logic may drift (for profiling only, not for verdicts / cross-checks)");
    // Cut (intentional deviation from the original game's behavior): with DM_PRESENT_INTERVAL=display the present interval set by the game is not followed and one frame is presented per display-link tick,
    // with a fixed hard floor of 60 fps; the logic stays at 25 ticks, and the client's frame-counted UI logic is unaffected -
    // with the same save and the same input, the UI message streams of the two modes match message by message. Proof (before character select): r9 game / display 60 ×3 / display 120 ×2, 6 groups in total, uicmp consistent
    // (the save indicator is exempted as a timing race), and the timing differences of key messages are within game mode's own noise band; proof after entering a run is still missing, pending action script coverage
    const char *m = getenv("DM_PRESENT_INTERVAL"); g_display_mode = m ? !strcmp(m, "display") : DM_GAME_PRESENT_DISPLAY;
    LOG("[nvn] present tick %d Hz, interval mode %s (%s; present interval set by the game %d; %s)", g_hz, g_display_mode ? "display (one frame per tick, a cut)" : "game (original semantics)",
        m ? "DM_PRESENT_INTERVAL" : "game profile present_interval", o->interval, scr > 0 ? "window" : "no window");
}
static int present_itv(const win_t *o) { if (nvn_vrr_fps()) return 1; int c = fps_present_cap(), k = atomic_load(&g_fs_k); return c ? (k && fstep_on() ? k : fstep_hz() / c) : g_display_mode ? 1 : game_itv(o); }   // vsyncs per frame that presentation follows
// Present interval 0 swaps without waiting for a vsync on Horizon: the window's acquire waits only for a texture the display has let go of, the display shows the newest frame at each
// vsync, and the game paces itself (or runs as fast as it can; the Switch's unlocked-frame-rate mods set interval 0 to go past 60). The acquire took it as 1 and waited a display
// tick each frame. Ori and the Blind Forest: Definitive Edition sets Unity's vSyncCount to 0 only for its shader prewarm behind the first loading screen and back to 1 after it: the
// prewarm draws shaders until a per-frame time budget runs out and waits 15 frames whenever it drew 2 or fewer, and each draw waits for the graphics worker, which sat in that tick
// wait, so the loading screen took about 5 minutes. Presentation keeps one frame per display tick (the display link drops the older frames waiting, nvn_mtl.m: there Ori made
// 446 frames in 315 ticks, 146 dropped), and the acquire's ticket wait still holds a texture until the frame it showed is taken or dropped. A host frame cap (fps_target, the
// frame step), display mode or an active VRR rate decides the pacing itself and keeps it
static int present_unpaced(const win_t *o) { present_cfg(o); return o->interval == 0 && !atomic_load_explicit(&g_ext_ticks, memory_order_relaxed) && !g_display_mode && !fps_present_cap() && !nvn_vrr_fps(); }
// The present interval the game reads back (nvnWindowGetPresentInterval): the one it set, except in display mode, where the window presents at the interval above (1, or the cap's)
// whatever the game set, and answering the game's own let it pace for that interval itself. Luigi's Mansion 3 (30 fps on the Switch, interval 2) reads the newest frame-history entry
// and the interval before each present (main+0xb7a4b8): while that frame is not shown it sleeps 16.67 ms per vsync of the interval, and once shown it waits until (interval - 1)
// vsyncs after its present time. At 60 fps (fps_target 60, present_interval display) that held it at about 25 fps once vi::ListFrameHistory listed the presents (issue #1705)
// Convert ticks of 1/fstep_hz() back to NVN's 60 Hz vsync units (at 120 fps mode, hold 1 and hold 2 both read back 1 so a 60 fps cap or step-down is not reported as 30 fps)
static int window_interval(const win_t *o) { present_cfg(o); if (!g_display_mode) return o->interval; int itv = present_itv(o), pv = fstep_hz() / 60; return (itv + pv - 1) / pv; }
// The acquire's wait for the display link: the present interval's vsyncs (60 Hz units), or with VRR / present_interval display above 60 Hz (DM_PRESENT_HZ=120 on a 120 Hz link,
// DM_PRESENT_LINK=2) one tick of the present rate, as many link ticks as that takes. Before, a 120 Hz link waited two ticks per frame there, and display mode never went past 60 fps
static int g_link_hz_was, g_link_rate_was, g_link_rem;   // protected by acq_mu
static int link_target_hz(void) { if (native_120()) return 120; int v = nvn_vrr_fps(); return v ? v : g_display_mode && !fps_present_cap() && g_hz > 60 ? g_hz : 0; }
static int link_ready(const win_t *o) {
    if (fps_high() || fstep_t120()) { int t = (present_itv(o) * mtl_link_rate() + 119) / 120; return mtl_link_ready_ticks(t < 1 ? 1 : t); }
    int hz = link_target_hz(), rate = mtl_link_rate();
    if (hz) {
        pthread_mutex_lock(&acq_mu);
        int rem = hz == g_link_hz_was && rate == g_link_rate_was ? g_link_rem : 0;
        pthread_mutex_unlock(&acq_mu);
        int ticks = rate > hz ? (rem + rate) / hz : 1;
        return mtl_link_ready_ticks(ticks);
    }
    return mtl_link_ready_tick(present_itv(o));
}
static int link_wait(const win_t *o, uint64_t timeout_ns) {
    // the hold, in ticks of 1/120 s, on a link at 120 or 60 Hz (or 30 at a 30 fps cap): rounded up, so a hold the link cannot show (3 ticks on a 60 Hz link while it changes to 120) stays longer, not shorter
    if (fps_high() || fstep_t120()) { int t = (present_itv(o) * mtl_link_rate() + 119) / 120; return mtl_link_wait_ticks(t < 1 ? 1 : t, timeout_ns); }
    int hz = link_target_hz(), rate = mtl_link_rate();
    if (hz) {
        pthread_mutex_lock(&acq_mu);
        int rem = hz == g_link_hz_was && rate == g_link_rate_was ? g_link_rem : 0;
        pthread_mutex_unlock(&acq_mu);
        int ticks = 1, nrem = rem;
        // Keep the fractional link tick: 90 fps on a 120 Hz link takes 1, 1, 2 ticks, rather than truncating every wait to 1 (120 fps).
        // A requested rate at or above the link's rate takes one tick; changing the rate or returning from game/step pacing starts a new phase.
        if (rate > hz) { nrem += rate; ticks = nrem / hz; nrem %= hz; }
        int ok = mtl_link_wait_ticks(ticks, timeout_ns);
        if (ok) { pthread_mutex_lock(&acq_mu); g_link_hz_was = hz; g_link_rate_was = rate; g_link_rem = nrem; pthread_mutex_unlock(&acq_mu); }
        return ok;
    }
    pthread_mutex_lock(&acq_mu);
    if (g_link_hz_was || g_link_rate_was != rate) { g_link_rem = 0; g_link_hz_was = 0; g_link_rate_was = rate; }
    pthread_mutex_unlock(&acq_mu);
    return mtl_link_wait_tick(present_itv(o), timeout_ns);
}
static uint64_t present_period(const win_t *o) {
    present_cfg(o);
    mtl_set_present_cap_fps(fps_present_cap());
    int v = nvn_vrr_fps(), was = atomic_load(&g_game_itv);
    if (v && g_hz > 0) {
        if (was != 1) { atomic_store(&g_game_itv, 1); atomic_store(&g_itv2_since, 0); }   // VRR: the interval the game left set does not count (no 30 Hz link)
        return 1000000000ull / (uint64_t)v;
    }
    int want = game_itv(o);
    if (want != was) {
        atomic_store(&g_game_itv, want);
        if (want < 2 || want % 2) atomic_store(&g_itv2_since, 0);   // an odd interval needs the 60 Hz link: 3 vsyncs on a 30 Hz link were 2 ticks, 15 fps for 20
        else if (was < 2 || was % 2) atomic_store(&g_itv2_since, now_ns() | 1);   // | 1: the start is never 0
    }
    int itv = present_itv(o), hz = g_hz > 0 && native_120() ? 120 : g_hz;
    return hz > 0 ? (uint64_t)itv * 1000000000ull / (uint64_t)hz : 0;
}
// The period the acquire thread declares to the scheduler (rt_declare), which the frame threads follow: the present period, except that a hold the frame step raised for late frames keeps the cap's deadline.
// Declaring the longer hold let the performance controller move the game to the efficiency cores at half the clock (TOTK on an iPhone: 3.4 → 1.5 GHz and 65% → 5% on performance
// cores within 10 frames of a step to 30), where 60 fps no longer fits and every trial back to it fails. A step the game fixes itself (BotW's VFR override) is declared as it is
static uint64_t rt_period_ns(const win_t *o, uint64_t period) {
    int c = fps_step_cap();
    if (!period || !c || !fstep_on() || (dm_fps_state && __atomic_load_n((uint32_t *)(dm_fps_state + 0x24), __ATOMIC_RELAXED))) return period;
    int kmin = fstep_hz() / c;
    return present_itv(o) > kmin ? (uint64_t)kmin * 1000000000ull / (uint64_t)g_hz : period;
}
// Whether the CPU runs below its speed for reasons other than heat (nvn_fstep_next's slow, which allows probes): under 30% of the process's CPU time on performance cores in
// each of the last two windows of 30 presents, on a system with two core types, at thermal state nominal or fair, Low Power Mode off. A game that waits out a long hold is parked
// on the efficiency cores (TOTK on an iPhone: 6% on performance cores at 1.6 GHz, thermal 0), where the cost the frame step measures never fits k − 1 again; one window alone
// dips that low on a Mac at 30 fps now and then (26% once in 70 s, 97% around it)
static int g_fs_pshare = -1;   // the last window's share in percent (−1 = not measured yet)
static int fstep_cpu_slowed(uint64_t presents) {
    static int levels = -1, slowed, low_was; static uint64_t pc, pp;
    if (levels < 0) { size_t n = sizeof levels; if (sysctlbyname("hw.nperflevels", &levels, &n, 0, 0)) levels = 1; }
    if (levels < 2 || presents % 30) return levels >= 2 && slowed;
    task_power_info_v2_data_t pw; mach_msg_type_number_t n = TASK_POWER_INFO_V2_COUNT;
    if (task_info(mach_task_self(), TASK_POWER_INFO_V2, (task_info_t)&pw, &n) != KERN_SUCCESS) return slowed;
    uint64_t c = pw.cpu_energy.total_user + pw.cpu_energy.total_system, p = pw.task_ptime;   // both in mach time units, as in power_line
    if (pc && c > pc) g_fs_pshare = (int)(100 * (p - pp) / (c - pc));
    pc = c; pp = p;
    int low = g_fs_pshare >= 0 && g_fs_pshare < 30;
    slowed = low && low_was && dm_thermal_now() <= 1 && !dm_low_power_now(); low_was = low;
    return slowed;
}
// Whether late frames may raise the hold above the cap's vsyncs (profile fps_hold, DM_FPS_HOLD=on / off). Off for a game whose updates do not wait for the presents and step
// by the cap whatever the hold (Age of Calamity): holding frames there only paces the screen, and an iPhone lowers the GPU clock to the longer hold, so frames got slower and
// the hold never came back (battle GPU 10 → 41 ms at the same draws, 20 fps at thermal state 0); off, each frame is shown as soon as it is ready. The setting applies at 120 too:
// off keeps the hold at the cap's ticks (1 at 120, still 2 when capped to 60), avoiding 120 → 60 drops on delta-time games at the cost of slow motion on games that step by their target
static int fstep_hold(void) {
    static int h = -1;
    if (h < 0) {
        const char *e = getenv("DM_FPS_HOLD"); h = e ? strcmp(e, "off") != 0 : DM_GAME_FPS_HOLD;
        if (!h) LOG("[nvn] frame step: frames are not held longer than the cap's vsyncs (%s)", e ? "DM_FPS_HOLD" : "game profile fps_hold");
    }
    return h;
}
// The longest hold the frame step may give at cap c (nvn_fstep_next's kmax), and why it may go no higher, for the log: a 30 fps cap's display link runs at 30 Hz, where a hold of 3
// would take two ticks (66.7 ms), so it holds 2 and late frames are shown at the next vsync instead (nvn_fstep.h fine). fps_hold decides first at every target: off keeps kmax at
// the cap's vsyncs (1 tick at 120, 2 when capped to 60); on keeps the 120 rule, where three late frames step down to 60 so games that step by their target keep real speed
static int fstep_kmax(int c, const char **why) {
    int t120 = fstep_t120(), kv = t120 ? 2 : 1, kmin = fstep_hz() / c;
    if (!fstep_hold()) { *why = "fps_hold off: frames are not held longer than the cap's vsyncs"; return kmin; }
    if (fps_high()) { *why = "120 fps: the game steps by its target, so a late frame steps down to 60 and no further"; return 2; }
    if (c == 40 && t120) { *why = "at 40 fps the hold falls back one tick to 30 fps (4 ticks of 1/120 s) and no further"; return 4; }
    if (kmin >= 2 * kv) { *why = "the 30 fps cap's display link runs at 30 Hz, where a hold of 3 would take 66.7 ms; late frames are shown at the next vsync of a 60 Hz link instead"; return 2 * kv; }
    *why = "the games' own interval logic uses 1-3"; return FSTEP_MAX * kv;
}
// Once per present, before this frame's period is taken. Uses max(CPU work, GPU work) to decide the hold.
static void fstep_tick(const win_t *o, int c) {
    static uint64_t prev, t0, v0, fixed_sum, held[FSTEP_HOLD_TOP + 1], seen_focus, seen_settle; static int nlog;
    const double v = 1e9 / fstep_hz();
    const int t120 = fstep_t120(), kv = t120 ? 2 : 1;   // ticks per 1/60 s vsync
    pthread_mutex_lock(&acq_mu);
    uint64_t st = g_fs_start ? g_fs_start : now_ns(), pw = g_fs_wait;
    uint64_t f_at = g_fs_start ? g_fs_focus_at : dm_focus_in_since();
    uint64_t s_at = g_fs_start ? g_fs_settle_at : atomic_load(&g_fs_settle_seq);
    uint64_t fs_drain = g_fs_drain, fs_drain_late = g_fs_drain_late;
    g_fs_start = g_fs_wait = g_fs_drain = g_fs_drain_late = 0;
    pthread_mutex_unlock(&acq_mu);
    // A drain of standing frames (g_fs_drain) comes out of the frame's time as far as it made the frame longer than its hold (nvn_fstep_drain_cut)
    static uint64_t drain_before;   // a drain in a later acquire of the previous frame: in this frame's time since that start, not in its pacing wait
    static uint64_t drain_n, drain_cut;   // frames a drain shortened and the time cut (ns), for the 1800-present line
    uint64_t span = prev && st > prev ? st - prev : 0, raw = span;
    int settled = prev && (f_at != seen_focus || s_at != seen_settle);
    seen_focus = f_at; seen_settle = s_at;
    // This present as Metal and g_hold_ring number it: the screen state kept from frame to frame outlives the window, whose own count (o->presents) starts over when the game makes it again
    const uint64_t pres = g_frame + 1;
    static uint64_t screen_since = 1;
    if (settled) screen_since = pres;
    uint8_t *state = dm_fps_state;
    int fixed = state ? (int)__atomic_load_n((uint32_t *)(state + 0x24), __ATOMIC_RELAXED) : 0;
    span = nvn_fstep_drain_cut(span, (uint64_t)((g_fs.k ? g_fs.k : fstep_hz() / c) * v), fs_drain, drain_before, &pw);
    if (span < raw) { drain_n++; drain_cut += raw - span; }
    drain_before = fs_drain_late;
    double shown = prev ? span / v : 0, gpu = 0; prev = st; int gpu_on = 0;
    for (uint64_t f = g_frame; f-- > 0 && g_frame - f <= 8;) { double g = mtl_gpu_ms(f); if (g >= 0) { gpu = g * 1e6 / v; gpu_on = 1; break; } }
    double cpu = shown - pw / v, cost = cpu > gpu ? cpu : gpu;
    const char *kwhy; int kmin = fstep_hz() / c, kmax = fstep_kmax(c, &kwhy), k0 = g_fs.k;   // at 120 fps a late frame steps down to 60 while fps_hold allows it, and no further (fstep_kmax)
    int kmin0 = g_fs.kmin, probe0 = g_fs.probe;
    uint64_t probes0 = g_fs.probes, failed0 = g_fs.failed;
    // A screen whose rate is not a multiple of 60 (144, 165 Hz) shows the link's 1/60 s ticks on their nearest refreshes (nvn_mtl.m link_range), so a frame on time can show for one
    // refresh more than its hold: a cheap 50 ms frame shows 54.5 ms at 165 Hz, which counted as late kept the hold at 20 fps for good
    int hz = front_screen_max_fps(), lr = mtl_link_rate(); g_fs.shown_slack = hz > lr && hz % lr && mtl_link_active() ? (double)fstep_hz() / hz : 0;
    int gok = dm_thermal_now() <= 1 && !dm_low_power_now();   // same gates as the CPU's
    int cslow = fstep_cpu_slowed(o->presents), graw = nvn_fstep_gpu_slowed(&g_fg, gpu, &g_fs, kmin), gslow = gok ? graw : FSTEP_SLOW_NONE;
    // A scene that the failed probes' ratio says does not fit kmin may fit a hold between: a probe goes there when nothing calls for kmin (nvn_fgpu_between), under the same gates
    int gto = gok ? nvn_fgpu_between(&g_fg, &g_fs) : 0;
    // Present snapshots (nvn_mtl.m snap_take): the game runs up to a frame ahead of the screen, so a frame whose work runs long is absorbed instead of shown late, and its cost is
    // no evidence against the hold (Breath of the Wild in Zora's Domain stepped to 30 at a GPU time of 0.75 vsyncs: the frame's CPU time held its waits on its own GPU work).
    // Lateness is then what the screen shows: the on-screen interval of the frame 8 presents back against its hold (pres_expect_ms), late by a quarter or dropped.
    // A game that is slower than its hold frame after frame (not a few long frames: 12 of the last 16 started late) is late too, though the screen misses only every few frames:
    // 18.9 ms frames at hold 1 missed one refresh in 7, never three in a row, and ran at a jittering 53 fps with a payback every few frames instead of a steady 30.
    // Intervals at or before the hold-change present (pn <= g_fscr.k_at, including the straddling P − 1 → P interval) belong to the previous hold and count as on time until
    // P → P + 1 reaches the screen (nvn_fstep_screen_verdict), preventing immediate 2 → 3 / 4 → 6 cascades from pre-step late frames.
    if (mtl_snap_on() && mtl_link_active() && !mtl_link_stalled() && !mtl_link_screen_slow(c) && pres > 9) {   // (frames the stall fallback or a slower screen drops say nothing about the game: judged by cost then)
        uint64_t pn = pres - 8; int k = g_fs.k ? g_fs.k : kmin;
        double current, previous;
        mtl_frame_pacing_times(pn, screen_since, &current, &previous);
        g_fs.screen = nvn_fstep_screen_verdict(&g_fscr, pn, current, previous, pres_expect_ms(pn), shown > k + FSTEP_LATE * kv);
    }
    // A probe's grace lasts while its frames keep getting cheaper (nvn_fstep.h FSTEP_RAMP): macOS raises the GPU clock for the shorter deadline over seconds, not the iPhone's 30 frames
    // (Breath of the Wild on an M5 Pro: the probe's 33 frames took the clock 338 → 432 MHz and its GPU time 24.8 → 18.5 ms, then it failed at 22 ms frames; hold 1 needed about 560 MHz)
    g_fs.ramp = 1;
    g_fs.settle = settled;   // a pause ended, graphics resumed, or the window changed: this frame and the grace after it are not what the scene costs
    g_fs.per_vsync = fstep_hz() / 60; g_fs.t120 = t120;
    g_fs.smax = dm_fps_step_max;   // the stub's largest step (Mario Kart World: 2): frames held longer than the game steps would play in slow motion
    g_fs.no_payback = fps_high();   // at 120 fps a game may step by its target, not by the step: a late frame is slow motion there, so three raise the hold whatever the average (while fps_hold allows it, fstep_kmax)
    g_fs.gpu_on = gpu_on; g_fs.gpu = gpu;   // an idle GPU's late frames do not step up; a hold the GPU does not explain is probed (nvn_fstep.h)
    g_fs.gpu_to = gto;
    int n = nvn_fstep_next(&g_fs, shown, cost, kmin, kmax, fixed, cslow ? FSTEP_SLOW_FAST : gslow);
    nvn_fstep_screen_note_hold(&g_fscr, g_fs.k, pres);
    if (state) __atomic_store_n((uint32_t *)(state + 0x20), (uint32_t)n, __ATOMIC_RELAXED);
    atomic_store(&g_fs_k, g_fs.k);
    int fine = g_fs.fine && c == 30 && !fps_high(), fine0 = atomic_exchange(&g_fs_fine, fine);   // only a 30 fps cap's link runs slower than the vsyncs
    if (fine != fine0) mtl_set_fstep_fine(fine);
    static int nfine;
    if (fine != fine0 && nfine < 40) {
        if (fine) LOG("[nvn] frame step: frames late at hold %d, the longest the 30 fps cap allows (cost %.2f, GPU %.2f %s): each is shown at the next vsync (a 60 Hz display link: 50 ms) instead of a 30 Hz link's next tick (66.7 ms), at present %llu%s", g_fs.k, cost, gpu, t120 ? "ticks of 1/120 s" : "vsyncs", (unsigned long long)o->presents, ++nfine == 40 ? "; further changes only counted below" : "");
        else LOG("[nvn] frame step: %s: the 30 fps cap's own 30 Hz display link again at present %llu%s", c != 30 ? "the cap is no longer 30 fps" : fixed ? "the game fixes its own step" : g_fs.k < kmax ? "the hold may rise again" : "no late frame for 8 s", (unsigned long long)o->presents, ++nfine == 40 ? "; further changes only counted below" : "");
    }
    held[g_fs.k]++; if (fixed) fixed_sum += (uint64_t)n;   // the stubs count only the host's steps
    static int fixed_was, nfix;
    if (fixed != fixed_was && nfix < 40) { nfix++; if (fixed) LOG("[nvn] frame step: the game fixes its own step at %d vsyncs at present %llu", fixed, (unsigned long long)o->presents); else LOG("[nvn] frame step: the game hands the step back to the host at present %llu", (unsigned long long)o->presents); }
    fixed_was = fixed;
    if (k0 && g_fs.k != k0 && nlog < 40) {
        char why[256], held[48] = ""; int w = snprintf(why, sizeof why, "probe");
        if (cslow) w += snprintf(why + w, sizeof why - w, ", CPU %d%% on performance cores", g_fs_pshare);
        double gr = nvn_fgpu_ratio(&g_fg);   // the failed probes' ratio: the scene's time at kmin is cur over it
        const char *gcpu = gslow == FSTEP_SLOW_BACKOFF ? " (after CPU-failed probe)" : "";
        if ((gslow == FSTEP_SLOW_FAST || gslow == FSTEP_SLOW_BACKOFF) && gr > 0) w += snprintf(why + w, sizeof why - w, ", GPU %.2f at hold %d, %.2f at hold %d by the failed probes%s", g_fg.cur, g_fg.k, g_fg.cur / gr, kmin, gcpu);
        else if (gslow == FSTEP_SLOW_FAST || gslow == FSTEP_SLOW_BACKOFF) w += snprintf(why + w, sizeof why - w, ", GPU %.2f× its time at hold %d%s", g_fg.cur / g_fg.ref, kmin, gcpu);
        if (w >= (int)sizeof why) w = sizeof why - 1;
        if (nvn_fstep_same(&g_fs)) w += snprintf(why + w, sizeof why - w, ", cost %.2f× the cost that held hold %d", g_fs.ccur / g_fs.cref, kmin);
        if (w >= (int)sizeof why) w = sizeof why - 1;   // snprintf returns the length it would have written
        if (g_fs.uprobe == 1 && nvn_fstep_unpaced(&g_fs)) snprintf(why + w, sizeof why - w, ", GPU fits a shorter hold, frames not waiting in the pacing");
        else if (g_fs.uprobe == 2 && gr > 0) snprintf(why + w, sizeof why - w, ", GPU %.2f at hold %d, %.2f at hold %d by the failed probes, which fits hold %d", g_fg.cur, g_fg.k, g_fg.cur / gr, kmin, g_fs.k);
        else if (g_fs.uprobe == 3 && gr > 0) snprintf(why + w, sizeof why - w, ", GPU %.2f at hold %d, %.2f at hold %d by the failed probes (re-check)", g_fg.cur, g_fg.k, g_fg.cur / gr, kmin);
        if (g_fs.k > k0 && g_fs.cref > 0) snprintf(held, sizeof held, "; hold %d held at %.2f", kmin, g_fs.cref);   // what a probe compares the longer hold's cost with
        LOG("[nvn] frame step: hold %d → %d %s at present %llu (%s; cost %.2f, GPU %.2f%s)%s", k0, g_fs.k, fps_high() || t120 ? "ticks of 1/120 s" : "vsyncs", (unsigned long long)o->presents,
            fixed ? "the game's own step" : kmin0 == FSTEP_OWN ? "the game's own step ended" : kmin != kmin0 ? "the cap changed" : g_fs.k > k0 ? (g_fs.up_idle ? "30 late frames, some with the GPU idle" : "3 late frames") : g_fs.probes != probes0 ? why : "trial", cost, gpu, held, ++nlog == 40 ? "; further changes only counted below" : "");
    }
    if (probe0 == 1 && g_fs.probe != 1 && !fixed && nlog < 40) {   // whether the controller raised the clock for the shorter deadline, and the GPU time it measured there
        char gm[128] = "";
        if (g_fg.pn >= FSTEP_GPU_PN) snprintf(gm, sizeof gm, "; GPU %.2f at hold %d after its grace%s", g_fg.post, kmin, !g_fs.probe && g_fg.post <= kmin ? " (fits hold, ratio not updated)" : "");   // set against the longer hold before and after it (nvn_fgpu.ratio_at)
        LOG("[nvn] frame step: the probe %s at present %llu (CPU %d%% on performance cores%s)%s", g_fs.probe == 2 ? "held" : "failed", (unsigned long long)o->presents, g_fs_pshare, gm, ++nlog == 40 ? "; further changes only counted below" : "");
    }
    else if (probe0 == 2 && !g_fs.probe && g_fs.failed != failed0 && nlog < 40)
        LOG("[nvn] frame step: the run at hold %d after the probe lasted under %.0f s, counted as a failed probe (CPU %d%% on performance cores)%s", k0, FSTEP_HOLD_MAX / 60, g_fs_pshare, ++nlog == 40 ? "; further changes only counted below" : "");
    if (!state) {   // 120 fps: no game clock to read; the frames at each hold say how much of the time it held 120
        if (o->presents % 1800 == 0) { LOG("[nvn] 120 fps: held 1 / 2 ticks %llu / %llu frames, %llu late, %llu up / %llu down (%llu probes, %llu failed trials), %llu stalls; standing-frame drains taken out of %llu frames (%.1f ticks)", (unsigned long long)held[1], (unsigned long long)held[2], (unsigned long long)g_fs.late, (unsigned long long)g_fs.ups, (unsigned long long)g_fs.downs, (unsigned long long)g_fs.probes, (unsigned long long)g_fs.failed, (unsigned long long)g_fs.stalls, (unsigned long long)drain_n, drain_cut / v); memset(held, 0, sizeof held); drain_n = drain_cut = 0; }
    } else if (o->presents % 1800 == 0) {   // game time against real time (1.000 = normal speed; lower when a device cannot hold 20 fps or after long stalls)
        uint64_t vs = __atomic_load_n((uint64_t *)(state + 0x30), __ATOMIC_RELAXED) + fixed_sum, t = now_ns();   // the units stepped: vsyncs, or ticks with t120
        const double ups = t120 ? 120.0 : 60.0;
        char fn[96] = ""; if (kmax == 2 * kv && kmin == 2 * kv) snprintf(fn, sizeof fn, ", now %s (switched to the next vsync %llu× so far)", g_fs.fine ? "at the next vsync" : "on the 30 Hz link", (unsigned long long)g_fs.fines);
        if (t0 && t120) LOG("[nvn] frame step: game time %.2f s in %.2f s (%.3f of real time); held 2 / 3 / 4 / 6 ticks of 1/120 s %llu / %llu / %llu / %llu frames, %llu late, %llu ticks paid back, %.0f dropped, %llu up / %llu down (%llu probes, %llu failed trials), %llu stalls; standing-frame drains taken out of %llu frames (%.1f ticks); cap %d fps, hold at most %d ticks of 1/120 s: %s%s",
                    (vs - v0) / ups, (t - t0) / 1e9, (vs - v0) / ups / ((t - t0) / 1e9), (unsigned long long)held[2], (unsigned long long)held[3], (unsigned long long)held[4], (unsigned long long)held[6],
                    (unsigned long long)g_fs.late, (unsigned long long)g_fs.paid, g_fs.dropped, (unsigned long long)g_fs.ups, (unsigned long long)g_fs.downs, (unsigned long long)g_fs.probes, (unsigned long long)g_fs.failed, (unsigned long long)g_fs.stalls,
                    (unsigned long long)drain_n, drain_cut / v, c, kmax, kwhy, fn);
        else if (t0) LOG("[nvn] frame step: game time %.2f s in %.2f s (%.3f of real time); held 1 / 2 / 3 vsyncs %llu / %llu / %llu frames, %llu late, %llu vsyncs paid back, %.0f dropped, %llu up / %llu down (%llu probes, %llu failed trials), %llu stalls; standing-frame drains taken out of %llu frames (%.1f vsyncs); cap %d fps, hold at most %d vsyncs: %s%s",
                    (vs - v0) / ups, (t - t0) / 1e9, (vs - v0) / ups / ((t - t0) / 1e9), (unsigned long long)held[1], (unsigned long long)held[2], (unsigned long long)held[3],
                    (unsigned long long)g_fs.late, (unsigned long long)g_fs.paid, g_fs.dropped, (unsigned long long)g_fs.ups, (unsigned long long)g_fs.downs, (unsigned long long)g_fs.probes, (unsigned long long)g_fs.failed, (unsigned long long)g_fs.stalls,
                    (unsigned long long)drain_n, drain_cut / v, c, kmax, kwhy, fn);
        t0 = t; v0 = vs; memset(held, 0, sizeof held); drain_n = drain_cut = 0;
    }
}
// The crop a present shows: the window's own (nvnWindowSetCrop), else the vi layer's (vi::SetLayerCrop, hle_vi.c); on the Switch both become the crop of the buffer queued to the layer.
// Link's Awakening crops only its layer: in handheld mode it draws 1280x720 into its 1920x1080 window textures and crops the layer to that. A layer crop that does not fit the
// texture is reported once and the whole texture shown, as before the layer crop was read here. lc receives the layer crop
void dm_vi_layer_crop(int c[4]);   // hle_vi.c: x, y, w, h the game last cropped its layer to (all 0 = none)
static const int *present_crop(const int win[4], int tw, int th, int lc[4]) {
    if (win[2] || win[3]) return win;   // the window's own crop (present_crop_rect checks it)
    dm_vi_layer_crop(lc);
    if (!lc[2] || !lc[3]) return win;   // no layer crop either: the whole texture
    if (lc[0] + lc[2] > tw || lc[1] + lc[3] > th) {
        static int once; if (!once++) LOG("[RED] vi layer crop %d,%d %dx%d does not fit the window texture %dx%d: the present shows the whole texture", lc[0], lc[1], lc[2], lc[3], tw, th);
        return win;
    }
    return lc;
}
NVN(nvnQueuePresentTexture, void, NVNqueue *q, NVNwindow *w, int idx) {
    win_t *o = (win_t *)w; o->presents++;
    if (o->offscreen) return;   // dropped (nvnWindowInitialize)
    dm_ue_cvar_tick();
    static uint64_t g_movie_presents;
    dm_movie_present(++g_movie_presents, dm_fps_state ? (int)nvn_fstep_target(dm_fps_state) : fps_high() ? 120 : 0);
    if (fps_high()) high_cap_tick();
    int movie = dm_movie_hz();
    if (dm_fps_state) __atomic_store_n((uint32_t *)(dm_fps_state + 4), (uint32_t)(movie != 0), __ATOMIC_RELAXED);   // the stubs' copy of the movie state (hle.h)
    int c = fps_step_cap();
    if (dm_fps_state) { static int was; if (c != was) { char why[64] = ""; if (movie) snprintf(why, sizeof why, " (a movie of %d pictures a second)", movie); else if (c == 30 && was > 30 && thermal_capped()) snprintf(why, sizeof why, " (thermal state serious)");
        else if (c == 30 && was > 30 && mtl_has_window() && front_screen_max_fps() > 0 && front_screen_max_fps() <= 30) snprintf(why, sizeof why, " (screen runs at %d Hz)", front_screen_max_fps());
        else if (c == 30 && was > 30 && nvn_fstep_target(dm_fps_state) > 30) snprintf(why, sizeof why, " (40 fps not shown here: the line above)");
        char kw[256] = ""; const char *kwhy; if (c) snprintf(kw, sizeof kw, ": hold at most %d %s, %s", fstep_kmax(c, &kwhy), fstep_t120() ? "ticks of 1/120 s" : "vsyncs", kwhy);
        LOG("[nvn] frame step cap %d → %d fps at present %llu%s%s", was, c, (unsigned long long)o->presents, why, kw); was = c; } }
    if (c) fstep_tick(o, c);
    dm_fps_lock_tick();   // after the frame step: at 120 fps the target follows the hold just decided
    static uint64_t prev_in, prev_out, prev_pass, prev_draw;
    present_cfg(o);
    {
        // Test switch DM_TEST_PRESENT_LAG=every N presents,milliseconds[,presents in a row][;…]: sleep that long before the Nth, 2Nth… present (and the ones after it in the run), imitating an occasional slow frame on a phone (Mario 1.2.1 then sets present interval 2; checks that the display link holds frames by interval),
        // or with a run of 3 a hitch that steps the frame step up ("1,10;1200,30,3": 10 ms more on every frame, and 30 more on three in a row every 1,200). Not set in the product
        static int lag_k = -1, lag_n[4], lag_ms[4], lag_run[4];
        if (lag_k < 0) {
            const char *e = getenv("DM_TEST_PRESENT_LAG"); lag_k = 0;
            while (e && *e && lag_k < 4) {
                int n = 0, ms = 0, r = 1, c = sscanf(e, "%d,%d,%d", &n, &ms, &r);
                if (c < 2 || n <= 0) break;
                lag_n[lag_k] = n; lag_ms[lag_k] = ms; lag_run[lag_k] = c == 3 && r > 1 ? r : 1;
                LOG("DM_TEST_PRESENT_LAG: every %d presents, sleep an extra %d ms (%d presents in a row)", n, ms, lag_run[lag_k]); lag_k++;
                if ((e = strchr(e, ';'))) e++;
            }
        }
        int lag = 0; for (int i = 0; i < lag_k; i++) if (o->presents % (uint64_t)lag_n[i] < (uint64_t)lag_run[i]) lag += lag_ms[i];
        if (lag) usleep((useconds_t)lag * 1000);
    }
    gfx_enter();
    uint64_t t0 = now_ns();
    int presented = 0;
    if (idx >= 0 && idx < o->ntex && idx < 4) {   // enqueue only, return immediately
        presented = 1;
        const tex_t *t = CTX(o->tex[idx]); int lc[4]; const int *crop = present_crop(o->crop, (int)t->d.width, (int)t->d.height, lc);
        queue_t *queue = (queue_t *)q;
        int origin_ll = o->origin_ll;
        if (origin_ll < 0) {
            const dev_t_ *dev = (const dev_t_ *)queue->dev;
            origin_ll = dev && dev->origin == NVN_WINDOW_ORIGIN_MODE_LOWER_LEFT;
        }
        uint64_t new_tk = nvn_queue_present(queue, t, present_period(o) / 1e9, crop, origin_ll);
        uint64_t drop[3] = {0}; int nd = 0;
        int used_ref = 0;
        nvn_queue_present_ref(new_tk);   // speculatively retain a reference for the previous image's next_ticket
        pthread_mutex_lock(&acq_mu);
        int prev = o->last_pres - 1;
        if (prev >= 0 && prev < 4 && prev != idx && o->ticket[prev]) {
            if (o->next_ticket[prev]) drop[nd++] = o->next_ticket[prev];
            o->next_ticket[prev] = new_tk;
            used_ref = 1;
        }
        if (o->ticket[idx]) drop[nd++] = o->ticket[idx];
        if (o->next_ticket[idx]) { drop[nd++] = o->next_ticket[idx]; o->next_ticket[idx] = 0; }
        o->ticket[idx] = new_tk;
        o->last_pres = idx + 1;
        pthread_mutex_unlock(&acq_mu);
        if (!used_ref) nvn_queue_present_release(new_tk);
        for (int i = 0; i < nd; i++) nvn_queue_present_release(drop[i]);
    }
    gfx_leave();
    // Diagnostic DM_NVN_PRESENT_FINISH=1 (off by default): a present returns once the GPU has run the frame, so the game never runs ahead of the GPU
    { static int fin = -1; if (fin < 0) { const char *e = getenv("DM_NVN_PRESENT_FINISH"); fin = e && atoi(e); if (fin) LOG("DM_NVN_PRESENT_FINISH: every frame waited for at present (diagnostic)"); }
      if (fin) nvn_queue_finish((queue_t *)q); }
    atomic_fetch_add(&g_nvn_ns, now_ns() - t0);
    uint64_t f = g_frame, ps, dr; mtl_stats(&ps, &dr);
    if (nvn_real[0] || nvn_real[1]) {   // DM_NVN_PROF: record phase = time of all implemented functions except submit; submit phase = QueueSubmitCommands
        static unsigned isub = ~0u; static mach_timebase_info_data_t tb; if (!tb.denom) mach_timebase_info(&tb);
        if (isub == ~0u) for (isub = 0; isub < NVN_NFUNC && strcmp(nvn_names[isub], "nvnQueueSubmitCommands"); isub++) {}
        uint64_t rec = 0, sub = 0;
        static uint64_t acc[NVN_NFUNC];
        for (unsigned i = 0; i < NVN_NFUNC; i++) { uint64_t t = atomic_exchange(&nvn_prof_ticks[i], 0); acc[i] += t; if (i == isub) sub = t; else rec += t; }
        if ((g_frame + 1) % TWIN == 0) {   // every 300 frames list the 5 most time-consuming functions
            char line[1024]; size_t o = 0;
            for (int k = 0; k < 5; k++) { unsigned best = 0; for (unsigned i = 1; i < NVN_NFUNC; i++) if (acc[i] > acc[best]) best = i;
                if (!acc[best]) break; o += snprintf(line + o, sizeof line - o, " %s %.2f ms;", nvn_names[best] + 3, acc[best] * tb.numer / tb.denom / 1e6); acc[best] = 0; }
            LOG("[nvn] translation layer top 5 by time (sum over the last 300 frames):%s", line); memset(acc, 0, sizeof acc);
        }
        trow(g_frame, "@rec_ms", rec * tb.numer / tb.denom / 1e6); trow(g_frame, "@submit_ms", sub * tb.numer / tb.denom / 1e6);
        tpush(4, rec * tb.numer / tb.denom / 1e6); tpush(5, sub * tb.numer / tb.denom / 1e6);
    }
    if (prev_in) {
        double fr = (t0 - prev_in) / 1e6, wk = (t0 - prev_out) / 1e6, nv = atomic_exchange(&g_nvn_ns, 0) / 1e6;
        tpush(0, fr); tpush(1, wk); tpush(2, nv);
        trow(f, "@frame_ms", fr); trow(f, "@work_ms", wk); trow(f, "@nvn_ms", nv); trow(f, "@sync_ms", atomic_exchange(&g_sync_ns, 0) / 1e6); trow(f, "@itv", (double)present_itv(o));
        // Slow-frame attribution (taken only when DM_NVN_TSV is on): this frame's present-thread CPU time (−1 if the thread changed), CPU of all threads in the process, acquire wait accumulated per frame, present call time (same base as the GPU / on-screen present times: ms since process start)
        trow(f, "@wait_ms", atomic_exchange(&g_acq_wait_ns, 0) / 1e6); trow(f, "@pq_wait_ms", atomic_exchange(&g_pq_wait_ns, 0) / 1e6);
        if (frame_rec()) {
            static pthread_t pth; static uint64_t pcpu, pproc;
            uint64_t c = clock_gettime_nsec_np(CLOCK_THREAD_CPUTIME_ID); pthread_t th = pthread_self();
            trow(f, "@cpu_ms", pcpu && pthread_equal(th, pth) ? (c - pcpu) / 1e6 : -1); pth = th; pcpu = c;
            struct rusage ru; getrusage(RUSAGE_SELF, &ru);
            uint64_t pc = (uint64_t)(ru.ru_utime.tv_sec + ru.ru_stime.tv_sec) * 1000000000ull + (uint64_t)(ru.ru_utime.tv_usec + ru.ru_stime.tv_usec) * 1000ull;
            if (pproc) trow(f, "@proc_cpu_ms", (pc - pproc) / 1e6); pproc = pc;
            trow(f, "@call_ms", (t0 - g_t0_ns) / 1e6);
        }
        trow(f, "@passes", (double)(ps - prev_pass)); trow(f, "@draws", (double)(dr - prev_draw));
        static uint64_t pl, pst, pf, pudc; uint64_t l, st, fu; mtl_bw(&l, &st, &fu);
        trow(f, "@rt_load_mb", (l - pl) / 1048576.0); trow(f, "@rt_store_mb", (st - pst) / 1048576.0); trow(f, "@pass_full_rw", (double)(fu - pf));
        uint64_t udc = mtl_udc_saved_bytes(); trow(f, "@unwritten_dc_mb", (udc - pudc) / 1048576.0);
        pl = l; pst = st; pf = fu; pudc = udc;
        static uint64_t pae, par, pap; uint64_t ae_, ar_, ap_; mtl_args_stats(&ae_, &ar_, &ap_);
        trow(f, "@args_enc", (double)(ae_ - pae)); trow(f, "@args_reuse", (double)(ar_ - par)); trow(f, "@args_patch", (double)(ap_ - pap)); pae = ae_; par = ar_; pap = ap_;
        static uint64_t puc, pus; uint64_t uc_, us_; mtl_use_stats(&uc_, &us_);
        trow(f, "@use_call", (double)(uc_ - puc)); trow(f, "@use_skip", (double)(us_ - pus)); puc = uc_; pus = us_;
        static uint64_t pfa, pre_; uint64_t fa_, pr_, up_, re_; nvn_dirty_stats(&fa_, &pr_); mtl_pkg_stats(&up_, &re_);
        trow(f, "@faults", (double)(fa_ - pfa)); trow(f, "@reuploads", (double)(re_ - pre_)); pfa = fa_; pre_ = re_;
        static uint64_t pmc, pmp, pmn; uint64_t mc_, mpg_, mn_; nvn_dirty_mp_stats(&mc_, &mpg_, &mn_);
        trow(f, "@mprotect_calls", (double)(mc_ - pmc)); trow(f, "@mprotect_pages", (double)(mpg_ - pmp)); trow(f, "@mprotect_ms", (mn_ - pmn) / 1e6); pmc = mc_; pmp = mpg_; pmn = mn_;
        double up_ms = mtl_upload_ns_take() / 1e6; trow(f, "@upload_ms", up_ms);
        trow(f, "@upload_gpu_ms", mtl_upload_gpu_ns_take() / 1e6);
        // Accounting: number of synchronous creations on the submit thread this frame + a timestamp on the same clock as UIMSG (offline, frames are split into front end / loading / in-run by the loading screen intervals)
        static uint64_t plib, ppso; uint64_t lib_, pso_; mtl_create_stats(&lib_, &pso_);
        trow(f, "@lib_new", (double)(lib_ - plib)); trow(f, "@pso_new", (double)(pso_ - ppso));
        {   // long-frame log: this frame's items are first recorded into the ring; whether to print is decided 8 frames later, once the GPU time has arrived (see below)
            static uint64_t plns, ppns, pup, prup, pub, phy; uint64_t lns, pns, up, rup, ub, hy, hm_, hn_; mtl_create_ns(&lns, &pns); mtl_pkg_stats(&up, &rup); ub = mtl_upload_bytes(); mtl_hybrid_stats(&hy, &hm_, &hn_);
            lf_rec *r = &g_lf[f % LFN]; r->f = f; r->fr = fr; r->nv = nv; r->t_s = (now_ns() - g_t0_ns) / 1e9; r->pso = (unsigned)(pso_ - ppso); r->lib = (unsigned)(lib_ - plib);
            r->make_ms = ((lns - plns) + (pns - ppns)) / 1e6; r->up = (unsigned)(up - pup); r->rup = (unsigned)(rup - prup); r->up_mb = (ub - pub) / 1048576.0; r->up_ms = up_ms;
            r->hy = (unsigned)(hy - phy); plns = lns; ppns = pns; pup = up; prup = rup; pub = ub; phy = hy;
        }
        plib = lib_; ppso = pso_;
        trow(f, "@t_s", (now_ns() - g_t0_ns) / 1e9);
        trow(f, "@drawable_ms", mtl_drawable_ns_take() / 1e6);
        trow(f, "@sub_wall_ms", atomic_exchange(&g_sub_wall_ns, 0) / 1e6); trow(f, "@sub_cpu_ms", atomic_exchange(&g_sub_cpu_ns, 0) / 1e6); trow(f, "@sub_instr", (double)atomic_exchange(&g_sub_instr, 0));
    } else {
        atomic_store(&g_nvn_ns, 0); atomic_store(&g_sync_ns, 0);
        atomic_store(&g_acq_wait_ns, 0); atomic_store(&g_pq_wait_ns, 0);
        atomic_store(&g_sub_wall_ns, 0); atomic_store(&g_sub_cpu_ns, 0); atomic_store(&g_sub_instr, 0);
        (void)mtl_upload_ns_take(); (void)mtl_upload_gpu_ns_take(); (void)mtl_drawable_ns_take();
    }
    if (f >= 8) { double g = mtl_gpu_ms(f - 8); if (g >= 0) { tpush(3, g); trow(f - 8, "@gpu_ms", g); g_hr[g_hn++ % HRN] = g; }   // GPU time is taken 8 frames late (already completed)
        { lf_rec *r = &g_lf[(f - 8) % LFN]; if (g >= 0 && r->f == f - 8) mtl_ab_gpu(f - 8, g, r->fr); }   // DM_AB phases
        { lf_rec *r = &g_lf[(f - 8) % LFN];   // long-frame log (on by default, DM_LONGFRAME=0 turns it off): a line is printed only when the whole frame > 20 ms or GPU > 16.7 ms, and it is clearly above recent conditions
          static int on = -1; if (on < 0) { const char *e = getenv("DM_LONGFRAME"); on = !(e && !strcmp(e, "0")); }
          // "Long" is relative to recent conditions: when running steadily at 30 fps (menus / windowless host) or under sustained overload, every frame is > 20 ms; those are not long frames and must not flood the log - a frame has to be 40% above the sliding mean of the last 16 frames to count
          static double ef = 16.7, eg = 8; int lf = r->fr > 20.0 && r->fr > 1.4 * ef, lg = g > 16.7 && g > 1.3 * eg;
          if (r->f == f - 8) { ef += ((r->fr < 3 * ef ? r->fr : 3 * ef) - ef) / 16; eg += ((g < 3 * eg ? g : 3 * eg) - eg) / 16; }
          if (on && r->f == f - 8 && f - 8 > 0 && (lf || lg)) { char b[512];
              snprintf(b, sizeof b, "frame %llu (%.2f s) whole frame %.1f ms, submit+present %.1f ms, GPU %.1f ms; new pipelines %u + shader libraries %u, %.1f ms in all; texture uploads %u first + %u re-uploads, %.1f MB / %.1f ms; draws with a hybrid pipeline %u",
                       (unsigned long long)r->f, r->t_s, r->fr, r->nv, g, r->pso, r->lib, r->make_ms, r->up, r->rup, r->up_mb, r->up_ms, r->hy);
              // Visibility: during the time a long frame "comes out late", what stays on screen is the previous frame; if the previous frame was a loading screen (or this frame itself is one), all the player sees is the loading screen staying a bit longer, with no motion interrupted
              dm_longframe_note(b); } }
        uint64_t g0, g1; if (frame_rec() && mtl_gpu_span(f - 8, &g0, &g1)) { trow(f - 8, "@gpu_beg_ms", (g0 - g_t0_ns) / 1e6); trow(f - 8, "@gpu_end_ms", (g1 - g_t0_ns) / 1e6); }
        // How long the frame's first command buffer stood on the queue behind earlier work (a present's drawable wait among it)
        if (frame_rec()) { double q = mtl_gpu_queue_ms(f - 8); if (q >= 0) trow(f - 8, "@gpu_q_ms", q); } }
    prev_in = t0; prev_pass = ps; prev_draw = dr;
    dump_frame();
    if (g_frame % TWIN == 0) tsummary(g_frame);
    // GPU replay carries the submitted frame, even when a later CPU frame is already queued.
    // Real-device semantics: present only enqueues and returns immediately; this frame's display time is scheduled by the pacer, and the texture can be acquired again only at "display time + one period" (blocking in AcquireTexture)
    uint64_t period = present_period(o), now = dm_detclock_enabled() ? guest_ns() : now_ns();
    // Metal numbers presents across window recreation (Mina 60 ↔ 120), while o->presents starts over.
    uint64_t pn = f + 1;
    g_hold_ring[pn % 16] = (uint8_t)present_itv(o);
    g_ext_ms_ring[pn % 16] = (nvn_vrr_fps() || native_120()) ? period / 1e6 : 0;
    nvn_pacer pc = {o->pace};
    // The screen wait released this frame's acquire (g_screen_at): the frame's phase is the screen's, so the pacer starts from the release, not from its own earlier slot.
    // Kept on its own phase, the pacer counted the wait as lateness and paid it back with short frames: frame starts of 25, 25, 48 ms at a 30 fps cap without the display link
    // (the screen still showed every frame for 33.3 ms). A frame the display link paced restarts the beat at its present anyway (nvn_pace_follow), and the screen wait runs only without it
    { uint64_t r = atomic_exchange(&g_screen_at, 0); if (r > pc.target) pc.target = r; }
    pthread_mutex_lock(&acq_mu);
    int follow = o->follow;
    pthread_mutex_unlock(&acq_mu);
    uint64_t slot = now;   // a frame the display link paced (or nothing did) is shown from its present on, and the beat follows it (nvn_pace_follow)
    if (follow) nvn_pace_follow(&pc, now); else slot += nvn_pace(&pc, now, period);
    o->pace = pc.target;
    // The layer's frame history (hle_vi.c), numbered as GetLatestFrameNumber: when the host pacer drives a vsync grid (!DM_DETCLOCK, !follow, period > 0, g_hz > 0), pass the
    // present time, the pacer's vsync target and one vsync tick so frames with no Metal presentedTime (headless) flip on that grid instead of at first read. Under DM_DETCLOCK,
    // display-link pacing (nvn_pace_follow: pc.target is just `now`), or unpaced presents (period 0), there is no pacer grid (pass 0) and the first-seen fallback stays.
    { void dm_vi_frame_queued(uint64_t, uint64_t, uint64_t, uint64_t); void dm_vi_frame_ticket(uint64_t, uint64_t);
      int paced = !dm_detclock_enabled() && !follow && period > 0 && g_hz > 0;
      dm_vi_frame_queued(g_frame, paced ? now : 0, paced ? pc.target : 0, paced ? 1000000000ull / (native_120() ? 120 : (uint64_t)g_hz) : 0);
      if (!presented) dm_vi_frame_ticket(g_frame, 0); }
    if (idx >= 0 && idx < 4) { pthread_mutex_lock(&acq_mu); o->avail[idx] = period ? slot + period : 0; pthread_mutex_unlock(&acq_mu); }
    static uint64_t prev_slot; if (prev_slot && period) trow(f, "@display_ms", (slot - prev_slot) / 1e6); prev_slot = slot;   // display interval between two adjacent frames on screen (this is the one to look at for dropped frames)
    // Actual presentation interval (windowed mode): taken 8 presents late (the presented callback has arrived by then), as the difference between the n-th and the (n−1)-th; −1 = discarded
    if (pn > 9) { uint64_t n = pn - 8; double a_ = mtl_presented_time(n), b_ = mtl_presented_time(n - 1);
        if (a_ < 0) trow(f - 8, "@presented_ms", -1); else if (a_ > 0 && b_ > 0) trow(f - 8, "@presented_ms", (a_ - b_) * 1e3);
        g_pres_exp[g_presn % TWIN] = g_pres_exp_last = pres_expect_ms(n);
        g_pres_iv[g_presn++ % TWIN] = a_ < 0 ? -1 : (a_ > 0 && b_ > 0 ? (a_ - b_) * 1e3 : 0);
        { double iv_ = a_ < 0 ? -1 : (a_ > 0 && b_ > 0 ? (a_ - b_) * 1e3 : 0); mtl_ub_present(iv_); }   // same-process alternating measurement (DM_NVN_UB) tallies on-screen present intervals per phase; when off it is just one atomic read
        dm_perf_present(a_ < 0 ? -1 : (a_ > 0 && b_ > 0 ? (a_ - b_) * 1e3 : 0));   // on-screen present intervals are also kept in a separate ring; tsummary reports dropped frames every 300 frames (M1 criterion)
        if (a_ > 0) trow(f - 8, "@pres_at_ms", a_ * 1e3 - g_t0_ns / 1e6);   // on-screen present time (ms since process start; presentedTime shares a time base with mach_absolute_time)
        { double q; if (frame_rec() && mtl_present_queue_ms(n, &q)) trow(f - 8, "@pres_q_ms", q); }   // from the present's commit to its command buffer's GPU start
        // The display-link tick that took this frame: its target display time (same base as @pres_at_ms, so @pres_at_ms − @link_target_ms is how late the system showed it), the callback's lead
        // before that target, the callbacks since the previous frame's (1 = every tick took a frame) and the longest interval between them (33 ms on a 60 Hz link = a refresh the link skipped)
        double lt, ll, lg; int lk;
        if (g_tsv && mtl_link_tick(n, &lt, &ll, &lk, &lg)) { trow(f - 8, "@link_target_ms", lt * 1e3 - g_t0_ns / 1e6); trow(f - 8, "@link_lead_ms", ll); trow(f - 8, "@link_ticks", lk); trow(f - 8, "@link_gap_ms", lg); } }
    if (f >= 8 && slow_on()) slow_emit(f - 8);
    prev_out = now_ns();
}

// ---------- State-only interfaces used by newer-SDK games (SMBW): buffer objects, pool / sampler / texture queries, views, color state, device and window ----------
// They only read and write the object itself and record no commands. Where the host has no matching capability (texture channel swizzle, depth / stencil sampling mode, sampler reduction, virtual mapping) the first occurrence logs one line and the call returns normally.
#define ONCE_LOG(...) do { static int once_; if (!once_++) LOG("[nvn] " __VA_ARGS__); } while (0)

// Buffer object = pool + offset + size; GPU addresses use the host pointer, while CPU mappings also require a CPU-accessible pool.
typedef struct { NVNdevice *dev; const pool_t *pool; int64_t off; uint64_t size; } buf_builder_t;   FITS(buf_builder_t, NVNbufferBuilder);
// Guest ring allocators write offset/size directly at +0x18/+0x20 (issue #723).
// The intervening driver bytes have no host meaning; keep them reserved.
typedef struct { uint32_t magic; uint8_t in_vbuf; const pool_t *pool; uint8_t reserved[8]; int64_t off; uint64_t size; } buf_t; FITS(buf_t, NVNbuffer);
_Static_assert(offsetof(buf_t, pool) == 0x08, "NVNbuffer host pool");
_Static_assert(offsetof(buf_t, off) == 0x18, "NVNbuffer guest offset");
_Static_assert(offsetof(buf_t, size) == 0x20, "NVNbuffer guest size");
#define BB(b) ((buf_builder_t *)(b))
#define BF(b) ((const buf_t *)(b))
NVN(nvnBufferBuilderSetDefaults, void, NVNbufferBuilder *b) { NVNdevice *d = BB(b)->dev; memset(b, 0, sizeof(buf_builder_t)); BB(b)->dev = d; }
NVN(nvnBufferBuilderSetDevice, void, NVNbufferBuilder *b, NVNdevice *d) { BB(b)->dev = d; }
NVN(nvnBufferBuilderGetDevice, NVNdevice *, const NVNbufferBuilder *b) { return ((const buf_builder_t *)b)->dev; }
NVN(nvnBufferBuilderSetStorage, void, NVNbufferBuilder *b, NVNmemoryPool *p, ptrdiff_t off, size_t n) { BB(b)->pool = (const pool_t *)p; BB(b)->off = off; BB(b)->size = n; }
NVN(nvnBufferInitialize, NVNboolean, NVNbuffer *buf, const NVNbufferBuilder *b) {
    const buf_builder_t *bb = (const buf_builder_t *)b;
    memset(buf, 0, sizeof(buf_t));
    // Physical pools supply pages to virtual pools; buffers must refer to ordinary or virtual pools.
    if (bb->pool && (bb->pool->flags & NVN_MEMORY_POOL_FLAGS_PHYSICAL)) return 0;
    if (!bb->pool || !bb->pool->mem) { LOG("[RED] BufferInitialize: pool has no storage (pool %p flags %#x offset %#llx size %#llx)", (const void *)bb->pool, bb->pool ? bb->pool->flags : 0, (unsigned long long)bb->off, (unsigned long long)bb->size); return 0; }
    // The NVN driver does not check a buffer's range against its pool, and the host's own GPU access never goes by the buffer: it takes an address and a length from the command (mtl_addr resolves it
    // in the pool's memory and reports a range that leaves the pool as its own red line). Breath of the Wild creates a 256 KB buffer over a 144 KB pool for a screen readback that feeds a
    // compressing encoder (when the pause menu opens, and near a save commit): the buffer's one use is a texture-to-buffer copy of the picture's own extent, which lies inside the pool. Not an error by itself: one line.
    if ((uint64_t)bb->off + bb->size > bb->pool->size) ONCE_LOG("BufferInitialize: a buffer reaches past the end of its pool (offset %#llx size %#llx pool %#llx); only an access that leaves the pool is an error, and it is reported where it happens", (unsigned long long)bb->off, (unsigned long long)bb->size, (unsigned long long)bb->pool->size);
    uint8_t in_vbuf = 0;
    if (bb->size) {
        if (bb->pool->flags & NVN_MEMORY_POOL_FLAGS_VIRTUAL) in_vbuf = 1;
        else if (bb->pool->size >= MTL_BIG_POOL_MIN) in_vbuf = 2;
    }
    *(buf_t *)buf = (buf_t){.magic = MAGIC('B', 'U', 'F', 0), .in_vbuf = in_vbuf, .pool = bb->pool, .off = bb->off, .size = bb->size};
    if (in_vbuf == 1) {
        mtl_vbuf_add(buf, bb->pool, bb->pool->mem + bb->off, bb->size);
    } else {
        if (in_vbuf == 2) mtl_bbuf_add(buf, bb->pool, bb->pool->mem + bb->off, bb->size);
        if (bb->size && !__atomic_load_n(&bb->pool->has_buf, __ATOMIC_ACQUIRE)) {
            // Ordinary pools stay out of g_vbuf (no g_mu lock per buffer init/finalize, issue #4217); mark the pool once in g_vtouch so gmem_map stops skipping it.
            mtl_vtouch_add(bb->pool->mem, bb->pool->size);
            __atomic_store_n(&((pool_t *)bb->pool)->has_buf, 1, __ATOMIC_RELEASE);
        }
    }
    pool_mark_addressed(bb->pool);
    OLOG("BufferInitialize %p pool=%p off=%#llx size=%#llx", (void *)buf, (const void *)bb->pool, (unsigned long long)bb->off, (unsigned long long)bb->size);
    return 1;
}
NVN(nvnBufferFinalize, void, NVNbuffer *buf) {
    buf_t *o = (buf_t *)buf;
    if (o->magic == MAGIC('B', 'U', 'F', 0)) {
        if (o->in_vbuf == 1) mtl_vbuf_del(buf);   // do not dereference o->pool: a game may finalize a buffer after its pool was freed
        else if (o->in_vbuf == 2) mtl_bbuf_del(buf);
    }
    o->magic = 0;
    o->in_vbuf = 0;
}
NVN(nvnBufferSetDebugLabel, void, NVNbuffer *buf, const char *s) { (void)buf; (void)s; }
NVN(nvnBufferGetAddress, NVNbufferAddress, const NVNbuffer *buf) { vpool_taken(BF(buf)->pool); return (NVNbufferAddress)(BF(buf)->pool->mem + BF(buf)->off); }
// A buffer or pool the CPU has no access to (NVN_MEMORY_POOL_FLAGS_CPU_NO_ACCESS) maps to NULL, as in NVN, though the host's storage is CPU memory: EA SPORTS FC 27's Frostbite
// renderer takes a buffer's GPU address as GetAddress + (its data pointer − Map), with a null data pointer for such a buffer (OpcodeCopySubresource), so a real pointer made the
// copy's destination address 0 (FATAL buffer copy address is in no memory pool)
NVN(nvnBufferMap, void *, const NVNbuffer *buf) { uint8_t *base = pool_cpu_map(BF(buf)->pool); return base ? base + BF(buf)->off : NULL; }
NVN(nvnBufferGetSize, size_t, const NVNbuffer *buf) { return (size_t)BF(buf)->size; }
NVN(nvnBufferGetMemoryPool, NVNmemoryPool *, const NVNbuffer *buf) { return (NVNmemoryPool *)BF(buf)->pool; }
NVN(nvnBufferGetMemoryOffset, ptrdiff_t, const NVNbuffer *buf) { return (ptrdiff_t)BF(buf)->off; }
NVN(nvnBufferFlushMappedRange, void, const NVNbuffer *buf, ptrdiff_t off, size_t n) {
    // Forward to the pool flush with both offsets. Unified memory still
    // needs the host's flush tracking when a Metal texture mirrors this storage.
    h_nvnMemoryPoolFlushMappedRange((const NVNmemoryPool *)BF(buf)->pool, BF(buf)->off + off, n);
}
static void pool_invalidate_range(const pool_t *o, ptrdiff_t off, size_t n) {
    if (!o || !o->mem || !n || off < 0) return;
    uint64_t lo = (uint64_t)(uintptr_t)(o->mem + off);
    uint64_t hi = n > UINT64_MAX - lo ? UINT64_MAX : lo + n;
    nvn_queue_wait_range(lo, hi);
}
NVN(nvnBufferInvalidateMappedRange, void, const NVNbuffer *buf, ptrdiff_t off, size_t n) {
    pool_invalidate_range(BF(buf)->pool, BF(buf)->off + off, n);
}

// Memory pool queries
NVN(nvnMemoryPoolGetFlags, NVNmemoryPoolFlags, const NVNmemoryPool *p) { return (NVNmemoryPoolFlags)((const pool_t *)p)->flags; }
NVN(nvnMemoryPoolMap, void *, const NVNmemoryPool *p) { return pool_cpu_map((const pool_t *)p); }
NVN(nvnMemoryPoolGetSize, size_t, const NVNmemoryPool *p) { return (size_t)((const pool_t *)p)->size; }
NVN(nvnMemoryPoolInvalidateMappedRange, void, const NVNmemoryPool *p, ptrdiff_t off, size_t n) {
    pool_invalidate_range((const pool_t *)p, off, n);
}
NVN(nvnMemoryPoolSetDebugLabel, void, NVNmemoryPool *p, const char *s) { (void)p; (void)s; }
// Debug labels: only for NVN debugging tools, unused by the host
NVN(nvnDeviceSetDebugLabel, void, NVNdevice *d, const char *s) { (void)d; (void)s; }
NVN(nvnWindowSetDebugLabel, void, NVNwindow *w, const char *s) { (void)w; (void)s; }
NVN(nvnTexturePoolSetDebugLabel, void, NVNtexturePool *p, const char *s) { (void)p; (void)s; }
NVN(nvnSamplerPoolSetDebugLabel, void, NVNsamplerPool *p, const char *s) { (void)p; (void)s; }
NVN(nvnQueueSetDebugLabel, void, NVNqueue *q, const char *s) { (void)q; (void)s; }
NVN(nvnProgramSetDebugLabel, void, NVNprogram *p, const char *s) { (void)p; (void)s; }
NVN(nvnCommandBufferSetDebugLabel, void, NVNcommandBuffer *c, const char *s) { (void)c; (void)s; }
// Virtual pool (flags 0x200): a GPU address range with no storage; MapVirtual maps pages of physical pools into it. A request is 0x28 bytes: {physical pool, physical offset, virtual offset, size, storage class}.
// Host approach: if every request can be described by one "base" (same physical pool, same physical offset - virtual offset), the virtual pool's storage points straight at that memory of the physical pool -- the same semantics as one set of physical pages on the real device,
//   and buffer addresses / Metal buffer lookups land on the block the physical pool already registered. SMBW has a single 128 MB virtual pool, mapped whole by one request onto one physical pool at offset 0.
//   Inconsistent mappings (true sparse) are not implemented: reported red, returns failure. It used to always fail: the game treated the pool as unusable, a buffer later carved from it got a null pool, and MemoryPoolGetFlags read NULL+4 and crashed
typedef struct { NVNmemoryPool *phys; int64_t poff, voff; uint64_t size; int32_t storage_class, _pad; } map_req;
_Static_assert(sizeof(map_req) == 0x28, "NVNmappingRequest");
// True sparse virtual pools (Monster Hunter Rise: RE Engine's GPU heap is one 64 GB virtual pool, built from separately allocated 4 MB physical pools mapped at offsets of their own; boot maps 45 of them
// over the first 180 MB). A virtual pool larger than the whole application pool cannot be one alias of a physical pool, so at Initialize it gets an address range of its own (reserved, inaccessible),
// and every mapping request vm_remaps the physical pool's pages over its part of that range: the virtual addresses then read and write the same memory as the physical pool, as the GPU page table does
// on hardware, and buffer / texture addresses stay CPU addresses. Each run of mapped pages is registered with the replay as a pool of its own (mtl_pool_add), rebuilt when a request joins or splits runs.
// Unmapping puts inaccessible pages back. The reservation is the pool's size, at most 64 GB on the Mac and 1 GB on iOS.
// NVN maps at 4 KB, the host aliases at its 16 KB page: a request that is not 16 KB aligned (Monster Hunter Rise's ASTC 6x6 textures, whose mip tail starts 0x81000 into the texture),
// or one beyond the reservation, cannot be aliased. So every request is also kept in a page table at 4 KB (the physical memory behind each virtual page, and the mapping generation
// that set it), and the host reads textures of a sparse pool through it (nvn_sparse_copy): such a texture is uploaded from what the table points at, with unmapped pages read as 0,
// and uploaded again only when a mapping in its range changes or the CPU writes a physical page behind it (nvn_sparse_since; the physical pools are dirty-tracked). The game fills
// its sparse textures (flag 0x20, 32 GB into the pool) that way: it writes the tiles on the CPU into 4 MB physical pools, then maps them; no GPU copy writes them
// Every virtual pool gets that range at Initialize, since the game may create its textures and buffers before mapping anything; its first mapping request then decides (MapVirtual):
// one that maps the whole pool from offset 0 keeps the alias above (Mario's pool: the range is given back), as long as no address of the range has left the host (vpool_taken: a texture,
// buffer, event or command memory made on it, an address asked for), since the alias moves the pool and those would point into the range given back; anything else makes the pool
// sparse. OCTOPATH TRAVELER (Unreal Engine 4) gives each streamed texture a virtual pool of its own (0x20000 to 0x560000 bytes, flags 0x2a1), creates the texture in it, maps its mip
// tail from a 4 MB physical pool and later the higher mips from other pages of it, after writing their texels there on the CPU: aliased, the texture had no storage (created before any
// mapping) and the later mappings were refused (`[RED] MapVirtual: non-contiguous mapping`). A pool larger than the application pool is sparse from the start
enum { VPT_LEAF = 512 };   // a page-table leaf covers 2 MB
typedef struct { const uint8_t *phys; uint64_t gen; uint32_t live, shadow; uint64_t wst; } vpte;   // live: may still be under a live GPU buffer (vunmap_defer); shadow: per-run copy in reservation (vshadow_map); wst: last copy-change stamp
struct vshadow { uint64_t voff, size; const uint8_t *src; const void *span; uint8_t *alias_base, *alias; uint64_t alias_len, stamp; uint8_t **snap; uint32_t np, snap_n; uint64_t snap_fence, snap_sub, map_done, map_active; uint8_t untracked, map_check; };   // misaligned physical mapping kept as a per-run copy; span: cached dirty-tracker range for src; alias: host RW vm_remap of physical pages (0 SIGSEGV writebacks); snap: lazy per-host-page snapshot allocated only while GPU-written, reclaimed once idle behind g_done; map_check: recheck src on submit thread when mapped while GPU work was active
struct vmap { uint64_t voff, vend, phys; };   // sorted, non-overlapping, coalesced virtual -> physical backing intervals in a sparse pool (maintained alongside pt under g_vp_mu)
struct vpool { const pool_t *pool; uint8_t *base; uint64_t len, size, top, page_top, map_gen; int nrun, taken, alias_reg; struct vrun { uint64_t lo, hi; } *run; vpte **pt; struct vmap *maps; size_t nmaps, cmaps; struct vlog_ent *log; _Atomic uint64_t nlog; struct vshadow *sh; size_t nsh, csh; };   // top: highest registered run end; page_top includes mappings kept only in the guest page table; map_gen: last vpt_set generation on this pool
struct vlog_ent { uint64_t off, len; };   // a mapping request: the pool's change log (nvn_sparse_log_read), kept once a placement sparse texture asks for it
enum { VLOG_N = 4096 };
static struct vpool **g_vp; static int g_nvp, g_cvp, g_nvp_oversized;   // the pools with a range of their own, sorted by base, under g_vp_mu
static _Atomic int g_nvp_count;   // mirror of g_nvp for lockless fast-path checks when no sparse virtual pools exist
static _Atomic uint64_t g_vp_bbox_seq, g_vp_min_lo = UINT64_MAX, g_vp_max_hi = 0;   // seqlock-protected bounding box over all live g_vp reservations
static _Atomic uint64_t g_vp_overlap_gen = 1;
static void vpool_bbox_update_locked(void) {   // caller holds g_vp_mu
    uint64_t lo = UINT64_MAX, hi = 0;
    for (int i = 0; i < g_nvp; i++) {
        uint64_t b = (uint64_t)(uintptr_t)g_vp[i]->base;
        uint64_t span = g_vp[i]->size > g_vp[i]->len ? g_vp[i]->size : g_vp[i]->len;
        uint64_t e = span > UINT64_MAX - b ? UINT64_MAX : b + span;
        if (b < lo) lo = b;
        if (e > hi) hi = e;
    }
    uint64_t s = atomic_load_explicit(&g_vp_bbox_seq, memory_order_relaxed);
    atomic_store_explicit(&g_vp_bbox_seq, s + 1, memory_order_relaxed);
    atomic_thread_fence(memory_order_release);
    atomic_store_explicit(&g_vp_min_lo, lo, memory_order_relaxed);
    atomic_store_explicit(&g_vp_max_hi, hi, memory_order_relaxed);
    atomic_store_explicit(&g_vp_bbox_seq, s + 2, memory_order_release);
}
static inline int vpool_outside_bbox(uint64_t lo, uint64_t hi) {
    uint64_t s1 = atomic_load_explicit(&g_vp_bbox_seq, memory_order_acquire);
    if (s1 & 1u) return 0;
    uint64_t min_lo = atomic_load_explicit(&g_vp_min_lo, memory_order_relaxed);
    uint64_t max_hi = atomic_load_explicit(&g_vp_max_hi, memory_order_relaxed);
    atomic_thread_fence(memory_order_acquire);
    uint64_t s2 = atomic_load_explicit(&g_vp_bbox_seq, memory_order_relaxed);
    return s1 == s2 && (hi <= min_lo || lo >= max_hi);
}
static os_unfair_lock g_vp_mu = OS_UNFAIR_LOCK_INIT;
static int vpool_first_ending_after(uint64_t lo) {   // caller holds g_vp_mu: first pool with base + len > lo (g_vp reservations are disjoint and sorted by base)
    int l = 0, r = g_nvp;
    while (l < r) {
        int m = l + (r - l) / 2;
        if ((uint64_t)(uintptr_t)g_vp[m]->base + g_vp[m]->len <= lo) l = m + 1;
        else r = m;
    }
    return l;
}
static struct vpool *vpool_find_locked(uint64_t a) {   // caller holds g_vp_mu: pool whose [base, base + len) contains a
    int i = vpool_first_ending_after(a);
    return (i < g_nvp && a >= (uint64_t)(uintptr_t)g_vp[i]->base) ? g_vp[i] : NULL;
}
_Atomic uint64_t g_nvn_vp_gen;   // bumped per mapping request (also read inline from nvn_mtl.m)
#define g_vp_gen g_nvn_vp_gen
// Physical pages that have backed a sparse mapping. Retain them across unmaps,
// since submitted work can still use the old Metal buffer. Grow dynamically so
// titles with hundreds of sparse mapping runs do not fall back to the
// conservative overflow rule on every ordinary CPU buffer read.
typedef struct { uint64_t lo, hi; } vp_backing_span;
static vp_backing_span *g_vp_backing;
static int g_vp_backing_n, g_vp_backing_cap;
static void vpool_note_backing(uint64_t lo, uint64_t hi) {   // caller holds g_vp_mu
    if (g_vp_backing_n < 0 || lo >= hi) return;
    int first = 0, hi_i = g_vp_backing_n;
    while (first < hi_i) {
        int mid = first + (hi_i - first) / 2;
        if (g_vp_backing[mid].hi < lo) first = mid + 1;
        else hi_i = mid;
    }
    int end = first;
    while (end < g_vp_backing_n && g_vp_backing[end].lo <= hi) end++;
    if (first < end) {
        if (g_vp_backing[first].lo < lo) lo = g_vp_backing[first].lo;
        if (g_vp_backing[end - 1].hi > hi) hi = g_vp_backing[end - 1].hi;
    } else if (g_vp_backing_n == g_vp_backing_cap) {
        int ncap = g_vp_backing_cap ? g_vp_backing_cap * 2 : 256;
        vp_backing_span *nb = realloc(g_vp_backing, (size_t)ncap * sizeof *nb);
        if (!nb) { g_vp_backing_n = -1; return; }
        g_vp_backing = nb;
        g_vp_backing_cap = ncap;
    }
    memmove(g_vp_backing + first + 1, g_vp_backing + end, (size_t)(g_vp_backing_n - end) * sizeof *g_vp_backing);
    g_vp_backing[first] = (vp_backing_span){lo, hi};
    g_vp_backing_n += 1 - (end - first);
}
// Every mapping request's host range [lo, hi), by its generation: the replay turns the requests since its last look into notes for the textures they overlap (nvn_sparse_notes)
enum { VNOTE_N = 8192 };
static struct { uint64_t gen, lo, hi; } g_vnote[VNOTE_N];   // under g_vp_mu
// Shadowed sparse copy writes' host virtual ranges [lo, hi) (vshadow_written -> nvn_sparse_shadow_notes)
static _Atomic uint64_t g_vsh_gen;
static struct { uint64_t gen, lo, hi; } g_vsh_note[VNOTE_N];   // under g_vp_mu
static struct vpool *vpool_of(const pool_t *o) { return o->vp; }
// An address in the pool's own range has left the host before its first mapping: an object keeps it (a texture's or event's storage, command memory) or the game was given it (a buffer
// or texture address, a map). The range then stays, so the first mapping makes the pool sparse rather than giving the range back for an alias (MapVirtual)
static void vpool_taken(const pool_t *o) {
    if (!o || !o->vp || o->vmode != 0) return;
    os_unfair_lock_lock(&g_vp_mu); if (o->vp && o->vmode == 0) o->vp->taken = 1; os_unfair_lock_unlock(&g_vp_mu);
}
enum { VRUN_SEG_SHIFT = 22, VRUN_SEG = 1u << VRUN_SEG_SHIFT };   // 4 MiB (= 2 x 2 MiB DMSH_GMEM_HINT_SHIFT): bounds sparse run replacement, dead-predecessor retention, and residency-set churn
static uint8_t *vpool_reserve(pool_t *o) {   // → the reserved range, or NULL
    if (!(o->flags & 0x200)) return NULL;
#if TARGET_OS_IPHONE   // 1 GB: Monster Hunter Rise's buffers stay under 0x20100000 through its opening, its textures (32 GB in) are read through the page table, and 4 GB guest + 1 GB stays near the 5 GB proven on a phone
    uint64_t len = o->size < (1ull << 30) ? o->size : 1ull << 30;
#else
    uint64_t len = o->size < (64ull << 30) ? o->size : 64ull << 30;
#endif
    len = (len + (uint64_t)getpagesize() - 1) & ~((uint64_t)getpagesize() - 1);
    void *a = MAP_FAILED;
    if (len >= VRUN_SEG) {   // Align reservation to VRUN_SEG so 4 MiB-aligned MapVirtual requests land on one segment and every boundary aligns to 2 MiB gmem_map hints
        void *raw = mmap(NULL, len + VRUN_SEG, PROT_NONE, MAP_ANON | MAP_PRIVATE, -1, 0);
        if (raw != MAP_FAILED) {
            uintptr_t r = (uintptr_t)raw, al = (r + VRUN_SEG - 1) & ~((uintptr_t)VRUN_SEG - 1);
            if (al > r) munmap((void *)r, (size_t)(al - r));
            uintptr_t tail = (r + len + VRUN_SEG) - (al + len);
            if (tail) munmap((void *)(al + len), (size_t)tail);
            a = (void *)al;
        }
    }
    if (a == MAP_FAILED) a = mmap(NULL, len, PROT_NONE, MAP_ANON | MAP_PRIVATE, -1, 0);
    if (a == MAP_FAILED) { LOG("[RED] virtual pool %p: cannot reserve %#llx bytes of address space (errno %d)", (const void *)o, (unsigned long long)len, errno); return NULL; }
    struct vpool *v = calloc(1, sizeof *v);
    if (!v || !(v->pt = calloc((o->size + (2u << 20) - 1) >> 21, sizeof *v->pt))) die("sparse pool allocation failed");
    v->pool = o; v->base = a; v->len = len; v->size = o->size;
    os_unfair_lock_lock(&g_vp_mu);
    if (g_nvp == g_cvp && !(g_vp = realloc(g_vp, (g_cvp = g_cvp ? 2 * g_cvp : 64) * sizeof *g_vp))) die("sparse pool table allocation failed");
    int ins = vpool_first_ending_after((uint64_t)(uintptr_t)v->base);
    memmove(g_vp + ins + 1, g_vp + ins, (size_t)(g_nvp - ins) * sizeof *g_vp);
    g_vp[ins] = v; g_nvp++; o->vp = v;
    if (v->size > v->len) g_nvp_oversized++;
    vpool_bbox_update_locked();
    atomic_fetch_add_explicit(&g_vp_overlap_gen, 1, memory_order_release);
    atomic_store_explicit(&g_nvp_count, g_nvp, memory_order_release);
    o->vmode = o->size > DM_GAME_APP_POOL ? 2 : 0;
    os_unfair_lock_unlock(&g_vp_mu);
    if (o->vmode == 2) LOG("[nvn] virtual pool %p (%#llx bytes, flags %#x): sparse, own address range %p+%#llx, physical pages are remapped into it", (const void *)o, (unsigned long long)o->size, o->flags, a, (unsigned long long)len);
    return a;
}
static void vshadow_free(struct vshadow *e);
static _Atomic uint64_t g_sh_bytes;
static _Atomic uint64_t g_sh_snap_bytes;
static _Atomic uint64_t g_sh_snap_gen = 1;
static _Atomic uint64_t g_sh_cur_fence, g_sh_cur_sub;
static void vpool_drop(pool_t *o) {   // caller holds g_vp_mu
    struct vpool *v = o->vp; if (!v) return;
    for (int k = 0; k < v->nrun; k++) mtl_pool_del(v->base + v->run[k].lo);
    if (v->alias_reg) { mtl_sparse_alias_delta(-1); v->alias_reg = 0; }
    mtl_vbuf_drop_range(v->base, v->len);
    mtl_pool_unaddress(v->base, v->len);
    atomic_fetch_add_explicit(&g_unaddr_gen, 1, memory_order_relaxed);
    munmap(v->base, v->len);
    for (uint64_t l = 0; l < (v->size + (2u << 20) - 1) >> 21; l++) free(v->pt[l]);
    int idx = vpool_first_ending_after((uint64_t)(uintptr_t)v->base);
    if (idx < g_nvp && g_vp[idx] == v) {
        memmove(g_vp + idx, g_vp + idx + 1, (size_t)(g_nvp - 1 - idx) * sizeof *g_vp);
        g_nvp--;
    } else {
        for (int i = 0; i < g_nvp; i++) if (g_vp[i] == v) { memmove(g_vp + i, g_vp + i + 1, (size_t)(g_nvp - 1 - i) * sizeof *g_vp); g_nvp--; break; }
    }
    if (v->size > v->len && g_nvp_oversized > 0) g_nvp_oversized--;
    vpool_bbox_update_locked();
    atomic_fetch_add_explicit(&g_vp_overlap_gen, 1, memory_order_release);
    atomic_store_explicit(&g_nvp_count, g_nvp, memory_order_release);
    for (size_t k = 0; k < v->nsh; k++) { atomic_fetch_sub(&g_sh_bytes, v->sh[k].size); vshadow_free(&v->sh[k]); }
    if (v->nsh) atomic_fetch_add_explicit(&g_sh_snap_gen, 1, memory_order_release);
    free(v->pt); free(v->maps); free(v->log); free(v->run); free(v->sh); free(v); o->vp = NULL;
}
static void vunmap_run(int all); static int g_nvun;   // the deferred unmaps (below)
// Pool finalize: the reservation goes (munmap) with its runs' buffers. The GPU finishes the work submitted so far first: the buffers' deferred release keeps them alive for that
// work, but not the pages under them, and inaccessible pages under a buffer still in submitted work or in the residency set are a GPU page fault (see vunmap_defer)
static void vpool_release(pool_t *o) { if (o->vp && o->vp->nrun) mtl_finish(); os_unfair_lock_lock(&g_vp_mu); if (g_nvun) vunmap_run(0); vpool_drop(o); os_unfair_lock_unlock(&g_vp_mu); }
// Mapped runs of a sparse pool: [lo, hi) sorted, disjoint, each lying inside one absolute VRUN_SEG (4 MiB) bucket so adjacent mappings or unmaps replace only the touched segment(s)
// rather than churning a gigabyte-scale run buffer in g_res and leaving multi-hundred-MB predecessors in the deferred-release queue (GitHub issue #3940). Adjacent runs inside the same
// 4 MiB bucket still merge, and every bucket boundary aligns with the 2 MiB gmem_map hint chunk so raw global memory keeps O(1) hint hits. Cross-segment direct lookups resolve via
// REACH_SPAN in nvn_mtl.m. Caller holds g_vp_mu. The runs' pools change in one step (mtl_pool_replace): an address that stays mapped must stay in a pool
static uint64_t vrun_seg_of(uintptr_t vbase, uint64_t off) { return ((uint64_t)vbase + off) >> VRUN_SEG_SHIFT; }
static void vrun_set(struct vpool *v, uint64_t lo, uint64_t hi, int mapped) {
    if (lo >= hi) return;
    uintptr_t vbase = (uintptr_t)v->base;
    uint64_t s0 = vrun_seg_of(vbase, lo), s1 = vrun_seg_of(vbase, hi - 1);
    size_t nseg = mapped ? (size_t)(s1 - s0 + 1) : 2;
    struct vrun *nl = malloc(((size_t)v->nrun + nseg + 2) * sizeof *nl);
    const void **del = malloc(((size_t)v->nrun + 1) * sizeof *del);
    const void **add = malloc((nseg + 2) * sizeof *add);
    uint64_t *asz = malloc((nseg + 2) * sizeof *asz);
    if (!nl || !del || !add || !asz) die("sparse pool run list allocation failed");
    int nn = 0, nd = 0, na = 0;
    if (!mapped) {
        for (int k = 0; k < v->nrun; k++) {
            uint64_t a = v->run[k].lo, b = v->run[k].hi;
            if (b <= lo || a >= hi) { nl[nn++] = (struct vrun){a, b}; continue; }
            del[nd++] = v->base + a;
            if (a < lo) { nl[nn++] = (struct vrun){a, lo}; add[na] = v->base + a; asz[na++] = lo - a; }
            if (b > hi) { nl[nn++] = (struct vrun){hi, b}; add[na] = v->base + hi; asz[na++] = b - hi; }
        }
        mtl_vbuf_drop_range(v->base + lo, hi - lo);
    } else {
        int k = 0;
        for (uint64_t s = s0; s <= s1; s++) {
            uint64_t slo = (s << VRUN_SEG_SHIFT) > (uint64_t)vbase ? (s << VRUN_SEG_SHIFT) - (uint64_t)vbase : 0;
            uint64_t shi = ((s + 1) << VRUN_SEG_SHIFT) - (uint64_t)vbase;
            uint64_t clo = lo > slo ? lo : slo, chi = hi < shi ? hi : shi;
            uint64_t mlo = clo, mhi = chi;
            while (k < v->nrun) {
                uint64_t a = v->run[k].lo, b = v->run[k].hi;
                uint64_t sa = vrun_seg_of(vbase, a);
                if (sa > s || (sa == s && a > chi)) break;
                if (sa < s || b < clo) { nl[nn++] = (struct vrun){a, b}; k++; continue; }
                del[nd++] = v->base + a;
                if (a < mlo) mlo = a;
                if (b > mhi) mhi = b;
                k++;
            }
            nl[nn++] = (struct vrun){mlo, mhi};
            add[na] = v->base + mlo;
            asz[na++] = mhi - mlo;
        }
        while (k < v->nrun) nl[nn++] = v->run[k++];
    }
    if (nd || na) mtl_pool_replace(del, nd, add, asz, na);
    if (nn && !v->alias_reg) { mtl_sparse_alias_delta(1); v->alias_reg = 1; }
    free(del); free(add); free(asz);
    if (nn > v->nrun && nn >= 1024 && !(nn & (nn - 1))) LOG("[nvn] virtual pool %p: %d separate mapped runs", (const void *)v->pool, nn);
    free(v->run); v->run = nl; v->nrun = nn;
}
// Page table of a sparse pool (see above). Caller holds g_vp_mu
static const vpte *vpt_get(const struct vpool *v, uint64_t o) { const vpte *l = v->pt[o >> 21]; return l ? &l[(o >> 12) & (VPT_LEAF - 1)] : NULL; }
static const uint8_t *vpte_mem(const struct vpool *v, const vpte *e, uint64_t o) { return !e || !e->phys ? NULL : e->shadow ? v->base + (o & ~0xFFFull) : e->phys; }
static void vshadow_written(struct vpool *v, uint64_t lo, uint64_t hi) {   // the shadow copy changed over [lo, hi): textures over it upload again (nvn_sparse_since)
    nvn_dirty_touch(); nvn_dirty_note_sparse_write(); uint64_t st = nvn_dirty_now();
    uint64_t vlo = lo & ~0xFFFull, vhi = hi < v->size ? hi : v->size;
    if (vhi > vlo) {
        uint64_t gen = atomic_fetch_add(&g_vsh_gen, 1) + 1;
        g_vsh_note[gen % VNOTE_N].gen = gen;
        g_vsh_note[gen % VNOTE_N].lo = (uint64_t)(uintptr_t)v->base + vlo;
        g_vsh_note[gen % VNOTE_N].hi = (uint64_t)(uintptr_t)v->base + vhi;
    }
    for (uint64_t o = vlo; o < vhi; o += 0x1000) { vpte *e = (vpte *)vpt_get(v, o); if (e && e->shadow) e->wst = st; }
}
// For the address notes (nvn_mtl.m dm_gfx_addr_note, DM_CTL "addr", the crash dump): the sparse pool an address is in, whether its page is mapped, and the mapped run holding it.
// Takes g_vp_mu only if it is free (the crash dump may run with it held)
void nvn_vpool_note(uint64_t a, char *note, size_t n) {
    if (!n) return; note[0] = 0;
    if (!os_unfair_lock_trylock(&g_vp_mu)) { snprintf(note, n, " (sparse pools busy)"); return; }
    const struct vpool *v = vpool_find_locked(a);
    if (v) { uint64_t b = (uint64_t)(uintptr_t)v->base;
        const vpte *e = vpt_get(v, a - b); int run = -1;
        for (int r = 0; r < v->nrun; r++) if (a - b >= v->run[r].lo && a - b < v->run[r].hi) { run = r; break; }
        if (e && e->phys)
            snprintf(note, n, " sparse pool %p (+%#llx of %#llx reserved, %d runs): page mapped from physical %#llx%s, %s", (void *)v->pool, (unsigned long long)(a - b), (unsigned long long)v->len, v->nrun,
                     (unsigned long long)(uintptr_t)(e->phys + ((a - b) & 0xfff)), e->shadow ? " (shadow copy)" : "", run >= 0 ? "in a mapped run" : "in no run");
        else
            snprintf(note, n, " sparse pool %p (+%#llx of %#llx reserved, %d runs): page not mapped%s, %s", (void *)v->pool, (unsigned long long)(a - b), (unsigned long long)v->len, v->nrun,
                     e && e->shadow ? " (shadow copy)" : "", run >= 0 ? "in a mapped run" : "in no run"); }
    os_unfair_lock_unlock(&g_vp_mu);
}
// An address in a sparse pool's reservation whose page nothing is mapped to: the GPU reads such a page as 0 and drops stores to it (a buffer bound there is the zero buffer, nvn_mtl.m)
int nvn_vpool_unmapped(uint64_t a) {
    if (!atomic_load_explicit(&g_nvp_count, memory_order_acquire)) return 0;
    if (a < UINT64_MAX && vpool_outside_bbox(a, a + 1)) return 0;
    int r = 0; os_unfair_lock_lock(&g_vp_mu);
    if (!g_nvp_oversized) {
        const struct vpool *v = vpool_find_locked(a);
        if (v) { uint64_t b = (uint64_t)(uintptr_t)v->base; if (a - b < v->size) { const vpte *e = vpt_get(v, a - b); r = !e || !e->phys; } }
    } else {
        for (int i = 0; i < g_nvp; i++) { const struct vpool *v = g_vp[i]; uint64_t b = (uint64_t)(uintptr_t)v->base;
            if (a < b || a - b >= v->size) continue;
            const vpte *e = vpt_get(v, a - b); r = !e || !e->phys; break; }
    }
    os_unfair_lock_unlock(&g_vp_mu); return r;
}
static size_t vmap_first(const struct vpool *v, uint64_t off) {   // first interval with vend > off
    size_t lo = 0, hi = v->nmaps;
    while (lo < hi) { size_t mid = lo + ((hi - lo) >> 1); if (v->maps[mid].vend <= off) lo = mid + 1; else hi = mid; }
    return lo;
}
static void vmap_set(struct vpool *v, uint64_t lo, uint64_t size, const uint8_t *phys) {   // caller holds g_vp_mu
    if (!size) return;
    uint64_t hi = lo + size;
    size_t first = vmap_first(v, lo), end = first;
    while (end < v->nmaps && v->maps[end].voff < hi) end++;
    if (!phys && first == end) return;
    struct vmap ins[3]; int nins = 0;
    if (first < end && v->maps[first].voff < lo)
        ins[nins++] = (struct vmap){v->maps[first].voff, lo, v->maps[first].phys};
    if (phys) {
        uint64_t p = (uint64_t)(uintptr_t)phys;
        if (nins && ins[nins - 1].vend == lo && ins[nins - 1].phys + (ins[nins - 1].vend - ins[nins - 1].voff) == p)
            ins[nins - 1].vend = hi;
        else ins[nins++] = (struct vmap){lo, hi, p};
    }
    if (first < end && v->maps[end - 1].vend > hi) {
        uint64_t rp = v->maps[end - 1].phys + (hi - v->maps[end - 1].voff);
        if (nins && ins[nins - 1].vend == hi && ins[nins - 1].phys + (ins[nins - 1].vend - ins[nins - 1].voff) == rp)
            ins[nins - 1].vend = v->maps[end - 1].vend;
        else ins[nins++] = (struct vmap){hi, v->maps[end - 1].vend, rp};
    }
    if (first > 0 && nins && v->maps[first - 1].vend == ins[0].voff && v->maps[first - 1].phys + (v->maps[first - 1].vend - v->maps[first - 1].voff) == ins[0].phys) {
        ins[0].voff = v->maps[first - 1].voff; ins[0].phys = v->maps[first - 1].phys; first--;
    }
    if (end < v->nmaps && nins && ins[nins - 1].vend == v->maps[end].voff && ins[nins - 1].phys + (ins[nins - 1].vend - ins[nins - 1].voff) == v->maps[end].phys) {
        ins[nins - 1].vend = v->maps[end].vend; end++;
    }
    size_t old_n = end - first, new_n = v->nmaps - old_n + (size_t)nins;
    if (new_n > v->cmaps) v->maps = grow_pool_table(v->maps, &v->cmaps, sizeof *v->maps, 64, "sparse pool map table");
    if ((size_t)nins != old_n && end < v->nmaps)
        memmove(v->maps + first + (size_t)nins, v->maps + end, (v->nmaps - end) * sizeof *v->maps);
    for (int k = 0; k < nins; k++) v->maps[first + (size_t)k] = ins[k];
    v->nmaps = new_n;
}
static void vpt_set(struct vpool *v, uint64_t voff, uint64_t size, const uint8_t *phys) {
    if (phys) vpool_note_backing((uint64_t)(uintptr_t)phys, (uint64_t)(uintptr_t)phys + size);
    vmap_set(v, voff, size, phys);
    uint64_t gen = atomic_fetch_add(&g_vp_gen, 1) + 1;
    v->map_gen = gen;
    atomic_fetch_add_explicit(&g_vp_overlap_gen, 1, memory_order_release);
    if (phys && voff + size > v->page_top) v->page_top = voff + size;
    g_vnote[gen % VNOTE_N].gen = gen; g_vnote[gen % VNOTE_N].lo = (uint64_t)(uintptr_t)v->base + voff; g_vnote[gen % VNOTE_N].hi = (uint64_t)(uintptr_t)v->base + voff + size;
    if (v->log) { v->log[atomic_load_explicit(&v->nlog, memory_order_relaxed) % VLOG_N] = (struct vlog_ent){voff, size}; atomic_fetch_add_explicit(&v->nlog, 1, memory_order_release); }
    for (uint64_t o = 0; o < size; o += 0x1000) {
        vpte **l = &v->pt[(voff + o) >> 21];
        if (!*l && !phys) continue;   // never mapped: stays unmapped
        if (!*l && !(*l = calloc(VPT_LEAF, sizeof **l))) die("sparse pool page table allocation failed");
        vpte *e = &(*l)[((voff + o) >> 12) & (VPT_LEAF - 1)]; *e = (vpte){phys ? phys + o : NULL, gen, phys ? 1u : e->live};
    }
}
// No page under a live buffer changes. A sparse run is a zero-copy buffer over the pages vm_remap put in its range, and the buffer keeps the pages it was made over, not
// the address: a run's buffer leaves the replay at once (vrun_set) but lives on in submitted work and the residency set until its deferred release, at the fence after the
// last commit. So an unmap keeps its pages until that fence has completed and only then makes them inaccessible (unless a newer request has mapped them since: the page
// table's generation moved on), and a mapping over pages mapped before waits for the GPU first (vpool_overwrites). Before, pages changed at once under live buffers: the GPU
// then read or wrote the old physical pages, which the game may have mapped elsewhere since (PRAGMATA: indirect dispatch counts read as another effect's floats, a hung
// GPU, and a render-command list overwritten under the game). After uncraftablexd's sparse safe mode (PR #1407). Caller holds g_vp_mu; the queue is worked through
// on later MapVirtual calls and at pool finalize
enum { VUNMAP_N = 4096 };
static struct { struct vpool *v; uint64_t off, len, gen, fence; } g_vun[VUNMAP_N];
static _Atomic uint64_t g_vp_kept, g_vp_waits, g_vp_released, g_vp_unmap_lost;
static void vunmap_defer(struct vpool *v, uint64_t off, uint64_t len) {
    if (g_nvun == VUNMAP_N) { atomic_fetch_add(&g_vp_unmap_lost, 1); return; }   // full: these pages stay kept (safe; a later mapping over them waits)
    g_vun[g_nvun++] = (typeof(g_vun[0])){v, off, len, atomic_load(&g_vp_gen), mtl_last_fence() + 1};
}
static void vunmap_run(int all) {   // caller holds g_vp_mu; all: the pool is going (the GPU has finished, see vpool_release)
    uint64_t done = mtl_completed_fence(), pg = (uint64_t)getpagesize();
    for (int i = 0; i < g_nvun; ) {
        if (!all && g_vun[i].fence > done) { i++; continue; }
        struct vpool *v = g_vun[i].v; uint64_t off = g_vun[i].off, len = g_vun[i].len, gen = g_vun[i].gen;
        int alive = 0; for (int k = 0; k < g_nvp && !alive; k++) alive = g_vp[k] == v;
        g_vun[i] = g_vun[--g_nvun];
        if (!alive) continue;
        for (uint64_t a = (off + pg - 1) & ~(pg - 1); a + pg <= off + len && a + pg <= v->len; a += pg) {   // whole host pages only, none mapped since
            int ok = 1; for (uint64_t q = 0; q < pg && ok; q += 0x1000) { const vpte *e = vpt_get(v, a + q); ok = !e || (!e->phys && e->gen <= gen); }
            if (!ok) continue;
            if (mmap(v->base + a, pg, PROT_NONE, MAP_ANON | MAP_PRIVATE | MAP_FIXED, -1, 0) == MAP_FAILED) continue;
            for (uint64_t q = 0; q < pg; q += 0x1000) { vpte *e = (vpte *)vpt_get(v, a + q); if (e) e->live = 0; }
            atomic_fetch_add(&g_vp_released, 1);
        }
    }
}
// Per-run shadow copies for misaligned sparse mappings (4 KB Switch physical source under a 16 KB host page, e.g. Immortals Fenyx Rising).
// Where the virtual range [v->base + voff, +size) is host-page aligned but ph->mem + poff is only 4 KB aligned, Apple Silicon's 16 KB MMU cannot vm_remap it directly.
// Each such request gets anonymous memory in the reservation over its own range and joins the normal run table (vrun_set; resource_vis includes MTL4VisibilityOptionResourceAlias
// for sparse pools so replaced run buffers stay ordered on Metal 4). Unmaps go through normal vrun_set + vunmap_defer, freeing pages and returning zeros.
// Coherence: CPU writes to physical pages are dirty-tracked and synced at submission replay start (nvn_shadow_sync); GPU writes back into physical memory use a zero-copy RW vm_remap
// alias (0 SIGSEGV writeback faults, guest PROT_READ stays intact) and lazily allocate per-host-page snapshots only on GPU-written pages so concurrent CPU/GPU writes in the same host
// page never clobber each other while static assets use 0 snapshot RAM. Caller holds g_vp_mu unless noted.
static uint8_t *vshadow_phys_alias(const uint8_t *src, uint64_t size, uint8_t **base_out, uint64_t *len_out) {
    uint64_t pg = (uint64_t)getpagesize();
    uintptr_t lo = (uintptr_t)src & ~(uintptr_t)(pg - 1), hi = ((uintptr_t)src + size + pg - 1) & ~(uintptr_t)(pg - 1);
    vm_address_t to = 0; vm_prot_t cur, max;
    if (vm_remap(mach_task_self(), &to, hi - lo, 0, VM_FLAGS_ANYWHERE, mach_task_self(), (vm_address_t)lo, FALSE, &cur, &max, VM_INHERIT_NONE) != KERN_SUCCESS) {
        *base_out = NULL; *len_out = 0; return (uint8_t *)src;
    }
    mprotect((void *)to, hi - lo, PROT_READ | PROT_WRITE);
    *base_out = (uint8_t *)to; *len_out = hi - lo;
    return (uint8_t *)to + ((uintptr_t)src - lo);
}
static uint32_t vshadow_npages(const uint8_t *src, uint64_t size) {
    uint64_t pg = (uint64_t)getpagesize();
    uintptr_t lo = (uintptr_t)src & ~(uintptr_t)(pg - 1), hi = ((uintptr_t)src + size + pg - 1) & ~(uintptr_t)(pg - 1);
    return (uint32_t)((hi - lo) / pg);
}
static _Atomic uint32_t g_sh_untracked, g_sh_map_check;
static void vshadow_snap_drop(struct vshadow *e, uint64_t pg) {   // caller holds g_vp_mu
    if (!e->snap) return;
    uint64_t bytes = (uint64_t)e->np * sizeof *e->snap + (uint64_t)e->snap_n * pg;
    for (uint32_t p = 0; p < e->np; p++) free(e->snap[p]);
    free(e->snap); e->snap = NULL; e->snap_n = 0; e->snap_fence = 0; e->snap_sub = 0;
    atomic_fetch_sub_explicit(&g_sh_snap_bytes, bytes, memory_order_relaxed);
    atomic_fetch_add_explicit(&g_sh_snap_gen, 1, memory_order_release);
    atomic_fetch_add_explicit(&g_vp_overlap_gen, 1, memory_order_release);
}
static void vshadow_free(struct vshadow *e) {
    if (e->untracked) { atomic_fetch_sub(&g_sh_untracked, 1); e->untracked = 0; }
    if (e->map_check) { atomic_fetch_sub_explicit(&g_sh_map_check, 1, memory_order_release); e->map_check = 0; }
    vshadow_snap_drop(e, (uint64_t)getpagesize());
    if (e->alias_base) { munmap(e->alias_base, e->alias_len); e->alias_base = NULL; e->alias_len = 0; }
}
static struct vshadow vshadow_slice(const struct vshadow *orig, uint64_t voff, uint64_t size) {
    uint64_t pg = (uint64_t)getpagesize();
    const uint8_t *src = orig->src + (voff - orig->voff);
    uint8_t *abase = NULL; uint64_t alen = 0;
    uint8_t *alias = vshadow_phys_alias(src, size, &abase, &alen);
    uint32_t np = vshadow_npages(src, size), snap_n = 0;
    uint8_t **snap = NULL;
    if (orig->snap) {
        uintptr_t obase = (uintptr_t)orig->src & ~(uintptr_t)(pg - 1), nbase = (uintptr_t)src & ~(uintptr_t)(pg - 1);
        for (uint32_t p = 0; p < np; p++) {
            uint32_t op = (uint32_t)((nbase + (uintptr_t)p * pg - obase) / pg);
            if (op < orig->np && orig->snap[op]) {
                if (!snap && !(snap = calloc(np, sizeof *snap))) die("sparse pool shadow snapshot table allocation failed");
                if (!(snap[p] = malloc(pg))) die("sparse pool shadow snapshot page allocation failed");
                memcpy(snap[p], orig->snap[op], pg);
                snap_n++;
            }
        }
        if (snap) atomic_fetch_add_explicit(&g_sh_snap_bytes, (uint64_t)np * sizeof *snap + (uint64_t)snap_n * pg, memory_order_relaxed);
    }
    if (orig->untracked) atomic_fetch_add(&g_sh_untracked, 1);
    if (orig->map_check) atomic_fetch_add_explicit(&g_sh_map_check, 1, memory_order_release);
    return (struct vshadow){voff, size, src, orig->span, abase, alias, alen, orig->stamp, snap, np, snap_n, snap ? orig->snap_fence : 0, snap ? orig->snap_sub : 0, orig->map_done, orig->map_active, orig->untracked, orig->map_check};
}
// Shadows are disjoint and sorted by virtual offset. Start at the first one
// ending past lo so a small GPU write need not scan the whole pool.
static size_t vshadow_first(const struct vpool *v, uint64_t lo) {
    size_t first = 0, last = v->nsh;
    while (first < last) {
        size_t mid = first + (last - first) / 2;
        const struct vshadow *e = &v->sh[mid];
        if (e->voff + e->size <= lo) first = mid + 1;
        else last = mid;
    }
    return first;
}
static void vshadow_room(struct vpool *v) {
    if (v->nsh == v->csh) v->sh = grow_pool_table(v->sh, &v->csh, sizeof *v->sh, 64, "sparse pool copy");
}
static void vshadow_add(struct vpool *v, struct vshadow entry) {
    size_t at = vshadow_first(v, entry.voff);
    vshadow_room(v);
    memmove(v->sh + at + 1, v->sh + at, (v->nsh - at) * sizeof *v->sh);
    v->sh[at] = entry;
    v->nsh++;
    atomic_fetch_add_explicit(&g_vp_overlap_gen, 1, memory_order_release);
}
static void vshadow_cut(struct vpool *v, uint64_t lo, uint64_t hi) {   // drop or trim shadow entries overlapping [lo, hi)
    if (lo >= hi) return;
    size_t first = vshadow_first(v, lo);
    if (first == v->nsh || v->sh[first].voff >= hi) return;
    size_t end = vshadow_first(v, hi);
    if (end < v->nsh && v->sh[end].voff < hi) end++;

    // Only the first and last overlaps can leave a piece outside the cut.
    const struct vshadow *head = &v->sh[first], *tail = &v->sh[end - 1];
    uint64_t tail_end = tail->voff + tail->size;
    int keep_head = head->voff < lo, keep_tail = tail_end > hi;
    struct vshadow left = {0}, right = {0};
    if (keep_head) left = vshadow_slice(head, head->voff, lo - head->voff);
    if (keep_tail) right = vshadow_slice(tail, hi, tail_end - hi);

    uint64_t removed = 0;
    for (size_t i = first; i < end; i++) {
        removed += v->sh[i].size;
        vshadow_free(&v->sh[i]);
    }
    size_t np = keep_head + keep_tail;
    if (np > end - first) vshadow_room(v);
    memmove(v->sh + first + np, v->sh + end, (v->nsh - end) * sizeof *v->sh);
    if (keep_head) v->sh[first] = left;
    if (keep_tail) v->sh[first + keep_head] = right;
    v->nsh = v->nsh - (end - first) + np;
    atomic_fetch_sub(&g_sh_bytes, removed - left.size - right.size);
    atomic_fetch_add_explicit(&g_sh_snap_gen, 1, memory_order_release);
    atomic_fetch_add_explicit(&g_vp_overlap_gen, 1, memory_order_release);
}
static void vshadow_drop_phys(const uint8_t *mem, uint64_t size) {   // physical pool Finalize: release any shadow entries still pointing into [mem, mem + size)
    if (!atomic_load_explicit(&g_sh_bytes, memory_order_relaxed) || !size) return;
    uintptr_t plo = (uintptr_t)mem, phi = plo + size;
    int dropped = 0;
    os_unfair_lock_lock(&g_vp_mu);
    for (int i = 0; i < g_nvp; i++) { struct vpool *v = g_vp[i];
        size_t kept = 0;
        for (size_t k = 0; k < v->nsh; k++) { struct vshadow e = v->sh[k];
            if ((uintptr_t)e.src + e.size <= plo || (uintptr_t)e.src >= phi) { v->sh[kept++] = e; continue; }
            atomic_fetch_sub(&g_sh_bytes, e.size);
            for (uint64_t o = 0; o < e.size; o += 0x1000) { vpte *pt = (vpte *)vpt_get(v, e.voff + o); if (pt) pt->shadow = 0; }
            vshadow_free(&e); dropped = 1;
        }
        v->nsh = kept;
    }
    if (dropped) {
        atomic_fetch_add_explicit(&g_sh_snap_gen, 1, memory_order_release);
        atomic_fetch_add_explicit(&g_vp_overlap_gen, 1, memory_order_release);
    }
    os_unfair_lock_unlock(&g_vp_mu);
}
static _Atomic uint64_t g_sh_sync, g_sh_wb;
static int vshadow_covers(const struct vpool *v, uint64_t lo, uint64_t hi) {
    for (size_t i = vshadow_first(v, lo); lo < hi && i < v->nsh; i++) {
        const struct vshadow *e = &v->sh[i];
        if (e->voff > lo) return 0;
        lo = e->voff + e->size;
    }
    return lo >= hi;
}
static int vshadow_map(struct vpool *v, const map_req *r, const uint8_t *src) {   // → 1 when the request is now a per-run shadow copy
    uint64_t pg = (uint64_t)getpagesize(); uint8_t *to = v->base + r->voff;
    if ((uint64_t)r->voff + r->size > v->len || (((uintptr_t)to | r->size) & (pg - 1))) return 0;
    // MapVirtual waits for outstanding users before overwriting these pages.
    // If shadows already cover the span, the host pages and their Metal buffer
    // still describe the same virtual range. Replace the bytes and source only.
    const int reuse = vshadow_covers(v, (uint64_t)r->voff, (uint64_t)r->voff + r->size);
    if (!reuse && mmap(to, r->size, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE | MAP_FIXED, -1, 0) == MAP_FAILED) {
        LOG("[RED] virtual pool %p: cannot make %#llx+%#llx a shadow copy (errno %d)", (const void *)v->pool, (unsigned long long)r->voff, (unsigned long long)r->size, errno); return 0;
    }
    vpt_set(v, (uint64_t)r->voff, r->size, src);
    if (v->nsh) vshadow_cut(v, (uint64_t)r->voff, (uint64_t)r->voff + r->size);
    uint64_t done_before = mtl_completed_fence();
    uint64_t stamp = nvn_dirty_now(); nvn_dirty_protect_shadow(src, r->size);
    const void *span = nvn_dirty_span(src, r->size);
    uint8_t untracked = !span && !nvn_dirty_tracked(src, r->size);
    if (untracked) atomic_fetch_add(&g_sh_untracked, 1);
    memcpy(to, src, r->size);
    uint64_t active_after = mtl_active_fence();
    uint8_t map_check = done_before < active_after ? 1 : 0;
    if (map_check) atomic_fetch_add_explicit(&g_sh_map_check, 1, memory_order_release);
    uint8_t *abase = NULL; uint64_t alen = 0;
    uint8_t *alias = vshadow_phys_alias(src, r->size, &abase, &alen);
    vshadow_add(v, (struct vshadow){(uint64_t)r->voff, r->size, src, span, abase, alias, alen, stamp, NULL, vshadow_npages(src, r->size), 0, 0, 0, done_before, active_after, untracked, map_check});
    atomic_fetch_add_explicit(&g_sh_snap_gen, 1, memory_order_release);
    for (uint64_t o = 0; o < r->size; o += 0x1000) { vpte *e = (vpte *)vpt_get(v, (uint64_t)r->voff + o); if (e) e->shadow = 1; }
    vshadow_written(v, (uint64_t)r->voff, (uint64_t)r->voff + r->size);
    if (!reuse) vrun_set(v, (uint64_t)r->voff, (uint64_t)r->voff + r->size, 1);
    uint64_t end = (uint64_t)r->voff + r->size;
    if (end > v->top) v->top = end;
    uint64_t tot = atomic_fetch_add(&g_sh_bytes, r->size) + r->size;
    if ((tot >> 26) != ((tot - r->size) >> 26) || tot == r->size)
        LOG("[nvn] virtual pool %p: misaligned physical mapping (%#llx+%#llx from %p) kept as a per-run shadow copy (%llu MB live, %d runs)",
            (const void *)v->pool, (unsigned long long)r->voff, (unsigned long long)r->size, (const void *)src, (unsigned long long)(tot >> 20), v->nrun);
    return 1;
}
void nvn_shadow_sub_begin(uint64_t fence, uint64_t sub) {
    atomic_store_explicit(&g_sh_cur_fence, fence, memory_order_relaxed);
    atomic_store_explicit(&g_sh_cur_sub, sub, memory_order_relaxed);
}
void nvn_shadow_sub_end(void) { atomic_store_explicit(&g_sh_cur_fence, 0, memory_order_relaxed); }
uint64_t nvn_shadow_gen(void) { return atomic_load_explicit(&g_sh_snap_gen, memory_order_acquire); }
int nvn_shadow_active(void) { return atomic_load_explicit(&g_sh_bytes, memory_order_relaxed) != 0; }
void nvn_shadow_stats(uint64_t *shadow_bytes, uint64_t *snap_bytes) {
    if (shadow_bytes) *shadow_bytes = atomic_load_explicit(&g_sh_bytes, memory_order_relaxed);
    if (snap_bytes) *snap_bytes = atomic_load_explicit(&g_sh_snap_bytes, memory_order_relaxed);
}
static void vshadow_arm_entry(const struct vpool *v, struct vshadow *e, uint64_t s0, uint64_t s1) {   // caller holds g_vp_mu: lazily snapshot GPU-written host pages from v->base
    uint64_t f = atomic_load_explicit(&g_sh_cur_fence, memory_order_relaxed);
    uint64_t sub = atomic_load_explicit(&g_sh_cur_sub, memory_order_relaxed);
    if (f) {
        if (f > e->snap_fence) e->snap_fence = f;
        if (sub > e->snap_sub) e->snap_sub = sub;
    } else {
        e->snap_fence = UINT64_MAX;
    }
    if (e->snap_n == e->np) return;   // O(1): every host page of this shadow is already armed
    uint64_t pg = (uint64_t)getpagesize();
    uintptr_t sbase = (uintptr_t)e->src & ~(uintptr_t)(pg - 1);
    uint32_t p0 = (uint32_t)(((uintptr_t)e->src + (s0 - e->voff) - sbase) / pg);
    uint32_t p1 = (uint32_t)(((uintptr_t)e->src + (s1 - 1 - e->voff) - sbase) / pg);
    if (!e->snap) {
        if (!(e->snap = calloc(e->np, sizeof *e->snap))) die("sparse pool shadow snapshot table allocation failed");
        atomic_fetch_add_explicit(&g_sh_snap_bytes, (uint64_t)e->np * sizeof *e->snap, memory_order_relaxed);
    }
    for (uint32_t p = p0; p <= p1 && p < e->np; p++) {
        if (e->snap[p]) continue;
        if (!(e->snap[p] = malloc(pg))) die("sparse pool shadow snapshot page allocation failed");
        e->snap_n++;
        atomic_fetch_add_explicit(&g_sh_snap_bytes, pg, memory_order_relaxed);
        uintptr_t plo = sbase + (uintptr_t)p * pg, phi = plo + pg;
        memcpy(e->snap[p], e->alias_base ? e->alias_base + (size_t)p * pg : (const uint8_t *)plo, pg);
        uintptr_t ov0 = plo > (uintptr_t)e->src ? plo : (uintptr_t)e->src;
        uintptr_t ov1 = phi < (uintptr_t)e->src + e->size ? phi : (uintptr_t)e->src + e->size;
        if (ov0 < ov1) memcpy(e->snap[p] + (ov0 - plo), v->base + e->voff + (ov0 - (uintptr_t)e->src), ov1 - ov0);
    }
}
// Arm lazy snapshots for [a, a + n) when a GPU write or completion report targets a shadowed sparse page. → 1 if any shadowed page was hit.
int nvn_shadow_arm(uint64_t a, uint64_t n) {
    if (!atomic_load_explicit(&g_sh_bytes, memory_order_relaxed) || !n) return 0;
    uint64_t end = n > UINT64_MAX - a ? UINT64_MAX : a + n;
    int hit = 0; os_unfair_lock_lock(&g_vp_mu);
    for (int i = vpool_first_ending_after(a); i < g_nvp; i++) { struct vpool *v = g_vp[i]; uint64_t b = (uint64_t)(uintptr_t)v->base;
        if (b >= end) break;
        if (!v->nsh || a >= b + v->size) continue;
        uint64_t lo = a > b ? a - b : 0, hi = end - b < v->size ? end - b : v->size;
        for (size_t k = vshadow_first(v, lo); k < v->nsh && v->sh[k].voff < hi; k++) {
            struct vshadow *e = &v->sh[k];
            uint64_t s0 = lo > e->voff ? lo : e->voff, s1 = hi < e->voff + e->size ? hi : e->voff + e->size;
            vshadow_arm_entry(v, e, s0, s1); hit = 1;
        }
    }
    os_unfair_lock_unlock(&g_vp_mu); return hit;
}
// Batched arming for sorted disjoint raw-global-memory intervals: acquires g_vp_mu once and walks vpools in tandem.
// Only ranges with arm_flags[j] != 0 arm snapshots; cold ranges still report overlap (return 1) so completion inspects their GPU write log.
int nvn_shadow_arm_gml(const uint64_t *los, const uint64_t *his, const uint8_t *arm_flags, int nr) {
    if (!atomic_load_explicit(&g_sh_bytes, memory_order_relaxed) || nr <= 0) return 0;
    int hit = 0, r = 0;
    os_unfair_lock_lock(&g_vp_mu);
    for (int i = 0; i < g_nvp && r < nr; i++) {
        struct vpool *v = g_vp[i];
        if (!v->nsh) continue;
        uint64_t b = (uint64_t)(uintptr_t)v->base, ve = b + v->len;
        while (r < nr && his[r] <= b) r++;
        for (int j = r; j < nr && los[j] < ve; j++) {
            uint64_t lo = los[j] > b ? los[j] - b : 0;
            uint64_t hi = his[j] < ve ? his[j] - b : v->len;
            if (!arm_flags[j]) {
                size_t k = vshadow_first(v, lo);
                if (k < v->nsh && v->sh[k].voff < hi) hit = 1;
            } else {
                for (size_t k = vshadow_first(v, lo); k < v->nsh && v->sh[k].voff < hi; k++) {
                    struct vshadow *e = &v->sh[k];
                    uint64_t s0 = lo > e->voff ? lo : e->voff, s1 = hi < e->voff + e->size ? hi : e->voff + e->size;
                    vshadow_arm_entry(v, e, s0, s1); hit = 1;
                }
            }
            if (his[j] <= ve) r = j + 1;
        }
    }
    os_unfair_lock_unlock(&g_vp_mu);
    return hit;
}
// Reclaim per-page snapshots on shadow entries whose latest armed submission has completed (snap_fence <= done) and been idle for idle_subs submissions.
// After completion, wb_locked has published all GPU writes into physical memory (e->alias == e->src), so future CPU syncs can copy directly and future GPU writes re-arm on demand.
uint64_t nvn_shadow_trim(uint64_t done, uint64_t cur_sub, uint64_t idle_subs) {
    if (!atomic_load_explicit(&g_sh_snap_bytes, memory_order_relaxed)) return 0;
    uint64_t pg = (uint64_t)getpagesize(), before = atomic_load_explicit(&g_sh_snap_bytes, memory_order_relaxed);
    os_unfair_lock_lock(&g_vp_mu);
    for (int i = 0; i < g_nvp; i++) {
        struct vpool *v = g_vp[i];
        for (size_t k = 0; k < v->nsh; k++) {
            struct vshadow *e = &v->sh[k];
            if (!e->snap || !e->snap_fence || e->snap_fence > done) continue;
            if (idle_subs && (cur_sub < e->snap_sub || cur_sub - e->snap_sub < idle_subs)) continue;
            vshadow_snap_drop(e, pg);
        }
    }
    os_unfair_lock_unlock(&g_vp_mu);
    uint64_t after = atomic_load_explicit(&g_sh_snap_bytes, memory_order_relaxed);
    return before > after ? before - after : 0;
}
static void wb_locked(uint64_t a, uint64_t n) {   // caller holds g_vp_mu
    uint64_t pg = (uint64_t)getpagesize(), end = n > UINT64_MAX - a ? UINT64_MAX : a + n;
    int touched = 0;
    for (int i = vpool_first_ending_after(a); i < g_nvp; i++) { struct vpool *v = g_vp[i]; uint64_t b = (uint64_t)(uintptr_t)v->base;
        if (b >= end) break;
        if (!v->nsh || a >= b + v->size) continue;
        uint64_t lo = a > b ? a - b : 0, hi = end - b < v->size ? end - b : v->size;
        for (size_t k = vshadow_first(v, lo); k < v->nsh && v->sh[k].voff < hi; k++) {
            struct vshadow *e = &v->sh[k];
            uint64_t s0 = lo > e->voff ? lo : e->voff, s1 = hi < e->voff + e->size ? hi : e->voff + e->size;
            uintptr_t sbase = (uintptr_t)e->src & ~(uintptr_t)(pg - 1);
            for (uint64_t c = s0; c < s1; ) {
                uint64_t off = c - e->voff; uintptr_t pa = (uintptr_t)e->src + off;
                uint32_t p = (uint32_t)((pa - sbase) / pg);
                uint64_t in_pg = (uint64_t)(pa - (sbase + (uintptr_t)p * pg));
                uint64_t span = pg - in_pg < s1 - c ? pg - in_pg : s1 - c;
                uint8_t *snap = (e->snap && e->snap[p]) ? e->snap[p] + in_pg : NULL;
                // An unarmed page (e.g. cold or newly learned raw-global-memory store) diffs against physical memory directly rather than arming post-write from v->base (which would drop the writeback).
                const uint8_t *base = snap ? snap : e->alias + off;
                const uint8_t *shadow = v->base + c;
                // A shader can bind a whole buffer and write only a few pages.
                // Compare once per page before checking its written chunks.
                if (span > 64 - (in_pg & 63) && !memcmp(base, shadow, span)) {
                    c += span;
                    continue;
                }
                uintptr_t wb_lo = 0, wb_hi = 0;
                for (uint64_t pos = 0; pos < span; ) {
                    uint64_t chunk = 64 - ((in_pg + pos) & 63);
                    if (chunk > span - pos) chunk = span - pos;
                    // Leave concurrent CPU writes in unchanged chunks intact.
                    if (memcmp(base + pos, shadow + pos, chunk)) {
                        memcpy(e->alias + off + pos, shadow + pos, chunk);
                        if (snap) memcpy(snap + pos, shadow + pos, chunk);
                        uintptr_t plo = (uintptr_t)e->src + off + pos, phi = plo + chunk;
                        if (!wb_hi || plo < wb_lo) wb_lo = plo;
                        if (phi > wb_hi) wb_hi = phi;
                        atomic_fetch_add(&g_sh_wb, chunk); touched = 1;
                    }
                    pos += chunk;
                }
                if (wb_hi) nvn_dirty_gpu_written(wb_lo, wb_hi - wb_lo);   // publish writeback to other textures / shadows over the same physical page (g_vp_mu -> g_slot_mu)
                c += span;
            }
        }
    }
    if (touched) {
        static _Atomic uint64_t nl; uint64_t k = atomic_fetch_add(&nl, 1) + 1;
        if (k == 1 || !(k & (k - 1))) LOG("[nvn] sparse pool shadow copies: %llu GPU writebacks to physical pages (%llu KB changed)", (unsigned long long)k, (unsigned long long)(atomic_load(&g_sh_wb) >> 10));
    }
}
void nvn_shadow_writeback(uint64_t a, uint64_t n) {
    if (!atomic_load_explicit(&g_sh_bytes, memory_order_relaxed) || !n) return;
    // Fence completion publishes these writes to the CPU. Mapping and
    // teardown release g_vp_mu before waiting for that completion.
    os_unfair_lock_lock(&g_vp_mu);
    wb_locked(a, n);
    os_unfair_lock_unlock(&g_vp_mu);
}
// Sync CPU writes to physical pages behind shadowed sparse mappings at the start of each submission's replay (mtl_sub_begin)
static uint64_t g_sh_seen_sw, g_sh_seen_adds, g_sh_seen_dirty;
int nvn_shadow_pending(void) {
    if (!atomic_load_explicit(&g_sh_bytes, memory_order_relaxed)) return 0;
    if (atomic_load_explicit(&g_sh_map_check, memory_order_acquire)) return 1;
    if (atomic_load_explicit(&g_sh_untracked, memory_order_acquire))
        return nvn_dirty_now() != g_sh_seen_dirty;
    return nvn_dirty_shadow_writes() != g_sh_seen_sw || nvn_dirty_adds() != g_sh_seen_adds;
}
void nvn_shadow_sync(void) {
    if (!atomic_load_explicit(&g_sh_bytes, memory_order_relaxed)) return;
    uint64_t sw = nvn_dirty_shadow_writes(), adds = nvn_dirty_adds();
    int untracked = atomic_load_explicit(&g_sh_untracked, memory_order_acquire) != 0;
    int mchk = atomic_load_explicit(&g_sh_map_check, memory_order_acquire) != 0;
    if (!untracked && !mchk && sw == g_sh_seen_sw && adds == g_sh_seen_adds) return;
    uint64_t pg = (uint64_t)getpagesize(), copied = 0, now = 0;
    os_unfair_lock_lock(&g_vp_mu);
    for (;;) {
        sw = nvn_dirty_shadow_writes(); adds = nvn_dirty_adds();
        untracked = atomic_load_explicit(&g_sh_untracked, memory_order_acquire) != 0;
        mchk = atomic_load_explicit(&g_sh_map_check, memory_order_acquire) != 0;
        if (untracked) {
            now = nvn_dirty_now();
            if (!mchk && now == g_sh_seen_dirty) { os_unfair_lock_unlock(&g_vp_mu); return; }
        } else if (!mchk && sw == g_sh_seen_sw && adds == g_sh_seen_adds) {
            os_unfair_lock_unlock(&g_vp_mu); return;
        }
        // Drain any in-flight GPU writes overlapping dirty or freshly mapped shadow sources before
        // copying e->src and advancing e->stamp. Drop g_vp_mu while waiting so completion writebacks cannot deadlock.
        uint64_t done = mtl_completed_fence(), wait_fence = 0;
        for (int i = 0; i < g_nvp; i++) { struct vpool *v = g_vp[i];
            for (size_t k = 0; k < v->nsh; k++) { struct vshadow *e = &v->sh[k];
                int dirty = nvn_dirty_since_cached(&e->span, e->src, e->size, e->stamp);
                if (e->map_check) {
                    uint64_t mf = mtl_gpu_write_fence_since((uint64_t)(uintptr_t)e->src, e->size, e->map_done);
                    if (mf > done && mf > wait_fence) wait_fence = mf;
                }
                if (dirty) {
                    uint64_t df = mtl_gpu_write_fence_since((uint64_t)(uintptr_t)e->src, e->size, done);
                    if (df > done && df > wait_fence) wait_fence = df;
                    if (e->snap_n < e->np) {
                        uint64_t vf = mtl_gpu_write_fence_since((uint64_t)(uintptr_t)(v->base + e->voff), e->size, done);
                        if (vf > done && vf > wait_fence) wait_fence = vf;
                    }
                }
            }
        }
        if (!wait_fence) break;
        os_unfair_lock_unlock(&g_vp_mu);
        mtl_gpu_write_wait_fence(wait_fence);
        os_unfair_lock_lock(&g_vp_mu);
    }
    uint64_t last_f = mtl_last_fence();
    for (int i = 0; i < g_nvp; i++) { struct vpool *v = g_vp[i];
        for (size_t k = 0; k < v->nsh; k++) { struct vshadow *e = &v->sh[k];
            int dirty = nvn_dirty_since_cached(&e->span, e->src, e->size, e->stamp);
            int map_hit = 0;
            uint64_t map_done = e->map_done;
            if (e->map_check) {
                uint64_t mf = mtl_gpu_write_fence_since((uint64_t)(uintptr_t)e->src, e->size, map_done);
                if (mf > map_done) map_hit = 1;
                if (e->map_active <= last_f) {
                    e->map_check = 0;
                    atomic_fetch_sub_explicit(&g_sh_map_check, 1, memory_order_release);
                }
            }
            if (!dirty && !map_hit) continue;
            uint64_t old = e->stamp; e->stamp = nvn_dirty_now(); nvn_dirty_protect_shadow(e->src, e->size);
            uintptr_t sbase = (uintptr_t)e->src & ~(uintptr_t)(pg - 1);
            for (uint32_t p = 0; p < e->np; p++) {
                uintptr_t plo = sbase + (uintptr_t)p * pg;
                uintptr_t lo = plo > (uintptr_t)e->src ? plo : (uintptr_t)e->src;
                uintptr_t hi = plo + pg < (uintptr_t)e->src + e->size ? plo + pg : (uintptr_t)e->src + e->size;
                int p_dirty = dirty && nvn_dirty_since_span(e->span, (const void *)lo, hi - lo, old);
                int p_map = map_hit && mtl_gpu_write_fence_since((uint64_t)lo, (uint64_t)(hi - lo), map_done) > map_done;
                if (!p_dirty && !p_map) continue;
                uint64_t o0 = lo - (uintptr_t)e->src, o1 = hi - (uintptr_t)e->src;
                if (!e->snap || !e->snap[p]) {   // CPU-only host page: direct copy, 0 snapshot RAM
                    memcpy(v->base + e->voff + o0, e->src + o0, o1 - o0); copied += o1 - o0;
                    vshadow_written(v, e->voff + o0, e->voff + o1);
                } else {   // GPU-written host page: copy only 64-byte chunks the CPU changed since snap
                    uint64_t clo = ~0ull, chi = 0;
                    for (uint64_t c = o0; c < o1; c += 64) {
                        uint64_t ce = c + 64 < o1 ? c + 64 : o1, sp_off = (lo - plo) + (c - o0);
                        if (!memcmp(e->snap[p] + sp_off, e->src + c, ce - c)) continue;
                        memcpy(e->snap[p] + sp_off, e->src + c, ce - c);
                        memcpy(v->base + e->voff + c, e->snap[p] + sp_off, ce - c);
                        copied += ce - c; if (c < clo) clo = c; chi = ce;
                    }
                    if (chi) vshadow_written(v, e->voff + clo, e->voff + chi);
                }
            }
        }
    }
    g_sh_seen_sw = sw; g_sh_seen_adds = adds;
    if (untracked) g_sh_seen_dirty = now;
    os_unfair_lock_unlock(&g_vp_mu);
    if (copied) { uint64_t n = atomic_fetch_add(&g_sh_sync, 1) + 1; if (n == 1 || !(n & (n - 1))) LOG("[nvn] sparse pool shadow copies: %llu CPU syncs (last %llu KB)", (unsigned long long)n, (unsigned long long)(copied >> 10)); }
}
static int vpool_overwrites(const struct vpool *v, const map_req *r) {   // does a mapping request put new pages over pages mapped before? Caller holds g_vp_mu
    if (!r->phys || r->voff < 0 || (uint64_t)r->voff + r->size > v->size) return 0;
    for (uint64_t o = 0; o < r->size; o += 0x1000) { const vpte *e = vpt_get(v, (uint64_t)r->voff + o); if (e && e->live) return 1; }
    return 0;
}
static int vpool_changes_mapping(const struct vpool *v, const map_req *r) {   // does a remap replace any currently mapped page with a different physical page? Caller holds g_vp_mu
    if (!r->phys || r->voff < 0 || (uint64_t)r->voff + r->size > v->size) return 0;
    const pool_t *ph = (const pool_t *)r->phys;
    if (!ph->mem || r->poff < 0 || (uint64_t)r->poff + r->size > ph->size) return 0;
    const uint8_t *src = ph->mem + r->poff;
    for (uint64_t o = 0; o < r->size; o += 0x1000) {
        const vpte *e = vpt_get(v, (uint64_t)r->voff + o);
        if (e && e->phys && e->phys != src + o) return 1;
    }
    return 0;
}
// In one call, keep adjacent shadow requests together when both addresses
// advance through the same physical pool. Each request must fit on its own.
static int vshadow_batch(const struct vpool *v, const map_req *r, int n, map_req *span) {
    if (n < 2 || r->voff < 0 || r->poff < 0 || !r->size) return 1;
    const pool_t *ph = (const pool_t *)r->phys;
    if (!ph || !ph->mem || !(ph->flags & NVN_MEMORY_POOL_FLAGS_PHYSICAL)) return 1;
    uint64_t pg = (uint64_t)getpagesize(), va = r->voff, pa = r->poff;
    if (((va | r->size) & (pg - 1)) || (pa & 0xFFF) || !(((uintptr_t)ph->mem + pa) & (pg - 1))) return 1;
    uint64_t limit = v->len < v->size ? v->len : v->size;
    if (va >= limit || pa >= ph->size) return 1;
    uint64_t max_size = limit - va < ph->size - pa ? limit - va : ph->size - pa;
    uint64_t size = r->size;
    if (size > max_size) return 1;
    int i = 1;
    for (; i < n; i++) {
        const map_req *next = &r[i];
        if (next->phys != r->phys || next->storage_class != r->storage_class ||
            (uint64_t)next->voff != va + size || (uint64_t)next->poff != pa + size ||
            !next->size || (next->size & (pg - 1)) || next->size > max_size - size) break;
        size += next->size;
    }
    *span = *r;
    span->size = size;
    return i;
}
static int vpool_map(struct vpool *v, const map_req *r) {   // caller holds g_vp_mu; → 0 on failure
    uint64_t pg = (uint64_t)getpagesize();
    if (r->voff < 0 || (uint64_t)r->voff + r->size > v->size) { LOG("[RED] virtual pool %p: request at %#llx+%#llx is beyond the pool's %#llx", (const void *)v->pool, (unsigned long long)r->voff, (unsigned long long)r->size, (unsigned long long)v->size); return 0; }
    if (((uint64_t)r->voff | r->size | (uint64_t)r->poff) & 0xFFF) { LOG("[RED] virtual pool %p: request %#llx+%#llx (physical offset %#llx) is not 4 KB aligned", (const void *)v->pool, (unsigned long long)r->voff, (unsigned long long)r->size, (unsigned long long)r->poff); return 0; }
    const pool_t *ph = (const pool_t *)r->phys;
    if (ph && (!ph->mem || r->poff < 0 || (uint64_t)r->poff + r->size > ph->size)) { LOG("[RED] virtual pool %p: physical pool %p (%#llx bytes, storage %p) cannot supply %#llx+%#llx", (const void *)v->pool, (const void *)ph, (unsigned long long)ph->size, (void *)ph->mem, (unsigned long long)r->poff, (unsigned long long)r->size); return 0; }
    vm_address_t to = (vm_address_t)(v->base + r->voff);
    // Not directly vm_remap-able (beyond reservation, or misaligned to host page): misaligned physical sources with host-page-aligned virtual ranges become per-run shadow copies; others stay in the page table only
    int misaligned = (uint64_t)r->voff + r->size > v->len || (((uintptr_t)to | r->size | (uint64_t)r->voff) & (pg - 1)) ||
                     (ph && (((uintptr_t)ph->mem + (uintptr_t)r->poff) & (pg - 1)));
    if (misaligned && ph && vshadow_map(v, r, ph->mem + r->poff)) return 1;
    vpt_set(v, (uint64_t)r->voff, r->size, ph ? ph->mem + r->poff : NULL);
    if (v->nsh) vshadow_cut(v, (uint64_t)r->voff, (uint64_t)r->voff + r->size);
    if (misaligned) {
        static _Atomic uint64_t n; if (!atomic_fetch_add(&n, 1)) LOG("[nvn] virtual pool %p: a request %s (%s %#llx+%#llx) is kept in the page table only (later cases are not logged)",
                                                                   (const void *)v->pool, (uint64_t)r->voff + r->size > v->len ? "beyond the reservation" : "not aligned to the host page", r->phys ? "map" : "unmap", (unsigned long long)r->voff, (unsigned long long)r->size);
        return 1;
    }
    if (!r->phys) {   // unmap: the pages stay until the work that may use them has completed (see vunmap_defer); the page table says unmapped, so textures read 0 at once
        atomic_fetch_add(&g_vp_kept, 1);
        vrun_set(v, (uint64_t)r->voff, (uint64_t)r->voff + r->size, 0);
        vunmap_defer(v, (uint64_t)r->voff, r->size); return 1;
    }
    uintptr_t from = (uintptr_t)ph->mem + (uintptr_t)r->poff;
    vm_prot_t cur, max;
    kern_return_t kr = vm_remap(mach_task_self(), &to, r->size, 0, VM_FLAGS_FIXED | VM_FLAGS_OVERWRITE, mach_task_self(), (vm_address_t)from, FALSE, &cur, &max, VM_INHERIT_NONE);
    if (kr != KERN_SUCCESS || to != (vm_address_t)(v->base + r->voff)) { LOG("[RED] virtual pool remap %#lx → %p (%#llx bytes) failed: %d", (unsigned long)from, (void *)(v->base + r->voff), (unsigned long long)r->size, kr); return 0; }
    mprotect((void *)to, r->size, PROT_READ | PROT_WRITE);   // the source may be write-protected by the dirty tracker at this moment; the alias itself is plain memory
    vrun_set(v, (uint64_t)r->voff, (uint64_t)r->voff + r->size, 1);
    uint64_t end = (uint64_t)r->voff + r->size;
    if (end >> 27 > v->top >> 27) LOG("[nvn] virtual pool %p: mapped up to %#llx (%d runs)", (const void *)v->pool, (unsigned long long)end, v->nrun);
    if (end > v->top) v->top = end;
    return 1;
}
NVN(nvnMemoryPoolMapVirtual, NVNboolean, NVNmemoryPool *p, int n, const NVNmappingRequest *rq) {
    pool_t *o = (pool_t *)p; const map_req *r = (const map_req *)rq;
    os_unfair_lock_lock(&g_vp_mu);
    if (o->vp && o->vmode == 0 && n > 0) {   // the first mapping decides (see the sparse pools above)
        int whole = r[0].phys && r[0].voff == 0 && r[0].size == o->size;
        if (whole && !o->vp->taken) { vpool_drop(o); o->mem = NULL; o->vmode = 1; }
        else {
            o->vmode = 2;
            if (whole) LOG("[nvn] MapVirtual: virtual pool %p (%#llx bytes) gave out addresses of its own range before this first mapping: sparse, its physical pool %p's pages remapped into that range, not aliased",
                           (void *)o, (unsigned long long)o->size, (const void *)r[0].phys);
        }
    }
    struct vpool *v = o->vmode == 2 ? vpool_of(o) : NULL; int ok = 1, over = 0;
    if (g_nvun) vunmap_run(0);   // pages kept by earlier unmaps whose work has completed
    if (v) {   // new pages over ones mapped before: the GPU may still use the old ones through a buffer made over them, so the submitted work finishes first (see vunmap_defer)
        for (int i = 0; i < n && !over; i++) over = vpool_overwrites(v, &r[i]);
        if (over) {
            os_unfair_lock_unlock(&g_vp_mu); mtl_finish(); uint64_t w = atomic_fetch_add(&g_vp_waits, 1) + 1; os_unfair_lock_lock(&g_vp_mu); v = o->vmode == 2 ? vpool_of(o) : NULL;
            if (g_nvun) vunmap_run(0);
            if (w == 1 || !(w & (w - 1))) LOG("[nvn] sparse pools: %llu mapping requests over pages that may be under a live buffer waited for the GPU first (%llu unmaps deferred, %llu host pages released after their work, %d still queued, %llu kept for good: queue full)",
                                             (unsigned long long)w, (unsigned long long)atomic_load(&g_vp_kept), (unsigned long long)atomic_load(&g_vp_released), g_nvun, (unsigned long long)atomic_load(&g_vp_unmap_lost));
        }
    }
    struct vrun drop_stack[32], *drops = drop_stack;
    int ndrop = 0, drop_cap = 32;
    const void *vbase = v ? v->base : NULL;
    #define DROP_ADD(lo_, hi_) do { \
        uint64_t dlo_ = (lo_), dhi_ = (hi_); \
        if (dhi_ > dlo_) { \
            if (ndrop && dlo_ <= drops[ndrop - 1].hi && dhi_ >= drops[ndrop - 1].lo) { \
                if (dlo_ < drops[ndrop - 1].lo) drops[ndrop - 1].lo = dlo_; \
                if (dhi_ > drops[ndrop - 1].hi) drops[ndrop - 1].hi = dhi_; \
            } else { \
                if (ndrop == drop_cap) { \
                    int nc_ = drop_cap * 2; \
                    struct vrun *nb_ = drops == drop_stack ? malloc((size_t)nc_ * sizeof *nb_) : realloc(drops, (size_t)nc_ * sizeof *nb_); \
                    if (!nb_) die("sparse pool unmap drop list allocation failed"); \
                    if (drops == drop_stack) memcpy(nb_, drop_stack, (size_t)ndrop * sizeof *nb_); \
                    drops = nb_; drop_cap = nc_; \
                } \
                drops[ndrop++] = (struct vrun){dlo_, dhi_}; \
            } \
        } \
    } while (0)
    for (int i = 0; v && i < n && ok;) {
        map_req span;
        int count = vshadow_batch(v, r + i, n - i, &span);
        if (count > 1) {
            const pool_t *ph = (const pool_t *)span.phys;
            int chg = over && vpool_changes_mapping(v, &span);
            if (vshadow_map(v, &span, ph->mem + span.poff)) {
                if (chg) DROP_ADD((uint64_t)span.voff, (uint64_t)span.voff + span.size);
                i += count;
                continue;
            }
        }
        int end = i + count;
        for (; i < end && ok; i++) {
            int chg = !r[i].phys || (over && vpool_changes_mapping(v, &r[i]));
            ok = vpool_map(v, &r[i]);
            if (ok && chg && r[i].voff >= 0 && r[i].size) DROP_ADD((uint64_t)r[i].voff, (uint64_t)r[i].voff + r[i].size);
        }
    }
    #undef DROP_ADD
    os_unfair_lock_unlock(&g_vp_mu);
    if (v) {
        for (int d = 0; d < ndrop; d++) mtl_alias_drop_range(o, vbase, drops[d].lo, drops[d].hi - drops[d].lo);
        if (drops != drop_stack) free(drops);
        return (NVNboolean)ok;
    }
    if (drops != drop_stack) free(drops);
    for (int i = 0; i < n; i++) {
        const pool_t *ph = (const pool_t *)r[i].phys;
        if (!ph) continue;   // Unmapping (null physical pool): the host keeps the storage as is
        if (!ph->mem) { LOG("[RED] MapVirtual: physical pool %p has no storage", (const void *)ph); return 0; }
        uint8_t *base = ph->mem + r[i].poff - r[i].voff;
        if (r[i].voff < 0 || (uint64_t)r[i].voff + r[i].size > o->size || (uint64_t)r[i].poff + r[i].size > ph->size) { LOG("[RED] MapVirtual: request out of range (virtual %#llx+%#llx / pool %#llx, physical %#llx / pool %#llx)", (unsigned long long)r[i].voff, (unsigned long long)r[i].size, (unsigned long long)o->size, (unsigned long long)r[i].poff, (unsigned long long)ph->size); return 0; }
        if (o->mem && o->mem != base) { LOG("[RED] MapVirtual: non-contiguous mapping (true sparse) not implemented: virtual pool %p already maps to %p, this request wants %p", (void *)o, (void *)o->mem, (void *)base); return 0; }
        if (!o->mem) LOG("[nvn] MapVirtual: the storage of virtual pool %p (%#llx bytes) points at physical pool %p + %#llx", (void *)o, (unsigned long long)o->size, (const void *)ph, (unsigned long long)(r[i].poff - r[i].voff));
        o->mem = base;
        // An address may have been given out before it had storage (in the pool's own reserved range). Where none was and the CPU cannot reach the pool, it holds only textures whose
        // content Metal keeps apart (tex_bytes_elsewhere), so the mapping does not put the physical pool into the raw pool table; a buffer or the pool's address given out later does.
        if (o->asked || !(o->flags & NVN_MEMORY_POOL_FLAGS_CPU_NO_ACCESS)) mtl_pool_addressed(o->mem, o->size);
    }
    return 1;
}

// Samplers: the getters read the parameters in the object. Reduction (min / max of the texels a filtered sample covers) maps to the Metal 26 sampler reduction mode (nvn_mtl.m samp_by_id)
NVN(nvnSamplerBuilderSetReductionFilter, void, NVNsamplerBuilder *b, NVNsamplerReduction r) { SB(b)->reduction = (uint8_t)r; }
NVN(nvnSamplerSetDebugLabel, void, NVNsampler *s, const char *l) { (void)s; (void)l; }
#define SP(s) (&((const samp_t *)(s))->p)
NVN(nvnSamplerGetMinMagFilter, void, const NVNsampler *s, NVNminFilter *mi, NVNmagFilter *ma) { *mi = (NVNminFilter)SP(s)->minf; *ma = (NVNmagFilter)SP(s)->magf; }
NVN(nvnSamplerGetWrapMode, void, const NVNsampler *s, NVNwrapMode *a, NVNwrapMode *b, NVNwrapMode *c) { *a = (NVNwrapMode)SP(s)->ws; *b = (NVNwrapMode)SP(s)->wt; *c = (NVNwrapMode)SP(s)->wr; }
NVN(nvnSamplerGetLodClamp, void, const NVNsampler *s, float *lo, float *hi) { *lo = SP(s)->lod_min; *hi = SP(s)->lod_max; }
NVN(nvnSamplerGetLodBias, float, const NVNsampler *s) { return SP(s)->lod_bias; }
NVN(nvnSamplerGetCompare, void, const NVNsampler *s, NVNcompareMode *m, NVNcompareFunc *f) { *m = (NVNcompareMode)SP(s)->cmp_mode; *f = (NVNcompareFunc)SP(s)->cmp_func; }
NVN(nvnSamplerGetBorderColor, void, const NVNsampler *s, float *c) { memcpy(c, SP(s)->border, 16); }
NVN(nvnSamplerGetMaxAnisotropy, float, const NVNsampler *s) { return SP(s)->aniso; }
NVN(nvnSamplerGetReductionFilter, NVNsamplerReduction, const NVNsampler *s) { return (NVNsamplerReduction)SP(s)->reduction; }
// whether two samplers have the same state (games use it to deduplicate sampler pool entries)
NVN(nvnSamplerCompare, NVNboolean, const NVNsampler *a, const NVNsampler *b) {
    const samp_par *x = SP(a), *y = SP(b);
    return x->minf == y->minf && x->magf == y->magf && x->ws == y->ws && x->wt == y->wt && x->wr == y->wr && x->cmp_mode == y->cmp_mode && x->cmp_func == y->cmp_func && x->reduction == y->reduction &&
           x->lod_min == y->lod_min && x->lod_max == y->lod_max && x->lod_bias == y->lod_bias && x->aniso == y->aniso && !memcmp(x->border, y->border, sizeof x->border);
}

// Texture builder / texture / view
NVN(nvnTextureBuilderSetSize2D, void, NVNtextureBuilder *b, int w, int h) { TB(b)->d.width = w; TB(b)->d.height = h; TB(b)->d.depth = 1; }
NVN(nvnTextureBuilderSetSize3D, void, NVNtextureBuilder *b, int w, int h, int d) { TB(b)->d.width = w; TB(b)->d.height = h; TB(b)->d.depth = d; }
NVN(nvnTextureBuilderSetSwizzle, void, NVNtextureBuilder *b, NVNtextureSwizzle r, NVNtextureSwizzle g, NVNtextureSwizzle bl, NVNtextureSwizzle a) {
    tex_builder_t *o = (tex_builder_t *)b; o->set_swz = 1; o->swz = (uint16_t)((r & 7) | (g & 7) << 3 | (bl & 7) << 6 | (a & 7) << 9);
    if (r != NVN_TEXTURE_SWIZZLE_R || g != NVN_TEXTURE_SWIZZLE_G || bl != NVN_TEXTURE_SWIZZLE_B || a != NVN_TEXTURE_SWIZZLE_A) ONCE_LOG("TextureBuilderSetSwizzle not identity (%d %d %d %d): remapped with a Metal view when sampling", (int)r, (int)g, (int)bl, (int)a);
}
// STENCIL: the texture reads the stencil of its depth-stencil storage, as a stencil-mode view does (tex_by_id in nvn_mtl.m). Unreal Engine 4.27 makes its stencil shader resources this way: a second texture
// on the depth buffer's storage, built in stencil mode (DRAGON QUEST VII Reimagined's character occlusion mask, edbfc7a088be545e, tests stencil bits 0x1 and 0x84 of two of them; read as depth, the
// bits followed the depth values and the hero was drawn as a dithered silhouette inside a dithered square)
NVN(nvnTextureBuilderSetDepthStencilMode, void, NVNtextureBuilder *b, NVNtextureDepthStencilMode m) { TB(b)->stencil = m == NVN_TEXTURE_DEPTH_STENCIL_MODE_STENCIL; }
NVN(nvnTextureBuilderGetStorageClass, NVNstorageClass, const NVNtextureBuilder *b) { return (NVNstorageClass)nvn_tex_storage_class(&TB(b)->d, dm_sdk_ounce()); }
// Used by Bowser's Fury: the texture's channel swizzle (set by TextureBuilderSetSwizzle at build time, identity R G B A when unset) and storage class (same rule as the builder)
NVN(nvnTextureGetSwizzle, void, const NVNtexture *t, NVNtextureSwizzle *r, NVNtextureSwizzle *g, NVNtextureSwizzle *b, NVNtextureSwizzle *a) {
    unsigned w = tex_swz(CTX(t));
    if (r) *r = (NVNtextureSwizzle)(w & 7); if (g) *g = (NVNtextureSwizzle)(w >> 3 & 7); if (b) *b = (NVNtextureSwizzle)(w >> 6 & 7); if (a) *a = (NVNtextureSwizzle)(w >> 9 & 7);
}
NVN(nvnTextureGetStorageClass, NVNstorageClass, const NVNtexture *t) { return (NVNstorageClass)nvn_tex_storage_class(&CTX(t)->d, dm_sdk_ounce()); }
// Metroid Prime 4: Beyond reads a builder's swizzle back before building (identity R G B A when TextureBuilderSetSwizzle was not called, as for the texture)
NVN(nvnTextureBuilderGetSwizzle, void, const NVNtextureBuilder *b, NVNtextureSwizzle *r, NVNtextureSwizzle *g, NVNtextureSwizzle *bl, NVNtextureSwizzle *a) {
    const tex_builder_t *o = (const tex_builder_t *)b; unsigned w = o->set_swz ? o->swz : 2u | 3u << 3 | 4u << 6 | 5u << 9;
    if (r) *r = (NVNtextureSwizzle)(w & 7); if (g) *g = (NVNtextureSwizzle)(w >> 3 & 7); if (bl) *bl = (NVNtextureSwizzle)(w >> 6 & 7); if (a) *a = (NVNtextureSwizzle)(w >> 9 & 7);
}
NVN(nvnTextureBuilderGetZCullStorageSize, size_t, const NVNtextureBuilder *b) { return zcull_size(&TB(b)->d); }   // as for the texture (zcull_size)
// Packaged texture data in CPU memory (not written into the pool by the game): NVN copies it into the texture storage at TextureInitialize (the CPU cannot write a compressible pool; the driver copies). 13 Sentinels creates all its textures this way
NVN(nvnTextureBuilderSetPackagedTextureData, void, NVNtextureBuilder *b, const void *data) { TB(b)->pkg_data = data; }
NVN(nvnTextureGetFormat, NVNformat, const NVNtexture *t) { return (NVNformat)CTX(t)->d.format; }
NVN(nvnTextureGetTarget, NVNtextureTarget, const NVNtexture *t) { return (NVNtextureTarget)CTX(t)->d.target; }
NVN(nvnTextureSetDebugLabel, void, NVNtexture *t, const char *s) { (void)t; (void)s; }
NVN(nvnTextureViewGetLevels, NVNboolean, const NVNtextureView *v, int *base, int *n) { const view_t *w = (const view_t *)v; *base = w->base_level; *n = w->nlevels; return w->set_levels; }
NVN(nvnTextureViewGetTarget, NVNboolean, const NVNtextureView *v, NVNtextureTarget *t) { const view_t *w = (const view_t *)v; *t = (NVNtextureTarget)w->target; return w->set_target; }
NVN(nvnTextureViewSetDepthStencilMode, void, NVNtextureView *v, NVNtextureDepthStencilMode m) { VW(v)->set_dsmode = 1; VW(v)->dsmode = (uint8_t)m; }   // STENCIL: the replay binds a stencil-only view (tex_by_id)
NVN(nvnTextureViewSetSwizzle, void, NVNtextureView *v, NVNtextureSwizzle r, NVNtextureSwizzle g, NVNtextureSwizzle bl, NVNtextureSwizzle a) {
    view_t *w = VW(v); w->set_swizzle = 1; w->swz[0] = (uint8_t)r; w->swz[1] = (uint8_t)g; w->swz[2] = (uint8_t)bl; w->swz[3] = (uint8_t)a;
    if (r != NVN_TEXTURE_SWIZZLE_R || g != NVN_TEXTURE_SWIZZLE_G || bl != NVN_TEXTURE_SWIZZLE_B || a != NVN_TEXTURE_SWIZZLE_A) ONCE_LOG("TextureViewSetSwizzle not identity (%d %d %d %d): remapped with a Metal view when sampling", (int)r, (int)g, (int)bl, (int)a);
}

// Color state: alpha test function, logic op (the fields already exist in color_st)
NVN(nvnColorStateSetAlphaTest, void, NVNcolorState *s, NVNalphaFunc f) { ST(color_st, s)->alpha_func = (uint32_t)f; }
NVN(nvnColorStateSetLogicOp, void, NVNcolorState *s, NVNlogicOp op) { ST(color_st, s)->logic_op = (uint32_t)op; }
// Getters and the rest of the multisample state: Pokémon Legends: Z-A (Trinity, SDK 19) reads its state objects and builders back when it builds its pipeline states; the stub returned
// whatever was left in x0 (the object's address), so a blend enable or depth test read back as true, a texture builder's width as an address
NVN(nvnColorStateGetBlendEnable, NVNboolean, const NVNcolorState *s, int i) { return i >= 0 && i < 8 && (((const color_st *)s)->blend_en >> i & 1); }
NVN(nvnColorStateGetAlphaTest, NVNalphaFunc, const NVNcolorState *s) { return (NVNalphaFunc)((const color_st *)s)->alpha_func; }
NVN(nvnColorStateGetLogicOp, NVNlogicOp, const NVNcolorState *s) { return (NVNlogicOp)((const color_st *)s)->logic_op; }
NVN(nvnChannelMaskStateGetChannelMask, void, const NVNchannelMaskState *s, int i, NVNboolean *r, NVNboolean *g, NVNboolean *b, NVNboolean *a) {
    uint32_t m = i >= 0 && i < 8 ? ((const chmask_st *)s)->mask >> (4 * i) & 0xf : 0;
    if (r) *r = (m & 1) != 0; if (g) *g = (m & 2) != 0; if (b) *b = (m & 4) != 0; if (a) *a = (m & 8) != 0;
}
NVN(nvnBlendStateGetBlendTarget, int, const NVNblendState *s) { return (int)((const blend_st *)s)->target; }
NVN(nvnBlendStateGetBlendFunc, void, const NVNblendState *s, NVNblendFunc *sr, NVNblendFunc *dr, NVNblendFunc *sa, NVNblendFunc *da) {
    const blend_st *o = (const blend_st *)s;
    if (sr) *sr = (NVNblendFunc)o->src_rgb; if (dr) *dr = (NVNblendFunc)o->dst_rgb; if (sa) *sa = (NVNblendFunc)o->src_a; if (da) *da = (NVNblendFunc)o->dst_a;
}
NVN(nvnBlendStateGetBlendEquation, void, const NVNblendState *s, NVNblendEquation *er, NVNblendEquation *ea) {
    const blend_st *o = (const blend_st *)s; if (er) *er = (NVNblendEquation)o->eq_rgb; if (ea) *ea = (NVNblendEquation)o->eq_a;
}
NVN(nvnBlendStateGetAdvancedMode, NVNblendAdvancedMode, const NVNblendState *s) { return (NVNblendAdvancedMode)((const blend_st *)s)->adv; }
NVN(nvnBlendStateGetAdvancedPremultipliedSrc, NVNboolean, const NVNblendState *s) { return !((const blend_st *)s)->adv_npm; }
NVN(nvnBlendStateGetAdvancedNormalizedDst, NVNboolean, const NVNblendState *s) { return !((const blend_st *)s)->adv_dst_free; }
NVN(nvnBlendStateGetAdvancedOverlap, NVNblendAdvancedOverlap, const NVNblendState *s) { return (NVNblendAdvancedOverlap)((const blend_st *)s)->adv_ovl; }
NVN(nvnPolygonStateGetCullFace, NVNface, const NVNpolygonState *s) { return (NVNface)((const poly_st *)s)->cull; }
NVN(nvnPolygonStateGetFrontFace, NVNfrontFace, const NVNpolygonState *s) { return (NVNfrontFace)((const poly_st *)s)->front; }
NVN(nvnPolygonStateGetPolygonMode, NVNpolygonMode, const NVNpolygonState *s) { return (NVNpolygonMode)((const poly_st *)s)->mode; }
NVN(nvnPolygonStateGetPolygonOffsetEnables, NVNpolygonOffsetEnable, const NVNpolygonState *s) { return (NVNpolygonOffsetEnable)((const poly_st *)s)->offset_en; }
NVN(nvnDepthStencilStateGetDepthTestEnable, NVNboolean, const NVNdepthStencilState *s) { return ((const ds_st *)s)->dt; }
NVN(nvnDepthStencilStateGetDepthWriteEnable, NVNboolean, const NVNdepthStencilState *s) { return ((const ds_st *)s)->dw; }
NVN(nvnDepthStencilStateGetDepthFunc, NVNdepthFunc, const NVNdepthStencilState *s) { return (NVNdepthFunc)((const ds_st *)s)->df; }
NVN(nvnDepthStencilStateGetStencilTestEnable, NVNboolean, const NVNdepthStencilState *s) { return ((const ds_st *)s)->st; }
NVN(nvnDepthStencilStateGetStencilFunc, NVNstencilFunc, const NVNdepthStencilState *s, NVNface f) { const ds_st *o = (const ds_st *)s; return (NVNstencilFunc)(f == NVN_FACE_BACK ? o->sf_b : o->sf_f); }
NVN(nvnDepthStencilStateGetStencilOp, void, const NVNdepthStencilState *s, NVNface f, NVNstencilOp *fail, NVNstencilOp *zfail, NVNstencilOp *zpass) {
    const ds_st *o = (const ds_st *)s; int b = f == NVN_FACE_BACK;
    if (fail) *fail = (NVNstencilOp)(b ? o->fail_b : o->fail_f); if (zfail) *zfail = (NVNstencilOp)(b ? o->zfail_b : o->zfail_f); if (zpass) *zpass = (NVNstencilOp)(b ? o->zpass_b : o->zpass_f);
}
// Multisample state: recorded only (the replay uses the sample count, multisample enable and alpha to coverage)
NVN(nvnMultisampleStateSetAlphaToCoverageDither, void, NVNmultisampleState *s, uint32_t e) { ST(ms_st, s)->a2c_dither = B(e) != 0; }
NVN(nvnMultisampleStateSetRasterSamples, void, NVNmultisampleState *s, int n) { ST(ms_st, s)->raster_samples = (uint8_t)n; }
NVN(nvnMultisampleStateSetCoverageModulationMode, void, NVNmultisampleState *s, NVNcoverageModulationMode m) { ST(ms_st, s)->cov_mod = (uint8_t)m; }
NVN(nvnMultisampleStateSetCoverageToColorEnable, void, NVNmultisampleState *s, uint32_t e) { ST(ms_st, s)->cov2color_en = B(e) != 0; }
NVN(nvnMultisampleStateSetCoverageToColorOutput, void, NVNmultisampleState *s, int i) { ST(ms_st, s)->cov2color_out = (uint8_t)i; }
NVN(nvnMultisampleStateSetSampleLocationsGridEnable, void, NVNmultisampleState *s, uint32_t e) { ST(ms_st, s)->sl_grid = B(e) != 0; }
NVN(nvnMultisampleStateGetAlphaToCoverageEnable, NVNboolean, const NVNmultisampleState *s) { return ((const ms_st *)s)->a2c; }
NVN(nvnMultisampleStateGetAlphaToCoverageDither, NVNboolean, const NVNmultisampleState *s) { return ((const ms_st *)s)->a2c_dither; }
NVN(nvnMultisampleStateGetRasterSamples, int, NVNmultisampleState *s) { return ((const ms_st *)s)->raster_samples; }
NVN(nvnMultisampleStateGetCoverageModulationMode, NVNcoverageModulationMode, const NVNmultisampleState *s) { return (NVNcoverageModulationMode)((const ms_st *)s)->cov_mod; }
NVN(nvnMultisampleStateGetCoverageToColorEnable, NVNboolean, const NVNmultisampleState *s) { return ((const ms_st *)s)->cov2color_en; }
NVN(nvnMultisampleStateGetCoverageToColorOutput, int, const NVNmultisampleState *s) { return ((const ms_st *)s)->cov2color_out; }
NVN(nvnMultisampleStateGetSampleLocationsEnable, NVNboolean, const NVNmultisampleState *s) { return ((const ms_st *)s)->sl_en; }
NVN(nvnMultisampleStateGetSampleLocationsGridEnable, NVNboolean, const NVNmultisampleState *s) { return ((const ms_st *)s)->sl_grid; }
// Builder and pool queries
NVN(nvnBufferBuilderGetSize, size_t, const NVNbufferBuilder *b) { return (size_t)((const buf_builder_t *)b)->size; }
NVN(nvnBufferBuilderGetMemoryOffset, ptrdiff_t, const NVNbufferBuilder *b) { return (ptrdiff_t)((const buf_builder_t *)b)->off; }
// The storage set with SetStorage (EA SPORTS FC 27's Frostbite renderer reads it back from its texture builders before it initializes the textures). The pool getters return the
// pool's address, as nvnTextureGetMemoryPool does. The texture/buffer queries return pool pointers.
NVN(nvnBufferBuilderGetMemoryPool, NVNmemoryPool *, const NVNbufferBuilder *b) { return (NVNmemoryPool *)((const buf_builder_t *)b)->pool; }
NVN(nvnTextureBuilderGetMemoryPool, NVNmemoryPool *, const NVNtextureBuilder *b) { return (NVNmemoryPool *)((const tex_builder_t *)b)->pool; }
NVN(nvnTextureBuilderGetMemoryOffset, ptrdiff_t, const NVNtextureBuilder *b) { return (ptrdiff_t)((const tex_builder_t *)b)->off; }
NVN_NOPROTO(nvnEventBuilderGetMemoryPool, NVNmemoryPool *, const NVNeventBuilder *b) { return (NVNmemoryPool *)((const ev_builder_t *)b)->pool; }
NVN_NOPROTO(nvnEventBuilderGetMemoryOffset, int64_t, const NVNeventBuilder *b) { return ((const ev_builder_t *)b)->off; }
NVN(nvnTextureBuilderGetTarget, NVNtextureTarget, const NVNtextureBuilder *b) { return (NVNtextureTarget)((const tex_builder_t *)b)->d.target; }
NVN(nvnTextureBuilderGetWidth, int, const NVNtextureBuilder *b) { return (int)((const tex_builder_t *)b)->d.width; }
NVN(nvnTextureBuilderGetHeight, int, const NVNtextureBuilder *b) { return (int)((const tex_builder_t *)b)->d.height; }
NVN(nvnTextureBuilderGetDepth, int, const NVNtextureBuilder *b) { return (int)((const tex_builder_t *)b)->d.depth; }
NVN(nvnTextureBuilderGetLevels, int, const NVNtextureBuilder *b) { return (int)((const tex_builder_t *)b)->d.levels; }
NVN(nvnTextureBuilderGetFormat, NVNformat, const NVNtextureBuilder *b) { return (NVNformat)((const tex_builder_t *)b)->d.format; }
NVN(nvnTextureBuilderGetSamples, int, const NVNtextureBuilder *b) { return ((const tex_builder_t *)b)->d.samples; }
NVN(nvnTextureBuilderGetStride, ptrdiff_t, const NVNtextureBuilder *b) { return (ptrdiff_t)((const tex_builder_t *)b)->d.stride; }
NVN(nvnTextureBuilderGetPackagedTextureData, const void *, const NVNtextureBuilder *b) { return ((const tex_builder_t *)b)->pkg_data; }
NVN(nvnTextureViewGetFormat, NVNboolean, const NVNtextureView *v, NVNformat *f) { const view_t *w = (const view_t *)v; if (f) *f = (NVNformat)w->format; return w->set_format; }
NVN(nvnTextureViewGetDepthStencilMode, NVNboolean, const NVNtextureView *v, NVNtextureDepthStencilMode *m) { const view_t *w = (const view_t *)v; if (m) *m = (NVNtextureDepthStencilMode)w->dsmode; return w->set_dsmode; }
NVN(nvnTextureViewGetSwizzle, NVNboolean, const NVNtextureView *v, NVNtextureSwizzle *r, NVNtextureSwizzle *g, NVNtextureSwizzle *b, NVNtextureSwizzle *a) {
    const view_t *w = (const view_t *)v; NVNtextureSwizzle *o[4] = {r, g, b, a};
    for (int c = 0; c < 4; c++) if (o[c]) *o[c] = (NVNtextureSwizzle)(w->set_swizzle ? w->swz[c] : NVN_TEXTURE_SWIZZLE_R + c);
    return w->set_swizzle;
}
NVN(nvnTextureGetDepthStencilMode, NVNtextureDepthStencilMode, const NVNtexture *t) { return ((const tex_t *)t)->stencil ? NVN_TEXTURE_DEPTH_STENCIL_MODE_STENCIL : NVN_TEXTURE_DEPTH_STENCIL_MODE_DEPTH; }
NVN(nvnTextureBuilderGetDepthStencilMode, NVNtextureDepthStencilMode, const NVNtextureBuilder *b) { return ((const tex_builder_t *)b)->stencil ? NVN_TEXTURE_DEPTH_STENCIL_MODE_STENCIL : NVN_TEXTURE_DEPTH_STENCIL_MODE_DEPTH; }
// Queue priority: the host has one Metal queue
NVN_NOPROTO(nvnQueueBuilderSetQueuePriority, void, NVNqueueBuilder *b, int prio) { (void)b; (void)prio; }
// The driver's external graphics debugger switch (Nsight / NVN debugger attach): Super Smash Bros. Ultimate fetches it with nvnDeviceGetProcAddress(NULL, …) before creating its device and calls
// it without a null check (main+0x37fe92c); the host has no debugger to attach
NVN_NOPROTO(nvnSetExternalDebuggerEnabledNVX, void, NVNboolean enable) { (void)enable; }
// Transform feedback (vertex outputs captured into buffers): Pokémon Legends: Z-A skins its characters this way. A vertex-only program writes skinned positions and packed normals / tangents
// under rasterizer discard, and the character draws read those buffers as vertex streams. Recorded here and run at replay by the shader's main0_tf entry point, a vertex function that stores the
// captured outputs into the bound buffers (dmsh_build.py vs_tf, the layout from the program's control section; nvn_mtl.m tf_* for the replay)
NVN(nvnCommandBufferBindTransformFeedbackBuffer, void, NVNcommandBuffer *c, int i, NVNbufferAddress a, size_t n) { *REC(c, OP_TF_BIND, p_tf_bind) = (p_tf_bind){i, 0, a, n}; }
NVN(nvnCommandBufferBindTransformFeedbackBuffers, void, NVNcommandBuffer *c, int first, int n, const NVNbufferRange *r) {
    for (int i = 0; i < n; i++) *REC(c, OP_TF_BIND, p_tf_bind) = (p_tf_bind){first + i, 0, r[i].address, r[i].size};
}
NVN(nvnCommandBufferBeginTransformFeedback, void, NVNcommandBuffer *c, NVNbufferAddress a) { *REC(c, OP_TF_STATE, p_tf_state) = (p_tf_state){0, 0, a}; }
NVN(nvnCommandBufferEndTransformFeedback, void, NVNcommandBuffer *c, NVNbufferAddress a) { *REC(c, OP_TF_STATE, p_tf_state) = (p_tf_state){1, 0, a}; }
NVN(nvnCommandBufferPauseTransformFeedback, void, NVNcommandBuffer *c, NVNbufferAddress a) { *REC(c, OP_TF_STATE, p_tf_state) = (p_tf_state){2, 0, a}; }
NVN(nvnCommandBufferResumeTransformFeedback, void, NVNcommandBuffer *c, NVNbufferAddress a) { *REC(c, OP_TF_STATE, p_tf_state) = (p_tf_state){3, 0, a}; }
NVN(nvnCommandBufferDrawTransformFeedback, void, NVNcommandBuffer *c, NVNdrawPrimitive m, NVNbufferAddress a) {
    *REC(c, OP_DRAW, p_draw) = (p_draw){.prim=m,.instances=1,.ind=a+16};
}

// Device: combined texture handle = texture id | sampler id << 20 (same encoding as the separate handles)
NVN(nvnDeviceGetTextureHandle, NVNtextureHandle, const NVNdevice *d, int tex, int samp) { (void)d; return (NVNtextureHandle)((uint64_t)(uint32_t)tex | (uint64_t)(uint32_t)samp << 20); }
// Handle for texel fetches only (Monster Hunter Rise): a fetch reads the texture descriptor and no sampler, so the handle is the texture ID with sampler ID 0
NVN(nvnDeviceGetTexelFetchHandle, NVNtextureHandle, const NVNdevice *d, int tex) { (void)d; return (NVNtextureHandle)(uint64_t)(uint32_t)tex; }
// Convert the raw report (614.4 MHz ticks, nanoseconds on NVN2: nvn_timestamp.h) to ns on the same guest clock as GetCurrentTimestampInNanoseconds.
NVN(nvnDeviceGetTimestampInNanoseconds, uint64_t, const NVNdevice *d, const NVNcounterData *c) { (void)d; return nvn_timestamp_to_ns(c->timestamp); }
// Current GPU time (ns): the same clock as the counter timestamps -- the guest clock (guest_ns, nvn_mtl.m gpu_ticks)
NVN(nvnDeviceGetCurrentTimestampInNanoseconds, uint64_t, const NVNdevice *d) { (void)d; return guest_ns(); }
NVN(nvnDeviceRegisterFastClearColor, NVNboolean, NVNdevice *d, const float *c, NVNformat f) { (void)d; (void)c; (void)f; return 1; }
NVN(nvnDeviceRegisterFastClearColori, NVNboolean, NVNdevice *d, const int *c, NVNformat f) { (void)d; (void)c; (void)f; return 1; }
NVN(nvnDeviceRegisterFastClearColorui, NVNboolean, NVNdevice *d, const uint32_t *c, NVNformat f) { (void)d; (void)c; (void)f; return 1; }
// Same as the color one: a fast clear value is only a hint to the Tegra hardware (Tears of the Kingdom registers its depth clear at startup)
NVN(nvnDeviceRegisterFastClearDepth, NVNboolean, NVNdevice *d, float v) { (void)d; (void)v; return 1; }
// SDK 20.5.29's sdk+0x5d9db0 registers the low 8 bits in the device's six-entry fast-clear cache and returns whether a slot was available. As for color/depth,
// this is a hardware compression hint: Metal manages its clear representation, and the stencil contents come from the recorded clear commands, so every value is accepted.
NVN(nvnDeviceRegisterFastClearStencil, NVNboolean, NVNdevice *d, int v) { (void)d; (void)v; return 1; }
// NVN2 index-returning siblings of nvnDeviceRegisterFastClear* (SDK 20.5.15 sdk+0x5d5730..0x5d57e0): return a non-negative cache slot index (or -1 if full).
// Star Wars Outlaws (main+0x118b064..0x118b0c4) shifts (1 << idx) into a bitmask of registered depth/stencil clears; returning slot 0 satisfies the hint without limiting registrations.
NVN_NOPROTO(nvnDeviceRegisterFastClearColorIndex, int, NVNdevice *d, const float *c, NVNformat f) { (void)d; (void)c; (void)f; return 0; }
NVN_NOPROTO(nvnDeviceRegisterFastClearColoriIndex, int, NVNdevice *d, const int *c, NVNformat f) { (void)d; (void)c; (void)f; return 0; }
NVN_NOPROTO(nvnDeviceRegisterFastClearColoruiIndex, int, NVNdevice *d, const uint32_t *c, NVNformat f) { (void)d; (void)c; (void)f; return 0; }
NVN_NOPROTO(nvnDeviceRegisterFastClearDepthIndex, int, NVNdevice *d, float v) { (void)d; (void)v; return 0; }
NVN_NOPROTO(nvnDeviceRegisterFastClearStencilIndex, int, NVNdevice *d, int v, NVNformat f) { (void)d; (void)v; (void)f; return 0; }
// The size of the driver's cache for shaders it compiles from intermediate code (The Great Ace Attorney Chronicles sets 10 at startup); the host compiles nothing at run time
NVN(nvnDeviceSetIntermediateShaderCache, void, NVNdevice *d, int n) { (void)d; (void)n; }

// Window: the number of swap chain textures AcquireTexture hands out (window_active); a count outside 1 to the swap chain's own is a red line and means all of them
static int active_count(int n, int ntex, const char *who) {
    if (n < 1 || (ntex && n > ntex)) { LOG("[RED] %s %d of %d textures: all of them stay active", who, n, ntex); return 0; }
    if (!ntex) LOG("[nvn] %s %d", who, n); else if (n != ntex) LOG("[nvn] %s %d of %d textures", who, n, ntex);
    return n;
}
NVN_NOPROTO(nvnWindowBuilderSetNumActiveTextures, void, NVNwindowBuilder *b, int n) { WB(b)->nactive = active_count(n, WB(b)->ntex, "WindowBuilderSetNumActiveTextures"); }   // SetTextures may come after (ntex 0): window_active checks again
NVN_NOPROTO(nvnWindowBuilderGetNumActiveTextures, int, const NVNwindowBuilder *b) { return WB(b)->nactive > 0 ? WB(b)->nactive : WB(b)->ntex; }
NVN_NOPROTO(nvnWindowSetNumActiveTextures, void, NVNwindow *w, int n) { win_t *o = (win_t *)w; o->nactive = active_count(n, o->ntex, "WindowSetNumActiveTextures"); }
NVN_NOPROTO(nvnWindowGetNumActiveTextures, int, const NVNwindow *w) { return window_active((const win_t *)w); }

// Command buffer memory usage: record bytes written in this recording (accumulated across segments; control entries are counted by GetControlMemoryUsed); the memory callback switch is ignored.
// It used to be cur - begin: once a recording overflowed into a host segment, cur is in host memory (an address below the guest begin) and it returned 0. SMBW asks for this value after recording each material setup handle,
// and on 0 (with control memory also 0) treats the recording as empty and marks the handle invalid (from main+0x4bb6c it clears bit 0 of the material entry +0x50); later draws no longer CALL it and inherit the previous object's vertex buffers / textures:
// on the iPhone a batch of draws on odd frames of the opening course fetched vertices out of bounds, giving huge triangles and NaN (black band, black-edged glow, grey stripes). Without overflow the accumulated value equals cur - begin.
// As in NVN, the count runs from the start of the command memory the game last added (AddCommandMemory), not from BeginRecording: Fire Emblem: Three Houses adds one 16 MB chunk of a ring to its main
// command buffer and records every frame into it; its memory callback (main+0x9ca960) takes chunk start + used as the position the GPU has reached and frees the ring up to there when the frame's fence
// signals. Counted per recording, the position stayed at one frame's size (about 18 KB), the ring never freed past it, and after the first 16 MB (about 15 s) the callback waited for ring space forever
NVN(nvnCommandBufferGetCommandMemoryUsed, size_t, const NVNcommandBuffer *c) { const cmd_t *m = (const cmd_t *)c;
    return m->begin ? (size_t)m->used : 0; }
// Control memory: the entries written into the last block, and those still waiting to be written (ctl_q)
static size_t ctl_used_now(const cmd_t *o) { size_t u = o->ctl_used + 8u * (size_t)(!!o->ctl_q[0] + !!o->ctl_q[1]); return u < o->ctl_size ? u : o->ctl_size; }
NVN(nvnCommandBufferGetControlMemoryUsed, size_t, const NVNcommandBuffer *c) { return ctl_used_now((const cmd_t *)c); }
NVN(nvnCommandBufferGetControlMemoryFree, size_t, const NVNcommandBuffer *c) { const cmd_t *o = (const cmd_t *)c; return o->ctl_size - ctl_used_now(o); }
NVN(nvnCommandBufferGetControlMemorySize, size_t, const NVNcommandBuffer *c) { return ((const cmd_t *)c)->ctl_size; }
// Free bytes of the command memory (DRAGON QUEST XI S, Unreal Engine 4.18): what is left in the current segment
NVN(nvnCommandBufferGetCommandMemoryFree, size_t, const NVNcommandBuffer *c) { const cmd_t *m = (const cmd_t *)c; return m->cur && m->end > m->cur ? (size_t)(m->end - m->cur) : 0; }
// Size, as in NVN: the bytes the game last passed to AddCommandMemory (cmd_size), which only the game's own AddCommandMemory changes. Super Smash Bros. Ultimate sorts a pool of
// command buffers by it while another thread records into them: it used to be used + free summed per call, which records tore within one sort.
// docs/reference/nvn-objects.md, "GetCommandMemorySize read while another thread records"
NVN(nvnCommandBufferGetCommandMemorySize, size_t, const NVNcommandBuffer *c) { return __atomic_load_n(&((const cmd_t *)c)->cmd_size, __ATOMIC_RELAXED); }
// Whether the driver calls the out-of-memory callback (command or control memory). On hardware a game that turns it off gives enough memory up front and the callback never runs;
// the host records more than the driver, so when the game's memory runs out it still calls the callback the game set (cmd_alloc, ctl_put) rather than lending memory of its own,
// which for control memory is never reclaimed. Trails in the Sky 2nd Chapter turns the control memory callback off
NVN_NOPROTO(nvnCommandBufferSetCommandMemoryCallbackEnabled, void, NVNcommandBuffer *c, uint32_t on) { (void)c; (void)on; }
NVN_NOPROTO(nvnCommandBufferSetControlMemoryCallbackEnabled, void, NVNcommandBuffer *c, uint32_t on) { (void)c; (void)on; }

// nvnProgramSetShadersExt (NVN 55): each stage is 0x18 bytes = NVNshaderData{data, control} + one 8-byte extension field (filled from SMBW main 0x1074ff0).
// The host identifies stages by the control section and does not use the extension field: convert to plain NVNshaderData and hand it to SetShaders.
typedef struct { NVNbufferAddress data; const void *control; uint64_t ext; } shader_data_ext;
NVN_NOPROTO(nvnProgramSetShadersExt, NVNboolean, NVNprogram *p, int n, const shader_data_ext *sd) {
    if (n < 0 || n > 6) { LOG("[RED] ProgramSetShadersExt stage count %d", n); return 0; }
    NVNshaderData plain[6];
    for (int i = 0; i < n; i++) { plain[i].data = sd[i].data; plain[i].control = sd[i].control; if (sd[i].ext) ONCE_LOG("ProgramSetShadersExt extension field nonzero (%#llx): unused by the host", (unsigned long long)sd[i].ext); }
    return h_nvnProgramSetShaders(p, n, plain);
}

// NVN2 program builders retain the caller's arrays until initialization. Keep
// raster state in prog_t unchanged; the backend owns RT catalogs by real serial.
typedef struct {
    NVNdevice *dev;
    const NVNshaderData *sd, *rt;
    int n, nrt;
    uint32_t trace_depth, callable_depth, flags;
} prog_builder_t;
_Static_assert(sizeof(prog_builder_t)<=0x48,"program builder exceeds verified caller storage");
NVN(nvnProgramBuilderSetDefaults, void, void *b) {
    prog_builder_t *o=b;NVNdevice *dev=o->dev;memset(o,0,sizeof *o);o->dev=dev;
    o->trace_depth=2;o->callable_depth=2; // SDK defaults; the depth-one backend must validate its supported subset.
}
NVN(nvnProgramBuilderSetDevice, void, void *b, NVNdevice *d) { ((prog_builder_t *)b)->dev=d; }
NVN(nvnProgramBuilderGetDevice, NVNdevice *, const void *b) { return ((const prog_builder_t *)b)->dev; }
NVN(nvnProgramBuilderSetShaders, void, void *b, int n, const NVNshaderData *sd) { ((prog_builder_t *)b)->n=n;((prog_builder_t *)b)->sd=sd; }
NVN(nvnProgramBuilderGetShaderCount, int, const void *b) { return ((const prog_builder_t *)b)->n; }
NVN(nvnProgramBuilderGetShaders, const NVNshaderData *, const void *b) { return ((const prog_builder_t *)b)->sd; }
NVN(nvnProgramBuilderSetRayTracingModules, void, void *b, int n, const NVNshaderData *sd) { ((prog_builder_t *)b)->nrt=n;((prog_builder_t *)b)->rt=sd; }
NVN(nvnProgramBuilderGetRayTracingModuleCount, int, const void *b) { return ((const prog_builder_t *)b)->nrt; }
NVN(nvnProgramBuilderGetRayTracingModuleData, const NVNshaderData *, const void *b) { return ((const prog_builder_t *)b)->rt; }
NVN(nvnProgramBuilderSetMaxTraceRecursionDepth, void, void *b, uint32_t depth) { ((prog_builder_t *)b)->trace_depth=depth; }
NVN(nvnProgramBuilderGetMaxTraceRecursionDepth, uint32_t, const void *b) { return ((const prog_builder_t *)b)->trace_depth; }
NVN(nvnProgramBuilderSetMaxCallableRecursionDepth, void, void *b, uint32_t depth) { ((prog_builder_t *)b)->callable_depth=depth; }
NVN(nvnProgramBuilderGetMaxCallableRecursionDepth, uint32_t, const void *b) { return ((const prog_builder_t *)b)->callable_depth; }
NVN(nvnProgramBuilderSetProgramRayTracingFlags, void, void *b, uint32_t flags) { ((prog_builder_t *)b)->flags=flags; }
NVN(nvnProgramBuilderGetProgramRayTracingFlags, uint32_t, const void *b) { return ((const prog_builder_t *)b)->flags; }
NVN(nvnProgramInitializeFromBuilder, NVNboolean, NVNprogram *p, const void *b) {
    const prog_builder_t *o = (const prog_builder_t *)b;
    if (o->n<0 || o->n>6 || o->nrt<0 || (o->n && !o->sd) || (o->nrt && !o->rt) || (o->n && o->nrt)) {
        LOG("[RED] invalid or mixed raster/RT program builder: shaders=%d modules=%d",o->n,o->nrt);return 0;
    }
    if (!h_nvnProgramInitialize(p,o->dev)) return 0;
    if (!o->nrt) return !o->n || h_nvnProgramSetShaders(p,o->n,o->sd);
    pthread_mutex_lock(&g_sub_mu);
    int ok=mtl_rt_program_set((prog_t *)p,o->nrt,o->rt,o->trace_depth,o->callable_depth,o->flags);
    if (ok && !((prog_t *)p)->serial) { LOG("[RED] RT backend initialized a program without a real serial");ok=0; }
    pthread_mutex_unlock(&g_sub_mu);
    if (ok) own_prog_record((const prog_t *)p);
    else program_track_device(p, NULL);
    return ok!=0;
}
NVN(nvnProgramGetShaderGroupHandle, void, const NVNprogram *p, nvn_rt_group group, void *out16) {
    pthread_mutex_lock(&g_sub_mu);
    mtl_rt_group_handle((const prog_t *)p,group.indices,out16);
    pthread_mutex_unlock(&g_sub_mu);
}
// Metal owns per-invocation private/threadgroup scratch directly, so guest NVN
// RT programs need no GPU-side scratch buffer allocation.
NVN_NOPROTO(nvnProgramGetScratchBytesPerWarp, uint64_t, const NVNprogram *p) { (void)p; return 0; }
// NVN2: sizing writes all requested results. CPU build/geometry descriptions are
// deliberately retained as pointers here and snapshotted at QueueSubmitCommands,
// matching the SDK control-record interpreter (not at recording or worker replay).
NVN_NOPROTO(nvnDeviceCalculateAccelerationStructureMemoryRequirements, void, const NVNdevice *d, const nvn_as_build *b, uint64_t *storage, uint64_t *scratch, uint64_t *update) {
    (void)d; mtl_as_sizes(b,storage,scratch,update);
}
NVN_NOPROTO(nvnCommandBufferBuildAccelerationStructures, void, NVNcommandBuffer *c, uint64_t count, const nvn_as_build *b, uint64_t npost, const nvn_as_post *post) {
    p_as_build *p=REC(c,OP_AS_BUILD,p_as_build);*p=(p_as_build){count,b,npost,post};
}
NVN_NOPROTO(nvnCommandBufferCopyAccelerationStructure, void, NVNcommandBuffer *c, uint64_t source, uint64_t destination) {
    p_as_copy *p=REC(c,OP_AS_COPY,p_as_copy);*p=(p_as_copy){source,destination,0,0};
}
NVN_NOPROTO(nvnCommandBufferCompactAccelerationStructure, void, NVNcommandBuffer *c, uint64_t source, uint64_t destination) {
    p_as_copy *p=REC(c,OP_AS_COPY,p_as_copy);*p=(p_as_copy){source,destination,1,0};
}
NVN_NOPROTO(nvnCommandBufferRelocateAccelerationStructure, void, NVNcommandBuffer *c, uint64_t address) {
    p_as_copy *p=REC(c,OP_AS_COPY,p_as_copy);*p=(p_as_copy){address,address,2,0};
}
NVN_NOPROTO(nvnCommandBufferBindAccelerationStructure, void, NVNcommandBuffer *c, int stage, int slot, uint64_t address) {
    p_bind_as *p=REC(c,OP_BIND_AS,p_bind_as);*p=(p_bind_as){(uint32_t)stage,(uint32_t)slot,address};
}
NVN_NOPROTO(nvnCommandBufferBindAccelerationStructures, void, NVNcommandBuffer *c, int stage, int first, int count, const uint64_t *addresses) {
    if(stage<0 || stage>=9 || first<0 || count<0 || first>32 || count>32-first || (count && !addresses))die("[RED] invalid acceleration-structure binding array");
    for(int i=0;i<count;i++)h_nvnCommandBufferBindAccelerationStructure(c,stage,first+i,addresses[i]);
}
// A queue NVN2 ties to a primary queue (Donkey Kong Bananza's second queue): the host executes every queue's submits in order on its one Metal queue, so the tie needs no work
NVN_NOPROTO(nvnQueueBuilderSetPrimaryQueue, void, NVNqueueBuilder *b, NVNqueue *primary) { (void)b; (void)primary; }

// NVN2's Z-cull compression hint for 32-bit float depth: Metal's depth buffers keep their own compression, so there is nothing to set (Fire Emblem Fortune's Weave)
NVN_NOPROTO(nvnCommandBufferSetZCullZF32CompressionEnable, void, NVNcommandBuffer *c, uint32_t on) { (void)c; (void)on; }

// ---------- Native images ----------
// A decoded video picture as a texture (nn::gs::NativeImageHandle → nvnNativeImage → nvnTextureInitializeFromNativeImage; Fire Emblem Fortune's Weave's movies, main+0x1900da8, RGBA8). These are not in
// the proc table: the game imports them by name from the sdk. The handle comes from nn::codec's pool (hle_codec_video.c), which keeps the picture as RGBA in the game's pool memory: a linear texture
// over a memory pool of that memory then reads each new picture with no upload
__attribute__((weak)) int dm_native_image(uint32_t handle, uint8_t **mem, uint64_t *size, uint32_t *w, uint32_t *h, uint32_t *stride) { (void)handle; (void)mem; (void)size; (void)w; (void)h; (void)stride; return 0; }   // hle_codec_video.c; graphics unit tests have no decoder
typedef struct { NVNdevice *dev; uint32_t handle; NVNformat format; } native_builder_t;   // the game gives the builder 0x100 bytes
typedef struct { NVNdevice *dev; uint32_t handle; NVNformat format; uint32_t has_pool; NVNmemoryPool pool; } native_image_t;   // and the image 0x200 (main+0x1900de0: its texture is 0x200 further on)
_Static_assert(sizeof(native_image_t) <= 0x200, "the game's NVNnativeImage");
HLE_FORCE("_Z32nvnNativeImageBuilderSetDefaultsP21NVNnativeImageBuilder", "native images are the host's", void, h_ni_defaults, native_builder_t *b) { NVNdevice *d = b->dev; memset(b, 0, sizeof *b); b->dev = d; }   // the game sets the device first
HLE_FORCE("_Z30nvnNativeImageBuilderSetDeviceP21NVNnativeImageBuilderP9NVNdevice", "native images are the host's", void, h_ni_device, native_builder_t *b, NVNdevice *d) { b->dev = d; }
HLE_FORCE("_Z41nvnNativeImageBuilderSetNativeImageHandleP21NVNnativeImageBuilderN2nn2gs17NativeImageHandleE", "native images are the host's", void, h_ni_handle, native_builder_t *b, uint32_t h) { b->handle = h; }
HLE_FORCE("_Z40nvnNativeImageBuilderSetMemoryPermissionP21NVNnativeImageBuilder30NVNnativeImageMemoryPermission", "native images are the host's: the permission has no meaning there", void, h_ni_perm, native_builder_t *b, int p) { (void)b; (void)p; }
HLE_FORCE("_Z30nvnNativeImageBuilderSetFormatP21NVNnativeImageBuilder9NVNformat", "native images are the host's", void, h_ni_format, native_builder_t *b, NVNformat f) { b->format = f; }
HLE_FORCE("_Z24nvnNativeImageInitializeP14NVNnativeImagePK21NVNnativeImageBuilder", "native images are the host's", NVNboolean, h_ni_init, native_image_t *i, const native_builder_t *b) {
    i->dev = b->dev; i->handle = b->handle; i->format = b->format; i->has_pool = 0;
    return 1;
}
HLE_FORCE("_Z22nvnNativeImageFinalizeP14NVNnativeImage", "native images are the host's", void, h_ni_fini, native_image_t *i) {
    if (i->has_pool) h_nvnMemoryPoolFinalize(&i->pool);
    i->has_pool = 0;
}
HLE_FORCE("_Z35nvnTextureInitializeFromNativeImageP10NVNtextureP14NVNnativeImage", "a linear texture over the picture's memory", NVNboolean, h_ni_texture, NVNtexture *t, native_image_t *i) {
    uint8_t *mem; uint64_t size; uint32_t w, h, stride;
    if (!dm_native_image(i->handle, &mem, &size, &w, &h, &stride)) { LOG("[RED] nvnTextureInitializeFromNativeImage: handle %#x names no picture", i->handle); return 0; }
    if (!i->has_pool) {
        NVNmemoryPoolBuilder pb; h_nvnMemoryPoolBuilderSetDefaults(&pb); h_nvnMemoryPoolBuilderSetDevice(&pb, i->dev); h_nvnMemoryPoolBuilderSetStorage(&pb, mem, size);
        h_nvnMemoryPoolBuilderSetFlags(&pb, NVN_MEMORY_POOL_FLAGS_CPU_UNCACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED);
        if (!h_nvnMemoryPoolInitialize(&i->pool, &pb)) return 0;
        i->has_pool = 1;
    }
    NVNtextureBuilder tb; h_nvnTextureBuilderSetDefaults(&tb); h_nvnTextureBuilderSetDevice(&tb, i->dev);
    h_nvnTextureBuilderSetTarget(&tb, NVN_TEXTURE_TARGET_2D); h_nvnTextureBuilderSetFormat(&tb, i->format); h_nvnTextureBuilderSetSize2D(&tb, (int)w, (int)h); h_nvnTextureBuilderSetLevels(&tb, 1);
    h_nvnTextureBuilderSetFlags(&tb, NVN_TEXTURE_FLAGS_LINEAR); h_nvnTextureBuilderSetStride(&tb, stride); h_nvnTextureBuilderSetStorage(&tb, &i->pool, 0);
    return h_nvnTextureInitialize(t, &tb);
}

// ---------- NVN2's DLSS ----------
// A Switch 2 game calls DLSS through NVN itself (Fire Emblem Fortune's Weave's gfxa::TaskDLSS: main+0x1913b48 makes the network, main+0xb70f00 evaluates it): a neural network on NVIDIA's GPU, with
// no counterpart here. The replay takes MetalFX's temporal scaler (nvn_mtl.m dlss_eval), which wants the same things: colour, depth, motion vectors at the input's size, the jitter and a history reset.
// The builder and the parameters are packed in place: the game's builder is 0x108 bytes of its stack frame, and the parameters hold no more than the driver's own, which keeps the same fields for
// its getters. The network's texture IDs and storage are the driver's own needs, which the scaler does not have, so they are taken and dropped
// The builder and the network (dlss_builder_t, dlss_net_t) are in nvn_obj.h: the network keeps what it was built with and a serial, in the 0x800 bytes the game gives it
typedef struct { const NVNtexture *tex[DLSS_TEXTURES]; int32_t iw, ih, base[DLSS_TEXTURES][2]; float mv[2], jitter[2], pre_exposure; uint32_t reset; } dlss_params_t;
static inline int dlss_ceil_div(int v, int d) { return (v + d - 1) / d; }
// The output is this many times the input, by the builder's method (read from the game's choice at main+0x1913c24: output / input of 2 and under is 0, 3 is 1, 1 is 2)
static int dlss_factor(int method) { return method == 1 ? 3 : method == 2 ? 1 : 2; }
NVN_NOPROTO(nvnDlssNetworkBuilderSetDefaults, void, dlss_builder_t *b) { memset(b, 0, sizeof *b); b->max_entries = 1; }
NVN_NOPROTO(nvnDlssNetworkBuilderSetDevice, void, dlss_builder_t *b, NVNdevice *d) { (void)b; (void)d; }
// Skyrim reads both dimensions and the preset before deciding whether to rebuild an existing network.
NVN_NOPROTO(nvnDlssNetworkBuilderSetOutputResolution, void, dlss_builder_t *b, int w, int h) { b->w = w; b->h = h; }
NVN_NOPROTO(nvnDlssNetworkBuilderGetOutputResolution, void, const dlss_builder_t *b, int *w, int *h) {
    if (w) *w = b->w;
    if (h) *h = b->h;
}
NVN_NOPROTO(nvnDlssNetworkBuilderSetMethod, void, dlss_builder_t *b, int m) { b->method = m; }
NVN_NOPROTO(nvnDlssNetworkBuilderGetMethod, int, const dlss_builder_t *b) { return b->method; }
NVN_NOPROTO(nvnDlssNetworkBuilderSetPreset, void, dlss_builder_t *b, int p) { b->preset = p; }
NVN_NOPROTO(nvnDlssNetworkBuilderGetPreset, int, const dlss_builder_t *b) { return b->preset; }
NVN_NOPROTO(nvnDlssNetworkBuilderSetFlags, void, dlss_builder_t *b, uint32_t f) { b->flags = f; }
NVN_NOPROTO(nvnDlssNetworkBuilderGetFlags, uint32_t, const dlss_builder_t *b) { return b->flags; }
NVN_NOPROTO(nvnDlssNetworkBuilderSetMaxEvaluationEntries, void, dlss_builder_t *b, int n) { b->max_entries = n; }
NVN_NOPROTO(nvnDlssNetworkBuilderGetMaxEvaluationEntries, int, const dlss_builder_t *b) { return b->max_entries; }
NVN_NOPROTO(nvnDlssNetworkBuilderSetTextureIDs, void, dlss_builder_t *b, const void *pool, const int *ids, int n) { (void)b; (void)pool; (void)ids; (void)n; }
NVN_NOPROTO(nvnDlssNetworkBuilderSetStorage, void, dlss_builder_t *b, void *mem, size_t n) { (void)b; (void)mem; (void)n; }
NVN_NOPROTO(nvnDlssNetworkBuilderGetStorageSize, size_t, const dlss_builder_t *b) { (void)b; return 0x1000; }   // the scaler keeps its memory on the Mac's side; a page, for a game that allocates what it is told
// The arguments: the optimal input size, then the smallest and the largest input the network takes, then the sharpness (not NGX's NGX_DLSS_GET_OPTIMAL_SETTINGS order, which has the largest
// first). Xenoblade Chronicles 2's Switch 2 program shows it: it stores the fourth and fifth arguments as the lower bound and the sixth and seventh as the upper one, and its evaluation
// (main+0x8ee0e0) returns before nvnCommandBufferEvaluateDlss unless lower <= input <= upper in both axes. It renders 1024x576 into its 1536x864 network (method 0); when this answered one
// size per method (768x432 for all three), it never evaluated DLSS, its upscaler read an output nothing wrote, and the title and every 3D frame reached the window black. The order
// rests on that game alone: Fire Emblem Fortune's Weave stores the values (main+0x1913cfc) but checks no bound.
// The range is this host's choice from DLSS's modes, not NVIDIA's driver's: down to a third of the output (ultra performance), up to the output itself (DLAA). MetalFX's temporal
// scaler stands in at any scale in it, and an input that changes size in the same textures keeps its scaler (nvn_mtl.m dlss_scaler_for); the optimal size stays the method's
// (0: 2x, 1: 3x, 2: 1x)
NVN_NOPROTO(nvnDlssNetworkBuilderGetOptimalSettings, NVNboolean, const dlss_builder_t *b, int *ow, int *oh, int *minw, int *minh, int *maxw, int *maxh, float *sharp) {
    int f = dlss_factor(b->method);
    if (ow) *ow = dlss_ceil_div(b->w, f);
    if (oh) *oh = dlss_ceil_div(b->h, f);
    if (minw) *minw = dlss_ceil_div(b->w, 3);
    if (minh) *minh = dlss_ceil_div(b->h, 3);
    if (maxw) *maxw = b->w;
    if (maxh) *maxh = b->h;
    if (sharp) *sharp = 0;
    return 1;
}
NVN_NOPROTO(nvnDlssNetworkInitialize, NVNboolean, dlss_net_t *n, const dlss_builder_t *b) {
    n->b = *b; n->serial = nvn_new_serial();   // a serial of its own: a network made again in the same memory is another network to the replay, with a scaler and a history of its own
    LOG("[nvn] DLSS network %dx%d, method %d (input 1/%d), preset %d, flags %#x: MetalFX's temporal scaler stands in", b->w, b->h, b->method, dlss_factor(b->method), b->preset, b->flags);
    return 1;
}
// Retires every cached MetalFX scaler for this network on the replay thread (behind the next submission's fence, nvn_mtl.m mtl_dlss_forget / dlss_retire_drain)
NVN_NOPROTO(nvnDlssNetworkFinalize, void, dlss_net_t *n) {
    if (n && n->serial) { mtl_dlss_forget(n->serial); n->serial = 0; }
}
// NVN2 resizes an existing DLSS network's output resolution in place (Star Fox resizes its 1920x1080 network to 768x432 / 960x540 at start). Keep n->b.w / n->b.h current so
// EvaluateDlss records the active output extent (and dlss_scaler_for sizes MetalFX to it instead of the backing texture, which can be larger than the network output).
NVN_NOPROTO(nvnDlssNetworkResize, NVNboolean, dlss_net_t *n, int w, int h) {
    if (n && w > 0 && h > 0) { n->b.w = w; n->b.h = h; }
    static int once; if (!once++) LOG("[nvn] DLSS network resized to %dx%d", w, h);
    return 1;
}
NVN_NOPROTO(nvnDlssParametersSetDefaults, void, dlss_params_t *p) { memset(p, 0, sizeof *p); p->pre_exposure = 1; p->mv[0] = p->mv[1] = 1; }
static void dlss_set_tex(dlss_params_t *p, int k, const NVNtexture *t, const NVNtextureView *v) {
    p->tex[k] = t;
    if (v) ONCE_LOG("[RED] DLSS parameter %d given a texture view: the whole texture is used", k);
}
NVN_NOPROTO(nvnDlssParametersSetInputColor, void, dlss_params_t *p, const NVNtexture *t, const NVNtextureView *v) { dlss_set_tex(p, DLSS_COLOR, t, v); }
NVN_NOPROTO(nvnDlssParametersSetDepth, void, dlss_params_t *p, const NVNtexture *t, const NVNtextureView *v) { dlss_set_tex(p, DLSS_DEPTH, t, v); }
NVN_NOPROTO(nvnDlssParametersSetMotionVectors, void, dlss_params_t *p, const NVNtexture *t, const NVNtextureView *v) { dlss_set_tex(p, DLSS_MOTION, t, v); }
NVN_NOPROTO(nvnDlssParametersSetOutputColor, void, dlss_params_t *p, const NVNtexture *t, const NVNtextureView *v) { dlss_set_tex(p, DLSS_OUTPUT, t, v); }
NVN_NOPROTO(nvnDlssParametersSetBiasCurrentColorMask, void, dlss_params_t *p, const NVNtexture *t, const NVNtextureView *v) { dlss_set_tex(p, DLSS_BIAS, t, v); }
NVN_NOPROTO(nvnDlssParametersSetExposureTexture, void, dlss_params_t *p, const NVNtexture *t, const NVNtextureView *v) { dlss_set_tex(p, DLSS_EXPOSURE, t, v); }
NVN_NOPROTO(nvnDlssParametersSetInputSubrectangleSize, void, dlss_params_t *p, int w, int h) { p->iw = w; p->ih = h; }
NVN_NOPROTO(nvnDlssParametersSetInputColorSubrectangleBase, void, dlss_params_t *p, int x, int y) { p->base[DLSS_COLOR][0] = x; p->base[DLSS_COLOR][1] = y; }
NVN_NOPROTO(nvnDlssParametersSetDepthSubrectangleBase, void, dlss_params_t *p, int x, int y) { p->base[DLSS_DEPTH][0] = x; p->base[DLSS_DEPTH][1] = y; }
NVN_NOPROTO(nvnDlssParametersSetMotionVectorSubrectangleBase, void, dlss_params_t *p, int x, int y) { p->base[DLSS_MOTION][0] = x; p->base[DLSS_MOTION][1] = y; }
NVN_NOPROTO(nvnDlssParametersSetOutputSubrectangleBase, void, dlss_params_t *p, int x, int y) { p->base[DLSS_OUTPUT][0] = x; p->base[DLSS_OUTPUT][1] = y; }
NVN_NOPROTO(nvnDlssParametersSetBiasCurrentColorSubrectangleBase, void, dlss_params_t *p, int x, int y) { p->base[DLSS_BIAS][0] = x; p->base[DLSS_BIAS][1] = y; }
NVN_NOPROTO(nvnDlssParametersSetMotionVectorScale, void, dlss_params_t *p, float x, float y) { p->mv[0] = x; p->mv[1] = y; }
NVN_NOPROTO(nvnDlssParametersSetJitterOffset, void, dlss_params_t *p, float x, float y) { p->jitter[0] = x; p->jitter[1] = y; }
NVN_NOPROTO(nvnDlssParametersSetPreExposure, void, dlss_params_t *p, float e) { p->pre_exposure = e; }
NVN_NOPROTO(nvnDlssParametersSetHistoryReset, void, dlss_params_t *p, uint32_t on) { p->reset = on & 0xff; }   // an NVNboolean: only its low 8 bits are the guest's
NVN_NOPROTO(nvnDlssParametersSetEvaluationIndex, void, dlss_params_t *p, int i) { (void)p; (void)i; }   // which of the network's frames in flight: the replay runs them in order
NVN_NOPROTO(nvnCommandBufferEvaluateDlss, void, NVNcommandBuffer *c, const dlss_net_t *n, const dlss_params_t *p) {
    p_dlss *o = REC_SNAP(c, OP_DLSS, p_dlss, DLSS_TEXTURES);
    for (int k = 0; k < DLSS_TEXTURES; k++) {
        o->tex[k] = tex_snap(o, SNAP_OFF(p_dlss), k, p->tex[k], (uint64_t)__builtin_return_address(0));
        memcpy(o->base[k], p->base[k], sizeof o->base[k]);
    }
    o->net = n->serial; o->iw = p->iw; o->ih = p->ih; o->ow = n->b.w; o->oh = n->b.h; o->flags = n->b.flags;
    memcpy(o->mv, p->mv, sizeof o->mv); memcpy(o->jitter, p->jitter, sizeof o->jitter); o->pre_exposure = p->pre_exposure; o->reset = p->reset != 0;
}
// NVN2 push constants: (command buffer, block, byte offset, size, data). The bytes form a constant block of the graphics stages or of compute, which their shaders read
// as c[24] (DMSH_PUSH_BANK; NVN2 compute's own c0 layout starts with them, which the translator maps there). Donkey Kong Bananza's upscaler pushes (1 / w, 1 / h, w, h) of its
// target for its graphics passes, and two integer rectangles (source, destination) for its compute network. The other blocks hold what the game chooses (dmsh_abi.h DMSH_PUSH_BLOCKS),
// which every stage of the group reads as bank c[24 + block]: PRAGMATA's compute reads {address, size} entries from block 1 (1 to 3 at offset 0, before its dispatches), at
// DMSH_PUSH_SIZE in c[24]; with it taken for block 0, its persistent compute shaders spun on a work counter in the wrong buffer and the GPU never finished its first 3D frame.
// PRAGMATA pushes its vertex stage's entries into block 1, its mesh stage's into block 2 and its pixel stage's into block 5 (blocks 2 to 5 dropped, the objects of its visibility
// buffer drew black); Cyberpunk 2077 pushes an 8-byte address into block 7 of both groups
static void push_const(NVNcommandBuffer *c, int compute, uint64_t w, uint64_t off, uint64_t n, const void *data) {
    const uint64_t blocks = DMSH_PUSH_BLOCKS;
    if (w >= blocks) { static int once; if (!once++) LOG("[RED] %s push constants into block %llu (%#llx + %#llx): the host keeps %llu, dropped", compute ? "compute" : "graphics", (unsigned long long)w, (unsigned long long)off, (unsigned long long)n, (unsigned long long)blocks); return; }
    if (off > DMSH_PUSH_SIZE || n > DMSH_PUSH_SIZE - off || !data) { static int k; if (k++ < 8) LOG("[RED] push constants at %#llx + %#llx: beyond the host's %#x-byte block, dropped", (unsigned long long)off, (unsigned long long)n, DMSH_PUSH_SIZE); return; }
    p_push_const *r = RECN(c, OP_PUSH_CONST, p_push_const, data, n); r->compute = (uint16_t)compute; r->offset = (uint16_t)(w * DMSH_PUSH_SIZE + off); r->size = (uint32_t)n; memcpy(r->data, data, n);
}
NVN_NOPROTO(nvnCommandBufferPushGraphicsConstants, void, NVNcommandBuffer *c, uint64_t w, uint64_t off, uint64_t n, const void *data) { push_const(c, 0, w, off, n, data); }
NVN_NOPROTO(nvnCommandBufferPushComputeConstants, void, NVNcommandBuffer *c, uint64_t w, uint64_t off, uint64_t n, const void *data) { push_const(c, 1, w, off, n, data); }
// NVN2 command buffer modes Donkey Kong Bananza sets on every command buffer it begins: they tune how the GPU's front end runs the commands (whether compute may overlap the next
// work, how geometry is processed, how commands are recorded), not what they produce. The host records and replays every command in order on Metal, so none changes its result.
// Logged once each with the first value; open: what the values select on the console
// NVN2's driver writes the mode into the 3D class's SET_PROVOKING_VERTEX (method 0x1684: 0x800005a1 | mode << 16, PRAGMATA's sdk 0x60b690), where 0 is FIRST and 1 is LAST.
// Metal's flat interpolation takes the first vertex of each primitive, so FIRST is what the host draws; LAST has no Metal setting
NVN_NOPROTO(nvnCommandBufferSetProvokingVertexMode, void, NVNcommandBuffer *c, int mode) {
    (void)c; if (mode) { static int once; if (!once++) LOG("[RED] nvnCommandBufferSetProvokingVertexMode %d (the last vertex): Metal's flat values come from the first vertex", mode); }
}
// NVN2's driver writes the flag into 3D method 0x10b0, which the class headers list as a reserved software method (clb197.h, clc797.h: SET_RESERVED_SW_METHOD03) and the Tegra
// kernel driver handles as SET_BES_CROP_DEBUG4 (nvgpu gr_gp10b_set_bes_crop_debug4): bit 0 selects what a floating-point blend result that overflows becomes, infinity (0,
// CLAMP_FP_BLEND_TO_INF) or the format's largest finite value (1, CLAMP_FP_BLEND_TO_MAXVAL; the register's clamp_fp_blend field). Metal has no such setting: a blend result
// above a float target's range is stored as infinity, which is mode 0. Mode 1 would take a read of the target in every blending pixel shader to clamp the result there;
// no frame has been seen to differ (PRAGMATA sets 1)
NVN_NOPROTO(nvnCommandBufferSetFloatBlendClamp, void, NVNcommandBuffer *c, uint32_t to_max) {
    (void)c; if (to_max) { static int once; if (!once++) LOG("[RED] nvnCommandBufferSetFloatBlendClamp %u (a float blend result that overflows becomes the largest finite value): Metal stores infinity", to_max); }
}
NVN_NOPROTO(nvnCommandBufferSetRecordingMode, void, NVNcommandBuffer *c, int mode) { (void)c; ONCE_LOG("nvnCommandBufferSetRecordingMode %d: the host records every command buffer alike", mode); }
NVN_NOPROTO(nvnCommandBufferSetGeometryProcessingMode, void, NVNcommandBuffer *c, int mode) { (void)c; ONCE_LOG("nvnCommandBufferSetGeometryProcessingMode %d: no effect on Metal", mode); }
NVN_NOPROTO(nvnCommandBufferSetComputeWorkloadPriority, void, NVNcommandBuffer *c, int a, int b) { (void)c; ONCE_LOG("nvnCommandBufferSetComputeWorkloadPriority %d %d: Metal runs compute in submission order, with no priority", a, b); }
NVN_NOPROTO(nvnCommandBufferSetComputeOverlapMode, void, NVNcommandBuffer *c, int mode) { (void)c; ONCE_LOG("nvnCommandBufferSetComputeOverlapMode %d: the host runs compute in submission order", mode); }
// NVIDIA's representative fragment test (GL_NV_representative_fragment_test, VK_NV_representative_fragment_test): enabled, the GPU may skip a primitive's fragments once one of
// them has passed, for draws made only for visibility (no colour or depth writes; occlusion queries, visibility buffers). Skipping is allowed, never required: Metal runs every
// fragment, which is a valid result of either setting (Resident Evil 4, v131072)
NVN_NOPROTO(nvnCommandBufferSetRepresentativeFragmentTest, void, NVNcommandBuffer *c, int enable) { (void)c; ONCE_LOG("nvnCommandBufferSetRepresentativeFragmentTest %d: Metal runs every fragment, which either setting allows", enable); }

// nvnProgramSetSampleShading (NVN 53+): whether the program's fragment shader runs once per sample of a multisampled target. Metroid Prime Remastered sets it on its programs
// (modes 0, 1 and 2, from CGraphicsDeviceContext's sample shading state). Metal has no such switch: a fragment function runs per sample when it reads the sample index ([[sample_id]],
// what PIXLD.MYINDEX translates to) or interpolates at a sample, and once per pixel otherwise, so the mode is not applied; on the single-sample targets met so far the two agree
NVN_NOPROTO(nvnProgramSetSampleShading, NVNboolean, NVNprogram *p, int mode) { (void)p; ONCE_LOG("nvnProgramSetSampleShading mode %d: Metal shades per sample only where the shader reads the sample index", mode); return 1; }

// ---------- Commands used by newer-SDK games (SMBW): most map onto existing record formats, the replay layer is unchanged ----------
// Singular / combined forms → plural / separate forms; state the replay layer does not have yet (conditional render, depth bounds, ...) is logged once and drawing continues (better to over-draw than to drop).
#include "../tex/nvn_deswizzle.h"

// Combined texture handle (texture id | sampler id << 20) is recorded into the texture slot as is: the replay layer takes the texture from the low 20 bits and the sampler from the high bits (nvn_mtl.m NVN_RB_SAMPT)
// One combined handle: recorded as the hardware lays the command out, the handle 16 bytes in, where Luigi's Mansion 3 patches it after recording (nvn_obj.h p_bind_tex1)
NVN(nvnCommandBufferBindTexture, void, NVNcommandBuffer *c, NVNshaderStage st, int i, NVNtextureHandle h) { st = st_host(st);
    if (!slots_bound("BindTexture", st, i, 1, NVN_SEPTEX_SLOT0 + DMSH_C2_SEP_SLOTS)) return;
    p_bind_tex1 *r = REC(c, OP_BIND_TEX1, p_bind_tex1); r->stage = st; r->slot = i; r->h = (uint64_t)h;
}
_Static_assert(offsetof(p_bind_tex1, h) == 8, "a single texture bind keeps its handle 16 bytes into the record (8 of header)");
NVN(nvnCommandBufferBindTextures, void, NVNcommandBuffer *c, NVNshaderStage st, int first, int n, const NVNtextureHandle *h) { st = st_host(st); bind_handles(c, OP_BIND_TEX, st, first, n, (const uint64_t *)h); }
// "Deferred" binding: the GPU reads the handles h points to when it executes this command, not at recording. The per-texture binding of The Legend of Zelda: Breath of the Wild's engine (main+0xec2e64) always uses it,
//   passing the address of the handle field in the texture sampler object with a count of 1; command blocks are recorded once and submitted repeatedly, and the handle is written / replaced afterwards. The host used to copy the handles at recording (mostly 0),
//   so every texture of the deferred lighting composite became the dummy texture 0 and the whole 3D picture was black. The address is recorded and the replay layer reads it when it reads the record (bh_fresh)
NVN_NOPROTO(nvnCommandBufferBindTexturesDeferred, void, NVNcommandBuffer *c, NVNshaderStage st, int first, int n, const NVNtextureHandle *h) { st = st_host(st);
    bind_handles_ex(c, OP_BIND_TEX, st, first, n, (const uint64_t *)h, 0, 1);
}
NVN(nvnCommandBufferBindImage, void, NVNcommandBuffer *c, NVNshaderStage st, int i, NVNimageHandle h) { st = st_host(st); uint64_t v = (uint64_t)h; bind_handles(c, OP_BIND_IMG, st, i, 1, &v); }
NVN(nvnCommandBufferBindVertexBuffer, void, NVNcommandBuffer *c, int i, NVNbufferAddress a, size_t n) { NVNbufferRange r = {a, n}; h_nvnCommandBufferBindVertexBuffers(c, i, 1, &r); }

// Draws
NVN(nvnCommandBufferDrawElements, void, NVNcommandBuffer *c, NVNdrawPrimitive pr, NVNindexType it, int n, NVNbufferAddress ib) { h_nvnCommandBufferDrawElementsInstanced(c, pr, it, n, ib, 0, 0, 1); }
NVN(nvnCommandBufferDrawElementsBaseVertex, void, NVNcommandBuffer *c, NVNdrawPrimitive pr, NVNindexType it, int n, NVNbufferAddress ib, int bv) { h_nvnCommandBufferDrawElementsInstanced(c, pr, it, n, ib, bv, 0, 1); }
NVN(nvnCommandBufferDrawArraysInstanced, void, NVNcommandBuffer *c, NVNdrawPrimitive pr, int first, int n, int bi, int inst) {
    rec_draw(c, (p_draw){pr, first, n, inst, bi});
}
// Indirect, as DrawArraysIndirect: the record at ind is read by the GPU (nvn_mtl.m draw)
// Indirect-count multi-draws (Monster Hunter Rise's GPU-driven scene: compute culling writes the draw records and a u32 count, then up to max draws are made from them; 1–49 per call,
// stride 20, the records and counts in its sparse virtual pool). Metal has no draw count read by the GPU, so small multi-draws become max ordinary indirect draws that carry the count's address
// and their index. A large call records the range once. Replay masks the argument records on the GPU, zeros past the count (nvn_mtl.m mdx_run). Both used to be empty, and the whole scene stayed undrawn
enum { MDI_INLINE = 7 };   // calls >= MDX_ICB_MIN (8) stay a single OP_MULTI_DRAW record for GPU ICB / range masking
NVN(nvnCommandBufferMultiDrawElementsIndirectCount, void, NVNcommandBuffer *c, NVNdrawPrimitive pr, NVNindexType it, NVNbufferAddress ib, NVNbufferAddress ind, NVNbufferAddress cnt, int max, ptrdiff_t stride) {
    if (max > MDI_INLINE) { *REC(c, OP_MULTI_DRAW, p_multi_draw) = (p_multi_draw){ind, cnt, ib, stride, max, pr, it}; return; }
    for (int i = 0; i < max; i++) rec_draw_idx(c, (p_draw_idx){pr, it, 0, 0, 0, 1, ib, ind + (uint64_t)i * (uint64_t)stride, cnt, i});
}
NVN(nvnCommandBufferMultiDrawArraysIndirectCount, void, NVNcommandBuffer *c, NVNdrawPrimitive pr, NVNbufferAddress ind, NVNbufferAddress cnt, int max, ptrdiff_t stride) {
    if (max > MDI_INLINE) { *REC(c, OP_MULTI_DRAW, p_multi_draw) = (p_multi_draw){ind, cnt, 0, stride, max, pr, -1}; return; }
    for (int i = 0; i < max; i++) rec_draw(c, (p_draw){pr, 0, 0, 1, 0, ind + (uint64_t)i * (uint64_t)stride, cnt, i});
}
// Whether the host can read n bytes at a guest address: outside a sparse virtual pool always; inside one only where pages are mapped (nvn_mtl.m reads multi-draw counts there)
int nvn_host_readable(uint64_t a, uint64_t n) {
    if (!atomic_load_explicit(&g_nvp_count, memory_order_acquire)) return 1;
    uint64_t span = n ? n : 1u;
    uint64_t end = span > UINT64_MAX - a ? UINT64_MAX : a + span;
    if (vpool_outside_bbox(a, end)) return 1;
    int ok = 1; os_unfair_lock_lock(&g_vp_mu);
    const struct vpool *v = vpool_find_locked(a);
    if (v) {
        uint64_t o = a - (uint64_t)(uintptr_t)v->base, cur = o, end = o + n; ok = (n == 0);
        if (n <= v->len && o <= v->len - n) {
            for (int r = 0; r < v->nrun && cur < end; r++) {
                if (v->run[r].hi <= cur) continue;
                if (v->run[r].lo > cur) break;
                cur = v->run[r].hi;
            }
            ok = cur >= end;
        }
    }
    os_unfair_lock_unlock(&g_vp_mu); return ok;
}
// Sparse virtual addresses alias physical pools, so guest ranges alone cannot
// prove copy independence.
static int vpool_virtual_overlap(uint64_t lo, uint64_t hi) {   // caller holds g_vp_mu
    int i = vpool_first_ending_after(lo);
    return i < g_nvp && (uint64_t)(uintptr_t)g_vp[i]->base < hi;
}
int nvn_sparse_alias(uint64_t lo, uint64_t hi) {
    if (hi <= lo || !atomic_load_explicit(&g_nvp_count, memory_order_acquire)) return 0;
    if (vpool_outside_bbox(lo, hi)) return 0;
    os_unfair_lock_lock(&g_vp_mu);
    int r = vpool_virtual_overlap(lo, hi);
    os_unfair_lock_unlock(&g_vp_mu); return r;
}
// Range-based GPU write tracking cannot prove a CPU read safe on either side
// of a sparse alias. Ordinary buffer ranges still use the normal write checks.
int nvn_sparse_read_alias(uint64_t lo, uint64_t hi) {
    if (hi <= lo || !atomic_load(&g_vp_gen)) return 0;
    os_unfair_lock_lock(&g_vp_mu);
    int r = g_vp_backing_n < 0 || vpool_virtual_overlap(lo, hi);
    if (!r) {
        int first = 0, end = g_vp_backing_n;
        while (first < end) {
            int mid = first + (end - first) / 2;
            if (g_vp_backing[mid].hi <= lo) first = mid + 1;
            else end = mid;
        }
        r = first < g_vp_backing_n && g_vp_backing[first].lo < hi;
    }
    os_unfair_lock_unlock(&g_vp_mu); return r;
}
// Normalize a range for byte-overlap checks. A split, unmapped or shadow
// range has no single backing span the caller can safely compare.
uint64_t nvn_sparse_backing_span(uint64_t addr, uint64_t size) {
    if (!addr || !size || size > UINT64_MAX - addr) return 0;
    if (!atomic_load_explicit(&g_nvp_count, memory_order_acquire)) return addr;
    if (vpool_outside_bbox(addr, addr + size)) return addr;
    uint64_t result = addr;
    os_unfair_lock_lock(&g_vp_mu);
    int i = vpool_first_ending_after(addr);
    if (i < g_nvp && (uint64_t)(uintptr_t)g_vp[i]->base < addr + size) {
        const struct vpool *v = g_vp[i];
        uint64_t base = (uint64_t)(uintptr_t)v->base;
        result = 0;
        if (addr >= base && addr - base < v->size && size <= v->size - (addr - base)) {
            uint64_t lo = addr - base, hi = lo + size;
            size_t sh = vshadow_first(v, lo);
            if (!(sh < v->nsh && v->sh[sh].voff < hi)) {
                size_t mi = vmap_first(v, lo);
                if (mi < v->nmaps && v->maps[mi].voff <= lo && v->maps[mi].vend >= hi)
                    result = v->maps[mi].phys + (lo - v->maps[mi].voff);
            }
        }
    }
    os_unfair_lock_unlock(&g_vp_mu);
    return result;
}
typedef struct { uint64_t lo, hi; } vphys_run;
// Collect physical backing runs for [addr, addr + size) under g_vp_mu using v->maps[].
// Returns 0..max_out for exact runs (0 = unmapped virtual range), or -1 if shadow-mapped,
// exceeding max_out disjoint runs, or crossing a virtual-pool boundary (conservative overlap).
static int vpool_collect_phys_locked(uint64_t addr, uint64_t size, vphys_run *out, int max_out, uint64_t *bb_lo, uint64_t *bb_hi) {
    int i = vpool_first_ending_after(addr);
    if (i >= g_nvp || (uint64_t)(uintptr_t)g_vp[i]->base >= addr + size) {
        out[0] = (vphys_run){addr, addr + size};
        *bb_lo = addr; *bb_hi = addr + size;
        return 1;
    }
    const struct vpool *v = g_vp[i];
    uint64_t base = (uint64_t)(uintptr_t)v->base;
    if (addr < base || addr - base > v->size || size > v->size - (addr - base)) return -1;
    uint64_t lo = addr - base, hi = lo + size;
    size_t sh = vshadow_first(v, lo);
    if (sh < v->nsh && v->sh[sh].voff < hi) return -1;
    int n = 0; uint64_t blo = UINT64_MAX, bhi = 0;
    for (size_t mi = vmap_first(v, lo); mi < v->nmaps && v->maps[mi].voff < hi; mi++) {
        uint64_t clo = v->maps[mi].voff < lo ? lo : v->maps[mi].voff;
        uint64_t chi = v->maps[mi].vend > hi ? hi : v->maps[mi].vend;
        uint64_t rlo = v->maps[mi].phys + (clo - v->maps[mi].voff);
        uint64_t rhi = rlo + (chi - clo);
        if (rlo < blo) blo = rlo;
        if (rhi > bhi) bhi = rhi;
        if (n > 0 && out[n - 1].hi == rlo) out[n - 1].hi = rhi;
        else if (n < max_out) out[n++] = (vphys_run){rlo, rhi};
        else return -1;
    }
    *bb_lo = blo; *bb_hi = bhi;
    return n;
}
enum { VOV_CACHE_RUNS = 16, VOV_CACHE_N = 128 };
typedef struct {
    uint64_t gen, addr, size;
    uint64_t bb_lo, bb_hi;
    int nruns;
    vphys_run runs[VOV_CACHE_RUNS];
} vov_cache_ent;
static _Thread_local vov_cache_ent g_vov_cache[VOV_CACHE_N];
static inline size_t vov_hash(uint64_t addr, uint64_t size) {
    return (size_t)(((addr >> 12) * 11400714819323198485ull) ^ ((size >> 12) * 0x9e3779b97f4a7c15ull)) & (VOV_CACHE_N - 1);
}
static inline const vov_cache_ent *vov_lookup(uint64_t addr, uint64_t size, uint64_t gen, vov_cache_ent *slot_out) {
    vov_cache_ent *e = &g_vov_cache[vov_hash(addr, size)];
    if (__builtin_expect(e->gen == gen && e->addr == addr && e->size == size, 1)) return e;
    os_unfair_lock_lock(&g_vp_mu);
    uint64_t cur = atomic_load_explicit(&g_vp_overlap_gen, memory_order_acquire);
    int n = vpool_collect_phys_locked(addr, size, slot_out->runs, VOV_CACHE_RUNS, &slot_out->bb_lo, &slot_out->bb_hi);
    os_unfair_lock_unlock(&g_vp_mu);
    slot_out->gen = cur; slot_out->addr = addr; slot_out->size = size; slot_out->nruns = n;
    *e = *slot_out;
    return slot_out;
}
// Whether [a, a + na) and [b, b + nb) overlap in virtual address or physical backing memory.
// Two disjoint virtual ranges in sparse pools only alias when they share physical backing pages.
int nvn_sparse_ranges_overlap(uint64_t a, uint64_t na, uint64_t b, uint64_t nb) {
    if (!na || !nb) return 0;
    if (na > UINT64_MAX - a || nb > UINT64_MAX - b) return 1;
    uint64_t a1 = a + na, b1 = b + nb;
    if (a < b1 && b < a1) return 1;
    if (!atomic_load_explicit(&g_nvp_count, memory_order_acquire)) return 0;
    if (vpool_outside_bbox(a, a1) && vpool_outside_bbox(b, b1)) return 0;
    uint64_t gen = atomic_load_explicit(&g_vp_overlap_gen, memory_order_acquire);
    vov_cache_ent tmp_a, tmp_b;
    const vov_cache_ent *ca = vov_lookup(a, na, gen, &tmp_a);
    if (ca->nruns < 0) return 1;
    if (!ca->nruns) return 0;
    if (vov_hash(a, na) == vov_hash(b, nb)) { tmp_a = *ca; ca = &tmp_a; }
    const vov_cache_ent *cb = vov_lookup(b, nb, gen, &tmp_b);
    if (cb->nruns < 0) return 1;
    if (!cb->nruns) return 0;
    if (ca->bb_hi <= cb->bb_lo || cb->bb_hi <= ca->bb_lo) return 0;
    for (int i = 0; i < ca->nruns; i++)
        for (int j = 0; j < cb->nruns; j++)
            if (ca->runs[i].lo < cb->runs[j].hi && cb->runs[j].lo < ca->runs[i].hi) return 1;
    return 0;
}
// Textures of a sparse pool, read through its page table (see the sparse pools above): whether a pool is one, a copy of a texture's bytes (unmapped pages read as 0; → bytes not mapped),
// whether its content may have changed since an upload (a mapping in its range newer than gen, or a physical page behind it written after the dirty-page stamp), and the write
// protection of the physical pages behind it (taken before an upload, as for any packaged texture)
static struct vpool *vpool_at(const void *pool, uint64_t a) {   // caller holds g_vp_mu
    struct vpool *v = pool ? ((const pool_t *)pool)->vp : NULL;
    return v && a >= (uint64_t)(uintptr_t)v->base && a < (uint64_t)(uintptr_t)v->base + v->size ? v : NULL;
}
int nvn_sparse_pool(const void *pool) { return pool && ((const pool_t *)pool)->vp; }   // no lock: set at Initialize, cleared at the first mapping (an aliased pool) or Finalize; called per texture lookup
uint64_t nvn_sparse_gen(void) { return atomic_load(&g_vp_gen); }
// The host ranges of the mapping requests after generation *seen, up to the current one, which *seen moves on to: → their count, or -1 when there are more than max or the record
// no longer holds them all (the caller then takes every sparse texture as changed). Under g_vp_mu, as a request's generation and range are written together
int nvn_sparse_notes(uint64_t *seen, uint64_t (*out)[2], int max) {
    os_unfair_lock_lock(&g_vp_mu);
    uint64_t now = atomic_load(&g_vp_gen); int n = 0;
    if (now - *seen > (uint64_t)max || now - *seen > VNOTE_N) n = -1;
    else for (uint64_t g = *seen + 1; g <= now; g++) {
        if (g_vnote[g % VNOTE_N].gen != g) { n = -1; break; }
        out[n][0] = g_vnote[g % VNOTE_N].lo; out[n][1] = g_vnote[g % VNOTE_N].hi; n++;
    }
    *seen = now; os_unfair_lock_unlock(&g_vp_mu); return n;
}
uint64_t nvn_sparse_shadow_gen(void) { return atomic_load(&g_vsh_gen); }
int nvn_sparse_shadow_notes(uint64_t *seen, uint64_t (*out)[2], int max) {
    os_unfair_lock_lock(&g_vp_mu);
    uint64_t now = atomic_load(&g_vsh_gen); int n = 0;
    if (now - *seen > (uint64_t)max || now - *seen > VNOTE_N) n = -1;
    else for (uint64_t g = *seen + 1; g <= now; g++) {
        if (g_vsh_note[g % VNOTE_N].gen != g) { n = -1; break; }
        out[n][0] = g_vsh_note[g % VNOTE_N].lo; out[n][1] = g_vsh_note[g % VNOTE_N].hi; n++;
    }
    *seen = now; os_unfair_lock_unlock(&g_vp_mu); return n;
}
int nvn_sparse_shadow_since(const void *pool, uint64_t a, uint64_t n, uint64_t stamp) {
    if (!n) return 0;
    os_unfair_lock_lock(&g_vp_mu);
    struct vpool *v = vpool_at(pool, a);
    int hit = 0;
    if (v && v->nsh) {
        uint64_t lo = a - (uint64_t)(uintptr_t)v->base, hi = n < v->size - lo ? lo + n : v->size;
        for (size_t k = vshadow_first(v, lo); k < v->nsh && v->sh[k].voff < hi && !hit; k++) {
            uint64_t s0 = (lo > v->sh[k].voff ? lo : v->sh[k].voff) & ~0xFFFull;
            uint64_t s1 = hi < v->sh[k].voff + v->sh[k].size ? hi : v->sh[k].voff + v->sh[k].size;
            for (uint64_t o = s0; o < s1; o += 0x1000) {
                const vpte *e = vpt_get(v, o);
                if (e && e->shadow && e->wst > stamp) { hit = 1; break; }
            }
        }
    }
    os_unfair_lock_unlock(&g_vp_mu);
    return hit;
}
uint64_t nvn_sparse_copy(const void *pool, void *dst, uint64_t a, uint64_t n) {
    os_unfair_lock_lock(&g_vp_mu); struct vpool *v = vpool_at(pool, a); uint64_t miss = 0;
    if (!v) { os_unfair_lock_unlock(&g_vp_mu); memset(dst, 0, n); return n; }
    for (uint64_t p = 0, o = a - (uint64_t)(uintptr_t)v->base; p < n;) {
        uint64_t at = o + p, k = 0x1000 - (at & 0xFFF); if (k > n - p) k = n - p;
        const vpte *e = at < v->size ? vpt_get(v, at) : NULL;
        if (e && e->phys) memcpy((uint8_t *)dst + p, vpte_mem(v, e, at) + (at & 0xFFF), k); else { memset((uint8_t *)dst + p, 0, k); miss += k; }
        p += k;
    }
    os_unfair_lock_unlock(&g_vp_mu); return miss;
}
// Runs of consecutive physical pages behind [a, a+n): fn on each (nonzero stops the walk and is returned), or 1 at the first page mapped after gen (gen ~0 = do not look).
// run_buffer_range gets the bytes of [a, a+n) alone, not the rest of its first and last page
static int run_written(const uint8_t *p, uint64_t n, uint64_t stamp);
static int run_buffer_range(const uint8_t *p, uint64_t n, uint64_t arg);
static int run_backing_hits(const uint8_t *p, uint64_t n, uint64_t arg);
static int vpt_walk_locked(const struct vpool *v, uint64_t a, uint64_t n, uint64_t gen, int (*fn)(const uint8_t *, uint64_t, uint64_t), uint64_t arg) {
    int r = 0;
    const uint8_t *rs = NULL, *re = NULL; uint64_t o = a - (uint64_t)(uintptr_t)v->base;
    for (uint64_t at = o & ~0xFFFull; at < o + n && at < v->size && !r; at += 0x1000) {
        const vpte *e = vpt_get(v, at);
        if (!e) { at |= (2u << 20) - 1; at -= 0xFFF; continue; }   // a leaf never mapped: skip its 2 MB
        if (gen != ~0ull && e->gen > gen) { r = 1; break; }
        if (!e->phys) continue;
        if (e->shadow) { if (fn == run_written && e->wst > arg) { r = 1; break; } continue; }   // shadow copy: its own stamp, not under physical dirty protection
        uint64_t b = 0, k = 0x1000;
        if (fn == run_buffer_range || fn == run_backing_hits) { if (at < o) b = o - at; if (k > o + n - at) k = o + n - at; }
        if (rs && e->phys + b == re) { re += k - b; continue; }
        if (rs) r = fn(rs, (uint64_t)(re - rs), arg);
        rs = e->phys + b; re = e->phys + k;
    }
    if (!r && rs) r = fn(rs, (uint64_t)(re - rs), arg);
    return r;
}
static int vpt_walk(const void *pool, uint64_t a, uint64_t n, uint64_t gen, int (*fn)(const uint8_t *, uint64_t, uint64_t), uint64_t arg) {
    os_unfair_lock_lock(&g_vp_mu); struct vpool *v = vpool_at(pool, a);
    int r = v ? vpt_walk_locked(v, a, n, gen, fn, arg) : 1;
    os_unfair_lock_unlock(&g_vp_mu); return r;
}
static int run_backing_hits(const uint8_t *p, uint64_t n, uint64_t arg) {
    nvn_buffer_range_test hits = *(nvn_buffer_range_test *)(uintptr_t)arg;
    return hits((uint64_t)(uintptr_t)p, n);
}
int nvn_sparse_backing_hits(const void *pool, uint64_t a, uint64_t n, nvn_buffer_range_test hits) {
    // The guest range covers shadow pages, which vpt_walk skips. The other pages may alias physical writes or writes through another virtual pool.
    return hits(a, n) || vpt_walk(pool, a, n, ~0ull, run_backing_hits, (uint64_t)(uintptr_t)&hits);
}
// A CPU read after a drain can compare its backing against the newer physical
// writes. The caller rejects writes through virtual mappings, and a shadow
// mapping retains the conservative wait.
int nvn_sparse_backing_address_hits(uint64_t a, uint64_t n, nvn_buffer_range_test hits) {
    if (!n || !atomic_load_explicit(&g_nvp_count, memory_order_acquire)) return 0;
    uint64_t hi = n > UINT64_MAX - a ? UINT64_MAX : a + n;
    if (vpool_outside_bbox(a, hi)) return 0;
    int found = 0;
    os_unfair_lock_lock(&g_vp_mu);
    int i = vpool_first_ending_after(a);
    if (i < g_nvp) {
        const struct vpool *v = g_vp[i];
        uint64_t base = (uint64_t)(uintptr_t)v->base;
        if (a < base) {
            if (n > base - a) found = 1;
        } else {
            uint64_t lo = a - base;
            size_t shadow = vshadow_first(v, lo);
            found = n > v->len - lo || (shadow < v->nsh && v->sh[shadow].voff < lo + n) ||
                    vpt_walk_locked(v, a, n, ~0ull, run_backing_hits, (uint64_t)(uintptr_t)&hits);
        }
    }
    os_unfair_lock_unlock(&g_vp_mu);
    return found;
}
static int run_buffer_range(const uint8_t *p, uint64_t n, uint64_t arg) {
    nvn_buffer_range_fn note = *(nvn_buffer_range_fn *)(uintptr_t)arg;
    note((uint64_t)(uintptr_t)p, n); return 0;
}
// Capture physical attribution with the copy, not at completion: an unmap drops the page-table entry immediately while its Metal buffer keeps the old physical pages alive.
void nvn_buffer_write_ranges(uint64_t a, uint64_t n, nvn_buffer_range_fn note) {
    if (!n) return;
    if (!atomic_load_explicit(&g_nvp_count, memory_order_acquire)) { note(a, n); return; }
    int sparse = 0, sh = 0;
    os_unfair_lock_lock(&g_vp_mu);
    struct vpool *v = NULL;
    if (!g_nvp_oversized) {
        struct vpool *cand = vpool_find_locked(a);
        if (cand && a - (uint64_t)(uintptr_t)cand->base < cand->size) v = cand;
    } else {
        for (int i = 0; i < g_nvp; i++) {
            uint64_t base = (uint64_t)(uintptr_t)g_vp[i]->base;
            if (a >= base && a - base < g_vp[i]->size) { v = g_vp[i]; break; }
        }
    }
    if (v) {
        uint64_t base = (uint64_t)(uintptr_t)v->base;
        sparse = 1;
        uint64_t lo = a - base, hi = n < v->size - lo ? lo + n : v->size;
        for (size_t k = vshadow_first(v, lo); k < v->nsh && v->sh[k].voff < hi; k++) {
            struct vshadow *e = &v->sh[k];
            vshadow_arm_entry(v, e, lo > e->voff ? lo : e->voff, hi < e->voff + e->size ? hi : e->voff + e->size);
            sh = 1;
        }
        if (sh) { vshadow_written(v, lo, hi); note(a, n); }   // stamp shadowed pages for texture uploads and commit copy-cut on virtual range
        vpt_walk_locked(v, a, n, ~0ull, run_buffer_range, (uint64_t)(uintptr_t)&note);
    }
    os_unfair_lock_unlock(&g_vp_mu);
    if (!sparse) note(a, n);
}
static _Thread_local const void *t_rw_span;   // the dirty tracker's range of the last run (nvn_dirty_since_cached)
static int run_written(const uint8_t *p, uint64_t n, uint64_t stamp) { return nvn_dirty_since_cached(&t_rw_span, p, n, stamp); }
static int run_protect(const uint8_t *p, uint64_t n, uint64_t arg) {
    nvn_dirty_protect_sparse(p, n);
    if (arg && !nvn_dirty_tracked(p, n)) *(int *)(uintptr_t)arg = 1;
    return 0;
}
int nvn_sparse_since(const void *pool, uint64_t a, uint64_t n, uint64_t gen, uint64_t stamp) { return vpt_walk(pool, a, n, gen, run_written, stamp); }
// Diagnostic-only breakdown of why nvn_sparse_since returned dirty (DM_NVN_REUPLOADS=1): counts 4 KB guest pages mapped, remapped past gen, shadow-written, physically written, or untracked.
int nvn_sparse_dirty_info(const void *pool, uint64_t a, uint64_t n, uint64_t gen, uint64_t stamp, uint32_t out[5]) {
    memset(out, 0, 5 * sizeof *out);
    os_unfair_lock_lock(&g_vp_mu); struct vpool *v = vpool_at(pool, a);
    if (!v) { os_unfair_lock_unlock(&g_vp_mu); return 0; }
    uint64_t o = a - (uint64_t)(uintptr_t)v->base;
    const void *span = NULL;
    for (uint64_t at = o & ~0xFFFull; at < o + n && at < v->size; at += 0x1000) {
        const vpte *e = vpt_get(v, at);
        if (!e) { at |= (2u << 20) - 1; at -= 0xFFF; continue; }
        if (gen != ~0ull && e->gen > gen) out[1]++;
        if (!e->phys) continue;
        out[0]++;
        if (e->shadow) { if (e->wst > stamp) out[2]++; continue; }
        if (!nvn_dirty_tracked(e->phys, 0x1000)) out[4]++;
        else if (nvn_dirty_since_cached(&span, e->phys, 0x1000, stamp)) out[3]++;
    }
    os_unfair_lock_unlock(&g_vp_mu);
    return 1;
}
int nvn_sparse_mapped(const void *pool, uint64_t a, uint64_t n) {   // every page of [a, a+n) has memory behind it
    os_unfair_lock_lock(&g_vp_mu); struct vpool *v = vpool_at(pool, a); int ok = v != NULL;
    for (uint64_t o = v ? (a - (uint64_t)(uintptr_t)v->base) & ~0xFFFull : 0, end = v ? a - (uint64_t)(uintptr_t)v->base + n : 0; ok && o < end; o += 0x1000) { const vpte *e = o < v->size ? vpt_get(v, o) : NULL; ok = e && e->phys; }
    os_unfair_lock_unlock(&g_vp_mu); return ok;
}
int nvn_sparse_protect(const void *pool, uint64_t a, uint64_t n) {
    int untracked = 0;
    vpt_walk(pool, a, n, ~0ull, run_protect, (uint64_t)(uintptr_t)&untracked);
    return !untracked;
}
// The physical memory behind each 4 KB page of [a, a + n) of a sparse pool (a and n multiples of 4 KB): out[i] that of the page at a + i * 4 KB, NULL where nothing is mapped. 0 when a
// is in no sparse pool, else 1. nvn_mtl.m makes it a table of GPU addresses, through which the GPU gathers such a texture for an upload and stores what it writes into one (sp_pages_gpu)
int nvn_sparse_pages(const void *pool, uint64_t a, uint64_t n, const uint8_t **out) {
    os_unfair_lock_lock(&g_vp_mu); struct vpool *v = vpool_at(pool, a);
    if (!v) { os_unfair_lock_unlock(&g_vp_mu); return 0; }
    for (uint64_t i = 0, o = a - (uint64_t)(uintptr_t)v->base; i < n >> 12; i++, o += 0x1000) { const vpte *e = o < v->size ? vpt_get(v, o) : NULL; out[i] = vpte_mem(v, e, o); }
    os_unfair_lock_unlock(&g_vp_mu); return 1;
}
static int run_protect_tile(const uint8_t *p, uint64_t n, uint64_t unused) { (void)unused; nvn_dirty_protect_sparse(p, n); return 0; }
// Snapshot the pages of a sized storage binding whose first Metal buffer only covers a prefix.
// Keep aliased pages on the guest mapping and shadowed pages on their shadow, just as direct bindings do.
const uint8_t **nvn_sparse_buffer_pages(uint64_t a, uint64_t *n, uint64_t direct_end) {
    if (!atomic_load_explicit(&g_nvp_count, memory_order_acquire)) return NULL;
    const uint8_t **pages = NULL;
    os_unfair_lock_lock(&g_vp_mu);
    const struct vpool *v = vpool_find_locked(a);
    if (v) {
        uint64_t base = (uint64_t)(uintptr_t)v->base;
        uint64_t off = a - base, top = v->page_top;
        if (off < top) {
            *n = MIN(*n, top - off);
            if (*n > direct_end) {
                uint64_t start = off & ~0xFFFull, count = ((off + *n - 1 - start) >> 12) + 1;
                for (uint64_t p = (off + direct_end) & ~0xFFFull, run = 0; p < off + *n;) {
                    const vpte *e = vpt_get(v, p);
                    if (e && e->phys) {
                        if (!pages && !(pages = calloc((size_t)count, sizeof *pages))) die("sparse storage page table allocation failed");
                        while (run < (uint64_t)v->nrun && v->run[run].hi <= p) run++;
                        pages[(p - start) >> 12] = run < (uint64_t)v->nrun && v->run[run].lo <= p ? v->base + p : e->phys;
                    }
                    p = e ? p + 0x1000 : ((p >> 21) + 1) << 21;
                }
            }
        }
    }
    os_unfair_lock_unlock(&g_vp_mu);
    return pages;
}
// Mapped span from guest address a to the highest mapped page of its sparse virtual pool (0 if not in a sparse pool or above page_top).
uint64_t nvn_vpool_mapped_span(uint64_t a) {
    if (!atomic_load_explicit(&g_nvp_count, memory_order_acquire)) return 0;
    uint64_t span = 0;
    os_unfair_lock_lock(&g_vp_mu);
    const struct vpool *v = vpool_find_locked(a);
    if (v) {
        uint64_t off = a - (uint64_t)(uintptr_t)v->base;
        if (off < v->page_top) span = v->page_top - off;
    }
    os_unfair_lock_unlock(&g_vp_mu);
    return span;
}
// Mapped virtual bounds [lo, hi), per-pool map_gen, and shadow flag of the sparse virtual pool
// containing guest address a (page-aligned lo = first populated 2 MiB directory, hi = page_top).
// Lets sib_pages_for share one page table across all index-buffer offsets in the same sparse
// virtual pool and keep it across unrelated sparse pools' texture streaming.
int nvn_vpool_mapped_bounds(uint64_t a, uint64_t *lo_out, uint64_t *hi_out, uint64_t *map_gen_out, int *has_shadow_out) {
    if (!atomic_load_explicit(&g_nvp_count, memory_order_acquire)) return 0;
    int ok = 0;
    os_unfair_lock_lock(&g_vp_mu);
    const struct vpool *v = vpool_find_locked(a);
    if (v) {
        uint64_t base = (uint64_t)(uintptr_t)v->base;
        uint64_t off = a - base;
        if (off < v->page_top) {
            uint64_t dirs = (v->page_top + ((1ull << 21) - 1)) >> 21;
            uint64_t first = 0;
            if (v->pt) while (first < dirs && !v->pt[first]) first++;
            uint64_t lo = first << 21;
            if (lo > (off & ~0xFFFull)) lo = off & ~0xFFFull;
            *lo_out = base + lo;
            *hi_out = base + v->page_top;
            if (map_gen_out) *map_gen_out = v->map_gen;
            if (has_shadow_out) *has_shadow_out = v->nsh != 0;
            ok = 1;
        }
    }
    os_unfair_lock_unlock(&g_vp_mu);
    return ok;
}
void nvn_sparse_protect_tile(const void *pool, uint64_t a, uint64_t n) { vpt_walk(pool, a, n, ~0ull, run_protect_tile, 0); }
// The physical memory behind the 64 KB tile at a: its first page when all 16 are mapped and consecutive, NULL otherwise (nvn_mtl.m keys shared sparse tiles by it, sp_share)
const uint8_t *nvn_sparse_tile_phys(const void *pool, uint64_t a) {
    os_unfair_lock_lock(&g_vp_mu); struct vpool *v = vpool_at(pool, a); const uint8_t *p = NULL;
    uint64_t o = v ? a - (uint64_t)(uintptr_t)v->base : 0;
    if (v && !(o & 0xFFFF) && o + 65536 <= v->size) {
        const vpte *e = vpt_get(v, o); p = vpte_mem(v, e, o);
        for (uint64_t k = 1; p && k < 16; k++) { const vpte *f = vpt_get(v, o + (k << 12)); if (vpte_mem(v, f, o + (k << 12)) != p + (k << 12)) p = NULL; }
    }
    os_unfair_lock_unlock(&g_vp_mu); return p;
}
int nvn_sparse_copy_tbuf(const void *pool, uint64_t a, uint64_t n, uint8_t *dst, uint64_t *mapped_end_out) {
    if (mapped_end_out) *mapped_end_out = 0;
    os_unfair_lock_lock(&g_vp_mu);
    struct vpool *v = vpool_at(pool, a);
    if (!v || !n) { os_unfair_lock_unlock(&g_vp_mu); return 0; }
    uint64_t b = (uint64_t)(uintptr_t)v->base, off = a - b;
    if (off >= v->size) { os_unfair_lock_unlock(&g_vp_mu); return 0; }
    uint64_t end = n > v->size - off ? v->size : off + n;
    uint64_t mapped_end = 0;
    int any = 0;
    for (uint64_t p = off & ~0xFFFull; p < end;) {
        const vpte *e = vpt_get(v, p);
        if (!e) { p = ((p >> 21) + 1) << 21; continue; }
        if (e->phys) {
            any = 1;
            uint64_t skip = p < off ? off - p : 0;
            uint64_t len = (p + 0x1000 <= end ? 0x1000 : end - p) - skip;
            uint64_t rel_end = (p + skip - off) + len;
            if (rel_end > mapped_end) mapped_end = rel_end;
            if (dst) memcpy(dst + (p + skip - off), vpte_mem(v, e, p) + skip, len);
            else if (!mapped_end_out) break;
        }
        p += 0x1000;
    }
    os_unfair_lock_unlock(&g_vp_mu);
    if (mapped_end_out) *mapped_end_out = mapped_end;
    return any;
}
// A sparse pool's mapping requests, for a placement sparse texture (nvn_mtl.m sparse_look): walking a texture's pages at each look took half of the submit thread's time in Mario Kart World, held
// g_vp_mu against the game's own mapping calls, and the dirty-page generation it was gated on moves with any guest write. The log starts at the first call. How many requests the pool has had
// (no lock, called at each look of a texture)
uint64_t nvn_sparse_log_seq(const void *pool) {
    struct vpool *v = pool ? ((const pool_t *)pool)->vp : NULL; if (!v) return 0;
    if (!v->log) { os_unfair_lock_lock(&g_vp_mu); if (!v->log && !(v->log = calloc(VLOG_N, sizeof *v->log))) die("sparse pool change log allocation failed"); os_unfair_lock_unlock(&g_vp_mu); }
    return atomic_load_explicit(&v->nlog, memory_order_acquire);
}
// The requests from number *seq on as guest address ranges (lo, hi pairs, at most max); *seq moves past them. -1 when the log no longer holds them or there are more than max: scan the texture
int nvn_sparse_log_read(const void *pool, uint64_t *seq, uint64_t (*out)[2], int max) {
    os_unfair_lock_lock(&g_vp_mu); struct vpool *v = pool ? ((const pool_t *)pool)->vp : NULL; int n = 0;
    uint64_t end = v ? atomic_load_explicit(&v->nlog, memory_order_relaxed) : 0;
    if (!v || !v->log || end - *seq > VLOG_N || end - *seq > (uint64_t)max) n = -1;
    else for (uint64_t k = *seq; k < end; k++, n++) { const struct vlog_ent *e = &v->log[k % VLOG_N]; out[n][0] = (uint64_t)(uintptr_t)v->base + e->off; out[n][1] = out[n][0] + e->len; }
    *seq = end;
    os_unfair_lock_unlock(&g_vp_mu); return n;
}
// One tile of a placement sparse texture (nvn_mtl.m sparse_sync) in one walk: bit 0 every page of [a, a+n) has memory behind it, bit 1 a mapping in it is newer than gen or a physical
// page behind it was written after the dirty-page stamp. -1 outside a sparse pool
int nvn_sparse_tile_state(const void *pool, uint64_t a, uint64_t n, uint64_t gen, uint64_t stamp) {
    os_unfair_lock_lock(&g_vp_mu); struct vpool *v = vpool_at(pool, a);
    if (!v) { os_unfair_lock_unlock(&g_vp_mu); return -1; }
    int all = 1, chg = 0; const uint8_t *rs = NULL, *re = NULL;
    for (uint64_t o = (a - (uint64_t)(uintptr_t)v->base) & ~0xFFFull, end = a - (uint64_t)(uintptr_t)v->base + n; o < end; o += 0x1000) {
        const vpte *e = o < v->size ? vpt_get(v, o) : NULL;
        if (e && e->gen > gen) chg = 1;
        if (!e || !e->phys) { all = 0; continue; }
        if (e->shadow) { if (e->wst > stamp) chg = 1; continue; }   // shadow copy: its own stamp
        if (rs && e->phys == re) { re += 0x1000; continue; }
        if (rs && !chg) chg = nvn_dirty_since(rs, (uint64_t)(re - rs), stamp);
        rs = e->phys; re = rs + 0x1000;
    }
    if (rs && !chg) chg = nvn_dirty_since(rs, (uint64_t)(re - rs), stamp);
    os_unfair_lock_unlock(&g_vp_mu); return all | chg << 1;
}
NVN(nvnCommandBufferDrawElementsIndirect, void, NVNcommandBuffer *c, NVNdrawPrimitive pr, NVNindexType it, NVNbufferAddress ib, NVNbufferAddress ind) {
    rec_draw_idx(c, (p_draw_idx){pr, it, 0, 0, 0, 1, ib, ind});
}

// Viewport / scissor / depth range: single and multiple forms
NVN(nvnCommandBufferSetViewport, void, NVNcommandBuffer *c, int x, int y, int w, int h) { float v[4] = {(float)x, (float)y, (float)w, (float)h}; h_nvnCommandBufferSetViewports(c, 0, 1, v); }
NVN(nvnCommandBufferSetScissors, void, NVNcommandBuffer *c, int first, int n, const int *r) {
    if (first == 0 && n >= 1) h_nvnCommandBufferSetScissor(c, r[0], r[1], r[2], r[3]);
    if (first + n > 1) ONCE_LOG("SetScissors first=%d n=%d: the host uses only index 0", first, n);
}
NVN(nvnCommandBufferSetDepthRanges, void, NVNcommandBuffer *c, int first, int n, const float *r) {
    if (first == 0 && n >= 1) h_nvnCommandBufferSetDepthRange(c, r[0], r[1]);
    if (first + n > 1) ONCE_LOG("SetDepthRanges first=%d n=%d: the host uses only index 0", first, n);
}

// GPU value report: on Switch hardware (NVN sdk CommandBufferReportValue) this emits
// SET_REPORT_SEMAPHORE_D = 0x0000f002 (FOUR_WORDS, REPORT_ONLY, PIPELINE_LOCATION=ALL),
// identical to ReportCounter(TIMESTAMP) with payload = v: writes a 16-byte NVNcounterData
// { (uint64_t)v, gpu_timestamp } at a.
NVN(nvnCommandBufferReportValue, void, NVNcommandBuffer *c, uint32_t v, NVNbufferAddress a) {
    *REC(c, OP_REPORT_VALUE, p_report_value) = (p_report_value){a, v, 0};
}
// Clear a buffer to a 32-bit value: one OP_CLEAR_BUF record, filled in order within the submission at replay (fillBuffer when all bytes match, otherwise copied from a pattern buffer)
NVN(nvnCommandBufferClearBuffer, void, NVNcommandBuffer *c, NVNbufferAddress a, size_t n, uint32_t v) { *REC(c, OP_CLEAR_BUF, p_clear_buf) = (p_clear_buf){a, n, v, 0}; }

// ---------- NVN2's DirtyTileMap ----------
// Hardware fast-clear tile compression query (SDK 20.5.15 sdk+0x5d3a30..0x5d4130): inspects NVN2 fast-clear metadata
// to mark which tile_w x tile_h tiles of a region were modified since clear. Metal exposes no hardware fast-clear
// metadata, so report every tile in the region as conservatively dirty (all 1-bits when bit-packed, 0x01 per tile
// otherwise) and write the dirty tile count to the optional stats buffer — matching NVN2's own fallback for
// uncompressed textures. Star Wars Outlaws' HC_UIDirtyTileMap reads stats[0] != 0 and the 1-bit-per-tile mask.
typedef struct {
    const NVNtexture *tex;
    NVNtextureHandle handle;
    NVNcopyRegion region;
    uint32_t clear_mask;
    uint32_t const_table_size;
    NVNbufferAddress dst_addr;
    uint32_t row_stride;
    uint32_t slice_stride;
    NVNbufferAddress stats_addr;
    NVNbufferAddress const_table_addr;
    NVNbufferAddress const_table_extra;
    uint32_t const_table_count;
    uint32_t tile_w;
    uint32_t tile_h;
    uint32_t input_flags;
    uint32_t depth_mask;
    uint32_t stencil_mask;
    uint8_t expand[4];
} dirty_tile_params_t;
_Static_assert(sizeof(dirty_tile_params_t) <= 128, "dirty_tile_params_t exceeds NVNdirtyTileMapParameters storage");

NVN_NOPROTO(nvnDirtyTileMapParametersSetDefaults, void, dirty_tile_params_t *p) {
    memset(p, 0, sizeof *p);
    p->const_table_count = 1;
    p->tile_w = 16;
    p->tile_h = 16;
}
NVN_NOPROTO(nvnDirtyTileMapParametersSetTexture, void, dirty_tile_params_t *p, const NVNtexture *t, NVNtextureHandle h, const NVNcopyRegion *r) {
    p->tex = t; p->handle = h; if (r) p->region = *r;
}
NVN_NOPROTO(nvnDirtyTileMapParametersGetTexture, void, const dirty_tile_params_t *p, const NVNtexture **t, NVNtextureHandle *h, NVNcopyRegion *r) {
    if (t) *t = p->tex; if (h) *h = p->handle; if (r) *r = p->region;
}
NVN_NOPROTO(nvnDirtyTileMapParametersSetInputs, void, dirty_tile_params_t *p, uint32_t flags, uint32_t clear_mask, uint32_t tw, uint32_t th) {
    p->input_flags = flags; p->clear_mask = clear_mask; p->tile_w = tw; p->tile_h = th;
}
NVN_NOPROTO(nvnDirtyTileMapParametersGetInputs, void, const dirty_tile_params_t *p, uint32_t *flags, uint32_t *clear_mask, uint32_t *tw, uint32_t *th) {
    if (flags) *flags = p->input_flags; if (clear_mask) *clear_mask = p->clear_mask; if (tw) *tw = p->tile_w; if (th) *th = p->tile_h;
}
NVN_NOPROTO(nvnDirtyTileMapParametersSetOutputs, void, dirty_tile_params_t *p, NVNbufferAddress dst, uint32_t row_stride, uint32_t slice_stride, NVNbufferAddress stats) {
    p->dst_addr = dst; p->row_stride = row_stride; p->slice_stride = slice_stride; p->stats_addr = stats;
}
NVN_NOPROTO(nvnDirtyTileMapParametersGetOutputs, void, const dirty_tile_params_t *p, NVNbufferAddress *dst, uint32_t *row_stride, uint32_t *slice_stride, NVNbufferAddress *stats) {
    if (dst) *dst = p->dst_addr; if (row_stride) *row_stride = p->row_stride; if (slice_stride) *slice_stride = p->slice_stride; if (stats) *stats = p->stats_addr;
}
NVN_NOPROTO(nvnDirtyTileMapParametersSetDepthStencilMask, void, dirty_tile_params_t *p, uint32_t dmask, uint32_t smask) {
    p->depth_mask = dmask; p->stencil_mask = smask;
}
NVN_NOPROTO(nvnDirtyTileMapParametersGetDepthStencilMask, void, const dirty_tile_params_t *p, uint32_t *dmask, uint32_t *smask) {
    if (dmask) *dmask = p->depth_mask; if (smask) *smask = p->stencil_mask;
}
NVN_NOPROTO(nvnDirtyTileMapParametersSetExpandFootprint, void, dirty_tile_params_t *p, uint8_t l, uint8_t r, uint8_t t, uint8_t b) {
    p->expand[0] = l; p->expand[1] = r; p->expand[2] = t; p->expand[3] = b;
}
NVN_NOPROTO(nvnDirtyTileMapParametersGetExpandFootprint, void, const dirty_tile_params_t *p, uint8_t *l, uint8_t *r, uint8_t *t, uint8_t *b) {
    if (l) *l = p->expand[0]; if (r) *r = p->expand[1]; if (t) *t = p->expand[2]; if (b) *b = p->expand[3];
}
NVN_NOPROTO(nvnDirtyTileMapParametersSetConstantColorTable, void, dirty_tile_params_t *p, NVNbufferAddress addr, uint32_t sz, uint32_t cnt, NVNbufferAddress extra) {
    p->const_table_addr = addr; p->const_table_size = sz; p->const_table_count = cnt; p->const_table_extra = extra;
}
NVN_NOPROTO(nvnDirtyTileMapParametersGetConstantColorTable, void, const dirty_tile_params_t *p, NVNbufferAddress *addr, uint32_t *sz, uint32_t *cnt, NVNbufferAddress *extra) {
    if (addr) *addr = p->const_table_addr; if (sz) *sz = p->const_table_size; if (cnt) *cnt = p->const_table_count; if (extra) *extra = p->const_table_extra;
}
NVN_NOPROTO(nvnCommandBufferComputeDirtyTileMapEx, void, NVNcommandBuffer *c, const dirty_tile_params_t *p) {
    if (!c || !p) return;
    uint32_t tw = p->tile_w ? p->tile_w : 16, th = p->tile_h ? p->tile_h : 16;
    uint32_t w = p->region.width > 0 ? (uint32_t)p->region.width : 0;
    uint32_t h = p->region.height > 0 ? (uint32_t)p->region.height : 0;
    uint32_t d = p->region.depth > 1 ? (uint32_t)p->region.depth : 1;
    uint32_t tx = w ? (w + tw - 1) / tw : 0, ty = h ? (h + th - 1) / th : 0;
    int bit_packed = (p->input_flags & 1u) != 0;
    uint32_t row_stride = p->row_stride ? p->row_stride : (bit_packed ? (tx + 7) / 8 : tx);
    uint64_t total_bytes = d > 1 ? (uint64_t)(p->slice_stride ? p->slice_stride : row_stride * ty) * d : (uint64_t)row_stride * ty;
    if (p->dst_addr && total_bytes)
        *REC(c, OP_CLEAR_BUF, p_clear_buf) = (p_clear_buf){p->dst_addr, total_bytes, bit_packed ? 0xffffffffu : 0x01010101u, 0};
    if (p->stats_addr) {
        uint32_t count = tx * ty * d;
        *REC(c, OP_CLEAR_BUF, p_clear_buf) = (p_clear_buf){p->stats_addr, 4, count, 0};
        *REC(c, OP_CLEAR_BUF, p_clear_buf) = (p_clear_buf){p->stats_addr + 4, 28, 0, 0};
    }
}
NVN_NOPROTO(nvnCommandBufferComputeDirtyTileMap, void, NVNcommandBuffer *c, const NVNtexture *t, NVNtextureHandle h, const NVNcopyRegion *r, uint32_t clear_mask, NVNbufferAddress dst, uint32_t row_stride, uint32_t slice_stride) {
    dirty_tile_params_t p;
    h_nvnDirtyTileMapParametersSetDefaults(&p);
    h_nvnDirtyTileMapParametersSetTexture(&p, t, h, r);
    p.clear_mask = clear_mask;
    p.input_flags = 0x80000001u;
    h_nvnDirtyTileMapParametersSetOutputs(&p, dst, row_stride, slice_stride, 0);
    h_nvnCommandBufferComputeDirtyTileMapEx(c, &p);
}

// Compute enable (NVN2): dispatches run while it is on, which is the state a command buffer starts in. Indiana Jones and the Great Circle only turns it on; turning it off is not
// recorded yet, so later dispatches still run
NVN_NOPROTO(nvnCommandBufferSetComputeEnable, void, NVNcommandBuffer *c, uint32_t en) {
    (void)c; if (!(en & 0xff)) { static int once; if (!once++) LOG("[RED] nvnCommandBufferSetComputeEnable 0: dispatches are not skipped"); }
}
// Render enable: recorded and evaluated at replay, as the GPU does (OP_RENDER_COND in nvn_mtl.m)
NVN(nvnCommandBufferSetRenderEnable, void, NVNcommandBuffer *c, uint32_t en) { *REC(c, OP_RENDER_COND, p_render_cond) = (p_render_cond){(en & 0xff) ? 2 : 3, 0, 0}; }
NVN(nvnCommandBufferSetRenderEnableConditional, void, NVNcommandBuffer *c, NVNconditionalRenderMode m, NVNbufferAddress a) {
    *REC(c, OP_RENDER_COND, p_render_cond) = (p_render_cond){(int)m & 1, 0, a};
}
// Fire Emblem: Three Houses turns depth clamp on for its scenes; ignored, the ground right under its close-up battle cameras was clipped away and the lighting pass painted the sky's fog colour there
NVN(nvnCommandBufferSetPatchSize, void, NVNcommandBuffer *c, int n) { REC(c, OP_PATCH_SIZE, p_patch_size)->n = n; }   // replayed by nvn_tess.inc
NVN(nvnCommandBufferSetDepthClamp, void, NVNcommandBuffer *c, uint32_t en) { REC(c, OP_DEPTH_CLAMP, p_depth_clamp)->on = (en & 0xff) != 0; }
// Breath of the Wild, Tears of the Kingdom and Pokémon Scarlet call SetDepthBounds (their usage.tsv). The replay drives Metal's depth bounds test where the GPU has one (draw_ in nvn_mtl.m, nvn_dbnd.h)
NVN(nvnCommandBufferSetDepthBounds, void, NVNcommandBuffer *c, uint32_t en, float lo, float hi) { *REC(c, OP_DEPTH_BOUNDS, p_depth_bounds) = (p_depth_bounds){(en & 0xff) != 0, lo, hi}; }
// Absolum (FNA3D's NVN driver) keeps the lower-left window origin and sets viewport 0's swizzle every frame (NEGATIVE_Y: clip y negated, how a GL-heritage renderer flips its picture).
// Ignored, its whole picture came out upside down. The replay applies it to the viewport (draw in nvn_mtl.m)
NVN(nvnCommandBufferSetViewportSwizzles, void, NVNcommandBuffer *c, int first, int n, const NVNviewportSwizzle *s) {
    if (slots_fit(0, first, n, 16) != n) { LOG("[RED] SetViewportSwizzles first=%d n=%d", first, n); return; }
    p_vp_swizzle *r = REC(c, OP_VP_SWIZZLE, p_vp_swizzle); r->first = first; r->n = n;
    for (int i = 0; i < n; i++) for (int k = 0; k < 4; k++) r->sw[i][k] = (uint8_t)((s[4 * i + k] ^ 2 * k) & 7);
}
NVN(nvnCommandBufferSetAlphaRef, void, NVNcommandBuffer *c, float r) { REC(c, OP_ALPHA_REF, p_alpha_ref)->ref = r; }
NVN(nvnCommandBufferSetLineWidth, void, NVNcommandBuffer *c, float w) { REC(c, OP_LINE_WIDTH, p_line_width)->w = w; }   // replayed by nvn_wline.inc
NVN(nvnCommandBufferSetPointSize, void, NVNcommandBuffer *c, float s) { (void)c; (void)s; ONCE_LOG("SetPointSize: the point size comes from the shader"); }
NVN(nvnCommandBufferSetPrimitiveRestart, void, NVNcommandBuffer *c, uint32_t en, int idx) {
    uint32_t on = (en & 0xff) != 0, ix = (uint32_t)idx;
    if (g_rec_compact && (ix == UINT32_MAX || ix < (1u << 22))) { crec_raw(c, OPC_PRIM_RESTART, on | (ix == UINT32_MAX) << 1 | (ix == UINT32_MAX ? 0 : ix << 2), 0); return; }
    *REC(c, OP_PRIM_RESTART, p_prim_restart) = (p_prim_restart){on, ix};
}
// Rasterizer discard: draws run their vertex stage only (with transform feedback, the capture); recorded, and at replay such a draw rasterizes nothing (nvn_mtl.m)
NVN(nvnCommandBufferSetRasterizerDiscard, void, NVNcommandBuffer *c, uint32_t en) { REC(c, OP_RAST_DISCARD, p_rast_discard)->on = (en & 0xff) != 0; }
NVN(nvnCommandBufferSetSampleMask, void, NVNcommandBuffer *c, int m) { (void)c; if ((m & 0xffff) != 0xffff) ONCE_LOG("SetSampleMask %#x: ignored by the host for now", m); }
NVN(nvnCommandBufferSetConservativeRasterEnable, void, NVNcommandBuffer *c, uint32_t en) { (void)c; if (en & 0xff) ONCE_LOG("SetConservativeRasterEnable on: ignored by the host for now"); }
NVN(nvnCommandBufferSetConservativeRasterDilate, void, NVNcommandBuffer *c, float dilate) { (void)c; if (dilate != 0.0f) ONCE_LOG("SetConservativeRasterDilate %g: ignored by the host for now", dilate); }
NVN(nvnCommandBufferSetSubpixelPrecisionBias, void, NVNcommandBuffer *c, int x, int y) { (void)c; if (x || y) ONCE_LOG("SetSubpixelPrecisionBias %d,%d: ignored by the host for now", x, y); }
NVN(nvnCommandBufferSetTiledCacheAction, void, NVNcommandBuffer *c, NVNtiledCacheAction a) { (void)c; (void)a; }        // Tegra tiled cache hint, no Metal equivalent
// A bound target's contents may be discarded: they are undefined afterwards, so keeping them is correct (The Great Ace Attorney Chronicles discards colour target 0)
NVN(nvnCommandBufferDiscardColor, void, NVNcommandBuffer *c, int i) { (void)c; (void)i; }
NVN(nvnCommandBufferDiscardDepthStencil, void, NVNcommandBuffer *c) { (void)c; }
NVN(nvnCommandBufferResolveDepthBuffer, void, NVNcommandBuffer *c) { (void)c; }   // evaluates compressed depth for each sample, by its name and OpenGL's glResolveDepthValuesNV; the host's depth is always per sample
NVN(nvnCommandBufferSetTiledCacheTileSize, void, NVNcommandBuffer *c, int w, int h) { (void)c; (void)w; (void)h; }
NVN_NOPROTO(nvnCommandBufferSetColorReductionEnable, void, NVNcommandBuffer *c, uint32_t en) { (void)c; (void)en; }   // color compression hints
NVN_NOPROTO(nvnCommandBufferSetColorReductionThresholds, void, NVNcommandBuffer *c, int cls, const int *t) { (void)c; (void)cls; (void)t; }
// Resolve a multisample texture into a single-sample one (whole texture): recorded as a texture copy with DM_COPY_RESOLVE; replay uses Metal's multisample resolve (copy_t2t in nvn_mtl.m)
static void rec_downsample(NVNcommandBuffer *c, const NVNtexture *s, const NVNtextureView *sv, const NVNtexture *d, const NVNtextureView *dv, uint64_t ra) {
    p_copy_t2t *o = REC_SNAP(c, OP_COPY_T2T, p_copy_t2t, 2);
    o->src = tex_snap(o, SNAP_OFF(p_copy_t2t), 0, s, ra); o->dst = tex_snap(o, SNAP_OFF(p_copy_t2t), 1, d, ra);
    copy_view(&o->sv, &o->has_sv, sv); copy_view(&o->dv, &o->has_dv, dv);
    if (o->dst) mtl_tex_gpu_written(o->dst);
    if (o->src) o->sr = (NVNcopyRegion){0, 0, 0, (int)o->src->d.width, (int)o->src->d.height, 1};
    if (o->dst) o->dr = (NVNcopyRegion){0, 0, 0, (int)o->dst->d.width, (int)o->dst->d.height, 1};
    o->flags = DM_COPY_RESOLVE;
}
NVN(nvnCommandBufferDownsample, void, NVNcommandBuffer *c, const NVNtexture *s, const NVNtexture *d) { rec_downsample(c, s, NULL, d, NULL, (uint64_t)__builtin_return_address(0)); }
NVN(nvnCommandBufferDownsampleTextureView, void, NVNcommandBuffer *c, const NVNtexture *s, const NVNtextureView *sv, const NVNtexture *d, const NVNtextureView *dv) {
    rec_downsample(c, s, sv, d, dv, (uint64_t)__builtin_return_address(0));
}
// Tiled resolves differ in Tegra cache scheduling, not the destination pixels. The host already treats the tiled-cache actions as hints; both forms keep the ordinary resolve ordering and snapshots.
NVN(nvnCommandBufferTiledDownsample, void, NVNcommandBuffer *c, const NVNtexture *s, const NVNtexture *d) { rec_downsample(c, s, NULL, d, NULL, (uint64_t)__builtin_return_address(0)); }
NVN(nvnCommandBufferTiledDownsampleTextureView, void, NVNcommandBuffer *c, const NVNtexture *s, const NVNtextureView *sv, const NVNtexture *d, const NVNtextureView *dv) {
    rec_downsample(c, s, sv, d, dv, (uint64_t)__builtin_return_address(0));
}

// CPU texture write (NVN WriteTexels): texture storage lives in pool memory in Tegra block-linear layout; decode the whole level → patch the region → re-encode.
// Write protection is lifted and the range marked dirty first, so the replay layer re-uploads it the next time it is used
// Only the bytes inside the region are written, by block-linear address, without decoding the whole level. Metroid Dread's minimap (main+0x160e80) calls WriteTexels once per texel (a 1×1 region);
// previously every call decoded, patched and re-encoded the whole level, and after a few minutes the main thread spent whole frames there (frames stopped from 175 s). Returns −1 when the region is out of range or the format unsupported, falling back to the whole-level path.
// slice: the depth slice of a 3D level (its slices are interleaved by the level's block depth, nvn_bl_offset), 0 for any other target, whose layers have a level each (layer)
static int write_region_bl(const tex_t *t, unsigned level, unsigned layer, unsigned slice, const NVNcopyRegion *r, const uint8_t *src, size_t row, int bw, int bh, int bpb) {
    uint32_t row_bytes, rows, slices, gbpb; uint64_t base; unsigned th, td;
    if (nvn_deswizzle_geom(&t->d, level, layer, &row_bytes, &rows, &slices, &base, &th, &td, &gbpb) || (int)gbpb != bpb || r->xoffset < 0 || r->yoffset < 0 || slice >= slices) return -1;
    uint32_t x0 = (uint32_t)(r->xoffset / bw) * (uint32_t)bpb, y0 = (uint32_t)(r->yoffset / bh);
    size_t wb = (size_t)((r->width + bw - 1) / bw) * (size_t)bpb, hb = (size_t)((r->height + bh - 1) / bh);
    if (x0 + wb > row_bytes || y0 + hb > rows) return -1;
    uint32_t lb = nvn_tex_level_gobs(&t->d, level) * 64; if (lb < row_bytes) lb = row_bytes;   // the row as laid out (padded in the tiled levels of a sparse texture or a packaged layout with width alignment)
    uint32_t x1 = x0 + (uint32_t)wb - 1, y1 = y0 + (uint32_t)hb - 1;
    uint32_t block_h = 1u << th, block_d = 1u << td;
    uint64_t gobs_x = (lb + 63u) / 64u, blocks_y = (rows + 8u * block_h - 1u) / (8u * block_h);
    uint64_t block = 512ull * block_h * block_d;
    uint64_t z_off = (slice / block_d) * gobs_x * blocks_y * block;
    uint64_t min_off = base + z_off + (y0 / (8u * block_h)) * gobs_x * block + (x0 / 64u) * block + ((slice % block_d) * block_h + (y0 % (8u * block_h)) / 8u) * 512ull;
    uint64_t max_off = base + z_off + (y1 / (8u * block_h)) * gobs_x * block + (x1 / 64u) * block + ((slice % block_d) * block_h + (y1 % (8u * block_h)) / 8u + 1u) * 512ull;
    if (min_off < t->L.size) {
        if (max_off > t->L.size) max_off = t->L.size;
        if (max_off > min_off) dm_guest_write_prepare(t->mem + min_off, (size_t)(max_off - min_off));
    }
    for (size_t y = 0; y < hb; y++)
        for (size_t x = 0; x < wb;) {   // 16-byte runs are contiguous within a GOB
            uint32_t bx = x0 + (uint32_t)x; size_t n = 16 - bx % 16; if (n > wb - x) n = wb - x;
            memcpy(t->mem + base + nvn_bl_offset(bx, y0 + (uint32_t)y, slice, lb, rows, th, td, nvn_gob_order(&t->d)), src + y * row + x, n); x += n;
        }
    return 0;
}
// The layer and slice a copy region's z-th image lands in: a 3D texture's region steps through the depth slices of its one layer (a view's layers do not apply, as in the Metal copy),
// any other target's through layers from the view's first
static void region_image(const tex_t *t, unsigned layer0, const NVNcopyRegion *r, int z, unsigned *layer, unsigned *slice) {
    if (t->d.target == NVN_TEXTURE_TARGET_3D) { *layer = 0; *slice = (unsigned)(r->zoffset + z); }
    else { *layer = layer0 + (unsigned)(r->zoffset + z); *slice = 0; }
}
static void write_texels(const tex_t *t, const view_t *v, const NVNcopyRegion *r, const uint8_t *src, size_t row, size_t img) {
    if (!t->mem) { LOG("[RED] WriteTexels: texture has no storage"); return; }
    int bw, bh, bpb = nvn_fmt_bpb(t->d.format, &bw, &bh);
    if (!bpb) { ONCE_LOG("[RED] WriteTexels: unknown format %#x", t->d.format); return; }
    unsigned level = v && v->set_levels ? (unsigned)v->base_level : 0, layer0 = v && v->set_layers ? (unsigned)v->min_layer : 0;
    unsigned levels = t->d.levels ? t->d.levels : 1;
    int is3d = t->d.target == NVN_TEXTURE_TARGET_3D, one_d = t->d.target == NVN_TEXTURE_TARGET_1D || t->d.target == NVN_TEXTURE_TARGET_1D_ARRAY;
    int nz = r->depth ? r->depth : 1;
    if (level >= levels || level >= 32 || r->xoffset < 0 || r->yoffset < 0 || r->zoffset < 0 || r->width < 0 || r->height < 0 || nz < 0) {
        ONCE_LOG("[RED] WriteTexels: invalid mip or region");
        return;
    }
    uint32_t lw = t->d.width >> level ? t->d.width >> level : 1;
    uint32_t lh = one_d ? 1 : (t->d.height >> level ? t->d.height >> level : 1);
    uint32_t lz = is3d ? (t->d.depth >> level ? t->d.depth >> level : 1) : 1;
    if ((uint64_t)r->xoffset + (uint64_t)r->width > lw || (uint64_t)r->yoffset + (uint64_t)r->height > lh ||
        (uint64_t)r->zoffset + (uint64_t)nz + (is3d ? 0ull : (uint64_t)layer0) > (is3d ? lz : t->L.layers)) {
        ONCE_LOG("[RED] WriteTexels: region exceeds the mip dimensions or layers");
        return;
    }
    if (!r->width || !r->height) return;
    // A linear texture (LINEAR or LINEAR_RENDER_TARGET) is one 2D level of rows of its stride, written by rows as ReadTexels reads it (mtl_read_texels) and the upload reads it (gsb_geom).
    // The block-linear writes below refuse its layout (nvn_deswizzle_geom), and the whole-level path dropped the write: a movie decoded into a LINEAR | VIDEO_DECODE texture (the host's
    // native-texture output, nvn_host_write_texture) drew black (Tsukihime's title backdrop, 1920x1080 RGBA8, nxnative PR #1983)
    if (t->d.flags & (NVN_TEXTURE_FLAGS_LINEAR | NVN_TEXTURE_FLAGS_LINEAR_RENDER_TARGET)) {
        size_t srow = tex_linear_row(t), wb = (size_t)r->width * (size_t)bpb, hb = (size_t)r->height, x0 = (size_t)r->xoffset * (size_t)bpb, y0 = (size_t)r->yoffset, row0 = row ? row : wb;
        if (t->d.target != NVN_TEXTURE_TARGET_2D || level || layer0 || r->zoffset || nz != 1 || bw != 1 || bh != 1 || r->xoffset < 0 || r->yoffset < 0 || r->width < 0 || r->height < 0
            || x0 + wb > srow || (y0 + hb) * srow > t->L.size) {
            static int once; if (!once++) LOG("[RED] WriteTexels into a linear texture outside its one level of rows (%ux%u format %#x target %d, stride %zu, region %d,%d,%d %dx%dx%d): not written",
                                              t->d.width, t->d.height, t->d.format, t->d.target, srow, r->xoffset, r->yoffset, r->zoffset, r->width, r->height, nz);
            return;
        }
        int whole_l0 = !r->xoffset && !r->yoffset && (uint32_t)r->width == t->d.width && (uint32_t)r->height == t->d.height;
        if (!whole_l0 && mtl_tex_movie_active(t)) {   // preserve untouched decoded movie pixels before guest storage takes over
            dm_guest_write_prepare(t->mem, t->L.size);
            NVNcopyRegion full = {0, 0, 0, (int)t->d.width, (int)t->d.height, 1};
            mtl_read_texels(t, 0, 0, &full, t->mem, srow, srow * (size_t)t->d.height);
        } else {
            dm_guest_write_prepare(t->mem + y0 * srow + x0, (hb - 1) * srow + wb);
        }
        mtl_tex_movie_drop(t);   // guest WriteTexels owns the storage again if a movie previously wrote directly to it
        for (size_t y = 0; y < hb; y++) memcpy(t->mem + (y0 + y) * srow + x0, src + y * row0, wb);
        mtl_tex_storage_cpu_written(t);
        mtl_tex_linear_cpu_written(t);
        return;
    }
    int whole_l0 = !level && !layer0 && !r->zoffset && !r->xoffset && !r->yoffset && (uint32_t)r->width == t->d.width && (uint32_t)r->height == t->d.height;
    if (!whole_l0 && mtl_tex_movie_active(t)) {   // preserve untouched decoded movie pixels before guest storage takes over
        size_t l0_row = (size_t)t->d.width * (size_t)bpb;
        uint8_t *tmp = malloc(l0_row * (size_t)t->d.height);
        if (!tmp) die("WriteTexels movie readback allocation failed");
        NVNcopyRegion full = {0, 0, 0, (int)t->d.width, (int)t->d.height, 1};
        mtl_read_texels(t, 0, 0, &full, tmp, l0_row, l0_row * (size_t)t->d.height);
        dm_guest_write_prepare(t->mem, t->L.size);
        if (nvn_swizzle(&t->d, 0, 0, tmp, l0_row, t->mem))
            ONCE_LOG("[RED] WriteTexels movie materialize swizzle failed (format %#x target %d)", t->d.format, t->d.target);
        free(tmp);
    }
    mtl_tex_movie_drop(t);   // guest WriteTexels owns the storage again if a movie previously wrote directly to it
    {
        size_t wb0 = (size_t)((r->width + bw - 1) / bw) * bpb, row0 = row ? row : wb0, img0 = img ? img : row0 * (size_t)((r->height + bh - 1) / bh);
        if (mtl_tex_write_subregion(t, level, layer0, r, src, row0, img0, bw, bh, bpb)) {
            mtl_tex_storage_cpu_written(t);
            return;
        }
        int ok = 1;
        for (int z = 0; z < nz && ok; z++) { unsigned layer, slice; region_image(t, layer0, r, z, &layer, &slice); ok = !write_region_bl(t, level, layer, slice, r, src + (size_t)z * img0, row0, bw, bh, bpb); }
        if (ok) { mtl_tex_storage_cpu_written(t); mtl_tex_cpu_written(t); return; }
    }
    size_t lp = (size_t)((lw + bw - 1) / bw) * bpb, lr = (lh + bh - 1) / bh;
    size_t wb = (size_t)((r->width + bw - 1) / bw) * bpb, hb = (size_t)(r->height + bh - 1) / bh;
    if (!row) row = wb;
    if (!img) img = row * hb;
    uint8_t *lin = malloc(lp * lr * lz); if (!lin) die("WriteTexels allocation failed");
    uint64_t prep_lo = UINT64_MAX, prep_hi = 0;
    for (int z = 0; z < nz; z++) {
        unsigned layer = is3d ? 0 : layer0 + (unsigned)(r->zoffset + z);
        uint64_t llo, lhi;
        if (nvn_tex_level_range(t, level, layer, &llo, &lhi)) { prep_lo = 0; prep_hi = t->L.size; break; }
        if (llo < prep_lo) prep_lo = llo;
        if (lhi > prep_hi) prep_hi = lhi;
    }
    if (prep_hi > prep_lo && prep_hi <= t->L.size) dm_guest_write_prepare(t->mem + prep_lo, (size_t)(prep_hi - prep_lo));
    else dm_guest_write_prepare(t->mem, t->L.size);
    // when the region is exactly the whole level (2D) every texel is overwritten, so the old content need not be decoded first (movies write whole frames; saves one deswizzle per 1080p frame)
    int whole = !is3d && !r->xoffset && !r->yoffset && (uint32_t)r->width == lw && (uint32_t)r->height == lh;
    for (int z = 0; z < nz; z++) {
        unsigned layer = is3d ? 0 : layer0 + (unsigned)(r->zoffset + z);
        if (((is3d && z == 0) || !is3d) && !whole) if (nvn_deswizzle(&t->d, level, layer, t->mem, lin, lp)) { ONCE_LOG("[RED] WriteTexels deswizzle failed (format %#x target %d)", t->d.format, t->d.target); free(lin); return; }
        uint8_t *dst = lin + (is3d ? (size_t)(r->zoffset + z) * lp * lr : 0) + (size_t)(r->yoffset / bh) * lp + (size_t)(r->xoffset / bw) * bpb;
        for (size_t y = 0; y < hb; y++) memcpy(dst + y * lp, src + (size_t)z * img + y * row, wb);
        if ((!is3d || z == nz - 1) && nvn_swizzle(&t->d, level, layer, lin, lp, t->mem)) {
            static int once; if (!once++) LOG("[RED] WriteTexels swizzle failed (format %#x target %d flags %#x): not written", t->d.format, t->d.target, t->d.flags);
            free(lin); return;
        }
    }
    free(lin);
    mtl_tex_storage_cpu_written(t);
    mtl_tex_cpu_written(t);
}
NVN(nvnTextureWriteTexels, void, const NVNtexture *t, const NVNtextureView *v, const NVNcopyRegion *r, const void *src) { write_texels(CTX(t), (const view_t *)v, r, src, 0, 0); }
// with the source's row and image strides in bytes (0 = tightly packed, as WriteTexels)
NVN(nvnTextureWriteTexelsStrided, void, const NVNtexture *t, const NVNtextureView *v, const NVNcopyRegion *r, const void *src, ptrdiff_t row, ptrdiff_t img) {
    write_texels(CTX(t), (const view_t *)v, r, src, (size_t)row, (size_t)img);
}
// The storage of one level of one layer, as offsets into the texture's; −1 out of range
int nvn_tex_level_range(const tex_t *t, unsigned level, unsigned layer, uint64_t *lo, uint64_t *hi) {
    uint64_t a = nvn_tex_level_offset(&t->d, level), b = level + 1 < t->d.levels ? nvn_tex_level_offset(&t->d, level + 1) : t->L.layer_size;
    if (b <= a || b > t->L.layer_size || (uint64_t)layer * t->L.layer_size + b > t->L.size) return -1;
    *lo = (uint64_t)layer * t->L.layer_size + a; *hi = (uint64_t)layer * t->L.layer_size + b;
    return 0;
}
// The movie decoder's native-texture output (DecoderMode 2, hle_movie.c): a whole frame into level 0 of the client texture, staged directly into a resident shared buffer for a single GPU blit
// (or through WriteTexels as a fallback); returns the texture format, or −1 when the object is not a texture
int nvn_host_write_texture(const void *nvntex, const void *src, int w, int h, size_t row, int *tw, int *th) {
    const tex_t *t = nvntex;
    uint32_t mg = 0; vm_size_t got = 0;   // the value the client gives is not necessarily a pointer: test-read first
    if (!t || (uintptr_t)t & 7 || vm_read_overwrite(mach_task_self(), (vm_address_t)t, 4, (vm_address_t)&mg, &got) != KERN_SUCCESS || got != 4) return -1;
    if (t->magic != MAGIC('T', 'E', 'X', 0)) return -1;
    if (tw) *tw = (int)t->d.width;
    if (th) *th = (int)t->d.height;
    if (src) {
        if (mtl_tex_movie_write(t, src, w, h, row)) return (int)t->d.format;
        NVNcopyRegion r = {0, 0, 0, w, h, 1}; write_texels(t, NULL, &r, src, row, 0);
    }
    return (int)t->d.format;
}
// work the host finished on the CPU: the sync object counts as signalled at once (fence 0 is always complete)
int nvn_host_signal_sync(void *nvnsync) {
    sync_t *o = nvnsync;
    if (!o || o->magic != MAGIC('S', 'Y', 'N', 'C')) return -1;
    o->fence = 0; o->fenced = 1; return 0;
}
NVN(nvnTextureFlushTexels, void, const NVNtexture *t, const NVNtextureView *v, const NVNcopyRegion *r) { (void)t; (void)v; (void)r; }   // unified memory + dirty page tracking: nothing to flush
