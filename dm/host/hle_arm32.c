// 32-bit ARM (AArch32) runtime, 32-bit Horizon SVC adapter, and AAPCS-VFP <-> AAPCS64 HLE/OpenGL ABI bridge.
// Guest 32-bit memory lives inside a 4 GiB reserved window (g_guest32_base, held in x28 during translated execution).
// Every host HLE / GL / libc symbol gets a synthetic 32-bit trampoline address ARM32_HLE_BASE + slot*4;
// indirect jumps to that range enter arm32_hle_dispatch(), which marshals AAPCS-VFP args to the 64-bit host C function.
#define DM_ARM32_IMPL
#include "hle.h"
#include "arm32.h"
#include <mach-o/getsect.h>
#include <stdatomic.h>
#include <sys/mman.h>

int g_is_arm32;
uint8_t *g_guest32_base;
arm32_mod_desc_t *g_arm32_mod_dir[65536];

static _Atomic uint32_t g_tls32_next = ARM32_TLS_START;
static _Atomic uint32_t g_aux32_next = ARM32_AUX_START;
static __thread arm32_ctx_t g_arm32_ctx;
static __thread int g_arm32_ctx_init;

uint64_t svc_dispatch(int num, uint64_t *regs);
uint64_t guest_ticks(void);

void arm32_runtime_init(void) {
    if (g_guest32_base) return;
    // Reserve 4 GiB + 64 KiB guard so any uxtw + small offset cannot wrap into unrelated host memory
    g_guest32_base = mmap(NULL, 0x100010000ULL, PROT_NONE, MAP_PRIVATE | MAP_ANON, -1, 0);
    if (g_guest32_base == MAP_FAILED) die("arm32: cannot reserve 4 GiB guest address space (errno %d)", errno);
    if (mprotect(g_guest32_base + ARM32_TLS_START, ARM32_TLS_SIZE, PROT_READ | PROT_WRITE))
        die("arm32: mprotect TLS pool failed (errno %d)", errno);
    if (mprotect(g_guest32_base + ARM32_AUX_START, ARM32_AUX_SIZE, PROT_READ | PROT_WRITE))
        die("arm32: mprotect aux pool failed (errno %d)", errno);
    // Commit 4 MiB for the main thread's guest stack at the start of ARM32_STACK_START
    if (mprotect(g_guest32_base + ARM32_STACK_START, 0x00400000u, PROT_READ | PROT_WRITE))
        die("arm32: mprotect main stack failed (errno %d)", errno);
    LOG("arm32: reserved 4 GiB guest window at %p", g_guest32_base);
}

void arm32_register_module(arm32_mod_desc_t *desc) {
    if (!desc || !desc->text_size) return;
    if (!desc->thumb_off && desc->thumb_count > 0 && desc->tr_off) {
        uint32_t min_even = 0, span = 0;
        if (arm32_thumb_table_plan(desc, &min_even, &span)) {
            uint32_t *tab = (uint32_t *)malloc((size_t)span * sizeof(uint32_t));
            if (tab) arm32_thumb_table_fill(desc, tab, min_even, span);
        }
    }
    uint32_t first = desc->guest_base >> 16;
    uint32_t last = (desc->guest_base + desc->text_size - 1u) >> 16;
    for (uint32_t p = first; p <= last; p++) g_arm32_mod_dir[p] = desc;
}

uint32_t arm32_alloc_aux(size_t size, size_t align) {
    if (align < 4) align = 4;
    uint32_t cur = atomic_load(&g_aux32_next), next;
    do {
        uint32_t aligned = (cur + (uint32_t)align - 1u) & ~((uint32_t)align - 1u);
        next = aligned + (uint32_t)size;
        if (next > ARM32_AUX_START + ARM32_AUX_SIZE) die("arm32: aux pool exhausted");
    } while (!atomic_compare_exchange_weak(&g_aux32_next, &cur, next));
    return next - (uint32_t)size;
}

uint32_t arm32_dup_str(const char *s) {
    if (!s) return 0;
    // Cache small static strings (glGetString etc.) so repeated calls don't grow aux pool
    static struct { const char *host; uint32_t g32; } cache[128];
    static pthread_mutex_t mu = PTHREAD_MUTEX_INITIALIZER;
    static int nc;
    pthread_mutex_lock(&mu);
    for (int i = 0; i < nc; i++) if (cache[i].host == s || !strcmp(cache[i].host, s)) { uint32_t r = cache[i].g32; pthread_mutex_unlock(&mu); return r; }
    size_t n = strlen(s) + 1;
    uint32_t g32 = arm32_alloc_aux(n, 4);
    memcpy(arm32_ptr(g32), s, n);
    if (nc < 128) { cache[nc].host = strdup(s); cache[nc].g32 = g32; nc++; }
    pthread_mutex_unlock(&mu);
    return g32;
}

arm32_ctx_t *arm32_thread_ctx(void) { return &g_arm32_ctx; }

void arm32_thread_init(uint32_t stack_top32) {
    arm32_ctx_t *c = &g_arm32_ctx;
    memset(c, 0, sizeof *c);
    uint32_t tlr32 = atomic_fetch_add(&g_tls32_next, 0x1000u);
    if (tlr32 + 0x1000u > ARM32_TLS_START + ARM32_TLS_SIZE) die("arm32: TLS pool exhausted");
    uint8_t *tlr = g_guest32_base + tlr32;
    memset(tlr, 0, 0x1000u);
    // Horizon 32-bit TLR: current thread object pointer at +0x1FC (verified in RF4S sdk.bin)
    *(uint32_t *)(tlr + 0x1FC) = tlr32 + 0x200u;
    *(uint32_t *)(tlr + 0x1F8) = tlr32 + 0x200u; // harmless backup
    // Copy current thread handle if already initialized in host TLR, and point g_keytlr to 32-bit TLR
    uint8_t *host_tlr = (uint8_t *)pthread_getspecific(g_keytlr);
    if (host_tlr && *(uint32_t *)(host_tlr + 0x110)) {
        *(uint32_t *)(tlr + 0x110) = *(uint32_t *)(host_tlr + 0x110);
    } else {
        // Host-spawned helper threads (e.g. dm_guest_thread_spawn) have no Horizon thread handle;
        // assign a unique non-zero tag so SDK mutexes (SignalEvent, etc.) see a valid owner.
        static _Atomic uint32_t g_aux_tid = 0x1F000u;
        *(uint32_t *)(tlr + 0x110) = atomic_fetch_add(&g_aux_tid, 1u);
    }
    // Host-created helpers keep the inline ThreadType instead of entering the SDK thread startup.
    // ARM32 SDK mutexes read its handle at +0xf0 (SDK 9.3.1 and 16.2.4). A zero owner lets
    // another thread enter while a movie callback is signalling a MultiWait holder.
    *(uint32_t *)(tlr + 0x200 + 0xf0) = *(uint32_t *)(tlr + 0x110);
    pthread_setspecific(g_keytlr, tlr);

    c->r[13] = stack_top32;
    c->tls32 = tlr32;
    c->svc_tramp = (void *)arm32_svc_trampoline;
    c->fallback_tramp = (void *)arm32_fallback_trampoline;
    c->cntpct_tramp = (void *)arm32_cntpct_trampoline;
    c->hle_tramp = (void *)arm32_hle_trampoline;
    c->mod_dir = g_arm32_mod_dir;
    c->guest_base = g_guest32_base;
    g_arm32_ctx_init = 1;
}

uint32_t arm32_call_ctx(arm32_ctx_t *ctx, uint32_t fn_addr32) {
    uint32_t saved_lr = ctx->r[14];
    ctx->r[14] = ARM32_RETURN_SENTINEL;
    arm32_enter(ctx, fn_addr32);
    ctx->r[14] = saved_lr;
    return ctx->r[0];
}

uint32_t arm32_call6(uint32_t fn_addr32, uint32_t r0, uint32_t r1, uint32_t r2, uint32_t r3, uint32_t s0, uint32_t s1) {
    arm32_ctx_t *ctx = &g_arm32_ctx;
    if (!g_arm32_ctx_init) die("arm32_call before arm32_thread_init");
    // Save outer guest registers so re-entrant calls from inside HLE handlers preserve caller state.
    uint32_t saved_r[16];
    uint32_t saved_nzcv = ctx->nzcv, saved_qge = ctx->q_ge, saved_fnzcv = ctx->fpscr_nzcv, saved_fpscr = ctx->fpscr;
    uint8_t saved_v[16 * 16];
    memcpy(saved_r, ctx->r, sizeof saved_r);
    memcpy(saved_v, ctx->v, sizeof saved_v);
    uint32_t sp = (ctx->r[13] - 16u) & ~7u;
    *(uint32_t *)(g_guest32_base + sp + 0) = s0;
    *(uint32_t *)(g_guest32_base + sp + 4) = s1;
    ctx->r[0] = r0; ctx->r[1] = r1; ctx->r[2] = r2; ctx->r[3] = r3;
    ctx->r[13] = sp;
    ctx->r[14] = ARM32_RETURN_SENTINEL;
    arm32_enter(ctx, fn_addr32);
    uint32_t ret = ctx->r[0];
    memcpy(ctx->r, saved_r, sizeof saved_r);
    memcpy(ctx->v, saved_v, sizeof saved_v);
    ctx->nzcv = saved_nzcv; ctx->q_ge = saved_qge; ctx->fpscr_nzcv = saved_fnzcv; ctx->fpscr = saved_fpscr;
    return ret;
}

