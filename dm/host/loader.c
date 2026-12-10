// Multi-module loading (playing the role of Horizon's rtld): mapping, claiming thread slots, gate registration, cross-module relocation, take-over by name, segment permissions.
// The code area (original text and patch area) is set to read-only+execute as soon as it is copied in, and from then on the loader only writes data: on iOS these two blocks must be embedded as is as signed code segments.
#include "dm.h"
#include <TargetConditionals.h>
#include <fcntl.h>
#include <errno.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>
#include <limits.h>
#include <dlfcn.h>
#include "hle.h"
#include "../gfx/nvn/nvn_fstep.h"   // the state page's target and tick unit (FSTEP_UNIT_OFF, nvn_fstep_target_put)
#if TARGET_OS_IPHONE
#include <mach/mach.h>
#endif

module_t *g_mod;
int g_nmod;
// Stable module addresses live in g_mod; lookup order follows activation, including unload/reload.
static module_t **g_loaded; static int g_nloaded, g_mod_capacity;
static pthread_rwlock_t g_modules_mu = PTHREAD_RWLOCK_INITIALIZER;
pthread_key_t g_key18, g_keytls, g_keytlr, g_keygate;
enum { KEY_K18, KEY_KTLS, KEY_KTLR, KEY_KGATE, KEY_N };

uint64_t resolve_import(module_t *m, const char *name);
int hle_implements(const char *name);
void gate_register(uint64_t ret_addr, const char *kind, int arg, uint64_t orig);

static pthread_key_t key_value(unsigned i) {
    switch (i) {
    case KEY_K18: return g_key18; case KEY_KTLS: return g_keytls; case KEY_KTLR: return g_keytlr;
    default: return g_keygate;
    }
}
static void create_keys(void) {
    if (pthread_key_create(&g_key18, NULL) || pthread_key_create(&g_keytls, NULL) ||
        pthread_key_create(&g_keytlr, NULL) || pthread_key_create(&g_keygate, NULL)) die("cannot create the host key");
    LOG("key numbers K18=%lu KTLS=%lu KTLR=%lu KGATE=%lu", g_key18, g_keytls, g_keytlr, g_keygate);
}

// K slot check: the pthread TSD layout is fixed, slot = tpidrro_el0 + 8*key
static void tsd_check(void) {
    pthread_setspecific(g_key18, (void *)0x1234);
    uint64_t base; __asm__ volatile("mrs %0, tpidrro_el0" : "=r"(base));
    uint64_t off = *(uint64_t *)(g_mod[0].base + g_mod[0].key_page_off + g_mod[0].key_idx[KEY_K18] * 8);
    if (((uint64_t *)(base & ~7ull))[off / 8] != 0x1234) die("TSD layout mismatch");
    pthread_setspecific(g_key18, 0);
}

static void build_symhash(module_t *m);
static void parse_dynamic(module_t *m) {
    uint32_t mod0 = *(uint32_t *)(m->base + 4);
    if (memcmp(m->base + mod0, "MOD0", 4)) die("%s: no MOD0", m->name);
    int64_t bss_end = mod0 + (int64_t)*(const int32_t *)(m->base + mod0 + 12);
    if (bss_end > 0 && (uint64_t)bss_end <= m->key_page_off)
        m->guest_size = ((uint64_t)bss_end + 0xfff) & ~0xfffull;
    m->dyn = (const Elf64_Dyn *)(m->base + mod0 + *(int32_t *)(m->base + mod0 + 4));
    for (const Elf64_Dyn *d = m->dyn; d->d_tag; d++) switch (d->d_tag) {
        case DT_SYMTAB: m->symtab = (const Elf64_Sym *)(m->base + d->d_un.d_ptr); break;
        case DT_STRTAB: m->strtab = (const char *)(m->base + d->d_un.d_ptr); break;
        case DT_INIT: m->init = d->d_un.d_ptr; break;
        case DT_FINI: m->fini = d->d_un.d_ptr; break;
        case DT_INIT_ARRAY: m->init_array = d->d_un.d_ptr; break;
        case DT_INIT_ARRAYSZ: m->init_arraysz = d->d_un.d_val; break;
    }
    m->nsym = (unsigned)(((const uint8_t *)m->strtab - (const uint8_t *)m->symtab) / sizeof(Elf64_Sym));
    build_symhash(m);
}

static const Elf64_Sym *module_sym_linear(module_t *m, const char *name) {
    for (unsigned i = 1; i < m->nsym; i++) {
        const Elf64_Sym *s = &m->symtab[i];
        if (s->st_shndx && !strcmp(m->strtab + s->st_name, name)) return s;
    }
    return NULL;
}
// Symbol name hash table: inserted in ascending index order, not overwritten if the same name is already there ⇒ lookup results are identical, entry by entry, to a linear scan (the first defined symbol with that name).
// Of the 91–99 ms of ① host loading, relocation + forced take-over took 77–86 ms, mainly because every by-name relocation scanned the symbol tables of two modules linearly
static uint32_t sym_hash(const char *s) { uint32_t h = 2166136261u; while (*s) h = (h ^ (uint8_t)*s++) * 16777619u; return h; }
static void build_symhash(module_t *m) {
    unsigned cap = 16; while (cap < m->nsym * 2) cap <<= 1;
    m->symh = calloc(cap, sizeof *m->symh); m->symh_mask = cap - 1;
    for (unsigned i = 1; i < m->nsym; i++) {
        const Elf64_Sym *s = &m->symtab[i]; if (!s->st_shndx) continue;
        const char *nm = m->strtab + s->st_name;
        for (unsigned j = sym_hash(nm) & m->symh_mask;; j = (j + 1) & m->symh_mask) {
            if (!m->symh[j]) { m->symh[j] = i; break; }
            if (!strcmp(m->strtab + m->symtab[m->symh[j]].st_name, nm)) break;   // The same name already exists with a smaller index: keep that one
        }
    }
}
static unsigned long g_symchk_n, g_symchk_bad;
static const Elf64_Sym *module_find_sym(module_t *m, const char *name) {
    if (!m->symh) return module_sym_linear(m, name);
    const Elf64_Sym *r = NULL;
    for (unsigned j = sym_hash(name) & m->symh_mask; m->symh[j]; j = (j + 1) & m->symh_mask) {
        const Elf64_Sym *s = &m->symtab[m->symh[j]];
        if (!strcmp(m->strtab + s->st_name, name)) { r = s; break; }
    }
    static int chk = -1; if (chk < 0) chk = getenv("DM_SYMCHECK") != NULL;
    if (chk) { const Elf64_Sym *l = module_sym_linear(m, name); g_symchk_n++;
               if (l != r) { g_symchk_bad++; LOG("[RED] DM_SYMCHECK: %s in %s hash %p ≠ linear %p", name, m->name, (const void *)r, (const void *)l); } }
    return r;
}
void *module_sym(module_t *m, const char *name) {
    const Elf64_Sym *s = module_find_sym(m, name);
    return s ? m->base + s->st_value : NULL;
}
static const Elf64_Sym *module_find_export(module_t *m, const char *name) {
    const Elf64_Sym *s = module_find_sym(m, name);
    if (!s || ELF64_ST_BIND(s->st_info) != STB_LOCAL) return s;
    // The general index keeps the first definition. A local definition with the same name cannot hide a later export.
    for (s++; s < m->symtab + m->nsym; s++)
        if (s->st_shndx && ELF64_ST_BIND(s->st_info) != STB_LOCAL && !strcmp(m->strtab + s->st_name, name)) return s;
    return NULL;
}
static void *loaded_sym(const char *name) {   // caller holds g_modules_mu, or is doing startup relocation before guest threads run
    for (int i = 0; i < g_nloaded; i++) { void *p = module_sym(g_loaded[i], name); if (p) return p; }
    return NULL;
}
void *guest_sym(const char *name) {
    pthread_rwlock_rdlock(&g_modules_mu); void *p = loaded_sym(name); pthread_rwlock_unlock(&g_modules_mu);
    return p;
}
void *guest_next_sym(const void *caller, const char *name) {
    void *symbol = NULL;
    pthread_rwlock_rdlock(&g_modules_mu);
    module_t *from = module_of(caller);
    int i = 0;
    while (i < g_nloaded && g_loaded[i] != from) i++;
    // Horizon walks auto-loaded modules followed by manually loaded ones, starting after the caller's module.
    for (int next = i + 1; next < g_nloaded; next++) {
        module_t *m = g_loaded[next];
        const Elf64_Sym *s = module_find_export(m, name);
        if (s) { symbol = m->base + s->st_value; break; }
    }
    pthread_rwlock_unlock(&g_modules_mu);
    return symbol;
}
void *guest_module_sym(uintptr_t base, const char *name) {
    void *symbol = NULL;
    pthread_rwlock_rdlock(&g_modules_mu);
    for (int i = 0; i < g_nloaded; ++i) {
        module_t *m = g_loaded[i];
        if ((uintptr_t)m->base == base) { symbol = module_sym(m, name); break; }
    }
    pthread_rwlock_unlock(&g_modules_mu);
    return symbol;
}
// For modules with the patch area before the base (patch_off < 0) addresses in the patch area count too, as for modules whose patch area follows the image (crash reports, the GC pause's "in guest code" test)
module_t *module_of(const void *p) {
    for (int i = 0; i < g_nmod; i++) {
        const uint8_t *b = g_mod[i].base;
        if ((const uint8_t *)p >= b && (const uint8_t *)p < b + g_mod[i].size) return &g_mod[i];
        if (g_mod[i].patch_off < 0 && (const uint8_t *)p >= b + g_mod[i].patch_off && (const uint8_t *)p < b + g_mod[i].patch_off + g_mod[i].patch_len) return &g_mod[i];
    }
    return NULL;
}

// Whether main imports a symbol whose name starts with prefix (an undefined dynamic symbol: one main calls but another module defines), for behaviour that follows what the game uses
// The NROs count too, loaded or not: main may be only a boot stub that loads the game's code as an NRO (Mario Tennis Fever), and a Source engine game's modules are NROs
int dm_game_imports(const char *prefix) {
    size_t n = strlen(prefix);
    for (int i = 0; i < g_nmod; i++) if (g_mod[i].nro || !strcmp(g_mod[i].name, "main")) {
        module_t *m = &g_mod[i];
        for (unsigned k = 1; k < m->nsym; k++) if (!m->symtab[k].st_shndx && !strncmp(m->strtab + m->symtab[k].st_name, prefix, n)) return 1;
    }
    return 0;
}

// Modules that may hold Nintendo's SDK: sdk first, then subsdk0, subsdk1, ... in numerical order.
// Most games ship an sdk module; some (such as 30XX) ship only subsdk modules with the SDK in subsdk0.
static int subsdk_index(const char *name) {
    if (strncmp(name, "subsdk", 6) || !name[6]) return -1;
    for (const char *p = name + 6; *p; p++) if (*p < '0' || *p > '9') return -1;
    return atoi(name + 6);
}
int dm_sdk_modules(module_t **out, int max) {
    int n = 0;
    for (int i = 0; i < g_nmod && n < max; i++) if (!strcmp(g_mod[i].name, "sdk")) out[n++] = &g_mod[i];
    int first_sub = n;
    for (int i = 0; i < g_nmod && n < max; i++) {
        int idx = subsdk_index(g_mod[i].name);
        if (idx < 0) continue;
        int pos = n++;
        while (pos > first_sub && subsdk_index(out[pos - 1]->name) > idx) { out[pos] = out[pos - 1]; pos--; }
        out[pos] = &g_mod[i];
    }
    return n;
}

// SDK major version, from the version string the SDK's libraries keep in the SDK modules' read-only data ("NintendoSDK_nnSdk-10_4_0"; SDK 12 spells it NintendoSdk_;
// Switch 2 SDKs name a variant first: "NintendoSdk_nnSdk-Generic_20_5_19", Donkey Kong Bananza).
// Behaviour that follows the SDK version is decided by it (the NVN API version, the shared-font layout), not by the game profile. 0 = no SDK module or no version string
int dm_sdk_major(void) {
    static int major = -1;
    if (major >= 0) return major;
    major = 0;
    module_t *ms[16]; int nms = dm_sdk_modules(ms, 16);
    for (int i = 0; i < nms && !major; i++) {
        const char *b = (const char *)ms[i]->base + ms[i]->ro_off, *e = (const char *)ms[i]->base + ms[i]->key_page_off;   // read-only data, data and bss
        for (const char *p = b; (p = memmem(p, (size_t)(e - p), "_nnSdk-", 7)); p += 7) {
            if (p - b < 11 || strncasecmp(p - 11, "NintendoSDK", 11)) continue;
            const char *v = p + 7;
            while (v < e && ((*v >= 'A' && *v <= 'Z') || (*v >= 'a' && *v <= 'z'))) v++;   // a variant name ("Generic") and its '_'
            if (v > p + 7 && v < e && *v == '_') v++;
            if (v < e && *v >= '0' && *v <= '9') { major = atoi(v); LOG("sdk: NintendoSDK nnSdk-%.20s (major %d, in %s)", p + 7, major, ms[i]->name); break; }
        }
    }
    if (!major) LOG("[RED] sdk: no SDK version string in the SDK modules; SDK-dependent behaviour takes the newer SDKs' side");
    return major;
}

// Whether an SDK module was built for the Switch 2 ("Ounce"): its file system access log line names the build spec ("FS_ACCESS: { sdk_version: 20.5.19, spec: Ounce }";
// Switch 1 SDKs say "spec: NX"). The Switch 2's NVN (NVN2) reports another API version (hle_nvn.c nvn_api)
int dm_sdk_ounce(void) {
    static int ounce = -1;
    if (ounce >= 0) return ounce;
    ounce = 0;
    module_t *ms[16]; int nms = dm_sdk_modules(ms, 16);
    for (int i = 0; i < nms && !ounce; i++) {
        const char *b = (const char *)ms[i]->base + ms[i]->ro_off, *e = (const char *)ms[i]->base + ms[i]->key_page_off;
        if (memmem(b, (size_t)(e - b), "spec: Ounce", 11)) ounce = 1;
    }
    if (ounce) LOG("sdk: built for the Switch 2 (spec: Ounce)");
    return ounce;
}

