// Unreal Engine's allocator on a host malloc zone. Unreal Engine 4 / 5's FMallocBinned3 reserves 37 GB of address space for its pools (74 of 512 MB), which an iPhone cannot give (about
// 5 GB without the extended virtual addressing entitlement), and its pools are too uneven to shrink. The rewriter finds it in any main without a build ID (dm/tools/ue_malloc.py: its name
// string, getter, vtable, constructor and the constructor's one call), cuts the call, puts observation gate OBS_UE_MALLOC on it and names the vtable and its slot layout in the fixups table
// (UE_MALLOC_VT, UE_MALLOC_SLOT). At the gate the host puts this vtable in the object instead (x0 there: made by GCreateMalloc, or a bss object in nninitStartup). Every FMemory allocation
// reaches it through the object (FPlatformMemory::BaseAllocator returns it, and the thread-local storage allocator calls its Malloc / Free slots), and the guest's own trivial functions stay
// in the slots that do nothing. The slot of the name getter (GetDescriptiveName) names the layout:
// Unreal Engine 5 (Octopath Traveler 0; the getter at slot 22: the engine's FMalloc interface, measured from the vtable and the thread-local callbacks): 0-1 destructors, 2-5 FExec, 6 Malloc, 7 TryMalloc, 8 Realloc, 9 TryRealloc, 10 Free, 11 QuantizeSize, 12 GetAllocationSize, 13 Trim, 14 SetupTLSCachesOnCurrentThread,
// 15 ClearAndDisableTLSCachesOnCurrentThread, 16 InitializeStatsMetadata, 17 UpdateStats, 18 GetAllocatorStats, 19 DumpAllocatorStats, 20 IsInternallyThreadSafe, 21 ValidateHeap,
// 22 GetDescriptiveName, 23-25 OnMallocInitialized / OnPreFork / OnPostFork (the thread-local callbacks main+0x12e80 / main+0x12ec0 call +0x30 and +0x50).
// Unreal Engine 4.26 and 4.27 (DRAGON QUEST VII Reimagined, Pikmin 4, OCTOPATH TRAVELER II; the getter at slot 19) have one FExec slot and no fork callbacks: 0-1 destructors, 2 Exec, 3 Malloc, 4 TryMalloc, 5 Realloc, 6 TryRealloc, 7 Free, 8 QuantizeSize,
// 9 GetAllocationSize, 10 Trim, 11 SetupTLSCachesOnCurrentThread, 12 ClearAndDisableTLSCachesOnCurrentThread, 13 InitializeStatsMetadata, 14 UpdateStats, 15 GetAllocatorStats,
// 16 DumpAllocatorStats, 17 IsInternallyThreadSafe, 18 ValidateHeap, 19 GetDescriptiveName, 20 OnMallocInitialized (main+0x5e4c0e8: TryMalloc / TryRealloc call +0x18 / +0x28, GCreateMalloc
// calls +0x88 and +0xa0; Free is main+0x10, which reads the pool base as GetAllocationSize does). OCTOPATH TRAVELER II's vtable has no OnMallocInitialized, so the 21st word copied
// is the next vtable's offset to top, which nothing calls
// Hogwarts Legacy's UE 4.27 (getter at slot 23) keeps slots 0–9 of the other 4.27 layout, then adds two slots with default false results (slot 11 also zeros its size output).
// Slots 12–14 trim, schedule a trim, and wait for the trim (main+0x57b3bc8, +0x12e4940, +0x4322a0). The host drains its freed ring synchronously and has no trim task to join.
// TLS setup and teardown are slots 15–16. Slots 17–24 stay as in the guest, from InitializeStatsMetadata through OnMallocInitialized.
// Unreal Engine 4.24 (DRAGON BALL Z: KAKAROT, getter at slot 17) and Square Enix's UE 4.18 Switch 2 port (FINAL FANTASY VII REMAKE INTERGRADE, getter at slot 17) predate TryMalloc and TryRealloc.
// Malloc 3 takes x1/w2, Realloc 4 takes x1/x2/w3, Free 5 uses x1, QuantizeSize 6 takes x1/w2, and GetAllocationSize 7 stores 64 bits at [x2].
// Trim, TLS cache setup and teardown, and DumpAllocatorStats move to slots 8, 9, 10, and 14; slot 18 is OnMallocInitialized (DRAGON BALL Z: KAKAROT has the next vtable's offset to top there, which nothing calls).
// Unreal Engine 5.6 (FINAL FANTASY RESONANCE; the getter at slot 26) adds MallocZeroed / TryMallocZeroed after Free and two TLS cache calls after the setup, and two cached-memory queries at the end: 0-1 destructors,
// 2-5 FExec, 6 Malloc, 7 TryMalloc, 8 Realloc, 9 TryRealloc, 10 Free, 11 MallocZeroed, 12 TryMallocZeroed, 13 QuantizeSize, 14 GetAllocationSize, 15 Trim, 16 SetupTLSCachesOnCurrentThread,
// 17 MarkTLSCachesAsUsedOnCurrentThread, 18 MarkTLSCachesAsUnusedOnCurrentThread, 19 ClearAndDisableTLSCachesOnCurrentThread, 20 InitializeStatsMetadata, 21 UpdateStats, 22 GetAllocatorStats,
// 23 DumpAllocatorStats, 24 IsInternallyThreadSafe, 25 ValidateHeap, 26 GetDescriptiveName, 27-29 OnMallocInitialized / OnPreFork / OnPostFork, 30-31 the free cached memory sizes (main+0x67df800;
// the base FMalloc vtable main+0x67dff48 has 0 for the three pure slots 6 / 8 / 10, its 7 / 9 call +0x30 / +0x40, and its 11 and 12 are one function: +0x30, then memset). The zeroed slots
// keep the guest's function, which calls Malloc through the vtable
// Unreal Engine 3 (Batman: Arkham Knight, with a backported binned allocator) takes UE3's 32-bit sizes (DWORD Count / Alignment) and has no TryMalloc / TryRealloc: 0-1 destructors, 2 Exec,
// 3 QuantizeSize, 4 Malloc, 5 Realloc, 6 Free (call sites by vtable offset: 4 / 5 / 6 at 8090 / 8423 / 20308; malloc main+0xb2e3d0 calls +0x20 with alignment 16), 13 the TLS cache flush,
// 14 IsInternallyThreadSafe (1), 20 GetAllocationSize (stores a 32-bit size), 21 the TLS cache setup, 22 Trim (main+0x329a408). Its object is in the bss and its constructor is inlined into
// the GMalloc setup, which the cut skips (the game's patches.py). It has no Binned3 name to find, so it keeps a row of fixed addresses, which runs only on the main build it was found in (AGENTS.md)
#include "hle.h"
#include <malloc/malloc.h>
#include <mach/mach.h>
#include <pthread.h>
#include <stdatomic.h>

