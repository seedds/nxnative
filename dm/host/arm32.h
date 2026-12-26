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
#define ARM32_TLS_START        0x09000000u   // guest TLS / ThreadLocalRegion pool (16 MiB)
#define ARM32_TLS_SIZE         0x01000000u
#define ARM32_AUX_START        0x0A000000u   // arm32_alloc_aux: argv, strings, movie input, helper stacks, system fonts (96 MiB: 0x0A000000..0x10000000)
#define ARM32_AUX_SIZE         0x06000000u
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
#ifndef __ASSEMBLER__
typedef struct arm32_mod_desc {
    uint32_t guest_base;     // +0x00: 32-bit guest load base (64 KiB aligned)
    uint32_t text_size;      // +0x04: byte size of original .text
    uint8_t *tr_base;        // +0x08: host RX pointer to translated AArch64 code
    const uint32_t *tr_off;  // +0x10: byte offsets into tr_base, indexed by (guest_text_off >> 2)
    const char *name;        // +0x18: module name
    uint32_t image_size;     // +0x20: total mapped ELF32 image size (including bss)
    uint32_t thumb_count;    // +0x24: sorted (odd guest offset, translated offset) pairs after tr_off
} arm32_mod_desc_t;

// Thumb PCs include the state bit. Keep the dense ARM lookup unchanged.
static inline uint8_t *arm32_thumb_target(const arm32_mod_desc_t *d, uint32_t pc) {
    if (!d || !(pc & 1) || pc - d->guest_base >= d->text_size) return NULL;
    const uint32_t *pairs = d->tr_off + d->text_size / 4;
    uint32_t lo = 0, hi = d->thumb_count, key = pc - d->guest_base;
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

#ifndef __ASSEMBLER__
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

void arm32_enter(arm32_ctx_t *ctx, uint32_t entry_pc);
void arm32_dispatch_indirect(void);
void arm32_svc_trampoline(void);
void arm32_fallback_trampoline(void);
void arm32_cntpct_trampoline(void);
void arm32_hle_trampoline(void);
#endif
