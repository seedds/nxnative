// Native hardware execution tests for AOT ARM32 -> AArch64 translation (arm32_xlate + arm32_entry.S).
// Runs real translated AArch64 code on Apple Silicon and checks registers, flags, memory, VFP, NEON, branches, SVC, HLE.
#include <assert.h>
#include <mach/mach_time.h>
#include <math.h>
#include <spawn.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/wait.h>
#include <unistd.h>
#include <libkern/OSCacheControl.h>
#define DM_ARM32_IMPL
#include "../arm32.h"

extern char **environ;
static int mixed;
static const char *g_xlate_path = "/tmp/arm32_xlate";

int g_is_arm32 = 1;
uint8_t *g_guest32_base;
arm32_mod_desc_t *g_arm32_mod_dir[65536];

static uint32_t g_last_svc = 0xFFFFFFFFu;
static uint32_t g_last_hle = 0xFFFFFFFFu;
static uint32_t g_last_fb_word = 0;
static uint64_t g_fake_ticks = 0x123456789ABCDEF0ULL;
static uint64_t g_resolve_slow_count = 0;

// Test host functions for pre-compiled HLE fast-int dispatch tests
static uint64_t hle_fn0_ret_i(void) { return 0xCAFEBABEu; }
static void     hle_fn1_void_p(uint32_t *p) { if (p) *p += 11u; }
static uint64_t hle_fn2_sext_i(int64_t a, uint64_t b) { return (uint64_t)(a + (int64_t)b); }
static void    *hle_fn3_ret_p(uint32_t *base, uint64_t idx, int64_t delta) {
    return base ? (void *)(base + (intptr_t)idx + delta) : NULL;
}
static uint64_t hle_fn4_ret_l(uint64_t a, int64_t b, uint32_t *p, uint64_t c) {
    uint64_t pv = p ? *p : 0;
    return (((uint64_t)(uint32_t)(a + (uint64_t)b)) << 32) | (pv + c);
}

static struct { void *fn; arm32_hle_desc_t desc; int ready; } g_test_hle_slots[16];

static void register_test_hle(uint32_t slot, void *fn, const char *sig) {
    assert(slot >= 4 && slot < 16);
    assert(arm32_hle_compile_sig(sig, &g_test_hle_slots[slot].desc));
    g_test_hle_slots[slot].fn = fn;
    g_test_hle_slots[slot].ready = 1;
}

void *arm32_resolve_slow(arm32_ctx_t *ctx) {
    g_resolve_slow_count++;
    uint32_t pc = ctx->r[15];
    void *target = arm32_thumb_target(g_arm32_mod_dir[pc >> 16], pc);
    if (target) return target;
    fprintf(stderr, "FAIL: arm32_bad_target pc=%#x lr=%#x\n", ctx->r[15], ctx->r[14]);
    abort();
}
void arm32_hle_dispatch(uint32_t slot, arm32_ctx_t *ctx) {
    g_last_hle = slot;
    if (slot == 1) {
        // Test HLE: return r0 + r1 * 10
        ctx->r[0] = ctx->r[0] + ctx->r[1] * 10;
    } else if (slot == 2) {
        // Test nested callback: call guest function at r0 with arg r1!
        uint32_t cb = ctx->r[0], arg = ctx->r[1];
        uint32_t saved_lr = ctx->r[14];
        ctx->r[0] = arg;
        ctx->r[14] = ARM32_RETURN_SENTINEL;
        arm32_enter(ctx, cb);
        ctx->r[14] = saved_lr;
    } else if (slot < 16 && g_test_hle_slots[slot].ready) {
        assert(g_test_hle_slots[slot].desc.flags & ARM32_HLE_F_FAST_INT);
        arm32_hle_dispatch_fast_int(ctx, g_test_hle_slots[slot].fn, &g_test_hle_slots[slot].desc);
    }
}
void arm32_svc_dispatch(uint32_t imm, arm32_ctx_t *ctx) {
    g_last_svc = imm;
    ctx->r[0] = 0;
    ctx->r[1] = imm + 0x100;
}
uint32_t arm32_fallback_insn(uint32_t pc, uint32_t raw_word, arm32_ctx_t *ctx) {
    (void)pc; (void)ctx;
    g_last_fb_word = raw_word;
    return 0;
}
uint64_t arm32_read_cntpct(void) { return g_fake_ticks; }

static double now_ms(void) {
    static mach_timebase_info_data_t tb;
    if (!tb.denom) mach_timebase_info(&tb);
    return (double)mach_absolute_time() * (double)tb.numer / (double)tb.denom / 1e6;
}

