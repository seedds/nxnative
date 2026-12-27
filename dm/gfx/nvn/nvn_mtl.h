// Metal execution layer of the NVN null device (C interface): memory pool = zero-copy MTLBuffer, submit = MTLCommandBuffer, sync = MTLSharedEvent.
// Ordering convention (to avoid repeating the GO_MAP_SHARE corrupted-picture mistake of the x86 route): every visible effect of "GPU completion" (sync object ready, event values, counters)
// happens only after the Metal command buffer has actually completed; CPU-side waits look only at the completed value of the MTLSharedEvent.
#pragma once
#include <stdint.h>
#include <stddef.h>

void mtl_init(void);
void mtl_vbuf_stats(uint64_t *resolve, uint64_t *reuse, uint64_t *set, uint64_t *skip, uint64_t *copies, uint64_t *copy_bytes);
void mtl_set_depth_zero(int on);          // NVN depth mode: 1 = near is 0 (D3D / Metal), 0 = near is -w (GL, NVN's default); picks the vertex shaders' entry point (see shader_load in nvn_mtl.m)
void mtl_device_reset_depth(void);        // Reset depth mode to NVN's default (near = -w) and clear the per-device loaded-vertex counter on nvnDeviceInitialize
void mtl_set_origin_lower_left(int on);   // NVN window origin: 1 = lower left (GL, NVN's default), 0 = upper left (D3D / Metal); see nvn_mtl.m
void mtl_set_queue_origin_lower_left(int on); // Raster flip captured at NVN queue creation; selected under the submit lock.
void bf_want_note(const char *key);

// Memory pool: [mem, mem+size) is expanded outward to page boundaries to build a zero-copy buffer; look up the buffer and offset by GPU address (= CPU address)
void mtl_pool_add(const void *mem, uint64_t size);
void mtl_pool_add_flags(const void *mem, uint64_t size, uint32_t flags);
void mtl_pool_addressed(const void *mem, uint64_t size);   // the game holds a GPU address in this range, so raw global memory may reach it
void mtl_pool_unaddress(const void *mem, uint64_t size);   // a virtual reservation is munmapped: drop stale addressed ranges before the OS reuses the VA
void mtl_pool_del(const void *mem);
void mtl_pool_replace(const void *const *del, int ndel, const void *const *add, const uint64_t *size, int nadd);   // in one step for every lookup (a sparse pool's runs, hle_nvn.c vrun_set)
void mtl_vbuf_add(const void *buf_obj, const void *pool, const void *mem, uint64_t size);   // live NVNbuffer in a virtual pool (bounds MTL_LEN_UNKNOWN and admits its segments to gmem_map)
void mtl_vbuf_del(const void *buf_obj);
void mtl_vbuf_drop_pool(const void *pool);
void mtl_vbuf_drop_range(const void *mem, uint64_t size);
#define MTL_BIG_POOL_MIN (256u << 20)
void mtl_bbuf_add(const void *buf_obj, const void *pool, const void *mem, uint64_t size);   // live NVNbuffer in a BIG_MIN ordinary pool (bounds MTL_LEN_UNKNOWN without locking g_mu)
void mtl_bbuf_del(const void *buf_obj);
void mtl_bbuf_drop_pool(const void *pool);
void mtl_vtex_drop_pool(const void *pool);
void mtl_vtouch_add(const void *mem, uint64_t size);   // GPU-buffer touch (gmem_discover, TextureGetTextureAddress on linear/CPU-visible, or first ordinary-pool NVNbuffer)
void mtl_sparse_alias_delta(int delta);   // active sparse virtual pools with mapped runs (resource_vis MTL4VisibilityOptionResourceAlias)
void dm_gfx_addr_note(uint64_t a, char *note, size_t n);   // what the graphics layer knows of an address (the crash dump, red lines)
// memory pool Finalize: evict the textures built on this pool (pool object address) from the storage-sharing table
void mtl_alias_drop_pool(const void *pool);
void mtl_alias_drop_range(const void *pool, const void *base, uint64_t off, uint64_t size);
// physical memory pool Finalize: the shared placement sparse tiles of its memory go back once no texture maps them (sp_release)
void mtl_sp_phys_gone(const void *mem, uint64_t size);
// Explicit length sentinel for lookups whose extent is not known on the CPU (indirect index buffers, address-bound storage buffers).
// Known 0- and 1-byte lookups stay bounded and never promote a chunked large pool to a whole-pool buffer.
#define MTL_LEN_UNKNOWN UINT64_MAX
int mtl_addr(uint64_t addr, uint64_t len, void **buf, uint64_t *off);   // 1 on success; buf is a (__bridge) id<MTLBuffer>
int mtl_addr_known(uint64_t addr, uint64_t len);   // 1 when the range lies in one memory pool (as mtl_addr finds it); does not make the pool resident
int mtl_pool_span(uint64_t addr, uint64_t *lo, uint64_t *hi);   // guest range [lo, hi) of the pool holding addr, making no buffer or chunk

