// Layer 3: Metal 4 pipeline compilation, pipeline archives, base specialization, hybrid pulling,
// parallel pending builds, pair prebuild, prewarm scheduling, and direct JSON descriptor export.
// Depends on Layer 0 (nvn_device.h, nvn_arch_file.h), Layer 1 (nvn_owner.h, nvn_mem.h), and
// Layer 2 (nvn_shader.h, nvn_tex_mtl.h). Higher-layer replay callbacks are injected downward via
// nvn_pso_set_runtime_hooks().
#pragma once
#import <Metal/Metal.h>
#import <Foundation/Foundation.h>
#import <TargetConditionals.h>
#include <CommonCrypto/CommonDigest.h>
#include <dispatch/dispatch.h>
#include <os/lock.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#import "nvn_device.h"
#import "nvn_arch_file.h"
#include "nvn_arch_trim.h"
#import "nvn_gpuarchiver.h"
#import "nvn_owner.h"
#import "nvn_mem.h"
#import "nvn_shader.h"
#import "nvn_tex_mtl.h"
#include "nvn_pso_skey.h"
#include "nvn_mtl.h"
#include "nvn_obj.h"
#include "nvn_hmap.h"
#include "nvn_refl.h"
#include "dmsh_abi.h"

// Downward runtime hooks from Layer 4 (registered at startup by nvn_mtl.m; optional for standalone tests).
typedef struct {
    int (*sw_mode)(const char *name, int dflt);
    int (*sw_on)(int mode);
    uint64_t (*sub_serial)(void);
    uint64_t (*mp_count)(int level);
    int (*vin_on)(NvShader *vs, const pso_key *k, int tf);
    int (*vin_ct)(const nvn_refl *rf, int v, int f, int on);
    int (*vconv_wanted)(const nvn_refl *rf, int v, const pso_key *k, int on);
    int (*pull_conversion)(NvShader *vs, const pso_key *k);
    int (*pool_mark_skip_mode)(void);
    int (*bc_sw_mode)(void);
    void (*bc_stats)(uint64_t *draws, uint64_t *skipped_fs);
    void (*gpu_keep_quit)(void);
    int (*passdump_on)(void);
    void (*passdump_log)(const char *msg);
    void (*init)(void);
    int (*has_window)(void);
    id<MTLRenderPipelineState> (*mtk_build)(const pso_key *k, NvShader *ts, NvShader *ms, NvShader *fs, NSError **error, int *archived);
    MTL4MeshRenderPipelineDescriptor *(*mtk_desc4)(MTLRenderPipelineDescriptor *d, NvShader *ts, NvShader *ms, id<MTLFunction> ff, uint64_t off);
    id<MTLFunction> (*mtk_nop_fragment)(void);
} nvn_pso_hooks;
void nvn_pso_set_runtime_hooks(const nvn_pso_hooks *hooks);
int nvn_pso_sw_on(int mode);

// Testable OS/system hooks replacing preprocessor #define overrides in unit tests (NULL restores real calls).
typedef struct {
    void (*dispatch_after_fn)(dispatch_time_t when, dispatch_queue_t queue, dispatch_block_t block);
    int (*cond_wait_fn)(pthread_cond_t *cv, pthread_mutex_t *mu);
    void (*clock_freeze_fn)(int reason, int on);
} nvn_pso_sys_ops;
void nvn_pso_set_sys_ops(const nvn_pso_sys_ops *ops);
void nvn_pso_clock_freeze(int reason, int on);

// Helper shared by nvn_pso.m and nvn_mtl.m (defined inline over nvn_pso_skey.h).
static inline int pf_int_kind(MTLPixelFormat f) { return pso_color_int_kind((uint32_t)f); }
static inline int vconv_i2f(int f, int *bits, int *sgn) {
    if (f < 0x51 || f > 0x68) return 0;
    int i = (f - 0x51) >> 1; *sgn = (f - 0x51) & 1; *bits = 8 << (i % 3); return i / 3 + 1;
}
enum { VIN_SHADOW = 1, VIN_NATIVE_I2F = 2, VCONV_SLOT0 = 1, VCONV_MAX = 12 };

// Forward declaration for pending build table entries.
typedef struct { uint32_t v, f; } sb_pair;
typedef struct {
    pso_key k; id<MTLRenderPipelineState> ps; MTLRenderPipelineDescriptor *d;
    int used, done, run, demand, taking, archived;
    uint64_t off; sb_pair sb; uint32_t gen; uint64_t order;
} pso_pend_ent;

// Shared state owned by nvn_pso.m (exposed for replay stats, init, and white-box tests).
extern int g_warm_started;
extern int g_rop_f16_hw_rtz;
extern uint64_t g_bp_pso_n, g_bp_pso_ns;
extern uint64_t g_vin_psos;
extern uint64_t (*g_warm_avail_fn)(void);
extern _Atomic uint64_t dm_present_ns;
typedef id (*ns_read_fn)(id, SEL, NSString *, NSUInteger, NSUInteger, NSError **);
extern _Atomic(ns_read_fn) g_ns_read;

