// Assembly entry, fast indirect-branch dispatcher, and SVC/HLE/fallback trampolines for AOT-translated AArch32 code.
// Register convention during translated execution:
//   w0..w12  = guest r0..r12          w13 = guest sp        w14 = guest lr
//   x15..x17 = scratch                x18 = Apple reserved  x19 = arm32_ctx_t *
//   x20      = g_arm32_mod_dir        w21 = CPSR Q/GE       x25..x26 = scratch
//   x27      = _arm32_dispatch_indirect                     x28 = g_guest32_base (4 GiB window)
//   v0..v15  = guest q0..q15          v16..v31 = scratch    NZCV = guest CPSR N,Z,C,V
#define __ASSEMBLER__ 1
#include "arm32.h"

.macro SAVE_GUEST
    stp w0,  w1,  [x19, #(ARM32_CTX_R_OFF + 0)]
    stp w2,  w3,  [x19, #(ARM32_CTX_R_OFF + 8)]
    stp w4,  w5,  [x19, #(ARM32_CTX_R_OFF + 16)]
    stp w6,  w7,  [x19, #(ARM32_CTX_R_OFF + 24)]
    stp w8,  w9,  [x19, #(ARM32_CTX_R_OFF + 32)]
    stp w10, w11, [x19, #(ARM32_CTX_R_OFF + 40)]
    stp w12, w13, [x19, #(ARM32_CTX_R_OFF + 48)]
    str w14,      [x19, #(ARM32_CTX_R_OFF + 56)]
    str w21,      [x19, #ARM32_CTX_QGE_OFF]
    stp q0,  q1,  [x19, #(ARM32_CTX_V_OFF + 0)]
    stp q2,  q3,  [x19, #(ARM32_CTX_V_OFF + 32)]
    stp q4,  q5,  [x19, #(ARM32_CTX_V_OFF + 64)]
    stp q6,  q7,  [x19, #(ARM32_CTX_V_OFF + 96)]
    stp q8,  q9,  [x19, #(ARM32_CTX_V_OFF + 128)]
    stp q10, q11, [x19, #(ARM32_CTX_V_OFF + 160)]
    stp q12, q13, [x19, #(ARM32_CTX_V_OFF + 192)]
    stp q14, q15, [x19, #(ARM32_CTX_V_OFF + 224)]
.endm

.macro LOAD_GUEST
    ldp q0,  q1,  [x19, #(ARM32_CTX_V_OFF + 0)]
    ldp q2,  q3,  [x19, #(ARM32_CTX_V_OFF + 32)]
    ldp q4,  q5,  [x19, #(ARM32_CTX_V_OFF + 64)]
    ldp q6,  q7,  [x19, #(ARM32_CTX_V_OFF + 96)]
    ldp q8,  q9,  [x19, #(ARM32_CTX_V_OFF + 128)]
    ldp q10, q11, [x19, #(ARM32_CTX_V_OFF + 160)]
    ldp q12, q13, [x19, #(ARM32_CTX_V_OFF + 192)]
    ldp q14, q15, [x19, #(ARM32_CTX_V_OFF + 224)]
    ldr w21,      [x19, #ARM32_CTX_QGE_OFF]
    ldr w15,      [x19, #ARM32_CTX_NZCV_OFF]
    msr nzcv, x15
    ldp w0,  w1,  [x19, #(ARM32_CTX_R_OFF + 0)]
    ldp w2,  w3,  [x19, #(ARM32_CTX_R_OFF + 8)]
    ldp w4,  w5,  [x19, #(ARM32_CTX_R_OFF + 16)]
    ldp w6,  w7,  [x19, #(ARM32_CTX_R_OFF + 24)]
    ldp w8,  w9,  [x19, #(ARM32_CTX_R_OFF + 32)]
    ldp w10, w11, [x19, #(ARM32_CTX_R_OFF + 40)]
    ldp w12, w13, [x19, #(ARM32_CTX_R_OFF + 48)]
    ldr w14,      [x19, #(ARM32_CTX_R_OFF + 56)]
.endm

    .text
    .p2align 4
    .globl _arm32_enter
// void arm32_enter(arm32_ctx_t *ctx, uint32_t entry_pc)
_arm32_enter:
    stp x29, x30, [sp, #-176]!
    mov x29, sp
    stp x19, x20, [sp, #16]
    stp x21, x22, [sp, #32]
    stp x23, x24, [sp, #48]
    stp x25, x26, [sp, #64]
    stp x27, x28, [sp, #80]
    stp d8,  d9,  [sp, #96]
    stp d10, d11, [sp, #112]
    stp d12, d13, [sp, #128]
    stp d14, d15, [sp, #144]

    mov x19, x0
    mov w17, w1
    // Chain host_sp_save so nested arm32_call() inside HLE restores the outer frame cleanly
    ldr x15, [x19, #ARM32_CTX_HOST_SP_OFF]
    str x15, [sp, #160]
    mov x15, sp
    str x15, [x19, #ARM32_CTX_HOST_SP_OFF]

    ldr x20, [x19, #ARM32_CTX_MOD_DIR_OFF]
    ldr x28, [x19, #ARM32_CTX_GBASE_OFF]
    adrp x27, _arm32_dispatch_indirect@PAGE
    add x27, x27, _arm32_dispatch_indirect@PAGEOFF

    LOAD_GUEST
    b _arm32_dispatch_indirect

    .p2align 4
    .globl _arm32_dispatch_indirect
// Input: w17 = target 32-bit guest PC. Preserves NZCV across normal indirect jumps.
_arm32_dispatch_indirect:
    mrs x25, nzcv
    mov w15, #0xFFFC
    movk w15, #0x08FF, lsl #16         // ARM32_RETURN_SENTINEL = 0x08FFFFFC
    cmp w17, w15
    b.eq .Lreturn_to_host

    lsr w15, w17, #20
    cmp w15, #0x080                    // [0x08000000, 0x08100000) = HLE32 trampoline range
    b.eq _arm32_hle_trampoline

    tst w17, #3                        // ARM32 requires 4-byte aligned target (bit 0 = Thumb)
    b.ne .Lresolve_slow

    lsr w15, w17, #16
    ldr x15, [x20, w15, uxtw #3]       // arm32_mod_desc_t *
    cbz x15, .Lresolve_slow
    ldp w16, w26, [x15, #0]            // guest_base, text_size
    sub w16, w17, w16                  // text_off
    cmp w16, w26
    b.hs .Lresolve_slow
    ldp x26, x15, [x15, #8]            // tr_base, tr_off
    ldr w16, [x15, w16, uxtw]          // tr_off[text_off >> 2] (byte index == text_off)
    add x16, x26, w16, uxtw            // translated AArch64 address
    msr nzcv, x25
    br x16

.Lreturn_to_host:
    SAVE_GUEST
    str w25, [x19, #ARM32_CTX_NZCV_OFF]
    str w17, [x19, #(ARM32_CTX_R_OFF + 60)]
    ldr x15, [x19, #ARM32_CTX_HOST_SP_OFF]
    mov sp, x15
    ldr x15, [sp, #160]
    str x15, [x19, #ARM32_CTX_HOST_SP_OFF]
    ldp d14, d15, [sp, #144]
    ldp d12, d13, [sp, #128]
    ldp d10, d11, [sp, #112]
    ldp d8,  d9,  [sp, #96]
    ldp x27, x28, [sp, #80]
    ldp x25, x26, [sp, #64]
    ldp x23, x24, [sp, #48]
    ldp x21, x22, [sp, #32]
    ldp x19, x20, [sp, #16]
    ldp x29, x30, [sp], #176
    ret

.Lresolve_slow:
    SAVE_GUEST
    str w25, [x19, #ARM32_CTX_NZCV_OFF]
    str w17, [x19, #(ARM32_CTX_R_OFF + 60)]
    mov x0, x19
    bl _arm32_resolve_slow             // odd PC: Thumb entry or return
    mov x17, x0
    LOAD_GUEST
    br x17

    .p2align 4
    .globl _arm32_hle_trampoline
// Entered from _arm32_dispatch_indirect with w17 in [ARM32_HLE_BASE, ARM32_HLE_END), x25 = nzcv
_arm32_hle_trampoline:
    SAVE_GUEST
    str w25, [x19, #ARM32_CTX_NZCV_OFF]
    str w17, [x19, #(ARM32_CTX_R_OFF + 60)]
    and w0, w17, #0xFFFFF
    lsr w0, w0, #2                     // slot index
    mov x1, x19
    bl _arm32_hle_dispatch
    LOAD_GUEST
    mov w17, w14                       // return to guest LR
    b _arm32_dispatch_indirect

    .p2align 4
    .globl _arm32_svc_trampoline
// Called via blr from translated SVC #imm: w17 = imm, w15 = guest_pc
_arm32_svc_trampoline:
    stp x29, x30, [sp, #-16]!
    mov x29, sp
    mrs x25, nzcv
    SAVE_GUEST
    str w25, [x19, #ARM32_CTX_NZCV_OFF]
    str w15, [x19, #(ARM32_CTX_R_OFF + 60)]
    mov w0, w17
    mov x1, x19
    bl _arm32_svc_dispatch
    LOAD_GUEST
    ldp x29, x30, [sp], #16
    ret

    .p2align 4
    .globl _arm32_fallback_trampoline
// Called via blr from translated code: w15 = guest_pc, w17 = raw ARM32 word
_arm32_fallback_trampoline:
    stp x29, x30, [sp, #-16]!
    mov x29, sp
    mrs x25, nzcv
    SAVE_GUEST
    str w25, [x19, #ARM32_CTX_NZCV_OFF]
    str w15, [x19, #(ARM32_CTX_R_OFF + 60)]
    mov w0, w15
    mov w1, w17
    mov x2, x19
    bl _arm32_fallback_insn
    mov w26, w0                        // 0 = continue to next insn, non-zero = branch target PC
    LOAD_GUEST
    ldp x29, x30, [sp], #16
    cbz w26, 1f
    mov w17, w26
    b _arm32_dispatch_indirect
1:  ret

    .p2align 4
    .globl _arm32_cntpct_trampoline
// Called via blr from MRRC p15, {0,1}, Rt, Rt2, c14: returns low 32 bits in w15, high 32 bits in w16
_arm32_cntpct_trampoline:
    stp x29, x30, [sp, #-16]!
    mov x29, sp
    mrs x25, nzcv
    SAVE_GUEST
    str w25, [x19, #ARM32_CTX_NZCV_OFF]
    bl _arm32_read_cntpct
    mov x26, x0
    LOAD_GUEST
    mov w15, w26
    lsr x16, x26, #32
    ldp x29, x30, [sp], #16
    ret
