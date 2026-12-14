// Memory accounting: when DM_MEMSTAT=<tsv path> is set, one line is logged per second (common to Mac / iOS).
//   DM_MEMSTAT_WALK=<N>: run the region walk below every N seconds (default 1); lines between walks repeat the last walk's class columns while the totals (task_info) stay per second (between walks, unattributed reflects the footprint delta since the last walk).
//   The walk is the costly part: vm_region_recurse_64 over the whole address space (~9.4 M cycles/frame on another core in OoT), every second; setting DM_MEMSTAT_WALK=30 cuts the memstat thread's CPU ~25x while keeping per-second totals.
//   Totals: phys_footprint (task_info TASK_VM_INFO, which the iOS memory limit is based on), os_proc_available_memory (iOS only), Metal currentAllocatedSize
//   Breakdown: walk this process's VM regions (vm_region_recurse_64, VM_REGION_SUBMAP_INFO_64), classify by region, and for each class record
//         virtual = address space size (reserved-only counts too), resident = pages_resident, charged = dirty pages + compressed/swapped-out pages, deduplicated by VM object (≈ the part that goes into phys_footprint)
//         dedup key = (object id, offset within the object); reason for dedup: Metal wraps the guest memory pool with "no copy", so the same object is mapped in several places (share_mode TRUESHARED, ref_count>1), and summing region by region would double count;
// measured on Mac, after per-object dedup Σcharged is 2,139 MiB against phys_footprint 2,111 MiB (+1.3%)
//   Classes: guest (the whole guest address space block, including the SetHeapSize heap, alias, stacks; data read from RomFS through pread also lands here), code (embedded / loaded module images),
//         malloc (host heap), gpu (IOAccelerator / IOSurface / Metal tagged regions), stack, file (file mappings), other
//   The part where charged ≠ phys_footprint (GPU private memory accounted by IOKit is not in any VM region) is listed separately as "unattributed" = footprint − Σcharged.
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#include <TargetConditionals.h>
#include <limits.h>
#include <mach/mach.h>
#include <mach/vm_statistics.h>
#include <stdatomic.h>
#if TARGET_OS_IPHONE
#include <os/proc.h>
#endif
#include "dm.h"

void svc_guest_range(uint8_t **base, size_t *size);
enum { C_GUEST, C_CODE, C_MALLOC, C_GPU, C_STACK, C_FILE, C_OTHER, NC };
enum { C_SYS = NC, NCC };
static const char *k_cls[NCC] = {"guest", "code", "malloc", "gpu", "stack", "file", "other", "system"};

static int classify(vm_address_t a, const vm_region_submap_info_data_64_t *in) {
    uint8_t *gb; size_t gs; svc_guest_range(&gb, &gs);
    if (gb && a >= (vm_address_t)gb && a < (vm_address_t)gb + gs) return C_GUEST;
    for (int i = 0; i < g_nmod; i++)
        if (a >= (vm_address_t)g_mod[i].base && a < (vm_address_t)g_mod[i].base + g_mod[i].size) return C_CODE;
    switch (in->user_tag) {
        case VM_MEMORY_MALLOC: case VM_MEMORY_MALLOC_SMALL: case VM_MEMORY_MALLOC_LARGE: case VM_MEMORY_MALLOC_HUGE:
        case VM_MEMORY_MALLOC_TINY: case VM_MEMORY_MALLOC_LARGE_REUSABLE: case VM_MEMORY_MALLOC_LARGE_REUSED:
        case VM_MEMORY_MALLOC_NANO: case VM_MEMORY_MALLOC_MEDIUM: return C_MALLOC;
        case VM_MEMORY_IOACCELERATOR: case VM_MEMORY_IOSURFACE: case VM_MEMORY_IOKIT: return C_GPU;
        case VM_MEMORY_STACK: return C_STACK;
    }
    if (in->external_pager) return C_FILE;
    return C_OTHER;
}

