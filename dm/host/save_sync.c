// Saves through a cloud folder (iCloud Drive): see save_sync.h. Plain C on system calls and CommonCrypto only, so the Mac launcher links it as the host does (dm/mac/pack_app.py).
// A packed save (a .dmsync file in <folder>/<title ID>/, save_sync.h), little-endian:
//   header  "DMSYNC1\n", u32 version (1), u32 entries, 32 hex digits of the hash, i64 saved, char title[24], char device[64]
//   entry   u8 type (1 folder, 2 file, 3 size record), u8 0, u16 path length, u16 guest-name length, u16 0, u64 size, i64 mtime; the path (save/..., save_device/..., or type 3 save.size / save_device.size), the guest name, the contents
//   end     "DMSYNCE\n", then the end of the file (a file cut off anywhere is refused)
// The hash runs over each entry's first 16 header bytes (not the date), its path, its guest name and its contents, in the order pack_save() visits them.
#include "save_sync.h"
#include "session_end.h"
#include <CommonCrypto/CommonDigest.h>
#include <TargetConditionals.h>
#include <ctype.h>
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <sys/clonefile.h>
#include <sys/file.h>
#include <sys/stat.h>
#include <sys/sysctl.h>
#include <sys/xattr.h>
#include <time.h>
#include <unistd.h>

#define SLOG(...) do { fprintf(stderr, "[dm] save sync: " __VA_ARGS__); fputc('\n', stderr); } while (0)
#define SRED(...) do { fprintf(stderr, "[dm] [RED] save sync: " __VA_ARGS__); fputc('\n', stderr); } while (0)
#define GUEST_NAME "org.d2rmobile.guest-name"   // hle_fs.c FS_GUEST_NAME: a file's guest name when its host name had to differ (a case collision); part of the save
#define QUIET_MS 3000    // a game often commits several times in a row: the sender waits until it has been quiet this long
#define FETCH_MS 10000   // the longest the game waits for the cloud's copy (a download); then it plays on with this device's save, which is not sent until the two have been compared
#define KEEP_BACKUPS 10  // backups kept of each side (local, cloud); older ones are removed when a new one is made
#define SS_USERS 8       // matches account_users.h DM_USERS without coupling save_sync.c to account state
enum { HDR = 8 + 4 + 4 + SS_HASH + 8 + 24 + 64, ENT = 24, CHUNK = 1 << 16 };   // header bytes, entry header bytes, the copy buffer
static const char MAGIC[8] __attribute__((nonstring)) = "DMSYNC1\n", END[8] __attribute__((nonstring)) = "DMSYNCE\n";
static const char *const FOLDERS[2] = {"save", "save_device"};   // their names in a packed save; on disk DM_SAVE and DM_SAVE_device (hle_fs.c h_fs_MountDeviceSave)
static const char *const SIZE_FILES[2] = {"save.size", "save_device.size"};   // optional capacity records beside DM_SAVE and DM_SAVE_device (hle_fs.c save_size_path)
#define SS_PARTS (SS_USERS + 1)   // the users, then the device save
#define SS_STEM 40
static int by_person(void) { return getenv("DM_SAVE_SYNC_USERS") != NULL; }   // the files are named by who plays (save_sync.h)
static int part_ok(int part) { return part == SS_DEVICE || (part >= 0 && part < SS_USERS); }
static int part_index(int part) { return part == SS_DEVICE ? SS_USERS : part; }   // into g_slots and the once-per-part masks
static int part_folders(int part) { return part == 0 && !by_person() ? 2 : 1; }   // only save.dmsync carries two folders: user 1's save and the device save

// ---------- files ----------
static void folder_path(const char *save, int i, char *out, size_t n) { snprintf(out, n, i ? "%s_device" : "%s", save); }
static int folder_path_checked(const char *save, int i, char *out, size_t n) {
    int w = snprintf(out, n, i ? "%s_device" : "%s", save);
    if (w < 0 || w >= (int)n) { errno = ENAMETOOLONG; return -1; }
    return 0;
}
static int size_file_path(const char *save, int i, char *out, size_t n) {
    int w = snprintf(out, n, i ? "%s_device.size" : "%s.size", save);
    if (w < 0 || w >= (int)n) { errno = ENAMETOOLONG; return -1; }
    return 0;
}
static int size_path_index(const char *p) {
    for (int i = 0; i < 2; i++) if (!strcmp(p, SIZE_FILES[i])) return i;
    return -1;
}
// Parse a capacity record ("<size> <journal>") with size > 0 and journal >= 0, matching hle_fs.c save_size_read_locked.
static int parse_size_record(const char *buf, size_t len, int64_t *size, int64_t *journal) {
    if (!len || len >= 128 || memchr(buf, 0, len)) return -1;
    char tmp[128]; memcpy(tmp, buf, len); tmp[len] = 0;
    char *p = tmp, *end = NULL;
    errno = 0;
    long long s = strtoll(p, &end, 10);
    if (errno == ERANGE || end == p || s <= 0 || !isspace((unsigned char)*end)) return -1;
    p = end;
    errno = 0;
    long long j = strtoll(p, &end, 10);
    if (errno == ERANGE || end == p || j < 0) return -1;
    while (isspace((unsigned char)*end)) end++;
    if (*end) return -1;
    *size = (int64_t)s; *journal = (int64_t)j;
    return 0;
}
// Read an optional capacity record from disk: 1 = valid record loaded (canonical payload in `canon`, mtime in `mt`),
// 0 = absent, non-regular, or malformed (matching hle_fs.c), -1 = I/O error (errno set).
static int read_size_record(const char *path, char *canon, size_t cap, size_t *out_len, int64_t *mt) {
    struct stat st;
    if (lstat(path, &st)) return errno == ENOENT ? 0 : -1;
    if (!S_ISREG(st.st_mode)) return 0;
    int fd = open(path, O_RDONLY);
    if (fd < 0) return errno == ENOENT ? 0 : -1;
    char raw[128]; size_t got = 0;
    for (;;) {
        ssize_t k = read(fd, raw + got, sizeof raw - got);
        if (k < 0) { if (errno == EINTR) continue; int e = errno; close(fd); errno = e; return -1; }
        if (k == 0) break;
        got += (size_t)k;
        if (got == sizeof raw) break;
    }
    close(fd);
    int64_t s = 0, j = 0;
    if (got == sizeof raw || parse_size_record(raw, got, &s, &j)) return 0;
    int w = snprintf(canon, cap, "%lld %lld\n", (long long)s, (long long)j);
    if (w <= 0 || (size_t)w >= cap) { errno = EINVAL; return -1; }
    *out_len = (size_t)w;
    *mt = st.st_mtimespec.tv_sec;
    return 1;
}

static void free_names(char **v, size_t n) { for (size_t i = 0; i < n; i++) free(v[i]); free(v); }
static int by_name(const void *a, const void *b) { return strcmp(*(char *const *)a, *(char *const *)b); }
// A folder's names in byte order, without . and ..; -1 (errno set) when it cannot be read, all of it: a readdir that fails partway is a failure, not the folder's end
static int names_of(const char *dir, char ***out, size_t *count) {
    DIR *d = opendir(dir); if (!d) return -1;
    char **v = NULL; size_t n = 0, cap = 0; struct dirent *e; int r = 0, err = 0;
    while ((errno = 0, e = readdir(d))) {
        if (!strcmp(e->d_name, ".") || !strcmp(e->d_name, "..")) continue;
        if (n == cap) { char **w = realloc(v, (cap = cap ? cap * 2 : 16) * sizeof *v); if (!w) { r = -1; err = ENOMEM; break; } v = w; }
        if (!(v[n] = strdup(e->d_name))) { r = -1; err = ENOMEM; break; }
        n++;
    }
    if (!r && errno) { r = -1; err = errno; }   // readdir's NULL with errno set
    closedir(d);
    if (r) { free_names(v, n); errno = err; return -1; }
    if (n) qsort(v, n, sizeof *v, by_name);
    *out = v; *count = n; return 0;
}

static int mkdirs(const char *path) {   // mkdir -p
    char p[PATH_MAX]; if (snprintf(p, sizeof p, "%s", path) >= (int)sizeof p) return -1;
    for (char *s = p + 1; *s; s++) if (*s == '/') { *s = 0; mkdir(p, 0755); *s = '/'; }
    return mkdir(p, 0755) && errno != EEXIST ? -1 : 0;
}

static int rm_tree(const char *p) {   // rm -rf: 0 when nothing is left
    struct stat st; if (lstat(p, &st)) return errno == ENOENT ? 0 : -1;
    if (!S_ISDIR(st.st_mode)) return unlink(p);
    char **v; size_t n; if (names_of(p, &v, &n)) return -1;
    int r = 0;
    for (size_t i = 0; i < n; i++) { char c[PATH_MAX]; snprintf(c, sizeof c, "%s/%s", p, v[i]); if (rm_tree(c)) r = -1; }
    free_names(v, n);
    return rmdir(p) ? -1 : r;
}

// Anything in it but Finder's .DS_Store: an empty folder is no save (the host makes DM_SAVE at every mount, DM_SAVE_device at the device save's).
// 1: a save; 0: none (no folder, or an empty one); -1 (errno set): a folder that cannot be read, which is not "no save": a pack, a send or a pull that took it
// for none would leave this device's save out (a send would replace a cloud save that has it with one that does not)
static int has_entries(const char *dir) {
    DIR *d = opendir(dir);
    if (!d) return errno == ENOENT ? 0 : -1;
    int found = 0, err = 0;
    struct dirent *e;
    for (;;) {
        errno = 0;
        e = readdir(d);
        if (!e) { err = errno; break; }
        if (!strcmp(e->d_name, ".") || !strcmp(e->d_name, "..") || !strcmp(e->d_name, ".DS_Store")) continue;
        found = 1;
        break;
    }
    closedir(d);
    if (err) { errno = err; return -1; }
    return found;
}

static int write_all(int fd, const void *b, size_t n) {
    for (const char *p = b; n; ) { ssize_t k = write(fd, p, n); if (k < 0 && errno == EINTR) continue; if (k <= 0) return -1; p += k; n -= (size_t)k; }
    return 0;
}

static int copy_fd(int in, int out) {
    char *b = malloc(CHUNK); if (!b) return -1;
    ssize_t k; int r = 0;
    while ((k = read(in, b, CHUNK)) != 0) { if (k < 0) { if (errno == EINTR) continue; r = -1; break; } if (write_all(out, b, (size_t)k)) { r = -1; break; } }
    free(b); return r;
}

static void hex(const uint8_t *d, char *out) { for (int i = 0; i < SS_HASH / 2; i++) snprintf(out + 2 * i, 3, "%02x", d[i]); }

static void when(int64_t t, char *out, size_t n) {   // a save's time in the log
    time_t tt = (time_t)t; struct tm tm;
    if (!t || !localtime_r(&tt, &tm) || !strftime(out, n, "%Y-%m-%d %H:%M:%S", &tm)) snprintf(out, n, "unknown");
}

static void device_name(char *out, size_t n) {   // the model ("Mac16,1", "iPhone17,1"): which device a save came from, for the log
    char model[64] = ""; size_t len = sizeof model;
    if (sysctlbyname(TARGET_OS_OSX ? "hw.model" : "hw.machine", model, &len, NULL, 0)) model[0] = 0;
    snprintf(out, n, "%s", model[0] ? model : "unknown");
}

static void upper_title(const char *title, char *out, size_t n) {   // one spelling of the title ID in the cloud, whoever packed the app
    size_t i = 0; for (; title[i] && i + 1 < n; i++) out[i] = (char)toupper((unsigned char)title[i]);
    out[i] = 0;
}

// ---------- packing ----------
typedef struct { CC_SHA256_CTX sha; FILE *out; ss_meta *m; uint32_t entries; uint8_t buf[CHUNK]; } packer;

static int pack_entry(packer *k, const char *abs, const char *rel, const struct stat *st) {
    char guest[1024]; ssize_t gl = getxattr(abs, GUEST_NAME, guest, sizeof guest, 0, XATTR_NOFOLLOW);
    if (gl < 0) {
        if (errno != ENOATTR) return -1;
        gl = 0;   // ENOATTR: the host name is the guest's
    }
    size_t pl = strlen(rel); int file = S_ISREG(st->st_mode);
    if (pl > UINT16_MAX) { errno = ENAMETOOLONG; return -1; }
    uint8_t h[ENT] = {(uint8_t)(file ? 2 : 1)}; uint16_t pl16 = (uint16_t)pl, gl16 = (uint16_t)gl;
    uint64_t size = file ? (uint64_t)st->st_size : 0; int64_t mt = st->st_mtimespec.tv_sec;
    memcpy(h + 2, &pl16, 2); memcpy(h + 4, &gl16, 2); memcpy(h + 8, &size, 8); memcpy(h + 16, &mt, 8);
    CC_SHA256_Update(&k->sha, h, 16); CC_SHA256_Update(&k->sha, rel, (CC_LONG)pl); CC_SHA256_Update(&k->sha, guest, (CC_LONG)gl);
    if (k->out && (fwrite(h, 1, ENT, k->out) != ENT || fwrite(rel, 1, pl, k->out) != pl || fwrite(guest, 1, (size_t)gl, k->out) != (size_t)gl)) return -1;
    k->entries++;
    if (!file) return 0;
    int fd = open(abs, O_RDONLY); if (fd < 0) return -1;
    uint64_t left = size; ssize_t got = 0;
    while (left && (got = read(fd, k->buf, left < CHUNK ? (size_t)left : CHUNK)) != 0) {
        if (got < 0) { if (errno == EINTR) continue; break; }
        CC_SHA256_Update(&k->sha, k->buf, (CC_LONG)got);
        if (k->out && fwrite(k->buf, 1, (size_t)got, k->out) != (size_t)got) break;
        left -= (uint64_t)got;
    }
    int read_err = left ? errno : 0;
    close(fd);
    if (left) { errno = read_err; return -1; }   // a failed read, or a file shorter than its size (the save is a clone no Commit touches, so not one being written)
    k->m->files++; k->m->bytes += (int64_t)size;
    if (mt > k->m->saved) k->m->saved = mt;
    return 0;
}

// Every entry under abs into k, depth first, a folder before what it holds, names in byte order: the order that gives the same save the same hash on every device.
// Finder's .DS_Store is left out (a save folder someone opened in Finder is still the same save), and so are links, which the host never makes in a save
static int walk(const char *abs, const char *rel, packer *k) {
    char **v; size_t n; if (names_of(abs, &v, &n)) return -1;
    int r = 0;
    for (size_t i = 0; i < n && !r; i++) {
        if (!strcmp(v[i], ".DS_Store")) continue;
        char a[PATH_MAX], p[PATH_MAX]; struct stat st;
        if (snprintf(a, sizeof a, "%s/%s", abs, v[i]) >= (int)sizeof a || snprintf(p, sizeof p, "%s/%s", rel, v[i]) >= (int)sizeof p || lstat(a, &st)) r = -1;
        else if (S_ISDIR(st.st_mode)) { if (!(r = pack_entry(k, a, p, &st))) r = walk(a, p, k); }
        else if (S_ISREG(st.st_mode)) r = pack_entry(k, a, p, &st);
    }
    int err = r ? errno : 0;
    free_names(v, n);
    if (r) errno = err;
    return r;
}

static int pack_size_entry(packer *k, const char *rel, const char *payload, size_t len, int64_t mt) {
    size_t pl = strlen(rel);
    uint8_t h[ENT] = {3}; uint16_t pl16 = (uint16_t)pl, gl16 = 0;
    uint64_t size = (uint64_t)len;
    memcpy(h + 2, &pl16, 2); memcpy(h + 4, &gl16, 2); memcpy(h + 8, &size, 8); memcpy(h + 16, &mt, 8);
    CC_SHA256_Update(&k->sha, h, 16); CC_SHA256_Update(&k->sha, rel, (CC_LONG)pl); CC_SHA256_Update(&k->sha, payload, (CC_LONG)len);
    if (k->out && (fwrite(h, 1, ENT, k->out) != ENT || fwrite(rel, 1, pl, k->out) != pl || fwrite(payload, 1, len, k->out) != len)) return -1;
    k->entries++;
    if (mt > k->m->saved) k->m->saved = mt;
    return 0;
}

