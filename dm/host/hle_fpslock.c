// Engine frame limits kept in game memory (FPSLocker's evaluate_write entries): some engines cap their own frame rate with a value the host can raise. The target is the profile's
// fps_target (DM_FPS_TARGET overrides; 0 = leave the game's own limit), the same key that drives Tears of the Kingdom's frame step (loader.c install_fps_state). Called on every present
// (hle_nvn.c); the game sets the values after boot and may set them again, so each is written whenever it differs. Fixed addresses: each row runs only on the main build it was found in (AGENTS.md).
// A target frame rate the game steps by needs no row either: the rewriter finds it by its readers in any build (dm/tools/fps_target.py, main's fixups FPS_TARGET_PTR / FPS_TARGET_FIELD).
// Nor do Unity's Application.targetFrameRate and QualitySettings.vSyncCount: the rewriter finds them through the engine's internal-call table (dm/tools/unity_fps.py, main's fixups UNITY_*).
// Monolith's native interval controls both the wait and simulation's elapsed-time step; monolith_fps.py recognizes reviewed engine implementations and derives its global.
// Unreal Engine needs no row: the rewriter finds its console variables by their registered names in any build (dm/tools/ue_cvar.py, main's fixups UE_CVAR:<name>), and the host writes
// the frame limit, the profile's ue_fps_cvar (t.MaxFPS, or a game's own variable its settings apply to t.MaxFPS: SHIN MEGAMI TENSEI V: Vengeance's Project.FrameRateLimit), and the
// present interval, rhi.SyncInterval (nvn.SyncInterval in UE 4.18's Switch RHI: DRAGON QUEST XI S). Each is a TAutoConsoleVariable whose +0x10 points to its value, the game thread's
// copy then the render thread's. The games' configs set the limit to 30 and the interval to 2 (their notes name the .ini files). An engine with a fixed frame rate (bUseFixedFrameRate) steps
// by and holds to UEngine::FixedFrameRate instead, which the rewriter finds through its reflection entry and GEngine where the engine is made (dm/tools/ue_fixed_rate.py, main's fixups
// UE_FIXED_RATE_PTR / _FIELD / _FLAG): DRAGON BALL: Sparking! ZERO's battles and Pikmin 4. It is written only while the object's bUseFixedFrameRate is set (_FLAG), so an engine stepping by
// the time that passed is left as it is
#include "hle.h"
#include <mach/mach.h>

// What a field holds: the frame rate as a float, double or int32, vsyncs per frame (60 / frame rate) as an int32, or the frame time in milliseconds as a float. Copies: consecutive copies of the
// value (Unreal keeps one for the game thread, one for the render thread). A row with no pointer (ptr_off 0) has its field at main + field: a constant in main's read-only data, which the loader
// leaves writable (the image's data block on iOS too, loader.c map_image).
// At 60 a frame time gets MS_MARGIN less than the vsync: such a limiter counts from the frame's start, and the work after it (the GPU fence wait, the next frame's start) adds to the
// period, so frames at exactly 16.667 ms came 0.11 ms late each on the Mac (59.6 fps, every 150th frame shown two vsyncs). Slightly shorter, the host's present pacing sets the pace
// (the acquire waits): Luigi's Mansion 3's display interval p99 18.69 → 16.67 ms, 60.0 fps. Not at 30: with present_interval display the presents follow every vsync and hold no
// frame for two, so a shorter time showed some frames for one (30.4 fps); 30 writes the game's own 33.333 ms
// Also: a frame time in ticks as a uint32 (scale / frame rate: 19,200,000 for the Switch's 19.2 MHz system tick), a frame step in seconds as a float (1 / frame rate), and a mode
// switch an engine reads before it takes those fields at all (written 1 at any target)
enum { FPS_F32, VSYNCS_I32, MS_F32, FPS_I32, TICKS_U32, SECS_F32, MODE_U32, FPS_F64, VSYNCS_DEFAULT2_I32, SINGLE_VBLANK_SECS_F32, VSYNCS_U8, FPS_MODE_U8, FPS_MODE_I32, DRAGON_FPS_MODE_U32, CAP_SECS_F32 };
#define MS_MARGIN 0.5f
static float ms_want(int fps) { return 1000.0f / (float)fps - (fps == 60 ? MS_MARGIN : 0); }
typedef struct { const char *what; uint64_t ptr_off; uint32_t field; uint8_t kind, copies; uint32_t scale; uint32_t flag; } lock_t;   // flag: byte offset << 8 | bit mask the object must have set for the write (0: none)
#define MAX_LOCKS 20   // target, NLG, Criterion (5), Monolith, four Unreal rows, two Unity rows, Frostbite frame regulator

static int rd(uint64_t a, void *out, size_t n) { vm_size_t got = 0; return a >= 0x1000 && vm_read_overwrite(mach_task_self(), (vm_address_t)a, n, (vm_address_t)out, &got) == KERN_SUCCESS && got == n; }

// NieR 1.0.3 exposes its preset minimum but ships fixed mode-specific fallbacks.
// Keep the native current-scale and UV controller intact; only select its
// verified lower bound. This is independent of the FPS choice.
// The 1.0.3 builds the rewrite cuts (patches.py): the scale clamp and the publish branch that are checked, the two fallback floors the cuts
// replace, and the preset minimum. The Asian release (0100B8E016F76000) shifts the function by 0x13c0; its preset minimum is the target of the
// relocation of the slot the function loads it through (main+0x12c8500).
// display is the game's display object: its first word points to the NVN device (the present interval at +0x9c160), and +0x504 is the frame-interval
// mode (0: 60 fps, 1: 30 fps) the setter main+0x9c0590 (Asian release; the global's 0x13c0 before) writes; in the Asian release it is the target of the
// relocation of the slot that setter reads (main+0x12c2d18).
static const struct { const char *build; uint32_t clamp, publish, floor0, floor1, minimum, display; } k_nier_dr[] = {
    {"3c10ec35c5ef4c3686b4053afb0e58e7", 0x9bf568, 0x9bf578, 0x9bf528, 0x9bf534, 0x128e068, 0x192be00},
    {"98397a10419894652f372d4dc1b6fc2c", 0x9c0928, 0x9c0938, 0x9c08e8, 0x9c08f4, 0x128f130, 0x192d600},
};
static void dynamic_resolution_tick(void) {
    static int state = -1, dynamic, row;
    static uint8_t *base;
    if (state < 0) {
        state = 0;
        for (int i = 0; i < g_nmod; i++) if (!strcmp(g_mod[i].name, "main"))
            for (int k = 0; k < (int)(sizeof k_nier_dr / sizeof *k_nier_dr); k++) if (!strcmp(g_mod[i].build_id, k_nier_dr[k].build)) { base = g_mod[i].base; row = k; }
        if (!base) return;
        const char *e=getenv("DM_DYNAMIC_RESOLUTION");
        if (e && strcmp(e,"0") && strcmp(e,"1")) LOG("[RED] DM_DYNAMIC_RESOLUTION=%s: must be 0 or 1; keeping full resolution",e);
        dynamic=e && !strcmp(e,"1");
        if (dynamic) {
            uint32_t clamp = 0, publish = 0;
            uint64_t floors[2] = {0};
            if (!rd((uint64_t)(base + k_nier_dr[row].clamp), &clamp, 4) || !rd((uint64_t)(base + k_nier_dr[row].publish), &publish, 4) ||
                !rd((uint64_t)(base + k_nier_dr[row].floor0), &floors[0], 8) || !rd((uint64_t)(base + k_nier_dr[row].floor1), &floors[1], 8) ||
                clamp != 0x1e254c80u || publish != 0x54000489u ||
                floors[0] != 0x72a7f00c5280000cull || floors[1] != 0x72a7f00c5280000cull) {
                LOG("[RED] dynamic resolution needs a verified native scale/UV rewrite; keeping full resolution");
                dynamic = 0;
            }
        }
        state=1;
        LOG("main: NieR dynamic resolution %s (DM_DYNAMIC_RESOLUTION)",dynamic?"on; native controller, 70–100% scale":"off; full resolution");
    }
    if (!state) return;
    uint32_t cur[2];
    uint64_t a = (uint64_t)(base + k_nier_dr[row].minimum);
    if (!rd(a, cur, sizeof cur)) return;
    uint32_t minimum = dynamic ? 0x3f333333u : 0x3f800000u;
    if (cur[0] != minimum) {
        uint32_t *p = (uint32_t *)(uintptr_t)a;
        dm_guest_write_prepare(p, 4);
        __atomic_store_n(p, minimum, __ATOMIC_RELAXED);
    }
    if (!dynamic && cur[1] != 0x3f800000u) {
        uint32_t *p = (uint32_t *)(uintptr_t)(a + 4);
        dm_guest_write_prepare(p, 4);
        __atomic_store_n(p, 0x3f800000u, __ATOMIC_RELAXED);
    }
}