// Slot layouts: which slots the host fills, which drain the thread's freed ring, and which do nothing (0 ends either list); the others keep the guest's own functions
enum { UE5, UE4_27, UE5_6, UE3, UE4_24, UE4_27_ASYNC_TRIM };
// name: the slot of the name getter, which the rewriter reports (UE_MALLOC_SLOT); size32: the size arguments and results are 32-bit (UE3); try_malloc / try_realloc 0: no such slot
static const struct { int name, nslot, malloc_, try_malloc, realloc_, try_realloc, free_, quantize, get_size, trim[3], nothing[5]; bool size32; } k_lay[] = {
    [UE5] = { 22, 26, 6, 7, 8, 9, 10, 11, 12, { 13, 15 }, { 14, 19 } },             // trim: Trim, ClearAndDisableTLSCaches; nothing: SetupTLSCaches, DumpAllocatorStats
    [UE4_27] = { 19, 21, 3, 4, 5, 6, 7, 8, 9, { 10, 12 }, { 11, 16 } },
    [UE5_6] = { 26, 32, 6, 7, 8, 9, 10, 13, 14, { 15, 19 }, { 16, 17, 18, 23 } },   // trim: Trim, ClearAndDisableTLSCaches; nothing: Setup/Mark TLS caches, DumpAllocatorStats
    [UE3] = { -1, 25, 4, 0, 5, 0, 6, 3, 20, { 13, 22 }, { 21 }, true },             // trim: TLS cache flush, Trim; nothing: TLS cache setup
    [UE4_24] = { 17, 19, 3, 0, 4, 0, 5, 6, 7, { 8, 10 }, { 9, 14 } },
    [UE4_27_ASYNC_TRIM] = { 23, 25, 3, 4, 5, 6, 7, 8, 9, { 12, 13, 16 }, { 14, 15 } },
};
enum { NSLOT = 32 };

