// Controller mapping presets: files in ~/Library/Application Support/nxnative/keymaps/ (every game's), listed after the built-in Default by name. A preset is one device's part
// of a map: the keyboard and the mouse, or a controller (a controller preset is picked for any player's controller). Its file is DM_KEYMAP's own form (input_map.h), one entry a
// line, after two header lines; a line starting with # is a comment:
//   name: WASD + IJKL        (shown in the Preset menu; the file's name without .txt when missing)
//   device: keyboard         (or controller)
//   A=l,space                (a target and its inputs, read over the default: a target not listed keeps its default inputs)
//   RUP=shift+up,mouse:up
//   MOUSERSTICKSPEED=1.5
// A controller preset's entries name controller inputs only (A=pad:b); km_preset_apply takes from a preset only its device's part. Used by the settings window
// (keymap_bridge.c) and the in-game panel (keymap_panel_mac.h).
#pragma once
#include <dirent.h>
#include <errno.h>
#include <sys/stat.h>
#include "input_map.h"

#define KM_MAX_PRESETS 64
typedef struct { char name[128], path[1024]; int device; keymap map; } km_preset;   // path "" for the built-in Default

// A preset file's text: its name (if it has one), its device and its map over the default; returns the entries skipped, named in err
static inline int km_preset_read(const char *text, char *name, size_t namen, int *device, keymap *m, char *err, size_t errn) {
    km_default(m); if (namen) *name = 0; *device = KM_DEV_KEYBOARD; if (errn) *err = 0;
    int bad = 0; size_t used = 0; char line[2048];
    for (const char *s = text; s && *s; ) {
        const char *e = strchr(s, '\n'); size_t n = e ? (size_t)(e - s) : strlen(s); if (n >= sizeof line) n = sizeof line - 1;
        memcpy(line, s, n); line[n] = 0; s = e ? e + 1 : s + strlen(s);
        char *l = line; while (*l == ' ' || *l == '\t') l++;
        if (*l == '#') continue;   // a comment line (a # inside an entry is a key by its code: #55)
        if (!strncasecmp(l, "name:", 5)) { char *v = l + 5; while (*v == ' ') v++; char *t = v + strlen(v); while (t > v && (t[-1] == ' ' || t[-1] == '\r')) *--t = 0; snprintf(name, namen, "%s", v); continue; }
        if (!strncasecmp(l, "device:", 7)) { *device = strstr(l + 7, "controller") || strstr(l + 7, "Controller") ? KM_DEV_CONTROLLER : KM_DEV_KEYBOARD; continue; }
        char e1[256]; int b = km_apply(m, l, e1, sizeof e1);
        if (b) { bad += b; if (used < errn) { int w = snprintf(err + used, errn - used, "%s%s", used ? "; " : "", e1); if (w > 0) used += (size_t)w; } }
    }
    return bad;
}
// A preset file of one device's part of m (the keyboard and the mouse, or player's controller), named name, every target in km_groups' order; returns the length (snprintf's)
static inline int km_preset_write(const keymap *m, int device, int player, const char *name, char *out, size_t n) {
    size_t len = 0; char nm[32];
    #define KM_PUT(...) do { int k_ = snprintf(len < n ? out + len : NULL, len < n ? n - len : 0, __VA_ARGS__); if (k_ > 0) len += (size_t)k_; } while (0)
    KM_PUT("# nxnative controller mapping preset: one TARGET=input,input entry a line, as DM_KEYMAP (docs/env_switches.tsv); a target not listed keeps its default\n"
           "name: %s\ndevice: %s\n", name, device == KM_DEV_CONTROLLER ? "controller" : "keyboard");
    for (int g = 0; g < KM_NGROUPS; g++) {
        KM_PUT("\n# %s\n", km_groups[g].title);
        for (int i = 0; i < km_groups[g].n; i++) {
            int t = km_groups[g].targets[i], first = 1;
            if (device == KM_DEV_CONTROLLER) {
                if (km_is_motion(t)) continue;
                KM_PUT("%s=", km_targets[t].name);
                for (int s = 0; s < PM_N; s++) if (m->pads[player][s] == t) { KM_PUT("%s%s", first ? "" : ",", km_slot_name(KM_PAD + s, nm, sizeof nm)); first = 0; }
                if (first) KM_PUT("pad:none");
            } else {
                KM_PUT("%s=", km_targets[t].name);
                if (!km_has(m, 0, t, KM_CLASS_KEY) && km_has(m, 0, t, KM_CLASS_MOUSE)) { KM_PUT("none"); first = 0; }   // mouse movement but no key: the default's keys go
                for (int c = 0; c < KM_PAD; c++) if (m->key[c] == t) { KM_PUT("%s%s", first ? "" : ",", km_slot_name(c, nm, sizeof nm)); first = 0; }
                for (int d = 0; d < KM_MAXIS_N; d++) if (m->mouse[d] == t) { KM_PUT("%s%s", first ? "" : ",", km_slot_name(KM_MAXIS + d, nm, sizeof nm)); first = 0; }
            }
            KM_PUT("\n");
        }
    }
    if (device != KM_DEV_CONTROLLER) { KM_PUT("\n# Mouse sensitivity (1 the normal speed)\n"); for (int o = 0; o < KM_OUTS; o++) KM_PUT("MOUSE%sSPEED=%g\n", km_out_names[o], m->mouse_speed[o]); }
    #undef KM_PUT
    return (int)len;
}
// One device's part of a preset onto m: the keyboard's and the mouse's, or the preset's controller onto player's; and whether m's part is the preset's
static inline void km_preset_apply(keymap *m, const keymap *pre, int device, int player) {
    if (device == KM_DEV_CONTROLLER) { memcpy(m->pads[player], pre->pads[0], PM_N); return; }
    memcpy(m->key, pre->key, sizeof m->key); memcpy(m->mouse, pre->mouse, sizeof m->mouse); memcpy(m->mouse_speed, pre->mouse_speed, sizeof m->mouse_speed);
}
static inline int km_preset_is(const keymap *m, const keymap *pre, int device, int player) {
    return device == KM_DEV_CONTROLLER ? !memcmp(m->pads[player], pre->pads[0], PM_N) : km_keys_same(m, pre);
}

