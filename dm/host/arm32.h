// Shared ABI and runtime context for AOT-translated 32-bit ARM (AArch32) Switch modules.
// Guest 32-bit addresses [0, 4 GiB) live inside a reserved 4 GiB host window (g_guest32_base, held in x28).
// Translated AArch64 code runs on the host stack while guest sp is w13 (offset in g_guest32_base).
#pragma once
#ifndef __ASSEMBLER__
#include <stddef.h>
#include <stdint.h>
#endif

// Synthetic 32-bit guest address ranges (unmapped PROT_NONE inside g_guest32_base)
// HLE32 trampolines: slot k -> ARM32_HLE_BASE + k * 4 (up to 65536 slots in 256 KiB; 1 MiB reserved)
#define ARM32_HLE_BASE         0x08000000u
#define ARM32_HLE_END          0x08100000u
#define ARM32_HLE_MAX_SLOTS    65536u
// Sentinel LR placed by arm32_call(): jumping here exits back to the C host caller
#define ARM32_RETURN_SENTINEL  0x08FFFFFCu

// Guest 32-bit address space regions inside [g_guest32_base, g_guest32_base + 4 GiB)
#define ARM32_MOD_START        0x00400000u   // guest ELF32 modules (aligned to 64 KiB)
#define ARM32_MOD_END          0x08000000u   // 124 MiB for modules
#define ARM32_TLS_START        0x0A000000u   // guest TLS / ThreadLocalRegion pool (16 MiB)
#define ARM32_TLS_SIZE         0x01000000u
#define ARM32_AUX_START        0x0B000000u   // guest scratch/argv/env/movie input allocations (80 MiB: 0x0B000000..0x10000000)
#define ARM32_AUX_SIZE         0x05000000u
#define ARM32_STACK_START      0x10000000u   // Horizon stack region (256 MiB)
#define ARM32_STACK_SIZE       0x10000000u
#define ARM32_ALIAS_START      0x20000000u   // Horizon alias region (256 MiB)
#define ARM32_ALIAS_SIZE       0x10000000u
#define ARM32_HEAP_START       0x30000000u   // Horizon heap region (3.218 GiB: 0x30000000..0xFE000000, fits Switch app_pool 0xCD500000)
#define ARM32_HEAP_SIZE        0xCE000000u

// Header at offset 0 of a .tr.idx file
#define ARM32_TR_MAGIC         0x32335241u   // "AR32"
#define ARM32_TR_VERSION       1u

// Per-module descriptor for fast indirect branch lookup: g_arm32_mod_dir[pc >> 16]
// Offsets are relied on by arm32_entry.S; verified by _Static_assert below.
#define ARM32_MOD_GBASE_OFF      0x00
#define ARM32_MOD_TEXTSZ_OFF     0x04
#define ARM32_MOD_TRBASE_OFF     0x08
#define ARM32_MOD_TROFF_OFF      0x10
#define ARM32_MOD_THUMB_CNT_OFF  0x24
#define ARM32_MOD_THUMB_OFF_OFF  0x28
#define ARM32_MOD_THUMB_MIN_OFF  0x30
#define ARM32_MOD_THUMB_SPAN_OFF 0x34

#ifndef __ASSEMBLER__
typedef struct arm32_mod_desc {
    uint32_t guest_base;       // +0x00: 32-bit guest load base (64 KiB aligned)
    uint32_t text_size;        // +0x04: byte size of original .text
    uint8_t *tr_base;          // +0x08: host RX pointer to translated AArch64 code
    const uint32_t *tr_off;    // +0x10: byte offsets into tr_base, indexed by (guest_text_off >> 2)
    const char *name;          // +0x18: module name
    uint32_t image_size;       // +0x20: total mapped ELF32 image size (including bss)
    uint32_t thumb_count;      // +0x24: sorted (odd guest offset, translated offset) pairs after tr_off
    const uint32_t *thumb_off; // +0x28: optional O(1) dense Thumb offset table for [thumb_min..), UINT32_MAX = empty
    uint32_t thumb_min;        // +0x30: lowest Thumb guest offset (even, pc & ~1)
    uint32_t thumb_span;       // +0x34: number of 2-byte slots in thumb_off (0 if unbuilt)
} arm32_mod_desc_t;