static malloc_zone_t *g_zone;
static inline size_t zone_size(const void *p) { return g_zone->size(g_zone, p); }
static _Atomic int64_t g_used, g_peak;   // bytes in use (usable sizes) and their high-water mark, for the [mem] line (one per 256 MB of new peak)
static void used(int64_t d) {
    int64_t after = atomic_fetch_add_explicit(&g_used, d, memory_order_relaxed) + d;
    if (d <= 0) return;
    int64_t peak = atomic_load_explicit(&g_peak, memory_order_relaxed);
    while (after > peak && !atomic_compare_exchange_weak_explicit(&g_peak, &peak, after, memory_order_relaxed, memory_order_relaxed)) {}
    if (after > peak && after >> 28 != peak >> 28) LOG("[mem] Unreal heap (host malloc zone) up to %.2f GB in use", after / 1073741824.0);
}
// Unreal's virtual allocator provides a 64 KiB-aligned base for span-sized blocks. Wwise masks an
// interior pointer to that boundary to find its header, even though it requests only 4 KiB alignment.
static size_t align_of(size_t n, uint32_t a) {
    size_t minimum = n >= 0x10000 ? 0x10000 : 16;
    return a > minimum ? a : minimum;
}
// FMallocBinned3 leaves a freed small block untouched in a per-thread, per-size-class cache until it is reused, and games depend on it: TMap::Add(Key, *Found) grows the map, freeing the
// block Found points into, and only then copies from it (SHIN MEGAMI TENSEI V: Vengeance's battle tasks), and XSAPI/Xal in Grounded reads a 16-byte XTaskQueue handle after closing it across
// intervening allocations. A malloc zone clears a freed block at once, so each thread keeps power-of-two size-class FIFO rings up to FREED_MAX intact (8 KiB per class for 16..512 B, 16 slots
// for 1..4 KiB, 8 slots for 8..32 KiB: at most 608 KiB of blocks per allocating thread). Once a class ring is more than half full, alloc() reuses one of the oldest blocks that has already
// cleared the half-ring quarantine instead of round-tripping through the host malloc zone, while eviction on a full ring frees the oldest block. Neither other threads nor other size classes
// can evict a thread's just-freed block, and thread exit, Trim and TLS-cache teardown drain every ring. Larger blocks go back at once, as Binned3's OS-backed allocations do
enum { FREED_MAX = 32 << 10, FREED_CLASSES = 12, FREED_SLOTS = 1080, USED_FLUSH = 1 << 20 };
static const struct { uint16_t off, mask; } k_freed_ring[FREED_CLASSES] = {
    {    0, 511 },   // <= 16 B   (8 KiB)
    {  512, 255 },   // <= 32 B   (8 KiB)
    {  768, 127 },   // <= 64 B   (8 KiB)
    {  896,  63 },   // <= 128 B  (8 KiB)
    {  960,  31 },   // <= 256 B  (8 KiB)
    {  992,  15 },   // <= 512 B  (8 KiB)
    { 1008,  15 },   // <= 1 KiB  (16 KiB)
    { 1024,  15 },   // <= 2 KiB  (32 KiB)
    { 1040,  15 },   // <= 4 KiB  (64 KiB)
    { 1056,   7 },   // <= 8 KiB  (64 KiB)
    { 1064,   7 },   // <= 16 KiB (128 KiB)
    { 1072,   7 },   // <= 32 KiB (256 KiB)
};
typedef struct {
    void *slots[FREED_SLOTS];
    uint16_t slot_sz[FREED_SLOTS];
    uint32_t head[FREED_CLASSES], count[FREED_CLASSES];
    int64_t used_delta;
} ue_freed_ring_t;
static _Thread_local ue_freed_ring_t *t_freed_ring;
static inline void used_add(ue_freed_ring_t *r, int64_t d) {
    if (!r) { used(d); return; }
    int64_t delta = r->used_delta + d;
    if (delta >= USED_FLUSH || delta <= -USED_FLUSH) { r->used_delta = 0; used(delta); }
    else r->used_delta = delta;
}
static unsigned freed_class(size_t n) {
    if (n <= 16) return 0;
    return (unsigned)(sizeof(unsigned) * 8 - 4 - (size_t)__builtin_clz((unsigned)(n - 1)));
}
static pthread_key_t g_freed_key;
static pthread_once_t g_freed_once = PTHREAD_ONCE_INIT;
static int g_freed_key_ready;
static void freed_ring_destroy(void *arg) {
    ue_freed_ring_t *r = arg;
    if (r->used_delta) used(r->used_delta);
    if (g_zone) {
        for (unsigned i = 0; i < FREED_SLOTS; i++) if (r->slots[i]) malloc_zone_free(g_zone, r->slots[i]);
    }
    free(r);
}
static void freed_key_init(void) { g_freed_key_ready = pthread_key_create(&g_freed_key, freed_ring_destroy) == 0; }
static ue_freed_ring_t *freed_ring_create(void) {
    pthread_once(&g_freed_once, freed_key_init);
    if (!g_freed_key_ready) return NULL;
    ue_freed_ring_t *r = calloc(1, sizeof *r);
    if (!r) return NULL;
    if (pthread_setspecific(g_freed_key, r) != 0) { free(r); return NULL; }
    t_freed_ring = r;
    return r;
}
static inline ue_freed_ring_t *freed_ring_get(bool create) {
    ue_freed_ring_t *r = t_freed_ring;
    if (r || !create) return r;
    return freed_ring_create();
}
static void ue_freed_drain_thread(void) {
    ue_freed_ring_t *r = t_freed_ring;
    if (!r) return;
    t_freed_ring = NULL;
    pthread_setspecific(g_freed_key, NULL);
    freed_ring_destroy(r);
}
static void *alloc(size_t n, uint32_t a) {
    size_t alignment = align_of(n, a), need = n ? n : 1;
    ue_freed_ring_t *r = t_freed_ring;
    if (r && need <= FREED_MAX) {
        unsigned c = freed_class(need);
        unsigned mask = k_freed_ring[c].mask, half = (mask + 1) >> 1;
        if (r->count[c] > half) {
            unsigned off = k_freed_ring[c].off, avail = r->count[c] - half;
            if (avail > 4) avail = 4;
            for (unsigned k = 0; k < avail; k++) {
                unsigned idx = off + ((r->head[c] + k) & mask);
                if (r->slot_sz[idx] < need) continue;
                void *p = r->slots[idx];
                if (alignment > 16 && ((uintptr_t)p & (alignment - 1))) continue;
                size_t sz = r->slot_sz[idx];
                unsigned hidx = off + (r->head[c] & mask);
                if (k) { r->slots[idx] = r->slots[hidx]; r->slot_sz[idx] = r->slot_sz[hidx]; }
                r->slots[hidx] = NULL;
                r->slot_sz[hidx] = 0;
                r->head[c]++;
                r->count[c]--;
                used_add(r, (int64_t)sz);
                return p;
            }
        }
    }
    void *p = alignment == 16 ? malloc_zone_malloc(g_zone, need) : malloc_zone_memalign(g_zone, alignment, need);
    if (p) used_add(r, (int64_t)zone_size(p));
    return p;
}
static void release_sized(void *p, size_t n) {
    ue_freed_ring_t *r = n <= FREED_MAX ? freed_ring_get(true) : t_freed_ring;
    used_add(r, -(int64_t)n);
    if (n <= FREED_MAX && r) {
        unsigned c = freed_class(n);
        unsigned off = k_freed_ring[c].off, mask = k_freed_ring[c].mask, cap = mask + 1;
        if (r->count[c] == cap) {
            unsigned idx = off + (r->head[c]++ & mask);
            void *old = r->slots[idx];
            r->slots[idx] = p;
            r->slot_sz[idx] = (uint16_t)n;
            p = old;
        } else {
            unsigned idx = off + ((r->head[c] + r->count[c]++) & mask);
            r->slots[idx] = p;
            r->slot_sz[idx] = (uint16_t)n;
            p = NULL;
        }
    }
    if (p) malloc_zone_free(g_zone, p);
}
static void release(void *p) {
    if (!p) return;
    release_sized(p, zone_size(p));
}
static void *realloc_aligned(void *p, size_t n, uint32_t a) {
    if (!p) return alloc(n, a);
    if (!n) { release(p); return NULL; }
    size_t old = zone_size(p), alignment = align_of(n, a);
    if (old <= FREED_MAX) {   // the zone's realloc would free the old block before the caller's last read of it: move by hand, unless the block still fits (a shrink past half gives it back when it can actually shrink)
        if (n <= old && (n > old / 2 || malloc_good_size(n) >= old) && !((uintptr_t)p & (alignment - 1))) return p;
        void *moved = alloc(n, a); if (!moved) return NULL;
        memcpy(moved, p, old < n ? old : n); release_sized(p, old); return moved;
    }
    // A larger block: the zone's realloc first. It grows in place and gives back what a shrink leaves, and an in-place block keeps its boundary. Only a block it leaves off the boundary is copied
    void *q = malloc_zone_realloc(g_zone, p, n); if (!q) return NULL;
    size_t qsz = zone_size(q);
    used_add(t_freed_ring, (int64_t)qsz - (int64_t)old);
    if (!((uintptr_t)q & (alignment - 1))) return q;
    void *r = alloc(n, a);
    if (!r) {
        if (q == p) return NULL;   // resized in place: the caller's pointer still holds its contents
        die("Unreal heap: out of memory aligning a moved block (%zu bytes, alignment %zu, %.2f GB in use)", n, alignment, atomic_load(&g_used) / 1073741824.0);   // the caller's pointer is gone, so NULL would leave it dangling
    }
    memcpy(r, q, old < n ? old : n); release_sized(q, qsz); return r;
}

