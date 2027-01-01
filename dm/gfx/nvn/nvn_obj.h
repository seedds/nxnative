// NVN host-side object layout and command record format: shared by hle_nvn.c (interface layer, writes) and nvn_mtl.m (Metal replay layer, reads).
// Objects are stored in place in the NVN object memory allocated by the game, with size not exceeding the reserved size in nvn.h (FITS static assertion).
// State objects (Blend / Color / ... 4–0x18 bytes) are small structs the game copies by value; their layout is packed in place with bit-fields.
#pragma once
#include <stdint.h>
#include <string.h>
#include "nvn.h"
#include "nvn_tex.h"
#include "dmsh_abi.h"   // the shader library ABI shared with the shader build (DMSH_SEPTEX_SLOT0)
#include "nvn_accel.h"
#include "nvn_raytrace.h"

#define MAGIC(a, b, c, d) ((uint32_t)(a) | (uint32_t)(b) << 8 | (uint32_t)(c) << 16 | (uint32_t)(d) << 24)
#define FITS(T, H) _Static_assert(sizeof(T) <= sizeof(H), #T " exceeds the reserved size of " #H)

typedef struct { uint32_t flags; } dev_builder_t;                       FITS(dev_builder_t, NVNdeviceBuilder);
typedef struct { uint32_t magic, flags; _Atomic uint32_t origin, depth_mode; void *dbg_cb, *dbg_data; } dev_t_;  FITS(dev_t_, NVNdevice);

// The memory sizes and flush threshold as the driver keeps them: 32-bit, 0 until set, with a flag each that a setter sets (hle_nvn.c, nvnQueueBuilderGet*MemorySize); the queue's own defaults apply at use
enum { QB_CMD, QB_COMP, QB_CTL, QB_RT, QB_FLUSH, QB_COUNT };
typedef struct { NVNdevice *dev; uint32_t flags; uint32_t sz[QB_COUNT]; uint8_t set[QB_COUNT]; void *mem; uint64_t mem_sz; } queue_builder_t;
FITS(queue_builder_t, NVNqueueBuilder);
typedef struct { uint32_t magic; NVNdevice *dev; uint64_t submits; int origin_ll; uint64_t serial; } queue_t;  FITS(queue_t, NVNqueue);

typedef struct { NVNdevice *dev; void *mem; uint64_t size; uint32_t flags; } pool_builder_t;  FITS(pool_builder_t, NVNmemoryPoolBuilder);
// A virtual pool (flags 0x200) keeps its sparse state in vp (hle_nvn.c struct vpool, NULL for an aliased one); vmode: 0 not mapped yet, 1 aliased onto one physical pool, 2 sparse;
// asked: an address that puts the pool in the raw pool table was handed out (hle_nvn.c); addr_whole / has_buf: one-shot atomic marks for ordinary pools
typedef struct { uint32_t magic, flags; uint8_t *mem; uint64_t size; struct vpool *vp; int vmode; uint8_t asked, addr_whole, has_buf; } pool_t;   FITS(pool_t, NVNmemoryPool);
_Static_assert(sizeof(pool_t) == 40, "pool_t size changed (see nvn_capture.c)");

typedef struct { const pool_t *pool; int64_t off; int32_t n, base; } dpool_t;                 // Sampler pools store the complement of their host base; a texture pool with a part range stores its number (hle_nvn.c dpool_init)
FITS(dpool_t, NVNtexturePool); FITS(dpool_t, NVNsamplerPool);

typedef struct {
    NVNdevice *dev; nvn_texdesc d; pool_t *pool; int64_t off;
    uint8_t has_layout, layout[8];
    const void *pkg_data;                // TextureBuilderSetPackagedTextureData: copied into the storage at TextureInitialize (13 Sentinels)
    uint8_t set_swz : 1, stencil : 1; uint16_t swz;   // TextureBuilderSetSwizzle: r | g << 3 | b << 6 | a << 9 (NVN and Metal channel enums have the same values: 0 zero 1 one 2 R 3 G 4 B 5 A);
                                         // stencil: TextureBuilderSetDepthStencilMode STENCIL (the texture reads the stencil of its depth-stencil storage, as a stencil-mode view does)
    uint32_t gl_name;
} tex_builder_t;                                                                             FITS(tex_builder_t, NVNtextureBuilder);
// Field order packed to 0x80: newer SDKs (SMBW, NVN 55) allocate NVNtexture as 0x80 bytes (allocated from main 0x978c3c, initialized at 0x978cd4);
// the former 0x88 wrote past the object's end and corrupted the adjacent heap block's free list. has_layout sits in the alignment gap after d, layout and serial fill up to 0x80.
typedef struct {
    // set_swz / stencil / swz (as in tex_builder_t) take the alignment gap after d; the size is still 0x80
    uint32_t magic; nvn_texdesc d; uint8_t has_layout, set_swz : 1, stencil : 1; uint16_t swz; nvn_texlayout L; uint8_t *mem; pool_t *pool; int64_t off; uint8_t layout[8];
    uint64_t serial;                     // Initialization serial: the replay layer uses it to find the MTLTexture in the host table (the game may copy the object by value, so object pointers cannot be stored)
} tex_t;                                                                                     FITS(tex_t, NVNtexture);
_Static_assert(sizeof(tex_t) <= 0x80, "tex_t exceeds the newer SDKs' NVNtexture (0x80)");
// The row stride of a LINEAR or LINEAR_RENDER_TARGET texture, which is one 2D level of rows: the explicit stride or the aligned one, as GetStorageSize counts it (nvn_tex_layout)
static inline size_t tex_linear_row(const tex_t *t) { return (size_t)(t->L.layer_size / (t->d.height ? t->d.height : 1)); }
// The newer SDK's (NVN 55, SMBW) NVNtextureView is only 16 bytes: the game keeps it in a 16-byte stack slot (main +0x5796c), and the former 28-byte record wrote out of bounds over the saved fp / lr,
//   so the function returned to 0x100000000 and crashed. Packed into 16 bytes: levels / layers / format / target + swizzle and depth-stencil mode (the last two only recorded for now)
typedef struct { uint8_t set_levels : 1, set_layers : 1, set_format : 1, set_target : 1, set_swizzle : 1, set_dsmode : 1, dsmode : 2;
                 uint8_t target, base_level, nlevels; uint16_t format, min_layer, nlayers; uint8_t swz[4]; uint16_t _rsv; } view_t;
FITS(view_t, NVNtextureView);
_Static_assert(sizeof(view_t) <= 16, "view_t exceeds the newer SDKs' NVNtextureView (16 bytes)");