_Static_assert(offsetof(arm32_mod_desc_t, guest_base)  == ARM32_MOD_GBASE_OFF, "guest_base");
_Static_assert(offsetof(arm32_mod_desc_t, text_size)   == ARM32_MOD_TEXTSZ_OFF, "text_size");
_Static_assert(offsetof(arm32_mod_desc_t, tr_base)     == ARM32_MOD_TRBASE_OFF, "tr_base");
_Static_assert(offsetof(arm32_mod_desc_t, tr_off)      == ARM32_MOD_TROFF_OFF, "tr_off");
_Static_assert(offsetof(arm32_mod_desc_t, thumb_count) == ARM32_MOD_THUMB_CNT_OFF, "thumb_count");
_Static_assert(offsetof(arm32_mod_desc_t, thumb_off)   == ARM32_MOD_THUMB_OFF_OFF, "thumb_off");
_Static_assert(offsetof(arm32_mod_desc_t, thumb_min)   == ARM32_MOD_THUMB_MIN_OFF, "thumb_min");
_Static_assert(offsetof(arm32_mod_desc_t, thumb_span)  == ARM32_MOD_THUMB_SPAN_OFF, "thumb_span");

// Plan a dense O(1) 2-byte-indexed Thumb offset table covering [min_even .. max_even].
// Returns 1 if dense table is worthwhile (<= 1 MiB or <= 8 slots/entry, capped at 32 MiB), else 0.
static inline int arm32_thumb_table_plan(const arm32_mod_desc_t *d, uint32_t *out_min, uint32_t *out_span) {
    if (!d || !d->thumb_count || !d->tr_off) return 0;
    const uint32_t *pairs = d->tr_off + d->text_size / 4;
    uint32_t min_even = pairs[0] & ~1u;
    uint32_t max_even = pairs[2 * (d->thumb_count - 1)] & ~1u;
    if (max_even < min_even) return 0;
    uint32_t span = ((max_even - min_even) >> 1) + 1u;
    if (span > 8388608u || (span > 262144u && (uint64_t)span > (uint64_t)d->thumb_count * 8u)) return 0;
    *out_min = min_even;
    *out_span = span;
    return 1;
}

static inline void arm32_thumb_table_fill(arm32_mod_desc_t *d, uint32_t *buf, uint32_t min_even, uint32_t span) {
    for (uint32_t i = 0; i < span; i++) buf[i] = 0xFFFFFFFFu;
    const uint32_t *pairs = d->tr_off + d->text_size / 4;
    for (uint32_t i = 0; i < d->thumb_count; i++) {
        uint32_t idx = (pairs[2 * i] - min_even) >> 1;
        if (idx < span) buf[idx] = pairs[2 * i + 1];
    }
    d->thumb_off = buf;
    d->thumb_min = min_even;
    d->thumb_span = span;
}

// Thumb PCs include the state bit. Use the dense O(1) table when present, else binary search.
static inline uint8_t *arm32_thumb_target(const arm32_mod_desc_t *d, uint32_t pc) {
    if (!d || !(pc & 1) || pc - d->guest_base >= d->text_size) return NULL;
    uint32_t key = pc - d->guest_base;
    if (d->thumb_off && d->thumb_span) {
        uint32_t idx = (key - d->thumb_min) >> 1;
        if (idx >= d->thumb_span) return NULL;
        uint32_t off = d->thumb_off[idx];
        return off != 0xFFFFFFFFu ? d->tr_base + off : NULL;
    }
    const uint32_t *pairs = d->tr_off + d->text_size / 4;
    uint32_t lo = 0, hi = d->thumb_count;
    while (lo < hi) {
        uint32_t mid = lo + (hi - lo) / 2;
        if (pairs[2 * mid] == key) return d->tr_base + pairs[2 * mid + 1];
        if (pairs[2 * mid] < key) lo = mid + 1;
        else hi = mid;
    }
    return NULL;
}
#endif