// Frostbite's simulation rate and frame regulator, found by name (no fixed addresses, so both hold across a game's updates). Frostbite reflects its settings classes: a class
// record (its name, then at +0x40 its field list) and per field a record of 0x20 bytes (name, hash, offset at +0x10, type). SimulationTimeSettings' ForceSimRate (int32) and
// MaxSimFps (float) cap the simulation's ticks a second: 30 in EA SPORTS FC 27, whose frames then cannot go faster than 30 whatever paces them. A static constructor registers the
// class: it stores the record's address into its type info (adrp / add of the record, then str into the type info just made by adrp / add), and the code that reads the settings
// asks the settings registry for the instance with that type info in x1 and a cache word in x2 (adrp / add each, then bl), which keeps the instance's address. The instance holds
// its type info at +8, which checks the cache. Both fields are written each frame they differ (the game may load its settings again), like the frame limits above.
// EA SPORTS FC 27's Switch builds also hold a frame regulator object whose tick waits 1 / [+0x8] s (+0x10 is the rate it reports); under GameRenderSettings.Enable (offset from
// reflection), one function stores {30.0, 30.0} into [+0x8] (fmov vD.2d, #30.0; adrp / ldr xR, [main+ptr]; stur qD, [xR, #8]). Finding that unique site yields the global pointer
// for any build (verified on v0, 1.8d.310c and 1.8e.50bc); ambiguous matches fail closed with [RED].
static struct { int n; uint8_t *base; uint64_t ti, cache[8], registry, reg_ptr; int ncache; uint32_t off_rate, off_max; } fb;
static int fb_name_at(uint8_t *base, uint64_t size, uint64_t p, const char *want) {   // p, a relocated pointer, points into the module at the string want
    uint64_t b = (uint64_t)(uintptr_t)base; size_t n = strlen(want);
    return p >= b && p - b + n + 1 <= size && !memcmp((const void *)(uintptr_t)p, want, n + 1);
}
static int64_t fb_adrp_page(uint32_t w, uint64_t pc) {
    int64_t imm = (int64_t)(((w >> 29) & 3) | (((w >> 5) & 0x7FFFF) << 2)); if (imm & (1 << 20)) imm -= 1 << 21;
    return (int64_t)(pc & ~0xfffull) + imm * 4096;
}
static int64_t fb_pair(const uint32_t *t, uint64_t i, int reg) {   // the target of adrp / add into reg at words i, i + 1, or -1 (module offsets: the text sits at offset 0)
    uint32_t w = t[i], x = t[i + 1];
    if ((w & 0x9F000000u) != 0x90000000u || (int)(w & 31) != reg || (x & 0xFFC00000u) != 0x91000000u || (x & 31) != (uint32_t)reg || ((x >> 5) & 31) != (uint32_t)reg) return -1;
    return fb_adrp_page(w, i * 4) + ((x >> 10) & 0xfff);
}
static int fb_data_slot(const module_t *m, int64_t off, uint64_t size) {
    return m->data_off && off > 0 && !(off & 7) && (uint64_t)off >= m->data_off && (uint64_t)off + 8 <= size;
}
static uint64_t fb_find_rec(uint8_t *base, uint64_t ro_off, uint64_t size, const char *cls, const char *f0, uint32_t *o0, const char *f1, uint32_t *o1) {
    char pat[64]; size_t n = strlen(cls);
    if (n + 2 > sizeof pat) return 0;
    pat[0] = '\0'; memcpy(pat + 1, cls, n + 1);
    const uint8_t *s = memmem(base + ro_off, (size_t)(size - ro_off), pat, n + 2);
    if (!s) return 0;
    uint64_t b = (uint64_t)(uintptr_t)base, name = (uint64_t)(uintptr_t)(s + 1);
    for (uint64_t o = (ro_off + 7) & ~7ull; o + 0x48 <= size; o += 8) {
        if (*(uint64_t *)(base + o) != name) continue;
        uint64_t fl = *(uint64_t *)(base + o + 0x40); if (fl < b || fl - b + 0x20 > size) continue;
        uint32_t a0 = 0, a1 = 0;
        for (uint64_t f = fl - b; f + 0x20 <= size; f += 0x20) {   // the field list ends where a name stops being one
            uint64_t fn = *(uint64_t *)(base + f); if (fn < b || fn - b >= size) break;
            uint32_t off = *(uint32_t *)(base + f + 0x10);
            if (fb_name_at(base, size, fn, f0)) a0 = off;
            else if (f1 && fb_name_at(base, size, fn, f1)) a1 = off;
        }
        if (a0 && (!f1 || a1)) { *o0 = a0; if (o1) *o1 = a1; return o; }
    }
    return 0;
}
static void fb_find_reg(const uint32_t *t, uint64_t nw, uint64_t mod_size, uint32_t en_off) {
    if (!en_off || en_off >= 0x1000) return;
    uint64_t found_ptr = 0, found_site = 0; int nfound = 0;
    for (uint64_t i = 0; i < nw; i++) {
        uint32_t w = t[i];
        if ((w & 0xFFFFFFE0u) != 0x6F01F7C0u) continue;   // fmov vD.2d, #30.0
        uint32_t vd = w & 31, st_want = 0x3C808000u | vd;   // stur qD, [xR, #8]
        int has_en = 0;
        for (uint64_t k = i >= 12 ? i - 12 : 0; k < i; k++)
            if ((t[k] & 0xFFC00000u) == 0x39400000u && ((t[k] >> 10) & 0xFFFu) == en_off) { has_en = 1; break; }   // ldrb wW, [xS, #en_off]
        if (!has_en) continue;
        for (uint64_t j = i + 1; j < nw && j <= i + 8; j++) {
            if ((t[j] & 0xFFFFFC1Fu) != st_want) continue;
            uint32_t xr = (t[j] >> 5) & 31; if (xr == 31) continue;
            int64_t ptr = -1;
            for (uint64_t k = j; k-- > (j >= 10 ? j - 10 : 0) && ptr < 0; ) {
                if ((t[k] & 0xFFC0001Fu) != (0xF9400000u | xr)) continue;   // ldr xR, [xB, #lo]
                uint32_t xb = (t[k] >> 5) & 31, lo = ((t[k] >> 10) & 0xFFFu) * 8;
                for (uint64_t p = k; p-- > (k >= 10 ? k - 10 : 0); ) {
                    if ((t[p] & 0x9F00001Fu) != (0x90000000u | xb)) continue;   // adrp xB, page
                    ptr = fb_adrp_page(t[p], p * 4) + (int64_t)lo;
                    break;
                }
                break;
            }
            if (ptr <= 0 || (uint64_t)ptr + 8 > mod_size) continue;
            if (!nfound) { found_ptr = (uint64_t)ptr; found_site = i * 4; nfound = 1; }
            else if ((uint64_t)ptr != found_ptr) nfound++;
            break;
        }
    }
    if (nfound == 1) {
        fb.reg_ptr = found_ptr;
        LOG("main: Frostbite frame regulator at [main+%#llx]+0x8 (set at main+%#llx)", (unsigned long long)fb.reg_ptr, (unsigned long long)found_site);
    } else if (nfound > 1) {
        LOG("[RED] main: Frostbite frame regulator: %d globals found; leaving the frame regulator", nfound);
    }
}