// Sampler parameters (one copy shared by builder and object)
typedef struct { uint8_t minf, magf, ws, wt, wr, cmp_mode, cmp_func, reduction; float lod_min, lod_max, lod_bias, aniso, border[4]; } samp_par;   // Enum values are all < 256; reduction takes the padding byte
typedef struct { NVNdevice *dev; samp_par p; } samp_builder_t;                                FITS(samp_builder_t, NVNsamplerBuilder);
// All of the state lies from byte 8 on, and nvnSamplerInitialize writes every byte of the record (docs/reference/nvn-objects.md): games hash a sampler from byte 8 to tell samplers apart. Super Mario Odyssey's sampler cache
// (main+0x980e20) keys its entries by a CRC-16 of bytes 8-0x5f alone and reuses the ID of the entry whose CRC matches, so filter and wrap modes at bytes 4-7 made samplers that differ only in them one sampler
typedef struct { uint32_t magic, zero; samp_par p; } samp_t;                                  FITS(samp_t, NVNsampler);
_Static_assert(__builtin_offsetof(samp_t, p) == 8 && sizeof(samp_par) == 40, "sampler state from byte 8, with no padding");

// The per-stage shader keys are not kept in prog_t: the game's real NVNprogram may be smaller than the header's 0xC0 (growing prog_t corrupted the adjacent object in Mario); see prog_keys in hle_nvn.c
// The mode on SetShaders follows the program into immutable queue copies. Zero preserves the fallback for older captures.
enum { PROG_DEPTH_UNSET, PROG_DEPTH_MINUS_W, PROG_DEPTH_ZERO };
typedef struct prog_t { uint32_t magic; uint8_t nstage, depth; NVNshaderData sd[6]; uint64_t serial; } prog_t;     FITS(prog_t, NVNprogram);   // serial: table key for the replay layer's resolved result

typedef struct { uint32_t magic, fenced; uint64_t fence; } sync_t;   /* fenced 1: physical, 2: acquire, 3: owned logical receipt, 4: owned deferred acquire wait */ FITS(sync_t, NVNsync);
enum { NVN_SYNC_GL = 5, NVN_SYNC_RECORDED = 6 };   // 5: GL shared-event serial; 6: CommandBufferFenceSync recorded, not yet submitted to a queue
typedef struct { const pool_t *pool; int64_t off; } ev_builder_t;                             FITS(ev_builder_t, NVNeventBuilder);
typedef struct { uint32_t magic; volatile uint32_t *val; const pool_t *pool; int64_t off; } ev_t; FITS(ev_t, NVNevent);   // pool / off: EventGetMemoryPool / Offset

// nactive: SetNumActiveTextures, the first textures AcquireTexture hands out (0 = all of them)
typedef struct { NVNdevice *dev; void *native; int32_t ntex, interval; NVNtexture *tex[4]; int32_t nactive; } win_builder_t;
FITS(win_builder_t, NVNwindowBuilder);
// avail[i]: time at which swapchain image i can be acquired again (ns, monotonic clock) = its display time + one present period; pace: target time of this window's present pacer
typedef struct { uint32_t magic; int32_t origin_ll, ntex, interval; uint8_t lru[4]; int32_t crop[4], offscreen; NVNtexture *tex[4]; uint64_t presents, avail[4], pace, ticket[4], next_ticket[4]; int32_t nactive, follow, last_pres; void *pending_acq; } win_t;   // origin_ll: flip at window creation, or -1 without a builder device; lru: texture indices from least to most recently acquired; ticket[i]: receipt of the most recent present of image i; next_ticket[i]: receipt of the first present after image i's most recent present (Horizon returns image i once that successor present has run); last_pres: idx + 1 of the most recent present (0 = none); nactive as in win_builder_t; follow: see nvn_pace_follow; pending_acq: deferred acquire wait not yet consumed
FITS(win_t, NVNwindow);

// Command buffer: commands are written into the command memory given by the game (AddCommandMemory), and the list that strings a recording's pieces together into its control memory
// (AddControlMemory), as in NVN; the handle is the address of that list (ctl_e below). When either runs out, the game is called back for more memory
typedef struct {
    uint32_t magic, recording;
    uint8_t *cur;                        // Write pointer of the current command memory segment
    uint64_t nvn_flag10;
                                         // +0x10 is left to the game: its inlined NVN header code writes byte 1 here after AddCommandMemory and before BeginRecording / CallCommands (an internal flag of real NVN; main+0x4da5c, main+0xb8dec etc.).
                                         // This used to be the low byte of end: rewritten to 01 it cut the segment end by up to 254 bytes, and SMBW's material setup handles (512-byte blocks at minimum) kept overflowing into host segments at the iPhone's addresses
    uint8_t *end;                        // End of the current command memory segment
    uint8_t *begin;                      // First record of this recording; recording 2 = not written yet
    PFNNVNCOMMANDBUFFERMEMORYCALLBACKPROC cb; void *cb_data;
    NVNdevice *dev;
    uint64_t used;                       // Record bytes written since the game last added command memory, across recordings and host segments (returned by GetCommandMemoryUsed)
    int64_t copy_row, copy_image;        // SetCopyRowStride / SetCopyImageStride: state of the command buffer, written into each buffer <-> texture copy (p_copy_strides), not recorded
    size_t cmd_size;                     // GetCommandMemorySize: the bytes the game last passed to AddCommandMemory, as in NVN; a host-lent segment leaves it (see there)
    uint8_t *ctl_mem;                    // The control memory block the game last added (aligned to 8), or a host-lent one when the game gave none (hle_nvn.c ctl_put)
    uint32_t ctl_size, ctl_used;         // Its bytes, and the bytes of control entries written into it (GetControlMemorySize / Used, which also count the entries in ctl_q)
    uint64_t ctl_q[2];                   // The recording's control entries not written yet (0 = none): the last waits for the next one or the END (CTL_LAST); a piece closed by AddCommandMemory waits
                                         // for the next record, so that the game's control-memory callback never runs inside its own command-memory callback (hle_nvn.c ctl_push)
    uint8_t *ctl_list;                   // The recording's first control entry once written: its handle (NULL before)
    uint8_t *chunk;                      // Start of the recording's piece of records in the current segment not yet in a CTL_CHUNK entry (NULL = none open)
    uint32_t rec_id;                     // The current or last recording's serial (hle_nvn.c BeginRecording): its own host-lent segments are not freed by its own writes (hostseg_written)
    uint32_t own_back;                   // end - the recording's first byte in the current segment: its first record there, or the write position where a record did not fit (0 = none yet);
                                         // a segment the host lends hangs off [that byte, write position) (hle_nvn.c cmd_own, hostseg_take)
} cmd_t;                                                                                   FITS(cmd_t, NVNcommandBuffer);

