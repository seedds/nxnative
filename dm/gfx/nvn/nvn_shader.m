// Layer 2: Shader maps, packed library I/O, reflection/specialization, c1 constant banks,
// depth-mode tracking, side libraries, and builtins. See nvn_shader.h.
#import "nvn_shader.h"
#import <CommonCrypto/CommonDigest.h>
#include <TargetConditionals.h>
#include <errno.h>
#include <fcntl.h>
#include <libgen.h>
#include <mach-o/dyld.h>
#include <objc/runtime.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>
#include "../../host/dm.h"
#include "../../host/game_profile.h"
#include "../../host/programs_tsv.h"
#include "host_msl.h"
#include "nvn_builtin.h"

const char *dm_sh_chain(void);
#define DMSH_CHAIN dm_sh_chain()

#define MLOG(...) dm_log("[dm] [nvn-mtl] " __VA_ARGS__)
#define MDIE(...) do { MLOG("FATAL " __VA_ARGS__); abort(); } while (0)
static void *realloc_or_die(void *p, size_t bytes, const char *what) {
    void *grown = realloc(p, bytes);
    if (!grown) MDIE("no memory for %s (%zu bytes)", what, bytes);
    return grown;
}

// ---------- Downward hooks & I/O ops ----------
static nvn_shader_hooks g_sh_hooks;
void nvn_shader_set_runtime_hooks(const nvn_shader_hooks *hooks) {
    if (hooks) g_sh_hooks = *hooks;
    else memset(&g_sh_hooks, 0, sizeof g_sh_hooks);
}

static nvn_shader_io_ops g_sh_io;
void nvn_shader_set_io_ops(const nvn_shader_io_ops *ops) {
    if (ops) g_sh_io = *ops;
    else memset(&g_sh_io, 0, sizeof g_sh_io);
}

static void *sh_mmap(void *p, size_t n, int prot, int flags, int fd, off_t off) {
    return g_sh_io.mmap_fn ? g_sh_io.mmap_fn(p, n, prot, flags, fd, off) : mmap(p, n, prot, flags, fd, off);
}
static int sh_munmap(void *p, size_t n) {
    return g_sh_io.munmap_fn ? g_sh_io.munmap_fn(p, n) : munmap(p, n);
}
static dispatch_data_t sh_data_create(const void *buf, size_t sz, dispatch_queue_t q, dispatch_block_t dtor) {
    return g_sh_io.data_create_fn ? g_sh_io.data_create_fn(buf, sz, q, dtor) : dispatch_data_create(buf, sz, q, dtor);
}
static dispatch_data_t sh_data_subrange(dispatch_data_t d, size_t off, size_t sz) {
    return g_sh_io.data_subrange_fn ? g_sh_io.data_subrange_fn(d, off, sz) : dispatch_data_create_subrange(d, off, sz);
}
static kern_return_t sh_task_info(task_name_t task, task_flavor_t flavor, task_info_t out, mach_msg_type_number_t *n) {
    return g_sh_io.task_info_fn ? g_sh_io.task_info_fn(task, flavor, out, n) : task_info(task, flavor, out, n);
}
static kern_return_t sh_vm_region(vm_map_t task, vm_address_t *a, vm_size_t *size, natural_t *depth, vm_region_recurse_info_t info, mach_msg_type_number_t *n) {
    return g_sh_io.vm_region_fn ? g_sh_io.vm_region_fn(task, a, size, depth, info, n) : vm_region_recurse_64(task, a, size, depth, info, n);
}
static int sh_image_map(const romfs_img *m, const img_ent *x, msl_map *out) {
    if (!x->b) { errno = EINVAL; return 0; }
    uint64_t delta = x->a % (uint64_t)getpagesize();
    void *p = sh_mmap(NULL, (size_t)(x->b + delta), PROT_READ, MAP_SHARED, m->fd, (off_t)(x->a - delta));
    if (p == MAP_FAILED) return 0;
    out->base = p; out->base_len = (size_t)(x->b + delta); out->data = (const char *)p + delta; out->size = (size_t)x->b;
    return 1;
}

static int sh_has_pso4_compiler(void) {
    return g_sh_hooks.has_pso4_compiler ? g_sh_hooks.has_pso4_compiler() : 0;
}
static id<MTLFunction> sh_dev_fn(id<MTLLibrary> lib, NSString *name, MTLFunctionConstantValues *cv, NSError **out) {
    if (!lib || !name || !cv) return nil;
    if (g_sh_hooks.dev_fn) return g_sh_hooks.dev_fn(lib, name, cv, out);
    return [lib newFunctionWithName:name constantValues:cv error:out];
}
static id<MTLLibrary> sh_compile_source(NSString *source, MTLCompileOptions *options, NSError **out) {
    if (g_sh_hooks.compile_source) return g_sh_hooks.compile_source(source, options, out);
    return [g_dev newLibraryWithSource:source options:options error:out];
}
static id<MTLLibrary> sh_host_lib(const char *name, NSError **out) {
    if (g_sh_hooks.host_lib) return g_sh_hooks.host_lib(name, out);
    return lib_tag_host(host_msl_lib(g_dev, nil, name, out), name);
}

// ---------- Missing / bf_want shader key lists ----------
// A list of shader keys the host keeps for the next shader build: each key appended once to the file the environment names (bf_want.tsv, shader_missing.txt). A shader's key is
// its 16 hex digits, with or without the route suffix (NvShader keys are "<key>_b"), as dmsh_build.py reads the list. The keys are held in a table, not a list searched per note: a missing
// shader is noted for every program that asks for it, and a large game's file can hold tens of thousands (Pokopia's map has 131,426). The file is only appended to, each key in one write
// with O_APPEND, so two hosts of one title cannot interleave a line; a line a stopped host or a full disk left half written is not read as a key and gets its newline before the next one
static int want_hex(const char *s, uint64_t *out) {   // s starts with 16 hex digits
    uint64_t v = 0;
    for (int i = 0; i < 16; i++) {
        char c = s[i];
        int d = c >= '0' && c <= '9' ? c - '0' : c >= 'a' && c <= 'f' ? c - 'a' + 10 : c >= 'A' && c <= 'F' ? c - 'A' + 10 : -1;
        if (d < 0) return 0;
        v = v << 4 | (uint64_t)d;
    }
    *out = v; return 1;
}
static int want_add(want_list *w, uint64_t k) {   // 1 when k is new. Open addressing, 0 is an empty slot (key 0 has a flag), at most half full
    if (!k) { int fresh = !w->has0; w->has0 = 1; return fresh; }
    if ((w->n + 1) * 2 > w->cap) {
        size_t cap = w->cap ? w->cap * 2 : 256;
        uint64_t *t = realloc_or_die(NULL, cap * sizeof *t, "the shader key list");
        memset(t, 0, cap * sizeof *t);
        for (size_t i = 0; i < w->cap; i++) if (w->tab[i]) {
            size_t j = (size_t)(w->tab[i] * 0x9E3779B97F4A7C15ull >> 20) & (cap - 1);
            while (t[j]) j = (j + 1) & (cap - 1);
            t[j] = w->tab[i];
        }
        free(w->tab); w->tab = t; w->cap = cap;
    }
    for (size_t i = (size_t)(k * 0x9E3779B97F4A7C15ull >> 20) & (w->cap - 1);; i = (i + 1) & (w->cap - 1)) {
        if (w->tab[i] == k) return 0;
        if (!w->tab[i]) { w->tab[i] = k; w->n++; return 1; }
    }
}
void want_note(want_list *w, const char *key) {
    const char *path = getenv(w->env); uint64_t k;
    if (!path || !*path || !key || strlen(key) < 16 || (key[16] && key[16] != '_') || !want_hex(key, &k)) return;
    pthread_mutex_lock(&w->mu);
    if (!w->loaded) {
        FILE *f = fopen(path, "r"); char line[64]; uint64_t v;
        if (f) { while (fgets(line, sizeof line, f)) { size_t l = strcspn(line, "\r\n"); w->torn = !line[l]; if (l == 16 && line[l] && want_hex(line, &v)) want_add(w, v); } fclose(f); }   // NOLINT(clang-analyzer-unix.BlockInCriticalSection): a one-time load under the list's lock, which a note needs before it can tell a key is new
        w->loaded = 1;
    }
    // Prefetch and the draw can miss the same shader. Publish its key before writing so replay never waits for an append
    // to find a known key. Only new keys serialize on the file, including the repair of a torn line.
    int fresh = want_add(w, k);
    pthread_mutex_unlock(&w->mu);
    if (fresh) {
        pthread_mutex_lock(&w->append_mu);
        char line[18]; int n = 0;
        if (w->torn) line[n++] = '\n';
        memcpy(line + n, key, 16); n += 16; line[n++] = '\n';
        int fd = open(path, O_WRONLY | O_CREAT | O_APPEND | O_CLOEXEC, 0644), err = errno;
        ssize_t put = fd >= 0 ? write(fd, line, (size_t)n) : -1;
        if (fd >= 0) { if (put < 0) err = errno; close(fd); }
        if (put == n) w->torn = 0;
        else {
            if (put > 0) w->torn = 1;
            if (!w->warned) { w->warned = 1; MLOG("[RED] cannot add shader key %.16s to %s: %s", key, path, put < 0 ? strerror(err) : "short write"); }
        }
        pthread_mutex_unlock(&w->append_mu);
    }
}
want_list g_bf_want = WANT_LIST("DM_NVN_BF_WANT");
void bf_want_note(const char *key) { want_note(&g_bf_want, key); }
// The shaders the library lacked, kept for the next --seen-shaders build (scripts/build_ipa_from_nsp.py seen_lists). The same two red lines say so, but only in a log: the Mac launcher renames
// the log at every start and keeps one earlier log, and the run command's tee starts its file again, so a key was gone after two more starts, one of them perhaps only opening the settings
// window (GitHub issue #1519). Written when the shader is missed, so no later start has to search a log. Only <key> or <key>_b, what those lines name: the geometry routes' libraries
// (<key>_bg<n>, _bgv, _bl<n>) and rt_library_b are not keys of the shader map. DM_NVN_MISSING_KEYS: the launcher and the partial run command set it, so an iPhone never writes one
want_list g_missing_want = WANT_LIST("DM_NVN_MISSING_KEYS");
void shader_missing_note(const char *key) {
    size_t l = strlen(key);
    if (l == 16 || (l == 18 && !strcmp(key + 16, "_b"))) want_note(&g_missing_want, key);
}

// ---------- c1 constant banks & cb_extent ----------
static NSMutableArray *g_c1_banks;
static size_t g_c1_bank_off;
size_t g_c1_alloc_bytes, g_c1_data_bytes;
uint64_t g_c1_count;
NSMutableSet<NSString *> *g_c1_full;
int g_c1_full_valid;
NSDictionary<NSString *, NSString *> *g_cb_ext;   // cb_extent.tsv: shader key → "reg:bytes ..." (how far into each uniform slot the shader can read); nil when stale or missing
static os_unfair_lock g_c1_lock = OS_UNFAIR_LOCK_INIT;

void c1_stats(uint32_t *bufs, uint64_t *alloc_bytes, uint64_t *data_bytes) {
    os_unfair_lock_lock(&g_c1_lock);
    if (bufs) *bufs = (uint32_t)g_c1_banks.count;
    if (alloc_bytes) *alloc_bytes = (uint64_t)g_c1_alloc_bytes;
    if (data_bytes) *data_bytes = (uint64_t)g_c1_data_bytes;
    os_unfair_lock_unlock(&g_c1_lock);
}

// ---------- Packed shader library image slots ----------
_Atomic uint64_t g_lib_data_n, g_lib_data_bytes, g_lib_data_fails, g_lib_data_fail_bytes;
#define MSL_SLOT_INIT { .lock = PTHREAD_MUTEX_INITIALIZER }
msl_img_slot_t g_msl_slots[MSL_MAX_LIBS] = {
    MSL_SLOT_INIT, MSL_SLOT_INIT, MSL_SLOT_INIT, MSL_SLOT_INIT,
    MSL_SLOT_INIT, MSL_SLOT_INIT, MSL_SLOT_INIT, MSL_SLOT_INIT,
    MSL_SLOT_INIT, MSL_SLOT_INIT, MSL_SLOT_INIT, MSL_SLOT_INIT,
    MSL_SLOT_INIT, MSL_SLOT_INIT, MSL_SLOT_INIT, MSL_SLOT_INIT,
};
static dispatch_data_t g_msl_slot_data[MSL_MAX_LIBS];

// ---------- Shader mapping table: Switch control section hash → PC metallib (produced by dm/gfx/tools/shader_map.py) ----------
NSMutableDictionary<NSString *, NSString *> *g_shmap;
NSMutableDictionary<NSString *, NSString *> *g_shmap_tbl_owner;   // g_shmap instance backed by g_shmap_tbl (tests that swap g_shmap bypass g_shmap_tbl)
NSMutableSet<NSString *> *g_up_keys;
NSString *g_shmap_path, *g_msl_dir;

typedef struct {
    uint64_t hash;
    uint32_t key_off;   // 1-based offset into g_shmap_arena (0 = empty)
    uint8_t stage_id;
    uint8_t lib_idx;
} shmap_tbl_ent;
static shmap_tbl_ent *g_shmap_tbl;
static size_t g_shmap_tbl_cap, g_shmap_tbl_n;
static char *g_shmap_arena;
static size_t g_shmap_arena_len, g_shmap_arena_cap;