// With the registration in a constructor, the lookup loads x1 through a relocated pointer and still passes the cache in x2. Check the initialized type info
// against the reflection record and require the readers to agree on the same type and cache. fb_tick also checks the cached instance before writing.
static void fb_find_indirect_cache(const module_t *m, uint64_t size, uint64_t rec) {
    const uint32_t *t = (const uint32_t *)m->base;
    uint64_t base = (uintptr_t)m->base, ti = 0, cache = 0;
    for (uint64_t i = 5; i + 1 < m->text_end / 4; i++) {
        if ((t[i] & 0xffc003ffu) != 0xf9400021u || (t[i + 1] & 0xfc000000u) != 0x94000000u) continue;   // ldr x1, [x1, #lo]; bl
        uint64_t k = i;
        if ((t[k - 1] & 0xfffffc1fu) == 0xf9400000u) k--;   // optional ldr x0, [xR]
        int64_t c = fb_pair(t, k - 2, 2);
        if (!fb_data_slot(m, c, size) || (t[k - 4] & 0x9f00001fu) != 0x90000001u ||
            (t[k - 3] & 0xffc00000u) != 0xf9400000u || (t[k - 3] & 31) == 1) continue;   // adrp x1; ldr xR; adrp/add x2
        int64_t slot = fb_adrp_page(t[k - 4], (k - 4) * 4) + ((t[i] >> 10) & 0xfff) * 8;
        if (!fb_data_slot(m, slot, size)) continue;
        uint64_t key = *(const uint64_t *)(m->base + slot) - base;
        if (key >= size || !fb_data_slot(m, key, size) || *(const uint64_t *)(m->base + key) != base + rec) continue;
        if (ti && (ti != key || cache != (uint64_t)c)) return;
        ti = key;
        cache = (uint64_t)c;
    }
    if (ti) { fb.ti = ti; fb.cache[0] = cache; fb.ncache = 1; }
}

// Older Frostbite builds initialize the reflection record in place and inline the registry lookup. Match the type-info value used as the hash key, then walk
// back through the lock call to the registry load. The initialized type info's first word must point to the reflected SimulationTimeSettings record.
static void fb_find_inline_registry(const module_t *m, uint64_t size, uint64_t rec) {
    const uint32_t *t = (const uint32_t *)m->base;
    uint64_t nw = m->text_end / 4, registry = 0, type_info = 0;
    for (uint64_t i = 7; i + 6 < nw; i++) {
        uint32_t div = t[i + 3], count_load = t[i + 2], table_load = t[i + 4];
        if ((div & 0xffe0fc00u) != 0x9ac00800u || (count_load & 0xfffffc00u) != 0xb9410000u) continue;
        uint32_t type = (div >> 5) & 31, count = count_load & 31, index = div & 31;
        uint32_t obj = (count_load >> 5) & 31, table = table_load & 31;
        if (((div >> 16) & 31) != count || (table_load & 0xffffffe0u) != (0xf9407c00u | obj << 5) ||
            t[i + 5] != (0x9b008000u | count << 16 | type << 10 | index << 5 | index) ||
            t[i + 6] != (0xf8607800u | index << 16 | table << 5 | index)) continue;
        int64_t ti = fb_pair(t, i, type);
        if (!fb_data_slot(m, ti, size) || *(const uint64_t *)(m->base + ti) != (uint64_t)(uintptr_t)(m->base + rec)) continue;

        uint32_t load = t[i - 4], lock = t[i - 3] & 31;
        if ((load & 0xfffffc1fu) != (0xf9400000u | obj) || t[i - 3] != (0x91020000u | obj << 5 | lock) ||
            t[i - 2] != (0xaa0003e0u | lock << 16) || (t[i - 1] & 0xfc000000u) != 0x94000000u) continue;
        uint32_t slot_reg = (load >> 5) & 31;
        int64_t slot = fb_pair(t, i - 6, slot_reg);
        if (slot < 0 && (t[i - 5] & 0xffc00000u) == 0xb9400000u && (t[i - 5] & 31) != slot_reg)
            slot = fb_pair(t, i - 7, slot_reg);
        if (!fb_data_slot(m, slot, size)) continue;
        if (registry && (registry != (uint64_t)slot || type_info != (uint64_t)ti)) return;
        registry = (uint64_t)slot;
        type_info = (uint64_t)ti;
    }
    if (!registry) return;
    fb.registry = registry;
    fb.ti = type_info;
}

// The older regulator setter loads its object from a materialized global, computes a scalar step, stores the two rate doubles, then stores that step to the same object.
static void fb_find_inline_reg(const module_t *m, uint64_t size) {
    const uint32_t *t = (const uint32_t *)m->base;
    uint64_t nw = m->text_end / 4, found = 0, site = 0;
    for (uint64_t i = 5; i + 3 < nw; i++) {
        uint32_t mov = t[i], store = t[i + 1], div = t[i - 1], reg = (store >> 5) & 31;
        if ((mov & 0xffffffe0u) != 0x6f01f7c0u || store != (0x3c808000u | reg << 5 | (mov & 31)) ||
            (div & 0xffe0fc00u) != 0x1e201800u || (t[i + 3] & 0xffe0ffffu) != (0xbc206800u | reg << 5 | (div & 31)) ||
            t[i - 3] != (0xf9400000u | reg << 5 | reg)) continue;
        int64_t slot = fb_pair(t, i - 5, reg);
        if (!fb_data_slot(m, slot, size)) continue;
        if (found && found != (uint64_t)slot) return;
        found = (uint64_t)slot;
        site = i * 4;
    }
    if (found) {
        fb.reg_ptr = found;
        LOG("main: Frostbite frame regulator at [main+%#llx]+0x8 (set at main+%#llx)", (unsigned long long)found, (unsigned long long)site);
    }
}
// Some Frostbite builds register SimulationTimeSettings by calling an out-of-line TypeInfo constructor: adrp/add x1 = record, x0 = type info (either
// directly by adrp/add or copied by mov x0, xT from an earlier adrp/add), then bl. Verify the initialized type info's first word points to the record.
static void fb_find_ctor_ti(const module_t *m, uint64_t size, uint64_t rec) {
    const uint32_t *t = (const uint32_t *)m->base;
    uint64_t nw = m->text_end / 4, base = (uint64_t)(uintptr_t)m->base, found = 0;
    for (uint64_t i = 0; i + 3 < nw; i++) {
        if (fb_pair(t, i, 1) != (int64_t)rec) continue;
        uint64_t j = i + 2;
        while (j < nw && j < i + 8 && (t[j] & 0xfc000000u) != 0x94000000u) j++;   // bl
        if (j >= nw || j >= i + 8) continue;
        uint64_t lo = i >= 6 ? i - 6 : 0;
        int64_t ti = -1;
        for (uint64_t k = j; k-- > lo; ) {
            if (k + 1 < j && (ti = fb_pair(t, k, 0)) >= 0) break;
            if ((t[k] & 0xffe0ffffu) == 0xaa0003e0u) {   // mov x0, xT
                int xt = (int)((t[k] >> 16) & 31);
                if (xt != 31) {
                    for (uint64_t p = k; p-- > lo; )
                        if (p + 1 < k && (ti = fb_pair(t, p, xt)) >= 0) break;
                }
                break;
            }
        }
        if (!fb_data_slot(m, ti, size) || *(const uint64_t *)(m->base + ti) != base + rec) continue;
        if (found && found != (uint64_t)ti) return;
        found = (uint64_t)ti;
    }
    if (found) fb.ti = found;
}
static void fb_find(void) {
    module_t *m = NULL; for (int i = 0; i < g_nmod; i++) if (!strcmp(g_mod[i].name, "main")) m = &g_mod[i];
    if (!m || m->native_fps_blocked || !m->text_end || !m->ro_off || m->ro_off >= m->size) return;
    static const char cls[] = "SimulationTimeSettings";
    uint8_t *base = m->base, *ro = base + m->ro_off; uint64_t size = m->back_off ? m->back_off : m->size;
    // The name is in the file's read-only data. A front-patch module's .bss follows the file image and can be gigabytes: reading an untouched page of it makes the page resident
    uint64_t end = m->file_image_len > m->ro_off && m->file_image_len < size ? m->file_image_len : size;
    if (!memmem(ro, (size_t)(end - m->ro_off), "\0SimulationTimeSettings\0", sizeof cls + 1)) return;   // not Frostbite
    uint64_t rec = fb_find_rec(base, m->ro_off, size, cls, "ForceSimRate", &fb.off_rate, "MaxSimFps", &fb.off_max);
    if (!rec) { LOG("[RED] main: Frostbite's %s found, but not its ForceSimRate and MaxSimFps fields; leaving the simulation rate", cls); return; }
    const uint32_t *t = (const uint32_t *)base; uint64_t nw = m->text_end / 4;
    for (uint64_t i = 0; i + 3 < nw && !fb.ti; i++) {   // the registration: adrp / add xR = record, str xR, [xT] with xT = the type info from an adrp / add just before
        int r = (int)(t[i] & 31); if (fb_pair(t, i, r) != (int64_t)rec) continue;
        uint32_t st = t[i + 2]; if ((st & 0xFFFFFC00u) != 0xF9000000u || (int)(st & 31) != r) continue;   // str xR, [xT] (no offset)
        int xt = (int)((st >> 5) & 31);
        for (uint64_t k = i >= 6 ? i - 6 : 0; k < i; k++) { int64_t ti = fb_pair(t, k, xt); if (ti > 0) fb.ti = (uint64_t)ti; }
    }
    if (!fb.ti) fb_find_ctor_ti(m, size, rec);
    for (uint64_t i = 8; fb.ti && i + 12 < nw && fb.ncache < 8; i++) {   // the readers: adrp / add x1 = type info, adrp / add x2 = cache word, near each other before a bl
        if (fb_pair(t, i, 1) != (int64_t)fb.ti) continue;
        for (uint64_t k = i - 8; k < i + 10; k++) {
            int64_t c = fb_pair(t, k, 2); if (c <= 0 || (uint64_t)c + 8 > m->size) continue;
            int known = 0; for (int j = 0; j < fb.ncache; j++) known |= fb.cache[j] == (uint64_t)c;
            if (!known) fb.cache[fb.ncache++] = (uint64_t)c;
            break;
        }
    }
    if (!fb.ncache) fb_find_indirect_cache(m, size, rec);
    if (!fb.ncache) {
        fb_find_inline_registry(m, size, rec);
        if (!fb.registry) { LOG("[RED] main: Frostbite's %s: no settings lookup found; leaving the simulation rate", cls); return; }
        fb_find_inline_reg(m, size);
        if (!fb.reg_ptr) { LOG("[RED] main: Frostbite's inlined settings lookup has no unique frame regulator; leaving the simulation rate"); return; }
    }
    fb.base = base; fb.n = 1;
    LOG("main: Frostbite %s at main+%#llx (ForceSimRate +%#x, MaxSimFps +%#x), type info main+%#llx, %d instance caches", cls, (unsigned long long)rec, fb.off_rate, fb.off_max,
        (unsigned long long)fb.ti, fb.ncache);
    if (fb.registry) LOG("main: Frostbite inlined settings registry at [main+%#llx]", (unsigned long long)fb.registry);
    uint32_t en_off = 0;
    if (!fb.registry && fb_find_rec(base, m->ro_off, size, "GameRenderSettings", "Enable", &en_off, NULL, NULL))
        fb_find_reg(t, nw, m->size, en_off);
}

