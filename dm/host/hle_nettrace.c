// DM_NET_TRACE: one log line for each call the game makes into the network-facing services (nn::ldn, nifm, account, oe, friends, socket, nsd, pctl, settings, ssl) and one for
// what the host answered, so a single run shows why a game decides its local or online play is unavailable. On by default under DM_NETWORK=lan or vlan, DM_NET_TRACE=0 turns it
// off, DM_NET_TRACE=1 turns it on in any mode. Each function logs its first 16 calls, then the calls whose number is a power of two.
// The same binding answers from the local play table (localplay.h): an import with an entry for the network mode returns the entry's result and outputs instead of calling
// the host's implementation.
// How: every import resolution passes hlecount_wrap (hle_count.c), which asks nettrace_wrap. A watched import is bound to slot k of dm_nettrace_slots, a pool assembled at
// build time (no code is written at run time, so it works on iOS as on the Mac, and for NROs loaded later): the slot enters the big host stack (dm_bigstack_enter) with its
// own second half as the implementation, which puts k in w15 and jumps to dm_nettrace_thunk. The thunk keeps x0-x8 and q0-q7, asks dm_nettrace_enter, and either calls the
// real implementation with them or takes the table's answer, then reports the result to dm_nettrace_exit. Stack arguments are not carried over, as for dm_bigstack_enter.
// Which imports: the network services above by default; a "trace" list in the local play table (or DM_NET_TRACE_PREFIXES for one run) replaces that set, e.g.
// ["_ZN2nn", "_ZNK2nn", "-_ZN2nn2os"] for every nn:: call but nn::os, so a run can be widened or narrowed without building again.
#include "dm.h"
#include "localplay.h"
#include "online.h"
#include <stddef.h>
#include <stdatomic.h>
#include <unistd.h>

#define NT_MAX 4096
#define NT_STR(x) NT_STR_(x)
#define NT_STR_(x) #x
typedef struct { void *fn; const char *name; _Atomic unsigned calls; int told; const lp_entry *entry; } nt_ent;
static nt_ent g_nt[NT_MAX];
static unsigned g_nnt;
static int g_nton = -1;
static __thread unsigned g_nt_call;
extern char dm_nettrace_slots[];

// Slot k (16 bytes): adr x16, its second half; b dm_bigstack_enter; second half: movz w15, #k; b dm_nettrace_thunk
__asm__(".text\n.p2align 4\n"
        ".globl _dm_nettrace_slots\n.private_extern _dm_nettrace_slots\n"
        "_dm_nettrace_slots:\n"
        ".set nt_k, 0\n"
        ".rept " NT_STR(NT_MAX) "\n"
        "    adr x16, 1f\n"
        "    b _dm_bigstack_enter\n"
        "1:  movz w15, #nt_k\n"
        "    b _dm_nettrace_thunk\n"
        ".set nt_k, nt_k + 1\n"
        ".endr\n");

// Frame (0x100 bytes): +0x00 x0-x8, +0x48 the slot, +0x50 q0-q7, +0xd0 the result x0 / x1, +0xe0 q0, +0xf0 x29 / x30
__asm__(".text\n.p2align 2\n"
        ".globl _dm_nettrace_thunk\n.private_extern _dm_nettrace_thunk\n"
        "_dm_nettrace_thunk:\n"
        "    sub sp, sp, #0x100\n"
        "    stp x29, x30, [sp, #0xf0]\n"
        "    add x29, sp, #0xf0\n"
        "    stp x0, x1, [sp, #0x00]\n"
        "    stp x2, x3, [sp, #0x10]\n"
        "    stp x4, x5, [sp, #0x20]\n"
        "    stp x6, x7, [sp, #0x30]\n"
        "    stp x8, x15, [sp, #0x40]\n"
        "    stp q0, q1, [sp, #0x50]\n"
        "    stp q2, q3, [sp, #0x70]\n"
        "    stp q4, q5, [sp, #0x90]\n"
        "    stp q6, q7, [sp, #0xb0]\n"
        "    mov w0, w15\n"
        "    mov x1, sp\n"
        "    bl _dm_nettrace_enter\n"
        "    cbz x0, 1f\n"
        "    mov x16, x0\n"
        "    ldp q0, q1, [sp, #0x50]\n"
        "    ldp q2, q3, [sp, #0x70]\n"
        "    ldp q4, q5, [sp, #0x90]\n"
        "    ldp q6, q7, [sp, #0xb0]\n"
        "    ldp x0, x1, [sp, #0x00]\n"
        "    ldp x2, x3, [sp, #0x10]\n"
        "    ldp x4, x5, [sp, #0x20]\n"
        "    ldp x6, x7, [sp, #0x30]\n"
        "    ldr x8, [sp, #0x40]\n"
        "    blr x16\n"
        "    stp x0, x1, [sp, #0xd0]\n"
        "    str q0, [sp, #0xe0]\n"
        "1:\n"
        "    ldr w0, [sp, #0x48]\n"
        "    add x1, sp, #0xd0\n"
        "    mov x2, sp\n"
        "    bl _dm_nettrace_exit\n"
        "    ldp x0, x1, [sp, #0xd0]\n"
        "    ldr q0, [sp, #0xe0]\n"
        "    ldp x29, x30, [sp, #0xf0]\n"
        "    add sp, sp, #0x100\n"
        "    ret\n");