static inline int km_preset_dir(char *out, size_t n) {   // 0: no HOME
    const char *h = getenv("HOME"); if (!h || !*h) return 0;
    return snprintf(out, n, "%s/Library/Application Support/nxnative/keymaps", h) < (int)n;
}
static inline int km_preset_cmp(const void *a, const void *b) { return strcasecmp(((const km_preset *)a)->name, ((const km_preset *)b)->name); }
// Default, then the folder's presets of that device by name; returns the count. A file with wrong entries is listed without them, each named in err ("<file>: ..." a line)
static inline int km_presets_load(km_preset *p, int max, int device, char *err, size_t errn) {
    if (errn) *err = 0;
    if (max < 1) return 0;
    snprintf(p[0].name, sizeof p[0].name, "Default"); p[0].path[0] = 0; p[0].device = device; km_default(&p[0].map);
    int n = 1; size_t used = 0; char dir[1024];
    if (!km_preset_dir(dir, sizeof dir)) return n;
    DIR *d = opendir(dir); if (!d) return n;
    for (struct dirent *e; (e = readdir(d)) && n < max; ) {
        size_t l = strlen(e->d_name);
        if (e->d_name[0] == '.' || l < 5 || strcasecmp(e->d_name + l - 4, ".txt")) continue;
        km_preset *q = &p[n]; snprintf(q->path, sizeof q->path, "%s/%s", dir, e->d_name);
        FILE *f = fopen(q->path, "r"); if (!f) continue;
        static char text[KM_FORMAT_MAX]; size_t r = fread(text, 1, sizeof text - 1, f); fclose(f); text[r] = 0;
        char e1[512]; int bad = km_preset_read(text, q->name, sizeof q->name, &q->device, &q->map, e1, sizeof e1);
        if (q->device != device) continue;
        if (!q->name[0]) snprintf(q->name, sizeof q->name, "%.*s", (int)(l - 4), e->d_name);
        if (bad && used < errn) { int w = snprintf(err + used, errn - used, "%s%s: %s", used ? "\n" : "", e->d_name, e1); if (w > 0) used += (size_t)w; }
        n++;
    }
    closedir(d);
    qsort(p + 1, (size_t)(n - 1), sizeof *p, km_preset_cmp);
    return n;
}
// One device's part of m (player's controller, for a controller preset) saved as a preset named name: <folder>/<name: letters and digits, others '-'>[-controller].txt,
// replacing a file of that name. Returns 0, or -1 (errno), with the path in path ("" before one is known)
static inline int km_preset_save(const keymap *m, int device, int player, const char *name, char *path, size_t pathn) {
    char dir[1024], slug[128]; size_t k = 0;
    if (pathn) *path = 0;
    if (!km_preset_dir(dir, sizeof dir)) return -1;
    for (const char *c = name; *c && k < sizeof slug - 1; c++) {
        char ch = *c >= 'A' && *c <= 'Z' ? (char)(*c - 'A' + 'a') : *c;
        if ((ch >= 'a' && ch <= 'z') || (ch >= '0' && ch <= '9')) slug[k++] = ch; else if (k && slug[k - 1] != '-') slug[k++] = '-';
    }
    while (k && slug[k - 1] == '-') k--;
    slug[k] = 0; if (!k) snprintf(slug, sizeof slug, "preset");
    for (char *s = dir + 1; *s; s++) if (*s == '/') { *s = 0; mkdir(dir, 0755); *s = '/'; }   // mkdir -p
    mkdir(dir, 0755);
    snprintf(path, pathn, "%s/%s%s.txt", dir, slug, device == KM_DEV_CONTROLLER ? "-controller" : "");   // a keyboard and a controller preset may share a name
    static char text[KM_FORMAT_MAX];   // main thread only, as the panels
    if (km_preset_write(m, device, player, name, text, sizeof text) >= (int)sizeof text) { errno = E2BIG; return -1; }
    FILE *f = fopen(path, "w"); if (!f) return -1;
    int ok = fputs(text, f) >= 0; ok &= fclose(f) == 0;
    return ok ? 0 : -1;
}