// ---------- State objects (defaults follow the NVN / GL defaults) ----------
typedef struct { uint32_t blend_en : 8, logic_op : 4, alpha_func : 4; } color_st;            FITS(color_st, NVNcolorState);
typedef struct { uint32_t mask; } chmask_st;            /* 4 bits per target: r=1 g=2 b=4 a=8, bit set = write */ FITS(chmask_st, NVNchannelMaskState);
// adv: NVN advanced blend mode (0 = none); adv_npm: the source is not premultiplied (SetAdvancedPremultipliedSrc(false)); adv_ovl: overlap mode (0 = uncorrelated, the default); adv_dst_free: SetAdvancedNormalizedDst(false)
typedef struct { uint64_t target : 3, src_rgb : 7, dst_rgb : 7, src_a : 7, dst_a : 7, eq_rgb : 3, eq_a : 3, adv : 6, adv_npm : 1, adv_ovl : 2, adv_dst_free : 1, pad : 17; } blend_st;
FITS(blend_st, NVNblendState);
typedef struct { uint8_t enable, samples, a2c, a2c_dither, raster_samples, cov_mod, cov2color_en, cov2color_out, sl_en, sl_grid; } ms_st;
FITS(ms_st, NVNmultisampleState);
typedef struct { uint32_t cull : 2, front : 1, mode : 2, offset_en : 3; } poly_st;           FITS(poly_st, NVNpolygonState);
typedef struct {
    uint64_t dt : 1, dw : 1, df : 4, st : 1, sf_f : 4, sf_b : 4,
             fail_f : 4, zfail_f : 4, zpass_f : 4, fail_b : 4, zfail_b : 4, zpass_b : 4;
} ds_st;                                                                                     FITS(ds_st, NVNdepthStencilState);
typedef struct { uint32_t fmt : 8, offset : 19, stream : 5; } va_st;                         FITS(va_st, NVNvertexAttribState);
typedef struct { uint32_t stride, divisor; } vs_st;                                          FITS(vs_st, NVNvertexStreamState);

// ---------- Command records: {op, size (including header, aligned to 8)} + payload ----------
typedef struct { uint32_t op, size; } op_hdr;
// A recording's control list (NVN's control memory, hle_nvn.c EndRecording): 8-byte entries, the handle is the first. Command memory holds only the records, as the driver's holds
// only GPU commands: the end of a recording and the link to its next piece when command memory ran out take no command memory, so they take none of what GetCommandMemoryUsed
// reports and games size their command memory by (docs/reference/memory.md, "Model heaps sized by the host's command record sizes"). CallCommands copies the called list's
// pieces into the caller's list, as the driver copies a command set's GPU FIFO entries: the called recording's control memory may be given out again once the call is recorded,
// its command memory not before the caller has run (Donkey Kong Bananza resets the arena of its control memory twice per arena of command memory).
//   bits 63-62 kind: CTL_CHUNK records at addr, len bytes; CTL_SYNC FenceSync (CTL_SYNC_FENCE) or WaitSync (CTL_SYNC_WAIT) on NVNsync* at addr; CTL_LINK the list goes on at addr (its control memory ran out). Kind 0 is never written.
//   bit 61 CTL_LAST: the list ends after this entry (not on a LINK). bits 60-44 len / 8 (CTL_CHUNK: at most CTL_CHUNK_MAX bytes; CTL_ONE = one record, as long as its header says).
//   bits 43-0 addr / 8 (every address is 8-aligned, below 2^47)
enum { CTL_CHUNK = 1, CTL_SYNC = 2, CTL_LINK = 3 };
enum { CTL_SYNC_FENCE = 0, CTL_SYNC_WAIT = 8 };
#define CTL_LAST (UINT64_C(1) << 61)
#define CTL_ONE (((UINT64_C(1) << 17) - 1) * 8)
#define CTL_CHUNK_MAX (CTL_ONE - 8)
static inline uint64_t ctl_e(unsigned kind, const void *addr, uint64_t len) { return (uint64_t)kind << 62 | (len >> 3) << 44 | (uint64_t)(uintptr_t)addr >> 3; }
static inline unsigned ctl_kind(uint64_t e) { return (unsigned)(e >> 62); }
static inline const uint8_t *ctl_addr(uint64_t e) { return (const uint8_t *)(uintptr_t)((e & ((UINT64_C(1) << 44) - 1)) << 3); }
static inline uint64_t ctl_len(uint64_t e) { return (e >> 44 & ((UINT64_C(1) << 17) - 1)) << 3; }
static inline size_t ctl_chunk_bytes(uint64_t e) { uint64_t n = ctl_len(e); if (n == CTL_ONE) { op_hdr h; memcpy(&h, ctl_addr(e), sizeof h); n = h.size; } return (size_t)n; }
// Compact records: forms only command memory holds, as small as the driver's command for the same call or close to it where the 8-byte header allows (docs/reference/memory.md,
// "Model heaps sized by the host's command record sizes"). The queue's flatten expands each into the canonical records (hle_nvn.c rec_expand), so replay and capture never see them.
// Header: op = OPC_* in the low 8 bits (canonical ops are below 64) and small arguments in the upper 24; payload below.
enum {
    OPC_BASE = 0x80,
    OPC_DRAW = OPC_BASE,   // prim | first, count (i32)                                  → OP_DRAW, one instance
    OPC_DRAW_INST,         // prim | first, count, base instance, instances              → OP_DRAW
    OPC_DRAW_IND,          // prim | ind (u64)                                           → OP_DRAW, indirect
    OPC_DRAW_IDX,          // prim, index type << 8 | count, base vertex, ibuf (u64)     → OP_DRAW_IDX, one instance
    OPC_DRAW_IDX_INST,     // prim, index type << 8 | count, base vertex, base instance, instances, ibuf
    OPC_DRAW_IDX_IND,      // prim, index type << 8 | ibuf, ind (u64)                    → OP_DRAW_IDX, indirect
    OPC_VIEWPORTS,         // first | n << 8 | (origin + 1) << 16; n × {x, y, w, h} (f32) → OP_VIEWPORTS
    OPC_STENCIL,           // face, which << 2, value << 4 (20 bits) | none              → OP_STENCIL
    OPC_HANDLES,           // op, stage << 6, first << 9, n << 17 | n × handle (u32)     → op (OP_BIND_TEX / _SAMP / _IMG), handles already moved to the bound pools
    OPC_BUFS,              // op, stage << 6, first << 9, n << 17 | n × {addr (u64), size (u32)} → n records of op (OP_BIND_UBO_SMALL / OP_BIND_SSBO)
    OPC_VBUFS,             // first, n << 8 | n × {addr (u64), size (u32)}               → OP_BIND_VBUF
    OPC_VATTR,             // n | n × attribute state (u32)                              → OP_BIND_VATTR, from 0
    OPC_VSTREAM,           // n | n × stream state (8 bytes)                             → OP_BIND_VSTREAM, from 0
    OPC_UBO,               // stage, first << 3, n << 7 | n × (addr >> 8 | size << 40)   → n OP_BIND_UBO_SMALL (addresses 256-aligned, sizes below 2^18)
    OPC_STATE,             // kind, value << 3 (21 bits) | none                          → OP_BIND_STATE of a 4-byte state
    OPC_STATE8,            // kind | the 8-byte state                                    → OP_BIND_STATE
    OPC_BARRIER,           // bits (24) | none                                           → OP_BARRIER
    OPC_PRIM_RESTART,      // on, all-ones index << 1, index << 2 (22 bits) | none       → OP_PRIM_RESTART
    OPC_SCISSOR,           // none | x, y, w, h (u16)                                    → OP_SCISSOR
    OPC_END_
};
#define REC_EXPAND_MAX 4096   // the most canonical bytes one compact record expands to
static inline int rec_compact(uint32_t op) { return (op & 0xff) >= OPC_BASE; }
// A recording's records in order, as one block ending in OP_END (malloc'd; hle_nvn.c): for tests that replay a handle with mtl_exec, and diagnostics
uint8_t *nvn_rec_linear(uint64_t handle, size_t *len);
enum {
    OP_END, OP_JUMP, OP_BEGIN, OP_CALL,                                             // OP_BEGIN is no longer recorded (hle_nvn.c BeginRecording)
    OP_SIGNAL_EVENT, OP_REPORT_COUNTER, OP_COPY_B2B, OP_UPDATE_UB,                 // CPU-visible side effects
    OP_SET_RT, OP_CLEAR_COLOR, OP_CLEAR_DS, OP_VIEWPORTS, OP_SCISSOR, OP_DEPTH_RANGE,
    OP_BIND_PROGRAM, OP_BIND_STATE, OP_BIND_VATTR, OP_BIND_VSTREAM, OP_BIND_VBUF,
    OP_BIND_UBO, OP_BIND_SSBO, OP_BIND_TEX, OP_BIND_SAMP,
    OP_STENCIL, OP_POLY_OFFSET, OP_DRAW, OP_DRAW_IDX, OP_DISPATCH, OP_BARRIER,
    OP_SET_TEX_POOL, OP_SET_SAMP_POOL, OP_COPY_B2T, OP_COPY_STRIDE, OP_BLEND_COLOR, OP_COPY_T2B, OP_BIND_IMG, OP_COPY_T2T, OP_RESET_COUNTER, OP_CLEAR_TEX, OP_CLEAR_BUF, OP_DEPTH_CLAMP, OP_RENDER_COND, OP_FENCE_SYNC, OP_TF_BIND, OP_TF_STATE, OP_RAST_DISCARD, OP_VP_SWIZZLE, OP_BIND_TEX1, OP_PRIM_RESTART, OP_BIND_UBO_SMALL, OP_BIND_VBUF1, OP_DRAW_TEX, OP_ALPHA_REF, OP_PUSH_CONST, OP_DLSS, OP_MULTI_DRAW, OP_WAIT_EVENT, OP_WAIT_SYNC, OP_PATCH_SIZE, OP_LINE_WIDTH,
    OP_AS_BUILD, OP_AS_COPY, OP_BIND_AS, OP_RT_DISPATCH, OP_DEPTH_BOUNDS, OP_REPORT_VALUE, OP_COUNT_
};
// Payload (immediately follows op_hdr)
typedef struct {
    uint64_t raygen;
    nvn_rt_table miss, hit, callable; // CPU descriptions snapshotted at recording.
    uint32_t width, height, depth, _pad;
} p_rt_dispatch;
_Static_assert(sizeof(p_rt_dispatch) == 96 && offsetof(p_rt_dispatch, miss) == 8 &&
               offsetof(p_rt_dispatch, hit) == 32 && offsetof(p_rt_dispatch, callable) == 56 &&
               offsetof(p_rt_dispatch, width) == 80, "RT dispatch record layout");