static int nt_on(void) {
    if (g_nton < 0) {
        const char *t = getenv("DM_NET_TRACE"), *m = getenv("DM_NETWORK");
        if (t && *t) g_nton = strcmp(t, "0") != 0;
        else g_nton = m && (!strcmp(m, "lan") || !strcmp(m, "vlan"));
        if (g_nton) LOG("trace: network calls are logged (DM_NET_TRACE=0 turns it off)");
    }
    return g_nton;
}
// The network-facing services: traced when no list says otherwise, and the only imports an "unanswered" line is written for.
static int nt_network(const char *name) {
    static const char *const prefixes[] = {"_ZN2nn3ldn", "_ZN2nn4nifm", "_ZN2nn7account", "_ZNK2nn7account", "_ZN2nn2oe", "_ZN2nn7friends", "_ZNK2nn7friends",
                                           "_ZN2nn6socket", "_ZN2nn3nsd", "_ZN2nn4pctl", "_ZN2nn8settings", "_ZN2nn3ssl", "_ZN2nn4lp2p"};
    for (size_t i = 0; i < sizeof prefixes / sizeof *prefixes; i++)
        if (!strncmp(name, prefixes[i], strlen(prefixes[i]))) return 1;
    return 0;
}
static lp_table g_lp;
static int nt_watched(const char *name) { return g_lp.has_trace ? lp_traced(&g_lp, name) : nt_network(name); }
static int nt_logs(unsigned n) { return n <= 16 || !(n & (n - 1)); }

static int g_lp_loaded;
static unsigned g_lp_mode;
static int lp_read(const char *path, lp_table *t) {
    FILE *f = fopen(path, "rb");
    if (!f) { LOG("[RED] localplay: cannot open %s", path); return -1; }
    char *buf = NULL; size_t n = 0, cap = 0; size_t r;
    do { if (n + 65536 > cap) { cap = cap ? cap * 2 : 131072; buf = realloc(buf, cap); } r = fread(buf + n, 1, cap - n, f); n += r; } while (r > 0);
    fclose(f);
    char err[160];
    int bad = lp_parse(buf, n, t, err, sizeof err);
    free(buf);
    if (bad) LOG("[RED] localplay: %s is not a valid table (%s); it is not used", path, err);
    return bad;
}
static void lp_load(void) {
    if (g_lp_loaded) return;
    g_lp_loaded = 1;
    g_lp_mode = lp_mode_of(getenv("DM_NETWORK"));
    const char *base = getenv("DM_LOCALPLAY_TABLE"), *over = getenv("DM_LOCALPLAY_OVERRIDE");
    if (base && *base && !lp_read(base, &g_lp)) LOG("localplay: table %s, %d entries, from %s", g_lp.version, g_lp.count, base);
    if (over && *over && !access(over, R_OK)) {
        lp_table o;
        if (!lp_read(over, &o)) {
            int n = o.count; char version[64]; snprintf(version, sizeof version, "%s", o.version);
            if (!g_lp.version[0]) snprintf(g_lp.version, sizeof g_lp.version, "%s", version);
            lp_merge(&g_lp, &o);
            LOG("localplay: override %s, %d entries, from %s", version, n, over);
        }
    }
    // DM_NET_TRACE_PREFIXES=_ZN2nn,-_ZN2nn2os (comma separated) replaces the tables' trace list for one run.
    const char *env = getenv("DM_NET_TRACE_PREFIXES");
    if (env && *env) {
        char *list = strdup(env), *save = NULL;
        lp_table t = {0};
        t.has_trace = 1;
        for (char *p = strtok_r(list, ", ", &save); p; p = strtok_r(NULL, ", ", &save)) {
            t.trace = realloc(t.trace, (size_t)(t.ntrace + 1) * sizeof *t.trace);
            t.trace[t.ntrace++] = strdup(p);
        }
        free(list);
        lp_merge(&g_lp, &t);
    }
    if (g_lp.has_trace) {
        char seen[512] = ""; size_t at = 0;
        for (int i = 0; i < g_lp.ntrace && at < sizeof seen - 1; i++)
            at += (size_t)snprintf(seen + at, sizeof seen - at, "%s%s", i ? " " : "", g_lp.trace[i]);
        LOG("trace: imports traced by list (%s): %s", env && *env ? "DM_NET_TRACE_PREFIXES" : "local play table", seen);
    }
}