// Per-thread CPU state (pointer held in x19 during translated execution).
// Offsets are relied on by arm32_xlate.c and arm32_entry.S; verified by _Static_assert.
#define ARM32_CTX_R_OFF          0x00
#define ARM32_CTX_NZCV_OFF       0x40
#define ARM32_CTX_QGE_OFF        0x44
#define ARM32_CTX_FPSCR_NZCV_OFF 0x48
#define ARM32_CTX_FPSCR_OFF      0x4C
#define ARM32_CTX_TLS32_OFF      0x50
#define ARM32_CTX_TPIDRURW_OFF   0x54
#define ARM32_CTX_V_OFF          0x60
#define ARM32_CTX_SVC_TRAMP_OFF  0x160
#define ARM32_CTX_FB_TRAMP_OFF   0x168
#define ARM32_CTX_CNT_TRAMP_OFF  0x170
#define ARM32_CTX_HLE_TRAMP_OFF  0x178
#define ARM32_CTX_MOD_DIR_OFF    0x180
#define ARM32_CTX_GBASE_OFF      0x188
#define ARM32_CTX_HOST_SP_OFF    0x190
#define ARM32_CTX_CALL_LR_OFF    0x198
#define ARM32_CTX_RAS_IDX_OFF    0x1A0
#define ARM32_CTX_RAS_OFF        0x1B0
#define ARM32_RAS_ENTRIES        32u
#define ARM32_RAS_MASK           0x1F0u

#ifndef __ASSEMBLER__
typedef struct arm32_ras_ent {
    uint64_t host_pc;          // +0x00: translated AArch64 return address
    uint64_t guest_pc;         // +0x08: zero-extended 32-bit guest LR (0 = empty sentinel)
} arm32_ras_ent_t;

typedef struct arm32_ctx {
    uint32_t r[16];            // +0x00: r0..r14, r15 (pc on trap/svc/hle)
    uint32_t nzcv;             // +0x40: AArch64 NZCV bits [31:28]
    uint32_t q_ge;             // +0x44: CPSR Q (bit 27) and GE[3:0] (bits 19:16)
    uint32_t fpscr_nzcv;       // +0x48: VFP FPSCR NZCV bits [31:28]
    uint32_t fpscr;            // +0x4C: full FPSCR
    uint32_t tls32;            // +0x50: guest 32-bit TPIDRURO (Horizon TLR)
    uint32_t tpidrurw;         // +0x54: guest 32-bit TPIDRURW
    uint32_t pad0[2];          // +0x58
    uint8_t  v[16 * 16];       // +0x60: q0..q15 (16-byte aligned)
    void    *svc_tramp;        // +0x160
    void    *fallback_tramp;   // +0x168
    void    *cntpct_tramp;     // +0x170
    void    *hle_tramp;        // +0x178
    void    *mod_dir;          // +0x180
    uint8_t *guest_base;       // +0x188
    uint64_t host_sp_save;     // +0x190
    uint64_t call_lr;          // +0x198
    uint32_t ras_idx;          // +0x1A0: current byte offset in ras[] (0..ARM32_RAS_MASK, step 16)
    uint32_t pad1[3];          // +0x1A4..0x1AF
    arm32_ras_ent_t ras[ARM32_RAS_ENTRIES]; // +0x1B0: shadow return address stack (512 bytes)
} arm32_ctx_t;