static NSString *shmap_stage_str(uint8_t id) {
    switch (id) {
        case 1: return @"vertex";
        case 2: return @"pixel";
        case 3: return @"compute";
        case 4: return @DMSH_KIND_GEOMETRY;
        case 5: return @"tess_control";
        case 6: return @"tess_evaluation";
        case 7: return @"task";
        case 8: return @"mesh";
        default: return nil;
    }
}
static uint8_t shmap_stage_id_bytes(const char *s, size_t n) {
    if (n == 6 && !memcmp(s, "vertex", 6)) return 1;
    if (n == 5 && !memcmp(s, "pixel", 5)) return 2;
    if (n == 7 && !memcmp(s, "compute", 7)) return 3;
    if (n == sizeof DMSH_KIND_GEOMETRY - 1 && !memcmp(s, DMSH_KIND_GEOMETRY, sizeof DMSH_KIND_GEOMETRY - 1)) return 4;
    if (n == 12 && !memcmp(s, "tess_control", 12)) return 5;
    if (n == 15 && !memcmp(s, "tess_evaluation", 15)) return 6;
    if (n == 4 && !memcmp(s, "task", 4)) return 7;
    if (n == 4 && !memcmp(s, "mesh", 4)) return 8;
    return 0;
}
static uint64_t shmap_key_hash(const char *s, size_t n) {
    uint64_t h = 14695981039346656037ull;
    for (size_t i = 0; i < n; i++) { h ^= (uint8_t)s[i]; h *= 1099511628211ull; }
    return h ? h : 1;
}
static uint32_t shmap_arena_add(const char *s, size_t n) {
    if (!g_shmap_arena) {
        g_shmap_arena_cap = 1024u * 1024u;
        g_shmap_arena = malloc(g_shmap_arena_cap);
        g_shmap_arena_len = 1;   // offset 0 reserved for empty slot
        if (g_shmap_arena) g_shmap_arena[0] = 0;
    }
    if (!g_shmap_arena) return 0;
    size_t need = g_shmap_arena_len + n + 1;
    if (need > g_shmap_arena_cap) {
        size_t nc = g_shmap_arena_cap * 2;
        while (nc < need) nc *= 2;
        char *na = realloc(g_shmap_arena, nc);
        if (!na) return 0;
        g_shmap_arena = na; g_shmap_arena_cap = nc;
    }
    uint32_t off = (uint32_t)g_shmap_arena_len;
    memcpy(g_shmap_arena + off, s, n);
    g_shmap_arena[off + n] = 0;
    g_shmap_arena_len += n + 1;
    return off;
}
static int shmap_tbl_insert(const char *key, size_t klen, uint8_t stage_id, uint8_t lib_idx) {
    if (!klen || !stage_id) return 0;
    if (!g_shmap_tbl || (g_shmap_tbl_n + 1) * 2 >= g_shmap_tbl_cap) {
        size_t nc = g_shmap_tbl_cap ? g_shmap_tbl_cap * 2 : 65536;
        shmap_tbl_ent *nt = calloc(nc, sizeof *nt);
        if (!nt) return 0;
        if (g_shmap_tbl) for (size_t i = 0; i < g_shmap_tbl_cap; i++) {
            shmap_tbl_ent e = g_shmap_tbl[i];
            if (!e.key_off) continue;
            size_t j = (size_t)(e.hash & (nc - 1));
            while (nt[j].key_off) j = (j + 1) & (nc - 1);
            nt[j] = e;
        }
        free(g_shmap_tbl); g_shmap_tbl = nt; g_shmap_tbl_cap = nc;
    }
    shmap_tbl_ent *tbl = g_shmap_tbl;
    if (!tbl || !g_shmap_tbl_cap) return 0;
    uint64_t h = shmap_key_hash(key, klen);
    size_t j = (size_t)(h & (g_shmap_tbl_cap - 1));
    while (tbl[j].key_off) {
        shmap_tbl_ent *e = &tbl[j];
        const char *ek = g_shmap_arena + e->key_off;
        if (e->hash == h && !strncmp(ek, key, klen) && ek[klen] == 0) {
            if (lib_idx) return 0;
            e->stage_id = stage_id;
            return 1;
        }
        j = (j + 1) & (g_shmap_tbl_cap - 1);
    }
    uint32_t off = shmap_arena_add(key, klen);
    if (!off) return 0;
    tbl[j] = (shmap_tbl_ent){.hash = h, .key_off = off, .stage_id = stage_id, .lib_idx = lib_idx};
    g_shmap_tbl_n++;
    return 1;
}
static const shmap_tbl_ent *shmap_tbl_find_bytes(const char *key, size_t klen) {
    if (!g_shmap_tbl || !g_shmap_tbl_cap || !g_shmap_arena || !key || !klen) return NULL;
    uint64_t h = shmap_key_hash(key, klen);
    size_t j = (size_t)(h & (g_shmap_tbl_cap - 1));
    while (g_shmap_tbl[j].key_off) {
        const shmap_tbl_ent *e = &g_shmap_tbl[j];
        const char *ek = g_shmap_arena + e->key_off;
        if (e->hash == h && !strncmp(ek, key, klen) && ek[klen] == 0) return e;
        j = (j + 1) & (g_shmap_tbl_cap - 1);
    }
    return NULL;
}
NSString *shmap_stage_only(NSString *key) {
    if (!key) return nil;
    NSString *s = g_shmap[key];
    if (s) return s;
    if (g_shmap && g_shmap == g_shmap_tbl_owner) {
        const char *u = key.UTF8String;
        if (!u) return nil;
        const shmap_tbl_ent *e = shmap_tbl_find_bytes(u, strlen(u));
        return e ? shmap_stage_str(e->stage_id) : nil;
    }
    return nil;
}
@implementation MslSibLib
- (instancetype)init { if ((self = [super init])) pthread_mutex_init(&tables_lock, NULL); return self; }
- (void)dealloc { pthread_mutex_destroy(&tables_lock); }
@end
NSMutableArray<MslSibLib *> *g_sib_libs;   // sibling NVN libraries from DM_PROGRAMS (indices 1..g_sib_libs.count)
NSMutableDictionary<NSString *, NSNumber *> *g_shlib;   // base shader key → 1-based index into g_sib_libs (absent = primary library 0)
static NSString *msl_base_key(NSString *pc) {
    NSRange u = [pc rangeOfString:@"_"];
    return u.location == NSNotFound ? pc : [pc substringToIndex:u.location];
}
uint8_t msl_lib_index(NSString *pc) {
    if (!pc) return 0;
    if (g_shlib) {
        NSNumber *n = g_shlib[pc] ?: g_shlib[msl_base_key(pc)];
        if (n) return (uint8_t)n.unsignedIntValue;
    }
    if (g_shmap && g_shmap == g_shmap_tbl_owner && g_sib_libs.count) {
        const char *u = pc.UTF8String;
        if (!u) return 0;
        size_t ul = strlen(u);
        const shmap_tbl_ent *e = shmap_tbl_find_bytes(u, ul);
        if (!e) {
            const char *us = memchr(u, '_', ul);
            if (us) e = shmap_tbl_find_bytes(u, (size_t)(us - u));
        }
        return e ? e->lib_idx : 0;
    }
    return 0;
}
NSString *msl_dir_at(uint8_t idx) {
    if (idx > 0 && g_sib_libs && idx <= g_sib_libs.count) return g_sib_libs[idx - 1]->msl_dir;
    return g_msl_dir;
}

#include "nvn_live.inc"
void shader_live_configure(void) {
#if TARGET_OS_OSX
    live_configure();
#endif
}
int shader_live_active(void) {
#if TARGET_OS_OSX
    return g_live_shaders != nil;
#else
    return 0;
#endif
}
void shader_live_compile(NSString *key, const NVNshaderData *sd) {
#if TARGET_OS_OSX
    live_compile(key, sd);
#else
    (void)key; (void)sd;
#endif
}

// Top-level mappings and reservations all occupy address space, including whole submaps. Do not count their interior holes as room the task can allocate. Bound both ends by
// TASK_VM_INFO rather than a device model or an entitlement: a container's actual task map is what matters. Failure to read it cannot establish that an archive fits.
int arch_vm_room(uint64_t *free_bytes, uint64_t *largest) {
    task_vm_info_data_t vi; mach_msg_type_number_t count = TASK_VM_INFO_COUNT;
    if (sh_task_info(mach_task_self(), TASK_VM_INFO, (task_info_t)&vi, &count) != KERN_SUCCESS || count < TASK_VM_INFO_REV2_COUNT || vi.max_address <= vi.min_address) return 0;
    uint64_t prev = vi.min_address, hi = vi.max_address; vm_address_t a = prev; vm_size_t size;
    *free_bytes = *largest = 0;
    while ((uint64_t)a < hi) {
        natural_t depth = 0; vm_region_submap_info_data_64_t info; count = VM_REGION_SUBMAP_INFO_COUNT_64;
        kern_return_t kr = sh_vm_region(mach_task_self(), &a, &size, &depth, (vm_region_recurse_info_t)&info, &count);
        if (kr == KERN_INVALID_ADDRESS) break;
        if (kr != KERN_SUCCESS || !size || size > UINT64_MAX - (uint64_t)a) return 0;
        uint64_t start = MIN((uint64_t)a, hi), end = MIN((uint64_t)a + size, hi);
        if (start > prev) { uint64_t gap = start - prev; *free_bytes += gap; *largest = MAX(*largest, gap); }
        if (end <= prev) return 0;
        prev = end; a = end;
    }
    if (prev < hi) { uint64_t gap = hi - prev; *free_bytes += gap; *largest = MAX(*largest, gap); }
    return 1;
}