uint32_t arm32_call(uint32_t fn_addr32, uint32_t r0, uint32_t r1, uint32_t r2, uint32_t r3) {
    return arm32_call6(fn_addr32, r0, r1, r2, r3, 0, 0);
}

uint64_t arm32_read_cntpct(void) { return guest_ticks(); }

static const char *arm32_pc_desc(uint32_t pc, uint32_t *out_off) {
    arm32_mod_desc_t *d = g_arm32_mod_dir[pc >> 16];
    if (d && pc >= d->guest_base && pc < d->guest_base + d->image_size) {
        if (out_off) *out_off = pc - d->guest_base;
        return d->name;
    }
    if (out_off) *out_off = pc;
    return "?";
}

void *arm32_resolve_slow(arm32_ctx_t *ctx) {
    uint32_t pc = ctx->r[15];
    void *target = arm32_thumb_target(g_arm32_mod_dir[pc >> 16], pc);
    if (target) return target;
    uint32_t off = 0, lroff = 0;
    const char *m = arm32_pc_desc(ctx->r[15], &off);
    const char *lm = arm32_pc_desc(ctx->r[14], &lroff);
    die("arm32: bad branch target %#x (%s+%#x) lr=%#x (%s+%#x) sp=%#x r0=%#x r1=%#x r2=%#x r3=%#x",
        ctx->r[15], m, off, ctx->r[14], lm, lroff, ctx->r[13], ctx->r[0], ctx->r[1], ctx->r[2], ctx->r[3]);
}

uint32_t arm32_fallback_insn(uint32_t pc, uint32_t raw_word, arm32_ctx_t *ctx) {
    uint32_t off = 0, lroff = 0;
    const char *m = arm32_pc_desc(pc, &off);
    const char *lm = arm32_pc_desc(ctx->r[14], &lroff);
    if (raw_word == 0xE7FFDEFEu || raw_word == 0xE7F000F0u) {
        die("arm32: guest TRAP (%#010x) at %s+%#x (pc=%#x lr=%s+%#x sp=%#x r0=%#x r1=%#x)",
            raw_word, m, off, pc, lm, lroff, ctx->r[13], ctx->r[0], ctx->r[1]);
    }
    die("[RED] arm32: unimplemented ARM32 instruction %#010x at %s+%#x (pc=%#x lr=%s+%#x r0=%#x r1=%#x)",
        raw_word, m, off, pc, lm, lroff, ctx->r[0], ctx->r[1]);
    return 0;
}

// ---- 32-bit Horizon SVC Adapter ----
// Translates Horizon 32-bit SVC register conventions (verified against RF4S sdk.bin) into 64-bit svc_dispatch().
static inline uint64_t g32_to_host(uint32_t a) { return a ? (uint64_t)(uintptr_t)(g_guest32_base + (uint64_t)a) : 0; }
static inline uint32_t host_to_g32(uint64_t a) {
    if (!a) return 0;
    uintptr_t b = (uintptr_t)g_guest32_base;
    if (a >= b && a < b + 0x100000000ULL) return (uint32_t)(a - b);
    return (uint32_t)a;
}

void arm32_svc_dispatch(uint32_t num, arm32_ctx_t *ctx) {
    uint64_t r[32] = {0};
    uint32_t *g = ctx->r;
    switch (num) {
    case 0x01: // SetHeapSize: in r1=size; out r0=res, r1=addr32
        r[1] = g[1];
        svc_dispatch(0x01, r);
        g[0] = (uint32_t)r[0]; g[1] = host_to_g32(r[1]);
        return;
    case 0x02: // SetMemoryPermission(addr, size, perm)
        r[0] = g32_to_host(g[0]); r[1] = g[1]; r[2] = g[2];
        svc_dispatch(0x02, r);
        g[0] = (uint32_t)r[0];
        return;
    case 0x03: // SetMemoryAttribute(addr, size, mask, attr)
        r[0] = g32_to_host(g[0]); r[1] = g[1]; r[2] = g[2]; r[3] = g[3];
        svc_dispatch(0x03, r);
        g[0] = (uint32_t)r[0];
        return;
    case 0x04: case 0x05: // MapMemory / UnmapMemory(dst, src, size)
        r[0] = g32_to_host(g[0]); r[1] = g32_to_host(g[1]); r[2] = g[2];
        svc_dispatch((int)num, r);
        g[0] = (uint32_t)r[0];
        return;
    case 0x06: { // QueryMemory(MemoryInfo *out [r0], PageInfo *pout, addr [r2]) -> r0=res, r1=pageinfo
        uint64_t *mi = (uint64_t *)arm32_ptr(g[0]);
        r[0] = (uint64_t)(uintptr_t)mi; r[1] = 0; r[2] = g32_to_host(g[2]);
        svc_dispatch(0x06, r);
        if (r[0] == 0 && mi) {
            // Convert MemoryInfo.addr (field 0, uint64_t) from host pointer to 32-bit guest offset
            uintptr_t b = (uintptr_t)g_guest32_base;
            if (mi[0] >= b && mi[0] < b + 0x100000000ULL) mi[0] -= b;
            else if (mi[0] >= b + 0x100000000ULL) mi[0] = 0x100000000ULL;
        }
        g[0] = (uint32_t)r[0]; g[1] = (uint32_t)r[1];
        return;
    }
    case 0x07: // ExitProcess
        svc_dispatch(0x07, r);
        return;
    case 0x08: // CreateThread: in r0=prio, r1=entry, r2=arg, r3=stack_top, r4=core -> out r0=res, r1=handle
        r[1] = g32_to_host(g[1]); r[2] = g[2]; r[3] = g32_to_host(g[3]); r[4] = (int32_t)g[0]; r[5] = (int32_t)g[4];
        svc_dispatch(0x08, r);
        g[0] = (uint32_t)r[0]; g[1] = (uint32_t)r[1];
        return;
    case 0x09: case 0x0A: case 0x11: case 0x12: case 0x16: case 0x17: case 0x19: // single handle/void SVCs
        r[0] = g[0];
        svc_dispatch((int)num, r);
        g[0] = (uint32_t)r[0];
        return;
    case 0x0B: // SleepThread(int64_t ns in r0:r1)
        r[0] = ((uint64_t)g[1] << 32) | g[0];
        svc_dispatch(0x0B, r);
        return;
    case 0x0C: // GetThreadPriority(out*, handle [r1]) -> r0=res, r1=prio
        r[1] = g[1];
        svc_dispatch(0x0C, r);
        g[0] = (uint32_t)r[0]; g[1] = (uint32_t)r[1];
        return;
    case 0x0D: // SetThreadPriority(handle [r0], prio [r1])
        r[0] = g[0]; r[1] = g[1];
        svc_dispatch(0x0D, r);
        g[0] = (uint32_t)r[0];
        return;
    case 0x0E: // GetThreadCoreMask(handle [r2]) -> r0=res, r1=core, r2:r3=mask
        r[2] = g[2];
        svc_dispatch(0x0E, r);
        g[0] = (uint32_t)r[0]; g[1] = (uint32_t)r[1]; g[2] = (uint32_t)r[2]; g[3] = (uint32_t)(r[2] >> 32);
        return;
    case 0x0F: // SetThreadCoreMask(handle [r0], core [r1], mask [r2:r3])
        r[0] = g[0]; r[1] = (int32_t)g[1]; r[2] = ((uint64_t)g[3] << 32) | g[2];
        svc_dispatch(0x0F, r);
        g[0] = (uint32_t)r[0];
        return;
    case 0x10: // GetCurrentProcessorNumber -> r0
        svc_dispatch(0x10, r);
        g[0] = (uint32_t)r[0];
        return;
    case 0x13: case 0x14: // MapSharedMemory / UnmapSharedMemory(handle, addr, size, perm)
        r[0] = g[0]; r[1] = g32_to_host(g[1]); r[2] = g[2]; r[3] = g[3];
        svc_dispatch((int)num, r);
        g[0] = (uint32_t)r[0];
        return;
    case 0x15: // CreateTransferMemory(addr [r1], size [r2], perm [r3]) -> r0=res, r1=handle
        r[1] = g32_to_host(g[1]); r[2] = g[2]; r[3] = g[3];
        svc_dispatch(0x15, r);
        g[0] = (uint32_t)r[0]; g[1] = (uint32_t)r[1];
        return;
    case 0x18: // WaitSynchronization: r0:r3=timeout, r1=handles*, r2=num -> r0=res, r1=idx
        r[1] = g32_to_host(g[1]); r[2] = g[2]; r[3] = ((uint64_t)g[3] << 32) | g[0];
        svc_dispatch(0x18, r);
        g[0] = (uint32_t)r[0]; g[1] = (uint32_t)r[1];
        return;
    case 0x1A: // ArbitrateLock(owner [r0], addr [r1], self [r2])
        r[0] = g[0]; r[1] = g32_to_host(g[1]); r[2] = g[2];
        svc_dispatch(0x1A, r);
        g[0] = (uint32_t)r[0];
        return;
    case 0x1B: // ArbitrateUnlock(addr [r0])
        r[0] = g32_to_host(g[0]);
        svc_dispatch(0x1B, r);
        g[0] = (uint32_t)r[0];
        return;
    case 0x1C: // WaitProcessWideKeyAtomic(addr [r0], cv [r1], self [r2], timeout [r3:r4])
        r[0] = g32_to_host(g[0]); r[1] = g32_to_host(g[1]); r[2] = g[2]; r[3] = ((uint64_t)g[4] << 32) | g[3];
        svc_dispatch(0x1C, r);
        g[0] = (uint32_t)r[0];
        return;
    case 0x1D: // SignalProcessWideKey(cv [r0], count [r1])
        r[0] = g32_to_host(g[0]); r[1] = (int32_t)g[1];
        svc_dispatch(0x1D, r);
        g[0] = (uint32_t)r[0];
        return;
    case 0x1E: // GetSystemTick -> r0:r1
        svc_dispatch(0x1E, r);
        g[0] = (uint32_t)r[0]; g[1] = (uint32_t)(r[0] >> 32);
        return;
    case 0x1F: // ConnectToNamedPort(name [r1]) -> r0=res, r1=handle
        r[1] = g32_to_host(g[1]);
        svc_dispatch(0x1F, r);
        g[0] = (uint32_t)r[0]; g[1] = (uint32_t)r[1];
        return;
    case 0x21: { // SendSyncRequest(handle [r0]) -> message is at TLR[0..0x100)
        extern Result sf_send_sync_request(uint32_t h, uint32_t *m, uint64_t size);
        g[0] = sf_send_sync_request(g[0], (uint32_t *)arm32_ptr(ctx->tls32), 0x100);
        return;
    }
    case 0x22: { // SendSyncRequestWithUserBuffer(buf [r0], size [r1], handle [r2])
        extern Result sf_send_sync_request(uint32_t h, uint32_t *m, uint64_t size);
        g[0] = sf_send_sync_request(g[2], (uint32_t *)arm32_ptr(g[0]), g[1]);
        return;
    }
    case 0x25: // GetThreadId(handle [r1]) -> r0=res, r1:r2=tid
        r[1] = g[1];
        svc_dispatch(0x25, r);
        g[0] = (uint32_t)r[0]; g[1] = (uint32_t)r[1]; g[2] = (uint32_t)(r[1] >> 32);
        return;
    case 0x26: { // Break(reason, ptr, size)
        uint32_t poff = 0, loff = 0, val = (g[1] && g[2] == 4) ? *(const uint32_t *)arm32_ptr(g[1]) : 0;
        const char *pm = arm32_pc_desc(ctx->r[15], &poff), *lm = arm32_pc_desc(ctx->r[14], &loff);
        LOG("arm32 Break at %s+%#x lr=%s+%#x r0=%#x r1=%#x(*=%#x) r2=%#x fp=%#x sp=%#x", pm, poff, lm, loff, g[0], g[1], val, g[2], g[11], g[13]);
        // Walk ARM32 stack up to next 64 KiB boundary (never cross stack top guard page)
        char bt[512] = {0}; int pos = 0;
        uint32_t sp = g[13], sp_lim = (sp + 0x10000u) & ~0xffffu;
        if (sp_lim - sp > 0x400) sp_lim = sp + 0x400;
        for (uint32_t a = sp; a + 4 <= sp_lim && pos < 440; a += 4) {
            if (a < ARM32_MOD_START || a >= ARM32_HEAP_START + ARM32_HEAP_SIZE) break;
            uint32_t w = *(const uint32_t *)arm32_ptr(a);
            uint32_t moff = 0; const char *mn = arm32_pc_desc(w, &moff);
            if (mn && mn[0] != '?') pos += snprintf(bt + pos, sizeof bt - (size_t)pos, " [+0x%x]%s+%#x", a - sp, mn, moff);
        }
        if (pos) LOG("arm32 stack:%s", bt);
        r[0] = g[0]; r[1] = g32_to_host(g[1]); r[2] = g[2];
        svc_dispatch(0x26, r);
        return;
    }
    case 0x27: // OutputDebugString(ptr, len)
        r[0] = g32_to_host(g[0]); r[1] = g[1];
        svc_dispatch(0x27, r);
        g[0] = (uint32_t)r[0];
        return;
    case 0x29: { // GetInfo: r1=id, r2=handle, r0:r3=subid -> r0=res, r1:r2=val
        uint32_t id = g[1];
        r[1] = id; r[2] = g[2]; r[3] = ((uint64_t)g[3] << 32) | g[0];
        svc_dispatch(0x29, r);
        uint64_t v = r[1];
        // Convert address InfoTypes to 32-bit guest addresses
        if (r[0] == 0 && (id == 2 /*AliasAddr*/ || id == 4 /*HeapAddr*/ || id == 12 /*AslrAddr*/ || id == 14 /*StackAddr*/ || id == 19 /*UserExcAddr*/))
            v = host_to_g32(v);
        g[0] = (uint32_t)r[0]; g[1] = (uint32_t)v; g[2] = (uint32_t)(v >> 32);
        return;
    }
    case 0x2C: case 0x2D: // MapPhysicalMemory / UnmapPhysicalMemory(addr, size)
        r[0] = g32_to_host(g[0]); r[1] = g[1];
        svc_dispatch((int)num, r);
        g[0] = (uint32_t)r[0];
        return;
    case 0x34: // WaitForAddress(addr [r0], arb_type [r1], value [r2], timeout [r3:r4])
        r[0] = g32_to_host(g[0]); r[1] = g[1]; r[2] = g[2]; r[3] = ((uint64_t)g[4] << 32) | g[3];
        svc_dispatch(0x34, r);
        g[0] = (uint32_t)r[0];
        return;
    case 0x35: // SignalToAddress(addr [r0], sig_type [r1], value [r2], count [r3])
        r[0] = g32_to_host(g[0]); r[1] = g[1]; r[2] = g[2]; r[3] = (int32_t)g[3];
        svc_dispatch(0x35, r);
        g[0] = (uint32_t)r[0];
        return;
    case 0x45: // CreateEvent() -> r0=res, r1=write_handle, r2=read_handle
        svc_dispatch(0x45, r);
        g[0] = (uint32_t)r[0]; g[1] = (uint32_t)r[1]; g[2] = (uint32_t)r[2];
        return;
    default:
        r[0] = g[0]; r[1] = g[1]; r[2] = g[2]; r[3] = g[3];
        svc_dispatch((int)num, r);
        g[0] = (uint32_t)r[0];
        return;
    }
}