_Static_assert(offsetof(arm32_ctx_t, r) == ARM32_CTX_R_OFF, "r");
_Static_assert(offsetof(arm32_ctx_t, nzcv) == ARM32_CTX_NZCV_OFF, "nzcv");
_Static_assert(offsetof(arm32_ctx_t, q_ge) == ARM32_CTX_QGE_OFF, "q_ge");
_Static_assert(offsetof(arm32_ctx_t, fpscr_nzcv) == ARM32_CTX_FPSCR_NZCV_OFF, "fpscr_nzcv");
_Static_assert(offsetof(arm32_ctx_t, fpscr) == ARM32_CTX_FPSCR_OFF, "fpscr");
_Static_assert(offsetof(arm32_ctx_t, tls32) == ARM32_CTX_TLS32_OFF, "tls32");
_Static_assert(offsetof(arm32_ctx_t, tpidrurw) == ARM32_CTX_TPIDRURW_OFF, "tpidrurw");
_Static_assert(offsetof(arm32_ctx_t, v) == ARM32_CTX_V_OFF, "v");
_Static_assert(offsetof(arm32_ctx_t, svc_tramp) == ARM32_CTX_SVC_TRAMP_OFF, "svc_tramp");
_Static_assert(offsetof(arm32_ctx_t, fallback_tramp) == ARM32_CTX_FB_TRAMP_OFF, "fallback_tramp");
_Static_assert(offsetof(arm32_ctx_t, cntpct_tramp) == ARM32_CTX_CNT_TRAMP_OFF, "cntpct_tramp");
_Static_assert(offsetof(arm32_ctx_t, hle_tramp) == ARM32_CTX_HLE_TRAMP_OFF, "hle_tramp");
_Static_assert(offsetof(arm32_ctx_t, mod_dir) == ARM32_CTX_MOD_DIR_OFF, "mod_dir");
_Static_assert(offsetof(arm32_ctx_t, guest_base) == ARM32_CTX_GBASE_OFF, "guest_base");
_Static_assert(offsetof(arm32_ctx_t, host_sp_save) == ARM32_CTX_HOST_SP_OFF, "host_sp_save");
_Static_assert(offsetof(arm32_ctx_t, ras_idx) == ARM32_CTX_RAS_IDX_OFF, "ras_idx");
_Static_assert(offsetof(arm32_ctx_t, ras) == ARM32_CTX_RAS_OFF, "ras");
_Static_assert(sizeof(arm32_ras_ent_t) == 16, "ras_ent");

// Pre-compiled HLE bridge signature descriptor (compiled once at arm32_hle_register time).
#define ARM32_HLE_MAX_ARGS 16u
enum {
    ARM32_HLE_ARG_I = 0, ARM32_HLE_ARG_S, ARM32_HLE_ARG_L, ARM32_HLE_ARG_P,
    ARM32_HLE_ARG_O, ARM32_HLE_ARG_H, ARM32_HLE_ARG_X, ARM32_HLE_ARG_Z,
    ARM32_HLE_ARG_Q, ARM32_HLE_ARG_F, ARM32_HLE_ARG_D
};
enum {
    ARM32_HLE_RET_V = 0, ARM32_HLE_RET_I, ARM32_HLE_RET_L, ARM32_HLE_RET_R,
    ARM32_HLE_RET_P, ARM32_HLE_RET_S, ARM32_HLE_RET_F, ARM32_HLE_RET_D
};
#define ARM32_HLE_F_FAST_INT  (1u << 0) // 0..4 simple {i,s,P} args, ret in {v,i,P,l}, no fp/stack/out/sret
#define ARM32_HLE_F_HAS_OUT   (1u << 1) // has Z or Q out-pointer args
#define ARM32_HLE_F_HAS_CLOSE (1u << 2) // has X handle-close arg
#define ARM32_HLE_F_ALL_FLOAT (1u << 3) // nf > 0 and every fp arg is single-precision float

typedef struct arm32_hle_desc {
    uint8_t ret_kind;
    uint8_t nargs;
    uint8_t ni;
    uint8_t nf;
    uint8_t float_mask;
    uint8_t ptr_mask;          // for FAST_INT: bit k = arg k is 'P'
    uint8_t sext_mask;         // for FAST_INT: bit k = arg k is 's'
    uint8_t flags;
    uint8_t args[ARM32_HLE_MAX_ARGS];
} arm32_hle_desc_t;

