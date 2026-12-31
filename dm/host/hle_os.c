// Host common miscellany: guest object side table, monotonic clock, C library imports that none of the modules define.
// (The former 136 HLE entries for nn::os/mem/lmem/C++ ABI have been deleted: the SDK brings its own nn::os, and at load time not one of these entries was resolved and used.)
#include <pthread.h>
#include "hle.h"
#include <mach/mach_time.h>
#include <stdatomic.h>

// ---------- Side table ----------
// Guest object -> host state, linear probing with backward-shift deletion: no deleted markers, so every key sits once in the run of
// occupied slots from its home slot, and an empty slot ends every search (t_objmap). Keys are guest pointers, never NULL.
#define OM_SIZE (1u << 18)
#define OM_MASK (OM_SIZE - 1)
static struct { const void *k; void *v; } g_om[OM_SIZE];
static pthread_mutex_t g_om_lock = PTHREAD_MUTEX_INITIALIZER;
static unsigned om_h(const void *k) { uint64_t x = (uint64_t)k; x ^= x >> 29; x *= 0xbf58476d1ce4e5b9ull; return (unsigned)(x >> 40) & OM_MASK; }
// The key's slot, or the empty slot that ends its run. Called with g_om_lock held
static unsigned om_find(const void *k) {
    unsigned i = om_h(k);
    while (g_om[i].k && g_om[i].k != k) i = (i + 1) & OM_MASK;
    return i;
}
void *objmap_get(const void *k) {
    pthread_mutex_lock(&g_om_lock);
    void *r = g_om[om_find(k)].v;   // an empty slot holds NULL
    pthread_mutex_unlock(&g_om_lock);
    return r;
}
void objmap_put(const void *k, void *v) {
    pthread_mutex_lock(&g_om_lock);
    unsigned i = om_find(k);
    g_om[i].k = k; g_om[i].v = v;
    pthread_mutex_unlock(&g_om_lock);
}
void *objmap_del(const void *k) {
    pthread_mutex_lock(&g_om_lock);
    unsigned i = om_find(k);
    void *r = g_om[i].v;
    if (g_om[i].k) {
        // Close the hole: each later entry of the run whose home slot is not after the hole (cyclically) moves back into it
        for (unsigned j = (i + 1) & OM_MASK; g_om[j].k; j = (j + 1) & OM_MASK)
            if (((j - om_h(g_om[j].k)) & OM_MASK) >= ((j - i) & OM_MASK)) { g_om[i] = g_om[j]; i = j; }
        g_om[i].k = NULL; g_om[i].v = NULL;
    }
    pthread_mutex_unlock(&g_om_lock);
    return r;
}
static _Atomic int g_tb_mode;   // 0=uninit, 1=1:1, 2=125/3 (Apple Silicon 24 MHz), 3=general
static uint32_t g_tb_numer, g_tb_denom;
static pthread_once_t g_tb_once = PTHREAD_ONCE_INIT;
static void tb_init_once(void) {
    mach_timebase_info_data_t tb = {0, 0};
    mach_timebase_info(&tb);
    g_tb_numer = tb.numer; g_tb_denom = tb.denom ? tb.denom : 1;
    int m = g_tb_numer == g_tb_denom ? 1 : (g_tb_numer == 125 && g_tb_denom == 3) ? 2 : 3;
    atomic_store_explicit(&g_tb_mode, m, memory_order_release);
}
static inline uint64_t ticks_to_ns(uint64_t t, int mode) {
    if (__builtin_expect(mode == 2, 1)) {
        // Exact division by 3 for every 64-bit unsigned x = t * 125: ceil(2^65 / 3) = 0xAAAAAAAAAAAAAAAB.
        uint64_t x = t * 125u;
        return (uint64_t)(((__uint128_t)x * 0xAAAAAAAAAAAAAAABull) >> 65);
    }
    if (mode == 1) return t;
    return t * g_tb_numer / g_tb_denom;
}
uint64_t now_ns(void) {
    int mode = atomic_load_explicit(&g_tb_mode, memory_order_acquire);
    if (__builtin_expect(!mode, 0)) {
        pthread_once(&g_tb_once, tb_init_once);
        mode = atomic_load_explicit(&g_tb_mode, memory_order_acquire);
    }
    return ticks_to_ns(mach_absolute_time(), mode);
}
// Guest clock: the system counters the guest can read (mrs cntpct gate, svc GetSystemTick) all go through here. Default = now_ns().
// Freeze (only for the test driver DM_TICK_HOLD): while frozen the guest clock does not advance ⇒ the game's next tick never comes due; after unfreezing the frozen duration is subtracted, the guest clock is continuous with no jump
// DM_DETCLOCK=<step ns> (for replay / test runs; product runs do not set it = wall clock): from the first present on the guest clock becomes "advance a fixed step per present", not following the wall clock --
// the client's per-frame dt and the server tick catch-up snapshots are both determined by the present count, so frame N in a run is byte-for-byte comparable between two passes of the same replay (the foundation of byte-for-byte picture proof).
// Before the first frame the wall clock is still used (the boot period has waits that poll by time, freezing would hang them); at the switch it continues from the guest clock value at that time, no jump. It does not advance while frozen.
static _Atomic uint64_t g_gfrozen, g_glag, g_gdet, g_guest_frame; static _Atomic int g_gfz, g_gdet_on; static uint64_t g_gdet_step = 1;
uint64_t dm_guest_frame(void) { return atomic_load(&g_guest_frame); }
static int detclock_cfg(void) {
    static int c = -1; if (c < 0) { const char *e = getenv("DM_DETCLOCK"); g_gdet_step = e ? strtoull(e, 0, 0) : 0; c = g_gdet_step > 0; }
    return c;
}
static uint64_t wall_guest_ns(void) { return atomic_load(&g_gfz) ? atomic_load(&g_gfrozen) : now_ns() - atomic_load(&g_glag); }
uint64_t guest_ns(void) { return atomic_load(&g_gdet_on) ? atomic_load(&g_gdet) : wall_guest_ns(); }
int guest_clock_pinned(void) { return atomic_load(&g_gdet_on) || atomic_load(&g_gfz); }
int guest_clock_frozen(void) { return atomic_load(&g_gfz); }
uint64_t guest_ns_at_host_time(uint64_t host_ns) {
    if (atomic_load(&g_gdet_on)) return atomic_load(&g_gdet);
    if (atomic_load(&g_gfz)) return atomic_load(&g_gfrozen);
    uint64_t lag = atomic_load(&g_glag);
    return host_ns >= lag ? host_ns - lag : 0;
}
// The system counter on that clock: 19.2 MHz on the Switch, 31.25 MHz (32 ns a tick) on the Switch 2, whose SDK reads cntpct_el0 and converts with that rate
// (nn::os::GetSystemTickFrequency answers 0x1dcd650, sdk 20.5.19 Ounce). Read at 19.2 MHz, every tick span a Switch 2 game measured came out 1.63 times too short, and the
// same clock's GPU timestamps 1.63 times too late: Donkey Kong Bananza's frame-rate controller took its frame for seconds long and held it at 20 fps (present interval 3)
uint64_t guest_ticks(void) {
    uint64_t t = dm_sdk_ounce() ? guest_ns() / 32 : guest_ns() * 12 / 625;
    dm_clock_ticks[dm_clock_reads & 3] = t;
    return t;
}
__attribute__((weak)) void dm_cheats_present(void) {}   // strong definition in hle_cheats.c; standalone tests linking hle_os.c without cheats stay no-ops
int dm_detclock_enabled(void) { return detclock_cfg() && atomic_load(&g_gdet_on); }
void dm_guest_frame_tick(void) {
    crash_watch_frame();
    atomic_fetch_add(&g_guest_frame, 1);
    dm_cheats_present();   // apply enabled cheats once per presented guest frame across NVN, Vulkan, and OpenGL
    if (!detclock_cfg()) return;
    if (!atomic_load(&g_gdet_on)) {
        atomic_store(&g_gdet, wall_guest_ns()); atomic_store(&g_gdet_on, 1);
        LOG("DM_DETCLOCK: from the first present on, the guest clock advances by presents, step %llu ns", (unsigned long long)g_gdet_step); return;
    }
    if (!atomic_load(&g_gfz)) atomic_fetch_add(&g_gdet, g_gdet_step);
}
static void guest_clock_freeze_apply(int on) {
    if (on && !atomic_load(&g_gfz)) { atomic_store(&g_gfrozen, now_ns() - atomic_load(&g_glag)); atomic_store(&g_gfz, 1); }
    else if (!on && atomic_load(&g_gfz)) { atomic_store(&g_glag, now_ns() - atomic_load(&g_gfrozen)); atomic_store(&g_gfz, 0); }
}
// Freezing has several reasons (0 testing, 1 app in background, 2 system keyboard, 3 NVN prepare, 4 NVN archive init, 5 AlwaysSuspend applet, 6 Mac focus pause):
// freeze if any holds, release only when all are lifted -- otherwise "switch to background and back while the keyboard is up" or "archive init finishes inside the prepare step"
// would release the clock early
static pthread_mutex_t g_gfz_mu = PTHREAD_MUTEX_INITIALIZER; static unsigned g_gfz_reasons;
// A suspended application does not run: Horizon suspends the whole process out of focus, iOS suspends a background app. The host freezes the guest clock in the background but its
// guest threads go on until they block, so a guest reading the clock twice there saw no time pass. Super Mario Galaxy 2's frame pacing (main+0x5926a8) took the interval between two
// frames as its period, got 0, and the next frame's loop that steps by it (main+0x9abd0) never ended. The same stall on the render thread during the host's first-submission prepare
// step or pipeline archive open (reasons 3 and 4: seconds on a slow disk or cold prebuild) let Vanillaware's main thread skip hundreds of frames and advance into texture teardown
// before frame 1 finished (13 Sentinels: Aegis Rim, SIGSEGV at main+0x309128 / +0x309e28). Guest reads of the system counter (the cntpct gate, svc GetSystemTick) wait while any
// GFZ_WAIT_MASK reason holds. Graphics host work can read the frozen clock during lifecycle and prepare waits so the graphics drain can finish.
enum {
    GFZ_APPLET = 1u << DM_CLOCK_APPLET,
    GFZ_MAC_FOCUS = 1u << DM_CLOCK_MAC_FOCUS,
    GFZ_PARK_MASK = GFZ_APPLET | GFZ_MAC_FOCUS,
    GFZ_WAIT_MASK = (1u << 1) | (1u << 3) | (1u << 4) | GFZ_PARK_MASK,
};
static pthread_cond_t g_gfz_cv = PTHREAD_COND_INITIALIZER; static _Atomic unsigned g_gfz_wait;
static void guest_wait_for(unsigned mask) {
    pthread_mutex_lock(&g_gfz_mu);
    while (g_gfz_reasons & mask) pthread_cond_wait(&g_gfz_cv, &g_gfz_mu);
    pthread_mutex_unlock(&g_gfz_mu);
}
// Each read also counts on the reading thread: a run of yields whose passes read the clock is a wait for a time, which the yield back-off sleeps from its start (hle_thread.c thr_yield)
__thread uint64_t dm_clock_reads;
__thread uint64_t dm_clock_ticks[4];
void guest_clock_wait(void) {
    if (!atomic_load(&g_gfz_wait)) return;
    guest_wait_for(atomic_load(&dm_host_work) ? GFZ_APPLET : GFZ_WAIT_MASK);
}
void guest_clock_read_wait(void) { dm_clock_reads++; guest_clock_wait(); }
void guest_applet_wait(void) {
    unsigned mask = atomic_load_explicit(&dm_host_work, memory_order_relaxed) ? GFZ_APPLET : GFZ_PARK_MASK;
    if (!(atomic_load_explicit(&g_gfz_wait, memory_order_relaxed) & mask)) return;
    dm_thread_native_wait(1);
    guest_wait_for(mask);
    dm_thread_native_wait(0);
}
void guest_clock_freeze_for(int reason, int on) {
    pthread_mutex_lock(&g_gfz_mu);
    if (on) g_gfz_reasons |= 1u << reason; else g_gfz_reasons &= ~(1u << reason);
    guest_clock_freeze_apply(g_gfz_reasons != 0);
    unsigned wait = g_gfz_reasons & GFZ_WAIT_MASK;
    unsigned old = atomic_exchange(&g_gfz_wait, wait);
    if (old & ~wait) pthread_cond_broadcast(&g_gfz_cv);   // applet waiters can also resume when another clock freeze still holds
    pthread_mutex_unlock(&g_gfz_mu);
}
void guest_clock_freeze(int on) { guest_clock_freeze_for(0, on); }
// Entropy source: true random by default (arc4random); with DM_DETCLOCK on it becomes a fixed-seed splitmix64 stream (so that replay pictures are byte-for-byte comparable, the camp blue fire particles differed between two passes).
// The two outlets (libc getentropy, svc GetInfo RandomEntropy) share one stream; the call count is reported in the log (first call and every 1000 calls)
static _Atomic uint64_t g_detrng = 0x5357444554524e47ull; static _Atomic uint64_t g_detrng_n;
uint64_t dm_entropy64(void) {
    if (!detclock_cfg()) return ((uint64_t)arc4random() << 32) | arc4random();
    uint64_t z = atomic_fetch_add(&g_detrng, 0x9E3779B97F4A7C15ull) + 0x9E3779B97F4A7C15ull;
    z = (z ^ (z >> 30)) * 0xBF58476D1CE4E5B9ull; z = (z ^ (z >> 27)) * 0x94D049BB133111EBull; z ^= z >> 31;
    uint64_t n = atomic_fetch_add(&g_detrng_n, 1) + 1; if (n == 1 || n % 1000 == 0) LOG("DM_DETCLOCK: deterministic entropy call %llu", (unsigned long long)n);
    return z;
}
HLE("getentropy", int, g_getentropy, void *p, size_t n) {
    if (!detclock_cfg()) { arc4random_buf(p, n); return 0; }
    for (size_t i = 0; i < n; i += 8) { uint64_t v = dm_entropy64(); memcpy((uint8_t *)p + i, &v, n - i < 8 ? n - i : 8); }
    return 0;
}
// The SDK's own getentropy (Unicorn Overlord, SDK 16.2.4: std::random_device at nnMain) fills through nn::crypto::GenerateCryptographicallyRandomBytes, which opens the csrng service;
// Pokémon Legends: Z-A (SDK 19) calls it first thing in nnMain (main+0x1734b4)
// (InitializeCsrng → sm::Initialize, the game aborted there). The call goes through the sdk's PLT, so the takeover gives it the same stream as getentropy above
HLE_FORCE("_ZN2nn6crypto36GenerateCryptographicallyRandomBytesEPvm", "csrng service; host entropy (the getentropy stream)", void, g_csrng_bytes, void *p, size_t n) {
    g_getentropy(p, n);
}

