// nn::bcat: data delivered from the server (news, events). The host has no delivery service.
// Offline, Initialize is a no-op (the SDK aborts without the service), mounting the delivery cache fails, which games treat as "nothing delivered"
// (Super Mario Odyssey, main+0x6c9258), and a sync is refused as the SDK refuses it when nifm accepted no internet request (ResultInternetRequestNotAccepted, 2122-0008).
// In a room with a room server the console is online: a sync finishes at once and the delivery cache mounts. Pokémon Scarlet syncs before
// it goes online and showed 2122-0008 instead. The SDK's sync, progress, directory and file calls go through the bcat service session, which Initialize never opened,
// so they are taken over here; a progress, directory or file object's state is kept by its address, so its layout does not matter.
// The delivery cache is the player's own copy of a delivery, if any: DM_BCAT, else <DM_ROOT>/bcat, one folder per delivery directory holding its files
// (or a files/ folder, as delivery dumps lay it out). It mounts offline too when that folder exists, as a console's cache outlives the sync. Without it the cache is
// empty. Pokémon Scarlet keeps its Battle Stadium under the directory "stadium" (BcatLoad Stadium, main+0x1d76fc0) and does not open it without one.
#include "hle.h"
#include "online.h"
#include <dirent.h>
#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>

enum {
    RES_BCAT_NOT_FOUND = 122 | 2 << 9,
    RES_BCAT_NOT_MOUNTED = 122 | 5 << 9,
    RES_BCAT_NOT_OPENED = 122 | 7 << 9,
    RES_BCAT_REQUEST_NOT_ACCEPTED = 122 | 8 << 9,
    BCAT_PROGRESS_DONE = 9,
    BCAT_SYNCED = 64,
    BCAT_NAME = 32,
    BCAT_OPEN = 32,
};

typedef struct { char name[BCAT_NAME]; int64_t size; uint8_t digest[16]; } BcatEntry;
typedef struct { const void *self; char path[PATH_MAX]; } BcatOpen;
static BcatOpen g_bcat_dirs[BCAT_OPEN], g_bcat_files[BCAT_OPEN];

static pthread_mutex_t g_bcat_lock = PTHREAD_MUTEX_INITIALIZER;
static int g_bcat_mounted;
static const void *g_bcat_synced[BCAT_SYNCED];
static unsigned g_bcat_next;

static int bcat_synced(const void *progress) {
    int found = 0;
    pthread_mutex_lock(&g_bcat_lock);
    for (int i = 0; i < BCAT_SYNCED && !found; i++) found = progress && g_bcat_synced[i] == progress;
    pthread_mutex_unlock(&g_bcat_lock);
    return found;
}

static Result bcat_sync(const void *progress) {
    if (!dm_online_enabled()) return RES_BCAT_REQUEST_NOT_ACCEPTED;
    if (!progress) return RES_OK;
    if (bcat_synced(progress)) return RES_OK;
    pthread_mutex_lock(&g_bcat_lock);
    g_bcat_synced[g_bcat_next++ % BCAT_SYNCED] = progress;
    pthread_mutex_unlock(&g_bcat_lock);
    return RES_OK;
}

static int bcat_mounted(void) {
    pthread_mutex_lock(&g_bcat_lock);
    int mounted = g_bcat_mounted;
    pthread_mutex_unlock(&g_bcat_lock);
    return mounted;
}

static int bcat_is_dir(const char *path) { struct stat st; return stat(path, &st) == 0 && S_ISDIR(st.st_mode); }

static int bcat_root(char *out, size_t cap) {
    const char *e = getenv("DM_BCAT");
    if (e && *e) { if ((size_t)snprintf(out, cap, "%s", e) >= cap) return 0; }
    else if ((e = getenv("DM_ROOT")) && *e) { if ((size_t)snprintf(out, cap, "%s/bcat", e) >= cap) return 0; }
    else return 0;
    return bcat_is_dir(out);
}

static int bcat_name_ok(const char *name, size_t len) {
    if (len == 0 || len >= BCAT_NAME || name[0] == '.') return 0;
    for (size_t i = 0; i < len; i++) if (name[i] == '/' || name[i] == '\\' || name[i] < 0x20) return 0;
    return 1;
}

