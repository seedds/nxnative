// Exercise the real HLE, forced-takeover and stub indexes with synthetic Mach-O sections; no game files required.
#include "../hle.h"
#include <mach-o/getsect.h>
#include <assert.h>
#include <signal.h>
#include <sys/resource.h>
#include <sys/wait.h>
#include <unistd.h>

static hle_ent entries[4];
static hle_force_ent forces[3];
static hle_force_ent *force_sec = forces; static unsigned long force_sec_n = 3, force_sec_extra;   // the alias phase swaps in its own table
static int have_sections;
static uint8_t *test_section(const struct mach_header_64 *mh, const char *seg, const char *sect, unsigned long *size) {
    (void)mh; assert(!strcmp(seg, "__DATA"));
    *size = 0;
    if (!have_sections) return NULL;
    if (!strcmp(sect, "swhle")) { *size = sizeof entries; return (uint8_t *)entries; }
    assert(!strcmp(sect, "swforce")); *size = force_sec_n * sizeof *force_sec + force_sec_extra; return (uint8_t *)force_sec;
}
#define getsectiondata test_section
#include "../hle.c"
#include "../loader.c"
#undef getsectiondata

struct dm_flags g_flag;
uint64_t unimpl_stubs[MAX_STUB];
uint64_t now_ns(void) { return 0; }
uint64_t guest_ns(void) { return 0; }
uint64_t guest_ticks(void) { return 0; }
void guest_clock_read_wait(void) {}
void dm_clock_poll(uint64_t site, const uint64_t *regs) { (void)site; (void)regs; }
void guest_applet_wait(void) {}
void hlecount_seal(void) {}
int svc_nro_deactivate(module_t *m) { m->loaded = 0; return 1; }   // no memory mappings in this fixture
int dm_guest_file_map_bss(const char *name, void *base, size_t len) { (void)name; (void)base; (void)len; return 0; }
void dm_exl_sync_all(void) {}
void thr_svc_enter(uint64_t *r, uint64_t a) { (void)r; (void)a; }
void thr_svc_leave(void) {}
void dm_spin_wait(uint64_t r, uint64_t a) { (void)r; (void)a; }
uint64_t svc_dispatch(int n, uint64_t *r, uint64_t a) { (void)n; (void)r; (void)a; return 0; }
static const char *wrap_kind, *wrap_name;
static unsigned wraps;
void *hlecount_wrap(const char *kind, const char *name, void *fn) {
    wrap_kind = kind; wrap_name = name; wraps++; return fn;
}

static void reset_sections(void) {
    free(g_hle_idx); g_hle_idx = NULL; g_hle_mask = 0; g_hle_sec = NULL;
    free(g_fidx); g_fidx = NULL; g_fmask = 0;
    free(g_force_hits); g_force_hits = NULL;
}

// Failures run in a child, so duplicate rejection and the hard stub limit are checked without killing the suite.
static void expect_abort(int duplicate) {
    pid_t pid = fork(); assert(pid >= 0);
    if (!pid) {
        struct rlimit lim = {0, 0}; setrlimit(RLIMIT_CORE, &lim);
        freopen("/dev/null", "w", stderr);
        if (duplicate == 2) force_init();   // the alias table set up by the caller: a target that is itself taken over
        else if (duplicate) { forces[2] = forces[0]; force_init(); }
        else resolve_import(NULL, "one_more_missing_symbol");
        _exit(0);
    }
    int status; assert(waitpid(pid, &status, 0) == pid);
    assert(WIFSIGNALED(status) && WTERMSIG(status) == SIGABRT);
}