// ---------- getenv: the game profile's game_env ----------
// Horizon gives a program no environment, and the SDK's C library starts with an empty environ. Runtimes that take their settings from the environment then run on defaults sized for the
// Switch's 64 GB alias region: Absolum's .NET GC (NativeAOT) reserves 5 × its heap limit as its region range, 3.75 GB, unless DOTNET_GCRegionRange says otherwise.
// The profile's game_env (KEY=VALUE, separated by spaces; DM_GAME_ENV overrides it, also from Documents/env.txt) answers getenv for those names; any other name goes to the SDK's own getenv
static const char **g_env_kv;   // "KEY=VALUE" strings, NULL-terminated
static void game_env_init(void) {
    const char *e = getenv("DM_GAME_ENV"); if (!e) e = DM_GAME_ENV;
    int n = 0; for (const char *p = e; *p; p++) n += *p == '=';
    if (!(g_env_kv = calloc((size_t)n + 1, sizeof *g_env_kv))) die("game_env allocation failed");
    char *s = strdup(e); int k = 0;
    for (char *t = strtok(s, " "); t && k < n; t = strtok(NULL, " ")) if (strchr(t, '=')) g_env_kv[k++] = t;
    if (k) LOG("game environment (%s): %s", getenv("DM_GAME_ENV") ? "DM_GAME_ENV" : "game profile game_env", e);
    else free(s);   // no accepted entry points into the copy
}
static const char *const *game_env(void) { static pthread_once_t once = PTHREAD_ONCE_INIT; pthread_once(&once, game_env_init); return g_env_kv; }
HLE_FORCE("getenv", "the game profile's game_env answers its names; the SDK's own getenv (an empty environ on Horizon) the rest", char *, g_getenv, const char *name) {
    static char *(*orig)(const char *);
    size_t n = name ? strlen(name) : 0;
    for (const char *const *p = game_env(); n && *p; p++) if (!strncmp(*p, name, n) && (*p)[n] == '=') return (char *)*p + n + 1;
    if (g_is_arm32) return NULL;
    if (!orig && !(orig = guest_sym("getenv"))) return NULL;
    return orig(name);
}