// ---- 32-bit <-> 64-bit HLE / OpenGL ABI Bridge ----

typedef void (*arm32_custom_fn)(arm32_ctx_t *ctx, void *host_fn);

typedef struct {
    const char *name;        // ARM32 symbol name
    const char *host_name;   // optional AArch64 swhle/swforce name (NULL = same as name)
    const char *sig;         // "ret:args" for generic AAPCS-VFP marshaller (NULL if custom)
    arm32_custom_fn custom;  // optional custom marshaller
    int is_force;            // 1 = force takeover even if sdk defines it
} arm32_bridge_ent;

// Look up raw 64-bit host function pointer in __DATA,swhle or __DATA,swforce
static void *find_host_fn(const char *name, int *out_is_force) {
    unsigned long sz = 0;
    const hle_force_ent *fe = (const hle_force_ent *)getsectiondata(DM_HOST_IMAGE, "__DATA", "swforce", &sz);
    for (unsigned long i = 0; fe && i < sz / sizeof *fe; i++) {
        if (!strcmp(fe[i].name, name) && fe[i].fn) {
            if (out_is_force) *out_is_force = 1;
            return fe[i].fn;
        }
    }
    const hle_ent *he = (const hle_ent *)getsectiondata(DM_HOST_IMAGE, "__DATA", "swhle", &sz);
    for (unsigned long i = 0; he && i < sz / sizeof *he; i++) {
        if (!strcmp(he[i].name, name) && he[i].fn) {
            if (out_is_force) *out_is_force = 0;
            return he[i].fn;
        }
    }
    // Resolve NVN functions through nvnBootstrapLoader("nvnDeviceGetProcAddress")
    if (!strncmp(name, "nvn", 3) && strcmp(name, "nvnBootstrapLoader")) {
        static void *(*nvn_boot)(const char *);
        static void *(*nvn_gpa)(const void *, const char *);
        if (!nvn_boot) nvn_boot = (void *(*)(const char *))find_host_fn("nvnBootstrapLoader", NULL);
        if (nvn_boot && !nvn_gpa) nvn_gpa = (void *(*)(const void *, const char *))nvn_boot("nvnDeviceGetProcAddress");
        if (nvn_gpa) {
            void *p = nvn_gpa(NULL, name);
            if (p) { if (out_is_force) *out_is_force = 0; return p; }
        }
    }
    return NULL;
}

// 32-bit <-> 64-bit opaque handle table (for nn::fs::FileHandle IMG_HANDLE/VF_HANDLE/dirh_t*, etc.)
// Encodes slot k (1..4095) as 0x40000000 | (k << 4) (16-byte aligned, disjoint from small fds and guest pointers).
#define ARM32_H64_MAX 4096
#define ARM32_H64_TAG 0x40000000u
static uint64_t g_h64_val[ARM32_H64_MAX];
static uint8_t  g_h64_used[ARM32_H64_MAX];
static pthread_mutex_t g_h64_mu = PTHREAD_MUTEX_INITIALIZER;

static uint32_t arm32_h64_intern(uint64_t v) {
    if (!v) return 0;
    if (v <= 0xFFFFFFFFULL && (v & 0xF0000000ULL) != ARM32_H64_TAG) return (uint32_t)v;
    pthread_mutex_lock(&g_h64_mu);
    for (uint32_t i = 1; i < ARM32_H64_MAX; i++) {
        if (!g_h64_used[i]) {
            g_h64_used[i] = 1;
            g_h64_val[i] = v;
            pthread_mutex_unlock(&g_h64_mu);
            return ARM32_H64_TAG | (i << 4);
        }
    }
    pthread_mutex_unlock(&g_h64_mu);
    die("arm32: 64-bit opaque handle table full");
}

