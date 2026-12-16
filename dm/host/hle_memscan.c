// A value search over the running game's own data memory, for a front end's "find the number I see and change it" page:
// search every place that holds a value, narrow the places down as the value changes in the game, then write one, hold
// one at a value, or keep it as a cheat line. The front end talks to it in text lines (dm_memscan_command, reached
// through dm_control of hle_control.c); what the lines are is in docs/frontends.md, "Commands to a running game".
// What it reaches, and nothing else:
//   main  the main module's data and bss, [the first page after its code and read-only data, its key page): the pages the
//         loader mapped read + write for the process's lifetime, read directly and written after the graphics layer's
//         dirty tracking was told (dm_guest_write_prepare), as a cheat's data write is
//   heap  the heap as far as the game has opened it right now, read and written under hle_svc.c's memory lock
//         (dm_guest_heap_read / _write), so a SetHeapSize cannot take the span away under a copy
// Never code, read-only data, the host's key page or patch areas, another module, a stack or the host's own memory: an
// address is a region and an offset checked against that region's extent at every access, and a place whose page has
// gone (the heap shrank) is dropped from the search, never read.
// A page the game never touched is skipped (mincore: neither resident nor paged out): reading it would make the kernel
// give the process a zero page for it, and a search over an opened but mostly untouched heap would then charge the game
// gigabytes it never used, which on the iPhone ends the game. Such a page holds zeros nobody wrote, so only a search
// for 0 could have found anything there.
// Values are looked for at offsets that are multiples of their size, as compilers place them.
// The places found are kept with the value each had when it last matched: 16 bytes a place, at most MEMSCAN_KEEP of
// them. A search that finds more keeps none and says how many it found; the next search for a value is then a search
// of all memory again, which can never lose the right place (it matched both), and a comparison with the previous value
// is refused until a search has kept its places.
// Holds: up to HOLD_MAX places written back to their value once per presented frame (dm_memscan_present, from hle_os.c
// dm_guest_frame_tick beside the cheats' pass), until released or the game ends. They are not kept anywhere: a place
// in the heap is only good for this run, and what should last is a cheat in the cheat file.
#include "dm.h"
#include <errno.h>
#include <math.h>
#include <stdatomic.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>
#include <TargetConditionals.h>

#ifdef MEMSCAN_KEEP_TEST
#define MEMSCAN_KEEP ((size_t)8)         // t_memscan.c: a search finds more than is kept
#elif TARGET_OS_IPHONE
#define MEMSCAN_KEEP ((size_t)1 << 20)   // 16 MB at most, beside a game that already fills the app's memory limit
#else
#define MEMSCAN_KEEP ((size_t)1 << 22)
#endif
#define HOLD_MAX 64
#define CHUNK ((size_t)1 << 20)          // bytes read at a time; a multiple of every page size and every value size

enum { K_UNSIGNED, K_SIGNED, K_FLOAT };
typedef struct { const char *name; unsigned size; int kind; } type_t;
static const type_t g_types[] = {
    {"u8", 1, K_UNSIGNED}, {"u16", 2, K_UNSIGNED}, {"u32", 4, K_UNSIGNED}, {"u64", 8, K_UNSIGNED},
    {"i8", 1, K_SIGNED},   {"i16", 2, K_SIGNED},   {"i32", 4, K_SIGNED},   {"i64", 8, K_SIGNED},
    {"f32", 4, K_FLOAT},   {"f64", 8, K_FLOAT},
};
enum { C_EQ, C_NE, C_GT, C_LT, C_INCREASED, C_DECREASED, C_UNCHANGED, C_CHANGED, C_N };
static const char *const g_cmps[C_N] = {"eq", "ne", "gt", "lt", "increased", "decreased", "unchanged", "changed"};
enum { R_MAIN, R_HEAP, R_N };
static const char *const g_regions[R_N] = {"main", "heap"};