// ---------- Shared types, enums, macros, and ObjC interfaces ----------
@interface WarmItem : NSObject { @public int kind, pull, off, archived; NSString *key, *vs_key, *fs_key, *ts_key; NvShader *shader, *vs, *fs, *ts; pso_key pso; id<MTLFunction> fsfn; id object; } @end
typedef struct { uint64_t h1, h2; } pso_seen_slot;
#define GEO_MARK ((const void *)&g_geo_mark)
#define AMP_MARK ((const void *)&g_amp_mark)   // pso_key.fsfn of a slice-merged pass's pipeline (vertex amplification, sm_amp_get)
#define TF_MARK ((const void *)&g_tf_mark)   // pso_key.fsfn of a transform feedback capture pipeline (tf_pso)
#define DISCARD_MARK ((const void *)&g_discard_mark)   // vertex work still runs, without rasterization or a fragment stage
#define FSP_MARK ((const void *)&g_fsp_mark)   // pso_key.fsfn of a face-split draw's pipeline: one colour output, amplified, its output where the encoder's colour map sends it (fsp_plan)
#define PSO_WHOLE @"built whole"   // pso_desc's label for pso_build_ex: must be built whole ([[primitive_id]], no unspecialized base fallback)
#define PSO_FACE @"built whole, colour map inherited"   // a face-split draw's pipeline (FSP_MARK): see pso_build_ex
#define PSO_PULL @"pulling base"   // pso_desc_pull's label: stays on unspecialized base + specialization so p*.mtl4a / <gpu>.mtl4a cover every colour state
enum { PSO_ARCH_COMPACT = 8 };
enum ArchPkgState {
    ARCH_PKG_PENDING = 0,
    ARCH_PKG_WRITTEN,
    ARCH_PKG_LOST_BUILDABLE,
    ARCH_PKG_LOST_UNCONFIRMED,
    ARCH_PKG_REJECTED,
};
@interface ArchPkgItem : NSObject { @public uint64_t key; MTL4PipelineDescriptor *desc; int vd, compute, state, retries; NSString *reason; } @end
enum { ARCH_PKG_MAX_RETRIES = 3 };
@interface ArchEpoch : NSObject { @public id<MTL4Compiler> comp; id<MTL4PipelineDataSetSerializer> ser; dispatch_group_t busy; _Atomic int active, n, vd, cs, ms, failed, crashed; int compacting; uint64_t deaths;
    NSMutableData *keys; os_unfair_lock klock; _Atomic int unkeyed; MTL4PipelineDescriptor *probe; } @end
typedef struct { CC_SHA256_CTX c; int ok; } arch_kb;
@interface ArchUse : NSObject { @public NSString *path; __weak id<MTL4Archive> a; int pf, gone; uint64_t hits, keys; } @end   // keys: the pipelines its index names (0: none)
enum { ARCH_FAST_MAX_BYTES_SHIFT = 32 };
@interface ArchCompat : NSObject { @public NSString *key; _Atomic int state, opened, warming; int gone, no_fast; pthread_rwlock_t path; pthread_mutex_t probe; } @end
enum { ARCH_FAST_NO, ARCH_FAST_OPENED, ARCH_FAST_LOCKED };   // arch_fast_begin: lookupArchives may not be used, may be, may be with c->path held until arch_fast_end
typedef struct { uint32_t pf; uint8_t wm, blend, srgb, drgb, sa, da, orgb, oa; } pbase_col;
typedef struct { const void *vf, *ff; uint64_t off; uint32_t sb_v, sb_f; uint32_t samples, a2c, rast, topo, amp; uint16_t whole, icb; pbase_col col[8]; uint32_t va[31][3], vl[31][3]; } pbase_key;   // off: host function-constant specialization (fn_off); sb_v/sb_f: per-stage dm_sb_fits bitmasks; whole: 1 for direct-whole render pipelines (col[] populated), 0 for unspecialized bases (col[] zeroed); icb: 1 when supportIndirectCommandBuffers is enabled (paired with whole so sizeof(pbase_key) stays 8-byte aligned with zero padding)
@interface PbaseBuild : NSObject { @public dispatch_group_t done, looked; id<MTLRenderPipelineState> ps, found; NSError *error; int compiled, archived, found_arch; } @end
@interface ArchPlan : NSObject { @public NSString *dir, *gpu, *bundle; NSArray<NSString *> *parts, *prewarm, *run; } @end
enum { ARCH_FLUSH_INTERVAL_S = 10 };
enum { SER_WAIT_MS = 2000, SER_TOOL_WAIT_MS = 120000 };
enum { ARCH_PERIOD_MAX = 2000 };
enum { ARCH_SER_BATCH = TARGET_OS_OSX ? 4 : 1 };
enum { FN_BUSY_MAX = 256, FN_WAIT_MS = 2000 };
enum ArchFlush { ARCH_FLUSH_NORMAL, ARCH_FLUSH_NOW, ARCH_FLUSH_TIMER, ARCH_FLUSH_FULL };
#define PSO_PEND_MAX 384
enum { PSO_PEND_ACTIVE = 2, PSO_PREDICT_BUDGET = 2 };
@interface PsoPredictBudget : NSObject { @public unsigned admitted; } @end
typedef struct { int p, n; uint64_t k[3]; } PreLater;
enum { PRE_PROBE = 16 };
@interface WarmTask : NSObject { @public int kind, stage; NSString *key, *vkey, *fkey, *tkey; NSMutableArray<NSData *> *rs; } @end
@interface WarmLoad : NSObject { @public dispatch_group_t done; id shader; } @end
typedef struct { uint64_t k2, k3; } warm_key_pair_t;
@interface WarmKeyRec : NSObject {
    @public
    uint8_t env_hash[32], file_hash[32];
    uint32_t lines, rps, cps, mps, skip_fz, skip_stale, arch_hits, n_keys, non_arch_bytes;
    NSData *keys, *non_arch_text;
} @end
#define WARM_PAIR_WINDOW 512
@interface WarmSeen : NSObject {
    @public
    NSMutableSet<NSString *> *seen_c, *stale;
    NSMutableSet<NSData *> *seen_k;
    NSMutableDictionary<NSString *, NSMutableSet<NSData *> *> *seen_mesh;
} @end
@interface WarmLater : NSObject { @public int kind, vd, need_compact, fn, count_done; uint64_t fk[3]; MTL4PipelineDescriptor *desc; NSString *err_ctx; } @end
typedef struct {
    long done0, total;
    uint64_t t0, built0, arch0, reused0, spec0;
    uint64_t shaders0, rps0, cps0, hits0, comp0;
    int workers, shown;
} warm_prog_t;
@interface Mtl4Export : NSObject {
@public
    NSMutableDictionary<NSString *, NSDictionary *> *libs_map, *lfns_map, *sfns_map;
    NSMutableArray<NSDictionary *> *libs_arr, *lfns_arr, *sfns_arr, *pipelines;
    NSMutableSet<NSString *> *seen;
    NSUInteger n_render, n_mesh, n_compute, n_skipped;
}
@end
@interface WarmScanFile : NSObject {
    @public
    NSData *file_hash;
    NSArray<WarmTask *> *tasks;
    long lines, skipped;
    uint32_t skip_stale;
} @end