static uint64_t arm32_h64_get(uint32_t tok) {
    if ((tok & 0xF000000Fu) == ARM32_H64_TAG) {
        uint32_t i = (tok & 0x0FFFFFF0u) >> 4;
        if (i > 0 && i < ARM32_H64_MAX) {
            pthread_mutex_lock(&g_h64_mu);
            uint64_t v = g_h64_used[i] ? g_h64_val[i] : 0;
            pthread_mutex_unlock(&g_h64_mu);
            return v;
        }
    }
    return (uint64_t)tok;
}

static void arm32_h64_free(uint32_t tok) {
    if ((tok & 0xF000000Fu) == ARM32_H64_TAG) {
        uint32_t i = (tok & 0x0FFFFFF0u) >> 4;
        if (i > 0 && i < ARM32_H64_MAX) {
            pthread_mutex_lock(&g_h64_mu);
            g_h64_used[i] = 0;
            g_h64_val[i] = 0;
            pthread_mutex_unlock(&g_h64_mu);
        }
    }
}

// AAPCS-VFP generic marshaller driven by a pre-compiled arm32_hle_desc_t (parsed once at registration):
//   ret: v (void), i (u32), l (u64 -> r0:r1), R (sret u64 -> *r0), f (float -> s0), d (double -> d0), S (const char* -> dup into aux32), P (host ptr -> g32)
//   arg: i (u32), s (i32 sign-ext), l (u64/i64 pair), f (float), d (double), P (guest32 ptr -> host void*),
//        O (GL ptr-or-offset: < ARM32_MOD_START -> raw intptr, else arm32_ptr),
//        Z (out size_t* : passes &uint64_t, writes back uint32_t to *g32),
//        Q (out handle* : passes &uint64_t, interns 64-bit handle into 32-bit token and writes back to *g32),
//        H (in opaque 64-bit handle from 32-bit token),
//        X (in opaque 64-bit handle from 32-bit token, freed after call)
static void arm32_marshal_compiled(arm32_ctx_t *ctx, void *fn, const arm32_hle_desc_t *d) {
    uint64_t ia[12] = {0};
    double fa[8] = {0};
    int ni = 0, nf = 0;

    int gpr = 0;        // next ARM32 integer arg reg (0..3)
    int vfp_s = 0;      // next ARM32 single VFP reg (0..15)
    uint32_t sp = ctx->r[13];
    uint32_t stk_off = 0;

    uint64_t out_buf[4]; uint32_t out_g32[4]; uint8_t out_is_h64[4]; int nout = 0;
    uint32_t close_tok = 0;

    #define NEXT_U32() (gpr < 4 ? ctx->r[gpr++] : (*(const uint32_t *)(g_guest32_base + sp + (stk_off += 4) - 4)))
    #define NEXT_U64(dst) do { \
        if (gpr <= 2) { if (gpr & 1) gpr++; uint32_t lo = ctx->r[gpr++]; uint32_t hi = ctx->r[gpr++]; dst = ((uint64_t)hi << 32) | lo; } \
        else { gpr = 4; if (stk_off & 7) stk_off = (stk_off + 7u) & ~7u; \
               uint32_t lo = *(const uint32_t *)(g_guest32_base + sp + stk_off); \
               uint32_t hi = *(const uint32_t *)(g_guest32_base + sp + stk_off + 4); stk_off += 8; \
               dst = ((uint64_t)hi << 32) | lo; } \
    } while (0)

    uint8_t ret_t = d->ret_kind;
    uint32_t sret_g32 = 0;
    // AAPCS32: composite return types > 4 bytes (e.g. 8-byte LanguageCode, TimeSpan, PosixTime, CalendarTime)
    // are returned in memory through a hidden pointer passed in r0, shifting explicit parameters by one register.
    if (ret_t == ARM32_HLE_RET_R) sret_g32 = NEXT_U32();
    uint32_t nargs = d->nargs;
    for (uint32_t k = 0; k < nargs; k++) {
        switch (d->args[k]) {
        case ARM32_HLE_ARG_I: ia[ni++] = NEXT_U32(); break;
        case ARM32_HLE_ARG_S: ia[ni++] = (uint64_t)(int64_t)(int32_t)NEXT_U32(); break;
        case ARM32_HLE_ARG_L: { uint64_t v; NEXT_U64(v); ia[ni++] = v; break; }
        case ARM32_HLE_ARG_P: { uint32_t a = NEXT_U32(); ia[ni++] = (uint64_t)(uintptr_t)arm32_ptr(a); break; }
        case ARM32_HLE_ARG_O: { uint32_t a = NEXT_U32(); ia[ni++] = (a >= ARM32_MOD_START) ? (uint64_t)(uintptr_t)arm32_ptr(a) : (uint64_t)a; break; }
        case ARM32_HLE_ARG_H: { uint32_t tok = NEXT_U32(); ia[ni++] = arm32_h64_get(tok); break; }
        case ARM32_HLE_ARG_X: { uint32_t tok = NEXT_U32(); ia[ni++] = arm32_h64_get(tok); close_tok = tok; break; }
        case ARM32_HLE_ARG_Z:
        case ARM32_HLE_ARG_Q: {
            uint32_t a = NEXT_U32();
            if (a) { out_buf[nout] = *(uint32_t *)arm32_ptr(a); out_g32[nout] = a; out_is_h64[nout] = (d->args[k] == ARM32_HLE_ARG_Q); ia[ni++] = (uint64_t)(uintptr_t)&out_buf[nout]; nout++; }
            else ia[ni++] = 0;
            break;
        }
        case ARM32_HLE_ARG_F: {
            float fv;
            if (vfp_s < 16) { memcpy(&fv, ctx->v + vfp_s * 4, 4); vfp_s++; }
            else { uint32_t raw = *(const uint32_t *)(g_guest32_base + sp + stk_off); stk_off += 4; memcpy(&fv, &raw, 4); }
            fa[nf] = 0.0;
            memcpy(&fa[nf++], &fv, 4);
            break;
        }
        case ARM32_HLE_ARG_D: {
            double dv;
            if (vfp_s & 1) vfp_s++;
            if (vfp_s <= 14) { memcpy(&dv, ctx->v + vfp_s * 4, 8); vfp_s += 2; }
            else { vfp_s = 16; if (stk_off & 7) stk_off = (stk_off + 7u) & ~7u; memcpy(&dv, g_guest32_base + sp + stk_off, 8); stk_off += 8; }
            fa[nf++] = dv;
            break;
        }
        default: break;
        }
    }
    #undef NEXT_U32
    #undef NEXT_U64

    // Zero only unread integer slots up to the call width we use
    uint64_t r64 = 0;
    float rf = 0.0f;
    double rd = 0.0;
    if (d->nf == 0) {
        if (ni <= 4) {
            for (int i = ni; i < 4; i++) ia[i] = 0;
            if (ret_t == ARM32_HLE_RET_F) {
                typedef float (*fn4f_t)(uint64_t,uint64_t,uint64_t,uint64_t);
                rf = ((fn4f_t)fn)(ia[0],ia[1],ia[2],ia[3]);
            } else if (ret_t == ARM32_HLE_RET_D) {
                typedef double (*fn4d_t)(uint64_t,uint64_t,uint64_t,uint64_t);
                rd = ((fn4d_t)fn)(ia[0],ia[1],ia[2],ia[3]);
            } else {
                typedef uint64_t (*fn4_t)(uint64_t,uint64_t,uint64_t,uint64_t);
                r64 = ((fn4_t)fn)(ia[0],ia[1],ia[2],ia[3]);
            }
        } else if (ni <= 8) {
            for (int i = ni; i < 8; i++) ia[i] = 0;
            typedef uint64_t (*fn8_t)(uint64_t,uint64_t,uint64_t,uint64_t,uint64_t,uint64_t,uint64_t,uint64_t);
            r64 = ((fn8_t)fn)(ia[0],ia[1],ia[2],ia[3],ia[4],ia[5],ia[6],ia[7]);
        } else {
            for (int i = ni; i < 12; i++) ia[i] = 0;
            typedef uint64_t (*fn12_t)(uint64_t,uint64_t,uint64_t,uint64_t,uint64_t,uint64_t,uint64_t,uint64_t,uint64_t,uint64_t,uint64_t,uint64_t);
            r64 = ((fn12_t)fn)(ia[0],ia[1],ia[2],ia[3],ia[4],ia[5],ia[6],ia[7],ia[8],ia[9],ia[10],ia[11]);
        }
    } else if (d->flags & ARM32_HLE_F_ALL_FLOAT) {
        for (int i = ni; i < 4; i++) ia[i] = 0;
        for (int i = nf; i < 4; i++) fa[i] = 0.0;
        float f0, f1, f2, f3;
        memcpy(&f0, &fa[0], 4); memcpy(&f1, &fa[1], 4); memcpy(&f2, &fa[2], 4); memcpy(&f3, &fa[3], 4);
        if (ret_t == ARM32_HLE_RET_F) {
            typedef float (*fmixf_t)(uint64_t,uint64_t,uint64_t,uint64_t,float,float,float,float);
            rf = ((fmixf_t)fn)(ia[0],ia[1],ia[2],ia[3],f0,f1,f2,f3);
        } else if (ni == 0 && nf == 4) { typedef uint64_t (*ff4_t)(float,float,float,float); r64 = ((ff4_t)fn)(f0,f1,f2,f3); }
        else if (ni == 1 && nf == 1) { typedef uint64_t (*fif1_t)(uint64_t,float); r64 = ((fif1_t)fn)(ia[0],f0); }
        else if (ni == 1 && nf == 2) { typedef uint64_t (*fif2_t)(uint64_t,float,float); r64 = ((fif2_t)fn)(ia[0],f0,f1); }
        else if (ni == 1 && nf == 4) { typedef uint64_t (*fif4_t)(uint64_t,float,float,float,float); r64 = ((fif4_t)fn)(ia[0],f0,f1,f2,f3); }
        else { typedef uint64_t (*fmix_t)(uint64_t,uint64_t,uint64_t,uint64_t,float,float,float,float); r64 = ((fmix_t)fn)(ia[0],ia[1],ia[2],ia[3],f0,f1,f2,f3); }
    } else {
        for (int i = ni; i < 4; i++) ia[i] = 0;
        for (int i = nf; i < 4; i++) fa[i] = 0.0;
        if (ret_t == ARM32_HLE_RET_D) {
            typedef double (*fdmixd_t)(uint64_t,uint64_t,uint64_t,uint64_t,double,double,double,double);
            rd = ((fdmixd_t)fn)(ia[0],ia[1],ia[2],ia[3],fa[0],fa[1],fa[2],fa[3]);
        } else {
            typedef uint64_t (*fdmix_t)(uint64_t,uint64_t,uint64_t,uint64_t,double,double,double,double);
            r64 = ((fdmix_t)fn)(ia[0],ia[1],ia[2],ia[3],fa[0],fa[1],fa[2],fa[3]);
        }
    }

    if (d->flags & ARM32_HLE_F_HAS_CLOSE) { if (close_tok) arm32_h64_free(close_tok); }
    if (d->flags & ARM32_HLE_F_HAS_OUT) {
        for (int k = 0; k < nout; k++) {
            uint32_t v32 = out_is_h64[k] ? arm32_h64_intern(out_buf[k]) : (uint32_t)out_buf[k];
            *(uint32_t *)arm32_ptr(out_g32[k]) = v32;
        }
    }

    switch (ret_t) {
    case ARM32_HLE_RET_V: break;
    case ARM32_HLE_RET_I: ctx->r[0] = (uint32_t)r64; break;
    case ARM32_HLE_RET_L: ctx->r[0] = (uint32_t)r64; ctx->r[1] = (uint32_t)(r64 >> 32); break;
    case ARM32_HLE_RET_R:
        if (sret_g32) *(uint64_t *)arm32_ptr(sret_g32) = r64;
        ctx->r[0] = sret_g32;
        break;
    case ARM32_HLE_RET_P: ctx->r[0] = host_to_g32(r64); break;
    case ARM32_HLE_RET_S: ctx->r[0] = arm32_dup_str((const char *)(uintptr_t)r64); break;
    case ARM32_HLE_RET_F: memcpy(ctx->v, &rf, 4); break;
    case ARM32_HLE_RET_D: memcpy(ctx->v, &rd, 8); break;
    default: break;
    }
}