static int bcat_dir_path(const char *name, size_t len, char *out, size_t cap) {
    char root[PATH_MAX];
    if (!bcat_name_ok(name, len) || !bcat_root(root, sizeof root)) return 0;
    if ((size_t)snprintf(out, cap, "%s/%.*s/files", root, (int)len, name) < cap && bcat_is_dir(out)) return 1;
    return (size_t)snprintf(out, cap, "%s/%.*s", root, (int)len, name) < cap && bcat_is_dir(out);
}

static int bcat_open_set(BcatOpen *table, const void *self, const char *path) {
    int slot = -1;
    pthread_mutex_lock(&g_bcat_lock);
    for (int i = 0; i < BCAT_OPEN; i++) {
        if (table[i].self == self) { slot = i; break; }
        if (slot < 0 && !table[i].self) slot = i;
    }
    if (slot >= 0) { table[slot].self = self; snprintf(table[slot].path, sizeof table[slot].path, "%s", path); }
    pthread_mutex_unlock(&g_bcat_lock);
    return slot >= 0;
}

static int bcat_open_get(BcatOpen *table, const void *self, char *out, size_t cap) {
    int found = 0;
    pthread_mutex_lock(&g_bcat_lock);
    for (int i = 0; i < BCAT_OPEN && !found; i++)
        if (self && table[i].self == self) { snprintf(out, cap, "%s", table[i].path); found = 1; }
    pthread_mutex_unlock(&g_bcat_lock);
    return found;
}

static void bcat_open_drop(BcatOpen *table, const void *self) {
    pthread_mutex_lock(&g_bcat_lock);
    for (int i = 0; i < BCAT_OPEN; i++) if (self && table[i].self == self) table[i].self = NULL;
    pthread_mutex_unlock(&g_bcat_lock);
}

static int bcat_cmp(const void *a, const void *b) { return strcmp(((const BcatEntry *)a)->name, ((const BcatEntry *)b)->name); }

static Result bcat_dir_open(void *self, const char *name, size_t len) {
    char path[PATH_MAX];
    if (!bcat_mounted()) return RES_BCAT_NOT_MOUNTED;
    if (!bcat_dir_path(name, len, path, sizeof path)) {
        LOG("bcat: delivery directory %.*s not delivered (no DM_BCAT or <DM_ROOT>/bcat/%.*s)", (int)(len < BCAT_NAME ? len : BCAT_NAME), name, (int)(len < BCAT_NAME ? len : BCAT_NAME), name);
        return RES_BCAT_NOT_FOUND;
    }
    LOG("bcat: delivery directory %.*s from %s", (int)len, name, path);
    return bcat_open_set(g_bcat_dirs, self, path) ? RES_OK : RES_FAIL;
}

HLE_FORCE("_ZN2nn4bcat10InitializeEv", "data delivery init (connects to the bcat service); the host has none, no-op", void, h_bcat_Init, void) {}
HLE_FORCE("_ZN2nn4bcat25MountDeliveryCacheStorageEv", "mount delivery cache: the player's copy if any, else empty in a room; fails offline without a copy", Result, h_bcat_Mount, void) {
    char root[PATH_MAX];
    if (!dm_online_enabled() && !bcat_root(root, sizeof root)) return RES_FAIL;
    pthread_mutex_lock(&g_bcat_lock);
    g_bcat_mounted = 1;
    pthread_mutex_unlock(&g_bcat_lock);
    return RES_OK;
}
HLE_FORCE("_ZN2nn4bcat27UnmountDeliveryCacheStorageEv", "unmount delivery cache", void, h_bcat_Unmount, void) {
    pthread_mutex_lock(&g_bcat_lock);
    g_bcat_mounted = 0;
    pthread_mutex_unlock(&g_bcat_lock);
}

HLE_FORCE("_ZN2nn4bcat24RequestSyncDeliveryCacheEPNS0_21DeliveryCacheProgressE", "delivery sync: done with nothing delivered in a room, refused offline", Result,
          h_bcat_Sync, void *progress) { return bcat_sync(progress); }
HLE_FORCE("_ZN2nn4bcat24RequestSyncDeliveryCacheEPNS0_21DeliveryCacheProgressEPKc", "delivery sync of one directory: as the whole sync", Result,
          h_bcat_SyncDir, void *progress, const char *dir) { (void)dir; return bcat_sync(progress); }
