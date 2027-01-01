// The "mods:" block the host logs at start (hle_mods.c dm_mods_report): ExeFS patches baked into a module (its exefs.tsv, checked against the module's build ID), RomFS and add-on
// content overlay folders (missing ones red and not counted, add-on content by index), code modules from outside the module folder, the cheats that run (plain ones turned on
// and master codes unless safe mode holds them, at most 32 lines, none when the master switch is off), and the closing count or "none".
#define DM_LOG_IMPL
#include "../hle_mods.c"
#include <ftw.h>
#include <stdarg.h>
#include <stdio.h>
#include <unistd.h>

static char g_log[16384];
void dm_log(const char *fmt, ...) {
    size_t l = strlen(g_log);
    va_list ap; va_start(ap, fmt);
    vsnprintf(g_log + l, sizeof g_log - l, fmt, ap);
    va_end(ap);
    strlcat(g_log, "\n", sizeof g_log);
}

static int rm_tree_entry(const char *p, const struct stat *st, int type, struct FTW *w) { (void)st; (void)type; (void)w; return remove(p); }

static module_t test_mods[4];
module_t *g_mod = test_mods;
int g_nmod;
struct dm_flags g_flag;
static char g_dir[1024], g_plugin_dir[1100];
const char *dm_module_dir(void) { return g_dir; }

// The cheat engine as the menu sees it (hle_cheats.c accessors)
static struct { const char *name; int kind, on; } g_cheats[40];
static int g_ncheats, g_found, g_master = 1, g_safe;
int dm_cheats_found(void) { return g_found; }
int dm_cheats_master(void) { return g_master; }
int dm_cheats_safe(void) { return g_safe; }
int dm_cheats_ncheats(void) { return g_ncheats; }
int dm_cheat_kind_at(int i) { return g_cheats[i].kind; }
int dm_cheat_on_at(int i) { return g_cheats[i].on; }
const char *dm_cheat_name_at(int i) { return g_cheats[i].name; }

static int checks, failed;
#define CHECK(c, what) do { checks++; if (!(c)) { failed++; fprintf(stderr, "FAIL: %s\n--- log ---\n%s", what, g_log); } } while (0)
static int has(const char *s) { return strstr(g_log, s) != NULL; }
static int count(const char *s) { int n = 0; for (const char *p = g_log; (p = strstr(p, s)); p += strlen(s)) n++; return n; }

static void put(const char *path, const char *text) {
    FILE *f = fopen(path, "w");
    if (!f || fputs(text, f) < 0 || fclose(f)) { perror(path); exit(1); }
}

static void module(int i, const char *name, const char *dir, const char *build) {
    memset(&test_mods[i], 0, sizeof test_mods[i]);
    strlcpy(test_mods[i].name, name, sizeof test_mods[i].name);
    test_mods[i].dir = dir;
    strlcpy(test_mods[i].build_id, build, sizeof test_mods[i].build_id);
}

