// Layer 2: Shader maps, packed library I/O, reflection/specialization, c1 constant banks,
// depth-mode tracking, side libraries (typed/alpha/logic/pull/vin/bias-clamp/bf), and builtins.
// Depends only on Layer 0 (nvn_device.h), Layer 1 (nvn_mem.h), and shared data/ABI headers.
// Higher-layer callbacks (prewarm start, Metal 4 compiler presence, serialized Metal compile/host_lib)
// are injected downward via nvn_shader_set_runtime_hooks().
#pragma once
#import <Metal/Metal.h>
#import <Foundation/Foundation.h>
#include <mach/mach.h>
#include <os/lock.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdint.h>
#include <sys/mman.h>
#import "nvn_device.h"
#import "nvn_mem.h"
#include "nvn_mtl.h"
#include "nvn_obj.h"
#include "nvn_refl.h"
#include "dmsh_abi.h"
#include "msl_image.h"
#include "nvn_geometry.h"

// Downward hooks from Layers 3-4 (registered at startup by nvn_mtl.m; optional for standalone tests).
typedef struct {
    void (*warm_start)(void);
    int (*has_pso4_compiler)(void);
    id<MTLFunction> (*dev_fn)(id<MTLLibrary> lib, NSString *name, MTLFunctionConstantValues *cv, NSError **out);
    id<MTLLibrary> (*compile_source)(NSString *source, MTLCompileOptions *options, NSError **out);
    id<MTLLibrary> (*host_lib)(const char *name, NSError **out);
} nvn_shader_hooks;
void nvn_shader_set_runtime_hooks(const nvn_shader_hooks *hooks);

// Testable low-level mapping / VM-query hooks for shader library I/O (NULL entries call the OS directly).
typedef struct {
    void *(*mmap_fn)(void *, size_t, int, int, int, off_t);
    int (*munmap_fn)(void *, size_t);
    dispatch_data_t (*data_create_fn)(const void *, size_t, dispatch_queue_t, dispatch_block_t);
    dispatch_data_t (*data_subrange_fn)(dispatch_data_t, size_t, size_t);
    kern_return_t (*task_info_fn)(task_name_t, task_flavor_t, task_info_t, mach_msg_type_number_t *);
    kern_return_t (*vm_region_fn)(vm_map_t, vm_address_t *, vm_size_t *, natural_t *, vm_region_recurse_info_t, mach_msg_type_number_t *);
} nvn_shader_io_ops;
void nvn_shader_set_io_ops(const nvn_shader_io_ops *ops);

// ---------- Missing / bf_want shader key lists ----------
typedef struct {
    const char *env;
    pthread_mutex_t mu, append_mu;
    uint64_t *tab;
    size_t n, cap;
    int has0, loaded, torn, warned;
} want_list;
#define WANT_LIST(name) {name, PTHREAD_MUTEX_INITIALIZER, PTHREAD_MUTEX_INITIALIZER}
extern want_list g_bf_want, g_missing_want;
void want_note(want_list *w, const char *key);
void shader_missing_note(const char *key);

// ---------- c1 constant banks & cb_extent ----------
#define C1_BANK_SIZE (4u << 20)
#define C1_DECL_SIZE (64u << 10)
extern size_t g_c1_alloc_bytes, g_c1_data_bytes;
extern uint64_t g_c1_count;
extern NSMutableSet<NSString *> *g_c1_full;
extern int g_c1_full_valid;
extern NSDictionary<NSString *, NSString *> *g_cb_ext;
void c1_stats(uint32_t *bufs, uint64_t *alloc_bytes, uint64_t *data_bytes);

// ---------- Packed shader library image & I/O ----------
extern _Atomic uint64_t g_lib_data_n, g_lib_data_bytes, g_lib_data_fails, g_lib_data_fail_bytes;
#define MSL_MAX_SIBS 15
#define MSL_MAX_LIBS (1 + MSL_MAX_SIBS)
typedef struct {
    _Atomic(romfs_img *) img;
    pthread_mutex_t lock;
    _Atomic int whole_state;
    const uint8_t *base;
    size_t len;
} msl_img_slot_t;
extern msl_img_slot_t g_msl_slots[MSL_MAX_LIBS];
#define g_msl_img_whole_state (g_msl_slots[0].whole_state)