// The library may be one file beside its folder, b-<chain>.img (dm/tools/shader_lib.py, msl_image.h), read in place. Each file comes from the folder first: what a partial dmsh_build.py run rebuilt goes
// over the image, a build folder from before the image works as it did, and a host running from a folder goes on when a build packs it (the image is whole before the folder goes). So the image is
// opened at the first file the folder lacks, and tried again each time while it is not there. img: the image the entry is in
static int msl_path_in_dir(NSString *path, NSString *dir) {
    return dir && path.length > dir.length && [path hasPrefix:dir] && [path characterAtIndex:dir.length] == '/';
}
static const img_ent *msl_image_file_slot(NSString *path, romfs_img **img, int *out_slot) {
    int slot = -1;
    NSString *dir = nil;
    if (msl_path_in_dir(path, g_msl_dir)) { slot = 0; dir = g_msl_dir; }
    else if (g_sib_libs) {
        for (NSUInteger i = 0; i < g_sib_libs.count; i++) {
            MslSibLib *s = g_sib_libs[i];
            if (msl_path_in_dir(path, s->msl_dir)) { slot = s->slot_idx; dir = s->msl_dir; break; }
        }
    }
    if (slot < 0) { if (img) *img = NULL; if (out_slot) *out_slot = -1; return NULL; }   // a .metallib from elsewhere (the tests' lib_from_file)
    msl_img_slot_t *sl = &g_msl_slots[slot];
    romfs_img *m = atomic_load_explicit(&sl->img, memory_order_acquire);
    if (!m) {
        pthread_mutex_lock(&sl->lock);
        if (!(m = atomic_load_explicit(&sl->img, memory_order_acquire))) {
            m = romfs_image_open([dir stringByAppendingString:@".img"].fileSystemRepresentation);
            if (m) atomic_store_explicit(&sl->img, m, memory_order_release);
        }
        pthread_mutex_unlock(&sl->lock);
    }
    if (img) *img = m;
    if (out_slot) *out_slot = slot;
    return m ? msl_image_find(m, path.lastPathComponent.UTF8String) : NULL;
}
const img_ent *msl_image_file(NSString *path, romfs_img **img) {
    return msl_image_file_slot(path, img, NULL);
}
// Map the packed shader image (b-<chain>.img) once when the task map has room for it plus the 2 GiB runtime reserve (as arch_admit uses), so every library in the image is handed
// to Metal as a zero-copy dispatch_data subrange: one VM mapping and reclaimable clean file pages on both macOS and iOS, instead of thousands of per-library mappings (#2965) or
// copying ~1.3-1.5 GB of libraries into dirty malloc on iOS. Deferred to the first library load (after pso4_init admits pipeline archives); falls back cleanly to per-entry mapping
// when DM_MSL_LIB_COPY=1, when address space is tight (e.g. unentitled 6 GiB task map), or if mmap fails.
static int msl_image_whole_init_slot(int slot, const romfs_img *img) {
    msl_img_slot_t *sl = &g_msl_slots[slot];
    pthread_mutex_lock(&sl->lock);
    int st = atomic_load_explicit(&sl->whole_state, memory_order_relaxed);
    if (st != 0) { pthread_mutex_unlock(&sl->lock); return st; }
    st = 2;
    struct stat fst;
    if (img && !lib_copy_forced() && !fstat(img->fd, &fst) && fst.st_size > 0 && (uint64_t)fst.st_size <= SIZE_MAX) {
        uint64_t len = (uint64_t)fst.st_size, pg = (uint64_t)getpagesize();
        uint64_t map_bytes = len <= UINT64_MAX - (pg - 1) ? (len + pg - 1) / pg * pg : 0;
        uint64_t free_va = 0, largest = 0;
        const uint64_t reserve = 2ull << 30;
        int have_vm = map_bytes && arch_vm_room(&free_va, &largest);
        if (have_vm && map_bytes <= largest && reserve <= largest - map_bytes) {
            void *p = sh_mmap(NULL, (size_t)len, PROT_READ, MAP_SHARED, img->fd, 0);
            if (p != MAP_FAILED) {
                size_t mlen = (size_t)len;
                dispatch_data_t d = sh_data_create(p, mlen, dispatch_get_global_queue(QOS_CLASS_UTILITY, 0), ^{ sh_munmap(p, mlen); });
                if (d) {
                    sl->base = (const uint8_t *)p;
                    sl->len = mlen;
                    g_msl_slot_data[slot] = d;
                    st = 1;
                    MLOG("shader library image: mapped whole (%.1f MiB; largest gap %.1f MiB, reserve %.1f MiB): libraries are slices of it",
                         len / 1048576.0, largest / 1048576.0, reserve / 1048576.0);
                } else {
                    sh_munmap(p, mlen);
                    MLOG("shader library image: whole-image data wrapper failed (%.1f MiB): loading libraries one by one", len / 1048576.0);
                }
            } else {
                MLOG("shader library image: whole-image mmap failed (%.1f MiB, errno %d): loading libraries one by one", len / 1048576.0, errno);
            }
        } else {
            MLOG("shader library image: not mapped whole (%.1f MiB; %s %.1f MiB, reserve %.1f MiB): loading libraries one by one",
                 len / 1048576.0, have_vm ? "largest gap" : "address-space bounds unavailable, gap", largest / 1048576.0, reserve / 1048576.0);
        }
    }
    atomic_store_explicit(&sl->whole_state, st, memory_order_release);
    pthread_mutex_unlock(&sl->lock);
    return st;
}
void msl_image_reset(void) {
    for (int i = 0; i < MSL_MAX_LIBS; i++) {
        msl_img_slot_t *sl = &g_msl_slots[i];
        pthread_mutex_lock(&sl->lock);
        romfs_img *old = atomic_exchange_explicit(&sl->img, NULL, memory_order_acq_rel);
        atomic_store_explicit(&sl->whole_state, 0, memory_order_release);
        sl->base = NULL;
        sl->len = 0;
        g_msl_slot_data[i] = nil;
        pthread_mutex_unlock(&sl->lock);
        romfs_image_close(old);
    }
}
NSData *msl_data(NSString *path) {   // a file of the library, nil when it has none
    NSData *d = [NSData dataWithContentsOfFile:path];
    if (d) return d;
    romfs_img *m; const img_ent *x = msl_image_file(path, &m);
    if (!x) {
        NSString *live = live_artifact(path.lastPathComponent);
        return live ? [NSData dataWithContentsOfFile:live] : nil;
    }
    NSMutableData *o = [NSMutableData dataWithLength:(NSUInteger)x->b];
    return romfs_image_read(m->fd, o.mutableBytes, (size_t)x->b, (off_t)x->a) ? o : nil;
}
static NSString *exe_rel(const char *rel) {
    char buf[4096]; uint32_t n = sizeof buf;
    if (_NSGetExecutablePath(buf, &n)) return nil;
    char *dir = dirname(buf);
    return [NSString stringWithFormat:@"%@/%s", @(dir), rel];   // @(): a path is UTF-8, which %s does not read (it takes the system encoding: Mac OS Roman on an English Mac)
}
// Shader mapping table (output of tools/shader_map.py): only 'Switch control section key → stage' is used. The Mac development compiler can add translations of new stages separately.
static void shmap_read(void);
// The shader map, the library directory and its tables, read once from any thread (the prefetch, mtl_prog_prefetch, runs on the game's threads)
void shmap_read_once(void) { static dispatch_once_t once; dispatch_once(&once, ^{ shmap_read(); }); }
// That, then the prewarm (warm_start) once: the submit thread and the tools only. The flag is set before warm_start runs, so a call from inside it (pso_prebuild) returns at
// once; inside the dispatch_once that call re-entered it and libdispatch aborted (Tears of the Kingdom and Pokémon Scarlet at boot, chain d0e99bd4b2fe)
void shmap_load(void) { shmap_read_once(); static int warmed; if (!warmed) { warmed = 1; if (g_sh_hooks.warm_start) g_sh_hooks.warm_start(); } }
// c1_full.tsv / cb_extent.tsv header match: exact "# chain b-<V> inputs <digest>", or followed by a space (older tables with a clock stamp)
BOOL table_head_ok(NSString *head, NSString *want) {
    if (!head) return NO;
    NSString *h = [head hasSuffix:@"\r"] ? [head substringToIndex:head.length - 1] : head;
    return [h isEqualToString:want] || [h hasPrefix:[want stringByAppendingString:@" "]];
}
NSUInteger shmap_parse_bytes(const char *buf, size_t len, uint8_t lib_idx) {
    NSUInteger added = 0;
    const char *p = buf, *end = buf + len;
    while (p < end) {
        const char *nl = memchr(p, '\n', (size_t)(end - p));
        const char *le = nl ? nl : end;
        if (le > p && le[-1] == '\r') le--;
        size_t ll = (size_t)(le - p);
        const char *line = p;
        p = nl ? nl + 1 : end;
        if (!ll || line[0] == '#' || (ll >= 7 && !memcmp(line, "package", 7))) continue;
        const char *t0 = memchr(line, '\t', ll); if (!t0) continue;
        const char *t1 = memchr(t0 + 1, '\t', (size_t)(le - (t0 + 1))); if (!t1) continue;
        const char *st_s = t1 + 1;
        const char *t2 = memchr(st_s, '\t', (size_t)(le - st_s)); if (!t2) continue;
        size_t st_len = (size_t)(t2 - st_s);
        const char *key_s = t2 + 1;
        const char *t3 = memchr(key_s, '\t', (size_t)(le - key_s));
        size_t key_len = (size_t)((t3 ? t3 : le) - key_s);
        uint8_t sid = shmap_stage_id_bytes(st_s, st_len);
        if (!sid) {
            NSString *ks = [[NSString alloc] initWithBytes:key_s length:key_len encoding:NSUTF8StringEncoding];
            NSString *ss = [[NSString alloc] initWithBytes:st_s length:st_len encoding:NSUTF8StringEncoding];
            if (!ks || !ss || (lib_idx && shmap_stage_only(ks))) continue;
            if (!g_shmap) g_shmap = [NSMutableDictionary dictionary];
            g_shmap[ks] = ss;
            if (lib_idx) {
                if (!g_shlib) g_shlib = [NSMutableDictionary dictionary];
                g_shlib[ks] = @(lib_idx);
            }
            added++;
            continue;
        }
        if (lib_idx) {
            if (shmap_tbl_find_bytes(key_s, key_len)) continue;
            if (g_shmap.count) {
                NSString *ks = [[NSString alloc] initWithBytes:key_s length:key_len encoding:NSUTF8StringEncoding];
                if (ks && g_shmap[ks]) continue;
            }
        }
        if (!shmap_tbl_insert(key_s, key_len, sid, lib_idx)) continue;
        if (sid == 3 && t3) {
            const char *notes = t3 + 1;
            const char *t4 = memchr(notes, '\t', (size_t)(le - notes));
            size_t nlen = (size_t)((t4 ? t4 : le) - notes);
            if (nlen >= 8 && memmem(notes, nlen, "#NDSR@0x", 8)) {
                if (!g_up_keys) g_up_keys = [NSMutableSet set];
                NSString *ks = [[NSString alloc] initWithBytes:key_s length:key_len encoding:NSUTF8StringEncoding];
                if (ks) [g_up_keys addObject:ks];
            }
        }
        added++;
    }
    return added;
}
NSUInteger shmap_parse_lines(NSString *txt, uint8_t lib_idx) {
    if (!txt) return 0;
    const char *u = txt.UTF8String;
    return u ? shmap_parse_bytes(u, strlen(u), lib_idx) : 0;
}
static void shmap_load_tables(NSString *shmap_path, NSString *msl_dir, NSString *want_game, int is_sib, int *c1_valid, NSMutableSet<NSString *> *__strong *c1_set, NSDictionary<NSString *, NSString *> *__strong *cb_ext) {
    // The library's stamp (inputs.tsv, written by a full dmsh_build.py run): the game and the digest of the profile inputs it was built from. The chain version is the same for every
    // game and every state of a profile's tables, so the stamp is what ties c1_full.tsv / cb_extent.tsv to these libraries: each names the inputs of the library it was made from
    NSData *stamp_data = msl_data([NSString stringWithFormat:@"%@/inputs.tsv", msl_dir]);
    NSString *stamp = stamp_data ? [[NSString alloc] initWithData:stamp_data encoding:NSUTF8StringEncoding] : nil, *st_game = nil, *st_inputs = nil;
    for (NSString *ln in [stamp componentsSeparatedByString:@"\n"]) {
        NSArray *c = [ln componentsSeparatedByString:@"\t"];
        if (c.count == 2 && [c[0] isEqual:@"game"]) st_game = c[1]; else if (c.count == 2 && [c[0] isEqual:@"inputs"]) st_inputs = c[1];
    }
    if (!st_inputs) MLOG("[RED] %sshader library %s has no stamp (inputs.tsv): no full dmsh_build.py run made it as it is, so c1_full.tsv and cb_extent.tsv are not taken", is_sib ? "sibling " : "", msl_dir.UTF8String);
    else if (st_game && want_game && ![st_game isEqual:want_game]) MLOG("[RED] %sshader library %s was built for game %s, not %s", is_sib ? "sibling " : "", msl_dir.UTF8String, st_game.UTF8String, want_game.UTF8String);
    else MLOG("%sshader library stamp: game %s, inputs %s", is_sib ? "sibling " : "", st_game.UTF8String, st_inputs.UTF8String);
    NSString *cp = [[shmap_path stringByDeletingLastPathComponent] stringByAppendingPathComponent:@"c1_full.tsv"];   // Same directory as the mapping table (Mac: dm/games/<id>; iOS: dm/ inside the App, copied along by build_ipa.sh)
    NSString *ct = cp ? [NSString stringWithContentsOfFile:cp encoding:NSUTF8StringEncoding error:nil] : nil;
    NSString *head = ct ? [[ct componentsSeparatedByString:@"\n"] firstObject] : nil;
    NSString *want = [NSString stringWithFormat:@"# chain b-%s inputs %@", DMSH_CHAIN, st_inputs ?: @"-"];   // a library without a stamp matches no table
    if (!table_head_ok(head, want)) {
        MLOG("[RED] %sc1_full.tsv is stale or missing (its header must name this library's chain and inputs; a full dmsh_build.py run makes it); every c1 gets its own 64 KiB", is_sib ? "sibling " : "");
    } else {
        *c1_valid = 1; NSMutableSet *s = [NSMutableSet set];
        for (NSString *line in [ct componentsSeparatedByString:@"\n"]) if (line.length && ![line hasPrefix:@"#"]) [s addObject:[line stringByTrimmingCharactersInSet:NSCharacterSet.whitespaceAndNewlineCharacterSet]];
        *c1_set = s;
    }
    {   // cb_extent.tsv (tools/cb_extent.py), beside c1_full.tsv: without it a uniform block updated in part inside a pass is copied whole, up to 64 KB (ubp_get)
        NSString *xp = [[shmap_path stringByDeletingLastPathComponent] stringByAppendingPathComponent:@"cb_extent.tsv"];
        NSString *xt = [NSString stringWithContentsOfFile:xp encoding:NSUTF8StringEncoding error:nil];
        NSString *xh = xt ? [[xt componentsSeparatedByString:@"\n"] firstObject] : nil;
        if (!table_head_ok(xh, want)) MLOG("%scb_extent.tsv is stale or missing: uniform reads are taken to reach the whole binding", is_sib ? "sibling " : "");
        else { NSMutableDictionary *d = [NSMutableDictionary dictionary];
            for (NSString *line in [xt componentsSeparatedByString:@"\n"]) { if (!line.length || [line hasPrefix:@"#"]) continue;
                NSRange t = [line rangeOfString:@"\t"]; if (t.location != NSNotFound) d[[line substringToIndex:t.location]] = [line substringFromIndex:t.location + 1]; }
            *cb_ext = d; MLOG("%suniform read extents: %lu shaders (cb_extent.tsv)", is_sib ? "sibling " : "", (unsigned long)d.count); }
    }
}
void msl_sib_tables_load(MslSibLib *s) {
    if (!s || atomic_load_explicit(&s->tables_loaded, memory_order_acquire)) return;
    pthread_mutex_lock(&s->tables_lock);
    if (!atomic_load_explicit(&s->tables_loaded, memory_order_relaxed)) {
        NSString *want_game = nil;
        if (dm_game_program_count() > 1) {
            const dm_game_t *pg = dm_game_by_program(s->program);
            if (pg) want_game = @(pg->id);
        }
        shmap_load_tables(s->shmap_path, s->msl_dir, want_game, 1, &s->c1_full_valid, &s->c1_full, &s->cb_ext);
        atomic_store_explicit(&s->tables_loaded, 1, memory_order_release);
    }
    pthread_mutex_unlock(&s->tables_lock);
}
void shmap_add_sibling_cb(int idx, const char *row, void *ctx) {
    (void)ctx;
    if (idx == (int)(DM_GAME_PROGRAM_ID & 0xfff)) return;
    if (g_sib_libs && g_sib_libs.count >= MSL_MAX_SIBS) return;
    char shbuf[2048], mslbuf[2048];
    if (!dm_programs_row_get(row, "DM_NVN_SHMAP", shbuf, sizeof shbuf) || !dm_programs_row_get(row, "DM_MSL_DIR", mslbuf, sizeof mslbuf)) return;
    NSString *shpath = @(shbuf);
    NSString *mdir = [NSString stringWithFormat:@"%@/b-%s", @(mslbuf), DMSH_CHAIN];   // @(): the path is UTF-8, which %s would not read as such (an app named in Korean found no sibling library)
    if ([mdir isEqualToString:g_msl_dir]) return;
    for (MslSibLib *e in g_sib_libs) if ([e->msl_dir isEqualToString:mdir]) return;
    NSFileManager *fm = NSFileManager.defaultManager;
    if (![fm fileExistsAtPath:mdir] && ![fm fileExistsAtPath:[mdir stringByAppendingString:@".img"]]) {
        MLOG("sibling shader library (program %d): none at %s (a folder or a .img file); a shader only that program's library has will be missing", idx, mdir.UTF8String);
        return;
    }
    NSData *raw = [NSData dataWithContentsOfFile:shpath];
    if (!raw || !raw.length) return;
    if (!g_sib_libs) g_sib_libs = [NSMutableArray array];
    uint8_t slot = (uint8_t)(g_sib_libs.count + 1);
    MslSibLib *sib = [MslSibLib new];
    sib->program = idx;
    sib->slot_idx = slot;
    sib->shmap_path = shpath;
    sib->msl_dir = mdir;
    NSUInteger added = shmap_parse_bytes(raw.bytes, raw.length, slot);
    if (!added) return;
    [g_sib_libs addObject:sib];
    MLOG("sibling shader library (program %d): +%lu entries (%s), metallib directory %s", idx, (unsigned long)added, shpath.UTF8String, mdir.UTF8String);
}
static void shmap_read(void) {
    if (g_shmap) return;
    const char *e = getenv("DM_NVN_SHMAP");
    NSString *path = e ? @(e) : exe_rel([NSString stringWithFormat:@"../games/%s/shader_map.tsv", DM_GAME_ID].UTF8String);   // default: the current game profile folder (Mac: dm/games/<id>; on iOS main.m sets DM_NVN_SHMAP)
    NSData *raw = [NSData dataWithContentsOfFile:path];
    if (!raw) MDIE("cannot read the shader map %s (DM_NVN_SHMAP can name another)", path.UTF8String);
    g_shmap_tbl_owner = [NSMutableDictionary dictionary];
    g_shmap = g_shmap_tbl_owner;
    shmap_parse_bytes(raw.bytes, raw.length, 0);
    g_shmap_path = path;
    const char *m = getenv("DM_MSL_DIR");
    // Library directory = <DM_MSL_DIR or default cache>/b-<translation chain version>: the version comes from dm/gfx/nvn/dmsh_chain.h (tools/dmsh_chain.py), one for every game; a host built from an old source tree only accepts libraries of the old version
    g_msl_dir = [NSString stringWithFormat:@"%@/b-%s", m ? @(m) : [NSString stringWithFormat:@"%@%s/build/cache/metal_shader_cache", @(getenv("DM_ROOT") ?: getenv("HOME") ?: ""), getenv("DM_ROOT") ? "" : "/dm-work"], DMSH_CHAIN];
    if (![NSFileManager.defaultManager fileExistsAtPath:g_msl_dir]) {
        NSString *image = [g_msl_dir stringByAppendingString:@".img"];
        if ([NSFileManager.defaultManager fileExistsAtPath:image]) MLOG("shader libraries: one file, %s", image.UTF8String);
        else MLOG("[RED] shader library %s (a folder or a .img file) does not exist: translation chain version %s of this source tree has not been built yet (dm/gfx/tools/dmsh_build.py)", g_msl_dir.UTF8String, DMSH_CHAIN);
    }
    shmap_load_tables(path, g_msl_dir, @(DM_GAME_ID), 0, &g_c1_full_valid, &g_c1_full, &g_cb_ext);
    // Multi-program applications (DM_PROGRAMS): a program that mounts another program's RomFS by index (e.g. ROMANCE OF THE THREE KINGDOMS 8 REMAKE program 1 mounting program 0)
    // loads shaders from that sibling's RomFS. Merge any sibling NVN shader maps without overriding this program's own keys; sibling .img and c1/cb tables open lazily on first load.
    dm_programs_each(shmap_add_sibling_cb, NULL);
    unsigned long n_entries = (unsigned long)(g_shmap == g_shmap_tbl_owner ? g_shmap_tbl_n + g_shmap.count : g_shmap.count);
    MLOG("shader route B (translated Switch originals): shader map %lu entries (%s), metallib directory %s", n_entries, path.UTF8String, g_msl_dir.UTF8String);
}

// ---------- NvShader / NvBfFn / NvProg ----------
@implementation NvShader
- (instancetype)init {
    if ((self = [super init])) {
        rf.b = calloc(NVN_REFL_MAXB, sizeof(nvn_rbind));
        if (rf.b) rf.b_cap = NVN_REFL_MAXB;
        rf.bf = calloc(1, sizeof *rf.bf);
        if (rf.bf) {
            rf.bf_owned = 1;
            memset(rf.bf->uv_attr, -1, sizeof rf.bf->uv_attr);
            memset(rf.bf->uv_aff_attr, -1, sizeof rf.bf->uv_aff_attr);
        }
        rf.gptr = calloc(DMSH_GPTR_MAX, sizeof *rf.gptr);
        if (rf.gptr) rf.gptr_cap = DMSH_GPTR_MAX;
    }
    return self;
}
- (instancetype)initCompact {
    return [super init];
}
- (void)dealloc {
    nvn_refl_free(&rf);
    free(ab_rw);
    free(ab_hu_snap);
    free(lists_buf);
    free(cb_ext);
    free(geo_slot);
}
@end
@implementation NvBfFn @end
@implementation NvProg @end

NSMutableDictionary<NSString *, NvShader *> *g_shcache;

// ---------- c1 constant buffer bank allocator ----------
// A bank with room for `room` more bytes past the current offset (a new zeroed one when the last has none); under g_c1_lock. NULL when it cannot be allocated
static id<MTLBuffer> c1_bank(size_t room) {
    if (!g_c1_banks) g_c1_banks = [NSMutableArray array];
    if (!g_c1_banks.count || g_c1_bank_off + room > C1_BANK_SIZE) {
        id<MTLBuffer> b = [g_dev newBufferWithLength:C1_BANK_SIZE options:MTLResourceStorageModeShared];
        if (!b) return nil;
        res_add(b);
        memset(b.contents, 0, C1_BANK_SIZE);
        [g_c1_banks addObject:b];
        g_c1_bank_off = 0;
        g_c1_alloc_bytes += C1_BANK_SIZE;
    }
    return g_c1_banks.lastObject;
}

typedef struct {
    uint64_t hash;
    __unsafe_unretained id<MTLBuffer> buf;   // owned by g_c1_banks for the life of the process
    uint64_t gpu;
    size_t off;
    uint16_t len;
    uint8_t dedicated;
} c1_dedup_ent;
static c1_dedup_ent *g_c1_dedup;
static size_t g_c1_dedup_cap, g_c1_dedup_n;

static uint64_t c1_bytes_hash(const uint8_t *p, size_t len, int dedicated) {
    uint64_t h = 14695981039346656037ull ^ (uint64_t)(dedicated ? 1u : 0u);
    for (size_t i = 0; i < len; i++) { h ^= p[i]; h *= 1099511628211ull; }
    return h ? h : 1;
}
static const c1_dedup_ent *c1_dedup_find_locked(uint64_t h, const uint8_t *data, size_t len, int dedicated) {
    if (!g_c1_dedup || !g_c1_dedup_cap) return NULL;
    size_t j = (size_t)(h & (g_c1_dedup_cap - 1));
    while (g_c1_dedup[j].hash) {
        const c1_dedup_ent *e = &g_c1_dedup[j];
        if (e->hash == h && e->len == len && e->dedicated == (uint8_t)dedicated &&
            !memcmp((const uint8_t *)e->buf.contents + e->off, data, len))
            return e;
        j = (j + 1) & (g_c1_dedup_cap - 1);
    }
    return NULL;
}
static void c1_dedup_put_locked(uint64_t h, id<MTLBuffer> buf, uint64_t gpu, size_t off, size_t len, int dedicated) {
    if (!g_c1_dedup || (g_c1_dedup_n + 1) * 2 >= g_c1_dedup_cap) {
        size_t nc = g_c1_dedup_cap ? g_c1_dedup_cap * 2 : 1024;
        c1_dedup_ent *nt = calloc(nc, sizeof *nt);
        if (!nt) return;
        if (g_c1_dedup) for (size_t i = 0; i < g_c1_dedup_cap; i++) {
            c1_dedup_ent e = g_c1_dedup[i];
            if (!e.hash) continue;
            size_t j = (size_t)(e.hash & (nc - 1));
            while (nt[j].hash) j = (j + 1) & (nc - 1);
            nt[j] = e;
        }
        free(g_c1_dedup); g_c1_dedup = nt; g_c1_dedup_cap = nc;
    }
    if (!g_c1_dedup || !g_c1_dedup_cap) return;
    size_t j = (size_t)(h & (g_c1_dedup_cap - 1));
    while (g_c1_dedup[j].hash) j = (j + 1) & (g_c1_dedup_cap - 1);
    g_c1_dedup[j] = (c1_dedup_ent){.hash = h, .buf = buf, .gpu = gpu, .off = off, .len = (uint16_t)len, .dedicated = (uint8_t)dedicated};
    g_c1_dedup_n++;
}