typedef struct { uint64_t at; uint64_t val; } place_t;   // at: the region in the top byte, the offset below; val: the value's bytes, zero-extended
#define AT(region, off) ((uint64_t)(region) << 56 | (off))
#define AT_REGION(at) ((int)((at) >> 56))
#define AT_OFF(at) ((at) & (((uint64_t)1 << 56) - 1))

static pthread_mutex_t g_lock = PTHREAD_MUTEX_INITIALIZER;   // the search: its type, its places
static module_t *g_main;            // NULL before dm_memscan_init and after the game's end: every command is refused
static const type_t *g_type;        // the search's type; NULL when there is no search
static place_t *g_place; static size_t g_nplace, g_cap;
static uint64_t g_found;            // what the last search found; more than g_nplace only when it kept none
static int g_over;                  // the last search found more than MEMSCAN_KEEP and kept none

typedef struct { uint64_t at; uint64_t val; unsigned size; const type_t *type; } hold_t;
static pthread_mutex_t g_hold_lock = PTHREAD_MUTEX_INITIALIZER;
static hold_t g_hold[HOLD_MAX];
static _Atomic int g_nhold;         // read without the lock by the per-frame hook: 0 costs one load a frame

// ---------- the two regions ----------

// A region's extent right now, as offsets from its base: 0 when it has none (no heap opened yet)
static int region_range(int region, uint8_t **base, uint64_t *start, uint64_t *end) {
    if (!g_main) return 0;
    if (region == R_MAIN) {
        uint64_t pg = (uint64_t)getpagesize();
        uint64_t rx = (g_main->text_end + pg - 1) & ~(pg - 1);
        uint64_t s = g_main->data_off > rx ? g_main->data_off : rx;
        uint64_t e = g_main->key_page_off < g_main->size ? g_main->key_page_off : g_main->size;
        if (!g_main->base || s >= e) return 0;
        *base = g_main->base; *start = s; *end = e;
        return 1;
    }
    if (region == R_HEAP) {
        uint64_t hb; size_t open; dm_guest_heap_range(&hb, &open);
        if (!hb || !open) return 0;
        *base = (uint8_t *)(uintptr_t)hb; *start = 0; *end = open;
        return 1;
    }
    return 0;
}

// Copy n bytes at a region's offset out: 0, or -1 when any of them lies outside the region now
static int region_read(int region, uint64_t off, void *out, size_t n) {
    uint8_t *base; uint64_t s, e;
    if (!region_range(region, &base, &s, &e) || off < s || off > e || n > e - off) return -1;
    if (region == R_HEAP) return dm_guest_heap_read((uint64_t)(uintptr_t)base + off, out, n) ? -1 : 0;
    memcpy(out, base + off, n);
    return 0;
}

static int region_write(int region, uint64_t off, const void *src, size_t n) {
    uint8_t *base; uint64_t s, e;
    if (!region_range(region, &base, &s, &e) || off < s || off > e || n > e - off) return -1;
    if (region == R_HEAP) return dm_guest_heap_write((uint64_t)(uintptr_t)base + off, src, n) ? -1 : 0;
    dm_guest_write_prepare(base + off, n);
    memcpy(base + off, src, n);
    return 0;
}

// ---------- values ----------

static const type_t *type_named(const char *s) {
    for (size_t i = 0; i < sizeof g_types / sizeof *g_types; i++) if (!strcmp(s, g_types[i].name)) return &g_types[i];
    return NULL;
}
static int cmp_named(const char *s) { for (int i = 0; i < C_N; i++) if (!strcmp(s, g_cmps[i])) return i; return -1; }
static int region_named(const char *s) { for (int i = 0; i < R_N; i++) if (!strcmp(s, g_regions[i])) return i; return -1; }