const img_ent *msl_image_file(NSString *path, romfs_img **img);
void msl_image_reset(void);
NSData *msl_data(NSString *path);
int arch_vm_room(uint64_t *free_bytes, uint64_t *largest);

// ---------- Shader map & sibling libraries ----------
@interface MslSibLib : NSObject { @public
    int program;
    uint8_t slot_idx;
    NSString *shmap_path, *msl_dir;
    pthread_mutex_t tables_lock;
    _Atomic int tables_loaded;
    int c1_full_valid;
    NSMutableSet<NSString *> *c1_full;
    NSDictionary<NSString *, NSString *> *cb_ext;
}
@end

extern NSMutableDictionary<NSString *, NSString *> *g_shmap;
extern NSMutableDictionary<NSString *, NSString *> *g_shmap_tbl_owner;
extern NSMutableSet<NSString *> *g_up_keys;
extern NSString *g_shmap_path, *g_msl_dir;
extern NSMutableArray<MslSibLib *> *g_sib_libs;
extern NSMutableDictionary<NSString *, NSNumber *> *g_shlib;

NSString *shmap_stage_only(NSString *key);
uint8_t msl_lib_index(NSString *pc);
NSString *msl_dir_at(uint8_t idx);
void shmap_read_once(void);
void shmap_load(void);
BOOL table_head_ok(NSString *head, NSString *want);
NSUInteger shmap_parse_bytes(const char *buf, size_t len, uint8_t lib_idx);
NSUInteger shmap_parse_lines(NSString *txt, uint8_t lib_idx);
void msl_sib_tables_load(MslSibLib *s);
void shmap_add_sibling_cb(int idx, const char *row, void *ctx);

// Mac development live shader translator (nvn_live.inc)
void shader_live_configure(void);
int shader_live_active(void);
void shader_live_compile(NSString *key, const NVNshaderData *sd);

// ---------- NvShader / NvBfFn / NvProg ----------
typedef struct {
    uint64_t sbufu_addr[8], sbufu_len[8];   // last writable SBUFU/SBUFQ/linear-IMG ranges for sbw_note replay on block reuse/patch
    uint64_t sbufp_addr[8], sbufp_len[8];   // last writable SBUFP ranges for sbw_note replay on block reuse/patch
    uint8_t sbufp_reg[8];
} sh_ab_rw;

enum { SH_HU_MAX = 255 };
typedef struct {
    uint64_t id, first_ugen, tb2_gen;
    uint64_t match_ugen, match_dgen, match_rcg, match_ubdv, match_pgen, match_sgen;
    int match_np;
    uint8_t n, stage, valid, match_res;
    uint8_t *bix;
    uint64_t val[];
} sh_hu_snap;