static void *m_Malloc(void *self, size_t n, uint32_t a) {
    (void)self; void *p = alloc(n, a);
    if (!p) die("Unreal heap: out of memory (%zu bytes, alignment %u, %.2f GB in use)", n, a, atomic_load(&g_used) / 1073741824.0);
    return p;
}
static void *m_TryMalloc(void *self, size_t n, uint32_t a) { (void)self; return alloc(n, a); }
static void *m_Realloc(void *self, void *p, size_t n, uint32_t a) {
    (void)self; void *q = realloc_aligned(p, n, a);
    if (!q && n) die("Unreal heap: out of memory in Realloc (%zu bytes, alignment %u, %.2f GB in use)", n, a, atomic_load(&g_used) / 1073741824.0);
    return q;
}
static void *m_TryRealloc(void *self, void *p, size_t n, uint32_t a) { (void)self; return realloc_aligned(p, n, a); }
static void m_Free(void *self, void *p) { (void)self; release(p); }
static size_t m_QuantizeSize(void *self, size_t n, uint32_t a) { (void)self; (void)a; return malloc_good_size(n); }
static bool m_GetAllocationSize(void *self, void *p, size_t *out) { (void)self; if (!p) return false; *out = zone_size(p); return true; }
static void *m_Malloc32(void *self, uint32_t n, uint32_t a) { return m_Malloc(self, n, a); }
static void *m_Realloc32(void *self, void *p, uint32_t n, uint32_t a) { return m_Realloc(self, p, n, a); }
static uint32_t m_QuantizeSize32(void *self, uint32_t n, uint32_t a) { (void)self; (void)a; size_t q = malloc_good_size(n); return q > UINT32_MAX ? n : (uint32_t)q; }
static bool m_GetAllocationSize32(void *self, void *p, uint32_t *out) { (void)self; if (!p) return false; *out = (uint32_t)zone_size(p); return true; }
static void m_Trim(void *self) { (void)self; ue_freed_drain_thread(); }   // Trim (its bool argument is ignored) and TLS cache teardown/flush
static void m_Nothing(void *self) { (void)self; }   // TLS cache setup/mark calls and DumpAllocatorStats
static struct {
    void *header[2];   // Itanium offset to top and RTTI, immediately before the address point
    void *slots[NSLOT];
} g_vtable;
static const char *g_what;