static uint64_t fb_lookup_inline(uint64_t ti) {
    uint64_t object = 0, buckets = 0, node = 0, end = 0;
    uint32_t count = 0;
    if (!rd((uint64_t)(uintptr_t)(fb.base + fb.registry), &object, 8) || !object ||
        !rd(object + 0xf8, &buckets, 8) || !buckets || !rd(object + 0x100, &count, 4) || !count || count > (1u << 20) ||
        !rd(buckets + count * 8ull, &end, 8) || !rd(buckets + (ti % count) * 8, &node, 8)) return 0;
    for (unsigned visited = 0; node && node != end && visited < 64; visited++) {
        uint64_t entry[3];   // type-info key, instance, next node
        if (!rd(node, entry, sizeof entry)) break;
        if (entry[0] == ti) return entry[1];
        node = entry[2];
    }
    return 0;
}
static void fb_tick(int target, const char *src) {
    static int nlog; uint64_t ti = (uint64_t)(uintptr_t)(fb.base + fb.ti);
    for (int j = 0; j < (fb.registry ? 1 : fb.ncache); j++) {
        uint64_t inst = 0, tinfo = 0; int32_t rate; float max;
        if (fb.registry) inst = fb_lookup_inline(ti);
        else if (!rd((uint64_t)(uintptr_t)(fb.base + fb.cache[j]), &inst, sizeof inst)) continue;
        if (!inst || !rd(inst + 8, &tinfo, sizeof tinfo) || tinfo != ti) continue;   // not made yet, or another word
        if (!rd(inst + fb.off_rate, &rate, sizeof rate) || !rd(inst + fb.off_max, &max, sizeof max)) continue;
        if (rate != target) { int32_t *p = (int32_t *)(uintptr_t)(inst + fb.off_rate); dm_guest_write_prepare(p, sizeof *p); __atomic_store_n(p, target, __ATOMIC_RELAXED); }
        if (max != (float)target) { float w = (float)target, *p = (float *)(uintptr_t)(inst + fb.off_max); dm_guest_write_prepare(p, sizeof *p); __atomic_store_n((uint32_t *)p, *(uint32_t *)&w, __ATOMIC_RELAXED); }
        if ((rate != target || max != (float)target) && nlog < 8) { nlog++; LOG("main: Frostbite simulation rate ForceSimRate %d, MaxSimFps %g → %d (%s)", rate, max, target, src); }
        return;
    }
}

// The rewriter supplies a period, a live interval in vblanks, or a rate in fps.
static int target_row(const module_t *m, lock_t *out) {
    if (m->liquid_render_period) {
        *out = (lock_t){ "Liquid Engine render period", 0, (uint32_t)m->liquid_render_period, MS_F32, 1 };
        return 1;
    }
    uint64_t interval = m->fps_interval_u8;
    if (interval && interval >= m->data_off && interval < m->guest_size && interval <= UINT32_MAX) {
        *out = (lock_t){ "native frame interval", 0, (uint32_t)interval, VSYNCS_U8, 1 };
        return 1;
    }
    uint64_t mode = m->fps_mode_u8;
    if (mode && mode >= m->data_off && mode < m->guest_size && mode <= UINT32_MAX) {
        *out = (lock_t){ "Katana MaxFPSType", 0, (uint32_t)mode, FPS_MODE_U8, 1 };
        return 1;
    }
    uint64_t mode32 = m->fps_mode_i32;
    if (mode32 && mode32 >= m->data_off && mode32 <= m->guest_size - 4 && !(mode32 & 3) && mode32 <= UINT32_MAX) {
        *out = (lock_t){ "Katana FPS mode", 0, (uint32_t)mode32, FPS_MODE_I32, 1 };
        return 1;
    }
    uint64_t dmode = m->dragon_fps_mode;
    if (dmode && dmode >= m->data_off && dmode <= m->guest_size - 4 && !(dmode & 3) && dmode <= UINT32_MAX) {
        *out = (lock_t){ "Dragon Engine FPS mode", 0, (uint32_t)dmode, DRAGON_FPS_MODE_U32, 1 };
        return 1;
    }
    if (!m->fps_target_ptr) return 0;
    uint8_t copies = m->fps_target_copies > 1 && m->fps_target_copies <= 4 ? m->fps_target_copies : 1;
    *out = (lock_t){ "target frame rate", m->fps_target_ptr, m->fps_target_field,
        m->fps_target_f32 ? FPS_F32 : FPS_I32, copies, 0 };
    return 1;
}

// The Unreal rows of this main: the profile's frame-limit variable and the present intervals, at the objects the rewriter found, and the engine's fixed frame rate on GEngine (0 rows:
// not an Unreal main). *missing: an Unreal main (the rewriter found some of its variables) without the profile's frame-limit variable
static int ue_rows(const module_t *m, lock_t *out, int *missing) {
    static char what[4][48]; int n = 0, have = 0;
    if (m->ue_fixed_ptr && m->ue_fixed_flag) out[n++] = (lock_t){ "Unreal fixed frame rate (GEngine->FixedFrameRate)", m->ue_fixed_ptr, m->ue_fixed_field, FPS_F32, 1, 0, m->ue_fixed_flag };
    for (int k = 0; k < m->n_ue_cvar && n < 4; k++) {
        const char *name = m->ue_cvar[k].name; int fps = !strcmp(name, DM_GAME_UE_FPS_CVAR);
        if (!fps && strcmp(name, "rhi.SyncInterval") && strcmp(name, "nvn.SyncInterval")) continue;
        have |= fps; snprintf(what[n], sizeof what[n], "Unreal %s", name);
        out[n] = (lock_t){ what[n], m->ue_cvar[k].off + 0x10, 0, fps ? FPS_F32 : VSYNCS_I32, 2, 0 }; n++;
    }
    *missing = m->n_ue_cvar > 0 && !have;
    return n;
}