static void check_language_bindings(void) {
    uint8_t image[0x100] = {0};
    char names[sizeof k_language_list + sizeof k_language_count];
    memcpy(names, k_language_list, sizeof k_language_list);
    memcpy(names + sizeof k_language_list, k_language_count, sizeof k_language_count);
    Elf64_Sym symbols[] = {
        {0}, {.st_name = 0, .st_shndx = 1, .st_value = 4},
        {.st_name = sizeof k_language_list, .st_shndx = 1, .st_value = 8},
    };
    module_t sdk = {.name = "sdk", .base = image, .size = sizeof image, .ro_off = 16,
                    .symtab = symbols, .strtab = names, .nsym = 3};
    module_t *loaded[] = {&sdk};
    g_mod = &sdk; g_nmod = 1; g_loaded = loaded; g_nloaded = 1;
    int list_fallback, count_fallback;
    hle_force_ent hooks[] = {
        {k_language_list, &list_fallback, "test"}, {k_language_count, &count_fallback, "test"},
    };
    force_sec = hooks; force_sec_n = 2;
    const struct { const char *stamp; unsigned symbols; size_t data_off; int native; } cases[] = {
        {"FS_ACCESS: { sdk_version: 20.5.25, spec: Ounce }", 3, sizeof image, 1},
        {"FS_ACCESS: { sdk_version: 22.2.10, spec: Ounce }\n", 3, sizeof image, 1},
        {"FS_ACCESS: { sdk_version: 22.2.11, spec: Ounce }", 3, sizeof image, 0},
        {"FS_ACCESS: { sdk_version: 22.2.10, spec: NX }", 3, sizeof image, 0},
        {"FS_ACCESS: { sdk_version: 22.2.10, spec: Ounce }", 2, sizeof image, 0},
        {"FS_ACCESS: { sdk_version: 22.2.10, spec: Ounce }", 3, 0, 0},
        {"", 3, sizeof image, 0},
    };
    for (size_t i = 0; i < sizeof cases / sizeof *cases; i++) {
        strcpy((char *)image + sdk.ro_off, cases[i].stamp);
        sdk.nsym = cases[i].symbols;
        sdk.data_off = cases[i].data_off;
        force_init();
        int other, weak0;
        Elf64_Sym list_import = {.st_name = symbols[1].st_name};
        Elf64_Sym count_import = {.st_name = symbols[2].st_name};
        assert(bind_sym(&sdk, &list_import, &other, &weak0) == (uint64_t)(cases[i].native ? (void *)(image + 4) : &list_fallback));
        assert(bind_sym(&sdk, &count_import, &other, &weak0) == (uint64_t)(cases[i].native ? (void *)(image + 8) : &count_fallback));
        force_check();
        reset_sections();
    }
    g_mod = NULL; g_nmod = 0; g_loaded = NULL; g_nloaded = 0;
    force_sec = forces; force_sec_n = 3;
}

static void check_sdk_modules(void) {
    uint8_t ro[64] = {0}, ro_zero[64] = {0}, ro_empty[64] = {0};
    strcpy((char *)ro + 16, "NintendoSDK_nnSdk-13_3_5");
    strcpy((char *)ro_zero + 16, "NintendoSDK_nnSdk-0_12_17-Release");
    module_t mods[] = {
        {.name = "main"},
        {.name = "subsdk10"},
        {.name = "subsdk_bad"},
        {.name = "subsdk"},
        {.name = "subsdk2"},
        {.name = "subsdk0", .base = ro, .size = sizeof ro, .ro_off = 16, .key_page_off = sizeof ro},
        {.name = "sdk", .base = ro_zero, .size = sizeof ro_zero, .ro_off = 16, .key_page_off = sizeof ro_zero},
    };
    g_mod = mods; g_nmod = (int)(sizeof mods / sizeof *mods);
    module_t *out[8];
    int n = dm_sdk_modules(out, 8);
    assert(n == 4 && !strcmp(out[0]->name, "sdk") && !strcmp(out[1]->name, "subsdk0") &&
           !strcmp(out[2]->name, "subsdk2") && !strcmp(out[3]->name, "subsdk10"));
    // SDK 0.x (e.g. ARMS 1.0.0 nnSdk-0_12_17) must return 0, stop before subsdk0, and match DM_SDK_OLD.
    pid_t pid = fork(); assert(pid >= 0);
    if (!pid) _exit(dm_sdk_major() == 0 && DM_SDK_OLD(0) ? 0 : 1);
    int st = 0; assert(waitpid(pid, &st, 0) == pid && WIFEXITED(st) && WEXITSTATUS(st) == 0);
    // Missing version string must return -1 (not 0) and take the newer SDKs' side.
    module_t empty_sdk = {.name = "sdk", .base = ro_empty, .size = sizeof ro_empty, .ro_off = 16, .key_page_off = sizeof ro_empty};
    pid = fork(); assert(pid >= 0);
    if (!pid) { g_mod = &empty_sdk; g_nmod = 1; _exit(dm_sdk_major() == -1 && !DM_SDK_OLD(-1) ? 0 : 1); }
    assert(waitpid(pid, &st, 0) == pid && WIFEXITED(st) && WEXITSTATUS(st) == 0);
    // Without an sdk module, dm_sdk_major falls back to subsdk0 in numerical order.
    g_nmod = (int)(sizeof mods / sizeof *mods) - 1;
    n = dm_sdk_modules(out, 8);
    assert(n == 3 && !strcmp(out[0]->name, "subsdk0") && !strcmp(out[1]->name, "subsdk2") && !strcmp(out[2]->name, "subsdk10"));
    assert(dm_sdk_major() == 13 && !DM_SDK_OLD(13));
    g_mod = NULL; g_nmod = 0;
}