@interface NvShader : NSObject { @public
    id<MTLFunction> fn, tf_fn, discard_fn, geo_fn, early_fn;
    NSString *u_name; id<MTLLibrary> ulib; NSMutableDictionary *ufn;   // u_name: the typed-output entry point (dmsh_entry.py fs_uint), nil when the shader has none; in the side library <key>_bx when u_side, else in its own (ulib: that library, loaded on first need when u_side; ulib_state as afn_state); ufn: it specialized per pipeline's target classes, alpha test, logic operation, dual-source blending and depth-output stripping (typed_fn); u_alpha / u_logic / u_dual / u_depth: it holds those four (the reflection's entry_u_alpha, entry_u_logic, entry_u_dual, entry_u_depth)
    id<MTLLibrary> xlib;   // the side library <key>_bx, loaded once on first need (bx_lib) for at_fn, lo_fn and typed_fn
    id<MTLArgumentEncoder> ae;   // unused by loaded shaders (shader_load_z validates layout with a temporary encoder); kept for synthetic unit-test shaders
    NSUInteger arg_len;
    const char *builtin;
    uint64_t logged;
    id<MTLBuffer> c1buf; uint64_t c1_gpu; size_t c1off;
    NSDictionary *rtMetadata;   // immutable RT runtime/catalog JSON, present only for the universal RT library
    id<MTLFunction> mesh_obj;   // a mesh shader with no task: the object function that launches its workgroups in blocks of DMSH_MESH_GRID (dmsh_meshstage.py main0_o)
    id<MTLComputePipelineState> geo_pso;
    uint64_t loop_sub, loop_gpu; _Atomic int loop_reported;   // this submission's per-kernel cap-hit state; feedback logs at most once per loaded kernel
    int16_t *geo_slot;   // a lean passthrough kernel (dmsh_geometry.lean): capture word -> record slot (-1: not read)
    NvShader *geo_lean_v[5];   // a geometry shader's lean kernels by input topology (looked up once)
    NvShader *geo_bg_v[5], *geo_bgv_v;   // its kernels by input topology (_bg<n>) and its reader (_bgv), looked up once (bit 7: the reader)
    NSMutableDictionary *geo_mesh;   // a vertex shader's mesh entries by lean kernel key (geo_mesh_fn; NSNull: none)
    uint32_t *cb_ext;   // 16 uniform read-extent entries when cb_extent.tsv bounds this shader (NULL otherwise)
    uint8_t *lists_buf, *buf_idx, *tex_idx, *dsr_idx;   // compact per-shader buffer/texture/draw_samples_rt binding index lists (sh_lists_make)
    uint64_t dsr_c_pass, dsr_c_rtver, dsr_c_rg, dsr_c_sg, dsr_c_sgl, dsr_c_pg, dsr_c_pgen, dsr_c_rcg, dsr_c_ubdv, dsr_c_agen, dsr_c_ugen, dsr_c_huid; int dsr_c_flags, dsr_c_tb, dsr_c_np, dsr_c_nu;   // per-shader negative cache for draw_samples_rt
    uint64_t ubdt_agen, ubdt_fgen;   // per-shader negative cache for ubd_conflict_textures (no bound buffer texture at g_args_gen[st] and g_fbc_gen)
    uint64_t ubsc_ver, ubsc_sgen, ubsc_agen, ubsc_ugen, ubsc_fgen;   // per-shader negative cache for ubd_conflict_sh (no deferred-update hit at g_ubd_ver and sparse gen)
    uint64_t fbd_agen, fbd_fgen, fbd_dser, fbd_ugen, fbd_rcg, fbd_ubdv, fbd_pgen, fbd_huid; int fbd_np, fbd_tb;   // per-shader negative cache for fb_depth_rule (no depth-attachment read at g_args_gen[1], g_fbc_gen, R.rt.depth->serial, and TEXU UBOs)
    uint64_t fb_c_pass, fb_c_setrt, fb_c_agen, fb_c_fgen, fb_c_spass, fb_c_ugen, fb_c_rcg, fb_c_ubdv, fb_c_pgen, fb_c_huid; int fb_c_np, fb_c_tb;   // per-shader negative fast path for fb_prepare within an open pass
    uint64_t lc_c_gen, lc_c_rg, lc_c_agen, lc_c_ugen, lc_c_huid, lc_c_rcg, lc_c_ubdv, lc_c_pgen, lc_c_sgen; int lc_c_np, lc_c_tb; uint8_t lc_c_st;   // per-shader negative cache for lc_resolve_stage_ex (no overlap with g_lc)
    uint64_t cbs_seen;   // the command buffer that listed this shader last (cbs_note)
    sh_ab_rw *ab_rw;     // lazily allocated only for shaders that record writable SBUFU/SBUFQ/SBUFP/linear-IMG ranges for sbw_note replay
    sh_hu_snap *ab_hu_snap;   // lazily allocated handle-UBO word snapshot for content-verified reuse when handle-bearing UBOs move addresses
    uint64_t ab_hu_dgen, ab_hu_pgen;   // g_hu_gen and pool_gen_cur() when the shader's last full encode read its ab_hu_mask handles
    uint8_t *ab_drv0_cpu; uint64_t ab_drv0_epoch;   // last graphics c0 driver-constant block for base-instance patching in encode_args_patch_cb
    uint64_t ab_cbs_gen, ab_cbs_epoch;   // g_cbsize_gen and g_arena_epoch when the shader's last CBSIZE slot was written
    uint32_t *ab_sblen_cpu; uint64_t ab_sblen_epoch;   // sblen snapshot for g_args_geo_only patching
    uint64_t ab_sbuf_epoch, ab_sbuf_gen;   // epoch nonzero when this block names a sparse storage page table
    uint64_t vc_vgen;   // vconv_bind negative memo
    // The argument buffer encoded last time, borrowed from its arena: valid while ab_epoch == g_arena_epoch (and ab_pass when feedback/htab requires it). Keeping it here strongly would pin retired arenas for shaders no longer drawn.
    __unsafe_unretained id<MTLBuffer> ab_buf; uint8_t *ab_cpu; uint64_t ab_gpu; size_t ab_off; uint64_t ab_pass, ab_epoch, ab_ubs_gen, ab_cbgen, ab_push_gen; uint64_t ab_pgen, ab_gen, ab_bind_gen, ab_other_gen, ab_tgen, ab_sgen, ab_sbgen, ab_ugen, ab_asgen, ab_igen, ab_mtk_c0_gpu;
    id<MTLLibrary> bflib; NSMutableArray *bffn;   // bflib: the readable-tile version <key>_bf (state as afn_state), bffn: its functions specialized by their numbers (NvBfFn, bf_fn)
    uint64_t mis[4];   // mis: texture slots 0-255 already reported for a type mismatch (tex_mis_note)
    NSString *ventry; id<MTLFunction> vfn;
    NSString *pentry, *wlentry, *vinentry;   // a vertex shader's entry point in its pulling library, that library's wide-line one, and its entry point in the shadow-input library, as the reflection names them (side_entry); nil: ventry's name (a layer entry point)
    id<MTLFunction> pfn, wlfn;   // wlfn: the wide-line entry of the pulling library (wlentry, dmsh_pull.py; nvn_wline.inc), nil when it has none
    NSString *bcentry, *bcventry; id<MTLLibrary> bdlib; id<MTLFunction> bcfn, bcvfn;   // <key>_bd bias-clamp side library (DM_NVN_BIAS_CLAMP)
    id<MTLLibrary> alib; id<MTLFunction> afn;
    id<MTLLibrary> llib; NSMutableDictionary<NSNumber *, id<MTLFunction>> *lfn;
    id<MTLLibrary> pv_lib, pvm_lib; id<MTLFunction> pvm_fn;   // pv_lib / pvm_lib: pre-Apple10 LDTRAM fallback (<key>_bpv / <key>_bm, nvn_pv_mesh.inc)
    nvn_refl rf;
    _Atomic uint32_t sb_live;   // per-binding bitmask of bounded storage slots (bit min(sbx-1, 31)) that saw a non-fitting / partially-mapped binding (sb_note / sb_note_addr): those slots keep their length-table tests while fitted slots still drop them
    uint32_t sb_ro, geo_pso_sb, has_mem_w_sbro;
    uint32_t geo_vertices, geo_invocations, geo_output, geo_stride, geo_index_stride, geo_words;
    uint32_t tess_out_cp, tess_in_bytes, tess_md, tess_mask;   // a hull / domain shader rewritten for replay (dmsh_tess.py, nvn_tess.inc); tess_md / tess_mask: declared mode bits & presence mask (dmsh_tess.mode_bits_mask)
    uint32_t cbs_runs, ab_binst, vs_dev_gen;
    uint32_t ab_mtk_dim[3], ab_cs_dim[3];
    uint16_t ub_fix_words[16];   // fixed-offset CBUF bindings with 4*fixw > 256: reflected word count (<= 16384), converted to bytes on the padding path
    uint16_t tf_stride[4];
    uint16_t mesh_threads, mesh_payload;   // an NVN2 task (1) or mesh (2) shader's workgroup threads and payload bytes (dmsh_meshstage.py)
    uint16_t dsr_ubo_mask, fb_texu_mask, ab_hu_mask, ab_cb_mask;
    int16_t lists_nb;   // rf.nb it was made for + 1, 0 = not made
    char key[24];
    uint8_t ubd_nu, ubd_ix[23];   // rf.b indices that read a uniform slot (ubd_conflict_ubo); 0 unbuilt, 1..24 = n + 1, 0xff overflow (full stage scan)
    uint8_t ab_sp_tex_ix[24], ab_sp_sampt_ix[24], ab_sp_samp_ix[16], ab_sp_ssbo_ix[16];
    uint8_t ab_push_aid[4], ab_push_sbufq_ix[24];
    uint8_t ab_np, ab_ix[23], ab_pool_ix[8], ab_cb_bix[16], ab_gnp, ab_gix[23];   // rf.b indices for encode_args_patch_cb, encode_args_patch_pool, and g_args_geo_only patching
    int8_t stage, layer_out, viewport_mask, gs_loc, lay_loc;   // gs_loc / lay_loc: -1 = none
    int8_t u_side, ulib_state, u_alpha, u_logic, u_dual, u_depth;
    int8_t xlib_state, early_read_only;
    int8_t geo_pso_failed, cps_failed, cps_died_retries, tess_ok;   // cps_failed: the dispatch pipeline was refused, repeatedly lost the compiler service, or cannot run the shader's local size
    int8_t bflib_state, vfn_state, pfn_state, has_pull, bdlib_state, has_bc, afn_state, has_alpha, has_bz, lfn_state, has_logic, pv_lib_state, pvm_state, pvm_z;
    uint8_t mesh_kind, mesh_notask, geo_lean_tried, geo_bg_tried;
    uint8_t up_mfx, up_color;   // game upscaler compute shader state (up_mfx_wanted / up_mfx_color)
    uint8_t buf_n, tex_n, dsr_n, has_unk_buf, dsr_ubo_bad, fb_texu_ok, ubsc_use_env, fb_c_cmask, fb_c_has_depth;
    uint8_t ab_cbuf_only, ab_hu_ok, ab_pool_ok, ab_pool_n, ad_sh_flags, ab_sbufu_rw_n, ab_no_rmu, ab_used_sbq, ab_sblen_skipped, ab_uses_push;
    uint8_t ab_sp_ok, ab_sp_tex_n, ab_sp_sampt_n, ab_sp_samp_n, ab_sp_ssbo_n, ab_sbufp_rw_n, ab_sbufp_rw_over;
    uint8_t ab_push_ok, ab_push_n, ab_push_sbufq_n, ab_push_sblen_aid, ab_drv0_samples;
    uint8_t ab_has_cbsize, ab_cb_other, ab_cb_direct, ab_cbs_aid, ab_gmem_aid, ab_drv0_aid, ab_drv2_aid, ab_sblen_aid, ab_sblen_ok;
    uint8_t bd_sampu, vc_tf, vc_any, depth_zero, msl_lib, noop_depth, c1_zero, geo_pso_gwide, ub_fix_init, ub_fix_n, has_mem_w;
    uint8_t ub_fix_reg[16], ub_fix_short256[16];   // slot index and max short size in 256-byte blocks ((4*words - 1) >> 8, 1..255)
    char gs_comp, lay_comp;
}
- (instancetype)initCompact;
@end