// Observation gate OBS_UE_MALLOC, on the cut constructor call: the object in the register the gate number's upper bits name (x0), before anything calls it
static void obj_made(uint64_t *regs, int param) {
    *(void **)(uintptr_t)regs[param] = g_vtable.slots;
    static int once; if (!once++) LOG("%s: Unreal's allocator (FMallocBinned3 at %#llx) runs on a host malloc zone", g_what, (unsigned long long)regs[param]);
}

// Whether [a, a + n) may be Unreal heap memory: with the host allocator installed, a range outside the guest block that the host has mapped readable and writable.
// Unreal allocates the stacks of the threads it creates with FMemory (OCTOPATH TRAVELER II's game thread: nnMain at main+0x544 mallocs it with 4 KB alignment; its
// FRunnableThreads take theirs from inside larger allocations, so a stack is not always a block start, and malloc has no cheap lookup from an interior pointer), and
// nn::os::CreateThread moves such a stack into the stack region with svcMapMemory, whose source must be backed memory (hle_svc.c map_source_backed): this heap lives
// outside the guest block, so the check refused it and the SDK aborted in MapAliasStack before the game started (the caller has already checked the guest block's own regions)
int dm_ue_heap_owns(uint64_t a, uint64_t n) {
    if (!g_zone || !a || !n) return 0;
    int dm_guest_as_contains(uintptr_t a);   // hle_svc.c
    if (dm_guest_as_contains((uintptr_t)a) || dm_guest_as_contains((uintptr_t)(a + n - 1))) return 0;   // inside the guest block: not this heap
    vm_address_t at = (vm_address_t)a; vm_size_t sz = 0; vm_region_basic_info_data_64_t info; mach_msg_type_number_t cnt = VM_REGION_BASIC_INFO_COUNT_64; mach_port_t obj;
    if (vm_region_64(mach_task_self(), &at, &sz, VM_REGION_BASIC_INFO_64, (vm_region_info_t)&info, &cnt, &obj) != KERN_SUCCESS) return 0;   // vm_region_64: iOS has no mach_vm.h
    return at <= a && a + n <= at + sz && (info.protection & (VM_PROT_READ | VM_PROT_WRITE)) == (VM_PROT_READ | VM_PROT_WRITE);
}

