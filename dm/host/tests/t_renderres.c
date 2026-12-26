// Exercise the render resolution row's build gate and its writes (scene extent constant and global, the two screen percentages found by name) against sparse synthetic module memory.
#include "../hle_renderres.c"
#include <assert.h>
#include <sys/mman.h>
#include <sys/wait.h>
#include <unistd.h>

static module_t g_mods[1];
module_t *g_mod = g_mods;
int g_nmod;
static int writes, no_cvars;
void dm_guest_write_prepare(void *p, size_t n) { (void)p; assert(n == 4); writes++; }
// The rewriter's lookup (hle_uecvar.c): the objects at Hogwarts Legacy 1.0.4's offsets, or none
uint64_t dm_ue_cvar(const char *name) {
    if (no_cvars) return 0;
    return !strcmp(name, "r.DynamicRes.MaxScreenPercentage") ? 0xa42b660 : !strcmp(name, "r.DynamicRes.MinScreenPercentage") ? 0xa42b648 : 0;
}

// 0: 100 %; 1: 0 (the game's own); 2: another main build; 3: 150 %; 4: the rewriter found no variables
static void check(int which) {
    size_t len = 0xb000000;
    uint8_t *base = mmap(NULL, len, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
    assert(base != MAP_FAILED);
    g_nmod = 1; strcpy(g_mod[0].name, "main"); g_mod[0].base = base;
    strcpy(g_mod[0].build_id, which == 2 ? "0980e59c32a0e147b47dc3a65dc2ec28" : "2980e59c32a0e147b47dc3a65dc2ec28");
    setenv("DM_RENDER_RES", which == 1 ? "0" : which == 3 ? "150" : "100", 1);
    no_cvars = which == 4;
    uint32_t *c = (uint32_t *)(base + 0x7cd2530), *g = (uint32_t *)(base + 0xa35318c);
    c[0] = g[0] = 1280; c[1] = g[1] = 720;
    float pct[4] = {66.66f, 66.66f, 50, 50};
    *(uintptr_t *)(base + 0xa42b660 + 0x10) = (uintptr_t)pct;
    *(uintptr_t *)(base + 0xa42b648 + 0x10) = (uintptr_t)(pct + 2);
    dm_render_res_tick();
    if (which == 1 || which == 2 || which == 4) assert(writes == 0 && c[0] == 1280 && g[1] == 720 && pct[0] == 66.66f);
    else {
        uint32_t w = which == 3 ? 2880 : 1920, h = which == 3 ? 1624 : 1080; float p = which == 3 ? 150 : 100;
        assert(c[0] == w && c[1] == h && g[0] == w && g[1] == h);
        assert(pct[0] == p && pct[1] == p && pct[2] == p && pct[3] == p && writes == 8);
        dm_render_res_tick(); assert(writes == 8);   // nothing differs: no writes
        pct[1] = 66.66f; g[0] = 1280; dm_render_res_tick(); assert(pct[1] == p && g[0] == w && writes == 11);   // the game set them again
    }
    munmap(base, len);
}

int main(void) {
    // Each process starts the one-time initialization with a fresh build and setting.
    for (int i = 0; i < 5; i++) {
        pid_t p = fork(); assert(p >= 0);
        if (!p) { check(i); _exit(0); }
        int status; assert(waitpid(p, &status, 0) == p); assert(WIFEXITED(status) && WEXITSTATUS(status) == 0);
    }
    puts("render resolution: ok");
    return 0;
}