static inline NSUInteger shader_arg_len(__unsafe_unretained NvShader *sh) {
    if (!sh) return 0;
    if (sh->arg_len) return sh->arg_len;
    if (sh->ae) { sh->arg_len = sh->ae.encodedLength; return sh->arg_len; }
    int max_aid = -1;
    for (int i = 0; i < sh->rf.nb; i++) {
        int a = sh->rf.b[i].aid + (sh->rf.b[i].n ? sh->rf.b[i].n - 1 : 0);
        if (a > max_aid) max_aid = a;
    }
    sh->arg_len = max_aid >= 0 ? 8ul * (NSUInteger)(max_aid + 1) : 0;
    return sh->arg_len;
}

void c1_store(NvShader *o);
static inline void c1_ensure(__unsafe_unretained NvShader *o) {
    if (o && o->rf.has_c1 && !o->c1buf && !o->c1_zero) c1_store(o);
}

typedef struct { int8_t fx[32]; uint8_t fbmask, lmap[8]; } bf_key;
@interface NvBfFn : NSObject { @public bf_key k; id<MTLFunction> fn; } @end

@class NvRayProgram;
enum { PROG_ST_MESH = 1u << 6, PROG_ST_UNKNOWN = 1u << 7 };   // NvProg.stages: bits 0..5 = sh[0..5] (loaded or not), PROG_ST_MESH = NVN2 mesh in slot 4, PROG_ST_UNKNOWN = any stage unresolved
@interface NvProg : NSObject { @public NvShader *sh[6]; char gs_miss[17]; NvProg *tess_raster; NvProg *geo_raster, *geo_lean_raster; NvRayProgram *raytracing; int8_t c_sw, c_iw, c_img; uint8_t stages, cs_ro_pub, ad_built, ad_lw, ad_lbl; uint16_t ad_ltex, ad_ltex_slot; void *pso_c_ps; uint64_t pso_c_stgen, pso_c_pass; uint16_t pso_c_flags; } @end