// Top-level span of the dyld shared cache: [first, last) of VM_MEMORY_SHARED_PMAP / VM_MEMORY_UNSHARED_PMAP submaps.
// Walking at depth=0 avoids descending silently into adjacent shared-cache submaps (a persistent depth>0 skipped
// is_submap on the next submap, misclassifying ~55 GB of dyld shared cache into "file" and "other tag 0" and crowding
// out real mappings from top file / top other). Only mach calls: safe in the crash signal handler.
static void shared_pmap_span(uint64_t *lo_out, uint64_t *hi_out) {
    uint64_t lo = UINT64_MAX, hi = 0;
    vm_address_t a = 0; vm_size_t sz;
    for (;;) {
        natural_t depth = 0;
        vm_region_submap_info_data_64_t in; mach_msg_type_number_t cnt = VM_REGION_SUBMAP_INFO_COUNT_64;
        if (vm_region_recurse_64(mach_task_self(), &a, &sz, &depth, (vm_region_recurse_info_t)&in, &cnt) != KERN_SUCCESS) break;
        if (in.is_submap && (in.user_tag == VM_MEMORY_SHARED_PMAP || in.user_tag == VM_MEMORY_UNSHARED_PMAP)) {
            uint64_t s = (uint64_t)a, e = s + (uint64_t)sz;
            if (s < lo) lo = s;
            if (e > hi) hi = e;
        }
        if (!sz || sz > UINT64_MAX - (uint64_t)a) break;
        a += sz;
    }
    *lo_out = lo < hi ? lo : 0;
    *hi_out = lo < hi ? hi : 0;
}

static int classify_top(vm_address_t a, vm_size_t sz, const vm_region_submap_info_data_64_t *in, uint64_t sh_lo, uint64_t sh_hi) {
    int c = classify(a, in);
    if (c == C_GUEST || c == C_CODE) return c;
    uint64_t s = (uint64_t)a, e = s + (uint64_t)sz;
    if (in->is_submap || (sh_hi > sh_lo && s >= sh_lo && e <= sh_hi)) return C_SYS;
    return c;
}

// DM_MEMSTAT_DUMP=seconds: once elapsed time reaches that second, write every top-level VM region ≥1 MiB (virtual or resident) line by line to <tsv>.regions
int dm_memstat_dump_regions(const char *path) {
    FILE *f = fopen(path, "w"); if (!f) return 0;
    fprintf(f, "start\tsize MiB\tclass\tuser_tag\tshare_mode\tobj_id\tref_count\tresident MiB\tdirty MiB\tswapped MiB\tfile\n");
    uint64_t sh_lo = 0, sh_hi = 0;
    shared_pmap_span(&sh_lo, &sh_hi);
    vm_address_t a = 0; vm_size_t sz; vm_size_t pg = vm_page_size;
    for (;;) {
        natural_t depth = 0;
        vm_region_submap_info_data_64_t in; mach_msg_type_number_t cnt = VM_REGION_SUBMAP_INFO_COUNT_64;
        if (vm_region_recurse_64(mach_task_self(), &a, &sz, &depth, (vm_region_recurse_info_t)&in, &cnt) != KERN_SUCCESS) break;
        int c = classify_top(a, sz, &in, sh_lo, sh_hi);
        if (sz >= (1ull << 20) || ((uint64_t)in.pages_resident * pg >> 20) >= 1)
            fprintf(f, "%#lx\t%lu\t%s\t%u\t%u\t%#x\t%u\t%llu\t%llu\t%llu\t%d\n", a, sz >> 20, k_cls[c], in.user_tag, in.share_mode,
                    in.object_id, in.ref_count, (uint64_t)in.pages_resident * pg >> 20, (uint64_t)in.pages_dirtied * pg >> 20, (uint64_t)in.pages_swapped_out * pg >> 20, in.external_pager);
        if (!sz || sz > UINT64_MAX - (uint64_t)a) break;
        a += sz;
    }
    fclose(f);
    return 1;
}