void c1_store(NvShader *o) {
    os_unfair_lock_lock(&g_c1_lock);   // Lazily materialized on first draw/dispatch bind (encode_args_slow) so compile-only prewarm does not permanently consume c1 banks
    if (o->c1buf || o->c1_zero) { os_unfair_lock_unlock(&g_c1_lock); return; }
    size_t len = o->rf.c1_len;
    if (!o->rf.c1 || !len) {
        o->c1_zero = 1;
        free(o->rf.c1); o->rf.c1 = NULL;
        os_unfair_lock_unlock(&g_c1_lock);
        return;
    }
    if (len <= C1_DECL_SIZE) {
        const uint8_t *p = o->rf.c1;
        int all_zero = 1;
        for (size_t i = 0; i < len; i++) if (p[i]) { all_zero = 0; break; }
        if (all_zero) {
            o->c1_zero = 1;
            free(o->rf.c1); o->rf.c1 = NULL;
            os_unfair_lock_unlock(&g_c1_lock);
            return;
        }
    }
    NSString *guardKey = [NSString stringWithUTF8String:o->key];
    if ([guardKey hasSuffix:@"_b"]) guardKey = [guardKey substringToIndex:guardKey.length - 2];
    // A dedicated c1 is 64 KiB of its own, zero past its data: a slice of a bank (zeroed when made), not an MTLBuffer of its own. Without c1_full.tsv (a partial library) every
    // shader gets one, and one buffer each put about 10,000 allocations into the queue's residency set on Hyrule Warriors: Age of Imprisonment's way to its first field; every
    // commit then spent its time in the kernel (the Metal 4 submission queue busy about 75% of the time, almost all system time), command allocators stayed in flight while the
    // GPU sat idle, and the game ran at about 10 fps. Slices of 4 MiB banks are 64 to a buffer
    MslSibLib *sib = o->msl_lib > 0 && g_sib_libs && o->msl_lib <= g_sib_libs.count ? g_sib_libs[o->msl_lib - 1] : nil;
    int c1_valid = sib ? sib->c1_full_valid : g_c1_full_valid;
    NSMutableSet<NSString *> *c1_set = sib ? sib->c1_full : g_c1_full;
    int dedicated = o->geo_vertices || !c1_valid || [c1_set containsObject:guardKey];   // Geometry topology variants have independent control flow; only the base shader is in the guard table.
    uint64_t h = c1_bytes_hash(o->rf.c1, len, dedicated);
    const c1_dedup_ent *prev = c1_dedup_find_locked(h, o->rf.c1, len, dedicated);
    if (prev) {
        o->c1buf = prev->buf;
        o->c1_gpu = prev->gpu;
        o->c1off = prev->off;
        free(o->rf.c1); o->rf.c1 = NULL;
        os_unfair_lock_unlock(&g_c1_lock);
        return;
    }
    size_t need = (len + 255u) & ~((size_t)255u);
    id<MTLBuffer> b = c1_bank(dedicated ? C1_DECL_SIZE : need + 256u + C1_DECL_SIZE);
    if (!b) { os_unfair_lock_unlock(&g_c1_lock); MDIE("c1 buffer block allocation failed"); }
    size_t off = g_c1_bank_off;
    memcpy((uint8_t *)b.contents + off, o->rf.c1, len);
    g_c1_bank_off += dedicated ? C1_DECL_SIZE : need + 256u;
    g_c1_data_bytes += len;
    g_c1_count++;
    o->c1buf = b;
    o->c1_gpu = b.gpuAddress;
    o->c1off = off;
    c1_dedup_put_locked(h, b, o->c1_gpu, off, len, dedicated);
    free(o->rf.c1); o->rf.c1 = NULL;
    os_unfair_lock_unlock(&g_c1_lock);
}

// ---------- Library content tagging & file/image loading ----------
// A library's name for the pipeline archive's index (arch_key): a digest of its bytes (SHA-256, first 16 bytes in hex), the same at every start and in every container. Not the file
// it came from: Metal hands out one MTLFunction per function content, device-wide, so two shader keys whose libraries are the same bytes (Unity's sprite shaders: Cuphead's
// c58ee1901c9eaaff, 229e46ed4370120b, bf6707736e88cca0 and 8e36438c7208b3c6 are one 23,038-byte library) share one function object, and fn4_note keeps the descriptor of whichever
// of them was noted last. Which one that is depends on the order the prewarm's workers and the draws load them, so a key by file name changed from one start to the next and the
// index missed bases the archive held: Cuphead compiled 8 or 9 of its 28 prewarm bases again at every start. By content, any of them gives the same key, and the pipeline is the same:
// one compile serves them all. A library with no name (one made from source: the diagnostic overrides, embedded kernels) has no key and is looked up in the files without an index
char g_lib_tag, g_lib_sha256, g_lib_file;
id<MTLLibrary> lib_tag(id<MTLLibrary> lib, NSString *name) { if (lib && name) objc_setAssociatedObject(lib, &g_lib_tag, name, OBJC_ASSOCIATION_COPY_NONATOMIC); return lib; }
NSString *lib_digest(const void *p, size_t n) {
    uint8_t h[CC_SHA256_DIGEST_LENGTH]; CC_SHA256(p, (CC_LONG)n, h);
    char hex[33]; for (int i = 0; i < 16; i++) snprintf(hex + 2 * i, 3, "%02x", h[i]);
    return @(hex);
}
id<MTLLibrary> lib_tag_host(id<MTLLibrary> lib, const char *name) {
    if (!lib || !name || objc_getAssociatedObject(lib, &g_lib_tag)) return lib;
    size_t n = 0; const void *p = host_msl_bytes(name, &n);
    return lib_tag(lib, p && n ? [NSString stringWithFormat:@"host_msl:%s:%@", name, lib_digest(p, n)]
                               : [NSString stringWithFormat:@"host_msl:%s", name]);
}
id<MTLLibrary> lib_tag_bytes(id<MTLLibrary> lib, const void *p, size_t n) {
    if (!lib) return nil;
    uint8_t h[CC_SHA256_DIGEST_LENGTH]; CC_SHA256(p, (CC_LONG)n, h);
    char low[33], up[65];
    for (int i = 0; i < 16; i++) snprintf(low + 2 * i, 3, "%02x", h[i]);
    for (int i = 0; i < 32; i++) snprintf(up + 2 * i, 3, "%02X", h[i]);
    objc_setAssociatedObject(lib, &g_lib_tag, @(low), OBJC_ASSOCIATION_COPY_NONATOMIC);
    objc_setAssociatedObject(lib, &g_lib_sha256, @(up), OBJC_ASSOCIATION_COPY_NONATOMIC);
    return lib;
}
// Remember the file name for prewarm export (g_lib_file) and set MTLLibrary.label to its stem (e.g. bc32c2324a8a7660_b, <vs>_<gs>_m3, rt_library_b), so Metal GPU captures
// (gpudebug, Xcode's Metal debugger) identify which guest shader each library is instead of "MTLLibrary N". Pipeline descriptor labels stay untouched (PSO_WHOLE / PSO_FACE are
// markers). The GL and Vulkan layers already name each Metal function after its guest shader key (gl_<key>, vk_<key>) and do not need library labels
id<MTLLibrary> lib_mark_file(id<MTLLibrary> lib, NSString *path) {
    NSString *f = path.lastPathComponent;
    if (!lib || !f.length) return lib;
    objc_setAssociatedObject(lib, &g_lib_file, f, OBJC_ASSOCIATION_COPY_NONATOMIC);
    if ([lib respondsToSelector:@selector(setLabel:)])
        lib.label = [f hasSuffix:@".metallib"] && f.length > 9 ? [f substringToIndex:f.length - 9] : f;
    return lib;
}
// Metal retains a library's input data while its functions live. Borrowing one file mapping per library kept tens of thousands of separate VM regions in #2965's restricted iOS task
// map. For packed shader images (b-<chain>.img), msl_image_whole_init maps the image once when the task map fits it plus a 2 GiB reserve and hands Metal dispatch_data subranges:
// one VM mapping and clean reclaimable file pages on both macOS and iOS. Loose files (--shader-files, partial rebuilds) and images that do not fit whole follow lib_borrow: on iOS,
// give Metal owned bytes and unmap immediately; on macOS, borrow the per-file mapping and unmap in the destructor. DM_MSL_LIB_COPY=1 forces owned copies everywhere (no whole-image
// mapping or borrowing); =0 borrows loose files on iOS too.
// The descriptor is closed promptly too: newLibraryWithURL keeps one open per library and exceeded iOS's soft limit of 256. The digest still names the original library bytes.
// 0 = default, 1 = DM_MSL_LIB_COPY=1 (forced copy), 2 = DM_MSL_LIB_COPY=0 (borrow loose files on iOS too)
_Atomic int g_lib_copy_mode = -1;
int lib_copy_mode(void) {
    int m = atomic_load_explicit(&g_lib_copy_mode, memory_order_relaxed);
    if (m < 0) {
        const char *e = getenv("DM_MSL_LIB_COPY");
        m = e && *e ? (!strcmp(e, "0") ? 2 : 1) : 0;
        atomic_store_explicit(&g_lib_copy_mode, m, memory_order_relaxed);
    }
    return m;
}
int lib_copy_forced(void) { return lib_copy_mode() == 1; }
int lib_borrow(void) { int m = lib_copy_mode(); return m == 2 || (m == 0 && TARGET_OS_OSX); }
static id<MTLLibrary> lib_from_slice(dispatch_data_t whole, const void *bytes, size_t off, size_t sz, NSError **err) {
    dispatch_data_t d = sh_data_subrange(whole, off, sz);
    if (!d) {
        atomic_fetch_add_explicit(&g_lib_data_fails, 1, memory_order_relaxed);
        atomic_fetch_add_explicit(&g_lib_data_fail_bytes, (uint64_t)sz, memory_order_relaxed);
        if (err) *err = [NSError errorWithDomain:NSPOSIXErrorDomain code:ENOMEM userInfo:nil];
        return nil;
    }
    id<MTLLibrary> lib = lib_tag_bytes([g_dev newLibraryWithData:d error:err], bytes, sz);
    if (lib) {
        atomic_fetch_add_explicit(&g_lib_data_n, 1, memory_order_relaxed);
        atomic_fetch_add_explicit(&g_lib_data_bytes, (uint64_t)sz, memory_order_relaxed);
    }
    return lib;
}
static id<MTLLibrary> lib_from_map(msl_map f, NSError **err) {
    size_t sz = f.size;
    uint8_t h[CC_SHA256_DIGEST_LENGTH]; CC_SHA256(f.data, (CC_LONG)sz, h);
    dispatch_data_t d;
    if (lib_borrow()) {
        void *base = f.base; size_t base_len = f.base_len;
        d = sh_data_create(f.data, sz, dispatch_get_global_queue(QOS_CLASS_UTILITY, 0), ^{ sh_munmap(base, base_len); });
        if (!d) sh_munmap(base, base_len);
    } else {
        d = sh_data_create(f.data, sz, NULL, DISPATCH_DATA_DESTRUCTOR_DEFAULT);
        sh_munmap(f.base, f.base_len);
    }
    if (!d) {
        atomic_fetch_add_explicit(&g_lib_data_fails, 1, memory_order_relaxed);
        atomic_fetch_add_explicit(&g_lib_data_fail_bytes, (uint64_t)sz, memory_order_relaxed);
        if (err) *err = [NSError errorWithDomain:NSPOSIXErrorDomain code:ENOMEM userInfo:nil];
        return nil;
    }
    id<MTLLibrary> lib = [g_dev newLibraryWithData:d error:err];
    if (lib) {
        char low[33], up[65];
        for (int i = 0; i < 16; i++) snprintf(low + 2 * i, 3, "%02x", h[i]);
        for (int i = 0; i < 32; i++) snprintf(up + 2 * i, 3, "%02X", h[i]);
        objc_setAssociatedObject(lib, &g_lib_tag, @(low), OBJC_ASSOCIATION_COPY_NONATOMIC);
        objc_setAssociatedObject(lib, &g_lib_sha256, @(up), OBJC_ASSOCIATION_COPY_NONATOMIC);
        atomic_fetch_add_explicit(&g_lib_data_n, 1, memory_order_relaxed);
        atomic_fetch_add_explicit(&g_lib_data_bytes, (uint64_t)sz, memory_order_relaxed);
    }
    return lib;
}
id<MTLLibrary> lib_from_file(NSString *path, NSError **err) {
    int fd = open(path.fileSystemRepresentation, O_RDONLY); struct stat st;
    if (fd < 0) {   // not in the folder: the library's image, whose one descriptor is shared
        int open_errno = errno, slot = -1; romfs_img *img; const img_ent *x = msl_image_file_slot(path, &img, &slot); msl_map f;
        if (x && slot >= 0) {
            msl_img_slot_t *sl = &g_msl_slots[slot];
            int ws = atomic_load_explicit(&sl->whole_state, memory_order_acquire);
            if (ws == 0) ws = msl_image_whole_init_slot(slot, img);
            if (ws == 1 && x->b && x->a <= sl->len && x->b <= sl->len - x->a)
                return lib_mark_file(lib_from_slice(g_msl_slot_data[slot], sl->base + x->a, (size_t)x->a, (size_t)x->b, err), path);
            if (sh_image_map(img, x, &f)) return lib_mark_file(lib_from_map(f, err), path);
        }
        NSString *live = !x ? live_artifact(path.lastPathComponent) : nil;
        if (live) {
            fd = open(live.fileSystemRepresentation, O_RDONLY);
            if (fd < 0) {
                NSString *sourcePath = [[live stringByDeletingPathExtension] stringByAppendingString:@".runtime.metal"];
                NSString *source = [NSString stringWithContentsOfFile:sourcePath encoding:NSUTF8StringEncoding error:nil];
                if (source) {
                    MTLCompileOptions *options = [MTLCompileOptions new];
                    options.languageVersion = MTLLanguageVersion4_0;
                    options.preserveInvariance = YES;
                    options.mathMode = MTLMathModeRelaxed;
                    id<MTLLibrary> lib = sh_compile_source(source, options, err);
                    return lib_mark_file(lib_tag(lib, lib_digest(source.UTF8String, [source lengthOfBytesUsingEncoding:NSUTF8StringEncoding])), path);
                }
            }
        }
        else if (!x) errno = open_errno;
    }
    if (fd < 0 || fstat(fd, &st) || st.st_size <= 0) { if (fd >= 0) close(fd); if (err) *err = [NSError errorWithDomain:NSPOSIXErrorDomain code:errno userInfo:@{NSLocalizedDescriptionKey: [NSString stringWithFormat:@"cannot open %@", path]}]; return nil; }
    size_t len = (size_t)st.st_size; void *m = sh_mmap(NULL, len, PROT_READ, MAP_PRIVATE, fd, 0); int map_errno = errno; close(fd);
    if (m == MAP_FAILED) { if (err) *err = [NSError errorWithDomain:NSPOSIXErrorDomain code:map_errno userInfo:@{NSLocalizedDescriptionKey: [NSString stringWithFormat:@"mmap failed %@", path]}]; return nil; }
    return lib_mark_file(lib_from_map((msl_map){.data = m, .size = len, .base = m, .base_len = len}, err), path);
}

// ---------- Depth mode & function constants & Metal 4 descriptors ----------
// NVN depth mode (nvnDeviceSetDepthMode): every vertex library has two entry points (dmsh_entry.py vs_depth): main0 rewrites z for the GL convention (near = -w, NVN's default),
// main0_z leaves z as is (near = 0, which Link's Awakening, 13 Sentinels and Engage set). Loading picks by the mode the game set, so no game needs a setting for it.
// Cache vertex, domain and mesh entries by depth convention. Geometry stages also own a depth-dependent raster reader.
_Atomic int g_depth_zero, g_vs_loaded;
_Atomic uint32_t g_depth_dev_gen = 1;
int program_depth_zero(const prog_t *p) {
    return p->depth == PROG_DEPTH_UNSET ? atomic_load(&g_depth_zero) : p->depth == PROG_DEPTH_ZERO;
}
NSString *shcache_key(NSString *pc, int stage, int zero) {
    return zero && stage_uses_depth(stage) ? [pc stringByAppendingString:@"#z"] : pc;
}
void mtl_device_reset_depth(void) {
    atomic_fetch_add(&g_depth_dev_gen, 1);
    atomic_store(&g_vs_loaded, 0);
    if (atomic_exchange(&g_depth_zero, 0) != 0)
        MLOG("depth mode: near=-w (GL), vertex shaders use the main0 entry");
}
void mtl_set_depth_zero(int on) {
    if (atomic_exchange(&g_depth_zero, on) == on) return;
    MLOG("depth mode: %s", on ? "near=0, vertex shaders use the main0_z entry" : "near=-w (GL), vertex shaders use the main0 entry");
    int n = atomic_load(&g_vs_loaded);
    if (n) MLOG("[RED] depth mode changed after %d vertex shaders were loaded: they keep the old convention", n);
}