extern NSMutableDictionary<NSString *, NvShader *> *g_shcache;

// ---------- Per-pipeline host function-constant specialization ----------
enum {
    FN_OFF_BORDER = 1, FN_OFF_BIAS_Z0 = 2, FN_OFF_POOL_MARK = 4, FN_OFF_SPARSE = 8, FN_OFF_SB = 16,
    FN_OFF_GMEM_WIDE = 32,
    FN_OFF_MASK = FN_OFF_BORDER | FN_OFF_BIAS_Z0 | FN_OFF_POOL_MARK | FN_OFF_SPARSE | FN_OFF_SB | FN_OFF_GMEM_WIDE,
    FN_SPEC_BZ = 64, FN_SPEC_ROP = 128,
};
static inline uint64_t fn_off_blend(uint32_t mask, uint32_t bz, uint32_t rop) {
    return ((uint64_t)mask & FN_OFF_MASK) | FN_SPEC_BZ | FN_SPEC_ROP | ((uint64_t)(bz & 0xffffu) << 8) | ((uint64_t)(rop & 0xffffffu) << 24);
}
static inline uint64_t fn_off_canon(uint64_t off) {
    uint64_t m = off & FN_OFF_MASK;
    if (off & FN_SPEC_BZ) m |= FN_SPEC_BZ | (off & (0xffffull << 8));
    if (off & FN_SPEC_ROP) m |= FN_SPEC_ROP | (off & (0xffffffull << 24));
    return m;
}
static inline uint32_t fn_off_bz(uint64_t off) { return (off & FN_SPEC_BZ) ? (uint32_t)((off >> 8) & 0xffffu) : DMSH_BLEND_FC_DYNAMIC; }
static inline uint32_t fn_off_rop(uint64_t off) { return (off & FN_SPEC_ROP) ? (uint32_t)((off >> 24) & 0xffffffu) : DMSH_BLEND_FC_DYNAMIC; }