static uint64_t size_mask(unsigned size) { return size == 8 ? UINT64_MAX : ((uint64_t)1 << (8 * size)) - 1; }
static int64_t as_signed(const type_t *t, uint64_t v) { unsigned sh = 64 - 8 * t->size; return (int64_t)(v << sh) >> sh; }
static double as_float(const type_t *t, uint64_t v) {
    if (t->size == 4) { uint32_t u = (uint32_t)v; float f; memcpy(&f, &u, 4); return f; }
    double d; memcpy(&d, &v, 8); return d;
}

// A value as text into its bytes: 0, or -1 when it is not a number of this type or does not fit it
static int value_parse(const type_t *t, const char *s, uint64_t *out) {
    char *end; errno = 0;
    if (!*s) return -1;
    if (t->kind == K_FLOAT) {
        double d = strtod(s, &end);
        if (*end || isnan(d)) return -1;
        if (t->size == 4) { float f = (float)d; uint32_t u; memcpy(&u, &f, 4); *out = u; } else memcpy(out, &d, 8);
        return 0;
    }
    if (t->kind == K_SIGNED) {
        long long v = strtoll(s, &end, 0);
        if (*end || errno) return -1;
        unsigned bits = 8 * t->size;
        if (bits < 64 && (v < -((long long)1 << (bits - 1)) || v >= ((long long)1 << (bits - 1)))) return -1;
        *out = (uint64_t)v & size_mask(t->size);
        return 0;
    }
    if (*s == '-') return -1;
    unsigned long long v = strtoull(s, &end, 0);
    if (*end || errno || (v & ~size_mask(t->size))) return -1;
    *out = v;
    return 0;
}

static int value_text(const type_t *t, uint64_t v, char *out, size_t cap) {
    if (t->kind == K_FLOAT) return snprintf(out, cap, t->size == 4 ? "%.9g" : "%.17g", as_float(t, v));
    if (t->kind == K_SIGNED) return snprintf(out, cap, "%lld", (long long)as_signed(t, v));
    return snprintf(out, cap, "%llu", (unsigned long long)v);
}

// Whether a value now (a) stands to a reference (b) as cmp asks; tol widens a float's "equal". A NaN matches nothing
static int value_match(const type_t *t, int cmp, uint64_t a, uint64_t b, double tol) {
    int order;   // -1 a < b, 0 equal, 1 a > b
    if (t->kind == K_FLOAT) {
        double x = as_float(t, a), y = as_float(t, b);
        if (isnan(x) || isnan(y)) return 0;
        order = fabs(x - y) <= tol ? 0 : x < y ? -1 : 1;
    } else if (t->kind == K_SIGNED) {
        int64_t x = as_signed(t, a), y = as_signed(t, b);
        order = x < y ? -1 : x > y;
    } else order = a < b ? -1 : a > b;
    switch (cmp) {
        case C_EQ: case C_UNCHANGED: return order == 0;
        case C_NE: case C_CHANGED:   return order != 0;
        case C_GT: case C_INCREASED: return order > 0;
        case C_LT: case C_DECREASED: return order < 0;
        default: return 0;
    }
}

// ---------- the search ----------

static void places_drop(void) { free(g_place); g_place = NULL; g_nplace = g_cap = 0; }

static void search_reset(void) { places_drop(); g_type = NULL; g_found = 0; g_over = 0; }

// One more place found. Past MEMSCAN_KEEP, or when memory for the list is refused, the list is given up and only counted
static void place_found(int region, uint64_t off, uint64_t val) {
    g_found++;
    if (g_over) return;
    if (g_nplace == g_cap) {
        size_t cap = g_cap ? g_cap * 2 : 8;
        place_t *grown = g_nplace < MEMSCAN_KEEP ? realloc(g_place, (cap > MEMSCAN_KEEP ? MEMSCAN_KEEP : cap) * sizeof *grown) : NULL;
        if (!grown) { places_drop(); g_over = 1; return; }
        g_place = grown; g_cap = cap > MEMSCAN_KEEP ? MEMSCAN_KEEP : cap;
    }
    g_place[g_nplace++] = (place_t){AT(region, off), val};
}

