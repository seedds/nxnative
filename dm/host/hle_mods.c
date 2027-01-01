// The mods a run starts with, listed once (main.c, right after host_preload finishes/joins so iOS launcher setenv calls are done), one "mods:" line each: an ExeFS code patch
// baked into a module (<module>.exefs.tsv, which patch_nso.py writes beside the rewritten module when --exefs-patches baked any in; named by file name and FNV-1a 64 hash, not
// by the packing machine's path), a RomFS overlay folder (DM_ROMFS_OVERLAY, in the order the RomFS mount searches them; the iPhone app's mods/<NNN> folders arrive there too),
// an add-on content overlay folder (DM_AOC_OVERLAY_<index>, sorted numerically by index), a code module loaded from outside the module folder (a mod's prepared exefs/nxnative
// plugin, hle_exl.c dm_exl_mod_modules), a cheat that runs (master codes too); then one line that counts them, or says there are none. scripts/bug_report.py copies the block
// into its report. The list is what the run starts with (an external cheat file change later logs its own "cheats:" line in hle_cheats.c).
#include "hle.h"
#include <ctype.h>
#include <errno.h>
#include <limits.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <sys/stat.h>

extern char **environ;

enum { MODS_CHEAT_LINES = 32 };

// The patches one module's exefs.tsv lists ("# <module> <build ID>: …" header, then "<fnv64>\t<file name>\t<path>" rows); a table of another build lists none
static int mods_exefs(const module_t *m) {
    char p[1100], line[1400];
    snprintf(p, sizeof p, "%s/%s.exefs.tsv", m->dir, m->name);
    FILE *f = fopen(p, "r");
    if (!f) return 0;
    int n = 0;
    while (fgets(line, sizeof line, f)) {
        line[strcspn(line, "\r\n")] = 0;
        if (line[0] == '#') {
            char mod[64], bid[64];
            if (sscanf(line, "# %63s %63[0-9a-fA-F]", mod, bid) == 2 && m->build_id[0] && strcasecmp(bid, m->build_id)) {
                LOG("[RED] mods: %s.exefs.tsv is for build %s, the module is build %s: its patches are not listed", m->name, bid, m->build_id);
                break;
            }
            continue;
        }
        char *file = strchr(line, '\t');
        if (!file || line[0] == 0) continue;
        *file++ = 0;
        char *path = strchr(file, '\t');
        if (path) *path = 0;
        if (!*file) continue;
        LOG("mods: ExeFS patch %s baked into %s (fnv64 %s)", file, m->name, line);
        n++;
    }
    fclose(f);
    return n;
}

// The folders of one overlay list (<dir>[:<dir>…]): a folder that is not there is a red line and is not counted
static int mods_overlay(const char *what, const char *spec) {
    if (!spec || !*spec) return 0;
    char *list = strdup(spec);
    if (!list) return 0;
    int n = 0;
    for (char *save = NULL, *d = strtok_r(list, ":", &save); d; d = strtok_r(NULL, ":", &save)) {
        struct stat st;
        if (stat(d, &st) || !S_ISDIR(st.st_mode)) { LOG("[RED] mods: %s %s is not a folder: nothing is read from it", what, d); continue; }
        LOG("mods: %s %s", what, d);
        n++;
    }
    free(list);
    return n;
}

typedef struct { int index; const char *dirs; } aoc_env_t;

static int aoc_env_cmp(const void *a, const void *b) {
    int x = ((const aoc_env_t *)a)->index, y = ((const aoc_env_t *)b)->index;
    return (x > y) - (x < y);
}

// DM_AOC_OVERLAY_<index> entries walked once from environ (matching hle_fs.c aoc_overlay_env's "%d" spelling: non-negative int, no leading zero on multi-digit indexes)
static int mods_aoc_overlays(void) {
    aoc_env_t *list = NULL;
    size_t n = 0, cap = 0;
    for (char **e = environ; e && *e; e++) {
        if (strncmp(*e, "DM_AOC_OVERLAY_", 15)) continue;
        const char *num = *e + 15;
        if (!isdigit((unsigned char)*num)) continue;
        if (num[0] == '0' && num[1] != '=') continue;
        errno = 0;
        char *end = NULL;
        long idx = strtol(num, &end, 10);
        if (!end || *end != '=' || errno || idx < 0 || idx > INT_MAX || !end[1]) continue;
        if (n == cap) {
            size_t ncap = cap ? cap * 2 : 8;
            aoc_env_t *grown = realloc(list, ncap * sizeof *grown);
            if (!grown) break;
            list = grown; cap = ncap;
        }
        list[n++] = (aoc_env_t){ (int)idx, end + 1 };
    }
    if (n > 1) qsort(list, n, sizeof *list, aoc_env_cmp);
    int aoc = 0;
    for (size_t i = 0; i < n; i++) {
        char what[48];
        snprintf(what, sizeof what, "add-on content %d overlay", list[i].index);
        aoc += mods_overlay(what, list[i].dirs);
    }
    free(list);
    return aoc;
}

void dm_mods_report(void) {
    int patches = 0, romfs = 0, aoc = 0, plugins = 0, cheats = 0;
    const char *mdir = dm_module_dir();
    for (int i = 0; i < g_nmod; i++) if (!g_mod[i].nro && g_mod[i].dir) patches += mods_exefs(&g_mod[i]);
    romfs = mods_overlay("RomFS overlay", getenv("DM_ROMFS_OVERLAY"));
    aoc = mods_aoc_overlays();
    for (int i = 0; i < g_nmod; i++) {
        if (g_mod[i].nro || !g_mod[i].dir || (mdir && !strcmp(g_mod[i].dir, mdir))) continue;
        LOG("mods: code plugin %s/%s", g_mod[i].dir, g_mod[i].name);
        plugins++;
    }
    if (dm_cheats_found() && !dm_cheats_master()) LOG("mods: cheats: the master switch is off, so no cheat runs");
    else if (dm_cheats_found()) {
        // What runs (hle_cheats.c pass_runs): the master codes, unless safe mode holds them, and the plain cheats turned on; labels and broken entries never run
        int safe = dm_cheats_safe();
        for (int i = 0; i < dm_cheats_ncheats(); i++) {
            int kind = dm_cheat_kind_at(i);
            if (!(kind == 1 && !safe) && !(kind == 0 && dm_cheat_on_at(i))) continue;
            if (++cheats <= MODS_CHEAT_LINES) LOG("mods: %s on: %s", kind == 1 ? "master code" : "cheat", dm_cheat_name_at(i));
        }
        if (cheats > MODS_CHEAT_LINES) LOG("mods: %d more cheats on", cheats - MODS_CHEAT_LINES);
    }
    if (!(patches | romfs | aoc | plugins | cheats)) LOG("mods: none (no ExeFS patch baked in, no RomFS or add-on content overlay, no code plugin, no cheat on)");
    else LOG("mods: %d ExeFS patch%s baked in, %d RomFS overlay%s, %d add-on content overlay%s, %d code plugin%s, %d cheat%s on",
             patches, patches == 1 ? "" : "es", romfs, romfs == 1 ? "" : "s", aoc, aoc == 1 ? "" : "s", plugins, plugins == 1 ? "" : "s", cheats, cheats == 1 ? "" : "s");
}
