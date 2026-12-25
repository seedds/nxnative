// AOT ARMv8-A AArch32 -> AArch64 static binary translator for 32-bit Switch NSOs.
// Translates each 4-byte word in .text to AArch64 machine code targeting dm/host/arm32_entry.S's ABI:
//   w0..w12 = guest r0..r12, w13 = guest sp, w14 = guest lr, w21 = CPSR Q/GE,
//   x15..x17, x25..x26 = scratch, x18 = Apple reserved (never touched),
//   x19 = arm32_ctx_t *, x20 = g_arm32_mod_dir, x27 = arm32_dispatch_indirect,
//   x28 = g_guest32_base (4 GiB window), v0..v15 = guest q0..q15, v16..v31 = scratch, NZCV = CPSR NZCV.
// Meta page sits at tr_base - 0x4000 (16 KiB RW page); meta_page[0] holds uint32_t mod_guest_base32.
#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "../host/arm32.h"

#define REG_SP       31
#define REG_ZR       31
#define REG_LR       30
#define REG_X15      15
#define REG_X16      16
#define REG_X17      17
#define REG_CTX      19
#define REG_QGE      21
#define REG_RAS_BASE 22
#define REG_RAS_IDX  23
#define REG_RAS_LEAF 24
#define REG_X25      25
#define REG_X26      26
#define REG_DISP     27
#define REG_BASE     28

// ---- Dynamic code buffer and branch fixups ----
typedef struct {
    uint32_t pc, kind, arg, w;
} thumb_rec_t;

typedef struct {
    uint32_t tr_idx;       // index in buf->code of placeholder B / BL instruction
    uint32_t guest_target; // guest .text byte offset of branch target (bit 0 = Thumb)
    uint8_t  is_bl;        // 1 = BL (pushes hardware RAS), 0 = B
} br_fixup_t;

typedef struct {
    uint32_t *code;
    size_t len, cap;
    br_fixup_t *fix;
    size_t nfix, fixcap;
    uint32_t text_size;
    uint32_t cur_off;      // current guest .text byte offset
    uint32_t n_lowered, n_fallback;
    uint8_t live_flags;    // {N=8, Z=4, C=2, V=1} live after current insn (0xF = conservative)
    int fuse_vcmp_vmrs;    // 1 if uncond VCMP is immediately followed by uncond VMRS APSR_nzcv, FPSCR
    size_t vcmp_skip_idx;  // placeholder B index emitted by fused VCMP (0 if none)
    const thumb_rec_t *trecs;
    size_t ntrecs;
} emit_t;

static void emit(emit_t *e, uint32_t insn) {
    if (e->len == e->cap) {
        e->cap = e->cap ? e->cap * 2 : 65536;
        e->code = realloc(e->code, e->cap * sizeof(uint32_t));
        if (!e->code) { fprintf(stderr, "arm32_xlate: out of memory\n"); exit(1); }
    }
    e->code[e->len++] = insn;
}

static void add_fixup_ex(emit_t *e, uint32_t tr_idx, uint32_t guest_target, uint8_t is_bl) {
    if (e->nfix == e->fixcap) {
        e->fixcap = e->fixcap ? e->fixcap * 2 : 16384;
        e->fix = realloc(e->fix, e->fixcap * sizeof(br_fixup_t));
        if (!e->fix) { fprintf(stderr, "arm32_xlate: out of memory\n"); exit(1); }
    }
    e->fix[e->nfix++] = (br_fixup_t){ tr_idx, guest_target, is_bl };
}
static void add_fixup(emit_t *e, uint32_t tr_idx, uint32_t guest_target) {
    add_fixup_ex(e, tr_idx, guest_target, 0);
}

// ---- AArch64 encoders ----
static inline uint32_t a64_nop(void) { return 0xD503201Fu; }
static inline uint32_t a64_movz_w(int rd, uint16_t imm, int hw) { return 0x52800000u | ((uint32_t)hw << 21) | ((uint32_t)imm << 5) | (uint32_t)rd; }
static inline uint32_t a64_movk_w(int rd, uint16_t imm, int hw) { return 0x72800000u | ((uint32_t)hw << 21) | ((uint32_t)imm << 5) | (uint32_t)rd; }
static inline uint32_t a64_movn_w(int rd, uint16_t imm, int hw) { return 0x12800000u | ((uint32_t)hw << 21) | ((uint32_t)imm << 5) | (uint32_t)rd; }
static inline uint32_t a64_mov_w(int rd, int rm) { return 0x2A0003E0u | ((uint32_t)rm << 16) | (uint32_t)rd; }
static inline uint32_t a64_mvn_w(int rd, int rm) { return 0x2A2003E0u | ((uint32_t)rm << 16) | (uint32_t)rd; }

static void emit_mov_imm32(emit_t *e, int rd, uint32_t imm) {
    if (imm <= 0xFFFFu) { emit(e, a64_movz_w(rd, (uint16_t)imm, 0)); return; }
    if ((imm & 0xFFFFu) == 0) { emit(e, a64_movz_w(rd, (uint16_t)(imm >> 16), 1)); return; }
    uint32_t inv = ~imm;
    if (inv <= 0xFFFFu) { emit(e, a64_movn_w(rd, (uint16_t)inv, 0)); return; }
    if ((inv & 0xFFFFu) == 0) { emit(e, a64_movn_w(rd, (uint16_t)(inv >> 16), 1)); return; }
    emit(e, a64_movz_w(rd, (uint16_t)(imm & 0xFFFFu), 0));
    emit(e, a64_movk_w(rd, (uint16_t)(imm >> 16), 1));
}

static inline uint32_t a64_adr(int rd, int32_t imm21) {
    uint32_t u = (uint32_t)imm21;
    return 0x10000000u | ((u & 3u) << 29) | (((u >> 2) & 0x7FFFFu) << 5) | (uint32_t)rd;
}
static inline uint32_t a64_adrp(int rd, int64_t page_delta) {
    uint32_t immlo = (uint32_t)(page_delta & 3);
    uint32_t immhi = (uint32_t)((page_delta >> 2) & 0x7FFFF);
    return 0x90000000u | (immlo << 29) | (immhi << 5) | (uint32_t)rd;
}

static inline uint32_t a64_add_imm(int sf, int S, int rd, int rn, uint32_t imm12, int sh12) {
    return ((uint32_t)sf << 31) | ((uint32_t)S << 29) | 0x11000000u | ((uint32_t)sh12 << 22) | ((imm12 & 0xFFFu) << 10) | ((uint32_t)rn << 5) | (uint32_t)rd;
}
static inline uint32_t a64_sub_imm(int sf, int S, int rd, int rn, uint32_t imm12, int sh12) {
    return ((uint32_t)sf << 31) | ((uint32_t)S << 29) | 0x51000000u | ((uint32_t)sh12 << 22) | ((imm12 & 0xFFFu) << 10) | ((uint32_t)rn << 5) | (uint32_t)rd;
}
static inline uint32_t a64_add_reg(int sf, int S, int rd, int rn, int rm, int sh, int imm6) {
    return ((uint32_t)sf << 31) | ((uint32_t)S << 29) | 0x0B000000u | ((uint32_t)sh << 22) | ((uint32_t)rm << 16) | ((uint32_t)(imm6 & 63) << 10) | ((uint32_t)rn << 5) | (uint32_t)rd;
}
static inline uint32_t a64_sub_reg(int sf, int S, int rd, int rn, int rm, int sh, int imm6) {
    return ((uint32_t)sf << 31) | ((uint32_t)S << 29) | 0x4B000000u | ((uint32_t)sh << 22) | ((uint32_t)rm << 16) | ((uint32_t)(imm6 & 63) << 10) | ((uint32_t)rn << 5) | (uint32_t)rd;
}
static inline uint32_t a64_adc(int sf, int S, int rd, int rn, int rm) {
    return ((uint32_t)sf << 31) | ((uint32_t)S << 29) | 0x1A000000u | ((uint32_t)rm << 16) | ((uint32_t)rn << 5) | (uint32_t)rd;
}
static inline uint32_t a64_sbc(int sf, int S, int rd, int rn, int rm) {
    return ((uint32_t)sf << 31) | ((uint32_t)S << 29) | 0x5A000000u | ((uint32_t)rm << 16) | ((uint32_t)rn << 5) | (uint32_t)rd;
}
static inline uint32_t a64_log_reg(int sf, uint32_t opc, int N, int rd, int rn, int rm, int sh, int imm6) {
    return ((uint32_t)sf << 31) | (opc << 29) | 0x0A000000u | ((uint32_t)sh << 22) | ((uint32_t)N << 21) | ((uint32_t)rm << 16) | ((uint32_t)(imm6 & 63) << 10) | ((uint32_t)rn << 5) | (uint32_t)rd;
}
static inline uint32_t a64_log_imm32(uint32_t opc, int rd, int rn, int immr, int imms) {
    return (opc << 29) | 0x12000000u | ((uint32_t)(immr & 31) << 16) | ((uint32_t)(imms & 31) << 10) | ((uint32_t)rn << 5) | (uint32_t)rd;
}
// Encode a 32-bit contiguous-run (possibly wrap-around) bitmask immediate for AArch64 AND/ORR/EOR/ANDS.
static int a64_encode_log_imm32(uint32_t v, int *out_immr, int *out_imms) {
    if (v == 0 || v == 0xFFFFFFFFu) return 0;
    if ((v & 1u) && (v >> 31)) {
        uint32_t inv = ~v;
        int tz = __builtin_ctz(inv);
        uint32_t s = inv >> tz;
        if (((s + 1u) & s) != 0) return 0;
        int zeros = __builtin_popcount(inv);
        *out_immr = (32 - (tz + zeros)) & 31;
        *out_imms = (32 - zeros) - 1;
        return 1;
    }
    int tz = __builtin_ctz(v);
    uint32_t s = v >> tz;
    if (((s + 1u) & s) != 0) return 0;
    int ones = __builtin_popcount(v);
    *out_immr = (32 - tz) & 31;
    *out_imms = ones - 1;
    return 1;
}
static inline uint32_t a64_shiftv(int sf, int op2, int rd, int rn, int rm) {
    return ((uint32_t)sf << 31) | 0x1AC02000u | ((uint32_t)rm << 16) | ((uint32_t)op2 << 10) | ((uint32_t)rn << 5) | (uint32_t)rd;
}
static inline uint32_t a64_ubfm(int sf, int rd, int rn, int immr, int imms) {
    return ((uint32_t)sf << 31) | ((uint32_t)sf << 22) | 0x53000000u | ((uint32_t)(immr & 63) << 16) | ((uint32_t)(imms & 63) << 10) | ((uint32_t)rn << 5) | (uint32_t)rd;
}
static inline uint32_t a64_sbfm(int sf, int rd, int rn, int immr, int imms) {
    return ((uint32_t)sf << 31) | ((uint32_t)sf << 22) | 0x13000000u | ((uint32_t)(immr & 63) << 16) | ((uint32_t)(imms & 63) << 10) | ((uint32_t)rn << 5) | (uint32_t)rd;
}
static inline uint32_t a64_bfm(int sf, int rd, int rn, int immr, int imms) {
    return ((uint32_t)sf << 31) | ((uint32_t)sf << 22) | 0x33000000u | ((uint32_t)(immr & 63) << 16) | ((uint32_t)(imms & 63) << 10) | ((uint32_t)rn << 5) | (uint32_t)rd;
}
static inline uint32_t a64_extr(int sf, int rd, int rn, int rm, int imms) {
    return ((uint32_t)sf << 31) | ((uint32_t)sf << 22) | 0x13800000u | ((uint32_t)rm << 16) | ((uint32_t)(imms & 63) << 10) | ((uint32_t)rn << 5) | (uint32_t)rd;
}
static inline uint32_t a64_csel(int sf, int rd, int rn, int rm, int cond) {
    return ((uint32_t)sf << 31) | 0x1A800000u | ((uint32_t)rm << 16) | ((uint32_t)cond << 12) | ((uint32_t)rn << 5) | (uint32_t)rd;
}
static inline uint32_t a64_csinc(int sf, int rd, int rn, int rm, int cond) {
    return ((uint32_t)sf << 31) | 0x1A800400u | ((uint32_t)rm << 16) | ((uint32_t)cond << 12) | ((uint32_t)rn << 5) | (uint32_t)rd;
}
static inline uint32_t a64_csinv(int sf, int rd, int rn, int rm, int cond) {
    return ((uint32_t)sf << 31) | 0x5A800000u | ((uint32_t)rm << 16) | ((uint32_t)cond << 12) | ((uint32_t)rn << 5) | (uint32_t)rd;
}
static inline uint32_t a64_madd(int sf, int rd, int rn, int rm, int ra) {
    return ((uint32_t)sf << 31) | 0x1B000000u | ((uint32_t)rm << 16) | ((uint32_t)ra << 10) | ((uint32_t)rn << 5) | (uint32_t)rd;
}
static inline uint32_t a64_msub(int sf, int rd, int rn, int rm, int ra) {
    return ((uint32_t)sf << 31) | 0x1B008000u | ((uint32_t)rm << 16) | ((uint32_t)ra << 10) | ((uint32_t)rn << 5) | (uint32_t)rd;
}
static inline uint32_t a64_smaddl(int rd, int rn, int rm, int ra) {
    return 0x9B200000u | ((uint32_t)rm << 16) | ((uint32_t)ra << 10) | ((uint32_t)rn << 5) | (uint32_t)rd;
}
static inline uint32_t a64_umaddl(int rd, int rn, int rm, int ra) {
    return 0x9BA00000u | ((uint32_t)rm << 16) | ((uint32_t)ra << 10) | ((uint32_t)rn << 5) | (uint32_t)rd;
}
static inline uint32_t a64_sdiv_w(int rd, int rn, int rm) { return 0x1AC00C00u | ((uint32_t)rm << 16) | ((uint32_t)rn << 5) | (uint32_t)rd; }
static inline uint32_t a64_udiv_w(int rd, int rn, int rm) { return 0x1AC00800u | ((uint32_t)rm << 16) | ((uint32_t)rn << 5) | (uint32_t)rd; }
static inline uint32_t a64_clz_w(int rd, int rn)  { return 0x5AC01000u | ((uint32_t)rn << 5) | (uint32_t)rd; }
static inline uint32_t a64_rbit_w(int rd, int rn) { return 0x5AC00000u | ((uint32_t)rn << 5) | (uint32_t)rd; }
static inline uint32_t a64_rev_w(int rd, int rn)  { return 0x5AC00800u | ((uint32_t)rn << 5) | (uint32_t)rd; }
static inline uint32_t a64_rev16_w(int rd, int rn){ return 0x5AC00400u | ((uint32_t)rn << 5) | (uint32_t)rd; }
static inline uint32_t a64_add_uxtw(int rd, int rn, int rm) { return 0x8B204000u | ((uint32_t)rm << 16) | ((uint32_t)rn << 5) | (uint32_t)rd; }

// Memory access: unsigned offset [Xn, #uimm]
static inline uint32_t a64_ldr_uimm(int sz, int rt, int rn, uint32_t uimm) {
    return ((uint32_t)sz << 30) | 0x39400000u | (((uimm >> sz) & 0xFFFu) << 10) | ((uint32_t)rn << 5) | (uint32_t)rt;
}
static inline uint32_t a64_str_uimm(int sz, int rt, int rn, uint32_t uimm) {
    return ((uint32_t)sz << 30) | 0x39000000u | (((uimm >> sz) & 0xFFFu) << 10) | ((uint32_t)rn << 5) | (uint32_t)rt;
}
// Memory access: [Xn, Wm, uxtw]
static inline uint32_t a64_ldr_uxtw(int sz, int rt, int rn, int rm) {
    return ((uint32_t)sz << 30) | 0x38604800u | ((uint32_t)rm << 16) | ((uint32_t)rn << 5) | (uint32_t)rt;
}
static inline uint32_t a64_str_uxtw(int sz, int rt, int rn, int rm) {
    return ((uint32_t)sz << 30) | 0x38204800u | ((uint32_t)rm << 16) | ((uint32_t)rn << 5) | (uint32_t)rt;
}
static inline uint32_t a64_ldrsb_uxtw(int rt, int rn, int rm) {
    return 0x38E04800u | ((uint32_t)rm << 16) | ((uint32_t)rn << 5) | (uint32_t)rt;
}
static inline uint32_t a64_ldrsh_uxtw(int rt, int rn, int rm) {
    return 0x78E04800u | ((uint32_t)rm << 16) | ((uint32_t)rn << 5) | (uint32_t)rt;
}
// Pair loads/stores: [Xn, #simm] (32-bit scaled by 4, 64-bit scaled by 8, 128-bit Q scaled by 16)
static inline uint32_t a64_ldp_w(int rt1, int rt2, int rn, int32_t simm) {
    return 0x29400000u | ((((uint32_t)(simm >> 2)) & 0x7Fu) << 15) | ((uint32_t)rt2 << 10) | ((uint32_t)rn << 5) | (uint32_t)rt1;
}
static inline uint32_t a64_stp_w(int rt1, int rt2, int rn, int32_t simm) {
    return 0x29000000u | ((((uint32_t)(simm >> 2)) & 0x7Fu) << 15) | ((uint32_t)rt2 << 10) | ((uint32_t)rn << 5) | (uint32_t)rt1;
}
static inline uint32_t a64_ldp_x(int rt1, int rt2, int rn, int32_t simm) {
    return 0xA9400000u | ((((uint32_t)(simm >> 3)) & 0x7Fu) << 15) | ((uint32_t)rt2 << 10) | ((uint32_t)rn << 5) | (uint32_t)rt1;
}
static inline uint32_t a64_stp_x(int rt1, int rt2, int rn, int32_t simm) {
    return 0xA9000000u | ((((uint32_t)(simm >> 3)) & 0x7Fu) << 15) | ((uint32_t)rt2 << 10) | ((uint32_t)rn << 5) | (uint32_t)rt1;
}
// FP/SIMD memory access: [Xn, #uimm]
static inline uint32_t a64_ldr_s(int rt, int rn, uint32_t uimm) { return 0xBD400000u | (((uimm >> 2) & 0xFFFu) << 10) | ((uint32_t)rn << 5) | (uint32_t)rt; }
static inline uint32_t a64_str_s(int rt, int rn, uint32_t uimm) { return 0xBD000000u | (((uimm >> 2) & 0xFFFu) << 10) | ((uint32_t)rn << 5) | (uint32_t)rt; }
static inline uint32_t a64_ldr_d(int rt, int rn, uint32_t uimm) { return 0xFD400000u | (((uimm >> 3) & 0xFFFu) << 10) | ((uint32_t)rn << 5) | (uint32_t)rt; }
static inline uint32_t a64_str_d(int rt, int rn, uint32_t uimm) { return 0xFD000000u | (((uimm >> 3) & 0xFFFu) << 10) | ((uint32_t)rn << 5) | (uint32_t)rt; }
static inline uint32_t a64_ldr_q(int rt, int rn, uint32_t uimm) { return 0x3DC00000u | (((uimm >> 4) & 0xFFFu) << 10) | ((uint32_t)rn << 5) | (uint32_t)rt; }
static inline uint32_t a64_str_q(int rt, int rn, uint32_t uimm) { return 0x3D800000u | (((uimm >> 4) & 0xFFFu) << 10) | ((uint32_t)rn << 5) | (uint32_t)rt; }
static inline uint32_t a64_ldp_q(int rt1, int rt2, int rn, int32_t simm) {
    return 0xAD400000u | ((((uint32_t)(simm >> 4)) & 0x7Fu) << 15) | ((uint32_t)rt2 << 10) | ((uint32_t)rn << 5) | (uint32_t)rt1;
}
static inline uint32_t a64_stp_q(int rt1, int rt2, int rn, int32_t simm) {
    return 0xAD000000u | ((((uint32_t)(simm >> 4)) & 0x7Fu) << 15) | ((uint32_t)rt2 << 10) | ((uint32_t)rn << 5) | (uint32_t)rt1;
}

// Exclusives / acquire-release / barriers / system
static inline uint32_t a64_ldxr(int sz, int acq, int rt, int rn) {
    return ((uint32_t)sz << 30) | 0x085F7C00u | ((uint32_t)acq << 15) | ((uint32_t)rn << 5) | (uint32_t)rt;
}
static inline uint32_t a64_stxr(int sz, int rel, int rs, int rt, int rn) {
    return ((uint32_t)sz << 30) | 0x08007C00u | ((uint32_t)rs << 16) | ((uint32_t)rel << 15) | ((uint32_t)rn << 5) | (uint32_t)rt;
}
static inline uint32_t a64_ldar(int sz, int rt, int rn) { return ((uint32_t)sz << 30) | 0x08DFFC00u | ((uint32_t)rn << 5) | (uint32_t)rt; }
static inline uint32_t a64_stlr(int sz, int rt, int rn) { return ((uint32_t)sz << 30) | 0x089FFC00u | ((uint32_t)rn << 5) | (uint32_t)rt; }
static inline uint32_t a64_mrs_nzcv(int rt) { return 0xD53B4200u | (uint32_t)rt; }
static inline uint32_t a64_msr_nzcv(int rt) { return 0xD51B4200u | (uint32_t)rt; }
static inline uint32_t a64_b(int32_t imm26) { return 0x14000000u | ((uint32_t)imm26 & 0x03FFFFFFu); }
static inline uint32_t a64_bl(int32_t imm26) { return 0x94000000u | ((uint32_t)imm26 & 0x03FFFFFFu); }
static inline uint32_t a64_bcond(int cond, int32_t imm19) { return 0x54000000u | (((uint32_t)imm19 & 0x7FFFFu) << 5) | (uint32_t)cond; }
static inline uint32_t a64_cbz(int sf, int rt, int32_t imm19) { return ((uint32_t)sf << 31) | 0x34000000u | (((uint32_t)imm19 & 0x7FFFFu) << 5) | (uint32_t)rt; }
static inline uint32_t a64_cbnz(int sf, int rt, int32_t imm19) { return ((uint32_t)sf << 31) | 0x35000000u | (((uint32_t)imm19 & 0x7FFFFu) << 5) | (uint32_t)rt; }
static inline uint32_t a64_br(int rn)  { return 0xD61F0000u | ((uint32_t)rn << 5); }
static inline uint32_t a64_blr(int rn) { return 0xD63F0000u | ((uint32_t)rn << 5); }
static inline uint32_t a64_ret(void)   { return 0xD65F03C0u; }

// FP/SIMD lane & move helpers
static inline uint32_t a64_dup_s(int vd, int vn, int idx) { return 0x5E040400u | ((uint32_t)idx << 19) | ((uint32_t)vn << 5) | (uint32_t)vd; }
static inline uint32_t a64_dup_d(int vd, int vn, int idx) { return 0x5E080400u | ((uint32_t)idx << 20) | ((uint32_t)vn << 5) | (uint32_t)vd; }
static inline uint32_t a64_ins_s(int vd, int dst_idx, int vn, int src_idx) {
    return 0x6E040400u | ((uint32_t)dst_idx << 19) | ((uint32_t)src_idx << 13) | ((uint32_t)vn << 5) | (uint32_t)vd;
}
static inline uint32_t a64_ins_d(int vd, int dst_idx, int vn, int src_idx) {
    return 0x6E080400u | ((uint32_t)dst_idx << 20) | ((uint32_t)src_idx << 14) | ((uint32_t)vn << 5) | (uint32_t)vd;
}
static inline uint32_t a64_ins_w(int vd, int idx, int rn) { return 0x4E041C00u | ((uint32_t)idx << 19) | ((uint32_t)rn << 5) | (uint32_t)vd; }
static inline uint32_t a64_umov_w(int rd, int vn, int idx) { return 0x0E043C00u | ((uint32_t)idx << 19) | ((uint32_t)vn << 5) | (uint32_t)rd; }
static inline uint32_t a64_ins_x(int vd, int idx, int rn) { return 0x4E081C00u | ((uint32_t)idx << 20) | ((uint32_t)rn << 5) | (uint32_t)vd; }
static inline uint32_t a64_umov_x(int rd, int vn, int idx) { return 0x4E083C00u | ((uint32_t)idx << 20) | ((uint32_t)vn << 5) | (uint32_t)rd; }
static inline uint32_t a64_fmov_ws(int rd, int vn) { return 0x1E260000u | ((uint32_t)vn << 5) | (uint32_t)rd; }
static inline uint32_t a64_fmov_sw(int vd, int rn) { return 0x1E270000u | ((uint32_t)rn << 5) | (uint32_t)vd; }
static inline uint32_t a64_fmov_dx(int vd, int rn) { return 0x9E670000u | ((uint32_t)rn << 5) | (uint32_t)vd; }
static inline uint32_t a64_mov_v(int vd, int vn)   { return 0x4EA01C00u | ((uint32_t)vn << 16) | ((uint32_t)vn << 5) | (uint32_t)vd; } // ORR Vd.16B, Vn.16B, Vn.16B

// Emit guest_base32 + add_off into w_dst (uses x_tmp if add_off doesn't fit in 12 bits)
static void emit_load_guest_pc(emit_t *e, int rd, uint32_t off, int tmp) {
    uint64_t cur_tr_byte = (uint64_t)e->len * 4;
    int64_t page_delta = -(int64_t)((cur_tr_byte >> 12) + 4);
    emit(e, a64_adrp(rd, page_delta));
    emit(e, a64_ldr_uimm(2, rd, rd, 0));   // w_rd = meta_page[0] (mod_guest_base32)
    if (off == 0) return;
    if (off < 0x1000u) {
        emit(e, a64_add_imm(0, 0, rd, rd, off, 0));
    } else if ((off & 0xFFFu) == 0 && (off >> 12) < 0x1000u) {
        emit(e, a64_add_imm(0, 0, rd, rd, off >> 12, 1));
    } else if (off < 0x1000000u) {
        emit(e, a64_add_imm(0, 0, rd, rd, off >> 12, 1));
        emit(e, a64_add_imm(0, 0, rd, rd, off & 0xFFFu, 0));
    } else {
        emit_mov_imm32(e, tmp, off);
        emit(e, a64_add_reg(0, 0, rd, rd, tmp, 0, 0));
    }
}

// Read ARM32 reg r (0..15) into dst (if r<15 and dst==r, no-op; if r==15, loads cur_off + pc_bias)
static int read_reg(emit_t *e, int r, int scratch, int pc_bias) {
    if (r < 15) return r;
    // Use REG_X26 as tmp (never REG_X15/REG_X16, which hold live operands such as the shifter
    // operand in REG_X16 for PC-relative ALU ops at text offsets >= 16 MiB, e.g. Pikmin 3 Deluxe PLT).
    emit_load_guest_pc(e, scratch, e->cur_off + (uint32_t)pc_bias, REG_X26);
    return scratch;
}