typedef struct {
    uint64_t ind, cnt, ibuf;
    int64_t stride;
    int32_t max, prim, itype;  // itype is -1 for DrawArrays
} p_multi_draw;
typedef struct { int32_t n; const tex_t *color[8]; view_t cview[8]; uint8_t has_cview[8]; const tex_t *depth; view_t dview; uint8_t has_dview; } p_set_rt;
typedef struct { int32_t index, mask; float rgba[4]; } p_clear_color;
typedef struct { uint64_t h; NVNdrawTextureRegion d, s; } p_draw_tex;   // nvnCommandBufferDrawTexture: texture handle, destination (pixels) and source (texels) regions
typedef struct { int32_t mode, pad; uint64_t addr; } p_render_cond;   // mode 0 / 1: SetRenderEnableConditional (render if the 64-bit counters at addr and addr + 16 are equal / not equal), 2 / 3: SetRenderEnable(true / false)
typedef struct { float depth; int32_t depth_mask, stencil, stencil_mask; } p_clear_ds;
// Keep the old six-float viewport stride and record size: depth range is a separate
// command, so the first viewport's unused near slot carries the recording origin.
// Zero keeps legacy captures' device-origin behavior; otherwise 1 + NVNwindowOriginMode.
typedef struct {
    int32_t first, n;
    union { float v[16][6]; struct { float xywh[4]; int32_t origin; }; };
} p_viewports;
typedef struct { int32_t x, y, w, h; } p_scissor;
typedef struct { float n, f; } p_depth_range;
typedef struct { uint32_t on, index; } p_prim_restart;
typedef struct { int32_t n; } p_patch_size;   // SetPatchSize: control points per patch of a primitive type 14 draw (nvn_tess.inc)
typedef struct { float w; } p_line_width;   // SetLineWidth: lines wider than a pixel are drawn as quads (nvn_wline.inc)
typedef struct { int32_t on; float lo, hi; } p_depth_bounds;   // SetDepthBounds: the enable and the bounds as the game passed them (clamped and checked at replay, nvn_dbnd.h)
typedef struct { int32_t on; } p_depth_clamp;   // SetDepthClamp: depth outside [near, far] is clamped instead of clipped (Metal's depth clip mode)
typedef struct { int32_t first, n; uint8_t sw[16][4]; } p_vp_swizzle;   // SetViewportSwizzles: per viewport the source of clip x, y, z, w (NVNviewportSwizzle) XOR the identity (0, 2, 4, 6), so 0 = unchanged
typedef struct { const prog_t *prog; int32_t stages; } p_bind_program;
// kind: 0 blend 1 color 2 chmask 3 ms 4 poly 5 ds. Recorded with the state object's own bytes only (hle_nvn.c bind_state): 16 bytes with the header for color, channel mask and polygon state,
// 24 for blend, multisample and depth-stencil, instead of 40 for all. Readers take that kind's size from bytes. Games size display-list heaps by GetCommandMemoryUsed: Super Mario Odyssey's
// "DisplayList" GPU heap (62 MB, a bump allocator, main+0x5e8280) filled while a kingdom loaded with 40-byte state binds (39% of its bytes), and every display list after that got no memory
typedef struct { int32_t kind; uint8_t bytes[0x18]; } p_bind_state;
typedef struct { int32_t first, n; uint32_t st[32]; } p_bind_vattr;
typedef struct { int32_t first, n; vs_st st[16]; } p_bind_vstream;
typedef struct { int32_t first, n; NVNbufferRange r[16]; } p_bind_vbuf;
// Games measure scratch recordings to size resource heaps. Keep a single bounded binding at 24 bytes including its header (the native vertex-buffer command is 24 bytes).
// Larger ranges retain the full record; replay expands compact records to the same state, with the full 64-bit GPU address.
typedef struct { uint32_t index, size; uint64_t addr; } p_bind_vbuf1;
static inline const p_bind_vbuf *vbuf_rec(uint32_t op, const void *a, p_bind_vbuf *t) {
    if (op != OP_BIND_VBUF1) return a;
    const p_bind_vbuf1 *b = a;
    t->first = (int32_t)b->index; t->n = 1; t->r[0] = (NVNbufferRange){b->addr, b->size}; return t;
}
typedef struct { int32_t stage, index; uint64_t addr, size; } p_bind_buf;  // UBO / SSBO
// Uniform bindings likewise take 24 bytes instead of 32 (the native inline command takes 20). See memory.md, model heaps sized by command records.
typedef struct { uint16_t stage, index; uint32_t size; uint64_t addr; } p_bind_ubo_small;
static inline const p_bind_buf *bind_buf_rec(uint32_t op, const void *a, p_bind_buf *t) {
    if (op != OP_BIND_UBO_SMALL) return a;
    const p_bind_ubo_small *b = a;
    *t = (p_bind_buf){b->stage, b->index, b->addr, b->size}; return t;
}
// defer / src: the handles of BindTexturesDeferred are read from src at execution time (h at recording time is only a fallback); the replay layer refreshes them with bh_fresh before reading the record (nvn_mtl.m)
typedef struct { int32_t stage, first, n, defer; uint64_t src; uint64_t h[32]; } p_bind_handles; // Separate texture / sampler handles
// nvnCommandBufferBindTexture (one combined handle) is laid out as the hardware's command: the handle 16 bytes from the start of the record, where an engine that patches its recorded commands
// in place writes a new one. Luigi's Mansion 3 takes the command memory base + GetCommandMemoryUsed before each such bind (main+0x7c8964) and stores a handle there + 0x10 every frame
// (main+0xb7d0d4); in a p_bind_handles record that word is the count, and the replay read a handle as a count of 535 million. h is the handle as the game gives it (32 bits: texture ID |
// sampler ID << 20, all a patch writes). All recorded handles remain relative to the pools active at execution, so this record is always 24 bytes with its header.
// Read it with bind_rec, which gives a p_bind_handles
typedef struct { int32_t stage, slot; uint64_t h; } p_bind_tex1;
static inline const p_bind_handles *bind_rec(uint32_t op, const void *a, p_bind_handles *t) {
    if (op != OP_BIND_TEX1) return a;
    const p_bind_tex1 *b = a;
    t->stage = b->stage; t->first = b->slot; t->n = 1; t->defer = 0; t->src = 0;
    t->h[0] = (uint32_t)b->h; return t;
}
// Texture slots of a stage: 0-127 nvnCommandBufferBindTexture's (combined handles), 128-255 the separate texture binds. The driver keeps the two in tables of their own (c2 DMSH_C2_TEX + 8 r and
// DMSH_C2_SEPTEX + 8 r, dmsh_abi.h), which the shaders' reflection names as these slots, so a game may bind both kinds in the same frame (Monster Hunter Rise: BindTexture slot 0 beside separate slots 0-4)
#define NVN_SEPTEX_SLOT0 DMSH_SEPTEX_SLOT0
// Resource bindings have their own ray-tracing table. Raster/compute programs
// still have six shader slots; NVN2 task/mesh resources share hull/domain.
enum { NVN_RESOURCE_STAGES = 7, NVN_RT_RESOURCE_STAGE = 6 };
typedef struct { int32_t face, value_mask, mask, ref, which; } p_stencil;  // which: 0 value mask 1 write mask 2 reference value
typedef struct { float factor, units, clamp; } p_poly_offset;
enum { DM_PRIM_MESH_TASKS = 0x40, DM_PRIM_MESH_TASKS_3D = 0x41 };   // p_draw.prim of nvnCommandBufferDrawMeshTasks* (1D: first/count or {count, first}; 3D: {x, y, z}): no NVN primitive has these values
#define DM_IS_MESH_TASKS(p) ((p) == DM_PRIM_MESH_TASKS || (p) == DM_PRIM_MESH_TASKS_3D)
typedef struct { int32_t prim, first, count, instances, base_instance; uint64_t ind; uint64_t mdi_cnt; int32_t mdi_i, pad; } p_draw;   // instances 0 counts as 1; ind != 0: DrawArraysIndirect, the arguments are read by the GPU from that address; mdi_cnt != 0: draw mdi_i of an indirect-count multi-draw (drawn only while mdi_i < the u32 at mdi_cnt)
typedef struct { int32_t prim, itype, count, base_vertex, base_instance, instances; uint64_t ibuf, ind; uint64_t mdi_cnt; int32_t mdi_i, pad; } p_draw_idx;   // ind != 0: DrawElementsIndirect, {count, instances, first index, base vertex, base instance} read by the GPU from that address; mdi_cnt: as in p_draw
// A draw record stops before ind unless it is an indirect draw or a multi-draw (hle_nvn.c rec_draw); read it with draw_rec / draw_idx_rec, which give the missing fields as 0.
// Games size command memory by what nvnCommandBufferGetCommandMemoryUsed reports, so a plain draw must not take more of it than the real driver's commands do. Breath of the Wild
// records each mesh's draw into a scratch command buffer and reserves that many bytes per mesh for the model's prerecorded draws, in the heap its resource size table sizes:
// at 0x50 bytes per recorded draw (0x30 now, with its END) three models needed one 4 KB page more than their table entry, and loading them crashed (main+0x155a7a4)
static inline const p_draw *draw_rec(const void *a, uint32_t size, p_draw *t) {
    uint32_t n = size - 8;
    if (n >= sizeof *t) return a;
    if (__builtin_expect(n == offsetof(p_draw, ind), 1)) { memcpy(t, a, offsetof(p_draw, ind)); t->ind = 0; t->mdi_cnt = 0; t->mdi_i = 0; t->pad = 0; return t; }
    memset(t, 0, sizeof *t); memcpy(t, a, n); return t;
}
static inline const p_draw_idx *draw_idx_rec(const void *a, uint32_t size, p_draw_idx *t) {
    uint32_t n = size - 8;
    if (n >= sizeof *t) return a;
    if (__builtin_expect(n == offsetof(p_draw_idx, ind), 1)) { memcpy(t, a, offsetof(p_draw_idx, ind)); t->ind = 0; t->mdi_cnt = 0; t->mdi_i = 0; t->pad = 0; return t; }
    memset(t, 0, sizeof *t); memcpy(t, a, n); return t;
}
typedef struct { int32_t x, y, z; uint64_t caller, ind; } p_dispatch;   // caller: return address of the game call site (to locate the dispatcher); ind != 0: DispatchComputeIndirect, the group counts are read by the GPU from that address
typedef struct { const dpool_t *pool; } p_set_pool;
typedef struct { uint64_t src; const tex_t *tex; view_t view; uint8_t has_view; NVNcopyRegion r; int32_t flags; } p_copy_b2t;
// A host-only bit in flags: DM_COPY_RESOLVE = this is a Downsample (multisample resolve), recorded as a texture copy so everything else treats it as one (reads the source, writes the destination)
#define DM_COPY_RESOLVE 0x40000000
typedef struct { const tex_t *src, *dst; view_t sv, dv; uint8_t has_sv, has_dv; NVNcopyRegion sr, dr; int32_t flags; } p_copy_t2t;   // Reused for T2B: src stores the destination buffer address
typedef struct { const tex_t *tex; view_t view; uint8_t has_view, is_uint; NVNcopyRegion r; int32_t mask; union { float f[4]; uint32_t u[4]; } c; } p_clear_tex;
typedef struct { int64_t stride; int image; } p_copy_stride;   // image: SetCopyImageStride (bytes per layer / depth slice) instead of SetCopyRowStride. Replayed from older captures only: the recorder no longer writes it
// The copy strides of a buffer <-> texture copy. In NVN they are command buffer state that a copy reads when it is recorded, and setting them takes no command memory
// (GetCopyRowStride reads them back). A copy record carries them after its texture snapshot only when one is set, so a copy with the default (tight) strides keeps its size.
// Super Smash Bros. Ultimate records one upload in 256 bytes of command memory: SetCopyRowStride, SetCopyImageStride, CopyBufferToTexture, as two 24-byte records before the copy,
// went past them and called the game's out-of-memory callback, which that command buffer never set (a jump to 0, docs/reference/nvn-objects.md "Copy strides are command buffer state")
typedef struct { int64_t row, image; } p_copy_strides;
#define COPY_STRIDES_OFF ((((sizeof(p_copy_b2t) + 7) & ~(size_t)7)) + sizeof(tex_t))   // payload offset: after the record and its one texture snapshot (REC_SNAP)
static inline const p_copy_strides *copy_strides(const void *a, uint32_t size) {
    return size >= 8 && size - 8 >= COPY_STRIDES_OFF + sizeof(p_copy_strides) ? (const p_copy_strides *)((const uint8_t *)a + COPY_STRIDES_OFF) : NULL;
}
// NVN2's DLSS evaluation: the parameters at the time of the call, each texture snapped after the record (hle_nvn.c "NVN2's DLSS", nvn_mtl.m dlss_eval)
enum { DLSS_COLOR, DLSS_DEPTH, DLSS_MOTION, DLSS_OUTPUT, DLSS_BIAS, DLSS_EXPOSURE, DLSS_TEXTURES };
// NVN2's DLSS network as the host keeps it in the game's memory (hle_nvn.c): what it was built with, and the serial its evaluations carry (p_dlss.net), new at each Initialize
typedef struct { int32_t w, h, method, preset, max_entries; uint32_t flags; } dlss_builder_t;
typedef struct { dlss_builder_t b; uint64_t serial; } dlss_net_t;
typedef struct { const tex_t *tex[DLSS_TEXTURES]; uint64_t net; int32_t iw, ih, ow, oh, base[DLSS_TEXTURES][2]; float mv[2], jitter[2], pre_exposure; uint32_t flags, reset; } p_dlss;
typedef struct { uint64_t addr, size; uint32_t value, _pad; } p_clear_buf;   // buffer filled with a 32-bit value (ClearBuffer)
typedef struct { uint64_t addr; uint32_t value, _pad; } p_report_value;      // 16-byte NVNcounterData { (uint64_t)value, timestamp } (ReportValue)
typedef struct { float rgba[4]; } p_blend_color;
typedef struct { float ref; } p_alpha_ref;
typedef struct { uint16_t compute, offset; uint32_t size; uint8_t data[]; } p_push_const;   // NVN2 push constants: the bytes at offset in the graphics or compute group's c[24] (block b at b * DMSH_PUSH_SIZE)   // SetAlphaRef: the reference of the alpha test (ColorStateSetAlphaTest; nvn_mtl.m at_bind)
typedef struct { int32_t index, pad; uint64_t addr, size; } p_tf_bind;   // BindTransformFeedbackBuffer(s): one record per buffer (index 0-3)
typedef struct { int32_t what, pad; uint64_t ctl; } p_tf_state;          // what: 0 begin, 1 end, 2 pause, 3 resume; ctl = the game's 32-byte control buffer
typedef struct { int32_t on; } p_rast_discard;