// ---- Custom wrappers for functions with pointer-to-pointer or special 32-bit layouts ----
static void custom_glShaderSource(arm32_ctx_t *ctx, void *fn) {
    uint32_t shader = ctx->r[0];
    int32_t count = (int32_t)ctx->r[1];
    const uint32_t *strs32 = (const uint32_t *)arm32_ptr(ctx->r[2]);
    const int32_t *lens = (const int32_t *)arm32_ptr(ctx->r[3]);
    const char *host_strs[64];
    int n = count > 64 ? 64 : (count < 0 ? 0 : count);
    for (int i = 0; i < n; i++) host_strs[i] = (const char *)arm32_ptr(strs32[i]);
    typedef void (*f_t)(uint32_t, int32_t, const char **, const int32_t *);
    ((f_t)fn)(shader, n, host_strs, lens);
}

static void custom_glDebugMessageCallback(arm32_ctx_t *ctx, void *fn) {
    (void)ctx; (void)fn; // no-op: do not pass 32-bit guest fn pointer as 64-bit host callback
}

static void custom_eglChooseConfig(arm32_ctx_t *ctx, void *fn) {
    // eglChooseConfig(dpy, attrib_list, configs_out32, config_size, num_config_out)
    void *dpy = (void *)(uintptr_t)ctx->r[0];
    const int32_t *attribs = (const int32_t *)arm32_ptr(ctx->r[1]);
    uint32_t *cfgs32 = (uint32_t *)arm32_ptr(ctx->r[2]);
    int32_t cfg_sz = (int32_t)ctx->r[3];
    uint32_t sp = ctx->r[13];
    int32_t *num_cfg = (int32_t *)arm32_ptr(*(const uint32_t *)(g_guest32_base + sp));
    void *cfgs64[32] = {0};
    int32_t n = cfg_sz > 32 ? 32 : (cfg_sz < 0 ? 0 : cfg_sz);
    typedef uint32_t (*f_t)(void *, const int32_t *, void **, int32_t, int32_t *);
    uint32_t ok = ((f_t)fn)(dpy, attribs, cfgs32 ? cfgs64 : NULL, n, num_cfg);
    if (ok && cfgs32 && num_cfg) {
        int cnt = *num_cfg < n ? *num_cfg : n;
        for (int i = 0; i < cnt; i++) cfgs32[i] = (uint32_t)(uintptr_t)cfgs64[i];
    }
    ctx->r[0] = ok;
}

static void custom_nn_vi_GetNativeWindow(arm32_ctx_t *ctx, void *fn) {
    // Result GetNativeWindow(void **out_win32, const Layer *layer)
    // NativeWindowHandle is a small opaque token (host pointer -> map via table or 32-bit aux handle)
    uint32_t *out32 = (uint32_t *)arm32_ptr(ctx->r[0]);
    void *layer = arm32_ptr(ctx->r[1]);
    void *win64 = NULL;
    typedef uint32_t (*f_t)(void **, void *);
    uint32_t res = ((f_t)fn)(&win64, layer);
    if (res == 0 && out32) {
        // Store a 32-bit guest handle token (1..N) or aux slot; eglCreateWindowSurface maps it back!
        uint32_t tok = arm32_alloc_aux(16, 8);
        *(uint64_t *)arm32_ptr(tok) = (uint64_t)(uintptr_t)win64;
        *out32 = tok;
    }
    ctx->r[0] = res;
}

static void custom_eglCreateWindowSurface(arm32_ctx_t *ctx, void *fn) {
    void *dpy = (void *)(uintptr_t)ctx->r[0];
    void *cfg = (void *)(uintptr_t)ctx->r[1];
    uint32_t win_tok = ctx->r[2];
    void *win64 = win_tok ? (void *)(uintptr_t)(*(uint64_t *)arm32_ptr(win_tok)) : NULL;
    const int32_t *attribs = (const int32_t *)arm32_ptr(ctx->r[3]);
    typedef void *(*f_t)(void *, void *, void *, const int32_t *);
    void *surf = ((f_t)fn)(dpy, cfg, win64, attribs);
    ctx->r[0] = (uint32_t)(uintptr_t)surf;
}

static void custom_nvnBootstrapLoader(arm32_ctx_t *ctx, void *fn) {
    (void)fn;
    const char *name = (const char *)arm32_ptr(ctx->r[0]);
    ctx->r[0] = (name && *name) ? arm32_hle_register(name) : 0;
}

static void custom_nvnDeviceGetProcAddress(arm32_ctx_t *ctx, void *fn) {
    (void)fn;
    const char *name = (const char *)arm32_ptr(ctx->r[1]);
    ctx->r[0] = (name && *name) ? arm32_hle_register(name) : 0;
}

static void custom_eglGetProcAddress(arm32_ctx_t *ctx, void *fn) {
    (void)fn;
    const char *name = (const char *)arm32_ptr(ctx->r[0]);
    ctx->r[0] = (name && *name) ? arm32_hle_register(name) : 0;
}

static void custom_nvnWindowBuilderSetNativeWindow(arm32_ctx_t *ctx, void *fn) {
    void *wb = arm32_ptr(ctx->r[0]);
    uint32_t win_tok = ctx->r[1];
    void *win64 = win_tok ? (void *)(uintptr_t)(*(uint64_t *)arm32_ptr(win_tok)) : NULL;
    typedef void (*f_t)(void *, void *);
    ((f_t)fn)(wb, win64);
}

static void custom_nvnWindowBuilderSetTextures(arm32_ctx_t *ctx, void *fn) {
    void *wb = arm32_ptr(ctx->r[0]);
    int n = (int)ctx->r[1];
    const uint32_t *tex32 = (const uint32_t *)arm32_ptr(ctx->r[2]);
    void *tex64[16] = {0};
    int cnt = n > 16 ? 16 : (n < 0 ? 0 : n);
    for (int i = 0; i < cnt; i++) tex64[i] = arm32_ptr(tex32[i]);
    typedef void (*f_t)(void *, int, void **);
    ((f_t)fn)(wb, cnt, tex64);
}

static void custom_nvnProgramSetShaders(arm32_ctx_t *ctx, void *fn) {
    // NVNshaderData: { uint64_t data; const void *control; } -> 32-bit has u32 control at +8!
    void *prog = arm32_ptr(ctx->r[0]);
    int count = (int)ctx->r[1];
    const uint8_t *sd32 = (const uint8_t *)arm32_ptr(ctx->r[2]);
    struct { uint64_t data; const void *control; } sd64[8] = {0};
    int cnt = count > 8 ? 8 : (count < 0 ? 0 : count);
    for (int i = 0; i < cnt; i++) {
        memcpy(&sd64[i].data, sd32 + i * 16, 8);
        uint32_t c32 = 0; memcpy(&c32, sd32 + i * 16 + 8, 4);
        sd64[i].control = arm32_ptr(c32);
    }
    typedef uint8_t (*f_t)(void *, int, const void *);
    ctx->r[0] = ((f_t)fn)(prog, cnt, sd64);
}