static int pack_save_n(const char *save, int nfolders, packer *k) {
    CC_SHA256_Init(&k->sha);
    for (int i = 0; i < nfolders; i++) {
        char dir[PATH_MAX]; folder_path(save, i, dir, sizeof dir);
        int h = has_entries(dir);
        if (h < 0 || (h && walk(dir, FOLDERS[i], k))) return -1;
    }
    if (k->m->files) {
        for (int i = 0; i < nfolders; i++) {
            char sp[PATH_MAX], canon[64]; size_t len = 0; int64_t mt = 0;
            if (size_file_path(save, i, sp, sizeof sp)) return -1;
            int r = read_size_record(sp, canon, sizeof canon, &len, &mt);
            if (r < 0 || (r > 0 && pack_size_entry(k, SIZE_FILES[i], canon, len, mt))) return -1;
        }
    }
    uint8_t d[CC_SHA256_DIGEST_LENGTH]; CC_SHA256_Final(d, &k->sha); hex(d, k->m->hash);
    if (!k->m->files) k->m->hash[0] = 0;   // no save: no hash, so that "nothing here" compares as nothing
    return 0;
}

static int ss_scan_n(const char *save, int nfolders, ss_meta *m) {
    memset(m, 0, sizeof *m);
    packer *k = calloc(1, sizeof *k); if (!k) return -1;
    k->m = m; int r = pack_save_n(save, nfolders, k), err = r ? errno : 0;
    free(k);
    if (r) errno = err;
    return r;
}

int ss_scan(const char *save, ss_meta *m) { return ss_scan_n(save, 2, m); }

static int ss_pack_n(const char *save, const char *title, const char *out, int nfolders, ss_meta *m) {
    memset(m, 0, sizeof *m);
    upper_title(title, m->title, sizeof m->title); device_name(m->device, sizeof m->device);
    packer *k = calloc(1, sizeof *k); if (!k) return -1;
    k->m = m; int r = -1, err = 0;
    uint8_t hdr[HDR] = {0}; uint32_t version = 1;
    if (!(k->out = fopen(out, "wb")) || fwrite(hdr, 1, HDR, k->out) != HDR || pack_save_n(save, nfolders, k) || fwrite(END, 1, sizeof END, k->out) != sizeof END) { err = errno; goto done; }
    memcpy(hdr, MAGIC, 8); memcpy(hdr + 8, &version, 4); memcpy(hdr + 12, &k->entries, 4); memcpy(hdr + 16, m->hash, strlen(m->hash));
    memcpy(hdr + 48, &m->saved, 8); memcpy(hdr + 56, m->title, strlen(m->title)); memcpy(hdr + 80, m->device, strlen(m->device));
    if (fseeko(k->out, 0, SEEK_SET) || fwrite(hdr, 1, HDR, k->out) != HDR || fflush(k->out) || fsync(fileno(k->out))) { err = errno; goto done; }
    r = 0;
done:
    if (k->out && fclose(k->out)) { if (!err) err = errno; r = -1; }
    if (r) unlink(out);
    free(k);
    if (r) errno = err;
    return r;
}

int ss_pack(const char *save, const char *title, const char *out, ss_meta *m) { return ss_pack_n(save, title, out, 2, m); }

// A path in a packed save: under save/ or save_device/, with no empty, . or .. part (a damaged file must not write outside `into`)
static int path_ok(const char *p) {
    if (strncmp(p, "save/", 5) && strncmp(p, "save_device/", 12)) return 0;
    for (const char *s = p;; ) {
        const char *e = strchr(s, '/'); size_t n = e ? (size_t)(e - s) : strlen(s);
        if (!n || (n == 1 && s[0] == '.') || (n == 2 && s[0] == '.' && s[1] == '.')) return 0;
        if (!e) return 1;
        s = e + 1;
    }
}

int ss_read(const char *bundle, const char *into, ss_meta *m) {
    memset(m, 0, sizeof *m);
    FILE *f = fopen(bundle, "rb");
    if (!f) { if (!errno) errno = EIO; return SS_READ_UNAVAILABLE; }
    uint8_t *buf = malloc(CHUNK), hdr[HDR], h[ENT], end[sizeof END], d[CC_SHA256_DIGEST_LENGTH];
    char want[SS_HASH + 1] = "", path[PATH_MAX], guest[1024], out[PATH_MAX];
    uint32_t version, n;
    int r = SS_READ_MALFORMED, err = 0, fd = -1;
    unsigned seen_size = 0;
    CC_SHA256_CTX sha; CC_SHA256_Init(&sha);
    if (!buf) { r = SS_READ_UNAVAILABLE; err = errno ? errno : ENOMEM; goto done; }
    if (fread(hdr, 1, HDR, f) != HDR) {
        if (ferror(f)) { r = SS_READ_UNAVAILABLE; err = errno ? errno : EIO; }
        goto done;
    }
    if (memcmp(hdr, MAGIC, 8)) goto done;
    memcpy(&version, hdr + 8, 4); memcpy(&n, hdr + 12, 4);
    if (version != 1) { r = SS_READ_UNAVAILABLE; err = ENOTSUP; goto done; }
    memcpy(want, hdr + 16, SS_HASH); memcpy(&m->saved, hdr + 48, 8); memcpy(m->title, hdr + 56, 23); memcpy(m->device, hdr + 80, 63);
    for (uint32_t i = 0; i < n; i++) {
        uint16_t pl, gl; uint64_t size; int64_t mt;
        if (fread(h, 1, ENT, f) != ENT) {
            if (ferror(f)) { r = SS_READ_UNAVAILABLE; err = errno ? errno : EIO; }
            goto done;
        }
        memcpy(&pl, h + 2, 2); memcpy(&gl, h + 4, 2); memcpy(&size, h + 8, 8); memcpy(&mt, h + 16, 8);
        if ((h[0] != 1 && h[0] != 2 && h[0] != 3) || !pl || pl >= sizeof path || gl > sizeof guest || (h[0] == 1 && size)) goto done;
        if (h[0] == 3 && (gl || !size || size >= 128)) goto done;
        if (fread(path, 1, pl, f) != pl || fread(guest, 1, gl, f) != gl) {
            if (ferror(f)) { r = SS_READ_UNAVAILABLE; err = errno ? errno : EIO; }
            goto done;
        }
        path[pl] = 0;
        if (strlen(path) != pl) goto done;
        if (h[0] == 3) {
            int si = size_path_index(path);
            char sbuf[128]; int64_t ps = 0, pj = 0;
            if (si < 0 || (seen_size & (1u << si))) goto done;
            if (fread(sbuf, 1, (size_t)size, f) != (size_t)size) {
                if (ferror(f)) { r = SS_READ_UNAVAILABLE; err = errno ? errno : EIO; }
                goto done;
            }
            if (parse_size_record(sbuf, (size_t)size, &ps, &pj)) goto done;
            seen_size |= 1u << si;
            CC_SHA256_Update(&sha, h, 16); CC_SHA256_Update(&sha, path, pl); CC_SHA256_Update(&sha, sbuf, (CC_LONG)size);
            if (into) {
                if (snprintf(out, sizeof out, "%s/%s", into, path) >= (int)sizeof out) { r = SS_READ_UNAVAILABLE; err = ENAMETOOLONG; goto done; }
                if (mkdirs(into) || (fd = open(out, O_WRONLY | O_CREAT | O_EXCL, 0644)) < 0) { r = SS_READ_UNAVAILABLE; err = errno ? errno : EIO; goto done; }
                if (write_all(fd, sbuf, (size_t)size)) { r = SS_READ_UNAVAILABLE; err = errno ? errno : EIO; goto done; }
                struct timespec t[2] = {{(time_t)mt, 0}, {(time_t)mt, 0}}; futimens(fd, t);
                int bad = close(fd); fd = -1;
                if (bad) { r = SS_READ_UNAVAILABLE; err = errno ? errno : EIO; goto done; }
            }
            continue;
        }
        if (!path_ok(path)) goto done;
        CC_SHA256_Update(&sha, h, 16); CC_SHA256_Update(&sha, path, pl); CC_SHA256_Update(&sha, guest, gl);
        if (into) {
            if (snprintf(out, sizeof out, "%s/%s", into, path) >= (int)sizeof out) { r = SS_READ_UNAVAILABLE; err = ENAMETOOLONG; goto done; }
            if (h[0] == 1) { if (mkdirs(out)) { r = SS_READ_UNAVAILABLE; err = errno ? errno : EIO; goto done; } }
            else {
                *strrchr(out, '/') = 0; int made = mkdirs(out); out[strlen(out)] = '/';
                if (made || (fd = open(out, O_WRONLY | O_CREAT | O_EXCL, 0644)) < 0) { r = SS_READ_UNAVAILABLE; err = errno ? errno : EIO; goto done; }
            }
            if (gl && setxattr(out, GUEST_NAME, guest, gl, 0, XATTR_NOFOLLOW)) { r = SS_READ_UNAVAILABLE; err = errno ? errno : EIO; goto done; }
        }
        for (uint64_t left = size; left; ) {
            size_t k = left < CHUNK ? (size_t)left : CHUNK;
            if (fread(buf, 1, k, f) != k) {
                if (ferror(f)) { r = SS_READ_UNAVAILABLE; err = errno ? errno : EIO; }
                goto done;
            }
            CC_SHA256_Update(&sha, buf, (CC_LONG)k);
            if (fd >= 0 && write_all(fd, buf, k)) { r = SS_READ_UNAVAILABLE; err = errno ? errno : EIO; goto done; }
            left -= k;
        }
        if (fd >= 0) {   // the file's own date back: the newest one is the save's age when two changed saves are compared (ss_decide), not the time of the copy
            struct timespec t[2] = {{(time_t)mt, 0}, {(time_t)mt, 0}}; futimens(fd, t);
            int bad = close(fd); fd = -1;
            if (bad) { r = SS_READ_UNAVAILABLE; err = errno ? errno : EIO; goto done; }
        }
        if (h[0] == 2) m->files++, m->bytes += (int64_t)size;
    }
    if (seen_size && !m->files) goto done;
    if (fread(end, 1, sizeof end, f) != sizeof end) {
        if (ferror(f)) { r = SS_READ_UNAVAILABLE; err = errno ? errno : EIO; }
        goto done;
    }
    if (memcmp(end, END, sizeof end)) goto done;
    int extra = fgetc(f);
    if (extra != EOF) goto done;
    if (ferror(f)) { r = SS_READ_UNAVAILABLE; err = errno ? errno : EIO; goto done; }
    CC_SHA256_Final(d, &sha); hex(d, m->hash);
    if (!m->files) m->hash[0] = 0;
    if (strcmp(m->hash, want)) goto done;
    r = SS_READ_OK;
done:
    if (fd >= 0) close(fd);
    free(buf); fclose(f);
    if (r != SS_READ_OK) {
        memset(m, 0, sizeof *m);
        if (r == SS_READ_UNAVAILABLE) errno = err ? err : EIO;
    }
    return r;
}

ss_way ss_decide(const char *local, const char *base, const char *remote, int64_t local_saved, int64_t remote_saved, int ask, int *both) {
    *both = 0;
    if (!*remote && !*local) return SS_KEEP;                    // no save anywhere
    if (!*remote && !*base) return SS_PUSH;                     // nothing in the cloud, and this device never synced
    if (!*remote) {                                             // nothing in the cloud, though this device synced a save there: removed, or not listed yet
        *both = 1;                                              // (iCloud on a folder picked again, after a reinstall): what is there is not known, so it is not taken as none
        return ask ? SS_ASK : SS_PUSH;
    }
    if (!strcmp(local, remote)) return SS_KEEP;                 // already the same
    if (!*local) return SS_PULL;                                // nothing here
    if (*base && !strcmp(local, base)) return SS_PULL;          // only the cloud's changed
    if (*base && !strcmp(remote, base)) return SS_PUSH;         // only this one changed
    *both = 1;                                                  // both changed, or this device's first sync with a save of its own
    if (ask) return SS_ASK;                                     // a front end asks the player (DM_SAVE_SYNC_CHOICE)
    return remote_saved > local_saved ? SS_PULL : SS_PUSH;      // no front end asks: the newer one; the other is kept in the backups
}

// DM_SAVE_SYNC_CHOICE: what the player chose before the start, after a front end compared the two saves (docs/frontends.md, The cloud saves folder).
// Any value says the front end asks the player when both changed (then neither replaces the other without a choice); unset, the newer one wins (ss_decide).
// "ask": no choice yet (the two were the same, or only one side changed, when the front end checked). "cloud:<hash>" brings in the cloud's save with that hash,
// "local:<hash>" lets this device's replace the cloud's save with that hash ("local:none": the cloud had none), "offline": the cloud could not be read before the start.
// A choice holds only for the save it was made on: when the cloud's has changed since, it is not used (and a save that changed on both sides is replaced on neither)
// DM_SAVE_SYNC_DEVICE_CHOICE is the same for the device save when it syncs on its own (DM_SAVE_SYNC_USERS); DM_SAVE_SYNC_CHOICE=offline turns it off too
typedef enum { CH_NONE, CH_ASK, CH_CLOUD, CH_LOCAL, CH_OFFLINE } choice_kind;
static choice_kind read_choice_in(const char *name, char *hash) {
    const char *v = getenv(name); hash[0] = 0;
    if (!v || !*v) return CH_NONE;
    if (!strcmp(v, "ask")) return CH_ASK;
    if (!strcmp(v, "offline")) return CH_OFFLINE;
    choice_kind k = !strncmp(v, "cloud:", 6) ? CH_CLOUD : !strncmp(v, "local:", 6) ? CH_LOCAL : CH_NONE;
    const char *h = v + 6;
    if (k == CH_LOCAL && !strcmp(h, "none")) return k;
    if (k != CH_NONE && strlen(h) == SS_HASH && strspn(h, "0123456789abcdef") == SS_HASH) { memcpy(hash, h, SS_HASH + 1); return k; }
    SRED("%s=%s is not a choice (ask, cloud:<hash>, local:<hash>, local:none, offline): ignored, the newer save wins", name, v);
    return CH_NONE;
}
static choice_kind read_choice(int part, char *hash) {
    choice_kind k = read_choice_in("DM_SAVE_SYNC_CHOICE", hash);
    return part != SS_DEVICE || k == CH_OFFLINE ? k : read_choice_in("DM_SAVE_SYNC_DEVICE_CHOICE", hash);
}

// ---------- the sync state, backups, the cloud's file ----------
// <save>.sync: the hash of the save last known to be the same here and in the cloud ("" for none), and the cloud file it was synced with (`file`). A base holds only for
// that file: a slot another person now plays, or a save that changed from one naming of the files to the other, starts as never synced. A base with no file line is from
// before the line, when the names were the slots'
static const char *file_name(const char *cloud) { const char *s = strrchr(cloud, '/'); return s ? s + 1 : cloud; }
static void read_base(const char *save, const char *cloud, char *out) {
    char p[PATH_MAX], ln[128], file[64] = "", hash[SS_HASH + 1] = ""; out[0] = 0;
    snprintf(p, sizeof p, "%s.sync", save);
    FILE *f = fopen(p, "r"); if (!f) return;
    while (fgets(ln, sizeof ln, f)) {
        ln[strcspn(ln, "\n")] = 0;
        if (!strncmp(ln, "base\t", 5) && strlen(ln + 5) == SS_HASH && strspn(ln + 5, "0123456789abcdef") == SS_HASH) memcpy(hash, ln + 5, SS_HASH + 1);
        else if (!strncmp(ln, "file\t", 5)) snprintf(file, sizeof file, "%s", ln + 5);
    }
    fclose(f);
    if (*file ? !strcmp(file, file_name(cloud)) : !by_person()) memcpy(out, hash, SS_HASH + 1);
}