// NVN 53's device-info switch in SDK 5.4.0 uses signed word offsets from its table. Case 0 returns the 53 set before the dispatch; case 1 sets the minor and branches to the same epilogue.
// Read both cases from the mapped SDK without calling its driver. Fall back when the compiler laid the switch out differently.
int dm_sdk_nvn1_minor(void) {
    module_t *ms[16]; int nms = dm_sdk_modules(ms, 16);
    for (int i = 0; i < nms; i++) {
        const module_t *m = ms[i];
        const uint32_t *text = (const uint32_t *)m->base;
        int minor = -1;
        for (size_t p = 0; p + 5 < m->text_end / 4; p++) {
            const uint32_t *w = text + p;
            if (w[4] != 0x528006a0 || w[5] != 0xd61f0100 ||    // mov w0, #53; br x8
                (w[0] & 0x9f00001f) != 0x90000009 || (w[1] & 0xffc003ff) != 0x91000129 ||   // adrp/add x9, table
                w[2] != 0xb8a87928 || w[3] != 0x8b090108) continue;   // ldrsw x8,[x9,x8,lsl #2]; add x8,x8,x9
            int64_t page = ((w[0] >> 29) & 3) | (((w[0] >> 5) & 0x7ffff) << 2);
            if (page & 0x100000) page -= 0x200000;
            int64_t table = (int64_t)((p * 4) & ~0xfffull) + page * 4096 + ((w[1] >> 10) & 0xfff);
            if (table < (int64_t)m->ro_off || table + 8 > (int64_t)m->data_off || (table & 3)) continue;
            int32_t offsets[2];
            memcpy(offsets, m->base + table, sizeof offsets);
            int64_t major_pc = table + offsets[0], minor_pc = table + offsets[1];
            int64_t dispatch_end = (int64_t)(p + 6) * 4;
            if (major_pc < dispatch_end || minor_pc < dispatch_end || (major_pc & 3) || (minor_pc & 3) ||
                major_pc + 16 > (int64_t)m->text_end || minor_pc + 8 > (int64_t)m->text_end) continue;
            const uint32_t *a = text + major_pc / 4, *b = text + minor_pc / 4;
            if (a[0] != 0xa9427bfd || a[1] != 0xa9414ff4 || a[2] != 0x9100c3ff || a[3] != 0xd65f03c0 ||
                (b[0] & 0xffe0001f) != 0x52800000 || (b[1] & 0xfc000000) != 0x14000000) continue;
            int64_t branch = b[1] & 0x03ffffff;
            if (branch & 0x02000000) branch -= 0x04000000;
            if (minor_pc + 4 + branch * 4 != major_pc) continue;
            if (minor >= 0) return -1;
            minor = (int)((b[0] >> 5) & 0xffff);
        }
        if (minor >= 0) return minor;
    }
    return -1;
}

// The constants NVN2's own nvnDeviceGetInteger answers: the driver is compiled into the game's sdk, and its API and GPU code versions move with the SDK (20.5.19: API 231.30, GPU code minor 17;
// 21.4.4: 231.39 and 20). Games check them: Splatoon Raiders requires minor >= 39 and otherwise creates no graphics system (main+0x31b86b0). The driver's switch over the items loads w0 with the
// major first, then jumps through a byte table: mov w0, #231 / adr / adrp + add (the table) / ldrb / add, lsl #2 / br, with cmp wN, #<last item> before it. A case that is a constant is mov w0, #v; b.
// Returns 1 with *out set when item has such a case; 0 for a case that reads something else (most items go through the driver's table lookup or read the GPU's description), or no such switch
int dm_sdk_nvn2_item(unsigned item, int *out) {
    static const uint8_t *table; static const uint32_t *cases; static unsigned last; static int found = -1;
    if (found < 0) {
        found = 0;
        module_t *ms[16]; int nms = dm_sdk_modules(ms, 16);
        for (int i = 0; i < nms && !found; i++) {
            const uint32_t *t = (const uint32_t *)ms[i]->base; size_t n = ms[i]->ro_off / 4;
            for (size_t p = 8; p + 9 < n && !found; p++) if (t[p] == 0x52801CE0) {   // mov w0, #231
                const uint8_t *tb = NULL; const uint32_t *adr = NULL; int lim = -1, ldrb = 0, br = 0;
                for (size_t q = p - 8; q <= p + 8; q++) {
                    uint32_t w = t[q];
                    if ((w & 0xFFC0001F) == 0x7100001F) lim = (w >> 10) & 0xFFF;   // cmp wN, #imm
                    else if ((w & 0x9F000000) == 0x90000000 && (t[q + 1] & 0xFFC00000) == 0x91000000) {   // adrp + add
                        int64_t pg = (int64_t)(((w >> 3) & 0x1FFFFC) | ((w >> 29) & 3)); if (pg & 0x100000) pg -= 0x200000;
                        tb = (const uint8_t *)(((uintptr_t)&t[q] & ~(uintptr_t)0xFFF) + (uintptr_t)(pg * 4096) + ((t[q + 1] >> 10) & 0xFFF));
                    } else if ((w & 0x9F000000) == 0x10000000) {   // adr
                        int64_t off = (int64_t)(((w >> 3) & 0x1FFFFC) | ((w >> 29) & 3)); if (off & 0x100000) off -= 0x200000;
                        adr = (const uint32_t *)((const char *)&t[q] + off);
                    } else if ((w & 0xFFE0FC00) == 0x38606800) ldrb = 1;   // ldrb wK, [xT, xI]
                    else if ((w & 0xFFFFFC1F) == 0xD61F0000) br = 1;       // br
                }
                if (!tb || !adr || lim <= 1 || !ldrb || !br) continue;
                const char *ro = (const char *)ms[i]->base + ms[i]->ro_off, *ro_end = (const char *)ms[i]->base + ms[i]->key_page_off;
                if ((const char *)tb < ro || (const char *)tb + lim >= ro_end) continue;
                table = tb; cases = adr; last = (unsigned)lim; found = 1;
            }
        }
        if (dm_sdk_ounce() && !found) LOG("[RED] sdk: NVN2's nvnDeviceGetInteger switch not found; the device answers the newest versions known");
    }
    if (!found || item > last) return 0;
    const uint32_t *c = cases + table[item];
    if ((c[0] & 0xFFE0001F) != 0x52800000 || (c[1] & 0xFC000000) != 0x14000000) return 0;   // mov w0, #imm16; b
    *out = (int)((c[0] >> 5) & 0xFFFF);
    return 1;
}

// Decode ShowKeyboardArg.workBuf's byte offset from one of the SDK's initial-text helpers (SetInitialText / SetInitialTextUtf8).
// Both functions write initialStringOffset (+0x3c0) and initialStringLength (+0x3c4) through the same ShowKeyboardArg* register,
// then load workBuf with a 64-bit unsigned-offset LDR from that register at an offset >= 0x3c8 (verified across 162 SDK binaries,
// SDK 1.3.1–22.2.8: +0x3e0 on SDK 1, +0x400 on SDK 3–5, +0x4d0 on SDK 6–16, +0x518 on SDK 18–22). Returns 0 if ambiguous or unrecognized.
static size_t swkbd_fn_workbuf_offset(const module_t *m, const Elf64_Sym *s) {
    if (!s || !s->st_shndx || (s->st_value & 3) || s->st_size < 16 || s->st_size > 0x1000 ||
        s->st_value > m->text_end || s->st_size > m->text_end - s->st_value) return 0;
    size_t n = (size_t)(s->st_size / 4);
    int reg_off = -1, reg_len = -1;
    for (size_t i = 0; i < n; i++) {
        uint32_t w; memcpy(&w, m->base + s->st_value + i * 4, sizeof w);
        if ((w & 0xFFC00000u) != 0xB9000000u) continue;   // str wRt, [xRn, #imm]
        int rn = (int)((w >> 5) & 31u);
        if (rn == 31) continue;
        size_t imm = (size_t)((w >> 10) & 0xFFFu) * 4;
        if (imm == 0x3c0) { if (reg_off >= 0 && reg_off != rn) return 0; reg_off = rn; }
        else if (imm == 0x3c4) { if (reg_len >= 0 && reg_len != rn) return 0; reg_len = rn; }
    }
    if (reg_off < 0 || reg_off != reg_len) return 0;
    size_t work_off = 0;
    for (size_t i = 0; i < n; i++) {
        uint32_t w; memcpy(&w, m->base + s->st_value + i * 4, sizeof w);
        if ((w & 0xFFC00000u) != 0xF9400000u) continue;   // ldr xRt, [xRn, #imm]
        if ((int)((w >> 5) & 31u) != reg_off) continue;
        size_t imm = (size_t)((w >> 10) & 0xFFFu) * 8;
        if (imm < 0x3c8 || imm > 0x1000) continue;
        if (work_off && work_off != imm) return 0;
        work_off = imm;
    }
    return work_off;
}

size_t dm_sdk_swkbd_workbuf_offset(void) {
    static const char k_set_u16[] = "_ZN2nn5swkbd14SetInitialTextEPNS0_15ShowKeyboardArgEPKDs";
    static const char k_set_u8[] = "_ZN2nn5swkbd18SetInitialTextUtf8EPNS0_15ShowKeyboardArgEPKc";
    module_t *ms[16]; int nms = dm_sdk_modules(ms, 16);
    for (int i = 0; i < nms; i++) {
        module_t *m = ms[i];
        if (!m->base || !m->symtab || !m->strtab || m->nsym < 2 || !m->text_end) continue;
        const Elf64_Sym *s16 = module_find_export(m, k_set_u16);
        const Elf64_Sym *s8 = module_find_export(m, k_set_u8);
        if (!s16 && !s8) continue;
        size_t o16 = s16 ? swkbd_fn_workbuf_offset(m, s16) : 0;
        size_t o8 = s8 ? swkbd_fn_workbuf_offset(m, s8) : 0;
        if (s16 && s8) return o16 && o16 == o8 ? o16 : 0;
        return o16 ? o16 : o8;
    }
    return 0;
}

// Cross-module symbol resolution: first look for a definition in the loaded modules, and only if not found hand over to HLE / stubs
static uint64_t resolve_sym(module_t *m, const char *name) {
    void *p = loaded_sym(name); if (p) return (uint64_t)p;
    return resolve_import(m, name);
}

static const char k_language_list[] = "_ZN2nn8settings25GetAvailableLanguageCodesEPNS0_12LanguageCodeEi";
static const char k_language_count[] = "_ZN2nn8settings29GetAvailableLanguageCodeCountEv";

// The public list/count exports in these Ounce SDKs only read the SDK's own table. Check the SDK revision and both exports
// together so an unknown or incomplete SDK keeps both settings-service fallbacks. See docs/reference/services.md.
static int sdk_has_local_language_list(void) {
    static const char prefix[] = "FS_ACCESS: { sdk_version: ";
    static const char *const reviewed[] = {
        "20.5.19, spec: Ounce }", "20.5.25, spec: Ounce }", "21.4.0, spec: Ounce }",
        "21.4.1, spec: Ounce }", "22.2.8, spec: Ounce }", "22.2.10, spec: Ounce }",
    };
    module_t *ms[16]; int nms = dm_sdk_modules(ms, 16);
    for (int i = 0; i < nms; i++) {
        module_t *m = ms[i];
        if (m->ro_off >= m->data_off || m->data_off > m->size ||
            !module_sym(m, k_language_list) || !module_sym(m, k_language_count)) continue;
        const uint8_t *p = m->base + m->ro_off, *end = m->base + m->data_off;
        while ((p = memmem(p, (size_t)(end - p), prefix, sizeof prefix - 1))) {
            p += sizeof prefix - 1;
            for (size_t j = 0; j < sizeof reviewed / sizeof *reviewed; j++) {
                size_t len = strlen(reviewed[j]);
                if ((size_t)(end - p) >= len && !memcmp(p, reviewed[j], len)) return 1;
            }
        }
    }
    return 0;
}

// Forced take-over table (hle.h HLE_FORCE, the __DATA,swforce section): a hit overrides the definition inside the module
static const hle_force_ent *g_force; static unsigned g_nforce; static unsigned *g_force_hits;
static unsigned *g_fidx, g_fmask;   // name hash over the table: force_lookup runs for every named relocation, and each lookup used to strcmp its way through all 722 entries (the swhle table's scan is hashed the same way, hle.c)
static const unsigned k_force_disabled = UINT_MAX;
static const char *force_entry_label(const hle_force_ent *e) {
    if (e->to) return e->to;
    Dl_info di;
    if (e->fn && dladdr(e->fn, &di) && di.dli_sname) return di.dli_sname;
    return "?";
}
static int force_build(int abort_on_error) {
    unsigned long sz = 0; g_force = (const hle_force_ent *)getsectiondata(DM_HOST_IMAGE, "__DATA", "swforce", &sz);
    if (g_force && sz % sizeof *g_force) {
        if (abort_on_error) die("forced takeover section size %lu is not a multiple of entry size %zu", sz, sizeof *g_force);
        LOG("forced takeover section size %lu is not a multiple of entry size %zu", sz, sizeof *g_force);
        g_force = NULL; g_nforce = 0;
        return 1;
    }
    g_nforce = g_force ? (unsigned)(sz / sizeof *g_force) : 0;
    g_force_hits = calloc(g_nforce + 1, sizeof *g_force_hits);
    unsigned cap = 16; while (cap < g_nforce * 2) cap <<= 1;
    g_fidx = calloc(cap, sizeof *g_fidx); g_fmask = cap - 1;
    if (!g_force_hits || !g_fidx) die("forced takeover index allocation failed");
    int native_language_list = sdk_has_local_language_list();
    int bad = 0;
    for (unsigned i = 0; i < g_nforce; i++) {   // insertion doubles as the duplicate check (a wrong list must still fail loudly, at once)
        if (!g_force[i].name || !g_force[i].why || (!g_force[i].fn == !g_force[i].to)) {
            if (abort_on_error) die("malformed forced takeover entry %u (%s)", i, g_force[i].name ? g_force[i].name : "(null)");
            LOG("malformed forced takeover entry %u (%s)", i, g_force[i].name ? g_force[i].name : "(null)");
            bad++; continue;
        }
        if (native_language_list && (!strcmp(g_force[i].name, k_language_list) || !strcmp(g_force[i].name, k_language_count)))
            g_force_hits[i] = k_force_disabled;
        for (unsigned j = sym_hash(g_force[i].name) & g_fmask;; j = (j + 1) & g_fmask) {
            if (!g_fidx[j]) { g_fidx[j] = i + 1; break; }
            if (!strcmp(g_force[g_fidx[j] - 1].name, g_force[i].name)) {
                const hle_force_ent *prev = &g_force[g_fidx[j] - 1];
                if (abort_on_error)
                    die("duplicate entry in the forced takeover list: %s (%s and %s)", g_force[i].name, force_entry_label(prev), force_entry_label(&g_force[i]));
                LOG("duplicate entry in the forced takeover list: %s (%s and %s)", g_force[i].name, force_entry_label(prev), force_entry_label(&g_force[i]));
                bad++; break;
            }
        }
    }
    for (unsigned i = 0; i < g_nforce; i++)   // an alias binds to the guest's definition: a target the host takes over would bypass that take-over
        if (g_force[i].name && !g_force[i].fn && g_force[i].to)
            for (unsigned j = sym_hash(g_force[i].to) & g_fmask; g_fidx[j]; j = (j + 1) & g_fmask)
                if (g_force_hits[g_fidx[j] - 1] != k_force_disabled && !strcmp(g_force[g_fidx[j] - 1].name, g_force[i].to)) {
                    if (abort_on_error) die("forced alias %s: its target %s is itself taken over", g_force[i].name, g_force[i].to);
                    LOG("forced alias %s: its target %s is itself taken over", g_force[i].name, g_force[i].to);
                    bad++; break;
                }
    return bad;
}
static void force_init(void) { (void)force_build(1); }
// Build-time self-check (`dmhost --check-tables`): validate the linked __DATA,swforce registrations without game files or a GPU, reporting every error before returning non-zero.
int dm_check_tables(void) {
    int bad = force_build(0);
    if (!g_nforce) { LOG("forced takeover list is empty"); bad++; }
    free(g_fidx); g_fidx = NULL; g_fmask = 0;
    free(g_force_hits); g_force_hits = NULL;
    g_force = NULL; g_nforce = 0;
    return bad != 0;
}
static void *force_lookup(const char *name) {
    if (!g_fmask) return NULL;
    for (unsigned j = sym_hash(name) & g_fmask; g_fidx[j]; j = (j + 1) & g_fmask) {
        unsigned i = g_fidx[j] - 1;
        if (!strcmp(g_force[i].name, name)) {
            if (g_force_hits[i] == k_force_disabled) return NULL;   // let normal guest symbol resolution bind it
            if (g_force[i].to) {   // a guest alias (hle.h HLE_FORCE_ALIAS); the caller holds g_modules_mu or is relocating at startup, as for resolve_sym
                void *p = loaded_sym(g_force[i].to);
                if (!g_force_hits[i]++) {
                    if (!p) LOG("[RED] forced alias %s: no loaded module defines %s; bound without the alias", name, g_force[i].to);
                    else if (g_flag.imports) LOG("force %s -> %s  (%s)", name, g_force[i].to, g_force[i].why);
                }
                void *hlecount_wrap(const char *, const char *, void *); return p ? hlecount_wrap("ALIAS", name, p) : NULL;
            }
            if (!g_force_hits[i]++ && g_flag.imports) LOG("force %s  (%s)", name, g_force[i].why);
            void *hlecount_wrap(const char *, const char *, void *); return hlecount_wrap("FORCE", name, g_force[i].fn);   // A counting stub when DM_HLECOUNT is set
        }
    }
    return NULL;
}
// Generic host: the list serves several games, so entries a game does not reference are only noted; with DM_FORCE_STRICT=1 it still fails loudly (for checking a mistyped list)
static void force_check(void) {
    unsigned unused = 0, disabled = 0; int strict = getenv("DM_FORCE_STRICT") != NULL;
    for (unsigned i = 0; i < g_nforce; i++)
        if (g_force_hits[i] == k_force_disabled) disabled++;
        else if (!g_force_hits[i]) { if (strict || g_flag.imports) LOG("forced takeover entry with no reference at all: %s", g_force[i].name); unused++; }
    if (unused && strict) die("forced takeover list is wrong");
    LOG("force: %u entries hit, %u not referenced by this game", g_nforce - unused - disabled, unused);
}

