// Exercise production build gates and frame-limit writes against sparse synthetic module memory; Unreal's rows come from the console variables the rewriter names in main's fixups,
// a target frame rate the game steps by from the field it names there (FPS_TARGET_PTR, FPS_TARGET_FIELD), Unreal's fixed frame rate on GEngine (UE_FIXED_RATE_PTR / _FIELD), and
// Unity's targetFrameRate and vSyncCount from its internal-call table (UNITY_*), and Monolith's native interval (MONOLITH_INTERVAL).
#include "../hle.h"
#undef DM_GAME_FPS_MAX
static int test_fps_max = 120;
#define DM_GAME_FPS_MAX test_fps_max
static int test_high = 120;   // what the frame step's hold allows (hle_nvn.c)
int nvn_fps_high_now(void) { return test_high; }
#include "../hle_fpslock.c"
#include <assert.h>
#include <math.h>
#include <sys/mman.h>
#include <sys/wait.h>
#include <unistd.h>

static module_t test_modules[1];
module_t *g_mod = test_modules;
int g_nmod;
static int writes;
void dm_guest_write_prepare(void *p, size_t n) { (void)p; assert(n == 1 || n == 4 || n == 8); writes++; }

// adrp / add of a module offset into register r, at word i of the text (module offsets: the text at 0)
static void cvar(const char *name, uint64_t off) { strcpy(g_mod[0].ue_cvar[g_mod[0].n_ue_cvar].name, name); g_mod[0].ue_cvar[g_mod[0].n_ue_cvar++].off = off; }

static void adrp_add(uint32_t *t, uint32_t i, int r, uint64_t target) {
    int64_t imm = (int64_t)((target & ~0xfffull) - ((i * 4ull) & ~0xfffull)) >> 12;
    t[i] = 0x90000000u | (uint32_t)(imm & 3) << 29 | (uint32_t)((imm >> 2) & 0x7ffff) << 5 | (uint32_t)r;
    t[i + 1] = 0x91000000u | (uint32_t)(target & 0xfff) << 10 | (uint32_t)r << 5 | (uint32_t)r;
}
static void frostbite_reg(uint8_t *base, uint32_t at, uint64_t ptr_off, int with_enable) {
    uint32_t *t = (uint32_t *)base;
    int64_t imm = (int64_t)((ptr_off & ~0xfffull) - (((at + 1) * 4ull) & ~0xfffull)) >> 12;
    t[at] = with_enable ? (0x39400000u | (0x1f5u << 10) | 8u) : 0xD503201Fu;   // ldrb w8, [x0, #0x1f5] or nop
    t[at + 1] = 0x90000000u | (uint32_t)(imm & 3) << 29 | (uint32_t)((imm >> 2) & 0x7ffff) << 5 | 9u;   // adrp x9, page
    t[at + 2] = 0x6F01F7C1u;   // fmov v1.2d, #30.0
    t[at + 3] = 0xF9400000u | (uint32_t)((ptr_off & 0xfff) >> 3) << 10 | 9u << 5 | 9u;   // ldr x9, [x9, #lo]
    t[at + 4] = 0x3C808000u | 9u << 5 | 1u;   // stur q1, [x9, #8]
}
// A Frostbite main in miniature: the class name and field names in read-only data, the class record and its field list, the static constructor's registration of the
// type info and a reader's settings lookup in the text, the instance cache word and the instance
static uint8_t *frostbite(uint8_t *base, uint8_t *inst) {
    g_mod[0].text_end = 0x1000; g_mod[0].ro_off = 0x2000; g_mod[0].size = 0x13000000;
    uint64_t b = (uint64_t)(uintptr_t)base, rec = 0x3008, fields = 0x3100, rec2 = 0x3058, fields2 = 0x3160, ti = 0x40000, cache = 0x41000;
    static const char names[] = "\0SimulationTimeSettingsX\0SimulationTimeSettings\0ForceSimRate\0MaxSimFps\0GameRenderSettings\0Enable";
    memcpy(base + 0x2000, names, sizeof names);
    uint64_t o_simx = 1, o_sim = o_simx + strlen(names + o_simx) + 1;
    uint64_t o_rate = o_sim + strlen(names + o_sim) + 1, o_max = o_rate + strlen(names + o_rate) + 1;
    uint64_t o_grs = o_max + strlen(names + o_max) + 1, o_en = o_grs + strlen(names + o_grs) + 1;
    *(uint64_t *)(base + 0x3000) = b + 0x2000 + o_simx;   // a record of another class whose name starts the same
    *(uint64_t *)(base + rec) = b + 0x2000 + o_sim; *(uint64_t *)(base + rec + 0x40) = b + fields;
    *(uint64_t *)(base + fields) = b + 0x2000 + o_max; *(uint32_t *)(base + fields + 0x10) = 0x34;
    *(uint64_t *)(base + fields + 0x20) = b + 0x2000 + o_rate; *(uint32_t *)(base + fields + 0x30) = 0x38;
    *(uint64_t *)(base + rec2) = b + 0x2000 + o_grs; *(uint64_t *)(base + rec2 + 0x40) = b + fields2;
    *(uint64_t *)(base + fields2) = b + 0x2000 + o_en; *(uint32_t *)(base + fields2 + 0x10) = 0x1f5;
    uint32_t *t = (uint32_t *)base;
    adrp_add(t, 100, 19, ti); adrp_add(t, 102, 8, rec); t[104] = 0xF9000000u | 19 << 5 | 8;   // str x8, [x19]
    adrp_add(t, 200, 2, 0x42000);   // another word in x2 well before the lookup
    adrp_add(t, 220, 1, ti); adrp_add(t, 222, 2, cache); t[224] = 0x94000000u;   // bl
    *(uint64_t *)(inst + 8) = b + ti; *(uint64_t *)(base + cache) = (uint64_t)(uintptr_t)inst;
    return inst;
}