// The Metal 4 function descriptor of each function pipelines are built from (pso_build): MTL4Compiler takes a library, an entry name and the constant values a function was
// specialized with, not an MTLFunction, so every function made from a library is noted here as it is made. A function with no note (the diagnostic fragment override
// DM_NVN_HILITE) keeps the MTLDevice path
// Function constant entries recorded by value in g_fc_map (MTLFunctionConstantValues implements value equality/hashing, so lookups survive
// Metal copying descriptors and constantValues onto MTL4PipelineDescriptor) for canonical DMPSOIX3 archive keys (arch_key3) and descriptor
// export (DM_PSO_PREBUILD=export) without private APIs or NSObject.description.
char g_fc_key;
static os_unfair_lock g_fc_lock = OS_UNFAIR_LOCK_INIT;
static NSMutableDictionary<MTLFunctionConstantValues *, NSDictionary *> *g_fc_map;
static MTLFunctionConstantValues *fc_empty_cv(void) {
    static MTLFunctionConstantValues *empty; static dispatch_once_t once;
    dispatch_once(&once, ^{ empty = [MTLFunctionConstantValues new]; });
    return empty;
}
static void fc_record(MTLFunctionConstantValues *cv, NSDictionary *m) {
    if (!cv) return;
    if (!m && ![cv isEqual:fc_empty_cv()]) return;
    os_unfair_lock_lock(&g_fc_lock);
    if (!g_fc_map) g_fc_map = [NSMutableDictionary dictionary];
    if (!g_fc_map[cv]) g_fc_map[cv] = m.count ? [m copy] : @{};
    os_unfair_lock_unlock(&g_fc_lock);
}
NSDictionary<NSNumber *, NSArray *> *fc_lookup(MTLFunctionConstantValues *cv) {
    if (!cv) return @{};
    os_unfair_lock_lock(&g_fc_lock);
    NSDictionary *m = g_fc_map[cv];
    os_unfair_lock_unlock(&g_fc_lock);
    return m;
}
void fc_set_bool(MTLFunctionConstantValues *cv, NSUInteger idx, BOOL v) {
    [cv setConstantValue:&v type:MTLDataTypeBool atIndex:idx];
    NSMutableDictionary<NSNumber *, NSArray *> *m = objc_getAssociatedObject(cv, &g_fc_key);
    if (!m) { m = [NSMutableDictionary dictionary]; objc_setAssociatedObject(cv, &g_fc_key, m, OBJC_ASSOCIATION_RETAIN_NONATOMIC); }
    m[@(idx)] = @[@"ConstantBool", v ? @YES : @NO];
}
void fc_set_int(MTLFunctionConstantValues *cv, NSUInteger idx, int v) {
    [cv setConstantValue:&v type:MTLDataTypeInt atIndex:idx];
    NSMutableDictionary<NSNumber *, NSArray *> *m = objc_getAssociatedObject(cv, &g_fc_key);
    if (!m) { m = [NSMutableDictionary dictionary]; objc_setAssociatedObject(cv, &g_fc_key, m, OBJC_ASSOCIATION_RETAIN_NONATOMIC); }
    m[@(idx)] = @[@"ConstantInt", @(v)];
}
void fc_set_uint(MTLFunctionConstantValues *cv, NSUInteger idx, uint32_t v) {
    [cv setConstantValue:&v type:MTLDataTypeUInt atIndex:idx];
    NSMutableDictionary<NSNumber *, NSArray *> *m = objc_getAssociatedObject(cv, &g_fc_key);
    if (!m) { m = [NSMutableDictionary dictionary]; objc_setAssociatedObject(cv, &g_fc_key, m, OBJC_ASSOCIATION_RETAIN_NONATOMIC); }
    m[@(idx)] = @[@"ConstantUInt", @(v)];
}
MTL4SpecializedFunctionDescriptor *fn4_spec_desc(MTL4LibraryFunctionDescriptor *ld, MTLFunctionConstantValues *cv) {
    MTL4SpecializedFunctionDescriptor *sd = [MTL4SpecializedFunctionDescriptor new];
    sd.functionDescriptor = ld; sd.constantValues = cv;
    NSDictionary *m = cv ? objc_getAssociatedObject(cv, &g_fc_key) : nil;
    fc_record(cv, m);
    return sd;
}
static os_unfair_lock g_fn4_lock = OS_UNFAIR_LOCK_INIT;
static char g_fn4_tag;   // associated on id<MTLFunction> → MTL4FunctionDescriptor (released with the function so compile-only prewarm retains no libraries)
id<MTLFunction> fn4_note(id<MTLFunction> f, id<MTLLibrary> lib, NSString *name, MTLFunctionConstantValues *cv) {
    if (!f || !lib || !name) return f;
    // Never publish an unspecialized descriptor for a function that declares function constants: Metal shares one MTLFunction object device-wide per function content,
    // so publishing cv=nil would race concurrent Metal 4 pipeline builds (validateWithDevice abort: "cannot be used to build a pipeline state").
    if (!cv && f.functionConstantsDictionary.count) return f;
    MTL4LibraryFunctionDescriptor *ld = [MTL4LibraryFunctionDescriptor new]; ld.library = lib; ld.name = name;
    MTL4FunctionDescriptor *d = cv ? (MTL4FunctionDescriptor *)fn4_spec_desc(ld, cv) : ld;
    os_unfair_lock_lock(&g_fn4_lock);
    if (!cv && [objc_getAssociatedObject(f, &g_fn4_tag) isKindOfClass:MTL4SpecializedFunctionDescriptor.class]) { os_unfair_lock_unlock(&g_fn4_lock); return f; }
    objc_setAssociatedObject(f, &g_fn4_tag, d, OBJC_ASSOCIATION_RETAIN_NONATOMIC);
    os_unfair_lock_unlock(&g_fn4_lock);
    return f;
}
MTL4FunctionDescriptor *fn4_of(id<MTLFunction> f) {
    if (!f) return nil;
    os_unfair_lock_lock(&g_fn4_lock); MTL4FunctionDescriptor *d = objc_getAssociatedObject(f, &g_fn4_tag); os_unfair_lock_unlock(&g_fn4_lock);
    return d;
}
// A function that declares function constants, specialized with cv (an empty set keeps every default). On the Metal 4 path the pipeline's descriptor specializes it (fn4_note
// records cv, and MTL4Compiler compiles it with the pipeline), so the MTLFunction stays unspecialized: its reflection and argument encoders are the same. MTLLibrary's
// newFunctionWithName:constantValues: compiles through the MTLDevice, synchronously, on the thread that loads the shader: when Animal Crossing loaded such a shader during play,
// the Metal performance HUD on the iPhone counted it ("Compiled 2 shaders. Total compilation time is 102.70ms. Consider adopting MTL4Compiler"). A pipeline the MTLDevice
// builds after all (pso_build's fallback) takes the function fn_dev specializes from the descriptor
static os_unfair_lock g_fn_dev_lock = OS_UNFAIR_LOCK_INIT;
@interface FnDev : NSObject { @public id<MTLFunction> fn; } @end
@implementation FnDev @end
static char g_fn_dev_tag;   // associated on a function fn_spec left unspecialized → its stable specialization record (fn filled by fn_dev)
id<MTLFunction> fn_lib_spec(id<MTLLibrary> lib, NSString *name, MTLFunctionConstantValues *cv, NSError **e) {
    if (!lib || !name || !cv) return nil;
    return fn4_note(sh_dev_fn(lib, name, cv, e), lib, name, cv);
}
id<MTLFunction> fn_spec(id<MTLLibrary> lib, NSString *name, MTLFunctionConstantValues *cv, NSError **e) {
    if (!lib || !name) return nil;
    if (!sh_has_pso4_compiler()) return fn_lib_spec(lib, name, cv, e);
    id<MTLFunction> f = [lib newFunctionWithName:name];
    if (!f) { if (e) *e = [NSError errorWithDomain:@"dm" code:1 userInfo:@{NSLocalizedDescriptionKey: [NSString stringWithFormat:@"no function %@ in the library", name]}]; return nil; }
    if (!f.functionConstantsDictionary.count) return fn4_note(f, lib, name, nil);
    os_unfair_lock_lock(&g_fn_dev_lock);
    if (!objc_getAssociatedObject(f, &g_fn_dev_tag)) objc_setAssociatedObject(f, &g_fn_dev_tag, [FnDev new], OBJC_ASSOCIATION_RETAIN_NONATOMIC);
    os_unfair_lock_unlock(&g_fn_dev_lock);
    return fn4_note(f, lib, name, cv);
}
// Metal compiler workarounds (dm/gfx/tools/dmsh_metalwa.py): KK_WORKAROUND_3 rewrites spvSubgroupBallot behind the bool function constant dm_mwa3_fc (DMSH_MWA_FC, default false).
// Apple's macOS 15.4 to 26 GPU compiler can speculate simd_ballot out of divergent branches (FB20113490, fixed in macOS 27), but enabling KK3's simd_or lowering by default on
// macOS 26.7.3 / M2 Max caused geometry and light corruption in Ocarina of Time (issue #3405) while no shipped game has an established KK3 failure yet. Keep it off by default
// (matching pso_offline.py's host_constants so KK3 shaders stay in offline pipeline archives); DM_NVN_METALWA=1 opts in for testing or affected titles.
int mwa_on(void) {
    static int v; static dispatch_once_t once;
    dispatch_once(&once, ^{
        const char *e = getenv("DM_NVN_METALWA");
        int on = (e && *e) ? strcmp(e, "0") != 0 : 0;
        if (on || (e && *e)) MLOG("Metal compiler workaround KK3: %s (DM_NVN_METALWA)", on ? "on" : "off");
        v = on;
    });
    return v;
}
// Identify host-specialized function constants by their ABI index (dmsh_abi.h) so namespace-qualified constants
// (e.g. composed dmsh_mesh.py libraries whose parts live in namespace dm_v / dm_g) match identically to file-scope ones.
uint32_t fc_host_mask(NSDictionary<NSString *, MTLFunctionConstant *> *fc) {
    uint32_t m = 0;
    for (MTLFunctionConstant *c in fc.allValues) {
        switch (c.index) {
            case DMSH_BORDER_FC:      m |= FC_HOST_BORDER; break;
            case DMSH_BLEND_ZERO_FC:  m |= FC_HOST_BZ; break;
            case DMSH_BLEND_ROUND_FC: m |= FC_HOST_ROP; break;
            case DMSH_BIAS_Z0_FC:     m |= FC_HOST_BIAS_Z0; break;
            case DMSH_POOL_MARK_FC:   m |= FC_HOST_POOL_MARK; break;
            case DMSH_SPARSE_OFF_FC:  m |= FC_HOST_SPARSE; break;
            case DMSH_SB_FITS_FC:     m |= FC_HOST_SB_FITS; break;
            case DMSH_GMEM_WIDE_FC:   m |= FC_HOST_GMEM_WIDE; break;
            case DMSH_MWA_FC:         m |= FC_HOST_MWA; break;
            default:                  m |= FC_HOST_OTHER; break;
        }
    }
    return m;
}
void fc_set_mwa(MTLFunctionConstantValues *cv, NSDictionary *fc) {
    if (fc_host_mask(fc) & FC_HOST_MWA) fc_set_bool(cv, DMSH_MWA_FC, mwa_on() ? YES : NO);
}
// Loads an entry point from lib and records its Metal 4 descriptor in one step, specializing defaults before touching g_fn4 so no concurrent thread ever sees an unspecialized
// descriptor for a function that declares function constants. Sets dm_bz_fc = DMSH_BLEND_FC_DYNAMIC, dm_rop_fc = DMSH_BLEND_FC_DYNAMIC and dm_mwa3_fc = mwa_on() explicitly when declared
// so the base descriptor and FN_OFF_BORDER | FN_OFF_SPARSE match the offline pair archive.
id<MTLFunction> fn_load(id<MTLLibrary> lib, NSString *name, NSError **e) {
    if (!lib || !name) return nil;
    id<MTLFunction> f = [lib newFunctionWithName:name];
    if (!f) return nil;
    NSDictionary *fc = f.functionConstantsDictionary;
    if (!fc.count) return fn4_note(f, lib, name, nil);
    uint32_t hm = fc_host_mask(fc);
    MTLFunctionConstantValues *cv = [MTLFunctionConstantValues new];
    if (hm & FC_HOST_BZ) fc_set_uint(cv, DMSH_BLEND_ZERO_FC, DMSH_BLEND_FC_DYNAMIC);
    if (hm & FC_HOST_ROP) fc_set_uint(cv, DMSH_BLEND_ROUND_FC, DMSH_BLEND_FC_DYNAMIC);
    if (hm & FC_HOST_BIAS_Z0) fc_set_bool(cv, DMSH_BIAS_Z0_FC, NO);
    if (hm & FC_HOST_POOL_MARK) fc_set_bool(cv, DMSH_POOL_MARK_FC, NO);
    if (hm & FC_HOST_SPARSE) fc_set_bool(cv, DMSH_SPARSE_OFF_FC, NO);
    if (hm & FC_HOST_SB_FITS) fc_set_uint(cv, DMSH_SB_FITS_FC, 0u);
    if (hm & FC_HOST_GMEM_WIDE) fc_set_bool(cv, DMSH_GMEM_WIDE_FC, NO);
    fc_set_mwa(cv, fc);
    return fn_spec(lib, name, cv, e);
}
// The function an MTLDevice pipeline is built from: f specialized through its library (once) when fn_spec left it unspecialized, else f itself
id<MTLFunction> fn_dev(id<MTLFunction> f) {
    if (!f) return f;
    os_unfair_lock_lock(&g_fn_dev_lock); FnDev *dev = objc_getAssociatedObject(f, &g_fn_dev_tag); os_unfair_lock_unlock(&g_fn_dev_lock);
    if (!dev) return f;
    // Only callers of this function wait for its compilation; the map lock never covers a library/compiler call.
    @synchronized(dev) {
        if (dev->fn) return dev->fn;
        MTL4SpecializedFunctionDescriptor *sd = (MTL4SpecializedFunctionDescriptor *)fn4_of(f); MTL4LibraryFunctionDescriptor *ld = (MTL4LibraryFunctionDescriptor *)sd.functionDescriptor;
        id<MTLLibrary> lib = ld.library; NSString *name = ld.name; MTLFunctionConstantValues *cv = sd.constantValues;
        if (!lib || !name || !cv) return f;   // fn_spec notes all three
        NSError *e = nil; dev->fn = fn_lib_spec(lib, name, cv, &e);
        if (!dev->fn) { MLOG("[RED] function %s: specializing its function constants for an MTLDevice pipeline failed: %s", f.name.UTF8String, e.localizedDescription.UTF8String); return f; }
        return dev->fn;
    }
}
// A pipeline without the border corrections (dmsh_rewrite.py BORDER_LIVE_FC, DMSH_BORDER_FC): the second specialization of a function already in use. Metal hands out one MTLFunction
// per function content, device-wide: newFunctionWithName: on the same library, or on another library loaded from the same data, returns the same object (macOS 27.2, M4), and the host
// keys a function's Metal 4 descriptor and its MTLDevice specialization by that object (fn4_note, fn_dev). So the variant is not a function object of its own: whoever builds a pipeline
// says which one it builds (off: pso_build, cps_new_b, the mesh pipelines, from pso_key.border), and takes the descriptor from fn4_of_b and the device function from fn_dev_b.
// A descriptor always holds the shader's own function. fn_off keeps every prior constant of f's descriptor (alpha test, logic operation, merged outputs) and adds the border one;
// cached by that descriptor. nil: f has no variant (no library descriptor, or its entry point does not declare the constant), and off builds what on builds
@implementation FnOff @end
// One FnOff per descriptor and specialization (off + optional partial dm_sb_fits bitmask); a specialization whose constants f's entry point does not declare is none (it builds as on)
@interface FnOffSet : NSObject { @public FnOff *m[64]; NSMutableDictionary<NSNumber *, FnOff *> *blend; NSMutableDictionary<NSNumber *, NSMutableDictionary<NSNumber *, FnOff *> *> *sb; } @end
@implementation FnOffSet @end
static os_unfair_lock g_fn_off_lock = OS_UNFAIR_LOCK_INIT;
static char g_fn_off_tag;   // associated on MTL4FunctionDescriptor (fn4_of) → FnOffSet
FnOff *fn_off_sb(id<MTLFunction> f, uint64_t off, uint32_t sb_mask) {
    off = fn_off_canon(off);
    if (sb_mask == 0xFFFFFFFFu) off |= FN_OFF_SB;
    else off &= ~(uint64_t)FN_OFF_SB;
    int partial_sb = (sb_mask != 0u && sb_mask != 0xFFFFFFFFu);
    if (!off && !partial_sb) return nil;
    MTL4FunctionDescriptor *fd = fn4_of(f);
    if (!fd) return nil;   // no library to specialize from (diagnostic overrides)
    os_unfair_lock_lock(&g_fn_off_lock);
    FnOffSet *set = objc_getAssociatedObject(fd, &g_fn_off_tag);
    if (!set) { set = [FnOffSet new]; objc_setAssociatedObject(fd, &g_fn_off_tag, set, OBJC_ASSOCIATION_RETAIN_NONATOMIC); }
    FnOff *o = nil;
    if (partial_sb) {
        if (!set->sb) set->sb = [NSMutableDictionary dictionary];
        NSNumber *sk = @(sb_mask);
        NSMutableDictionary<NSNumber *, FnOff *> *sub = set->sb[sk];
        if (!sub) { sub = [NSMutableDictionary dictionary]; set->sb[sk] = sub; }
        NSNumber *kn = @(off);
        o = sub[kn]; if (!o) o = sub[kn] = [FnOff new];
    } else if (!(off & (FN_SPEC_BZ | FN_SPEC_ROP))) {
        o = set->m[off & FN_OFF_MASK]; if (!o) o = set->m[off & FN_OFF_MASK] = [FnOff new];
    } else {
        if (!set->blend) set->blend = [NSMutableDictionary dictionary];
        NSNumber *kn = @(off);
        o = set->blend[kn]; if (!o) o = set->blend[kn] = [FnOff new];
    }
    os_unfair_lock_unlock(&g_fn_off_lock);
    @synchronized(o) {
        if (o->d4 || o->none) return o->none ? nil : o;
        MTLFunctionConstantValues *cv = nil;
        if ([fd isKindOfClass:MTL4SpecializedFunctionDescriptor.class]) {
            MTL4SpecializedFunctionDescriptor *sd = (MTL4SpecializedFunctionDescriptor *)fd;
            cv = [sd.constantValues copy];
            if (cv) {
                NSDictionary *orig = fc_lookup(sd.constantValues);
                if (orig.count) objc_setAssociatedObject(cv, &g_fc_key, [orig mutableCopy], OBJC_ASSOCIATION_RETAIN_NONATOMIC);
            }
            fd = sd.functionDescriptor;
        }
        MTL4LibraryFunctionDescriptor *ld = [fd isKindOfClass:MTL4LibraryFunctionDescriptor.class] ? (MTL4LibraryFunctionDescriptor *)fd : nil;
        // NOLINTNEXTLINE(clang-analyzer-nullability.NullablePassedToNonnull): the descriptor's name is set when it is made (fn4_note refuses a nil name, pre_fn takes the name its function was made from) and never changed
        NSDictionary *fc = ld ? [ld.library newFunctionWithName:ld.name].functionConstantsDictionary : nil;   // the entry's, not f's: a specialized f lists no constants
        uint32_t hm = fc_host_mask(fc);
        uint32_t sbm = (hm & FC_HOST_SB_FITS) ? sb_mask : 0u;
        int border = (off & FN_OFF_BORDER) && (hm & FC_HOST_BORDER), bz0 = (off & FN_OFF_BIAS_Z0) && (hm & FC_HOST_BIAS_Z0), pmark = (off & FN_OFF_POOL_MARK) && (hm & FC_HOST_POOL_MARK), sparse = (off & FN_OFF_SPARSE) && (hm & FC_HOST_SPARSE), gwide = (off & FN_OFF_GMEM_WIDE) && (hm & FC_HOST_GMEM_WIDE);
        int bz_sp = (off & FN_SPEC_BZ) && (hm & FC_HOST_BZ), rop_sp = (off & FN_SPEC_ROP) && (hm & FC_HOST_ROP);
        if (!border && !bz0 && !pmark && !sparse && !sbm && !gwide && !bz_sp && !rop_sp) { o->none = 1; return nil; }
        if (!cv) { cv = [MTLFunctionConstantValues new]; fc_set_mwa(cv, fc); }
        if (border) fc_set_bool(cv, DMSH_BORDER_FC, YES);
        if (bz0) fc_set_bool(cv, DMSH_BIAS_Z0_FC, YES);
        if (pmark) fc_set_bool(cv, DMSH_POOL_MARK_FC, YES);
        if (sparse) fc_set_bool(cv, DMSH_SPARSE_OFF_FC, YES);
        if (sbm) fc_set_uint(cv, DMSH_SB_FITS_FC, sbm);
        if (gwide) fc_set_bool(cv, DMSH_GMEM_WIDE_FC, YES);
        if (bz_sp) fc_set_uint(cv, DMSH_BLEND_ZERO_FC, fn_off_bz(off));
        if (rop_sp) fc_set_uint(cv, DMSH_BLEND_ROUND_FC, fn_off_rop(off));
        o->cv = cv; o->d4 = fn4_spec_desc(ld, cv);
        return o;
    }
}
FnOff *fn_off(id<MTLFunction> f, uint64_t off) { return fn_off_sb(f, off, (off & FN_OFF_SB) ? 0xFFFFFFFFu : 0u); }
// f's Metal 4 descriptor, specialized per host function-constant spec (FN_OFF_* / FN_SPEC_* + per-binding dm_sb_fits mask)
MTL4FunctionDescriptor *fn4_of_b_sb(id<MTLFunction> f, uint64_t off, uint32_t sb_mask) { FnOff *o = fn_off_sb(f, off, sb_mask); return o ? o->d4 : fn4_of(f); }
MTL4FunctionDescriptor *fn4_of_b(id<MTLFunction> f, uint64_t off) { FnOff *o = fn_off(f, off); return o ? o->d4 : fn4_of(f); }
uint32_t fn_host_mask(id<MTLFunction> f) {
    MTL4FunctionDescriptor *fd = fn4_of(f);
    if ([fd isKindOfClass:MTL4SpecializedFunctionDescriptor.class]) fd = ((MTL4SpecializedFunctionDescriptor *)fd).functionDescriptor;
    if (![fd isKindOfClass:MTL4LibraryFunctionDescriptor.class]) return 0;
    MTL4LibraryFunctionDescriptor *ld = (MTL4LibraryFunctionDescriptor *)fd;
    // NOLINTNEXTLINE(clang-analyzer-nullability.NullablePassedToNonnull): fn4_note refuses a nil name
    return fc_host_mask([ld.library newFunctionWithName:ld.name].functionConstantsDictionary);
}
int fn_has_pool_mark(id<MTLFunction> f) { return (fn_host_mask(f) & FC_HOST_POOL_MARK) != 0; }
// The function an MTLDevice pipeline is built from (fn_dev), specialized per host spec through its library, once. A failed specialization keeps the defaults
id<MTLFunction> fn_dev_b_sb(id<MTLFunction> f, uint64_t off, uint32_t sb_mask) {
    FnOff *o = fn_off_sb(f, off, sb_mask);
    if (!o) return fn_dev(f);
    @synchronized(o) {
        if (!o->dev && !o->dev_failed) {
            MTL4LibraryFunctionDescriptor *ld = (MTL4LibraryFunctionDescriptor *)((MTL4SpecializedFunctionDescriptor *)o->d4).functionDescriptor;
            // NOLINTNEXTLINE(clang-analyzer-nullability.NullablePassedToNonnull): fn_off made o->d4 from this ld after looking its name up; names are never nil (fn4_note, pre_fn)
            NSError *e = nil; o->dev = sh_dev_fn(ld.library, ld.name, o->cv, &e);
            if (!o->dev) { o->dev_failed = 1; MLOG("[RED] function %s: specializing host function constants (%#llx, sb=%#x) failed: %s (its pipelines keep the defaults)", f.name.UTF8String, (unsigned long long)off, sb_mask, e.localizedDescription.UTF8String); }
        }
        if (o->dev) return o->dev;
    }
    return fn_dev(f);
}
id<MTLFunction> fn_dev_b(id<MTLFunction> f, uint64_t off) { return fn_dev_b_sb(f, off, (off & FN_OFF_SB) ? 0xFFFFFFFFu : 0u); }