static uint32_t insn_str_w(unsigned rt, unsigned rn, size_t off) {
    return 0xB9000000u | ((uint32_t)(off / 4) << 10) | ((uint32_t)rn << 5) | (uint32_t)rt;
}
static uint32_t insn_ldr_x(unsigned rt, unsigned rn, size_t off) {
    return 0xF9400000u | ((uint32_t)(off / 8) << 10) | ((uint32_t)rn << 5) | (uint32_t)rt;
}

static void check_swkbd_workbuf_offset(void) {
    static const char k_u16[] = "_ZN2nn5swkbd14SetInitialTextEPNS0_15ShowKeyboardArgEPKDs";
    static const char k_u8[] = "_ZN2nn5swkbd18SetInitialTextUtf8EPNS0_15ShowKeyboardArgEPKc";
    char names[1 + sizeof k_u16 + sizeof k_u8];
    names[0] = '\0';
    memcpy(names + 1, k_u16, sizeof k_u16);
    memcpy(names + 1 + sizeof k_u16, k_u8, sizeof k_u8);
    const uint32_t u16_name = 1, u8_name = 1 + (uint32_t)sizeof k_u16;

    _Alignas(4) uint8_t img[0x200];
    Elf64_Sym syms[3] = {0};
    module_t sdk = {.name = "sdk", .base = img, .size = sizeof img, .text_end = sizeof img,
                    .symtab = syms, .strtab = names, .nsym = 3};
    g_mod = &sdk; g_nmod = 1;

    // 1. Agreeing SetInitialText (x0) and SetInitialTextUtf8 (x20) across all real offsets and a future one (+0x560).
    // Include SDK 3.5.3's +0x3c0 64-bit decoy load and SDK 7+'s repeated workBuf load.
    const size_t offsets[] = {0x3e0, 0x400, 0x4d0, 0x518, 0x560};
    for (size_t i = 0; i < sizeof offsets / sizeof *offsets; i++) {
        memset(img, 0, sizeof img);
        uint32_t fn16[6] = {
            insn_str_w(8, 0, 0x3c4), insn_str_w(9, 0, 0x3c0),
            insn_ldr_x(10, 0, 0x3c0),             // < 0x3c8 decoy (SDK 3.5.3)
            insn_ldr_x(10, 0, offsets[i]),        // workBuf load #1
            insn_ldr_x(11, 0, offsets[i]),        // repeated workBuf load #2
            0xD65F03C0u,                          // ret
        };
        uint32_t fn8[5] = {
            insn_str_w(8, 20, 0x3c4), insn_str_w(9, 20, 0x3c0),
            insn_ldr_x(8, 31, 0x518),             // sp load must be ignored
            insn_ldr_x(9, 20, offsets[i]),
            0xD65F03C0u,
        };
        memcpy(img + 0x00, fn16, sizeof fn16);
        memcpy(img + 0x80, fn8, sizeof fn8);
        syms[1] = (Elf64_Sym){.st_name = u16_name, .st_info = STB_GLOBAL << 4, .st_shndx = 1, .st_value = 0x00, .st_size = sizeof fn16};
        syms[2] = (Elf64_Sym){.st_name = u8_name,  .st_info = STB_GLOBAL << 4, .st_shndx = 1, .st_value = 0x80, .st_size = sizeof fn8};
        assert(dm_sdk_swkbd_workbuf_offset() == offsets[i]);
    }

    // 2. Single symbol exported (SetInitialText alone, then SetInitialTextUtf8 alone) succeeds.
    sdk.nsym = 2;
    assert(dm_sdk_swkbd_workbuf_offset() == 0x560);
    syms[1] = syms[2];
    assert(dm_sdk_swkbd_workbuf_offset() == 0x560);

    // 3. Disagreement between SetInitialText and SetInitialTextUtf8 fails closed (0).
    sdk.nsym = 3;
    uint32_t fn16_4d0[4] = {insn_str_w(8, 0, 0x3c4), insn_str_w(9, 0, 0x3c0), insn_ldr_x(10, 0, 0x4d0), 0xD65F03C0u};
    uint32_t fn8_518[4]  = {insn_str_w(8, 20, 0x3c4), insn_str_w(9, 20, 0x3c0), insn_ldr_x(10, 20, 0x518), 0xD65F03C0u};
    memcpy(img + 0x00, fn16_4d0, sizeof fn16_4d0);
    memcpy(img + 0x80, fn8_518, sizeof fn8_518);
    syms[1] = (Elf64_Sym){.st_name = u16_name, .st_info = STB_GLOBAL << 4, .st_shndx = 1, .st_value = 0x00, .st_size = sizeof fn16_4d0};
    syms[2] = (Elf64_Sym){.st_name = u8_name,  .st_info = STB_GLOBAL << 4, .st_shndx = 1, .st_value = 0x80, .st_size = sizeof fn8_518};
    assert(dm_sdk_swkbd_workbuf_offset() == 0);

    // 4. Ambiguous loads (>= 0x3c8 with two different offsets) in one function fail closed.
    uint32_t fn_ambig[5] = {insn_str_w(8, 0, 0x3c4), insn_str_w(9, 0, 0x3c0), insn_ldr_x(10, 0, 0x518), insn_ldr_x(11, 0, 0x520), 0xD65F03C0u};
    memcpy(img + 0x00, fn_ambig, sizeof fn_ambig);
    syms[1].st_size = sizeof fn_ambig; sdk.nsym = 2;
    assert(dm_sdk_swkbd_workbuf_offset() == 0);

    // 5. Missing +0x3c0 store or mismatched base register fails closed.
    uint32_t fn_badreg[4] = {insn_str_w(8, 0, 0x3c4), insn_str_w(9, 1, 0x3c0), insn_ldr_x(10, 0, 0x518), 0xD65F03C0u};
    memcpy(img + 0x00, fn_badreg, sizeof fn_badreg);
    syms[1].st_size = sizeof fn_badreg;
    assert(dm_sdk_swkbd_workbuf_offset() == 0);

    // 6. Out-of-bounds or unaligned symbol fails closed.
    memcpy(img + 0x00, fn16_4d0, sizeof fn16_4d0);
    syms[1].st_size = sizeof fn16_4d0;
    syms[1].st_value = sizeof img - 4;
    assert(dm_sdk_swkbd_workbuf_offset() == 0);
    syms[1].st_value = 2;
    assert(dm_sdk_swkbd_workbuf_offset() == 0);

    // 7. Falls through from an sdk without swkbd symbols to subsdk0 that exports them.
    syms[1].st_value = 0;
    module_t mods[2] = {
        {.name = "sdk"},
        {.name = "subsdk0", .base = img, .size = sizeof img, .text_end = sizeof img, .symtab = syms, .strtab = names, .nsym = 2},
    };
    g_mod = mods; g_nmod = 2;
    assert(dm_sdk_swkbd_workbuf_offset() == 0x4d0);

    g_mod = NULL; g_nmod = 0;
}