// Entry point of the Metal replay layer (nvn_mtl.m): replays a set of command handles into the current submission
void mtl_exec(const uint8_t *handle);
void mtl_sub_fill(uint64_t dst, uint64_t n, uint32_t value);   // in-order buffer fill within the submission (OP_CLEAR_BUF)
void mtl_exec_rest(const uint64_t *handles, int n);   // Tells which handles in this submission still follow the current handle (used by the pass lookahead across handles)
// Present: draw the swapchain texture to the front-end CAMetalLayer (only counts when there is no window)
enum { PRESENT_VI_HDR = 1, PRESENT_ORIGIN_LL = 2 };
uint64_t mtl_present(const tex_t *t, double period_s, const int crop[4], unsigned flags, uint64_t *copy);   // Enqueue a present with its HDR answer and window origin. period_s: minimum time shown (0 = unlimited); *copy: its snapshot copy (0 = none), for mtl_present_wait_texture
void mtl_present_wait(uint64_t ticket);                    // Wait until the present with this ticket has been processed (blit committed to the GPU queue)
void mtl_present_wait_texture(uint64_t ticket, uint64_t copy);   // the next acquire of a presented texture, or a queue finish: with a snapshot (copy, from mtl_present) its copy has run on the GPU, else as mtl_present_wait
int mtl_present_texture_ready(uint64_t ticket, uint64_t copy);   // non-blocking readiness check matching mtl_present_wait_texture (for nvnSyncWait with timeout 0)
void mtl_present_flush(void);                              // Wait until all enqueued presents have been processed
void mtl_present_test_stall(uint64_t ns);                  // Unit test: extra pause in ns before each present on the present thread
#ifdef __OBJC__
@protocol MTLSharedEvent;
void mtl_present_test_hold(id<MTLSharedEvent> ev, uint64_t v);   // Unit test: each present's drawable wait first waits on the GPU for ev to reach v (nil: no wait)
#endif
int mtl_display_hz(void);                                   // Maximum refresh rate of the screen (Hz) when there is a window, 0 without a window
void mtl_set_tex_pool_n(int n);                            // Texture descriptor pool capacity: texture IDs outside the pool are treated as 'empty slots' (read 0)
void mtl_set_samp_pool_n(int n);                           // Sampler descriptor pool capacity: sampler IDs outside the pool are treated as empty slots too
// Timing instrumentation (shared by Mac / iOS): submissions are tagged with the frame number; GPU time = sum of GPUEnd−GPUStart over all of that frame's command buffers, readable only after all complete (otherwise −1)
void mtl_set_frame(uint64_t f);
void mtl_ub_present(double iv_ms);   // Same-process alternating measurement (DM_NVN_UB): the present thread reports the actual present interval every frame
double mtl_gpu_ms(uint64_t f);
void mtl_ab_gpu(uint64_t f, double gpu_ms, double frame_ms);   // DM_AB phases (nvn_mtl.m)
void xv_test_counts(int *dc, int *viol);
int mtl_gpu_span(uint64_t f, uint64_t *t0, uint64_t *t1);   // The frame's earliest GPUStart / latest GPUEnd (mach absolute time, ns); returns 0 if not all complete or there is no GPU time
double mtl_gpu_queue_ms(uint64_t f);   // From the frame's first commit to g_q4 to its first GPUStart (ms); -1 until all complete, or with no commit time
int mtl_gpu_done(uint64_t f, uint64_t *t1);   // 1 when all of frame f's command buffers completed (latest GPUEnd in *t1, 0 if none had a time), 0 while running, -1 if no record
void mtl_stats(uint64_t *passes, uint64_t *draws);
void mtl_args_stats(uint64_t *enc, uint64_t *reuse, uint64_t *patch);
void mtl_use_stats(uint64_t *call, uint64_t *skip);
uint64_t mtl_drawable_ns_take(void);   // Take and zero: cumulative ns spent waiting for nextDrawable in present   // Cumulative useResource calls actually issued / skipped by same-encoder dedup   // Cumulative argument buffer new-encode / reuse counts
void mtl_bw(uint64_t *load, uint64_t *store, uint64_t *full_rw_passes);   // Cumulative attachment load / store bytes, cumulative number of full load-store passes
uint64_t mtl_udc_saved_bytes(void);                                      // Write-back bytes saved by DontCare on unwritten loaded attachments
int mtl_has_window(void);
int mtl_fps_target(void);                                   // target frame rate 30 / 40 / 60 / 120 (the game itself asking for 30, 40 fps in 1/120 s ticks, 120 fps)
int mtl_warm_wait(int timeout_ms);
int mtl_link_active(void);
int mtl_link_wait_tick(int vsyncs, uint64_t timeout_ns);   // vsyncs = the game's present interval
int mtl_link_wait_ticks(int ticks, uint64_t timeout_ns);   // the same in the display link's own ticks
int mtl_link_ready_tick(int vsyncs);   // non-blocking readiness check matching mtl_link_wait_tick (no drain or waiter side effects)
int mtl_link_ready_ticks(int ticks);   // the same in the display link's own ticks
uint64_t mtl_link_drain_take_ns(void);   // nanoseconds those waits spent letting standing frames out of the present queue since the last call (nvn_link_drain.h)
int mtl_link_rate(void);   // the display link's rate: 120, 60 or 30 Hz
int mtl_link_screen_slow(int rate);   // 1 when the display's refresh rate is at most half of `rate` (e.g. a 30 Hz AirPlay TV for a 60 fps game): host clock paces, presentation shows the newest frame
void mtl_link_mode_set(int mode);   // the display link's pacing mode (DM_PRESENT_LINK's values), applied at the next present
double mtl_presented_time(uint64_t n);
void mtl_frame_pacing_times(uint64_t n, uint64_t since, double *a, double *b);
int mtl_link_tick(uint64_t n, double *target, double *lead_ms, int *ticks, double *gap_ms);   // the display-link tick that took the n-th present (0 = none: no display link, or not taken yet)
int mtl_present_queue_ms(uint64_t n, double *ms);   // from the n-th present's commit to its command buffer's GPU start (0 = not known yet)
int mtl_link_stalled(void);   // the display link is silent (background, occluded window, a stall) and queued frames are dropped instead of shown
int mtl_link_silent(void);    // no display-link callback for STALL_NS: short finite pacing waits fall back to the host clock instead of blocking before present_wait_timeout
int mtl_snap_on(void); uint64_t mtl_snap_acquire_wait(void); int mtl_snap_acquire_wait_timeout(uint64_t timeout_ns, uint64_t *waited_ns); int mtl_snap_acquire_ready(void); int mtl_present_screen_ready(void);   // present snapshots (DM_PRESENT_SNAP): on, acquire's wait for ring capacity (returns ns spent pacing / 0 on timeout), and non-blocking readiness checks
   // Actual presentation time (seconds) of the n-th present (counted from 1); 0 = not ready, −1 = dropped
