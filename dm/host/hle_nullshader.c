// Diagnostic for FINAL FANTASY RESONANCE's null pixel shader (GitHub issue #1424; dm/games/0100606026F12000/patches.py): what the RHI command list holds when the parameters of a null
// shader are met. Runs only on that path, so a frame without one pays nothing. Attached only for the build its addresses were found in; reads guest memory, writes none.
//   Command: +0 vtable, +8 next. Parameters (main+0x68d4780): +0x10 shader, +0x38 / +0x40 resource parameters (16 bytes each) and count. Pipeline state (main+0x68d62c8): +0x10 vertex
//   declaration, +0x18 vertex shader, +0x20 pixel shader, +0xdc a flag byte, then 24 bits of its recorder's return address >> 2 (the stub in patches.py). List: +0x28 first command.
#include "hle.h"
#include "dm.h"
#include <mach/mach.h>
#include <stdatomic.h>
#include <string.h>

enum { OBS_NULL_SHADER = 20, MAX_WALKS = 400, MAX_KINDS = 48, MAX_CMDS = 200000 };
#define MAIN_BUILD "84e182f72ee1da4f477804bd05b54c15"
#define VT_PARAMS 0x68d4780ull
#define VT_PSO 0x68d62c8ull

static int rd(uint64_t a, void *out, size_t n) {
    vm_size_t got = 0;
    return a >= 0x100000000ull && !(a & 7) && vm_read_overwrite(mach_task_self(), (vm_address_t)a, n, (vm_address_t)out, &got) == KERN_SUCCESS && got == n;
}
static void dump(const char *what, uint64_t a, size_t n) {
    enum { ROW = 32 };   // bytes a line
    uint64_t w[ROW / 8];
    for (size_t o = 0; o < n; o += ROW) {
        if (!rd(a + o, w, sizeof w)) { LOG("[nullshader]   %s %#llx+%#zx: not readable", what, (unsigned long long)a, o); return; }
        char hex[2 * ROW + 1]; const uint8_t *b = (const uint8_t *)w;
        for (size_t i = 0; i < ROW; i++) snprintf(hex + 2 * i, 3, "%02x", b[i]);
        LOG("[nullshader]   %s %#llx+%#zx: %s", what, (unsigned long long)a, o, hex);
    }
}
// UTF-16 text at a (Unreal's names), when it starts with four printable characters
static void text(const char *what, uint64_t a) {
    uint16_t s[64]; char out[65]; int n = 0;
    if (!rd(a, s, sizeof s)) return;
    while (n < 64 && s[n] >= 0x20 && s[n] < 0x7f) { out[n] = (char)s[n]; n++; }
    out[n] = 0;
    if (n >= 4) LOG("[nullshader]   %s text: %s", what, out);
}
static void recorder(const char *what, uint64_t main_base, uint64_t size, uint32_t word) {
    // The address is known modulo 64 MB: the candidates are the offsets in main after a bl
    uint64_t low = (uint64_t)(word >> 8) << 2, first = (low - main_base) & 0x3ffffff;
    for (uint64_t off = first; off >= 4 && off < size; off += 0x4000000) {
        uint32_t ins;
        memcpy(&ins, (const void *)(main_base + off - 4), 4);
        if (ins >> 26 == 0x25) LOG("[nullshader]   %s recorded by main+%#llx", what, (unsigned long long)off);
    }
}

static uint64_t g_base, g_size;
static void null_shader(uint64_t *regs, int param) {
    static _Atomic unsigned hits; static struct { uint64_t vs; uint32_t from; } seen[MAX_KINDS]; static int nseen;
    (void)param;
    unsigned n = atomic_fetch_add(&hits, 1) + 1;   // the RHI thread runs the list; seen[] is its own
    if (n % 1000 == 0) LOG("[nullshader] %u so far", n);
    if (n > MAX_WALKS) return;
    uint64_t cmd = regs[0], c = 0, pso = 0, prev = 0, w[2];
    if (!rd(regs[1] + 0x28, &c, 8)) return;
    int i = 0;
    for (; c && c != cmd && i < MAX_CMDS; i++) {
        if (!rd(c, w, sizeof w)) break;
        if (w[0] == g_base + VT_PSO) { prev = pso; pso = c; }
        c = w[1];
    }
    uint64_t p[28] = {0};   // the pipeline state command, 0xe0 bytes
    int have = c == cmd && pso && rd(pso, p, sizeof p);
    uint32_t word = (uint32_t)(p[27] >> 32);
    for (int k = 0; k < nseen; k++) if (seen[k].vs == p[3] && seen[k].from == word) return;
    if (nseen == MAX_KINDS) return;
    seen[nseen].vs = p[3]; seen[nseen++].from = word;
    LOG("[nullshader] hit %u, kind %d: command %d of the list, pipeline state %s: vertex shader %#llx, pixel shader %#llx, geometry shader %#llx", n, nseen, i, have ? "found" : "not found",
        (unsigned long long)p[3], (unsigned long long)p[4], (unsigned long long)p[5]);
    if (have) { recorder("pipeline state", g_base, g_size, word); dump("pipeline state", pso, 0xe0); dump("vertex shader", p[3], 0x140); }
    if (prev && rd(prev, p, sizeof p)) {
        LOG("[nullshader]   pipeline state before it: vertex shader %#llx, pixel shader %#llx", (unsigned long long)p[3], (unsigned long long)p[4]);
        recorder("the one before", g_base, g_size, (uint32_t)(p[27] >> 32));
        if (p[4]) dump("pixel shader before", p[4], 0x140);
    }
    uint64_t q[9];
    if (!rd(cmd, q, sizeof q)) return;
    unsigned cnt = (uint32_t)q[8];
    LOG("[nullshader]   %u resource parameters", cnt);
    for (unsigned k = 0; k < cnt && k < 8; k++) {
        uint64_t e[2], ub[12], l[8]; char what[32];
        if (!rd(q[7] + 16 * k, e, sizeof e)) break;
        snprintf(what, sizeof what, "parameter %u (%#llx)", k, (unsigned long long)e[1]);
        dump(what, e[0], sizeof ub);
        if (!rd(e[0], ub, sizeof ub)) continue;
        for (int j = 1; j < 12; j++) {   // one of them is the uniform buffer's layout, whose name is text
            snprintf(what, sizeof what, "parameter %u +%#x", k, 8 * j);
            if (!rd(ub[j], l, sizeof l)) continue;
            dump(what, ub[j], sizeof l); text(what, ub[j]);
            for (int m = 0; m < 8; m++) text(what, l[m]);
        }
    }
}
static void first(uint64_t *regs, int param) {   // main is found at the first hit: the modules are loaded by then
    for (int i = 0; !g_base && i < g_nmod; i++) if (!strcmp(g_mod[i].name, "main") && !strcasecmp(g_mod[i].build_id, MAIN_BUILD)) {
        g_size = 0x5f00000; g_base = (uint64_t)g_mod[i].base;   // main's code
    }
    if (g_base) null_shader(regs, param);
}
__attribute__((constructor)) static void null_shader_init(void) { gate_obs_set(OBS_NULL_SHADER, first); }