static void write_base(const char *save, const char *cloud, const char *hash) {   // written beside it and renamed over it: a cut-off write must not read as another base
    char p[PATH_MAX], t[PATH_MAX + 8];
    snprintf(p, sizeof p, "%s.sync", save); snprintf(t, sizeof t, "%s.tmp", p);
    FILE *f = fopen(t, "w");
    int err = f ? 0 : errno;
    if (f) {
        if (fprintf(f, "# save sync (dm/host/save_sync.h): the save last known to be the same here and in the cloud\nbase\t%s\nfile\t%s\n", hash, file_name(cloud)) < 0) err = errno;
        // Close even after a write error, and keep that error if close or cleanup fails too.
        if (fclose(f) && !err) err = errno;
        if (!err && rename(t, p)) err = errno;
        if (err) unlink(t);
    }
    if (err) SRED("cannot write %s (errno=%d): the next start compares with the sync before", p, err);
}

// A backup this file made for `side`: "YYYY-MM-DD HH.MM.SS <side>", or with " <k>" after it (backup_dir); anything else in <save>-backups is the player's
static int is_backup(const char *name, const char *side) {
    static const char form[] = "0000-00-00 00.00.00 ";
    for (int i = 0; form[i]; i++) if (form[i] == '0' ? !isdigit((unsigned char)name[i]) : name[i] != form[i]) return 0;
    const char *s = name + sizeof form - 1; size_t sl = strlen(side);
    if (strncmp(s, side, sl)) return 0;
    if (!s[sl]) return 1;
    if (s[sl] != ' ' || !s[sl + 1]) return 0;
    for (s += sl + 1; *s; s++) if (!isdigit((unsigned char)*s)) return 0;
    return 1;
}

static unsigned long backup_suffix(const char *name) {
    const char *s = strrchr(name + 19, ' ');
    return s && isdigit((unsigned char)s[1]) ? strtoul(s + 1, NULL, 10) : 1;
}

// Chronological order for dated backups of one side: timestamp first, then numeric collision suffix (no suffix = 1, " 2" = 2, " 10" = 10)
static int by_backup_order(const void *pa, const void *pb) {
    const char *a = *(const char *const *)pa, *b = *(const char *const *)pb;
    int c = strncmp(a, b, 19);
    if (c) return c;
    unsigned long na = backup_suffix(a), nb = backup_suffix(b);
    return na < nb ? -1 : na > nb ? 1 : strcmp(a, b);
}

// Ensure <save>-backups exists and apply platform backup exclusion (iOS: exclude from device backups so clones never multiply iCloud Backup usage)
static int ensure_backup_root(const char *save, char *dir, size_t n) {
    if (snprintf(dir, n, "%s-backups", save) >= (int)n) { errno = ENAMETOOLONG; return -1; }
    if (mkdirs(dir)) return -1;
    front_save_backup_exclude(dir);
    return 0;
}

// Atomically publish a staged backup directory into <dir>/<date> <side>[ <k>] via RENAME_EXCL,
// starting above any existing suffix for that timestamp so pruning within the same second never breaks chronological order
static int publish_staged_backup(const char *dir, const char *stage, const char *side, char *kept, size_t kn) {
    char stamp[32]; time_t t = time(NULL); struct tm tm; localtime_r(&t, &tm);
    strftime(stamp, sizeof stamp, "%Y-%m-%d %H.%M.%S", &tm);
    unsigned long start_k = 1;
    char **v; size_t count;
    if (!names_of(dir, &v, &count)) {
        for (size_t i = 0; i < count; i++) {
            if (is_backup(v[i], side) && !strncmp(v[i], stamp, 19)) {
                unsigned long s = backup_suffix(v[i]);
                if (s >= start_k) start_k = s + 1;
            }
        }
        free_names(v, count);
    }
    for (unsigned long k = start_k; ; k++) {
        int w = k == 1 ? snprintf(kept, kn, "%s/%s %s", dir, stamp, side) : snprintf(kept, kn, "%s/%s %s %lu", dir, stamp, side, k);
        if (w < 0 || w >= (int)kn) { kept[0] = 0; errno = ENAMETOOLONG; return -1; }
        if (!renamex_np(stage, kept, RENAME_EXCL)) return 0;
        if (errno == EEXIST) continue;
        int e = errno; kept[0] = 0; errno = e; return -1;
    }
}

// Only the newest KEEP_BACKUPS of a side stay: each switch between devices keeps a whole save, and on a phone they add up. `made` (just made) is one of them whatever its date says
static void prune_backups(const char *save, const char *side, const char *made) {
    char dir[PATH_MAX], **v; size_t n, k = 0, gone = 0; snprintf(dir, sizeof dir, "%s-backups", save);
    if (names_of(dir, &v, &n)) return;
    const char *mine = strrchr(made, '/'); mine = mine ? mine + 1 : made;
    for (size_t i = 0; i < n; i++) if (is_backup(v[i], side) && strcmp(v[i], mine)) v[k++] = v[i]; else free(v[i]);
    if (k) qsort(v, k, sizeof *v, by_backup_order);
    for (size_t i = 0; i + (KEEP_BACKUPS - 1) < k; i++) {
        char p[PATH_MAX]; snprintf(p, sizeof p, "%s/%s", dir, v[i]);
        if (rm_tree(p)) SRED("cannot remove the old backup %s (errno=%d)", p, errno); else gone++;
    }
    if (gone) SLOG("removed %zu old %s backup%s (the newest %d stay)", gone, side, gone == 1 ? "" : "s", KEEP_BACKUPS);
    free_names(v, k);
}

// A folder for a save about to be replaced: <save>-backups/<date> <side> (local: this device's, cloud: the cloud's).
// Callers prune older backups only after their replacement has committed (a failure keeps every backup it found).
static int backup_dir(const char *save, const char *side, char *out, size_t n) {
    char dir[PATH_MAX], stamp[32];
    if (ensure_backup_root(save, dir, sizeof dir)) return -1;
    time_t t = time(NULL); struct tm tm; localtime_r(&t, &tm); strftime(stamp, sizeof stamp, "%Y-%m-%d %H.%M.%S", &tm);
    snprintf(out, n, "%s/%s %s", dir, stamp, side);
    for (int k = 2; !access(out, F_OK); k++) snprintf(out, n, "%s/%s %s %d", dir, stamp, side, k);
    return mkdirs(out);
}

#define CLOUD_STAGE_PREFIX ".cloud-stage."
#define START_STAGE_PREFIX ".start-stage."
// Remove owned backup staging left behind if a previous mount was interrupted mid-restore or mid-clone; dated backups and player folders are untouched
static void clean_backup_staging(const char *save) {
    char dir[PATH_MAX], **v; size_t n;
    if (snprintf(dir, sizeof dir, "%s-backups", save) >= (int)sizeof dir) return;
    if (names_of(dir, &v, &n)) return;
    for (size_t i = 0; i < n; i++) {
        if (strncmp(v[i], CLOUD_STAGE_PREFIX, sizeof CLOUD_STAGE_PREFIX - 1) &&
            strncmp(v[i], START_STAGE_PREFIX, sizeof START_STAGE_PREFIX - 1)) continue;
        char p[PATH_MAX];
        if (snprintf(p, sizeof p, "%s/%s", dir, v[i]) < (int)sizeof p && rm_tree(p))
            SRED("cannot remove leftover backup staging %s (errno=%d)", p, errno);
    }
    free_names(v, n);
}

// Restore a cloud archive into same-filesystem staging outside the dated-backup naming convention, verify it completely via ss_read,
// atomically publish it to a collision-free backup name, and only then prune older cloud backups
static int backup_cloud_restore(const char *save, const char *bundle, ss_meta *other, char *kept, size_t kn) {
    static _Atomic unsigned seq;
    char dir[PATH_MAX], stage[PATH_MAX];
    kept[0] = 0;
    if (ensure_backup_root(save, dir, sizeof dir)) return -1;
    if (snprintf(stage, sizeof stage, "%s/%s%d-%u", dir, CLOUD_STAGE_PREFIX, (int)getpid(), atomic_fetch_add(&seq, 1)) >= (int)sizeof stage) {
        errno = ENAMETOOLONG; return -1;
    }
    if (mkdir(stage, 0755)) return -1;
    if (ss_read(bundle, stage, other)) {
        int e = errno; rm_tree(stage); errno = e; return -1;
    }
    if (publish_staged_backup(dir, stage, "cloud", kept, kn)) {
        int e = errno; rm_tree(stage); errno = e; return -1;
    }
    prune_backups(save, "cloud", kept);
    return 0;
}

// ---------- the copy at each start ----------
#define BLOG(...) do { fprintf(stderr, "[dm] save backup: " __VA_ARGS__); fputc('\n', stderr); } while (0)
#define BRED(...) do { fprintf(stderr, "[dm] [RED] save backup: " __VA_ARGS__); fputc('\n', stderr); } while (0)
#define START_SIDE "start"                 // its own side, so start copies never push sync's backups (local, cloud) out of KEEP_BACKUPS
#define START_HASH_FILE ".hash"            // <hash>\t<bytes>\n beside save/ inside <date> start, so the next start compares without re-hashing the backup
#define START_BUDGET_BYTES ((int64_t)(256 << 20))   // 256 MiB logical cap across retained start copies; the newest 1 always stays
static int64_t g_start_budget = START_BUDGET_BYTES; // test override in t_save_sync_metadata.c

static int read_start_hash(const char *bdir, char *hash_out, int64_t *bytes_out) {
    char p[PATH_MAX], ln[128];
    if (snprintf(p, sizeof p, "%s/%s", bdir, START_HASH_FILE) >= (int)sizeof p) return -1;
    FILE *f = fopen(p, "r"); if (!f) return -1;
    int ok = fgets(ln, sizeof ln, f) != NULL;
    fclose(f);
    if (!ok || strspn(ln, "0123456789abcdef") != SS_HASH) return -1;
    if (ln[SS_HASH] != '\0' && ln[SS_HASH] != '\n' && ln[SS_HASH] != '\t' && ln[SS_HASH] != ' ') return -1;
    if (hash_out) { memcpy(hash_out, ln, SS_HASH); hash_out[SS_HASH] = 0; }
    if (bytes_out) {
        *bytes_out = -1;
        if (ln[SS_HASH] == '\t' || ln[SS_HASH] == ' ') {
            char *end = NULL; long long v = strtoll(ln + SS_HASH + 1, &end, 10);
            if (end && end != ln + SS_HASH + 1 && (*end == '\n' || *end == '\0') && v >= 0) *bytes_out = (int64_t)v;
        }
    }
    return 0;
}

static int write_start_hash(const char *stage, const ss_meta *now) {
    char p[PATH_MAX], buf[96];
    if (snprintf(p, sizeof p, "%s/%s", stage, START_HASH_FILE) >= (int)sizeof p) { errno = ENAMETOOLONG; return -1; }
    int n = snprintf(buf, sizeof buf, "%s\t%lld\n", now->hash, (long long)now->bytes);
    if (n <= 0 || n >= (int)sizeof buf) { errno = EINVAL; return -1; }
    int fd = open(p, O_WRONLY | O_CREAT | O_EXCL, 0644);
    if (fd < 0) return -1;
    int err = write_all(fd, buf, (size_t)n) ? (errno ? errno : EIO) : 0;
    if (close(fd) && !err) err = errno;
    if (err) { unlink(p); errno = err; return -1; }
    return 0;
}

static int64_t dir_bytes(const char *dir) {
    char **v; size_t n;
    if (names_of(dir, &v, &n)) return errno == ENOENT ? 0 : -1;
    int64_t total = 0;
    for (size_t i = 0; i < n; i++) {
        if (!strcmp(v[i], ".DS_Store")) continue;
        char a[PATH_MAX]; struct stat st;
        if (snprintf(a, sizeof a, "%s/%s", dir, v[i]) >= (int)sizeof a || lstat(a, &st)) { total = -1; break; }
        if (S_ISDIR(st.st_mode)) {
            int64_t sub = dir_bytes(a);
            if (sub < 0) { total = -1; break; }
            total += sub;
        } else if (S_ISREG(st.st_mode)) total += (int64_t)st.st_size;
    }
    free_names(v, n);
    return total;
}

static int64_t backup_bytes(const char *bdir) {
    int64_t cached = -1;
    if (!read_start_hash(bdir, NULL, &cached) && cached >= 0) return cached;
    int64_t total = 0;
    for (int i = 0; i < 2; i++) {
        char f[PATH_MAX];
        if (snprintf(f, sizeof f, "%s/%s", bdir, FOLDERS[i]) >= (int)sizeof f) return -1;
        int64_t sub = dir_bytes(f);
        if (sub < 0) return -1;
        total += sub;
    }
    return total;
}

// The newest start copy's backup folder (<save>-backups/<newest> start), "" when there is none
static void newest_start_copy(const char *save, char *out, size_t n) {
    char dir[PATH_MAX], **v; size_t count; out[0] = 0;
    if (snprintf(dir, sizeof dir, "%s-backups", save) >= (int)sizeof dir) return;
    if (names_of(dir, &v, &count)) return;
    const char *best = NULL;
    for (size_t i = 0; i < count; i++) {
        if (!is_backup(v[i], START_SIDE)) continue;
        if (!best || by_backup_order(&best, &v[i]) < 0) best = v[i];
    }
    if (best) {
        int w = snprintf(out, n, "%s/%s", dir, best);
        if (w < 0 || w >= (int)n) out[0] = 0;
    }
    free_names(v, count);
}

// Keep at most KEEP_BACKUPS start copies and at most g_start_budget logical bytes across them, oldest pruned first;
// `made` (just published) always stays even if a single save exceeds the budget.
static void prune_start_backups(const char *save, const char *made, int64_t made_bytes) {
    char dir[PATH_MAX], **v; size_t n, k = 0, gone = 0;
    if (snprintf(dir, sizeof dir, "%s-backups", save) >= (int)sizeof dir) return;
    if (names_of(dir, &v, &n)) return;
    const char *mine = strrchr(made, '/'); mine = mine ? mine + 1 : made;
    for (size_t i = 0; i < n; i++) if (is_backup(v[i], START_SIDE) && strcmp(v[i], mine)) v[k++] = v[i]; else free(v[i]);
    if (k) qsort(v, k, sizeof *v, by_backup_order);
    size_t keep_from = k;
    int64_t budget = g_start_budget, total = made_bytes;
    for (size_t i = k; i-- > 0; ) {
        if (k - i > (size_t)(KEEP_BACKUPS - 1)) break;
        if (budget > 0) {
            char p[PATH_MAX];
            if (snprintf(p, sizeof p, "%s/%s", dir, v[i]) >= (int)sizeof p) break;
            int64_t sz = backup_bytes(p);
            if (sz < 0) sz = 0;
            if (sz > budget || total > budget - sz) break;
            total += sz;
        }
        keep_from = i;
    }
    for (size_t i = 0; i < keep_from; i++) {
        char p[PATH_MAX];
        if (snprintf(p, sizeof p, "%s/%s", dir, v[i]) >= (int)sizeof p) continue;
        if (rm_tree(p)) BRED("cannot remove the old start backup %s (errno=%d)", p, errno);
        else gone++;
    }
    if (gone) BLOG("removed %zu old start backup%s", gone, gone == 1 ? "" : "s");
    free_names(v, k);
}