// Read the rewriter table header (segment boundaries, slot numbers); any row beyond the header means an old-format build output (code modified at load time), which is rejected
static int hex_nibble(char c) {
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    return -1;
}

static int parse_hex_bytes(const char *s, uint8_t *out, size_t n) {
    for (size_t k = 0; k < n; k++) {
        int hi = hex_nibble(s[2 * k]), lo = hex_nibble(s[2 * k + 1]);
        if (hi < 0 || lo < 0) return 0;
        out[k] = (uint8_t)((hi << 4) | lo);
    }
    return 1;
}

static void read_layout(module_t *m, const char *dir) {
    char path[1024]; snprintf(path, sizeof path, "%s/%s.fixups.tsv", dir, m->name);
    FILE *f = fopen(path, "r");
    if (!f) die("open %s", path);
    static const char *kn[KEY_N] = {"K18", "KTLS", "KTLR", "KGATE"};
    char line[256], key[48]; unsigned long v; unsigned seen = 0;
    while (fgets(line, sizeof line, f)) {
        if (sscanf(line, "# %47s %lx", key, &v) != 2) die("%s: the output comes from an old rewriter; rewrite the modules again with dm/tools/patch_nso.py", path);
        if (!strcmp(key, "PATCH_OFF")) m->patch_off = strtoll(line + 2 + strlen(key), NULL, 16);   // may be negative (patch area before the base)
        else if (!strcmp(key, "IMAGE_SIZE")) m->image_size = v;
        else if (!strcmp(key, "FILE_IMAGE_LEN")) m->file_image_len = v;
        else if (!strcmp(key, "BACK_OFF")) m->back_off = v;
        else if (!strcmp(key, "BACK_LEN")) m->back_len = v;
        else if (!strcmp(key, "KEY_PAGE_OFF")) m->key_page_off = v;
        else if (!strcmp(key, "KEY_PAGE_SIZE")) m->key_page_size = v;
        else if (!strcmp(key, "TEXT_END")) m->text_end = v;
        else if (!strcmp(key, "RO_OFF")) m->ro_off = v;
        else if (!strcmp(key, "DATA_OFF")) m->data_off = v;
        else if (!strcmp(key, "FPS_STATE_OFF")) m->fps_state_off = v;
        else if (!strcmp(key, "RENDER_SCALE")) m->render_scale_max = (uint32_t)v;
        else if (!strcmp(key, "MOVIE_NATIVE_COLOR_KEYS")) m->movie_native_color_keys = v == 1;
        else if (!strcmp(key, "STEP_MAX")) m->step_max = (uint32_t)v;
        else if (!strcmp(key, "FRAME_STEP_120")) m->fstep_t120 = v != 0;
        else if (!strcmp(key, "FRAME_STEP_VARIABLE")) m->fstep_variable = v == 1;
        else if (!strcmp(key, "UE_MALLOC_VT")) m->ue_malloc_vt = v;
        else if (!strcmp(key, "UE_MALLOC_SLOT")) m->ue_malloc_slot = (unsigned)v;
        else if (!strcmp(key, "FPS_TARGET_PTR")) m->fps_target_ptr = v;
        else if (!strcmp(key, "LANOIRE_RENDER_SKIP")) m->lanoire_render_skip = v;
        else if (!strcmp(key, "FPS_TARGET_FIELD")) m->fps_target_field = (uint32_t)v;
        else if (!strcmp(key, "FPS_TARGET_F32")) m->fps_target_f32 = v == 1;
        else if (!strcmp(key, "FPS_INTERVAL_U8")) m->fps_interval_u8 = v;
        else if (!strcmp(key, "FROMSOFT_FLIPPER_TABLE")) m->fromsoft_flipper_table = v;
        else if (!strcmp(key, "FROMSOFT_FLIPPER_COUNT")) m->fromsoft_flipper_count = (uint32_t)v;
        else if (!strcmp(key, "FPS_STARTUP_INTERVAL")) m->fps_startup_interval = v;
        else if (!strcmp(key, "FPS_CUT_MODE")) m->fps_cut_mode = v;
        else if (!strcmp(key, "LIQUID_RENDER_PERIOD")) m->liquid_render_period = v;
        else if (!strcmp(key, "MONOLITH_INTERVAL")) m->monolith_interval = v;
        else if (!strcmp(key, "ALIAS_CUT")) {
            char ob[40], nb[40]; size_t n;
            if (m->n_alias_cut == (int)(sizeof m->alias_cut / sizeof *m->alias_cut) || sscanf(line, "# %*s %*s %39s %39s", ob, nb) != 2 || (n = strlen(ob)) != strlen(nb) || !n || n % 2 || n > 32)
                die("%s: bad ALIAS_CUT row: %s", path, line);
            m->alias_cut[m->n_alias_cut].off = v; m->alias_cut[m->n_alias_cut].len = (uint8_t)(n / 2);
            if (!parse_hex_bytes(ob, m->alias_cut[m->n_alias_cut].orig, n / 2) || !parse_hex_bytes(nb, m->alias_cut[m->n_alias_cut].cut, n / 2))
                die("%s: bad ALIAS_CUT hex: %s", path, line);
            m->n_alias_cut++;
        }
        else if (!strcmp(key, "NATIVE_FPS_BLOCKED")) m->native_fps_blocked = v != 0;
        else if (!strcmp(key, "UE_FIXED_RATE_PTR")) m->ue_fixed_ptr = v;
        else if (!strcmp(key, "UE_FIXED_RATE_FIELD")) m->ue_fixed_field = (uint32_t)v;
        else if (!strcmp(key, "UE_FIXED_RATE_FLAG")) m->ue_fixed_flag = (uint32_t)v;
        else if (!strcmp(key, "UNITY_TARGET_FPS")) m->unity_target_fps = v;
        else if (!strcmp(key, "UNITY_NVN_COUNT")) m->unity_nvn_count = (uint32_t)v;
        else if (!strcmp(key, "UNITY_NVN_PERIOD")) m->unity_nvn_period = (uint32_t)v;
        else if (!strcmp(key, "UNITY_NVN_SINGLE_VBLANK")) m->unity_nvn_single_vblank = v != 0;
        else if (!strcmp(key, "UNITY_QS_PTR")) m->unity_qs_ptr = v;
        else if (!strcmp(key, "UNITY_QS_IDX")) m->unity_qs_idx = (uint32_t)v;
        else if (!strcmp(key, "UNITY_QS_ARR")) m->unity_qs_arr = (uint32_t)v;
        else if (!strcmp(key, "UNITY_QS_SIZE")) m->unity_qs_size = (uint32_t)v;
        else if (!strcmp(key, "UNITY_QS_VSYNC")) m->unity_qs_vsync = (uint32_t)v;
        else if (!strncmp(key, "UE_CVAR:", 8)) {
            if (m->n_ue_cvar == (int)(sizeof m->ue_cvar / sizeof *m->ue_cvar) || strlen(key + 8) >= sizeof m->ue_cvar[0].name) die("%s: too many Unreal console variables, or too long a name: %s", path, key);
            strcpy(m->ue_cvar[m->n_ue_cvar].name, key + 8); m->ue_cvar[m->n_ue_cvar++].off = v;
        }
        else if (!strcmp(key, "BUILD_ID")) sscanf(line, "# %*s %32s", m->build_id);
        else for (int k = 0; k < KEY_N; k++) {
            size_t n = strlen(kn[k]);
            if (!strncmp(key, "KEY_", 4) && !strncmp(key + 4, kn[k], n) && !strcmp(key + 4 + n, "_IDX")) {
                m->key_idx[k] = (unsigned)strtoul(strrchr(line, '\t') + 1, 0, 10); seen |= 1u << k;
            }
        }
    }
    fclose(f);
    if (!m->patch_off || m->key_page_off % 0x4000 || m->key_page_size != 0x4000 || seen != (1u << KEY_N) - 1)
        die("%s: the output comes from an old rewriter; rewrite the modules again with dm/tools/patch_nso.py", path);
    if (m->patch_off < 0 && (!m->image_size || !m->file_image_len || m->file_image_len % 0x4000 || m->patch_off % 0x4000 || m->key_page_off + m->key_page_size > m->image_size))
        die("%s: patch area before the base, but IMAGE_SIZE / FILE_IMAGE_LEN missing or wrong", path);
    if ((m->back_off || m->back_len) && (m->patch_off >= 0 || !m->back_len || m->back_off % 0x4000 || m->back_len % 0x4000 || m->back_off < m->key_page_off + m->key_page_size
                                         || m->back_off + m->back_len != m->image_size))
        die("%s: back patch area, but BACK_OFF / BACK_LEN missing or wrong", path);
    // map_image seals [0, text_end rounded up to 16 KB) read + execute (and gen_embed.py puts it in __TEXT on iOS): data below that would be read-only and SIGBUS in relocate()
    // (FINAL FANTASY VIII Remastered's Math.nro and Platform.nro). patch_nso.py moves ro and data up (mod_layout.py); stop here on a copy rewritten before that
    if (m->data_off < ((m->text_end + 0x3FFF) & ~0x3FFFull))
        die("%s: data at %#llx shares a 16 KB page with code (text ends at %#llx): rewrite the module again with dm/tools/patch_nso.py", m->name, (unsigned long long)m->data_off, (unsigned long long)m->text_end);
}

