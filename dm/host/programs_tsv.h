// Shared reader for DM_PROGRAMS (programs.tsv), the tab-separated table of a multi-program application's programs:
//   <program index>\t<KEY=VALUE>\t...
// Written by build_ipa_from_nsp.py (Mac dev), dm/mac/launcher.c (Mac app) and dm/ios/Sources/main.m (iOS app).
// Used by hle_fs.c (cross-program MountRom by index) and nvn_mtl.m (sibling NVN shader libraries).
#pragma once
#include <errno.h>
#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

// Extract KEY=VALUE from one programs.tsv row into out[0..n-1]. Returns 1 if present and non-empty and fits, 0 otherwise.
static int dm_programs_row_get(const char *row, const char *key, char *out, size_t n) {
    if (!row || !key || !*key || !out || n < 2) return 0;
    size_t kl = strlen(key);
    for (const char *f = strchr(row, '\t'); f && f[1]; f = strchr(f + 1, '\t')) {
        const char *p = f + 1;
        if (!strncmp(p, key, kl) && p[kl] == '=') {
            const char *val = p + kl + 1;
            const char *end = strchr(val, '\t');
            size_t vl = end ? (size_t)(end - val) : strlen(val);
            if (!vl || vl >= n) return 0;
            memcpy(out, val, vl);
            out[vl] = '\0';
            return 1;
        }
    }
    return 0;
}

static int dm_programs_parse_index(const char *line, int *out_idx) {
    if (!line || *line < '0' || *line > '9') return 0;
    char *end = NULL;
    errno = 0;
    long v = strtol(line, &end, 10);
    if (errno || !end || *end != '\t' || v < 0 || v > INT_MAX) return 0;
    *out_idx = (int)v;
    return 1;
}

// Iterate every valid program row in DM_PROGRAMS in file order. Strips trailing CR/LF before passing row to cb.
static void dm_programs_each(void (*cb)(int idx, const char *row, void *ctx), void *ctx) {
    const char *pf = getenv("DM_PROGRAMS");
    if (!pf || !*pf || !cb) return;
    FILE *fp = fopen(pf, "r");
    if (!fp) return;
    char *line = NULL;
    size_t cap = 0;
    ssize_t len;
    while ((len = getline(&line, &cap, fp)) >= 0) {
        while (len > 0 && (line[len - 1] == '\n' || line[len - 1] == '\r')) line[--len] = '\0';
        int idx = -1;
        if (dm_programs_parse_index(line, &idx)) cb(idx, line, ctx);
    }
    free(line);
    fclose(fp);
}

// Look up KEY=VALUE on the row for program index idx in DM_PROGRAMS. Returns 1 if found, 0 otherwise.
static int dm_programs_lookup(int idx, const char *key, char *out, size_t n) {
    if (idx < 0 || !key || !*key || !out || n < 2) return 0;
    const char *pf = getenv("DM_PROGRAMS");
    if (!pf || !*pf) return 0;
    FILE *fp = fopen(pf, "r");
    if (!fp) return 0;
    char *line = NULL;
    size_t cap = 0;
    ssize_t len;
    int found = 0;
    while ((len = getline(&line, &cap, fp)) >= 0) {
        while (len > 0 && (line[len - 1] == '\n' || line[len - 1] == '\r')) line[--len] = '\0';
        int row_idx = -1;
        if (dm_programs_parse_index(line, &row_idx) && row_idx == idx) {
            found = dm_programs_row_get(line, key, out, n);
            break;
        }
    }
    free(line);
    fclose(fp);
    return found;
}