// Search one region whole. read counts the bytes looked at, skipped the bytes of pages the game never touched
static void search_region(int region, const type_t *t, int cmp, uint64_t want, double tol, uint8_t *buf, uint64_t *read, uint64_t *skipped) {
    uint8_t *base; uint64_t start, end;
    if (!region_range(region, &base, &start, &end)) return;
    size_t pg = (size_t)getpagesize();
    unsigned size = t->size;
    int plain = cmp == C_EQ && t->kind != K_FLOAT;   // the usual first search: the bytes themselves are compared
    char vec[CHUNK / 4096];
    for (uint64_t c0 = start & ~(uint64_t)(CHUNK - 1); c0 < end; c0 += CHUNK) {
        uint64_t lo = c0 > start ? c0 : start, hi = c0 + CHUNK < end ? c0 + CHUNK : end;
        lo = (lo + size - 1) & ~(uint64_t)(size - 1);
        if (lo + size > hi) continue;
        uint64_t p0 = lo & ~(uint64_t)(pg - 1), p1 = (hi + pg - 1) & ~(uint64_t)(pg - 1);
        int known = !mincore(base + p0, (size_t)(p1 - p0), vec);
        for (uint64_t p = p0; p < p1; ) {   // runs of touched pages: only those are read, so the search never makes the kernel back a page for the game
            uint64_t q = p;
            int touched = !known || (vec[(p - p0) / pg] & (MINCORE_INCORE | MINCORE_PAGED_OUT)) != 0;
            while (q < p1 && touched == (!known || (vec[(q - p0) / pg] & (MINCORE_INCORE | MINCORE_PAGED_OUT)) != 0)) q += pg;
            uint64_t a = p > lo ? p : lo, b = q < hi ? q : hi;
            p = q;
            if (a >= b) continue;
            if (!touched) { *skipped += b - a; continue; }
            if (region_read(region, a, buf, (size_t)(b - a))) continue;   // the heap shrank meanwhile: nothing of the game's is there now
            *read += b - a;
            // one loop per value size, so each load is a plain load of that size and not a call
#define SEARCH(T) for (uint64_t off = a; off + sizeof(T) <= b; off += sizeof(T)) { \
                T x; memcpy(&x, buf + (off - a), sizeof x); \
                if (plain ? x == (T)want : value_match(t, cmp, x, want, tol)) place_found(region, off, x); \
            }
            switch (size) {
                case 1: SEARCH(uint8_t) break;
                case 2: SEARCH(uint16_t) break;
                case 4: SEARCH(uint32_t) break;
                default: SEARCH(uint64_t) break;
            }
#undef SEARCH
        }
    }
}

static int search_all(const type_t *t, int cmp, uint64_t want, double tol, uint64_t *read, uint64_t *skipped) {
    uint8_t *buf = malloc(CHUNK);
    if (!buf) return -1;
    places_drop(); g_found = 0; g_over = 0; g_type = t;
    for (int r = 0; r < R_N; r++) search_region(r, t, cmp, want, tol, buf, read, skipped);
    free(buf);
    return 0;
}

// Keep the places whose value now stands to the reference as cmp asks: the typed value, or (relative) the value the
// place had when it last matched. A place that can no longer be read is dropped
static void search_narrow(int cmp, uint64_t want, double tol, uint64_t *read) {
    const type_t *t = g_type;
    int relative = cmp >= C_INCREASED;
    size_t kept = 0;
    for (size_t i = 0; i < g_nplace; i++) {
        place_t p = g_place[i]; uint64_t v = 0;
        if (region_read(AT_REGION(p.at), AT_OFF(p.at), &v, t->size)) continue;
        *read += t->size;
        if (!value_match(t, cmp, v, relative ? p.val : want, relative ? 0 : tol)) continue;
        g_place[kept++] = (place_t){p.at, v};
    }
    g_nplace = kept; g_found = kept;
}