// ---------- Exported globals ----------
extern NSMutableArray<WarmItem *> *g_warm_items;
extern os_unfair_lock g_warm_lock;
extern _Atomic int g_warm_ready;
extern uint64_t g_warm_t0;
extern _Atomic int g_warm_running;
extern _Atomic int g_warm_bg;
extern _Atomic int g_warm_stop;
extern _Atomic uint64_t g_warm_shaders, g_warm_rps, g_warm_mps, g_warm_cps, g_warm_skip_fz, g_warm_skip_stale;
extern _Atomic int g_warm_compile_only;
extern _Atomic uint64_t g_warm_arch_hits, g_warm_compiled;
extern _Atomic int g_gmem_need_radix;
extern _Atomic uint64_t g_mtk_arch, g_mtk_built, g_mtk_dev;
extern uint64_t g_warm_claim_shaders, g_warm_claim_rps, g_warm_claim_cps;
extern FILE *g_pso_user;
extern int g_pso_user_checked;
extern _Atomic int g_warm_capped;
extern _Atomic int g_warm_budget_stop;
extern int g_pre_tool;
extern nvn_hmap g_pso;
extern nvn_hmap g_pso_evict, g_pso_warm;
extern nvn_hmap g_pso_fail;
extern const char g_tf_mark, g_amp_mark, g_discard_mark;
extern char g_geo_mark;
extern const char g_fsp_mark;
extern id<MTL4Compiler> g_comp4;
extern NSArray<id<MTL4Archive>> *g_arch4, *g_arch4p;
extern NSString *g_arch_dir;
extern int g_compact_enabled;
extern _Atomic int g_compact_bases;
extern _Atomic uint64_t g_compact_ns;
extern NSArray<NSString *> *g_compact_files;
extern _Atomic int g_compacted;
extern unsigned char *g_compact_state;
extern _Atomic int g_compact_periods, g_compact_closed, g_compact_bad, g_compact_harvests;
extern dispatch_queue_t g_arch_q;
extern _Atomic int g_arch_new, g_arch_new_vd, g_arch_sched;
extern _Atomic uint64_t g_arch_deaths;
extern _Atomic uint64_t g_arch_discarded;
extern os_unfair_lock g_pkg_lock;
extern NSMutableDictionary<NSNumber *, ArchPkgItem *> *g_pkg_items;
extern int g_arch_pkg_max_retries;
extern int g_pkg_last_requested, g_pkg_last_published, g_pkg_last_recovered, g_pkg_last_missing_lost, g_pkg_last_missing_died, g_pkg_last_rejected, g_pkg_last_rounds;
extern nvn_hmap g_arch_ix;
extern nvn_hmap g_arch_ix3;
extern NSArray<id<MTL4Archive>> *g_arch_ixf, *g_arch_run;
extern NSMutableSet<NSString *> *g_arch_opened;
extern _Atomic uint64_t g_arch_asks;
extern _Atomic uint64_t g_arch_hit_comp_n, g_arch_hit_comp_ns, g_arch_hit_unopen_n, g_arch_hit_unopen_ns, g_arch_hit_dir_n, g_arch_hit_dir_ns;
extern char g_arch_use_tag;
extern NSArray<ArchUse *> *g_arch_use;
extern _Atomic int g_sweep_warm, g_sweep_pairs;
extern char g_arch_compat_tag;
extern ArchEpoch *g_ep;
extern os_unfair_lock g_ep_lock;
extern _Atomic int g_arch_cap;
extern dispatch_group_t g_arch_pending;
extern _Atomic uint64_t g_pb_built, g_pb_archived, g_pb_reused, g_pb_spec, g_pb_legacy, g_pb_base_ns;
extern _Atomic uint64_t g_pt_hit_n, g_pt_hit_ns, g_pt_miss_n, g_pt_miss_ns, g_pt_spec_ns, g_pt_comp_ns, g_pt_pred_n, g_pt_pred_ns, g_pp_done_n;
extern nvn_hmap g_pbase;
extern nvn_hmap g_pbase_arch;
extern nvn_hmap g_pbase_warm;
extern nvn_hmap g_pbase_trimmed;
extern _Atomic uint32_t g_pbase_arch_n;
extern nvn_hmap g_pbase_miss;
extern nvn_hmap g_pbase_pending;
extern os_unfair_lock g_pbase_lock;
extern NSArray<id<MTL4Archive>> *g_arch_bundles;
extern NSString *g_bundle_dir;
extern int g_arch_bundle_whole;
extern int g_pre_tool, g_pre_export;
extern NSString *g_pre_out;
extern NSUInteger g_prewarm_files;
extern NSMutableArray<id<MTL4Archive>> *g_prewarm_open;
extern pthread_mutex_t g_ser_mu;
extern int g_ser_compiles, g_ser_plain, g_ser_want;
extern int g_ser_wait_ms, g_ser_tool_wait_ms;
extern int g_arch_period_max;
extern int g_arch_ser_batch;
extern _Atomic uint64_t g_arch_flush_gen;
extern NSMutableArray<ArchEpoch *> *g_arch_batch;
extern _Atomic int g_arch_cap_off;
extern int g_fn_wait_ms, g_fn_guard;
extern pthread_mutex_t g_fn_mu;
extern int g_fn_nbusy;
extern _Atomic int g_fn_waits, g_fn_plain;
extern nvn_hmap g_sparse_bad;
extern id<MTL4Compiler> g_arch_warm_comp;
extern _Atomic uint64_t g_cps_arch, g_cps_run, g_cps_built, g_cps_look_ns, g_cps_build_ns;
extern int g_arch_trim;
extern int g_pso_whole;
extern _Atomic int g_spec_own;
extern int g_sb_flip;
extern pso_pend_ent g_pp[PSO_PEND_MAX];
extern pthread_mutex_t g_pp_mu;
extern pthread_cond_t g_pp_cv;
extern uint64_t g_pp_submit_mark, g_pp_taken, g_pp_stolen;
extern _Atomic uint64_t g_pp_kicked;
extern _Atomic uint64_t g_pp_admit;
extern _Atomic uint64_t g_bgl_n, g_bgl_done, g_bgl_found, g_bgl_ns;
extern uint64_t g_pw_n[5], g_pw_ns[5];
extern const char *const g_pw_why[5];
extern nvn_hmap g_demand_rec;
extern nvn_hmap g_pso_hy;
extern nvn_hmap g_pso_hy_evict, g_pso_hy_warm;
extern int g_pso_pull;
extern _Atomic uint64_t g_hy_draws, g_hy_made, g_hy_none, g_hy_kicked, g_hy_ns;
extern nvn_hmap g_pso_pull_fail;
extern _Atomic int g_pre_running, g_pre_flushing;
extern _Atomic int g_pre_next, g_pre_done, g_pre_built, g_pre_archived, g_pre_skipped, g_pre_failed;
extern int g_pre_tail_ms;
extern _Atomic int g_pre_known_n;
extern _Atomic int g_pre_deferred;
extern _Atomic int g_pre_nolib;
extern NSMutableDictionary *g_warm_dict;
extern _Atomic long g_warm_done;
extern _Atomic uint64_t g_warm_avail_floor, g_warm_mp0, g_warm_avail_next_ns;
extern _Atomic int g_warm_budget_active, g_warm_mp_level;