static void emit_indirect_branch(emit_t *e, int reg_with_target) {
    if (reg_with_target != REG_X17) emit(e, a64_mov_w(REG_X17, reg_with_target));
    emit(e, a64_br(REG_DISP));
}

// Shadow RAS push (paired with AArch64 BL/BLR so returns hit the CPU hardware RAS via RET).
// Guest LR (w14) must already hold the expected 32-bit return address.
// Sets leaf register cache w24 = w14 (so leaf returns skip memory loads completely!) AND writes
// {host_ret_pc, guest_lr} to ras[w23 & 31] for arbitrary nested call depth. Uses only x15/x16, preserves w17 and NZCV.
static size_t emit_ras_push_begin(emit_t *e) {
    size_t adr_idx = e->len;
    emit(e, 0);                                                    // patched to adr x15, .Lafter_call
    emit(e, a64_add_imm(0, 0, REG_RAS_IDX, REG_RAS_IDX, 1, 0));    // w23++ (1-cycle monotonic counter)
    emit(e, a64_log_imm32(0, REG_X16, REG_RAS_IDX, 0, 4));         // w16 = w23 & 31 (off w23 critical path!)
    emit(e, a64_add_reg(1, 0, REG_X16, REG_RAS_BASE, REG_X16, 0, 4)); // x16 = x22 + (x16 << 4)
    emit(e, a64_stp_x(REG_X15, 14, REG_X16, 0));                   // ras[idx] = { host_ret_pc, guest_lr }
    emit(e, a64_mov_w(REG_RAS_LEAF, 14));                          // leaf cache w24 = guest_lr (x30 set by BL/BLR)
    return adr_idx;
}
static void emit_ras_push_end(emit_t *e, size_t adr_idx) {
    int32_t delta_bytes = (int32_t)(e->len - adr_idx) * 4;
    e->code[adr_idx] = a64_adr(REG_X15, delta_bytes);
}

// Fast predicted return:
// - Leaf hit (w24 == target): ZERO memory loads, ZERO NZCV touch, pops w23, clears w24, executes hardware RET!
// - Non-leaf / miss: branches to _arm32_dispatch_indirect, whose top checks ras[w23 & 31] and executes RET
//   without NZCV save/restore or module table lookup; true misses fall through to module lookup.
static void emit_ras_return(emit_t *e, int reg_with_target) {
    emit(e, a64_sub_reg(0, 0, REG_X15, REG_RAS_LEAF, reg_with_target, 0, 0)); // 0 iff leaf hit (preserves NZCV!)
    size_t br_miss = e->len;
    emit(e, 0);                                                    // cbnz w15, .Lmiss
    emit(e, a64_sub_imm(0, 0, REG_RAS_IDX, REG_RAS_IDX, 1, 0));    // w23--
    emit(e, a64_movz_w(REG_RAS_LEAF, 0, 0));                       // clear leaf cache (outer return uses ring)
    emit(e, a64_ret());                                            // x30 already holds host_ret_pc!
    e->code[br_miss] = a64_cbnz(0, REG_X15, (int32_t)(e->len - br_miss));
    if (reg_with_target != REG_X17) emit(e, a64_mov_w(REG_X17, reg_with_target));
    emit(e, a64_br(REG_DISP));
}

static void emit_fallback(emit_t *e, uint32_t raw_word) {
    e->n_fallback++;
    emit_load_guest_pc(e, REG_X15, e->cur_off, REG_X16);
    emit_mov_imm32(e, REG_X17, raw_word);
    emit(e, a64_ldr_uimm(3, REG_X16, REG_CTX, ARM32_CTX_FB_TRAMP_OFF));
    emit(e, a64_blr(REG_X16));
}

// Load VFP s(sn) into scratch s(dst_v) (e.g. v16)
static void emit_load_s(emit_t *e, int dst_v, int sn) {
    emit(e, a64_dup_s(dst_v, sn >> 2, sn & 3));
}
// Read-only scalar VFP s(sn): lane 0 already lives at S(sn>>2) with zero instructions!
static int load_s_reg(emit_t *e, int scratch_v, int sn) {
    if ((sn & 3) == 0) return sn >> 2;
    emit(e, a64_dup_s(scratch_v, sn >> 2, sn & 3));
    return scratch_v;
}
// Store scratch s(src_v) into VFP s(dn) without clobbering sibling lanes
static void emit_store_s(emit_t *e, int dn, int src_v) {
    emit(e, a64_ins_s(dn >> 2, dn & 3, src_v, 0));
}
// Load VFP/NEON d(dn) into scratch d(dst_v)
static void emit_load_d(emit_t *e, int dst_v, int dn) {
    emit(e, a64_dup_d(dst_v, dn >> 1, dn & 1));
}
// Read-only scalar/64-bit d(dn): even D-regs already live in lane 0 of V(dn>>1) with zero instructions!
static int load_d_reg(emit_t *e, int scratch_v, int dn) {
    if ((dn & 1) == 0) return dn >> 1;
    emit(e, a64_dup_d(scratch_v, dn >> 1, dn & 1));
    return scratch_v;
}
// Store scratch d(src_v) into VFP/NEON d(dn) without clobbering sibling half
static void emit_store_d(emit_t *e, int dn, int src_v) {
    emit(e, a64_ins_d(dn >> 1, dn & 1, src_v, 0));
}

// Compute ARM32 logical S-flag merge:
// Before the op, old NZCV is in x25 (with updated C in bit 29 if carry_updated).
// After an AArch64 op that sets N,Z in NZCV (e.g. ANDS/BICS/CMP wD,#0), combine N,Z with C,V from x25.
static void emit_merge_nz_with_cv_in_x25(emit_t *e) {
    emit(e, a64_mrs_nzcv(REG_X16));                 // x16 = {N, Z, 0, 0}
    // Keep bits [31:30] of x16 and bits [29:28] of x25:
    // bfm w25, w16, #0, #29 -> no, easier: and x16, x16, #0xC0000000; and x25, x25, #0x30000000; orr x16, x16, x25
    emit(e, a64_ubfm(0, REG_X16, REG_X16, 30, 31)); // w16 = NZ in bits 1:0
    emit(e, a64_bfm(0, REG_X25, REG_X16, 2, 1));    // insert w16[1:0] into w25[31:30] (immr=(32-30)=2, imms=1)
    emit(e, a64_msr_nzcv(REG_X25));
}

// Emit ARM32 barrel-shifted register operand into w_out (REG_X16).
// If want_carry != 0: x25 MUST already hold old NZCV; this updates x25[29] with shifter carry-out!
// If preserve_nzcv == 0 and !want_carry: register-shifted register skips saving/restoring NZCV.
// Uses REG_X15, REG_X17, REG_X26 as temporaries. Does not clobber w0..w14.
static void emit_shift_reg(emit_t *e, int rm, int shift_type, int is_reg_shift, int shift_imm_or_rs, int want_carry, int preserve_nzcv) {
    int pc_bias = is_reg_shift ? 12 : 8;
    int rm_reg = read_reg(e, rm, REG_X16, pc_bias);
    if (!is_reg_shift) {
        int sh = shift_imm_or_rs;
        if (shift_type == 0) { // LSL #sh
            if (sh == 0) {
                if (rm_reg != REG_X16) emit(e, a64_mov_w(REG_X16, rm_reg));
                return;
            }
            if (want_carry) {
                // carry = (rm >> (32 - sh)) & 1 -> insert into w25[29]
                emit(e, a64_ubfm(0, REG_X15, rm_reg, 32 - sh, 32 - sh));
                emit(e, a64_bfm(0, REG_X25, REG_X15, 3, 0)); // bit 29: immr=32-29=3, imms=0
            }
            emit(e, a64_ubfm(0, REG_X16, rm_reg, 32 - sh, 31 - sh));
        } else if (shift_type == 1) { // LSR #(sh==0 ? 32 : sh)
            if (sh == 0) {
                if (want_carry) {
                    emit(e, a64_ubfm(0, REG_X15, rm_reg, 31, 31));
                    emit(e, a64_bfm(0, REG_X25, REG_X15, 3, 0));
                }
                emit(e, a64_movz_w(REG_X16, 0, 0));
            } else {
                if (want_carry) {
                    emit(e, a64_ubfm(0, REG_X15, rm_reg, sh - 1, sh - 1));
                    emit(e, a64_bfm(0, REG_X25, REG_X15, 3, 0));
                }
                emit(e, a64_ubfm(0, REG_X16, rm_reg, sh, 31));
            }
        } else if (shift_type == 2) { // ASR #(sh==0 ? 32 : sh)
            if (sh == 0) {
                if (want_carry) {
                    emit(e, a64_ubfm(0, REG_X15, rm_reg, 31, 31));
                    emit(e, a64_bfm(0, REG_X25, REG_X15, 3, 0));
                }
                emit(e, a64_sbfm(0, REG_X16, rm_reg, 31, 31));
            } else {
                if (want_carry) {
                    emit(e, a64_ubfm(0, REG_X15, rm_reg, sh - 1, sh - 1));
                    emit(e, a64_bfm(0, REG_X25, REG_X15, 3, 0));
                }
                emit(e, a64_sbfm(0, REG_X16, rm_reg, sh, 31));
            }
        } else { // ROR #sh, or RRX if sh == 0
            if (sh == 0) { // RRX: (old_C << 31) | (rm >> 1); carry = rm[0]
                if (!want_carry) emit(e, a64_mrs_nzcv(REG_X25));
                emit(e, a64_ubfm(0, REG_X15, REG_X25, 29, 29)); // old C
                if (want_carry) {
                    emit(e, a64_bfm(0, REG_X25, rm_reg, 3, 0)); // new C = rm[0]
                }
                emit(e, a64_ubfm(0, REG_X16, rm_reg, 1, 31));
                emit(e, a64_bfm(0, REG_X16, REG_X15, 1, 0));    // insert old C at bit 31 (immr=1, imms=0)
            } else {
                if (want_carry) {
                    emit(e, a64_ubfm(0, REG_X15, rm_reg, sh - 1, sh - 1));
                    emit(e, a64_bfm(0, REG_X25, REG_X15, 3, 0));
                }
                emit(e, a64_extr(0, REG_X16, rm_reg, rm_reg, sh));
            }
        }
        return;
    }

    // Register-shifted register: shift amount is Rs[7:0] (may be >= 32! AArch64 shiftv masks mod 32!)
    // Preserve NZCV across our comparisons only when live or needed by the consuming op!
    int rs = shift_imm_or_rs;
    int restore_nzcv = (!want_carry && preserve_nzcv);
    if (restore_nzcv) emit(e, a64_mrs_nzcv(REG_X25));
    emit(e, a64_ubfm(0, REG_X15, rs, 0, 7)); // w15 = shift & 0xFF
    if (rm_reg != REG_X16) emit(e, a64_mov_w(REG_X16, rm_reg));

    // If shift == 0: result = rm, carry unchanged
    size_t br_zero = e->len; emit(e, 0); // cbz w15, done
    if (shift_type == 0) { // LSL Rs
        // if w15 < 32: carry = (w16 >> (32 - w15)) & 1; w16 <<= w15
        // if w15 == 32: carry = w16 & 1; w16 = 0
        // if w15 > 32: carry = 0; w16 = 0
        emit(e, a64_sub_imm(0, 1, REG_ZR, REG_X15, 32, 0)); // cmp w15, #32
        size_t br_ge32 = e->len; emit(e, 0); // b.hs ge32
        if (want_carry) {
            emit(e, a64_movz_w(REG_X17, 32, 0));
            emit(e, a64_sub_reg(0, 0, REG_X17, REG_X17, REG_X15, 0, 0));
            emit(e, a64_shiftv(0, 1, REG_X17, REG_X16, REG_X17)); // lsrv
            emit(e, a64_bfm(0, REG_X25, REG_X17, 3, 0));
        }
        emit(e, a64_shiftv(0, 0, REG_X16, REG_X16, REG_X15)); // lslv
        size_t br_done1 = e->len; emit(e, 0);
        e->code[br_ge32] = a64_bcond(2 /*hs*/, (int32_t)(e->len - br_ge32));
        if (want_carry) {
            // eq -> carry = w16[0], hi -> carry = 0
            emit(e, a64_csel(0, REG_X17, REG_X16, REG_ZR, 0 /*eq*/));
            emit(e, a64_bfm(0, REG_X25, REG_X17, 3, 0));
        }
        emit(e, a64_movz_w(REG_X16, 0, 0));
        e->code[br_done1] = a64_b((int32_t)(e->len - br_done1));
    } else if (shift_type == 1) { // LSR Rs
        emit(e, a64_sub_imm(0, 1, REG_ZR, REG_X15, 32, 0));
        size_t br_ge32 = e->len; emit(e, 0);
        if (want_carry) {
            emit(e, a64_sub_imm(0, 0, REG_X17, REG_X15, 1, 0));
            emit(e, a64_shiftv(0, 1, REG_X17, REG_X16, REG_X17));
            emit(e, a64_bfm(0, REG_X25, REG_X17, 3, 0));
        }
        emit(e, a64_shiftv(0, 1, REG_X16, REG_X16, REG_X15));
        size_t br_done1 = e->len; emit(e, 0);
        e->code[br_ge32] = a64_bcond(2 /*hs*/, (int32_t)(e->len - br_ge32));
        if (want_carry) {
            emit(e, a64_ubfm(0, REG_X17, REG_X16, 31, 31));
            emit(e, a64_csel(0, REG_X17, REG_X17, REG_ZR, 0 /*eq*/));
            emit(e, a64_bfm(0, REG_X25, REG_X17, 3, 0));
        }
        emit(e, a64_movz_w(REG_X16, 0, 0));
        e->code[br_done1] = a64_b((int32_t)(e->len - br_done1));
    } else if (shift_type == 2) { // ASR Rs
        emit(e, a64_sub_imm(0, 1, REG_ZR, REG_X15, 32, 0));
        size_t br_ge32 = e->len; emit(e, 0);
        if (want_carry) {
            emit(e, a64_sub_imm(0, 0, REG_X17, REG_X15, 1, 0));
            emit(e, a64_shiftv(0, 2, REG_X17, REG_X16, REG_X17));
            emit(e, a64_bfm(0, REG_X25, REG_X17, 3, 0));
        }
        emit(e, a64_shiftv(0, 2, REG_X16, REG_X16, REG_X15));
        size_t br_done1 = e->len; emit(e, 0);
        e->code[br_ge32] = a64_bcond(2 /*hs*/, (int32_t)(e->len - br_ge32));
        if (want_carry) {
            emit(e, a64_ubfm(0, REG_X17, REG_X16, 31, 31));
            emit(e, a64_bfm(0, REG_X25, REG_X17, 3, 0));
        }
        emit(e, a64_sbfm(0, REG_X16, REG_X16, 31, 31));
        e->code[br_done1] = a64_b((int32_t)(e->len - br_done1));
    } else { // ROR Rs (Rs > 0: AArch64 rorv masks mod 32, exact for result; carry = result[31]!)
        emit(e, a64_shiftv(0, 3, REG_X16, REG_X16, REG_X15));
        if (want_carry) {
            emit(e, a64_ubfm(0, REG_X17, REG_X16, 31, 31));
            emit(e, a64_bfm(0, REG_X25, REG_X17, 3, 0));
        }
    }
    e->code[br_zero] = a64_cbz(0, REG_X15, (int32_t)(e->len - br_zero));
    if (restore_nzcv) emit(e, a64_msr_nzcv(REG_X25));
}

// ---- VFP / NEON helpers ----
static uint32_t vfp_expand_imm32(uint32_t imm8) {
    uint32_t s = (imm8 >> 7) & 1;
    uint32_t b = (imm8 >> 6) & 1;
    uint32_t exp = ((b ^ 1) << 7) | (b ? 0x7Cu : 0u) | ((imm8 >> 4) & 3);
    uint32_t frac = (imm8 & 0xFu) << 19;
    return (s << 31) | (exp << 23) | frac;
}
static uint64_t vfp_expand_imm64(uint32_t imm8) {
    uint64_t s = (imm8 >> 7) & 1;
    uint64_t b = (imm8 >> 6) & 1;
    uint64_t exp = ((b ^ 1) << 10) | (b ? 0x3FCull : 0ull) | ((imm8 >> 4) & 3);
    uint64_t frac = (uint64_t)(imm8 & 0xFu) << 48;
    return (s << 63) | (exp << 52) | frac;
}

static uint64_t neon_expand_imm64(uint32_t cmode, uint32_t op, uint32_t imm8) {
    uint64_t a = imm8;
    switch (cmode >> 1) {
    case 0: return a | (a << 32);
    case 1: return (a << 8) | (a << 40);
    case 2: return (a << 16) | (a << 48);
    case 3: return (a << 24) | (a << 56);
    case 4: return a | (a << 16) | (a << 32) | (a << 48);
    case 5: return (a << 8) | (a << 24) | (a << 40) | (a << 56);
    case 6: {
        uint64_t v = (cmode & 1) ? ((a << 16) | 0xFFFFu) : ((a << 8) | 0xFFu);
        return v | (v << 32);
    }
    case 7:
        if ((cmode & 1) == 0 && op == 0) {
            return a * 0x0101010101010101ull;
        } else if ((cmode & 1) == 0 && op == 1) {
            uint64_t r = 0;
            for (int i = 0; i < 8; i++) if (imm8 & (1u << i)) r |= 0xFFull << (i * 8);
            return r;
        } else if ((cmode & 1) == 1 && op == 0) {
            uint64_t f = vfp_expand_imm32(imm8);
            return f | (f << 32);
        }
        return 0;
    }
    return 0;
}

// Emit loading a 64-bit constant into X_rd
static void emit_mov_imm64(emit_t *e, int rd, uint64_t imm) {
    emit(e, 0xD2800000u | ((uint32_t)(imm & 0xFFFFu) << 5) | (uint32_t)rd);
    for (int hw = 1; hw < 4; hw++) {
        uint16_t part = (uint16_t)((imm >> (hw * 16)) & 0xFFFFu);
        if (part) emit(e, 0xF2800000u | ((uint32_t)hw << 21) | ((uint32_t)part << 5) | (uint32_t)rd);
    }
}

