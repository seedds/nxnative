// Internal render resolution kept in game memory: some Switch ports render their 3D scene into targets of a fixed size and scale it to the output, a size the host can raise
// on a machine with GPU time to spare. The scale is the profile's render_res, a percentage of the output (DM_RENDER_RES overrides; 0 = leave the game's own size).
// Called on every present (hle_nvn.c), as hle_uecvar.c; the game sets its values after boot and may set them again, so each is written whenever it differs.
// The view size comes from Unreal's r.DynamicRes.MaxScreenPercentage and MinScreenPercentage, found by name in any build (dm/tools/ue_cvar.py, main's fixups UE_CVAR:<name>).
// The scene extent is a constant of the game's own: fixed addresses, so each row runs only on the main build it was found in (AGENTS.md). Without a row nothing is written:
// raising the percentages alone grows the view past textures that keep the old size (a stretched picture)
#include "hle.h"
#include <mach/mach.h>

// A row: the scene texture extent the renderer copies from a constant in main's read-only data (which the loader leaves writable, loader.c map_image) into a global.
// The extent is made big enough for the docked output at the scale; the view at a scale of 100 is then the output's own size.
static const struct { const char *build, *what; uint32_t extent_const, extent_global; } k_res[] = {
    // Hogwarts Legacy 1.0.4 (Unreal Engine 4.27): the scene renderer (main+0x5df36f0, render thread) copies the constant (1280, 720) at main+0x7cd2530 to main+0xa35318c, the
    // extent every scene texture is created with (main+0x5e99bec, +0x5f0702c, +0x5f74850, +0x1fb1484 read it), whatever the screen percentage; its only other reader (main+0x5df405c)
    // stores it to the same place. The Switch device profile sets r.DynamicRes.MaxScreenPercentage 66.66 and MinScreenPercentage 50 docked (1280x720 or less of 1920x1080), 100
    // handheld. The extent alone changes nothing; with the percentages, 1920x1080 docked on the Mac, GPU 10.7 ms a frame at 60 fps (M1 Pro). 1.0.5's addresses are not known
    { "2980e59c32a0e147b47dc3a65dc2ec28", "Hogwarts Legacy scene extent", 0x7cd2530, 0xa35318c },
};
#define NRES ((int)(sizeof k_res / sizeof k_res[0]))
static const char *const k_pct[2] = { "r.DynamicRes.MaxScreenPercentage", "r.DynamicRes.MinScreenPercentage" };

static int rd(uint64_t a, void *out, size_t n) { vm_size_t got = 0; return a >= 0x1000 && vm_read_overwrite(mach_task_self(), (vm_address_t)a, n, (vm_address_t)out, &got) == KERN_SUCCESS && got == n; }
static void wr32(uint32_t *p, uint32_t v) { dm_guest_write_prepare(p, sizeof *p); __atomic_store_n(p, v, __ATOMIC_RELAXED); }

void dm_render_res_tick(void) {
    static int state = -2, row = -1, scale, nlog; static uint8_t *base; static uint32_t ext[2]; static uint64_t pct_off[2]; static const char *src;
    if (state == -1) return;
    if (state == -2) {
        state = -1;
        for (int i = 0; i < g_nmod; i++) if (!strcmp(g_mod[i].name, "main"))
            for (int k = 0; k < NRES; k++) if (!strcmp(g_mod[i].build_id, k_res[k].build)) { row = k; base = g_mod[i].base; }
        const char *e = getenv("DM_RENDER_RES"); int s = e ? atoi(e) : DM_GAME_RENDER_RES; src = e ? "DM_RENDER_RES" : "game profile render_res";
        if (s != 0 && (s < 50 || s > 200)) { LOG("[RED] DM_RENDER_RES=%s: must be 0 or 50 to 200; leaving the game's render size", e); s = 0; }
        if (!s) { if (row >= 0) LOG("main: %s left as the game sets it (%s)", k_res[row].what, src); return; }
        if (row < 0) { LOG("[RED] main: no render resolution row for this main build (hle_renderres.c); %s %d%% not applied", src, s); return; }
        for (int v = 0; v < 2; v++)
            if (!(pct_off[v] = dm_ue_cvar(k_pct[v]))) { LOG("[RED] main: Unreal %s not found in main by the rewriter (ue_cvar.py); %s %d%% not applied", k_pct[v], src, s); return; }
        // the output the extent is made for: 1920x1080 docked, or DM_RENDER_OUT=<W>x<H> when the game's own output is changed (Unreal: -DPCVars=r.setres=<W>x<H>)
        int ow = 1920, oh = 1080; const char *ro = getenv("DM_RENDER_OUT"); if (ro && sscanf(ro, "%dx%d", &ow, &oh) != 2) { ow = 1920; oh = 1080; }
        scale = s; ext[0] = (uint32_t)((ow * s + 99) / 100 + 7) & ~7u; ext[1] = (uint32_t)((oh * s + 99) / 100 + 7) & ~7u; state = 0;
        LOG("main: %s and Unreal screen percentages → %d%% of the output, scene textures %ux%u (%s)", k_res[row].what, s, ext[0], ext[1], src);
    }
    // The extent: the constant first (the renderer copies it whenever its settings change), then the global it was already copied to
    uint32_t *c = (uint32_t *)(base + k_res[row].extent_const), *g = (uint32_t *)(base + k_res[row].extent_global), cur[2];
    if (rd((uint64_t)(uintptr_t)c, cur, sizeof cur) && (cur[0] != ext[0] || cur[1] != ext[1])) { wr32(c, ext[0]); wr32(c + 1, ext[1]); }
    if (rd((uint64_t)(uintptr_t)g, cur, sizeof cur) && cur[0] && (cur[0] != ext[0] || cur[1] != ext[1])) { wr32(g, ext[0]); wr32(g + 1, ext[1]); }
    // The percentages, both copies of each (the object holds at +0x10 the pointer to the game thread's value, then the render thread's), once the variables exist
    float want = (float)scale; uint32_t wb; memcpy(&wb, &want, sizeof wb);
    for (int v = 0; v < 2; v++) {
        uint64_t val; if (!rd((uint64_t)(uintptr_t)(base + pct_off[v] + 0x10), &val, sizeof val) || !val) continue;   // not created yet
        for (int k = 0; k < 2; k++) {
            uint32_t now, *p = (uint32_t *)(uintptr_t)(val + 4 * (uint64_t)k);
            if (!rd((uint64_t)(uintptr_t)p, &now, sizeof now) || now == wb) continue;
            float f; memcpy(&f, &now, sizeof f);
            wr32(p, wb);
            if (nlog < 8) { nlog++; LOG("main: Unreal %s (%s thread) %g → %d (%s)", k_pct[v], k ? "render" : "game", f, scale, src); }
        }
    }
}