static void check_frostbite_indirect(uint8_t *base, int which) {
    uint32_t *t = (uint32_t *)base;
    uint8_t inst[64] = {0};
    frostbite(base, inst);
    memset(t + 100, 0, 5 * sizeof *t);   // the constructor has already registered the type
    g_mod[0].data_off = 0x40000;
    *(uintptr_t *)(base + 0x40000) = (uintptr_t)(base + (which == 78 ? 0x3058 : 0x3008));
    *(uintptr_t *)(base + 0x42018) = (uintptr_t)(base + 0x40000);
    for (int i = 300; i <= 320; i += 20) {
        adrp_add(t, i, 1, 0x42018);
        t[i + 1] = 0xf9400108u;   // ldr x8, [x8]
        adrp_add(t, i + 2, 2, which == 79 && i == 320 ? 0x41008 : 0x41000);
        int j = i + 4;
        if (i == 300) t[j++] = 0xf9400100u;   // ldr x0, [x8]
        t[j++] = 0xf9400c21u;   // ldr x1, [x1, #0x18]
        t[j] = 0x94000000u;
    }
    if (which == 80) *(uintptr_t *)(inst + 8) = 0;
    *(float *)(inst + 0x34) = 30;
    *(int32_t *)(inst + 0x38) = 30;
    if (which == 77) setenv("DM_FPS_TARGET", "0", 1);
    assert(dm_fps_lock_engine() == (which != 78 && which != 79));
    dm_fps_lock_tick(); dm_fps_lock_tick();
    int want = which == 76 ? 60 : 30;
    assert(*(float *)(inst + 0x34) == want && *(int32_t *)(inst + 0x38) == want);
    assert(writes == (which == 76 ? 2 : 0));
}

static void frostbite_inline_lookup(uint32_t *t, uint32_t i, uint64_t registry) {
    adrp_add(t, i - 7, 8, registry);
    t[i - 5] = 0xb9400016u;   // another load between materializing and reading the registry slot
    t[i - 4] = 0xf9400117u;   // ldr x23, [x8]
    t[i - 3] = 0x910202f4u;   // add x20, x23, #0x80
    t[i - 2] = 0xaa1403e0u;   // mov x0, x20
    t[i - 1] = 0x94000000u;   // bl (registry lock)
    adrp_add(t, i, 10, 0x40000);
    t[i + 2] = 0xb94102e9u;   // ldr w9, [x23, #0x100]
    t[i + 3] = 0x9ac90948u;   // udiv x8, x10, x9
    t[i + 4] = 0xf9407eebu;   // ldr x11, [x23, #0xf8]
    t[i + 5] = 0x9b09a908u;   // msub x8, x8, x9, x10
    t[i + 6] = 0xf8687968u;   // ldr x8, [x11, x8, lsl #3]
}

static void check_frostbite_inline(uint8_t *base, int which) {
    uint64_t b = (uint64_t)(uintptr_t)base, ti = b + 0x40000;
    uint32_t *t = (uint32_t *)base;
    uint8_t inst[64] = {0};
    frostbite(base, inst);
    memset(t + 100, 0, 5 * sizeof *t);   // no compact registration sequence
    g_mod[0].data_off = 0x40000;
    *(uint64_t *)(base + 0x40000) = b + 0x3008;
    frostbite_inline_lookup(t, 300, 0x42000);
    if (which == 72) frostbite_inline_lookup(t, 320, 0x42008);

    uint64_t object[33] = {0}, buckets[4] = {0}, other[3] = {0}, entry[3] = {ti, (uintptr_t)inst, 0};
    *(uint64_t *)(base + 0x42000) = (uintptr_t)object;
    object[0xf8 / 8] = (uintptr_t)buckets;
    object[0x100 / 8] = 3;
    other[2] = (uintptr_t)entry;
    buckets[ti % 3] = (uintptr_t)other;   // a hash collision, followed by the typed entry
    if (which == 73) *(uint64_t *)(inst + 8) = 0;
    *(float *)(inst + 0x34) = 30;
    *(int32_t *)(inst + 0x38) = 30;

    adrp_add(t, 400, 8, 0x43000);
    t[402] = 0xf9400108u;   // ldr x8, [x8]
    t[403] = 0x5e21d800u;   // scvtf s0, s0
    t[404] = 0x1e201820u;   // fdiv s0, s1, s0
    t[405] = 0x6f01f7c1u;   // fmov v1.2d, #30.0
    t[406] = 0x3c808101u;   // stur q1, [x8, #8]
    t[407] = 0xb869691fu;   // ldr wzr, [x8, x9]
    t[408] = which == 71 ? 0xd503201fu : 0xbc296900u;   // str s0, [x8, x9], or missing step store
    double rates[] = {0, 30, 30};
    *(uint64_t *)(base + 0x43000) = (uintptr_t)rates;

    setenv("DM_FPS_TARGET", which == 70 ? "0" : "60", 1);
    assert(dm_fps_lock_engine() == (which != 71 && which != 72));
    dm_fps_lock_tick(); dm_fps_lock_tick();
    int simulation = which == 69, regulator = which == 69 || which == 73;
    assert(*(float *)(inst + 0x34) == (simulation ? 60 : 30) && *(int32_t *)(inst + 0x38) == (simulation ? 60 : 30));
    assert(rates[1] == (regulator ? 60 : 30) && rates[2] == rates[1]);
    assert(writes == 2 * (simulation + regulator));
}

