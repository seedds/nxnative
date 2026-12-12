// the loader's module table (loader.c), which crash.c's report walks: empty by default, or populated by unit tests
#include "../dm.h"
module_t *g_mod;
int g_nmod;
module_t *module_of(const void *p) {
    uint64_t a = (uint64_t)(uintptr_t)p;
    for (int i = 0; i < g_nmod; i++) {
        uint64_t b = (uint64_t)(uintptr_t)g_mod[i].base;
        if (a >= b && a < b + g_mod[i].size) return &g_mod[i];
    }
    return 0;
}