// The address-space census the crash handler writes after every crash and abort (crash.c on_crash): how much of the process's address space each class holds, the largest free gaps
// between the lowest and highest address the task may use (TASK_VM_INFO min / max_address) and the thread count. An iPhone without the extended-virtual-addressing entitlement has
// a few GB of address space (docs/reference/memory.md): a thread's stack, a realloc or a Metal heap that finds no room aborts there with the footprint far below the memory limit
// (GitHub issue #2444). Regions inside a submap (the dyld shared cache) are "system" here and never a gap. Only mach calls and fprintf: it runs in the signal handler
static void vm_fmt_size(char *b, size_t n, uint64_t v) {
    if (v >= (1ull << 30)) snprintf(b, n, "%.2f GB", v / 1073741824.0);
    else if (v >= (1ull << 20)) snprintf(b, n, "%.2f MB", v / 1048576.0);
    else if (v >= (1ull << 10)) snprintf(b, n, "%.1f KB", v / 1024.0);
    else snprintf(b, n, "%llu B", (unsigned long long)v);
}
typedef struct { uint64_t addr, size; uint32_t tag, prot; } vm_top_reg_t;
static void vm_top_add(vm_top_reg_t top[4], uint64_t addr, uint64_t size, uint32_t tag, uint32_t prot) {
    for (int i = 0; i < 4; i++) {
        if (size > top[i].size) {
            for (int j = 3; j > i; j--) top[j] = top[j - 1];
            top[i] = (vm_top_reg_t){addr, size, tag, prot};
            return;
        }
    }
}
void dm_vm_census(FILE *f) {
    uint64_t virt[NCC] = {0}, rcnt[NCC] = {0}, gap[3] = {0}, gap_at = 0, prev = 0, lo = 0, hi = 0, nreg = 0, tag[256] = {0};   // tag: "other" by VM user tag
    vm_top_reg_t top_file[4] = {{0}}, top_other[4] = {{0}};
    task_vm_info_data_t vi; mach_msg_type_number_t n = TASK_VM_INFO_COUNT;
    if (task_info(mach_task_self(), TASK_VM_INFO, (task_info_t)&vi, &n) == KERN_SUCCESS && n >= TASK_VM_INFO_REV2_COUNT) { lo = vi.min_address; hi = vi.max_address; }
    prev = lo;
    uint64_t sh_lo = 0, sh_hi = 0;
    shared_pmap_span(&sh_lo, &sh_hi);
    vm_address_t a = 0; vm_size_t sz;
    for (;;) {
        natural_t depth = 0;
        vm_region_submap_info_data_64_t in; mach_msg_type_number_t cnt = VM_REGION_SUBMAP_INFO_COUNT_64;
        if (vm_region_recurse_64(mach_task_self(), &a, &sz, &depth, (vm_region_recurse_info_t)&in, &cnt) != KERN_SUCCESS) break;
        uint64_t s = a, e = (uint64_t)a + sz;
        if (s > prev) {   // free address space between the last region and this one: keep the three largest
            uint64_t g = s - prev;
            if (g > gap[0]) { gap[2] = gap[1]; gap[1] = gap[0]; gap[0] = g; gap_at = prev; } else if (g > gap[1]) { gap[2] = gap[1]; gap[1] = g; } else if (g > gap[2]) gap[2] = g;
        }
        if (e > prev) prev = e;
        int c = classify_top(a, sz, &in, sh_lo, sh_hi); virt[c] += sz; rcnt[c]++; nreg++;
        if (c == C_FILE) vm_top_add(top_file, s, (uint64_t)sz, in.user_tag, (uint32_t)in.protection);
        if (c == C_OTHER) {
            tag[in.user_tag & 255] += sz;
            if (in.user_tag != VM_MEMORY_GUARD) vm_top_add(top_other, s, (uint64_t)sz, in.user_tag, (uint32_t)in.protection);
        }
        if (!sz || sz > UINT64_MAX - (uint64_t)a) break;
        a += sz;
    }
    if (hi > prev) { uint64_t g = hi - prev; if (g > gap[0]) { gap[2] = gap[1]; gap[1] = gap[0]; gap[0] = g; gap_at = prev; } else if (g > gap[1]) { gap[2] = gap[1]; gap[1] = g; } else if (g > gap[2]) gap[2] = g; }
    uint64_t used = 0; for (int c = 0; c < NCC; c++) used += virt[c];
    thread_act_array_t th; mach_msg_type_number_t nt = 0; int threads = -1;
    if (task_threads(mach_task_self(), &th, &nt) == KERN_SUCCESS) {
        threads = (int)nt;
        for (mach_msg_type_number_t i = 0; i < nt; i++) mach_port_deallocate(mach_task_self(), th[i]);
        vm_deallocate(mach_task_self(), (vm_address_t)th, nt * sizeof *th);
    }
    const double G = 1073741824.0;
    char g0[32], g1[32], g2[32]; vm_fmt_size(g0, sizeof g0, gap[0]); vm_fmt_size(g1, sizeof g1, gap[1]); vm_fmt_size(g2, sizeof g2, gap[2]);
    fprintf(f, "[dm] address space: %.2f GB in %llu regions between %#llx and %#llx (%.2f GB); largest free %s at %#llx, then %s and %s; threads %d\n",
            used / G, (unsigned long long)nreg, (unsigned long long)lo, (unsigned long long)hi, (hi - lo) / G, g0, (unsigned long long)gap_at, g1, g2, threads);
    fprintf(f, "[dm] address space by class (GB):");
    for (int c = 0; c < NCC; c++) fprintf(f, " %s %.2f", k_cls[c], virt[c] / G);
    fprintf(f, "; footprint %.2f GB; other by VM tag:", vi.phys_footprint / G);
    for (int k = 0; k < 3; k++) {   // the three largest tags of "other" (mach/vm_statistics.h VM_MEMORY_*; 0 = untagged, which holds plain mmap reservations)
        int best = -1; for (int t = 0; t < 256; t++) if (tag[t] && (best < 0 || tag[t] > tag[best])) best = t;
        if (best < 0) break;
        fprintf(f, " %d %.2f", best, tag[best] / G); tag[best] = 0;
    }
    fputc('\n', f);
    fprintf(f, "[dm] address space regions: malloc %llu, gpu %llu, file %llu, other %llu; top file:",
            (unsigned long long)rcnt[C_MALLOC], (unsigned long long)rcnt[C_GPU], (unsigned long long)rcnt[C_FILE], (unsigned long long)rcnt[C_OTHER]);
    for (int i = 0; i < 4 && top_file[i].size; i++) {
        char sb[32]; vm_fmt_size(sb, sizeof sb, top_file[i].size);
        uint32_t pr = top_file[i].prot;
        fprintf(f, " %#llx+%s(%c%c%c)", (unsigned long long)top_file[i].addr, sb,
                (pr & VM_PROT_READ) ? 'r' : '-', (pr & VM_PROT_WRITE) ? 'w' : '-', (pr & VM_PROT_EXECUTE) ? 'x' : '-');
    }
    fprintf(f, "; top other(!31):");
    for (int i = 0; i < 4 && top_other[i].size; i++) {
        char sb[32]; vm_fmt_size(sb, sizeof sb, top_other[i].size);
        uint32_t pr = top_other[i].prot;
        fprintf(f, " %#llx+%s(tag=%u,%c%c%c)", (unsigned long long)top_other[i].addr, sb, top_other[i].tag,
                (pr & VM_PROT_READ) ? 'r' : '-', (pr & VM_PROT_WRITE) ? 'w' : '-', (pr & VM_PROT_EXECUTE) ? 'x' : '-');
    }
    fputc('\n', f);
}