// Unity's frame rate, at the places the rewriter found through the engine's internal-call table (dm/tools/unity_fps.py; main's fixups UNITY_*), in any Unity build it reads:
// Application.targetFrameRate, an int32 in main's bss (-1 until a game sets it: left so), and the current quality level's vSyncCount. On the Switch, Unity presents at
// vSyncCount vsyncs a frame: QualitySettings.vSyncCount's setter hands the count to the graphics device, which calls nvnWindowSetPresentInterval when it changes, and Unity steps
// the game by the time that really passed (The Rogue Prince of Persia: vSyncCount 2, targetFrameRate -1; the same walk covers the same ground at 30 and 60 fps). The device
// takes the count only through the setter, so writing the level's count does not change the interval the game asks for: the host's present cap does (hle_nvn.c), as for
// every engine limit here; the write keeps what the game reads back (QualitySettings.vSyncCount) the same as what it shows
static struct { uint8_t *base; uint64_t ptr; uint32_t idx, arr, size, vsync; } uq;
static void unity_vsync_tick(int target, const char *src) {
    static int nlog; uint64_t obj = 0, arr = 0; int32_t lvl; uint32_t cur, want = target > 60 ? 1 : 60 / (uint32_t)target;
    if (!rd((uint64_t)(uintptr_t)(uq.base + uq.ptr), &obj, sizeof obj) || !obj) return;   // not made yet
    if (!rd(obj + uq.idx, &lvl, sizeof lvl) || lvl < 0 || lvl > 64 || !rd(obj + uq.arr, &arr, sizeof arr) || !arr) return;
    uint64_t a = arr + (uint64_t)lvl * uq.size + uq.vsync;
    if (!rd(a, &cur, sizeof cur) || cur == want || cur < 1 || cur > 4) return;   // already set, or 0: the game paces by targetFrameRate instead
    uint32_t *p = (uint32_t *)(uintptr_t)a; dm_guest_write_prepare(p, sizeof *p); __atomic_store_n(p, want, __ATOMIC_RELAXED);
    if (nlog < 8) { nlog++; LOG("main: Unity QualitySettings.vSyncCount (level %d) %u → %u vsyncs (%d fps; %s)", lvl, cur, want, target, src); }
}
// L.A. Noire advances two NTSC ticks per update. Its render-debt check can
// skip a render to catch up after a late frame. At 30 use the stock clock and
// render policy. The rewriter only publishes the pair after checking its readers.
static struct { uint8_t *base; uint64_t clock, skip; uint32_t field; } lanoire;
static void lanoire_tick(int target, const char *src) {
    if (target != 60) return;
    uint64_t obj;
    if (!rd((uint64_t)(uintptr_t)(lanoire.base + lanoire.clock), &obj, sizeof obj) || !obj) return;

    float hz, want = (float)(120.0 / 1.001);
    uint8_t skip;
    uint64_t rate = obj + lanoire.field, flag = (uint64_t)(uintptr_t)(lanoire.base + lanoire.skip);
    if (!rd(rate, &hz, sizeof hz) || !(hz >= 50.0f && hz <= 120.0f) || !rd(flag, &skip, sizeof skip) || skip > 1) return;
    if (hz != want) {
        uint32_t bits, *p = (uint32_t *)(uintptr_t)rate;
        memcpy(&bits, &want, sizeof bits);
        dm_guest_write_prepare(p, sizeof *p);
        __atomic_store_n(p, bits, __ATOMIC_RELAXED);
    }
    if (!skip) {
        uint8_t *p = (uint8_t *)(uintptr_t)flag;
        dm_guest_write_prepare(p, sizeof *p);
        __atomic_store_n(p, 1, __ATOMIC_RELAXED);
    }
    static int nlog;
    if ((hz != want || !skip) && nlog < 8) {
        nlog++;
        LOG("main: L.A. Noire clock %.3f → %.3f ticks/s, render skip enabled (%s)", hz, want, src);
    }
}

// FromSoftware's CSFlipper target frame-time table in main's rodata (dm/tools/fps_target.py, FROMSOFT_FLIPPER_TABLE / _COUNT):
// CSFlipper::Execute loads table[mode - 4] (10 floats: 1/30, 1/60, 1/40x6, 1/120, 1/40) and spin-waits on nn::os::GetSystemTick until elapsed >= target_dt,
// while stepping simulation by real measured elapsed time (Game.IsVFRMode = 1). Subtract MS_MARGIN at 60 fps so the host's display link paces frames
// instead of CSFlipper burning CPU spinning past a vsync.
static struct { uint8_t *base; uint64_t table; uint32_t count; } fs_flip;
static void fromsoft_flipper_tick(int target, const char *src) {
    static int nlog;
    float want = ms_want(target) * 1e-3f;
    uint32_t want_bits; memcpy(&want_bits, &want, sizeof want_bits);
    int changed = 0; float first_old = 0;
    for (uint32_t i = 0; i < fs_flip.count; i++) {
        uint64_t a = (uint64_t)(uintptr_t)(fs_flip.base + fs_flip.table + 4 * (uint64_t)i);
        uint32_t cur;
        if (!rd(a, &cur, sizeof cur)) return;
        float f; memcpy(&f, &cur, sizeof f);
        if (cur == want_bits || !(f >= 1.0f / 120.0f && f <= 0.1f)) continue;
        uint32_t *p = (uint32_t *)(uintptr_t)a;
        dm_guest_write_prepare(p, sizeof *p);
        __atomic_store_n(p, want_bits, __ATOMIC_RELAXED);
        if (!changed) first_old = f;
        changed++;
    }
    if (changed && nlog < 8) {
        nlog++;
        LOG("main: FromSoftware CSFlipper frame time (%d slots, e.g. %.5f s) → %.5f s (%d fps; %s)", changed, first_old, want, target, src);
    }
}

