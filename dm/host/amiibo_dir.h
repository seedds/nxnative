// The amiibo collection the Mac game window's Amiibo menu lists (front_mac.m): a folder of raw amiibo dumps, each named by its file (Mario.bin → Mario),
// as dm_amiibo_scan names the amiibo on the reader. The folder is DM_AMIIBO_DIR, else <Application Support>/nxnative/amiibo, the folder a launcher can fill
// with the player's dumps. Only a file the reader would take is listed: a .bin of 520 to 4096 bytes whose NTAG215 header and model block are an amiibo's
// (hle_sdk16.c dm_amiibo_scan checks the same bytes). Pure C: the test (tests/t_amiibo_dir.c) runs it on a temporary folder.
#pragma once
#include <dirent.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <sys/stat.h>

#define AMIIBO_DIR_MAX 256

// The collection's folder into out; 0 when there is none to name (no DM_AMIIBO_DIR and no HOME)
static inline int amiibo_dir_path(char *out, size_t cap) {
    const char *e = getenv("DM_AMIIBO_DIR"), *home = getenv("HOME");
    if (e && *e) { snprintf(out, cap, "%s", e); return 1; }
    if (home && *home) { snprintf(out, cap, "%s/Library/Application Support/nxnative/amiibo", home); return 1; }
    if (cap) out[0] = 0;
    return 0;
}

// 1 when path is a dump the reader takes (dm_amiibo_scan's check)
static inline int amiibo_dir_valid(const char *path) {
    struct stat st; if (stat(path, &st) || !S_ISREG(st.st_mode) || st.st_size < 520 || st.st_size > 4096) return 0;
    unsigned char raw[0x60]; FILE *f = fopen(path, "rb"); if (!f) return 0;
    size_t n = fread(raw, 1, sizeof raw, f); fclose(f);
    return n == sizeof raw && raw[0x0C] == 0xF1 && raw[0x0D] == 0x10 && raw[0x0E] == 0xFF && raw[0x0F] == 0xEE && raw[0x5B] == 0x02;
}

static int amiibo_dir_cmp(const void *a, const void *b) { return strcasecmp((const char *)a, (const char *)b); }

// The dumps in dir, file names (with .bin) sorted case-insensitively into names; returns how many (at most max), 0 for a missing or empty folder.
// Hidden files and anything the reader would not take are left out
static inline int amiibo_dir_list(const char *dir, char (*names)[AMIIBO_DIR_MAX], int max) {
    DIR *d = opendir(dir); if (!d) return 0;
    int n = 0; struct dirent *e; char p[1024];
    while (n < max && (e = readdir(d))) {
        size_t l = strlen(e->d_name);
        if (e->d_name[0] == '.' || l < 5 || l >= AMIIBO_DIR_MAX || strcasecmp(e->d_name + l - 4, ".bin")) continue;
        snprintf(p, sizeof p, "%s/%s", dir, e->d_name);
        if (!amiibo_dir_valid(p)) continue;
        memcpy(names[n++], e->d_name, l + 1);
    }
    closedir(d);
    qsort(names, (size_t)n, sizeof names[0], amiibo_dir_cmp);
    return n;
}