// ---- Translate VFP (coproc 10/11) ----
static int translate_vfp(emit_t *e, uint32_t w) {
    uint32_t coproc = (w >> 8) & 0xFu;
    int dp = (coproc == 11);
    uint32_t op1_27_25 = (w >> 25) & 7u;

    // 1. VFP Load/Store (VLDR/VSTR/VLDM/VSTM/VPUSH/VPOP) & 64-bit transfer (VMOV two core <-> d or 2s)
    if (op1_27_25 == 6) {
        uint32_t P = (w >> 24) & 1, U = (w >> 23) & 1, D = (w >> 22) & 1, W = (w >> 21) & 1, L = (w >> 20) & 1;
        int rn = (int)((w >> 16) & 0xF);
        int vd4 = (int)((w >> 12) & 0xF);
        uint32_t imm8 = w & 0xFFu;
        // 64-bit transfer between ARM core and VFP: P=0, U=0, D=1, W=0 (0xEC4..... / 0xEC5.....)
        if (P == 0 && U == 0 && D == 1 && W == 0) {
            int rt = (int)((w >> 12) & 0xF);
            int rt2 = (int)((w >> 16) & 0xF);
            int vm = (int)(w & 0xF);
            int M = (int)((w >> 5) & 1);
            int op = (int)((w >> 4) & 1);
            if (!dp && op == 1) { // VMOV Rt, Rt2, Sm, Sm+1 (or reverse)
                int sm = (vm << 1) | M;
                if (L) { // to core
                    emit(e, a64_umov_w(rt, sm >> 2, sm & 3));
                    emit(e, a64_umov_w(rt2, (sm + 1) >> 2, (sm + 1) & 3));
                } else { // from core
                    emit(e, a64_ins_w(sm >> 2, sm & 3, rt));
                    emit(e, a64_ins_w((sm + 1) >> 2, (sm + 1) & 3, rt2));
                }
                return 1;
            } else if (dp && op == 1) { // VMOV Rt, Rt2, Dm (or reverse)
                int dm = (M << 4) | vm;
                if (L) { // to core: Rt = low32, Rt2 = high32
                    emit(e, a64_umov_x(REG_X15, dm >> 1, dm & 1));
                    emit(e, a64_mov_w(rt, REG_X15));
                    emit(e, a64_ubfm(1, rt2, REG_X15, 32, 63));
                } else { // from core
                    emit(e, a64_mov_w(REG_X15, rt));
                    emit(e, a64_bfm(1, REG_X15, rt2, 32, 31)); // insert w_rt2 into x15[63:32]
                    emit(e, a64_ins_x(dm >> 1, dm & 1, REG_X15));
                }
                return 1;
            }
            return 0;
        }
        // VLDR / VSTR: P=1, W=0
        if (P == 1 && W == 0) {
            uint32_t off = imm8 * 4;
            int rn_reg = read_reg(e, rn, REG_X15, 8);
            if (U) emit(e, a64_add_imm(0, 0, REG_X15, rn_reg, off, 0));
            else   emit(e, a64_sub_imm(0, 0, REG_X15, rn_reg, off, 0));
            emit(e, a64_add_uxtw(REG_X15, REG_BASE, REG_X15));
            if (!dp) {
                int sd = (vd4 << 1) | (int)D;
                if (L) { emit(e, a64_ldr_s(16, REG_X15, 0)); emit_store_s(e, sd, 16); }
                else   { int a = load_s_reg(e, 16, sd); emit(e, a64_str_s(a, REG_X15, 0)); }
            } else {
                int dd = ((int)D << 4) | vd4;
                if (L) { emit(e, a64_ldr_d(16, REG_X15, 0)); emit_store_d(e, dd, 16); }
                else   { int a = load_d_reg(e, 16, dd); emit(e, a64_str_d(a, REG_X15, 0)); }
            }
            return 1;
        }
        // VLDM / VSTM / VPUSH / VPOP: (P=0,U=1 -> IA; P=1,U=0,W=1 -> DB)
        if ((P == 0 && U == 1) || (P == 1 && U == 0 && W == 1)) {
            uint32_t bytes = imm8 * 4;
            int count = dp ? (int)(imm8 / 2) : (int)imm8;
            int start = dp ? (((int)D << 4) | vd4) : ((vd4 << 1) | (int)D);
            if ((dp && (imm8 & 1)) || count == 0 || start + count > 32) return 0;
            if (P == 1 && U == 0) { // DB (VPUSH / VSTMDB / VLDMDB)
                emit(e, a64_sub_imm(0, 0, REG_X15, rn, bytes, 0));
                if (W) emit(e, a64_mov_w(rn, REG_X15));
            } else { // IA (VPOP / VLDMIA / VSTMIA)
                emit(e, a64_mov_w(REG_X15, rn));
                if (W) emit(e, a64_add_imm(0, 0, rn, rn, bytes, 0));
            }
            emit(e, a64_add_uxtw(REG_X15, REG_BASE, REG_X15));
            if (dp) {
                for (int k = 0; k < count; ) {
                    int dn = start + k;
                    uint32_t off = (uint32_t)k * 8;
                    if ((dn & 1) == 0 && (off & 15) == 0 && k + 3 < count) {
                        int q = dn >> 1;
                        emit(e, L ? a64_ldp_q(q, q + 1, REG_X15, (int32_t)off) : a64_stp_q(q, q + 1, REG_X15, (int32_t)off));
                        k += 4;
                    } else if ((dn & 1) == 0 && (off & 15) == 0 && k + 1 < count) {
                        int q = dn >> 1;
                        emit(e, L ? a64_ldr_q(q, REG_X15, off) : a64_str_q(q, REG_X15, off));
                        k += 2;
                    } else {
                        if (L) { emit(e, a64_ldr_d(16, REG_X15, off)); emit_store_d(e, dn, 16); }
                        else   { int a = load_d_reg(e, 16, dn); emit(e, a64_str_d(a, REG_X15, off)); }
                        k += 1;
                    }
                }
            } else {
                for (int k = 0; k < count; ) {
                    int sn = start + k;
                    uint32_t off = (uint32_t)k * 4;
                    if ((sn & 3) == 0 && (off & 15) == 0 && k + 7 < count) {
                        int q = sn >> 2;
                        emit(e, L ? a64_ldp_q(q, q + 1, REG_X15, (int32_t)off) : a64_stp_q(q, q + 1, REG_X15, (int32_t)off));
                        k += 8;
                    } else if ((sn & 3) == 0 && (off & 15) == 0 && k + 3 < count) {
                        int q = sn >> 2;
                        emit(e, L ? a64_ldr_q(q, REG_X15, off) : a64_str_q(q, REG_X15, off));
                        k += 4;
                    } else {
                        if (L) { emit(e, a64_ldr_s(16, REG_X15, off)); emit_store_s(e, sn, 16); }
                        else   { int a = load_s_reg(e, 16, sn); emit(e, a64_str_s(a, REG_X15, off)); }
                        k += 1;
                    }
                }
            }
            return 1;
        }
        return 0;
    }

    // 2. VFP Data Processing (op1_27_25 == 7, bit 4 == 0)
    if (op1_27_25 == 7 && ((w >> 4) & 1) == 0) {
        uint32_t opc1 = (w >> 20) & 0xFu;
        uint32_t opc2 = (w >> 16) & 0xFu;
        uint32_t opc3 = (w >> 6) & 3u;
        int D = (int)((w >> 22) & 1), N = (int)((w >> 7) & 1), M = (int)((w >> 5) & 1);
        int vd4 = (int)((w >> 12) & 0xF), vn4 = (int)((w >> 16) & 0xF), vm4 = (int)(w & 0xF);
        int vd = dp ? ((D << 4) | vd4) : ((vd4 << 1) | D);
        int vn = dp ? ((N << 4) | vn4) : ((vn4 << 1) | N);
        int vm = dp ? ((M << 4) | vm4) : ((vm4 << 1) | M);
        uint32_t ftype = dp ? (1u << 22) : 0u;
        uint32_t op1_nb = opc1 & 0xBu; // opc1 without bit 2 (D)

        // Binary arithmetic: VMLA/VMLS/VNMLS/VNMLA/VMUL/VNMUL/VADD/VSUB/VDIV/VFMA/VFMS/VFNMA/VFNMS
        if (op1_nb == 0 || op1_nb == 1 || op1_nb == 2 || op1_nb == 3 || op1_nb == 8 || op1_nb == 9 || op1_nb == 10) {
            int a = dp ? load_d_reg(e, 16, vn) : load_s_reg(e, 16, vn);
            int b = dp ? load_d_reg(e, 17, vm) : load_s_reg(e, 17, vm);
            if (op1_nb == 3 && (opc3 & 1) == 0) { // VADD
                emit(e, 0x1E202800u | ftype | ((uint32_t)b << 16) | ((uint32_t)a << 5) | 18u);
            } else if (op1_nb == 3 && (opc3 & 1) == 1) { // VSUB
                emit(e, 0x1E203800u | ftype | ((uint32_t)b << 16) | ((uint32_t)a << 5) | 18u);
            } else if (op1_nb == 2 && (opc3 & 1) == 0) { // VMUL
                emit(e, 0x1E200800u | ftype | ((uint32_t)b << 16) | ((uint32_t)a << 5) | 18u);
            } else if (op1_nb == 2 && (opc3 & 1) == 1) { // VNMUL: -(Vn*Vm)
                emit(e, 0x1E208800u | ftype | ((uint32_t)b << 16) | ((uint32_t)a << 5) | 18u); // FNMUL
            } else if (op1_nb == 8 && (opc3 & 1) == 0) { // VDIV
                emit(e, 0x1E201800u | ftype | ((uint32_t)b << 16) | ((uint32_t)a << 5) | 18u);
            } else if (op1_nb == 0 || op1_nb == 1) { // VMLA/VMLS/VNMLS/VNMLA (unfused!)
                int c = dp ? load_d_reg(e, 18, vd) : load_s_reg(e, 18, vd);
                emit(e, 0x1E200800u | ftype | ((uint32_t)b << 16) | ((uint32_t)a << 5) | 19u); // v19 = vn * vm
                if (op1_nb == 0 && (opc3 & 1) == 0)      // VMLA: vd + (vn*vm)
                    emit(e, 0x1E202800u | ftype | (19u << 16) | ((uint32_t)c << 5) | 18u);
                else if (op1_nb == 0 && (opc3 & 1) == 1) // VMLS: vd - (vn*vm)
                    emit(e, 0x1E203800u | ftype | (19u << 16) | ((uint32_t)c << 5) | 18u);
                else if (op1_nb == 1 && (opc3 & 1) == 0) // VNMLS: -vd + (vn*vm) = (vn*vm) - vd
                    emit(e, 0x1E203800u | ftype | ((uint32_t)c << 16) | (19u << 5) | 18u);
                else { // VNMLA: -(vd + vn*vm)
                    emit(e, 0x1E202800u | ftype | (19u << 16) | ((uint32_t)c << 5) | 18u);
                    emit(e, 0x1E214000u | ftype | (18u << 5) | 18u); // FNEG
                }
            } else if (op1_nb == 10 || op1_nb == 9) { // VFMA/VFMS/VFNMA/VFNMS
                int c = dp ? load_d_reg(e, 18, vd) : load_s_reg(e, 18, vd);
                // FMADD=0x1F000000, FMSUB=0x1F008000, FNMADD=0x1F200000, FNMSUB=0x1F208000 (type in bits 23:22)
                uint32_t base;
                if (op1_nb == 10 && (opc3 & 1) == 0)      base = 0x1F000000u; // FMADD: va + vn*vm
                else if (op1_nb == 10 && (opc3 & 1) == 1) base = 0x1F008000u; // FMSUB: va - vn*vm
                else if (op1_nb == 9 && (opc3 & 1) == 1)  base = 0x1F200000u; // FNMADD: -va - vn*vm (VFNMA)
                else                                      base = 0x1F208000u; // FNMSUB: -va + vn*vm (VFNMS)
                emit(e, base | ftype | ((uint32_t)b << 16) | ((uint32_t)c << 10) | ((uint32_t)a << 5) | 18u);
            } else return 0;
            if (dp) emit_store_d(e, vd, 18); else emit_store_s(e, vd, 18);
            return 1;
        }

        // VMOV immediate: op1_nb == 11, (opc3 & 1) == 0
        if (op1_nb == 11 && (opc3 & 1) == 0) {
            uint32_t imm8 = ((w >> 12) & 0xF0u) | (w & 0xFu);
            if (!dp) {
                emit_mov_imm32(e, REG_X15, vfp_expand_imm32(imm8));
                emit(e, a64_ins_w(vd >> 2, vd & 3, REG_X15));
            } else {
                emit_mov_imm64(e, REG_X15, vfp_expand_imm64(imm8));
                emit(e, a64_ins_x(vd >> 1, vd & 1, REG_X15));
            }
            return 1;
        }

        // Other VFP data processing: op1_nb == 11, (opc3 & 1) == 1
        if (op1_nb == 11 && (opc3 & 1) == 1) {
            if (opc2 == 0 && opc3 == 1) { // VMOV reg
                if (dp) emit(e, a64_ins_d(vd >> 1, vd & 1, vm >> 1, vm & 1));
                else    emit(e, a64_ins_s(vd >> 2, vd & 3, vm >> 2, vm & 3));
                return 1;
            }
            if (opc2 == 0 && opc3 == 3) { // VABS
                int b = dp ? load_d_reg(e, 16, vm) : load_s_reg(e, 16, vm);
                emit(e, 0x1E20C000u | ftype | ((uint32_t)b << 5) | 16u);
                if (dp) emit_store_d(e, vd, 16); else emit_store_s(e, vd, 16);
                return 1;
            }
            if (opc2 == 1 && opc3 == 1) { // VNEG
                int b = dp ? load_d_reg(e, 16, vm) : load_s_reg(e, 16, vm);
                emit(e, 0x1E214000u | ftype | ((uint32_t)b << 5) | 16u);
                if (dp) emit_store_d(e, vd, 16); else emit_store_s(e, vd, 16);
                return 1;
            }
            if (opc2 == 1 && opc3 == 3) { // VSQRT
                int b = dp ? load_d_reg(e, 16, vm) : load_s_reg(e, 16, vm);
                emit(e, 0x1E21C000u | ftype | ((uint32_t)b << 5) | 16u);
                if (dp) emit_store_d(e, vd, 16); else emit_store_s(e, vd, 16);
                return 1;
            }
            if (opc2 == 4 || opc2 == 5) { // VCMP / VCMPE (with Vm or #0.0)
                int with_zero = (opc2 == 5);
                int a = dp ? load_d_reg(e, 16, vd) : load_s_reg(e, 16, vd);
                int b = 0;
                if (!with_zero) b = dp ? load_d_reg(e, 17, vm) : load_s_reg(e, 17, vm);
                if (e->fuse_vcmp_vmrs) {
                    // Fused with immediately following uncond VMRS APSR_nzcv, FPSCR:
                    // FCMP writes identical NZCV flags directly to APSR; keep ctx->fpscr_nzcv exact
                    // and skip the standalone VMRS (which remains intact for direct/indirect jumps to it).
                    if (with_zero) emit(e, 0x1E202008u | ftype | ((uint32_t)a << 5));
                    else           emit(e, 0x1E202000u | ftype | ((uint32_t)b << 16) | ((uint32_t)a << 5));
                    emit(e, a64_mrs_nzcv(REG_X16));
                    emit(e, a64_str_uimm(2, REG_X16, REG_CTX, ARM32_CTX_FPSCR_NZCV_OFF));
                    e->vcmp_skip_idx = e->len;
                    emit(e, a64_nop()); // patched to B over standalone VMRS after next insn
                } else {
                    int save_nzcv = (e->live_flags != 0);
                    if (save_nzcv) emit(e, a64_mrs_nzcv(REG_X25)); // preserve integer CPSR.NZCV when live
                    if (with_zero) emit(e, 0x1E202008u | ftype | ((uint32_t)a << 5)); // FCMP v(a), #0.0
                    else           emit(e, 0x1E202000u | ftype | ((uint32_t)b << 16) | ((uint32_t)a << 5)); // FCMP v(a), v(b)
                    emit(e, a64_mrs_nzcv(REG_X16));
                    emit(e, a64_str_uimm(2, REG_X16, REG_CTX, ARM32_CTX_FPSCR_NZCV_OFF));
                    if (save_nzcv) emit(e, a64_msr_nzcv(REG_X25));
                }
                return 1;
            }
            if (opc2 == 7 && opc3 == 3) { // VCVT f64<->f32
                if (dp) { // f64 -> f32: source is Dm, dest is Sd (vd4<<1 | D)
                    int sd = (vd4 << 1) | D;
                    int b = load_d_reg(e, 16, vm);
                    emit(e, 0x1E624000u | ((uint32_t)b << 5) | 16u); // FCVT S16, D(b)
                    emit_store_s(e, sd, 16);
                } else { // f32 -> f64: source is Sm, dest is Dd (D<<4 | vd4)
                    int dd = (D << 4) | vd4;
                    int b = load_s_reg(e, 16, vm);
                    emit(e, 0x1E22C000u | ((uint32_t)b << 5) | 16u); // FCVT D16, S(b)
                    emit_store_d(e, dd, 16);
                }
                return 1;
            }
            if (opc2 == 8) { // VCVT int -> float: opc3 bit 1 = signed (1) vs unsigned (0), src is ALWAYS Sm!
                int sm = (vm4 << 1) | M;
                int is_signed = (opc3 >> 1) & 1;
                emit(e, a64_umov_w(REG_X15, sm >> 2, sm & 3));
                // SCVTF: 0x1E220000 | ftype, UCVTF: 0x1E230000 | ftype
                emit(e, (is_signed ? 0x1E220000u : 0x1E230000u) | ftype | ((uint32_t)REG_X15 << 5) | 16u);
                if (dp) emit_store_d(e, vd, 16); else emit_store_s(e, vd, 16);
                return 1;
            }
            if (opc2 == 12 || opc2 == 13) { // VCVT float -> int (opc2=12 u32, opc2=13 s32), dst is ALWAYS Sd!
                int sd = (vd4 << 1) | D;
                int is_signed = (opc2 == 13);
                int to_zero = (opc3 >> 1) & 1; // 1 = RZ (CVTZ), 0 = FPSCR rounding (use nearest RN)
                int b = dp ? load_d_reg(e, 16, vm) : load_s_reg(e, 16, vm);
                uint32_t op = to_zero ? (is_signed ? 0x1E380000u : 0x1E390000u) : (is_signed ? 0x1E200000u : 0x1E210000u);
                emit(e, op | ftype | ((uint32_t)b << 5) | (uint32_t)REG_X15);
                emit(e, a64_ins_w(sd >> 2, sd & 3, REG_X15));
                return 1;
            }
            if (opc2 == 6 && (opc3 == 1 || opc3 == 3)) { // VRINTZ (opc3=3) / VRINTR (opc3=1)
                int b = dp ? load_d_reg(e, 16, vm) : load_s_reg(e, 16, vm);
                uint32_t rop = (opc3 == 3) ? 0x1E25C000u : 0x1E274000u; // FRINTZ / FRINTI
                emit(e, rop | ftype | ((uint32_t)b << 5) | 16u);
                if (dp) emit_store_d(e, vd, 16); else emit_store_s(e, vd, 16);
                return 1;
            }
            if (opc2 == 7 && opc3 == 1) { // VRINTX
                int b = dp ? load_d_reg(e, 16, vm) : load_s_reg(e, 16, vm);
                emit(e, 0x1E274000u | ftype | ((uint32_t)b << 5) | 16u);
                if (dp) emit_store_d(e, vd, 16); else emit_store_s(e, vd, 16);
                return 1;
            }
        }
        return 0;
    }

    // 3. VFP 32-bit transfer between ARM core and VFP (op1_27_25 == 7, bit 4 == 1)
    if (op1_27_25 == 7 && ((w >> 4) & 1) == 1) {
        uint32_t opc1 = (w >> 21) & 7u;
        uint32_t L = (w >> 20) & 1u;
        int vn4 = (int)((w >> 16) & 0xF);
        int rt = (int)((w >> 12) & 0xF);
        int N = (int)((w >> 7) & 1);
        uint32_t opc2 = (w >> 5) & 3u;

        // VMRS / VMSR: coproc=10, opc1=7, vn4=1 (FPSCR)
        if (!dp && opc1 == 7 && vn4 == 1 && N == 0 && opc2 == 0) {
            if (L) { // VMRS
                if (rt == 15) { // VMRS APSR_nzcv, FPSCR
                    emit(e, a64_ldr_uimm(2, REG_X15, REG_CTX, ARM32_CTX_FPSCR_NZCV_OFF));
                    emit(e, a64_msr_nzcv(REG_X15));
                } else {
                    emit(e, a64_ldr_uimm(2, rt, REG_CTX, ARM32_CTX_FPSCR_OFF));
                    emit(e, a64_ldr_uimm(2, REG_X15, REG_CTX, ARM32_CTX_FPSCR_NZCV_OFF));
                    emit(e, a64_ubfm(0, REG_X15, REG_X15, 28, 31));
                    emit(e, a64_bfm(0, rt, REG_X15, 4, 3)); // insert bits 3:0 into rt[31:28]
                }
            } else { // VMSR FPSCR, Rt
                emit(e, a64_str_uimm(2, rt, REG_CTX, ARM32_CTX_FPSCR_OFF));
                emit(e, a64_ubfm(0, REG_X15, rt, 28, 31));
                emit(e, a64_ubfm(0, REG_X15, REG_X15, 4, 3)); // shift left 28
                emit(e, a64_str_uimm(2, REG_X15, REG_CTX, ARM32_CTX_FPSCR_NZCV_OFF));
            }
            return 1;
        }
        // VMOV Rt <-> Sn: coproc=10, opc1=0, opc2=0
        if (!dp && opc1 == 0 && opc2 == 0) {
            int sn = (vn4 << 1) | N;
            if (L) emit(e, a64_umov_w(rt, sn >> 2, sn & 3));
            else   emit(e, a64_ins_w(sn >> 2, sn & 3, rt));
            return 1;
        }
        // VMOV Rt <-> Dn[lane] (32-bit scalar, coproc=11, (opc1 & 4)==0, opc2==0)
        if (dp && (opc1 & 4) == 0 && (opc1 & 2) == 0 && opc2 == 0) {
            int dn = (N << 4) | vn4;
            int lane = (int)(opc1 & 1);
            int q = dn >> 1, slane = (dn & 1) * 2 + lane;
            if (L) emit(e, a64_umov_w(rt, q, slane));
            else   emit(e, a64_ins_w(q, slane, rt));
            return 1;
        }
        // VDUP.32/16/8 Dd/Qd, Rt: cond 1110 1 B Q 0 Vd Rt 1011 D 0 E 1 0000
        // (coproc=11, L=0, opc1={1,B,Q}, opc2={0,E})
        if (dp && L == 0 && (opc1 & 4) == 4 && (opc2 & 2) == 0) {
            int B = (int)((opc1 >> 1) & 1);
            int Q = (int)(opc1 & 1);
            int E = (int)(opc2 & 1);
            int dn = (N << 4) | vn4;
            uint32_t imm5;
            if (B == 0 && E == 0) imm5 = 4;      // .32
            else if (B == 0 && E == 1) imm5 = 2; // .16
            else if (B == 1 && E == 0) imm5 = 1; // .8
            else return 0;
            if (Q) {
                emit(e, 0x4E000C00u | (imm5 << 16) | ((uint32_t)rt << 5) | (uint32_t)(dn >> 1));
            } else {
                emit(e, 0x0E000C00u | (imm5 << 16) | ((uint32_t)rt << 5) | 16u);
                emit_store_d(e, dn, 16);
            }
            return 1;
        }
        // VMOV between a core register and a byte or halfword lane. Bit 23 selects
        // unsigned extraction only in the lane-to-core direction (otherwise VDUP).
        if (dp && (L || !(opc1 & 4))) {
            int dn = (N << 4) | vn4;
            uint32_t q = (uint32_t)dn >> 1, imm5;
            if (opc1 & 2) {
                uint32_t lane = (dn & 1) * 8 + ((opc1 & 1) << 2) + opc2;
                imm5 = (lane << 1) | 1u;
            } else if (opc2 & 1) {
                uint32_t lane = (dn & 1) * 4 + ((opc1 & 1) << 1) + (opc2 >> 1);
                imm5 = (lane << 2) | 2u;
            } else return 0;
            if (L) emit(e, ((opc1 & 4) ? 0x0E003C00u : 0x0E002C00u) | (imm5 << 16) | (q << 5) | (uint32_t)rt);
            else   emit(e, 0x4E001C00u | (imm5 << 16) | ((uint32_t)rt << 5) | q); // INS
            return 1;
        }
    }
    return 0;
}