static int run_check_tables_capture(char *buf, size_t cap) {
    fflush(stderr);
    int pfd[2];
    int pr = pipe(pfd); assert(!pr);
    int saved = dup(STDERR_FILENO); assert(saved >= 0);
    int dr = dup2(pfd[1], STDERR_FILENO); assert(dr >= 0);
    close(pfd[1]);
    int rc = dm_check_tables();
    fflush(stderr);
    dr = dup2(saved, STDERR_FILENO); assert(dr >= 0);
    close(saved);
    ssize_t n = read(pfd[0], buf, cap - 1);
    close(pfd[0]);
    buf[n > 0 ? n : 0] = 0;
    return rc;
}

static void check_tables_selfcheck(void) {
    char err[1024];
    int dummy = 0;
    hle_force_ent ok[] = {
        {"_ZN2nn2vi10InitializeEv", &dummy, "vi", NULL},
        {"_ZN2nn9bluetooth13InitializeBleEv", &dummy, "ble", NULL},
        {"_ZN2nn5codec19HardwareOpusDecoder5ResetEv", NULL, "alias", "_ZN2nn5codec11OpusDecoder5ResetEv"},
    };
    have_sections = 1; force_sec = ok; force_sec_n = 3; force_sec_extra = 0;
    int rc = run_check_tables_capture(err, sizeof err);
    assert(rc == 0 && !err[0]);

    // Empty section fails the build-time self-check.
    have_sections = 0;
    rc = run_check_tables_capture(err, sizeof err);
    assert(rc == 1 && strstr(err, "empty"));

    // Duplicate + alias-to-taken-over are both reported in one pass without aborting.
    hle_force_ent dup_and_alias[] = {
        {"_ZN2nn2vi10InitializeEv", &dummy, "vi", NULL},
        {"_ZN2nn9bluetooth13InitializeBleEv", &dummy, "ble 1", NULL},
        {"_ZN2nn9bluetooth13InitializeBleEv", &dummy, "ble 2", NULL},
        {"_ZN2nn5codec3BadEv", NULL, "alias to taken over", "_ZN2nn2vi10InitializeEv"},
    };
    have_sections = 1; force_sec = dup_and_alias; force_sec_n = 4;
    rc = run_check_tables_capture(err, sizeof err);
    assert(rc == 1 && strstr(err, "_ZN2nn9bluetooth13InitializeBleEv") && strstr(err, "forced alias _ZN2nn5codec3BadEv"));

    // Malformed entries (missing fn/to, both fn and to, NULL why, NULL name) are rejected.
    hle_force_ent bad_entries[] = {
        {"missing_impl", NULL, "bad", NULL},
        {"both_fn_and_to", &dummy, "bad", "target"},
        {"missing_why", &dummy, NULL, NULL},
        {NULL, &dummy, "bad", NULL},
    };
    force_sec = bad_entries; force_sec_n = 4;
    rc = run_check_tables_capture(err, sizeof err);
    assert(rc == 1 && strstr(err, "malformed"));

    // Misaligned section size is rejected.
    force_sec = ok; force_sec_n = 3; force_sec_extra = 1;
    rc = run_check_tables_capture(err, sizeof err);
    assert(rc == 1 && strstr(err, "not a multiple"));

    force_sec = forces; force_sec_n = 3; force_sec_extra = 0; have_sections = 0;
}