static void custom_nvnCommandBufferSetRenderTargets(arm32_ctx_t *ctx, void *fn) {
    void *cb = arm32_ptr(ctx->r[0]);
    int num = (int)ctx->r[1];
    const uint32_t *c32 = (const uint32_t *)arm32_ptr(ctx->r[2]);
    const uint32_t *cv32 = (const uint32_t *)arm32_ptr(ctx->r[3]);
    uint32_t sp = ctx->r[13];
    void *depth = arm32_ptr(*(const uint32_t *)(g_guest32_base + sp));
    void *dview = arm32_ptr(*(const uint32_t *)(g_guest32_base + sp + 4));
    void *c64[8] = {0}, *cv64[8] = {0};
    int cnt = num > 8 ? 8 : (num < 0 ? 0 : num);
    for (int i = 0; i < cnt; i++) {
        if (c32) c64[i] = arm32_ptr(c32[i]);
        if (cv32) cv64[i] = arm32_ptr(cv32[i]);
    }
    typedef void (*f_t)(void *, int, void **, void **, void *, void *);
    ((f_t)fn)(cb, cnt, c32 ? c64 : NULL, cv32 ? cv64 : NULL, depth, dview);
}

static void custom_nop_ok(arm32_ctx_t *ctx, void *fn) { (void)fn; ctx->r[0] = 0; }

// Copy a host-allocated shared font buffer into the 32-bit guest window once (cached by host pointer)
static uint32_t arm32_mirror_host_buf(const void *host_ptr, size_t size) {
    if (!host_ptr || !size) return 0;
    static struct { const void *h; uint32_t g; } tab[16];
    static int ntab;
    static pthread_mutex_t mu = PTHREAD_MUTEX_INITIALIZER;
    pthread_mutex_lock(&mu);
    for (int i = 0; i < ntab; i++) if (tab[i].h == host_ptr) { uint32_t r = tab[i].g; pthread_mutex_unlock(&mu); return r; }
    // Shared fonts can be several MB; reserve from high aux/end of alias if larger than 64 KiB
    static uint32_t font_next = 0x0C000000u; // [0x0C000000, 0x0F000000) = 48 MiB for host-mirrored blobs (shared fonts)
    uint32_t aligned = (font_next + 0xFFFu) & ~0xFFFu;
    size_t map_sz = (size + 0x3FFFu) & ~0x3FFFull;
    if (aligned + map_sz > 0x0F000000u) die("arm32: host blob mirror pool exhausted");
    if (mprotect(g_guest32_base + aligned, map_sz, PROT_READ | PROT_WRITE)) die("arm32: mprotect blob mirror failed");
    memcpy(g_guest32_base + aligned, host_ptr, size);
    font_next = aligned + (uint32_t)map_sz;
    if (ntab < 16) { tab[ntab].h = host_ptr; tab[ntab].g = aligned; ntab++; }
    pthread_mutex_unlock(&mu);
    return aligned;
}

static void custom_nvnProgramSetShadersExt(arm32_ctx_t *ctx, void *fn) {
    // 32-bit NVNshaderDataExt: { uint64_t data; uint32_t control32; uint32_t ext32; } (16 bytes)
    // 64-bit NVNshaderDataExt: { uint64_t data; const void *control; uint64_t ext; } (24 bytes)
    void *prog = arm32_ptr(ctx->r[0]);
    int n = (int)ctx->r[1];
    const uint8_t *sd32 = (const uint8_t *)arm32_ptr(ctx->r[2]);
    struct { uint64_t data; const void *control; uint64_t ext; } sd64[8] = {0};
    int cnt = (n > 0 && n <= 8) ? n : 0;
    for (int i = 0; i < cnt && sd32; i++) {
        uint64_t data = 0; uint32_t ctrl32 = 0, ext32 = 0;
        memcpy(&data, sd32 + i * 16 + 0, 8);
        memcpy(&ctrl32, sd32 + i * 16 + 8, 4);
        memcpy(&ext32, sd32 + i * 16 + 12, 4);
        sd64[i].data = data;
        sd64[i].control = arm32_ptr(ctrl32);
        sd64[i].ext = ext32 ? (uint64_t)(uintptr_t)arm32_ptr(ext32) : 0;
    }
    typedef unsigned (*f_t)(void *, int, const void *);
    ctx->r[0] = ((f_t)fn)(prog, cnt, sd64);
}

// Command buffer out-of-memory callback trampoline (host -> guest ARM32)
static struct { void *cb_obj; uint32_t fn32; } g_nvn_cmd_cbs[128];
static pthread_mutex_t g_nvn_cmd_cb_mu = PTHREAD_MUTEX_INITIALIZER;
static void arm32_nvn_cmd_mem_trampoline(void *c, int ev, size_t min_size, void *data) {
    uint32_t fn32 = 0;
    pthread_mutex_lock(&g_nvn_cmd_cb_mu);
    for (int i = 0; i < 128; i++) if (g_nvn_cmd_cbs[i].cb_obj == c) { fn32 = g_nvn_cmd_cbs[i].fn32; break; }
    pthread_mutex_unlock(&g_nvn_cmd_cb_mu);
    if (fn32) arm32_call(fn32, host_to_g32((uint64_t)(uintptr_t)c), (uint32_t)ev, (uint32_t)min_size, host_to_g32((uint64_t)(uintptr_t)data));
}
static void custom_nvnMemoryPoolMapVirtual(arm32_ctx_t *ctx, void *fn) {
    // NVNmappingRequest is 0x28 bytes on both ARM32 and ARM64:
    //   +0x00: NVNmemoryPool *physicalPool (4B + 4B alignment pad on ARM32; 8B on ARM64)
    //   +0x08: int64_t physicalOffset, +0x10: int64_t virtualOffset, +0x18: uint64_t size, +0x20: int32_t storageClass
    void *pool = arm32_ptr(ctx->r[0]);
    int n = (int)ctx->r[1];
    const uint8_t *rq32 = (const uint8_t *)arm32_ptr(ctx->r[2]);
    struct { void *phys; int64_t poff, voff; uint64_t size; int32_t sc, pad; } stk[64], *rq64 = stk;
    if (n > 64) rq64 = calloc((size_t)n, sizeof *rq64);
    for (int i = 0; i < n && rq32 && rq64; i++) {
        uint32_t p32 = 0;
        memcpy(&p32, rq32 + (size_t)i * 0x28, 4);
        memcpy(&rq64[i].poff, rq32 + (size_t)i * 0x28 + 8, 0x20);
        rq64[i].phys = arm32_ptr(p32);
    }
    typedef unsigned (*f_t)(void *, int, const void *);
    ctx->r[0] = ((f_t)fn)(pool, n, (n > 0 && rq32) ? rq64 : NULL);
    if (rq64 != stk) free(rq64);
}

static void custom_nvnCommandBufferSetMemoryCallback(arm32_ctx_t *ctx, void *fn) {
    void *c = arm32_ptr(ctx->r[0]);
    uint32_t fn32 = ctx->r[1];
    pthread_mutex_lock(&g_nvn_cmd_cb_mu);
    int slot = -1;
    for (int i = 0; i < 128; i++) {
        if (g_nvn_cmd_cbs[i].cb_obj == c) { slot = i; break; }
        if (slot < 0 && !g_nvn_cmd_cbs[i].cb_obj) slot = i;
    }
    if (slot >= 0) { g_nvn_cmd_cbs[slot].cb_obj = fn32 ? c : NULL; g_nvn_cmd_cbs[slot].fn32 = fn32; }
    pthread_mutex_unlock(&g_nvn_cmd_cb_mu);
    typedef void (*f_t)(void *, void (*)(void *, int, size_t, void *));
    ((f_t)fn)(c, fn32 ? arm32_nvn_cmd_mem_trampoline : NULL);
}

static void custom_nn_pl_GetSharedFont(arm32_ctx_t *ctx, void *fn) {
    // bool GetSharedFont(int *count, SharedFontData *out32, int max, LanguageCode lang)
    // 64-bit SharedFontData = { u32 type, u32 pad, const void *addr, size_t size } (24B)
    // 32-bit SharedFontData = { u32 type, u32 addr32, u32 size } (12B)
    int *cnt = (int *)arm32_ptr(ctx->r[0]);
    uint8_t *out32 = (uint8_t *)arm32_ptr(ctx->r[1]);
    int max_n = (int)ctx->r[2];
    uint32_t sp = ctx->r[13];
    uint64_t lang = ((uint64_t)*(const uint32_t *)(g_guest32_base + sp + 4) << 32) | *(const uint32_t *)(g_guest32_base + sp);
    struct { uint32_t type, pad; const void *addr; size_t size; } out64[16] = {0};
    int lim = max_n > 16 ? 16 : (max_n < 0 ? 0 : max_n);
    typedef unsigned (*f_t)(int *, void *, int, uint64_t);
    unsigned ok = ((f_t)fn)(cnt, out64, lim, lang);
    if (ok && out32 && cnt) {
        int n = *cnt < lim ? *cnt : lim;
        for (int i = 0; i < n; i++) {
            uint32_t a32 = arm32_mirror_host_buf(out64[i].addr, out64[i].size);
            uint32_t sz32 = (uint32_t)out64[i].size;
            memcpy(out32 + i * 12 + 0, &out64[i].type, 4);
            memcpy(out32 + i * 12 + 4, &a32, 4);
            memcpy(out32 + i * 12 + 8, &sz32, 4);
        }
    }
    ctx->r[0] = ok;
}