// ---- Translate unconditional VFPv8 (0xFE..) and NEON (0xF2.., 0xF3.., 0xF4..) ----
static int translate_uncond_simd(emit_t *e, uint32_t w) {
    // 1. ARMv8-A unconditional VFP: VSEL, VMAXNM, VMINNM, VRINTA/N/P/M, VCVTA/N/P/M (0xFE......)
    if ((w >> 24) == 0xFEu && ((w >> 8) & 0xEu) == 0xAu && ((w >> 4) & 1) == 0) {
        int dp = ((w >> 8) & 1);
        int D = (int)((w >> 22) & 1), N = (int)((w >> 7) & 1), M = (int)((w >> 5) & 1);
        int vd4 = (int)((w >> 12) & 0xF), vn4 = (int)((w >> 16) & 0xF), vm4 = (int)(w & 0xF);
        int vd = dp ? ((D << 4) | vd4) : ((vd4 << 1) | D);
        int vn = dp ? ((N << 4) | vn4) : ((vn4 << 1) | N);
        int vm = dp ? ((M << 4) | vm4) : ((vm4 << 1) | M);
        uint32_t ftype = dp ? (1u << 22) : 0u;
        uint32_t op1 = (w >> 20) & 0xFu;
        // VSEL: 1111 1110 0 D cc vn vd 101 sz N 0 M 0 vm
        if ((op1 & 8) == 0) {
            static const int cc_map[4] = { 0 /*eq*/, 6 /*vs*/, 10 /*ge*/, 12 /*gt*/ };
            int cond = cc_map[op1 & 3];
            int a = dp ? load_d_reg(e, 16, vn) : load_s_reg(e, 16, vn);
            int b = dp ? load_d_reg(e, 17, vm) : load_s_reg(e, 17, vm);
            emit(e, 0x1E200C00u | ftype | ((uint32_t)b << 16) | ((uint32_t)cond << 12) | ((uint32_t)a << 5) | 18u); // FCSEL
            if (dp) emit_store_d(e, vd, 18); else emit_store_s(e, vd, 18);
            return 1;
        }
        // VMAXNM / VMINNM: op1 == 8 or 12, bit6 == 0 (max) / 1 (min)
        if ((op1 & 0xBu) == 8) {
            int is_min = (int)((w >> 6) & 1);
            int a = dp ? load_d_reg(e, 16, vn) : load_s_reg(e, 16, vn);
            int b = dp ? load_d_reg(e, 17, vm) : load_s_reg(e, 17, vm);
            emit(e, (is_min ? 0x1E207800u : 0x1E206800u) | ftype | ((uint32_t)b << 16) | ((uint32_t)a << 5) | 18u);
            if (dp) emit_store_d(e, vd, 18); else emit_store_s(e, vd, 18);
            return 1;
        }
        // VRINTA/N/P/M: op1_nb == 11, vn4 in 8..11, bit6 == 1
        if ((op1 & 0xBu) == 11 && vn4 >= 8 && vn4 <= 11 && ((w >> 6) & 1) == 1) {
            static const uint32_t rm_op[4] = { 0x1E264000u /*A*/, 0x1E244000u /*N*/, 0x1E24C000u /*P*/, 0x1E254000u /*M*/ };
            int b = dp ? load_d_reg(e, 16, vm) : load_s_reg(e, 16, vm);
            emit(e, rm_op[vn4 - 8] | ftype | ((uint32_t)b << 5) | 16u);
            if (dp) emit_store_d(e, vd, 16); else emit_store_s(e, vd, 16);
            return 1;
        }
        // VCVTA/N/P/M (float -> s32/u32): op1_nb == 11, vn4 in 12..15, bit6 == 1
        if ((op1 & 0xBu) == 11 && vn4 >= 12 && vn4 <= 15 && ((w >> 6) & 1) == 1) {
            int sd = (vd4 << 1) | D;
            int is_signed = (int)((w >> 7) & 1); // N bit = op (1=s32, 0=u32)
            static const uint32_t cvt_s[4] = { 0x1E240000u /*A*/, 0x1E200000u /*N*/, 0x1E280000u /*P*/, 0x1E300000u /*M*/ };
            int b = dp ? load_d_reg(e, 16, vm) : load_s_reg(e, 16, vm);
            uint32_t op = cvt_s[vn4 - 12] | (is_signed ? 0u : 0x00010000u);
            emit(e, op | ftype | ((uint32_t)b << 5) | (uint32_t)REG_X15);
            emit(e, a64_ins_w(sd >> 2, sd & 3, REG_X15));
            return 1;
        }
        return 0;
    }

    // 2. NEON Element/Structure Load/Store (0xF4000000 .. 0xF4FFFFFF): VLD1/VST1/VLD2/VST2/VLD3/VST3/VLD4/VST4
    if ((w & 0xFF100000u) == 0xF4000000u) {
        int L = (int)((w >> 21) & 1);
        int bit23 = (int)((w >> 23) & 1);
        int D = (int)((w >> 22) & 1);
        int rn = (int)((w >> 16) & 0xF);
        int vd = (D << 4) | (int)((w >> 12) & 0xF);
        int rm = (int)(w & 0xF);
        if (bit23 == 0) { // Multiple structures (VLD1/VST1/VLD2/VST2/VLD3/VST3/VLD4/VST4)
            uint32_t type = (w >> 8) & 0xFu;
            uint32_t size = (w >> 6) & 3u;
            // VLD1/VST1 multiple: type = 7 (1 reg), 10 (2 regs), 6 (3 regs), 2 (4 regs)
            int nregs = 0;
            if (type == 7) nregs = 1;
            else if (type == 10) nregs = 2;
            else if (type == 6) nregs = 3;
            else if (type == 2) nregs = 4;
            if (nregs > 0) {
                emit(e, a64_add_uxtw(REG_X15, REG_BASE, rn));
                if ((vd & 1) == 0 && vd + nregs <= 32 && nregs >= 2) {
                    int q = vd >> 1;
                    if (nregs == 4) {
                        emit(e, L ? a64_ldp_q(q, q + 1, REG_X15, 0) : a64_stp_q(q, q + 1, REG_X15, 0));
                    } else {
                        emit(e, L ? a64_ldr_q(q, REG_X15, 0) : a64_str_q(q, REG_X15, 0));
                        if (nregs == 3) {
                            if (L) { emit(e, a64_ldr_d(16, REG_X15, 16)); emit_store_d(e, vd + 2, 16); }
                            else   { int a = load_d_reg(e, 16, vd + 2); emit(e, a64_str_d(a, REG_X15, 16)); }
                        }
                    }
                } else {
                    for (int k = 0; k < nregs; k++) {
                        if (L) { emit(e, a64_ldr_d(16, REG_X15, (uint32_t)k * 8)); emit_store_d(e, (vd + k) & 31, 16); }
                        else   { int a = load_d_reg(e, 16, (vd + k) & 31); emit(e, a64_str_d(a, REG_X15, (uint32_t)k * 8)); }
                    }
                }
                if (rm == 13) emit(e, a64_add_imm(0, 0, rn, rn, (uint32_t)(nregs * 8), 0));
                else if (rm != 15) emit(e, a64_add_reg(0, 0, rn, rn, rm, 0, 0));
                return 1;
            }
            // VLD2/VST2 (type=8: 2 regs inc=1; type=9: 2 regs inc=2; type=3: 4 regs)
            if (type == 8 || type == 9 || type == 3) {
                int inc = (type == 9) ? 2 : 1;
                int n = (type == 3) ? 4 : 2;
                if (size > 2) return 0;
                emit(e, a64_add_uxtw(REG_X15, REG_BASE, rn));
                if (n == 2) {
                    // Load/store 2 D regs via AArch64 LD2/ST2 {v16, v17}.8B/4H/2S, [x15]
                    if (L) {
                        emit(e, 0x0C408000u | (size << 10) | ((uint32_t)REG_X15 << 5) | 16u); // LD2 {v16,v17}
                        emit_store_d(e, vd, 16);
                        emit_store_d(e, (vd + inc) & 31, 17);
                    } else {
                        emit_load_d(e, 16, vd);
                        emit_load_d(e, 17, (vd + inc) & 31);
                        emit(e, 0x0C008000u | (size << 10) | ((uint32_t)REG_X15 << 5) | 16u); // ST2 {v16,v17}
                    }
                } else { // n == 4: two 128-bit LD2/ST2 or two pairs
                    if (L) {
                        emit(e, 0x4C408000u | (size << 10) | ((uint32_t)REG_X15 << 5) | 16u); // LD2 {v16.16B,v17.16B}
                        emit_store_d(e, vd, 16);
                        emit(e, a64_dup_d(18, 16, 1)); emit_store_d(e, (vd + 1) & 31, 18);
                        emit_store_d(e, (vd + 2) & 31, 17);
                        emit(e, a64_dup_d(18, 17, 1)); emit_store_d(e, (vd + 3) & 31, 18);
                    } else {
                        emit_load_d(e, 16, vd); emit_load_d(e, 18, (vd + 1) & 31); emit(e, a64_ins_d(16, 1, 18, 0));
                        emit_load_d(e, 17, (vd + 2) & 31); emit_load_d(e, 18, (vd + 3) & 31); emit(e, a64_ins_d(17, 1, 18, 0));
                        emit(e, 0x4C008000u | (size << 10) | ((uint32_t)REG_X15 << 5) | 16u);
                    }
                }
                if (rm == 13) emit(e, a64_add_imm(0, 0, rn, rn, (uint32_t)(n * 8), 0));
                else if (rm != 15) emit(e, a64_add_reg(0, 0, rn, rn, rm, 0, 0));
                return 1;
            }
            // VLD3/VST3 (type 4/5) and VLD4/VST4 (type 0/1).
            if ((type & ~5u) == 0 && size <= 2) {
                int inc = 1 + (type & 1), count = type & 4 ? 3 : 4;
                uint32_t op = count == 3 ? 0x0C004000u : 0x0C000000u;
                if (vd + (count - 1) * inc >= 32) return 0;
                emit(e, a64_add_uxtw(REG_X15, REG_BASE, rn));
                if (!L) for (int k = 0; k < count; k++) emit_load_d(e, 16 + k, vd + k * inc);
                emit(e, op | ((uint32_t)L << 22) | (size << 10) | ((uint32_t)REG_X15 << 5) | 16u);
                if (L) for (int k = 0; k < count; k++) emit_store_d(e, vd + k * inc, 16 + k);
                if (rm == 13) emit(e, a64_add_imm(0, 0, rn, rn, 8 * count, 0));
                else if (rm != 15) emit(e, a64_add_reg(0, 0, rn, rn, rm, 0, 0));
                return 1;
            }
            return 0;
        } else { // Single element load/store/replicate (bit23 == 1)
            uint32_t op8_11 = (w >> 8) & 0xFu;
            if (L == 1 && op8_11 == 0xCu) { // VLD1 (single element to all lanes)
                uint32_t size = (w >> 6) & 3u;
                int T = (int)((w >> 5) & 1); // 0=1 D reg, 1=2 D regs
                if (size > 2) return 0;
                emit(e, a64_add_uxtw(REG_X15, REG_BASE, rn));
                emit(e, 0x0D40C000u | (size << 10) | ((uint32_t)REG_X15 << 5) | 16u); // LD1R {v16.8B/4H/2S}
                emit_store_d(e, vd, 16);
                if (T) emit_store_d(e, (vd + 1) & 31, 16);
                uint32_t esz = 1u << size;
                if (rm == 13) emit(e, a64_add_imm(0, 0, rn, rn, esz, 0));
                else if (rm != 15) emit(e, a64_add_reg(0, 0, rn, rn, rm, 0, 0));
                return 1;
            }
            // VLD2.16 / VLD4.16 into one lane. Use consecutive scratch registers
            // since adjacent guest D registers share a single host vector.
            if (L && (op8_11 == 5 || op8_11 == 7)) {
                int count = op8_11 - 3, stride = 1 + ((w >> 5) & 1);
                if (vd + (count - 1) * stride >= 32) return 0;
                for (int i = 0; i < count; i++) emit_load_d(e, 16 + i, vd + i * stride);
                emit(e, a64_add_uxtw(REG_X15, REG_BASE, rn));
                uint32_t base = count == 2 ? 0x0D604000u : 0x0D606000u;
                emit(e, base | (((w >> 6) & 3u) << 11) | (REG_X15 << 5) | 16u);
                for (int i = 0; i < count; i++) emit_store_d(e, vd + i * stride, 16 + i);
                if (rm == 13) emit(e, a64_add_imm(0, 0, rn, rn, 2 * count, 0));
                else if (rm != 15) emit(e, a64_add_reg(0, 0, rn, rn, rm, 0, 0));
                return 1;
            }
            // VLD1 / VST1 single element to/from one lane: op8_11 in {0(8-bit), 4(16-bit), 8(32-bit)}
            if (op8_11 == 0 || op8_11 == 4 || op8_11 == 8) {
                int esz = (int)(op8_11 >> 2); // 0=B, 1=H, 2=S
                uint32_t idx_align = (w >> 4) & 0xFu;
                int lane = (esz == 0) ? (int)(idx_align >> 1) : (esz == 1) ? (int)(idx_align >> 2) : (int)(idx_align >> 3);
                int q = vd >> 1;
                int qlane = (vd & 1) * (8 >> esz) + lane;
                uint32_t imm5 = ((uint32_t)qlane << (esz + 1)) | (1u << esz);
                if (L) {
                    emit(e, a64_ldr_uxtw(esz, REG_X15, REG_BASE, rn));
                    emit(e, 0x4E001C00u | (imm5 << 16) | ((uint32_t)REG_X15 << 5) | (uint32_t)q); // INS Vq.T[qlane], w15
                } else {
                    emit(e, 0x0E003C00u | (imm5 << 16) | ((uint32_t)q << 5) | (uint32_t)REG_X15); // UMOV w15, Vq.T[qlane]
                    emit(e, a64_str_uxtw(esz, REG_X15, REG_BASE, rn));
                }
                uint32_t bytes = 1u << esz;
                if (rm == 13) emit(e, a64_add_imm(0, 0, rn, rn, bytes, 0));
                else if (rm != 15) emit(e, a64_add_reg(0, 0, rn, rn, rm, 0, 0));
                return 1;
            }
            return 0;
        }
    }

    // 3. NEON Data Processing (0xF2000000 .. 0xF3FFFFFF)
    if ((w & 0xFE000000u) == 0xF2000000u) {
        int U = (int)((w >> 24) & 1);
        int D = (int)((w >> 22) & 1), N = (int)((w >> 7) & 1), Q = (int)((w >> 6) & 1), M = (int)((w >> 5) & 1);
        int vd = (D << 4) | (int)((w >> 12) & 0xF);
        int vn = (N << 4) | (int)((w >> 16) & 0xF);
        int vm = (M << 4) | (int)(w & 0xF);
        uint32_t size = (w >> 20) & 3u;
        uint32_t opc = (w >> 8) & 0xFu;
        int bit4 = (int)((w >> 4) & 1);
        int bit23 = (int)((w >> 23) & 1);
        uint32_t qbit = (uint32_t)Q << 30;
        int qd = vd >> 1, qn = vn >> 1, qm = vm >> 1;

        // Helper macro for D-vs-Q execution on AArch64 3-reg / 2-reg NEON instructions
        #define NEON_PREP_NM(a, b) do { \
            if (Q) { a = qn; b = qm; } \
            else { a = load_d_reg(e, 16, vn); b = load_d_reg(e, 17, vm); } \
        } while (0)
        #define NEON_PREP_M(b) do { \
            if (Q) { b = qm; } else { b = load_d_reg(e, 17, vm); } \
        } while (0)
        #define NEON_FINISH(res_v) do { \
            if (!Q) emit_store_d(e, vd, res_v); \
        } while (0)

        // Modified immediate VMOV/VMVN/VORR/VBIC: bit23=1, bit4=1, (w>>19)&7 == 0 (i.e. bits 21:19 == 0)
        if (bit23 == 1 && bit4 == 1 && !N && ((w >> 19) & 7u) == 0) {
            uint32_t cmode = (w >> 8) & 0xFu;
            uint32_t op = (w >> 5) & 1u;
            uint32_t imm8 = ((uint32_t)U << 7) | (((w >> 16) & 7u) << 4) | (w & 0xFu);
            uint64_t val = neon_expand_imm64(cmode, op, imm8);
            emit_mov_imm64(e, REG_X15, val);
            emit(e, a64_fmov_dx(16, REG_X15));
            if (Q) emit(e, a64_ins_d(16, 1, 16, 0));
            // Decide VMOV vs VMVN vs VORR vs VBIC
            int is_orr = ((cmode & 1) == 1 && cmode < 12 && op == 0);
            int is_bic = ((cmode & 1) == 1 && cmode < 12 && op == 1);
            int is_mvn = ((cmode & 1) == 0 && cmode < 12 && op == 1) || ((cmode == 12 || cmode == 13) && op == 1);
            if (is_mvn) {
                emit(e, 0x2E205800u | qbit | (16u << 5) | (uint32_t)(Q ? qd : 16)); // NOT
                if (!Q) emit_store_d(e, vd, 16);
                return 1;
            } else if (is_orr) {
                int dst = Q ? qd : 17;
                if (!Q) emit_load_d(e, 17, vd);
                emit(e, 0x0EA01C00u | qbit | (16u << 16) | ((uint32_t)dst << 5) | (uint32_t)dst);
                if (!Q) emit_store_d(e, vd, 17);
                return 1;
            } else if (is_bic) {
                int dst = Q ? qd : 17;
                if (!Q) emit_load_d(e, 17, vd);
                emit(e, 0x0E601C00u | qbit | (16u << 16) | ((uint32_t)dst << 5) | (uint32_t)dst);
                if (!Q) emit_store_d(e, vd, 17);
                return 1;
            } else { // VMOV
                if (Q) emit(e, a64_mov_v(qd, 16));
                else   emit_store_d(e, vd, 16);
                return 1;
            }
        }

        // VEXT: U=0, bit23=1, bit4=0, (w>>20)&3 == 3
        if (bit23 == 1 && U == 0 && size == 3 && bit4 == 0) {
            uint32_t imm4 = (w >> 8) & 0xFu;
            if (!Q && imm4 >= 8) return 0;
            int a, b, d = Q ? qd : 18;
            NEON_PREP_NM(a, b);
            emit(e, 0x2E000000u | qbit | ((uint32_t)b << 16) | (imm4 << 11) | ((uint32_t)a << 5) | (uint32_t)d);
            NEON_FINISH(d);
            return 1;
        }

        // 3 registers of the same length (bit23 == 0)
        if (bit23 == 0) {
            // Bitwise (opc == 1, bit4 == 1)
            if (opc == 1 && bit4 == 1) {
                int a, b, d = Q ? qd : 18;
                NEON_PREP_NM(a, b);
                if (U == 0) {
                    static const uint32_t bw_op[4] = { 0x0E201C00u /*AND*/, 0x0E601C00u /*BIC*/, 0x0EA01C00u /*ORR*/, 0x0EE01C00u /*ORN*/ };
                    emit(e, bw_op[size] | qbit | ((uint32_t)b << 16) | ((uint32_t)a << 5) | (uint32_t)d);
                } else if (size == 0) { // VEOR
                    emit(e, 0x2E201C00u | qbit | ((uint32_t)b << 16) | ((uint32_t)a << 5) | (uint32_t)d);
                } else { // VBSL(1), VBIT(2), VBIF(3) — reads Vd too!
                    if (!Q) emit_load_d(e, 18, vd);
                    static const uint32_t bs_op[4] = { 0, 0x2E601C00u /*BSL*/, 0x2EA01C00u /*BIT*/, 0x2EE01C00u /*BIF*/ };
                    emit(e, bs_op[size] | qbit | ((uint32_t)b << 16) | ((uint32_t)a << 5) | (uint32_t)d);
                }
                NEON_FINISH(d);
                return 1;
            }
            // Integer VADD / VSUB (opc == 8, bit4 == 0); A64 has no 1D vector form so use 2D (Q=1) into scratch v18 when size==3
            if (opc == 8 && bit4 == 0) {
                int a, b, d = Q ? qd : 18;
                uint32_t qb = (size == 3) ? (1u << 30) : qbit;
                NEON_PREP_NM(a, b);
                emit(e, (U ? 0x2E208400u : 0x0E208400u) | qb | (size << 22) | ((uint32_t)b << 16) | ((uint32_t)a << 5) | (uint32_t)d);
                NEON_FINISH(d);
                return 1;
            }
            // VQADD (opc == 0, bit4 == 1) / VQSUB (opc == 2, bit4 == 1)
            if ((opc == 0 || opc == 2) && bit4 == 1) {
                int a, b, d = Q ? qd : 18;
                uint32_t qb = (size == 3) ? (1u << 30) : qbit;
                NEON_PREP_NM(a, b);
                uint32_t base = (opc == 0) ? 0x0E200C00u : 0x0E202C00u;
                emit(e, base | qb | ((uint32_t)U << 29) | (size << 22) | ((uint32_t)b << 16) | ((uint32_t)a << 5) | (uint32_t)d);
                NEON_FINISH(d);
                return 1;
            }
            // Integer VMUL (opc == 9, bit4 == 1, U == 0) / VMLA/VMLS (opc == 9, bit4 == 0)
            if (opc == 9 && size <= 2) {
                int a, b, d = Q ? qd : 18;
                NEON_PREP_NM(a, b);
                if (bit4 == 1 && U == 0) {
                    emit(e, 0x0E209C00u | qbit | (size << 22) | ((uint32_t)b << 16) | ((uint32_t)a << 5) | (uint32_t)d);
                    NEON_FINISH(d);
                    return 1;
                } else if (bit4 == 0) {
                    if (!Q) emit_load_d(e, 18, vd);
                    emit(e, (U ? 0x2E209400u : 0x0E209400u) | qbit | (size << 22) | ((uint32_t)b << 16) | ((uint32_t)a << 5) | (uint32_t)d);
                    NEON_FINISH(d);
                    return 1;
                }
            }
            // Integer VTST/VCEQ (opc=8, bit4=1), VCGT (opc=3, bit4=0), VCGE (opc=3, bit4=1), VMAX (opc=6, bit4=0), VMIN (opc=6, bit4=1)
            if (size <= 2) {
                if (opc == 8 && bit4 == 1) { // VTST -> CMTST (U=0), VCEQ -> CMEQ (U=1)
                    int a, b, d = Q ? qd : 18; NEON_PREP_NM(a, b);
                    emit(e, 0x0E208C00u | ((uint32_t)U << 29) | qbit | (size << 22) | ((uint32_t)b << 16) | ((uint32_t)a << 5) | (uint32_t)d);
                    NEON_FINISH(d); return 1;
                }
                if (opc == 3) { // CMGT / CMGE (signed if U=0, unsigned if U=1 -> CMHI/CMHS)
                    int a, b, d = Q ? qd : 18; NEON_PREP_NM(a, b);
                    uint32_t base = bit4 ? 0x0E203C00u : 0x0E203400u;
                    emit(e, base | qbit | ((uint32_t)U << 29) | (size << 22) | ((uint32_t)b << 16) | ((uint32_t)a << 5) | (uint32_t)d);
                    NEON_FINISH(d); return 1;
                }
                if (opc == 6) { // SMAX/UMAX/SMIN/UMIN
                    int a, b, d = Q ? qd : 18; NEON_PREP_NM(a, b);
                    uint32_t base = bit4 ? 0x0E206C00u : 0x0E206400u;
                    emit(e, base | qbit | ((uint32_t)U << 29) | (size << 22) | ((uint32_t)b << 16) | ((uint32_t)a << 5) | (uint32_t)d);
                    NEON_FINISH(d); return 1;
                }
                if (opc == 11 && bit4 == 1 && U == 0 && Q == 0) { // VPADD.I8/16/32 (64-bit only)
                    emit_load_d(e, 16, vn); emit_load_d(e, 17, vm);
                    emit(e, 0x0E20BC00u | (size << 22) | (17u << 16) | (16u << 5) | 18u); // ADDP
                    emit_store_d(e, vd, 18); return 1;
                }
            }
            // Float vector ops (.F32): (size & 1) == 0
            if ((size & 1) == 0) {
                int sz_hi = (int)((size >> 1) & 1);
                int a, b, d = Q ? qd : 18;
                if (U == 0 && opc == 13 && bit4 == 0) { // VADD.F32 (sz_hi=0) / VSUB.F32 (sz_hi=1)
                    NEON_PREP_NM(a, b);
                    emit(e, (sz_hi ? 0x0EA0D400u : 0x0E20D400u) | qbit | ((uint32_t)b << 16) | ((uint32_t)a << 5) | (uint32_t)d);
                    NEON_FINISH(d); return 1;
                }
                if (U == 1 && opc == 13 && bit4 == 1 && sz_hi == 0) { // VMUL.F32
                    NEON_PREP_NM(a, b);
                    emit(e, 0x2E20DC00u | qbit | ((uint32_t)b << 16) | ((uint32_t)a << 5) | (uint32_t)d);
                    NEON_FINISH(d); return 1;
                }
                if (U == 0 && opc == 12 && bit4 == 1) { // VFMA.F32 / VFMS.F32: single rounding, A64 FMLA / FMLS
                    NEON_PREP_NM(a, b);
                    if (!Q) emit_load_d(e, 18, vd);
                    emit(e, (sz_hi ? 0x0EA0CC00u : 0x0E20CC00u) | qbit | ((uint32_t)b << 16) | ((uint32_t)a << 5) | (uint32_t)d);
                    NEON_FINISH(d); return 1;
                }
                if (U == 0 && opc == 13 && bit4 == 1) { // VMLA.F32 (sz_hi=0) / VMLS.F32 (sz_hi=1)
                    NEON_PREP_NM(a, b);
                    if (!Q) emit_load_d(e, 18, vd);
                    // Unfused: v19 = a * b; d = d +/- v19
                    emit(e, 0x2E20DC00u | qbit | ((uint32_t)b << 16) | ((uint32_t)a << 5) | 19u);
                    emit(e, (sz_hi ? 0x0EA0D400u : 0x0E20D400u) | qbit | (19u << 16) | ((uint32_t)d << 5) | (uint32_t)d);
                    NEON_FINISH(d); return 1;
                }
                if (opc == 15 && bit4 == 0 && (!U || !Q)) { // VMAX/VMIN.F32, U=1: pairwise VPMAX/VPMIN (D only)
                    NEON_PREP_NM(a, b);
                    emit(e, (sz_hi ? 0x0EA0F400u : 0x0E20F400u) | ((uint32_t)U << 29) | qbit | ((uint32_t)b << 16) | ((uint32_t)a << 5) | (uint32_t)d);
                    NEON_FINISH(d); return 1;
                }
                if (U == 1 && opc == 13 && bit4 == 0 && sz_hi == 0 && Q == 0) { // VPADD.F32
                    emit_load_d(e, 16, vn); emit_load_d(e, 17, vm);
                    emit(e, 0x2E20D400u | (17u << 16) | (16u << 5) | 18u); // FADDP.2S
                    emit_store_d(e, vd, 18); return 1;
                }
                if (U == 0 && opc == 14 && bit4 == 0 && sz_hi == 0) { // VCEQ.F32
                    NEON_PREP_NM(a, b);
                    emit(e, 0x0E20E400u | qbit | ((uint32_t)b << 16) | ((uint32_t)a << 5) | (uint32_t)d);
                    NEON_FINISH(d); return 1;
                }
                if (U == 1 && opc == 14 && bit4 == 0) { // VCGE.F32 (sz_hi=0) / VCGT.F32 (sz_hi=1)
                    NEON_PREP_NM(a, b);
                    emit(e, (sz_hi ? 0x2EA0E400u : 0x2E20E400u) | qbit | ((uint32_t)b << 16) | ((uint32_t)a << 5) | (uint32_t)d);
                    NEON_FINISH(d); return 1;
                }
                if (U && opc == 15 && bit4) { // VMAXNM / VMINNM.F32
                    NEON_PREP_NM(a, b);
                    emit(e, (sz_hi ? 0x0EA0C400u : 0x0E20C400u) | qbit | ((uint32_t)b << 16) | ((uint32_t)a << 5) | (uint32_t)d);
                    NEON_FINISH(d); return 1;
                }
                if (U == 0 && opc == 15 && bit4 == 1) { // VRECPS.F32 (sz_hi=0) / VRSQRTS.F32 (sz_hi=1)
                    NEON_PREP_NM(a, b);
                    emit(e, (sz_hi ? 0x0EA0FC00u : 0x0E20FC00u) | qbit | ((uint32_t)b << 16) | ((uint32_t)a << 5) | (uint32_t)d);
                    NEON_FINISH(d); return 1;
                }
            }
            // VSHL (register): opc == 4, bit4 == 0 (note ARM32 VSHL uses Vm as shift amount, Vn as data — OPPOSITE of A64!)
            if (opc == 4 && bit4 == 0) {
                int a, b, d = Q ? qd : 18;
                uint32_t qb = (size == 3) ? (1u << 30) : qbit;
                NEON_PREP_NM(a, b);
                // ARM32: VSHL Vd, Vm, Vn (data=Vm=b, shift=Vn=a)! A64 SSHL/USHL: Vd, Vn(data), Vm(shift)
                emit(e, (U ? 0x2E204400u : 0x0E204400u) | qb | (size << 22) | ((uint32_t)a << 16) | ((uint32_t)b << 5) | (uint32_t)d);
                NEON_FINISH(d); return 1;
            }
        }

        // 2 registers + shift immediate (bit23 == 1, bit4 == 1, immh != 0)
        if (bit23 == 1 && bit4 == 1 && ((((w >> 7) & 1u) != 0) || (((w >> 19) & 7u) != 0))) {
            uint32_t imm6 = (w >> 16) & 0x3Fu;
            uint32_t L = (w >> 7) & 1u;
            uint32_t op_s = (w >> 8) & 0xFu;
            uint32_t immh = (L << 3) | (imm6 >> 3);
            uint32_t immb = imm6 & 7u;
            uint32_t sqbit = (immh >= 8) ? (1u << 30) : qbit; // A64 has no 1D vector shift; use 2D (Q=1) into scratch v18
            // VCVT.S32/U32.F32 #fbits: FCVTZS/U uses the same imm6 = 64 - fbits.
            if (op_s == 15 && !L && imm6 >= 32) {
                int b, d = Q ? qd : 18; NEON_PREP_M(b);
                emit(e, (U ? 0x2F00FC00u : 0x0F00FC00u) | qbit | (imm6 << 16) | ((uint32_t)b << 5) | (uint32_t)d);
                NEON_FINISH(d); return 1;
            }
            // VSHR / VSRA: A64 SSHR/USHR and SSRA/USRA use the same shift encoding.
            if (op_s <= 1 && immh != 0) {
                int b, d = Q ? qd : 18; NEON_PREP_M(b);
                if (op_s && !Q) emit_load_d(e, d, vd);
                emit(e, (U ? 0x2F000400u : 0x0F000400u) | (op_s << 12) | sqbit | (immh << 19) | (immb << 16) | ((uint32_t)b << 5) | (uint32_t)d);
                NEON_FINISH(d); return 1;
            }
            // VSHL imm (op_s == 5, U == 0)
            if (op_s == 5 && U == 0 && immh != 0) {
                int b, d = Q ? qd : 18; NEON_PREP_M(b);
                emit(e, 0x0F005400u | sqbit | (immh << 19) | (immb << 16) | ((uint32_t)b << 5) | (uint32_t)d);
                NEON_FINISH(d); return 1;
            }
            // VSHRN (op_s == 8, U == 0, L == 0, Q == 0)
            if (op_s == 8 && U == 0 && L == 0 && Q == 0 && immh >= 1 && immh <= 7) {
                emit(e, 0x0F008400u | (immh << 19) | (immb << 16) | ((uint32_t)qm << 5) | 18u); // SHRN
                emit_store_d(e, vd, 18); return 1;
            }
            // VQSHRN / VQRSHRN (op_s == 9, L == 0, Q == 0): bit6(Q)=R (round)
            if (op_s == 9 && L == 0 && immh >= 1 && immh <= 7) {
                int R = Q; // bit 6 is R for narrowing shift!
                uint32_t base = U ? (R ? 0x2F009C00u : 0x2F009400u) : (R ? 0x0F009C00u : 0x0F009400u);
                emit(e, base | (immh << 19) | (immb << 16) | ((uint32_t)qm << 5) | 18u);
                emit_store_d(e, vd, 18); return 1;
            }
            // VSHLL / VMOVL (op_s == 10, L == 0, Q == 0): dest is Qd, src is Dm!
            if (op_s == 10 && L == 0 && Q == 0 && immh >= 1 && immh <= 7) {
                emit_load_d(e, 17, vm);
                emit(e, (U ? 0x2F00A400u : 0x0F00A400u) | (immh << 19) | (immb << 16) | (17u << 5) | (uint32_t)qd);
                return 1;
            }
            return 0;
        }

        // 3 registers of different lengths (bit23 == 1, bit4 == 0, U == 0/1, opc in 0..14): VMULL/VMLAL/VMLSL
        if (bit23 == 1 && bit4 == 0 && size <= 2) {
            if (opc == 2 && Q == 0) { // VSUBL.S/U: widen both sources before subtracting
                emit_load_d(e, 16, vn); emit_load_d(e, 17, vm);
                emit(e, (U ? 0x2E202000u : 0x0E202000u) | (size << 22) | (17u << 16) | (16u << 5) | (uint32_t)qd);
                return 1;
            }
            if (opc == 12 && Q == 0) { // VMULL.S/U (Qd = Dn * Dm)
                emit_load_d(e, 16, vn); emit_load_d(e, 17, vm);
                emit(e, (U ? 0x2E20C000u : 0x0E20C000u) | (size << 22) | (17u << 16) | (16u << 5) | (uint32_t)qd);
                return 1;
            }
            if ((opc == 8 || opc == 10) && Q == 0) { // VMLAL (8) / VMLSL (10)
                emit_load_d(e, 16, vn); emit_load_d(e, 17, vm);
                uint32_t base = (opc == 8) ? 0x0E208000u : 0x0E20A000u;
                emit(e, base | ((uint32_t)U << 29) | (size << 22) | (17u << 16) | (16u << 5) | (uint32_t)qd);
                return 1;
            }
            // 2 registers + scalar: VMUL/VMLA/VMLS by scalar (opc == 0,1,4,5,8,9 with bit4==0? Wait bit23=1 bit4=1 is above)
        }

        // 2 registers + scalar (bit23 == 1, bit4 == 0, bit6 == 1 -> Q=1 in bit24=U!, size in {1,2}):
        // In ARM32: 1111 001 Q 1 D size vn vd opc N 1 M 0 vm (Q is bit 24 = U! bit 6 = 1!)
        if (bit23 == 1 && bit4 == 0 && Q == 1 && (size == 1 || size == 2)) {
            int is_q = U; // bit 24 is Q for 2-reg-and-scalar!
            uint32_t qb = (uint32_t)is_q << 30;
            // Scalar operand: for size==2 (.32): Dm[lane] where dm = vm&15, lane = M (bit 5)!
            // For size==1 (.16): Dm[lane] where dm = vm&7, lane = (M<<1) | ((vm>>3)&1)
            int s_dn = (size == 2) ? (vm & 15) : (vm & 7);
            int s_lane = (size == 2) ? M : ((M << 1) | ((vm >> 3) & 1));
            // Broadcast scalar into v17.4S / v17.8H (or 2S/4H)
            emit_load_d(e, 17, s_dn);
            uint32_t dup_imm5 = ((uint32_t)s_lane << (size + 1)) | (1u << size);
            emit(e, 0x0E000400u | qb | (dup_imm5 << 16) | (17u << 5) | 17u); // DUP v17, v17.T[s_lane]
            int a = is_q ? qn : 16;
            int d = is_q ? qd : 18;
            if (!is_q) emit_load_d(e, 16, vn);
            if (size == 2 && (opc == 1 || opc == 5 || opc == 9)) { // VMLA.F32 (1), VMLS.F32 (5), VMUL.F32 (9)
                if (opc == 9) {
                    emit(e, 0x2E20DC00u | qb | (17u << 16) | ((uint32_t)a << 5) | (uint32_t)d); // FMUL
                } else {
                    if (!is_q) emit_load_d(e, 18, vd);
                    emit(e, 0x2E20DC00u | qb | (17u << 16) | ((uint32_t)a << 5) | 19u); // v19 = a * scalar
                    emit(e, (opc == 5 ? 0x0EA0D400u : 0x0E20D400u) | qb | (19u << 16) | ((uint32_t)d << 5) | (uint32_t)d);
                }
                if (!is_q) emit_store_d(e, vd, d);
                return 1;
            }
            if (opc == 0 || opc == 4 || opc == 8) { // Integer VMLA (0), VMLS (4), VMUL (8) by scalar
                if (opc == 8) {
                    emit(e, 0x0E209C00u | qb | (size << 22) | (17u << 16) | ((uint32_t)a << 5) | (uint32_t)d); // MUL
                } else {
                    if (!is_q) emit_load_d(e, 18, vd);
                    emit(e, (opc == 4 ? 0x2E209400u : 0x0E209400u) | qb | (size << 22) | (17u << 16) | ((uint32_t)a << 5) | (uint32_t)d);
                }
                if (!is_q) emit_store_d(e, vd, d);
                return 1;
            }
        }

        // 2 registers miscellaneous (bit23 == 1, U == 1, size == 3, bit4 == 0)
        if (bit23 == 1 && U == 1 && size == 3 && bit4 == 0) {
            uint32_t a19_18 = (w >> 18) & 3u;
            uint32_t b17_16 = (w >> 16) & 3u;
            uint32_t op11_7 = (w >> 7) & 0x1Fu;
            // VDUP (scalar): bits 11:7 == 0x18 (11000) (imm4 in bits 19:16 != 0)
            if (op11_7 == 0x18u && ((w >> 16) & 0xFu) != 0) {
                uint32_t imm4 = (w >> 16) & 0xFu;
                int lane_idx = 0, esz = 0;
                if (imm4 & 1)      { esz = 0; lane_idx = (int)(imm4 >> 1); }
                else if (imm4 & 2) { esz = 1; lane_idx = (int)(imm4 >> 2); }
                else if (imm4 & 4) { esz = 2; lane_idx = (int)(imm4 >> 3); }
                else return 0;
                emit_load_d(e, 17, vm);
                uint32_t imm5 = ((uint32_t)lane_idx << (esz + 1)) | (1u << esz);
                int d = Q ? qd : 18;
                emit(e, 0x0E000400u | qbit | (imm5 << 16) | (17u << 5) | (uint32_t)d); // DUP Vd, V17.T[idx]
                NEON_FINISH(d); return 1;
            }
            // VTBL / VTBX: bits 11:10 == 2, bit 4 == 0, N in bit 7, op in bit 6 (0=VTBL, 1=VTBX)
            if (((w >> 10) & 3u) == 2 && ((w >> 6) & 1u) == 0) {
                int len = (int)((w >> 8) & 3u); // 0..3 -> 1..4 D regs
                emit(e, 0x4F000410u); // MOVI v16.16B, #0
                emit(e, 0x4F000411u); // MOVI v17.16B, #0
                emit_load_d(e, 18, vn); emit(e, a64_ins_d(16, 0, 18, 0));
                if (len >= 1) { emit_load_d(e, 18, (vn + 1) & 31); emit(e, a64_ins_d(16, 1, 18, 0)); }
                if (len >= 2) { emit_load_d(e, 18, (vn + 2) & 31); emit(e, a64_ins_d(17, 0, 18, 0)); }
                if (len >= 3) { emit_load_d(e, 18, (vn + 3) & 31); emit(e, a64_ins_d(17, 1, 18, 0)); }
                emit_load_d(e, 19, vm); // index vector in v19.8B
                uint32_t a64_len = (len >= 2) ? 1u : 0u;
                emit(e, 0x0E000000u | (19u << 16) | (a64_len << 13) | (16u << 5) | 18u); // TBL v18.8B
                emit_store_d(e, vd, 18);
                return 1;
            }
            // VREV64 (op=0), VREV32 (op=1), VREV16 (op=2): b17_16 == 0, a19_18 = size (<= 2 - op), op11_7 in 0..2
            if (b17_16 == 0 && op11_7 <= 2 && a19_18 <= 2u - op11_7) {
                int b, d = Q ? qd : 18; NEON_PREP_M(b);
                static const uint32_t rev_op[3] = { 0x0E200800u /*REV64*/, 0x2E200800u /*REV32*/, 0x0E201800u /*REV16*/ };
                emit(e, rev_op[op11_7] | qbit | (a19_18 << 22) | ((uint32_t)b << 5) | (uint32_t)d);
                NEON_FINISH(d); return 1;
            }
            // VTRN / VUZP / VZIP: b17_16 == 2, a19_18 = size (0..2), op11_7 in {1, 2, 3}
            if (b17_16 == 2 && a19_18 <= 2 && (op11_7 == 1 || op11_7 == 2 || op11_7 == 3)) {
                int a, b;
                if (Q) { a = qd; b = qm; }
                else { emit_load_d(e, 16, vd); emit_load_d(e, 17, vm); a = 16; b = 17; }
                uint32_t op1_a64, op2_a64;
                if (op11_7 == 1)      { op1_a64 = 0x0E002800u; op2_a64 = 0x0E006800u; } // TRN1 / TRN2
                else if (op11_7 == 2) { op1_a64 = 0x0E001800u; op2_a64 = 0x0E005800u; } // UZP1 / UZP2
                else                  { op1_a64 = 0x0E003800u; op2_a64 = 0x0E007800u; } // ZIP1 / ZIP2
                emit(e, op1_a64 | qbit | (a19_18 << 22) | ((uint32_t)b << 16) | ((uint32_t)a << 5) | 18u);
                emit(e, op2_a64 | qbit | (a19_18 << 22) | ((uint32_t)b << 16) | ((uint32_t)a << 5) | 19u);
                if (Q) { emit(e, a64_mov_v(qd, 18)); emit(e, a64_mov_v(qm, 19)); }
                else   { emit_store_d(e, vd, 18); emit_store_d(e, vm, 19); }
                return 1;
            }
            // VMOVN / VQMOVUN / VQMOVN.S / VQMOVN.U: bits 7:6 select the narrowing operation.
            if (b17_16 == 2 && a19_18 <= 2 && opc == 2) {
                static const uint32_t narrow[] = { 0x0E212800u, 0x2E212800u, 0x0E214800u, 0x2E214800u };
                emit(e, narrow[(w >> 6) & 3u] | (a19_18 << 22) | ((uint32_t)qm << 5) | 18u);
                emit_store_d(e, vd, 18); return 1;
            }
            // Compare against #0: b17_16 == 1, a19_18 <= 2, bits 11:7 in {0..4 (int), 8..12 (fp)}
            // A32: 1111 0011 1 D 11 size 01 vd 0 F op3 Q M 0 vm -> b17_16 == 1, a19_18 = size!
            if (b17_16 == 1 && a19_18 <= 2 && (op11_7 <= 4 || (op11_7 >= 8 && op11_7 <= 12))) {
                int b, d = Q ? qd : 18; NEON_PREP_M(b);
                int is_fp = (op11_7 >= 8);
                uint32_t c = op11_7 & 7u; // 0=GT, 1=GE, 2=EQ, 3=LE, 4=LT
                if (is_fp && a19_18 == 2) {
                    static const uint32_t fcmp0[5] = { 0x0EA0C800u /*FCMGT*/, 0x2EA0C800u /*FCMGE*/, 0x0EA0D800u /*FCMEQ*/, 0x2EA0D800u /*FCMLE*/, 0x0EA0E800u /*FCMLT*/ };
                    emit(e, fcmp0[c] | qbit | ((uint32_t)b << 5) | (uint32_t)d);
                    NEON_FINISH(d); return 1;
                } else if (!is_fp) {
                    static const uint32_t icmp0[5] = { 0x0E208800u /*CMGT*/, 0x2E208800u /*CMGE*/, 0x0E209800u /*CMEQ*/, 0x2E209800u /*CMLE*/, 0x0E20A800u /*CMLT*/ };
                    emit(e, icmp0[c] | qbit | (a19_18 << 22) | ((uint32_t)b << 5) | (uint32_t)d);
                    NEON_FINISH(d); return 1;
                }
            }
            // VABS / VNEG: b17_16 == 1, a19_18 <= 2, bits 11:7 in {6,7 (int), 14,15 (fp)}
            if (b17_16 == 1 && a19_18 <= 2 && (op11_7 == 6 || op11_7 == 7 || op11_7 == 14 || op11_7 == 15)) {
                int b, d = Q ? qd : 18; NEON_PREP_M(b);
                int is_fp = (op11_7 >= 14), is_neg = (op11_7 & 1);
                if (is_fp && a19_18 == 2) {
                    emit(e, (is_neg ? 0x2EA0F800u : 0x0EA0F800u) | qbit | ((uint32_t)b << 5) | (uint32_t)d);
                    NEON_FINISH(d); return 1;
                } else if (!is_fp) {
                    emit(e, (is_neg ? 0x2E20B800u : 0x0E20B800u) | qbit | (a19_18 << 22) | ((uint32_t)b << 5) | (uint32_t)d);
                    NEON_FINISH(d); return 1;
                }
            }
            // Vector VRINT.F32 modes N, X, A, Z, M and P.
            if (b17_16 == 2 && a19_18 == 2 && op11_7 >= 8 && op11_7 <= 15) {
                static const uint32_t round_op[] = {0x0E218800u, 0x2E219800u, 0x2E218800u, 0x0EA19800u, 0, 0x0E219800u, 0, 0x0EA18800u};
                uint32_t base = round_op[op11_7 - 8];
                if (!base) return 0;
                int b, d = Q ? qd : 18; NEON_PREP_M(b);
                emit(e, base | qbit | ((uint32_t)b << 5) | (uint32_t)d);
                NEON_FINISH(d); return 1;
            }
            // VCVT.F32.S32/U32 & VCVT.S32/U32.F32: b17_16 == 3, a19_18 == 2, bits 11:9 == 3 (op11_7 in 0x0C..0x0F)
            if (b17_16 == 3 && a19_18 == 2 && (op11_7 & 0x1Cu) == 0x0Cu) {
                int b, d = Q ? qd : 18; NEON_PREP_M(b);
                static const uint32_t cvt_op[4] = { 0x0E21D800u /*SCVTF*/, 0x2E21D800u /*UCVTF*/, 0x0EA1B800u /*FCVTZS*/, 0x2EA1B800u /*FCVTZU*/ };
                emit(e, cvt_op[op11_7 & 3u] | qbit | ((uint32_t)b << 5) | (uint32_t)d);
                NEON_FINISH(d); return 1;
            }
            // VRECPE.F32 / VRSQRTE.F32: b17_16 == 3, a19_18 == 2, op11_7 in {0x0A (VRECPE.F32), 0x0B (VRSQRTE.F32)}
            if (b17_16 == 3 && a19_18 == 2 && (op11_7 == 0x0Au || op11_7 == 0x0Bu)) {
                int b, d = Q ? qd : 18; NEON_PREP_M(b);
                emit(e, (op11_7 == 0x0Au ? 0x0EA1D800u : 0x2EA1D800u) | qbit | ((uint32_t)b << 5) | (uint32_t)d);
                NEON_FINISH(d); return 1;
            }
            // VMVN reg: b17_16 == 0, a19_18 == 0, op11_7 == 0x0B
            if (b17_16 == 0 && a19_18 == 0 && op11_7 == 0x0Bu) {
                int b, d = Q ? qd : 18; NEON_PREP_M(b);
                emit(e, 0x2E205800u | qbit | ((uint32_t)b << 5) | (uint32_t)d);
                NEON_FINISH(d); return 1;
            }
        }
        #undef NEON_PREP_NM
        #undef NEON_PREP_M
        #undef NEON_FINISH
    }

    // 4. Unconditional misc: DMB / DSB / ISB / CLREX / PLD / PLI
    if ((w & 0xFFFFFFF0u) == 0xF57FF050u) { emit(e, 0xD5033BBFu); return 1; } // DMB
    if ((w & 0xFFFFFFF0u) == 0xF57FF040u) { emit(e, 0xD5033B9Fu); return 1; } // DSB
    if ((w & 0xFFFFFFF0u) == 0xF57FF060u) { emit(e, 0xD5033FDFu); return 1; } // ISB
    if (w == 0xF57FF01Fu) { emit(e, 0xD5033F5Fu); return 1; } // CLREX
    if ((w & 0xFD30F000u) == 0xF510F000u || (w & 0xFD70F000u) == 0xF450F000u) { emit(e, a64_nop()); return 1; } // PLD/PLDW/PLI

    return 0;
}