// The committed save as the game is about to start from it, cloned into same-filesystem staging and atomically published to
// <save>-backups/<date> start (laid out as sync's backups: save, save_device, plus .hash). Skipped when DM_SAVE_BACKUPS=0,
// when there is no save, or when its hash matches the newest start copy's. Older copies are pruned only after atomic publish;
// a failure removes its staging folder, logs a [RED] line, and lets the game start.
// started: the hash of the save the game starts from ("" for no save), or "?" when it cannot be read.
static void keep_start_copy_n(const char *save, int nfolders, const ss_meta *known, char started[SS_HASH + 1]) {
    ss_meta scanned;
    const ss_meta *now = known;
    snprintf(started, SS_HASH + 1, "?");
    if (!now) {
        if (ss_scan_n(save, nfolders, &scanned)) { BRED("%s cannot be read (errno=%d): no copy of it this start", save, errno); return; }
        now = &scanned;
    }
    snprintf(started, SS_HASH + 1, "%s", now->files ? now->hash : "");
    const char *opt = getenv("DM_SAVE_BACKUPS");
    if ((opt && !strcmp(opt, "0")) || !now->files) return;
    char newest[PATH_MAX], last_hash[SS_HASH + 1];
    newest_start_copy(save, newest, sizeof newest);
    if (*newest) {
        if (!read_start_hash(newest, last_hash, NULL)) {
            if (!strcmp(last_hash, now->hash)) return;
        } else {
            char ns[PATH_MAX]; ss_meta last;
            if (snprintf(ns, sizeof ns, "%s/save", newest) < (int)sizeof ns && !ss_scan_n(ns, nfolders, &last) && !strcmp(last.hash, now->hash)) return;
        }
    }
    static _Atomic unsigned seq;
    char dir[PATH_MAX], stage[PATH_MAX], made[PATH_MAX];
    if (ensure_backup_root(save, dir, sizeof dir)) { BRED("cannot make %s-backups (errno=%d): no copy of the save this start", save, errno); return; }
    if (snprintf(stage, sizeof stage, "%s/%s%d-%u", dir, START_STAGE_PREFIX, (int)getpid(), atomic_fetch_add(&seq, 1)) >= (int)sizeof stage) {
        BRED("start backup staging path is too long: no copy of the save this start"); return;
    }
    if (mkdir(stage, 0755)) { BRED("cannot make %s (errno=%d): no copy of the save this start", stage, errno); return; }
    for (int i = 0; i < nfolders; i++) {
        char from[PATH_MAX], to[PATH_MAX]; folder_path(save, i, from, sizeof from);
        if (snprintf(to, sizeof to, "%s/%s", stage, FOLDERS[i]) >= (int)sizeof to) {
            rm_tree(stage); BRED("start backup path is too long: no copy of the save this start"); return;
        }
        int h = has_entries(from);
        if (h < 0 || (h && clonefile(from, to, 0))) {
            int e = errno; rm_tree(stage);
            BRED("%s %s failed (errno=%d): no copy of the save this start", h < 0 ? "reading" : "cloning", from, e); return;
        }
    }
    for (int i = 0; i < nfolders; i++) {
        char from[PATH_MAX], to[PATH_MAX]; struct stat st;
        if (size_file_path(save, i, from, sizeof from) || snprintf(to, sizeof to, "%s/%s", stage, SIZE_FILES[i]) >= (int)sizeof to) {
            rm_tree(stage); BRED("start backup path is too long: no copy of the save this start"); return;
        }
        if (lstat(from, &st)) {
            if (errno == ENOENT) continue;
            int e = errno; rm_tree(stage);
            BRED("reading %s failed (errno=%d): no copy of the save this start", from, e); return;
        }
        if (S_ISREG(st.st_mode) && clonefile(from, to, 0)) {
            int e = errno; rm_tree(stage);
            BRED("cloning %s failed (errno=%d): no copy of the save this start", from, e); return;
        }
    }
    if (write_start_hash(stage, now)) {
        int e = errno; rm_tree(stage);
        BRED("writing %s/%s failed (errno=%d): no copy of the save this start", stage, START_HASH_FILE, e); return;
    }
    if (publish_staged_backup(dir, stage, START_SIDE, made, sizeof made)) {
        int e = errno; rm_tree(stage);
        BRED("publishing start backup from %s failed (errno=%d): no copy of the save this start", stage, e); return;
    }
    prune_start_backups(save, made, now->bytes);
    BLOG("the save as the game starts from it (%d files) is kept in %s", now->files, made);
}

// ---------- a session before its first frame (DM_SAVE_FIRST_FRAME=1) ----------
static int replace_n(const char *save, int nfolders, const char *bundle, const char *side, ss_meta *r, char *kept, size_t kn);
// Until the game shows its first frame (save_sync_confirm) a session is not known to be playable: a new build may fail at boot after it wrote a save. So the
// session's saves stay on this device, and <save>.pending names the save the session started from (its hash, "none" for no save). A process that ends before
// its first frame leaves the file, and the save's next mount puts that save back from its start copy, keeping what the failed session wrote in
// <save>-backups/<date> pending. The file goes only when a session reaches its first frame: until then nothing of this save is sent.
static void pending_path(const char *save, char *out, size_t n) { snprintf(out, n, "%s.pending", save); }
static int read_pending(const char *save, char hash[SS_HASH + 1]) {   // 1: a session that did not reach its first frame (hash "" for no save), 0: none, -1: unreadable
    char p[PATH_MAX], ln[SS_HASH + 8];
    pending_path(save, p, sizeof p);
    FILE *f = fopen(p, "r");
    if (!f) return errno == ENOENT ? 0 : -1;
    int ok = fgets(ln, sizeof ln, f) != NULL;
    fclose(f);
    if (!ok) return -1;
    ln[strcspn(ln, "\n")] = 0;
    if (!strcmp(ln, "none")) { hash[0] = 0; return 1; }
    if (strlen(ln) != SS_HASH || strspn(ln, "0123456789abcdef") != SS_HASH) return -1;
    snprintf(hash, SS_HASH + 1, "%s", ln);
    return 1;
}
static int write_pending(const char *save, const char *hash) {
    char p[PATH_MAX], tmp[PATH_MAX + 16], buf[SS_HASH + 2];
    pending_path(save, p, sizeof p); snprintf(tmp, sizeof tmp, "%s.tmp", p);
    int n = snprintf(buf, sizeof buf, "%s\n", *hash ? hash : "none");
    int fd = open(tmp, O_WRONLY | O_CREAT | O_TRUNC, 0644);
    if (fd < 0) return -1;
    int e = write_all(fd, buf, (size_t)n) ? (errno ? errno : EIO) : 0;
    if (close(fd) && !e) e = errno;
    if (!e && rename(tmp, p)) e = errno;
    if (e) { unlink(tmp); errno = e; return -1; }
    return 0;
}
// The newest start copy with this hash, "" when none is kept
static void start_copy_with(const char *save, const char *hash, char *out, size_t n) {
    char dir[PATH_MAX], **v, h[SS_HASH + 1]; size_t count; out[0] = 0;
    if (snprintf(dir, sizeof dir, "%s-backups", save) >= (int)sizeof dir || names_of(dir, &v, &count)) return;
    const char *best = NULL;
    for (size_t i = 0; i < count; i++) {
        char p[PATH_MAX];
        if (!is_backup(v[i], START_SIDE) || snprintf(p, sizeof p, "%s/%s", dir, v[i]) >= (int)sizeof p || read_start_hash(p, h, NULL) || strcmp(h, hash)) continue;
        if (!best || by_backup_order(&best, &v[i]) < 0) best = v[i];
    }
    if (best && snprintf(out, n, "%s/%s", dir, best) >= (int)n) out[0] = 0;
    free_names(v, count);
}
// A session that ended before its first frame: its save goes back to the one it started from. 0: in place (or nothing to do), -1: the save may not be mounted
// (what it is made of stays where the journal says, as after a pull that could not be put back)
static int undo_pending(const char *save, const char *title, int nfolders) {
    char started[SS_HASH + 1], copy[PATH_MAX], from[PATH_MAX], tmp[PATH_MAX], bundle[PATH_MAX], kept[PATH_MAX];
    int pr = read_pending(save, started);
    if (pr < 0) { SRED("%s.pending cannot be read (errno=%d): this device's save stays as it is and is not sent until a session reaches its first frame", save, errno); return 0; }
    if (!pr) return 0;
    ss_meta now, back;
    if (ss_scan_n(save, nfolders, &now)) { SRED("%s cannot be read (errno=%d): not put back to the save before the session that ended before its first frame", save, errno); return 0; }
    if (now.files ? !strcmp(now.hash, started) : !*started) { SLOG("the last session ended before its first frame without changing the save; it stays held until a session reaches its first frame"); return 0; }
    snprintf(tmp, sizeof tmp, "%s.sync-tmp", save); snprintf(bundle, sizeof bundle, "%s/pending.dmsync", tmp);
    if (*started) {
        start_copy_with(save, started, copy, sizeof copy);
        if (!*copy) { SRED("the last session ended before its first frame after changing the save, and the save it started from is not kept (DM_SAVE_BACKUPS=0?): this device's save stays as it is and is not sent until a session reaches its first frame"); return 0; }
        snprintf(from, sizeof from, "%s/save", copy);
    } else snprintf(from, sizeof from, "%s/none", tmp);
    if (rm_tree(tmp) || mkdirs(tmp) || (!*started && mkdirs(from)) || ss_pack_n(from, title, bundle, nfolders, &back)) { SRED("cannot stage the save the last session started from (errno=%d): this device's save stays as it is and is not sent until a session reaches its first frame", errno); rm_tree(tmp); return 0; }
    int r = replace_n(save, nfolders, bundle, "pending", &back, kept, sizeof kept);
    rm_tree(tmp);
    if (r == -2) { SRED("putting back the save the last session started from failed (errno=%d), and this device's could not all be put back: it is not mounted; what is not in %s is kept in %s, and the next start tries again", errno, save, kept); return -1; }
    if (r) { SRED("putting back the save the last session started from failed (errno=%d): this device's save stays as it is and is not sent until a session reaches its first frame", errno); return 0; }
    SLOG("the last session ended before its first frame: the save it started from is back%s%s", *kept ? ", and what it wrote is kept in " : "", kept);
    return 0;
}

// DM_SAVE_SYNC_ONE_USER=1, with the files named by slot: only user 1 (user 0 here) and the device save it carries sync, and only in a session user 1 plays: slot numbers
// name nobody across devices
static int one_user(void) { const char *e = getenv("DM_SAVE_SYNC_ONE_USER"); return !by_person() && e && !strcmp(e, "1"); }