// ---------- the commands ----------

typedef struct { char *p; size_t cap, n; int full; } out_t;
__attribute__((format(printf, 2, 3))) static void out(out_t *o, const char *fmt, ...) {
    va_list ap; va_start(ap, fmt);
    int k = vsnprintf(o->p + o->n, o->cap - o->n, fmt, ap);
    va_end(ap);
    if (k < 0 || (size_t)k >= o->cap - o->n) { o->full = 1; o->p[o->n] = 0; } else o->n += (size_t)k;
}

static int offset_parse(const char *s, uint64_t *off) {
    char *end; errno = 0;
    if (!*s || *s == '-') return -1;
    unsigned long long v = strtoull(s, &end, 16);
    if (*end || errno || v >> 56) return -1;
    *off = v;
    return 0;
}

static int tol_parse(const char *s, double *tol) {
    char *end; double d = strtod(s, &end);
    if (!*s || *end || !(d >= 0) || isinf(d)) return -1;
    *tol = d;
    return 0;
}

// scan first <type> <cmp> <value> [<tolerance>]   a new search of all memory; cmp is eq, ne, gt or lt
// scan next <cmp> [<value> [<tolerance>]]         narrow the search: eq, ne, gt, lt against a value, or increased, decreased,
//                                                 unchanged, changed against each place's value at its last match
// both answer: ok <found> <kept> <bytes read> <bytes skipped>
static void cmd_scan_search(int first, int argc, char **argv, out_t *o) {
    const type_t *t = g_type; int a = 0;
    if (first) {
        if (argc < 3 || !(t = type_named(argv[a++]))) { out(o, "err usage\n"); return; }
    } else if (!t) { out(o, "err no-search\n"); return; }
    int cmp = a < argc ? cmp_named(argv[a++]) : -1;
    int relative = cmp >= C_INCREASED;
    uint64_t want = 0; double tol = 0;
    if (cmp < 0 || (first && relative) || (relative ? a != argc : a >= argc)) { out(o, "err usage\n"); return; }
    if (!relative) {
        if (value_parse(t, argv[a++], &want)) { out(o, "err value\n"); return; }
        if (a < argc && tol_parse(argv[a++], &tol)) { out(o, "err value\n"); return; }
        if (a != argc) { out(o, "err usage\n"); return; }
    }
    uint64_t read = 0, skipped = 0;
    if (first || g_over) {
        if (relative) { out(o, "err too-many\n"); return; }
        if (search_all(t, cmp, want, tol, &read, &skipped)) { search_reset(); out(o, "err memory\n"); return; }
    } else search_narrow(cmp, want, tol, &read);
    out(o, "ok %llu %zu %llu %llu\n", (unsigned long long)g_found, g_nplace, (unsigned long long)read, (unsigned long long)skipped);
}

// scan list <first> <count>: ok <n>, then n lines "<region> <offset, hex> <value at its last match> <value now, or ?>"
static void cmd_scan_list(int argc, char **argv, out_t *o) {
    if (argc != 2) { out(o, "err usage\n"); return; }
    if (!g_type) { out(o, "err no-search\n"); return; }
    size_t from = strtoul(argv[0], NULL, 10), count = strtoul(argv[1], NULL, 10);
    if (from > g_nplace) from = g_nplace;
    if (count > g_nplace - from) count = g_nplace - from;
    out(o, "ok %zu\n", count);
    for (size_t i = from; i < from + count && !o->full; i++) {
        place_t p = g_place[i]; uint64_t v = 0; char was[40], now[40] = "?";
        value_text(g_type, p.val, was, sizeof was);
        if (!region_read(AT_REGION(p.at), AT_OFF(p.at), &v, g_type->size)) value_text(g_type, v, now, sizeof now);
        out(o, "%s %llx %s %s\n", g_regions[AT_REGION(p.at)], (unsigned long long)AT_OFF(p.at), was, now);
    }
}