// Frame step state (the page after the key page, read-write; layout in patch_nso.py FRAME_STEP): the rewriter's stubs step the game by the host's whole vsyncs capped at this
// target, 0 = the game's own interval logic. The profile's fps_target, overridden by DM_FPS_TARGET (0, 30 or 60; 40 for a stub that takes ticks of 1/120 s, FRAME_STEP_120);
// the graphics layer decides the steps and paces presents (hle_nvn.c fstep_tick)
uint8_t *dm_fps_state;
int dm_fps_step_max;   // the largest step the stubs give the game (STEP_MAX in its fixups table; 0 = FSTEP_MAX): the frame step holds frames and pays back within it (hle_nvn.c)
int dm_fps_variable;   // elapsed-time steps selected at startup on a build that implements them
static int g_fstep_variable;
static const char *g_fps_mod;   // the module holding the state page (for the log)
static float g_render_scale_max = 1.0f;   // the render-scale stub's largest scale (RENDER_SCALE in its fixups table; 1 for a stub that only lowers the game's size)
static int g_fstep_t120;                  // the frame step stub takes ticks of 1/120 s (the FRAME_STEP_120 capability): the page's unit (+0x38) is 120, and 40 fps is taken
// The page's fields end at +0x278 (the keyboard/language stamps), a runtime shape change's request block at +0x23c, so the whole page must be inside
// the module. patch_nso.py reserves at least 0x280 for it: the gap from FS_STATE_OFF to PATCH_OFF, or 0x4000 behind a front patch area (FAR).
static void install_fps_state(module_t *m) {
    size_t need = m->fstep_variable ? FSTEP_VARIABLE_SIZE : 0x40;
    if (m->fstep_variable && (m->fps_state_off & 7)) die("%s: unaligned variable frame step state", m->name);
    if (m->fps_state_off > m->size || m->size - m->fps_state_off < need || m->fps_state_off < m->key_page_off + m->key_page_size) die("%s: frame step state page out of range", m->name);
    dm_fps_state = m->base + m->fps_state_off; g_fps_mod = m->name; dm_fps_step_max = (int)m->step_max;
    if (m->render_scale_max > 1) g_render_scale_max = (float)m->render_scale_max;
    g_fstep_t120 = m->fstep_t120;
    g_fstep_variable = m->fstep_variable;
}
static int g_fps_cut_active;
int dm_fps_cut_active(void) { return g_fps_cut_active; }
// ---- Screen shape (DM_SCREEN_ASPECT; the profile's screen-shape stubs) ----
// The range is main's (1.3 to 1.77, a screen taller than 16:9) plus one device's two shapes: a 19.5:9 phone, standing up (its upper half, 0.92:
// 0.920 to 0.924 by screen resolution) and lying down (2.17: 2.164 to 2.174). Only the profile whose stubs read the window that holds every shape
// (Animal Crossing's patches.py) follows them; every other shape is outside the range and keeps 16:9.
#define DM_SCREEN_ASPECT_MIN 1.3f
#define DM_SCREEN_ASPECT_MAX 1.77f
#define DM_SCREEN_PORTRAIT_MIN 0.91f
#define DM_SCREEN_PORTRAIT_MAX 0.93f
#define DM_SCREEN_LANDSCAPE_MIN 2.15f
#define DM_SCREEN_LANDSCAPE_MAX 2.19f
#define DM_SCREEN_ASPECT_RANGE (DM_GAME_SCREEN_UNION ? "1.3 to 1.77, or a 19.5:9 phone's 0.91 to 0.93 standing and 2.15 to 2.19 lying down" : "1.3 to 1.77")
static int shape_in_range(float a) {
    if (a >= DM_SCREEN_ASPECT_MIN && a < DM_SCREEN_ASPECT_MAX) return 1;   // main's range
    if (!DM_GAME_SCREEN_UNION) return 0;   // the phone's shapes need the profile whose stubs read the output's width (its union window)
    return (a >= DM_SCREEN_PORTRAIT_MIN && a < DM_SCREEN_PORTRAIT_MAX) || (a >= DM_SCREEN_LANDSCAPE_MIN && a < DM_SCREEN_LANDSCAPE_MAX);
}
// The output a shape asks for. Main's shapes keep the game's 1920-wide values at their width and take the height that gives the ratio, a multiple of 48 so the
// 2/3 layout space (1280 wide) stays whole. A profile whose stubs read the union window also follows a 19.5:9 phone: its height is a multiple of 8 and, below
// 16:9, its width narrows when the height would pass the game's layout tables (2048): 0.92 asks for 2088 and gets 1880x2040
static void shape_output(float a, uint32_t *w, uint32_t *h) {
#if DM_GAME_SCREEN_UNION
    uint32_t ow = 1920, oh = (uint32_t)(1920.0f / a / 8.0f + 0.5f) * 8;
    if (oh > 2048) {
        ow = (uint32_t)(2048.0f * a / 8.0f) * 8; oh = (uint32_t)((float)ow / a / 8.0f + 0.5f) * 8;
        LOG("%s: screen shape %.3f: output %ux%u (the game's layout tables stop at a display height of 2048)", g_fps_mod, a, ow, oh);
    }
    *w = ow; *h = oh;
#else
    *w = 1920; *h = (uint32_t)(1920.0f / a / 48.0f + 0.5f) * 48;
#endif
}
// The picture's output, capped to the front end's view pixels (DM_SCREEN_ASPECT_PX, dm_screen_shape_px): the 1920-wide shape is a coordinate space,
// not a resolution, and a standing phone's 1880x2040 picture was drawn into a 1206x1311 view -- 2.4 times the pixels, which the GPU paid for and which
// made a turn's frames 2.2 times heavier than the lying-down ones (the frame rate and the stutter while turning). The cap keeps the shape's ratio, on
// the game's 8-pixel multiple. 0: none (the Mac, and a front end that has not measured its view yet)
static uint32_t g_cap_w, g_cap_h;
static int g_fps_applied;   // dm_fps_state_apply has run: the boot shape is in the page, so a shape call before it is that same boot shape
static uint32_t g_shape_last_issued;   // the request sequence this host last wrote (+0x200); the watch compares it with the game's copy (+0x21c)
static int g_shape_stall, g_shape_stall_said;
static void shape_output_capped(float a, uint32_t *w, uint32_t *h) {
    shape_output(a, w, h);
    if (g_cap_w && *w > g_cap_w) { *w = g_cap_w / 8 * 8; *h = (uint32_t)(*w / a / 8.0f + 0.5f) * 8; }
    if (g_cap_h && *h > g_cap_h) { *h = g_cap_h / 8 * 8; *w = (uint32_t)(*h * a / 8.0f + 0.5f) * 8; }
}
// The framebuffer holding every shape at once (DM_SCREEN_ASPECT_UNION, the iOS front end's Match screen): the game builds its window textures once,
// at start, from the display size the platform config hands it (bits 0, 2 and 4 of the sites), and never rebuilds them while it runs -- a console mode
// change only moves the picture's crop. A phone that turns asks for another shape than the one it started with, so the window is made large enough for
// the whole accepted range (the widest and tallest output it can ask for), and the picture is the rectangle of it the state page names. 0: no union
static uint32_t g_union_w, g_union_h;
// Writes one shape into the state page (the stubs read it every frame: the size table's entry at +0x48 / +0x64, the layout at +0x4c, the scene's
// projection at +0x58 and the HUD's edge parameters at +0x80) and tells the present where the picture is: the rectangle at the framebuffer's origin
// under the union, the whole texture otherwise. A shape of 0 leaves the page zeroed (16:9: every stub runs the original instructions)
// pending: a change while the game runs (dm_screen_shape): its fields go to the request record at +0x200 instead of the live ones, and the stub that
// reads the state page first in each frame (patches.py, main+0x1527f00) copies them there, so no frame mixes two shapes. A change landing between the
// reads of a frame cleared an old-width strip of a new-size target at a turn (1880x880 of 1920x880), and the present cut the new rectangle from the
// frame rendered at the old one; the live fields, and so the present's rectangle (screen_picture, hle_nvn.c), follow at the game's next frame
// Publishes a request record: the sequence is odd while its fields are written and even once they are complete (the release orders the fields before
// the even sequence). The game's frame-first copy reads the sequence, copies the fields, reads it again, and applies the copy only when both reads
// agree and are even (patches.py's _shape_commit), so a request in flight is never half-applied.
static void shape_publish(const uint32_t fields[6]) {
    uint32_t seq = g_shape_last_issued + 2;   // even: the published record's sequence
    uint32_t odd = seq - 1;
    memcpy(dm_fps_state + 0x200, &odd, 4);    // the host is writing: a reader keeps the live shape
    memcpy(dm_fps_state + 0x204, fields, 6 * 4);
    __atomic_thread_fence(__ATOMIC_RELEASE);
    memcpy(dm_fps_state + 0x200, &seq, 4);
    g_shape_last_issued = seq;
}
static void shape_apply(float a, int pending) {
    extern void mtl_present_screen(uint32_t w, uint32_t h), mtl_present_picture(uint32_t w, uint32_t h);
    if (!pending) {   // boot: the live fields are the shape; the request record starts empty, so the first frame copies nothing
        memset(dm_fps_state + 0x200, 0, 0x20);
        g_shape_last_issued = 0; g_shape_stall = 0; g_shape_stall_said = 0;
    }
    uint32_t ow, oh; shape_output_capped(a, &ow, &oh);
#if DM_GAME_SCREEN_UNION
    uint32_t lh = (uint32_t)((float)oh * 1280.0f / (float)ow + 0.5f); float lf = (float)lh;   // 1280 wide, the picture's own height
#else
    uint32_t lh = oh * 2 / 3; float lf = (float)lh;   // main's layout space: 2/3 of the output, whole for a multiple of 48
#endif
    // The field of view: views of the screen's ratio (the scene, the HUD's camera) keep 16:9's sides and show more above and below (patches.py's sead::PerspectiveProjection stubs)
    // k is the vertical angle's factor. A taller screen (r < 16:9) widens it so the sides stay 16:9's. A wider screen (r > 16:9, a 19.5:9 phone in landscape) must not
    // narrow it: the vertical angle stays, the projection's aspect takes r, and the scene shows more at the sides. Without the floor a wider screen narrowed the angle
    // and cropped the top and bottom instead.
    float r = (float)ow / (float)oh, k = (16.0f / 9.0f) / r, tol = 0.01f;
    if (k < 1.0f) k = 1.0f;   // a wider screen keeps the vertical angle (see above); never narrows it
    if (pending) {
        // The single request record: width, height, the layout's height (integer and float), the picture's ratio, the field of view's factor
        // (+0x204..+0x218); the game's frame-first copy marks +0x21c applied.
        uint32_t req[6]; memcpy(req + 0, &ow, 4); memcpy(req + 1, &oh, 4); memcpy(req + 2, &lh, 4);
        memcpy(req + 3, &lf, 4); memcpy(req + 4, &r, 4); memcpy(req + 5, &k, 4);
        shape_publish(req);
    } else {
        memcpy(dm_fps_state + 0x48, &oh, 4); memcpy(dm_fps_state + 0x4c, &lh, 4); memcpy(dm_fps_state + 0x50, &lf, 4);
        memcpy(dm_fps_state + 0x64, &ow, 4);   // the output's width, for the size stubs that scale the game's own 1920-wide values
        memcpy(dm_fps_state + 0x58, &r, 4); memcpy(dm_fps_state + 0x5c, &k, 4);
        if (g_union_w) mtl_present_picture(ow, oh); else mtl_present_screen(ow, oh);   // the picture's shape and rectangle for the present (nvn_mtl.m)
    }
    const char *fo = getenv("DM_SCREEN_FOV"); if (fo && !strcmp(fo, "off")) tol = -1.0f;   // trials: the scene keeps the game's vertical angle (no view matches); the HUD camera still widens
    memcpy(dm_fps_state + 0x60, &tol, 4);
    float wide = 16.0f / 9.0f, wtol = 0.001f, far = 10000.0f;   // the HUD camera's projection: 16:9, near 1, far 10000 (+0x74 / +0x78 / +0x7c)
    memcpy(dm_fps_state + 0x74, &wide, 4); memcpy(dm_fps_state + 0x78, &wtol, 4); memcpy(dm_fps_state + 0x7c, &far, 4);
    // The HUD at the taller edges (patches.py duo_anchor.c, +0x80..+0x98): the shift (half the layout height over 360), the stretch of full-screen panes, the edge rule's
    // distance, the listed corner widgets' distance, a full-screen pane's width and height in the 1280x720 space, and the tallest one still stretched (a menu's
    // background is about 720 tall, the weapon wheel's gradient 1280; the map's tiles are left alone anyway)
    // DM_SCREEN_HUD=<edge>,<listed>,<full-screen width>,<full-screen height>[,<tallest>] overrides them for trials
    float anc[7] = {(float)lh / 2 - 360.0f, (float)lh / 720.0f, 280.0f, 100.0f, 1270.0f, 710.0f, 1300.0f};
#if DM_GAME_SCREEN_UNION
    // A wider screen (oh < 1080, a 19.5:9 phone in landscape) has no room above or below: the vertical shift and the vertical stretch fall back to "do nothing"
    // (0 and 1), so the HUD keeps its 16:9 rows and the layouts' y row is not scaled. The scene's extra width comes from the projection's aspect, not from these.
    if (anc[0] < 0) anc[0] = 0;
    if (anc[1] < 1.0f) anc[1] = 1.0f;
    // A picture narrower than 16:9 keeps its layouts at 16:9 centred (view.s Lscreen_projection), so its edge
    // widgets already lie inside the picture: moving them out as well puts them past it (seen on an iPhone
    // standing up). A wider picture keeps the move.
    if (r < 16.0f / 9.0f) anc[0] = 0.0f;
#endif
    const char *hv = getenv("DM_SCREEN_HUD");
    if (hv && sscanf(hv, "%f,%f,%f,%f,%f", &anc[2], &anc[3], &anc[4], &anc[5], &anc[6]) < 4) LOG("[RED] DM_SCREEN_HUD=%s: <edge>,<listed>,<full width>,<full height>[,<tallest>]; keeping the rest", hv);
    memcpy(dm_fps_state + 0x80, anc, sizeof anc);
    LOG("%s: screen shape: HUD moves out by %.0f (edge %.0f, listed widgets %.0f), panes %.0fx%.0f or larger stretched %.3f", g_fps_mod, anc[0], anc[2], anc[3], anc[4], anc[5], anc[1]);
    LOG("%s: screen shape %.4f %s: output %ux%u, layout 1280x%u, window %ux%u, cap %ux%u (DM_SCREEN_ASPECT; only builds with screen-shape stubs follow it)",
        g_fps_mod, a, pending ? "requested (the game's next frame applies it)" : "applied", ow, oh, lh, g_union_w, g_union_h, g_cap_w, g_cap_h);
}
// The picture's area changed shape while the game runs (the iOS front end, as the phone turns): the stubs read the state page every frame, so the
// game's crop, the views' proportions and the HUD follow it. Needs the union framebuffer (DM_SCREEN_ASPECT_UNION): a window texture made for one
// shape cannot hold another. a outside the profile's range: 16:9, the original instructions
void dm_screen_shape(float a) {
    if (!dm_fps_state) return;
    if (!g_union_w) {
        if (!g_fps_applied) return;   // the front end's first layout, before the host applies the boot shape (dm_fps_state_apply): that apply carries this shape and its pixels
        static int once; if (!once++) LOG("[RED] %s: the picture's shape changed while the game runs, but its window holds one shape (no DM_SCREEN_ASPECT_UNION): keeping it", g_fps_mod); return;
    }
    if (!shape_in_range(a)) {   // 16:9: every field zeroed, as a game started without a shape has them
        static const size_t off[] = {0x60, 0x74, 0x78, 0x7c};   // the constants outside the frame stub's copy: the tolerance and the HUD camera's
        uint32_t z = 0;
        for (unsigned i = 0; i < sizeof off / sizeof *off; i++) memcpy(dm_fps_state + off[i], &z, 4);
        memset(dm_fps_state + 0x80, 0, 0x1c);   // the HUD's edge parameters (+0x80..+0x9c)
        uint32_t zero6[6] = {0};
        shape_publish(zero6);   // the frame copies the empty shape into the live fields at its next read
        LOG("%s: screen shape 16:9 (the picture's area is outside %s)", g_fps_mod, DM_SCREEN_ASPECT_RANGE); return;
    }
    shape_apply(a, 1);
}
// The same, with the view's pixels the picture is shown in (the iOS front end, at each layout): the picture's output is capped to them, so the game draws
// at the resolution the screen shows instead of the shape's 1920-wide coordinate space (shape_output_capped)
void dm_screen_shape_px(float a, uint32_t px_w, uint32_t px_h) {
    LOG("%s: screen shape %.4f from the view's %ux%u pixels (the picture's output is capped to them)", g_fps_mod, a, px_w, px_h);
    g_cap_w = px_w; g_cap_h = px_h;
    dm_screen_shape(a);
}
// The host's per-present watch of the request record: the game's frame-first copy writes +0x21c. The comparison is against the sequence the host
// last completed (never the record's seq while it is being written), so a request in flight never counts as stalled. 30 frames without a copy is
// a [RED] once per episode; the host's logger is the only place a stub cannot print.
int dm_screen_shape_watch_tick(void) {
    if (!dm_fps_state) return 0;
    uint32_t done; memcpy(&done, dm_fps_state + 0x21c, 4);
    if (g_shape_last_issued != done) {
        if (++g_shape_stall >= 30 && !g_shape_stall_said) {
            g_shape_stall_said = 1;
            LOG("[RED] %s: shape request %u has waited 30 frames for the frame's copy (applied %u)", g_fps_mod, g_shape_last_issued, done);
            return 1;
        }
    } else {
        g_shape_stall = 0; g_shape_stall_said = 0;
    }
    return 0;
}
// The settings in the state page, written when the game starts (main.c, after host loading): on iOS the loading runs at app launch, before the launcher has set DM_FPS_TARGET and
// DM_RENDER_SCALE (Launcher.swift), and nothing reads the page before the game runs
void dm_fps_state_apply(void) {
    // Set the startup interval or runtime 60 fps cut mode after the launcher's settings are in place.
    g_fps_cut_active = 0;
    for (int i = 0; i < g_nmod; i++) {
        module_t *m = &g_mod[i];
        if (m->fps_cut_mode && !m->native_fps_blocked) {
            const char *e = getenv("DM_FPS_TARGET");
            int t = e ? atoi(e) : DM_GAME_FPS_TARGET;
            const char *src = e ? "DM_FPS_TARGET" : "game profile fps_target";
            uint8_t on = t == 60 ? 1 : 0;
            m->base[m->fps_cut_mode] = on;
            g_fps_cut_active = 1;
            if (t == 60)
                LOG("%s: 60 fps patch enabled (%s)", m->name, src);
            else if (t == 0 || t == 30)
                LOG("%s: 60 fps patch off; original 30 fps timing kept (%s)", m->name, src);
            else
                LOG("[RED] %s: DM_FPS_TARGET=%s: runtime frame-rate patch supports 0, 30 or 60 fps; keeping original timing", m->name, e);
        }
        if (!m->fps_startup_interval || m->native_fps_blocked) continue;
        const char *e = getenv("DM_FPS_TARGET");
        int t = e ? atoi(e) : DM_GAME_FPS_TARGET;
        uint8_t interval = t == 60 ? 1 : t == 30 ? 2 : 0;
        m->base[m->fps_startup_interval] = interval;
        if (interval)
            LOG("%s: startup frame interval %u vsyncs (%d fps; %s)", m->name, interval, t, e ? "DM_FPS_TARGET" : "game profile fps_target");
        else if (t)
            LOG("[RED] %s: startup frame interval supports 30 or 60 fps, keeping the game's choice", m->name);
    }
    if (!dm_fps_state) return;
    const char *e = getenv("DM_FPS_TARGET"); int t = e ? atoi(e) : DM_GAME_FPS_TARGET;
    // The step's unit, before the target: 120 (ticks of 1/120 s) for a stub that takes them, fixed for the run (nvn_fstep.h FSTEP_UNIT_OFF); 0 = vsyncs of 1/60 s
    uint32_t unit = g_fstep_t120 ? 120 : 0; __atomic_store_n((uint32_t *)(dm_fps_state + FSTEP_UNIT_OFF), unit, __ATOMIC_RELAXED);
    if (t == 40 && !g_fstep_t120) { LOG("[RED] DM_FPS_TARGET=40: this build's frame step takes whole vsyncs of 1/60 s only (no FRAME_STEP_120 stub), so 25 ms frames cannot be stepped; using 30"); t = 30; }
    if (t != 0 && t != 30 && t != 40 && t != 60) { LOG("[RED] DM_FPS_TARGET=%s: must be 0, 30%s or 60; using the game's own frame step", e, g_fstep_t120 ? ", 40" : ""); t = 0; }
    const char *variable = getenv("DM_VARIABLE_STEP");
    dm_fps_variable = g_fstep_variable && t == 60 && variable && !strcmp(variable, "1");
    if (g_fstep_variable) memset(dm_fps_state + FSTEP_RATIO_OFF, 0, FSTEP_VARIABLE_SIZE - FSTEP_RATIO_OFF);
    nvn_fstep_target_put(dm_fps_state, (float)t);
    // Render scale of the 3D views (the stubs at Tears of the Kingdom's main+0xd5cc0, Breath of the Wild's main+0x1266880, Hades II's render size, Ocarina of Time's view-size
    // update): 1.0 keeps the game's own size and dynamic resolution; another factor fixes the size at that fraction (DM_RENDER_SCALE, 0.5 to the stub's largest scale: 1.0, or
    // above for a stub that also raises it, Hades II's 3.0). Independent of the frame step: written at target 0 too
    const char *rs = getenv("DM_RENDER_SCALE"); float sc = 1.0f, hi = g_render_scale_max;
    if (rs) { char *end; sc = strtof(rs, &end); if (end == rs || *end || !(sc >= 0.5f && sc <= hi)) { LOG("[RED] DM_RENDER_SCALE=%s: must be 0.5 to %.1f; keeping the game's size", rs, hi); sc = 1.0f; } else LOG("%s: 3D views rendered at %.2f of the game's size (DM_RENDER_SCALE)", g_fps_mod, sc); }
    memcpy(dm_fps_state + 0x10, &sc, sizeof sc);
    // The game's own dynamic resolution, for builds whose stubs read it (the DYNAMIC_RESOLUTION capability of a frame step stub: Ocarina of Time's level function): 1 lets it
    // run, 0 (the default) holds full resolution. Builds without such a stub ignore the field
    const char *dr = getenv("DM_DYNAMIC_RESOLUTION"); uint32_t dyn = dr && !strcmp(dr, "1");
    if (dr && strcmp(dr, "0") && strcmp(dr, "1")) LOG("[RED] DM_DYNAMIC_RESOLUTION=%s: must be 0 or 1; keeping full resolution", dr);
    memcpy(dm_fps_state + 0x40, &dyn, sizeof dyn);
    // The UI dock: the profile's adapter (ACNH's view.s) writes the fraction of the 16:9 layout band the
    // interface moves down while the keyboard is up (+0x1c4), and the fraction its projection carries (+0x1c8);
    // hle_touch.c subtracts it from a touch's band coordinate. A fresh page starts undocked
    { uint32_t nodock[2] = {0, 0}; memcpy(dm_fps_state + 0x1c4, nodock, sizeof nodock); }
    // Screen shape: DM_SCREEN_ASPECT, the picture's width / height (the profile's range below), makes the builds with screen-shape stubs render that
    // shape: the output keeps the game's 1920-wide values at its width and takes the height that gives the ratio (1.43 → 1920x1344, 2.17 → 1920x888);
    // a taller shape narrows the width to stay under the layout tables' 2048 (0.92 → 1880x2040). State +0x48 u32 output height, +0x4c u32 layout
    // height, +0x50 its float, +0x64 u32 output width, +0x68 / +0x6c the window's size when it holds every shape (DM_SCREEN_ASPECT_UNION); 0 = 16:9
    const char *as = getenv("DM_SCREEN_ASPECT");
    g_union_w = g_union_h = 0;
    if (as && *as && strcmp(as, "0") && strcmp(as, "auto")) {   // 0: 16:9; auto: the iOS front end resolves it to the screen's shape (a Mac window has none)
        char *end; float a = strtof(as, &end);
        if (end == as || *end || !shape_in_range(a)) LOG("[RED] DM_SCREEN_ASPECT=%s: a width / height from %s; keeping 16:9", as, DM_SCREEN_ASPECT_RANGE);
        else {
            const char *ms = getenv("DM_SCREEN_ASPECT_SITES"); uint32_t mask = ms ? (uint32_t)strtoul(ms, NULL, 0) : 0xffffffffu;   // the stubs of the game's own conversions, one bit each (+0x54)
            memcpy(dm_fps_state + 0x54, &mask, 4);
            if (ms) LOG("%s: screen shape: conversion sites %#x (DM_SCREEN_ASPECT_SITES)", g_fps_mod, mask);
            // The union framebuffer: its window textures cover every shape the range can ask for, so the picture can change shape while the game runs
            // (dm_screen_shape below). The display size the game's platform config hands its window (bits 0, 2 and 4 of the sites) reads +0x68 / +0x6c,
            // while the picture keeps the shape below. It needs the resolution table forced to the picture's mode (bit 10), which makes the table's entry
            // the output rectangle itself: the picture is then the framebuffer's top-left rectangle of the output's size
            const char *un = getenv("DM_SCREEN_ASPECT_UNION");
            if (un && *un && strcmp(un, "0")) {
                if (!DM_GAME_SCREEN_UNION) LOG("[RED] DM_SCREEN_ASPECT_UNION: this profile's screen-shape stubs do not read the window's union size; keeping one shape");
                else if (mask & (1u << 10)) {
                    uint32_t w0, h0, w1, h1; shape_output(DM_SCREEN_PORTRAIT_MIN, &w0, &h0); shape_output(DM_SCREEN_LANDSCAPE_MAX, &w1, &h1);   // the two shapes it holds: the tallest and the widest
                    g_union_w = w0 > w1 ? w0 : w1; g_union_h = h0 > h1 ? h0 : h1;
                    LOG("%s: screen shape: the window holds every shape (%ux%u, DM_SCREEN_ASPECT_UNION): the picture may change shape while the game runs", g_fps_mod, g_union_w, g_union_h);
                } else LOG("[RED] DM_SCREEN_ASPECT_UNION needs the resolution table forced to the picture's mode (bit 10 of DM_SCREEN_ASPECT_SITES): keeping one shape");
            }
            { uint32_t u[2] = {g_union_w, g_union_h}; memcpy(dm_fps_state + 0x68, u, 8); }
#if DM_GAME_SCREEN_UNION
            {   // The front end's view pixels (DM_SCREEN_ASPECT_PX=1206x1311): the picture's output is capped to them (shape_output_capped)
                const char *px = getenv("DM_SCREEN_ASPECT_PX");
                if (px) { unsigned w, h; if (sscanf(px, "%ux%u", &w, &h) == 2) { g_cap_w = w; g_cap_h = h; LOG("%s: screen shape: the picture's output is capped to the view's %ux%u pixels (DM_SCREEN_ASPECT_PX)", g_fps_mod, w, h); } else LOG("[RED] DM_SCREEN_ASPECT_PX=%s: <width>x<height>; the picture keeps the shape's own 1920-wide size", px); }
            }
#endif
            shape_apply(a, 0);   // the game has not started: the page is its live shape, as a build without a runtime change has it
        }
    }
#if DM_GAME_SCREEN_ASPECT
    if (!(as && *as && strcmp(as, "0") && strcmp(as, "auto"))) LOG("%s: screen shape 16:9 at start (DM_SCREEN_ASPECT %s)", g_fps_mod, as && *as ? as : "unset");
#endif
    char cap[32]; snprintf(cap, sizeof cap, ", capped at %d fps", t);
    LOG("%s: frame step %s%s (%s)", g_fps_mod, !t ? "as the game sets it" : dm_fps_variable ? "in measured frame intervals" : g_fstep_t120 ? "in ticks of 1/120 s decided by the host" : "in whole vsyncs decided by the host", t ? cap : "", e ? "DM_FPS_TARGET" : "game profile fps_target");
    g_fps_applied = 1;
}
static void install_key_page(module_t *m) {
    if (m->key_page_off + m->key_page_size > m->size) die("%s: key page out of range", m->name);
    uint64_t *page = (uint64_t *)(m->base + m->key_page_off);
    memset(page, 0, m->key_page_size);
    for (unsigned i = 0; i < KEY_N; i++) page[m->key_idx[i]] = (uint64_t)key_value(i) * 8;
    for (int k = 0; k < KEY_N; k++) if (!page[m->key_idx[k]]) die("%s: key page entry %d is 0 (host key not created) -- the game would read TSD slot 0", m->name, k);
    if (mprotect(m->base + m->key_page_off, m->key_page_size, PROT_READ)) die("%s key page mprotect", m->name);
    if (m->fps_state_off) install_fps_state(m);
    if (m->fps_startup_interval || m->liquid_render_period || m->fps_cut_mode) {
        int n = (m->fps_startup_interval != 0) + (m->liquid_render_period != 0) + (m->fps_cut_mode != 0);
        uint64_t off = m->fps_startup_interval ? m->fps_startup_interval : m->liquid_render_period ? m->liquid_render_period : m->fps_cut_mode;
        uint64_t patch = m->patch_off < 0 ? (m->back_off ? m->back_off : m->image_size) : (uint64_t)m->patch_off;
        if (m->fps_state_off || n > 1 ||
            off != m->key_page_off + m->key_page_size || off > UINT32_MAX || off >= patch || off > m->size - 4)
            die("%s: engine timing page out of range", m->name);
    }
    if (m->liquid_render_period) {
        const float stock = 1000.0f / 30;
        memcpy(m->base + m->liquid_render_period, &stock, sizeof stock);
    }
}