// The host's vtable over the guest's (the trivial slots stay the guest's), and the zone behind it
static void fill(const uint8_t *vtable, int L, const char *what) {
    memcpy(g_vtable.header, vtable - sizeof g_vtable.header, sizeof g_vtable.header);
    void **slots = g_vtable.slots;
    memcpy(slots, vtable, sizeof slots[0] * k_lay[L].nslot);
    bool s32 = k_lay[L].size32;
    slots[k_lay[L].malloc_] = s32 ? (void *)m_Malloc32 : (void *)m_Malloc; slots[k_lay[L].realloc_] = s32 ? (void *)m_Realloc32 : (void *)m_Realloc;
    if (k_lay[L].try_malloc) slots[k_lay[L].try_malloc] = (void *)m_TryMalloc;
    if (k_lay[L].try_realloc) slots[k_lay[L].try_realloc] = (void *)m_TryRealloc;
    slots[k_lay[L].free_] = (void *)m_Free;
    slots[k_lay[L].quantize] = s32 ? (void *)m_QuantizeSize32 : (void *)m_QuantizeSize; slots[k_lay[L].get_size] = s32 ? (void *)m_GetAllocationSize32 : (void *)m_GetAllocationSize;
    for (int s = 0; s < 3 && k_lay[L].trim[s]; s++) slots[k_lay[L].trim[s]] = (void *)m_Trim;
    for (int s = 0; s < 5 && k_lay[L].nothing[s]; s++) slots[k_lay[L].nothing[s]] = (void *)m_Nothing;
    g_zone = malloc_create_zone(0, 0); malloc_set_zone_name(g_zone, "guest Unreal heap"); g_what = what;
}