// ---------- Shader loading, caching, and builtins ----------
uint64_t g_bp_lib_n, g_bp_lib_ns;

// A vertex shader's entry point in one of its side libraries: side is the reflection's "pull" (<key>_bp, dmsh_pull.py) or "vin" (<key>_bv, dmsh_vin.py), which names the entry point
// under key (entry, entry_z, entry_wl, entry_z_wl). A reflection that names none there means own, the name that entry point has by the shader's own (today both libraries repeat the
// shader's names, main0 / main0_z; the reflection decides, so a library may name its entry points otherwise). shader_load, pre_desc and pso_offline.py's vertex_entry take it alike
NSString *side_entry(id side, NSString *key, NSString *own) {
    id n = [side isKindOfClass:[NSDictionary class]] ? ((NSDictionary *)side)[key] : nil;
    return [n isKindOfClass:[NSString class]] && [n length] ? n : own;
}
// layer: a vertex shader's layer entry points (entry_layer / entry_layer_z, which also write the layer) instead of main0 / main0_z, for a program whose geometry shader is a slice writer (prog_fold_gs)
NvShader *shader_load_z(NSString *pc, int stage, int layer, int zero, uint32_t dev_gen) {
    NSError *e = nil;
    uint8_t lib_idx = msl_lib_index(pc);
    NSString *dir = msl_dir_at(lib_idx);
    MslSibLib *sib = lib_idx > 0 && g_sib_libs && lib_idx <= g_sib_libs.count ? g_sib_libs[lib_idx - 1] : nil;
    if (sib) msl_sib_tables_load(sib);
    NSData *jd = msl_data([NSString stringWithFormat:@"%@/%@.json", dir, pc]);
    NSDictionary *j = jd ? [NSJSONSerialization JSONObjectWithData:jd options:0 error:nil] : nil;
    if (j && stage == 2 && [j[@"gs_slice"] isKindOfClass:[NSDictionary class]] && [j[@"chain"] isEqual:@(DMSH_CHAIN)]) {   // a slice-writing geometry shader has no library: a stub prog_fold_gs replaces
        NvShader *o = [[NvShader alloc] initCompact]; if (!o) return nil;
        o->stage = 2; o->lay_loc = -1; o->msl_lib = lib_idx; strlcpy(o->key, pc.UTF8String, sizeof o->key);
        const char *comp = [[j[@"gs_slice"][@"comp"] description] UTF8String];
        o->gs_loc = [j[@"gs_slice"][@"loc"] intValue]; o->gs_comp = comp ? comp[0] : 0;
        return o;
    }
    if (stage == 2 && !j) return nil;   // missing geometry translation: the caller's red line says so
    NSString *lp = [NSString stringWithFormat:@"%@/%@.metallib", dir, pc];
    id<MTLLibrary> lib = lib_from_file(lp, &e);
    if (!lib || !j) { MLOG("[RED] failed to load shader %s: %s", pc.UTF8String, e ? e.localizedDescription.UTF8String : "no reflection json"); shader_missing_note(pc.UTF8String); return nil; }
    if (![j[@"chain"] isEqual:@(DMSH_CHAIN)]) { MLOG("[RED] shader %s has translation chain version %s, but this host expects %s", pc.UTF8String, [[j[@"chain"] description] UTF8String], DMSH_CHAIN); return nil; }
    if (layer && !j[@"entry_layer"]) { MLOG("[RED] vertex shader %s has no layer entry points", pc.UTF8String); return nil; }
    NvShader *o = [[NvShader alloc] initCompact]; if (!o) return nil;
    o->gs_loc = o->lay_loc = -1; o->msl_lib = lib_idx;
    if (stage == NVN_RT_RESOURCE_STAGE && [j[@"rt"] isKindOfClass:NSDictionary.class]) { o->rtMetadata = [j[@"rt"] copy]; o->ulib = lib; }
    if (stage == 0 && [j[@"layer_from"] isKindOfClass:[NSDictionary class]]) {
        const char *comp = [[j[@"layer_from"][@"comp"] description] UTF8String];
        o->lay_loc = [j[@"layer_from"][@"loc"] intValue]; o->lay_comp = comp ? comp[0] : 0;
    }
    char err[160];
    if (nvn_refl_from_json(j, &o->rf, err, sizeof err)) { MLOG("[RED] shader %s reflection conversion failed: %s", pc.UTF8String, err); return nil; }
    NSString *entry = j[@"entry"]; int ez = 0;   // ez: a vertex shader's entry is its near = 0 one
    o->depth_zero = (uint8_t)(zero != 0);
    if (stage == 0) {
        if (dev_gen == atomic_load(&g_depth_dev_gen)) { o->vs_dev_gen = dev_gen; atomic_fetch_add(&g_vs_loaded, 1); }
        if (zero) {
            if (j[@"entry_z"]) { entry = j[@"entry_z"]; ez = 1; }
            else {
                static _Atomic int once_z;
                if (!atomic_exchange(&once_z, 1)) MLOG("[RED] vertex shader %s has no near=0 entry (entry_z): depth stays in the GL convention", pc.UTF8String);
            }
        }
        if (layer) entry = zero ? j[@"entry_layer_z"] : j[@"entry_layer"];
    }
    NSDictionary *mst = [j[@"mesh_stage"] isKindOfClass:[NSDictionary class]] ? j[@"mesh_stage"] : nil;
    if (mst) { o->mesh_kind = [mst[@"kind"] isEqual:@"ts"] ? 1 : 2; o->mesh_threads = (uint16_t)[mst[@"threads"] unsignedIntValue]; o->mesh_payload = (uint16_t)[mst[@"payload"] unsignedIntValue];
               o->mesh_notask = o->mesh_kind == 2 && ![mst[@"task"] boolValue];
               if (o->mesh_kind == 2 && zero && j[@"entry_z"]) entry = j[@"entry_z"]; }   // the depth convention, as a vertex shader takes it above
    if (j[@"entry_geometry_capture"]) {
        NSError *ge = nil;
        o->geo_fn = fn_load(lib, j[@"entry_geometry_capture"], &ge);
        if (!o->geo_fn) MLOG("[RED] vertex shader %s: geometry capture entry failed: %s", pc.UTF8String, ge.localizedDescription.UTF8String);
    }
    NSDictionary *ts = j[@"tess"];
    if ([ts isKindOfClass:NSDictionary.class] && !ts[@"unsupported"] && [ts[@"cp_slots"] intValue] == 33 && [ts[@"patch_slots"] intValue] == 32) {   // dmsh_tess.py, nvn_tess.inc
        uint32_t tmd = [ts[@"md"] unsignedIntValue], tmask = [ts[@"md_mask"] isKindOfClass:NSNumber.class] ? [ts[@"md_mask"] unsignedIntValue] : 0u;
        if (stage == 3) { o->tess_out_cp = [ts[@"out_cp"] unsignedIntValue]; o->tess_in_bytes = [ts[@"in_bytes"] unsignedIntValue]; o->tess_md = tmd; o->tess_mask = tmask; o->tess_ok = o->tess_out_cp > 0 && o->tess_out_cp <= 32; }
        if (stage == 4) { o->tess_ok = [ts[@"md"] isKindOfClass:NSNumber.class] && [ts[@"md_mask"] isKindOfClass:NSNumber.class]; o->tess_md = tmd; o->tess_mask = tmask;
            if (zero && j[@"entry_z"]) entry = j[@"entry_z"]; }
    }
    NSDictionary *geo = j[@"geometry"];
    if (j[@"geometry_reader"]) o->geo_output = [j[@"geometry_output"] unsignedIntValue];
    if (geo) { o->geo_vertices = [geo[@"vertices"] unsignedIntValue]; o->geo_invocations = [geo[@"invocations"] unsignedIntValue];
        o->geo_output = [geo[@"output"] unsignedIntValue]; o->geo_stride = [geo[@"stride"] unsignedIntValue]; o->geo_index_stride = [geo[@"index_stride"] unsignedIntValue];
        NSArray *reads = geo[@"lean"] ? geo[@"capture_reads"] : nil;
        if ([reads isKindOfClass:NSArray.class] && reads.count <= GEO_CAPTURE_WORDS) {
            o->geo_slot = malloc(GEO_CAPTURE_WORDS * sizeof *o->geo_slot); for (int k = 0; k < GEO_CAPTURE_WORDS; k++) o->geo_slot[k] = -1;
            for (NSUInteger i = 0; i < reads.count; i++) { int k = [reads[i] intValue]; if (k >= 0 && k < GEO_CAPTURE_WORDS) o->geo_slot[k] = (int16_t)i; }
            o->geo_words = (uint32_t)reads.count;
        } }
    NSError *fe = nil;
    o->fn = fn_load(lib, entry, &fe);
    if (!o->fn && fe) { MLOG("[RED] shader %s: specializing its function constants failed: %s", pc.UTF8String, fe.localizedDescription.UTF8String); o->fn = [lib newFunctionWithName:entry]; }
    // Never let encode_args's sblen_skip bind zero_bank_gpu() unless the compiled Metal function actually declares DMSH_SB_FITS_FC.
    if (o->rf.sblen_fits && !(fn_host_mask(o->fn) & FC_HOST_SB_FITS)) o->rf.sblen_fits = 0;
    o->stage = stage; strlcpy(o->key, pc.UTF8String, sizeof o->key); o->ventry = entry;
    if (stage == 0 && !layer) {   // the same entry point in the side libraries <key>_bp, <key>_bv and <key>_bd (pull_load, vin_fn, bc_vs_fn), by the names the reflection gives them
        o->pentry = side_entry(j[@"pull"], ez ? @"entry_z" : @"entry", entry);
        o->wlentry = side_entry(j[@"pull"], ez ? @"entry_z_wl" : @"entry_wl", [entry stringByAppendingString:@"_wl"]);
        o->vinentry = side_entry(j[@"vin"], ez ? @"entry_z" : @"entry", entry);
        id bd = j[@"bias_depth"];
        if ([bd isKindOfClass:[NSDictionary class]]) {
            o->bcentry = side_entry(bd, @"entry", nil);
            o->bcventry = side_entry(bd, @"entry_v", nil);
            o->has_bc = o->bcentry != nil;
        }
    }
    if (stage == 1) {
        int has_rw = 0;
        for (int i = 0; i < o->rf.nb; i++) if (o->rf.b[i].rw) { has_rw = 1; break; }
        o->noop_depth = !o->rf.may_discard && !o->rf.writes_depth && !o->rf.writes_smask && !has_rw;
    }
    if (o->mesh_notask && !(o->mesh_obj = fn_load(lib, j[@"entry_object"], NULL)))
        MLOG("[RED] mesh shader %s: no object entry point (entry_object) in its library: its draws are skipped", pc.UTF8String);
    // writes the layer: its passes are layered and its pipelines get an input class (pso_desc). main0 / main0_z by the reflection's layer_out (dmsh_entry.py layer_out), the layer entry points always
    if (stage == 0) { o->layer_out = layer || [j[@"layer_out"] boolValue]; o->viewport_mask = !layer && [j[@"viewport_mask"] boolValue]; }
    if (stage == 0 && !layer) o->has_pull = [j[@"pull"] isKindOfClass:[NSDictionary class]];
    if (stage == 1) o->has_alpha = [j[@"alpha"] isKindOfClass:[NSDictionary class]];
    if (stage == 1) o->has_bz = [j[@"blend_zero"] boolValue];
    if (stage == 1) o->has_logic = [j[@"logic"] isKindOfClass:[NSDictionary class]];
    // A function that declares function constants cannot go into a pipeline until it is specialized, even when every constant is optional (fn_load specializes defaults before touching g_fn4).
    if (j[@"entry_discard"]) {
        o->discard_fn = fn_load(lib, j[@"entry_discard"], NULL);
        if (!o->discard_fn) MLOG("[RED] shader %s: no rasterizer-discard entry point %s in its library", pc.UTF8String, [j[@"entry_discard"] UTF8String]);
    }
    if (j[@"entry_tf"]) {   // transform feedback capture entry point (dmsh_build.py vs_tf) and the bytes per vertex of each feedback buffer
        o->tf_fn = fn_load(lib, j[@"entry_tf"], NULL); NSArray *ts = j[@"tf_strides"];
        for (NSUInteger b = 0; b < 4 && b < ts.count; b++) o->tf_stride[b] = (uint16_t)[ts[b] unsignedIntValue];
        if (!o->tf_fn) MLOG("[RED] shader %s: no transform feedback entry point %s in its library", pc.UTF8String, [j[@"entry_tf"] UTF8String]);
    }
    if (stage == 1 && [j[@"entry_u"] isKindOfClass:NSString.class]) { o->u_name = j[@"entry_u"]; o->u_side = [j[@"entry_u_side"] boolValue];   // in the side library: looked up when a pipeline takes it (typed_fn)
        o->u_alpha = [j[@"entry_u_alpha"] boolValue]; o->u_logic = [j[@"entry_u_logic"] boolValue]; o->u_dual = [j[@"entry_u_dual"] boolValue]; o->u_depth = [j[@"entry_u_depth"] boolValue];
        if (!o->u_side) { o->ulib = lib; o->ulib_state = 1; if (![lib newFunctionWithName:o->u_name]) { MLOG("[RED] shader %s: no typed-output entry point %s in its library", pc.UTF8String, o->u_name.UTF8String); o->u_name = nil; } } }
    if (o->rf.nb) {
        id<MTLArgumentEncoder> ae = [o->fn newArgumentEncoderWithBufferIndex:o->rf.abi];
        int max_aid = -1;
        for (int i = 0; i < o->rf.nb; i++) max_aid = MAX(max_aid, o->rf.b[i].aid + (o->rf.b[i].n ? o->rf.b[i].n - 1 : 0));   // an array takes n entries
        o->arg_len = ae.encodedLength;
        if (o->arg_len != 8ul * (NSUInteger)(max_aid + 1) || (o->arg_len & 7))
            MDIE("shader %s has an unexpected argument buffer layout: encodedLength=%lu maxAid=%d", o->key, (unsigned long)o->arg_len, max_aid);
    }
    if (stage == 1 && [j[@"entry_early"] isKindOfClass:NSString.class]) {
        NSError *early_error = nil;
        id<MTLFunction> early = fn_load(lib, j[@"entry_early"], &early_error);
        if (early && (!o->rf.nb || [early newArgumentEncoderWithBufferIndex:o->rf.abi].encodedLength == o->arg_len)) {
            o->early_fn = early;
            o->early_read_only = [j[@"early_read_only"] boolValue];
        } else MLOG("[RED] shader %s: early depth entry unavailable (%s)", pc.UTF8String,
            early_error ? early_error.localizedDescription.UTF8String : "argument buffer layout");
    }
    NSDictionary<NSString *, NSString *> *cb_ext = sib ? sib->cb_ext : g_cb_ext;
    NSString *ext = cb_ext[[pc hasSuffix:@"_b"] ? [pc substringToIndex:pc.length - 2] : pc];   // bytes each uniform slot can read (cb_len), storage slots never written (sb_ro)
    for (NSString *f in [ext componentsSeparatedByString:@" "]) { const char *fu = f.UTF8String; int r = 0, n = 0;
        if (!fu) continue;
        if (sscanf(fu, "%d:%d", &r, &n) == 2 && r >= 0 && r < 16 && n > 0) {
            if (!o->cb_ext) o->cb_ext = calloc(16, sizeof *o->cb_ext);
            if (o->cb_ext) o->cb_ext[r] = (uint32_t)n;
        } else if (sscanf(fu, "s%d", &r) == 1 && r >= 0 && r < 32) o->sb_ro |= 1u << r; }
    return o;
}
NSString *shader_stage(NSString *key) {
    return shmap_stage_only(key) ?: live_lookup(key)[@"stage"];
}
int stage_of(NSString *stage) {
    if ([stage isEqualToString:@"vertex"]) return 0; if ([stage isEqualToString:@"pixel"]) return 1; if ([stage isEqualToString:@"compute"]) return 5;
    if ([stage isEqualToString:@"hull"]) return 3; if ([stage isEqualToString:@"domain"]) return 4; if ([stage isEqualToString:@"geometry"]) return 2;
    if ([stage isEqualToString:@"task"]) return 3; if ([stage isEqualToString:@"mesh"]) return 4;   // NVN2: in the tessellation stages' places (hle_nvn.c st_host)
    if ([stage isEqualToString:@"raytracing"]) return NVN_RT_RESOURCE_STAGE;
    return -1;
}
// Libraries loaded or being loaded, from any thread: the prefetch (mtl_prog_prefetch) takes a library only the first time its name comes here
static os_unfair_lock g_progpf_lock = OS_UNFAIR_LOCK_INIT; static NSMutableSet<NSString *> *g_progpf_seen;
int progpf_first(NSString *pc) {
    os_unfair_lock_lock(&g_progpf_lock); if (!g_progpf_seen) g_progpf_seen = [NSMutableSet set];
    int fresh = ![g_progpf_seen containsObject:pc]; if (fresh) [g_progpf_seen addObject:pc];
    os_unfair_lock_unlock(&g_progpf_lock); return fresh;
}
NvShader *shader_load(NSString *pc, int stage, int layer) {
    return shader_load_z(pc, stage, layer, atomic_load(&g_depth_zero), atomic_load(&g_depth_dev_gen));
}
NvShader *shader_get_z(NSString *pc, int stage, int zero) {
    uint32_t gen = atomic_load(&g_depth_dev_gen);
    NSString *ck = shcache_key(pc, stage, zero);
    if (!g_shcache) g_shcache = [NSMutableDictionary dictionary];
    NvShader *o = g_shcache[ck];
    if (o) {
        if (stage == 0 && o->vs_dev_gen != gen) { o->vs_dev_gen = gen; atomic_fetch_add(&g_vs_loaded, 1); }
        return o;
    }
    uint64_t bt = clock_gettime_nsec_np(CLOCK_UPTIME_RAW);
    o = shader_load_z(pc, stage, 0, zero, gen);
    if (!o) return nil;
    progpf_first(ck);
    g_shcache[ck] = o;
    g_bp_lib_n++; g_bp_lib_ns += clock_gettime_nsec_np(CLOCK_UPTIME_RAW) - bt;
    return o;
}
NvShader *shader_get(NSString *pc, int stage) {
    return shader_get_z(pc, stage, atomic_load(&g_depth_zero));
}
// The layer entry points of vertex shader vs as a shader of their own (cached beside it as <key>#l or <key>#lz)
NvShader *shader_get_layer(NvShader *vs) {
    int zero = vs->depth_zero;
    NSString *pc = @(vs->key), *ck = [pc stringByAppendingString:zero ? @"#lz" : @"#l"];
    NvShader *o = g_shcache[ck];
    if (!o && (o = shader_load_z(pc, 0, 1, zero, atomic_load(&g_depth_dev_gen)))) g_shcache[ck] = o;
    return o;
}
// A program whose geometry shader is a slice writer (a stub with no function, shader_load) draws with its vertex shader's layer entry points instead, which write the layer the geometry
// shader would have picked: the pass is layered (layer_out) and the geometry stage goes. Metal has no geometry stage. Unreal Engine binds each stage from a program of its own (DRAGON QUEST XI S:
// stage masks 1, 2, 4, 8, 16, an empty program for the stages a draw does not use), so a vertex shader is often combined with the previous draw's geometry shader for a moment before that
// stage is rebound: a stub that does not fit its vertex shader stays in the program, and only a draw with it gets a red line (draw_gs_check)
void prog_fold_gs(NvProg *o) {
    NvShader *g = o->sh[2];
    if (!g || g->fn || !o->sh[0]) return;
    NvShader *v = o->sh[0], *l = v->lay_loc == g->gs_loc && v->lay_comp == g->gs_comp ? shader_get_layer(v) : nil;
    if (!l) return;
    o->sh[0] = l; o->sh[2] = nil;
    static int once; if (!once++) MLOG("geometry shader %s writes only the layer: vertex shader %s draws with its layer entry points instead (layered pass)", g->key, v->key);
}
static id<MTLLibrary> g_builtin_lib;
static NSMutableDictionary<NSString *, NvShader *> *g_builtin;
int builtin_has(const char *ctl) {
    for (unsigned i = 0; i < sizeof k_nvn_builtin_map / sizeof *k_nvn_builtin_map; i++)
        if (!strcmp(ctl, k_nvn_builtin_map[i].ctl)) return 1;
    return 0;
}
uint8_t prog_stage_bit(NSString *stage) {
    int st = stage_of(stage);
    if (st < 0 || st >= 6) return PROG_ST_UNKNOWN;
    return (uint8_t)((1u << st) | ([stage isEqualToString:@"mesh"] ? PROG_ST_MESH : 0u));
}
NvShader *builtin_get(const char *ctl) {
    for (unsigned i = 0; i < sizeof k_nvn_builtin_map / sizeof *k_nvn_builtin_map; i++) {
        if (strcmp(ctl, k_nvn_builtin_map[i].ctl)) continue;
        if (!g_builtin) g_builtin = [NSMutableDictionary dictionary];
        NvShader *o = g_builtin[@(ctl)];
        if (o) return o;
        if (!g_builtin_lib) {
            NSError *e = nil; g_builtin_lib = sh_host_lib("builtin", &e);
            if (!g_builtin_lib) MDIE("embedded compute kernel MSL compile failed: %s", e.localizedDescription.UTF8String);
        }
        o = [NvShader new]; o->fn = [g_builtin_lib newFunctionWithName:@(k_nvn_builtin_map[i].fn)]; o->stage = 5; o->builtin = k_nvn_builtin_map[i].fn;
        g_builtin[@(ctl)] = o;
        return o;
    }
    return nil;
}