int main(void) {
    // Empty/missing sections must still give misses after lazy initialization.
    assert(!hle_implements("absent")); assert(!hle_implements("absent"));
    force_init(); assert(!force_lookup("absent")); reset_sections();

    // Three different names in the same initial bucket exercise probing and a duplicate behind a collision.
    char names[3][32]; unsigned found = 0;
    for (unsigned i = 0; found < 3; i++) {
        char candidate[32]; snprintf(candidate, sizeof candidate, "symbol_%u", i);
        if ((name_h(candidate) & 15) == 15) strcpy(names[found++], candidate);
    }
    int values[5];   // [4]: the alias phase's taken-over function
    entries[0] = (hle_ent){names[0], &values[0]};
    entries[1] = (hle_ent){names[1], &values[1]};
    entries[2] = (hle_ent){names[1], &values[2]};
    entries[3] = (hle_ent){names[2], &values[3]};
    for (unsigned i = 0; i < 3; i++) forces[i] = (hle_force_ent){names[i], &values[i], "test"};
    have_sections = 1; force_init();
    for (unsigned i = 0; i < 3; i++) {
        unsigned before = wraps;
        assert(hle_implements(names[i]) && wraps == before);
        uint64_t want = (uint64_t)&values[i == 2 ? 3 : i];
        assert(resolve_import(NULL, names[i]) == want);
        assert(!strcmp(wrap_kind, "HLE") && !strcmp(wrap_name, names[i]));
        assert(force_lookup(names[i]) == &values[i]);
        assert(!strcmp(wrap_kind, "FORCE") && !strcmp(wrap_name, names[i]));
        assert(g_force_hits[i] == 1);
    }
    assert(!hle_implements("absent") && !force_lookup("absent") && !g_nstub);
    assert(force_lookup(names[0]) == &values[0] && g_force_hits[0] == 2);
    expect_abort(1);

    // Fill through every growth boundary, then query in reverse using different pointers to the same names.
    static char missing[MAX_STUB][32];
    for (unsigned i = 0; i < MAX_STUB; i++) {
        snprintf(missing[i], sizeof missing[i], "missing_%u", i);
        assert(resolve_import(NULL, missing[i]) == (uint64_t)&unimpl_stubs[i]);
        assert(!strcmp(wrap_kind, "STUB") && !strcmp(wrap_name, missing[i]));
    }
    for (unsigned i = MAX_STUB; i-- > 0;) {
        char copy[32]; strcpy(copy, missing[i]);
        assert(resolve_import(NULL, copy) == (uint64_t)&unimpl_stubs[i]);
    }
    assert(g_nstub == MAX_STUB); expect_abort(0);
    reset_sections();

    // Guest aliases (hle.h HLE_FORCE_ALIAS): a reference to the hardware member binds to the loaded module's software member, even where the module defines the hardware one itself
    // (as the sdk does); an alias whose target no module defines leaves the binding as it was; an alias to a taken-over name stops loading
    static uint8_t image[0x100];
    static const char strtab[] = "\0hw_member\0sw_member\0";
    static Elf64_Sym symtab[3];
    symtab[1] = (Elf64_Sym){.st_name = 1, .st_shndx = 1, .st_value = 0x80};
    symtab[2] = (Elf64_Sym){.st_name = 11, .st_shndx = 1, .st_value = 0x40};
    static module_t mod; mod.base = image; mod.symtab = symtab; mod.strtab = strtab; mod.nsym = 3; build_symhash(&mod);
    static module_t *loaded[1]; loaded[0] = &mod; g_loaded = loaded; g_nloaded = 1;
    static hle_force_ent aliases[3];
    aliases[0] = (hle_force_ent){"hw_member", NULL, "test", "sw_member"};
    aliases[1] = (hle_force_ent){"hw_orphan", NULL, "test", "sw_orphan"};
    aliases[2] = (hle_force_ent){"forced_fn", &values[4], "test", NULL};
    force_sec = aliases; force_sec_n = 3; have_sections = 1; force_init();
    assert(force_lookup("hw_member") == image + 0x40 && !strcmp(wrap_kind, "ALIAS") && !strcmp(wrap_name, "hw_member") && g_force_hits[0] == 1);
    int other, weak0;
    assert(bind_sym(&mod, &symtab[1], &other, &weak0) == (uint64_t)(image + 0x40) && !other && !weak0);   // the module's own hw_member loses to the alias
    assert(bind_sym(&mod, &symtab[2], &other, &weak0) == (uint64_t)(image + 0x40));                      // the software member itself is untouched
    assert(!force_lookup("hw_orphan") && g_force_hits[1] == 1);
    assert(force_lookup("forced_fn") == &values[4]);
    aliases[1] = (hle_force_ent){"hw_bad", NULL, "test", "forced_fn"};
    expect_abort(2);
    g_loaded = NULL; g_nloaded = 0; force_sec = forces; force_sec_n = 3;
    reset_sections();
    check_language_bindings();
    check_sdk_modules();
    check_swkbd_workbuf_offset();
    check_tables_selfcheck();
    puts("swkbd work-buffer locator: decodes SDK 1/3-5/6-16/18+/future offsets and fails closed on mismatch/ambiguity/bounds: OK");
    puts("Build-time table self-check: valid table accepted; empty, duplicate, bad alias, malformed and misaligned rejected: OK");
    puts("Language list and count: verified SDK exports and paired host fallback: OK");
    puts("Guest aliases: bound to the loaded definition over the module's own, orphan left as bound, alias to a taken-over name rejected: OK");
    puts("Symbol indexes: collisions, duplicate precedence/rejection, misses, wrappers and 4096 reusable stubs: OK");
    return 0;
}