static void cmd_scan(int argc, char **argv, out_t *o) {
    if (argc < 1) { out(o, "err usage\n"); return; }
    pthread_mutex_lock(&g_lock);
    if (!strcmp(argv[0], "first")) cmd_scan_search(1, argc - 1, argv + 1, o);
    else if (!strcmp(argv[0], "next")) cmd_scan_search(0, argc - 1, argv + 1, o);
    else if (!strcmp(argv[0], "list")) cmd_scan_list(argc - 1, argv + 1, o);
    else if (!strcmp(argv[0], "reset") && argc == 1) { search_reset(); out(o, "ok\n"); }
    else if (!strcmp(argv[0], "state") && argc == 1) {   // ok <type, or none> <found> <kept>: a page opened again shows the search it left
        out(o, "ok %s %llu %zu\n", g_type ? g_type->name : "none", (unsigned long long)g_found, g_nplace);
    } else out(o, "err usage\n");
    pthread_mutex_unlock(&g_lock);
}

// The <type> <region> <offset> <value> of write and hold: 0, or the answer is already in o
static int place_args(int argc, char **argv, int with_value, const type_t **t, uint64_t *at, uint64_t *val, out_t *o) {
    int region; uint64_t off;
    if (argc != (with_value ? 4 : 3) || !(*t = type_named(argv[0])) || (region = region_named(argv[1])) < 0 || offset_parse(argv[2], &off)) { out(o, "err usage\n"); return -1; }
    if (with_value && value_parse(*t, argv[3], val)) { out(o, "err value\n"); return -1; }
    *at = AT(region, off);
    return 0;
}

// write <type> <region> <offset> <value>: once. err place when the place is not the game's data now
static void cmd_write(int argc, char **argv, out_t *o) {
    const type_t *t; uint64_t at, val = 0;
    if (place_args(argc, argv, 1, &t, &at, &val, o)) return;
    out(o, region_write(AT_REGION(at), AT_OFF(at), &val, t->size) ? "err place\n" : "ok\n");
}

// read <type> <region> <offset>: ok <value>
static void cmd_read(int argc, char **argv, out_t *o) {
    const type_t *t; uint64_t at, val = 0; char text[40];
    if (place_args(argc, argv, 0, &t, &at, &val, o)) return;
    if (region_read(AT_REGION(at), AT_OFF(at), &val, t->size)) { out(o, "err place\n"); return; }
    value_text(t, val, text, sizeof text);
    out(o, "ok %s\n", text);
}

// hold <type> <region> <offset> <value>: written now and at every presented frame; a place already held takes the new
// type and value. release <region> <offset>, release all. holds: ok <n>, then "<type> <region> <offset> <value>" each
static void cmd_hold(int argc, char **argv, out_t *o) {
    const type_t *t; uint64_t at, val = 0;
    if (place_args(argc, argv, 1, &t, &at, &val, o)) return;
    if (region_write(AT_REGION(at), AT_OFF(at), &val, t->size)) { out(o, "err place\n"); return; }
    pthread_mutex_lock(&g_hold_lock);
    int n = atomic_load(&g_nhold), i = 0;
    while (i < n && g_hold[i].at != at) i++;
    if (i == HOLD_MAX) out(o, "err full\n");
    else {
        g_hold[i] = (hold_t){at, val, t->size, t};
        if (i == n) atomic_store(&g_nhold, n + 1);
        out(o, "ok\n");
    }
    pthread_mutex_unlock(&g_hold_lock);
}