int main(void) {
    const char *tmp = getenv("TMPDIR");
    snprintf(g_dir, sizeof g_dir, "%s/t_mods.XXXXXX", tmp && *tmp ? tmp : "/tmp");
    if (!mkdtemp(g_dir)) { perror("mkdtemp"); return 1; }
    char p[1300], ov[1300], aoc0[1300], aoc2[1300], aoc10[1300], aoc2500[1300], g_dir_copy[1024], spec[4000];
    snprintf(g_plugin_dir, sizeof g_plugin_dir, "%s/mod/exefs/nxnative", g_dir);
    strlcpy(g_dir_copy, g_dir, sizeof g_dir_copy);
    snprintf(p, sizeof p, "%s/mod", g_dir); mkdir(p, 0755);
    snprintf(p, sizeof p, "%s/mod/exefs", g_dir); mkdir(p, 0755);
    mkdir(g_plugin_dir, 0755);
    snprintf(ov, sizeof ov, "%s/mod/romfs", g_dir); mkdir(ov, 0755);
    snprintf(aoc0, sizeof aoc0, "%s/aoc0", g_dir); mkdir(aoc0, 0755);
    snprintf(aoc2, sizeof aoc2, "%s/aoc2", g_dir); mkdir(aoc2, 0755);
    snprintf(aoc10, sizeof aoc10, "%s/aoc10", g_dir); mkdir(aoc10, 0755);
    snprintf(aoc2500, sizeof aoc2500, "%s/aoc2500", g_dir); mkdir(aoc2500, 0755);
    unsetenv("DM_ROMFS_OVERLAY");

    // 1. Nothing: the closing line says so
    module(0, "main", g_dir, "00112233445566778899aabbccddeeff"); g_nmod = 1;
    g_log[0] = 0; dm_mods_report();
    CHECK(has("[dm] mods: none (no ExeFS patch baked in, no RomFS or add-on content overlay, no code plugin, no cheat on)\n"), "no mods: one 'none' line");
    CHECK(count("mods:") == 1, "no mods: nothing else");

    // 2. One of each, with what must stay out
    snprintf(p, sizeof p, "%s/main.exefs.tsv", g_dir);
    put(p, "# main 00112233445566778899AABBCCDDEEFF: ExeFS code patches baked in by patch_nso.py (exefs_patch.py): fnv64 of the file, its name, its path\n"
           "0123456789abcdef\t60fps.pchtxt\t/Users/someone/mods/60fps.pchtxt\n"
           "fedcba9876543210\tAABBCCDD.ips\t/Users/someone/mods/AABBCCDD.ips\n"
           "no tab on this line\n");
    snprintf(p, sizeof p, "%s/sdk.exefs.tsv", g_dir);
    put(p, "# sdk ffeeddccbbaa99887766554433221100: ExeFS code patches baked in\n1111111111111111\tstale.ips\t/x/stale.ips\n");
    module(1, "sdk", g_dir_copy, "0000000000000000000000000000aaaa");
    module(2, "subsdk9", g_plugin_dir, "");
    g_nmod = 3;
    snprintf(spec, sizeof spec, "%s:%s/missing", ov, g_dir);
    setenv("DM_ROMFS_OVERLAY", spec, 1);
    setenv("DM_AOC_OVERLAY_2500", aoc2500, 1);
    setenv("DM_AOC_OVERLAY_10", aoc10, 1);
    setenv("DM_AOC_OVERLAY_2", aoc2, 1);
    setenv("DM_AOC_OVERLAY_0", aoc0, 1);
    setenv("DM_AOC_OVERLAY_x", aoc2, 1);   // not an index: left out
    setenv("DM_AOC_OVERLAY_007", aoc2, 1);   // not the name the add-on content mount looks up (DM_AOC_OVERLAY_7): left out
    g_found = 1;
    g_cheats[0].name = "Infinite health"; g_cheats[0].kind = 0; g_cheats[0].on = 1;
    g_cheats[1].name = "Moon jump"; g_cheats[1].kind = 0; g_cheats[1].on = 0;
    g_cheats[2].name = "Master code"; g_cheats[2].kind = 1; g_cheats[2].on = 1;
    g_cheats[3].name = "Broken"; g_cheats[3].kind = 2; g_cheats[3].on = 1;
    g_cheats[4].name = "-- credits --"; g_cheats[4].kind = 3; g_cheats[4].on = 0;
    g_ncheats = 5;
    g_log[0] = 0; dm_mods_report();
    CHECK(has("[dm] mods: ExeFS patch 60fps.pchtxt baked into main (fnv64 0123456789abcdef)\n"), "exefs: first patch, by name and hash");
    CHECK(has("[dm] mods: ExeFS patch AABBCCDD.ips baked into main (fnv64 fedcba9876543210)\n"), "exefs: second patch");
    CHECK(!has("/Users/someone"), "exefs: the packing machine's path stays out");
    CHECK(!has("stale.ips") && has("[dm] [RED] mods: sdk.exefs.tsv is for build ffeeddccbbaa99887766554433221100, the module is build 0000000000000000000000000000aaaa"), "exefs: a table of another build is red and not listed");
    snprintf(p, sizeof p, "[dm] mods: RomFS overlay %s\n", ov);
    CHECK(has(p), "romfs: the overlay folder");
    snprintf(p, sizeof p, "[dm] [RED] mods: RomFS overlay %s/missing is not a folder: nothing is read from it\n", g_dir);
    CHECK(has(p), "romfs: a missing folder is red");
    char *a0 = strstr(g_log, "add-on content 0 overlay "), *a2 = strstr(g_log, "add-on content 2 overlay "),
         *a10 = strstr(g_log, "add-on content 10 overlay "), *a2500 = strstr(g_log, "add-on content 2500 overlay ");
    CHECK(a0 && a2 && a10 && a2500 && a0 < a2 && a2 < a10 && a10 < a2500, "aoc: sorted numerically by index (0, 2, 10, 2500)");
    CHECK(count("mods: add-on content ") == 4, "aoc: a variable that is not an index, or not as the mount spells it, is left out");
    snprintf(p, sizeof p, "[dm] mods: code plugin %s/subsdk9\n", g_plugin_dir);
    CHECK(has(p), "plugin: the module from outside the module folder");
    CHECK(count("code plugin ") == 1, "plugin: only the mod's, not the game's modules (even with a distinct buffer holding the module folder)");
    CHECK(has("[dm] mods: cheat on: Infinite health\n"), "cheats: the plain cheat that is on");
    CHECK(has("[dm] mods: master code on: Master code\n"), "cheats: a master code runs every pass, so it is listed");
    CHECK(!has("Moon jump") && !has("Broken") && !has("credits"), "cheats: off, broken and label rows stay out");
    CHECK(has("[dm] mods: 2 ExeFS patches baked in, 1 RomFS overlay, 4 add-on content overlays, 1 code plugin, 2 cheats on\n"), "the closing count");

    // 2b. Safe mode holds the master codes; a plain cheat turned on still counts
    g_safe = 1;
    g_log[0] = 0; dm_mods_report();
    CHECK(!has("Master code") && has("[dm] mods: cheat on: Infinite health\n") && has(", 1 cheat on\n"), "safe mode: masters wait, so they are not listed");
    g_safe = 0;

    // 3. The master switch off: no cheat runs
    g_master = 0;
    unsetenv("DM_ROMFS_OVERLAY"); unsetenv("DM_AOC_OVERLAY_0"); unsetenv("DM_AOC_OVERLAY_2"); unsetenv("DM_AOC_OVERLAY_10"); unsetenv("DM_AOC_OVERLAY_2500"); unsetenv("DM_AOC_OVERLAY_x"); unsetenv("DM_AOC_OVERLAY_007");
    g_nmod = 1; snprintf(p, sizeof p, "%s/main.exefs.tsv", g_dir); unlink(p);
    g_log[0] = 0; dm_mods_report();
    CHECK(has("[dm] mods: cheats: the master switch is off, so no cheat runs\n") && !has("cheat on:"), "master off: one line, no cheat listed");
    CHECK(has("[dm] mods: none ("), "master off: nothing counted");

    // 4. More cheats on than the block lists
    g_master = 1; g_ncheats = 40;
    static char names[40][16];
    for (int i = 0; i < 40; i++) { snprintf(names[i], sizeof names[i], "c%02d", i); g_cheats[i].name = names[i]; g_cheats[i].kind = 0; g_cheats[i].on = 1; }
    g_log[0] = 0; dm_mods_report();
    CHECK(count("mods: cheat on: ") == 32 && has("cheat on: c31\n") && !has("cheat on: c32\n"), "many cheats: the first 32 listed");
    CHECK(has("[dm] mods: 8 more cheats on\n") && has(", 40 cheats on\n"), "many cheats: the rest counted");

    if (nftw(g_dir, rm_tree_entry, 16, FTW_DEPTH | FTW_PHYS)) fprintf(stderr, "cleanup of %s failed\n", g_dir);
    printf("t_mods: %d checks, %d failed\n", checks, failed);
    return failed != 0;
}