static void register_gates(module_t *m, const char *dir) {
    char path[1024], line[256]; snprintf(path, sizeof path, "%s/%s.gates.tsv", dir, m->name);
    FILE *f = fopen(path, "r");
    int ng = 0;
    if (f) {
        unsigned long ret, orig; char kind[16]; int arg;
        while (fgets(line, sizeof line, f))
            if (sscanf(line, "%lx %15s %d %lx", &ret, kind, &arg, &orig) == 4) { gate_register((uint64_t)m->base + ret, kind, arg, orig); ng++; }
        fclose(f);
    }
    LOG("%s: gates %d patch_off %#llx keys %lu/%lu/%lu/%lu", m->name, ng, m->patch_off, g_key18, g_keytls, g_keytlr, g_keygate);
}

// DT_RELR (from SDK 20; all three modules of The Legend of Zelda: Breath of the Wild 1.9.0 have it): a compact table of relative relocations with the addend in the slot (*slot += base).
// Each 8-byte entry: even = a new start offset (relocate it, the pointer moves to the next slot); odd = a bitmap whose bits 1-63 stand for the 63 slots after the pointer, which then moves on by 63 slots.
// Without it main's GOT and vtables hold module offsets (main's RELA keeps only symbol relocations)
static unsigned relr_apply(module_t *m, uint64_t relr, uint64_t relrsz, uint64_t delta) {
    const uint64_t *e = (const uint64_t *)(m->base + relr); uint64_t *where = NULL; unsigned n = 0;
    for (uint64_t i = 0; i < relrsz / 8; i++) {
        uint64_t v = e[i];
        if (!(v & 1)) { where = (uint64_t *)(m->base + v); *where++ += delta; n++; continue; }
        if (!where) die("%s: DT_RELR bitmap entry with no start before it", m->name);
        for (unsigned b = 0; (v >>= 1); b++) if (v & 1) { where[b] += delta; n++; }
        where += 63;
    }
    return n;
}

// The address a symbol relocation of module m binds to, as Horizon's rtld would with the modules loaded now (forced take-over, then the loaded modules in load order, then HLE / stub).
// *other: the module's own definition was taken over by an earlier module's; *weak0: an undefined weak symbol nothing defines, bound to 0
static uint64_t bind_sym(module_t *m, const Elf64_Sym *s, int *other, int *weak0) {
    uint64_t v = (uint64_t)force_lookup(m->strtab + s->st_name);
    *other = *weak0 = 0;
    // Symbols the module defines itself are also looked up globally in load order (the ELF default; Horizon's rtld does the same): the definition of an earlier-loaded module overrides a later one; only local / non-default visibility binds to itself.
    // Engage's main defines its own operator new / delete (Unity's memory manager) and sdk has a copy too (forwarding to malloc / free): previously sdk bound its own delete,
    // so blocks from main's new were freed by sdk's libc++ string code into the SDK heap, and CentralHeap::Free reported NotNMallocPtr
    if (!v && s->st_shndx) {
        uint64_t self = (uint64_t)m->base + s->st_value;
        v = ELF64_ST_BIND(s->st_info) == STB_LOCAL || ELF64_ST_VISIBILITY(s->st_other) != STV_DEFAULT ? self : resolve_sym(m, m->strtab + s->st_name);
        if (!v) v = self;
        *other = v != self;
    }
    // An undefined weak symbol that no module defines and the host does not implement is 0, as Horizon's rtld binds it: the code tests its address before calling it.
    // Octopath Traveler 0's main imports the thread_local init function _ZTHN13LowLevelTasks5FTask10ActiveTaskE weakly; a named stub made it look defined and the game called it
    const char *nm = m->strtab + s->st_name;
    *weak0 = !v && !s->st_shndx && ELF64_ST_BIND(s->st_info) == STB_WEAK && !loaded_sym(nm) && !hle_implements(nm);
    if (!v && !*weak0) v = resolve_sym(m, nm);
    return v;
}