// Submit-time uniform snapshots (DM_NVN_UB_SNAP): small CPU-written uniform ranges copied once at submit into pooled GPU buffers.
int mtl_ub_snap_mode(void);
typedef struct mtl_ubq mtl_ubq;
mtl_ubq *mtl_ubq_begin(void);
void mtl_ubq_take(mtl_ubq *t, uint64_t addr, uint64_t size);
void mtl_ubq_seal(mtl_ubq *t);
void mtl_ubq_set(mtl_ubq *t);
void mtl_ubq_release(mtl_ubq *t, uint64_t fence);

// Submit-time buffer-to-texture snapshots (DM_NVN_B2T_SNAP): CPU-written upload sources copied once at submit into pooled GPU buffers.
int mtl_b2t_snap_on(void);
typedef struct mtl_b2tq mtl_b2tq;
mtl_b2tq *mtl_b2tq_begin(void);
void mtl_b2tq_take(mtl_b2tq *t, const void *copy_rec, uint32_t rec_size, uint32_t rec_off);
void mtl_b2tq_seal(mtl_b2tq *t);
void mtl_b2tq_set(mtl_b2tq *t, const uint8_t *cmd_base);
void mtl_b2tq_release(mtl_b2tq *t, uint64_t fence);

// Submit-time compute storage-buffer snapshots (DM_NVN_SB_SNAP): CPU-written read-only compute storage ranges copied once at submit into pooled GPU buffers.
int mtl_sb_snap_on(void);
uint32_t mtl_cs_ro_mask(uint64_t serial);
void mtl_cs_sb_masks(uint64_t serial, uint32_t *ro, uint32_t *wr);
typedef struct mtl_sbq mtl_sbq;
mtl_sbq *mtl_sbq_begin(void);
void mtl_sbq_take(mtl_sbq *t, uint64_t addr, uint64_t size);
void mtl_sbq_seal(mtl_sbq *t);
void mtl_sbq_set(mtl_sbq *t);
void mtl_sbq_release(mtl_sbq *t, uint64_t fence);

typedef struct {
    uint32_t pso, cps, shaders, dss;
    uint32_t view_nonnull, view_slots, live_tex, sview_nonnull;
    uint32_t pools;
    uint64_t pool_adds;
    uint32_t c1_bufs; uint64_t c1_alloc, c1_data;   // Shader c1 constant segment: buffer count (4 MiB banks, dedicated 64 KiB slices inside them), allocated bytes, actual bytes
} mtl_res_count;
void mtl_res_counts(uint32_t tick, const char *why);   // Print one line of resource counts (the host calls it per tick / event, see dm_res_report_register in dm.h)
void mtl_res_snapshot(mtl_res_count *out);

// One submit: begin -> several operations -> commit (returns the fence value at which this submit completes)
void mtl_prepare(void);                                // the first submission's prepare step (prewarm, pipeline prebuild): no GPU work, called outside the graphics gate
void mtl_sub_begin(void);
void mtl_sub_ready(uint64_t guest_ns);   // the guest ns the submission being encoded was ready to run: its submit, or a wait it held for passing (counter timestamps: sub_place)
void mtl_queue_activate(uint64_t serial);              // submit lock held: restore this queue's persistent GPU state
void mtl_queue_forget(uint64_t serial);                // finalize: discard its state, including guest object pointers
void mtl_dlss_forget(uint64_t serial);                 // nvnDlssNetworkFinalize: retire the network's cached MetalFX scalers on the replay thread
void mtl_sub_copy(uint64_t src, uint64_t dst, uint64_t n);               // Buffer copy in GPU ordering
void mtl_sub_event(volatile uint32_t *val, uint32_t mode, uint32_t v);   // Write the event value after completion (0 write / 1 add)
void mtl_sub_counter(uint64_t addr, uint32_t type);                       // Write the counter record after completion
void mtl_sub_report_value(uint64_t addr, uint32_t v);                     // Write a 16-byte NVNcounterData { (uint64_t)v, timestamp } after completion
uint64_t mtl_sub_commit(void);
int mtl_sub_can_coalesce(int has_write);               // whether another queued NQ_COMMANDS node can continue the open Metal submission without breaking ordering or submission-start syncs
void mtl_sub_coalesce_step(void);                      // advance per-submit encode caches before executing a coalesced NQ_COMMANDS node
uint64_t mtl_reg_gen_now(void);                        // current descriptor/pool registration generation (g_reg_gen)
void mtl_sub_set_reg_gen(uint64_t rg);                 // freeze submission registration floor during nq_worker replay (0 = live)