static void check(int which) {
    size_t len = 0x13000000;
    uint8_t *base = mmap(NULL, len, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
    assert(base != MAP_FAILED);
    g_nmod = 1; strcpy(g_mod[0].name, "main"); g_mod[0].base = base;
    strcpy(g_mod[0].build_id, "94ceae325c205c4b9d6f7235552f28fd");
    setenv("DM_FPS_TARGET", which == 27 ? "0" : which == 26 ? "120" : which >= 25 ? "60" : which == 22 || which == 24 ? "60" : which >= 19 ? "120" : which == 1 || which == 10 || which == 18 ? "30" : which == 2 || which == 11 ? "0" : "60", 1);
    if (which >= 30) setenv("DM_FPS_TARGET", which == 31 || which == 34 ? "30" : which == 32 ? "0" : "60", 1);
    if (which == 20) test_fps_max = 60;
    int32_t *unity = (int32_t *)(base + 0x4afc868);
    *unity = which == 1 ? 60 : which == 4 ? -1 : which == 5 ? 0 : 30;
    uint8_t object[0x500] = {0};
    float *f = NULL; int32_t *sync = NULL;
    if (which <= 5 && which != 3) g_mod[0].unity_target_fps = 0x4afc868;   // 0 to 5: Unity's targetFrameRate where the rewriter found it (Pokémon Brilliant Diamond 1.3.0); 3: nothing found
    if (which >= 106) {
        // 106..111: Dragon Engine uint32 FPS mode enum (1=120, 2=90, 3=60, 4=30 fps, guard 1..4):
        // 106 = 60 fps (4 -> 3, re-applied if reset to 4); 107 = 30 fps (3 -> 4);
        // 108 = 120 fps (4 -> 1, follows hold 60 -> 3 and 120 -> 1); 109 = 0 (untouched);
        // 110 = invalid (0 or 5) untouched; 111 = out-of-range offset ignored.
        g_mod[0].data_off = 0x6000; g_mod[0].guest_size = len;
        g_mod[0].dragon_fps_mode = which == 111 ? len : 0x6040;
        uint32_t *m = (uint32_t *)(base + 0x6040);
        m[-1] = 0x55555555u; m[1] = 0xaaaaaaaau;
        *m = which == 107 ? 3u : which == 110 ? 5u : 4u;
        if (which == 107) setenv("DM_FPS_TARGET", "30", 1);
        else if (which == 108) setenv("DM_FPS_TARGET", "120", 1);
        else if (which == 109) setenv("DM_FPS_TARGET", "0", 1);
        else setenv("DM_FPS_TARGET", "60", 1);
        assert(dm_fps_lock_engine() == (which != 111));
        dm_fps_lock_tick(); dm_fps_lock_tick();
        if (which == 106) {
            assert(*m == 3u && writes == 1);
            *m = 4u; dm_fps_lock_tick();
            assert(*m == 3u && writes == 2);
        } else if (which == 107) {
            assert(*m == 4u && writes == 1);
        } else if (which == 108) {
            assert(*m == 1u && writes == 1);
            test_high = 60; dm_fps_lock_tick(); assert(*m == 3u && writes == 2);
            test_high = 120; dm_fps_lock_tick(); assert(*m == 1u && writes == 3);
        } else if (which == 109 || which == 111) {
            assert(*m == 4u && writes == 0);
        } else {
            assert(*m == 5u && writes == 0);
            *m = 0u; dm_fps_lock_tick();
            assert(*m == 0u && writes == 0);
        }
        assert(m[-1] == 0x55555555u && m[1] == 0xaaaaaaaau);
        munmap(base, len); return;
    }
    if (which >= 102) {
        // 102..105: Frostbite out-of-line TypeInfo constructor registration (adrp/add x1 = rec, x0 = ti, bl):
        // 102 = mov x0, x20; 103 = direct adrp/add x0, ti; 104 = wrong record pointer in [ti] rejected; 105 = ambiguous two ti rejected.
        uint32_t *t = (uint32_t *)base;
        uint8_t inst[64] = {0};
        frostbite(base, inst);
        memset(t + 100, 0, 5 * sizeof *t);
        g_mod[0].data_off = 0x40000;
        *(uintptr_t *)(base + 0x40000) = (uintptr_t)(base + (which == 104 ? 0x3058 : 0x3008));
        if (which == 103) {
            adrp_add(t, 100, 0, 0x40000);
            adrp_add(t, 102, 1, 0x3008);
            t[104] = 0x94000000u;   // bl
        } else {
            adrp_add(t, 100, 20, 0x40000);
            adrp_add(t, 102, 1, 0x3008);
            t[104] = 0xaa1403e0u;   // mov x0, x20
            t[105] = 0x52801402u;   // mov w2, #0xa0
            t[106] = 0x94000000u;   // bl
        }
        if (which == 105) {
            *(uintptr_t *)(base + 0x40008) = (uintptr_t)(base + 0x3008);
            adrp_add(t, 120, 20, 0x40008);
            adrp_add(t, 122, 1, 0x3008);
            t[124] = 0xaa1403e0u;   // mov x0, x20
            t[125] = 0x94000000u;   // bl
        }
        *(float *)(inst + 0x34) = 30;
        *(int32_t *)(inst + 0x38) = 30;
        setenv("DM_FPS_TARGET", "60", 1);
        int ok = which == 102 || which == 103;
        assert(dm_fps_lock_engine() == ok);
        dm_fps_lock_tick(); dm_fps_lock_tick();
        assert(*(float *)(inst + 0x34) == (ok ? 60 : 30) && *(int32_t *)(inst + 0x38) == (ok ? 60 : 30));
        assert(writes == (ok ? 2 : 0));
        munmap(base, len); return;
    }
    if (which >= 96) {
        // 96..101: Katana int32 FPS table mode enum (1=30, 2=60, 3=120 fps, guard cur <= 8):
        // 96 = 60 fps (1 -> 2, re-applied if game resets to 1); 97 = 30 fps (2 -> 1);
        // 98 = 120 fps (2 -> 3, follows hold 60 -> 2 and 120 -> 3); 99 = 0 (untouched);
        // 100 = invalid (>8) untouched; 101 = out-of-range offset ignored.
        g_mod[0].data_off = 0x6000; g_mod[0].guest_size = len;
        g_mod[0].fps_mode_i32 = which == 101 ? len : 0x6020;
        int32_t *m = (int32_t *)(base + 0x6020);
        m[-1] = 0x55555555; m[1] = (int32_t)0xaaaaaaaa;
        *m = which == 96 ? 1 : which == 100 ? 9 : 2;
        if (which == 97) setenv("DM_FPS_TARGET", "30", 1);
        else if (which == 98) setenv("DM_FPS_TARGET", "120", 1);
        else if (which == 99) setenv("DM_FPS_TARGET", "0", 1);
        else setenv("DM_FPS_TARGET", "60", 1);
        assert(dm_fps_lock_engine() == (which != 101));
        dm_fps_lock_tick(); dm_fps_lock_tick();
        if (which == 96) {
            assert(*m == 2 && writes == 1);
            *m = 1; dm_fps_lock_tick();
            assert(*m == 2 && writes == 2);
        } else if (which == 97) {
            assert(*m == 1 && writes == 1);
        } else if (which == 98) {
            assert(*m == 3 && writes == 1);
            test_high = 60; dm_fps_lock_tick(); assert(*m == 2 && writes == 2);
            test_high = 120; dm_fps_lock_tick(); assert(*m == 3 && writes == 3);
        } else if (which == 99 || which == 101) {
            assert(*m == 2 && writes == 0);
        } else {
            assert(*m == 9 && writes == 0);
        }
        assert(m[-1] == 0x55555555 && m[1] == (int32_t)0xaaaaaaaa);
        munmap(base, len); return;
    }
    if (which >= 91) {
        // 91..95: CryEngine sys_MaxFPS (int32) + Saber render-thread minimum period (float s, CAP_SECS_F32):
        // 91 = 60 fps (30 -> 60, 0.022 -> 16.167 ms; re-applies if cutscene resets sys_MaxFPS to 30);
        // 92 = 30 fps (30 stays 30, 0.022 <= 33.333 ms untouched; 60 -> 30);
        // 93 = 0 (leaves both untouched); 94 = pre-init (-1 / 0.0) untouched until initialized;
        // 95 = out-of-range offsets ignored.
        g_mod[0].data_off = 0x6000; g_mod[0].guest_size = len;
        g_mod[0].cry_maxfps = which == 95 ? len : 0x6100;
        g_mod[0].cry_render_period = which == 95 ? len + 4 : 0x6200;
        int32_t *mx = (int32_t *)(base + 0x6100);
        float *per = (float *)(base + 0x6200);
        *mx = which == 94 ? -1 : which == 92 ? 60 : 30;
        *per = which == 94 ? 0.0f : 0.022f;
        if (which == 92) setenv("DM_FPS_TARGET", "30", 1);
        else if (which == 93) setenv("DM_FPS_TARGET", "0", 1);
        else setenv("DM_FPS_TARGET", "60", 1);
        assert(dm_fps_lock_engine() == (which != 95));
        dm_fps_lock_tick(); dm_fps_lock_tick();
        if (which == 91) {
            assert(*mx == 60 && fabsf(*per - ms_want(60) * 1e-3f) < 1e-6f && writes == 2);
            *mx = 30; dm_fps_lock_tick();
            assert(*mx == 60 && writes == 3);
        } else if (which == 92) {
            assert(*mx == 30 && fabsf(*per - 0.022f) < 1e-6f && writes == 1);
        } else if (which == 93 || which == 95) {
            assert(*mx == 30 && fabsf(*per - 0.022f) < 1e-6f && writes == 0);
        } else {
            assert(*mx == -1 && *per == 0.0f && writes == 0);
            *mx = 30; *per = 0.022f; dm_fps_lock_tick();
            assert(*mx == 60 && fabsf(*per - ms_want(60) * 1e-3f) < 1e-6f && writes == 2);
        }
        munmap(base, len); return;
    }
    if (which >= 85) {
        // 85..90: Katana MaxFPSType uint8 enum (0=30, 1=60, 2=120 fps):
        // 85 = 60 fps (0 -> 1, re-applied if game resets to 0); 86 = 30 fps (1 -> 0);
        // 87 = 120 fps (0 -> 2); 88 = 0 (leaves game's 0 intact);
        // 89 = invalid byte (>2) left untouched; 90 = out-of-range offset ignored.
        g_mod[0].data_off = 0x6000; g_mod[0].guest_size = len;
        g_mod[0].fps_mode_u8 = which == 90 ? len : 0x6018;
        uint8_t *m = base + 0x6018;
        m[-1] = 0x55; m[1] = 0xaa;
        *m = which == 86 ? 1 : which == 89 ? 3 : 0;
        if (which == 86) setenv("DM_FPS_TARGET", "30", 1);
        else if (which == 87) setenv("DM_FPS_TARGET", "120", 1);
        else if (which == 88) setenv("DM_FPS_TARGET", "0", 1);
        else setenv("DM_FPS_TARGET", "60", 1);
        assert(dm_fps_lock_engine() == (which != 90));
        dm_fps_lock_tick(); dm_fps_lock_tick();
        if (which == 85) {
            assert(*m == 1 && writes == 1);
            *m = 0; dm_fps_lock_tick();
            assert(*m == 1 && writes == 2);
        } else if (which == 86) {
            assert(*m == 0 && writes == 1);
        } else if (which == 87) {
            assert(*m == 2 && writes == 1);
        } else if (which == 88 || which == 90) {
            assert(*m == 0 && writes == 0);
        } else {
            assert(*m == 3 && writes == 0);
        }
        assert(m[-1] == 0x55 && m[1] == 0xaa);
        munmap(base, len); return;
    }
    if (which >= 81) {
        // 81..84: Anvil-style float target with 2 copies (active + backup) and <40 fps low-rate flag:
        // 81 = 60 fps (writes both floats + clears low-rate flag to 0); 82 = 30 fps (writes both floats + sets flag to 1);
        // 83 = 0 (leaves game's 30 fps & flag intact); 84 = out-of-range flag ignored safely.
        g_mod[0].data_off = 0x6000; g_mod[0].guest_size = len;
        g_mod[0].fps_target_ptr = 0x6000; g_mod[0].fps_target_field = 0x98;
        g_mod[0].fps_target_f32 = 1; g_mod[0].fps_target_copies = 2;
        g_mod[0].fps_low_rate_flag = which == 84 ? len : 0x6019;
        *(uintptr_t *)(base + 0x6000) = (uintptr_t)object;
        float *rate = (float *)(object + 0x98);
        uint8_t *lrf = base + 0x6019;
        lrf[-1] = 0x55; lrf[1] = 0xaa;
        rate[0] = which == 82 ? 60.0f : 30.0f;
        rate[1] = which == 82 ? 60.0f : 30.0f;
        *lrf = which == 82 ? 0 : 1;
        if (which == 82) setenv("DM_FPS_TARGET", "30", 1);
        else if (which == 83) setenv("DM_FPS_TARGET", "0", 1);
        else setenv("DM_FPS_TARGET", "60", 1);
        assert(dm_fps_lock_engine() == 1);
        dm_fps_lock_tick(); dm_fps_lock_tick();
        if (which == 81) {
            assert(rate[0] == 60.0f && rate[1] == 60.0f && *lrf == 0 && writes == 3);
            rate[0] = 30.0f; *lrf = 1;
            dm_fps_lock_tick();
            assert(rate[0] == 60.0f && rate[1] == 60.0f && *lrf == 0 && writes == 5);
        } else if (which == 82) {
            assert(rate[0] == 30.0f && rate[1] == 30.0f && *lrf == 1 && writes == 3);
        } else if (which == 83) {
            assert(rate[0] == 30.0f && rate[1] == 30.0f && *lrf == 1 && writes == 0);
        } else {
            assert(rate[0] == 60.0f && rate[1] == 60.0f && *lrf == 1 && writes == 2);
        }
        assert(lrf[-1] == 0x55 && lrf[1] == 0xaa);
        munmap(base, len); return;
    }
    if (which >= 76) {
        check_frostbite_indirect(base, which);
        munmap(base, len); return;
    }
    if (which >= 74) {
        uint8_t crit_obj[0x200] = {0};
        g_mod[0].ro_off = 0x1000000; g_mod[0].data_off = which == 75 ? 0x1500000 : 0xe00000; g_mod[0].guest_size = len;
        if (which == 75) {
            g_mod[0].nlg_limit_ms = 0x1600000;   // outside rodata [ro_off, data_off)
            assert(dm_fps_lock_engine() == 0);
            dm_fps_lock_tick();
            assert(writes == 0);
            munmap(base, len); return;
        }
        g_mod[0].criterion_mode_off = 0xf0043c;
        g_mod[0].criterion_step_ptr = 0xeffc60;
        g_mod[0].criterion_ticks_off = 0x118;
        *(uintptr_t *)(base + 0xeffc60) = (uintptr_t)crit_obj;
        *(uint32_t *)(base + 0xf0043c) = 0;
        *(uint32_t *)(crit_obj + 0x120) = 640000;
        *(uint32_t *)(crit_obj + 0x118) = 64000;
        *(float *)(crit_obj + 0x30) = 1.0f / 30.0f;
        *(float *)(crit_obj + 0x50) = 1.0f / 30.0f;
        setenv("DM_FPS_TARGET", "60", 1);
        assert(dm_fps_lock_engine() == 1);
        dm_fps_lock_tick();
        assert(*(uint32_t *)(base + 0xf0043c) == 1);
        assert(*(uint32_t *)(crit_obj + 0x120) == 320000);
        assert(*(uint32_t *)(crit_obj + 0x118) == 32000);
        assert(fabsf(*(float *)(crit_obj + 0x30) - 1.0f / 60.0f) < 1e-6f);
        assert(fabsf(*(float *)(crit_obj + 0x50) - 1.0f / 60.0f) < 1e-6f);
        assert(writes == 5);
        munmap(base, len); return;
    }
    if (which >= 69) {
        check_frostbite_inline(base, which);
        munmap(base, len); return;
    }
    if (which >= 67) {
        // 67: DM_FPS_TARGET=0 with verified fresh-stamp waiter clears period at native vSyncCount 1,
        // leaves native vSyncCount 2 untouched, and clears again if the game returns to 1.
        // 68: DM_FPS_TARGET=0 without verified fresh-stamp waiter leaves period untouched at vSyncCount 1.
        sync = (int32_t *)(base + 0x6000);
        f = (float *)(base + 0x6010);
        g_mod[0].unity_nvn_count = 0x6000; g_mod[0].unity_nvn_period = 0x6010;
        g_mod[0].unity_nvn_single_vblank = which == 67;
        setenv("DM_FPS_TARGET", "0", 1);
        *sync = 1; *f = 1.0f / 60.0f;
        assert(dm_fps_lock_engine() == 1);
        dm_fps_lock_tick();
        if (which == 67) {
            assert(*sync == 1 && *f == 0.0f && writes == 1);
            dm_fps_lock_tick(); assert(writes == 1);
            *sync = 2; *f = 2.0f / 60.0f;
            dm_fps_lock_tick(); assert(*sync == 2 && *f == 2.0f / 60.0f && writes == 1);
            *sync = 1; *f = 1.0f / 60.0f;
            dm_fps_lock_tick(); assert(*sync == 1 && *f == 0.0f && writes == 2);
        } else {
            assert(*sync == 1 && *f == 1.0f / 60.0f && writes == 0);
        }
        munmap(base, len); return;
    }
    if (which >= 62) {
        // 62: 60 fps writes ms_want(60)*1e-3 to all 10 slots; 63: 30 fps writes 1/30; 64: 0 leaves untouched;
        // 65: out-of-range table (past data_off) rejected; 66: count > 32 rejected
        g_mod[0].ro_off = 0x4000; g_mod[0].data_off = 0x6000; g_mod[0].guest_size = len;
        g_mod[0].fromsoft_flipper_table = which == 65 ? 0x6000 : 0x4100;
        g_mod[0].fromsoft_flipper_count = which == 66 ? 33 : 10;
        if (which == 62) setenv("DM_FPS_TARGET", "60", 1);
        else if (which == 63) setenv("DM_FPS_TARGET", "30", 1);
        else if (which == 64) setenv("DM_FPS_TARGET", "0", 1);
        else setenv("DM_FPS_TARGET", "60", 1);
        float orig[10] = { 1.0f / 30, 1.0f / 60, 0.025f, 0.025f, 0.025f, 0.025f, 0.025f, 0.025f, 1.0f / 120, 0.025f };
        float *tbl = (float *)(base + 0x4100);
        memcpy(tbl, orig, sizeof orig);
        assert(dm_fps_lock_engine() == (which < 65));
        dm_fps_lock_tick(); dm_fps_lock_tick();
        if (which == 62) {
            float want = (1000.0f / 60.0f - 0.5f) * 1e-3f;
            for (int k = 0; k < 10; k++) assert(fabsf(tbl[k] - want) < 1e-6f);
            assert(writes == 10);
        } else if (which == 63) {
            for (int k = 0; k < 10; k++) assert(fabsf(tbl[k] - 1.0f / 30.0f) < 1e-6f);
            assert(writes == 9);   // slot 0 was already 1/30
        } else {
            for (int k = 0; k < 10; k++) assert(tbl[k] == orig[k]);
            assert(writes == 0);
        }
        munmap(base, len); return;
    }
    if (which >= 58) {
        uint8_t *skip = base + 0x6010;
        skip[-1] = 0x91; skip[1] = 0x37;
        g_mod[0].data_off = 0x6000; g_mod[0].guest_size = len;
        g_mod[0].fps_target_ptr = 0x6000; g_mod[0].fps_target_field = 0xa0;
        g_mod[0].fps_target_f32 = 1;
        g_mod[0].lanoire_render_skip = which == 60 ? len : 0x6010;
        if (which == 59) setenv("DM_FPS_TARGET", "30", 1);
        if (which == 61) setenv("DM_FPS_TARGET", "0", 1);
        f = (float *)(object + 0xa0); *f = 59.94f;
        assert(dm_fps_lock_engine() == (which != 60));
        dm_fps_lock_tick();
        assert(*f == 59.94f && *skip == 0 && writes == 0);   // no engine object yet
        *(uintptr_t *)(base + 0x6000) = (uintptr_t)object;
        dm_fps_lock_tick(); dm_fps_lock_tick();
        if (which == 58) {
            assert(fabsf(*f - 119.88f) < 0.001f && *skip == 1 && writes == 2);
            *f = 59.94f; *skip = 0;
            dm_fps_lock_tick();
            assert(fabsf(*f - 119.88f) < 0.001f && *skip == 1 && writes == 4);
        } else assert(*f == 59.94f && *skip == 0 && writes == 0);
        assert(skip[-1] == 0x91 && skip[1] == 0x37);
        munmap(base, len); return;
    } else if (which >= 50) {
        uint8_t *interval = base + 0x6001;
        interval[-1] = 0x91; interval[1] = 0x37;
        *interval = which == 51 ? 1 : which == 53 ? 0 : which == 54 ? 3 : 2;
        g_mod[0].data_off = which == 56 ? 0x6002 : 0x6000;
        g_mod[0].guest_size = which == 55 ? 0x6001 : which == 57 ? (1ull << 32) + len : len;
        g_mod[0].fps_interval_u8 = which == 57 ? (1ull << 32) + 0x6001 : 0x6001;
        if (which == 51) setenv("DM_FPS_TARGET", "30", 1);
        if (which == 52) setenv("DM_FPS_TARGET", "0", 1);
        uint8_t want = which == 50 ? 1 : which == 53 ? 0 : which == 54 ? 3 : 2;
        assert(dm_fps_lock_engine() == (which < 55));
        dm_fps_lock_tick(); dm_fps_lock_tick();
        assert(*interval == want && writes == (which == 50 || which == 51));
        assert(interval[-1] == 0x91 && interval[1] == 0x37);
        if (which == 50) {
            *interval = 2;
            dm_fps_lock_tick();
            assert(*interval == 1 && writes == 2);
        }
        munmap(base, len); return;
    } else if (which >= 30 && which <= 37) {   // any build with the engine-derived interval: its adjacent previous value belongs to the engine
        g_mod[0].monolith_interval = 0x6000;
        sync = (int32_t *)(base + 0x6000);
        sync[0] = which == 31 ? 1 : which == 33 || which == 34 ? 0 : which == 35 ? -1 : which == 36 ? 5 : 2;
        sync[1] = 17;
        if (which == 37) g_mod[0].native_fps_blocked = 1;
    } else if (which == 38 || which == 39) {   // Frostbite regulator negative cases: ambiguous (38) and missing GameRenderSettings.Enable guard (39)
        strcpy(g_mod[0].build_id, "0123456789abcdef0123456789abcdef");
        frostbite(base, object + 0x100);
        *(float *)(object + 0x134) = 30; *(int32_t *)(object + 0x138) = 30;
        frostbite_reg(base, 300, 0xda5d0f8, which == 38);
        if (which == 38) frostbite_reg(base, 320, 0xda5d100, 1);
        *(uintptr_t *)(base + 0xda5d0f8) = (uintptr_t)object;
        double *d = (double *)(object + 8); d[0] = d[1] = 30;
    } else if (which == 6) {
        g_mod[0].fps_target_ptr = 0x1295b3f0; g_mod[0].fps_target_field = 0x434; g_mod[0].fps_target_f32 = 1;
        *(uintptr_t *)(base + 0x1295b3f0) = (uintptr_t)object;
        f = (float *)(object + 0x434); *f = 30;
    } else if (which == 7) {
        g_mod[0].ro_off = 0x1000000; g_mod[0].data_off = 0x1500000; g_mod[0].nlg_limit_ms = 0x13c94dc;
        f = (float *)(base + 0x13c94dc); *f = 1000.0f / 30;
    } else if (which == 8) {   // Octopath Traveler 0: the frame limit and the present interval, and a variable the host does not write
        strcpy(g_mod[0].build_id, "0123456789abcdef0123456789abcdef");
        cvar("r.Streaming.PoolSize", 0x7c71608); cvar(DM_GAME_UE_FPS_CVAR, 0x7c738d0); cvar("rhi.SyncInterval", 0x7b32690);
        *(uintptr_t *)(base + 0x7c738d0 + 0x10) = (uintptr_t)object;
        *(uintptr_t *)(base + 0x7b32690 + 0x10) = (uintptr_t)(object + 16);
        f = (float *)object; f[0] = f[1] = 30;
        sync = (int32_t *)(object + 16); sync[0] = sync[1] = 2;
    } else if (which == 14) {   // Frostbite frame regulator found dynamically on any build alongside SimulationTimeSettings; a front-patch module, the regulator's global in its .bss
        strcpy(g_mod[0].build_id, "0123456789abcdef0123456789abcdef");
        frostbite(base, object + 0x100); g_mod[0].file_image_len = 0x44000;
        *(float *)(object + 0x134) = 30; *(int32_t *)(object + 0x138) = 30;
        frostbite_reg(base, 300, 0xda5d0f8, 1);
        *(uintptr_t *)(base + 0xda5d0f8) = (uintptr_t)object;
        double *d = (double *)(object + 8); d[0] = d[1] = 30;
    } else if (which == 15 || which == 16) {
        strcpy(g_mod[0].build_id, "0123456789abcdef0123456789abcdef");
        frostbite(base, object);
        *(float *)(object + 0x34) = 30; *(int32_t *)(object + 0x38) = 30;
        if (which == 16) *(uint64_t *)(object + 8) = 0;   // the cache word holds something else
    } else if (which == 21) {   // Unreal at 120: the frame limit follows, and the present interval stays one vsync (60 / 120 is no interval)
        strcpy(g_mod[0].build_id, "0123456789abcdef0123456789abcdef");
        cvar(DM_GAME_UE_FPS_CVAR, 0x7c738d0); cvar("rhi.SyncInterval", 0x7b32690);
        *(uintptr_t *)(base + 0x7c738d0 + 0x10) = (uintptr_t)object;
        *(uintptr_t *)(base + 0x7b32690 + 0x10) = (uintptr_t)(object + 16);
        f = (float *)object; f[0] = f[1] = 30;
        sync = (int32_t *)(object + 16); sync[0] = sync[1] = 2;
    } else if (which == 22 || which == 23 || which == 24) {   // DRAGON BALL: Sparking! ZERO: GEngine->FixedFrameRate (+0x9c8), which the Switch frame pace sets to 30, and the present interval;
        // bUseFixedFrameRate (bit 0x40 of +0x9c4) set, except in 24 (an engine stepping by the time that passed, Princess Peach: Showtime!)
        strcpy(g_mod[0].build_id, "0123456789abcdef0123456789abcdef");
        cvar(DM_GAME_UE_FPS_CVAR, 0x7c738d0); cvar("rhi.SyncInterval", 0x7b32690);   // t.MaxFPS registered but never set: 0 stays
        *(uintptr_t *)(base + 0x7b32690 + 0x10) = (uintptr_t)(object + 16);
        sync = (int32_t *)(object + 16); sync[0] = sync[1] = 2;
        g_mod[0].ue_fixed_ptr = 0x9aefa30; g_mod[0].ue_fixed_field = 0x9c8;
        *(uintptr_t *)(base + 0x9aefa30) = (uintptr_t)(object + 0x100) - 0x9c8;   // the engine object, placed so its field at +0x9c8 lands inside object
        f = (float *)(object + 0x100); *f = 30;
        g_mod[0].ue_fixed_flag = 0x9c4 << 8 | 0x40;
        if (which != 24) object[0x100 - 4] = 0x47;   // the flag byte at +0x9c4, bit 0x40 set among others (Pikmin 4: 0x47)
        else object[0x100 - 4] = 0x07;
    } else if (which >= 25 && which <= 29) {   // Unity, at the places the rewriter found through the internal-call table (The Rogue Prince of Persia 1.1.0): vSyncCount in quality
        // level 1 of 0x100-byte levels, set to 2 (0 in 29, where the game paces by targetFrameRate), and targetFrameRate (-1; 60 in 26, 30 in 29); 28: Pokémon Brilliant Diamond's
        // targetFrameRate field (found from code registration, Unity 2019.4), set to 30
        if (which != 28) strcpy(g_mod[0].build_id, "0123456789abcdef0123456789abcdef");
        g_mod[0].unity_target_fps = which == 28 ? 0x4afc868 : 0x8d33de8;
        g_mod[0].unity_qs_ptr = 0x90957d8; g_mod[0].unity_qs_idx = 0x64; g_mod[0].unity_qs_arr = 0x20; g_mod[0].unity_qs_size = 0x100; g_mod[0].unity_qs_vsync = 0x88;
        *(uintptr_t *)(base + 0x90957d8) = (uintptr_t)object;
        *(int32_t *)(object + 0x64) = 1; *(uintptr_t *)(object + 0x20) = (uintptr_t)(object + 0x100);   // two levels from object + 0x100: level 1's count at +0x288
        sync = (int32_t *)(object + 0x100 + 0x100 + 0x88); *sync = which == 29 ? 0 : 2; sync[-0x40] = 3;   // and level 0's, which the host must not touch
        if (which != 28) { int32_t *t = (int32_t *)(base + 0x8d33de8); *t = which == 26 ? 60 : which == 29 ? 30 : -1; }
    } else if (which == 17 || which == 18 || which == 19 || which == 20) {   // Fire Emblem Fortune's Weave: the target the rewriter found, 30 in gameplay (17) or 60 in a menu (18, at DM_FPS_TARGET=30)
        strcpy(g_mod[0].build_id, "0123456789abcdef0123456789abcdef");
        g_mod[0].fps_target_ptr = 0x21e60d8; g_mod[0].fps_target_field = 0x1dc;
        *(uintptr_t *)(base + 0x21e60d8) = (uintptr_t)object;
        *(int32_t *)(object + 0x1dc) = which == 17 ? 30 : 60;
    } else if (which == 40) {
        g_mod[0].fps_target_ptr = 0x6000; g_mod[0].fps_target_field = 0x43c; g_mod[0].fps_target_f32 = 1;
        *(uintptr_t *)(base + 0x6000) = (uintptr_t)object;
        f = (float *)(object + 0x438); f[0] = f[1] = 30;
    } else if (which >= 41) {
        sync = (int32_t *)(base + 0x6000);
        f = (float *)(base + 0x6010);
        g_mod[0].unity_nvn_count = 0x6000;
        if (which != 45) g_mod[0].unity_nvn_period = 0x6010;
        if (which >= 46) g_mod[0].unity_nvn_single_vblank = 1;
        if (which == 42 || which == 47) setenv("DM_FPS_TARGET", "30", 1);
        if (which == 43 || which == 49) setenv("DM_FPS_TARGET", "0", 1);
        *sync = which == 44 || which == 48 ? 0 : which == 42 || which == 47 ? 1 : 2;
        *f = *sync / 60.0f;
    } else if (which >= 9) {   // the present interval alone (UE 4.18's nvn.SyncInterval); 12: a main the rewriter found no variable in
        strcpy(g_mod[0].build_id, "0123456789abcdef0123456789abcdef");
        if (which != 12) cvar("nvn.SyncInterval", 0x8adca10);
        *(uintptr_t *)(base + 0x8adca10 + 0x10) = which == 13 ? 0 : (uintptr_t)object;
        sync = (int32_t *)object; sync[0] = sync[1] = which == 10 ? 1 : 2;
    }
    int engine = which != 3 && which != 12 && which != 37 && which != 45;   // no field found, or a required timing correction missing
    if (which & 1) assert(dm_fps_lock_engine() == engine);   // the graphics layer's present cap may ask before the first present (the acquire)
    dm_fps_lock_tick();
    assert(dm_fps_lock_engine() == engine);
    if (which >= 41) {
        int32_t want = which == 41 || which == 46 ? 1 : which == 44 || which == 48 ? 0 : 2;
        float period = which == 46 ? 0.0f : want / 60.0f;
        int expected_writes = which == 41 || which == 42 || which == 46 || which == 47 ? 2 : 0;
        assert(*sync == want && *f == period && writes == expected_writes);
        dm_fps_lock_tick();
        assert(writes == expected_writes);
        if (which == 41 || which == 46) {
            *sync = 2; *f = 2 / 60.0f;
            dm_fps_lock_tick();
            assert(*sync == want && *f == period && writes == 4);
        }
        munmap(base, len); return;
    }
    if (which == 40) {
        assert(f[0] == 30 && f[1] == 60 && writes == 1);   // MaxFps changes, BaseFps remains the engine's time unit.
        dm_fps_lock_tick(); assert(writes == 1);
        f[1] = 30; dm_fps_lock_tick(); assert(f[0] == 30 && f[1] == 60 && writes == 2);
        munmap(base, len); return;
    }
    if (which >= 30 && which <= 37) {
        assert(sync[1] == 17);   // no fabricated previous-frame state
        if (which == 30 || which == 33) {
            assert(sync[0] == 1 && writes == 1);
            dm_fps_lock_tick(); assert(writes == 1);
            sync[0] = 2; dm_fps_lock_tick(); assert(sync[0] == 1 && writes == 2);
        } else if (which == 31) assert(sync[0] == 2 && writes == 1);
        else if (which == 32) assert(sync[0] == 2 && writes == 0);   // 0 target: the game's own setting
        else if (which == 34) assert(sync[0] == 0 && writes == 0);   // zero interval already means two vsyncs
        else if (which == 37) assert(sync[0] == 2 && writes == 0);   // discovered interval, but no verified camera correction: keep native 30
        else if (which == 35) {
            assert(sync[0] == -1 && writes == 0);   // not initialized yet
            sync[0] = 2; dm_fps_lock_tick(); assert(sync[0] == 1 && writes == 1);
        } else assert(sync[0] == 5 && writes == 0);   // an unexpected value is left alone
        munmap(base, len); return;
    }
    if (which == 19) {   // 120: the target follows the hold, so the game's step stays what the screen shows; the game setting its own 30 again changes nothing
        int32_t *t = (int32_t *)(object + 0x1dc);
        assert(*t == 120);
        test_high = 60; dm_fps_lock_tick(); assert(*t == 60);
        test_high = 120; dm_fps_lock_tick(); assert(*t == 120);
        *t = 30; dm_fps_lock_tick(); assert(*t == 120);
        munmap(base, len); return;
    }
    if (which == 20) { assert(*(int32_t *)(object + 0x1dc) == 60); munmap(base, len); return; }   // a game not checked at 120 runs at 60
    if (which == 22) {   // 60: the fixed rate and the interval; the frame pace setting 30 again (a mode change) is raised again
        assert(*f == 60 && sync[0] == 1 && sync[1] == 1 && writes == 3);
        *f = 30; dm_fps_lock_tick(); assert(*f == 60 && writes == 4);
        munmap(base, len); return;
    }
    if (which == 24) { assert(*f == 30 && sync[0] == 1 && sync[1] == 1 && writes == 2); munmap(base, len); return; }   // flag off: the rate is left, the interval written
    if (which == 23) {   // 120: the fixed rate follows the hold, the interval stays one vsync
        assert(*f == 120 && sync[0] == 1 && sync[1] == 1);
        test_high = 60; dm_fps_lock_tick(); assert(*f == 60);
        test_high = 120; dm_fps_lock_tick(); assert(*f == 120);
        munmap(base, len); return;
    }
    if (which >= 25 && which <= 29) {
        int32_t *t = (int32_t *)(base + 0x8d33de8);
        assert(sync[-0x40] == 3);
        if (which == 25) {   // 60: one vsync; targetFrameRate unset (-1) stays; the game setting 2 again (a scene change) is undone
            assert(*sync == 1 && *t == -1 && writes == 1);
            dm_fps_lock_tick(); assert(writes == 1);
            *sync = 2; dm_fps_lock_tick(); assert(*sync == 1 && writes == 2);
        } else if (which == 26) {   // 120: still one vsync; the target follows the hold
            assert(*sync == 1 && *t == 120);
            test_high = 60; dm_fps_lock_tick(); assert(*sync == 1 && *t == 60);
        } else if (which == 27) assert(*sync == 2 && *t == -1 && writes == 0);   // no target: left as the game sets them, though the engine limit is there
        else if (which == 28) assert(*sync == 1 && *unity == 60 && writes == 2);   // the count and the target, each written once
        else assert(*sync == 0 && *t == 60 && writes == 1);   // 29: a count of 0 is the game's choice to pace by targetFrameRate, which is raised
        munmap(base, len); return;
    }
    if (which == 21) {
        assert(f[0] == 120 && f[1] == 120 && sync[0] == 1 && sync[1] == 1);
        test_high = 60; dm_fps_lock_tick(); assert(f[0] == 60 && f[1] == 60 && sync[0] == 1 && sync[1] == 1);
        munmap(base, len); return;
    }
    if (which == 0) {
        assert(*unity == 60 && writes == 1);
        dm_fps_lock_tick(); assert(writes == 1);
        *unity = 30; dm_fps_lock_tick(); assert(*unity == 60 && writes == 2);
    } else if (which == 1) assert(*unity == 30 && writes == 1);
    else if (which >= 2 && which <= 5) {
        assert(writes == 0);
        assert(*unity == (which == 4 ? -1 : which == 5 ? 0 : 30));
    } else if (which == 6) assert(*f == 60 && writes == 1);
    else if (which == 7) assert(fabsf(*f - (1000.0f / 60 - 0.5f)) < 0.001f && writes == 1);
    else if (which == 8) assert(f[0] == 60 && f[1] == 60 && sync[0] == 1 && sync[1] == 1 && writes == 4);
    else if (which == 9) {
        assert(sync[0] == 1 && sync[1] == 1 && writes == 2);
        dm_fps_lock_tick(); assert(writes == 2);
        sync[0] = sync[1] = 2; dm_fps_lock_tick();
        assert(sync[0] == 1 && sync[1] == 1 && writes == 4);
    } else if (which == 10) assert(sync[0] == 2 && sync[1] == 2 && writes == 2);
    else if (which == 14) {
        double *d = (double *)(object + 8);
        assert(d[0] == 60 && d[1] == 60 && *(float *)(object + 0x134) == 60 && *(int32_t *)(object + 0x138) == 60 && writes == 4);
        d[0] = d[1] = 30; dm_fps_lock_tick();
        assert(d[0] == 60 && d[1] == 60 && writes == 6);
    } else if (which == 38 || which == 39) {
        double *d = (double *)(object + 8);
        assert(d[0] == 30 && d[1] == 30 && *(float *)(object + 0x134) == 60 && *(int32_t *)(object + 0x138) == 60 && writes == 2);
    } else if (which == 15) {
        assert(*(float *)(object + 0x34) == 60 && *(int32_t *)(object + 0x38) == 60 && writes == 2);
        dm_fps_lock_tick(); assert(writes == 2);
        *(int32_t *)(object + 0x38) = 30; dm_fps_lock_tick(); assert(*(int32_t *)(object + 0x38) == 60 && writes == 3);
    } else if (which == 17) {
        int32_t *t = (int32_t *)(object + 0x1dc);
        assert(*t == 60 && writes == 1);
        dm_fps_lock_tick(); assert(writes == 1);
        *t = 30; dm_fps_lock_tick(); assert(*t == 60 && writes == 2);   // the game sets 30 again where gameplay starts
    } else if (which == 18) assert(*(int32_t *)(object + 0x1dc) == 30 && writes == 1);
    else if (which == 16) assert(*(float *)(object + 0x34) == 30 && *(int32_t *)(object + 0x38) == 30 && writes == 0);
    else if (which == 13) {
        assert(sync[0] == 2 && sync[1] == 2 && writes == 0);
        *(uintptr_t *)(base + 0x8adca10 + 0x10) = (uintptr_t)object;
        dm_fps_lock_tick();
        assert(sync[0] == 1 && sync[1] == 1 && writes == 2);
    }
    else assert(sync[0] == 2 && sync[1] == 2 && writes == 0);
    munmap(base, len);
}

// The search for Frostbite's class name stays inside a front-patch module's file image: its .bss is not read (here it cannot be)
static void check_frostbite_bss(void) {
    size_t len = 0x100000; uint8_t *base = mmap(NULL, len, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0); assert(base != MAP_FAILED);
    assert(!mprotect(base + 0x8000, len - 0x8000, PROT_NONE));
    g_nmod = 1; strcpy(g_mod[0].name, "main"); g_mod[0].base = base; g_mod[0].size = len;
    g_mod[0].text_end = 0x1000; g_mod[0].ro_off = 0x4000; g_mod[0].file_image_len = 0x8000;
    fb_find(); assert(!fb.n);
    munmap(base, len);
}

int main(void) {
    pid_t bss = fork(); assert(bss >= 0);
    if (!bss) { check_frostbite_bss(); _exit(0); }
    int bss_status; assert(waitpid(bss, &bss_status, 0) == bss); assert(WIFEXITED(bss_status) && WEXITSTATUS(bss_status) == 0);
    // Each process starts the production one-time initialization with a fresh build and target.
    for (int i = 0; i < 112; i++) {
        pid_t p = fork(); assert(p >= 0);
        if (!p) { check(i); _exit(0); }
        int status; assert(waitpid(p, &status, 0) == p); assert(WIFEXITED(status) && WEXITSTATUS(status) == 0);
    }
    puts("Frame limits: integer/float FPS, milliseconds, vsync copies, build gates, found fields and overrides passed");
}