static void custom_nn_pl_GetSharedFontAddress(arm32_ctx_t *ctx, void *fn) {
    int type = (int)ctx->r[0];
    typedef const void *(*f_addr)(int);
    typedef uint32_t (*f_size)(int);
    const void *p = ((f_addr)fn)(type);
    void *sz_fn = find_host_fn("_ZN2nn2pl17GetSharedFontSizeENS0_14SharedFontTypeE", NULL);
    uint32_t sz = sz_fn ? ((f_size)sz_fn)(type) : 0;
    ctx->r[0] = (p && sz) ? arm32_mirror_host_buf(p, sz) : 0;
}

#include "arm32_bridges_gen.h"

// Hand-written overrides & OpenGL/EGL/macro-expanded bridges (checked BEFORE g_gen_bridges)
static void custom_pop_notification(arm32_ctx_t *ctx, void *fn) {
    (void)fn;
    extern uint32_t arm32_pop_notification(void);
    dm_thread_native_wait(1);
    ctx->r[0] = arm32_pop_notification();
    dm_thread_native_wait(0);
}

static const arm32_bridge_ent g_bridges[] = {
    { "_ZN2nn2oe22PopNotificationMessageEv", NULL, NULL, custom_pop_notification, 1 },
    // ---- EGL ----
    { "eglGetProcAddress",    NULL, NULL,     custom_eglGetProcAddress, 0 },
    { "nvnBootstrapLoader",   NULL, NULL,     custom_nvnBootstrapLoader, 1 },
    { "nvnDeviceGetProcAddress", NULL, NULL,  custom_nvnDeviceGetProcAddress, 0 },
    { "nvnWindowBuilderSetNativeWindow", NULL, NULL, custom_nvnWindowBuilderSetNativeWindow, 0 },
    { "nvnWindowBuilderSetTextures", NULL, NULL, custom_nvnWindowBuilderSetTextures, 0 },
    { "nvnProgramSetShaders", NULL, NULL,     custom_nvnProgramSetShaders, 0 },
    { "nvnProgramSetShadersExt", NULL, NULL,  custom_nvnProgramSetShadersExt, 0 },
    { "nvnMemoryPoolMapVirtual", NULL, NULL,  custom_nvnMemoryPoolMapVirtual, 0 },
    { "nvnCommandBufferSetRenderTargets", NULL, NULL, custom_nvnCommandBufferSetRenderTargets, 0 },
    { "nvnCommandBufferSetMemoryCallback", NULL, NULL, custom_nvnCommandBufferSetMemoryCallback, 0 },
    { "nvnDeviceInstallDebugCallback", NULL, NULL, custom_nop_ok, 0 },
    { "nvnVertexAttribStateGetFormat", NULL, "v:PPZ", NULL, 0 },
    { "eglGetDisplay",        NULL, "i:i",    NULL, 0 },
    { "eglInitialize",        NULL, "i:iPP",  NULL, 0 },
    { "eglBindAPI",           NULL, "i:i",    NULL, 0 },
    { "eglChooseConfig",      NULL, NULL,     custom_eglChooseConfig, 0 },
    { "eglCreateWindowSurface", NULL, NULL,   custom_eglCreateWindowSurface, 0 },
    { "eglCreateContext",     NULL, "i:iiiP", NULL, 0 },
    { "eglMakeCurrent",       NULL, "i:iiii", NULL, 0 },
    { "eglSwapBuffers",       NULL, "i:ii",   NULL, 0 },
    { "eglSwapInterval",      NULL, "i:ii",   NULL, 0 },
    { "eglDestroySurface",    NULL, "i:ii",   NULL, 0 },
    { "eglDestroyContext",    NULL, "i:ii",   NULL, 0 },
    { "eglTerminate",         NULL, "i:i",    NULL, 0 },
    { "eglGetError",          NULL, "i:",     NULL, 0 },
    { "eglQueryString",       NULL, "S:ii",   NULL, 0 },
    // ---- OpenGL ES / Desktop GL ----
    { "glActiveTexture",          NULL, "v:i",        NULL, 0 },
    { "glAttachShader",           NULL, "v:ii",       NULL, 0 },
    { "glBindBuffer",             NULL, "v:ii",       NULL, 0 },
    { "glBindFramebuffer",        NULL, "v:ii",       NULL, 0 },
    { "glBindRenderbuffer",       NULL, "v:ii",       NULL, 0 },
    { "glBindTexture",            NULL, "v:ii",       NULL, 0 },
    { "glBindVertexArray",        NULL, "v:i",        NULL, 0 },
    { "glBlendEquationSeparate",  NULL, "v:ii",       NULL, 0 },
    { "glBlendFuncSeparate",      NULL, "v:iiii",     NULL, 0 },
    { "glBufferData",             NULL, "v:iiPi",     NULL, 0 },
    { "glBufferSubData",          NULL, "v:iiiP",     NULL, 0 },
    { "glCheckFramebufferStatus", NULL, "i:i",        NULL, 0 },
    { "glClear",                  NULL, "v:i",        NULL, 0 },
    { "glClearColor",             NULL, "v:ffff",     NULL, 0 },
    { "glClearDepthf",            NULL, "v:f",        NULL, 0 },
    { "glClearStencil",           NULL, "v:i",        NULL, 0 },
    { "glColorMask",              NULL, "v:iiii",     NULL, 0 },
    { "glCompileShader",          NULL, "v:i",        NULL, 0 },
    { "glCompressedTexImage2D",   NULL, "v:iiiiiiiP", NULL, 0 },
    { "glCopyTexImage2D",         NULL, "v:iiiiiiii", NULL, 0 },
    { "glCreateProgram",          NULL, "i:",         NULL, 0 },
    { "glCreateShader",           NULL, "i:i",        NULL, 0 },
    { "glCullFace",               NULL, "v:i",        NULL, 0 },
    { "glDebugMessageCallback",   NULL, NULL,         custom_glDebugMessageCallback, 0 },
    { "glDeleteBuffers",          NULL, "v:iP",       NULL, 0 },
    { "glDeleteFramebuffers",     NULL, "v:iP",       NULL, 0 },
    { "glDeleteProgram",          NULL, "v:i",        NULL, 0 },
    { "glDeleteRenderbuffers",    NULL, "v:iP",       NULL, 0 },
    { "glDeleteShader",           NULL, "v:i",        NULL, 0 },
    { "glDeleteTextures",         NULL, "v:iP",       NULL, 0 },
    { "glDeleteVertexArrays",     NULL, "v:iP",       NULL, 0 },
    { "glDepthFunc",              NULL, "v:i",        NULL, 0 },
    { "glDepthMask",              NULL, "v:i",        NULL, 0 },
    { "glDisable",                NULL, "v:i",        NULL, 0 },
    { "glDisableVertexAttribArray", NULL, "v:i",      NULL, 0 },
    { "glDrawArrays",             NULL, "v:iii",      NULL, 0 },
    { "glDrawElements",           NULL, "v:iiiO",     NULL, 0 },
    { "glEnable",                 NULL, "v:i",        NULL, 0 },
    { "glEnableVertexAttribArray",NULL, "v:i",        NULL, 0 },
    { "glFinish",                 NULL, "v:",         NULL, 0 },
    { "glFlush",                  NULL, "v:",         NULL, 0 },
    { "glFramebufferRenderbuffer",NULL, "v:iiii",     NULL, 0 },
    { "glFramebufferTexture2D",   NULL, "v:iiiii",    NULL, 0 },
    { "glFrontFace",              NULL, "v:i",        NULL, 0 },
    { "glGenBuffers",             NULL, "v:iP",       NULL, 0 },
    { "glGenFramebuffers",        NULL, "v:iP",       NULL, 0 },
    { "glGenRenderbuffers",       NULL, "v:iP",       NULL, 0 },
    { "glGenTextures",            NULL, "v:iP",       NULL, 0 },
    { "glGenVertexArrays",        NULL, "v:iP",       NULL, 0 },
    { "glGetAttribLocation",      NULL, "i:iP",       NULL, 0 },
    { "glGetError",               NULL, "i:",         NULL, 0 },
    { "glGetIntegerv",            NULL, "v:iP",       NULL, 0 },
    { "glGetProgramInfoLog",      NULL, "v:iiPP",     NULL, 0 },
    { "glGetProgramiv",           NULL, "v:iiP",      NULL, 0 },
    { "glGetRenderbufferParameteriv", NULL, "v:iiP",  NULL, 0 },
    { "glGetShaderInfoLog",       NULL, "v:iiPP",     NULL, 0 },
    { "glGetShaderiv",            NULL, "v:iiP",      NULL, 0 },
    { "glGetString",              NULL, "S:i",        NULL, 0 },
    { "glGetStringi",             NULL, "S:ii",       NULL, 0 },
    { "glGetUniformLocation",     NULL, "i:iP",       NULL, 0 },
    { "glIsEnabled",              NULL, "i:i",        NULL, 0 },
    { "glLinkProgram",            NULL, "v:i",        NULL, 0 },
    { "glPixelStorei",            NULL, "v:ii",       NULL, 0 },
    { "glRenderbufferStorage",    NULL, "v:iiii",     NULL, 0 },
    { "glScissor",                NULL, "v:iiii",     NULL, 0 },
    { "glShaderSource",           NULL, NULL,         custom_glShaderSource, 0 },
    { "glStencilFunc",            NULL, "v:iii",      NULL, 0 },
    { "glStencilMask",            NULL, "v:i",        NULL, 0 },
    { "glStencilOp",              NULL, "v:iii",      NULL, 0 },
    { "glTexImage2D",             NULL, "v:iiiiiiiiP",NULL, 0 },
    { "glTexSubImage2D",          NULL, "v:iiiiiiiiP",NULL, 0 },
    { "glTexParameteri",          NULL, "v:iii",      NULL, 0 },
    { "glTexParameterf",          NULL, "v:iif",      NULL, 0 },
    { "glTexStorage2D",           NULL, "v:iiiii",    NULL, 0 },
    { "glUniform1f",              NULL, "v:if",       NULL, 0 },
    { "glUniform1i",              NULL, "v:ii",       NULL, 0 },
    { "glUniform2f",              NULL, "v:iff",      NULL, 0 },
    { "glUniform4f",              NULL, "v:iffff",    NULL, 0 },
    { "glUniform4fv",             NULL, "v:iiP",      NULL, 0 },
    { "glUniformMatrix4fv",       NULL, "v:iiiP",     NULL, 0 },
    { "glUseProgram",             NULL, "v:i",        NULL, 0 },
    { "glVertexAttribPointer",    NULL, "v:iiiiiO",   NULL, 0 },
    { "glViewport",               NULL, "v:iiii",     NULL, 0 },
    // ---- Custom 32-bit struct/layout overrides & macro-expanded HLE_FORCE ----
    { "getenv", NULL, "S:P", NULL, 0 },
    { "glslcSetAllocator", NULL, NULL, custom_nop_ok, 1 },
    { "_ZN2nn2vi15GetNativeWindowEPPvPNS0_5LayerE", "_ZN2nn2vi15GetNativeWindowEPPvPNS0_5LayerE", NULL, custom_nn_vi_GetNativeWindow, 1 },
    { "_ZN2nn2vi15GetNativeWindowEPPvPKNS0_5LayerE", "_ZN2nn2vi15GetNativeWindowEPPvPNS0_5LayerE", NULL, custom_nn_vi_GetNativeWindow, 1 },
    { "_ZN2nn2pl13GetSharedFontEPiPNS0_14SharedFontDataEiNS_8settings12LanguageCodeE", NULL, NULL, custom_nn_pl_GetSharedFont, 1 },
    { "_ZN2nn2pl20GetSharedFontAddressENS0_14SharedFontTypeE", NULL, NULL, custom_nn_pl_GetSharedFontAddress, 1 },
    { "_ZN2nn3hid19GetTouchScreenStateILj1EEEvPNS0_16TouchScreenStateIXT_EEE", "_ZN2nn3hid19GetTouchScreenStateILm1EEEvPNS0_16TouchScreenStateIXT_EEE", "v:P", NULL, 1 },
    { "_ZN2nn3hid19GetTouchScreenStateILj16EEEvPNS0_16TouchScreenStateIXT_EEE", "_ZN2nn3hid19GetTouchScreenStateILm16EEEvPNS0_16TouchScreenStateIXT_EEE", "v:P", NULL, 1 },
    { "_ZN2nn3hid20GetTouchScreenStatesILj1EEEiPNS0_16TouchScreenStateIXT_EEEi", "_ZN2nn3hid20GetTouchScreenStatesILm1EEEiPNS0_16TouchScreenStateIXT_EEEi", "i:Pi", NULL, 1 },
    { "_ZN2nn3hid20GetTouchScreenStatesILj16EEEiPNS0_16TouchScreenStateIXT_EEEi", "_ZN2nn3hid20GetTouchScreenStatesILm16EEEiPNS0_16TouchScreenStateIXT_EEEi", "i:Pi", NULL, 1 },
    { "_ZN2nv18SetGraphicsAllocatorEPFPvjjS0_EPFvS0_S0_EPFS0_S0_jS0_ES0_", NULL, NULL, custom_nop_ok, 1 },
    { "_ZN2nv27SetGraphicsDevtoolsAllocatorEPFPvjjS0_EPFvS0_S0_EPFS0_S0_jS0_ES0_", NULL, NULL, custom_nop_ok, 1 },
    { "_ZN2nv18InitializeGraphicsEPvj", "_ZN2nv18InitializeGraphicsEPvm", "v:Pi", NULL, 1 },
    { "_ZN2nn5prepo10InitializeEv", NULL, NULL, custom_nop_ok, 1 },
};
static const size_t g_nbridges = sizeof(g_bridges) / sizeof(g_bridges[0]);

