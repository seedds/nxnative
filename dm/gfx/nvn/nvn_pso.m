// Layer 3: Metal 4 pipeline compilation, pipeline archives, base specialization, hybrid pulling,
// parallel pending builds, pair prebuild, prewarm scheduling, and direct JSON descriptor export.
#import "nvn_pso.h"
#include "dmsh_chain.h"
#include "host_msl.h"
#include "../../host/dm.h"
#include "../../host/game_profile.h"
#include <errno.h>
#include <fcntl.h>
#include <math.h>
#include <stdarg.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/sysctl.h>
#include <time.h>
#include <unistd.h>
#include <zlib.h>
#if TARGET_OS_IPHONE
#include <os/proc.h>
#endif
#import <objc/message.h>
#import <objc/runtime.h>
void *front_metal_layer(void);

#pragma clang attribute push (__attribute__((availability(macos, introduced=26.0), availability(ios, introduced=26.0))), apply_to = any(function, objc_method))
#pragma clang attribute push (__attribute__((objc_externally_retained)), apply_to = any(function, objc_method))

#define MLOG(...) dm_log("[dm] [nvn-mtl] " __VA_ARGS__)
#define MDIE(...) do { MLOG("[RED] " __VA_ARGS__); abort(); } while (0)
#define VB_SLOT(st) ((st) < 14 ? 16 + (st) : (st))
#define RED_ONCE(k, ...) do { _Static_assert((k) < sizeof g_red_once / sizeof *g_red_once, "a RED_ONCE key past g_red_once: raise its size"); if (!atomic_fetch_add_explicit(&g_red_once[k], 1, memory_order_relaxed)) MLOG("[RED] " __VA_ARGS__); } while (0)

static uint64_t bp_now(void) { return clock_gettime_nsec_np(CLOCK_UPTIME_RAW); }
static void hm_rel(void *v) { CFRelease(v); }
static inline void hm_clear_id(nvn_hmap *m) { nvn_hm_clear(m, hm_rel); }

// Weak default for guest_clock_freeze_for (host provides strong symbol in hle_time.c; tests may override via nvn_pso_set_sys_ops).
__attribute__((weak)) void guest_clock_freeze_for(int reason, int on) { (void)reason; (void)on; }

// Shared globals owned by Layer 3.
int g_warm_started;
int g_rop_f16_hw_rtz;
uint64_t g_bp_pso_n, g_bp_pso_ns;
uint64_t g_vin_psos;
uint64_t (*g_warm_avail_fn)(void);

// ---------- Downward runtime hooks & testable system ops ----------
static nvn_pso_hooks g_pso_hooks;
void nvn_pso_set_runtime_hooks(const nvn_pso_hooks *hooks) {
    if (hooks) g_pso_hooks = *hooks;
    else memset(&g_pso_hooks, 0, sizeof g_pso_hooks);
}
static nvn_pso_sys_ops g_pso_sys_ops;
void nvn_pso_set_sys_ops(const nvn_pso_sys_ops *ops) {
    if (ops) g_pso_sys_ops = *ops;
    else memset(&g_pso_sys_ops, 0, sizeof g_pso_sys_ops);
}
static void pso_dispatch_after(dispatch_time_t when, dispatch_queue_t queue, dispatch_block_t block) {
    if (g_pso_sys_ops.dispatch_after_fn) g_pso_sys_ops.dispatch_after_fn(when, queue, block);
    else dispatch_after(when, queue, block);
}
static int pso_cond_wait(pthread_cond_t *cv, pthread_mutex_t *mu) {
    if (g_pso_sys_ops.cond_wait_fn) return g_pso_sys_ops.cond_wait_fn(cv, mu);
    return pthread_cond_wait(cv, mu);
}
void nvn_pso_clock_freeze(int reason, int on) {
    if (g_pso_sys_ops.clock_freeze_fn) g_pso_sys_ops.clock_freeze_fn(reason, on);
    else guest_clock_freeze_for(reason, on);
}

static int ps_sw_mode(const char *name, int dflt) { return g_pso_hooks.sw_mode ? g_pso_hooks.sw_mode(name, dflt) : dflt; }
static int ps_sw_on(int mode) { return g_pso_hooks.sw_on ? g_pso_hooks.sw_on(mode) : (mode != 0); }
int nvn_pso_sw_on(int mode) { return ps_sw_on(mode); }
static uint64_t ps_sub_serial(void) { return g_pso_hooks.sub_serial ? g_pso_hooks.sub_serial() : 0; }
static uint64_t ps_mp_count(int level) { return g_pso_hooks.mp_count ? g_pso_hooks.mp_count(level) : 0; }
static int ps_vin_on(NvShader *vs, const pso_key *k, int tf) { return g_pso_hooks.vin_on ? g_pso_hooks.vin_on(vs, k, tf) : 0; }
static int ps_vin_ct(const nvn_refl *rf, int v, int f, int on) { return g_pso_hooks.vin_ct ? g_pso_hooks.vin_ct(rf, v, f, on) : (rf ? rf->v[v].ct : 0); }
static int ps_vconv_wanted(const nvn_refl *rf, int v, const pso_key *k, int on) { return g_pso_hooks.vconv_wanted ? g_pso_hooks.vconv_wanted(rf, v, k, on) : 0; }
static int ps_pull_conversion(NvShader *vs, const pso_key *k) { return g_pso_hooks.pull_conversion ? g_pso_hooks.pull_conversion(vs, k) : 0; }
static int ps_pool_mark_skip_mode(void) { return g_pso_hooks.pool_mark_skip_mode ? g_pso_hooks.pool_mark_skip_mode() : 1; }
static int ps_bc_sw_mode(void) { return g_pso_hooks.bc_sw_mode ? g_pso_hooks.bc_sw_mode() : 1; }
static void ps_bc_stats(uint64_t *draws, uint64_t *skipped_fs) {
    if (g_pso_hooks.bc_stats) g_pso_hooks.bc_stats(draws, skipped_fs);
    else { if (draws) *draws = 0; if (skipped_fs) *skipped_fs = 0; }
}
static void ps_gpu_keep_quit(void) { if (g_pso_hooks.gpu_keep_quit) g_pso_hooks.gpu_keep_quit(); }
static int ps_passdump_on(void) { return g_pso_hooks.passdump_on ? g_pso_hooks.passdump_on() : 0; }
static void ps_passdump_log(const char *msg) { if (g_pso_hooks.passdump_log) g_pso_hooks.passdump_log(msg); }
static void ps_init(void) { if (g_pso_hooks.init) g_pso_hooks.init(); }
static int ps_has_window(void) { return g_pso_hooks.has_window ? g_pso_hooks.has_window() : (front_metal_layer() != NULL); }
static id<MTLRenderPipelineState> ps_mtk_build(const pso_key *k, NvShader *ts, NvShader *ms, NvShader *fs, NSError **error, int *archived) {
    return g_pso_hooks.mtk_build ? g_pso_hooks.mtk_build(k, ts, ms, fs, error, archived) : nil;
}
static MTL4MeshRenderPipelineDescriptor *ps_mtk_desc4(MTLRenderPipelineDescriptor *d, NvShader *ts, NvShader *ms, id<MTLFunction> ff, uint64_t off) {
    return g_pso_hooks.mtk_desc4 ? g_pso_hooks.mtk_desc4(d, ts, ms, ff, off) : nil;
}
static id<MTLFunction> ps_mtk_nop_fragment(void) {
    return g_pso_hooks.mtk_nop_fragment ? g_pso_hooks.mtk_nop_fragment() : nil;
}

void arch_died(NSError *e);
// Every compile reports service death before leaving the serialization gate, even when its caller ignores the error. Archive lookups do not compile.
static id compile_done(id result, NSError *error, NSError **out) {
    if (!result) { arch_died(error); if (out) *out = error; }
    plain_compile_end(); return result;
}
static id missing_pipeline_function(NSString *stage, NSError **out) {
    if (out) *out = [NSError errorWithDomain:@"nxnative.NVN.Pipeline" code:3
        userInfo:@{NSLocalizedDescriptionKey: [NSString stringWithFormat:@"missing %@ function", stage]}];
    return nil;
}
id<MTLComputePipelineState> dev_cps(id<MTLFunction> f, NSError **out) {
    if (!f) return missing_pipeline_function(@"compute", out);
    plain_compile_begin(); NSError *e = nil; id ps = [g_dev newComputePipelineStateWithFunction:f error:&e]; return compile_done(ps, e, out);
}
id<MTLRenderPipelineState> dev_rps(MTLRenderPipelineDescriptor *d, NSError **out) {
    if (!d.vertexFunction) return missing_pipeline_function(@"vertex", out);
    plain_compile_begin(); NSError *e = nil; id ps = [g_dev newRenderPipelineStateWithDescriptor:d error:&e]; return compile_done(ps, e, out);
}
id<MTLRenderPipelineState> dev_mps(MTLMeshRenderPipelineDescriptor *d, NSError **out) {
    // A mesh pipeline requires a fragment function even for depth-only rendering (mtk_nop_fragment).
    // Return a normal build failure if a required function could not be loaded or compiled.
    if (!d.meshFunction) return missing_pipeline_function(@"mesh", out);
    if (!d.fragmentFunction) return missing_pipeline_function(@"mesh fragment", out);
    plain_compile_begin(); NSError *e = nil; id ps = [g_dev newRenderPipelineStateWithMeshDescriptor:d options:MTLPipelineOptionNone reflection:nil error:&e]; return compile_done(ps, e, out);
}
id<MTLFunction> dev_fn(id<MTLLibrary> lib, NSString *name, MTLFunctionConstantValues *cv, NSError **out) {
    plain_compile_begin(); NSError *e = nil; id f = [lib newFunctionWithName:name constantValues:cv error:&e]; return compile_done(f, e, out);
}
id<MTLLibrary> dev_lib_opts(NSString *source, MTLCompileOptions *options, NSError **out) {
    plain_compile_begin(); NSError *e = nil; id lib = [g_dev newLibraryWithSource:source options:options error:&e]; return compile_done(lib, e, out);
}
id<MTLLibrary> dev_lib(NSString *source, NSError **out) {
    return dev_lib_opts(source, nil, out);
}
// The shaders the host writes itself (built-in kernels, clears, copies, index conversions, geometry packing, bias clamp, the present: dm/gfx/msl), compiled when the host is built and loaded by
// name (host_msl_lib), so none is compiled at run time. Tagged via lib_tag_host so any archived pipeline referencing a host shader (e.g. bias_clamp) gets a stable content-hashed arch_key (#4007).
// The diagnostic overrides (DM_NVN_HILITE, DM_NVN_TEXDUMP) still compile theirs from source
id<MTLLibrary> host_lib_from(id<MTL4Compiler> compiler, const char *name, NSError **out) {
    plain_compile_begin(); NSError *e = nil; id<MTLLibrary> lib = host_msl_lib(g_dev, compiler, name, &e);
    return compile_done(lib_tag_host(lib, name), e, out);
}
id<MTLLibrary> host_lib(const char *name, NSError **e) { return host_lib_from(nil, name, e); }
int pf_is_float(MTLPixelFormat f) {   // Float color formats that can store NaN (sentinel choice for the load-elision probe; RGB9E5 cannot store NaN and does not count)
    switch (f) { case MTLPixelFormatR16Float: case MTLPixelFormatRG16Float: case MTLPixelFormatRGBA16Float: case MTLPixelFormatR32Float:
        case MTLPixelFormatRG32Float: case MTLPixelFormatRGBA32Float: case MTLPixelFormatRG11B10Float: return 1; default: return 0; }
}
@implementation WarmItem @end

NSMutableArray<WarmItem *> *g_warm_items;
os_unfair_lock g_warm_lock = OS_UNFAIR_LOCK_INIT;
_Atomic int g_warm_ready;
uint64_t g_warm_t0;
_Atomic int g_warm_running;   // Background warm-up has not finished yet (the loading screen on entering a run waits a little longer based on this, see mtl_warm_wait)
_Atomic int g_warm_bg;   // the prewarm runs beside the game (no prepare step: no window, or DM_PSO_PREPARE=0), not before its first frame
_Atomic int g_warm_stop;   // the process is ending (mtl_warm_stop): the prewarm takes no more lines
_Atomic uint64_t g_warm_shaders, g_warm_rps, g_warm_mps, g_warm_cps, g_warm_skip_fz, g_warm_skip_stale;   // the prewarm's workers count into them
_Atomic int g_warm_compile_only;   // Metal 4 archive compile-only prewarm: check archive index, compile only what it lacks, keep no pipelines in memory (#4007)
_Atomic uint64_t g_warm_arch_hits, g_warm_compiled;   // rows already in the archive index / newly compiled in compile-only mode
_Atomic int g_gmem_need_radix;   // 1 when the current gmem_map pool VA span > 1 TiB and shaders must enable dm_gmem_wide (FN_OFF_GMEM_WIDE)
_Atomic uint64_t g_mtk_arch, g_mtk_built, g_mtk_dev;   // native mesh pipelines (mtk_build, all threads): taken from the pipeline archive, built and captured for it (arch_harvest), built with no Metal 4 descriptor (not kept)
uint64_t g_warm_claim_shaders, g_warm_claim_rps, g_warm_claim_cps;
static FILE *g_pso_record; static int g_pso_record_checked;
static FILE *pso_record_file(void) {
    if (g_pso_record_checked) return g_pso_record;
    g_pso_record_checked = 1;
    const char *path = getenv("DM_PSO_RECORD");
    if (path && *path) g_pso_record = fopen(path, "a");
    return g_pso_record;
}
void pso_record(const char *fmt, ...) {
    FILE *f = pso_record_file();
    if (!f) return;
    va_list ap; va_start(ap, fmt); vfprintf(f, fmt, ap); va_end(ap); fflush(f);
}
// User manifest: shaders / pipelines used on this machine, including demands served by hybrid stand-ins before their builds finish; warmed at the next launch with the seed.
// Path = DM_PSO_USER, or pso_user.tsv under the parent of the save directory (DM_SAVE, Documents/save on iOS); tests use a fresh save copy per run, so they do not pollute each other
static NSString *pso_user_path(void) {
    const char *u = getenv("DM_PSO_USER"), *save = getenv("DM_SAVE");
    if (u && *u) return @(u);
    return save && *save ? [[@(save) stringByDeletingLastPathComponent] stringByAppendingPathComponent:@"pso_user.tsv"] : nil;
}
FILE *g_pso_user; int g_pso_user_checked;
static pso_seen_slot *g_pso_seen;
static size_t g_pso_seen_cap, g_pso_seen_n;
static int g_pso_seen_init;
static void pso_line_hash(const char *s, size_t n, uint64_t *o1, uint64_t *o2) {
    uint64_t h1 = 14695981039346656037ull, h2 = 0x9e3779b97f4a7c15ull;
    for (size_t i = 0; i < n; i++) {
        uint8_t c = (uint8_t)s[i];
        h1 ^= c; h1 *= 1099511628211ull;
        h2 = (h2 ^ c) * 0xbf58476d1ce4e5b9ull;
        h2 ^= h2 >> 31;
    }
    if (!h1 && !h2) h1 = 1;
    *o1 = h1; *o2 = h2;
}
static int pso_seen_add(const char *s, size_t n) {
    if (!g_pso_seen || (g_pso_seen_n + 1) * 2 >= g_pso_seen_cap) {
        size_t nc = g_pso_seen_cap ? g_pso_seen_cap * 2 : 131072;
        pso_seen_slot *nt = calloc(nc, sizeof *nt);
        if (!nt) return 1;
        if (g_pso_seen) for (size_t i = 0; i < g_pso_seen_cap; i++) {
            pso_seen_slot v = g_pso_seen[i];
            if (!v.h1 && !v.h2) continue;
            size_t j = (size_t)(v.h1 & (nc - 1));
            while (nt[j].h1 || nt[j].h2) j = (j + 1) & (nc - 1);
            nt[j] = v;
        }
        free(g_pso_seen); g_pso_seen = nt; g_pso_seen_cap = nc;
    }
    pso_seen_slot *tbl = g_pso_seen;
    if (!tbl || !g_pso_seen_cap) return 1;
    uint64_t h1, h2; pso_line_hash(s, n, &h1, &h2);
    size_t j = (size_t)(h1 & (g_pso_seen_cap - 1));
    while (tbl[j].h1 || tbl[j].h2) {
        if (tbl[j].h1 == h1 && tbl[j].h2 == h2) return 0;
        j = (j + 1) & (g_pso_seen_cap - 1);
    }
    tbl[j] = (pso_seen_slot){h1, h2};
    g_pso_seen_n++;
    return 1;
}
void pso_seen_reset(void) {
    free(g_pso_seen); g_pso_seen = NULL; g_pso_seen_cap = g_pso_seen_n = 0; g_pso_seen_init = 0;
}
static FILE *pso_user_file(void) {
    if (g_pso_user_checked) return g_pso_user;
    g_pso_user_checked = 1;
    NSString *path = pso_user_path();
    if (path) g_pso_user = fopen(path.fileSystemRepresentation, "a");
    return g_pso_user;
}
// Bundled prewarm seed list beside shader_map.tsv: prefer the gzipped form when present, fall back to plain .tsv.
static NSString *pso_manifest_seed_path(void) {
    if (!g_shmap_path) return nil;
    NSString *dir = g_shmap_path.stringByDeletingLastPathComponent;
    NSString *gz = [dir stringByAppendingPathComponent:@"pso_manifest.tsv.gz"];
    if ([NSFileManager.defaultManager fileExistsAtPath:gz]) return gz;
    return [dir stringByAppendingPathComponent:@"pso_manifest.tsv"];
}
// Downloaded prewarm seed list beside the save directory (updated by the launcher from GitHub): read additively after the bundled seed so a newer app build never loses rows.
static NSString *pso_manifest_downloaded_path(void) {
    const char *save = getenv("DM_SAVE");
    return save && *save ? [[@(save) stringByDeletingLastPathComponent] stringByAppendingPathComponent:@"pso_manifest.tsv.gz"] : nil;
}
// Read a prewarm list as raw UTF-8 bytes (plain or gzip-compressed, detected by the gzip magic 1f 8b; multi-member streams supported).
static NSData *pso_manifest_read_data(NSString *path) {
    NSData *raw = [NSData dataWithContentsOfFile:path];
    if (!raw) return nil;
    const uint8_t *b = raw.bytes;
    if (raw.length >= 2 && b[0] == 0x1f && b[1] == 0x8b) {
        if (raw.length > UINT32_MAX) return nil;
        NSMutableData *out = [NSMutableData dataWithCapacity:raw.length < (1u << 24) ? raw.length * 4 : (1u << 26)];
        if (!out) return nil;
        z_stream zs = {0};
        if (inflateInit2(&zs, 15 + 32) != Z_OK) return nil;
        zs.next_in = (Bytef *)b;
        zs.avail_in = (uInt)raw.length;
        uint8_t chunk[16384];
        int rc = Z_OK;
        for (;;) {
            zs.next_out = chunk;
            zs.avail_out = sizeof chunk;
            rc = inflate(&zs, Z_NO_FLUSH);
            size_t have = sizeof chunk - zs.avail_out;
            if (have) [out appendBytes:chunk length:have];
            if (rc == Z_STREAM_END) {
                if (!zs.avail_in) break;
                if (zs.avail_in < 2 || zs.next_in[0] != 0x1f || zs.next_in[1] != 0x8b || inflateReset(&zs) != Z_OK) { rc = Z_DATA_ERROR; break; }
                continue;
            }
            if (rc != Z_OK) break;
        }
        inflateEnd(&zs);
        if (rc != Z_STREAM_END) return nil;
        return out;
    }
    return raw;
}
NSString *pso_manifest_read(NSString *path) {
    NSData *d = pso_manifest_read_data(path);
    return d ? [[NSString alloc] initWithData:d encoding:NSUTF8StringEncoding] : nil;
}
_Atomic int g_warm_capped;   // warm_parse hit the row cap (skip arch_sweep; pso_user_record records skipped rows that a draw builds)
_Atomic int g_warm_budget_stop;   // 1 = OS memory pressure, 2 = low memory headroom (stops prewarm early)
void pso_user_record(const char *fmt, ...) {
    FILE *f = pso_user_file();
    if (!f) return;
    char line[8192]; va_list ap; va_start(ap, fmt); vsnprintf(line, sizeof line, fmt, ap); va_end(ap);
    if (!g_pso_seen_init) {
        g_pso_seen_init = 1;
        NSString *seed = pso_manifest_seed_path(), *dl = pso_manifest_downloaded_path(), *user = pso_user_path();
        NSMutableArray<NSString *> *paths = [NSMutableArray array];
        // When startup prewarm was capped or stopped early by memory budget, deduplicate only against pso_user.tsv so
        // rows skipped from community manifests get promoted into pso_user.tsv when drawn and prewarmed first next launch.
        if (!atomic_load(&g_warm_capped) && !atomic_load(&g_warm_budget_stop)) {
            if (seed) [paths addObject:seed];
            if (dl && (!seed || ![dl isEqualToString:seed])) [paths addObject:dl];
        }
        if (user) [paths addObject:user];
        for (NSString *path in paths) @autoreleasepool {
            NSData *raw = pso_manifest_read_data(path);
            if (!raw || !raw.length) continue;
            const char *p = raw.bytes, *end = p + raw.length;
            while (p < end) {
                const char *nl = memchr(p, '\n', (size_t)(end - p));
                const char *le = nl ? nl : end;
                if (le > p && le[-1] == '\r') le--;
                size_t len = (size_t)(le - p);
                const char *line_s = p;
                p = nl ? nl + 1 : end;
                if (len && line_s[0] != '#') pso_seen_add(line_s, len);
            }
        }
    }
    size_t ll = strlen(line), n = (ll && line[ll - 1] == '\n') ? ll - 1 : ll;   // Compared with the manifest file line by line (without the newline)
    if (!n || !pso_seen_add(line, n)) return;
    fputs(line, f); fflush(f);
}
// Library tagging, function specialization, shader loading, and builtins live in nvn_shader.m (Layer 2).
int g_pre_tool;
id<MTLComputePipelineState> cps_new(id<MTLFunction> f, NSError **e);
id<MTLComputePipelineState> cps_new_rt_vft(NvShader *shader, NSString *name, NSArray *visNames, NSIndexSet *want,
                                                  NSMutableArray *binsCache, id<MTLComputePipelineState> __strong *baseCpsIO,
                                                  id<MTLVisibleFunctionTable> __strong *outVft, NSError **error);
int vattr_bytes(int f) {   // bytes of one element of NVN vertex format f; 0 = not a vertex format
    static const uint8_t c[12] = {1, 1, 1, 1, 2, 2, 2, 2, 2, 4, 4, 4};   // per component of 0x01-0x30 (one to four components): UNORM8 SNORM8 UINT8 SINT8, F16 UNORM16 SNORM16 UINT16 SINT16, F32 UINT32 SINT32
    if (f >= 0x01 && f <= 0x30) return c[(f - 1) % 12] * ((f - 1) / 12 + 1);
    if (f == 0x3D || f == 0x3E || f == 0x69 || f == 0x3F || f == 0x9A) return 4;   // 10:10:10:2, 11:11:10 float, BGRA8
    if (f >= 0x51 && f <= 0x68) { int i = (f - 0x51) >> 1; return (i / 3 + 1) * (1 << (i % 3)); }   // integers read as floats (vconv_i2f): 8 / 16 / 32-bit components
    return 0;
}
// vconv_i2f lives inline in nvn_pso.h.
// Correct the vertex format by the shader input's component type: integer inputs require the same signedness; float inputs accept numeric 8 / 16-bit fetch only for explicit i2f formats.
// Integer input (inferred at translation time as "only used as an integer", dmsh_entry.py int_inputs) with an integer format: on a signedness mismatch switch to the same width with the other sign (bit pattern unchanged for 32-bit components;
// 8 / 16-bit ones would be widened the wrong way, so ps_vconv_wanted converts them first and this switch is only the fallback when the conversion slots run out); with a four-component 32-bit float format read it as an integer of the same width (bit pattern unchanged). Short float vectors need float padding through a shadow or CPU conversion.
// Other mismatches cannot keep the register bit pattern (including ordinary integer formats numerically converted into float inputs): report once and keep the format.
MTLVertexFormat vfmt_for_ct(MTLVertexFormat f, int ct, int nvn_fmt) {
    static const MTLVertexFormat U[] = { MTLVertexFormatUChar, MTLVertexFormatUChar2, MTLVertexFormatUChar3, MTLVertexFormatUChar4, MTLVertexFormatUShort, MTLVertexFormatUShort2, MTLVertexFormatUShort3, MTLVertexFormatUShort4, MTLVertexFormatUInt, MTLVertexFormatUInt2, MTLVertexFormatUInt3, MTLVertexFormatUInt4 };
    static const MTLVertexFormat I[] = { MTLVertexFormatChar, MTLVertexFormatChar2, MTLVertexFormatChar3, MTLVertexFormatChar4, MTLVertexFormatShort, MTLVertexFormatShort2, MTLVertexFormatShort3, MTLVertexFormatShort4, MTLVertexFormatInt, MTLVertexFormatInt2, MTLVertexFormatInt3, MTLVertexFormatInt4 };
    static const MTLVertexFormat F[] = { MTLVertexFormatFloat, MTLVertexFormatFloat2, MTLVertexFormatFloat3, MTLVertexFormatFloat4 };
    int iu = -1, ii = -1, iff = -1;
    for (int i = 0; i < 12; i++) { if (U[i] == f) iu = i; if (I[i] == f) ii = i; }
    for (int i = 0; i < 4; i++) if (F[i] == f) iff = i;
    if (ct == NVN_CT_UINT) { if (iu >= 0) return f; if (ii >= 0) return U[ii]; if (iff >= 0) return U[8 + iff]; }
    else if (ct == NVN_CT_INT) { if (ii >= 0) return f; if (iu >= 0) return I[iu]; if (iff >= 0) return I[8 + iff]; }
    else {
        int ib, is;
        if (iu < 0 && ii < 0) return f;
        if (vconv_i2f(nvn_fmt, &ib, &is) && ib < 32) return f;   // numeric fetch is correct only for the explicit i2f formats
        if ((iu >= 8 && iu < 12) || (ii >= 8 && ii < 12)) return F[(iu >= 8 ? iu : ii) - 8];   // ordinary 32-bit integers: preserve their bits
    }
    // An integer input fed a normalized, half or packed format: Maxwell would hand the shader the bits of the converted float, which Metal cannot, and Metal refuses the whole pipeline
    // ("Vertex attribute … of type uint4 cannot be read using MTLAttributeFormatHalf2"). Read the same bytes as integers of the same layout instead, so the pipeline exists and the draw is kept.
    // Fire Emblem: Three Houses: KTGL's character shaders read attribute 5 as integer bits (skinning data) and static meshes bind a Half2 there; with the pipeline refused, the characters'
    // shading draws were dropped and only black silhouettes remained (gender choice, in the prologue)
    if (ct == NVN_CT_UINT || ct == NVN_CT_INT) {
        static const struct { MTLVertexFormat f; uint8_t u; } P[] = {   // u = index into U / I with the same component size and count
            { MTLVertexFormatUCharNormalized, 0 }, { MTLVertexFormatCharNormalized, 0 }, { MTLVertexFormatUChar2Normalized, 1 }, { MTLVertexFormatChar2Normalized, 1 },
            { MTLVertexFormatUChar3Normalized, 2 }, { MTLVertexFormatChar3Normalized, 2 }, { MTLVertexFormatUChar4Normalized, 3 }, { MTLVertexFormatChar4Normalized, 3 }, { MTLVertexFormatUChar4Normalized_BGRA, 3 },
            { MTLVertexFormatUShortNormalized, 4 }, { MTLVertexFormatShortNormalized, 4 }, { MTLVertexFormatHalf, 4 }, { MTLVertexFormatUShort2Normalized, 5 }, { MTLVertexFormatShort2Normalized, 5 }, { MTLVertexFormatHalf2, 5 },
            { MTLVertexFormatUShort3Normalized, 6 }, { MTLVertexFormatShort3Normalized, 6 }, { MTLVertexFormatHalf3, 6 }, { MTLVertexFormatUShort4Normalized, 7 }, { MTLVertexFormatShort4Normalized, 7 }, { MTLVertexFormatHalf4, 7 },
            { MTLVertexFormatUInt1010102Normalized, 8 }, { MTLVertexFormatInt1010102Normalized, 8 }, { MTLVertexFormatFloatRG11B10, 8 },
        };
        for (unsigned i = 0; i < sizeof P / sizeof *P; i++) if (P[i].f == f) {
            RED_ONCE(91, "vertex attribute format %#x feeds a %s input: Metal does not allow it and the conversion slots are full; the raw bytes are read with the integer format of the same layout (the bit pattern differs from Maxwell's converted one)", nvn_fmt, ct == NVN_CT_UINT ? "uint" : "int");
            return ct == NVN_CT_UINT ? U[P[i].u] : I[P[i].u];
        }
    }
    RED_ONCE(66, "vertex attribute format %#x does not match shader input type %s; the bit pattern is not preserved (original format kept)", nvn_fmt, ct == NVN_CT_UINT ? "uint" : ct == NVN_CT_INT ? "int" : "float");
    return f;
}
MTLVertexFormat vfmt(int f) {
    switch (f) {
        case 0x01: return MTLVertexFormatUCharNormalized; case 0x02: return MTLVertexFormatCharNormalized; case 0x03: return MTLVertexFormatUChar; case 0x04: return MTLVertexFormatChar;
        case 0x05: return MTLVertexFormatHalf; case 0x06: return MTLVertexFormatUShortNormalized; case 0x07: return MTLVertexFormatShortNormalized;
        case 0x08: return MTLVertexFormatUShort; case 0x09: return MTLVertexFormatShort; case 0x0A: return MTLVertexFormatFloat; case 0x0B: return MTLVertexFormatUInt; case 0x0C: return MTLVertexFormatInt;
        case 0x0D: return MTLVertexFormatUChar2Normalized; case 0x0E: return MTLVertexFormatChar2Normalized; case 0x0F: return MTLVertexFormatUChar2; case 0x10: return MTLVertexFormatChar2;
        case 0x11: return MTLVertexFormatHalf2; case 0x12: return MTLVertexFormatUShort2Normalized; case 0x13: return MTLVertexFormatShort2Normalized; case 0x14: return MTLVertexFormatUShort2;
        case 0x15: return MTLVertexFormatShort2; case 0x16: return MTLVertexFormatFloat2; case 0x17: return MTLVertexFormatUInt2; case 0x18: return MTLVertexFormatInt2;
        case 0x19: return MTLVertexFormatUChar3Normalized; case 0x1A: return MTLVertexFormatChar3Normalized; case 0x1B: return MTLVertexFormatUChar3; case 0x1C: return MTLVertexFormatChar3;
        case 0x1D: return MTLVertexFormatHalf3; case 0x1E: return MTLVertexFormatUShort3Normalized; case 0x1F: return MTLVertexFormatShort3Normalized; case 0x20: return MTLVertexFormatUShort3;
        case 0x21: return MTLVertexFormatShort3; case 0x22: return MTLVertexFormatFloat3; case 0x23: return MTLVertexFormatUInt3; case 0x24: return MTLVertexFormatInt3;
        case 0x25: return MTLVertexFormatUChar4Normalized; case 0x26: return MTLVertexFormatChar4Normalized; case 0x27: return MTLVertexFormatUChar4; case 0x28: return MTLVertexFormatChar4;
        case 0x29: return MTLVertexFormatHalf4; case 0x2A: return MTLVertexFormatUShort4Normalized; case 0x2B: return MTLVertexFormatShort4Normalized; case 0x2C: return MTLVertexFormatUShort4;
        case 0x2D: return MTLVertexFormatShort4; case 0x2E: return MTLVertexFormatFloat4; case 0x2F: return MTLVertexFormatUInt4; case 0x30: return MTLVertexFormatInt4;
        case 0x3D: return MTLVertexFormatUInt1010102Normalized; case 0x69: return MTLVertexFormatInt1010102Normalized; case 0x3F: return MTLVertexFormatFloatRG11B10; case 0x9A: return MTLVertexFormatUChar4Normalized_BGRA;
    }
    int ib, is, in = vconv_i2f(f, &ib, &is);   // raw integer layout: numeric fetch into float inputs when eligible, otherwise pulling or vconv_bind's CPU fallback
    if (in) {
        static const MTLVertexFormat U[3][4] = { { MTLVertexFormatUChar, MTLVertexFormatUChar2, MTLVertexFormatUChar3, MTLVertexFormatUChar4 }, { MTLVertexFormatUShort, MTLVertexFormatUShort2, MTLVertexFormatUShort3, MTLVertexFormatUShort4 }, { MTLVertexFormatUInt, MTLVertexFormatUInt2, MTLVertexFormatUInt3, MTLVertexFormatUInt4 } };
        static const MTLVertexFormat I[3][4] = { { MTLVertexFormatChar, MTLVertexFormatChar2, MTLVertexFormatChar3, MTLVertexFormatChar4 }, { MTLVertexFormatShort, MTLVertexFormatShort2, MTLVertexFormatShort3, MTLVertexFormatShort4 }, { MTLVertexFormatInt, MTLVertexFormatInt2, MTLVertexFormatInt3, MTLVertexFormatInt4 } };
        return (is ? I : U)[ib == 8 ? 0 : ib == 16 ? 1 : 2][in - 1];
    }
    return MTLVertexFormatInvalid;
}
MTLBlendFactor bfac(int f) {
    switch (f) { case 1: return MTLBlendFactorZero; case 2: return MTLBlendFactorOne; case 3: return MTLBlendFactorSourceColor; case 4: return MTLBlendFactorOneMinusSourceColor;
        case 5: return MTLBlendFactorSourceAlpha; case 6: return MTLBlendFactorOneMinusSourceAlpha; case 7: return MTLBlendFactorDestinationAlpha; case 8: return MTLBlendFactorOneMinusDestinationAlpha;
        case 9: return MTLBlendFactorDestinationColor; case 10: return MTLBlendFactorOneMinusDestinationColor; case 11: return MTLBlendFactorSourceAlphaSaturated;
        case 0x10: return MTLBlendFactorSource1Color; case 0x11: return MTLBlendFactorOneMinusSource1Color; case 0x12: return MTLBlendFactorSource1Alpha; case 0x13: return MTLBlendFactorOneMinusSource1Alpha;
        case 0x61: return MTLBlendFactorBlendColor; case 0x62: return MTLBlendFactorOneMinusBlendColor; case 0x63: return MTLBlendFactorBlendAlpha; case 0x64: return MTLBlendFactorOneMinusBlendAlpha; }
    return MTLBlendFactorOne;
}
// NVN permits an unwritten secondary blend source (its value is undefined). Choose zero, as the shader translator's dual-source output initialization does.
// Fold its factors instead of asking Metal for an absent [[color(0), index(1)]]: MTLDevice rejects that descriptor and Metal 4's blend compiler can crash on it.
int blend_zero_src1(int f) {
    switch (f) {
        case NVN_BLEND_FUNC_SRC1_COLOR: case NVN_BLEND_FUNC_SRC1_ALPHA: return NVN_BLEND_FUNC_ZERO;
        case NVN_BLEND_FUNC_ONE_MINUS_SRC1_COLOR: case NVN_BLEND_FUNC_ONE_MINUS_SRC1_ALPHA: return NVN_BLEND_FUNC_ONE;
        default: return f;
    }
}
int blend_is_src1(int f) { return f >= NVN_BLEND_FUNC_SRC1_COLOR && f <= NVN_BLEND_FUNC_ONE_MINUS_SRC1_ALPHA; }
int blend_reads_src1(blend_st b) { return blend_is_src1(b.src_rgb) || blend_is_src1(b.dst_rgb) || blend_is_src1(b.src_a) || blend_is_src1(b.dst_a); }
int mtl_bfac_is_src1(MTLBlendFactor f) {
    return f == MTLBlendFactorSource1Color || f == MTLBlendFactorOneMinusSource1Color ||
           f == MTLBlendFactorSource1Alpha || f == MTLBlendFactorOneMinusSource1Alpha;
}
// Metal's validateWithDevice:5101 aborts if a non-specialized pipeline (MTLDevice, whole MTL4Compiler, or mesh pipeline) combines any Source1 blend factor with >1 color attachment
// (or uses Source1 on an attachment above 0). Guard those build paths so an unexpected descriptor returns an NSError instead of SIGABRT.
int pso_desc_has_src1_mrt(MTLRenderPipelineDescriptor *d) {
    if (!d || !d.rasterizationEnabled) return 0;
    int nrt = 0, src1 = 0, src1_hi = 0;
    for (int i = 0; i < 8; i++) {
        MTLRenderPipelineColorAttachmentDescriptor *c = d.colorAttachments[i];
        if (!c || c.pixelFormat == MTLPixelFormatInvalid) continue;
        nrt++;
        if (c.blendingEnabled && (mtl_bfac_is_src1(c.sourceRGBBlendFactor) || mtl_bfac_is_src1(c.destinationRGBBlendFactor) ||
                                  mtl_bfac_is_src1(c.sourceAlphaBlendFactor) || mtl_bfac_is_src1(c.destinationAlphaBlendFactor))) {
            src1 = 1;
            if (i > 0) src1_hi = 1;
        }
    }
    return src1_hi || (src1 && nrt > 1);
}
blend_st adv_blend(blend_st b);
// The colour attachment that takes the shader's output 0 blends with a SRC1 factor: the pipeline reads the shader's output 1 as its second source (dual-source blending)
int pso_reads_src1(const pso_key *k, int merged) {
    for (int i = 0; i < 8; i++) {
        if (!k->cfmt[i] || (merged ? k->lmap[i] : i) != 0 || !(k->blend_en & 1) || pf_int_kind((MTLPixelFormat)k->cfmt[i])) continue;
        if (blend_reads_src1(adv_blend(k->blend[0]))) return 1;
    }
    return 0;
}
int pso_key_keeps_src1_mrt(const pso_key *k, NvShader *fs) {
    if (!k || !fs || k->logic || !k->cfmt[0] || !(k->blend_en & 1) || pf_int_kind((MTLPixelFormat)k->cfmt[0])) return 0;
    if (!blend_reads_src1(adv_blend(k->blend[0]))) return 0;
    if (fs->rf.color_known && (!(fs->rf.color_mask & 1) || !(fs->rf.color_mask & 2) || !fs->u_dual)) return 0;
    for (int i = 1; i < 8; i++) if (k->cfmt[i]) return 1;
    return 0;
}
void pso_key_drop_mrt_for_dual(pso_key *k) {
    for (int i = 1; i < 8; i++) k->cfmt[i] = 0;
    pso_key_norm(k, 0);
}
// An advanced blend mode (blend_st.adv, hle_nvn.c) replaces the blend functions. The Porter-Duff modes with uncorrelated overlap are sums of the source and destination weighted by
// 1, 0, As, Ad and their complements (NV_blend_equation_advanced, with premultiplied colours), which the fixed-function factors give exactly; the result goes through the ADD equation.
// A source that is not premultiplied is multiplied by As first, which only a source factor of ONE can take (SRC_ALPHA). The other modes (multiply, screen, overlay, HSL, ...) need
// the destination colour in the shader and keep the state's own functions, with a red line
blend_st adv_blend(blend_st b) {
    if (!b.adv) return b;
    enum { Z = NVN_BLEND_FUNC_ZERO, O = NVN_BLEND_FUNC_ONE, SA = NVN_BLEND_FUNC_SRC_ALPHA, ISA = NVN_BLEND_FUNC_ONE_MINUS_SRC_ALPHA, DA = NVN_BLEND_FUNC_DST_ALPHA, IDA = NVN_BLEND_FUNC_ONE_MINUS_DST_ALPHA };
    // {source factor, destination factor} for colour, then for alpha
    static const uint8_t pd[][4] = {
        [NVN_BLEND_ADVANCED_MODE_ZERO] = {Z, Z, Z, Z},        [NVN_BLEND_ADVANCED_MODE_SRC] = {O, Z, O, Z},           [NVN_BLEND_ADVANCED_MODE_DST] = {Z, O, Z, O},
        [NVN_BLEND_ADVANCED_MODE_SRC_OVER] = {O, ISA, O, ISA}, [NVN_BLEND_ADVANCED_MODE_DST_OVER] = {IDA, O, IDA, O},
        [NVN_BLEND_ADVANCED_MODE_SRC_IN] = {DA, Z, DA, Z},     [NVN_BLEND_ADVANCED_MODE_DST_IN] = {Z, SA, Z, SA},
        [NVN_BLEND_ADVANCED_MODE_SRC_OUT] = {IDA, Z, IDA, Z},  [NVN_BLEND_ADVANCED_MODE_DST_OUT] = {Z, ISA, Z, ISA},
        [NVN_BLEND_ADVANCED_MODE_SRC_ATOP] = {DA, ISA, Z, O},  [NVN_BLEND_ADVANCED_MODE_DST_ATOP] = {IDA, SA, O, Z},
        [NVN_BLEND_ADVANCED_MODE_XOR] = {IDA, ISA, IDA, ISA},  [NVN_BLEND_ADVANCED_MODE_PLUS] = {O, O, O, O},
        [NVN_BLEND_ADVANCED_MODE_PLUS_CLAMPED] = {O, O, O, O}, [NVN_BLEND_ADVANCED_MODE_PLUS_CLAMPED_ALPHA] = {O, O, O, O},
    };
    const uint8_t *f = b.adv < sizeof pd / sizeof *pd && pd[b.adv][0] ? pd[b.adv] : NULL;
    if (!f || b.adv_ovl || (b.adv_npm && f[0] != O && f[0] != Z)) {
        static uint64_t seen; if (!(seen >> (b.adv & 63) & 1)) { seen |= 1ull << (b.adv & 63);
            LOG("[RED] advanced blend mode %#x (overlap %d, %spremultiplied source) has no fixed-function equivalent: the state's blend functions are used", (unsigned)b.adv, (int)b.adv_ovl, b.adv_npm ? "not " : ""); }
        return b;
    }
    b.src_rgb = b.adv_npm && f[0] == O ? SA : f[0]; b.dst_rgb = f[1]; b.src_a = f[2]; b.dst_a = f[3];
    b.eq_rgb = b.eq_a = NVN_BLEND_EQUATION_ADD;
    return b;
}
MTLBlendOperation bop(int e) { switch (e) { case 2: return MTLBlendOperationSubtract; case 3: return MTLBlendOperationReverseSubtract; case 4: return MTLBlendOperationMin; case 5: return MTLBlendOperationMax; } return MTLBlendOperationAdd; }

// Pipeline: cached by (program, target formats, blend / write mask, vertex layout, sample count)
nvn_hmap g_pso = {.klen = sizeof(pso_key)};
nvn_hmap g_pso_evict = {.klen = sizeof(pso_key)}, g_pso_warm = {.klen = sizeof(pso_key)};
// Two-generation (hot / warm) cache helpers for archive-backed Metal 4 pipelines.
// Steady-state draws hit `hot` (the existing map, which also holds pinned non-archiveable entries) with zero per-draw
// bookkeeping; `warm` hits promote back to `hot` in O(1) without archive lookup. On rotation (at submission start,
// between render passes), old `warm` entries retire after GPU completion via pso_retire_obj, and `evict` entries move
// from `hot` to `warm` while pinned entries stay untouched.
void pso_retire_obj(id obj) {
    if (!obj) return;
    uint64_t f = g_fence;
    if (f > atomic_load_explicit(&g_done, memory_order_acquire)) defer_obj_at(obj, 1, f);
}
uint32_t pso_gen_drain_warm(nvn_hmap *warm, nvn_hmap *trimmed, void (*retire)(id), NSMutableArray *drop) {
    uint32_t dropped = 0;
    if (!warm->cap) return 0;
    for (uint32_t i = 0; i < warm->cap; i++) {
        if (!warm->vals[i]) continue;
        if (trimmed) nvn_hm_put(trimmed, warm->keys + (size_t)i * warm->klen, (void *)1);
        id o = CFBridgingRelease(warm->vals[i]);
        warm->vals[i] = NULL;
        if (o) {
            if (drop) [drop addObject:o];
            else if (retire) retire(o);
        }
        dropped++;
    }
    free(warm->keys); free(warm->vals);
    warm->keys = NULL; warm->vals = NULL; warm->cap = 0; warm->n = 0;
    return dropped;
}
uint32_t pso_gen_rotate(nvn_hmap *hot, nvn_hmap *evict, nvn_hmap *warm, nvn_hmap *trimmed, void (*retire)(id), NSMutableArray *drop) {
    uint32_t dropped = pso_gen_drain_warm(warm, trimmed, retire, drop);
    if (evict->cap) {
        for (uint32_t i = 0; i < evict->cap; i++) {
            if (!evict->vals[i]) continue;
            const void *k = evict->keys + (size_t)i * evict->klen;
            void *v = nvn_hm_del(hot, k);
            if (v) {
                void *old = nvn_hm_put(warm, k, v);
                if (old) {
                    id oo = CFBridgingRelease(old);
                    if (oo) {
                        if (drop) [drop addObject:oo];
                        else if (retire) retire(oo);
                    }
                }
            }
        }
        free(evict->keys); free(evict->vals);
        evict->keys = NULL; evict->vals = NULL; evict->cap = 0; evict->n = 0;
    }
    return dropped;
}
nvn_hmap g_pso_fail = {.klen = sizeof(pso_key)};   // pipelines that failed to build: remembered and never retried (previously every draw recompiled it, over 10,000 times in one iPhone session)
const char g_tf_mark, g_amp_mark, g_discard_mark;
char g_geo_mark;
const char g_fsp_mark;
const char *pso_fout_hint(NvShader *fs, const uint32_t cfmt[8], char *b, size_t n);
// The class each colour target of this pipeline takes (bit n: target n unsigned, bit 8 + n: signed; a float or normalized one neither), over the outputs main0 declares, into *cls, and
// whether one of them is not the class main0 declares it as: then the fragment takes the typed-output entry point specialized for *cls (typed_fn). The hardware writes an output's bits to
// its target whatever the shader computed, so the pipeline's formats say what the outputs are: Luigi's Mansion 3's G-buffer is all integer (R32Uint, RGBA8Uint), Pokémon Sword's has colour
// 1 RGBA16Uint between two float targets, Kirby and the Forgotten Land's colour 5 is R8Uint beside float ones (GitHub issue #2760). Not for a merged pass (its fragment is the
// readable-tile version, bf_fn)
int pso_cls_cfmt(const uint32_t cfmt[8], NvShader *fs, uint32_t *cls) {
    int need = 0; *cls = 0;
    for (int i = 0; i < 8; i++) {
        if (!cfmt[i]) continue;
        int kind = pf_int_kind((MTLPixelFormat)cfmt[i]), decl;
        if (fs->rf.fcols_known) {   // what main0 declares it as; an output it does not declare takes no constant
            decl = fs->rf.ucols >> i & 1 ? 1 : fs->rf.scols >> i & 1 ? 2 : fs->rf.fcols >> i & 1 ? 0 : -1;
            if (decl < 0) continue;
        } else { if (fs->rf.color_known && !(fs->rf.color_mask >> i & 1)) continue; decl = 0; }   // a reflection without the classes: every output a float, as the translator declares them
        if (kind == 1) *cls |= 1u << i; else if (kind == 2) *cls |= 1u << (8 + i);
        need |= kind != decl;
    }
    return need;
}
int pso_cls(const pso_key *k, NvShader *fs, uint32_t *cls) { return pso_cls_cfmt(k->cfmt, fs, cls); }
int bz_on(void) { static int v = -1; if (v < 0) { const char *e = getenv("DM_NVN_BLEND_ZERO"); v = !(e && !strcmp(e, "0")); if (!v) MLOG("DM_NVN_BLEND_ZERO=0: a non-finite colour with a zero blend weight is blended as Apple's blender does (NaN kept)"); } return v; }
// lm: the draw's map from physical targets to the shader's outputs (physical target i holds output lm[i]; 0xff none), NULL for target i = output i, as pso_desc takes the pipeline's
uint32_t bz_word_for(const uint32_t cfmt[8], const uint8_t *lm, uint32_t blend_en, const blend_st blend[8]) {
    if (!blend_en || !bz_on()) return 0;
    uint32_t w = 0;
    for (int i = 0; i < 8; i++) {
        unsigned l = lm ? lm[i] : (unsigned)i;
        if (l >= 8 || !cfmt[i] || !(blend_en >> l & 1) || !pf_is_float((MTLPixelFormat)cfmt[i])) continue;
        blend_st b = adv_blend(blend[l]);
        if (b.eq_rgb == NVN_BLEND_EQUATION_MIN || b.eq_rgb == NVN_BLEND_EQUATION_MAX) continue;
        if (b.dst_rgb == NVN_BLEND_FUNC_SRC_COLOR || b.dst_rgb == NVN_BLEND_FUNC_ONE_MINUS_SRC_COLOR || blend_is_src1(b.dst_rgb)) continue;
        uint32_t m = b.src_rgb == NVN_BLEND_FUNC_SRC_ALPHA ? 1 : b.src_rgb == NVN_BLEND_FUNC_ONE_MINUS_SRC_ALPHA ? 2 : 0;
        w |= m << (DMSH_BLEND_ZERO_BITS * l);
    }
    return w;
}
// NVIDIA's colour unit converts a float colour into a normalized target by rounding the float32 product x * (2^n - 1) to nearest even; Apple's rounds the exact product to nearest
// (dm/gfx/tests/t_rop_round.m). They differ where the colour lies within rounding of a half step: Sonic Frontiers' G-buffer flags, the float32 constant 66.5 / 255, are 66 on the Switch
// and were 67 here, which turned its ambient light off. The pixel shader rounds such outputs itself (dmsh_rewrite.py blend_zero, dm_rop), and which ones and to what width comes from
// here: DMSH_BLEND_ROUND_BITS bits per colour output, for an 8-bit, 16-bit or RGB10A2 normalized target whose stored value is the conversion of the colour: blending off for it, MIN or
// MAX on both its colour and alpha (they keep one of two stored values, so a colour rounded first keeps the same one), or a logic operation (which takes the place of blending and
// rounds the colour as the target stores it; dmsh_logic.py dm_logic_norm then finds it exact). A 16-bit float target (R16F, RG16F, RGBA16F) takes DMSH_ROUND_F16 under the same
// conditions when hardware does not already convert toward zero (probed once in mtl_init_once: macOS M4 Pro / M5 Pro truncate in hardware so dm_rop_fc leaves 16-bit float targets at 0,
// while iPad Pro M4 / iPhone 17 Pro Max round to nearest even, breaking Super Mario Bros. Wonder's back-layer player depth compare). DM_NVN_ROP_F16=0/1 overrides the probe for testing.
// sRGB, signed, 32-bit and packed (RG11B10F, RGB9E5) float formats, packed 16-bit normalized formats and blended sums (rounded after the blend, out of a shader's reach) keep Apple's
// conversion. DM_NVN_ROP_ROUND=0 gives 0 for every draw, for A/B runs
int rop_on(void) { static int v = -1; if (v < 0) { const char *e = getenv("DM_NVN_ROP_ROUND"); v = !(e && !strcmp(e, "0")); if (!v) MLOG("DM_NVN_ROP_ROUND=0: colours go into normalized and 16-bit float targets as Apple's GPU converts them"); } return v; }
int rop_f16_need(void) {
    static int ov = -2;   // -2 unread, -1 auto (rop_f16_probe), 0 forced off, 1 forced on
    if (ov == -2) {
        const char *e = getenv("DM_NVN_ROP_F16");
        ov = (e && !strcmp(e, "0")) ? 0 : (e && !strcmp(e, "1")) ? 1 : -1;
        if (ov >= 0) MLOG("DM_NVN_ROP_F16=%d: 16-bit float targets %s", ov, ov ? "truncated toward zero in shaders" : "keep Apple's conversion");
    }
    return ov >= 0 ? ov : !g_rop_f16_hw_rtz;
}
uint32_t rop_class(MTLPixelFormat f) {
    switch (f) {
        case MTLPixelFormatR8Unorm: case MTLPixelFormatRG8Unorm: case MTLPixelFormatRGBA8Unorm: case MTLPixelFormatBGRA8Unorm: return DMSH_ROUND_8;
        case MTLPixelFormatR16Unorm: case MTLPixelFormatRG16Unorm: case MTLPixelFormatRGBA16Unorm: return DMSH_ROUND_16;
        case MTLPixelFormatRGB10A2Unorm: case MTLPixelFormatBGR10A2Unorm: return DMSH_ROUND_10_2;
        case MTLPixelFormatR16Float: case MTLPixelFormatRG16Float: case MTLPixelFormatRGBA16Float: return rop_f16_need() ? DMSH_ROUND_F16 : 0;
        default: return 0;
    }
}
uint32_t rop_word_for(const uint32_t cfmt[8], const uint8_t *lm, uint32_t blend_en, const blend_st blend[8], int logic) {
    if (!rop_on()) return 0;
    uint32_t w = 0;
    for (int i = 0; i < 8; i++) {
        unsigned l = lm ? lm[i] : (unsigned)i;
        if (l >= 8 || !cfmt[i]) continue;
        uint32_t c = rop_class((MTLPixelFormat)cfmt[i]); if (!c) continue;
        if (!logic && blend_en >> l & 1) {
            blend_st b = adv_blend(blend[l]);
            int mm = (b.eq_rgb == NVN_BLEND_EQUATION_MIN || b.eq_rgb == NVN_BLEND_EQUATION_MAX) && (b.eq_a == NVN_BLEND_EQUATION_MIN || b.eq_a == NVN_BLEND_EQUATION_MAX);
            if (!mm || b.adv) continue;
        }
        w |= c << (DMSH_BLEND_ROUND_BITS * l);
    }
    return w;
}
int pso4_on(void);
// Convert a 4-bit RGBA channel mask (R=1, G=2, B=4, A=8) to Metal's writeMask.
// Shared-exponent RGB9E5Float has no alpha channel and Metal's validator aborts on any partial writeMask (requiring All, None, or Unspecialized — even RGB without Alpha aborts).
MTLRenderPipelineDescriptor *pso_desc(const pso_key *k, NvShader *vs, NvShader *fs_, id<MTLFunction> fsfn_, int merged) {
    NvShader *fs = k->bias_clamp ? nil : fs_;
    id<MTLFunction> fsfn = k->bias_clamp ? bc_fs_fn(k->bias_clamp) : fsfn_;
    MTLRenderPipelineDescriptor *d = [MTLRenderPipelineDescriptor new];
    d.vertexFunction = vs && vs->mesh_kind != 2 ? vs->fn : nil; d.fragmentFunction = fsfn ? fsfn : fs ? fs->fn : nil;   // mtk_pso copies the raster state only: a mesh function is not a vertex function
    // Diagnostic DM_NVN_HILITE=fragment shader key,...: these draws use a solid-color fragment instead (keys 1–6 in order magenta / green / cyan / yellow / blue / white), to see where the geometry lands
    // Pipelines are built on several threads at once: the keys and the library are set up once (a lazy setup raced, and a thread used a library another had just replaced: Hades II, 6 keys)
    if (fs) { static char keys[6][24]; static int nk; static id<MTLLibrary> hl; static dispatch_once_t once;
        dispatch_once(&once, ^{ const char *e = getenv("DM_NVN_HILITE");
            for (const char *q = e; q && *q && nk < 6; q = strchr(q, ',') ? strchr(q, ',') + 1 : q + strlen(q)) { size_t n = strcspn(q, ","); if (n > 23) n = 23; memcpy(keys[nk], q, n); keys[nk++][n] = 0; }
            if (!nk) return;
            NSError *err = nil; hl = dev_lib(@"#include <metal_stdlib>\nusing namespace metal;\nstruct O { float4 c0 [[color(0)]]; float4 c1 [[color(1)]]; float4 c2 [[color(2)]]; };\n"
                "fragment O hl0() { return {float4(1,0,1,1),float4(1,0,1,1),float4(1,0,1,1)}; } fragment O hl1() { return {float4(0,1,0,1),float4(0,1,0,1),float4(0,1,0,1)}; }\n"
                "fragment O hl2() { return {float4(0,1,1,1),float4(0,1,1,1),float4(0,1,1,1)}; } fragment O hl3() { return {float4(1,1,0,1),float4(1,1,0,1),float4(1,1,0,1)}; }\n"
                "fragment O hl4() { return {float4(0,0,1,1),float4(0,0,1,1),float4(0,0,1,1)}; } fragment O hl5() { return {float4(1,1,1,1),float4(1,1,1,1),float4(1,1,1,1)}; }\n", &err);
            if (!hl) MLOG("[RED] HILITE shader compile failed %s", err.localizedDescription.UTF8String); });
        for (int i = 0; i < nk; i++) if (!strncmp(fs->key, keys[i], strlen(keys[i]))) {
            if (hl) d.fragmentFunction = [hl newFunctionWithName:[NSString stringWithFormat:@"hl%d", i]];
            break; } }
    // Colour targets of another class than main0 declares (pso_cls), logic operations (lop_key), and dual-source blending (pso_reads_src1: target 0 reads output 1 as its second
    // source): all three go through the typed-output entry point main0_u in the lazily-loaded side library <key>_bx (dmsh_entry.py fs_uint), specialized per set of classes and
    // fixed-function flags (typed_fn). A float output meeting an integer attachment, or the reverse: a pipeline built on its own is refused (Kirby and the Forgotten Land's 76 shaders
    // writing an R8Uint colour 5, GitHub issue #2760: most of the scene missing on the iPhone), one from a Metal 4 base is not, and the target takes undefined values with no error
    // (Kirby Star Allies' material target; DRAGON BALL: Sparking! ZERO's virtual texture page table, which held 255 everywhere and left the landscape flat green). Under dual-source
    // blending main0_u returns output 1 as [[color(0), index(1)]] and omits outputs 1..7 (Maxwell leaves attachments 1..7 as they were); a shader without dual-source support blends
    // with zero for the second source (blend_zero_src1), since passing SRC1 to Metal with no index(1) output crashes Metal 4's blend compiler (Pokémon Legends: Arceus). A pipeline of
    // the declared classes with an alpha test only keeps main0's alpha test entry point, which needs no specialization (at_fn)
    uint32_t targets = 0; for (int i = 0; i < 8; i++) if (k->cfmt[i]) targets |= 1u << i;   // not a merged pass: target i is output i
    uint32_t cls = 0; int typed = 0, typed_at = 0, dual_fn = 0;
    int dual = !k->logic && fs && !fsfn && fs->rf.color_known && (fs->rf.color_mask & 2) && d.fragmentFunction == fs->fn && pso_reads_src1(k, merged);   // a logic operation takes the place of blending
    if (fs && !fsfn && d.fragmentFunction == fs->fn) {
        int need = dual ? 0 : pso_cls(k, fs, &cls), lo = k->logic && fs->u_logic, du = dual && fs->u_dual;
        // Classic MTLDevice pipelines reject a fragment shader that writes [[depth(...)]] when depthAttachmentPixelFormat is Invalid; Maxwell discards the depth write, and Metal 4
        // descriptors name no depth format. Omit the depth output through main0_u on the MTLDevice path only, keeping Metal 4 bases shared across depth and depthless passes.
        int nd = !k->dfmt && fs->u_depth && !pso4_on();
        int at = k->atest && fs->u_alpha && (need || lo || du || nd);
        id<MTLFunction> tf = need || lo || du || nd ? typed_fn(fs, cls, at, lo, du, nd, targets) : nil;
        if (tf) { d.fragmentFunction = tf; typed = 1; typed_at = at; dual_fn = du; }
        else if (du) {}   // typed_fn logged the specialization failure; RED_ONCE below notes the zero fallback
        else if (!need) {}
        else if (fs->u_name) RED_ONCE(152, "shader %s: a colour target of this pipeline (classes 0x%x) is not of the class main0 declares, and its typed-output entry point did not specialize "
                                      "for it (the line above): the target takes undefined values", fs->key, cls);
        else { char hint[200]; RED_ONCE(152, "shader %s: a colour target of this pipeline (classes 0x%x) is not of the class main0 declares, and it has no typed-output entry point (dmsh_entry.py "
                                        "fs_uint: main0 of a shape it does not know): the target takes undefined values%s", fs->key, cls, pso_fout_hint(fs, k->cfmt, hint, sizeof hint)); }
    }
    if (dual && !dual_fn) {
        RED_ONCE(201, "shader %s writes output 1 and a pipeline blends with it as the second source, but it has no dual-source entry point%s: the second source counts as zero",
                 fs->key, fs->u_dual ? " (side library specialization failed above)" : "");
    }
    if (k->atest && fs && !typed_at) {   // the alpha test (atest_key): the same entry point's in the side library
        id<MTLFunction> af = fsfn ? nil : at_fn(fs, d.fragmentFunction);
        if (af) d.fragmentFunction = af;
        else if (fsfn) RED_ONCE(129, "alpha test not applied to a specialized fragment (readable-tile merge or diagnostic) of %s", fs->key);
    }
    if (k->logic && fs && !typed) {   // the logic operation (lop_key) of a shader without the typed-output entry point: main0's in the side library; never with the alpha test (lop_key)
        id<MTLFunction> lf = fsfn ? nil : lo_fn(fs, d.fragmentFunction, targets);
        if (lf) d.fragmentFunction = lf;
        else if (fsfn) RED_ONCE(136, "logic operation not applied to a specialized fragment (readable-tile merge or diagnostic) of %s", fs->key);
    }
    if (vs && (k->fsfn == TF_MARK || k->fsfn == GEO_MARK || k->fsfn == DISCARD_MARK)) { d.fragmentFunction = nil; d.rasterizationEnabled = NO; }
    // Only the original fragment entry can take the early-depth version. With alpha testing
    // or alpha-to-coverage, the fragment result must still decide which depth samples update.
    if (fs && fs->early_fn && d.fragmentFunction == fs->fn && !merged && !fsfn && !k->a2c &&
        !k->atest && !k->logic && (k->dfmt || k->sfmt) && (!fs->early_read_only || k->early_read_only))
        d.fragmentFunction = fs->early_fn;
    d.rasterSampleCount = k->samples ? k->samples : 1;
    d.alphaToCoverageEnabled = k->a2c;
    if (fs && fs->rf.reads_prim_id) d.label = PSO_WHOLE;
    for (int i = 0; i < 8; i++) {
        if (!k->cfmt[i]) continue;
        MTLRenderPipelineColorAttachmentDescriptor *c = d.colorAttachments[i];
        c.pixelFormat = (MTLPixelFormat)k->cfmt[i];
        int l = merged ? k->lmap[i] : i;
        uint32_t m = l == 0xff ? 0 : (k->chmask >> (4 * l)) & 0xf;
        // Output numbers the fragment shader does not write: zero write mask, no blending. Maxwell writes only the targets in the shader's output map and leaves the others untouched (whatever the blend state and channel mask);
        // on Metal an attachment the shader does not write has undefined contents, and with blending enabled that undefined value is blended in. Super Mario 3D World + Bowser's Fury's volume draws after the G-buffer (50d813761ca3f1f9 and others) write only outputs 0 and 2,
        // while targets 1 (normals) and 3 (pre-lighting) have SRC_ALPHA blending and all channels enabled
        int unwritten = fs && fs->rf.color_known && !fsfn && l != 0xff && (!(fs->rf.color_mask >> l & 1) || (dual_fn && l >= 1));
        if (unwritten) m = 0;
        // Components of a written output outside the shader's output map (SPH word 18): the GPU leaves them as they were; Metal writes the whole attachment, those components undefined
        // (the translator stores only the mapped ones). Lichii traced a NaN band above Ocarina of Time's horizon to this; its agl_common depth pass maps output 2's R only
        else if (fs && fs->rf.omap_known && !fsfn && l != 0xff) m &= fs->rf.omap >> (4 * l) & 0xf;
        c.writeMask = mtl_color_write_mask(c.pixelFormat, m);
        // Integer targets: no blending. Maxwell ignores the blend enable on them; Metal refuses the pipeline (an assertion even without the API validation layer): Luigi's Mansion 3's integer G-buffer (PR #105)
        if (!k->logic && l != 0xff && k->blend_en >> l & 1 && !unwritten && !pf_int_kind(c.pixelFormat)) {   // a logic operation takes the place of blending (lop_key)
            blend_st bl = adv_blend(k->blend[l]);
            if (fs && fs->rf.color_known && (l != 0 || !(fs->rf.color_mask & 2) || (dual && !dual_fn)) && !fsfn) {
                bl.src_rgb = blend_zero_src1(bl.src_rgb); bl.dst_rgb = blend_zero_src1(bl.dst_rgb);
                bl.src_a = blend_zero_src1(bl.src_a); bl.dst_a = blend_zero_src1(bl.dst_a);
            }
            // ONE + ZERO under ADD replaces the float attachment. LEGO Star Wars' bloom pass writes +Inf across an R11G11B10F target when this goes through Metal's blender.
            if (pf_is_float(c.pixelFormat) && bl.src_rgb == NVN_BLEND_FUNC_ONE && bl.dst_rgb == NVN_BLEND_FUNC_ZERO &&
                bl.src_a == NVN_BLEND_FUNC_ONE && bl.dst_a == NVN_BLEND_FUNC_ZERO &&
                bl.eq_rgb == NVN_BLEND_EQUATION_ADD && bl.eq_a == NVN_BLEND_EQUATION_ADD) continue;
            c.blendingEnabled = YES;
            c.sourceRGBBlendFactor = bfac(bl.src_rgb); c.destinationRGBBlendFactor = bfac(bl.dst_rgb);
            c.sourceAlphaBlendFactor = bfac(bl.src_a); c.destinationAlphaBlendFactor = bfac(bl.dst_a);
            c.rgbBlendOperation = bop(bl.eq_rgb); c.alphaBlendOperation = bop(bl.eq_a);
        }
    }
    d.depthAttachmentPixelFormat = (MTLPixelFormat)k->dfmt; d.stencilAttachmentPixelFormat = (MTLPixelFormat)k->sfmt;
    if (k->icb) d.supportIndirectCommandBuffers = YES;
    if (!vs) return d;   // a native mesh pipeline reuses only the fragment and attachment state
    if (vs->layer_out && k->fsfn != GEO_MARK) d.inputPrimitiveTopology = vs->geo_output == 1 ? MTLPrimitiveTopologyClassPoint : vs->geo_output == 6 ? MTLPrimitiveTopologyClassLine : MTLPrimitiveTopologyClassTriangle;
    if (k->fsfn == AMP_MARK || k->fsfn == FSP_MARK) d.maxVertexAmplificationCount = 2;   // a slice-merged pass's or a face-split draw's pipeline: the view mapping's layer offset applies (see g_sm_plan, fsp_plan)
    if (k->fsfn == FSP_MARK) d.label = PSO_FACE;
    if (k->fsfn == TF_MARK || k->fsfn == GEO_MARK) { d.vertexFunction = k->fsfn == GEO_MARK ? vs->geo_fn : vs->tf_fn; }   // transform feedback capture (tf_draw)
    if (k->fsfn == DISCARD_MARK) { d.vertexFunction = vs->discard_fn; }
    MTLVertexDescriptor *vd = [MTLVertexDescriptor vertexDescriptor];
    const nvn_refl *rf = &vs->rf; int nconv = 0, on = ps_vin_on(vs, k, k->fsfn == TF_MARK || k->fsfn == GEO_MARK || k->fsfn == DISCARD_MARK);
    if (k->bias_clamp) {
        id<MTLFunction> bf = bc_vs_fn(vs, (on & VIN_SHADOW) != 0);
        if (bf) { d.vertexFunction = bf; if (on & VIN_SHADOW) g_vin_psos++; }
        else if (on & VIN_SHADOW) { d.vertexFunction = vs->vfn; g_vin_psos++; }
    } else if (on & VIN_SHADOW) { d.vertexFunction = vs->vfn; g_vin_psos++; }   // the usable shadow-input entry point (see ps_vin_on)
    #define ZERO_ATTR(i, ct_) do { vd.attributes[i].format = (ct_) == NVN_CT_UINT ? MTLVertexFormatUInt4 : (ct_) == NVN_CT_INT ? MTLVertexFormatInt4 : MTLVertexFormatFloat4; vd.attributes[i].offset = 0; vd.attributes[i].bufferIndex = 30; \
                                  vd.layouts[30].stride = 32; vd.layouts[30].stepFunction = MTLVertexStepFunctionConstant; vd.layouts[30].stepRate = 0; } while (0)   // reads the zero buffer
    // Slot 30 is vertex_constants (64 bytes): zeros at offset 0, (0, 0, 0, 1.0) at 16 for an absent attribute. The step is constant, so the stride moves no read, but Metal's
    // offline compiler (metal-tt) requires offset + size <= stride: with a stride of 16 it refused every pipeline with an absent attribute, and the IPA lost its prewarm files
    for (int v = 0; v < rf->nv; v++) {
        int loc = rf->v[v].loc, a = rf->v[v].nvn;   // Metal slot loc ← NVN attribute a
        va_st ka = a < 32 ? pso_key_attr(k, a) : (va_st){0};
        MTLVertexFormat vf = a < 32 ? vfmt(ka.fmt) : MTLVertexFormatInvalid;
        // With the shadow inputs the attribute goes to the declaration of its format's class (at) and the input's other declarations read the zero buffer
        int ct = ps_vin_ct(rf, v, (a >= 32 ? 0 : pso_key_attr(k, a).fmt), on), at = ct == rf->v[v].ct ? loc : rf->v[v].sh[ct];
        if (on & VIN_SHADOW) { if (at != loc) ZERO_ATTR(loc, rf->v[v].ct); for (int q = 0; q < 3; q++) if (rf->v[v].sh[q] != 0xff && rf->v[v].sh[q] != at) ZERO_ATTR(rf->v[v].sh[q], q); }
        int st = ka.stream;
        if (ps_vconv_wanted(rf, v, k, on) && nconv < VCONV_MAX) {   // converted on the CPU at draw time (vconv_bind): the register's 32-bit values, 4 components, its own slot
            int slot = VCONV_SLOT0 + nconv++;
            vd.attributes[loc].format = rf->v[v].ct == NVN_CT_UINT ? MTLVertexFormatUInt4 : rf->v[v].ct == NVN_CT_INT ? MTLVertexFormatInt4 : MTLVertexFormatFloat4; vd.attributes[loc].offset = 0; vd.attributes[loc].bufferIndex = slot;
            vd.layouts[slot].stride = 16;
            vd.layouts[slot].stepFunction = k->stream[st].stride == 0 ? MTLVertexStepFunctionConstant : k->stream[st].divisor ? MTLVertexStepFunctionPerInstance : MTLVertexStepFunctionPerVertex;
            vd.layouts[slot].stepRate = k->stream[st].stride == 0 ? 0 : k->stream[st].divisor ? k->stream[st].divisor : 1;
            continue;
        }
        // When a >= S.nattr, k.attr[a] keeps the 0 from memset, vfmt(0) is Invalid, the same fallback branch is taken and the RED_ONCE condition of fmt being non-0 does not hold.
        if (ka.fmt && vf == MTLVertexFormatInvalid) RED_ONCE(15, "vertex attribute format %#x not mapped", ka.fmt);
        if (vf == MTLVertexFormatInvalid) {
            ZERO_ATTR(at, ct);
            // Missing attributes read (0, 0, 0, 1.0); unused shadow declarations must stay zero.
            if (!ka.fmt) vd.attributes[at].offset = 16;
            continue;
        }
        vf = vfmt_for_ct(vf, ct, ka.fmt);
        vd.attributes[at].format = vf; vd.attributes[at].offset = ka.offset; vd.attributes[at].bufferIndex = VB_SLOT(st);
        uint32_t sd = k->stream[st].stride, sz = (uint32_t)vattr_bytes(ka.fmt);
        if (!sz) sz = 4;
        NSUInteger cur = vd.layouts[VB_SLOT(st)].stride;
        if (!sd) {
            // A constant stream (stride 0): the step moves no read, so the layout's stride only has to hold every attribute of the stream,
            // as metal-tt checks offset + size <= stride (a stride of 4 refused Float3 and offset > 0, as slot 30's 16 did: ZERO_ATTR).
            NSUInteger ls = ((NSUInteger)ka.offset + sz + 3u) & ~(NSUInteger)3u;
            if (cur > ls) ls = cur;
            vd.layouts[VB_SLOT(st)].stride = ls;
        } else if (cur != MTLBufferLayoutStrideDynamic) {
            // metal-tt (applegpu-nt) rejects static-stride layouts where offset + size > stride, though NVN/Maxwell and Metal's runtime and
            // validation layer accept them (e.g. Tears of the Kingdom's RGBA16F in 6-byte vertices, Portal / BioShock 2 / Xenoblade / Persona /
            // Dark Souls / Fast Fusion / Splatoon Raiders with offset >= stride or wide formats). Dynamic stride passes metal-tt while preserving
            // exact Maxwell fetch semantics; bind_vbufs supplies S.stream[st].stride on g_vt.
            if ((uint64_t)ka.offset + sz > sd) {
                static int noted; if (!noted) { noted = 1; MLOG("vertex attribute (format %#x, %u bytes) at offset %u of a %u-byte vertex: dynamic stride (metal-tt refuses offset + size past a static stride)", ka.fmt, sz, ka.offset, sd); }
                vd.layouts[VB_SLOT(st)].stride = MTLBufferLayoutStrideDynamic;
            } else {
                vd.layouts[VB_SLOT(st)].stride = sd;
            }
        }
        vd.layouts[VB_SLOT(st)].stepFunction = sd == 0 ? MTLVertexStepFunctionConstant : k->stream[st].divisor ? MTLVertexStepFunctionPerInstance : MTLVertexStepFunctionPerVertex;
        vd.layouts[VB_SLOT(st)].stepRate = sd == 0 ? 0 : k->stream[st].divisor ? k->stream[st].divisor : 1;
    }
    #undef ZERO_ATTR
    d.vertexDescriptor = vd;
    return d;
}
// ---- Metal 4 pipelines: a base per pipeline with its colour state unspecialized, a per-game archive of the bases ----
// pso_desc stays the description of a pipeline. pso_build turns it into an MTL4RenderPipelineDescriptor whose colour attachments (format, blending, factors, operations, write mask)
// are unspecialized, builds that base once (MTL4Compiler, or takes it from the game's pipeline archive) and makes each pipeline from it by specialization: about 4 µs on an M2 Max,
// where building a pipeline whose colour state alone differs took 3-5 ms. Breath of the Wild's 4,829 recorded pipelines came from 1,818 such bases. Metal 4 pipelines name no
// depth / stencil format, so a base serves every depth / stencil attachment.
// The archive keeps the bases beside pso_user.tsv, in pso_archive/: files written by an MTL4PipelineDataSetSerializer that captures binaries only (with the descriptor capture as
// well it writes no archive and reports no error). Each serialization writes what was captured since the one before, so the folder holds one file per flush; admitted files are opened
// at start, and a base found in one is taken from it directly (MTL4Archive), not through the compiler's lookupArchives, which would capture it again into the next file. A base
// taken from an archive costs about 0.06 ms, against 10-80 ms to build one.
// DM_PSO_MTL4=0: the MTLDevice path as before (no bases, no archive). DM_PSO_ARCHIVE=off: no archive; DM_PSO_ARCHIVE=<folder>: the archive in that folder.
// On by default on both the Mac and iOS, and with it the hybrid pipelines and the pipeline prebuild. arch_admit checks address space before any archive or compiler is opened
// and falls back to the MTLDevice path when the selected archives plus the runtime reserve do not fit.
// The prebuild's bases can also come made offline, bundled with the
// app (DM_PSO_BUNDLE, pso_bundle_open). newArchiveWithURL maps a file on the Mac's internal disk (clean pages, not in the footprint) and reads one on an external drive into memory, whole and for the
// whole run (Kirby Star Allies: 1.13 GB), and it offers no choice: docs/reference/memory.md
int pso4_on(void) {
    static int v = -1;
    if (v < 0) {
        const char *e = getenv("DM_PSO_MTL4");
        v = !(e && !strcmp(e, "0"));
        if (!v) MLOG("DM_PSO_MTL4=0: render pipelines are built through the MTLDevice (no bases, no pipeline archive)");
        // Metal cannot capture pipelines made from bases ("Capturing Render pipeline specialization is not supported"), and its Metal 4 → 3 conversion for the capture layer
        // crashes on the archives: a run that Metal lets capture GPU frames builds its pipelines through the MTLDevice. Metal answers that itself: a trace document on the Mac
        // when MTL_CAPTURE_ENABLED reads as a non-zero number (1 or 2; unset, empty, 0, "true" or "YES" do not), on iOS in a build with MetalCaptureEnabled (DM_METAL_CAPTURE=1),
        // and the developer tools when Xcode started the run for capture. DM_GPU_CAPTURE alone cannot capture (gpu_capture_frame's [RED] line), and DM_CTL can set it later in
        // a run that can, so it does not decide this. Asked once: the capture manager's answer does not change during a run
        if (v) {
            MTLCaptureManager *m = [MTLCaptureManager sharedCaptureManager];
            int trace = [m supportsDestination:MTLCaptureDestinationGPUTraceDocument], tools = [m supportsDestination:MTLCaptureDestinationDeveloperTools];
            if (trace || tools) { v = 0; MLOG("render pipelines through the MTLDevice: Metal may capture GPU frames in this run (%s)", tools ? "Xcode" : TARGET_OS_IPHONE ? "MetalCaptureEnabled" : "MTL_CAPTURE_ENABLED"); }
        }
    }
    return v;
}
// g_comp4: the compiler of what the archive does not capture (specializations, and every compile without an archive folder); compiles the archive captures go through the current
// flush period's own compiler (ArchEpoch)
id<MTL4Compiler> g_comp4;
// g_arch4: the files that may hold bases with a vertex layout, g_arch4p: the files that hold none (p<seq>.mtl4a: the prebuild's, and any flush whose bases all read their vertices
// themselves). A base with a layout is looked up in g_arch4 alone: each file a lookup misses in costs about 0.06 ms, and a cold start's misses were for such bases, in the 13 prebuilt files
NSArray<id<MTL4Archive>> *g_arch4, *g_arch4p; NSString *g_arch_dir; static int g_arch_seq;
// Keep device pipeline archives out of iOS device backups (Documents/pso_archive is a large GPU- and OS-bound cache; pso_user.tsv stays backed up).
static void arch_exclude_backup(NSString *dir) {
#if !TARGET_OS_OSX
    if (!dir.length) return;
    NSURL *u = [NSURL fileURLWithPath:dir isDirectory:YES];
    NSError *e = nil;
    if (![u setResourceValue:@YES forKey:NSURLIsExcludedFromBackupKey error:&e])
        MLOG("pipeline archive: %s could not be excluded from backup: %s",
             dir.UTF8String, e.localizedDescription.UTF8String ?: "no reason given");
#else
    (void)dir;
#endif
}
static void arch_ensure_dir(NSString *dir) {
    if (!dir.length) return;
    [NSFileManager.defaultManager createDirectoryAtPath:dir withIntermediateDirectories:YES attributes:nil error:nil];
    arch_exclude_backup(dir);
}
// Compaction: every start writes a file or more (each flush captures only what is new), Breath of the Wild 5-7 per start, Ocarina of Time 13-273 in a play session. A file with
// an index (see arch_key) costs a lookup nothing, one without (written before the index) about 0.06 ms for each lookup it misses, and a start opens every file (about 15 ms each,
// in parallel) and the disk keeps them. Run files are taken by size tier (arch_tier, from the pipeline count in the name), each PSO_ARCH_COMPACT times the one below; a full
// period's file is in none. When a tier has more than PSO_ARCH_COMPACT files, the bases the prewarm takes from it and every smaller tier are captured again from the original shader
// functions (the #342 workaround, a full compile each), so the flush after the prewarm writes them into one file, or one per ARCH_PERIOD_MAX of them; once every period that may
// hold them is written, those files and their indexes are removed (open archives stay usable for the rest of the run). With every run file in it, a start after a few files of play
// captured the whole archive again. Bases the prewarm did not take (pso_user.tsv never named them) go with them and are built again when drawn. The prebuild's files (p<seq>) are
// left as they are
int g_compact_enabled;   // immutable after pso4_init; unlike g_compact_files, never cleared by the archive queue
_Atomic int g_compact_bases; _Atomic uint64_t g_compact_ns;   // render bases captured again and their time (the prepare line)
NSArray<NSString *> *g_compact_files; _Atomic int g_compacted;
unsigned char *g_compact_state;   // per run file of g_compact_files (g_arch4's order): 1 when the compaction replaces it; immutable after pso4_init
// g_compact_periods: periods that may hold recaptured bases, handed over and not written yet; g_compact_closed: the last of them is handed over (the first flush after the prewarm);
// g_compact_bad: one was not written, or a base the prewarm took from an old file was not captured again: the old files stay (arch_compact_finish); g_compact_harvests: recaptures
// queued on the harvest queue (arch_harvest) and not in a period yet: the compaction closes only once there are none, so a late one is in a compacting period and its failure keeps the
// old files (before, the flush after the prewarm closed it while some were queued: one that failed then found its old file removed, and was compiled again at the next start)
_Atomic int g_compact_periods, g_compact_closed, g_compact_bad, g_compact_harvests;
// Keep the crash-recovery guard if a compaction still fails in Metal. Markers name the OS build and capture method: a marker from the old archive-import path must not
// disable the safer original-function capture. A failed flush of this method disables compaction on this OS build until it changes; ordinary archive reads remain available.
NSString *arch_compact_marker(void) { return [g_arch_dir stringByAppendingPathComponent:@"compacting"]; }
NSString *arch_os_build(void) { char b[64] = ""; size_t n = sizeof b; sysctlbyname("kern.osversion", b, &n, NULL, 0); return [NSString stringWithFormat:@"os\t%s\n", b]; }
NSString *arch_compact_stamp(void) { return [arch_os_build() stringByAppendingString:@"capture\toriginal-functions-v1\n"]; }
// The same around Metal's first look at a trimmed copy (arch_trim_file), which it takes in the game's own process: a crash there must not come back at every start
NSString *arch_trim_marker(void) { return [g_arch_dir stringByAppendingPathComponent:@"trimming"]; }
NSString *arch_trim_stamp(void) { return [arch_os_build() stringByAppendingString:@"trim\tzero-bytes-v1\n"]; }
static int arch_mark_left(NSString *marker, NSString *stamp) {   // whether a run on this system build, by this method, did not come back
    NSString *m = [NSString stringWithContentsOfFile:marker encoding:NSUTF8StringEncoding error:nil];
    if ([m isEqualToString:stamp]) return 1;
    if (m) unlink(marker.fileSystemRepresentation);   // another system build or method: try once more
    return 0;
}
int arch_compact_allowed(void) {
    if (!arch_mark_left(arch_compact_marker(), arch_compact_stamp())) return 1;
    MLOG("[RED] pipeline archive: a compaction did not finish on this system build (issue #342): the files are left as they are"); return 0;
}
// The marker around a compacting period's write (arch_write_file): on 1 writes it, 0 removes it once the write returned. -1: the process is ending (mtl_arch_save), so a write
// it cuts short is no crash in Metal: this run's marker goes (one a crashed run left stays) and none is written again
static os_unfair_lock g_mark_lock = OS_UNFAIR_LOCK_INIT; static int g_mark_mine[2], g_mark_off;
static void arch_mark_at(int trim, int on) {
    NSString *marker = trim ? arch_trim_marker() : arch_compact_marker();
    os_unfair_lock_lock(&g_mark_lock);
    if (on > 0 && !g_mark_off) { [trim ? arch_trim_stamp() : arch_compact_stamp() writeToFile:marker atomically:YES encoding:NSUTF8StringEncoding error:nil]; g_mark_mine[trim] = 1; }
    else if (on <= 0 && g_mark_mine[trim]) { unlink(marker.fileSystemRepresentation); g_mark_mine[trim] = 0; }
    if (on < 0) g_mark_off = 1;
    os_unfair_lock_unlock(&g_mark_lock);
}
static void arch_mark(int on) { arch_mark_at(0, on); if (on < 0) arch_mark_at(1, on); }
dispatch_queue_t g_arch_q; _Atomic int g_arch_new, g_arch_new_vd, g_arch_sched;   // bases captured and not written yet, those of them with a vertex layout
// A flush period: a compiler of its own and the serializer it captures into. A compile the archive captures joins the current period (ep_enter) and leaves it when it returns; a
// flush (arch_flush) hands the compiles after it to a new period and writes the old period's serializer once every compile in it has returned (arch_write), and that serializer is
// never used again. In Metal (macOS 27.0) the write (-[_MTLBinaryArchive airntSerializeToURL:options:error:]) runs on the archive's _serializeQueue and then empties it (entries,
// AIR objects, library cache, file mapping) on its _queue, while each function a compile captures adds itself from the compile's completion: a new MTLBinaryEntry from the
// request's AIR script and the function's bitcode, mapped before newArchiverIdWithBinaryKey takes _queue, then added under _queue, before the compile reports back. A compile
// under way across a write came back with both nil and crashed there (dispatch_data_create_map on nil); eight threads compiling into one serializer written every 150 ms
// crashed 3 runs of 3, and still 6 of 6 when the write waited for the compiles under way but let new ones start; a serializer per period crashed in none of 118 runs, every
// pipeline found in the files. The flush used to hold a lock against every such compile instead, and one compile that did not return (Super Mario Odyssey's alRenderMaterialUber
// with the front end at -O2: 33.7 minutes until Metal gave up, GitHub issue #294) held the flush, and the flush every compile and draw that came after it. Now such a compile
// holds back the file of its own period and nothing else
_Atomic uint64_t g_arch_deaths;   // all unwritten periods predating a compiler-service death are untrusted, including ones already handed over
_Atomic uint64_t g_arch_discarded;   // periods discarded by arch_write_file (compiler death, unresolved plain compile, write/index failure)
// Offline packaging capture ledger (active only when g_pre_tool or g_pre_out is set; zero runtime overhead in play).
// Tracks requested capture keys, retains descriptors only until their period writes cleanly, retries lost keys in fresh
// periods after the serialization gate is released, and distinguishes permanently rejected pipelines from compiler-service loss.
@implementation ArchPkgItem @end
os_unfair_lock g_pkg_lock = OS_UNFAIR_LOCK_INIT;
NSMutableDictionary<NSNumber *, ArchPkgItem *> *g_pkg_items;
static _Atomic int g_pkg_unkeyed_lost;
int g_arch_pkg_max_retries = ARCH_PKG_MAX_RETRIES;
int g_pkg_last_requested, g_pkg_last_published, g_pkg_last_recovered, g_pkg_last_missing_lost, g_pkg_last_missing_died, g_pkg_last_rejected, g_pkg_last_rounds;
// n: pipelines captured; vd, cs, ms: those of them that are bases with a vertex layout, compute pipelines, native mesh pipelines; failed: a capture in it failed (arch_cap_failed); crashed: the compiler service died
// while it was current or under one of its captures (arch_died, arch_capture_try, arch_capture_cs); deaths: service deaths when created (arch_write_file rejects older periods); compacting: it may hold
// recaptured bases (arch_flush); keys: the index keys of what it captured (arch_key, under klock), unkeyed: it captured a pipeline with no key, so its index is not complete;
// probe: the first pipeline it captured with a key, which arch_trim_file asks the trimmed file for
@implementation ArchEpoch @end
// The archive's index. Each file of the archive gets a list of the pipelines in it beside it (<file>.keys: arch_write_file), and a start reads every list (pso4_init), so a lookup asks
// the one file that holds the pipeline and a miss asks none. Before, a lookup asked every file in turn, about 0.06 ms each one the pipeline is not in, so each flush's file made every
// later lookup dearer, and more than PSO_ARCH_COMPACT files made a start a compaction: one that compiles every base again (the #342 workaround, a full compile each; Ocarina of Time
// on an M4: 8,859 bases, 762 s before the first frame, GitHub issue #1747 and PR #1880). A pipeline's key is what its Metal 4 descriptor sets, digested (SHA-256, first 8 bytes): its
// functions by library (a digest of its bytes: lib_tag), entry name and constant values (akb_fn), the vertex layout, the colour attachments and every other field the descriptor has, so the same
// pipeline has the same key at every start, and two that Metal tells apart have two. A field the host starts setting must go in the key too, or two pipelines that differ only there
// share a key: the index names one's file for both, and the other misses there, is compiled and written again at every start. A key the index names a file for is looked up in that
// file alone: a miss there (the file's binaries no longer fit this system, a library changed under the same name) compiles it, and its new file, newer, holds it from the next start
// on. 0: no key (a function from a library with no name: the diagnostic overrides, embedded kernels), looked up in the files without a complete index
static void akb_u(arch_kb *k, uint64_t v) { CC_SHA256_Update(&k->c, &v, sizeof v); }
static void akb_s(arch_kb *k, NSString *s) { const char *u = s.UTF8String ?: ""; size_t n = strlen(u); akb_u(k, n); CC_SHA256_Update(&k->c, u, (CC_LONG)n); }
static void akb_size(arch_kb *k, MTLSize s) { akb_u(k, s.width); akb_u(k, s.height); akb_u(k, s.depth); }
static os_unfair_lock g_cv_desc_lock = OS_UNFAIR_LOCK_INIT;
static NSMutableDictionary<MTLFunctionConstantValues *, NSString *> *g_cv_desc_cache;
static NSString *cv_desc_cached(MTLFunctionConstantValues *cv) {
    if (!cv) return @"(none)";
    os_unfair_lock_lock(&g_cv_desc_lock);
    NSString *s = g_cv_desc_cache[cv];
    os_unfair_lock_unlock(&g_cv_desc_lock);
    if (s) return s;
    NSString *desc = cv.description; NSRange nl = [desc rangeOfString:@"\n"];
    s = nl.location != NSNotFound ? [desc substringFromIndex:nl.location] : @"?";
    MTLFunctionConstantValues *ck = [cv copy];
    os_unfair_lock_lock(&g_cv_desc_lock);
    if (!g_cv_desc_cache) g_cv_desc_cache = [NSMutableDictionary dictionary];
    if (g_cv_desc_cache.count >= 512) [g_cv_desc_cache removeAllObjects];
    if (ck) g_cv_desc_cache[ck] = s;
    os_unfair_lock_unlock(&g_cv_desc_lock);
    return s;
}
static void akb_fn_v(arch_kb *k, MTL4FunctionDescriptor *f, int canonical) {
    if (!f) { akb_u(k, 0); return; }
    if ([f isKindOfClass:MTL4SpecializedFunctionDescriptor.class]) {
        MTL4SpecializedFunctionDescriptor *s = (MTL4SpecializedFunctionDescriptor *)f;
        if (canonical) {
            NSDictionary<NSNumber *, NSArray *> *m = fc_lookup(s.constantValues);
            if (!m) { k->ok = 0; return; }
            akb_u(k, 3);
            NSArray<NSNumber *> *idxs = [m.allKeys sortedArrayUsingSelector:@selector(compare:)];
            akb_u(k, idxs.count);
            for (NSNumber *idx in idxs) {
                NSArray *ent = m[idx];
                if (ent.count != 2) { k->ok = 0; return; }
                NSString *ty = ent[0]; NSNumber *val = ent[1];
                akb_u(k, idx.unsignedLongLongValue);
                if ([ty isEqualToString:@"ConstantBool"]) { akb_u(k, 1); akb_u(k, val.boolValue ? 1 : 0); }
                else if ([ty isEqualToString:@"ConstantInt"]) { akb_u(k, 2); akb_u(k, (uint64_t)(int64_t)val.intValue); }
                else if ([ty isEqualToString:@"ConstantUInt"]) { akb_u(k, 3); akb_u(k, (uint64_t)val.unsignedIntValue); }
                else { k->ok = 0; return; }
            }
        } else {
            // its constant values by their values: Metal has no getter for them, and the descriptor copies the set it is given, but the set's class compares, hashes and describes them
            // by value (macOS 27.2: the same in every process and in whatever order they were set); the description lists every index and named constant with its type and value after
            // the line naming the object's address
            MTLFunctionConstantValues *cv = s.constantValues;
            akb_u(k, 2); akb_u(k, cv ? cv.hash : 0); akb_s(k, cv_desc_cached(cv));
        }
        akb_s(k, s.specializedName); akb_fn_v(k, s.functionDescriptor, canonical); return;
    }
    if ([f isKindOfClass:MTL4LibraryFunctionDescriptor.class]) {
        MTL4LibraryFunctionDescriptor *l = (MTL4LibraryFunctionDescriptor *)f;
        NSString *lib = l.library ? objc_getAssociatedObject(l.library, &g_lib_tag) : nil;
        if (!lib || !l.name) { k->ok = 0; return; }
        akb_u(k, 1); akb_s(k, lib); akb_s(k, l.name); return;
    }
    k->ok = 0;   // another kind of function descriptor: no name to give it
}
static void akb_linked(arch_kb *k, MTL4StaticLinkingDescriptor *s) { if (s.functionDescriptors.count || s.privateFunctionDescriptors.count || s.groups.count) k->ok = 0; }   // the host links none
static void akb_colors(arch_kb *k, MTL4RenderPipelineColorAttachmentDescriptorArray *ca) {
    for (NSUInteger i = 0; i < 8; i++) {
        MTL4RenderPipelineColorAttachmentDescriptor *a = ca[i];
        akb_u(k, a.pixelFormat); akb_u(k, a.writeMask); akb_u(k, (uint64_t)a.blendingState); akb_u(k, a.sourceRGBBlendFactor); akb_u(k, a.destinationRGBBlendFactor);
        akb_u(k, a.rgbBlendOperation); akb_u(k, a.sourceAlphaBlendFactor); akb_u(k, a.destinationAlphaBlendFactor); akb_u(k, a.alphaBlendOperation);
    }
}
static uint64_t arch_key_v(MTL4PipelineDescriptor *d, int canonical) {
    arch_kb k = {.ok = 1}; CC_SHA256_Init(&k.c);
    if ([d isKindOfClass:MTL4RenderPipelineDescriptor.class]) {
        MTL4RenderPipelineDescriptor *r = (MTL4RenderPipelineDescriptor *)d;
        akb_u(&k, 'R'); akb_fn_v(&k, r.vertexFunctionDescriptor, canonical); akb_fn_v(&k, r.fragmentFunctionDescriptor, canonical);
        MTLVertexDescriptor *vd = r.vertexDescriptor; akb_u(&k, vd != nil);
        for (NSUInteger i = 0; vd && i < 31; i++) {
            MTLVertexAttributeDescriptor *a = vd.attributes[i]; MTLVertexBufferLayoutDescriptor *l = vd.layouts[i];
            akb_u(&k, a.format); akb_u(&k, a.offset); akb_u(&k, a.bufferIndex); akb_u(&k, l.stride); akb_u(&k, l.stepFunction); akb_u(&k, l.stepRate);
        }
        akb_u(&k, r.rasterSampleCount); akb_u(&k, (uint64_t)r.alphaToCoverageState); akb_u(&k, (uint64_t)r.alphaToOneState); akb_u(&k, r.rasterizationEnabled);
        akb_u(&k, r.maxVertexAmplificationCount); akb_u(&k, r.inputPrimitiveTopology); akb_u(&k, r.supportVertexBinaryLinking); akb_u(&k, r.supportFragmentBinaryLinking);
        akb_u(&k, (uint64_t)r.colorAttachmentMappingState); akb_u(&k, (uint64_t)r.supportIndirectCommandBuffers); akb_colors(&k, r.colorAttachments);
        akb_linked(&k, r.vertexStaticLinkingDescriptor); akb_linked(&k, r.fragmentStaticLinkingDescriptor);
    } else if ([d isKindOfClass:MTL4MeshRenderPipelineDescriptor.class]) {
        MTL4MeshRenderPipelineDescriptor *m = (MTL4MeshRenderPipelineDescriptor *)d;
        akb_u(&k, 'M'); akb_fn_v(&k, m.objectFunctionDescriptor, canonical); akb_fn_v(&k, m.meshFunctionDescriptor, canonical); akb_fn_v(&k, m.fragmentFunctionDescriptor, canonical);
        akb_u(&k, m.maxTotalThreadsPerObjectThreadgroup); akb_u(&k, m.maxTotalThreadsPerMeshThreadgroup); akb_size(&k, m.requiredThreadsPerObjectThreadgroup); akb_size(&k, m.requiredThreadsPerMeshThreadgroup);
        akb_u(&k, m.objectThreadgroupSizeIsMultipleOfThreadExecutionWidth); akb_u(&k, m.meshThreadgroupSizeIsMultipleOfThreadExecutionWidth); akb_u(&k, m.payloadMemoryLength);
        akb_u(&k, m.maxTotalThreadgroupsPerMeshGrid); akb_u(&k, m.rasterSampleCount); akb_u(&k, (uint64_t)m.alphaToCoverageState); akb_u(&k, (uint64_t)m.alphaToOneState);
        akb_u(&k, m.rasterizationEnabled); akb_u(&k, m.maxVertexAmplificationCount); akb_u(&k, m.supportObjectBinaryLinking); akb_u(&k, m.supportMeshBinaryLinking);
        akb_u(&k, m.supportFragmentBinaryLinking); akb_u(&k, (uint64_t)m.colorAttachmentMappingState); akb_u(&k, (uint64_t)m.supportIndirectCommandBuffers); akb_colors(&k, m.colorAttachments);
        akb_linked(&k, m.objectStaticLinkingDescriptor); akb_linked(&k, m.meshStaticLinkingDescriptor); akb_linked(&k, m.fragmentStaticLinkingDescriptor);
    } else if ([d isKindOfClass:MTL4ComputePipelineDescriptor.class]) {
        MTL4ComputePipelineDescriptor *c = (MTL4ComputePipelineDescriptor *)d;
        akb_u(&k, 'C'); akb_fn_v(&k, c.computeFunctionDescriptor, canonical); akb_u(&k, c.threadGroupSizeIsMultipleOfThreadExecutionWidth); akb_u(&k, c.maxTotalThreadsPerThreadgroup);
        akb_size(&k, c.requiredThreadsPerThreadgroup); akb_u(&k, c.supportBinaryLinking); akb_u(&k, (uint64_t)c.supportIndirectCommandBuffers); akb_linked(&k, c.staticLinkingDescriptor);
    } else return 0;
    MTL4PipelineOptions *o = d.options; akb_u(&k, o ? (uint64_t)o.shaderValidation : 0); akb_u(&k, o ? (uint64_t)o.shaderReflection : 0);
    if (!k.ok) return 0;
    uint8_t h[CC_SHA256_DIGEST_LENGTH]; CC_SHA256_Final(h, &k.c);
    uint64_t v; memcpy(&v, h, sizeof v);
    return v ? v : 1;   // 0 means no key
}
uint64_t arch_key(MTL4PipelineDescriptor *d) { return arch_key_v(d, 0); }
uint64_t arch_key3(MTL4PipelineDescriptor *d) { return arch_key_v(d, 1); }
// <file>.keys: "DMPSOIX2" (host cv.hash/description) or "DMPSOIX3" (canonical sorted constant values, emitted offline by pso_offline.py for bundled pair/compute archives),
// then complete (1: every pipeline in the file has its key here) and the count (two uint32), then the keys (uint64 each). "DMPSOIX1": keys that named a
// library by its file (before lib_tag took its bytes), which no lookup computes now: such a file is reached through the index alone, so pso4_init removes it (arch_keys_old)
NSString *arch_keys_path(NSString *archive) { return [archive.stringByDeletingPathExtension stringByAppendingString:@".keys"]; }
int arch_keys_write(NSString *path, NSData *keys, int complete) {
    uint32_t head[2] = {complete != 0, (uint32_t)(keys.length / sizeof(uint64_t))};
    NSMutableData *d = [NSMutableData dataWithBytes:"DMPSOIX2" length:8]; [d appendBytes:head length:sizeof head]; if (keys) [d appendData:keys];
    return [d writeToFile:path atomically:YES];   // a temporary file renamed into place
}
NSData *arch_keys_read_ver(NSString *path, int *complete, int *ver) {   // nil: no index, or not one this code wrote
    NSData *d = [NSData dataWithContentsOfFile:path]; uint32_t head[2];
    if (d.length < 16) return nil;
    int v = !memcmp(d.bytes, "DMPSOIX2", 8) ? 2 : !memcmp(d.bytes, "DMPSOIX3", 8) ? 3 : 0;
    if (!v) return nil;
    memcpy(head, (const uint8_t *)d.bytes + 8, sizeof head);
    if (head[0] > 1 || d.length != 16 + (uint64_t)head[1] * sizeof(uint64_t)) return nil;
    if (complete) *complete = head[0] == 1;
    if (ver) *ver = v;
    return [d subdataWithRange:NSMakeRange(16, d.length - 16)];
}
NSData *arch_keys_read(NSString *path, int *complete) { return arch_keys_read_ver(path, complete, NULL); }
static int arch_keys_old(NSString *path) {   // an index of keys by library file (DMPSOIX1)
    char m[8]; int fd = open(path.fileSystemRepresentation, O_RDONLY); if (fd < 0) return 0;
    ssize_t n = read(fd, m, sizeof m); close(fd);
    return n == (ssize_t)sizeof m && !memcmp(m, "DMPSOIX1", 8);
}
// g_arch_ix: DMPSOIX2 key → the newest file whose index names it (device files and bundled prewarm files); g_arch_ix3: canonical DMPSOIX3 key → bundled pair/compute archive file.
// Both are filled before the first frame (pso4_init and, after a prepare-step prebuild, arch_adopt_prebuilt) and read only after (lock-free). g_arch_ixf: device files with a complete
// index; g_arch4 and g_arch4p hold files without a complete index. g_arch_bundle_tag / g_arch_indexed_tag identify bundled pair/compute archives and whether they carry a complete index.
nvn_hmap g_arch_ix = {.klen = sizeof(uint64_t)};
nvn_hmap g_arch_ix3 = {.klen = sizeof(uint64_t)};
static char g_arch_bundle_tag, g_arch_indexed_tag;
static int arch_is_bundle(id<MTL4Archive> a) { return a && objc_getAssociatedObject(a, &g_arch_bundle_tag) != nil; }
int arch_is_indexed(id<MTL4Archive> a) { return a && objc_getAssociatedObject(a, &g_arch_indexed_tag) != nil; }
NSArray<id<MTL4Archive>> *g_arch_ixf, *g_arch_run;
NSMutableSet<NSString *> *g_arch_opened;
_Atomic uint64_t g_arch_asks;
// Per-path archive hit breakdown across render, compute, and mesh lookups (arch_lookup_ex -> mtl_pso_line; #4007):
// comp = g_comp4+lookupArchives hits; unopen = direct MTL4Archive hits on verified archives not yet warmed (opened == 0);
// dir = other direct MTL4Archive hits (first compat probe, gone/unindexed archives, or lookupArchives fallback).
_Atomic uint64_t g_arch_hit_comp_n, g_arch_hit_comp_ns, g_arch_hit_unopen_n, g_arch_hit_unopen_ns, g_arch_hit_dir_n, g_arch_hit_dir_ns;
// The device's archive files opened at start, with how many pipelines were taken from each (arch_lookup, all threads): arch_sweep moves out those none was taken from once every
// pipeline a start can want was asked for, and lists plain run files under a quarter used in compact_low.tsv for compaction at the next open (#4216). A pipeline's key covers its
// libraries' bytes, so a chain change, a profile edit or a host change that alters a library or a descriptor leaves the old pipelines where no lookup reaches them, and before this
// nothing removed them: Ocarina of Time's archive held about 33,700 indexed pipelines against a prewarm of under 10,000 (13.9 GB). A file with some live pipelines stays whole until
// compaction drops its dead ones when it rewrites it
@implementation ArchUse @end
char g_arch_use_tag; NSArray<ArchUse *> *g_arch_use;
_Atomic int g_sweep_warm, g_sweep_pairs;   // g_sweep_warm: prewarm lists walked; g_sweep_pairs: 1 full sweep (pairs walked / no pairs), 2 plain-only (current prebuilt.tsv covers p*.mtl4a), 3 full sweep without pair walk (retiring p*.mtl4a unlinks prebuilt.tsv)
static void arch_used(id<MTL4Archive> a) { ArchUse *u = objc_getAssociatedObject(a, &g_arch_use_tag); if (u) __atomic_fetch_add(&u->hits, 1, __ATOMIC_RELAXED); }
// An archive file this host no longer uses, with its index: moved into DM_OBSOLETE's folder for this run, <DM_OBSOLETE>/<date time> <archive folder's name>/, which the NSP script's
// next successful build empties (the Mac run command sets DM_OBSOLETE to <id>_build/obsolete, so what is unused is in one folder to look at or delete), else deleted (the app: nobody
// reaches its files, and a move to another volume would be a copy). Returns 1 when it has left the archive
static int arch_retire(NSString *p) {
    static NSString *dir; static dispatch_once_t once;
    dispatch_once(&once, ^{
        const char *o = getenv("DM_OBSOLETE"); if (!o || !*o) return;
        time_t t = time(NULL); struct tm tm; localtime_r(&t, &tm); char s[32]; strftime(s, sizeof s, "%Y-%m-%d %H%M%S", &tm);
        dir = [@(o) stringByAppendingPathComponent:[NSString stringWithFormat:@"%s %@", s, g_arch_dir.lastPathComponent ?: @"pso_archive"]];
    });
    int ok = 1;
    for (NSString *f in @[p, arch_keys_path(p)]) {
        if (access(f.fileSystemRepresentation, F_OK)) continue;
        if (dir && [NSFileManager.defaultManager createDirectoryAtPath:dir withIntermediateDirectories:YES attributes:nil error:nil] &&
            !rename(f.fileSystemRepresentation, [dir stringByAppendingPathComponent:f.lastPathComponent].fileSystemRepresentation)) continue;
        if (unlink(f.fileSystemRepresentation) && errno != ENOENT) ok = 0;
    }
    return ok;
}
// Per-archive compatibility state for fast MTL4Compiler+lookupArchives queries on indexed hits (#4007):
// Direct -[MTL4Archive newRenderPipelineStateWithDescriptor:error:] routes MTL4SpecializedFunctionDescriptor through
// Metal4To3ConversionUtility::createFunction -> newSpecializedFunctionWithDescriptor -> serial XPC to MTLCompilerService
// on every cold MultiLevelFunctionCache miss (13-29 ms singles on M5 Max, 2.2 ms p50 on M4 Pro).
// Querying the plain non-serializing MTL4Compiler (g_comp4) with MTL4CompilerTaskOptions.lookupArchives = @[named]
// bypasses that Metal 4->3 bridge completely (0.06 ms p50 render, 0.02 ms p50 compute, zero XPC), but compiles on a miss.
// We therefore use it only for indexed hits (g_arch_ix) whose archive file is verified compatible with this GPU + OS build
// (state == 1): files written in this process or listed in arch_compat.tsv under the current (gpu, os) header start at 1;
// unverified files (state == 0, e.g. after an OS update) probe once via direct MTL4Archive without compiling, promoting to
// 1 on hit or -1 on miss.
// An archive's first use in lookupArchives makes the driver open the file again by its path (AGX Metal4To3ConversionUtility::convertBinaryArchives, macOS 26.6: an MTLBinaryArchive made
// under a call_once in the MTL4Archive, so the result, also nil, is kept for the archive's life), and a file no longer at that path is an exception there (nil put into an array). The
// archive itself needs no path once it is open. So before a file an open archive was made from leaves its path (arch_compact_finish, arch_sweep), arch_path_gone marks it: from there
// its pipelines come from the MTL4Archive directly, unless the driver has already opened the file (opened). path: held shared over the first such use, exclusively to mark it gone, so
// the file is never removed between the check and the driver's open; a lookup never waits for it (arch_fast_begin: the direct way serves it meanwhile)
// Archives >= 4 GiB set no_fast: Apple's Metal 3 MTLBinaryArchive used by convertBinaryArchives under lookupArchives
// opens > 4 GiB files without error but silently misses AIR_METALLIB records at file offset >= 4 GiB (macOS 27.3 / Metal 32023.928;
// #4007), causing g_comp4 to fall back to a full MTLCompilerService XPC compile, whereas direct MTL4Archive reads 64-bit offsets cleanly.
@implementation ArchCompat
- (instancetype)init { if ((self = [super init])) { pthread_rwlock_init(&path, NULL); pthread_mutex_init(&probe, NULL); } return self; }
- (void)dealloc { pthread_mutex_destroy(&probe); pthread_rwlock_destroy(&path); }
@end
char g_arch_compat_tag;
static int arch_fast_begin(ArchCompat *c) {
    if (c->no_fast) return ARCH_FAST_NO;
    if (atomic_load_explicit(&c->opened, memory_order_acquire)) return ARCH_FAST_OPENED;
    if (pthread_rwlock_tryrdlock(&c->path)) return ARCH_FAST_NO;
    if (!c->gone) return ARCH_FAST_LOCKED;
    pthread_rwlock_unlock(&c->path); return ARCH_FAST_NO;
}
static void arch_fast_end(ArchCompat *c, int how, int ok) {
    if (how != ARCH_FAST_LOCKED) return;
    if (ok) atomic_store_explicit(&c->opened, 1, memory_order_release);
    pthread_rwlock_unlock(&c->path);
}
void arch_path_gone(id<MTL4Archive> a) {   // call before the file of an archive that lookups can still reach is removed or moved
    ArchCompat *c = a ? objc_getAssociatedObject(a, &g_arch_compat_tag) : nil; if (!c) return;   // none: never used in lookupArchives
    pthread_rwlock_wrlock(&c->path); c->gone = 1; pthread_rwlock_unlock(&c->path);
}
static os_unfair_lock g_arch_compat_lock = OS_UNFAIR_LOCK_INIT;
static pthread_mutex_t g_arch_compat_io_lock = PTHREAD_MUTEX_INITIALIZER;
static NSString *g_arch_compat_dir;
static NSMutableSet<NSString *> *g_arch_compat_set;
static int g_arch_compat_dirty;
static NSString *arch_compat_head(void) { return [NSString stringWithFormat:@"gpu\t%@\n%@", g_dev.architecture.name ?: @"", arch_os_build()]; }
NSString *arch_compat_path(void) { return g_arch_dir ? [g_arch_dir stringByAppendingPathComponent:@"arch_compat.tsv"] : nil; }
void arch_compat_load(void) {
    os_unfair_lock_lock(&g_arch_compat_lock);
    g_arch_compat_dir = g_arch_dir;
    g_arch_compat_set = [NSMutableSet set];
    g_arch_compat_dirty = 0;
    NSString *p = arch_compat_path();
    NSString *txt = p ? [NSString stringWithContentsOfFile:p encoding:NSUTF8StringEncoding error:nil] : nil;
    NSString *head = arch_compat_head();
    if (txt && [txt hasPrefix:head]) {
        for (NSString *line in [[txt substringFromIndex:head.length] componentsSeparatedByString:@"\n"])
            if (line.length) [g_arch_compat_set addObject:line];
    }
    os_unfair_lock_unlock(&g_arch_compat_lock);
}
static void arch_compat_note(NSString *name, uint64_t size) {
    if (!g_arch_dir || !name) return;
    NSString *k = [NSString stringWithFormat:@"%@\t%llu", name, (unsigned long long)size];
    os_unfair_lock_lock(&g_arch_compat_lock);
    if (![g_arch_compat_dir isEqualToString:g_arch_dir]) { g_arch_compat_dir = g_arch_dir; g_arch_compat_set = [NSMutableSet set]; g_arch_compat_dirty = 0; }
    if (![g_arch_compat_set containsObject:k]) { [g_arch_compat_set addObject:k]; g_arch_compat_dirty = 1; }
    os_unfair_lock_unlock(&g_arch_compat_lock);
}
void arch_compat_attach(id<MTL4Archive> a, NSString *name, uint64_t size, int trusted) {
    if (!a) return;
    NSString *k = name ? [NSString stringWithFormat:@"%@\t%llu", name, (unsigned long long)size] : nil;
    int ok = trusted != 0;
    os_unfair_lock_lock(&g_arch_compat_lock);
    if (g_arch_dir && ![g_arch_compat_dir isEqualToString:g_arch_dir]) { g_arch_compat_dir = g_arch_dir; g_arch_compat_set = [NSMutableSet set]; g_arch_compat_dirty = 0; }
    if (k) {
        if (ok) { if (g_arch_dir && ![g_arch_compat_set containsObject:k]) { [g_arch_compat_set addObject:k]; g_arch_compat_dirty = 1; } }
        else ok = [g_arch_compat_set containsObject:k];
    }
    os_unfair_lock_unlock(&g_arch_compat_lock);
    ArchCompat *c = [ArchCompat new]; c->key = k; c->no_fast = size >= (1ULL << ARCH_FAST_MAX_BYTES_SHIFT);
    atomic_store_explicit(&c->state, ok ? 1 : 0, memory_order_release);
    objc_setAssociatedObject(a, &g_arch_compat_tag, c, OBJC_ASSOCIATION_RETAIN_NONATOMIC);
}
static void arch_compat_mark_ok(ArchCompat *c) {
    if (!c || atomic_exchange_explicit(&c->state, 1, memory_order_acq_rel) == 1 || !c->key || !g_arch_dir) return;
    os_unfair_lock_lock(&g_arch_compat_lock);
    if ([g_arch_compat_dir isEqualToString:g_arch_dir] && ![g_arch_compat_set containsObject:c->key]) {
        [g_arch_compat_set addObject:c->key]; g_arch_compat_dirty = 1;
    }
    os_unfair_lock_unlock(&g_arch_compat_lock);
}
static void arch_compat_save(void) {
    if (!g_arch_dir) return;
    pthread_mutex_lock(&g_arch_compat_io_lock);
    NSArray<NSString *> *keys = nil; NSString *dir = nil;
    os_unfair_lock_lock(&g_arch_compat_lock);
    if (g_arch_compat_dirty && [g_arch_compat_dir isEqualToString:g_arch_dir]) {
        keys = [g_arch_compat_set.allObjects sortedArrayUsingSelector:@selector(compare:)];
        dir = g_arch_compat_dir;
        g_arch_compat_dirty = 0;
    }
    os_unfair_lock_unlock(&g_arch_compat_lock);
    if (dir) {
        arch_ensure_dir(dir);
        NSString *body = keys.count ? [[keys componentsJoinedByString:@"\n"] stringByAppendingString:@"\n"] : @"";
        NSString *dst = [dir stringByAppendingPathComponent:@"arch_compat.tsv"];
        NSString *tmp = [dst stringByAppendingString:@".tmp"];
        if ([[arch_compat_head() stringByAppendingString:body] writeToFile:tmp atomically:NO encoding:NSUTF8StringEncoding error:nil])
            rename(tmp.fileSystemRepresentation, dst.fileSystemRepresentation);
    }
    pthread_mutex_unlock(&g_arch_compat_io_lock);
}
// Direct -[MTL4Archive new*PipelineStateWithDescriptor:error:] routes function descriptors through
// AGX::Metal4To3ConversionUtility::createFunction -> -[_MTLLibrary newFunctionWithDescriptor:destinationArchive:error:],
// which hits MTLCompilerService over XPC on cold MultiLevelFunctionCache misses. When MTLCompilerService dies
// concurrently (or a function fails to resolve), createFunction returns nil and Metal aborts the process
// ("computeFunction must not be nil." / "vertexFunction must not be nil." / "meshFunction must not be nil.").
// Pre-resolving each descriptor through our null-checked, serialization-gated dev_fn() warms MultiLevelFunctionCache
// so the archive lookup hits in-process without XPC, reports arch_died() on service death, and returns 0 instead
// of letting Metal abort (#4093).
int err_compiler_died(NSError *e);
static int arch_prep_fn(MTL4FunctionDescriptor *fd, int required, id<MTLFunction> __strong *keep) {
    if (!fd) return !required;
    if ([fd isKindOfClass:MTL4SpecializedFunctionDescriptor.class]) {
        MTL4SpecializedFunctionDescriptor *sd = (MTL4SpecializedFunctionDescriptor *)fd;
        MTL4FunctionDescriptor *inner = sd.functionDescriptor;
        if (![inner isKindOfClass:MTL4LibraryFunctionDescriptor.class]) return 0;
        MTL4LibraryFunctionDescriptor *ld = (MTL4LibraryFunctionDescriptor *)inner;
        if (!ld.library || !ld.name) return 0;
        MTLFunctionConstantValues *cv = sd.constantValues ?: [MTLFunctionConstantValues new];
        NSError *e = nil;
        id<MTLFunction> f = dev_fn(ld.library, ld.name, cv, &e);
        if (!f && err_compiler_died(e)) { e = nil; f = dev_fn(ld.library, ld.name, cv, &e); }
        if (!f) return 0;
        if (keep) *keep = f;
        return 1;
    }
    if ([fd isKindOfClass:MTL4LibraryFunctionDescriptor.class]) {
        MTL4LibraryFunctionDescriptor *ld = (MTL4LibraryFunctionDescriptor *)fd;
        if (!ld.library || !ld.name) return 0;
        id<MTLFunction> f = [ld.library newFunctionWithName:ld.name];
        if (!f) return 0;
        if (keep) *keep = f;
        return 1;
    }
    return 1;
}
int arch_prep_desc(MTL4PipelineDescriptor *d, id<MTLFunction> __strong keep[3]) {
    if ([d isKindOfClass:MTL4ComputePipelineDescriptor.class])
        return arch_prep_fn(((MTL4ComputePipelineDescriptor *)d).computeFunctionDescriptor, 1, &keep[0]);
    if ([d isKindOfClass:MTL4RenderPipelineDescriptor.class]) {
        MTL4RenderPipelineDescriptor *r = (MTL4RenderPipelineDescriptor *)d;
        return arch_prep_fn(r.vertexFunctionDescriptor, 1, &keep[0]) &&
               arch_prep_fn(r.fragmentFunctionDescriptor, 0, &keep[1]);
    }
    if ([d isKindOfClass:MTL4MeshRenderPipelineDescriptor.class]) {
        MTL4MeshRenderPipelineDescriptor *m = (MTL4MeshRenderPipelineDescriptor *)d;
        return arch_prep_fn(m.objectFunctionDescriptor, 0, &keep[0]) &&
               arch_prep_fn(m.meshFunctionDescriptor, 1, &keep[1]) &&
               arch_prep_fn(m.fragmentFunctionDescriptor, 0, &keep[2]);
    }
    return 1;
}
// Stage kinds present in an archive's Mach-O __TEXT sections (nvn_arch_file.m). Attached to archives opened via arch_open() so compute-only
// bundles (single-stage / Unreal titles with zero prebuild render pairs, or compute-only parts of multi-part bundles) stay out of g_arch4p
// and skip guaranteed-miss direct-archive lookups + dev_fn XPC specialization (#4093). Zero (untagged or unrecognized sections) fails safe to both.
static char g_arch_kinds_tag;
int arch_has_kind(id<MTL4Archive> a, uint8_t want) {
    NSNumber *n = a ? objc_getAssociatedObject(a, &g_arch_kinds_tag) : nil;
    uint8_t k = n ? (uint8_t)n.unsignedCharValue : 0;
    return !k || (k & want) != 0;
}
static id<MTL4Archive> arch_index_find_ex(MTL4PipelineDescriptor *d, uint64_t *k2_out, uint64_t *k3_out) {
    uint64_t k = g_arch_ix.n ? arch_key(d) : 0;
    if (k2_out) *k2_out = k;
    if (k3_out) *k3_out = 0;
    if (k) {
        id<MTL4Archive> a = (__bridge id<MTL4Archive>)nvn_hm_get(&g_arch_ix, &k);
        if (a) {
            ArchCompat *c = objc_getAssociatedObject(a, &g_arch_compat_tag);
            if (!c || atomic_load_explicit(&c->state, memory_order_acquire) >= 0) return a;
        }
    }
    if (g_arch_ix3.n) {
        uint64_t k3 = arch_key3(d);
        if (k3_out) *k3_out = k3;
        if (k3) {
            id<MTL4Archive> a = (__bridge id<MTL4Archive>)nvn_hm_get(&g_arch_ix3, &k3);
            if (a) {
                ArchCompat *c = objc_getAssociatedObject(a, &g_arch_compat_tag);
                if (!c || atomic_load_explicit(&c->state, memory_order_acquire) >= 0) return a;
            }
        }
    }
    return nil;
}
id<MTL4Archive> arch_index_find(MTL4PipelineDescriptor *d, uint64_t *key_out) {
    uint64_t k2 = 0, k3 = 0;
    id<MTL4Archive> a = arch_index_find_ex(d, &k2, &k3);
    if (key_out) *key_out = k2 ? k2 : k3;
    return a;
}
// A pipeline from the archive: the file the index names for its key alone (g_arch_ix, then g_arch_ix3 for indexed bundled pair/compute archives), else each file without a complete
// index (the unindexed bundle first among the p files, which plain skips: a base with a vertex layout and a compute pipeline are never in one). *from_run: it came from a run file
// this compaction takes, so the compacting prewarm captures it again. *from_bundle: it came from a bundled pair/compute archive.
int arch_compact_takes(id<MTL4Archive> a);
void arch_warm_kick(id<MTL4Archive> a, ArchCompat *c, int hi);
static id arch_lookup_ex(MTL4PipelineDescriptor *d, int plain, int *from_run, int *from_bundle) {
    if (from_run) *from_run = 0;
    if (from_bundle) *from_bundle = 0;
    int compute = [d isKindOfClass:MTL4ComputePipelineDescriptor.class];
    __block int prepped = -1;
    id<MTLFunction> keep[3] = {nil, nil, nil};
    id<MTLFunction> __strong *kp = keep;
    id (^ask)(id<MTL4Archive>) = ^id(id<MTL4Archive> a) {
        if (prepped < 0) prepped = arch_prep_desc(d, kp);
        if (!prepped) return nil;
        atomic_fetch_add_explicit(&g_arch_asks, 1, memory_order_relaxed);
        id ps = compute ? (id)[a newComputePipelineStateWithDescriptor:(MTL4ComputePipelineDescriptor *)d error:nil] : (id)[a newRenderPipelineStateWithDescriptor:d error:nil];
        if (ps) arch_used(a);
        return ps;
    };
    id (^ask_comp)(id<MTL4Archive>) = ^id(id<MTL4Archive> a) {
        if (!g_comp4) return nil;
        MTL4CompilerTaskOptions *opts = [MTL4CompilerTaskOptions new];
        opts.lookupArchives = @[a];
        NSError *e = nil;
        id ps = compute ? (id)[g_comp4 newComputePipelineStateWithDescriptor:(MTL4ComputePipelineDescriptor *)d compilerTaskOptions:opts error:&e]
                        : (id)[g_comp4 newRenderPipelineStateWithDescriptor:d compilerTaskOptions:opts error:&e];
        if (ps) { atomic_fetch_add_explicit(&g_arch_asks, 1, memory_order_relaxed); arch_used(a); } else arch_died(e);
        return ps;
    };
    id<MTL4Archive> named = arch_index_find(d, NULL);
    if (named) {
        ArchCompat *c = objc_getAssociatedObject(named, &g_arch_compat_tag);
        int st = c ? atomic_load_explicit(&c->state, memory_order_acquire) : 0;
        if (st < 0) return nil;
        int fast = ARCH_FAST_NO, unopened = 0;
        if (st == 1 && g_comp4 && !c->no_fast) {
            // An archive's first lookupArchives call runs AGX::Metal4To3ConversionUtility::convertBinaryArchives
            // (~0.3-0.6 ms/MB; 3.4-3.7 s on Ocarina's 4.4 GB bundled archive even on internal SSD; #4007).
            // Never stall any runtime lookup thread (submit thread or background pso_bg_look / hybrid worker holding
            // PbaseBuild) on that one-time conversion: kick warmup on a background queue and serve directly via
            // MTL4Archive until opened == 1. Offline g_pre_tool disables arch_warm_kick and uses lookupArchives directly.
            if (!g_pre_tool && !atomic_load_explicit(&c->opened, memory_order_acquire)) {
                unopened = 1;
                arch_warm_kick(named, c, 1);
            } else {
                fast = arch_fast_begin(c);
            }
        }
        id ps = nil;
        if (fast != ARCH_FAST_NO) {
            uint64_t t0 = bp_now();
            ps = ask_comp(named);
            uint64_t dt = bp_now() - t0;
            arch_fast_end(c, fast, ps != nil);
            if (ps) {
                atomic_fetch_add_explicit(&g_arch_hit_comp_n, 1, memory_order_relaxed);
                atomic_fetch_add_explicit(&g_arch_hit_comp_ns, dt, memory_order_relaxed);
            }
        }
        if (!ps) {
            uint64_t t0 = bp_now();
            ps = ask(named);
            uint64_t dt = bp_now() - t0;
            if (ps) {
                atomic_fetch_add_explicit(unopened ? &g_arch_hit_unopen_n : &g_arch_hit_dir_n, 1, memory_order_relaxed);
                atomic_fetch_add_explicit(unopened ? &g_arch_hit_unopen_ns : &g_arch_hit_dir_ns, dt, memory_order_relaxed);
            }
        }
        if (c) {
            if (ps) { if (st == 0) arch_compat_mark_ok(c); }
            else if (st == 0 && prepped > 0) { int z = 0; atomic_compare_exchange_strong_explicit(&c->state, &z, -1, memory_order_acq_rel, memory_order_acquire); }
        }
        if (ps) {
            if (from_run) *from_run = arch_compact_takes(named);
            if (from_bundle) *from_bundle = arch_is_bundle(named);
        }
        return ps;
    }
    uint8_t want_kind = compute ? ARCH_KIND_COMPUTE : ARCH_KIND_RENDER;
    if (!plain) for (id<MTL4Archive> a in g_arch4p) {
        if (!arch_has_kind(a, want_kind)) continue;
        uint64_t t0 = bp_now(); id ps = ask(a);
        if (ps) {
            atomic_fetch_add_explicit(&g_arch_hit_dir_n, 1, memory_order_relaxed);
            atomic_fetch_add_explicit(&g_arch_hit_dir_ns, bp_now() - t0, memory_order_relaxed);
            if (from_bundle) *from_bundle = arch_is_bundle(a);
            return ps;
        }
    }
    for (id<MTL4Archive> a in g_arch4) {
        if (!arch_has_kind(a, want_kind)) continue;
        uint64_t t0 = bp_now(); id ps = ask(a);
        if (ps) {
            atomic_fetch_add_explicit(&g_arch_hit_dir_n, 1, memory_order_relaxed);
            atomic_fetch_add_explicit(&g_arch_hit_dir_ns, bp_now() - t0, memory_order_relaxed);
            if (from_run) *from_run = arch_compact_takes(a);
            return ps;
        }
    }
    return nil;
}
id arch_lookup(MTL4PipelineDescriptor *d, int plain, int *from_run) { return arch_lookup_ex(d, plain, from_run, NULL); }
// Optional dm_sparse_off (DMSH_SPARSE_OFF_FC = 219) fallback for Apple LLVM AGX RegisterCoalescer crashes (GitHub issue #4112):
// dm_sparse_off = true is a pure dead-code-elimination optimization; dm_sparse_off = false is semantically identical on non-sparse draws.
int fd_sparse_off_true(MTL4FunctionDescriptor *fd) {
    if (![fd isKindOfClass:MTL4SpecializedFunctionDescriptor.class]) return 0;
    NSDictionary<NSNumber *, NSArray *> *m = fc_lookup(((MTL4SpecializedFunctionDescriptor *)fd).constantValues);
    NSArray *ent = m[@(DMSH_SPARSE_OFF_FC)];
    return ent.count == 2 && [ent[0] isEqualToString:@"ConstantBool"] && [ent[1] boolValue];
}
static MTL4FunctionDescriptor *fd_sparse_off_false(MTL4FunctionDescriptor *fd) {
    if (!fd_sparse_off_true(fd)) return fd;
    MTL4SpecializedFunctionDescriptor *sd = (MTL4SpecializedFunctionDescriptor *)fd;
    MTLFunctionConstantValues *cv = [sd.constantValues copy];
    if (!cv) return fd;
    NSDictionary *orig = fc_lookup(sd.constantValues);
    if (orig.count) objc_setAssociatedObject(cv, &g_fc_key, [orig mutableCopy], OBJC_ASSOCIATION_RETAIN_NONATOMIC);
    fc_set_bool(cv, DMSH_SPARSE_OFF_FC, NO);
    return fn4_spec_desc((MTL4LibraryFunctionDescriptor *)sd.functionDescriptor, cv);
}
MTL4PipelineDescriptor *mtl4_desc_sparse_off_false(MTL4PipelineDescriptor *d) {
    if ([d isKindOfClass:MTL4RenderPipelineDescriptor.class]) {
        MTL4RenderPipelineDescriptor *r = (MTL4RenderPipelineDescriptor *)d;
        if (!fd_sparse_off_true(r.vertexFunctionDescriptor) && !fd_sparse_off_true(r.fragmentFunctionDescriptor)) return nil;
        MTL4RenderPipelineDescriptor *c = [r copy];
        c.vertexFunctionDescriptor = fd_sparse_off_false(r.vertexFunctionDescriptor);
        c.fragmentFunctionDescriptor = fd_sparse_off_false(r.fragmentFunctionDescriptor);
        return c;
    }
    if ([d isKindOfClass:MTL4MeshRenderPipelineDescriptor.class]) {
        MTL4MeshRenderPipelineDescriptor *m = (MTL4MeshRenderPipelineDescriptor *)d;
        if (!fd_sparse_off_true(m.objectFunctionDescriptor) && !fd_sparse_off_true(m.meshFunctionDescriptor) && !fd_sparse_off_true(m.fragmentFunctionDescriptor)) return nil;
        MTL4MeshRenderPipelineDescriptor *c = [m copy];
        c.objectFunctionDescriptor = fd_sparse_off_false(m.objectFunctionDescriptor);
        c.meshFunctionDescriptor = fd_sparse_off_false(m.meshFunctionDescriptor);
        c.fragmentFunctionDescriptor = fd_sparse_off_false(m.fragmentFunctionDescriptor);
        return c;
    }
    if ([d isKindOfClass:MTL4ComputePipelineDescriptor.class]) {
        MTL4ComputePipelineDescriptor *cp = (MTL4ComputePipelineDescriptor *)d;
        if (!fd_sparse_off_true(cp.computeFunctionDescriptor)) return nil;
        MTL4ComputePipelineDescriptor *c = [cp copy];
        c.computeFunctionDescriptor = fd_sparse_off_false(cp.computeFunctionDescriptor);
        return c;
    }
    return nil;
}
// Archive lookup that falls back to dm_sparse_off = false on miss (zero cost on dm_sparse_off = true hits or shaders without dm_sparse_off).
id arch_lookup_sparse_ex(MTL4PipelineDescriptor *d, int plain, int *from_run, int *from_bundle, MTL4PipelineDescriptor **fb_used) {
    if (fb_used) *fb_used = nil;
    id ps = arch_lookup_ex(d, plain, from_run, from_bundle);
    if (ps) return ps;
    MTL4PipelineDescriptor *fb = mtl4_desc_sparse_off_false(d);
    if (!fb) return nil;
    ps = arch_lookup_ex(fb, plain, from_run, from_bundle);
    if (ps && fb_used) *fb_used = fb;
    return ps;
}
ArchEpoch *g_ep; os_unfair_lock g_ep_lock = OS_UNFAIR_LOCK_INIT;   // the current period
static _Atomic uint64_t g_ep_t0;   // when the current period began (bp_now): a prewarm's timer flush hands it over once it is old enough (arch_warm_flush_due)
_Atomic int g_arch_cap;   // Published once the archive is ready for saves from another thread
dispatch_group_t g_arch_pending;   // periods handed over and not written yet
_Atomic uint64_t g_pb_built, g_pb_archived, g_pb_reused, g_pb_spec, g_pb_legacy, g_pb_base_ns;
// Time by kind, all threads (the 'pipelines up to frame' line): archive lookups that found the base / found none, specializations, base compiles; predictions (submit thread)
_Atomic uint64_t g_pt_hit_n, g_pt_hit_ns, g_pt_miss_n, g_pt_miss_ns, g_pt_spec_ns, g_pt_comp_ns, g_pt_pred_n, g_pt_pred_ns, g_pp_done_n;   // bases compiled / taken from the archive / reused, specializations, MTLDevice builds
nvn_hmap g_pbase = {.klen = sizeof(pbase_key)};
nvn_hmap g_pbase_arch = {.klen = sizeof(pbase_key)};   // archive-backed bases currently in g_pbase (evictable on rotation or startup trim)
nvn_hmap g_pbase_warm = {.klen = sizeof(pbase_key)};   // previous generation's archive-backed bases (promoted on hit, retired on next rotation)
nvn_hmap g_pbase_trimmed = {.klen = sizeof(pbase_key)};   // archived bases released by rotation or pbase_trim_archived (known archived: prediction does not speculatively re-hydrate them)
_Atomic uint32_t g_pbase_arch_n;   // lock-free mirror of g_pbase_arch.n for pso_cache_tick()
// Bases the archives do not have. After the prepare step nothing adds to the open archives in a run (arch_adopt_prebuilt clears this map before the first frame when it opens
// newly prebuilt files), so a miss holds for the rest of the process: a later call for the base skips the search
// (a compile 0 one returns nil, a compiling one goes straight to the compiler), and g_pbase, looked at first, takes the base once it is built. Without it every draw of a pipeline
// whose build the full table refused (pso_pend_demand) searched every archive again while it drew with its stand-in: Ocarina of Time's castle town, 9,208 searches / 30.5 s in
// 300 frames, CPU translation 114 ms a frame (PR #1825)
nvn_hmap g_pbase_miss = {.klen = sizeof(pbase_key)};
// Only callers for the same base wait on this group; unrelated bases compile in parallel.
// compiled: its owner asked the compiler (a compile 0 owner only looks in the archive, and a waiter that needs the base builds it itself when that found none).
// looked: left once the owner has looked in the archives (or skipped them for a base known missing), found: the base that found, set before; a compile 0 waiter waits on it
@implementation PbaseBuild @end
nvn_hmap g_pbase_pending = {.klen = sizeof(pbase_key)};
os_unfair_lock g_pbase_lock = OS_UNFAIR_LOCK_INIT;
NSString *pso_user_path(void);
// The pipeline archive made offline (dm/gfx/tools/pso_offline.py, metal-tt) and bundled with the app: DM_PSO_BUNDLE=<folder> (the iOS app sets it to its pso/ folder when it has one;
// off: not used) holds <GPU architecture>.mtl4a per architecture it was built for and prebuilt.tsv, what it covers (pso_prebuild). The file named after this device's architecture is
// opened read only and looked up first among the files of bases without a vertex layout; it is never written or compacted. The device's own archive (pso_archive/) so takes only
// what it lacks: a draw, the prewarm and the prebuild compile a base, and the serializer captures it, only after the bundle missed (it holds no base with a vertex layout). A system
// that cannot open it (one older than the archive's minimum, or an OS update that changed the GPU compiler) or a GPU it was not built for gets an info line, and the device builds
// the bases itself as before (the on-device prebuild is the fallback)
// g_arch_bundles: every file of that archive — either the single <gpu>.mtl4a, or its uniformly numbered parts (<gpu>-part-01-of-<MM>.mtl4a ... -part-<MM>-of-<MM>.mtl4a, ArchPlan),
// looked up in that order.
// g_arch_bundle_whole: 0 when a part the names call for is missing, an unexpected file sits beside them, or a part did not open: the probe (pso_bundle_covers) cannot see that, as its
// samples may all fall in the other files
NSArray<id<MTL4Archive>> *g_arch_bundles; NSString *g_bundle_dir; int g_arch_bundle_whole = 1;
// The prewarm lists' pipelines (the R rows' bases with a vertex layout, and the mesh pipelines, which the archive above does not hold), made offline by the host itself (the prebuild
// tool's bundle form, mtl_pso_prebuild_tool with DM_PSO_PREBUILD_OUT, the NSP script's --prebake) and bundled beside it as <GPU architecture>-prewarm-<NN>.mtl4a: Metal's serializer
// store fills past about 2,000 captures (MDB_MAP_FULL, ARCH_PERIOD_MAX), so the tool writes one file per flush period, as a run does, with the index beside it (<file>.keys,
// arch_write_file). They are opened with the bundle, before the device's files: their index goes into g_arch_ix first, so a lookup asks the one file that holds the base, and a file
// with no usable index is searched first among the files of bases with a vertex layout (g_arch4). With them a first start's prepare step finds its R rows' bases and compiles none
// (Ocarina of Time, 40,000 lines: 6,400 bases, 450-475 s without, seconds with).
// g_pre_tool: the prebuild tool is running (nothing retained, no specialization, and the bundle's prewarm files, its own earlier output, are not opened); g_pre_export: DM_PSO_PREBUILD=export
// (cross-GPU descriptor export; keep raw manifest sample counts instead of clamping to this Mac's GPU); g_pre_out: the bundle form's
// output folder (each flush period is also written as a pipelines script); g_prewarm_files: the prewarm files opened
int g_pre_tool, g_pre_export; NSString *g_pre_out; static _Atomic int g_pre_warm_failed;
NSUInteger g_prewarm_files; NSMutableArray<id<MTL4Archive>> *g_prewarm_open;   // g_prewarm_open: the prewarm files, which g_arch_ix names without owning them
int arch_file_check(NSString *path, arch_reads *rd) { return arch_file_size(path, rd) != 0; }
int arch_file_ok(NSString *path) { return arch_file_check(path, NULL); }
// Opens an archive file once arch_file_ok has passed it; nil with *err (or nil when the file is no archive). Metal's open (MTL4ArchiveImpl::loadFromURL, macOS 27) makes a library of
// every Metal library in the file and hashes all of it (SHA-256), on the calling thread: it reads the whole __AIR_DATA segment and __metallib section of every GPU image (the GPU
// code it leaves until a pipeline is taken). From a mapping not read yet, that is one 16 KB page fault after another: Ocarina of Time's bundled archive (4.4 GB, 2.9 GB of
// libraries) took 12.5 s on an M4 Max with the file not in memory, 1.5 s with it. So those ranges are asked for first, 8 MB at a time on every core, and Metal finds them in
// memory: 1.6 s. Each piece is mapped on its own, given MADV_WILLNEED and unmapped: the kernel reads it into the file cache, which Metal's mapping shares, with no buffer of ours
// and no copy when the pages are already in memory. The first version read the pieces into 8 MB heap buffers (the 1.6 s): as fast on an M6, but malloc kept the freed buffers,
// +99 MB of footprint on its 12 cores. Only a piece at a time is mapped,
// as Metal maps the whole file too (a second whole mapping of a 4.4 GB file does not fit an iPhone's address space). If the system ignores the advice, Metal reads as before.
// The device's own files are opened in parallel (pso4_init) and each is read ahead the same way
id<MTL4Archive> arch_open(NSString *path, NSError **err) {
    arch_reads rd = {0};
    if (!arch_file_check(path, &rd)) return nil;
    // Match arch_admit's OS check so unbudgeted OS-incompatible archives never reach Metal or waste readahead I/O (and device files are still retired by pso4_init_once).
    if (rd.os_bad) { if (err) *err = arch_os_error(&rd); return nil; }
    int fd = open(path.fileSystemRepresentation, O_RDONLY);
    if (fd >= 0) {
        enum { CH = 8 << 20 }; size_t first[65] = {0}, *fp = first; const arch_reads *r = &rd;   // first[i]: the first 8 MB piece of range i
        for (int i = 0; i < rd.n; i++) first[i + 1] = first[i] + (rd.len[i] + CH - 1) / CH;
        dispatch_apply(first[rd.n], dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^(size_t k) {
            int i = 0; while (k >= fp[i + 1]) i++;
            uint64_t at = r->off[i] + (uint64_t)(k - fp[i]) * CH, len = MIN((uint64_t)CH, r->len[i] - (uint64_t)(k - fp[i]) * CH);
            uint64_t pg = (uint64_t)getpagesize(), a0 = at / pg * pg; size_t ml = (size_t)(len + (at - a0));   // a mapping starts on a page
            void *w = mmap(NULL, ml, PROT_READ, MAP_SHARED, fd, (off_t)a0);
            if (w != MAP_FAILED) { (void)madvise(w, ml, MADV_WILLNEED); munmap(w, ml); }
        });
        close(fd);
    }
    id<MTL4Archive> a = [g_dev newArchiveWithURL:[NSURL fileURLWithPath:path] error:err];
    if (a && rd.kinds) objc_setAssociatedObject(a, &g_arch_kinds_tag, @(rd.kinds), OBJC_ASSOCIATION_RETAIN_NONATOMIC);
    return a;
}
// Snapshot every source before admission and use that same set for the opens, including the parallel device opens. Files another run publishes later wait until next start.
// parts: the bundled archive's parts, <gpu>-part-01-of-<MM>.mtl4a ... -part-<MM>-of-<MM>.mtl4a (pso_offline.py PART_OBJECT_BYTES / PART_BYTES: metal-pack's 32-bit AIR_OBJECT /
// section_64 offsets wrap at 4 GiB on large merges such as Metroid Prime 4 Beyond's 130,000 bases, 16.7 GB), in part order
@implementation ArchPlan @end
ArchPlan *arch_plan(NSString *device) {
    ArchPlan *p = [ArchPlan new];
    const char *e = getenv("DM_PSO_BUNDLE");
    if (e && *e && strcmp(e, "off")) {
        p->dir = @(e); p->gpu = [(id)g_dev respondsToSelector:@selector(architecture)] ? g_dev.architecture.name : nil;
        if (p->gpu) {
            NSArray<NSString *> *names = [NSFileManager.defaultManager contentsOfDirectoryAtPath:p->dir error:nil];
            NSString *bname = [p->gpu stringByAppendingPathExtension:@"mtl4a"];
            p->bundle = bname ? [p->dir stringByAppendingPathComponent:bname] : nil;
            p->parts = [[names filteredArrayUsingPredicate:[NSPredicate predicateWithFormat:@"self BEGINSWITH %@ AND self ENDSWITH '.mtl4a'", [p->gpu stringByAppendingString:@"-part-"]]]
                sortedArrayUsingComparator:^NSComparisonResult(NSString *a, NSString *b) { return [a compare:b options:NSNumericSearch]; }];
            if (!g_pre_tool) p->prewarm = [[names filteredArrayUsingPredicate:[NSPredicate predicateWithFormat:@"self BEGINSWITH %@ AND self ENDSWITH '.mtl4a'", [p->gpu stringByAppendingString:@"-prewarm-"]]]
                sortedArrayUsingSelector:@selector(compare:)];
        }
    }
    if (device) p->run = [[[NSFileManager.defaultManager contentsOfDirectoryAtPath:device error:nil]
        filteredArrayUsingPredicate:[NSPredicate predicateWithFormat:@"self ENDSWITH '.mtl4a'"]] sortedArrayUsingComparator:^NSComparisonResult(NSString *x, NSString *y) {
        int a = [x substringFromIndex:[x hasPrefix:@"p"]].intValue, b = [y substringFromIndex:[y hasPrefix:@"p"]].intValue;
        return a > b ? NSOrderedAscending : a < b ? NSOrderedDescending : NSOrderedSame;   // newest first, including prebuild files
    }];
    return p;
}
static int arch_admit(ArchPlan *plan, NSString *device) {
    NSMutableArray<NSString *> *paths = [NSMutableArray array];
    if (plan->bundle) [paths addObject:plan->bundle];
    for (NSString *n in plan->parts) [paths addObject:[plan->dir stringByAppendingPathComponent:n]];
    for (NSString *n in plan->prewarm) [paths addObject:[plan->dir stringByAppendingPathComponent:n]];
    for (NSString *n in plan->run) {
        NSString *p = [device stringByAppendingPathComponent:n];
        if (!arch_keys_old(arch_keys_path(p))) [paths addObject:p];   // obsolete indexes are retired before any device file is opened
    }
    uint64_t bytes = 0, os_skipped_bytes = 0, pg = (uint64_t)getpagesize(); unsigned files = 0, os_skipped = 0;
    for (NSString *p in paths) {
        // Malformed, missing, or OS-incompatible files never reach Metal (arch_open), so they need no mapping budget (issue #3561: incompatible bundled archives must not crowd out valid device archives or block post-upgrade device retirement).
        arch_reads rd = {0};
        uint64_t n = arch_file_size(p, &rd); if (!n) continue;
        if (rd.os_bad) { os_skipped++; if (n <= UINT64_MAX - os_skipped_bytes) os_skipped_bytes += n; continue; }
        if (n > UINT64_MAX - (pg - 1)) return 0;
        n = (n + pg - 1) / pg * pg;
        if (n > UINT64_MAX - bytes) return 0;
        bytes += n; files++;
    }
    uint64_t free, largest;
    if (!arch_vm_room(&free, &largest)) { MLOG("archive admission: cannot read the address-space map: pipelines through the MTLDevice, no archives, prebuild or captures"); return 0; }
    // Leave 2 GiB for growth after this early reading: the #2444 BotW Mac census held about 1.8 GiB in Metal shader caches, shared GPU buffers, malloc and stacks beside
    // the guest and archives. This is a conservative host policy, not a measured phone requirement. Requiring the entire set plus that reserve in one gap also bounds the
    // simultaneous opens without assuming that fragmented free space can fit their mappings. Even an empty cache must leave room for the compiler and its later captures.
    const uint64_t reserve = 2ull << 30;
    int ok = bytes <= largest && reserve <= largest - bytes;
    if (os_skipped)
        MLOG("archive admission: %u files, %.1f MiB (%u incompatible with this OS, %.1f MiB, skipped); free address space %.1f MiB, largest gap %.1f MiB, runtime reserve %.1f MiB: %s",
             files, bytes / 1048576.0, os_skipped, os_skipped_bytes / 1048576.0,
             free / 1048576.0, largest / 1048576.0, reserve / 1048576.0, ok ? "Metal 4" : "pipelines through the MTLDevice, no archives, prebuild or captures");
    else
        MLOG("archive admission: %u files, %.1f MiB; free address space %.1f MiB, largest gap %.1f MiB, runtime reserve %.1f MiB: %s", files, bytes / 1048576.0,
             free / 1048576.0, largest / 1048576.0, reserve / 1048576.0, ok ? "Metal 4" : "pipelines through the MTLDevice, no archives, prebuild or captures");
    return ok;
}
// Parses "<gpu>-part-<NN>-of-<MM>.mtl4a" (1 <= NN <= MM, MM >= 2, digits only); returns 1 on match
int arch_part_number(NSString *name, NSString *pre, long *nn_out, long *mm_out) {
    if (name.length <= pre.length + 6) return 0;
    NSString *mid = [name substringWithRange:NSMakeRange(pre.length, name.length - pre.length - 6)];
    NSArray<NSString *> *w = [mid componentsSeparatedByString:@"-of-"];
    if (w.count != 2 || !w[0].length || !w[1].length) return 0;
    const char *s0 = w[0].UTF8String, *s1 = w[1].UTF8String;
    if (!s0 || !s1) return 0;
    for (const char *q = s0; *q; q++) if (*q < '0' || *q > '9') return 0;
    for (const char *q = s1; *q; q++) if (*q < '0' || *q > '9') return 0;
    char *e0 = NULL, *e1 = NULL;
    long nn = strtol(s0, &e0, 10), mm = strtol(s1, &e1, 10);
    if (!e0 || *e0 || !e1 || *e1 || nn < 1 || mm < 2 || nn > mm) return 0;
    *nn_out = nn; *mm_out = mm; return 1;
}
NSUInteger arch_bundle_index(id<MTL4Archive> a, NSString *name, uint64_t fsz, NSData *keys, int ver) {
    objc_setAssociatedObject(a, &g_arch_bundle_tag, @YES, OBJC_ASSOCIATION_RETAIN_NONATOMIC);
    if (!keys) return 0;
    objc_setAssociatedObject(a, &g_arch_indexed_tag, @YES, OBJC_ASSOCIATION_RETAIN_NONATOMIC);
    arch_compat_attach(a, [@"bundle:" stringByAppendingString:name], fsz, 0);
    nvn_hmap *dst = ver == 3 ? &g_arch_ix3 : &g_arch_ix;
    const uint64_t *kv = keys.bytes; NSUInteger nk = keys.length / sizeof(uint64_t), added = 0;
    for (NSUInteger j = 0; j < nk; j++) if (!nvn_hm_get(dst, &kv[j])) { nvn_hm_put(dst, &kv[j], (__bridge void *)a); added++; }
    return added;
}
void pso_bundle_open(NSMutableArray<id<MTL4Archive>> *archp, ArchPlan *plan) {
    NSString *dir = plan->dir, *gpu = plan->gpu, *p = plan->bundle;
    g_arch_bundles = nil; g_bundle_dir = nil; g_arch_bundle_whole = 1;
    nvn_hm_clear(&g_arch_ix3, NULL);
    if (!dir) return;
    int hasSingle = p && [NSFileManager.defaultManager fileExistsAtPath:p], hasParts = plan->parts.count > 0;
    if (!hasSingle && !hasParts) {
        NSArray<NSString *> *have = [[NSFileManager.defaultManager contentsOfDirectoryAtPath:dir error:nil] filteredArrayUsingPredicate:[NSPredicate predicateWithFormat:@"self ENDSWITH '.mtl4a'"]];
        MLOG("pipeline archive bundled with the app: none for this GPU (%s; %s has %s): the bases are built on the device", gpu ? gpu.UTF8String : "architecture unknown", dir.UTF8String,
             have.count ? [have componentsJoinedByString:@", "].UTF8String : "none");
        return;
    }
    uint64_t t0 = bp_now();
    if (!hasParts) {
        NSError *ae = nil;
        id<MTL4Archive> a = arch_open(p, &ae);
        if (!a && !ae) { MLOG("[RED] pipeline archive bundled with the app: %s is not a pipeline archive: the bases are built on the device", p.UTF8String); return; }
        if (!a) { MLOG("pipeline archive bundled with the app: this system cannot open %s (%s; made for another system version, or an OS update changed the GPU compiler): the bases are built on the device",
                       p.UTF8String, ae.localizedDescription.UTF8String); return; }
        int complete = 0, ver = 0;
        NSData *keys = arch_keys_read_ver(arch_keys_path(p), &complete, &ver);
        uint64_t fsz = [[NSFileManager.defaultManager attributesOfItemAtPath:p error:nil] fileSize];
        g_arch_bundles = @[a]; g_bundle_dir = dir; g_arch_bundle_whole = 1;
        NSUInteger nkeys = arch_bundle_index(a, p.lastPathComponent, fsz, complete ? keys : nil, ver);
        int has_render = arch_has_kind(a, ARCH_KIND_RENDER);
        if (has_render && !arch_is_indexed(a)) [archp addObject:a];
        MLOG("pipeline archive bundled with the app: %s, %.1f MB%s%s, opened in %.1f ms", p.UTF8String,
             fsz / 1048576.0, has_render ? "" : " (compute only)",
             arch_is_indexed(a) ? [NSString stringWithFormat:@", indexed %lu pipelines", (unsigned long)nkeys].UTF8String : "", (bp_now() - t0) / 1e6);
        return;
    }
    // Every file of a multi-part archive carries its number and total: <gpu>-part-01-of-04.mtl4a ... -part-04-of-04.mtl4a. Any missing file (including part 1 or part 2 of 2),
    // extra/malformed name, disagreeing total, stray single file, or open failure sets g_arch_bundle_whole to 0 so the device builds what is missing (the 16-sample probe alone cannot see it)
    int whole = 1;
    if (hasSingle) { whole = 0; MLOG("[RED] pipeline archive bundled with the app: %s sits beside %lu part files", p.UTF8String, (unsigned long)plan->parts.count); }
    NSString *pre = [gpu stringByAppendingString:@"-part-"];
    NSMutableIndexSet *seen = [NSMutableIndexSet indexSet]; long of = -1;
    NSMutableArray<NSString *> *paths = [NSMutableArray arrayWithCapacity:plan->parts.count];
    for (NSString *name in plan->parts) {
        long nn = 0, mm = 0;
        if (!arch_part_number(name, pre, &nn, &mm) || (of >= 0 && mm != of) || [seen containsIndex:(NSUInteger)nn]) {
            whole = 0; MLOG("[RED] pipeline archive bundled with the app: %s does not fit the others' numbering", name.UTF8String); continue;
        }
        of = mm; [seen addIndex:(NSUInteger)nn];
        [paths addObject:[dir stringByAppendingPathComponent:name]];
    }
    if (of < 2 || seen.count != (NSUInteger)of || seen.firstIndex != 1 || seen.lastIndex != (NSUInteger)of) {
        whole = 0;
        if (of >= 2) MLOG("[RED] pipeline archive bundled with the app: %lu of its %ld files are here", (unsigned long)seen.count, of);
    }
    NSUInteger np = paths.count;
    if (!np) { MLOG("pipeline archive bundled with the app: no usable part files for %s: the bases are built on the device", gpu.UTF8String); return; }
    // Open parts in parallel (as pso4_init_once does for device files): newArchiveWithURL hashes __AIR_DATA and __metallib single-threaded on the calling thread
    NSMutableArray *opened = [NSMutableArray arrayWithCapacity:np], *ixs = [NSMutableArray arrayWithCapacity:np], *errs = [NSMutableArray arrayWithCapacity:np];
    for (NSUInteger i = 0; i < np; i++) { [opened addObject:NSNull.null]; [ixs addObject:NSNull.null]; [errs addObject:NSNull.null]; }
    dispatch_apply(np, dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^(size_t i) { @autoreleasepool {
        NSError *pe = nil; int complete = 0, ver = 0;
        id<MTL4Archive> pa = arch_open(paths[i], &pe);
        NSData *pk = pa ? arch_keys_read_ver(arch_keys_path(paths[i]), &complete, &ver) : nil;
        @synchronized (opened) {
            if (pa) opened[i] = pa;
            if (pk && complete) ixs[i] = @[pk, @(ver)];
            if (pe) errs[i] = pe;
        }
    } });
    NSMutableArray<id<MTL4Archive>> *all = [NSMutableArray arrayWithCapacity:np];
    NSString *firstPath = nil; unsigned long long bytes = 0; int allMetalErr = 1; NSUInteger nrender = 0, nidx = 0, nkeys = 0;
    for (NSUInteger i = 0; i < np; i++) {
        if (opened[i] == NSNull.null) {
            whole = 0;
            if (errs[i] == NSNull.null) allMetalErr = 0;
            continue;
        }
        if (!firstPath) firstPath = paths[i];
        id<MTL4Archive> a = opened[i];
        [all addObject:a];
        uint64_t fsz = [[NSFileManager.defaultManager attributesOfItemAtPath:paths[i] error:nil] fileSize];
        NSArray *ix = ixs[i] != NSNull.null ? ixs[i] : nil;
        if (ix) { nidx++; nkeys += arch_bundle_index(a, paths[i].lastPathComponent, fsz, ix[0], [ix[1] intValue]); }
        else arch_bundle_index(a, paths[i].lastPathComponent, fsz, nil, 0);
        if (arch_has_kind(a, ARCH_KIND_RENDER)) { nrender++; if (!arch_is_indexed(a)) [archp addObject:a]; }
        bytes += fsz;
    }
    if (!all.count) {
        if (allMetalErr) {
            NSError *pe = errs[0];
            MLOG("pipeline archive bundled with the app: this system cannot open %s (%s; made for another system version, or an OS update changed the GPU compiler): the bases are built on the device",
                 paths[0].UTF8String, pe.localizedDescription.UTF8String);
        } else {
            for (NSUInteger i = 0; i < np; i++) {
                NSError *pe = errs[i] != NSNull.null ? errs[i] : nil;
                MLOG("[RED] pipeline archive bundled with the app: part %s not usable (%s)", paths[i].UTF8String, pe ? pe.localizedDescription.UTF8String : "not a pipeline archive");
            }
        }
        return;
    }
    for (NSUInteger i = 0; i < np; i++) {
        if (opened[i] != NSNull.null) continue;
        NSError *pe = errs[i] != NSNull.null ? errs[i] : nil;
        MLOG("[RED] pipeline archive bundled with the app: part %s not usable (%s)", paths[i].UTF8String, pe ? pe.localizedDescription.UTF8String : "not a pipeline archive");
    }
    g_arch_bundles = all; g_bundle_dir = dir; g_arch_bundle_whole = whole;
    MLOG("pipeline archive bundled with the app: %s%s, %.1f MB%s%s, opened in %.1f ms", firstPath.UTF8String,
         all.count > 1 ? [NSString stringWithFormat:@" and %lu more file%s", (unsigned long)(all.count - 1), all.count > 2 ? "s" : ""].UTF8String : "", bytes / 1048576.0,
         !nrender ? " (compute only)" : nrender < all.count ? [NSString stringWithFormat:@" (%lu with render bases)", (unsigned long)nrender].UTF8String : "",
         nidx ? [NSString stringWithFormat:@", %lu indexed (%lu pipelines)", (unsigned long)nidx, (unsigned long)nkeys].UTF8String : "", (bp_now() - t0) / 1e6);
}
// A pipeline from a file of the bundled archive, or nil
id<MTLRenderPipelineState> bundle_render(MTL4RenderPipelineDescriptor *d) {
    if (!g_arch_bundles.count) return nil;
    int prepped = -1;
    id<MTLFunction> keep[3] = {nil, nil, nil};
    for (id<MTL4Archive> a in g_arch_bundles) {
        if (!arch_has_kind(a, ARCH_KIND_RENDER)) continue;
        if (prepped < 0) prepped = arch_prep_desc(d, keep);
        if (!prepped) return nil;
        id<MTLRenderPipelineState> ps = [a newRenderPipelineStateWithDescriptor:d error:nil];
        if (ps) return ps;
    }
    return nil;
}
static id<MTLComputePipelineState> bundle_compute_impl(MTL4ComputePipelineDescriptor *d, int unindexed_only) {
    if (!g_arch_bundles.count) return nil;
    int prepped = -1;
    id<MTLFunction> keep[3] = {nil, nil, nil};
    for (id<MTL4Archive> a in g_arch_bundles) {
        if ((unindexed_only && arch_is_indexed(a)) || !arch_has_kind(a, ARCH_KIND_COMPUTE)) continue;
        if (prepped < 0) prepped = arch_prep_desc(d, keep);
        if (!prepped) return nil;
        id<MTLComputePipelineState> ps = [a newComputePipelineStateWithDescriptor:d error:nil];
        if (ps) return ps;
    }
    return nil;
}
id<MTLComputePipelineState> bundle_compute(MTL4ComputePipelineDescriptor *d) { return bundle_compute_impl(d, 0); }
static id<MTLComputePipelineState> bundle_compute_unindexed(MTL4ComputePipelineDescriptor *d) { return bundle_compute_impl(d, 1); }
// The prewarm files of the bundle (see g_prewarm_files). A file with a complete index is known to g_arch_ix by its keys; one without goes first among the files of bases with a vertex
// layout. A file that is not an archive, or that this system cannot open, is left out with a line in the log: its bases are built on the device as before. Call after
// arch_map_install, before the device's files (the first file to name a key keeps it)
static NSString *prewarm_prefix(NSString *gpu) { return [gpu stringByAppendingString:@"-prewarm-"]; }
// A flush period's captures as a Metal 4 pipelines script (the .mtl4-json metal-tt reads) beside its archive file, <name>.mtl4-json: the serializer that captures the binaries hands out
// the descriptors as well, vertex layouts included, so metal-tt builds the same bases for a GPU this Mac does not have (the NSP script's --gpu). Asking the serializer to capture the
// descriptors too is not needed, and with it the archive is not written (macOS 27.3). A script that cannot be made only leaves those GPUs to build the bases on their first start
static void prewarm_script(id<MTL4PipelineDataSetSerializer> ser, NSString *path) {
    NSError *e = nil; NSData *js = [ser serializeAsPipelinesScriptWithError:&e];
    NSString *sp = [path.stringByDeletingPathExtension stringByAppendingPathExtension:@"mtl4-json"];
    if (!js || !sp || ![js writeToFile:sp atomically:YES]) MLOG("[RED] pipeline prebuild: no pipelines script for %s (%s): other GPUs build these pipelines on their first start", path.lastPathComponent.UTF8String,
                                                          e ? e.localizedDescription.UTF8String : "not written");
}
void pso_bundle_open_prewarm(NSMutableArray<id<MTL4Archive>> *arch, ArchPlan *plan) {
    NSString *dir = plan->dir; NSArray<NSString *> *names = plan->prewarm;
    if (!names.count) return;
    uint64_t t0 = bp_now(); unsigned long long bytes = 0; NSUInteger n = 0, nidx = 0, nkeys = 0, nplain = 0; g_prewarm_open = [NSMutableArray array];
    NSUInteger nn = names.count;
    NSMutableArray *opened = [NSMutableArray arrayWithCapacity:nn], *ixs = [NSMutableArray arrayWithCapacity:nn], *why = [NSMutableArray arrayWithCapacity:nn];
    for (NSUInteger i = 0; i < nn; i++) { [opened addObject:NSNull.null]; [ixs addObject:NSNull.null]; [why addObject:NSNull.null]; }
    dispatch_apply(nn, dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^(size_t i) { @autoreleasepool {
        NSString *p = [dir stringByAppendingPathComponent:names[i]]; NSError *ae = nil; int complete = 0;
        id<MTL4Archive> a = arch_open(p, &ae);
        NSData *keys = a ? arch_keys_read(arch_keys_path(p), &complete) : nil;
        @synchronized (opened) {
            if (a) opened[i] = a;
            if (keys && complete) ixs[i] = keys;
            if (ae) why[i] = ae.localizedDescription ?: @"";
        }
    } });
    for (NSUInteger i = 0; i < nn; i++) {
        NSString *name = names[i], *p = [dir stringByAppendingPathComponent:name];
        if (opened[i] == NSNull.null) {
            MLOG("[RED] prewarm archive bundled with the app: %s not usable (%s): its bases are built on the device", p.UTF8String, why[i] != NSNull.null ? [why[i] UTF8String] : "not a pipeline archive");
            continue;
        }
        id<MTL4Archive> a = opened[i];
        NSData *keys = ixs[i] != NSNull.null ? ixs[i] : nil;
        uint64_t fsz = [[NSFileManager.defaultManager attributesOfItemAtPath:p error:nil] fileSize];
        n++; bytes += fsz;
        if (keys) {
            arch_compat_attach(a, [@"bundle:" stringByAppendingString:name], fsz, 0);
            const uint64_t *kv = keys.bytes; nidx++;
            for (NSUInteger j = 0; j < keys.length / sizeof(uint64_t); j++) if (!nvn_hm_get(&g_arch_ix, &kv[j])) { nvn_hm_put(&g_arch_ix, &kv[j], (__bridge void *)a); nkeys++; }
        } else [arch insertObject:a atIndex:nplain++];
        [g_prewarm_open addObject:a];   // the archives stay open for the run
    }
    g_prewarm_files = n;
    MLOG("prewarm archive bundled with the app: %lu of %lu files, %lu with an index of %lu bases, %.1f MB, opened in %.1f ms", (unsigned long)n, (unsigned long)names.count, (unsigned long)nidx, (unsigned long)nkeys, bytes / 1048576.0, (bp_now() - t0) / 1e6);
}
ArchEpoch *ep_new(void) {   // a flush period: its compiler and serializer, nil when Metal makes none
    MTL4PipelineDataSetSerializerDescriptor *sd = [MTL4PipelineDataSetSerializerDescriptor new]; sd.configuration = MTL4PipelineDataSetSerializerConfigurationCaptureBinaries;
    ArchEpoch *ep = [ArchEpoch new]; ep->deaths = atomic_load(&g_arch_deaths); ep->ser = [g_dev newPipelineDataSetSerializerWithDescriptor:sd];
    if (!ep->ser) return nil;
    MTL4CompilerDescriptor *cd = [MTL4CompilerDescriptor new]; cd.pipelineDataSetSerializer = ep->ser;
    ep->comp = [g_dev newCompilerWithDescriptor:cd error:nil];
    if (!ep->comp) return nil;
    ep->busy = dispatch_group_create();
    return ep;
}
ArchEpoch *ep_enter(void) {   // the current period, joined: a flush hands it to arch_write only once every compile that joined it has left
    os_unfair_lock_lock(&g_ep_lock);
    ArchEpoch *ep = g_ep; atomic_fetch_add(&ep->active, 1); dispatch_group_enter(ep->busy);
    os_unfair_lock_unlock(&g_ep_lock);
    return ep;
}
void ep_leave(ArchEpoch *ep) { atomic_fetch_sub(&ep->active, 1); dispatch_group_leave(ep->busy); }
extern _Atomic uint64_t dm_present_ns;   // hle_thread.c, updated by present_enqueue
static int arch_recent_present(void) {
    uint64_t last = atomic_load_explicit(&dm_present_ns, memory_order_relaxed);
    return last && now_ns() - last < ARCH_FLUSH_INTERVAL_S * (uint64_t)NSEC_PER_SEC;
}
// A period's serialization (arch_write_file) and a pipeline compile do not overlap. Metal frees entries of its compiled-binary cache while it serializes a period's archive, and
// a compile under way through another compiler then reads one: SIGSEGV in MultiLevelAirntBinaryCache::getElementAtDestination under newRenderPipelineStateWithDescriptor,
// every time with the MTLBinaryArchive_Serialize thread in airntSerializeToURL (Super Mario Party's prebuild of 39,111 pairs, three crashes on an M4 Pro with macOS 27.2,
// after 4,000 to 22,000 pairs; GitHub issue #2513). The cause is in Metal: the host keeps the two apart. A serialization waits for the compiles under way and holds new ones
// back until it is written (writer first: the prebuild's 14 workers would otherwise keep it waiting for good); the compiles of the archive's own paths go through here
pthread_mutex_t g_ser_mu = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t g_ser_cv = PTHREAD_COND_INITIALIZER;
int g_ser_compiles, g_ser_plain, g_ser_want;   // compiles under way, those without a capture period, serializations waiting or under way
static _Atomic uint64_t g_ser_held_ns, g_ser_holds;   // compiles held back by a serialization: time in all, how many
static void ser_compile_enter(int plain) {
    pthread_mutex_lock(&g_ser_mu);
    if (g_ser_want) {
        uint64_t t0 = bp_now(); while (g_ser_want) pthread_cond_wait(&g_ser_cv, &g_ser_mu);
        atomic_fetch_add(&g_ser_held_ns, bp_now() - t0); atomic_fetch_add(&g_ser_holds, 1);
    }
    g_ser_compiles++; g_ser_plain += plain; pthread_mutex_unlock(&g_ser_mu);
}
void ser_compile_begin(void) { ser_compile_enter(0); }
void plain_compile_begin(void) { ser_compile_enter(1); }
static void ser_compile_leave(int plain) { pthread_mutex_lock(&g_ser_mu); g_ser_plain -= plain; if (!--g_ser_compiles && g_ser_want) pthread_cond_broadcast(&g_ser_cv); pthread_mutex_unlock(&g_ser_mu); }
void ser_compile_end(void) { ser_compile_leave(0); }
void plain_compile_end(void) { ser_compile_leave(1); }
// A stuck capture must not stop every later compile behind a waiting write: after g_ser_wait_ms the write can proceed beside captures of other periods. An unresolved plain compile
// could still report service death, so the writer drops its period instead. New compiles stay held back until ser_end. Returns the unresolved plain count under that exclusion.
// Bounded workaround for slow Metal compilation (#2513 / #2825 / #294): the offline prebuild tool (g_pre_tool) plays nothing and exits after its last write, so it waits up to
// g_ser_tool_wait_ms (120 s) instead of 2 s, avoiding dropped full-period waves (single-threaded arch_pkg_recover retries or unkeyed losses) and #2513 serialize-beside-compile races
// on multi-second compute/mesh compiles while still bounding a hung compile. Play and in-app prepare keep the 2 s bound. Tests may adjust g_ser_wait_ms / g_ser_tool_wait_ms.
int g_ser_wait_ms = SER_WAIT_MS, g_ser_tool_wait_ms = SER_TOOL_WAIT_MS;
int ser_begin(void) {
    pthread_mutex_lock(&g_ser_mu); g_ser_want++;
    const int wait_ms = g_pre_tool ? g_ser_tool_wait_ms : g_ser_wait_ms;
    struct timespec until; clock_gettime(CLOCK_REALTIME, &until); until.tv_sec += wait_ms / 1000; until.tv_nsec += (long)(wait_ms % 1000) * 1000000;
    if (until.tv_nsec >= 1000000000) { until.tv_sec++; until.tv_nsec -= 1000000000; }
    while (g_ser_compiles && pthread_cond_timedwait(&g_ser_cv, &g_ser_mu, &until) != ETIMEDOUT) {}
    int left = g_ser_compiles, plain = g_ser_plain; pthread_mutex_unlock(&g_ser_mu);
    static _Atomic int told; if (left && !atomic_exchange(&told, 1)) MLOG("pipeline archive: %d compiles still under way after %d ms (%d plain): %s", left, wait_ms, plain,
        plain ? "the period is not written before those compiles report their errors" : "the write goes ahead beside captures of other periods (Metal may crash on that, see ser_begin)");
    return plain;
}
// An optional windowed write must be ready to serialize now. Leave the current period in place if play has resumed or any compile is still under way.
static int ser_try_begin(void) {
    pthread_mutex_lock(&g_ser_mu);
    int ready = !g_ser_compiles && !g_ser_want && !arch_recent_present();
    if (ready) g_ser_want++;
    pthread_mutex_unlock(&g_ser_mu);
    return ready;
}
void ser_end(void) { pthread_mutex_lock(&g_ser_mu); g_ser_want--; pthread_cond_broadcast(&g_ser_cv); pthread_mutex_unlock(&g_ser_mu); }
// A flush period's size. Metal keeps each serializer's state in an LMDB environment of fixed map size (10 MB, in its own com.apple.gpuarchiver/gpuarchiver-* folder under the
// user cache folder, PersistentState), and once that is full every compile through the period's compiler fails ("cannot commit transaction …: MDB_MAP_FULL", "cannot write
// 'UNITSMAPPINGS' database"), not only its capture. Periods of 3,508 bases were written whole; Ocarina of Time's compacting prewarm of a 40,000-row list, whose flushes waited
// for the prewarm's end, put 8,693 bases into one and filled it, and 1,502 pipelines failed to build (GitHub PR #1735). So the ARCH_PERIOD_MAX-th capture of a period
// hands it over (arch_flush_from), compaction or not, and each period gets a fresh environment. g_arch_period_max: the tests lower it
int g_arch_period_max = ARCH_PERIOD_MAX;
// Bounded-wave parallel serialization during bulk prebuild / prepare (DM_PSO_PREBUILD=tool, prepare_prebuild, warm_prepare):
// Metal's #2513 crash requires compiles and archive writes not to overlap (ser_begin), so writing each period as it fills
// idles every worker on a single-threaded write and evicts Metal's compiled-binary cache between periods. Queuing up to
// ARCH_SER_BATCH completed periods (releasing each compiler as its period drains) and serializing the wave concurrently
// under one ser_begin() keeps the #2513 invariant intact while cutting serialization wall time and bounding memory / crash loss.
// Kept at 1 on iOS to avoid extra resident memory under Jetsam.
int g_arch_ser_batch = ARCH_SER_BATCH;   // tests may adjust
static _Atomic int g_arch_batching;   // > 0 during bulk prebuild / prepare waves
_Atomic uint64_t g_arch_flush_gen;   // bumped on every non-batchable flush so no period stays parked across a flush barrier
NSMutableArray<ArchEpoch *> *g_arch_batch;   // completed periods waiting for a wave write (accessed only on g_arch_q)
static int arch_batch_limit(void) { return g_arch_ser_batch > 1 ? g_arch_ser_batch : 1; }
// A run file's size tier from its name, <seq>-<count>.mtl4a: 0 under PSO_ARCH_COMPACT pipelines, each next PSO_ARCH_COMPACT times larger; 8, in none, for a full period's file. One
// named before (<seq>.mtl4a), or with a count that is not all digits, counts as the largest tier below a full period, so an earlier compaction's files stay until that tier fills
int arch_tier(NSString *path) {
    NSString *n = path.lastPathComponent.stringByDeletingPathExtension; NSRange r = [n rangeOfString:@"-"];
    NSString *cs = r.location == NSNotFound ? @"" : [n substringFromIndex:r.location + 1];
    int c = cs.length && cs.length < 10 && [cs rangeOfCharacterFromSet:NSCharacterSet.decimalDigitCharacterSet.invertedSet].location == NSNotFound ? cs.intValue : 0, t = 0;
    if (c <= 0) c = g_arch_period_max - 1;
    if (c >= g_arch_period_max) return 8;
    for (; c >= PSO_ARCH_COMPACT && t < 7; c /= PSO_ARCH_COMPACT) t++;
    return t;
}
NSString *arch_compact_low_path(void) { return g_arch_dir ? [g_arch_dir stringByAppendingPathComponent:@"compact_low.tsv"] : nil; }
NSSet<NSString *> *arch_compact_low_load(void) {
    NSString *p = arch_compact_low_path();
    NSString *txt = p ? [NSString stringWithContentsOfFile:p encoding:NSUTF8StringEncoding error:nil] : nil;
    if (!txt.length) return nil;
    NSMutableSet<NSString *> *set = [NSMutableSet set];
    for (NSString *line in [txt componentsSeparatedByString:@"\n"])
        if (line.length) [set addObject:line];
    return set.count ? set : nil;
}
void arch_compact_low_save(NSArray<NSString *> *names) {
    NSString *p = arch_compact_low_path();
    if (!p) return;
    if (!names.count) { unlink(p.fileSystemRepresentation); return; }
    NSString *txt = [[names componentsJoinedByString:@"\n"] stringByAppendingString:@"\n"];
    [txt writeToFile:p atomically:YES encoding:NSUTF8StringEncoding error:nil];
}
static void arch_compact_low_drop(NSSet<NSString *> *drop) {
    if (!drop.count) return;
    NSSet<NSString *> *cur = arch_compact_low_load();
    if (!cur.count) return;
    NSMutableArray<NSString *> *keep = [NSMutableArray array];
    for (NSString *n in cur) if (![drop containsObject:n]) [keep addObject:n];
    if (keep.count == cur.count) return;
    [keep sortUsingSelector:@selector(compare:)];
    arch_compact_low_save(keep);
}
void arch_compact_pick(NSArray<NSString *> *paths) {   // at the open: the files of the highest tier with more than PSO_ARCH_COMPACT (and every smaller one), plus low-use run files arch_sweep listed (#4216)
    int per[9] = {0}, top = -1;
    for (NSString *p in paths) per[arch_tier(p)]++;
    for (int t = 0; t < 8; t++) if (per[t] > PSO_ARCH_COMPACT) top = t;
    NSSet<NSString *> *low = arch_compact_low_load();
    int n_low = 0;
    if (low.count) for (NSString *p in paths) if ([low containsObject:p.lastPathComponent]) n_low++;
    if (low.count && !n_low && !g_pre_tool) arch_compact_low_save(nil);   // stale list: none of its files are present
    if ((top < 0 && !n_low) || g_pre_tool || !arch_compact_allowed()) return;   // the prebuild tool: every file goes to the app as it is (a compaction would compile its bases again)
    if (!(g_compact_state = calloc(paths.count + 1, 1))) return;   // no memory for it: no compaction this run
    for (NSUInteger i = 0; i < paths.count; i++)
        if (arch_tier(paths[i]) <= top || (low && [low containsObject:paths[i].lastPathComponent])) g_compact_state[i] = 1;
    g_compact_files = paths; g_compact_enabled = 1;
    if (n_low) MLOG("pipeline archive: compacting %d low-use files on this start%s", n_low, top >= 0 ? " (with tier compaction)" : "");
}
int arch_compact_takes(id<MTL4Archive> a) {   // a pipeline was found in a: this compaction takes that file (every run file without a pick, as before)
    if (!g_compact_enabled || !g_compact_state) return g_compact_enabled;
    NSUInteger i = [g_arch_run.count ? g_arch_run : g_arch4 indexOfObjectIdenticalTo:a]; return i != NSNotFound && g_compact_state[i];   // g_arch4: a start that found no run file (the tests set it, files of no index)
}
// The archive files no pipeline was taken from, out of the archive (arch_retire), once every lookup that could reach one was made in this run: the prewarm lists' pipelines (every
// pipeline a draw builds goes into pso_user.tsv, which the prewarm walks; g_sweep_warm) and the shader pairs' state (g_sweep_pairs: 1 when every pair was walked or there are no pairs,
// 2 when a current prebuilt.tsv covers p*.mtl4a so only plain run files are swept, 3 when pairs were not walked and no current device prebuild stands — bundled archive covers every
// pair, or prebuild/hybrid is off with a missing or stale prebuilt.tsv — retiring unused p*.mtl4a as well and unlinking any stale prebuilt.tsv). A newer file that holds a key takes
// its lookups (the index names the newest), so an older copy goes as well. Not in the bundle form of the prebuild (its work folder becomes the app's files). A zero-hit file is
// retired even when picked for compaction (so a second chain change dropping all listed files to zero hits does not strand them when g_compacted == 0). Plain run files with hits
// under a quarter of their indexed keys are listed in compact_low.tsv so the next open compacts them regardless of tier (#4216). A pipeline a draw wants that the prewarm cannot make
// again (a specialized fragment it skipped) is built again when drawn, as after a compaction
static os_unfair_lock g_arch_sweep_lock = OS_UNFAIR_LOCK_INIT;
void arch_sweep(void) {
    int pairs = atomic_load(&g_sweep_pairs);
    if (!g_arch_use.count || g_pre_out || !atomic_load(&g_sweep_warm) || !pairs || atomic_load(&g_warm_stop)) return;
    int skip_pf = pairs == 2;
    int n = 0, np = 0; unsigned long long bytes = 0;
    os_unfair_lock_lock(&g_arch_sweep_lock);
    for (ArchUse *u in g_arch_use) {
        if (u->gone || (skip_pf && u->pf) || __atomic_load_n(&u->hits, __ATOMIC_RELAXED)) continue;
        id<MTL4Archive> a = u->a;
        unsigned long long size = [[NSFileManager.defaultManager attributesOfItemAtPath:u->path error:nil] fileSize];
        arch_path_gone(a);   // the index still names it: a later draw may want a pipeline in it
        if (arch_retire(u->path)) { u->gone = 1; n++; np += u->pf; bytes += size; }
    }
    if (np && pairs == 3 && g_arch_dir) unlink([g_arch_dir stringByAppendingPathComponent:@"prebuilt.tsv"].fileSystemRepresentation);
    // What the files kept hold that no lookup took: a file with some live pipelines stays whole until compaction rewrites it, which compiles each pipeline it keeps again
    // (about 85 ms each on Ocarina of Time). Plain run files under a quarter used (including full-period files that tier compaction skips) are listed in compact_low.tsv for
    // compaction at the next open (#4216); files already taken by this run's compaction are omitted so an async flush or g_compact_bad does not re-queue them immediately.
    static int told; int kept = 0, low = 0; unsigned long long taken = 0, named = 0, low_bytes = 0;
    NSMutableArray<NSString *> *low_run = [NSMutableArray array];
    for (ArchUse *u in g_arch_use) {
        if (u->gone || (skip_pf && u->pf) || !u->keys) continue;
        uint64_t h = MIN(__atomic_load_n(&u->hits, __ATOMIC_RELAXED), u->keys); kept++; taken += h; named += u->keys;
        if (h * 4 < u->keys) {
            low++; low_bytes += [[NSFileManager.defaultManager attributesOfItemAtPath:u->path error:nil] fileSize];
            id<MTL4Archive> a = u->a;
            if (h > 0 && !u->pf && !(a && arch_compact_takes(a))) {
                NSString *bn = u->path.lastPathComponent;
                if (bn.length) [low_run addObject:bn];
            }
        }
    }
    [low_run sortUsingSelector:@selector(compare:)];
    arch_compact_low_save(low_run);
    int say_use = kept && !told; told = 1;
    os_unfair_lock_unlock(&g_arch_sweep_lock);
    const char *o = getenv("DM_OBSOLETE");
    if (n) MLOG("pipeline archive: %d files no pipeline was taken from (%d of bases without a vertex layout), %.1f MB, %s", n, np, bytes / 1048576.0, o && *o ? "moved to the obsolete folder" : "removed");
    if (say_use) MLOG("pipeline archive: %d indexed files kept, %llu of their %llu pipelines taken; %d of them under a quarter used (%.1f MB%s)",
                      kept, taken, named, low, low_bytes / 1048576.0,
                      low_run.count ? [NSString stringWithFormat:@"; %lu scheduled for compaction at the next start", (unsigned long)low_run.count].UTF8String : "");
}
_Atomic int g_arch_cap_off;   // capturing failed in a period that held nothing yet: the store was not full, so no more captures this run (arch_cap_failed)
int arch_capturing(void) { return g_arch_cap && !atomic_load_explicit(&g_arch_cap_off, memory_order_relaxed); }
static void arch_flush_from(ArchEpoch *only);
static void arch_flush_full(ArchEpoch *only);
static void arch_at_exit(void);
// The capture refused a pipeline the plain compiler built. The archive is a cache and never a condition of drawing: the pipeline is used all the same. A period that has captured
// pipelines is taken as full and handed over, so the next captures go into a fresh environment (once per period: compiles under way in it fail too); a failure in a period that
// has captured nothing is not the store's size, and the run captures no more
static void ep_key(ArchEpoch *ep, MTL4PipelineDescriptor *d) {   // a capture's index key, recorded in its period before the compile leaves it (so the write sees it)
    uint64_t k = arch_key(d);
    if (!k) { atomic_store(&ep->unkeyed, 1); return; }
    os_unfair_lock_lock(&ep->klock); if (!ep->keys) { ep->keys = [NSMutableData data]; ep->probe = [d copy]; } [ep->keys appendBytes:&k length:sizeof k]; os_unfair_lock_unlock(&ep->klock);
}
// The compiler service (MTLCompilerService) died under the compile: Metal's error then names the XPC connection it lost. Its domain is the GPU family's (AGXMetalG14G on an M2)
// and its code a generic 2, so the text is what tells it apart
int err_compiler_died(NSError *e) {
    NSString *t = e.localizedDescription;
    return t && ([t containsString:@"XPC_ERROR_CONNECTION_INTERRUPTED"] || [t containsString:@"interrupted connection"]);
}
static void arch_cap_failed(ArchEpoch *ep, NSError *ce, const char *what) {
    const char *why = ce ? ce.localizedDescription.UTF8String : "no error given";
    int n = atomic_load(&ep->n);
    if (!n) { if (!atomic_exchange(&g_arch_cap_off, 1)) MLOG("[RED] pipeline archive: capturing a %s pipeline failed in a new flush period (%s): no more captures this run, pipelines are built without the archive", what, why); return; }
    if (atomic_exchange(&ep->failed, 1)) return;
    MLOG("[RED] pipeline archive: capturing a %s pipeline failed after %d in its flush period (%s): built without the archive, the captures go on in a new period", what, n, why);
    arch_flush_from(ep);
}
// Any other compile that failed because the compiler service died (a plain or MTLDevice pipeline, a function specialization): the service took every compile it held down,
// the captures of the current period among them, whether or not one of them reported it (Ocarina of Time: a second crash met only plain compute compiles, and the period then
// written, with 42 task / mesh pipelines, aborted the next start's lookup as in arch_cap_failed). The current period is marked and handed over, so later captures go to a sound one
void arch_died(NSError *e) {
    if (!e || !g_arch_cap || !err_compiler_died(e)) return;
    atomic_fetch_add(&g_arch_deaths, 1);
    os_unfair_lock_lock(&g_ep_lock); ArchEpoch *ep = g_ep; os_unfair_lock_unlock(&g_ep_lock);
    if (!ep) return;
    if (!atomic_exchange(&ep->crashed, 1)) MLOG("[RED] pipeline archive: the compiler service died under a compile (%d captured in the flush period so far): the period is not written, the captures go on in a new one", atomic_load(&ep->n));
    arch_flush_from(ep);
}
id<MTLRenderPipelineState> plain_rps(MTL4PipelineDescriptor *d, NSError **out) {
    plain_compile_begin(); NSError *e = nil; id ps = [g_comp4 newRenderPipelineStateWithDescriptor:d compilerTaskOptions:nil error:&e]; return compile_done(ps, e, out);
}
static id<MTLComputePipelineState> plain_cps(MTL4ComputePipelineDescriptor *d, NSError **out) {
    plain_compile_begin(); NSError *e = nil; id ps = [g_comp4 newComputePipelineStateWithDescriptor:d compilerTaskOptions:nil error:&e]; return compile_done(ps, e, out);
}
static id<MTLRenderPipelineState> plain_spec(MTL4RenderPipelineDescriptor *d, id<MTLRenderPipelineState> base, NSError **out) {
    plain_compile_begin(); NSError *e = nil; id ps = [g_comp4 newRenderPipelineStateBySpecializationWithDescriptor:d pipeline:base error:&e]; return compile_done(ps, e, out);
}
// Captures that share a vertex-stage function (a render pipeline's vertex function, a mesh pipeline's object and mesh functions, a compute pipeline's kernel) never compile at the
// same time. A capturing compile looks its program up in its period's archive (MultiLevelAirntBinaryCache::
// getElementAtDestination → -[_MTLBinaryArchive getBinaryDataForKey:reflectionType:]) and messages the entry it gets back without holding it, while another compile of the same
// program captures it and frees that entry: SIGSEGV in objc_msgSend at getElementAtDestination+60, the other workers in getBinaryDataForKey, and no archive write under way
// (Ocarina of Time's prebuild 3 runs of 3 on an M2 Max, GitHub issue #815; Breath of the Wild 1.9.0's once on an M4 Pro, macOS 27.2.1). The cause is in Metal; the prebuild's
// pairs came in list order, and consecutive ones often share a vertex shader (Ocarina of Time: 17,515 of 33,365). A function is its library (its digest, lib_tag, else the object)
// and entry name, hashed: a collision only makes two compiles wait for each other. The fragment function is not claimed: every crash compiled a vertex program
// (compileProgram<AGX::VertexProgramKey>), and Octopath Traveler II, whose 1,910 pairs each have their own vertex shader and share a few pixel shaders, prebuilt on 14 workers in
// some 45 regress.py runs without one; claiming it held that prebuild to one compile at a time (17 s → 118 s). A capture that cannot claim its functions never compiles beside the other: the prebuild puts
// its pair back and builds it once they are free (pre_later_take), and every other caller waits up to g_fn_wait_ms and then builds the pipeline with the plain compiler, which
// captures nothing and reads no period's archive (the archive misses it this run; it is captured at a later start). So a compile that does not return (#294) holds back a draw's
// capture of its own functions by that much, not for good, and none of them races it (t_pso_stall). The tests lower it
int g_fn_wait_ms = FN_WAIT_MS, g_fn_guard = 1;   // g_fn_guard: t_pso_race --unguarded turns the guard off, as before it existed
pthread_mutex_t g_fn_mu = PTHREAD_MUTEX_INITIALIZER; static pthread_cond_t g_fn_cv = PTHREAD_COND_INITIALIZER;
static uint64_t g_fn_busy[FN_BUSY_MAX]; int g_fn_nbusy;   // the functions of the captures under way, one entry per capture
_Atomic int g_fn_waits, g_fn_plain;   // captures that found one of their functions under way; of them, the ones built without the archive after the wait (fn_gave_up)
static uint64_t fn_id(MTL4FunctionDescriptor *fd) {
    MTL4FunctionDescriptor *f = fd;
    while ([f isKindOfClass:MTL4SpecializedFunctionDescriptor.class]) f = ((MTL4SpecializedFunctionDescriptor *)f).functionDescriptor;
    if (![f isKindOfClass:MTL4LibraryFunctionDescriptor.class]) return 0;
    MTL4LibraryFunctionDescriptor *l = (MTL4LibraryFunctionDescriptor *)f; id<MTLLibrary> lib = l.library;
    if (!lib || !l.name) return 0;
    NSString *tag = objc_getAssociatedObject(lib, &g_lib_tag);
    uint64_t h = (tag ? (uint64_t)tag.hash : (uint64_t)(uintptr_t)lib) * 0x9E3779B97F4A7C15ull ^ (uint64_t)l.name.hash;
    return h ? h : 1;
}
int fn_ids(MTL4PipelineDescriptor *d, uint64_t k[3]) {   // the functions it claims, 0 to 2: the stages before the rasterizer, or the kernel
    MTL4FunctionDescriptor *f[3] = {nil, nil, nil};
    if ([d isKindOfClass:MTL4RenderPipelineDescriptor.class]) f[0] = ((MTL4RenderPipelineDescriptor *)d).vertexFunctionDescriptor;
    else if ([d isKindOfClass:MTL4MeshRenderPipelineDescriptor.class]) { MTL4MeshRenderPipelineDescriptor *m = (MTL4MeshRenderPipelineDescriptor *)d; f[0] = m.objectFunctionDescriptor; f[1] = m.meshFunctionDescriptor; }
    else if ([d isKindOfClass:MTL4ComputePipelineDescriptor.class]) f[0] = ((MTL4ComputePipelineDescriptor *)d).computeFunctionDescriptor;
    int n = 0; for (int i = 0; i < 3; i++) if ((k[n] = fn_id(f[i]))) n++;
    return n;
}
int fn_busy(const uint64_t *k, int n) { for (int i = 0; i < n; i++) for (int j = 0; j < g_fn_nbusy; j++) if (g_fn_busy[j] == k[i]) return 1; return 0; }
// 1: k's functions are this capture's until fn_release (or it has none to claim); 0: one stayed under way in another capture, or the table stayed full, for wait_ms (0: no wait)
int fn_claim(const uint64_t *k, int n, int wait_ms) {
    if (!n || !g_fn_guard) return 1;
    pthread_mutex_lock(&g_fn_mu);
    struct timespec until; clock_gettime(CLOCK_REALTIME, &until); until.tv_sec += wait_ms / 1000; until.tv_nsec += (long)(wait_ms % 1000) * 1000000;
    if (until.tv_nsec >= 1000000000) { until.tv_sec++; until.tv_nsec -= 1000000000; }
    if (fn_busy(k, n)) atomic_fetch_add(&g_fn_waits, 1);
    while ((fn_busy(k, n) || g_fn_nbusy + n > FN_BUSY_MAX) && wait_ms > 0 && pthread_cond_timedwait(&g_fn_cv, &g_fn_mu, &until) != ETIMEDOUT) {}
    int ok = !fn_busy(k, n) && g_fn_nbusy + n <= FN_BUSY_MAX;
    if (ok) for (int i = 0; i < n; i++) g_fn_busy[g_fn_nbusy++] = k[i];
    pthread_mutex_unlock(&g_fn_mu);
    return ok;
}
void fn_release(const uint64_t *k, int n) {
    if (!n || !g_fn_guard) return;
    pthread_mutex_lock(&g_fn_mu);
    for (int i = 0; i < n; i++) for (int j = 0; j < g_fn_nbusy; j++) if (g_fn_busy[j] == k[i]) { g_fn_busy[j] = g_fn_busy[--g_fn_nbusy]; break; }
    pthread_cond_broadcast(&g_fn_cv); pthread_mutex_unlock(&g_fn_mu);
}
int fn_wait_ms(void) { return g_pre_tool ? g_ser_tool_wait_ms : g_fn_wait_ms; }
static void fn_gave_up(const char *what) {   // a capture's wait ran out: it is built without the archive
    if (!atomic_fetch_add(&g_fn_plain, 1))
        MLOG("pipeline archive: a %s capture waited %d ms for another of the same shader function: built without the archive (Metal crashes on two at once, fn_claim); "
             "the prebuild tool's last line counts them", what, fn_wait_ms());
}
static int arch_pkg_on(void) { return g_pre_tool || g_pre_out != nil; }
void arch_pkg_reset(void) {
    os_unfair_lock_lock(&g_pkg_lock);
    g_pkg_items = nil;
    os_unfair_lock_unlock(&g_pkg_lock);
    atomic_store(&g_pkg_unkeyed_lost, 0);
    g_pkg_last_requested = g_pkg_last_published = g_pkg_last_recovered = g_pkg_last_missing_lost = g_pkg_last_missing_died = g_pkg_last_rejected = g_pkg_last_rounds = 0;
}
static void arch_pkg_note_entered(MTL4PipelineDescriptor *d, int vd, int compute) {
    uint64_t k = arch_key(d);
    if (!k) return;
    MTL4PipelineDescriptor *copy = [d copy];
    os_unfair_lock_lock(&g_pkg_lock);
    if (!g_pkg_items) g_pkg_items = [NSMutableDictionary dictionary];
    ArchPkgItem *it = g_pkg_items[@(k)];
    if (!it) { it = [ArchPkgItem new]; it->key = k; g_pkg_items[@(k)] = it; }
    if (it->state != ARCH_PKG_WRITTEN) {
        it->state = ARCH_PKG_PENDING; it->vd = vd; it->compute = compute;
        if (!it->desc) it->desc = copy;
    }
    os_unfair_lock_unlock(&g_pkg_lock);
}
static void arch_pkg_note_fallback(MTL4PipelineDescriptor *d, int vd, int compute, int built, NSError *ce, NSError *pe) {
    uint64_t k = arch_key(d);
    int state = built ? ARCH_PKG_LOST_BUILDABLE : err_compiler_died(pe) ? ARCH_PKG_LOST_UNCONFIRMED : pe ? ARCH_PKG_REJECTED : err_compiler_died(ce) ? ARCH_PKG_LOST_UNCONFIRMED : ARCH_PKG_REJECTED;
    if (!k) { if (state != ARCH_PKG_REJECTED) atomic_fetch_add(&g_pkg_unkeyed_lost, 1); return; }
    MTL4PipelineDescriptor *copy = state == ARCH_PKG_REJECTED ? nil : [d copy];
    NSString *why = pe.localizedDescription ?: ce.localizedDescription;
    os_unfair_lock_lock(&g_pkg_lock);
    if (!g_pkg_items) g_pkg_items = [NSMutableDictionary dictionary];
    ArchPkgItem *it = g_pkg_items[@(k)];
    if (!it) { it = [ArchPkgItem new]; it->key = k; g_pkg_items[@(k)] = it; }
    if (it->state != ARCH_PKG_WRITTEN) {
        it->state = state; it->vd = vd; it->compute = compute;
        if (state == ARCH_PKG_REJECTED) it->desc = nil;
        else if (!it->desc) it->desc = copy;
        if (why) it->reason = why;
    }
    os_unfair_lock_unlock(&g_pkg_lock);
}
static void arch_pkg_period_done(ArchEpoch *ep, int ok) {
    if (!arch_pkg_on()) return;
    if (!ok && atomic_load(&ep->unkeyed)) atomic_fetch_add(&g_pkg_unkeyed_lost, 1);
    NSData *keys = ep->keys;
    if (!keys.length) return;
    const uint64_t *kv = keys.bytes; NSUInteger nk = keys.length / sizeof(uint64_t);
    os_unfair_lock_lock(&g_pkg_lock);
    for (NSUInteger i = 0; i < nk; i++) {
        ArchPkgItem *it = g_pkg_items[@(kv[i])];
        if (!it || it->state == ARCH_PKG_WRITTEN) continue;
        if (ok) { it->state = ARCH_PKG_WRITTEN; it->desc = nil; }
        else it->state = ARCH_PKG_LOST_BUILDABLE;
    }
    os_unfair_lock_unlock(&g_pkg_lock);
}
static int arch_pkg_recover(void);
// A compile the archive captures, in the current flush period, counted there when it built (d: a base, or a native mesh pipeline (mtk_build); vd: the base has a vertex layout; *captured: it is in the period). No task options: a
// captured base never imports archive entries (see the compaction crash below). One the capture refuses is built by the plain compiler (arch_cap_failed); a pipeline both refuse
// returns the plain compiler's error, or the capture's when it gave none. wait_ms: how long it waits for its functions (fn_claim); busy (the prebuild): a capture that could not
// claim them is not built at all (*busy = 1, nil)
id<MTLRenderPipelineState> arch_capture_try(MTL4PipelineDescriptor *d, NSError **e, int vd, int *captured, int wait_ms, int *busy) {
    if (captured) *captured = 0;
    if (busy) *busy = 0;
    if (!arch_capturing()) {
        NSError *pe = nil; id<MTLRenderPipelineState> ps = plain_rps(d, &pe);
        if (e && pe) *e = pe;
        if (arch_pkg_on()) arch_pkg_note_fallback(d, vd, 0, ps != nil, nil, pe);
        return ps;
    }
    uint64_t fk[3]; int fn = fn_ids(d, fk);
    if (!fn_claim(fk, fn, wait_ms)) {
        if (busy) { *busy = 1; return nil; }
        fn_gave_up("render");
        NSError *pe = nil; id<MTLRenderPipelineState> ps = plain_rps(d, &pe);
        if (e && pe) *e = pe;
        if (arch_pkg_on()) arch_pkg_note_fallback(d, vd, 0, ps != nil, nil, pe);
        return ps;
    }
    ser_compile_begin(); ArchEpoch *ep = ep_enter(); NSError *ce = nil;
    id<MTLRenderPipelineState> ps = [ep->comp newRenderPipelineStateWithDescriptor:d compilerTaskOptions:nil error:&ce];
    // The period may already belong to its writer. Mark it while still joined, before any fallback, even if the fallback also fails or its caller ignores the error.
    if (!ps && err_compiler_died(ce)) { atomic_store(&ep->crashed, 1); arch_died(ce); }
    fn_release(fk, fn);
    int full = 0;
    if (ps) { ep_key(ep, d); if (arch_pkg_on()) arch_pkg_note_entered(d, vd, 0);
              atomic_fetch_add(&g_arch_new, 1); if (vd) { atomic_fetch_add(&ep->vd, 1); atomic_fetch_add(&g_arch_new_vd, 1); }
              if ([d isKindOfClass:MTL4MeshRenderPipelineDescriptor.class]) atomic_fetch_add(&ep->ms, 1);
              full = atomic_fetch_add(&ep->n, 1) + 1 == g_arch_period_max; }
    ep_leave(ep); ser_compile_end();
    if (ps) { if (captured) *captured = 1; if (full) arch_flush_full(ep); return ps; }
    NSError *pe = nil; ps = plain_rps(d, &pe);
    if (e && pe) *e = pe;
    if (ps && !atomic_load(&ep->crashed)) arch_cap_failed(ep, ce, "render"); else if (!ps && e && !*e) *e = ce;
    if (arch_pkg_on()) arch_pkg_note_fallback(d, vd, 0, ps != nil, ce, pe);
    return ps;
}
id<MTLRenderPipelineState> arch_capture(MTL4PipelineDescriptor *d, NSError **e, int vd, int *captured) { return arch_capture_try(d, e, vd, captured, fn_wait_ms(), NULL); }
// The same for a compute pipeline (cps_new). It counts as a base with a vertex layout does: its file is a plain one, never a p<seq> file, so its lookups skip the prebuild's files
static id<MTLComputePipelineState> arch_capture_cs_try(MTL4ComputePipelineDescriptor *d, NSError **e, int *captured, int wait_ms, int *busy) {
    if (captured) *captured = 0;
    if (busy) *busy = 0;
    if (!arch_capturing()) {
        NSError *pe = nil; id<MTLComputePipelineState> ps = plain_cps(d, &pe);
        if (e && pe) *e = pe;
        if (arch_pkg_on()) arch_pkg_note_fallback(d, 0, 1, ps != nil, nil, pe);
        return ps;
    }
    uint64_t fk[3]; int fn = fn_ids(d, fk);
    if (!fn_claim(fk, fn, wait_ms)) {
        if (busy) { *busy = 1; return nil; }
        fn_gave_up("compute");
        NSError *pe = nil; id<MTLComputePipelineState> ps = plain_cps(d, &pe);
        if (e && pe) *e = pe;
        if (arch_pkg_on()) arch_pkg_note_fallback(d, 0, 1, ps != nil, nil, pe);
        return ps;
    }
    ser_compile_begin(); ArchEpoch *ep = ep_enter(); NSError *ce = nil;
    id<MTLComputePipelineState> ps = [ep->comp newComputePipelineStateWithDescriptor:d compilerTaskOptions:nil error:&ce];
    if (!ps && err_compiler_died(ce)) { atomic_store(&ep->crashed, 1); arch_died(ce); }
    fn_release(fk, fn);
    int full = 0;
    if (ps) { ep_key(ep, d); if (arch_pkg_on()) arch_pkg_note_entered(d, 0, 1);
              atomic_fetch_add(&g_arch_new, 1); atomic_fetch_add(&ep->cs, 1); full = atomic_fetch_add(&ep->n, 1) + 1 == g_arch_period_max; }
    ep_leave(ep); ser_compile_end();
    if (ps) { if (captured) *captured = 1; if (full) arch_flush_full(ep); return ps; }
    NSError *pe = nil; ps = plain_cps(d, &pe);
    if (e && pe) *e = pe;
    if (ps && !atomic_load(&ep->crashed)) arch_cap_failed(ep, ce, "compute"); else if (!ps && e && !*e) *e = ce;
    if (arch_pkg_on()) arch_pkg_note_fallback(d, 0, 1, ps != nil, ce, pe);
    return ps;
}
id<MTLComputePipelineState> arch_capture_cs(MTL4ComputePipelineDescriptor *d, NSError **e, int *captured) { return arch_capture_cs_try(d, e, captured, fn_wait_ms(), NULL); }
// In-process memory of stages / stage combinations that crashed MTLCompilerService under dm_sparse_off = true and compiled cleanly under false (issue #4112).
// Avoids repeating compiler deaths across variants or pairs sharing the same crashing shader in a run without an offline archive.
static os_unfair_lock g_sparse_bad_lock = OS_UNFAIR_LOCK_INIT;
nvn_hmap g_sparse_bad = {.klen = sizeof(uint64_t)};
static int sparse_stage_ids(MTL4FunctionDescriptor *f0, MTL4FunctionDescriptor *f1, MTL4FunctionDescriptor *f2, uint64_t out[4]) {
    MTL4FunctionDescriptor *fs[3] = {f0, f1, f2}; uint64_t single[3]; int n = 0;
    for (int i = 0; i < 3; i++) if (fd_sparse_off_true(fs[i])) { uint64_t id = fn_id(fs[i]); if (id) single[n++] = id; }
    if (!n) return 0;
    uint64_t comb = 0x517cc1b727220a95ull;
    for (int i = 0; i < n; i++) comb = (comb ^ single[i]) * 0x9e3779b97f4a7c15ull;
    int m = 0;
    out[m++] = comb ? comb : 1;
    for (int i = 0; i < n; i++) out[m++] = single[i];
    return m;
}
int sparse_stage_known_bad(MTL4FunctionDescriptor *f0, MTL4FunctionDescriptor *f1, MTL4FunctionDescriptor *f2) {
    uint64_t ids[4]; int m = sparse_stage_ids(f0, f1, f2, ids);
    if (!m) return 0;
    os_unfair_lock_lock(&g_sparse_bad_lock);
    int hit = 0;
    for (int i = 0; i < m && !hit; i++) hit = nvn_hm_get(&g_sparse_bad, &ids[i]) != NULL;
    os_unfair_lock_unlock(&g_sparse_bad_lock);
    return hit;
}
void sparse_stage_mark_bad(MTL4FunctionDescriptor *f0, MTL4FunctionDescriptor *f1, MTL4FunctionDescriptor *f2) {
    uint64_t ids[4]; int m = sparse_stage_ids(f0, f1, f2, ids);
    if (!m) return;
    os_unfair_lock_lock(&g_sparse_bad_lock);
    // Always record the combined stage set; only record a single stage ID when a single stage declares dm_sparse_off (so an innocent partner stage is never tainted).
    nvn_hm_put(&g_sparse_bad, &ids[0], (void *)1);
    if (m == 2) nvn_hm_put(&g_sparse_bad, &ids[1], (void *)1);
    os_unfair_lock_unlock(&g_sparse_bad_lock);
}
static void sparse_desc_stages(MTL4PipelineDescriptor *d, MTL4FunctionDescriptor *__strong out[3]) {
    out[0] = out[1] = out[2] = nil;
    if ([d isKindOfClass:MTL4RenderPipelineDescriptor.class]) {
        MTL4RenderPipelineDescriptor *r = (MTL4RenderPipelineDescriptor *)d;
        out[0] = r.vertexFunctionDescriptor; out[1] = r.fragmentFunctionDescriptor;
    } else if ([d isKindOfClass:MTL4MeshRenderPipelineDescriptor.class]) {
        MTL4MeshRenderPipelineDescriptor *m = (MTL4MeshRenderPipelineDescriptor *)d;
        out[0] = m.objectFunctionDescriptor; out[1] = m.meshFunctionDescriptor; out[2] = m.fragmentFunctionDescriptor;
    } else if ([d isKindOfClass:MTL4ComputePipelineDescriptor.class]) {
        out[0] = ((MTL4ComputePipelineDescriptor *)d).computeFunctionDescriptor;
    }
}
int sparse_desc_known_bad(MTL4PipelineDescriptor *d) {
    MTL4FunctionDescriptor *s[3]; sparse_desc_stages(d, s);
    return sparse_stage_known_bad(s[0], s[1], s[2]);
}
void sparse_desc_mark_bad(MTL4PipelineDescriptor *d) {
    MTL4FunctionDescriptor *s[3]; sparse_desc_stages(d, s);
    sparse_stage_mark_bad(s[0], s[1], s[2]);
}
static void arch_pkg_drop_superseded(MTL4PipelineDescriptor *d) {
    if (!arch_pkg_on()) return;
    uint64_t k = arch_key(d);
    if (!k) return;
    os_unfair_lock_lock(&g_pkg_lock);
    ArchPkgItem *it = g_pkg_items[@(k)];
    if (it && it->state != ARCH_PKG_WRITTEN) { it->state = ARCH_PKG_REJECTED; it->desc = nil; }
    os_unfair_lock_unlock(&g_pkg_lock);
}
static id<MTLRenderPipelineState> arch_capture_sparse_try(MTL4PipelineDescriptor *d, NSError **e, int vd, int *captured, int wait_ms, int *busy, MTL4PipelineDescriptor **fb_used) {
    if (fb_used) *fb_used = nil;
    MTL4PipelineDescriptor *fb = mtl4_desc_sparse_off_false(d);
    if (fb && sparse_desc_known_bad(d)) {
        id<MTLRenderPipelineState> ps = arch_capture_try(fb, e, vd, captured, wait_ms, busy);
        if (ps && fb_used) *fb_used = fb;
        return ps;
    }
    NSError *e1 = nil;
    id<MTLRenderPipelineState> ps = arch_capture_try(d, &e1, vd, captured, wait_ms, busy);
    if (!ps && (!busy || !*busy) && fb && err_compiler_died(e1)) {
        arch_pkg_drop_superseded(d);
        NSError *e2 = nil;
        ps = arch_capture_try(fb, &e2, vd, captured, wait_ms, busy);
        if (ps) {
            sparse_desc_mark_bad(d);
            MLOG("pipeline compiled with dm_sparse_off=false after compiler crash");
            if (fb_used) *fb_used = fb;
            return ps;
        }
        if (e) *e = e2 ?: e1;
        return nil;
    }
    if (e && e1) *e = e1;
    return ps;
}
id<MTLRenderPipelineState> arch_capture_sparse(MTL4PipelineDescriptor *d, NSError **e, int vd, int *captured) {
    return arch_capture_sparse_try(d, e, vd, captured, fn_wait_ms(), NULL, NULL);
}
static id<MTLComputePipelineState> arch_capture_cs_sparse_try(MTL4ComputePipelineDescriptor *d, NSError **e, int *captured, int wait_ms, int *busy, MTL4ComputePipelineDescriptor **fb_used) {
    if (fb_used) *fb_used = nil;
    MTL4ComputePipelineDescriptor *fb = (MTL4ComputePipelineDescriptor *)mtl4_desc_sparse_off_false(d);
    if (fb && sparse_desc_known_bad(d)) {
        id<MTLComputePipelineState> ps = arch_capture_cs_try(fb, e, captured, wait_ms, busy);
        if (ps && fb_used) *fb_used = fb;
        return ps;
    }
    NSError *e1 = nil;
    id<MTLComputePipelineState> ps = arch_capture_cs_try(d, &e1, captured, wait_ms, busy);
    if (!ps && (!busy || !*busy) && fb && err_compiler_died(e1)) {
        arch_pkg_drop_superseded(d);
        NSError *e2 = nil;
        ps = arch_capture_cs_try(fb, &e2, captured, wait_ms, busy);
        if (ps) {
            sparse_desc_mark_bad(d);
            MLOG("compute pipeline compiled with dm_sparse_off=false after compiler crash");
            if (fb_used) *fb_used = fb;
            return ps;
        }
        if (e) *e = e2 ?: e1;
        return nil;
    }
    if (e && e1) *e = e1;
    return ps;
}
static id<MTLComputePipelineState> arch_capture_cs_sparse(MTL4ComputePipelineDescriptor *d, NSError **e, int *captured) {
    return arch_capture_cs_sparse_try(d, e, captured, fn_wait_ms(), NULL, NULL);
}
// Metal opens a pipeline archive through NSData with NSDataReadingMappedIfSafe — both at newArchiveWithURL and lazily on an archive's first use in MTL4CompilerTaskOptions.lookupArchives
// (AGX Metal4To3ConversionUtility::convertBinaryArchives). Foundation counts a file on an external drive as unsafe to map and synchronously reads the whole file into heap memory for the
// run (docs/reference/memory.md). Neither Metal API offers a mapping option, so once Metal 4 archives are initialized we install a permanent NSData guard that upgrades MappedIfSafe reads
// of .mtl4a files to MappedAlways (matching internal storage and staying active for lazy lookupArchives opens during play). The game already runs from that drive; a drive pulled out ends
// it either way. If a system has no such method, the files are read as before
_Atomic(ns_read_fn) g_ns_read;
static id arch_read_mapped(id self, SEL cmd, NSString *path, NSUInteger options, NSUInteger max, NSError **err) {
    if ((options & NSDataReadingMappedIfSafe) && ([path hasSuffix:@".mtl4a"] || [path hasSuffix:@".mtl4a.tmp"]))   // .tmp: arch_trim_file's
        options = (options & ~(NSUInteger)NSDataReadingMappedIfSafe) | NSDataReadingMappedAlways;
    ns_read_fn orig = atomic_load_explicit(&g_ns_read, memory_order_acquire);
    return orig(self, cmd, path, options, max, err);
}
static Method arch_read_method(void) { return class_getInstanceMethod([NSData class], sel_registerName("initWithContentsOfFile:options:maxLength:error:")); }
static void arch_map_install(void) {
    static dispatch_once_t once;
    dispatch_once(&once, ^{
        Method m = arch_read_method();
        if (!m) return;
        IMP orig = method_getImplementation(m);
        if (!orig || orig == (IMP)arch_read_mapped) return;
        atomic_store_explicit(&g_ns_read, (ns_read_fn)orig, memory_order_release);
        (void)method_setImplementation(m, (IMP)arch_read_mapped);
    });
}
id<MTL4Compiler> g_arch_warm_comp;
static dispatch_queue_t g_arch_warm_hi_q, g_arch_warm_bg_q;
static MTL4ComputePipelineDescriptor *arch_warm_desc(id<MTL4Compiler> comp) {
    static MTL4ComputePipelineDescriptor *desc;
    static dispatch_once_t once;
    dispatch_once(&once, ^{
        if (!g_dev || !comp || ![(id)g_dev respondsToSelector:@selector(newLibraryWithSource:options:error:)]) return;
        MTLCompileOptions *co = [MTLCompileOptions new];
        co.languageVersion = MTLLanguageVersion4_0;
        id<MTLLibrary> lib = [g_dev newLibraryWithSource:@"#include <metal_stdlib>\nkernel void dm_arch_warm() {}\n" options:co error:nil];
        if (!lib) return;
        MTL4LibraryFunctionDescriptor *fn = [MTL4LibraryFunctionDescriptor new];
        fn.library = lib; fn.name = @"dm_arch_warm";
        MTL4ComputePipelineDescriptor *d = [MTL4ComputePipelineDescriptor new];
        d.computeFunctionDescriptor = fn;
        // Pre-warm the 1-instruction dummy kernel once without lookupArchives so subsequent per-archive calls only run convertBinaryArchives.
        plain_compile_begin();
        id ps = [comp newComputePipelineStateWithDescriptor:d compilerTaskOptions:nil error:nil];
        plain_compile_end();
        if (ps) desc = d;
    });
    return desc;
}
static void arch_warm_queues_init(void) {
    static dispatch_once_t once;
    dispatch_once(&once, ^{
        g_arch_warm_hi_q = dispatch_queue_create("dm.nvn.arch-warm-hi", dispatch_queue_attr_make_with_qos_class(DISPATCH_QUEUE_SERIAL, QOS_CLASS_USER_INITIATED, 0));
        g_arch_warm_bg_q = dispatch_queue_create("dm.nvn.arch-warm-bg", dispatch_queue_attr_make_with_qos_class(DISPATCH_QUEUE_SERIAL, QOS_CLASS_BACKGROUND, 0));
    });
}
void arch_warm_one(id<MTL4Archive> a, ArchCompat *c) {
    id<MTL4Compiler> comp = g_arch_warm_comp ?: g_comp4;
    if (!a || !c || !comp || c->no_fast || atomic_load(&g_warm_stop)) return;
    if (atomic_load_explicit(&c->opened, memory_order_acquire)) return;
    if (atomic_load_explicit(&c->state, memory_order_acquire) != 1) return;
    int how = arch_fast_begin(c);
    if (how != ARCH_FAST_LOCKED) return;
    MTL4ComputePipelineDescriptor *d = arch_warm_desc(comp);
    if (!d || atomic_load(&g_warm_stop)) { arch_fast_end(c, how, 0); return; }
    MTL4CompilerTaskOptions *opts = [MTL4CompilerTaskOptions new];
    opts.lookupArchives = @[a];
    plain_compile_begin();
    id ps = [comp newComputePipelineStateWithDescriptor:d compilerTaskOptions:opts error:nil];
    plain_compile_end();
    arch_fast_end(c, how, ps != nil);
}
void arch_warm_kick(id<MTL4Archive> a, ArchCompat *c, int hi) {
    if (!a || !c || c->no_fast || g_pre_tool || atomic_load(&g_warm_stop)) return;
    if (!(g_arch_warm_comp ?: g_comp4)) return;
    if (atomic_load_explicit(&c->opened, memory_order_acquire)) return;
    if (atomic_load_explicit(&c->state, memory_order_acquire) != 1) return;
    int bit = hi ? 2 : 1;
    if (atomic_fetch_or_explicit(&c->warming, bit, memory_order_acq_rel) & bit) return;
    arch_warm_queues_init();
    dispatch_async(hi ? g_arch_warm_hi_q : g_arch_warm_bg_q, ^{ @autoreleasepool { arch_warm_one(a, c); } });
}
static void arch_warm_bg_all(int bundles_only) {
    if (g_pre_tool || !(g_arch_warm_comp ?: g_comp4) || atomic_load(&g_warm_stop)) return;
    for (id<MTL4Archive> a in g_arch_bundles) {
        ArchCompat *c = objc_getAssociatedObject(a, &g_arch_compat_tag);
        if (c && atomic_load_explicit(&c->state, memory_order_acquire) == 1) arch_warm_kick(a, c, 1);
    }
    if (bundles_only) return;
#if !TARGET_OS_IPHONE
    // On macOS, proactively warm verified prewarm and device archives at background QoS (throttled I/O)
    // so later area entries hit c->opened == 1 without stalling on convertBinaryArchives (~0.3 ms/MB, +0 MB VA).
    // On iOS, warm lazily on demand to preserve RAM headroom.
    for (id<MTL4Archive> a in g_prewarm_open) {
        ArchCompat *c = objc_getAssociatedObject(a, &g_arch_compat_tag);
        if (c && atomic_load_explicit(&c->state, memory_order_acquire) == 1) arch_warm_kick(a, c, 0);
    }
    for (id<MTL4Archive> a in g_arch_ixf) {
        ArchCompat *c = objc_getAssociatedObject(a, &g_arch_compat_tag);
        if (c && atomic_load_explicit(&c->state, memory_order_acquire) == 1) arch_warm_kick(a, c, 0);
    }
#endif
}
void arch_warm_drain(void) {
    if (g_arch_warm_hi_q) dispatch_sync(g_arch_warm_hi_q, ^{});
    if (g_arch_warm_bg_q) dispatch_sync(g_arch_warm_bg_q, ^{});
}
static void pso4_init_once(void) {
        if (!pso4_on()) return;
        if (![(id)g_dev respondsToSelector:@selector(newCompilerWithDescriptor:error:)]) {
            MLOG("render pipelines through the MTLDevice: device does not support the Metal 4 compiler");
            return;
        }
        const char *e = getenv("DM_PSO_ARCHIVE"); NSString *user = pso_user_path();
        g_arch_dir = e && !strcmp(e, "off") ? nil : e && *e ? @(e) : user ? [user.stringByDeletingLastPathComponent stringByAppendingPathComponent:@"pso_archive"] : nil;
        ArchPlan *plan = arch_plan(g_arch_dir);
        if (!arch_admit(plan, g_arch_dir)) { g_arch_dir = nil; return; }   // no compiler also selects the normal render / compute fallback and disables hybrids and prebuild
        NSMutableArray<id<MTL4Archive>> *arch = [NSMutableArray array], *archp = [NSMutableArray array];
        arch_compat_load();
        arch_map_install();   // every .mtl4a archive open (startup, adopt, and lazy lookupArchives) asks for MappedAlways
        pso_bundle_open(archp, plan);   // first: it holds every pair's base
        pso_bundle_open_prewarm(arch, plan);   // then the prewarm lists' pipelines made at build time (the prebuild tool's bundle form, --prebake), before the device's files
        if (g_arch_dir) {
            if ([NSFileManager.defaultManager fileExistsAtPath:g_arch_dir]) arch_exclude_backup(g_arch_dir);
            g_arch_q = dispatch_queue_create("dm.nvn.pso-archive", dispatch_queue_attr_make_with_qos_class(DISPATCH_QUEUE_SERIAL, QOS_CLASS_UTILITY, 0));
            g_arch_pending = dispatch_group_create();
            NSString *gd = nvn_gpuarchiver_app_dir();
            if (gd) {   // before the first serializer (ep_new below): this run's folder is never among them
                static int lock_fd;
                NSArray<NVNGPUArchiverFolder *> *old = nvn_gpuarchiver_claim(gd, &lock_fd);
                if (!old && lock_fd < 0) MLOG("[RED] pipeline archive: no lock beside %s: Metal's build folders there are left alone this run, and this run's may go with another copy's start", gd.UTF8String);
                else if (!old) MLOG("pipeline archive: another copy of this app is running: Metal's build folders in %s are left alone", gd.UTF8String);
                if (old.count) dispatch_async(dispatch_get_global_queue(QOS_CLASS_UTILITY, 0), ^{
                    uint64_t t0 = bp_now(); int n = nvn_gpuarchiver_remove(gd, old);
                    MLOG("pipeline archive: %d of %lu of Metal's build folders left by earlier runs removed from %s in %.1f s", n, (unsigned long)old.count, gd.UTF8String, (bp_now() - t0) / 1e9);
                });
            }
            uint64_t t0 = bp_now(); unsigned long long bytes = 0;
            // A write a stopped run left (arch_write_file writes <file>.mtl4a.tmp and renames it once its index is written; the graceful exit's hard deadline can end the
            // process inside the write). Nothing writes the folder yet
            for (NSString *f in [NSFileManager.defaultManager contentsOfDirectoryAtPath:g_arch_dir error:nil])
                if ([f hasSuffix:@".mtl4a.tmp"]) { [NSFileManager.defaultManager removeItemAtPath:[g_arch_dir stringByAppendingPathComponent:f] error:nil]; MLOG("pipeline archive: %s removed (a write a stopped run left)", f.UTF8String); }
            NSMutableArray<NSString *> *runf = [NSMutableArray array];
            NSArray<NSString *> *all = [NSFileManager.defaultManager contentsOfDirectoryAtPath:g_arch_dir error:nil]; NSSet<NSString *> *present = [NSSet setWithArray:all ?: @[]];
            NSArray<NSString *> *names = plan->run;   // newest first: the first index naming a key holds it
            for (NSString *n in all) if ([n hasSuffix:@".keys"] && ![present containsObject:[n.stringByDeletingPathExtension stringByAppendingString:@".mtl4a"]])
                unlink([g_arch_dir stringByAppendingPathComponent:n].fileSystemRepresentation);   // an index whose file was never renamed into place (arch_write_file)
            // A file indexed by library file names (arch_keys_old): its index promises it complete, so only a key it names leads to it, and none does now. Kept, it would be opened at
            // every start and never asked; read as unindexed instead, every lookup that misses would ask it. So it goes, and its bases are built again once, into indexed files; a
            // prebuild file going takes the prebuild's stamp (prebuilt.tsv) with it, so the prebuild runs again instead of leaving its bases to the draws
            NSMutableArray<NSString *> *keep = [NSMutableArray array]; int nold = 0, pold = 0;
            for (NSString *n in names) {
                NSString *p = [g_arch_dir stringByAppendingPathComponent:n];
                if (!arch_keys_old(arch_keys_path(p))) { [keep addObject:n]; continue; }
                arch_retire(p); nold++; pold += [n hasPrefix:@"p"];
            }
            if (pold) unlink([g_arch_dir stringByAppendingPathComponent:@"prebuilt.tsv"].fileSystemRepresentation);
            if (nold) MLOG("pipeline archive: %d files indexed by library file names moved out (%d of them the prebuild's): their bases are built again once", nold, pold);
            names = keep;
            // each file with its index, in parallel: opening one takes about 15 ms (Breath of the Wild: 52 files in 715 ms, 78 in 1.2 s, one at a time)
            NSUInteger nn = names.count; NSMutableArray *opened = [NSMutableArray arrayWithCapacity:nn], *ixs = [NSMutableArray arrayWithCapacity:nn], *why = [NSMutableArray arrayWithCapacity:nn];
            for (NSUInteger i = 0; i < nn; i++) { [opened addObject:NSNull.null]; [ixs addObject:NSNull.null]; [why addObject:NSNull.null]; }
            dispatch_apply(nn, dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^(size_t i) { @autoreleasepool {
                NSString *p = [g_arch_dir stringByAppendingPathComponent:names[i]]; NSError *ae = nil; int complete = 0;
                id<MTL4Archive> a = arch_open(p, &ae);
                NSData *keys = a ? arch_keys_read(arch_keys_path(p), &complete) : nil;
                @synchronized (opened) {
                    if (a) opened[i] = a;
                    if (keys) ixs[i] = @[keys, @(complete)];
                    if (ae) why[i] = ae.localizedDescription ?: @"";
                }
            } });
            NSMutableArray<id<MTL4Archive>> *ixf = [NSMutableArray array], *run = [NSMutableArray array]; int nopen = 0, np = 0, nidx = 0; unsigned long nkeys = 0;
            NSMutableArray<ArchUse *> *use = [NSMutableArray array];
            g_arch_opened = [NSMutableSet set];
            for (NSUInteger i = 0; i < nn; i++) {
                NSString *n = names[i], *p = [g_arch_dir stringByAppendingPathComponent:n]; int pf = [n hasPrefix:@"p"];
                g_arch_seq = MAX(g_arch_seq, [n substringFromIndex:pf].intValue + 1);
                if (opened[i] == NSNull.null) {
                    // never usable again on this system (an archive opens only on the major OS version it was made for): removed, as the old indexes are above; a
                    // prebuild file takes the prebuild's stamp with it, or the prebuild is skipped and its bases are left to the draws (about 0.3 s each on the submit thread, M1 Pro)
                    MLOG("[RED] pipeline archive file %s not usable (%s): moved out, its bases are built again", p.UTF8String, why[i] != NSNull.null ? [why[i] UTF8String] : "not a pipeline archive");
                    arch_retire(p);
                    if (pf) unlink([g_arch_dir stringByAppendingPathComponent:@"prebuilt.tsv"].fileSystemRepresentation);
                    continue;
                }
                id<MTL4Archive> a = opened[i]; NSArray *ix = ixs[i] != NSNull.null ? ixs[i] : nil;
                [g_arch_opened addObject:p];
                ArchUse *u = [ArchUse new]; u->path = p; u->a = a; u->pf = pf; objc_setAssociatedObject(a, &g_arch_use_tag, u, OBJC_ASSOCIATION_RETAIN_NONATOMIC); [use addObject:u];
                if (ix) u->keys = [ix[0] length] / sizeof(uint64_t);
                uint64_t fsz = [[NSFileManager.defaultManager attributesOfItemAtPath:p error:nil] fileSize];
                bytes += fsz;
                nopen++; np += pf; nidx += ix != nil;
                if (!pf) { [runf addObject:p]; [run addObject:a]; }
                if (!ix) { [pf ? archp : arch addObject:a]; continue; }
                arch_compat_attach(a, n, fsz, 0);
                NSData *keys = ix[0]; const uint64_t *kv = keys.bytes; NSUInteger nk = keys.length / sizeof(uint64_t);
                for (NSUInteger j = 0; j < nk; j++) if (!nvn_hm_get(&g_arch_ix, &kv[j])) { nvn_hm_put(&g_arch_ix, &kv[j], (__bridge void *)a); nkeys++; }   // newest first: the first holds it
                if ([ix[1] intValue]) [ixf addObject:a]; else [pf ? archp : arch addObject:a];   // an incomplete index: its pipelines with no key are looked for in it
            }
            g_arch_ixf = ixf; g_arch_run = run; g_arch_use = use;
            arch_compact_pick(runf);
            MLOG("pipeline archive %s: %d files (%d of bases without a vertex layout, %d with an index of %lu pipelines), %.1f MB, opened in %.1f ms", g_arch_dir.UTF8String,
                 nopen, np, nidx, nkeys, bytes / 1048576.0, (bp_now() - t0) / 1e6);
        }
        g_arch4 = arch; g_arch4p = archp;
        NSError *ce = nil; g_comp4 = [g_dev newCompilerWithDescriptor:[MTL4CompilerDescriptor new] error:&ce];
        if (g_comp4) g_arch_warm_comp = g_comp4;
        if (!g_comp4) MLOG("[RED] no Metal 4 compiler (%s): render pipelines are built through the MTLDevice", ce.localizedDescription.UTF8String ?: "no error reported");
        else if (g_arch_dir) {
            g_ep = ep_new();
            atomic_store(&g_ep_t0, bp_now());
            if (g_ep) {
                atexit(arch_at_exit);   // what is not written yet, written at quit (mtl_arch_save)
                atomic_store(&g_arch_cap, 1);
            } else MLOG("[RED] pipeline archive: could not initialize capture into %s", g_arch_dir.UTF8String);
        }
        if (g_comp4) MLOG("Metal 4 render pipeline compiler selected (pipeline archive captures %s, Metal cannot capture GPU frames in this run)",
                          g_arch_cap ? "enabled" : "disabled");
        // Start warming verified bundled pair/compute archives off the submit thread while arch_open's pages are hot (#4007).
        if (g_comp4 && !g_pre_tool) arch_warm_bg_all(1);
}
void pso4_init(void) {
    static dispatch_once_t once;
    dispatch_once(&once, ^{
        // Opening the pipeline archives can take seconds on a slow external disk even with DM_PSO_PREPARE=0 or no prewarm list: hold guest clock reads (reason 4, hle_os.c)
        int freeze = !g_pre_tool;
        if (freeze) nvn_pso_clock_freeze(4, 1);
        pso4_init_once();
        if (freeze) nvn_pso_clock_freeze(4, 0);
    });
}
int pso4_compiler(void) { pso4_init(); return g_comp4 != nil; }   // render pipelines go through the Metal 4 compiler (fn_spec)
// Compute pipelines from the archive bundled with the app: it holds one per compute shader of the shader map and of the prewarm list's C rows (pso_offline.py), made from <key>_b's
// function alone. A compute pipeline depends on nothing else here: the MTLDevice builds it from the function (newComputePipelineStateWithFunction, no threadgroup size or other
// option; the dispatch gives the threadgroup size), so the lookup names the function alone too, by the descriptor shader_load noted (fn4_note). One the bundle does not hold
// (no bundle, a shader outside the map, an OS update that dropped the bundle's binaries) is looked up in this device's own archive files; on a miss it is built through the
// MTLDevice as before, and compiled again through the Metal 4 compiler into the current flush period on a background queue (arch_harvest), so the next start takes it from the
// file that period writes: the MTLDevice's build is the one the system's shader cache serves, the capture compiles it whole (Star Fox's first 5 at its title: 1.2 ms in all
// through the MTLDevice, 95 ms through the capture), so the dispatch never waits for the capture. Before, such a pipeline was built again at every start, and in full at each
// one after the system's shader cache dropped it. A function with constants is looked up and captured by its specialized descriptor (fn_spec; fn_off's, without the border corrections,
// which pso_offline.py builds into the bundle), and built through the MTLDevice from the specialization fn_dev makes. Not looked up and not captured: the embedded kernels, which have no
// note. A miss costs a lookup of a fraction of a millisecond per file. g_cps_arch, g_cps_run, g_cps_built: compute pipelines taken from the
// bundle, from this device's files, built (the prewarm's last lines); g_cps_look_ns, g_cps_build_ns: the time looking up, building
_Atomic uint64_t g_cps_arch, g_cps_run, g_cps_built, g_cps_look_ns, g_cps_build_ns;
static void arch_note_new(void);
dispatch_queue_t arch_harvest_q(void) {   // one capture at a time, at utility QoS: a network shader's compile can take seconds, beside the game's frames
    static dispatch_queue_t q; static dispatch_once_t once;
    dispatch_once(&once, ^{ q = dispatch_queue_create("dm.nvn.arch-harvest", dispatch_queue_attr_make_with_qos_class(DISPATCH_QUEUE_SERIAL, QOS_CLASS_UTILITY, 0)); });
    return q;
}
// d into the flush period, in the background: a compute pipeline (cps_new) or a native mesh pipeline (mtk_build), which the MTLDevice built for its first use; compact: a
// compaction's capture of a pipeline the prewarm took from an old file (as pso_build's bases)
void arch_harvest(MTL4PipelineDescriptor *d, int compact) {
    if (!d) return;
    if (!arch_capturing()) { if (compact) g_compact_bad = 1; return; }
    if (compact) atomic_fetch_add(&g_compact_harvests, 1);
    dispatch_async(arch_harvest_q(), ^{ @autoreleasepool {
        NSError *ce = nil; int cap = 0, compute = [d isKindOfClass:MTL4ComputePipelineDescriptor.class];
        id ps = compute ? (id)arch_capture_cs_sparse((MTL4ComputePipelineDescriptor *)d, &ce, &cap) : (id)arch_capture_sparse(d, &ce, 0, &cap);
        if (cap) { if (compact) g_compacted++; arch_note_new(); }
        else if (compact) g_compact_bad = 1;
        if (!ps) {
            MTL4FunctionDescriptor *fd = compute ? ((MTL4ComputePipelineDescriptor *)d).computeFunctionDescriptor : ((MTL4MeshRenderPipelineDescriptor *)d).meshFunctionDescriptor;
            if ([fd isKindOfClass:MTL4SpecializedFunctionDescriptor.class]) fd = ((MTL4SpecializedFunctionDescriptor *)fd).functionDescriptor;
            MLOG("[RED] %s pipeline %s: the Metal 4 compiler refused it (%s): not kept in the pipeline archive", compute ? "compute" : "task / mesh",
                 [fd isKindOfClass:MTL4LibraryFunctionDescriptor.class] ? ((MTL4LibraryFunctionDescriptor *)fd).name.UTF8String : "(unnamed)", ce ? ce.localizedDescription.UTF8String : "no error given");
        }
        // the prewarm's last recapture, after the prewarm: the flush that closes the compaction (warm_finish's held back while this was queued)
        if (compact && atomic_fetch_sub(&g_compact_harvests, 1) == 1 && !atomic_load(&g_warm_running)) arch_flush_from(nil);
    } });
}
// Waits until every capture queued on the harvest queue so far has joined its period (a marker behind them on that serial queue: captures queued later are not waited for, so
// draws that keep building pipelines cannot hold the wait), at most until until. Non-zero when it timed out. A waiting flush (arch_flush_wait, mtl_arch_save) calls it before it
// hands the period over: a capture still queued then joined the next period, which no one wrote before the process ended. In the prebuild tool's bundle form that left the C and M
// rows' captures out of the bundle and wrote them at exit, where their pipelines script crashed the tool in Metal's serializer and the NSP script dropped all the tool's files
// (Ocarina of Time, GitHub issue #2498); a quitting game lost them and compiled them again at the next start
long arch_harvest_wait(dispatch_time_t until) {
    dispatch_block_t mark = dispatch_block_create(0, ^{});
    dispatch_async(arch_harvest_q(), mark);
    return dispatch_block_wait(mark, until);
}
// A function the border corrections' constant specializes: its compute pipeline is in the bundle and the archive by that descriptor. Any other function with constants is built
// from fn_dev's specialization and is not looked up or captured
int fd_host_fc(MTL4FunctionDescriptor *fd) {
    if (![fd isKindOfClass:MTL4SpecializedFunctionDescriptor.class]) return 0;
    MTL4FunctionDescriptor *ld = ((MTL4SpecializedFunctionDescriptor *)fd).functionDescriptor;
    if (![ld isKindOfClass:MTL4LibraryFunctionDescriptor.class]) return 0;
    MTL4LibraryFunctionDescriptor *l = (MTL4LibraryFunctionDescriptor *)ld;
    // NOLINTNEXTLINE(clang-analyzer-nullability.NullablePassedToNonnull): the descriptor's name is set when it is made (fn4_note refuses a nil name, pre_fn takes the name its function was made from) and never changed
    NSDictionary *fc = [l.library newFunctionWithName:l.name].functionConstantsDictionary;
    uint32_t hm = fc_host_mask(fc);
    return hm != 0 && !(hm & (FC_HOST_OTHER | FC_HOST_BIAS_Z0));
}
id<MTLComputePipelineState> cps_new_b_sb(id<MTLFunction> f, int off, uint32_t sb_mask, NSError **e, int *archived_out) {   // off: without the border corrections (fn_off), the common dispatch's; sb_mask: per-binding dm_sb_fits bitmask
    if (archived_out) *archived_out = 0;
    pso4_init();
    MTL4FunctionDescriptor *fd = fn4_of_b_sb(f, off, sb_mask); MTL4ComputePipelineDescriptor *d = nil; id<MTLComputePipelineState> ps = nil; uint64_t t0 = bp_now();
    MTL4PipelineDescriptor *fb_used = nil;
    if ([fd isKindOfClass:MTL4LibraryFunctionDescriptor.class] || fd_host_fc(fd)) {   // a specialized one: fn_spec's or fn_off's, of a function with only host-specialized constants (pso_offline.py HOST_CONSTANTS)
        d = [MTL4ComputePipelineDescriptor new]; d.computeFunctionDescriptor = fd;
        int from_run = 0, from_bundle = 0;
        if ((ps = arch_lookup_sparse_ex(d, 1, &from_run, &from_bundle, &fb_used))) {
            atomic_fetch_add(from_bundle ? &g_cps_arch : &g_cps_run, 1);
            int compacting = from_run && g_compact_enabled && atomic_load(&g_warm_running);
            if (compacting) arch_harvest(fb_used ?: d, 1);
            if (archived_out && !compacting) *archived_out = 1;
        } else if (g_arch_bundles.count) {
            ps = bundle_compute_unindexed(d);
            if (!ps) {
                MTL4ComputePipelineDescriptor *fb = (MTL4ComputePipelineDescriptor *)mtl4_desc_sparse_off_false(d);
                if (fb) ps = bundle_compute_unindexed(fb);
            }
            if (ps) { atomic_fetch_add(&g_cps_arch, 1); if (archived_out) *archived_out = 1; }
        }
        atomic_fetch_add(&g_cps_look_ns, bp_now() - t0);
        if (ps) return ps;
    }
    uint64_t t1 = bp_now();
    if (g_pre_tool && g_comp4 && d) {
        // The prebuild tool keeps nothing and only wants the archive capture: capture directly on the worker thread instead
        // of compiling via MTLDevice (dev_cps, a plain compile) and then compiling a second time serially on arch_harvest_q.
        ps = arch_capture_cs_sparse(d, e, NULL);
        if (ps) { atomic_fetch_add(&g_cps_built, 1); atomic_fetch_add(&g_cps_build_ns, bp_now() - t1); }
        return ps;
    }
    int has_sp = (off & FN_OFF_SPARSE) && fd_sparse_off_true(fd);
    MTL4ComputePipelineDescriptor *d_fb = d ? (MTL4ComputePipelineDescriptor *)mtl4_desc_sparse_off_false(d) : nil;
    if (has_sp && sparse_stage_known_bad(fd, nil, nil)) {
        ps = dev_cps(fn_dev_b_sb(f, off & ~FN_OFF_SPARSE, sb_mask), e);
        if (ps) { atomic_fetch_add(&g_cps_built, 1); atomic_fetch_add(&g_cps_build_ns, bp_now() - t1); arch_harvest(d_fb ?: d, 0); }
        return ps;
    }
    NSError *e1 = nil;
    ps = dev_cps(fn_dev_b_sb(f, off, sb_mask), &e1);
    if (!ps && has_sp && err_compiler_died(e1)) {
        NSError *e2 = nil;
        ps = dev_cps(fn_dev_b_sb(f, off & ~FN_OFF_SPARSE, sb_mask), &e2);
        if (ps) {
            sparse_stage_mark_bad(fd, nil, nil);
            MLOG("compute pipeline compiled with dm_sparse_off=false after compiler crash");
            atomic_fetch_add(&g_cps_built, 1); atomic_fetch_add(&g_cps_build_ns, bp_now() - t1); arch_harvest(d_fb ?: d, 0);
            return ps;
        }
        if (e) *e = e2 ?: e1;
        return nil;
    }
    if (e && e1) *e = e1;
    if (ps) { atomic_fetch_add(&g_cps_built, 1); atomic_fetch_add(&g_cps_build_ns, bp_now() - t1); arch_harvest(d, 0); }
    return ps;
}
static id<MTLComputePipelineState> cps_new_b_a(id<MTLFunction> f, int off, NSError **e, int *archived_out) { return cps_new_b_sb(f, off, (off & FN_OFF_SB) ? 0xFFFFFFFFu : 0u, e, archived_out); }
id<MTLComputePipelineState> cps_new_b(id<MTLFunction> f, int off, NSError **e) { return cps_new_b_a(f, off, e, NULL); }
id<MTLComputePipelineState> cps_new(id<MTLFunction> f, NSError **e) { return cps_new_b(f, 0, e); }
id<MTLComputePipelineState> cps_new_rt_vft(NvShader *shader, NSString *name, NSArray *visNames, NSIndexSet *want,
                                                  NSMutableArray *binsCache, id<MTLComputePipelineState> __strong *baseCpsIO,
                                                  id<MTLVisibleFunctionTable> __strong *outVft, NSError **error) {
    id<MTLLibrary> vlib = shader->ulib;
    if (!vlib) {
        if (error) *error = [NSError errorWithDomain:@"dmsh.rt" code:1 userInfo:@{NSLocalizedDescriptionKey: @"visible_functions without backing MTLLibrary"}];
        return nil;
    }
    NSUInteger vcount = visNames.count;
    while (binsCache.count < vcount) [binsCache addObject:(id)[NSNull null]];
    NSMutableArray<NSNumber *> *todo = [NSMutableArray array];
    [want enumerateIndexesUsingBlock:^(NSUInteger vi, BOOL *stop) {
        (void)stop;
        if (vi < vcount && binsCache[vi] == (id)[NSNull null]) [todo addObject:@(vi)];
    }];
    if (!todo.count && outVft && *outVft && baseCpsIO && *baseCpsIO) return nil;
    __block NSError *visErr = nil;
    __block NSString *visBadName = nil;
    BOOL gmemWide = atomic_load_explicit(&g_gmem_need_radix, memory_order_relaxed) != 0;
    uint64_t vt0 = bp_now();
    if (todo.count) {
        dispatch_apply(todo.count, dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^(size_t ti) {
            @autoreleasepool {
                NSUInteger vi = todo[ti].unsignedIntegerValue;
                id vnObj = visNames[vi];
                if (![vnObj isKindOfClass:NSString.class]) {
                    @synchronized(binsCache) { if (!visBadName) visBadName = @"<non-string>"; }
                    return;
                }
                NSString *vn = vnObj;
                id<MTLFunction> rawFn = [vlib newFunctionWithName:vn];
                if (!rawFn) {
                    @synchronized(binsCache) { if (!visBadName) visBadName = vn; }
                    return;
                }
                MTLFunctionDescriptor *fd = [MTLFunctionDescriptor functionDescriptor];
                fd.name = vn;
                fd.options = MTLFunctionOptionCompileToBinary;
                NSDictionary *fc = rawFn.functionConstantsDictionary;
                if (fc.count) {
                    uint32_t hm = fc_host_mask(fc);
                    MTLFunctionConstantValues *cv = [MTLFunctionConstantValues new];
                    if (hm & FC_HOST_BZ) fc_set_uint(cv, DMSH_BLEND_ZERO_FC, DMSH_BLEND_FC_DYNAMIC);
                    if (hm & FC_HOST_ROP) fc_set_uint(cv, DMSH_BLEND_ROUND_FC, DMSH_BLEND_FC_DYNAMIC);
                    if (hm & FC_HOST_BIAS_Z0) fc_set_bool(cv, DMSH_BIAS_Z0_FC, NO);
                    if (hm & FC_HOST_POOL_MARK) fc_set_bool(cv, DMSH_POOL_MARK_FC, NO);
                    if (hm & FC_HOST_SPARSE) fc_set_bool(cv, DMSH_SPARSE_OFF_FC, NO);
                    if (hm & FC_HOST_SB_FITS) fc_set_uint(cv, DMSH_SB_FITS_FC, 0u);
                    if (hm & FC_HOST_GMEM_WIDE) fc_set_bool(cv, DMSH_GMEM_WIDE_FC, gmemWide);
                    fc_set_mwa(cv, fc);
                    fd.constantValues = cv;
                }
                NSError *fe = nil;
                id<MTLFunction> bf = [vlib newFunctionWithDescriptor:fd error:&fe];
                @synchronized(binsCache) {
                    if (bf) binsCache[vi] = bf;
                    else if (!visBadName) { visBadName = vn; visErr = fe; }
                }
            }
        });
    }
    if (visBadName) {
        if (error) *error = visErr ?: [NSError errorWithDomain:@"dmsh.rt" code:2 userInfo:@{NSLocalizedDescriptionKey: [NSString stringWithFormat:@"visible function %@ not found", visBadName]}];
        return nil;
    }
    id<MTLComputePipelineState> baseCps = baseCpsIO ? *baseCpsIO : nil;
    if (!baseCps) {
        MTLComputePipelineDescriptor *baseDesc = [MTLComputePipelineDescriptor new];
        baseDesc.computeFunction = fn_dev(shader->fn);
        baseDesc.supportAddingBinaryFunctions = YES;
        baseCps = [g_dev newComputePipelineStateWithDescriptor:baseDesc options:0 reflection:nil error:error];
        if (!baseCps) return nil;
        if (baseCpsIO) *baseCpsIO = baseCps;
    }
    NSMutableArray<id<MTLFunction>> *activeBins = [NSMutableArray array];
    for (NSUInteger vi = 0; vi < vcount; vi++) {
        if (binsCache[vi] != (id)[NSNull null]) [activeBins addObject:binsCache[vi]];
    }
    id<MTLComputePipelineState> ps = activeBins.count
        ? [baseCps newComputePipelineStateWithAdditionalBinaryFunctions:activeBins error:error]
        : baseCps;
    if (!ps) return nil;
    MTLVisibleFunctionTableDescriptor *vtd = [MTLVisibleFunctionTableDescriptor visibleFunctionTableDescriptor];
    vtd.functionCount = vcount;
    id<MTLVisibleFunctionTable> vft = [ps newVisibleFunctionTableWithDescriptor:vtd];
    if (!vft) {
        if (error) *error = [NSError errorWithDomain:@"dmsh.rt" code:3 userInfo:@{NSLocalizedDescriptionKey: @"could not create visible function table"}];
        return nil;
    }
    for (NSUInteger vi = 0; vi < vcount; vi++) {
        if (binsCache[vi] != (id)[NSNull null]) [vft setFunction:[ps functionHandleWithFunction:binsCache[vi]] atIndex:vi];
    }
    res_add(vft);
    if (outVft) *outVft = vft;
    MLOG("ray tracing: compiled %lu/%lu visible entry functions for %s in %.2fs", (unsigned long)todo.count, (unsigned long)vcount, name.UTF8String, (double)(bp_now() - vt0) / 1e9);
    return ps;
}
// Writes one or a wave of completed flush periods as the next archive file(s), on g_arch_q once every compile in each period has returned
void arch_compact_finish(void);
static void arch_finish_epoch(ArchEpoch *ep) {
    if (ep->compacting && atomic_fetch_sub(&g_compact_periods, 1) == 1 && atomic_load(&g_compact_closed)) arch_compact_finish();   // the compaction's last period to be written
    dispatch_group_leave(g_arch_pending);
}
// Puts a copy without the shader bitcode (arch_trim: 84% of Ocarina of Time's archive) in place of path, a file the period just published, once the copy has proved itself: it is a sound
// container, Metal opens it, and it gives probe—a pipeline the period captured—both directly from the MTL4Archive (proving it is in the file without compiling) and through the plain
// compiler's lookupArchives (proving convertBinaryArchives / MTLBinaryArchive accepts the copy before arch_compat_note trusts it). Any doubt keeps the whole file, which works the same
// and is only larger, and so does a run cut short here. No capture may go through lookupArchives: over a trimmed file it crashes the process. Called after ser_end: no compile waits for it
int g_arch_trim = -1;   // first asked before this run writes a marker of its own
int arch_trim_on(void) {   // the Mac only: no iPhone has opened a trimmed file yet (pso_offline.py trim_state has the same condition)
    if (g_arch_trim < 0) {
        const char *e = getenv("DM_PSO_ARCH_TRIM"); g_arch_trim = TARGET_OS_OSX && !(e && !strcmp(e, "0"));
        if (g_arch_trim && arch_mark_left(arch_trim_marker(), arch_trim_stamp())) { g_arch_trim = 0; MLOG("[RED] pipeline archive: a run ended while Metal tried a trimmed copy on this system build: new files keep their shader bitcode"); }
    }
    return g_arch_trim;
}
static void arch_trim_file(NSString *path, MTL4PipelineDescriptor *probe) {
    if (!arch_trim_on()) return;
    NSString *cut = [path.stringByDeletingPathExtension stringByAppendingString:@"-trim.mtl4a.tmp"];   // a name the next start removes when this run is stopped here
    const char *why = probe ? arch_trim(path.fileSystemRepresentation, cut.fileSystemRepresentation) : "no pipeline to try it with";
    if (!why) {
        arch_mark_at(1, 1);
        id<MTL4Archive> a = arch_open(cut, nil); id<MTLFunction> keep[3] = {nil, nil, nil}; id ps = nil, ps2 = nil;
        if (a && arch_prep_desc(probe, keep)) {
            int compute = [probe isKindOfClass:MTL4ComputePipelineDescriptor.class];
            ps = compute ? (id)[a newComputePipelineStateWithDescriptor:(MTL4ComputePipelineDescriptor *)probe error:nil]
                         : (id)[a newRenderPipelineStateWithDescriptor:probe error:nil];
            id<MTL4Compiler> comp = g_arch_warm_comp ?: g_comp4;
            if (ps && comp) {
                MTL4CompilerTaskOptions *opts = [MTL4CompilerTaskOptions new]; opts.lookupArchives = @[a];
                NSError *le = nil;
                plain_compile_begin();
                ps2 = compute ? (id)[comp newComputePipelineStateWithDescriptor:(MTL4ComputePipelineDescriptor *)probe compilerTaskOptions:opts error:&le]
                              : (id)[comp newRenderPipelineStateWithDescriptor:probe compilerTaskOptions:opts error:&le];
                plain_compile_end();
                if (!ps2) arch_died(le);
            } else ps2 = ps;
        }
        arch_mark_at(1, 0);
        if (!ps) why = a ? "a pipeline is not found without it" : "Metal does not open the copy";
        else if (!ps2) why = "lookupArchives did not take a pipeline from the copy";
        else if (rename(cut.fileSystemRepresentation, path.fileSystemRepresentation)) why = strerror(errno);
        if (why) unlink(cut.fileSystemRepresentation);
    }
    if (why) MLOG("pipeline archive: %s keeps its shader bitcode (%s)", path.lastPathComponent.UTF8String, why);
}
static void arch_write_batch(int gate_held) {
    if (!g_arch_batch.count) { if (gate_held) ser_end(); return; }
    NSArray<ArchEpoch *> *batch = [g_arch_batch copy]; [g_arch_batch removeAllObjects];
    NSMutableArray<ArchEpoch *> *live = [NSMutableArray arrayWithCapacity:batch.count];
    for (ArchEpoch *ep in batch) {
        if (atomic_load(&ep->n)) [live addObject:ep];
        else arch_finish_epoch(ep);
    }
    if (!live.count) { if (gate_held) ser_end(); return; }
    int plain = gate_held ? 0 : ser_begin();   // a plain compile may report service death only after Metal's retries: an expired wait cannot certify these periods
    uint64_t deaths = atomic_load(&g_arch_deaths);
    NSMutableArray<ArchEpoch *> *work = [NSMutableArray arrayWithCapacity:live.count];
    for (ArchEpoch *ep in live) {
        int n = atomic_load(&ep->n), vd = atomic_load(&ep->vd), cs = atomic_load(&ep->cs), ms = atomic_load(&ep->ms);   // exact: no compile of the period is under way
        int crashed = atomic_load(&ep->crashed) || ep->deaths != deaths;
        if (crashed || plain) {
            ep->ser = nil;
            atomic_fetch_add(&g_arch_discarded, 1);
            arch_pkg_period_done(ep, 0);
            atomic_fetch_sub(&g_arch_new, n); atomic_fetch_sub(&g_arch_new_vd, vd);
            if (ep->compacting) g_compact_bad = 1;   // the old files keep the bases this period would have held
            if (crashed) MLOG("[RED] pipeline archive: a flush period the compiler service died in is not written (%d pipelines: %d bases, %d compute, %d task / mesh); they are captured again at a later start",
                              n, n - cs - ms, cs, ms);
            else MLOG("pipeline archive: a flush period with %d unfinished plain compiles is not written (%d pipelines); their errors are not known yet, the pipelines are captured again at a later start", plain, n);
            arch_finish_epoch(ep);
        } else [work addObject:ep];
    }
    if (!work.count) { ser_end(); return; }
    NSUInteger nw = work.count;
    arch_ensure_dir(g_arch_dir);
    NSMutableArray<NSString *> *paths = [NSMutableArray arrayWithCapacity:nw], *tmps = [NSMutableArray arrayWithCapacity:nw];
    int any_compact = 0;
    for (NSUInteger i = 0; i < nw; i++) {
        ArchEpoch *ep = work[i];
        int n = atomic_load(&ep->n), vd = atomic_load(&ep->vd), cs = atomic_load(&ep->cs);
        NSString *path = [g_arch_dir stringByAppendingPathComponent:vd || cs ? [NSString stringWithFormat:@"%05d-%d.mtl4a", g_arch_seq++, n] : [NSString stringWithFormat:@"p%05d.mtl4a", g_arch_seq++]];
        [paths addObject:path]; [tmps addObject:[path stringByAppendingString:@".tmp"]];
        if (ep->compacting) any_compact = 1;
    }
    uint64_t t0 = bp_now();
    BOOL *oks = calloc(nw, sizeof(BOOL));
    uint64_t *durs = calloc(nw, sizeof(uint64_t));
    NSError *__strong *errs = (NSError *__strong *)calloc(nw, sizeof(NSError *));
    if (!oks || !durs || !errs) abort();
    NSString *pre_out = g_pre_out;
    if (any_compact) arch_mark(1);
    void (^write_one)(size_t) = ^(size_t i) { @autoreleasepool {
        uint64_t wt0 = bp_now();
        ArchEpoch *ep = work[i];
        if (pre_out) prewarm_script(ep->ser, paths[i]);   // the prebuild tool's bundle form: the period as a pipelines script too, for the other GPUs
        NSError *e = nil;
        oks[i] = [ep->ser serializeAsArchiveAndFlushToURL:[NSURL fileURLWithPath:tmps[i]] error:&e];
        errs[i] = e;
        durs[i] = bp_now() - wt0;
    } };
    if (nw == 1) write_one(0);
    else dispatch_apply(nw, dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), write_one);
    if (any_compact) arch_mark(0);
    ser_end();
    uint64_t ser_ns = bp_now() - t0;
    unsigned long long wave_bytes = 0; int wave_ok = 0, wave_n = 0;
    for (NSUInteger i = 0; i < nw; i++) {
        ArchEpoch *ep = work[i];
        int n = atomic_load(&ep->n), vd = atomic_load(&ep->vd), cs = atomic_load(&ep->cs), ms = atomic_load(&ep->ms);
        NSString *path = paths[i], *tmp = tmps[i];
        BOOL ok = oks[i]; NSError *e = errs[i]; errs[i] = nil;
        ep->ser = nil;
        atomic_fetch_sub(&g_arch_new, n); atomic_fetch_sub(&g_arch_new_vd, vd);
        // its index first: a keys file whose archive file never came is removed at the next start (pso4_init), an archive file without one is looked up as before
        NSString *kp = arch_keys_path(path); int keyed = ok && arch_keys_write(kp, ep->keys, !atomic_load(&ep->unkeyed));
        ok = ok && !rename(tmp.fileSystemRepresentation, path.fileSystemRepresentation);
        if (!ok && keyed) unlink(kp.fileSystemRepresentation);
        if (!ok || !keyed) atomic_fetch_add(&g_arch_discarded, 1);
        arch_pkg_period_done(ep, ok && keyed);
        if (!ok) { MLOG("[RED] pipeline archive: writing %s failed%s%s", path.UTF8String, e ? ": " : "", e ? e.localizedDescription.UTF8String : ""); unlink(tmp.fileSystemRepresentation); if (ep->compacting) g_compact_bad = 1; }
        else {
            @autoreleasepool { arch_trim_file(path, ep->probe); }
            unsigned long long fsz = [[NSFileManager.defaultManager attributesOfItemAtPath:path error:nil] fileSize];
            if (keyed) arch_compat_note(path.lastPathComponent, fsz);
            wave_bytes += fsz; wave_ok++; wave_n += n;
            MLOG("pipeline archive: %d new pipeline bases%s%s written to %s (%.1f MB, %.0f ms; compiles held back by the writes so far: %llu, %.0f ms in all)", n - cs - ms,
                 cs ? [NSString stringWithFormat:@" and %d compute pipelines", cs].UTF8String : "", ms ? [NSString stringWithFormat:@" and %d task / mesh pipelines", ms].UTF8String : "",
                 path.lastPathComponent.UTF8String, fsz / 1048576.0, durs[i] / 1e6,
                 (unsigned long long)atomic_load(&g_ser_holds), atomic_load(&g_ser_held_ns) / 1e6);
        }
    }
    if (wave_ok) arch_compat_save();
    for (NSUInteger i = 0; i < nw; i++) arch_finish_epoch(work[i]);
    free(oks); free(durs); free(errs);
    if (nw > 1 && wave_ok)
        MLOG("pipeline archive: wave of %d/%lu files (%d pipelines, %.1f MB) serialized in parallel in %.0f ms",
             wave_ok, (unsigned long)nw, wave_n, wave_bytes / 1048576.0, ser_ns / 1e6);
}
static void arch_enqueue_epoch(ArchEpoch *ep, int batchable, uint64_t handover_gen) {
    ep->comp = nil;   // detached and busy drained: release compiler before waiting in a batch
    if (!g_arch_batch) g_arch_batch = [NSMutableArray array];
    [g_arch_batch addObject:ep];
    int stale = atomic_load(&ep->crashed) || ep->deaths != atomic_load(&g_arch_deaths) || atomic_load(&ep->failed);
    int hold = batchable && !stale && atomic_load(&ep->n) > 0 && atomic_load(&g_arch_batching) > 0 &&
               arch_batch_limit() > 1 && atomic_load(&g_arch_flush_gen) == handover_gen &&
               (int)g_arch_batch.count < arch_batch_limit();
    if (!hold) arch_write_batch(0);
}
static void arch_batch_drain(void) {
    atomic_fetch_add(&g_arch_flush_gen, 1);
    if (g_arch_q) dispatch_async(g_arch_q, ^{ @autoreleasepool { arch_write_batch(0); } });
}
void arch_batch_begin(void) { atomic_fetch_add(&g_arch_batching, 1); }
void arch_batch_end(void) { if (atomic_fetch_sub(&g_arch_batching, 1) == 1) arch_batch_drain(); }
// A flush: the compiles from here on capture into a new period, and the current one is written once its compiles have returned. Except for the windowed timer on g_arch_q, a flush
// returns at once on any thread; a compile that
// does not return holds back only its own period's file. only: hand over that period alone, and only while it is the current one (a full period, a failed capture); those go
// ahead during the prewarm, where the timer's flushes wait so that its bases, compiled or captured again, make as few files as they can: a cold start's timer flushes wrote a
// file each 10 s (Ocarina of Time: 80 files; GitHub issue #1747's, 43), more than PSO_ARCH_COMPACT, and the next start compacted them all. ARCH_FLUSH_NOW: hand it over during the
// prewarm too (going to the background, quitting: mtl_arch_save)
// A timer flush during a prewarm the game plays through (g_warm_bg; DM_PSO_ARCH_WARM_FLUSH_MS, default 60000; 0: none, the prewarm writes full periods alone): the period is handed
// over once it is that old, and each next one waits twice as long, up to 16 times (60 s, 120 s, ... 16 min), so a long cold start's prewarm adds a file per doubling and not one per
// 10 s. Without it, a prewarm that outlived the run (Ocarina of Time without a window: 31,663 lines after the first frame, every warm-up run of 2026-11-10) wrote nothing until the
// exit, and the 1.3 s the SIGTERM exit left could not write the ~425 bases it held (1.8-4 s for 900): every next run compiled them again, 57-167 bases at area loads (PR #2625). Not
// in the prepare step, which ends before the first frame (a quit there gets MTL_QUIT_ARCH_MS for at most a period), nor while a compaction runs: their bases go into as few files as
// they can. No cap by count: a period handed over at 512 makes a file of the top compacted tier, and a cold start's 8,600 bases in 16 of them would make the next start compact them
static int g_warm_flush_ms = -1; static _Atomic int g_warm_flushes;
static int arch_warm_flush_due(void) {
    if (g_warm_flush_ms < 0) { const char *e = getenv("DM_PSO_ARCH_WARM_FLUSH_MS"); g_warm_flush_ms = e && *e ? MAX(atoi(e), 0) : 60000; }
    if (!g_warm_flush_ms || g_compact_enabled || !atomic_load(&g_warm_bg)) return 0;
    uint64_t wait_ns = ((uint64_t)g_warm_flush_ms << MIN(atomic_load(&g_warm_flushes), 4)) * NSEC_PER_MSEC;
    return bp_now() - atomic_load(&g_ep_t0) >= wait_ns;
}
// Returns 1 when a windowed timer needs to try again. The timer claims the Metal serialization gate before detaching the period and writes it on this queue right away.
int arch_hand_over(ArchEpoch *only, enum ArchFlush mode) {
    int warm_due = 0, batchable = mode == ARCH_FLUSH_FULL;
    // Bulk prebuild and prepare waves (g_pre_tool, prepare_prebuild, warm_prepare) write full ARCH_PERIOD_MAX periods in parallel waves and drain the remainder at each pass's end.
    // The 10 s idle-play timer armed by pso_build_ex and arch_harvest must not cut partial files or bump g_arch_flush_gen during those passes (otherwise pre_warm_lists leaves
    // dozens of partial files that the next start compacts, and breaks ARCH_SER_BATCH wave batching).
    if (mode == ARCH_FLUSH_TIMER && (g_pre_tool || atomic_load(&g_arch_batching) > 0)) return 0;
    if (!g_arch_cap || (!only && mode != ARCH_FLUSH_NOW && atomic_load(&g_warm_running) && !(warm_due = arch_warm_flush_due()))) return 0;
    int windowed_timer = mode == ARCH_FLUSH_TIMER && ps_has_window();
    if (windowed_timer && arch_recent_present()) return 1;
    os_unfair_lock_lock(&g_ep_lock);
    int active = atomic_load(&g_ep->active);
    int stale = atomic_load(&g_ep->crashed) || g_ep->deaths != atomic_load(&g_arch_deaths);
    int any = (!only || g_ep == only) && (atomic_load(&g_ep->n) || active || stale);
    os_unfair_lock_unlock(&g_ep_lock);
    if (windowed_timer && active) return 1;
    // nothing captured or under way: the period goes on. A compaction due to close (the prewarm over, no recapture queued) closes all the same: its recaptures are all in periods
    // handed over, and the last of them to be written finishes it, or this does when they all are (before, it stayed open for the run and the next start compacted again)
    if (!any) {
        if (!batchable && !windowed_timer) arch_batch_drain();
        if (!only && g_compact_enabled && atomic_load(&g_compacted) && !atomic_load(&g_warm_running) && !atomic_load(&g_compact_harvests) && !atomic_exchange(&g_compact_closed, 1))
            dispatch_async(g_arch_q, ^{ if (!atomic_load(&g_compact_periods)) arch_compact_finish(); });   // on the queue that writes them: after any write under way
        return 0;
    }
    ArchEpoch *ne = ep_new();
    if (!ne) { MLOG("[RED] pipeline archive: Metal made no compiler for a new flush period: the captures go on into the current one"); return 0; }
    if (windowed_timer && !ser_try_begin()) return 1;
    uint64_t handover_gen = 0;
    os_unfair_lock_lock(&g_ep_lock);
    ArchEpoch *old = g_ep; any = (!only || old == only) && (atomic_load(&old->n) || atomic_load(&old->active) || atomic_load(&old->crashed) || old->deaths != atomic_load(&g_arch_deaths));   // again: another flush may just have handed it over
    if (any) {
        g_ep = ne; atomic_store(&g_ep_t0, bp_now());
        handover_gen = atomic_load(&g_arch_flush_gen);
        if (warm_due) atomic_fetch_add(&g_warm_flushes, 1);
        // Every period from the first recaptured base on may hold some (see arch_compact_allowed); the first one handed over after the prewarm is the compaction's last
        if (g_compact_enabled && atomic_load(&g_compacted) && !atomic_load(&g_compact_closed)) {
            old->compacting = 1; atomic_fetch_add(&g_compact_periods, 1);
            if (!atomic_load(&g_warm_running) && !atomic_load(&g_compact_harvests)) atomic_store(&g_compact_closed, 1);
        }
        dispatch_group_enter(g_arch_pending);
    }
    os_unfair_lock_unlock(&g_ep_lock);
    if (!any) { if (windowed_timer) ser_end(); else if (!batchable) arch_batch_drain(); return 0; }
    if (!batchable && !windowed_timer) atomic_fetch_add(&g_arch_flush_gen, 1);
    if (windowed_timer) {
        @autoreleasepool {
            old->comp = nil;
            if (!g_arch_batch) g_arch_batch = [NSMutableArray array];
            [g_arch_batch addObject:old];
            arch_write_batch(1);
        }
    } else {
        dispatch_group_notify(old->busy, g_arch_q, ^{ @autoreleasepool { arch_enqueue_epoch(old, batchable, handover_gen); } });
        if (mode == ARCH_FLUSH_NOW) arch_batch_drain();
    }
    return 0;
}
static void arch_flush_from(ArchEpoch *only) { arch_hand_over(only, ARCH_FLUSH_NORMAL); }
static void arch_flush_full(ArchEpoch *only) { arch_hand_over(only, ARCH_FLUSH_FULL); }
void arch_flush(void) { arch_flush_from(nil); }
// What the archive has captured and not written, written now, prewarm or not: a quit during a cold start's prewarm otherwise lost the period under way, up to ARCH_PERIOD_MAX
// bases (Ocarina of Time on an M4: about 2,000 bases, minutes of compiling), built again at the next start. Going to the background (dm_gfx_suspend): wait_ms 0, the write goes
// on behind (a file is written as .tmp and renamed, so a process killed meanwhile leaves none half-written). Quitting (atexit for ⌘Q, closing the window and exit(); dm_gfx_quit
// in the graceful exit): ending, waiting up to wait_ms for the compiles under way in the period and the writes (a file of 900 bases took 1.8-4 s on Macs, so a full period some
// 4-9 s). A write the exit then cuts short is not a compaction that crashed Metal: its marker goes, and none is written from here on (arch_mark). A wait (wait_ms > 0) first lets the
// harvest queue capture what it holds (arch_harvest_wait), within the same time. Every end the host controls stops the prewarm first (mtl_warm_stop) and waits MTL_QUIT_ARCH_MS
void mtl_arch_save(int wait_ms, int ending) {
    arch_compat_save();
    if (!g_arch_cap) return;
    uint64_t t0 = bp_now(); dispatch_time_t until = dispatch_time(DISPATCH_TIME_NOW, (int64_t)wait_ms * NSEC_PER_MSEC);
    long late = wait_ms > 0 && arch_harvest_wait(until);
    int n = atomic_load(&g_arch_new);
    arch_hand_over(nil, ARCH_FLUSH_NOW);
    if (!wait_ms && !ending) return;
    if (n && wait_ms > 0) MLOG("pipeline archive at exit: writing %d pipelines (up to %d ms)", n, wait_ms);
    late = (wait_ms > 0 && dispatch_group_wait(g_arch_pending, until)) || late;
    if (ending) arch_mark(-1);
    arch_compat_save();
    if (n || late) MLOG("pipeline archive at exit: %d pipelines not written yet, %s (%d left, %.0f ms)", n,
                        late ? "not all written in time: those left are built again at the next start" : !wait_ms ? "not waited for" : "written", atomic_load(&g_arch_new), (bp_now() - t0) / 1e6);
}
static void arch_at_exit(void) { mtl_warm_stop(); mtl_arch_save(MTL_QUIT_ARCH_MS, 1); }
// What the harvest queue holds captured, then a flush, then every period handed over is written (not on g_arch_q, which writes them, nor on the harvest queue)
void arch_flush_wait(void) { arch_harvest_wait(DISPATCH_TIME_FOREVER); arch_flush(); arch_batch_drain(); if (g_arch_pending) dispatch_group_wait(g_arch_pending, DISPATCH_TIME_FOREVER); }
// Recaptures offline packaging keys lost when a flush period was discarded or a capture fell back to plain compilation.
// Runs only after arch_flush_wait() has drained prior writes and released the serialization gate (never on g_arch_q).
// Known-buildable lost pipelines are retried in batched fresh periods first so an unconfirmed/poison pipeline cannot
// repeatedly discard innocent captures; unconfirmed compiler-death failures are then retried one per isolated period.
// Returns the count of keys still uncaptured (excluding permanently rejected pipelines).
static int arch_pkg_recover(void) {
    if (!arch_pkg_on()) return 0;
    arch_flush_wait();
    int rounds = 0;
    while (arch_capturing()) {
        NSMutableArray<ArchPkgItem *> *buildable = [NSMutableArray array], *unconfirmed = [NSMutableArray array];
        os_unfair_lock_lock(&g_pkg_lock);
        for (ArchPkgItem *it in g_pkg_items.allValues) {
            if (!it->desc || it->retries >= g_arch_pkg_max_retries) continue;
            if (it->state == ARCH_PKG_LOST_BUILDABLE) [buildable addObject:it];
            else if (it->state == ARCH_PKG_LOST_UNCONFIRMED) [unconfirmed addObject:it];
        }
        os_unfair_lock_unlock(&g_pkg_lock);
        if (!buildable.count && !unconfirmed.count) break;
        rounds++;
        MLOG("pipeline prebuild: recovery round %d/%d (%lu known-buildable, %lu unconfirmed compiler-death captures)",
             rounds, g_arch_pkg_max_retries, (unsigned long)buildable.count, (unsigned long)unconfirmed.count);
        if (buildable.count) {
            for (ArchPkgItem *it in buildable) {
                if (!arch_capturing()) break;
                MTL4PipelineDescriptor *d = nil; int vd = 0, compute = 0;
                os_unfair_lock_lock(&g_pkg_lock);
                if (it->state == ARCH_PKG_LOST_BUILDABLE && it->desc && it->retries < g_arch_pkg_max_retries) {
                    it->retries++; it->state = ARCH_PKG_PENDING; d = it->desc; vd = it->vd; compute = it->compute;
                }
                os_unfair_lock_unlock(&g_pkg_lock);
                if (!d) continue;
                @autoreleasepool {
                    NSError *e = nil; int cap = 0;
                    if (compute) (void)arch_capture_cs((MTL4ComputePipelineDescriptor *)d, &e, &cap);
                    else (void)arch_capture(d, &e, vd, &cap);
                }
            }
            arch_flush_wait();
        }
        for (ArchPkgItem *it in unconfirmed) {
            if (!arch_capturing()) break;
            MTL4PipelineDescriptor *d = nil; int vd = 0, compute = 0;
            os_unfair_lock_lock(&g_pkg_lock);
            if (it->state == ARCH_PKG_LOST_UNCONFIRMED && it->desc && it->retries < g_arch_pkg_max_retries) {
                it->retries++; it->state = ARCH_PKG_PENDING; d = it->desc; vd = it->vd; compute = it->compute;
            }
            os_unfair_lock_unlock(&g_pkg_lock);
            if (!d) continue;
            @autoreleasepool {
                NSError *e = nil; int cap = 0;
                if (compute) (void)arch_capture_cs((MTL4ComputePipelineDescriptor *)d, &e, &cap);
                else (void)arch_capture(d, &e, vd, &cap);
            }
            arch_flush_wait();   // isolate each unconfirmed pipeline in its own period so a deterministic crasher cannot discard innocent entries
        }
    }
    g_pkg_last_rounds += rounds;
    int missing = atomic_load(&g_pkg_unkeyed_lost);
    os_unfair_lock_lock(&g_pkg_lock);
    for (ArchPkgItem *it in g_pkg_items.allValues) if (it->state != ARCH_PKG_WRITTEN && it->state != ARCH_PKG_REJECTED) missing++;
    os_unfair_lock_unlock(&g_pkg_lock);
    return missing;
}
static void arch_note_new(void) {   // a base was compiled: try a flush after one interval (one timer for a burst of them)
    if (!g_arch_q || atomic_exchange(&g_arch_sched, 1)) return;
    // during a prewarm the game plays through, the flush waits for the period's age (arch_warm_flush_due): look again 10 s later while captures wait, new ones or not
    pso_dispatch_after(dispatch_time(DISPATCH_TIME_NOW, ARCH_FLUSH_INTERVAL_S * (int64_t)NSEC_PER_SEC), g_arch_q, ^{
        atomic_store(&g_arch_sched, 0);
        int deferred = arch_hand_over(nil, ARCH_FLUSH_TIMER);
        if ((deferred || (atomic_load(&g_warm_running) && atomic_load(&g_warm_bg))) && atomic_load(&g_arch_new) > 0) arch_note_new();
    });
}
void arch_compact_finish(void) {   // after every period that may hold recaptured bases is written (arch_write): the old files go once their bases are in the new ones
    if (!g_compact_files || !g_compacted) return;
    NSMutableSet<NSString *> *done_names = [NSMutableSet set];
    for (NSUInteger i = 0; i < g_compact_files.count; i++)
        if (!g_compact_state || g_compact_state[i]) {
            NSString *bn = g_compact_files[i].lastPathComponent;
            if (bn.length) [done_names addObject:bn];
        }
    if (g_compact_bad) {
        os_unfair_lock_lock(&g_arch_sweep_lock);
        arch_compact_low_drop(done_names);
        os_unfair_lock_unlock(&g_arch_sweep_lock);
        MLOG("[RED] pipeline archive: compaction left the old files (a flush failed, or a base was not captured again)");
        g_compact_files = nil;
        return;
    }   // once, as below
    NSArray<id<MTL4Archive>> *run = g_arch_run.count ? g_arch_run : g_arch4;   // in g_compact_files' order (arch_compact_takes)
    int gone = 0;
    os_unfair_lock_lock(&g_arch_sweep_lock);
    for (NSUInteger i = 0; i < g_compact_files.count; i++) if (!g_compact_state || g_compact_state[i]) {
        ArchUse *u = i < run.count ? objc_getAssociatedObject(run[i], &g_arch_use_tag) : nil;
        if (u && u->gone) continue;
        if (i < run.count) arch_path_gone(run[i]);
        unlink(g_compact_files[i].fileSystemRepresentation);
        unlink(arch_keys_path(g_compact_files[i]).fileSystemRepresentation);
        if (u) u->gone = 1;
        gone++;
    }
    arch_compact_low_drop(done_names);
    os_unfair_lock_unlock(&g_arch_sweep_lock);
    MLOG("pipeline archive compacted: %d files of bases with a vertex layout gave %d bases to the files just written and were removed", gone, (int)g_compacted);
    g_compact_files = nil;
}
void pso_col4(MTL4RenderPipelineColorAttachmentDescriptor *a, MTLRenderPipelineColorAttachmentDescriptor *c) {
    a.pixelFormat = c.pixelFormat; a.writeMask = c.writeMask; a.blendingState = c.blendingEnabled ? MTL4BlendStateEnabled : MTL4BlendStateDisabled;
    a.sourceRGBBlendFactor = c.sourceRGBBlendFactor; a.destinationRGBBlendFactor = c.destinationRGBBlendFactor; a.rgbBlendOperation = c.rgbBlendOperation;
    a.sourceAlphaBlendFactor = c.sourceAlphaBlendFactor; a.destinationAlphaBlendFactor = c.destinationAlphaBlendFactor; a.alphaBlendOperation = c.alphaBlendOperation;
}
// pso_desc's fixed state (everything but the functions, the vertex layout and the colour state) in a Metal 4 descriptor: its base's, and again its specialization's.
// newRenderPipelineDescriptorForSpecialization hands back the colour state open and the fixed state at its defaults (1 sample, alpha to coverage off, no input primitive class,
// amplification count 1) whatever the base was built with, and the specialized pipeline is described by that descriptor. The GPU draws with the base's state, but Metal's API validation
// reads the descriptor: a pipeline of a 4x pass read as 1-sample and stopped validation at its bind (PRAGMATA's 4x depth-only passes, "color/raster sample count (4) does not match
// the renderPipelineState's (1)", at the first gameplay frame). One function for both, so the specialization always says what its base was built with. t_pso_msaa
static void pso_fixed4(MTL4RenderPipelineDescriptor *m, MTLRenderPipelineDescriptor *d) {
    m.rasterSampleCount = d.rasterSampleCount; m.alphaToCoverageState = d.alphaToCoverageEnabled ? MTL4AlphaToCoverageStateEnabled : MTL4AlphaToCoverageStateDisabled;
    m.rasterizationEnabled = d.rasterizationEnabled; m.inputPrimitiveTopology = d.inputPrimitiveTopology;
    if (d.maxVertexAmplificationCount > 1) m.maxVertexAmplificationCount = d.maxVertexAmplificationCount;
    if (d.supportIndirectCommandBuffers) m.supportIndirectCommandBuffers = MTL4IndirectCommandBufferSupportStateEnabled;
}
// pso_desc's descriptor as a Metal 4 one: unspec leaves every colour attachment unspecialized (the base), else copies them. nil when a function has no Metal 4 descriptor (fn4_of)
static MTL4RenderPipelineDescriptor *pso_desc4_sb(MTLRenderPipelineDescriptor *d, int unspec, uint64_t off, sb_pair sb) {   // off: host specialization (fn4_of_b_sb)
    // Metal 4 requires a fragment function when rasterization is enabled. Depth-only draws still need rasterization.
    if (d.rasterizationEnabled && !d.fragmentFunction) return nil;
    MTL4FunctionDescriptor *vf = fn4_of_b_sb(d.vertexFunction, off & FN_OFF_MASK, sb.v), *ff = d.fragmentFunction ? fn4_of_b_sb(d.fragmentFunction, off, sb.f) : nil;
    if (!vf || (d.fragmentFunction && !ff)) return nil;
    MTL4RenderPipelineDescriptor *m = [MTL4RenderPipelineDescriptor new];
    m.vertexFunctionDescriptor = vf; m.fragmentFunctionDescriptor = ff; m.vertexDescriptor = d.vertexDescriptor;
    pso_fixed4(m, d);
    for (int i = 0; i < 8; i++) {
        MTL4RenderPipelineColorAttachmentDescriptor *a = m.colorAttachments[i];
        if (!unspec) { pso_col4(a, d.colorAttachments[i]); continue; }
        a.pixelFormat = MTLPixelFormatUnspecialized; a.writeMask = MTLColorWriteMaskUnspecialized; a.blendingState = MTL4BlendStateUnspecialized;
        a.sourceRGBBlendFactor = a.destinationRGBBlendFactor = a.sourceAlphaBlendFactor = a.destinationAlphaBlendFactor = MTLBlendFactorUnspecialized;
        a.rgbBlendOperation = a.alphaBlendOperation = MTLBlendOperationUnspecialized;
    }
    return m;
}
MTL4RenderPipelineDescriptor *pso_desc4(MTLRenderPipelineDescriptor *d, int unspec, uint64_t off) {
    uint32_t s = (off & FN_OFF_SB) ? 0xFFFFFFFFu : 0u;
    return pso_desc4_sb(d, unspec, off, (sb_pair){s, s});
}
int g_pso_whole = -1;
int pso_whole_on(void) {
    if (g_pso_whole < 0) {
        const char *e = getenv("DM_PSO_WHOLE");
        g_pso_whole = !(e && !strcmp(e, "0"));
        if (!g_pso_whole) MLOG("DM_PSO_WHOLE=0: Metal 4 render pipelines use unspecialized bases + specialization (diagnostic)");
    }
    return g_pso_whole;
}
// Direct-whole Metal 4 render pipelines: compile and archive with concrete colour attachments instead of an unspecialized base + specialization.
// On Apple AGX, leaving colour state unspecialized disables dead colour-channel / dead-MRT-output elimination, stitches a separate blend epilogue
// (preventing constant-alpha HSR folding), and incurs a large overdraw penalty with discard_fragment(). Pulling stand-ins (PSO_PULL) keep unspecialized
// bases so one per-pair archive entry covers every colour state; SRC1+MRT keeps unspecialized bases so Metal 4 compiles it without splitting the render
// pass (#4148); PSO_FACE uses its own colour-mapped non-archived path. PSO_WHOLE ([[primitive_id]]) always requires whole compilation and is archived
// alongside normal whole pipelines.
int pso_whole_direct(MTLRenderPipelineDescriptor *d) {
    if (!d || !d.rasterizationEnabled || !d.fragmentFunction) return 0;
    if ([d.label isEqualToString:PSO_FACE]) return 0;
    if ([d.label isEqualToString:PSO_WHOLE]) return 1;
    if ([d.label isEqualToString:PSO_PULL]) return 0;
    if (!pso_whole_on()) return 0;
    if (pso_desc_has_src1_mrt(d)) return 0;
    return 1;
}
void pbase_key_of_sb(MTLRenderPipelineDescriptor *d, uint64_t off, sb_pair sb, pbase_key *k) {
    memset(k, 0, sizeof *k); k->off = fn_off_canon(off); k->sb_v = sb.v; k->sb_f = sb.f;
    k->vf = (__bridge const void *)d.vertexFunction; k->ff = (__bridge const void *)d.fragmentFunction;
    k->samples = (uint32_t)d.rasterSampleCount; k->a2c = d.alphaToCoverageEnabled; k->rast = d.rasterizationEnabled; k->topo = (uint32_t)d.inputPrimitiveTopology; k->amp = (uint32_t)d.maxVertexAmplificationCount; k->icb = d.supportIndirectCommandBuffers ? 1 : 0;
    if (pso_whole_direct(d)) {
        k->whole = 1;
        for (int i = 0; i < 8; i++) {
            MTLRenderPipelineColorAttachmentDescriptor *c = d.colorAttachments[i];
            k->col[i].pf = (uint32_t)c.pixelFormat; k->col[i].wm = (uint8_t)c.writeMask; k->col[i].blend = c.blendingEnabled ? 1 : 0;
            k->col[i].srgb = (uint8_t)c.sourceRGBBlendFactor; k->col[i].drgb = (uint8_t)c.destinationRGBBlendFactor;
            k->col[i].sa = (uint8_t)c.sourceAlphaBlendFactor; k->col[i].da = (uint8_t)c.destinationAlphaBlendFactor;
            k->col[i].orgb = (uint8_t)c.rgbBlendOperation; k->col[i].oa = (uint8_t)c.alphaBlendOperation;
        }
    }
    MTLVertexDescriptor *vd = d.vertexDescriptor;
    for (NSUInteger i = 0; vd && i < 31; i++) {
        MTLVertexAttributeDescriptor *a = vd.attributes[i]; MTLVertexBufferLayoutDescriptor *l = vd.layouts[i];
        k->va[i][0] = (uint32_t)a.format; k->va[i][1] = (uint32_t)a.offset; k->va[i][2] = (uint32_t)a.bufferIndex;
        k->vl[i][0] = (uint32_t)l.stride; k->vl[i][1] = (uint32_t)l.stepFunction; k->vl[i][2] = (uint32_t)l.stepRate;
    }
}
void pbase_key_of(MTLRenderPipelineDescriptor *d, uint64_t off, pbase_key *k) {
    uint32_t s = (off & FN_OFF_SB) ? 0xFFFFFFFFu : 0u;
    pbase_key_of_sb(d, off, (sb_pair){s, s}, k);
}
// A pipeline with no Metal 4 descriptor, through the MTLDevice: from specialized functions (fn_dev_b_sb)
static id<MTLRenderPipelineState> pso_build_dev_once(MTLRenderPipelineDescriptor *d, uint64_t off, sb_pair sb, NSError **e) {
    id<MTLFunction> vf = fn_dev_b_sb(d.vertexFunction, off & FN_OFF_MASK, sb.v), ff = fn_dev_b_sb(d.fragmentFunction, off, sb.f);
    if (vf == d.vertexFunction && ff == d.fragmentFunction) return dev_rps(d, e);
    MTLRenderPipelineDescriptor *dd = [d copy]; dd.vertexFunction = vf; dd.fragmentFunction = ff;
    return dev_rps(dd, e);
}
id<MTLRenderPipelineState> pso_build_dev_sb(MTLRenderPipelineDescriptor *d, uint64_t off, sb_pair sb, NSError **e) {
    MTL4FunctionDescriptor *vfd = (off & FN_OFF_SPARSE) ? fn4_of_b_sb(d.vertexFunction, off & FN_OFF_MASK, sb.v) : nil;
    MTL4FunctionDescriptor *ffd = (off & FN_OFF_SPARSE) && d.fragmentFunction ? fn4_of_b_sb(d.fragmentFunction, off, sb.f) : nil;
    int has_sp = fd_sparse_off_true(vfd) || fd_sparse_off_true(ffd);
    if (has_sp && sparse_stage_known_bad(vfd, ffd, nil))
        return pso_build_dev_once(d, off & ~(uint64_t)FN_OFF_SPARSE, sb, e);
    NSError *e1 = nil;
    id<MTLRenderPipelineState> ps = pso_build_dev_once(d, off, sb, &e1);
    if (!ps && has_sp && err_compiler_died(e1)) {
        NSError *e2 = nil;
        ps = pso_build_dev_once(d, off & ~(uint64_t)FN_OFF_SPARSE, sb, &e2);
        if (ps) {
            sparse_stage_mark_bad(vfd, ffd, nil);
            MLOG("pipeline compiled with dm_sparse_off=false after compiler crash");
            return ps;
        }
        if (e) *e = e2 ?: e1;
        return nil;
    }
    if (e && e1) *e = e1;
    return ps;
}
id<MTLRenderPipelineState> pso_build_dev(MTLRenderPipelineDescriptor *d, uint64_t off, NSError **e) {
    uint32_t s = (off & FN_OFF_SB) ? 0xFFFFFFFFu : 0u;
    return pso_build_dev_sb(d, off, (sb_pair){s, s}, e);
}
// newRenderPipelineDescriptorForSpecialization's descriptor, owned by the caller whatever the driver returns. Its new prefix promises a +1 object, and macOS 27.0 returns one. iOS 26.0
// returns it autoreleased (23A341; on an iPad Pro M4 the method is -[AGXG16GFamilyRenderPipeline newRenderPipelineDescriptorForSpecialization] in AGXMetalG16G_B0, and an iPhone 16 Pro Max
// crashed the same way). ARC's release at the end of pso_build_ex then freed it, and the release of the warm task's pool crashed in objc_release before the first frame
// (NSZombieEnabled: -[MTL4RenderPipelineDescriptor release]: message sent to deallocated instance; Axiom Verge with DM_PSO_MTL4=1). That one release freed it, so the driver keeps no
// reference of its own. The first call finds out which: a weak reference outlives the call's own pool only if the caller owns the descriptor. The answer holds for the process: every base
// comes from the one device's compiler or its archives (with the Metal debug layer on, every one is wrapped alike). *own: 0 not known yet, 1 returned retained, 2 returned autoreleased
MTL4RenderPipelineDescriptor *spec_desc(id base, _Atomic int *own) {   // base: the base pipeline (id: the test gives stand-ins of both kinds)
    void *(*call)(id, SEL) = (void *(*)(id, SEL))objc_msgSend; SEL sel = @selector(newRenderPipelineDescriptorForSpecialization);
    int o = atomic_load_explicit(own, memory_order_relaxed);
    if (o == 1) return (__bridge_transfer MTL4RenderPipelineDescriptor *)call(base, sel);
    if (o == 2) { MTL4RenderPipelineDescriptor *s; @autoreleasepool { s = (__bridge MTL4RenderPipelineDescriptor *)call(base, sel); } return s; }
    void *raw; __weak MTL4RenderPipelineDescriptor *w;
    @autoreleasepool { raw = call(base, sel); w = (__bridge MTL4RenderPipelineDescriptor *)raw; }
    if (!raw) return nil;   // nothing to tell the two apart by
    MTL4RenderPipelineDescriptor *s = w;
    if (!s) { atomic_store_explicit(own, 2, memory_order_relaxed); return spec_desc(base, own); }   // the pool freed it: ask again for one to keep
    atomic_store_explicit(own, 1, memory_order_relaxed);
    CFRelease(raw);   // the call's +1; s holds its own
    return s;
}
_Atomic int g_spec_own;
int pso_desc_formats_valid(MTLRenderPipelineDescriptor *d, int *bad_slot, uint32_t *bad_fmt) {
    for (int i = 0; i < 8; i++) {
        uint32_t pf = (uint32_t)d.colorAttachments[i].pixelFormat;
        if (!pso_color_valid(pf)) {
            if (bad_slot) *bad_slot = i;
            if (bad_fmt) *bad_fmt = pf;
            return 0;
        }
    }
    if (bad_slot) *bad_slot = -1;
    return pso_ds_valid((uint32_t)d.depthAttachmentPixelFormat, (uint32_t)d.stencilAttachmentPixelFormat);
}
// The pipeline pso_desc describes: its base (built, from the archive or already made), then specialized with its colour state. Called on several threads.
// compile 0: nil on an archive miss (*e untouched), with no MTLDevice fallback. Prewarm compaction may still refresh a found base for serialization.
id<MTLRenderPipelineState> pso_build_ex_sb(MTLRenderPipelineDescriptor *d, uint64_t off, sb_pair sb, NSError **e, int compile, int *archived_out) {
    if (archived_out) *archived_out = 0;
    // Do not send conflicting or non-renderable attachment formats to Metal, which can
    // abort instead of returning an NSError (also on the MTLDevice fallback and whole MTL4 builds).
    int bad_slot = -1; uint32_t bad_fmt = 0;
    if (!pso_desc_formats_valid(d, &bad_slot, &bad_fmt)) {
        if (e) {
            NSString *msg = bad_slot >= 0
                ? [NSString stringWithFormat:@"invalid color attachment %d pipeline format %u (compile=%d)", bad_slot, bad_fmt, compile]
                : [NSString stringWithFormat:@"invalid depth/stencil pipeline formats %lu/%lu (compile=%d)",
                    (unsigned long)d.depthAttachmentPixelFormat, (unsigned long)d.stencilAttachmentPixelFormat, compile];
            *e = [NSError errorWithDomain:@"nxnative.NVN.Pipeline" code:1 userInfo:@{NSLocalizedDescriptionKey: msg}];
        }
        return nil;
    }
    pso4_init();
    int rast = d.rasterizationEnabled;
    // A face-split draw's pipeline (fsp_plan): built whole, so that the compiler drops the work of the colour outputs the pipeline has no attachment for (a specialization of a base keeps
    // the base's code for all of them), and with its colour output going where the encoder's colour attachment map sends it, which only a Metal 4 descriptor can ask for. None otherwise
    if (rast && [d.label isEqualToString:PSO_FACE]) {
        if (pso_desc_has_src1_mrt(d)) { if (compile && e) *e = [NSError errorWithDomain:@"nxnative.NVN.Pipeline" code:3 userInfo:@{NSLocalizedDescriptionKey: @"dual-source blending with multiple render targets is unsupported on whole pipelines"}]; return nil; }
        MTL4RenderPipelineDescriptor *whole = g_comp4 ? pso_desc4_sb(d, 0, off, sb) : nil;
        if (!whole) { if (compile && e) *e = [NSError errorWithDomain:@"nxnative.NVN.Pipeline" code:2 userInfo:@{NSLocalizedDescriptionKey: @"a colour-mapped pipeline needs the Metal 4 compiler and function descriptors"}]; return nil; }
        if (!compile) return nil;
        whole.colorAttachmentMappingState = MTL4LogicalToPhysicalColorAttachmentMappingStateInherited;
        MTL4RenderPipelineDescriptor *fb = (MTL4RenderPipelineDescriptor *)mtl4_desc_sparse_off_false(whole);
        if (fb && sparse_desc_known_bad(whole)) return plain_rps(fb, e);
        NSError *e1 = nil;
        id<MTLRenderPipelineState> ps = plain_rps(whole, &e1);
        if (!ps && fb && err_compiler_died(e1)) {
            NSError *e2 = nil; ps = plain_rps(fb, &e2);
            if (ps) { sparse_desc_mark_bad(whole); MLOG("pipeline compiled with dm_sparse_off=false after compiler crash"); return ps; }
            if (e) *e = e2 ?: e1;
            return nil;
        }
        if (e && e1) *e = e1;
        return ps;
    }
    // A pipeline specialized from a base with open colour state gives its fragment function 0 for [[primitive_id]], where one built whole gives the real IDs (macOS 27.2, Apple M6: 4 triangles of a draw
    // counted per ID, 16384 0 0 0 against 4096 each, whatever the vertex function). So a fragment shader that reads the ID always takes the whole path below (even under DM_PSO_WHOLE=0) and refuses
    // SRC1+MRT with an NSError instead of falling back to a base or aborting in Metal's validator.
    if (rast && [d.label isEqualToString:PSO_WHOLE] && pso_desc_has_src1_mrt(d)) {
        if (compile && e) *e = [NSError errorWithDomain:@"nxnative.NVN.Pipeline" code:3 userInfo:@{NSLocalizedDescriptionKey: @"dual-source blending with multiple render targets is unsupported on whole pipelines"}];
        return nil;
    }
    int whole = pso_whole_direct(d);
    MTL4RenderPipelineDescriptor *b = g_comp4 ? pso_desc4_sb(d, rast && !whole, off, sb) : nil;   // whole (or rasterization off): concrete colour state in the archived pipeline, no specialization step
    if (!b) {
        if (!compile) return nil;
        if (pso_desc_has_src1_mrt(d)) { if (e) *e = [NSError errorWithDomain:@"nxnative.NVN.Pipeline" code:3 userInfo:@{NSLocalizedDescriptionKey: @"dual-source blending with multiple render targets is unsupported on MTLDevice pipelines"}]; return nil; }
        g_pb_legacy++; return pso_build_dev_sb(d, off, sb, e);
    }
    pbase_key bk; pbase_key_of_sb(d, off, sb, &bk);
    id<MTLRenderPipelineState> base = nil; PbaseBuild *job = nil; int owner = 0, known = 0, base_arch = 0;   // known: the archives have been searched for it and lack it
    for (;;) {
        os_unfair_lock_lock(&g_pbase_lock);
        base = (__bridge id<MTLRenderPipelineState>)pso_gen_get_ex(&g_pbase, &g_pbase_arch, &g_pbase_warm, &bk, &base_arch);
        atomic_store_explicit(&g_pbase_arch_n, g_pbase_arch.n, memory_order_relaxed);
        job = nil; owner = 0; known = 0;
        if (!base) {
            known = hm_get_id(&g_pbase_miss, &bk) != nil;
            if (known && !compile) { os_unfair_lock_unlock(&g_pbase_lock); return nil; }
            job = hm_get_id(&g_pbase_pending, &bk);
            if (!job) {
                job = [PbaseBuild new]; job->done = dispatch_group_create(); job->looked = dispatch_group_create();
                dispatch_group_enter(job->done); dispatch_group_enter(job->looked); hm_put_id(&g_pbase_pending, &bk, job); owner = 1;
            }
        }
        os_unfair_lock_unlock(&g_pbase_lock);
        if (!job || owner) break;
        // Another thread is taking or building it. A compile 0 call waits for that thread's archive lookup (milliseconds) and takes the base it found, never for its compile.
        // Returning nil at once, as before, sent a draw that came while a background worker (pso_bg_look, hy_base_kick) looked up its pulling base to no stand-in and then
        // to a compile of its own base on the submit thread: Ocarina of Time on an iPhone 17, first visits to Hyrule Field and Kakariko, one draw 0.3-1.8 s ("draws that waited:
        // pulling base not made yet"), while every lookup the workers made found its base
        if (!compile) { dispatch_group_wait(job->looked, DISPATCH_TIME_FOREVER); base = job->found; base_arch = job->found_arch; if (base) break; return nil; }
        dispatch_group_wait(job->done, DISPATCH_TIME_FOREVER); base = job->ps; base_arch = job->archived;
        if (base) break;
        if (job->compiled) { if (e) *e = job->error; return nil; }
        // its owner only looked in the archive (compile 0) and found none: build it here
    }
    if (base) g_pb_reused++;
    else {
        uint64_t t0 = bp_now();
        int vd = whole; for (int i = 0; i < 31 && !vd; i++) vd = bk.va[i][0] != 0;   // whole pipelines always live in NNNNN-M.mtl4a, never p*.mtl4a; bases with no vertex layout live in p*.mtl4a
        int from_run = 0; MTL4PipelineDescriptor *fb_used = nil;
        base = known ? nil : arch_lookup_sparse_ex(b, vd, &from_run, NULL, &fb_used);
        uint64_t t1 = bp_now();
        int from_arch = base != nil;
        int compacting = from_run && g_compact_enabled && atomic_load_explicit(&g_warm_running, memory_order_relaxed);
        base_arch = from_arch && rast && !compacting;
        if (base) { g_pb_archived++; g_pt_hit_n++; g_pt_hit_ns += t1 - t0; }
        job->found = base; job->found_arch = base_arch; dispatch_group_leave(job->looked);   // before the compaction's capture below, which compiles
        if (base && compacting) {
            // Metal can crash in materializeAirNTFromOnlineForSlice when serializing archive imports mixed with fresh bases (#342).
            // Work around that framework bug by capturing the original shader functions, without lookupArchives. The normal compiler cache still applies.
            int cap = 0; id<MTLRenderPipelineState> cb = arch_capturing() ? arch_capture_sparse(fb_used ?: b, nil, vd, &cap) : nil;
            g_compact_ns += bp_now() - t1;
            if (cb) base = cb;
            if (cap) { g_compacted++; g_compact_bases++; } else g_compact_bad = 1;   // not in the new files: the old ones stay
        }
        if (!base) {
            if (!known && g_arch4.count + g_arch4p.count) { g_pt_miss_n++; g_pt_miss_ns += t1 - t0; }
            if (compile) {
                NSError *be = nil; base = arch_capture_sparse(b, &be, vd, NULL); job->error = be; job->compiled = 1;
                g_pt_comp_ns += bp_now() - t1;
                if (base) { g_pb_built++; if (g_arch_cap) arch_note_new(); }
            }
        }
        if (base || compile) g_pb_base_ns += bp_now() - t0;
        os_unfair_lock_lock(&g_pbase_lock);
        job->ps = base; job->archived = base_arch;
        if (base) {
            pso_gen_put(&g_pbase, &g_pbase_arch, &g_pbase_warm, &bk, base, base_arch);
            if (base_arch) nvn_hm_del(&g_pbase_trimmed, &bk);
            atomic_store_explicit(&g_pbase_arch_n, g_pbase_arch.n, memory_order_relaxed);
        }
        else if (!known) hm_put_id(&g_pbase_miss, &bk, NSNull.null);   // searched and not there, compiled or not
        hm_rel(nvn_hm_del(&g_pbase_pending, &bk)); dispatch_group_leave(job->done);
        os_unfair_lock_unlock(&g_pbase_lock);
        if (!base) { if (compile && e) *e = job->error; return nil; }
    }
    if (!rast || whole || g_pre_tool) {   // whole (or rasterization off) is the final pipeline; the prebuild tool wants the archive entry alone, no specialization
        if (archived_out) *archived_out = base_arch;
        return base;
    }
    uint64_t ts = bp_now();
    MTL4RenderPipelineDescriptor *s = spec_desc(base, &g_spec_own);
    pso_fixed4(s, d);   // the base's fixed state, which the specialization descriptor comes back without
    for (int i = 0; i < 8; i++) pso_col4(s.colorAttachments[i], d.colorAttachments[i]);
    id<MTLRenderPipelineState> ps = plain_spec(s, base, e);
    if (ps) { g_pb_spec++; if (archived_out) *archived_out = base_arch; }
    g_pt_spec_ns += bp_now() - ts;
    return ps;
}
id<MTLRenderPipelineState> pso_build_ex_a(MTLRenderPipelineDescriptor *d, uint64_t off, NSError **e, int compile, int *archived_out) {
    uint32_t s = (off & FN_OFF_SB) ? 0xFFFFFFFFu : 0u;
    return pso_build_ex_sb(d, off, (sb_pair){s, s}, e, compile, archived_out);
}
id<MTLRenderPipelineState> pso_build_ex(MTLRenderPipelineDescriptor *d, uint64_t off, NSError **e, int compile) { return pso_build_ex_a(d, off, e, compile, NULL); }
id<MTLRenderPipelineState> pso_build(MTLRenderPipelineDescriptor *d, uint64_t off, NSError **e) { return pso_build_ex_a(d, off, e, 1, NULL); }   // off: host specialization (pso_off)
// Bounded c[0] storage-buffer length-table tests (Ryujinx TranslationFlags.MetalStorageBounds) only change a result when a binding is not an aligned SBUFP / UBOP of known size
// inside the Metal buffer that holds it (sblen_put_len). Shaders with bounded storage buffers (SBUFP / UBOP / SBUFU / SBUFQ; rf.sblen_fits) declare dm_sb_fits (DMSH_SB_FITS_FC = 223);
// sb_note / sb_note_addr latches sb_live on any non-fitting binding (size == 0, unaligned, size > room, sparse/virtual or chunked pool, dummy), keeping their tests from then on (k->sb_checked = their number, omitting FN_OFF_SB).
// DM_NVN_SB_FITS=0 keeps every test; ab alternates with DM_AB.
int sb_fits_mode(void) { static int m = -1; if (m < 0) m = ps_sw_mode("DM_NVN_SB_FITS", 1); return m; }
int g_sb_flip;   // sb_note turned a shader's length-table tests on during this encode_args
// Build or reuse sh->geo_pso (compute geometry kernel / hull kernel) specialized with sh's current dm_sb_fits mask and gmem_wide state
// so it agrees with encode_args's sblen_skip contract (keeping border/sparse checks on, as before). Rebuilds automatically if sb_live flips.
id<MTLComputePipelineState> geo_pso_for(NvShader *sh, const char *label, uint32_t min_threads, int sticky_fail) {
    if (!sh || !sh->fn || (sticky_fail && sh->geo_pso_failed)) return nil;
    uint32_t sb = cps_sb_mask(sh);
    uint8_t gw = atomic_load_explicit(&g_gmem_need_radix, memory_order_relaxed) != 0;
    if (!sh->geo_pso || sh->geo_pso_sb != sb || sh->geo_pso_gwide != gw) {
        NSError *e = nil;
        uint64_t off = (sb == 0xFFFFFFFFu ? FN_OFF_SB : 0u) | (gw ? FN_OFF_GMEM_WIDE : 0u);
        id<MTLComputePipelineState> ps = dev_cps(fn_dev_b_sb(sh->fn, off, sb), &e);
        if (!ps || ps.maxTotalThreadsPerThreadgroup < min_threads) {
            if (sticky_fail) { defer_obj_unref(sh->geo_pso); sh->geo_pso = nil; sh->geo_pso_failed = 1; }
            MLOG("[RED] %s %s: %s", label, sh->key, ps ? "threadgroup limit too small" : e ? e.localizedDescription.UTF8String : "pipeline build failed");
            return nil;
        }
        defer_obj_unref(sh->geo_pso);   // earlier dispatches of the open submission may name the replaced one, and a Metal 4 command buffer does not retain it
        sh->geo_pso = ps; sh->geo_pso_sb = sb; sh->geo_pso_gwide = gw;
    }
    return sh->geo_pso.maxTotalThreadsPerThreadgroup >= min_threads ? sh->geo_pso : nil;
}
// PSO_PEND_ACTIVE / PSO_PREDICT_BUDGET bound the guesses only (a key with another depth / stencil attachment than the draw's). The draws the scan met with their attachments as they
// are come later in this submission, so each of their pipelines is admitted (pso_pend_kick_next), bounded by the table: bounded by 2 as well, a cold load of FINAL FANTASY
// RESONANCE into Grandshelt Castle waited 2.8 s for pipelines, worst frame 2.2 s, against 0.74-0.79 s (PR #1344)
// One budget per prediction, retained by its lookup workers. Both the submit
// thread and workers spend it under g_pp_mu, only when a slot is admitted.
// A single generation/count pair loses an older prediction's count when its
// workers finish after a newer prediction's workers (issue #2827, PR #2677).
@implementation PsoPredictBudget @end
// order: admission order (the oldest finished, untaken entry is reclaimed first); demand: a build a draw asked for while it draws with its pulling stand-in (hybrid pipelines),
// outside the speculative limit; run: 0 queued, 1 taken by its worker; taking: the submit thread waits for this slot, so no admission may reclaim it after completion;
// d: the descriptor while queued (a draw that would wait for a queued build makes the pipeline itself:
// pso_pend_take); gen tells a slot's fills apart, so a worker whose slot was taken that way and filled again does nothing
pso_pend_ent g_pp[PSO_PEND_MAX];
pthread_mutex_t g_pp_mu = PTHREAD_MUTEX_INITIALIZER; pthread_cond_t g_pp_cv = PTHREAD_COND_INITIALIZER;
uint64_t g_pp_submit_mark, g_pp_taken, g_pp_stolen;   // Whether this submission has already been predicted (by submission serial); cumulative taken counts
_Atomic uint64_t g_pp_kicked;   // admissions by the submit thread and base-lookup workers; also read by timing summaries
_Atomic uint64_t g_pp_admit;   // speculative builds the predictions admitted (on the submit thread, or by a base lookup handed to the background: pso_bg_look)
_Atomic uint64_t g_bgl_n, g_bgl_done, g_bgl_found, g_bgl_ns;   // the predictions' base lookups handed to the background (pso_bg_look), finished, of them found a base (the key's own or its pulling one), and the workers' time
// Whether the submission's prediction (pso_predict_rest) runs now: once per submission, at its first new miss, a draw that waits or a draw that takes a stand-in and asks for its
// own build now (fresh). The prediction can only help draws it reaches before their first encode; a draw whose own build is already under way drew in an earlier frame, and so did
// the submission around it as a rule. Run at every first miss, it replayed the same submissions in every frame of an area's stand-in warm-up and found nothing new: Ocarina of
// Time's village arrival, 5,600-12,700 predictions in 3,000 frames, 1.4-1.6 s of replay; at the first new miss 270-310, 0.16-0.21 s, with as many builds admitted and as many
// draws waiting (issue #2438)
int pso_predict_due(int fresh) {
    if (!fresh || g_pp_submit_mark == ps_sub_serial()) return 0;
    g_pp_submit_mark = ps_sub_serial(); return 1;
}
int pso_pend_find(const pso_key *k) { for (int i = 0; i < PSO_PEND_MAX; i++) if (g_pp[i].used && !memcmp(&g_pp[i].k, k, sizeof *k)) return i; return -1; }
int hybrid_on(void);
// The queue of the builds hybrid draws asked for (the draw has a pulling stand-in, so nothing waits for them): serial queues at utility QoS, one per two performance cores, round
// robin. At user-initiated QoS on the global queue, a cold start's burst (777 builds on entering Zora's Domain, Breath of the Wild) ran on every core, beside the game's own threads,
// for the seconds it took. The prediction's builds (pso_pend_kick_next, and the guesses of pso_pend_kick: at most PSO_PEND_ACTIVE at a time) keep the global queue: they are draws
// of this submission that would wait, and a draw that reaches its build while still queued makes it itself (pso_pend_take)
dispatch_queue_t pp_bg_queue(void) {
    static dispatch_queue_t q[8]; static int n; static _Atomic unsigned rr; static dispatch_once_t once;
    dispatch_once(&once, ^{ int pc = 0; size_t sz = sizeof pc; if (sysctlbyname("hw.perflevel0.physicalcpu", &pc, &sz, NULL, 0) || pc < 2) pc = 2;
        n = pc / 2 > 8 ? 8 : pc / 2;
        for (int i = 0; i < n; i++) q[i] = dispatch_queue_create("dm.nvn.pso-bg", dispatch_queue_attr_make_with_qos_class(DISPATCH_QUEUE_SERIAL, QOS_CLASS_UTILITY, 0)); });
    return q[atomic_fetch_add(&rr, 1) % (unsigned)n];
}
// Draws that waited for their pipeline on the submit thread, by why no stand-in served them: 0 hybrid pipelines off, 1 merged pass or readable-tile fragment, 2 diagnostic fragment,
// 3 no pulling entry (layer-writing or transform feedback vertex shader, or no pulling library), 4 pulling base not made yet; count and time (prediction walks left out)
uint64_t g_pw_n[5], g_pw_ns[5];
const char *const g_pw_why[5] = {"hybrid off", "merged pass or readable tile", "diagnostic fragment", "no pulling entry", "pulling base not made yet"};
// Takes a slot for k (with g_pp_mu held): a free one, else the oldest finished entry no draw took (its worker no longer touches it). spec: 0 a demanded build; 1 a speculative guess,
// refused while PSO_PEND_ACTIVE speculative builds run; 2 a later draw of this submission, speculative but not refused. Returns the slot, -1 when refused or k is in the table already
int pso_pend_slot(const pso_key *k, int spec, uint32_t *gen) {
    int slot = -1, reclaim = -1, active = 0;
    if (pso_pend_find(k) >= 0) return -1;
    for (int i = 0; i < PSO_PEND_MAX; i++) {
        if (!g_pp[i].used) { if (slot < 0) slot = i; }
        else if (!g_pp[i].done) active += !g_pp[i].demand;
        else if (!g_pp[i].taking && (reclaim < 0 || g_pp[i].order < g_pp[reclaim].order)) reclaim = i;
    }
    if (spec == 1 && active >= PSO_PEND_ACTIVE) return -1;
    if (slot < 0) slot = reclaim;
    if (slot < 0) return -1;
    g_pp[slot].k = *k; g_pp[slot].ps = nil; g_pp[slot].d = nil; g_pp[slot].done = g_pp[slot].run = g_pp[slot].taking = g_pp[slot].archived = 0; g_pp[slot].used = 1; g_pp[slot].demand = !spec;
    g_pp[slot].order = ++g_pp_kicked; *gen = ++g_pp[slot].gen;
    return slot;
}
static void pso_pend_start_sb(int slot, uint32_t gen, MTLRenderPipelineDescriptor *d, uint64_t off, sb_pair sb, dispatch_queue_t q) {
    pthread_mutex_lock(&g_pp_mu); if (g_pp[slot].gen == gen) { g_pp[slot].d = d; g_pp[slot].off = off; g_pp[slot].sb = sb; } pthread_mutex_unlock(&g_pp_mu);   // only the submit thread takes a queued build, so none has yet
    dispatch_async(q, ^{ @autoreleasepool {   // The global queues and pp_bg_queue do not drain worker temporaries after each build.
        pthread_mutex_lock(&g_pp_mu);
        int go = g_pp[slot].used && g_pp[slot].gen == gen && !g_pp[slot].run; if (go) { g_pp[slot].run = 1; g_pp[slot].d = nil; }
        pthread_mutex_unlock(&g_pp_mu);
        if (!go) return;   // the draw made it itself
        NSError *e = nil; int arch = 0; id<MTLRenderPipelineState> ps = pso_build_ex_sb(d, off, sb, &e, 1, &arch);
        pthread_mutex_lock(&g_pp_mu); if (g_pp[slot].gen == gen) { g_pp[slot].ps = ps; g_pp[slot].archived = arch; g_pp[slot].done = 1; } g_pp_done_n++; pthread_cond_broadcast(&g_pp_cv); pthread_mutex_unlock(&g_pp_mu);
    } });
}
void pso_pend_start(int slot, uint32_t gen, MTLRenderPipelineDescriptor *d, uint64_t off, dispatch_queue_t q) {
    uint32_t s = (off & FN_OFF_SB) ? 0xFFFFFFFFu : 0u;
    pso_pend_start_sb(slot, gen, d, off, (sb_pair){s, s}, q);
}
// Admission of a build of d, the descriptor of k (spec as pso_pend_slot: 1 a speculative guess, which waits for no backlog in front of a demanded compile; 2 a later draw of
// this submission as the scan met it, admitted whatever runs). Any thread (g_pp_mu)
int pso_pend_kick_d(const pso_key *k, MTLRenderPipelineDescriptor *d, int spec, PsoPredictBudget *budget) {
    pthread_mutex_lock(&g_pp_mu); uint32_t gen = 0; int slot = -1;
    if (spec != 1 || !budget || budget->admitted < PSO_PREDICT_BUDGET) {
        slot = pso_pend_slot(k, spec, &gen);
        if (slot >= 0 && spec == 1 && budget) budget->admitted++;
    }
    pthread_mutex_unlock(&g_pp_mu);
    if (slot < 0) return 0;
    __unsafe_unretained NvShader *vs = (__bridge NvShader *)k->vs;
    __unsafe_unretained NvShader *fs = (__bridge NvShader *)k->fs;
    pso_pend_start_sb(slot, gen, d, pso_off(k, fs, 0), sb_pair_of(k, vs, fs), dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0));
    return 1;
}
static int pso_pend_kick_(const pso_key *k, NvShader *vs, NvShader *fs, int spec, PsoPredictBudget *budget) {   // the submit thread
    if (pso_gen_peek(&g_pso, &g_pso_warm, k)) return 0;
    if (ps_passdump_on()) { char _pdb[256]; snprintf(_pdb, sizeof _pdb, "J pipeline source=predict key=%016llx vs=%s fs=%s depth=%u stencil=%u samples=%u", (unsigned long long)nvn_hm_hash(k, sizeof *k), vs->key, fs ? fs->key : "-", k->dfmt, k->sfmt, k->samples); ps_passdump_log(_pdb); }
    return pso_pend_kick_d(k, pso_desc(k, vs, fs, nil, 0), spec, budget);
}
// Nonblocking admission of a speculative guess: no speculative backlog in front of a demanded compile; budget optionally bounds guesses per prediction
int pso_pend_kick(const pso_key *k, NvShader *vs, NvShader *fs, PsoPredictBudget *budget) { return pso_pend_kick_(k, vs, fs, 1, budget); }
// A later draw of this submission as the scan met it, which would wait for its pipeline: admitted whatever runs. Its draw takes it when built, or makes it at once while it is
// still queued (pso_pend_take), so it never waits behind the others; the Metal compiler service builds them side by side
int pso_pend_kick_next(const pso_key *k, NvShader *vs, NvShader *fs) { return pso_pend_kick_(k, vs, fs, 2, nil); }
// A pipeline served by a hybrid stand-in is a demand even if its background build has not finished when the process exits. Record it for the next start's prepare step,
// independently of build admission; the existing writer drops the identical completion row. The map bounds early recording to 65,536 keys and avoids serializing repeated
// stand-in draws (submit thread). DM_PSO_DEMAND_RECORD=0 keeps record-on-completion. Measurements and the prepare-time tradeoff: docs/reference/shaders.md.
nvn_hmap g_demand_rec = {.klen = sizeof(pso_key)};
void demand_record(const pso_key *k, NvShader *vs, NvShader *fs) {
    static int on = -1; if (on < 0) { const char *ev = getenv("DM_PSO_DEMAND_RECORD"); on = !(ev && !strcmp(ev, "0")); }
    if (!on || nvn_hm_get(&g_demand_rec, k) || g_demand_rec.n >= (1u << 16)) return;
    nvn_hm_put(&g_demand_rec, k, (void *)1);
    pso_skey sk; char shex[sizeof sk * 2 + 1]; pso_skey_from(k, vs, fs, 0, NULL, &sk); pso_skey_hex(&sk, shex);
    pso_record("R\t%s\n", shex);
    pso_user_record("R\t%s\n", shex);
}
// The build a hybrid draw or probe-frame marking draw asked for: outside the speculative limit, on pp_bg_queue
int pso_pend_demand_d(const pso_key *k, MTLRenderPipelineDescriptor *d, NvShader *fs) {
    if (!d) return 0;
    pthread_mutex_lock(&g_pp_mu); uint32_t gen = 0; int slot = pso_pend_slot(k, 0, &gen); pthread_mutex_unlock(&g_pp_mu);
    if (slot < 0) return 0;
    pso_pend_start_sb(slot, gen, d, pso_off(k, fs, 0), sb_pair_of(k, (__bridge NvShader *)k->vs, fs), pp_bg_queue());
    return 1;
}
int pso_pend_demand(const pso_key *k, NvShader *vs, NvShader *fs) {
    if (pso_gen_peek(&g_pso, &g_pso_warm, k)) return 0;
    return pso_pend_demand_d(k, pso_desc(k, vs, fs, nil, 0), fs);
}
// Called by the submit thread: a build in the table is taken (waited for while its worker runs it; made here at once while it is still queued, so a draw that waits waits for its
// own pipeline alone, not for the builds queued before it: Breath of the Wild's cold start waited 0.5-0.9 s for one pipeline behind a burst); nil when it is not in the table
id<MTLRenderPipelineState> pso_pend_take_a(const pso_key *k, int *archived_out) {
    if (archived_out) *archived_out = 0;
    pthread_mutex_lock(&g_pp_mu);
    int at = pso_pend_find(k); id<MTLRenderPipelineState> ps = nil;
    if (at >= 0 && !g_pp[at].done && !g_pp[at].run && g_pp[at].d) {
        MTLRenderPipelineDescriptor *d = g_pp[at].d; uint64_t off = g_pp[at].off; sb_pair sb = g_pp[at].sb; g_pp[at].d = nil; g_pp[at].used = 0; g_pp_stolen++;
        pthread_mutex_unlock(&g_pp_mu);
        NSError *e = nil; return pso_build_ex_sb(d, off, sb, &e, 1, archived_out);
    }
    if (at >= 0) {
        g_pp[at].taking = 1;   // lookup workers may admit/reclaim while the condition wait releases g_pp_mu
        while (!g_pp[at].done) pso_cond_wait(&g_pp_cv, &g_pp_mu);
        ps = g_pp[at].ps; if (archived_out) *archived_out = g_pp[at].archived;
        g_pp[at].ps = nil; g_pp[at].used = g_pp[at].taking = g_pp[at].archived = 0;
    }
    pthread_mutex_unlock(&g_pp_mu);
    return ps;
}
id<MTLRenderPipelineState> pso_pend_take(const pso_key *k) { return pso_pend_take_a(k, NULL); }
// Without waiting: 0 = not in the table; 1 = in it, still being built; 2 = built and taken into *out (nil when the build failed)
int pso_pend_try_a(const pso_key *k, id<MTLRenderPipelineState> *out, int *archived_out) {
    if (archived_out) *archived_out = 0;
    pthread_mutex_lock(&g_pp_mu);
    int at = pso_pend_find(k), st = at < 0 ? 0 : g_pp[at].done ? 2 : 1;
    *out = nil;
    if (st == 2) { *out = g_pp[at].ps; if (archived_out) *archived_out = g_pp[at].archived; g_pp[at].ps = nil; g_pp[at].d = nil; g_pp[at].used = g_pp[at].archived = 0; }
    pthread_mutex_unlock(&g_pp_mu);
    return st;
}
static int pso_pend_try(const pso_key *k, id<MTLRenderPipelineState> *out) { return pso_pend_try_a(k, out, NULL); }
// ---- Hybrid pipelines: a draw never waits for the Metal compiler ----
// On a pipeline miss the draw first takes its pipeline without compiling (the base made already, or in the pipeline archive: pso_build_ex(..., 0)). Failing that it draws with the
// pair's pulling pipeline (<key>_bp, dmsh_pull.py: no vertex descriptor; the vertex streams are read through a per-draw layout block, pull_bind), specialized with the draw's colour
// state, while the pipeline for its vertex layout is built in the background (pso_pend_demand); a later draw takes that one when it is ready (pso_pend_try). The pulling pipeline costs
// vertex time (the run-time format decode: about 1 ms per million vertices on an M2 Max), so it only bridges those frames. Both compute the same positions: [[position, invariant]],
// built with preserved invariance, from bit-identical inputs (t_pull.m, t_pull_inv.m). Only a pulling base already made or in the archive is used (the prebuild makes them); otherwise
// the draw waits as before and the pulling base is built in the background for the pair's next miss. Not for merged passes, readable-tile or diagnostic fragments, layer-writing or
// transform feedback vertex shaders. DM_PSO_HYBRID=0 turns it off
int hybrid_on(void) {
    static int v = -1;
    if (v < 0) { const char *e = getenv("DM_PSO_HYBRID"); pso4_init(); v = g_comp4 && !(e && !strcmp(e, "0")); if (!v) MLOG("hybrid pipelines off: a draw whose pipeline is not built yet waits for it"); }
    return v;
}
nvn_hmap g_pso_hy = {.klen = sizeof(pso_key)};   // pulling pipelines by the key they stand in for (submit thread)
nvn_hmap g_pso_hy_evict = {.klen = sizeof(pso_key)}, g_pso_hy_warm = {.klen = sizeof(pso_key)};
int g_pso_pull;   // the pipeline pso_get_ returned reads its vertex streams through the layout block
_Atomic uint64_t g_hy_draws, g_hy_made, g_hy_none, g_hy_kicked, g_hy_ns;   // draws with a pulling pipeline, pulling pipelines made, misses with no pulling base ready, pulling bases built for later, time
static NSMutableSet<NSData *> *g_hy_kick_set; static os_unfair_lock g_hy_lock = OS_UNFAIR_LOCK_INIT;
MTLRenderPipelineDescriptor *pso_desc_pull(const pso_key *k, NvShader *vs, NvShader *fs) {   // pso_desc's pipeline with the pulling entry point and no vertex descriptor
    if (k->bias_clamp) return nil;
    id<MTLFunction> pf = pull_fn(vs); if (!pf) return nil;
    MTLRenderPipelineDescriptor *d = pso_desc(k, vs, fs, nil, 0);
    d.vertexFunction = pf; d.vertexDescriptor = [MTLVertexDescriptor vertexDescriptor];
    if (!d.label) d.label = PSO_PULL;   // keep unspecialized pulling base (preserve PSO_WHOLE for reads_prim_id / PSO_FACE)
    return d;
}
// A pulling base neither made nor archived: built in the background for the pair's next miss, once (any thread)
void hy_base_kick_sb(MTLRenderPipelineDescriptor *d, uint64_t off, sb_pair sb) {
    pbase_key bk; pbase_key_of_sb(d, off, sb, &bk); NSData *kd = [NSData dataWithBytes:&bk length:sizeof bk];
    os_unfair_lock_lock(&g_hy_lock); if (!g_hy_kick_set) g_hy_kick_set = [NSMutableSet set];
    int fresh = ![g_hy_kick_set containsObject:kd]; if (fresh) [g_hy_kick_set addObject:kd]; os_unfair_lock_unlock(&g_hy_lock);
    if (fresh) { g_hy_kicked++; dispatch_async(pp_bg_queue(), ^{ @autoreleasepool { NSError *be = nil; (void)pso_build_ex_sb(d, off, sb, &be, 1, NULL); } }); }
}
id<MTLRenderPipelineState> hybrid_get(const pso_key *k, NvShader *vs, NvShader *fs) {
    __unsafe_unretained id<MTLRenderPipelineState> h = (__bridge id<MTLRenderPipelineState>)pso_gen_get(&g_pso_hy, &g_pso_hy_evict, &g_pso_hy_warm, k);
    if (h) return h;
    MTLRenderPipelineDescriptor *d = vs->has_pull ? pso_desc_pull(k, vs, fs) : nil;
    if (!d) return nil;
    NSError *e = nil; uint64_t off = (k->border ? 0u : FN_OFF_BORDER) | (k->sparse ? 0u : FN_OFF_SPARSE) | (k->sb_checked ? 0u : FN_OFF_SB) | (k->gmem_wide ? FN_OFF_GMEM_WIDE : 0u);   // pair archive specialization (pre_fn, pso_offline.py): dynamic dm_bz_fc/dm_rop_fc serves every blend/ROP state of the pair; dm_sparse_off and dm_sb_fits all-fit for the common fast path
    sb_pair sb = sb_pair_of(k, vs, fs);
    int arch = 0;
    id<MTLRenderPipelineState> ps = pso_build_ex_sb(d, off, sb, &e, 0, &arch);
    if (!ps) { if (!k->icb) hy_base_kick_sb(d, off, sb); g_hy_none++; return nil; }
    g_hy_made++; pso_gen_put(&g_pso_hy, &g_pso_hy_evict, &g_pso_hy_warm, k, ps, arch);
    return ps;
}
// The pipeline of a layout ps_pull_conversion picks: the pulling entry, no vertex descriptor, the key's colour state (pso_desc_pull), made as any pipeline is (pso_build: from the base
// made or archived, else compiled; through the MTLDevice without the Metal 4 compiler), so a draw that would wait for its layout's pipeline waits for this one instead. With hybrid
// pipelines on and the layout's own pipeline already made (an earlier run's prewarm list, or before this rule), that one draws, converting on the CPU, until the pulling base
// is made in the background (hybrid_get): no draw waits for it. Kept with the hybrid stand-ins (g_pso_hy, the same pipelines); one that fails is not tried again, and its draws
// convert on the CPU. The key goes into the prewarm lists as the layout's (warm_task makes this pipeline for it)
nvn_hmap g_pso_pull_fail = {.klen = sizeof(pso_key)};
id<MTLRenderPipelineState> pull_pso(const pso_key *k, NvShader *vs, NvShader *fs) {
    __unsafe_unretained id<MTLRenderPipelineState> h = (__bridge id<MTLRenderPipelineState>)pso_gen_get(&g_pso_hy, &g_pso_hy_evict, &g_pso_hy_warm, k);
    if (h) return h;
    if (hm_get_id(&g_pso_pull_fail, k)) return nil;
    if (hybrid_on() && pso_gen_peek(&g_pso, &g_pso_warm, k)) return hybrid_get(k, vs, fs);
    MTLRenderPipelineDescriptor *d = pso_desc_pull(k, vs, fs);
    NSError *e = nil; uint64_t t0 = bp_now(); int arch = 0; id<MTLRenderPipelineState> ps = d ? pso_build_ex_sb(d, pso_off(k, fs, 0), sb_pair_of(k, vs, fs), &e, 1, &arch) : nil;
    g_bp_pso_n++; g_bp_pso_ns += bp_now() - t0;
    if (!ps) {
        if (d && !k->icb) MLOG("[RED] pulling pipeline for vertex %s fragment %s: %s (its draws convert their vertex attributes on the CPU)", vs->key, fs ? fs->key : "-", e.localizedDescription.UTF8String);
        hm_put_id(&g_pso_pull_fail, k, NSNull.null); return nil;
    }
    pso_gen_put(&g_pso_hy, &g_pso_hy_evict, &g_pso_hy_warm, k, ps, arch); g_hy_made++;
    pso_skey sk; char hex[sizeof sk * 2 + 1]; pso_skey_from(k, vs, fs, 0, NULL, &sk); pso_skey_hex(&sk, hex);
    pso_record("R\t%s\n", hex); pso_user_record("R\t%s\n", hex);
    return ps;
}
void mtl_hybrid_stats(uint64_t *draws, uint64_t *made, uint64_t *none) { *draws = g_hy_draws; *made = g_hy_made; *none = g_hy_none; }
// The pipeline time line of the timing summary (hle_nvn.c), the difference since the last call
void mtl_pso_line(char *o, size_t n) {
    // A background admission may also finish between independent loads: snapshot
    // all three together so in-flight cannot underflow from mixed instants.
    pthread_mutex_lock(&g_pp_mu); uint64_t kicked = g_pp_kicked, done = g_pp_done_n, stolen = g_pp_stolen; pthread_mutex_unlock(&g_pp_mu);
    static uint64_t p[28];
    uint64_t v[28] = {
        g_bp_pso_ns, g_bp_lib_ns, g_pt_hit_n, g_pt_hit_ns, g_pt_miss_n, g_pt_miss_ns, g_pb_spec, g_pt_spec_ns, g_pb_built, g_pt_comp_ns,
        g_pt_pred_n, g_pt_pred_ns, g_hy_draws, g_hy_made, kicked, done, stolen, g_hy_none, g_pp_admit, g_bgl_n, g_bgl_found, g_bgl_ns,
        atomic_load_explicit(&g_arch_hit_comp_n, memory_order_relaxed), atomic_load_explicit(&g_arch_hit_comp_ns, memory_order_relaxed),
        atomic_load_explicit(&g_arch_hit_unopen_n, memory_order_relaxed), atomic_load_explicit(&g_arch_hit_unopen_ns, memory_order_relaxed),
        atomic_load_explicit(&g_arch_hit_dir_n, memory_order_relaxed), atomic_load_explicit(&g_arch_hit_dir_ns, memory_order_relaxed),
    };
    uint64_t d[28]; for (int i = 0; i < 28; i++) d[i] = v[i] - p[i];
    char by_path[160] = "";
    if (d[22] || d[24] || d[26])
        snprintf(by_path, sizeof by_path, "; archive hits by path: lookupArchives %llu / %.1f ms, direct unopened %llu / %.1f ms, direct %llu / %.1f ms",
                 (unsigned long long)d[22], d[23] / 1e6, (unsigned long long)d[24], d[25] / 1e6, (unsigned long long)d[26], d[27] / 1e6);
    snprintf(o, n, "on the submit thread pipelines %.1f ms, shader libraries %.1f ms, predictions %llu / %.1f ms (builds admitted %llu); all threads: archive lookups found %llu / %.1f ms, found none %llu / %.1f ms%s, "
             "specializations %llu / %.1f ms, bases compiled %llu / %.1f ms; draws with a hybrid pipeline %llu (%llu pulling pipelines made, %llu misses with no pulling base ready); background builds kicked %llu, done %llu, made by the draw %llu, in flight %llu; base lookups handed to the background %llu (found %llu, %.1f ms)",
             d[0] / 1e6, d[1] / 1e6, (unsigned long long)d[10], d[11] / 1e6, (unsigned long long)d[18], (unsigned long long)d[2], d[3] / 1e6, (unsigned long long)d[4], d[5] / 1e6, by_path, (unsigned long long)d[6], d[7] / 1e6,
             (unsigned long long)d[8], d[9] / 1e6, (unsigned long long)d[12], (unsigned long long)d[13], (unsigned long long)d[17], (unsigned long long)d[14], (unsigned long long)d[15], (unsigned long long)d[16], (unsigned long long)(v[14] - v[15] - v[16]),
             (unsigned long long)d[19], (unsigned long long)d[20], d[21] / 1e6);
    memcpy(p, v, sizeof p);
    static uint64_t pn[5], pns[5]; size_t o2 = strlen(o);
    o2 += snprintf(o + o2, n > o2 ? n - o2 : 0, "; draws that waited:");
    for (int i = 0; i < 5; i++) if (g_pw_n[i] > pn[i]) o2 += snprintf(o + o2, n > o2 ? n - o2 : 0, " %s %llu / %.1f ms,", g_pw_why[i], (unsigned long long)(g_pw_n[i] - pn[i]), (g_pw_ns[i] - pns[i]) / 1e6);
    memcpy(pn, g_pw_n, sizeof pn); memcpy(pns, g_pw_ns, sizeof pns);
    static uint64_t pca, pcr, pcb, pcl, pcn; uint64_t ca = g_cps_arch, cr = g_cps_run, cb = g_cps_built, cl = g_cps_look_ns, cn = g_cps_build_ns;   // compute pipelines (cps_new)
    if (ca > pca || cr > pcr || cb > pcb)
        snprintf(o + o2, n > o2 ? n - o2 : 0, "; compute pipelines from the archive bundled with the app %llu, from this device's archive %llu, built %llu (%.1f ms looking up, %.1f ms building)",
                 (unsigned long long)(ca - pca), (unsigned long long)(cr - pcr), (unsigned long long)(cb - pcb), (cl - pcl) / 1e6, (cn - pcn) / 1e6);
    uint64_t bc_draws = 0, bc_skipped_fs = 0;
    ps_bc_stats(&bc_draws, &bc_skipped_fs);
    if (bc_draws || bc_skipped_fs) {
        size_t o3 = strlen(o);
        snprintf(o + o3, n > o3 ? n - o3 : 0, "; bias-clamp draws %llu (skipped active-FS %llu, vs libs %llu)",
                 (unsigned long long)bc_draws, (unsigned long long)bc_skipped_fs, (unsigned long long)g_bc_loaded);
    }
    pca = ca; pcr = cr; pcb = cb; pcl = cl; pcn = cn;
}

// ---- Prebuild: the base of every shader pair of the game, into the pipeline archive ----
// For each pair in the profile's shader_pairs.tsv, the base a hybrid draw needs: the pulling vertex entry (<key>_bp; a vertex shader without stage inputs: its own entry), the pixel
// shader, no vertex descriptor, one sample, no alpha-to-coverage, the colour state unspecialized: the descriptor pso_desc_pull / pso_desc make at run time, so the archive gives it back
// there (the archive matches libraries by content). Bases already in the archive are skipped; what is built goes into the archive, rolled every ARCH_PERIOD_MAX bases (the serializer holds
// what it captured until written, batched in waves of ARCH_SER_BATCH during bulk prebuild / prepare on macOS). Runs once per chain version, depth mode and pair list, and again when a library file it lacked arrives (pso_archive/prebuilt.tsv, pre_stamp_done): in the app after the prewarm, on a background queue at utility QoS
// (DM_PSO_PREBUILD=0: not at all), or as a tool on the Mac (DM_PSO_PREBUILD=tool: build, write, exit). Vertex shaders that write the layer, pairs whose vertex shader has stage
// inputs but no pulling library, and integer-output or multisampled bases are left to the draws. An app that bundles these bases made offline (DM_PSO_BUNDLE, pso_bundle_covers)
// builds none of them, only the pairs that archive left to the device (rest_pairs.tsv beside it: functions with constants)
_Atomic int g_pre_running, g_pre_flushing; _Atomic int g_pre_next, g_pre_done, g_pre_built, g_pre_archived, g_pre_skipped, g_pre_failed;   // g_pre_next: pairs handed to a worker
int g_pre_tail_ms = 10000;   // bounded wait in prepare_prebuild for the last in-flight compiles after every pair is handed out (tests may shorten)
// Pairs whose base failed to build, kept with the system build and the stamp they failed under (prebuild_failed.tsv beside prebuilt.tsv): prebuilt.tsv is written with them, and a
// later start with both the same leaves them to the draws instead of building them again, which would fail the same way (Metal reports a compile that its compiler service
// could not finish only after retrying it itself: Super Mario Odyssey's alRenderMaterialUber at -O2, 33.7 minutes, on every start in the background). Another system build (a new
// GPU compiler) or another stamp tries them again. g_pre_known: those lines by pair ("vertex<TAB>pixel"); g_pre_fails: this run's new lines
static NSDictionary<NSString *, NSString *> *g_pre_known; static NSMutableArray<NSString *> *g_pre_fails; static os_unfair_lock g_pre_fail_lock = OS_UNFAIR_LOCK_INIT;
_Atomic int g_pre_known_n;   // pairs left to the draws because they failed on an earlier start
// Pairs whose capture found one of its shader functions under way in another (fn_claim): put back with those functions (k, n) and built once none of them is under way. g_pre_later,
// under g_fn_mu, so a worker picks one whose functions are free and a release (fn_release) wakes the ones waiting for one; g_pre_deferred: the put-backs this prebuild
static PreLater *g_pre_later; static int g_pre_later_n, g_pre_later_cap; _Atomic int g_pre_deferred;
static void pre_later_put(const PreLater *l) {
    pthread_mutex_lock(&g_fn_mu);
    if (g_pre_later_n == g_pre_later_cap) {
        int cap = g_pre_later_cap ? g_pre_later_cap * 2 : 256; PreLater *m = realloc(g_pre_later, (size_t)cap * sizeof *m);
        if (!m) abort();
        g_pre_later = m; g_pre_later_cap = cap;
    }
    g_pre_later[g_pre_later_n++] = *l; g_pre_deferred++;
    pthread_cond_broadcast(&g_fn_cv); pthread_mutex_unlock(&g_fn_mu);
}
// → 1 and *l: a put-back pair none of whose functions is under way, taken off the list. wait: until there is one, without a limit: what it waits for is a compile under way, which
// holds its worker as long, so one that does not return (#294) keeps the prebuild from finishing either way. → 0: none (wait: none left, or the process is ending)
static int pre_later_take(PreLater *l, int wait) {
    pthread_mutex_lock(&g_fn_mu);
    for (;;) {
        for (int i = 0; i < g_pre_later_n; i++)
            if (!fn_busy(g_pre_later[i].k, g_pre_later[i].n) && g_fn_nbusy + g_pre_later[i].n <= FN_BUSY_MAX) {
                *l = g_pre_later[i]; g_pre_later[i] = g_pre_later[--g_pre_later_n]; pthread_mutex_unlock(&g_fn_mu); return 1;
            }
        if (!wait || !g_pre_later_n || atomic_load(&g_warm_stop)) break;
        struct timespec until; clock_gettime(CLOCK_REALTIME, &until); until.tv_sec++;   // the process ending sets no condition: looked at every second
        pthread_cond_timedwait(&g_fn_cv, &g_fn_mu, &until);
    }
    pthread_mutex_unlock(&g_fn_mu);
    return 0;
}
// Pairs with a library file the app does not carry (an IPA packed without the pulling libraries _bp.metallib, then run with DM_PSO_MTL4=1; a shader a partial build has not made yet):
// their bases cannot be made yet, so the stamp names one such file (pre_device_stamp) and a later start builds them once it is there. g_pre_nolib_file: the first one seen in this
// run, a name in the library, under g_pre_fail_lock
_Atomic int g_pre_nolib; static NSString *g_pre_nolib_file;
// Whether the library has the file: in its folder or in its image (msl_image_file), as msl_data and lib_from_file read it
static int msl_has(NSString *path) { romfs_img *m; return !access(path.fileSystemRepresentation, F_OK) || msl_image_file(path, &m) != NULL; }
// 1 (and the file noted) when the library lacks <key><suffix>
int pre_lib_absent(NSString *key, NSString *suffix) {
    NSString *name = [key stringByAppendingString:suffix];
    if (msl_has([msl_dir_at(msl_lib_index(key)) stringByAppendingPathComponent:name])) return 0;
    g_pre_nolib++; os_unfair_lock_lock(&g_pre_fail_lock); if (!g_pre_nolib_file) g_pre_nolib_file = name; os_unfair_lock_unlock(&g_pre_fail_lock);
    return 1;
}
static NSString *pre_fail_head(NSString *want) { return [arch_os_build() stringByAppendingString:want]; }   // what a failure list must have been written for
// The failure list at path, by pair, when it was written for this system build and stamp (else empty). *other: a list written for another system build or stamp exists
static NSDictionary<NSString *, NSString *> *pre_fail_load(NSString *path, NSString *want, int *other) {
    NSString *txt = [NSString stringWithContentsOfFile:path encoding:NSUTF8StringEncoding error:nil];
    *other = 0; if (!txt) return @{};
    NSMutableString *head = [NSMutableString string]; NSMutableDictionary<NSString *, NSString *> *pairs = [NSMutableDictionary dictionary];
    for (NSString *l in [txt componentsSeparatedByString:@"\n"]) {
        if (!l.length || [l hasPrefix:@"#"]) continue;
        NSArray<NSString *> *c = [l componentsSeparatedByString:@"\t"];
        if (c.count >= 3 && [c[0] isEqualToString:@"fail"]) pairs[[NSString stringWithFormat:@"%@\t%@", c[1], c[2]]] = l;
        else [head appendFormat:@"%@\n", l];
    }
    if ([head isEqualToString:pre_fail_head(want)]) return pairs;
    *other = 1; return @{};
}
MTL4FunctionDescriptor *pre_fn(id<MTLLibrary> lib, NSString *name) {   // the pair archive's specialization: unused border corrections off, dynamic blend/ROP words so one base serves every blend/ROP state, KK3 per runtime OS (pso_offline.py HOST_CONSTANTS, hybrid_get)
    id<MTLFunction> f = [lib newFunctionWithName:name]; if (!f) return nil;
    MTL4LibraryFunctionDescriptor *ld = [MTL4LibraryFunctionDescriptor new]; ld.library = lib; ld.name = name;
    NSDictionary *fc = f.functionConstantsDictionary;
    if (!fc.count) return ld;
    uint32_t hm = fc_host_mask(fc);
    MTLFunctionConstantValues *cv = [MTLFunctionConstantValues new];
    if (hm & FC_HOST_BORDER) fc_set_bool(cv, DMSH_BORDER_FC, YES);
    if (hm & FC_HOST_BZ) fc_set_uint(cv, DMSH_BLEND_ZERO_FC, DMSH_BLEND_FC_DYNAMIC);
    if (hm & FC_HOST_ROP) fc_set_uint(cv, DMSH_BLEND_ROUND_FC, DMSH_BLEND_FC_DYNAMIC);
    if (hm & FC_HOST_POOL_MARK) fc_set_bool(cv, DMSH_POOL_MARK_FC, NO);
    if (hm & FC_HOST_SPARSE) fc_set_bool(cv, DMSH_SPARSE_OFF_FC, YES);
    if (hm & FC_HOST_SB_FITS) fc_set_uint(cv, DMSH_SB_FITS_FC, ps_sw_on(sb_fits_mode()) ? 0xFFFFFFFFu : 0u);
    if (hm & FC_HOST_GMEM_WIDE) fc_set_bool(cv, DMSH_GMEM_WIDE_FC, NO);
    fc_set_mwa(cv, fc);
    return fn4_spec_desc(ld, cv);
}
NSDictionary *pre_json(NSString *key) { NSData *d = msl_data([NSString stringWithFormat:@"%@/%@_b.json", msl_dir_at(msl_lib_index(key)), key]); return d ? [NSJSONSerialization JSONObjectWithData:d options:0 error:nil] : nil; }
// The base of one pair as the draws make it (pso_desc_pull / pso_desc), or nil when the pair is left to the draws. Call inside an autorelease pool
MTL4RenderPipelineDescriptor *pre_desc(NSString *vk, NSString *fk, int zero) {
    NSDictionary *vj = pre_json(vk), *fj = pre_json(fk);
    if ((!vj && pre_lib_absent(vk, @"_b.json")) || (!fj && pre_lib_absent(fk, @"_b.json"))) return nil;
    if (!vj || !fj || ![vj[@"chain"] isEqual:@(DMSH_CHAIN)] || ![fj[@"chain"] isEqual:@(DMSH_CHAIN)]) return nil;
    if (vj[@"mesh_stage"]) return nil;   // a mesh shader's pair (shader_pairs.tsv holds them for its padding): mesh pipelines are built at the draw (nvn_geometry.inc mtk_pso), no base
    NSString *ventry = zero && vj[@"entry_z"] ? vj[@"entry_z"] : vj[@"entry"], *fentry = fj[@"entry"] ?: @"main0";
    int pull = [vj[@"pull"] isKindOfClass:[NSDictionary class]];
    if (pull) ventry = side_entry(vj[@"pull"], zero && vj[@"entry_z"] ? @"entry_z" : @"entry", ventry);   // its name in the pulling library, as shader_load gives pull_load
    if (!pull && [vj[@"vertex_inputs"] count]) return nil;   // stage inputs and no pulling library: its pipelines need the draw's layout
    if ([vj[@"layer_out"] boolValue]) return nil;   // writes the layer (as shader_load takes it): its pipelines take an input primitive class (pso_desc), no pulling pipeline
    NSDictionary *fr = fj[@"raster"]; if ([fr isKindOfClass:[NSDictionary class]] && [fr[@"primitive_id"] intValue]) return nil;   // reads the primitive ID: its pipelines are built whole (pso_build_ex), no base
    NSError *e = nil;
    if (pre_lib_absent(vk, pull ? @"_bp.metallib" : @"_b.metallib") || pre_lib_absent(fk, @"_b.metallib")) return nil;
    id<MTLLibrary> vl = lib_from_file([NSString stringWithFormat:@"%@/%@%@.metallib", msl_dir_at(msl_lib_index(vk)), vk, pull ? @"_bp" : @"_b"], &e);
    if (!vl) return nil;
    id<MTLLibrary> fl = lib_from_file([NSString stringWithFormat:@"%@/%@_b.metallib", msl_dir_at(msl_lib_index(fk)), fk], &e);
    MTL4FunctionDescriptor *vf = pre_fn(vl, ventry), *ff = fl ? pre_fn(fl, fentry) : nil;
    if (!vf || !ff) return nil;
    MTL4RenderPipelineDescriptor *m = [MTL4RenderPipelineDescriptor new];
    m.vertexFunctionDescriptor = vf; m.fragmentFunctionDescriptor = ff; m.vertexDescriptor = [MTLVertexDescriptor vertexDescriptor]; m.rasterSampleCount = 1;
    for (int i = 0; i < 8; i++) { MTL4RenderPipelineColorAttachmentDescriptor *a = m.colorAttachments[i];
        a.pixelFormat = MTLPixelFormatUnspecialized; a.writeMask = MTLColorWriteMaskUnspecialized; a.blendingState = MTL4BlendStateUnspecialized;
        a.sourceRGBBlendFactor = a.destinationRGBBlendFactor = a.sourceAlphaBlendFactor = a.destinationAlphaBlendFactor = MTLBlendFactorUnspecialized;
        a.rgbBlendOperation = a.alphaBlendOperation = MTLBlendOperationUnspecialized; }
    return m;
}
int arch_index_has(MTL4PipelineDescriptor *d, int plain, int *need_compact, uint64_t *key_out);
int arch_index_has_sparse(MTL4PipelineDescriptor *d, int plain, int *need_compact, uint64_t *key_out, MTL4PipelineDescriptor **fb_used);
// → 1 when another capture has one of its shader functions (fn_claim; never waited for here): the pair is not built, l->k and l->n name its functions (the prebuild puts it back)
static int pre_pair(NSString *vk, NSString *fk, int zero, PreLater *l) {
    @autoreleasepool {
        if (g_pre_known.count && g_pre_known[[NSString stringWithFormat:@"%@\t%@", vk, fk]]) { g_pre_skipped++; g_pre_known_n++; return 0; }
        MTL4RenderPipelineDescriptor *m = pre_desc(vk, fk, zero);
        if (!m) { g_pre_skipped++; return 0; }
        if (arch_index_has_sparse(m, 0, NULL, NULL, NULL)) { g_pre_archived++; return 0; }
        NSError *e = nil; int busy = 0; id ps = arch_capture_sparse_try(m, &e, 0, NULL, 0, &busy, NULL);
        if (busy) { l->n = fn_ids(m, l->k); return 1; }
        if (ps) g_pre_built++;
        else {
            if (g_pre_failed++ < 4) MLOG("[RED] pipeline prebuild: the base of %s + %s failed: %s", vk.UTF8String, fk.UTF8String, e.localizedDescription.UTF8String);
            NSString *why = [[[e.localizedDescription ?: @"no error" componentsSeparatedByCharactersInSet:NSCharacterSet.whitespaceAndNewlineCharacterSet]
                              filteredArrayUsingPredicate:[NSPredicate predicateWithFormat:@"length > 0"]] componentsJoinedByString:@" "];
            os_unfair_lock_lock(&g_pre_fail_lock); [g_pre_fails addObject:[NSString stringWithFormat:@"fail\t%@\t%@\t%@", vk, fk, why]]; os_unfair_lock_unlock(&g_pre_fail_lock);
        }
    }
    return 0;
}
// What a prebuild covers (prebuilt.tsv): the chain version, the depth mode, and the pair lists' length in bytes and SHA-256 (first 16 hex digits). dm/gfx/tools/pso_offline.py writes
// the same for the archive it makes offline, from the same files
NSString *pre_stamp(NSString *txt, int zero) {
    NSData *d = [txt dataUsingEncoding:NSUTF8StringEncoding]; uint8_t h[CC_SHA256_DIGEST_LENGTH]; CC_SHA256(d.bytes, (CC_LONG)d.length, h);
    return [NSString stringWithFormat:@"chain\t%s\ndepth\t%s\npairs\t%lu\t%02x%02x%02x%02x%02x%02x%02x%02x\n", DMSH_CHAIN, zero ? "near=0" : "near=-w", (unsigned long)d.length,
            h[0], h[1], h[2], h[3], h[4], h[5], h[6], h[7]];
}
// The device's own prebuilt.tsv: that stamp, then whether the run found every library file its pairs need: "libs all", or "libs missing <file>" naming one it lacked (pre_lib_absent).
// The stamp describes the pair lists, not the libraries the app carries, which a later package of the same chain can add (an IPA packed with the pulling libraries), so a stamp
// that names a file counts as done only while the library still lacks it. A stamp without this line was written before it existed and may hide pairs left out for an absent
// library, so it does not count as done; the bases already in the archive make that one more run short. The archive made offline keeps the stamp alone (pso_bundle_covers)
static NSString *pre_device_stamp(NSString *want) { return g_pre_nolib_file ? [want stringByAppendingFormat:@"libs\tmissing\t%@\n", g_pre_nolib_file] : [want stringByAppendingString:@"libs\tall\n"]; }
static int pre_stamp_done(NSString *have, NSString *want) {
    if (![have hasPrefix:want]) return 0;
    NSString *libs = [have substringFromIndex:want.length], *head = @"libs\tmissing\t";
    if ([libs isEqualToString:@"libs\tall\n"]) return 1;
    if (![libs hasPrefix:head] || ![libs hasSuffix:@"\n"] || libs.length <= head.length + 1) return 0;
    NSString *name = [libs substringWithRange:NSMakeRange(head.length, libs.length - head.length - 1)];
    if ([name rangeOfCharacterFromSet:[NSCharacterSet characterSetWithCharactersInString:@"/\t\n"]].location != NSNotFound) return 0;
    return !msl_has([msl_dir_at(msl_lib_index(name)) stringByAppendingPathComponent:name]);   // still absent: the same app, nothing more to build
}
NSString *pre_pair_key(NSString *vk, NSString *fk) { return [NSString stringWithFormat:@"%@\t%@", vk, fk]; }
void pre_parse_into(NSString *txt, NSMutableArray<NSArray<NSString *> *> *pairs, NSMutableSet<NSString *> *seen) {   // (vertex key, pixel key) per line, without empty lines, comments, # cover padding sections and repeated lines
    int cover = 0;
    for (NSString *l in [txt componentsSeparatedByString:@"\n"]) {
        if (!l.length) continue;
        if ([l hasPrefix:@"#"]) {
            if ([l isEqualToString:@"# cover"] || [l hasPrefix:@"# cover:"] || [l hasPrefix:@"# cover "] || [l hasPrefix:@"# cover\t"]) cover = 1;
            else if ([l hasPrefix:@"# kind:"]) cover = 0;
            continue;
        }
        if (cover) continue;
        NSArray<NSString *> *c = [l componentsSeparatedByString:@"\t"];
        if (c.count < 2) continue;
        NSString *key = c.count == 2 ? l : pre_pair_key(c[0], c[1]);
        if ([seen containsObject:key]) continue;
        [seen addObject:key];
        if (pairs) [pairs addObject:c];
    }
}
NSArray<NSArray<NSString *> *> *pre_parse(NSString *txt) {
    NSMutableArray<NSArray<NSString *> *> *pairs = [NSMutableArray array]; NSMutableSet<NSString *> *seen = [NSMutableSet set];
    pre_parse_into(txt, pairs, seen);
    return pairs;
}
NSArray<NSArray<NSString *> *> *pre_parse_files(NSArray<NSString *> *texts) {   // parse each file independently so a # cover section never hides a headerless later file
    NSMutableArray<NSArray<NSString *> *> *pairs = [NSMutableArray array]; NSMutableSet<NSString *> *seen = [NSMutableSet set];
    for (NSString *t in texts) pre_parse_into(t, pairs, seen);
    return pairs;
}
// Whether the archive bundled with the app (pso_bundle_open) holds this run's prebuild: its prebuilt.tsv is the stamp the device would write for these pairs and this depth mode,
// and a probe of up to 16 pairs spread over the list (not those it left to the device, rest) finds every base it makes in it (an archive that opens but whose binaries this system
// does not take finds none)
static const char *stamp_line(NSString *st) {   // a stamp on one line, for the log
    return [[[st stringByTrimmingCharactersInSet:NSCharacterSet.newlineCharacterSet] stringByReplacingOccurrencesOfString:@"\n" withString:@"; "] stringByReplacingOccurrencesOfString:@"\t" withString:@" "].UTF8String;
}
int pso_bundle_covers(NSArray<NSArray<NSString *> *> *pairs, NSString *want, int zero, NSString *rest) {
    NSString *have = [NSString stringWithContentsOfFile:[g_bundle_dir stringByAppendingPathComponent:@"prebuilt.tsv"] encoding:NSUTF8StringEncoding error:nil];
    if (![have isEqualToString:want]) {
        MLOG("pipeline archive bundled with the app: made for %s, this run needs %s: the device builds the bases it does not hold%s", have ? stamp_line(have) : "(no prebuilt.tsv)", stamp_line(want),
             have && [have rangeOfString:zero ? @"depth\tnear=-w" : @"depth\tnear=0"].location != NSNotFound ? " (the game's depth mode is not the one built for: the profile key depth_mode)" : "");
        return 0;
    }
    if (!g_arch_bundle_whole) {   // its bases are found where the files are here, but those of a missing file only where a sample happens to fall
        MLOG("pipeline archive bundled with the app: one of its files is missing or did not open (above): the device builds the bases it does not hold");
        return 0;
    }
    NSMutableSet<NSString *> *left = [NSMutableSet set];
    if (rest.length) pre_parse_into(rest, nil, left);
    NSMutableArray<NSArray<NSString *> *> *cand = [NSMutableArray array];
    for (NSArray<NSString *> *p in pairs) if (!left.count || ![left containsObject:pre_pair_key(p[0], p[1])]) [cand addObject:p];
    uint64_t t0 = bp_now(); int probed = 0, found = 0; NSUInteger n = cand.count;
    for (NSUInteger k = 0; k < PRE_PROBE && k < n; k++) @autoreleasepool {
        NSArray<NSString *> *p = cand[k * n / MIN(n, (NSUInteger)PRE_PROBE)];
        MTL4RenderPipelineDescriptor *m = pre_desc(p[0], p[1], zero);
        if (!m) continue;
        probed++;
        int hit = bundle_render(m) != nil;
        if (!hit) {
            MTL4RenderPipelineDescriptor *fb = (MTL4RenderPipelineDescriptor *)mtl4_desc_sparse_off_false(m);
            if (fb) hit = bundle_render(fb) != nil;
        }
        found += hit;
    }
    int ok = probed > 0 && found == probed;   // skipped samples give no evidence that this system can take a base from the archive
    MLOG("pipeline archive bundled with the app: %s (%d of %d probed bases found, %.1f ms)%s", ok ? "holds the bases of every shader pair" : "this system does not take its bases",
         found, probed, (bp_now() - t0) / 1e6, ok ? "" : ": the device builds them");
    return ok;
}
// The prebuild tool's workers: each waits on one synchronous compile, so as many as Metal's compiler runs at once (maximumConcurrentCompilationTaskCount); the device's active cores where Metal
// does not say. Not hw.perflevel0: on the chips with three core levels that is only the Super cores (2 on an M6, 5 on an M5 Pro), which gave the tool 1 and 4 workers
// (docs/reference/shaders.md, A prebuild pool sized from the Super cores). The prepare step keeps the active cores (no measurement on an iPhone, where this count is unread), the background pools a share of level 0
int compile_tasks(void) {
    NSUInteger n = [(id)g_dev respondsToSelector:@selector(maximumConcurrentCompilationTaskCount)] ? g_dev.maximumConcurrentCompilationTaskCount : 0;
    if (n >= 2) return (int)n;
    int c = 0; size_t sz = sizeof c; if (sysctlbyname("hw.activecpu", &c, &sz, NULL, 0) || c < 2) c = 2;
    return c;
}
// The prebuild's order: the pairs by the index in which they are handed out, the pairs of a vertex shader one after another and the shader with the most pairs first. The captures of
// one shader never run at once (fn_claim): the workers put its other pairs back, take other shaders' pairs, and build the ones put back one at a time as the shader comes free
// (pre_later_take). So each shader's pairs follow one another from the start, the longest run first, within few flush periods. Ocarina of Time's tool prebuild on an M4 Pro (34,649
// pairs, 14 workers, a cold archive): 493-496 s and 8.5 GB of archive, against 644-664 s and 9.2 GB in list order without fn_claim (which crashed 1 run of 6 there), and 707-713 s
// and 10 GB with the pairs spread across the list (each period then had nearly every shader, and wrote its own copy of each)
NSArray<NSNumber *> *pre_order(NSArray<NSArray<NSString *> *> *pairs) {
    NSMutableDictionary<NSString *, NSNumber *> *c = [NSMutableDictionary dictionary];
    for (NSArray<NSString *> *p in pairs) c[p[0]] = @(c[p[0]].intValue + 1);
    NSMutableArray<NSNumber *> *ord = [NSMutableArray arrayWithCapacity:pairs.count];
    for (NSUInteger i = 0; i < pairs.count; i++) [ord addObject:@(i)];
    [ord sortWithOptions:NSSortStable usingComparator:^NSComparisonResult(NSNumber *a, NSNumber *b) {   // stable: list order within a shader
        NSString *va = pairs[a.unsignedIntegerValue][0], *vb = pairs[b.unsignedIntegerValue][0]; int na = c[va].intValue, nb = c[vb].intValue;
        return na != nb ? (na > nb ? NSOrderedAscending : NSOrderedDescending) : [va compare:vb];
    }];
    return ord;
}
// threads: workers; wait: run on the calling thread until done (the tool), else in the background. Returns the number of pairs, -1 when there is nothing to do
int pso_prebuild(int threads, int wait, dispatch_qos_class_t qos) {
    shmap_load(); pso4_init();
    if (!g_comp4 || (!g_arch_bundles.count && !g_arch_cap) || atomic_exchange(&g_pre_running, 1)) return -1;
    // The pairs: shader_pairs.tsv (BNSH variations and the other readers' pairs) and pso_pairs.tsv (agl BAHS program variations, also read by vs_pad; DM_PSO_PAIRS: another path),
    // both beside the shader map
    NSString *pp = [g_shmap_path.stringByDeletingLastPathComponent stringByAppendingPathComponent:@"shader_pairs.tsv"];
    const char *ev = getenv("DM_PSO_PAIRS");
    NSString *pp2 = ev && *ev ? @(ev) : [g_shmap_path.stringByDeletingLastPathComponent stringByAppendingPathComponent:@"pso_pairs.tsv"];
    NSString *txt = [NSString stringWithContentsOfFile:pp encoding:NSUTF8StringEncoding error:nil], *txt2 = [NSString stringWithContentsOfFile:pp2 encoding:NSUTF8StringEncoding error:nil];
    if (!txt) { MLOG("pipeline prebuild: no %s, nothing to build", pp.UTF8String); g_pre_running = 0; atomic_store(&g_sweep_pairs, 1); arch_sweep(); return -1; }   // no pairs: no pulling base is wanted
    NSMutableArray<NSString *> *parts = [NSMutableArray arrayWithObject:txt];
    if (txt2) { [parts addObject:txt2]; txt = [txt stringByAppendingString:txt2]; }
    int zero = atomic_load(&g_depth_zero);
    NSString *want = pre_stamp(txt, zero);
    NSArray<NSArray<NSString *> *> *pairs = pre_parse_files(parts);
    if (!pairs.count) {
        if (g_arch_bundles.count) {
            NSString *have = [NSString stringWithContentsOfFile:[g_bundle_dir stringByAppendingPathComponent:@"prebuilt.tsv"] encoding:NSUTF8StringEncoding error:nil];
            if (![have isEqualToString:want])
                MLOG("pipeline archive bundled with the app: made for %s, this run needs %s: the device builds the bases it does not hold%s", have ? stamp_line(have) : "(no prebuilt.tsv)", stamp_line(want),
                     have && [have rangeOfString:zero ? @"depth\tnear=-w" : @"depth\tnear=0"].location != NSNotFound ? " (the game's depth mode is not the one built for: the profile key depth_mode)" : "");
        }
        MLOG("pipeline prebuild: no prebuild pairs (only padding covers or header)");
        g_pre_running = 0; atomic_store(&g_sweep_pairs, 1); arch_sweep(); return -1;
    }
    NSString *rp = g_arch_bundles.count ? [g_bundle_dir stringByAppendingPathComponent:@"rest_pairs.tsv"] : nil, *rest = rp ? [NSString stringWithContentsOfFile:rp encoding:NSUTF8StringEncoding error:nil] : nil;
    if (g_arch_bundles.count && pso_bundle_covers(pairs, want, zero, rest)) {   // the archive made offline holds them: only the pairs it left to the device (function constants) are built here
        if (!rest.length) { g_pre_running = 0; atomic_store(&g_sweep_pairs, 3); arch_sweep(); return -1; }
        txt = rest; want = pre_stamp(rest, zero); pairs = pre_parse(rest); pp = rp; txt2 = nil;
    }
    if (!g_arch_cap) { g_pre_running = 0; return -1; }
    NSString *stamp = [g_arch_dir stringByAppendingPathComponent:@"prebuilt.tsv"], *failp = [g_arch_dir stringByAppendingPathComponent:@"prebuild_failed.tsv"];
    int other = 0; g_pre_known = pre_fail_load(failp, want, &other); g_pre_fails = [NSMutableArray array]; g_pre_known_n = 0;
    // done, unless its failures were found on another system build: then they are tried again (the rest are taken from the archive)
    if (pre_stamp_done([NSString stringWithContentsOfFile:stamp encoding:NSUTF8StringEncoding error:nil], want) && !other) { g_pre_running = 0; atomic_store(&g_sweep_pairs, 2); arch_sweep(); return -1; }
    g_pre_nolib = 0; g_pre_nolib_file = nil;
    int n = (int)pairs.count; uint64_t t0 = bp_now(); int done0 = g_pre_done; uint64_t disc0 = atomic_load(&g_arch_discarded);
    MLOG("pipeline prebuild: %d shader pairs of %s%s%s, %d workers (%s)", n, pp.UTF8String, txt2 ? " and " : "", txt2 ? pp2.UTF8String : "", threads, wait ? "tool" : prepare_on() ? "prepare step, before the first frame" : "background");
    atomic_store(&g_pre_next, 0); atomic_store(&g_pre_flushing, 0); g_pre_later_n = 0; g_pre_deferred = 0;
    NSArray<NSNumber *> *ord = pre_order(pairs);
    void (^pre_done)(void) = ^{
        int d = ++g_pre_done;
        if (d % 1000 == 0) {
            MLOG("pipeline prebuild: %d of %d pairs, %d built, %d already archived, %d left to the draws, %d failed, %.0f s", d, n, (int)g_pre_built, (int)g_pre_archived, (int)g_pre_skipped, (int)g_pre_failed, (bp_now() - t0) / 1e9);
        }
    };
    // a pair: built, or put back while another capture has one of its shader functions
    void (^one)(int) = ^(int p) { PreLater l = {.p = p}; if (pre_pair(pairs[p][0], pairs[p][1], zero, &l)) pre_later_put(&l); else pre_done(); };
    dispatch_group_t g = dispatch_group_create();
    for (int t = 0; t < threads; t++) dispatch_group_async(g, dispatch_get_global_queue(qos, 0), ^{
        PreLater l;
        for (;;) {
            if (atomic_load(&g_warm_stop)) break;   // the process is ending: the pairs left are built at the next start
            // a pair put back whose functions are free now goes before a new one: the captures of a shader function many pairs share (Ocarina of Time: one vertex shader
            // in 996) follow one another all along the prebuild, not all at its end
            if (pre_later_take(&l, 0)) { one(l.p); continue; }
            int i = atomic_fetch_add(&g_pre_next, 1);
            // the first worker to find no pair left hands the period over: it is written once the compiles still under way in it return, not after the slowest of all
            if (i >= n) { if (i == n) arch_flush(); break; }
            one(ord[(NSUInteger)i].intValue);
        }
        while (pre_later_take(&l, 1)) one(l.p);   // then the ones still put back, each once its functions are free: every worker stays until none is left
    });
    dispatch_block_t done = ^{
        atomic_store(&g_pre_flushing, 1);
        arch_flush_wait();
        int missing = arch_pkg_on() ? arch_pkg_recover() : 0;
        int intact = arch_pkg_on() ? !missing && !atomic_load(&g_arch_cap_off) : atomic_load(&g_arch_discarded) == disc0 && !atomic_load(&g_arch_cap_off);
        NSMutableArray<NSString *> *fails = [NSMutableArray arrayWithArray:g_pre_known.allValues]; [fails addObjectsFromArray:g_pre_fails];
        if (fails.count) {
            arch_ensure_dir(g_arch_dir);
            [[NSString stringWithFormat:@"# pipeline prebuild: pairs whose base failed to build on this system build, left to the draws until it or the stamp changes (nvn_mtl.m, pre_fail_load)\n%@%@\n",
                            pre_fail_head(want), [fails componentsJoinedByString:@"\n"]] writeToFile:failp atomically:YES encoding:NSUTF8StringEncoding error:nil];
        } else unlink(failp.fileSystemRepresentation);
        // a prebuild the process's end cut short, or whose archive dropped a period: no stamp, so the next start builds what is left (the rest it finds in the archive)
        if (atomic_load(&g_pre_next) >= n && !g_pre_later_n && intact) {
            arch_ensure_dir(g_arch_dir);
            [pre_device_stamp(want) writeToFile:stamp atomically:YES encoding:NSUTF8StringEncoding error:nil];
        }
        MLOG("pipeline prebuild done: %d pairs, %d bases built, %d already archived, %d left to the draws, %d failed, %.1f s; %d times a pair was put back while another capture had one of its shader functions (fn_claim)",
             n, (int)g_pre_built, (int)g_pre_archived, (int)g_pre_skipped, (int)g_pre_failed, (bp_now() - t0) / 1e9, (int)g_pre_deferred);
        if (g_pre_done - done0 == n && !atomic_load(&g_warm_stop)) { atomic_store(&g_sweep_pairs, 1); arch_sweep(); }   // every pair's base was asked for
        if (g_pre_nolib) MLOG("[RED] pipeline prebuild: %d pairs need a library file this app does not carry (first: %s), left to the draws until a package with them is installed (the pulling libraries <key>_bp.metallib: an IPA packed with IOS_PULL=0 leaves them out)", (int)g_pre_nolib, g_pre_nolib_file.UTF8String);
        if (fails.count) MLOG("pipeline prebuild: %lu pairs whose base failed are left to the draws (%s; %d of them failed on an earlier start of this system build, not built again); another system build tries them again",
                              (unsigned long)fails.count, failp.UTF8String, (int)g_pre_known_n);
        g_pre_running = 0;
        atomic_store(&g_pre_flushing, 0);
    };
    if (wait) { dispatch_group_wait(g, DISPATCH_TIME_FOREVER); done(); }
    else dispatch_group_notify(g, dispatch_get_global_queue(qos, 0), done);
    return n;
}
int prepare_on(void);
// Whether this device's pso_archive/prebuilt.tsv already matches the current chain, depth mode, pair lists and libraries (no Metal calls).
// Used when prebuild is skipped (DM_PSO_PREBUILD=0 / DM_PSO_HYBRID=0) so a completed current-chain prebuild keeps its p*.mtl4a files while aborted or stale ones are swept.
static int pre_stamp_current(void) {
    if (!g_arch_dir) return 0;
    NSString *have = [NSString stringWithContentsOfFile:[g_arch_dir stringByAppendingPathComponent:@"prebuilt.tsv"] encoding:NSUTF8StringEncoding error:nil];
    if (!have.length) return 0;
    shmap_load();
    if (!g_shmap_path.length) return 0;
    NSString *pp = [g_shmap_path.stringByDeletingLastPathComponent stringByAppendingPathComponent:@"shader_pairs.tsv"];
    const char *ev = getenv("DM_PSO_PAIRS");
    NSString *pp2 = ev && *ev ? @(ev) : [g_shmap_path.stringByDeletingLastPathComponent stringByAppendingPathComponent:@"pso_pairs.tsv"];
    NSString *txt = [NSString stringWithContentsOfFile:pp encoding:NSUTF8StringEncoding error:nil];
    if (!txt) return 0;
    NSString *txt2 = [NSString stringWithContentsOfFile:pp2 encoding:NSUTF8StringEncoding error:nil];
    if (txt2) txt = [txt stringByAppendingString:txt2];
    int zero = atomic_load(&g_depth_zero);
    if (pre_stamp_done(have, pre_stamp(txt, zero))) return 1;
    if (g_arch_bundles.count && g_bundle_dir.length) {
        NSString *rest = [NSString stringWithContentsOfFile:[g_bundle_dir stringByAppendingPathComponent:@"rest_pairs.tsv"] encoding:NSUTF8StringEncoding error:nil];
        if (rest.length && pre_stamp_done(have, pre_stamp(rest, zero))) return 1;
    }
    return 0;
}
static void prebuild_skip_sweep(void) {
    atomic_store(&g_sweep_pairs, pre_stamp_current() ? 2 : 3);
    arch_sweep();
}
static void pso_prebuild_bg(void) {   // after the prewarm, in the app without a prepare step (with one, prepare_prebuild builds them before the first frame)
    if (prepare_on()) return;
    const char *e = getenv("DM_PSO_PREBUILD");
    if ((e && !strcmp(e, "0")) || !hybrid_on()) { prebuild_skip_sweep(); return; }
    int pc = 0; size_t sz = sizeof pc; if (sysctlbyname("hw.perflevel0.physicalcpu", &pc, &sz, NULL, 0) || pc <= 1) pc = 4;
    pso_prebuild(pc > 4 ? pc / 2 : 2, 0, QOS_CLASS_UTILITY);
}
const char *pso_fout_hint(NvShader *fs, const uint32_t cfmt[8], char *b, size_t n) {
    if (!fs || fs->u_name || strlen(fs->key) < 16) return "";
    int o = snprintf(b, n, "; if its outputs are integers, add to shader_facts_manual.tsv: %.16s\t{\"fout\":{", fs->key), any = 0;
    for (int c = 0; c < 8; c++) { int kind = !fs->rf.color_known || fs->rf.color_mask >> c & 1 ? pf_int_kind((MTLPixelFormat)cfmt[c]) : 0;
        if (kind && o < (int)n) o += snprintf(b + o, n - o, "%s\"%d\":\"%s\"", any++ ? "," : "", c, kind == 1 ? "uint" : "sint"); }
    if (!any) return "";
    if (o < (int)n) snprintf(b + o, n - o, "}}");
    return b;
}
// As prog_get: a plain pointer, with no retained-and-autoreleased hand-over at the draw (the pipeline tables hold every pipeline pso_get_ returns)
static NSString *warm_key(const char *s, size_t n) {
    size_t z = strnlen(s, n);
    return [[NSString alloc] initWithBytes:s length:z encoding:NSUTF8StringEncoding];
}
// The prewarm runs the lines of its lists as tasks: a compute pipeline (C), every render pipeline (R) of one shader pair, or a native mesh pipeline (M). The pipelines of a pair share their
// bases, so one worker builds them one after the other. The tasks keep the lists' order (a render pair at its first line). Legacy S rows are ignored; each pipeline loads its own shaders.
// Shaders share one dictionary. Only one worker prepares a key, including its pulling entry; a failed warm load stays NSNull for this prewarm only.
@implementation WarmTask @end
NSMutableDictionary *g_warm_dict; static os_unfair_lock g_warm_dict_lock = OS_UNFAIR_LOCK_INIT;
@implementation WarmLoad @end
static NSMutableDictionary<NSString *, WarmLoad *> *g_warm_loads;
_Atomic long g_warm_done;   // lines done (the prepare screen's count)
_Atomic uint64_t g_warm_avail_floor, g_warm_mp0, g_warm_avail_next_ns;
_Atomic int g_warm_budget_active, g_warm_mp_level;
// On macOS there is no os_proc_available_memory() jetsam API and DISPATCH_SOURCE_TYPE_MEMORYPRESSURE often never fires
// while SSD swap is available (#3689). Estimate remaining headroom as Metal's recommended working set (fallback 2/3 of RAM)
// minus the larger of task phys_footprint and GPU allocated; returns 1 when over limit so warm_budget_exceeded() trips.
uint64_t warm_mac_avail_bytes(uint64_t limit, uint64_t footprint, uint64_t gpu_alloc) {
    if (!limit) return 0;
    uint64_t used = footprint > gpu_alloc ? footprint : gpu_alloc;
    return limit > used ? limit - used : 1;
}
uint64_t warm_avail_bytes(void) {
    if (g_warm_avail_fn) return g_warm_avail_fn();
#if TARGET_OS_IPHONE
    return (uint64_t)os_proc_available_memory();
#else
    uint64_t limit = g_dev ? (uint64_t)g_dev.recommendedMaxWorkingSetSize : 0;
    if (!limit) {
        uint64_t mem = 0; size_t sz = sizeof mem;
        if (!sysctlbyname("hw.memsize", &mem, &sz, NULL, 0) && mem) limit = (mem / 3) * 2;
    }
    if (!limit) return 0;
    task_vm_info_data_t vi; mach_msg_type_number_t n = TASK_VM_INFO_COUNT;
    uint64_t fp = (task_info(mach_task_self(), TASK_VM_INFO, (task_info_t)&vi, &n) == KERN_SUCCESS) ? (uint64_t)vi.phys_footprint : 0;
    uint64_t gpu = g_dev ? (uint64_t)g_dev.currentAllocatedSize : 0;
    return warm_mac_avail_bytes(limit, fp, gpu);
#endif
}
// On small working-set devices (< 6 GB: 8 GB Macs/iPhones, M1 iPads), skip hydrating whole-game community manifests
// into live Metal memory when an indexed Metal 4 pipeline archive is already present on disk (g_arch_ix) and either
// pso_user.tsv already tracks the player's active areas or the app bundles prewarm archives. Skipped community rows
// stay on disk in the archive (~1 ms lookup, 0 compiles on first draw) and promote into pso_user.tsv when drawn.
int warm_skip_community(uint64_t working_set, int comp4, uint32_t arch_ix_n, int has_user, NSUInteger prewarm_files,
                               int pre_tool, int compacting, int explicit_max, int explicit_manifest) {
    if (pre_tool || compacting || explicit_max || explicit_manifest) return 0;
    if (!small_working_set(working_set) || !comp4 || !arch_ix_n) return 0;
    return has_user || prewarm_files > 0;
}
NSArray<NSString *> *warm_filter_paths(NSArray<NSString *> *paths, NSString *user_path, int skip_community, int *skipped_out) {
    if (skipped_out) *skipped_out = 0;
    if (!skip_community || !paths.count) return paths;
    NSMutableArray<NSString *> *kept = [NSMutableArray array];
    int dropped = 0;
    for (NSString *p in paths) {
        if (user_path && [p isEqualToString:user_path]) [kept addObject:p];
        else dropped = 1;
    }
    if (skipped_out) *skipped_out = dropped;
    return dropped ? kept : paths;
}
// Release unspecialized base pipelines loaded from an on-disk archive during synchronous startup prepare:
// the specialized render pipelines stay hot in g_pso, freshly compiled bases stay in g_pbase, and archived bases
// re-read from the archive in ~1 ms if a new color-state variant ever needs them.
uint64_t pbase_trim_archived(void) {
    uint64_t n = 0;
    NSMutableArray *drop = [NSMutableArray array];
    os_unfair_lock_lock(&g_pbase_lock);
    for (uint32_t i = 0; i < g_pbase_arch.cap; i++) {
        if (!g_pbase_arch.vals[i]) continue;
        pbase_key bk;
        memcpy(&bk, g_pbase_arch.keys + (size_t)i * sizeof bk, sizeof bk);
        void *v = nvn_hm_del(&g_pbase, &bk);
        if (v) { [drop addObject:CFBridgingRelease(v)]; nvn_hm_put(&g_pbase_trimmed, &bk, (void *)1); n++; }
    }
    nvn_hm_clear(&g_pbase_arch, NULL);
    n += pso_gen_drain_warm(&g_pbase_warm, &g_pbase_trimmed, NULL, drop);
    atomic_store_explicit(&g_pbase_arch_n, 0, memory_order_relaxed);
    os_unfair_lock_unlock(&g_pbase_lock);
    @autoreleasepool { [drop removeAllObjects]; }
    return n;
}
// Maximum manifest rows to prewarm upfront (0 = no row cap). Defaults to 0 on both macOS and iOS and for offline
// prebuild (g_pre_tool). DM_PSO_WARM_MAX=<n> (> 0) caps upfront rows — exposed as the launcher's "Startup shader limit"
// setting. The memory guard (warm_budget_begin) and pso_user.tsv-first ordering run independently for all live launches
// (!g_pre_tool) so DM_PSO_WARM_MAX=0 still stops early on OS memory pressure or low iOS headroom (#3494, #3561, #3625).
long warm_max_lines(void) {
    if (g_pre_tool) return 0;
    const char *e = getenv("DM_PSO_WARM_MAX");
    if (e && *e) {
        errno = 0;
        char *end = NULL; long v = strtol(e, &end, 10);
        if (errno == 0 && end != e && *end == '\0' && v >= 0) return v;
    }
    return 0;
}
static uint64_t warm_mp_count(int level) {
    if (level <= 0) return 0;
    uint64_t n = ps_mp_count(2);
    if (level == 1) n += ps_mp_count(1);
    return n;
}
static int warm_mp_level(void) {
    const char *e = getenv("DM_NVN_MEM_PRESSURE");
    if (e && *e) {
        int lv = atoi(e);
        return (lv >= 0 && lv <= 2) ? lv : 2;
    }
    return TARGET_OS_IPHONE ? 1 : 2;   // matches mp_act_level(): warn+critical on iOS, critical-only on macOS (swaps)
}
uint64_t warm_budget_floor(uint64_t avail0, int is_ios) {
    if (!avail0) return 0;
    uint64_t floor = avail0 - avail0 / 4;   // spend at most 25% of starting headroom on upfront prewarm
    if (is_ios) {
        // iOS has no swap and a hard per-app jetsam ceiling: keep 7/8 of starting headroom free
        // (up to a 7 GiB gameplay reserve) so 6-8 GiB devices do not spend ~2 GiB of permanent
        // compiled-pipeline RAM before heavy area loads, while 12-16 GiB iPads still keep the 25% budget (#3561, #3625).
        uint64_t ios_floor = avail0 - avail0 / 8;
        uint64_t reserve = 7ull << 30;
        if (ios_floor > reserve) ios_floor = reserve;
        if (ios_floor > floor) floor = ios_floor;
    }
    if (avail0 > (1ull << 30) && floor < (1ull << 30)) floor = 1ull << 30;
    return floor;
}
void warm_budget_begin(int active) {
    atomic_store(&g_warm_budget_stop, 0);
    int on = active && !g_pre_tool;
    atomic_store(&g_warm_budget_active, on);
    int lv = on ? warm_mp_level() : 0;
    atomic_store(&g_warm_mp_level, lv);
    atomic_store(&g_warm_mp0, warm_mp_count(lv));
    uint64_t floor = on ? warm_budget_floor(warm_avail_bytes(), TARGET_OS_IPHONE) : 0;
    atomic_store(&g_warm_avail_floor, floor);
    atomic_store(&g_warm_avail_next_ns, 0);
}
int warm_budget_exceeded(void) {
    if (atomic_load_explicit(&g_warm_budget_stop, memory_order_relaxed)) return 1;
    if (!atomic_load_explicit(&g_warm_budget_active, memory_order_relaxed)) return 0;
    int lv = atomic_load_explicit(&g_warm_mp_level, memory_order_relaxed);
    if (lv > 0 && warm_mp_count(lv) > atomic_load(&g_warm_mp0)) {
        int expected = 0;
        if (atomic_compare_exchange_strong(&g_warm_budget_stop, &expected, 1))
            MLOG("pipeline prewarm: stopping early on OS memory pressure (%ld lines done)", (long)atomic_load(&g_warm_done));
        return 1;
    }
    uint64_t floor = atomic_load_explicit(&g_warm_avail_floor, memory_order_relaxed);
    if (floor) {
        int sample = 1;
        if (!g_warm_avail_fn) {
            uint64_t now = bp_now(), next = atomic_load_explicit(&g_warm_avail_next_ns, memory_order_relaxed);
            sample = now >= next && atomic_compare_exchange_strong(&g_warm_avail_next_ns, &next, now + 50000000ull);
        }
        if (sample) {
            uint64_t avail = warm_avail_bytes();
            if (avail && avail < floor) {
                int expected = 0;
                if (atomic_compare_exchange_strong(&g_warm_budget_stop, &expected, 2))
                    MLOG("pipeline prewarm: stopping early at %llu MB memory headroom (floor %llu MB, %ld lines done)",
                         (unsigned long long)(avail >> 20), (unsigned long long)(floor >> 20), (long)atomic_load(&g_warm_done));
                return 1;
            }
        }
    }
    return 0;
}
static nvn_hmap g_warm_seen = {.klen = sizeof(uint64_t)};   // arch_key deduplication across workers in compile-only prewarm
static os_unfair_lock g_warm_seen_lock = OS_UNFAIR_LOCK_INIT;
static int warm_claim_key(uint64_t k) {
    if (!k) return 1;
    os_unfair_lock_lock(&g_warm_seen_lock);
    int fresh = nvn_hm_get(&g_warm_seen, &k) == NULL;
    if (fresh) nvn_hm_put(&g_warm_seen, &k, (void *)1);
    os_unfair_lock_unlock(&g_warm_seen_lock);
    return fresh;
}
// Checks whether d is already present in the open archives without instantiating a pipeline state for indexed files.
// Marks ArchUse on an index hit so arch_sweep keeps live archive files, and sets *need_compact when compaction replaces that file.
// Falls back to probing unindexed archives (bundled pair/compute archive or files without a complete .keys index) only when present.
static int arch_index_has_ex(MTL4PipelineDescriptor *d, int plain, int *need_compact, uint64_t *k2_out, uint64_t *k3_out) {
    if (need_compact) *need_compact = 0;
    uint64_t k2 = 0, k3 = 0;
    id<MTL4Archive> named = arch_index_find_ex(d, &k2, &k3);
    if (!k2 && k2_out) k2 = arch_key(d);
    if (k2_out) *k2_out = k2;
    if (k3_out) *k3_out = k3;
    if (named) {
        // Any unverified indexed archive (state == 0, e.g. first launch of a new build's bundled pair/prewarm archives
        // or after an OS update) probes once via direct MTL4Archive under c->probe so incompatible binaries are detected
        // and compiled to the device archive instead of being skipped, and compatible files promote to state == 1 before frame 1 (#4007).
        ArchCompat *c = objc_getAssociatedObject(named, &g_arch_compat_tag);
        if (c && atomic_load_explicit(&c->state, memory_order_acquire) == 0) {
            pthread_mutex_lock(&c->probe);
            int st = atomic_load_explicit(&c->state, memory_order_acquire);
            if (st == 0) {
                @autoreleasepool {
                    int compute = [d isKindOfClass:MTL4ComputePipelineDescriptor.class];
                    id<MTLFunction> keep[3] = {nil, nil, nil};
                    if (arch_prep_desc(d, keep)) {
                        atomic_fetch_add_explicit(&g_arch_asks, 1, memory_order_relaxed);
                        id ps = compute ? (id)[named newComputePipelineStateWithDescriptor:(MTL4ComputePipelineDescriptor *)d error:nil]
                                        : (id)[named newRenderPipelineStateWithDescriptor:d error:nil];
                        if (ps) { arch_compat_mark_ok(c); st = 1; }
                        else { int z = 0; atomic_compare_exchange_strong_explicit(&c->state, &z, -1, memory_order_acq_rel, memory_order_acquire); st = -1; }
                    } else {
                        st = -1;
                    }
                }
            }
            pthread_mutex_unlock(&c->probe);
            if (st < 0) named = nil;
        }
        if (named) {
            arch_used(named);
            if (need_compact && g_compact_enabled && arch_compact_takes(named)) *need_compact = 1;
            return 1;
        }
    }
    int compute = [d isKindOfClass:MTL4ComputePipelineDescriptor.class];
    if (compute) {
        if (!g_arch_bundles.count && !g_arch4.count) return 0;
        @autoreleasepool {
            if (g_arch_bundles.count && bundle_compute_unindexed((MTL4ComputePipelineDescriptor *)d)) return 1;
            int from_run = 0;
            if (g_arch4.count && arch_lookup(d, 1, &from_run)) {
                if (need_compact && from_run && g_compact_enabled) *need_compact = 1;
                return 1;
            }
        }
        return 0;
    }
    if ((plain || !g_arch4p.count) && !g_arch4.count) return 0;
    @autoreleasepool {
        int from_run = 0;
        if (arch_lookup(d, plain, &from_run)) {
            if (need_compact && from_run && g_compact_enabled) *need_compact = 1;
            return 1;
        }
    }
    return 0;
}
int arch_index_has(MTL4PipelineDescriptor *d, int plain, int *need_compact, uint64_t *key_out) {
    uint64_t k2 = 0, k3 = 0;
    int hit = arch_index_has_ex(d, plain, need_compact, &k2, &k3);
    if (key_out) *key_out = k2 ? k2 : k3;
    return hit;
}
static int arch_index_has_sparse_ex(MTL4PipelineDescriptor *d, int plain, int *need_compact, uint64_t *k2_out, uint64_t *k3_out, MTL4PipelineDescriptor **fb_used) {
    if (fb_used) *fb_used = nil;
    uint64_t k2 = 0, k3 = 0;
    if (arch_index_has_ex(d, plain, need_compact, &k2, &k3)) {
        if (k2_out) *k2_out = k2;
        if (k3_out) *k3_out = k3;
        return 1;
    }
    MTL4PipelineDescriptor *fb = mtl4_desc_sparse_off_false(d);
    if (fb) {
        uint64_t fk2 = 0, fk3 = 0;
        if (arch_index_has_ex(fb, plain, need_compact, &fk2, &fk3)) {
            if (k2_out) *k2_out = fk2;
            if (k3_out) *k3_out = fk3;
            if (fb_used) *fb_used = fb;
            return 1;
        }
    }
    if (k2_out) *k2_out = k2;
    if (k3_out) *k3_out = k3;
    return 0;
}
int arch_index_has_sparse(MTL4PipelineDescriptor *d, int plain, int *need_compact, uint64_t *key_out, MTL4PipelineDescriptor **fb_used) {
    uint64_t k2 = 0, k3 = 0;
    int hit = arch_index_has_sparse_ex(d, plain, need_compact, &k2, &k3, fb_used);
    if (key_out) *key_out = k2 ? k2 : k3;
    return hit;
}
// Persistent key cache (warm_keys.bin) for zero-MTLLibrary-load compile-only prepare (#4007):
// Maps (environment fingerprint, manifest file SHA-256) -> the file's unique (arch_key, arch_key3) pairs and summary counts.
// On subsequent starts, each cached pair is still verified live against g_arch_ix / g_arch_ix3 (state == 1 and not compacting)
// and marks arch_used() for arch_sweep; any missing key, OS/GPU/chain/shader-image/manifest change, compaction, or non-archiveable
// row falls back cleanly to the normal shader-loading warm_prepare scan.
@implementation WarmKeyRec @end
static os_unfair_lock g_warm_rec_lock = OS_UNFAIR_LOCK_INIT;
static int g_warm_rec_on;
static nvn_hmap g_warm_rec_seen = {.klen = sizeof(warm_key_pair_t)};
static NSMutableData *g_warm_rec_keys, *g_warm_rec_na_text;
static uint32_t g_warm_rec_na_rps, g_warm_rec_na_cps, g_warm_rec_na_lines;
static _Atomic uint32_t g_warm_rec_uncacheable, g_warm_rec_uncaptured;
static void warm_rec_begin(void) {
    os_unfair_lock_lock(&g_warm_rec_lock);
    nvn_hm_clear(&g_warm_rec_seen, NULL);
    g_warm_rec_keys = [NSMutableData data];
    g_warm_rec_na_text = [NSMutableData data];
    g_warm_rec_na_rps = g_warm_rec_na_cps = g_warm_rec_na_lines = 0;
    g_warm_rec_on = 1;
    os_unfair_lock_unlock(&g_warm_rec_lock);
    atomic_store(&g_warm_rec_uncacheable, 0);
    atomic_store(&g_warm_rec_uncaptured, 0);
}
static NSData *warm_rec_finish(uint32_t *uncacheable_out, uint32_t *uncaptured_out, NSData **na_text_out, uint32_t *na_lines_out, uint32_t *na_rps_out, uint32_t *na_cps_out) {
    os_unfair_lock_lock(&g_warm_rec_lock);
    g_warm_rec_on = 0;
    NSData *out = g_warm_rec_keys;
    NSData *nat = g_warm_rec_na_text;
    uint32_t nal = g_warm_rec_na_lines, nar = g_warm_rec_na_rps, nac = g_warm_rec_na_cps;
    g_warm_rec_keys = nil; g_warm_rec_na_text = nil;
    nvn_hm_clear(&g_warm_rec_seen, NULL);
    os_unfair_lock_unlock(&g_warm_rec_lock);
    if (uncacheable_out) *uncacheable_out = atomic_load(&g_warm_rec_uncacheable);
    if (uncaptured_out) *uncaptured_out = atomic_load(&g_warm_rec_uncaptured);
    if (na_text_out) *na_text_out = nat;
    if (na_lines_out) *na_lines_out = nal;
    if (na_rps_out) *na_rps_out = nar;
    if (na_cps_out) *na_cps_out = nac;
    return out;
}
static void warm_rec_note_uncacheable(void) { atomic_fetch_add_explicit(&g_warm_rec_uncacheable, 1, memory_order_relaxed); }
static void warm_rec_note_key(uint64_t k2, uint64_t k3) {
    if (!k2 && !k3) { warm_rec_note_uncacheable(); return; }
    os_unfair_lock_lock(&g_warm_rec_lock);
    if (g_warm_rec_on && g_warm_rec_keys) {
        warm_key_pair_t kp = {.k2 = k2, .k3 = k3};
        if (!nvn_hm_get(&g_warm_rec_seen, &kp)) {
            nvn_hm_put(&g_warm_rec_seen, &kp, (void *)1);
            [g_warm_rec_keys appendBytes:&kp length:sizeof kp];
        }
    }
    os_unfair_lock_unlock(&g_warm_rec_lock);
}
static void warm_rec_note_non_arch_line(NSString *line, int kind) {
    if (!line.length) { warm_rec_note_uncacheable(); return; }
    const char *u = line.UTF8String; size_t len = u ? strlen(u) : 0;
    if (!len) { warm_rec_note_uncacheable(); return; }
    os_unfair_lock_lock(&g_warm_rec_lock);
    if (g_warm_rec_on && g_warm_rec_na_text) {
        if (g_warm_rec_na_lines >= 4096) atomic_fetch_add_explicit(&g_warm_rec_uncacheable, 1, memory_order_relaxed);
        else {
            [g_warm_rec_na_text appendBytes:u length:len];
            g_warm_rec_na_lines++;
            if (kind == 1) g_warm_rec_na_rps++;
            else if (kind == 2) g_warm_rec_na_cps++;
        }
    }
    os_unfair_lock_unlock(&g_warm_rec_lock);
}
static int warm_hash_dir_msl(CC_SHA256_CTX *ctx, NSString *dir) {
    if (!dir.length) return 0;
    const char *du = dir.UTF8String; size_t dl = strlen(du);
    CC_SHA256_Update(ctx, &dl, sizeof dl); CC_SHA256_Update(ctx, du, (CC_LONG)dl);
    NSString *img = [dir stringByAppendingString:@".img"];
    struct stat st;
    int has_img = !stat(img.fileSystemRepresentation, &st) && S_ISREG(st.st_mode);
    CC_SHA256_Update(ctx, &has_img, sizeof has_img);
    if (has_img) {
        uint64_t meta[4] = {(uint64_t)st.st_size, (uint64_t)st.st_mtimespec.tv_sec, (uint64_t)st.st_mtimespec.tv_nsec, (uint64_t)st.st_ino};
        CC_SHA256_Update(ctx, meta, sizeof meta);
        uint8_t head[4096]; int fd = open(img.fileSystemRepresentation, O_RDONLY);
        if (fd < 0) return 0;
        ssize_t nr = pread(fd, head, sizeof head, 0); close(fd);
        if (nr <= 0) return 0;
        CC_SHA256_Update(ctx, &nr, sizeof nr); CC_SHA256_Update(ctx, head, (CC_LONG)nr);
    }
    NSArray<NSString *> *items = [NSFileManager.defaultManager contentsOfDirectoryAtPath:dir error:nil];
    NSMutableArray<NSString *> *shfiles = [NSMutableArray array];
    for (NSString *name in items)
        if ([name hasSuffix:@".metallib"] || [name hasSuffix:@".json"]) [shfiles addObject:name];
    if (shfiles.count > 256) return 0;   // large loose-file tree: skip key cache rather than stat'ing thousands of loose files
    [shfiles sortUsingSelector:@selector(compare:)];
    uint32_t n = (uint32_t)shfiles.count;
    CC_SHA256_Update(ctx, &n, sizeof n);
    for (NSString *name in shfiles) {
        NSString *p = [dir stringByAppendingPathComponent:name];
        struct stat lst;
        if (stat(p.fileSystemRepresentation, &lst)) return 0;
        const char *nu = name.UTF8String; size_t nl = strlen(nu);
        uint64_t lmeta[3] = {(uint64_t)lst.st_size, (uint64_t)lst.st_mtimespec.tv_sec, (uint64_t)lst.st_mtimespec.tv_nsec};
        CC_SHA256_Update(ctx, &nl, sizeof nl); CC_SHA256_Update(ctx, nu, (CC_LONG)nl);
        CC_SHA256_Update(ctx, lmeta, sizeof lmeta);
    }
    return has_img || n > 0;
}
int ps_pool_mark_skip_mode(void);
int warm_keys_env_hash(uint8_t out[32]) {
    shader_live_configure();
    if (shader_live_active()) return 0;
    if (!g_msl_dir.length) return 0;
    CC_SHA256_CTX ctx; CC_SHA256_Init(&ctx);
    const char *ch = DMSH_CHAIN;
    CC_SHA256_Update(&ctx, "DMWARMK5:", 9);
    CC_SHA256_Update(&ctx, ch, (CC_LONG)(strlen(ch) + 1));
    uint64_t flags[7] = {(uint64_t)atomic_load(&g_depth_zero), (uint64_t)rop_f16_need(), (uint64_t)mwa_on(), (uint64_t)hybrid_on(), (uint64_t)(ps_pool_mark_skip_mode() != 0), (uint64_t)ps_bc_sw_mode(), (uint64_t)pso_whole_on()};
    CC_SHA256_Update(&ctx, flags, sizeof flags);
    size_t bclen = 0; const void *bcb = host_msl_bytes("bias_clamp", &bclen);
    uint64_t bcl = (uint64_t)bclen;
    CC_SHA256_Update(&ctx, &bcl, sizeof bcl);
    if (bcb && bclen) CC_SHA256_Update(&ctx, bcb, (CC_LONG)bclen);
    NSString *gpu = g_dev.architecture.name ?: @"";
    NSString *osb = arch_os_build() ?: @"";
    const char *gu = gpu.UTF8String, *ou = osb.UTF8String;
    size_t gl = strlen(gu), ol = strlen(ou);
    CC_SHA256_Update(&ctx, &gl, sizeof gl); CC_SHA256_Update(&ctx, gu, (CC_LONG)gl);
    CC_SHA256_Update(&ctx, &ol, sizeof ol); CC_SHA256_Update(&ctx, ou, (CC_LONG)ol);
    if (g_shmap_path.length) {
        NSData *shd = [NSData dataWithContentsOfFile:g_shmap_path];
        if (!shd) return 0;
        uint64_t shlen = (uint64_t)shd.length;
        CC_SHA256_Update(&ctx, &shlen, sizeof shlen);
        if (shd.length) CC_SHA256_Update(&ctx, shd.bytes, (CC_LONG)shd.length);
    } else if (g_shmap.count) {
        NSArray<NSString *> *ks = [g_shmap.allKeys sortedArrayUsingSelector:@selector(compare:)];
        uint64_t kn = (uint64_t)ks.count;
        CC_SHA256_Update(&ctx, &kn, sizeof kn);
        for (NSString *k in ks) {
            NSString *v = g_shmap[k] ?: @"";
            const char *ku = k.UTF8String, *vu = v.UTF8String;
            size_t kl = strlen(ku), vl = strlen(vu);
            CC_SHA256_Update(&ctx, &kl, sizeof kl); CC_SHA256_Update(&ctx, ku, (CC_LONG)kl);
            CC_SHA256_Update(&ctx, &vl, sizeof vl); CC_SHA256_Update(&ctx, vu, (CC_LONG)vl);
        }
    } else return 0;
    if (!warm_hash_dir_msl(&ctx, g_msl_dir)) return 0;
    uint32_t nsib = (uint32_t)g_sib_libs.count;
    CC_SHA256_Update(&ctx, &nsib, sizeof nsib);
    for (MslSibLib *s in g_sib_libs) if (!warm_hash_dir_msl(&ctx, s->msl_dir)) return 0;
    CC_SHA256_Final(out, &ctx);
    return 1;
}
static NSString *warm_keys_path(void) { return g_arch_dir ? [g_arch_dir stringByAppendingPathComponent:@"warm_keys.bin"] : nil; }
NSMutableArray<WarmKeyRec *> *warm_keys_load(void) {
    NSMutableArray<WarmKeyRec *> *out = [NSMutableArray array];
    NSString *p = warm_keys_path();
    NSData *d = p ? [NSData dataWithContentsOfFile:p] : nil;
    if (d.length < 12 || memcmp(d.bytes, "DMWARMK5", 8)) return out;
    const uint8_t *b = d.bytes, *end = b + d.length;
    uint32_t nrec = 0; memcpy(&nrec, b + 8, 4); b += 12;
    if (nrec > 16) return out;
    for (uint32_t i = 0; i < nrec; i++) {
        if ((size_t)(end - b) < 64 + 9 * sizeof(uint32_t)) { [out removeAllObjects]; return out; }
        WarmKeyRec *r = [WarmKeyRec new];
        memcpy(r->env_hash, b, 32); b += 32;
        memcpy(r->file_hash, b, 32); b += 32;
        uint32_t h[9]; memcpy(h, b, sizeof h); b += sizeof h;
        r->lines = h[0]; r->rps = h[1]; r->cps = h[2]; r->mps = h[3];
        r->skip_fz = h[4]; r->skip_stale = h[5]; r->arch_hits = h[6]; r->n_keys = h[7]; r->non_arch_bytes = h[8];
        size_t kbytes = (size_t)r->n_keys * sizeof(warm_key_pair_t);
        if (r->n_keys > 2000000u || r->non_arch_bytes > (4u << 20) || (size_t)(end - b) < kbytes + r->non_arch_bytes) { [out removeAllObjects]; return out; }
        r->keys = kbytes ? [NSData dataWithBytes:b length:kbytes] : nil; b += kbytes;
        r->non_arch_text = r->non_arch_bytes ? [NSData dataWithBytes:b length:r->non_arch_bytes] : nil; b += r->non_arch_bytes;
        [out addObject:r];
    }
    return out;
}
static void warm_keys_save(NSArray<WarmKeyRec *> *recs) {
    NSString *dst = warm_keys_path();
    if (!dst || !recs.count) return;
    uint32_t nrec = (uint32_t)MIN(recs.count, (NSUInteger)16);
    NSMutableData *buf = [NSMutableData dataWithBytes:"DMWARMK5" length:8];
    [buf appendBytes:&nrec length:4];
    for (uint32_t i = 0; i < nrec; i++) {
        WarmKeyRec *r = recs[i];
        [buf appendBytes:r->env_hash length:32];
        [buf appendBytes:r->file_hash length:32];
        uint32_t nab = (uint32_t)r->non_arch_text.length;
        uint32_t h[9] = {r->lines, r->rps, r->cps, r->mps, r->skip_fz, r->skip_stale, r->arch_hits, r->n_keys, nab};
        [buf appendBytes:h length:sizeof h];
        if (r->keys.length) [buf appendData:r->keys];
        if (nab) [buf appendData:r->non_arch_text];
    }
    arch_ensure_dir(dst.stringByDeletingLastPathComponent);
    NSString *tmp = [dst stringByAppendingString:@".tmp"];
    if ([buf writeToFile:tmp atomically:NO]) rename(tmp.fileSystemRepresentation, dst.fileSystemRepresentation);
}
// Key a list's warm_keys.bin record on its own SHA-256 plus the SHA-256 of every earlier distinct list it was deduplicated against (#4215).
static void warm_keys_rec_hash(uint8_t out[32], const uint8_t fh[32], NSArray<NSData *> *prior_fhs) {
    if (!prior_fhs.count) { memcpy(out, fh, 32); return; }
    CC_SHA256_CTX ctx; CC_SHA256_Init(&ctx);
    const char tag[] = "DMWARMDEP1";
    CC_SHA256_Update(&ctx, tag, (CC_LONG)sizeof tag);
    CC_SHA256_Update(&ctx, fh, 32);
    uint32_t np = (uint32_t)prior_fhs.count;
    CC_SHA256_Update(&ctx, &np, sizeof np);
    for (NSData *pf in prior_fhs) CC_SHA256_Update(&ctx, pf.bytes, (CC_LONG)pf.length);
    CC_SHA256_Final(out, &ctx);
}
static id<MTL4Archive> warm_keys_lookup_pair(warm_key_pair_t kp) {
    if (kp.k2 && g_arch_ix.n) {
        id<MTL4Archive> a = (__bridge id<MTL4Archive>)nvn_hm_get(&g_arch_ix, &kp.k2);
        if (a) return a;
    }
    if (kp.k3 && g_arch_ix3.n) {
        id<MTL4Archive> a = (__bridge id<MTL4Archive>)nvn_hm_get(&g_arch_ix3, &kp.k3);
        if (a) return a;
    }
    return nil;
}
static int warm_keys_verify_hit(WarmKeyRec *r) {
    if (!r || r->keys.length != (NSUInteger)r->n_keys * sizeof(warm_key_pair_t)) return 0;
    if (!r->n_keys && r->lines > 0) return 0;
    const warm_key_pair_t *kv = r->keys.bytes;
    for (uint32_t i = 0; i < r->n_keys; i++) {
        id<MTL4Archive> a = warm_keys_lookup_pair(kv[i]);
        if (!a) return 0;
        ArchCompat *c = objc_getAssociatedObject(a, &g_arch_compat_tag);
        if (!c || atomic_load_explicit(&c->state, memory_order_acquire) != 1) return 0;
        if (g_compact_enabled && arch_compact_takes(a)) return 0;
    }
    // Every key verified live: mark ArchUse on the hit files so arch_sweep keeps them alive.
    for (uint32_t i = 0; i < r->n_keys; i++) {
        id<MTL4Archive> a = warm_keys_lookup_pair(kv[i]);
        if (a) arch_used(a);
    }
    return 1;
}
void warm_load_begin(void) {
    g_warm_dict = [NSMutableDictionary dictionary]; g_warm_loads = [NSMutableDictionary dictionary];
    atomic_store(&g_warm_done, 0);
    atomic_store(&g_warm_capped, 0); atomic_store(&g_warm_budget_stop, 0);
    atomic_store(&g_warm_budget_active, 0); atomic_store(&g_warm_mp_level, 0); atomic_store(&g_warm_avail_floor, 0); atomic_store(&g_warm_mp0, 0);
    atomic_store(&g_warm_avail_next_ns, 0);
    atomic_store(&g_warm_compile_only, 0); atomic_store(&g_warm_arch_hits, 0); atomic_store(&g_warm_compiled, 0);
    os_unfair_lock_lock(&g_warm_seen_lock); nvn_hm_clear(&g_warm_seen, NULL); os_unfair_lock_unlock(&g_warm_seen_lock);
    os_unfair_lock_lock(&g_pbase_lock); nvn_hm_clear(&g_pbase_arch, NULL); nvn_hm_clear(&g_pbase_warm, hm_rel); nvn_hm_clear(&g_pbase_trimmed, NULL); atomic_store_explicit(&g_pbase_arch_n, 0, memory_order_relaxed); os_unfair_lock_unlock(&g_pbase_lock);
}
// A prewarm list may name shaders of another version of the game: the bundled list of the version the profile was brought up on, packed with another version (the NSP script's
// derived profile: Hollow Knight: Silksong's 1.0.30000 list named 16 shaders its base game 1.0.27776 does not have), or a device's pso_user.tsv kept across a game update.
// A line with a key the shader map does not have is dropped quietly (the keys are counted in the "prewarm done" line); the game never draws with it
static NSString *warm_map_stage(NSString *key) {
    NSString *mk = [key hasSuffix:@"_b"] ? [key substringToIndex:key.length - 2] : key;   // library names are <map key>_b
    return shmap_stage_only(mk);
}
static int warm_stale(NSString *key, NSMutableSet<NSString *> *stale) {
    if (warm_map_stage(key)) return 0;
    if (![stale containsObject:key]) { [stale addObject:key]; g_warm_skip_stale++; }
    return 1;
}
static int warm_stale_vs(NSString *key, uint8_t stage, NSMutableSet<NSString *> *stale) {
    // Compute-path geometry readers (<map key>_bgv) run in the vertex slot (stage 0) of an R row.
    if (key.length > 4 && [key hasSuffix:@"_bgv"]) {
        if (stage != 0) return 1;
        NSString *st = shmap_stage_only([key substringToIndex:key.length - 4]);
        if ([st isEqualToString:@"geometry"]) return 0;
        if (!st && ![stale containsObject:key]) { [stale addObject:key]; g_warm_skip_stale++; }
        return 1;
    }
    return warm_stale(key, stale);
}
static NvShader *warm_shader_z(NSString *key, int stage, int zero, uint32_t dev_gen) {
    NSString *ck = shcache_key(key, stage, zero);
    os_unfair_lock_lock(&g_warm_dict_lock);
    id sh = g_warm_dict[ck];
    if (sh) { os_unfair_lock_unlock(&g_warm_dict_lock); return sh == NSNull.null ? nil : sh; }
    WarmLoad *load = g_warm_loads[ck];
    if (load) {
        // Hold a strong record, not the dictionary lock, across the wait. The owner has no dependency on another warm task.
        os_unfair_lock_unlock(&g_warm_dict_lock);
        dispatch_group_wait(load->done, DISPATCH_TIME_FOREVER);
        return load->shader;
    }
    load = [WarmLoad new]; load->done = dispatch_group_create();
    dispatch_group_enter(load->done); g_warm_loads[ck] = load;
    os_unfair_lock_unlock(&g_warm_dict_lock);
    NvShader *n = shader_load_z(key, stage, 0, zero, dev_gen);
    int compile_only = g_pre_tool || atomic_load_explicit(&g_warm_compile_only, memory_order_relaxed);
    if (!compile_only && n && n->stage == 0 && n->has_pull && !n->layer_out && hybrid_on()) pull_load(n);   // fully prepare before publishing
    if (n) g_warm_shaders++;
    os_unfair_lock_lock(&g_warm_dict_lock);
    NSUInteger dict_cap = (TARGET_OS_IPHONE || small_working_set(g_dev ? g_dev.recommendedMaxWorkingSetSize : 0)) ? 2048 : 8192;
    if (compile_only && g_warm_dict.count >= dict_cap) [g_warm_dict removeAllObjects];   // bound transient shader footprint during large compile-only scans
    g_warm_dict[ck] = n ?: (id)NSNull.null;
    load->shader = n;
    [g_warm_loads removeObjectForKey:ck];
    dispatch_group_leave(load->done);
    os_unfair_lock_unlock(&g_warm_dict_lock);
    return n;
}
NvShader *warm_shader(NSString *key, int stage) {
    return warm_shader_z(key, stage, atomic_load(&g_depth_zero), atomic_load(&g_depth_dev_gen));
}
void warm_enqueue(WarmItem *item) {
    os_unfair_lock_lock(&g_warm_lock);
    if (!g_warm_items) g_warm_items = [NSMutableArray array];   // here, not in warm_start: the prefetch finishes libraries before the first submission, and in runs with no prewarm list
    [g_warm_items addObject:item];
    atomic_store_explicit(&g_warm_ready, 1, memory_order_release);
    os_unfair_lock_unlock(&g_warm_lock);
}
// Maximum accepted rows per same-pair grouping window on live launches (!g_pre_tool).
// Grouping nearby R rows of the same (vs, fs) pair avoids concurrent workers racing on the same
// Metal 4 base or fn_claim capture, while resetting at file boundaries and every WARM_PAIR_WINDOW
// rows prevents late community-manifest variants from hoisting ahead of pso_user.tsv or early-game
// shaders when startup prewarm stops early on memory budget (#3561).
// Shared row deduplication state across per-list warm_parse_datas_ex calls (#4215).
@implementation WarmSeen @end
static WarmSeen *warm_seen_new(void) {
    WarmSeen *s = [WarmSeen new];
    s->seen_c = [NSMutableSet set];
    s->stale = [NSMutableSet set];
    s->seen_k = [NSMutableSet set];
    s->seen_mesh = [NSMutableDictionary dictionary];
    return s;
}
// The lists' lines as tasks; *lines: the lines they hold. max_lines > 0 caps total accepted rows (recording skipped count in *skipped and g_warm_capped).
// Scans the raw UTF-8 buffer in one pass so large manifests avoid allocating NSString/NSArray copies of every line (especially rows skipped past the cap).
// When seed_only is set, only inserts valid normalized C/R/M keys into seen without building tasks or touching stale/cap counters.
static NSArray<WarmTask *> *warm_parse_datas_ex(NSArray<NSData *> *datas, NSArray<NSString *> *labels, long max_lines, long *lines, long *skipped, WarmSeen *seen, int seed_only) {
    NSMutableArray<WarmTask *> *tasks = seed_only ? nil : [NSMutableArray array];
    NSMutableDictionary<NSString *, WarmTask *> *pairs = seed_only ? nil : [NSMutableDictionary dictionary];
    WarmSeen *s = seen ?: warm_seen_new();
    NSMutableSet<NSString *> *seen_c = s->seen_c, *stale = s->stale; long n = 0, drop = 0, pair_win = 0;
    NSMutableSet<NSData *> *seen_k = s->seen_k;   // rows recorded before pso_key_norm that are one pipeline now
    NSMutableDictionary<NSString *, NSMutableSet<NSData *> *> *seen_mesh = s->seen_mesh;
    int capped = 0;
    char hex[sizeof(pso_skey) * 2 + 1];
    int whole_group = g_pre_tool || atomic_load_explicit(&g_warm_compile_only, memory_order_relaxed);
    for (NSUInteger di = 0; di < datas.count; di++) {
        NSData *data = datas[di];
        NSString *label = labels && di < labels.count ? labels[di] : nil;
        if (capped) break;
        if (!seed_only && !whole_group) { [pairs removeAllObjects]; pair_win = 0; }
        @autoreleasepool {
            const char *p = (const char *)data.bytes, *end = p + data.length;
            unsigned long nl = 0;
            while (p < end) {
                const char *line = p;
                const char *eol = memchr(p, '\n', (size_t)(end - p));
                const char *le = eol ? eol : end;
                p = eol ? eol + 1 : end;
                size_t len = (size_t)(le - line);
                if (!len || line[0] == '#') continue;
                nl++;
                if (capped) { drop++; continue; }
                if (len < 2 || line[1] != '\t') continue;
                const char *c1 = line + 2;
                const char *tab2 = memchr(c1, '\t', (size_t)(le - c1));
                size_t c1_len = (size_t)((tab2 ? tab2 : le) - c1);
                WarmTask *t = nil;
                if (line[0] == 'C') {
                    if (!c1_len) continue;
                    NSString *ckey = [[NSString alloc] initWithBytes:c1 length:c1_len encoding:NSUTF8StringEncoding];
                    if (!ckey || [seen_c containsObject:ckey]) continue;
                    [seen_c addObject:ckey];
                    if (seed_only) continue;
                    if (warm_stale(ckey, stale) || stage_of(warm_map_stage(ckey)) != 5) continue;
                    if (max_lines > 0 && n >= max_lines) { capped = 1; drop++; continue; }
                    t = [WarmTask new]; t->kind = 2; t->key = ckey; t->stage = 5; [tasks addObject:t];
                } else if (line[0] == 'R') {
                    if (!c1_len || c1_len > sizeof(pso_skey) * 2) continue;
                    memcpy(hex, c1, c1_len); hex[c1_len] = 0;
                    pso_skey sk; if (pso_skey_parse(hex, &sk) || !pso_formats_valid(sk.k.cfmt, sk.k.dfmt, sk.k.sfmt) || !pso_fz_valid(&sk)) continue;
                    if (!g_pre_export) sk.k.samples = gpu_samples(sk.k.samples);   // a row from a GPU with more samples: the pipeline the draws ask for here
                    NSData *kd = [NSData dataWithBytes:&sk length:sizeof sk]; if ([seen_k containsObject:kd]) continue;
                    [seen_k addObject:kd];
                    if (seed_only) continue;
                    NSString *vkey = warm_key(sk.vs, sizeof sk.vs), *fkey = warm_key(sk.fs, sizeof sk.fs);
                    if (!vkey.length || warm_stale_vs(vkey, sk.vs_stage, stale) || (fkey.length && warm_stale(fkey, stale))) continue;
                    if (max_lines > 0 && n >= max_lines) { capped = 1; drop++; continue; }
                    NSString *pk = [NSString stringWithFormat:@"%@|%@", vkey, fkey];
                    t = pairs[pk];
                    if (!t) { t = [WarmTask new]; t->kind = 1; t->vkey = vkey; t->fkey = fkey; t->rs = [NSMutableArray array]; pairs[pk] = t; [tasks addObject:t]; }
                    [t->rs addObject:kd];
                } else if (line[0] == 'M' && tab2) {
                    const char *c2 = tab2 + 1;
                    if (memchr(c2, '\t', (size_t)(le - c2))) continue;   // M rows have exactly 3 columns
                    size_t c2_len = (size_t)(le - c2);
                    if (!c2_len || c2_len > sizeof(pso_skey) * 2) continue;
                    memcpy(hex, c2, c2_len); hex[c2_len] = 0;
                    pso_skey sk; if (pso_mesh_skey_parse(hex, &sk)) continue;
                    if (!g_pre_export) sk.k.samples = gpu_samples(sk.k.samples);
                    NSString *c1s = [[NSString alloc] initWithBytes:c1 length:c1_len encoding:NSUTF8StringEncoding];
                    if (!c1s) continue;
                    NSData *kd = [NSData dataWithBytes:&sk length:sizeof sk];
                    NSMutableSet<NSData *> *seen_for_task = seen_mesh[c1s];   // The same mesh state with a different task shader is a different pipeline.
                    if (!seen_for_task) { seen_for_task = [NSMutableSet set]; seen_mesh[c1s] = seen_for_task; }
                    if ([seen_for_task containsObject:kd]) continue;
                    [seen_for_task addObject:kd];
                    if (seed_only) continue;
                    NSString *vkey = warm_key(sk.vs, sizeof sk.vs), *fkey = warm_key(sk.fs, sizeof sk.fs);
                    NSString *tkey = [c1s isEqualToString:@"-"] ? nil : c1s;
                    if (!vkey.length || warm_stale(vkey, stale) || (fkey.length && warm_stale(fkey, stale)) ||
                        (tkey && (!tkey.length || warm_stale(tkey, stale)))) continue;
                    // warm_shader caches by name, so reject a mismatched stage before it can publish a shader.
                    if (![warm_map_stage(vkey) isEqualToString:@"mesh"] ||
                        (fkey.length && ![warm_map_stage(fkey) isEqualToString:@"pixel"]) ||
                        (tkey && ![warm_map_stage(tkey) isEqualToString:@"task"])) continue;
                    if (max_lines > 0 && n >= max_lines) { capped = 1; drop++; continue; }
                    t = [WarmTask new]; t->kind = 3; t->vkey = vkey; t->fkey = fkey; t->tkey = tkey;
                    t->rs = [NSMutableArray arrayWithObject:kd];
                    [tasks addObject:t];
                } else continue;
                n++;
                if (!whole_group && ++pair_win >= WARM_PAIR_WINDOW) { [pairs removeAllObjects]; pair_win = 0; }
            }
            if (!seed_only && label.length) MLOG("pipeline prewarm list %s: %lu lines", label.UTF8String, nl);   // Diagnostics: how many lines each manifest gave (when a device warms up 0, shows which one was missing)
        }
    }
    if (!seed_only) {
        atomic_store(&g_warm_capped, capped);
        if (skipped) *skipped = drop;
        if (lines) *lines = n;
    }
    return tasks;
}
NSArray<WarmTask *> *warm_parse_datas(NSArray<NSData *> *datas, NSArray<NSString *> *labels, long max_lines, long *lines, long *skipped) {
    return warm_parse_datas_ex(datas, labels, max_lines, lines, skipped, nil, 0);
}
NSArray<WarmTask *> *warm_parse_cap(NSArray<NSString *> *paths, long max_lines, long *lines, long *skipped) {
    NSMutableArray<NSData *> *datas = [NSMutableArray arrayWithCapacity:paths.count];
    NSMutableArray<NSString *> *labels = [NSMutableArray arrayWithCapacity:paths.count];
    NSMutableSet<NSData *> *seen_fh = [NSMutableSet setWithCapacity:paths.count];
    for (NSString *path in paths) {
        NSData *data = pso_manifest_read_data(path);
        if (!data) { MLOG("[RED] cannot read prewarm list: %s", path.UTF8String); continue; }
        uint8_t fh[32]; CC_SHA256(data.bytes, (CC_LONG)data.length, fh);
        NSData *fhd = [NSData dataWithBytes:fh length:32];
        if ([seen_fh containsObject:fhd]) continue;
        [seen_fh addObject:fhd];
        [datas addObject:data]; [labels addObject:path];
    }
    return warm_parse_datas_ex(datas, labels, max_lines, lines, skipped, nil, 0);
}
NSArray<WarmTask *> *warm_parse(NSArray<NSString *> *paths, long *lines) {
    return warm_parse_cap(paths, 0, lines, NULL);
}
void arch_adopt_files(int prebuilt_only);
// Compile-only prewarm captures whose shader function was under way in another capture (fn_claim): deferred like PreLater so workers
// keep compiling unrelated pipelines and never fall back to unarchived plain_rps/plain_cps builds whose result would be discarded (#4007).
@implementation WarmLater @end
static NSMutableArray<WarmLater *> *g_warm_later;
static _Atomic int g_warm_defer_on;
static void warm_later_reset(void) {
    pthread_mutex_lock(&g_fn_mu);
    [g_warm_later removeAllObjects];
    pthread_mutex_unlock(&g_fn_mu);
}
static void warm_later_put(WarmLater *wl) {
    pthread_mutex_lock(&g_fn_mu);
    if (!g_warm_later) g_warm_later = [NSMutableArray array];
    [g_warm_later addObject:wl];
    pthread_cond_broadcast(&g_fn_cv);
    pthread_mutex_unlock(&g_fn_mu);
}
static WarmLater *warm_later_take(int wait) {
    pthread_mutex_lock(&g_fn_mu);
    for (;;) {
        NSUInteger n = g_warm_later.count;
        for (NSUInteger i = 0; i < n; i++) {
            WarmLater *wl = g_warm_later[i];
            if (!fn_busy(wl->fk, wl->fn) && g_fn_nbusy + wl->fn <= FN_BUSY_MAX) {
                if (i + 1 < n) g_warm_later[i] = g_warm_later[n - 1];
                [g_warm_later removeLastObject];
                if (!g_warm_later.count) pthread_cond_broadcast(&g_fn_cv);
                pthread_mutex_unlock(&g_fn_mu);
                return wl;
            }
        }
        if (!wait || !g_warm_later.count || atomic_load(&g_warm_stop)) break;
        struct timespec until; clock_gettime(CLOCK_REALTIME, &until); until.tv_sec++;
        pthread_cond_timedwait(&g_fn_cv, &g_fn_mu, &until);
    }
    pthread_mutex_unlock(&g_fn_mu);
    return nil;
}
static void warm_compile_capture_ex(int kind, MTL4PipelineDescriptor *d, int vd, int need_compact, NSString *err_ctx, int allow_defer, int count_done) {
    uint64_t ct0 = bp_now(); int cap = 0, busy = 0; NSError *e = nil;
    int wait_ms = allow_defer ? 0 : fn_wait_ms();
    id ps = kind == 2 ? (id)arch_capture_cs_sparse_try((MTL4ComputePipelineDescriptor *)d, &e, &cap, wait_ms, allow_defer ? &busy : NULL, NULL)
                      : (id)arch_capture_sparse_try(d, &e, vd, &cap, wait_ms, allow_defer ? &busy : NULL, NULL);
    if (busy) {
        WarmLater *wl = [WarmLater new];
        wl->kind = kind; wl->vd = vd; wl->need_compact = need_compact; wl->count_done = count_done; wl->desc = d; wl->err_ctx = err_ctx;
        wl->fn = fn_ids(d, wl->fk);
        warm_later_put(wl);
        return;
    }
    uint64_t ct1 = bp_now();
    if (need_compact) {
        if (kind == 1) { g_compact_ns += ct1 - ct0; if (cap) { g_compacted++; g_compact_bases++; } else g_compact_bad = 1; }
        else { if (cap) g_compacted++; else g_compact_bad = 1; }
    }
    if (count_done) g_warm_done++;
    if (ps && cap) {
        if (kind == 1) { g_pb_built++; g_pt_comp_ns += ct1 - ct0; g_pb_base_ns += ct1 - ct0; atomic_fetch_add(&g_warm_compiled, 1); g_warm_rps++; }
        else if (kind == 2) { atomic_fetch_add(&g_cps_built, 1); atomic_fetch_add(&g_cps_build_ns, ct1 - ct0); atomic_fetch_add(&g_warm_compiled, 1); g_warm_cps++; }
        else { g_mtk_built++; atomic_fetch_add(&g_warm_compiled, 1); g_warm_mps++; }
    } else if (ps) {
        // Plain fallback (not captured into the archive) is discarded in compile-only mode: do not count it as compiled-and-captured.
        atomic_fetch_add_explicit(&g_warm_rec_uncaptured, 1, memory_order_relaxed);
        if (kind == 1) g_warm_rps++;
        else if (kind == 2) g_warm_cps++;
        else { g_mtk_dev++; g_warm_mps++; }
    } else {
        g_pre_warm_failed++;
        if (kind == 1) MLOG("[RED] background render pipeline creation failed: %s", e.localizedDescription.UTF8String);
        else if (kind == 2) MLOG("[RED] background compute pipeline creation failed: %s", e.localizedDescription.UTF8String);
        else MLOG("[RED] task / mesh pipeline prewarm failed: %s: %s", err_ctx ? err_ctx.UTF8String : "-", e ? e.localizedDescription.UTF8String : "invalid depth/stencil formats");
    }
}
void warm_compile_capture(int kind, MTL4PipelineDescriptor *d, int vd, int need_compact, NSString *err_ctx, int allow_defer) {
    warm_compile_capture_ex(kind, d, vd, need_compact, err_ctx, allow_defer, 1);
}
static void warm_run_later(WarmLater *wl) {
    @autoreleasepool { warm_compile_capture_ex(wl->kind, wl->desc, wl->vd, wl->need_compact, wl->err_ctx, 1, wl->count_done); }
}
static int warm_compute_offs(NvShader *cs, int include_pm_off, int offs[2]) {
    int base = FN_OFF_BORDER | FN_OFF_SPARSE | (sb_checked_need(NULL, cs) ? 0 : FN_OFF_SB);
    offs[0] = base;
    if (cs && include_pm_off && fn_has_pool_mark(cs->fn)) {
        offs[1] = base | FN_OFF_POOL_MARK;
        return 2;
    }
    return 1;
}
void warm_task(WarmTask *t) {
    @autoreleasepool {
        int zero = atomic_load(&g_depth_zero);
        uint32_t gen = atomic_load(&g_depth_dev_gen);
        int compile_only = g_comp4 && g_arch_cap && (g_pre_tool || atomic_load_explicit(&g_warm_compile_only, memory_order_relaxed));
        int allow_defer = atomic_load_explicit(&g_warm_defer_on, memory_order_relaxed);
        if (t->kind == 2) {
            NvShader *cs = warm_shader_z(t->key, 5, zero, gen); NSError *e = nil;
            int offs[2];
            int noff = warm_compute_offs(cs, g_pre_tool || ps_pool_mark_skip_mode() != 0, offs);
            if (compile_only) {
                int done_counted = 0, non_arch = 0;
                for (int vi = 0; vi < noff; vi++) {
                    MTL4FunctionDescriptor *fd = cs ? fn4_of_b(cs->fn, offs[vi]) : nil;
                    if (fd && ([fd isKindOfClass:MTL4LibraryFunctionDescriptor.class] || fd_host_fc(fd))) {
                        MTL4ComputePipelineDescriptor *d = [MTL4ComputePipelineDescriptor new]; d.computeFunctionDescriptor = fd;
                        int need_compact = 0; uint64_t ak = 0, ak3 = 0; MTL4PipelineDescriptor *fb_used = nil;
                        int hit = arch_index_has_sparse_ex(d, 1, &need_compact, &ak, &ak3, &fb_used);
                        warm_rec_note_key(ak, ak3);
                        if (hit && !need_compact) {
                            atomic_fetch_add(&g_warm_arch_hits, 1); g_warm_cps++; continue;
                        }
                        if (warm_claim_key(ak ? ak : ak3)) {
                            int count_done = (vi == noff - 1);
                            if (count_done) done_counted = 1;
                            warm_compile_capture_ex(2, fb_used ?: d, 0, need_compact, nil, allow_defer, count_done);
                            continue;
                        }
                        g_warm_cps++;
                    } else if (cs && !non_arch) {
                        non_arch = 1;
                        warm_rec_note_non_arch_line([NSString stringWithFormat:@"C\t%@\n", t->key], 2);
                    }
                }
                if (!done_counted) g_warm_done++;
                return;
            }
            for (int vi = 0; vi < noff; vi++) {
                e = nil;
                int arch = 0;
                id ps = cs ? cps_new_b_a(cs->fn, offs[vi], &e, &arch) : nil;   // the common pipelines (g_cps): probe/startup and, for pool-marked kernels, steady-frame
                if (cs && !ps) MLOG("[RED] background compute pipeline creation failed: %s", e.localizedDescription.UTF8String);
                if (ps && g_pre_tool) g_warm_cps++;   // the prebuild tool: captured for the archive, nothing kept
                else if (ps) { WarmItem *item = [WarmItem new]; item->kind = 2; item->off = offs[vi]; item->archived = arch; item->key = t->key; item->shader = cs; item->object = ps; warm_enqueue(item); g_warm_cps++; }
            }
            g_warm_done++; return;
        }
        pso_skey sk; [t->rs[0] getBytes:&sk length:sizeof sk];
        NvShader *vs = warm_shader_z(t->vkey, sk.vs_stage, zero, gen), *fs = t->fkey.length ? warm_shader_z(t->fkey, sk.fs_stage, zero, gen) : nil;
        NSString *vs_ck = shcache_key(t->vkey, sk.vs_stage, zero);
        if (t->kind == 3) {
            NvShader *ts = t->tkey ? warm_shader_z(t->tkey, 3, zero, gen) : nil;
            if (vs && vs->stage == 4 && vs->mesh_kind == 2 && vs->fn &&
                (!t->fkey.length || (fs && fs->stage == 1 && fs->fn)) &&
                (t->tkey ? (ts && ts->stage == 3 && ts->mesh_kind == 1 && ts->fn && !vs->mesh_notask) : vs->mesh_notask)) {
                NSError *error = nil;
                if (!ps_sw_on(sb_fits_mode()) && sb_fits_elig3(ts, vs, fs)) sk.k.sb_checked = 255;
                if (pso_key_keeps_src1_mrt(&sk.k, fs)) pso_key_drop_mrt_for_dual(&sk.k);   // native mesh pipelines build whole (validateWithDevice forbids SRC1 + MRT; live draws split to color 0)
                if (compile_only) {
                    MTLRenderPipelineDescriptor *d = pso_desc(&sk.k, nil, fs, nil, 0);
                    if (pso_desc_formats_valid(d, NULL, NULL)) {
                        id<MTLFunction> ff = d.fragmentFunction ?: ps_mtk_nop_fragment();
                        MTL4MeshRenderPipelineDescriptor *m4 = ps_mtk_desc4(d, ts, vs, ff, pso_off(&sk.k, fs, 0));
                        if (m4) {
                            int need_compact = 0; uint64_t ak = 0, ak3 = 0; MTL4PipelineDescriptor *fb_used = nil;
                            int hit = arch_index_has_sparse_ex(m4, 0, &need_compact, &ak, &ak3, &fb_used);
                            warm_rec_note_key(ak, ak3);
                            if (hit && !need_compact) {
                                atomic_fetch_add(&g_warm_arch_hits, 1); g_warm_mps++; g_warm_done++; return;
                            }
                            if (warm_claim_key(ak ? ak : ak3)) {
                                NSString *ctx = [NSString stringWithFormat:@"task %s mesh %s fragment %s", ts ? ts->key : "-", vs->key, fs ? fs->key : "-"];
                                warm_compile_capture(3, fb_used ?: m4, 0, need_compact, ctx, allow_defer);
                                return;
                            }
                            g_warm_mps++;
                        } else {
                            warm_rec_note_uncacheable();
                        }
                    }
                    g_warm_done++; return;
                }
                int arch = 0;
                id<MTLRenderPipelineState> ps = ps_mtk_build(&sk.k, ts, vs, fs, &error, &arch);
                if (ps && g_pre_tool) g_warm_mps++;   // the prebuild tool: captured for the archive, nothing kept
                else if (ps) {
                    WarmItem *item = [WarmItem new]; item->kind = 3; item->archived = arch; item->pso = sk.k; item->object = ps;
                    item->vs = vs; item->vs_key = vs_ck; item->fs = fs; item->fs_key = t->fkey; item->ts = ts; item->ts_key = t->tkey;
                    warm_enqueue(item); g_warm_mps++;
                } else { g_pre_warm_failed++; MLOG("[RED] task / mesh pipeline prewarm failed: task %s mesh %s fragment %s: %s",
                                                   ts ? ts->key : "-", vs->key, fs ? fs->key : "-", error ? error.localizedDescription.UTF8String : "invalid depth/stencil formats"); }
            }
            g_warm_done++; return;
        }
        for (NSData *row in t->rs) {
            if (atomic_load(&g_warm_stop) || warm_budget_exceeded()) break;
            @autoreleasepool {
                [row getBytes:&sk length:sizeof sk];
                if (!vs || (t->fkey.length && !fs)) { g_warm_done++; continue; }
                id<MTLFunction> fsfn = nil;
                if (sk.fz) {
                    uint32_t cls;
                    if (!pso_fz_valid(&sk) || (sk.fz_desc.kind == 1 && fs && pso_cls_cfmt(sk.k.cfmt, fs, &cls))) { g_warm_skip_fz++; g_warm_done++; continue; }
                    if (sk.fz_desc.kind == 1 && fs) { int fx[32]; for (int i = 0; i < 32; i++) fx[i] = sk.fz_desc.fx[i] < 0 ? -1 : (int)(unsigned char)sk.fz_desc.fx[i]; fsfn = bf_fn(fs, fx, sk.fz_desc.fbmask, sk.k.lmap); }
                    if (!fsfn) { g_warm_skip_fz++; g_warm_done++; continue; }
                }
                pso_key k = sk.k; k.vs = (__bridge void *)vs; k.fs = (__bridge void *)fs; k.fsfn = (__bridge void *)fsfn;   // pso_skey_parse normalized rows written before the key was
                if (!ps_sw_on(sb_fits_mode()) && sb_fits_elig3(NULL, vs, fs)) k.sb_checked = 255;
                if (!sk.merged && !sk.fz && (!g_comp4 || (fs && fs->rf.reads_prim_id)) && pso_key_keeps_src1_mrt(&k, fs)) pso_key_drop_mrt_for_dual(&k);   // matches live draws' color-0-only pass split on MTLDevice / PSO_WHOLE
                int pull = !sk.merged && !sk.fz && ps_pull_conversion(vs, &k);   // the layout's pipeline is its pulling one (pull_pso)
                MTLRenderPipelineDescriptor *desc = pull ? pso_desc_pull(&k, vs, fs) : nil;
                if (!desc) { pull = 0; desc = pso_desc(&k, vs, fs, fsfn, sk.merged); }
                uint64_t off = pso_off(&k, fs, sk.merged);
                if (compile_only) {
                    if (!pso_desc_formats_valid(desc, NULL, NULL)) { g_warm_done++; continue; }
                    int non_arch = desc.rasterizationEnabled && ([desc.label isEqualToString:PSO_FACE] || ([desc.label isEqualToString:PSO_WHOLE] && pso_desc_has_src1_mrt(desc)));
                    int whole = pso_whole_direct(desc);
                    MTL4RenderPipelineDescriptor *b = !non_arch ? pso_desc4(desc, desc.rasterizationEnabled && !whole, off) : nil;
                    if (b) {
                        int vd = whole; MTLVertexDescriptor *mvd = b.vertexDescriptor;
                        for (NSUInteger i = 0; mvd && i < 31 && !vd; i++) vd = mvd.attributes[i].format != MTLVertexFormatInvalid;
                        int need_compact = 0; uint64_t ak = 0, ak3 = 0; MTL4PipelineDescriptor *fb_used = nil;
                        int hit = arch_index_has_sparse_ex(b, vd, &need_compact, &ak, &ak3, &fb_used);
                        warm_rec_note_key(ak, ak3);
                        if (hit && !need_compact) {
                            atomic_fetch_add(&g_warm_arch_hits, 1); g_warm_rps++; g_warm_done++; continue;
                        }
                        if (!warm_claim_key(ak ? ak : ak3)) { g_warm_rps++; g_warm_done++; continue; }
                        warm_compile_capture(1, fb_used ?: b, vd, need_compact, nil, allow_defer);
                        continue;
                    }
                    // Non-archiveable pipelines (depth-only without fragment function, PSO_WHOLE, PSO_FACE): skip in offline tool; hydrate on live launch so draws do not compile on the submit thread.
                    if (g_pre_tool) { g_warm_done++; continue; }
                    char nh[sizeof(pso_skey) * 2 + 1]; pso_skey_hex(&sk, nh);
                    warm_rec_note_non_arch_line([NSString stringWithFormat:@"R\t%s\n", nh], 1);
                }
                NSError *e = nil; int arch = 0; id ps = pso_build_ex_a(desc, off, &e, 1, &arch);
                g_warm_done++;
                if (!ps) { g_pre_warm_failed++; MLOG("[RED] background render pipeline creation failed: %s", e.localizedDescription.UTF8String); continue; }
                if (g_pre_tool) { g_warm_rps++; continue; }   // the prebuild tool: the base is in the serializer; keep nothing
                WarmItem *item = [WarmItem new]; item->kind = 1; item->pull = pull; item->archived = arch && !sk.merged && !sk.fz; item->vs_key = vs_ck; item->fs_key = t->fkey; item->vs = vs; item->fs = fs; item->fsfn = fsfn; item->pso = k; item->object = ps;
                warm_enqueue(item); g_warm_rps++;
            }
        }
    }
}
void warm_finish(void) {
    int partial = atomic_load(&g_warm_capped) || atomic_load(&g_warm_budget_stop);
    int compile_only = atomic_load(&g_warm_compile_only);
    if ((g_warm_rps + g_warm_cps + g_warm_mps) && !partial) { atomic_store(&g_sweep_warm, 1); arch_sweep(); }   // the lists asked for their pipelines: the files none was taken from go
    MLOG("pipeline prewarm done: shaders %llu / render pipelines %llu (specialized fragment skipped %llu) / compute pipelines %llu, background time %.1f ms; shader keys not in the shader map (another game version) %llu%s",
         (unsigned long long)g_warm_shaders, (unsigned long long)g_warm_rps, (unsigned long long)g_warm_skip_fz, (unsigned long long)g_warm_cps, (bp_now() - g_warm_t0) / 1e6, (unsigned long long)g_warm_skip_stale,
         compile_only ? [NSString stringWithFormat:@"; archive compile-only: %llu indexed, %llu compiled", (unsigned long long)atomic_load(&g_warm_arch_hits), (unsigned long long)atomic_load(&g_warm_compiled)].UTF8String : "");
    if (g_warm_mps) MLOG("pipeline prewarm: %llu native task / mesh pipelines; so far %llu taken from the pipeline archive, %llu built and captured for it, %llu built without it",
                         (unsigned long long)g_warm_mps, (unsigned long long)g_mtk_arch, (unsigned long long)g_mtk_built, (unsigned long long)g_mtk_dev);
    char again[96] = "";   // only a compacting start captures bases again
    if (g_compact_enabled) snprintf(again, sizeof again, " (%d of them captured again for the compaction, %.1f ms)", (int)g_compact_bases, g_compact_ns / 1e6);
    if (g_comp4) MLOG("pipeline bases so far: %llu compiled, %llu from the archive%s, %llu reused (%.1f ms for the bases); %llu specializations (their descriptors %s), %llu pipelines without a base (MTLDevice)",
                      (unsigned long long)g_pb_built, (unsigned long long)g_pb_archived, again, (unsigned long long)g_pb_reused, g_pb_base_ns / 1e6, (unsigned long long)g_pb_spec,
                      (const char *[]){"not asked for yet", "returned retained", "returned autoreleased"}[atomic_load(&g_spec_own) % 3], (unsigned long long)g_pb_legacy);
    if (g_arch_bundles.count || g_arch_cap) MLOG("compute pipelines so far: %llu from the archive bundled with the app, %llu from this device's archive, %llu built (%.1f ms looking up, %.1f ms building)",
                                         (unsigned long long)g_cps_arch, (unsigned long long)g_cps_run, (unsigned long long)g_cps_built, g_cps_look_ns / 1e6, g_cps_build_ns / 1e6);
    // All warm tasks have joined. WarmItems retain published shaders until the submit thread claims them.
    // Drop negative results too: demand loading keeps its existing retry behavior, independent of the warm dictionary.
    g_warm_dict = nil; g_warm_loads = nil;
    os_unfair_lock_lock(&g_warm_seen_lock); nvn_hm_clear(&g_warm_seen, NULL); os_unfair_lock_unlock(&g_warm_seen_lock);
    if (!g_pre_tool && !atomic_load(&g_warm_bg) && small_working_set(g_dev ? g_dev.recommendedMaxWorkingSetSize : 0)) {
        uint64_t trimmed_bases = pbase_trim_archived();
        if (trimmed_bases) MLOG("pipeline prewarm: released %llu archived base pipelines after specialization (Metal's working set under 6 GB)", (unsigned long long)trimmed_bases);
    }
    atomic_store(&g_warm_running, 0);
    if (compile_only && !atomic_load(&g_warm_bg)) {
        // Flush any newly compiled or compacted periods synchronously and adopt the new archive files before frame 1
        // so draws in this same session find them in g_arch_ix without recompiling.
        arch_flush_wait();
        if (g_arch_q) dispatch_sync(g_arch_q, ^{});
        if (!atomic_load(&g_warm_stop)) arch_adopt_files(0);
        arch_compat_save();
    } else arch_flush();   // the period of the recaptured bases (compaction finishes once it is written), after the prewarm stops recapturing them; recaptures still queued close it (arch_harvest)
    if (g_comp4 && !g_pre_tool && !atomic_load(&g_warm_stop)) arch_warm_bg_all(0);
    @autoreleasepool { pso_prebuild_bg(); }   // then, once, the bases every shader pair's hybrid draws need
}
// The process is ending (dm_gfx_quit_begin, atexit): the prewarm and the pairs' prebuild take nothing more, so the archive's write does not share the compiler with them and no
// capture joins a period after the exit handed it over; what they had not built is built at the next start. The compiles under way finish (the period's write waits for them)
void mtl_warm_stop(void) {
    ps_gpu_keep_quit();
    if (atomic_exchange(&g_warm_stop, 1)) return;
    if (atomic_load(&g_warm_running)) MLOG("pipeline prewarm stopped: the process is ending (%llu lines done)", (unsigned long long)g_warm_done);
    if (atomic_load(&g_pre_running)) MLOG("pipeline prebuild stopped: the process is ending (%d pairs handed out)", (int)atomic_load(&g_pre_next));
}
// Wait for the background warm-up to finish (at most timeout_ms): returns how many milliseconds were actually waited, 0 if it is not running. On first install the system shader cache is fully cold; if warm-up is slower than the player entering a run,
// pipelines not yet warmed are compiled on the spot on the submit thread = in-run stutter; the loading screen on entering a run blocks the player anyway, so let it load a little longer (called where hle_nvn.c presents).
int mtl_warm_wait(int timeout_ms) {
    if (!atomic_load(&g_warm_running)) return 0;
    uint64_t t0 = bp_now();
    while (atomic_load(&g_warm_running) && (bp_now() - t0) / 1000000ull < (uint64_t)timeout_ms) usleep(2000);
    return (int)((bp_now() - t0) / 1000000ull) + 1;
}
// ---- The prepare step: the prewarm before the game's first frame, with a progress screen ----
// With a window (or DM_PSO_PREPARE=1), the first submission waits until every line of the prewarm lists (the profile's pso_manifest.tsv, then this device's pso_user.tsv) is built:
// the shaders loaded and the pipelines made, on as many workers as the device has cores, at user-initiated QoS, since the game draws nothing meanwhile. It runs at the first
// submission and not before the game starts because the vertex entry every pipeline is built with follows the game's depth mode (nvnDeviceSetDepthMode), which is known only by then.
// Each start runs it: when everything is in the Metal shader cache and the pipeline archive it takes well under a second, and only past 0.5 s (with 0.3 s or more still to go) does the front end show its screen
// ("Preparing shaders", a bar and a count: front_progress). A stamp that says the step ran would skip it exactly when the system dropped the Metal cache (an OS update, storage
// pressure on iOS), which is when it is needed. DM_PSO_PREPARE=0: the prewarm runs in the background as before (as it does without a window); DM_PSO_PREPARE_THREADS=<n> sets the workers
void front_progress(const char *title, long done, long total);
__attribute__((weak)) void front_progress(const char *title, long done, long total) { (void)title; (void)done; (void)total; }   // the front ends' (front.h); none in the unit tests
int prepare_on(void) {
    static int v = -1;
    if (v < 0) { const char *e = getenv("DM_PSO_PREPARE");
        if (e && !strcmp(e, "0")) { MLOG("DM_PSO_PREPARE=0: the pipeline prewarm runs in the background, the game does not wait for it"); v = 0; }
        else v = (e && !strcmp(e, "1")) || front_metal_layer() != NULL; }
    return v;
}
static int prepare_workers(void) {
    const char *e = getenv("DM_PSO_PREPARE_THREADS"); int n = e ? atoi(e) : 0;
    if (n <= 0) { size_t sz = sizeof n; if (sysctlbyname("hw.activecpu", &n, &sz, NULL, 0) || n < 2) n = 2; }
    return n;
}
// Compile-only prewarm task order (mirroring pre_order for pso_prebuild): hand out tasks by the total row count of their
// longest fn_claim-serialized shader function, most first, grouping each bottleneck shader's tasks together in list order.
// Covers render (vertex), mesh (max of task and mesh: fn_ids claims both) and compute (kernel) so long serial chains start
// at t = 0 and overlap with other workers via warm_later_take instead of piling up single-threaded at the end (#4074).
NSArray<WarmTask *> *warm_order(NSArray<WarmTask *> *tasks) {
    NSUInteger n = tasks.count;
    if (n <= 1) return tasks;
    NSMutableDictionary<NSString *, NSNumber *> *vc = [NSMutableDictionary dictionary];
    NSMutableDictionary<NSString *, NSNumber *> *tc = [NSMutableDictionary dictionary];
    NSMutableDictionary<NSString *, NSNumber *> *mc = [NSMutableDictionary dictionary];
    NSMutableDictionary<NSString *, NSNumber *> *cc = [NSMutableDictionary dictionary];
    for (WarmTask *t in tasks) {
        NSUInteger rows = t->kind == 2 ? 1 : t->rs.count;
        if (t->kind == 1 && t->vkey) vc[t->vkey] = @(vc[t->vkey].unsignedIntegerValue + rows);
        else if (t->kind == 3) {
            if (t->vkey) mc[t->vkey] = @(mc[t->vkey].unsignedIntegerValue + rows);
            if (t->tkey) tc[t->tkey] = @(tc[t->tkey].unsignedIntegerValue + rows);
        } else if (t->kind == 2 && t->key) cc[t->key] = @(cc[t->key].unsignedIntegerValue + rows);
    }
    NSUInteger *cnt = calloc(n, sizeof(NSUInteger));
    uint8_t *tag = calloc(n, sizeof(uint8_t));
    if (!cnt || !tag) { free(cnt); free(tag); return tasks; }
    for (NSUInteger i = 0; i < n; i++) {
        WarmTask *t = tasks[i];
        if (t->kind == 1 && t->vkey) {
            cnt[i] = vc[t->vkey].unsignedIntegerValue; tag[i] = 1;
        } else if (t->kind == 3) {
            NSUInteger m = t->vkey ? mc[t->vkey].unsignedIntegerValue : 0;
            NSUInteger k = t->tkey ? tc[t->tkey].unsignedIntegerValue : 0;
            if (k >= m && t->tkey) { cnt[i] = k; tag[i] = 2; }
            else if (t->vkey) { cnt[i] = m; tag[i] = 3; }
        } else if (t->kind == 2 && t->key) {
            cnt[i] = cc[t->key].unsignedIntegerValue; tag[i] = 4;
        }
    }
    NSMutableArray<NSNumber *> *ord = [NSMutableArray arrayWithCapacity:n];
    for (NSUInteger i = 0; i < n; i++) [ord addObject:@(i)];
    [ord sortWithOptions:NSSortStable usingComparator:^NSComparisonResult(NSNumber *a, NSNumber *b) {
        NSUInteger ia = a.unsignedIntegerValue, ib = b.unsignedIntegerValue;
        if (cnt[ia] != cnt[ib]) return cnt[ia] > cnt[ib] ? NSOrderedAscending : NSOrderedDescending;
        if (cnt[ia] <= 1) return NSOrderedSame;   // single-row shaders keep list order
        if (tag[ia] != tag[ib]) return tag[ia] < tag[ib] ? NSOrderedAscending : NSOrderedDescending;
        NSString *ka = tag[ia] == 2 ? tasks[ia]->tkey : tag[ia] == 4 ? tasks[ia]->key : tasks[ia]->vkey;
        NSString *kb = tag[ib] == 2 ? tasks[ib]->tkey : tag[ib] == 4 ? tasks[ib]->key : tasks[ib]->vkey;
        return ka && kb ? [ka compare:kb] : NSOrderedSame;
    }];
    NSMutableArray<WarmTask *> *out = [NSMutableArray arrayWithCapacity:n];
    for (NSUInteger i = 0; i < n; i++) [out addObject:tasks[ord[i].unsignedIntegerValue]];
    free(cnt); free(tag);
    return out;
}
static void warm_prog_begin(warm_prog_t *p, long total) {
    memset(p, 0, sizeof *p);
    p->done0 = atomic_load(&g_warm_done);
    p->total = total;
    p->t0 = bp_now();
    p->built0 = g_pb_built; p->arch0 = g_pb_archived; p->reused0 = g_pb_reused; p->spec0 = g_pb_spec;
    p->shaders0 = g_warm_shaders; p->rps0 = g_warm_rps; p->cps0 = g_warm_cps;
    p->hits0 = atomic_load(&g_warm_arch_hits); p->comp0 = atomic_load(&g_warm_compiled);
    p->workers = prepare_workers();
}
static long warm_prog_done(const warm_prog_t *p) {
    long done = atomic_load(&g_warm_done) - p->done0;
    if (done < 0) done = 0;
    if (done > p->total) done = p->total;
    return done;
}
static void warm_prepare_run(NSArray<WarmTask *> *tasks, warm_prog_t *prog) {
    NSArray<WarmTask *> *ordered = atomic_load_explicit(&g_warm_compile_only, memory_order_relaxed) ? warm_order(tasks) : tasks;
    long n = (long)ordered.count;
    warm_later_reset();
    atomic_store(&g_warm_defer_on, 1);
    __block _Atomic long next = 0;
    dispatch_group_t g = dispatch_group_create();
    for (int w = 0; w < prog->workers; w++) dispatch_group_async(g, dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{
        for (;;) {
            if (atomic_load(&g_warm_stop) || warm_budget_exceeded()) break;
            WarmLater *wl = warm_later_take(0);
            if (wl) { warm_run_later(wl); continue; }
            long i = atomic_fetch_add(&next, 1);
            if (i >= n) break;
            warm_task(ordered[(NSUInteger)i]);
        }
        for (WarmLater *wl; !warm_budget_exceeded() && (wl = warm_later_take(1)) != nil; ) warm_run_later(wl);
    });
    while (dispatch_group_wait(g, dispatch_time(DISPATCH_TIME_NOW, 50 * (int64_t)NSEC_PER_MSEC))) {
        // the screen shows past 0.5 s, unless the rate so far says the rest takes less than 0.3 s more (no screen that flashes up and goes)
        uint64_t el = bp_now() - prog->t0;
        long done = warm_prog_done(prog);
        double rest = done ? (double)el * (double)(prog->total - done) / (double)done : 1e18;
        if (!prog->shown && el >= 500000000ull && rest >= 3e8) {
            prog->shown = 1;
            MLOG("pipeline prepare: %ld of %ld lines done after %.1f s, the progress screen shows", done, prog->total, el / 1e9);
        }
        if (prog->shown) front_progress("Preparing shaders", done, prog->total);
    }
    atomic_store(&g_warm_defer_on, 0);
    warm_later_reset();
    if (prog->shown) {
        long done = warm_prog_done(prog);
        if (done < prog->total) front_progress("Preparing shaders", done, prog->total);
    }
}
static void warm_prog_end(const warm_prog_t *prog, long cached_lines) {
    if (prog->shown) front_progress(NULL, prog->total, prog->total);
    char again[64] = "";   // only a compacting start captures bases again
    if (g_compact_enabled) snprintf(again, sizeof again, " (%d of them captured again for the compaction)", (int)g_compact_bases);
    long done = warm_prog_done(prog);
    char stopped[64] = "";
    if (atomic_load(&g_warm_budget_stop)) snprintf(stopped, sizeof stopped, " (stopped early at %ld of %ld lines)", done, prog->total);
    char co_info[144] = "";
    if (atomic_load(&g_warm_compile_only)) {
        uint64_t hits = cached_lines ? atomic_load(&g_warm_arch_hits) : atomic_load(&g_warm_arch_hits) - prog->hits0;
        uint64_t comp = cached_lines ? atomic_load(&g_warm_compiled) : atomic_load(&g_warm_compiled) - prog->comp0;
        if (cached_lines)
            snprintf(co_info, sizeof co_info, "; archive compile-only: %llu indexed, %llu compiled (%ld lines from cached keys)",
                     (unsigned long long)hits, (unsigned long long)comp, cached_lines);
        else
            snprintf(co_info, sizeof co_info, "; archive compile-only: %llu indexed, %llu compiled",
                     (unsigned long long)hits, (unsigned long long)comp);
    }
    long log_lines = cached_lines + done;
    uint64_t log_shaders = cached_lines ? g_warm_shaders : g_warm_shaders - prog->shaders0;
    uint64_t log_rps = cached_lines ? g_warm_rps : g_warm_rps - prog->rps0;
    uint64_t log_cps = cached_lines ? g_warm_cps : g_warm_cps - prog->cps0;
    MLOG("pipeline prepare: %ld lines (%llu shaders, %llu render pipelines, %llu compute pipelines) in %.2f s on %d workers before the first frame, progress screen %s%s; "
         "bases %llu compiled, %llu from the archive%s, %llu reused; %llu specializations%s",
         log_lines, (unsigned long long)log_shaders, (unsigned long long)log_rps, (unsigned long long)log_cps, (bp_now() - prog->t0) / 1e9, prog->workers, prog->shown ? "shown" : "not shown", stopped,
         (unsigned long long)(g_pb_built - prog->built0), (unsigned long long)(g_pb_archived - prog->arch0), again, (unsigned long long)(g_pb_reused - prog->reused0), (unsigned long long)(g_pb_spec - prog->spec0), co_info);
}
void warm_prepare(NSArray<WarmTask *> *tasks, long lines) {
    warm_prog_t prog;
    warm_prog_begin(&prog, lines);
    arch_batch_begin();
    warm_prepare_run(tasks, &prog);
    arch_batch_end();
    warm_prog_end(&prog, 0);
}
// Opens newly written archive files into g_arch_ix / g_arch4 / g_arch4p before frame 0, so the session that just ran prepare_prebuild() or compile-only warm_prepare()
// finds those pipelines without waiting for a restart (and without duplicating them). Called synchronously before frame 0 (no draw or worker runs concurrently, keeping
// arch_lookup lock-free), while honoring arch_admit's address-space reserve. Newly adopted files stay out of g_arch_use so arch_sweep does not retire them before play has queried them.
void arch_adopt_files(int prebuilt_only) {
    if (!g_arch_dir || !g_comp4 || g_pre_tool) return;
    NSArray<NSString *> *all = [NSFileManager.defaultManager contentsOfDirectoryAtPath:g_arch_dir error:nil];
    NSMutableArray<NSString *> *names = [NSMutableArray array];
    for (NSString *n in all) {
        if (![n hasSuffix:@".mtl4a"]) continue;
        if (prebuilt_only && ![n hasPrefix:@"p"]) continue;
        NSString *p = [g_arch_dir stringByAppendingPathComponent:n];
        if ([g_arch_opened containsObject:p]) continue;
        [names addObject:n];
    }
    if (!names.count) return;
    // Oldest first so a newer file's key wins in g_arch_ix, matching pso4_init's newest-first precedence
    [names sortUsingComparator:^NSComparisonResult(NSString *x, NSString *y) {
        int a = [x substringFromIndex:[x hasPrefix:@"p"]].intValue, b = [y substringFromIndex:[y hasPrefix:@"p"]].intValue;
        return a < b ? NSOrderedAscending : a > b ? NSOrderedDescending : NSOrderedSame;
    }];
    uint64_t bytes = 0, pg = (uint64_t)getpagesize(); unsigned files = 0;
    for (NSString *n in names) {
        arch_reads rd = {0};
        uint64_t sz = arch_file_size([g_arch_dir stringByAppendingPathComponent:n], &rd);
        if (!sz || rd.os_bad) continue;
        if (sz > UINT64_MAX - (pg - 1)) return;
        sz = (sz + pg - 1) / pg * pg;
        if (sz > UINT64_MAX - bytes) return;
        bytes += sz; files++;
    }
    if (!files) return;
    uint64_t free_va = 0, largest = 0;
    const uint64_t reserve = 2ull << 30;
    int have_vm = arch_vm_room(&free_va, &largest);
    if (!have_vm || bytes > largest || reserve > largest - bytes) {
        if (!have_vm) MLOG("pipeline archive %s: %u newly %s files (%.1f MiB) not opened in this run (address-space bounds unavailable): taken at the next start",
                           g_arch_dir.UTF8String, files, prebuilt_only ? "prebuilt" : "compiled", bytes / 1048576.0);
        else MLOG("pipeline archive %s: %u newly %s files (%.1f MiB) not opened in this run (largest address-space gap %.1f MiB, runtime reserve %.1f MiB): taken at the next start",
                  g_arch_dir.UTF8String, files, prebuilt_only ? "prebuilt" : "compiled", bytes / 1048576.0, largest / 1048576.0, reserve / 1048576.0);
        return;
    }
    uint64_t t0 = bp_now();
    NSUInteger nn = names.count;
    NSMutableArray *opened = [NSMutableArray arrayWithCapacity:nn], *ixs = [NSMutableArray arrayWithCapacity:nn], *why = [NSMutableArray arrayWithCapacity:nn];
    for (NSUInteger i = 0; i < nn; i++) { [opened addObject:NSNull.null]; [ixs addObject:NSNull.null]; [why addObject:NSNull.null]; }
    arch_map_install();
    dispatch_apply(nn, dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^(size_t i) { @autoreleasepool {
        NSString *p = [g_arch_dir stringByAppendingPathComponent:names[i]]; NSError *ae = nil; int complete = 0;
        id<MTL4Archive> a = arch_open(p, &ae);
        NSData *keys = a ? arch_keys_read(arch_keys_path(p), &complete) : nil;
        @synchronized (opened) {
            if (a) opened[i] = a;
            if (keys) ixs[i] = @[keys, @(complete)];
            if (ae) why[i] = ae.localizedDescription ?: @"";
        }
    } });
    NSMutableArray<id<MTL4Archive>> *ixf = [NSMutableArray arrayWithArray:g_arch_ixf ?: @[]];
    NSMutableArray<id<MTL4Archive>> *arch = [NSMutableArray arrayWithArray:g_arch4 ?: @[]];
    NSMutableArray<id<MTL4Archive>> *archp = [NSMutableArray arrayWithArray:g_arch4p ?: @[]];
    int nopen = 0, nidx = 0; unsigned long nkeys = 0; unsigned long long open_bytes = 0;
    if (!g_arch_opened) g_arch_opened = [NSMutableSet set];
    for (NSUInteger i = 0; i < nn; i++) {
        NSString *n = names[i], *p = [g_arch_dir stringByAppendingPathComponent:n];
        int pf = [n hasPrefix:@"p"];
        if (opened[i] == NSNull.null) {
            MLOG("[RED] pipeline archive: newly %s file %s not usable (%s)", prebuilt_only ? "prebuilt" : "compiled", p.UTF8String, why[i] != NSNull.null ? [why[i] UTF8String] : "not a pipeline archive");
            continue;
        }
        id<MTL4Archive> a = opened[i]; NSArray *ix = ixs[i] != NSNull.null ? ixs[i] : nil;
        [g_arch_opened addObject:p];
        uint64_t fsz = [[NSFileManager.defaultManager attributesOfItemAtPath:p error:nil] fileSize];
        open_bytes += fsz;
        nopen++; nidx += ix != nil;
        if (!ix) { [pf ? archp : arch insertObject:a atIndex:0]; continue; }
        arch_compat_attach(a, n, fsz, 1);
        NSData *keys = ix[0]; const uint64_t *kv = keys.bytes; NSUInteger nk = keys.length / sizeof(uint64_t);
        for (NSUInteger j = 0; j < nk; j++) if (!nvn_hm_put(&g_arch_ix, &kv[j], (__bridge void *)a)) nkeys++;
        if ([ix[1] intValue]) [ixf addObject:a]; else [pf ? archp : arch insertObject:a atIndex:0];
    }
    if (!nopen) return;
    arch_compat_save();
    g_arch_ixf = ixf; g_arch4 = arch; g_arch4p = archp;
    os_unfair_lock_lock(&g_pbase_lock);
    nvn_hm_clear(&g_pbase_miss, hm_rel);
    os_unfair_lock_unlock(&g_pbase_lock);
    MLOG("pipeline archive %s: %d newly %s files (%d with an index of %lu pipelines), %.1f MB, opened in %.1f ms",
         g_arch_dir.UTF8String, nopen, prebuilt_only ? "prebuilt" : "compiled", nidx, nkeys, open_bytes / 1048576.0, (bp_now() - t0) / 1e6);
}
void arch_adopt_prebuilt(void) { arch_adopt_files(1); }
// The prebuild in the prepare step: the bases of every shader pair are made before the game's first frame, behind the progress screen ("Preparing pipelines"), once per chain
// version, depth mode and pair list (prebuilt.tsv), so a running game never compiles them meanwhile. Built in the background while playing, they took an iPhone 17 Pro Max's GPU
// from about 13 to 15-18 ms a frame in Breath of the Wild (the compiler's load on the shared power budget); a first start waits for them instead. It waits until every pair is
// handed to a worker, then briefly for the last compiles and final archive flush so arch_adopt_prebuilt can open the newly written p*.mtl4a files before frame 0; a compile that
// does not return (a base Apple's compiler cannot build, GitHub issue #294) still never holds the game's start past g_pre_tail_ms
void prepare_prebuild(void) {
    const char *e = getenv("DM_PSO_PREBUILD");
    if ((e && !strcmp(e, "0")) || !hybrid_on()) { prebuild_skip_sweep(); return; }
    arch_batch_begin();
    int n = pso_prebuild(prepare_workers(), 0, QOS_CLASS_USER_INITIATED);
    if (n <= 0) { arch_batch_end(); return; }
    uint64_t t0 = bp_now(); int shown = 0;
    // every pair handed out and none put back (pre_pair): a pair whose shader function was under way waits in g_pre_later, and counts as not yet built
    for (;;) {
        pthread_mutex_lock(&g_fn_mu); int later = g_pre_later_n; pthread_mutex_unlock(&g_fn_mu);
        if (!atomic_load(&g_pre_running) || atomic_load(&g_warm_stop) || (atomic_load(&g_pre_next) >= n && !later)) break;
        usleep(50000);
        if (!shown && bp_now() - t0 >= 500000000ull) shown = 1;
        if (shown) front_progress("Preparing pipelines", g_pre_done, n);
    }
    // Wait briefly for the last in-flight compiles so the final flush period can be opened before frame 0; once every worker has returned (g_pre_flushing), wait for the flush
    uint64_t tail0 = bp_now();
    while (atomic_load(&g_pre_running) && !atomic_load(&g_warm_stop)) {
        if (!atomic_load(&g_pre_flushing) && bp_now() - tail0 >= (uint64_t)g_pre_tail_ms * NSEC_PER_MSEC) break;
        usleep(50000);
        if (!shown && bp_now() - t0 >= 500000000ull) shown = 1;
        if (shown) front_progress("Preparing pipelines", g_pre_done, n);
    }
    arch_batch_end();
    int left = atomic_load(&g_pre_running) ? n - (int)g_pre_done : 0;   // a worker's last compile can still be under way
    if (left > 0) MLOG("pipeline prepare: every shader pair handed out after %.1f s; %d compiles still under way finish in the background", (bp_now() - t0) / 1e9, left);
    if (!atomic_load(&g_pre_running) && !atomic_load(&g_warm_stop)) arch_adopt_prebuilt();
    if (shown) front_progress(NULL, n, n);
}
// ---- The prebuild tool: what a first start would build, made with no game ----
// The prewarm lists a start reads: DM_PSO_MANIFEST=<file> alone, else the profile's pso_manifest.tsv.gz / pso_manifest.tsv (beside the shader map), any downloaded pso_manifest.tsv.gz
// beside DM_SAVE's parent, and this device's pso_user.tsv; none for DM_PSO_MANIFEST=off (env: its value, read before the prebuild tool turns it off). warm_start and the prebuild tool
NSArray<NSString *> *warm_paths(const char *e) {
    if (e && !strcmp(e, "off")) return nil;
    if (e && *e) return @[@(e)];
    NSString *seed = pso_manifest_seed_path(), *dl = pso_manifest_downloaded_path();
    NSMutableArray<NSString *> *all = [NSMutableArray array];
    // A profile without a bundled seed list still warms what this device downloaded or recorded: returning here left pso_user.tsv growing at every start and never read, and the
    // pipeline archive never compacted (Donkey Kong Bananza: 2,132 lines unread, 88 archive files opened in 7 s)
    int has_seed = seed && [NSFileManager.defaultManager fileExistsAtPath:seed];
    int has_dl = dl && (!seed || ![dl isEqualToString:seed]) && [NSFileManager.defaultManager fileExistsAtPath:dl];
    NSString *user = pso_user_path();
    int has_user = user && [NSFileManager.defaultManager fileExistsAtPath:user];
    // For live launches (!g_pre_tool), prioritize this device's pso_user.tsv before whole-game community manifests so
    // the player's active areas warm first if either the memory guard or DM_PSO_WARM_MAX stops prewarm early.
    int user_first = !g_pre_tool;
    if (user_first && has_user) [all addObject:user];
    if (has_seed) [all addObject:seed];
    if (has_dl) [all addObject:dl];
    if (!has_seed && !has_dl) MLOG("pipeline prewarm: no bundled seed list: %s", seed ? seed.UTF8String : "(no shader map)");
    if (!user_first && has_user) [all addObject:user];
    if (!has_user) MLOG("pipeline prewarm: this device's user list %s%s", user ? "does not exist yet: " : "has no path (neither DM_PSO_USER nor DM_SAVE is set)", user ? user.UTF8String : "");
    return all.count ? all : nil;
}
// The prewarm lists' pipelines, captured into the archive and nothing kept: the lines a prepare step builds before the first frame (warm_parse, warm_task: the same decode, the same
// libraries, the same descriptor pso_desc makes from a row's pso_skey and the shader's reflection, which only this code knows), as the R rows' bases, the C rows' compute pipelines
// and the M rows' mesh pipelines. No specialization (pso_build: none is archived). Returns the lines
static long pre_warm_lists(NSArray<NSString *> *paths, int threads) {
    warm_load_begin(); long lines = 0; NSArray<WarmTask *> *tasks = warm_order(warm_parse(paths, &lines));
    MLOG("pipeline prebuild: %ld prewarm lines of %s in %lu tasks, %d workers", lines, [paths componentsJoinedByString:@" and "].UTF8String, (unsigned long)tasks.count, threads);
    uint64_t t0 = bp_now(), built0 = g_pb_built, arch0 = g_pb_archived; __block _Atomic long next = 0; long n = (long)tasks.count;
    warm_later_reset();
    atomic_store(&g_warm_defer_on, 1);
    dispatch_group_t g = dispatch_group_create();
    for (int w = 0; w < threads; w++) dispatch_group_async(g, dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{
        for (;;) {
            if (atomic_load(&g_warm_stop)) break;
            WarmLater *wl = warm_later_take(0);
            if (wl) { warm_run_later(wl); continue; }
            long i = atomic_fetch_add(&next, 1);
            if (i >= n) break;
            warm_task(tasks[(NSUInteger)i]);
        }
        for (WarmLater *wl; (wl = warm_later_take(1)) != nil; ) warm_run_later(wl);
    });
    while (dispatch_group_wait(g, dispatch_time(DISPATCH_TIME_NOW, 10 * (int64_t)NSEC_PER_SEC))) {
        MLOG("pipeline prebuild: %ld of %ld prewarm lines, %llu bases compiled, %llu already archived, %d failed, %.0f s", (long)g_warm_done, lines, (unsigned long long)(g_pb_built - built0),
             (unsigned long long)((g_pb_archived - arch0) + atomic_load(&g_warm_arch_hits)), (int)atomic_load(&g_pre_warm_failed), (bp_now() - t0) / 1e9);
    }
    atomic_store(&g_warm_defer_on, 0);
    warm_later_reset();
    arch_flush_wait();   // with the C and M rows' captures, which the harvest queue makes after g: nothing is left for mtl_arch_save at exit
    g_warm_dict = nil; g_warm_loads = nil;
    os_unfair_lock_lock(&g_warm_seen_lock); nvn_hm_clear(&g_warm_seen, NULL); os_unfair_lock_unlock(&g_warm_seen_lock);
    if (g_warm_rps + g_warm_cps + g_warm_mps) { atomic_store(&g_sweep_warm, 1); arch_sweep(); }
    MLOG("pipeline prebuild: the prewarm lists' %ld lines in %.1f s: %llu render pipelines (bases %llu compiled, %llu already archived), %llu compute, %llu mesh, %d failed",
         lines, (bp_now() - t0) / 1e9, (unsigned long long)g_warm_rps, (unsigned long long)(g_pb_built - built0), (unsigned long long)((g_pb_archived - arch0) + atomic_load(&g_warm_arch_hits)),
         (unsigned long long)g_warm_cps, (unsigned long long)g_warm_mps, (int)atomic_load(&g_pre_warm_failed));
    return lines;
}
// The bundle form's output (DM_PSO_PREBUILD_OUT): recovers any interrupted captures in fresh periods first, then copies every valid file the work folder (DM_PSO_ARCHIVE) holds
// into the output folder as <GPU>-prewarm-<NN>.mtl4a, with its index (<GPU>-prewarm-<NN>.keys) and its period's pipelines script (prewarm-<NN>.mtl4-json), and prewarm.tsv,
// and compares the published key set against the requested captures (excluding permanently rejected pipelines). Returns 1, or 2 when the output is incomplete
int pre_bundle_out(NSString *out, long lines) {
    if (arch_pkg_on()) (void)arch_pkg_recover();
    NSFileManager *fm = NSFileManager.defaultManager; NSString *pre = prewarm_prefix(g_dev.architecture.name);
    NSArray<NSString *> *staged = [[[fm contentsOfDirectoryAtPath:g_arch_dir error:nil] filteredArrayUsingPredicate:[NSPredicate predicateWithFormat:@"self ENDSWITH '.mtl4a'"]] sortedArrayUsingSelector:@selector(compare:)];
    [fm createDirectoryAtPath:out withIntermediateDirectories:YES attributes:nil error:nil];
    for (NSString *old in [fm contentsOfDirectoryAtPath:out error:nil]) if ([old hasPrefix:pre] || [old hasPrefix:@"prewarm-"] || [old isEqualToString:@"prewarm.tsv"]) [fm removeItemAtPath:[out stringByAppendingPathComponent:old] error:nil];
    int k = 0, bad = 0; unsigned long long bytes = 0;
    NSMutableSet<NSNumber *> *pub_keys = [NSMutableSet set];
    BOOL (^put)(NSString *, NSString *) = ^BOOL(NSString *src, NSString *dst) { return [fm linkItemAtPath:src toPath:dst error:nil] || [fm copyItemAtPath:src toPath:dst error:nil]; };   // a hard link, else a copy
    for (NSString *name in staged) {
        NSString *src = [g_arch_dir stringByAppendingPathComponent:name];
        if (!arch_file_ok(src)) { bad++; MLOG("[RED] pipeline prebuild: %s is not a pipeline archive, left out", src.UTF8String); continue; }
        NSString *dst = [out stringByAppendingPathComponent:[NSString stringWithFormat:@"%@%02d.mtl4a", pre, k]];
        if (!put(src, dst)) { bad++; MLOG("[RED] pipeline prebuild: cannot put %s in %s", name.UTF8String, out.UTF8String); continue; }
        NSString *ksrc = arch_keys_path(src), *kdst = arch_keys_path(dst);   // its index goes with it (the host reads it at the open)
        if ([fm fileExistsAtPath:ksrc]) {
            if (!put(ksrc, kdst)) MLOG("[RED] pipeline prebuild: cannot put the index of %s in %s", name.UTF8String, out.UTF8String);
            else {
                int complete = 0; NSData *kd = arch_keys_read(kdst, &complete);
                const uint64_t *kv = kd.bytes; NSUInteger nk = kd.length / sizeof(uint64_t);
                for (NSUInteger i = 0; i < nk; i++) [pub_keys addObject:@(kv[i])];
            }
        }
        NSString *js = [src.stringByDeletingPathExtension stringByAppendingPathExtension:@"mtl4-json"];   // the same pipelines for the other GPUs (build_ipa_from_nsp.py, metal-tt)
        if (js && [fm fileExistsAtPath:js]) put(js, [out stringByAppendingPathComponent:[NSString stringWithFormat:@"prewarm-%02d.mtl4-json", k]]);
        bytes += [[fm attributesOfItemAtPath:dst error:nil] fileSize]; k++;
    }
    int requested = 0, published = 0, recovered = 0, rejected = 0, missing_lost = atomic_load(&g_pkg_unkeyed_lost), missing_died = 0;
    NSMutableArray<NSNumber *> *missing_keys = [NSMutableArray array];
    os_unfair_lock_lock(&g_pkg_lock);
    for (ArchPkgItem *it in g_pkg_items.allValues) {
        requested++;
        if ([pub_keys containsObject:@(it->key)]) { published++; if (it->retries > 0) recovered++; }
        else if (it->state == ARCH_PKG_REJECTED) rejected++;
        else {
            if (it->state == ARCH_PKG_LOST_UNCONFIRMED) missing_died++; else missing_lost++;
            [missing_keys addObject:@(it->key)];
        }
    }
    os_unfair_lock_unlock(&g_pkg_lock);
    g_pkg_last_requested = requested; g_pkg_last_published = published; g_pkg_last_recovered = recovered;
    g_pkg_last_missing_lost = missing_lost; g_pkg_last_missing_died = missing_died; g_pkg_last_rejected = rejected;
    int missing = missing_lost + missing_died;
    if (recovered) MLOG("pipeline prebuild: recovered %d interrupted pipeline captures in fresh periods (%d recovery rounds)", recovered, g_pkg_last_rounds);
    if (rejected) MLOG("pipeline prebuild: %d pipelines permanently rejected by Metal (not retried, distinct from compiler-service loss)", rejected);
    if (missing) {
        [missing_keys sortUsingSelector:@selector(compare:)];
        NSMutableArray<NSString *> *sample = [NSMutableArray array];
        for (NSUInteger i = 0; i < MIN(missing_keys.count, (NSUInteger)8); i++) [sample addObject:[NSString stringWithFormat:@"%016llx", (unsigned long long)missing_keys[i].unsignedLongLongValue]];
        MLOG("[RED] pipeline prebuild: %d requested pipeline keys still missing from %s after up to %d retries (%d lost from interrupted periods, %d repeated compiler-service failures%s%s)",
             missing, out.UTF8String, g_arch_pkg_max_retries, missing_lost, missing_died, sample.count ? "; keys: " : "", sample.count ? [sample componentsJoinedByString:@", "].UTF8String : "");
    }
    NSString *stamp = [NSString stringWithFormat:@"chain\t%s\ndepth\t%s\nlines\t%ld\nfiles\t%d\n%@", DMSH_CHAIN, atomic_load(&g_depth_zero) ? "near=0" : "near=-w", lines, k, arch_os_build()];
    if (k) [stamp writeToFile:[out stringByAppendingPathComponent:@"prewarm.tsv"] atomically:YES encoding:NSUTF8StringEncoding error:nil];
    MLOG("pipeline prebuild: %d files (%.1f MB) for the app to bundle in %s", k, bytes / 1048576.0, out.UTF8String);
    int ok = !bad && !atomic_load(&g_arch_cap_off) && !missing;
    if (!ok) MLOG("[RED] pipeline prebuild: the files for the app are incomplete (%d not usable, %d missing keys, capturing %s)", bad, missing, atomic_load(&g_arch_cap_off) ? "stopped" : "went on");
    return ok ? 1 : 2;
}
// ---- Direct descriptor export (DM_PSO_PREBUILD=export): emits metal4-pipelines-script(5) JSON descriptors and arch_key values without invoking MTL4Compiler ----
static NSString *mtl4_vfmt_str(MTLVertexFormat f) {
    switch (f) {
        case MTLVertexFormatInvalid: return @"Invalid";
        case MTLVertexFormatUChar: return @"UChar"; case MTLVertexFormatUChar2: return @"UChar2"; case MTLVertexFormatUChar3: return @"UChar3"; case MTLVertexFormatUChar4: return @"UChar4";
        case MTLVertexFormatChar: return @"Char"; case MTLVertexFormatChar2: return @"Char2"; case MTLVertexFormatChar3: return @"Char3"; case MTLVertexFormatChar4: return @"Char4";
        case MTLVertexFormatUCharNormalized: return @"UCharNormalized"; case MTLVertexFormatUChar2Normalized: return @"UChar2Normalized"; case MTLVertexFormatUChar3Normalized: return @"UChar3Normalized"; case MTLVertexFormatUChar4Normalized: return @"UChar4Normalized";
        case MTLVertexFormatCharNormalized: return @"CharNormalized"; case MTLVertexFormatChar2Normalized: return @"Char2Normalized"; case MTLVertexFormatChar3Normalized: return @"Char3Normalized"; case MTLVertexFormatChar4Normalized: return @"Char4Normalized";
        case MTLVertexFormatUShort: return @"UShort"; case MTLVertexFormatUShort2: return @"UShort2"; case MTLVertexFormatUShort3: return @"UShort3"; case MTLVertexFormatUShort4: return @"UShort4";
        case MTLVertexFormatShort: return @"Short"; case MTLVertexFormatShort2: return @"Short2"; case MTLVertexFormatShort3: return @"Short3"; case MTLVertexFormatShort4: return @"Short4";
        case MTLVertexFormatUShortNormalized: return @"UShortNormalized"; case MTLVertexFormatUShort2Normalized: return @"UShort2Normalized"; case MTLVertexFormatUShort3Normalized: return @"UShort3Normalized"; case MTLVertexFormatUShort4Normalized: return @"UShort4Normalized";
        case MTLVertexFormatShortNormalized: return @"ShortNormalized"; case MTLVertexFormatShort2Normalized: return @"Short2Normalized"; case MTLVertexFormatShort3Normalized: return @"Short3Normalized"; case MTLVertexFormatShort4Normalized: return @"Short4Normalized";
        case MTLVertexFormatHalf: return @"Half"; case MTLVertexFormatHalf2: return @"Half2"; case MTLVertexFormatHalf3: return @"Half3"; case MTLVertexFormatHalf4: return @"Half4";
        case MTLVertexFormatFloat: return @"Float"; case MTLVertexFormatFloat2: return @"Float2"; case MTLVertexFormatFloat3: return @"Float3"; case MTLVertexFormatFloat4: return @"Float4";
        case MTLVertexFormatInt: return @"Int"; case MTLVertexFormatInt2: return @"Int2"; case MTLVertexFormatInt3: return @"Int3"; case MTLVertexFormatInt4: return @"Int4";
        case MTLVertexFormatUInt: return @"UInt"; case MTLVertexFormatUInt2: return @"UInt2"; case MTLVertexFormatUInt3: return @"UInt3"; case MTLVertexFormatUInt4: return @"UInt4";
        case MTLVertexFormatInt1010102Normalized: return @"Int1010102Normalized"; case MTLVertexFormatUInt1010102Normalized: return @"UInt1010102Normalized";
        case MTLVertexFormatUChar4Normalized_BGRA: return @"UChar4Normalized_BGRA"; case MTLVertexFormatFloatRG11B10: return @"FloatRG11B10";
        default: return nil;
    }
}
static NSString *mtl4_step_str(MTLVertexStepFunction s) {
    switch (s) {
        case MTLVertexStepFunctionConstant: return @"Constant"; case MTLVertexStepFunctionPerVertex: return @"PerVertex";
        case MTLVertexStepFunctionPerInstance: return @"PerInstance"; case MTLVertexStepFunctionPerPatch: return @"PerPatch";
        case MTLVertexStepFunctionPerPatchControlPoint: return @"PerPatchControlPoint"; default: return nil;
    }
}
static NSString *mtl4_topo_str(MTLPrimitiveTopologyClass t) {
    switch (t) {
        case MTLPrimitiveTopologyClassUnspecified: return @"Unspecified"; case MTLPrimitiveTopologyClassPoint: return @"Point";
        case MTLPrimitiveTopologyClassLine: return @"Line"; case MTLPrimitiveTopologyClassTriangle: return @"Triangle"; default: return nil;
    }
}
static NSString *mtl4_pfmt_str(MTLPixelFormat f) {
    switch (f) {
        case MTLPixelFormatInvalid: return @"Invalid"; case MTLPixelFormatUnspecialized: return @"Unspecialized";
        case MTLPixelFormatA8Unorm: return @"A8Unorm";
        case MTLPixelFormatR8Unorm: return @"R8Unorm"; case MTLPixelFormatR8Unorm_sRGB: return @"R8Unorm_sRGB"; case MTLPixelFormatR8Snorm: return @"R8Snorm"; case MTLPixelFormatR8Uint: return @"R8Uint"; case MTLPixelFormatR8Sint: return @"R8Sint";
        case MTLPixelFormatR16Unorm: return @"R16Unorm"; case MTLPixelFormatR16Snorm: return @"R16Snorm"; case MTLPixelFormatR16Uint: return @"R16Uint"; case MTLPixelFormatR16Sint: return @"R16Sint"; case MTLPixelFormatR16Float: return @"R16Float";
        case MTLPixelFormatRG8Unorm: return @"RG8Unorm"; case MTLPixelFormatRG8Unorm_sRGB: return @"RG8Unorm_sRGB"; case MTLPixelFormatRG8Snorm: return @"RG8Snorm"; case MTLPixelFormatRG8Uint: return @"RG8Uint"; case MTLPixelFormatRG8Sint: return @"RG8Sint";
        case MTLPixelFormatB5G6R5Unorm: return @"B5G6R5Unorm"; case MTLPixelFormatA1BGR5Unorm: return @"A1BGR5Unorm"; case MTLPixelFormatABGR4Unorm: return @"ABGR4Unorm"; case MTLPixelFormatBGR5A1Unorm: return @"BGR5A1Unorm";
        case MTLPixelFormatR32Uint: return @"R32Uint"; case MTLPixelFormatR32Sint: return @"R32Sint"; case MTLPixelFormatR32Float: return @"R32Float";
        case MTLPixelFormatRG16Unorm: return @"RG16Unorm"; case MTLPixelFormatRG16Snorm: return @"RG16Snorm"; case MTLPixelFormatRG16Uint: return @"RG16Uint"; case MTLPixelFormatRG16Sint: return @"RG16Sint"; case MTLPixelFormatRG16Float: return @"RG16Float";
        case MTLPixelFormatRGBA8Unorm: return @"RGBA8Unorm"; case MTLPixelFormatRGBA8Unorm_sRGB: return @"RGBA8Unorm_sRGB"; case MTLPixelFormatRGBA8Snorm: return @"RGBA8Snorm"; case MTLPixelFormatRGBA8Uint: return @"RGBA8Uint"; case MTLPixelFormatRGBA8Sint: return @"RGBA8Sint";
        case MTLPixelFormatBGRA8Unorm: return @"BGRA8Unorm"; case MTLPixelFormatBGRA8Unorm_sRGB: return @"BGRA8Unorm_sRGB";
        case MTLPixelFormatRGB10A2Unorm: return @"RGB10A2Unorm"; case MTLPixelFormatRGB10A2Uint: return @"RGB10A2Uint"; case MTLPixelFormatRG11B10Float: return @"RG11B10Float"; case MTLPixelFormatRGB9E5Float: return @"RGB9E5Float"; case MTLPixelFormatBGR10A2Unorm: return @"BGR10A2Unorm";
        case MTLPixelFormatRG32Uint: return @"RG32Uint"; case MTLPixelFormatRG32Sint: return @"RG32Sint"; case MTLPixelFormatRG32Float: return @"RG32Float";
        case MTLPixelFormatRGBA16Unorm: return @"RGBA16Unorm"; case MTLPixelFormatRGBA16Snorm: return @"RGBA16Snorm"; case MTLPixelFormatRGBA16Uint: return @"RGBA16Uint"; case MTLPixelFormatRGBA16Sint: return @"RGBA16Sint"; case MTLPixelFormatRGBA16Float: return @"RGBA16Float";
        case MTLPixelFormatRGBA32Uint: return @"RGBA32Uint"; case MTLPixelFormatRGBA32Sint: return @"RGBA32Sint"; case MTLPixelFormatRGBA32Float: return @"RGBA32Float";
        case MTLPixelFormatBGRA10_XR: return @"BGRA10_XR"; case MTLPixelFormatBGRA10_XR_sRGB: return @"BGRA10_XR_sRGB"; case MTLPixelFormatBGR10_XR: return @"BGR10_XR"; case MTLPixelFormatBGR10_XR_sRGB: return @"BGR10_XR_sRGB";
        default: return nil;
    }
}
static NSString *mtl4_bfac_str(MTLBlendFactor f) {
    switch (f) {
        case MTLBlendFactorZero: return @"Zero"; case MTLBlendFactorOne: return @"One";
        case MTLBlendFactorSourceColor: return @"SourceColor"; case MTLBlendFactorOneMinusSourceColor: return @"OneMinusSourceColor";
        case MTLBlendFactorSourceAlpha: return @"SourceAlpha"; case MTLBlendFactorOneMinusSourceAlpha: return @"OneMinusSourceAlpha";
        case MTLBlendFactorDestinationColor: return @"DestinationColor"; case MTLBlendFactorOneMinusDestinationColor: return @"OneMinusDestinationColor";
        case MTLBlendFactorDestinationAlpha: return @"DestinationAlpha"; case MTLBlendFactorOneMinusDestinationAlpha: return @"OneMinusDestinationAlpha";
        case MTLBlendFactorSourceAlphaSaturated: return @"SourceAlphaSaturated";
        case MTLBlendFactorBlendColor: return @"BlendColor"; case MTLBlendFactorOneMinusBlendColor: return @"OneMinusBlendColor";
        case MTLBlendFactorBlendAlpha: return @"BlendAlpha"; case MTLBlendFactorOneMinusBlendAlpha: return @"OneMinusBlendAlpha";
        case MTLBlendFactorSource1Color: return @"Source1Color"; case MTLBlendFactorOneMinusSource1Color: return @"OneMinusSource1Color";
        case MTLBlendFactorSource1Alpha: return @"Source1Alpha"; case MTLBlendFactorOneMinusSource1Alpha: return @"OneMinusSource1Alpha";
        case MTLBlendFactorUnspecialized: return @"Unspecialized"; default: return nil;
    }
}
static NSString *mtl4_bop_str(MTLBlendOperation o) {
    switch (o) {
        case MTLBlendOperationAdd: return @"Add"; case MTLBlendOperationSubtract: return @"Subtract"; case MTLBlendOperationReverseSubtract: return @"ReverseSubtract";
        case MTLBlendOperationMin: return @"Min"; case MTLBlendOperationMax: return @"Max"; case MTLBlendOperationUnspecialized: return @"Unspecialized"; default: return nil;
    }
}
static NSString *mtl4_wmask_str(MTLColorWriteMask m) {
    if (m == MTLColorWriteMaskUnspecialized) return @"Unspecialized";
    if (m == MTLColorWriteMaskNone) return @"None";
    if (m == MTLColorWriteMaskAll) return @"All";
    NSMutableArray<NSString *> *parts = [NSMutableArray arrayWithCapacity:4];
    if (m & MTLColorWriteMaskRed) [parts addObject:@"Red"];
    if (m & MTLColorWriteMaskGreen) [parts addObject:@"Green"];
    if (m & MTLColorWriteMaskBlue) [parts addObject:@"Blue"];
    if (m & MTLColorWriteMaskAlpha) [parts addObject:@"Alpha"];
    return parts.count ? [parts componentsJoinedByString:@" "] : @"None";
}
@implementation Mtl4Export @end
static NSString *mtl4_export_fn(Mtl4Export *ex, MTL4FunctionDescriptor *fd) {
    if (!fd) return nil;
    if ([fd isKindOfClass:MTL4LibraryFunctionDescriptor.class]) {
        MTL4LibraryFunctionDescriptor *ld = (MTL4LibraryFunctionDescriptor *)fd;
        NSString *sha = ld.library ? objc_getAssociatedObject(ld.library, &g_lib_sha256) : nil;
        if (!sha || !ld.name.length) return nil;
        if (!ex->libs_map[sha]) {
            NSString *file = objc_getAssociatedObject(ld.library, &g_lib_file);
            NSDictionary *entry = @{@"label": sha, @"path": file ?: [@"_Path_not_available_for_lib_from_data_with_UUID_" stringByAppendingString:sha]};
            ex->libs_map[sha] = entry; [ex->libs_arr addObject:entry];
        }
        NSString *label = [NSString stringWithFormat:@"%@.%@", sha, ld.name];
        if (!ex->lfns_map[label]) {
            NSDictionary *entry = @{@"label": label, @"library": sha, @"name": ld.name};
            ex->lfns_map[label] = entry; [ex->lfns_arr addObject:entry];
        }
        return [@"fnd:" stringByAppendingString:label];
    }
    if ([fd isKindOfClass:MTL4SpecializedFunctionDescriptor.class]) {
        MTL4SpecializedFunctionDescriptor *sd = (MTL4SpecializedFunctionDescriptor *)fd;
        NSString *base_ref = mtl4_export_fn(ex, sd.functionDescriptor);
        if (!base_ref) return nil;
        NSDictionary<NSNumber *, NSArray *> *fc = fc_lookup(sd.constantValues);
        if (!fc) return nil;
        NSArray<NSNumber *> *idxs = [fc.allKeys sortedArrayUsingSelector:@selector(compare:)];
        NSMutableArray<NSDictionary *> *cvals = [NSMutableArray arrayWithCapacity:idxs.count];
        for (NSNumber *idx in idxs) {
            NSArray *tv = fc[idx];
            [cvals addObject:@{@"id_type": @"FunctionConstantIndex", @"id": @{@"data": idx}, @"value_type": tv[0], @"value": @{@"data": tv[1]}}];
        }
        NSMutableDictionary *spec = [NSMutableDictionary dictionaryWithObjectsAndKeys:base_ref, @"function_descriptor", cvals, @"constant_values", nil];
        if (sd.specializedName.length) spec[@"specialized_name"] = sd.specializedName;
        NSData *canon = [NSJSONSerialization dataWithJSONObject:spec options:NSJSONWritingSortedKeys error:nil];
        if (!canon) return nil;
        NSString *label = [@"S" stringByAppendingString:lib_digest(canon.bytes, canon.length)];
        if (!ex->sfns_map[label]) {
            spec[@"label"] = label;
            ex->sfns_map[label] = spec; [ex->sfns_arr addObject:spec];
        }
        return [@"fnd:" stringByAppendingString:label];
    }
    return nil;
}
NSArray<NSDictionary *> *mtl4_export_colors(MTL4RenderPipelineColorAttachmentDescriptorArray *ca, int *ok) {
    int max_i = -1;
    for (int i = 0; i < 8; i++) if (ca[(NSUInteger)i].pixelFormat != MTLPixelFormatInvalid) max_i = i;
    if (max_i < 0) return nil;
    NSMutableArray<NSDictionary *> *arr = [NSMutableArray arrayWithCapacity:(NSUInteger)(max_i + 1)];
    for (int i = 0; i <= max_i; i++) {
        MTL4RenderPipelineColorAttachmentDescriptor *a = ca[(NSUInteger)i];
        if (a.pixelFormat == MTLPixelFormatInvalid) { [arr addObject:@{}]; continue; }
        if (a.pixelFormat == MTLPixelFormatUnspecialized) {
            [arr addObject:@{@"pixel_format": @"Unspecialized", @"write_mask": @"Unspecialized", @"blending_state": @"Unspecialized",
                             @"alpha_blend_operation": @"Unspecialized", @"rgb_blend_operation": @"Unspecialized",
                             @"destination_alpha_blend_factor": @"Unspecialized", @"destination_rgb_blend_factor": @"Unspecialized",
                             @"source_alpha_blend_factor": @"Unspecialized", @"source_rgb_blend_factor": @"Unspecialized"}];
            continue;
        }
        NSString *pf = mtl4_pfmt_str(a.pixelFormat);
        if (!pf) { *ok = 0; return nil; }
        NSMutableDictionary *c = [NSMutableDictionary dictionaryWithObjectsAndKeys:pf, @"pixel_format", mtl4_wmask_str(a.writeMask), @"write_mask", nil];
        if (a.blendingState == MTL4BlendStateEnabled) {
            NSString *sr = mtl4_bfac_str(a.sourceRGBBlendFactor), *dr = mtl4_bfac_str(a.destinationRGBBlendFactor), *ro = mtl4_bop_str(a.rgbBlendOperation);
            NSString *sa = mtl4_bfac_str(a.sourceAlphaBlendFactor), *da = mtl4_bfac_str(a.destinationAlphaBlendFactor), *ao = mtl4_bop_str(a.alphaBlendOperation);
            if (!sr || !dr || !ro || !sa || !da || !ao) { *ok = 0; return nil; }
            c[@"blending_state"] = @"Enabled";
            c[@"source_rgb_blend_factor"] = sr; c[@"destination_rgb_blend_factor"] = dr; c[@"rgb_blend_operation"] = ro;
            c[@"source_alpha_blend_factor"] = sa; c[@"destination_alpha_blend_factor"] = da; c[@"alpha_blend_operation"] = ao;
        } else if (a.blendingState == MTL4BlendStateUnspecialized) {
            c[@"blending_state"] = @"Unspecialized";
        }
        [arr addObject:c];
    }
    return arr;
}
static NSDictionary *mtl4_export_vdesc(MTLVertexDescriptor *vd, int *ok) {
    if (!vd) return nil;
    int max_a = -1, max_l = -1;
    for (int i = 0; i < 31; i++) {
        if (vd.attributes[(NSUInteger)i].format != MTLVertexFormatInvalid) max_a = i;
        MTLVertexBufferLayoutDescriptor *l = vd.layouts[(NSUInteger)i];
        if (l.stride != 0 || l.stepFunction != MTLVertexStepFunctionPerVertex || l.stepRate != 1) max_l = i;
    }
    if (max_a < 0 && max_l < 0) return nil;
    NSMutableDictionary *out = [NSMutableDictionary dictionaryWithCapacity:2];
    if (max_a >= 0) {
        NSMutableArray *attrs = [NSMutableArray arrayWithCapacity:(NSUInteger)(max_a + 1)];
        for (int i = 0; i <= max_a; i++) {
            MTLVertexAttributeDescriptor *a = vd.attributes[(NSUInteger)i];
            if (a.format == MTLVertexFormatInvalid) { [attrs addObject:@{}]; continue; }
            NSString *fs = mtl4_vfmt_str(a.format);
            if (!fs) { *ok = 0; return nil; }
            NSMutableDictionary *ad = [NSMutableDictionary dictionaryWithObject:fs forKey:@"format"];
            if (a.offset) ad[@"offset"] = @((unsigned long long)a.offset);
            if (a.bufferIndex) ad[@"buffer_index"] = @((unsigned long long)a.bufferIndex);
            [attrs addObject:ad];
        }
        out[@"attributes"] = attrs;
    }
    if (max_l >= 0) {
        NSMutableArray *lays = [NSMutableArray arrayWithCapacity:(NSUInteger)(max_l + 1)];
        for (int i = 0; i <= max_l; i++) {
            MTLVertexBufferLayoutDescriptor *l = vd.layouts[(NSUInteger)i];
            if (l.stride == 0 && l.stepFunction == MTLVertexStepFunctionPerVertex && l.stepRate == 1) { [lays addObject:@{}]; continue; }
            NSString *ss = mtl4_step_str(l.stepFunction);
            if (!ss) { *ok = 0; return nil; }
            NSMutableDictionary *ld = [NSMutableDictionary dictionaryWithCapacity:3];
            if (l.stride) ld[@"stride"] = @((unsigned long long)l.stride);
            if (l.stepFunction != MTLVertexStepFunctionPerVertex) ld[@"step_function"] = ss;
            if (l.stepRate != 1) ld[@"step_rate"] = @((unsigned long long)l.stepRate);
            [lays addObject:ld];
        }
        out[@"layouts"] = lays;
    }
    return out;
}
int mtl4_export_add(Mtl4Export *ex, MTL4PipelineDescriptor *d) {
    NSString *kind = nil; NSMutableDictionary *pd = [NSMutableDictionary dictionary]; int ok = 1;
    if ([d isKindOfClass:MTL4RenderPipelineDescriptor.class]) {
        MTL4RenderPipelineDescriptor *r = (MTL4RenderPipelineDescriptor *)d;
        kind = @"render_pipeline_descriptors";
        NSString *vf = mtl4_export_fn(ex, r.vertexFunctionDescriptor);
        if (!vf) return 0;
        pd[@"vertex_function_descriptor"] = vf;
        if (r.fragmentFunctionDescriptor) {
            NSString *ff = mtl4_export_fn(ex, r.fragmentFunctionDescriptor);
            if (!ff) return 0;
            pd[@"fragment_function_descriptor"] = ff;
        }
        NSDictionary *vd = mtl4_export_vdesc(r.vertexDescriptor, &ok);
        if (!ok) return 0;
        if (vd) pd[@"vertex_descriptor"] = vd;
        if (r.inputPrimitiveTopology != MTLPrimitiveTopologyClassUnspecified) {
            NSString *ts = mtl4_topo_str(r.inputPrimitiveTopology); if (!ts) return 0;
            pd[@"input_primitive_topology"] = ts;
        }
        if (r.maxVertexAmplificationCount > 1) pd[@"max_vertex_amplification_count"] = @((unsigned long long)r.maxVertexAmplificationCount);
        if (!r.rasterizationEnabled) pd[@"rasterization_enabled"] = @NO;
        if (r.alphaToCoverageState == MTL4AlphaToCoverageStateEnabled) pd[@"alpha_to_coverage_state"] = @"Enabled";
        if (r.alphaToOneState == MTL4AlphaToOneStateEnabled) pd[@"alpha_to_one_state"] = @"Enabled";
        if (r.rasterSampleCount > 1) pd[@"raster_sample_count"] = @((unsigned long long)r.rasterSampleCount);
        if (r.colorAttachmentMappingState == MTL4LogicalToPhysicalColorAttachmentMappingStateInherited) pd[@"color_attachment_mapping_state"] = @"Inherited";
        NSArray *ca = mtl4_export_colors(r.colorAttachments, &ok);
        if (!ok) return 0;
        if (ca) pd[@"color_attachments"] = ca;
    } else if ([d isKindOfClass:MTL4MeshRenderPipelineDescriptor.class]) {
        MTL4MeshRenderPipelineDescriptor *m = (MTL4MeshRenderPipelineDescriptor *)d;
        kind = @"mesh_render_pipeline_descriptors";
        NSString *mf = mtl4_export_fn(ex, m.meshFunctionDescriptor);
        if (!mf) return 0;
        pd[@"mesh_function_descriptor"] = mf;
        if (m.objectFunctionDescriptor) {
            NSString *of = mtl4_export_fn(ex, m.objectFunctionDescriptor);
            if (!of) return 0;
            pd[@"object_function_descriptor"] = of;
        }
        if (m.fragmentFunctionDescriptor) {
            NSString *ff = mtl4_export_fn(ex, m.fragmentFunctionDescriptor);
            if (!ff) return 0;
            pd[@"fragment_function_descriptor"] = ff;
        }
        if (m.maxTotalThreadsPerObjectThreadgroup) pd[@"max_total_threads_per_object_threadgroup"] = @((unsigned long long)m.maxTotalThreadsPerObjectThreadgroup);
        if (m.maxTotalThreadsPerMeshThreadgroup) pd[@"max_total_threads_per_mesh_threadgroup"] = @((unsigned long long)m.maxTotalThreadsPerMeshThreadgroup);
        if (m.payloadMemoryLength) pd[@"payload_memory_length"] = @((unsigned long long)m.payloadMemoryLength);
        if (m.maxTotalThreadgroupsPerMeshGrid) pd[@"max_total_threadgroups_per_mesh_grid"] = @((unsigned long long)m.maxTotalThreadgroupsPerMeshGrid);
        if (m.objectThreadgroupSizeIsMultipleOfThreadExecutionWidth) pd[@"object_threadgroup_size_is_multiple_of_thread_execution_width"] = @YES;
        if (m.meshThreadgroupSizeIsMultipleOfThreadExecutionWidth) pd[@"mesh_threadgroup_size_is_multiple_of_thread_execution_width"] = @YES;
        if (m.maxVertexAmplificationCount > 1) pd[@"max_vertex_amplification_count"] = @((unsigned long long)m.maxVertexAmplificationCount);
        if (!m.rasterizationEnabled) pd[@"rasterization_enabled"] = @NO;
        if (m.alphaToCoverageState == MTL4AlphaToCoverageStateEnabled) pd[@"alpha_to_coverage_state"] = @"Enabled";
        if (m.alphaToOneState == MTL4AlphaToOneStateEnabled) pd[@"alpha_to_one_state"] = @"Enabled";
        if (m.rasterSampleCount > 1) pd[@"raster_sample_count"] = @((unsigned long long)m.rasterSampleCount);
        if (m.colorAttachmentMappingState == MTL4LogicalToPhysicalColorAttachmentMappingStateInherited) pd[@"color_attachment_mapping_state"] = @"Inherited";
        NSArray *ca = mtl4_export_colors(m.colorAttachments, &ok);
        if (!ok) return 0;
        if (ca) pd[@"color_attachments"] = ca;
    } else if ([d isKindOfClass:MTL4ComputePipelineDescriptor.class]) {
        MTL4ComputePipelineDescriptor *c = (MTL4ComputePipelineDescriptor *)d;
        kind = @"compute_pipeline_descriptors";
        NSString *cf = mtl4_export_fn(ex, c.computeFunctionDescriptor);
        if (!cf) return 0;
        pd[@"compute_function_descriptor"] = cf;
        if (c.maxTotalThreadsPerThreadgroup) pd[@"max_total_threads_per_threadgroup"] = @((unsigned long long)c.maxTotalThreadsPerThreadgroup);
        if (c.threadGroupSizeIsMultipleOfThreadExecutionWidth) pd[@"threadgroup_size_is_multiple_of_thread_execution_width"] = @YES;
    } else return 0;
    uint64_t key = arch_key(d);
    NSString *key_hex = key ? [NSString stringWithFormat:@"%016llx", (unsigned long long)key] : @"";
    NSString *dedup = key ? [NSString stringWithFormat:@"%@:%@", kind, key_hex] : nil;
    if (!dedup) {
        NSData *canon = [NSJSONSerialization dataWithJSONObject:pd options:NSJSONWritingSortedKeys error:nil];
        if (!canon) return 0;
        dedup = [NSString stringWithFormat:@"%@:u:%@", kind, lib_digest(canon.bytes, canon.length)];
    }
    if ([ex->seen containsObject:dedup]) return 1;
    [ex->seen addObject:dedup];
    NSMutableDictionary *entry = [NSMutableDictionary dictionaryWithDictionary:@{@"kind": kind, @"key": key_hex, @"desc": pd}];
    MTL4PipelineDescriptor *fb = mtl4_desc_sparse_off_false(d);
    if (fb) {
        uint64_t fb_key = arch_key(fb);
        if (fb_key) entry[@"sparse_fallback_key"] = [NSString stringWithFormat:@"%016llx", (unsigned long long)fb_key];
    }
    [ex->pipelines addObject:entry];
    if ([kind isEqualToString:@"render_pipeline_descriptors"]) ex->n_render++;
    else if ([kind isEqualToString:@"mesh_render_pipeline_descriptors"]) ex->n_mesh++;
    else ex->n_compute++;
    return 1;
}
NSArray<MTL4PipelineDescriptor *> *pre_export_task(WarmTask *t) {
    @autoreleasepool {
        int zero = atomic_load(&g_depth_zero); uint32_t gen = atomic_load(&g_depth_dev_gen);
        NSMutableArray<MTL4PipelineDescriptor *> *out = [NSMutableArray array];
        if (t->kind == 2) {
            NvShader *cs = warm_shader_z(t->key, 5, zero, gen);
            int offs[2];
            int noff = warm_compute_offs(cs, 1, offs);
            for (int vi = 0; vi < noff; vi++) {
                MTL4FunctionDescriptor *fd = cs ? fn4_of_b(cs->fn, offs[vi]) : nil;
                if (fd && ([fd isKindOfClass:MTL4LibraryFunctionDescriptor.class] || fd_host_fc(fd))) {
                    MTL4ComputePipelineDescriptor *c = [MTL4ComputePipelineDescriptor new]; c.computeFunctionDescriptor = fd;
                    [out addObject:c];
                }
            }
            return out;
        }
        pso_skey sk; [t->rs[0] getBytes:&sk length:sizeof sk];
        NvShader *vs = warm_shader_z(t->vkey, sk.vs_stage, zero, gen), *fs = t->fkey.length ? warm_shader_z(t->fkey, sk.fs_stage, zero, gen) : nil;
        if (t->kind == 3) {
            NvShader *ts = t->tkey ? warm_shader_z(t->tkey, 3, zero, gen) : nil;
            if (vs && vs->stage == 4 && vs->mesh_kind == 2 && vs->fn &&
                (!t->fkey.length || (fs && fs->stage == 1 && fs->fn)) &&
                (t->tkey ? (ts && ts->stage == 3 && ts->mesh_kind == 1 && ts->fn && !vs->mesh_notask) : vs->mesh_notask)) {
                if (!ps_sw_on(sb_fits_mode()) && sb_fits_elig3(ts, vs, fs)) sk.k.sb_checked = 255;
                MTLRenderPipelineDescriptor *d = pso_desc(&sk.k, nil, fs, nil, 0);
                if (pso_desc_formats_valid(d, NULL, NULL)) {
                    id<MTLFunction> ff = d.fragmentFunction ?: ps_mtk_nop_fragment();
                    MTL4MeshRenderPipelineDescriptor *m4 = ps_mtk_desc4(d, ts, vs, ff, pso_off(&sk.k, fs, 0));
                    if (m4) [out addObject:m4];
                }
            }
            return out;
        }
        for (NSData *row in t->rs) {
            [row getBytes:&sk length:sizeof sk];
            if (!vs || (t->fkey.length && !fs)) continue;
            id<MTLFunction> fsfn = nil;
            if (sk.fz) {
                uint32_t cls;
                if (!pso_fz_valid(&sk) || (sk.fz_desc.kind == 1 && fs && pso_cls_cfmt(sk.k.cfmt, fs, &cls))) continue;
                if (sk.fz_desc.kind == 1 && fs) { int fx[32]; for (int i = 0; i < 32; i++) fx[i] = sk.fz_desc.fx[i]; fsfn = bf_fn(fs, fx, sk.fz_desc.fbmask, sk.k.lmap); }   // NOLINT(bugprone-signed-char-misuse)
                if (!fsfn) continue;
            }
            pso_key k = sk.k; k.vs = (__bridge void *)vs; k.fs = (__bridge void *)fs; k.fsfn = (__bridge void *)fsfn;
            if (!ps_sw_on(sb_fits_mode()) && sb_fits_elig3(NULL, vs, fs)) k.sb_checked = 255;
            int pull = !sk.merged && !sk.fz && ps_pull_conversion(vs, &k);
            MTLRenderPipelineDescriptor *desc = pull ? pso_desc_pull(&k, vs, fs) : nil;
            if (!desc) { pull = 0; desc = pso_desc(&k, vs, fs, fsfn, sk.merged); }
            if (!pso_desc_formats_valid(desc, NULL, NULL)) continue;
            if (desc.rasterizationEnabled && ([desc.label isEqualToString:PSO_FACE] || ([desc.label isEqualToString:PSO_WHOLE] && pso_desc_has_src1_mrt(desc)))) continue;
            int whole = pso_whole_direct(desc);
            MTL4RenderPipelineDescriptor *b = pso_desc4(desc, desc.rasterizationEnabled && !whole, pso_off(&k, fs, sk.merged));
            if (b) [out addObject:b];
        }
        return out;
    }
}
static int pre_export_lists(NSArray<NSString *> *paths, int threads, NSString *out_dir) {
    uint64_t t0 = bp_now();
    warm_load_begin(); long lines = 0; NSArray<WarmTask *> *tasks = warm_parse(paths, &lines);
    NSUInteger n = tasks.count;
    MLOG("pipeline prebuild: exporting %ld prewarm lines of %s in %lu tasks, %d workers", lines, [paths componentsJoinedByString:@" and "].UTF8String, (unsigned long)n, threads);
    id __strong *slots = n ? (id __strong *)calloc(n, sizeof(id)) : NULL;
    if (n && !slots) return 2;
    __block _Atomic NSUInteger next = 0;
    dispatch_group_t g = dispatch_group_create();
    for (int w = 0; w < threads; w++) dispatch_group_async(g, dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{
        for (;;) { NSUInteger i = atomic_fetch_add(&next, 1); if (i >= n) break; slots[i] = pre_export_task(tasks[i]); }
    });
    dispatch_group_wait(g, DISPATCH_TIME_FOREVER);
    g_warm_dict = nil; g_warm_loads = nil;
    Mtl4Export *ex = [Mtl4Export new];
    ex->libs_map = [NSMutableDictionary dictionary]; ex->lfns_map = [NSMutableDictionary dictionary]; ex->sfns_map = [NSMutableDictionary dictionary];
    ex->libs_arr = [NSMutableArray array]; ex->lfns_arr = [NSMutableArray array]; ex->sfns_arr = [NSMutableArray array];
    ex->pipelines = [NSMutableArray array]; ex->seen = [NSMutableSet set];
    for (NSUInteger i = 0; i < n; i++) {
        NSArray<MTL4PipelineDescriptor *> *arr = slots[i]; slots[i] = nil;
        for (MTL4PipelineDescriptor *d in arr) if (!mtl4_export_add(ex, d)) ex->n_skipped++;
    }
    free(slots);
    NSFileManager *fm = NSFileManager.defaultManager;
    if (![fm createDirectoryAtPath:out_dir withIntermediateDirectories:YES attributes:nil error:nil]) {
        MLOG("[RED] pipeline prebuild: cannot create %s", out_dir.UTF8String); return 2;
    }
    NSMutableDictionary *fds = [NSMutableDictionary dictionaryWithObject:ex->lfns_arr forKey:@"library_function_descriptors"];
    if (ex->sfns_arr.count) fds[@"specialized_function_descriptors"] = ex->sfns_arr;
    NSString *depth = atomic_load(&g_depth_zero) ? @"near=0" : @"near=-w";
    NSDictionary *doc = @{@"format": @1, @"chain": @(DMSH_CHAIN), @"depth": depth, @"lines": @(lines),
                          @"libraries": ex->libs_arr, @"function_descriptors": fds, @"pipelines": ex->pipelines};
    NSError *je = nil; NSData *jdata = [NSJSONSerialization dataWithJSONObject:doc options:NSJSONWritingSortedKeys error:&je];
    if (!jdata || ![jdata writeToFile:[out_dir stringByAppendingPathComponent:@"prewarm_export.json"] atomically:YES]) {
        MLOG("[RED] pipeline prebuild: cannot write prewarm_export.json (%s)", je ? je.localizedDescription.UTF8String : "write failed"); return 2;
    }
    NSString *stamp = [NSString stringWithFormat:@"chain\t%s\ndepth\t%s\nlines\t%ld\npipelines\t%lu\n%@", DMSH_CHAIN, depth.UTF8String, lines, (unsigned long)ex->pipelines.count, arch_os_build()];
    [stamp writeToFile:[out_dir stringByAppendingPathComponent:@"prewarm.tsv"] atomically:YES encoding:NSUTF8StringEncoding error:nil];
    MLOG("pipeline prebuild: exported %lu unique pipelines from %ld prewarm lines in %.1f s (%lu render, %lu mesh, %lu compute, %lu skipped)",
         (unsigned long)ex->pipelines.count, lines, (bp_now() - t0) / 1e9, (unsigned long)ex->n_render, (unsigned long)ex->n_mesh, (unsigned long)ex->n_compute, (unsigned long)ex->n_skipped);
    return ex->pipelines.count ? 1 : 2;
}
// DM_PSO_PREBUILD=tool: what a first start would build, made ahead with no game, then exit (main.c). The host's other environment as for a run: DM_NVN_SHMAP, DM_MSL_DIR, DM_SAVE or
// DM_PSO_ARCHIVE (the archive the captures go into), DM_PSO_BUNDLE (what the app bundles is not built again). First every shader pair's pulling base (pso_prebuild, skipped when
// prebuilt.tsv says it is done), then the prewarm lists' pipelines (pre_warm_lists; DM_PSO_MANIFEST names the list as for a run, or "off" to leave them to the first
// start): a first start after a chain change otherwise found only the pairs' bases and compiled the rest of its lists behind the progress screen (Ocarina of Time: 6,400 bases,
// 450-475 s on an M5 Max). A start that finds them in the archive takes seconds, so the lists are not stamped. The depth mode, which a run knows only at the first submit
// (nvnDeviceSetDepthMode), comes as DM_PSO_PREBUILD_DEPTH=zero from the profile's depth_mode key: a pipeline of the other mode is simply not found at a run, whose lookup is by
// content. DM_PSO_PREBUILD_THREADS=<n> workers (default: compile_tasks).
// The bundle form, DM_PSO_PREBUILD_OUT=<folder> (the NSP script's --prebake, after pso_offline.py's pair archive): DM_PSO_ARCHIVE is a work folder, each flush period is also written
// as a pipelines script (prewarm_script), and the work folder's files go into <folder> for the app (pre_bundle_out). With the pair archive as DM_PSO_BUNDLE, the pairs build only those
// pso_offline.py left to the device (rest_pairs.tsv: function constants).
// DM_PSO_PREBUILD=export: resolves the prewarm lists' descriptors and arch_key values without compiling any pipeline, writing prewarm_export.json + prewarm.tsv into DM_PSO_PREBUILD_OUT
// for pso_offline.py to compile in cached metal-tt batches. Returns 0 when not asked for, 1 done, 2 failed
int mtl_pso_prebuild_tool(void) {
    const char *e = getenv("DM_PSO_PREBUILD");
    int is_export = e && !strcmp(e, "export");
    if (!e || (!is_export && strcmp(e, "tool"))) return 0;
    g_pre_tool = 1; g_pre_export = is_export; arch_pkg_reset();
    const char *m = getenv("DM_PSO_MANIFEST"), *oc = getenv("DM_PSO_PREBUILD_OUT"), *ac = getenv("DM_PSO_ARCHIVE");
    char *manifest = m ? strdup(m) : NULL;
    if (is_export) {
        if (!oc || !*oc) { MLOG("[RED] pipeline prebuild: DM_PSO_PREBUILD=export needs DM_PSO_PREBUILD_OUT"); free(manifest); return 2; }
        setenv("DM_PSO_ARCHIVE", "off", 1); setenv("DM_PSO_BUNDLE", "off", 1); setenv("DM_PSO_MANIFEST", "off", 1);
        ps_init(); shmap_load(); const char *z = getenv("DM_PSO_PREBUILD_DEPTH"); if (z && !strcmp(z, "zero")) atomic_store(&g_depth_zero, 1);
        pso4_init();   // creates g_comp4 so fn_spec/pso_desc4 take the Metal 4 path without compiling via MTLDevice
        int threads = getenv("DM_PSO_PREBUILD_THREADS") ? atoi(getenv("DM_PSO_PREBUILD_THREADS")) : 0;
        if (threads <= 0) threads = compile_tasks();
        NSArray<NSString *> *lists = warm_paths(manifest); free(manifest);
        if (!lists) { MLOG("[RED] pipeline prebuild: export has no prewarm list"); return 2; }
        return pre_export_lists(lists, threads, @(oc));
    }
    if (oc && *oc) {
        if (!ac || !*ac || !strcmp(ac, "off")) { MLOG("[RED] pipeline prebuild: DM_PSO_PREBUILD_OUT (where the files for the app go) needs DM_PSO_ARCHIVE (the work folder of the captures)"); free(manifest); return 2; }
        g_pre_out = @(oc);
    }
    setenv("DM_PSO_MANIFEST", "off", 1);   // loading the shader map starts no prewarm: the tool runs the lists itself, after the pairs
    ps_init(); const char *z = getenv("DM_PSO_PREBUILD_DEPTH"); if (z && !strcmp(z, "zero")) atomic_store(&g_depth_zero, 1);
    int threads = getenv("DM_PSO_PREBUILD_THREADS") ? atoi(getenv("DM_PSO_PREBUILD_THREADS")) : 0;
    if (threads <= 0) threads = compile_tasks();
    arch_batch_begin();
    if (pso_prebuild(threads, 1, QOS_CLASS_USER_INITIATED) < 0) MLOG("pipeline prebuild: no pairs to build (no archive, no shader_pairs.tsv, prebuilt.tsv says it is done, or the archive bundled with the app holds every base)");
    NSArray<NSString *> *lists = warm_paths(manifest); free(manifest);
    long lines = 0;
    if (lists && g_comp4 && g_arch_cap) lines = pre_warm_lists(lists, threads);
    else if (lists) MLOG("pipeline prebuild: no Metal 4 compiler or no archive to capture into: the prewarm lists are left to the first start");
    arch_batch_end();
    MLOG("pipeline prebuild: %d captures found another of the same shader function under way (fn_claim); %d of them waited %d ms in vain and were built without the archive",
         (int)atomic_load(&g_fn_waits), (int)atomic_load(&g_fn_plain), fn_wait_ms());
    if (!g_pre_out) {
        if (g_comp4 && g_arch_cap) (void)arch_pkg_recover();
        return 1;
    }
    if (!g_comp4 || !g_arch_cap) { MLOG("[RED] pipeline prebuild: no Metal 4 compiler or pipeline serializer: nothing for the app"); return 2; }
    return pre_bundle_out(g_pre_out, lines);
}
@implementation WarmScanFile @end
void warm_start(void) {
    if (g_warm_started++) return;
    const char *manifest_env = getenv("DM_PSO_MANIFEST");
    NSArray<NSString *> *paths = warm_paths(manifest_env);
    if (!paths) return;
    warm_load_begin();
    pso4_init();   // the pipeline archive opens before the prewarm builds from it
    g_warm_t0 = bp_now();
    // On Metal 4 with a writable pipeline archive, startup prewarm compiles only what the archive lacks and retains
    // no pipelines in memory (#4007): nothing is capped by DM_PSO_WARM_MAX or memory headroom, and draws load from the
    // archive on demand. On MTLDevice (DM_PSO_MTL4=0) or when the archive is off, prewarm still hydrates into memory
    // with user-first ordering, DM_PSO_WARM_MAX, and the memory guard.
    int compile_only = g_comp4 && g_arch_cap && !g_pre_tool;
    atomic_store(&g_warm_compile_only, compile_only);
    long cap = compile_only ? 0 : warm_max_lines();
    int explicit_manifest = manifest_env && *manifest_env;
    NSString *user_path = pso_user_path();
    int has_user = user_path && [paths containsObject:user_path];
    int skip_comm = compile_only ? 0 : warm_skip_community(g_dev ? g_dev.recommendedMaxWorkingSetSize : 0, g_comp4 != nil, g_arch_ix.n,
                                                           has_user, g_prewarm_files, g_pre_tool, g_compact_enabled, cap > 0, explicit_manifest);
    int skipped_community = 0;
    paths = warm_filter_paths(paths, user_path, skip_comm, &skipped_community);
    if (skipped_community)
        MLOG("pipeline prewarm: skipping whole-game community manifest (%u archived bases on disk; Metal's working set under 6 GB); warming %s (DM_PSO_WARM_MAX>0 overrides)",
             g_arch_ix.n, paths.count ? "pso_user.tsv only" : "on demand from archive");
    warm_budget_begin(!g_pre_tool && !compile_only);
    atomic_store(&g_warm_running, 1);
    if (prepare_on()) {
        uint64_t prep_t0 = bp_now();
        uint8_t env_hash[32] = {0};
        int use_kcache = compile_only && !g_pre_tool && g_arch_dir && warm_keys_env_hash(env_hash);
        NSMutableArray<WarmKeyRec *> *kept_recs = use_kcache ? [NSMutableArray array] : nil;
        NSMutableArray<WarmKeyRec *> *new_recs = use_kcache ? [NSMutableArray array] : nil;
        NSMutableArray<WarmScanFile *> *scan_files = use_kcache ? [NSMutableArray array] : nil;
        NSMutableArray<NSData *> *cached_na_datas = use_kcache ? [NSMutableArray array] : nil;
        long cached_lines = 0, total_lines = 0;
        if (use_kcache) {
            NSMutableArray<WarmKeyRec *> *loaded = warm_keys_load();
            // Deduplicate in stability order (bundled seed, downloaded manifest, user list) so manifest records stay independent
            // of frequent pso_user.tsv edits while still running remaining user-list tasks first (#4215).
            NSMutableArray<NSString *> *dedup_paths = [NSMutableArray arrayWithCapacity:paths.count];
            for (NSString *p in paths) if (!user_path || ![p isEqualToString:user_path]) [dedup_paths addObject:p];
            for (NSString *p in paths) if (user_path && [p isEqualToString:user_path]) [dedup_paths addObject:p];
            NSMutableSet<NSData *> *seen_fh = [NSMutableSet setWithCapacity:dedup_paths.count];
            NSMutableArray<NSData *> *prior_fhs = [NSMutableArray arrayWithCapacity:dedup_paths.count];
            NSMutableArray<NSData *> *unseeded_raws = [NSMutableArray arrayWithCapacity:dedup_paths.count];
            WarmSeen *seen = nil;
            for (NSString *p in dedup_paths) {
                @autoreleasepool {
                    NSData *raw = pso_manifest_read_data(p);
                    if (!raw) { MLOG("[RED] cannot read prewarm list: %s", p.UTF8String); continue; }
                    uint8_t fh[32]; CC_SHA256(raw.bytes, (CC_LONG)raw.length, fh);
                    NSData *fhd = [NSData dataWithBytes:fh length:32];
                    if ([seen_fh containsObject:fhd]) continue;
                    [seen_fh addObject:fhd];
                    uint8_t rh[32]; warm_keys_rec_hash(rh, fh, prior_fhs);
                    WarmKeyRec *match = nil;
                    for (WarmKeyRec *r in loaded)
                        if (!memcmp(r->env_hash, env_hash, 32) && !memcmp(r->file_hash, rh, 32)) { match = r; break; }
                    if (match && warm_keys_verify_hit(match)) {
                        cached_lines += match->lines;
                        g_warm_rps += match->rps; g_warm_cps += match->cps; g_warm_mps += match->mps;
                        g_warm_skip_fz += match->skip_fz; g_warm_skip_stale += match->skip_stale;
                        atomic_fetch_add(&g_warm_arch_hits, match->arch_hits);
                        atomic_fetch_add(&g_warm_done, match->lines);
                        if (match->non_arch_text.length) [cached_na_datas addObject:match->non_arch_text];
                        [kept_recs addObject:match];
                        [unseeded_raws addObject:raw];
                    } else {
                        if (!seen) seen = warm_seen_new();
                        if (unseeded_raws.count) {
                            warm_parse_datas_ex(unseeded_raws, nil, 0, NULL, NULL, seen, 1);
                            [unseeded_raws removeAllObjects];
                        }
                        uint64_t st0 = g_warm_skip_stale;
                        long lines = 0, skipped = 0;
                        NSArray<WarmTask *> *tasks = warm_parse_datas_ex(@[raw], @[p], cap, &lines, &skipped, seen, 0);
                        if (lines > 0) {
                            WarmScanFile *sf = [WarmScanFile new];
                            sf->file_hash = [NSData dataWithBytes:rh length:32];
                            sf->tasks = tasks; sf->lines = lines; sf->skipped = skipped;
                            sf->skip_stale = (uint32_t)(g_warm_skip_stale - st0);
                            if (user_path && [p isEqualToString:user_path]) [scan_files insertObject:sf atIndex:0];
                            else [scan_files addObject:sf];
                            total_lines += lines;
                        } else if (!skipped) {
                            WarmKeyRec *r = [WarmKeyRec new];
                            memcpy(r->env_hash, env_hash, 32); memcpy(r->file_hash, rh, 32);
                            r->skip_stale = (uint32_t)(g_warm_skip_stale - st0);
                            [new_recs addObject:r];
                        }
                    }
                    [prior_fhs addObject:fhd];
                }
            }
            [unseeded_raws removeAllObjects];
            seen = nil;
            loaded = nil;
        }
        if (use_kcache) {
            long na_lines = 0, na_skipped = 0;
            NSArray<WarmTask *> *na_tasks = cached_na_datas.count ? warm_parse_datas(cached_na_datas, nil, 0, &na_lines, &na_skipped) : nil;
            total_lines += na_lines;
            if (total_lines > 0) {
                warm_prog_t prog;
                warm_prog_begin(&prog, total_lines);
                arch_batch_begin();
                if (na_lines > 0) { warm_prepare_run(na_tasks, &prog); na_tasks = nil; }
                for (NSUInteger pi = 0; pi < scan_files.count; pi++) {
                    if (atomic_load(&g_warm_stop)) break;
                    WarmScanFile *sf = scan_files[pi];
                    uint64_t rps0 = g_warm_rps, cps0 = g_warm_cps, mps0 = g_warm_mps, fz0 = g_warm_skip_fz;
                    uint64_t hits0 = atomic_load(&g_warm_arch_hits), fail0 = g_pre_warm_failed;
                    warm_rec_begin();
                    warm_prepare_run(sf->tasks, &prog);
                    sf->tasks = nil;
                    uint32_t uncacheable = 0, uncaptured = 0, rec_na_lines = 0, rec_na_rps = 0, rec_na_cps = 0;
                    NSData *na_text = nil;
                    NSData *kdata = warm_rec_finish(&uncacheable, &uncaptured, &na_text, &rec_na_lines, &rec_na_rps, &rec_na_cps);
                    uint32_t rec_lines = (uint32_t)sf->lines > rec_na_lines ? (uint32_t)sf->lines - rec_na_lines : 0;
                    if (!atomic_load(&g_warm_stop) && sf->file_hash.length == 32 && sf->lines > 0 && !sf->skipped &&
                        !atomic_load(&g_warm_capped) && !atomic_load(&g_warm_budget_stop) &&
                        g_pre_warm_failed == fail0 && !uncacheable && !uncaptured &&
                        (kdata.length || (na_text.length && rec_lines == 0))) {
                        WarmKeyRec *r = [WarmKeyRec new];
                        memcpy(r->env_hash, env_hash, 32); memcpy(r->file_hash, sf->file_hash.bytes, 32);
                        uint32_t tot_rps = (uint32_t)(g_warm_rps - rps0), tot_cps = (uint32_t)(g_warm_cps - cps0), tot_mps = (uint32_t)(g_warm_mps - mps0);
                        r->lines = rec_lines;
                        r->rps = tot_rps > rec_na_rps ? tot_rps - rec_na_rps : 0;
                        r->cps = tot_cps > rec_na_cps ? tot_cps - rec_na_cps : 0;
                        r->mps = tot_mps;
                        r->skip_fz = (uint32_t)(g_warm_skip_fz - fz0); r->skip_stale = sf->skip_stale;
                        r->arch_hits = (uint32_t)(atomic_load(&g_warm_arch_hits) - hits0);
                        // Include newly compiled archiveable rows in arch_hits for subsequent warm starts so total arch_hits matches full scan.
                        uint32_t total_arch = r->rps + r->cps + r->mps;
                        if (total_arch > r->arch_hits) r->arch_hits = total_arch;
                        r->n_keys = (uint32_t)(kdata.length / sizeof(warm_key_pair_t));
                        r->keys = kdata.length ? kdata : nil;
                        r->non_arch_text = na_text.length ? na_text : nil;
                        r->non_arch_bytes = (uint32_t)r->non_arch_text.length;
                        [new_recs addObject:r];
                    }
                }
                arch_batch_end();
                warm_prog_end(&prog, cached_lines);
            } else if (cached_lines) {
                MLOG("pipeline prepare: %ld lines (0 shaders, %llu render pipelines, %llu compute pipelines) in %.2f s on %d workers before the first frame, progress screen not shown; "
                     "bases 0 compiled, 0 from the archive, 0 reused; 0 specializations; archive compile-only: %llu indexed, 0 compiled (cached keys)",
                     cached_lines, (unsigned long long)g_warm_rps, (unsigned long long)g_warm_cps, (bp_now() - prep_t0) / 1e9, prepare_workers(),
                     (unsigned long long)atomic_load(&g_warm_arch_hits));
            } else {
                MLOG("pipeline prepare: the prewarm lists hold nothing to build");
            }
        } else {
            long lines = 0, skipped = 0; NSArray<WarmTask *> *tasks = warm_parse_cap(paths, cap, &lines, &skipped);
            if (skipped_community) atomic_store(&g_warm_capped, 1);
            if (skipped || (atomic_load(&g_warm_capped) && !skipped_community))
                MLOG("pipeline prewarm: capped at %ld rows (%ld more skipped; user list prioritized; DM_PSO_WARM_MAX=0 disables row cap)", lines, skipped);
            if (lines) warm_prepare(tasks, lines);
            else MLOG("pipeline prepare: the prewarm lists hold nothing to build");
        }
        if (atomic_load(&g_warm_stop)) return;   // the process is ending: what is left is built at the next start
        warm_finish();
        if (use_kcache && new_recs.count && !atomic_load(&g_warm_stop)) {
            // Save newly recorded manifests only after warm_finish() flushed/adopted newly compiled archives and saved arch_compat.tsv.
            NSMutableArray<WarmKeyRec *> *save_list = [NSMutableArray arrayWithArray:new_recs];
            [save_list addObjectsFromArray:kept_recs];
            warm_keys_save(save_list);
        }
        @autoreleasepool { prepare_prebuild(); }   // then the bases every shader pair's hybrid draws need, before the first frame too (once)
        return;
    }
    dispatch_queue_attr_t attr = dispatch_queue_attr_make_with_qos_class(DISPATCH_QUEUE_SERIAL, QOS_CLASS_USER_INITIATED, 0);   // Not optional background work: it decides whether the pipelines are ready before the player enters a run
    dispatch_queue_t q = dispatch_queue_create("dm.nvn.pso-warm", attr);
    atomic_store(&g_warm_bg, 1);
    dispatch_async(q, ^{ @autoreleasepool {
        long lines = 0, skipped = 0; NSArray<WarmTask *> *tasks = warm_parse_cap(paths, cap, &lines, &skipped);
        if (skipped_community) atomic_store(&g_warm_capped, 1);
        if (skipped || (atomic_load(&g_warm_capped) && !skipped_community))
            MLOG("pipeline prewarm: capped at %ld rows (%ld more skipped; user list prioritized; DM_PSO_WARM_MAX=0 disables row cap)", lines, skipped);
        for (WarmTask *t in tasks) { if (atomic_load(&g_warm_stop) || warm_budget_exceeded()) break; warm_task(t); }
        if (!atomic_load(&g_warm_stop)) warm_finish();   // the process is ending: what is left is built at the next start
    } });
}

#pragma clang attribute pop
#pragma clang attribute pop