// Texture release (at Finalize)
void mtl_tex_init(const tex_t *t);      // TextureInitialize: the serial belongs to a live texture object until mtl_tex_release
int mtl_tex_init_gl(tex_t *t, uint32_t name);
int mtl_tex_release(tex_t *t);         // → 0 when the texture lives on (a copy's Finalize: the object it was initialized in still holds it), else 1
void mtl_tex_pin(uint64_t serial);
void mtl_tex_unpin(uint64_t serial);
void mtl_pkg_stats(uint64_t *uploads, uint64_t *reuploads);
void mtl_spare_stats(uint64_t *held, uint64_t *trimmed, uint64_t *trimmed_mb);   // packaged textures holding a spare now; spares retired so far (spare_trim) and their MB
unsigned mtl_cpu_tex_count(void);   // live textures the CPU writes (retired snapshots are excluded)
uint64_t mtl_pkg_edge_skips(void);   // packaged texture checks that found only writes beside the texture (pkg_edges_clean)
void mtl_pkg_edge_stats(uint64_t *allocs, uint64_t *bytes, uint64_t *peak_bytes, uint64_t *fails, uint64_t *fail_bytes);   // live heap edge snapshots, peak bytes, and failures in pkg_edges_take and pkg_edges_gpu
int mtl_pkg_miss(uint64_t *missed);   // → 1 when DM_NVN_DIRTYCHECK is active (sets *missed), 0 when not checked
uint64_t mtl_upload_ns_take(void);   // Take and zero: time spent uploading packaged textures on the submit thread since last time   // DM_NVN_DIRTYCHECK diagnostic: number of missed detections   // Packaged textures: number of first uploads, number of re-uploads due to pool content changes
uint64_t mtl_upload_gpu_ns_take(void);   // Take and zero: GPU execution time of upload command buffers (sum of GPUEndTime − GPUStartTime)
void mtl_create_stats(uint64_t *lib, uint64_t *pso);   // Cumulative: number of shader libraries loaded synchronously on the submit thread, number of render + compute pipelines created synchronously (those taken from warm-up do not count)
// CPU texture read: starting at level / layer0, written into dst with row / img byte strides
void mtl_read_texels(const tex_t *t, unsigned level, unsigned layer0, const NVNcopyRegion *r, uint8_t *dst, size_t row, size_t img);
// Descriptor pool registration (texture ID / sampler ID → object snapshot), program release
void mtl_reg_tex(int id, const tex_t *t, const view_t *v);
void mtl_unreg_tex_range(int base, int count);
void mtl_reg_tex_gone(int id);   // the ID stays registered, its memory pool finalized (dm/gfx/tests/nvn_replay.m: a captured registry entry, as the live run left it)
void mtl_reg_image(int id, const tex_t *t, const view_t *v);   // RegisterImage declares image use even when the builder omitted IMAGE
void mtl_tex_pool_move(int from, int to, int n);            // a texture pool's IDs get another range of the host table (under the submission lock)
// textures written by WriteTexels (recorded by serial): the replay layer treats them like packaged textures, uploaded from guest memory and re-uploaded on dirty pages
void mtl_tex_cpu_written(const tex_t *t);
void mtl_tex_linear_cpu_written(const tex_t *t);   // the same for a linear texture, except one viewed on its pool's buffer, which reads its storage itself (tex_linear)
int mtl_tex_write_subregion(const tex_t *t, unsigned level, unsigned layer0, const NVNcopyRegion *r, const uint8_t *src, size_t row, size_t img, int bw, int bh, int bpb);   // direct linear staging for sub-region WriteTexels onto an already-uploaded packaged texture: 1 = staged for GPU blit, 0 = fall back to guest storage
void mtl_wt_stats(uint64_t *blits, uint64_t *bytes);
int mtl_tex_movie_write(const tex_t *t, const void *src, int w, int h, size_t row);   // direct linear movie frame upload (nvn_host_write_texture): 1 = staged for GPU blit, 0 = fall back to write_texels
int mtl_tex_movie_active(const tex_t *t);   // 1 when t currently matches an active direct-uploaded movie texture entry
void mtl_tex_movie_drop(const tex_t *t);   // guest WriteTexels took over storage that held direct movie frames
void mtl_tex_gpu_written(const tex_t *t);   // a GPU write into the texture's storage is recorded: uncompressed textures over it are no longer taken from storage (tex_cpu_content)
void mtl_tex_storage_cpu_written(const tex_t *t);   // an explicit CPU write into the texture's storage (WriteTexels / packaged data): clears GPU-written ownership over its range
int mtl_tex_gpu_owned(uint64_t serial);                                  // its host texture is a render target or shader-writable: GPU content, never re-uploaded from guest memory
enum { MTL_REWRITE_UPLOADED, MTL_REWRITE_GPU, MTL_REWRITE_GPU_NOW, MTL_REWRITE_ZERO, MTL_REWRITE_PENDING };     // mtl_tex_cpu_rewritten/flushed: uploaded / left to GPU for good / GPU owns storage now / unresolved storage is all zeros / overlapping GPU write still queued or in flight
int mtl_tex_cpu_rewritten(const tex_t *t);                               // nvn_ft_poll: the CPU wrote a registered texture's pages after its first use (MTL_REWRITE_*)
int mtl_tex_cpu_flushed(const tex_t *t);                                 // ft_flush: the CPU flushed a registered texture's range (MTL_REWRITE_*)
void mtl_gpu_write_wait_tex(const tex_t *t);                             // Wait for queued or in-flight GPU writes overlapping t's storage before CPU reads
// hle_nvn.c: a texture registered for flush/dirty upload and not resolved yet; what the GPU writes into it is stored into its storage as well (nvn_mtl.m gsb_store)
int nvn_ft_tracked(uint64_t serial);
int nvn_ft_written(const tex_t *t);
int nvn_tex_level_range(const tex_t *t, unsigned level, unsigned layer, uint64_t *lo, uint64_t *hi);   // one level of one layer in the texture's storage, as offsets; −1 out of range
// A program's per-stage shader key (hle_nvn.c): the first 8 bytes of sha256(first 0x880 bytes of the control section (its own length when shorter) + code area). Computed at SetShaders (NVN lets the caller free the control section once it returns, and Unity does);
// a stage whose code area was not yet in any memory pool then is computed the first time it is asked for, from the host's copy of its control section. The keys belong to
// the program's serial, so a copy of the NVNprogram the game made after SetShaders finds them. Returns 0 = no such stage
int prog_key(const prog_t *p, unsigned stage, uint8_t key[8]);
uint32_t prog_code_len(const prog_t *p, unsigned stage);
int nvn_shader_key(const NVNshaderData *shader, uint8_t key[8]);   // standard content key, synchronous readable input (also used for RT module snapshots)
void nvn_ctl_lens(const void *control, uint32_t *nctl, uint32_t *ncode);   // a control section's bytes in the shader key and its code area's length (NVN or NVN2), hle_nvn.c
void mtl_reg_samp(int id, const samp_par *p);
void mtl_unreg_samp_range(int base, int count);
void mtl_prog_release(prog_t *p);
const prog_t *own_prog_record(const prog_t *p);   // immutable host copy of p at record/init time, keyed by serial (nvn_owner.m)
const prog_t *own_prog_find(uint64_t serial);     // immutable host copy previously registered for serial, or NULL
void mtl_prog_unpin(prog_t *p); // submit lock held: release a queued descriptor or saved binding
int mtl_sub_stream_on(void);
void mtl_prog_snapshot_pin(prog_t *copy, const prog_t *source); // retain the serial without resolving the program on the submit thread
void mtl_prog_snapshot(prog_t *copy, const prog_t *source); // submit lock held: retain compiled shaders behind owned metadata
void mtl_prog_prefetch(const prog_t *p);   // loads a new program's shader libraries in the background (nvn_mtl.m)
void mtl_prog_forget(const prog_t *p);   // program finalize, submit lock held: drop it from every queue's bindings
// New serial (> 0, globally increasing)
uint64_t nvn_new_serial(void);
typedef void (*nvn_buffer_range_fn)(uint64_t addr, uint64_t size);
void nvn_buffer_write_ranges(uint64_t addr, uint64_t size, nvn_buffer_range_fn note);   // Snapshot physical destinations while a copy captures its storage
typedef int (*nvn_buffer_range_test)(uint64_t addr, uint64_t size);
int nvn_sparse_backing_hits(const void *pool, uint64_t addr, uint64_t size, nvn_buffer_range_test hits);
int nvn_sparse_backing_address_hits(uint64_t addr, uint64_t size, nvn_buffer_range_test hits);
uint64_t nvn_sparse_backing_span(uint64_t addr, uint64_t size);
int nvn_sparse_ranges_overlap(uint64_t a, uint64_t na, uint64_t b, uint64_t nb);
int nvn_sparse_read_alias(uint64_t lo, uint64_t hi);
int nvn_sparse_copy_tbuf(const void *pool, uint64_t a, uint64_t n, uint8_t *dst, uint64_t *mapped_end_out);
int nvn_vpool_unmapped(uint64_t a);
// Serials handed out from now on are above s (dm/gfx/tests/nvn_replay.m: the objects of a capture keep the live run's serials)
void nvn_serial_floor(uint64_t s);