typedef struct { const Elf64_Rela *tab[2]; uint64_t n[2]; uint64_t relr, relrsz; } relocs_t;
static relocs_t relocs_of(const module_t *m) {
    uint64_t rela = 0, relasz = 0, jmprel = 0, pltsz = 0; relocs_t r = {0};
    for (const Elf64_Dyn *d = m->dyn; d->d_tag; d++) switch (d->d_tag) {
        case DT_RELA: rela = d->d_un.d_ptr; break;
        case DT_RELASZ: relasz = d->d_un.d_val; break;
        case DT_JMPREL: jmprel = d->d_un.d_ptr; break;
        case DT_PLTRELSZ: pltsz = d->d_un.d_val; break;
        case DT_RELR: r.relr = d->d_un.d_ptr; break;
        case DT_RELRSZ: r.relrsz = d->d_un.d_val; break;
    }
    r.tab[0] = (const Elf64_Rela *)(m->base + rela); r.tab[1] = (const Elf64_Rela *)(m->base + jmprel);
    r.n[0] = relasz / sizeof(Elf64_Rela); r.n[1] = pltsz / sizeof(Elf64_Rela);
    return r;
}

static void relocate(module_t *m) {
    relocs_t rl = relocs_of(m);
    int cnt[3] = {0}, nint = 0, nweak0 = 0;
    unsigned nrelr = rl.relr ? relr_apply(m, rl.relr, rl.relrsz, (uint64_t)m->base) : 0;
    for (int t = 0; t < 2; t++)
        for (uint64_t i = 0; i < rl.n[t]; i++) {
            const Elf64_Rela *r = &rl.tab[t][i];
            uint64_t *where = (uint64_t *)(m->base + r->r_offset);
            unsigned type = ELF64_R_TYPE(r->r_info), si = ELF64_R_SYM(r->r_info);
            if (type == R_AARCH64_RELATIVE) { *where = (uint64_t)m->base + r->r_addend; cnt[0]++; continue; }
            const Elf64_Sym *s = &m->symtab[si]; int other, weak0;
            uint64_t v = bind_sym(m, s, &other, &weak0);
            if (other && nint++ < 8) LOG("%s: %s bound to an earlier module's definition (%s)", m->name, m->strtab + s->st_name, module_of((void *)v) ? module_of((void *)v)->name : "?");
            if (weak0 && nweak0++ < 8) LOG("%s: undefined weak %s bound to 0", m->name, m->strtab + s->st_name);
            if (type == R_AARCH64_JUMP_SLOT) { *where = v; cnt[2]++; }
            else { *where = v + r->r_addend; cnt[1]++; }       // ABS64 / GLOB_DAT
        }
    if (!m->nro || m->loads <= 1)
        LOG("%s: reloc relative=%d relr=%u abs/glob=%d jump=%d%s", m->name, cnt[0], nrelr, cnt[1], cnt[2], nint ? " (some bound to an earlier module's definition)" : "");
    if (nint > 8) LOG("%s: %d bound to an earlier module's definition in all", m->name, nint);
}

// ---- NRO modules (nn::ro, hle_ro.c) ----
// A game may load modules at run time: nn::ro::LoadModule hands over an NRO image it read from its files (Super Smash Bros. Ultimate: the fighters' code, 98 NROs in data.arc, whose
// exports main imports: 1,045 lua2cpp::create_agent_* functions). iOS runs no code loaded at run time, so the NROs are rewritten offline like the other modules (dm/tools/nro_collect.py,
// patch_nso.py) and listed in <patched dir>/nro.tsv with their SHA-256. All are mapped at start (code read-only + execute from then on); none takes part in symbol lookups until the game
// loads it. A load restores the NRO's data and bss as rewritten (after the first), relocates it against the modules loaded then, in load order (Horizon's rtld does the same), and binds the
// symbol relocations of the modules loaded before it that it defines and nothing loaded defined (Horizon: BindVariables, and functions bound lazily at their first call): main's lua2cpp
// imports are stubs until then. Only data is written, so the same works with code embedded in the iOS executable. An unload binds every relocation that pointed into the NRO again
static void map_image(module_t *m, const char *dir);
static uint8_t g_refused[16][32]; static int g_nrefused;   // NROs the pack refused (online SDKs, nro.tsv rows named "refused")
int nro_refused(const uint8_t sha256[32]) {
    for (int i = 0; i < g_nrefused && i < 16; i++) if (!memcmp(g_refused[i], sha256, 32)) return 1;
    return 0;
}
static FILE *open_nros(const char *dir) {
    char path[1024]; snprintf(path, sizeof path, "%s/nro.tsv", dir);
    const char *off = getenv("DM_NRO");
    if (off && !atoi(off)) { LOG("NRO: loading off (DM_NRO=0): every LoadModule fails"); return NULL; }
    return fopen(path, "r");
}
// Final Fantasy X/X-2 registers 1,432 NROs, exceeding the old 128-slot array before nnMain. Size both tables from the actual manifest before any module pointer escapes;
// never realloc them, since nn::ro handles and the activation list retain module_t pointers. Refused SDK rows need no slot.
static void allocate_modules(int n, FILE *nros) {
    char line[512], name[16];
    if (n <= 0) die("no modules to load");
    if (nros) {
        while (fgets(line, sizeof line, nros)) {
            if (line[0] == '#' || sscanf(line, "%15s", name) != 1 || !strcmp(name, "refused")) continue;
            if (n == INT_MAX) die("too many modules");
            n++;
        }
        if (ferror(nros) || fseek(nros, 0, SEEK_SET)) die("cannot read NRO manifest");
    }
    g_mod_capacity = n;
    g_mod = calloc((size_t)n, sizeof *g_mod); g_loaded = calloc((size_t)n, sizeof *g_loaded);
    if (!g_mod || !g_loaded) die("cannot allocate %d module slots", n);
}
static void preload_nros(const char *dir, FILE *f) {
    char path[1024], line[512]; snprintf(path, sizeof path, "%s/nro.tsv", dir);
    if (!f) return;
    int n0 = g_nmod; size_t data = 0;
    while (fgets(line, sizeof line, f)) {
        if (line[0] == '#' || line[0] == '\n') continue;
        char name[16], hex[65]; unsigned size;
        if (sscanf(line, "%15s %64s %u", name, hex, &size) != 3 || strlen(hex) != 64) die("%s: bad row %s", path, line);
        if (!strcmp(name, "refused")) {   // an online SDK the pack left out (dm/tools/nro_collect.py ONLINE_SDKS): LoadModule refuses its hash
            if (g_nrefused < (int)(sizeof g_refused / sizeof *g_refused)) for (int k = 0; k < 32; k++) sscanf(hex + 2 * k, "%2hhx", &g_refused[g_nrefused][k]);
            g_nrefused++; continue;
        }
        if (g_nmod >= g_mod_capacity) die("%s: NRO manifest grew while loading", path);
        module_t *m = &g_mod[g_nmod];
        strlcpy(m->name, name, sizeof m->name); m->nro = 1; m->nro_size = size;
        for (int k = 0; k < 32; k++) sscanf(hex + 2 * k, "%2hhx", &m->sha256[k]);
        read_layout(m, dir); map_image(m, dir); parse_dynamic(m); register_gates(m, dir);
        // The NRO header gives initialized data separately from bss. Keep only those bytes: bss is known zero before the first load, even for FFX's 925 MB static heap.
        m->pristine_len = *(const uint32_t *)(m->base + 0x34);
        if (*(const uint32_t *)(m->base + 0x30) != m->data_off || m->pristine_len > m->key_page_off - m->data_off) die("%s: NRO data layout mismatch", m->name);
        data += m->pristine_len;
        g_nmod++;
    }
    fclose(f);
    LOG("NRO: %d modules mapped (%s), loaded when the game asks; initialized data %.1f MB, snapshotted on first load", g_nmod - n0, path, data / 1048576.0);
}

module_t *nro_find(const uint8_t sha256[32]) {
    for (int i = 0; i < g_nmod; i++) if (g_mod[i].nro && !memcmp(g_mod[i].sha256, sha256, 32)) return &g_mod[i];
    return NULL;
}

// Bind the symbol relocations of module k again: those whose symbol nm defines (load) or whose slot points into nm (unload). Returns how many changed
static unsigned rebind(module_t *k, module_t *nm, int load) {
    relocs_t rl = relocs_of(k); unsigned n = 0;
    uint64_t lo = (uint64_t)nm->base, hi = lo + nm->size;
    for (int t = 0; t < 2; t++)
        for (uint64_t i = 0; i < rl.n[t]; i++) {
            const Elf64_Rela *r = &rl.tab[t][i];
            unsigned type = ELF64_R_TYPE(r->r_info);
            if (type == R_AARCH64_RELATIVE) continue;
            const Elf64_Sym *s = &k->symtab[ELF64_R_SYM(r->r_info)];
            uint64_t *where = (uint64_t *)(k->base + r->r_offset), add = type == R_AARCH64_JUMP_SLOT ? 0 : (uint64_t)r->r_addend, cur = *where - add;
            if (load ? s->st_shndx || !module_sym(nm, k->strtab + s->st_name) : !(cur >= lo && cur < hi)) continue;
            int other, weak0; uint64_t v = bind_sym(k, s, &other, &weak0);
            if (v != cur) { *where = v + add; n++; }
        }
    return n;
}

// Every load of an NRO, linked or alone, starts from its data as rewritten and a zero bss. A module already loaded is not loaded again: resetting its data under a live
// user (a second CreateJitEnvironment for a plugin whose first environment is not destroyed, a LoadModule of a plugin's image) would pull its state from under it. The first load snapshots the initialized data (only those bytes: no guest code can modify
// an inactive NRO before it, and copying FFX/X-2's 1,432 modules eagerly committed 5.8 GB of mostly unused bss); a reload restores it and zeroes the bss. Call with g_modules_mu held
static void nro_reset_data(module_t *m) {
    if (m->loaded) die("NRO %s: loaded again while it is loaded%s", m->name, m->alone ? " alone (a JIT plugin whose environment was not destroyed)" : "");
    if (!m->pristine) {
        if (!(m->pristine = malloc(m->pristine_len ? m->pristine_len : 1))) die("%s: pristine data copy", m->name);
        memcpy(m->pristine, m->base + m->data_off, m->pristine_len);
    }
    if (m->loads) {
        memcpy(m->base + m->data_off, m->pristine, m->pristine_len);
        memset(m->base + m->data_off + m->pristine_len, 0, m->key_page_off - m->data_off - m->pristine_len);
    }
    m->loads++; m->loaded = 1;
}

void nro_load(module_t *m) {
    pthread_rwlock_wrlock(&g_modules_mu);
    nro_reset_data(m); g_loaded[g_nloaded++] = m;
    relocate(m);
    unsigned n = 0;
    for (int i = 0; i < g_nmod; i++) if (g_mod[i].loaded && !g_mod[i].alone && &g_mod[i] != m) n += rebind(&g_mod[i], m, 1);   // a module loaded alone binds nothing outside itself
    pthread_rwlock_unlock(&g_modules_mu);
    LOG("NRO %s loaded (load %u, base %p): %u imports of the modules loaded before bound to it", m->name, m->loads, m->base, n);
}

// A JIT plugin (hle_jit.c) runs in the jit service's own process on Horizon, beside the game but not linked with it: it is relocated against itself only (its own definitions,
// undefined weak symbols 0; Super Mario 64's EmuSystemJITPlugin.nro has only those and relative relocations) and never takes part in the game's symbol lookups
void nro_load_alone(module_t *m) {
    pthread_rwlock_wrlock(&g_modules_mu);
    nro_reset_data(m); m->alone = 1;
    relocs_t rl = relocs_of(m);
    unsigned nrel = rl.relr ? relr_apply(m, rl.relr, rl.relrsz, (uint64_t)m->base) : 0, nsym = 0;
    for (int t = 0; t < 2; t++)
        for (uint64_t i = 0; i < rl.n[t]; i++) {
            const Elf64_Rela *r = &rl.tab[t][i];
            uint64_t *where = (uint64_t *)(m->base + r->r_offset);
            unsigned type = ELF64_R_TYPE(r->r_info);
            if (type == R_AARCH64_RELATIVE) { *where = (uint64_t)m->base + r->r_addend; nrel++; continue; }
            const Elf64_Sym *s = &m->symtab[ELF64_R_SYM(r->r_info)];
            if (!s->st_shndx && ELF64_ST_BIND(s->st_info) != STB_WEAK) die("%s: %s is not defined in the module, and a module loaded alone binds nothing outside itself", m->name, m->strtab + s->st_name);
            uint64_t v = s->st_shndx ? (uint64_t)m->base + s->st_value : 0;
            *where = type == R_AARCH64_JUMP_SLOT ? v : v + r->r_addend; nsym++;
        }
    pthread_rwlock_unlock(&g_modules_mu);
    LOG("NRO %s loaded alone (load %u, base %p): %u relative relocations, %u to its own or undefined weak symbols", m->name, m->loads, m->base, nrel, nsym);
}

// Its fini has run (the caller's). Deactivated as nro_unload deactivates a linked one, under the same locks and with the same check of stacks borrowing its data; nothing to
// unbind, as no other module was bound to it
void nro_unload_alone(module_t *m) {
    pthread_rwlock_wrlock(&g_modules_mu);
    if (!m->alone) die("NRO %s: unloaded alone but not loaded alone", m->name);
    if (!svc_nro_deactivate(m)) die("NRO %s: cannot unload while a mapped stack borrows its data", m->name);
    m->alone = 0;
    pthread_rwlock_unlock(&g_modules_mu);
    LOG("NRO %s unloaded (it was loaded alone)", m->name);
}

void nro_unload(module_t *m) {
    pthread_rwlock_wrlock(&g_modules_mu);
    if (!svc_nro_deactivate(m)) die("NRO %s: cannot unload while a mapped stack borrows its data", m->name);
    for (int i = 0; i < g_nloaded; i++) if (g_loaded[i] == m) { memmove(g_loaded + i, g_loaded + i + 1, (size_t)(--g_nloaded - i) * sizeof *g_loaded); break; }
    unsigned n = 0;
    for (int i = 0; i < g_nmod; i++) if (g_mod[i].loaded && !g_mod[i].alone) n += rebind(&g_mod[i], m, 0);
    pthread_rwlock_unlock(&g_modules_mu);
    LOG("NRO %s unloaded: %u imports that pointed into it bound again", m->name, n);
}