int dm_memstat_walk_interval(const char *s) {
    if (!s || s[0] < '0' || s[0] > '9') return 1;
    errno = 0;
    char *end = NULL;
    long v = strtol(s, &end, 10);
    if (errno != 0 || !end || *end != '\0' || v < 1 || v > INT_MAX) return 1;
    return (int)v;
}

int dm_memstat_dump_at(const char *s) {
    if (!s || s[0] < '0' || s[0] > '9') return -1;
    errno = 0;
    char *end = NULL;
    long v = strtol(s, &end, 10);
    if (errno != 0 || !end || *end != '\0' || v < 0 || v > INT_MAX) return -1;
    return (int)v;
}

// Match the %.0f elapsed seconds printed in memstat.tsv so a run that logs second N never misses DM_MEMSTAT_DUMP=N when each walk + sleep(1) exceeds 1 s.
int dm_memstat_should_dump(int dump_at, double elapsed_s) {
    return dump_at >= 0 && elapsed_s + 0.5 >= (double)dump_at;
}

void dm_memstat_sample(FILE *f, double t, id<MTLDevice> dev, int walk) {
    task_vm_info_data_t vi = {0}; mach_msg_type_number_t n = TASK_VM_INFO_COUNT;
    uint64_t fp = task_info(mach_task_self(), TASK_VM_INFO, (task_info_t)&vi, &n) == KERN_SUCCESS ? vi.phys_footprint : 0;
    uint64_t avail = 0;
#if TARGET_OS_IPHONE
    avail = os_proc_available_memory();
#endif
    static uint64_t virt[NC], res[NC], bill[NC];   // kept between walks: a line without a walk repeats the last one's classes
    if (walk) {
        memset(virt, 0, sizeof virt); memset(res, 0, sizeof res); memset(bill, 0, sizeof bill);
        static uint32_t seen[1 << 16]; static uint32_t gen; gen++; if (!gen) { memset(seen, 0, sizeof seen); gen = 1; }   // Objects already counted in this sample (open addressing)
        vm_address_t a = 0; vm_size_t sz; natural_t depth = 0; vm_size_t pg = vm_page_size;
        for (;;) {
            vm_region_submap_info_data_64_t in; mach_msg_type_number_t cnt = VM_REGION_SUBMAP_INFO_COUNT_64;
            if (vm_region_recurse_64(mach_task_self(), &a, &sz, &depth, (vm_region_recurse_info_t)&in, &cnt) != KERN_SUCCESS) break;
            if (in.is_submap) { depth++; continue; }
            int c = classify(a, &in);
            virt[c] += sz; res[c] += (uint64_t)in.pages_resident * pg;
            if (!in.external_pager) {                             // File pages are reclaimable and do not count toward footprint
                static uint64_t key[1 << 16];                     // Key = (object id, offset within the object): the pieces of one object split apart by mprotect cover different pages and must not be merged
                uint64_t k = (uint64_t)in.object_id << 32 ^ (in.offset >> 14);
                uint32_t h = (uint32_t)((k * 0x9E3779B97F4A7C15ull) >> 48), dup = 0;
                while (seen[h] == gen) { if (key[h] == k) { dup = 1; break; } h = (h + 1) & 0xFFFF; }
                if (!dup) { seen[h] = gen; key[h] = k; bill[c] += ((uint64_t)in.pages_dirtied + in.pages_swapped_out) * pg; }
            }
            a += sz;
        }
    }
    uint64_t sum = 0; for (int c = 0; c < NC; c++) sum += bill[c];
    fprintf(f, "%.0f\t%llu\t%llu\t%llu\t%llu\t%llu\t%lld\t%lld", t, fp >> 20, avail >> 20, (unsigned long long)(dev.currentAllocatedSize >> 20),
            vi.internal >> 20, vi.compressed >> 20, (vi.ledger_tag_graphics_footprint + vi.ledger_tag_graphics_footprint_compressed) >> 20,
            (long long)(vi.limit_bytes_remaining >> 20));
    for (int c = 0; c < NC; c++) fprintf(f, "\t%llu/%llu/%llu", virt[c] >> 20, res[c] >> 20, bill[c] >> 20);
    fprintf(f, "\t%llu\t%lld\n", sum >> 20, ((int64_t)fp - (int64_t)sum) >> 20);
    fflush(f);
}