// ---------- Library content tagging & copy/borrow mode ----------
extern char g_lib_tag, g_lib_sha256, g_lib_file;
id<MTLLibrary> lib_tag(id<MTLLibrary> lib, NSString *name);
NSString *lib_digest(const void *p, size_t n);
id<MTLLibrary> lib_tag_host(id<MTLLibrary> lib, const char *name);
id<MTLLibrary> lib_tag_bytes(id<MTLLibrary> lib, const void *p, size_t n);
id<MTLLibrary> lib_mark_file(id<MTLLibrary> lib, NSString *path);

extern _Atomic int g_lib_copy_mode;
int lib_copy_mode(void);
int lib_copy_forced(void);
int lib_borrow(void);
id<MTLLibrary> lib_from_file(NSString *path, NSError **err);

// ---------- Depth mode, function constants, Metal 4 descriptors ----------
extern _Atomic int g_depth_zero, g_vs_loaded;
extern _Atomic uint32_t g_depth_dev_gen;
static inline int stage_uses_depth(int stage) { return stage == 0 || stage == 2 || stage == 4; }
int program_depth_zero(const prog_t *p);
NSString *shcache_key(NSString *pc, int stage, int zero);

extern char g_fc_key;
NSDictionary<NSNumber *, NSArray *> *fc_lookup(MTLFunctionConstantValues *cv);
void fc_set_bool(MTLFunctionConstantValues *cv, NSUInteger idx, BOOL v);
void fc_set_int(MTLFunctionConstantValues *cv, NSUInteger idx, int v);
void fc_set_uint(MTLFunctionConstantValues *cv, NSUInteger idx, uint32_t v);
MTL4SpecializedFunctionDescriptor *fn4_spec_desc(MTL4LibraryFunctionDescriptor *ld, MTLFunctionConstantValues *cv);
id<MTLFunction> fn4_note(id<MTLFunction> f, id<MTLLibrary> lib, NSString *name, MTLFunctionConstantValues *cv);
MTL4FunctionDescriptor *fn4_of(id<MTLFunction> f);