// ---------- Exported functions ----------
id<MTLComputePipelineState> dev_cps(id<MTLFunction> f, NSError **out);
id<MTLRenderPipelineState> dev_rps(MTLRenderPipelineDescriptor *d, NSError **out);
id<MTLRenderPipelineState> dev_mps(MTLMeshRenderPipelineDescriptor *d, NSError **out);
id<MTLFunction> dev_fn(id<MTLLibrary> lib, NSString *name, MTLFunctionConstantValues *cv, NSError **out);
id<MTLLibrary> dev_lib_opts(NSString *source, MTLCompileOptions *options, NSError **out);
id<MTLLibrary> dev_lib(NSString *source, NSError **out);
id<MTLLibrary> host_lib_from(id<MTL4Compiler> compiler, const char *name, NSError **out);
id<MTLLibrary> host_lib(const char *name, NSError **e);
int pf_is_float(MTLPixelFormat f);
void pso_record(const char *fmt, ...);
void pso_seen_reset(void);
NSString *pso_manifest_read(NSString *path);
void pso_user_record(const char *fmt, ...);
int vattr_bytes(int f);
MTLVertexFormat vfmt_for_ct(MTLVertexFormat f, int ct, int nvn_fmt);
MTLVertexFormat vfmt(int f);
MTLBlendFactor bfac(int f);
int blend_zero_src1(int f);
int blend_is_src1(int f);
int blend_reads_src1(blend_st b);
int mtl_bfac_is_src1(MTLBlendFactor f);
int pso_desc_has_src1_mrt(MTLRenderPipelineDescriptor *d);
int pso_reads_src1(const pso_key *k, int merged);
int pso_key_keeps_src1_mrt(const pso_key *k, NvShader *fs);
void pso_key_drop_mrt_for_dual(pso_key *k);
blend_st adv_blend(blend_st b);
MTLBlendOperation bop(int e);
void pso_retire_obj(id obj);
uint32_t pso_gen_drain_warm(nvn_hmap *warm, nvn_hmap *trimmed, void (*retire)(id), NSMutableArray *drop);
uint32_t pso_gen_rotate(nvn_hmap *hot, nvn_hmap *evict, nvn_hmap *warm, nvn_hmap *trimmed, void (*retire)(id), NSMutableArray *drop);
int pso_cls_cfmt(const uint32_t cfmt[8], NvShader *fs, uint32_t *cls);
int pso_cls(const pso_key *k, NvShader *fs, uint32_t *cls);
int bz_on(void);
uint32_t bz_word_for(const uint32_t cfmt[8], const uint8_t *lm, uint32_t blend_en, const blend_st blend[8]);
int rop_on(void);
int rop_f16_need(void);
uint32_t rop_class(MTLPixelFormat f);
uint32_t rop_word_for(const uint32_t cfmt[8], const uint8_t *lm, uint32_t blend_en, const blend_st blend[8], int logic);
MTLRenderPipelineDescriptor *pso_desc(const pso_key *k, NvShader *vs, NvShader *fs_, id<MTLFunction> fsfn_, int merged);
int pso4_on(void);
NSString *arch_compact_marker(void);
NSString *arch_os_build(void);
NSString *arch_compact_stamp(void);
NSString *arch_trim_marker(void);
NSString *arch_trim_stamp(void);
int arch_compact_allowed(void);
uint64_t arch_key(MTL4PipelineDescriptor *d);
uint64_t arch_key3(MTL4PipelineDescriptor *d);
NSString *arch_keys_path(NSString *archive);
int arch_keys_write(NSString *path, NSData *keys, int complete);
NSData *arch_keys_read_ver(NSString *path, int *complete, int *ver);
NSData *arch_keys_read(NSString *path, int *complete);
int arch_is_indexed(id<MTL4Archive> a);
void arch_path_gone(id<MTL4Archive> a);
NSString *arch_compat_path(void);
void arch_compat_load(void);
void arch_compat_attach(id<MTL4Archive> a, NSString *name, uint64_t size, int trusted);
int arch_prep_desc(MTL4PipelineDescriptor *d, id<MTLFunction> __strong keep[3]);
int arch_has_kind(id<MTL4Archive> a, uint8_t want);
id<MTL4Archive> arch_index_find(MTL4PipelineDescriptor *d, uint64_t *key_out);
id arch_lookup(MTL4PipelineDescriptor *d, int plain, int *from_run);
int fd_sparse_off_true(MTL4FunctionDescriptor *fd);
MTL4PipelineDescriptor *mtl4_desc_sparse_off_false(MTL4PipelineDescriptor *d);
id arch_lookup_sparse_ex(MTL4PipelineDescriptor *d, int plain, int *from_run, int *from_bundle, MTL4PipelineDescriptor **fb_used);
int arch_file_check(NSString *path, arch_reads *rd);
int arch_file_ok(NSString *path);
id<MTL4Archive> arch_open(NSString *path, NSError **err);
ArchPlan *arch_plan(NSString *device);
int arch_part_number(NSString *name, NSString *pre, long *nn_out, long *mm_out);
NSUInteger arch_bundle_index(id<MTL4Archive> a, NSString *name, uint64_t fsz, NSData *keys, int ver);
void pso_bundle_open(NSMutableArray<id<MTL4Archive>> *archp, ArchPlan *plan);
id<MTLRenderPipelineState> bundle_render(MTL4RenderPipelineDescriptor *d);
id<MTLComputePipelineState> bundle_compute(MTL4ComputePipelineDescriptor *d);
void pso_bundle_open_prewarm(NSMutableArray<id<MTL4Archive>> *arch, ArchPlan *plan);
ArchEpoch *ep_new(void);
ArchEpoch *ep_enter(void);
void ep_leave(ArchEpoch *ep);
void ser_compile_begin(void);
void plain_compile_begin(void);
void ser_compile_end(void);
void plain_compile_end(void);
int ser_begin(void);
void ser_end(void);
int arch_tier(NSString *path);
NSString *arch_compact_low_path(void);
NSSet<NSString *> *arch_compact_low_load(void);
void arch_compact_low_save(NSArray<NSString *> *names);
void arch_compact_pick(NSArray<NSString *> *paths);
int arch_compact_takes(id<MTL4Archive> a);
void arch_sweep(void);
int arch_capturing(void);
int err_compiler_died(NSError *e);
void arch_died(NSError *e);
id<MTLRenderPipelineState> plain_rps(MTL4PipelineDescriptor *d, NSError **out);
int fn_ids(MTL4PipelineDescriptor *d, uint64_t k[3]);
int fn_busy(const uint64_t *k, int n);
int fn_claim(const uint64_t *k, int n, int wait_ms);
void fn_release(const uint64_t *k, int n);
int fn_wait_ms(void);
void arch_pkg_reset(void);
id<MTLRenderPipelineState> arch_capture_try(MTL4PipelineDescriptor *d, NSError **e, int vd, int *captured, int wait_ms, int *busy);
id<MTLRenderPipelineState> arch_capture(MTL4PipelineDescriptor *d, NSError **e, int vd, int *captured);
id<MTLComputePipelineState> arch_capture_cs(MTL4ComputePipelineDescriptor *d, NSError **e, int *captured);
int sparse_stage_known_bad(MTL4FunctionDescriptor *f0, MTL4FunctionDescriptor *f1, MTL4FunctionDescriptor *f2);
void sparse_stage_mark_bad(MTL4FunctionDescriptor *f0, MTL4FunctionDescriptor *f1, MTL4FunctionDescriptor *f2);
int sparse_desc_known_bad(MTL4PipelineDescriptor *d);
void sparse_desc_mark_bad(MTL4PipelineDescriptor *d);
id<MTLRenderPipelineState> arch_capture_sparse(MTL4PipelineDescriptor *d, NSError **e, int vd, int *captured);
void arch_warm_one(id<MTL4Archive> a, ArchCompat *c);
void arch_warm_kick(id<MTL4Archive> a, ArchCompat *c, int hi);
void arch_warm_drain(void);
void pso4_init(void);
int pso4_compiler(void);
dispatch_queue_t arch_harvest_q(void);
void arch_harvest(MTL4PipelineDescriptor *d, int compact);
long arch_harvest_wait(dispatch_time_t until);
int fd_host_fc(MTL4FunctionDescriptor *fd);
id<MTLComputePipelineState> cps_new_b_sb(id<MTLFunction> f, int off, uint32_t sb_mask, NSError **e, int *archived_out);
id<MTLComputePipelineState> cps_new_b(id<MTLFunction> f, int off, NSError **e);
id<MTLComputePipelineState> cps_new(id<MTLFunction> f, NSError **e);
id<MTLComputePipelineState> cps_new_rt_vft(NvShader *shader, NSString *name, NSArray *visNames, NSIndexSet *want, NSMutableArray *binsCache, id<MTLComputePipelineState> __strong *baseCpsIO, id<MTLVisibleFunctionTable> __strong *outVft, NSError **error);
int arch_trim_on(void);
void arch_batch_begin(void);
void arch_batch_end(void);
int arch_hand_over(ArchEpoch *only, enum ArchFlush mode);
void arch_flush(void);
void arch_flush_wait(void);
void arch_compact_finish(void);
void pso_col4(MTL4RenderPipelineColorAttachmentDescriptor *a, MTLRenderPipelineColorAttachmentDescriptor *c);
MTL4RenderPipelineDescriptor *pso_desc4(MTLRenderPipelineDescriptor *d, int unspec, uint64_t off);
int pso_whole_on(void);
int pso_whole_direct(MTLRenderPipelineDescriptor *d);
void pbase_key_of_sb(MTLRenderPipelineDescriptor *d, uint64_t off, sb_pair sb, pbase_key *k);
void pbase_key_of(MTLRenderPipelineDescriptor *d, uint64_t off, pbase_key *k);
id<MTLRenderPipelineState> pso_build_dev_sb(MTLRenderPipelineDescriptor *d, uint64_t off, sb_pair sb, NSError **e);
id<MTLRenderPipelineState> pso_build_dev(MTLRenderPipelineDescriptor *d, uint64_t off, NSError **e);
MTL4RenderPipelineDescriptor *spec_desc(id base, _Atomic int *own);
int pso_desc_formats_valid(MTLRenderPipelineDescriptor *d, int *bad_slot, uint32_t *bad_fmt);
id<MTLRenderPipelineState> pso_build_ex_sb(MTLRenderPipelineDescriptor *d, uint64_t off, sb_pair sb, NSError **e, int compile, int *archived_out);
id<MTLRenderPipelineState> pso_build_ex_a(MTLRenderPipelineDescriptor *d, uint64_t off, NSError **e, int compile, int *archived_out);
id<MTLRenderPipelineState> pso_build_ex(MTLRenderPipelineDescriptor *d, uint64_t off, NSError **e, int compile);
id<MTLRenderPipelineState> pso_build(MTLRenderPipelineDescriptor *d, uint64_t off, NSError **e);
int sb_fits_mode(void);
id<MTLComputePipelineState> geo_pso_for(NvShader *sh, const char *label, uint32_t min_threads, int sticky_fail);
int pso_predict_due(int fresh);
int pso_pend_find(const pso_key *k);
dispatch_queue_t pp_bg_queue(void);
int pso_pend_slot(const pso_key *k, int spec, uint32_t *gen);
void pso_pend_start(int slot, uint32_t gen, MTLRenderPipelineDescriptor *d, uint64_t off, dispatch_queue_t q);
int pso_pend_kick_d(const pso_key *k, MTLRenderPipelineDescriptor *d, int spec, PsoPredictBudget *budget);
int pso_pend_kick(const pso_key *k, NvShader *vs, NvShader *fs, PsoPredictBudget *budget);
int pso_pend_kick_next(const pso_key *k, NvShader *vs, NvShader *fs);
void demand_record(const pso_key *k, NvShader *vs, NvShader *fs);
int pso_pend_demand_d(const pso_key *k, MTLRenderPipelineDescriptor *d, NvShader *fs);
int pso_pend_demand(const pso_key *k, NvShader *vs, NvShader *fs);
id<MTLRenderPipelineState> pso_pend_take_a(const pso_key *k, int *archived_out);
id<MTLRenderPipelineState> pso_pend_take(const pso_key *k);
int pso_pend_try_a(const pso_key *k, id<MTLRenderPipelineState> *out, int *archived_out);
int hybrid_on(void);
MTLRenderPipelineDescriptor *pso_desc_pull(const pso_key *k, NvShader *vs, NvShader *fs);
void hy_base_kick_sb(MTLRenderPipelineDescriptor *d, uint64_t off, sb_pair sb);
id<MTLRenderPipelineState> hybrid_get(const pso_key *k, NvShader *vs, NvShader *fs);
id<MTLRenderPipelineState> pull_pso(const pso_key *k, NvShader *vs, NvShader *fs);
int pre_lib_absent(NSString *key, NSString *suffix);
MTL4FunctionDescriptor *pre_fn(id<MTLLibrary> lib, NSString *name);
NSDictionary *pre_json(NSString *key);
MTL4RenderPipelineDescriptor *pre_desc(NSString *vk, NSString *fk, int zero);
NSString *pre_stamp(NSString *txt, int zero);
NSString *pre_pair_key(NSString *vk, NSString *fk);
void pre_parse_into(NSString *txt, NSMutableArray<NSArray<NSString *> *> *pairs, NSMutableSet<NSString *> *seen);
NSArray<NSArray<NSString *> *> *pre_parse(NSString *txt);
NSArray<NSArray<NSString *> *> *pre_parse_files(NSArray<NSString *> *texts);
int pso_bundle_covers(NSArray<NSArray<NSString *> *> *pairs, NSString *want, int zero, NSString *rest);
int compile_tasks(void);
NSArray<NSNumber *> *pre_order(NSArray<NSArray<NSString *> *> *pairs);
int pso_prebuild(int threads, int wait, dispatch_qos_class_t qos);
const char *pso_fout_hint(NvShader *fs, const uint32_t cfmt[8], char *b, size_t n);
uint64_t warm_mac_avail_bytes(uint64_t limit, uint64_t footprint, uint64_t gpu_alloc);
uint64_t warm_avail_bytes(void);
int warm_skip_community(uint64_t working_set, int comp4, uint32_t arch_ix_n, int has_user, NSUInteger prewarm_files, int pre_tool, int compacting, int explicit_max, int explicit_manifest);
NSArray<NSString *> *warm_filter_paths(NSArray<NSString *> *paths, NSString *user_path, int skip_community, int *skipped_out);
uint64_t pbase_trim_archived(void);
long warm_max_lines(void);
uint64_t warm_budget_floor(uint64_t avail0, int is_ios);
void warm_budget_begin(int active);
int warm_budget_exceeded(void);
int arch_index_has(MTL4PipelineDescriptor *d, int plain, int *need_compact, uint64_t *key_out);
int arch_index_has_sparse(MTL4PipelineDescriptor *d, int plain, int *need_compact, uint64_t *key_out, MTL4PipelineDescriptor **fb_used);
int warm_keys_env_hash(uint8_t out[32]);
NSMutableArray<WarmKeyRec *> *warm_keys_load(void);
void warm_load_begin(void);
NvShader *warm_shader(NSString *key, int stage);
void warm_enqueue(WarmItem *item);
NSArray<WarmTask *> *warm_parse_datas(NSArray<NSData *> *datas, NSArray<NSString *> *labels, long max_lines, long *lines, long *skipped);
NSArray<WarmTask *> *warm_parse_cap(NSArray<NSString *> *paths, long max_lines, long *lines, long *skipped);
NSArray<WarmTask *> *warm_parse(NSArray<NSString *> *paths, long *lines);
void warm_compile_capture(int kind, MTL4PipelineDescriptor *d, int vd, int need_compact, NSString *err_ctx, int allow_defer);
void warm_task(WarmTask *t);
void warm_finish(void);
int prepare_on(void);
NSArray<WarmTask *> *warm_order(NSArray<WarmTask *> *tasks);
void warm_prepare(NSArray<WarmTask *> *tasks, long lines);
void arch_adopt_files(int prebuilt_only);
void arch_adopt_prebuilt(void);
void prepare_prebuild(void);
NSArray<NSString *> *warm_paths(const char *e);
int pre_bundle_out(NSString *out, long lines);
NSArray<NSDictionary *> *mtl4_export_colors(MTL4RenderPipelineColorAttachmentDescriptorArray *ca, int *ok);
int mtl4_export_add(Mtl4Export *ex, MTL4PipelineDescriptor *d);
NSArray<MTL4PipelineDescriptor *> *pre_export_task(WarmTask *t);
void warm_start(void);
void mtl_hybrid_stats(uint64_t *draws, uint64_t *made, uint64_t *none);
void mtl_pso_line(char *o, size_t n);
void mtl_warm_stop(void);
int mtl_warm_wait(int timeout_ms);
int mtl_pso_prebuild_tool(void);
void front_progress(const char *title, long done, long total);