static inline int arm32_hle_compile_sig(const char *sig, arm32_hle_desc_t *d) {
    if (!sig || !sig[0] || sig[1] != ':') return 0;
    d->nargs = 0; d->ni = 0; d->nf = 0;
    d->float_mask = 0; d->ptr_mask = 0; d->sext_mask = 0; d->flags = 0;
    switch (sig[0]) {
    case 'v': d->ret_kind = ARM32_HLE_RET_V; break;
    case 'i': d->ret_kind = ARM32_HLE_RET_I; break;
    case 'l': d->ret_kind = ARM32_HLE_RET_L; break;
    case 'R': d->ret_kind = ARM32_HLE_RET_R; break;
    case 'P': d->ret_kind = ARM32_HLE_RET_P; break;
    case 'S': d->ret_kind = ARM32_HLE_RET_S; break;
    case 'f': d->ret_kind = ARM32_HLE_RET_F; break;
    case 'd': d->ret_kind = ARM32_HLE_RET_D; break;
    default: return 0;
    }
    int fast_ok = (d->ret_kind == ARM32_HLE_RET_V || d->ret_kind == ARM32_HLE_RET_I ||
                   d->ret_kind == ARM32_HLE_RET_P || d->ret_kind == ARM32_HLE_RET_L);
    for (const char *p = sig + 2; *p; p++) {
        if (d->nargs >= ARM32_HLE_MAX_ARGS) return 0;
        uint8_t idx = d->nargs;
        switch (*p) {
        case 'i': d->args[idx] = ARM32_HLE_ARG_I; d->ni++; break;
        case 's': d->args[idx] = ARM32_HLE_ARG_S; if (idx < 4) d->sext_mask |= (uint8_t)(1u << idx); d->ni++; break;
        case 'P': d->args[idx] = ARM32_HLE_ARG_P; if (idx < 4) d->ptr_mask |= (uint8_t)(1u << idx); d->ni++; break;
        case 'l': d->args[idx] = ARM32_HLE_ARG_L; d->ni++; fast_ok = 0; break;
        case 'O': d->args[idx] = ARM32_HLE_ARG_O; d->ni++; fast_ok = 0; break;
        case 'H': d->args[idx] = ARM32_HLE_ARG_H; d->ni++; fast_ok = 0; break;
        case 'X': d->args[idx] = ARM32_HLE_ARG_X; d->ni++; d->flags |= ARM32_HLE_F_HAS_CLOSE; fast_ok = 0; break;
        case 'Z': d->args[idx] = ARM32_HLE_ARG_Z; d->ni++; d->flags |= ARM32_HLE_F_HAS_OUT; fast_ok = 0; break;
        case 'Q': d->args[idx] = ARM32_HLE_ARG_Q; d->ni++; d->flags |= ARM32_HLE_F_HAS_OUT; fast_ok = 0; break;
        case 'f':
            if (d->nf >= 8) return 0;
            d->args[idx] = ARM32_HLE_ARG_F;
            d->float_mask |= (uint8_t)(1u << d->nf);
            d->nf++; fast_ok = 0; break;
        case 'd':
            if (d->nf >= 8) return 0;
            d->args[idx] = ARM32_HLE_ARG_D;
            d->nf++; fast_ok = 0; break;
        default: return 0;
        }
        if (d->ni > 12) return 0;
        d->nargs++;
    }
    if (fast_ok && d->nargs <= 4) d->flags |= ARM32_HLE_F_FAST_INT;
    if (d->nf > 0 && d->float_mask == (uint8_t)((1u << d->nf) - 1u)) d->flags |= ARM32_HLE_F_ALL_FLOAT;
    return 1;
}