uint64_t mtl_completed_fence(void);                 // Completed physical submissions, including CPU-visible post effects
uint64_t mtl_last_fence(void);                       // Fence value of the most recent submit (0 = never submitted)
uint64_t mtl_active_fence(void);                     // Highest committed or currently encoding submission fence
uint64_t mtl_gpu_write_fence_since(uint64_t lo, uint64_t len, uint64_t since);   // Highest GPU-write fence > since overlapping [lo, lo+len) (UINT64_MAX if queued in open CB; submit thread only)
int mtl_gpu_write_pending_range(uint64_t lo, uint64_t len);   // 1 when a queued or in-flight GPU write overlaps [lo, lo+len) (conservative off submit thread)
void mtl_gpu_write_wait_fence(uint64_t fence);       // Wait for a fence from mtl_gpu_write_fence_since (UINT64_MAX = flush/wait open CB)
enum { POOL_STATS = 14 };
void mtl_pool_stats(uint64_t s[POOL_STATS]);              // the pool tables' counts for the power line (nvn_mtl.m mtl_pool_stats)
int mtl_wait(uint64_t fence, uint64_t timeout_ns);   // Returns 1 when the GPU has completed up to fence, 0 on timeout
int mtl_wait_acq(uint64_t fence, uint64_t timeout_ns);   // the same for a sync WindowAcquireTexture handed out (its own line in the wait ledger, DM_NVN_WAITS)
void mtl_finish(void);                               // Wait for all submitted commands to complete
void mtl_drain(void);                                // Wait for all commands on the queue (including presents) to complete: submit an empty command buffer and wait for it
void mtl_set_present_suspended(int on);              // Stop admitting display work while the graphics gate is closed
void mtl_drop_queued_presents(void);                 // Release queued frames without waiting for the GPU
void mtl_suspend_drain(void);                        // Wait for existing work only, on the suspend worker
void mtl_arch_save(int wait_ms, int ending);         // The pipeline archive's unwritten captures, written now even during the prewarm (going to the background, quitting); ending: the process ends after waiting up to wait_ms
enum { MTL_QUIT_ARCH_MS = 10000 };   // what quitting gives the archive's write (atexit; the graceful exit: dm.h DM_QUIT_ARCH_MS, the same): a file of 900 bases took 1.8-4 s on Macs
void mtl_warm_stop(void);   // the process is ending: the pipeline prewarm takes no more lines, and what it has not built is left to the next start (no compiles beside the archive's write)
// External producers (the Vulkan layer, dm/gfx/vk): the shared Metal device; a serial for one of their textures; present it once their event reaches ev_val (ticket for mtl_present_wait)
void *mtl_device(void);
void *mtl_device_classic(void);   // the same for a layer that draws only on classic queues: a device without Metal 4 (a virtual Mac) starts too, and its presents are dropped
void *mtl_nvn_event(void);
void mtl_wait_gl_event(void *event, uint64_t value);
void *dm_gl_event(void);
void *dm_gl_retain_texture_2d(uint32_t name);
void *dm_gl_sync_publish(uint64_t serial, int from_nvn);
int dm_gl_sync_serial(const void *sync, uint64_t *serial, int *from_nvn);
int dm_gl_wait_serial(uint64_t serial, uint64_t timeout_ns);
int mtl_depth_bounds_hw(void);   // the depth bounds test is enabled (DM_NVN_DEPTH_BOUNDS != 0) and the GPU supports it (Apple10 and later), asked once with one log line
uint64_t mtl_ext_tex(void *tex);
// The producer is done with one (a swap chain destroyed, a window surface replaced) and has waited for its presents' tickets (mtl_present_wait): the serial goes now, and the
// texture leaves the residency set and the present path's references once every present committed so far has completed on the GPU. Each mtl_ext_tex takes one of these
void mtl_ext_tex_release(uint64_t serial);
uint64_t mtl_present_ext(uint64_t serial, double period, void *ev, uint64_t ev_val, const int crop[4], int origin_ll);   // crop: x, y, w, h of the texture to show (NULL = all of it)
void mtl_present_layer(uint32_t w, uint32_t h);   // a sized vi layer (hle_vi.c): the picture's shape instead of the display's 16:9
void mtl_set_fstep_fine(int on);                   // late frames at a 30 fps cap's hold 2 are shown on the 60 Hz link at frame latency 2 (hle_nvn.c fstep_tick)
void mtl_set_vrr_fps(int fps);                     // active Switch 2 VRR rate from vi::SetLayerExtendedSwapInterval (0 = none; hle_nvn.c)
void mtl_set_present_cap_fps(int fps);             // active host frame-rate cap (0 = uncapped; hle_nvn.c)
void mtl_present_edr(float potential, float live);   // the screen's EDR headroom, the most it can show and what it shows now (front ends; DM_HDR's layer and vi peak). Any thread
#define MTL_HDR_PAPER_WHITE 203   // nits: BT.2408's reference white, the paper white vi reports and the HDR present's EDR 1.0
// HDR modes (DM_HDR: 0 Off, 1 BT.2446, 2 Game's HDR), for a front end's menu. Any thread
int mtl_hdr_requested(void);                                         // DM_HDR as the host reads it now
void mtl_hdr_set_requested(int mode);                                // change the HDR mode while the game runs (0..2, anything else is 0); avoids runtime setenv
int mtl_hdr_game_native(void);                                       // the game can render HDR itself: its modules import nn::vi::QueryDisplayHdrStatus
int mtl_hdr_mode_shown(int requested, int game_native);              // the mode that runs: Game's HDR for a game without HDR is BT.2446
int mtl_hdr_mode_allowed(int mode, int game_native, int screen_edr); // Off always; the HDR modes on a screen with EDR headroom, Game's HDR for a game with HDR
int mtl_hdr_mode_next(int shown, int game_native, int screen_edr);  // the next allowed mode after shown (a cycling shortcut)
int mtl_hdr_vi(uint16_t *peak);   // vi::QueryDisplayHdrStatus (hle_vi.c): 1 = HDR output with that peak in nits (DM_HDR=2 on a screen with EDR headroom), 0 = SDR
int mtl_hdr_vi_answer(void);   // the last answer mtl_hdr_vi gave the game, taken on the game's thread when it queues a present (nvn_queue_present, mtl_present_ext)
// Screen filter (DM_PRESENT_FILTER), applied in the present pass across NVN, Vulkan, and OpenGL. Any thread
enum {
    MTL_PRESENT_FILTER_OFF = 0,
    MTL_PRESENT_FILTER_SHARP,
    MTL_PRESENT_FILTER_CAS,
    MTL_PRESENT_FILTER_CRT,
    MTL_PRESENT_FILTER_CRT_FLAT,
    MTL_PRESENT_FILTER_LCD,
    MTL_PRESENT_FILTER_DMG,
    MTL_PRESENT_FILTER_GBA,
    MTL_PRESENT_FILTER_VHS,
    MTL_PRESENT_FILTER_VIBRANCE,
    MTL_PRESENT_FILTER_WARM,
    MTL_PRESENT_FILTER_MONO,
    MTL_PRESENT_FILTER_N
};
int mtl_present_filter_count(void);                  // number of screen filter presets (MTL_PRESENT_FILTER_N)
int mtl_present_filter_parse(const char *s);         // case-insensitive key -> mode, or -1 if unknown
const char *mtl_present_filter_key(int mode);        // canonical key string for mode (out-of-range clamps to "off")
const char *mtl_present_filter_label(int mode);      // UI display label for mode
int mtl_present_filter_get(void);                    // active mode (reads DM_PRESENT_FILTER once until overridden)
void mtl_present_filter_set(int mode);               // change mode while the game runs (0..MTL_PRESENT_FILTER_N-1, else Off)
int mtl_present_filter_next(int mode);               // next mode in cycle (wraps to Off)
void mtl_present_wait(uint64_t ticket);   // as in nvn_obj.h: wait until that present has been handed to the GPU
int mtl_present_texture_ready(uint64_t ticket, uint64_t copy);   // non-blocking readiness check (copy == 0 checks ticket only)
int mtl_present_wait_timeout(uint64_t ticket, uint64_t timeout_ns);   // bounded ticket wait: 1 ready, 0 timed out
void mtl_present_wait_texture(uint64_t ticket, uint64_t copy);   // the next acquire of a presented texture, or a queue finish: with a snapshot (copy, from mtl_present) its copy has run on the GPU, else as mtl_present_wait