static void cmd_release(int argc, char **argv, out_t *o) {
    int region; uint64_t off;
    pthread_mutex_lock(&g_hold_lock);
    int n = atomic_load(&g_nhold);
    if (argc == 1 && !strcmp(argv[0], "all")) { atomic_store(&g_nhold, 0); out(o, "ok\n"); }
    else if (argc == 2 && (region = region_named(argv[0])) >= 0 && !offset_parse(argv[1], &off)) {
        for (int i = 0; i < n; i++) if (g_hold[i].at == AT(region, off)) { g_hold[i] = g_hold[n - 1]; atomic_store(&g_nhold, n - 1); break; }
        out(o, "ok\n");
    } else out(o, "err usage\n");
    pthread_mutex_unlock(&g_hold_lock);
}

static void cmd_holds(out_t *o) {
    pthread_mutex_lock(&g_hold_lock);
    int n = atomic_load(&g_nhold);
    out(o, "ok %d\n", n);
    for (int i = 0; i < n; i++) {
        char text[40]; value_text(g_hold[i].type, g_hold[i].val, text, sizeof text);
        out(o, "%s %s %llx %s\n", g_hold[i].type->name, g_regions[AT_REGION(g_hold[i].at)], (unsigned long long)AT_OFF(g_hold[i].at), text);
    }
    pthread_mutex_unlock(&g_hold_lock);
}

// One command of the value search, its words already split: the answer, "ok …" or "err <why>", goes to reply. Returns
// 1 when the first word is one of this file's, 0 when it is not (reply untouched), -1 when reply was too small
int dm_memscan_command(int argc, char **argv, char *reply, size_t cap) {
    static const char *const mine[] = {"scan", "read", "write", "hold", "release", "holds"};
    int known = 0;
    for (size_t i = 0; argc && i < sizeof mine / sizeof *mine; i++) known |= !strcmp(argv[0], mine[i]);
    if (!known) return 0;
    out_t o = {reply, cap, 0, 0};
    if (!cap) return -1;
    reply[0] = 0;
    if (!g_main || dm_dormant()) out(&o, "err no-game\n");
    else if (!strcmp(argv[0], "scan")) cmd_scan(argc - 1, argv + 1, &o);
    else if (!strcmp(argv[0], "read")) cmd_read(argc - 1, argv + 1, &o);
    else if (!strcmp(argv[0], "write")) cmd_write(argc - 1, argv + 1, &o);
    else if (!strcmp(argv[0], "hold")) cmd_hold(argc - 1, argv + 1, &o);
    else if (!strcmp(argv[0], "release")) cmd_release(argc - 1, argv + 1, &o);
    else cmd_holds(&o);
    return o.full ? -1 : 1;
}

// Once per presented frame: the held places take their values again. A place that is not the game's data any more
// (the heap shrank) is skipped and stays held: it counts again when the heap is back
void dm_memscan_present(void) {
    if (!atomic_load_explicit(&g_nhold, memory_order_relaxed)) return;
    if (pthread_mutex_trylock(&g_hold_lock)) return;   // a command is changing the list: this frame's pass is the next one's
    int n = atomic_load(&g_nhold);
    for (int i = 0; i < n; i++) region_write(AT_REGION(g_hold[i].at), AT_OFF(g_hold[i].at), &g_hold[i].val, g_hold[i].size);
    pthread_mutex_unlock(&g_hold_lock);
}

// The game's end: nothing is held or searched any more, and every later command answers err no-game
static void memscan_end(void) {
    pthread_mutex_lock(&g_hold_lock); atomic_store(&g_nhold, 0); pthread_mutex_unlock(&g_hold_lock);
    pthread_mutex_lock(&g_lock); search_reset(); g_main = NULL; pthread_mutex_unlock(&g_lock);
}

// After the modules are loaded (main.c, beside dm_cheats_init): from here on the commands have a game to look at
void dm_memscan_init(void) {
    pthread_mutex_lock(&g_lock);
    for (int i = 0; i < g_nmod; i++) if (!strcmp(g_mod[i].name, "main") && !g_mod[i].nro) { g_main = &g_mod[i]; break; }
    pthread_mutex_unlock(&g_lock);
    if (g_main) dm_end_on(DM_END_STOP, "the value search", memscan_end);
}