// Global 32-bit mode state (strong definitions in hle_arm32.c; weak no-op defaults for standalone host unit tests)
#ifdef DM_ARM32_IMPL
extern int g_is_arm32;
extern uint8_t *g_guest32_base;
extern arm32_mod_desc_t *g_arm32_mod_dir[65536];
void arm32_runtime_init(void);
void arm32_register_module(arm32_mod_desc_t *desc);
arm32_ctx_t *arm32_thread_ctx(void);
void arm32_thread_init(uint32_t stack_top32);
uint32_t arm32_alloc_aux(size_t size, size_t align);
uint32_t arm32_dup_str(const char *s);
uint32_t arm32_call(uint32_t fn_addr32, uint32_t r0, uint32_t r1, uint32_t r2, uint32_t r3);
uint32_t arm32_call6(uint32_t fn_addr32, uint32_t r0, uint32_t r1, uint32_t r2, uint32_t r3, uint32_t s0, uint32_t s1);
uint32_t arm32_call_ctx(arm32_ctx_t *ctx, uint32_t fn_addr32);
uint32_t arm32_hle_register(const char *name);
int arm32_hle_is_forced(const char *name);
int arm32_hle_implements(const char *name);
#else
__attribute__((weak)) int g_is_arm32;
__attribute__((weak)) uint8_t *g_guest32_base;
__attribute__((weak)) void arm32_runtime_init(void) {}
__attribute__((weak)) void arm32_register_module(arm32_mod_desc_t *desc) { (void)desc; }
__attribute__((weak)) arm32_ctx_t *arm32_thread_ctx(void) { return NULL; }
__attribute__((weak)) void arm32_thread_init(uint32_t stack_top32) { (void)stack_top32; }
__attribute__((weak)) uint32_t arm32_alloc_aux(size_t size, size_t align) { (void)size; (void)align; return 0; }
__attribute__((weak)) uint32_t arm32_dup_str(const char *s) { (void)s; return 0; }
__attribute__((weak)) uint32_t arm32_call(uint32_t fn_addr32, uint32_t r0, uint32_t r1, uint32_t r2, uint32_t r3) { (void)fn_addr32; (void)r0; (void)r1; (void)r2; (void)r3; return 0; }
__attribute__((weak)) uint32_t arm32_call6(uint32_t fn_addr32, uint32_t r0, uint32_t r1, uint32_t r2, uint32_t r3, uint32_t s0, uint32_t s1) { (void)fn_addr32; (void)r0; (void)r1; (void)r2; (void)r3; (void)s0; (void)s1; return 0; }
__attribute__((weak)) uint32_t arm32_call_ctx(arm32_ctx_t *ctx, uint32_t fn_addr32) { (void)ctx; (void)fn_addr32; return 0; }
__attribute__((weak)) uint32_t arm32_hle_register(const char *name) { (void)name; return 0; }
__attribute__((weak)) int arm32_hle_is_forced(const char *name) { (void)name; return 0; }
__attribute__((weak)) int arm32_hle_implements(const char *name) { (void)name; return 0; }
#endif

static inline void *arm32_ptr(uint32_t addr32) {
    return (addr32 && g_guest32_base) ? (void *)(g_guest32_base + (uint64_t)addr32) : NULL;
}
static inline uint32_t arm32_addr(const void *host_ptr) {
    if (!host_ptr) return 0;
    uintptr_t off = (uintptr_t)host_ptr - (uintptr_t)g_guest32_base;
    return (uint32_t)off;
}
static inline uint32_t arm32_host_to_g32(uint64_t a) {
    if (!a) return 0;
    uintptr_t b = (uintptr_t)g_guest32_base;
    if (a >= b && a < b + 0x100000000ULL) return (uint32_t)(a - b);
    return (uint32_t)a;
}