// ---- Conservative forward CPSR flag liveness & Thumb PC lookup ----
// Flag mask bits: N=8, Z=4, C=2, V=1.
static inline uint8_t cond_flag_mask(uint32_t cond) {
    switch (cond & 0xEu) {
    case 0x0: return 0x4; // EQ/NE: Z
    case 0x2: return 0x2; // CS/CC: C
    case 0x4: return 0x8; // MI/PL: N
    case 0x6: return 0x1; // VS/VC: V
    case 0x8: return 0x6; // HI/LS: C|Z
    case 0xA: return 0x9; // GE/LT: N|V
    case 0xC: return 0xD; // GT/LE: N|Z|V
    default:  return 0x0; // AL
    }
}

static inline int is_uncond_vcmp(uint32_t w) {
    if ((w >> 28) != 0xEu) return 0;
    if (((w >> 25) & 7u) != 7u || ((w >> 4) & 1u) != 0) return 0;
    uint32_t cp = (w >> 8) & 0xFu;
    if (cp != 10u && cp != 11u) return 0;
    uint32_t op1_nb = ((w >> 20) & 0xFu) & 0xBu;
    uint32_t opc2 = (w >> 16) & 0xFu;
    uint32_t opc3 = (w >> 6) & 3u;
    return op1_nb == 11u && (opc3 & 1u) == 1u && (opc2 == 4u || opc2 == 5u);
}

static int thumb_find_rec(const thumb_rec_t *trecs, size_t ntrecs, uint32_t pc_even, size_t *out_idx) {
    size_t lo = 0, hi = ntrecs;
    while (lo < hi) {
        size_t mid = lo + (hi - lo) / 2;
        if (trecs[mid].pc < pc_even) lo = mid + 1;
        else hi = mid;
    }
    if (lo < ntrecs && trecs[lo].pc == pc_even) {
        if (out_idx) *out_idx = lo;
        return 1;
    }
    return 0;
}

// Conservative flag read/write classifier for one ARM32 instruction word.
// Unknown/branch/call/return/SVC instructions conservatively report reads=0xF, writes=0.
// out_br: 0 = fallthrough, 1 = cond direct Bcc, 2 = uncond direct B.
static void arm_insn_flags(uint32_t w, uint8_t *out_r, uint8_t *out_w, int *out_br, int32_t *out_bdelta) {
    *out_r = 0xFu; *out_w = 0; *out_br = 0; *out_bdelta = 0;
    uint32_t cond = w >> 28;
    if (cond == 0xFu) {
        if ((w >> 25) == 0x7du) return; // BLX #imm (call)
        // VSEL reads NZCV; other uncond VFPv8/NEON/barriers/PLD do not touch NZCV.
        if ((w >> 24) == 0xFEu && ((w >> 8) & 0xEu) == 0xAu && ((w >> 4) & 1u) == 0) {
            uint32_t op1 = (w >> 20) & 0xFu;
            if ((op1 & 8u) == 0) {
                static const uint32_t cc_map[4] = { 0, 6, 10, 12 };
                *out_r = cond_flag_mask(cc_map[op1 & 3u]);
            } else {
                *out_r = 0;
            }
            return;
        }
        if ((w & 0xFF100000u) == 0xF4000000u || (w & 0xFE000000u) == 0xF2000000u ||
            (w & 0xFFFFFFF0u) == 0xF57FF050u || (w & 0xFFFFFFF0u) == 0xF57FF040u ||
            (w & 0xFFFFFFF0u) == 0xF57FF060u || w == 0xF57FF01Fu ||
            (w & 0xFD30F000u) == 0xF510F000u || (w & 0xFD70F000u) == 0xF450F000u) {
            *out_r = 0;
        }
        return;
    }

    uint8_t cr = (cond == 0xEu) ? 0 : cond_flag_mask(cond);
    uint32_t op1 = (w >> 25) & 7u;
    if (op1 == 5) { // B / BL
        if ((w >> 24) & 1u) return; // BL (call)
        int32_t imm24 = (int32_t)(w & 0xFFFFFFu);
        if (imm24 & 0x800000) imm24 |= (int32_t)0xFF000000u;
        *out_r = cr;
        *out_br = (cond == 0xEu) ? 2 : 1;
        *out_bdelta = 8 + (int32_t)((uint32_t)imm24 << 2);
        return;
    }
    if (op1 == 7 && ((w >> 24) & 1u)) return; // SVC
    if (op1 == 6 || op1 == 7) {
        uint32_t cp = (w >> 8) & 0xFu;
        if ((w & 0x0FFFFFFFu) == 0x0EF1FA10u) { // VMRS APSR_nzcv, FPSCR
            *out_r = cr;
            *out_w = (cond == 0xEu) ? 0xFu : 0;
            return;
        }
        if (cp == 10u || cp == 11u) { *out_r = cr; return; }
        if (cp == 15u && op1 == 7 && ((w >> 4) & 1u)) {
            int opc1 = (int)((w >> 21) & 7), crn = (int)((w >> 16) & 15);
            int crm = (int)(w & 15), opc2 = (int)((w >> 5) & 7);
            if (opc1 == 0 && ((crn == 13 && crm == 0 && (opc2 == 2 || opc2 == 3)) ||
                              (crn == 7 && ((crm == 10 && (opc2 == 4 || opc2 == 5)) || (crm == 5 && opc2 == 4))))) {
                *out_r = cr;
            }
        }
        return;
    }
    if (op1 == 4) { // LDM / STM
        int S = (int)((w >> 22) & 1), L = (int)((w >> 20) & 1), rn = (int)((w >> 16) & 0xF);
        uint32_t reglist = w & 0xFFFFu;
        if (S == 0 && reglist != 0 && rn != 15 && !(L && (reglist & (1u << 15)))) *out_r = cr;
        return;
    }
    if (op1 == 2 || (op1 == 3 && ((w >> 4) & 1u) == 0)) { // LDR / STR / LDRB / STRB
        int P = (int)((w >> 24) & 1), W = (int)((w >> 21) & 1), L = (int)((w >> 20) & 1);
        int rt = (int)((w >> 12) & 0xF);
        if ((P == 0 && W == 1) || (L && rt == 15)) return;
        uint8_t extra = 0;
        if (op1 == 3 && ((w >> 5) & 3u) == 3u && ((w >> 7) & 0x1Fu) == 0) extra = 0x2; // RRX reads C
        *out_r = (uint8_t)(cr | extra);
        return;
    }
    if (op1 == 3 && ((w >> 4) & 1u) == 1) { // Media
        uint32_t mop1 = (w >> 20) & 0x1Fu, mop2 = (w >> 5) & 7u;
        int rd = (int)((w >> 12) & 0xF);
        if (((mop1 == 0x11u || mop1 == 0x13u) && mop2 == 0 && rd == 15) ||
            (mop1 == 7u && (w & 0xff0u) == 0xf90u) ||
            ((mop1 & 0x1Au) == 0x1Au && (mop2 & 3u) == 2u) ||
            ((mop1 == 0x1Cu || mop1 == 0x1Du) && (mop2 & 3u) == 0) ||
            ((mop1 & 0x18u) == 0x08u && mop2 == 3u) ||
            ((mop1 == 0x0Bu || mop1 == 0x0Fu) && (mop2 == 1u || mop2 == 5u)) ||
            (mop1 == 0x08u && (mop2 & 1u) == 0) ||
            (mop1 == 0x15u && ((mop2 & 6u) == 0 || ((mop2 & 6u) == 6u && rd != 15))) ||
            ((mop1 & 0x1Au) == 0x0Au && (mop2 & 1u) == 0)) {
            *out_r = cr;
        }
        return;
    }
    // op1 == 0 or op1 == 1
    uint32_t b7_4 = (w >> 4) & 0xFu;
    uint32_t b24_20 = (w >> 20) & 0x1Fu;
    if (op1 == 1 && (b24_20 == 0x10u || b24_20 == 0x14u)) { *out_r = cr; return; } // MOVW/MOVT
    if (op1 == 1 && b24_20 == 0x12u && ((w >> 16) & 0xFu) == 0) { *out_r = cr; return; } // NOP/hint
    if (op1 == 1 && (b24_20 & 0x1Bu) == 0x12u && ((w >> 16) & 0xFu) != 0) { // MSR imm
        *out_r = cr;
        if (cond == 0xEu && (((w >> 16) & 0xFu) & 8u)) *out_w = 0xFu;
        return;
    }
    if (op1 == 0 && b7_4 == 9u) { // Multiply / Exclusives
        uint32_t op = b24_20;
        if (op <= 3u || (op >= 8u && op <= 15u)) {
            *out_r = cr;
            if (cond == 0xEu && (op & 1u)) *out_w = 0xCu; // N|Z
            return;
        }
        if (op == 4u || op == 6u || (op >= 0x18u && op <= 0x1Fu)) { *out_r = cr; return; }
        return;
    }
    if (op1 == 0 && (b7_4 & 9u) == 9u && b7_4 != 9u) { // Extra load/store
        int P = (int)((w >> 24) & 1), W = (int)((w >> 21) & 1);
        if (!(P == 0 && W == 1)) *out_r = cr;
        return;
    }
    if (op1 == 0 && (b24_20 & 0x19u) == 0x10u && ((w >> 7) & 1u) == 0) { // Misc
        uint32_t op = (w >> 21) & 3u, op2 = (w >> 4) & 7u;
        if ((op == 3u && op2 == 1u) || (op2 == 4u && op < 3u && cond == 0xEu && ((w >> 8) & 0xDu) == 0)) {
            *out_r = cr; // CLZ, CRC32
        } else if ((op == 1u || op == 3u) && op2 == 0) { // MSR reg
            *out_r = cr;
            if (cond == 0xEu && (((w >> 16) & 0xFu) & 8u)) *out_w = 0xFu;
        }
        return; // BX / BLX / MRS remain conservative (reads=0xF)
    }
    if (op1 == 0 && (b24_20 & 0x19u) == 0x10u && ((w >> 7) & 1u) == 1 && ((w >> 4) & 1u) == 0) {
        *out_r = cr; return; // Halfword multiplies
    }
    // Standard Data Processing (7h)
    uint32_t alu = (w >> 21) & 0xFu;
    int S = (int)((w >> 20) & 1);
    int rd = (int)((w >> 12) & 0xF);
    int is_cmp = (alu >= 8u && alu <= 11u);
    if (is_cmp && S == 0) return;
    if (!is_cmp && rd == 15) return; // writes PC -> indirect branch
    uint8_t op_r = 0;
    if (alu == 5u || alu == 6u || alu == 7u) op_r |= 0x2u; // ADC/SBC/RSC read C
    int is_reg_sh = (op1 == 0 && ((w >> 4) & 1u) == 1 && ((w >> 7) & 1u) == 0);
    int is_rrx = (op1 == 0 && !is_reg_sh && ((w >> 5) & 3u) == 3u && ((w >> 7) & 0x1Fu) == 0);
    if (is_rrx) op_r |= 0x2u; // RRX reads C
    *out_r = (uint8_t)(cr | op_r);
    if (cond == 0xEu && S) {
        int is_log = (alu == 0u || alu == 1u || alu == 8u || alu == 9u ||
                      alu == 12u || alu == 13u || alu == 14u || alu == 15u);
        if (!is_log) {
            *out_w = 0xFu; // ADDS/SUBS/RSBS/ADCS/SBCS/RSCS/CMP/CMN overwrite N,Z,C,V
        } else {
            uint8_t wr = 0xCu; // N|Z
            if (op1 == 1) {
                if (((w >> 8) & 0xFu) != 0) wr |= 0x2u; // rotated imm sets C
            } else if (!is_reg_sh) {
                int sht = (int)((w >> 5) & 3u), sh = (int)((w >> 7) & 0x1Fu);
                if (!(sht == 0 && sh == 0)) wr |= 0x2u; // non-trivial imm shift sets C
            }
            *out_w = wr;
        }
    }
}

static uint8_t arm_live_flags_rec(const uint8_t *text, uint32_t nwords, uint32_t idx, int steps, int br_budget) {
    uint8_t needed = 0, alive = 0xFu;
    while (steps > 0 && alive && idx < nwords) {
        uint32_t w;
        memcpy(&w, text + idx * 4, 4);
        uint8_t r, wr; int br; int32_t bdelta;
        arm_insn_flags(w, &r, &wr, &br, &bdelta);
        needed |= (uint8_t)(r & alive);
        alive &= (uint8_t)~wr;
        if (!alive) return needed;
        if (br == 2) {
            int64_t tgt = (int64_t)idx * 4 + bdelta;
            if (tgt < 0 || tgt >= (int64_t)nwords * 4 || (tgt & 3)) return (uint8_t)(needed | alive);
            idx = (uint32_t)(tgt >> 2);
            steps--;
            continue;
        }
        if (br == 1) {
            if (br_budget <= 0) return (uint8_t)(needed | alive);
            int64_t tgt = (int64_t)idx * 4 + bdelta;
            if (tgt < 0 || tgt >= (int64_t)nwords * 4 || (tgt & 3)) return (uint8_t)(needed | alive);
            uint8_t lf = arm_live_flags_rec(text, nwords, idx + 1, steps - 1, br_budget - 1);
            uint8_t lt = arm_live_flags_rec(text, nwords, (uint32_t)(tgt >> 2), steps - 1, br_budget - 1);
            return (uint8_t)(needed | ((lf | lt) & alive));
        }
        idx++;
        steps--;
    }
    return (uint8_t)(needed | alive);
}

static uint8_t arm_live_flags(const uint8_t *text, uint32_t nwords, uint32_t i) {
    return arm_live_flags_rec(text, nwords, i + 1, 16, 2);
}