// ---------- Inline fast-path helpers ----------
static inline void *pso_gen_peek(const nvn_hmap *hot, const nvn_hmap *warm, const void *k) {
    void *v = nvn_hm_get(hot, k);
    return v ? v : nvn_hm_get(warm, k);
}
static inline void *pso_gen_get_ex(nvn_hmap *hot, nvn_hmap *evict, nvn_hmap *warm, const void *k, int *evictable_out) {
    void *v = nvn_hm_get(hot, k);
    if (__builtin_expect(v != NULL, 1)) {
        if (evictable_out) *evictable_out = nvn_hm_get(evict, k) != NULL;
        return v;
    }
    v = nvn_hm_del(warm, k);
    if (v) {
        void *old = nvn_hm_put(hot, k, v);
        if (old) CFRelease(old);
        nvn_hm_put(evict, k, (void *)1);
        if (evictable_out) *evictable_out = 1;
        return v;
    }
    if (evictable_out) *evictable_out = 0;
    return NULL;
}
static inline void *pso_gen_get(nvn_hmap *hot, nvn_hmap *evict, nvn_hmap *warm, const void *k) {
    return pso_gen_get_ex(hot, evict, warm, k, NULL);
}
static inline void pso_gen_put(nvn_hmap *hot, nvn_hmap *evict, nvn_hmap *warm, const void *k, __unsafe_unretained id o, int evictable) {
    if (!o) return;
    hm_del_id(warm, k);
    hm_put_id(hot, k, o);
    if (evictable) nvn_hm_put(evict, k, (void *)1);
    else nvn_hm_del(evict, k);
}
static inline MTLColorWriteMask mtl_color_write_mask(MTLPixelFormat pf, uint32_t m) {
    if (pf == MTLPixelFormatRGB9E5Float) return (m & 0x7) ? MTLColorWriteMaskAll : MTLColorWriteMaskNone;
    return (MTLColorWriteMask)((m & 1 ? MTLColorWriteMaskRed : 0) | (m & 2 ? MTLColorWriteMaskGreen : 0) |
                               (m & 4 ? MTLColorWriteMaskBlue : 0) | (m & 8 ? MTLColorWriteMaskAlpha : 0));
}
static inline uint64_t pso_off(const pso_key *k, __unsafe_unretained NvShader *fs, int merged) {
    __unsafe_unretained NvShader *vs = (__bridge NvShader *)k->vs;
    uint32_t mask = (k->border ? 0u : FN_OFF_BORDER) | (k->bias_clamp && vs && vs->depth_zero ? FN_OFF_BIAS_Z0 : 0u) |
                    (k->pool_mark_off ? FN_OFF_POOL_MARK : 0u) | (k->sparse ? 0u : FN_OFF_SPARSE) | (k->sb_checked ? 0u : FN_OFF_SB) | (k->gmem_wide ? FN_OFF_GMEM_WIDE : 0u);
    if (!fs || k->bias_clamp || !fs->has_bz) return mask;
    const uint8_t *lm = merged ? k->lmap : NULL;
    uint32_t bz = bz_word_for(k->cfmt, lm, k->blend_en, k->blend);
    uint32_t rop = rop_word_for(k->cfmt, lm, k->blend_en, k->blend, k->logic != 0);
    if (fs->rf.color_known) {
        uint32_t bm = 0, rm = 0;
        for (int l = 0; l < 8; l++) if (fs->rf.color_mask >> l & 1) {
            bm |= ((1u << DMSH_BLEND_ZERO_BITS) - 1u) << (DMSH_BLEND_ZERO_BITS * l);
            rm |= ((1u << DMSH_BLEND_ROUND_BITS) - 1u) << (DMSH_BLEND_ROUND_BITS * l);
        }
        bz &= bm; rop &= rm;
    }
    return fn_off_blend(mask, bz, rop);
}
static inline int sb_fits_elig3(__unsafe_unretained NvShader *a, __unsafe_unretained NvShader *b, __unsafe_unretained NvShader *c) {
    return (a && a->rf.sblen_fits) || (b && b->rf.sblen_fits) || (c && c->rf.sblen_fits);
}
static inline uint8_t sb_checked_need3(__unsafe_unretained NvShader *a, __unsafe_unretained NvShader *b, __unsafe_unretained NvShader *c) {
    if (!sb_fits_elig3(a, b, c)) return 0;   // no stage declares dm_sb_fits: keep canonical 0
    if (!nvn_pso_sw_on(sb_fits_mode())) return 255;  // DM_NVN_SB_FITS=0: keep every length-table test (dm_sb_fits = 0u)
    unsigned n = (a && a->rf.sblen_fits ? (unsigned)__builtin_popcount(atomic_load_explicit(&a->sb_live, memory_order_acquire)) : 0u) +
                 (b && b->rf.sblen_fits ? (unsigned)__builtin_popcount(atomic_load_explicit(&b->sb_live, memory_order_acquire)) : 0u) +
                 (c && c->rf.sblen_fits ? (unsigned)__builtin_popcount(atomic_load_explicit(&c->sb_live, memory_order_acquire)) : 0u);
    return (uint8_t)(n > 254u ? 254u : n);
}
static inline uint8_t sb_checked_need(__unsafe_unretained NvShader *vs, __unsafe_unretained NvShader *fs) {
    return sb_checked_need3(NULL, vs, fs);
}
static inline uint32_t sb_mask_for(__unsafe_unretained NvShader *sh, uint8_t sb_checked) {
    if (sb_checked == 0) return 0xFFFFFFFFu;
    if (sb_checked == 255) return 0u;
    if (!sh || !sh->rf.sblen_fits) return 0xFFFFFFFFu;
    return ~atomic_load_explicit(&sh->sb_live, memory_order_acquire);
}
static inline sb_pair sb_pair_of(const pso_key *k, __unsafe_unretained NvShader *vs, __unsafe_unretained NvShader *fs) {
    return (sb_pair){sb_mask_for(vs, k->sb_checked), sb_mask_for(fs, k->sb_checked)};
}
static inline uint32_t cps_sb_mask(__unsafe_unretained NvShader *cs) {
    if (!cs || !cs->rf.sblen_fits) return 0xFFFFFFFFu;
    if (!nvn_pso_sw_on(sb_fits_mode())) return 0u;
    return ~atomic_load_explicit(&cs->sb_live, memory_order_acquire);
}
static inline int cps_off(__unsafe_unretained NvShader *cs, int border, int pmark, int sparse) {
    return (border ? 0 : FN_OFF_BORDER) | (pmark && cs->rf.tex_pool ? FN_OFF_POOL_MARK : 0) | (sparse ? 0 : FN_OFF_SPARSE) | (cps_sb_mask(cs) == 0xFFFFFFFFu ? FN_OFF_SB : 0) | (atomic_load_explicit(&g_gmem_need_radix, memory_order_relaxed) ? FN_OFF_GMEM_WIDE : 0);
}