static double run_arm32_prog_ex(const uint32_t *insns, size_t ninsns,
                                const uint32_t (*thumb_recs)[4], size_t nthumb,
                                int build_thumb_dense, arm32_ctx_t *ctx, uint32_t guest_base) {
    char p_in[128], p_tr[128], p_idx[128];
    unsigned pid = (unsigned)getpid();
    snprintf(p_in, sizeof p_in, "/tmp/t_arm32_%u.in", pid);
    snprintf(p_tr, sizeof p_tr, "/tmp/t_arm32_%u.tr", pid);
    snprintf(p_idx, sizeof p_idx, "/tmp/t_arm32_%u.idx", pid);

    memcpy(g_guest32_base + guest_base, insns, ninsns * 4);
    FILE *f = fopen(p_in, "wb");
    assert(f);
    fwrite(insns, 4, ninsns, f);
    fclose(f);

    char *argv[] = { (char *)g_xlate_path, "--raw", p_in, p_tr, p_idx, nthumb ? "--thumb" : NULL, NULL };
    pid_t child = 0;
    posix_spawn_file_actions_t actions;
    posix_spawn_file_actions_init(&actions);
    int fd[2];
    if (nthumb) {
        assert(pipe(fd) == 0);
        assert(write(fd[1], thumb_recs, nthumb * 16) == (ssize_t)(nthumb * 16));
        close(fd[1]);
        posix_spawn_file_actions_adddup2(&actions, fd[0], STDIN_FILENO);
    }
    int sp_rc = posix_spawn(&child, g_xlate_path, &actions, NULL, argv, environ);
    posix_spawn_file_actions_destroy(&actions);
    if (nthumb) close(fd[0]);
    assert(sp_rc == 0);
    int status = 0;
    assert(waitpid(child, &status, 0) == child);
    assert(WIFEXITED(status) && WEXITSTATUS(status) == 0);

    FILE *ft = fopen(p_tr, "rb");
    assert(ft);
    fseek(ft, 0, SEEK_END); size_t tr_sz = (size_t)ftell(ft); fseek(ft, 0, SEEK_SET);
    uint8_t *map = mmap(NULL, tr_sz + 0x4000, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
    assert(map != MAP_FAILED);
    *(uint32_t *)map = guest_base; // meta_page at tr_base - 0x4000!
    uint8_t *tr_base = map + 0x4000;
    assert(fread(tr_base, 1, tr_sz, ft) == tr_sz);
    fclose(ft);
    assert(mprotect(tr_base, tr_sz, PROT_READ | PROT_EXEC) == 0);
    sys_icache_invalidate(tr_base, tr_sz);

    FILE *fi = fopen(p_idx, "rb");
    assert(fi);
    uint32_t hdr[4];
    assert(fread(hdr, 4, 4, fi) == 4);
    assert(hdr[0] == ARM32_TR_MAGIC);
    fseek(fi, 0, SEEK_END);
    size_t words = (size_t)(ftell(fi) - 16) / 4;
    fseek(fi, 16, SEEK_SET);
    assert(words >= ninsns);
    uint32_t *tr_off = malloc(words * 4);
    assert(fread(tr_off, 4, words, fi) == words);
    fclose(fi);
    unlink(p_in); unlink(p_tr); unlink(p_idx);

    arm32_mod_desc_t desc = { guest_base, (uint32_t)(ninsns * 4), tr_base, tr_off, "test", (uint32_t)(ninsns * 4), (uint32_t)((words - ninsns) / 2), NULL, 0, 0 };
    uint32_t *thumb_tab = NULL;
    if (build_thumb_dense && desc.thumb_count > 0) {
        uint32_t min_even = 0, span = 0;
        assert(arm32_thumb_table_plan(&desc, &min_even, &span));
        thumb_tab = malloc((size_t)span * sizeof(uint32_t));
        assert(thumb_tab);
        arm32_thumb_table_fill(&desc, thumb_tab, min_even, span);
        // Cross-check arm32_thumb_target() dense lookup on valid & invalid targets
        assert(arm32_thumb_target(&desc, guest_base | 1u) == NULL || thumb_recs[0][0] == 0);
        assert(arm32_thumb_target(&desc, guest_base + thumb_recs[0][0]) == NULL); // even PC rejected
        assert(arm32_thumb_target(&desc, guest_base + (thumb_recs[0][0] | 1u)) != NULL);
    }
    g_arm32_mod_dir[guest_base >> 16] = &desc;

    ctx->svc_tramp = (void *)arm32_svc_trampoline;
    ctx->fallback_tramp = (void *)arm32_fallback_trampoline;
    ctx->cntpct_tramp = (void *)arm32_cntpct_trampoline;
    ctx->hle_tramp = (void *)arm32_hle_trampoline;
    ctx->mod_dir = g_arm32_mod_dir;
    ctx->guest_base = g_guest32_base;
    ctx->r[14] = ARM32_RETURN_SENTINEL;

    double t0 = now_ms();
    arm32_enter(ctx, guest_base);
    double dt = now_ms() - t0;

    g_arm32_mod_dir[guest_base >> 16] = NULL;
    munmap(map, tr_sz + 0x4000);
    free(thumb_tab);
    free(tr_off);
    return dt;
}

static void run_arm32_prog(const uint32_t *insns, size_t ninsns, arm32_ctx_t *ctx, uint32_t guest_base) {
    static const uint32_t mixed_records[][4] = {
        {16, 0, 0, 0xe92d4010}, {18, 0, 0, 0xe2900001}, {20, 2, 4, 28},
        {24, 0, 0, 0xe2900004}, {26, 0, 0, 0xe8bd8010},
    };
    run_arm32_prog_ex(insns, ninsns, mixed ? mixed_records : NULL, mixed ? 5 : 0, 0, ctx, guest_base);
}

static uint32_t ref_smmul_family(int32_t a, int32_t b, int32_t ra, int has_acc, int is_sub, int round) {
    __int128 acc = (__int128)ra * ((__int128)1 << 32);
    __int128 res = (__int128)a * (__int128)b;
    if (is_sub) res = acc - res;
    else if (has_acc) res = acc + res;
    if (round) res += ((__int128)1 << 31);
    return (uint32_t)((unsigned __int128)res >> 32);
}

int main(int argc, char **argv) {
    if (argc > 1 && argv[1][0]) g_xlate_path = argv[1];
    // Map a 4 GiB guest window (only commit 16 MiB around test area)
    g_guest32_base = mmap(NULL, 0x100000000ULL, PROT_NONE, MAP_PRIVATE | MAP_ANON, -1, 0);
    assert(g_guest32_base != MAP_FAILED);
    assert(mprotect(g_guest32_base + 0x00400000, 0x00100000, PROT_READ | PROT_WRITE) == 0);
    assert(mprotect(g_guest32_base + 0x10000000, 0x00100000, PROT_READ | PROT_WRITE) == 0);

    // Test 1: ALU, shifts, carry-out, conditional exec, MUL/SMULL/UDIV, bitfields, LDR literal pool, LDM/STM, BL/BX
    {
        arm32_ctx_t ctx = {0};
        ctx.r[13] = 0x10080000u; // guest SP
        ctx.tls32 = 0x0A001200u;
        const uint32_t prog[] = {
            0xE3010234u, // movw r0, #0x1234
            0xE34A0BCDu, // movt r0, #0xABCD -> r0 = 0xABCD1234
            0xE59F1048u, // ldr  r1, [pc, #0x48] -> loads literal at offset 0x08 + 8 + 0x48 = 0x58 (index 22)
            0xE0802001u, // add  r2, r0, r1
            0xE2903001u, // adds r3, r0, #1
            0xE3500000u, // cmp  r0, #0 (negative! N=1, Z=0)
            0x43A0402Au, // movmi r4, #42 (executed)
            0x53A04063u, // movpl r4, #99 (skipped!)
            0xE92D4010u, // push {r4, lr}
            0xEB000006u, // bl   +0x18 (offset 0x24 + 8 + 0x18 = 0x44 -> index 17)
            0xE8BD4010u, // pop  {r4, lr}
            // Test LSR #1 with carry out: r5 = 3; movs r6, r5, lsr #1 -> r6=1, C=1; adc r7, r6, #10 -> 12
            0xE3A05003u, // mov  r5, #3
            0xE1B060A5u, // movs r6, r5, lsr #1
            0xE2A6700Au, // adc  r7, r6, #10
            // Test MRC TPIDRURO -> r8, SVC #0x29 (clobbers r0, sets r1=0x129), restore r0 from r2
            0xEE1D8F70u, // mrc  p15, 0, r8, c13, c0, 3
            0xEF000029u, // svc  #0x29
            0xE12FFF1Eu, // bx   lr
            // Subfunction at index 17 (offset 0x44): r9 = 7 * 6, r10 = r9 / 5 (udiv), bx lr
            0xE3A09007u, // mov  r9, #7
            0xE3A0A006u, // mov  r10, #6
            0xE0090A99u, // mul  r9, r9, r10  (r9 = 42)
            0xE3A0B005u, // mov  r11, #5
            0xE73AFB19u, // udiv r10, r9, r11 (r10 = 8)
            0xE12FFF1Eu, // bx   lr
            // Literal pool at index 23? Wait: index 17..22 is 6 insns (0x44..0x58). Put literal at index 22!
        };
        uint32_t prog2[24];
        memcpy(prog2, prog, sizeof prog);
        // Fix ldr pc offset: ldr is at index 2 (off 8), pc+8 = 16; literal at index 23 (off 92) -> imm = 76 = 0x4C
        prog2[2] = 0xE59F104Cu;
        prog2[23] = 0x11223344u;
        run_arm32_prog(prog2, 24, &ctx, 0x00400000u);
        assert(ctx.r[2] == (0xABCD1234u + 0x11223344u));
        assert(ctx.r[3] == 0xABCD1235u);
        assert(ctx.r[4] == 42u);
        assert(ctx.r[6] == 1u);
        assert(ctx.r[7] == 12u);
        assert(ctx.r[8] == 0x0A001200u);
        assert(ctx.r[9] == 42u);
        assert(ctx.r[10] == 8u);
        assert(g_last_svc == 0x29u);
        assert(ctx.r[1] == 0x129u);
        assert(ctx.r[13] == 0x10080000u);
        printf("PASS test 1 (ALU, shifts+carry, cond, literal pool, push/pop, bl/bx, mul/udiv, mrc, svc)\n");
    }

    // Test 2: VFP scalar (f32 + f64, s0..s3 aliasing d0..d1, vcmp + vmrs, vcvt, vsel) & NEON (vadd.f32, vdup, vtbl)
    {
        arm32_ctx_t ctx = {0};
        ctx.r[13] = 0x10080000u;
        float f_a = 3.5f, f_b = 2.25f;
        memcpy(&ctx.r[0], &f_a, 4);
        memcpy(&ctx.r[1], &f_b, 4);
        const uint32_t prog[] = {
            0xEE000A10u, // vmov s0, r0 (3.5)
            0xEE001A90u, // vmov s1, r1 (2.25)
            0xEE301A20u, // vadd.f32 s2, s0, s1 (5.75) -> should NOT clobber s0 or s1!
            0xEE601A20u, // vmul.f32 s3, s0, s1 (7.875) -> s0..s3 all in q0!
            0xEEB41AE0u, // vcmpe.f32 s2, s1 (5.75 > 2.25 -> GT)
            0xEEF1FA10u, // vmrs APSR_nzcv, FPSCR
            0xC3A04001u, // movgt r4, #1
            0xEEBD2AC1u, // vcvt.s32.f32 s4, s2 (5)
            0xEE100A10u, // vmov r0, s0 (verify s0 intact!)
            0xEE101A90u, // vmov r1, s1 (verify s1 intact!)
            0xEE112A10u, // vmov r2, s2
            0xEE113A90u, // vmov r3, s3
            0xEE125A10u, // vmov r5, s4
            // HLE call test: r0=7, r1=5 -> call HLE slot 1 (0x08000004) -> returns 57
            0xE3A06007u, // mov r6, #7
            0xE3A07005u, // mov r7, #5
            0xE1A00006u, // mov r0, r6
            0xE1A01007u, // mov r1, r7
            0xE300C004u, // movw r12, #4
            0xE340C800u, // movt r12, #0x0800 -> r12 = 0x08000004 (HLE slot 1)
            0xE92D4000u, // push {lr}
            0xE12FFF3Cu, // blx r12
            0xE8BD8000u, // pop {pc}
        };
        run_arm32_prog(prog, sizeof(prog)/4, &ctx, 0x00400000u);
        float out0, out1, out2, out3;
        memcpy(&out0, &ctx.v[0], 4);
        memcpy(&out1, &ctx.v[4], 4);
        memcpy(&out2, &ctx.v[8], 4);
        memcpy(&out3, &ctx.v[12], 4);
        assert(out0 == 3.5f && out1 == 2.25f && out2 == 5.75f && out3 == 7.875f);
        assert(ctx.r[4] == 1u);
        assert(ctx.r[5] == 5u);
        assert(g_last_hle == 1u);
        assert(ctx.r[0] == 57u);
        printf("PASS test 2 (VFP s0..s3 lane coherence, vadd/vmul/vcmp/vmrs/vcvt, HLE trampoline, pop {pc})\n");
    }

    // Test 3: Nested guest -> HLE -> guest callback -> return -> return!
    {
        arm32_ctx_t ctx = {0};
        ctx.r[13] = 0x10080000u;
        const uint32_t prog[] = {
            0xE3000018u, // movw r0, #0x0018
            0xE3400040u, // movt r0, #0x0040 -> callback = 0x00400018 (index 6)
            0xE3A01021u, // mov  r1, #33
            0xE300C008u, // movw r12, #8
            0xE340C800u, // movt r12, #0x0800 -> HLE slot 2
            0xE12FFF1Cu, // bx   r12 (tail call HLE slot 2!)
            // Callback at index 6 (0x00400018): return r0 * 3
            0xE0800080u, // add r0, r0, r0, lsl #1
            0xE12FFF1Eu, // bx lr
        };
        run_arm32_prog(prog, sizeof(prog)/4, &ctx, 0x00400000u);
        assert(ctx.r[0] == 99u);
        printf("PASS test 3 (nested guest -> HLE -> guest callback -> return)\n");
    }

    // Test 4: Exclusives (ldrex/strex) + CNTPCT (mrrc p15, 1)
    {
        arm32_ctx_t ctx = {0};
        ctx.r[13] = 0x10080000u;
        *(uint32_t *)(g_guest32_base + 0x10000100u) = 100u;
        const uint32_t prog[] = {
            0xE3000100u, // movw r0, #0x0100
            0xE3410000u, // movt r0, #0x1000 -> r0 = 0x10000100
            0xE1901F9Fu, // ldrex r1, [r0]
            0xE2811005u, // add r1, r1, #5
            0xE1802F91u, // strex r2, r1, [r0]
            0xEC543F1Eu, // mrrc p15, 1, r3, r4, c14 (CNTVCT)
            0xE12FFF1Eu, // bx lr
        };
        run_arm32_prog(prog, sizeof(prog)/4, &ctx, 0x00400000u);
        assert(ctx.r[2] == 0u);
        assert(*(uint32_t *)(g_guest32_base + 0x10000100u) == 105u);
        assert(ctx.r[3] == 0x9ABCDEF0u && ctx.r[4] == 0x12345678u);
        printf("PASS test 4 (ldrex/strex + mrrc cntvct)\n");
    }

    // Test 5: CRC32/CRC32C, VDUP.32/8 (Q vs B bits), 64-bit NEON D-reg ops (Q=0 -> 2D scratch), VMRS Rt, FPSCR
    {
        arm32_ctx_t ctx = {0};
        ctx.r[13] = 0x10080000u;
        uint64_t init_d0 = 0x0000000012345678ULL;
        uint64_t init_d1 = 0xDEADBEEFCAFEBABEULL; // must remain untouched by Q=0 ops on d0!
        uint64_t init_d2 = 0x0000000100000001ULL;
        memcpy(&ctx.v[0], &init_d0, 8);
        memcpy(&ctx.v[8], &init_d1, 8);
        memcpy(&ctx.v[16], &init_d2, 8);
        const uint32_t prog[] = {
            0xE3A00000u, // mov r0, #0
            0xE3A01041u, // mov r1, #0x41 ('A')
            0xE1000041u, // crc32b  r0, r0, r1
            0xE3A02000u, // mov r2, #0
            0xE1022241u, // crc32cb r2, r2, r1
            // VDUP.32 q4 (d8,d9), r3 (0x12345678): EE A8 3B 10 (Q=1 bit21=1, B=0 bit22=0, E=0 bit5=0, Vd=8)
            0xE3053678u, // movw r3, #0x5678
            0xE3413234u, // movt r3, #0x1234 -> r3 = 0x12345678
            0xEEA83B10u, // vdup.32 q4, r3
            // VDUP.8 d6, r1 (0x41): EE C6 1B 10 (B=1 bit22=1, Q=0 bit21=0, Vd=6)
            0xEEC61B10u, // vdup.8 d6, r1
            // 64-bit NEON D-reg (Q=0): vshl.i64 d0, d0, #32; vshr.u64 d0, d0, #16; vadd.i64 d0, d0, d2
            0xF2A00590u, // vshl.i64 d0, d0, #32  -> 0x1234567800000000
            0xF3B00090u, // vshr.u64 d0, d0, #16  -> 0x0000123456780000
            0xF2300802u, // vadd.i64 d0, d0, d2   -> 0x0000123556780001
            // VMRS r4, FPSCR -> EE F1 4A 10
            0xEEF14A10u, // vmrs r4, fpscr
            0xE12FFF1Eu, // bx lr
        };
        run_arm32_prog(prog, sizeof(prog)/4, &ctx, 0x00400000u);
        uint32_t want_crc = __builtin_arm_crc32b(0u, 0x41u);
        uint32_t want_crcc = __builtin_arm_crc32cb(0u, 0x41u);
        assert(ctx.r[0] == want_crc);
        assert(ctx.r[2] == want_crcc);
        uint32_t q4[4];
        memcpy(q4, &ctx.v[4 * 16], 16);
        assert(q4[0] == 0x12345678u && q4[1] == 0x12345678u && q4[2] == 0x12345678u && q4[3] == 0x12345678u);
        uint64_t d6;
        memcpy(&d6, &ctx.v[3 * 16], 8);
        assert(d6 == 0x4141414141414141ULL);
        uint64_t out_d0, out_d1;
        memcpy(&out_d0, &ctx.v[0], 8);
        memcpy(&out_d1, &ctx.v[8], 8);
        assert(out_d0 == 0x0000123556780001ULL);
        assert(out_d1 == init_d1);
        printf("PASS test 5 (crc32b/cb, vdup.32/8 Q/B bits, 64-bit NEON D-reg ops, vmrs fpscr)\n");
    }

    // Test 6: VREV64.32 and VTRN.32 (a19_18=size, b17_16=op1)
    {
        arm32_ctx_t ctx = {0};
        ctx.r[13] = 0x10080000u;
        uint32_t q9_in[4] = { 1, 2, 3, 4 };
        uint32_t q0_in[4] = { 10, 20, 30, 40 };
        memcpy(&ctx.v[9 * 16], q9_in, 16);
        memcpy(&ctx.v[0 * 16], q0_in, 16);
        const uint32_t prog[] = {
            0xF3F82062u, // vrev64.32 q9, q9 -> {2, 1, 4, 3}
            0xF3FA20C0u, // vtrn.32 q9, q0   -> q9={2, 10, 4, 30}, q0={1, 20, 3, 40}
            0xE12FFF1Eu, // bx lr
        };
        run_arm32_prog(prog, sizeof(prog)/4, &ctx, 0x00400000u);
        uint32_t q9_out[4], q0_out[4];
        memcpy(q9_out, &ctx.v[9 * 16], 16);
        memcpy(q0_out, &ctx.v[0 * 16], 16);
        assert(q9_out[0] == 2 && q9_out[1] == 10 && q9_out[2] == 4 && q9_out[3] == 30);
        assert(q0_out[0] == 1 && q0_out[1] == 20 && q0_out[2] == 3 && q0_out[3] == 40);
        printf("PASS test 6 (vrev64.32 + vtrn.32)\n");
    }

    {
        arm32_ctx_t ctx = {0};
        ctx.r[13] = 0x10080000u;
        ctx.r[0] = 0x10001000u;
        ctx.r[3] = ctx.r[0];
        int16_t input[] = { -32768, 32767, 17, -9 };
        memcpy(g_guest32_base + ctx.r[0], input, sizeof input);
        int16_t lanes[] = { 1, 2, 3, 4, 5, 6, 7, 8 };
        memcpy(ctx.v + 14 * 16, lanes, sizeof lanes);
        float samples[] = { 1.0f + 0x1p-13f, -2, 0.5f, -0.25f };
        float scale[] = { 1.0f - 0x1p-13f, 0, 0, 0 };
        float acc[] = { -1, 0, 0, 0 };
        memcpy(ctx.v + 8 * 16, samples, 16);
        memcpy(ctx.v + 9 * 16, scale, 16);
        memcpy(ctx.v + 10 * 16, acc, 16);
        const uint32_t prog[] = {
            0xF2424CF0u, // vfma.f32 q10, q9, q8
            0xF2F10F70u, // vcvt.s32.f32 q8, q8, #15
            0xF3F602A0u, // vqmovn.s32 d16, q8
            0xF4E0C58Du, // vld2.16 {d28[2], d29[2]}, [r0]!
            0xF2DDC2ACu, // vsubl.s16 q14, d29, d28
            0xF4A3070Fu, // vld4.16 {d0[0], d1[0], d2[0], d3[0]}, [r3]
            0xE12FFF1Eu,
        };
        run_arm32_prog(prog, sizeof(prog)/4, &ctx, 0x00400000u);
        memcpy(acc, ctx.v + 10 * 16, 16);
        assert(acc[0] == -0x1p-26f); // separate multiply and add would give zero
        int16_t pcm[] = { 32767, -32768, 16384, -8192 };
        int32_t delta[] = { 4, 4, 65535, 4 };
        assert(!memcmp(ctx.v + 8 * 16, pcm, sizeof pcm));
        assert(!memcmp(ctx.v + 14 * 16, delta, sizeof delta));
        assert(ctx.r[0] == 0x10001004u);
        for (int i = 0; i < 4; i++) assert(!memcmp(ctx.v + 8 * i, &input[i], 2));
        printf("PASS test 7 (fused multiply-add, fixed-point conversion, saturation, lane load and widening)\n");
    }
    {
        arm32_ctx_t ctx = {0};
        ctx.r[13] = 0x10080000u;
        ctx.r[6] = 0x1234abcd;
        float input[] = { -1.25f, 0.5f, 3.75f, 5.0f };
        memcpy(ctx.v + 8 * 16, input, 16);
        const uint32_t prog[] = {
            0xf3602fa1, // vpmin.f32 d18, d16, d17
            0xf26248b2, // vtst.32 d20, d18, d18
            0xf3fa86e0, // vrintm.f32 q12, q8
            0xee076bb0, // vmov.16 d23[0], r6
            0xe12fff1e,
        };
        g_last_fb_word = 0;
        run_arm32_prog(prog, sizeof prog / 4, &ctx, 0x00400000u);
        float rounded[4], mins[2];
        memcpy(rounded, ctx.v + 12 * 16, sizeof rounded);
        memcpy(mins, ctx.v + 18 * 8, sizeof mins);
        uint32_t mask[] = {UINT32_MAX, UINT32_MAX};
        assert(!g_last_fb_word);
        assert(rounded[0] == -2 && rounded[1] == 0 && rounded[2] == 3 && rounded[3] == 5);
        assert(mins[0] == -1.25f && mins[1] == 3.75f);
        assert(!memcmp(ctx.v + 20 * 8, mask, sizeof mask));
        assert(ctx.v[23 * 8] == 0xcd && ctx.v[23 * 8 + 1] == 0xab && ctx.v[23 * 8 + 2] == 0);
    }
    {
        arm32_ctx_t ctx = {0};
        ctx.r[13] = 0x10080000u;
        int32_t samples[] = { -1, 32768, -65536, INT32_MIN, 1, INT32_MAX, 4, 0 };
        int32_t sums[] = { 0, INT32_MIN, 2, -65536 };
        uint64_t pair[] = { 7, UINT64_C(0x80000000ffffffff) };
        memcpy(ctx.v + 14 * 16, samples, sizeof samples);
        memcpy(ctx.v, pair, sizeof pair);
        const uint32_t prog[] = {
            0xf2f1e17c, // vsra.s32 q15, q14, #15
            0xf2800191, // vsra.s64 d0, d1, #64
            0xf3b01111, // vsra.u32 d1, d1, #16
            0xe12fff1e,
        };
        g_last_fb_word = 0;
        run_arm32_prog(prog, sizeof prog / 4, &ctx, 0x00400000u);
        assert(!g_last_fb_word);
        assert(!memcmp(ctx.v + 15 * 16, sums, sizeof sums));
        memcpy(pair, ctx.v, sizeof pair);
        assert(pair[0] == 6 && pair[1] == UINT64_C(0x800080000000fffe));
    }
    {
        arm32_ctx_t ctx = {0};
        ctx.r[13] = 0x10080000u;
        ctx.r[2] = ctx.r[3] = 0x10001000u;
        ctx.r[5] = 0xff018002u;
        ctx.r[0] = 0xff0201ffu;
        uint32_t rows[] = { 1, 2, 3, 4, 5, 6 };
        uint32_t columns[] = { 1, 4, 2, 5, 3, 6 };
        for (int i = 0; i < 3; i++) memcpy(ctx.v + (8 + i) * 16, columns + 2 * i, 8);
        const uint32_t prog[] = {
            0xe6750f90, // uhadd8 r0, r5, r0
            0xf442058d, // vst3.32 {d16, d18, d20}, [r2]!
            0xf423048f, // vld3.32 {d0, d1, d2}, [r3]
            0xe12fff1e,
        };
        g_last_fb_word = 0;
        run_arm32_prog(prog, sizeof prog / 4, &ctx, 0x00400000u);
        assert(!g_last_fb_word && ctx.r[0] == 0xff014080u);
        assert(ctx.r[2] == 0x10001018u && ctx.r[3] == 0x10001000u);
        assert(!memcmp(g_guest32_base + ctx.r[3], rows, sizeof rows));
        assert(!memcmp(ctx.v, columns, sizeof columns));
    }
    // Test 8: SMMUL[R] / SMMLA[R] / SMMLS[R] signed arithmetic, rounding boundaries, overflow, aliasing, and reserved encodings
    {
        static const struct { int32_t a, b, ra; } cases[] = {
            { 0, 0, 0 },
            { 1, 0x7FFFFFFF, 0 },                     // low32 = 0x7FFFFFFF (just below rounding threshold)
            { 2, 0x40000000, 0 },                     // low32 = 0x80000000 (exact rounding threshold)
            { -2, 0x40000000, 0 },                    // negative exact rounding boundary (-0x80000000)
            { -1, 0x7FFFFFFF, 0 },                    // negative just above -0x80000000
            { -3, 0x2AAAAAAB, 0 },                    // -0x80000001 (just below negative rounding threshold)
            { -1, (int32_t)0x80000000u, 0 },          // -1 * INT32_MIN = +0x80000000
            { (int32_t)0x80000000u, (int32_t)0x80000000u, 0x7FFFFFFF },          // INT32_MIN^2 + INT32_MAX<<32 overflow
            { (int32_t)0x80000000u, (int32_t)0x80000000u, (int32_t)0xC0000000u }, // unsigned 64-bit wrap to 0
            { (int32_t)0x80000000u, (int32_t)0x80000000u, (int32_t)0x80000000u }, // SMMLS underflow below INT64_MIN
            { 2, 0x40000000, -1 },                    // rounding carry wraps -1 -> 0
            { 2, 0x40000000, 0x7FFFFFFF },            // rounding carry crosses INT32_MAX -> INT32_MIN
            { -123456789, 987654321, -555555555 },    // general negative/positive operands
            { -123456789, -987654321, 555555555 },    // negative * negative
        };
        const uint32_t prog[] = {
            0xE754F211u, // smmul  r4, r1, r2
            0xE755F231u, // smmulr r5, r1, r2
            0xE7563211u, // smmla  r6, r1, r2, r3
            0xE7573231u, // smmlar r7, r1, r2, r3
            0xE75832D1u, // smmls  r8, r1, r2, r3
            0xE75932F1u, // smmlsr r9, r1, r2, r3
            0xE7511231u, // smmlar r1, r1, r2, r1 (dst == a == ra aliasing)
            0xE12FFF1Eu, // bx lr
        };
        for (size_t i = 0; i < sizeof(cases) / sizeof(cases[0]); i++) {
            arm32_ctx_t ctx = {0};
            ctx.r[13] = 0x10080000u;
            ctx.r[1] = (uint32_t)cases[i].a;
            ctx.r[2] = (uint32_t)cases[i].b;
            ctx.r[3] = (uint32_t)cases[i].ra;
            ctx.nzcv = 0xA0000000u; // N=1, Z=0, C=1, V=0: verify flags stay untouched
            g_last_fb_word = 0;
            run_arm32_prog(prog, sizeof(prog) / 4, &ctx, 0x00400000u);
            assert(g_last_fb_word == 0);
            assert(ctx.r[4] == ref_smmul_family(cases[i].a, cases[i].b, 0, 0, 0, 0));
            assert(ctx.r[5] == ref_smmul_family(cases[i].a, cases[i].b, 0, 0, 0, 1));
            assert(ctx.r[6] == ref_smmul_family(cases[i].a, cases[i].b, cases[i].ra, 1, 0, 0));
            assert(ctx.r[7] == ref_smmul_family(cases[i].a, cases[i].b, cases[i].ra, 1, 0, 1));
            assert(ctx.r[8] == ref_smmul_family(cases[i].a, cases[i].b, cases[i].ra, 1, 1, 0));
            assert(ctx.r[9] == ref_smmul_family(cases[i].a, cases[i].b, cases[i].ra, 1, 1, 1));
            assert(ctx.r[1] == ref_smmul_family(cases[i].a, cases[i].b, cases[i].a, 1, 0, 1));
            assert(ctx.nzcv == 0xA0000000u);
        }
        // Reserved mop2 encodings (2, 3, 4, 5) and SMMLS[R] with Ra==15 must stay on fallback.
        static const uint32_t invalid[] = {
            0xE750F251u, 0xE750F271u, 0xE750F291u, 0xE750F2B1u,
            0xE750F2D1u, 0xE750F2F1u,
        };
        for (size_t i = 0; i < sizeof(invalid) / sizeof(invalid[0]); i++) {
            arm32_ctx_t ctx = {0};
            ctx.r[13] = 0x10080000u;
            const uint32_t fb_prog[] = { invalid[i], 0xE12FFF1Eu };
            g_last_fb_word = 0;
            run_arm32_prog(fb_prog, 2, &ctx, 0x00400000u);
            assert(g_last_fb_word == invalid[i]);
        }
        printf("PASS test 8 (smmul[r]/smmla[r]/smmls[r] arithmetic, rounding, overflow, aliasing, reserved fallbacks)\n");
    }
    {
        mixed = 1;
        g_resolve_slow_count = 0;
        arm32_ctx_t ctx = {0};
        ctx.r[13] = 0x10080000u;
        const uint32_t prog[] = {
            0xe1a0400e, 0xfa000001, 0xe12fff14, 0, // save LR, BLX +16, BX r4
            0x3001b510, 0xe802f000, 0xbd103004,    // Thumb: push, add 1, BLX +28, add 4, pop PC
            0xe2800002, 0xe12fff1e,                // ARM: add 2, BX LR
        };
        run_arm32_prog(prog, sizeof prog / 4, &ctx, 0x00400000u);
        assert(ctx.r[0] == 7 && ctx.r[13] == 0x10080000u && g_resolve_slow_count == 0);
        mixed = 0;
        printf("PASS ARM to Thumb and back through an ARM call (0 slow resolves)\n");
    }

    // Test 9: Thumb fast-path (dense O(1) thumb_off AND asm bsearch fallback), TBB, indirect BX/BLX, NZCV preservation
    {
        // ARM entry at 0x00:
        //   0 (0x00): push {r4, lr}
        //   1 (0x04): movw r2, #0x002B (42|1 = Thumb indirect target)
        //   2 (0x08): movt r2, #0x0040
        //   3 (0x0C): movw r3, #0x0033 (50|1 = Thumb helper via BLX reg)
        //   4 (0x10): movt r3, #0x0040
        //   5 (0x14): blx +0x20 (pc+8=0x1C -> delta=+4 -> 0xFA000001)
        //   6 (0x18): pop {r4, pc}
        //   7 (0x1C): nop
        //   8..14 (0x20..0x38): Thumb region (TBB table embedded at 0x28 = 40: byte offsets {4, 6} -> PC+4+2*off = 40+8=48, 40+12=52)
        // Thumb records:
        //   32 (0x20): push {r4, lr}
        //   34 (0x22): cmp r0, #0        (sets Z=1 when r0==0; verify NZCV survives indirect BX r2!)
        //   36 (0x24): bx r2             (indirect jump to 42|1 without RAS push!)
        //   42 (0x2A): moveq r4, #77     (ONLY executes if Z=1 survived indirect Thumb dispatch!)
        //   44 (0x2C): blx r3            (Thumb indirect BLX to 50|1 -> returns to 46|1 via RAS!)
        //   46 (0x2E): tbb [pc, r1]      (pc=46 -> table at pc+4=50? Place table at 0x3C = 60, use base reg r5!)
        // Let's keep TBB clean: r5 = 0x00400040 (table of 3 bytes: {1, 2, 3} -> pc+4 + 2*v):
        //   pc=46 (tbb [r5, r1]): pc+4 = 50; v=1 -> 52|1, v=2 -> 54|1, v=3 -> 56|1!
        uint32_t prog[18] = {
            /* 0  (0x00) */ 0xE92D4010u, // push {r4, lr}
            /* 1  (0x04) */ 0xE300202Bu, // movw r2, #43 (42|1)
            /* 2  (0x08) */ 0xE3402040u, // movt r2, #0x0040
            /* 3  (0x0C) */ 0xE300303Bu, // movw r3, #59 (58|1)
            /* 4  (0x10) */ 0xE3403040u, // movt r3, #0x0040
            /* 5  (0x14) */ 0xE3005040u, // movw r5, #64 (0x40 = TBB table)
            /* 6  (0x18) */ 0xE3405040u, // movt r5, #0x0040
            /* 7  (0x1C) */ 0xFA000000u, // blx +0x24 (pc+8=0x24 -> delta=0 -> 0xFA000000 -> Thumb at 36!)
            /* 8  (0x20) */ 0xE8BD8010u, // pop {r4, pc}
            /* 9..15 (0x24..0x3C) */ 0, 0, 0, 0, 0, 0, 0,
            /* 16 (0x40) */ 0x00030201u, // TBB table bytes: {1, 2, 3, 0}
            /* 17 (0x44) */ 0xE1A00000u,
        };
        const uint32_t trecs[][4] = {
            { 36, 0, 0, 0xE92D4010u }, // push {r4, lr}
            { 38, 0, 0, 0xE3500000u }, // cmp r0, #0 (Z=1 if r0==0)
            { 40, 0, 0, 0xE12FFF12u }, // bx r2 -> 42|1 (indirect Thumb, must preserve NZCV!)
            { 42, 0, 0, 0x03A0604Du }, // moveq r6, #77
            { 44, 3, 2, 3u },          // Thumb BLX r3 (calls 58|1, returns to 46|1)
            { 46, 5, 5u, 1u },         // TBB [r5, r1]: target = (46+4 + 2*tbl[r1]) | 1 -> 52|1, 54|1, or 56|1
            { 52, 0, 0, 0xE280000Au }, // case 0: add r0, r0, #10
            { 54, 0, 0, 0xE2800014u }, // case 1: add r0, r0, #20
            { 56, 0, 0, 0xE8BD8010u }, // pop {r4, pc}
            { 58, 0, 0, 0xE2800005u }, // helper at 58|1: add r0, r0, #5
            { 60, 0, 0, 0xE12FFF1Eu }, // bx lr
        };
        for (int dense = 0; dense <= 1; dense++) {
            for (uint32_t sw = 0; sw < 3; sw++) {
                arm32_ctx_t ctx = {0};
                ctx.r[0] = 0;
                ctx.r[1] = sw;
                ctx.r[13] = 0x10080000u;
                g_resolve_slow_count = 0;
                run_arm32_prog_ex(prog, sizeof prog / 4, trecs, sizeof trecs / sizeof trecs[0], dense, &ctx, 0x00400000u);
                assert(g_resolve_slow_count == 0);
                assert(ctx.r[6] == 77u);
                uint32_t expected_r0 = 5u + (sw == 0 ? 30u : sw == 1 ? 20u : 0u);
                assert(ctx.r[0] == expected_r0);
                assert(ctx.r[13] == 0x10080000u);
            }
        }
        printf("PASS test 9 (Thumb O(1) dense + asm bsearch fast paths, TBB, indirect BX/BLX, NZCV intact, 0 slow resolves)\n");
    }

    // Test 10: Return prediction (RAS) stress — 40-deep recursion (ring overflow), modified LR mismatch, tail calls, SVC clobbering x30, LDR pc/[sp],#4, MOV pc,lr, nested HLE callback
    {
        // Part A: 40-deep recursion (overflows 32-entry ring buffer!), returns sum(1..40) = 820
        //   0 (0x00): push {r4, lr}
        //   1 (0x04): cmp r0, #0
        //   2 (0x08): beq idx 7 (0x1C; pc+8=0x10; delta=+12=+3 -> 0x0A000003)
        //   3 (0x0C): mov r4, r0
        //   4 (0x10): sub r0, r0, #1
        //   5 (0x14): bl  idx 0 (0x00; pc+8=0x1C; delta=-28=-7 -> 0xEBFFFFF9)
        //   6 (0x18): add r0, r0, r4
        //   7 (0x1C): pop {r4, pc}
        const uint32_t rec_prog[] = {
            0xE92D4010u, 0xE3500000u, 0x0A000003u, 0xE1A04000u,
            0xE2400001u, 0xEBFFFFF9u, 0xE0800004u, 0xE8BD8010u,
        };
        arm32_ctx_t ctx = {0};
        ctx.r[0] = 40u;
        ctx.r[13] = 0x10080000u;
        run_arm32_prog(rec_prog, sizeof rec_prog / 4, &ctx, 0x00400000u);
        assert(ctx.r[0] == 820u && ctx.r[13] == 0x10080000u);

        // Part B: Modified LR (skip next insn!), tail calls (B + indirect BX), SVC inside callee, LDR pc,[sp],#4, MOV pc,lr, NZCV across return, nested HLE callback
        //   0  (0x00): push {r4, lr}
        //   1  (0x04): bl  fn_mod_lr (idx 12 = 0x30; pc+8=0x0C; delta=+36=+9 -> 0xEB000009)
        //   2  (0x08): add r0, r0, #999 (SKIPPED by fn_mod_lr adding +4 to LR!)
        //   3  (0x0C): movgt r4, #1     (tests NZCV preserved across modified-LR miss return!)
        //   4  (0x10): bl  fn_tail_a (idx 15 = 0x3C; pc+8=0x18; delta=+36=+9 -> 0xEB000009)
        //   5  (0x14): bl  fn_svc    (idx 20 = 0x50; pc+8=0x1C; delta=+52=+13 -> 0xEB00000D)
        //   6  (0x18): bl  fn_ldr_pc (idx 23 = 0x5C; pc+8=0x20; delta=+60=+15 -> 0xEB00000F)
        //   7  (0x1C): bl  fn_mov_pc (idx 26 = 0x68; pc+8=0x24; delta=+68=+17 -> 0xEB000011)
        //   8  (0x20): movw r0, #0x0070; movt r0, #0x0040 (nested callback at idx 28)
        //   9  (0x24): ...
        //  10  (0x28): mov r1, #12; movw r12, #8; movt r12, #0x0800; blx r12 (HLE slot 2!)
        // Let's lay out with exact indices:
        const uint32_t edge_prog[] = {
            /* 0  (0x00) */ 0xE92D4800u, // push {r11, lr}
            /* 1  (0x04) */ 0xE3A00000u, // mov r0, #0
            /* 2  (0x08) */ 0xE3A04000u, // mov r4, #0
            /* 3  (0x0C) */ 0xEB00000Eu, // bl fn_mod_lr (patched below)
            /* 4  (0x10) */ 0xE28000FFu, // add r0, r0, #255 (MUST BE SKIPPED!)
            /* 5  (0x14) */ 0xC3A04001u, // movgt r4, #1 (NZCV from fn_mod_lr!)
            /* 6  (0x18) */ 0xEB00000Eu, // bl fn_tail_a (patched below)
            /* 7  (0x1C) */ 0xE1A05000u, // mov r5, r0 (expect 1 + 100 = 101)
            /* 8  (0x20) */ 0xEB000012u, // bl fn_svc (patched below)
            /* 9  (0x24) */ 0xE1A06001u, // mov r6, r1 (expect 0x107 from SVC #7)
            /* 10 (0x28) */ 0xEB000013u, // bl fn_ldr_pc (patched below)
            /* 11 (0x2C) */ 0xEB000015u, // bl fn_mov_pc (patched below)
            /* 12 (0x30) */ 0xE1A07000u, // mov r7, r0 (expect 0 + 3 + 5 = 8)
            /* 13 (0x34) */ 0xE3000090u, // movw r0, #0x90 (patched below)
            /* 14 (0x38) */ 0xE3400040u, // movt r0, #0x0040
            /* 15 (0x3C) */ 0xE3A01009u, // mov r1, #9
            /* 16 (0x40) */ 0xE300C008u, // movw r12, #8 (HLE slot 2)
            /* 17 (0x44) */ 0xE340C800u, // movt r12, #0x0800
            /* 18 (0x48) */ 0xE12FFF3Cu, // blx r12
        };
        uint32_t prog2[42];
        memcpy(prog2, edge_prog, sizeof edge_prog);
        prog2[3]  = 0xEB00000Fu; // bl idx 20 (fn_mod_lr: 0x50; pc+8=0x14; delta=+60=+15)
        prog2[6]  = 0xEB00000Fu; // bl idx 23 (fn_tail_a: 0x5C; pc+8=0x20; delta=+60=+15)
        prog2[8]  = 0xEB000013u; // bl idx 29 (fn_svc:    0x74; pc+8=0x28; delta=+76=+19)
        prog2[10] = 0xEB000014u; // bl idx 32 (fn_ldr_pc: 0x80; pc+8=0x30; delta=+80=+20)
        prog2[11] = 0xEB000016u; // bl idx 35 (fn_mov_pc: 0x8C; pc+8=0x34; delta=+88=+22)
        prog2[13] = 0xE3000094u; // movw r0, #0x94 (idx 37 = nested cb)
        prog2[19] = 0xE8BD8800u; // pop {r11, pc}
        // idx 20 (0x50) fn_mod_lr: r0 += 1; cmp r0, #0 (GT!); lr += 4; bx lr
        prog2[20] = 0xE2900001u; // adds r0, r0, #1 (r0=1 -> GT!)
        prog2[21] = 0xE28EE004u; // add lr, lr, #4 (skip 1 insn in caller!)
        prog2[22] = 0xE12FFF1Eu; // bx lr
        // idx 23 (0x5C) fn_tail_a: b fn_tail_b (idx 24 = 0x60)
        prog2[23] = 0xEAFFFFFEu + 1u; // b +1 -> idx 24 (0x5C+8+delta=0x60 -> delta=-4 -> -1 = 0xEAFFFFFF)
        prog2[23] = 0xEAFFFFFFu; // b idx 24
        // idx 24 (0x60) fn_tail_b: movw r3, #0x6C; movt r3, #0x0040; bx r3 (indirect tail call to idx 27!)
        prog2[24] = 0xE300306Cu; // movw r3, #0x6C (idx 27)
        prog2[25] = 0xE3403040u; // movt r3, #0x0040
        prog2[26] = 0xE12FFF13u; // bx r3
        // idx 27 (0x6C) fn_tail_c: add r0, r0, #100; bx lr
        prog2[27] = 0xE2800064u; // add r0, r0, #100
        prog2[28] = 0xE12FFF1Eu; // bx lr
        // idx 29 (0x74) fn_svc: svc #7 (clobbers host x30!); bx lr (must still return via ring!)
        prog2[29] = 0xEF000007u; // svc #7
        prog2[30] = 0xE12FFF1Eu; // bx lr
        prog2[31] = 0xE1A00000u; // nop
        // idx 32 (0x80) fn_ldr_pc: str lr, [sp, #-4]!; add r0, r0, #3; ldr pc, [sp], #4
        prog2[32] = 0xE52DE004u; // str lr, [sp, #-4]!
        prog2[33] = 0xE2800003u; // add r0, r0, #3
        prog2[34] = 0xE49DF004u; // ldr pc, [sp], #4
        // idx 35 (0x8C) fn_mov_pc: add r0, r0, #5; mov pc, lr
        prog2[35] = 0xE2800005u; // add r0, r0, #5
        prog2[36] = 0xE1A0F00Eu; // mov pc, lr
        // idx 37 (0x94) nested_cb (called from HLE slot 2): push {lr}; bl leaf(idx 40); pop {pc}
        prog2[37] = 0xE92D4000u; // push {lr}
        prog2[38] = 0xEB000000u; // bl idx 40 (0xA0; pc+8=0xA0 -> delta=0!)
        prog2[39] = 0xE8BD8000u; // pop {pc}
        // idx 40 (0xA0) leaf: add r0, r0, r0 (r0*2); bx lr
        prog2[40] = 0xE0800000u; // add r0, r0, r0
        prog2[41] = 0xE12FFF1Eu; // bx lr

        memset(&ctx, 0, sizeof ctx);
        ctx.r[13] = 0x10080000u;
        run_arm32_prog(prog2, 42, &ctx, 0x00400000u);
        assert(ctx.r[4] == 1u);     // GT preserved across modified-LR miss return!
        assert(ctx.r[5] == 101u);   // 1 (skipped +255!) + 100 (tail call chain!)
        assert(ctx.r[6] == 0x107u); // SVC #7 returned cleanly without clobbered x30 loop!
        assert(ctx.r[7] == 8u);     // 0 (from SVC) + 3 (LDR pc,[sp],#4) + 5 (MOV pc,lr)
        assert(ctx.r[0] == 18u);    // nested HLE -> guest callback -> BL leaf -> return -> return!
        assert(ctx.r[13] == 0x10080000u);
        printf("PASS test 10 (RAS: 40-deep recursion overflow, modified LR fallback, tail calls, SVC, LDR/MOV pc, nested HLE)\n");
    }

    // Test 11: LDM/STM (LDP/STP pairing, even/odd counts, Rn in reglist), LDRD/STRD, VPUSH/VPOP Q-reg pairing (aligned & odd)
    {
        arm32_ctx_t ctx = {0};
        ctx.r[13] = 0x10080000u;
        ctx.r[0] = 0x10002000u; // scratch buffer
        ctx.r[1] = 0x10002100u;
        ctx.r[2] = 0x11111111u; ctx.r[3] = 0x22222222u; ctx.r[4] = 0x33333333u;
        ctx.r[5] = 0x44444444u; ctx.r[6] = 0x55555555u;
        // Seed d6..d15 (and s0..s7) with recognizable patterns; d6/d15/s6/s7 guard sibling lanes!
        for (uint32_t i = 0; i < 32; i++) {
            uint64_t val = 0xA000000000000000ULL | ((uint64_t)i << 32) | (0x1000u + i);
            memcpy(ctx.v + i * 8, &val, 8);
        }
        const uint32_t prog[] = {
            // 5-reg (odd) STMIA! / LDMDB!
            0xE8A0007Cu, // stmia r0!, {r2-r6} (2 STP + 1 STR, r0 += 20)
            0xE9300F80u, // ldmdb r0!, {r7-r11} (2 LDP + 1 LDR, r0 -= 20 -> back to 0x10002000)
            // 3-reg STMIB / LDMIB
            0xE981001Cu, // stmib r1, {r2-r4}
            0xE99100E0u, // ldmib r1, {r5-r7} -> r5=r2, r6=r3, r7=r4
            // STRD / LDRD with writeback and offset
            0xE1E021F0u, // strd r2, r3, [r0, #16]! (writes at 0x10002010, r0=0x10002010)
            0xE1C040D0u, // ldrd r4, r5, [r0, #0]   (reads r4=r2, r5=r3)
            // VPUSH/VPOP {d8-d15} (4 Q regs = 2 STP Q / 2 LDP Q), clobber d8..d15 in between, verify restored + d6,d7 untouched!
            0xED2D8B10u, // vpush {d8-d15}
            0xF2800E50u, // vmov.i32 q4, #0 (clobbers d8,d9)
            0xF2804E50u, // vmov.i32 q6, #0 (clobbers d12,d13)
            0xECBD8B10u, // vpop  {d8-d15}
            // Odd-start VPUSH/VPOP {d7-d10} (exercises mixed single D + non-16B-aligned offsets)
            0xED2D7B08u, // vpush {d7-d10}
            0xF2800E50u, // vmov.i32 q4, #0 (clobbers d8,d9)
            0xECBD7B08u, // vpop  {d7-d10}
            // Aligned S-reg VPUSH/VPOP {s0-s7} (2 Q regs) + unaligned VPUSH/VPOP {s1-s5}
            0xED2D0A08u, // vpush {s0-s7}
            0xED6D0A05u, // vpush {s1-s5}
            0xF2800E50u, // vmov.i32 q0, #0 (wait: vd=0 -> q0 is 0xF2800E50? Wait: D=0,vd=0 -> q0! Above q4 was vd=8 -> D=0,vd=8!)
            0xECFD0A05u, // vpop  {s1-s5}
            0xECBD0A08u, // vpop  {s0-s7}
            // LDM with Rn in reglist (r0 = pointer to {0xAABBCCDD, 0x12345678})
            0xE3000000u, // movw r0, #0
            0xE3410000u, // movt r0, #0x1000 (0x10000000)
            0xE8B00007u, // ldmia r0!, {r0, r1, r2} (r0 gets loaded value, NOT writeback!)
            0xE12FFF1Eu, // bx lr
        };
        uint32_t prog2[sizeof prog / 4];
        memcpy(prog2, prog, sizeof prog);
        // Fix vmov.i32 q4, #0 (vd=8 -> D=0, bits15:12=8: 0xF2808E50) and q6 (vd=12 -> 0xF280CE50)
        prog2[7] = 0xF2808E50u;
        prog2[8] = 0xF280CE50u;
        prog2[11] = 0xF2808E50u;
        prog2[15] = 0xF2800E50u; // clobber q0 (s0..s3)
        *(uint32_t *)(g_guest32_base + 0x10000000u) = 0xAABBCCDDu;
        *(uint32_t *)(g_guest32_base + 0x10000004u) = 0x12345678u;
        *(uint32_t *)(g_guest32_base + 0x10000008u) = 0xCAFEBABEu;
        run_arm32_prog(prog2, sizeof prog2 / 4, &ctx, 0x00400000u);
        assert(ctx.r[8] == 0x22222222u && ctx.r[9] == 0x33333333u && ctx.r[10] == 0x44444444u && ctx.r[11] == 0x55555555u);
        assert(ctx.r[4] == 0x11111111u && ctx.r[5] == 0x22222222u && ctx.r[6] == 0x22222222u && ctx.r[7] == 0x33333333u);
        assert(ctx.r[0] == 0xAABBCCDDu && ctx.r[1] == 0x12345678u && ctx.r[2] == 0xCAFEBABEu);
        assert(ctx.r[13] == 0x10080000u);
        for (uint32_t i = 0; i < 32; i++) {
            uint64_t got = 0, want = 0xA000000000000000ULL | ((uint64_t)i << 32) | (0x1000u + i);
            memcpy(&got, ctx.v + i * 8, 8);
            assert(got == want);
        }
        printf("PASS test 11 (LDM/STM LDP/STP pairing, Rn-in-reglist, LDRD/STRD, VPUSH/VPOP Q-reg & odd pairing)\n");
    }

    // Test 12: VCMP+VMRS fusion (incl. branch directly to VMRS!), dead-flag vs live-carry, CSEL/CSINC/CSINV, imm & shifted-reg ALU, VFP lane-0
    {
        arm32_ctx_t ctx = {0};
        ctx.r[13] = 0x10080000u;
        float vals[4] = { 2.5f, 5.0f, 1.25f, NAN }; // s0=2.5, s1=5.0, s2=1.25, s3=NaN
        memcpy(ctx.v, vals, 16);
        const uint32_t prog[] = {
            // 1. Fused VCMP+VMRS: s0 (2.5) < s1 (5.0) -> LT, and VMRS r4, FPSCR must also see updated FPSCR!
            /* 0  */ 0xEEB40A60u, // vcmp.f32 s0, s1 (2.5 < 5.0 -> N=1,Z=0,C=0,V=0)
            /* 1  */ 0xEEF1FA10u, // vmrs APSR_nzcv, FPSCR (fused!)
            /* 2  */ 0xB3A00001u, // movlt r0, #1 (CSINC branchless!)
            /* 3  */ 0xC3A00063u, // movgt r0, #99 (not taken)
            /* 4  */ 0xEEF14A10u, // vmrs r4, FPSCR (must have N=1 at bit 31!)
            // 2. Branch directly to standalone VMRS (skipping VCMP s0, s3(NaN))!
            //    First clobber APSR with CMP #0, #0 (EQ), then branch straight to VMRS -> must reload LT from step 1!
            /* 5  */ 0xE3500001u, // cmp r0, #1 (Z=1, N=0)
            /* 6  */ 0xEA000000u, // b +0 -> idx 8 (skip idx 7 VCMP, land directly on idx 8 VMRS!)
            /* 7  */ 0xEEB40AE1u, // vcmp.f32 s0, s3 (NaN -> skipped!)
            /* 8  */ 0xEEF1FA10u, // vmrs APSR_nzcv, FPSCR (standalone target -> reloads N=1 from step 1!)
            /* 9  */ 0xB3A01001u, // movlt r1, #1 (must execute!)
            // 3. Fused VCMP NaN -> VS (unordered)!
            /* 10 */ 0xEEB40AE1u, // vcmp.f32 s0, s3 (2.5 vs NaN -> V=1)
            /* 11 */ 0xEEF1FA10u, // vmrs APSR_nzcv, FPSCR
            /* 12 */ 0x63A02001u, // movvs r2, #1
            // 4. Live-carry preservation across TST (MUST NOT drop C preservation when ADC follows!)
            /* 13 */ 0xE3A05000u, // mov r5, #0
            /* 14 */ 0xE2755001u, // rsbs r5, r5, #1 (1 - 0 = 1, C=1!)
            /* 15 */ 0xE3150001u, // tst r5, #1 (Z=0; C=1 MUST survive for ADC!)
            /* 16 */ 0xE2A55000u, // adc r5, r5, #0 (1 + 0 + C(1) = 2!)
            // 5. Dead-flag logical S-ops + immediate logical ops (AND/ORR/EOR/BIC) + shifted-reg ADD + CSEL/CSINV
            /* 17 */ 0xE3A060AAu, // mov r6, #0xAA
            /* 18 */ 0xE206600Fu, // and r6, r6, #0x0F -> 0x0A (logical imm!)
            /* 19 */ 0xE3866050u, // orr r6, r6, #0x50 -> 0x5A
            /* 20 */ 0xE22660FFu, // eor r6, r6, #0xFF -> 0xA5
            /* 21 */ 0xE3C6600Fu, // bic r6, r6, #0x0F -> 0xA0
            /* 22 */ 0xE0866086u, // add r6, r6, r6, lsl #1 -> 0x1E0 (480, single shifted-reg insn!)
            /* 23 */ 0xE3160020u, // tst r6, #0x20 (0x1E0 & 0x20 = 0x20 != 0 -> NE; C/V dead before next CMP!)
            /* 24 */ 0x11A07006u, // movne r7, r6 (CSEL!)
            /* 25 */ 0x11E08007u, // mvnne r8, r7 (CSINV -> ~480!)
            /* 26 */ 0x03A07000u, // moveq r7, #0 (not taken)
            /* 27 */ 0xE3570000u, // cmp r7, #0 (kills all flags!)
            // 6. VFP lane-0 read-only op: vadd.f32 s4, s0, s2 (s0 is lane 0 of q0 -> must NOT clobber s1..s3!)
            /* 28 */ 0xEE302A01u, // vadd.f32 s4, s0, s2 (2.5 + 1.25 = 3.75; s4: vd4=2,D=0; s0: vn4=0,N=0; s2: vm4=1,M=0)
            /* 29 */ 0xE12FFF1Eu, // bx lr
        };
        run_arm32_prog(prog, sizeof prog / 4, &ctx, 0x00400000u);
        assert(ctx.r[0] == 1u);
        assert((ctx.r[4] >> 28) == 0x8u); // N=1, Z=0, C=0, V=0 in FPSCR!
        assert(ctx.r[1] == 1u);           // direct branch to standalone VMRS worked!
        assert(ctx.r[2] == 1u);           // NaN unordered VS worked!
        assert(ctx.r[5] == 2u);           // C=1 preserved across TST for ADC!
        assert(ctx.r[6] == 480u && ctx.r[7] == 480u && ctx.r[8] == ~480u);
        float s_out[5];
        memcpy(s_out, ctx.v, 20);
        assert(s_out[0] == 2.5f && s_out[1] == 5.0f && s_out[2] == 1.25f && isnan(s_out[3]) && s_out[4] == 3.75f);
        printf("PASS test 12 (VCMP+VMRS fusion + branch-to-VMRS, live-carry vs dead-flags, CSEL/CSINC/CSINV, VFP lane-0)\n");
    }

    // Test 13: Pre-compiled HLE signature compiler + fast-int 0..4 arg dispatch (real guest BLX -> HLE -> RAS return!)
    {
        arm32_hle_desc_t d;
        assert(arm32_hle_compile_sig("v:", &d) && (d.flags & ARM32_HLE_F_FAST_INT) && d.nargs == 0 && d.ret_kind == ARM32_HLE_RET_V);
        assert(arm32_hle_compile_sig("i:sPi", &d) && (d.flags & ARM32_HLE_F_FAST_INT) && d.nargs == 3 && d.sext_mask == 1 && d.ptr_mask == 2);
        assert(arm32_hle_compile_sig("l:isPi", &d) && (d.flags & ARM32_HLE_F_FAST_INT) && d.nargs == 4 && d.sext_mask == 2 && d.ptr_mask == 4);
        assert(arm32_hle_compile_sig("v:iiiii", &d) && !(d.flags & ARM32_HLE_F_FAST_INT) && d.nargs == 5 && d.ni == 5);
        assert(arm32_hle_compile_sig("v:iffff", &d) && !(d.flags & ARM32_HLE_F_FAST_INT) && (d.flags & ARM32_HLE_F_ALL_FLOAT) && d.ni == 1 && d.nf == 4);
        assert(arm32_hle_compile_sig("i:PZQ", &d) && (d.flags & ARM32_HLE_F_HAS_OUT) && !(d.flags & ARM32_HLE_F_FAST_INT));
        assert(arm32_hle_compile_sig("v:X", &d) && (d.flags & ARM32_HLE_F_HAS_CLOSE));
        assert(arm32_hle_compile_sig("f:P", &d) && d.ret_kind == ARM32_HLE_RET_F && !(d.flags & ARM32_HLE_F_FAST_INT));
        assert(arm32_hle_compile_sig("d:d", &d) && d.ret_kind == ARM32_HLE_RET_D && d.nf == 1 && !(d.flags & ARM32_HLE_F_ALL_FLOAT));
        assert(!arm32_hle_compile_sig("", &d) && !arm32_hle_compile_sig("x:", &d) && !arm32_hle_compile_sig("i:q", &d) && !arm32_hle_compile_sig("i", &d));

        register_test_hle(4, (void *)hle_fn0_ret_i,  "i:");
        register_test_hle(5, (void *)hle_fn1_void_p, "v:P");
        register_test_hle(6, (void *)hle_fn2_sext_i, "i:si");
        register_test_hle(7, (void *)hle_fn3_ret_p,  "P:Pis");
        register_test_hle(8, (void *)hle_fn4_ret_l,  "l:isPi");

        *(uint32_t *)(g_guest32_base + 0x10003000u) = 100u;
        const uint32_t prog[] = {
            0xE92D4800u, // push {r11, lr}
            // slot 4 (0x08000010): i: -> returns 0xCAFEBABE
            0xE300C010u, 0xE340C800u, 0xE12FFF3Cu, // blx slot 4
            0xE1A04000u,                           // mov r4, r0
            // slot 5 (0x08000014): v:P -> *(0x10003000) += 11 (100 -> 111)
            0xE3030000u, 0xE3410000u,              // r0 = 0x10003000
            0xE300C014u, 0xE340C800u, 0xE12FFF3Cu, // blx slot 5
            // slot 6 (0x08000018): i:si -> (-5) + 12 = 7
            0xE3E00004u,                           // mvn r0, #4 (= -5)
            0xE3A0100Cu,                           // mov r1, #12
            0xE300C018u, 0xE340C800u, 0xE12FFF3Cu, // blx slot 6
            0xE1A05000u,                           // mov r5, r0 (= 7)
            // slot 7 (0x0800001C): P:Pis -> (uint32_t*)0x10003000 + 3 + (-1) = 0x10003008
            0xE3030000u, 0xE3410000u,              // r0 = 0x10003000
            0xE3A01003u,                           // r1 = 3
            0xE3E02000u,                           // r2 = -1
            0xE300C01Cu, 0xE340C800u, 0xE12FFF3Cu, // blx slot 7
            0xE1A06000u,                           // mov r6, r0 (= 0x10003008)
            // slot 8 (0x08000020): l:isPi -> lo = *(0x10003000)(111) + 9 = 120, hi = 20 + (-3) = 17
            0xE3A00014u,                           // r0 = 20
            0xE3E01002u,                           // r1 = -3
            0xE3032000u, 0xE3412000u,              // r2 = 0x10003000
            0xE3A03009u,                           // r3 = 9
            0xE300C020u, 0xE340C800u, 0xE12FFF3Cu, // blx slot 8
            0xE8BD8800u,                           // pop {r11, pc}
        };
        arm32_ctx_t ctx = {0};
        ctx.r[13] = 0x10080000u;
        run_arm32_prog(prog, sizeof prog / 4, &ctx, 0x00400000u);
        assert(ctx.r[4] == 0xCAFEBABEu);
        assert(*(uint32_t *)(g_guest32_base + 0x10003000u) == 111u);
        assert(ctx.r[5] == 7u);
        assert(ctx.r[6] == 0x10003008u);
        assert(ctx.r[0] == 120u && ctx.r[1] == 17u);
        assert(ctx.r[13] == 0x10080000u);
        printf("PASS test 13 (pre-compiled HLE signature compiler + 0..4 arg fast-int dispatch)\n");
    }

    // Timing microbenchmark: tight Thumb call/return loop + Thumb dense O(1) indirect BX loop
    {
        const uint32_t iters = 200000u;
        const uint32_t thumb_call_prog[] = {
            0xE92D4010u, 0xFA000001u, 0xE8BD8010u, 0xE1A00000u,
            0, 0, 0, 0, 0, 0,
            0xE2800002u, 0xE12FFF1Eu,
        };
        const uint32_t thumb_call_recs[][4] = {
            { 16, 0, 0, 0xE92D4010u }, // push {r4, lr}
            { 18, 2, 4, 35u },         // bl thumb_leaf (34|1)
            { 22, 2, 4, 40u },         // blx arm_leaf (40)
            { 26, 0, 0, 0xE2511001u }, // subs r1, r1, #1
            { 28, 1, 1, 19u },         // bne 18|1
            { 30, 0, 0, 0xE8BD8010u }, // pop {r4, pc}
            { 34, 0, 0, 0xE2900001u }, // thumb_leaf: adds r0, r0, #1
            { 36, 0, 0, 0xE12FFF1Eu }, // bx lr
        };
        arm32_ctx_t ctx = {0};
        ctx.r[1] = iters;
        ctx.r[13] = 0x10080000u;
        g_resolve_slow_count = 0;
        double dt_call = run_arm32_prog_ex(thumb_call_prog, sizeof thumb_call_prog / 4, thumb_call_recs, 8, 1, &ctx, 0x00400000u);
        assert(ctx.r[0] == iters * 3u && g_resolve_slow_count == 0);

        const uint32_t thumb_bx_prog[] = {
            0xE92D4010u, 0xE300202Bu, 0xE3402040u, 0xE3003025u,
            0xE3403040u, 0xFA000001u, 0xE8BD8010u, 0xE1A00000u,
            0, 0, 0, 0, 0, 0,
        };
        const uint32_t thumb_bx_recs[][4] = {
            { 32, 0, 0, 0xE92D4010u }, // push {r4, lr}
            { 34, 0, 0, 0xE12FFF12u }, // bx r2 -> 42|1
            { 36, 0, 0, 0xE2511001u }, // subs r1, r1, #1
            { 38, 1, 1, 35u },         // bne 34|1
            { 40, 0, 0, 0xE8BD8010u }, // pop {r4, pc}
            { 42, 0, 0, 0xE2900001u }, // adds r0, r0, #1
            { 44, 0, 0, 0xE12FFF13u }, // bx r3 -> 36|1
        };
        memset(&ctx, 0, sizeof ctx);
        ctx.r[1] = iters;
        ctx.r[13] = 0x10080000u;
        g_resolve_slow_count = 0;
        double dt_bx = run_arm32_prog_ex(thumb_bx_prog, sizeof thumb_bx_prog / 4, thumb_bx_recs, 7, 1, &ctx, 0x00400000u);
        assert(ctx.r[0] == iters && g_resolve_slow_count == 0);
        printf("BENCH (%uk iters): Thumb call/ret=%.2f ms (%.2f ns/iter), Thumb dense BX=%.2f ms (%.2f ns/iter), slow=0\n",
               iters / 1000u, dt_call, dt_call * 1e6 / iters, dt_bx, dt_bx * 1e6 / iters);
    }
    printf("ALL ARM32 TRANSLATOR HARDWARE TESTS PASSED!\n");
    return 0;
}