HLE_FORCE("_ZN2nn4bcat24RequestSyncDeliveryCacheEPNS0_21DeliveryCacheProgressENS_13ApplicationIdEj", "delivery sync for an application: as the whole sync", Result,
          h_bcat_SyncApp, void *progress, uint64_t app, uint32_t version) { (void)app; (void)version; return bcat_sync(progress); }
HLE_FORCE("_ZN2nn4bcat24RequestSyncDeliveryCacheEPNS0_21DeliveryCacheProgressENS_13ApplicationIdEjPKc", "delivery sync of an application's directory: as the whole sync", Result,
          h_bcat_SyncAppDir, void *progress, uint64_t app, uint32_t version, const char *dir) { (void)app; (void)version; (void)dir; return bcat_sync(progress); }
HLE_FORCE("_ZN2nn4bcat21DeliveryCacheProgress6UpdateEv", "sync progress: nothing to fetch, the state is the host's", void, h_bcat_ProgressUpdate, void *self) { (void)self; }
HLE_FORCE("_ZNK2nn4bcat21DeliveryCacheProgress9GetStatusEv", "sync progress: done after a sync the host accepted, none before", int, h_bcat_ProgressStatus, const void *self) {
    return bcat_synced(self) ? BCAT_PROGRESS_DONE : 0;
}
HLE_FORCE("_ZNK2nn4bcat21DeliveryCacheProgress9GetResultEv", "sync progress result: success after an accepted sync, refused otherwise", Result, h_bcat_ProgressResult, const void *self) {
    return bcat_synced(self) ? RES_OK : RES_BCAT_REQUEST_NOT_ACCEPTED;
}