static inline void arm32_hle_dispatch_fast_int(arm32_ctx_t *ctx, void *fn, const arm32_hle_desc_t *d) {
    const uint32_t *g = ctx->r;
    uint8_t pm = d->ptr_mask, sm = d->sext_mask;
    uint64_t r64 = 0;
    switch (d->nargs) {
    case 0: {
        typedef uint64_t (*fn0_t)(void);
        r64 = ((fn0_t)fn)();
        break;
    }
    case 1: {
        uint64_t a0 = (pm & 1) ? (uint64_t)(uintptr_t)arm32_ptr(g[0]) : (sm & 1) ? (uint64_t)(int64_t)(int32_t)g[0] : (uint64_t)g[0];
        typedef uint64_t (*fn1_t)(uint64_t);
        r64 = ((fn1_t)fn)(a0);
        break;
    }
    case 2: {
        uint64_t a0 = (pm & 1) ? (uint64_t)(uintptr_t)arm32_ptr(g[0]) : (sm & 1) ? (uint64_t)(int64_t)(int32_t)g[0] : (uint64_t)g[0];
        uint64_t a1 = (pm & 2) ? (uint64_t)(uintptr_t)arm32_ptr(g[1]) : (sm & 2) ? (uint64_t)(int64_t)(int32_t)g[1] : (uint64_t)g[1];
        typedef uint64_t (*fn2_t)(uint64_t, uint64_t);
        r64 = ((fn2_t)fn)(a0, a1);
        break;
    }
    case 3: {
        uint64_t a0 = (pm & 1) ? (uint64_t)(uintptr_t)arm32_ptr(g[0]) : (sm & 1) ? (uint64_t)(int64_t)(int32_t)g[0] : (uint64_t)g[0];
        uint64_t a1 = (pm & 2) ? (uint64_t)(uintptr_t)arm32_ptr(g[1]) : (sm & 2) ? (uint64_t)(int64_t)(int32_t)g[1] : (uint64_t)g[1];
        uint64_t a2 = (pm & 4) ? (uint64_t)(uintptr_t)arm32_ptr(g[2]) : (sm & 4) ? (uint64_t)(int64_t)(int32_t)g[2] : (uint64_t)g[2];
        typedef uint64_t (*fn3_t)(uint64_t, uint64_t, uint64_t);
        r64 = ((fn3_t)fn)(a0, a1, a2);
        break;
    }
    default: {
        uint64_t a0 = (pm & 1) ? (uint64_t)(uintptr_t)arm32_ptr(g[0]) : (sm & 1) ? (uint64_t)(int64_t)(int32_t)g[0] : (uint64_t)g[0];
        uint64_t a1 = (pm & 2) ? (uint64_t)(uintptr_t)arm32_ptr(g[1]) : (sm & 2) ? (uint64_t)(int64_t)(int32_t)g[1] : (uint64_t)g[1];
        uint64_t a2 = (pm & 4) ? (uint64_t)(uintptr_t)arm32_ptr(g[2]) : (sm & 4) ? (uint64_t)(int64_t)(int32_t)g[2] : (uint64_t)g[2];
        uint64_t a3 = (pm & 8) ? (uint64_t)(uintptr_t)arm32_ptr(g[3]) : (sm & 8) ? (uint64_t)(int64_t)(int32_t)g[3] : (uint64_t)g[3];
        typedef uint64_t (*fn4_t)(uint64_t, uint64_t, uint64_t, uint64_t);
        r64 = ((fn4_t)fn)(a0, a1, a2, a3);
        break;
    }
    }
    switch (d->ret_kind) {
    case ARM32_HLE_RET_V: break;
    case ARM32_HLE_RET_I: ctx->r[0] = (uint32_t)r64; break;
    case ARM32_HLE_RET_P: ctx->r[0] = arm32_host_to_g32(r64); break;
    case ARM32_HLE_RET_L: ctx->r[0] = (uint32_t)r64; ctx->r[1] = (uint32_t)(r64 >> 32); break;
    default: break;
    }
}

void arm32_enter(arm32_ctx_t *ctx, uint32_t entry_pc);
void arm32_dispatch_indirect(void);
void arm32_svc_trampoline(void);
void arm32_fallback_trampoline(void);
void arm32_cntpct_trampoline(void);
void arm32_hle_trampoline(void);
#endif