static const arm32_bridge_ent *find_bridge(const char *name) {
    for (size_t i = 0; i < g_nbridges; i++)
        if (!strcmp(g_bridges[i].name, name)) return &g_bridges[i];
    // Binary search sorted auto-generated bridge table
    size_t lo = 0, hi = g_ngen_bridges;
    while (lo < hi) {
        size_t mid = lo + (hi - lo) / 2;
        int cmp = strcmp(g_gen_bridges[mid].name, name);
        if (cmp == 0) return &g_gen_bridges[mid];
        if (cmp < 0) lo = mid + 1; else hi = mid;
    }
    return NULL;
}

// Only force-takeover symbols that have an explicit 32-bit bridge (never hijack
// guest SDK functions with an unbridged no-op stub, e.g. LoadFont / StandardAllocator).
static int a32_matches_force(const char *name) {
    const arm32_bridge_ent *b = find_bridge(name);
    if (!b || !b->is_force) return 0;
    if (b->custom) return 1;
    return find_host_fn(b->host_name ? b->host_name : b->name, NULL) != NULL;
}

int arm32_hle_is_forced(const char *name) { return a32_matches_force(name); }
int arm32_hle_implements(const char *name) {
    if (find_bridge(name)) return 1;
    return find_host_fn(name, NULL) != NULL;
}

// Registered 32-bit HLE trampoline slots (slot k -> ARM32_HLE_BASE + k*4).
// Signatures are pre-compiled at registration time into a compact descriptor (fits in 1 cache line).
enum {
    HLE_SLOT_UNBRIDGED = 0,
    HLE_SLOT_CUSTOM    = 1,
    HLE_SLOT_FAST_INT  = 2,
    HLE_SLOT_COMPILED  = 3,
};

typedef struct {
    void *host_fn;
    arm32_custom_fn custom;
    const char *name;
    arm32_hle_desc_t desc;
    uint8_t kind;
    uint8_t seen;
} arm32_hle_slot_t;

static arm32_hle_slot_t g_slots[ARM32_HLE_MAX_SLOTS];
static uint32_t g_nslots = 1; // slot 0 unused
static pthread_mutex_t g_slots_mu = PTHREAD_MUTEX_INITIALIZER;

uint32_t arm32_hle_register(const char *name) {
    pthread_mutex_lock(&g_slots_mu);
    for (uint32_t i = 1; i < g_nslots; i++) {
        if (!strcmp(g_slots[i].name, name)) {
            pthread_mutex_unlock(&g_slots_mu);
            return ARM32_HLE_BASE + i * 4;
        }
    }
    if (g_nslots >= ARM32_HLE_MAX_SLOTS) die("arm32: HLE slot overflow");
    uint32_t id = g_nslots;
    const arm32_bridge_ent *b = find_bridge(name);
    void *hfn = NULL;
    if (b) {
        hfn = find_host_fn(b->host_name ? b->host_name : b->name, NULL);
        if (!hfn && !b->custom) LOG("[RED] arm32: bridge %s -> host %s not found", name, b->host_name ? b->host_name : b->name);
    } else {
        hfn = find_host_fn(name, NULL);
    }
    arm32_hle_slot_t s = {0};
    s.host_fn = hfn;
    s.name = strdup(name);
    if (b && b->custom) {
        s.custom = b->custom;
        s.kind = HLE_SLOT_CUSTOM;
    } else if (b && hfn && b->sig) {
        if (!arm32_hle_compile_sig(b->sig, &s.desc))
            die("arm32_marshal: bad sig '%s' for %s", b->sig, name);
        s.kind = (s.desc.flags & ARM32_HLE_F_FAST_INT) ? HLE_SLOT_FAST_INT : HLE_SLOT_COMPILED;
    } else {
        s.kind = HLE_SLOT_UNBRIDGED;
    }
    g_slots[id] = s;
    g_nslots = id + 1;
    pthread_mutex_unlock(&g_slots_mu);
    return ARM32_HLE_BASE + id * 4;
}

void arm32_hle_dispatch(uint32_t slot, arm32_ctx_t *ctx) {
    if (__builtin_expect(slot == 0 || slot >= g_nslots, 0)) die("arm32: bad HLE slot %u", slot);
    arm32_hle_slot_t *s = &g_slots[slot];
    if (__builtin_expect(s->kind == HLE_SLOT_FAST_INT, 1)) {
        arm32_hle_dispatch_fast_int(ctx, s->host_fn, &s->desc);
        return;
    }
    if (s->kind == HLE_SLOT_COMPILED) {
        arm32_marshal_compiled(ctx, s->host_fn, &s->desc);
        return;
    }
    if (s->kind == HLE_SLOT_CUSTOM) {
        s->custom(ctx, s->host_fn);
        return;
    }
    if (!s->seen) {
        s->seen = 1;
        LOG("[RED] arm32 UNBRIDGED HLE: %s (r0=%#x r1=%#x r2=%#x r3=%#x lr=%#x)%s",
            s->name, ctx->r[0], ctx->r[1], ctx->r[2], ctx->r[3], ctx->r[14],
            s->host_fn ? " [host fn exists, needs sig]" : " [not in host]");
    }
    ctx->r[0] = 0;
}