HLE_FORCE("_ZN2nn4bcat31EnumerateDeliveryCacheDirectoryEPiPNS0_13DirectoryNameEi", "delivery cache directories: the player's copy's folders", Result, h_bcat_Enumerate,
          int *count, void *names, int max) {
    char root[PATH_MAX], path[PATH_MAX];
    int n = 0;
    if (count) *count = 0;
    if (!bcat_mounted()) return RES_BCAT_NOT_MOUNTED;
    DIR *d = bcat_root(root, sizeof root) ? opendir(root) : NULL;
    for (struct dirent *e; d && n < max && (e = readdir(d));) {
        size_t len = strlen(e->d_name);
        if (!bcat_dir_path(e->d_name, len, path, sizeof path)) continue;
        if (names) { memset((char *)names + n * BCAT_NAME, 0, BCAT_NAME); memcpy((char *)names + n * BCAT_NAME, e->d_name, len); }
        n++;
    }
    if (d) closedir(d);
    if (count) *count = n;
    return RES_OK;
}
HLE_FORCE("_ZN2nn4bcat22DeliveryCacheDirectory4OpenEPKc", "delivery cache directory: from the player's copy", Result, h_bcat_DirOpen, void *self, const char *name) {
    return bcat_dir_open(self, name ? name : "", name ? strnlen(name, BCAT_NAME) : 0);
}
HLE_FORCE("_ZN2nn4bcat22DeliveryCacheDirectory4OpenERKNS0_13DirectoryNameE", "delivery cache directory: from the player's copy", Result, h_bcat_DirOpenName, void *self, const void *name) {
    return bcat_dir_open(self, name ? name : "", name ? strnlen(name, BCAT_NAME) : 0);
}
HLE_FORCE("_ZN2nn4bcat22DeliveryCacheDirectory4ReadEPiPNS0_27DeliveryCacheDirectoryEntryEi", "delivery cache directory: its files, by name", Result, h_bcat_DirRead,
          void *self, int *count, void *entries, int max) {
    char dir[PATH_MAX], path[PATH_MAX];
    BcatEntry list[256];
    int n = 0;
    if (count) *count = 0;
    if (!bcat_open_get(g_bcat_dirs, self, dir, sizeof dir)) return RES_BCAT_NOT_OPENED;
    DIR *d = opendir(dir);
    for (struct dirent *e; d && n < 256 && (e = readdir(d));) {
        size_t len = strlen(e->d_name);
        struct stat st;
        if (!bcat_name_ok(e->d_name, len) || (size_t)snprintf(path, sizeof path, "%s/%s", dir, e->d_name) >= sizeof path) continue;
        if (stat(path, &st) != 0 || !S_ISREG(st.st_mode)) continue;
        memset(&list[n], 0, sizeof list[n]);
        memcpy(list[n].name, e->d_name, len);
        list[n++].size = st.st_size;
    }
    if (d) closedir(d);
    qsort(list, n, sizeof list[0], bcat_cmp);
    if (n > max) n = max < 0 ? 0 : max;
    if (entries) memcpy(entries, list, n * sizeof list[0]);
    if (count) *count = n;
    return RES_OK;
}
HLE_FORCE("_ZN2nn4bcat22DeliveryCacheDirectory5CloseEv", "delivery cache directory: close", void, h_bcat_DirClose, void *self) { bcat_open_drop(g_bcat_dirs, self); }
HLE_FORCE("_ZN2nn4bcat22DeliveryCacheDirectoryD1Ev", "delivery cache directory: forget it", void, h_bcat_DirDtor, void *self) { bcat_open_drop(g_bcat_dirs, self); }
HLE_FORCE("_ZN2nn4bcat17DeliveryCacheFile4OpenEPKc", "delivery cache file <directory>/<file>: from the player's copy", Result, h_bcat_FileOpen, void *self, const char *path) {
    char dir[PATH_MAX], full[PATH_MAX];
    struct stat st;
    if (!bcat_mounted()) return RES_BCAT_NOT_MOUNTED;
    const char *slash = path ? strchr(path, '/') : NULL;
    if (!slash || !bcat_name_ok(slash + 1, strlen(slash + 1)) || !bcat_dir_path(path, (size_t)(slash - path), dir, sizeof dir)) return RES_BCAT_NOT_FOUND;
    if ((size_t)snprintf(full, sizeof full, "%s/%s", dir, slash + 1) >= sizeof full || stat(full, &st) != 0 || !S_ISREG(st.st_mode)) return RES_BCAT_NOT_FOUND;
    return bcat_open_set(g_bcat_files, self, full) ? RES_OK : RES_FAIL;
}
HLE_FORCE("_ZN2nn4bcat17DeliveryCacheFile4ReadEPmlPvm", "delivery cache file: read at an offset", Result, h_bcat_FileRead, void *self, uint64_t *got, int64_t offset, void *buffer, uint64_t size) {
    char path[PATH_MAX];
    if (got) *got = 0;
    if (!bcat_open_get(g_bcat_files, self, path, sizeof path)) return RES_BCAT_NOT_OPENED;
    FILE *f = fopen(path, "rb");
    if (!f) return RES_BCAT_NOT_FOUND;
    size_t n = offset >= 0 && fseeko(f, offset, SEEK_SET) == 0 && buffer ? fread(buffer, 1, size, f) : 0;
    fclose(f);
    if (got) *got = n;
    return RES_OK;
}
HLE_FORCE("_ZN2nn4bcat17DeliveryCacheFile7GetSizeEv", "delivery cache file: its size, 0 when not open", int64_t, h_bcat_FileSize, void *self) {
    char path[PATH_MAX];
    struct stat st;
    return bcat_open_get(g_bcat_files, self, path, sizeof path) && stat(path, &st) == 0 ? (int64_t)st.st_size : 0;
}
HLE_FORCE("_ZN2nn4bcat17DeliveryCacheFile5CloseEv", "delivery cache file: close", void, h_bcat_FileClose, void *self) { bcat_open_drop(g_bcat_files, self); }
HLE_FORCE("_ZN2nn4bcat17DeliveryCacheFileD1Ev", "delivery cache file: forget it", void, h_bcat_FileDtor, void *self) { bcat_open_drop(g_bcat_files, self); }

void dm_bcat_teardown(void) {
    pthread_mutex_lock(&g_bcat_lock);
    g_bcat_mounted = 0;
    for (int i = 0; i < BCAT_SYNCED; i++) g_bcat_synced[i] = NULL;
    g_bcat_next = 0;
    memset(g_bcat_dirs, 0, sizeof g_bcat_dirs);
    memset(g_bcat_files, 0, sizeof g_bcat_files);
    pthread_mutex_unlock(&g_bcat_lock);
}