// The running main's engine limiters, found once: by the first present (dm_fps_lock_tick) or by the graphics layer's present cap, which may ask first (dm_fps_lock_engine, from the acquire)
static lock_t ue[4], target_lock, monolith_lock, unity_tfr, unity_nvn[2], fb_reg_lock, nlg_lock, criterion[5], cry[2]; static const lock_t *rows[MAX_LOCKS]; static int nrow, nier, ue_missing, startup_interval; static uint8_t *base; static uint32_t display; static uint64_t low_rate_flag;
static pthread_once_t g_found = PTHREAD_ONCE_INIT;
static void lock_find(void) {
    for (int i = 0; i < g_nmod; i++) if (!strcmp(g_mod[i].name, "main")) {
        if (g_mod[i].native_fps_blocked) { LOG("[RED] main: native frame target disabled: a required timing correction did not match"); continue; }
        for (int k = 0; k < (int)(sizeof k_nier_dr / sizeof *k_nier_dr); k++) if (!strcmp(g_mod[i].build_id, k_nier_dr[k].build)) { base = g_mod[i].base; nier = 1; display = k_nier_dr[k].display; }
        const module_t *m = &g_mod[i];
        if (m->fps_startup_interval) startup_interval = m->base[m->fps_startup_interval];
        if (m->lanoire_render_skip) {
            if (m->fps_target_f32 && m->fps_target_ptr && m->guest_size >= 8 &&
                m->fps_target_ptr >= m->data_off && m->fps_target_ptr <= m->guest_size - 8 &&
                m->lanoire_render_skip >= m->data_off && m->lanoire_render_skip < m->guest_size) {
                lanoire.base = m->base; lanoire.clock = m->fps_target_ptr;
                lanoire.field = m->fps_target_field; lanoire.skip = m->lanoire_render_skip;
            }
        } else if (target_row(m, &target_lock)) {
            rows[nrow++] = &target_lock; base = m->base;
            if (m->fps_low_rate_flag && m->fps_low_rate_flag >= m->data_off && m->fps_low_rate_flag < m->guest_size)
                low_rate_flag = m->fps_low_rate_flag;
        }
        if (m->fromsoft_flipper_table && m->fromsoft_flipper_count > 0 && m->fromsoft_flipper_count <= 32 &&
            (m->fromsoft_flipper_table & 3) == 0 && m->fromsoft_flipper_table >= m->ro_off &&
            m->fromsoft_flipper_table <= m->data_off &&
            m->data_off - m->fromsoft_flipper_table >= 4 * (uint64_t)m->fromsoft_flipper_count) {
            fs_flip.base = m->base; fs_flip.table = m->fromsoft_flipper_table; fs_flip.count = m->fromsoft_flipper_count;
        }
        if (m->nlg_limit_ms && (m->nlg_limit_ms & 3) == 0 && m->nlg_limit_ms >= m->ro_off && m->nlg_limit_ms + 4 <= m->data_off) {
            nlg_lock = (lock_t){ "NLG frame limiter target", 0, (uint32_t)m->nlg_limit_ms, MS_F32, 1 };
            rows[nrow++] = &nlg_lock; base = m->base;
        }
        if (m->cry_maxfps && (m->cry_maxfps & 3) == 0 && m->cry_maxfps >= m->data_off && m->cry_maxfps + 4 <= m->guest_size && m->cry_maxfps <= UINT32_MAX) {
            cry[0] = (lock_t){ "CryEngine sys_MaxFPS", 0, (uint32_t)m->cry_maxfps, FPS_I32, 1, 0 };
            rows[nrow++] = &cry[0]; base = m->base;
        }
        if (m->cry_render_period && (m->cry_render_period & 3) == 0 && m->cry_render_period >= m->data_off && m->cry_render_period + 4 <= m->guest_size && m->cry_render_period <= UINT32_MAX) {
            cry[1] = (lock_t){ "CryEngine render period", 0, (uint32_t)m->cry_render_period, CAP_SECS_F32, 1, 0 };
            rows[nrow++] = &cry[1]; base = m->base;
        }
        if (m->criterion_mode_off && m->criterion_step_ptr && m->criterion_ticks_off &&
            m->criterion_mode_off >= m->data_off && m->criterion_mode_off + 4 <= m->guest_size &&
            m->criterion_step_ptr >= m->data_off && m->criterion_step_ptr + 8 <= m->guest_size) {
            criterion[0] = (lock_t){ "Criterion 60 fps mode", 0, (uint32_t)m->criterion_mode_off, MODE_U32, 1, 0 };
            criterion[1] = (lock_t){ "Criterion frame ticks", m->criterion_step_ptr, m->criterion_ticks_off + 8, TICKS_U32, 1, 19200000 };
            criterion[2] = (lock_t){ "Criterion frame ticks / 10", m->criterion_step_ptr, m->criterion_ticks_off, TICKS_U32, 1, 1920000 };
            criterion[3] = (lock_t){ "Criterion 2D game step", m->criterion_step_ptr, 0x30, SECS_F32, 1, 0 };
            criterion[4] = (lock_t){ "Criterion 3D game step", m->criterion_step_ptr, 0x50, SECS_F32, 1, 0 };
            for (int k = 0; k < 5; k++) rows[nrow++] = &criterion[k];
            base = m->base;
        }
        if (g_mod[i].monolith_interval) {
            monolith_lock = (lock_t){ "Monolith frame interval", 0, (uint32_t)g_mod[i].monolith_interval, VSYNCS_DEFAULT2_I32, 1, 0 };
            rows[nrow++] = &monolith_lock; base = g_mod[i].base;
        }
        int nue = ue_rows(&g_mod[i], ue, &ue_missing);
        for (int k = 0; k < nue; k++) { rows[nrow++] = &ue[k]; base = g_mod[i].base; }
        if (g_mod[i].unity_target_fps) {   // unless a build row writes the same field
            int dup = 0; for (int r = 0; r < nrow; r++) dup |= !rows[r]->ptr_off && rows[r]->field == (uint32_t)g_mod[i].unity_target_fps;
            unity_tfr = (lock_t){ "Unity Application.targetFrameRate", 0, (uint32_t)g_mod[i].unity_target_fps, FPS_I32, 1, 0 };
            if (!dup) { rows[nrow++] = &unity_tfr; base = g_mod[i].base; }
        }
        if (g_mod[i].unity_nvn_count && g_mod[i].unity_nvn_period) {
            // The NVN device caches both values in SetVSyncCount. The main thread uses the period to wait for the next vblank.
            unity_nvn[0] = (lock_t){ "Unity NVN vSyncCount", 0, g_mod[i].unity_nvn_count, VSYNCS_I32, 1, 0 };
            unity_nvn[1] = (lock_t){ "Unity NVN vblank wait", 0, g_mod[i].unity_nvn_period,
                                    g_mod[i].unity_nvn_single_vblank ? SINGLE_VBLANK_SECS_F32 : SECS_F32, 1, 0 };
            rows[nrow++] = &unity_nvn[0]; rows[nrow++] = &unity_nvn[1]; base = g_mod[i].base;
        }
        if (g_mod[i].unity_qs_ptr && g_mod[i].unity_qs_size) {
            uq.base = g_mod[i].base; uq.ptr = g_mod[i].unity_qs_ptr; uq.idx = g_mod[i].unity_qs_idx; uq.arr = g_mod[i].unity_qs_arr; uq.size = g_mod[i].unity_qs_size; uq.vsync = g_mod[i].unity_qs_vsync;
            LOG("main: Unity QualitySettings at [main+%#llx], vSyncCount at [+%#x] + [+%#x] * %#x + %#x", (unsigned long long)uq.ptr, uq.arr, uq.idx, uq.size, uq.vsync);
        }
    }
    fb_find();
    if (fb.reg_ptr) {
        fb_reg_lock = (lock_t){ "Frostbite frame regulator", fb.reg_ptr, 0x8, FPS_F64, 2, 0 };
        rows[nrow++] = &fb_reg_lock; base = fb.base;
    }
}
// A verified Unity NVN fresh-stamp waiter already waits for a new vblank before testing its
// elapsed-time threshold (0.9 * period). When the game itself selects one vblank per frame
// (count == 1) with no profile fps_target override, host display-link or timer jitter below
// 15 ms causes it to reject fresh ticks and drop toward ~49 fps. Clearing the period at
// count == 1 keeps native 60 fps paced by fresh vblanks while leaving multi-vblank modes intact.
static void unity_nvn_native_single_vblank_tick(void) {
    static int nlog_sv;
    uint32_t cnt = 0, cur = 0;
    if (!rd((uint64_t)(uintptr_t)(base + unity_nvn[0].field), &cnt, sizeof cnt) || cnt != 1) return;
    uint64_t a = (uint64_t)(uintptr_t)(base + unity_nvn[1].field);
    if (!rd(a, &cur, sizeof cur)) return;
    float f; memcpy(&f, &cur, sizeof f);
    if (!(f >= 1.0f / 120 && f <= 0.1f)) return;
    uint32_t zero = 0;
    uint32_t *p = (uint32_t *)(uintptr_t)a;
    dm_guest_write_prepare(p, sizeof *p); __atomic_store_n(p, zero, __ATOMIC_RELAXED);
    if (nlog_sv < 8) { nlog_sv++; LOG("main: Unity NVN vblank wait %.5f s → one vblank (native vSyncCount 1)", f); }
}
// Whether fps_target reaches this main's own timing, through its startup interval or a live engine limiter.
// Without one, and without a frame step state page, nothing makes the game follow the cap, so the graphics layer keeps the game's own present interval (hle_nvn.c fps_present_cap):
// presenting at a cap the game does not step by runs a fixed-step game fast or slow (Tears of the Kingdom 1.4.2 at 2x with DM_FPS_TARGET=60)
int dm_fps_lock_engine(void) { pthread_once(&g_found, lock_find); return nrow || nier || fb.n || uq.base || lanoire.base || fs_flip.base || startup_interval; }
int nvn_fps_high_now(void);   // hle_nvn.c
void dm_fps_lock_tick(void) {
    dynamic_resolution_tick();   // separate from the FPS cap
    static int state = -2, nlog[MAX_LOCKS], target, high; static const char *src;
    if (state == -1) return;
    if (state == -2) {
        state = -1; pthread_once(&g_found, lock_find);
        if (!nrow && !nier && !fb.n && !uq.base && !lanoire.base && !fs_flip.base && !ue_missing) return;
        const char *e = getenv("DM_FPS_TARGET"); int t = e ? atoi(e) : DM_GAME_FPS_TARGET; src = e ? "DM_FPS_TARGET" : "game profile fps_target";
        if (t != 0 && t != 30 && t != 60 && t != 120) { LOG("[RED] DM_FPS_TARGET=%s: must be 0, 30, 60 or 120; leaving the game's frame limit", e); t = 0; }
        if (t == 120 && DM_GAME_FPS_MAX < 120) { LOG("[RED] DM_FPS_TARGET=120: this game's speed at 120 fps is not checked (profile fps_max); running at 60"); t = 60; }
        high = t == 120;
        if (t && ue_missing) LOG("[RED] main: Unreal %s not found by the rewriter (ue_cvar.py NAMES; game profile ue_fps_cvar): the game's own frame limit stays", DM_GAME_UE_FPS_CVAR);
        if (!nrow && !nier && !fb.n && !uq.base && !lanoire.base && !fs_flip.base) return;
        if (!t) {
            int native_sv = unity_nvn[1].field && unity_nvn[1].kind == SINGLE_VBLANK_SECS_F32;
            for (int r = 0; r < nrow; r++) {
                if (native_sv && rows[r] == &unity_nvn[1]) LOG("main: %s clears the elapsed-time threshold at native vSyncCount 1 (%s)", rows[r]->what, src);
                else LOG("main: %s left as the game sets it (%s)", rows[r]->what, src);
            }
            if (nier) LOG("main: NieR frame interval left as the game sets it (%s)", src);
            if (fb.n) LOG("main: Frostbite simulation rate left as the game sets it (%s)", src); if (uq.base) LOG("main: Unity vSyncCount left as the game sets it (%s)", src);
            if (fs_flip.base) LOG("main: FromSoftware CSFlipper frame time left as the game sets it (%s)", src);
            if (!native_sv) return;
            state = 1;
        } else {
            target = t; state = 0;
        }
    }
    if (state == 1) { unity_nvn_native_single_vblank_tick(); return; }
    if (high) target = nvn_fps_high_now();   // 120 while frames fit, else 60: the game's step stays what the screen shows (hle_nvn.c fps_high)
    if (nier) {
        // NieR:Automata US/EU 1.0.3 (3c10ec35c5ef4c3686b4053afb0e58e7):
        // - [base + 0x192be00] points to the NVN graphics device object whose +0x9c160 holds the present interval (1 = 60 FPS, 2 = 30 FPS),
        //   and base + 0x192c304 (+0x504) holds the requested interval mode (0 = 60 FPS, 1 = 30 FPS).
        // Resolution policy is applied independently above, so 30/60 FPS does
        // not implicitly enable or disable the native resolution controller.
        uint64_t p = 0; static int nlog_nier;
        uint32_t want = target > 60 ? 1 : (uint32_t)(60 / target), want_mode = want - 1, cur_mode = 0;
        if (rd((uint64_t)(uintptr_t)(base + display + 0x504), &cur_mode, sizeof cur_mode) && cur_mode != want_mode && (cur_mode == 0 || cur_mode == 1)) {
            uint32_t *dst = (uint32_t *)(uintptr_t)(base + display + 0x504);
            dm_guest_write_prepare(dst, sizeof *dst);
            __atomic_store_n(dst, want_mode, __ATOMIC_RELAXED);
        }
        if (rd((uint64_t)(uintptr_t)(base + display), &p, sizeof p) && p) {
            uint64_t a = p + 0x9c160; uint32_t cur = 0;
            if (rd(a, &cur, sizeof cur) && cur != want && (cur == 1 || cur == 2)) {
                uint32_t *dst = (uint32_t *)(uintptr_t)a;
                dm_guest_write_prepare(dst, sizeof *dst); __atomic_store_n(dst, want, __ATOMIC_RELAXED);
                if (nlog_nier++ < 8) LOG("main: NieR frame interval %u → %u (%d fps; %s)", cur, want, target, src);
            }
        }
    }
    if (fb.n) fb_tick(target, src);
    if (uq.base) unity_vsync_tick(target, src);
    if (lanoire.base) lanoire_tick(target, src);
    if (fs_flip.base) fromsoft_flipper_tick(target, src);
    if (low_rate_flag) {
        static int nlog_lrf;
        uint64_t a = (uint64_t)(uintptr_t)(base + low_rate_flag);
        uint8_t cur = 0, want = target < 40 ? 1 : 0;
        if (rd(a, &cur, sizeof cur) && cur <= 1 && cur != want) {
            uint8_t *p = (uint8_t *)(uintptr_t)a;
            dm_guest_write_prepare(p, sizeof *p); __atomic_store_n(p, want, __ATOMIC_RELAXED);
            if (nlog_lrf++ < 8) LOG("main: low-FPS mode flag %u → %u (%d fps; %s)", cur, want, target, src);
        }
    }
    for (int r = 0; r < nrow; r++) {
        const lock_t *L = rows[r]; uint64_t obj = (uint64_t)(uintptr_t)base;
        if (L->ptr_off && (!rd((uint64_t)(uintptr_t)(base + L->ptr_off), &obj, sizeof obj) || !obj)) continue;   // not created yet
        if (L->flag) { uint8_t b; if (!rd(obj + (L->flag >> 8), &b, 1) || !(b & (L->flag & 0xff))) continue; }   // the object's flag is off (Unreal: no fixed frame rate in use)
        if (L->kind == VSYNCS_U8) {
            uint64_t a = obj + L->field;
            uint8_t cur, want = target >= 60 ? 1 : 2;
            if (!rd(a, &cur, sizeof cur) || cur == want || (cur != 1 && cur != 2)) continue;
            uint8_t *p = (uint8_t *)(uintptr_t)a;
            dm_guest_write_prepare(p, sizeof *p); __atomic_store_n(p, want, __ATOMIC_RELAXED);
            if (nlog[r] < 8) { nlog[r]++; LOG("main: %s %u → %u vsyncs (%d fps; %s)", L->what, cur, want, target, src); }
            continue;
        }
        if (L->kind == FPS_MODE_U8) {
            uint64_t a = obj + L->field;
            uint8_t cur, want = target >= 120 ? 2 : target >= 60 ? 1 : 0;
            if (!rd(a, &cur, sizeof cur) || cur == want || cur > 2) continue;
            uint8_t *p = (uint8_t *)(uintptr_t)a;
            dm_guest_write_prepare(p, sizeof *p); __atomic_store_n(p, want, __ATOMIC_RELAXED);
            if (nlog[r] < 8) { nlog[r]++; LOG("main: %s %u → %u (%d fps; %s)", L->what, cur, want, target, src); }
            continue;
        }
        if (L->kind == FPS_MODE_I32) {
            uint64_t a = obj + L->field;
            uint32_t cur, want = target >= 120 ? 3 : target >= 60 ? 2 : 1;
            if (!rd(a, &cur, sizeof cur) || cur == want || cur > 8) continue;
            uint32_t *p = (uint32_t *)(uintptr_t)a;
            dm_guest_write_prepare(p, sizeof *p); __atomic_store_n(p, want, __ATOMIC_RELAXED);
            if (nlog[r] < 8) { nlog[r]++; LOG("main: %s %u → %u (%d fps; %s)", L->what, cur, want, target, src); }
            continue;
        }
        if (L->kind == DRAGON_FPS_MODE_U32) {
            uint64_t a = obj + L->field;
            uint32_t cur, want = target >= 120 ? 1 : target >= 60 ? 3 : 4;
            if (!rd(a, &cur, sizeof cur) || cur == want || cur < 1 || cur > 4) continue;
            uint32_t *p = (uint32_t *)(uintptr_t)a;
            dm_guest_write_prepare(p, sizeof *p); __atomic_store_n(p, want, __ATOMIC_RELAXED);
            if (nlog[r] < 8) { nlog[r]++; LOG("main: %s %u → %u (%d fps; %s)", L->what, cur, want, target, src); }
            continue;
        }
        if (L->kind == FPS_F64) {
            for (int c = 0; c < L->copies; c++) {
                uint64_t a = obj + L->field + 8 * (uint64_t)c; double cur, want = target;
                if (!rd(a, &cur, sizeof cur)) break;
                if (cur == want || !(cur >= 10 && cur <= 120)) continue;   // already set, or not set yet
                double *p = (double *)(uintptr_t)a;
                dm_guest_write_prepare(p, sizeof *p); __atomic_store_n((uint64_t *)p, *(uint64_t *)&want, __ATOMIC_RELAXED);
                if (nlog[r] < 8) { nlog[r]++; LOG("main: %s%s %g → %d fps (%s)", L->what, L->copies > 1 ? (c ? " (reported rate)" : " (target)") : "", cur, target, src); }
            }
            continue;
        }
        for (int c = 0; c < L->copies; c++) {
            uint64_t a = obj + L->field + 4 * (uint64_t)c; uint32_t cur, want; char was[16];
            if (!rd(a, &cur, sizeof cur)) break;
            if (L->kind == FPS_F32 || L->kind == MS_F32) {
                int ms = L->kind == MS_F32; float f, w = ms ? ms_want(target) : (float)target; memcpy(&f, &cur, sizeof f); memcpy(&want, &w, sizeof want);
                if (cur == want || !(ms ? f >= 8 && f <= 100 : f >= 10 && f <= 120)) continue;   // already set, or not set yet (RE Engine: 6000 at boot; Unreal: 0 = no limit until the config sets it)
                snprintf(was, sizeof was, ms ? "%.3f ms" : "%g", f);
            } else if (L->kind == SECS_F32 || L->kind == SINGLE_VBLANK_SECS_F32 || L->kind == CAP_SECS_F32) {
                // A verified fresh-stamp wait already waits once. At one vblank
                // per frame, the elapsed-time test can only reject an early wake.
                // CAP_SECS_F32 only lowers an active render-thread period below the
                // target (leaving stock values like 22 ms untouched at 30 fps).
                float f, w = L->kind == SINGLE_VBLANK_SECS_F32 && target >= 60 ? 0.0f
                           : L->kind == CAP_SECS_F32 ? ms_want(target) * 1e-3f
                           : 1.0f / (float)target;
                memcpy(&f, &cur, sizeof f); memcpy(&want, &w, sizeof want);
                if (cur == want || !(f >= 1.0f / 120 && f <= 0.1f) || (L->kind == CAP_SECS_F32 && f <= w)) continue;   // not set yet (0 before the game's first frame), or already <= cap
                snprintf(was, sizeof was, "%.5f s", f);
            } else if (L->kind == TICKS_U32) {
                want = L->scale / (uint32_t)target;
                if (cur == want || cur < L->scale / 120 || cur > L->scale / 10) continue;
                snprintf(was, sizeof was, "%u", cur);
            } else if (L->kind == MODE_U32) {
                want = 1;
                if (cur) continue;   // already 1, or not this switch: 0 is the engine's default
                snprintf(was, sizeof was, "%u", cur);
            } else {
                int fps = L->kind == FPS_I32;
                want = fps ? (uint32_t)target : target > 60 ? 1 : 60 / (uint32_t)target;   // above 60 the display link paces it: a vsync count stays 1
                uint32_t value = !cur && L->kind == VSYNCS_DEFAULT2_I32 ? 2 : cur;   // Monolith's zero means its native two-vsync default
                if (value == want || value < (fps ? 10u : 1u) || value > (fps ? 120u : 4u)) continue;
                snprintf(was, sizeof was, "%u", cur);
            }
            uint32_t *p = (uint32_t *)(uintptr_t)a;
            dm_guest_write_prepare(p, sizeof *p); __atomic_store_n(p, want, __ATOMIC_RELAXED);
            if (nlog[r] < 8) { nlog[r]++; char now[24];
                if (L->kind == MS_F32) snprintf(now, sizeof now, "%.3f ms (%d fps)", ms_want(target), target);
                else if (L->kind == SECS_F32 || L->kind == SINGLE_VBLANK_SECS_F32 || L->kind == CAP_SECS_F32) {
                    float secs; memcpy(&secs, &want, sizeof secs);
                    if (secs == 0) snprintf(now, sizeof now, "one vblank (%d fps)", target);
                    else snprintf(now, sizeof now, "%.5f s (%d fps)", secs, target);
                }
                else if (L->kind == TICKS_U32) snprintf(now, sizeof now, "%u (%d fps)", want, target);
                else if (L->kind == MODE_U32) snprintf(now, sizeof now, "1 (%d fps)", target);
                else snprintf(now, sizeof now, "%u%s", L->kind == FPS_F32 ? (unsigned)target : want, L->kind == FPS_F32 || L->kind == FPS_I32 ? " fps" : " vsyncs");
                LOG("main: %s%s %s → %s (%s)", L->what, L->copies > 1 ? (!strncmp(L->what, "Unreal ", 7) ? (c ? " (render thread)" : " (game thread)") : (c ? " (backup)" : "")) : "", was, now, src); }
        }
    }
}