// Called once the modules are loaded and relocated, before any guest code runs
void dm_ue_malloc_install(void) {
    for (int i = 0; i < g_nmod; i++) if (!strcmp(g_mod[i].name, "main")) {
        const module_t *m = &g_mod[i]; uint8_t *b = m->base;
        if (m->ue_malloc_obj && m->ue_malloc_vt) {   // UE3 GMalloc found by the rewriter (ue_malloc.py find_ue3)
            if (!m->ue_malloc_cut || !m->ue_malloc_cut_insn || m->ue_malloc_cut > m->text_end - 4 ||
                *(uint32_t *)(b + m->ue_malloc_cut) != m->ue_malloc_cut_insn) {
                LOG("[RED] main %.8s: main is rewritten without the allocator cut (its patches.py): Unreal's own allocator runs", m->build_id);
                return;
            }
            if (m->ue_malloc_obj < m->data_off || m->ue_malloc_obj + sizeof(void *) > m->guest_size ||
                m->ue_malloc_vt < m->ro_off || m->ue_malloc_vt + (uint64_t)k_lay[UE3].nslot * sizeof(void *) > m->guest_size) {
                LOG("[RED] main %.8s: UE3 allocator fixups out of range: Unreal's own allocator runs", m->build_id);
                return;
            }
            static char what[64]; snprintf(what, sizeof what, "main %.8s", m->build_id);
            fill(b + m->ue_malloc_vt, UE3, what);
            *(void **)(b + m->ue_malloc_obj) = g_vtable.slots;
            LOG("%s: Unreal's allocator (main+%#llx) runs on a host malloc zone", what, (unsigned long long)m->ue_malloc_obj);
            return;
        }
        if (m->ue_malloc_vt) {   // FMallocBinned3 found by the rewriter (ue_malloc.py)
            int L = -1;
            for (int k = 0; k < (int)(sizeof k_lay / sizeof k_lay[0]); k++) if (k_lay[k].name == (int)m->ue_malloc_slot) L = k;
            if (L < 0) { LOG("[RED] main: Unreal's FMallocBinned3 has its name getter at slot %u, a layout the host does not know: Unreal's own allocator runs on cut code", m->ue_malloc_slot); return; }
            if (!gate_obs_present(OBS_UE_MALLOC)) { LOG("[RED] main: the fixups name Unreal's FMallocBinned3 but main has no allocator gate: the allocator would have no vtable"); return; }
            static char what[64]; snprintf(what, sizeof what, "main %.8s", m->build_id);
            fill(b + m->ue_malloc_vt, L, what);
            gate_obs_set(OBS_UE_MALLOC, obj_made);
            return;
        }
    }
}