// One line of the process's memory in the log, with a walk: the footprint, the system's room (iOS), Metal's allocations, the graphics ledger, and the charged memory by class (the end of a session)
void dm_memstat_log(const char *when) {
    task_vm_info_data_t vi = {0}; mach_msg_type_number_t n = TASK_VM_INFO_COUNT;
    uint64_t fp = task_info(mach_task_self(), TASK_VM_INFO, (task_info_t)&vi, &n) == KERN_SUCCESS ? vi.phys_footprint : 0, avail = 0;
#if TARGET_OS_IPHONE
    avail = os_proc_available_memory();
#endif
    char *buf = NULL; size_t len = 0; FILE *f = open_memstream(&buf, &len);
    if (!f) return;
    dm_memstat_sample(f, 0, MTLCreateSystemDefaultDevice(), 1);
    fclose(f);
    // the sample's columns after its first eight: virtual/resident/charged MB of each class, then the charged sum and the unattributed rest
    char cls[512] = ""; size_t at = 0; int col = 0;
    for (char *tok = buf ? strtok(buf, "\t\n") : NULL; tok; tok = strtok(NULL, "\t\n"), col++) {
        if (col == 3 || col == 6) at += (size_t)snprintf(cls + at, sizeof cls - at, "%s%s %s MB", at ? ", " : "", col == 3 ? "Metal" : "graphics ledger", tok);
        else if (col >= 8 && col < 8 + NC) {
            char *charged = strrchr(tok, '/');
            if (charged && at < sizeof cls) at += (size_t)snprintf(cls + at, sizeof cls - at, ", %s %s MB", k_cls[col - 8], charged + 1);
        }
        if (at >= sizeof cls) at = sizeof cls - 1;
    }
    free(buf);
    char room[48] = "";
    if (avail) snprintf(room, sizeof room, ", room %llu MB", (unsigned long long)(avail >> 20));
    LOG("[mem] %s: footprint %llu MB%s; %s (charged)", when, (unsigned long long)(fp >> 20), room, cls);
}