// The implementation to call with the saved registers, or NULL when the table answered: its outputs are written and the result is in frame[26..29] (x0, x1, q0).
void *dm_nettrace_enter(unsigned k, uint64_t *frame) {
    nt_ent *e = &g_nt[k];
    unsigned n = atomic_fetch_add(&e->calls, 1) + 1;
    g_nt_call = g_nton > 0 && nt_logs(n) ? n : 0;
    if (g_nt_call) LOG("trace: %s(%#llx, %#llx, %#llx, %#llx) call %u", e->name, (unsigned long long)frame[0], (unsigned long long)frame[1], (unsigned long long)frame[2],
                       (unsigned long long)frame[3], n);
    if (!e->entry || dm_online_owns(e->name)) return e->fn;
    lp_apply(e->entry, frame);
    frame[26] = e->entry->result; frame[27] = frame[28] = frame[29] = 0;
    if (g_nt_call) LOG("trace: %s answered by the local play table %s", e->name, g_lp.version);
    return NULL;
}
void dm_nettrace_exit(unsigned k, const uint64_t *ret, const uint64_t *args) {
    nt_ent *e = &g_nt[k];
    unsigned n = g_nt_call;
    uint32_t res = (uint32_t)ret[0];
    if (!e->entry && g_lp_mode == LP_MODE_VLAN && nt_network(e->name) && lp_failed_result(e->name, res) && !e->told) {
        e->told = 1;
        LOG("unanswered: %s -> %#x (no local play table entry)", e->name, res);
    }
    if (!n) return;
    char out[48] = "";
    const char *p = strchr(e->name + 4, 'E');
    if (args[0] && p && !strncmp(p, "EPb", 3)) snprintf(out, sizeof out, ", *arg0 = %u", *(const uint8_t *)args[0]);
    else if (args[0] && p && !strncmp(p, "EPi", 3)) snprintf(out, sizeof out, ", *arg0 = %d", *(const int32_t *)args[0]);
    LOG("trace: %s -> x0 %#llx x1 %#llx%s (call %u)", e->name, (unsigned long long)ret[0], (unsigned long long)ret[1], out, n);
}

// Called for every import as it is bound (startup relocation, or an NRO's under the loader's module lock, so one at a time).
void *nettrace_wrap(const char *name, void *fn) {
    if (!fn || !name) return fn;
    lp_load();
    if (!nt_watched(name)) return fn;
    const lp_entry *entry = lp_lookup(&g_lp, name, g_lp_mode);
    if (!nt_on() && !entry && !(g_lp_mode == LP_MODE_VLAN && nt_network(name))) return fn;
    for (unsigned i = 0; i < g_nnt; i++) if (g_nt[i].fn == fn && !strcmp(g_nt[i].name, name)) return dm_nettrace_slots + 16 * i;
    if (g_nnt == NT_MAX) {
        static int once;
        if (!once++) LOG("[RED] trace: more than %d imports to trace or answer, %s and the rest are bound unwatched", NT_MAX, name);
        return fn;
    }
    unsigned i = g_nnt;
    g_nt[i].fn = fn; g_nt[i].name = name; g_nt[i].entry = entry;
    atomic_thread_fence(memory_order_release);
    g_nnt = i + 1;
    return dm_nettrace_slots + 16 * i;
}
void nettrace_loaded(void) {
    if (g_nnt) LOG("trace: %u imports traced or answered", g_nnt);
}