// The Mac's DM_CTL "cvarf <main offset> <value>" (hle_hid.c), for trying an Unreal console variable while the game runs: the TAutoConsoleVariable at main+offset holds at +0x10
// the pointer to its value, the game thread's copy then the render thread's; both are set to the float
void dm_ctl_cvar_f32(uint64_t off, float v) {
    for (int i = 0; i < g_nmod; i++) if (!strcmp(g_mod[i].name, "main")) {
        uint64_t obj; if (!rd((uint64_t)(uintptr_t)(g_mod[i].base + off + 0x10), &obj, sizeof obj) || !obj) { LOG("DM_CTL: cvarf main+%#llx: no value pointer yet", (unsigned long long)off); return; }
        for (int c = 0; c < 2; c++) { float *p = (float *)(uintptr_t)(obj + 4 * (uint64_t)c); dm_guest_write_prepare(p, sizeof *p); *p = v; }
        LOG("DM_CTL: cvarf main+%#llx = %g (both copies at %#llx)", (unsigned long long)off, v, (unsigned long long)obj);
    }
}
// "peek <guest address> <count>": count floats (and their bits) from guest memory, read safely, to the log
void dm_ctl_peek(uint64_t a, int n) {
    for (int i = 0; i < n && i < 64; i += 4) {
        uint32_t w[4] = {0}; int k = n - i < 4 ? n - i : 4;
        if (!rd(a + 4 * (uint64_t)i, w, 4 * (size_t)k)) { LOG("DM_CTL: peek %#llx: not readable", (unsigned long long)(a + 4 * (uint64_t)i)); return; }
        float f[4]; memcpy(f, w, sizeof f);
        LOG("DM_CTL: peek %#llx: %g %g %g %g (%08x %08x %08x %08x)", (unsigned long long)(a + 4 * (uint64_t)i), f[0], f[1], f[2], f[3], w[0], w[1], w[2], w[3]);
    }
}
// "memdump <guest address> <bytes> <path>": guest memory to a file, read safely (stops at the first unreadable page)
void dm_ctl_memdump(uint64_t a, uint64_t n, const char *path) {
    FILE *f = fopen(path, "wb"); if (!f) { LOG("[RED] DM_CTL: memdump: cannot open %s", path); return; }
    static uint8_t buf[1 << 16]; uint64_t done = 0;
    while (done < n) { size_t k = n - done < sizeof buf ? (size_t)(n - done) : sizeof buf; if (!rd(a + done, buf, k)) break; fwrite(buf, 1, k, f); done += k; }
    fclose(f); LOG("DM_CTL: memdump %#llx: %llu of %llu bytes → %s", (unsigned long long)a, (unsigned long long)done, (unsigned long long)n, path);
}
// "cvari <main offset> <value>": the same for an int console variable
void dm_ctl_cvar_i32(uint64_t off, int32_t v) {
    for (int i = 0; i < g_nmod; i++) if (!strcmp(g_mod[i].name, "main")) {
        uint64_t obj; if (!rd((uint64_t)(uintptr_t)(g_mod[i].base + off + 0x10), &obj, sizeof obj) || !obj) { LOG("DM_CTL: cvari main+%#llx: no value pointer yet", (unsigned long long)off); return; }
        for (int c = 0; c < 2; c++) { int32_t *p = (int32_t *)(uintptr_t)(obj + 4 * (uint64_t)c); dm_guest_write_prepare(p, sizeof *p); *p = v; }
        LOG("DM_CTL: cvari main+%#llx = %d (both copies at %#llx)", (unsigned long long)off, v, (unsigned long long)obj);
    }
}
