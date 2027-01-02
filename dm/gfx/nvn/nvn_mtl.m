// Metal execution layer of the NVN null device, see nvn_mtl.h.
#import <Metal/Metal.h>
#import <QuartzCore/CAMetalLayer.h>
#import <QuartzCore/CAMetalDisplayLink.h>
#import <MetalFX/MetalFX.h>
#undef I   // MetalFX brings in <complex.h>, whose I (the imaginary unit) would shadow the local tables named I below
#import <ImageIO/ImageIO.h>
#import <UniformTypeIdentifiers/UniformTypeIdentifiers.h>
#include <mach/mach_time.h>
#include <mach/mach.h>
#include <arm_neon.h>
#include <dlfcn.h>
#include <sys/stat.h>
#include <sys/mman.h>
#include <sys/sysctl.h>
#include <fcntl.h>
#include <sched.h>
#include <zlib.h>
__asm__(".linker_option \"-lz\"");   // system libz: reads compressed pso_manifest.tsv.gz without extra link flags in Makefiles or Xcode
#include <TargetConditionals.h>
#if TARGET_OS_OSX
#include <IOKit/IOKitLib.h>   // the GPU's core count (nvn_geometry.inc mesh_scratch)
#include <notify.h>
#include <libkern/OSThermalNotification.h>   // the thermal pressure level (the GPU clock keeper's gk_pressure)
#endif
#include <os/os_sync_wait_on_address.h>   // the uniform copy hand-off (nvn_rec.h ubc_wait)
#if TARGET_OS_IPHONE
#include <os/proc.h>   // os_proc_available_memory: for the memory readout line
#endif
#include "nvn_aniso.h"
#include "nvn_gmem_map.h"
#include "nvn_mtl.h"
#import "nvn_gpuarchiver.h"
#import "nvn_arch_file.h"
#import "nvn_device.h"
#include "nvn_arch_trim.h"
#include "nvn_queue.h"
#include <mach/mach.h>
#include "nvn_obj.h"
#include "../tex/nvn_fmt_mtl.h"
#include "../tex/nvn_deswizzle.h"
#include "../tex/nvn_deswizzle_gpu.h"
#include "nvn_builtin.h"
#include "host_msl.h"
#include "nvn_dirty.h"
#include "nvn_depth_clear.h"
#include "nvn_dbnd.h"   // depth bounds (OP_DEPTH_BOUNDS)
#include "nvn_refl.h"
#include "nvn_border.h"
#include "nvn_rows.h"
#include "nvn_primitive.h"
#include "nvn_link_drain.h"
#include "nvn_link_latch.h"
#include "nvn_gpu_keep.h"
#include "nvn_present_history.h"
#include "nvn_timestamp.h"
#include "nvn_pso_ds.h"
#include "msl_image.h"
#include "../../host/programs_tsv.h"
const char *dm_sh_chain(void);   // defined in dmsh_chain.c (the sole consumer of dmsh_chain.h) so a chain bump does not invalidate nvn_mtl.m or the gfx tests that include it
#define DMSH_CHAIN dm_sh_chain()
#include <game_profile.h>   // runtime game profile (profile id, the profile's switches)
// Texture slot table per stage: 0-127 the combined handles (nvnCommandBufferBindTexture), 128-255 the separate texture binds (NVN_SEPTEX_SLOT0, nvn_obj.h)
#define NTEX 256
// The NVN driver's constant segments c0 and c2 (byte offsets, slot counts) and the binding kinds of the shader reflection have one definition, which the shader build reads too (dmsh_build.py through dmsh_abi.py)
#include "dmsh_abi.h"
// c2 holds the handle tables (DMSH_C2_*), c0 the storage buffer table of each stage at DMSH_C0_SSBO_<stage> + 0x10 r (address 64 bits, size 32 bits). The replay fills one DMSH_DRV_SIZE buffer per segment a shader reads
_Static_assert(DMSH_C2_TEX + DMSH_C2_ROW * DMSH_C2_TEX_SLOTS == DMSH_C2_SEPTEX && DMSH_C2_SEPTEX + DMSH_C2_ROW * DMSH_C2_SEP_SLOTS == DMSH_C2_SAMP && DMSH_C2_SAMP + DMSH_C2_ROW * DMSH_C2_SEP_SLOTS <= DMSH_DRV_SIZE && NVN_SEPTEX_SLOT0 + DMSH_C2_SEP_SLOTS == NTEX, "NVN driver handle tables");
_Static_assert(DMSH_C0_CS_UBO + DMSH_C0_ROW * DMSH_C0_CS_UBO_SLOTS == DMSH_C0_SSBO_CS && DMSH_C0_SSBO_PS + DMSH_C0_ROW * DMSH_C0_SSBO_SLOTS <= DMSH_C0_POINT_SIZE && DMSH_C0_POINT_SIZE + 4 <= DMSH_C0_SAMPLE_TABLE &&
               DMSH_C0_SAMPLE_TABLE + DMSH_C0_SAMPLE_BYTES <= DMSH_C0_SAMPLE_INFO && DMSH_C0_SAMPLE_INFO + 16 <= DMSH_C0_BASE_INSTANCE && DMSH_C0_BASE_INSTANCE + 4 <= DMSH_C0_SSBO_TS && DMSH_C0_SSBO_TS + DMSH_C0_ROW * DMSH_C0_SSBO_SLOTS == DMSH_C0_SSBO_MS && DMSH_C0_SSBO_MS + DMSH_C0_ROW * DMSH_C0_SSBO_SLOTS <= DMSH_C0_MESH_DIM && DMSH_C0_MESH_DIM + 12 <= DMSH_DRV_SIZE, "NVN driver c0 tables");
// Geometry's counter/output addresses are c0+0x410/0x430 (NieR:Automata's MOVC/IADDC pairs); they use the logical NVN stage even when Metal executes a compute kernel.
static int c0_ssbo_base(int stage, int mesh_kind) {
    return stage == 0 ? DMSH_C0_SSBO_VS : stage == 1 ? DMSH_C0_SSBO_PS : stage == 2 ? DMSH_C0_SSBO_GS : stage == 5 ? DMSH_C0_SSBO_CS :
           stage == 3 ? (mesh_kind == 1 ? DMSH_C0_SSBO_TS : -1) : stage == 4 ? (mesh_kind == 2 ? DMSH_C0_SSBO_MS : DMSH_C0_SSBO_DS) : -1;
}   // NVN stages 0 vertex, 1 pixel, 2 geometry, 3 task/hull (hull base never seen), 4 mesh/domain, 5 compute
// The handle a texture binding of slot reg reads: as c2 holds it (encode_args fills c2 the same way), a combined slot past 31 shares its word with an image slot, and a bound image
// is what lies there. A texture instruction on an image handle names such a slot: a size query of the image a compute shader writes (Unreal's GetDimensions on a RWTexture3D,
// dmsh_reflect.py decode_tex). DRAGON QUEST VII Reimagined's volumetric lightmap indirection patch read the empty texture slot 32 there, got a 1x1 size and wrote only cell (0, 0, 0)
static inline uint64_t tex_slot_h(const uint64_t *tex, const uint64_t *img, unsigned reg) {
    return reg >= 32 && reg - 32 < DMSH_C2_IMG_SLOTS && img[reg - 32] ? img[reg - 32] : reg < NTEX ? tex[reg] : 0;
}
static uint64_t c2_handle(int stage, unsigned b);   // the handle c2 holds at byte b (defined with the draw state, TEXA / SAMPA)
#include "nvn_hmap.h"
#include "nvn_owner.h"   // the serial tables (serial_put, tex_put, tex_get, the pins, the held counts) and their lock g_smu
#import "nvn_mem.h"      // Layer 1: memory pools, zero-copy buffers, GPU write history, submit-time snapshots, and scratch arenas
#import "nvn_shader.h"   // Layer 2: shader maps, packed library I/O, reflection/specialization, c1 banks, side libraries, builtins
#import "nvn_tex_mtl.h"  // Layer 2: texture metadata, format/pixel helpers, packaged edges/spares, sparse textures, gws/cpu tracking, movie & write-through staging
#import "nvn_pso.h"      // Layer 3: Metal 4 pipeline compilation, archives, base specialization, hybrid pulling, prewarm & export
#import "nvn_present.h"  // Layer 4: swapchain presentation, HDR, MetalFX present upscaling, display link, snapshots, framegen, clock keeper
#include "../../host/dm.h"
#include "../../host/front_mac_present.h"
#import <CommonCrypto/CommonDigest.h>
#include <stdarg.h>
#include <mach-o/dyld.h>
#include <mach-o/fat.h>
#include <libkern/OSByteOrder.h>
#include <libgen.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>
#include <stdatomic.h>
#include <errno.h>
#include <execinfo.h>
#include <os/lock.h>
#include <objc/runtime.h>
#include <objc/message.h>
// Function parameters in this file are never retained again in the callee (the caller / global tables already hold them, and lifetime is guaranteed by defer_obj_release): saves a retain / release pair per call on the hot path
#pragma clang attribute push(__attribute__((objc_externally_retained)), apply_to = function)

#define MLOG(...) dm_log("[dm] [nvn-mtl] " __VA_ARGS__)   // one line under one lock, written on the host stack when the caller is on a guest stack (dm.h dm_log): command recording runs on the game thread's stack
#define MDIE(...) do { MLOG("FATAL " __VA_ARGS__); abort(); } while (0)
static void *realloc_or_die(void *p, size_t bytes, const char *what) {   // for a table the host cannot go on without: never NULL, so the caller cannot write through it or lose the old one
    void *grown = realloc(p, bytes); if (!grown) MDIE("no memory for %s (%zu bytes)", what, bytes);
    return grown;
}

static void warm_claim(void);
#ifndef guest_clock_freeze_for
void guest_clock_freeze_for(int reason, int on);
#endif

static int g_nvn_deswz_gpu;
static id<MTLSharedEvent> g_read_ev; static _Atomic uint64_t g_read_v;
#define ALLOC_MAX 8
enum { ALLOC_SHARE = 64 };   // submissions one allocator serves before the next takes another (see g_alloc_fence)
// The most submissions mtl_sub_begin lets stand uncompleted: ALLOC_MAX allocators of ALLOC_SHARE submissions each. It sizes what is held per submission in flight (POST_RING, VIS_RING)
enum { SUB_FLIGHT_MAX = ALLOC_MAX * ALLOC_SHARE };
static id<MTL4CommandAllocator> g_alloc4[ALLOC_MAX]; static int g_alloc_n, g_alloc_cur;   // Command allocator pool of the main submission: at start pick one whose Metal feedback has returned, create a new one if there is none (wait only at the cap)
static id<MTL4CommandAllocator> g_up_alloc4[3];
static id<MTL4ArgumentTable> g_vt, g_ft, g_ct, g_up_ct, g_ot;   // g_ot: the object stage of a task / mesh draw (mesh_tasks_draw)
static uint64_t g_vt_addr[31]; static uint32_t g_vt_stride[31], g_vt_valid, g_vt_stride_valid;
static uint64_t g_ft_addr[31]; static uint32_t g_ft_valid;   // the fragment table's addresses as last set (enc_r_args): a waiting run of mesh draws is drawn before one changes
static unsigned g_vbuf_dirty = 0xffffu;   // vertex stream slots whose vertex-table slot may be stale (bind_vbufs / enc_r_vbuf)
static void geo_mesh_ft_change(void);   // nvn_geometry.inc
static uint64_t g_vbuf_resolve, g_vbuf_reuse, g_vbuf_set, g_vbuf_skip, g_vbuf_copies, g_vbuf_copy_bytes;   // copies: vertex streams at addresses not 4-byte aligned (vbuf_unaligned)
static void cb_end(id cb, id<MTLResidencySet> also);   // every Metal 4 command buffer ends here (after nvn_rec.h)
static id<MTLSharedEvent> g_ev;
static void (*g_active_fence_between)(void);    // test hook (t_sparse_shadow): runs between mtl_active_fence's two reads; the host never sets it
static int g_cut_copy;                          // a buffer → texture copy was encoded since the last commit: the next pass boundary commits the segment (sub_cut)
static pthread_mutex_t g_done_mu = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t g_cv = PTHREAD_COND_INITIALIZER;
static _Atomic uint64_t g_fb_done;              // Highest fence through which Metal's real commit feedback has run (never advanced by post_early; gates MTL4CommandAllocator reset/release)
static _Atomic(uint32_t *) g_mesh_scr;         // the mesh scratch buffer's head words, once made (nvn_geometry.inc mesh_scratch): post_complete publishes g_done there
static uint64_t g_cm_mdraws;
static uint64_t g_cm_enc, g_cm_enc0, g_cm_mdraws0, g_cm_hist[7], g_cm_big_enc, g_cm_big_draws, g_cm_big_z;   // per submission: encoders begun and Metal draws, by size, the largest (DM_NVN_ALLOCPROF=2)
static int g_allocprof = -1; static uint64_t g_ap_bytes[64], g_ap_fn[8];
static uint64_t g_md_masked_calls, g_md_masked, g_md_counted_calls, g_md_counted;   // indirect-count multi-draws: masked (every record up to the maximum encoded) and counted, with the draws each encoded
static uint64_t g_cm_in[4], g_cm_out, g_cm_inn[4]; static int g_cm_kind = -1;   // DM_NVN_ALLOCPROF=2: command memory added inside render [0] / compute [1] encoders, and between encoders
static void cm_enc_mark(int kind) {   // kind 0 / 1: an encoder begins; -1: it ends
    id<MTL4CommandAllocator> a = g_allocprof == 2 ? g_alloc4[g_alloc_cur] : nil;
    if (!a) return;
    static __unsafe_unretained id last; static uint64_t lz; uint64_t z = a.allocatedSize;
    if (a == last && z >= lz) { if (g_cm_kind >= 0) g_cm_in[g_cm_kind] += z - lz; else g_cm_out += z - lz; }   // kinds 2 / 3: a render / compute encoder being made
    last = a; lz = z; g_cm_kind = kind; if (kind >= 0) g_cm_inn[kind]++;
}
// DM_NVN_ALLOCPROF=2: command memory. Each main submission takes a fresh command allocator (an allocator keeps its high-water size across resets), so its size is what that submission
// encoded; its growth (in chunks of about 2 MB) is charged to the replayed operation that caused it
static uint64_t g_cm_op[64], g_cm_opn[64], g_cm_sub_n, g_cm_sub_sum, g_cm_sub_max, g_cm_last;
static int allocprof_level(void) { if (g_allocprof < 0) { const char *e = getenv("DM_NVN_ALLOCPROF"); g_allocprof = e ? (atoi(e) > 1 ? 2 : 1) : 0; } return g_allocprof; }
// Diagnostic only: inclusive wall/CPU time on the replay thread. No GPU waits
// are added, and no clocks are read when DM_NVN_CPUPROF is absent or zero.
// Counters stay thread-local on the replay thread and cp_report runs at the end
// of mtl_sub_commit (when no phase is open), so each 5 s window has one exact
// publish/reset boundary with no cross-thread synchronization or split samples.
// With DM_NVN_ENC_THREAD=1, phases measure replay/recording on the replay thread
// (dm-encode does not record into these counters).
typedef struct { uint64_t wall, cpu; } cp_stamp;
static _Thread_local uint64_t g_cp_wall[8], g_cp_cpu[8], g_cp_calls[8], g_cp_last;
static _Thread_local uint64_t g_cp_geo_waited, g_cp_geo_safe;
static int cp_on(void) { static _Thread_local int on = -1; if (on < 0) { const char *e = getenv("DM_NVN_CPUPROF"); on = e && atoi(e); } return on; }
static cp_stamp cp_begin(void) {
    if (!cp_on()) return (cp_stamp){0};
    return (cp_stamp){clock_gettime_nsec_np(CLOCK_MONOTONIC_RAW), clock_gettime_nsec_np(CLOCK_THREAD_CPUTIME_ID)};
}
static void cp_end(int phase, cp_stamp start) {
    if (!start.wall) return;
    g_cp_cpu[phase] += clock_gettime_nsec_np(CLOCK_THREAD_CPUTIME_ID) - start.cpu;
    g_cp_wall[phase] += clock_gettime_nsec_np(CLOCK_MONOTONIC_RAW) - start.wall;
    g_cp_calls[phase]++;
}
static void cp_report(void) {
    if (!cp_on()) return;
    uint64_t now = clock_gettime_nsec_np(CLOCK_MONOTONIC_RAW);
    if (!g_cp_last) { g_cp_last = now; return; }
    if (now - g_cp_last < 5000000000ull) return;
    static const char *names[] = {"pass_end", "pass_begin", "pipeline", "arguments", "texture", "draw", "geometry_setup", "index"};
    char line[1000] = {0}; size_t at = 0;
    for (int i = 0; i < 8; i++) if (g_cp_calls[i]) {
        int n = snprintf(line + at, sizeof line - at, " %s %llu calls %.2f/%.2f ms CPU/wall;", names[i], (unsigned long long)g_cp_calls[i], g_cp_cpu[i] / 1e6, g_cp_wall[i] / 1e6);
        if (n > 0) at += (size_t)n < sizeof line - at ? (size_t)n : sizeof line - at - 1;
    }
    MLOG("[cpuprof] inclusive phases over %.2f s (nested phases overlap):%s", (now - g_cp_last) / 1e9, line);
    if (g_cp_geo_waited || g_cp_geo_safe) MLOG("[cpuprof] geometry CPU reads: waited %llu / proven safe %llu", (unsigned long long)g_cp_geo_waited, (unsigned long long)g_cp_geo_safe);
    memset(g_cp_wall, 0, sizeof g_cp_wall); memset(g_cp_cpu, 0, sizeof g_cp_cpu); memset(g_cp_calls, 0, sizeof g_cp_calls); g_cp_last = now;
    g_cp_geo_waited = g_cp_geo_safe = 0;
}
#define AP_B uint64_t _ap0 = g_allocprof > 0 ? g_dev.currentAllocatedSize : 0; cp_stamp _cp0 = cp_begin()
#define AP_E(i) do { if (g_allocprof > 0) { uint64_t _n = g_dev.currentAllocatedSize; if (_n > _ap0) g_ap_fn[i] += _n - _ap0; } cp_end(i, _cp0); } while (0)   // Per-frame arenas created so far (4 MiB each; for the memory report)
static _Atomic int g_last_commit_error;
static _Atomic int g_up_pending;

// macOS revokes a process's GPU access after GPU hangs or faults it caused: from then on every command buffer comes back MTL4CommandQueueErrorAccessRevoked ("Ignored (for causing
// prior/excessive GPU errors)", kIOGPUCommandBufferCallbackErrorSubmissionsIgnored) without running, the GPU signals no fence again and nothing is drawn; the game in #1326 ran about
// 70 s like that before it aborted, and in full screen WindowServer froze. The first one stops the game: presents stop and the front end closes the game, while post_complete raises
// the shared event (g_ev) from the CPU to every fence whose feedback has come back (covering both revoked access and recoverable GPU errors). The feedback still comes, promptly, so
// g_done moves as before and no command allocator is reset before Metal has handed its command buffer back. A hang or a fault alone is not enough: the GPU recovers from those, and a
// command buffer discarded as the victim of another's error comes back with a timeout too while the game goes on, as it did in #1326's second run
static _Atomic int g_gpu_lost;
void front_gpu_lost(void);
__attribute__((weak)) void front_gpu_lost(void) { MDIE("GPU access revoked: macOS runs none of this process's GPU work any more"); }   // the Mac front end leaves full screen, says why and quits
__attribute__((weak)) void dm_session_events_end_gpu_lost(void) {}   // session_events.c provides the strong definition (graphics unit tests link without it)
// Metal 4 reports a commit's error as MTL4CommandQueueErrorTimeout with no text, and the command buffer's own error underneath (NSUnderlyingErrorKey, NSMultipleUnderlyingErrorsKey):
// every command buffer error in both #1326 logs has that shape. Only this domain counts: an innocent victim's IOGPU error underneath has code 5 too
static int gpu_err_has(NSError *e, NSInteger code, int depth) {
    if (!e || depth > 3) return 0;
    if (e.code == code && [e.domain isEqualToString:MTL4CommandQueueErrorDomain]) return 1;
    for (NSError *u in e.underlyingErrors) if (gpu_err_has(u, code, depth + 1)) return 1;
    return 0;
}
// A merged Metal 4 commit packs every command buffer's error into NSMultipleUnderlyingErrorsKey, so a commit that hung carries both the guilty hang/fault and trailing InnocentVictim discards (issue #3747).
// Inspect each node's own localizedDescription and recurse into underlyingErrors: return 1 only when every underlying error is InnocentVictim (and optionally SubmissionsIgnored / AccessRevoked).
static int gpu_err_only_victim(NSError *e, int include_ignored, int depth) {
    if (!e || depth > 3) return 0;
    NSString *d = e.localizedDescription;
    if ([d containsString:@"InnocentVictim"]) return 1;
    if (include_ignored && ([d containsString:@"SubmissionsIgnored"] || (e.code == MTL4CommandQueueErrorAccessRevoked && [e.domain isEqualToString:MTL4CommandQueueErrorDomain]))) return 1;
    NSArray<NSError *> *u = e.underlyingErrors;
    if (!u.count) return 0;
    for (NSError *c in u) if (!gpu_err_only_victim(c, include_ignored, depth + 1)) return 0;
    return 1;
}
static void gpu_lost_check(NSError *e, const char *where) {
    if (!e || atomic_load(&g_gpu_lost) || !gpu_err_has(e, MTL4CommandQueueErrorAccessRevoked, 0) || atomic_exchange(&g_gpu_lost, 1)) return;
    uint64_t rv = atomic_load(&g_read_v);
    if (g_read_ev && rv && g_read_ev.signaledValue < rv) g_read_ev.signaledValue = rv;
    gpu_keep_wake();
    MLOG("[RED] GPU access revoked: the %s command buffer was ignored (fences back %llu of %llu); macOS runs none of this process's GPU work any more, so the game stops", where,
         (unsigned long long)atomic_load(&g_done), (unsigned long long)atomic_load(&g_fence));
    dm_session_events_end_gpu_lost();
    front_gpu_lost();
}
// DM_TEST_GPU_LOST=n (for testing): from the n-th submission on, imitate the revoked access without faulting the GPU: each submission's feedback reports it, in the shape the #1326
// logs show, and the GPU's signal of its fence is left out (its work still runs)
static int gpu_lost_test(void) {
    static int at = -2, n; if (at == -2) { const char *e = getenv("DM_TEST_GPU_LOST"); at = e ? atoi(e) : -1; }
    return at > 0 && ++n >= at;
}
static NSError *gpu_lost_test_error(void) {
    NSError *revoked = [NSError errorWithDomain:MTL4CommandQueueErrorDomain code:MTL4CommandQueueErrorAccessRevoked userInfo:@{NSLocalizedDescriptionKey: @"DM_TEST_GPU_LOST: Ignored (for causing prior/excessive GPU errors)",
                                                                                                                             NSUnderlyingErrorKey: [NSError errorWithDomain:@"IOGPUCommandQueueErrorDomain" code:4 userInfo:nil]}];
    return [NSError errorWithDomain:MTL4CommandQueueErrorDomain code:MTL4CommandQueueErrorTimeout userInfo:@{NSUnderlyingErrorKey: revoked, NSMultipleUnderlyingErrorsKey: @[revoked]}];
}

// Wait ledger (DM_NVN_WAITS=1): every place a thread of the host or the game waits on the CPU for the GPU or for the encode thread, counted per frame (calls, calls that blocked,
// the time they blocked) and logged every 300 frames with the frame's GPU idle. The game's own SyncWait is split by how far its fence is behind the newest one (0: the last submission)
enum { WS_SYNC, WS_SYNC_NEWEST, WS_SYNC_POLL, WS_ACQ, WS_FINISH, WS_ALLOC, WS_VIS, WS_MDI, WS_READTEX, WS_T2T, WS_DIAG, WS_SNAP, WS_UPZERO, WS_UPALLOC, WS_DRAIN, WS_UBC, WS_OLDQ, WS_N };
static const char *const ws_name[WS_N] = {"SyncWait (game, older fence)", "SyncWait (game, newest fence)", "SyncWait polls", "SyncWait on an acquire sync", "QueueFinish", "allocator", "occlusion ring",
    "indirect-count multi-draw", "texture readback", "texture copy t2t", "diagnostics", "snapshot ring", "upload batches", "upload slot", "encode thread drain", "uniform copy worker", "old-queue command buffer"};
static _Atomic uint64_t g_ws_n[WS_N], g_ws_blk[WS_N], g_ws_ns[WS_N];
static int ws_on(void) { static int v = -1; if (v < 0) { const char *e = getenv("DM_NVN_WAITS"); v = e && atoi(e) > 0; } return v; }
static inline uint64_t ws_t0(void) { return clock_gettime_nsec_np(CLOCK_UPTIME_RAW); }
static inline void ws_put(int site, uint64_t t0, int blocked) {
    atomic_fetch_add_explicit(&g_ws_n[site], 1, memory_order_relaxed);
    if (blocked) { atomic_fetch_add_explicit(&g_ws_blk[site], 1, memory_order_relaxed); atomic_fetch_add_explicit(&g_ws_ns[site], ws_t0() - t0, memory_order_relaxed); }
}
// For the game's waits: when each fence's command buffer ended on the GPU and when its feedback handler ran (CACurrentMediaTime), so a wait that blocked tells its wake-up delay
static struct { _Atomic uint64_t fence, wfence; double gpu_end, fb, wake; _Atomic int done; } g_fend[64];
static _Atomic uint64_t g_ws_wake_n, g_ws_wake_ns, g_ws_fb_ns;
static void ws_wake_pair(unsigned k) {   // both halves known: the wake-up delay after the GPU end, counted once
    if (atomic_load(&g_fend[k].fence) != atomic_load(&g_fend[k].wfence) || atomic_exchange(&g_fend[k].done, 1)) return;
    atomic_fetch_add(&g_ws_wake_n, 1); atomic_fetch_add(&g_ws_wake_ns, (uint64_t)(fmax(0, g_fend[k].wake - g_fend[k].gpu_end) * 1e9)); atomic_fetch_add(&g_ws_fb_ns, (uint64_t)(fmax(0, g_fend[k].fb - g_fend[k].gpu_end) * 1e9));
}
static void ws_wake(uint64_t fence) {   // a blocking SyncWait on this fence has woken
    unsigned k = fence % 64; g_fend[k].wake = CACurrentMediaTime(); atomic_store(&g_fend[k].wfence, fence); ws_wake_pair(k);
    static int once; if (!once++) { char nm[64] = ""; pthread_getname_np(pthread_self(), nm, sizeof nm); MLOG("[waits] first blocking SyncWait on the newest fence: thread '%s'", nm); }
}
static void ws_fb(uint64_t fence, double gpu_end) {   // the fence's feedback handler
    unsigned k = fence % 64; if (atomic_load(&g_fend[k].fence) != fence) { atomic_store(&g_fend[k].done, 0); g_fend[k].gpu_end = gpu_end; g_fend[k].fb = CACurrentMediaTime(); atomic_store(&g_fend[k].fence, fence); }
    ws_wake_pair(k);
}
static _Atomic uint64_t g_ws_post[5];
static void ws_report(uint64_t frame, uint64_t frames) {
    char line[2048]; size_t o = 0;
    { uint64_t e = atomic_exchange(&g_ws_post[1], 0), sp = atomic_exchange(&g_ws_post[2], 0), ts = atomic_exchange(&g_ws_post[3], 0), oc = atomic_exchange(&g_ws_post[4], 0);
      if (e + sp + ts + oc) o += snprintf(line + o, sizeof line - o, " CPU-side writes at GPU end: events %.2f, samples-passed reports %.2f, timestamp reports %.2f, other counter reports %.2f;", (double)e / frames, (double)sp / frames, (double)ts / frames, (double)oc / frames); }
    uint64_t wn = atomic_exchange(&g_ws_wake_n, 0), wns = atomic_exchange(&g_ws_wake_ns, 0), fns = atomic_exchange(&g_ws_fb_ns, 0);
    if (wn) o += snprintf(line + o, sizeof line - o, " newest-fence SyncWait wakes %.3f ms after the GPU end (feedback handler at %.3f ms);", wns / 1e6 / wn, fns / 1e6 / wn);
    for (int i = 0; i < WS_N; i++) { uint64_t n = atomic_exchange(&g_ws_n[i], 0), b = atomic_exchange(&g_ws_blk[i], 0), ns = atomic_exchange(&g_ws_ns[i], 0);
        if (n && o < sizeof line - 160) o += snprintf(line + o, sizeof line - o, " %s %.2f/frame (blocked %.2f, %.3f ms);", ws_name[i], (double)n / frames, (double)b / frames, ns / 1e6 / frames); }
    MLOG("[waits] up to frame %llu, per frame:%s", (unsigned long long)frame, o ? line : " none");
}
static _Atomic uint64_t g_sub_cmt;   // the last submission whose commit the encode thread has made (its fence; with no encode thread, the last committed: mtl_sub_commit)
static _Atomic int g_seg_inflight;   // main command buffers committed and not reported back yet (test drain)
static int cut_busy_limit(void);     // maximum in-flight commits for sub_cut (0 = unbounded, 1 = default GPU-idle, N = bounded depth)
static id<MTL4CounterHeap> g_ts_heap;   // tentative: defined with the segment timestamps below
static void gpu_tag_commit(DmCommitFB *fb, uint64_t t);
#include "nvn_rec.h"   // deferred encoding (DM_NVN_ENC_THREAD)
// Ends a Metal 4 command buffer, naming the residency sets first (see res_name). A recorded one (DM_NVN_ENC_THREAD) records its end, and the encode thread names them at RO_CB_END.
// Nothing else calls endCommandBuffer (dm/tools/tests/test_residency_naming.py)
static void cb_end_ex(id cb, id<MTLResidencySet> also, int use_global) {
    if (!g_rec_cb_singleton || cb != (id)g_rec_cb_singleton) {
        if (use_global) res_name(cb, also);
        else if (also) [cb useResidencySet:also];
    }
    [(id<MTL4CommandBuffer>)cb endCommandBuffer];
}
static void cb_end(id cb, id<MTLResidencySet> also) { cb_end_ex(cb, also, 1); }
// A classic command buffer on g_q, the sets named (nothing else calls commandBuffer on g_q: the same test)
static id<MTLCommandBuffer> cl_cb(void) { id<MTLCommandBuffer> cb = [g_q commandBuffer]; res_name(cb, nil); return cb; }
// Recycled texture memory (GitHub issues #1831, #1823). An engine that keeps its render targets in a GPU-only pool and moves or resizes them with its dynamic resolution names new
// storage or a new size every few frames, and each (pool, offset, description) gets a Metal texture of its own: Ocarina of Time's 305 MB target pool made 3,468 textures in about
// 1,000 frames of its village, 450-575 MB added to the residency set every 300 frames, while the storage takeover (nvn_owner.m's alias_take_over) let as many go. Metal does not lay a texture out
// as NVN does, so these targets cannot share the pool's memory as on the console: a heap that mirrors the pool corrupts the picture, as the game keeps live targets in the part of
// the full-size scene target its current resolution leaves unused (PR #1453). What can be kept is the memory of a texture the host has already let go. Each such texture is made in
// a placement heap of its own; when its texture is freed (after the submissions that used it completed, defer_drain), the heap waits here, still resident, for the next texture it fits.
// Every texture whose memory the host makes for the GPU alone draws from the same list: single-description targets in a GPU-only pool (rh_texture), the heaps of resolution families
// (image_texture), and same-pass feedback snapshots (fb_snap). A heap is made an eighth larger than its first texture, and a waiting heap serves a texture up to a third smaller
// than itself (the smallest that fits is taken), so a target that grows by a step of Metal's sizes (about 10% near 2 MB) fits the heap it freed the frame before: Mario Kart World's
// dynamic resolution moves its targets every frame (1480x832, 1544x868, 1548x868, 1488x836 and their halves and quarters), and with exact heaps taken only up to an eighth larger,
// family heaps freed for good and only COMPRESSIBLE targets recycled, its race made about 3,500 textures and heaps and added 5-6 GB to the residency set every 300 frames on an
// M6, with a residency commit for nearly every one; alternating that policy with this one in a run, 970 -> 272 commits and 1.8 -> 0.34 GB per 300 frames, replay CPU 6.94 -> 6.36 ms
// a frame (issue #1823). Only textures the GPU can render or write to are taken (block-compressed assets keep exact allocations of their own, without the headroom). The new
// texture is filled as a new allocation is (tex_init_fill or zeros; a family heap is zeroed through its largest description, a snapshot is copied into), so nothing it reads
// depends on the reuse; the memory was the old texture's only up to that texture's last use, which completed, as with memory Metal frees and hands out again, so no alias flush is
// added (resource_vis). Heaps idle for RH_IDLE_NS, and the oldest past
// RH_CAP bytes waiting, leave the residency set when a submission begins (rh_trim). DM_NVN_RT_RECYCLE=0 makes each texture its own allocation and each family heap exact and freed
// with its last texture, as before; ab alternates it with the DM_AB phases
enum { RH_CAP = 256u << 20, RH_CAP_SMALL = 64u << 20 }; static const uint64_t RH_IDLE_NS = 3000000000ull;
static uint64_t rh_cap_bytes(uint64_t working_set) { return small_working_set(working_set) ? RH_CAP_SMALL : RH_CAP; }
typedef struct { void *heap; uint64_t size, t; } rh_ent;   // heap: retained (CFBridgingRetain); t: when it began to wait
static os_unfair_lock g_rh_lk = OS_UNFAIR_LOCK_INIT; static rh_ent *g_rh; static unsigned g_rh_n, g_rh_cap; static uint64_t g_rh_bytes;
static _Atomic uint64_t g_rh_made, g_rh_reused, g_rh_trimmed;   // for the memory readout
static int sw_mode(const char *name, int dflt); static inline int sw_on(int m);
static int rh_mode(void) { static int m = -1; if (m < 0) m = sw_mode("DM_NVN_RT_RECYCLE", 1); return m; }
// A heap whose texture was freed waits for the next texture it fits (with the switch off it is freed). Runs where the texture's last reference goes (defer_drain: the submit thread or a
// completion handler)
static void rh_wait(id<MTLHeap> heap) {
    if (!heap) return;
    if (!sw_on(rh_mode())) { res_remove(heap); return; }
    rh_ent e = {(void *)CFBridgingRetain(heap), heap.size, clock_gettime_nsec_np(CLOCK_MONOTONIC)};
    os_unfair_lock_lock(&g_rh_lk);
    if (g_rh_n == g_rh_cap) { g_rh_cap = g_rh_cap ? 2 * g_rh_cap : 64; g_rh = realloc_or_die(g_rh, g_rh_cap * sizeof *g_rh, "the recycled texture heaps"); }
    g_rh[g_rh_n++] = e; g_rh_bytes += e.size;
    os_unfair_lock_unlock(&g_rh_lk);
}
@interface NvRecycledHeap : NSObject { @public id<MTLHeap> heap; _Atomic uint8_t aliased; } @end
@implementation NvRecycledHeap
- (void)dealloc { rh_wait(heap); }
@end
static _Atomic int g_ad_ext_dirty;   // set when a recycled heap is reused or paired with a second texture; consumed by ad_sync_ext on the replay thread
typedef struct { uint64_t serial, wh; } fam_pool_ser;
typedef struct { void *owner_id; const void *pool; int64_t off; uint32_t format; } comp_fam_ent;
static os_unfair_lock g_comp_fam_lk = OS_UNFAIR_LOCK_INIT;
static comp_fam_ent *g_comp_fams; static uint32_t g_comp_fams_n, g_comp_fams_cap;
static void comp_fam_add(void *owner_id, const void *pool, int64_t off, uint32_t format) {
    os_unfair_lock_lock(&g_comp_fam_lk);
    if (g_comp_fams_n == g_comp_fams_cap) {
        g_comp_fams_cap = g_comp_fams_cap ? g_comp_fams_cap * 2 : 16;
        g_comp_fams = realloc_or_die(g_comp_fams, g_comp_fams_cap * sizeof *g_comp_fams, "compressed image family list");
    }
    g_comp_fams[g_comp_fams_n++] = (comp_fam_ent){owner_id, pool, off, format};
    os_unfair_lock_unlock(&g_comp_fam_lk);
}
static void comp_fam_del(void *owner_id) {
    os_unfair_lock_lock(&g_comp_fam_lk);
    for (uint32_t i = 0; i < g_comp_fams_n; i++) {
        if (g_comp_fams[i].owner_id == owner_id) {
            g_comp_fams[i] = g_comp_fams[--g_comp_fams_n];
            break;
        }
    }
    os_unfair_lock_unlock(&g_comp_fam_lk);
}
@interface NvImageHeap : NSObject { @public id<MTLHeap> heap; _Atomic uint64_t valid_wh; uint8_t compressed; os_unfair_lock pool_lk; fam_pool_ser *pool_sers; uint32_t npool_sers, cappool_sers; } @end   // a resolution family's heap (image_texture)
@implementation NvImageHeap
- (void)dealloc { free(pool_sers); rh_wait(heap); if (compressed) { comp_fam_del((__bridge void *)self); atomic_fetch_sub(&g_image_heap_comp_n, 1); } atomic_fetch_sub(&g_image_heap_n, 1); }
@end
static char g_image_heap_owner_key, g_rh_owner_key;
static void args_dirty_all(void);
// Resolution-family lossless compression (image_texture): kept on by default with per-heap valid-geometry tracking so no size decodes another size's compressed blocks;
// DM_NVN_FAMILY_NOCOMPRESS=1 forces uncompressed allocations (for A/B testing or diagnostics)
static int fam_nocomp(void) {
    static int v = -1;
    if (v < 0) { const char *e = getenv("DM_NVN_FAMILY_NOCOMPRESS"); v = e && !strcmp(e, "1");
        if (v) MLOG("DM_NVN_FAMILY_NOCOMPRESS=1: resolution families are allocated uncompressed"); }
    return v;
}
static inline NvImageHeap *fam_owner(id<MTLTexture> t0, uint64_t *wh_out) {
    if (!t0 || !atomic_load_explicit(&g_image_heap_n, memory_order_relaxed)) return nil;
    id<MTLTexture> t = t0;
    while (t.parentTexture) t = t.parentTexture;
    NvImageHeap *o = objc_getAssociatedObject(t, &g_image_heap_owner_key);
    if (!o) return nil;
    if (wh_out) { uint32_t m = t.sampleCount == 4 ? 2u : 1u; *wh_out = ((uint64_t)((uint32_t)t.width * m) << 32) | ((uint32_t)t.height * m); }   // 4-sample storage pair aliases its 2W x 2H layout
    return o;
}
static inline int fam_is_valid(id<MTLTexture> t) {
    if (!t || !atomic_load_explicit(&g_image_heap_comp_n, memory_order_relaxed)) return 1;
    uint64_t wh = 0; NvImageHeap *o = fam_owner(t, &wh);
    return !o || !o->compressed || atomic_load_explicit(&o->valid_wh, memory_order_acquire) == wh;
}
// Leaf lock for g_treg_serial mutations (treg_unlink, mtl_reg_tex under g_rmu) and lock-free-of-g_rmu membership checks in fam_set_valid.
// Lock order: g_rmu → o->pool_lk → g_treg_ser_lk (never taken before g_rmu or o->pool_lk), so rp_end_at reached under g_rmu
// (tex_upgrade during pool_entry / encode_args_full) never re-enters g_rmu (issue #3404).
static os_unfair_lock g_treg_ser_lk = OS_UNFAIR_LOCK_INIT;
static int treg_serial_held(uint64_t serial);
// The serials the family's pool walks saw (pool_entry, img_pool_elem, pool_seen_scan; callers hold g_rmu), for a size switch to note (fam_set_valid). On a new serial, drop
// entries no pool ID registers any more (a re-registration of their ID unlinked them from g_treg_serial) before growing, so target re-initialization churn does not keep
// obsolete serials or flood own_note on size switches.
static void fam_track_pool_serial(__unsafe_unretained NvImageHeap *o, uint64_t serial, uint64_t wh) {
    if (!o || !serial) return;
    os_unfair_lock_lock(&o->pool_lk);
    for (uint32_t i = 0; i < o->npool_sers; i++) if (o->pool_sers[i].serial == serial) { o->pool_sers[i].wh = wh; os_unfair_lock_unlock(&o->pool_lk); return; }
    uint32_t n = 0;
    for (uint32_t i = 0; i < o->npool_sers; i++) if (treg_serial_held(o->pool_sers[i].serial)) o->pool_sers[n++] = o->pool_sers[i];
    o->npool_sers = n;
    if (o->npool_sers == o->cappool_sers) {
        o->cappool_sers = o->cappool_sers ? o->cappool_sers * 2 : 8;
        o->pool_sers = realloc_or_die(o->pool_sers, o->cappool_sers * sizeof *o->pool_sers, "resolution family pool serials");
    }
    o->pool_sers[o->npool_sers++] = (fam_pool_ser){serial, wh};
    os_unfair_lock_unlock(&o->pool_lk);
}
static void fam_set_valid(NvImageHeap *o, uint64_t wh) {
    if (!o || !o->compressed) return;
    uint64_t prev = atomic_load_explicit(&o->valid_wh, memory_order_acquire);
    if (prev == wh) return;
    atomic_store_explicit(&o->valid_wh, wh, memory_order_release);
    args_dirty_all();
    os_unfair_lock_lock(&o->pool_lk);
    if (!o->npool_sers) { os_unfair_lock_unlock(&o->pool_lk); return; }
    uint64_t stack_s[32], *sers = stack_s; uint32_t ns = 0, cap = 32;
    os_unfair_lock_lock(&g_treg_ser_lk);
    uint32_t keep = 0;
    for (uint32_t i = 0; i < o->npool_sers; i++) {
        uint64_t ser = o->pool_sers[i].serial;
        if (!treg_serial_held(ser)) continue;
        o->pool_sers[keep++] = o->pool_sers[i];
        uint64_t ewh = o->pool_sers[i].wh;
        if (ewh != prev && ewh != wh) continue;
        if (ns == cap) {
            cap *= 2;
            uint64_t *nb = sers == stack_s ? malloc(cap * sizeof *nb) : realloc(sers, cap * sizeof *nb);
            if (!nb) break;
            if (sers == stack_s) memcpy(nb, stack_s, ns * sizeof *nb);
            sers = nb;
        }
        sers[ns++] = ser;
    }
    o->npool_sers = keep;
    os_unfair_lock_unlock(&g_treg_ser_lk);
    os_unfair_lock_unlock(&o->pool_lk);
    for (uint32_t i = 0; i < ns; i++) own_note(sers[i]);
    if (sers != stack_s) free(sers);
}
static inline void fam_mark_valid(id<MTLTexture> t) {
    uint64_t wh = 0; NvImageHeap *o = fam_owner(t, &wh);
    if (o) fam_set_valid(o, wh);
}
// A waiting heap can cover a nearby dynamic-resolution size (up to 1.5x larger). For new heaps, cap the extra space so a single large target does not keep tens of MB resident for reuse;
// on < 6 GB working-set devices (8 GB iPads/iPhones/Macs), skip creation-time slack so hundreds of live heaps do not wire ~100+ MB of unused padding (issue #4212).
enum { RH_SLACK = 4u << 20 };
static uint64_t rh_new_heap_size(uint64_t size, int on, uint64_t working_set) {
    if (!on || small_working_set(working_set)) return size;
    return size + MIN(size / 8, (uint64_t)RH_SLACK);
}
static id<MTLHeap> rh_heap(uint64_t size, MTLStorageMode sm, MTLCPUCacheMode cm, MTLHazardTrackingMode hm, int *reused) {
    *reused = 0;
    if (!size) return nil;
    int on = sw_on(rh_mode());
    uint64_t top = size + size / 2;
    void *got = NULL;
    if (on) {
        os_unfair_lock_lock(&g_rh_lk);
        unsigned best = g_rh_n;
        for (unsigned i = 0; i < g_rh_n; i++) {
            if (g_rh[i].size < size || g_rh[i].size > top || (best < g_rh_n && g_rh[i].size >= g_rh[best].size)) continue;
            id<MTLHeap> h = (__bridge id<MTLHeap>)g_rh[i].heap;
            if (h.storageMode != sm || h.cpuCacheMode != cm) continue;   // (a placed texture takes its heap's hazard tracking: a placement heap reports untracked, a descriptor default)
            best = i;
        }
        if (best < g_rh_n) { got = g_rh[best].heap; g_rh_bytes -= g_rh[best].size; g_rh[best] = g_rh[--g_rh_n]; }
        os_unfair_lock_unlock(&g_rh_lk);
    }
    if (got) { *reused = 1; atomic_fetch_add(&g_rh_reused, 1); return CFBridgingRelease(got); }
    MTLHeapDescriptor *hd = [MTLHeapDescriptor new]; hd.type = MTLHeapTypePlacement; hd.size = rh_new_heap_size(size, on, g_dev ? g_dev.recommendedMaxWorkingSetSize : 0);
    hd.storageMode = sm; hd.cpuCacheMode = cm; hd.hazardTrackingMode = hm;
    id<MTLHeap> h = [g_dev newHeapWithDescriptor:hd];
    if (h && on) atomic_fetch_add(&g_rh_made, 1);
    return h;
}
// A texture of this descriptor in recycled memory, at the start of its heap. nil when the switch is off or the descriptor cannot be placed. A heap taken from the list that the texture
// does not go into waits again; a new one goes
static id<MTLTexture> rh_place(MTLTextureDescriptor *d) {
    if (!sw_on(rh_mode()) || d.storageMode != MTLStorageModePrivate || d.textureType == MTLTextureTypeTextureBuffer) return nil;
    MTLSizeAndAlign need = [g_dev heapTextureSizeAndAlignWithDescriptor:d];
    int reused = 0; id<MTLHeap> heap = rh_heap(need.size, d.storageMode, d.cpuCacheMode, d.hazardTrackingMode, &reused);
    id<MTLTexture> mt = heap ? [heap newTextureWithDescriptor:d offset:0] : nil;
    if (!mt) { if (heap && reused) rh_wait(heap); return nil; }
    NvRecycledHeap *owner = [NvRecycledHeap new]; owner->heap = heap;
    if (reused) atomic_store_explicit(&g_ad_ext_dirty, 1, memory_order_release);
    objc_setAssociatedObject(mt, &g_rh_owner_key, owner, OBJC_ASSOCIATION_RETAIN_NONATOMIC);
    return mt;
}
// A shared texture in a GPU-only pool (tex_mtl_) that the GPU can render or write to, in recycled memory: the CPU never writes its storage, and the new texture is filled from what
// the host holds of it (tex_init_fill) or zeroed, as a new allocation is. NVN asks no flag of a render target (Mario Kart World's resized targets include some without COMPRESSIBLE),
// so the test is the Metal usage the host gives it: a texture of a block-compressed format, which is an asset the game copied in, keeps an allocation of its own and so its exact size
static int rh_fits(const tex_t *t, MTLTextureUsage usage) {
    return t->pool && (t->pool->flags & NVN_MEMORY_POOL_FLAGS_CPU_NO_ACCESS) && (usage & (MTLTextureUsageRenderTarget | MTLTextureUsageShaderWrite))
        && !(t->d.flags & (NVN_TEXTURE_FLAGS_DISPLAY | NVN_TEXTURE_FLAGS_VIDEO_DECODE | NVN_TEXTURE_FLAGS_LINEAR | NVN_TEXTURE_FLAGS_SPARSE | NVN_TEXTURE_FLAGS_LINEAR_RENDER_TARGET));
}
static id<MTLTexture> rh_texture(const tex_t *t, MTLTextureDescriptor *d) { return rh_fits(t, d.usage) ? rh_place(d) : nil; }
// Shared render targets another one drew over (tu_pass; nvn_owner.m's own_alias_dead_locked says why they go). A texture of the sharing table that the GPU alone writes (rh_fits,
// tex_mtl_) and that a pool walk reads as the dummy until a pass writes it (COMPRESSIBLE, pool_unwritten_target) has a record here, keyed by its address, with two stamps in
// g_tu_now's clock: its last use and its last write by the GPU. Uses: a lookup outside a pool walk (tex_mtl_: attachments, copies, clears, bindings by texture object), a binding of
// one of its texture IDs (tex_fast_rid, tex_by_id; each render pass encodes its bindings again, so a texture read every frame is stamped every frame) and a read the shaders mark in
// a pool (folded by the pass). A pool walk resolves every ID of the pool, read or not, so it stamps nothing. Writes: attach, image bindings, copy and clear destinations, DLSS output
// (tu_wrote). The record goes at the pass after its texture left the sharing table; a texture made at a freed one's address resets it (tu_register). Under g_tu_lk, a leaf lock
typedef struct { own_use stamp; uint32_t pass; } tu_rec;
static os_unfair_lock g_tu_lk = OS_UNFAIR_LOCK_INIT; static nvn_hmap g_tu = {.klen = sizeof(uintptr_t)};
static uint32_t g_tu_now = 1, g_tu_pass_no;   // deciseconds since the first submission, plus 1 (a stamp of 0 is none), set when a submission begins; the passes so far
static int g_pool_walk;   // a pool walk is resolving its IDs (pool_gpu, under g_rmu): not uses
static int g_ipool_rw_walk;   // img_pool_gpu is materializing IDs for a writable/atomic bindless image pool: new resolution families start uncompressed
static nvn_hmap g_tu_gone = {.klen = 8};   // serials whose texture a pass released, until it is made again (the count of those made again) or the set is full. Under g_tu_lk
static uint64_t g_tu_remade;
static tu_rec *tu_find(id o) {   // o's record, or its parent's for a view. Caller holds g_tu_lk
    for (id x = o; x; x = [x respondsToSelector:@selector(parentTexture)] ? ((id<MTLTexture>)x).parentTexture : nil) {
        uintptr_t k = (uintptr_t)(__bridge void *)x; tu_rec *r = nvn_hm_get(&g_tu, &k); if (r) return r; }
    return NULL;
}
static void tu_stamp(id o, int wrote) {
    if (!o || !g_tu.n) return;   // (n read unlocked: a record made meanwhile is stamped at its next use)
    uint32_t now = g_tu_now;
    os_unfair_lock_lock(&g_tu_lk); tu_rec *r = tu_find(o); if (r) { r->stamp.use = now; if (wrote) r->stamp.wr = now; } os_unfair_lock_unlock(&g_tu_lk);
}
// Conservative per-texture GPU write-fence table (lock-free, fixed-size hashed max fence) so ReadTexels waits only
// for the submission that last wrote the texture (or its backing heap/buffer), instead of draining newer frames on g_q4.
enum { TEX_WF_N = 4096 };
static _Atomic uint64_t g_tex_wfence[TEX_WF_N];
static _Atomic uint64_t g_tex_wfence_rw_img;   // newest submission binding a writable/atomic bindless image pool
static inline size_t tex_wf_slot(const void *p) {
    uint64_t x = (uint64_t)(uintptr_t)p;
    x ^= x >> 33; x *= 0xff51afd7ed558ccdull; x ^= x >> 33;
    return (size_t)x & (TEX_WF_N - 1);
}
static inline void tex_wf_bump(_Atomic uint64_t *slot, uint64_t f) {
    uint64_t cur = atomic_load_explicit(slot, memory_order_relaxed);
    if (f > cur) atomic_store_explicit(slot, f, memory_order_release);
}
static id g_cb;
static void tex_wf_note_tex(__unsafe_unretained id<MTLTexture> mt) {
    if (!g_cb || !mt) return;
    while (mt.parentTexture) mt = mt.parentTexture;
    uint64_t f = atomic_load_explicit(&g_fence, memory_order_relaxed) + 1;
    tex_wf_bump(&g_tex_wfence[tex_wf_slot((__bridge const void *)mt)], f);
    id<MTLHeap> h = mt.heap;
    if (h) tex_wf_bump(&g_tex_wfence[tex_wf_slot((__bridge const void *)h)], f);
    id<MTLBuffer> b = mt.buffer;
    if (b) tex_wf_bump(&g_tex_wfence[tex_wf_slot((__bridge const void *)b)], f);
}
static void tex_wf_note_id(__unsafe_unretained id o) {
    if (!g_cb || !o || ![o conformsToProtocol:@protocol(MTLTexture)]) return;
    tex_wf_note_tex((id<MTLTexture>)o);
}
static void col_cc_inv_all(void);
static inline void tex_wf_note_rw_img(void) {
    col_cc_inv_all();
    if (!g_cb) return;
    uint64_t f = atomic_load_explicit(&g_fence, memory_order_relaxed) + 1;
    tex_wf_bump(&g_tex_wfence_rw_img, f);
}
static void tu_wrote(__unsafe_unretained id<MTLTexture> o) { tex_wf_note_tex(o); tu_stamp(o, 1); }
static void tu_register(id<MTLTexture> t, uint64_t serial, int unheld_only) {
    uintptr_t k = (uintptr_t)(__bridge void *)t;
    // The texture retains this owner for its lifetime. Only compare its identity while the sharing table holds the texture.
    const void *storage = (__bridge const void *)fam_owner(t, NULL);
    os_unfair_lock_lock(&g_tu_lk);
    tu_rec *r = nvn_hm_get(&g_tu, &k); if (!r) { r = malloc(sizeof *r); if (!r) MDIE("the render target use records"); nvn_hm_put(&g_tu, &k, r); }
    *r = (tu_rec){.stamp = {.use = g_tu_now, .shared_storage = storage, .unheld_only = (uint8_t)(unheld_only != 0)}, .pass = g_tu_pass_no};
    if (g_tu_gone.n && nvn_hm_del(&g_tu_gone, &serial)) g_tu_remade++;
    os_unfair_lock_unlock(&g_tu_lk);
}
static void tu_upgrade(id old_t, id new_t) {
    if (!old_t || !new_t || old_t == new_t || !g_tu.n) return;
    uintptr_t ok = (uintptr_t)(__bridge void *)old_t, nk = (uintptr_t)(__bridge void *)new_t;
    const void *storage = [new_t conformsToProtocol:@protocol(MTLTexture)] ? (__bridge const void *)fam_owner((id<MTLTexture>)new_t, NULL) : NULL;
    os_unfair_lock_lock(&g_tu_lk);
    tu_rec *old_r = nvn_hm_del(&g_tu, &ok);
    if (old_r) {
        old_r->stamp.shared_storage = storage;
        tu_rec *prev = nvn_hm_put(&g_tu, &nk, old_r);
        free(prev);
    }
    os_unfair_lock_unlock(&g_tu_lk);
}
// When a submission begins: heaps that waited RH_IDLE_NS, and the oldest past RH_CAP bytes, leave the residency set and are freed; all of them when memory is short (mem_trim). → bytes freed
static uint64_t rh_trim_n(int all, unsigned *n_out) {
    if (!g_rh_n) { if (n_out) *n_out = 0; return 0; }
    uint64_t now = clock_gettime_nsec_np(CLOCK_MONOTONIC), bytes = 0; unsigned n = 0;
    uint64_t cap = rh_cap_bytes(g_dev ? g_dev.recommendedMaxWorkingSetSize : 0);
    for (;;) {
        void *drop[64]; unsigned nd = 0;
        os_unfair_lock_lock(&g_rh_lk);
        while (g_rh_n && nd < 64) {
            unsigned old = 0; for (unsigned i = 1; i < g_rh_n; i++) if (g_rh[i].t < g_rh[old].t) old = i;
            if (!all && now - g_rh[old].t < RH_IDLE_NS && g_rh_bytes <= cap) break;
            drop[nd++] = g_rh[old].heap; bytes += g_rh[old].size; g_rh_bytes -= g_rh[old].size; g_rh[old] = g_rh[--g_rh_n];
        }
        int more = all && g_rh_n;
        os_unfair_lock_unlock(&g_rh_lk);
        for (unsigned i = 0; i < nd; i++) { id<MTLHeap> h = CFBridgingRelease(drop[i]); res_remove(h); }
        n += nd;
        if (!more || !nd) break;
    }
    if (n) atomic_fetch_add(&g_rh_trimmed, n);
    if (n_out) *n_out = n;
    return bytes;
}
static void rh_trim(void) { rh_trim_n(0, NULL); }
// The whole system's memory (host_statistics64), in MB: what the per-app headroom misses. An iPhone 17 ended the app for proc-thrashing in Ocarina of Time with 67 MB free and 5.56 GB of its
// 8 GB wired while os_proc_available_memory still read 2.7 GB (docs/reference/memory.md). file: file-backed pages in memory (the guest's files among them, DM_GUEST_FILE)
typedef struct { uint64_t total, free, wired, compressed, file, purgeable; int ok; } sys_mem_t;
static sys_mem_t sys_mem(void) {
    sys_mem_t m = {0}; vm_statistics64_data_t v; mach_msg_type_number_t n = HOST_VM_INFO64_COUNT; uint64_t total = 0; size_t tl = sizeof total;
    mach_port_t host = mach_host_self();
    if (!MACH_PORT_VALID(host)) return m;
    kern_return_t kr = host_statistics64(host, HOST_VM_INFO64, (host_info64_t)&v, &n);
    mach_port_deallocate(mach_task_self(), host);
    if (kr != KERN_SUCCESS) return m;
    sysctlbyname("hw.memsize", &total, &tl, NULL, 0);
    uint64_t pg = vm_kernel_page_size;
    // HOST_VM_INFO64 already includes speculative pages in free_count.
    m.total = total >> 20; m.free = (uint64_t)v.free_count * pg >> 20; m.wired = (uint64_t)v.wire_count * pg >> 20;
    m.compressed = (uint64_t)v.compressor_page_count * pg >> 20; m.file = (uint64_t)v.external_page_count * pg >> 20; m.purgeable = (uint64_t)v.purgeable_count * pg >> 20; m.ok = 1;
    return m;
}
// Memory pressure (DISPATCH_SOURCE_TYPE_MEMORYPRESSURE): the system says when its free memory runs low, warn then critical, before it ends processes. Each event is logged with the
// system's figures, and asks the submit thread for a trim at the next submission's start (mem_trim): what no frame needs any more goes, and nothing waits on the GPU there.
// On iOS warn and critical trim, on the Mac critical only (it can swap). DM_NVN_MEM_PRESSURE=0 logs only, 1 trims at warn, 2 at critical
static _Atomic int g_mp_want;   // the level a trim was asked at (1 warn, 2 critical), taken by mem_trim
static _Atomic int g_mp_cur;    // current OS memory pressure level (0 normal, 1 warn, 2 critical), for sustained pkg_sweep
static _Atomic uint64_t g_mp_n[3], g_mp_trims, g_mp_freed;   // events by level (0 back to normal), trims made, bytes they gave back
static _Atomic uint64_t g_sweep_n, g_sweep_bytes;   // idle uploaded textures freed without memory pressure (pkg_sweep)
static uint32_t g_sweep_last;   // g_tu_now of the last pkg_evict_idle scan (mem_trim or pkg_sweep)
static uint32_t g_budget_trim_last;   // g_tu_now of the last residency-budget-triggered mem_trim
static int g_budget_trim_lv;          // last res_budget_pressure level (2 warn, 3 critical) that triggered a budget trim
static int mp_act_level(void) {
    static int lv = -1;
    if (lv < 0) { const char *e = getenv("DM_NVN_MEM_PRESSURE"); lv = e && *e ? atoi(e) : (TARGET_OS_IPHONE ? 1 : 2); if (lv < 0 || lv > 2) lv = 2; }
    return lv;
}
static void mem_pressure_said(char *b, size_t n) {
    snprintf(b, n, "memory pressure events warn %llu, critical %llu, back to normal %llu; trims %llu, %llu MB given back; idle uploaded textures freed without pressure %llu, %llu MB",
             (unsigned long long)atomic_load(&g_mp_n[1]), (unsigned long long)atomic_load(&g_mp_n[2]), (unsigned long long)atomic_load(&g_mp_n[0]),
             (unsigned long long)atomic_load(&g_mp_trims), (unsigned long long)(atomic_load(&g_mp_freed) >> 20),
             (unsigned long long)atomic_load(&g_sweep_n), (unsigned long long)(atomic_load(&g_sweep_bytes) >> 20));
}
static void mem_pressure_event(int lv) {   // lv: 0 normal, 1 warn, 2 critical (the source's handler; a test calls it directly)
    atomic_fetch_add(&g_mp_n[lv], 1);
    atomic_store_explicit(&g_mp_cur, lv, memory_order_relaxed);
    sys_mem_t m = sys_mem(); char room[32] = "none";
#if TARGET_OS_IPHONE
    snprintf(room, sizeof room, "%llu MB", (unsigned long long)(os_proc_available_memory() >> 20));
#endif
    char snap_s[40]; snap_res_note(snap_s, sizeof snap_s);
    int act = lv && mp_act_level() && lv >= mp_act_level();
    MLOG("[mem] memory pressure %s: system free %llu MB, wired %llu MB, compressed %llu MB, file-backed %llu MB; residency set %llu MB%s; headroom %s; %s", lv == 2 ? "critical" : lv ? "warn" : "back to normal",
         (unsigned long long)m.free, (unsigned long long)m.wired, (unsigned long long)m.compressed, (unsigned long long)m.file, (unsigned long long)(res_alloc_bytes_without_snapshots() >> 20), snap_s, room,
         act ? "trimming at the next submission" : lv ? "no trim at this level here" : "");
    if (act) { int cur = atomic_load(&g_mp_want); while (lv > cur && !atomic_compare_exchange_weak(&g_mp_want, &cur, lv)) {} }
}
static void mem_pressure_start(void) {
    static dispatch_source_t src;
    src = dispatch_source_create(DISPATCH_SOURCE_TYPE_MEMORYPRESSURE, 0, DISPATCH_MEMORYPRESSURE_NORMAL | DISPATCH_MEMORYPRESSURE_WARN | DISPATCH_MEMORYPRESSURE_CRITICAL,
                                 dispatch_get_global_queue(QOS_CLASS_UTILITY, 0));
    if (!src) { MLOG("[RED] memory pressure: no dispatch source; memory is not trimmed on pressure"); return; }
    dispatch_source_set_event_handler(src, ^{ @autoreleasepool {
        unsigned long d = dispatch_source_get_data(src);
        mem_pressure_event(d & DISPATCH_MEMORYPRESSURE_CRITICAL ? 2 : d & DISPATCH_MEMORYPRESSURE_WARN ? 1 : 0);
    } });
    dispatch_resume(src);
}
// The R32 storage under a 32-bit colour texture that takes image atomics (tex_upgrade): resident as long as the colour view over it lives, which is what the game's names hold
@interface NvAtomicRaw : NSObject { @public id<MTLTexture> raw; } @end
@implementation NvAtomicRaw
- (void)dealloc { res_remove(raw); }
@end
static char g_atomic_raw_key;
static inline void res_use_note(id o, const char *what) { res_use_note_at(o, g_fence + 1, what); }
static inline void res_check(id r, const char *what, int reg) { res_check_at(r, g_fence + 1, what, reg); }
// What the residency set holds: totals by kind and the largest objects. At the first GPU out-of-memory error (the error names none of them), on rate-limited memory pressure trims, and for DM_CTL "restop" (hle_hid.c). The set holds
// the game's pools (shared buffers over guest memory), textures, heaps and staging alike
static void res_top(const char *why) { @autoreleasepool {
    enum { N = 24 }; id<MTLAllocation> top[N] = {nil}; uint64_t total = 0, n = 0, kind[4] = {0}, count[4] = {0};
    os_unfair_lock_lock(&g_res_mu);
    NSArray<id<MTLAllocation>> *objs = g_res_objects.allObjects;
    NSArray<id<MTLAllocation>> *tobjs = g_tmp_res_objects.allObjects;
    os_unfair_lock_unlock(&g_res_mu);
    if (tobjs.count) objs = objs ? [objs arrayByAddingObjectsFromArray:tobjs] : tobjs;
    for (id<MTLAllocation> o in objs) { uint64_t z = res_bytes(o); total += z; n++;
        int k = [(id)o conformsToProtocol:@protocol(MTLTexture)] ? 0 : [(id)o conformsToProtocol:@protocol(MTLHeap)] ? 1 : ((id<MTLBuffer>)o).storageMode == MTLStorageModeShared ? 2 : 3;
        kind[k] += z; count[k]++;
        for (int q = 0; q < N; q++) if (!top[q] || z > res_bytes(top[q])) { for (int j = N - 1; j > q; j--) top[j] = top[j - 1]; top[q] = o; break; } }
    MLOG("%s: the residency set holds %llu objects, %llu MB (Metal's recommended working set %llu MB, GPU allocated %llu MB): textures %llu, %llu MB; heaps %llu, %llu MB; shared buffers %llu, %llu MB; private buffers %llu, %llu MB; the largest:", why,
         (unsigned long long)n, (unsigned long long)(total >> 20), (unsigned long long)(g_dev.recommendedMaxWorkingSetSize >> 20), (unsigned long long)(g_dev.currentAllocatedSize >> 20),
         (unsigned long long)count[0], (unsigned long long)(kind[0] >> 20), (unsigned long long)count[1], (unsigned long long)(kind[1] >> 20), (unsigned long long)count[2], (unsigned long long)(kind[2] >> 20), (unsigned long long)count[3], (unsigned long long)(kind[3] >> 20));
    for (int k = 0; k < N && top[k]; k++) { id o = top[k];
        if ([o conformsToProtocol:@protocol(MTLTexture)]) { id<MTLTexture> t = o; MLOG("  texture %lux%lux%lu format %lu levels %lu%s: %llu MB", (unsigned long)t.width, (unsigned long)t.height, (unsigned long)MAX(t.depth, t.arrayLength), (unsigned long)t.pixelFormat, (unsigned long)t.mipmapLevelCount, t.isSparse ? " (sparse)" : "", (unsigned long long)(res_bytes(t) >> 20)); }
        else if ([o conformsToProtocol:@protocol(MTLHeap)]) MLOG("  heap: %llu MB", (unsigned long long)(((id<MTLHeap>)o).size >> 20));
        else { id<MTLBuffer> b = o; int sh = b.storageMode == MTLStorageModeShared; char pn[160] = ""; if (sh) pool_res_note(b, pn, sizeof pn);
            MLOG("  buffer %p+%#lx (%s): %llu MB%s", sh ? b.contents : NULL, (unsigned long)b.length, sh ? "shared" : "private", (unsigned long long)(b.allocatedSize >> 20), pn); } }
} }
void mem_census(const char *why);
void dm_gfx_restop(void) { res_top("DM_CTL restop"); mem_census("DM_CTL restop"); }
void dm_gfx_memtrim(void) { int cur = atomic_load(&g_mp_want); while (cur < 1 && !atomic_compare_exchange_weak(&g_mp_want, &cur, 1)) {} MLOG("DM_CTL memtrim: a memory pressure trim at the next submission's start"); }
// Going on helps nobody once command buffers keep failing: no frame reaches the window, and each attempt asks the driver to wire more. A host left running like that on a 16 GB Mac took the whole
// system down, hung for hours and then a kernel panic in IOGPUGroupMemory at 14.7 GB wired. So 32 failures within a minute end the game
static void res_top_once(NSError *err) {
    if (!err || !strstr(err.description.UTF8String, "OutOfMemory")) return;
    static _Atomic int done, fails; static _Atomic uint64_t since;
    if (!atomic_exchange(&done, 1)) { res_top("[RED] GPU out of memory"); mem_census("[RED] GPU out of memory"); }
    uint64_t now = clock_gettime_nsec_np(CLOCK_MONOTONIC);
    if (now - atomic_load(&since) > 60000000000ull) { atomic_store(&since, now); atomic_store(&fails, 0); }
    if (atomic_fetch_add(&fails, 1) >= 32) MDIE("the GPU is out of memory: 32 command buffers failed within a minute (GPU allocated %llu MB, recommended working set %llu MB)", (unsigned long long)(g_dev.currentAllocatedSize >> 20), (unsigned long long)(g_dev.recommendedMaxWorkingSetSize >> 20));
}
static int on_sub_thread(void);
static id<MTL4CommandBuffer> g_up_cb;
// Replay retirement fence policy (registered with Layer 1 nvn_owner.m via defer_set_fence_fn):
// outside an open submission on the submit thread (with no upload batch open), retired objects were last referenced at most by g_fence, not g_fence + 1.
static uint64_t mtl_defer_fence(void) {
    if (!g_cb && !g_up_cb && on_sub_thread() &&
        !atomic_load_explicit(&g_sub_open, memory_order_acquire))
        return atomic_load_explicit(&g_fence, memory_order_acquire);
    return atomic_load_explicit(&g_fence, memory_order_acquire) + 1;
}

// Memory pools, big-pool chunks, and zero-copy buffer lookup live in nvn_mem.m (Layer 1).
// Shader key lists (bf_want / shader_missing) and c1 constant banks live in nvn_shader.m (Layer 2).
static void as_drop_pool(const void *pool);   // caller holds g_mu, shared with AS registration

// One-time startup probe of hardware float32 -> 16-bit float render-target conversion (called from mtl_init_once, using the precompiled clear library):
// writes four floats into a 1x1 RGBA16Float target and reads back the stored halves:
//   x = 1 + 3/4 half-ulp (0x3f801800)        -> RTZ 0x3c00, RTNE 0x3c01 (normal midpoint)
//   y = 2^-14 - 2^-26    (0x387ff000)        -> RTZ 0x03ff, RTNE 0x0400 (subnormal / normal boundary)
//   z = 0.75 * 2^-24     (0x33400000)        -> RTZ 0x0000, RTNE 0x0001 (below smallest half subnormal)
//   w = 70000.0f         (0x4788b800)        -> RTZ 0x7bff, RTNE 0x7c00 (finite overflow clamped to 65504)
// If all four match NVIDIA's RTZ rule (as measured on macOS M4 Pro / M5 Pro), rop_class() leaves 16-bit float targets at 0 so dm_rop_fc stays 0 for them.
// Otherwise (as on iPad Pro M4 / iPhone 17 Pro Max, which round to nearest even), DMSH_ROUND_F16 truncates in dm_rop. Conservative default (0 -> needs shader guard) on probe failure.
static void rop_f16_probe(void) {
    @autoreleasepool {
        NSError *e = nil;
        id<MTLLibrary> lib = host_lib("clear", &e);
        if (!lib) return;
        MTLRenderPipelineDescriptor *d = [MTLRenderPipelineDescriptor new];
        d.vertexFunction = [lib newFunctionWithName:@"clr_vs"];
        d.fragmentFunction = [lib newFunctionWithName:@"clr_fs_0_float"];
        d.colorAttachments[0].pixelFormat = MTLPixelFormatRGBA16Float;
        id<MTLRenderPipelineState> ps = dev_rps(d, &e);
        if (!ps) return;
        MTLTextureDescriptor *td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA16Float width:1 height:1 mipmapped:NO];
        td.usage = MTLTextureUsageRenderTarget; td.storageMode = MTLStorageModeShared;
        id<MTLTexture> rt = [g_dev newTextureWithDescriptor:td];
        id<MTLCommandBuffer> cb = cl_cb();
        if (!rt || !cb) return;
        MTLRenderPassDescriptor *rp = [MTLRenderPassDescriptor new];
        rp.colorAttachments[0].texture = rt; rp.colorAttachments[0].loadAction = MTLLoadActionClear; rp.colorAttachments[0].storeAction = MTLStoreActionStore;
        id<MTLRenderCommandEncoder> enc = [cb renderCommandEncoderWithDescriptor:rp];
        static const float z = 0.0f;
        static const uint32_t bits[4] = {0x3f801800u, 0x387ff000u, 0x33400000u, 0x4788b800u};
        [enc setRenderPipelineState:ps];
        [enc setVertexBytes:&z length:sizeof z atIndex:0];
        [enc setFragmentBytes:bits length:sizeof bits atIndex:0];
        [enc drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:3];
        [enc endEncoding];
        [cb commit]; [cb waitUntilCompleted];
        if (cb.status != MTLCommandBufferStatusCompleted) return;
        uint16_t h[4] = {0};
        [rt getBytes:h bytesPerRow:8 fromRegion:MTLRegionMake2D(0, 0, 1, 1) mipmapLevel:0];
        g_rop_f16_hw_rtz = (h[0] == 0x3c00u && h[1] == 0x03ffu && h[2] == 0x0000u && h[3] == 0x7bffu);
        MLOG("f16 ROP probe: hardware converts float32 -> RGBA16F %s (got %#x %#x %#x %#x)",
             g_rop_f16_hw_rtz ? "toward zero (shader guard skipped)" : "not toward zero (DMSH_ROUND_F16 enabled)", h[0], h[1], h[2], h[3]);
    }
}

static void pool_fallback_init(void);
static void mtl_init_once(void) {
    defer_set_fence_fn(mtl_defer_fence);
    defer_set_post_drain_fn(gsb_tmp_drain);
    nvn_present_init_env();
    int has_m4 = nvn_device_init_core();
    mem_pressure_start();
    if (!has_m4) {
        g_ev = [g_dev newSharedEvent];
        if (!g_keep) g_keep = [NSMutableArray array];
        return;
    }
    { void crash_set_wait_dump(void (*fn)(void)); void mtl_wait_state_dump(void); crash_set_wait_dump(mtl_wait_state_dump); }
    g_alloc_n = 3;
    for (int i = 0; i < 3; i++) {
        MTL4CommandAllocatorDescriptor *ad = [MTL4CommandAllocatorDescriptor new];
        ad.label = [NSString stringWithFormat:@"nvn-mtl allocator %d", i];
        NSError *ae = nil;
        g_alloc4[i] = [g_dev newCommandAllocatorWithDescriptor:ad error:&ae];
        if (!g_alloc4[i]) MDIE("failed to create MTL4CommandAllocator[%d]: %s", i, ae.localizedDescription.UTF8String);
        g_up_alloc4[i] = [g_dev newCommandAllocatorWithDescriptor:ad error:&ae];
        if (!g_up_alloc4[i]) MDIE("failed to create upload MTL4CommandAllocator[%d]: %s", i, ae.localizedDescription.UTF8String);
    }
    nvn_present_init_m4();
    MTL4ArgumentTableDescriptor *atd = [MTL4ArgumentTableDescriptor new];
    atd.maxBufferBindCount = 31; atd.maxTextureBindCount = 1;
    NSError *ate = nil;
    atd.supportAttributeStrides = YES;
    g_vt = rec_table([g_dev newArgumentTableWithDescriptor:atd error:&ate]); if (!g_vt) MDIE("failed to create the vertex argument table: %s", ate.localizedDescription.UTF8String);
    atd.supportAttributeStrides = NO;
    g_vt_valid = 0; g_vt_stride_valid = 0; g_ft_valid = 0; g_vbuf_dirty = 0xffffu;
    g_ft = rec_table([g_dev newArgumentTableWithDescriptor:atd error:&ate]); if (!g_ft) MDIE("failed to create the fragment argument table: %s", ate.localizedDescription.UTF8String);
    g_ct = rec_table([g_dev newArgumentTableWithDescriptor:atd error:&ate]); if (!g_ct) MDIE("failed to create the compute argument table: %s", ate.localizedDescription.UTF8String);
    g_ot = rec_table([g_dev newArgumentTableWithDescriptor:atd error:&ate]); if (!g_ot) MDIE("failed to create the object argument table: %s", ate.localizedDescription.UTF8String);
    g_up_ct = [g_dev newArgumentTableWithDescriptor:atd error:&ate]; if (!g_up_ct) MDIE("failed to create the upload compute argument table: %s", ate.localizedDescription.UTF8String);

    g_ev = [g_dev newSharedEvent];
    g_rx_ev = [g_dev newSharedEvent];
    if (!g_keep) g_keep = [NSMutableArray array];
    g_nvn_deswz_gpu = nvn_deswz_gpu_init(g_dev) == 0;
    dm_res_report_register(mtl_res_counts);
    if (!g_nvn_deswz_gpu) MLOG("[RED] GPU deswizzle init failed; swizzled textures fall back to the CPU");
    MLOG("Metal device %s", g_dev.name.UTF8String);
    rop_f16_probe();
    gpu_keep_init();
    pool_fallback_init();
}

void mtl_init(void) {
    // Pool registration and the shutdown drain can arrive together on a cold device.
    // Returning a device alone is insufficient: the callers also need the queues and residency sets.
    static dispatch_once_t once;
    dispatch_once(&once, ^{ mtl_init_once(); });
}

static _Atomic uint64_t g_reg_gen = 1;   // Change generation of memory pool / texture / sampler registration: one of the invalidation conditions for argument buffer reuse
// Submission-scoped registration/retirement floors set by nq_worker across one NQ_COMMANDS replay (0 outside nq_worker): registrations and texture
// finalizations that happen after submission for future frames cannot invalidate draws or deferred-released views of commands already submitted,
// so pool tables, argument blocks, and feedback/lookahead caches stay valid within the submission instead of re-forking on every concurrent streaming churn.
static uint64_t g_sub_reg_gen;
static uint64_t g_sub_ser_gen;
static uint64_t g_sub_fbc_gen;
uint64_t mtl_reg_gen_now(void) { return atomic_load_explicit(&g_reg_gen, memory_order_acquire); }
void mtl_sub_set_reg_gen(uint64_t rg) { g_sub_reg_gen = rg; }
uint64_t mtl_ser_gen_now(void) { return atomic_load_explicit(&g_ser_gen, memory_order_acquire); }
void mtl_sub_set_ser_gen(uint64_t sg) { g_sub_ser_gen = sg; }
void mtl_sub_set_fbc_gen(uint64_t fg) { g_sub_fbc_gen = fg; }
// The changes behind g_reg_gen, by generation: a texture or sampler registration (under g_rmu) records the generation it made and its ID, so a pool table (pool_gpu) built at an earlier
// generation can take just those IDs again. One the ring has overwritten makes the table be built whole. A memory pool added or removed (mtl_pool_add / mtl_pool_del) records REG_POOL
// and no ID: it changes no registration, only which storage exists, so a table takes again only the IDs it found without storage. The IDs of a pool that Finalize removes are marked
// gone first (treg_gone), each with a note of its own. Ocarina of Time registers something between most of its draws, and its streamed textures map and unmap virtual pool runs
// (vrun_set) dozens of times a second: each of those walked its 33,025-entry texture table again. Pool changes come from threads that do not hold g_rmu, so a note is a sequence
// lock: its writer clears the generation, writes what changed and stores the generation last (release); a reader takes it only if the generation is the one asked for both before
// and after it reads what changed, so a note the ring overwrites meanwhile reads as overwritten
enum { REG_LOG = 32768, REG_POOL = 2 };
typedef struct { _Atomic uint64_t gen, what; } reg_note;   // what: the ID in the low 32 bits, above them 0 a texture ID, 1 a sampler ID, REG_POOL a memory pool added or removed (no ID)
static reg_note g_reg_log[REG_LOG];
static void reg_bump(int id_, int samp) {
    uint64_t g = atomic_fetch_add(&g_reg_gen, 1) + 1; reg_note *n = &g_reg_log[g % REG_LOG];
    atomic_store_explicit(&n->gen, 0, memory_order_relaxed); atomic_thread_fence(memory_order_release);
    atomic_store_explicit(&n->what, (uint64_t)(uint32_t)id_ | (uint64_t)samp << 32, memory_order_relaxed);
    atomic_store_explicit(&n->gen, g, memory_order_release);
}
static int reg_read(uint64_t g, int *id_, int *samp) {   // → 0 when note g is not in the ring (not written yet, or overwritten)
    reg_note *n = &g_reg_log[g % REG_LOG];
    if (atomic_load_explicit(&n->gen, memory_order_acquire) != g) return 0;
    uint64_t w = atomic_load_explicit(&n->what, memory_order_relaxed);
    atomic_thread_fence(memory_order_acquire);
    if (atomic_load_explicit(&n->gen, memory_order_relaxed) != g) return 0;
    *id_ = (int)(uint32_t)w; *samp = (int)(w >> 32); return 1;
}
static int big_can_drain_now(void);
static void big_promote(const void *mem, const char *why);
static void vspan_drain_ex(uintptr_t lo, uintptr_t hi, int allow_gpu_wait);
static void vspan_drain(uintptr_t lo, uintptr_t hi);
static void vspan_drain_lookup(uintptr_t lo, uintptr_t hi);
static void vspan_drain_sub_begin(void);
static void big_retired_chunks_flush(void);
static void big_retired_chunks_flush_ex(int gpu_drained);
static uint64_t g_gmem_gen;
static void mtl_mem_reg_pool_bump(void) { reg_bump(-1, REG_POOL); }
static uint64_t mtl_sub_serial(void);
static uint64_t mtl_tex_sub_serial(void);
static int on_sub_thread(void);
static int mtl_tex_in_pool_walk(void);
static uint32_t mtl_tex_tu_now(void);
static void vc_set_free(void *p);
static MTLTextureDescriptor *tex_desc(const tex_t *t, int packaged);
static int img_pool_writable_format(MTLPixelFormat pf, int target);
static int tex_cpu_wait(const tex_t *t);
void mtl_gpu_write_wait_tex(const tex_t *t);
static int mtl_pkg_edge_gpu_busy(const tex_t *t, uint64_t lo, uint64_t hi);
static int alias_shared(const tex_t *t);
static int mtl_linear_fit_exact(const tex_t *t);
static void up_begin(void);
static void mtl_up_flush_if_idle(void);
static void mtl_up_blit_at(id<MTLBuffer> src, size_t off, size_t row, size_t image, MTLSize size,
                           id<MTLTexture> dst, NSUInteger slice, NSUInteger level, MTLOrigin origin, int bar);
static void mtl_up_keep_obj(id obj, int is_view);
static void mtl_up_track_tex(id<MTLTexture> tex, uint64_t bytes, uint64_t ns);
static int mtl_up_lost_take(id tex);
static uint64_t mtl_up_lost_gen(void);
static id<MTLTexture> pkg_upload(const tex_t *t, uint64_t *stamp, id<MTLTexture> reuse,
                                 MTLTextureUsage keep, id<MTLTexture> prev, const void *span,
                                 uint64_t since, unsigned *taken);
static void mtl_wt_post_upload(const tex_t *t, id<MTLTexture> mt);
int mtl_sw_mode(const char *name, int dflt);
int mtl_sw_on(int mode);
static uint64_t mtl_pso_mp_count(int level);
static int vin_on(NvShader *vs, const pso_key *k, int tf);
static int vin_ct(const nvn_refl *rf, int v, int f, int on);
static int vconv_wanted(const nvn_refl *rf, int v, const pso_key *k, int on);
static int pull_conversion(NvShader *vs, const pso_key *k);
static int pool_mark_skip_mode(void);
static int bc_sw_mode(void);
static void mtl_pso_bc_stats(uint64_t *draws, uint64_t *skipped_fs);
static int passdump(void);
static void mtl_pso_passdump_log(const char *msg);
static id<MTLRenderPipelineState> mtk_build(const pso_key *k, NvShader *ts, NvShader *ms, NvShader *fs, NSError **error, int *archived);
static MTL4MeshRenderPipelineDescriptor *mtk_desc4(MTLRenderPipelineDescriptor *d, NvShader *ts, NvShader *ms, id<MTLFunction> ff, uint64_t off);
static id<MTLFunction> mtk_nop_fragment(void);
static void rec_queue_block(void (^blk)(void));
static id<MTLCommandBuffer> mtl_pres_q_cb(void);
static void mtl_pres_cb_end(id cb, id<MTLResidencySet> also);
static void mtl_pres_q4_commit_slow(uint64_t elapsed, const char *where);
static void mtl_pres_at_addr(id t, uint64_t gpu, NSUInteger i, const char *where, int aside);
static void mtl_pres_mfx_order(id<MTL4CommandBuffer> cb, id<MTLTexture> src, MTLOrigin o, MTLSize z, id<MTLTexture> dst);
static int mtl_pres_gpu_lost(void);
static void mtl_pres_finish_gpu(void);
static uint64_t mtl_pres_cur_frame(void);
static int mtl_pres_gpu_frame_end(uint64_t frame, double cb, double *end_out);
static int mtl_pres_rx_inflight(void);
static int mtl_pres_origin_ll(void);
static void mtl_pres_bootprof_log(uint64_t present_n);
static void mtl_pres_ws_snap_put(uint64_t t0, int blocked);
static void mtl_pres_sub_commit_wait(uint64_t fence);
static void mtl_pres_rec_note_wait(_Atomic uint64_t *slot, uint64_t target);
static int mtl_pres_snap_rec_commit(id<MTL4CommandBuffer> cb, MTL4CommitOptions *o, id<MTLSharedEvent> snap_ev, uint64_t v, _Atomic uint64_t *cmt, id<MTLSharedEvent> pres_ev, uint64_t pt);
static id<MTLTexture> mtl_pres_resolve_tex(const tex_t *t, uint64_t ev_val, uint64_t *sub_fence_out);
static void mtl_pres_passdump(uint64_t src_ser, uint64_t snap_ser);
static __attribute__((constructor)) void mtl_mem_hooks_register(void) {
    static const nvn_mem_hooks hooks = {
        .init = mtl_init,
        .wait = mtl_wait,
        .as_drop_pool = as_drop_pool,
        .reg_pool_bump = mtl_mem_reg_pool_bump,
        .big_can_drain = big_can_drain_now,
        .big_promote = big_promote,
        .vspan_drain = vspan_drain_lookup,
    };
    nvn_mem_set_runtime_hooks(&hooks);
    static const nvn_shader_hooks sh_hooks = {
        .warm_start = warm_start,
        .has_pso4_compiler = pso4_compiler,
        .dev_fn = dev_fn,
        .compile_source = dev_lib_opts,
        .host_lib = host_lib,
    };
    nvn_shader_set_runtime_hooks(&sh_hooks);
    static const nvn_tex_hooks tex_hooks = {
        .sub_serial = mtl_tex_sub_serial,
        .on_sub_thread = on_sub_thread,
        .in_pool_walk = mtl_tex_in_pool_walk,
        .tu_now = mtl_tex_tu_now,
        .vc_set_free = vc_set_free,
        .tex_desc = tex_desc,
        .img_pool_writable_format = img_pool_writable_format,
        .tex_cpu_wait = tex_cpu_wait,
        .gpu_write_pending_range = mtl_gpu_write_pending_range,
        .gpu_write_wait_tex = mtl_gpu_write_wait_tex,
        .pkg_edge_gpu_busy = mtl_pkg_edge_gpu_busy,
        .alias_shared = alias_shared,
        .linear_fit_exact = mtl_linear_fit_exact,
        .up_begin = up_begin,
        .up_flush_if_idle = mtl_up_flush_if_idle,
        .up_blit_at = mtl_up_blit_at,
        .up_keep_obj = mtl_up_keep_obj,
        .up_track_tex = mtl_up_track_tex,
        .up_lost_take = mtl_up_lost_take,
        .up_lost_gen = mtl_up_lost_gen,
        .pkg_upload = pkg_upload,
        .wt_post_upload = mtl_wt_post_upload,
        .queue_block = rec_queue_block,
    };
    nvn_tex_set_runtime_hooks(&tex_hooks);
    static const nvn_pso_hooks pso_hooks = {
        .sw_mode = mtl_sw_mode,
        .sw_on = mtl_sw_on,
        .sub_serial = mtl_sub_serial,
        .mp_count = mtl_pso_mp_count,
        .vin_on = vin_on,
        .vin_ct = vin_ct,
        .vconv_wanted = vconv_wanted,
        .pull_conversion = pull_conversion,
        .pool_mark_skip_mode = pool_mark_skip_mode,
        .bc_sw_mode = bc_sw_mode,
        .bc_stats = mtl_pso_bc_stats,
        .gpu_keep_quit = gpu_keep_quit,
        .passdump_on = passdump,
        .passdump_log = mtl_pso_passdump_log,
        .init = mtl_init,
        .has_window = mtl_has_window,
        .mtk_build = mtk_build,
        .mtk_desc4 = mtk_desc4,
        .mtk_nop_fragment = mtk_nop_fragment,
    };
    nvn_pso_set_runtime_hooks(&pso_hooks);
    static const nvn_present_hooks present_hooks = {
        .sw_mode = mtl_sw_mode,
        .sw_on = mtl_sw_on,
        .q_cb = mtl_pres_q_cb,
        .cb_end = mtl_pres_cb_end,
        .q4_commit_slow = mtl_pres_q4_commit_slow,
        .at_addr = mtl_pres_at_addr,
        .mfx_order = mtl_pres_mfx_order,
        .gpu_lost = mtl_pres_gpu_lost,
        .gpu_lost_check = gpu_lost_check,
        .finish_gpu = mtl_pres_finish_gpu,
        .cur_frame = mtl_pres_cur_frame,
        .gpu_ms = mtl_gpu_ms,
        .gpu_frame_end = mtl_pres_gpu_frame_end,
        .rx_inflight = mtl_pres_rx_inflight,
        .origin_ll = mtl_pres_origin_ll,
        .bootprof_log = mtl_pres_bootprof_log,
        .ws_on = ws_on,
        .ws_snap_put = mtl_pres_ws_snap_put,
        .ws_report = ws_report,
        .sub_commit_wait = mtl_pres_sub_commit_wait,
        .rec_note_wait = mtl_pres_rec_note_wait,
        .snap_rec_commit = mtl_pres_snap_rec_commit,
        .resolve_present_tex = mtl_pres_resolve_tex,
        .passdump_present = mtl_pres_passdump,
    };
    nvn_present_set_runtime_hooks(&present_hooks);
}

// ---------- Submission ----------
// For visibility (kind 3), vis holds the slot list, or v = 1 marks a single buffer in vis and slot index in type. seg records the segment at encoding (sub_cut).
typedef struct { int kind; volatile uint32_t *val; uint32_t mode, v; uint64_t addr; uint32_t type; void *vis; uint32_t seg; uint64_t copy_end; } post_op;
static uint32_t g_seg;   // Index of the segment being encoded in this submission (0 until the first sub_cut)
static int g_seg_work;   // Whether any GPU encoder has opened in the current segment (g_seg)
static uint64_t g_cbgen; static int gsb_held(const void *mem, uint64_t size);   // main command buffers committed; whether storage overlaps what the one being encoded writes on the GPU (gsb_store)
static int g_nrtmd, g_rtmd_flushing; static void rt_mirror_drain(void);
static int rtmd_hits_range(uint64_t lo, uint64_t hi);
static int rtmd_overlaps_tex(const tex_t *t);
static int rtmd_overlaps_alias(const tex_t *t);
static int g_nbcp; static void bcp_flush(void); static void bcp_flush_idle(void);
static int bcp_pend_hits_other(const tex_t *t);
static int bcp_pend_hits_tex(const tex_t *t);
static int bcp_pend_hits_range(uint64_t lo, uint64_t hi);
static int bcp_pend_any_gsb(void);
static int bcp_pend_any_bar(void);
static int tex_storage_overlap(const tex_t *a, const tex_t *b);
static int tex_storage_overlap_direct(const tex_t *a, const tex_t *b);
typedef struct seg_clk seg_clk; static seg_clk *g_sclk; static void seg_clk_put(seg_clk *c);   // Counter timestamps by segment (see gpu_ticks)
// ---------- Conditional rendering ----------
// SetRenderEnableConditional(mode, rec) enables rendering if the 64-bit counter of the report at rec equals (RENDER_IF_EQUAL) or differs from (RENDER_IF_NOT_EQUAL) the one at
// rec + 16, until the next SetRenderEnable(true). Tears of the Kingdom wraps nearly every ClearColor / ClearDepthStencil this way: rec is set to 1 from the CPU when the target
// needs a clear, each clear is followed by ReportCounter(TIMESTAMP_TOP, rec), and rec + 16 is never written. A timestamp report puts 0 in the counter field (the time goes in the
// second field), so after one clear the two compare equal and later conditional clears of that target are skipped. The host used to ignore the condition and write the time
// into both fields, so every clear ran: the first tile-lighting round, the half-resolution scene depth its light volumes test against and the light accumulation were cleared
// before the composite read them, and the 3D scene came out black.
// Metal has no predication, so the condition is evaluated here at replay, on the CPU, from the records in memory. A report in an earlier unfinished GPU prefix is not written yet
// (that happens when the GPU completes): a timestamp one counts with its known counter 0; a samples-passed result (an occlusion query, written from the visibility buffers) is
// unknown until its submission completes, and a condition on it keeps drawing (occlusion culling only saves work). Once it has landed the condition is evaluated from it, as the
// GPU would at that point in the queue: Ocarina of Time reports its queries a submission ahead of the conditional draws, so every one has landed by then (1.48 million
// conditions on its Kokiri Forest route, 42% false; the host drew them all, GPU p50 17.06 → 16.44 ms a frame on an M4 Pro). Inside a block evaluated false, draws and clears are dropped
static int g_rc_skip;   // logical queue state: a render-enable block evaluated false is active
// Latest command-ordered writer of each report counter. Completed reports are read
// from memory, so CPU rewrites remain visible. Unfinished queries stay unknown;
// timestamp counters and explicit writes can supply known bytes before completion.
// Address lookup is constant-time. The dirty list stamps only this prefix's writers,
// and the page index keeps unrelated buffer updates out of the report table.
typedef struct rc_report {
    uint64_t addr, fence, value, report_fence, gpu_epoch;
    uint8_t known, dirty, readable, reported, report_dirty, unreliable, gpu_domain, opaque_unreliable, opaque_later, conservative;
    struct rc_report *page_next, *dirty_next;
} rc_report;
static nvn_hmap g_rc_reports={.klen=8}, g_rc_pages={.klen=8};
static uint64_t *g_rc_page_order; static uint32_t g_rc_page_n, g_rc_page_cap;
static uint32_t rc_page_lower(uint64_t page) {
    uint32_t lo=0, hi=g_rc_page_n;
    while (lo<hi) { uint32_t mid=lo+(hi-lo)/2; if (g_rc_page_order[mid]<page) lo=mid+1; else hi=mid; }
    return lo;
}
static void rc_page_add(uint64_t page) {
    uint32_t at=rc_page_lower(page);
    if (g_rc_page_n==g_rc_page_cap) {
        uint32_t cap=g_rc_page_cap ? g_rc_page_cap*2 : 64;
        uint64_t *p=realloc(g_rc_page_order,(size_t)cap*sizeof *p);
        if (!p) MDIE("no memory for the report page index");
        g_rc_page_order=p; g_rc_page_cap=cap;
    }
    memmove(g_rc_page_order+at+1,g_rc_page_order+at,(g_rc_page_n-at)*sizeof *g_rc_page_order);
    g_rc_page_order[at]=page; g_rc_page_n++;
}
static rc_report *g_rc_dirty;
static uint64_t g_rc_gpu_epoch, g_rc_gpu_fence;
static int g_rc_gpu_dirty;
// Published after the CPU post effects land, before an event can wake a CPU writer.
// g_done is later than event publication and would briefly hide such a writer.
static _Atomic uint64_t g_rc_complete;
static inline int rc_fence_done(uint64_t f) { return !f || f <= atomic_load_explicit(&g_rc_complete, memory_order_acquire); }
static inline int rc_gpu_fences_done(void) { return rc_fence_done(g_rc_gpu_fence); }
static rc_report *rc_find(uint64_t addr) { return nvn_hm_get(&g_rc_reports,&addr); }
static void rc_touch(rc_report *r) {
    r->fence=0; r->gpu_epoch=g_rc_gpu_epoch;
    if (!r->dirty) { r->dirty=1; r->dirty_next=g_rc_dirty; g_rc_dirty=r; }
}
static void rc_commit(uint64_t fence) {
    for (rc_report *r=g_rc_dirty,*next;r;r=next) {
        next=r->dirty_next; r->fence=fence; r->dirty=0; r->dirty_next=NULL;
        if (r->report_dirty) { r->report_fence=fence; r->report_dirty=0; }
    }
    g_rc_dirty=NULL;
    if (g_rc_gpu_dirty) { g_rc_gpu_fence=fence; g_rc_gpu_dirty=0; }
}
static uint64_t g_rc_change_gen = 1;
static void rc_forget(void) {
    g_rc_dirty=NULL; g_rc_gpu_epoch=0; g_rc_gpu_fence=0; g_rc_gpu_dirty=0;
    nvn_hm_clear(&g_rc_pages,NULL); nvn_hm_clear(&g_rc_reports,free);
    free(g_rc_page_order); g_rc_page_order=NULL; g_rc_page_n=g_rc_page_cap=0;
    g_rc_change_gen++;
}
static rc_report *rc_ensure(uint64_t addr) {
    rc_report *r=rc_find(addr);
    if (!r) {
        r=calloc(1,sizeof *r); if (!r) MDIE("no memory for the report table");
        r->addr=addr; r->readable=1; r->gpu_epoch=g_rc_gpu_epoch; nvn_hm_put(&g_rc_reports,&addr,r);
        uint64_t page=addr>>12; r->page_next=nvn_hm_get(&g_rc_pages,&page);
        if (!r->page_next) rc_page_add(page);
        nvn_hm_put(&g_rc_pages,&page,r);
    }
    return r;
}
static void rc_query_operand(rc_report *r) {
    if (r->gpu_domain) return;
    r->gpu_domain=1;
    // An earlier opaque writer may have raced this timestamp before the address
    // first participated in a query comparison. Do not expose its CPU-post bytes.
    if (r->opaque_later) { r->known=0; r->opaque_later=0; }
    if (r->opaque_unreliable) r->unreliable=1;
}
static void rc_note_val(uint64_t addr, int kind, uint64_t val) {
    rc_report *r=rc_ensure(addr);
    r->conservative=kind==3;   // counter kinds the host does not implement; a samples-passed result is read once it has landed (rc_value)
    // A condition compares adjacent 16-byte records. Either operand can be the
    // query; track its unreported neighbor before later explicit buffer writers.
    // Existing entries keep their own report type, pending fence and known bytes.
    if (kind==2) { rc_query_operand(r); if (addr>=16) rc_query_operand(rc_ensure(addr-16)); rc_query_operand(rc_ensure(addr+16)); }
    // Only timestamp, report-value, and samples-passed reports have implemented counter values.
    // Other counter kinds retain the conservative fallback after their placeholder lands.
    r->value=val; r->known=kind==1 ? 255 : 0; r->readable=kind!=3;
    r->reported=r->report_dirty=1; r->report_fence=0; r->unreliable=r->opaque_unreliable=r->opaque_later=0; rc_touch(r);
    g_rc_change_gen++;
}
static void rc_note(uint64_t addr, int kind) { rc_note_val(addr, kind, 0); }
static int rc_gpu_unknown(rc_report *r) {
    if (!r->gpu_domain || r->gpu_epoch==g_rc_gpu_epoch) return 0;
    // An unbounded shader writer may race a CPU-landed query. A fresh report or
    // explicit full write can establish that counter again. Unreported reference
    // words have no deferred CPU report, so they become readable after the writer.
    if (r->reported || g_rc_gpu_dirty || !rc_gpu_fences_done()) return 1;
    r->gpu_epoch=g_rc_gpu_epoch; return 0;
}
static uint8_t rc_source(uint64_t a, unsigned n, uint8_t *out, int *unreliable);
static int rc_value(uint64_t addr, uint64_t *v) {   // 0 = unknown at encode time
    rc_report *r=rc_find(addr);
    if (r) {
        if (r->conservative) return 0;
        if (rc_gpu_unknown(r)) return 0;
        if (r->dirty || !rc_fence_done(r->fence)) { *v=r->value; return r->known==255; }
        if (!r->readable || r->unreliable) return 0;
        *v=*(const volatile uint64_t *)addr; return 1;
    }
    // No report of its own: memory holds the operand only when nothing queued before the condition writes it later (rc_source: an inline update of this submission is known by its
    // bytes; a copy, fill or shader write of this submission, or a GPU write of one still running, is not). Portal 2's D3D9 layer has a shader write each mesh's visibility into a
    // storage buffer and draws the mesh if that word differs from the next record's; read from memory before that shader ran, both were 0 and the vault's furniture was dropped
    uint8_t b[8]; int unreliable=0;
    if (rc_source(addr,8,b,&unreliable)!=0xff || unreliable) return 0;
    memcpy(v,b,8); return 1;
}
// Counter records need not share a page with the buffer write. Include the previous
// seven bytes so even an unaligned eight-byte counter crossing a page is covered.
static rc_report *rc_containing(uint64_t addr) {
    if (!g_rc_page_n) return NULL;
    uint64_t first=(addr>7 ? addr-7 : 0)>>12, last=addr>>12;
    if (last<g_rc_page_order[0] || first>g_rc_page_order[g_rc_page_n-1]) return NULL;
    for (uint64_t page=first;page<=last;page++)
        for (rc_report *r=nvn_hm_get(&g_rc_pages,&page);r;r=r->page_next)
            if (addr>=r->addr && addr-r->addr<8) return r;
    return NULL;
}
static void rc_overwrite(rc_report *r, uint64_t dst, uint64_t n, const void *data, unsigned period, uint64_t src, int opaque) {
    uint64_t lo=MAX(dst,r->addr), hi=MIN(dst+n,r->addr+8);
    if (hi<=lo) return;
    if (opaque && !r->gpu_domain) {
        // Keep ordinary timestamp forwarding unchanged, but retain this history
        // in case a later query makes the address a comparison operand.
        if (r->reported) r->opaque_unreliable=r->opaque_later=1;
        return;
    }
    int report_pending=r->reported && (r->report_dirty || !rc_fence_done(r->report_fence));
    if (r->opaque_later) { r->known=0; r->opaque_later=0; }
    if (r->opaque_unreliable) r->unreliable=1;
    if ((r->reported && r->gpu_epoch!=g_rc_gpu_epoch) || rc_gpu_unknown(r)) { r->known=0; if (r->reported) r->unreliable=1; }
    if (opaque) {
        if (report_pending) r->unreliable=1;
        r->known=0; rc_touch(r); return;
    }
    // The preceding writer has landed: keep unaffected bytes from the current CPU
    // value, including a legal CPU rewrite after that writer completed.
    if (!r->dirty && rc_fence_done(r->fence)) {
        if (r->readable && !r->unreliable && !rc_gpu_unknown(r)) { r->value=*(const volatile uint64_t *)r->addr; r->known=255; }
        else r->known=0;
    }
    int unreliable=report_pending;
    unsigned at=(unsigned)(lo-r->addr), bytes=(unsigned)(hi-lo);
    if (data) {
        for (unsigned b=0;b<bytes;b++) {
            uint64_t off=lo+b-dst;
            ((uint8_t *)&r->value)[at+b]=((const uint8_t *)data)[period ? off%period : off];
            r->known|=(uint8_t)(1u<<(at+b));
        }
    } else {
        uint8_t value[8], known=rc_source(src+lo-dst,bytes,value,&unreliable), mask=(uint8_t)(((1u<<bytes)-1)<<at);
        for (unsigned b=0;b<bytes;b++) if (known>>b&1) ((uint8_t *)&r->value)[at+b]=value[b];
        r->known=(r->known&~mask)|(known<<at);
    }
    if (r->known==255) r->readable=1;
    // Query reports still land on the CPU after GPU execution. A following GPU
    // overwrite/copy can therefore leave unreliable final bytes. Preserve the
    // existing conservative fallback for this unsupported ordering pattern;
    // pending command-known values remain valid, but completed memory is not used.
    if (unreliable) r->unreliable=1;
    else if (at==0 && bytes==8) r->unreliable=r->opaque_unreliable=r->opaque_later=0;
    rc_touch(r);
}
// A later explicit buffer write replaces the report's command-ordered knowledge,
// including partial writes. Its bytes stay live until that writer completes.
// This does not make CPU-landed query reports ordered GPU sources: arbitrary
// shader-produced predicates and GPU reads of an unfinished report remain unsupported.
static void rc_change(uint64_t dst, uint64_t n, const void *data, unsigned period, uint64_t src, int opaque) {
    if (!g_rc_page_n || !n) return;
    uint64_t first=(dst>7 ? dst-7 : 0)>>12, last=(dst+n-1)>>12;
    if (last<g_rc_page_order[0] || first>g_rc_page_order[g_rc_page_n-1]) return;
    // Large writable bindings are common on every draw. Search the recorded page
    // addresses, then visit only intersecting pages; scanning every report made
    // unrelated storage buffers cost several milliseconds per frame.
    if (last-first>=8) {
        for (uint32_t i=rc_page_lower(first);i<g_rc_page_n && g_rc_page_order[i]<=last;i++)
            for (rc_report *r=nvn_hm_get(&g_rc_pages,&g_rc_page_order[i]);r;r=r->page_next) rc_overwrite(r,dst,n,data,period,src,opaque);
    } else {
        for (uint64_t page=first;page<=last;page++)
            for (rc_report *r=nvn_hm_get(&g_rc_pages,&page);r;r=r->page_next) rc_overwrite(r,dst,n,data,period,src,opaque);
    }
}
static void rc_write(uint64_t dst, uint64_t n, const void *data, unsigned period) { rc_change(dst,n,data,period,0,0); g_rc_change_gen++; }
static void rc_copy(uint64_t src, uint64_t dst, uint64_t n) { if (src!=dst) { rc_change(dst,n,NULL,0,src,0); g_rc_change_gen++; } }
static void rc_gpu_write(uint64_t dst, uint64_t n) {
    if (!n) { g_rc_gpu_epoch++; g_rc_gpu_dirty=1; }
    else rc_change(dst,n,NULL,0,0,1);
}
static void rc_gpu_write_ranges(const uint64_t *los, const uint64_t *his, int nr) {
    if (!g_rc_reports.n || nr <= 0) return;
    if ((uint32_t)nr < g_rc_page_n) {
        for (int i = 0; i < nr; i++) rc_change(los[i], his[i] - los[i], NULL, 0, 0, 1);
        return;
    }
    for (uint32_t j = 0; j < g_rc_page_n; j++) {
        uint64_t pg = g_rc_page_order[j], plo = pg << 12;
        uint64_t phi = plo > UINT64_MAX - 4103ull ? UINT64_MAX : plo + 4103ull;
        int a = 0, b = nr;
        while (a < b) { int m = (a + b) / 2; if (his[m] <= plo) a = m + 1; else b = m; }
        for (; a < nr && los[a] < phi; a++) {
            uint64_t d = los[a], n = his[a] - d;
            for (rc_report *r = nvn_hm_get(&g_rc_pages, &pg); r; r = r->page_next) rc_overwrite(r, d, n, NULL, 0, 0, 1);
        }
    }
}
// ---------- Occlusion queries (NVN_COUNTER_TYPE_SAMPLES_PASSED) ----------
// NVN semantics: samples passed is a cumulative counter on the queue - ResetCounter zeroes it, every draw afterwards adds to it, and ReportCounter writes out the cumulative value at that moment (+ timestamp) when the GPU completes.
// Metal: every render pass attaches a visibility result buffer; draws during counting use counting mode, with a new slot per pass (no reliance on accumulation across passes). The counter is one running total
// (g_vis_acc), kept by post_run in submission order under g_post_mu: a report hands the slots since the previous report (retained) to its submission's completion, which adds them to the total and writes it out;
// the slots left at a submission's end are added at its completion too (VIS_FOLD), so a slot is read once, while its buffer is still this submission's (the ring hands it to a later one once the fence passes);
// a reset drops the slots before it and zeroes the total there (VIS_ZERO). After a report a new slot is used, so later draws are not counted into the reported value.
// Counting starts at the first reset or, for a game that never resets, at the first report: the GPU's counter runs from the queue's creation, so such a game reads end - begin of two reports around each query
// (Red Dead Redemption's character occlusion queries: counting used to start only at a reset, so every report was 0 and the bodies of characters a few metres away were dropped).
// (Previously always wrote 0: occlusion query = 'fully occluded', campfires / light sources got culled - the character select screen calls ResetCounter 21 times per frame)
typedef struct { void *buf; uint32_t slot; } vis_slot;
typedef struct { int n; vis_slot s[]; } vis_list;
#define VIS_SLOTS 8192
typedef struct { __strong id<MTLBuffer> buf; uint64_t fence; } vis_buf;
// One visibility buffer per submission in flight, as many as command allocators: with 4, Age of Calamity (about twelve submissions a frame) waited in mtl_sub_begin for the previous frame's GPU work; its first battle went from 18.0 to 16.9 ms a frame on the Mac
// The ring grows on demand (vis_take), each buffer kept resident and reused once its submission's fence passes. Since a frame's submissions share a command allocator, more
// counting submissions are in flight than allocators: with a ring of 8, a GPU running behind left none free and each such submission made a one-off buffer, added to the
// residency set and removed after it, two residency commits through the kernel's GPU driver per submission (Ocarina of Time on an iPhone 17: about 9 a frame, issue #2535).
// So the ring holds as many as can be in flight, and never runs dry: it grows only to the most counting submissions in flight at once (SUB_FLIGHT_MAX x 64 KiB = 32 MiB at most)
enum { VIS_RING = SUB_FLIGHT_MAX };
static vis_buf g_vis_ring[VIS_RING]; static int g_vis_ring_n, g_vis_ring_i = -1;
static id<MTLBuffer> g_vis; static uint32_t g_vis_n;   // This submission's visibility buffer and number of slots used
static void vis_take(void);
// Whether b is this submission's ring buffer: g_vis is either that or an overflow buffer of its own, which is retired after it
static int vis_in_ring(id<MTLBuffer> b) { return g_vis_ring_i >= 0 && g_vis_ring[g_vis_ring_i].buf == b; }
static int g_vis_on, g_vis_counting, g_vis_cur = -1; static uint64_t g_vis_cur_pass;
// Whether a report can still see the draws encoded now (vis_need_scan): 0 from a samples-passed reset or report whose next samples-passed op in this submission is a reset
static int g_vis_need = 1; static uint64_t g_vis_unseen;   // and the draws encoded with counting off for that reason (tests, diagnostics)
static vis_slot *g_vs; static int g_nvs, g_vscap;      // Slots since the last report or reset, in this submission
enum { VIS_REPORT, VIS_FOLD, VIS_ZERO };               // post_op mode for kind 3: add the slots and write the total / only add them / zero the total
static uint64_t g_vis_acc;                              // The counter's running total (post_run, under g_post_mu)
static uint64_t g_cnt_report[32], g_cnt_reset[32];       // Report / reset counts per counter type (diagnostics)
static void vis_clear(void) { for (int i = 0; i < g_nvs; i++) CFRelease(g_vs[i].buf); g_nvs = 0; g_vis_cur = -1; }
// Target ranges of buffer writes (copies / inline uniform updates) already encoded in this submission but not yet executed on the GPU: reading these addresses on the CPU side at encode time yields old values (uv_proof avoids them when reading uniforms)
// Inline updates keep where their data sits in the update ring (g_pend_upd: index + 1 into g_upd), so a bindless handle they wrote can be read as the GPU will see it (pend_read).
// The writes are indexed by granule (a chain per hash bucket, newest first). Granules come in PEND_LV sizes, 4 KB and each eight times the last (pend_shift); a write goes in at the
// finest over which it spans at most PEND_SPAN granules, one node per granule, and a lookup walks the chains of the granules it touches at each size this submission used (g_pend_lv).
// Writes over more than PEND_SPAN pages had a list of their own instead, which every lookup scanned and which stopped at 256: Mortal Kombat 11 passed it (a write anywhere, below), and
// its bindless handles were read from memory under updates still queued (RED 47). Merely grown, that scan would cost each lookup about 0.25 us per thousand such writes
// The list grows as a submission needs it and keeps its size for the next (pend_room). It used to stop at a fixed count, and past it the submission counted as a write anywhere
// (g_pend_over), which gw_commit carries past the submission: every partly covered uniform shadow of later submissions was refused while it ran, so every draw that read one ended its
// pass. Monster Hunter Rise passed 256 writes in a submission, and Splatoon Raiders' third boss stage about 11,000 (7 uniform updates before each of about 1,550 ink-map queries; 2,800
// in its other fights): past 8,192 each query took a pass of its own on its 6400x6400 map, the GPU fell behind, the submissions kept running, and the stage stayed at 1-2 fps.
// A write anywhere is left for a list that cannot grow (no memory) and a write past the end of the address space
enum { PEND_HB_BITS = 13, PEND_HB = 1 << PEND_HB_BITS, PEND_SPAN = 8, PEND_LAST_SPAN = 64, PEND_LV = 16 };
static inline unsigned pend_shift(int lv) { return 12 + 3 * (unsigned)lv; }   // granule size 4 KB << 3 lv: the coarsest, 2^57 bytes, holds any write within PEND_SPAN granules
static uint32_t g_pend_lv;   // the granule sizes holding writes this submission (bit lv)
static uint64_t g_pend_min_lo, g_pend_max_hi;   // bounding box of [g_pend_lo[e], g_pend_hi[e]) when g_npend > 0
static uint64_t *g_pend_lo, *g_pend_hi; static int g_npend, g_pend_over, g_pend_cap; static uint8_t *g_pend_kind; static uint32_t *g_pend_upd;   // kind: 1 inline update, 2 copy, 3 fill
static int32_t g_pend_head[PEND_HB]; static uint32_t g_pend_hgen[PEND_HB], g_pend_gen = 1;   // a bucket's chain is valid when its generation is this submission's
typedef struct { int32_t e, next; } pend_node;
static pend_node *g_pend_node; static int g_npnode, g_pnode_cap;
typedef struct { uint64_t lo; size_t off; __unsafe_unretained id<MTLBuffer> buf; uint8_t *cpu; } upd_ent;   // the arena block lives until this submission completes (mtl_sub_update)
static inline const uint8_t *upd_cpu(const upd_ent *u) { return u->cpu ? u->cpu : (const uint8_t *)u->buf.contents + u->off; }
static upd_ent *g_upd; static int g_nupd;   // one per entry at most: sized with the entries
static int *g_ubp_idx;   // every entry a lookup can meet (pend_since): at most one per node of the chains it walks, or every entry (each has a node): sized with the nodes
static int pend_grow(void **p, size_t n, size_t each) { void *q = realloc(*p, n * each); if (!q) return 0; *p = q; return 1; }
// Room for one more entry and nodes more nodes: 0 when memory runs out (the caller counts the write as one anywhere)
static int pend_room(int nodes) {
    if (g_npend == g_pend_cap) { if (g_pend_cap > INT_MAX / 2) return 0; int c = g_pend_cap ? g_pend_cap * 2 : 4096;
        if (!pend_grow((void **)&g_pend_lo, c, sizeof *g_pend_lo) || !pend_grow((void **)&g_pend_hi, c, sizeof *g_pend_hi) || !pend_grow((void **)&g_pend_kind, c, sizeof *g_pend_kind)
            || !pend_grow((void **)&g_pend_upd, c, sizeof *g_pend_upd) || !pend_grow((void **)&g_upd, c, sizeof *g_upd)) return 0;   // a grown array kept at its new size is only spare room
        g_pend_cap = c; }
    if (!g_pnode_cap || g_npnode + nodes > g_pnode_cap) { int c = g_pnode_cap ? g_pnode_cap : 8192; while (c < g_npnode + nodes) { if (c > INT_MAX / 2) return 0; c *= 2; }
        if (!pend_grow((void **)&g_pend_node, c, sizeof *g_pend_node) || !pend_grow((void **)&g_ubp_idx, c, sizeof *g_ubp_idx)) return 0;
        g_pnode_cap = c; }
    return 1;
}
// Other writes to guest memory in this submission, which the pend list does not hold: writable storage buffers bound to a shader, texture→buffer copies, counter reports (ubp_get).
// Kept by 4 KB page (Breath of the Wild's particle dispatches bind about ten storage buffers each, hundreds a frame): a set of pages tagged with the submission (g_pend_gen) and with what
// wrote them. A counter report does not count against this submission's shadows: the host writes reports on the CPU when the whole submission has completed, so no draw of it reads one
// (Fire Emblem Engage writes its query reports into the page of a uniform block); for later submissions it counts by its own 16 bytes while this one runs (hw_note, hw_live).
// A GPU write over more than SBW_WPAGES pages is kept as an interval instead (g_sbw_w): a storage buffer bound with size 0 counts as the rest of its Metal buffer (sbw_len)
enum { SBW_INIT = 16384, SBW_WPAGES = 64 };   // g_sbwp grows on demand from 16,384 slots (large Switch 2 scenes such as Donkey Kong Bananza's 3D overview map touch >16,384 unique pages per submission)
typedef struct { uint64_t page; uint32_t gen; uint8_t src, lo, hi; } sbw_ent;   // lo, hi: inclusive 16-byte granules [lo*16, (hi+1)*16) written by SBW_GPU in this submission (sbw_hits_exact)
static sbw_ent *g_sbwp; static uint32_t *g_sbw_list; static uint32_t g_sbw_cap, g_sbw_shift, g_nsbw; static int g_sbw_over;   // src: SBW_* bits; pages in the set this submission; over: a write could not be kept (out of memory, or its size or its end is not known)
static gwi_set g_sbw_w;   // the wide writes of this submission and the learned ranges of its raw global memory stores (gml_take), all at fence 1
static int sbw_grow(void) {
    if (g_sbw_cap >= (1u << 24)) return 0;
    uint32_t ncap = g_sbw_cap ? g_sbw_cap * 2 : SBW_INIT;
    uint32_t nshift = g_sbw_cap ? g_sbw_shift - 1 : (uint32_t)(64 - __builtin_ctz(SBW_INIT));
    sbw_ent *np = calloc(ncap, sizeof *np);
    uint32_t *nl = malloc((size_t)ncap * sizeof *nl);
    if (!np || !nl) { free(np); free(nl); return 0; }
    for (uint32_t i = 0; g_sbwp && i < g_nsbw; i++) {
        sbw_ent e = g_sbwp[g_sbw_list[i]];
        unsigned h = (unsigned)((e.page * 0x9E3779B97F4A7C15ull) >> nshift) & (ncap - 1);
        while (np[h].gen == g_pend_gen) h = (h + 1) & (ncap - 1);
        np[h] = e; nl[i] = h;
    }
    free(g_sbwp); free(g_sbw_list);
    g_sbwp = np; g_sbw_list = nl; g_sbw_cap = ncap; g_sbw_shift = nshift;
    return 1;
}
static int sbw_slot(uint64_t pg, int add) {   // open addressing (load <= 50%); −1 = not there (or no room to add)
    if (!add && (!g_nsbw || !g_sbwp)) return -1;
    if (add && (!g_sbwp || g_nsbw >= g_sbw_cap / 2)) { if (!sbw_grow()) return -1; }
    unsigned h = (unsigned)((pg * 0x9E3779B97F4A7C15ull) >> g_sbw_shift) & (g_sbw_cap - 1);
    for (;; h = (h + 1) & (g_sbw_cap - 1)) {
        if (g_sbwp[h].gen != g_pend_gen) { if (!add) return -1; g_sbwp[h].page = pg; g_sbwp[h].gen = g_pend_gen; g_sbwp[h].src = 0; g_sbwp[h].lo = 255; g_sbwp[h].hi = 0; g_sbw_list[g_nsbw++] = h; return (int)h; }
        if (g_sbwp[h].page == pg) return (int)h; }
}
enum { SBW_GPU = 1, SBW_REPORT = 2 };
static uint64_t *g_hw_sub; static int g_nhw_sub, g_hw_cap;   // the 16-byte records this submission's completion writes (hw_note), in order
static uint64_t g_hw_sub_lo, g_hw_sub_hi;
static uint32_t g_sbw_gen;   // bumped by every write noted that this submission's shadows must respect (a cached shadow made before it is checked again)
static uint64_t g_ubo_rc_gen = 1, g_hu_gen = 1;   // replay-thread UBO-read / bindless-handle-UBO clean epochs (g_ubo_rc_gen omits pend_add: ubo_read and draw_samples_rt track g_npend/g_pend_over; deferred OP_UPDATE_UB uses ubd_dirty for g_hu_gen)
static void drw_note(uint64_t lo, uint64_t n);   // the writes since the last drain (below g_wr_epoch)
static void vk_gpu_write(uint64_t dst, uint64_t n);   // kept vertex conversions of the written range are dropped (vk_get); n = 0: a write anywhere
static void post_shadow_wb(uint64_t a, uint64_t n);   // sparse pool shadow writeback (hle_nvn.c nvn_shadow_arm / nvn_shadow_writeback)
static int gwi_covers(const gwi_set *w, uint64_t lo, uint64_t hi) {
    if (!w->n || hi <= lo) return 0;
    int a = gwi_first(w, lo);
    return a < w->n && w->v[a].lo <= lo && w->v[a].hi >= hi;
}
static int ubd_dirty(uint64_t lo, uint64_t hi);   // invalidate cached argument blocks whose bound UBOs overlap a GPU write (returns 1 if any overlapped)
static uint64_t g_ub_short;   // count of short-bound uniform buffers encoded with zero padding (ub_padded)
static uint64_t g_sbw_min_lo, g_sbw_max_hi;
static int sbw_record_range(uint64_t lo, uint64_t n, int src) {
    if (!n) { if (src == SBW_GPU) { int ch = !g_sbw_over; g_sbw_over = 1; return ch; } return 0; }
    if (src == SBW_GPU && g_sbw_over) return 0;   // already overflowed: gw_commit raises g_gw_all and all readers check g_sbw_over first
    if (n > UINT64_MAX - lo) { if (src == SBW_GPU) { g_sbw_over = 1; return 1; } return 0; }
    uint64_t hi = lo + n;
    if (src == SBW_GPU && ((hi - 1) >> 12) - (lo >> 12) >= SBW_WPAGES) {   // a report is 16 bytes, never wide
        if (gwi_covers(&g_sbw_w, lo, hi)) return 0;
        if (!gwi_put(&g_sbw_w, &lo, &hi, 1, 1, 1)) g_sbw_over = 1;
        return 1;
    }
    int ch = 0;
    if (src == SBW_GPU) {
        uint64_t blo = lo & ~4095ull, bhi = ((hi - 1) | 4095ull) + 1;
        if (!bhi) bhi = UINT64_MAX;
        if (!g_sbw_max_hi || blo < g_sbw_min_lo) g_sbw_min_lo = blo;
        if (bhi > g_sbw_max_hi) g_sbw_max_hi = bhi;
    }
    for (uint64_t pg = lo >> 12; pg <= (hi - 1) >> 12; pg++) {
        int k = sbw_slot(pg, 1); if (k < 0) { g_sbw_over = 1; return 1; }
        if ((g_sbwp[k].src & (uint8_t)src) != (uint8_t)src) { g_sbwp[k].src |= (uint8_t)src; ch = 1; }
        if (src == SBW_GPU) {
            uint8_t a = pg == (lo >> 12) ? (uint8_t)((lo & 4095) >> 4) : 0;
            uint8_t b = pg == ((hi - 1) >> 12) ? (uint8_t)(((hi - 1) & 4095) >> 4) : 255;
            if (a < g_sbwp[k].lo) { g_sbwp[k].lo = a; ch = 1; }
            if (b > g_sbwp[k].hi) { g_sbwp[k].hi = b; ch = 1; }
        }
    }
    return ch;
}
typedef struct { uint64_t lo, n, sub, fence, rc_gen, drain_gen, vk_gen, args_seq; uint32_t pend_gen; uint8_t shadow; } sbw_dedup_ent;
static sbw_dedup_ent g_sbw_dedup[4]; static uint32_t g_sbw_dedup_i;
static uint64_t g_sub_serial;  // forward decl for sbw_note_inner dedup
static uint64_t g_vk_made;   // forward decl for sbw_note_inner dedup
static uint64_t g_drain_gen;   // forward decl for sbw_note_inner dedup
static uint64_t g_args_seq;    // forward decl for sbw_note_inner dedup
static void sbw_note_inner(uint64_t lo, uint64_t n, int src, int shadow) {
    if (__builtin_expect(src == SBW_GPU && n != 0 && !g_sbw_over, 1)) {
        for (int i = 0; i < 4; i++) {
            sbw_dedup_ent *e = &g_sbw_dedup[i];
            if (e->pend_gen == g_pend_gen && e->sub == g_sub_serial && e->lo == lo && e->n == n && e->fence == g_fence &&
                e->rc_gen == g_rc_change_gen && e->drain_gen == g_drain_gen && e->vk_gen == g_vk_made && (!shadow || e->shadow)) {
                if (e->args_seq != g_args_seq) {
                    int ubo_hit = (mtl_ub_snap_mode() || g_ub_short) ? ubd_dirty(lo, n > UINT64_MAX - lo ? UINT64_MAX : lo + n) : 1;
                    e->args_seq = g_args_seq;
                    if (ubo_hit) { g_ubo_rc_gen++; g_hu_gen++; }
                }
                return;
            }
        }
    }
    int added = sbw_record_range(lo, n, src);
    if (src == SBW_GPU) {
        rc_gpu_write(lo, n);
        drw_note(lo, n); vk_gpu_write(lo, n); if (n && shadow) post_shadow_wb(lo, n);
        int ubo_hit = (mtl_ub_snap_mode() || g_ub_short) ? ubd_dirty(n ? lo : 0, n ? (n > UINT64_MAX - lo ? UINT64_MAX : lo + n) : UINT64_MAX) : 1;
        if (added) g_sbw_gen++;
        if (added || ubo_hit) { g_ubo_rc_gen++; g_hu_gen++; }
        if (n && !g_sbw_over) {
            sbw_dedup_ent *e = &g_sbw_dedup[g_sbw_dedup_i++ & 3];
            *e = (sbw_dedup_ent){lo, n, g_sub_serial, g_fence, g_rc_change_gen, g_drain_gen, g_vk_made, g_args_seq, g_pend_gen, (uint8_t)(shadow != 0)};
        }
    }
}
static void sbw_note(uint64_t lo, uint64_t n, int src) { sbw_note_inner(lo, n, src, 1); }
static int sbw_hits(uint64_t lo, uint64_t hi) {
    if (hi <= lo) return 0;
    if (g_sbw_w.n && gwi_live(&g_sbw_w, lo, hi, 0)) return 1;
    if (!g_nsbw || !g_sbw_max_hi || hi <= g_sbw_min_lo || g_sbw_max_hi <= lo) return 0;
    uint64_t p0 = lo >> 12, p1 = (hi - 1) >> 12;
    uint64_t mp0 = g_sbw_min_lo >> 12, mp1 = (g_sbw_max_hi - 1) >> 12;
    if (p0 < mp0) p0 = mp0;
    if (p1 > mp1) p1 = mp1;
    if (p1 - p0 >= (uint64_t)g_nsbw) {
        for (uint32_t i = 0; i < g_nsbw; i++) {
            const sbw_ent *e = &g_sbwp[g_sbw_list[i]];
            if ((e->src & SBW_GPU) && e->page >= p0 && e->page <= p1) return 1;
        }
        return 0;
    }
    for (uint64_t pg = p0; pg <= p1; pg++) { int k = sbw_slot(pg, 0); if (k >= 0 && (g_sbwp[k].src & SBW_GPU)) return 1; }
    return 0;
}
// Sub-page variant of sbw_hits (16-byte granules) for ranges that may share a 4 KB page with GPU-written storage (sbq_find).
static int sbw_hits_exact(uint64_t lo, uint64_t hi) {
    if (hi <= lo) return 0;
    if (g_sbw_w.n && gwi_live(&g_sbw_w, lo, hi, 0)) return 1;
    if (!g_nsbw || !g_sbw_max_hi || hi <= g_sbw_min_lo || g_sbw_max_hi <= lo) return 0;
    uint64_t p0 = lo >> 12, p1 = (hi - 1) >> 12;
    uint64_t qp0 = p0, qp1 = p1;
    uint64_t mp0 = g_sbw_min_lo >> 12, mp1 = (g_sbw_max_hi - 1) >> 12;
    if (qp0 < mp0) qp0 = mp0;
    if (qp1 > mp1) qp1 = mp1;
    if (qp1 - qp0 >= (uint64_t)g_nsbw) {
        for (uint32_t i = 0; i < g_nsbw; i++) {
            const sbw_ent *e = &g_sbwp[g_sbw_list[i]];
            if (!(e->src & SBW_GPU) || e->page < qp0 || e->page > qp1) continue;
            unsigned a = e->page == p0 ? (unsigned)(lo & 4095) >> 4 : 0;
            unsigned b = e->page == p1 ? (unsigned)((hi - 1) & 4095) >> 4 : 255;
            if (a <= e->hi && e->lo <= b) return 1;
        }
        return 0;
    }
    for (uint64_t pg = qp0; pg <= qp1; pg++) {
        int k = sbw_slot(pg, 0); if (k < 0 || !(g_sbwp[k].src & SBW_GPU)) continue;
        unsigned a = pg == p0 ? (unsigned)(lo & 4095) >> 4 : 0;
        unsigned b = pg == p1 ? (unsigned)((hi - 1) & 4095) >> 4 : 255;
        if (a <= g_sbwp[k].hi && g_sbwp[k].lo <= b) return 1;
    }
    return 0;
}
// The bytes a writable storage binding at Metal buffer offset mo can write: its size, else (bound with size 0, as Breath of the Wild's GPU particle dispatches bind their outputs, or a
// size not known) the rest of that buffer. A device pointer that runs past its buffer is out of bounds on Metal, which the host could not give the Switch's meaning anyway. Before, such
// a binding counted as a write anywhere, and every partly covered uniform shadow after it in the submission was refused (BotW shrines: about 240 more passes a frame, GitHub issue #534)
// A bindless constant buffer handle in the hardware's layout (Ampere; as NVK's nvk_bindless_cbuf): bits 0..44 the address >> 4, 45..63 the size >> 4, which the shaders
// decode (InstEmitAmpere.cs ABindlessConstant). PRAGMATA builds its own: b12078fe3bce1273 pushes 0x5a0083055d124, 32 bytes at 0x83055d1240. ucb_handle_addr reads a buffer
// word that holds either one or a plain address: a handle of any size has a bit at 45 or above, which no guest address has (they lie below 2^40)
static uint64_t ucb_handle(uint64_t addr, uint64_t size) { uint64_t s = (size + 15) >> 4; return (addr >> 4 & ((1ull << 45) - 1)) | (s < (1u << 19) ? s : (1u << 19) - 1) << 45; }
static uint64_t ucb_handle_addr(uint64_t v) { return v >> 45 ? (v & ((1ull << 45) - 1)) << 4 : v; }
static uint64_t sbw_len(uint64_t size, void *mb, uint64_t mo) { if (size) return size; uint64_t len = ((__bridge id<MTLBuffer>)mb).length; return len > mo ? len - mo : 0; }
static inline unsigned pend_bucket(uint64_t g, int lv) { return (unsigned)(((g * PEND_LV + (unsigned)lv) * 0x9E3779B97F4A7C15ull) >> (64 - PEND_HB_BITS)); }   // granule g of size lv
static void gml_sub_reset(void);
static void pend_reset(void) { g_nhw_sub = 0; g_npend = g_pend_over = g_nupd = g_npnode = g_nsbw = g_sbw_over = 0; g_sbw_min_lo = g_sbw_max_hi = 0; gwi_clear(&g_sbw_w); g_pend_lv = 0; g_pend_min_lo = g_pend_max_hi = 0; gml_sub_reset(); g_ubo_rc_gen++; g_hu_gen++; if (!++g_pend_gen) { memset(g_pend_hgen, 0, sizeof g_pend_hgen); if (g_sbwp) memset(g_sbwp, 0, (size_t)g_sbw_cap * sizeof *g_sbwp); g_pend_gen = 1; } }
static void vc_gpu_write(uint64_t dst, uint64_t n);   // kept index ranges under the written range are not trusted again (ix_range)
static void trst_note_write(uint64_t dst, uint64_t n, int advance);
static int pend_put(uint64_t dst, uint64_t n, int kind) {   // the entry alone: pend_backing runs under the sparse pools' lock, which trst_note_write can take
    if (g_pend_over) return -1;
    uint64_t last = dst + (n ? n : 1) - 1; int lv = 0;
    while (lv < PEND_LV && (last >> pend_shift(lv)) - (dst >> pend_shift(lv)) >= PEND_SPAN) lv++;
    if (last < dst || n > UINT64_MAX - dst || lv == PEND_LV) { g_pend_over = 1; return -1; }
    uint64_t g0 = dst >> pend_shift(lv), g1 = last >> pend_shift(lv);
    if (!pend_room((int)(g1 - g0 + 1))) { g_pend_over = 1; return -1; }
    int e = g_npend;
    for (uint64_t g = g0; g <= g1; g++) { unsigned b = pend_bucket(g, lv); int k = g_npnode++;
        g_pend_node[k].e = e; g_pend_node[k].next = g_pend_hgen[b] == g_pend_gen ? g_pend_head[b] : -1; g_pend_head[b] = k; g_pend_hgen[b] = g_pend_gen; }
    g_pend_lv |= 1u << lv;
    uint64_t hi = dst + n;
    g_pend_lo[e] = dst; g_pend_hi[e] = hi;
    if (!e || dst < g_pend_min_lo) g_pend_min_lo = dst;
    if (!e || hi > g_pend_max_hi) g_pend_max_hi = hi;
    g_pend_kind[e] = (uint8_t)kind; g_pend_upd[e] = 0; if (kind != 1) g_hu_gen++; return g_npend++;
}
static int pend_add(uint64_t dst, uint64_t n, int kind) {
    vc_gpu_write(dst, n); drw_note(dst, n ? n : 1); trst_note_write(dst, n, 0);
    if (n) ubd_dirty(dst, n > UINT64_MAX - dst ? UINT64_MAX : dst + n);
    return pend_put(dst, n, kind);
}
// The copy or fill queued last also writes the physical range [lo, lo + n). A write through a virtual mapping is queued under its virtual address, which a lookup by the ordinary address
// of the same bytes (pkg_edges_clean) does not meet: queue the range under that address too, as a copy (a deferred copy's bytes sit in the update ring for its own address only)
static void pend_backing(uint64_t lo, uint64_t n) {
    int e = g_npend - 1;
    if (e >= 0 && !(g_pend_lo[e] <= lo && lo + n <= g_pend_hi[e])) { vc_gpu_write(lo, n); pend_put(lo, n, MAX(g_pend_kind[e], 2)); }
}
// Whether a lookup of [a, last] walks chains: it touches at most PEND_SPAN granules of every size in use (the finest decides). A wider one scans every entry instead
static int pend_chains(uint64_t a, uint64_t last) { if (!g_pend_lv) return 1; unsigned s = pend_shift(__builtin_ctz(g_pend_lv)); return (last >> s) - (a >> s) < PEND_SPAN; }
// The newest queued write overlapping [a, a+n): its index, -1 for none, -2 when it cannot be told (overflow).
// Disjoint queries exit via [g_pend_min_lo, g_pend_max_hi); wider queries walk chains up to PEND_LAST_SPAN finest granules when g_npend > 32
static int pend_last(uint64_t a, uint64_t n) {
    if (g_pend_over) return -2;
    uint64_t hi = a + n;
    if (!g_npend || !g_pend_lv || a >= g_pend_max_hi || hi <= g_pend_min_lo) return -1;
    uint64_t last = a + (n ? n : 1) - 1;
    unsigned s0 = pend_shift(__builtin_ctz(g_pend_lv)), lim = g_npend > 32 ? PEND_LAST_SPAN : PEND_SPAN;
    if (last < a || (last >> s0) - (a >> s0) >= lim) { for (int e = g_npend - 1; e >= 0; e--) if (a < g_pend_hi[e] && hi > g_pend_lo[e]) return e; return -1; }
    int best = -1;
    for (uint32_t m = g_pend_lv; m; m &= m - 1) { int lv = __builtin_ctz(m); unsigned s = pend_shift(lv);
        for (uint64_t g = a >> s; g <= last >> s; g++) { unsigned b = pend_bucket(g, lv); if (g_pend_hgen[b] != g_pend_gen) continue;
            for (int k = g_pend_head[b]; k >= 0 && g_pend_node[k].e > best; k = g_pend_node[k].next) { int e = g_pend_node[k].e; if (a < g_pend_hi[e] && hi > g_pend_lo[e]) { best = e; break; } } } }
    return best;
}
static int pend_hits(uint64_t a, uint64_t n) { return pend_last(a, n) != -1; }
// The n bytes at a as the last write queued in this submission leaves them, when that write is an inline update covering them all → 1; otherwise → 0 and *kind = what wrote them (0 = too many writes to tell)
static int pend_read_at(int e, uint64_t a, uint64_t n, void *out, int *kind) {
    *kind = e >= 0 ? g_pend_kind[e] : 0;
    if (e < 0 || !g_pend_upd[e] || a < g_pend_lo[e] || a > g_pend_hi[e] || n > g_pend_hi[e] - a) return 0;
    const upd_ent *u = &g_upd[g_pend_upd[e] - 1]; memcpy(out, upd_cpu(u) + (a - u->lo), n); return 1;
}
static int pend_read(uint64_t a, uint64_t n, void *out, int *kind) { return pend_read_at(pend_last(a, n), a, n, out, kind); }
static id g_cb;
static id<MTL4ComputeCommandEncoder> g_blit;
// Non-zero while a caller actively holds a local reference to g_blit across address lookups (e.g. mdx_run_core);
// parked coalesced g_blit between ops has g_blit_busy == 0 and can be closed cleanly by gpu_read_wait.
static int g_blit_busy;
// Buffer operations may use distinct Metal GPU addresses for one allocation
// (overlapping pools or sparse mappings). Their encoder barriers need alias cache visibility.
static int g_blit_alias;
static inline MTL4VisibilityOptions blit_vis(void) { return resource_vis() | (g_blit_alias ? MTL4VisibilityOptionResourceAlias : 0); }
static NSMutableArray<dispatch_block_t> *g_commit_blocks;
@class NvGmlLog;
static NSMutableArray<NvGmlLog *> *g_gml_writebacks;
// The uniform shadows taken once a shader with stores through loaded pointers has run (g_gml_on), each with the fence of the submission that took it: every shadow made or checked
// again after a GPU write was noted (ubp_get). A write log that shows a pool the prediction left out checks the shadows of its own submission and of the later ones encoded before
// it completed, the ones that relied on its writes (gml_read): the miss matters only if one of them covers a page the stores wrote
enum { GSR_N = 16384 };
static struct { uint64_t fence, lo, hi; } g_gsr[GSR_N]; static uint64_t g_gsr_n; static int g_gml_on;
static pthread_mutex_t g_gsr_mu = PTHREAD_MUTEX_INITIALIZER;
static uint64_t g_alloc_fence[ALLOC_MAX]; static uint64_t g_alloc_waits, g_alloc_grown;
// The submissions of one frame share an allocator: Metal lets an allocator serve command buffers one after another and asks only that all of them are complete before its reset
// (MTL4CommandBuffer.h), which is what its fence, the last one's, says. So the pool holds an allocator per frame in flight, not per submission. Since the queue replays a guest
// submission in pieces (nvn_queue.inc), a game makes many small ones a frame: Ocarina of Time's 28-37 took the pool's 8 about once a frame, and the submit thread waited for the
// GPU (PR #2090). ALLOC_SHARE bounds an allocator's memory while no frame ends (a loading screen): after that many submissions the next takes another.
// Recycling, reset, and DM_NVN_ALLOCPROF=2 dealloc are gated on g_fb_done (Metal's real commit feedback, not early SharedEvent g_done) so IOGPUNotificationQueue has completed
// every command buffer before its allocator is reset or released.
static uint64_t g_alloc_frame, g_alloc_shared, g_alloc_shares; static int g_alloc_used;   // the current allocator: the frame it was taken in, the submissions it has served since its reset; submissions that shared one so far
int mtl_wait(uint64_t fence, uint64_t timeout_ns);
static int mtl_wait_at(uint64_t fence, uint64_t timeout_ns, int site);
static void up_flush(void);
static void up_idle_release(void);
// The upload batch belongs only to the submit thread (the thread that called mtl_sub_begin): the batch's encoder cannot be used across threads. Every entry point asserts current thread == submit thread,
// and on mismatch prints the stack and aborts on the spot - so that 'another thread touched the batch' is exposed deterministically on Mac too, not by timing (real iOS device stuck at the main menu: the present thread flushed the submit thread's batch via q_cb).
static pthread_t g_sub_thread; static _Atomic int g_sub_thread_set;
static int on_sub_thread(void) { return atomic_load(&g_sub_thread_set) && pthread_equal(pthread_self(), g_sub_thread); }
static void up_owner_check(const char *where) {
    if (!atomic_load(&g_sub_thread_set) || on_sub_thread()) return;
    char name[64] = ""; pthread_getname_np(pthread_self(), name, sizeof name);
    MLOG("[RED] upload batches belong to the submit thread only: %s called on thread '%s'", where, name);
    void *bt[32]; int n = backtrace(bt, 32); backtrace_symbols_fd(bt, n, 2);
    abort();
}
// Every command buffer created outside the replay / upload batch goes through this. On the submit thread: flush this batch's uploads first, so that commands that then read or write these textures are ordered after the uploads;
// other threads (the present thread etc.) creating a command buffer do not touch the batch: they do not read or write textures uploaded in this batch; commands that need these textures all come after this replay submission (the batch is flushed before it)
// Old-queue command buffers (readback / diagnostics / present; to be deleted once M4-4 and M4-5 are migrated away): uploads are already on the Metal 4 queue, and there is no ordering guarantee between the two queues -
// wait for the upload to complete after flushing it, and only then can the old queue read the upload result (mtl_read_texels waited first and flushed afterwards, the readback beat the upload, 4 failures on t_nvn upload content)
static void up_wait_zero(_Atomic int *v, int site);
static id<MTLCommandBuffer> q_cb(void) { if (on_sub_thread()) { up_flush(); rec_drain(); up_wait_zero(&g_up_pending, WS_OLDQ); } return cl_cb(); }
static post_op *g_post; static size_t g_npost, g_postcap;
enum { B2B_MAX = 4096 };   // Destinations of the current run of buffer copies (b2b_note, b2b_flush)
static uint64_t g_b2b_lo[B2B_MAX], g_b2b_hi[B2B_MAX]; static int g_b2b_n, g_b2b_over, g_b2b_notes_pend;
// A command buffer can contain several runs. Keep the union of their destination ranges until it commits.
enum { B2B_PENDING_MAX = 64 };
static uint64_t g_b2b_pending_gen, g_b2b_pending_lo = UINT64_MAX, g_b2b_pending_hi;
static struct { uint64_t lo, hi; } g_b2b_pending[B2B_PENDING_MAX];
static unsigned g_b2b_pending_n;
static void sub_cut_(int force);
static void sub_cut(void);
// One autorelease pool per submission: submissions run on a guest thread (long-lived, no run loop, never drains the implicit pool), so objects autoreleased in the Metal replay
// (command buffers, encoders, pass descriptors, etc.) are never released unless put in a pool. Measured on the character select screen of a real iOS device: the host heap grows by about 47 objects per frame, 0.22 MiB/s.
void *objc_autoreleasePoolPush(void); void objc_autoreleasePoolPop(void *);
static void *g_sub_pool;
static void treg_finish_submission(void);

static uint64_t g_sub_serial;   // Metal submission index (used by the parallel precompile's 'predict only once per submission' and Metal-CB lifetimes)
static uint64_t g_pkg_sub_serial;   // Guest submission index for packaged/movie texture per-submission reuse (advances at mtl_sub_begin and coalesced new_job)
static _Atomic uint64_t g_sub_serial_pub;   // atomic copy for completion-thread readers (gml_read)
static int g_pkg_kept;   // a texture written during this submission kept its texture (tex_mtl_): noted at next mtl_sub_begin
static uint64_t g_pkg_kept_sers[64];
static int g_npkg_kept;   // >0: specific serials kept mid-submission; <0: overflow (fall back to nvn_dirty_touch + full sampled_pkg scan)
static void pkg_kept_add(uint64_t serial) {
    g_pkg_kept = 1;
    if (g_npkg_kept < 0 || !serial) return;
    for (int i = 0; i < g_npkg_kept; i++) if (g_pkg_kept_sers[i] == serial) return;
    if (g_npkg_kept < (int)(sizeof g_pkg_kept_sers / sizeof g_pkg_kept_sers[0])) g_pkg_kept_sers[g_npkg_kept++] = serial;
    else g_npkg_kept = -1;
}
// The first submission: the prepare step (warm_start), before anything of it is encoded. No GPU work: the submit entry (hle_nvn.c) calls it outside the graphics gate.
// Freeze the guest clock and park guest clock reads across it (reason 3, hle_os.c): the step can stall the render thread for seconds or minutes, and without this a game
// whose main thread bounds its render-thread wait skips hundreds of frames and tears down frame 1's resources while frame 1 is still waiting here (13 Sentinels: Aegis Rim)
void mtl_prepare(void) {
    if (!g_warm_started && prepare_on()) {
        nvn_pso_clock_freeze(3, 1);
        mtl_init(); shmap_load();
        nvn_pso_clock_freeze(3, 0);
    }
}
static void sub_cut_begin(void); static void ts_sub_begin(void), ts_boundary(void); static int ts_on(void);
static void pm_probe_sync(void);
static void pm_probe_commit(uint64_t fence);
static void tu_clock_tick(void);
static void tu_tick(void);
static void gmem_commit_patch(void);   // the raw pool table words of the arguments encoded so far follow the pools (gmem_slot_note)
static void treg_sparse_notes(void);
static void treg_sampled_pkg_notes(int force_full);
static void pass_split_try(void);
static uint64_t g_setrt_n;   // render target changes so far (pass_split_try: splits per NVN pass)
static int g_split_resume;   // the pass was split at this draw: it opens again where the dispatch scan already looked (cs_hoist_try)
static void mem_trim(void);
static void pso_cache_tick(void);
static uint32_t pso_cache_pressure_trim(int critical);
static void pkg_sweep(void);
static void bcp_img_seen_scan(void);
static unsigned g_evict_why[5];   // the last trim's packages (pkg_evict_idle): considered, used within PKG_IDLE_DS, of a kind not freed (placement-sparse, heap-backed), GPU-written, held (pin, sharing table, takeover)
// Textures (the root of any view) that earlier relaxed draw passes stored to since the last barrier covering pre-fragment stages. enc_r_end_pass orders a pass before later fragment, compute and
// copy work only, so a draw whose vertex, tessellation, geometry, task or mesh stage samples one of them needs a barrier of its own (ad_draw), also when the game asked only for ORDER_FRAGMENTS.
enum { RPW_MAX = 64 };
static void *g_rpw[RPW_MAX]; static int g_rpw_n, g_rpw_all; static uint64_t g_rpw_bar;   // g_rpw_all: more than RPW_MAX; g_rpw_bar: barriers added
static uint64_t g_rpw_seen_pass; static uint32_t g_rpw_seen[256]; static int g_rpw_nseen;   // resolved slot textures already checked against g_rpw in this pass
static inline void rpw_clear(void) { g_rpw_n = 0; g_rpw_all = 0; g_rpw_nseen = 0; }
static inline void rpw_add(void *root) {
    if (!root || g_rpw_all) return;
    for (int i = 0; i < g_rpw_n; i++) if (g_rpw[i] == root) return;
    if (g_rpw_n < RPW_MAX) g_rpw[g_rpw_n++] = root; else g_rpw_all = 1;
    g_rpw_nseen = 0;
}
static inline int rpw_has(void *root) {
    if (g_rpw_all) return 1;
    for (int i = 0; i < g_rpw_n; i++) if (g_rpw[i] == root) return 1;
    return 0;
}
static int g_last_end_relaxed, g_game_barrier;   // the last encoder ended was a draw pass with the relaxed end barrier (nothing else since); the bits of the game's nvnCommandBufferBarrier calls since the last draw pass began
static int g_prim_pend, g_rp_wrote_buf;   // deferred ORDER_PRIMITIVES pre-fragment barrier; any draw pass since the last full barrier wrote a storage buffer/image, global memory, transform feedback or buffer-backed/sparse attachment
static int g_pass_swrite;   // the open draw pass had shader writes (swrite_note; cleared on rp_end / rp_begin_ex; also checked by mtl_sub_can_coalesce)
static int g_pass_swst;     // the stages those writes came from (prog_swrites bits: 1 vertex, 2 fragment, 4 another)
static int g_fb_tiled_bar;   // the last fragment-ordering barrier in this pass's target sequence had ORDER_FRAGMENTS_TILED without ORDER_FRAGMENTS or ORDER_PRIMITIVES (fb_tile_plan 'tiled' calls)
void mtl_sub_begin(void) {
    mtl_init(); g_sub_serial++; g_pkg_sub_serial++; atomic_store_explicit(&g_sub_serial_pub, g_sub_serial, memory_order_relaxed); g_seg = 0; g_seg_work = 0; g_vis_need = 1; g_fb_tiled_bar = 0; g_pass_swrite = g_pass_swst = 0;   // until its first samples-passed reset or report (vis_need_scan)
    big_retired_chunks_flush();   // buffer-backed textures over chunks retired by lengthening or fallback promotion
    { void nvn_shadow_sync(void); void nvn_shadow_sub_begin(uint64_t, uint64_t); uint64_t nvn_shadow_trim(uint64_t, uint64_t, uint64_t);
      nvn_shadow_sync();   // CPU writes behind per-run shadowed sparse mappings, before any texture or shader read of this submission
      if ((g_sub_serial & 63) == 0) (void)nvn_shadow_trim(g_done, g_sub_serial, 256);   // reclaim idle completed shadow page snapshots
      nvn_shadow_sub_begin(g_fence + 1, g_sub_serial); }
    treg_sparse_notes();   // sparse mappings, run replacements, shadow syncs, and physical writes made before this submission
    int pkg_kept_full = 0;
    if (g_pkg_kept) {
        g_pkg_kept = 0;
        if (g_npkg_kept < 0) {
            nvn_dirty_touch();
            pkg_kept_full = 1;
        } else {
            for (int i = 0; i < g_npkg_kept; i++) own_note(g_pkg_kept_sers[i]);
        }
        g_npkg_kept = 0;
    }
    seg_clk_put(g_sclk); g_sclk = NULL;
    pkg_hot_edges_poll();
    treg_sampled_pkg_notes(pkg_kept_full);
    movie_kept_flush();
    sub_cut_begin();
    defer_drain();
    vspan_drain_sub_begin();
    rh_trim();
    pm_probe_sync();   // advance g_pm_probe_tu only once a complete mark-ON frame has finished on the GPU
    tu_clock_tick();   // advance g_tu_now before mem_trim and periodic sweeps
    mem_trim();   // memory pressure asked for one (mem_pressure_event); runs before periodic passes so a pressure trim sees dead targets directly instead of racing the 1 s periodic pass
    tu_tick();   // the render targets drawn over since their last use go, once a second
    spare_trim(0, NULL);   // packaged textures' spares no re-upload took
    movie_trim(0);   // idle direct-upload movie staging buffers
    wt_trim(0);      // idle WriteTexels sub-region staging slabs
    pkg_sweep();   // small devices, or while OS memory pressure stays elevated: uploaded textures idle for PKG_IDLE_DS
    pso_cache_tick();   // two-generation rotation for archive-backed pipelines (bounds live GPU slabs and footprint)
    mtl_prepare();   // done by then in the submit entry; the replay tool (nvn_replay) reaches it here
    warm_claim();
    if (g_cb) MDIE("submit re-entered");
    if (!atomic_load(&g_sub_thread_set) || !pthread_equal(g_sub_thread, pthread_self())) nvn_dirty_own_thread();
    g_sub_thread = pthread_self(); atomic_store(&g_sub_thread_set, 1);
    defer_set_fence_fn(mtl_defer_fence);
    up_idle_release();
    atomic_store(&g_last_commit_error, 0);
    g_sub_pool = objc_autoreleasePoolPush();
    atomic_store(&g_sub_open, g_fence + 1); atomic_thread_fence(memory_order_seq_cst);   // before any pool lookup of this submission (pool_gone_release); only this thread moves g_fence
    g_cb = rec_cb_new();
    // Do not wait for the GPU mid-frame (hot real device: with a fixed rotation of 3, when the GPU cannot keep up every frame blocks here, and the submit thread runs at low frequency after waking, instruction count −18% but CPU time +49%):
    // pick an allocator whose Metal commit feedback has completed (g_fb_done); if all are in use create a new one; only at the cap wait for the oldest one. How far ahead it runs is bounded by the wait where the game acquires the swapchain texture, same as the old interface.
    int alloc_i = -1; uint64_t fb_done = atomic_load_explicit(&g_fb_done, memory_order_acquire), alloc_frame = atomic_load(&g_cur_frame);
    int alloc_share = g_alloc_used && g_alloc_frame == alloc_frame && g_alloc_shared < ALLOC_SHARE && allocprof_level() != 2;
    if (alloc_share) alloc_i = g_alloc_cur;
    for (int i = 0; alloc_i < 0 && i < g_alloc_n; i++) if (g_alloc_fence[i] <= fb_done) { alloc_i = i; break; }
    if (alloc_i < 0 && g_alloc_n < ALLOC_MAX) { NSError *ae = nil; MTL4CommandAllocatorDescriptor *ad = [MTL4CommandAllocatorDescriptor new];
        ad.label = [NSString stringWithFormat:@"nvn-mtl allocator %d", g_alloc_n];
        g_alloc4[g_alloc_n] = [g_dev newCommandAllocatorWithDescriptor:ad error:&ae]; if (!g_alloc4[g_alloc_n]) MDIE("failed to create a new MTL4CommandAllocator: %s", ae.localizedDescription.UTF8String);
        alloc_i = g_alloc_n++; g_alloc_grown++; }
    if (alloc_i < 0) { alloc_i = 0; for (int i = 1; i < g_alloc_n; i++) if (g_alloc_fence[i] < g_alloc_fence[alloc_i]) alloc_i = i; g_alloc_waits++; mtl_wait_at(g_alloc_fence[alloc_i], UINT64_MAX, WS_ALLOC); }
    if (allocprof_level() == 2) {   // Metal commit feedback is done with this allocator (picked free, or waited for): what it holds is the last submission encoded with it
        if (g_alloc4[alloc_i].allocatedSize) { uint64_t z = g_alloc4[alloc_i].allocatedSize; g_cm_sub_n++; g_cm_sub_sum += z; if (z > g_cm_sub_max) g_cm_sub_max = z;
            int hb = 0; while (hb < 6 && z >= (4ull << 20) << hb) hb++; g_cm_hist[hb]++; }
        { uint64_t ne = g_cm_enc - g_cm_enc0, nd = g_cm_mdraws - g_cm_mdraws0, zz = g_alloc4[g_alloc_cur] ? g_alloc4[g_alloc_cur].allocatedSize : 0;   // the submission just ended was encoded with the previous allocator
          if (zz > g_cm_big_z) { g_cm_big_z = zz; g_cm_big_enc = ne; g_cm_big_draws = nd; } g_cm_enc0 = g_cm_enc; g_cm_mdraws0 = g_cm_mdraws; }
        [g_alloc4[alloc_i] reset];   // return storage shmem to the pool explicitly before releasing the allocator
        g_alloc4[alloc_i] = [g_dev newCommandAllocatorWithDescriptor:[MTL4CommandAllocatorDescriptor new] error:nil]; g_cm_last = 0;
    }
    g_alloc_cur = alloc_i;
    if (alloc_share) { g_alloc_shared++; g_alloc_shares++; }
    else { [g_alloc4[alloc_i] reset]; g_alloc_frame = alloc_frame; g_alloc_shared = 1; g_alloc_used = 1; }
    [g_cb beginCommandBufferWithAllocator:g_alloc4[alloc_i]];
    ts_sub_begin();
    g_commit_blocks = [NSMutableArray array];
    bcp_img_seen_scan();
    // The overflow buffer created when the previous submission ran out of slots (see g_vis_n >= VIS_SLOTS): retire it. It used to be just cleared here and stayed in the residency set for good (from d2r-mobile 2eb575877)
    if (g_vis && !vis_in_ring(g_vis)) defer_obj_release(g_vis);
    g_npost = 0; g_vis = nil; g_vis_n = 0; g_vis_cur = -1; pend_reset();
    g_b2b_n = 0; g_b2b_over = 0; g_b2b_notes_pend = 0;   // copies made outside mtl_exec (tests) keep only their completion stamp
    g_vis_ring_i = -1;   // its visibility buffer is taken by its first pass that counts samples (vis_take)
    void arena_begin(void); arena_begin();
    if (atomic_load_explicit(&g_wt_pending, memory_order_acquire)) wt_flush_pending();
}

static void rp_end_at(const char *fn, int line);
// Every render pass end names its call site in a pass dump (E <pass> pass ends in <function>:<line>): a pass that ends with no record of its own was found only by reading the code (Splatoon Raiders'
// third boss stage, about 1,500 one-draw passes a frame on its ink map, dm/games/0400380020056000/README.md). The line is in the file that holds the function (this one or an .inc it includes), at the build the log came from
#define rp_end() rp_end_at(__func__, __LINE__)
static void geo_mesh_flush_pass(void);   // a waiting run of mesh draws is drawn before its pass ends (nvn_geometry.inc)
// Metal 4 conservative barriers (first version): a consumer barrier at the start of an encoder (all prior work → this encoder) and a producer barrier at the end (this encoder and earlier → later encoders).
// Only the one at the start is not enough: t_rt_range 'pass 1 → pass 2 → copy' read back black, and after adding the end barrier it is 19/19. Old-queue encoders (upload / diagnostics / present) do not go through these barriers.
// Open-render-pass state: live only while g_enc != nil and cleared in one shot by rp_state_reset()
// at rp_end_at() / rp_begin_ex_() so pass-end and pass-begin cannot drift or leak stale flags.
typedef struct {
    int mode;               // rp_begin_ex clear_only mode (0 all attachments, 1 clears only)
    int clear_relaxed;      // open clear-only pass began after a relaxed end
    int mesh_table;         // render encoder has shared vertex table bound to its mesh stage
    int geo_nocolor;        // open pass omits colour attachments for a geometry pass
    int dual_c0;            // open pass is dual-source colour-0-only
    int rt_merged;          // open pass continued a same-target SetRenderTargets
    int rt_sub;             // open pass carries extra trailing targets beyond R.rt (rt_super)
    int rt_sub_ever;        // open pass entered a leading-target subset at least once
    p_set_rt rt_super;      // full targets of the open pass while rt_sub is active
    int sm_pass, sm_lo, sm_hi, sm_cur, sm_applied;   // slice-merged pass: layers lo..hi, current layer, applied offset (-1 none)
    int fsp_pass, fsp_n, fsp_phys;                   // face-split pass: active, target count, physical attachment index
    uint8_t fsp_layer[8];                            // face-split target i -> layer offset
    int vis, has_vis;       // visibility count mode (0 off / slot + 1) and whether visibility buffer is attached
    int ad_relaxed, ad_flushed;   // relaxed pass entry; alias flush already encoded in this pass
    uint32_t ad_mask;       // attached slot mask for g_ad_pd (re-noted after mid-pass flush)
    uint64_t draw_copy_ib;  // deferred index-buffer copy target for the open pass
    int vbar;               // open pass used an in-pass vertex-stage barrier (order_draw / DM_NVN_VBAR_PASS)
    int order;              // ordering barriers arrived after non-writing draws (1 primitives, 2 fragments)
    int late_res;           // open pass has a draw reading memory in a stage after the vertex stage
    int vdraws;             // draws since last vertex-stage barrier (bit 0 vertex, bit 1 task/mesh)
    uint16_t att_wrote;     // planes cleared or written in this pass (FB_DS_* bits, colour slot k at bit k + 2)
    uint16_t unused_dc;     // attachments (0..7 color, 8 depth, 9 stencil) opened with MTLLoadActionDontCare by pass_unused_load_mask; any draw or clear touching one splits the pass first
    uint32_t ds_dw, ds_dh;  // far corner of draws that wrote depth in this pass (for ds_cc)
    uint32_t ds_sw, ds_sh;  // far corner of draws that wrote stencil in this pass (for ds_cc)
    double ds_cval_d;       // depth clear value if ds_cc_cl & 1
    uint32_t ds_cval_s;     // stencil clear value if ds_cc_cl & 2
    uint8_t ds_cc_cl;       // bit 0: depth cleared; bit 1: stencil cleared; bit 2: cc_elig (committed in sd_finish when stored)
    uint8_t ds_whole;       // pass touched via rp_begin() (whole-target caller): any depth/stencil write dirties the full target
    MTLClearColor col_cc_val[8];
    uint8_t col_cc_cl;      // bit i: eligible private 2D color attachment i cleared whole (committed in sd_finish when no draws ran)
} nvn_rp_state_t;
static nvn_rp_state_t g_rp;
static uint64_t g_order_vbar;   // ordering barriers kept inside the pass as a vertex-to-vertex barrier (prog_swrites)
static void img_fit_upgrade(void); static int g_imfit_npend;   // textures an image slot needs a format view of (img_fit), upgraded before the next draw pass opens
static uint64_t g_prim_mid;   // deferred ORDER_PRIMITIVES barriers flushed before a pre-fragment texture/image/write draw (ad_draw)
#define GAME_BARRIER_FULL (NVN_BARRIER_ORDER_PRIMITIVES_BIT | NVN_BARRIER_ORDER_INDIRECT_DATA_BIT)   // the bits that order earlier work before later vertex or indirect fetch: the next draw pass takes the full barrier (barrier_game)
static uint64_t g_bar_skip, g_bar_full;            // draw passes begun without / with the consumer barrier (DM_NVN_BARRIER=game)
static int barrier_prim_on(void) { static int v = -1; if (v < 0) { v = sw_mode("DM_NVN_BARRIER_PRIM", 1); if (v != 1) MLOG("DM_NVN_BARRIER_PRIM=%s: ORDER_PRIMITIVES %s", getenv("DM_NVN_BARRIER_PRIM"), v ? "alternates with the DM_AB phases" : "always takes a full entry barrier"); } return sw_on(v); }
static void gp_end(id e);
// An encoder's end barrier flushes to the device coherence point only. MTL4VisibilityOptionResourceAlias (aliased virtual addresses: overlapping large-pool chunks, image family heaps,
// resource_vis) costs a command allocator about 100 KB per encoder on the end barrier (barrierAfterStages:beforeQueueStages:) and nothing on the start barrier, measured on an M3 Pro:
// 600 render passes took 88.5 MB with it on both, 27.7 MB with it on the start barrier alone. Ocarina of Time's forest submissions of 600-1,400 encoders took 35-85 MB each, and the
// main submission's 8 allocators kept 36-80 MB each. Every encoder this host opens on the main command buffer starts with a barrier carrying resource_vis() (the draw passes, enc_r_begin,
// enc_c_begin, blit_open, and the scaler's own before MetalFX), which waits for all earlier work and then flushes the aliases, so the flush for an encoder's writes still comes before
// any later encoder reads them. A copy encoder that wrote through an aliased buffer address (g_blit_alias) keeps the alias flush on its end barrier as well
static int sw_mode(const char *name, int dflt); static inline int sw_on(int m);
static __unsafe_unretained id g_cb_enc;   // currently open encoder on g_cb (nil when none); guards tex_zero_main against local encoders (nvn_geometry.inc, nvn_tess.inc, g_tf_enc)
static inline void m4_end(id e) {
    gp_end(e);
    MTL4VisibilityOptions vis = e == g_blit && g_blit_alias ? blit_vis() : MTL4VisibilityOptionDevice; if (e == g_blit) g_blit_alias = 0;
    if ([e conformsToProtocol:@protocol(MTL4CommandEncoder)]) [(id<MTL4CommandEncoder>)e barrierAfterStages:MTLStageAll beforeQueueStages:MTLStageAll visibilityOptions:vis];
    [e endEncoding]; if (e == g_cb_enc) g_cb_enc = nil; g_last_end_relaxed = 0; g_prim_pend = 0; g_rp_wrote_buf = 0; rpw_clear(); cm_enc_mark(-1);
}
// Encoders on command buffers other than g_cb (g_up_cb, present, DLSS encode_scaler): ending them must not mutate g_cb's relaxed/barrier/encoder/profiler state.
static inline void m4_end_local(id e) {
    if ([e conformsToProtocol:@protocol(MTL4CommandEncoder)]) [(id<MTL4CommandEncoder>)e barrierAfterStages:MTLStageAll beforeQueueStages:MTLStageAll visibilityOptions:MTL4VisibilityOptionDevice];
    [e endEncoding];
}
// DM_NVN_BARRIER=game (default): draw passes are ordered by the game's own barriers. A draw pass ends with a barrier from its vertex and fragment stages to the fragment, compute and copy stages of
// later work, so the next pass's vertex work can overlap this pass's fragments (with DM_NVN_BARRIER=full every pass waited for the previous one to finish completely: about 350 passes a frame in Breath of
// the Wild). The next draw pass adds the full consumer barrier when the game's barriers since the last one ordered primitives or indirect data (GAME_BARRIER_FULL: later vertex, task, mesh or indirect
// fetch after earlier work; ORDER_FRAGMENTS and the invalidations get the relaxed end barrier, and a vertex-stage texture read of an earlier pass's target gets its own barrier, g_rpw), or when anything other than a draw pass ran in between (compute, copies and uploads
// keep their full barriers). The end barrier flushes to the device only; while aliases exist (resource_vis) the next pass, if it skips the full barrier, flushes them in a start barrier before its
// fragment stage, which costs no allocator memory (see m4_end). Vertex-stage buffer reads of the previous pass's results without a primitive barrier change order.
// DM_NVN_BARRIER=full waits for all earlier GPU work; ab... alternates game and full with the DM_AB phases (measurement)
static int sw_mode(const char *name, int dflt); static inline int sw_on(int m);
static int barrier_game(void) { static int v = -1; if (v < 0) { const char *e = getenv("DM_NVN_BARRIER"); v = e && !strncmp(e, "ab", 2) ? sw_mode("DM_NVN_BARRIER", 0) : e ? !strcmp(e, "game") : 1; if (e || v != 1) MLOG("DM_NVN_BARRIER=%s: %s", e ? e : "full", v ? "draw passes are ordered by the game's own barriers (fragment work still has barriers between passes; vertex work may overlap the previous pass's fragments)" : "every draw pass waits for all earlier GPU work"); } return sw_on(v); }
// The alias flush where it is needed (T-225). While aliases exist (resource_vis), a draw pass that skips the full barrier begins with the alias flush, a consumer barrier before its
// fragment stage with ResourceAlias. On Apple GPUs that option makes the barrier wait like a full one, whatever stages it names: no vertex work of the pass runs beside the previous
// pass's fragments (bench and traced Ocarina of Time frames, Kokiri: 0.02 ms of vertex beside fragment a frame with it, 0.57 without). So a relaxed pass flushes only when it, or a
// draw in it, may touch memory that another resource wrote since the last flush. The set: a heap the host placed textures in (image families, recycled heaps, storage pairs; keyed
// by the MTLHeap, so a heap's next tenant counts as another texture) is dirty once a draw pass has an attachment on it that it may store, with the texture that did; an attachment
// that is buffer-backed (bytes of a pool buffer, chunked pools overlapping) or sparse, and a draw whose program has a writable storage image, storage buffer or global-memory
// binding, make everything dirty. A pass flushes at its entry when an attachment lies on a dirty heap through another texture (read or overwrite) or everything is dirty; a draw
// flushes before itself when any active stage's slot texture does, or when any active stage reads resources the host cannot name here (handles, arrays, pools) while anything is dirty.
// Both entry and mid-pass alias flushes target MTLStageAll so pre-fragment stages (vertex, object, mesh) and fragment stages all see the flushed aliased writes once g_ad_flushed is set.
// A flush, and any full barrier (every compute, copy and upload encoder ends the relaxed run, so the next pass takes one), empties the set. Writers outside draw passes are covered
// by that full barrier, which carries resource_vis. DM_NVN_ALIAS_SCOPE=0 flushes at every relaxed pass as before (ab: alternated with the DM_AB phases)
static struct { void *owner, *tex; } g_ad[32]; static int g_ad_n, g_ad_all = 1;
static uint64_t g_ad_need, g_ad_free, g_ad_wr, g_ad_imgw, g_ad_over, g_ad_skipped, g_ad_sbufw, g_ad_gmemw, g_ad_bufatt, g_ad_mid, g_ad_mid_bl;   // relaxed passes that need / do not need the flush; passes that dirtied a heap; draws writing a storage image; set overflows; barriers left out; draws writing a storage buffer / global memory; stores to buffer-backed or sparse attachments; mid-pass flushes by a slot texture / by what the host cannot name
static MTL4RenderPassDescriptor *g_ad_pd;   // the open draw pass's descriptor (cleared with g_rp in rp_state_reset)
enum { AD_MASK_COLOR = 0xffu, AD_MASK_RESOLVE = 0xff00u, AD_MASK_DEPTH = 1u << 16, AD_MASK_STENCIL = 1u << 17, AD_MASK_ALL = (1u << 18) - 1u };
static void ad_dump(MTL4RenderPassDescriptor *d, int need, int relaxed);
static inline void ad_sync_ext(void) {
    if (__builtin_expect(atomic_load_explicit(&g_ad_ext_dirty, memory_order_relaxed), 0) &&
        atomic_exchange_explicit(&g_ad_ext_dirty, 0, memory_order_acquire))
        g_ad_all = 1;
}
static inline void *ad_owner(id<MTLTexture> t0, void **base) {   // the heap a texture (or the texture a view is of) was placed in, and that texture; a single-tenant recycled heap cannot alias another live texture
    id<MTLTexture> t = t0;
    while (t.parentTexture) t = t.parentTexture;
    if (!t) return NULL;
    id<MTLHeap> h = t.heap; if (!h) return NULL;
    NvRecycledHeap *rh = objc_getAssociatedObject(t, &g_rh_owner_key);
    if (rh && !atomic_load_explicit(&rh->aliased, memory_order_acquire)) return NULL;
    *base = (__bridge void *)t; return (__bridge void *)h;
}
static inline void ad_clear(void) { g_ad_n = 0; g_ad_all = 0; }
static int ad_pass(MTL4RenderPassDescriptor *d, uint32_t mask) {   // 1: this pass needs the alias flush at its entry. Its own writes are noted by ad_note, after the caller's flush decision
    ad_sync_ext();
    int need = g_ad_all;
    for (uint32_t m = mask & AD_MASK_ALL; m && !need && g_ad_n; m &= m - 1) {
        int k = __builtin_ctz(m);
        id<MTLTexture> t = k < 8 ? d.colorAttachments[k].texture : k < 16 ? d.colorAttachments[k - 8].resolveTexture : k == 16 ? d.depthAttachment.texture : d.stencilAttachment.texture;
        void *base = NULL, *o = ad_owner(t, &base); if (!o) continue;
        for (int i = 0; i < g_ad_n; i++) if (g_ad[i].owner == o && g_ad[i].tex != base) need = 1; }
    return need;
}
static void ad_note(MTL4RenderPassDescriptor *d, uint32_t mask) {
    int wrote = 0;
    for (uint32_t m = mask & AD_MASK_ALL; m; m &= m - 1) { int k = __builtin_ctz(m); id<MTLTexture> t; MTLStoreAction sa;
        if (k < 8) { MTLRenderPassColorAttachmentDescriptor *a = d.colorAttachments[k]; t = a.texture; sa = a.storeAction; }
        else if (k < 16) { t = d.colorAttachments[k - 8].resolveTexture; sa = MTLStoreActionStore; }
        else if (k == 16) { MTLRenderPassDepthAttachmentDescriptor *a = d.depthAttachment; t = a.texture; sa = a.storeAction; }
        else { MTLRenderPassStencilAttachmentDescriptor *a = d.stencilAttachment; t = a.texture; sa = a.storeAction; }
        if (!t || sa == MTLStoreActionDontCare) continue;
        { int bb = t.isSparse; id<MTLTexture> u = t; while (u && !bb) { bb = u.buffer != nil || u.isSparse; u = u.parentTexture; }
          if (bb) { g_ad_all = 1; g_rp_wrote_buf = 1; g_ad_bufatt++; wrote = 1; continue; } }
        void *base = NULL, *o = ad_owner(t, &base); if (!o) continue;
        int i = 0; for (; i < g_ad_n; i++) if (g_ad[i].owner == o) break;
        if (i < g_ad_n) { if (g_ad[i].tex != base) g_ad[i].tex = NULL; }   // two textures of one heap written since the last flush: any access to it needs the flush
        else if (g_ad_n < 32) { g_ad[g_ad_n].owner = o; g_ad[g_ad_n].tex = base; g_ad_n++; }
        else { g_ad_all = 1; g_ad_over++; }
        wrote = 1; }
    g_ad_wr += wrote;
}
static void rpw_note(MTL4RenderPassDescriptor *d, uint32_t mask) {
    if (!d || g_rpw_all) return;
    for (uint32_t m = mask & AD_MASK_ALL; m && !g_rpw_all; m &= m - 1) {
        int k = __builtin_ctz(m); id<MTLTexture> t; MTLStoreAction sa;
        if (k < 8) { MTLRenderPassColorAttachmentDescriptor *a = d.colorAttachments[k]; t = a.texture; sa = a.storeAction; }
        else if (k < 16) { t = d.colorAttachments[k - 8].resolveTexture; sa = MTLStoreActionStore; }
        else if (k == 16) { MTLRenderPassDepthAttachmentDescriptor *a = d.depthAttachment; t = a.texture; sa = a.storeAction; }
        else { MTLRenderPassStencilAttachmentDescriptor *a = d.stencilAttachment; t = a.texture; sa = a.storeAction; }
        if (!t || sa == MTLStoreActionDontCare) continue;
        id<MTLTexture> root = t; while (root.parentTexture) root = root.parentTexture;
        rpw_add((__bridge void *)root);
    }
}
static int alias_scope(void) { static int v = -1; if (v < 0) { v = sw_mode("DM_NVN_ALIAS_SCOPE", 1); if (v != 1) MLOG("DM_NVN_ALIAS_SCOPE=%s: the alias flush %s", getenv("DM_NVN_ALIAS_SCOPE"), v ? "alternates with the DM_AB phases" : "begins every relaxed draw pass"); } return v; }
void mtl_barrier_stats(uint64_t *skip, uint64_t *full) { *skip = g_bar_skip; *full = g_bar_full;
    static uint64_t pn, pf, pw, pi, po, ps, psb, pgm, pba, pmi, pmb;
    if (g_ad_need != pn || g_ad_free != pf || g_ad_mid != pmi || g_ad_mid_bl != pmb)
        MLOG("[alias] relaxed draw passes since the last line: %llu flush at entry, %llu do not (%llu flushes left out); mid-pass flushes %llu by a slot texture, %llu by what the host cannot name; writers: passes storing to a heap or aliased attachment %llu (buffer-backed or sparse %llu), draws writing a storage image %llu, a storage buffer %llu, global memory %llu; set overflows %llu",
             (unsigned long long)(g_ad_need - pn), (unsigned long long)(g_ad_free - pf), (unsigned long long)(g_ad_skipped - ps), (unsigned long long)(g_ad_mid - pmi), (unsigned long long)(g_ad_mid_bl - pmb), (unsigned long long)(g_ad_wr - pw), (unsigned long long)(g_ad_bufatt - pba),
             (unsigned long long)(g_ad_imgw - pi), (unsigned long long)(g_ad_sbufw - psb), (unsigned long long)(g_ad_gmemw - pgm), (unsigned long long)(g_ad_over - po));
    pn = g_ad_need; pf = g_ad_free; pw = g_ad_wr; pi = g_ad_imgw; po = g_ad_over; ps = g_ad_skipped; psb = g_ad_sbufw; pgm = g_ad_gmemw; pba = g_ad_bufatt; pmi = g_ad_mid; pmb = g_ad_mid_bl; }
uint64_t mtl_cut_count(void);
// DM_NVN_GPUPROF=first frame[-last frame] (diagnostic): GPU time of every encoder of the main command buffers in those frames. A relaxed timestamp is written into a counter heap when an
// encoder begins (before its first draw or dispatch) and when it ends (after its fragment stage); nothing is serialized beyond the barriers the replay already sets, so the frame runs
// as usual. Printed as "[gpuprof]" lines once the frame's last command buffer completes: one per encoder, then a frame line with the render and compute / copy time, the attachment
// traffic and the span from the first start to the last end. dm/tools/gpuprof.py sums them by pass shape.
// DM_NVN_GPUPROF=every:<n> profiles one frame in every n (frames that are multiples of n), each reported on its own: for a device run whose scene cannot be timed to a frame number.
// A render pass line also gives what it loaded and stored of its attachments (KB, the bandwidth ledger's view: DontCare stores are not counted) and the Metal pixel formats of
// colour attachment 0 and of the depth / stencil attachment (0: none)
enum { GP_MAX = 4096, GP_ENC_CHUNK = GP_MAX / 2, GP_HEAPS = 8, GP_ENC_MAX = GP_HEAPS * GP_ENC_CHUNK, GP_SLOTS = 4 };   // each heap holds GP_MAX timestamps (GP_ENC_CHUNK encoders); GP_HEAPS chains up to 16,384 encoders per frame; GP_SLOTS rotates heaps so every:1 profiles consecutive frames from encoder 0
typedef struct { char kind; uint16_t w, h; uint8_t nc, depth, loads; uint32_t draws, seg; uint64_t pass; uint32_t ld_kb, st_kb; uint16_t cfmt, dfmt; uint64_t cpu_begin, cpu_end; } gp_lab;   // seg: the command buffer (segment) of the submission it is in
typedef struct { id<MTL4CounterHeap> heaps[GP_HEAPS]; int heaps_used; _Atomic int busy; } gp_slot;   // busy: a completion report has not finished reading this slot's heaps yet
static gp_slot g_gp_slots[GP_SLOTS]; static int g_gp_slot = -1, g_gp_last_slot = -1;
static gp_lab *g_gp_lab; static int g_gp_lab_cap;
static int g_gp_n, g_gp_dropped, g_gp_state, g_gp_cur = -1; static long g_gp_f0 = -2, g_gp_f1, g_gp_every; static uint64_t g_gp_frame, g_gp_skip_frame;   // g_gp_skip_frame: frame skipped at its start because every slot was busy (never start mid-frame)
static const void *g_gp_e;   // the encoder g_gp_cur belongs to: guard gp_end against any non-profiled encoder ending while a profiled pass is open (#531)
static double g_gp_min_ms = -1; static uint64_t g_gp_quiet, g_gp_reported;
static pthread_mutex_t g_gp_rep_mu = PTHREAD_MUTEX_INITIALIZER;
static uint64_t g_bw_load, g_bw_store, g_gp_bw_l0, g_gp_bw_s0;   // the bandwidth ledger (defined with the pass statistics below) and its values at the last render pass end
static uint64_t g_stat_pass, g_stat_draw; static uint32_t g_seg; static uint32_t g_gp_copies, g_gp_disp, g_gp_ubd;   // copies / dispatches encoded (for the compute encoders' labels)
static int gp_active(void) {
    if (__builtin_expect(g_gp_f0 == -1, 1)) return 0;
    if (g_gp_f0 == -2) { const char *e = getenv("DM_NVN_GPUPROF");
        if (e && !strncmp(e, "every:", 6)) { g_gp_every = atol(e + 6); g_gp_f0 = g_gp_every > 0 ? 0 : -1; if (g_gp_every > 0) MLOG("DM_NVN_GPUPROF: one frame in every %ld profiled", g_gp_every); }
        else { g_gp_f0 = e ? atol(e) : -1; g_gp_f1 = e && strchr(e, '-') ? atol(strchr(e, '-') + 1) : g_gp_f0; }
        if (g_gp_f0 < 0) return 0; }
    long f = (long)atomic_load(&g_cur_frame);
    if (g_gp_every > 0) return f > 0 && f % g_gp_every == 0;
    return f >= g_gp_f0 && f <= g_gp_f1;
}
static void gp_report(int slot, int heaps_used, int n, int dropped, gp_lab *lab, uint64_t frame);
static void gp_periodic_finish(void) {   // on the submit thread, before the next frame's first encoder can touch the slot
    if (!g_gp_every || g_gp_state != 1 || g_gp_slot < 0 || g_gp_frame == atomic_load(&g_cur_frame)) return;
    int slot = g_gp_slot, hu = g_gp_slots[slot].heaps_used, n = g_gp_n, dropped = g_gp_dropped;
    gp_lab *lab = malloc(sizeof *lab * (size_t)(n ? n : 1)); if (n && lab) memcpy(lab, g_gp_lab, sizeof *lab * (size_t)n);
    uint64_t frame = g_gp_frame;
    g_gp_state = 0; g_gp_slot = -1; g_gp_n = 0; g_gp_dropped = 0; g_gp_cur = -1; g_gp_e = NULL;
    atomic_store_explicit(&g_gp_slots[slot].busy, 1, memory_order_release);
    static MTLSharedEventListener *listener; if (!listener) listener = [MTLSharedEventListener new];
    // g_fence covers all submissions of the sampled frame. No GPU wait or extra command buffer is needed, including for every:1.
    [g_ev notifyListener:listener atValue:g_fence block:^(id<MTLSharedEvent> event, uint64_t value) { (void)event; (void)value; gp_report(slot, hu, n, dropped, lab, frame); }];
}
static id<MTL4CounterHeap> g_ts_heap; static int g_ts_pend = -1;   // ts_on; pend: the boundary the next encoder writes (ts_stamp)
static void gp_begin(id e, char kind, MTL4RenderPassDescriptor *d) {   // right after an encoder of the main command buffer is made
    g_seg_work = 1;
    if (g_ts_pend >= 0) { NSUInteger slot = (NSUInteger)g_ts_pend; g_ts_pend = -1;
        if (kind == 'R') [(id<MTL4RenderCommandEncoder>)e writeTimestampWithGranularity:MTL4TimestampGranularityRelaxed afterStage:MTLRenderStageVertex intoHeap:g_ts_heap atIndex:slot];
        else [(id<MTL4ComputeCommandEncoder>)e writeTimestampWithGranularity:MTL4TimestampGranularityRelaxed intoHeap:g_ts_heap atIndex:slot]; }
    gp_periodic_finish();
    if (!gp_active() || g_gp_state == 2) return;
    uint64_t f = atomic_load(&g_cur_frame);
    if (!g_gp_state) {
        if (g_gp_every > 0 && g_gp_skip_frame == f) return;   // an earlier encoder of this frame found every slot busy: skip the whole frame instead of starting mid-frame
        int free_s = -1;
        for (int k = 0; k < GP_SLOTS; k++) { int cand = (g_gp_last_slot + 1 + k) % GP_SLOTS;
            if (!atomic_load_explicit(&g_gp_slots[cand].busy, memory_order_acquire)) { free_s = cand; break; } }
        if (free_s < 0) { if (g_gp_every > 0) g_gp_skip_frame = f; return; }
        g_gp_slot = free_s; g_gp_last_slot = free_s; g_gp_slots[free_s].heaps_used = 0;
        g_gp_state = 1; g_gp_n = 0; g_gp_dropped = 0; g_gp_frame = f;
    }
    if (g_gp_slot < 0) return;
    if (g_gp_dropped || g_gp_n >= GP_ENC_MAX) { g_gp_dropped++; return; }
    int hi = g_gp_n / GP_ENC_CHUNK, lo = g_gp_n % GP_ENC_CHUNK;
    gp_slot *sl = &g_gp_slots[g_gp_slot];
    if (hi >= sl->heaps_used) {
        if (!sl->heaps[hi]) {
            MTL4CounterHeapDescriptor *hd = [MTL4CounterHeapDescriptor new]; hd.type = MTL4CounterHeapTypeTimestamp; hd.count = GP_MAX; NSError *er = nil;
            sl->heaps[hi] = [g_dev newCounterHeapWithDescriptor:hd error:&er];
            if (!sl->heaps[hi]) {
                if (hi == 0) { MLOG("[RED] GPUPROF: no counter heap: %s", er.description.UTF8String); g_gp_f0 = -1; g_gp_state = 0; g_gp_slot = -1; return; }
                g_gp_dropped++; return;
            }
        }
        [sl->heaps[hi] invalidateCounterRange:NSMakeRange(0, GP_MAX)];
        sl->heaps_used = hi + 1;
    }
    if (g_gp_n >= g_gp_lab_cap) {
        int ncap = g_gp_lab_cap ? g_gp_lab_cap * 2 : GP_ENC_CHUNK;
        if (ncap > GP_ENC_MAX) ncap = GP_ENC_MAX;
        gp_lab *nl = realloc(g_gp_lab, sizeof *g_gp_lab * (size_t)ncap);
        if (!nl) { g_gp_dropped++; return; }
        g_gp_lab = nl; g_gp_lab_cap = ncap;
    }
    gp_lab l = {kind, 0, 0, 0, 0, 0, kind == 'R' ? (uint32_t)g_stat_draw : g_gp_copies, g_seg, g_stat_pass, 0, 0, 0, 0, commit_now(), 0}; if (kind != 'R') { l.w = (uint16_t)g_gp_disp; l.h = (uint16_t)g_gp_ubd; }
    if (d) { for (int i = 0; i < 8; i++) { MTLRenderPassColorAttachmentDescriptor *c = d.colorAttachments[i]; if (!c.texture) continue;
            if (!l.nc) l.cfmt = (uint16_t)c.texture.pixelFormat; l.nc++; l.w = (uint16_t)MAX(c.texture.width >> c.level, 1); l.h = (uint16_t)MAX(c.texture.height >> c.level, 1); l.loads += c.loadAction == MTLLoadActionLoad; }
        MTLRenderPassDepthAttachmentDescriptor *z = d.depthAttachment;
        if (z.texture || d.stencilAttachment.texture) l.dfmt = (uint16_t)(z.texture ? z.texture : d.stencilAttachment.texture).pixelFormat;
        if (z.texture) { l.depth = 1; l.w = (uint16_t)MAX(z.texture.width >> z.level, 1); l.h = (uint16_t)MAX(z.texture.height >> z.level, 1); l.loads += z.loadAction == MTLLoadActionLoad; }
        if (d.renderTargetWidth) l.w = (uint16_t)d.renderTargetWidth;
        if (d.renderTargetHeight) l.h = (uint16_t)d.renderTargetHeight; }
    g_gp_lab[g_gp_n] = l; g_gp_cur = g_gp_n; g_gp_e = (__bridge const void *)e;
    if (kind == 'R') [(id<MTL4RenderCommandEncoder>)e writeTimestampWithGranularity:MTL4TimestampGranularityRelaxed afterStage:MTLRenderStageVertex intoHeap:sl->heaps[hi] atIndex:2 * (NSUInteger)lo];
    else [(id<MTL4ComputeCommandEncoder>)e writeTimestampWithGranularity:MTL4TimestampGranularityRelaxed intoHeap:sl->heaps[hi] atIndex:2 * (NSUInteger)lo];
    g_gp_n++;
}
static void gp_end(id e) {   // right before that encoder ends
    if (g_gp_cur < 0 || (__bridge const void *)e != g_gp_e || g_gp_slot < 0) return;   // another queue's encoder: the open pass keeps its label and gets its end stamp from its own end
    int k = g_gp_cur; g_gp_cur = -1; g_gp_e = NULL; g_gp_lab[k].cpu_end = commit_now();
    int hi = k / GP_ENC_CHUNK, lo = k % GP_ENC_CHUNK;
    id<MTL4CounterHeap> heap = g_gp_slots[g_gp_slot].heaps[hi];
    if (g_gp_lab[k].kind == 'R') { g_gp_lab[k].ld_kb = (uint32_t)((g_bw_load - g_gp_bw_l0) >> 10); g_gp_lab[k].st_kb = (uint32_t)((g_bw_store - g_gp_bw_s0) >> 10); }   // since the previous pass end (rp_end); sd_finish has set the stores
    if (g_gp_lab[k].kind == 'R') g_gp_lab[k].draws = (uint32_t)g_stat_draw - g_gp_lab[k].draws; else { g_gp_lab[k].draws = g_gp_copies - g_gp_lab[k].draws; g_gp_lab[k].w = (uint16_t)(g_gp_disp - g_gp_lab[k].w); g_gp_lab[k].h = (uint16_t)(g_gp_ubd - g_gp_lab[k].h); }
    if (g_gp_lab[k].kind == 'R') [(id<MTL4RenderCommandEncoder>)e writeTimestampWithGranularity:MTL4TimestampGranularityRelaxed afterStage:MTLRenderStageFragment intoHeap:heap atIndex:2 * (NSUInteger)lo + 1];
    else [(id<MTL4ComputeCommandEncoder>)e writeTimestampWithGranularity:MTL4TimestampGranularityRelaxed intoHeap:heap atIndex:2 * (NSUInteger)lo + 1];
}
static void gp_report(int slot, int heaps_used, int n, int dropped, gp_lab *lab, uint64_t frame) {   // the frame's last command buffer has completed
    pthread_mutex_lock(&g_gp_rep_mu);
    uint64_t *t = n ? calloc((size_t)n * 2, sizeof *t) : NULL;
    int ok = !n || (t != NULL && lab != NULL);
    for (int hi = 0; hi < heaps_used && ok; hi++) {
        int cnt = n - hi * GP_ENC_CHUNK; if (cnt > GP_ENC_CHUNK) cnt = GP_ENC_CHUNK;
        if (cnt <= 0) break;
        NSData *r = [g_gp_slots[slot].heaps[hi] resolveCounterRange:NSMakeRange(0, 2 * (NSUInteger)cnt)];
        if (!r.bytes || r.length < 2 * (NSUInteger)cnt * sizeof(uint64_t)) { ok = 0; break; }
        memcpy(t + (size_t)hi * GP_MAX, r.bytes, 2 * (size_t)cnt * sizeof(uint64_t));
    }
    atomic_store_explicit(&g_gp_slots[slot].busy, 0, memory_order_release);
    if (!ok) { free(t); free(lab); pthread_mutex_unlock(&g_gp_rep_mu); return; }
    double tick_ns = 1e9 / (double)[g_dev queryTimestampFrequency], tot[2] = {0}, sum_ms = 0; uint64_t t0 = 0, t1 = 0, ld = 0, st = 0; int np = 0, missing = 0;
    for (int i = 0; i < n; i++) { uint64_t a = t[2 * i], b = t[2 * i + 1]; if (!a || !b || b < a) { missing++; continue; }
        sum_ms += (b - a) * tick_ns / 1e6; if (!t0 || a < t0) t0 = a; if (b > t1) t1 = b; }
    double span_ms = t1 > t0 ? (t1 - t0) * tick_ns / 1e6 : 0;
    double gpu_ms = mtl_gpu_ms(frame), trig_ms = sum_ms > span_ms ? sum_ms : span_ms; if (gpu_ms > trig_ms) trig_ms = gpu_ms;
    // DM_NVN_GPUPROF_MIN=<ms> (with every:<n>): report only frames whose encoder sum, span, or GPU time reached min_ms (or that overflowed GP_ENC_MAX), plus one frame in 600 below it for comparison
    if (g_gp_min_ms < 0) { const char *e = getenv("DM_NVN_GPUPROF_MIN"); g_gp_min_ms = e ? atof(e) : 0; if (g_gp_min_ms > 0) MLOG("DM_NVN_GPUPROF_MIN: frames under %.1f ms (sum / span / GPU) are not reported (one in 600 is)", g_gp_min_ms); }
    if (g_gp_min_ms > 0 && trig_ms < g_gp_min_ms && !dropped && g_gp_quiet++ % 600) { free(t); free(lab); pthread_mutex_unlock(&g_gp_rep_mu); return; }
    uint64_t base = n && t[0] ? t[0] : t0;
    for (int i = 0; i < n; i++) { uint64_t a = t[2 * i], b = t[2 * i + 1]; if (!a || !b || b < a) continue;
        double us = (b - a) * tick_ns / 1e3, rel_us = (double)(int64_t)(a - base) * tick_ns / 1e3; const gp_lab *l = &lab[i]; tot[l->kind != 'R'] += us;
        // Separate origins: CPU timestamps are submit-thread wall time relative to the first encoder opening (-1.0 when cpu_end is missing).
        double cpu_start = (double)(int64_t)(l->cpu_begin - lab[0].cpu_begin) / 1e3;
        double cpu_us = l->cpu_end ? (double)(int64_t)(l->cpu_end - l->cpu_begin) / 1e3 : -1.0;
        if (l->kind == 'R') { np++; ld += l->ld_kb; st += l->st_kb;
            MLOG("[gpuprof] F%llu %4d %8.1f us render pass %llu %ux%u colors %u depth %u loads %u draws %u start %+.1f seg %u load %u KB store %u KB fmt %u/%u cpu start %+.1f duration %.1f us", (unsigned long long)frame, i, us, (unsigned long long)l->pass, l->w, l->h, l->nc, l->depth, l->loads, l->draws, rel_us, l->seg, l->ld_kb, l->st_kb, l->cfmt, l->dfmt, cpu_start, cpu_us); }
        else MLOG("[gpuprof] F%llu %4d %8.1f us compute / copy after pass %llu start %+.1f seg %u copies %u (uniform updates %u) dispatches %u cpu start %+.1f duration %.1f us", (unsigned long long)frame, i, us, (unsigned long long)l->pass, rel_us, l->seg, l->draws, l->h, l->w, cpu_start, cpu_us); }
    char extra[96] = ""; size_t eo = 0;
    if (dropped) eo += (size_t)snprintf(extra + eo, sizeof extra - eo, ", %d encoders dropped", dropped);
    if (missing) eo += (size_t)snprintf(extra + eo, sizeof extra - eo, ", %d without timestamps", missing);
    MLOG("[gpuprof] frame %llu: render %.2f ms, compute / copy %.2f ms over %d encoders (%d render passes, attachments load %.1f MB store %.1f MB), first start to last end %.2f ms%s", (unsigned long long)frame, tot[0] / 1e3, tot[1] / 1e3, n, np, ld / 1024.0, st / 1024.0, span_ms, extra);
    g_gp_reported++;
    free(t); free(lab); pthread_mutex_unlock(&g_gp_rep_mu);
}
static void fbd_written(id t);   // DM_NVN_FB_DEPTH_RECT: a GPU write into texture t not bounded by depth snapshot rectangles
static void fbd_pass_begin(MTL4RenderPassDescriptor *d, uint32_t att_mask, int main_pass);
static void ds_cc_inv(id t);
static void col_cc_inv(id t);
// The open helper encoder of a tessellated or geometry draw (side_render / side_compute): a vertex capture pass or a geometry kernel's encoder, held in neither g_enc nor g_blit.
// Binding its arguments can need another encoder or a GPU wait (a texture's first upload, an upgrade: gpu_read_wait commits g_cb), which ends it like the draw pass: encoding on it
// after that crashed in the driver, as the pass was still open when its command buffer was committed (The Witcher 3's water and terrain, every 10 to 40 minutes).
// Whoever binds arguments on it checks g_side_enc afterwards and binds again in a new one (side_lost)
static id g_side_enc; static void side_end(void);
static void tf_pass_end(void); static id<MTL4RenderCommandEncoder> g_tf_enc;   // the open transform feedback capture pass (nvn_feedback.inc): ended before any other encoder begins
// Clear-only passes (rp_begin_ex(1): lc_land_group, rp_flush, duplicate/dual-source clear splits) have no draws, vertex work or indirect fetch: they do not consume g_game_barrier, and when opened with g_last_end_relaxed == 0 (after MetalFX, a queue switch, compute or a copy) they end with m4_end so the next draw pass still takes its full consumer barrier.
static inline id<MTL4RenderCommandEncoder> enc_r_begin_pass_ex(MTL4RenderPassDescriptor *d, int clear_only, uint32_t att_mask) { if (g_tf_enc) tf_pass_end(); if (g_side_enc) side_end(); g_cm_enc++; cm_enc_mark(2); fbd_pass_begin(d, att_mask, 1);   // the draw passes (rp_begin_ex); see barrier_game
    id<MTL4RenderCommandEncoder> e = rec_re_begin_owned(g_cb, d); g_cb_enc = e; cm_enc_mark(0);
    int bg = barrier_game();
    if (clear_only) g_rp.clear_relaxed = g_last_end_relaxed;
    // Defer ORDER_PRIMITIVES / ORDER_INDIRECT_DATA when only plain render targets were written since the last full barrier (!g_rp_wrote_buf):
    // enc_r_end_pass already ordered all prior render-pass writes before Fragment/Dispatch/Blit, and plain render targets
    // cannot alias indirect draw buffers, so a full MTLStageAll entry barrier is unnecessary unless a draw's pre-fragment
    // stage actually reads a texture/image, performs shader/TF writes, or reads indirect draw arguments (ad_draw_ex).
    int defer_prim = !clear_only && !g_rp_wrote_buf && (g_game_barrier & GAME_BARRIER_FULL) != 0 && barrier_prim_on();
    if (g_last_end_relaxed && (clear_only || !(g_game_barrier & GAME_BARRIER_FULL) || defer_prim) && bg) { g_bar_skip++;   // ordered by the relaxed end barrier; the alias flush, when aliases exist, is a consumer barrier before this pass's fragments (see m4_end)
        if (defer_prim) g_prim_pend = 1;
        MTL4VisibilityOptions vis = resource_vis(); int need = ad_pass(d, att_mask), sc = alias_scope(), on = sc && sw_on(sc);   // see ad_pass
        ad_dump(d, need, 1);
        if (need || !on) { g_ad_need += need; g_ad_free += !need; ad_clear(); } else g_ad_free++;
        g_rp.ad_relaxed = 1; g_rp.ad_flushed = need || !on || !(vis & MTL4VisibilityOptionResourceAlias);
        if (vis & MTL4VisibilityOptionResourceAlias) { if (need || !on) { [e barrierAfterQueueStages:MTLStageAll beforeStages:MTLStageAll visibilityOptions:vis]; g_prim_pend = 0; g_rp_wrote_buf = 0; rpw_clear(); } else g_ad_skipped++; } }
    else { if (bg) ad_dump(d, 0, 0); [e barrierAfterQueueStages:MTLStageAll beforeStages:MTLStageAll visibilityOptions:resource_vis()]; g_bar_full++; ad_clear(); g_rp.ad_relaxed = 0; g_rp.ad_flushed = 1; g_prim_pend = 0; g_rp_wrote_buf = 0; rpw_clear(); }
    if (bg) { ad_note(d, att_mask); g_ad_pd = d; g_rp.ad_mask = att_mask; } else { g_ad_pd = nil; g_rp.ad_mask = 0; }
    if (!clear_only) g_game_barrier = 0;
    [e setArgumentTable:g_vt atStages:MTLRenderStageVertex]; [e setArgumentTable:g_ft atStages:MTLRenderStageFragment]; gp_begin(e, 'R', d); return e;
}
static inline id<MTL4RenderCommandEncoder> enc_r_begin_pass(MTL4RenderPassDescriptor *d) { return enc_r_begin_pass_ex(d, 0, AD_MASK_ALL); }
static inline void enc_r_end_pass(id e) {
    if (!barrier_game()) { m4_end(e); return; }
    gp_end(e); [(id<MTL4CommandEncoder>)e barrierAfterStages:MTLStageVertex | MTLStageObject | MTLStageMesh | MTLStageFragment beforeQueueStages:MTLStageFragment | MTLStageDispatch | MTLStageBlit visibilityOptions:MTL4VisibilityOptionDevice];
    [e endEncoding]; if (e == g_cb_enc) g_cb_enc = nil; g_last_end_relaxed = 1;
    if (g_ad_pd) rpw_note(g_ad_pd, g_rp.ad_mask);
}
static inline id<MTL4RenderCommandEncoder> enc_r_begin(MTL4RenderPassDescriptor *d) { if (g_tf_enc) tf_pass_end(); if (g_side_enc) side_end(); g_cm_enc++; cm_enc_mark(2); fbd_pass_begin(d, AD_MASK_ALL, 0); id<MTL4RenderCommandEncoder> e = [g_cb renderCommandEncoderWithDescriptor:d]; g_cb_enc = e; cm_enc_mark(0); [e barrierAfterQueueStages:MTLStageAll beforeStages:MTLStageAll visibilityOptions:resource_vis()]; [e setArgumentTable:g_vt atStages:MTLRenderStageVertex]; [e setArgumentTable:g_ft atStages:MTLRenderStageFragment]; gp_begin(e, 'R', d); return e; }
static inline void enc_r_end(id e) { m4_end(e); }
static inline __attribute__((always_inline)) void enc_r_pso(__unsafe_unretained id<MTL4RenderCommandEncoder> e, __unsafe_unretained id<MTLRenderPipelineState> p) {
    if (__builtin_expect(g_rec_enc_singleton && e == (id)g_rec_enc_singleton, 1)) { rec_putn(RO_R_PSO, 1, 1)[0] = rec_obj(p); return; }
    [e setRenderPipelineState:p];
}
static inline __attribute__((always_inline)) void enc_r_dss(__unsafe_unretained id<MTL4RenderCommandEncoder> e, __unsafe_unretained id<MTLDepthStencilState> s) {
    if (__builtin_expect(g_rec_enc_singleton && e == (id)g_rec_enc_singleton, 1)) { rec_putn(RO_R_DSS, 1, 1)[0] = rec_obj(s); return; }
    [e setDepthStencilState:s];
}
static inline __attribute__((always_inline)) void enc_r_viewport(__unsafe_unretained id<MTL4RenderCommandEncoder> e, MTLViewport v) {
    if (__builtin_expect(g_rec_enc_singleton && e == (id)g_rec_enc_singleton, 1)) { memcpy(rec_putn(RO_R_VIEWPORT, 0, 6), &v, sizeof v); return; }
    [e setViewport:v];
}
static inline __attribute__((always_inline)) void enc_r_scissor(__unsafe_unretained id<MTL4RenderCommandEncoder> e, MTLScissorRect sr) {
    if (__builtin_expect(g_rec_enc_singleton && e == (id)g_rec_enc_singleton, 1)) { memcpy(rec_putn(RO_R_SCISSOR, 0, 4), &sr, sizeof sr); return; }
    [e setScissorRect:sr];
}
static inline __attribute__((always_inline)) void enc_r_cull(__unsafe_unretained id<MTL4RenderCommandEncoder> e, MTLCullMode m) {
    if (__builtin_expect(g_rec_enc_singleton && e == (id)g_rec_enc_singleton, 1)) { rec_putn(RO_R_CULL, 0, 1)[0] = m; return; }
    [e setCullMode:m];
}
static inline __attribute__((always_inline)) void enc_r_winding(__unsafe_unretained id<MTL4RenderCommandEncoder> e, MTLWinding w) {
    if (__builtin_expect(g_rec_enc_singleton && e == (id)g_rec_enc_singleton, 1)) { rec_putn(RO_R_WINDING, 0, 1)[0] = w; return; }
    [e setFrontFacingWinding:w];
}
static inline __attribute__((always_inline)) void enc_r_fill(__unsafe_unretained id<MTL4RenderCommandEncoder> e, MTLTriangleFillMode m) {
    if (__builtin_expect(g_rec_enc_singleton && e == (id)g_rec_enc_singleton, 1)) { rec_putn(RO_R_FILL, 0, 1)[0] = m; return; }
    [e setTriangleFillMode:m];
}
static inline __attribute__((always_inline)) void enc_r_depth_bias(__unsafe_unretained id<MTL4RenderCommandEncoder> e, float u, float s, float c) {
    if (__builtin_expect(g_rec_enc_singleton && e == (id)g_rec_enc_singleton, 1)) { uint64_t *q = rec_putn(RO_R_BIAS, 0, 3); q[0] = rec_f(u); q[1] = rec_f(s); q[2] = rec_f(c); return; }
    [e setDepthBias:u slopeScale:s clamp:c];
}
static inline __attribute__((always_inline)) void enc_r_depth_clip(__unsafe_unretained id<MTL4RenderCommandEncoder> e, BOOL v) {
    MTLDepthClipMode cm = v ? MTLDepthClipModeClip : MTLDepthClipModeClamp;
    if (__builtin_expect(g_rec_enc_singleton && e == (id)g_rec_enc_singleton, 1)) { rec_putn(RO_R_CLIP, 0, 1)[0] = cm; return; }
    [e setDepthClipMode:cm];
}
static inline __attribute__((always_inline)) void enc_r_depth_bounds(__unsafe_unretained id<MTL4RenderCommandEncoder> e, float lo, float hi) {   // Apple10 GPUs and later (dbnd_hw)
    if (__builtin_expect(g_rec_enc_singleton && e == (id)g_rec_enc_singleton, 1)) { uint64_t *q = rec_putn(RO_R_DBND, 0, 2); q[0] = rec_f(lo); q[1] = rec_f(hi); return; }
    [e setDepthTestMinBound:lo maxBound:hi];
}
static inline __attribute__((always_inline)) void enc_r_stencil_ref(__unsafe_unretained id<MTL4RenderCommandEncoder> e, uint32_t f, uint32_t b) {
    if (__builtin_expect(g_rec_enc_singleton && e == (id)g_rec_enc_singleton, 1)) { uint64_t *q = rec_putn(RO_R_SREF, 0, 2); q[0] = f; q[1] = b; return; }
    [e setStencilFrontReferenceValue:f backReferenceValue:b];
}
static inline __attribute__((always_inline)) void enc_r_blend_color(__unsafe_unretained id<MTL4RenderCommandEncoder> e, float r_, float g_, float b_, float a_) {
    if (__builtin_expect(g_rec_enc_singleton && e == (id)g_rec_enc_singleton, 1)) { uint64_t *q = rec_putn(RO_R_BLEND, 0, 4); q[0] = rec_f(r_); q[1] = rec_f(g_); q[2] = rec_f(b_); q[3] = rec_f(a_); return; }
    [e setBlendColorRed:r_ green:g_ blue:b_ alpha:a_];
}
static inline __attribute__((always_inline)) void enc_r_visibility(__unsafe_unretained id<MTL4RenderCommandEncoder> e, MTLVisibilityResultMode m, NSUInteger o) {
    if (__builtin_expect(g_rec_enc_singleton && e == (id)g_rec_enc_singleton, 1)) { uint64_t *q = rec_putn(RO_R_VIS, 0, 2); q[0] = m; q[1] = o; return; }
    [e setVisibilityResultMode:m offset:o];
}
// A GPU address below ZA_LOW handed to Metal by the host: an argument table's slot, an index buffer, an indirect record, an address slot of a shader's argument block (encode_args).
// No Metal allocation lies that low, so the GPU reads through a base of 0. The M4 Pro and the M6 read 0 there with no error (dm/gfx/tests/t_gpu_fault_kinds), but the M5s of
// issue #1289 page-faulted at GPU addresses 0 and 0x40, and DM_RES_CHECK cannot see it, as no object is bound. The first ZA_LOG are printed as they come; each command buffer
// keeps its first ZA_SHOW, taken with its shader list (cbs_take), and a failed one prints them, or none (cbs_report). Every address goes through za_check: the game's tables in the
// enc_* functions and bind_args, the host passes' own tables in at_addr. Not seen: a table slot a shader reads that nothing ever set (tables are made once and keep what was set;
// the game's shader libraries carry no reflection to say which slots a function reads) and an address a shader computes
enum { ZA_SHOW = 4, ZA_TEXT = 176, ZA_LOG = 16 };
#define ZA_LOW 0x100000ull
static char g_za[ZA_SHOW][ZA_TEXT]; static const char *g_za_key = "none"; static uint32_t g_za_n; static uint64_t g_za_total; static const void *g_za_sh;
static inline void za_shader(const void *sh, const char *key) { g_za_sh = sh; g_za_key = key; }   // the last game shader encode_args encoded: its key in place (shaders stay loaded), not copied on every change of shader
// Whether a note's text is used: the first ZA_LOG are printed, and each command buffer keeps its first ZA_SHOW. Past both, a note only counts instead of formatting unused text
static inline int za_wants_text(int aside) { return g_za_total < ZA_LOG || (!aside && g_za_n < ZA_SHOW); }
static inline void za_count(int aside) { if (!aside) g_za_n++; g_za_total++; }
// aside: in a command buffer of its own (uploads, presents), which keeps no list: printed only
static __attribute__((noinline, cold)) void za_note_(const char *where, long slot, uint64_t gpu, int aside) {
    if (!za_wants_text(aside)) { za_count(aside); return; }
    char t[ZA_TEXT];
    if (aside) snprintf(t, sizeof t, "%s %ld = %#llx (a command buffer of its own)", where, slot, (unsigned long long)gpu);
    else snprintf(t, sizeof t, "%s %ld = %#llx (pass %llu, last game shader %s)", where, slot, (unsigned long long)gpu, (unsigned long long)g_stat_pass, g_za_key);
    if (!aside) { if (g_za_n < ZA_SHOW) memcpy(g_za[g_za_n], t, ZA_TEXT); g_za_n++; }
    uint64_t n = ++g_za_total;
    if (n <= ZA_LOG) MLOG("[RED] zero GPU address #%llu: %s, frame %llu", (unsigned long long)n, t, (unsigned long long)atomic_load(&g_cur_frame));
}
static void za_note(const char *where, long slot, uint64_t gpu) { za_note_(where, slot, gpu, 0); }
static inline void za_check(uint64_t gpu, const char *where, long slot) { if (__builtin_expect(gpu < ZA_LOW, 0)) za_note_(where, slot, gpu, 0); }
// A host pass's own argument table (t: an MTL4ArgumentTable, or its recording stand-in): every address the host puts in one goes through here
static inline void at_addr(id t, uint64_t gpu, NSUInteger i, const char *where, int aside) { if (__builtin_expect(gpu < ZA_LOW, 0)) za_note_(where, (long)i, gpu, aside); [(id<MTL4ArgumentTable>)t setAddress:gpu atIndex:i]; }
// The table persists across encoders and submissions. Track every write to it, including converted streams,
// transform feedback and shader arguments; helper passes with their own tables do not change this state.
// Streams 0..13 map to slots 16..29 and streams 14..15 to slots 14..15 (VB_SLOT). Any non-bind_vbufs write
// into slots 14..29 (e.g. PULL_SLOT = 16, tessellation slots 14..15) marks that stream dirty in g_vbuf_dirty.
static inline __attribute__((always_inline)) void enc_r_vbuf_vb(__unsafe_unretained id<MTL4RenderCommandEncoder> e, NSUInteger i, uint64_t gpu) {
    (void)e; uint32_t bit = 1u << i; za_check(gpu, "vertex table slot", (long)i);
    if ((g_vt_valid & bit) && g_vt_addr[i] == gpu) { g_vbuf_skip++; return; }
    if (__builtin_expect(rec_on(), 1)) rec_table_op(RO_T_ADDR, g_vt, gpu, i); else [g_vt setAddress:gpu atIndex:i];
    g_vt_addr[i] = gpu; g_vt_valid |= bit; g_vt_stride_valid &= ~bit; g_vbuf_set++;
}
static inline __attribute__((always_inline)) void enc_r_vbuf_vb_s(__unsafe_unretained id<MTL4RenderCommandEncoder> e, NSUInteger i, uint64_t gpu, uint32_t stride) {
    (void)e; uint32_t bit = 1u << i; za_check(gpu, "vertex table slot", (long)i);
    if ((g_vt_valid & bit) && (g_vt_stride_valid & bit) && g_vt_addr[i] == gpu && g_vt_stride[i] == stride) { g_vbuf_skip++; return; }
    if (__builtin_expect(rec_on(), 1)) rec_table_addr_stride(g_vt, gpu, stride, i); else [g_vt setAddress:gpu attributeStride:stride atIndex:i];
    g_vt_addr[i] = gpu; g_vt_stride[i] = stride; g_vt_valid |= bit; g_vt_stride_valid |= bit; g_vbuf_set++;
}
static inline __attribute__((always_inline)) void enc_r_vbuf(__unsafe_unretained id<MTL4RenderCommandEncoder> e, NSUInteger i, uint64_t gpu) {
    if (i >= 14 && i <= 29) g_vbuf_dirty |= 1u << (i < 16 ? i : i - 16);
    enc_r_vbuf_vb(e, i, gpu);
}
static inline __attribute__((always_inline)) void enc_r_args(__unsafe_unretained id<MTL4RenderCommandEncoder> e, MTLRenderStages s, uint64_t gpu, NSUInteger i) {
    if (s == MTLRenderStageVertex) { enc_r_vbuf(e, i, gpu); return; }
    // A run of mesh draws is drawn with the fragment table as it is when the run is drawn: the run is drawn before the table changes, with the addresses its draws had
    za_check(gpu, "fragment table slot", (long)i);
    uint32_t bit = 1u << i;
    if ((g_ft_valid & bit) && g_ft_addr[i] == gpu) return;
    geo_mesh_ft_change(); g_ft_addr[i] = gpu; g_ft_valid |= bit;
    if (__builtin_expect(rec_on(), 1)) rec_table_op(RO_T_ADDR, g_ft, gpu, i); else [g_ft setAddress:gpu atIndex:i];
}
static inline void enc_r_mesh_table(id<MTL4RenderCommandEncoder> e) {
    if (g_rp.mesh_table) return;
    [e setArgumentTable:g_vt atStages:MTLRenderStageMesh];
    g_rp.mesh_table = 1;
}
static inline __attribute__((always_inline)) void enc_r_draw(__unsafe_unretained id<MTL4RenderCommandEncoder> e, MTLPrimitiveType p, NSUInteger v, NSUInteger n) {
    g_cm_mdraws++;
    if (__builtin_expect(g_rec_enc_singleton && e == (id)g_rec_enc_singleton, 1)) { uint64_t *q = rec_putn(RO_R_DRAW, 0, 3); q[0] = p; q[1] = v; q[2] = n; return; }
    [e drawPrimitives:p vertexStart:v vertexCount:n];
}
static inline __attribute__((always_inline)) void enc_r_draw_instanced(__unsafe_unretained id<MTL4RenderCommandEncoder> e, MTLPrimitiveType p, NSUInteger v, NSUInteger n, NSUInteger i, NSUInteger b) {
    g_cm_mdraws++;
    if (__builtin_expect(g_rec_enc_singleton && e == (id)g_rec_enc_singleton, 1)) { uint64_t *q = rec_putn(RO_R_DRAW_INST, 0, 5); q[0] = p; q[1] = v; q[2] = n; q[3] = i; q[4] = b; return; }
    [e drawPrimitives:p vertexStart:v vertexCount:n instanceCount:i baseInstance:b];
}
static inline __attribute__((always_inline)) void enc_r_draw_indirect(__unsafe_unretained id<MTL4RenderCommandEncoder> e, MTLPrimitiveType p, uint64_t gpu) {
    za_check(gpu, "indirect draw record", -1); g_cm_mdraws++;
    if (__builtin_expect(g_rec_enc_singleton && e == (id)g_rec_enc_singleton, 1)) { uint64_t *q = rec_putn(RO_R_DRAW_IND, 0, 2); q[0] = p; q[1] = gpu; return; }
    [e drawPrimitives:p indirectBuffer:gpu];
}
static inline __attribute__((always_inline)) void enc_r_draw_indexed(__unsafe_unretained id<MTL4RenderCommandEncoder> e, MTLPrimitiveType p, NSUInteger n, MTLIndexType t, uint64_t gpu, NSUInteger len, NSUInteger i, NSInteger bv, NSUInteger bi) {
    za_check(gpu, "index buffer", -1); g_cm_mdraws++;
    if (__builtin_expect(g_rec_enc_singleton && e == (id)g_rec_enc_singleton, 1)) { uint64_t *q = rec_putn(RO_R_DRAW_IDX, 0, 8); q[0] = p; q[1] = n; q[2] = t; q[3] = gpu; q[4] = len; q[5] = i; q[6] = (uint64_t)bv; q[7] = bi; return; }
    [e drawIndexedPrimitives:p indexCount:n indexType:t indexBuffer:gpu indexBufferLength:len instanceCount:i baseVertex:bv baseInstance:bi];
}
static inline __attribute__((always_inline)) void enc_r_draw_indexed_indirect(__unsafe_unretained id<MTL4RenderCommandEncoder> e, MTLPrimitiveType p, MTLIndexType t, uint64_t gpu, NSUInteger len, uint64_t ind) {
    za_check(gpu, "index buffer", -1); za_check(ind, "indexed indirect draw record", -1); g_cm_mdraws++;
    if (__builtin_expect(g_rec_enc_singleton && e == (id)g_rec_enc_singleton, 1)) { uint64_t *q = rec_putn(RO_R_DRAW_IDX_IND, 0, 5); q[0] = p; q[1] = t; q[2] = gpu; q[3] = len; q[4] = ind; return; }
    [e drawIndexedPrimitives:p indexType:t indexBuffer:gpu indexBufferLength:len indirectBuffer:ind];
}
static inline __attribute__((always_inline)) void enc_r_exec_icb(__unsafe_unretained id<MTL4RenderCommandEncoder> e, __unsafe_unretained id<MTLIndirectCommandBuffer> icb, uint64_t range_gpu) {
    za_check(range_gpu, "indirect command buffer range", -1); g_cm_mdraws++;
    if (__builtin_expect(g_rec_enc_singleton && e == (id)g_rec_enc_singleton, 1)) { uint64_t *q = rec_putn(RO_R_EXEC_ICB, 1, 2); q[0] = rec_obj(icb); q[1] = range_gpu; return; }
    [e executeCommandsInBuffer:icb indirectBuffer:range_gpu];
}
static void ubd_land_compute(void);
static inline id<MTL4ComputeCommandEncoder> enc_c_begin(void) { if (g_tf_enc) tf_pass_end(); if (g_side_enc) side_end(); g_cm_enc++; ubd_land_compute(); cm_enc_mark(3); id<MTL4ComputeCommandEncoder> e = [g_cb computeCommandEncoder]; g_cb_enc = e; cm_enc_mark(1); [e barrierAfterQueueStages:MTLStageAll beforeStages:MTLStageAll visibilityOptions:resource_vis()]; [e setArgumentTable:g_ct]; gp_begin(e, 'C', nil); return e; }
static inline void enc_c_end(id e) { m4_end(e); }
static inline __attribute__((always_inline)) void enc_c_pso(__unsafe_unretained id e, __unsafe_unretained id<MTLComputePipelineState> p) {
    if (__builtin_expect(g_rec_enc_singleton && e == (id)g_rec_enc_singleton, 1)) { rec_putn(RO_C_PSO, 1, 1)[0] = rec_obj(p); return; }
    [e setComputePipelineState:p];
}
static inline __attribute__((always_inline)) void enc_c_args(__unsafe_unretained id e, uint64_t gpu, NSUInteger i) { (void)e; za_check(gpu, "compute table slot", (long)i); if (__builtin_expect(rec_on(), 1)) rec_table_op(RO_T_ADDR, g_ct, gpu, i); else [g_ct setAddress:gpu atIndex:i]; }
static inline __attribute__((always_inline)) void enc_c_dispatch(__unsafe_unretained id e, MTLSize n, MTLSize t) {
    g_gp_disp++;
    if (__builtin_expect(g_rec_enc_singleton && e == (id)g_rec_enc_singleton, 1)) { uint64_t *q = rec_putn(RO_C_DISPATCH, 0, 6); q[0] = n.width; q[1] = n.height; q[2] = n.depth; q[3] = t.width; q[4] = t.height; q[5] = t.depth; return; }
    [e dispatchThreadgroups:n threadsPerThreadgroup:t];
}
static inline __attribute__((always_inline)) void enc_c_dispatch_indirect(__unsafe_unretained id e, uint64_t ind, MTLSize t) {
    g_gp_disp++;
    za_check(ind, "indirect dispatch record", -1);
    if (__builtin_expect(g_rec_enc_singleton && e == (id)g_rec_enc_singleton, 1)) { uint64_t *q = rec_putn(RO_C_DISPATCH_IND, 0, 4); q[0] = ind; q[1] = t.width; q[2] = t.height; q[3] = t.depth; return; }
    [(id<MTL4ComputeCommandEncoder>)e dispatchThreadgroupsWithIndirectBuffer:ind threadsPerThreadgroup:t];
}
static inline id enc_b_begin(id cb) {
    if (cb == g_cb) { g_cm_enc++; cm_enc_mark(3); }
    id e = [cb respondsToSelector:@selector(beginCommandBufferWithAllocator:)] ? [cb computeCommandEncoder] : [cb blitCommandEncoder];
    if (cb == g_cb) { g_cb_enc = e; cm_enc_mark(1); }
    return e; }
static inline void enc_b_end(id e) { m4_end(e); }
static inline void enc_close_blit(void) { if (g_blit) { enc_b_end(g_blit); g_blit = nil; } }
static void side_end(void) { id e = g_side_enc; g_side_enc = nil; if (e) m4_end(e); }
static id<MTL4RenderCommandEncoder> side_render(void) {   // a 1x1 pass without attachments, for a vertex capture
    side_end(); enc_close_blit();
    MTL4RenderPassDescriptor *rd = [MTL4RenderPassDescriptor new]; rd.renderTargetWidth = rd.renderTargetHeight = rd.defaultRasterSampleCount = 1;
    id<MTL4RenderCommandEncoder> e = enc_r_begin(rd); g_side_enc = e; return e;
}
static id<MTL4ComputeCommandEncoder> side_compute(void) { side_end(); enc_close_blit(); id<MTL4ComputeCommandEncoder> e = enc_c_begin(); g_side_enc = e; return e; }
// After binding arguments on a capture/helper encoder: 1 = it was ended meanwhile, bind again in a new one. Gives up after a few times (0, with cur nil)
static int capture_enc_lost(id cur, int tries) {
    if (__builtin_expect(cur != nil, 1)) return 0;
    static uint64_t n; if (n++ < 4 || n % 1000 == 0) MLOG("binding a capture's arguments ended its encoder (GPU wait or texture upgrade); encoded again (%llu so far)", (unsigned long long)n);
    if (tries < 4) return 1;
    static int once; if (!once++) MLOG("[RED] binding a capture's arguments ended its encoder too many times; draw skipped");
    return 0;
}
static inline int side_lost(int tries) { return capture_enc_lost(g_side_enc, tries); }
static inline void enc_b_copy_buffer(id e, id<MTLBuffer> s, NSUInteger so, id<MTLBuffer> d, NSUInteger doff, NSUInteger n) { [e copyFromBuffer:s sourceOffset:so toBuffer:d destinationOffset:doff size:n]; }
static inline void enc_b_copy_buffer_texture(id e, id<MTLBuffer> s, NSUInteger so, NSUInteger row, NSUInteger img, MTLSize z, id<MTLTexture> d, NSUInteger sl, NSUInteger lv, MTLOrigin o) { fbd_written(d); ds_cc_inv(d); col_cc_inv(d); if (e == g_blit) tex_wf_note_tex(d); [e copyFromBuffer:s sourceOffset:so sourceBytesPerRow:row sourceBytesPerImage:img sourceSize:z toTexture:d destinationSlice:sl destinationLevel:lv destinationOrigin:o]; }
static inline void enc_b_copy_texture_buffer(id e, id<MTLTexture> s, NSUInteger sl, NSUInteger lv, MTLOrigin o, MTLSize z, id<MTLBuffer> d, NSUInteger doff, NSUInteger row, NSUInteger img) { [e copyFromTexture:s sourceSlice:sl sourceLevel:lv sourceOrigin:o sourceSize:z toBuffer:d destinationOffset:doff destinationBytesPerRow:row destinationBytesPerImage:img]; }
// The same with a blit option: one plane of a combined depth / stencil texture (MTLBlitOptionDepthFromDepthStencil)
static inline void enc_b_copy_buffer_texture_opt(id e, id<MTLBuffer> s, NSUInteger so, NSUInteger row, NSUInteger img, MTLSize z, id<MTLTexture> d, NSUInteger sl, NSUInteger lv, MTLOrigin o, MTLBlitOption opt) { fbd_written(d); ds_cc_inv(d); col_cc_inv(d); if (e == g_blit) tex_wf_note_tex(d); [e copyFromBuffer:s sourceOffset:so sourceBytesPerRow:row sourceBytesPerImage:img sourceSize:z toTexture:d destinationSlice:sl destinationLevel:lv destinationOrigin:o options:opt]; }
static inline void enc_b_copy_texture_buffer_opt(id e, id<MTLTexture> s, NSUInteger sl, NSUInteger lv, MTLOrigin o, MTLSize z, id<MTLBuffer> d, NSUInteger doff, NSUInteger row, NSUInteger img, MTLBlitOption opt) { [e copyFromTexture:s sourceSlice:sl sourceLevel:lv sourceOrigin:o sourceSize:z toBuffer:d destinationOffset:doff destinationBytesPerRow:row destinationBytesPerImage:img options:opt]; }
static inline void enc_b_copy_texture(id e, id<MTLTexture> s, NSUInteger sl, NSUInteger lv, MTLOrigin so, MTLSize z, id<MTLTexture> d, NSUInteger dl, NSUInteger dv, MTLOrigin doo) { fbd_written(d); ds_cc_inv(d); col_cc_inv(d); if (e == g_blit) tex_wf_note_tex(d); [e copyFromTexture:s sourceSlice:sl sourceLevel:lv sourceOrigin:so sourceSize:z toTexture:d destinationSlice:dl destinationLevel:dv destinationOrigin:doo]; }
static inline void enc_b_gen_mips(id e, id<MTLTexture> t) { fbd_written(t); ds_cc_inv(t); col_cc_inv(t); if (e == g_blit) tex_wf_note_tex(t); [e generateMipmapsForTexture:t]; }
static void blit_note(void);   // Per-pass dump: a copy / buffer update ended the render pass (defined after PD)
// Ordering inside the copy encoder: Metal 4 does not order copies / fills within one encoder (no automatic hazard tracking); an operation reading or writing a range an earlier one wrote needs an intra-encoder barrier.
// Without it, SMBW's two updates per frame to the same uniform slot ("write 4 bytes −1, then 16 bytes of coefficients") occasionally landed in reverse order; the fountain water wave simulation took −1 as its self coefficient, diverged, and the water vertices were pushed to the top of the screen.
// Buffer operations check conflicts by guest address range: a barrier when an operation reads a range written earlier, or writes a range read or written earlier; texture operations get
// one whenever the encoder already holds an operation. Reads were not tracked at first, so a copy writing bytes an earlier copy reads could run first (seen in Cuphead while its pool
// allocator gave out overlapping blocks, see hle_nvn.c zcull_size; NVN runs copies in order for any game)
enum { BW_MAX = 64 };
static uint64_t g_bw_lo[BW_MAX], g_bw_hi[BW_MAX], g_br_lo[BW_MAX], g_br_hi[BW_MAX]; static int g_bw_n, g_br_n, g_blit_ops; static uint64_t g_blit_barriers;
enum { DW_MAX = 256 };
static uint64_t g_dw_lo[DW_MAX], g_dw_hi[DW_MAX], g_dr_lo[DW_MAX], g_dr_hi[DW_MAX]; static int g_dw_n, g_dr_n, g_dsp_game_bar;   // what dispatches ordered by the game's barriers wrote and read since the last barrier (dispatch_enc_cs), apart from the copies' sets: copies are ordered after them, dispatches only when the game asked (g_dsp_game_bar). Emptied by every barrier and by a new copy encoder; empty with DM_NVN_DISPATCH_BARRIER=full
static uint64_t g_blit_splits;   // copies / buffer updates / fills that ended an open draw pass (the residency set line; a pass ended this way stores and the next one reloads its attachments)
uint64_t mtl_blit_splits(void) { return g_blit_splits; }
static int enc_open(void);
static int g_blit_ct;   // the open copy encoder has the compute argument table set (dispatches share it, dispatch_enc)
static id<MTL4ComputeCommandEncoder> blit_open(void) { if (g_tf_enc) tf_pass_end(); if (g_side_enc) side_end(); if (!g_blit) { g_blit = enc_b_begin(g_cb); [g_blit barrierAfterQueueStages:MTLStageAll beforeStages:MTLStageAll visibilityOptions:blit_vis()]; gp_begin(g_blit, 'C', nil); g_bw_n = g_br_n = g_dw_n = g_dr_n = 0; g_blit_ops = 0; g_blit_ct = 0; } return g_blit; }
static void ubd_flush(void); static int g_nubd;   // the inline updates deferred (see mtl_sub_update)
static int g_ubd_landing;
static id<MTL4ComputeCommandEncoder> blit_raw(void) {
    blit_note(); if (enc_open()) g_blit_splits++; rp_end(); id<MTL4ComputeCommandEncoder> e = blit_open();
    if (g_nubd && !g_ubd_landing) { g_ubd_landing = 1; ubd_flush(); g_ubd_landing = 0; }   // deferred inline updates come before this copy or dispatch in command order
    return e;
}
// Land the deferred inline updates before other GPU work outside the copy encoder (helper compute passes, the end of the submission, a GPU wait)
static void ubd_land(void) { if (g_nubd && !g_ubd_landing) { rp_end(); g_ubd_landing = 1; ubd_flush(); g_ubd_landing = 0; } }
static void ubd_land_compute(void) { if (g_nubd && !g_ubd_landing) { ubd_land(); enc_close_blit(); } }   // before a compute encoder of its own (no other encoder may be open then)
static void blit_barrier(void) {
    // Only the stages a compute encoder has: MTLStageAll here fails Metal validation (macOS 27: "must be a valid combination of MTLStages for the current encoder type")
    [g_blit barrierAfterEncoderStages:MTLStageDispatch | MTLStageBlit beforeEncoderStages:MTLStageDispatch | MTLStageBlit visibilityOptions:blit_vis()];
    g_bw_n = g_br_n = g_dw_n = g_dr_n = 0; g_blit_ops = 0; g_blit_barriers++;
}
uint64_t mtl_blit_barriers(void) { return g_blit_barriers; }
static int bw_hit(uint64_t lo, uint64_t hi) { for (int i = 0; i < g_bw_n; i++) if (lo < g_bw_hi[i] && g_bw_lo[i] < hi) return 1; return 0; }
static int br_hit(uint64_t lo, uint64_t hi) { for (int i = 0; i < g_br_n; i++) if (lo < g_br_hi[i] && g_br_lo[i] < hi) return 1; return 0; }
static int dw_hit(uint64_t lo, uint64_t hi) { for (int i = 0; i < g_dw_n; i++) if (lo < g_dw_hi[i] && g_dw_lo[i] < hi) return 1; return 0; }
static int dr_hit(uint64_t lo, uint64_t hi) { for (int i = 0; i < g_dr_n; i++) if (lo < g_dr_hi[i] && g_dr_lo[i] < hi) return 1; return 0; }
// buffer → buffer / fill: reads [rlo, rhi) (0, 0 when nothing is read), writes [wlo, whi)
static uint64_t g_wr_epoch;   // Bumped by every buffer write outside a render pass (copy / update / fill, texture → buffer, dispatch): indirect-draw conversions made before it are stale (ixc_run)
static uint64_t g_mdx_epoch;  // Bumped by GPU writes that can change an indirect-count multi-draw's records or count (copy, fill, texture → buffer, dispatch; see mdx_run)
// Writes since the last drain. A drain (mdi_wait: commit, then wait for the GPU) completes every GPU write encoded so far, so until the submission ends a CPU read of guest memory is
// stale only when a GPU write encoded after the drain overlaps it. The submission-wide sets (pend, sbw) cannot tell before from after, so each later write is also kept here: storage
// writes and copies, updates and fills (sbw_note, pend_add, blit_buf). The list is trusted only while every bump of g_wr_epoch since the drain came from a writer that records its
// ranges (g_wr_tracked); another bump (transform feedback, for one) or an overflow sends readers back to the submission-wide sets. Before, every geometry draw of an
// indirect-count multi-draw drained the GPU for its count and its record, since the draw before it had dispatched its geometry kernel: about 1,900 drains a frame for three frames as
// Donkey Kong Bananza enters its first level (submissions of 330-520 ms of which 180 ms CPU)
enum { DRW_N = 512 };
static uint64_t g_drw_lo[DRW_N], g_drw_hi[DRW_N], g_drain_sub = ~0ull, g_drain_other, g_wr_tracked; static int g_ndrw, g_drw_over;
int nvn_sparse_alias(uint64_t lo, uint64_t hi);   // hle_nvn.c: a sparse guest range may alias another pool at a different address
static void drw_note(uint64_t lo, uint64_t n) {
    if (g_drain_sub != g_sub_serial || g_drw_over) return;
    if (!n || lo > UINT64_MAX - n || nvn_sparse_alias(lo, lo + n)) { g_drw_over = 1; return; }
    for (int i = g_ndrw - 1; i >= 0 && i >= g_ndrw - 8; i--) if (lo <= g_drw_hi[i] && g_drw_lo[i] <= lo + n) { g_drw_lo[i] = MIN(lo, g_drw_lo[i]); g_drw_hi[i] = MAX(lo + n, g_drw_hi[i]); return; }
    if (g_ndrw == DRW_N) { g_drw_over = 1; return; }
    g_drw_lo[g_ndrw] = lo; g_drw_hi[g_ndrw++] = lo + n;
}
static inline void args_dirty_all(void);
// Bindings re-encode after the drain (encode_args notes their storage writes only when it encodes, not when it reuses an argument buffer)
static uint64_t g_drain_gen = 1;
static void drw_drained(void) { g_drain_sub = g_sub_serial; g_drain_other = g_wr_epoch - g_wr_tracked; g_ndrw = g_drw_over = 0; g_drain_gen++; args_dirty_all(); }
static int drw_valid(void) { return g_drain_sub == g_sub_serial && !g_drw_over && g_wr_epoch - g_wr_tracked == g_drain_other; }
static int drw_hits(uint64_t lo, uint64_t n) { for (int i = 0; i < g_ndrw; i++) if (lo < g_drw_hi[i] && g_drw_lo[i] < lo + n) return 1; return 0; }
static int drw_hits_backing(uint64_t lo, uint64_t n) {
    return drw_hits(lo, n) || (g_ndrw && nvn_sparse_backing_address_hits(lo, n, drw_hits));
}
static id<MTL4ComputeCommandEncoder> blit_buf(uint64_t rlo, uint64_t rhi, uint64_t wlo, uint64_t whi) {
    if (wlo && whi > wlo) trst_note_write(wlo, whi - wlo, 1);
    g_wr_epoch++;
    if (wlo && whi > wlo) { drw_note(wlo, whi - wlo); g_wr_tracked++; }
    g_blit_alias = 1;   // before blit_raw, so an encoder it opens starts with alias visibility
    id<MTL4ComputeCommandEncoder> e = blit_raw();
    g_blit_alias = 1;   // again: blit_raw may have ended an encoder in between
    // Sparse mappings can join unrelated physical runs, so conservatively order
    // their operations with everything before and after. Ordinary pools keep the
    // range-based batching, including separate Metal buffers over one CPU range.
    if (nvn_sparse_alias(rlo, rhi) || nvn_sparse_alias(wlo, whi)) { wlo = 0; whi = ~0ull; }
    if (g_blit_ops && (g_bw_n == BW_MAX || g_br_n == BW_MAX || (rhi > rlo && (bw_hit(rlo, rhi) || dw_hit(rlo, rhi))) || bw_hit(wlo, whi) || br_hit(wlo, whi) || dw_hit(wlo, whi) || dr_hit(wlo, whi))) blit_barrier();
    g_bw_lo[g_bw_n] = wlo; g_bw_hi[g_bw_n++] = whi; g_blit_ops++; g_gp_copies++;
    if (rhi > rlo) { g_br_lo[g_br_n] = rlo; g_br_hi[g_br_n++] = rhi; }
    return e;
}
// texture copies / readbacks: barrier if anything came before, and later operations must wait for it too
static id<MTL4ComputeCommandEncoder> blit(void) {
    id<MTL4ComputeCommandEncoder> e = blit_raw();
    if (g_blit_ops) blit_barrier();
    g_bw_lo[0] = 0; g_bw_hi[0] = ~0ull; g_bw_n = 1; g_br_n = 0; g_blit_ops = 1;   // record as "everything written": the next operation always gets a barrier
    return e;
}

static void post(post_op o);
static void vis_post(uint32_t mode, uint64_t addr) {
    post_op op = {.kind = 3, .mode = mode, .addr = addr};
    // Transfer the slot buffer references to completion. A query within one
    // pass fits in the post record and needs no separate allocation.
    if (g_nvs == 1) {
        op.v = 1;
        op.vis = g_vs[0].buf;
        op.type = g_vs[0].slot;
    } else if (g_nvs > 1) {
        size_t bytes = (size_t)g_nvs * sizeof *g_vs;
        vis_list *list = realloc_or_die(NULL, sizeof *list + bytes, "visibility results");
        list->n = g_nvs;
        memcpy(list->s, g_vs, bytes);
        op.vis = list;
    }
    g_nvs = 0;
    g_vis_cur = -1;
    post(op);
}
enum { POST_BUFFER_COPY = 4, POST_SHADOW_WB = 5, POST_LOOP_HIT = 6 };   // POST_SHADOW_WB: GPU write into a shadowed sparse mapping, put back into physical pages at completion (hle_nvn.c nvn_shadow_writeback); POST_LOOP_HIT: compute loop cap hit record read before g_done unlocks arena reuse
int nvn_shadow_arm(uint64_t a, uint64_t n); void nvn_shadow_writeback(uint64_t a, uint64_t n);
static void post_shadow_wb(uint64_t a, uint64_t n) {
    if (!n || !nvn_shadow_arm(a, n)) return;
    uint64_t end = n > UINT64_MAX - a ? UINT64_MAX : a + n;
    size_t first = g_npost > 8 ? g_npost - 8 : 0;
    for (size_t i = g_npost; i > first;) {
        i--;
        if (g_post[i].kind != POST_SHADOW_WB) break;
        if (a <= g_post[i].copy_end && g_post[i].addr <= end) {
            g_post[i].addr = MIN(g_post[i].addr, a); g_post[i].copy_end = MAX(g_post[i].copy_end, end); return;
        }
    }
    post((post_op){.kind = POST_SHADOW_WB, .addr = a, .copy_end = end});
}
static int post_shadow_order(const void *a, const void *b) {
    uint64_t lo = ((const post_op *)a)->addr, hi = ((const post_op *)b)->addr;
    return (lo > hi) - (lo < hi);
}
// A draw can name the same writable buffer as draws far earlier in the
// submission. Finish each covered byte once, preserving the order around
// reports and copies whose completion also has other CPU-visible effects.
static void post_shadow_coalesce(void) {
    size_t out = 0;
    for (size_t begin = 0; begin < g_npost;) {
        size_t end = begin + 1;
        if (g_post[begin].kind == POST_SHADOW_WB)
            while (end < g_npost && g_post[end].kind == POST_SHADOW_WB) end++;
        if (end - begin > 1) qsort(g_post + begin, end - begin, sizeof *g_post, post_shadow_order);
        g_post[out++] = g_post[begin];
        for (size_t i = begin + 1; i < end; i++) {
            post_op *last = &g_post[out - 1];
            if (g_post[i].addr > last->copy_end) g_post[out++] = g_post[i];
            else last->copy_end = MAX(last->copy_end, g_post[i].copy_end);
        }
        begin = end;
    }
    g_npost = out;
}
static void post_buffer_copy(uint64_t dst, uint64_t n) {
    if (!n) return;
    // Pool compaction copies successive pieces down or up. Publish each contiguous destination once.
    uint64_t end = dst + n;
    if (g_npost) {
        post_op *last = &g_post[g_npost - 1];
        if (last->kind == POST_BUFFER_COPY && dst <= last->copy_end && last->addr <= end) { last->addr = MIN(last->addr, dst); last->copy_end = MAX(last->copy_end, end); return; }
    }
    post((post_op){.kind = POST_BUFFER_COPY, .addr = dst, .copy_end = end});
}
// A copy can move texture storage (Skywalker Saga's pool compaction). Stamp
// it before the next lookup so a cached upload is checked again, and retain
// the destinations until the main command buffer has been submitted. An
// upload batch normally precedes that command buffer, so an upload that
// depends on a copy must submit the copy's prefix before joining the batch.
static uint64_t g_b2b_cuts, g_b2b_runs, g_b2b_bytes;
static void b2b_note(uint64_t dst, uint64_t n) {
    if (!n) return;
    uint64_t hi = dst + n;
    pend_backing(dst, n);
    if (g_b2b_pending_gen != g_cbgen) {
        g_b2b_pending_gen = g_cbgen;
        g_b2b_pending_lo = UINT64_MAX;
        g_b2b_pending_hi = 0;
        g_b2b_pending_n = 0;
    }
    g_b2b_pending_lo = MIN(g_b2b_pending_lo, dst);
    g_b2b_pending_hi = MAX(g_b2b_pending_hi, hi);
    if (g_b2b_pending_n <= B2B_PENDING_MAX) {
        uint64_t lo = dst, end = hi;
        for (unsigned i = 0; i < g_b2b_pending_n;) {
            if (lo > g_b2b_pending[i].hi || g_b2b_pending[i].lo > end) { i++; continue; }
            lo = MIN(lo, g_b2b_pending[i].lo);
            end = MAX(end, g_b2b_pending[i].hi);
            g_b2b_pending[i] = g_b2b_pending[--g_b2b_pending_n];
        }
        unsigned i = g_b2b_pending_n++;
        if (i < B2B_PENDING_MAX) { g_b2b_pending[i].lo = lo; g_b2b_pending[i].hi = end; }
    }
    if (g_b2b_n && dst <= g_b2b_hi[g_b2b_n - 1] && g_b2b_lo[g_b2b_n - 1] <= hi) { g_b2b_lo[g_b2b_n - 1] = MIN(g_b2b_lo[g_b2b_n - 1], dst); g_b2b_hi[g_b2b_n - 1] = MAX(g_b2b_hi[g_b2b_n - 1], hi); return; }
    if (g_b2b_n == B2B_MAX) { g_b2b_over = 1; g_b2b_lo[B2B_MAX - 1] = MIN(g_b2b_lo[B2B_MAX - 1], dst); g_b2b_hi[B2B_MAX - 1] = MAX(g_b2b_hi[B2B_MAX - 1], hi); return; }   // the last range widens: more pages stamped, none missed
    g_b2b_lo[g_b2b_n] = dst; g_b2b_hi[g_b2b_n++] = hi;
}
static void buffer_copy_note(uint64_t dst, uint64_t n) { post_buffer_copy(dst, n); b2b_note(dst, n); }
int nvn_sparse_pool(const void *pool);
static int b2b_range_dep(uint64_t lo, uint64_t n) {
    uint64_t hi = lo + n;
    if (lo >= g_b2b_pending_hi || hi <= g_b2b_pending_lo) return 0;
    if (g_b2b_pending_n > B2B_PENDING_MAX) return 1;   // overflow: the envelope still covers every copy
    for (unsigned i = 0; i < g_b2b_pending_n; i++)
        if (lo < g_b2b_pending[i].hi && g_b2b_pending[i].lo < hi) return 1;
    return 0;
}
static int b2b_texture_dep(const tex_t *t) {
    if (!g_cb || g_b2b_pending_gen != g_cbgen || !g_b2b_pending_hi || !t->mem || !t->L.size) return 0;
    uint64_t lo = (uint64_t)(uintptr_t)t->mem;
    if (nvn_sparse_pool(t->pool)) return nvn_sparse_backing_hits(t->pool, lo, t->L.size, b2b_range_dep);
    return b2b_range_dep(lo, t->L.size);
}
static void b2b_before_texture_upload(const tex_t *t) {
    if (!b2b_texture_dep(t)) return;
    // A texture binding can discover the dependency in an open render
    // pass. The draw reopens the pass, as it does after a texture upgrade.
    rp_end();
    g_cut_copy = 1;
    sub_cut();
    g_b2b_cuts += g_cbgen != g_b2b_pending_gen;
}
// Geometry uploads in an open pass can feed vertex/index fetch from the source. Keep
// the actual copies, in order, until the pass ends. Retain the resolved buffers
// just as an encoded copy would if the guest retired its pool in the meantime.
typedef struct {
    uint64_t src, dst, size, so, dof;
    id<MTLBuffer> from, to;
} draw_copy;
enum { DRAW_COPY_BYTES = 64 * 1024 };   // bound the index scan when the draw uses only a prefix of a vertex binding
static draw_copy g_draw_copy[32];
static int g_ndraw_copy;
static uint64_t g_draw_copy_pool_gen;
static int draw_copy_defer(uint64_t src, uint64_t dst, uint64_t n);
static int sub_copy_defer_ub(uint64_t src, uint64_t dst, uint64_t n);
static void draw_copy_flush(void) {
    int count = g_ndraw_copy;
    g_ndraw_copy = 0;
    for (int i = 0; i < count; i++) {
        draw_copy *c = &g_draw_copy[i];
        enc_b_copy_buffer(blit_buf(c->src, c->src + c->size, c->dst, c->dst + c->size), c->from, c->so, c->to, c->dof, c->size);
        *c = (draw_copy){0};
    }
    enc_b_end(g_blit); g_blit = nil;
}
static int g_nlc;
static void lc_land_storage_range(uint64_t lo, uint64_t hi);
// Unified in-submission deferred-write hazard barrier:
// Callers declare what guest range or texture they access and which deferred-write classes
// apply (SUB_HAZ_*), instead of hand-writing separate g_nlc / g_nrtmd / g_nubd checks.
// Canonical order enforced in sub_haz_range_() / sub_haz_tex_():
//   1. SUB_HAZ_LC   : land overlapping lazy clears first (a storage-backed clear may push a
//                     new deferred RT mirror into g_rtmd via rp_end -> rt_mirror_defer).
//   2. SUB_HAZ_RTMD : drain overlapping deferred RT storage mirrors (when !g_rtmd_flushing).
//   3. SUB_HAZ_UBD  : end pass and land overlapping deferred inline uniform updates.
enum {
    SUB_HAZ_LC         = 1u << 0,
    SUB_HAZ_RTMD       = 1u << 1,   // range: rtmd_hits_range
    SUB_HAZ_UBD        = 1u << 2,   // range: ubd_hits -> g_ubd_conflicts++, rp_end, ubd_land
    SUB_HAZ_SPARSE     = 1u << 3,   // with SUB_HAZ_UBD: also check nvn_sparse_alias
    SUB_HAZ_RTMD_TEX   = 1u << 4,   // texture: rtmd_overlaps_tex (same serial or storage)
    SUB_HAZ_RTMD_ALIAS = 1u << 5,   // texture: rtmd_overlaps_alias (other serial, same storage)
    SUB_HAZ_STORAGE    = SUB_HAZ_LC | SUB_HAZ_RTMD,
    SUB_HAZ_BUF_READ   = SUB_HAZ_LC | SUB_HAZ_RTMD | SUB_HAZ_UBD,
};
static inline int sub_haz_active(unsigned flags) {
    int a = 0;
    if (flags & SUB_HAZ_LC) a |= g_nlc;
    if (flags & (SUB_HAZ_RTMD | SUB_HAZ_RTMD_TEX | SUB_HAZ_RTMD_ALIAS)) a |= g_nrtmd | g_nbcp;
    if (flags & SUB_HAZ_UBD) a |= g_nubd;
    return a != 0;
}
static void sub_haz_range_(uint64_t lo, uint64_t hi, unsigned flags);
static void sub_haz_tex_(const tex_t *t, unsigned flags);
static inline void sub_haz_range(uint64_t lo, uint64_t hi, unsigned flags) {
    if (__builtin_expect(sub_haz_active(flags), 0) && hi > lo) sub_haz_range_(lo, hi, flags);
}
static inline void sub_haz_span(uint64_t addr, uint64_t len, unsigned flags) {
    if (__builtin_expect(sub_haz_active(flags), 0) && len) {
        uint64_t hi = len > UINT64_MAX - addr ? UINT64_MAX : addr + len;
        if (hi > addr) sub_haz_range_(addr, hi, flags);
    }
}
static inline void sub_haz_tex(const tex_t *t, unsigned flags) {
    if (__builtin_expect(sub_haz_active(flags), 0) && t) sub_haz_tex_(t, flags);
}
static void sub_copy(uint64_t src, uint64_t dst, uint64_t n, int replay) {
    if (!n) return;
    sub_haz_span(src, n, SUB_HAZ_STORAGE);
    sub_haz_span(dst, n, SUB_HAZ_STORAGE);
    int forward = replay && enc_open() && draw_copy_defer(src, dst, n);
    if (!forward && replay && enc_open() && sub_copy_defer_ub(src, dst, n)) return;
    rc_copy(src,dst,n);
    pend_add(dst, n, 2); g_mdx_epoch++;
    uint64_t gen = forward ? pool_gen_cur() : 0;
    void *sb, *db; uint64_t so, dof;
    if (!mtl_addr(src, n, &sb, &so) || !mtl_addr(dst, n, &db, &dof)) {
        void nvn_vpool_note(uint64_t, char *, size_t); char sn[256], dn[256]; nvn_vpool_note(src, sn, sizeof sn); nvn_vpool_note(dst, dn, sizeof dn);
        MDIE("buffer copy address is in no memory pool src=%#llx%s dst=%#llx%s n=%#llx", (unsigned long long)src, sn, (unsigned long long)dst, dn, (unsigned long long)n);
    }
    if (src != dst && src < dst + n && dst < src + n) { static int once;   // Metal leaves an overlapping copy undefined; seen only in Cuphead while its pool allocator gave out overlapping blocks (hle_nvn.c zcull_size)
        if (!once++) MLOG("[RED] buffer copy with overlapping source and destination (src %#llx dst %#llx, %llu bytes): the result is undefined", (unsigned long long)src, (unsigned long long)dst, (unsigned long long)n); }
    if (forward && gen == pool_gen_cur() && (!g_ndraw_copy || gen == g_draw_copy_pool_gen)) {
        g_draw_copy_pool_gen = gen;
        g_draw_copy[g_ndraw_copy++] = (draw_copy){src, dst, n, so, dof, (__bridge id<MTLBuffer>)sb, (__bridge id<MTLBuffer>)db};
        g_wr_epoch++;
        nvn_buffer_write_ranges(dst, n, buffer_copy_note);
        return;
    }
    id<MTL4ComputeCommandEncoder> encoder = blit_buf(src, src + n, dst, dst + n);
    if (src != dst) nvn_buffer_write_ranges(dst, n, buffer_copy_note);
    enc_b_copy_buffer(encoder, (__bridge id<MTLBuffer>)sb, so, (__bridge id<MTLBuffer>)db, dof, n);
}
void mtl_sub_copy(uint64_t src, uint64_t dst, uint64_t n) { sub_copy(src, dst, n, 0); }

// Inline uniform update (UpdateUniformBuffer): the data is copied into the submission's frame arena at encode time, then copied in order to the destination.
// Previously it was read from command memory only when the GPU executed - if the game recycles command memory before the GPU runs, it reads the bytes of the next batch of commands (SMBW's fountain water wave simulation got the wrong coefficients and diverged to ±65504).
// Using the shared frame arena (instead of allocating/retiring a fresh 1 MiB MTLBuffer on rollover) avoids steady-state Metal buffer allocations, residency set commits, and ObjC contents/gpuAddress sends.
// Inline updates inside an open render pass are deferred instead of ending the pass. Metal cannot copy into a buffer inside a render pass, so each update used to end it: all attachments stored,
// reloaded by the next pass, new encoders (Metroid Dread about 246 times a frame, Tears of the Kingdom about 50). NVN applies the update in command order, so the draws after it in the pass must
// read the new data: a draw whose uniform binding overlaps a deferred update reads a shadow. When the updates deferred in this pass cover all of the binding the shader can read, the shadow is
// made of them alone, latest first per byte (exactly what the GPU would read, whatever earlier frames still have in flight); when they cover only part of it, the rest comes from memory (ubp_get).
// The real copies are encoded in order when the pass ends (rp_end), so later passes and the CPU see them as before. The pass still ends before a draw that would need more: a partly covered binding
// whose rest memory cannot give, or a read of the deferred data through a vertex, index, indirect or storage buffer (ubd_conflict). DM_NVN_UB_DEFER=0 turns it off
static inline void args_dirty_all(void); static int ubd_dirty(uint64_t lo, uint64_t hi);
typedef struct { uint64_t lo, hi, plo, phi, gpu; size_t off; __unsafe_unretained id<MTLBuffer> buf; } ubd_ent;   // data at buf + off (the ubs ring; a ring block replaced meanwhile lives until this submission completes); [plo, phi): physical backing span when aliased and contiguous
enum { UBD_MAX = 512, UBD_PRUN_MAX = 128 };
typedef struct { uint64_t lo, hi; } ubd_prun_ent;   // extra physical backing runs for multi-run sparse deferred updates
static ubd_ent g_ubd[UBD_MAX]; static int g_nubd, g_ubd_has_copy;   // g_ubd_has_copy: at least one entry came from sub_copy_defer_ub (landed before sub_cut commits g_cb so it stays in the g_cbgen b2b_note recorded)
static ubd_prun_ent g_ubd_prun[UBD_PRUN_MAX]; static int g_ubd_nprun;
static int g_ubd_has_alias, g_ubd_phys_unknown;   // g_ubd_has_alias: any deferred entry touches sparse virtual or sparse-backed physical memory; g_ubd_phys_unknown: shadow/unmapped/overflowed runs
static uint64_t g_ubd_sparse_gen;                 // nvn_sparse_gen_fast() when g_ubd was populated
static uint64_t g_ubd_penv_lo = UINT64_MAX, g_ubd_penv_hi;   // physical backing envelope of all aliased g_ubd entries
static inline int ubd_sparse_fast_ok(void) { return !g_ubd_has_alias && g_ubd_sparse_gen == nvn_sparse_gen_fast(); }
static uint64_t g_ubd_deferred, g_ubd_conflicts;   // updates deferred, passes ended before a draw that needed more (the residency set line)
static int ubd_on(void) { static int v = -1; if (v < 0) { const char *e = getenv("DM_NVN_UB_DEFER"); v = !(e && !strcmp(e, "0")); if (!v) MLOG("DM_NVN_UB_DEFER=0: uniform updates inside a pass end the pass as before"); } return v; }
void mtl_ubd_stats(uint64_t *deferred, uint64_t *conflicts) { *deferred = g_ubd_deferred; *conflicts = g_ubd_conflicts; }
// Across passes (DM_NVN_UB_LAZY=n, at most n updates kept past a pass end, default 160; 0 = landed at every pass end as before): the deferred updates are not landed when their pass ends but
// when something needs the memory itself: a copy or dispatch (they go into that compute encoder first), a draw that reads them other than as a uniform buffer the shadows cover
// (ubd_conflict), the end of the submission, more than n of them. An update with no pass
// open is deferred too, unless a compute encoder is open (it then goes in there). Breath of the Wild had about 45 small copy encoders between its render passes a frame, each with
// 10-50 µs of idle GPU before and after it: GPU time 9.3 → 8.0 ms a frame, frame 11.9 → 10.7 ms at the 120 fps cap (M2 Max), for about 0.8 ms more translation (more shadows).
// The list can then hold hundreds of updates: a page filter answers most lookups without the scan
static int ubd_lazy(void) { static int v = -1; if (v < 0) { const char *e = getenv("DM_NVN_UB_LAZY"); v = e ? atoi(e) : 160; if (v < 0) v = 0; } return v; }   // the most updates kept across a pass end (0 = off)
enum { UBD_PF = 1024, UBD_PF_MAX = UBD_PF / 2 };   // keep load factor <= 50% so open-addressing probes stay short and always terminate
static uint64_t g_ubd_pf[UBD_PF];   // out-of-window pages (address >> 12, +1) the deferred updates touch, open addressing; cleared when the list is landed
static int g_ubd_pf_n;              // occupied slots in g_ubd_pf
static int g_ubd_pf_full;           // g_ubd_pf reached UBD_PF_MAX: out-of-window lookups fall back to exact scan while the bitmap stays active
static int g_ubd_wide;              // an update spans more than 16 pages: the filter is skipped
static uint64_t g_ubd_env_lo = UINT64_MAX, g_ubd_env_hi;   // the span of every update listed since the list was last emptied: a range outside it hits none (vertex, index and
                                                          // storage buffers in other pools, most of each draw's lookups), answered before the page filter
static inline unsigned ubd_pf_slot(uint64_t pg) { return (unsigned)((pg * 0x9E3779B97F4A7C15ull) >> 54) & (UBD_PF - 1); }
// Pages inside an 8 GiB bitmap window live in the bitmap alone: one load per page instead of probing the table, which was
// most of the filter's cost (each draw asks for every buffer it binds). The window anchors dynamically on the first deferred
// update (aligned down to 8 GiB, so Switch 1 at 0x70_0000_0000 and Switch 2 pools across the 128 GiB alias region both hit
// the O(1) bitmap). Pages outside the active 8 GiB window use g_ubd_pf only, so in-window updates cannot saturate the hash table.
enum { UBD_BM_SHIFT = 21, UBD_BM_DIRTY_MAX = 2048 };   // pages in the window; dirty-word log so subsumed updates never leak set bits across ubd_flush
static const uint64_t UBD_BM_BASE = 0x7000000000ull;   // default anchor (Switch 1 guest VA base)
static uint64_t g_ubd_bm_base = UBD_BM_BASE;
static int g_ubd_bm_anchored;
static uint64_t g_ubd_bm[(1u << UBD_BM_SHIFT) / 64];
static uint32_t g_ubd_bm_dirty[UBD_BM_DIRTY_MAX];
static int g_ubd_bm_n, g_ubd_bm_over;
// Sorted, disjoint union of deferred update ranges (merging adjacent intervals too so ubd_hits and ubd_covers are one O(log K) binary search).
typedef struct { uint64_t lo, hi; } ubd_cov_ent;
static ubd_cov_ent g_ubd_cov[UBD_MAX];
static int g_nubd_cov, g_ubd_cov_over;
static inline int ubd_cov_find(uint64_t lo) {
    int a = 0, b = g_nubd_cov;
    while (a < b) { int m = a + ((b - a) >> 1); if (g_ubd_cov[m].hi <= lo) a = m + 1; else b = m; }
    return a;
}
static void ubd_cov_add(uint64_t lo, uint64_t hi) {
    if (g_ubd_cov_over || hi <= lo) return;
    int a = 0, b = g_nubd_cov;
    while (a < b) { int m = a + ((b - a) >> 1); if (g_ubd_cov[m].hi < lo) a = m + 1; else b = m; }
    int k = a;
    if (k < g_nubd_cov && g_ubd_cov[k].lo <= lo && hi <= g_ubd_cov[k].hi) return;
    uint64_t nl = lo, nh = hi;
    int m = k;
    while (m < g_nubd_cov && g_ubd_cov[m].lo <= nh) {
        if (g_ubd_cov[m].lo < nl) nl = g_ubd_cov[m].lo;
        if (g_ubd_cov[m].hi > nh) nh = g_ubd_cov[m].hi;
        m++;
    }
    int nnew = g_nubd_cov - (m - k) + 1;
    if (nnew > UBD_MAX) { g_ubd_cov_over = 1; return; }
    if (m != k + 1 && m < g_nubd_cov) memmove(&g_ubd_cov[k + 1], &g_ubd_cov[m], (size_t)(g_nubd_cov - m) * sizeof *g_ubd_cov);
    g_ubd_cov[k] = (ubd_cov_ent){nl, nh};
    g_nubd_cov = nnew;
}
static void ubd_pf_add(uint64_t lo, uint64_t hi) {
    if (hi <= lo) return;
    if (lo < g_ubd_env_lo) g_ubd_env_lo = lo; if (hi > g_ubd_env_hi) g_ubd_env_hi = hi;
    ubd_cov_add(lo, hi);
    if (!g_ubd_bm_anchored) {
        g_ubd_bm_anchored = 1;
        g_ubd_bm_base = lo & ~(((uint64_t)1 << (12 + UBD_BM_SHIFT)) - 1);
    }
    if (g_ubd_wide) return;
    if (((hi - 1) >> 12) - (lo >> 12) > 16) { g_ubd_wide = 1; return; }
    uint64_t bm_pg = g_ubd_bm_base >> 12;
    for (uint64_t pg = lo >> 12; pg <= (hi - 1) >> 12; pg++) {
        uint64_t b = pg - bm_pg;
        if (b < (1u << UBD_BM_SHIFT)) {
            uint32_t w = (uint32_t)(b >> 6);
            uint64_t bit = 1ull << (b & 63);
            if (!(g_ubd_bm[w] & bit)) {
                if (!g_ubd_bm[w]) {
                    if (g_ubd_bm_n < UBD_BM_DIRTY_MAX) g_ubd_bm_dirty[g_ubd_bm_n++] = w;
                    else g_ubd_bm_over = 1;
                }
                g_ubd_bm[w] |= bit;
            }
        } else if (!g_ubd_pf_full) {
            unsigned k = ubd_pf_slot(pg);
            while (g_ubd_pf[k] && g_ubd_pf[k] != pg + 1) k = (k + 1) & (UBD_PF - 1);
            if (!g_ubd_pf[k]) {
                if (g_ubd_pf_n >= UBD_PF_MAX) g_ubd_pf_full = 1;
                else { g_ubd_pf[k] = pg + 1; g_ubd_pf_n++; }
            }
        }
    }
}
static inline int ubd_pf_hit(uint64_t lo, uint64_t hi) {
    if (hi <= lo || hi <= g_ubd_env_lo || lo >= g_ubd_env_hi) return 0;
    if (g_ubd_wide || ((hi - 1) >> 12) - (lo >> 12) > 16) return 1;
    uint64_t bm_base = g_ubd_bm_base;
    if (lo >= bm_base) {
        uint64_t p0 = (lo - bm_base) >> 12, p1 = (hi - 1 - bm_base) >> 12;
        if (p1 < (1u << UBD_BM_SHIFT)) {
            for (uint64_t pg = p0; pg <= p1; pg++) if ((g_ubd_bm[pg >> 6] >> (pg & 63)) & 1) return 1;
            return 0;
        }
    }
    uint64_t bm_pg = bm_base >> 12;
    for (uint64_t pg = lo >> 12; pg <= (hi - 1) >> 12; pg++) {
        uint64_t b = pg - bm_pg;
        if (b < (1u << UBD_BM_SHIFT)) {
            if ((g_ubd_bm[b >> 6] >> (b & 63)) & 1) return 1;
        } else {
            if (g_ubd_pf_full) return 1;
            unsigned k = ubd_pf_slot(pg);
            for (unsigned step = 0; step < UBD_PF && g_ubd_pf[k]; step++, k = (k + 1) & (UBD_PF - 1))
                if (g_ubd_pf[k] == pg + 1) return 1;
        }
    }
    return 0;
}
static void ubd_bm_clear(void) {
    if (g_ubd_bm_over) { memset(g_ubd_bm, 0, sizeof g_ubd_bm); g_ubd_bm_over = 0; g_ubd_bm_n = 0; return; }
    for (int i = 0; i < g_ubd_bm_n; i++) g_ubd_bm[g_ubd_bm_dirty[i]] = 0;
    g_ubd_bm_n = 0;
}
static void ubd_pf_reset(void) {
    ubd_bm_clear();
    g_ubd_bm_anchored = 0; g_ubd_bm_base = UBD_BM_BASE;
    g_nubd_cov = 0; g_ubd_cov_over = 0;
    if (g_ubd_pf_n) { memset(g_ubd_pf, 0, sizeof g_ubd_pf); g_ubd_pf_n = 0; }
    g_ubd_pf_full = 0; g_ubd_wide = 0; g_ubd_env_lo = UINT64_MAX; g_ubd_env_hi = 0;
    g_ubd_has_alias = 0; g_ubd_phys_unknown = 0; g_ubd_nprun = 0;
    g_ubd_penv_lo = UINT64_MAX; g_ubd_penv_hi = 0;
    g_ubd_sparse_gen = nvn_sparse_gen_fast();
}
static int ubd_prun_collect(uint64_t p, uint64_t n) {
    if (!n) return 0;
    if (n > UINT64_MAX - p || g_ubd_nprun >= UBD_PRUN_MAX) return 1;
    uint64_t phi = p + n;
    g_ubd_prun[g_ubd_nprun++] = (ubd_prun_ent){p, phi};
    if (p < g_ubd_penv_lo) g_ubd_penv_lo = p;
    if (phi > g_ubd_penv_hi) g_ubd_penv_hi = phi;
    return 0;
}
static void ubd_note_phys(uint64_t lo, uint64_t hi, int was_empty, uint64_t *plo_out, uint64_t *phi_out) {
    *plo_out = 0; *phi_out = 0;
    uint64_t sgen = nvn_sparse_gen_fast();
    if (!sgen) return;
    if (was_empty) g_ubd_sparse_gen = sgen;
    else if (g_ubd_sparse_gen != sgen) { g_ubd_has_alias = 1; g_ubd_phys_unknown = 1; return; }
    if (!nvn_sparse_read_alias(lo, hi)) return;
    g_ubd_has_alias = 1;
    uint64_t n = hi - lo;
    uint64_t plo = nvn_sparse_backing_span(lo, n);
    if (plo && n <= UINT64_MAX - plo) {
        uint64_t phi = plo + n;
        *plo_out = plo; *phi_out = phi;
        if (plo < g_ubd_penv_lo) g_ubd_penv_lo = plo;
        if (phi > g_ubd_penv_hi) g_ubd_penv_hi = phi;
        return;
    }
    if (nvn_sparse_backing_address_hits(lo, n, ubd_prun_collect)) g_ubd_phys_unknown = 1;
}
static int ubd_hits_scan(uint64_t lo, uint64_t hi) {
    if (hi <= lo || !ubd_pf_hit(lo, hi)) return 0;
    if (__builtin_expect(!g_ubd_cov_over, 1)) {
        int i = ubd_cov_find(lo);
        return i < g_nubd_cov && g_ubd_cov[i].lo < hi;
    }
    for (int i = 0; i < g_nubd; i++) if (lo < g_ubd[i].hi && g_ubd[i].lo < hi) return 1;
    return 0;
}
// Whether the deferred updates cover [lo, hi) entirely (any order of overlap): one binary search over the merged interval union g_ubd_cov
static int ubd_covers_scan(uint64_t lo, uint64_t hi) {
    if (hi <= lo) return 1;
    if (lo < g_ubd_env_lo || hi > g_ubd_env_hi) return 0;
    if (__builtin_expect(!g_ubd_cov_over, 1)) {
        int i = ubd_cov_find(lo);
        return i < g_nubd_cov && g_ubd_cov[i].lo <= lo && hi <= g_ubd_cov[i].hi;
    }
    for (uint64_t at = lo; at < hi;) { uint64_t next = at;
        for (int i = 0; i < g_nubd; i++) if (g_ubd[i].lo <= at && g_ubd[i].hi > next) next = g_ubd[i].hi;
        if (next == at) return 0; at = next; }
    return 1;
}
// Answers of the two lookups above for the list as it is now (g_ubd_ver changes with every update deferred and every landing). Each draw asks about every buffer it binds, about
// 29,000 times a frame in Breath of the Wild, and consecutive draws bind mostly the same ranges between two updates: the scans of the list (up to 160 updates kept across passes) and its
// page filter were about 8% of the submit thread's cycles. A small table remembers the last answers per range.
static uint64_t g_ubd_ver = 1;
static uint64_t g_ubd_hitn;   // incremented on nonzero ubd_hits / ubd_overlaps_phys / ubd_alias_hits
static uint64_t g_ubd_partn;  // incremented on partial-cover ubp_get lookups in ubd_conflict_b (not cacheable because ubp_get depends on live GPU write hazards)
static uint64_t g_vbuf_ubd_ver, g_vbuf_ubd_sgen; static uint16_t g_vbuf_ubd_clean;   // vertex stream slots (bit s) proven outside g_ubd for (g_vbuf_ubd_ver, g_vbuf_ubd_sgen)
typedef struct { uint64_t lo, hi, ver, sgen, shadow; int8_t hits, covers, phits, ahits; } ubd_memo_ent;   // shadow: ubd_shadow's GPU address (frame arena, kept until the submission ends, when the list is landed), 0 = not made
enum { UBD_MEMO = 512 };
static ubd_memo_ent g_ubd_memo[UBD_MEMO];
static inline ubd_memo_ent *ubd_memo(uint64_t lo, uint64_t hi) {
    uint64_t sgen = nvn_sparse_gen_fast();
    ubd_memo_ent *m = &g_ubd_memo[(unsigned)(((lo * 0x9E3779B97F4A7C15ull) ^ (hi * 0xC2B2AE3D27D4EB4Full)) >> 55) & (UBD_MEMO - 1)];
    if (m->ver != g_ubd_ver || m->sgen != sgen || m->lo != lo || m->hi != hi) { m->lo = lo; m->hi = hi; m->ver = g_ubd_ver; m->sgen = sgen; m->hits = m->covers = m->phits = m->ahits = -1; m->shadow = 0; }
    return m;
}
static int ubd_hits(uint64_t lo, uint64_t hi) {
    if (hi <= lo || !ubd_pf_hit(lo, hi)) return 0;   // the page filter answers most lookups (vertex and index buffers, other pools) without the table
    ubd_memo_ent *m = ubd_memo(lo, hi);
    if (m->hits < 0) {
        if (__builtin_expect(!g_ubd_cov_over, 1)) {
            int i = ubd_cov_find(lo);
            int h = i < g_nubd_cov && g_ubd_cov[i].lo < hi;
            m->hits = (int8_t)h;
            m->covers = (int8_t)(h && g_ubd_cov[i].lo <= lo && hi <= g_ubd_cov[i].hi);
        } else {
            m->hits = (int8_t)ubd_hits_scan(lo, hi);
        }
    }
    int r = m->hits != 0;
    g_ubd_hitn += (uint64_t)r;
    return r;
}
static int ubd_phys_run_scan(uint64_t plo, uint64_t phi, int alias_only, uint64_t v_delta, int v_delta_valid) {
    if (phi <= plo || phi <= g_ubd_penv_lo || plo >= g_ubd_penv_hi) return 0;
    for (int i = 0; i < g_nubd; i++) {
        const ubd_ent *e = &g_ubd[i];
        if (!e->plo || plo >= e->phi || e->plo >= phi) continue;
        // For CBUF/UBO shadow checks (alias_only), ignore an entry mapped with the exact same virtual-to-physical
        // offset as this single-run reader: ubd_hits/ubd_shadow already serve same-virtual writes without splitting.
        if (alias_only && v_delta_valid && (uint64_t)(e->plo - e->lo) == v_delta) continue;
        return 1;
    }
    for (int i = 0; i < g_ubd_nprun; i++) {
        if (plo < g_ubd_prun[i].hi && g_ubd_prun[i].lo < phi) return 1;
    }
    return 0;
}
static int g_ubd_phys_alias_only;
static int ubd_phys_cb(uint64_t p, uint64_t n) {
    if (!n) return 0;
    uint64_t hi = n > UINT64_MAX - p ? UINT64_MAX : p + n;
    return ubd_phys_run_scan(p, hi, g_ubd_phys_alias_only, 0, 0);
}
static int ubd_phys_scan_(uint64_t lo, uint64_t hi, int alias_only) {
    uint64_t sgen = nvn_sparse_gen_fast();
    if (!g_ubd_has_alias && g_ubd_sparse_gen == sgen) return 0;
    if (!nvn_sparse_read_alias(lo, hi)) return 0;
    if (g_ubd_phys_unknown || g_ubd_sparse_gen != sgen) return 1;
    uint64_t n = hi - lo;
    uint64_t blo = nvn_sparse_backing_span(lo, n);
    if (blo && n <= UINT64_MAX - blo)
        return ubd_phys_run_scan(blo, blo + n, alias_only, (uint64_t)(blo - lo), 1);
    g_ubd_phys_alias_only = alias_only;
    return nvn_sparse_backing_address_hits(lo, n, ubd_phys_cb);
}
// Shared physical-overlap check for deferred uniform/copy writes (g_ubd).
// Falls straight through to virtual ubd_hits when no deferred entry aliases sparse memory; otherwise
// checks both virtual overlap and physical-backing overlap across all alias directions (V1<->V2, P<->V)
// while preserving deferral whenever physical memory genuinely does not overlap.
static int ubd_overlaps_phys(uint64_t lo, uint64_t hi) {
    if (!g_nubd || hi <= lo) return 0;
    if (__builtin_expect(ubd_sparse_fast_ok(), 1)) return ubd_hits(lo, hi);
    if (ubd_hits(lo, hi)) return 1;
    ubd_memo_ent *m = ubd_memo(lo, hi);
    if (m->phits < 0) m->phits = (int8_t)ubd_phys_scan_(lo, hi, 0);
    int r = m->phits != 0;
    g_ubd_hitn += (uint64_t)r;
    return r;
}
// Whether any deferred write at a different virtual mapping aliases [lo, hi)'s physical memory
// (used by CBUF/UBO readers that can shadow same-virtual deferred updates but must land cross-alias ones).
static int ubd_alias_hits(uint64_t lo, uint64_t hi) {
    if (!g_nubd || hi <= lo || __builtin_expect(ubd_sparse_fast_ok(), 1)) return 0;
    ubd_memo_ent *m = ubd_memo(lo, hi);
    if (m->ahits < 0) m->ahits = (int8_t)ubd_phys_scan_(lo, hi, 1);
    int r = m->ahits != 0;
    g_ubd_hitn += (uint64_t)r;
    return r;
}
static int ubd_covers(uint64_t lo, uint64_t hi) {
    if (hi <= lo) return 1;
    ubd_memo_ent *m = ubd_memo(lo, hi); if (m->covers < 0) m->covers = (int8_t)ubd_covers_scan(lo, hi); return m->covers;
}
// GPU address of the shadow of uniform range [lo, hi) (ubd_covers holds): one deferred update holding all of it and suitably aligned is used in place; otherwise the updates are laid into the arena in order
static uint64_t ubd_shadow_(uint64_t lo, uint64_t hi);
static uint64_t ubd_shadow(uint64_t lo, uint64_t hi) {   // the same range again before the list changes takes the copy already made (each draw that re-encodes its arguments asks)
    ubd_memo_ent *m = ubd_memo(lo, hi); if (!m->shadow) m->shadow = ubd_shadow_(lo, hi); return m->shadow;
}
static uint64_t ubd_shadow_(uint64_t lo, uint64_t hi) {
    for (int i = g_nubd - 1; i >= 0; i--) { const ubd_ent *e = &g_ubd[i];
        if (e->lo <= lo && hi <= e->hi) { int later = 0; for (int j = i + 1; j < g_nubd; j++) later |= lo < g_ubd[j].hi && g_ubd[j].lo < hi;
            uint64_t g = e->gpu + (lo - e->lo); if (!later && !(g & 15)) return g; break; } }
    id<MTLBuffer> ab; size_t o = arena_alloc((size_t)(hi - lo), &ab); uint8_t *d = (uint8_t *)ab.contents + o;
    for (int i = 0; i < g_nubd; i++) { const ubd_ent *e = &g_ubd[i]; uint64_t a = e->lo > lo ? e->lo : lo, b = e->hi < hi ? e->hi : hi;
        if (a < b) memcpy(d + (a - lo), (const uint8_t *)e->buf.contents + e->off + (a - e->lo), (size_t)(b - a)); }
    return ab.gpuAddress + o;
}
// Encode the deferred copies in order (rp_end, once the pass has ended)
static void ubd_flush(void) {
    ubd_pf_reset(); int n = g_nubd; g_nubd = g_ubd_has_copy = 0; g_ubd_ver++; g_ubo_rc_gen++; g_hu_gen++;
    for (int i = 0; i < n; i++) { const ubd_ent *e = &g_ubd[i]; void *db; uint64_t dof;
        if (!mtl_addr(e->lo, e->hi - e->lo, &db, &dof)) continue;
        enc_b_copy_buffer(blit_buf(0, 0, e->lo, e->hi), e->buf, e->off, (__bridge id<MTLBuffer>)db, dof, e->hi - e->lo); g_gp_ubd++; }
}
// The bytes [lo, lo+n) as the deferred updates leave them (ubd_covers holds): for bindless handles read from uniform memory (ubo_handle)
static void ubd_read(uint64_t lo, size_t n, void *out) {
    for (int i = 0; i < g_nubd; i++) { const ubd_ent *e = &g_ubd[i]; uint64_t a = e->lo > lo ? e->lo : lo, b = e->hi < lo + n ? e->hi : lo + n;
        if (a < b) memcpy((uint8_t *)out + (a - lo), (const uint8_t *)e->buf.contents + e->off + (a - e->lo), (size_t)(b - a)); }
}
// Bindings the deferred updates cover only in part. The rest of the binding is what memory holds when the pass runs on the GPU. The shadow then starts from memory as the CPU sees it at encode
// time and lays over it every inline update queued in this submission that overlaps it, in queue order (earlier passes' updates, encoded but not yet run, and this pass's deferred ones): exactly
// what the GPU would read. It is made only when nothing else can have written the range by then: no copy, fill or feedback write queued in this submission (pend kinds 2–4), no writable storage
// buffer, texture→buffer copy or counter report over it in this submission (sbw), and no GPU write of an earlier submission still running (gw, by 4 KB page). Otherwise the pass ends as before.
// Breath of the Wild updates part of a bound block about 226 times a frame outdoors and ended a pass for nearly every one (about 900 MB of attachment loads and stores a frame on an iPhone).
// DM_NVN_UB_PARTIAL=0 turns it off
static int ub_partial_on(void) { static int v = -1; if (v < 0) { const char *e = getenv("DM_NVN_UB_PARTIAL"); v = !(e && !strcmp(e, "0")); if (!v) MLOG("DM_NVN_UB_PARTIAL=0: a binding the deferred uniform updates cover only in part ends the pass as before"); } return v; }
static uint64_t g_ubp_made, g_ubp_reused, g_ubp_refused;   // partial shadows made / taken from the cache / refused (the pass ended), for the residency set line
static uint64_t g_ubp_why[6];   // why ubp_get refused: 0 too large or off, 1 other GPU writes in this submission (sbw), 2 GPU writes of an earlier submission still running, 3 a copy, fill or feedback write queued, 4 unreadable or too many writes, 5 a report of an earlier submission still to land (hw_live)
// Submit-time snapshots (ubq / b2tq / sbq) and cross-submission GPU write history live in nvn_mem.m (Layer 1).
// mtl_ubq_set stays here so Layer 1 never touches replay-side UBO/handle caches.
void mtl_ubq_set(mtl_ubq *t) { g_ubq_cur_tab = t; g_ubo_rc_gen++; g_hu_gen++; }
static void hw_note(uint64_t addr) {
    if (nvn_sparse_alias(addr, addr + 16)) g_hw_virtual_fence = g_fence + 1;
    if (g_nhw_sub == g_hw_cap) { int c = g_hw_cap ? g_hw_cap * 2 : 256; uint64_t *p = realloc(g_hw_sub, (size_t)c * sizeof *p); if (!p) { g_sbw_over = 1; return; } g_hw_sub = p; g_hw_cap = c; }   // over: every page counts as written (gw_commit)
    g_hw_sub_lo = g_nhw_sub ? MIN(g_hw_sub_lo, addr) : addr;
    g_hw_sub_hi = g_nhw_sub ? MAX(g_hw_sub_hi, addr + 16) : addr + 16;
    g_hw_sub[g_nhw_sub++] = addr;
}
// The records this submission's reports write (hw_note), by their own 16 bytes: a report's page holds other words no report writes (Nintendo Switch Sports Resort's agl compares a
// timestamp record with the word 16 bytes on, which only the CPU writes; counted by page, that word was unknown and the clear the condition skips ran)
static int hw_sub_hits(uint64_t lo, uint64_t hi) {
    if (!g_nhw_sub || hi <= g_hw_sub_lo || g_hw_sub_hi <= lo) return 0;
    for (int i = 0; i < g_nhw_sub; i++) if (lo < g_hw_sub[i] + 16 && g_hw_sub[i] < hi) return 1;
    return 0;
}
// Coalesce contiguous, duplicate, and overlapping GPU write spans within one submission before inserting into g_ubwp and g_gwx.
typedef struct { uint64_t lo, hi; } gw_span;
_Static_assert(!offsetof(gw_span, lo) && offsetof(gw_span, hi) == sizeof(uint64_t) && !offsetof(gwi_ent, lo) && offsetof(gwi_ent, hi) == sizeof(uint64_t), "gw_put_whole reads lo and hi as the first two words");
static gw_span *g_gw_span; static int g_gw_span_cap;
static int gw_span_cmp(const void *a, const void *b) {
    uint64_t x = ((const gw_span *)a)->lo, y = ((const gw_span *)b)->lo;
    return (x > y) - (x < y);
}
static int gw_span_push(int n, int *sorted, uint64_t lo, uint64_t hi) {
    if (hi <= lo) return n;
    if (n && lo <= g_gw_span[n - 1].hi && g_gw_span[n - 1].lo <= hi) {
        if (lo < g_gw_span[n - 1].lo) {
            g_gw_span[n - 1].lo = lo;
            if (n > 1 && lo < g_gw_span[n - 2].lo) *sorted = 0;
        }
        if (hi > g_gw_span[n - 1].hi) g_gw_span[n - 1].hi = hi;
        return n;
    }
    if (n == g_gw_span_cap) {
        if (g_gw_span_cap > INT_MAX / 2) return -1;
        int c = g_gw_span_cap ? g_gw_span_cap * 2 : 512;
        gw_span *p = realloc(g_gw_span, (size_t)c * sizeof *p);
        if (!p) return -1;
        g_gw_span = p; g_gw_span_cap = c;
    }
    if (n && lo < g_gw_span[n - 1].lo) *sorted = 0;
    g_gw_span[n].lo = lo; g_gw_span[n].hi = hi;
    return n + 1;
}
// The submission's GPU writes go into the page tables with its fence (mtl_sub_commit)
static void gw_commit(uint64_t fence) {
    uint64_t done = g_done;
    gww_prune(done);
    ubwp_wide_prune();
    if ((g_pend_over || g_sbw_over) && fence > g_gw_all) g_gw_all = fence;
    int nsp = 0, sorted = 1;
    for (int e = 0; e < g_npend; e++) {
        if (g_pend_kind[e] == 1 && g_pend_upd[e]) { const upd_ent *u = &g_upd[g_pend_upd[e] - 1]; um_put(g_pend_lo[e], g_pend_hi[e], upd_cpu(u) + (g_pend_lo[e] - u->lo), fence, done); }
        else { int nn = gw_span_push(nsp, &sorted, g_pend_lo[e], g_pend_hi[e]); if (nn >= 0) nsp = nn; else gw_put_in(g_gwx, GW_BITS, g_pend_lo[e], g_pend_hi[e], fence, done); }
    }
    for (uint32_t i = 0; i < g_nsbw; i++) {
        unsigned h = g_sbw_list[i];
        if ((g_sbwp[h].src & SBW_GPU) && g_sbwp[h].lo <= g_sbwp[h].hi) {
            uint64_t pa = g_sbwp[h].page << 12;
            uint64_t lo = pa + 16u * g_sbwp[h].lo;
            uint64_t len = 16u * (uint64_t)(g_sbwp[h].hi - g_sbwp[h].lo + 1u);
            uint64_t hi = len > UINT64_MAX - lo ? UINT64_MAX : lo + len;
            int nn = gw_span_push(nsp, &sorted, lo, hi);
            if (nn >= 0) nsp = nn; else gw_put_in(g_gwx, GW_BITS, lo, hi, fence, done);
        }
    }   // reports: below
    if (nsp > 1) {
        if (!sorted) qsort(g_gw_span, (size_t)nsp, sizeof *g_gw_span, gw_span_cmp);
        int m = 0;
        for (int i = 1; i < nsp; i++) {
            if (g_gw_span[i].lo <= g_gw_span[m].hi) {
                if (g_gw_span[i].hi > g_gw_span[m].hi) g_gw_span[m].hi = g_gw_span[i].hi;
            } else {
                g_gw_span[++m] = g_gw_span[i];
            }
        }
        nsp = m + 1;
    }
    int nw = 0;
    for (int i = 0; i < nsp; i++) {
        int c = gwi_first(&g_sbw_w, g_gw_span[i].lo);
        if (c < g_sbw_w.n && g_sbw_w.v[c].lo <= g_gw_span[i].lo && g_sbw_w.v[c].hi >= g_gw_span[i].hi) continue;   // inside a range that goes in whole below, with the same fence
        if (((g_gw_span[i].hi - 1) >> 12) - (g_gw_span[i].lo >> 12) >= GW_PAGES) g_gw_span[nw++] = g_gw_span[i];
        else gw_put_in(g_gwx, GW_BITS, g_gw_span[i].lo, g_gw_span[i].hi, fence, done);
    }
    if (nw) gw_put_whole(g_gw_span, sizeof *g_gw_span, nw, fence);
    if (g_sbw_w.n) gw_put_whole(g_sbw_w.v, sizeof *g_sbw_w.v, g_sbw_w.n, fence);
    int ring = g_nhw_sub <= HW_N && (!g_nhw_sub || g_hwr[(g_nhwr + (uint64_t)g_nhw_sub - 1) % HW_N].fence <= done);   // the slots they take have finished (the farthest is the newest of them)
    if (!ring) g_hw_overflow_fence = fence;
    for (int i = 0; i < g_nhw_sub; i++) { uint64_t a = g_hw_sub[i];
        if (ring) { unsigned q = (unsigned)(g_nhwr++ % HW_N); gw_note_evict(g_hwr[q].fence); g_hwr[q].lo = a; g_hwr[q].fence = fence; gw_put_in(g_gwr, GWR_BITS, a, a + 16, fence, done); }
        else gw_put(a, a + 16, fence, done); }
}
// The writes queued in this submission from index since on that overlap [a, b), newest first, into out (room for every entry a lookup can meet); -1 when they cannot all be told
static int pend_since(uint64_t a, uint64_t b, int since, int *out) {
    if (g_pend_over) return -1;
    if (since >= g_npend || !g_pend_lv || a >= g_pend_max_hi || b <= g_pend_min_lo) return 0;
    int n = 0; uint64_t last = b - 1;
    unsigned s0 = pend_shift(__builtin_ctz(g_pend_lv)), lim = (g_npend - since) > 32 ? PEND_LAST_SPAN : PEND_SPAN;
    if ((last >> s0) - (a >> s0) >= lim) { for (int e = g_npend - 1; e >= since; e--) if (a < g_pend_hi[e] && g_pend_lo[e] < b) out[n++] = e; return n; }   // every entry, newest first
    for (uint32_t m = g_pend_lv; m; m &= m - 1) { int lv = __builtin_ctz(m); unsigned s = pend_shift(lv);
        for (uint64_t g = a >> s; g <= last >> s; g++) { unsigned bk = pend_bucket(g, lv); if (g_pend_hgen[bk] != g_pend_gen) continue;
            for (int k = g_pend_head[bk]; k >= 0 && g_pend_node[k].e >= since; k = g_pend_node[k].next) { int e = g_pend_node[k].e; if (a < g_pend_hi[e] && g_pend_lo[e] < b) out[n++] = e; } } }   // chains run newest first
    if (n > 1) {   // several chains, or one entry twice in a chain: newest first, each once (already in order for one chain)
        for (int i = 1; i < n; i++) { int v = out[i], j = i; while (j > 0 && out[j - 1] < v) { out[j] = out[j - 1]; j--; } out[j] = v; }
        int m = 1; for (int i = 1; i < n; i++) if (out[i] != out[m - 1]) out[m++] = out[i];
        n = m; }
    return n;
}
int nvn_host_readable(uint64_t a, uint64_t n);   // hle_nvn.c: guest memory and sparse pools
// Only read copy sources that the command stream proves, or memory with no
// unfinished GPU writer. Never use stale mapped bytes to replace an unknown copy.
static uint8_t rc_source(uint64_t a, unsigned n, uint8_t *out, int *unreliable) {
    uint8_t known=0;
    for (unsigned b=0;b<n;b++) {
        uint64_t p=a+b; rc_report *r=rc_containing(p);
        if (r) {
            unsigned off=(unsigned)(p-r->addr);
            if (r->unreliable || r->opaque_unreliable || (r->reported && (r->report_dirty || !rc_fence_done(r->report_fence)))) *unreliable=1;
            if (r->opaque_later) continue;
            if ((r->reported && r->gpu_epoch!=g_rc_gpu_epoch) || rc_gpu_unknown(r)) { *unreliable=1; continue; }
            if (!r->dirty && rc_fence_done(r->fence)) {
                if (r->readable && !r->unreliable && !r->opaque_unreliable) { out[b]=*(const volatile uint8_t *)p; known|=(uint8_t)(1u<<b); }
            } else if (r->known>>off&1) { out[b]=((const uint8_t *)&r->value)[off]; known|=(uint8_t)(1u<<b); }
            continue;
        }
        int kind, page=sbw_slot(p>>12,0);
        if (pend_read(p,1,&out[b],&kind)) known|=(uint8_t)(1u<<b);
        else if (!pend_hits(p,1) && !g_sbw_over && !sbw_hits(p,p+1) && !(page>=0 && (g_sbwp[page].src & SBW_REPORT) && hw_sub_hits(p,p+1)) && !gw_live(p,p+1) && nvn_host_readable(p,1)) {
            out[b]=*(const uint8_t *)p; known|=(uint8_t)(1u<<b);
        }
    }
    return known;
}
// Shadows made from memory, per range. One is kept while no write is queued after it (the draws after an update bind the same block again and again); the next one for the same range starts
// from it and lays over only the writes queued since (the game rewrites one block hundreds of times a submission). A range read whole from memory once is not read from memory again in the submission
enum { UBP_CACHE = 16, UBP_MAX_BYTES = 65536 };
typedef struct { uint64_t lo, hi, gpu; uint8_t *cpu; int npend; uint32_t gen, sbw; uint64_t ready; } ubp_ent;   // sbw: g_sbw_gen when the other writes were last checked; ready: copy ops that fill it (ubc_push)
static uint64_t g_ubp_ready;   // ready of the last uniform shadow (a CPU read of it waits for that: ubc_wait)
static ubp_ent g_ubpc[UBP_CACHE]; static unsigned g_ubpc_i;
// The bytes [lo, hi) as the GPU will read them at this point of the submission, or 0 when they cannot be known.
static int ubp_shadow(uint64_t lo, uint64_t hi, uint64_t *gpu, const uint8_t **cpu) {
    if (hi <= lo || hi - lo > UBP_MAX_BYTES) { g_ubp_why[0]++; return 0; }
    // A failed write registration can leave both the pending count and the storage generation unchanged.
    if (g_sbw_over) { g_ubp_why[1]++; return 0; }
    if (g_pend_over) { g_ubp_why[4]++; return 0; }
    ubp_ent *c = NULL;
    for (int i = 0; i < UBP_CACHE; i++) if (g_ubpc[i].lo == lo && g_ubpc[i].hi == hi && g_ubpc[i].gen == g_pend_gen) { c = &g_ubpc[i]; break; }
    if (!c || c->sbw != g_sbw_gen) { if (sbw_hits(lo, hi)) { g_ubp_why[1]++; return 0; } if (c) c->sbw = g_sbw_gen;
        if (g_gml_on) { pthread_mutex_lock(&g_gsr_mu); uint64_t i = g_gsr_n++ % GSR_N; g_gsr[i].fence = g_fence + 1; g_gsr[i].lo = lo; g_gsr[i].hi = hi; pthread_mutex_unlock(&g_gsr_mu); } }
    if (c && c->npend == g_npend) { g_ubp_reused++; *gpu = c->gpu; *cpu = c->cpu; g_ubp_ready = c->ready; return 1; }
    int since = c ? c->npend : 0;
    if (!c && gw_live_in(g_gwx, GW_BITS, lo, hi)) { g_ubp_why[2]++; return 0; }
    if (!c && hw_live(lo, hi)) { g_ubp_why[5]++; return 0; }
    if (!c && !nvn_host_readable(lo, hi - lo)) { g_ubp_why[4]++; return 0; }
    int n = pend_since(lo, hi, since, g_ubp_idx); if (n < 0) { g_ubp_why[4]++; return 0; }
    // When no new write overlapped [lo, hi) since this cached shadow was built, reuse it directly instead of allocating and copying an identical shadow.
    if (c && !n) { c->npend = g_npend; g_ubp_reused++; *gpu = c->gpu; *cpu = c->cpu; g_ubp_ready = c->ready; return 1; }
    // Newest first, keep the writes that still show through somewhere (a write only newer ones cover is never read, whatever wrote it); stop once they cover the range
    enum { COVN = 64 }; uint64_t cl[COVN], ch[COVN]; int nc = 0, nk = 0, exact = 1;   // covered intervals, sorted and disjoint; exact = 0 once they no longer fit
    for (int i = 0; i < n; i++) { int e = g_ubp_idx[i];
        uint64_t x = g_pend_lo[e] > lo ? g_pend_lo[e] : lo, y = g_pend_hi[e] < hi ? g_pend_hi[e] : hi;
        int j = 0; while (j < nc && ch[j] < y) j++;
        if (exact && j < nc && cl[j] <= x && y <= ch[j]) continue;   // newer writes cover all of it
        if (g_pend_kind[e] != 1 || !g_pend_upd[e]) { g_ubp_why[3]++; return 0; }   // a copy, fill or feedback write the CPU cannot see
        g_ubp_idx[nk++] = e;
        if (exact) {   // add [x, y) and merge neighbours
            int k = 0; while (k < nc && ch[k] < x) k++;
            int m = k; uint64_t nl = x, nh = y; while (m < nc && cl[m] <= y) { nl = MIN(nl, cl[m]); nh = MAX(nh, ch[m]); m++; }
            if (nc - (m - k) + 1 > COVN) exact = 0;
            else { memmove(&cl[k + 1], &cl[m], (nc - m) * sizeof *cl); memmove(&ch[k + 1], &ch[m], (nc - m) * sizeof *ch); nc = nc - (m - k) + 1; cl[k] = nl; ch[k] = nh;
                   if (nc == 1 && cl[0] == lo && ch[0] == hi) break; } } }
    uint64_t len = hi - lo;
    __unsafe_unretained id<MTLBuffer> ab = nil; arena_at at = arena_sub_take((size_t)len, &ab); uint8_t *d = at.cpu;
    uint64_t um_done = !c ? atomic_load_explicit(&g_done, memory_order_acquire) : 0;
    int overlay = !c && um_hits(lo, hi, um_done);
    int defer = len >= 512 && ubc_on() && !overlay; uint64_t ready = 0;   // small ones (bindless handles read on the CPU), and those um_overlay writes into, are copied here
    if (defer) ready = ubc_push(d, c ? c->cpu : (const uint8_t *)(uintptr_t)lo, (size_t)len);   // the previous shadow's own copies are queued before these
    else { if (c) ubc_wait(c->ready); memcpy(d, c ? c->cpu : (const uint8_t *)(uintptr_t)lo, (size_t)len); }
#ifdef UBP_T_AFTER_COPY
    UBP_T_AFTER_COPY();
#endif
    if (overlay) um_overlay(lo, hi, d, um_done);   // a shadow made from the previous one has them already
    for (int i = nk - 1; i >= 0; i--) { int e = g_ubp_idx[i]; const upd_ent *u = &g_upd[g_pend_upd[e] - 1];   // oldest first: each byte ends with the newest write
        uint64_t x = g_pend_lo[e] > lo ? g_pend_lo[e] : lo, y = g_pend_hi[e] < hi ? g_pend_hi[e] : hi;
        const uint8_t *src = upd_cpu(u) + (x - u->lo);
        if (defer) ready = ubc_push(d + (x - lo), src, (size_t)(y - x)); else memcpy(d + (x - lo), src, (size_t)(y - x)); }
    g_ubp_made++;
    if (!c) c = &g_ubpc[g_ubpc_i++ % UBP_CACHE];
    *c = (ubp_ent){lo, hi, at.gpu, d, g_npend, g_pend_gen, g_sbw_gen, ready};
    *gpu = c->gpu; *cpu = d; g_ubp_ready = ready; return 1;
}
// DM_NVN_UB_PARTIAL controls keeping a pass open. CPU handle reads still need the queued updates even after a pass ends.
static int ubp_get(uint64_t lo, uint64_t hi, uint64_t *gpu, const uint8_t **cpu) {
    if (!ub_partial_on()) { g_ubp_why[0]++; return 0; }
    return ubp_shadow(lo, hi, gpu, cpu);
}
void mtl_ubp_stats(uint64_t *made, uint64_t *reused, uint64_t *refused) { *made = g_ubp_made; *reused = g_ubp_reused; *refused = g_ubp_refused; }
void mtl_ubp_why(uint64_t w[6]) { memcpy(w, g_ubp_why, sizeof g_ubp_why); }
void mtl_sub_update(const void *data, uint64_t dst, uint64_t n) {
    if (!n) return;
    sub_haz_span(dst, n, SUB_HAZ_STORAGE);
    rc_write(dst,n,data,0);
    post_shadow_wb(dst, n);
    int pi = pend_add(dst, n, 1);
    void *db; uint64_t dof;
    if (!mtl_addr(dst, n, &db, &dof)) MDIE("uniform update target is in no memory pool dst=%#llx n=%#llx", (unsigned long long)dst, (unsigned long long)n);
    int defer = (enc_open() || (ubd_lazy() && !g_blit)) && g_nubd < UBD_MAX && ubd_on();
    __unsafe_unretained id<MTLBuffer> ub = nil;
    arena_at at = arena_sub_take((size_t)n, &ub);
    memcpy(at.cpu, data, n);
    if (pi >= 0) { g_upd[g_nupd] = (upd_ent){dst, at.off, ub, at.cpu}; g_pend_upd[pi] = (uint32_t)++g_nupd; }
    if (defer) {
        // A deferred update this one covers whole never needs to land: the same landing writes these bytes after it, and the draws that read it hold its ring copy (ubd_shadow).
        // Games rewrite one block before every draw group (Breath of the Wild: the same 64 bytes), so the list stays short: every lookup below scans it, for most bindings of most draws
        int was_empty = (g_nubd == 0);
        uint64_t hi = dst + n;
        uint64_t plo = 0, phi = 0;
        ubd_note_phys(dst, hi, was_empty, &plo, &phi);
        int replaced = 0;
        if (g_nubd && (g_ubd_cov_over || ubd_hits_scan(dst, hi))) {
            // Fast path: when no deferred entry has a sparse physical alias and the newest entry overlapping [dst, hi)
            // is the exact same range, overwriting it in place preserves write order and avoids shifting g_ubd[].
            if (!g_ubd_has_alias) {
                for (int i = g_nubd - 1; i >= 0; i--) {
                    if (dst < g_ubd[i].hi && g_ubd[i].lo < hi) {
                        if (g_ubd[i].lo == dst && g_ubd[i].hi == hi) {
                            g_ubd[i] = (ubd_ent){dst, hi, plo, phi, at.gpu, at.off, ub};
                            replaced = 1;
                        }
                        break;
                    }
                }
            }
            if (!replaced) {
                int k = 0;
                for (int i = 0; i < g_nubd; i++) {
                    if (!(dst <= g_ubd[i].lo && g_ubd[i].hi <= hi)) {
                        if (k != i) g_ubd[k] = g_ubd[i];
                        k++;
                    }
                }
                g_nubd = k;
            }
        }
        if (!replaced) { g_ubd[g_nubd++] = (ubd_ent){dst, hi, plo, phi, at.gpu, at.off, ub}; ubd_pf_add(dst, hi); }
        g_ubd_ver++; g_ubd_deferred++; }   // see ubd_shadow (pend_add already called ubd_dirty)
    else { g_hu_gen++; enc_b_copy_buffer(blit_buf(0, 0, dst, dst + n), ub, at.off, (__bridge id<MTLBuffer>)db, dof, n); }
}

// In-order buffer fill within the submission: all four bytes equal → fillBuffer; otherwise copied in chunks from up to 64 KiB of the value
static void sub_fill_buffer(uint64_t dst, uint64_t n, uint32_t value, void *db, uint64_t dof) {
    sub_haz_span(dst, n, SUB_HAZ_STORAGE);
    rc_write(dst,n,&value,4);
    post_shadow_wb(dst, n);
    pend_add(dst, n, 3); g_mdx_epoch++;
    uint8_t b0 = (uint8_t)value;
    if (value == (uint32_t)b0 * 0x01010101u) { [blit_buf(0, 0, dst, dst + n) fillBuffer:(__bridge id<MTLBuffer>)db range:NSMakeRange(dof, n) value:b0]; return; }
    // The pattern lives in the frame arena, resident already and kept until the submission completes. A buffer of its own per value was never taken out of the residency set again:
    // 64 KiB more GPU memory for each change of the value, for the rest of the run
    enum { PAT = 64 << 10 }; size_t len = (size_t)MIN(n, (uint64_t)PAT);
    id<MTLBuffer> pat; size_t po = arena_alloc(len, &pat); memset_pattern4((uint8_t *)pat.contents + po, &value, len);
    for (uint64_t off = 0; off < n; off += PAT) { uint64_t k = n - off < PAT ? n - off : PAT; enc_b_copy_buffer(blit_buf(0, 0, dst + off, dst + off + k), pat, po, (__bridge id<MTLBuffer>)db, dof + off, k); }
}
void mtl_sub_fill(uint64_t dst, uint64_t n, uint32_t value) {
    if (!n) return;
    void *db; uint64_t dof;
    if (!mtl_addr(dst, n, &db, &dof)) MDIE("buffer fill address is in no memory pool dst=%#llx n=%#llx", (unsigned long long)dst, (unsigned long long)n);
    sub_fill_buffer(dst, n, value, db, dof);
}

static void post(post_op o) {
    if (g_npost == g_postcap) {
        if (g_postcap > SIZE_MAX / sizeof *g_post / 2) MDIE("deferred operation table capacity overflow");
        size_t cap = g_postcap ? g_postcap * 2 : 64;
        g_post = realloc_or_die(g_post, cap * sizeof *g_post, "the deferred operations"); g_postcap = cap;
    }
    g_post[g_npost++] = o;
}
// A submission's visibility buffer, taken from the ring at its first pass that counts samples: most submissions count none (a compute piece, a copy, a piece between two waits),
// and one buffer each at their start kept the ring's 8 in flight as the allocators were. The ring holds one for every submission that can be in flight (VIS_RING), so one is
// always free; were none, the pass would take a buffer of its own (rp_begin_ex), retired after the submission as an overflow buffer is, rather than wait for the GPU inside it
static void vis_take(void) {
    if (g_vis_ring_i >= 0) return;
    int pick = -1;
    for (int i = 0; i < g_vis_ring_n; i++) if (g_vis_ring[i].fence <= g_done) { pick = i; break; }
    if (pick < 0 && g_vis_ring_n < VIS_RING) pick = g_vis_ring_n++;
    if (pick < 0) return;
    g_vis_ring_i = pick; g_vis_ring[pick].fence = UINT64_MAX;
    if (!g_vis_ring[pick].buf) { g_vis_ring[pick].buf = [g_dev newBufferWithLength:VIS_SLOTS * 8 options:MTLResourceStorageModeShared]; res_add(g_vis_ring[pick].buf); }
    g_vis = g_vis_ring[pick].buf; g_vis_n = 0;
}
void mtl_sub_event(volatile uint32_t *val, uint32_t mode, uint32_t v) { nvn_shadow_arm((uint64_t)(uintptr_t)val, 4); post((post_op){1, val, mode, v, 0, 0, NULL}); }
static void ts_clk(void);
static void mtl_sub_counter_val(uint64_t addr, uint32_t type, uint32_t v) {
    // A bottom-of-pipe timestamp/value report recorded before any GPU work in the current
    // segment executes at that segment's start boundary (b[g_seg] / c0), not its end.
    uint32_t ts_type = (!g_seg_work && type == NVN_COUNTER_TYPE_TIMESTAMP) ? NVN_COUNTER_TYPE_TIMESTAMP_TOP : type;
    nvn_shadow_arm(addr, 16); sbw_note(addr, 16, SBW_REPORT); hw_note(addr);
    post((post_op){2, NULL, 0, v, addr, ts_type, NULL, g_seg}); ts_clk();
}
void mtl_sub_counter(uint64_t addr, uint32_t type) { mtl_sub_counter_val(addr, type, 0); }
void mtl_sub_report_value(uint64_t addr, uint32_t v) { mtl_sub_counter_val(addr, NVN_COUNTER_TYPE_TIMESTAMP, v); }
void mtl_counter_stats(uint64_t rep[32], uint64_t rst[32]) { memcpy(rep, g_cnt_report, sizeof g_cnt_report); memcpy(rst, g_cnt_reset, sizeof g_cnt_reset); }

// Counter timestamps (NVN's raw unit: 614.4 MHz, ns on NVN2, nvn_timestamp.h) are taken from the guest clock (hle_os.c guest_ns, the same epoch as svc GetSystemTick / cntpct, whose ticks are 19.2 MHz, 31.25 MHz on the Switch 2: guest_ticks).
// They used to come from CLOCK_MONOTONIC, which keeps running while the Mac sleeps while the guest clock (mach_absolute_time) does not, so the two differed by the sleep time; once timestamps were converted to ns, Mario halved its frame rate. Graphics unit tests have a weak definition on the same clock (below)
uint64_t guest_ns(void);
static uint64_t gpu_ticks(void) { return nvn_timestamp_from_ns(guest_ns()); }
// Counter timestamps by segment, for every game (DM_NVN_GPU_TS=submission / segment_gaps for A/B runs). On hardware a timestamp report is written when the GPU reaches it, so two reports of one submission bracket the GPU work between them.
// The host writes all reports of a submission in its completion handler; with one time for all of them a game that measures its GPU time that way reads 0 (Breath of the Wild: frame-interval controller and dynamic resolution;
// Mario Kart World and Donkey Kong Bananza kept their full render size however long the GPU took, Splatoon Raiders too: GitHub PR #1229, issue #1064).
// A report takes the GPU time of the segment it was encoded in (sub_cut): TIMESTAMP_TOP (0x10) that segment's GPU start, other types its GPU end. The writes stay in the last segment's handler, before the fence,
// so a game that waits for the fence reads one submission's reports together; a segment whose feedback has not arrived by then takes the last segment's times
#define SEG_CLK_N 1024
struct seg_clk { _Atomic int refs; _Atomic uint64_t t[SEG_CLK_N][2]; uint32_t nb, ncm; uint16_t b[SEG_CLK_N + 1], cm[SEG_CLK_N]; uint64_t begin; };   // per submission (g_sclk, allocated at its first report, boundary or cut): guest ns of each cut segment's GPU start / end (0 = no feedback yet); b: with ts_on, the heap slots of the segment boundaries, segment k from b[k] to b[k + 1]; cm: the segments that ended a command buffer (sub_cut's commits), in order
static int ts_mode(void) {   // 0 submission, 1 segment (the default), 2 segment with the GPU's idle gaps kept (seg_idle_before), 3 segment with the waits before submissions kept (sub_place)
    static int v = -1;
    if (v < 0) { const char *e = getenv("DM_NVN_GPU_TS"); v = 1;
        if (e && *e) { if (!strcmp(e, "submission")) v = 0; else if (!strcmp(e, "segment_gaps")) v = 2; else if (!strcmp(e, "segment_submit_gaps")) v = 3; else if (strcmp(e, "segment")) MLOG("[RED] DM_NVN_GPU_TS=%s: not segment, segment_submit_gaps, segment_gaps or submission; segment stands", e); }
        MLOG("counter timestamps: %s (DM_NVN_GPU_TS=segment / segment_submit_gaps / segment_gaps / submission)", v == 0 ? "one time for the whole submission" : v == 1 ? "GPU start / end time of their segment, without the GPU's idle time the host's translation caused (between command buffers and between submissions)" : v == 3 ? "GPU start / end time of their segment, without the GPU's idle time between command buffers" : "GPU start / end time of their segment, the GPU's idle time between command buffers included"); }
    return v;
}
static int seg_ts(void) { return ts_mode() > 0; }
static void seg_clk_put(seg_clk *c) { if (c && atomic_fetch_sub(&c->refs, 1) == 1) free(c); }
// A feedback GPU time (seconds on the mach absolute time base) on the guest clock at host time now; 0 when unknown.
// The age is taken in integer nanoseconds with up to two double ULPs plus 1 ns of slack ahead of now: `(double)now - s * 1e9`
// contracted into a fused multiply-subtract (`fmsub`), so the unrounded product exceeded `now` by a fraction of a nanosecond for about
// half of same-tick timestamps, and `now_ns()` truncates `ticks * 125 / 3` while Metal's CFTimeInterval rounds in floating point (issue #1896).
static uint64_t gpu_s_guest_ns_at(double s, uint64_t now) {
    if (!(s > 0) || !(s < 9e9)) return 0;   // NaN, infinity, non-positive, or past int64 ns range (285 years)
    uint64_t g = guest_ns_at_host_time(now);
    uint64_t t = (uint64_t)llround(s * 1e9);
    uint64_t slack = (uint64_t)((nextafter(s, INFINITY) - s) * 2e9) + 1;
    if (t > now && t - now > slack) return 0;
    uint64_t age = t < now ? now - t : 0;
    return age < g ? g - age : 0;
}
static uint64_t gpu_s_guest_ns(double s) { return gpu_s_guest_ns_at(s, now_ns()); }
// The GPU timeline counter reports read (DM_NVN_GPU_TS=segment, the default): where a Switch GPU would have run each command buffer. A Switch GPU runs a submission's commands back to
// back, and starts a submission as soon as the one before it ends, or once it is ready if that is later: the game's nvnQueueSubmitCommands, or the passing of a queue wait it was held
// for (mtl_sub_ready). Here the GPU also waits while the host translates: at each of sub_cut's commits inside a submission (a commit is made only once the GPU has run out of work), and
// before a submission the game had submitted while the one before still ran. A game that times its GPU work as the difference of two reports read that wait as GPU time, and agl's
// dynamic resolution stepped its render size down for it, which cannot shorten the host's translation: Mario Kart World stepped down and up from frame to frame and thin distant geometry
// flickered (5-6 ms of gaps between command buffers a frame on an M5: GitHub PR #1350), Splatoon Raiders read 16 ms where the GPU worked 8 (issue #1290), and Nintendo Switch Sports
// Resort, which submits a frame's three submissions within 0.2 ms, read 14.3 ms where the GPU worked 12 (each waited 1.3-2.6 ms for its translation) and stayed at 854x480 (PR #2491).
// So each command buffer is placed at the later of the timeline's end and its submission's ready time, and a report moves back by how much later the real GPU ran its command buffer
// (place_back): the offset of the submission's first command buffer (sub_place), and for each later one the gaps before it (seg_idle_before), as a submission is ready all at once.
// A report never moves before its submission was ready, so the game's own waits (its CPU work, the present, its pacing) stay in, nor after the real GPU ran it.
// DM_NVN_GPU_TS=segment_submit_gaps keeps the wait before each submission, segment_gaps the gaps inside one as well.
// seg_idle_before: the gaps between a submission's command buffers before a time on the guest clock. A gap counts once the time is past its middle: a boundary's heap stamp is written
// either in the command buffer before the commit or at the start of the next, never inside the gap. A command buffer with no feedback yet gives no gap.
// c0: the GPU start of the submission's last command buffer
static uint64_t seg_idle_before(seg_clk *sc, uint64_t ns, uint64_t c0) {
    uint64_t idle = 0;
    for (uint32_t i = 0; i < sc->ncm; i++) {
        uint64_t e = atomic_load(&sc->t[sc->cm[i]][1]), s = i + 1 < sc->ncm ? atomic_load(&sc->t[sc->cm[i + 1]][0]) : c0;
        if (e && s > e && ns >= e + (s - e) / 2) idle += s - e;
    }
    return idle;
}
static uint64_t place_back(seg_clk *sc, uint64_t ns, uint64_t c0, uint64_t off) {   // how far a report at ns moves back on the timeline; off: its submission's (sub_place)
    int m = ts_mode(); uint64_t back = off;
    if (sc && (m == 1 || m == 3)) back += seg_idle_before(sc, ns, c0);
    return back < ns ? back : 0;
}
static uint64_t rep_ticks(const post_op *o, seg_clk *sc, uint32_t last, uint64_t c0, uint64_t c1, uint64_t off) {   // the time a counter report records (NVN's raw unit, nvn_timestamp.h); c0 / c1: the last segment's GPU start / end on the guest clock; off: sub_place's
    int top = o->type == 0x10; uint64_t ns = 0;
    uint32_t bi = o->seg + !top;
    if (sc && bi < sc->nb && g_ts_heap) {   // Map the GPU boundary through the paired CPU sample. Reading the guest clock later adds CPU scheduling delay to the timestamp.
        NSData *d = [g_ts_heap resolveCounterRange:NSMakeRange(sc->b[bi], 1)]; const MTL4TimestampHeapEntry *e = d.bytes; MTLTimestamp cpu = 0, gpu = 0; [g_dev sampleTimestamps:&cpu gpuTimestamp:&gpu];
        static double scale; if (!scale) { uint64_t hz = [g_dev queryTimestampFrequency]; scale = hz ? 1e9 / (double)hz : 1; }
        uint64_t g = cpu ? guest_ns_at_host_time(cpu) : 0;
        if (e && d.length >= sizeof *e && e->timestamp && g) { double at = (double)e->timestamp * scale, ago = (double)gpu - at; if (ago >= 0 && ago < 2e9 && ago < (double)g) ns = g - (uint64_t)ago; }   // an entry counts at queryTimestampFrequency (24 MHz here), a sample in ns
        // A stamp from before the submission began is a slot it did not write, the ring's last value there: an encoder with no work writes no relaxed timestamp (Ocarina of Time's
        // frame-start TIMESTAMP_TOP, alone in its submission, read 1.7 s early and its dynamic resolution kept its floor). Its segment's feedback time stands instead
        if (ns && sc->begin && ns + 500000 < sc->begin) ns = 0;
    }
    if (!ns && sc && o->seg < last && o->seg < SEG_CLK_N) ns = atomic_load(&sc->t[o->seg][!top]);
    if (!ns) ns = top ? c0 : c1;
    if (ns) ns -= place_back(sc, ns, c0, off);
    return ns ? nvn_timestamp_from_ns(ns) : gpu_ticks();
}

// ---------- Boot instrumentation (DM_BOOTPROF=1): metallib loading, pipeline creation (both happen synchronously during replay on the submit thread), texture upload, first-frame present ----------
// Elapsed time on the host's clock (hle_os.c now_ns: Mach absolute time, which Metal's GPU and CPU timestamps are on); graphics unit tests use it as now_ns, so their guest clock
// (guest_ns above) agrees with Metal's times as the host's does. CLOCK_MONOTONIC also counts the Mac's sleep, and differs from them by every sleep since boot
static uint64_t bp_now(void) { return clock_gettime_nsec_np(CLOCK_UPTIME_RAW); }
static uint64_t g_bp_t0;   // Time of process start (when this module is loaded)
__attribute__((constructor)) static void bp_t0(void) { g_bp_t0 = bp_now(); }
static int bootprof(void) { static int v = -1; if (v < 0) v = getenv("DM_BOOTPROF") != NULL; return v; }
static uint64_t g_bp_up_bytes, g_bp_first_present;
static uint64_t g_up_total_ns;   // Cumulative upload time (same source as the per-frame @upload_ms)
// ---------- Per-frame GPU time aggregation ----------
#define GRING 1024
#define GPU_IV_MAX 32
// t0 / t1: the frame's earliest GPUStart / latest GPUEnd; c0: its earliest commit to g_q4 (gpu_tag_commit); all mach absolute time, ns.
// iv[0..ni-1]: individual completed command-buffer [start, end] intervals so mtl_gpu_ms computes the union busy time without double-counting
// overlapping work across concurrent queues (g_q4 + g_dlss_q) while still excluding idle GPU gaps between submissions.
static struct {
    _Atomic uint64_t frame, ns, t0, t1, c0;
    _Atomic uint64_t iv[GPU_IV_MAX][2];
    _Atomic uint32_t ni;
    _Atomic int pending;
} g_gpu[GRING];
// ---------- Same-process alternating measurement (DM_NVN_UB, off by default: without the environment variable the code below only adds one 'is it enabled' check) ----------
// On a hot real device the system keeps adjusting power / frequency, and segment comparison (segments A and B each run for a minute) cannot resolve differences of <10%; within the same run, toggle by phase in turn and take differences of adjacent phase pairs, so the drift cancels.
// DM_NVN_UB="name=item,item;name=item", one phase every DM_NVN_UB_N frames (default 180, minimum 60): even phases = baseline (nothing changed), odd phases take one category in turn. Each item of a category:
//   @set:<global variable name>=<value>   on entering the phase set this int global variable to the value, on leaving restore it (address found by symbol name; switches to be used on a real device must have a line added to the registration table below)
//   <fragment shader key prefix> or *   the phase drops all draws of these fragment shaders (the picture will be wrong; it only measures 'how much this kind of draw is worth'; a nearly idle category needs a round of its own)
// Readings: each phase discards its first 45 frames (transition + present lag); for the remaining frames, the mean of the actual present interval (same source as perf.txt) and the frame counts in the three buckets 16.7 / 25 / ≥33 ms, one log line "UB present".
static int g_ub_n = -1, g_ub_N = 180; static _Atomic int g_ub_cur = -1; static char g_ub_name[16][16], g_ub_keys[16][16][48]; static int g_ub_nk[16];
static _Atomic int g_ubp_on, g_ubp_c[4]; static _Atomic uint64_t g_ubp_sum_us;
void mtl_ub_present(double iv) {   // Called once per frame by the present thread: actual present interval in ms (−1 = dropped, 0 = no reading)
    if (!atomic_load(&g_ubp_on) || iv == 0) return;
    if (iv < 0) { atomic_fetch_add(&g_ubp_c[3], 1); return; }
    atomic_fetch_add(&g_ubp_c[iv <= 20.8 ? 0 : iv <= 29.2 ? 1 : 2], 1); atomic_fetch_add(&g_ubp_sum_us, (uint64_t)(iv * 1000));
}
// Registered runtime switches: name → address. Main-program symbols of an iOS release build are not in the dynamic symbol table and dlsym cannot find them (in the first real-device round all four categories were "global variable not found" and the whole round was wasted),
// so a switch to be measured on a real device must have a line added here; on Mac / in unit tests unregistered ones are still looked up by symbol name.
static int *ub_var(const char *nm) {
    extern int g_dm_present_link;
    static const struct { const char *n; int *p; } t[] = { {"g_dm_present_link", &g_dm_present_link} };
    for (size_t i = 0; i < sizeof t / sizeof t[0]; i++) if (!strcmp(nm, t[i].n)) return t[i].p;
    return dlsym(RTLD_DEFAULT, nm);
}
static void ub_frame(uint64_t f) {
    if (g_ub_n < 0) { g_ub_n = 0; const char *e = getenv("DM_NVN_UB"), *n = getenv("DM_NVN_UB_N"); if (n && atoi(n) >= 60) g_ub_N = atoi(n);
        for (const char *q = e; q && *q && g_ub_n < 16; ) { const char *eq = strchr(q, '='), *end = strchr(q, ';'); if (!end) end = q + strlen(q); if (!eq || eq > end) break;
            int c = g_ub_n++; size_t l = (size_t)(eq - q); if (l > 15) l = 15; memcpy(g_ub_name[c], q, l);
            for (const char *k = eq + 1; k < end && g_ub_nk[c] < 16; ) { size_t kl = 0; while (k + kl < end && k[kl] != ',') kl++; size_t cl = kl > 47 ? 47 : kl; memcpy(g_ub_keys[c][g_ub_nk[c]++], k, cl); k += kl; if (k < end) k++; }
            q = *end ? end + 1 : end; }
        if (g_ub_n) MLOG("DM_NVN_UB: %d categories, %d frames per phase (measured alternately in one process; phases that drop draws render wrong)", g_ub_n, g_ub_N); }
    if (!g_ub_n) return;
    uint64_t ph = f / (uint64_t)g_ub_N, r = f % (uint64_t)g_ub_N;
    if (r == 45) { for (int i = 0; i < 4; i++) atomic_store(&g_ubp_c[i], 0); atomic_store(&g_ubp_sum_us, 0); atomic_store(&g_ubp_on, 1); }
    if (r != 0) return;
    if (f && atomic_load(&g_ubp_on)) { atomic_store(&g_ubp_on, 0); uint64_t pp = ph - 1; int pc = (pp & 1) ? (int)((pp / 2) % (uint64_t)g_ub_n) : -1;
        int c0 = atomic_load(&g_ubp_c[0]), c1 = atomic_load(&g_ubp_c[1]), c2 = atomic_load(&g_ubp_c[2]), c3 = atomic_load(&g_ubp_c[3]), n_ = c0 + c1 + c2;
        MLOG("UB present %llu %s frames %d mean %.3f ms 2 ticks %d 3 ticks %d 4+ ticks %d discarded %d", (unsigned long long)pp, pc < 0 ? "base" : g_ub_name[pc], n_, n_ ? atomic_load(&g_ubp_sum_us) / 1000.0 / n_ : 0.0, c0, c1, c2, c3); }
    int nc = (ph & 1) ? (int)((ph / 2) % (uint64_t)g_ub_n) : -1;
    static int *sp[16]; static int sv[16], ns;   // Variables set by the previous phase: restore first
    for (int i = 0; i < ns; i++) *sp[i] = sv[i]; ns = 0;
    for (int i = 0; nc >= 0 && i < g_ub_nk[nc] && ns < 16; i++) { const char *k = g_ub_keys[nc][i]; if (strncmp(k, "@set:", 5)) continue;
        char nm[48]; const char *eq = strchr(k, '='); if (!eq) continue; size_t l = (size_t)(eq - (k + 5)); if (l >= sizeof nm) continue; memcpy(nm, k + 5, l); nm[l] = 0;
        int *a_ = ub_var(nm); static int bad, ok;
        if (!a_) { if (bad++ < 8) MLOG("[RED] DM_NVN_UB: global variable not found: %s (on a device, register it in the ub_var table first)", nm); continue; }
        sp[ns] = a_; sv[ns] = *a_; ns++; *a_ = atoi(eq + 1); if (ok++ < 8) MLOG("DM_NVN_UB: %s = %d (was %d)", nm, atoi(eq + 1), sv[ns - 1]); }
    atomic_store(&g_ub_cur, nc);
}
static int ub_skip(const char *key) {   // Whether this phase should drop draws of this fragment shader
    int uc = atomic_load(&g_ub_cur); if (uc < 0) return 0;
    for (int i = 0; i < g_ub_nk[uc]; i++) { const char *k = g_ub_keys[uc][i]; if (k[0] == '@') continue; if (k[0] == '*' || !strncmp(key, k, strlen(k))) return 1; }
    return 0;
}
static long ab_len(void); static void ab_frame(uint64_t f);
// DM_GPU_CAPTURE=<frame>[:<frames>] (diagnostic): a Metal GPU trace of those frames (default 1) for Xcode's Metal debugger (per-draw cost, shader profiler), or DM_GPU_CAPTURE=gpu:<ms>[:<after frame>]
// of one frame in the first scene, after that frame, whose GPU time passes <ms> in 60 frames in a row (a single long frame in a light scene fired the first iPhone capture). Read again
// when it changes, so the Mac's DM_CTL "env DM_GPU_CAPTURE=..." can set it while the game runs. iOS needs a build with MetalCaptureEnabled (DM_METAL_CAPTURE=1 when the project is
// made), the Mac MTL_CAPTURE_ENABLED=1 in the environment. It captures the Metal 4 queue (Metal refuses to capture a Metal 4 device), so the old-queue helpers (present, some uploads)
// are not in it. The trace is dm_<date>-<time>_f<frame>.gputrace in DM_GPU_CAPTURE_DIR, by default gpu_captures/ in the working directory (the app's Documents on iOS, the run folder
// on the Mac). A trace takes 1.5-2 GB, so before each capture that folder alone is pruned: of its dm_*.gputrace entries the newest DM_GPU_CAPTURE_KEEP - 1 stay (default 2 with the new
// one); nothing outside it is removed
static long g_cap_f0 = -2, g_cap_n; static int g_cap_on;
static NSString *gpu_capture_dir(void) {
    const char *e = getenv("DM_GPU_CAPTURE_DIR"); NSString *dir;
    if (e && *e) dir = @(e); else { char cwd[1024]; if (!getcwd(cwd, sizeof cwd)) strcpy(cwd, "."); dir = [@(cwd) stringByAppendingPathComponent:@"gpu_captures"]; }
    NSError *err = nil;
    if (![NSFileManager.defaultManager createDirectoryAtPath:dir withIntermediateDirectories:YES attributes:nil error:&err]) { MLOG("[RED] DM_GPU_CAPTURE: cannot make the folder %s: %s", dir.UTF8String, err.localizedDescription.UTF8String); return nil; }
    return dir;
}
static void gpu_capture_prune(NSString *dir) {   // only dm_*.gputrace entries directly in the capture folder; the newest DM_GPU_CAPTURE_KEEP - 1 stay
    const char *e = getenv("DM_GPU_CAPTURE_KEEP"); long keep = e ? atol(e) : 2; if (keep < 1) keep = 1;
    NSFileManager *fm = NSFileManager.defaultManager; NSMutableArray<NSURL *> *traces = [NSMutableArray array];
    for (NSURL *u in [fm contentsOfDirectoryAtURL:[NSURL fileURLWithPath:dir isDirectory:YES] includingPropertiesForKeys:@[NSURLContentModificationDateKey] options:0 error:nil]) {
        NSString *n = u.lastPathComponent; if ([n hasPrefix:@"dm_"] && [n hasSuffix:@".gputrace"]) [traces addObject:u]; }
    [traces sortUsingComparator:^NSComparisonResult(NSURL *a, NSURL *b) { NSDate *da = nil, *db = nil;
        [a getResourceValue:&da forKey:NSURLContentModificationDateKey error:nil]; [b getResourceValue:&db forKey:NSURLContentModificationDateKey error:nil];
        return [db ?: NSDate.distantPast compare:da ?: NSDate.distantPast]; }];   // newest first
    for (NSUInteger i = (NSUInteger)keep - 1; i < traces.count; i++) if ([fm removeItemAtURL:traces[i] error:nil]) MLOG("DM_GPU_CAPTURE: removed %s (older captures beyond DM_GPU_CAPTURE_KEEP=%ld)", traces[i].lastPathComponent.UTF8String, keep);
}
static _Atomic int g_dlss_has_queue;
static void gpu_capture_frame(uint64_t f) {
    static char last[32];   // read again when it changes
    { const char *e = getenv("DM_GPU_CAPTURE"); if (!g_cap_on && e && strncmp(e, last, sizeof last - 1)) { snprintf(last, sizeof last, "%s", e); g_cap_f0 = -2; } }
    static double gpu_thr; static long after; static int over;
    if (g_cap_f0 == -2) { const char *e = getenv("DM_GPU_CAPTURE"); gpu_thr = 0; over = 0;
        if (e && !strncmp(e, "gpu:", 4)) { gpu_thr = atof(e + 4); const char *c = strchr(e + 4, ':'); after = c ? atol(c + 1) : 0; g_cap_n = 1; g_cap_f0 = gpu_thr > 0 ? LONG_MAX : -1;   // armed: the frame is not known yet
            if (gpu_thr > 0) MLOG("DM_GPU_CAPTURE: the first frame after frame %ld that follows 60 frames in a row with more than %.1f ms of GPU time is captured", after, gpu_thr); }
        else { g_cap_f0 = e ? atol(e) : -1; g_cap_n = e && strchr(e, ':') ? atol(strchr(e, ':') + 1) : 1; if (g_cap_n < 1) g_cap_n = 1; if (g_cap_f0 <= 0) g_cap_f0 = -1; } }
    if (g_cap_f0 < 0) return;
    if (gpu_thr > 0 && !g_cap_on && f > 8 && (long)f >= after) { double g = mtl_gpu_ms(f - 8); over = g >= gpu_thr ? over + 1 : g >= 0 ? 0 : over; if (over >= 60) g_cap_f0 = (long)f; }
    MTLCaptureManager *m = [MTLCaptureManager sharedCaptureManager];
    if (!g_cap_on && f == (uint64_t)g_cap_f0) {
        g_cap_f0 = -1;   // one capture per setting: a failure below does not retry every frame
        if (![m supportsDestination:MTLCaptureDestinationGPUTraceDocument]) { MLOG("[RED] DM_GPU_CAPTURE: this build cannot write GPU traces (iOS: MetalCaptureEnabled, a build made with DM_METAL_CAPTURE=1; Mac: MTL_CAPTURE_ENABLED=1)"); return; }
        NSString *dir = gpu_capture_dir(); if (!dir) return;
        gpu_capture_prune(dir);
        time_t now = time(NULL); struct tm tm; localtime_r(&now, &tm); char ts[32]; strftime(ts, sizeof ts, "%Y%m%d-%H%M%S", &tm);
        NSString *path = [dir stringByAppendingPathComponent:[NSString stringWithFormat:@"dm_%s_f%llu.gputrace", ts, (unsigned long long)f]];
        // The device when the presents (g_pq4) or temporal MetalFX (dlss_queue_encode) have a queue of their own, so the trace has them too
        MTLCaptureDescriptor *d = [MTLCaptureDescriptor new];
        d.captureObject = g_q4 && !g_pq4 && !atomic_load(&g_dlss_has_queue) ? (id)g_q4 : (id)g_dev;
        d.destination = MTLCaptureDestinationGPUTraceDocument; d.outputURL = [NSURL fileURLWithPath:path];
        NSError *err = nil;
        if ([m startCaptureWithDescriptor:d error:&err]) { g_cap_on = 1; g_cap_f0 = (long)f; MLOG("DM_GPU_CAPTURE: capturing frames %llu to %llu into %s", (unsigned long long)f, (unsigned long long)(f + g_cap_n - 1), path.UTF8String); }
        else MLOG("[RED] DM_GPU_CAPTURE: the capture did not start: %s", err.localizedDescription.UTF8String);
    } else if (g_cap_on && f >= (uint64_t)g_cap_f0 + (uint64_t)g_cap_n) { [m stopCapture]; g_cap_on = 0; g_cap_f0 = -1; gpu_thr = 0; MLOG("DM_GPU_CAPTURE: capture stopped at frame %llu (the trace is written in the background)", (unsigned long long)f); }
}
void mtl_set_frame(uint64_t f) { atomic_store(&g_cur_frame, f); if (g_ub_n) ub_frame(f); if (ab_len()) ab_frame(f); gpu_capture_frame(f); }
// GPU timing registration: gpu_tag_begin(frame) before commit, gpu_tag_done(frame, GPU start, GPU end) on completion (seconds on the CACurrentMediaTime base).
// g_gpu[k].frame stores frame + 1 (0 = empty slot, distinct from frame 0). When a new frame claims slot k, frame is cleared to 0 while fields reset and published with pending = 1
// last (release), so readers never observe a newly claimed slot with pending = 0.
// Old-queue command buffers go through gpu_tag_f; the Metal 4 main submission backfills in the feedback of mtl_sub_commit (when switching to Metal 4 all the call sites were lost and the GPU column of the timing line became empty)
static void gpu_tag_begin(uint64_t f) {
    unsigned k = f % GRING; uint64_t tag = f + 1;
    if (atomic_load_explicit(&g_gpu[k].frame, memory_order_relaxed) != tag) {
        atomic_store_explicit(&g_gpu[k].frame, 0, memory_order_release);
        atomic_store_explicit(&g_gpu[k].ns, 0, memory_order_relaxed);
        atomic_store_explicit(&g_gpu[k].t0, UINT64_MAX, memory_order_relaxed);
        atomic_store_explicit(&g_gpu[k].t1, 0, memory_order_relaxed);
        atomic_store_explicit(&g_gpu[k].c0, UINT64_MAX, memory_order_relaxed);
        atomic_store_explicit(&g_gpu[k].ni, 0, memory_order_relaxed);
        atomic_store_explicit(&g_gpu[k].pending, 1, memory_order_relaxed);
        atomic_store_explicit(&g_gpu[k].frame, tag, memory_order_release);
        return;
    }
    atomic_fetch_add_explicit(&g_gpu[k].pending, 1, memory_order_acq_rel);
}
// Valid completed GPU interval from Metal feedback: finite, positive, ordered, and already elapsed on Metal's clock.
// Missing start times (0, Big Brain Academy) or faulted command buffers (unwritten UINT64_MAX tick sentinel ≈ 6.15e9 s
// on Apple Silicon's 125/3 timebase) would otherwise poison frame/upload durations, spans, mtl_gpu_done, and integer casts.
static inline int gpu_time_valid(double g0, double g1) {
    return isfinite(g0) && isfinite(g1) && g0 > 0 && g1 > g0 && g1 <= CACurrentMediaTime();
}
static void gpu_tag_done(uint64_t f, double g0, double g1) {
    unsigned k = f % GRING; uint64_t tag = f + 1;
    if (atomic_load_explicit(&g_gpu[k].frame, memory_order_acquire) != tag) return;
    if (gpu_time_valid(g0, g1)) {
        double d = g1 - g0;
        atomic_fetch_add_explicit(&g_gpu[k].ns, (uint64_t)(d * 1e9), memory_order_relaxed);
        uint64_t s0 = (uint64_t)(g0 * 1e9), s1 = (uint64_t)(g1 * 1e9), v;
        uint32_t idx = atomic_fetch_add_explicit(&g_gpu[k].ni, 1, memory_order_relaxed);
        if (idx < GPU_IV_MAX) {
            atomic_store_explicit(&g_gpu[k].iv[idx][0], s0, memory_order_relaxed);
            atomic_store_explicit(&g_gpu[k].iv[idx][1], s1, memory_order_relaxed);
        }
        for (v = atomic_load_explicit(&g_gpu[k].t0, memory_order_relaxed); s0 < v && !atomic_compare_exchange_weak_explicit(&g_gpu[k].t0, &v, s0, memory_order_relaxed, memory_order_relaxed);) {}
        for (v = atomic_load_explicit(&g_gpu[k].t1, memory_order_relaxed); s1 > v && !atomic_compare_exchange_weak_explicit(&g_gpu[k].t1, &v, s1, memory_order_relaxed, memory_order_relaxed);) {}
    }
    atomic_fetch_sub_explicit(&g_gpu[k].pending, 1, memory_order_release);
}
// The commit of a frame's command buffer to g_q4 at t (mach absolute time, ns), right before the commit call: the frame's earliest one stays (mtl_gpu_queue_ms)
static void gpu_tag_commit(DmCommitFB *fb, uint64_t t) {
    if (!fb || !fb->gpu_tag) return;
    unsigned k = (fb->gpu_tag - 1) % GRING;
    if (atomic_load_explicit(&g_gpu[k].frame, memory_order_acquire) != fb->gpu_tag) return;
    for (uint64_t v = atomic_load_explicit(&g_gpu[k].c0, memory_order_relaxed); t < v && !atomic_compare_exchange_weak_explicit(&g_gpu[k].c0, &v, t, memory_order_relaxed, memory_order_relaxed);) {}
}
static void gpu_tag_f(id<MTLCommandBuffer> cb, uint64_t f) { gpu_tag_begin(f); [cb addCompletedHandler:^(id<MTLCommandBuffer> c) { gpu_tag_done(f, c.GPUStartTime, c.GPUEndTime); }]; }
void gpu_tag(id<MTLCommandBuffer> cb) { gpu_tag_f(cb, atomic_load(&g_cur_frame)); }
double mtl_gpu_ms(uint64_t f) {
    unsigned k = f % GRING; uint64_t tag = f + 1;
    if (atomic_load_explicit(&g_gpu[k].frame, memory_order_acquire) != tag) return -1;
    if (atomic_load_explicit(&g_gpu[k].pending, memory_order_acquire)) return -1;
    uint32_t ni = atomic_load_explicit(&g_gpu[k].ni, memory_order_relaxed);
    if (ni <= 1) {
        uint64_t ns = atomic_load_explicit(&g_gpu[k].ns, memory_order_relaxed);
        if (atomic_load_explicit(&g_gpu[k].frame, memory_order_acquire) != tag) return -1;
        return ns / 1e6;
    }
    if (ni <= GPU_IV_MAX) {
        uint64_t a[GPU_IV_MAX][2];
        for (uint32_t i = 0; i < ni; i++) {
            a[i][0] = atomic_load_explicit(&g_gpu[k].iv[i][0], memory_order_relaxed);
            a[i][1] = atomic_load_explicit(&g_gpu[k].iv[i][1], memory_order_relaxed);
        }
        atomic_thread_fence(memory_order_acquire);
        if (atomic_load_explicit(&g_gpu[k].frame, memory_order_acquire) != tag) return -1;
        for (uint32_t i = 1; i < ni; i++) {
            uint64_t s0 = a[i][0], s1 = a[i][1];
            uint32_t j = i;
            while (j > 0 && a[j - 1][0] > s0) { a[j][0] = a[j - 1][0]; a[j][1] = a[j - 1][1]; j--; }
            a[j][0] = s0; a[j][1] = s1;
        }
        uint64_t u = 0, cur0 = 0, cur1 = 0;
        for (uint32_t i = 0; i < ni; i++) {
            if (a[i][1] <= a[i][0]) continue;
            if (!cur1) { cur0 = a[i][0]; cur1 = a[i][1]; }
            else if (a[i][0] <= cur1) { if (a[i][1] > cur1) cur1 = a[i][1]; }
            else { u += cur1 - cur0; cur0 = a[i][0]; cur1 = a[i][1]; }
        }
        if (cur1 > cur0) u += cur1 - cur0;
        return u / 1e6;
    }
    uint64_t ns = atomic_load_explicit(&g_gpu[k].ns, memory_order_relaxed);
    uint64_t s0 = atomic_load_explicit(&g_gpu[k].t0, memory_order_relaxed);
    uint64_t s1 = atomic_load_explicit(&g_gpu[k].t1, memory_order_relaxed);
    if (atomic_load_explicit(&g_gpu[k].frame, memory_order_acquire) != tag) return -1;
    if (s1 > s0 && ns > s1 - s0) ns = s1 - s0;
    return ns / 1e6;
}
int mtl_gpu_span(uint64_t f, uint64_t *t0, uint64_t *t1) {
    unsigned k = f % GRING; uint64_t tag = f + 1;
    if (atomic_load_explicit(&g_gpu[k].frame, memory_order_acquire) != tag) return 0;
    if (atomic_load_explicit(&g_gpu[k].pending, memory_order_acquire)) return 0;
    uint64_t s0 = atomic_load_explicit(&g_gpu[k].t0, memory_order_relaxed), s1 = atomic_load_explicit(&g_gpu[k].t1, memory_order_relaxed);
    if (atomic_load_explicit(&g_gpu[k].frame, memory_order_acquire) != tag) return 0;
    *t0 = s0; *t1 = s1;
    return s1 >= s0 && s1;
}
// How long the frame's first command buffer waited on g_q4: its GPU start after the frame's first commit (ms); -1 until all of the frame's command buffers have completed, or with no commit time
double mtl_gpu_queue_ms(uint64_t f) {
    unsigned k = f % GRING; uint64_t tag = f + 1;
    if (atomic_load_explicit(&g_gpu[k].frame, memory_order_acquire) != tag) return -1;
    if (atomic_load_explicit(&g_gpu[k].pending, memory_order_acquire)) return -1;
    uint64_t s0 = atomic_load_explicit(&g_gpu[k].t0, memory_order_relaxed), c0 = atomic_load_explicit(&g_gpu[k].c0, memory_order_relaxed);
    if (atomic_load_explicit(&g_gpu[k].frame, memory_order_acquire) != tag) return -1;
    return s0 != UINT64_MAX && c0 != UINT64_MAX && s0 >= c0 ? (s0 - c0) / 1e6 : -1;
}
// For the layer's frame history (hle_vi.c): 1 once all of the frame's command buffers have completed, with their latest GPU end (0 if none had a time), 0 while some are still
// running, -1 when the ring holds no record of the frame (no GPU work tagged with it, or overwritten)
int mtl_gpu_done(uint64_t f, uint64_t *t1) {
    unsigned k = f % GRING; uint64_t tag = f + 1;
    if (atomic_load_explicit(&g_gpu[k].frame, memory_order_acquire) != tag) return -1;
    int pend = atomic_load_explicit(&g_gpu[k].pending, memory_order_acquire);
    uint64_t end = atomic_load_explicit(&g_gpu[k].t1, memory_order_relaxed);
    if (atomic_load_explicit(&g_gpu[k].frame, memory_order_acquire) != tag) return -1;
    if (pend) return 0;
    *t1 = end; return 1;
}
static void rp_flush_at(const char *fn, int line);
#define rp_flush() rp_flush_at(__func__, __LINE__)
enum { FB_DS_DEPTH = 1, FB_DS_STENCIL = 2, FB_DS_BOTH = 3 };
static void fb_ds_note_write(uint32_t planes);
static inline void fb_pool_note_depth_write(id<MTLTexture> t);
typedef struct { uint64_t frame, dpass, dup, dreup, dser; unsigned long nd; } cctx_t;
static cctx_t cctx_take(void);   // What is in this submission (formatted only on error; defined before mtl_exec)
typedef struct cbs_list cbs_list;   // The game's shaders one command buffer encoded (defined before encode_args)
static cbs_list *cbs_take(void);
static void cbs_feedback(cbs_list *l, NSError *err, const char *where);
static void cbs_fly_report(uint64_t fence); static void cbs_fly_put(uint64_t fence, const cbs_list *l); static void ind_fly_put(const char *key, uint64_t ind, uint64_t off, void *buf);
static void lc_land(void); static void lc_take_rt(uint8_t cmask); static void lc_land_tex(const tex_t *t); static void lc_land_storage_backed(void); static int lc_overlaps_tex(const tex_t *t); static int g_lc_landing;   // lazy clears (lc_push): land / take the waiting ones, and how many wait
static uint32_t rt_view_layers(const tex_t *t, const view_t *v, int has_v, int lv, int sl);
static void sub_haz_range_(uint64_t lo, uint64_t hi, unsigned flags) {
    if ((flags & SUB_HAZ_LC) && g_nlc) lc_land_storage_range(lo, hi);
    if (g_nbcp && bcp_pend_hits_range(lo, hi)) bcp_flush_idle();
    if ((flags & SUB_HAZ_RTMD) && g_nrtmd && !g_rtmd_flushing && rtmd_hits_range(lo, hi)) rt_mirror_drain();
    if ((flags & SUB_HAZ_UBD) && g_nubd && ubd_overlaps_phys(lo, hi)) {
        g_ubd_conflicts++; rp_end(); ubd_land();
    }
}
static void sub_haz_tex_(const tex_t *t, unsigned flags) {
    if ((flags & SUB_HAZ_LC) && g_nlc) lc_land_tex(t);
    if (g_nbcp && bcp_pend_hits_tex(t)) bcp_flush_idle();
    if ((flags & (SUB_HAZ_RTMD_TEX | SUB_HAZ_RTMD_ALIAS)) && g_nrtmd && !g_rtmd_flushing) {
        int hit = (flags & SUB_HAZ_RTMD_TEX) && rtmd_overlaps_tex(t);
        if (!hit && (flags & SUB_HAZ_RTMD_ALIAS)) hit = rtmd_overlaps_alias(t);
        if (hit) rt_mirror_drain();
    }
}
// A submission's CPU-side writes at its end (events, samples-passed and counter reports): run once, by its feedback handler or, when a game's SyncWait wakes on the
// GPU's own signal of the fence first, by that waiter (DM_NVN_FAST_WAKE, on by default): the feedback handler comes 0.26 ms after the GPU end on an M2 Max
typedef struct { _Atomic uint64_t fence; _Atomic int claimed; size_t n; post_op *ops; const void *gml; seg_clk *sc; uint32_t seg_last; uint64_t t_commit, t_ready; } post_rec;   // gml: retained write logs; t_commit: guest ns when committed; t_ready: when ready to run (0 = not known)
// One record per submission in flight: mtl_sub_begin lets at most ALLOC_MAX allocators of ALLOC_SHARE submissions each stand uncompleted, so the submission that reuses a slot
// comes after the one that last held it has completed and run its writes (post_complete runs every record up to a fence before it raises g_done). 128 records, sized for one
// allocator per submission, wrapped once allocators were shared (PR #2090): Super Mario Party's 70-80 submissions a frame overran them two frames behind the feedback (PR #2469)
enum { POST_RING = SUB_FLIGHT_MAX };
static post_rec g_postr[POST_RING];
static pthread_mutex_t g_post_mu = PTHREAD_MUTEX_INITIALIZER;
static void gml_writeback(NSArray<NvGmlLog *> *logs, uint64_t fence);
static void loop_hit_complete(void *shader, const volatile uint32_t *slot, uint64_t fence);
// A successful claim holds the lock until post_run finishes. Ownership alone
// cannot publish completion: another waiter must see the actual writes first.
static int post_claim(post_rec *r, uint64_t fence) {
    pthread_mutex_lock(&g_post_mu);
    if (r->fence != fence || r->claimed) { pthread_mutex_unlock(&g_post_mu); return 0; }
    return 1;
}
// A submission's place on the GPU timeline (see place_back), in fence order: post_complete runs the records up to a fence in order, each post_run under g_post_mu. Returns how far its
// first command buffer moves back. With no ready time (replay tools, tests), its first command buffer's feedback not arrived yet, or no GPU times, it stays where it is. Every submission,
// moved or not, sets the timeline's end to its own end as its reports read it, so no later report reads earlier than one of it. A submission completed by a SyncWait that woke on the
// GPU's signal before its feedback (post_early) is placed by the times post_complete estimates for it
static uint64_t g_line_fence, g_line_end;   // the last submission placed, and the timeline's end (guest ns)
static uint64_t sub_place(const post_rec *r, uint64_t c0, uint64_t c1) {
    uint64_t fence = atomic_load(&r->fence);
    if (ts_mode() != 1 || fence <= g_line_fence) return 0;
    uint64_t s = c0, gaps = 0, off = 0;   // its first command buffer's real GPU start, and the gaps between its command buffers
    if (r->sc && r->sc->ncm) { s = atomic_load(&r->sc->t[r->sc->cm[0]][0]); gaps = seg_idle_before(r->sc, c1, c0); }
    uint64_t end = c1 ? c1 : guest_ns();   // its end as its last report reads it unmoved (rep_ticks: with no GPU end, the time of the write)
    if (gaps < end) end -= gaps;
    if (r->t_ready && s && c1 >= s) { uint64_t at = g_line_end > r->t_ready ? g_line_end : r->t_ready; if (at < s) { off = s - at; end -= off; } }
    if (end > g_line_end) g_line_end = end;
    g_line_fence = fence;
    return off;
}
// Publish a 16-byte NVNcounterData {counter, timestamp} with counter stored before a release store of timestamp:
// lockless pollers (such as Unreal Engine 4.27's RHIGetRenderQueryResult) spin on timestamp != 0 without nvnSyncWait
// and immediately read counter, so ARM64 must not expose the new timestamp before the counter value lands.
static inline void post_counter_publish(uint64_t addr, uint64_t counter, uint64_t ts) {
    if (!(addr & 7)) {
        _Atomic uint64_t *dst = (_Atomic uint64_t *)(uintptr_t)addr;
        atomic_store_explicit(&dst[0], counter, memory_order_relaxed);
        atomic_store_explicit(&dst[1], ts, memory_order_release);
    } else {
        memcpy((void *)(uintptr_t)addr, &counter, sizeof counter);
        atomic_thread_fence(memory_order_release);
        memcpy((void *)(uintptr_t)(addr + sizeof counter), &ts, sizeof ts);
    }
    nvn_shadow_writeback(addr, 16);
}
static void post_run(post_rec *r, uint64_t c0, uint64_t c1) {
    // A guest SyncWait may run completion on a thread whose outer pool never drains.
    // MTLBuffer.contents may autorelease its receiver; keep that lifetime inside the completed copy.
    @autoreleasepool {
    size_t n = r->n; post_op *ops = r->ops; seg_clk *sc = r->sc; uint32_t seg_last = r->seg_last;
    uint64_t off = sub_place(r, c0, c1);
    // GPU stores have already landed in the shadow. Publish the observed
    // writes before synthesizing CPU reports and releasing the fence.
    if (r->gml) { gml_writeback(CFBridgingRelease(r->gml), r->fence); r->gml = NULL; }
    for (size_t i = 0; i < n; i++) {
        if (ops[i].kind == 1) continue;   // A terminal release publishes after every earlier GPU write has landed.
        else if (ops[i].kind == POST_BUFFER_COPY) {
            // b2b_flush() already stamped these pages before any dependent upload or commit;
            // re-stamping at GPU completion would invalidate textures whose GPU uploads already consumed this copy in queue order.
            nvn_shadow_writeback(ops[i].addr, ops[i].copy_end - ops[i].addr);
        }
        else if (ops[i].kind == POST_SHADOW_WB) nvn_shadow_writeback(ops[i].addr, ops[i].copy_end - ops[i].addr);
        else if (ops[i].kind == POST_LOOP_HIT) loop_hit_complete(ops[i].vis, ops[i].val, r->fence);
        else if (ops[i].kind == 3) {   // Samples passed: the running total, in submission order
            if (ops[i].mode == VIS_ZERO) { g_vis_acc = 0; continue; }
            if (ops[i].v) {
                g_vis_acc += ((const uint64_t *)((__bridge id<MTLBuffer>)ops[i].vis).contents)[ops[i].type];
                CFRelease(ops[i].vis);
            } else if (ops[i].vis) {
                vis_list *l = ops[i].vis;
                for (int k = 0; k < l->n; k++) { g_vis_acc += ((const uint64_t *)((__bridge id<MTLBuffer>)l->s[k].buf).contents)[l->s[k].slot]; CFRelease(l->s[k].buf); }
                free(l);
            }
            if (ops[i].mode == VIS_REPORT) post_counter_publish(ops[i].addr, g_vis_acc, gpu_ticks());
        }
        else { uint64_t t = rep_ticks(&ops[i], sc, seg_last, c0, c1, off); post_counter_publish(ops[i].addr, (uint64_t)ops[i].v, t); }   // counter field is 0 for timestamp reports, (uint64_t)v for ReportValue (see rc_value)
    }
    // Forwarded counter values expire once their CPU-visible reports have landed.
    // This precedes event publication so a released CPU writer is never hidden by stale knowledge.
    uint64_t completed=atomic_load_explicit(&g_rc_complete,memory_order_relaxed);
    while(completed<r->fence && !atomic_compare_exchange_weak_explicit(&g_rc_complete,&completed,r->fence,memory_order_release,memory_order_relaxed)) {}
    // Pass teardown can append mirror readbacks after the recorded signal. They are
    // preceding GPU writes, and must be CPU-visible before this prefix releases its event.
    for (size_t i = 0; i < n; i++) if (ops[i].kind == 1) { nvn_event_publish_gpu(ops[i].val,ops[i].mode,ops[i].v,r->fence); nvn_shadow_writeback((uint64_t)(uintptr_t)ops[i].val, 4); }
    free(ops); seg_clk_put(sc); r->ops = NULL; r->sc = NULL;
    atomic_store(&r->claimed, 1);
    pthread_mutex_unlock(&g_post_mu);
    }
}
// Keep g_ev at least at g_done so fast-wake waits and event listeners wake as soon as feedback completes a fence,
// even when Metal finishes a failed command buffer without executing rec_signal(g_ev, fence) (recoverable errors or revoked access).
static void fence_ev_raise(uint64_t f) {
    if (!g_ev || g_ev.signaledValue >= f) return;
    static os_unfair_lock lk = OS_UNFAIR_LOCK_INIT;   // never lower it
    os_unfair_lock_lock(&lk);
    if (g_ev && g_ev.signaledValue < f) g_ev.signaledValue = f;
    os_unfair_lock_unlock(&lk);
}
// Both GPU feedback and an early waiter complete records in submission order.
// Delayed callbacks carry their fence, never the identity of a recyclable slot.
static void post_one(uint64_t f, uint64_t fence, uint64_t now, uint64_t c0, uint64_t c1) {
    post_rec *r = &g_postr[f % POST_RING];
    if (!post_claim(r, f)) return;
    uint64_t start = r->t_commit;
    if (r->sc && r->sc->ncm) {   // nor before the command buffer committed before it ended
        uint64_t pe = atomic_load(&r->sc->t[r->sc->cm[r->sc->ncm - 1]][1]); if (pe > start) start = pe;
    }
    if (start > now) start = now;
    post_run(r, f == fence && c1 ? c0 : seg_ts() ? start : 0, f == fence && c1 ? c1 : seg_ts() ? now : 0);
}
static void post_complete_(uint64_t fence, uint64_t c0, uint64_t c1, int from_fb) {
    uint64_t now = guest_ns();
    for (uint64_t f = g_done + 1; f <= fence; f++) post_one(f, fence, now, c0, c1);
    pthread_mutex_lock(&g_done_mu); if (fence > g_done) g_done = fence;
    if (from_fb && fence > atomic_load_explicit(&g_fb_done, memory_order_relaxed))
        atomic_store_explicit(&g_fb_done, fence, memory_order_release);
    uint64_t done = g_done;
    uint32_t *scr = atomic_load(&g_mesh_scr); if (scr) __atomic_store_n(scr + DMSH_MESH_SCRATCH_DONE, (uint32_t)done, __ATOMIC_RELAXED);   // the slices of groups this fence cut off are free again
    pthread_cond_broadcast(&g_cv); pthread_mutex_unlock(&g_done_mu);
    fence_ev_raise(done);
    nvn_queue_gpu_progress();
}
static void post_complete(uint64_t fence, uint64_t c0, uint64_t c1) { post_complete_(fence, c0, c1, 1); }
static uint64_t g_sub_ready;   // mtl_sub_ready, for the submission being encoded
void mtl_sub_ready(uint64_t t) { g_sub_ready = t; }
static void rt_preserve_bound(void);
static void queue_program_preserve(void);
static void vc_commit(void);
static void treg_res_check(void);
// Every commit of the submission's command buffer (mtl_sub_commit, sub_cut, mdi_wait) ends it through cb_commit, so that none misses a step: mdi_wait committed without patching the raw
// pool table words until PR #2330. Sealed first: the transform feedback pass (its saves are blits), the blit encoder, the upload batch (its own command buffer, committed before this one) and the
// raw pool table words of the argument blocks encoded so far (gmem_commit_patch); then the residency set. A commit whose bookkeeping must see all of that (the submission's fence and the writes
// it counts, a segment's state list) seals before it: cb_commit seals again and finds nothing left to do
static void b2b_flush(void);
// Close active non-render encoders and drain deferred mid-submission work in canonical order
// before a timestamp boundary, segment cut, or command-buffer commit. When land_all_ubd is 0
// (segment cut / cb_seal), only copy-dependent deferred uniform updates land here; full commits
// and waits drain all deferred updates first via sub_flush_passes().
static void sub_quiesce_encoders(int land_all_ubd) {
    if (g_tf_enc) tf_pass_end();
    if (g_side_enc) side_end();
    if (g_nbcp) bcp_flush_idle();
    if (g_nrtmd) rt_mirror_drain();
    if (land_all_ubd ? g_nubd : g_ubd_has_copy) ubd_land();
    enc_close_blit();
}
// End transform feedback, land waiting lazy clears, flush pending target clears and any open
// render pass, and land all deferred inline uniform updates — canonical order before submission
// commits and external-encoder paths (tessellation, geometry, ray tracing).
static void sub_flush_passes_at(const char *fn, int line) {
    if (g_tf_enc) tf_pass_end();
    lc_land();
    rp_flush_at(fn, line);
    ubd_land();
}
#define sub_flush_passes() sub_flush_passes_at(__func__, __LINE__)
static void cb_seal(void) {
    sub_quiesce_encoders(0);
    if (g_b2b_n) b2b_flush();
    up_flush();
    gmem_commit_patch();
}
static void cb_commit(DmCommitFB *o, int end) {   // end: REC_CMT_NOW / REC_CMT_END / REC_CMT_SEG (rec_commit)
    cb_seal();
    res_commit();
    cb_end(g_cb, nil);
    rec_commit(g_cb, o, end); g_cbgen++;
}
static void treg_ghost_touch_sub(void);
uint64_t mtl_sub_commit(void) {
    sub_flush_passes();
    g_ts_pend = -1;   // nothing after it: the last segment's end is the command buffer's own (rep_ticks)
    cb_seal();   // before the fence and the writes it counts
    g_cut_copy = 0;
    treg_ghost_touch_sub();   // refresh ghost LRU for retired registrations directly bound in this submission before trimming
    own_ghost_trim();   // idle finalized textures past the ghost table's size go behind this submission's fence
    vc_commit();   // and the texture views of the textures the owner has let go, those evictions among them
    treg_res_check();   // DM_RES_CHECK=1: check live bindless descriptor views and note their allocations for late-retire checks
    treg_finish_submission();   // Late descriptor views retire behind this submission's fence.
    void dlss_retire_drain(void); dlss_retire_drain();   // finalized DLSS networks' scalers retire behind this submission's fence
    rt_preserve_bound();   // The game may reuse completed command memory; queue bindings must not point into its texture snapshots.
    queue_program_preserve(); // Submitted metadata may retire while these programs remain bound.
    uint64_t fence = ++g_fence;
    pm_probe_commit(fence);
    if (g_nvs) vis_post(VIS_FOLD, 0);   // this submission's slots after its last report: read at its completion (Occlusion queries)
    gw_commit(fence); rc_commit(fence);
    if (g_vis_ring_i >= 0) g_vis_ring[g_vis_ring_i].fence = fence;
    // CPU-visible effects after completion: copy the op table into the callback
    post_shadow_coalesce();
    size_t n = g_npost; post_op *ops = n ? malloc(n * sizeof *ops) : NULL; post_rec *pr = &g_postr[fence % POST_RING];
    if (ws_on()) for (size_t i = 0; i < n; i++) { if (g_post[i].kind == POST_BUFFER_COPY || g_post[i].kind == POST_SHADOW_WB || g_post[i].kind == POST_LOOP_HIT) continue; int k = g_post[i].kind == 2 ? (g_post[i].type == 0 || g_post[i].type == 0x10 ? 3 : 4) : g_post[i].kind == 3 ? (g_post[i].mode == VIS_REPORT ? 2 : 0) : 1; atomic_fetch_add(&g_ws_post[k], 1); }   // 1 event, 2 samples passed, 3 timestamp, 4 other counter
    if (n) memcpy(ops, g_post, n * sizeof *ops);
    NSArray<dispatch_block_t> *commit_blocks = [g_commit_blocks copy];
    DmCommitFB *o = [DmCommitFB new];
    atomic_fetch_add(&g_seg_inflight, 1);
    [o addFeedbackHandler:^(id<MTL4CommitFeedback> f) { (void)f; atomic_fetch_sub(&g_seg_inflight, 1); for (dispatch_block_t block in commit_blocks) block(); }];
    uint64_t gpu_f = atomic_load(&g_cur_frame); gpu_tag_begin(gpu_f); o->gpu_tag = gpu_f + 1;
    cctx_t cctx = cctx_take();
    cbs_list *cbs = cbs_take(); cbs_fly_put(fence, cbs);
    seg_clk *sc = g_sclk; uint32_t seg_last = g_seg; g_sclk = NULL;
    pthread_mutex_lock(&g_post_mu);
    if (!atomic_load(&pr->claimed) && pr->fence) MDIE("post ring: the writes of fence %llu never ran, %d submissions on (more in flight than the allocator pool allows)", (unsigned long long)pr->fence, POST_RING);
    pr->n = n; pr->ops = ops; pr->gml = CFBridgingRetain(g_gml_writebacks); pr->sc = sc; pr->seg_last = seg_last; pr->t_commit = guest_ns(); pr->t_ready = g_sub_ready; g_sub_ready = 0; atomic_store(&pr->claimed, 0); atomic_store(&pr->fence, fence);
    pthread_mutex_unlock(&g_post_mu);
    int lost_test = gpu_lost_test();
    [o addFeedbackHandler:^(id<MTL4CommitFeedback> cb) {
        gpu_tag_done(gpu_f, cb.GPUStartTime, cb.GPUEndTime);
        if (ws_on()) ws_fb(fence, cb.GPUEndTime);
        uint64_t c0 = 0, c1 = 0; if (seg_ts()) { c0 = gpu_s_guest_ns(cb.GPUStartTime); c1 = gpu_s_guest_ns(cb.GPUEndTime); }
        if (cb.error) { atomic_store(&g_last_commit_error, 1); res_top_once(cb.error); static int n, nv; int victim = gpu_err_only_victim(cb.error, 0, 0); if (victim ? nv++ < 1 : n++ < 8) MLOG("[RED] command buffer error details fence=%llu: %s | GPU %.3f→%.3f", (unsigned long long)fence, cb.error.description.UTF8String, cb.GPUStartTime, cb.GPUEndTime); if (!victim) MLOG("[RED] state of the failed submission fence=%llu: frame %llu; since the last submission: passes +%llu, first texture uploads +%llu, re-uploads +%llu, serial table changes +%llu; deferred-release queue %lu", (unsigned long long)fence, (unsigned long long)cctx.frame, (unsigned long long)cctx.dpass, (unsigned long long)cctx.dup, (unsigned long long)cctx.dreup, (unsigned long long)cctx.dser, cctx.nd); MLOG("[RED] command buffer execution error: %s", cb.error.localizedDescription.UTF8String); }
        char where[64]; snprintf(where, sizeof where, "fence %llu, its last command buffer", (unsigned long long)fence); cbs_feedback(cbs, cb.error, where);
        gpu_lost_check(lost_test ? gpu_lost_test_error() : cb.error, "submission");
        post_complete(fence, c0, c1);
        defer_drain(); defer_idle_commit();
    }];
    void arena_commit(uint64_t fence); arena_commit(fence);
    gp_periodic_finish();
    if (!g_gp_every && g_gp_state == 1 && !gp_active() && g_gp_slot >= 0) {
        int slot = g_gp_slot, hu = g_gp_slots[slot].heaps_used, gn = g_gp_n, gd = g_gp_dropped;
        gp_lab *gl = malloc(sizeof(gp_lab) * (size_t)(gn ? gn : 1)); if (gn && gl) memcpy(gl, g_gp_lab, sizeof(gp_lab) * (size_t)gn);
        uint64_t gf = g_gp_frame;
        g_gp_state = 2; g_gp_slot = -1; g_gp_n = 0; g_gp_dropped = 0; g_gp_cur = -1; g_gp_e = NULL;
        atomic_store_explicit(&g_gp_slots[slot].busy, 1, memory_order_release);
        [o addFeedbackHandler:^(id<MTL4CommitFeedback> f) { (void)f; gp_report(slot, hu, gn, gd, gl, gf); }];
    }
    cb_commit(o, REC_CMT_END);   // the stores it holds come before any later upload batch (gsb_held)
    if (!lost_test) rec_signal(g_ev, fence);
    // With the encode thread the records go to it and the replay goes on with the next submission: what comes after it on the queue is a record too (the next submission's commits,
    // upload batches, snapshot copies), a CPU wait for the GPU waits for the fence's signal behind this commit, and a present of the game's own texture waits for this note
    // (sub_commit_wait). The replay used to wait for the encode thread here: Ocarina of Time makes about 30 submissions a frame (one at each event signal), and on the iPhone the GPU
    // sat idle before most of them while the replay waited and then translated the next one (13.6 of 14.8 ms of gaps in a 35 ms frame; docs/reference/rendering.md)
    if (rec_on() && g_rb_started) { uint64_t *q = rec_putn(RO_NOTE, 0, 2); q[0] = (uint64_t)(uintptr_t)&g_sub_cmt; q[1] = fence; rec_publish(); }
    else atomic_store(&g_sub_cmt, fence);
    g_alloc_fence[g_alloc_cur] = fence;
    g_cb = nil; g_cb_enc = nil;
    atomic_store(&g_sub_open, 0);   // after ++g_fence and the last encoding: a buffer retired from now on waits for this fence at most
    pend_reset();   // gw_commit(fence) has moved this submission's pending/sbw/hw writes into the fence-tagged tables; clear them so post-commit lookups (pkg_edges_clean) do not see stale submission writes after the fence completes
    { void nvn_shadow_sub_end(void); nvn_shadow_sub_end(); }
    defer_idle_commit();   // a feedback handler that drained since this submission's own commit saw it open
    g_commit_blocks = nil;
    g_gml_writebacks = nil;
    objc_autoreleasePoolPop(g_sub_pool); g_sub_pool = NULL;
    cp_report();
    return fence;
}

// A present of the game's own texture waits for the submissions before it (g_sub_cmt), as the display command buffer goes to the queue directly and must come after the work that drew the picture
static void sub_commit_wait(uint64_t fence) { if (fence && rec_on()) { rec_wake_for_fence(fence); rec_note_wait(&g_sub_cmt, fence); } }
uint64_t mtl_completed_fence(void) { return atomic_load_explicit(&g_done,memory_order_acquire); }
uint64_t mtl_last_fence(void) { return g_fence; }
// Same read order as pool_gone_release(): read g_sub_open before g_fence behind a seq_cst fence
// so a commit (++g_fence then g_sub_open = 0) landing between the two reads cannot return the
// pre-commit fence while that submission is still in flight.
uint64_t mtl_active_fence(void) {
    atomic_thread_fence(memory_order_seq_cst);
    uint64_t o = atomic_load_explicit(&g_sub_open, memory_order_acquire);
    if (g_active_fence_between) g_active_fence_between();
    return o ? o : atomic_load_explicit(&g_fence, memory_order_acquire);
}
static int cb_write_pending(uint64_t lo, uint64_t len) {
    if (!g_cb || !len) return 0;
    if (g_b2b_pending_gen == g_cbgen && g_b2b_pending_hi && b2b_range_dep(lo, len)) return 1;
    if (drw_valid()) return drw_hits(lo, len);
    uint64_t hi = len > UINT64_MAX - lo ? UINT64_MAX : lo + len;
    return pend_hits(lo, len) || g_sbw_over || sbw_hits(lo, hi);
}
uint64_t mtl_gpu_write_fence_since(uint64_t lo, uint64_t len, uint64_t since) {
    if (!len) return 0;
    if (cb_write_pending(lo, len)) return UINT64_MAX;
    uint64_t hi = len > UINT64_MAX - lo ? UINT64_MAX : lo + len;
    return gw_fence_since(lo, hi, since);
}
int mtl_gpu_write_pending_range(uint64_t lo, uint64_t len) {
    if (!len) return 0;
    if (!atomic_load(&g_sub_thread_set) || !on_sub_thread())
        return mtl_completed_fence() < mtl_active_fence();
    return mtl_gpu_write_fence_since(lo, len, atomic_load_explicit(&g_done, memory_order_acquire)) != 0;
}
int mtl_last_commit_error(void) { return atomic_load(&g_last_commit_error); }

static int fast_wake(void) { static int v = -1; if (v < 0) { const char *e = getenv("DM_NVN_FAST_WAKE"); v = !(e && !strcmp(e, "0")); MLOG("game SyncWaits wake on the GPU's signal of the fence%s (DM_NVN_FAST_WAKE)", v ? "" : ": off, on the feedback handler"); } return v; }
// A SyncWait woken by the GPU's signal: the CPU-side writes of every submission up to the fence that no feedback handler has run yet, run here. The fence's last segment ended
// now (c1); it started at the later of its commit and the previous segment's end (c0), as near as the CPU can tell without its feedback
static void post_early(uint64_t fence) {
    if (atomic_load_explicit(&g_done, memory_order_acquire) >= fence) return;
    post_complete_(fence, 0, 0, 0);
}
static int wait_done(uint64_t fence, int site) {
    if (site == WS_ALLOC) return atomic_load_explicit(&g_fb_done, memory_order_acquire) >= fence;
    return atomic_load_explicit(&g_done, memory_order_acquire) >= fence;
}
static int mtl_wait_at(uint64_t fence, uint64_t timeout_ns, int site) {
    if (wait_done(fence, site)) { if (ws_on()) ws_put(site, 0, 0); return 1; }
    if (timeout_ns > 0 && fence <= g_fence) rec_wake_for_fence(fence);
    uint64_t w0 = ws_t0();
    if ((site == WS_SYNC || site == WS_SYNC_NEWEST || site == WS_ACQ || site == WS_READTEX) && fast_wake() && g_ev && fence <= g_fence) {   // the game's own wait: wake on the GPU's signal (rec_signal(g_ev, fence) after each submission)
        uint64_t ms = timeout_ns / 1000000ull; if (ms > 3600000ull) ms = 3600000ull;
        if ([g_ev waitUntilSignaledValue:fence timeoutMS:ms]) post_early(fence);
        int ok = wait_done(fence, site);
        if (ok || timeout_ns < 1000000ull) {
            if (ws_on()) { ws_put(site, w0, 1); if (ok && site == WS_SYNC_NEWEST && ms != 0) ws_wake(fence); }
            return ok;
        }
        // The event and feedback waits share a finite budget; a timeout must not buy another full wait.
        if (timeout_ns != UINT64_MAX) {
            uint64_t used = ws_t0() - w0;
            if (used >= timeout_ns) {
                if (ws_on()) ws_put(site, w0, 1);
                return 0;
            }
            timeout_ns -= used;
        }
    }
    struct timespec dl; clock_gettime(CLOCK_REALTIME, &dl);
    uint64_t ns = (uint64_t)dl.tv_nsec + (timeout_ns > 3600000000000ull ? 3600000000000ull : timeout_ns);
    dl.tv_sec += ns / 1000000000ull; dl.tv_nsec = ns % 1000000000ull;
    pthread_mutex_lock(&g_done_mu);
    int r = 0;
    // An unbounded wait still waiting after 10 s is a hang: said once, with what it waits for (PRAGMATA's queue worker stopped here at its first 3D scene, no GPU error)
    struct timespec said; clock_gettime(CLOCK_REALTIME, &said); said.tv_sec += 10; int told = timeout_ns != UINT64_MAX;
    while (!wait_done(fence, site)) {
        int late = !told && (dl.tv_sec > said.tv_sec || (dl.tv_sec == said.tv_sec && dl.tv_nsec > said.tv_nsec));
        if (!(r = pthread_cond_timedwait(&g_cv, &g_done_mu, late ? &said : &dl))) continue;
        if (!late) break;
        told = 1; static _Atomic int n;
        if (atomic_fetch_add(&n, 1) < 4) {
            uint64_t stuck = g_done + 1;
            MLOG("[RED] the host has waited 10 s for GPU work up to fence %llu (wait site %d): completed %llu, submitted %llu; the GPU runs nothing it can finish",
                 (unsigned long long)fence, site, (unsigned long long)g_done, (unsigned long long)g_fence);
            pthread_mutex_unlock(&g_done_mu); cbs_fly_report(stuck); pthread_mutex_lock(&g_done_mu);   // the list's lock is not taken under g_done_mu
        }
    }
    int ok = wait_done(fence, site);
    pthread_mutex_unlock(&g_done_mu);
    if (ws_on()) { ws_put(site, w0, 1); if (ok && site == WS_SYNC_NEWEST && timeout_ns != 0) ws_wake(fence); }
    return ok;
}
// The game's SyncWait (hle_nvn.c), with what it waits for in the wait ledger
int mtl_wait(uint64_t fence, uint64_t timeout_ns) { return mtl_wait_at(fence, timeout_ns, !timeout_ns ? WS_SYNC_POLL : fence >= g_fence ? WS_SYNC_NEWEST : WS_SYNC); }
int mtl_wait_acq(uint64_t fence, uint64_t timeout_ns) { return mtl_wait_at(fence, timeout_ns, !timeout_ns ? WS_SYNC_POLL : WS_ACQ); }

static void mtl_finish_gpu_at(int site) {
    if (g_fence) mtl_wait_at(g_fence, UINT64_MAX, site);
    if (on_sub_thread()) rec_publish();   // a batch's commit may still be a record in the encode thread's current block (rec_commit_upload), as in up_begin and q_cb
    up_wait_zero(&g_up_pending, site);
}
#define mtl_finish_gpu() mtl_finish_gpu_at(WS_DIAG)
// A CPU read of GPU-written storage needs completion, not merely queue order. Shared by CPU texture uploads and indirect-count reads; GPU uploads stay asynchronous.
static int gpu_read_wait(int site) {
    if (g_tf_enc) tf_pass_end();
    rp_end();
    if (g_nlc) { if (site == WS_DIAG) lc_land(); else lc_land_storage_backed(); }
    ubd_land();
    cb_commit(nil, REC_CMT_NOW);
    if (!g_read_ev) g_read_ev = [g_dev newSharedEvent];
    uint64_t rv = atomic_fetch_add(&g_read_v, 1) + 1;
    rec_signal(g_read_ev, rv); rec_drain();
    uint64_t w0 = ws_t0(); int ok = [g_read_ev waitUntilSignaledValue:rv timeoutMS:10000];
    if (ws_on()) ws_put(site, w0, 1);
    if (!ok)
        MLOG("[RED] gpu_read_wait(site=%d) timed out: read_ev=%llu/%llu",
             site, (unsigned long long)g_read_ev.signaledValue, (unsigned long long)rv);
    if (ok) drw_drained();
    g_cb = rec_cb_new(); [g_cb beginCommandBufferWithAllocator:g_alloc4[g_alloc_cur]];
    return ok;
}
void mtl_gpu_write_wait_fence(uint64_t fence) {
    if (!fence) return;
    if (fence == UINT64_MAX) {
        if (g_cb && !gpu_read_wait(WS_UPALLOC)) MDIE("GPU write wait: the GPU did not finish its storage writes within 10 s");
        return;
    }
    if (!mtl_wait_at(fence, UINT64_MAX, WS_UPALLOC)) MDIE("GPU write wait: the GPU did not finish fence %llu", (unsigned long long)fence);
}
static int gpu_write_range_cb_live(uint64_t lo, uint64_t n) { return cb_write_pending(lo, n); }
static int gpu_write_range_gw_live(uint64_t lo, uint64_t n) {
    if (!n) return 0;
    uint64_t hi = n > UINT64_MAX - lo ? UINT64_MAX : lo + n;
    return gw_live(lo, hi);
}
static uint64_t tex_gpu_write_fence(const tex_t *t) {
    if (!t || !t->mem || !t->L.size) return 0;
    uint64_t lo = (uint64_t)(uintptr_t)t->mem;
    if (t->pool && nvn_sparse_pool(t->pool)) {
        if (nvn_sparse_backing_hits(t->pool, lo, t->L.size, gpu_write_range_cb_live)) return UINT64_MAX;
        if (nvn_sparse_backing_hits(t->pool, lo, t->L.size, gpu_write_range_gw_live)) return atomic_load_explicit(&g_fence, memory_order_relaxed);
        return 0;
    }
    return mtl_gpu_write_fence_since(lo, t->L.size, atomic_load_explicit(&g_done, memory_order_acquire));
}
void mtl_gpu_write_wait_tex(const tex_t *t) {
    if (!t || !t->mem || !t->L.size) return;
    if (!atomic_load(&g_sub_thread_set) || !on_sub_thread()) {
        if (mtl_completed_fence() < mtl_active_fence()) mtl_finish_gpu_at(WS_UPALLOC);
        return;
    }
    for (int tries = 0; tries < 2; tries++) {
        uint64_t f = tex_gpu_write_fence(t);
        if (!f) break;
        mtl_gpu_write_wait_fence(f);
    }
}
void mtl_present_flush(void);
// nvnQueueFinish waits for the GPU work submitted so far, not for queued presents to reach the screen: with a window, the display link takes one present per tick, so waiting for them
// made every QueueFinish cost one or two display frames. Fire Emblem: Three Houses' loader submits a copy and calls QueueFinish for each resource it uploads, and its first loading screen
// took 78 s on the iPhone (5 s windowless on the Mac). A swapchain texture is not handed back before its previous present is processed (AcquireTexture waits for that ticket)
void mtl_finish(void) { mtl_finish_gpu_at(WS_FINISH); }

static void dlss_queue_drain(void);
void mtl_drain(void) { present_drop_for_suspend(); mtl_present_flush(); present_drain_inflight(); snap_drain(1); mtl_init(); dlss_queue_drain(); id<MTLCommandBuffer> cb = q_cb(); [cb commit]; [cb waitUntilCompleted]; mtl_finish_gpu(); }
void mtl_suspend_drain(void) {
    @autoreleasepool {
        mtl_init();
        present_suspend_wait();
        gpu_keep_drain();
        snap_drain(0);
        dlss_queue_drain();
        dispatch_group_wait(g_present_readbacks, DISPATCH_TIME_FOREVER);
        do { mtl_finish_gpu(); } while (mtl_completed_fence() < mtl_last_fence());
    }
}

// ================= Render replay =================
#include "../../host/front.h"

#define RED_ONCE(k, ...) do { _Static_assert((k) < sizeof g_red_once / sizeof *g_red_once, "a RED_ONCE key past g_red_once: raise its size"); if (!atomic_fetch_add_explicit(&g_red_once[k], 1, memory_order_relaxed)) MLOG("[RED] " __VA_ARGS__); } while (0)
// NVN vertex streams 0–15 → Metal vertex buffer slots: 0–13 go to 16–29 (30 is the constant fallback buffer), 14 and 15 to 14 and 15. Metal has only the 31 slots 0–30; translated shaders use only buffer(0) (the argument buffer),
// and the host's own vertex functions read no vertex buffers. 13 Sentinels uses stream 15, and the old 16 + stream went out of range (Metal assertion: buffer index (31) must be < 31)
#define VB_SLOT(st) ((st) < 14 ? 16 + (st) : (st))

// Cache tables on the replay hot path always use nvn_hmap (C hash, keys not boxed); the table stores CFBridgingRetain'ed objects, CFRelease'd on replace / delete
static void hm_rel(void *v) { CFRelease(v); }   // hm_get_id, hm_put_id and hm_del_id are nvn_owner.h's
#include "nvn_upload.inc"
// ---------- Render passes: SetRenderTargets opens a new pass; clears before the first command in the pass are folded into the load action ----------
static struct {
    p_set_rt rt; int has_rt;
    uint8_t clear_c[8]; MTLClearColor cc[8]; uint64_t clear_c_bar[8];   // clear_c_bar[i]: g_fb_bar + 1 when OP_CLEAR_COLOR ran (0 = unset -> current g_fb_bar)
    uint8_t clear_d, clear_s; double cd; uint32_t cs;
    p_scissor sc; int has_sc;
    uint8_t dup_prefer;   // preferred attached slots when R.rt aliases one subresource at several colour slots (rt_dup_omit)
} R;

static id<MTL4RenderCommandEncoder> g_enc;
// Segment timestamps keep a GPU boundary every cut_draws() draws, a relaxed timestamp in a counter heap, even when sub_cut keeps the command buffer open (it commits only once the GPU
// has run out of work). With the encode thread the timestamp writes are recorded with the encoder's other commands (nvn_rec.h RO_R_TS / RO_C_TS) and run in order, so the heap serves it too:
// without it every boundary had to stay a commit, and as segment timestamps are every game's, every iPhone game (the encode thread is on there) would have committed every 64 draws
enum { TS_SLOTS = 4096 };   // the largest timestamp heap Metal makes
static uint32_t g_ts_next; static int g_ts_state, g_ts_s0;   // state: 0 not tried, 1 on, -1 off; s0: the slot of this submission's first boundary
static int ts_on(void) {
    if (!g_ts_state) { g_ts_state = -1;
        if (seg_ts()) { MTL4CounterHeapDescriptor *hd = [MTL4CounterHeapDescriptor new]; hd.type = MTL4CounterHeapTypeTimestamp; hd.count = TS_SLOTS; NSError *er = nil;
            g_ts_heap = [g_dev newCounterHeapWithDescriptor:hd error:&er];
            if (g_ts_heap) g_ts_state = 1; else MLOG("[RED] counter timestamps: no counter heap (%s): every segment boundary stays a commit", er.description.UTF8String); } }
    return g_ts_state > 0;
}
static int ts_stamp(void) {   // no render encoder open. Written at the start of the next encoder (ts_encoder), as a write between encoders cost the GPU 0.6 ms a frame at about 8 boundaries; boundaries with nothing between them are one time
    if (g_ts_pend >= 0) return g_ts_pend;
    int slot = (int)(g_ts_next++ % TS_SLOTS); [g_ts_heap invalidateCounterRange:NSMakeRange((NSUInteger)slot, 1)];
    if (g_blit) [g_blit writeTimestampWithGranularity:MTL4TimestampGranularityRelaxed intoHeap:g_ts_heap atIndex:(NSUInteger)slot]; else g_ts_pend = slot;
    return slot;
}
static uint64_t g_ts_begin;   // guest ns when this submission began encoding: no GPU timestamp of it is earlier (rep_ticks)
static void ts_sub_begin(void) { if (ts_on()) { g_ts_s0 = ts_stamp(); g_ts_begin = guest_ns(); } }
static void ts_clk(void) {   // the submission's first report or boundary
    if (!ts_on() || g_sclk) return;
    g_sclk = calloc(1, sizeof *g_sclk); if (!g_sclk) MDIE("segment clock allocation failed"); atomic_store(&g_sclk->refs, 1); g_sclk->b[0] = (uint16_t)g_ts_s0; g_sclk->nb = 1; g_sclk->begin = g_ts_begin;
}
static void ts_boundary(void) {   // the end of a segment and the start of the next
    if (!ts_on()) return;
    ts_clk(); if (g_sclk->nb <= SEG_CLK_N) g_sclk->b[g_sclk->nb++] = (uint16_t)ts_stamp();
}
static int enc_open(void) { return g_enc != nil; }
// Target info of the current render pass: determined once from the attachments at rp_begin and shared by all draws in the pass (pipeline key, depth-stencil, viewport / scissor all depend only on it)
static struct { uint32_t cfmt[8], dfmt, sfmt, nvn_dfmt, samples; int hd, hs; uint8_t has_color; NSUInteger tw, th; uint64_t serial; int layered;
    const void *dsrc, *dheap; int dlv, dsl; NSUInteger dw, dh; uint64_t att_bytes; uint8_t dup_omit; } g_pass;
static int g_rp_layered;   // the pass about to open is for a vertex shader that writes the layer (draw → rp_begin_ex)
// Slice-merged passes (DM_NVN_SLICE_MERGE, on by default; 0 off): consecutive passes that each draw into another layer of one level of the same array or cube texture,
// with compatible barriers, state, deferred uploads and draws between them (sm_scan), run as one layered pass. Each draw reaches its layer through a vertex
// amplification view mapping (count 1, renderTargetArrayIndexOffset), which needs pipelines built with maxVertexAmplificationCount 2 (sm_amp_get; a pipeline with the default 1 ignores
// the mapping and every draw lands in the first layer). On Apple GPUs a render pass costs about 35-40 us whatever it draws (M2 Max): Breath of the Wild filters its environment cube map
// every tenth frame in 132 one-draw passes, 22 levels of 6 faces, and that frame's GPU time grew by about 5 ms
static struct { int on, lo, hi; } g_sm_plan;   // set by draw() for the pass rp_begin_ex is about to open
static uint64_t g_sm_npass, g_sm_ncont, g_sm_nwait;   // slice-merged passes, layer switches taken into them, draws that left one because their pipeline was not built yet
static int g_pso_amp;   // pso_get: the pipeline of a slice-merged pass (sm_amp_get)
static uint8_t g_pso_bc;   // pso_get: software bias-before-clamp mode for the current draw (0=off, 1=greater, 2=less, 3=any)
static uint8_t g_pso_icb;   // pso_get: render pipeline supports execution via MTLIndirectCommandBuffer (OP_MULTI_DRAW GPU ICB path)
// Face-split draws (DM_NVN_FACE_SPLIT; see fsp_plan): the open pass holds one draw whose colour targets are layers of one texture level, attached once with all those layers. Target i is
// layer g_fsp_layer[i] of it, drawn with g_fsp_ps[i] (nil: the draw leaves target i as it is)
static struct { int on, n; uint32_t fmt; } g_fsp_plan;   // set by draw() for the pass rp_begin_ex is about to open: the draw qualifies and its pipelines are built
static __unsafe_unretained id<MTLRenderPipelineState> g_fsp_ps[8];
static MTLLogicalToPhysicalColorAttachmentMap *g_fsp_map[8];   // colour output i to attachment 0, made once
static uint64_t g_fsp_npass, g_fsp_nwait;   // face-split passes; draws that kept their targets because a pipeline was not built yet
void mtl_fsp_stats(uint64_t *np, uint64_t *nw) { *np = g_fsp_npass; *nw = g_fsp_nwait; }
// Face-split draws merged by level (DM_NVN_FACE_MERGE, see fsm_plan): later face-split draws into other textures of the same level size join the open face-split pass, g_fsm[k] as
// attachment k + 1, and the replay skips them where it reaches them (fsm_take)
enum { FSM_MAX = 7, FSM_TAKEN = 64 };
typedef struct { const uint8_t *op; p_set_rt rt; NSUInteger level, slice; uint64_t ser; int n; uint8_t layer[8]; __unsafe_unretained id<MTLRenderPipelineState> ps[8]; } fsm_draw;
static fsm_draw g_fsm[FSM_MAX]; static int g_fsm_np, g_fsm_na, g_fsm_drain;   // planned for the pass rp_begin_ex opens next; attached to the open pass; joined draw needs rt_mirror_drain
static const uint8_t *g_fsm_taken[FSM_TAKEN]; static int g_fsm_ntaken; static uint64_t g_fsm_taken_sub;   // moved draws the replay has not reached yet, in submission g_fsm_taken_sub
static uint64_t g_fsm_moved, g_fsm_npass;
static MTLLogicalToPhysicalColorAttachmentMap *g_fsm_map[FSM_MAX + 1][8];   // colour output i to attachment k, made once
void mtl_fsm_stats(uint64_t *moved, uint64_t *passes) { *moved = g_fsm_moved; *passes = g_fsm_npass; }
static void fsm_attach(MTL4RenderPassDescriptor *pd);
static void td_joined(const fsm_draw *m);
// At pass opening, joined attachments belong to later draws. R.rt still names the first draw's faces.
static uint64_t pass_color_serial(NSUInteger i) {
    if (i && i <= (NSUInteger)g_fsm_na) return g_fsm[i - 1].ser;
    return i < (NSUInteger)R.rt.n && R.rt.color[i] ? R.rt.color[i]->serial : 0;
}
void mtl_sm_stats(uint64_t *np, uint64_t *nc, uint64_t *nw) { *np = g_sm_npass; *nc = g_sm_ncont; *nw = g_sm_nwait; }
static __unsafe_unretained id<MTLRenderPipelineState> g_enc_pso; static __unsafe_unretained id<MTLDepthStencilState> g_enc_dss;   // Already set on this encoder (not set again if identical)
// Dynamic state already sent on the open render encoder: each draw used to send all nine (stencil reference, viewport, scissor, cull, winding, fill, depth bias, depth clip, blend colour);
// now a value is sent only when it differs. g_ed.ok holds one bit per item and is cleared for every new encoder and after a clear triangle (which sets its own). Depth bounds are
// the exception: a new encoder starts with the test off (rp_begin_ex sets ED_DBND with (0, 1)), and an in-pass clear triangle resets them itself, so neither costs a call
static struct { unsigned ok; uint32_t sref, sref_b; MTLViewport vp; MTLScissorRect sc; int cull, wind, fill, clip, pos_far, vp_oll, q_oll; uint8_t bc; float bias[3], blend[4], dbnd[2]; } g_ed;
enum { ED_SREF = 1, ED_VP = 2, ED_SC = 4, ED_CULL = 8, ED_WIND = 16, ED_FILL = 32, ED_BIAS = 64, ED_CLIP = 128, ED_BLEND = 256, ED_DBND = 512,
       ED_ALL_DYN = ED_SREF | ED_VP | ED_SC | ED_CULL | ED_WIND | ED_FILL | ED_BIAS | ED_CLIP | ED_BLEND | ED_DBND };
static unsigned g_ed_dirty = ED_ALL_DYN;   // dynamic-state bits dirtied by state_op since the last draw on the replay thread
// Depth bounds (OP_DEPTH_BOUNDS, nvn_dbnd.h). Metal's depth bounds test requires an Apple10 GPU or later (validation aborts at the encoder call on Apple9 and earlier).
// Nothing goes to an encoder until a draw first has bounds to test (g_dbnd_hw stays -1 until then), so a game that never enables the test makes no call at all.
// DM_NVN_DEPTH_BOUNDS=0 ignores the bounds on every GPU; ab alternates on/off with DM_AB phases for A/B measurement
static int g_dbnd_mode = -1, g_dbnd_hw = -1;   // DM_NVN_DEPTH_BOUNDS mode (-1 = not read); GPU support (-1 = not queried yet; t_depth_bounds.m can override)
static void (*g_dbnd_test_enc)(float lo, float hi);   // t_depth_bounds.m: optional hook to intercept encoder calls on GPUs below Apple10
static uint64_t g_dbnd_ops, g_dbnd_draws, g_dbnd_calls, g_dbnd_empty;
static inline int dbnd_on(void) { if (__builtin_expect(g_dbnd_mode < 0, 0)) { g_dbnd_mode = sw_mode("DM_NVN_DEPTH_BOUNDS", 1); if (!g_dbnd_mode) MLOG("DM_NVN_DEPTH_BOUNDS=0: depth bounds ignored"); } return sw_on(g_dbnd_mode); }
static int dbnd_hw(void) {
    if (__builtin_expect(g_dbnd_hw >= 0, 1)) return g_dbnd_hw;
    g_dbnd_hw = g_dev ? [g_dev supportsFamily:MTLGPUFamilyApple10] : 0;
    if (g_dbnd_hw) MLOG("depth bounds test: applied through Metal's depth bounds test (Apple10+ GPU; DM_NVN_DEPTH_BOUNDS=0 ignores it)");
    else MLOG("depth bounds test: requested, but this GPU lacks Metal's depth bounds test (Apple10 GPUs and later); ignored, every draw runs as if it were off");
    return g_dbnd_hw;
}
// Whether depth bounds actually test or cull fragments on this GPU (matching draw_ / geo_mesh_run_fits):
// stays lazy (never queries g_dbnd_hw) when dbnd->on is 0 or the range is a no-op (DBND_OFF).
static inline int dbnd_reads_depth(const p_depth_bounds *dbnd) {
    if (!dbnd->on) return 0;
    float b[2];
    if (dbnd_resolve(1, dbnd->lo, dbnd->hi, b) == DBND_OFF) return 0;
    return dbnd_on() && dbnd_hw();
}
static void enc_dbnd(id en, const float b[2]) {   // id: draw_ holds its encoder under the classic protocol's type
    if ((g_ed.ok & ED_DBND) && g_ed.dbnd[0] == b[0] && g_ed.dbnd[1] == b[1]) return;
    if (g_dbnd_test_enc) g_dbnd_test_enc(b[0], b[1]); else enc_r_depth_bounds(en, b[0], b[1]);
    g_dbnd_calls++; g_ed.dbnd[0] = b[0]; g_ed.dbnd[1] = b[1]; g_ed.ok |= ED_DBND;
}
int mtl_depth_bounds_hw(void) { return dbnd_on() && dbnd_hw(); }
void mtl_dbnd_stats(uint64_t *ops, uint64_t *draws, uint64_t *calls, uint64_t *empty) { *ops = g_dbnd_ops; *draws = g_dbnd_draws; *calls = g_dbnd_calls; *empty = g_dbnd_empty; }
static int g_pso_dirty = 1, g_dss_dirty = 1;   // Pipeline / depth-stencil related state was changed during replay
static uint64_t g_pso_st_sgen = 1, g_mpso_sgen = 1;   // g_pso_st_sgen: pipeline non-program state (including vertex layout); g_mpso_sgen: non-vertex pipeline state (mesh pipelines & bz_bind)
#define PSO_DIRTY()      do { g_pso_dirty = 1; g_pso_st_sgen++; g_mpso_sgen++; } while (0)
#define PSO_DIRTY_V()    do { g_pso_dirty = 1; g_pso_st_sgen++; } while (0)
#define PSO_DIRTY_PROG() do { g_pso_dirty = 1; } while (0)
static uint64_t g_stat_args_enc, g_stat_args_reuse, g_stat_args_patch;   // Argument buffer: new-encode / reuse / patched (only CBUF slots written again) counts
static uint64_t g_stat_draw, g_stat_pass, g_bw_load, g_bw_store, g_pass_full_rw, g_udc_saved_bytes;   // Bandwidth ledger: attachment load / store bytes, number of full load-store passes
// DM_NVN_PASSDUMP: records pass attachments / samples / presents one by one (textures by serial) for offline data-flow analysis; the pass numbers of P / D / R / S lines agree (= g_stat_pass after the pass is opened)
// DM_NVN_PASSDUMP=frame number, or start-end (inclusive at both ends)
static int g_kd_force;   // the draw DM_NVN_KEYDUMP matched: force the per-binding records on (see kd_draw)
static int g_ks_left = -1, g_ks_watch, g_ks_armed, g_ks_pass_natt;   // DM_NVN_KEYSNAP: remaining captures, watching fragment encode_args, armed for post-draw snapshot, active pass attachments
static void ks_note(MTL4RenderPassDescriptor *pd, NSUInteger nc);
static void ks_pass_clear(void);
static void ks_record_tex(id<MTLTexture> t, int reg, int tid, uint64_t ser, int is_img);
static void ks_record_samp(int reg, int sid, const samp_par *sp);
static _Atomic long g_pd_a0 = -2, g_pd_a1;   // the frames dumped (inclusive); -2 = DM_NVN_PASSDUMP not read yet, -3 = DM_NVN_PASSDUMP=every:<n>
static long g_pd_every;
static inline int passdump(void) {
    if (g_kd_force) return 1;
    if (__builtin_expect(g_pd_a0 == -1, 1)) return 0;   // off (the usual case): answered first, it is asked for every binding of every draw
    if (g_pd_a0 == -2) { const char *e = getenv("DM_NVN_PASSDUMP");
        if (e && !strncmp(e, "every:", 6)) { g_pd_every = atol(e + 6); g_pd_a1 = -1; g_pd_a0 = g_pd_every > 0 ? -3 : -1; }   // one frame in every n, halfway between two DM_NVN_GPUPROF=every:n frames
        else { g_pd_a1 = e && strchr(e, '-') ? atol(strchr(e, '-') + 1) : e ? atol(e) : -1; g_pd_a0 = e ? atol(e) : -1; } }
    long f = (long)atomic_load(&g_cur_frame), a0 = g_pd_a0;
    if (a0 == -3) return f > 0 && f % g_pd_every == g_pd_every / 2;
    return a0 >= 0 && f >= a0 && f <= g_pd_a1;
}
// The next n frames' passes, on request (the Mac's DM_CTL "passdump n", hle_hid.c): for a scene that a fixed DM_NVN_PASSDUMP frame range cannot be timed to
void dm_gfx_passdump_next(long n) { long f = (long)atomic_load(&g_cur_frame); g_pd_a1 = f + n; g_pd_a0 = f + 1; }
#define PD(...) do { if (passdump()) { flockfile(stderr); fprintf(stderr, "[pass] F%llu ", (unsigned long long)atomic_load(&g_cur_frame)); fprintf(stderr, __VA_ARGS__); fputc('\n', stderr); funlockfile(stderr); } } while (0)
static void blit_note(void) { if (g_enc) PD("E %llu copy / buffer update ends the render pass", g_stat_pass); }
__attribute__((weak)) void dm_guest_frame_tick(void) {}   // hle_os.c provides the strong definition (DM_DETCLOCK + per-frame cheats); a no-op when graphics unit tests do not link the host
__attribute__((weak)) int dm_detclock_enabled(void) { return 0; }   // Same as above: the host's hle_os.c provides the strong definition; when graphics unit tests do not link the host, the deterministic clock is treated as off
// The guest clock when graphics unit tests do not link the host (hle_os.c): now_ns, as the host's is with no pause and no deterministic clock, whatever clock the test gives now_ns
// (bp_now's is the host's). Counter reports map GPU timestamps and feedback times through it; stubs that returned 0 sent every report to the time of its completion handler, so two
// reports of one command buffer read the same time whenever both writes fell in one microsecond of CLOCK_MONOTONIC (t_feedback "two reports in one command buffer read two times"
// failed in about half the runs)
__attribute__((weak)) uint64_t guest_ns(void) { return now_ns(); }
__attribute__((weak)) uint64_t guest_ns_at_host_time(uint64_t host_ns) { return host_ns; }
static uint64_t att_bytes_area(id<MTLTexture> t, NSUInteger level, NSUInteger aw, NSUInteger ah) {
    if (!t) return 0;
    NSUInteger w = MAX(t.width >> level, 1), h = MAX(t.height >> level, 1);
    if (aw && aw < w) w = aw;
    if (ah && ah < h) h = ah;
    MTLPixelFormat pf = t.pixelFormat;
    NSUInteger bpp = pf == MTLPixelFormatDepth32Float_Stencil8 ? 5 : pf == MTLPixelFormatDepth16Unorm ? 2 :
                     pf == MTLPixelFormatStencil8 || pf == MTLPixelFormatX32_Stencil8 ? 1 : mtl_pf_bytes(pf);
    if (!bpp) bpp = 4;   // Depth32Float and formats with no known color width
    return (uint64_t)w * h * bpp * t.sampleCount;
}
static uint64_t att_bytes(id<MTLTexture> t, NSUInteger level) { return att_bytes_area(t, level, 0, 0); }
static NSUInteger color_layer(MTLRenderPassColorAttachmentDescriptor *c) {
    return c.texture.textureType == MTLTextureType3D ? c.depthPlane : c.slice;
}
// The render attachment selects a particular mip, while MTLTexture.width/height still describe the base level. Empty attachments do not take part in the bounds.
static NSUInteger mip_extent(NSUInteger size, NSUInteger level) {
    return level < sizeof(size) * 8 ? MAX(size >> level, 1) : 1;
}
static void pass_dims(MTL4RenderPassDescriptor *pd, uint32_t att_mask, NSUInteger *w, NSUInteger *h) {
    *w = *h = 0;
    for (uint32_t m = att_mask & (AD_MASK_COLOR | AD_MASK_DEPTH | AD_MASK_STENCIL); m; m &= m - 1) {
        int k = __builtin_ctz(m);
        MTLRenderPassAttachmentDescriptor *a = k < 8 ? (MTLRenderPassAttachmentDescriptor *)pd.colorAttachments[k] : k == 16 ? (MTLRenderPassAttachmentDescriptor *)pd.depthAttachment : (MTLRenderPassAttachmentDescriptor *)pd.stencilAttachment;
        if (!a.texture) continue;
        NSUInteger aw = mip_extent(a.texture.width, a.level), ah = mip_extent(a.texture.height, a.level);
        *w = *w ? MIN(*w, aw) : aw; *h = *h ? MIN(*h, ah) : ah;
    }
    if (!*w) { *w = MAX(pd.renderTargetWidth, 1); *h = MAX(pd.renderTargetHeight, 1); }   // attachment-less pass (rp_begin_ex_): its explicit size
}

void ts_after(void);
// ---------- Attachment stores: at pass end, an attachment this pass did not change is not written back ----------
// On TBDR every attachment is written back to memory in full when the pass ends; Switch (Maxwell immediate-mode rendering) has no such cost.
typedef struct { uint64_t ser, bytes; uint32_t lv, sl; int idx; uint8_t depth, state, ridx, drawn, why, load, wrote, wwhy, img, rast, fam_san; const char *wkey; int wslot; void *fam_tex; } sd_att;   // depth: 0 color 1 depth 2 stencil (the two parts of a combined depth-stencil texture are decided separately)   // state 0 undecided 1 needed 2 redundant; idx: color attachment index, -1 for depth
// Depth and stencil have independent store decisions, even in one combined texture.
// Eight color targets therefore need ten records (XC2 uses the full set).
enum { SD_ATT_MAX = 8 + 2 };
static sd_att g_sd[SD_ATT_MAX]; static int g_nsd;
static uint32_t g_sd_pend;   // udc_note_draw fast exit: bits 0..7 color slots needing wrote/rast, bit 8 depth, bit 9 stencil, bit 10 any attachment needing img/wrote
static uint8_t g_sd_dup_mask;   // bit i: R.rt.color[i] duplicates an earlier slot in the open pass (checked once in rp_begin_ex_)
// Attachments this pass did not write (depth / stencil test only, color write mask 0, etc.) get their write-back changed to DontCare: the content is already in memory, saving one full write-back.
// Verified on Mac (same-process screenshots match null control) and A19 Pro (private Depth32F_S8 / RGBA8 readback after DontCare differs in 0 places).
// ---------- In-process A/B phases (DM_AB, measurement) ----------
// DM_AB=<frames> splits the run into phases of that many frames (frame f is in phase f / frames) and alternates the switches whose value is ab (sw_mode; DM_NVN_BARRIER=ab so far):
// ab = on in every second phase (phase 0 with all of them off), ab:<k>[,<k>...]/<n> = on in the phases whose number modulo n is one of the k (four configurations of two switches: one
// ab:1,3/4, the other ab:2,3/4). Both configurations then run in the same process, scene and thermal state, which separate runs on a phone cannot give. A switch reads its mode once
// (sw_mode) and asks sw_on at each use; one that must stay the same over a pass latches it when the pass begins
static _Atomic long g_ab_phase; static long g_ab_len = -1;
static long ab_len(void) { if (g_ab_len < 0) { const char *e = getenv("DM_AB"); g_ab_len = e ? atol(e) : 0; if (g_ab_len < 0) g_ab_len = 0; if (g_ab_len) MLOG("DM_AB: switches set to ab alternate every %ld frames (phase 0 with all of them off)", g_ab_len); } return g_ab_len; }
enum { SW_MAX = 8 }; static const char *g_sw_name[SW_MAX]; static int g_sw_mode[SW_MAX], g_sw_n;
static inline int sw_on_at(int m, long ph) { if (m < 2) return m; int n = (m - 2) & 15, mask = (m - 2) >> 4; return mask >> (ph % n) & 1; }
// The mode of switch <name>: 0 off, 1 on, 2 + n + 16 * mask = on in the phases whose number modulo n is in mask; ab without DM_AB is off
static int sw_mode(const char *name, int dflt) {
    const char *e = getenv(name); int m = dflt, mask = 2, n = 2;
    if (e && !strncmp(e, "ab", 2)) {
        if (e[2] == ':') { const char *sl = strchr(e, '/'); int nn = sl ? atoi(sl + 1) : 0, mk = 0;
            for (const char *q = e + 3; sl && q < sl; ) { int k = atoi(q); if (k >= 0 && k < 15) mk |= 1 << k; while (q < sl && *q != ',') q++; if (q < sl) q++; }
            if (nn >= 2 && nn <= 15 && mk && mk < (1 << nn)) { mask = mk; n = nn; } }
        m = ab_len() ? 2 + n + 16 * mask : 0;
        if (!ab_len()) MLOG("[RED] %s=%s needs DM_AB=<frames>: the switch is off", name, e); }
    else if (e) m = atoi(e) ? 1 : 0;
    if (m >= 2) MLOG("%s: on in the DM_AB phases whose number modulo %d is in the set %#x", name, n, mask);
    if (m >= 2 && g_sw_n < SW_MAX) { g_sw_name[g_sw_n] = name; g_sw_mode[g_sw_n++] = m; }   // the [ab] lines name the switches that alternate: a table of every switch read filled up before the later ones
    return m;
}
static inline int sw_on(int m) { return sw_on_at(m, atomic_load_explicit(&g_ab_phase, memory_order_relaxed)); }
// For a switch of the host outside the graphics layer (hle_thread.c DM_YIELD_PRI): read once before the game's threads run, asked from any thread (the phase is atomic)
int mtl_sw_mode(const char *name, int dflt) { return sw_mode(name, dflt); }
int mtl_sw_on(int mode) { return sw_on(mode); }
// Each phase is reported once its frames' GPU times have arrived (8 frames late) as an [ab] line: the switches on in it, GPU time and whole frame time (p50 / p90 / mean over the phase
// without its first quarter, while the GPU clock and the frame step settle), and attachment traffic and render passes per frame (the bandwidth ledger)
enum { AB_MAXF = 4096 };
static float g_ab_gpu[AB_MAXF], g_ab_fr[AB_MAXF]; static int g_ab_nf; static long g_ab_ph = -1; static uint64_t g_ab_bw0[2], g_ab_pass0, g_ab_f0;
static uint64_t g_ab_bw1[2], g_ab_pass1, g_ab_f1;   // the counters at the switch to the current phase (taken in ab_frame), copied to *0 when the previous phase is reported
static int flt_cmp(const void *a, const void *b) { float x = *(const float *)a, y = *(const float *)b; return x < y ? -1 : x > y; }
static void ab_frame(uint64_t f) {   // frame f begins (mtl_set_frame): the phase follows the frame number
    long ph = (long)(f / (uint64_t)g_ab_len);
    if (atomic_load(&g_ab_phase) != ph || f % (uint64_t)g_ab_len == 0) { g_ab_bw1[0] = g_bw_load; g_ab_bw1[1] = g_bw_store; g_ab_pass1 = g_stat_pass; g_ab_f1 = f; }
    atomic_store(&g_ab_phase, ph);
}
static void ab_report(long ph) {
    int n = g_ab_nf, skip = n / 4, m = n - skip; if (m < 10) return;
    float *g = malloc(sizeof(float) * (size_t)m), *fr = malloc(sizeof(float) * (size_t)m); double gs = 0, fs = 0;
    for (int i = 0; i < m; i++) { g[i] = g_ab_gpu[skip + i]; fr[i] = g_ab_fr[skip + i]; gs += g[i]; fs += fr[i]; }
    qsort(g, (size_t)m, sizeof *g, flt_cmp); qsort(fr, (size_t)m, sizeof *fr, flt_cmp);
    double nf = g_ab_f1 > g_ab_f0 ? (double)(g_ab_f1 - g_ab_f0) : 1;
    char on[160] = ""; size_t o = 0;
    for (int i = 0; i < g_sw_n && o < sizeof on; i++) if (g_sw_mode[i] >= 2 && sw_on_at(g_sw_mode[i], ph)) {
        const char *nm = g_sw_name[i]; if (!strncmp(nm, "DM_NVN_", 7)) nm += 7; else if (!strncmp(nm, "DM_", 3)) nm += 3;
        o += (size_t)snprintf(on + o, sizeof on - o, "%s%s", o ? "," : "", nm); }
    MLOG("[ab] phase %ld %s: %d frames, GPU p50 %.2f / p90 %.2f / mean %.2f ms, frame p50 %.2f / p90 %.2f / mean %.2f ms; per frame: attachments load %.0f MB store %.0f MB, passes %.1f",
         ph, o ? on : "base", m, g[m / 2], g[m * 9 / 10], gs / m, fr[m / 2], fr[m * 9 / 10], fs / m,
         (g_ab_bw1[0] - g_ab_bw0[0]) / nf / 1048576.0, (g_ab_bw1[1] - g_ab_bw0[1]) / nf / 1048576.0, (g_ab_pass1 - g_ab_pass0) / nf);
    free(g); free(fr);
}
// Once per frame with that frame's GPU time and whole frame time (hle_nvn.c, 8 frames late); the phase is the one frame f ran in
void mtl_ab_gpu(uint64_t f, double gpu_ms, double frame_ms) {
    if (!ab_len()) return;
    long ph = (long)(f / (uint64_t)g_ab_len);
    if (ph != g_ab_ph) {
        if (g_ab_ph >= 0) ab_report(g_ab_ph);
        g_ab_ph = ph; g_ab_nf = 0;
        memcpy(g_ab_bw0, g_ab_bw1, sizeof g_ab_bw0); g_ab_pass0 = g_ab_pass1; g_ab_f0 = g_ab_f1;
    }
    if (g_ab_nf < AB_MAXF) { g_ab_gpu[g_ab_nf] = (float)gpu_ms; g_ab_fr[g_ab_nf] = (float)frame_ms; g_ab_nf++; }
}

static uint64_t g_sd_dead_bytes, g_sd_n_dead, g_sd_n_all;
static void sd_finish(void);
// Same-target continuation: when the game calls SetRenderTargets again on the same set of targets (with no copy / dispatch / clear in between) the pass is not ended - on TBDR this saves one full write-back + load.
// Basis for equivalence: NVN's Barrier between two passes requires the latter to see all writes of the former. Within one Metal render encoder, later draws' reads and writes of the attachment itself (blend, depth / stencil test)
// are ordered with earlier draws in submission order; but 'sampling' the attachment texture is not covered (reading and writing the same attachment within one pass is undefined). So continuation happens only when later draws do not sample these attachments:
// if during continuation a draw needs to sample them, or a clear arrives, the pass is ended before it, returning to the separate semantics. Copies / dispatches end the render encoder anyway
// Only the synthetic raster draw of geo_draw may open a pass without these
// colors. geo_draw ends that pass before returning to ordinary command replay.
static int g_geo_omit_colors;
// Dual-source blending + MRT (Metal validateWithDevice:5101 forbids Source1 blend factors when >1 color attachment format is set):
// on paths subject to that validation (MTLDevice, PSO_WHOLE, native/geometry mesh pipelines), split to a color-0-only pass (keeping depth/stencil; attachments 1..7 are untouched by Maxwell dual-source blending anyway).
static int g_dual_c0;
// The render area of the open pass (0: its whole attachments). A draw pass on a very large target that loads what it keeps can stop at the far corner of the union of its draws' scissors
// (scanned ahead with op_cursor in rpa_scan): the GPU then does not load and store what lies beyond, which keeps its contents, and draws with disjoint scissors in one pass stay together instead
// of splitting on every move. Splatoon Raiders' 6400x6400 ink map: isolated stamps 0.95 → 0.32 ms, and FloorDungeon's interleaved stamps / occlusion queries stay in one ~19% pass instead of
// splitting ~250 times a frame. Only the draw path opens such a pass, only from targets of 16 M pixels, and only when the union is at most half of it; a draw whose scissor leaves the area
// (e.g. past the scan bound), and anything else that needs the pass (rp_begin), ends it first.
static NSUInteger g_rp_aw, g_rp_ah; static void rt_dims(NSUInteger *tw, NSUInteger *th);
static int rpa_scan(NSUInteger tw, NSUInteger th, NSUInteger *pw, NSUInteger *ph);
static inline int rpa_tri_prim(int prim);
static void rpa_draw_far(NSUInteger tw, NSUInteger th, int has_sc, const p_scissor *sc, int has_vp, const float vp[4], int use_vp, NSUInteger *dw, NSUInteger *dh);
// Clean-clear tracking for private, unaliased, 1-mip, 1-sample 2D depth/stencil textures (submit thread only):
// records when every texel outside [0, dw) x [0, dh) is guaranteed to hold the last cleared value, so a later
// clear+draw pass whose draws stay inside a sub-viewport (e.g. 1920x1080 on a 3840x2160 Switch 2 swapchain)
// can shrink renderTargetWidth/Height bit-identically and skip redundant whole-target clears when dirty == 0.
enum { DS_CC_MAX = 16 };
typedef struct { const void *tex; double dval; uint32_t sval; uint8_t d_ok, s_ok; uint32_t d_dw, d_dh, s_dw, s_dh; } ds_cc_ent;
static ds_cc_ent g_ds_cc[DS_CC_MAX]; static uint32_t g_ds_cc_next; static uint64_t g_ds_cc_seen_gen;
static inline void ds_cc_sync(void) {
    uint64_t g = atomic_load_explicit(&g_ds_cc_rel_gen, memory_order_acquire);
    if (__builtin_expect(g != g_ds_cc_seen_gen, 0)) { memset(g_ds_cc, 0, sizeof g_ds_cc); g_ds_cc_seen_gen = g; }
}
static inline int ds_cc_elig(id<MTLTexture> t) {
    void *base = NULL;
    return t && t.storageMode == MTLStorageModePrivate && !t.parentTexture && !t.buffer && !t.isSparse &&
           t.textureType == MTLTextureType2D && t.sampleCount == 1 && t.mipmapLevelCount == 1 && !ad_owner(t, &base);
}
static ds_cc_ent *ds_cc_find(id<MTLTexture> t, int create) {
    ds_cc_sync();
    if (!t) return NULL;
    const void *p = (__bridge const void *)t;
    for (int i = 0; i < DS_CC_MAX; i++) if (g_ds_cc[i].tex == p) return &g_ds_cc[i];
    if (!create) return NULL;
    for (int i = 0; i < DS_CC_MAX; i++) if (!g_ds_cc[i].tex) { g_ds_cc[i] = (ds_cc_ent){.tex = p}; return &g_ds_cc[i]; }
    ds_cc_ent *e = &g_ds_cc[g_ds_cc_next++ % DS_CC_MAX];
    *e = (ds_cc_ent){.tex = p};
    return e;
}
static void ds_cc_inv(id t0) {
    if (!t0) return;
    ds_cc_sync();
    id<MTLTexture> t = (id<MTLTexture>)t0;
    while (t.parentTexture) t = t.parentTexture;
    const void *p = (__bridge const void *)t;
    for (int i = 0; i < DS_CC_MAX; i++) if (g_ds_cc[i].tex == p) { g_ds_cc[i].d_ok = g_ds_cc[i].s_ok = 0; return; }
}
// Clean-clear tracking for private, unaliased, 1-mip, 1-sample 2D color textures (submit thread only):
// records when every texel in DRAM already equals the last whole-target clear value (zero draws since clear),
// so redundant standalone clear-only passes (e.g. lazy clears on untouched render targets) can be elided.
enum { COL_CC_MAX = 64 };
typedef struct { const void *tex; MTLClearColor cc; uint8_t ok; } col_cc_ent;
static inline int col_cc_eq(MTLClearColor a, MTLClearColor b) {
    uint64_t ab[4], bb[4];
    memcpy(&ab[0], &a.red, 8); memcpy(&ab[1], &a.green, 8); memcpy(&ab[2], &a.blue, 8); memcpy(&ab[3], &a.alpha, 8);
    memcpy(&bb[0], &b.red, 8); memcpy(&bb[1], &b.green, 8); memcpy(&bb[2], &b.blue, 8); memcpy(&bb[3], &b.alpha, 8);
    return ab[0] == bb[0] && ab[1] == bb[1] && ab[2] == bb[2] && ab[3] == bb[3];
}
static col_cc_ent g_col_cc[COL_CC_MAX]; static uint32_t g_col_cc_next; static uint64_t g_col_cc_seen_gen;
static inline void col_cc_sync(void) {
    uint64_t g = atomic_load_explicit(&g_col_cc_rel_gen, memory_order_acquire);
    if (__builtin_expect(g != g_col_cc_seen_gen, 0)) { memset(g_col_cc, 0, sizeof g_col_cc); g_col_cc_seen_gen = g; }
}
static int mtl_fmt_depth(MTLPixelFormat f);
static inline int col_cc_elig(id<MTLTexture> t) {
    return ds_cc_elig(t) && !mtl_fmt_depth(t.pixelFormat);
}
static col_cc_ent *col_cc_find(id<MTLTexture> t, int create) {
    col_cc_sync();
    if (!t) return NULL;
    const void *p = (__bridge const void *)t;
    for (int i = 0; i < COL_CC_MAX; i++) if (g_col_cc[i].tex == p) return &g_col_cc[i];
    if (!create) return NULL;
    for (int i = 0; i < COL_CC_MAX; i++) if (!g_col_cc[i].tex) { g_col_cc[i] = (col_cc_ent){.tex = p}; return &g_col_cc[i]; }
    col_cc_ent *e = &g_col_cc[g_col_cc_next++ % COL_CC_MAX];
    *e = (col_cc_ent){.tex = p};
    return e;
}
static void col_cc_inv(id t0) {
    if (!t0) return;
    col_cc_sync();
    id<MTLTexture> t = (id<MTLTexture>)t0;
    while (t.parentTexture) t = t.parentTexture;
    const void *p = (__bridge const void *)t;
    for (int i = 0; i < COL_CC_MAX; i++) if (g_col_cc[i].tex == p) { g_col_cc[i].ok = 0; return; }
}
static void col_cc_inv_all(void) {
    col_cc_sync();
    for (int i = 0; i < COL_CC_MAX; i++) g_col_cc[i].ok = 0;
}
static int g_rp_whole;   // the pass about to open must cover the whole target (rp_begin)
static uint64_t g_fb_bar;       // cache-invalidating game barriers so far (texture, shader, tiled, unknown)
static uint64_t g_fb_tex_bar;   // texture-cache-invalidating game barriers so far (excludes INVALIDATE_SHADER alone)
static uint64_t g_pass_fb_bar;  // g_fb_bar when the current render pass opened
static uint64_t g_rt_sub_n, g_rt_sub_depth_n;
@class NvProg; @class NvShader;
static int rt_depth_preattach_try(p_set_rt *out_super);
static uint32_t pass_draw_used_mask_shaders(__unsafe_unretained NvShader *vs, __unsafe_unretained NvShader *fs,
                                            const chmask_st *cm, const color_st *col,
                                            const ds_st *ds, const p_depth_bounds *dbnd,
                                            int rast_discard, uint32_t load_mask);
static uint32_t pass_unused_load_mask(uint32_t load_mask);
static const p_draw *g_fd_dw; static const p_draw_idx *g_fd_di; static __unsafe_unretained NvProg *g_fd_pr;
static uint32_t pass_first_draw_cover_mask(MTL4RenderPassDescriptor *pd, uint32_t load_mask);
static uint64_t g_rt_merge_n;   // Cumulative continuation count
// DM_NVN_ENC_LABEL=1: label every render encoder with 'p<index of the render pass within the frame> <width>x<height> <first 8 digits of the first draw's fragment key> d<draw count>'; in Instruments (xctrace Game Performance / Metal System Trace)
// the encoder track and the GPU interval table carry this name directly, and shader_map.tsv maps it back to the shader; off by default (one string allocation per pass)
static int g_el_w, g_el_h, g_el_draws; static char g_el_key[12];
static int enc_label_on(void) { static int v = -1; if (v < 0) { const char *e = getenv("DM_NVN_ENC_LABEL"); v = e && atoi(e); } return v; }
static int g_nbcrt; static void bcrt_flush(void);   // shadows of block-compressed render targets used by the open pass (see bcrt_attach)
// What the GPU writes into a texture whose storage the CPU can read reaches that storage, as on the hardware, where a render pass, a texture clear or a copy into a texture writes the
// texture's storage and a game may read it there or upload it again from there. After each such write, in the same command buffer and so before any fence after it, the GPU stores the
// region it wrote into the storage (gsb_store, the swz kernel in dm/gfx/msl/deswz.metal): from the host texture through a linear area of the frame arena, or for a buffer-to-texture copy
// straight from the copy's source bytes, which are the storage's already (gsb_store_buf: a format the host widens, RGB8, stays exact, and the RGB565 family needs no reordering).
// Two kinds of texture: one the host uploads from its storage (tex_storage_dst: packaged, CPU-written, or registered by tex_flush_upload / tex_dirty_upload and not resolved yet), and a
// GPU texture whose storage could be its content (tex_storage_ok). Ocarina of Time's terrain defragmentation moves the normal maps the GPU drew (260x260 RG8, 9 levels, a CPU_CACHED |
// GPU_CACHED pool, never flushed: GPU textures) with memcpy and re-creates them at the new address, where the host found the zeros the storage had kept: crossing stripes on the
// ground. Tears of the Kingdom does the same with its terrain tiles, which a flush made CPU-written (dark, bare meadows); it also draws into four CPU-written targets every frame, and
// streams GPU copies into textures it uploads from their storage. Block-compressed, 3D and linear storage are stored too; depth and multisample textures are not.
// The CPU's page tracking does not see a GPU write: the store is no change to upload, and no CPU write of the host's is needed to put it there. An upload of the texture reads its
// storage in an upload batch, which runs after every command buffer committed before it (its queue barrier) and before the one being encoded (up_flush precedes its commit): while
// that command buffer holds a store into the texture's storage, the texture keeps its host texture, and is uploaded at its next use if the CPU wrote it (gsb_held). The hold is on the
// bytes, not on the texture object: serials over the same storage and description share one NvPkg, and other descriptions over the same bytes (an sRGB twin, a view of an array) have
// packages of their own; an upload through any of them in the batch would read the storage before the store and keep that, as the page tracking does not see the store come in after.
static struct { tex_t t; void *tex; unsigned level, slice, n; int att; } g_rtm[8]; static int g_nrtm;   // n: layers to store from slice on; att: the colour slot
static int tex_storage_dst(const tex_t *t);
static int mtl_fmt_depth(MTLPixelFormat f); static size_t mtl_pf_block_bytes(MTLPixelFormat pf); static int mtl_fmt_block(MTLPixelFormat f);
static id<MTL4ComputeCommandEncoder> dispatch_enc(void); static int rb_copy_shift(const tex_t *t, id<MTLTexture> mt);
static int rb_swap_gpu(uint64_t src, size_t row, size_t img, uint64_t dst, size_t drow, size_t dimg, size_t wb, size_t rows, size_t nz, int shift);
static uint64_t g_gsb_stores, g_gsb_bytes;
void mtl_gsb_stats(uint64_t *n, uint64_t *bytes) { *n = g_gsb_stores; *bytes = g_gsb_bytes; }   // hle_nvn.c's power line
// Whether what the GPU writes into the texture belongs in its storage.
// Packaged / CPU-written textures (tex_storage_dst) always mirror GPU writes back so later CPU re-uploads keep them; un-uploaded GPU textures mirror only in CPU_CACHED pools
// (which games may read back with memcpy, e.g. Ocarina of Time terrain defragmentation), not in write-combined CPU_UNCACHED pools where GPU-only texture heaps and megatexture
// caches would otherwise fault gigabytes of unused guest RAM and burn tens of GB/s of GPU swizzle bandwidth (Indiana Jones: 1,520 MB heap + 64 MB per-frame virtual-texture caches).
static int gsb_target(const tex_t *t) {
    if (!t || !t->mem || !t->pool || t->d.samples > 1 || t->d.target == NVN_TEXTURE_TARGET_BUFFER || t->d.target == NVN_TEXTURE_TARGET_1D_ARRAY) return 0;
    if (tex_storage_dst(t)) return 1;
    if (t->pool->flags & NVN_MEMORY_POOL_FLAGS_CPU_UNCACHED) return 0;
    return tex_storage_ok(t, !fmt_compressed(t->d.format)) && !tex_cpu_written(t);
}
// Whether the host texture holds the storage's bytes (not a format the host widens, a depth or multisample texture, or an uncompressed stand-in of a block-compressed format)
static int gsb_host_ok(const tex_t *t, id<MTLTexture> mt) {
    int bw, bh, bpb = nvn_fmt_bpb(t->d.format, &bw, &bh);
    return mt && bpb && mt.sampleCount == 1 && !mtl_fmt_depth(mt.pixelFormat) && mt.pixelFormat != MTLPixelFormatStencil8 && mtl_pf_block_bytes(mt.pixelFormat) == (size_t)bpb
           && !fmt_compressed(t->d.format) == !mtl_fmt_block(mt.pixelFormat) && mt.width == t->d.width && (mt.textureType != MTLTextureType3D || mt.depth == t->d.depth);
}
// Storage stored into in the command buffer being encoded, [lo, hi) (g_cbgen counts the main command buffers committed). Kept as sorted, merged disjoint ranges in a growable array:
// a fixed cap that fell back to holding all storage suppressed CPU re-uploads of unrelated textures, so copies out of them stored stale bytes into their destinations (The Adventures of Elliot)
static uint64_t g_gsbh_gen; static struct { uint64_t lo, hi; } *g_gsbh; static int g_gsbh_n, g_gsbh_cap;
static void gsb_hold(const void *mem, uint64_t size) {
    if (!size) return;
    uint64_t lo = (uint64_t)(uintptr_t)mem, hi = size > UINT64_MAX - lo ? UINT64_MAX : lo + size;
    if (g_gsbh_gen != g_cbgen + 1) { g_gsbh_gen = g_cbgen + 1; g_gsbh_n = 0; }
    int l = 0, r = g_gsbh_n;
    while (l < r) { int m = l + (r - l) / 2; if (g_gsbh[m].hi < lo) l = m + 1; else r = m; }
    int e = l;
    while (e < g_gsbh_n && g_gsbh[e].lo <= hi) {
        if (g_gsbh[e].lo < lo) lo = g_gsbh[e].lo;
        if (g_gsbh[e].hi > hi) hi = g_gsbh[e].hi;
        e++;
    }
    if (e > l) {
        g_gsbh[l].lo = lo; g_gsbh[l].hi = hi;
        if (e > l + 1) { if (e < g_gsbh_n) memmove(&g_gsbh[l + 1], &g_gsbh[e], (size_t)(g_gsbh_n - e) * sizeof *g_gsbh); g_gsbh_n -= e - (l + 1); }
        return;
    }
    if (g_gsbh_n == g_gsbh_cap) { g_gsbh_cap = g_gsbh_cap ? 2 * g_gsbh_cap : 64; g_gsbh = realloc_or_die(g_gsbh, (size_t)g_gsbh_cap * sizeof *g_gsbh, "gsb_hold"); }
    if (l < g_gsbh_n) memmove(&g_gsbh[l + 1], &g_gsbh[l], (size_t)(g_gsbh_n - l) * sizeof *g_gsbh);
    g_gsbh[l].lo = lo; g_gsbh[l].hi = hi; g_gsbh_n++;
}
static int gsb_held(const void *mem, uint64_t size) {
    if (!size || g_gsbh_gen != g_cbgen + 1 || !g_gsbh_n) return 0;
    uint64_t lo = (uint64_t)(uintptr_t)mem, hi = size > UINT64_MAX - lo ? UINT64_MAX : lo + size;
    if (hi <= g_gsbh[0].lo || lo >= g_gsbh[g_gsbh_n - 1].hi) return 0;
    int l = 0, r = g_gsbh_n;
    while (l < r) { int m = l + (r - l) / 2; if (g_gsbh[m].hi <= lo) l = m + 1; else r = m; }
    return l < g_gsbh_n && g_gsbh[l].lo < hi;
}
// A store's place in the storage: bytes [xb0, xb1) of block rows [by0, by0 + rows) of level `level`, n images from `slice` (layers, or a 3D level's depth planes); tx..th: the region
// in texels, widened to whole blocks within the level (what a copy out of the host texture takes)
typedef struct { uint64_t base, layer_stride; uint32_t xb0, xb1, by0, rows, th, td, gobs_x, blocks_y, d3, z0, lin, bpb, level; int32_t tx, ty, tw, tth; } gsb_geo;
static int gsb_geom(const tex_t *t, unsigned level, unsigned slice, unsigned n, const NVNcopyRegion *r, gsb_geo *g) {
    int bw, bh, bpb = nvn_fmt_bpb(t->d.format, &bw, &bh);
    if (!n || !bpb || level >= (t->d.levels ? t->d.levels : 1)) return -1;
    memset(g, 0, sizeof *g); g->bpb = (uint32_t)bpb; g->level = level;
    int32_t lw = (int32_t)MAX(t->d.width >> level, 1u), lh = (int32_t)MAX(t->d.height >> level, 1u);
    int32_t x0 = 0, y0 = 0, x1 = lw, y1 = lh;
    if (r) { x0 = MAX(r->xoffset, 0); y0 = MAX(r->yoffset, 0); x1 = MIN(r->xoffset + r->width, lw); y1 = MIN(r->yoffset + r->height, lh); }
    if (x1 <= x0 || y1 <= y0) return -1;
    uint32_t bx0 = (uint32_t)(x0 / bw), by0 = (uint32_t)(y0 / bh), bx1 = (uint32_t)((x1 + bw - 1) / bw), by1 = (uint32_t)((y1 + bh - 1) / bh);
    g->tx = (int32_t)bx0 * bw; g->ty = (int32_t)by0 * bh; g->tw = MIN((int32_t)bx1 * bw, lw) - g->tx; g->tth = MIN((int32_t)by1 * bh, lh) - g->ty;
    g->xb0 = bx0 * (uint32_t)bpb; g->xb1 = bx1 * (uint32_t)bpb; g->by0 = by0; g->rows = by1 - by0;
    nvn_texlayout L; nvn_tex_layout(&t->d, &L);
    if (t->d.flags & NVN_TEXTURE_FLAGS_LINEAR) {   // rows of its stride, one 2D level (as pkg_upload_ reads them)
        if (t->d.target != NVN_TEXTURE_TARGET_2D || level || slice || n != 1 || bw != 1 || bh != 1 || !t->d.height) return -1;
        size_t srow = tex_linear_row(t);
        if (g->xb1 > srow || (size_t)by1 * srow > t->L.size || srow > UINT32_MAX) return -1;
        g->lin = (uint32_t)srow; return 0;
    }
    uint32_t row, rows, slices, gbpb; unsigned th, td;
    g->d3 = t->d.target == NVN_TEXTURE_TARGET_3D;
    if (nvn_deswizzle_geom(&t->d, level, g->d3 ? 0 : slice, &row, &rows, &slices, &g->base, &th, &td, &gbpb) || gbpb != (uint32_t)bpb || g->xb1 > row || by1 > rows) return -1;
    if (g->d3 ? slice + n > slices : (slices != 1 || td || slice + n > L.layers)) return -1;
    g->th = th; g->td = td; g->z0 = g->d3 ? slice : 0; g->layer_stride = L.layer_size;
    g->gobs_x = MAX(nvn_tex_level_gobs(&t->d, level), (row + 63u) >> 6); g->blocks_y = (rows + (8u << th) - 1) >> (3 + th);
    return 0;
}
static void gsb_missed(const tex_t *t, unsigned level, const char *why);
// The swizzle into the storage: src the GPU address of the linear region's first image at column xb0 & ~15 (rows pitch apart, images img apart)
static id<MTLComputePipelineState> gsb_swz_pso(void) {
    static id<MTLComputePipelineState> ps; static int failed;
    if (failed) return nil;
    if (!ps) {
        NSError *e = nil; id<MTLLibrary> lib = host_lib("deswz", &e); id<MTLFunction> fn = [lib newFunctionWithName:@"swz"];
        ps = fn ? dev_cps(fn, &e) : nil;
        if (!ps) { failed = 1; MLOG("[RED] cannot create the GPU swizzle into texture storage: %s (what the GPU writes into textures stays out of their storage)", e.localizedDescription.UTF8String); return nil; }
    }
    return ps;
}
// Exact byte span [lo, hi) relative to t->mem that swz() can write for (g, n).
// For sub-region copies into large textures (e.g. 175 MB Virtual Texture physical pools receiving 64 KB tile updates each frame),
// mapping only [t->mem + lo, t->mem + hi) avoids wiring, dirty-opening, and residency-committing the whole texture on every update.
static void gsb_written_span(const tex_t *t, const gsb_geo *g, unsigned n, uint64_t *lo_out, uint64_t *hi_out) {
    uint64_t lo = 0, hi = t->L.size;
    if (!n || !g->rows || g->xb1 <= g->xb0 || !t->L.size) { *lo_out = 0; *hi_out = t->L.size; return; }
    if (g->lin) {
        lo = g->base + (uint64_t)g->by0 * g->lin + (g->xb0 & ~15u);
        hi = g->base + (uint64_t)(n - 1) * g->layer_stride + (uint64_t)(g->by0 + g->rows - 1) * g->lin + g->xb1;
    } else {
        uint64_t gy0 = g->by0 >> 3, gy1 = (g->by0 + g->rows - 1) >> 3;
        uint64_t bx0 = (g->xb0 & ~15u) >> 6, bx1 = (g->xb1 - 1) >> 6;
        uint64_t block = 512ull << (g->th + g->td);
        if (g->d3) {
            uint64_t z0 = g->z0, z1 = g->z0 + n - 1;
            lo = g->base + (z0 >> g->td) * g->gobs_x * g->blocks_y * block + ((gy0 >> g->th) * g->gobs_x + bx0) * block;
            hi = g->base + (z1 >> g->td) * g->gobs_x * g->blocks_y * block + ((gy1 >> g->th) * g->gobs_x + bx1 + 1) * block;
        } else {
            lo = g->base + ((gy0 >> g->th) * g->gobs_x + bx0) * block;
            hi = g->base + (uint64_t)(n - 1) * g->layer_stride + ((gy1 >> g->th) * g->gobs_x + bx1 + 1) * block;
        }
    }
    if (hi > t->L.size) hi = t->L.size;
    if (lo >= hi) { lo = 0; hi = t->L.size; }
    *lo_out = lo; *hi_out = hi;
}
static void gsb_swz_emit(id<MTL4ComputeCommandEncoder> *ce, id<MTLComputePipelineState> ps, const tex_t *t, const gsb_geo *g, unsigned n, uint64_t src, uint64_t src_off, size_t pitch, size_t img, uint64_t pg, uint64_t dst_off, uint64_t pt, uint64_t pt_lo, id<MTLBuffer> eb, uint64_t e0n, uint64_t e1s, uint64_t e1n) {
    uint64_t va = (uint64_t)(uintptr_t)t->mem;
    id<MTLBuffer> qb; size_t qo = arena_alloc(160, &qb);
    struct { uint64_t src_off, dst_off, base, pitch, img, layer_stride, e0n, e1s, e1n, pt, va, pt_pg; uint32_t x0, x1, y0, rows, th, gobs_x, gob2, td, z0, blocks_y, d3, lin; } *p = (void *)((uint8_t *)qb.contents + qo);
    _Static_assert(sizeof *p <= 160, "the swz parameters fit their arena slot");
    *p = (typeof(*p)){src_off, dst_off, g->base, pitch, img, g->layer_stride, e0n, e1s, e1n, pt, va, (va + pt_lo) >> 12, g->xb0, g->xb1, g->by0, g->rows, g->th, g->gobs_x, (uint32_t)nvn_gob_order(&t->d), g->td, g->z0, g->blocks_y, g->d3, g->lin};
    id<MTL4ComputeCommandEncoder> e = *ce;
    if (!e) { e = dispatch_enc(); enc_c_pso(e, ps); *ce = e; }
    enc_c_args(e, src, 0); enc_c_args(e, pg, 1); enc_c_args(e, qb.gpuAddress + qo, 2); enc_c_args(e, eb ? eb.gpuAddress : pg, 3);
    uint32_t nx = (g->xb1 - (g->xb0 & ~15u) + 15) / 16;
    enc_c_dispatch(e, MTLSizeMake((nx + 31) / 32, g->rows, n), MTLSizeMake(32, 1, 1));
}
// Encode one swizzle dispatch into an already-open compute encoder (*ce, opened via dispatch_enc on first use so a batch shares one barrier and one PSO bind).
static void gsb_swz_one(id<MTL4ComputeCommandEncoder> *ce, id<MTLComputePipelineState> ps, const tex_t *t, const gsb_geo *g, unsigned n, uint64_t src, size_t pitch, size_t img, int already_noted) {
    if (!ps) return;
    void *pb; uint64_t po, pg = 0, dst_off = 0, pt = 0, va = (uint64_t)(uintptr_t)t->mem, lo = 0, hi = 0;
    int sparse = t->pool && nvn_sparse_pool(t->pool);
    __unsafe_unretained id o = tex_get(t->serial); NvPkg *pk = [o isKindOfClass:[NvPkg class]] ? o : nil;
    uint64_t e0n, e1s, e1n; id<MTLBuffer> eb = pkg_edges_gpu(pk, t, &e0n, &e1s, &e1n);
    if (sparse) {   // the physical memory mapped behind the pages the store reaches, a table of their GPU addresses in the arena (sp_pages_gpu): the images' spans of the level
        unsigned level = g->level;
        uint64_t span = (level + 1 < (t->d.levels ? t->d.levels : 1u) ? nvn_tex_level_offset(&t->d, level + 1) : t->L.layer_size) - nvn_tex_level_offset(&t->d, level);
        lo = g->base; hi = MIN(g->base + (g->d3 ? 0 : (uint64_t)(n - 1) * g->layer_stride) + span, t->L.size);
        if ((va & 15) || hi <= lo) { gsb_missed(t, level, "a sparse texture's storage the store cannot address"); return; }
        uint64_t np = sp_pages_n(va + lo, hi - lo); id<MTLBuffer> tb; size_t to = arena_alloc((size_t)np * 8, &tb);
        if (!sp_pages_gpu(t->pool, va + lo, hi - lo, (uint64_t *)((uint8_t *)tb.contents + to), 1)) return;
        pt = tb.gpuAddress + to; pg = pt;
        if (!already_noted) { g_wr_epoch++; g_mdx_epoch++; sbw_note(va, t->L.size, SBW_GPU); }
        gsb_swz_emit(ce, ps, t, g, n, src, 0, pitch, img, pg, dst_off, pt, lo, eb, e0n, e1s, e1n);
    } else {
        uint64_t slo = 0, shi = t->L.size;
        if (t->L.size > (256u << 10)) gsb_written_span(t, g, n, &slo, &shi);
        // A 2D block-linear sub-region crossing a GOB-block-row boundary in an unwired large texture has an untouched horizontal gap of up to a full block-row (~6.8 MB on 13328px VT pools)
        // between its bands. Split per block-row so gsb_temp_dst wires and opens only the tight written slice (~140 KB per band) instead of hashing and wiring megabytes of gap pages.
        uint64_t b0 = 0, b1 = 0, bx0 = 0, bx1 = 0;
        if (!g->lin && !g->d3 && n == 1 && g->rows && g->xb1 > g->xb0 && t->L.size > (256u << 10)) {
            b0 = (g->by0 >> 3) >> g->th; b1 = ((g->by0 + g->rows - 1) >> 3) >> g->th;
            bx0 = (g->xb0 & ~15u) >> 6; bx1 = (g->xb1 - 1) >> 6;
        }
        if (b1 > b0 && (b1 - b0) <= 8 && (bx1 - bx0 + 1) < g->gobs_x && gsb_is_temp(va, slo, shi)) {
            if (!already_noted) { g_wr_epoch++; g_mdx_epoch++; sbw_note(va, t->L.size, SBW_GPU); }
            int emitted = 0;
            for (uint64_t b = b0; b <= b1; b++) {
                uint32_t band_y_lo = (uint32_t)(b << (3 + g->th));
                uint32_t band_y_hi = (uint32_t)((b + 1) << (3 + g->th));
                uint32_t y_lo = MAX(g->by0, band_y_lo), y_hi = MIN(g->by0 + g->rows, band_y_hi);
                if (y_hi <= y_lo) continue;
                gsb_geo bg = *g; bg.by0 = y_lo; bg.rows = y_hi - y_lo;
                uint64_t blo = 0, bhi = t->L.size, bpg = 0, bdoff = 0;
                gsb_written_span(t, &bg, 1, &blo, &bhi);
                if (!gsb_temp_dst(va, blo, bhi, &bpg, &bdoff) && !mtl_gpu_addr(va, t->L.size, &pb, &po, &bpg)) continue;
                gsb_swz_emit(ce, ps, t, &bg, 1, src, (uint64_t)(y_lo - g->by0) * pitch, pitch, img, bpg, bdoff, 0, 0, eb, e0n, e1s, e1n);
                emitted = 1;
            }
            if (!emitted) return;
        } else {
            if (gsb_temp_dst(va, slo, shi, &pg, &dst_off)) {
            } else if (!mtl_gpu_addr(va, t->L.size, &pb, &po, &pg)) return;
            if (!already_noted) { g_wr_epoch++; g_mdx_epoch++; sbw_note(va, t->L.size, SBW_GPU); }
            gsb_swz_emit(ce, ps, t, g, n, src, 0, pitch, img, pg, dst_off, 0, 0, eb, e0n, e1s, e1n);
        }
    }
    if (!already_noted) gsb_hold(t->mem, t->L.size);
    if (pk) pk->stored++;
    g_gsb_bytes += (uint64_t)(g->xb1 - g->xb0) * g->rows * n;
    if (g_gsb_stores++ < 4) MLOG("texture in storage the CPU can read ser=%llu %ux%ux%u format %#x: what the GPU wrote is written into its storage on the GPU (bytes %u-%u of %u rows from %u, %u images)",
                                 (unsigned long long)t->serial, t->d.width, t->d.height, t->d.depth, t->d.format, g->xb0, g->xb1, g->rows, g->by0, n);
}
static void gsb_swz(const tex_t *t, const gsb_geo *g, unsigned n, uint64_t src, size_t pitch, size_t img) {
    id<MTL4ComputeCommandEncoder> ce = nil;
    gsb_swz_one(&ce, gsb_swz_pso(), t, g, n, src, pitch, img, 0);
}
static void gsb_missed(const tex_t *t, unsigned level, const char *why) {   // a write the storage of a texture uploaded from it does not get: its next upload drops it
    static int n; if (tex_storage_dst(t) && n++ < 8) MLOG("[RED] GPU write into ser=%llu %ux%ux%u format %#x target %d level %u not written into its storage (%s): the next upload from there drops it",
                                                         (unsigned long long)t->serial, t->d.width, t->d.height, t->d.depth, t->d.format, t->d.target, level, why);
}
// GPU-only staging buffer reused across gsb_store and batched rt_mirror_drain (blit() and dispatch_enc() serialize every use); avoids exhausting the shared per-frame arena on repeated array-alias writes
static id<MTLBuffer> g_gsb_st;
static int gsb_st_ensure(size_t need) {
    if (g_gsb_st && g_gsb_st.length >= need) return 1;
    if (g_gsb_st) defer_obj_release(g_gsb_st);
    g_gsb_st = [g_dev newBufferWithLength:need options:MTLResourceStorageModePrivate];
    if (!g_gsb_st) return 0;
    res_add(g_gsb_st);
    return 1;
}
// After a GPU write into level `level`, images [slice, slice + n) (layers, or a 3D texture's depth planes), of the texture: its region r (texels; NULL for the whole level) from the host texture mt
static void gsb_store(const tex_t *t, id<MTLTexture> mt, unsigned level, unsigned slice, unsigned n, const NVNcopyRegion *r) {
    if (!n || !mt || !gsb_target(t)) return;
    sub_haz_tex(t, SUB_HAZ_RTMD_TEX);
    if (!gsb_host_ok(t, mt) || level >= mt.mipmapLevelCount) { gsb_missed(t, level, "the host texture does not hold its bytes"); return; }
    gsb_geo g; if (gsb_geom(t, level, slice, n, r, &g) || (16 % g.bpb)) { gsb_missed(t, level, "a region or layout the store does not take"); return; }
    if (!g.d3 && slice + n > mt.arrayLength * (mt.textureType == MTLTextureTypeCube || mt.textureType == MTLTextureTypeCubeArray ? 6 : 1)) return;
    uint32_t pad = g.xb0 & 15u;
    size_t pitch = ((size_t)(g.xb1 - (g.xb0 & ~15u)) + 15) & ~(size_t)15, img = pitch * g.rows, need = img * n;
    if (!gsb_st_ensure(need)) { gsb_missed(t, level, "no staging buffer"); return; }
    id<MTL4ComputeCommandEncoder> e = blit();
    for (unsigned z = 0; z < n; z++)
        enc_b_copy_texture_buffer(e, mt, g.d3 ? 0 : slice + z, level, MTLOriginMake((NSUInteger)g.tx, (NSUInteger)g.ty, g.d3 ? slice + z : 0), MTLSizeMake((NSUInteger)g.tw, (NSUInteger)g.tth, 1),
                                  g_gsb_st, z * img + pad, pitch, img);
    int shift = rb_copy_shift(t, mt);   // into the guest's order
    if (shift && !rb_swap_gpu(g_gsb_st.gpuAddress + pad, pitch, img, g_gsb_st.gpuAddress + pad, pitch, img, (size_t)(g.xb1 - g.xb0), g.rows, n, shift)) return;
    gsb_swz(t, &g, n, g_gsb_st.gpuAddress, pitch, img);
}
// After a buffer-to-texture copy into it: the region from the copy's source, at GPU address src (its first texel; rows row apart, images img apart), which holds the storage's bytes
static void gsb_store_buf(const tex_t *t, unsigned level, unsigned slice, unsigned n, const NVNcopyRegion *r, uint64_t src, size_t row, size_t img) {
    int bw, bh;
    if (!n || !gsb_target(t) || !nvn_fmt_bpb(t->d.format, &bw, &bh) || bw <= 0 || bh <= 0) return;
    sub_haz_tex(t, SUB_HAZ_RTMD_TEX);
    gsb_geo g;
    if (r->xoffset < 0 || r->yoffset < 0 || r->xoffset % bw || r->yoffset % bh || gsb_geom(t, level, slice, n, r, &g)
        || (uint32_t)((r->width + bw - 1) / bw) * g.bpb != g.xb1 - g.xb0 || (uint32_t)((r->height + bh - 1) / bh) != g.rows) { gsb_missed(t, level, "a region or layout the store does not take"); return; }
    gsb_swz(t, &g, n, src - (g.xb0 & 15u), row, img);
}
// slice: the attachment's first slice, or of a 3D texture its depth plane (gsb_store stores a 3D texture's planes from there on)
static void rt_mirror_add(const tex_t *t, id<MTLTexture> mt, NSUInteger level, NSUInteger slice, int att) {
    if (!mt || !gsb_target(t)) return;
    if (!gsb_host_ok(t, mt)) { gsb_missed(t, (unsigned)level, "a render target that does not hold its bytes"); return; }
    for (int i = 0; i < g_nrtm; i++) if (g_rtm[i].t.serial == t->serial && g_rtm[i].level == level && g_rtm[i].slice == slice) return;
    if (g_nrtm == (int)(sizeof g_rtm / sizeof g_rtm[0])) { RED_ONCE(131, "more than %d render targets in storage the CPU can read in one pass: the rest are not stored into it", g_nrtm); return; }
    g_rtm[g_nrtm++] = (typeof(g_rtm[0])){*t, (void *)CFBridgingRetain(mt), (unsigned)level, (unsigned)slice, 1, att};
}
// Once the pass's layers are known: a layered or slice-merged pass (renderTargetArrayLength) draws into that many layers of each attachment from its attached slice on, while a standalone clear on the same slot can cover more layers; store the wider count
static int bcrt_is(id<MTLTexture> t);
static void rt_mirror_layers(MTL4RenderPassDescriptor *pd) {
    for (int i = 0; i < g_nrtm; i++) { MTLRenderPassColorAttachmentDescriptor *c = pd.colorAttachments[g_rtm[i].att];
        if (bcrt_is(c.texture)) continue;   // a bcrt shadow is always 1 slice/plane; keep the real target's slice/depthPlane from rp_begin_ex_
        g_rtm[i].slice = (unsigned)color_layer(c);
        g_rtm[i].n = MAX(g_rtm[i].n, (unsigned)pd.renderTargetArrayLength);
    }
}
// Deferred render-target storage mirrors within the current command buffer: consecutive passes into CPU-visible render targets coalesce repeated writes to the same subresource and
// share a single compute/copy encoder when drained (at segment/submission end or before any reader/alias of their backing memory), instead of opening and closing a compute encoder after
// every pass. Sparse virtual textures stay immediate so range checks only need ordinary backing spans.
enum { RTMD_MAX = 256, RTMD_STAGING_CAP = 8u << 20 };
typedef struct { tex_t t; void *tex; unsigned level, slice, n; uint64_t lo, hi; } rtmd_ent;
typedef struct { gsb_geo g; size_t pitch, img, need; int shift, ok; } rtmd_plan;
static rtmd_ent g_rtmd[RTMD_MAX];
static uint64_t g_rtmd_env_lo = UINT64_MAX, g_rtmd_env_hi = 0;
static int rtmd_hits_range(uint64_t lo, uint64_t hi) {
    if (!g_nrtmd || hi <= lo) return 0;
    if (nvn_sparse_alias(lo, hi)) {
        for (int i = 0; i < g_nrtmd; i++) if (nvn_sparse_read_alias(g_rtmd[i].lo, g_rtmd[i].hi)) return 1;
    }
    if (lo >= g_rtmd_env_hi || hi <= g_rtmd_env_lo) return 0;
    for (int i = 0; i < g_nrtmd; i++) if (lo < g_rtmd[i].hi && g_rtmd[i].lo < hi) return 1;
    return 0;
}
static int rtmd_overlaps_tex(const tex_t *t) {
    if (!g_nrtmd || !t) return 0;
    for (int i = 0; i < g_nrtmd; i++) if (g_rtmd[i].t.serial == t->serial || tex_storage_overlap(&g_rtmd[i].t, t)) return 1;
    return 0;
}
static int rtmd_overlaps_alias(const tex_t *t) {
    if (!g_nrtmd || !t) return 0;
    for (int i = 0; i < g_nrtmd; i++) if (g_rtmd[i].t.serial != t->serial && tex_storage_overlap(&g_rtmd[i].t, t)) return 1;
    return 0;
}
// Drain all deferred render-target writebacks in staging-capped batches: 1 copy phase -> 1 blit_barrier() -> 1 shared swz compute phase (0 inter-copy / inter-dispatch barriers).
// Disjointness of every entry's written bytes in dst and edge snapshots is guaranteed by rt_mirror_defer (different serials have disjoint storage; same serials have distinct levels or disjoint slice runs).
static void rt_mirror_drain(void) {
    if (!g_nrtmd || g_rtmd_flushing) return;
    if (g_enc) rp_end();
    int n = g_nrtmd;
    if (!n) return;
    // Submit-thread-only and guarded against re-entry by g_rtmd_flushing; keep the ~77 KB scratch tables off the thread stack.
    static rtmd_ent tmp[RTMD_MAX];
    memcpy(tmp, g_rtmd, (size_t)n * sizeof tmp[0]);
    g_nrtmd = 0; g_rtmd_env_lo = UINT64_MAX; g_rtmd_env_hi = 0;
    g_rtmd_flushing = 1;
    static rtmd_plan plan[RTMD_MAX];
    static int valid[RTMD_MAX];
    int nv = 0;
    for (int i = 0; i < n; i++) {
        rtmd_plan p = {0};
        id<MTLTexture> mt = (__bridge id<MTLTexture>)tmp[i].tex;
        if (tmp[i].n && mt && gsb_target(&tmp[i].t)) {
            if (!gsb_host_ok(&tmp[i].t, mt) || tmp[i].level >= mt.mipmapLevelCount) {
                gsb_missed(&tmp[i].t, tmp[i].level, "the host texture does not hold its bytes");
            } else if (gsb_geom(&tmp[i].t, tmp[i].level, tmp[i].slice, tmp[i].n, NULL, &p.g) || (16 % p.g.bpb)) {
                gsb_missed(&tmp[i].t, tmp[i].level, "a region or layout the store does not take");
            } else if (p.g.d3 || tmp[i].slice + tmp[i].n <= mt.arrayLength * (mt.textureType == MTLTextureTypeCube || mt.textureType == MTLTextureTypeCubeArray ? 6 : 1)) {
                p.pitch = ((size_t)(p.g.xb1 - (p.g.xb0 & ~15u)) + 15) & ~(size_t)15;
                p.img = p.pitch * p.g.rows; p.need = p.img * tmp[i].n;
                p.shift = rb_copy_shift(&tmp[i].t, mt);
                p.ok = 1;
                valid[nv++] = i;
            }
        }
        plan[i] = p;
    }
    id<MTLComputePipelineState> ps = nv ? gsb_swz_pso() : nil;
    for (int s = 0; s < nv; ) {
        static size_t offs[RTMD_MAX];
        size_t total = 0;
        int e = s;
        while (e < nv) {
            size_t padded = (plan[valid[e]].need + 255u) & ~(size_t)255u;
            if (e > s && total + padded > RTMD_STAGING_CAP) break;
            offs[e] = total; total += padded; e++;
        }
        if (!total || !gsb_st_ensure(total)) {
            for (int k = s; k < e; k++) gsb_missed(&tmp[valid[k]].t, tmp[valid[k]].level, "no staging buffer");
            s = e; continue;
        }
        id<MTL4ComputeCommandEncoder> be = blit();
        for (int k = s; k < e; k++) {
            int i = valid[k];
            id<MTLTexture> mt = (__bridge id<MTLTexture>)tmp[i].tex;
            const gsb_geo *g = &plan[i].g;
            uint32_t pad = g->xb0 & 15u;
            for (unsigned z = 0; z < tmp[i].n; z++)
                enc_b_copy_texture_buffer(be, mt, g->d3 ? 0 : tmp[i].slice + z, tmp[i].level,
                                          MTLOriginMake((NSUInteger)g->tx, (NSUInteger)g->ty, g->d3 ? tmp[i].slice + z : 0),
                                          MTLSizeMake((NSUInteger)g->tw, (NSUInteger)g->tth, 1),
                                          g_gsb_st, offs[k] + (size_t)z * plan[i].img + pad, plan[i].pitch, plan[i].img);
        }
        for (int k = s; k < e; k++) {
            int i = valid[k];
            if (!plan[i].shift) continue;
            const gsb_geo *g = &plan[i].g;
            uint32_t pad = g->xb0 & 15u;
            if (!rb_swap_gpu(g_gsb_st.gpuAddress + offs[k] + pad, plan[i].pitch, plan[i].img,
                             g_gsb_st.gpuAddress + offs[k] + pad, plan[i].pitch, plan[i].img,
                             (size_t)(g->xb1 - g->xb0), g->rows, tmp[i].n, plan[i].shift)) plan[i].ok = 0;
        }
        id<MTL4ComputeCommandEncoder> ce = nil;
        for (int k = s; k < e; k++) {
            int i = valid[k];
            if (plan[i].ok) gsb_swz_one(&ce, ps, &tmp[i].t, &plan[i].g, tmp[i].n, g_gsb_st.gpuAddress + offs[k], plan[i].pitch, plan[i].img, 1);
        }
        s = e;
    }
    for (int i = 0; i < n; i++) CFBridgingRelease(tmp[i].tex);
    enc_close_blit();
    g_rtmd_flushing = 0;
}
// After the pass has ended, defer every non-sparse layer it drew into g_rtmd (coalescing contiguous/overlapping slices of one (serial, tex, level) across attachments and passes);
// flush sparse or colliding aliases immediately in order.
// Callers of rp_end rely on no encoder being left open (with g_blit left open, Tears of the Kingdom stopped presenting on loading its opening at frame 1983).
static void rt_mirror_defer(void) {
    int n = g_nrtm; g_nrtm = 0;
    int immediate = 0;
    for (int i = 0; i < n; i++) {
        tex_t t = g_rtm[i].t; void *tex = g_rtm[i].tex;
        unsigned lv = g_rtm[i].level, sl = g_rtm[i].slice, cnt = g_rtm[i].n;
        if (!t.mem || !t.L.size || (t.pool && nvn_sparse_pool(t.pool)) || !g_cb) {
            sub_haz_tex(&t, SUB_HAZ_RTMD_TEX);
            id<MTLTexture> mt = CFBridgingRelease(tex);
            gsb_store(&t, mt, lv, sl, cnt, NULL);
            immediate = 1;
            continue;
        }
        uint64_t lo = (uint64_t)(uintptr_t)t.mem, hi = lo + t.L.size;
        gsb_hold(t.mem, t.L.size);
        g_wr_epoch++; g_mdx_epoch++; sbw_note(lo, t.L.size, SBW_GPU);
        int need_drain = 0, covered = 0;
        for (int j = 0; j < g_nrtmd; j++) {
            if (g_rtmd[j].t.serial == t.serial) {
                if (g_rtmd[j].tex != tex) { need_drain = 1; break; }
                if (g_rtmd[j].level == lv && g_rtmd[j].slice <= sl && sl + cnt <= g_rtmd[j].slice + g_rtmd[j].n) { covered = 1; break; }
            } else if (tex_storage_overlap(&g_rtmd[j].t, &t)) { need_drain = 1; break; }
        }
        if (covered) { CFBridgingRelease(tex); continue; }
        if (need_drain) rt_mirror_drain();
        // Coalesce overlapping or contiguous [slice, slice + n) runs of the same (serial, tex, level) into one multi-slice entry (e.g. 6 cubemap faces attached in any order).
        unsigned end = sl + cnt;
        int merged = 1;
        while (merged) {
            merged = 0;
            int w = 0;
            for (int j = 0; j < g_nrtmd; j++) {
                if (g_rtmd[j].t.serial == t.serial && g_rtmd[j].tex == tex && g_rtmd[j].level == lv
                    && g_rtmd[j].slice <= end && sl <= g_rtmd[j].slice + g_rtmd[j].n) {
                    if (g_rtmd[j].slice < sl) sl = g_rtmd[j].slice;
                    if (g_rtmd[j].slice + g_rtmd[j].n > end) end = g_rtmd[j].slice + g_rtmd[j].n;
                    CFBridgingRelease(g_rtmd[j].tex);
                    merged = 1;
                    continue;
                }
                if (w != j) g_rtmd[w] = g_rtmd[j];
                w++;
            }
            g_nrtmd = w;
        }
        cnt = end - sl;
        if (g_nrtmd == RTMD_MAX) rt_mirror_drain();
        g_rtmd[g_nrtmd++] = (rtmd_ent){t, tex, lv, sl, cnt, lo, hi};
        if (lo < g_rtmd_env_lo) g_rtmd_env_lo = lo;
        if (hi > g_rtmd_env_hi) g_rtmd_env_hi = hi;
    }
    if (immediate && g_blit) { enc_b_end(g_blit); g_blit = nil; }
}
static int bcp_on(void); static void bcp_wrote(const tex_t *t, id<MTLTexture> m, unsigned level); static void bcp_wrote_pass(const tex_t *t, id<MTLTexture> m, unsigned level); static void bcp_idx(int id_, const tex_t *t, int add); static void bcp_img_seen_scan(void);
typedef struct { int base, prev_base; } bcp_stage_frame;
static bcp_stage_frame bcp_stage_push(void); static void bcp_stage_commit(void); static void bcp_stage_commit_keep(void); static void bcp_stage_pop(bcp_stage_frame f);
static _Atomic uint64_t g_bcp_pair_gen;   // incremented whenever a compressed↔uncompressed alias pair is added to g_bcp_idx
static int bcp_before(const tex_t *t, id<MTLTexture> m, tex_t *o); static void bcp_after(const tex_t *t, unsigned level, unsigned first, const NVNcopyRegion *r); static void bcp_after_to(const tex_t *t, const tex_t *op, unsigned level, unsigned first, const NVNcopyRegion *r);   // compressed-alias pairs: sides written in this pass or dispatch (bcp_wrote)
@class NvShader, NvProg;
static int g_nua_pend; static uint64_t g_ua_rp_draws, g_ua_rp_bar;
static void ua_reg_idx(int id_, const tex_t *t, int add);
static void ua_before_read(const tex_t *t, id<MTLTexture> mt); static void ua_before_write_only(const tex_t *t, id<MTLTexture> mt);
static void ua_pend_add(const tex_t *t, id<MTLTexture> mt, int from_rt, int cleared, int zero_clear, uint64_t bar);
static void ua_flush(int from_pass);
static void ua_prepare_shader(NvShader *sh, int st); static void ua_prepare_prog(NvProg *pr, unsigned stages);
// Deferred unbind (DM_NVN_UNBIND_DEFER, on by default). An empty binding carries no GPU work: keep the open pass across state records so the next SET_RT can use same-target
// continuation. An op outside unb_keeps ends the pass first. The old attachments and queued mesh draws are finalized before the empty binding takes effect, including when the pass ends
// for a reason other than SET_RT
static int g_unb; static p_set_rt g_unb_rt; static uint64_t g_unb_n;
static int unb_on(void) { static int v = -1; if (v < 0) { const char *e = getenv("DM_NVN_UNBIND_DEFER"); v = !(e && !strcmp(e, "0")); if (!v) MLOG("DM_NVN_UNBIND_DEFER=0: unbinding the targets ends the pass"); } return v; }
static inline void rp_state_reset(void) {
    g_enc = nil;
    g_ad_pd = nil;
    memset(&g_rp, 0, sizeof g_rp);
    g_pass_swrite = g_pass_swst = 0;
}
static void rp_end_at(const char *fn, int line) { if (__builtin_expect(g_side_enc != nil, 0)) side_end(); if (g_enc) { AP_B; geo_mesh_flush_pass(); PD("E %llu pass ends in %s:%d", g_stat_pass, fn, line);
    if (enc_label_on()) { static uint64_t lf = ~0ull, base; uint64_t f = atomic_load(&g_cur_frame); if (f != lf) { lf = f; base = g_stat_pass - 1; }   // Intra-frame serial: the same pass has the same name every frame, so the table can aggregate by name
        [(id)g_enc setLabel:[NSString stringWithFormat:@"p%02llu %dx%d %s d%d", (unsigned long long)(g_stat_pass - base), g_el_w, g_el_h, g_el_key[0] ? g_el_key : "-", g_el_draws]]; }
    sd_finish(); if (g_rp.mode == 1 && !g_rp.clear_relaxed) m4_end(g_enc); else enc_r_end_pass(g_enc); g_gp_bw_l0 = g_bw_load; g_gp_bw_s0 = g_bw_store;   // the profile's per-pass ledger counts from the previous pass end, profiled or not
    rp_state_reset();
    if (g_ndraw_copy) draw_copy_flush();
    ts_after(); if (__builtin_expect(g_ks_pass_natt, 0)) ks_pass_clear();
    if (g_nubd && g_nubd >= ubd_lazy()) ubd_flush();   // the inline updates deferred in this pass, in order (see mtl_sub_update); across passes they wait for the next copy or dispatch (blit_raw)
    if (g_nbcrt) { bcrt_flush(); if (g_blit && !g_nbcp) { enc_b_end(g_blit); g_blit = nil; } }   // blocks drawn into shadows go back into their compressed textures
    if (g_nrtm) rt_mirror_defer();
    if (g_nbcp) { bcp_flush(); enc_close_blit(); }   // sides of compressed-alias pairs the pass wrote go into their other sides, after the shadows' blocks (bcrt_flush); the copy encoder is closed again
    if (g_nua_pend) ua_flush(1);
    AP_E(0);
}
    if (g_unb) { g_unb = 0; g_fb_tiled_bar = 0; R.rt = g_unb_rt; R.has_rt = 1; R.dup_prefer = 0; }   // finalize the old attachments and queued mesh draws before applying deferred targets
}
// The format an attachment is actually attached with: the view's format if the view changes the format and can be attached, otherwise the base texture's. Shared by attaching (attach) and pipeline prediction (pso_predict_rest) so both agree --
// prediction used the base format, so for a pass written through an sRGB view (Mario's last pass) the predicted pipeline had the wrong format and the real one was compiled at the first draw (from d2r-mobile e2a0c9a9b)
// A compressed texture as a render target (The Legend of Zelda: Breath of the Wild a 32x32 RGTC1 (BC4) texture, Tears of the Kingdom a 32x32x32 3D one drawn one depth plane per pass, both written
// through an RGBA16UI view: one pixel = one 8-byte block, i.e. BC4 encoded on the GPU). Metal can neither attach a compressed format as a colour attachment nor create compressed <-> uncompressed views
// (the pipeline descriptor validation aborts the process). A BC texture with an uncompressed view whose pixel size equals the block size is drawn through a shadow (bcrt_attach); any other compressed target
// is left out (a pass with no attachment at all skips its draws), with a red line
static int mtl_fmt_block(MTLPixelFormat f) { return (f >= MTLPixelFormatBC1_RGBA && f <= MTLPixelFormatBC7_RGBAUnorm_sRGB) || (f >= MTLPixelFormatPVRTC_RGB_2BPP && f < MTLPixelFormatGBGR422); }
static int nvn_fmt_bc(uint32_t f) { return f >= 0x41 && f <= 0x50; }   // NVN BC1–7 / BC6H formats (0x41 RGB_DXT1 … 0x50 BC6H unsigned)
static int bc_block_bytes(MTLPixelFormat f) {   // bytes per 4x4 block of a BC format, 0 for other formats
    if (f < MTLPixelFormatBC1_RGBA || f > MTLPixelFormatBC7_RGBAUnorm_sRGB) return 0;
    return f <= MTLPixelFormatBC1_RGBA_sRGB || f == MTLPixelFormatBC4_RUnorm || f == MTLPixelFormatBC4_RSnorm ? 8 : 16;
}
// A depth texture drawn through a colour view of the same pixel size (Luigi's Mansion 3: a D16 texture through an R16 view at boot) is drawn the same way: Metal can neither attach a depth format
// as a colour attachment nor make a colour view of a depth texture, and the pipeline descriptor validation aborts the process. Only formats whose Metal pixel is the NVN pixel qualify (D16 and D32F;
// D24S8 is Depth32Float_Stencil8 here, whose bytes are not the game's)
static int shrt_block(MTLPixelFormat f, int *side) {   // bytes per block of a texture drawn through a shadow, and the block's side in pixels; 0 for any other format
    int bb = bc_block_bytes(f); if (bb) { *side = 4; return bb; }
    *side = 1; return f == MTLPixelFormatDepth16Unorm ? 2 : f == MTLPixelFormatDepth32Float ? 4 : 0;
}
static int mtl_fmt_depth(MTLPixelFormat f) { return f == MTLPixelFormatDepth16Unorm || f == MTLPixelFormatDepth32Float || f == MTLPixelFormatDepth32Float_Stencil8 || f == MTLPixelFormatX32_Stencil8 || f == MTLPixelFormatStencil8; }
// The shadow's format: the view's, when the base is BC (or a depth format, above) and the view is an uncompressed colour format with one block's bytes per pixel
static int bcrt_view(id<MTLTexture> base, const view_t *v, MTLPixelFormat *pf_out) {
    uint32_t pf = 0; uint8_t swz[4]; int bw = 0, bh = 0, side = 0, bb = base ? shrt_block(base.pixelFormat, &side) : 0;
    if (!bb || !v->set_format || !nvn_fmt_to_mtl(v->format, &pf, swz) || !pf || mtl_fmt_block((MTLPixelFormat)pf) || mtl_fmt_depth((MTLPixelFormat)pf)) return 0;
    if (nvn_fmt_bpb(v->format, &bw, &bh) != bb || bw != 1 || bh != 1) return 0;
    *pf_out = (MTLPixelFormat)pf; return 1;
}
// Drawing into a BC texture: the pass draws into an uncompressed shadow of blocks x blocks in the view's format. The level / layer / depth plane's blocks are copied into it through a buffer before the pass
// and back, byte for byte, after it (bcrt_flush, from rp_end). The shadow is an attachment of its own: always loaded and stored, and kept out of the store-elision bookkeeping,
// which keys by the BC texture's serial. Shadows and staging buffers stay resident and are reused per attachment number, format and size, so a pass per depth plane adds no residency churn.
// From PR #11 (digitalhivehub), where Tears of the Kingdom first drew this way
typedef struct { id<MTLTexture> base, shadow; id<MTLBuffer> buf; NSUInteger level, slice, z, w, h, bw, bh, bpb; } bcrt_t;
static bcrt_t g_bcrt[8];
static __strong id<MTLTexture> g_bcrt_sh[8]; static __strong id<MTLBuffer> g_bcrt_buf[8];
static int bcrt_is(id<MTLTexture> t) { for (int i = 0; i < g_nbcrt; i++) if (t && g_bcrt[i].shadow == t) return 1; return 0; }
static void bcrt_flush(void) {
    int n = g_nbcrt; g_nbcrt = 0;
    for (int i = 0; i < n; i++) { bcrt_t e = g_bcrt[i]; g_bcrt[i] = (bcrt_t){0};
        NSUInteger row = e.bw * e.bpb, img = row * e.bh;
        enc_b_copy_texture_buffer(blit(), e.shadow, 0, 0, MTLOriginMake(0, 0, 0), MTLSizeMake(e.bw, e.bh, 1), e.buf, 0, row, img);
        enc_b_copy_buffer_texture(blit(), e.buf, 0, row, img, MTLSizeMake(e.w, e.h, 1), e.base, e.slice, e.level, MTLOriginMake(0, 0, e.z));
    }
}
// a holds the BC texture with its level and layer / plane already set; returns 1 when a now holds the shadow
static int bcrt_attach(MTLRenderPassAttachmentDescriptor *a, id<MTLTexture> base, const view_t *v, int has_v) {
    MTLPixelFormat spf; int k = g_nbcrt; if (k >= 8 || !has_v || !v || !bcrt_view(base, v, &spf)) return 0;
    int is3d = base.textureType == MTLTextureType3D, side = 1;
    NSUInteger bpb = (NSUInteger)shrt_block(base.pixelFormat, &side);
    NSUInteger lv = a.level, sl = is3d ? 0 : a.slice, z = is3d ? a.depthPlane : 0, w = mip_extent(base.width, lv), h = mip_extent(base.height, lv), bw = (w + side - 1) / side, bh = (h + side - 1) / side;
    NSUInteger row = bw * bpb, img = row * bh;
    if (!g_bcrt_sh[k] || g_bcrt_sh[k].pixelFormat != spf || g_bcrt_sh[k].width != bw || g_bcrt_sh[k].height != bh) {
        MTLTextureDescriptor *d = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:spf width:bw height:bh mipmapped:NO];
        d.usage = MTLTextureUsageRenderTarget | MTLTextureUsageShaderRead; d.storageMode = MTLStorageModePrivate;
        id<MTLTexture> sh = [g_dev newTextureWithDescriptor:d]; id<MTLBuffer> buf = [g_dev newBufferWithLength:img options:MTLResourceStorageModePrivate];
        if (!sh || !buf) { RED_ONCE(74, "render target in a compressed or depth texture: cannot create its %lux%lu-block shadow (Metal format %lu)", (unsigned long)bw, (unsigned long)bh, (unsigned long)spf); return 0; }
        if (g_bcrt_sh[k]) { defer_obj_release(g_bcrt_sh[k]); defer_obj_release(g_bcrt_buf[k]); }
        res_add(sh); res_add(buf); g_bcrt_sh[k] = sh; g_bcrt_buf[k] = buf;
    }
    id<MTLTexture> sh = g_bcrt_sh[k]; id<MTLBuffer> buf = g_bcrt_buf[k];
    enc_b_copy_texture_buffer(blit(), base, sl, lv, MTLOriginMake(0, 0, z), MTLSizeMake(w, h, 1), buf, 0, row, img);
    enc_b_copy_buffer_texture(blit(), buf, 0, row, img, MTLSizeMake(bw, bh, 1), sh, 0, 0, MTLOriginMake(0, 0, 0));
    if (mtl_fmt_block(base.pixelFormat)) objc_setAssociatedObject(base, &g_bcrt_gpu_key, @YES, OBJC_ASSOCIATION_RETAIN_NONATOMIC);
    g_bcrt[g_nbcrt++] = (bcrt_t){base, sh, buf, lv, sl, z, w, h, bw, bh, bpb};
    a.texture = sh; a.level = 0; a.slice = 0; a.depthPlane = 0;
    static int once[2]; if (!once[side == 1]++) MLOG("render target in a %s texture: view format %#x drawn into a %lux%lu-block shadow (Metal format %lu) and copied back after the pass (first case pass %llu)",
                                       side == 1 ? "depth" : "compressed", v->format, (unsigned long)bw, (unsigned long)bh, (unsigned long)spf, g_stat_pass + 1);
    return 1;
}
static MTLPixelFormat rt_view_fmt(id<MTLTexture> base, const view_t *v, int has_v) {
    MTLPixelFormat spf;
    if (has_v && bcrt_view(base, v, &spf)) return spf;
    if (base && mtl_fmt_block(base.pixelFormat)) {
        RED_ONCE(78, "render target is a compressed-format texture (Metal format %lu %lux%lu layers %lu, view format change %d → NVN %#x): not attached; draws to this attachment are lost", (unsigned long)base.pixelFormat, (unsigned long)base.width, (unsigned long)base.height,
                 (unsigned long)base.arrayLength, has_v ? v->set_format : 0, has_v ? v->format : 0);
        return MTLPixelFormatInvalid;
    }
    if (!base || !has_v || !v->set_format) return base.pixelFormat;
    uint32_t pf = 0; uint8_t swz[4];
    if (!nvn_fmt_to_mtl(v->format, &pf, swz) || !pf || pf == (uint32_t)base.pixelFormat) return base.pixelFormat;
    if (tex_need_pfv(base.pixelFormat, (MTLPixelFormat)pf) && !(base.usage & MTLTextureUsagePixelFormatView)) return base.pixelFormat;
    return (MTLPixelFormat)pf;
}
// The same texture level / layer attached at more than one colour slot: Apple TBDR gives each colour attachment its own tile memory and stores the whole tile back at pass end, so attaching the same
// subresource at two slots in one render pass lets the unwritten slot overwrite the other's writes per 32x32 tile (Breath of the Wild G-buffer c1 = c2, c3 = c4 with write mask 0 on c2 / c4).
// Each duplicate group therefore attaches at most one slot per pass: the earliest slot by default, or whichever sibling a draw actively writes when it writes only an omitted slot (Tomodachi Life binds
// a 256x256 RGBA8 target at c0 and c1 and draws 25+ meshes with mask 0x80 / 0x10 into c1 alone before sampling it and drawing to c0). A red line is printed only when a single draw writes an omitted slot
// simultaneously with its attached sibling (those writes cannot be represented in one pass without a merge).
static int rt_slot_same(const p_set_rt *r, int a, int b) {
    if (!r->color[a] || !r->color[b] || r->color[a]->serial != r->color[b]->serial) return 0;   // compare serials: records hold copies of the texture objects (tex_snap), so the pointers differ
    uint8_t la = r->has_cview[a] && r->cview[a].set_levels ? r->cview[a].base_level : 0;
    uint8_t lb = r->has_cview[b] && r->cview[b].set_levels ? r->cview[b].base_level : 0;
    uint16_t ya = r->has_cview[a] && r->cview[a].set_layers ? r->cview[a].min_layer : 0;
    uint16_t yb = r->has_cview[b] && r->cview[b].set_layers ? r->cview[b].min_layer : 0;
    return la == lb && ya == yb;
}
static int rt_slot_same_fmt(const p_set_rt *r, int a, int b) {
    if (!r->color[a] || !r->color[b]) return 0;
    uint32_t fa = r->has_cview[a] && r->cview[a].set_format ? r->cview[a].format : r->color[a]->d.format;
    uint32_t fb = r->has_cview[b] && r->cview[b].set_format ? r->cview[b].format : r->color[b]->d.format;
    return fa == fb;
}
static int rt_dup_slot(const p_set_rt *r, int i) {
    if (!r->color[i]) return 0;
    for (int j = 0; j < i; j++) if (rt_slot_same(r, j, i)) return 1;
    return 0;
}
// Bitmask of colour slots omitted because another slot in their duplicate group owns the attachment.
// Each group of slots naming the same (serial, level, layer) attaches one owner: the earliest slot in (grp & prefer), or the earliest slot in grp.
static uint8_t rt_dup_omit(const p_set_rt *r, uint8_t prefer) {
    uint8_t omit = 0, seen = 0;
    for (int i = 0; i < r->n && i < 8; i++) {
        if (!r->color[i] || (seen >> i & 1)) continue;
        uint8_t grp = (uint8_t)(1u << i);
        for (int j = i + 1; j < r->n && j < 8; j++) if (rt_slot_same(r, i, j)) grp |= (uint8_t)(1u << j);
        seen |= grp;
        if (grp == (uint8_t)(1u << i)) continue;
        uint8_t pick = (uint8_t)(grp & prefer);
        int owner = pick ? __builtin_ctz(pick) : i;
        omit |= (uint8_t)(grp & ~(1u << owner));
    }
    return omit;
}
static int rt_dup_has(const p_set_rt *r) { return r->n > 1 && rt_dup_omit(r, 0) != 0; }
// Given the current omitted mask cur_omit and the slots want that a draw writes, pick the next omitted mask:
// keep each group's current owner if the draw still writes it (or writes none of its group); switch owner only when the draw writes an omitted sibling without writing the current owner.
static uint8_t rt_dup_next_omit(const p_set_rt *r, uint8_t cur_omit, uint8_t want) {
    if (!(want & cur_omit)) return cur_omit;
    uint8_t prefer = 0, seen = 0;
    for (int i = 0; i < r->n && i < 8; i++) {
        if (!r->color[i] || (seen >> i & 1)) continue;
        uint8_t grp = (uint8_t)(1u << i);
        for (int j = i + 1; j < r->n && j < 8; j++) if (rt_slot_same(r, i, j)) grp |= (uint8_t)(1u << j);
        seen |= grp;
        if (grp == (uint8_t)(1u << i)) continue;
        uint8_t cur_own = (uint8_t)(grp & ~cur_omit);
        if ((want & cur_own) || !(want & grp)) prefer |= cur_own;
        else prefer |= (uint8_t)(1u << __builtin_ctz(want & grp));
    }
    return rt_dup_omit(r, prefer);
}
// Transfer pending colour clears recorded on an omitted duplicate slot to its attached sibling (same subresource and effective format; newer clear_c_bar wins).
static void rt_dup_clear_transfer(uint8_t dup_omit) {
    if (!dup_omit) return;
    for (int k = 0; k < R.rt.n && k < 8; k++) {
        if (!(dup_omit >> k & 1) || !R.clear_c[k]) continue;
        for (int o = 0; o < R.rt.n && o < 8; o++) {
            if ((dup_omit >> o & 1) || !rt_slot_same(&R.rt, k, o)) continue;
            if (!R.clear_c[o] || R.clear_c_bar[k] >= R.clear_c_bar[o]) {
                R.clear_c[o] = 1; R.cc[o] = R.cc[k]; R.clear_c_bar[o] = R.clear_c_bar[k];
            }
            R.clear_c[k] = 0; R.clear_c_bar[k] = 0;
            break;
        }
    }
}
// The layers an attached render target view covers from its attached slice (3D: depth plane) on: the view's target cap and layer count (0: the rest), else every layer the texture has from there
static NSUInteger att_layers(MTLRenderPassAttachmentDescriptor *a, const view_t *v, int has_v) {
    id<MTLTexture> t = a.texture; if (!t) return 1;
    NSUInteger all = t.textureType == MTLTextureType3D ? MAX(t.depth >> a.level, 1u) : t.arrayLength * (t.textureType == MTLTextureTypeCube || t.textureType == MTLTextureTypeCubeArray ? 6 : 1);
    NSUInteger from = t.textureType == MTLTextureType3D ? a.depthPlane : a.slice, n = all > from ? all - from : 1;
    if (has_v) {
        if (v->set_target) {
            if (v->target == NVN_TEXTURE_TARGET_1D || v->target == NVN_TEXTURE_TARGET_2D ||
                v->target == NVN_TEXTURE_TARGET_2D_MULTISAMPLE || v->target == NVN_TEXTURE_TARGET_RECTANGLE) return 1;
            if (v->target == NVN_TEXTURE_TARGET_CUBEMAP) n = MIN(n, 6u);
        }
        if (v->set_layers && v->nlayers) n = MIN(n, (NSUInteger)v->nlayers);
    }
    return MAX(n, 1u);
}
// A colour render target view of another format with the same texel size, on a texture made without the format-view usage (it costs lossless compression, so textures get it only
// when needed): the texture is upgraded to that usage before the pass opens, as a clear or an image of another class does, and the view is attached. Drawing in the base format
// instead was no fallback for a class change: Nintendo Switch Sports Resort packs its NDSR upscaler's input into an RGB9E5 texture through an R32_UI view, with a fragment shader
// (401877446d25d079) whose output is the packed bits as uint. On the RGB9E5Float attachment the pipeline took its float entry, which wrote the bits' float value (red in the millions,
// green and blue 0), and every upscaled picture came out red; Metal refuses the uint entry for that attachment ("output of type uint4 is not compatible")
// What was refused, so that a refusal costs one try, not a texture copy every pass: format pairs Metal made no view for after an upgrade (attach), and serials whose upgrade
// failed or was refused (a placement sparse texture, tex_upgrade). Both stay small: a few format pairs and textures at most in the games seen. Replay thread only
enum { RTV_BAD_N = 32 };
static struct { uint32_t base, view; } g_rtv_bad_pf[RTV_BAD_N]; static int g_rtv_bad_npf;
static uint64_t g_rtv_bad_ser[RTV_BAD_N]; static unsigned g_rtv_bad_nser;   // a ring: the oldest goes first
static int rtv_bad_pair(MTLPixelFormat b, MTLPixelFormat v) {
    for (int i = 0; i < g_rtv_bad_npf; i++) if (g_rtv_bad_pf[i].base == (uint32_t)b && g_rtv_bad_pf[i].view == (uint32_t)v) return 1;
    return 0;
}
static void rtv_note_bad_pair(MTLPixelFormat b, MTLPixelFormat v) { if (!rtv_bad_pair(b, v) && g_rtv_bad_npf < RTV_BAD_N) g_rtv_bad_pf[g_rtv_bad_npf++] = (typeof(*g_rtv_bad_pf)){(uint32_t)b, (uint32_t)v}; }
static int rtv_bad_serial(uint64_t s) { for (unsigned i = 0; i < MIN(g_rtv_bad_nser, (unsigned)RTV_BAD_N); i++) if (g_rtv_bad_ser[i] == s) return 1; return 0; }
// Whether a render-target view needs the format-view usage its texture lacks and an upgrade is worth trying (*want: the view's Metal format): the view keeps the texel size, as Metal
// views must, the texture is single-sample and of a plain colour format (mtl_pf_bytes: no depth, no compressed format), and neither the pair nor the texture was refused before
static int rtv_upgradable(const tex_t *t, id<MTLTexture> base, const view_t *v, MTLPixelFormat *want) {
    uint32_t pf = 0; uint8_t swz[4];
    if (!base || !v->set_format || !nvn_fmt_to_mtl(v->format, &pf, swz) || !pf || !tex_need_pfv(base.pixelFormat, (MTLPixelFormat)pf) || (base.usage & MTLTextureUsagePixelFormatView)) return 0;
    size_t n = mtl_pf_bytes(base.pixelFormat);
    if (!n || n != mtl_pf_bytes((MTLPixelFormat)pf) || base.sampleCount != 1 || rtv_bad_pair(base.pixelFormat, (MTLPixelFormat)pf) || rtv_bad_serial(t->serial)) return 0;
    *want = (MTLPixelFormat)pf; return 1;
}
// Returns the texture to attach
static id<MTLTexture> rt_view_upgrade(const tex_t *t, id<MTLTexture> base, const view_t *v) {
    MTLPixelFormat want;
    if (!rtv_upgradable(t, base, v, &want)) return base;
    id<MTLTexture> u = tex_upgrade_pfv(t, base, want);
    if (!((u.parentTexture ? u.parentTexture : u).usage & MTLTextureUsagePixelFormatView)) g_rtv_bad_ser[g_rtv_bad_nser++ % RTV_BAD_N] = t->serial;   // failed or refused: once
    return u;
}
// Every colour slot of the pass that will be attached through such a view, upgraded before any slot is attached: an upgrade moves every serial sharing the texture's storage to the new
// texture (tex_upgrade), so a slot attached earlier in the loop (another serial over the same storage, or the sRGB / linear view's holder) would keep the retired one. Upgrades copy, so
// this runs before the pass's descriptor and outside any encoder
static void rt_view_upgrade_all(int clear_only, uint8_t dup_omit) {
    for (int i = 0; i < R.rt.n && i < 8; i++) {
        if (!R.rt.color[i] || !R.rt.has_cview[i] || !R.rt.cview[i].set_format || (clear_only == 1 && !R.clear_c[i]) || (g_geo_omit_colors && !R.clear_c[i]) || (g_dual_c0 && i >= 1) || (dup_omit >> i & 1)) continue;
        rt_view_upgrade(R.rt.color[i], tex_mtl_replay(R.rt.color[i]), &R.rt.cview[i]);
    }
}
// The colour format a pass will attach for this slot, for the pipeline prediction: the view's format when attach will upgrade the texture for it, Invalid if non-color-renderable
static MTLPixelFormat rt_view_fmt_predict(const tex_t *t, id<MTLTexture> base, const view_t *v, int has_v) {
    MTLPixelFormat want;
    if (has_v && rtv_upgradable(t, base, v, &want)) return pso_color_valid((uint32_t)want) ? want : MTLPixelFormatInvalid;
    MTLPixelFormat pf = rt_view_fmt(base, v, has_v);
    return pso_color_valid((uint32_t)pf) ? pf : MTLPixelFormatInvalid;
}
static void attach(MTLRenderPassAttachmentDescriptor *a, const tex_t *t, const view_t *v, int has_v, int is_color) {
    id<MTLTexture> base = tex_mtl_replay(t); sparse_gpu_wrote(t); tu_wrote(base); bcp_wrote_pass(t, base, has_v && v->set_levels ? v->base_level : 0);
    // A texture made without render-target use (packaged or CPU-written, uploaded from its storage) drawn into: give it that use, as a clear of one does (clear_tex). Metal's validation
    // stops at such an attachment; without it Tears of the Kingdom drew its terrain normal maps into textures made for reading only
    if (base && !(base.usage & MTLTextureUsageRenderTarget) && !mtl_fmt_block(base.pixelFormat) && base.sampleCount == 1) base = tex_upgrade(t, base, MTLTextureUsageRenderTarget, base.pixelFormat);
    a.texture = base;
    if (has_v && v->set_levels) a.level = v->base_level;
    if (has_v && v->set_layers) { if (t->d.target == 2) a.depthPlane = v->min_layer; else a.slice = v->min_layer; }
    if (base && mtl_fmt_block(base.pixelFormat)) { if (!bcrt_attach(a, base, v, has_v)) { rt_view_fmt(base, v, has_v); a.texture = nil; } return; }   // compressed formats: a shadow or nothing (see rt_view_fmt)
    if (base && mtl_fmt_depth(base.pixelFormat) && is_color) {   // a depth texture on a colour slot: draw through a colour shadow, else omit (never leave a depth format on colorAttachments[i], #3462)
        if (!bcrt_attach(a, base, v, has_v)) {
            RED_ONCE(182, "color render target is a depth/stencil texture (Metal format %lu %lux%lu layers %lu, view format change %d -> NVN %#x): not attached; draws to this attachment are lost",
                     (unsigned long)base.pixelFormat, (unsigned long)base.width, (unsigned long)base.height, (unsigned long)base.arrayLength, has_v ? v->set_format : 0, has_v ? v->format : 0);
            a.texture = nil;
        }
        return;
    }
    // A view that changes the format is attached as a Metal view of that format (pipeline formats follow the attachment). SMBW's last pass writes the RGBA8 swapchain texture through an RGBA8_SRGB view, so the hardware encodes sRGB on write;
    // attaching the base texture instead stored the linear values as they were and the whole picture came out dark (every value decoded from sRGB once more, on the Mac and the iPhone). The view lives until this submission completes
    if (base && has_v && v->set_format) {
        base = rt_view_upgrade(t, base, v); a.texture = base;
        MTLPixelFormat pf = rt_view_fmt(base, v, has_v);
        if (pf != base.pixelFormat && (!is_color || pso_color_valid((uint32_t)pf))) {
            id<MTLTexture> vw = [base newTextureViewWithPixelFormat:pf];
            if (vw) { a.texture = vw; defer_obj_unref(vw); }
            else { RED_ONCE(67, "cannot create the render target view: format %#x (base texture Metal format %lu)", v->format, (unsigned long)base.pixelFormat); rtv_note_bad_pair(base.pixelFormat, pf); }
        } else { uint32_t want = 0; uint8_t swz[4];
            if (nvn_fmt_to_mtl(v->format, &want, swz) && want && want != (uint32_t)base.pixelFormat)
                RED_ONCE(68, "render target view format %#x cannot be attached (base texture Metal format %lu was created without the format-view usage): drawing in the base format", v->format, (unsigned long)base.pixelFormat); }
    }
    if (is_color && a.texture && !pso_color_valid((uint32_t)a.texture.pixelFormat)) a.texture = nil;
}
// clear_only: a pass opened only to land pending clears, attaching only the attachments that have clears - the other attachments are not touched by this pass, and attaching them costs a pointless load and store on TBDR
// (Mac character select screen: the color-clear pass drags along a 400x225 depth load and store)
// The replay holds the encoder in g_enc until rp_end, including across the profiling wrapper.
static void *rp_begin_ex_ref(int clear_only);
#define rp_begin_ex(clear_only) ((__bridge id<MTL4RenderCommandEncoder>)rp_begin_ex_ref(clear_only))
static NSUInteger g_rp_aw; static int g_rp_whole;
static id<MTL4RenderCommandEncoder> rp_begin(void) { if (g_enc && (g_rp_aw || g_rp.unused_dc)) rp_end(); g_rp_whole = 1; id<MTL4RenderCommandEncoder> e = rp_begin_ex(0); g_rp_whole = 0; if (e) g_rp.ds_whole = 1; return e; }   // the callers draw anywhere in the target (see g_rp_aw, g_rp.unused_dc)
static void *rp_begin_ex_(int clear_only);
static void *rp_begin_ex_ref(int clear_only) { AP_B; void *e = rp_begin_ex_(clear_only); AP_E(1); return e; }
static void bare_dims(NSUInteger *w, NSUInteger *h);
static void *rp_begin_ex_(int clear_only) {
    if (g_enc) return (__bridge void *)g_enc;
    if (g_nbcp) bcp_flush();
    bcp_img_seen_scan();
    if (g_nlc && !g_lc_landing) lc_take_rt(0xff);   // waiting lazy clears: this pass's load actions, or landed before it when overlapping (see lc_take_rt)
    rp_state_reset();
    g_pass_swrite = g_pass_swst = 0;
    if (!R.has_rt) { RED_ONCE(3, "no render target set before the draw"); return NULL; }
    g_rp.mode = clear_only; g_rp.geo_nocolor = g_geo_omit_colors; g_rp.dual_c0 = g_dual_c0;
    uint8_t dup_prefer = R.dup_prefer;
    if (clear_only == 1) { dup_prefer = 0; for (int i = 0; i < R.rt.n && i < 8; i++) if (R.clear_c[i]) dup_prefer |= (uint8_t)(1u << i); }
    else if (g_dual_c0) dup_prefer = 1;
    uint8_t dup_omit = rt_dup_omit(&R.rt, dup_prefer);
    rt_dup_clear_transfer(dup_omit);
    int pre_depth = 0; p_set_rt orig_rt = R.rt, pre_super = {0};
    if (!clear_only && !g_geo_omit_colors && !g_dual_c0 && !g_sm_plan.on && !g_fsp_plan.on && !g_rp_layered && !dup_omit && !R.rt.depth && R.rt.n > 0) {
        if (rt_depth_preattach_try(&pre_super)) {
            pre_depth = 1;
            R.rt.depth = pre_super.depth; R.rt.has_dview = pre_super.has_dview; R.rt.dview = pre_super.dview;
            R.clear_d = 0; R.clear_s = 0;
        }
    }
    if (__builtin_expect(g_nrtmd != 0, 0)) {
        int alias = g_fsm_drain || (R.rt.depth && rtmd_overlaps_alias(R.rt.depth));
        for (int i = 0; i < R.rt.n && i < 8 && !alias; i++) if (R.rt.color[i] && rtmd_overlaps_alias(R.rt.color[i])) alias = 1;
        if (alias) rt_mirror_drain();
    }
    g_fsm_drain = 0;
    if (g_imfit_npend) img_fit_upgrade();   // no pass is open here: the upgrade's copy may run (img_fit)
    g_zp_open = 1; g_zp_n = 0;   // new render targets resolved before zp_close are zeroed by this pass's load clear
    rt_view_upgrade_all(clear_only, dup_omit);   // as above: before any slot is attached (rt_view_upgrade_all)
    enc_close_blit();
    MTL4RenderPassDescriptor *pd = [MTL4RenderPassDescriptor new];
    int any = 0; uint32_t att_mask = 0;
    for (int i = 0; i < R.rt.n && i < 8; i++) {
        if (!R.rt.color[i] || (clear_only == 1 && !R.clear_c[i]) || (g_geo_omit_colors && !R.clear_c[i]) || (g_dual_c0 && i >= 1)) continue;
        if (dup_omit >> i & 1) continue;   // a duplicate slot omitted in favour of its active sibling (see rt_dup_omit)
        attach(pd.colorAttachments[i], R.rt.color[i], &R.rt.cview[i], R.rt.has_cview[i], 1);
        if (!pd.colorAttachments[i].texture) continue;
        any = 1; att_mask |= 1u << i;
        if (g_zp_n && !bcrt_is(pd.colorAttachments[i].texture) && zp_take(pd.colorAttachments[i].texture)) {
            if (R.clear_c[i]) g_zp_game++;
            else { R.clear_c[i] = 1; R.cc[i] = MTLClearColorMake(0, 0, 0, 0); R.clear_c_bar[i] = 0;
                if (!g_zp_cleared++) MLOG("new render targets: zeroed by the clear of the pass that first attaches them (first: colour %d, %lux%lu, pass %llu)", i, (unsigned long)pd.colorAttachments[i].texture.width, (unsigned long)pd.colorAttachments[i].texture.height, g_stat_pass + 1); }
        }
        pd.colorAttachments[i].loadAction = R.clear_c[i] ? MTLLoadActionClear : MTLLoadActionLoad;
        pd.colorAttachments[i].clearColor = R.cc[i];
        if (R.clear_c[i]) PD("C %llu c%d cleared to %g,%g,%g,%g", g_stat_pass + 1, i, R.cc[i].red, R.cc[i].green, R.cc[i].blue, R.cc[i].alpha);
        if (bcrt_is(pd.colorAttachments[i].texture)) {
            pd.colorAttachments[i].storeAction = MTLStoreActionStore;
            for (int k = 0; k < g_nbcrt; k++) if (g_bcrt[k].shadow == pd.colorAttachments[i].texture) {
                if (!mtl_fmt_depth(g_bcrt[k].base.pixelFormat))
                    rt_mirror_add(R.rt.color[i], g_bcrt[k].base, g_bcrt[k].level,
                                  g_bcrt[k].base.textureType == MTLTextureType3D ? g_bcrt[k].z : g_bcrt[k].slice, i);
                break;
            }
            continue;
        }   // a shadow (bcrt_attach): loaded and stored as is, outside store-elision bookkeeping; BC color targets still mirror back to guest storage after bcrt_flush
        pd.colorAttachments[i].storeAction = MTLStoreActionStore;
        rt_mirror_add(R.rt.color[i], pd.colorAttachments[i].texture, pd.colorAttachments[i].level,
                      pd.colorAttachments[i].texture.textureType == MTLTextureType3D ? pd.colorAttachments[i].depthPlane : pd.colorAttachments[i].slice, i);
        if (pd.colorAttachments[i].level == 0) {
            if (!R.clear_c[i] && fam_is_valid(pd.colorAttachments[i].texture)) ua_before_read(R.rt.color[i], pd.colorAttachments[i].texture);
            int zc = R.clear_c[i] && R.cc[i].red == 0.0 && R.cc[i].green == 0.0 && R.cc[i].blue == 0.0 && R.cc[i].alpha == 0.0;
            uint64_t cbar = R.clear_c[i] && R.clear_c_bar[i] ? R.clear_c_bar[i] - 1 : g_fb_bar;
            ua_pend_add(R.rt.color[i], pd.colorAttachments[i].texture, 1, R.clear_c[i] != 0, zc, cbar);
        }
    }
    if (g_fsp_plan.on && !clear_only && !g_geo_omit_colors && !g_dual_c0 && !R.rt.depth) {   // a face-split draw (see fsp_plan): its targets become the layers of one attachment
        MTLRenderPassColorAttachmentDescriptor *c0 = pd.colorAttachments[0]; id<MTLTexture> t = c0.texture; int n = g_fsp_plan.n;
        int ok = t && t.pixelFormat == (MTLPixelFormat)g_fsp_plan.fmt && t.textureType != MTLTextureType3D && !bcrt_is(t);
        NSUInteger lo = NSUIntegerMax, hi = 0, sl[8];
        for (int i = 0; i < n && ok; i++) { MTLRenderPassColorAttachmentDescriptor *c = pd.colorAttachments[i];
            ok = c.texture == t && c.level == c0.level && c.loadAction == MTLLoadActionLoad; sl[i] = c.slice; lo = MIN(lo, sl[i]); hi = MAX(hi, sl[i]);
            for (int j = 0; j < i && ok; j++) ok = sl[j] != sl[i]; }
        if (ok) ok = !(att_mask >> n);
        if (ok && hi - lo < 8 && (!g_nrtm || (NSUInteger)n == hi - lo + 1)) {   // CPU-visible mirror covers lo..hi as one layered entry: require contiguous slices so no unattached gap is written back
            for (int i = 0; i < n; i++) g_rp.fsp_layer[i] = (uint8_t)(sl[i] - lo);
            for (int i = 1; i < n; i++) pd.colorAttachments[i] = nil;
            att_mask &= ~(uint32_t)(((1u << n) - 1u) ^ 1u);
            c0.slice = lo; pd.renderTargetArrayLength = hi - lo + 1; pd.supportColorAttachmentMapping = YES;
            if (g_nrtm > 0) {   // collapse per-slice mirror entries of attachment 0..n-1 into the one layered attachment 0 (rt_mirror_layers updates slice/n)
                for (int i = 1; i < g_nrtm; i++) CFBridgingRelease(g_rtm[i].tex);
                g_rtm[0].att = 0; g_rtm[0].slice = (unsigned)lo; g_rtm[0].n = (unsigned)(hi - lo + 1);
                g_nrtm = 1;
            }
            g_rp.fsp_pass = 1; g_rp.fsp_n = n; g_fsp_npass++;
            static int once; if (!once++) MLOG("face-split draw: a draw into %d layers of one texture level draws once per layer, one colour output each (first case pass %llu; DM_NVN_FACE_SPLIT)", n, g_stat_pass + 1);
            PD("L %llu face-split pass: targets 0-%d are layers %lu-%lu of one attachment", g_stat_pass + 1, n - 1, (unsigned long)lo, (unsigned long)hi);
        }
    }
    if (g_sm_plan.on && !clear_only && !g_dual_c0 && (att_mask & 1u) && !R.rt.depth) {   // slice-merged pass (see g_sm_plan): every attachment holds every layer the draws reach
        int ok = 1;
        for (int k = 0; k < R.rt.n && k < 8 && ok; k++) if (R.rt.color[k] && !(att_mask >> k & 1)) ok = 0;
        if (ok) {
            MTLRenderPassColorAttachmentDescriptor *c0 = pd.colorAttachments[0];
            g_rp.sm_cur = (int)(c0.texture.textureType == MTLTextureType3D ? c0.depthPlane : c0.slice);
            for (int k = 0; k < 8 && (att_mask >> k & 1); k++) {   // every attachment from the first layer (sm_rt_slice: all name the same one; a 3D texture's depth plane)
                MTLRenderPassColorAttachmentDescriptor *c = pd.colorAttachments[k];
                if (c.texture.textureType == MTLTextureType3D) c.depthPlane = (NSUInteger)g_sm_plan.lo; else c.slice = (NSUInteger)g_sm_plan.lo;
                if (c.loadAction == MTLLoadActionDontCare) c.loadAction = MTLLoadActionLoad; }   // the other layers' content stays
            pd.renderTargetArrayLength = (NSUInteger)(g_sm_plan.hi - g_sm_plan.lo + 1);
            g_rp.sm_pass = 1; g_rp.sm_lo = g_sm_plan.lo; g_rp.sm_hi = g_sm_plan.hi; g_rp.sm_applied = -1; g_sm_npass++;
            static int once; if (!once++) MLOG("slice-merged pass: draws into layers %d-%d of one texture level run as one layered pass (first case pass %llu; DM_NVN_SLICE_MERGE)", g_rp.sm_lo, g_rp.sm_hi, g_stat_pass + 1);
            PD("L %llu slice-merged pass: layers %d-%d, first draw into layer %d", g_stat_pass + 1, g_rp.sm_lo, g_rp.sm_hi, g_rp.sm_cur);
        }
    }
    // clear_only: 0 attach all, 1 only those with clears
    if (R.rt.depth && !(clear_only == 1 && !R.clear_d && !R.clear_s)) {
        attach(pd.depthAttachment, R.rt.depth, &R.rt.dview, R.rt.has_dview, 0);
        id<MTLTexture> t = pd.depthAttachment.texture;
        MTLPixelFormat pf = t.pixelFormat;
        // Combined storage stays on both attachments: single-plane descriptors work
        // on macOS but iOS rejects Invalid / Depth32Float_Stencil8 at pipeline creation.
        // The unused plane loads and stores unchanged; dss_get still disables its test
        // and writes. Native depth-only / stencil-only formats retain their own slots.
        int combined = pf == MTLPixelFormatDepth32Float_Stencil8;
        int depth = combined || pf == MTLPixelFormatDepth16Unorm || pf == MTLPixelFormatDepth32Float;
        int stencil = combined || pf == MTLPixelFormatStencil8 || pf == MTLPixelFormatX32_Stencil8;
        if (g_zp_n && t && (depth || stencil)) {
            MTLPixelFormat bpf = (t.parentTexture ? t.parentTexture : t).pixelFormat;
            int bdepth = bpf == MTLPixelFormatDepth16Unorm || bpf == MTLPixelFormatDepth32Float || bpf == MTLPixelFormatDepth32Float_Stencil8;
            int bstencil = bpf == MTLPixelFormatStencil8 || bpf == MTLPixelFormatDepth32Float_Stencil8;
            if ((!bdepth || depth) && (!bstencil || stencil) && zp_take(t)) {
                int pz = 0;
                if (depth && !R.clear_d) { R.clear_d = 1; R.cd = 0; pz = 1; }
                if (stencil && !R.clear_s) { R.clear_s = 1; R.cs = 0; pz = 1; }
                if (pz) { if (!g_zp_cleared++) MLOG("new render targets: zeroed by the clear of the pass that first attaches them (first: depth / stencil %lux%lu, pass %llu)", (unsigned long)t.width, (unsigned long)t.height, g_stat_pass + 1); }
                else g_zp_game++;
            }
        }
        if (t && depth) {
            pd.depthAttachment.loadAction = R.clear_d ? MTLLoadActionClear : MTLLoadActionLoad;
            pd.depthAttachment.clearDepth = pf == MTLPixelFormatDepth16Unorm ? nvn_depth16_clear_value(R.cd) : R.cd; pd.depthAttachment.storeAction = MTLStoreActionStore;
            att_mask |= AD_MASK_DEPTH;
        } else pd.depthAttachment.texture = nil;
        if (t && stencil) {
            pd.stencilAttachment.texture = t; pd.stencilAttachment.level = pd.depthAttachment.level;
            pd.stencilAttachment.slice = pd.depthAttachment.slice; pd.stencilAttachment.depthPlane = pd.depthAttachment.depthPlane;
            pd.stencilAttachment.loadAction = R.clear_s ? MTLLoadActionClear : MTLLoadActionLoad;
            pd.stencilAttachment.clearStencil = R.cs; pd.stencilAttachment.storeAction = MTLStoreActionStore;
            att_mask |= AD_MASK_STENCIL;
        }
        any |= t && (depth || stencil);
    }
    zp_close();   // any pending new targets no attachment took are zeroed before the pass opens
    // No target set at all (Tears of the Kingdom: an agl fragment shader that only stores to a storage buffer draws one triangle into a 1x1 viewport with zero render targets; the game copies the result
    // from the buffer afterwards): an attachment-less pass covering the viewport, else the scissor. A target that is set but cannot be attached still skips the pass below
    int bare = !any && clear_only != 1 && !R.rt.depth;
    for (int i = 0; i < R.rt.n && bare; i++) if (R.rt.color[i]) bare = 0;
    if (bare) {
        NSUInteger bw, bh; bare_dims(&bw, &bh);
        pd.renderTargetWidth = bw; pd.renderTargetHeight = bh; pd.defaultRasterSampleCount = 1;
        static int once; if (!once++) MLOG("attachment-less pass: the game draws with no render target set, pass opened at the viewport size %lux%lu (first case pass %llu)", (unsigned long)bw, (unsigned long)bh, g_stat_pass + 1);
        PD("P %llu attachment-less %lux%lu", g_stat_pass + 1, (unsigned long)bw, (unsigned long)bh);
        any = 1;
    }
    if (!any) {
        if (pre_depth) R.rt = orig_rt;
        g_nua_pend = 0;
        RED_ONCE(4, "no render target could get an MTLTexture");
        if (passdump()) {   // PASSDUMP: when a whole pass is skipped, list its targets (serial, format, compressed or not)
            char b[256]; size_t o = 0;
            for (int i = 0; i < R.rt.n && i < 8; i++) if (R.rt.color[i]) o += snprintf(b + o, sizeof b - o, " c%d=%llu/f%#x%s", i, (unsigned long long)R.rt.color[i]->serial, R.rt.color[i]->d.format, fmt_compressed(R.rt.color[i]->d.format) ? "(compr)" : "");
            if (R.rt.depth) o += snprintf(b + o, sizeof b - o, " d=%llu", (unsigned long long)R.rt.depth->serial);
            PD("N %llu pass skipped (no attachment could be attached) mode=%d%s", g_stat_pass + 1, clear_only, b);
        }
        rp_state_reset();
        return NULL;
    }
    // A compressed resolution-family attachment whose heap was last written by another size cannot load its compressed blocks without decoding garbage (ASTRAL CHAIN #1935, OoT bloom):
    // rewrite cross-size loads to Clear(0). Keeping load=1 in g_sd lets a read-only pass still elide its store without disturbing the live owner; a stored pass initializes valid blocks
    uint8_t fam_san_c[8] = {0}, fam_san_d = 0, fam_san_s = 0;
    for (int i = 0; i < R.rt.n && i < 8; i++) {
        if (!(att_mask >> i & 1)) continue;
        MTLRenderPassColorAttachmentDescriptor *c = pd.colorAttachments[i];
        if (!c.texture || bcrt_is(c.texture) || c.loadAction != MTLLoadActionLoad || fam_is_valid(c.texture)) continue;
        c.loadAction = MTLLoadActionClear; c.clearColor = MTLClearColorMake(0, 0, 0, 0); fam_san_c[i] = 1;
    }
    if ((att_mask & AD_MASK_DEPTH) && pd.depthAttachment.loadAction == MTLLoadActionLoad && !fam_is_valid(pd.depthAttachment.texture)) {
        pd.depthAttachment.loadAction = MTLLoadActionClear; pd.depthAttachment.clearDepth = 0; fam_san_d = 1;
    }
    if ((att_mask & AD_MASK_STENCIL) && pd.stencilAttachment.loadAction == MTLLoadActionLoad && !fam_is_valid(pd.stencilAttachment.texture)) {
        pd.stencilAttachment.loadAction = MTLLoadActionClear; pd.stencilAttachment.clearStencil = 0; fam_san_s = 1;
    }
    g_rp_aw = g_rp_ah = 0;
    // A pass covers only the smallest of its attachments, and so does a clear folded into its load action, while NVN clears the whole target. Bayonetta 2 (SDK 3.6) starts every frame with a
    // 32x32 or 256x256 colour target beside its 1280x720 depth buffer and clears the depth there: only that corner was cleared, the scene behind failed the depth test against the
    // previous frames' depth everywhere else, and its story narration showed in the top-left corner of a black screen. A cleared attachment larger than the pass is cleared in a pass of its own first.
    // The same holds for layers: NVN clears every layer of the target's view, a load action only the pass's layers (one, unless the pass is layered). Little Nightmares clears its point
    // lights' 6-face shadow cube in the pass that captures the one-pass geometry shader's vertices: only face 0 was cleared, faces 1-5 kept zero depth, every fragment failed the depth test
    // there and the light passed only through the +X face. A cleared attachment whose view has more layers than a pass that is not layered is cleared, every layer, in a pass of its own too
    NSUInteger pw = 0, ph = 0; pass_dims(pd, att_mask, &pw, &ph);
    // Clean-clear elision for private unaliased 2D depth/stencil attachments: if DRAM already equals the clear value
    // everywhere (dirty box 0x0), the clear is a no-op and can become Load (then DontCare if unread/unwritten).
    id<MTLTexture> cc_dt = (att_mask & AD_MASK_DEPTH) ? pd.depthAttachment.texture : nil;
    id<MTLTexture> cc_st = (att_mask & AD_MASK_STENCIL) ? pd.stencilAttachment.texture : nil;
    id<MTLTexture> cc_tex = cc_dt ? cc_dt : cc_st;
    int cc_elig = !bare && !g_rp_layered && !g_nrtm && !fam_san_d && !fam_san_s && ds_cc_elig(cc_tex) &&
                  mip_extent(cc_tex.width, 0) == pw && mip_extent(cc_tex.height, 0) == ph;
    ds_cc_ent *cc_e = cc_elig ? ds_cc_find(cc_tex, 0) : NULL;
    if (cc_e) {
        if ((att_mask & AD_MASK_DEPTH) && R.clear_d && pd.depthAttachment.loadAction == MTLLoadActionClear &&
            cc_e->d_ok && cc_e->dval == pd.depthAttachment.clearDepth && cc_e->d_dw == 0 && cc_e->d_dh == 0) {
            R.clear_d = 0; pd.depthAttachment.loadAction = MTLLoadActionLoad;
        }
        if ((att_mask & AD_MASK_STENCIL) && R.clear_s && pd.stencilAttachment.loadAction == MTLLoadActionClear &&
            cc_e->s_ok && cc_e->sval == pd.stencilAttachment.clearStencil && cc_e->s_dw == 0 && cc_e->s_dh == 0) {
            R.clear_s = 0; pd.stencilAttachment.loadAction = MTLLoadActionLoad;
        }
    }
    // Standalone clear-only color elision: if a private unaliased 2D color attachment already holds the exact
    // clear value in DRAM, omit it from the clear-only pass (if none remain, skip the pass entirely).
    if (clear_only == 1 && !bare && !g_rp_layered && !g_nrtm) {
        for (int i = 0; i < R.rt.n && i < 8; i++) {
            if (!(att_mask >> i & 1) || !R.clear_c[i] || fam_san_c[i]) continue;
            MTLRenderPassColorAttachmentDescriptor *c = pd.colorAttachments[i];
            if (c.loadAction != MTLLoadActionClear || !c.texture || bcrt_is(c.texture) || !col_cc_elig(c.texture)) continue;
            if (mip_extent(c.texture.width, 0) != pw || mip_extent(c.texture.height, 0) != ph) continue;
            col_cc_ent *cce = col_cc_find(c.texture, 0);
            if (cce && cce->ok && col_cc_eq(cce->cc, c.clearColor)) {
                R.clear_c[i] = 0; c.texture = nil; c.loadAction = MTLLoadActionDontCare; att_mask &= ~(1u << i);
            }
        }
    }
    // Layered rendering: a vertex shader that writes the layer selects the attachment layer per primitive only when the pass has renderTargetArrayLength; without it every layer went to the
    // attached one. Pokémon Legends: Z-A builds its 32x32x32 colour grading LUT this way (b29f08619f379a83, one instance per depth plane) and tone-maps through it: only plane 0 was written and the
    // whole picture came out black. The pass gets the minimum layer count its attachment views cover (att_layers); cleared attachments covering more layers (or larger than pw x ph) are cleared first in passes of their own.
    NSUInteger pass_nl = 1;
    if (g_rp_layered) {
        NSUInteger nl = NSUIntegerMax;
        for (uint32_t m = att_mask & AD_MASK_COLOR; m; m &= m - 1) {
            int ci = __builtin_ctz(m);
            MTLRenderPassColorAttachmentDescriptor *c = pd.colorAttachments[ci];
            if (!c.texture) continue;
            NSUInteger have = att_layers(c, &R.rt.cview[ci], R.rt.has_cview[ci]);
            if (have < nl) nl = have;
        }
        if (att_mask & (AD_MASK_DEPTH | AD_MASK_STENCIL)) {
            MTLRenderPassAttachmentDescriptor *a = (att_mask & AD_MASK_DEPTH)
                ? (MTLRenderPassAttachmentDescriptor *)pd.depthAttachment
                : (MTLRenderPassAttachmentDescriptor *)pd.stencilAttachment;
            if (a.texture) {
                NSUInteger have = att_layers(a, &R.rt.dview, R.rt.has_dview);
                if (have < nl) nl = have;
            }
        }
        if (nl != NSUIntegerMax) pass_nl = nl;
    }
    {
        for (NSUInteger i = 0; i < (NSUInteger)R.rt.n + 1; i++) {
            int ds = i == (NSUInteger)R.rt.n;
            if (!ds ? !(att_mask >> i & 1) : !(att_mask & (AD_MASK_DEPTH | AD_MASK_STENCIL))) continue;
            MTLRenderPassAttachmentDescriptor *a = !ds ? (MTLRenderPassAttachmentDescriptor *)pd.colorAttachments[i] : (att_mask & AD_MASK_DEPTH) ? (MTLRenderPassAttachmentDescriptor *)pd.depthAttachment : (MTLRenderPassAttachmentDescriptor *)pd.stencilAttachment;
            int cd = ds && (att_mask & AD_MASK_DEPTH) && pd.depthAttachment.loadAction == MTLLoadActionClear, cs = ds && (att_mask & AD_MASK_STENCIL) && pd.stencilAttachment.loadAction == MTLLoadActionClear;
            if (!a.texture || (ds ? !cd && !cs : a.loadAction != MTLLoadActionClear)) continue;
            NSUInteger nl = att_layers(a, ds ? &R.rt.dview : &R.rt.cview[i], ds ? R.rt.has_dview : R.rt.has_cview[i]);
            if (nl <= pass_nl && mip_extent(a.texture.width, a.level) <= pw && mip_extent(a.texture.height, a.level) <= ph) continue;
            MTL4RenderPassDescriptor *cp = [MTL4RenderPassDescriptor new];
            if (nl > 1) cp.renderTargetArrayLength = nl;
            if (!ds) { MTLRenderPassColorAttachmentDescriptor *c = cp.colorAttachments[0], *o = pd.colorAttachments[i];
                c.texture = o.texture; c.level = o.level; c.slice = o.slice; c.depthPlane = o.depthPlane; c.clearColor = o.clearColor; c.loadAction = MTLLoadActionClear; c.storeAction = MTLStoreActionStore;
                o.loadAction = MTLLoadActionLoad; fam_san_c[i] = 0; }
            else {
                if (cd) { MTLRenderPassDepthAttachmentDescriptor *d = cp.depthAttachment, *o = pd.depthAttachment;
                    d.texture = o.texture; d.level = o.level; d.slice = o.slice; d.clearDepth = o.clearDepth; d.loadAction = MTLLoadActionClear; d.storeAction = MTLStoreActionStore; o.loadAction = MTLLoadActionLoad; fam_san_d = 0; }
                if (cs) { MTLRenderPassStencilAttachmentDescriptor *s = cp.stencilAttachment, *o = pd.stencilAttachment;
                    s.texture = o.texture; s.level = o.level; s.slice = o.slice; s.clearStencil = o.clearStencil; s.loadAction = MTLLoadActionClear; s.storeAction = MTLStoreActionStore; o.loadAction = MTLLoadActionLoad; fam_san_s = 0; }
            }
            PD("C %llu %s%lu cleared in a pass of its own (%lux%lu, %lu layers; the pass covers %lux%lu)", g_stat_pass + 1, ds ? "d" : "c", (unsigned long)i, (unsigned long)mip_extent(a.texture.width, a.level),
               (unsigned long)mip_extent(a.texture.height, a.level), (unsigned long)nl, (unsigned long)pw, (unsigned long)ph);
            enc_close_blit();
            id<MTL4RenderCommandEncoder> clear_enc = enc_r_begin(cp);
            enc_r_end(clear_enc);
            fam_mark_valid(a.texture);
            if (ds) { fb_pool_note_depth_write(a.texture); ds_cc_inv(a.texture); }
            else {
                col_cc_inv(a.texture);
                if (clear_enc && g_nrtm && nl > 1) {
                    for (int k = 0; k < g_nrtm; k++)
                        if (g_rtm[k].att == (int)i) { g_rtm[k].n = MAX(g_rtm[k].n, (unsigned)nl); break; }
                }
            }
        }
    }
    // When a clear-only pass (lc_land / rp_flush) cleared every attachment in standalone oversized/multi-layer
    // passes above (or clean-clear elided every clear as already matching DRAM), skip opening a redundant empty pass.
    if (clear_only == 1) {
        int left = ((att_mask & AD_MASK_DEPTH) && pd.depthAttachment.loadAction == MTLLoadActionClear)
                || ((att_mask & AD_MASK_STENCIL) && pd.stencilAttachment.loadAction == MTLLoadActionClear);
        for (int i = 0; i < R.rt.n && i < 8 && !left; i++)
            left = (att_mask >> i & 1) && pd.colorAttachments[i].loadAction == MTLLoadActionClear;
        if (!left) {
            if (pre_depth) R.rt = orig_rt;
            memset(R.clear_c, 0, sizeof R.clear_c); memset(R.clear_c_bar, 0, sizeof R.clear_c_bar); R.clear_d = R.clear_s = 0;
            if (g_nbcrt) { bcrt_flush(); if (g_blit && !g_nbcp) { enc_b_end(g_blit); g_blit = nil; } }
            if (g_nrtm) rt_mirror_defer();
            if (g_nbcp) { bcp_flush(); enc_close_blit(); }
            if (g_nua_pend) { g_ua_rp_draws = g_stat_draw; g_ua_rp_bar = g_fb_bar; ua_flush(1); }
            rp_state_reset();
            return NULL;
        }
        // A clear-only depth/stencil pass on a clean-clear target only needs to clear its dirty box.
        int has_col_cl = 0;
        for (int i = 0; i < R.rt.n && i < 8; i++)
            if ((att_mask >> i & 1) && pd.colorAttachments[i].texture) has_col_cl = 1;
        if (!has_col_cl && cc_e && pw * ph >= (1u << 22)) {
            int cd = (att_mask & AD_MASK_DEPTH) && pd.depthAttachment.loadAction == MTLLoadActionClear;
            int cs = (att_mask & AD_MASK_STENCIL) && pd.stencilAttachment.loadAction == MTLLoadActionClear;
            int ok = (!cd || (cc_e->d_ok && cc_e->dval == pd.depthAttachment.clearDepth)) &&
                     (!cs || (cc_e->s_ok && cc_e->sval == pd.stencilAttachment.clearStencil));
            if (ok) {
                NSUInteger dw = 0, dh = 0;
                if (cd) { dw = MAX(dw, cc_e->d_dw); dh = MAX(dh, cc_e->d_dh); }
                if (cs) { dw = MAX(dw, cc_e->s_dw); dh = MAX(dh, cc_e->s_dh); }
                if (dw && dh && dw * dh * 2 <= pw * ph) {
                    pd.renderTargetWidth = dw; pd.renderTargetHeight = dh; g_rp_aw = dw; g_rp_ah = dh;
                }
            }
        }
    }
    // Render-pass area shrinking: run before load-elision and bandwidth accounting so fullscreen-cover checks
    // and TBDR byte ledgers see the active sub-rectangle. Allows depth/stencil clears when clean-clear tracking
    // proves everything outside the dirty box already holds the exact clear value.
    if (!bare && !g_rp_whole && !clear_only && !g_rp_layered && !g_rp.sm_pass && !g_rp.fsp_pass && !g_nrtm &&
        !fam_san_d && !fam_san_s && pw * ph >= (1u << 22)) {
        int rpa_ok = 1;
        for (int i = 0; i < 8; i++) if (R.clear_c[i] | fam_san_c[i]) rpa_ok = 0;
        NSUInteger min_w = 0, min_h = 0;
        int cd = (att_mask & AD_MASK_DEPTH) && pd.depthAttachment.loadAction == MTLLoadActionClear;
        int cs = (att_mask & AD_MASK_STENCIL) && pd.stencilAttachment.loadAction == MTLLoadActionClear;
        if (rpa_ok && (cd || cs)) {
            if (!cc_e || (cd && (!cc_e->d_ok || cc_e->dval != pd.depthAttachment.clearDepth)) ||
                (cs && (!cc_e->s_ok || cc_e->sval != pd.stencilAttachment.clearStencil)))
                rpa_ok = 0;
            else {
                if (cd) { min_w = MAX(min_w, cc_e->d_dw); min_h = MAX(min_h, cc_e->d_dh); }
                if (cs) { min_w = MAX(min_w, cc_e->s_dw); min_h = MAX(min_h, cc_e->s_dh); }
            }
        }
        if (rpa_ok) {
            NSUInteger w = 0, h = 0;
            if (rpa_scan(pw, ph, &w, &h)) {
                if (min_w > w) w = min_w;
                if (min_h > h) h = min_h;
                if (w * h * 2 <= pw * ph) { pd.renderTargetWidth = w; pd.renderTargetHeight = h; g_rp_aw = w; g_rp_ah = h; }
            }
        }
    }
    // Defer clean-clear state updates to sd_finish() so a dead-store-elided clear never marks DRAM clean.
    uint8_t ds_cc_cl = cc_elig ? 4u : 0u;
    if ((att_mask & AD_MASK_DEPTH) && pd.depthAttachment.loadAction == MTLLoadActionClear) {
        ds_cc_cl |= 1u; g_rp.ds_cval_d = pd.depthAttachment.clearDepth;
    }
    if ((att_mask & AD_MASK_STENCIL) && pd.stencilAttachment.loadAction == MTLLoadActionClear) {
        ds_cc_cl |= 2u; g_rp.ds_cval_s = pd.stencilAttachment.clearStencil;
    }
    g_rp.ds_cc_cl = ds_cc_cl;
    if (g_rp_whole) g_rp.ds_whole = 1;
    uint8_t col_cc_cl = 0;
    if (!bare && !g_rp_layered && !g_nrtm && !g_rp.sm_pass && !g_rp.fsp_pass && !g_rp_aw && !g_rp_ah) {
        for (int i = 0; i < R.rt.n && i < 8; i++) {
            if (!(att_mask >> i & 1) || fam_san_c[i]) continue;
            MTLRenderPassColorAttachmentDescriptor *c = pd.colorAttachments[i];
            if (c.loadAction == MTLLoadActionClear && c.texture && !bcrt_is(c.texture) && col_cc_elig(c.texture) &&
                mip_extent(c.texture.width, 0) == pw && mip_extent(c.texture.height, 0) == ph) {
                col_cc_cl |= (uint8_t)(1u << i);
                g_rp.col_cc_val[i] = c.clearColor;
            }
        }
    }
    g_rp.col_cc_cl = col_cc_cl;
    // Elide DRAM tile loads for attachments proven neither read nor written anywhere in this pass
    // (their stores are already elided to DontCare by sd_finish, keeping DRAM contents and PSO formats unchanged).
    uint32_t unused_dc = 0;
    if (clear_only == 1 && !bare) {
        // Clear-only passes (lc_land_group, rp_flush) execute zero draws: any attached un-cleared plane
        // (such as depth during a stencil-only clear on Depth32Float_Stencil8, or a clean-clear-elided plane)
        // is never read or written, so loading it only wastes TBDR DRAM bandwidth.
        for (int i = 0; i < R.rt.n && i < 8; i++)
            if ((att_mask >> i & 1) && pd.colorAttachments[i].texture && !bcrt_is(pd.colorAttachments[i].texture) &&
                !fam_san_c[i] && pd.colorAttachments[i].loadAction == MTLLoadActionLoad) {
                pd.colorAttachments[i].loadAction = MTLLoadActionDontCare;
                unused_dc |= 1u << i;
            }
        if ((att_mask & AD_MASK_DEPTH) && pd.depthAttachment.texture && !fam_san_d && pd.depthAttachment.loadAction == MTLLoadActionLoad) {
            pd.depthAttachment.loadAction = MTLLoadActionDontCare;
            unused_dc |= 1u << 8;
        }
        if ((att_mask & AD_MASK_STENCIL) && pd.stencilAttachment.texture && !fam_san_s && pd.stencilAttachment.loadAction == MTLLoadActionLoad) {
            pd.stencilAttachment.loadAction = MTLLoadActionDontCare;
            unused_dc |= 1u << 9;
        }
        g_rp.unused_dc = (uint16_t)unused_dc;
    } else if (!clear_only && !bare && !g_rp_whole && !g_geo_omit_colors && !g_dual_c0 && !g_rp.sm_pass && !g_rp.fsp_pass &&
        !g_rp_layered && !pre_depth) {
        uint32_t load_mask = 0;
        for (int i = 0; i < R.rt.n && i < 8; i++)
            if ((att_mask >> i & 1) && pd.colorAttachments[i].texture && !bcrt_is(pd.colorAttachments[i].texture) &&
                !fam_san_c[i] && pd.colorAttachments[i].loadAction == MTLLoadActionLoad) load_mask |= 1u << i;
        if ((att_mask & AD_MASK_DEPTH) && pd.depthAttachment.texture && !fam_san_d && pd.depthAttachment.loadAction == MTLLoadActionLoad)
            load_mask |= 1u << 8;
        if ((att_mask & AD_MASK_STENCIL) && pd.stencilAttachment.texture && !fam_san_s && pd.stencilAttachment.loadAction == MTLLoadActionLoad)
            load_mask |= 1u << 9;
        if (load_mask) {
            unused_dc = pass_unused_load_mask(load_mask);
            g_rp.unused_dc = (uint16_t)unused_dc;
            for (int i = 0; i < R.rt.n && i < 8; i++)
                if (unused_dc >> i & 1) pd.colorAttachments[i].loadAction = MTLLoadActionDontCare;
            if (unused_dc & (1u << 8)) pd.depthAttachment.loadAction = MTLLoadActionDontCare;
            if (unused_dc & (1u << 9)) pd.stencilAttachment.loadAction = MTLLoadActionDontCare;
            uint32_t cover_dc = pass_first_draw_cover_mask(pd, (load_mask & ~unused_dc) & 0x1ffu);
            for (int i = 0; i < R.rt.n && i < 8; i++)
                if (cover_dc >> i & 1) pd.colorAttachments[i].loadAction = MTLLoadActionDontCare;
            if (cover_dc & (1u << 8)) pd.depthAttachment.loadAction = MTLLoadActionDontCare;
        }
    }
    if (g_rp_layered && pass_nl > 1) { pd.renderTargetArrayLength = pass_nl; PD("L %llu layered pass: %lu layers", g_stat_pass + 1, (unsigned long)pass_nl); }
    // The bandwidth ledger covers the full attachment. Keep the pass split heuristic in bytes per layer.
    NSUInteger layer_count = MAX(pd.renderTargetArrayLength, 1u);
    int nload = 0, natt = 0; uint64_t pass_att_bytes = 0, color_bytes[8] = {0}, db = 0, sb = 0;
    char extent[80]; extent[0] = '\0';
    if (passdump() && (g_rp_aw || layer_count > 1)) {
        if (g_rp_aw) snprintf(extent, sizeof extent, " area=%lux%lu", (unsigned long)g_rp_aw, (unsigned long)g_rp_ah);
        if (layer_count > 1) {
            size_t used = strlen(extent);
            snprintf(extent + used, sizeof extent - used, " layers=%lu", (unsigned long)layer_count);
        }
    }
    for (int i = 0; i < R.rt.n && i < 8; i++) {
        if (!(att_mask >> i & 1)) continue;
        MTLRenderPassColorAttachmentDescriptor *c = pd.colorAttachments[i];
        if (!c.texture) continue;
        uint64_t b = att_bytes_area(c.texture, c.level, g_rp_aw, g_rp_ah); natt++; pass_att_bytes += b;
        color_bytes[i] = b * layer_count; g_bw_store += color_bytes[i]; if (c.loadAction == MTLLoadActionLoad) { g_bw_load += color_bytes[i]; nload++; }
        if (R.rt.has_cview[i] && R.rt.cview[i].set_format) PD("V %llu c%d view format %#x (base texture NVN format %#x)", g_stat_pass + 1, i, R.rt.cview[i].format, R.rt.color[i]->d.format);
        PD("P %llu c%d ser=%llu fmt=%lu %lux%lu ms%lu lv%lu sl%lu %s mtl=%p%s", g_stat_pass + 1, i, R.rt.color[i]->serial, (unsigned long)c.texture.pixelFormat,
           (unsigned long)c.texture.width, (unsigned long)c.texture.height, (unsigned long)c.texture.sampleCount, (unsigned long)c.level, (unsigned long)color_layer(c),
           c.loadAction == MTLLoadActionClear ? "clear" : c.loadAction == MTLLoadActionDontCare ? "dontcare" : "load", (__bridge void *)(c.texture.parentTexture ? c.texture.parentTexture : c.texture), extent);
    }
    if (att_mask & (AD_MASK_DEPTH | AD_MASK_STENCIL)) {   // Depth and stencil planes are counted separately (combined format 5 bytes = depth 4 + stencil 1; when only one is attached only that one is counted)
        id<MTLTexture> dt = (att_mask & AD_MASK_DEPTH) ? pd.depthAttachment.texture : nil, stt = (att_mask & AD_MASK_STENCIL) ? pd.stencilAttachment.texture : nil;
        uint64_t whole = att_bytes_area(dt ? dt : stt, dt ? pd.depthAttachment.level : pd.stencilAttachment.level, g_rp_aw, g_rp_ah);
        int comb = (dt ? dt : stt).pixelFormat == MTLPixelFormatDepth32Float_Stencil8;
        db = dt ? (comb ? whole / 5 * 4 : whole) : 0;
        sb = stt && stt != dt ? (comb ? whole / 5 : whole) : stt ? whole - db : 0;
        if (dt) { natt++; pass_att_bytes += db; db *= layer_count; g_bw_store += db; if (pd.depthAttachment.loadAction == MTLLoadActionLoad) { g_bw_load += db; nload++; } }
        if (stt) { natt += !dt; pass_att_bytes += sb; sb *= layer_count; g_bw_store += sb; if (pd.stencilAttachment.loadAction == MTLLoadActionLoad) { g_bw_load += sb; nload += !dt; } }
        if (dt) PD("P %llu d ser=%llu fmt=%lu %lux%lu ms%lu lv%lu sl%lu %s plane=depth%s", g_stat_pass + 1, R.rt.depth->serial, (unsigned long)dt.pixelFormat,
                   (unsigned long)dt.width, (unsigned long)dt.height, (unsigned long)dt.sampleCount, (unsigned long)pd.depthAttachment.level, (unsigned long)pd.depthAttachment.slice,
                   pd.depthAttachment.loadAction == MTLLoadActionClear ? "clear" : pd.depthAttachment.loadAction == MTLLoadActionDontCare ? "dontcare" : "load", extent);
        if (stt) PD("P %llu s ser=%llu fmt=%lu %lux%lu ms%lu lv%lu sl%lu %s plane=stencil%s", g_stat_pass + 1, R.rt.depth->serial, (unsigned long)stt.pixelFormat,
                    (unsigned long)stt.width, (unsigned long)stt.height, (unsigned long)stt.sampleCount, (unsigned long)pd.stencilAttachment.level, (unsigned long)pd.stencilAttachment.slice,
                    pd.stencilAttachment.loadAction == MTLLoadActionClear ? "clear" : pd.stencilAttachment.loadAction == MTLLoadActionDontCare ? "dontcare" : "load", extent);
    }
    if (natt && nload == natt) g_pass_full_rw++;
    g_nsd = 0; g_sd_pend = 0; g_sd_dup_mask = dup_omit;
    {
        // A standalone clear has already stored before this pass; only a clear load action here writes this pass's tiles.
        for (int i = 0; i < R.rt.n && i < 8; i++) { if (!(att_mask >> i & 1)) continue; MTLRenderPassColorAttachmentDescriptor *c = pd.colorAttachments[i]; if (!c.texture || bcrt_is(c.texture)) continue;
            g_sd[g_nsd] = (sd_att){0}; g_sd[g_nsd].ser = R.rt.color[i]->serial; g_sd[g_nsd].bytes = color_bytes[i]; g_sd[g_nsd].lv = (uint32_t)c.level; g_sd[g_nsd].sl = (uint32_t)color_layer(c); g_sd[g_nsd].idx = i; g_sd[g_nsd].load = c.loadAction == MTLLoadActionLoad || fam_san_c[i] || (unused_dc >> i & 1); g_sd[g_nsd].wrote = R.clear_c[i] != 0; g_sd[g_nsd].rast = c.loadAction == MTLLoadActionClear && !fam_san_c[i]; g_sd[g_nsd].fam_san = fam_san_c[i]; g_sd[g_nsd].fam_tex = (__bridge void *)c.texture;
            if (!g_sd[g_nsd].wrote || !g_sd[g_nsd].rast) g_sd_pend |= 1u << i;
            g_sd_pend |= 1u << 10;
            g_nsd++;
            c.storeAction = MTLStoreActionUnknown; }
        id<MTLTexture> dt = (att_mask & AD_MASK_DEPTH) ? pd.depthAttachment.texture : nil, stt = (att_mask & AD_MASK_STENCIL) ? pd.stencilAttachment.texture : nil;
        if (dt) { g_sd[g_nsd] = (sd_att){0}; g_sd[g_nsd].ser = R.rt.depth->serial; g_sd[g_nsd].bytes = db; g_sd[g_nsd].lv = (uint32_t)pd.depthAttachment.level; g_sd[g_nsd].sl = (uint32_t)pd.depthAttachment.slice; g_sd[g_nsd].idx = -1; g_sd[g_nsd].depth = 1; g_sd[g_nsd].load = pd.depthAttachment.loadAction == MTLLoadActionLoad || fam_san_d || (unused_dc >> 8 & 1); g_sd[g_nsd].wrote = R.clear_d != 0; g_sd[g_nsd].fam_san = fam_san_d; g_sd[g_nsd].fam_tex = (__bridge void *)dt;
                  if (!g_sd[g_nsd].wrote) g_sd_pend |= 1u << 8;
                  g_sd_pend |= 1u << 10;
                  g_nsd++;
                  pd.depthAttachment.storeAction = MTLStoreActionUnknown; }
        if (stt) { g_sd[g_nsd] = (sd_att){0}; g_sd[g_nsd].ser = R.rt.depth->serial; g_sd[g_nsd].bytes = sb; g_sd[g_nsd].lv = (uint32_t)pd.stencilAttachment.level; g_sd[g_nsd].sl = (uint32_t)pd.stencilAttachment.slice; g_sd[g_nsd].idx = -1; g_sd[g_nsd].depth = 2; g_sd[g_nsd].load = pd.stencilAttachment.loadAction == MTLLoadActionLoad || fam_san_s || (unused_dc >> 9 & 1); g_sd[g_nsd].wrote = R.clear_s != 0; g_sd[g_nsd].fam_san = fam_san_s; g_sd[g_nsd].fam_tex = (__bridge void *)stt;
                   if (!g_sd[g_nsd].wrote) g_sd_pend |= 1u << 9;
                   g_sd_pend |= 1u << 10;
                   g_nsd++;
                   pd.stencilAttachment.storeAction = MTLStoreActionUnknown; }
    }
    uint32_t ds_clear = (R.clear_d && (att_mask & AD_MASK_DEPTH) ? FB_DS_DEPTH : 0) |
                        (R.clear_s && (att_mask & AD_MASK_STENCIL) ? FB_DS_STENCIL : 0);
    uint16_t att_cleared = (uint16_t)(
        ((att_mask & AD_MASK_DEPTH) && pd.depthAttachment.loadAction == MTLLoadActionClear && !fam_san_d ? FB_DS_DEPTH : 0) |
        ((att_mask & AD_MASK_STENCIL) && pd.stencilAttachment.loadAction == MTLLoadActionClear && !fam_san_s ? FB_DS_STENCIL : 0));
    for (int i = 0; i < R.rt.n && i < 8; i++)
        if ((att_mask >> i & 1) && pd.colorAttachments[i].loadAction == MTLLoadActionClear && !fam_san_c[i]) att_cleared |= (uint16_t)(1u << (i + 2));
    g_rp.att_wrote = att_cleared;
    memset(R.clear_c, 0, sizeof R.clear_c); memset(R.clear_c_bar, 0, sizeof R.clear_c_bar); R.clear_d = R.clear_s = 0;
    {   // Pass info (same convention as the former per-draw fetch: colors take each attachment's base texture format; sample count takes the last color attachment, or depth if there is depth)
        uint64_t ser = g_pass.serial + 1; memset(&g_pass, 0, sizeof g_pass); g_pass.serial = ser; g_pass.att_bytes = pass_att_bytes; g_pass.dup_omit = dup_omit;
        for (int i = 0; i < R.rt.n && i < 8; i++) { id<MTLTexture> t = (att_mask >> i & 1) ? pd.colorAttachments[i].texture : nil;
            if (t) { g_pass.cfmt[i] = (uint32_t)t.pixelFormat; g_pass.samples = (uint32_t)t.sampleCount; g_pass.has_color = 1; } }
        id<MTLTexture> dt = (att_mask & AD_MASK_DEPTH) ? pd.depthAttachment.texture : nil, stt = (att_mask & AD_MASK_STENCIL) ? pd.stencilAttachment.texture : nil;   // Depth / stencil attachments are fetched separately (possibly only one of them is attached)
        g_pass.hd = dt != nil; g_pass.hs = stt != nil;
        g_pass.dfmt = dt ? (uint32_t)dt.pixelFormat : 0; g_pass.sfmt = stt ? (uint32_t)stt.pixelFormat : 0;
        g_pass.nvn_dfmt = R.rt.depth ? (R.rt.has_dview && R.rt.dview.set_format ? R.rt.dview.format : R.rt.depth->d.format) : 0;
        { id<MTLTexture> ds = dt ? dt : stt;
          if (ds) { id<MTLTexture> root = ds; NSUInteger lv = dt ? pd.depthAttachment.level : pd.stencilAttachment.level, sl = dt ? pd.depthAttachment.slice : pd.stencilAttachment.slice;
              while (root.parentTexture) { lv += root.parentRelativeLevel; sl += root.parentRelativeSlice; root = root.parentTexture; }
              g_pass.dsrc = (__bridge const void *)root; g_pass.dheap = (__bridge const void *)root.heap; g_pass.dlv = (int)lv; g_pass.dsl = (int)sl;
              g_pass.dw = mip_extent(root.width, lv); g_pass.dh = mip_extent(root.height, lv); } }
        PD("J pass=%llu depth-stencil NVN=%#x view=%#x Metal=%u/%u use=%d/%d mode=%d", g_stat_pass + 1, R.rt.depth ? R.rt.depth->d.format : 0,
           R.rt.has_dview && R.rt.dview.set_format ? R.rt.dview.format : 0, g_pass.dfmt, g_pass.sfmt, g_pass.hd, g_pass.hs, clear_only);
        if (dt || stt) g_pass.samples = (uint32_t)(dt ? dt : stt).sampleCount;
        g_pass.tw = pw; g_pass.th = ph;
        g_enc_pso = nil; g_enc_dss = nil; g_ed.ok = ED_DBND; g_ed.dbnd[0] = 0; g_ed.dbnd[1] = 1; g_ed_dirty = ED_ALL_DYN;   // the new encoder starts with the depth bounds test off
        g_pass_fb_bar = g_fb_bar; g_rp.rt_sub_ever = 0;
    }
    if (g_vis_on) {
        // Slots used up (one submission exceeds VIS_SLOTS counting passes): continue in a new overflow buffer. A ring buffer must not be retired (it is still used in rotation, and retiring removes it from the residency set); only a previous overflow buffer is
        if (!g_vis) vis_take();
        if (!g_vis || g_vis_n >= VIS_SLOTS) { if (g_vis && !vis_in_ring(g_vis)) defer_obj_release(g_vis); g_vis = [g_dev newBufferWithLength:VIS_SLOTS * 8 options:MTLResourceStorageModeShared]; res_add(g_vis); g_vis_n = 0; }
        pd.visibilityResultBuffer = g_vis;
    }
    g_rp.vis = 0; g_rp.has_vis = g_vis_on;
    g_pass.layered = g_rp_layered;   // what the pass was opened for, even when the attachments have one layer (then the draws need no split)
    g_fsm_na = 0;
    if (g_fsm_np) { if (g_rp.fsp_pass) { fsm_attach(pd); if (g_fsm_na > 0) att_mask |= ((1u << g_fsm_na) - 1u) << 1; } g_fsm_np = 0; }   // later face-split draws of the same level size moved into this pass (fsm_plan)
    if (g_nrtm) rt_mirror_layers(pd);   // after fsm_attach so joined CPU-visible targets also take renderTargetArrayLength
    { NSUInteger nc = g_rp.fsp_pass ? (NSUInteger)(1 + g_fsm_na) : (NSUInteger)R.rt.n;
      void td_note(id pd, NSUInteger nc); td_note(pd, nc);
      void ts_note(id pd, NSUInteger nc); ts_note(pd, nc);
      if (__builtin_expect(g_ks_left != 0, 0)) ks_note(pd, nc); }
    enc_close_blit();   // the copy encoder the shadows' blocks were moved in with (bcrt_attach)
    g_ua_rp_draws = g_stat_draw; g_ua_rp_bar = g_fb_bar;
    g_stat_pass++;   // gp_begin records this pass; match the attachment and draw dump labels
    if (enc_label_on()) { id<MTLTexture> lt = pd.colorAttachments[0].texture ?: pd.depthAttachment.texture ?: pd.stencilAttachment.texture; g_el_w = (int)lt.width; g_el_h = (int)lt.height; g_el_draws = 0; g_el_key[0] = 0; }
    g_enc = enc_r_begin_pass_ex(pd, clear_only == 1, att_mask);
    if (g_enc && ds_clear) fb_ds_note_write(ds_clear);
    if (pre_depth) {
        R.rt = orig_rt;
        if (g_enc && (g_pass.hd || g_pass.hs)) {
            g_rp.rt_super = pre_super; g_rp.rt_sub = 1; g_rp.rt_sub_ever = 1; g_dss_dirty = 1; g_rt_sub_depth_n++;
            if (g_rt_sub_depth_n == 1) MLOG("depth-preattach continuation: pre-attached depth ser=%llu onto colour-only pass %llu (DM_NVN_RT_SUB_DEPTH)", (unsigned long long)pre_super.depth->serial, g_stat_pass);
            PD("M %llu depth-preattach: pre-attached depth ser=%llu", g_stat_pass, (unsigned long long)pre_super.depth->serial);
        }
    }
    return (__bridge void *)g_enc;
}
// Empty-scissor precheck before opening a pass: the size of the selected level of the first valid target is an upper bound on the minimum bounds of the actual pass.
// Uses NVN metadata (tex_lsize) instead of tex_mtl_replay so first-use targets are materialized inside rp_begin_ex_() with g_zp_open = 1.
static void rt_dims(NSUInteger *tw, NSUInteger *th) {
    const tex_t *t0 = NULL; NSUInteger level = 0;
    for (int i = 0; i < R.rt.n && i < 8 && !t0; i++) if (R.rt.color[i]) {
        t0 = R.rt.color[i]; level = R.rt.has_cview[i] && R.rt.cview[i].set_levels ? R.rt.cview[i].base_level : 0;
    }
    if (!t0 && R.rt.depth) { t0 = R.rt.depth; level = R.rt.has_dview && R.rt.dview.set_levels ? R.rt.dview.base_level : 0; }
    if (t0) {
        uint32_t w = 0, h = 0;
        tex_lsize(t0, (unsigned)MIN(level, 32ul), &w, &h, NULL);
        *tw = w ? (NSUInteger)w : 16384; *th = h ? (NSUInteger)h : 16384;
    } else { *tw = 16384; *th = 16384; }   // no targets: an attachment-less pass can be up to 16384 (bare_dims)
}
// There are pending clears but no draw in the pass: open a pass once to land the clears
static void rp_flush_at(const char *fn, int line) {   // fn:line is the caller (the pass dump's E line names it)
    int pend = R.clear_d || R.clear_s;
    for (int i = 0; i < 8; i++) pend |= R.clear_c[i];
    if (pend && !g_enc && g_cb) rp_begin_ex(1);
    rp_end_at(fn, line);
}
static int scissor_full(const tex_t *t, const view_t *v, int has_v) {
    NSUInteger level = has_v && v->set_levels ? v->base_level : 0;
    uint32_t w, h; tex_lsize(t, (unsigned)MIN(level, 32ul), &w, &h, NULL);
    return !R.has_sc || (R.sc.x <= 0 && R.sc.y <= 0 && (int64_t)R.sc.x + R.sc.w >= (int64_t)w && (int64_t)R.sc.y + R.sc.h >= (int64_t)h);
}
// Scissored zero clear (see OP_CLEAR_COLOR): land pending clears first, then copy from the zero buffer into the scissor rectangle of the attachment's level / slice in the replay stream's copy encoder. Multisample, 3D, depth / compressed formats are not handled (returns 0 and takes the old path)
static void fb_snap_invalidate(uint64_t ser);
static int clear_rect_zero(int i) {
    const tex_t *t = R.rt.color[i]; id<MTLTexture> mt = tex_mtl_replay(t); if (!mt) return 0;
    MTLTextureType tt = mt.textureType;
    if (tt == MTLTextureType2DMultisample || tt == MTLTextureType2DMultisampleArray || tt == MTLTextureType3D || tt == MTLTextureTypeTextureBuffer) return 0;
    size_t bpp = mtl_pf_bytes(mt.pixelFormat); if (!bpp) return 0;
    const view_t *v = &R.rt.cview[i]; int hv = R.rt.has_cview[i];
    NSUInteger lv = hv && v->set_levels ? v->base_level : 0, sl = hv && v->set_layers ? v->min_layer : 0;
    long lw = (long)MAX(mt.width >> lv, 1u), lh = (long)MAX(mt.height >> lv, 1u);
    long x0 = R.sc.x < 0 ? 0 : R.sc.x, y0 = R.sc.y < 0 ? 0 : R.sc.y, x1 = (long)R.sc.x + R.sc.w, y1 = (long)R.sc.y + R.sc.h;
    if (x1 > lw) x1 = lw; if (y1 > lh) y1 = lh;
    if (x1 <= x0 || y1 <= y0) return 1;
    size_t row = (size_t)(x1 - x0) * bpp;
    id<MTLBuffer> zb = zero_buf(row); if (!zb) return 0;   // in pieces of rows, so the zero buffer stays at its 4 MB (tex_zero_fill)
    sub_haz_tex(t, SUB_HAZ_LC); rp_flush();   // waiting clears on this target, then a pending full clear on the same attachment, must land first (oldest first), or they would overwrite this one
    sub_haz_tex(t, SUB_HAZ_RTMD_TEX);
    if (!fam_is_valid(mt)) return 0;   // a compressed family member whose heap holds another size falls through to clear_color_tri/rp_begin_ex_ to sanitize the whole surface
    // A GPU write as a pass's would be (attach): noted for the sparse and use bookkeeping, a side of a compressed-alias pair filled first and copied into its other side after, the
    // rectangle stored into storage the CPU can read (rt_mirror_flush stores a pass's)
    sparse_gpu_wrote(t); tu_wrote(mt); if (!g_enc && g_nbcp) bcp_flush(); tex_t pair; int paired = bcp_before(t, mt, &pair);
    int ua_whole = lv == 0 && x0 == 0 && y0 == 0 && x1 == lw && y1 == lh;
    if (lv == 0 && !ua_whole) ua_before_read(t, mt);
    NVNcopyRegion rr = {(int)x0, (int)y0, 0, (int)(x1 - x0), (int)(y1 - y0), 1};
    long step = MAX(1L, MIN(y1 - y0, (long)(zb.length / row)));
    for (long y = y0; y < y1; y += step) { long n = MIN(step, y1 - y);
        enc_b_copy_buffer_texture(blit(), zb, 0, row, row * (size_t)n, MTLSizeMake((NSUInteger)(x1 - x0), (NSUInteger)n, 1), mt, sl, lv, MTLOriginMake((NSUInteger)x0, (NSUInteger)y, 0)); }
    { id<MTLTexture> whole = mt; while (whole.parentTexture) whole = whole.parentTexture; gsb_store(t, whole, (unsigned)lv, (unsigned)sl, 1, &rr); }
    if (paired) bcp_after_to(t, &pair, (unsigned)lv, (unsigned)sl, &rr);
    if (lv == 0) ua_note_write(t, mt, ua_whole, ua_whole);
    fb_snap_invalidate(t->serial);
    static uint64_t n; if (!n++) MLOG("scissored clear: first case %ldx%ld @%ld,%ld (target %lux%lu level %lu)", x1 - x0, y1 - y0, x0, y0, (unsigned long)mt.width, (unsigned long)mt.height, (unsigned long)lv);
    return 1;
}


// ================= Shaders / descriptor pool / pipelines / draws =================
// Game threads register textures and samplers, the submit thread encodes arguments: lend a waiting submitter's priority to the owner.
// Measurements: docs/reference/frame-rate.md, Registry lock priority inheritance.
static os_unfair_lock g_rmu = OS_UNFAIR_LOCK_INIT;
// Shader map, packed library I/O, NvShader / NvProg, and c1 constant banks live in nvn_shader.m (Layer 2).
#include "nvn_pso_skey.h"
#include "nvn_feedback.h"
static void ad_draw(__unsafe_unretained NvProg *pr);
// Warm-up entry: built in the background, waiting to be taken by the submit thread. vs / fs are strong references (in pso they are only raw pointers, and the background dictionary is released when the task ends)
#define NVN_RT_RANGE_RO_IMPL 1
// Private continuation accepts only B reflection that is explicitly RO; a missing rw on sbuf does not let the default 0 count as proof; does not change the existing reflection / translation chain.
#include "nvn_raytrace_program.inc"
// A draw whose geometry stage has no function (a slice writer that does not fit the vertex shader, prog_fold_gs) runs without it, reaching only the first layer, as before
static uint64_t g_gs_miss_draws;
static __attribute__((noinline, cold)) void draw_gs_check(__unsafe_unretained NvProg *pr) {
    if (pr->gs_miss[0]) { g_gs_miss_draws++; static int m; if (m++ < 8) MLOG("[RED] draw with geometry shader %s, which has no library (vertex %s fragment %s)", pr->gs_miss, pr->sh[0] ? pr->sh[0]->key : "-", pr->sh[1] ? pr->sh[1]->key : "-");
        PD("G %llu draw with geometry shader %s, which has no library", g_stat_pass, pr->gs_miss); }
    __unsafe_unretained NvShader *g = pr->sh[2]; static int n;
    if (g && !g->fn && n++ < 8) MLOG("[RED] geometry shader %s picks the layer from input %d.%c, but vertex shader %s has no layer entry points for it (layer_from %d.%c): the draw reaches only the first layer",
                                    g->key, g->gs_loc, g->gs_comp, pr->sh[0] ? pr->sh[0]->key : "-", pr->sh[0] ? pr->sh[0]->lay_loc : -1, pr->sh[0] && pr->sh[0]->lay_loc >= 0 ? pr->sh[0]->lay_comp : '-');
}
static void up_mfx_read_color(NvShader *cs, const prog_t *p, unsigned st);
static const prog_t *g_pg_lp; static uint64_t g_pg_lser, g_pg_lgen; static NvProg *g_pg_lpr;   // prog_get's last result: same object, same serial and unchanged serial table means it is used directly
// The program's object, as a plain pointer (prog_get): a function that returns an object hands it over retained-and-autoreleased whatever qualifier its return type has, two
// runtime calls at each of the calls every draw makes; the serial table and lpr hold the object
#define prog_get(cp) ((__bridge NvProg *)prog_get_ref(cp))
static void *prog_get_ref(const prog_t *cp);
// PROG_GET: draw_'s per-draw form, the last result compared inline and prog_get_ref called only on a change
static inline void *prog_fast(const prog_t *p) { return p && p == g_pg_lp && p->serial == g_pg_lser && g_prog_ser_gen == g_pg_lgen ? (__bridge void *)g_pg_lpr : NULL; }
static inline void *prog_get_v(const prog_t *p) { void *f = prog_fast(p); return f ? f : prog_get_ref(p); }
#define PROG_GET(p) ((__bridge NvProg *)prog_get_v(p))   // into an __unsafe_unretained variable: no retain, release or autorelease
static void cs_ro_publish(uint64_t serial, __unsafe_unretained NvProg *pr) {
    if (!serial || !pr || pr->cs_ro_pub) return;
    pr->cs_ro_pub = 1;
    NvShader *cs = pr->sh[5];
    if (!cs) return;
    uint32_t ro = 0, wr = 0;
    int ind_rw = 0;
    for (int i = 0; i < cs->rf.nb; i++) {
        const nvn_rbind *b = &cs->rf.b[i];
        if ((b->kind == NVN_RB_GMEM || b->kind == NVN_RB_SBUFU || b->kind == NVN_RB_SBUFQ) && b->rw) { ind_rw = 1; continue; }
        if (b->kind != NVN_RB_SBUFP || b->reg >= 16) continue;
        if (b->rw && !(cs->sb_ro >> b->reg & 1)) wr |= 1u << b->reg;
        else ro |= 1u << b->reg;
    }
    mtl_cs_sb_learn(serial, ind_rw ? 0 : (ro & ~wr), wr);
}
static void *prog_get_ref(const prog_t *cp) {   // Called only on the submit thread
    prog_t *p = (prog_t *)cp;
    if (!p) return NULL;   // no program bound: nil, as the callers that test S.prog first get (draw_'s passdump line tests it, the lines after it did not)
    uint64_t gen = g_prog_ser_gen;
    if (p == g_pg_lp && p->serial == g_pg_lser && gen == g_pg_lgen && g_pg_lpr) return (__bridge void *)g_pg_lpr;
    __unsafe_unretained NvProg *have = p->serial ? serial_get(p->serial) : nil;
    if (!have && !p->nstage && p->serial) have = rtp_restore(p->serial);
    if (have) { g_pg_lp = p; g_pg_lser = p->serial; g_pg_lgen = gen; g_pg_lpr = have; return (__bridge void *)have; }
    shmap_load();
    NvProg *o = [NvProg new];
    int zero = program_depth_zero(p);
    for (unsigned i = 0; i < p->nstage; i++) {
        // Key = sha256(first 0x880 bytes of the control section + code area): many of Mario's shaders share a control section but differ in code (dm/gfx/tools/shader_split.py). It was computed at SetShaders (hle_nvn.c): by now the game may have freed the control section
        uint8_t md[8]; if (!prog_key(p, i, md)) MDIE("program stage %u has no shader key", i);
        NSString *k = [NSString stringWithFormat:@"%02x%02x%02x%02x%02x%02x%02x%02x", md[0], md[1], md[2], md[3], md[4], md[5], md[6], md[7]];
        NSString *stage = shader_stage(k);
        if (!stage) {   // Not in the package: look up the compute kernels embedded in the main body (nvn_builtin.h)
            NvShader *b = builtin_get(k.UTF8String);
            if (b) { o->sh[5] = b; o->stages |= (uint8_t)(1u << 5); continue; }
            o->stages |= PROG_ST_UNKNOWN;
            MLOG("[RED] shader %s is not in the shader map (DM_NVN_SHDUMP=directory saves its control section and code area)", k.UTF8String);
            // DM_NVN_SHDUMP=directory: shaders missing from the map are saved as <key>.ctl (the control section's key bytes) and <key>.code (code area, nvn_ctl_lens), to trace their source / add them to the map offline
            static const char *shd; static int shd_init; if (!shd_init) { shd = getenv("DM_NVN_SHDUMP"); shd_init = 1; if (shd && *shd) mkdir(shd, 0777); }   // create the dump folder: a missing one made every fopen fail silently
            if (shd) { char path[1024]; FILE *f; uint32_t ncode, nctl; nvn_ctl_lens(p->sd[i].control, &nctl, &ncode);   // with SHDUMP set the control section is the host's copy
                snprintf(path, sizeof path, "%s/%s.ctl", shd, k.UTF8String); if ((f = fopen(path, "wb"))) { fwrite(p->sd[i].control, 1, nctl, f); fclose(f); }
                snprintf(path, sizeof path, "%s/%s.code", shd, k.UTF8String);
                if (p->sd[i].data && ncode && ncode < (1u << 24) && (f = fopen(path, "wb"))) { fwrite((const void *)(uintptr_t)p->sd[i].data, 1, ncode, f); fclose(f); } }
            continue;
        }
        int st = stage_of(stage);
        if (st >= 6) MDIE("[RED] ray-tracing modules require a ray-tracing program builder");
        o->stages |= prog_stage_bit(stage);
        NvShader *sh = st >= 0 ? shader_get_z([k stringByAppendingString:@"_b"], st, zero) : nil;
        if (sh) o->sh[st] = sh; else { MLOG("[RED] shader %s (%s) failed to load: build the shaders with dm/gfx/tools/dmsh_build.py first", k.UTF8String, stage.UTF8String); shader_missing_note(k.UTF8String); }
        if (sh && st == 5) up_mfx_read_color(sh, p, i);
        if (!sh && st == 2) strlcpy(o->gs_miss, k.UTF8String, sizeof o->gs_miss);
    }
    prog_fold_gs(o);   // a slice-writing geometry shader: the vertex shader's layer entry points instead
    if (p->serial && o->sh[5]) cs_ro_publish(p->serial, o);
    if (p->serial) { prog_serial_put(p->serial, o); return (__bridge void *)o; }   // the serial table holds it
    return (void *)CFAutorelease(CFBridgingRetain(o));   // a program with no serial: alive until the caller's pool drains, as a returned object was
}
// Stage mask of a program without loading shader libraries: reads a resolved NvProg (or its sh[] for synthetic test objects) or the shader map alone,
// so OP_BIND_PROGRAM and lookahead state walks (fsm_plan, cs_hoist_try, pso_predict_rest) never trigger shader_get or warm_start.
static uint8_t prog_stage_mask(const prog_t *p) {
    if (!p) return 0;
    typedef struct { uint64_t ser, gen; uint8_t mask; } smc_ent;
    static smc_ent smc[256];
    uint64_t ser = p->serial, gen = g_prog_ser_gen;
    unsigned h = (unsigned)ser & 255u;
    if (ser && smc[h].ser == ser && smc[h].gen == gen) return smc[h].mask;
    __unsafe_unretained NvProg *o = ser ? serial_get(ser) : nil;
    if (o) {
        if (o->stages) { smc[h] = (smc_ent){ser, gen, o->stages}; return o->stages; }
        uint8_t m = 0;
        for (int st = 0; st < 6; st++) if (o->sh[st]) m |= (uint8_t)(1u << st);
        if (o->sh[4] && o->sh[4]->mesh_kind == 2) m |= PROG_ST_MESH;
        return m;
    }
    if (!p->nstage) return 0;
    shmap_read_once();
    uint8_t m = 0;
    unsigned n = p->nstage < 6 ? p->nstage : 6;
    for (unsigned i = 0; i < n; i++) {
        uint8_t md[8];
        if (!prog_key(p, i, md)) { m |= PROG_ST_UNKNOWN; continue; }
        char hx[17];
        snprintf(hx, sizeof hx, "%02x%02x%02x%02x%02x%02x%02x%02x", md[0], md[1], md[2], md[3], md[4], md[5], md[6], md[7]);
        NSString *stage = shader_stage(@(hx));
        if (stage) m |= prog_stage_bit(stage);
        else m |= builtin_has(hx) ? (uint8_t)(1u << 5) : (uint8_t)PROG_ST_UNKNOWN;
    }
    if (ser) smc[h] = (smc_ent){ser, gen, m};
    return m;
}
// The submit thread reads the switch lock-free (before g_sub_mu) and latches it for the job.
int mtl_sub_stream_on(void) {
    static _Atomic int mode = -1;
    int m = atomic_load_explicit(&mode, memory_order_acquire);
    if (__builtin_expect(m < 0, 0)) {
        m = getenv("DM_NVN_CAPTURE") ? 0 : sw_mode("DM_NVN_SUB_STREAM", 1);
        atomic_store_explicit(&mode, m, memory_order_release);
    }
    return sw_on(m);
}
// A submitted descriptor and a queue binding pin the program by its serial (own_prog_pin; mtl_prog_release and mtl_prog_unpin are nvn_owner.m's)
// Replay can resolve a program from the owned serial and shader keys.
void mtl_prog_snapshot_pin(prog_t *copy,const prog_t *source) {
    *copy=*source;
    if(!source->serial) MDIE("cannot retain a program without an initialization serial");
    own_prog_pin(source->serial);
}
void mtl_prog_snapshot(prog_t *copy,const prog_t *source) {
    mtl_prog_snapshot_pin(copy,source);   // pin before prog_get so serial_put on a retired serial keeps its retired state
    (void)prog_get(copy);
}

#include "nvn_descriptors.inc"
#include "nvn_args.inc"
#include "nvn_pass_lookahead.inc"
#include "nvn_pass_feedback.inc"
#include "nvn_draw_expand.inc"
#include "nvn_feedback.inc"

static int g_skip_fs_n = -1;
static __attribute__((noinline, cold)) int skip_fs_draw_slow(__unsafe_unretained NvProg *pr);
static inline int skip_fs_draw(__unsafe_unretained NvProg *pr) {   // DM_NVN_SKIP_FS (diagnostic), also for task / mesh draws
    if (__builtin_expect(g_skip_fs_n == 0 && g_ub_n == 0, 1)) return 0;
    return skip_fs_draw_slow(pr);
}
// While the open pass carries extra trailing targets beyond R.rt (g_rt_sub), a draw must neither write nor read them.
// Check the full program (including task/mesh/geometry stages before draw_() swaps in a synthetic raster program).
static void rt_sub_check(NvProg *pr) {
    if (!g_rp.rt_sub || !g_enc) return;
    int n = rt_ncolor(&R.rt);
    if (n < 0) n = 0;
    int has_extra_color = rt_ncolor(&g_rp.rt_super) > n;
    int has_extra_depth = !R.rt.depth && g_rp.rt_super.depth != NULL;
    NvShader *fs = pr && !S.rast_discard ? pr->sh[1] : nil;
    const char *why = NULL;
    if (has_extra_color && fs && (!fs->rf.color_known || fs->rf.color_mask >> n)) why = "writes past the game's targets";
    else if (has_extra_color && fs && lop_on()) why = "uses a logic operation";
    else if (has_extra_color || has_extra_depth) {
        p_set_rt keep = R.rt, x = g_rp.rt_super;
        for (int k = 0; k < n; k++) x.color[k] = NULL;
        if (!has_extra_depth) { x.depth = NULL; x.has_dview = 0; }
        R.rt = x; g_samples_fb_left = 2;
        if (draw_samples_rt(pr)) why = "reads one of the pass's other targets";
        g_samples_fb_left = 0; R.rt = keep;
    }
    if (why) { PD("M %llu leading-target continuation ends: the draw %s (%s)", g_stat_pass, why, g_dsr_why ?: "-"); rp_end(); }
}
static void lc_push(void); static void lc_resolve_stage(NvShader *sh, int st); static int lc_stage_conflicts(NvShader *sh, int st);
#include "nvn_geometry.inc"
static int geo_drawing(void) { return g_geo_program != nil || g_geo_mesh.on; }
static int mtk_drawing(void) { return g_mtk.on; }
#include "nvn_tess.inc"   // patches: vertex capture -> hull kernel -> domain as the vertex stage
#include "nvn_wline.inc"   // lines wider than a pixel: a quad per segment
// Host-visible strips, including DrawArrays, share the expansion with the
// per-vertex mesh fallback. The draw applies first/base vertex after assembly.
static uint32_t quad_strip_expand_cpu(const p_draw *dw, const p_draw_idx *di, const uint8_t *src, uint64_t *gpu) {
    if (!dw && !di) return 0;
    uint32_t n = dw ? (uint32_t)dw->count : (uint32_t)di->count;
    size_t cap = trst_capacity(8, n);
    if (!cap) return 0;
    __unsafe_unretained id<MTLBuffer> buf;
    arena_at at = arena_take_u((cap * 4 + 15) & ~(size_t)15, &buf);
    *gpu = at.gpu;
    return nvn_expand_primitive((uint32_t *)(void *)at.cpu, src, n, di ? 1u << di->itype : 0, 8, di && S.restart.on, S.restart.index);
}
static uint32_t quad_strip_cpu(const p_draw *dw, const p_draw_idx *di, uint64_t *gpu) {
    const uint8_t *src = di ? index_cpu_view_(di, 1) : NULL;
    if (di && !src) {
        RED_ONCE(204, "quad strip: cannot read or convert indices at %#llx", (unsigned long long)di->ibuf);
        return 0;
    }
    return quad_strip_expand_cpu(dw, di, src, gpu);
}
#include "nvn_pv_mesh.inc"   // pre-Apple10 LDTRAM per-vertex attributes: single-pass Metal 3 mesh fallback
static int pv_mesh_drawing(void) { return g_pvm.on; }

// Lazy clears. A set of targets that gets only clears before the game sets other targets used to open a pass just to land them (rp_flush), storing the cleared attachments, and the next
// pass that attached them loaded them back. Breath of the Wild clears its G-buffer one target at a time (depth with the lighting target, then albedo, normals, the fourth), then attaches all
// five: four passes stored 27 MB of cleared memory at 1600x900 and the G-buffer pass loaded it again. Fire Emblem Fortune's Weave clears its 7-attachment G-buffer/depth/lighting set before
// shadow maps and clears 9 bloom pyramid targets up front before drawing them one by one. Such clears wait in g_lc: the next pass that attaches the same subresource through the same view
// takes the clear as its load action, while clears of unrelated textures keep waiting across passes, compute dispatches, texture copies and counter ops until a draw, dispatch, copy,
// overlapping render target or submission end actually touches them (or a full overwrite by a newer clear or whole-surface copy discards them). Every pass that opens takes or lands any
// waiting clear that touches or aliases its attachments (rp_begin_ex_ calls lc_take_rt), draws inside an open pass check for reads/aliases of waiting clears (ending the pass to land only
// the conflicting clears first), and a scissored zero clear copied into its rectangle (clear_rect_zero) lands clears overlapping its target first: they are older than whatever the pass or
// copy writes.
// DM_NVN_LAZY_CLEAR=0 turns lazy clears off.
typedef struct {
    p_set_rt rt;
    tex_t ctex[8], dtex;   // owned snapshots so pointers outlive later SetRenderTargets / command memory
    uint8_t clear_c[8]; MTLClearColor cc[8]; uint64_t clear_c_bar[8];
    uint8_t clear_d, clear_s; double cd; uint32_t cs; uint64_t bar;
} lc_group;
enum { LC_MAX = 64 };
static lc_group g_lc[LC_MAX];   // g_nlc of them wait
static uint64_t g_lc_gen = 1;   // bumped on every mutation to g_lc (negative cache key for lc_resolve_stage_ex)
static uint64_t g_lc_meta_gen, g_lc_ser_min, g_lc_ser_max, g_lc_lo, g_lc_hi;
static int g_lc_any_mem, g_lc_bad_mem;
static void lc_meta_sync(void) {
    if (g_lc_meta_gen == g_lc_gen) return;
    g_lc_meta_gen = g_lc_gen;
    uint64_t smin = UINT64_MAX, smax = 0, lo = UINT64_MAX, hi = 0;
    int any_mem = 0, bad_mem = 0;
    for (int gi = 0; gi < g_nlc; gi++) {
        const lc_group *g = &g_lc[gi];
        for (int i = 0; i < 9; i++) {
            const tex_t *t = i < 8 ? (g->clear_c[i] ? g->rt.color[i] : NULL) : ((g->clear_d || g->clear_s) ? g->rt.depth : NULL);
            if (!t) continue;
            if (t->serial < smin) smin = t->serial;
            if (t->serial > smax) smax = t->serial;
            if (t->mem) {
                any_mem = 1;
                uint64_t x = (uint64_t)t->mem;
                if (!t->L.size || t->L.size > UINT64_MAX - x) bad_mem = 1;
                else {
                    if (x < lo) lo = x;
                    if (x + t->L.size > hi) hi = x + t->L.size;
                }
            }
        }
    }
    g_lc_ser_min = smin; g_lc_ser_max = smax;
    g_lc_lo = lo; g_lc_hi = hi;
    g_lc_any_mem = any_mem; g_lc_bad_mem = bad_mem;
}
static uint64_t g_lc_taken, g_lc_landed;   // clears a later pass took as its load action / clear-only passes still opened for them (the residency set line)
void mtl_lc_stats(uint64_t *taken, uint64_t *landed) { *taken = g_lc_taken; *landed = g_lc_landed; }
static int lc_on(void) {
    static int v = -1;
    if (v < 0) {
        const char *e = getenv("DM_NVN_LAZY_CLEAR");
        v = !(e && !strcmp(e, "0"));
        if (!v) MLOG("DM_NVN_LAZY_CLEAR=0: clears with no draw open a pass of their own as before");
    }
    return v;
}
static void lc_fixup_ptrs(lc_group *g) {
    for (int i = 0; i < 8; i++) g->rt.color[i] = g->clear_c[i] ? &g->ctex[i] : NULL;
    g->rt.depth = (g->clear_d || g->clear_s) ? &g->dtex : NULL;
}
static int lc_group_any(const lc_group *g) {
    if (g->clear_d || g->clear_s) return 1;
    for (int i = 0; i < 8; i++) if (g->clear_c[i]) return 1;
    return 0;
}
static int g_lc_iter, g_lc_need_compact;   // active g_lc[] loops defer compaction until the outermost loop ends so re-entrant landing (gpu_read_wait) cannot shift indices mid-scan
static void lc_compact(void) {
    if (g_lc_iter) { g_lc_need_compact = 1; g_lc_gen++; return; }
    g_lc_need_compact = 0;
    int w = 0;
    for (int r = 0; r < g_nlc; r++) if (lc_group_any(&g_lc[r])) {
        if (w != r) g_lc[w] = g_lc[r];
        lc_fixup_ptrs(&g_lc[w]);
        w++;
    }
    g_nlc = w;
    g_lc_gen++;
}
static inline void lc_iter_end(int any) {
    g_lc_iter--;
    if (!g_lc_iter && (any || g_lc_need_compact)) lc_compact();
}
static uint32_t rt_view_layers(const tex_t *t, const view_t *v, int has_v, int lv, int sl) {
    uint32_t all = t->d.target == NVN_TEXTURE_TARGET_3D ? MAX(t->d.depth >> lv, 1u)
        : (t->d.target == NVN_TEXTURE_TARGET_2D_ARRAY || t->d.target == NVN_TEXTURE_TARGET_2D_MULTISAMPLE_ARRAY ||
           t->d.target == NVN_TEXTURE_TARGET_CUBEMAP_ARRAY) ? MAX(t->d.depth, 1u)
        : t->d.target == NVN_TEXTURE_TARGET_CUBEMAP ? 6u
        : t->d.target == NVN_TEXTURE_TARGET_1D_ARRAY ? MAX(t->d.height, 1u) : 1u;
    uint32_t n = all > (uint32_t)sl ? all - (uint32_t)sl : 1u;
    if (has_v) {
        if (v->set_target) {
            if (v->target == NVN_TEXTURE_TARGET_1D || v->target == NVN_TEXTURE_TARGET_2D ||
                v->target == NVN_TEXTURE_TARGET_2D_MULTISAMPLE || v->target == NVN_TEXTURE_TARGET_RECTANGLE) return 1u;
            if (v->target == NVN_TEXTURE_TARGET_CUBEMAP) n = MIN(n, 6u);
        }
        if (v->set_layers && v->nlayers) n = MIN(n, v->nlayers);
    }
    return MAX(n, 1u);
}
static int lc_same(const p_set_rt *a, int ka, const p_set_rt *b, int kb) {   // the same subresource through the same attachment format and layer count (k = 8: depth / stencil)
    uint64_t s1, s2; int l1, l2, x1, x2; rt_sub(a, ka, &s1, &l1, &x1); rt_sub(b, kb, &s2, &l2, &x2);
    if (!s1 || s1 != s2 || l1 != l2 || x1 != x2) return 0;
    const tex_t *t1 = ka == 8 ? a->depth : a->color[ka], *t2 = kb == 8 ? b->depth : b->color[kb];
    int h1 = ka == 8 ? a->has_dview : a->has_cview[ka], h2 = kb == 8 ? b->has_dview : b->has_cview[kb];
    const view_t *v1 = ka == 8 ? &a->dview : &a->cview[ka], *v2 = kb == 8 ? &b->dview : &b->cview[kb];
    uint32_t f1 = h1 && v1->set_format ? v1->format : t1->d.format;
    uint32_t f2 = h2 && v2->set_format ? v2->format : t2->d.format;
    return f1 == f2 && rt_view_layers(t1, v1, h1, l1, x1) == rt_view_layers(t2, v2, h2, l2, x2);
}
// Whether two render-target bindings can touch the same pixels or storage: disjoint mip levels or layer ranges of the exact same texture object (same serial) never overlap, while
// distinct texture objects fall back to whole-texture storage overlap.
static int lc_rt_overlap(const p_set_rt *a, int ka, const p_set_rt *b, int kb) {
    const tex_t *t1 = ka == 8 ? a->depth : a->color[ka], *t2 = kb == 8 ? b->depth : b->color[kb];
    if (!t1 || !t2) return 0;
    uint64_t s1, s2; int l1, l2, x1, x2; rt_sub(a, ka, &s1, &l1, &x1); rt_sub(b, kb, &s2, &l2, &x2);
    if (s1 && s1 == s2) {
        if (l1 != l2) return 0;
        int h1 = ka == 8 ? a->has_dview : a->has_cview[ka], h2 = kb == 8 ? b->has_dview : b->has_cview[kb];
        const view_t *v1 = ka == 8 ? &a->dview : &a->cview[ka], *v2 = kb == 8 ? &b->dview : &b->cview[kb];
        uint32_t n1 = rt_view_layers(t1, v1, h1, l1, x1), n2 = rt_view_layers(t2, v2, h2, l2, x2);
        return (uint32_t)x1 < (uint32_t)x2 + n2 && (uint32_t)x2 < (uint32_t)x1 + n1;
    }
    return tex_storage_overlap(t1, t2);
}
static inline int cc_view_whole(const tex_t *t, const view_t *v, int has_v) {
    if (!has_v) return 1;
    if (v->set_levels && v->base_level != 0) return 0;
    if (v->set_layers && v->min_layer != 0) return 0;
    if (v->set_format && v->format != t->d.format) return 0;
    if (v->set_target && v->target != t->d.target) return 0;
    return 1;
}
static int lc_group_clean_noop(const lc_group *g) {
    if (!g_cb || !lc_group_any(g)) return 1;
    if (g->clear_d || g->clear_s) {
        const tex_t *dt = g->rt.depth;
        if (!dt || !cc_view_whole(dt, &g->rt.dview, g->rt.has_dview)) return 0;
        id<MTLTexture> mt = tex_get(dt->serial);
        if (!obj_is_tex(mt) || !ds_cc_elig(mt) || !fam_is_valid(mt)) return 0;
        ds_cc_ent *ce = ds_cc_find(mt, 0);
        if (!ce) return 0;
        if (g->clear_d && (!ce->d_ok || ce->dval != g->cd || ce->d_dw || ce->d_dh)) return 0;
        if (g->clear_s && (!ce->s_ok || ce->sval != g->cs || ce->s_dw || ce->s_dh)) return 0;
    }
    for (int i = 0; i < 8; i++) {
        if (!g->clear_c[i]) continue;
        const tex_t *ct = g->rt.color[i];
        if (!ct || !cc_view_whole(ct, &g->rt.cview[i], g->rt.has_cview[i])) return 0;
        id<MTLTexture> mt = tex_get(ct->serial);
        if (!obj_is_tex(mt) || bcrt_is(mt) || !col_cc_elig(mt) || !fam_is_valid(mt)) return 0;
        col_cc_ent *ce = col_cc_find(mt, 0);
        if (!ce || !ce->ok || !col_cc_eq(ce->cc, g->cc[i])) return 0;
    }
    return 1;
}
static void lc_land_group(const lc_group *g) {
    if (!g_cb || !lc_group_any(g) || lc_group_clean_noop(g)) return;
    if (g_enc) rp_end();
    typeof(R) save = R;
    g_lc_landing++;
    R.rt = g->rt; R.has_rt = 1; R.dup_prefer = 0; memcpy(R.clear_c, g->clear_c, sizeof R.clear_c); memcpy(R.cc, g->cc, sizeof R.cc);
    for (int i = 0; i < 8; i++) R.clear_c_bar[i] = g->clear_c[i] ? (g->clear_c_bar[i] ? g->clear_c_bar[i] : g->bar + 1) : 0;
    R.clear_d = g->clear_d; R.clear_s = g->clear_s; R.cd = g->cd; R.cs = g->cs;
    rp_begin_ex(1); rp_end(); g_lc_landed++;
    g_lc_landing--;
    R = save;
}
static void lc_land_sub(int gi, uint8_t cmask, int land_ds) {
    lc_group *g = &g_lc[gi];
    uint8_t cm = 0;
    for (int i = 0; i < 8; i++) if ((cmask & (1u << i)) && g->clear_c[i]) cm |= (uint8_t)(1u << i);
    int ld = land_ds && g->clear_d, ls = land_ds && g->clear_s;
    if (!cm && !ld && !ls) return;
    lc_group sub = *g;
    for (int i = 0; i < 8; i++) {
        if (cm & (1u << i)) g->clear_c[i] = 0;
        else sub.clear_c[i] = 0;
    }
    if (ld) g->clear_d = 0; else sub.clear_d = 0;
    if (ls) g->clear_s = 0; else sub.clear_s = 0;
    lc_fixup_ptrs(&sub);
    lc_fixup_ptrs(g);
    g_lc_gen++;
    lc_land_group(&sub);
}
static size_t lc_color_bpp(const lc_group *g, int j) {
    const tex_t *t = g->rt.color[j];
    if (!t) return 0;
    uint32_t fmt = g->rt.has_cview[j] && g->rt.cview[j].set_format ? g->rt.cview[j].format : t->d.format;
    uint32_t vpf = 0; uint8_t swz[4];
    if (!nvn_fmt_to_mtl(fmt, &vpf, swz) || !vpf) return 0;
    return mtl_pf_block_bytes((MTLPixelFormat)vpf);
}
static int lc_group_dim(const lc_group *g, uint32_t *bw, uint32_t *bh, uint32_t *bsmp, size_t *cbytes) {
    uint32_t w = 0, h = 0, smp = 0; size_t pb = 0; int any = 0;
    for (int j = 0; j < g->rt.n && j < 8; j++) {
        if (!g->clear_c[j]) continue;
        const tex_t *t = g->rt.color[j];
        if (!t || t->d.target == NVN_TEXTURE_TARGET_3D ||
            (g->rt.has_cview[j] && g->rt.cview[j].set_layers && g->rt.cview[j].nlayers > 1)) return 0;
        uint32_t tw = 0, th = 0;
        unsigned lv = g->rt.has_cview[j] && g->rt.cview[j].set_levels ? g->rt.cview[j].base_level : 0;
        tex_lsize(t, MIN(lv, 32u), &tw, &th, NULL);
        uint32_t ts = MAX(t->d.samples, 1u);
        size_t bpp = lc_color_bpp(g, j);
        if (!tw || !th || !bpp || pb + bpp > 32) return 0;
        if (any && (tw != w || th != h || ts != smp)) return 0;
        w = tw; h = th; smp = ts; pb += bpp; any = 1;
    }
    if (g->clear_d || g->clear_s) {
        const tex_t *t = g->rt.depth;
        if (!t || t->d.target == NVN_TEXTURE_TARGET_3D ||
            (g->rt.has_dview && g->rt.dview.set_layers && g->rt.dview.nlayers > 1)) return 0;
        uint32_t tw = 0, th = 0;
        unsigned lv = g->rt.has_dview && g->rt.dview.set_levels ? g->rt.dview.base_level : 0;
        tex_lsize(t, MIN(lv, 32u), &tw, &th, NULL);
        uint32_t ts = MAX(t->d.samples, 1u);
        if (!tw || !th) return 0;
        if (any && (tw != w || th != h || ts != smp)) return 0;
        w = tw; h = th; smp = ts; any = 1;
    }
    if (!any) return 0;
    *bw = w; *bh = h; *bsmp = smp; *cbytes = pb;
    return 1;
}
static int lc_groups_overlap(const lc_group *a, const lc_group *b) {
    for (int i = 0; i < 8; i++) {
        if (!a->clear_c[i] || !a->rt.color[i]) continue;
        for (int j = 0; j < 8; j++) if (b->clear_c[j] && b->rt.color[j] && (a->rt.color[i]->serial == b->rt.color[j]->serial || tex_storage_overlap(a->rt.color[i], b->rt.color[j]))) return 1;
        if ((b->clear_d || b->clear_s) && b->rt.depth && (a->rt.color[i]->serial == b->rt.depth->serial || tex_storage_overlap(a->rt.color[i], b->rt.depth))) return 1;
    }
    if ((a->clear_d || a->clear_s) && a->rt.depth) {
        for (int j = 0; j < 8; j++) if (b->clear_c[j] && b->rt.color[j] && (a->rt.depth->serial == b->rt.color[j]->serial || tex_storage_overlap(a->rt.depth, b->rt.color[j]))) return 1;
        if ((b->clear_d || b->clear_s) && b->rt.depth && (a->rt.depth->serial == b->rt.depth->serial || tex_storage_overlap(a->rt.depth, b->rt.depth))) return 1;
    }
    return 0;
}
// Batch-land an array of lc_group entries, oldest first, merging compatible non-overlapping color and depth/stencil clears of matching size/samples into one render pass.
static void lc_land_batch(lc_group *groups, int n) {
    if (!n) return;
    uint8_t done[LC_MAX]; memset(done, 0, (size_t)n);
    for (int gi = 0; gi < n; gi++) lc_fixup_ptrs(&groups[gi]);
    for (int gi = 0; gi < n; gi++) {
        if (done[gi]) continue;
        done[gi] = 1;
        lc_group cur = groups[gi]; lc_fixup_ptrs(&cur);
        uint32_t bw = 0, bh = 0, bsmp = 0; size_t pixel_bytes = 0;
        if (lc_group_dim(&cur, &bw, &bh, &bsmp, &pixel_bytes)) {
            int cur_has_ds = cur.clear_d || cur.clear_s || cur.rt.depth != NULL;
            // Compact cur's cleared colors to slots 0..nc-1 so merged colors fill consecutive slots.
            int nc = 0;
            for (int j = 0; j < cur.rt.n && j < 8; j++) {
                if (!cur.clear_c[j] || !cur.rt.color[j]) continue;
                if (j != nc) {
                    cur.ctex[nc] = cur.ctex[j]; cur.rt.color[nc] = &cur.ctex[nc];
                    cur.rt.has_cview[nc] = cur.rt.has_cview[j]; cur.rt.cview[nc] = cur.rt.cview[j];
                    cur.clear_c[nc] = cur.clear_c[j]; cur.cc[nc] = cur.cc[j];
                    cur.clear_c_bar[nc] = cur.clear_c_bar[j];
                    cur.clear_c[j] = 0; cur.rt.color[j] = NULL;
                }
                nc++;
            }
            cur.rt.n = nc;
            for (int k = gi + 1; k < n && (cur.rt.n < 8 || !cur_has_ds); k++) {
                if (done[k]) continue;
                const lc_group *nx = &groups[k];
                int nx_has_ds = nx->clear_d || nx->clear_s;
                if (nx_has_ds && cur_has_ds) continue;
                int nx_nc = 0;
                for (int j = 0; j < nx->rt.n && j < 8; j++) if (nx->clear_c[j] && nx->rt.color[j]) nx_nc++;
                if (cur.rt.n + nx_nc > 8) continue;
                uint32_t nw = 0, nh = 0, nsmp = 0; size_t add_bytes = 0;
                if (!lc_group_dim(nx, &nw, &nh, &nsmp, &add_bytes)) continue;
                if (nw != bw || nh != bh || nsmp != bsmp || pixel_bytes + add_bytes > 32) continue;
                if (lc_groups_overlap(&cur, nx)) continue;
                int blocked = 0;
                for (int m = gi + 1; m < k && !blocked; m++)
                    if (!done[m] && lc_groups_overlap(&groups[m], nx)) blocked = 1;
                if (blocked) continue;
                for (int j = 0; j < nx->rt.n && j < 8; j++) {
                    if (!nx->clear_c[j] || !nx->rt.color[j]) continue;
                    int d = cur.rt.n++;
                    cur.ctex[d] = nx->ctex[j]; cur.rt.color[d] = &cur.ctex[d];
                    cur.rt.has_cview[d] = nx->rt.has_cview[j]; cur.rt.cview[d] = nx->rt.cview[j];
                    cur.clear_c[d] = nx->clear_c[j]; cur.cc[d] = nx->cc[j];
                    cur.clear_c_bar[d] = nx->clear_c_bar[j];
                }
                if (nx_has_ds) {
                    cur.dtex = nx->dtex; cur.rt.depth = &cur.dtex;
                    cur.rt.has_dview = nx->rt.has_dview; cur.rt.dview = nx->rt.dview;
                    cur.clear_d = nx->clear_d; cur.clear_s = nx->clear_s;
                    cur.cd = nx->cd; cur.cs = nx->cs;
                    cur_has_ds = 1;
                }
                pixel_bytes += add_bytes;
                if (nx->bar > cur.bar) cur.bar = nx->bar;
                done[k] = 1;
            }
        }
        lc_land_group(&cur);
    }
}
// Land every waiting clear, oldest first, batching compatible non-overlapping color and depth/stencil clears of matching size/samples into one render pass
static __attribute__((noinline)) void lc_land(void) {
    if (!g_nlc) return;
    int n = g_nlc;
    lc_group *arr = malloc((size_t)n * sizeof *arr);
    if (!arr) MDIE("lazy clear: out of memory");
    int nb = 0;
    for (int gi = 0; gi < n; gi++) if (lc_group_any(&g_lc[gi])) arr[nb++] = g_lc[gi];
    g_nlc = 0; g_lc_need_compact = 0; g_lc_gen++;
    if (nb) lc_land_batch(arr, nb);
    free(arr);
}
static int lc_overlaps_tex(const tex_t *t) {
    if (!g_nlc || !t) return 0;
    for (int gi = 0; gi < g_nlc; gi++) {
        const lc_group *g = &g_lc[gi];
        for (int i = 0; i < 8; i++) if (g->clear_c[i] && tex_storage_overlap(g->rt.color[i], t)) return 1;
        if ((g->clear_d || g->clear_s) && tex_storage_overlap(g->rt.depth, t)) return 1;
    }
    return 0;
}
static void lc_land_tex(const tex_t *t) {
    if (!g_nlc || !t) return;
    int any = 0;
    g_lc_iter++;
    for (int gi = 0; gi < g_nlc; gi++) {
        const lc_group *g = &g_lc[gi];
        uint8_t cm = 0; int lds = 0;
        for (int i = 0; i < 8; i++) if (g->clear_c[i] && tex_storage_overlap(g->rt.color[i], t)) cm |= (uint8_t)(1u << i);
        if ((g->clear_d || g->clear_s) && tex_storage_overlap(g->rt.depth, t)) lds = 1;
        if (cm || lds) { lc_land_sub(gi, cm, lds); any = 1; }
    }
    lc_iter_end(any);
}
static int lc_has_before_bar(void) {
    for (int gi = 0; gi < g_nlc; gi++) {
        const lc_group *g = &g_lc[gi];
        for (int i = 0; i < 8; i++) if (g->clear_c[i]) {
            uint64_t b = g->clear_c_bar[i] ? g->clear_c_bar[i] - 1 : g->bar;
            if (b != g_fb_bar) return 1;
        }
        if ((g->clear_d || g->clear_s) && g->bar != g_fb_bar) return 1;
    }
    return 0;
}
static __attribute__((noinline)) void lc_land_before_bar(void) {
    if (!g_nlc) return;
    lc_group *arr = NULL; int nb = 0, cap = g_nlc;
    for (int gi = 0; gi < g_nlc; gi++) {
        lc_group *g = &g_lc[gi];
        uint8_t cm = 0; int lds = 0;
        for (int i = 0; i < 8; i++) if (g->clear_c[i]) {
            uint64_t b = g->clear_c_bar[i] ? g->clear_c_bar[i] - 1 : g->bar;
            if (b != g_fb_bar) cm |= (uint8_t)(1u << i);
        }
        if ((g->clear_d || g->clear_s) && g->bar != g_fb_bar) lds = 1;
        if (!cm && !lds) continue;
        if (!arr) { arr = malloc((size_t)cap * sizeof *arr); if (!arr) MDIE("lazy clear: out of memory"); }
        lc_group sub = *g;
        for (int i = 0; i < 8; i++) {
            if (cm & (1u << i)) g->clear_c[i] = 0;
            else sub.clear_c[i] = 0;
        }
        if (lds) { g->clear_d = 0; g->clear_s = 0; }
        else { sub.clear_d = 0; sub.clear_s = 0; }
        lc_fixup_ptrs(g);
        if (nb < cap) arr[nb++] = sub;
    }
    if (nb) {
        lc_compact();
        lc_land_batch(arr, nb);
    }
    free(arr);
}
static int lc_storage_backed(const tex_t *t) {
    return t && (tex_from_storage(t) || gsb_target(t) ||
                 ((t->d.flags & (NVN_TEXTURE_FLAGS_LINEAR | NVN_TEXTURE_FLAGS_LINEAR_RENDER_TARGET)) != 0));
}
static void lc_land_storage_backed(void) {
    if (!g_nlc) return;
    int any = 0;
    g_lc_iter++;
    for (int gi = 0; gi < g_nlc; gi++) {
        const lc_group *g = &g_lc[gi];
        uint8_t cm = 0; int lds = 0;
        for (int i = 0; i < 8; i++) if (g->clear_c[i] && lc_storage_backed(g->rt.color[i])) cm |= (uint8_t)(1u << i);
        if ((g->clear_d || g->clear_s) && lc_storage_backed(g->rt.depth)) lds = 1;
        if (cm || lds) { lc_land_sub(gi, cm, lds); any = 1; }
    }
    lc_iter_end(any);
}
static int lc_tex_hits_range(const tex_t *t, uint64_t lo, uint64_t hi) {
    if (!lc_storage_backed(t)) return 0;
    if (!t->mem || !t->L.size) return 1;
    uint64_t tlo = (uint64_t)(uintptr_t)t->mem, thi = tlo + t->L.size;
    if (lo < thi && tlo < hi) return 1;
    return nvn_sparse_ranges_overlap(tlo, t->L.size, lo, hi - lo);
}
static void lc_land_storage_range(uint64_t lo, uint64_t hi) {
    if (!g_nlc || hi <= lo) return;
    int any = 0;
    g_lc_iter++;
    for (int gi = 0; gi < g_nlc; gi++) {
        const lc_group *g = &g_lc[gi];
        uint8_t cm = 0; int lds = 0;
        for (int i = 0; i < 8; i++) if (g->clear_c[i] && lc_tex_hits_range(g->rt.color[i], lo, hi)) cm |= (uint8_t)(1u << i);
        if ((g->clear_d || g->clear_s) && lc_tex_hits_range(g->rt.depth, lo, hi)) lds = 1;
        if (cm || lds) { lc_land_sub(gi, cm, lds); any = 1; }
    }
    lc_iter_end(any);
}
static void lc_push_group(lc_group *ng) {
    if (!lc_group_any(ng)) return;
    if (g_nlc >= LC_MAX) { lc_land_sub(0, 0xff, 1); lc_compact(); }
    int compacted = 0;
    g_lc_iter++;
    for (int gi = 0; gi < g_nlc; gi++) { lc_group *o = &g_lc[gi];   // older clears of the same subresources are overwritten; partial/aliased overlaps land first in order
        uint8_t land_c = 0; int land_ds = 0;
        for (int i = 0; i < 8; i++) if (o->clear_c[i]) {
            int covered = 0, overlap = 0;
            for (int j = 0; j < 8; j++) if (ng->clear_c[j]) {
                uint64_t s1, s2; int l1, l2, x1, x2; rt_sub(&o->rt, i, &s1, &l1, &x1); rt_sub(&ng->rt, j, &s2, &l2, &x2);
                if (s1 && s1 == s2 && l1 == l2 && x1 == x2 &&
                    rt_view_layers(ng->rt.color[j], &ng->rt.cview[j], ng->rt.has_cview[j], l2, x2) >=
                    rt_view_layers(o->rt.color[i], &o->rt.cview[i], o->rt.has_cview[i], l1, x1)) { covered = 1; break; }
                if (lc_rt_overlap(&o->rt, i, &ng->rt, j)) overlap = 1;
            }
            if (!covered && (ng->clear_d || ng->clear_s) && lc_rt_overlap(&o->rt, i, &ng->rt, 8)) overlap = 1;
            if (covered) { o->clear_c[i] = 0; compacted = 1; }
            else if (overlap) land_c |= (uint8_t)(1u << i);
        }
        if (o->clear_d || o->clear_s) {
            int cov_d = 0, cov_s = 0, overlap = 0;
            if (ng->clear_d || ng->clear_s) {
                uint64_t s1, s2; int l1, l2, x1, x2; rt_sub(&o->rt, 8, &s1, &l1, &x1); rt_sub(&ng->rt, 8, &s2, &l2, &x2);
                if (s1 && s1 == s2 && l1 == l2 && x1 == x2 &&
                    rt_view_layers(ng->rt.depth, &ng->rt.dview, ng->rt.has_dview, l2, x2) >=
                    rt_view_layers(o->rt.depth, &o->rt.dview, o->rt.has_dview, l1, x1)) {
                    cov_d = ng->clear_d != 0; cov_s = ng->clear_s != 0;
                } else if (lc_rt_overlap(&o->rt, 8, &ng->rt, 8)) overlap = 1;
            }
            for (int j = 0; j < 8 && !overlap; j++) if (ng->clear_c[j] && lc_rt_overlap(&o->rt, 8, &ng->rt, j)) overlap = 1;
            if (cov_d) { o->clear_d = 0; compacted = 1; }
            if (cov_s) { o->clear_s = 0; compacted = 1; }
            if (overlap && (o->clear_d || o->clear_s)) land_ds = 1;
        }
        if (land_c || land_ds) { lc_land_sub(gi, land_c, land_ds); compacted = 1; }
    }
    lc_iter_end(compacted);
    g_lc[g_nlc] = *ng;
    lc_fixup_ptrs(&g_lc[g_nlc]);
    g_nlc++;
    g_lc_gen++;
}
// SetRenderTargets with clears pending and no draw since: the clears wait instead of opening a pass
static void lc_push(void) {
    int any = R.clear_d || R.clear_s;
    for (int i = 0; i < 8 && !any; i++) if (R.clear_c[i]) any = 1;
    if (!any) return;
    lc_group ng = {0};
    ng.rt = R.rt;
    memcpy(ng.clear_c, R.clear_c, sizeof ng.clear_c); memcpy(ng.cc, R.cc, sizeof ng.cc);
    ng.clear_d = R.clear_d; ng.clear_s = R.clear_s; ng.cd = R.cd; ng.cs = R.cs;
    for (int i = 0; i < 8; i++) {
        if (ng.clear_c[i] && R.rt.color[i]) { ng.ctex[i] = *R.rt.color[i]; ng.rt.color[i] = &ng.ctex[i]; }
        else { ng.clear_c[i] = 0; ng.rt.color[i] = NULL; }
    }
    if ((ng.clear_d || ng.clear_s) && R.rt.depth) { ng.dtex = *R.rt.depth; ng.rt.depth = &ng.dtex; }
    else { ng.clear_d = ng.clear_s = 0; ng.rt.depth = NULL; }
    uint64_t gbar = g_fb_bar;
    for (int i = 0; i < 8; i++) {
        ng.clear_c_bar[i] = ng.clear_c[i] ? (R.clear_c_bar[i] ? R.clear_c_bar[i] : g_fb_bar + 1) : 0;
        if (ng.clear_c[i] && ng.clear_c_bar[i] - 1 < gbar) gbar = ng.clear_c_bar[i] - 1;
    }
    ng.bar = gbar;
    memset(R.clear_c, 0, sizeof R.clear_c); memset(R.clear_c_bar, 0, sizeof R.clear_c_bar); R.clear_d = R.clear_s = 0;
    lc_push_group(&ng);
}
// Whether any waiting clear targets a storage-backed texture (which SSBO / GMEM / buffer-image writes can alias).
static int lc_has_storage_backed(void) {
    for (int gi = 0; gi < g_nlc; gi++) {
        const lc_group *g = &g_lc[gi];
        for (int k = 0; k < 8; k++) if (g->clear_c[k] && lc_storage_backed(g->rt.color[k])) return 1;
        if ((g->clear_d || g->clear_s) && lc_storage_backed(g->rt.depth)) return 1;
    }
    return 0;
}
// Read-only predicate (for cs_hoist_try): whether stage st of shader sh would conflict with any waiting clear
static int lc_stage_conflicts(NvShader *sh, int st) {
    if (!g_nlc || !sh || sh->stage >= 6) return 0;
    int any_bar = 0;
    for (int gi = 0; gi < g_nlc; gi++) {
        const lc_group *g = &g_lc[gi];
        for (int k = 0; k < 8; k++) if (g->clear_c[k] && ((g->clear_c_bar[k] ? g->clear_c_bar[k] - 1 : g->bar) != g_fb_bar)) { any_bar = 1; break; }
        if (!any_bar && (g->clear_d || g->clear_s) && g->bar != g_fb_bar) any_bar = 1;
        if (any_bar) break;
    }
    if ((sh->rf.dyn || sh->rf.pool || (sh->rf.bindless && !sh->rf.nb)) && any_bar) return 1;
    for (int i = 0; i < sh->rf.nb; i++) {
        const nvn_rbind *b = &sh->rf.b[i];
        switch (b->kind) {
            case NVN_RB_IMGU: case NVN_RB_IMGQ: {
                int n = (b->kind == NVN_RB_IMGU && b->n) ? b->n : 1;
                for (int k = 0; k < n; k++) {
                    int tid = b->kind == NVN_RB_IMGU ? ubo_tex_id(ubo_handle(st, b->reg, b->off + 8 * k)) : ubo_tex_id(push_handle(st, b->off));
                    if (tid < 0) continue;
                    os_unfair_lock_lock(&g_rmu); tex_t t = tid < g_ntreg && g_treg[tid].ok ? g_treg[tid].t : (tex_t){0}; os_unfair_lock_unlock(&g_rmu);
                    if (t.serial && lc_overlaps_tex(&t)) return 1;
                }
                break;
            }
            case NVN_RB_IMGP:
                if (b->dtt != MTLTextureTypeTextureBuffer) return 1;
                if (lc_has_storage_backed()) return 1;
                break;
            case NVN_RB_TEXD: case NVN_RB_TEXA: case NVN_RB_TEXH: case NVN_RB_TEXP: case NVN_RB_TBUFU:
                if (any_bar) return 1;
                break;
            case NVN_RB_GMEM: case NVN_RB_SBUFP: case NVN_RB_SBUFU: case NVN_RB_SBUFQ:
                if (lc_has_storage_backed()) return 1;
                break;
            case NVN_RB_TEXU: {
                int n = b->n ? b->n : 1;
                for (int k = 0; k < n; k++) {
                    int tid = ubo_tex_id(b->n ? ubo_handle(st, b->reg, b->off + 8 * k) : ubo_bind_handle(st, b));
                    if (tid < 0) continue;
                    os_unfair_lock_lock(&g_rmu); tex_t t = tid < g_ntreg && g_treg[tid].ok ? g_treg[tid].t : (tex_t){0}; os_unfair_lock_unlock(&g_rmu);
                    if (t.serial && lc_overlaps_tex(&t)) return 1;
                }
                break;
            }
            case NVN_RB_IMG: case NVN_RB_TEX: case NVN_RB_TBUF: {
                uint64_t h = b->kind == NVN_RB_IMG ? (b->reg < 32 ? bound_img(sh->stage, b->reg) : 0) : bound_tex(sh->stage, b->reg);
                int tid = bound_tex_id(h);
                if (tid < 0) continue;
                os_unfair_lock_lock(&g_rmu); tex_t t = tid < g_ntreg && g_treg[tid].ok ? g_treg[tid].t : (tex_t){0}; os_unfair_lock_unlock(&g_rmu);
                if (t.serial && lc_overlaps_tex(&t)) return 1;
                break;
            }
            default: break;
        }
    }
    return 0;
}
// Land only the waiting clears that stage st of shader sh can observe (or all before-barrier clears for pool/dyn shaders).
// When defer_unknown_tex is set (lc_take opening a pass), unknown_tex landing is deferred until after lc_take_rt takes matching clears for writable attachments of R.rt.
static int lc_resolve_stage_ex(__unsafe_unretained NvShader *sh, int st, int defer_unknown_tex) {
    if (!g_nlc || !sh || sh->stage >= 6 || (unsigned)st >= 6) return 0;
    sh_lists(sh);
    int unknown_tex = sh->rf.dyn || sh->rf.pool || (sh->rf.bindless && !sh->rf.nb);
    if (!sh->dsr_n && !unknown_tex) return 0;
    int can_cache = !unknown_tex && sh->fb_texu_ok && !sh->dsr_ubo_bad && !sh->has_unk_buf &&
                    (!sh->fb_texu_mask || (!g_pend_over && !g_sbw_over));
    uint64_t cur_lcg = g_lc_gen, cur_rg = 0, cur_agen = 0, cur_sgen = 0;
    if (can_cache) {
        cur_rg = atomic_load_explicit(&g_reg_gen, memory_order_acquire);
        cur_agen = g_args_gen[sh->stage];
        cur_sgen = nvn_sparse_gen_fast();
        if (sh->lc_c_gen == cur_lcg && sh->lc_c_rg == cur_rg && sh->lc_c_agen == cur_agen &&
            sh->lc_c_sgen == cur_sgen && sh->lc_c_tb == S.tex_base && sh->lc_c_st == (uint8_t)st) {
            if (!sh->fb_texu_mask) return 0;
            if (st == 1) {
                if (fb_texu_clean(sh, &sh->lc_c_ugen, &sh->lc_c_huid, sh->lc_c_rcg, sh->lc_c_ubdv, sh->lc_c_pgen, sh->lc_c_np, sh->lc_c_tb)) return 0;
            } else if (sh->lc_c_rcg == g_ubo_rc_gen && sh->lc_c_ubdv == g_ubd_ver && sh->lc_c_pgen == pool_gen_cur() && sh->lc_c_np == g_npend) {
                if (sh->lc_c_ugen == g_args_ugen[st]) return 0;
                int dirty = 0;
                for (unsigned m = sh->fb_texu_mask; m; m &= m - 1)
                    if (g_ubo_sgen[st][__builtin_ctz(m)] > sh->lc_c_ugen) { dirty = 1; break; }
                if (!dirty) { sh->lc_c_ugen = g_args_ugen[st]; return 0; }
            }
        }
    }
    int unknown_img = 0, sbuf_any = 0, has_storage = -1;
    int tids[64], ntids = 0, tids_over = 0;
    ubo_local_rc urc; urc.probed = 0;
    #define LC_ADD_TID(x) do { int _tid = (x); if (_tid >= 0) { if (ntids < 64) tids[ntids++] = _tid; else tids_over = 1; } } while (0)
    #define LC_NEED_STORAGE() (has_storage < 0 ? (has_storage = lc_has_storage_backed()) : has_storage)
    for (int i = 0; i < sh->dsr_n && g_nlc; i++) {
        const nvn_rbind *b = &sh->rf.b[sh->dsr_idx[i]];
        switch (b->kind) {
            case NVN_RB_TEXD: case NVN_RB_TEXA: case NVN_RB_TEXP: case NVN_RB_TBUFU:
                unknown_tex = 1; break;
            case NVN_RB_IMGU: case NVN_RB_IMGQ: {
                int n = (b->kind == NVN_RB_IMGU && b->n) ? b->n : 1;
                for (int k = 0; k < n; k++)
                    LC_ADD_TID(b->kind == NVN_RB_IMGU ? ubo_tex_id(ubo_local_handle(&urc, st, b->reg, b->off + 8 * k)) : ubo_tex_id(push_handle(st, b->off)));
                break;
            }
            case NVN_RB_IMGP:
                if (b->dtt == MTLTextureTypeTextureBuffer) { if (LC_NEED_STORAGE()) sbuf_any = 1; }
                else unknown_img = 1;
                break;
            case NVN_RB_TEXH: {
                tex_t hits[16]; int nh = 0, over = 0;
                os_unfair_lock_lock(&g_rmu);
                __unsafe_unretained id<MTLBuffer> pb = nil;
                htab_gpu(st, b, &pb);
                const htab_snap *ht = g_htab_last;
                if (ht && ht->n && ht->copy) {
                    const uint32_t *hw = (const uint32_t *)ht->copy;
                    for (uint32_t k = 0; k < ht->n; k++) {
                        if (!ht->ser[k]) continue;
                        int tid = ubo_tex_id(hw[k * 2]);
                        if (tid < 0 || tid >= g_ntreg || !g_treg[tid].ok) continue;
                        if (lc_overlaps_tex(&g_treg[tid].t)) {
                            if (nh < 16) hits[nh++] = g_treg[tid].t;
                            else { over = 1; break; }
                        }
                    }
                }
                os_unfair_lock_unlock(&g_rmu);
                if (over) { lc_land(); return 0; }
                for (int k = 0; k < nh && g_nlc; k++) lc_land_tex(&hits[k]);
                break;
            }
            case NVN_RB_GMEM:
                if (LC_NEED_STORAGE()) sbuf_any = 1;
                break;
            case NVN_RB_SBUFP:
                if (LC_NEED_STORAGE() && b->reg < 16) {
                    const p_bind_buf *u = &S.ssbo[st][b->reg];
                    if (u->addr) {
                        if (u->size) lc_land_storage_range(u->addr, u->addr + u->size);
                        else {
                            uint64_t plo = 0, phi = 0;
                            if (mtl_pool_span(u->addr, &plo, &phi) && phi > u->addr) lc_land_storage_range(u->addr, phi);
                            else sbuf_any = 1;
                        }
                    }
                }
                break;
            case NVN_RB_SBUFQ:
                if (LC_NEED_STORAGE()) {
                    uint64_t addr = 0; const uint8_t *pb = S.push[st == 5 ? 1 : 0];
                    if (b->off + 8u <= sizeof S.push[0]) memcpy(&addr, pb + b->off, 8);
                    addr = ucb_handle_addr(addr);
                    if (addr) {
                        uint64_t plo = 0, phi = 0;
                        if (mtl_pool_span(addr, &plo, &phi) && phi > addr) lc_land_storage_range(addr, phi);
                        else sbuf_any = 1;
                    }
                }
                break;
            case NVN_RB_SBUFU:
                if (LC_NEED_STORAGE()) {
                    if (b->n || b->reg >= 16) sbuf_any = 1;
                    else if (S.ubo[st][b->reg].addr) {
                        uint64_t addr = 0; ubo_read(st, b->reg, b->off, 8, &addr);
                        addr = ucb_handle_addr(addr);
                        if (addr) {
                            uint64_t plo = 0, phi = 0;
                            if (mtl_pool_span(addr, &plo, &phi) && phi > addr) lc_land_storage_range(addr, phi);
                            else sbuf_any = 1;
                        }
                    }
                }
                break;
            case NVN_RB_TEXU: {
                int n = b->n ? b->n : 1;
                for (int k = 0; k < n; k++)
                    LC_ADD_TID(ubo_tex_id(b->n ? ubo_local_handle(&urc, st, b->reg, b->off + 8 * k) : ubo_local_bind_handle(&urc, st, b)));
                break;
            }
            case NVN_RB_IMG: case NVN_RB_TEX: case NVN_RB_TBUF: {
                uint64_t h = b->kind == NVN_RB_IMG ? (b->reg < 32 ? bound_img(sh->stage, b->reg) : 0) : bound_tex(sh->stage, b->reg);
                LC_ADD_TID(bound_tex_id(h));
                break;
            }
            default: break;
        }
    }
    #undef LC_ADD_TID
    #undef LC_NEED_STORAGE
    if (unknown_img || tids_over) { lc_land(); return 0; }
    int nh = 0;
    if (ntids && g_nlc) {
        lc_meta_sync();
        int need_lock = g_lc_any_mem;
        if (!need_lock) {
            for (int k = 0; k < ntids; k++) {
                uint64_t ser = tid_ser(tids[k]);
                if (ser && ser >= g_lc_ser_min && ser <= g_lc_ser_max) { need_lock = 1; break; }
            }
        }
        if (need_lock) {
            tex_t hits[16]; int over = 0;
            int fast_range = !g_lc_bad_mem && !nvn_sparse_gen_fast();
            os_unfair_lock_lock(&g_rmu);
            for (int k = 0; k < ntids; k++) {
                int tid = tids[k];
                if (tid >= g_ntreg || !g_treg[tid].ok) continue;
                const tex_t *t = &g_treg[tid].t;
                if (fast_range && (t->serial < g_lc_ser_min || t->serial > g_lc_ser_max)) {
                    if (!g_lc_any_mem || !t->mem) continue;
                    uint64_t x = (uint64_t)t->mem;
                    if (t->L.size && t->L.size <= UINT64_MAX - x && (x >= g_lc_hi || x + t->L.size <= g_lc_lo)) continue;
                }
                if (lc_overlaps_tex(t)) {
                    if (nh < 16) hits[nh++] = *t;
                    else { over = 1; break; }
                }
            }
            os_unfair_lock_unlock(&g_rmu);
            if (over) { lc_land(); return 0; }
            for (int k = 0; k < nh && g_nlc; k++) lc_land_tex(&hits[k]);
        }
    }
    if (can_cache && !unknown_tex && !unknown_img && !tids_over && !sbuf_any && !nh && g_nlc && g_lc_gen == cur_lcg &&
        (!sh->fb_texu_mask || (!g_pend_over && !g_sbw_over))) {
        sh->lc_c_gen = cur_lcg; sh->lc_c_rg = cur_rg; sh->lc_c_agen = cur_agen;
        sh->lc_c_sgen = cur_sgen; sh->lc_c_tb = S.tex_base; sh->lc_c_st = (uint8_t)st;
        if (sh->fb_texu_mask) {
            sh->lc_c_ugen = g_args_ugen[st]; sh->lc_c_huid = st == 1 ? fb_cur_huid(sh) : 0;
            sh->lc_c_rcg = g_ubo_rc_gen; sh->lc_c_ubdv = g_ubd_ver; sh->lc_c_pgen = pool_gen_cur();
            sh->lc_c_np = g_npend;
        }
    }
    if (unknown_tex && !defer_unknown_tex && g_nlc) lc_land_before_bar();
    if (sbuf_any && g_nlc) lc_land_storage_backed();
    return unknown_tex && defer_unknown_tex;
}
static void lc_resolve_stage(__unsafe_unretained NvShader *sh, int st) { (void)lc_resolve_stage_ex(sh, st, 0); }
static void lc_resolve_prog(__unsafe_unretained NvProg *pr) {
    if (!g_nlc) return;
    if (!pr) { lc_land(); return; }
    for (int st = 0; st < 5 && g_nlc; st++) lc_resolve_stage(pr->sh[st], st);
}
// A pass about to open: its attachments take the waiting clears of the same subresources (the newest one; the pass's own pending clear is newer still).
// cmask restricts which color slots may take a clear (used when unknown_tex is deferred so read-only color attachments still land before the pass).
// Any remaining waiting clear overlapping an attachment of R.rt lands first; unrelated waiting clears stay queued.
static void lc_take_rt(uint8_t cmask) {
    uint8_t dup_omit = rt_dup_omit(&R.rt, R.dup_prefer);
    int any_taken = 0;
    for (int gi = g_nlc - 1; gi >= 0; gi--) { lc_group *g = &g_lc[gi];
        for (int i = 0; i < 8; i++) if (g->clear_c[i])
            for (int j = 0; j < R.rt.n && j < 8; j++) if ((cmask >> j & 1) && R.rt.color[j] && !(dup_omit >> j & 1) && !nvn_fmt_bc(R.rt.color[j]->d.format) && lc_same(&g->rt, i, &R.rt, j)) {
                if (!R.clear_c[j]) { R.clear_c[j] = 1; R.cc[j] = g->cc[i]; R.clear_c_bar[j] = g->clear_c_bar[i] ? g->clear_c_bar[i] : g->bar + 1; }
                g->clear_c[i] = 0; g_lc_taken++; any_taken = 1; break; }
        if ((g->clear_d || g->clear_s) && R.rt.depth && lc_same(&g->rt, 8, &R.rt, 8)) {
            if (g->clear_d) { if (!R.clear_d) { R.clear_d = 1; R.cd = g->cd; } g->clear_d = 0; }
            if (g->clear_s) { if (!R.clear_s) { R.clear_s = 1; R.cs = g->cs; } g->clear_s = 0; }
            g_lc_taken++; any_taken = 1; } }
    int any_landed = 0;
    g_lc_iter++;
    for (int gi = 0; gi < g_nlc; gi++) {
        const lc_group *g = &g_lc[gi];
        uint8_t cm = 0; int lds = 0;
        for (int i = 0; i < 8; i++) if (g->clear_c[i]) {
            for (int j = 0; j < R.rt.n && j < 8; j++) if (R.rt.color[j] && lc_rt_overlap(&g->rt, i, &R.rt, j)) { cm |= (uint8_t)(1u << i); break; }
            if (!(cm & (1u << i)) && R.rt.depth && lc_rt_overlap(&g->rt, i, &R.rt, 8)) cm |= (uint8_t)(1u << i);
        }
        if (g->clear_d || g->clear_s) {
            if (R.rt.depth && lc_rt_overlap(&g->rt, 8, &R.rt, 8)) lds = 1;
            for (int j = 0; j < R.rt.n && j < 8 && !lds; j++) if (R.rt.color[j] && lc_rt_overlap(&g->rt, 8, &R.rt, j)) lds = 1;
        }
        if (cm || lds) { lc_land_sub(gi, cm, lds); any_landed = 1; }
    }
    lc_iter_end(any_taken || any_landed);
}
// Whether fb_prepare / vtx_feedback_split provably covers every texture/image/storage hazard of pr for the single-layer
// matching R.rt clears in g_lc so those clears can be absorbed into R.clear_* before stage resolution (letting mip-chain
// downsamples clear their target level as MTLLoadActionClear while sampling lower levels). Multi-layer, 3D, MSAA,
// storage-buffer-aliased, or cross-serial-aliased cases fall back to resolve-first in lc_take.
static int lc_prog_fb_covered(NvProg *pr) {
    if (!pr || !fb_mode() || !fb_depth_on() || g_mtk.on || g_geo_mesh.on || !R.has_rt || rt_dup_has(&R.rt)) return 0;
    const tex_t *mtex[9]; int nm = 0; uint8_t cmatch = 0; int dmatch = 0;
    uint64_t dser = R.rt.depth ? R.rt.depth->serial : 0;
    for (int gi = g_nlc - 1; gi >= 0; gi--) {
        const lc_group *g = &g_lc[gi];
        for (int i = 0; i < 8; i++) if (g->clear_c[i]) {
            for (int j = 0; j < R.rt.n && j < 8; j++) if (R.rt.color[j] && !nvn_fmt_bc(R.rt.color[j]->d.format) && lc_same(&g->rt, i, &R.rt, j)) {
                const tex_t *t = R.rt.color[j];
                uint64_t s; int lv, sl; rt_sub(&R.rt, j, &s, &lv, &sl);
                if (t->d.target == NVN_TEXTURE_TARGET_3D || t->d.samples > 1 ||
                    rt_view_layers(t, &R.rt.cview[j], R.rt.has_cview[j], lv, sl) != 1 ||
                    (dser && t->serial == dser)) return 0;
                if (!(cmatch >> j & 1)) { cmatch |= (uint8_t)(1u << j); mtex[nm++] = t; }
                break;
            }
        }
        if ((g->clear_d || g->clear_s) && R.rt.depth && lc_same(&g->rt, 8, &R.rt, 8)) {
            const tex_t *t = R.rt.depth;
            uint64_t s; int lv, sl; rt_sub(&R.rt, 8, &s, &lv, &sl);
            if (t->d.target == NVN_TEXTURE_TARGET_3D || t->d.samples > 1 ||
                rt_view_layers(t, &R.rt.dview, R.rt.has_dview, lv, sl) != 1) return 0;
            if (!dmatch) { dmatch = 1; mtex[nm++] = t; }
        }
    }
    if (!nm) return 0;
    int has_storage = -1;
    int tids[64], ntids = 0;
    for (int st = 0; st < 5; st++) {
        __unsafe_unretained NvShader *sh = pr->sh[st];
        if (!sh) continue;
        if (sh->stage >= 6) return 0;
        sh_lists(sh);
        if (sh->buf_n && (has_storage < 0 ? (has_storage = lc_has_storage_backed()) : has_storage)) {
            for (int bi = 0; bi < sh->buf_n; bi++) {
                uint8_t k = sh->rf.b[sh->buf_idx[bi]].kind;
                if (k == NVN_RB_SBUFP || k == NVN_RB_SBUFU || k == NVN_RB_SBUFQ || k == NVN_RB_GMEM) return 0;
            }
        }
        if (st == 1) {
            if (!sh->fb_texu_ok) return 0;
            for (int ti = 0; ti < sh->tex_n; ti++) {
                const nvn_rbind *b = &sh->rf.b[sh->tex_idx[ti]];
                int tid = -1;
                if (b->kind == NVN_RB_TEXU) {
                    if (b->n) return 0;
                    tid = ubo_tex_id(ubo_bind_handle(st, b));
                } else if (b->kind == NVN_RB_IMG) {
                    if (b->rw || b->atom || b->reg >= 32) return 0;
                    tid = bound_tex_id(bound_img(sh->stage, b->reg));
                } else if (b->kind == NVN_RB_TEX && b->reg < NTEX) {
                    tid = bound_tex_id(bound_tex(sh->stage, b->reg));
                } else {
                    return 0;
                }
                if (tid >= 0) { if (ntids >= 64) return 0; tids[ntids++] = tid; }
            }
        } else {
            if (sh->rf.dyn || sh->rf.pool || sh->rf.htab) return 0;
            for (int ti = 0; ti < sh->tex_n; ti++) {
                const nvn_rbind *b = &sh->rf.b[sh->tex_idx[ti]];
                if (b->kind != NVN_RB_TEX || b->reg >= NTEX) return 0;
                int tid = bound_tex_id(bound_tex(sh->stage, b->reg));
                if (tid >= 0) { if (ntids >= 64) return 0; tids[ntids++] = tid; }
            }
        }
    }
    if (ntids) {
        int alias_hit = 0;
        os_unfair_lock_lock(&g_rmu);
        for (int k = 0; k < ntids && !alias_hit; k++) {
            int tid = tids[k];
            if (tid >= g_ntreg || !g_treg[tid].ok) continue;
            const tex_t *bt = &g_treg[tid].t;
            for (int q = 0; q < nm; q++) {
                if (bt->serial != mtex[q]->serial && tex_storage_overlap(bt, mtex[q])) { alias_hit = 1; break; }
            }
        }
        os_unfair_lock_unlock(&g_rmu);
        if (alias_hit) return 0;
    }
    return 1;
}
// Bounded lookahead at pass opening: if any later draw in this pass binds a shader with unknown bindless
// texture reads (rf.pool / rf.dyn / rf.htab), landing remaining before-barrier lazy clears before opening
// g_enc avoids splitting the active render pass mid-way (extra TBDR store + load of all attachments).
static int lc_pass_has_unknown_tex(void) {
    if (!g_exec_next || g_ret_n > 8) return 0;
    op_cursor cur = {.p = g_exec_next, .ret_n = g_ret_n, .pass_multi = 1};
    memcpy(cur.ret, g_ret, sizeof(*g_ret) * (size_t)g_ret_n);
    const prog_t *bst[5]; memcpy(bst, S.bst, sizeof bst);
    const uint8_t *q; op_hdr h; const void *a;
    int draws = 0;
    for (int guard = 0; guard < 512 && draws < 64 && op_next(&cur, &q, &h, &a); guard++) {
        switch (h.op) {
            case OP_BIND_PROGRAM: {
                const p_bind_program *bp = a;
                int gb = gfx_stage_bits(bp->stages);
                if (gb) for (int s = 0; s < 5; s++) if (gb >> s & 1) bst[s] = bp->prog;
                break;
            }
            case OP_DRAW: case OP_DRAW_IDX: case OP_MULTI_DRAW: {
                draws++;
                for (int s = 0; s < 5; s++) {
                    if (!bst[s]) continue;
                    __unsafe_unretained NvProg *p = PROG_GET(bst[s]);
                    __unsafe_unretained NvShader *sh = p ? p->sh[s] : nil;
                    if (sh && (sh->rf.pool || sh->rf.dyn || sh->rf.htab)) return 1;
                }
                break;
            }
            case OP_SET_RT: case OP_CLEAR_COLOR: case OP_CLEAR_DS: case OP_CLEAR_TEX:
            case OP_DISPATCH: case OP_RT_DISPATCH: case OP_AS_BUILD: case OP_AS_COPY:
            case OP_COPY_T2T: case OP_COPY_B2T: case OP_COPY_T2B: case OP_DRAW_TEX:
            case OP_DLSS: case OP_BARRIER: case OP_SIGNAL_EVENT: case OP_FENCE_SYNC:
                return 0;
            default: break;
        }
    }
    return 0;
}
// The draw about to open a pass: land any waiting clears its program explicitly names, take matching clears for this pass's attachments, then land any remaining before-barrier clears for bindless/pool shaders
static void lc_take(NvProg *pr) {
    if (!pr) { lc_land(); return; }
    if (lc_prog_fb_covered(pr)) {
        // Absorb matching subresource clears into R.clear_* first so mip-chain passes sampling another level of the same texture
        // do not split into a separate clear-only pass + load pass; true same-level feedback is still flushed by fb_prepare / vtx_feedback_split.
        lc_take_rt(0xff);
        for (int st = 0; st < 5 && g_nlc; st++) lc_resolve_stage(pr->sh[st], st);
        if (g_nlc && lc_has_before_bar() && lc_pass_has_unknown_tex()) lc_land_before_bar();
        return;
    }
    int deferred_unknown = 0;
    for (int st = 0; st < 5 && g_nlc; st++) deferred_unknown |= lc_resolve_stage_ex(pr->sh[st], st, 1);
    uint8_t cmask = 0xff;
    if (deferred_unknown) {
        uint32_t chm = S.chmask.mask;
        chm = (chm | (chm >> 1)) & 0x55555555u; chm = (chm | (chm >> 2)) & 0x11111111u;
        chm = (chm | (chm >> 3)) & 0x03030303u; chm = (chm | (chm >> 6)) & 0x000f000fu;
        cmask = (uint8_t)((chm | (chm >> 12)) & 0xffu);
    }
    lc_take_rt(cmask);
    if (g_nlc && (deferred_unknown || (lc_has_before_bar() && lc_pass_has_unknown_tex()))) lc_land_before_bar();
}
// The operations a waiting clear can wait across: they neither read nor write textures (dispatch and copy_t2t resolve their own conflicting clears)
static int lc_keeps(uint32_t op) {
    switch (op) {
        case OP_SET_RT: case OP_CLEAR_COLOR: case OP_CLEAR_DS: case OP_DRAW: case OP_DRAW_IDX: case OP_MULTI_DRAW: case OP_BEGIN: case OP_JUMP: case OP_CALL:
        case OP_SCISSOR: case OP_BIND_PROGRAM: case OP_BIND_STATE: case OP_BIND_VATTR: case OP_BIND_VSTREAM: case OP_BIND_VBUF: case OP_BIND_VBUF1:
        case OP_BIND_UBO: case OP_BIND_UBO_SMALL: case OP_BIND_SSBO: case OP_BIND_TEX: case OP_BIND_TEX1: case OP_BIND_SAMP: case OP_BIND_IMG: case OP_STENCIL:
        case OP_POLY_OFFSET: case OP_VIEWPORTS: case OP_DEPTH_RANGE: case OP_DEPTH_CLAMP: case OP_DEPTH_BOUNDS: case OP_PATCH_SIZE: case OP_LINE_WIDTH: case OP_VP_SWIZZLE: case OP_BLEND_COLOR: case OP_ALPHA_REF: case OP_PUSH_CONST: case OP_COPY_STRIDE:
        case OP_TF_BIND: case OP_TF_STATE: case OP_RAST_DISCARD: case OP_PRIM_RESTART: case OP_BARRIER: case OP_SET_TEX_POOL: case OP_SET_SAMP_POOL: case OP_RENDER_COND:
        case OP_UPDATE_UB: case OP_COPY_B2B: case OP_CLEAR_BUF:
        case OP_RESET_COUNTER: case OP_REPORT_COUNTER: case OP_REPORT_VALUE: case OP_FENCE_SYNC: case OP_SIGNAL_EVENT: case OP_DISPATCH: case OP_COPY_T2T: case OP_CLEAR_TEX:
            return 1;
        default: return 0;
    }
}

static void dispatch(const p_dispatch *dp);
static int up_mfx_wanted(NvShader *cs); static int up_mfx_encode(NvShader *cs); static int g_up_mfx_mode;   // a game's upscaler through MetalFX (see up_mfx_encode)
static int ndve_dispatch_index(NvShader *cs), ndve_engine_dispatch(NvShader *cs, int i);   // nn::ndve's movie network as the host's kernels (DM_NDVE_ENGINE=1, nvn_ndve.inc)
#include "nvn_compute_copy.inc"
#include "nvn_alias_upscale.inc"
#include "nvn_accel.inc"
#include "nvn_raytrace_dispatch.inc"

// A run of copies ends. Stamp its pages before any later operation checks
// cached texture data. The upload path decides whether to submit the prefix.
static void b2b_flush(void) {
    if (!g_b2b_n) return;
    for (int i = 0; i < g_b2b_n; i++) { nvn_dirty_gpu_written(g_b2b_lo[i], g_b2b_hi[i] - g_b2b_lo[i]); g_b2b_bytes += g_b2b_hi[i] - g_b2b_lo[i]; }
    if (++g_b2b_runs <= 3 || g_b2b_runs % 500 == 0) MLOG("buffer copy runs %llu: %llu prefixes submitted for dependent GPU uploads, %.1f MB stamped%s",
        (unsigned long long)g_b2b_runs, (unsigned long long)g_b2b_cuts, g_b2b_bytes / 1048576.0, g_b2b_over ? ", range list overflowed (merged)" : "");
    g_b2b_n = 0; g_b2b_over = 0;
    g_b2b_notes_pend = 1;   // notify bindless pool tables outside g_rmu at the next command boundary in mtl_exec
}
static inline int exec_has_pending(void) {
    return (g_unb | g_nlc | g_mrun.n | g_b2b_n | g_b2b_notes_pend | g_ndraw_copy) != 0;
}
static int g_exec_keep_lc;
void mtl_exec_keep_lc(int on) { g_exec_keep_lc = on != 0; }
// Canonical per-command pending-deferral drain in mtl_exec(): lands any deferred unbind,
// lazy clears, batched mesh run, copy-run page stamps, sparse/package notes, or mid-pass
// deferred copies that cannot cross op.
static void exec_drain_pending(uint32_t op, const void *a) {
    int sub_end = op == OP_END && g_ret_n;   // a sub-list's end returns to its caller
    if (g_unb && !unb_keeps(op) && !(op == OP_BARRIER && !g_pass_swrite && unb_keeps_barrier(a)) && !sub_end) { PD("M %llu deferred targets land before op %u", g_stat_pass, (unsigned)op); rp_flush(); sub_cut(); }   // see g_unb
    if (g_nlc && !lc_keeps(op) && !sub_end && !(op == OP_END && g_exec_keep_lc)) lc_land();   // see lc_keeps; mtl_sub_commit / sync_barrier lands any remaining clears
    if (g_mrun.n && !geo_mesh_keeps(op) && !sub_end) geo_mesh_flush();   // see geo_mesh_keeps
    if (g_b2b_n && op != OP_COPY_B2B && !sub_end) b2b_flush();
    if (g_b2b_notes_pend && op != OP_COPY_B2B && !sub_end) { g_b2b_notes_pend = 0; treg_sparse_notes(); treg_sampled_pkg_notes(0); }
    if (g_ndraw_copy && op != OP_COPY_B2B && op != OP_DRAW_IDX) {
        int keep = draw_binding_op(op);
        if (op == OP_UPDATE_UB) { uint64_t range[2]; memcpy(range, a, sizeof range); keep = !draw_copy_hit(range[0], range[1], 1); }
        if (op == OP_BARRIER) { uint32_t bits; memcpy(&bits, a, 4); keep = !(bits & ~NVN_BARRIER_INVALIDATE_SHADER_BIT); }
        if (!keep) rp_end();
    }
}
// State lookahead also applies binds. At replay, S.tex holds the handles actually read, including deferred binds.
static __attribute__((noinline, cold)) void bind_passdump_cold(int stage, int first, int n, int deferred) {
    if (n > 32 || !resource_range_fits(stage, first, n, NTEX)) return;
    uint64_t pass = g_enc ? g_stat_pass : g_stat_pass + 1;
    for (int k = 0; k < n; k++) {
        uint64_t h = S.tex[stage][first + k];
        int tid = bound_tex_id(bound_handle(h));
        if (tid >= 0) PD("T %llu bind st%d slot%d tid=%d sid=%d ser=%llu%s", pass, stage, first + k, tid, (int)(h >> 20), tid_ser(tid), deferred ? " deferred" : "");
    }
}
void mtl_exec(const uint8_t *p) {
    g_tess_nrun = 0;
    if (!g_state_inited) state_reset();
    static int dump_all = -1; if (dump_all < 0) dump_all = getenv("DM_NVN_PASSDUMP_ALL") != NULL;
    int trace = dump_all && passdump();   // Normal mode does not check the frame range per operation; the full command position is only used for the designated diagnostic frames
    int ap = allocprof_level();
    for (;;) {
        op_hdr h; memcpy(&h, p, sizeof h);
        g_exec_cur = p;
        if (__builtin_expect(trace, 0)) PD("o cmd=%p pass=%llu op=%u size=%u", p, g_stat_pass, (unsigned)h.op, (unsigned)h.size);
        // Diagnostic DM_NVN_ALLOCPROF=1: growth of the GPU allocated size is charged to the previous operation's type (rough: allocations on other threads are counted too); the memory report line appends the top 4
        if (__builtin_expect(ap, 0)) {
            if (ap == 2) { static int prev = -1; id<MTL4CommandAllocator> ca = g_alloc4[g_alloc_cur]; uint64_t now = ca ? ca.allocatedSize : 0; if (prev >= 0 && prev < 64 && now > g_cm_last) g_cm_op[prev] += now - g_cm_last; g_cm_last = now; prev = (int)h.op; if (h.op < 64) g_cm_opn[h.op]++; }
            { static uint64_t last; static int prev = -1; uint64_t now = g_dev.currentAllocatedSize; if (prev >= 0 && prev < 64 && now > last) g_ap_bytes[prev] += now - last; last = now; prev = h.op; }
        }
        const void *a = p + 8;
        if (__builtin_expect(exec_has_pending(), 0)) exec_drain_pending(h.op, a);
        switch (h.op) {
            case OP_END: g_exec_cur = NULL;
                return;   // An end-of-pass triggered outside a list (present / CPU readback etc.) must not scan expired command memory: a null start point means store everything
            case OP_BEGIN: break;
            case OP_JUMP: { const uint8_t *t; memcpy(&t, a, 8); p = t; continue; }
            case OP_CALL: { uint64_t t; memcpy(&t, a, 8);
                if (g_ret_n < 16) g_ret[g_ret_n] = p + h.size; g_ret_n++;   // Return stack for lookahead: after a sub-list ends, continue looking at the caller
                mtl_exec((const uint8_t *)t); g_ret_n--; break; }
            case OP_SIGNAL_EVENT: { volatile uint32_t *val; uint32_t m, v; memcpy(&val, a, 8); memcpy(&m, (const uint8_t *)a + 8, 4); memcpy(&v, (const uint8_t *)a + 12, 4);
                PD("Y signal_event cmd=%p dst=%p mode=%u value=%u", p, val, m, v); mtl_sub_event(val, m, v); break; }
            case OP_REPORT_COUNTER: { uint64_t t, ad; memcpy(&t, a, 8); memcpy(&ad, (const uint8_t *)a + 8, 8);
                uint32_t vis_hint = (uint32_t)(t >> 62); t &= ~(3ull << 62); g_cnt_report[t & 31]++;
                PD("Q report type=%llu cmd=%p dst=%#llx", (unsigned long long)t, p, (unsigned long long)ad);
                rc_note(ad, t == 0 || t == 0x10 ? 1 : t == NVN_COUNTER_TYPE_SAMPLES_PASSED ? 2 : 3);
                if (t == NVN_COUNTER_TYPE_SAMPLES_PASSED) {
                    if (!g_vis_on) {   // a report with no reset before it: the counter runs from the queue's creation, so counting starts here (Occlusion queries)
                        g_vis_on = 1; g_vis_counting = 1; MLOG("occlusion queries: samples passed reported with no ResetCounter before it: counting from this report");
                        if (g_enc && !g_rp.has_vis) { PD("M %llu occlusion query counting starts at a report: render pass split here", g_stat_pass); rp_end(); } }
                    nvn_shadow_arm(ad, 16); hw_note(ad); vis_post(VIS_REPORT, ad);
                    if (vis_hint) g_vis_need = vis_hint == 2; else vis_need_scan(p + h.size); }   // written at completion, as a counter report
                else mtl_sub_counter(ad, (uint32_t)t);
                break; }
            case OP_REPORT_VALUE: { const p_report_value *rv = a;
                PD("Q report_value value=%u cmd=%p dst=%#llx", rv->value, p, (unsigned long long)rv->addr);
                rc_note_val(rv->addr, 1, (uint64_t)rv->value);
                mtl_sub_report_value(rv->addr, rv->value);
                break; }
            case OP_RENDER_COND: { const p_render_cond *rc = a;   // SetRenderEnable / SetRenderEnableConditional (hle_nvn.c)
                if (rc->mode >= 2) { g_rc_skip = rc->mode == 3; PD("E %llu render enable %d", g_stat_pass, rc->mode == 2); }
                else {
                    if (!g_enc && g_nbcp && bcp_pend_hits_range(rc->addr, rc->addr + 32)) bcp_flush();
                    uint64_t x = 0, y = 0; int known = rc_value(rc->addr, &x) & rc_value(rc->addr + 16, &y);
                    g_rc_skip = known && (rc->mode ? x == y : x != y);
                    PD("E %llu conditional render %s addr=%#llx values %llu / %llu%s%s", g_stat_pass, rc->mode ? "draw if not equal" : "draw if equal", (unsigned long long)rc->addr, (unsigned long long)x, (unsigned long long)y, known ? "" : " (unknown, drawn)", g_rc_skip ? " → not drawn" : ""); }
                break; }
            case OP_FENCE_SYNC: { sync_t *s; memcpy(&s, a, 8); s->fence = g_fence + 1; s->fenced = 1;   // the fence value this submission (segment) commits with
                PD("Y fence_sync cmd=%p sync=%p fence=%llu", p, (void *)s, (unsigned long long)s->fence); break; }
            case OP_RESET_COUNTER: { uint64_t t; memcpy(&t, a, 8);
                uint32_t vis_hint = (uint32_t)(t >> 62); t &= ~(3ull << 62); g_cnt_reset[t & 31]++; PD("Q reset type=%llu cmd=%p", (unsigned long long)t, p);
                if (t == NVN_COUNTER_TYPE_SAMPLES_PASSED) {
                    g_vis_on = 1; g_vis_counting = 1; vis_clear(); post((post_op){3, NULL, VIS_ZERO, 0, 0, (uint32_t)t, NULL});
                    if (vis_hint) g_vis_need = vis_hint == 2; else vis_need_scan(p + h.size);
                    // The first reset can come inside a render pass that was begun without a visibility buffer (Octopath Traveler 0: Unreal's occlusion queries, once at boot): split the pass
                    // here, so the continuation is begun with the buffer and its samples are counted (they used not to be: RED "occlusion query counting began in a pass without a visibility buffer")
                    if (g_enc && !g_rp.has_vis) { PD("M %llu occlusion query counting starts: render pass split here", g_stat_pass); rp_end(); } }
                break; }
            case OP_CLEAR_BUF: { g_trst_scan_gen++; const p_clear_buf *cb = a; mtl_sub_fill(cb->addr, cb->size, cb->value); break; }
            case OP_COPY_B2B: { g_trst_scan_gen++; uint64_t s_, d, n; memcpy(&s_, a, 8); memcpy(&d, (const uint8_t *)a + 8, 8); memcpy(&n, (const uint8_t *)a + 16, 8);
                PD("Y copy_b2b cmd=%p src=%#llx dst=%#llx bytes=%llu", p, (unsigned long long)s_, (unsigned long long)d, (unsigned long long)n);
                as_note_b2b(s_, d, n); sub_copy(s_, d, n, 1); break; }
            case OP_UPDATE_UB: { uint64_t d, n; memcpy(&d, a, 8); memcpy(&n, (const uint8_t *)a + 8, 8);
                mdx_note_update(p, d, n);   // invalidates cached mdx_mask copies if this update writes a record or count (or hits the lookahead stop)
                PD("Y update_ub cmd=%p src=%#llx dst=%#llx bytes=%llu f=%g,%g,%g,%g", p, (unsigned long long)((const uint8_t *)a + 16), (unsigned long long)d, (unsigned long long)n,
                   n >= 4 ? ((const float *)((const uint8_t *)a + 16))[0] : 0.f, n >= 8 ? ((const float *)((const uint8_t *)a + 16))[1] : 0.f, n >= 12 ? ((const float *)((const uint8_t *)a + 16))[2] : 0.f, n >= 16 ? ((const float *)((const uint8_t *)a + 16))[3] : 0.f); mtl_sub_update((const uint8_t *)a + 16, d, n); break; }
            case OP_SET_RT: {
                const p_set_rt *r = a; g_setrt_n++; g_split_resume = 0;   // a split's resume is for its own pass only
                int pend = R.clear_d || R.clear_s; for (int i = 0; i < 8; i++) pend |= R.clear_c[i];
                int empty = !r->depth; for (int k = 0; k < r->n && k < 8; k++) if (r->color[k]) empty = 0;
                PD("M %llu set_rt n=%d depth=%d empty=%d enc=%d", g_stat_pass, r->n, !!r->depth, empty, !!g_enc);
                if (g_unb) g_unb = 0;   // targets again: compared with the open pass's below
                // Do not continue a render pass opened only for a clear; one with fewer depth / stencil attachments can be continued (check the planes before drawing)
                if (g_enc && R.has_rt && !empty) {
                    const p_set_rt *cur_rt = g_rp.rt_sub ? &g_rp.rt_super : &R.rt;
                    int same = rt_same(cur_rt, r), can_continue = g_rp.mode != 1 && !g_rp.dual_c0 && !pend && rtc_on();
                    if (same && can_continue) {
                        int depth_changed = !R.rt.depth != !r->depth;
                        if (g_rp.rt_sub) { g_rp.rt_sub = 0; g_rp.rt_merged = 1; PD("M %llu the pass's own targets again", g_stat_pass); }
                        else { g_rp.rt_merged = 1; if (!g_rt_merge_n++) MLOG("same-target continuation: first case pass %llu", g_stat_pass); PD("M %llu same-target continuation pass", g_stat_pass); }
                        R.rt = *r;
                        if (depth_changed) g_dss_dirty = 1;
                        break;
                    }
                    if (!same && can_continue && (rtsub_on() || rt_sub_depth_on()) && !g_rp.sm_pass && !g_rp.fsp_pass && !g_nbcrt && !g_pass.dup_omit && rt_prefix(cur_rt, r)) {
                        int depth_changed = !R.rt.depth != !r->depth;
                        if (!g_rp.rt_sub) g_rp.rt_super = R.rt;
                        g_rp.rt_sub = 1; g_rp.rt_sub_ever = 1; g_rp.rt_merged = 1; R.rt = *r; g_rt_sub_n++;
                        if (depth_changed) g_dss_dirty = 1;
                        if (g_rt_sub_n == 1) MLOG("leading-target continuation: the game's targets are the first %d of the open pass's; it goes on (first case pass %llu)", rt_ncolor(r), g_stat_pass);
                        PD("M %llu leading-target continuation: the first %d targets of the pass", g_stat_pass, rt_ncolor(r)); break;
                    }
                    if (!same && can_continue) { static int nd; if (nd++ < 8) MLOG("same-target continuation refused (%s) pass %llu", g_rt_diff ?: "?", g_stat_pass); PD("M %llu new targets (%s)", g_stat_pass, g_rt_diff ?: "?"); }
                    if (same) { static int nw; if (nw++ < 8) MLOG("same targets, no continuation: enc_mode=%d pend=%d rtc=%d pass %llu", g_rp.mode, pend, rtc_on(), g_stat_pass); }
                }
                if (g_enc && g_rp.sm_pass && !pend && (!g_game_barrier ||
                    (!g_pass_swrite && !g_rp_wrote_buf && sm_barrier_ok(g_game_barrier)))) { int sl;   // another layer of the slice-merged pass's level (sm_scan planned it)
                    if (sm_rt_slice(&R.rt, r, &sl) && sl >= g_rp.sm_lo && sl <= g_rp.sm_hi) { R.rt = *r; g_rp.sm_cur = sl; g_sm_ncont++; g_fb_tiled_bar = 0;
                        if (g_game_barrier & NVN_BARRIER_ORDER_PRIMITIVES_BIT) g_prim_pend = 1;   // ad_draw orders any later pre-fragment reads
                        { void td_note_layer(id<MTLTexture>, uint64_t, NSUInteger, NSUInteger, int);
                          for (int k = 0; k < r->n && k < 8 && r->color[k]; k++)
                              td_note_layer(tex_mtl_replay(r->color[k]), r->color[k]->serial, r->cview[k].set_levels ? r->cview[k].base_level : 0, (NSUInteger)sl, k == 0); }
                        PD("M %llu slice-merged pass goes on in layer %d", g_stat_pass, sl); break; } }
                if (g_enc && R.has_rt && g_rp.mode != 1 && !g_rp.dual_c0 && (empty || (!g_rp.sm_pass && !g_rp.fsp_pass)) && !pend && rtc_on() && unb_on()) {
                    g_unb = 1; g_unb_rt = *r;
                    if (!g_unb_n++) MLOG("deferred target switch: first case pass %llu", g_stat_pass);
                    break;
                }
                if (pend && !g_enc && g_cb && lc_on()) lc_push(); else rp_flush();   // clears with no draw wait for the next pass that attaches their targets (lc_push)
                g_fb_tiled_bar = 0; sub_cut(); R.rt = *r; R.has_rt = 1; R.dup_prefer = 0; break;
            }
            case OP_CLEAR_COLOR: {
                const p_clear_color *c = a;
                if (g_rc_skip) { PD("c %llu color clear skipped by conditional rendering slot%d", g_stat_pass, c->index); break; }
                g_fb_tiled_bar = 0;
                // A scissored clear to 0 outside a pass with all channels (SMBW clears pyramid levels as sub-rectangles of 480×272 and other targets): copy from the zero buffer into the scissor rectangle in the replay stream
                if (!g_enc && c->mask == 0xf && !c->rgba[0] && !c->rgba[1] && !c->rgba[2] && !c->rgba[3] && R.has_sc && c->index >= 0 && c->index < R.rt.n && R.rt.color[c->index]
                    && !scissor_full(R.rt.color[c->index], &R.rt.cview[c->index], R.rt.has_cview[c->index]) && clear_rect_zero(c->index)) break;
                if (g_rp.rt_merged || g_rp.sm_pass || g_rp.fsp_pass || (g_rp.dual_c0 && c->index >= 1)) rp_end();   // A clear arrived in a continued or color-0-only render pass: end it here, and the clear is attached to the start of the next render pass as usual
                if (c->index < 0 || c->index >= R.rt.n || !R.rt.color[c->index]) { RED_ONCE(5, "color clear target %d invalid", c->index); break; }
                if (g_enc || c->mask != 0xf || !scissor_full(R.rt.color[c->index], &R.rt.cview[c->index], R.rt.has_cview[c->index])) {
                    // Inside a pass, with a partial mask or a partial scissor: drawn as a triangle (clear_color_tri)
                    static uint64_t n; static int clog = -1; if (clog < 0) clog = getenv("DM_NVN_CLEARLOG") != NULL; if (clog && n++ < 40) MLOG("color clear drawn as a triangle frame %llu pass %llu target %d ser=%llu %ux%u mid=%d mask=%#x scissor=%d,%d,%d,%d color=%g,%g,%g,%g", (unsigned long long)atomic_load(&g_cur_frame), g_stat_pass, c->index,
                        (unsigned long long)R.rt.color[c->index]->serial, R.rt.color[c->index]->d.width, R.rt.color[c->index]->d.height, g_enc != nil, c->mask, R.sc.x, R.sc.y, R.sc.w, R.sc.h, c->rgba[0], c->rgba[1], c->rgba[2], c->rgba[3]);
                    clear_color_tri(c); break; }
                fb_snap_invalidate(R.rt.color[c->index]->serial);
                R.clear_c[c->index] = 1; R.clear_c_bar[c->index] = g_fb_bar + 1; R.cc[c->index] = MTLClearColorMake(c->rgba[0], c->rgba[1], c->rgba[2], c->rgba[3]);
                PD("c %llu color clear recorded slot%d ser=%llu mask=%#x scissor=%d:%d,%d,%d,%d", g_stat_pass, c->index, (unsigned long long)R.rt.color[c->index]->serial, c->mask, R.has_sc, R.sc.x, R.sc.y, R.sc.w, R.sc.h);
                break;
            }
            case OP_CLEAR_DS: {
                const p_clear_ds *c = a;
                if (g_rc_skip) { PD("c %llu depth-stencil clear skipped by conditional rendering", g_stat_pass); break; }
                g_fb_tiled_bar = 0;
                if (g_rp.rt_merged || g_rp.sm_pass || g_rp.fsp_pass) rp_end();
                // A load-action clear covers the whole attachment and every stencil bit. A clear whose scissor does not cover the depth target, or whose stencil mask is partial, is drawn as a triangle
                // (clear_ds_tri), in or before a pass: before the first draw and for a partial stencil mask in a pass it used to clear the whole target (PR #108)
                unsigned sm = (unsigned)c->stencil_mask & 0xff;
                // A partial stencil mask with no pass open and a depth clear over the whole target: only the stencil needs the triangle, and the depth half is the pass's load action, so
                // the depth plane is not loaded only to be cleared (Donkey Kong Bananza: 22.8 MB of depth and stencil loaded a frame for a stencil mask of 1, 4.6 MB this way)
                if (R.rt.depth && !g_enc && c->depth_mask && sm && sm != 0xff && scissor_full(R.rt.depth, &R.rt.dview, R.rt.has_dview)) {
                    fb_snap_invalidate(R.rt.depth->serial);
                    R.clear_d = 1; R.cd = c->depth; p_clear_ds s = *c; s.depth_mask = 0; clear_ds_tri(&s); break;
                }
                if (R.rt.depth && (!scissor_full(R.rt.depth, &R.rt.dview, R.rt.has_dview) || (sm && sm != 0xff))) { clear_ds_tri(c); break; }
                // A full clear in the middle of a pass: end the pass and attach the clear to the start of the next one (color attachments load as usual, as a continued pass does above when a clear arrives).
                // It used to be skipped, and later draws depth-tested against stale depth
                if (g_enc) {
                    { static int once; if (!once++) MLOG("mid-pass depth-stencil clear: ending this pass; the clear moves to the start of the next pass (first case pass %llu)", g_stat_pass); }
                    rp_end();
                }
                if (R.rt.depth && (c->depth_mask || c->stencil_mask)) fb_snap_invalidate(R.rt.depth->serial);
                if (c->depth_mask) { R.clear_d = 1; R.cd = c->depth; }
                if (c->stencil_mask) { R.clear_s = 1; R.cs = (uint32_t)c->stencil; }
                PD("c %llu depth-stencil clear recorded ser=%llu depth=%g depth_mask=%d stencil=%d stencil_mask=%#x", g_stat_pass, R.rt.depth ? (unsigned long long)R.rt.depth->serial : 0ull, c->depth, c->depth_mask, c->stencil, c->stencil_mask);
                break;
            }
            case OP_MULTI_DRAW:
                g_exec_cur = p; g_exec_next = p + h.size;
                if (!g_rc_skip) draw_multi(a);
                g_exec_next = NULL;
                break;
            case OP_DRAW: { if (g_rc_skip) break; if (g_fsm_ntaken && fsm_take(p)) { PD("L %llu face-split draw already drawn in an earlier pass (DM_NVN_FACE_MERGE)", g_stat_pass); break; }
                p_draw t; g_exec_cur = p; g_exec_next = p + h.size; const p_draw *dw = draw_rec(a, h.size, &t); cp_stamp cs = cp_begin(); if (__builtin_expect(DM_IS_MESH_TASKS(dw->prim), 0)) mesh_tasks_draw(dw); else draw_(dw, NULL); cp_end(5, cs); g_exec_next = NULL; break; }   // Lookahead start point
            case OP_DRAW_IDX: { if (g_rc_skip) break; if (g_fsm_ntaken && fsm_take(p)) { PD("L %llu face-split draw already drawn in an earlier pass (DM_NVN_FACE_MERGE)", g_stat_pass); break; }
                p_draw_idx t; g_exec_cur = p; g_exec_next = p + h.size; cp_stamp cs = cp_begin();
                const p_draw_idx *di = draw_idx_rec(a, h.size, &t);
                if (g_ndraw_copy) draw_copy_indexed(di); else draw_(NULL, di);
                g_rp.draw_copy_ib = g_enc ? di->ibuf : 0;
                cp_end(5, cs); g_exec_next = NULL; break; }
            // Do not mark dirty if the state did not change (the game often re-sends the same program / state block / vertex format before each draw; the dirty flag only decides whether to re-fetch the pipeline / depth-stencil object, and equal values mean the same object)
            case OP_BIND_PROGRAM: { state_bind_program(a);
                if (__builtin_expect(passdump(), 0)) { const p_bind_program *b = a; NvProg *pr = S.prog ? prog_get(S.prog) : nil;
                    PD("Y bind_program cmd=%p program=%p stages=%#x vs=%s fs=%s gs=%s",p,(void *)b->prog,b->stages,
                       pr && pr->sh[0] ? pr->sh[0]->key : "-", pr && pr->sh[1] ? pr->sh[1]->key : "-",pr && pr->sh[2] ? pr->sh[2]->key : "-"); }
                break; }
            case OP_SCISSOR: state_scissor(a); break;
            case OP_BIND_STATE: state_bind_state(a); break;
            case OP_BIND_VATTR: state_bind_vattr(a); break;
            case OP_BIND_VSTREAM: state_bind_vstream(a); break;
            case OP_BIND_VBUF1: state_bind_vbuf1(a); break;
            case OP_BIND_UBO_SMALL: state_bind_ubo_small(a); break;
            case OP_BIND_UBO: state_bind_ubo(a); break;
            case OP_BIND_SSBO: state_bind_ssbo(a); break;
            case OP_BIND_TEX1: { const p_bind_tex1 *b = a; state_bind_tex1(a);
                if (__builtin_expect(passdump(), 0)) bind_passdump_cold(b->stage, b->slot, 1, 0);
                break; }
            case OP_BIND_TEX: { const p_bind_handles *b = a; state_op(h.op, a);
                if (__builtin_expect(passdump(), 0)) bind_passdump_cold(b->stage, b->first, b->n, b->defer);
                break; }
            case OP_BIND_VBUF: case OP_BIND_SAMP: case OP_BIND_IMG: case OP_STENCIL:
            case OP_POLY_OFFSET: case OP_DEPTH_RANGE: case OP_DEPTH_CLAMP: case OP_DEPTH_BOUNDS: case OP_PATCH_SIZE: case OP_LINE_WIDTH: case OP_VP_SWIZZLE: case OP_BLEND_COLOR: case OP_ALPHA_REF: case OP_PUSH_CONST: case OP_COPY_STRIDE:
                if (h.op == OP_DEPTH_BOUNDS) g_dbnd_ops++;
                state_op(h.op, a); break;
            // PASSDUMP O lines: the viewports the game sets, with the pass they fall in (one set before its pass opens takes that pass's number, as the P lines do). The D line
            // prints the one a draw used, so a viewport the pass set is told from one carried over. Printed here, not in state_op: look-ahead scans replay state_op too
            case OP_VIEWPORTS: { const p_viewports *b = a; state_op(h.op, a);
                if (passdump()) { unsigned long long pn = g_enc ? g_stat_pass : g_stat_pass + 1; PD("O %llu set_viewports first=%d n=%d", pn, b->first, b->n);
                    for (int i = 0; i < b->n && i < 4; i++) PD("O %llu   vp[%d] = %.0f,%.0f,%.0f,%.0f", pn, b->first + i, b->v[i][0], b->v[i][1], b->v[i][2], b->v[i][3]); }
                break; }
            case OP_TF_BIND: { const p_tf_bind *b = a; PD("Y tf bind %d addr=%#llx size=%llu", b->index, (unsigned long long)b->addr, (unsigned long long)b->size); state_op(h.op, a); break; }
            case OP_TF_STATE: { const p_tf_state *b = a; static const char *const w[4] = {"begin", "end", "pause", "resume"}; PD("Y tf %s ctl=%#llx", w[b->what & 3], (unsigned long long)b->ctl);
                state_op(h.op, a); tf_state_gpu(b); break; }
            case OP_PRIM_RESTART: state_op(h.op, a); break;
            case OP_RAST_DISCARD: PD("Y rasterizer discard %d", ((const p_rast_discard *)a)->on); state_op(h.op, a); break;
            case OP_COPY_B2T: g_fb_tiled_bar = 0; copy_b2t(a, h.size); break;
            case OP_COPY_T2B: g_trst_scan_gen++; g_fb_tiled_bar = 0; copy_t2b(a, h.size); break;
            case OP_COPY_T2T: {
                g_fb_tiled_bar = 0;
                if (g_nbcp && !g_enc) bcp_flush();
                const uint8_t *next = copy_t2t_mip_batch(p);
                if (next != p) { p = next; continue; }
                copy_t2t(a);
                break; }
            case OP_DRAW_TEX: g_fb_tiled_bar = 0; if (g_nbcp && !g_enc) bcp_flush(); draw_tex(a); break;
            case OP_CLEAR_TEX: {
                g_fb_tiled_bar = 0;
                if (g_nbcp && !g_enc) bcp_flush();
                if (lc_push_tex(a)) break;
                const uint8_t *next = clear_tex_batch(p);
                if (next != p) { p = next; continue; }
                clear_tex(a);
                break; }
            case OP_DLSS: g_fb_tiled_bar = 0; if (g_nbcp && !g_enc) bcp_flush(); dlss_eval(a); break;
            case OP_AS_BUILD: g_trst_scan_gen++; if (g_nbcp && !g_enc) bcp_flush(); as_exec_build(a); break;
            case OP_AS_COPY: g_trst_scan_gen++; if (g_nbcp && !g_enc) bcp_flush(); as_exec_copy(a); break;
            case OP_BIND_AS: as_exec_bind(a); break;
            case OP_RT_DISPATCH: g_trst_scan_gen++; g_fb_tiled_bar = 0; if (g_nbcp && !g_enc) bcp_flush(); dispatch_rays(a); break;
            case OP_DISPATCH: g_trst_scan_gen++; if (g_csh_n && csh_take(p)) { PD("H %llu dispatch already run ahead of the pass", g_stat_pass); break; }
                g_fb_tiled_bar = 0; dispatch(a); break;
            case OP_BARRIER: { int32_t bits; memcpy(&bits, a, 4);   // ordered at the next draw pass (barrier_game); inside a pass with shader writes, the pass ends first (swrite_note); in one without, before its next write (prog_swrites)
                int order = g_enc && (bits & (NVN_BARRIER_ORDER_PRIMITIVES_BIT | NVN_BARRIER_ORDER_FRAGMENTS_BIT | NVN_BARRIER_ORDER_FRAGMENTS_TILED_BIT));
                int split = g_enc && g_pass_swrite && (order || (bits & NVN_BARRIER_ORDER_INDIRECT_DATA_BIT));
                // The pass's writes all came from vertex stages (Monolith's skinning draws, one per character, each writing the bone matrices of one shared buffer, then the barrier
                // before the next one): a barrier inside the pass from the vertex stage to the vertex and fragment stages orders them for every later draw and orders the earlier draws'
                // vertex reads before a later write. It cannot order fragments back to vertices or indirect draw argument fetch, so ORDER_INDIRECT_DATA or a fragment barrier after draws
                // that read memory in later stages (order_note) still ends the pass. DM_NVN_VBAR_PASS=0 ends the pass, as before; ab alternates with DM_AB
                int vbar_keep = split && g_pass_swst == 1 && !(bits & NVN_BARRIER_ORDER_INDIRECT_DATA_BIT)
                    && !((bits & (NVN_BARRIER_ORDER_FRAGMENTS_BIT | NVN_BARRIER_ORDER_FRAGMENTS_TILED_BIT)) && g_rp.late_res)
                    && !g_rp.sm_pass && !g_rp.fsp_pass && !(g_rp.vdraws & 2) && vbar_pass_on();
                PD("I %llu barrier bits %#x%s", g_stat_pass, bits, vbar_keep ? " (render pass open; vertex barrier keeps the pass)" : split ? ": ends the pass (shader writes)" : order ? " (render pass open; a later shader write is ordered after its draws)" : g_enc ? " (render pass open)" : "");
                if (vbar_keep) {
                    [g_enc barrierAfterEncoderStages:MTLStageVertex beforeEncoderStages:MTLStageVertex | MTLStageFragment visibilityOptions:resource_vis()];
                    g_order_vbar++; g_rp.vbar = 1; g_rp.vdraws = 0;
                    static int once; if (!once++) MLOG("a game barrier (bits %#x) after vertex-stage shader writes in a draw pass: a barrier from the vertex stage keeps the pass (first case pass %llu)", bits, (unsigned long long)g_stat_pass);
                    PD("M %llu vertex-stage writes before the barrier: a barrier from the vertex stage, the pass goes on", g_stat_pass);
                } else if (split) { rp_end(); static int once; if (!once++) MLOG("a game barrier (bits %#x) after shader writes in a draw pass: the pass ends there (first case pass %llu)", bits, (unsigned long long)g_stat_pass); }
                else if (order) g_rp.order |= (bits & NVN_BARRIER_ORDER_PRIMITIVES_BIT ? 1 : 0) | (bits & (NVN_BARRIER_ORDER_FRAGMENTS_BIT | NVN_BARRIER_ORDER_FRAGMENTS_TILED_BIT) ? 2 : 0);
                if (g_tf_enc && (bits & (NVN_BARRIER_ORDER_PRIMITIVES_BIT | NVN_BARRIER_ORDER_FRAGMENTS_BIT | NVN_BARRIER_ORDER_FRAGMENTS_TILED_BIT))) g_tf_bar = 1;   // the next capture of the open capture pass waits for its earlier ones (tf_order)
                if (bits & GAME_BARRIER_FULL) {
                    g_trst_scan_gen++;
                    if (g_mdx_wr != ~0ull && g_mdx_wr != g_vbuf_write_epoch) g_mdx_epoch++;   // a draw may have written a record or count that was copied before it (g_mdx_wr)
                    if (g_ixc_wr != ~0ull && g_ixc_wr != g_vbuf_write_epoch) { g_ixc_n = 0; g_ixc_wr = ~0ull; }   // indirect quad / fan / 8-bit conversions read GPU-written records and index buffers
                    if (g_wide_wr != ~0ull && g_wide_wr != g_vbuf_write_epoch) { g_wide_n = 0; g_wide_wr = ~0ull; }
                    if (g_trst_wr != ~0ull && g_trst_wr != g_vbuf_write_epoch) { g_trst_n = 0; g_trst_wr = ~0ull; }
                    if (g_mdi_wr != ~0ull && g_mdi_wr != g_vbuf_write_epoch) { g_mdi_epoch = ~0ull; g_mdi_wr = ~0ull; }
                }
                if (bits & (NVN_BARRIER_ORDER_FRAGMENTS_BIT | NVN_BARRIER_ORDER_PRIMITIVES_BIT)) g_fb_tiled_bar = 0;   // full fragment/primitive barrier permits cross-pixel reads
                else if (bits & NVN_BARRIER_ORDER_FRAGMENTS_TILED_BIT) g_fb_tiled_bar = 1;   // fb_tile_plan's 'tiled' calls
                // Pure ordering / descriptor / zcull barriers (e.g. 0x3 ORDER_PRIMITIVES | ORDER_FRAGMENTS) do not invalidate texture or shader caches;
                // advance g_fb_bar only on cache-invalidating, tiled-feedback, or unknown higher barrier bits.
                enum { FB_BAR_NON_CACHE = NVN_BARRIER_ORDER_PRIMITIVES_BIT | NVN_BARRIER_ORDER_FRAGMENTS_BIT | NVN_BARRIER_ORDER_INDIRECT_DATA_BIT | NVN_BARRIER_INVALIDATE_TEXTURE_DESCRIPTOR_BIT | NVN_BARRIER_INVALIDATE_ZCULL_BIT };
                if (bits) { g_game_barrier |= bits; if (bits & ~FB_BAR_NON_CACHE) g_fb_bar++; if (bits & ~(FB_BAR_NON_CACHE | NVN_BARRIER_INVALIDATE_SHADER_BIT)) g_fb_tex_bar++; g_dsp_game_bar = 1; } break; }   // g_fb_bar / g_fb_tex_bar: snapshots taken before a cache-invalidating barrier are stale (see fb_prepare)
            case OP_SET_TEX_POOL: case OP_SET_SAMP_POOL: state_op(h.op, a); break;
            default: break;
        }
        p += h.size;
        if (g_rg_redirect) { p = g_rg_redirect; g_rg_redirect = NULL; }   // a level-grouped run (rg_plan) replays from its copy
    }
}

int mtl_sub_can_coalesce(int has_write) {
    // Coalesce consecutive NQ_COMMANDS nodes unless a TF encoder, pending CopyBufferToBuffer
    // stamp (ubwp_since), tracked GPU write outside an open render pass, shader write, dirty
    // bindless alias, or pending mtl_sub_begin() CPU->GPU sync requires a submission boundary.
    // Open compute/blit encoders (g_blit) coalesce cleanly: mtl_sub_coalesce_step() arms an
    // intra-encoder barrier (g_dsp_game_bar + full copy ranges) before the next dispatch or copy.
    if (g_tf_enc || g_b2b_n || g_b2b_notes_pend || (g_enc && g_pass_swrite) || g_nua_bdirty || g_pkg_kept || g_nmovie_kept) return 0;
    if (has_write && !g_enc) return 0;
    if (atomic_load_explicit(&g_wt_pending, memory_order_acquire)) return 0;
    if (atomic_load_explicit(&g_big_retire_n, memory_order_acquire)) return 0;
    if (nvn_sparse_gen() != g_sp_noted || atomic_load_explicit(&g_prun_gen, memory_order_acquire) != g_prun_noted ||
        nvn_sparse_shadow_gen() != g_sp_sh_noted || nvn_dirty_sparse_log_now() != g_sp_dlog_noted) return 0;
    { int nvn_shadow_pending(void); if (nvn_shadow_pending()) return 0; }
    return 1;
}
void mtl_sub_coalesce_step(int sync_barrier, int ub_changed, int queue_switch, int new_job) {
    if (ub_changed) { g_ubs_gen++; g_ubo_rc_gen++; }
    if (new_job) {
        g_pkg_sub_serial++;
        pkg_hot_edges_poll();
        treg_sampled_pkg_notes(0);
        if (g_rp_wrote_buf) g_game_barrier |= GAME_BARRIER_FULL;
    }
    g_mdx_epoch++; g_mdx_stop = NULL; g_trst_scan_gen++;
    if (sync_barrier) {
        sub_flush_passes();
        if (g_side_enc) side_end();
        if (g_nrtmd) rt_mirror_drain();
        if (queue_switch) {
            rt_preserve_bound();
            queue_program_preserve();
        }
        g_game_barrier |= GAME_BARRIER_FULL;
        g_fb_bar++; g_fb_tex_bar++;
        g_dsp_game_bar = 1;
    }
    if (g_blit && g_blit_ops) {
        g_dsp_game_bar = 1;
        g_bw_lo[0] = 0; g_bw_hi[0] = ~0ull; g_bw_n = 1; g_br_n = 0;
        g_dw_lo[0] = 0; g_dw_hi[0] = ~0ull; g_dw_n = 1; g_dr_n = 0;
    }
}

void mtl_res_snapshot(mtl_res_count *out) {
    memset(out, 0, sizeof *out);
    out->pso = g_pso.n + g_pso_warm.n;
    out->cps = g_cps.n + g_cps_warm.n;
    out->dss = g_dss.n;
    out->shaders = (uint32_t)(g_shcache ? g_shcache.count : 0);
    c1_stats(&out->c1_bufs, &out->c1_alloc, &out->c1_data);
    os_unfair_lock_lock(&g_smu);
    out->live_tex = own_stats_locked().live;
    os_unfair_lock_unlock(&g_smu);
    os_unfair_lock_lock(&g_mu);
    out->pools = (uint32_t)g_npool;
    out->pool_adds = g_pool_adds;
    os_unfair_lock_unlock(&g_mu);
    os_unfair_lock_lock(&g_rmu);
    out->view_slots = (uint32_t)g_ntreg;
    for (int i = 0; i < g_ntreg; i++) if (g_treg[i].view) out->view_nonnull++;
    for (int i = 0; i < g_nsreg; i++) if (g_sview[i]) out->sview_nonnull++;
    os_unfair_lock_unlock(&g_rmu);
}
// Resource counts (read by long-run stability L3): the host calls it per game tick / event (every 250 ticks, loading screen dismissed, exit), not sampled by wall clock / present count.
// Line format: [nvn] resource counts tick <tick number> <trigger>: <name> <value> ... (names contain no spaces, single-space separated); new fields are appended to the end of this line
void mtl_res_counts(uint32_t tick, const char *why) {
    mtl_res_count c;
    mtl_res_snapshot(&c);
    int dl, du; uint64_t da; nvn_dirty_slot_stats(&dl, &du, &da);
    LOG("[nvn] resource counts tick %u %s: render_pipelines %u compute_pipelines %u shaders %u depth_stencil_states %u views_nonnull %u view_slots %u live_textures %u pools_live %u pools_total %llu sampler_views_nonnull %u dirty_ranges_live %d dirty_ranges_total %llu c1_buffers %u c1_bytes %llu c1_used %llu",
        tick, why, c.pso, c.cps, c.shaders, c.dss, c.view_nonnull, c.view_slots, c.live_tex,
        c.pools, (unsigned long long)c.pool_adds, c.sview_nonnull, dl, (unsigned long long)da, c.c1_bufs, (unsigned long long)c.c1_alloc, (unsigned long long)c.c1_data);
}
// ---------- DM_NVN_TEXDUMP=frame number:path (see td_target_path for %d): save each color render target used by that frame as an image ----------
// Diagnostic: before the first render pass of the next frame is opened, wait for the GPU to finish, then draw each one (the mip level used by that frame) by full-screen sampling into RGBA8 and save as PNG (float formats are clamped to [0,1])
static long g_td_frame = -2; static const char *g_td_path; static NSMutableArray *g_td_list; static int g_td_done;
static pthread_mutex_t g_td_req_mu = PTHREAD_MUTEX_INITIALIZER;
static _Atomic int g_td_req_pending;
static char *g_td_req_path, *g_td_path_owned;
static long g_td_req_frame;
// DM_NVN_TEXDUMP=layers=<n>:path: the first frame with at least n draws into single layers of small (at most 64x64) array or cube texture levels, counted per pass or slice-merged layer
// (Breath of the Wild's cube map filter frame, every tenth: about 150 against 20): its targets are kept frame by frame and dumped when such a frame ends, the same frame with or without DM_NVN_SLICE_MERGE
static int g_td_layers, g_td_lcount; static long g_td_lframe = -1;
static void td_arm_frame(long frame, const char *path) {
    char *copy = path ? strdup(path) : NULL;
    if (!copy) return;
    pthread_mutex_lock(&g_td_req_mu);
    free(g_td_req_path);
    g_td_req_path = copy;
    g_td_req_frame = frame;
    atomic_store_explicit(&g_td_req_pending, 1, memory_order_release);
    pthread_mutex_unlock(&g_td_req_mu);
}
static void td_apply_pending(void) {
    if (!__builtin_expect(atomic_load_explicit(&g_td_req_pending, memory_order_acquire), 0)) return;
    pthread_mutex_lock(&g_td_req_mu);
    char *path = g_td_req_path; long frame = g_td_req_frame;
    g_td_req_path = NULL;
    atomic_store_explicit(&g_td_req_pending, 0, memory_order_release);
    pthread_mutex_unlock(&g_td_req_mu);
    if (!path) return;
    free(g_td_path_owned);
    g_td_path_owned = path;
    g_td_path = path;
    g_td_list = [NSMutableArray array];
    g_td_done = 0;
    g_td_layers = 0;   // otherwise layers= moves the target to each new frame
    g_td_lcount = 0;
    g_td_lframe = -1;
    g_td_frame = frame;
}
static void td_layer_count(id<MTLTexture> t, NSUInteger lv) { if (t && (t.textureType == MTLTextureType2DArray || t.textureType == MTLTextureTypeCube) && MAX(t.width >> lv, 1ul) <= 64) g_td_lcount++; }
static void td_joined(const fsm_draw *m) {
    if (g_td_layers && !g_td_done && g_td_frame == (long)atomic_load(&g_cur_frame)) td_layer_count(tex_made(m->rt.color[0]), m->level);
}
static void td_remember(id<MTLTexture> t, uint64_t ser, NSUInteger lv, NSUInteger sl) {
    if (t.textureType != MTLTextureType2DArray) sl = 0;
    for (NSArray *e in g_td_list) if (e.count < 5 && [e[1] unsignedLongLongValue] == ser && [e[2] unsignedIntegerValue] == lv && [e[3] unsignedIntegerValue] == sl) return;
    [g_td_list addObject:@[t, @(ser), @(lv), @(sl)]];
}
static void td_dump(void);
// DM_NVN_TEXDUMP=size=WxH:path instead picks the frame by content: the first frame that opens a render pass whose first color attachment level is WxH (for one-off work whose frame differs between runs)
static unsigned g_td_w, g_td_h;
void td_note(MTL4RenderPassDescriptor *pd, NSUInteger nc) {
    td_apply_pending();
    if (g_td_frame == -2) { const char *e = getenv("DM_NVN_TEXDUMP"), *c = e ? strchr(e, ':') : NULL; g_td_frame = c ? atol(e) : -1; g_td_path = c ? c + 1 : NULL; g_td_list = [NSMutableArray array];
        if (c && !strncmp(e, "size=", 5) && sscanf(e + 5, "%ux%u", &g_td_w, &g_td_h) == 2) g_td_frame = LONG_MAX;
        if (c && !strncmp(e, "layers=", 7)) { g_td_layers = atoi(e + 7); g_td_frame = (long)atomic_load(&g_cur_frame); } }
    if (g_td_frame < 0 || g_td_done) return;
    long f = (long)atomic_load(&g_cur_frame);
    if (g_td_layers) {
        if (f != g_td_lframe) { if (g_td_lframe >= 0 && g_td_lcount >= g_td_layers) { MLOG("[texdump] frame %ld: %d draws into small array / cube layers", g_td_lframe, g_td_lcount); g_td_frame = g_td_lframe; td_dump(); return; }
            g_td_lframe = f; g_td_frame = f; g_td_lcount = 0; [g_td_list removeAllObjects]; }
        if (nc) td_layer_count(pd.colorAttachments[0].texture, pd.colorAttachments[0].level); }
    if (g_td_frame == LONG_MAX) { id<MTLTexture> t0 = nc ? pd.colorAttachments[0].texture : nil; NSUInteger lv = pd.colorAttachments[0].level;
        if (t0 && MAX(t0.width >> lv, 1ul) == g_td_w && MAX(t0.height >> lv, 1ul) == g_td_h) { g_td_frame = f; MLOG("[texdump] first %ux%u render target at frame %ld: dumping this frame", g_td_w, g_td_h, f); } }
    if (f > g_td_frame) { td_dump(); return; }
    if (f != g_td_frame) return;
    for (NSUInteger i = 0; i < nc && i < 8; i++) {
        MTLRenderPassColorAttachmentDescriptor *c = pd.colorAttachments[i]; id<MTLTexture> t = c.texture; if (!t) continue;
        uint64_t ser = pass_color_serial(i);
        if (g_rp.fsp_pass && t.textureType == MTLTextureType2DArray) {
            const uint8_t *layers = i ? g_fsm[i - 1].layer : g_rp.fsp_layer;
            int n = i ? g_fsm[i - 1].n : g_rp.fsp_n;
            for (int k = 0; k < n; k++) td_remember(t, ser, c.level, c.slice + layers[k]);
        } else td_remember(t, ser, c.level, g_rp.sm_pass ? (NSUInteger)g_rp.sm_cur : c.slice);
    }
}
void td_note_layer(id<MTLTexture> t, uint64_t ser, NSUInteger lv, NSUInteger sl, int first) {   // a slice-merged pass's other layers (see g_sm_plan)
    if (g_td_frame < 0 || g_td_done || g_td_frame == LONG_MAX || (long)atomic_load(&g_cur_frame) != g_td_frame || !t) return;
    if (g_td_layers && first) td_layer_count(t, lv);
    td_remember(t, ser, lv, sl);
}
// Both raw dumps lay out one sample per texel. TEXINFO can select a multisample source alongside its single-sample resolve.
static id<MTLTexture> texraw_source(uint64_t serial) {
    // Keep the object alive across the GPU wait without recording a replay use of a retired serial.
    os_unfair_lock_lock(&g_smu);
    id o = (__bridge id)own_peek_ref_locked(serial);
    os_unfair_lock_unlock(&g_smu);
    if ([o isKindOfClass:[NvPkg class]]) o = ((NvPkg *)o)->tex;   // a texture from the game's files
    if (!o || ![o conformsToProtocol:@protocol(MTLTexture)]) { MLOG("[texraw] ser=%llu: no host texture", (unsigned long long)serial); return nil; }
    id<MTLTexture> t = o;
    if (t.storageMode == MTLStorageModeMemoryless || t.pixelFormat == MTLPixelFormatInvalid || t.framebufferOnly || t.sampleCount != 1 || t.textureType == MTLTextureTypeTextureBuffer) {
        MLOG("[texraw] ser=%llu: skipping texture (type %lu, samples %lu, storage %lu)", (unsigned long long)serial, (unsigned long)t.textureType, (unsigned long)t.sampleCount, (unsigned long)t.storageMode); return nil;
    }
    return t;
}
// The Mac's DM_CTL "texraw <serial>[.<level>] <path>" (hle_hid.c): one level of every slice (a cube's six faces) of the host texture behind a serial, raw, after the GPU finishes (header line: width height Metal format bytes per row, then the slice count when above one);
// for a texture that is no render target (a default texture, a lookup table) whose content a shader depends on
void dm_gfx_texraw(uint64_t serial, unsigned level, const char *path) { @autoreleasepool {
    id<MTLTexture> t = texraw_source(serial); if (!t) return;
    if (level >= t.mipmapLevelCount) { MLOG("[texraw] ser=%llu: no level %u (%lu levels)", (unsigned long long)serial, level, (unsigned long)t.mipmapLevelCount); return; }
    mtl_finish_gpu();
    NSUInteger w = mip_extent(t.width, level), h = mip_extent(t.height, level);
    NSUInteger row = w * 16, sz = row * h;   // keep the padded file layout, enough for a whole BC block even at 1x1
    int d3 = t.textureType == MTLTextureType3D;   // a 3D texture: every depth slice, as slices
    NSUInteger ns = d3 ? mip_extent(t.depth, level) : (t.textureType == MTLTextureTypeCube || t.textureType == MTLTextureTypeCubeArray ? 6 : 1) * MAX(t.arrayLength, 1u);   // every slice (a cube's six faces), one after another
    id<MTLBuffer> buf = [g_dev newBufferWithLength:sz * ns options:MTLResourceStorageModeShared];
    if (!buf) { MLOG("[texraw] cannot allocate %lu bytes", (unsigned long)(sz * ns)); return; }
    id<MTLCommandBuffer> cb = q_cb(); id<MTLBlitCommandEncoder> b = [cb blitCommandEncoder];
    if (!b) { MLOG("[texraw] cannot start blit"); return; }
    MTLBlitOption bo = t.pixelFormat == MTLPixelFormatDepth32Float_Stencil8 ? MTLBlitOptionDepthFromDepthStencil : MTLBlitOptionNone;
    for (NSUInteger s = 0; s < ns; s++)
        [b copyFromTexture:t sourceSlice:d3 ? 0 : s sourceLevel:level sourceOrigin:MTLOriginMake(0, 0, d3 ? s : 0) sourceSize:MTLSizeMake(w, h, 1) toBuffer:buf destinationOffset:sz * s destinationBytesPerRow:row destinationBytesPerImage:sz options:bo];
    [b endEncoding]; [cb commit]; [cb waitUntilCompleted];
    if (cb.status != MTLCommandBufferStatusCompleted) { MLOG("[texraw] blit failed: %s", cb.error ? cb.error.localizedDescription.UTF8String : "unknown"); return; }
    FILE *f = fopen(path, "wb");
    if (!f) { MLOG("[texraw] cannot open %s: %s", path, strerror(errno)); return; }
    fprintf(f, "%lu %lu %lu %lu", (unsigned long)w, (unsigned long)h, (unsigned long)t.pixelFormat, (unsigned long)row);
    if (ns > 1) fprintf(f, " %lu", (unsigned long)ns);
    fputc('\n', f);
    size_t written = fwrite(buf.contents, 1, sz * ns, f);
    if (fclose(f) || written != sz * ns) { MLOG("[texraw] write failed: %s", path); return; }
    const uint8_t *p = buf.contents;
    MLOG("[texraw] ser=%llu level %u %lux%lu format %lu type %lu → %s; first bytes %02x %02x %02x %02x %02x %02x %02x %02x", (unsigned long long)serial, level, (unsigned long)w, (unsigned long)h, (unsigned long)t.pixelFormat, (unsigned long)t.textureType, path, p[0], p[1], p[2], p[3], p[4], p[5], p[6], p[7]);
} }
// The Mac's DM_CTL "texlist <NVN target>" (hle_hid.c): the registered textures of that target (2 = 3D), with their storage (guest address, size) and block-linear layout, for "memdump"
void dm_gfx_texlist(int target) {
    os_unfair_lock_lock(&g_rmu);
    for (int i = 0; i < g_ntreg; i++) { const tex_t *t = &g_treg[i].t; if (!g_treg[i].ok || t->d.target != target) continue;
        MLOG("[texlist] tid=%d ser=%llu target %d %ux%ux%u format %#x levels %u flags %#x storage %p size %#llx block height/depth log2 %u/%u", i, (unsigned long long)t->serial, t->d.target,
             t->d.width, t->d.height, t->d.depth, t->d.format, t->d.levels, t->d.flags, (void *)t->mem, (unsigned long long)t->L.size, t->L.tileH, t->L.tileD); }
    os_unfair_lock_unlock(&g_rmu);
}
// For the crash dump (crash.c) and DM_CTL addr: what is known of an address. Read without the locks (the process is going), so a table being changed at that moment may print nonsense.
// g_pools and g_treg are read through their current pointer and count; g_gww is guarded with os_unfair_lock_trylock(&g_gww_lk) (like nvn_vpool_note) so a concurrent realloc cannot fault
void dm_gfx_addr_note(uint64_t a, char *note, size_t n) {
    size_t k = 0; note[0] = 0;
    #define NOTE(...) do { if (k < n) { int w = snprintf(note + k, n - k, __VA_ARGS__); if (w > 0) k += (size_t)w; } } while (0)
    const pool_ent *pl = g_pools; int np = g_npool;
    for (int i = 0; pl && i < np; i++) if (a >= pl[i].lo && a < pl[i].hi) { NOTE(" memory pool %#lx..%#lx (+%#llx)", (unsigned long)pl[i].lo, (unsigned long)pl[i].hi, (unsigned long long)(a - pl[i].lo)); break; }
    const treg_t *tr = g_treg; int nt = g_ntreg, shown = 0;
    for (int i = 0; tr && i < nt && shown < 2; i++) { const tex_t *t = &tr[i].t; uint64_t m = (uint64_t)(uintptr_t)t->mem;
        if (tr[i].ok && m && a >= m && a < m + t->L.size) { NOTE(" texture ser=%llu %ux%u format %#x storage +%#llx", (unsigned long long)t->serial, t->d.width, t->d.height, t->d.format, (unsigned long long)(a - m)); shown++; } }
    uint64_t pg = a >> 12, done = atomic_load(&g_done); const gw_set *s = &g_gwx[gw_slot(pg)];
    uint64_t wf = 0; int shared = 0;
    for (int w = 0; w < GW_WAYS; w++) if (s->page[w] == pg && s->fence[w] > wf) wf = s->fence[w];
    if (g_um) { const um_ent *m = &g_um[um_slot(pg)]; if (m->page == pg && m->fence > wf) wf = m->fence; }
    if (s->over_fence > wf) { wf = s->over_fence; shared = 1; }
    if (wf) NOTE(" GPU write recorded on the page%s: fence %llu (completed %llu, last %llu)", shared ? " (shared set)" : "", (unsigned long long)wf, (unsigned long long)done, (unsigned long long)mtl_last_fence());
    if (os_unfair_lock_trylock(&g_gww_lk)) {
        int i = gwi_first(&g_gww, a);
        if (i < g_gww.n && a >= g_gww.v[i].lo && a < g_gww.v[i].hi)
            NOTE(" in a large GPU write %#llx..%#llx: fence %llu", (unsigned long long)g_gww.v[i].lo, (unsigned long long)g_gww.v[i].hi, (unsigned long long)g_gww.v[i].fence);
        os_unfair_lock_unlock(&g_gww_lk);
    } else {
        NOTE(" (large GPU writes busy)");
    }
    id<MTLBuffer> gm = g_gmem_buf;   // the raw global memory table (gmem_map): what a raw load or store of the address reaches
    if (gm) { const uint64_t *t = (const uint64_t *)gm.contents; int hit = 0;
        for (int k = 1; k < DMSH_GMEM_MAP_ENTRIES && t[(size_t)k * (DMSH_GMEM_MAP_ENTRY / 8)] != ~0ull; k++) { const uint64_t *e = t + (size_t)k * (DMSH_GMEM_MAP_ENTRY / 8); if (a >= e[0] && a < e[1]) { hit = k; break; } }
        if (hit) NOTE(" raw memory table entry %d", hit);
        else NOTE(" in no raw memory table entry (a raw load reads 0, a store is dropped)%s", addr_meets((uintptr_t)a, (uintptr_t)a + 1) ? "" : "; no pool address given in it"); }
    { char vn[200]; void nvn_vpool_note(uint64_t, char *, size_t); nvn_vpool_note(a, vn, sizeof vn); NOTE("%s", vn); }
    #undef NOTE
}
// The next frame's targets, on request (the Mac's DM_CTL "texdump <path>", hle_hid.c): staged under g_td_req_mu and applied by td_note() on the replay thread
void dm_gfx_texdump_next(const char *path) {
    td_arm_frame((long)atomic_load(&g_cur_frame) + 1, path);
}
// The decimal index has one digit each for layer and mip. Layer 10 would overwrite the next texture's layer 0.
static int td_target_path(char *path, size_t cap, uint64_t ser, NSUInteger sl, NSUInteger lv, int pass) {
    if (pass < 0 && sl < 10 && lv < 10 && ser <= (INT_MAX - sl * 10 - lv) / 100)
        return (size_t)snprintf(path, cap, g_td_path, (int)(ser * 100 + sl * 10 + lv)) < cap;
    size_t n = snprintf(path, cap, g_td_path, 0);
    if (n >= cap) return 0;
    char tail[80];
    if (pass >= 0) snprintf(tail, sizeof tail, "_s%03d_%llu_%lu", pass, (unsigned long long)ser, (unsigned long)lv);
    else snprintf(tail, sizeof tail, "_t%llu_l%lu_m%lu", (unsigned long long)ser, (unsigned long)sl, (unsigned long)lv);
    size_t len = strlen(tail);
    if (n + len >= cap) return 0;
    char *slash = strrchr(path, '/'), *dot = strrchr(slash ? slash + 1 : path, '.');
    if (!dot) dot = path + n;
    memmove(dot + len, dot, strlen(dot) + 1); memcpy(dot, tail, len);
    return 1;
}
static void td_dump(void) {
    g_td_done = 1;
    rp_end(); enc_close_blit();
    mtl_finish_gpu();
    static id<MTLRenderPipelineState> ps; static id<MTLSamplerState> sp;
    if (!ps) {
        static const char *src_msl =
            "#include <metal_stdlib>\nusing namespace metal;\n"
            "struct V { float4 p [[position]]; float2 uv; };\n"
            "vertex V vs(uint id [[vertex_id]]) { float2 uv = float2((id << 1) & 2, id & 2); V o; o.p = float4(uv * float2(2, -2) + float2(-1, 1), 0, 1); o.uv = uv; return o; }\n"
            "fragment float4 fs(V in [[stage_in]], texture2d<float> t [[texture(0)]], sampler s [[sampler(0)]]) { float4 c = t.sample(s, in.uv); return float4(c.rgb, 1); }\n";
        NSError *e = nil; id<MTLLibrary> lib = dev_lib(@(src_msl), &e);
        MTLRenderPipelineDescriptor *d = [MTLRenderPipelineDescriptor new];
        d.vertexFunction = [lib newFunctionWithName:@"vs"]; d.fragmentFunction = [lib newFunctionWithName:@"fs"];
        d.colorAttachments[0].pixelFormat = MTLPixelFormatRGBA8Unorm;
        ps = dev_rps(d, &e);
        MTLSamplerDescriptor *sd = [MTLSamplerDescriptor new]; sp = [g_dev newSamplerStateWithDescriptor:sd];
        if (!ps) { MLOG("[RED] TEXDUMP pipeline failed %s", e.localizedDescription.UTF8String); return; }
    }
    MLOG("[texdump] frame %ld: %lu color targets", g_td_frame, (unsigned long)g_td_list.count);
    // DM_NVN_TEXRAW=index,...: save raw bytes by texture index (including 3D; file: %d in the path is replaced with the index, suffix .raw, first-line text header: width height depth format bytes-per-row)
    char info[21 * TEXINFO_MAX];   // Expand the selection for this dump only. A later dump can have more matches.
    for (const char *q = getenv("DM_NVN_TEXRAW"); q && *q; q = strchr(q, ',') ? strchr(q, ',') + 1 : q + strlen(q)) {
        if (!strncmp(q, "info", 4)) {   // DM_NVN_TEXRAW=info: the textures remembered by DM_NVN_TEXINFO
            uint64_t selected[TEXINFO_MAX];
            os_unfair_lock_lock(&g_texinfo_lk);
            int n = g_texinfo_n; memcpy(selected, g_texinfo_ser, sizeof selected);
            os_unfair_lock_unlock(&g_texinfo_lk);
            if (!n) continue;
            size_t o = 0; for (int i = 0; i < n; i++) o += snprintf(info + o, sizeof info - o, "%s%llu", i ? "," : "", (unsigned long long)selected[i]);
            q = info; MLOG("[texraw] info → %s", q);
        }
        uint64_t ser = (uint64_t)atoll(q);
        id<MTLTexture> t = texraw_source(ser); if (!t) continue;
        NSUInteger w = t.width, h = t.height, dz = t.depth;
        size_t bpp = mtl_pf_bytes(t.pixelFormat), row = w * (bpp ? bpp : 4);   // keep the old padding for depth and compressed formats
        if (mtl_fmt_block(t.pixelFormat)) {
            size_t block = mtl_pf_block_bytes(t.pixelFormat);
            if (!block) { MLOG("[texraw] ser=%llu: unknown block size for format %lu", ser, (unsigned long)t.pixelFormat); continue; }
            row = (row + block - 1) / block * block;   // even a 1x1 texture needs a whole block
        }
        size_t img = row * h;
        id<MTLBuffer> buf = [g_dev newBufferWithLength:img * dz options:MTLResourceStorageModeShared];
        if (!buf) { MLOG("[texraw] ser=%llu: cannot allocate %zu bytes", ser, img * dz); continue; }
        id<MTLCommandBuffer> cb = q_cb(); id<MTLBlitCommandEncoder> b = [cb blitCommandEncoder];
        if (!b) { MLOG("[texraw] ser=%llu: cannot start blit", ser); continue; }
        MTLBlitOption bo = t.pixelFormat == MTLPixelFormatDepth32Float_Stencil8 ? MTLBlitOptionDepthFromDepthStencil : MTLBlitOptionNone;   // depth-stencil: the 32-bit float depth plane only
        [b copyFromTexture:t sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0, 0, 0) sourceSize:MTLSizeMake(w, h, dz) toBuffer:buf destinationOffset:0 destinationBytesPerRow:row destinationBytesPerImage:img options:bo];
        [b endEncoding]; [cb commit]; [cb waitUntilCompleted];
        if (cb.status != MTLCommandBufferStatusCompleted) { MLOG("[texraw] ser=%llu: blit failed: %s", ser, cb.error ? cb.error.localizedDescription.UTF8String : "unknown"); continue; }
        char path[1024];
        if ((size_t)snprintf(path, sizeof path, g_td_path, (int)ser) >= sizeof path || strlcat(path, ".raw", sizeof path) >= sizeof path) {
            MLOG("[texraw] ser=%llu: path too long", ser); continue;
        }
        FILE *f = fopen(path, "wb");
        if (!f) { MLOG("[texraw] cannot open %s: %s", path, strerror(errno)); continue; }
        fprintf(f, "%lu %lu %lu %lu %zu\n", (unsigned long)w, (unsigned long)h, (unsigned long)dz, (unsigned long)t.pixelFormat, row);
        size_t written = fwrite(buf.contents, 1, img * dz, f);
        if (fclose(f) || written != img * dz) { MLOG("[texraw] write failed: %s", path); continue; }
        MLOG("[texraw] ser=%llu %lux%lux%lu format %lu → %s", ser, (unsigned long)w, (unsigned long)h, (unsigned long)dz, (unsigned long)t.pixelFormat, path);
    }
    const char *sr = getenv("DM_NVN_SNAPRAW");
    int snapraw = sr && *sr && strcmp(sr, "0") && strcmp(sr, "off");
    for (NSArray *e in g_td_list) {
        id<MTLTexture> t = e[0]; uint64_t ser = [e[1] unsignedLongLongValue]; NSUInteger lv = [e[2] unsignedIntegerValue], sl = [e[3] unsignedIntegerValue];
        if (t.textureType != MTLTextureType2D && t.textureType != MTLTextureType2DArray) { MLOG("[texdump] ser=%llu type %lu skipped", ser, (unsigned long)t.textureType); continue; }
        char path[1024];
        if (!td_target_path(path, sizeof path, ser, sl, lv, -1)) { MLOG("[RED] TEXDUMP path too long for ser=%llu", ser); continue; }
        size_t bpp = snapraw ? mtl_pf_bytes(t.pixelFormat) : 0;
        if (snapraw && !bpp) MLOG("[texdump] ser=%llu format %lu unsupported for SNAPRAW, skipping raw file", ser, (unsigned long)t.pixelFormat);
        if (bpp) {   // Also save the raw bytes (converting an HDR target to an 8-bit image truncates; first-line text header: width height format bytes-per-row)
            NSUInteger rw = MAX(t.width >> lv, 1u), rh = MAX(t.height >> lv, 1u);
            id<MTLBuffer> rb = [g_dev newBufferWithLength:rw * rh * bpp options:MTLResourceStorageModeShared];
            id<MTLCommandBuffer> rc = q_cb(); id<MTLBlitCommandEncoder> bb = [rc blitCommandEncoder];
            [bb copyFromTexture:t sourceSlice:sl sourceLevel:lv sourceOrigin:MTLOriginMake(0, 0, 0) sourceSize:MTLSizeMake(rw, rh, 1) toBuffer:rb destinationOffset:0 destinationBytesPerRow:rw * bpp destinationBytesPerImage:rw * rh * bpp];
            [bb endEncoding]; [rc commit]; [rc waitUntilCompleted];
            char rp_[sizeof path + 20];
            if (e.count > 4) snprintf(rp_, sizeof rp_, "%s_s%03d.raw", path, [e[4] intValue]);
            else snprintf(rp_, sizeof rp_, "%s.raw", path);
            FILE *f = fopen(rp_, "wb"); if (f) { fprintf(f, "%lu %lu %lu %zu\n", (unsigned long)rw, (unsigned long)rh, (unsigned long)t.pixelFormat, rw * bpp); fwrite(rb.contents, 1, rw * rh * bpp, f); fclose(f); }
        }
        id<MTLTexture> v = [t newTextureViewWithPixelFormat:t.pixelFormat textureType:MTLTextureType2D levels:NSMakeRange(lv, 1) slices:NSMakeRange(sl, 1)];
        NSUInteger w = MAX(t.width >> lv, 1u), h = MAX(t.height >> lv, 1u);
        MTLTextureDescriptor *od = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA8Unorm width:w height:h mipmapped:NO];
        od.usage = MTLTextureUsageRenderTarget | MTLTextureUsageShaderRead; od.storageMode = MTLStorageModePrivate;
        id<MTLTexture> o = [g_dev newTextureWithDescriptor:od];
        id<MTLCommandBuffer> cb = q_cb();
        MTLRenderPassDescriptor *rp = [MTLRenderPassDescriptor renderPassDescriptor];
        rp.colorAttachments[0].texture = o; rp.colorAttachments[0].loadAction = MTLLoadActionDontCare; rp.colorAttachments[0].storeAction = MTLStoreActionStore;
        id<MTLRenderCommandEncoder> en = [cb renderCommandEncoderWithDescriptor:rp];
        [en setRenderPipelineState:ps]; [en setFragmentTexture:v atIndex:0]; [en setFragmentSamplerState:sp atIndex:0];
        [en drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:3]; [en endEncoding]; [cb commit]; [cb waitUntilCompleted];
        if (e.count > 4 && !td_target_path(path, sizeof path, ser, sl, lv, [e[4] intValue])) { MLOG("[RED] TEXSNAP path too long for ser=%llu", ser); continue; }
        MLOG("[texdump] ser=%llu lv=%lu layer %lu format %lu %lux%lu", ser, (unsigned long)lv, (unsigned long)sl, (unsigned long)t.pixelFormat, (unsigned long)w, (unsigned long)h);
        shot(o, path, 0, NULL);
    }
    [g_td_list removeAllObjects];
}
// DM_NVN_TEXSNAP=in-frame index,... (together with the frame number and path of DM_NVN_TEXDUMP): as soon as these render passes end, copy their color attachments and save them together with the end-of-frame dump
// (the same target is often cleared and reused within a frame, so the end-of-frame state cannot reflect the output of intermediate passes); saved as <TEXDUMP path with %d = 0>_s<in-frame index>_<serial>_<level>.png
static int g_ts_idx[64], g_ts_n = -1, g_ts_on; static uint64_t g_ts_first, g_ts_curf = ~0ull;
static __strong id<MTLTexture> g_ts_att[8]; static uint64_t g_ts_ser[8]; static NSUInteger g_ts_lv[8]; static int g_ts_na;
void ts_note(MTL4RenderPassDescriptor *pd, NSUInteger nc) {
    if (g_ts_n < 0) { g_ts_n = 0; const char *e = getenv("DM_NVN_TEXSNAP");
        for (const char *q = e; q && *q && g_ts_n < 64; q = strchr(q, ',') ? strchr(q, ',') + 1 : q + strlen(q)) g_ts_idx[g_ts_n++] = atoi(q); }
    g_ts_on = 0; if (!g_ts_n || g_td_frame < 0 || g_td_done) return;
    uint64_t f = atomic_load(&g_cur_frame); if (f != g_ts_curf) { g_ts_curf = f; g_ts_first = g_stat_pass; }
    if ((long)f != g_td_frame) return;
    int idx = (int)(g_stat_pass - g_ts_first); for (int i = 0; i < g_ts_n; i++) if (g_ts_idx[i] == idx) g_ts_on = idx + 1;
    g_ts_na = 0; if (!g_ts_on) return;
    for (NSUInteger i = 0; i < nc && i < 8; i++) { id<MTLTexture> t = pd.colorAttachments[i].texture; if (!t) continue;
        uint64_t ser = pass_color_serial(i); NSUInteger lv = pd.colorAttachments[i].level;
        int j = 0; while (j < g_ts_na && (g_ts_att[j] != t || g_ts_ser[j] != ser || g_ts_lv[j] != lv)) j++;
        if (j == g_ts_na) { g_ts_att[j] = t; g_ts_ser[j] = ser; g_ts_lv[j] = lv; g_ts_na++; } }
}
void ts_after(void) {
    if (!g_ts_on) return;
    // The copy goes into the replay stream (Metal 4 copy encoder, after the pass that just ended). A command buffer of the classic queue, committed here, ran before the
    // Metal 4 command buffer holding the pass was even committed, so every snapshot showed the attachments as they were before the pass (found on Tears of the Kingdom)
    for (int i = 0; i < g_ts_na; i++) {
        id<MTLTexture> t = g_ts_att[i]; if (t.textureType != MTLTextureType2D && t.textureType != MTLTextureType2DArray) continue;   // 2D arrays take slice 0
        MTLTextureDescriptor *d = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:t.pixelFormat width:t.width height:t.height mipmapped:t.mipmapLevelCount > 1];
        d.usage = MTLTextureUsageShaderRead; d.storageMode = MTLStorageModePrivate; d.mipmapLevelCount = t.mipmapLevelCount;
        id<MTLTexture> c = [g_dev newTextureWithDescriptor:d]; if (!c) continue; res_add(c);
        NSUInteger lv = g_ts_lv[i], w = MAX((NSUInteger)1, t.width >> lv), h = MAX((NSUInteger)1, t.height >> lv);
        enc_b_copy_texture(blit(), t, 0, lv, MTLOriginMake(0, 0, 0), MTLSizeMake(w, h, 1), c, 0, lv, MTLOriginMake(0, 0, 0));
        [g_td_list addObject:@[c, @(g_ts_ser[i]), @(g_ts_lv[i]), @0, @(g_ts_on - 1)]];   // the end-of-frame fields (texture, serial, level, layer) plus the in-frame pass index: saved as <path with %d = 0>_s<index>_<serial>_<level>.png
    }
    g_ts_on = 0;
}
// ---------- A game's own upscaler drawn by MetalFX (DM_UPSCALER) ----------
// Donkey Kong Bananza upscales its frame with agl's NDSR network: one compute dispatch (agl_ndsr.pck, 24 variants; Splatoon Raiders ships 20) reading the scene colour (texture slot 0, R11G11B10F; see up_mfx_color)
// and writing the output picture (image slot 1), between the render-resolution passes and the output-resolution ones, which draw the UI over it. Its push constants (c[24], S.push[1])
// give the two rectangles: input origin x, y and last texel relative to it (inclusive), then the same for the output. On an M1 the network takes 3.5-5 ms a frame in handheld mode
// (960x540 → 1920x1080), MetalFX's spatial scaler about 1 ms. With DM_UPSCALER=metalfx (the launcher's Game's upscaler: MetalFX), a dispatch of one of the game's upscaler shaders
// (DM_GAME_UPSCALER_KEYS: game.py takes the compute shaders the shader map found in an NDSR pack, whatever engine ships it) is replaced by the spatial scaler from the input rectangle to the output rectangle, in the colour mode of that shader. MetalFX takes whole textures: each side is the
// game's own texture where it can be (up_mfx_encode; the input in its own format), else a texture of the scaler's own (RGBA16F; RGBA8Unorm for the output of sRGB input), which the input rectangle is drawn
// into first or which is drawn into the output rectangle after (copy_t2t_draw, a render pass each). An output rectangle not larger than the input in both directions, an indirect dispatch, or anything
// the checks below refuse runs the game's shader. The look changes (Apple's scaler instead of the game's network), so it is the player's choice; DM_UPSCALER=game (the default)
// keeps the network. Found with the iPhone port's NDSR replacement (PR #1073), which decoded the rectangles. The network's own cost on the GPU is the translator's
// LDSM / MOVM shuffles, open in docs/reference/shaders.md (Ampere HMMA through simdgroup_matrix)
// key: input w, h, output w, h, colour mode (0 HDR, 1 sRGB→linear, 2 same display encoding), colour format, output format. in, out: the scaler's own input and output, made on first use (up_mfx_scratch) by a side that cannot take the game's texture;
// read: what the game's image is drawn from (out, or its sRGB view).
// A game with dynamic resolution moves its input rectangle inside one texture as often as each frame, and a scaler made for each new size cost a Metal compile and new textures every
// time: on a 16 GB M2 Air, Splatoon Raiders and Donkey Kong Bananza made 306 scalers per 1,000 frames; sizes rounded up to 16 texels made 147, and the submit thread's median went
// from 13.2 to 7.0 ms (GitHub issue #1290). The scaler is now keyed by the input box, MIN(in.width, orr.width) x MIN(in.height, orr.height) (every valid rectangle fits inside it,
// and inputWidth/Height never exceed outputWidth/Height), and each dispatch sets its content size (inputContentWidth / Height), as NVN2's DLSS keys its temporal scalers by texture
// size: one scaler for every rectangle of that texture (and shared with whole_in when the game's texture is RGBA16F). MetalFX's spatial scaler reads UP_MFX_EDGE texels past the
// content, right and below, with clamp-to-edge on the texture bounds: the copy repeats the content's last column and row for up to UP_MFX_EDGE texels clamped to the box's size
// (COPY_T2T_EDGE), so both interior bands and boundaries (content == box or box - 1) match a scaler made for exactly the content's size bit for bit (verified on M2 Max / macOS 26.6
// and M4 Pro / macOS 27.3 across HDR and perceptual modes, RGBA16F and RGBA8Unorm outputs, with NaN beyond the band; 1 texel leaves 8,000–56,000 texels off, none 20,000–174,000)
typedef struct { id<MTL4FXSpatialScaler> sc; id<MTLTexture> in, out, read; NSUInteger key[7]; uint64_t used; int refused; } up_mfx_scaler;
enum { UP_MFX_SCALERS = 8 };   // a few output sizes and colour modes, and a format MetalFX refuses keeps its slot (refused) beside the RGBA16F scaler that stands in
enum { UP_MFX_EDGE = 2 };   // texels of the band past the content that MetalFX's spatial scaler reads (see above)
static up_mfx_scaler g_up_mfx[UP_MFX_SCALERS]; static uint64_t g_up_mfx_use;
static uint64_t g_up_mfx_n, g_up_mfx_kept, g_up_mfx_straight[2];   // dispatches drawn by MetalFX, dispatches of a named shader left to it, of the drawn: input and output that were the game's own textures
void mtl_up_mfx_stats(uint64_t *n, uint64_t *kept) { *n = g_up_mfx_n; *kept = g_up_mfx_kept; }
static int g_up_mfx_mode;   // DM_UPSCALER as a switch mode (sw_mode): 1 metalfx; ab, with DM_AB, MetalFX in every second phase and the game's network in the others (a measurement in one process)
static int up_mfx_key_count(void);
static int up_mfx_on(void) {   // whether MetalFX may stand in at all (metalfx, or ab with DM_AB); sw_on(g_up_mfx_mode) at each dispatch says whether it does now
    static int v = -1;
    if (v >= 0) return v;
    const char *e = getenv("DM_UPSCALER");
    g_up_mfx_mode = e && !strncmp(e, "ab", 2) ? sw_mode("DM_UPSCALER", 0) : e && !strcmp(e, "metalfx");
    v = g_up_mfx_mode != 0;
    if (e && *e && strcmp(e, "metalfx") && strcmp(e, "game") && strncmp(e, "ab", 2)) MLOG("[RED] DM_UPSCALER=%s: metalfx or game; keeping the game's", e);
    if (v && !(g_q4 && [MTLFXSpatialScalerDescriptor supportsMetal4FX:g_dev])) { MLOG("upscaler: this GPU has no Metal 4 MetalFX spatial scaler; the game's own upscaler draws"); v = 0; g_up_mfx_mode = 0; }
    if (v) MLOG("upscaler (DM_UPSCALER): %s, the game's upscaler shaders (%d, from the shader map) are drawn by MetalFX's spatial scaler%s", e, up_mfx_key_count(), g_up_mfx_mode >= 2 ? " in the DM_AB phases it is on" : "");
    return v;
}
// The colour a variant of the network takes and writes, from the sRGB curves in its code (their constants are immediates, whole bytes in the code). The variants differ inside a pack, so this is the shader's and not the game's:
// Bananza's all encode linear input (0.0031308, 1 / 2.4 as floats) and come in threes: no decode at the end (the output stays encoded), a decode clamped to 0-1, a decode up to 128. Splatoon Raiders' all read colour that is encoded
// already and come in twos: no decode, a decode clamped to 0-1 (as half floats: 0.04045, 2.4 and 1 / 12.92 rounded to 0.0404358, 2.3984375 and 0.0774536). A constant counts from 8 uses, far fewer than a curve per channel of every output tile:
// two bytes also match by chance.
// A third shape converts by squaring: Ocarina of Time's agl_ndsr_vr.pck and agl_ndsr_vr_light.pck networks read colour a pass before them square-rooted (gamma 2, into RGB9E5) and
// write their result squared with its sign kept, x * |x| (FMUL in _vr, HMUL2 in _vr_light; up_mfx_squares), into R11G11B10F: square-rooted input, linear output, with no power and no
// curve constant. Drawn as linear, MetalFX left the result root-encoded (a washed-out picture, PR #1459); its input is squared on the copy into the scaler's RGBA16F texture instead
// (COPY_T2T_SQUARE), then HDR mode. Of the two packs' 37 compute shaders in that game: 18 square-rooted networks (10 in _vr, 8 in _vr_light), 12 that square and then encode (the curve
// in floats with its powers: kept) and 7 small pre-passes (no HMMA, >1 texture: kept).
// A fourth shape (UP_COLOR_SAME) is an HMMA network with no colour transform at all (up_mfx_plain): it writes its output in the encoding it reads. Its code alone does not say the colour
// is display-encoded 0-1, so up_mfx_encode takes this shape only when either input or output is a normalized (UNORM) 8- or 10-bit colour format and the input is not sRGB-sampled:
// Xenoblade Chronicles DE Switch 2's f809de4b7aab2c96 (RGBA8Unorm → RGBA8Unorm) and Star Fox's ddc729bcdb4c8df9 (sRGB-encoded RGBA16F → RGBA8_SRGB image, viewed as RGBA8Unorm by img_binding).
// Any other shape, or a non-network / multi-texture shader inside an NDSR pack (Ocarina's VR pre-passes, NDVE's c2fc2ddd604c25e7 and 4f41ccf24f163e0d), keeps the game's shader
enum { UP_COLOR_UNREAD, UP_COLOR_LINEAR, UP_COLOR_SRGB, UP_COLOR_KEEP, UP_COLOR_ROOT, UP_COLOR_SAME };   // linear in and out: HDR mode; sRGB in, linear out: perceptual mode, then decoded;
                                                                                                         // square-rooted in, linear out: squared into linear, then HDR mode; same display encoding in and out:
                                                                                                         // perceptual mode, not decoded; UP_COLOR_KEEP, UP_COLOR_UNREAD: the game's shader
static int up_mfx_uses(const void *code, size_t n, const void *v, size_t w) {
    const uint8_t *p = code, *end = p + n; int hits = 0;
    while (hits < 8 && (p = memmem(p, end - p, v, w))) { hits++; p += w; }
    return hits == 8;
}
// Whether the code has a MUFU.EX2 or MUFU.LG2 (Ampere: opcode 0x108 in the low 9 bits, any form; the function at bits 74..79, EX2 2 and LG2 3), the instructions every power takes
static int up_mfx_has_pow(const void *code, size_t n) {
    for (size_t o = 0; o + 16 <= n; o += 16) {
        uint64_t lo, hi; memcpy(&lo, (const uint8_t *)code + o, 8); memcpy(&hi, (const uint8_t *)code + o + 8, 8);
        if ((lo & 0x1ff) == 0x108 && ((hi >> 10) & 0x3f) - 2 < 2) return 1;
    }
    return 0;
}
// Whether the code squares a value keeping its sign, from 8 times: FMUL (0x220) or HMUL2 (0x232) of a register by itself (not RZ), with |x| on exactly one side (Ra 24..31, Rb 32..39;
// Rb's abs at bit 62, Ra's at 73), and for HMUL2 the same lanes on both sides (A's swizzle at 74..75, B's at 60..61). Ocarina of Time's square-rooted networks have 32 to 108
static int up_mfx_squares(const void *code, size_t n) {
    int hits = 0;
    for (size_t o = 0; o + 16 <= n && hits < 8; o += 16) {
        uint64_t lo, hi; memcpy(&lo, (const uint8_t *)code + o, 8); memcpy(&hi, (const uint8_t *)code + o + 8, 8);
        unsigned op = lo & 0xfff, ra = (lo >> 24) & 0xff, rb = (lo >> 32) & 0xff;
        if ((op != 0x220 && op != 0x232) || ra != rb || ra == 0xff || ((hi >> 9) & 1) == ((lo >> 62) & 1)) continue;
        if (op == 0x232 && ((hi >> 10) & 3) != ((lo >> 60) & 3)) continue;
        hits++;
    }
    return hits == 8;
}
// Whether the code is an Ampere HMMA (0x23c) network showing no colour transform: no curve constant (f32 even once; f16 via part's 8-use threshold, since two bytes match by chance in 25 KB of code),
// no MUFU that a power, square root or reciprocal square root takes (EX2 2, LG2 3, RSQ 5, SQRT 8), and no FMUL / HMUL2 of a register by itself in any form.
// Requiring HMMA keeps non-network helpers inside NDSR packs out (Ocarina's VR pre-passes, including the two with MUFU.RCP only, and NDVE's c2fc2ddd604c25e7)
static int up_mfx_plain(const void *code, size_t n, int part) {
    if (part) return 0;
    static const float f32[] = {0.0031308f, 1 / 2.4f, 0.04045f, 2.4f, 12.92f, 1 / 12.92f};
    for (size_t i = 0; i < sizeof f32 / sizeof *f32; i++) if (memmem(code, n, &f32[i], 4)) return 0;
    int hmma = 0;
    for (size_t o = 0; o + 16 <= n; o += 16) {
        uint64_t lo, hi; memcpy(&lo, (const uint8_t *)code + o, 8); memcpy(&hi, (const uint8_t *)code + o + 8, 8);
        unsigned op = lo & 0xfff, fn = (hi >> 10) & 0x3f;
        if ((lo & 0x1ff) == 0x108 && (fn == 2 || fn == 3 || fn == 5 || fn == 8)) return 0;
        if ((op == 0x220 || op == 0x232) && ((lo >> 24) & 0xff) == ((lo >> 32) & 0xff)) return 0;
        if (op == 0x23c) hmma = 1;
    }
    return hmma;
}
static int up_mfx_color(const void *code, size_t n) {
#define UP_F32(x) ({ float f_ = (x); up_mfx_uses(code, n, &f_, 4); })
#define UP_F16(x) ({ __fp16 f_ = (x); up_mfx_uses(code, n, &f_, 2); })
    int enc32 = UP_F32(0.0031308f) && UP_F32(1 / 2.4f), dec32 = UP_F32(0.04045f) && UP_F32(2.4f);
    int enc16 = UP_F16(0.41650390625f) || UP_F16(0.416748046875f), dec16 = UP_F16(0.040435791015625f) && UP_F16(2.3984375f) && UP_F16(0.07745361328125f);   // enc16 (1 / 2.4 either way rounded): no pack has it; it must not read as encoded input
    // Square-rooted input: squares, and no part of a curve, neither a constant of one (each counted alone, from 8 uses as above) nor a power, which every curve takes wherever its constants come from
    int part = UP_F32(0.0031308f) || UP_F32(1 / 2.4f) || UP_F32(0.04045f) || UP_F32(2.4f) || UP_F32(12.92f) || UP_F32(1 / 12.92f) || enc16 || UP_F16(0.040435791015625f) || UP_F16(2.3984375f) ||
               UP_F16(0.07745361328125f) || UP_F16(12.92f);
#undef UP_F32
#undef UP_F16
    if (!part && !up_mfx_has_pow(code, n) && up_mfx_squares(code, n)) return UP_COLOR_ROOT;
    if (enc32 && dec32 && !enc16 && !dec16) return UP_COLOR_LINEAR;
    if (dec16 && !enc16 && !enc32 && !dec32) return UP_COLOR_SRGB;
    return up_mfx_plain(code, n, part) ? UP_COLOR_SAME : UP_COLOR_KEEP;
}
// Whether cs is one of the game's upscaler shaders (compile-time DM_GAME_UPSCALER_KEYS or runtime #NDSR@0x entries from DM_NVN_SHMAP)
static int up_mfx_has_keys(void) { return DM_GAME_UPSCALER_N || (g_up_keys && g_up_keys.count); }
static int up_mfx_key_count(void) {
    int n = g_up_keys ? (int)g_up_keys.count : 0;
    for (const char *k = DM_GAME_UPSCALER_KEYS; *k; k += k[16] == ',' ? 17 : 16) {
        if (!g_up_keys) { n++; continue; }
        NSString *s = [[NSString alloc] initWithBytes:k length:strnlen(k, 16) encoding:NSUTF8StringEncoding];
        if (![g_up_keys containsObject:s]) n++;
    }
    return n;
}
static int up_mfx_named(NvShader *cs) {
    for (const char *k = DM_GAME_UPSCALER_KEYS; *k; k += k[16] == ',' ? 17 : 16) if (!strncmp(k, cs->key, 16)) return 1;
    if (g_up_keys && cs->key[0]) {
        NSString *k = [[NSString alloc] initWithBytes:cs->key length:strnlen(cs->key, 16) encoding:NSUTF8StringEncoding];
        if ([g_up_keys containsObject:k]) return 1;
    }
    return 0;
}
// Whether cs binds exactly one texture and one image (rejects multi-texture shaders inside an NDSR pack, such as Ocarina's VR pre-passes and NDVE's 4f41ccf24f163e0d resampler)
static int up_mfx_1tex_1img(NvShader *cs, int *ti_out, int *oi_out) {
    int ti = -1, oi = -1;
    for (int i = 0; i < cs->rf.nb; i++) {
        int k = cs->rf.b[i].kind;
        if (k == NVN_RB_TEX && ti < 0) ti = i;
        else if (k == NVN_RB_IMG && oi < 0) oi = i;
        else if (k == NVN_RB_TEX || k == NVN_RB_IMG) return 0;
    }
    if (ti < 0 || oi < 0) return 0;
    if (ti_out) *ti_out = ti;
    if (oi_out) *oi_out = oi;
    return 1;
}
static void up_mfx_read_color(NvShader *cs, const prog_t *p, unsigned st) {
    if (cs->up_color || !up_mfx_has_keys() || !up_mfx_on() || !up_mfx_named(cs)) return;
    if (!up_mfx_1tex_1img(cs, NULL, NULL)) {
        cs->up_color = UP_COLOR_KEEP;
        MLOG("upscaler %s: not one texture and one image; the game's shader runs", cs->key);
        return;
    }
    uint32_t ncode = prog_code_len(p, st);
    cs->up_color = p->sd[st].data && ncode && ncode < (1u << 24) ? up_mfx_color((const void *)(uintptr_t)p->sd[st].data, ncode) : UP_COLOR_KEEP;
    MLOG("upscaler %s: %s", cs->key, cs->up_color == UP_COLOR_LINEAR ? "linear input and output, MetalFX in HDR mode" : cs->up_color == UP_COLOR_SRGB ? "sRGB-encoded input, linear output, MetalFX in perceptual mode" :
                            cs->up_color == UP_COLOR_ROOT ? "square-rooted input, linear output (the shader squares): squared into linear, then MetalFX in HDR mode" :
                            cs->up_color == UP_COLOR_SAME ? "no colour conversion: with a display-encoded UNORM input or output, MetalFX in perceptual mode, output not decoded" : "none of the colour shapes MetalFX draws; the game's shader runs");
}
// Whether cs is one of the game's upscaler shaders, the player chose MetalFX and its colour is one MetalFX draws
static int up_mfx_wanted(NvShader *cs) {
    if (cs->up_mfx) return cs->up_mfx == 1;
    cs->up_mfx = 2;
    if (!up_mfx_has_keys() || !up_mfx_on()) return 0;
    if (up_mfx_named(cs) && (cs->up_color == UP_COLOR_LINEAR || cs->up_color == UP_COLOR_SRGB || cs->up_color == UP_COLOR_ROOT || cs->up_color == UP_COLOR_SAME)) cs->up_mfx = 1;
    return cs->up_mfx == 1;
}
// The scaler for these sizes, colour mode (0 HDR, 1 sRGB input decoded on draw-back, 2 same display encoding in and out: both 1 and 2 run MetalFX in perceptual mode) and formats:
// cf, the colour texture's, and of, the output's; NULL when MetalFX made none (remembered)
static up_mfx_scaler *up_mfx_scaler_for(NSUInteger iw, NSUInteger ih, NSUInteger ow, NSUInteger oh, int mode, MTLPixelFormat cf, MTLPixelFormat of) {
    NSUInteger key[7] = {iw, ih, ow, oh, (NSUInteger)mode, (NSUInteger)cf, (NSUInteger)of};
    up_mfx_scaler *e = NULL;
    for (int i = 0; i < UP_MFX_SCALERS; i++) {
        if (!memcmp(g_up_mfx[i].key, key, sizeof key)) { g_up_mfx[i].used = ++g_up_mfx_use; return g_up_mfx[i].refused ? NULL : &g_up_mfx[i]; }
        if (!e || g_up_mfx[i].used < e->used) e = &g_up_mfx[i];
    }
    if (e->read && e->read != e->out) defer_obj_unref(e->read);
    // The scaler the cache gives up may still be referenced by a recorded, queued or in-flight submission: its textures are retired through defer_obj_release so they stay
    // alive and resident until the submissions encoded up to now have completed (defer_drain), as every retirement is. Taken out here, at once (res_remove), they were outside
    // the residency set while a command buffer still wrote and read them
    if (e->in) defer_obj_release(e->in);
    if (e->out) defer_obj_release(e->out);
    if (e->sc) defer_obj_release(e->sc);   // the scaler too: a Metal 4 command buffer does not retain what is encoded into it (DLSS scalers released under their encoders)
    *e = (up_mfx_scaler){.key = {iw, ih, ow, oh, (NSUInteger)mode, (NSUInteger)cf, (NSUInteger)of}, .used = ++g_up_mfx_use, .refused = 1};
    NSError *err = nil; uint64_t t0 = now_ns();
    if (!g_fx_comp) g_fx_comp = [g_dev newCompilerWithDescriptor:[MTL4CompilerDescriptor new] error:&err];
    MTLFXSpatialScalerDescriptor *d = [MTLFXSpatialScalerDescriptor new];
    d.colorTextureFormat = cf; d.outputTextureFormat = of; d.inputWidth = iw; d.inputHeight = ih; d.outputWidth = ow; d.outputHeight = oh;
    d.colorProcessingMode = mode ? MTLFXSpatialScalerColorProcessingModePerceptual : MTLFXSpatialScalerColorProcessingModeHDR;
    id<MTL4FXSpatialScaler> sc = nil;
    @try { sc = g_fx_comp ? [d newSpatialScalerWithDevice:g_dev compiler:g_fx_comp] : nil; } @catch (NSException *x) { sc = nil; }   // a format it does not take may throw
    int own = cf == MTLPixelFormatRGBA16Float && (of == MTLPixelFormatRGBA16Float || (mode && of == MTLPixelFormatRGBA8Unorm));   // the scaler's own formats, which every Metal 4 MetalFX takes
    MLOG("%supscaler: MetalFX spatial scaler (%s) %lux%lu format %lu → %lux%lu format %lu%s, %.1f ms", sc || !own ? "" : "[RED] ", mode ? "perceptual" : "HDR", (unsigned long)iw, (unsigned long)ih, (unsigned long)cf,
         (unsigned long)ow, (unsigned long)oh, (unsigned long)of, sc ? "" : own ? ": MetalFX made none; the game's upscaler draws this size" : ": MetalFX made none; the scaler's own format stands in", (now_ns() - t0) / 1e6);
    if (!sc) return NULL;
    e->sc = sc; e->refused = 0;
    return e;
}
// The scaler's own texture for one side (output 0: its input, 1: its output, returning what the game's image is drawn from), made on first use in the scaler's format; nil when it cannot be made.
// The output of sRGB input (mode 1) stays encoded, in 0-1 as the network clamps it, and an sRGB view of it decodes it for the draw into the game's image; mode 2 (UP_COLOR_SAME) is read as it is
static id<MTLTexture> up_mfx_scratch(up_mfx_scaler *e, int output) {
    if (output ? e->read : e->in) return output ? e->read : e->in;
    id<MTL4FXSpatialScaler> sc = e->sc; int decode = e->key[4] == 1;
    MTLTextureDescriptor *td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:output ? sc.outputTextureFormat : sc.colorTextureFormat width:e->key[output ? 2 : 0] height:e->key[output ? 3 : 1] mipmapped:NO];
    td.storageMode = MTLStorageModePrivate;
    td.usage = output ? sc.outputTextureUsage | MTLTextureUsageShaderRead | (decode ? MTLTextureUsagePixelFormatView : 0) : sc.colorTextureUsage | MTLTextureUsageRenderTarget | MTLTextureUsageShaderRead;
    id<MTLTexture> t = [g_dev newTextureWithDescriptor:td], view = output && decode ? [t newTextureViewWithPixelFormat:MTLPixelFormatRGBA8Unorm_sRGB] : t;
    if (!t || !view) { MLOG("[RED] upscaler: cannot create MetalFX's %s (%lux%lu format %lu); the game's upscaler draws", output ? "output" : "input", (unsigned long)td.width, (unsigned long)td.height, (unsigned long)td.pixelFormat); return nil; }
    t.label = output ? @"upscaler output" : @"upscaler input"; res_add(t); res_commit();
    if (!output) return e->in = t;
    e->out = t; return e->read = view;
}
// A normalized 8- or 10-bit colour format, not sRGB: colour stored for display (UP_COLOR_SAME's colour-range check; an sRGB image is already viewed as its linear twin by img_binding)
static int pf_unorm_color(MTLPixelFormat f) {
    switch ((int)f) { case MTLPixelFormatRGBA8Unorm: case MTLPixelFormatBGRA8Unorm: case MTLPixelFormatRGB10A2Unorm: case MTLPixelFormatBGR10A2Unorm: return 1; }
    return 0;
}
// A rectangle of the push constants (origin, inclusive last texel relative to it) inside a w x h texture
static int up_mfx_rect(const uint32_t v[4], NSUInteger w, NSUInteger h, NVNcopyRegion *r) {
    uint64_t rw = (uint64_t)v[2] + 1, rh = (uint64_t)v[3] + 1;
    if (v[0] > INT_MAX || v[1] > INT_MAX || rw > INT_MAX || rh > INT_MAX || (uint64_t)v[0] + rw > w || (uint64_t)v[1] + rh > h) return 0;
    *r = (NVNcopyRegion){(int)v[0], (int)v[1], 0, (int)rw, (int)rh, 1}; return 1;
}
// The dispatch of upscaler cs as MetalFX's spatial scaler from its texture slot's rectangle to its image slot's (see above): 1 when drawn, 0 to run the shader
static int up_mfx_encode(NvShader *cs) {
    int ti = -1, oi = -1;
    if (!up_mfx_1tex_1img(cs, &ti, &oi)) return 0;
    int tin = bound_tex_id(bound_tex(5, cs->rf.b[ti].reg)), tout = cs->rf.b[oi].reg < 32 ? bound_tex_id(bound_img(5, cs->rf.b[oi].reg)) : -1;
    tex_t dout = {0}; id<MTLTexture> in, out;
    os_unfair_lock_lock(&g_rmu);
    int ok = tin >= 0 && tin < g_ntreg && g_treg[tin].ok && tout >= 0 && tout < g_ntreg && g_treg[tout].ok;
    if (ok) dout = g_treg[tout].t;
    in = ok ? tex_by_id(tin) : nil;
    // The sampled view can be read-only (channel swizzle) even when the image backing is writable.
    // Use the shader's image binding so its level and slice survive without replacing the backing with a sampled view.
    uint64_t rid = 0; int real = 0;
    out = ok ? img_binding(tout, &cs->rf.b[oi], &rid, &real) : nil;
    if (!real) out = nil;
    os_unfair_lock_unlock(&g_rmu);
    uint32_t v[8]; memcpy(v, S.push[1], sizeof v);
    NVNcopyRegion ir, orr;
    if (!in || !out || in == out || in.textureType != MTLTextureType2D || out.textureType != MTLTextureType2D || in.sampleCount != 1 || out.sampleCount != 1 ||
        fmt_int_or_ds(in.pixelFormat) || fmt_int_or_ds(out.pixelFormat) || mtl_fmt_block(out.pixelFormat) || !up_mfx_rect(v, in.width, in.height, &ir) || !up_mfx_rect(v + 4, out.width, out.height, &orr) ||
        orr.width < ir.width || orr.height < ir.height || (orr.width == ir.width && orr.height == ir.height)) { g_up_mfx_kept++; return 0; }
    int srgb = cs->up_color == UP_COLOR_SRGB, root = cs->up_color == UP_COLOR_ROOT, same = cs->up_color == UP_COLOR_SAME;
    // UP_COLOR_SAME has no curve in code, so require a display-encoded 8-/10-bit UNORM format on input or output (and no sRGB hardware decode on input) to bound colour to [0, 1] perceptual
    if (same && (pf_srgb_linear(in.pixelFormat) != MTLPixelFormatInvalid || (!pf_unorm_color(in.pixelFormat) && !pf_unorm_color(out.pixelFormat)))) {
        static int once; if (!once++) MLOG("upscaler %s: input format %lu → output format %lu is not display-encoded UNORM colour; the game's shader runs", cs->key, (unsigned long)in.pixelFormat, (unsigned long)out.pixelFormat);
        g_up_mfx_kept++; return 0;
    }
    // Each side is the game's own texture when MetalFX can take it as it is: the rectangle is the whole texture (MetalFX reads and writes from the origin) and the format is not sRGB (as the
    // copies, which keep its decode). The input in any format MetalFX takes, unless it is square-rooted: only the copy squares it (COPY_T2T_SQUARE). The output, private, only in the
    // scaler's own: MetalFX's own writes of R11G11B10F come out about two steps of its mantissa low (2.0 as 1.94, 0.5 as 0.484), where its RGBA16F output drawn back gives 1.98 and 0.496
    // (t_upscaler_mfx), so a packed output stays drawn back. sRGB input's output is always the scaler's own, for its decode. Else the scaler's own texture, through a copy
    MTLPixelFormat c16 = MTLPixelFormatRGBA16Float, of = srgb || (same && out.pixelFormat == MTLPixelFormatRGBA8Unorm) ? MTLPixelFormatRGBA8Unorm : c16;
    int whole_in = !root && !ir.xoffset && !ir.yoffset && (NSUInteger)ir.width == in.width && (NSUInteger)ir.height == in.height && pf_srgb_linear(in.pixelFormat) == MTLPixelFormatInvalid && !mtl_fmt_block(in.pixelFormat);
    int whole_out = !srgb && !orr.xoffset && !orr.yoffset && (NSUInteger)orr.width == out.width && (NSUInteger)orr.height == out.height && out.storageMode == MTLStorageModePrivate && out.pixelFormat == of;
    MTLPixelFormat cf = whole_in ? in.pixelFormat : c16;
    NSUInteger bw = MIN(in.width, (NSUInteger)orr.width), bh = MIN(in.height, (NSUInteger)orr.height);   // box size: fits every upscaled rectangle of in (and equals in when whole_in) without exceeding orr
    int mode = srgb ? 1 : same ? 2 : 0;
    up_mfx_scaler *e = NULL; int sin = 0, sout = 0;
    for (int t = 0; t < 2 && !e; t++) {   // the game's format first; one MetalFX refuses (no scaler made, or a usage the game's texture lacks) falls back to the scaler's own
        if (t && cf == c16) break;
        MTLPixelFormat c = t ? c16 : cf;
        if (!(e = up_mfx_scaler_for(bw, bh, (NSUInteger)orr.width, (NSUInteger)orr.height, mode, c, of))) continue;
        sin = whole_in && c == in.pixelFormat && (in.usage & e->sc.colorTextureUsage) == e->sc.colorTextureUsage;
        sout = whole_out && (out.usage & e->sc.outputTextureUsage) == e->sc.outputTextureUsage;
        if (c != c16 && !sin) {
            static int once; if (!once++) MLOG("upscaler: MetalFX's colour usage %#lx is not the game's texture's (%#lx): the input goes through RGBA16F", (unsigned long)e->sc.colorTextureUsage, (unsigned long)in.usage);
            e = NULL;
        }
    }
    if (!e || (!sout && !(out.usage & MTLTextureUsageRenderTarget))) { g_up_mfx_kept++; return 0; }
    id<MTL4FXSpatialScaler> sc = e->sc;
    id<MTLTexture> color = sin ? in : up_mfx_scratch(e, 0), drawn = sout ? out : up_mfx_scratch(e, 1), result = sout ? out : e->out;
    if (!color || !drawn) { g_up_mfx_kept++; return 0; }
    rp_end(); enc_close_blit();
    ubd_land_compute();
    NVNcopyRegion at0 = {0, 0, 0, (int)MIN((NSUInteger)ir.width + UP_MFX_EDGE, color.width), (int)MIN((NSUInteger)ir.height + UP_MFX_EDGE, color.height), 1}, at0o = {0, 0, 0, orr.width, orr.height, 1};
    if (!sin && !copy_t2t_draw(in, color, 0, 0, 0, 0, &ir, &at0, 0, COPY_T2T_EDGE | (root ? COPY_T2T_SQUARE : 0))) { g_up_mfx_kept++; return 0; }   // to the origin of the scaler's input, with up to UP_MFX_EDGE repeated edge texels (hardware clamp covers the rest)
    mfx_order(g_cb, nil, MTLOriginMake(0, 0, 0), MTLSizeMake(0, 0, 0), nil);   // the scaler after the frame's work so far, and the next pass after the scaler
    col_cc_inv(out);
    NSUInteger cw = (NSUInteger)ir.width, ch = (NSUInteger)ir.height;
    rec_cb_block(g_cb, ^(id<MTL4CommandBuffer> cb) {   // the real command buffer, on the encoding thread when it runs (iOS's default)
        sc.colorTexture = color; sc.outputTexture = result; sc.inputContentWidth = cw; sc.inputContentHeight = ch;
        [sc encodeToCommandBuffer:cb];
    });
    if (!sout && !copy_t2t_draw(drawn, out, 0, 0, 0, 0, &at0o, &orr, 0, 0)) {
        args_dirty_all(); g_up_mfx_kept++; return 0;   // only the scratch image was scaled; the game's shader can still produce the output
    }
    args_dirty_all();
    g_up_mfx_straight[0] += sin; g_up_mfx_straight[1] += sout;
    if (!g_up_mfx_n++) MLOG("upscaler: first dispatch of %s drawn by MetalFX, %dx%d at %d,%d of %lux%lu (format %lu, %s) → %dx%d at %d,%d of %lux%lu (format %lu, %s)%s", cs->key, ir.width, ir.height, ir.xoffset, ir.yoffset,
                            (unsigned long)in.width, (unsigned long)in.height, (unsigned long)in.pixelFormat, sin ? "straight" : "copied", orr.width, orr.height, orr.xoffset, orr.yoffset, (unsigned long)out.width,
                            (unsigned long)out.height, (unsigned long)out.pixelFormat, sout ? "straight" : "drawn back", srgb ? ", decoded from sRGB" : root ? ", squared from its square roots" : same ? ", same encoding" : "");
    return 1;
}
void *mtl_device(void) { mtl_init(); return (__bridge void *)g_dev; }
void *mtl_nvn_event(void) { return (__bridge void *)g_ev; }
void mtl_wait_gl_event(void *event, uint64_t value) {
    id<MTLSharedEvent> ev = (__bridge id<MTLSharedEvent>)event;
    // Under g_res_commit_mu, as the queue's commits: not between a present's copy and its signal (present_copy), where the present would wait for the GL producer too.
    // Taken in the block, which runs here or on the encode thread (RO_Q_BLOCK), neither holding it
    if (value > ev.signaledValue) rec_queue_block(^{ os_unfair_lock_lock(&g_res_commit_mu); [g_q4 waitForEvent:ev value:value]; os_unfair_lock_unlock(&g_res_commit_mu); });
}
// GL and Vulkan also accept a device without Metal 4. The classic fallback drops presents.
void *mtl_device_classic(void) {
    atomic_store_explicit(&g_classic_ok, 1, memory_order_relaxed);
    return mtl_device();
}
void mtl_stats(uint64_t *passes, uint64_t *draws) { *passes = g_stat_pass; *draws = g_stat_draw; }
void mtl_args_stats(uint64_t *enc, uint64_t *reuse, uint64_t *patch) { *enc = g_stat_args_enc; *reuse = g_stat_args_reuse; *patch = g_stat_args_patch; }
void mtl_vbuf_stats(uint64_t *resolve, uint64_t *reuse, uint64_t *set, uint64_t *skip, uint64_t *copies, uint64_t *copy_bytes) {
    *resolve = g_vbuf_resolve; *reuse = g_vbuf_reuse; *set = g_vbuf_set; *skip = g_vbuf_skip; *copies = g_vbuf_copies; *copy_bytes = g_vbuf_copy_bytes;
}
void mtl_use_stats(uint64_t *call, uint64_t *skip) { *call = 0; *skip = 0; }
void mtl_bw(uint64_t *load, uint64_t *store, uint64_t *full) { *load = g_bw_load; *store = g_bw_store; *full = g_pass_full_rw; }
uint64_t mtl_udc_saved_bytes(void) { return g_udc_saved_bytes; }


// Called by the watchdog (no progress): writes the state of all blocking wait points on the graphics side to the log -- who is waiting for whom is visible at a glance (after switching to the Metal 4 submit model there was once a case of "ran to 900 frames then stopped, no failure line")
void mtl_wait_state_dump(void) {
    uint64_t fence = atomic_load_explicit(&g_fence, memory_order_relaxed);
    uint64_t done = atomic_load_explicit(&g_done, memory_order_relaxed);
    uint64_t fb_done = atomic_load_explicit(&g_fb_done, memory_order_relaxed);
    MLOG("wait points: main fence submitted %llu / completed %llu / fb %llu; main allocator fences [%llu %llu %llu]; uploads pending %d, allocators busy [%d %d %d], seq %u, unflushed batch %d; encode started %d head %d busy %d sleeping %d held %d drain %d queued %llu; ubc head %llu / done %llu sleeping %u waiting %u; present queue in %llu / read %llu / done %llu inflight %d link %d suspended %d discard %d; main command buffer encoding %d, submit thread set %d",
         (unsigned long long)fence, (unsigned long long)done, (unsigned long long)fb_done,
         (unsigned long long)g_alloc_fence[0], (unsigned long long)g_alloc_fence[1], (unsigned long long)g_alloc_fence[2],
         atomic_load(&g_up_pending), atomic_load(&g_up_alloc_busy[0]), atomic_load(&g_up_alloc_busy[1]), atomic_load(&g_up_alloc_busy[2]), g_up_seq, g_up_cb != nil,
         __atomic_load_n(&g_rb_started, __ATOMIC_RELAXED), __atomic_load_n(&g_rb_head, __ATOMIC_RELAXED) != NULL,
         __atomic_load_n(&g_rb_busy, __ATOMIC_RELAXED), __atomic_load_n(&g_rb_sleeping, __ATOMIC_RELAXED),
         atomic_load(&g_rx_held), atomic_load(&g_rx_drain), (unsigned long long)atomic_load(&g_rx_queued),
         (unsigned long long)atomic_load(&g_ubc_head), (unsigned long long)atomic_load(&g_ubc_done),
         atomic_load(&g_ubc_sleeping), atomic_load(&g_ubc_waiting),
         (unsigned long long)__atomic_load_n(&g_pq_in, __ATOMIC_RELAXED), (unsigned long long)__atomic_load_n(&g_pq_read, __ATOMIC_RELAXED),
         (unsigned long long)__atomic_load_n(&g_pq_done, __ATOMIC_RELAXED), __atomic_load_n(&g_pq_inflight, __ATOMIC_RELAXED),
         __atomic_load_n(&g_link_owns_layer, __ATOMIC_RELAXED), atomic_load(&g_present_suspended), atomic_load(&g_present_discard),
         g_cb != nil, atomic_load(&g_sub_thread_set));
    if (done < fence) cbs_fly_report_trylock(done + 1);
}
uint64_t mtl_alloc_shares(void) { return g_alloc_shares; }   // main submissions that began in the allocator of the one before them
void mtl_alloc_stats(uint64_t *waits, uint64_t *grown, int *n) { *waits = g_alloc_waits; *grown = g_alloc_grown; *n = g_alloc_n; }   // Main submit allocator pool: how many times it waited, how many times it grew, how many exist now
// Memory census for restop, memory pressure and GPU OOM (diagnostic): residency-set textures by Metal format; which of them anything still names (serial tables, sharing table,
// descriptor views) and which only the deferred-release queue or nothing holds; game textures at one storage address held as several Metal textures; and double residency (guest
// pool storage held beside private Metal textures) by pool type, single-stored GPU textures, D24S8 expansion, and host extras (#1281). Under no lock of the caller's
static char census_flags_key;
static id<MTLTexture> census_base(id in) { id o = [in isKindOfClass:[NvPkg class]] ? ((NvPkg *)in)->tex : in; if (![o conformsToProtocol:@protocol(MTLTexture)]) return nil; id<MTLTexture> t = o; return t.parentTexture ? t.parentTexture : t; }
typedef struct { uintptr_t lo, hi; } census_rng;
static int census_rng_cmp(const void *a, const void *b) {
    const census_rng *x = a, *y = b;
    return x->lo < y->lo ? -1 : x->lo > y->lo ? 1 : (x->hi > y->hi) - (x->hi < y->hi);
}
typedef struct { census_rng *v; size_t n, cap; } census_rvec;
static void census_rvec_add(census_rvec *r, uintptr_t lo, uint64_t sz) {
    if (!lo || !sz) return;
    uintptr_t hi = sz > UINTPTR_MAX - lo ? UINTPTR_MAX : lo + (uintptr_t)sz;
    if (r->n == r->cap) {
        size_t nc = r->cap ? r->cap * 2 : 64;
        census_rng *nv = realloc(r->v, nc * sizeof *nv);
        if (!nv) return;
        r->v = nv; r->cap = nc;
    }
    r->v[r->n++] = (census_rng){lo, hi};
}
static void census_rvec_sum(census_rvec *r, int check_wired, uint64_t *guest_out, uint64_t *wired_out) {
    uint64_t guest = 0, wired = 0;
    if (r->n) {
        qsort(r->v, r->n, sizeof *r->v, census_rng_cmp);
        uintptr_t end = 0;
        if (check_wired) os_unfair_lock_lock(&g_mu);
        for (size_t i = 0; i < r->n; i++) {
            uintptr_t lo = r->v[i].lo > end ? r->v[i].lo : end, hi = r->v[i].hi;
            if (hi <= lo) continue;
            end = hi;
            guest += hi - lo;
            if (check_wired) wired += pool_wired_bytes_locked(lo, hi);
        }
        if (check_wired) os_unfair_lock_unlock(&g_mu);
    }
    *guest_out = guest;
    if (wired_out) *wired_out = wired;
}
void mem_census(const char *why) { @autoreleasepool {
    NSHashTable *named = [NSHashTable hashTableWithOptions:NSPointerFunctionsOpaqueMemory | NSPointerFunctionsOpaquePersonality];
    NSHashTable *named_ret = [NSHashTable hashTableWithOptions:NSPointerFunctionsOpaqueMemory | NSPointerFunctionsOpaquePersonality];   // named only through retired descriptors (until a live one names it)
    NSHashTable *primaries = [NSHashTable hashTableWithOptions:NSPointerFunctionsOpaqueMemory | NSPointerFunctionsOpaquePersonality];
    NSHashTable *spares = [NSHashTable hashTableWithOptions:NSPointerFunctionsOpaqueMemory | NSPointerFunctionsOpaquePersonality];
    // The textures met, retained: the tables here hold bare pointers, and a texture they name can be freed while the census runs on its own thread (a load's census read the size
    // of one freed meanwhile and crashed in objc_msgSend). Each is retained under the lock that names it, and kept until the census returns, so every texture it reads stays valid
    NSMutableSet *keep = [NSMutableSet set];
    #define CN_ADD(o) do { id<MTLTexture> b_ = census_base(o); if (b_) { [named addObject:(__bridge id)(__bridge void *)b_]; [primaries addObject:(__bridge id)(__bridge void *)b_]; [keep addObject:b_]; } } while (0)
    os_unfair_lock_lock(&g_smu);
    void (^census_one)(id o) = ^(id o) {
        CN_ADD(o);
        if ([o isKindOfClass:[NvPkg class]] && ((NvPkg *)o)->spare) {
            id<MTLTexture> sp_ = census_base(((NvPkg *)o)->spare);
            if (sp_) { [spares addObject:(__bridge id)(__bridge void *)sp_]; [named addObject:(__bridge id)(__bridge void *)sp_]; [keep addObject:sp_]; }
        }
    };
    own_each_locked(^(uint64_t serial, id o, int ghost) { (void)serial; (void)ghost; census_one(o); });   // the serial tables (nvn_owner.m), then the sharing table
    own_alias_each_locked(^(const alias_key *k, id o) { (void)k; census_one(o); });
    os_unfair_lock_unlock(&g_smu);
    pkg_pool_each(^(id<MTLTexture> t) {
        id<MTLTexture> sp_ = census_base(t);
        if (sp_) { [spares addObject:(__bridge id)(__bridge void *)sp_]; [named addObject:(__bridge id)(__bridge void *)sp_]; [keep addObject:sp_]; }
    });
    // registered descriptors: their views' bases, and per storage address the distinct bases
    NSMapTable *by_mem = [NSMapTable mapTableWithKeyOptions:NSPointerFunctionsOpaqueMemory | NSPointerFunctionsOpaquePersonality valueOptions:NSPointerFunctionsStrongMemory];
    NSMapTable *by_flags = [NSMapTable mapTableWithKeyOptions:NSPointerFunctionsOpaqueMemory | NSPointerFunctionsOpaquePersonality valueOptions:NSPointerFunctionsStrongMemory];   // texture flags | pool flags << 32
    os_unfair_lock_lock(&g_rmu);
    uint64_t nreg = 0, nretired = 0;
    for (int i = 0; i < g_ntreg; i++) { treg_t *r = &g_treg[i]; if (!r->ok) continue; nreg++; nretired += r->retired;
        void *vs[] = {r->view, r->alt, r->im, r->palt[0], r->palt[1], r->palt[2], r->palt[3], r->palt[4]};
        for (unsigned k = 0; k < sizeof vs / sizeof vs[0]; k++) if (vs[k]) { id<MTLTexture> b = census_base((__bridge id)vs[k]); if (!b) continue; [r->retired ? named_ret : named addObject:(__bridge id)(__bridge void *)b]; [keep addObject:b];
            if (k == 0 && r->t.mem) { const void *key = r->t.mem; NSHashTable *set = [by_mem objectForKey:(__bridge id)key];
                if (!set) { set = [NSHashTable hashTableWithOptions:NSPointerFunctionsOpaqueMemory | NSPointerFunctionsOpaquePersonality]; [by_mem setObject:set forKey:(__bridge id)key]; }
                [set addObject:(__bridge id)(__bridge void *)b];
                if (![by_flags objectForKey:(__bridge id)key]) [by_flags setObject:@(((uint64_t)(!r->gone && r->t.pool && r->t.pool->magic == MAGIC('P', 'O', 'O', 'L') ? r->t.pool->flags : 0) << 32) | r->t.d.flags) forKey:(__bridge id)key]; } } }
    os_unfair_lock_unlock(&g_rmu);
    NSHashTable *waiting = [NSHashTable hashTableWithOptions:NSPointerFunctionsOpaqueMemory | NSPointerFunctionsOpaquePersonality];
    NSHashTable *waiting_bufs = [NSHashTable hashTableWithOptions:NSPointerFunctionsOpaqueMemory | NSPointerFunctionsOpaquePersonality];
    pthread_mutex_lock(&g_deferred_mu);
    for (NvDeferredRelease *d in g_deferred) {
        id<MTLTexture> b = census_base(d->object);
        if (b) { [waiting addObject:(__bridge id)(__bridge void *)b]; [keep addObject:b]; }
        else if (!d->keep_resident && [d->object conformsToProtocol:@protocol(MTLBuffer)]) {
            [waiting_bufs addObject:(__bridge id)(__bridge void *)d->object];
            [keep addObject:d->object];
        }
    }
    pthread_mutex_unlock(&g_deferred_mu);
    uint64_t small_n[2][2] = {{0}}, small_b[2][2] = {{0}};   // [texture][shared storage]: residency objects of 64 KB or less
    uint64_t n_ret = 0, b_ret = 0, n_named = 0, b_named = 0, n_wait = 0, b_wait = 0, n_none = 0, b_none = 0, n_buf = 0, b_buf = 0, n_buf_wait = 0, b_buf_wait = 0;
    enum { NF = 24 }; struct { unsigned long pf; uint64_t n, b; } fm[NF] = {{0}}; int nfm = 0;
    // Double-residency accounting by pool type (0: CPU_NO_ACCESS, 1: CPU-visible, 2: virtual/sparse)
    uint64_t dh_n[3] = {0}, dh_mtl[3] = {0}, dh_if_n[3] = {0}, dh_if_mtl[3] = {0};
    uint64_t go_n[3] = {0}, go_mtl[3] = {0};
    uint64_t sp_placed_n = 0, sp_placed_meta = 0, zc_n = 0, d24_n = 0, d24_mtl = 0, d24_guest = 0;
    uint64_t spare_n = 0, spare_b = 0, host_tex_n = 0, host_tex_b = 0;
    census_rvec dh_rng[3] = {{0}}, dh_phys_rng = {0}, go_rng[3] = {{0}}, zc_rng = {0};
    NSHashTable *seen_heaps = [NSHashTable hashTableWithOptions:NSPointerFunctionsOpaqueMemory | NSPointerFunctionsOpaquePersonality];
    os_unfair_lock_lock(&g_res_mu);
    NSArray<id<MTLAllocation>> *res = g_res_objects.allObjects;
    NSArray<id<MTLAllocation>> *tres = g_tmp_res_objects.allObjects;
    os_unfair_lock_unlock(&g_res_mu);
    if (tres.count) res = res ? [res arrayByAddingObjectsFromArray:tres] : tres;
    for (id<MTLAllocation> o in res) { uint64_t z = res_bytes(o);
        if (z <= 65536) { int tx = [(id)o conformsToProtocol:@protocol(MTLTexture)], sh = ((id<MTLResource>)o).storageMode == MTLStorageModeShared; small_n[tx][sh]++; small_b[tx][sh] += z; }
        if (![(id)o conformsToProtocol:@protocol(MTLTexture)]) {
            n_buf++; b_buf += z;
            if ([waiting_bufs containsObject:(__bridge id)(__bridge void *)o]) { n_buf_wait++; b_buf_wait += z; }
            continue;
        }
        id<MTLTexture> t = (id)o; if (t.parentTexture) continue;
        unsigned long pf = (unsigned long)t.pixelFormat; int i = 0; while (i < nfm && fm[i].pf != pf) i++; if (i == nfm && nfm < NF) fm[nfm++].pf = pf; if (i < NF) { fm[i].n++; fm[i].b += z; }
        if ([named containsObject:(__bridge id)(__bridge void *)t]) { n_named++; b_named += z; }
        else if ([named_ret containsObject:(__bridge id)(__bridge void *)t]) { n_ret++; b_ret += z; }
        else if ([waiting containsObject:(__bridge id)(__bridge void *)t]) { n_wait++; b_wait += z; }
        else { n_none++; b_none += z; }
        // Effective GPU backing bytes of this base texture: heap-placed textures charge their placement heap once; buffer-backed views take 0 extra Metal bytes.
        uint64_t mb = 0;
        if (t.buffer) mb = 0;
        else if (t.isSparse) mb = z;
        else if (t.heap) {
            id<MTLHeap> h = t.heap;
            if (![seen_heaps containsObject:(__bridge id)(__bridge void *)h]) {
                [seen_heaps addObject:(__bridge id)(__bridge void *)h];
                mb = h.allocatedSize ? h.allocatedSize : h.size;
            }
        } else mb = z;
        if ([spares containsObject:(__bridge id)(__bridge void *)t] && ![primaries containsObject:(__bridge id)(__bridge void *)t]) {
            spare_n++; spare_b += mb; continue;
        }
        NvTexMeta *m = objc_getAssociatedObject(t, &g_tex_meta_key);
        if (!m) { host_tex_n++; host_tex_b += mb; continue; }
        int pb = m->sparse_pool ? 2 : (m->pool_flags & NVN_MEMORY_POOL_FLAGS_CPU_NO_ACCESS) ? 0 : (m->pool_flags & NVN_MEMORY_POOL_FLAGS_VIRTUAL) ? 2 : 1;
        if (mb > 0 && m->nvn_format == NVN_FORMAT_DEPTH24_STENCIL8 && t.pixelFormat == MTLPixelFormatDepth32Float_Stencil8) {
            d24_n++; d24_mtl += mb; d24_guest += m->guest_bytes;
        }
        if (m->kind == TEX_META_PACKAGED || m->kind == TEX_META_INIT_FILL) {
            dh_n[pb]++; dh_mtl[pb] += mb;
            if (m->kind == TEX_META_INIT_FILL) { dh_if_n[pb]++; dh_if_mtl[pb] += mb; }
            census_rvec_add(&dh_rng[pb], m->mem, m->guest_bytes);
            if (pb < 2) census_rvec_add(&dh_phys_rng, m->mem, m->guest_bytes);
        } else if (m->kind == TEX_META_GPU_ONLY) {
            go_n[pb]++; go_mtl[pb] += mb;
            census_rvec_add(&go_rng[pb], m->mem, m->guest_bytes);
        } else if (m->kind == TEX_META_SPARSE_PLACED) {
            sp_placed_n++; sp_placed_meta += mb;
        } else {
            zc_n++; census_rvec_add(&zc_rng, m->mem, m->guest_bytes);
        } }
    uint64_t dh_guest[3] = {0}, dh_wired[3] = {0}, dh_phys_guest = 0, dh_phys_wired = 0;
    uint64_t go_guest[3] = {0}, go_wired[3] = {0}, zc_guest = 0;
    for (int pb = 0; pb < 3; pb++) {
        census_rvec_sum(&dh_rng[pb], pb < 2, &dh_guest[pb], &dh_wired[pb]);
        census_rvec_sum(&go_rng[pb], pb < 2, &go_guest[pb], &go_wired[pb]);
        free(dh_rng[pb].v); free(go_rng[pb].v);
    }
    census_rvec_sum(&dh_phys_rng, 1, &dh_phys_guest, &dh_phys_wired); free(dh_phys_rng.v);
    census_rvec_sum(&zc_rng, 0, &zc_guest, NULL); free(zc_rng.v);
    uint64_t sp_heaps_n = 0, sp_heaps_b = 0, sp_live_b = 0, sp_shared_b = 0;
    pthread_mutex_lock(&g_sp_mu);
    uint64_t sp64_n = g_sp_heaps ? (uint64_t)g_sp_heaps.count : 0;
    uint64_t sp16_n = g_sp16_heaps ? (uint64_t)g_sp16_heaps.count : 0;
    sp_heaps_n = sp64_n + sp16_n;
    sp_heaps_b = sp64_n * (uint64_t)SP_HEAP_TILES * SP_TILE + sp16_n * (uint64_t)SP16_HEAP_UNITS * SP16_UNIT * SP16_PAGE;
    sp_live_b = g_sp_live * SP_TILE + g_sp16_live * SP16_UNIT * SP16_PAGE;
    sp_shared_b = g_sp_shared * SP_TILE;
    pthread_mutex_unlock(&g_sp_mu);
    os_unfair_lock_lock(&g_rh_lk); unsigned rh_n = g_rh_n; uint64_t rh_b = g_rh_bytes; os_unfair_lock_unlock(&g_rh_lk);
    uint64_t up_slot_b = atomic_load_explicit(&g_up_slot_held_bytes, memory_order_relaxed);
    uint64_t arena_n = atomic_load_explicit(&g_arena_live, memory_order_relaxed);
    uint64_t arena_b = atomic_load_explicit(&g_arena_live_bytes, memory_order_relaxed);
    uint64_t geo_b = atomic_load_explicit(&g_gb_live_bytes, memory_order_relaxed);
    uint64_t snap_b = atomic_load_explicit(&g_snap_res_alloc_bytes, memory_order_relaxed);
    uint64_t edge_b = atomic_load_explicit(&g_pkg_edge_bytes, memory_order_relaxed);
    uint64_t lib_n = atomic_load_explicit(&g_lib_data_n, memory_order_relaxed);
    uint64_t lib_b = atomic_load_explicit(&g_lib_data_bytes, memory_order_relaxed);
    // Count each storage group's memory beyond its largest allocation, counting each placement heap once: textures placed in one heap (a resolution family's) share its bytes.
    // Summing each texture's allocatedSize counted a family of 36 sizes in one 15 MB heap as 490 MB (Ocarina of Time at the field's edge: 1,131 MB reported vs 78-122 MB by allocation).
    uint64_t dup_addr = 0, dup_tex = 0, dup_b = 0, dup_naive = 0;
    for (id key in by_mem) { NSHashTable *set = [by_mem objectForKey:key]; if (set.count < 2) continue; dup_addr++;
        uint64_t biggest = 0, sum = 0, nbig = 0, nsum = 0;
        NSHashTable *seen = [NSHashTable hashTableWithOptions:NSPointerFunctionsOpaqueMemory | NSPointerFunctionsOpaquePersonality];
        for (id<MTLTexture> b in set) {
            uint64_t raw = b.buffer ? 0 : b.allocatedSize; nsum += raw; if (raw > nbig) nbig = raw;
            uint64_t z = res_bytes(b);
            id<MTLHeap> h = b.heap;
            if (h) {
                if ([seen containsObject:(__bridge id)(__bridge void *)h]) continue;
                [seen addObject:(__bridge id)(__bridge void *)h];
                z = h.allocatedSize ? h.allocatedSize : h.size;
            }
            sum += z; if (z > biggest) biggest = z;
        }
        dup_tex += set.count - 1; dup_b += sum - biggest; dup_naive += nsum - nbig; }
    {   // the largest groups: each Metal texture over one storage address, so a reader can tell views made as copies from different images that reuse the memory
        NSMutableArray *groups = [NSMutableArray array];
        for (id key in by_mem) { NSHashTable *set = [by_mem objectForKey:key]; if (set.count >= 2) { [groups addObject:set]; objc_setAssociatedObject(set, &census_flags_key, [by_flags objectForKey:key], OBJC_ASSOCIATION_RETAIN_NONATOMIC); } }
        [groups sortUsingComparator:^NSComparisonResult(NSHashTable *x, NSHashTable *y) {
            uint64_t a_ = 0, b_ = 0; for (id t in x) a_ += ((id<MTLTexture>)t).allocatedSize; for (id t in y) b_ += ((id<MTLTexture>)t).allocatedSize;
            return a_ > b_ ? NSOrderedAscending : a_ < b_ ? NSOrderedDescending : NSOrderedSame; }];
        for (NSUInteger g = 0; g < groups.count && g < 8; g++) {
            char gl[700]; size_t go = 0;
            for (id<MTLTexture> t in groups[g]) if (go < sizeof gl) go += snprintf(gl + go, sizeof gl - go, "%s[fmt %lu %lux%lux%lu type %lu mips %lu slices %lu usage %#lx %lu KB]", go ? " " : "",
                (unsigned long)t.pixelFormat, (unsigned long)t.width, (unsigned long)t.height, (unsigned long)t.depth, (unsigned long)t.textureType, (unsigned long)t.mipmapLevelCount,
                (unsigned long)t.arrayLength, (unsigned long)t.usage, (unsigned long)(t.allocatedSize >> 10));
            uint64_t fl = [objc_getAssociatedObject(groups[g], &census_flags_key) unsignedLongLongValue];
            MLOG("%s census: shared storage group %lu (%lu textures, texture flags %#llx, pool flags %#llx): %s", why, (unsigned long)g, (unsigned long)((NSHashTable *)groups[g]).count, fl & 0xffffffffull, fl >> 32, gl);
        }
    }
    for (int i = 0; i < nfm; i++) for (int j = i + 1; j < nfm; j++) if (fm[j].b > fm[i].b) { __typeof__(fm[0]) x = fm[i]; fm[i] = fm[j]; fm[j] = x; }
    char line[900] = "none"; size_t o = 0; for (int i = 0; i < nfm && i < 12 && o < sizeof line; i++) o += snprintf(line + o, sizeof line - o, "%s%lu: %llu, %llu MB", i ? "; " : "", fm[i].pf, (unsigned long long)fm[i].n, (unsigned long long)(fm[i].b >> 20));
    MLOG("%s census: textures named by serials, sharing or live descriptors' views %llu, %llu MB; only by retired descriptors' views %llu, %llu MB; only in the deferred-release queue %llu, %llu MB; named by nothing %llu, %llu MB; buffers %llu, %llu MB; descriptors %llu (%llu retired); storage addresses with several Metal textures %llu (%llu extra textures, %llu MB beyond each address's largest allocation, a heap counted once; %llu MB by each texture's own size)",
         why, (unsigned long long)n_named, (unsigned long long)(b_named >> 20), (unsigned long long)n_ret, (unsigned long long)(b_ret >> 20), (unsigned long long)n_wait, (unsigned long long)(b_wait >> 20), (unsigned long long)n_none, (unsigned long long)(b_none >> 20),
         (unsigned long long)n_buf, (unsigned long long)(b_buf >> 20), (unsigned long long)nreg, (unsigned long long)nretired, (unsigned long long)dup_addr, (unsigned long long)dup_tex, (unsigned long long)(dup_b >> 20), (unsigned long long)(dup_naive >> 20));
    MLOG("%s census: textures by Metal format: %s", why, line);
    MLOG("%s census: residency objects of 64 KB or less: buffers shared %llu (%llu KB), private %llu (%llu KB); textures shared %llu (%llu KB), private %llu (%llu KB)", why,
         (unsigned long long)small_n[0][1], (unsigned long long)(small_b[0][1] >> 10), (unsigned long long)small_n[0][0], (unsigned long long)(small_b[0][0] >> 10),
         (unsigned long long)small_n[1][1], (unsigned long long)(small_b[1][1] >> 10), (unsigned long long)small_n[1][0], (unsigned long long)(small_b[1][0] >> 10));
    { uint64_t nb[4] = {0}, bb[4] = {0};   // 0: only texture uploads looked it up, 1: anything else did, 2: nothing did, 3: both
      uint64_t r_dir_n = 0, r_dir_b = 0, r_gm_n = 0, r_gm_b = 0, r_oth_n = 0, r_oth_b = 0, nr_n = 0, nr_b = 0;
      uint64_t sp_n = 0, sp_b = 0, sp_vbuf_b = 0, sp_unbuf_b = 0, sp_vtex_b = 0;
      uint64_t gm_v_n = 0, gm_v_b = 0, gm_o_n = 0, gm_o_b = 0;
      uint64_t gm_vbuf_n = 0, gm_vbuf_b = 0, gm_vtouch_n = 0, gm_vtouch_b = 0, gm_vtex_n = 0, gm_vtex_b = 0, gm_empty_n = 0, gm_empty_b = 0;
      uint64_t gm_cna_n = 0, gm_cna_b = 0, gm_comp_n = 0, gm_comp_b = 0;
      os_unfair_lock_lock(&g_mu);
      for (int i = 0; i < g_npool; i++) {
          pool_ent *p = &g_pools[i];
          uint64_t span = (uint64_t)(p->hi - p->lo);
          int c = p->n_tex_reads && p->n_other ? 3 : p->n_other ? 1 : p->n_tex_reads ? 0 : 2;
          nb[c]++; bb[c] += span;
          if (!p->res && !p->ngsubs) { nr_n++; nr_b += span; continue; }
          uint64_t rb = p->res ? (p->blen ? p->blen : span) : pool_gsubs_bytes_locked(p);
          if (p->n_other) {
              r_dir_n++; r_dir_b += rb;
              if (p->reach == REACH_SPAN) {
                  sp_n++; sp_b += rb;
                  if (p->span_has_buf) sp_vbuf_b += rb; else sp_unbuf_b += rb;
                  sp_vtex_b += vtex_overlap_bytes_locked(p->lo, p->hi);
              }
          }
          else if (pool_in_gmem(p)) {
              r_gm_n++; r_gm_b += rb;
              if (p->flags & NVN_MEMORY_POOL_FLAGS_VIRTUAL) { gm_v_n++; gm_v_b += rb; } else { gm_o_n++; gm_o_b += rb; }
              if (vrange_overlaps(&g_vbuf, p->lo, p->hi)) { gm_vbuf_n++; gm_vbuf_b += rb; }
              else if (vtouch_overlaps(p->lo, p->hi)) { gm_vtouch_n++; gm_vtouch_b += rb; }
              else if (vrange_overlaps(&g_vtex, p->lo, p->hi)) { gm_vtex_n++; gm_vtex_b += rb; }
              else { gm_empty_n++; gm_empty_b += rb; }
              if (p->flags & NVN_MEMORY_POOL_FLAGS_CPU_NO_ACCESS) { gm_cna_n++; gm_cna_b += rb; }
              if (p->flags & NVN_MEMORY_POOL_FLAGS_COMPRESSIBLE) { gm_comp_n++; gm_comp_b += rb; }
          }
          else { r_oth_n++; r_oth_b += rb; }
      }
      os_unfair_lock_unlock(&g_mu);
      if (n_buf_wait) MLOG("%s census: deferred buffers %llu (%llu MB)", why, (unsigned long long)n_buf_wait, (unsigned long long)(b_buf_wait >> 20));
      MLOG("%s census: memory pools looked up only by texture uploads %llu, %llu MB; by other uses only %llu, %llu MB; by both %llu, %llu MB; by nothing %llu, %llu MB", why,
           (unsigned long long)nb[0], (unsigned long long)(bb[0] >> 20), (unsigned long long)nb[1], (unsigned long long)(bb[1] >> 20), (unsigned long long)nb[3], (unsigned long long)(bb[3] >> 20), (unsigned long long)nb[2], (unsigned long long)(bb[2] >> 20));
      MLOG("%s census: resident memory pools: direct %llu (%llu MB); gmem_map-only %llu (%llu MB); other %llu (%llu MB); non-resident %llu (%llu MB)", why,
           (unsigned long long)r_dir_n, (unsigned long long)(r_dir_b >> 20), (unsigned long long)r_gm_n, (unsigned long long)(r_gm_b >> 20),
           (unsigned long long)r_oth_n, (unsigned long long)(r_oth_b >> 20), (unsigned long long)nr_n, (unsigned long long)(nr_b >> 20));
      if (sp_n) {
          MLOG("%s census: direct REACH_SPAN pools: %llu (%llu MB; vbuf-bounded %llu MB, unbuffered %llu MB, overlapping live g_vtex %llu MB)", why,
               (unsigned long long)sp_n, (unsigned long long)(sp_b >> 20), (unsigned long long)(sp_vbuf_b >> 20),
               (unsigned long long)(sp_unbuf_b >> 20), (unsigned long long)(sp_vtex_b >> 20));
      }
      if (r_gm_n) {
          MLOG("%s census: gmem_map-only pools: virtual %llu (%llu MB), ordinary %llu (%llu MB); by reason: vbuf %llu (%llu MB), vtouch %llu (%llu MB), partial-vtex %llu (%llu MB), no-vtex %llu (%llu MB); flags: CPU_NO_ACCESS %llu (%llu MB), COMPRESSIBLE %llu (%llu MB)", why,
               (unsigned long long)gm_v_n, (unsigned long long)(gm_v_b >> 20), (unsigned long long)gm_o_n, (unsigned long long)(gm_o_b >> 20),
               (unsigned long long)gm_vbuf_n, (unsigned long long)(gm_vbuf_b >> 20), (unsigned long long)gm_vtouch_n, (unsigned long long)(gm_vtouch_b >> 20),
               (unsigned long long)gm_vtex_n, (unsigned long long)(gm_vtex_b >> 20), (unsigned long long)gm_empty_n, (unsigned long long)(gm_empty_b >> 20),
               (unsigned long long)gm_cna_n, (unsigned long long)(gm_cna_b >> 20), (unsigned long long)gm_comp_n, (unsigned long long)(gm_comp_b >> 20));
      } }
    const double M = 1048576.0;
    MLOG("%s census: double-held textures (guest + Metal): CPU_NO_ACCESS %llu (Metal %.1f MB, guest %.1f MB, wired %.1f MB; init-fill %llu, %.1f MB); CPU-visible %llu (Metal %.1f MB, guest %.1f MB, wired %.1f MB; init-fill %llu, %.1f MB); virtual/sparse whole %llu (Metal %.1f MB, guest %.1f MB); total %llu (Metal %.1f MB, guest %.1f MB, wired %.1f MB)",
         why, (unsigned long long)dh_n[0], dh_mtl[0] / M, dh_guest[0] / M, dh_wired[0] / M, (unsigned long long)dh_if_n[0], dh_if_mtl[0] / M,
         (unsigned long long)dh_n[1], dh_mtl[1] / M, dh_guest[1] / M, dh_wired[1] / M, (unsigned long long)dh_if_n[1], dh_if_mtl[1] / M,
         (unsigned long long)dh_n[2], dh_mtl[2] / M, dh_guest[2] / M,
         (unsigned long long)(dh_n[0] + dh_n[1] + dh_n[2]), (dh_mtl[0] + dh_mtl[1] + dh_mtl[2]) / M, (dh_phys_guest + dh_guest[2]) / M, dh_phys_wired / M);
    MLOG("%s census: single-stored textures: GPU-only CPU_NO_ACCESS %llu (Metal %.1f MB, guest %.1f MB, wired %.1f MB); GPU-only CPU-visible %llu (Metal %.1f MB, guest %.1f MB, wired %.1f MB); GPU-only virtual/sparse %llu (Metal %.1f MB, guest %.1f MB); placement sparse %llu (meta %.1f MB; %llu heaps %.1f MB, live tiles %.1f MB, shared %.1f MB); zero-copy linear/buffer %llu (guest %.1f MB); D24S8->D32F_S8 %llu (Metal %.1f MB vs guest %.1f MB)",
         why, (unsigned long long)go_n[0], go_mtl[0] / M, go_guest[0] / M, go_wired[0] / M,
         (unsigned long long)go_n[1], go_mtl[1] / M, go_guest[1] / M, go_wired[1] / M,
         (unsigned long long)go_n[2], go_mtl[2] / M, go_guest[2] / M,
         (unsigned long long)sp_placed_n, sp_placed_meta / M, (unsigned long long)sp_heaps_n, sp_heaps_b / M, sp_live_b / M, sp_shared_b / M,
         (unsigned long long)zc_n, zc_guest / M, (unsigned long long)d24_n, d24_mtl / M, d24_guest / M);
    MLOG("%s census: host extras: waiting recycled heaps %u (%.1f MB); packaged spares %llu (%.1f MB); upload staging slots %.1f MB; arena blocks %llu (%.1f MB); geometry scratch %.1f MB; host-internal textures %llu (%.1f MB) + present snapshots %.1f MB; edge snapshots %.1f MB; shader library data %llu (%.1f MB)",
         why, rh_n, rh_b / M, (unsigned long long)spare_n, spare_b / M, up_slot_b / M, (unsigned long long)arena_n, arena_b / M, geo_b / M,
         (unsigned long long)host_tex_n, host_tex_b / M, snap_b / M, edge_b / M, (unsigned long long)lib_n, lib_b / M);
    #undef CN_ADD
} }
#include "nvn_capture.inc"   // DM_NVN_CAPTURE (one frame for dm/gfx/tests/nvn_replay)
#include "nvn_ndve.inc"      // DM_NDVE_ENGINE (nn::ndve's movie network)

// ---------- Layer 2 nvn_tex_mtl.m downward hook adapters ----------
static uint64_t mtl_sub_serial(void) { return g_sub_serial; }
static uint64_t mtl_tex_sub_serial(void) { return g_pkg_sub_serial; }
static int mtl_tex_in_pool_walk(void) { return g_pool_walk; }
static uint32_t mtl_tex_tu_now(void) { return g_tu_now; }
static int mtl_pkg_edge_gpu_busy(const tex_t *t, uint64_t lo, uint64_t hi) {
    return b2b_texture_dep(t) || pend_hits(lo, t->L.size) || g_sbw_over || sbw_hits_exact(lo, hi) || gw_live_exact(lo, hi);
}
static int mtl_linear_fit_exact(const tex_t *t) {
    uint32_t pf; void *mb; uint64_t mo; size_t row;
    return linear_fit(t, &pf, &mb, &mo, &row) == 1;
}
static void mtl_up_flush_if_idle(void) { if (!g_cb) up_flush(); }
static void mtl_up_blit_at(id<MTLBuffer> src, size_t off, size_t row, size_t image, MTLSize size,
                           id<MTLTexture> dst, NSUInteger slice, NSUInteger level, MTLOrigin origin, int bar) {
    up_blit_add_at(src, off, row, image, size, dst, slice, level, origin);
    if (bar && g_nup_blits) g_up_blits[g_nup_blits - 1].bar = 1;
}
static void mtl_up_keep_obj(id obj, int is_view) {
    if (is_view) { if (!g_up_views) g_up_views = [NSMutableArray array]; [g_up_views addObject:obj]; }
    else { [g_up_keep addObject:obj]; }
}
static void mtl_up_track_tex(id<MTLTexture> tex, uint64_t bytes, uint64_t ns) {
    if (tex) [g_up_texs addObject:tex];
    if (bytes) g_bp_up_bytes += bytes;
    if (ns) { atomic_fetch_add(&g_upload_ns, ns); g_up_total_ns += ns; }
}
static int mtl_up_lost_take(id tex) {
    return atomic_load_explicit(&g_up_lost_n, memory_order_relaxed) && up_lost_take(tex);
}
static uint64_t mtl_up_lost_gen(void) { return atomic_load(&g_up_lost_gen); }
static void mtl_wt_post_upload(const tex_t *t, id<MTLTexture> mt) {
    bcp_up_follow(t, mt);
    ua_note_cpu_write(t, mt);
}


// ---------- Layer 3 nvn_pso.m downward hook adapters ----------
static uint64_t mtl_pso_mp_count(int level) { return atomic_load_explicit(&g_mp_n[level], memory_order_relaxed); }
static void mtl_pso_bc_stats(uint64_t *draws, uint64_t *skipped_fs) {
    if (draws) *draws = g_bc_draws;
    if (skipped_fs) *skipped_fs = g_bc_skipped_fs;
}
static void mtl_pso_passdump_log(const char *msg) { PD("%s", msg); }

static id<MTLCommandBuffer> mtl_pres_q_cb(void) { return q_cb(); }
static void mtl_pres_cb_end(id cb, id<MTLResidencySet> also) { cb_end(cb, also); }
static void mtl_pres_q4_commit_slow(uint64_t elapsed, const char *where) { q4_commit_slow(elapsed, where); }
static void mtl_pres_at_addr(id t, uint64_t gpu, NSUInteger i, const char *where, int aside) { at_addr(t, gpu, i, where, aside); }
static void mtl_pres_mfx_order(id<MTL4CommandBuffer> cb, id<MTLTexture> src, MTLOrigin o, MTLSize z, id<MTLTexture> dst) { mfx_order(cb, src, o, z, dst); }
static int mtl_pres_gpu_lost(void) { return atomic_load(&g_gpu_lost); }
static uint64_t mtl_pres_cur_frame(void) { return atomic_load(&g_cur_frame); }
static int mtl_pres_gpu_frame_end(uint64_t frame, double cb, double *end_out) {
    unsigned k = frame % GRING; uint64_t tag = frame + 1;
    if (atomic_load_explicit(&g_gpu[k].frame, memory_order_acquire) != tag) return 0;
    int pend = atomic_load_explicit(&g_gpu[k].pending, memory_order_acquire);
    uint64_t t1 = atomic_load_explicit(&g_gpu[k].t1, memory_order_relaxed);
    if (atomic_load_explicit(&g_gpu[k].frame, memory_order_acquire) != tag) return 0;
    if (pend) *end_out = cb;
    else if (t1) *end_out = t1 / 1e9;
    else return 0;
    return 1;
}
static int mtl_pres_origin_ll(void) { return atomic_load_explicit(&g_origin_ll, memory_order_relaxed); }
static void mtl_pres_bootprof_log(uint64_t present_n) {
    if (!bootprof() || (present_n != 1 && present_n % 120 != 0)) return;
    if (present_n == 1) g_bp_first_present = bp_now() - g_bp_t0;
    MLOG("[bootprof] t=%.3f s present #%llu: metallibs loaded %llu / %.1f ms; pipelines created %llu / %.1f ms (all synchronous on the submit thread); prewarmed and used: shaders %llu / render pipelines %llu / compute pipelines %llu; "
         "texture uploads %.1f MB / %llu first uploads + %llu re-uploads / %.1f ms; first present t=%.3f s", (bp_now() - g_bp_t0) / 1e9, present_n,
         g_bp_lib_n, g_bp_lib_ns / 1e6, g_bp_pso_n, g_bp_pso_ns / 1e6, g_warm_claim_shaders, g_warm_claim_rps, g_warm_claim_cps,
         g_bp_up_bytes / 1048576.0, g_pkg_uploads, g_pkg_reuploads,
         g_up_total_ns / 1e6, g_bp_first_present / 1e9);
}
static void mtl_pres_ws_snap_put(uint64_t t0, int blocked) { ws_put(WS_SNAP, t0, blocked); }
static int mtl_pres_snap_rec_commit(id<MTL4CommandBuffer> cb, MTL4CommitOptions *o, id<MTLSharedEvent> snap_ev, uint64_t v, _Atomic uint64_t *cmt, id<MTLSharedEvent> pres_ev, uint64_t pt) {
    if (!rec_on() || !g_rb_started) return 0;
    if (on_sub_thread()) rec_publish();
    rec_blk *b = rec_own_begin();
    uint64_t *q;
    if (pres_ev && pt) {
        id<MTLSharedEvent> pe = pres_ev;
        q = rec_own_putn(b, RO_Q_BLOCK, 1, 1);
        q[0] = rec_obj([^{ os_unfair_lock_lock(&g_res_commit_mu); [g_q4 waitForEvent:pe value:pt]; os_unfair_lock_unlock(&g_res_commit_mu); } copy]);
    }
    q = rec_own_putn(b, RO_COMMIT_REAL, 2, 3); q[0] = o ? rec_obj(o) : 0; q[1] = rec_obj(cb); q[2] = (uintptr_t)"encode thread (snapshot copy)";
    q = rec_own_putn(b, RO_SIGNAL, 1, 2); q[0] = rec_obj(snap_ev); q[1] = v;
    q = rec_own_putn(b, RO_NOTE, 0, 2); q[0] = (uint64_t)(uintptr_t)cmt; q[1] = v;
    rec_own_push(b);
    return 1;
}
static id<MTLTexture> mtl_pres_resolve_tex(const tex_t *t, uint64_t ev_val, uint64_t *sub_fence_out) {
    id<MTLTexture> src = nil;
    if (ev_val || t->serial >= EXT_SERIAL) {
        src = tex_made(t);
    } else if (!own_tex_live(t->serial)) {
        src = tex_made(t);
        if (src && on_sub_thread() && g_up_cb) up_flush();
    } else if (on_sub_thread()) {
        src = tex_mtl(t);
        if (src && tex_from_storage(t)) up_flush();
    } else {
        src = tex_made(t);
    }
    if (sub_fence_out) *sub_fence_out = (!ev_val && on_sub_thread()) ? g_fence : 0;
    return src;
}
static void mtl_pres_passdump(uint64_t src_ser, uint64_t snap_ser) {
    if (snap_ser) PD("X ser=%llu snapshot=%llu", src_ser, snap_ser);
    else PD("X ser=%llu", src_ser);
}

static void mtl_pres_finish_gpu(void) { mtl_finish_gpu(); }
static int mtl_pres_rx_inflight(void) { return rx_inflight(); }
static void mtl_pres_sub_commit_wait(uint64_t fence) { sub_commit_wait(fence); }
static void mtl_pres_rec_note_wait(_Atomic uint64_t *slot, uint64_t target) { rec_note_wait(slot, target); }

#pragma clang attribute pop