typedef struct {
    char *path;
    int walk_every;
} memstat_cfg_t;

static void *memstat_thread(void *arg) {
    memstat_cfg_t *cfg = (memstat_cfg_t *)arg;
    pthread_setname_np("memstat");   // named, so DM_THRCPU and profiles show its cost
    FILE *f = fopen(cfg->path, "w");
    if (!f) { LOG("memstat: cannot open %s", cfg->path); free(cfg->path); free(cfg); return NULL; }
    LOG("memstat: regions every %d s", cfg->walk_every);
    fprintf(f, "# unit MiB; kernel accounting internal / compressed / graphics ledger / headroom to the limit; class columns = virtual/resident/charged (deduplicated per object); charged total = Σ private charged; unattributed = phys_footprint − charged total\nseconds\tphys_footprint\tavailable\tmetal_alloc\tinternal\tcompressed\tgraphics\theadroom");
    for (int c = 0; c < NC; c++) fprintf(f, "\t%s", k_cls[c]);
    fprintf(f, "\tcharged total\tunattributed\n");
    id<MTLDevice> dev = MTLCreateSystemDefaultDevice();   // The same device object as the graphics backend (the system default device singleton)
    uint64_t t0 = now_ns();
    int dump_at = dm_memstat_dump_at(getenv("DM_MEMSTAT_DUMP"));
    int dumped = 0;
    char dp[1100]; snprintf(dp, sizeof dp, "%s.regions", cfg->path);
    int walk_every = cfg->walk_every;
    free(cfg->path); free(cfg);
    for (int sec = 0;; sec++) {
        double elapsed = (now_ns() - t0) / 1e9;
        dm_memstat_sample(f, elapsed, dev, sec % walk_every == 0);
        if (!dumped && dm_memstat_should_dump(dump_at, elapsed)) {
            dumped = 1;
            if (dm_memstat_dump_regions(dp)) LOG("memstat: wrote regions to %s at %.1f s", dp, elapsed);
            else LOG("memstat: cannot write regions to %s", dp);
        }
        sleep(1);
    }
    return NULL;
}

static void memstat_start(void) {
    const char *p = getenv("DM_MEMSTAT");
    if (!p || !*p) return;
    char *path = NULL;
#if TARGET_OS_IPHONE
    if (*p != '/') { size_t n = strlen(getenv("HOME")) + strlen(p) + 16; path = malloc(n); if (path) snprintf(path, n, "%s/Documents/%s", getenv("HOME"), p); }   // Relative name → the container's Documents (the container path is not known before launch)
    else
#endif
    path = strdup(p);
    memstat_cfg_t *cfg = malloc(sizeof *cfg);
    if (!cfg || !path) { free(path); free(cfg); return; }
    cfg->path = path;
    cfg->walk_every = dm_memstat_walk_interval(getenv("DM_MEMSTAT_WALK"));
    pthread_t th;
    if (pthread_create(&th, NULL, memstat_thread, cfg) != 0) { free(cfg->path); free(cfg); return; }
    pthread_detach(th);
}