// ---------- Vertex side libraries (shadow-input _bv, pulling _bp) ----------
int vin_cpu(void) { static int v = -1; if (v < 0) { const char *e = getenv("DM_NVN_VCONV_CPU"); v = e && !strcmp(e, "1"); if (v) MLOG("DM_NVN_VCONV_CPU=1: vertex format class changes and integer-to-float fetch use CPU conversion (no shadow inputs, no pulling)"); } return v; }
static os_unfair_lock g_vin_lock = OS_UNFAIR_LOCK_INIT;
uint64_t g_vin_loaded, g_vin_failed;
id<MTLFunction> vin_fn(NvShader *vs) {   // the shadow-input entry point, loaded on first need; a failure is final for the shader (it keeps the conversion)
    if (!vs->rf.has_vin || vin_cpu()) return nil;
    os_unfair_lock_lock(&g_vin_lock);
    if (!vs->vfn_state) {
        vs->vfn_state = 2;
        size_t kl = strlen(vs->key); NSString *path = [NSString stringWithFormat:@"%@/%.*s_bv.metallib", msl_dir_at(vs->msl_lib), (int)(kl > 2 ? kl - 2 : kl), vs->key];
        NSString *name = vs->vinentry ?: vs->ventry;   // the reflection's name for it in this library (shader_load)
        NSError *e = nil; id<MTLLibrary> lib = lib_from_file(path, &e); id<MTLFunction> f = fn_load(lib, name, &e);
        const char *why = !lib ? "no library" : !f ? "no entry point" : NULL;
        if (f && vs->rf.nb && [f newArgumentEncoderWithBufferIndex:vs->rf.abi].encodedLength != vs->arg_len) { why = "its argument buffer differs from the base library's"; f = nil; }
        if (f) { vs->vfn = f; vs->vfn_state = 1; g_vin_loaded++; }
        else if (g_vin_failed++ < 8) MLOG("[RED] shadow-input library of %s not usable (%s%s%s): its integer inputs keep the CPU conversion", vs->key, why, e ? ": " : "", e ? e.localizedDescription.UTF8String : "");
    }
    id<MTLFunction> f = vs->vfn_state == 1 ? vs->vfn : nil;
    os_unfair_lock_unlock(&g_vin_lock);
    return f;
}
// The pulling entry point (in <key>_bp, dmsh_pull.py, under the name the reflection's "pull" gives it: pentry, today the shader's own, main0 or main0_z), loaded on first need; a
// failure is final for the shader (its draws keep waiting for their pipelines as before)
static os_unfair_lock g_pull_lock = OS_UNFAIR_LOCK_INIT;
// Loads the pulling entry into vs (pfn_state 1, or 2 when it is not usable). pull_fn holds g_pull_lock around it; shader_prefetch_rest calls it on a shader no other thread has yet
void pull_load(NvShader *vs) {
    vs->pfn_state = 2;
    size_t kl = strlen(vs->key); NSString *path = [NSString stringWithFormat:@"%@/%.*s_bp.metallib", msl_dir_at(vs->msl_lib), (int)(kl > 2 ? kl - 2 : kl), vs->key];
    NSString *name = vs->pentry ?: vs->ventry;
    NSError *e = nil; id<MTLLibrary> lib = lib_from_file(path, &e); id<MTLFunction> f = fn_load(lib, name, &e);
    const char *why = !lib ? "no library" : !f ? "no entry point" : NULL;
    if (f && vs->rf.nb && [f newArgumentEncoderWithBufferIndex:vs->rf.abi].encodedLength != vs->arg_len) { why = "its argument buffer differs from the base library's"; f = nil; }
    if (f) { vs->pfn = f; vs->pfn_state = 1;
        NSString *wn = vs->wlentry ?: [NSString stringWithFormat:@"%@_wl", vs->ventry];
        vs->wlfn = fn_load(lib, wn, &e); }
    else { static _Atomic int n; if (n++ < 8) MLOG("[RED] pulling library of %s not usable (%s%s%s): its draws wait for their pipelines", vs->key, why, e ? ": " : "", e ? e.localizedDescription.UTF8String : ""); }
}
id<MTLFunction> pull_fn(NvShader *vs) {
    if (!vs->has_pull || vs->layer_out) return nil;
    os_unfair_lock_lock(&g_pull_lock);
    if (!vs->pfn_state) pull_load(vs);
    id<MTLFunction> f = vs->pfn_state == 1 ? vs->pfn : nil;
    os_unfair_lock_unlock(&g_pull_lock);
    return f;
}