// ---------- nn::mem::StandardAllocator::Allocate(size): large blocks aligned to 64 KB ----------
// 13 Sentinels 1.10's own malloc (main 4b632573…, main+0x310550) is StandardAllocator::Allocate(size). It gets the storage of a GPU memory pool from malloc rounded only to 4 KB (main+0x3073b8),
//   then cuts three ring heaps out of the pool at 64 KB alignment relative to the GPU address (main+0x30c118), and the pool size is exactly their sum (main+0x307adc). On the Switch a pool's GPU address is aligned to a big page;
//   the host's GPU address is the CPU address, which is only 4 KB aligned, so up to 60 KB is lost at the start, the third ring heap (16 MB, used by the main thread's allocations while a command buffer is recorded) does not fit and keeps base 0,
//   and the first allocation while recording writes through a null pointer (main+0x2fa9a0, when the prologue enters its first battle).
// Unicorn Overlord 1.05 (main c841ffe2…), the same engine: operator new (main+0x5a55d4) takes the calling thread's ring heap (bump allocator main+0x5b8504: cursor +0x20 starts at the base) and one kept base 0.
//   Past the title screen the first allocation from it returned 0, which operator new's null check skipped, and the next returned 0x200; its constructor (main+0x5a3224 via main+0x4c754) wrote to 0x268.
//   Allocations of 64 KB or more are always aligned to 64 KB (Allocate(size, 0x10000)), putting pool storage on a 64 KB boundary for every game under the host's GPU = CPU address space.
static void *(*g_sa_alloc)(void *, size_t), *(*g_sa_alloc_al)(void *, size_t, size_t);
static _Atomic int g_sa_ready;
static pthread_once_t g_sa_once = PTHREAD_ONCE_INIT;
static void sa_init(void) {
    module_t *ms[16]; int nms = dm_sdk_modules(ms, 16);   // sdk, else the subsdk module that defines it
    for (int i = 0; i < nms && !(g_sa_alloc && g_sa_alloc_al); i++) {
        if (!g_sa_alloc) g_sa_alloc = module_sym(ms[i], "_ZN2nn3mem17StandardAllocator8AllocateEm");
        if (!g_sa_alloc_al) g_sa_alloc_al = module_sym(ms[i], "_ZN2nn3mem17StandardAllocator8AllocateEmm");
    }
    if (!g_sa_alloc || !g_sa_alloc_al) die("StandardAllocator::Allocate not found in the SDK");
    atomic_store_explicit(&g_sa_ready, 1, memory_order_release);
}
// Direct tail-call into the SDK's own StandardAllocator::Allocate on the caller's stack: avoids a big-stack switch on every allocation.
HLE_FORCE_DIRECT("_ZN2nn3mem17StandardAllocator8AllocateEm", "passed to the SDK; allocations ≥ 64 KB are 64 KB aligned (memory pool start on the single address space)", void *, h_mem_SAAllocate, void *self, size_t size) {
    if (__builtin_expect(!atomic_load_explicit(&g_sa_ready, memory_order_acquire), 0))
        pthread_once(&g_sa_once, sa_init);
    return size >= 0x10000 ? g_sa_alloc_al(self, size, 0x10000) : g_sa_alloc(self, size);
}