static uint8_t thumb_live_flags_rec(const thumb_rec_t *trecs, size_t ntrecs, size_t idx, int steps, int br_budget) {
    uint8_t needed = 0, alive = 0xFu;
    while (steps > 0 && alive && idx < ntrecs) {
        const thumb_rec_t *t = &trecs[idx];
        if (t->kind == 0) {
            uint8_t r, wr; int br; int32_t bdelta;
            arm_insn_flags(t->w, &r, &wr, &br, &bdelta);
            needed |= (uint8_t)(r & alive);
            alive &= (uint8_t)~wr;
            if (!alive) return needed;
            if (br != 0) return (uint8_t)(needed | alive);
        } else if (t->kind == 1) { // B / Bcc (target in t->w, odd)
            uint8_t cr = (t->arg < 14u) ? cond_flag_mask(t->arg) : 0;
            needed |= (uint8_t)(cr & alive);
            size_t ti = 0;
            if (!(t->w & 1u) || !thumb_find_rec(trecs, ntrecs, t->w & ~1u, &ti)) return (uint8_t)(needed | alive);
            if (t->arg == 14u) { idx = ti; steps--; continue; }
            if (br_budget <= 0) return (uint8_t)(needed | alive);
            uint8_t lf = thumb_live_flags_rec(trecs, ntrecs, idx + 1, steps - 1, br_budget - 1);
            uint8_t lt = thumb_live_flags_rec(trecs, ntrecs, ti, steps - 1, br_budget - 1);
            return (uint8_t)(needed | ((lf | lt) & alive));
        } else if (t->kind == 4) { // CBZ / CBNZ (reads no flags)
            size_t ti = 0;
            if (br_budget <= 0 || !(t->w & 1u) || !thumb_find_rec(trecs, ntrecs, t->w & ~1u, &ti))
                return (uint8_t)(needed | alive);
            uint8_t lf = thumb_live_flags_rec(trecs, ntrecs, idx + 1, steps - 1, br_budget - 1);
            uint8_t lt = thumb_live_flags_rec(trecs, ntrecs, ti, steps - 1, br_budget - 1);
            return (uint8_t)(needed | ((lf | lt) & alive));
        } else if (t->kind == 6) { // ORN (uncond, no flags)
            // fallthrough
        } else {
            return (uint8_t)(needed | alive); // BL / BLX / TBB / TBH
        }
        if (idx + 1 < ntrecs) {
            uint32_t dpc = trecs[idx + 1].pc - t->pc;
            if (dpc > 4u) return (uint8_t)(needed | alive); // discontinuity gap
        }
        idx++;
        steps--;
    }
    return (uint8_t)(needed | alive);
}

static uint8_t thumb_live_flags(const thumb_rec_t *trecs, size_t ntrecs, size_t i) {
    if (i + 1 >= ntrecs || trecs[i + 1].pc - trecs[i].pc > 4u) return 0xFu;
    return thumb_live_flags_rec(trecs, ntrecs, i + 1, 16, 2);
}