// ---------- Fragment side libraries (_bx: typed outputs / alpha test / logic op, _bd: bias clamp, _bf: readable tile) ----------
// name of lib specialized for the target classes cls (pso_cls: DMSH_UINT_FC + n and DMSH_SINT_FC + n, dmsh_entry.py fs_uint), the alpha test (at: DMSH_TYPED_ALPHA_FC), the logic
// operation (lo: DMSH_TYPED_LOGIC_FC), dual-source blending (du: DMSH_TYPED_DUAL_FC), depth-output stripping (nd: DMSH_TYPED_DEPTH_FC = !nd), and attachment n read where bit n of targets is set (DMSH_LOGIC_FC + n: dmsh_logic.py);
// every constant set, those the function does not declare left aside by Metal: the typed-output entry point's (typed_fn) and fn's logic operation entry point's (lo_fn). A function object of its own per set
id<MTLFunction> side_spec(id<MTLLibrary> lib, NSString *name, uint32_t cls, int at, int lo, int du, int nd, uint32_t targets, NSError **e) {
    MTLFunctionConstantValues *cv = [MTLFunctionConstantValues new];
    for (int n = 0; n < 8; n++) {
        fc_set_bool(cv, DMSH_UINT_FC + n, (cls >> n & 1) != 0);
        fc_set_bool(cv, DMSH_SINT_FC + n, (cls >> (8 + n) & 1) != 0);
        fc_set_bool(cv, DMSH_LOGIC_FC + n, (targets >> n & 1) != 0);
    }
    fc_set_bool(cv, DMSH_TYPED_ALPHA_FC, at != 0); fc_set_bool(cv, DMSH_TYPED_LOGIC_FC, lo != 0);
    fc_set_bool(cv, DMSH_TYPED_DUAL_FC, du != 0); fc_set_bool(cv, DMSH_TYPED_DEPTH_FC, !nd);
    fc_set_mwa(cv, [lib newFunctionWithName:name].functionConstantsDictionary);
    return fn_lib_spec(lib, name, cv, e);
}
// The side library <key>_bx (dmsh_side.py: the alpha test and logic operation entry points and the typed-output one), loaded once on first need; nil when it is not there or failed
static os_unfair_lock g_bx_lock = OS_UNFAIR_LOCK_INIT;
static id<MTLLibrary> bx_lib(NvShader *fs, NSError **e) {
    os_unfair_lock_lock(&g_bx_lock);
    if (!fs->xlib_state) {
        size_t kl = strlen(fs->key); NSString *path = [NSString stringWithFormat:@"%@/%.*s_bx.metallib", msl_dir_at(fs->msl_lib), (int)(kl > 2 ? kl - 2 : kl), fs->key];
        fs->xlib = lib_from_file(path, e); fs->xlib_state = fs->xlib ? 1 : 2;
    }
    id<MTLLibrary> lib = fs->xlib; os_unfair_lock_unlock(&g_bx_lock);
    return lib;
}
int fn_args_match(NvShader *fs, id<MTLFunction> f) {   // a side entry point binds the base's argument buffer as the base encodes it
    return !fs->rf.nb || [f newArgumentEncoderWithBufferIndex:fs->rf.abi].encodedLength == fs->arg_len;
}
static os_unfair_lock g_u_lock = OS_UNFAIR_LOCK_INIT;
id<MTLFunction> typed_fn(NvShader *fs, uint32_t cls, int at, int lo, int du, int nd, uint32_t targets) {
    if (!fs->u_name || (at && !fs->u_alpha) || (lo && !fs->u_logic) || (du && !fs->u_dual) || (nd && !fs->u_depth)) return nil;
    if (du) { cls = 0; lo = 0; }
    NSNumber *key = @((uint64_t)cls | (uint64_t)!!at << 16 | (uint64_t)!!lo << 17 | (uint64_t)!!du << 18 | (uint64_t)!!nd << 19 | (uint64_t)(lo ? targets & 0xff : 0) << 24);
    os_unfair_lock_lock(&g_u_lock); id f = fs->ufn[key]; os_unfair_lock_unlock(&g_u_lock);
    if (!f) {
        NSError *e = nil; const char *why = NULL;
        if (!fs->ulib_state) { id<MTLLibrary> lib = bx_lib(fs, &e); os_unfair_lock_lock(&g_u_lock); int first = !fs->ulib_state; if (first) { fs->ulib = lib; fs->ulib_state = lib ? 1 : 2; } os_unfair_lock_unlock(&g_u_lock);
            static _Atomic int n; int k = first && lib ? atomic_fetch_add(&n, 1) + 1 : 0; if (k && (k <= 3 || !(k & (k - 1)))) MLOG("typed outputs: side library of %s loaded for target classes 0x%x%s%s (%d shaders so far)", fs->key, cls, du ? " (dual-source)" : "", nd ? " (no depth)" : "", k); }
        if (!fs->ulib) why = "no side library";
        else if (!(f = side_spec(fs->ulib, fs->u_name, cls, at, lo, du, nd, lo ? targets : 0, &e))) why = "it did not specialize";
        else if (!fn_args_match(fs, f)) why = "its argument buffer differs from the base library's";
        if (why) { MLOG("[RED] shader %s: its typed-output entry point is not usable for target classes 0x%x, alpha test %d, logic operation %d, dual-source %d, no-depth %d (%s%s%s)", fs->key, cls, at, lo, du, nd, why, e ? ": " : "", e ? e.localizedDescription.UTF8String : ""); f = NSNull.null; }
        os_unfair_lock_lock(&g_u_lock); if (!fs->ufn) fs->ufn = [NSMutableDictionary dictionary]; if (fs->ufn[key]) f = fs->ufn[key]; else fs->ufn[key] = f; os_unfair_lock_unlock(&g_u_lock);
    }
    return f == NSNull.null ? nil : f;
}
static os_unfair_lock g_at_lock = OS_UNFAIR_LOCK_INIT;
id<MTLFunction> at_fn(NvShader *fs, id<MTLFunction> base) {
    if (!base || base != fs->fn || !fs->has_alpha) return nil;
    os_unfair_lock_lock(&g_at_lock);
    NSError *e = nil;
    if (!fs->afn_state) {
        fs->afn_state = 2;
        id<MTLLibrary> lib = bx_lib(fs, &e); const char *why = lib ? NULL : "no library";
        if (!why) {
            NSString *name = [fs->fn.name stringByAppendingString:@"_a"]; id<MTLFunction> f = fn_load(lib, name, &e);
            if (!f) why = "no entry point";
            else if (!fn_args_match(fs, f)) why = "its argument buffer differs from the base library's";
            else fs->afn = f;
        }
        if (!why) { fs->afn_state = 1; fs->alib = lib; static int n; if (++n <= 3 || !(n & (n - 1))) MLOG("alpha test: side library of %s loaded (%d shaders so far)", fs->key, n); }
        else { static int n; if (n++ < 8) MLOG("[RED] alpha test entry points of %s not usable (%s%s%s): its alpha-tested draws go without the test", fs->key, why, e ? ": " : "", e ? e.localizedDescription.UTF8String : ""); }
    }
    id f = fs->afn_state == 1 ? fs->afn : nil;
    os_unfair_lock_unlock(&g_at_lock);
    return f;
}
static os_unfair_lock g_lo_lock = OS_UNFAIR_LOCK_INIT;
id<MTLFunction> lo_fn(NvShader *fs, id<MTLFunction> base, uint32_t targets) {
    NSString *name = base && base == fs->fn ? [fs->fn.name stringByAppendingString:@"_l"] : nil;
    if (!name || !fs->has_logic) return nil;
    os_unfair_lock_lock(&g_lo_lock);
    NSError *e = nil; const char *why = NULL;
    if (!fs->lfn_state) {
        fs->lfn_state = 2;
        if ((fs->llib = bx_lib(fs, &e))) { fs->lfn_state = 1; fs->lfn = [NSMutableDictionary dictionary]; static int n; if (++n <= 3 || !(n & (n - 1))) MLOG("logic operation: side library of %s loaded (%d shaders so far)", fs->key, n); }
        else why = "no library";
    }
    id<MTLFunction> f = nil; NSNumber *k = @(targets & 0xff);
    if (fs->lfn_state == 1 && !(f = fs->lfn[k])) {
        f = side_spec(fs->llib, name, 0, 0, 1, 0, 0, targets, &e);
        if (!f) why = "no entry point";
        else if (!fn_args_match(fs, f)) { why = "its argument buffer differs from the base library's"; f = nil; }
        if (f) fs->lfn[k] = f; else fs->lfn_state = 2;
    }
    if (why) { static int n; if (n++ < 8) MLOG("[RED] logic operation entry points of %s not usable (%s%s%s): its draws go with COPY", fs->key, why, e ? ": " : "", e ? e.localizedDescription.UTF8String : ""); }
    os_unfair_lock_unlock(&g_lo_lock);
    return f;
}

static os_unfair_lock g_bc_lock = OS_UNFAIR_LOCK_INIT;
uint64_t g_bc_loaded, g_bc_failed;
id<MTLFunction> bc_fs_fn(uint8_t mode) {
    static id<MTLFunction> fns[4]; static int init;
    if (mode < 1 || mode > 3) return nil;
    os_unfair_lock_lock(&g_bc_lock);
    if (!init) {
        init = 1;
        NSError *e = nil;
        id<MTLLibrary> lib = sh_host_lib("bias_clamp", &e);
        if (lib) {
            fns[1] = fn_load(lib, @"bc_fs_greater", &e);
            fns[2] = fn_load(lib, @"bc_fs_less", &e);
            fns[3] = fn_load(lib, @"bc_fs_any", &e);
        }
        if (!fns[1] || !fns[2] || !fns[3]) MLOG("[RED] bias_clamp host shader library failed to load: %s", e ? e.localizedDescription.UTF8String : "missing entry");
    }
    id<MTLFunction> f = fns[mode];
    os_unfair_lock_unlock(&g_bc_lock);
    return f;
}
id<MTLFunction> bc_vs_fn(NvShader *vs, int vin) {
    if (!vs || !vs->has_bc || vs->layer_out) return nil;
    os_unfair_lock_lock(&g_bc_lock);
    if (!vs->bdlib_state) {
        vs->bdlib_state = 2;
        size_t kl = strlen(vs->key);
        NSString *path = [NSString stringWithFormat:@"%@/%.*s_bd.metallib", msl_dir_at(vs->msl_lib), (int)(kl > 2 ? kl - 2 : kl), vs->key];
        NSError *e = nil;
        id<MTLLibrary> lib = lib_from_file(path, &e);
        id<MTLFunction> f = lib && vs->bcentry ? fn_load(lib, vs->bcentry, &e) : nil;
        const char *why = !lib ? "no library" : !f ? "no entry point" : NULL;
        if (f && vs->rf.nb && [f newArgumentEncoderWithBufferIndex:vs->rf.abi].encodedLength != vs->arg_len) { why = "its argument buffer differs from the base library's"; f = nil; }
        if (f) {
            vs->bdlib = lib; vs->bcfn = f;
            if (vs->bcventry) vs->bcvfn = fn_load(lib, vs->bcventry, &e);
            vs->bdlib_state = 1; g_bc_loaded++;
        } else if (g_bc_failed++ < 8) {
            MLOG("[RED] bias-clamp library of %s not usable (%s%s%s): falling back to hardware depth bias", vs->key, why, e ? ": " : "", e ? e.localizedDescription.UTF8String : "");
        }
    }
    id<MTLFunction> out = vs->bdlib_state == 1 ? (vin ? (vs->bcvfn ?: vs->bcfn) : vs->bcfn) : nil;
    os_unfair_lock_unlock(&g_bc_lock);
    return out;
}

static os_unfair_lock g_bf_fn_lock = OS_UNFAIR_LOCK_INIT;   // bf_fn: a shader's bflib and bffn (the submit thread and the warm-up both ask)
// The readable-tile version of fragment shader fs specialized by constants, kept on the shader and found by its numbers: fb_tile_plan asks at every draw that reads the tile (Breath of the
// Wild: about 270 a frame), and the string keys this was found by before took more time than the rest of those draws' translation (Mac, encode thread on: 15,900 instructions a draw, 11,900
// without them; PR #1161). A shader has a few specializations, so a scan of its own list is the lookup
id<MTLFunction> bf_fn(NvShader *fs, const int *fx, uint8_t fbmask, const uint8_t *lmap) {
    int nfc = fs->rf.nfc < 32 ? fs->rf.nfc : 32;
    bf_key k; memset(&k, 0, sizeof k); for (int i = 0; i < nfc; i++) k.fx[i] = (int8_t)fx[i];
    k.fbmask = fbmask; memcpy(k.lmap, lmap, 8);
    os_unfair_lock_lock(&g_bf_fn_lock);
    for (NvBfFn *s in fs->bffn) if (!memcmp(&s->k, &k, sizeof k)) { id<MTLFunction> f = s->fn; os_unfair_lock_unlock(&g_bf_fn_lock); return f; }
    if (!fs->bflib_state) {   // loaded once (a failure too: not again for every draw)
        size_t kl = strlen(fs->key); NSError *e = nil;
        NSString *path = [NSString stringWithFormat:@"%@/%.*s_bf.metallib", msl_dir_at(fs->msl_lib), (int)(kl > 2 ? kl - 2 : kl), fs->key];
        fs->bflib = lib_from_file(path, &e); fs->bflib_state = fs->bflib ? 1 : 2;
        if (!fs->bflib) MLOG("[RED] failed to load the readable-tile version %s: %s", path.UTF8String, e.localizedDescription.UTF8String);
    }
    id<MTLLibrary> lib = fs->bflib;
    if (!lib) { os_unfair_lock_unlock(&g_bf_fn_lock); return nil; }
    MTLFunctionConstantValues *cv = [MTLFunctionConstantValues new];
    for (int i = 0; i < nfc; i++) fc_set_int(cv, (NSUInteger)i, fx[i]);
    for (int q = 0; q < 8; q++) fc_set_bool(cv, 32u + (NSUInteger)q, (fbmask >> q & 1) != 0);
    for (int j = 0; j < fs->rf.nfo && fs->rf.bf; j++) for (int q = 0; q < 8; q++) fc_set_bool(cv, 64u + 8u * (NSUInteger)j + (NSUInteger)q, lmap[q] == fs->rf.bf->fo_color[j]);
    fc_set_mwa(cv, [lib newFunctionWithName:@"main0_f"].functionConstantsDictionary);
    NSError *e = nil; id<MTLFunction> f = fn4_note(sh_dev_fn(lib, @"main0_f", cv, &e), lib, @"main0_f", cv);
    if (!f) MLOG("[RED] readable-tile version specialization failed %s (mask %02x): %s", fs->key, fbmask, e.localizedDescription.UTF8String);
    NvBfFn *s = [NvBfFn new]; s->k = k; s->fn = f;
    if (!fs->bffn) fs->bffn = [NSMutableArray array];
    [fs->bffn addObject:s]; os_unfair_lock_unlock(&g_bf_fn_lock); return f;
}