// ---------- nn::os::TryReceive[Light]MessageQueue: back off tight empty spin loops ----------
// Forward directly to the SDK's own implementation (zero layout assumptions across SDK versions) on the host stack
// (some polling threads have 4 KB guest stacks, e.g. Drag x Drive's game::ControllerModule), then notify dm_mq_poll so
// tight zero-SVC empty-queue spin loops back off instead of pinning a host core.
__attribute__((weak)) void dm_mq_poll(const void *q, uint64_t lr, int got) { (void)q; (void)lr; (void)got; }   // strong definition in hle_thread.c; standalone tests linking hle_os.c without hle_thread.c stay no-ops
typedef uint8_t (*try_recv_mq_fn)(uint64_t *, void *);
static _Atomic(try_recv_mq_fn) g_try_recv_lmq, g_try_recv_mq;
HLE_FORCE("_ZN2nn2os27TryReceiveLightMessageQueueEPmPNS0_21LightMessageQueueTypeE", "passed to the SDK; tight empty-queue spin loops back off (dm_mq_poll)", uint8_t, h_os_TryReceiveLightMessageQueue, uint64_t *out, void *q) {
    try_recv_mq_fn fn = atomic_load_explicit(&g_try_recv_lmq, memory_order_acquire);
    if (__builtin_expect(!fn, 0)) {
        fn = (try_recv_mq_fn)guest_sym("_ZN2nn2os27TryReceiveLightMessageQueueEPmPNS0_21LightMessageQueueTypeE");
        if (!fn) die("nn::os::TryReceiveLightMessageQueue not found in the SDK");
        atomic_store_explicit(&g_try_recv_lmq, fn, memory_order_release);
    }
    uint8_t got = fn(out, q);
    dm_mq_poll(q, (uint64_t)(uintptr_t)dm_bigstack_caller(__builtin_return_address(0)), got != 0);
    return got;
}
HLE_FORCE("_ZN2nn2os22TryReceiveMessageQueueEPmPNS0_16MessageQueueTypeE", "passed to the SDK; tight empty-queue spin loops back off (dm_mq_poll)", uint8_t, h_os_TryReceiveMessageQueue, uint64_t *out, void *q) {
    try_recv_mq_fn fn = atomic_load_explicit(&g_try_recv_mq, memory_order_acquire);
    if (__builtin_expect(!fn, 0)) {
        fn = (try_recv_mq_fn)guest_sym("_ZN2nn2os22TryReceiveMessageQueueEPmPNS0_16MessageQueueTypeE");
        if (!fn) die("nn::os::TryReceiveMessageQueue not found in the SDK");
        atomic_store_explicit(&g_try_recv_mq, fn, memory_order_release);
    }
    uint8_t got = fn(out, q);
    dm_mq_poll(q, (uint64_t)(uintptr_t)dm_bigstack_caller(__builtin_return_address(0)), got != 0);
    return got;
}