// DM_LOADHASH=1 (diagnostics): after loading, output an address-independent sha256 per module, to prove that the load results of "early start / no early start" are byte-identical.
// Module base addresses and host ASLR differ every run, and only the values of the relocation slots change with them: copy the image and, using the same relocation table, replace every slot with an address-independent token --
// RELATIVE → (0, addend); symbol target falls in some module → (1 + module number, offset within the module); otherwise (host forced take-over / host symbol) → (name FNV, addend); all other bytes as is.
#include <CommonCrypto/CommonDigest.h>
void loader_hash_log(void) {
    if (!getenv("DM_LOADHASH")) return;
    for (int k = 0; k < g_nmod; k++) {
        module_t *m = &g_mod[k];
        uint8_t *cp = malloc(m->size); memcpy(cp, m->base, m->size);
        uint64_t rela = 0, relasz = 0, jmprel = 0, pltsz = 0, relr = 0, relrsz = 0;
        for (const Elf64_Dyn *d = m->dyn; d->d_tag; d++) switch (d->d_tag) {
            case DT_RELA: rela = d->d_un.d_ptr; break; case DT_RELASZ: relasz = d->d_un.d_val; break;
            case DT_JMPREL: jmprel = d->d_un.d_ptr; break; case DT_PLTRELSZ: pltsz = d->d_un.d_val; break;
            case DT_RELR: relr = d->d_un.d_ptr; break; case DT_RELRSZ: relrsz = d->d_un.d_val; break;
        }
        // DT_RELR slots: subtracting the base makes them address-independent (done on the copy, reusing relr_apply's walk)
        if (relr) { uint8_t *b = m->base; m->base = cp; relr_apply(m, relr, relrsz, -(uint64_t)b); m->base = b; }
        const Elf64_Rela *tabs[2] = {(const Elf64_Rela *)(m->base + rela), (const Elf64_Rela *)(m->base + jmprel)};
        uint64_t sizes[2] = {relasz, pltsz}; unsigned nslot = 0;
        for (int t = 0; t < 2; t++)
            for (uint64_t i = 0; i < sizes[t] / sizeof(Elf64_Rela); i++) {
                const Elf64_Rela *r = &tabs[t][i]; uint64_t tok[1] = {0};
                if (ELF64_R_TYPE(r->r_info) != R_AARCH64_RELATIVE) {
                    uint64_t v = *(const uint64_t *)(m->base + r->r_offset); int hit = 0;
                    for (int j = 0; j < g_nmod; j++) if (v >= (uint64_t)g_mod[j].base && v < (uint64_t)g_mod[j].base + g_mod[j].size) { tok[0] = 1 + j; hit = 1; break; }
                    if (!hit) { const char *nm = m->strtab + m->symtab[ELF64_R_SYM(r->r_info)].st_name; uint64_t h = 0xcbf29ce484222325ull;
                                for (; *nm; nm++) h = (h ^ (uint8_t)*nm) * 0x100000001b3ull; tok[0] = h | 1ull << 63; }
                }
                memcpy(cp + r->r_offset, &tok[0], 8);                // The 8 slot bytes are replaced by the token head; the token tail is appended below in slot order
                nslot++;
            }
        CC_SHA256_CTX c; CC_SHA256_Init(&c); CC_SHA256_Update(&c, cp, (CC_LONG)m->size);
        for (int t = 0; t < 2; t++)                                // Token tails (addend / offset) are appended in slot order, and together with the slot head uniquely determine the slot value
            for (uint64_t i = 0; i < sizes[t] / sizeof(Elf64_Rela); i++) {
                const Elf64_Rela *r = &tabs[t][i]; uint64_t tail = (uint64_t)r->r_addend;
                if (ELF64_R_TYPE(r->r_info) != R_AARCH64_RELATIVE) {
                    uint64_t v = *(const uint64_t *)(m->base + r->r_offset);
                    for (int j = 0; j < g_nmod; j++) if (v >= (uint64_t)g_mod[j].base && v < (uint64_t)g_mod[j].base + g_mod[j].size) { tail = v - (uint64_t)g_mod[j].base; break; }
                }
                CC_SHA256_Update(&c, &tail, 8);
            }
        uint8_t d[32]; CC_SHA256_Final(d, &c); free(cp);
        char hx[65]; for (int i = 0; i < 32; i++) sprintf(hx + 2 * i, "%02x", d[i]);
        LOG("DM_LOADHASH %s size %#zx relocation slots %u sha256 %s", m->name, m->size, nslot, hx);
    }
}

// ---- A served nn::jit image (hle_jit.c, dm/tools/jit_capture.py) ----
// A host that runs no code made at run time (iOS; the Mac with DM_JIT_SERVE=<dir>) serves the JIT plugin's output from an image built on the Mac. Its code reaches the modules
// with PC-relative addresses, so the modules are mapped at the image's canonical layout: one reservation holding the code memory at 0 and every module at the offset jit.tsv gives
// it (mod rows), the distances the image was built for. Modules the layout does not name are mapped as before
static uint8_t *g_jit_base; static uint64_t g_jit_span;
static struct { char name[16]; uint64_t off, size, pre; } g_jit_mod[256]; static int g_njit_mod;
// Where the image is: DM_JIT_SERVE; on iOS also the folder "jit" beside the RomFS folder (the app's jit/, staged with the RomFS). NULL: the plugin runs (the Mac's default)
const char *dm_jit_serve_dir(void) {
    static int init; static char dir[1024];
    if (!init) {
        init = 1; const char *e = getenv("DM_JIT_SERVE");
        if (e && *e) strlcpy(dir, e, sizeof dir);
#if TARGET_OS_IPHONE
        else if (getenv("DM_ROMFS")) {
            snprintf(dir, sizeof dir, "%s", getenv("DM_ROMFS")); char *sl = strrchr(dir, '/'); if (sl) *sl = 0;
            strlcat(dir, "/jit", sizeof dir);
            char t[1100]; snprintf(t, sizeof t, "%s/jit.tsv", dir); if (access(t, R_OK)) dir[0] = 0;
        }
#endif
    }
    return dir[0] ? dir : NULL;
}
uint8_t *dm_jit_layout_base(void) { return g_jit_base; }
static void jit_layout_init(void) {
    const char *d = dm_jit_serve_dir(); if (!d) return;
    char path[1100], line[512]; snprintf(path, sizeof path, "%s/jit.tsv", d);
    FILE *f = fopen(path, "r"); if (!f) die("DM_JIT_SERVE: no %s", path);
    unsigned long long rx = 0, ro = 0, img = 0;
    while (fgets(line, sizeof line, f)) {
        char nm[32]; unsigned long long off, size, pre;
        if (sscanf(line, "layout	%llx	%llx	%llx", &rx, &ro, &img) == 3) continue;
        if (sscanf(line, "mod	%31s	%llx	%llx	%llx", nm, &off, &size, &pre) == 4 && g_njit_mod < 256) {
            strlcpy(g_jit_mod[g_njit_mod].name, nm, 16); g_jit_mod[g_njit_mod].off = off; g_jit_mod[g_njit_mod].size = size; g_jit_mod[g_njit_mod].pre = pre; g_njit_mod++;
            if (off + size > g_jit_span) g_jit_span = off + size;
        }
        if (!strncmp(line, "req	", 4)) break;
    }
    fclose(f);
    if (!rx || !g_njit_mod) die("%s: no layout", path);
#if TARGET_OS_IPHONE
    vm_address_t a = 0;
    if (vm_allocate(mach_task_self(), &a, g_jit_span, VM_FLAGS_ANYWHERE) != KERN_SUCCESS) die("jit layout: cannot reserve %#llx bytes", (unsigned long long)g_jit_span);
    g_jit_base = (uint8_t *)a;
#else
    g_jit_base = mmap(NULL, g_jit_span, PROT_NONE, MAP_PRIVATE | MAP_ANON, -1, 0);
    if (g_jit_base == MAP_FAILED) die("jit layout: cannot reserve %#llx bytes", (unsigned long long)g_jit_span);
#endif
    LOG("jit layout (%s): code memory and %d modules in %#llx bytes at %p", path, g_njit_mod, (unsigned long long)g_jit_span, g_jit_base);
}
// The place of module m in the layout (its base), NULL when the layout does not name it. Its size and front patch area must be those the image was built with
static uint8_t *jit_slot(module_t *m, uint64_t size, uint64_t pre) {
    for (int i = 0; g_jit_base && i < g_njit_mod; i++) if (!strcmp(g_jit_mod[i].name, m->name)) {
        if (g_jit_mod[i].size != size || g_jit_mod[i].pre != pre) die("jit layout: %s is %#llx + %#llx bytes here, %#llx + %#llx in the image: rebuild the image (dm/tools/jit_capture.py)", m->name,
            (unsigned long long)size, (unsigned long long)pre, (unsigned long long)g_jit_mod[i].size, (unsigned long long)g_jit_mod[i].pre);
        return g_jit_base + g_jit_mod[i].off;
    }
    return NULL;
}


#if TARGET_OS_IPHONE
// iOS does not allow code loaded at run time to execute, and Apple allows an executable only one segment with execute permission (ITMS-90999): the image is compiled into this executable by dm/ios/tools/gen_embed.py --
// the two code blocks (original text, patch area) are sections in __TEXT, and W (the rest of ro + data + bss) is a separate RW segment. The three blocks are not adjacent in the file; here one contiguous address range is reserved,
// and they are vm_remap'ed back at their original relative positions: code pages with copy=FALSE (sharing the same signed pages with __TEXT, r-x), W with copy=TRUE (copy-on-write, paged only when used).
// The run-time layout is byte-identical to the original image. Remapping signed pages to a new address and then executing them on iOS is exactly what libffi's trampoline table (FFI_EXEC_TRAMPOLINE_TABLE) does
#include <mach/mach.h>
static void remap_at(module_t *m, vm_address_t to, const void *from, unsigned long size, boolean_t copy, vm_prot_t need) {
    vm_address_t a = to; vm_prot_t cur = 0, max = 0;
    kern_return_t kr = vm_remap(mach_task_self(), &a, size, 0, VM_FLAGS_FIXED | VM_FLAGS_OVERWRITE, mach_task_self(), (vm_address_t)from, copy, &cur, &max, VM_INHERIT_NONE);
    if (kr != KERN_SUCCESS || a != to) die("%s vm_remap %p → %#lx (%#lx bytes) failed: %d", m->name, from, (unsigned long)to, size, kr);
    if ((cur & need) != need) die("%s permissions after vm_remap %#x, missing %#x", m->name, cur, need);
}
// The image the game's embedded sections (modules, NROs, JIT image) are read from (front.h dm_set_game_image_header). getsectiondata takes any loaded image's header and applies its slide
#include "front.h"
static const struct mach_header_64 *g_game_image = DM_HOST_IMAGE;
void dm_set_game_image_header(const void *mh) { g_game_image = mh ? mh : DM_HOST_IMAGE; }
const struct mach_header_64 *dm_game_image_header(void) { return g_game_image; }
#define IMAGE_MH g_game_image
// The NRO modules (loader.c "NRO modules") are packed instead of getting sections of their own: a Mach-O file has at most 255 sections, and Super Smash Bros. Ultimate's 98 NROs would
// take 294. gen_embed.py puts their pieces one after another, each 16K aligned, in __TEXT,__dm_nro_x0 / __DM_NRO_W,__img / __TEXT,__dm_nro_x1, and __DATA,__dm_nro_tab lists them:
// 32 bytes of name, then the offset and length of its x0, W and x1 pieces in their sections (u64 each). A module name never holds an underscore, so these names meet no module's
typedef struct { char name[32]; uint64_t off[3][2]; } nro_ent;
// DM_EMBED_TAG (main.m, an app holding several programs of one game): the running program's sections are tagged (gen_embed.py --tag: __dm<tag><name>x0, …, __dm<tag>_nro_x0)
static const char *embed_tag(void) { const char *t = getenv("DM_EMBED_TAG"); return t ? t : ""; }
static int nro_pieces(const char *name, const uint8_t **x0, unsigned long *z0, const uint8_t **w, unsigned long *zw, const uint8_t **x1, unsigned long *z1) {
    unsigned long zt, s0, sw, s1;
    char st[17], s0n[17], swn[17], s1n[17]; const char *g = embed_tag();
    snprintf(st, sizeof st, "__dm%s_nro_tab", g); snprintf(s0n, sizeof s0n, "__dm%s_nro_x0", g); snprintf(swn, sizeof swn, "__DM%s_NRO_W", g); snprintf(s1n, sizeof s1n, "__dm%s_nro_x1", g);
    const nro_ent *t = (const nro_ent *)getsectiondata(IMAGE_MH, "__DATA", st, &zt);
    const uint8_t *b0 = getsectiondata(IMAGE_MH, "__TEXT", s0n, &s0), *bw = getsectiondata(IMAGE_MH, swn, "__img", &sw), *b1 = getsectiondata(IMAGE_MH, "__TEXT", s1n, &s1);
    if (!t || !b0 || !bw || !b1) return 0;
    for (unsigned long i = 0; i < zt / sizeof *t; i++) if (!strncmp(t[i].name, name, sizeof t[i].name)) {
        *x0 = b0 + t[i].off[0][0]; *z0 = t[i].off[0][1]; *w = bw + t[i].off[1][0]; *zw = t[i].off[1][1]; *x1 = b1 + t[i].off[2][0]; *z1 = t[i].off[2][1];
        return 1;
    }
    return 0;
}
static void map_image(module_t *m, const char *dir) {
    (void)dir;
    char sx0[17], sx1[17], dm[17]; const char *g = embed_tag();
    snprintf(sx0, sizeof sx0, "__dm%s%sx0", g, m->name); snprintf(sx1, sizeof sx1, "__dm%s%sx1", g, m->name); snprintf(dm, sizeof dm, "__DM%s%sW", g, m->name);
    unsigned long z0 = 0, zw = 0, z1 = 0;
    const uint8_t *x0 = NULL, *w = NULL, *x1 = NULL;
    if (m->nro) { if (!nro_pieces(m->name, &x0, &z0, &w, &zw, &x1, &z1)) die("NRO %s: not in the embedded NRO table (__DATA,__dm_nro_tab)", m->name); }
    else { x0 = getsectiondata(IMAGE_MH, "__TEXT", sx0, &z0); w = getsectiondata(IMAGE_MH, dm, "__img", &zw); x1 = getsectiondata(IMAGE_MH, "__TEXT", sx1, &z1); }
    if (!x0 || !w || !x1) die("embedded sections %s / %s / %s missing", sx0, dm, sx1);
    // The back patch area (patch_nso.py TWO) is a fourth section, __dm<name>x2; NROs never have one (nro_pieces holds three pieces)
    unsigned long z2 = 0; const uint8_t *x2 = NULL;
    if (m->back_len) {
        char sx2[17]; snprintf(sx2, sizeof sx2, "__dm%s%sx2", g, m->name);
        if (m->nro || !(x2 = getsectiondata(IMAGE_MH, "__TEXT", sx2, &z2)) || z2 != m->back_len || ((uintptr_t)x2 & 0x3FFF)) die("embedded back patch area %s missing or wrong", sx2);
    }
    // Patch area before the base (patch_off < 0): W ends at the end of data (FILE_IMAGE_LEN); bss and the key page are zero pages from vm_allocate and are not in the executable
    int front = m->patch_off < 0;
    if (z0 + zw != (front ? m->file_image_len : (uint64_t)m->patch_off) || (z0 & 0x3FFF) || (zw & 0x3FFF) || (z1 & 0x3FFF) || ((uintptr_t)x0 & 0x3FFF) || ((uintptr_t)w & 0x3FFF) || ((uintptr_t)x1 & 0x3FFF))
        die("%s embedded section layout mismatch (x0 %#lx w %#lx x1 %#lx, PATCH_OFF %#llx)", m->name, z0, zw, z1, (unsigned long long)m->patch_off);
    m->size = front ? m->image_size : m->patch_off + z1;
    uint64_t pre = front ? (uint64_t)-m->patch_off : 0;
    if (front) m->patch_len = z1;
    vm_address_t base = 0; uint8_t *slot = jit_slot(m, m->size, pre);
    if (slot) base = (vm_address_t)slot - pre;   // inside the jit layout's reservation
    else if (vm_allocate(mach_task_self(), &base, pre + m->size, VM_FLAGS_ANYWHERE) != KERN_SUCCESS) die("%s failed to reserve %#llx bytes of address space", m->name, (unsigned long long)(pre + m->size));
    base += pre;
    remap_at(m, base, x0, z0, FALSE, VM_PROT_READ | VM_PROT_EXECUTE);
    remap_at(m, base + z0, w, zw, TRUE, VM_PROT_READ | VM_PROT_WRITE);
    // A module with nothing to rewrite has an empty patch area (87 of Super Smash Bros. Ultimate's 98 NROs: no x18, SVC or TLS register use); vm_remap refuses 0 bytes
    // (KERN_INVALID_ARGUMENT), which stopped the app at launch on an iPhone at the first such NRO (found in PR #94)
    if (z1) remap_at(m, base + m->patch_off, x1, z1, FALSE, VM_PROT_READ | VM_PROT_EXECUTE);
    if (z2) remap_at(m, base + m->back_off, x2, z2, FALSE, VM_PROT_READ | VM_PROT_EXECUTE);
    m->base = (uint8_t *)base;
    if (front && !m->nro && m->key_page_off > m->file_image_len)
        dm_guest_file_map_bss(m->name, m->base + m->file_image_len, m->key_page_off - m->file_image_len);
    install_key_page(m);
}
static void mod_span_init(int n) { (void)n; }
uint8_t *dm_mod_rtld_slot(size_t *page_out) { (void)page_out; return NULL; }
#else
static uint8_t *g_mod_span;
static size_t g_mod_span_page;