// ---- Translate one ARM32 instruction ----
static void translate_insn(emit_t *e, uint32_t w) {
    uint32_t cond = w >> 28;
    if (cond == 0xFu) {
        if ((w >> 25) == 0x7d) { // BLX immediate: enter Thumb, return to ARM
            uint32_t delta = ((w & 0xffffffu) << 2) | ((w >> 23) & 2);
            if (delta & (1u << 25)) delta |= 0xfc000000u;
            uint32_t target_even = e->cur_off + 8 + delta;
            emit_load_guest_pc(e, 14, e->cur_off + 4, REG_X15);
            size_t adr_idx = emit_ras_push_begin(e);
            if (target_even < e->text_size && thumb_find_rec(e->trecs, e->ntrecs, target_even, NULL)) {
                add_fixup_ex(e, (uint32_t)e->len, target_even | 1u, 1);
                emit(e, a64_bl(0));
            } else {
                emit_load_guest_pc(e, REG_X17, target_even | 1u, REG_X15);
                emit(e, a64_blr(REG_DISP));
            }
            emit_ras_push_end(e, adr_idx);
            e->n_lowered++; return;
        }
        if (translate_uncond_simd(e, w)) { e->n_lowered++; return; }
        emit_fallback(e, w);
        return;
    }

    // Branchless CSEL/CSINC/CSINV for conditional MOVcc / MVNcc (S=0, rd<15)
    if (cond < 0xEu) {
        uint32_t b27_20 = (w >> 20) & 0xFFu;
        int rd = (int)((w >> 12) & 0xF);
        if (rd < 15) {
            if ((b27_20 == 0x1Au || b27_20 == 0x1Eu) && (w & 0xFF0u) == 0) { // MOVcc/MVNcc Rd, Rm (no shift)
                int rm = (int)(w & 0xF);
                if (rm < 15) {
                    if (b27_20 == 0x1Au) emit(e, a64_csel(0, rd, rm, rd, (int)cond));
                    else                 emit(e, a64_csinv(0, rd, rd, rm, (int)(cond ^ 1)));
                    e->n_lowered++; return;
                }
            } else if (b27_20 == 0x3Au || b27_20 == 0x3Eu) { // MOVcc/MVNcc Rd, #imm
                uint32_t rot = ((w >> 8) & 0xFu) * 2;
                uint32_t imm8 = w & 0xFFu;
                uint32_t imm = rot ? ((imm8 >> rot) | (imm8 << (32 - rot))) : imm8;
                if (b27_20 == 0x3Eu) imm = ~imm;
                if (imm == 0)             emit(e, a64_csel(0, rd, REG_ZR, rd, (int)cond));
                else if (imm == 1)        emit(e, a64_csinc(0, rd, rd, REG_ZR, (int)(cond ^ 1)));
                else if (imm == ~0u)      emit(e, a64_csinv(0, rd, rd, REG_ZR, (int)(cond ^ 1)));
                else { emit_mov_imm32(e, REG_X16, imm); emit(e, a64_csel(0, rd, REG_X16, rd, (int)cond)); }
                e->n_lowered++; return;
            }
        }
    }

    // Conditional skip wrapper: b.<inv_cond> after_insn
    size_t cond_br = 0;
    int has_cond = (cond != 0xEu);
    if (has_cond) { cond_br = e->len; emit(e, 0); }

    int ok = 0;
    uint32_t op1 = (w >> 25) & 7u;

    // 1. Branch & Branch-with-Link (B / BL): op1 == 5
    if (op1 == 5) {
        int link = (int)((w >> 24) & 1);
        int32_t imm24 = (int32_t)(w & 0xFFFFFFu);
        if (imm24 & 0x800000) imm24 |= (int32_t)0xFF000000u;
        int64_t target = (int64_t)e->cur_off + 8 + ((int64_t)imm24 * 4);
        if (link) {
            emit_load_guest_pc(e, 14, e->cur_off + 4, REG_X15);
            size_t adr_idx = emit_ras_push_begin(e);
            if (target >= 0 && target < (int64_t)e->text_size && (target & 3) == 0) {
                add_fixup_ex(e, (uint32_t)e->len, (uint32_t)target, 1);
                emit(e, a64_bl(0));
            } else {
                emit_load_guest_pc(e, REG_X17, (uint32_t)target, REG_X15);
                emit(e, a64_blr(REG_DISP));
            }
            emit_ras_push_end(e, adr_idx);
        } else if (target >= 0 && target < (int64_t)e->text_size && (target & 3) == 0) {
            add_fixup(e, (uint32_t)e->len, (uint32_t)target);
            emit(e, a64_b(0));
        } else {
            emit_load_guest_pc(e, REG_X17, (uint32_t)target, REG_X15);
            emit(e, a64_br(REG_DISP));
        }
        ok = 1;
    }
    // 2. SVC (op1 == 7, bit 24 == 1)
    else if (op1 == 7 && ((w >> 24) & 1) == 1) {
        uint32_t imm = w & 0xFFFFFFu;
        emit_load_guest_pc(e, REG_X15, e->cur_off, REG_X16);
        emit_mov_imm32(e, REG_X17, imm);
        emit(e, a64_ldr_uimm(3, REG_X16, REG_CTX, ARM32_CTX_SVC_TRAMP_OFF));
        emit(e, a64_blr(REG_X16));
        ok = 1;
    }
    // 3. Coprocessor (op1 == 6 or op1 == 7): VFP (cp10/11) & CP15 (TLS, barriers, CNTVCT/CNTPCT)
    else if (op1 == 6 || op1 == 7) {
        uint32_t cp = (w >> 8) & 0xFu;
        if (cp == 10 || cp == 11) {
            ok = translate_vfp(e, w);
        } else if (cp == 15) {
            if (op1 == 7 && ((w >> 4) & 1) == 1) { // MRC/MCR p15
                int L = (int)((w >> 20) & 1);
                int opc1 = (int)((w >> 21) & 7), crn = (int)((w >> 16) & 15);
                int rt = (int)((w >> 12) & 15), opc2 = (int)((w >> 5) & 7), crm = (int)(w & 15);
                if (L == 1 && opc1 == 0 && crn == 13 && crm == 0 && opc2 == 3) { // MRC TPIDRURO
                    emit(e, a64_ldr_uimm(2, rt, REG_CTX, ARM32_CTX_TLS32_OFF));
                    ok = 1;
                } else if (opc1 == 0 && crn == 13 && crm == 0 && opc2 == 2) { // MRC/MCR TPIDRURW
                    if (L) emit(e, a64_ldr_uimm(2, rt, REG_CTX, ARM32_CTX_TPIDRURW_OFF));
                    else   emit(e, a64_str_uimm(2, rt, REG_CTX, ARM32_CTX_TPIDRURW_OFF));
                    ok = 1;
                } else if (L == 0 && opc1 == 0 && crn == 7 && crm == 10 && opc2 == 5) { // CP15 DMB
                    emit(e, 0xD5033BBFu); ok = 1;
                } else if (L == 0 && opc1 == 0 && crn == 7 && crm == 10 && opc2 == 4) { // CP15 DSB
                    emit(e, 0xD5033B9Fu); ok = 1;
                } else if (L == 0 && opc1 == 0 && crn == 7 && crm == 5 && opc2 == 4) { // CP15 ISB
                    emit(e, 0xD5033FDFu); ok = 1;
                }
            } else if (op1 == 6 && ((w >> 21) & 0xFu) == 2 && ((w >> 20) & 1) == 1) { // MRRC p15
                int opc1 = (int)((w >> 4) & 0xF), crm = (int)(w & 0xF);
                int rt = (int)((w >> 12) & 0xF), rt2 = (int)((w >> 16) & 0xF);
                if (crm == 14 && (opc1 == 0 || opc1 == 1)) { // CNTPCT / CNTVCT
                    emit(e, a64_ldr_uimm(3, REG_X16, REG_CTX, ARM32_CTX_CNT_TRAMP_OFF));
                    emit(e, a64_blr(REG_X16));
                    emit(e, a64_mov_w(rt, REG_X15));
                    emit(e, a64_mov_w(rt2, REG_X16));
                    ok = 1;
                }
            }
        }
    }
    // 4. LDM / STM (op1 == 4)
    else if (op1 == 4) {
        int P = (int)((w >> 24) & 1), U = (int)((w >> 23) & 1), S = (int)((w >> 22) & 1);
        int W = (int)((w >> 21) & 1), L = (int)((w >> 20) & 1);
        int rn = (int)((w >> 16) & 0xF);
        uint32_t reglist = w & 0xFFFFu;
        if (S == 0 && reglist != 0 && rn != 15) {
            int nregs = __builtin_popcount(reglist);
            uint32_t bytes = (uint32_t)nregs * 4;
            // Lowest address: IA(P=0,U=1): rn; IB(P=1,U=1): rn+4; DA(P=0,U=0): rn-bytes+4; DB(P=1,U=0): rn-bytes
            if (U && !P)      emit(e, a64_mov_w(REG_X15, rn));
            else if (U && P)  emit(e, a64_add_imm(0, 0, REG_X15, rn, 4, 0));
            else if (!U && !P) emit(e, a64_sub_imm(0, 0, REG_X15, rn, bytes - 4, 0));
            else              emit(e, a64_sub_imm(0, 0, REG_X15, rn, bytes, 0));
            emit(e, a64_add_uxtw(REG_X15, REG_BASE, REG_X15));

            // For STM with Rn in reglist & W=1: if Rn is lowest, store old Rn before writeback; we compute new Rn after stores!
            // Pair adjacent registers into 32-bit LDP/STP (2x fewer memory ops; all mapped regs are strictly distinct).
            int regs[16], nlist = 0, load_pc = 0;
            for (int r = 0; r < 16; r++) {
                if (!(reglist & (1u << r))) continue;
                if (L) {
                    if (r == 15) { regs[nlist++] = REG_X17; load_pc = 1; }
                    else if (r == rn) regs[nlist++] = REG_X16;
                    else regs[nlist++] = r;
                } else {
                    if (r == 15) { emit_load_guest_pc(e, REG_X16, e->cur_off + 8, REG_X17); regs[nlist++] = REG_X16; }
                    else regs[nlist++] = r;
                }
            }
            int k = 0;
            for (; k + 1 < nlist; k += 2) {
                emit(e, L ? a64_ldp_w(regs[k], regs[k + 1], REG_X15, k * 4)
                          : a64_stp_w(regs[k], regs[k + 1], REG_X15, k * 4));
            }
            if (k < nlist) {
                emit(e, L ? a64_ldr_uimm(2, regs[k], REG_X15, (uint32_t)k * 4)
                          : a64_str_uimm(2, regs[k], REG_X15, (uint32_t)k * 4));
            }
            if (W && !(L && (reglist & (1u << rn)))) {
                if (U) emit(e, a64_add_imm(0, 0, rn, rn, bytes, 0));
                else   emit(e, a64_sub_imm(0, 0, rn, rn, bytes, 0));
            }
            if (L && (reglist & (1u << rn))) emit(e, a64_mov_w(rn, REG_X16));
            if (load_pc) emit_ras_return(e, REG_X17);
            ok = 1;
        }
    }
    // 5. Single Data Transfer: LDR / STR / LDRB / STRB (op1 == 2 imm, op1 == 3 reg with bit4 == 0)
    else if (op1 == 2 || (op1 == 3 && ((w >> 4) & 1) == 0)) {
        int P = (int)((w >> 24) & 1), U = (int)((w >> 23) & 1), B = (int)((w >> 22) & 1);
        int W = (int)((w >> 21) & 1), L = (int)((w >> 20) & 1);
        int rn = (int)((w >> 16) & 0xF), rt = (int)((w >> 12) & 0xF);
        int wb = (!P) || W;
        if (!(P == 0 && W == 1)) { // exclude LDRT/STRT
            int rn_reg = read_reg(e, rn, REG_X15, 8);
            int addr_reg = REG_X15;
            if (op1 == 2) {
                uint32_t imm12 = w & 0xFFFu;
                if (P) {
                    if (imm12 == 0) {
                        if (!wb && rn < 15) addr_reg = rn;
                        else if (rn_reg != REG_X15) emit(e, a64_mov_w(REG_X15, rn_reg));
                    } else if (U) emit(e, a64_add_imm(0, 0, REG_X15, rn_reg, imm12, 0));
                    else          emit(e, a64_sub_imm(0, 0, REG_X15, rn_reg, imm12, 0));
                } else {
                    if (rn_reg != REG_X15) emit(e, a64_mov_w(REG_X15, rn_reg));
                }
            } else {
                int rm = (int)(w & 0xF);
                int sht = (int)((w >> 5) & 3), sh = (int)((w >> 7) & 0x1F);
                emit_shift_reg(e, rm, sht, 0, sh, 0, 1); // w16 = offset
                if (P) {
                    if (U) emit(e, a64_add_reg(0, 0, REG_X15, rn_reg, REG_X16, 0, 0));
                    else   emit(e, a64_sub_reg(0, 0, REG_X15, rn_reg, REG_X16, 0, 0));
                } else {
                    if (rn_reg != REG_X15) emit(e, a64_mov_w(REG_X15, rn_reg));
                }
            }
            // Compute writeback address before load if P==0 (post-indexed)
            if (!P && wb && rn != 15) {
                if (op1 == 2) {
                    uint32_t imm12 = w & 0xFFFu;
                    if (U) emit(e, a64_add_imm(0, 0, REG_X17, REG_X15, imm12, 0));
                    else   emit(e, a64_sub_imm(0, 0, REG_X17, REG_X15, imm12, 0));
                } else {
                    if (U) emit(e, a64_add_reg(0, 0, REG_X17, REG_X15, REG_X16, 0, 0));
                    else   emit(e, a64_sub_reg(0, 0, REG_X17, REG_X15, REG_X16, 0, 0));
                }
            } else if (P && wb && rn != 15) {
                emit(e, a64_mov_w(REG_X17, REG_X15));
            }
            int sz = B ? 0 : 2;
            if (L) {
                int dst = (rt == 15) ? REG_X16 : rt;
                emit(e, a64_ldr_uxtw(sz, dst, REG_BASE, addr_reg));
                if (wb && rn != 15 && rn != rt) emit(e, a64_mov_w(rn, REG_X17));
                if (rt == 15) {
                    if (rn == 13) emit_ras_return(e, REG_X16);
                    else          emit_indirect_branch(e, REG_X16);
                }
            } else {
                int src = (rt == 15) ? (emit_load_guest_pc(e, REG_X16, e->cur_off + 8, REG_X26), REG_X16) : rt;
                emit(e, a64_str_uxtw(sz, src, REG_BASE, addr_reg));
                if (wb && rn != 15) emit(e, a64_mov_w(rn, REG_X17));
            }
            ok = 1;
        }
    }
    // 6. Media instructions (op1 == 3, bit4 == 1)
    else if (op1 == 3 && ((w >> 4) & 1) == 1) {
        uint32_t mop1 = (w >> 20) & 0x1Fu;
        uint32_t mop2 = (w >> 5) & 7u;
        int rd = (int)((w >> 12) & 0xF), rn = (int)((w >> 16) & 0xF), rm = (int)(w & 0xF);
        // SDIV / UDIV: mop1 == 0x11 (SDIV) or 0x13 (UDIV), mop2 == 0
        if ((mop1 == 0x11u || mop1 == 0x13u) && mop2 == 0 && rd == 15) {
            int dst = rn, a = rm, b = (int)((w >> 8) & 0xF);
            emit(e, (mop1 == 0x11u) ? a64_sdiv_w(dst, a, b) : a64_udiv_w(dst, a, b));
            ok = 1;
        }
        // UHADD8 averages four unsigned bytes independently, rounding down.
        else if (mop1 == 7 && (w & 0xff0) == 0xf90 && rn != 15 && rm != 15 && rd != 15) {
            emit(e, a64_fmov_sw(16, rn));
            emit(e, a64_fmov_sw(17, rm));
            emit(e, 0x2E310610u); // UHADD v16.8b, v16.8b, v17.8b
            emit(e, a64_fmov_ws(rd, 16));
            ok = 1;
        }
        // UBFX / SBFX: (mop1 & 0x1A) == 0x1A (bit 0 is widthm1[4]!), (mop2 & 3) == 2
        else if ((mop1 & 0x1Au) == 0x1Au && (mop2 & 3u) == 2) {
            int is_u = (int)((mop1 >> 2) & 1);
            int lsb = (int)((w >> 7) & 0x1F);
            int widthm1 = (int)((w >> 16) & 0x1F);
            int imms = lsb + widthm1;
            if (imms > 31) imms = 31;
            emit(e, is_u ? a64_ubfm(0, rd, rm, lsb, imms) : a64_sbfm(0, rd, rm, lsb, imms));
            ok = 1;
        }
        // BFI / BFC: mop1 == 0x1C or 0x1D, (mop2 & 3) == 0
        else if ((mop1 == 0x1Cu || mop1 == 0x1Du) && (mop2 & 3u) == 0) {
            int lsb = (int)((w >> 7) & 0x1F);
            int msb = (int)((w >> 16) & 0x1F);
            int width = msb - lsb + 1;
            if (width > 0) {
                int src = (rm == 15) ? REG_ZR : rm; // rm==15 is BFC!
                emit(e, a64_bfm(0, rd, src, (32 - lsb) & 31, width - 1));
                ok = 1;
            }
        }
        // UXTB / UXTH / SXTB / SXTH / UXTAB / UXTAH / SXTAB / SXTAH: (mop1 & 0x18) == 0x08, mop2 == 3
        else if ((mop1 & 0x18u) == 0x08u && mop2 == 3) {
            int rot = (int)(((w >> 10) & 3u) * 8);
            int op = (int)(mop1 & 7u); // 2=SXTB, 3=SXTH, 6=UXTB, 7=UXTH, 0=SXTB16, 4=UXTB16
            if (op == 2 || op == 3 || op == 6 || op == 7) {
                int src = rm;
                if (rot) { emit(e, a64_extr(0, REG_X16, rm, rm, rot)); src = REG_X16; }
                int imms = (op & 1) ? 15 : 7;
                int is_u = (op >= 4);
                if (rn == 15) {
                    emit(e, is_u ? a64_ubfm(0, rd, src, 0, imms) : a64_sbfm(0, rd, src, 0, imms));
                } else {
                    emit(e, is_u ? a64_ubfm(0, REG_X16, src, 0, imms) : a64_sbfm(0, REG_X16, src, 0, imms));
                    emit(e, a64_add_reg(0, 0, rd, rn, REG_X16, 0, 0));
                }
                ok = 1;
            } else if (op == 0 || op == 4) { // SXTB16 / UXTB16 / SXTAB16 / UXTAB16
                int src = rm;
                if (rot) { emit(e, a64_extr(0, REG_X16, rm, rm, rot)); src = REG_X16; }
                int is_u = (op == 4);
                emit(e, is_u ? a64_ubfm(0, REG_X15, src, 0, 7)  : a64_sbfm(0, REG_X15, src, 0, 7));
                emit(e, is_u ? a64_ubfm(0, REG_X17, src, 16, 23) : a64_sbfm(0, REG_X17, src, 16, 23));
                if (rn != 15) {
                    emit(e, a64_add_reg(0, 0, REG_X15, REG_X15, rn, 0, 0));
                    emit(e, a64_ubfm(0, REG_X16, rn, 16, 31));
                    emit(e, a64_add_reg(0, 0, REG_X17, REG_X17, REG_X16, 0, 0));
                }
                emit(e, a64_ubfm(0, rd, REG_X15, 0, 15));
                emit(e, a64_bfm(0, rd, REG_X17, 16, 15));
                ok = 1;
            }
        }
        // REV / REV16 / RBIT / REVSH: mop1 == 0x0B or 0x0F
        else if (mop1 == 0x0Bu && mop2 == 1) { emit(e, a64_rev_w(rd, rm)); ok = 1; }
        else if (mop1 == 0x0Bu && mop2 == 5) { emit(e, a64_rev16_w(rd, rm)); ok = 1; }
        else if (mop1 == 0x0Fu && mop2 == 1) { emit(e, a64_rbit_w(rd, rm)); ok = 1; }
        else if (mop1 == 0x0Fu && mop2 == 5) { emit(e, a64_rev16_w(REG_X16, rm)); emit(e, a64_sbfm(0, rd, REG_X16, 0, 15)); ok = 1; }
        // PKHBT / PKHTB: mop1 == 0x08, (mop2 & 1) == 0
        else if (mop1 == 0x08u && (mop2 & 1u) == 0) {
            int tb = (int)((w >> 6) & 1), sh = (int)((w >> 7) & 0x1F);
            if (!tb) { // PKHBT: rd[15:0]=rn[15:0], rd[31:16]=(rm<<sh)[31:16]
                if (sh) emit(e, a64_ubfm(0, REG_X16, rm, 32 - sh, 31 - sh));
                else    emit(e, a64_mov_w(REG_X16, rm));
                emit(e, a64_ubfm(0, REG_X16, REG_X16, 16, 31));
                if (rd != rn) emit(e, a64_mov_w(rd, rn));
                emit(e, a64_bfm(0, rd, REG_X16, 16, 15));
            } else { // PKHTB: rd[31:16]=rn[31:16], rd[15:0]=(rm>>sh)[15:0]
                emit(e, sh ? a64_sbfm(0, REG_X16, rm, sh, 31) : a64_sbfm(0, REG_X16, rm, 31, 31));
                if (rd != rn) emit(e, a64_mov_w(rd, rn));
                emit(e, a64_bfm(0, rd, REG_X16, 0, 15));
            }
            ok = 1;
        }
        // SMMUL[R] / SMMLA[R] / SMMLS[R]: mop1 == 0x15, bits 7:6 == 0 (SMMUL/SMMLA) or 3 (SMMLS, Ra!=15), bit 5 == R
        else if (mop1 == 0x15u && ((mop2 & 6u) == 0 || ((mop2 & 6u) == 6 && rd != 15))) {
            int ra = rd, dst = rn, a = rm, b = (int)((w >> 8) & 0xF);
            int R = (int)((w >> 5) & 1);
            int is_sub = (int)((w >> 6) & 3u) == 3;
            emit(e, a64_smaddl(REG_X15, a, b, REG_ZR)); // x15 = (int64)a * (int64)b
            if (is_sub) { // SMMLS: (ra<<32) - x15
                emit(e, a64_ubfm(1, REG_X16, ra, 32, 31)); // x16 = (uint64)ra << 32
                emit(e, a64_sub_reg(1, 0, REG_X15, REG_X16, REG_X15, 0, 0));
            } else if (ra != 15) { // SMMLA: (ra<<32) + x15
                emit(e, a64_ubfm(1, REG_X16, ra, 32, 31));
                emit(e, a64_add_reg(1, 0, REG_X15, REG_X16, REG_X15, 0, 0));
            }
            if (R) { emit(e, a64_movz_w(REG_X16, 0x8000u, 1)); emit(e, a64_add_reg(1, 0, REG_X15, REG_X15, REG_X16, 0, 0)); }
            emit(e, a64_ubfm(1, dst, REG_X15, 32, 63));
            ok = 1;
        }
        // SSAT / USAT: (mop1 & 0x1A) == 0x0A (0x0A/0x0B=SSAT, 0x0E/0x0F=USAT), (mop2 & 1) == 0
        else if ((mop1 & 0x1Au) == 0x0Au && (mop2 & 1u) == 0) {
            int is_u = (int)((mop1 >> 2) & 1);
            int sat = (int)((w >> 16) & 0x1F); // SSAT: 1..32 = sat+1; USAT: 0..31 = sat
            int sh_t = (int)((w >> 6) & 1);    // 0=LSL, 1=ASR
            int sh = (int)((w >> 7) & 0x1F);
            int touches_nzcv = is_u || (sat + 1 != 32);
            int save_nzcv = touches_nzcv && (e->live_flags != 0);
            if (save_nzcv) emit(e, a64_mrs_nzcv(REG_X25));
            emit_shift_reg(e, rm, sh_t ? 2 : 0, 0, sh, 0, 0); // w16 = shifted (signed)
            if (is_u) {
                uint32_t hi = (sat == 31) ? 0x7FFFFFFFu : ((1u << sat) - 1u);
                emit_mov_imm32(e, REG_X15, hi);
                emit(e, a64_sub_imm(0, 1, REG_ZR, REG_X16, 0, 0)); // cmp w16, #0
                emit(e, a64_csel(0, rd, REG_ZR, REG_X16, 11 /*lt*/));
                emit(e, a64_sub_reg(0, 1, REG_ZR, rd, REG_X15, 0, 0)); // cmp rd, hi
                emit(e, a64_csel(0, rd, REG_X15, rd, 12 /*gt*/));
            } else {
                int bits = sat + 1;
                if (bits == 32) {
                    emit(e, a64_mov_w(rd, REG_X16));
                } else {
                    int32_t hi = (1 << (bits - 1)) - 1;
                    int32_t lo = -(1 << (bits - 1));
                    emit_mov_imm32(e, REG_X15, (uint32_t)hi);
                    emit_mov_imm32(e, REG_X17, (uint32_t)lo);
                    emit(e, a64_sub_reg(0, 1, REG_ZR, REG_X16, REG_X15, 0, 0));
                    emit(e, a64_csel(0, rd, REG_X15, REG_X16, 12 /*gt*/));
                    emit(e, a64_sub_reg(0, 1, REG_ZR, rd, REG_X17, 0, 0));
                    emit(e, a64_csel(0, rd, REG_X17, rd, 11 /*lt*/));
                }
            }
            if (save_nzcv) emit(e, a64_msr_nzcv(REG_X25));
            ok = 1;
        }
        // UDF (0xE7F....F): leave ok = 0 so it hits fallback/trap cleanly!
    }
    // 7. Data Processing, Multiply, Extra Load/Store, Exclusives, BX/BLX, CLZ, MOVW/MOVT (op1 == 0 or op1 == 1)
    else if (op1 == 0 || op1 == 1) {
        uint32_t b7_4 = (w >> 4) & 0xFu;
        uint32_t b24_20 = (w >> 20) & 0x1Fu;

        // 7a. MOVW / MOVT (op1 == 1, b24_20 == 0x10 MOVW or 0x14 MOVT)
        if (op1 == 1 && (b24_20 == 0x10u || b24_20 == 0x14u)) {
            int rd = (int)((w >> 12) & 0xF);
            uint16_t imm16 = (uint16_t)(((w >> 4) & 0xF000u) | (w & 0xFFFu));
            emit(e, (b24_20 == 0x10u) ? a64_movz_w(rd, imm16, 0) : a64_movk_w(rd, imm16, 1));
            ok = 1;
        }
        // 7b. Hints / NOP / YIELD / WFE / WFI / SEV (op1 == 1, b24_20 == 0x12, (w>>16)&0xF == 0)
        else if (op1 == 1 && b24_20 == 0x12u && ((w >> 16) & 0xFu) == 0) {
            emit(e, a64_nop()); ok = 1;
        }
        // 7c. MSR imm (op1 == 1, (b24_20 & 0x1B) == 0x12, mask != 0)
        else if (op1 == 1 && (b24_20 & 0x1Bu) == 0x12u && ((w >> 16) & 0xFu) != 0) {
            uint32_t rot = ((w >> 8) & 0xFu) * 2;
            uint32_t imm8 = w & 0xFFu;
            uint32_t imm = rot ? ((imm8 >> rot) | (imm8 << (32 - rot))) : imm8;
            uint32_t mask = (w >> 16) & 0xFu;
            if (mask & 8) { emit_mov_imm32(e, REG_X15, imm & 0xF0000000u); emit(e, a64_msr_nzcv(REG_X15)); }
            ok = 1;
        }
        // 7d. Multiply & Exclusives & Acquire/Release (op1 == 0, b7_4 == 9)
        else if (op1 == 0 && b7_4 == 9) {
            uint32_t op = (w >> 20) & 0x1Fu;
            if (op <= 3) { // MUL (0/1) / MLA (2/3)
                int rd = (int)((w >> 16) & 0xF), ra = (int)((w >> 12) & 0xF), rm = (int)((w >> 8) & 0xF), rn = (int)(w & 0xF);
                int S = (int)(op & 1);
                emit(e, a64_madd(0, rd, rn, rm, (op >= 2) ? ra : REG_ZR));
                if (S && e->live_flags) {
                    int keep_cv = (e->live_flags & 3u) != 0;
                    if (keep_cv) emit(e, a64_mrs_nzcv(REG_X25));
                    emit(e, a64_sub_imm(0, 1, REG_ZR, rd, 0, 0));
                    if (keep_cv) emit_merge_nz_with_cv_in_x25(e);
                }
                ok = 1;
            } else if (op == 6) { // MLS
                int rd = (int)((w >> 16) & 0xF), ra = (int)((w >> 12) & 0xF), rm = (int)((w >> 8) & 0xF), rn = (int)(w & 0xF);
                emit(e, a64_msub(0, rd, rn, rm, ra));
                ok = 1;
            } else if (op == 4) { // UMAAL: RdLo, RdHi = Rn*Rm + RdLo + RdHi (unsigned 64-bit)
                int rdhi = (int)((w >> 16) & 0xF), rdlo = (int)((w >> 12) & 0xF), rm = (int)((w >> 8) & 0xF), rn = (int)(w & 0xF);
                emit(e, a64_umaddl(REG_X15, rn, rm, REG_ZR));
                emit(e, a64_add_uxtw(REG_X15, REG_X15, rdlo));
                emit(e, a64_add_uxtw(REG_X15, REG_X15, rdhi));
                emit(e, a64_mov_w(rdlo, REG_X15));
                emit(e, a64_ubfm(1, rdhi, REG_X15, 32, 63));
                ok = 1;
            } else if (op >= 8 && op <= 15) { // UMULL(8/9), UMLAL(10/11), SMULL(12/13), SMLAL(14/15)
                int rdhi = (int)((w >> 16) & 0xF), rdlo = (int)((w >> 12) & 0xF), rm = (int)((w >> 8) & 0xF), rn = (int)(w & 0xF);
                int is_s = (op >= 12), is_acc = (op & 2) != 0, S = (int)(op & 1);
                if (is_acc) {
                    emit(e, a64_mov_w(REG_X16, rdlo));
                    emit(e, a64_bfm(1, REG_X16, rdhi, 32, 31));
                    emit(e, is_s ? a64_smaddl(REG_X15, rn, rm, REG_X16) : a64_umaddl(REG_X15, rn, rm, REG_X16));
                } else {
                    emit(e, is_s ? a64_smaddl(REG_X15, rn, rm, REG_ZR) : a64_umaddl(REG_X15, rn, rm, REG_ZR));
                }
                emit(e, a64_mov_w(rdlo, REG_X15));
                emit(e, a64_ubfm(1, rdhi, REG_X15, 32, 63));
                if (S && e->live_flags) {
                    int keep_cv = (e->live_flags & 3u) != 0;
                    if (keep_cv) emit(e, a64_mrs_nzcv(REG_X25));
                    emit(e, a64_sub_imm(1, 1, REG_ZR, REG_X15, 0, 0)); // sets N,Z from 64-bit result
                    if (keep_cv) emit_merge_nz_with_cv_in_x25(e);
                }
                ok = 1;
            } else if (op >= 0x18u && op <= 0x1Fu) { // Exclusives & Acquire/Release (LDREX/STREX/LDAEX/STLEX/LDA/STL)
                int rn = (int)((w >> 16) & 0xF), rt = (int)((w >> 12) & 0xF), rm = (int)(w & 0xF);
                int is_load = (int)(op & 1);
                int sz_code = (int)((op >> 1) & 3); // 0=word, 1=double, 2=byte, 3=half
                // ARMv8 A32 sync primitives (bits 27:24=0001, 23=1, 7:4=1001):
                //   bit 11:8 = 0xF: LDREX/STREX (no acq/rel)
                //   bit 11:8 = 0xE: LDAEX/STLEX (acq/rel exclusive)
                //   bit 11:8 = 0xC: LDA/STL (acquire/release non-exclusive!)
                uint32_t b11_8 = (w >> 8) & 0xFu;
                emit(e, a64_add_uxtw(REG_X15, REG_BASE, rn));
                if (b11_8 == 0xCu && sz_code != 1) { // LDA / STL
                    int sz = (sz_code == 0) ? 2 : (sz_code == 2) ? 0 : 1;
                    if (is_load) emit(e, a64_ldar(sz, rt, REG_X15));
                    else         emit(e, a64_stlr(sz, rm, REG_X15));
                    ok = 1;
                } else if (b11_8 == 0xFu || b11_8 == 0xEu) {
                    // Emit acquire/release exclusives (LDAXR/STLXR) for plain LDREX/STREX too:
                    // ARM32 games tuned for Cortex-A57 (e.g. sead::mc::JobQueue spinlocks) omit
                    // the acquire DMB after STREX, which Apple Silicon's deeper OOO window can
                    // speculate past and read stale critical-section state.
                    int ord = 1;
                    if (sz_code == 1) { // LDREXD / STREXD / LDAEXD / STLEXD
                        if (is_load) {
                            emit(e, a64_ldxr(3, ord, REG_X16, REG_X15));
                            emit(e, a64_mov_w(rt, REG_X16));
                            emit(e, a64_ubfm(1, rt + 1, REG_X16, 32, 63));
                        } else {
                            emit(e, a64_mov_w(REG_X16, rm));
                            emit(e, a64_bfm(1, REG_X16, rm + 1, 32, 31));
                            emit(e, a64_stxr(3, ord, rt, REG_X16, REG_X15));
                        }
                        ok = 1;
                    } else {
                        int sz = (sz_code == 0) ? 2 : (sz_code == 2) ? 0 : 1;
                        if (is_load) emit(e, a64_ldxr(sz, ord, rt, REG_X15));
                        else         emit(e, a64_stxr(sz, ord, rt, rm, REG_X15));
                        ok = 1;
                    }
                }
            }
        }
        // 7e. Extra Load/Store: LDRH/STRH/LDRSB/LDRSH/LDRD/STRD (op1 == 0, (b7_4 & 9) == 9 && b7_4 != 9)
        else if (op1 == 0 && (b7_4 & 9u) == 9u && b7_4 != 9u) {
            int P = (int)((w >> 24) & 1), U = (int)((w >> 23) & 1), I = (int)((w >> 22) & 1);
            int W = (int)((w >> 21) & 1), L = (int)((w >> 20) & 1);
            int rn = (int)((w >> 16) & 0xF), rt = (int)((w >> 12) & 0xF);
            int op2 = (int)((w >> 5) & 3); // 1=H, 2=SB/D, 3=SH/D
            int wb = (!P) || W;
            if (!(P == 0 && W == 1)) {
                int rn_reg = read_reg(e, rn, REG_X15, 8);
                uint32_t imm8 = ((w >> 4) & 0xF0u) | (w & 0xFu);
                int rm = (int)(w & 0xF);
                int addr_reg = REG_X15;
                if (P) {
                    if (I) {
                        if (imm8 == 0) {
                            if (!wb && rn < 15 && !(L == 0 && (op2 == 2 || op2 == 3))) addr_reg = rn;
                            else if (rn_reg != REG_X15) emit(e, a64_mov_w(REG_X15, rn_reg));
                        } else if (U) emit(e, a64_add_imm(0, 0, REG_X15, rn_reg, imm8, 0));
                        else          emit(e, a64_sub_imm(0, 0, REG_X15, rn_reg, imm8, 0));
                    } else {
                        if (U) emit(e, a64_add_reg(0, 0, REG_X15, rn_reg, rm, 0, 0));
                        else   emit(e, a64_sub_reg(0, 0, REG_X15, rn_reg, rm, 0, 0));
                    }
                } else {
                    if (rn_reg != REG_X15) emit(e, a64_mov_w(REG_X15, rn_reg));
                }
                if (wb && rn != 15) {
                    if (!P) {
                        if (I) {
                            if (U) emit(e, a64_add_imm(0, 0, REG_X17, REG_X15, imm8, 0));
                            else   emit(e, a64_sub_imm(0, 0, REG_X17, REG_X15, imm8, 0));
                        } else {
                            if (U) emit(e, a64_add_reg(0, 0, REG_X17, REG_X15, rm, 0, 0));
                            else   emit(e, a64_sub_reg(0, 0, REG_X17, REG_X15, rm, 0, 0));
                        }
                    } else {
                        emit(e, a64_mov_w(REG_X17, REG_X15));
                    }
                }
                if (L == 0 && op2 == 1) { // STRH
                    emit(e, a64_str_uxtw(1, rt, REG_BASE, addr_reg));
                    if (wb && rn != 15) emit(e, a64_mov_w(rn, REG_X17));
                    ok = 1;
                } else if (L == 1 && op2 == 1) { // LDRH
                    emit(e, a64_ldr_uxtw(1, rt, REG_BASE, addr_reg));
                    if (wb && rn != 15 && rn != rt) emit(e, a64_mov_w(rn, REG_X17));
                    ok = 1;
                } else if (L == 1 && op2 == 2) { // LDRSB
                    emit(e, a64_ldrsb_uxtw(rt, REG_BASE, addr_reg));
                    if (wb && rn != 15 && rn != rt) emit(e, a64_mov_w(rn, REG_X17));
                    ok = 1;
                } else if (L == 1 && op2 == 3) { // LDRSH
                    emit(e, a64_ldrsh_uxtw(rt, REG_BASE, addr_reg));
                    if (wb && rn != 15 && rn != rt) emit(e, a64_mov_w(rn, REG_X17));
                    ok = 1;
                } else if (L == 0 && op2 == 2) { // LDRD
                    emit(e, a64_add_uxtw(REG_X15, REG_BASE, REG_X15));
                    if (rt < 14) {
                        emit(e, a64_ldp_w(rt, rt + 1, REG_X15, 0));
                    } else {
                        emit(e, a64_ldr_uimm(2, REG_X16, REG_X15, 0));
                        emit(e, a64_ldr_uimm(2, rt + 1, REG_X15, 4));
                        emit(e, a64_mov_w(rt, REG_X16));
                    }
                    if (wb && rn != 15 && rn != rt && rn != rt + 1) emit(e, a64_mov_w(rn, REG_X17));
                    ok = 1;
                } else if (L == 0 && op2 == 3) { // STRD
                    emit(e, a64_add_uxtw(REG_X15, REG_BASE, REG_X15));
                    emit(e, a64_stp_w(rt, rt + 1, REG_X15, 0));
                    if (wb && rn != 15) emit(e, a64_mov_w(rn, REG_X17));
                    ok = 1;
                }
            }
        }
        // 7f. Misc instructions (op1 == 0, (b24_20 & 0x19) == 0x10): BX, BLX, CLZ, MRS, MSR, halfword muls
        else if (op1 == 0 && (b24_20 & 0x19u) == 0x10u && ((w >> 7) & 1) == 0) {
            uint32_t op = (w >> 21) & 3u;
            uint32_t op2 = (w >> 4) & 7u;
            int rd = (int)((w >> 12) & 0xF), rm = (int)(w & 0xF);
            if (op == 1 && op2 == 1) { // BX Rm
                int r = read_reg(e, rm, REG_X17, 8);
                emit_ras_return(e, r);
                ok = 1;
            } else if (op == 1 && op2 == 3) { // BLX Rm
                int r = read_reg(e, rm, REG_X17, 8);
                if (r != REG_X17) emit(e, a64_mov_w(REG_X17, r)); // read BEFORE clobbering w14 (in case blx lr!)
                emit_load_guest_pc(e, 14, e->cur_off + 4, REG_X15);
                size_t adr_idx = emit_ras_push_begin(e);
                emit(e, a64_blr(REG_DISP));
                emit_ras_push_end(e, adr_idx);
                ok = 1;
            } else if (op == 3 && op2 == 1) { // CLZ Rd, Rm
                emit(e, a64_clz_w(rd, rm));
                ok = 1;
            } else if ((op == 0 || op == 2) && op2 == 0) { // MRS Rd, APSR
                emit(e, a64_mrs_nzcv(rd));
                emit(e, a64_log_reg(0, 1 /*orr*/, 0, rd, rd, REG_QGE, 0, 0));
                ok = 1;
            } else if (op2 == 4 && op < 3 && cond == 0xEu && ((w >> 8) & 0xDu) == 0) {
                // ARMv8 A32 CRC32{C}{B,H,W} Rd, Rn, Rm -> AArch64 CRC32{C}{B,H,W} Wd, Wn, Wm
                int rn = (int)((w >> 16) & 0xF);
                uint32_t c_bit = (w >> 9) & 1u;
                emit(e, 0x1AC04000u | (c_bit << 12) | (op << 10) | ((uint32_t)rm << 16) | ((uint32_t)rn << 5) | (uint32_t)rd);
                ok = 1;
            } else if ((op == 1 || op == 3) && op2 == 0) { // MSR APSR, Rm
                uint32_t mask = (w >> 16) & 0xFu;
                if (mask & 8) {
                    emit(e, a64_msr_nzcv(rm));
                    // Q bit (bit 27)
                    emit(e, a64_ubfm(0, REG_X15, rm, 27, 27));
                    emit(e, a64_bfm(0, REG_QGE, REG_X15, 5, 0)); // bit 27: immr=32-27=5
                }
                if (mask & 4) { // GE[3:0] (bits 19:16)
                    emit(e, a64_ubfm(0, REG_X15, rm, 16, 19));
                    emit(e, a64_bfm(0, REG_QGE, REG_X15, 16, 3));
                }
                ok = 1;
            }
        }
        // 7g. Halfword multiplies: SMLAxy, SMLAWy, SMULWy, SMLALxy, SMULxy (op1 == 0, (b24_20 & 0x19) == 0x10, bit7==1, bit4==0)
        else if (op1 == 0 && (b24_20 & 0x19u) == 0x10u && ((w >> 7) & 1) == 1 && ((w >> 4) & 1) == 0) {
            uint32_t op = (w >> 21) & 3u;
            int rd = (int)((w >> 16) & 0xF), ra = (int)((w >> 12) & 0xF), rm = (int)((w >> 8) & 0xF), rn = (int)(w & 0xF);
            int M = (int)((w >> 6) & 1), N = (int)((w >> 5) & 1);
            if (op == 0 || op == 3) { // SMLAxy (0) / SMULxy (3)
                emit(e, a64_sbfm(0, REG_X15, rn, N ? 16 : 0, N ? 31 : 15));
                emit(e, a64_sbfm(0, REG_X16, rm, M ? 16 : 0, M ? 31 : 15));
                emit(e, a64_madd(0, rd, REG_X15, REG_X16, (op == 0) ? ra : REG_ZR));
                ok = 1;
            } else if (op == 1) { // SMLAWy (N==0) / SMULWy (N==1)
                emit(e, a64_sbfm(1, REG_X16, rm, M ? 16 : 0, M ? 31 : 15)); // sign-ext 16->64
                emit(e, a64_sbfm(1, REG_X15, rn, 0, 31));                  // sign-ext 32->64
                emit(e, a64_madd(1, REG_X15, REG_X15, REG_X16, REG_ZR));
                emit(e, a64_sbfm(1, REG_X15, REG_X15, 16, 47));
                if (N == 0) emit(e, a64_add_reg(0, 0, rd, REG_X15, ra, 0, 0));
                else        emit(e, a64_mov_w(rd, REG_X15));
                ok = 1;
            } else if (op == 2) { // SMLALxy
                emit(e, a64_sbfm(0, REG_X15, rn, N ? 16 : 0, N ? 31 : 15));
                emit(e, a64_sbfm(0, REG_X16, rm, M ? 16 : 0, M ? 31 : 15));
                emit(e, a64_mov_w(REG_X17, ra));
                emit(e, a64_bfm(1, REG_X17, rd, 32, 31));
                emit(e, a64_smaddl(REG_X15, REG_X15, REG_X16, REG_X17));
                emit(e, a64_mov_w(ra, REG_X15));
                emit(e, a64_ubfm(1, rd, REG_X15, 32, 63));
                ok = 1;
            }
        }
        // 7h. Standard Data Processing (ALU: imm, reg, reg-shifted-reg)
        else {
            uint32_t alu = (w >> 21) & 0xFu;
            int S = (int)((w >> 20) & 1);
            int rn = (int)((w >> 16) & 0xF), rd = (int)((w >> 12) & 0xF);
            int is_cmp = (alu >= 8 && alu <= 11);
            int is_mov = (alu == 13 || alu == 15);
            int is_log = (alu == 0 || alu == 1 || alu == 8 || alu == 9 || alu == 12 || alu == 13 || alu == 14 || alu == 15);
            if (!is_cmp || S == 1) { // tst/teq/cmp/cmn with S==0 were misc ops handled above
                uint8_t lf = e->live_flags;
                if (is_cmp && lf == 0) {
                    // Dead CMP/CMN/TST/TEQ: no registers written, all flags dead.
                    if (has_cond) { e->len = cond_br; has_cond = 0; }
                    ok = 1;
                } else {
                    int eff_S = S && (lf != 0);
                    int want_c = (eff_S && is_log && ((lf & 3u) != 0));
                    int is_reg_sh = (op1 == 0 && ((w >> 4) & 1) == 1 && ((w >> 7) & 1) == 0);
                    int rn_reg = is_mov ? REG_ZR : read_reg(e, rn, REG_X15, is_reg_sh ? 12 : 8);
                    int dst = is_cmp ? REG_ZR : (rd == 15 ? REG_X17 : rd);
                    int fast_done = 0;

                    if (!want_c && op1 == 1) {
                        uint32_t rot = ((w >> 8) & 0xFu) * 2;
                        uint32_t imm8 = w & 0xFFu;
                        uint32_t imm = rot ? ((imm8 >> rot) | (imm8 << (32 - rot))) : imm8;
                        int immr = 0, imms = 0;
                        if (alu == 13) { // MOV[S] Rd, #imm
                            emit_mov_imm32(e, dst, imm);
                            if (eff_S) emit(e, a64_sub_imm(0, 1, REG_ZR, dst, 0, 0));
                            fast_done = 1;
                        } else if (alu == 15) { // MVN[S] Rd, #imm
                            emit_mov_imm32(e, dst, ~imm);
                            if (eff_S) emit(e, a64_sub_imm(0, 1, REG_ZR, dst, 0, 0));
                            fast_done = 1;
                        } else if ((alu == 2 || alu == 4 || alu == 10 || alu == 11) &&
                                   (imm < 0x1000u || ((imm & 0xFFFu) == 0 && (imm >> 12) < 0x1000u))) {
                            int sh12 = (imm >= 0x1000u) ? 1 : 0;
                            uint32_t imm12 = sh12 ? (imm >> 12) : imm;
                            if (alu == 2)       emit(e, a64_sub_imm(0, eff_S, dst, rn_reg, imm12, sh12));
                            else if (alu == 4)  emit(e, a64_add_imm(0, eff_S, dst, rn_reg, imm12, sh12));
                            else if (alu == 10) emit(e, a64_sub_imm(0, 1, REG_ZR, rn_reg, imm12, sh12));
                            else                emit(e, a64_add_imm(0, 1, REG_ZR, rn_reg, imm12, sh12));
                            fast_done = 1;
                        } else if ((alu == 0 || alu == 1 || alu == 8 || alu == 12 || alu == 14) &&
                                   a64_encode_log_imm32(alu == 14 ? ~imm : imm, &immr, &imms)) {
                            if (alu == 0 || alu == 14) emit(e, a64_log_imm32(eff_S ? 3u : 0u, dst, rn_reg, immr, imms));
                            else if (alu == 8)         emit(e, a64_log_imm32(3u, REG_ZR, rn_reg, immr, imms));
                            else if (alu == 12) {
                                emit(e, a64_log_imm32(1u, dst, rn_reg, immr, imms));
                                if (eff_S) emit(e, a64_sub_imm(0, 1, REG_ZR, dst, 0, 0));
                            } else { // EOR
                                emit(e, a64_log_imm32(2u, dst, rn_reg, immr, imms));
                                if (eff_S) emit(e, a64_sub_imm(0, 1, REG_ZR, dst, 0, 0));
                            }
                            fast_done = 1;
                        }
                    } else if (!want_c && op1 == 0 && !is_reg_sh) {
                        int rm = (int)(w & 0xF);
                        int sht = (int)((w >> 5) & 3);
                        int sh = (int)((w >> 7) & 0x1F);
                        if (rm < 15 && (sht == 0 || ((sht == 1 || sht == 2) && sh > 0))) {
                            switch (alu) {
                            case 0:  emit(e, a64_log_reg(0, eff_S ? 3u : 0u, 0, dst, rn_reg, rm, sht, sh)); fast_done = 1; break;
                            case 1:  emit(e, a64_log_reg(0, 2u, 0, dst, rn_reg, rm, sht, sh));
                                     if (eff_S) emit(e, a64_sub_imm(0, 1, REG_ZR, dst, 0, 0)); fast_done = 1; break;
                            case 2:  emit(e, a64_sub_reg(0, eff_S, dst, rn_reg, rm, sht, sh)); fast_done = 1; break;
                            case 3:  if (sh == 0) { emit(e, a64_sub_reg(0, eff_S, dst, rm, rn_reg, 0, 0)); fast_done = 1; } break;
                            case 4:  emit(e, a64_add_reg(0, eff_S, dst, rn_reg, rm, sht, sh)); fast_done = 1; break;
                            case 5:  if (sh == 0) { emit(e, a64_adc(0, eff_S, dst, rn_reg, rm)); fast_done = 1; } break;
                            case 6:  if (sh == 0) { emit(e, a64_sbc(0, eff_S, dst, rn_reg, rm)); fast_done = 1; } break;
                            case 7:  if (sh == 0) { emit(e, a64_sbc(0, eff_S, dst, rm, rn_reg)); fast_done = 1; } break;
                            case 8:  emit(e, a64_log_reg(0, 3u, 0, REG_ZR, rn_reg, rm, sht, sh)); fast_done = 1; break;
                            case 9:  emit(e, a64_log_reg(0, 2u, 0, REG_X16, rn_reg, rm, sht, sh));
                                     emit(e, a64_sub_imm(0, 1, REG_ZR, REG_X16, 0, 0)); fast_done = 1; break;
                            case 10: emit(e, a64_sub_reg(0, 1, REG_ZR, rn_reg, rm, sht, sh)); fast_done = 1; break;
                            case 11: emit(e, a64_add_reg(0, 1, REG_ZR, rn_reg, rm, sht, sh)); fast_done = 1; break;
                            case 12: emit(e, a64_log_reg(0, 1u, 0, dst, rn_reg, rm, sht, sh));
                                     if (eff_S) emit(e, a64_sub_imm(0, 1, REG_ZR, dst, 0, 0)); fast_done = 1; break;
                            case 13:
                                if (sh == 0) {
                                    if (eff_S) emit(e, a64_add_reg(0, 1, dst, REG_ZR, rm, 0, 0));
                                    else if (dst != rm) emit(e, a64_mov_w(dst, rm));
                                } else {
                                    if (sht == 0)      emit(e, a64_ubfm(0, dst, rm, 32 - sh, 31 - sh));
                                    else if (sht == 1) emit(e, a64_ubfm(0, dst, rm, sh, 31));
                                    else               emit(e, a64_sbfm(0, dst, rm, sh, 31));
                                    if (eff_S) emit(e, a64_sub_imm(0, 1, REG_ZR, dst, 0, 0));
                                }
                                fast_done = 1; break;
                            case 14: emit(e, a64_log_reg(0, eff_S ? 3u : 0u, 1, dst, rn_reg, rm, sht, sh)); fast_done = 1; break;
                            case 15: emit(e, a64_log_reg(0, 1u, 1, dst, REG_ZR, rm, sht, sh));
                                     if (eff_S) emit(e, a64_sub_imm(0, 1, REG_ZR, dst, 0, 0)); fast_done = 1; break;
                            }
                        }
                    }

                    if (!fast_done) {
                        if (want_c) emit(e, a64_mrs_nzcv(REG_X25));
                        int alu_reads_c = (alu == 5 || alu == 6 || alu == 7);
                        int op_preserve_nzcv = alu_reads_c || (!eff_S && lf != 0) || want_c;
                        // Compute operand2 into REG_X16 (and update x25[29] if want_c)
                        if (op1 == 1) {
                            uint32_t rot = ((w >> 8) & 0xFu) * 2;
                            uint32_t imm8 = w & 0xFFu;
                            uint32_t imm = rot ? ((imm8 >> rot) | (imm8 << (32 - rot))) : imm8;
                            emit_mov_imm32(e, REG_X16, imm);
                            if (want_c && rot != 0) {
                                uint32_t cbit = (imm >> 31) & 1u;
                                emit(e, a64_movz_w(REG_X15, (uint16_t)cbit, 0));
                                emit(e, a64_bfm(0, REG_X25, REG_X15, 3, 0));
                            }
                        } else {
                            int rm = (int)(w & 0xF);
                            int sht = (int)((w >> 5) & 3);
                            int sh = is_reg_sh ? (int)((w >> 8) & 0xF) : (int)((w >> 7) & 0x1F);
                            emit_shift_reg(e, rm, sht, is_reg_sh, sh, want_c, op_preserve_nzcv);
                        }
                        // Re-read rn_reg if rn==15 because emit_shift_reg may have clobbered REG_X15!
                        if (!is_mov && rn == 15) rn_reg = read_reg(e, rn, REG_X15, is_reg_sh ? 12 : 8);

                        switch (alu) {
                        case 0:  emit(e, a64_log_reg(0, eff_S ? 3u : 0u, 0, dst, rn_reg, REG_X16, 0, 0)); break; // AND
                        case 1:  emit(e, a64_log_reg(0, 2u, 0, dst, rn_reg, REG_X16, 0, 0));
                                 if (eff_S) emit(e, a64_sub_imm(0, 1, REG_ZR, dst, 0, 0)); break;                // EOR
                        case 2:  emit(e, a64_sub_reg(0, eff_S, dst, rn_reg, REG_X16, 0, 0)); break;              // SUB
                        case 3:  emit(e, a64_sub_reg(0, eff_S, dst, REG_X16, rn_reg, 0, 0)); break;              // RSB
                        case 4:  emit(e, a64_add_reg(0, eff_S, dst, rn_reg, REG_X16, 0, 0)); break;              // ADD
                        case 5:  emit(e, a64_adc(0, eff_S, dst, rn_reg, REG_X16)); break;                        // ADC
                        case 6:  emit(e, a64_sbc(0, eff_S, dst, rn_reg, REG_X16)); break;                        // SBC
                        case 7:  emit(e, a64_sbc(0, eff_S, dst, REG_X16, rn_reg)); break;                        // RSC
                        case 8:  emit(e, a64_log_reg(0, 3u, 0, REG_ZR, rn_reg, REG_X16, 0, 0)); break;           // TST
                        case 9:  emit(e, a64_log_reg(0, 2u, 0, REG_X16, rn_reg, REG_X16, 0, 0));
                                 emit(e, a64_sub_imm(0, 1, REG_ZR, REG_X16, 0, 0)); break;                       // TEQ
                        case 10: emit(e, a64_sub_reg(0, 1, REG_ZR, rn_reg, REG_X16, 0, 0)); break;               // CMP
                        case 11: emit(e, a64_add_reg(0, 1, REG_ZR, rn_reg, REG_X16, 0, 0)); break;               // CMN
                        case 12: emit(e, a64_log_reg(0, 1u, 0, dst, rn_reg, REG_X16, 0, 0));
                                 if (eff_S) emit(e, a64_sub_imm(0, 1, REG_ZR, dst, 0, 0)); break;                // ORR
                        case 13: emit(e, a64_mov_w(dst, REG_X16));
                                 if (eff_S) emit(e, a64_sub_imm(0, 1, REG_ZR, dst, 0, 0)); break;                // MOV
                        case 14: emit(e, a64_log_reg(0, eff_S ? 3u : 0u, 1, dst, rn_reg, REG_X16, 0, 0)); break; // BIC
                        case 15: emit(e, a64_mvn_w(dst, REG_X16));
                                 if (eff_S) emit(e, a64_sub_imm(0, 1, REG_ZR, dst, 0, 0)); break;                // MVN
                        }
                        if (want_c) emit_merge_nz_with_cv_in_x25(e);
                    }
                    if (!is_cmp && rd == 15) {
                        int is_mov_pc_lr = (alu == 13 && op1 == 0 && !is_reg_sh && ((w & 0xFFFu) == 14u));
                        if (is_mov_pc_lr) emit_ras_return(e, REG_X17);
                        else              emit_indirect_branch(e, REG_X17);
                    }
                    ok = 1;
                }
            }
        }
    }

    if (!ok) {
        if (has_cond) { e->len = cond_br; has_cond = 0; } // conditional fallback: wrap fallback in cond!
        if (cond != 0xEu) { cond_br = e->len; emit(e, 0); has_cond = 1; }
        emit_fallback(e, w);
    } else {
        e->n_lowered++;
    }

    if (has_cond) {
        int32_t skip = (int32_t)(e->len - cond_br);
        e->code[cond_br] = a64_bcond((int)(cond ^ 1), skip);
    }
}