id<MTLFunction> fn_lib_spec(id<MTLLibrary> lib, NSString *name, MTLFunctionConstantValues *cv, NSError **e);
id<MTLFunction> fn_spec(id<MTLLibrary> lib, NSString *name, MTLFunctionConstantValues *cv, NSError **e);
int mwa_on(void);
enum {
    FC_HOST_BORDER = 1u << 0, FC_HOST_BZ = 1u << 1, FC_HOST_ROP = 1u << 2,
    FC_HOST_BIAS_Z0 = 1u << 3, FC_HOST_POOL_MARK = 1u << 4, FC_HOST_SPARSE = 1u << 5,
    FC_HOST_SB_FITS = 1u << 6, FC_HOST_GMEM_WIDE = 1u << 7, FC_HOST_MWA = 1u << 8,
    FC_HOST_OTHER = 1u << 31,
};
uint32_t fc_host_mask(NSDictionary<NSString *, MTLFunctionConstant *> *fc);
void fc_set_mwa(MTLFunctionConstantValues *cv, NSDictionary *fc);
id<MTLFunction> fn_load(id<MTLLibrary> lib, NSString *name, NSError **e);
id<MTLFunction> fn_dev(id<MTLFunction> f);

@interface FnOff : NSObject { @public MTL4FunctionDescriptor *d4; MTLFunctionConstantValues *cv; id<MTLFunction> dev; int none, dev_failed; } @end
FnOff *fn_off_sb(id<MTLFunction> f, uint64_t off, uint32_t sb_mask);
FnOff *fn_off(id<MTLFunction> f, uint64_t off);
MTL4FunctionDescriptor *fn4_of_b_sb(id<MTLFunction> f, uint64_t off, uint32_t sb_mask);
MTL4FunctionDescriptor *fn4_of_b(id<MTLFunction> f, uint64_t off);
uint32_t fn_host_mask(id<MTLFunction> f);
int fn_has_pool_mark(id<MTLFunction> f);
id<MTLFunction> fn_dev_b_sb(id<MTLFunction> f, uint64_t off, uint32_t sb_mask);
id<MTLFunction> fn_dev_b(id<MTLFunction> f, uint64_t off);

// ---------- Shader loading, caching, side libraries, builtins ----------
extern uint64_t g_bp_lib_n, g_bp_lib_ns;
NSString *side_entry(id side, NSString *key, NSString *own);
NvShader *shader_load_z(NSString *pc, int stage, int layer, int zero, uint32_t dev_gen);
static inline uint64_t cb_len(NvShader *sh, int reg, uint64_t size) {
    uint32_t e = sh && sh->cb_ext && reg >= 0 && reg < 16 ? sh->cb_ext[reg] : 0;
    return e && e < size ? e : size;
}
NSString *shader_stage(NSString *key);
int stage_of(NSString *stage);
int progpf_first(NSString *pc);
NvShader *shader_load(NSString *pc, int stage, int layer);
NvShader *shader_get_z(NSString *pc, int stage, int zero);
NvShader *shader_get(NSString *pc, int stage);
NvShader *shader_get_layer(NvShader *vs);
void prog_fold_gs(NvProg *o);
int builtin_has(const char *ctl);
uint8_t prog_stage_bit(NSString *stage);
NvShader *builtin_get(const char *ctl);

int vin_cpu(void);
extern uint64_t g_vin_loaded, g_vin_failed;
id<MTLFunction> vin_fn(NvShader *vs);
void pull_load(NvShader *vs);
id<MTLFunction> pull_fn(NvShader *vs);

id<MTLFunction> side_spec(id<MTLLibrary> lib, NSString *name, uint32_t cls, int at, int lo, int du, int nd, uint32_t targets, NSError **e);
int fn_args_match(NvShader *fs, id<MTLFunction> f);
id<MTLFunction> typed_fn(NvShader *fs, uint32_t cls, int at, int lo, int du, int nd, uint32_t targets);
id<MTLFunction> at_fn(NvShader *fs, id<MTLFunction> base);
id<MTLFunction> lo_fn(NvShader *fs, id<MTLFunction> base, uint32_t targets);

extern uint64_t g_bc_loaded, g_bc_failed;
id<MTLFunction> bc_fs_fn(uint8_t mode);
id<MTLFunction> bc_vs_fn(NvShader *vs, int vin);
id<MTLFunction> bf_fn(NvShader *fs, const int *fx, uint8_t fbmask, const uint8_t *lmap);
