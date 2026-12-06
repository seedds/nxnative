// Exercise the loader's real screen-shape state, without game files or a GPU.
#include "../loader.c"
#include <assert.h>

struct dm_flags g_flag;
uint64_t now_ns(void) { return 0; }
void gate_register(uint64_t a, const char *k, int n, uint64_t o) { (void)a; (void)k; (void)n; (void)o; }
void hlecount_seal(void) {}
void dm_exl_sync_all(void) {}
void *hlecount_wrap(const char *kind, const char *name, void *fn) { (void)kind; (void)name; return fn; }
uint64_t resolve_import(module_t *m, const char *name) { (void)m; (void)name; return 0; }
int hle_implements(const char *name) { (void)name; return 0; }
int svc_nro_deactivate(module_t *m) { m->loaded = 0; return 1; }
int dm_guest_file_map_bss(const char *name, void *base, size_t len) { (void)name; (void)base; (void)len; return 0; }
static uint32_t present_w, present_h;
void mtl_present_screen(uint32_t w, uint32_t h) { present_w = w; present_h = h; }

static uint8_t memory[0x8000];
static uint32_t word(unsigned off) {
    uint32_t v;
    memcpy(&v, dm_fps_state + off, sizeof v);
    return v;
}
static void check(int wide, const char *aspect, uint32_t w, uint32_t h, uint32_t lw, uint32_t lh) {
    memset(memory, 0, sizeof memory);
    module_t m = {.base = memory, .size = sizeof memory, .key_page_size = 0x4000,
                  .fps_state_off = 0x4000, .screen_wide = (uint32_t)wide, .step_max = 3};
    strcpy(m.name, "main");
    install_fps_state(&m);
    assert(dm_fps_step_max == 3);   // preserve upstream frame-step capability alongside screen shape
    if (aspect) setenv("DM_SCREEN_ASPECT", aspect, 1); else unsetenv("DM_SCREEN_ASPECT");
    present_w = present_h = 0;
    dm_fps_state_apply();
    assert(present_w == w && present_h == h);
    assert(word(0xa0) == (wide ? w : 0) && word(0xa4) == lw);
    assert(word(0xa8) == (wide && w ? 720 : 0));
    assert(word(0x48) == (wide ? 0 : h) && word(0x4c) == lh);
}
int main(void) {
    setenv("DM_FPS_TARGET", "0", 1);
    setenv("DM_RENDER_SCALE", "1", 1);
    unsetenv("DM_SCREEN_HUD"); unsetenv("DM_SCREEN_FOV"); unsetenv("DM_SCREEN_ASPECT_SITES");
    check(1, "2.333333", 2520, 1080, 1680, 0);
    check(1, "2.166667", 2340, 1080, 1560, 0);
    check(0, "1.43", 1920, 1344, 0, 896);
    check(0, "2.333333", 0, 0, 0, 0); // no matching stubs: never force presentation wider
    check(1, "1.43", 0, 0, 0, 0);     // horizontal stubs never read the taller-screen fields
    const char *off[] = {NULL, "0", "auto", "nan", "inf", "2.6", "2.2junk", "-2"};
    for (unsigned i = 0; i < sizeof off / sizeof *off; i++) check(1, off[i], 0, 0, 0, 0);
    puts("Screen shape: build gating, horizontal/taller state isolation and invalid inputs: OK");
    return 0;
}