// ---- Minimal LZ4 block decompressor (for reading raw Switch NSOs directly) ----
static int lz4_decompress(const uint8_t *src, size_t src_sz, uint8_t *dst, size_t dst_sz) {
    size_t si = 0, di = 0;
    while (si < src_sz) {
        uint8_t tok = src[si++];
        size_t lit = tok >> 4;
        if (lit == 15) {
            uint8_t b;
            do { if (si >= src_sz) return -1; b = src[si++]; lit += b; } while (b == 255);
        }
        if (si + lit > src_sz || di + lit > dst_sz) return -1;
        memcpy(dst + di, src + si, lit);
        si += lit; di += lit;
        if (si >= src_sz) break;
        if (si + 2 > src_sz) return -1;
        uint16_t off = (uint16_t)(src[si] | (src[si + 1] << 8));
        si += 2;
        if (off == 0 || off > di) return -1;
        size_t mlen = (tok & 0xFu) + 4;
        if ((tok & 0xFu) == 15) {
            uint8_t b;
            do { if (si >= src_sz) return -1; b = src[si++]; mlen += b; } while (b == 255);
        }
        if (di + mlen > dst_sz) return -1;
        for (size_t k = 0; k < mlen; k++) dst[di + k] = dst[di - off + k];
        di += mlen;
    }
    return di == dst_sz ? 0 : -1;
}

static uint32_t rd32(const uint8_t *p) { uint32_t v; memcpy(&v, p, 4); return v; }

static int write_all(const char *path, const void *buf, size_t len) {
    FILE *f = fopen(path, "wb");
    if (!f) { fprintf(stderr, "arm32_xlate: open %s: %s\n", path, strerror(errno)); return -1; }
    if (len && fwrite(buf, 1, len, f) != len) { fclose(f); return -1; }
    return fclose(f) == 0 ? 0 : -1;
}

// arm32_thumb.py sends sorted (PC, operation, operand, word) records. The same
// register file and instruction emitters serve both encodings. Direct branches
// are fixed up locally, indirect branches retain the guest Thumb bit.
typedef struct { uint32_t pc, offset; } thumb_entry;
static int thumb_compare(const void *a, const void *b) {
    uint32_t x = ((const thumb_entry *)a)->pc, y = ((const thumb_entry *)b)->pc;
    return (x > y) - (x < y);
}

static int read_thumb_recs(uint32_t text_size, thumb_rec_t **out_recs, size_t *out_n) {
    thumb_rec_t *recs = NULL;
    size_t n = 0, cap = 0;
    uint32_t rec[4];
    while (fread(rec, sizeof rec, 1, stdin) == 1) {
        uint32_t pc = rec[0];
        if ((pc & 1u) || pc >= text_size || (n && pc < recs[n - 1].pc)) { free(recs); return -1; }
        if (n == cap) {
            cap = cap ? cap * 2 : 256;
            recs = realloc(recs, cap * sizeof(thumb_rec_t));
            if (!recs) return -1;
        }
        recs[n++] = (thumb_rec_t){ rec[0], rec[1], rec[2], rec[3] };
    }
    if (ferror(stdin)) { free(recs); return -1; }
    *out_recs = recs;
    *out_n = n;
    return 0;
}

static int translate_thumb(emit_t *e, const thumb_rec_t *trecs, size_t ntrecs, thumb_entry **index, size_t *count) {
    size_t cap = 0;
    size_t pending_vcmp_skip = 0;
    for (size_t i = 0; i < ntrecs; i++) {
        uint32_t pc = trecs[i].pc, kind = trecs[i].kind, arg = trecs[i].arg, w = trecs[i].w;
        if (!*count || (*index)[*count - 1].pc != (pc | 1u)) {
            if (*count == cap) {
                cap = cap ? cap * 2 : 256;
                *index = realloc(*index, cap * sizeof(thumb_entry));
                if (!*index) return -1;
            }
            (*index)[(*count)++] = (thumb_entry){ pc | 1u, (uint32_t)e->len * 4 };
        }
        if (!kind) {
            // ARM reads PC+8, Thumb PC+4 (aligned down for literals).
            e->cur_off = (arg ? pc & ~3u : pc) - 4;
            e->live_flags = thumb_live_flags(trecs, ntrecs, i);
            e->fuse_vcmp_vmrs = (is_uncond_vcmp(w) && i + 1 < ntrecs &&
                                 trecs[i + 1].kind == 0 && trecs[i + 1].w == 0xEEF1FA10u &&
                                 trecs[i + 1].pc == pc + 4u);
            e->vcmp_skip_idx = 0;
            uint32_t before = e->n_fallback;
            translate_insn(e, w);
            if (before != e->n_fallback) fprintf(stderr, "Thumb fallback at %#x: %#x\n", pc, w);
            if (pending_vcmp_skip) {
                e->code[pending_vcmp_skip] = a64_b((int32_t)(e->len - pending_vcmp_skip));
                pending_vcmp_skip = 0;
            }
            if (e->vcmp_skip_idx) pending_vcmp_skip = e->vcmp_skip_idx;
        } else {
            if (pending_vcmp_skip) {
                e->code[pending_vcmp_skip] = a64_b((int32_t)(e->len - pending_vcmp_skip));
                pending_vcmp_skip = 0;
            }
            if (kind == 3) { // BLX register
                emit(e, a64_mov_w(REG_X17, w));
                emit_load_guest_pc(e, 14, (pc + arg) | 1u, REG_X15);
                size_t adr_idx = emit_ras_push_begin(e);
                emit(e, a64_blr(REG_DISP));
                emit_ras_push_end(e, adr_idx);
            } else if (kind == 5) { // TBB/TBH
                int half = w >> 4;
                emit_load_guest_pc(e, REG_X17, pc + 4, REG_X16);
                emit(e, a64_add_reg(0, 0, REG_X15, arg == 15 ? REG_X17 : arg, w & 15, 0, half));
                emit(e, a64_ldr_uxtw(half, REG_X15, REG_BASE, REG_X15));
                emit(e, a64_add_reg(0, 0, REG_X17, REG_X17, REG_X15, 0, 1));
                emit(e, a64_add_imm(0, 0, REG_X17, REG_X17, 1, 0));
                emit(e, a64_br(REG_DISP));
            } else if (kind == 6) { // ORN
                emit(e, 0x2A200000u | ((w >> 4) << 16) | ((w & 15) << 5) | arg);
            } else if (kind == 2) { // BL / BLX immediate
                if (w >= e->text_size) return -1;
                emit_load_guest_pc(e, 14, (pc + arg) | 1u, REG_X15);
                size_t adr_idx = emit_ras_push_begin(e);
                add_fixup_ex(e, (uint32_t)e->len, w, 1);
                emit(e, a64_bl(0));
                emit_ras_push_end(e, adr_idx);
            } else {
                if (w >= e->text_size) return -1;
                if (kind == 1 && arg != 14) emit(e, a64_bcond(arg ^ 1, 2));
                if (kind == 4) emit(e, arg & 16 ? a64_cbz(0, arg & 15, 2) : a64_cbnz(0, arg & 15, 2));
                add_fixup(e, (uint32_t)e->len, w);
                emit(e, a64_b(0));
            }
        }
    }
    return 0;
}

// Level-5 ARM32: the renderer caches an interval, stores interval / 60 seconds
// (one tick for zero), then passes the same r1 to the device's interval setter.
// Match the whole calculation and call, allowing the source and cache registers
// and the PC-relative device pointer to move. Ambiguous matches stay stock.
static uint32_t level5_interval(const uint8_t *text, uint32_t size) {
    uint32_t site = 0;
    for (uint32_t i = 0; i + 23 <= size / 4; i++) {
        const uint8_t *p = text + i * 4;
        if (rd32(p) != 0xe3a00f52) continue; // mov r0, #0x148
        uint32_t w[23];
        memcpy(w, p, sizeof w);
        uint32_t src = (w[2] >> 16) & 15, cache = (w[4] >> 16) & 15;
        // Both pointers survive the r0, r1 and r6 loads and must be distinct.
        if (src == cache || src < 2 || cache < 2 || src == 6 || cache == 6 || src >= 13 || cache >= 13) continue;
        // ldrh r1,[src,r0], adjacent flag, compare with cache+16 and skip if unchanged.
        if ((w[1] & 0xfff0ffff) != (0xe5900004 | (cache << 12)) ||
            w[2] != (0xe19010b0 | (src << 16)) || w[3] != (0xe5d0614a | (src << 16)) ||
            w[4] != (0xe5900010 | (cache << 16)) || w[5] != 0xe1500001 || w[6] != 0x0a00000f) continue;
        // Store r1, convert to float, multiply by the literal in w[22], select and store seconds.
        if (w[7] != 0xee001a10 || w[8] != (0xe5801010 | (cache << 16)) ||
            w[9] != 0xed9f1a0b || w[10] != 0xe3510000 || w[11] != 0xeeb80a40 ||
            w[12] != 0xee200a01 || w[13] != 0xfe010a00 || w[14] != (0xed800a08 | (cache << 16)) ||
            w[22] != 0x3c888889) continue;
        // PC-relative device lookup, virtual call through slot 5, branch over the literal.
        if ((w[15] & 0xfffff000) != 0xe59f0000 || w[16] != 0xe79f0000 ||
            w[17] != 0xe5900020 || w[18] != 0xe5902000 || w[19] != 0xe5922014 ||
            w[20] != 0xe12fff32 || w[21] != 0xea000000) continue;
        if (site) return 0;
        site = i * 4 + 8;
    }
    return site;
}

static int translate_text(int thumb, const uint8_t *text, uint32_t text_size, const char *tr_path, const char *idx_path,
                          uint32_t interval_site, uint32_t timing_page,
                          uint32_t *out_tr_size, uint32_t *out_lowered, uint32_t *out_fb) {
    uint32_t nwords = text_size / 4;
    uint32_t *tr_off = malloc((size_t)(nwords + 4) * sizeof(uint32_t));
    if (!tr_off) return -1;

    thumb_rec_t *trecs = NULL;
    size_t ntrecs = 0;
    if (thumb && read_thumb_recs(text_size, &trecs, &ntrecs)) { free(tr_off); return -1; }

    emit_t e;
    memset(&e, 0, sizeof e);
    e.text_size = text_size;
    e.live_flags = 0xFu;
    e.trecs = trecs;
    e.ntrecs = ntrecs;

    // Pass 1: translate every 4-byte word in .text
    size_t pending_vcmp_skip = 0;
    for (uint32_t i = 0; i < nwords; i++) {
        e.cur_off = i * 4;
        tr_off[i] = (uint32_t)(e.len * 4);
        uint32_t w = rd32(text + i * 4);
        e.live_flags = arm_live_flags(text, nwords, i);
        e.fuse_vcmp_vmrs = (is_uncond_vcmp(w) && i + 1 < nwords && rd32(text + (i + 1) * 4) == 0xEEF1FA10u &&
                            !(interval_site && (e.cur_off == interval_site || e.cur_off + 4 == interval_site)));
        e.vcmp_skip_idx = 0;
        translate_insn(&e, w);
        if (pending_vcmp_skip) {
            e.code[pending_vcmp_skip] = a64_b((int32_t)(e.len - pending_vcmp_skip));
            pending_vcmp_skip = 0;
        }
        if (e.vcmp_skip_idx) pending_vcmp_skip = e.vcmp_skip_idx;
        if (interval_site && e.cur_off == interval_site) {
            // Only promote two-refresh frames. Preserve zero, other rates and NZCV.
            emit_load_guest_pc(&e, REG_X15, timing_page, REG_X16);
            emit(&e, a64_ldr_uxtw(0, REG_X15, REG_BASE, REG_X15));
            emit(&e, a64_cbz(0, REG_X15, 4));
            emit(&e, a64_sub_imm(0, 0, REG_X16, 1, 2, 0));
            emit(&e, a64_cbnz(0, REG_X16, 2));
            emit(&e, a64_movz_w(1, 1, 0));
        }
    }

    thumb_entry *index = NULL;
    size_t count = 0;
    if (thumb && translate_thumb(&e, trecs, ntrecs, &index, &count)) { free(trecs); free(tr_off); free(e.code); free(e.fix); return -1; }
    free(trecs);

    // Pass 2: patch intra-module direct B / BL placeholders
    for (size_t k = 0; k < e.nfix; k++) {
        uint32_t src_idx = e.fix[k].tr_idx;
        uint32_t dst = e.fix[k].guest_target, dst_byte;
        if (dst & 1) {
            thumb_entry key = {dst, 0};
            thumb_entry *entry = bsearch(&key, index, count, sizeof *index, thumb_compare);
            if (!entry) { fprintf(stderr, "missing Thumb destination %#x\n", dst); return -1; }
            dst_byte = entry->offset;
        } else dst_byte = tr_off[dst >> 2];
        int64_t delta_insns = ((int64_t)dst_byte / 4) - (int64_t)src_idx;
        if (delta_insns < -(1 << 25) || delta_insns >= (1 << 25)) {
            fprintf(stderr, "arm32_xlate: direct branch delta %lld out of range\n", (long long)delta_insns);
            return -1;
        }
        e.code[src_idx] = e.fix[k].is_bl ? a64_bl((int32_t)delta_insns) : a64_b((int32_t)delta_insns);
    }

    // Pad translated code to 16 KiB boundary
    size_t code_bytes = e.len * 4;
    size_t padded = (code_bytes + 0x3FFFu) & ~0x3FFFull;
    while (e.len * 4 < padded) emit(&e, a64_nop());

    if (write_all(tr_path, e.code, padded)) return -1;

    // Write .tr.idx: 16-byte header { magic, version, text_size, tr_code_size } + tr_off[nwords]
    uint32_t hdr[4] = { ARM32_TR_MAGIC, ARM32_TR_VERSION, text_size, (uint32_t)padded };
    FILE *fi = fopen(idx_path, "wb");
    if (!fi) return -1;
    fwrite(hdr, sizeof(uint32_t), 4, fi);
    fwrite(tr_off, sizeof(uint32_t), nwords, fi);
    if (count) fwrite(index, sizeof *index, count, fi);
    free(index);
    fclose(fi);

    if (out_tr_size) *out_tr_size = (uint32_t)padded;
    if (out_lowered) *out_lowered = e.n_lowered;
    if (out_fb) *out_fb = e.n_fallback;
    free(tr_off); free(e.code); free(e.fix);
    return 0;
}

int main(int argc, char **argv) {
    int thumb = argc > 1 && !strcmp(argv[argc - 1], "--thumb");
    if (thumb) argc--;
    if (argc == 5 && !strcmp(argv[1], "--raw")) {
        FILE *f = fopen(argv[2], "rb");
        if (!f) { perror(argv[2]); return 1; }
        fseek(f, 0, SEEK_END); long sz = ftell(f); fseek(f, 0, SEEK_SET);
        uint8_t *buf = malloc((size_t)sz);
        if (fread(buf, 1, (size_t)sz, f) != (size_t)sz) { fclose(f); return 1; }
        fclose(f);
        uint32_t tr_sz = 0, nl = 0, nfb = 0;
        if (translate_text(thumb, buf, (uint32_t)sz, argv[3], argv[4], 0, 0, &tr_sz, &nl, &nfb)) return 1;
        fprintf(stderr, "arm32_xlate --raw: %ld bytes -> %u bytes AArch64 (%u lowered, %u fallback)\n", sz, tr_sz, nl, nfb);
        free(buf);
        return 0;
    }
    if (argc != 3) {
        fprintf(stderr, "usage: arm32_xlate <in.nso> <out_prefix>\n       arm32_xlate --raw <in.text.bin> <out.tr.bin> <out.tr.idx>\n");
        return 1;
    }
    FILE *f = fopen(argv[1], "rb");
    if (!f) { perror(argv[1]); return 1; }
    fseek(f, 0, SEEK_END); long fsz = ftell(f); fseek(f, 0, SEEK_SET);
    uint8_t *nso = malloc((size_t)fsz);
    if (!nso || fread(nso, 1, (size_t)fsz, f) != (size_t)fsz) { fprintf(stderr, "read failed\n"); return 1; }
    fclose(f);
    if (fsz < 0x100 || memcmp(nso, "NSO0", 4) != 0) { fprintf(stderr, "%s: not an NSO0\n", argv[1]); return 1; }

    uint32_t flags = rd32(nso + 0x0C);
    uint32_t fo[3], mo[3], sz[3], csz[3];
    for (int i = 0; i < 3; i++) {
        fo[i] = rd32(nso + 0x10 + i * 0x10);
        mo[i] = rd32(nso + 0x14 + i * 0x10);
        sz[i] = rd32(nso + 0x18 + i * 0x10);
        csz[i] = rd32(nso + 0x60 + i * 4);
    }
    uint32_t bss_sz = rd32(nso + 0x3C);
    uint32_t file_end = 0;
    for (int i = 0; i < 3; i++) if (mo[i] + sz[i] > file_end) file_end = mo[i] + sz[i];
    uint32_t image_size = (file_end + bss_sz + 0x3FFFu) & ~0x3FFFu;
    uint8_t *img = calloc(1, file_end);
    if (!img) return 1;

    for (int i = 0; i < 3; i++) {
        if (!sz[i]) continue;
        if (flags & (1u << i)) {
            if (lz4_decompress(nso + fo[i], csz[i], img + mo[i], sz[i])) {
                fprintf(stderr, "%s: LZ4 decompress failed for segment %d\n", argv[1], i);
                return 1;
            }
        } else {
            memcpy(img + mo[i], nso + fo[i], sz[i]);
        }
    }

    char bid[33];
    for (int i = 0; i < 16; i++)
        snprintf(bid + i * 2, sizeof(bid) - (size_t)(i * 2), "%02x", nso[0x40 + i]);
    bid[32] = 0;

    char p_bin[1024], p_tr[1024], p_idx[1024], p_fix[1024];
    snprintf(p_bin, sizeof p_bin, "%s.bin", argv[2]);
    snprintf(p_tr,  sizeof p_tr,  "%s.tr.bin", argv[2]);
    snprintf(p_idx, sizeof p_idx, "%s.tr.idx", argv[2]);
    snprintf(p_fix, sizeof p_fix, "%s.fixups.tsv", argv[2]);

    if (write_all(p_bin, img, file_end)) return 1;
    uint32_t tr_sz = 0, nl = 0, nfb = 0;
    uint32_t site = level5_interval(img + mo[0], sz[0]);
    if (site && image_size > UINT32_MAX - 0x4000) return 1;
    if (translate_text(thumb, img + mo[0], sz[0], p_tr, p_idx, site, image_size, &tr_sz, &nl, &nfb)) return 1;

    FILE *ff = fopen(p_fix, "w");
    if (!ff) return 1;
    fprintf(ff, "# ARCH\t32\n");
    fprintf(ff, "# BUILD_ID\t%s\n", bid);
    fprintf(ff, "# TEXT_END\t%x\n", mo[0] + sz[0]);
    fprintf(ff, "# RO_OFF\t%x\n", mo[1]);
    fprintf(ff, "# DATA_OFF\t%x\n", mo[2]);
    fprintf(ff, "# FILE_IMAGE_LEN\t%x\n", file_end);
    if (site) {
        fprintf(stderr, "arm32_xlate: Level-5 frame step and present interval at +%#x\n", site);
        fprintf(ff, "# FPS_CUT_MODE\t%x\n", image_size);
        image_size += 0x4000;
    }
    fprintf(ff, "# IMAGE_SIZE\t%x\n", image_size);
    fprintf(ff, "# TR_CODE_SIZE\t%x\n", tr_sz);
    fprintf(ff, "# FALLBACK_COUNT\t%x\n", nfb);
    fclose(ff);

    fprintf(stderr, "arm32_xlate: %s (text=%#x -> tr=%#x, image=%#x, lowered=%u, fallback=%u [%.2f%%])\n",
            argv[1], sz[0], tr_sz, image_size, nl, nfb, (nl + nfb) ? 100.0 * nl / (nl + nfb) : 100.0);
    free(img); free(nso);
    return 0;
}