// ---------- Per-thread CPU: DM_THRCPU=<tsv path>[,interval in seconds (default 10)] (common to Mac / iOS; on iOS a relative name → the container's Documents) ----------
// Every interval, walk all threads of this process (task_threads), take the thread name and user + system CPU time (ns) from THREAD_EXTENDED_INFO, and difference them by thread id:
// each line is "seconds, thread id, thread name, CPU% (100 = one core)"; the last line is "seconds, -, total, CPU%". Used for heat attribution (which thread eats CPU); enable together with DM_HEAT to compare against thermal state.
#include <mach/thread_info.h>
#define THR_MAX 512
static void *thrcpu_thread(void *p) {
    char path[1024]; int iv = 10; { const char *c = strchr((const char *)p, ','); snprintf(path, sizeof path, "%.*s", c ? (int)(c - (const char *)p) : (int)strlen(p), (const char *)p); if (c) iv = atoi(c + 1); }
    FILE *f = fopen(path, "w"); if (!f) return NULL;
    fprintf(f, "seconds\tthread ID\tthread name\tCPU%%\n"); fflush(f);
    static uint64_t ids[THR_MAX], last[THR_MAX]; int n = 0; uint64_t t0 = now_ns(), tl = t0;
    for (;;) {
        sleep(iv); uint64_t t = now_ns(); double dt = (t - tl) / 1e9, tot = 0; tl = t;
        thread_act_array_t th; mach_msg_type_number_t nt = 0;
        if (task_threads(mach_task_self(), &th, &nt) != KERN_SUCCESS) continue;
        for (mach_msg_type_number_t i = 0; i < nt; i++) {
            thread_extended_info_data_t ei; mach_msg_type_number_t c1 = THREAD_EXTENDED_INFO_COUNT;
            thread_identifier_info_data_t ii; mach_msg_type_number_t c2 = THREAD_IDENTIFIER_INFO_COUNT;
            if (thread_info(th[i], THREAD_EXTENDED_INFO, (thread_info_t)&ei, &c1) == KERN_SUCCESS && thread_info(th[i], THREAD_IDENTIFIER_INFO, (thread_info_t)&ii, &c2) == KERN_SUCCESS) {
                uint64_t cpu = ei.pth_user_time + ei.pth_system_time; int k = 0; while (k < n && ids[k] != ii.thread_id) k++;
                if (k == n && n < THR_MAX) { ids[n] = ii.thread_id; last[n] = cpu; n++; }   // New thread: only record the baseline this round
                else if (k < n) { double pct = (cpu - last[k]) / 1e9 / dt * 100; last[k] = cpu; tot += pct;
                    if (pct >= 0.5) { char gn[96]; int thr_name_of(pthread_t, char *, size_t); pthread_t pt = pthread_from_mach_thread_np(th[i]);
                        const char *nm = pt && thr_name_of(pt, gn, sizeof gn) ? gn : ei.pth_name[0] ? ei.pth_name : "-";   // Guest thread: handle + guest name; host thread: pthread name
                        fprintf(f, "%.0f\t%llu\t%s\t%.1f\n", (t - t0) / 1e9, ii.thread_id, nm, pct); } }
            }
            mach_port_deallocate(mach_task_self(), th[i]);
        }
        vm_deallocate(mach_task_self(), (vm_address_t)th, nt * sizeof *th);
        fprintf(f, "%.0f\t-\ttotal\t%.1f\n", (t - t0) / 1e9, tot); fflush(f);
    }
    return NULL;
}
static void thrcpu_start(void) {
    const char *p = getenv("DM_THRCPU");
    if (!p || !*p) return;
    char *spec = strdup(p);
#if TARGET_OS_IPHONE
    if (*p != '/') { size_t n = strlen(getenv("HOME")) + strlen(p) + 16; spec = malloc(n); snprintf(spec, n, "%s/Documents/%s", getenv("HOME"), p); }
#endif
    pthread_t th; pthread_create(&th, NULL, thrcpu_thread, spec); pthread_detach(th);
}
// DM_MEMSTAT and DM_THRCPU, started once by the host's loading (main.c host_preload), not by a constructor: on iOS a constructor runs before the app's main() sets what Documents/env.txt
// holds, so either switch set there did nothing (GitHub issue #1184)
void dm_diag_samplers_start(void) {
    static atomic_int once;
    if (atomic_exchange(&once, 1)) return;
    memstat_start(); thrcpu_start();
}