uint8_t *dm_mod_rtld_slot(size_t *page_out) {
    if (!g_mod_span) return NULL;
    if (page_out) *page_out = g_mod_span_page;
    return g_mod_span;
}

// Reserve one contiguous virtual span for startup NSOs not placed by jit_slot: 3 pages at the bottom for an optional
// stand-in rtld (hle_exl.c), then each module in load order (main, subsdk*, mod plugins, sdk) separated by a PROT_NONE
// guard page. Guarantees Horizon's ascending address order (rtld < main < subsdks < sdk) even when small plugins would
// otherwise land in an mmap gap below main, and keeps FAR modules' front patch areas strictly above the rtld slot.
static void mod_span_init(int n) {
    if (n <= 0) return;
    long pg_raw = sysconf(_SC_PAGESIZE);
    size_t pg = pg_raw >= 0x4000 ? (size_t)pg_raw : 0x4000;
    size_t *offs = calloc((size_t)n, sizeof *offs), *lens = calloc((size_t)n, sizeof *lens);
    if (!offs || !lens) { free(offs); free(lens); return; }
    size_t total = 4 * pg;   // [0, 3*pg): optional stand-in rtld; [3*pg, 4*pg): guard page
    int count = 0;
    for (int i = 0; i < n; i++) {
        module_t *m = &g_mod[i];
        uint64_t pre = m->patch_off < 0 ? (uint64_t)-m->patch_off : 0, img;
        if (m->patch_off < 0) img = m->image_size;
        else {
            char path[1024]; snprintf(path, sizeof path, "%s/%s.patched.bin", m->dir, m->name);
            struct stat st;
            if (stat(path, &st) || st.st_size <= 0) continue;
            img = ((uint64_t)st.st_size + 0x3FFFull) & ~0x3FFFull;
        }
        if (jit_slot(m, img, pre)) continue;
        size_t span = (size_t)((pre + img + (uint64_t)pg - 1) & ~((uint64_t)pg - 1));
        offs[i] = total; lens[i] = span;
        total += span + pg;   // one guard page after each module
        count++;
    }
    if (count) {
        uint8_t *base = mmap(NULL, total, PROT_NONE, MAP_PRIVATE | MAP_ANON, -1, 0);
        if (base != MAP_FAILED) {
            g_mod_span = base; g_mod_span_page = pg;
            for (int i = 0; i < n; i++) if (lens[i]) { g_mod[i].span_slot = base + offs[i]; g_mod[i].span_len = lens[i]; }
        }
    }
    free(offs); free(lens);
}

static uint8_t *slurp(const char *path, size_t *n) {
    int fd = open(path, O_RDONLY);
    if (fd < 0) die("open %s", path);
    struct stat st; fstat(fd, &st);
    uint8_t *p = malloc(st.st_size);
    if (read(fd, p, st.st_size) != st.st_size) die("read %s", path);
    close(fd); *n = st.st_size; return p;
}

// Rewriter cuts marked ALIAS_CUT only exist to fit an iPhone's small alias region (mem_alias). On the Mac, whose alias region is at least the Switch's 64 GB (DM_SWITCH_ALIAS),
// restore their original bytes while text is still writable so the game keeps its native reservation layout (docs/reference/memory.md). A smaller DM_ALIAS_SIZE (such as
// build_ipa_from_nsp.py's heap check reproducing an iPhone layout) or DM_KEEP_ALIAS_CUTS=1 (region_check measuring the iPhone binary's reservations) keeps the cuts in place.
static void undo_alias_cuts(module_t *m) {
    if (!m->n_alias_cut) return;
    const char *keep = getenv("DM_KEEP_ALIAS_CUTS");
    if (keep && *keep && strcmp(keep, "0") != 0) {
        LOG("%s: %d cuts for a small alias region kept (DM_KEEP_ALIAS_CUTS=%s)", m->name, m->n_alias_cut, keep);
        return;
    }
    size_t a = dm_alias_size();
    if (a < DM_SWITCH_ALIAS) {
        LOG("%s: %d cuts for a small alias region kept (alias region %#zx, needs %#llx to restore)", m->name, m->n_alias_cut, a, (unsigned long long)DM_SWITCH_ALIAS);
        return;
    }
    for (int i = 0; i < m->n_alias_cut; i++) {
        uint8_t *p = m->base + m->alias_cut[i].off;
        if (m->alias_cut[i].off > m->text_end || m->alias_cut[i].len > m->text_end - m->alias_cut[i].off ||
            memcmp(p, m->alias_cut[i].cut, m->alias_cut[i].len) != 0)
            die("%s: the cut at %#llx does not hold the bytes its ALIAS_CUT row names", m->name, (unsigned long long)m->alias_cut[i].off);
    }
    for (int i = 0; i < m->n_alias_cut; i++) memcpy(m->base + m->alias_cut[i].off, m->alias_cut[i].orig, m->alias_cut[i].len);
    LOG("%s: %d cuts for a small alias region undone (alias region %#zx)", m->name, m->n_alias_cut, a);
}

// Seal the code area immediately after copying into anonymous pages (16 KB pages): [0, text_end) and the patch area are read-only+execute, and from then on any write to the code area crashes on the spot;
// what lies between (ro and data on the same page can only go together) is writable
static void map_image(module_t *m, const char *dir) {
    char path[1024]; snprintf(path, sizeof path, "%s/%s.patched.bin", dir, m->name);
    size_t sz; uint8_t *raw = slurp(path, &sz);
    if (m->patch_off < 0) {
        // Patch area before the base: file = the first part of the image (text + ro + data) + patch area; bss and the key page are anonymous zero pages. The gap from the patch area's end to the base is left inaccessible (PROT_NONE)
        // With a back patch area (patch_nso.py TWO) the file ends with it, BACK_LEN bytes, copied to BACK_OFF in the image
        uint64_t pre = (uint64_t)-m->patch_off, fl = m->file_image_len, bl = m->back_len;
        if (sz < fl + bl) die("%s is shorter than FILE_IMAGE_LEN %#llx + BACK_LEN %#llx", path, (unsigned long long)fl, (unsigned long long)bl);
        m->size = m->image_size; m->patch_len = (sz - bl - fl + 0x3FFF) & ~0x3FFFull;
        if (m->patch_len > pre) die("%s patch area of %#llx bytes does not fit in the %#llx before the base", path, (unsigned long long)m->patch_len, (unsigned long long)pre);
        uint8_t *slot = jit_slot(m, m->size, pre);
        if (!slot && m->span_slot && m->span_len >= pre + m->size) slot = m->span_slot + pre;
        uint8_t *a = mmap(slot ? slot - pre : NULL, pre + m->size, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON | (slot ? MAP_FIXED : 0), -1, 0);
        if (a == MAP_FAILED) die("%s mmap %#llx", m->name, (unsigned long long)(pre + m->size));
        m->base = a + pre;
        memcpy(m->base, raw, fl); memcpy(a, raw + fl, sz - bl - fl); if (bl) memcpy(m->base + m->back_off, raw + sz - bl, bl);
        free(raw);
        if (!m->nro && m->key_page_off > m->file_image_len)
            dm_guest_file_map_bss(m->name, m->base + m->file_image_len, m->key_page_off - m->file_image_len);
        install_key_page(m); undo_alias_cuts(m);
        if (bl && mprotect(m->base + m->back_off, bl, PROT_READ | PROT_EXEC)) die("%s mprotect back patch", m->name);
        uint64_t rx = (m->text_end + 0x3FFF) & ~0x3FFFull;
        if (mprotect(m->base, rx, PROT_READ | PROT_EXEC)) die("%s mprotect text", m->name);
        if (mprotect(a, m->patch_len, PROT_READ | PROT_EXEC)) die("%s mprotect patch", m->name);
        if (pre > m->patch_len && mprotect(a + m->patch_len, pre - m->patch_len, PROT_NONE)) die("%s mprotect gap", m->name);
        return;
    }
    m->size = (sz + 0x3FFF) & ~0x3FFFull;
    uint8_t *slot = jit_slot(m, m->size, 0);
    if (!slot && m->span_slot && m->span_len >= m->size) slot = m->span_slot;
    m->base = mmap(slot, m->size, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON | (slot ? MAP_FIXED : 0), -1, 0);
    if (m->base == MAP_FAILED) die("%s mmap", m->name);
    memcpy(m->base, raw, sz); free(raw); install_key_page(m); undo_alias_cuts(m);
    uint64_t rx = (m->text_end + 0x3FFF) & ~0x3FFFull;
    if (mprotect(m->base, rx, PROT_READ | PROT_EXEC)) die("%s mprotect text", m->name);
    uint64_t po = m->patch_off & ~0x3FFFull;
    if (mprotect(m->base + po, m->size - po, PROT_READ | PROT_EXEC)) die("%s mprotect patch", m->name);
}
#endif

static char g_module_dir[1024];   // the folder the modules were loaded from (dm_module_dir)
const char *dm_module_dir(void) { return g_module_dir; }

// The runtime linker gives each auto-loaded module the address of one shared callback slot.
// nn::ro::InitializeForRuntime writes LookupGlobalManual through that pointer during SDK startup.
static void init_rtld_manual_lookup(module_t *m) {
    static void *lookup;
    const Elf64_Sym *s = module_find_export(m, "_ZN2nn2ro6detail36g_pLookupGlobalManualFunctionPointerE");
    if (s && s->st_value >= m->data_off &&
        s->st_value < m->key_page_off && m->key_page_off - s->st_value >= sizeof(void *))
        *(void ***)(m->base + s->st_value) = &lookup;
}

void load_modules(const char *dir, const char **names, int n) {
    strlcpy(g_module_dir, dir, sizeof g_module_dir);
    // Map everything and parse the symbol tables first, then relocate all at once (cross-module symbols must all be in place first)
    // DM_BOOTPROF: breakdown of ① host loading (milliseconds), to set the upper bound for ③ pre-relocation / mmap
    uint64_t t0 = now_ns(), tm = 0, tp = 0, tg = 0, tr = 0, t;
    FILE *nros = open_nros(dir);
    allocate_modules(n, nros);
    for (int i = 0; i < n; i++) {
        module_t *m = &g_mod[i];
        // "<folder>/<name>": a module from another folder (a mod's code plugin), else one of the module folder
        const char *sl = strrchr(names[i], '/');
        if (sl) { char *d = strndup(names[i], (size_t)(sl - names[i])); if (!d) die("module folder"); m->dir = d; strlcpy(m->name, sl + 1, sizeof m->name); }
        else { m->dir = g_module_dir; strlcpy(m->name, names[i], sizeof m->name); }
        read_layout(m, m->dir);
    }
    create_keys();
    jit_layout_init();
    mod_span_init(n);
    for (int i = 0; i < n; i++) {
        module_t *m = &g_mod[i];
        t = now_ns(); map_image(m, m->dir); tm += now_ns() - t;   // On return the code area is already read-only+execute; from here on the loader only writes data
        if (!i) tsd_check();
        t = now_ns(); parse_dynamic(m); tp += now_ns() - t;
        t = now_ns(); register_gates(m, m->dir); tg += now_ns() - t;
        LOG("%s: base %p size %#zx%s%s", m->name, m->base, m->size, m->dir != g_module_dir ? " from " : "", m->dir != g_module_dir ? m->dir : "");
        m->loaded = 1; g_loaded[g_nloaded++] = m; g_nmod++;
    }
    force_init();
    t = now_ns();
    for (int i = 0; i < g_nmod; i++) {
        relocate(&g_mod[i]);
        init_rtld_manual_lookup(&g_mod[i]);
    }
    tr = now_ns() - t;
    force_check();
    preload_nros(dir, nros);   // mapped now, relocated when the game loads them (hle_ro.c)
    { void hlecount_seal(void); hlecount_seal(); }   // DM_HLECOUNT: relocation done, seal the counting stub pages as read-only executable
    if (getenv("DM_SYMCHECK")) LOG("DM_SYMCHECK: %lu symbol lookups at load time, hash and linear disagree %lu", g_symchk_n, g_symchk_bad);
    if (g_flag.bootprof) LOG("① breakdown: mapping (read + copy + seal pages) %.1f ms, dynamic section parsing %.1f ms, gate registration %.1f ms, relocation + forced takeover %.1f ms, total %.1f ms",
                             tm / 1e6, tp / 1e6, tg / 1e6, tr / 1e6, (now_ns() - t0) / 1e6);
}

// Plays the role of rtld's InitModules (rtld+0x830): call each module's DT_INIT. The order is reverse of the load list:
// modules later in the list are the ones the earlier ones depend on, so the sdk module's DT_INIT, which constructs the
// libc++ globals (std::cout and friends), runs before main's static initializers, which already write to them. Forward
// order crashed Little Busters! Converted Edition at its first log line (std::ostream::write on an unconstructed cout).
// The timing is decided by nn::init::Start: after nninitStartup and _init_libc2, before nnMain (the 4th argument callback of Start).
void run_module_inits(void) {
    for (int i = g_nmod - 1; i >= 0; i--) {
        module_t *m = &g_mod[i];
        if (!m->init || m->nro) continue;   // an NRO's init runs when the game loads it (hle_ro.c)
        LOG("%s: DT_INIT +%#llx (init_array %llu entries)", m->name, m->init, m->init_arraysz / 8);
        ((void (*)(void))(m->base + m->init))();
        dm_exl_sync_all();   // flush any persistent MapProcessMemory views before earlier modules' (e.g. main's) DT_INIT runs
    }
}