// DM_SAVE_SYNC_USERS: user's stem into out (1), or 0 when that user does not sync. A bad entry, "device", or a stem two users share is told once and syncs nothing
static int stem_ok(const char *p, size_t len) {
    if (!len || len > SS_STEM || (len == 1 && *p == '-')) return 0;
    for (size_t i = 0; i < len; i++) {
        char c = p[i];
        if (!((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') || c == '_' || c == '-')) return 0;
    }
    return !(len == 6 && !strncasecmp(p, "device", 6));
}
static int user_stem(int user, char out[SS_STEM + 1]) {
    static _Atomic int told;
    char stems[SS_USERS][SS_STEM + 1] = {{0}};
    const char *p = getenv("DM_SAVE_SYNC_USERS"); int bad = 0;
    for (int u = 0; p && *p && u < SS_USERS; u++) {
        size_t len = strcspn(p, ",");
        if (stem_ok(p, len)) memcpy(stems[u], p, len);
        else if (len && !(len == 1 && *p == '-')) bad = 1;   // '-' and empty: this user does not sync
        p = p[len] ? p + len + 1 : NULL;
    }
    if (p && *p) bad = 1;   // more than one entry per user
    for (int u = 0; u < SS_USERS; u++)
        for (int v = u + 1; v < SS_USERS; v++)
            if (*stems[u] && !strcasecmp(stems[u], stems[v])) { bad = 1; stems[v][0] = 0; if (u == user || v == user) user = -1; }
    if (bad && !atomic_exchange(&told, 1)) SRED("DM_SAVE_SYNC_USERS=%s: an entry that is no stem (1..%d letters, digits, '_' or '-'; not \"device\"), one stem for two users, or more than %d entries: those users do not sync", getenv("DM_SAVE_SYNC_USERS"), SS_STEM, SS_USERS);
    if (user < 0 || !*stems[user]) return 0;
    memcpy(out, stems[user], SS_STEM + 1);
    return 1;
}
// The name of a part's cloud file in <folder>/<title ID>; 0 when that part does not sync
static int part_file(int part, char *out, size_t n) {
    char stem[SS_STEM + 1];
    if (!part_ok(part)) return 0;
    if (!by_person()) {
        if (part == SS_DEVICE || (part && one_user())) return 0;
        return (part ? snprintf(out, n, "save_user%d.dmsync", part + 1) : snprintf(out, n, "save.dmsync")) < (int)n;
    }
    if (part == SS_DEVICE) return snprintf(out, n, "device.dmsync") < (int)n;
    return user_stem(part, stem) && snprintf(out, n, "%s.dmsync", stem) < (int)n;
}

// A DM_SAVE_SYNC value → <folder>/<title ID>/<the part's file>; 0 when it does not sync
static int cloud_path_user(const char *v, const char *title, int part, char *out, size_t n) {
    char dir[PATH_MAX], id[24], fname[SS_STEM + 16];
    if (!v || !*v || !strcmp(v, "0") || !part_file(part, fname, sizeof fname)) return 0;
    if (!strcmp(v, "icloud")) {
#if TARGET_OS_OSX
        const char *home = getenv("HOME"); char drive[PATH_MAX]; struct stat st;
        snprintf(drive, sizeof drive, "%s/Library/Mobile Documents/com~apple~CloudDocs", home ? home : "");
        if (!home || stat(drive, &st)) {
            if (errno == EPERM || errno == EACCES) SLOG("off: this app may not open iCloud Drive (System Settings > Privacy & Security > Files and Folders)");
            else SLOG("off: iCloud Drive is not on for this Mac (no %s)", drive);
            return 0;
        }
        snprintf(dir, sizeof dir, "%s/nxnative Saves", drive);
#else
        SLOG("off: DM_SAVE_SYNC=icloud is the Mac's iCloud Drive folder; on this device, choose the folder in the launcher (Cloud saves)");
        return 0;
#endif
    } else snprintf(dir, sizeof dir, "%s", v);
    size_t L = strlen(dir); while (L > 1 && dir[L - 1] == '/') dir[--L] = 0;
    upper_title(title, id, sizeof id);
    if (!*id || strchr(id, '/')) return 0;
    // The game's own folder chosen instead of the one above it (a picker shows <folder>/<title ID> once another device has synced): taken as it is, not given a second <title ID>
    const char *last = strrchr(dir, '/');
    if (!strcasecmp(last ? last + 1 : dir, id)) return snprintf(out, n, "%s/%s", dir, fname) < (int)n;
    return snprintf(out, n, "%s/%s/%s", dir, id, fname) < (int)n;
}
static int cloud_file_user(const char *title, int user, char *out, size_t n) { return cloud_path_user(getenv("DM_SAVE_SYNC"), title, user, out, n); }
int save_sync_cloud_file(const char *title, const char *folder, int part, char *out, size_t n) {
    return title && out && n && cloud_path_user(folder ? folder : getenv("DM_SAVE_SYNC"), title, part, out, n);
}
int save_sync_part_dir(const char *base, int part, char *out, size_t n) {
    if (!base || !out || !n || !part_ok(part)) return -1;
    size_t L = strlen(base); while (L > 1 && base[L - 1] == '/') L--;
    int w = part == SS_DEVICE ? snprintf(out, n, "%.*s_device", (int)L, base) : part ? snprintf(out, n, "%.*s_user%d", (int)L, base, part + 1) : snprintf(out, n, "%.*s", (int)L, base);
    return !L || w < 0 || w >= (int)n ? -1 : 0;
}
int save_sync_device_part(void) { return by_person() ? SS_DEVICE : 0; }

// The platform's fetch, given at most `ms`: a download iCloud never finishes must not hold the game at its first save mount. One that comes too late is dropped.
// Each fetch writes a file of its own (part: <local>.<pid>-<n>.part), renamed to `local` only by the caller that still waits for it: a fetch that came too late
// removes its own file and nothing else, so it never writes over or removes what a later attempt fetched to the same `local` (the sender's out/cloud.dmsync)
typedef struct { pthread_mutex_t mu; pthread_cond_t cv; int done, abandoned, result, want_id; ss_cloud_id id; char cloud[PATH_MAX], part[PATH_MAX + 32]; } fetch_job;
static void *fetch_thread(void *p) {
    fetch_job *j = p; int r = front_save_sync_fetch(j->cloud, j->part, j->want_id ? &j->id : NULL);
    pthread_mutex_lock(&j->mu); j->done = 1; j->result = r; int late = j->abandoned; pthread_cond_signal(&j->cv); pthread_mutex_unlock(&j->mu);
    if (late) { unlink(j->part); pthread_mutex_destroy(&j->mu); pthread_cond_destroy(&j->cv); free(j); }
    return NULL;
}
static void deadline(int ms, struct timespec *ts) {
    clock_gettime(CLOCK_REALTIME, ts);
    ts->tv_sec += ms / 1000; ts->tv_nsec += (long)(ms % 1000) * 1000000;
    if (ts->tv_nsec >= 1000000000) { ts->tv_sec++; ts->tv_nsec -= 1000000000; }
}
static int fetch_timed(const char *cloud, const char *local, int ms, ss_cloud_id *id) {   // front_save_sync_fetch's answer, or -1 at the time limit (or with no thread to wait on)
    static _Atomic unsigned seq;
    if (id) memset(id, 0, sizeof *id);
    fetch_job *j = calloc(1, sizeof *j); pthread_t t;
    if (!j) return -1;
    pthread_mutex_init(&j->mu, NULL); pthread_cond_init(&j->cv, NULL);
    j->want_id = id != NULL;
    snprintf(j->cloud, sizeof j->cloud, "%s", cloud); snprintf(j->part, sizeof j->part, "%s.%d-%u.part", local, (int)getpid(), atomic_fetch_add(&seq, 1));
    int e = pthread_create(&t, NULL, fetch_thread, j);
    if (e) { pthread_mutex_destroy(&j->mu); pthread_cond_destroy(&j->cv); free(j); SRED("no thread to fetch the cloud's save (error %d)", e); return -1; }   // not fetched on this thread: a download that never finishes would hold the game
    pthread_detach(t);
    struct timespec ts; deadline(ms, &ts);
    pthread_mutex_lock(&j->mu);
    while (!j->done && pthread_cond_timedwait(&j->cv, &j->mu, &ts) != ETIMEDOUT) {}
    int r = j->done ? j->result : -1, mine = j->done;
    if (!mine) j->abandoned = 1;   // the thread frees it when it ends
    pthread_mutex_unlock(&j->mu);
    if (mine) {
        if (r == 1 && rename(j->part, local)) { SRED("cannot put the cloud's save at %s (errno=%d)", local, errno); r = -1; }
        if (r != 1) unlink(j->part);   // what a fetch that failed left, if anything
        if (id && (r == 0 || r == 1)) *id = j->id;
        pthread_mutex_destroy(&j->mu); pthread_cond_destroy(&j->cv); free(j);
    } else SLOG("the cloud's save did not come within %d s", ms / 1000);
    return r;
}

// ---------- the two directions ----------
// The pull's journal, <save>.pull: written and synced before the first of this device's folders moves, removed once the cloud's save is wholly in place (the commit
// point). It names the backup folder and, for each folder, what this device had there: nothing, an empty folder (the host makes DM_SAVE at every mount), or a save,
// with that folder's device and inode. A rename or a swap moves a folder whole and keeps its inode, so wherever a pull that failed, or an app killed in the middle of
// one, left this device's folder (in place, or in the backups), recover() finds it and puts it back. The journal lies beside the save: <save>.sync-tmp is cleared at
// every start and <save>-backups is pruned, and the mount reads it before either (mount_once). An app kill is covered; a power loss is not claimed (the folder renames
// are not synced to the disk)
enum { HAD_NONE, HAD_EMPTY, HAD_SAVE };   // what this device had in a folder before the pull
enum { SIZE_UNTRACKED = -1, SIZE_NONE = 0, SIZE_PRESENT = 1 };   // what this device had for a .size record before the pull (-1: legacy journal without size lines)
typedef struct { char kept[PATH_MAX]; int had[2], had_size[2]; uint64_t dev[2], ino[2], size_dev[2], size_ino[2]; } pull_journal;
static void journal_path(const char *save, char *out, size_t n) { snprintf(out, n, "%s.pull", save); }
static int journal_write(const char *save, const pull_journal *j) {
    char p[PATH_MAX], t[PATH_MAX + 8], b[PATH_MAX + 768], dir[PATH_MAX]; int e = 0;
    journal_path(save, p, sizeof p); snprintf(t, sizeof t, "%s.tmp", p);
    int L = snprintf(b, sizeof b, "# save sync (dm/host/save_sync.c): a pull of the cloud's save in progress; the next start puts this device's save back\nkept\t%s\n", j->kept);
    for (int i = 0; i < 2 && L > 0 && L < (int)sizeof b; i++)
        L += snprintf(b + L, sizeof b - (size_t)L, "folder\t%d\t%d\t%llu\t%llu\n", i, j->had[i], (unsigned long long)j->dev[i], (unsigned long long)j->ino[i]);
    for (int i = 0; i < 2 && L > 0 && L < (int)sizeof b; i++)
        L += snprintf(b + L, sizeof b - (size_t)L, "size\t%d\t%d\t%llu\t%llu\n", i, j->had_size[i], (unsigned long long)j->size_dev[i], (unsigned long long)j->size_ino[i]);
    if (L <= 0 || L >= (int)sizeof b) { errno = ENAMETOOLONG; return -1; }
    int fd = open(t, O_WRONLY | O_CREAT | O_TRUNC, 0644);
    if (fd < 0) return -1;
    if (write_all(fd, b, (size_t)L) || fsync(fd)) e = errno;
    if (close(fd) && !e) e = errno;
    if (!e && rename(t, p)) e = errno;
    if (e) { unlink(t); errno = e; return -1; }
    snprintf(dir, sizeof dir, "%s", p); char *s = strrchr(dir, '/'); if (s) *s = 0;   // the rename on the disk too, as far as the folder's sync goes
    if (s && (fd = open(dir, O_RDONLY)) >= 0) { fsync(fd); close(fd); }
    return 0;
}
static int journal_read(const char *save, pull_journal *j) {   // 1: a pull did not finish; 0: none; -1: a journal that cannot be read
    char p[PATH_MAX], line[PATH_MAX + 64]; int got = 0, got_size = 0, bad = 0;
    journal_path(save, p, sizeof p); memset(j, 0, sizeof *j);
    j->had_size[0] = j->had_size[1] = SIZE_UNTRACKED;
    FILE *f = fopen(p, "r");
    if (!f) return errno == ENOENT ? 0 : -1;
    while (fgets(line, sizeof line, f)) {
        line[strcspn(line, "\n")] = 0;
        int i, had; unsigned long long dev, ino;
        if (!strncmp(line, "kept\t", 5)) { snprintf(j->kept, sizeof j->kept, "%s", line + 5); got |= 4; }
        else if (sscanf(line, "folder\t%d\t%d\t%llu\t%llu", &i, &had, &dev, &ino) == 4 && i >= 0 && i < 2 && had >= HAD_NONE && had <= HAD_SAVE) {
            j->had[i] = had; j->dev[i] = dev; j->ino[i] = ino; got |= 1 << i;
        } else if (!strncmp(line, "size\t", 5)) {
            if (sscanf(line, "size\t%d\t%d\t%llu\t%llu", &i, &had, &dev, &ino) == 4 && i >= 0 && i < 2 && (had == SIZE_NONE || had == SIZE_PRESENT)) {
                j->had_size[i] = had; j->size_dev[i] = dev; j->size_ino[i] = ino; got_size |= 1 << i;
            } else bad = 1;
        }
    }
    fclose(f);
    return !bad && got == 7 && (got_size == 0 || got_size == 3) ? 1 : -1;
}
static int is_folder(const char *p, uint64_t dev, uint64_t ino) { struct stat st; return !lstat(p, &st) && S_ISDIR(st.st_mode) && (uint64_t)st.st_dev == dev && (uint64_t)st.st_ino == ino; }
static int is_reg_file(const char *p, uint64_t dev, uint64_t ino) { struct stat st; return !lstat(p, &st) && S_ISREG(st.st_mode) && (uint64_t)st.st_dev == dev && (uint64_t)st.st_ino == ino; }
// This device's save back as it was before the pull the journal describes, from wherever that pull stopped; then the journal goes. Run again after it stopped itself,
// it goes on from there. What it removes is only ever the cloud's (still in the cloud): a folder or size record that is not the one the journal names, or one where this device had none.
// 0: back (the journal removed); -1: not (the journal kept, and with it what this device's save is made of)
static int recover_n(const char *save, int nfolders, const pull_journal *j) {
    int ok = 1;
    for (int i = 0; i < nfolders; i++) {
        char here[PATH_MAX], old[PATH_MAX];
        folder_path(save, i, here, sizeof here); snprintf(old, sizeof old, "%s/%s", j->kept, FOLDERS[i]);
        if (j->had[i] == HAD_SAVE) {
            if (is_folder(here, j->dev[i], j->ino[i])) {   // in place: a folder of this name in the backups is the cloud's, on its way in
                if (*j->kept && !access(old, F_OK) && rm_tree(old)) ok = 0;
            } else if (*j->kept && is_folder(old, j->dev[i], j->ino[i])) {   // in the backups: swapped back over the cloud's, which then goes
                if (access(here, F_OK) ? rename(old, here) : renamex_np(old, here, RENAME_SWAP) || rm_tree(old)) ok = 0;
            } else { SRED("%s: this device's folder is neither in place nor in %s", here, *j->kept ? j->kept : "the backups"); ok = 0; }
        } else {   // no save of this device's here: none again (an empty folder where there was one), the cloud's removed
            if (!access(here, F_OK) && rm_tree(here)) ok = 0;
            if (ok && j->had[i] == HAD_EMPTY && mkdirs(here)) ok = 0;
        }
    }
    for (int i = 0; i < nfolders; i++) {
        if (j->had_size[i] == SIZE_UNTRACKED) continue;
        char here[PATH_MAX], old[PATH_MAX];
        if (size_file_path(save, i, here, sizeof here)) { ok = 0; continue; }
        if (*j->kept && snprintf(old, sizeof old, "%s/%s", j->kept, SIZE_FILES[i]) >= (int)sizeof old) { ok = 0; continue; }
        if (j->had_size[i] == SIZE_PRESENT) {
            if (is_reg_file(here, j->size_dev[i], j->size_ino[i])) {   // in place: a size record in the backups is the cloud's, on its way in
                if (*j->kept && !access(old, F_OK) && unlink(old)) ok = 0;
            } else if (*j->kept && is_reg_file(old, j->size_dev[i], j->size_ino[i])) {   // in the backups: swapped back over the cloud's, which then goes
                if (access(here, F_OK) ? rename(old, here) : (renamex_np(old, here, RENAME_SWAP) || unlink(old))) ok = 0;
            } else { SRED("%s: this device's size record is neither in place nor in %s", here, *j->kept ? j->kept : "the backups"); ok = 0; }
        } else {   // no size record of this device's here: remove any cloud record put in place
            if (!access(here, F_OK) && unlink(here)) ok = 0;
        }
    }
    if (!ok) return -1;
    if (*j->kept) rmdir(j->kept);   // empty now, unless the player put something there
    char p[PATH_MAX]; journal_path(save, p, sizeof p);
    return unlink(p) && errno != ENOENT ? -1 : 0;
}
static int recover(const char *save, const pull_journal *j) { return recover_n(save, 2, j); }
// The cloud's save replaces this one. It is unpacked beside it first (<save>.sync-tmp/in), the journal written, then each of its folders and size records moved into this device's
// backup folder and swapped from there with the live one (renamex_np, as a Commit swaps): one step puts the cloud's copy in place and leaves this device's in the
// backups, so the staging folder, which every start clears, never holds the only copy of this device's save. A folder or size record the cloud's save does not have goes to the
// backups too, so both hold the same. A step that fails puts everything back (recover, as the next start would after a kill). The older backups of this device's
// saves are pruned only once this one is complete. kept: the backup of this device's save, "" when it had none.
// 0: the cloud's save is in place. -1: this device's save is as it was. -2: it could not be put back: the journal stays, and the next start tries again (until then
// the save is not mounted). errno: the first failure's
static int replace_n(const char *save, int nfolders, const char *bundle, const char *side, ss_meta *r, char *kept, size_t kn) {
    char tmp[PATH_MAX], here[2][PATH_MAX], incoming[2][PATH_MAX], old[2][PATH_MAX];
    char here_sz[2][PATH_MAX], incoming_sz[2][PATH_MAX], old_sz[2][PATH_MAX], jp[PATH_MAX];
    pull_journal j; memset(&j, 0, sizeof j);
    int fresh[2] = {0, 0}, fresh_sz[2] = {0, 0}, e = 0;
    snprintf(tmp, sizeof tmp, "%s.sync-tmp/in", save);
    kept[0] = 0;
    if (rm_tree(tmp) || mkdirs(tmp) || ss_read(bundle, tmp, r)) { e = errno; rm_tree(tmp); errno = e; return -1; }
    for (int i = nfolders; i < 2; i++) {   // a file that carries a device save into a part that has none (save.dmsync under a person's name): taking half of it would lose the rest
        char extra[PATH_MAX], extra_sz[PATH_MAX];
        snprintf(extra, sizeof extra, "%s/%s", tmp, FOLDERS[i]); snprintf(extra_sz, sizeof extra_sz, "%s/%s", tmp, SIZE_FILES[i]);
        if (!access(extra, F_OK) || !access(extra_sz, F_OK)) { rm_tree(tmp); errno = EINVAL; return -1; }
    }
    for (int i = 0; i < nfolders; i++) {
        struct stat st;
        folder_path(save, i, here[i], sizeof here[i]); snprintf(incoming[i], sizeof incoming[i], "%s/%s", tmp, FOLDERS[i]);
        fresh[i] = !access(incoming[i], F_OK);
        int none = lstat(here[i], &st) != 0, h = none ? 0 : has_entries(here[i]);
        if (h < 0) { e = errno; rm_tree(tmp); errno = e; return -1; }   // a folder that cannot be read: nothing has moved (taken as empty, it would be swapped into the staging folder and cleared)
        j.had[i] = none ? HAD_NONE : h ? HAD_SAVE : HAD_EMPTY;
        if (j.had[i] == HAD_SAVE) { j.dev[i] = (uint64_t)st.st_dev; j.ino[i] = (uint64_t)st.st_ino; }
    }
    for (int i = 0; i < nfolders; i++) {
        struct stat st;
        if (size_file_path(save, i, here_sz[i], sizeof here_sz[i]) || snprintf(incoming_sz[i], sizeof incoming_sz[i], "%s/%s", tmp, SIZE_FILES[i]) >= (int)sizeof incoming_sz[i]) {
            e = ENAMETOOLONG; rm_tree(tmp); errno = e; return -1;
        }
        fresh_sz[i] = !access(incoming_sz[i], F_OK);
        if (lstat(here_sz[i], &st)) {
            if (errno != ENOENT) { e = errno; rm_tree(tmp); errno = e; return -1; }
            j.had_size[i] = SIZE_NONE;
        } else if (!S_ISREG(st.st_mode)) {
            e = EINVAL; rm_tree(tmp); errno = e; return -1;
        } else {
            j.had_size[i] = SIZE_PRESENT;
            j.size_dev[i] = (uint64_t)st.st_dev; j.size_ino[i] = (uint64_t)st.st_ino;
        }
    }
    // Reject a per-user archive that somehow contains only save_device/ and no save/
    if (nfolders == 1 && !fresh[0] && !fresh_sz[0] && r->files > 0) {
        rm_tree(tmp); errno = EINVAL; return -1;
    }
    int need_kept = 0;
    for (int i = 0; i < nfolders; i++) if (j.had[i] == HAD_SAVE || j.had_size[i] == SIZE_PRESENT) need_kept = 1;
    if (need_kept && backup_dir(save, side, kept, kn)) { e = errno; kept[0] = 0; rm_tree(tmp); errno = e; return -1; }
    snprintf(j.kept, sizeof j.kept, "%s", kept);
    if (journal_write(save, &j)) { e = errno; if (*kept) rmdir(kept); kept[0] = 0; rm_tree(tmp); errno = e; return -1; }   // nothing of this device's has moved
    for (int i = 0; i < nfolders; i++) {
        snprintf(old[i], sizeof old[i], "%s/%s", kept, FOLDERS[i]);
        if (j.had[i] == HAD_SAVE && fresh[i]) { if (rename(incoming[i], old[i]) || renamex_np(old[i], here[i], RENAME_SWAP)) { e = errno; goto undo; } }
        else if (j.had[i] == HAD_SAVE) { if (rename(here[i], old[i])) { e = errno; goto undo; } }
        else if (fresh[i]) {   // no save in this folder: an empty one is swapped into the staging folder, which is cleared
            if (access(here[i], F_OK) ? rename(incoming[i], here[i]) : renamex_np(incoming[i], here[i], RENAME_SWAP)) { e = errno; goto undo; }
        }
    }
    for (int i = 0; i < nfolders; i++) {
        if (*kept && snprintf(old_sz[i], sizeof old_sz[i], "%s/%s", kept, SIZE_FILES[i]) >= (int)sizeof old_sz[i]) { e = ENAMETOOLONG; goto undo; }
        if (j.had_size[i] == SIZE_PRESENT && fresh_sz[i]) {
            if (rename(incoming_sz[i], old_sz[i]) || renamex_np(old_sz[i], here_sz[i], RENAME_SWAP)) { e = errno; goto undo; }
        } else if (j.had_size[i] == SIZE_PRESENT) {
            if (rename(here_sz[i], old_sz[i])) { e = errno; goto undo; }
        } else if (fresh_sz[i]) {
            if (rename(incoming_sz[i], here_sz[i])) { e = errno; goto undo; }
        }
    }
    journal_path(save, jp, sizeof jp);
    if (unlink(jp)) { e = errno; goto undo; }   // the commit point
    rm_tree(tmp);
    if (*kept) prune_backups(save, side, kept);
    return 0;
undo:
    {   int back = !recover_n(save, nfolders, &j);
        if (back) kept[0] = 0;   // nothing of this device's save is in the backups now
        rm_tree(tmp);   // the cloud's save only (and an empty folder this device had): nothing of this device's save is ever here
        errno = e;
        return back ? -1 : -2; }
}
static int pull_n(const char *save, int nfolders, const char *bundle, ss_meta *r, char *kept, size_t kn) { return replace_n(save, nfolders, bundle, "local", r, kept, kn); }
static int pull(const char *save, const char *bundle, ss_meta *r, char *kept, size_t kn) { return pull_n(save, 2, bundle, r, kept, kn); }

// What this device committed goes to the cloud, unless the cloud already has it. It replaces only what it was compared against: no save, the save last synced
// (<save>.sync), or a damaged file (kept first). A cloud save that changed since this device's last sync (another device sent it, or this device never synced) is
// not replaced: the next start decides between the two (ss_decide: the newer one, or the player's choice when a front end asks).
// 1 = in step with the cloud, 0 = not: the cloud cannot be read or written now (the next Commit, a flush or the Mac launcher tries again), or it waits for the next start
static int send_save_user(const char *save, const char *title, const char *cloud, int user) {
    char tmp[PATH_MAX], snap[PATH_MAX], packed[PATH_MAX], theirs[PATH_MAX], base[SS_HASH + 1], dir[PATH_MAX], kept[PATH_MAX], raw[PATH_MAX + 16], t[32];
    ss_meta mine, other; ss_cloud_id observed = {0}; int ok = 0, got, damaged = 0, sr;
    int nfolders = part_folders(user);
    unsigned bit = 1u << part_index(user);
    kept[0] = 0; raw[0] = 0;
    snprintf(tmp, sizeof tmp, "%s.sync-tmp/out", save); snprintf(snap, sizeof snap, "%s/s", tmp);
    snprintf(packed, sizeof packed, "%s/save.dmsync", tmp); snprintf(theirs, sizeof theirs, "%s/cloud.dmsync", tmp);
    if (rm_tree(tmp) || mkdirs(tmp)) { SRED("cannot make %s (errno=%d)", tmp, errno); goto done; }
    // One consistent clone of committed folder(s) and capacity record(s), taken under the host's path and mount locks once:
    // locks are released before hashing, packing, cloud I/O, or discarding any partial snapshot on error.
    if (dm_fs_snapshot_committed(save, snap)) { SRED("snapshotting %s failed (errno=%d): not sent", save, errno); goto done; }
    if (ss_pack_n(snap, title, packed, nfolders, &mine)) { SRED("packing %s failed (errno=%d)", save, errno); goto done; }
    read_base(save, cloud, base);
    if (!mine.files || !strcmp(mine.hash, base)) { ok = 1; goto done; }   // no save yet, or the one already in step
    if ((got = fetch_timed(cloud, theirs, FETCH_MS, &observed)) < 0) { SLOG("the cloud's save %s cannot be read now; sending later", cloud); goto done; }
    if (!got && *base) {   // no save in the cloud, though this device synced one there: removed, or not listed yet (iCloud on a folder picked again); the next start decides
        static _Atomic unsigned gone_mask;
        if (!(atomic_fetch_or(&gone_mask, bit) & bit)) SLOG("not sent: the cloud has no save for this game, though this device synced one there (removed, or not listed yet); the next start decides");
        goto done;
    }
    int rr = got ? ss_read(theirs, NULL, &other) : SS_READ_OK;
    if (got && rr == SS_READ_UNAVAILABLE) { SLOG("the cloud's save %s cannot be verified now (errno=%d); sending later", cloud, errno); goto done; }
    if (got && rr == SS_READ_MALFORMED) {   // confirmed damaged, so no progress is lost: the file itself is kept before replacing (pruned only after replacement commits)
        if (backup_dir(save, "cloud", kept, sizeof kept) || snprintf(raw, sizeof raw, "%s/save.dmsync", kept) >= (int)sizeof raw || rename(theirs, raw)) { SRED("cannot keep the cloud's damaged save before replacing it (errno=%d); not sent", errno); goto done; }
        damaged = 1;
    }
    else if (got && strcasecmp(other.title, title)) {
        SRED("not sent: the cloud's save %s is %s's, not %s's", cloud, other.title, title);
        goto done;
    }
    else if (got && !strcmp(other.hash, mine.hash)) { write_base(save, cloud, mine.hash); ok = 1; goto done; }
    else if (got && other.files && strcmp(other.hash, base)) {
        static _Atomic unsigned told_mask;   // once per user per session: the sender comes here after every Commit
        when(other.saved, t, sizeof t);
        if (!(atomic_fetch_or(&told_mask, bit) & bit)) SLOG("not sent: the cloud's save (from %s, saved %s) changed since this device's last sync, and so did this one; the next start decides between the two", other.device, t);
        goto done;
    }
    snprintf(dir, sizeof dir, "%s", cloud); *strrchr(dir, '/') = 0;
    sr = mkdirs(dir) ? SS_STORE_ERR : front_save_sync_store(packed, cloud, &observed);
    if (sr != SS_STORE_OK) {
        int err = errno;
        if (damaged) { unlink(raw); rmdir(kept); }
        if (sr == SS_STORE_STALE) SLOG("not sent: the cloud's save %s changed before this device's could replace it; the next start decides between the two", cloud);
        else SRED("sending to %s failed (errno=%d)", cloud, err);
        goto done;
    }
    if (damaged) {
        prune_backups(save, "cloud", kept);
        SRED("the cloud's save %s is damaged; this device's replaces it, and the damaged file is kept in %s", cloud, kept);
    }
    write_base(save, cloud, mine.hash); ok = 1;
    when(mine.saved, t, sizeof t);
    SLOG("sent: %d files, saved %s, to %s", mine.files, t, cloud);
done:
    rm_tree(tmp); *strrchr(tmp, '/') = 0; rmdir(tmp);   // <save>.sync-tmp too, once nothing else is in it (a fetch that came too late may still be)
    return ok;
}
static int send_save(const char *save, const char *title, const char *cloud) { return send_save_user(save, title, cloud, 0); }

// The session's end (hle_dormant.c). This file is also the Mac launcher's, and the tests link it alone: no dm.h, only session_end.h, and a weak fallback for dm_end_on
__attribute__((weak)) void dm_end_on(int stage, const char *what, void (*fn)(void)) { (void)stage; (void)what; (void)fn; }
// ---------- process-level save store ownership (nonblocking OS-released flock) ----------
// Each save store has one stable sibling lock file (<base>.lock), opened with O_CLOEXEC and never unlinked so
// concurrent openers always synchronize on the same inode. Because BSD flock is per open file description,
// same-process aliases reuse the held descriptor by (st_dev, st_ino); fork() drops inherited descriptors in the
// child so parent exit releases ownership for the child immediately.
typedef struct {
    dev_t dev;
    ino_t ino;
    int fd;
    int persistent;
    int temp_refs;
    uint64_t id;
} store_lock_t;
static pthread_mutex_t g_store_lock_mu = PTHREAD_MUTEX_INITIALIZER;
static pthread_once_t g_store_lock_once = PTHREAD_ONCE_INIT;
static store_lock_t *g_store_locks;
static size_t g_store_lock_n, g_store_lock_cap;
static uint64_t g_store_lock_next_id;

static void store_lock_atfork_prepare(void) { pthread_mutex_lock(&g_store_lock_mu); }
static void store_lock_atfork_parent(void) { pthread_mutex_unlock(&g_store_lock_mu); }
static void store_lock_atfork_child(void) {
    for (size_t i = 0; i < g_store_lock_n; i++) close(g_store_locks[i].fd);
    g_store_lock_n = 0;
    pthread_mutex_unlock(&g_store_lock_mu);
}
static void store_lock_init(void) {
    pthread_atfork(store_lock_atfork_prepare, store_lock_atfork_parent, store_lock_atfork_child);
}

static int store_lock_acquire_impl(const char *base, int persistent, uint64_t *token_out) {
    if (token_out) *token_out = 0;
    if (!base || !*base) { errno = EINVAL; return SS_LOCK_ERR; }
    size_t len = strlen(base);
    while (len > 1 && base[len - 1] == '/') len--;
    char lp[PATH_MAX];
    int w = snprintf(lp, sizeof lp, "%.*s.lock", (int)len, base);
    if (w < 0 || (size_t)w >= sizeof lp) { errno = ENAMETOOLONG; return SS_LOCK_ERR; }
    pthread_once(&g_store_lock_once, store_lock_init);
    int fd = open(lp, O_RDWR | O_CREAT | O_CLOEXEC | O_NOFOLLOW, 0644);
    if (fd < 0) return SS_LOCK_ERR;
    struct stat st;
    if (fstat(fd, &st)) { int e = errno; close(fd); errno = e; return SS_LOCK_ERR; }
    if (!S_ISREG(st.st_mode)) { close(fd); errno = EINVAL; return SS_LOCK_ERR; }
    pthread_mutex_lock(&g_store_lock_mu);
    for (size_t i = 0; i < g_store_lock_n; i++) {
        if (g_store_locks[i].dev == st.st_dev && g_store_locks[i].ino == st.st_ino) {
            close(fd);
            if (persistent) g_store_locks[i].persistent = 1;
            else {
                g_store_locks[i].temp_refs++;
                if (token_out) *token_out = g_store_locks[i].id;
            }
            pthread_mutex_unlock(&g_store_lock_mu);
            return SS_LOCK_OK;
        }
    }
    while (flock(fd, LOCK_EX | LOCK_NB) < 0) {
        if (errno == EINTR) continue;
        int e = errno;
        pthread_mutex_unlock(&g_store_lock_mu);
        close(fd);
        errno = e;
        return (e == EWOULDBLOCK || e == EAGAIN) ? SS_LOCK_BUSY : SS_LOCK_ERR;
    }
    if (g_store_lock_n == g_store_lock_cap) {
        size_t ncap = g_store_lock_cap ? g_store_lock_cap * 2 : 16;
        store_lock_t *grown = realloc(g_store_locks, ncap * sizeof *grown);
        if (!grown) {
            pthread_mutex_unlock(&g_store_lock_mu);
            close(fd);
            errno = ENOMEM;
            return SS_LOCK_ERR;
        }
        g_store_locks = grown;
        g_store_lock_cap = ncap;
    }
    uint64_t id = ++g_store_lock_next_id;
    g_store_locks[g_store_lock_n++] = (store_lock_t){
        .dev = st.st_dev,
        .ino = st.st_ino,
        .fd = fd,
        .persistent = persistent,
        .temp_refs = persistent ? 0 : 1,
        .id = id,
    };
    if (!persistent && token_out) *token_out = id;
    pthread_mutex_unlock(&g_store_lock_mu);
    dm_end_on(DM_END_RELEASE, "the save store locks", save_store_release_all);   // once: dm_end_on skips a function it has
    return SS_LOCK_OK;
}

void save_store_release_all(void) {
    pthread_mutex_lock(&g_store_lock_mu);
    for (size_t i = 0; i < g_store_lock_n; i++) close(g_store_locks[i].fd);
    g_store_lock_n = 0;
    pthread_mutex_unlock(&g_store_lock_mu);
}

int save_store_acquire(const char *base) { return store_lock_acquire_impl(base, 1, NULL); }

int save_store_acquire_temp(const char *base, uint64_t *token_out) {
    if (!token_out) { errno = EINVAL; return SS_LOCK_ERR; }
    return store_lock_acquire_impl(base, 0, token_out);
}

void save_store_release(uint64_t token) {
    if (!token) return;
    int close_fd = -1;
    pthread_mutex_lock(&g_store_lock_mu);
    for (size_t i = 0; i < g_store_lock_n; i++) {
        if (g_store_locks[i].id != token) continue;
        if (g_store_locks[i].temp_refs > 0) g_store_locks[i].temp_refs--;
        if (!g_store_locks[i].persistent && g_store_locks[i].temp_refs == 0) {
            close_fd = g_store_locks[i].fd;
            g_store_locks[i] = g_store_locks[--g_store_lock_n];
        }
        break;
    }
    pthread_mutex_unlock(&g_store_lock_mu);
    if (close_fd >= 0) close(close_fd);
}

// ---------- the host: per-user mounts, the shared sender, flushes ----------
typedef struct {
    pthread_mutex_t mount_mu;
    int mounted, unsafe;
    int want, busy, failed;   // a send asked for without a Commit (the mount found this save newer, a flush); a send running; the last one failed
    _Atomic int on, offline;
    uint64_t commits, sent;   // Commits seen; the Commits the last send covered
    char save[PATH_MAX], title[24], cloud[PATH_MAX];
    char pending[PATH_MAX];   // <save>.pending this session wrote, until its first frame
} sync_slot_t;

static pthread_mutex_t g_mu = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t g_cv = PTHREAD_COND_INITIALIZER;
static int g_sender_started;
static int g_confirmed;   // under g_mu: the game showed its first frame (save_sync_confirm)
static int g_ended;       // under g_mu: the session has ended (sync_end): the sender sends nothing more
// DM_SAVE_FIRST_FRAME=1: a front end that starts the game in a view asks for a session's saves to wait for its first frame (save_sync.h); a run without one (the tools,
// a windowless regression run) shows none, so it is off by default
static int hold_for_frame(void) { const char *e = getenv("DM_SAVE_FIRST_FRAME"); return e && !strcmp(e, "1"); }
static int confirmed_locked(void) { return g_confirmed || !hold_for_frame(); }
static sync_slot_t g_slots[SS_PARTS] = {   // by part_index
    {.mount_mu = PTHREAD_MUTEX_INITIALIZER}, {.mount_mu = PTHREAD_MUTEX_INITIALIZER},
    {.mount_mu = PTHREAD_MUTEX_INITIALIZER}, {.mount_mu = PTHREAD_MUTEX_INITIALIZER},
    {.mount_mu = PTHREAD_MUTEX_INITIALIZER}, {.mount_mu = PTHREAD_MUTEX_INITIALIZER},
    {.mount_mu = PTHREAD_MUTEX_INITIALIZER}, {.mount_mu = PTHREAD_MUTEX_INITIALIZER},
    {.mount_mu = PTHREAD_MUTEX_INITIALIZER},
};

static int sender_next_slot_locked(void) {
    if (g_ended || !confirmed_locked()) return -1;
    for (int i = 0; i < SS_PARTS; i++) {
        if (atomic_load(&g_slots[i].on) && g_slots[i].want) return i;
    }
    for (int i = 0; i < SS_PARTS; i++) {
        if (atomic_load(&g_slots[i].on) && g_slots[i].commits != g_slots[i].sent) return i;
    }
    return -1;
}

static void *sender(void *arg) {
    (void)arg;
    pthread_mutex_lock(&g_mu);
    for (;;) {
        int u;
        while ((u = sender_next_slot_locked()) < 0) pthread_cond_wait(&g_cv, &g_mu);
        sync_slot_t *sl = &g_slots[u];
        for (uint64_t seen = sl->commits; !sl->want; ) {   // quiet for QUIET_MS since the last Commit (a flush does not wait)
            struct timespec ts; deadline(QUIET_MS, &ts);
            int r = 0;
            while (!sl->want && sl->commits == seen && r != ETIMEDOUT) r = pthread_cond_timedwait(&g_cv, &g_mu, &ts);
            if (sl->commits == seen) break;
            seen = sl->commits;
        }
        uint64_t upto = sl->commits;
        char save[PATH_MAX], title[24], cloud[PATH_MAX];
        snprintf(save, sizeof save, "%s", sl->save);
        snprintf(title, sizeof title, "%s", sl->title);
        snprintf(cloud, sizeof cloud, "%s", sl->cloud);
        sl->want = 0; sl->busy = 1;
        pthread_mutex_unlock(&g_mu);
        int ok = send_save_user(save, title, cloud, u == SS_USERS ? SS_DEVICE : u);
        pthread_mutex_lock(&g_mu);
        sl->busy = 0; sl->sent = upto; sl->failed = !ok;
        pthread_cond_broadcast(&g_cv);
    }
    return NULL;
}

// DM_END_STOP: a send under way finishes (a thread inside the platform's coordinated write cannot be suspended) and the sender starts none after; the wait is bounded
static void sync_end(void) {
    pthread_mutex_lock(&g_mu);
    g_ended = 1;
    struct timespec ts; deadline(1500, &ts);
    for (;;) {
        int busy = 0;
        for (int i = 0; i < SS_PARTS; i++) busy |= g_slots[i].busy;
        if (!busy || pthread_cond_timedwait(&g_cv, &g_mu, &ts) == ETIMEDOUT) break;
    }
    pthread_mutex_unlock(&g_mu);
}

// The first save mount of `user`: an interrupted pull put right first, whatever the sync setting (a player may have turned sync off since), before the staging folder is cleared
// and before a sender can pack what is in place; then, with sync on, the cloud's save and this one compared. 0: this device's save may be mounted; -1: it may not
// (an interrupted or failed pull could not be put back: what this device's save is made of stays where the journal says, and the next start tries again)
// The save as the game starts from it: its start copy, and <save>.pending while the session has not shown its first frame
static void session_start(sync_slot_t *sl, const char *save, int nfolders, const ss_meta *known) {
    char started[SS_HASH + 1];
    keep_start_copy_n(save, nfolders, known, started);
    pthread_mutex_lock(&g_mu);
    if (!confirmed_locked() && strcmp(started, "?")) {
        if (write_pending(save, started)) SRED("cannot write %s.pending (errno=%d): a failure before the first frame will not put this save back", save, errno);
        else pending_path(save, sl->pending, sizeof sl->pending);
    }
    pthread_mutex_unlock(&g_mu);
}

static int mount_once_user(const char *save, const char *title, int user, int allow_choice) {
    char cloud[PATH_MAX], tmp[PATH_MAX], theirs[PATH_MAX], base[SS_HASH + 1], kept[PATH_MAX], t[32], t2[32], chosen[SS_HASH + 1];
    ss_meta mine, other; memset(&other, 0, sizeof other); kept[0] = 0;
    int nfolders = part_folders(user);
    sync_slot_t *sl = &g_slots[part_index(user)];
    pull_journal j; int jr = journal_read(save, &j);
    if (jr < 0) { SRED("%s.pull, the journal of a pull of the cloud's save, cannot be read (errno=%d): the save is not mounted; this device's save is in place or in %s-backups", save, errno, save); return -1; }
    if (jr) {
        SLOG("a pull of the cloud's save did not finish: putting this device's save back");
        if (recover_n(save, nfolders, &j)) { SRED("this device's save could not be put back (errno=%d): it is not mounted; what is not in %s is kept in %s, and the next start tries again", errno, save, *j.kept ? j.kept : "its backups"); return -1; }
        SLOG("this device's save is back as it was before that pull");
    }
    clean_backup_staging(save);
    if (undo_pending(save, title, nfolders)) return -1;
    if ((one_user() && !allow_choice) || !cloud_file_user(title, user, cloud, sizeof cloud)) { session_start(sl, save, nfolders, NULL); return 0; }
    choice_kind choice = read_choice(user, chosen);
    // The choice is for the session's player (and the device save): a user the game mounts besides has none, and with a front end that asks, a save of theirs
    // that changed on both sides is replaced on neither (the player who chooses is not there)
    if (!allow_choice && choice != CH_OFFLINE) { choice = choice == CH_NONE ? CH_NONE : CH_ASK; chosen[0] = 0; }
    if (choice == CH_OFFLINE) {
        SLOG("the player chose to play with this device's save without the cloud's; it is not sent until it has been compared with the cloud's");
        session_start(sl, save, nfolders, NULL);
        atomic_store(&sl->offline, 1);
        return 0;
    }
    SLOG("on: %s", cloud);
    snprintf(tmp, sizeof tmp, "%s.sync-tmp", save); snprintf(theirs, sizeof theirs, "%s/in.dmsync", tmp);
    if (rm_tree(tmp) || mkdirs(tmp)) { SRED("cannot make %s (errno=%d): off", tmp, errno); session_start(sl, save, nfolders, NULL); return 0; }   // rm_tree: what an earlier session left
    if (ss_scan_n(save, nfolders, &mine)) { SRED("this device's save %s cannot be read (errno=%d): off", save, errno); return 0; }
    read_base(save, cloud, base);
    int got = fetch_timed(cloud, theirs, FETCH_MS, NULL), both = 0, failed = 0, damaged = 0, pulled = 0, want = 0, pr;
    int rr = got > 0 ? ss_read(theirs, NULL, &other) : SS_READ_OK;
    if (got > 0 && rr == SS_READ_UNAVAILABLE) { SRED("the cloud's save %s cannot be verified (errno=%d): not used", cloud, errno); got = -1; }
    else if (got > 0 && rr == SS_READ_MALFORMED) { SRED("the cloud's save %s is damaged: playing on with this device's, which replaces it (the damaged file is kept)", cloud); got = 0; damaged = 1; }
    else if (got > 0 && strcasecmp(other.title, title)) { SRED("the cloud's save %s is %s's, not %s's: not used", cloud, other.title, title); got = -1; }
    if (got < 0) { SLOG("playing on with this device's save; it is not sent until it has been compared with the cloud's"); failed = 1; }
    ss_way way = got < 0 ? SS_KEEP : ss_decide(mine.hash, damaged ? "" : base, got ? other.hash : "", mine.saved, other.saved, choice != CH_NONE, &both);
    // The player's choice, for the save it was made on (the cloud's may have changed between the check and this mount)
    const char *now = got > 0 && other.files ? other.hash : "none";
    if ((choice == CH_CLOUD || choice == CH_LOCAL) && got >= 0 && way != SS_KEEP) {
        if (strcmp(choice == CH_CLOUD ? chosen : (*chosen ? chosen : "none"), now))   // the way stays ss_decide's: a save that changed on both sides is replaced on neither
            SRED("the cloud's save changed after the player chose (now %s): the choice is not used", now);
        else way = choice == CH_CLOUD ? SS_PULL : SS_PUSH;
    }
    switch (way) {
    case SS_PULL:
        when(other.saved, t, sizeof t);
        if ((pr = pull_n(save, nfolders, theirs, &other, kept, sizeof kept))) {
            if (pr == -2) { SRED("bringing the cloud's save in failed (errno=%d), and this device's could not all be put back: it is not mounted; what is not in %s is kept in %s, and the next start tries again", errno, save, kept); rm_tree(tmp); return -1; }
            SRED("bringing the cloud's save in failed (errno=%d): playing on with this device's", errno);
            failed = 1; break;
        }
        write_base(save, cloud, other.hash);
        pulled = 1;
        SLOG("brought in the cloud's save (from %s, saved %s%s)%s%s", other.device, t, choice == CH_CLOUD ? ", the player's choice" : both ? ", the newer of two that both changed" : "", *kept ? "; this device's is kept in " : "", kept);
        break;
    case SS_PUSH:
        // Over a cloud save that changed since the last sync (the newer of two that both changed, or the player's choice): the start chose against it, so it is kept
        // first and counts as the one last synced; the sender replaces only that one (send_save), not a save another device sends meanwhile
        if (got > 0 && other.files && strcmp(other.hash, base)) {
            if (backup_cloud_restore(save, theirs, &other, kept, sizeof kept)) { SRED("cannot keep the cloud's save before replacing it (errno=%d): not sent", errno); failed = 1; break; }
            write_base(save, cloud, other.hash);
        } else if (damaged && *base) {
            // The cloud's file is damaged: forget the old base so the sender replaces it even if this device's save has not changed since the last sync; a valid cloud save that appears meanwhile is not replaced
            write_base(save, cloud, "");
        } else if ((!got || !other.files) && !damaged && *base) {
            // The cloud showed no save where this device had synced one (ss_decide): the start chose to send anyway (the player, or no front end asks), so the
            // sync before is forgotten and the sender may send over none; a cloud save that turns up meanwhile is then one it did not compare, and is not replaced
            if (choice != CH_LOCAL) SRED("the cloud has no save for this game, though this device synced one there; with no front end to ask, this device's is sent");
            write_base(save, cloud, "");
        }
        when(mine.saved, t, sizeof t); when(other.saved, t2, sizeof t2);
        SLOG("this device's save (saved %s) %s: it goes to the cloud", t,
             damaged ? "replaces the cloud's damaged save"
             : (!got || !other.files) && *base ? (choice == CH_LOCAL ? "is the player's choice over a cloud with no save" : "replaces a cloud save that is gone")
             : !got || !other.files ? "is not in the cloud yet" : choice == CH_LOCAL ? "is the player's choice" : both ? "is the newer of two that both changed" : "changed since the last sync");
        if (*kept) SLOG("the cloud's save it replaces (from %s, saved %s) is kept in %s", other.device, t2, kept);
        want = 1;
        break;
    case SS_ASK:
        when(other.saved, t, sizeof t); when(mine.saved, t2, sizeof t2);
        if (!got || !other.files) { SLOG("the cloud has no save for this game, though this device synced one there (removed, or not listed yet): playing on with this device's (saved %s), not sent until the player chooses at the next start", t2); failed = 1; break; }
        SLOG("both changed: the cloud's save (from %s, saved %s) and this device's (saved %s); playing on with this device's, and neither replaces the other until the player chooses at the next start", other.device, t, t2);
        failed = 1;
        break;
    case SS_KEEP:
        if (got > 0 && mine.files) { write_base(save, cloud, mine.hash); SLOG("in step with the cloud"); }
        else if (!got) SLOG("no save here or in the cloud yet");
        break;
    }
    rm_tree(tmp);
    // Keep the start copy before starting the sender thread, reusing the hash sync already computed (mine, or other after a completed pull)
    session_start(sl, save, nfolders, pulled ? &other : &mine);
    pthread_mutex_lock(&g_mu);
    snprintf(sl->save, sizeof sl->save, "%s", save); upper_title(title, sl->title, sizeof sl->title); snprintf(sl->cloud, sizeof sl->cloud, "%s", cloud);
    sl->want = want;
    sl->failed = failed;
    if (!g_sender_started) {
        pthread_t th;
        if (pthread_create(&th, NULL, sender, NULL)) { pthread_mutex_unlock(&g_mu); SRED("cannot start the sender: saves are not sent this session"); return 0; }
        pthread_detach(th);
        g_sender_started = 1;
        dm_end_on(DM_END_STOP, "the save sender", sync_end);
    }
    atomic_store(&sl->on, 1);
    if (want) pthread_cond_broadcast(&g_cv);
    pthread_mutex_unlock(&g_mu);
    return 0;
}
static int mount_once(const char *save, const char *title) { return mount_once_user(save, title, 0, 1); }

// ---------- what a front end asks the player with ----------
// The two saves and the one last synced, as the mount will see them (dm/host/save_sync.h). The cloud's file is found as the mount finds it (cloud_path_user) and fetched
// through the same front-end call, so on the iPhone the report is what downloads a file iCloud has only listed. It goes to a file of its own under <save>.sync-tmp:
// a report the front end stopped waiting for may still be fetching when the next one starts, or when the game's mount clears the folder.
int save_sync_report_user(const char *save, const char *title, const char *folder, int user, int wait_ms, char *out, size_t n) {
    char dd[PATH_MAX], cloud[PATH_MAX], tmp[PATH_MAX], theirs[PATH_MAX], base[SS_HASH + 1], dev[64];
    static _Atomic int seq;
    ss_meta mine, other; int got = -1, both = 0, same = 1, damaged = 0, on;
    memset(&other, 0, sizeof other); base[0] = 0;
    if (!save || !*save || !title || !*title || !out || !n || !part_ok(user)) return -1;
    int nfolders = part_folders(user);
    snprintf(dd, sizeof dd, "%s", save); size_t L = strlen(dd); while (L > 1 && dd[L - 1] == '/') dd[--L] = 0;
    if (ss_scan_n(dd, nfolders, &mine)) return -1;
    if ((on = cloud_path_user(folder ? folder : getenv("DM_SAVE_SYNC"), title, user, cloud, sizeof cloud))) {
        read_base(dd, cloud, base);
        snprintf(tmp, sizeof tmp, "%s.sync-tmp", dd);
        snprintf(theirs, sizeof theirs, "%s/report-%d-%d.dmsync", tmp, (int)getpid(), atomic_fetch_add(&seq, 1));
        if (!mkdirs(tmp)) {
            got = fetch_timed(cloud, theirs, wait_ms > 0 ? wait_ms : FETCH_MS, NULL);
            if (got > 0) {
                int rr = ss_read(theirs, NULL, &other);
                if (rr == SS_READ_UNAVAILABLE) { SRED("the cloud's save %s cannot be verified (errno=%d)", cloud, errno); got = -1; }
                else if (rr == SS_READ_MALFORMED) { SRED("the cloud's save %s is damaged", cloud); got = 0; damaged = 1; }   // the mount replaces it
            }
            unlink(theirs); rmdir(tmp);
        }
        if (got > 0 && strcasecmp(other.title, title)) same = 0;
    }
    pull_journal j; int pending = journal_read(dd, &j) != 0;   // a pull that did not finish: what is in place may be half the cloud's, so no comparison is offered;
    if (got >= 0 && same && !pending) ss_decide(mine.hash, damaged ? "" : base, got > 0 ? other.hash : "", mine.saved, other.saved, 1, &both);   // the mount puts this device's save back, then compares
    snprintf(dev, sizeof dev, "%s", other.device); for (char *s = dev; *s; s++) if (*s == ' ' || *s == '=') *s = '_';
    int w = snprintf(out, n, "sync=%d cloud=%d local=%s saved=%lld files=%d size=%lld chash=%s csaved=%lld cfiles=%d csize=%lld cdevice=%s sametitle=%d conflict=%d pull=%d cfile=%s",
                     on, on ? got : 0, *mine.hash ? mine.hash : "-", (long long)mine.saved, mine.files, (long long)mine.bytes,
                     got > 0 && *other.hash ? other.hash : "-", (long long)other.saved, other.files, (long long)other.bytes, *dev ? dev : "-", same, both, pending, on ? file_name(cloud) : "-");
    return w < 0 || w >= (int)n ? -1 : 0;
}

int save_sync_report(const char *save, const char *title, const char *folder, int wait_ms, char *out, size_t n) {
    return save_sync_report_user(save, title, folder, 0, wait_ms, out, n);
}

int save_sync_mount_user(const char *save, const char *title, int user, int allow_choice) {   // the first mount of this part does it; a second one (e.g. device save for user 0) waits for it and gets its answer
    if (!part_ok(user)) { errno = EINVAL; return SS_LOCK_ERR; }
    sync_slot_t *sl = &g_slots[part_index(user)];
    pthread_mutex_lock(&sl->mount_mu);
    if (!sl->mounted) {
        int lr = save_store_acquire(save);
        if (lr != SS_LOCK_OK) {
            int e = errno;
            pthread_mutex_unlock(&sl->mount_mu);
            if (lr == SS_LOCK_BUSY) SRED("save %s is in use by another process: not mounted", save);
            else SRED("cannot lock save %s (errno=%d): not mounted", save, e);
            errno = e;
            return lr;
        }
        sl->mounted = 1;
        sl->unsafe = mount_once_user(save, title, user, allow_choice) != 0;
    }
    int r = sl->unsafe ? -1 : 0;
    pthread_mutex_unlock(&sl->mount_mu);
    return r;
}

int save_sync_mount(const char *save, const char *title) { return save_sync_mount_user(save, title, 0, 1); }

void save_sync_committed_user(int user) {
    if (!part_ok(user)) return;
    sync_slot_t *sl = &g_slots[part_index(user)];
    if (!atomic_load(&sl->on)) return;
    pthread_mutex_lock(&g_mu); sl->commits++; pthread_cond_broadcast(&g_cv); pthread_mutex_unlock(&g_mu);
}

void save_sync_committed(void) { save_sync_committed_user(0); }

static int any_slot_pending_locked(void) {
    for (int i = 0; i < SS_PARTS; i++) {
        if (!atomic_load(&g_slots[i].on)) continue;
        if (g_slots[i].want || g_slots[i].busy || g_slots[i].commits != g_slots[i].sent) return 1;
    }
    return 0;
}

int save_sync_flush(int timeout_ms) {
    pthread_mutex_lock(&g_mu); int confirmed = confirmed_locked(); pthread_mutex_unlock(&g_mu);
    if (!confirmed) return 0;
    int any_on = 0, any_offline = 0;
    for (int i = 0; i < SS_PARTS; i++) {
        if (atomic_load(&g_slots[i].on)) any_on = 1;
        if (atomic_load(&g_slots[i].offline)) any_offline = 1;
    }
    if (!any_on) return any_offline ? 0 : 1;
    struct timespec ts; deadline(timeout_ms, &ts);
    pthread_mutex_lock(&g_mu);
    int wake = 0;
    for (int i = 0; i < SS_PARTS; i++) {
        if (!atomic_load(&g_slots[i].on)) continue;
        if (g_slots[i].commits != g_slots[i].sent || g_slots[i].failed || g_slots[i].busy) {
            g_slots[i].want = 1; wake = 1;
        }
    }
    if (wake) pthread_cond_broadcast(&g_cv);
    while (any_slot_pending_locked() && pthread_cond_timedwait(&g_cv, &g_mu, &ts) != ETIMEDOUT) {}
    int ok = !any_offline;
    for (int i = 0; i < SS_PARTS && ok; i++) {
        if (!atomic_load(&g_slots[i].on)) continue;
        if (g_slots[i].want || g_slots[i].busy || g_slots[i].commits != g_slots[i].sent || g_slots[i].failed) ok = 0;
    }
    pthread_mutex_unlock(&g_mu);
    return ok;
}

void save_sync_confirm(void) {
    pthread_mutex_lock(&g_mu);
    if (!g_confirmed) {
        g_confirmed = 1;
        for (int i = 0; i < SS_PARTS; i++) {
            if (!g_slots[i].pending[0]) continue;
            if (unlink(g_slots[i].pending) && errno != ENOENT) SRED("cannot remove %s (errno=%d): the next start takes the session for one that did not reach its first frame", g_slots[i].pending, errno);
            g_slots[i].pending[0] = 0;
        }
        pthread_cond_broadcast(&g_cv);
    }
    pthread_mutex_unlock(&g_mu);
}

// What this device has committed and not sent goes to the cloud now. `folder` names the cloud folder as DM_SAVE_SYNC would (NULL: DM_SAVE_SYNC itself). Nothing is sent while another
// process owns the store, a pull did not finish, or a session ended before its first frame (the next start puts its save back); the send itself replaces only what send_save_user may
static int send_committed(const char *save, const char *title, const char *folder, int user) {
    char cloud[PATH_MAX], dd[PATH_MAX], chosen[SS_HASH + 1];
    if (!save || !*save || !part_ok(user)) return 1;
    snprintf(dd, sizeof dd, "%s", save); size_t L = strlen(dd); while (L > 1 && dd[L - 1] == '/') dd[--L] = 0;
    uint64_t tok = 0;
    int lr = save_store_acquire_temp(dd, &tok);
    if (lr != SS_LOCK_OK) {
        if (lr == SS_LOCK_BUSY) SLOG("save %s is in use by another process: deferring the send", dd);
        else SRED("cannot lock save %s before sending (errno=%d): deferring", dd, errno);
        return 0;
    }
    int ok = 0;
    pull_journal j;
    if (journal_read(dd, &j)) { SRED("a pull of the cloud's save did not finish: nothing is sent until the next start puts this device's save back"); goto out; }   // what is in place may be half the cloud's
    char started[SS_HASH + 1];
    if (read_pending(dd, started)) { SLOG("the session ended before its first frame: its save is not sent, and the next start puts back the one it started from"); goto out; }
    if (!cloud_path_user(folder ? folder : getenv("DM_SAVE_SYNC"), title, user, cloud, sizeof cloud)) { ok = 1; goto out; }
    if (read_choice(user, chosen) == CH_OFFLINE) { SLOG("the player chose to play without the cloud's save: not sent"); goto out; }
    ok = send_save_user(dd, title, cloud, user);
out:
    save_store_release(tok);
    return ok;
}

int save_sync_after_exit_user(const char *save, const char *title, int user) { return send_committed(save, title, NULL, user); }   // save: committed save dir for `user`, trailing slashes stripped (the same <save>.sync and <save>-backups)

int save_sync_send_user(const char *save, const char *title, const char *folder, int user) { return send_committed(save, title, folder, user); }

int save_sync_after_exit(const char *save, const char *title) { return save_sync_after_exit_user(save, title, 0); }

// ---------- the platform's parts: POSIX primitives shared by the weak defaults and save_sync_apple.m's NSFileCoordinator accessors ----------
static int placeholder_path(const char *cloud, char *out, size_t n) {
    const char *slash = strrchr(cloud, '/');
    if (slash) return snprintf(out, n, "%.*s/.%s.icloud", (int)(slash - cloud), cloud, slash + 1) < (int)n;
    return snprintf(out, n, ".%s.icloud", cloud) < (int)n;
}

int ss_fetch_copy(const char *cloud, const char *local, ss_cloud_id *id) {
    if (id) memset(id, 0, sizeof *id);
    int in = open(cloud, O_RDONLY);
    if (in < 0) {
        if (errno == ENOENT) {
            char ph[PATH_MAX + 32]; struct stat phst;
            if (placeholder_path(cloud, ph, sizeof ph) && !lstat(ph, &phst)) { errno = EAGAIN; return -1; }
            return 0;
        }
        return -1;
    }
    struct stat st, st2;
    if (id && (fstat(in, &st) || !S_ISREG(st.st_mode))) { int e = errno; close(in); errno = e ? e : EINVAL; return -1; }
    int out = open(local, O_WRONLY | O_CREAT | O_TRUNC, 0644);
    if (out < 0) { int e = errno; close(in); errno = e; return -1; }
    int r = copy_fd(in, out), err = r ? errno : 0;
    if (!r && id && (fstat(in, &st2) || st2.st_size != st.st_size || st2.st_mtimespec.tv_sec != st.st_mtimespec.tv_sec || st2.st_mtimespec.tv_nsec != st.st_mtimespec.tv_nsec)) {
        r = -1; err = EAGAIN;
    }
    close(in);
    if (close(out) && !r) { r = -1; err = errno; }
    if (r) { unlink(local); errno = err; return -1; }
    if (id) {
        id->present = 1;
        id->dev = (uint64_t)st.st_dev; id->ino = (uint64_t)st.st_ino;
        id->size = (int64_t)st.st_size;
        id->mtime_sec = (int64_t)st.st_mtimespec.tv_sec; id->mtime_nsec = (int64_t)st.st_mtimespec.tv_nsec;
    }
    return 1;
}

// Written beside the cloud file under a .nosync name (iCloud Drive does not upload those), then conditionally renamed under the per-title directory lock so a competing save is never overwritten
int ss_store_conditional(const char *local, const char *cloud, const ss_cloud_id *expected) {
    static _Atomic unsigned seq;
    char dir[PATH_MAX], part[PATH_MAX + 32], ph[PATH_MAX + 32];
    if (!local || !cloud || !expected) { errno = EINVAL; return SS_STORE_ERR; }
    const char *slash = strrchr(cloud, '/');
    if (!slash) snprintf(dir, sizeof dir, ".");
    else if (slash == cloud) snprintf(dir, sizeof dir, "/");
    else if ((size_t)(slash - cloud) >= sizeof dir) { errno = ENAMETOOLONG; return SS_STORE_ERR; }
    else snprintf(dir, sizeof dir, "%.*s", (int)(slash - cloud), cloud);
    if (mkdirs(dir)) return SS_STORE_ERR;
    if (snprintf(part, sizeof part, "%s.%d-%u.nosync", cloud, (int)getpid(), atomic_fetch_add(&seq, 1)) >= (int)sizeof part) { errno = ENAMETOOLONG; return SS_STORE_ERR; }
    int in = open(local, O_RDONLY);
    if (in < 0) return SS_STORE_ERR;
    int out = open(part, O_WRONLY | O_CREAT | O_EXCL, 0644);
    if (out < 0) { int e = errno; close(in); errno = e; return SS_STORE_ERR; }
    int r = copy_fd(in, out), err = r ? errno : 0;
    if (!r && fsync(out)) { r = -1; err = errno; }
    close(in);
    if (close(out) && !r) { r = -1; err = errno; }
    if (r) { unlink(part); errno = err; return SS_STORE_ERR; }
    int dirfd = open(dir, O_RDONLY | O_DIRECTORY);
    if (dirfd < 0) { err = errno; unlink(part); errno = err; return SS_STORE_ERR; }
    while (flock(dirfd, LOCK_EX) < 0) {
        if (errno == EINTR) continue;
        err = errno; close(dirfd); unlink(part); errno = err; return SS_STORE_ERR;
    }
    int res = SS_STORE_ERR;
    struct stat cur;
    if (!expected->present) {
        if (placeholder_path(cloud, ph, sizeof ph) && !lstat(ph, &cur)) res = SS_STORE_STALE;
        else if (!renamex_np(part, cloud, RENAME_EXCL)) res = SS_STORE_OK;
        else if (errno == EEXIST) res = SS_STORE_STALE;
        else err = errno;
    } else {
        if (lstat(cloud, &cur)) {
            if (errno == ENOENT) res = SS_STORE_STALE;
            else err = errno;
        } else if (!S_ISREG(cur.st_mode) || (uint64_t)cur.st_dev != expected->dev || (uint64_t)cur.st_ino != expected->ino ||
                   (int64_t)cur.st_size != expected->size || (int64_t)cur.st_mtimespec.tv_sec != expected->mtime_sec ||
                   (int64_t)cur.st_mtimespec.tv_nsec != expected->mtime_nsec) {
            res = SS_STORE_STALE;
        } else if (!rename(part, cloud)) res = SS_STORE_OK;
        else err = errno;
    }
    close(dirfd);
    if (res != SS_STORE_OK) unlink(part);
    if (res == SS_STORE_ERR) errno = err;
    return res;
}

__attribute__((weak)) int front_save_sync_fetch(const char *cloud, const char *local, ss_cloud_id *id) { return ss_fetch_copy(cloud, local, id); }
__attribute__((weak)) int front_save_sync_store(const char *local, const char *cloud, const ss_cloud_id *expected) { return ss_store_conditional(local, cloud, expected); }
__attribute__((weak)) void front_save_backup_exclude(const char *dir) { (void)dir; }

void ss_discard_snapshot(const char *snap) {
    if (!snap || !*snap) return;
    int saved_errno = errno;
    for (int i = 0; i < 2; i++) {
        char to[PATH_MAX];
        if (!folder_path_checked(snap, i, to, sizeof to)) rm_tree(to);
        if (!size_file_path(snap, i, to, sizeof to)) unlink(to);
    }
    errno = saved_errno;
}

int ss_snapshot_committed_unlocked(const char *save, const char *snap) {
    if (!save || !*save || !snap || !*snap) { errno = EINVAL; return -1; }
    for (int i = 0; i < 2; i++) {
        char from[PATH_MAX], to[PATH_MAX];
        if (folder_path_checked(save, i, from, sizeof from) || folder_path_checked(snap, i, to, sizeof to)) return -1;
        int h = has_entries(from);
        if (h < 0) return -1;   // unreadable save folder: never treat as empty
        if (h && clonefile(from, to, 0)) return -1;
    }
    for (int i = 0; i < 2; i++) {
        char from[PATH_MAX], to[PATH_MAX];
        struct stat st;
        if (size_file_path(save, i, from, sizeof from) || size_file_path(snap, i, to, sizeof to)) return -1;
        if (lstat(from, &st)) {
            if (errno == ENOENT) continue;
            return -1;
        }
        if (S_ISREG(st.st_mode) && clonefile(from, to, 0)) return -1;
    }
    return 0;
}

__attribute__((weak)) int dm_fs_snapshot_committed(const char *save, const char *snap) {
    if (ss_snapshot_committed_unlocked(save, snap)) {
        ss_discard_snapshot(snap);
        return -1;
    }
    return 0;
}

// ---------- a copy of every commit (DM_SAVE_SNAPSHOTS) ----------
// DM_SAVE_SNAPSHOTS=<folder>: each commit's save is cloned into <folder>/<user>-<n>/ (save, save_device and their .size records, as a start copy is laid out) while the
// commit still holds the fs locks, so the copy is that commit's; a thread hashes it later and writes the DM_EVENTS snapshot line. The folder is the front end's: nothing
// in it is ever removed here
__attribute__((weak)) void dm_session_events_snapshot(int user, int n, const char *hash, const char *name) { (void)user; (void)n; (void)hash; (void)name; }
typedef struct snapshot_job { struct snapshot_job *next; int user, n; char name[32]; } snapshot_job;
static pthread_mutex_t g_snap_mu = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t g_snap_cv = PTHREAD_COND_INITIALIZER;
static snapshot_job *g_snap_head, **g_snap_tail = &g_snap_head;
static int g_snap_thread;

static void *snapshot_hasher(void *arg) {
    (void)arg;
    const char *dir = getenv("DM_SAVE_SNAPSHOTS");
    for (;;) {
        pthread_mutex_lock(&g_snap_mu);
        while (!g_snap_head) pthread_cond_wait(&g_snap_cv, &g_snap_mu);
        snapshot_job *j = g_snap_head;
        if (!(g_snap_head = j->next)) g_snap_tail = &g_snap_head;
        pthread_mutex_unlock(&g_snap_mu);
        char save[PATH_MAX]; ss_meta m;
        if (snprintf(save, sizeof save, "%s/%s/save", dir, j->name) >= (int)sizeof save || ss_scan_n(save, part_folders(j->user), &m))
            SRED("the copy of commit %d in %s/%s cannot be read (errno=%d): no snapshot line for it", j->n, dir, j->name, errno);
        else dm_session_events_snapshot(j->user, j->n, m.files ? m.hash : "", j->name);
        free(j);
    }
    return NULL;
}

void save_sync_snapshot_unlocked(const char *save, int user, int n) {
    const char *dir = getenv("DM_SAVE_SNAPSHOTS");
    if (!dir || !*dir) return;
    snapshot_job *j = calloc(1, sizeof *j);
    char at[PATH_MAX], snap[PATH_MAX];
    if (!j) { SRED("no memory for the copy of commit %d", n); return; }
    j->user = user; j->n = n; snprintf(j->name, sizeof j->name, "%d-%d", user + 1, n);
    if (snprintf(at, sizeof at, "%s/%s", dir, j->name) >= (int)sizeof at || snprintf(snap, sizeof snap, "%s/save", at) >= (int)sizeof snap) { free(j); errno = ENAMETOOLONG; }
    else if (rm_tree(at) || mkdirs(at) || ss_snapshot_committed_unlocked(save, snap)) { int e = errno; ss_discard_snapshot(snap); free(j); errno = e; }
    else {
        pthread_mutex_lock(&g_snap_mu);
        *g_snap_tail = j; g_snap_tail = &j->next;
        if (!g_snap_thread) {
            pthread_t t;
            if (!pthread_create(&t, NULL, snapshot_hasher, NULL)) { pthread_detach(t); g_snap_thread = 1; }
        }
        pthread_cond_signal(&g_snap_cv);
        pthread_mutex_unlock(&g_snap_mu);
        return;
    }
    SRED("cannot copy commit %d of %s into %s (errno=%d)", n, save, dir, errno);
}
