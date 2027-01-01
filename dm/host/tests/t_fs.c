// Save write and save transaction unit test (takes seconds): includes hle_fs.c directly and calls its static implementation; pwrite is replaced by a scriptable fake.
// All expected values are hand-written from the semantics, not computed by calling the implementation under test:
//   (1) pwrite returns 0 (can happen when the disk is full) -> WriteFile returns failure after one call (it used to loop forever here);
//   (2) pwrite writes in pieces (3 bytes first, then the rest) -> success and the file content is complete;
//   (3) transaction: the failure in (1) causes this transaction's Commit to be rejected and the working directory to return to the committed version; the next transaction writes in the working directory, the committed directory is still the old version before Commit and the new version after Commit;
//   (4) DM_TEST_FS_FAIL=write:N:errno makes only the Nth save write fail, with writes before and after proceeding normally; that transaction's Commit is rejected, the committed version is unchanged, and the front end receives one notification;
//      the next transaction commits normally, and the final save = the content of the next transaction;
//   (5) remounting discards uncommitted content;
//   (8) a save folder that cannot clone (ENOTSUP: HFS+, exFAT) mounts read-only and tells the front end; recursive deletes unlink symlinks and never empty their targets;
//   (9) a save whose names hold backslashes (a host from before backslash paths) moves to today's names at mount, a taken name kept as it is.
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <signal.h>
#include <sys/clonefile.h>                // declared before the define, so only hle_fs.c's calls go to the fake
static ssize_t fake_pwrite(int fd, const void *buf, size_t n, off_t off);
static int fake_clonefile(const char *src, const char *dst, uint32_t flags);
#define pwrite fake_pwrite
#define clonefile fake_clonefile
#include "../hle_fs.c"
#undef pwrite
#undef clonefile
ssize_t pwrite(int, const void *, size_t, off_t);
static int g_clone_enotsup, g_clone_err;      // g_clone_enotsup: clonefile fails as on HFS+ and exFAT (ENOTSUP); g_clone_err: injected clonefile errno
static int fake_clonefile(const char *src, const char *dst, uint32_t flags) {
    if (g_clone_enotsup) { errno = ENOTSUP; return -1; }
    if (g_clone_err) { errno = g_clone_err; return -1; }
    return clonefile(src, dst, flags);
}

struct dm_flags g_flag; uint64_t g_t0_ns; uint64_t now_ns(void) { return 0; }   // stubs for log timestamps and the read path (not used by the write path)
void dm_guest_write_prepare(void *a, size_t n) { (void)a; (void)n; }
extern int g_nfail, g_lasterr;                                        // front-end notification count (the strong implementation in t_fs_stub.c replaces the weak one in hle_fs.c)
static int g_mode, g_calls;                   // 0 write normally; 1 always return 0; 2 write only 3 bytes the first time
static ssize_t fake_pwrite(int fd, const void *buf, size_t n, off_t off) {
    g_calls++;
    if (g_mode == 1) { if (g_calls > 1000) { printf("  ✗ pwrite retried over 1000 times after returning 0 (endless loop)\n"); exit(1); } return 0; }
    if (g_mode == 2 && g_calls == 1 && n > 3) n = 3;
    return pwrite(fd, buf, n, off);
}
static int fails, checks;
#define CHECK(c, ...) do { checks++; if (!(c)) { fails++; printf("  ✗ "); } else printf("  ✓ "); printf(__VA_ARGS__); printf("\n"); } while (0)
static void put(const char *p, const char *s) { FILE *f = fopen(p, "w"); fputs(s, f); fclose(f); }
static int same(const char *p, const char *s) {
    char b[64] = {0}; FILE *f = fopen(p, "r"); if (!f) return 0; size_t k = fread(b, 1, sizeof b - 1, f); fclose(f);
    return k == strlen(s) && !memcmp(b, s, k);
}
static Result write_save(const char *path, const char *s) {           // open -> set size -> write -> close
    uint64_t h; Result r = h_fs_OpenFile(&h, path, MODE_WRITE); if (r) return r;
    h_fs_SetFileSize(h, (int64_t)strlen(s));
    r = h_fs_WriteFile(h, 0, s, strlen(s), NULL); h_fs_CloseFile(h); return r;
}
static int read_fs(const char *path, char *out, size_t n) { uint64_t h; size_t got = 0; if (h_fs_OpenFile(&h, path, MODE_READ)) return 0; Result r = h_fs_ReadFile(&got, h, 0, out, n - 1); h_fs_CloseFile(h); out[got] = 0; return !r; }

// A stand-in for the SDK's own mount table: one RAM disk, and what the host asks of it (Unmount of an SDK-owned mount, GitHub issue #1012)
extern void *(*t_guest_sym)(const char *);
static int g_sdk_cache_mounted, g_sdk_asked, g_sdk_unmounts, g_sdk_no_is_mounted;
static int sdk_is_mounted(const char *name) { g_sdk_asked++; return g_sdk_cache_mounted && !strcmp(name, "cache"); }
static void sdk_unmount(const char *name) { g_sdk_unmounts++; if (!g_sdk_cache_mounted || strcmp(name, "cache")) abort(); g_sdk_cache_mounted = 0; }   // as the SDK's: not mounted aborts
static void *sdk_sym(const char *name) {
    if (!strcmp(name, "_ZN2nn2fs9IsMountedEPKc")) return g_sdk_no_is_mounted ? NULL : (void *)sdk_is_mounted;
    if (!strcmp(name, "_ZN2nn2fs7UnmountEPKc")) return (void *)sdk_unmount;
    return NULL;
}
// A stand-in for an SDK-owned RAM disk with files, as Nintendo Switch Sports Resort's "vtapi": VoiceText/ holds vt/, and vt/vtpath.ini holds "ini". Each SDK file call is counted
#define VT_FILE ((uint64_t)0x7bbd001230)   // the SDK's handles: FileAccessor / DirectoryAccessor pointers
#define VT_DIR ((uint64_t)0x7bbd004560)
#define VT_INI "vtapi:/VoiceText/vt/vtpath.ini"
static int g_vt_calls, g_vt_closed, g_vt_dirs_closed, g_vt_mount_asks;
static int vt_is_mounted(const char *n) { g_vt_mount_asks++; return !strcmp(n, "vtapi"); }
static int vt_on(const char *p) { return !strncmp(p, "vtapi:", 6); }
static Result vt_entry_type(int32_t *out, const char *p) { g_vt_calls++; if (!strcmp(p, VT_INI)) { *out = ENT_FILE; return RES_OK; } if (!strcmp(p, "vtapi:/VoiceText")) { *out = ENT_DIR; return RES_OK; } return RES_PATH_NOT_FOUND; }
static Result vt_path(const char *p) { g_vt_calls++; return vt_on(p) ? RES_OK : RES_FAIL; }
static Result vt_create_file(const char *p, int64_t sz) { (void)sz; return vt_path(p); }
static Result vt_rename(const char *a, const char *b) { g_vt_calls++; return vt_on(a) && vt_on(b) ? RES_OK : RES_FAIL; }
static Result vt_open(uint64_t *out, const char *p, int mode) { (void)mode; g_vt_calls++; if (strcmp(p, VT_INI)) return RES_PATH_NOT_FOUND; *out = VT_FILE; return RES_OK; }
static Result vt_read(size_t *out, uint64_t h, int64_t off, void *buf, size_t sz) {
    g_vt_calls++; if (h != VT_FILE) abort();   // the SDK's ReadFile takes its handle as a FileAccessor*: anything else would crash on hardware
    size_t k = off >= 3 ? 0 : (size_t)(3 - off) < sz ? (size_t)(3 - off) : sz; memcpy(buf, &"ini"[off], k); *out = k; return RES_OK;
}
static Result vt_write(uint64_t h, int64_t off, const void *buf, size_t sz, const void *opt) { (void)off; (void)buf; (void)sz; (void)opt; g_vt_calls++; return h == VT_FILE ? RES_OK : RES_FAIL; }
static Result vt_size(int64_t *out, uint64_t h) { g_vt_calls++; *out = 3; return h == VT_FILE ? RES_OK : RES_FAIL; }
static Result vt_set_size(uint64_t h, int64_t sz) { (void)sz; g_vt_calls++; return h == VT_FILE ? RES_OK : RES_FAIL; }
static Result vt_flush(uint64_t h) { g_vt_calls++; return h == VT_FILE ? RES_OK : RES_FAIL; }
static void vt_close(uint64_t h) { g_vt_calls++; if (h == VT_FILE) g_vt_closed++; }
static int vt_open_mode(uint64_t h) { g_vt_calls++; return h == VT_FILE ? (MODE_READ | MODE_WRITE) : 0; }
static Result vt_open_dir(uint64_t *out, const char *p, int mode) { (void)mode; g_vt_calls++; if (strcmp(p, "vtapi:/VoiceText")) return RES_PATH_NOT_FOUND; *out = VT_DIR; return RES_OK; }
static Result vt_read_dir(int64_t *n, DirectoryEntry *e, uint64_t h, int64_t max) { g_vt_calls++; if (h != VT_DIR || max < 1) abort(); memset(e, 0, sizeof *e); strcpy(e->name, "vt"); e->type = ENT_DIR; *n = 1; return RES_OK; }
static Result vt_dir_count(int64_t *out, uint64_t h) { g_vt_calls++; if (h != VT_DIR) abort(); *out = 1; return RES_OK; }
static void vt_close_dir(uint64_t h) { g_vt_calls++; if (h == VT_DIR) g_vt_dirs_closed++; }
static void *vt_sym(const char *name) {
    static const struct { const char *name; void *fn; } t[] = {
        { "_ZN2nn2fs9IsMountedEPKc", (void *)vt_is_mounted },
        { "_ZN2nn2fs12GetEntryTypeEPNS0_18DirectoryEntryTypeEPKc", (void *)vt_entry_type },
        { "_ZN2nn2fs15CreateDirectoryEPKc", (void *)vt_path },
        { "_ZN2nn2fs10CreateFileEPKcl", (void *)vt_create_file },
        { "_ZN2nn2fs10DeleteFileEPKc", (void *)vt_path },
        { "_ZN2nn2fs26DeleteDirectoryRecursivelyEPKc", (void *)vt_path },
        { "_ZN2nn2fs25CleanDirectoryRecursivelyEPKc", (void *)vt_path },
        { "_ZN2nn2fs15DeleteDirectoryEPKc", (void *)vt_path },
        { "_ZN2nn2fs10RenameFileEPKcS2_", (void *)vt_rename },
        { "_ZN2nn2fs15RenameDirectoryEPKcS2_", (void *)vt_rename },
        { "_ZN2nn2fs8OpenFileEPNS0_10FileHandleEPKci", (void *)vt_open },
        { "_ZN2nn2fs8ReadFileEPmNS0_10FileHandleElPvm", (void *)vt_read },
        { "_ZN2nn2fs9WriteFileENS0_10FileHandleElPKvmRKNS0_11WriteOptionE", (void *)vt_write },
        { "_ZN2nn2fs11GetFileSizeEPlNS0_10FileHandleE", (void *)vt_size },
        { "_ZN2nn2fs11SetFileSizeENS0_10FileHandleEl", (void *)vt_set_size },
        { "_ZN2nn2fs9FlushFileENS0_10FileHandleE", (void *)vt_flush },
        { "_ZN2nn2fs9CloseFileENS0_10FileHandleE", (void *)vt_close },
        { "_ZN2nn2fs15GetFileOpenModeENS0_10FileHandleE", (void *)vt_open_mode },
        { "_ZN2nn2fs13OpenDirectoryEPNS0_15DirectoryHandleEPKci", (void *)vt_open_dir },
        { "_ZN2nn2fs13ReadDirectoryEPlPNS0_14DirectoryEntryENS0_15DirectoryHandleEl", (void *)vt_read_dir },
        { "_ZN2nn2fs22GetDirectoryEntryCountEPlNS0_15DirectoryHandleE", (void *)vt_dir_count },
        { "_ZN2nn2fs14CloseDirectoryENS0_15DirectoryHandleE", (void *)vt_close_dir },
    };
    for (size_t i = 0; i < sizeof t / sizeof *t; i++) if (!strcmp(name, t[i].name)) return t[i].fn;
    return NULL;
}

int main(void) {
    char root[1024], save[1100], work[1200], p[1200];
    const char *sp = getenv("TMPDIR"); snprintf(root, sizeof root, "%s/t_fs.XXXXXX", sp ? sp : "/private/tmp");
    if (!mkdtemp(root)) { perror("mkdtemp"); return 1; }
    {   // cache storage list: the <DM_TEMP>_cache<N> folders that exist when the list opens, in index order, a page at a time; a closed or foreign handle finds no list
        char temp[1100], c[1200]; snprintf(temp, sizeof temp, "%s/temp", root); setenv("DM_TEMP", temp, 1);
        uint64_t empty = 0; int count = -1; uint8_t rec[4 * 0x20];
        CHECK(h_fs_OpenCacheList(&empty) == RES_OK && h_fs_ReadCacheList(&count, rec, empty, 4) == RES_OK && count == 0, "cache list: none on a fresh run");
        h_fs_CloseCacheList(empty);
        for (int i = 0; i < 4; i++) { static const char *names[] = {"_cache8", "_cache2", "_cache300", "_cache65535"}; snprintf(c, sizeof c, "%s%s", temp, names[i]); mkdir(c, 0755); }
        snprintf(c, sizeof c, "%s_cache08", temp); mkdir(c, 0755);   // not a name cache_dir writes
        snprintf(c, sizeof c, "%s_cache65536", temp); mkdir(c, 0755);
        snprintf(c, sizeof c, "%s_cache9x", temp); mkdir(c, 0755);
        snprintf(c, sizeof c, "%s_cache5", temp); put(c, "a file");
        uint64_t l = 0; CHECK(h_fs_OpenCacheList(&l) == RES_OK && l, "cache list opens");
        snprintf(c, sizeof c, "%s_cache6", temp); mkdir(c, 0755);   // after the open: the next list's
        memset(rec, 0xff, sizeof rec);
        CHECK(h_fs_ReadCacheList(&count, rec, l, 3) == RES_OK && count == 3 && rec[0] == 2 && rec[0x20] == 8 && rec[0x40] == 0x2c && rec[0x41] == 1, "cache list: first page in index order");
        int zero = 1; for (int i = 4; i < 0x20; i++) zero &= !rec[i];
        CHECK(zero && !rec[1] && !rec[2] && !rec[3], "cache list: an entry is the index and zeroed reserved bytes");
        CHECK(h_fs_ReadCacheList(&count, rec, l, 3) == RES_OK && count == 1 && rec[0] == 0xff && rec[1] == 0xff, "cache list: second page, index 65535; nothing the open did not see");
        CHECK(h_fs_ReadCacheList(&count, rec, l, 3) == RES_OK && count == 0, "cache list: the end");
        uint64_t l2 = 0; CHECK(h_fs_OpenCacheList(&l2) == RES_OK && l2 != l && h_fs_ReadCacheList(&count, rec, l2, 4) == RES_OK && count == 4 && rec[0x40] == 8, "cache list: a new list sees the folder made since");
        h_fs_CloseCacheList(l); h_fs_CloseCacheList(l);
        CHECK(h_fs_ReadCacheList(&count, rec, l, 1) != RES_OK && count == 0, "cache list: a closed handle is no list");
        CHECK(h_fs_ReadCacheList(&count, rec, 0x7bbd001230ull, 1) != RES_OK, "cache list: a handle never opened is no list");
        h_fs_CloseCacheList(l2);
        uint64_t many[17]; int opened = 0; for (int i = 0; i < 17; i++) opened += h_fs_OpenCacheList(&many[i]) == RES_OK;
        CHECK(opened == 16, "cache list: 16 open at once, the 17th fails");
        for (int i = 0; i < 16; i++) h_fs_CloseCacheList(many[i]);
        CHECK(h_fs_OpenCacheList(&l) == RES_OK, "cache list: closed lists free their slots"); h_fs_CloseCacheList(l);
        unsetenv("DM_TEMP");
    }
    {   // fs::GetCacheStorageMax: the application's control data, DM_CONTROL_NACP else control.nacp beside the RomFS
        char ver[1100], rom[1200], control[1300]; snprintf(ver, sizeof ver, "%s/v65536", root); snprintf(rom, sizeof rom, "%s/RomFS", ver); mkdir(ver, 0755); mkdir(rom, 0755);
        snprintf(control, sizeof control, "%s/control.nacp", ver);
        unsetenv("DM_CONTROL_NACP"); setenv("DM_ROMFS", rom, 1);
        int index = -1; int64_t size = -1;
        CHECK(h_fs_CacheMax(&index, &size) != RES_OK && index == -1, "cache storage max: no control data is an error, not a guess");
        static uint8_t nacp[0x4000]; const uint64_t max = 1715470336; memcpy(nacp + 0x3180, &max, 8); nacp[0x3188] = 43;
        FILE *f = fopen(control, "wb"); fwrite(nacp, 1, sizeof nacp, f); fclose(f);
        CHECK(h_fs_CacheMax(&index, &size) == RES_OK && index == 43 && size == 1715470336, "cache storage max: control.nacp beside the RomFS folder");
        char slash[1300]; snprintf(slash, sizeof slash, "%s/", rom); setenv("DM_ROMFS", slash, 1); index = -1;
        CHECK(h_fs_CacheMax(&index, &size) == RES_OK && index == 43, "cache storage max: a RomFS path with a trailing slash");
        nacp[0x3188] = 7; nacp[0x3189] = 1; char other[1300]; snprintf(other, sizeof other, "%s/other.nacp", root);
        f = fopen(other, "wb"); fwrite(nacp, 1, sizeof nacp, f); fclose(f); setenv("DM_CONTROL_NACP", other, 1);
        CHECK(h_fs_CacheMax(&index, &size) == RES_OK && index == 0x107, "cache storage max: DM_CONTROL_NACP first, the index a u16");
        put(other, "short"); CHECK(h_fs_CacheMax(&index, &size) != RES_OK, "cache storage max: a short file is an error");
        unsetenv("DM_CONTROL_NACP");
        // fs::GetCacheStorageSize: the size the storage was created with; a folder without a record takes the control data's default (here none, then 50 MB / 1 MB); no storage is an error
        char temp[1100], c[1300]; snprintf(temp, sizeof temp, "%s/temp2", root); setenv("DM_TEMP", temp, 1);
        int64_t journal = -1; size = -1;
        CHECK(h_fs_CacheSize(&size, &journal, 3) == RES_TARGET_NOT_FOUND && size == -1, "cache storage size: no storage is ResultTargetNotFound");
        CHECK(h_fs_CreateCache(3, 54198272, 180224) == RES_OK && h_fs_CacheSize(&size, &journal, 3) == RES_OK && size == 54198272 && journal == 180224, "cache storage size: the size it was created with");
        CHECK(h_fs_CreateCache(3, 1 << 20, 1 << 20) == RES_OK && h_fs_CacheSize(&size, &journal, 3) == RES_OK && size == 54198272, "cache storage size: creating it again keeps its size");
        uint64_t l = 0; int count = -1; uint8_t rec[2 * 0x20];
        CHECK(h_fs_OpenCacheList(&l) == RES_OK && h_fs_ReadCacheList(&count, rec, l, 2) == RES_OK && count == 1 && rec[0] == 3, "cache storage size: the list skips the record beside the folder");
        h_fs_CloseCacheList(l);
        CHECK(h_fs_DeleteCache(3) == RES_OK && h_fs_CacheSize(&size, &journal, 3) == RES_TARGET_NOT_FOUND, "cache storage size: deleting removes the storage");
        snprintf(c, sizeof c, "%s_cache3.size", temp); CHECK(access(c, F_OK), "cache storage size: deleting removes the record");
        CHECK(h_fs_MountCache("cachet", 4) == RES_OK && h_fs_CacheSize(&size, &journal, 4) == RES_OK && size == 256 << 20 && journal == 256 << 20, "cache storage size: no record, no default: 256 MB");
        const int64_t def[2] = {50 << 20, 1 << 20}; memcpy(nacp + 0x3170, def, sizeof def);
        f = fopen(control, "wb"); fwrite(nacp, 1, sizeof nacp, f); fclose(f); setenv("DM_ROMFS", rom, 1);
        CHECK(h_fs_CacheSize(&size, &journal, 4) == RES_OK && size == 50 << 20 && journal == 1 << 20, "cache storage size: no record: the control data's default");
        {   // one mount name for the cache storages in turn, unmounted in between (Taiko no Tatsujin: Rhythm Festival mounts index 1, unmounts, mounts index 2, all as "MyIndexCache")
            char got[16], f1[1300], f2[1300]; int before = g_nmnt;
            snprintf(c, sizeof c, "%s_cache11", temp); mkdir(c, 0755); snprintf(f1, sizeof f1, "%s/song", c); put(f1, "one");
            snprintf(c, sizeof c, "%s_cache12", temp); mkdir(c, 0755); snprintf(f2, sizeof f2, "%s/song", c); put(f2, "two");
            CHECK(h_fs_MountCache("MyCache", 11) == RES_OK && read_fs("MyCache:/song", got, sizeof got) && !strcmp(got, "one"), "cache storage mount: the first index under a name");
            CHECK(h_fs_MountCache("MyCache", 12) == RES_PATH_EXISTS && read_fs("MyCache:/song", got, sizeof got) && !strcmp(got, "one"), "cache storage mount: another index under a name still in use is refused, as on Horizon");
            h_fs_Unmount("MyCache"); CHECK(!h_fs_IsMounted("MyCache"), "cache storage mount: Unmount releases the name");
            CHECK(h_fs_MountCache("MyCache", 12) == RES_OK && read_fs("MyCache:/song", got, sizeof got) && !strcmp(got, "two"), "cache storage mount: the next index under that name shows its own files (got %s)", got);
            h_fs_Unmount("MyCache");
            CHECK(h_fs_MountCache("MyCache", 11) == RES_OK && read_fs("MyCache:/song", got, sizeof got) && !strcmp(got, "one") && g_nmnt == before + 2,
                  "cache storage mount: the first index again takes its entry back (%d entries for two storages)", g_nmnt - before);
            CHECK(h_fs_MountCache("MyCache", 11) == RES_OK, "cache storage mount: the same index again under a name in use is harmless");
            h_fs_Unmount("MyCache"); h_fs_Unmount("MyCache");   // an unmount of a name not mounted is a no-op
            CHECK(h_fs_MountCache("MyCache", 12) == RES_OK && read_fs("MyCache:/song", got, sizeof got) && !strcmp(got, "two"), "cache storage mount: and the second");
            h_fs_Unmount("MyCache");
            snprintf(c, sizeof c, "%s_cache13", temp); mkdir(c, 0755);
            CHECK(mount("PermCache", c, 0) == RES_OK && h_fs_MountCache("PermCache", 13) == RES_OK, "cache storage mount: repeating a permanent mount of the same folder succeeds");
            h_fs_Unmount("PermCache");
            CHECK(h_fs_IsMounted("PermCache"), "cache storage mount: repeating a permanent mount does not make it releasable");
        }
        unsetenv("DM_TEMP"); unsetenv("DM_ROMFS");
    }
    {   // fs::GetSaveDataSize, GetDeviceSaveDataSize, GetSaveDataSizeMax, ExtendSaveData, ExtendDeviceSaveData
        char sroot[1100], sdir[1200], nacp_path[1200], rec[1300], tmp[1300];
        snprintf(sroot, sizeof sroot, "%s/savesize", root); mkdir(sroot, 0755);
        snprintf(sdir, sizeof sdir, "%s/save", sroot);
        snprintf(nacp_path, sizeof nacp_path, "%s/control.nacp", sroot);
        const uint64_t uid1[2] = {DM_UID0, DM_UID1}, uid2[2] = {DM_UID0 + 1, DM_UID1}, bad_uid[2] = {0x1234, 0x5678};
        int64_t size = -1, journal = -1;
        setenv("DM_SAVE", sdir, 1); setenv("DM_CONTROL_NACP", nacp_path, 1);
        // No control.nacp and no record: fallback is 512 MB data + 256 MB journal (size > journal)
        CHECK(h_fs_SaveSize(&size, &journal, uid1) == RES_OK && size == ((int64_t)512 << 20) && journal == ((int64_t)256 << 20), "save size: fallback without control.nacp or record is 512 MB / 256 MB");
        size = journal = -1;
        CHECK(h_fs_DeviceSaveSize(&size, &journal) == RES_OK && size == ((int64_t)512 << 20) && journal == ((int64_t)256 << 20), "device save size: fallback without control.nacp or record is 512 MB / 256 MB");
        size = journal = -1;
        CHECK(h_fs_SaveSizeMax(&size, &journal) == RES_OK && size == ((int64_t)512 << 20) && journal == ((int64_t)256 << 20), "save size max: fallback without control.nacp is 512 MB / 256 MB");
        // Without control.nacp, ExtendSaveData and ExtendDeviceSaveData enforce the same 512 MB / 256 MB fallback max
        snprintf(rec, sizeof rec, "%s.size", sdir);
        CHECK(h_fs_ExtendSave(uid1, (int64_t)1024 << 20, (int64_t)256 << 20) == RES_EXT_SIZE_TOO_LARGE && access(rec, F_OK) != 0,
              "extend save: rejects 1024 MiB above fallback max when control.nacp is absent");
        CHECK(h_fs_ExtendSave(uid1, (int64_t)512 << 20, (int64_t)512 << 20) == RES_EXT_SIZE_TOO_LARGE && access(rec, F_OK) != 0,
              "extend save: rejects 512 MiB journal above fallback max when control.nacp is absent");
        CHECK(h_fs_ExtendSave(uid1, (int64_t)512 << 20, (int64_t)256 << 20) == RES_OK && access(rec, F_OK) != 0,
              "extend save: no-op at fallback limit succeeds without writing a record");
        CHECK(h_fs_ExtendDeviceSave((int64_t)1024 << 20, (int64_t)256 << 20) == RES_EXT_SIZE_TOO_LARGE && h_fs_ExtendDeviceSave((int64_t)512 << 20, (int64_t)512 << 20) == RES_EXT_SIZE_TOO_LARGE,
              "extend device save: rejects requests above fallback max when control.nacp is absent");
        // Grandfathering pre-existing oversized records when control.nacp is absent: GetSaveDataSizeMax stays title-level (512/256),
        // existing oversized capacity stays readable and usable as monotonic no-ops, non-oversized dimensions can still grow up to max,
        // and new growth above max (on this user or another user) is rejected.
        {
            char u2rec[1300], drec[1300];
            const uint64_t uid3[2] = {DM_UID0 + 2, DM_UID1};
            CHECK(dm_account_create_user(1) == 0 && dm_account_create_user(2) == 0, "save size: register users 2 and 3 for grandfathering");
            snprintf(u2rec, sizeof u2rec, "%s_user2.size", sdir);
            snprintf(drec, sizeof drec, "%s_device.size", sdir);
            put(rec, "1073741824 536870912\n");   // 1024 MiB / 512 MiB
            put(u2rec, "1073741824 134217728\n"); // 1024 MiB / 128 MiB (data oversized, journal below 256 MiB max)
            put(drec, "1073741824 536870912\n");  // 1024 MiB / 512 MiB device
            CHECK(h_fs_SaveSizeMax(&size, &journal) == RES_OK && size == ((int64_t)512 << 20) && journal == ((int64_t)256 << 20),
                  "save size max: stays title-level 512 MB / 256 MB even with grandfathered oversized records");
            CHECK(h_fs_SaveSize(&size, &journal, uid1) == RES_OK && size == ((int64_t)1024 << 20) && journal == ((int64_t)512 << 20),
                  "save size: pre-existing oversized account record stays readable (1024 MiB / 512 MiB)");
            CHECK(h_fs_ExtendSave(uid1, (int64_t)1024 << 20, (int64_t)512 << 20) == RES_OK && h_fs_ExtendSave(uid1, (int64_t)600 << 20, (int64_t)256 << 20) == RES_OK,
                  "extend save: requests within grandfathered capacity remain monotonic no-ops");
            CHECK(h_fs_ExtendSave(uid1, (int64_t)1200 << 20, (int64_t)512 << 20) == RES_EXT_SIZE_TOO_LARGE && h_fs_ExtendSave(uid1, (int64_t)1024 << 20, (int64_t)576 << 20) == RES_EXT_SIZE_TOO_LARGE,
                  "extend save: further growth past grandfathered record above max is rejected");
            CHECK(h_fs_ExtendSave(uid2, (int64_t)1024 << 20, (int64_t)256 << 20) == RES_OK && h_fs_SaveSize(&size, &journal, uid2) == RES_OK &&
                  size == ((int64_t)1024 << 20) && journal == ((int64_t)256 << 20),
                  "extend save: under-limit journal can still grow to policy max while preserving grandfathered data size");
            CHECK(h_fs_ExtendSave(uid2, (int64_t)1024 << 20, (int64_t)288 << 20) == RES_EXT_SIZE_TOO_LARGE,
                  "extend save: growing journal above policy max on grandfathered record is rejected");
            CHECK(h_fs_ExtendSave(uid3, (int64_t)1024 << 20, (int64_t)256 << 20) == RES_EXT_SIZE_TOO_LARGE,
                  "extend save: another user without an oversized record is bounded by reported 512 MiB max");
            CHECK(h_fs_DeviceSaveSize(&size, &journal) == RES_OK && size == ((int64_t)1024 << 20) && journal == ((int64_t)512 << 20) &&
                  h_fs_ExtendDeviceSave((int64_t)1024 << 20, (int64_t)512 << 20) == RES_OK && h_fs_ExtendDeviceSave((int64_t)1200 << 20, (int64_t)512 << 20) == RES_EXT_SIZE_TOO_LARGE,
                  "extend device save: grandfathers existing oversized record and rejects further growth above fallback max");
            unlink(rec); unlink(u2rec); unlink(drec);
        }
        // Unknown or NULL UID is rejected as TargetNotFound without touching outputs
        size = journal = -1;
        CHECK(h_fs_SaveSize(&size, &journal, bad_uid) == RES_TARGET_NOT_FOUND && size == -1 && journal == -1, "save size: unknown UID returns TargetNotFound");
        CHECK(h_fs_SaveSize(&size, &journal, NULL) == RES_TARGET_NOT_FOUND && size == -1 && journal == -1, "save size: NULL UID returns TargetNotFound");
        CHECK(h_fs_ExtendSave(bad_uid, 64 << 20, 4 << 20) == RES_TARGET_NOT_FOUND && h_fs_ExtendSave(NULL, 64 << 20, 4 << 20) == RES_TARGET_NOT_FOUND, "extend save: unknown or NULL UID returns TargetNotFound");
        // Short/corrupt control.nacp falls back cleanly
        put(nacp_path, "short");
        CHECK(h_fs_SaveSize(&size, &journal, uid1) == RES_OK && size == ((int64_t)512 << 20) && journal == ((int64_t)256 << 20), "save size: short control.nacp falls back to 512 MB / 256 MB");
        CHECK(h_fs_SaveSizeMax(&size, &journal) == RES_OK && size == ((int64_t)512 << 20) && journal == ((int64_t)256 << 20), "save size max: short control.nacp falls back to 512 MB / 256 MB");
        // control.nacp with account (62 MB / 1 MB) and device (32 MB / 2 MB), no separate max
        static uint8_t snacp[0x4000]; memset(snacp, 0, sizeof snacp);
        const int64_t acc[2] = {62 << 20, 1 << 20}, dev[2] = {32 << 20, 2 << 20};
        memcpy(snacp + 0x3080, acc, sizeof acc); memcpy(snacp + 0x3090, dev, sizeof dev);
        FILE *f = fopen(nacp_path, "wb"); fwrite(snacp, 1, sizeof snacp, f); fclose(f);
        CHECK(h_fs_SaveSize(&size, &journal, uid1) == RES_OK && size == (62 << 20) && journal == (1 << 20), "save size: reads UserAccountSaveDataSize/JournalSize from control.nacp");
        CHECK(h_fs_DeviceSaveSize(&size, &journal) == RES_OK && size == (32 << 20) && journal == (2 << 20), "device save size: reads DeviceSaveDataSize/JournalSize from control.nacp");
        CHECK(h_fs_SaveSizeMax(&size, &journal) == RES_OK && size == 0 && journal == 0, "save size max: 0 / 0 when control.nacp declares a base and no max");
        // Without a separate NACP max, extending above base returns ResultExtensionSizeTooLarge; a no-op within base succeeds without writing a record
        snprintf(rec, sizeof rec, "%s.size", sdir);
        CHECK(h_fs_ExtendSave(uid1, 64 << 20, 1 << 20) == RES_EXT_SIZE_TOO_LARGE && access(rec, F_OK) != 0, "extend save: rejects growth past base when NACP max is 0");
        CHECK(h_fs_ExtendDeviceSave(48 << 20, 2 << 20) == RES_EXT_SIZE_TOO_LARGE, "extend device save: rejects growth past base when NACP device max is 0");
        CHECK(h_fs_ExtendSave(uid1, 62 << 20, 1 << 20) == RES_OK && access(rec, F_OK) != 0, "extend save: no-op within base succeeds without writing a record");
        // Partial NACP max (journal max 0 < base journal 1 MB) never reports max below base
        const int64_t partial_mx[2] = {128 << 20, 0}; memcpy(snacp + 0x3148, partial_mx, sizeof partial_mx);
        f = fopen(nacp_path, "wb"); fwrite(snacp, 1, sizeof snacp, f); fclose(f);
        CHECK(h_fs_SaveSizeMax(&size, &journal) == RES_OK && size == (128 << 20) && journal == (1 << 20), "save size max: clamps partial NACP max journal >= base journal");
        // control.nacp with explicit account max (128 MB / 8 MB) and device max (64 MB / 4 MB)
        const int64_t mx[2] = {128 << 20, 8 << 20}, dmx[2] = {64 << 20, 4 << 20};
        memcpy(snacp + 0x3148, mx, sizeof mx); memcpy(snacp + 0x3158, dmx, sizeof dmx);
        f = fopen(nacp_path, "wb"); fwrite(snacp, 1, sizeof snacp, f); fclose(f);
        CHECK(h_fs_SaveSizeMax(&size, &journal) == RES_OK && size == (128 << 20) && journal == (8 << 20), "save size max: reads UserAccountSaveDataSizeMax/JournalSizeMax from control.nacp");
        // Negative arguments, over-max requests, and unaligned growing sizes are rejected without writing a record
        CHECK(h_fs_ExtendSave(uid1, -1, 0) == RES_INVALID_SIZE && h_fs_ExtendSave(uid1, 64 << 20, -1) == RES_INVALID_SIZE, "extend save: rejects negative size or journal with ResultInvalidSize");
        CHECK(h_fs_ExtendDeviceSave(-1, 0) == RES_INVALID_SIZE && h_fs_ExtendDeviceSave(48 << 20, -1) == RES_INVALID_SIZE, "extend device save: rejects negative size or journal with ResultInvalidSize");
        CHECK(h_fs_ExtendSave(uid1, 129 << 20, 4 << 20) == RES_EXT_SIZE_TOO_LARGE && h_fs_ExtendSave(uid1, 96 << 20, 9 << 20) == RES_EXT_SIZE_TOO_LARGE, "extend save: rejects requests above NACP max");
        CHECK(h_fs_ExtendDeviceSave(65 << 20, 4 << 20) == RES_EXT_SIZE_TOO_LARGE && h_fs_ExtendDeviceSave(48 << 20, 5 << 20) == RES_EXT_SIZE_TOO_LARGE, "extend device save: rejects requests above NACP device max");
        CHECK(h_fs_ExtendSave(uid1, (96 << 20) + 1, 4 << 20) == RES_EXT_SIZE_INVALID && h_fs_ExtendSave(uid1, 96 << 20, (4 << 20) + 1) == RES_EXT_SIZE_INVALID, "extend save: rejects unaligned growth with ResultExtensionSizeInvalid");
        CHECK(access(rec, F_OK) != 0, "extend save: rejected requests write no record");
        // ExtendSaveData persists beside DM_SAVE and grows monotonically per dimension (never shrinks)
        CHECK(h_fs_ExtendSave(uid1, 96 << 20, 4 << 20) == RES_OK && h_fs_SaveSize(&size, &journal, uid1) == RES_OK && size == (96 << 20) && journal == (4 << 20), "extend save: subsequent GetSaveDataSize returns extended size");
        CHECK(!access(rec, F_OK), "extend save: record sits beside DM_SAVE");
        CHECK(h_fs_ExtendSave(uid1, 112 << 20, 0) == RES_OK && h_fs_SaveSize(&size, &journal, uid1) == RES_OK && size == (112 << 20) && journal == (4 << 20), "extend save: journal 0 grows data while preserving current journal");
        CHECK(h_fs_ExtendSave(uid1, 0, 8 << 20) == RES_OK && h_fs_SaveSize(&size, &journal, uid1) == RES_OK && size == (112 << 20) && journal == (8 << 20), "extend save: size 0 grows journal while preserving current data size");
        CHECK(h_fs_ExtendSave(uid1, 80 << 20, 2 << 20) == RES_OK && h_fs_ExtendSave(uid1, (80 << 20) + 1, (2 << 20) + 1) == RES_OK && h_fs_SaveSize(&size, &journal, uid1) == RES_OK && size == (112 << 20) && journal == (8 << 20), "extend save: smaller sizes are monotonic no-ops and never shrink");
        // Device save has its own record, isolated from account save
        CHECK(h_fs_DeviceSaveSize(&size, &journal) == RES_OK && size == (32 << 20) && journal == (2 << 20), "device save size: unaffected by account ExtendSaveData");
        CHECK(h_fs_ExtendDeviceSave(48 << 20, 4 << 20) == RES_OK && h_fs_DeviceSaveSize(&size, &journal) == RES_OK && size == (48 << 20) && journal == (4 << 20), "extend device save: recorded independently");
        CHECK(h_fs_SaveSize(&size, &journal, uid1) == RES_OK && size == (112 << 20) && journal == (8 << 20), "account save size: unaffected by ExtendDeviceSaveData");
        // Additional account user keeps its own record
        CHECK(h_fs_SaveSize(&size, &journal, uid2) == RES_OK && size == (62 << 20) && journal == (1 << 20), "save size: user 2 reads control.nacp before its own extend");
        CHECK(h_fs_ExtendSave(uid2, 80 << 20, 2 << 20) == RES_OK && h_fs_SaveSize(&size, &journal, uid2) == RES_OK && size == (80 << 20) && journal == (2 << 20), "extend save: user 2 gets its own record");
        CHECK(h_fs_SaveSize(&size, &journal, uid1) == RES_OK && size == (112 << 20) && journal == (8 << 20), "extend save: user 1 record is untouched by user 2");
        // Persistence failures return failure instead of RES_OK and leave no .tmp behind
        char bad_save[1200];
        snprintf(bad_save, sizeof bad_save, "%s/missing_dir/save", sroot);
        setenv("DM_SAVE", bad_save, 1);
        CHECK(h_fs_ExtendSave(uid1, 96 << 20, 4 << 20) == RES_FAIL, "extend save: returns failure when parent directory does not exist");
        char blk_save[1200];
        snprintf(blk_save, sizeof blk_save, "%s/blocked", sroot);
        snprintf(rec, sizeof rec, "%s.size", blk_save); mkdir(rec, 0755);   // directory at destination makes rename fail
        snprintf(tmp, sizeof tmp, "%s.tmp", rec);
        setenv("DM_SAVE", blk_save, 1);
        CHECK(h_fs_ExtendSave(uid1, 96 << 20, 4 << 20) == RES_FAIL && access(tmp, F_OK) != 0, "extend save: returns failure when rename fails and cleans up .tmp");
        rmdir(rec);
        setenv("DM_SAVE", sdir, 1);
        // NULL output pointers and unset DM_SAVE
        CHECK(h_fs_SaveSize(&size, NULL, uid1) == RES_OK && h_fs_SaveSize(NULL, &journal, uid1) == RES_OK && h_fs_DeviceSaveSize(NULL, NULL) == RES_OK && h_fs_SaveSizeMax(NULL, NULL) == RES_OK, "save size: NULL output pointers are accepted");
        unsetenv("DM_SAVE");
        CHECK(h_fs_SaveSize(&size, &journal, uid1) == RES_OK && size == (62 << 20) && journal == (1 << 20), "save size: reads control.nacp cleanly when DM_SAVE is unset");
        CHECK(h_fs_ExtendSave(uid1, 64 << 20, 1 << 20) == RES_FAIL && h_fs_ExtendDeviceSave(48 << 20, 4 << 20) == RES_FAIL, "extend save: fails when DM_SAVE is unset instead of returning RES_OK");
        unsetenv("DM_CONTROL_NACP");
    }
    char rom[1100], overlay[1100], rdata[1200], odata[1200], fn[1300], got[64];
    snprintf(rom, sizeof rom, "%s/rom", root); snprintf(overlay, sizeof overlay, "%s/overlay", root); snprintf(rdata, sizeof rdata, "%s/data", rom); snprintf(odata, sizeof odata, "%s/data", overlay);
    mkdir(rom, 0755); mkdir(overlay, 0755); mkdir(rdata, 0755); mkdir(odata, 0755);
    snprintf(fn, sizeof fn, "%s/same", rdata); put(fn, "base"); snprintf(fn, sizeof fn, "%s/same", odata); put(fn, "overlay"); snprintf(fn, sizeof fn, "%s/base", rdata); put(fn, "only-base"); snprintf(fn, sizeof fn, "%s/over", odata); put(fn, "only-overlay");
    setenv("DM_ROMFS", rom, 1); setenv("DM_ROMFS_OVERLAY", overlay, 1); CHECK(h_fs_MountRom("rom", NULL, 0) == RES_OK, "mount RomFS with two layers (base + overlay)");
    size_t rom_cache = 0; CHECK(h_fs_QueryRomCacheIdx(&rom_cache, 0) == RES_OK && rom_cache == 0x1000, "SDK 19: the cache size overload with a program index");
    CHECK(h_fs_MountRomIdx("rom2", 0, NULL, 0) == RES_OK && read_fs("rom2:/data/base", got, sizeof got) && !strcmp(got, "only-base"), "SDK 19: MountRom with a program index mounts the RomFS");
    CHECK(read_fs("rom:/data/same", got, sizeof got) && !strcmp(got, "overlay"), "the overlay file wins"); CHECK(read_fs("rom:/data/base", got, sizeof got) && !strcmp(got, "only-base"), "falls back to the base when the overlay lacks the file");
    uint64_t rh; CHECK(h_fs_OpenFile(&rh, "rom:/data/same", MODE_WRITE) == RES_FAIL, "the two-layer mount refuses writes");
    CHECK(read_fs("rom:\\data\\over", got, sizeof got) && !strcmp(got, "only-overlay") && read_fs("rom:\\data\\base", got, sizeof got) && !strcmp(got, "only-base"), "backslashes separate as slashes do, in both layers");
    CHECK(h_fs_OpenFile(&rh, "rom:/data/base", MODE_READ) == RES_OK && rh && !(rh & 15), "a folder file's handle is 16-byte aligned, as a Horizon FileAccessor pointer is (%#llx)", (unsigned long long)rh); h_fs_CloseFile(rh);
    g_nmnt = 0;
    unsetenv("DM_ROMFS_OVERLAY");
    {   // game files that are neither a folder nor a file (a stale path, a fifo) stop the rom mount with a FATAL line, in a child so the abort does not end this test
        char gone[1200], fifo[1200], out[1200]; snprintf(gone, sizeof gone, "%s/RomFS", root); snprintf(fifo, sizeof fifo, "%s/fifo", root); snprintf(out, sizeof out, "%s/fatal.txt", root);
        mkfifo(fifo, 0644);
        const char *paths[2] = {gone, fifo};
        for (int i = 0; i < 2; i++) {
            fflush(NULL); pid_t pid = fork();
            if (!pid) { freopen(out, "w", stderr); setenv("DM_ROMFS", paths[i], 1); h_fs_MountRom("rom", NULL, 0); _exit(0); }
            int st = 0; waitpid(pid, &st, 0);
            char line[512] = {0}; FILE *f = fopen(out, "r"); if (f) { fread(line, 1, sizeof line - 1, f); fclose(f); }
            CHECK(WIFSIGNALED(st) && WTERMSIG(st) == SIGABRT && strstr(line, "FATAL the game files") && strstr(line, paths[i]), "%s game files stop the rom mount", i ? "a fifo as the" : "missing");
        }
    }

    printf("RomFS image\n");   // written by hand in romfs_image.py's layout: /data/a = "hello", /data/b empty directory, /data/c = "xy"
    {   uint8_t img[32 + 7 + 5 * 24 + 7] = {0}; uint64_t hd[3] = {39, 5 * 24 + 7, 5};
        img_ent e[5] = {{1, 1, 0, 0, 0, 0}, {2, 3, 0, 4, 0, 0}, {32, 5, 4, 1, 1, 0}, {5, 0, 5, 1, 0, 0}, {37, 2, 6, 1, 1, 0}};
        memcpy(img, "DMROMFS1", 8); memcpy(img + 8, hd, sizeof hd); memcpy(img + 32, "helloxy", 7); memcpy(img + 39, e, sizeof e); memcpy(img + 39 + sizeof e, "dataabc", 7);
        char ip[1100]; snprintf(ip, sizeof ip, "%s/rom.img", root); FILE *f = fopen(ip, "wb"); fwrite(img, 1, sizeof img, f); fclose(f);
        setenv("DM_ROMFS", ip, 1); unsetenv("DM_ROMFS_OVERLAY"); CHECK(h_fs_MountRom("rom", NULL, 0) == RES_OK, "mount the image");
        {   // DM_FSLOG names a file read from the image by the path it was opened with (it printed "?"), and starts at the first open even when that is an image entry
            char lp[1100], line[256]; snprintf(lp, sizeof lp, "%s/fslog.tsv", root);
            if (g_fslog) fclose(g_fslog);
            g_fslog = NULL; g_fslog_ready = 0; setenv("DM_FSLOG", lp, 1);
            CHECK(read_fs("rom:/data/c", got, sizeof got) && read_fs("rom:/data/a", got, sizeof got) && read_fs("rom:\\data\\c", got, sizeof got), "three image reads with DM_FSLOG");
            if (g_fslog) fclose(g_fslog);
            g_fslog = NULL; unsetenv("DM_FSLOG");
            const char *want[] = {"\trom:/data/c\t0\t2\t", "\trom:/data/a\t0\t5\t", "\trom:\\data\\c\t0\t2\t"}; int lines = 0, ok = 1;
            FILE *lf = fopen(lp, "r");
            while (lf && fgets(line, sizeof line, lf)) { ok &= lines < 3 && strstr(line, want[lines]) != NULL; lines++; }
            if (lf) fclose(lf);
            CHECK(lf && lines == 3 && ok, "the log has the three reads, each under the path it was opened by (%d lines)", lines);
            for (uint64_t k = 0; g_imgpath[0] && k < g_mnt[0].img->n; k++) free(g_imgpath[0][k]);
            free(g_imgpath[0]); g_imgpath[0] = NULL;   // the tests reuse mount slot 0 for other images
        }
        CHECK(read_fs("rom:/data/a", got, sizeof got) && !strcmp(got, "hello"), "reads a file"); CHECK(read_fs("rom:/data/../data/c", got, sizeof got) && !strcmp(got, "xy"), "reads the next file, through ..");
        uint64_t h; size_t n = 0; int64_t sz = 0; char b[16] = {0};
        CHECK(h_fs_OpenFile(&h, "rom:/data/a", MODE_READ) == RES_OK && h_fs_ReadFile(&n, h, 3, b, 10) == RES_OK && n == 2 && !memcmp(b, "lo", 2), "a read stops at the end of the file (got %zu)", n);
        CHECK(h_fs_GetFileSize(&sz, h) == RES_OK && sz == 5 && h_fs_GetFileOpenMode(h) == MODE_READ, "size 5, open for reading");
        // the overloads without a bytes-read output must read in full: a short read is a failure, with or without read options
        { const uint32_t opt = 0; memset(b, 0, sizeof b);
          CHECK(h_fs_ReadFileExact(h, 1, b, 4) == RES_OK && !memcmp(b, "ello", 4) && h_fs_ReadFileExactOpt(h, 0, b, 5, &opt) == RES_OK && !memcmp(b, "hello", 5), "full reads without a byte count succeed");
          CHECK(h_fs_ReadFileExact(h, 3, b, 10) != RES_OK && h_fs_ReadFileExactOpt(h, 3, b, 10, &opt) != RES_OK, "short reads without a byte count fail"); }
        h_fs_CloseFile(h);
        // entry 4: its index has low bits set, which Metroid Prime 4's file device masks off (handle & ~7) as it may of a Horizon pointer
        CHECK(h_fs_OpenFile(&h, "rom:/data/c", MODE_READ) == RES_OK && !(h & 15) && h_fs_ReadFile(&n, h & ~7ull, 0, b, 10) == RES_OK && n == 2 && !memcmp(b, "xy", 2), "entry 4 still reads after its handle's low bits are masked off (%#llx)", (unsigned long long)h);
        CHECK(h_fs_GetFileSize(&sz, h & ~7ull) == RES_OK && sz == 2, "and is 2 bytes"); h_fs_CloseFile(h & ~7ull);
        CHECK(read_fs("rom:\\data\\c", got, sizeof got) && !strcmp(got, "xy") && read_fs("rom:\\data\\..\\data\\a", got, sizeof got) && !strcmp(got, "hello"), "backslash paths, also through ..");
        CHECK(h_fs_OpenFile(&h, "rom:/data/x", MODE_READ) == RES_PATH_NOT_FOUND, "a missing file is not found");
        CHECK(h_fs_OpenFile(&h, "rom:/data/A", MODE_READ) == RES_PATH_NOT_FOUND, "names are case-sensitive");
        CHECK(h_fs_OpenFile(&h, "rom:/data/b", MODE_READ) == RES_PATH_NOT_FOUND, "a directory does not open as a file");
        CHECK(h_fs_OpenFile(&h, "rom:/data/a", MODE_WRITE) == RES_FAIL && h_fs_CreateFile("rom:/data/a", 1) == RES_PATH_EXISTS, "refuses writes; create answers \"exists\"");
        int32_t t = -1; CHECK(h_fs_GetEntryType(&t, "rom:/data/b") == RES_OK && t == ENT_DIR && h_fs_GetEntryType(&t, "rom:/data/c") == RES_OK && t == ENT_FILE, "entry types");
        DirectoryEntry de[4]; int64_t cnt = 0;
        CHECK(h_fs_OpenDirectory(&h, "rom:/data", DIRMODE_DIR | DIRMODE_FILE) == RES_OK && h_fs_DirCount(&cnt, h) == RES_OK && cnt == 3, "a directory of 3 entries (%lld)", (long long)cnt);
        CHECK(h_fs_ReadDirectory(&cnt, de, h, 4) == RES_OK && cnt == 3 && !strcmp(de[0].name, "a") && de[0].size == 5 && de[1].type == ENT_DIR && !strcmp(de[2].name, "c"), "lists a, b, c"); h_fs_CloseDirectory(h);
        CHECK(h_fs_OpenDirectory(&h, "rom:/", DIRMODE_FILE) == RES_OK && h_fs_ReadDirectory(&cnt, de, h, 4) == RES_OK && cnt == 0, "the file filter hides directories"); h_fs_CloseDirectory(h);
        CHECK(h_fs_OpenDirectory(&h, "rom:/data/b", DIRMODE_DIR | DIRMODE_FILE) == RES_OK && h_fs_DirCount(&cnt, h) == RES_OK && cnt == 0, "an empty directory"); h_fs_CloseDirectory(h);
        {   // image directory handle streams via cursor without a snapshot: batched filtered reads, zeroed padding, and DirCount leaves cursor untouched
            CHECK(h_fs_OpenDirectory(&h, "rom:/data", DIRMODE_FILE) == RES_OK && !((dirh_t *)h)->snap && ((dirh_t *)h)->img, "image directory opens with a cursor and no snapshot");
            memset(de, 0xaa, sizeof de);
            CHECK(h_fs_ReadDirectory(&cnt, de, h, 0) == RES_OK && cnt == 0, "a 0-entry read returns 0 and leaves the cursor at the start");
            CHECK(h_fs_ReadDirectory(&cnt, de, h, 1) == RES_OK && cnt == 1 && !strcmp(de[0].name, "a") && de[0].type == ENT_FILE && de[0].size == 5, "first filtered 1-entry batch returns a");
            int zero = 1; for (size_t i = 2; i < sizeof de[0].name; i++) zero &= !de[0].name[i];
            for (size_t i = 0; i < sizeof de[0].pad0; i++) zero &= !de[0].pad0[i];
            for (size_t i = 0; i < sizeof de[0].pad1; i++) zero &= !de[0].pad1[i];
            CHECK(zero, "DirectoryEntry padding and name tail are zeroed");
            CHECK(h_fs_DirCount(&cnt, h) == RES_OK && cnt == 2, "DirCount counts filtered files (2) mid-read");
            CHECK(h_fs_ReadDirectory(&cnt, de, h, 1) == RES_OK && cnt == 1 && !strcmp(de[0].name, "c") && de[0].type == ENT_FILE && de[0].size == 2, "second batch skips directory b and returns c (cursor untouched by DirCount)");
            CHECK(h_fs_ReadDirectory(&cnt, de, h, 1) == RES_OK && cnt == 0, "third batch reaches the end");
            h_fs_CloseDirectory(h);
            CHECK(h_fs_OpenDirectory(&h, "rom:/data", DIRMODE_DIR) == RES_OK && h_fs_DirCount(&cnt, h) == RES_OK && cnt == 1, "dir-only filter counts 1");
            CHECK(h_fs_ReadDirectory(&cnt, de, h, 1) == RES_OK && cnt == 1 && !strcmp(de[0].name, "b") && de[0].type == ENT_DIR && de[0].size == 0, "dir-only batch returns b with size 0");
            CHECK(h_fs_ReadDirectory(&cnt, de, h, 1) == RES_OK && cnt == 0, "dir-only second batch reaches the end");
            h_fs_CloseDirectory(h);
            CHECK(h_fs_OpenDirectory(&h, "rom:/data", 0) == RES_OK && h_fs_DirCount(&cnt, h) == RES_OK && cnt == 0 && h_fs_ReadDirectory(&cnt, de, h, 4) == RES_OK && cnt == 0, "mode 0 counts and lists nothing");
            h_fs_CloseDirectory(h);
        }
        g_nmnt = 0;
        char ov[1100], ovd[1200]; snprintf(ov, sizeof ov, "%s/imgov", root); snprintf(ovd, sizeof ovd, "%s/data", ov); mkdir(ov, 0755); mkdir(ovd, 0755);
        snprintf(fn, sizeof fn, "%s/a", ovd); put(fn, "mod"); snprintf(fn, sizeof fn, "%s/new", ovd); put(fn, "added");
        setenv("DM_ROMFS_OVERLAY", ov, 1); CHECK(h_fs_MountRom("rom", NULL, 0) == RES_OK, "mount the image with an overlay folder");
        CHECK(read_fs("rom:/data/a", got, sizeof got) && !strcmp(got, "mod"), "the overlay file wins over the image");
        CHECK(read_fs("rom:/data/c", got, sizeof got) && !strcmp(got, "xy") && read_fs("rom:/data/new", got, sizeof got) && !strcmp(got, "added"), "image files and overlay-only files both read");
        CHECK(h_fs_OpenDirectory(&h, "rom:/data", DIRMODE_DIR | DIRMODE_FILE) == RES_OK && h_fs_ReadDirectory(&cnt, de, h, 4) == RES_OK && cnt == 4, "the listing merges both, once each (%lld)", (long long)cnt);
        int seen = 0; for (int i = 0; i < cnt; i++) { if (!strcmp(de[i].name, "a")) seen += de[i].size == 3; if (!strcmp(de[i].name, "b")) seen += de[i].type == ENT_DIR; if (!strcmp(de[i].name, "c")) seen += de[i].size == 2; if (!strcmp(de[i].name, "new")) seen += de[i].size == 5; }
        CHECK(seen == 4, "with the right types and sizes"); h_fs_CloseDirectory(h);
        CHECK(read_fs("rom:\\data\\a", got, sizeof got) && !strcmp(got, "mod") && read_fs("rom:\\data\\c", got, sizeof got) && !strcmp(got, "xy"), "backslash paths reach the overlay folder and the image");
        h = 0; cnt = -1; CHECK(h_fs_OpenDirectory(&h, "rom:\\data", DIRMODE_DIR | DIRMODE_FILE) == RES_OK && h_fs_DirCount(&cnt, h) == RES_OK && cnt == 4, "and list the merged directory (%lld)", (long long)cnt); h_fs_CloseDirectory(h);
        unsetenv("DM_ROMFS_OVERLAY"); g_nmnt = 0;
        {   // another program's RomFS by its index (Super Mario Bros. Wonder's Switch 2 program mounts its Switch 1 program's, index 0): romfs_programs/<index>.img beside DM_ROMFS
            char pd[1100], pd2[1100]; snprintf(pd, sizeof pd, "%s/romfs_programs", root); snprintf(pd2, sizeof pd2, "%s/progs", root); mkdir(pd, 0755); mkdir(pd2, 0755);
            int own = (int)(DM_GAME_PROGRAM_ID & 0xfff), other = own == 0 ? 1 : 0;
            memcpy(img + 32, "HELLO", 5); snprintf(fn, sizeof fn, "%s/%d.img", pd, other); f = fopen(fn, "wb"); fwrite(img, 1, sizeof img, f); fclose(f); memcpy(img + 32, "hello", 5);
            CHECK(h_fs_MountRomIdx("content", other, NULL, 0) == RES_OK && read_fs("content:/data/a", got, sizeof got) && !strcmp(got, "HELLO"), "MountRom with another program's index mounts that program's image (got %s)", got);
            char own_image[1200]; snprintf(own_image, sizeof own_image, "%s/%d.img", pd, own); CHECK(!link(fn, own_image), "stage a stale image at the current index");
            CHECK(h_fs_MountRomIdx("own", own, NULL, 0) == RES_OK && read_fs("own:/data/a", got, sizeof got) && !strcmp(got, "hello"), "the current index uses DM_ROMFS even when a stale sibling image exists (got %s)", got);
            int missing = own == 2 ? 3 : 2;
            CHECK(h_fs_MountRomIdx("fallback", missing, NULL, 0) == RES_OK && read_fs("fallback:/data/a", got, sizeof got) && !strcmp(got, "hello"), "an index with no image falls back to the current RomFS (got %s)", got);
            snprintf(fn, sizeof fn, "%s/%d.img", pd2, other); CHECK(!link(ip, fn), "stage a program image elsewhere"); setenv("DM_ROMFS_PROGRAMS", pd2, 1);
            CHECK(h_fs_MountRomIdx("content2", other, NULL, 0) == RES_OK && read_fs("content2:/data/a", got, sizeof got) && !strcmp(got, "hello"), "DM_ROMFS_PROGRAMS names the folder (the iOS app's, when its RomFS is in Documents)");
            unsetenv("DM_ROMFS_PROGRAMS"); g_nmnt = 0;

            // Multi-program apps (DM_PROGRAMS, programs.tsv): resolve sibling RomFS image or folder without duplicating into romfs_programs/
            char ptsv[1200], sib_img[1200], sib_dir[1200], sib_sub[1300], sib_file[1400], empty_pd[1200];
            snprintf(empty_pd, sizeof empty_pd, "%s/no_progs", root); mkdir(empty_pd, 0755);
            snprintf(sib_img, sizeof sib_img, "%s/sib_p.img", root);
            memcpy(img + 32, "SIBLM", 5); f = fopen(sib_img, "wb"); fwrite(img, 1, sizeof img, f); fclose(f); memcpy(img + 32, "hello", 5);
            snprintf(sib_dir, sizeof sib_dir, "%s/sib_dir", root); snprintf(sib_sub, sizeof sib_sub, "%s/data", sib_dir);
            mkdir(sib_dir, 0755); mkdir(sib_sub, 0755);
            snprintf(sib_file, sizeof sib_file, "%s/a", sib_sub); put(sib_file, "SIBDR");
            int dir_prog = (own == 2 || other == 2) ? (own == 3 || other == 3 ? 4 : 3) : 2;
            int absent_prog = dir_prog + 1;
            snprintf(ptsv, sizeof ptsv, "%s/programs.tsv", root);
            f = fopen(ptsv, "w");
            fprintf(f, "# comment\r\n%d\tDM_ROMFS=%s\r\n%d\tDM_ROMFS=%s\tDM_MSL_DIR=%s\r\n%d\tDM_ROMFS=%s\n", own, sib_img, other, sib_img, root, dir_prog, sib_dir);
            fclose(f);
            setenv("DM_ROMFS_PROGRAMS", empty_pd, 1);   // isolate DM_PROGRAMS path from pd/romfs_programs above
            setenv("DM_PROGRAMS", ptsv, 1);
            CHECK(h_fs_MountRomIdx("sibimg", other, NULL, 0) == RES_OK && read_fs("sibimg:/data/a", got, sizeof got) && !strcmp(got, "SIBLM"), "DM_PROGRAMS resolves a sibling program's RomFS image (got %s)", got);
            CHECK(h_fs_MountRomIdx("sibdir", dir_prog, NULL, 0) == RES_OK && read_fs("sibdir:/data/a", got, sizeof got) && !strcmp(got, "SIBDR"), "DM_PROGRAMS resolves a sibling program's RomFS folder (got %s)", got);
            CHECK(h_fs_MountRomIdx("own2", own, NULL, 0) == RES_OK && read_fs("own2:/data/a", got, sizeof got) && !strcmp(got, "hello"), "the current index still uses DM_ROMFS even when DM_PROGRAMS lists another image for it (got %s)", got);
            setenv("DM_ROMFS_PROGRAMS", pd, 1);
            CHECK(h_fs_MountRomIdx("precedence", other, NULL, 0) == RES_OK && read_fs("precedence:/data/a", got, sizeof got) && !strcmp(got, "HELLO"), "romfs_programs/<idx>.img takes precedence over DM_PROGRAMS (got %s)", got);
            setenv("DM_ROMFS_PROGRAMS", empty_pd, 1);
            {   // missing non-self index (including index 0 when running a non-zero program) logs [RED] before falling back to DM_ROMFS
                char red_log[1200]; snprintf(red_log, sizeof red_log, "%s/mount_red.txt", root);
                fflush(NULL); pid_t pid = fork();
                if (!pid) { freopen(red_log, "w", stderr); h_fs_MountRomIdx("miss", absent_prog, NULL, 0); fflush(stderr); _exit(0); }
                int st = 0; waitpid(pid, &st, 0);
                char line[512] = {0}; FILE *rf = fopen(red_log, "r"); if (rf) { fread(line, 1, sizeof line - 1, rf); fclose(rf); }
                CHECK(WIFEXITED(st) && !WEXITSTATUS(st) && strstr(line, "[RED] fs::MountRom(miss, program index"), "missing sibling program index logs [RED]");
                if (own != 0) {
                    fflush(NULL); pid = fork();
                    if (!pid) { unsetenv("DM_PROGRAMS"); freopen(red_log, "w", stderr); h_fs_MountRomIdx("miss0", 0, NULL, 0); fflush(stderr); _exit(0); }
                    st = 0; waitpid(pid, &st, 0);
                    memset(line, 0, sizeof line); rf = fopen(red_log, "r"); if (rf) { fread(line, 1, sizeof line - 1, rf); fclose(rf); }
                    CHECK(WIFEXITED(st) && !WEXITSTATUS(st) && strstr(line, "[RED] fs::MountRom(miss0, program index 0)"), "missing program index 0 from a non-zero program logs [RED]");
                }
            }
            unsetenv("DM_PROGRAMS"); unsetenv("DM_ROMFS_PROGRAMS"); g_nmnt = 0;
        }
        snprintf(fn, sizeof fn, "%s/2.img", root); CHECK(!link(ip, fn), "stage a DLC image"); setenv("DM_AOC_DIR", root, 1);
        size_t cache = 0;
        CHECK(h_fs_QueryAocCache(&cache, 2) == RES_OK && cache == 176, "DLC image reports Horizon table size (176, got %zu)", cache);
        CHECK(h_fs_MountAoc("aoc", 2, NULL, 0) == RES_OK && read_fs("aoc:/data/a", got, sizeof got) && !strcmp(got, "hello"), "DLC mounts and reads directly from its image");
        {   // one mount name for each add-on in turn, unmounted in between (Pokémon Friends' AocVersionCheker: "AVCtitle")
            memcpy(img + 32, "HELLO", 5); snprintf(fn, sizeof fn, "%s/3.img", root); f = fopen(fn, "wb"); fwrite(img, 1, sizeof img, f); fclose(f); memcpy(img + 32, "hello", 5);
            int before = g_nmnt;
            CHECK(h_fs_MountAoc("AVC", 2, NULL, 0) == RES_OK && read_fs("AVC:/data/a", got, sizeof got) && !strcmp(got, "hello"), "the first add-on under a name");
            h_fs_Unmount("AVC"); CHECK(!h_fs_IsMounted("AVC"), "Unmount releases an add-on's name");
            CHECK(!h_fs_IsMounted("") && !read_fs(":/data/a", got, sizeof got), "a released entry answers to no name, the empty one included");
            CHECK(h_fs_MountAoc("AVC", 3, NULL, 0) == RES_OK && read_fs("AVC:/data/a", got, sizeof got) && !strcmp(got, "HELLO"), "the next add-on under that name shows its own files (got %s)", got);
            h_fs_Unmount("AVC");
            CHECK(h_fs_MountAoc("AVC", 2, NULL, 0) == RES_OK && read_fs("AVC:/data/a", got, sizeof got) && !strcmp(got, "hello") && g_nmnt == before + 2,
                  "the first add-on again takes its entry back (%d entries for two add-ons)", g_nmnt - before);
            CHECK(h_fs_MountAoc("AVC", 3, NULL, 0) == RES_PATH_EXISTS && read_fs("AVC:/data/a", got, sizeof got) && !strcmp(got, "hello"), "another add-on under a name still in use is refused, as on Horizon");
            CHECK(h_fs_MountAoc("AVC", 2, NULL, 0) == RES_OK && read_fs("AVC:/data/a", got, sizeof got) && !strcmp(got, "hello"), "the same add-on again under a name in use is harmless");
            CHECK(h_fs_MountRom("rom", NULL, 0) == RES_OK, "mount the RomFS"); h_fs_Unmount("rom");
            CHECK(h_fs_IsMounted("rom") && read_fs("rom:/data/c", got, sizeof got) && !strcmp(got, "xy"), "Unmount leaves the RomFS mounted, as every non-releasable mount");
        }
        {   // add-on content mod overlays (DM_AOC_OVERLAY_<n>): .img and folder DLC, multi-folder precedence, isolation, and Unmount/remount slot reuse
            char aov1[1100], aov1d[1200], aov2[1100], aov2d[1200], aoc4[1100], aoc4d[1200], spec[2300];
            snprintf(aov1, sizeof aov1, "%s/aov1", root); snprintf(aov1d, sizeof aov1d, "%s/data", aov1); mkdir(aov1, 0755); mkdir(aov1d, 0755);
            snprintf(aov2, sizeof aov2, "%s/aov2", root); snprintf(aov2d, sizeof aov2d, "%s/data", aov2); mkdir(aov2, 0755); mkdir(aov2d, 0755);
            snprintf(aoc4, sizeof aoc4, "%s/4", root); snprintf(aoc4d, sizeof aoc4d, "%s/data", aoc4); mkdir(aoc4, 0755); mkdir(aoc4d, 0755);
            snprintf(fn, sizeof fn, "%s/a", aov1d); put(fn, "MOD1");
            snprintf(fn, sizeof fn, "%s/a", aov2d); put(fn, "MOD2");
            snprintf(fn, sizeof fn, "%s/only2", aov2d); put(fn, "TWO");
            snprintf(fn, sizeof fn, "%s/a", aoc4d); put(fn, "BASE4");
            snprintf(fn, sizeof fn, "%s/base", aoc4d); put(fn, "KEEP4");
            snprintf(spec, sizeof spec, "%s:%s", aov1, aov2);
            h_fs_Unmount("AVC");
            int before_ov = g_nmnt;
            setenv("DM_AOC_OVERLAY_2", spec, 1);
            CHECK(h_fs_MountAoc("aoc2", 2, NULL, 0) == RES_OK && g_nmnt == before_ov, "DLC overlay reuses released slot without growing mount table");
            CHECK(read_fs("aoc2:/data/a", got, sizeof got) && !strcmp(got, "MOD1"), "DLC overlay: first folder wins over second and .img (%s)", got);
            CHECK(read_fs("aoc2:/data/only2", got, sizeof got) && !strcmp(got, "TWO"), "DLC overlay: second folder adds files");
            CHECK(read_fs("aoc2:/data/c", got, sizeof got) && !strcmp(got, "xy"), "DLC overlay: falls back to .img base");
            int32_t et = -1;
            CHECK(h_fs_GetEntryType(&et, "aoc2:/data/only2") == RES_OK && et == ENT_FILE, "DLC overlay: GetEntryType sees overlay file");
            h = 0; cnt = 0;
            CHECK(h_fs_OpenDirectory(&h, "aoc2:/data", DIRMODE_DIR | DIRMODE_FILE) == RES_OK && h_fs_ReadDirectory(&cnt, de, h, 8) == RES_OK && cnt == 4, "DLC overlay: merged directory lists base + overlay (%lld)", (long long)cnt);
            h_fs_CloseDirectory(h);
            CHECK(h_fs_MountAoc("aoc3", 3, NULL, 0) == RES_OK && read_fs("aoc3:/data/a", got, sizeof got) && !strcmp(got, "HELLO"), "DLC overlay: other index without DM_AOC_OVERLAY_3 stays untouched");
            CHECK(h_fs_GetEntryType(&et, "aoc3:/data/only2") == RES_PATH_NOT_FOUND, "DLC overlay: overlay files do not leak to another index");
            h_fs_Unmount("aoc3");
            h_fs_Unmount("aoc2");
            setenv("DM_AOC_OVERLAY_2", aov2, 1);
            CHECK(h_fs_MountAoc("aoc2", 2, NULL, 0) == RES_OK && g_nmnt == before_ov && read_fs("aoc2:/data/a", got, sizeof got) && !strcmp(got, "MOD2"), "DLC overlay: remount updates overlay on reused slot");
            h_fs_Unmount("aoc2");
            unsetenv("DM_AOC_OVERLAY_2");
            CHECK(h_fs_MountAoc("aoc2", 2, NULL, 0) == RES_OK && g_nmnt == before_ov && read_fs("aoc2:/data/a", got, sizeof got) && !strcmp(got, "hello"), "DLC overlay: remount after unset clears stale overlay");
            h_fs_Unmount("aoc2");
            setenv("DM_AOC_OVERLAY_4", spec, 1);
            CHECK(h_fs_MountAoc("aoc4", 4, NULL, 0) == RES_OK && read_fs("aoc4:/data/a", got, sizeof got) && !strcmp(got, "MOD1"), "DLC overlay: folder-backed DLC uses first overlay folder");
            CHECK(read_fs("aoc4:/data/only2", got, sizeof got) && !strcmp(got, "TWO") && read_fs("aoc4:/data/base", got, sizeof got) && !strcmp(got, "KEEP4"), "DLC overlay: folder-backed DLC merges second overlay and base");
            h_fs_Unmount("aoc4");
            unsetenv("DM_AOC_OVERLAY_4");
        }
        unsetenv("DM_AOC_DIR"); g_nmnt = 0;
        {   // a file written as read from a damaged NSP (nx_extract --allow-damaged) still reads, and the mount counts it and the first open names it once
            romfs_img *clean = img_open(ip); CHECK(clean && !clean->damaged, "a clean image has no damaged files"); romfs_image_close(clean);
            e[2].flags = IMG_ENT_DAMAGED; memcpy(img + 39, e, sizeof e);
            f = fopen(ip, "wb"); fwrite(img, 1, sizeof img, f); fclose(f);
            CHECK(h_fs_MountRom("rom", NULL, 0) == RES_OK && g_mnt[0].img && g_mnt[0].img->damaged == 1, "a damaged file mounts, and is counted");
            CHECK(g_mnt[0].img->e[2].flags == IMG_ENT_DAMAGED, "not named before its first open");
            CHECK(read_fs("rom:/data/c", got, sizeof got) && !strcmp(got, "xy") && g_mnt[0].img->e[4].flags == 0, "opening a clean file names nothing");
            CHECK(read_fs("rom:/data/a", got, sizeof got) && !strcmp(got, "hello") && g_mnt[0].img->e[2].flags == (IMG_ENT_DAMAGED | IMG_ENT_REPORTED), "the damaged file reads as written, and is named");
            CHECK(read_fs("rom:/data/a", got, sizeof got) && !strcmp(got, "hello"), "and reads again");
            g_nmnt = 0;
            e[2].flags = 2; memcpy(img + 39, e, sizeof e); f = fopen(ip, "wb"); fwrite(img, 1, sizeof img, f); fclose(f);
            CHECK(!img_open(ip), "an unknown flag on a file is refused");
            e[2].flags = 0; e[1].flags = IMG_ENT_DAMAGED; memcpy(img + 39, e, sizeof e); f = fopen(ip, "wb"); fwrite(img, 1, sizeof img, f); fclose(f);
            CHECK(!img_open(ip), "a damaged flag on a directory is refused");
            e[1].flags = 0; memcpy(img + 39, e, sizeof e);
        }
        f = fopen(ip, "wb"); fwrite(img, 1, 39 + 50, f); fclose(f);   // cut off inside the index, as a copy stopped partway
        CHECK(!img_open(ip), "a cut-off image is refused");
    }
    snprintf(save, sizeof save, "%s/save", root); snprintf(work, sizeof work, "%s.work", save);
    mkdir(save, 0755); snprintf(p, sizeof p, "%s/a", save); put(p, "old");
    setenv("DM_SAVE", save, 1); setenv("DM_TEST_FS_FAIL", "write:5:28", 1);   // the 5th save write fails, errno 28 = ENOSPC
    CHECK(h_fs_MountSave("save", NULL) == RES_OK, "mount the save");
    CHECK(h_fs_MountSave("save", NULL) == RES_MOUNT_NAME_EXISTS, "a second caller cannot acquire an already-mounted save name");

    // Save write count: (1)=1st (2)=2nd (3)=3rd (4)=4th/5th/6th/7th (5)=8th
    printf("① pwrite returns 0\n");
    g_mode = 1; g_calls = 0;
    CHECK(write_save("save:/a", "xyz") == RES_FAIL, "WriteFile returns failure 0x2A2");
    CHECK(g_calls == 1, "pwrite called only once (actually %d times; it used to retry forever)", g_calls);

    printf("② pwrite writes in pieces\n");
    g_mode = 2; g_calls = 0;
    CHECK(write_save("save:/a", "abcdefg") == RES_OK, "WriteFile succeeds");
    CHECK(g_calls == 2, "pwrite called twice (3 bytes + 4 bytes; actually %d)", g_calls);
    snprintf(p, sizeof p, "%s/a", work); CHECK(same(p, "abcdefg"), "the work directory holds the complete abcdefg");
    g_mode = 0;

    printf("③ transaction\n");
    CHECK(h_fs_Commit("save") == RES_FAIL && g_nfail == 1 && g_lasterr == ENOSPC, "the Commit of the transaction holding ①② is refused, front end notified once errno=ENOSPC (actually %d times errno=%d)", g_nfail, g_lasterr);
    snprintf(p, sizeof p, "%s/a", work); CHECK(same(p, "old"), "work directory discarded, back to the committed version old");
    CHECK(write_save("save:/a", "new") == RES_OK, "next transaction: write new");
    snprintf(p, sizeof p, "%s/a", save); CHECK(same(p, "old"), "before Commit the committed directory is still old");
    CHECK(h_fs_Commit("save") == RES_OK, "Commit");
    CHECK(same(p, "new"), "after Commit the committed directory is new");
    snprintf(p, sizeof p, "%s.new", save); CHECK(access(p, F_OK) != 0, "the swapped-out old version is deleted (no .new left)");

    printf("④ DM_TEST_FS_FAIL=write:5:28\n");
    CHECK(write_save("save:/b", "4") == RES_PATH_NOT_FOUND, "(b does not exist: open fails, not counted as a write)");
    h_fs_CreateFile("save:/b", 0);
    CHECK(write_save("save:/b", "4") == RES_OK, "4th write succeeds");
    errno = 0; CHECK(write_save("save:/b", "5") == RES_FAIL && errno == 28, "5th write fails errno=28 (actually errno=%d)", errno);
    CHECK(write_save("save:/b", "6") == RES_OK, "6th write succeeds");
    CHECK(h_fs_Commit("save") == RES_FAIL && g_nfail == 2 && g_lasterr == 28, "that transaction's Commit is refused, front end notified errno=28 (%d times in total)", g_nfail);
    snprintf(p, sizeof p, "%s/b", save); CHECK(access(p, F_OK) != 0, "committed directory unchanged (no b)");
    snprintf(p, sizeof p, "%s/b", work); CHECK(access(p, F_OK) != 0, "work directory discarded (no b)");
    snprintf(p, sizeof p, "%s/a", save); CHECK(same(p, "new"), "committed directory a is still new");
    h_fs_CreateFile("save:/b", 0);
    CHECK(write_save("save:/b", "7") == RES_OK && h_fs_Commit("save") == RES_OK, "next transaction: write b=7, Commit succeeds");
    snprintf(p, sizeof p, "%s/b", save); CHECK(same(p, "7"), "final committed b = 7 (the next transaction's content)");
    CHECK(g_nfail == 2, "a successful transaction sends no notification (still %d times in total)", g_nfail);

    printf("⑤ remounting discards uncommitted content\n");
    CHECK(write_save("save:/a", "v9") == RES_OK, "write a=v9 without committing");
    g_nmnt = 0;                                                        // simulate a process restart: clear the mount table
    CHECK(h_fs_MountSave("save", NULL) == RES_OK, "remount");
    snprintf(p, sizeof p, "%s/a", work); CHECK(same(p, "new"), "work directory a is back to the committed version new");
    snprintf(p, sizeof p, "%s/b", work); CHECK(same(p, "7"), "work directory b = the committed 7");

    printf("⑥ failed writes are handled without exiting (DM_TEST_FS_FAILAT)\n");
    unsetenv("DM_TEST_FS_FAIL");
    // 6a Recloning after a refused commit fails: do not exit, the work directory is untouched and the committed version unchanged; the next commit is refused again and the reclone succeeds; the transaction after that commits normally
    setenv("DM_TEST_FS_FAILAT", "reclone:1", 1);
    CHECK(write_save("save:/a", "bad") == RES_OK, "write a=bad");
    save_poison(ENOSPC); int nf0 = g_nfail;   // a save write of this transaction failed
    CHECK(h_fs_Commit("save") == RES_FAIL && g_nfail == nf0 + 1, "this transaction is refused (injected reclone failure), the process is still alive, front end notified once");
    snprintf(p, sizeof p, "%s/a", save); CHECK(same(p, "new"), "committed directory a is still new");
    snprintf(p, sizeof p, "%s/a", work); CHECK(same(p, "bad"), "work directory not deleted (a is still bad)");
    CHECK(h_fs_Commit("save") == RES_FAIL && g_nfail == nf0 + 2, "still tainted: the next commit is refused too");
    snprintf(p, sizeof p, "%s/a", work); CHECK(same(p, "new"), "this time the reclone works: work directory a is back to new");
    snprintf(p, sizeof p, "%s.re", work); CHECK(access(p, F_OK) != 0, "no .re left");
    CHECK(write_save("save:/a", "good") == RES_OK && h_fs_Commit("save") == RES_OK, "next transaction writes a=good, commit succeeds");
    snprintf(p, sizeof p, "%s/a", save); CHECK(same(p, "good"), "committed a = good");
    // 6b Writing the guest name after a rename fails and the rollback fails too: do not exit; the file is in a transactional save, so this transaction's commit is refused and the committed version is unchanged; after recloning everything works
    setenv("DM_TEST_FS_FAILAT", "guestname:1,renameback:1", 1);
    h_fs_CreateFile("save:/c", 0); CHECK(write_save("save:/c", "c") == RES_OK, "write c");
    CHECK(h_fs_RenameFile("save:/c", "save:/d") != RES_OK, "rename c → d returns failure (both steps injected to fail), the process is still alive");
    nf0 = g_nfail; CHECK(h_fs_Commit("save") == RES_FAIL && g_nfail == nf0 + 1, "this transaction's commit is refused");
    snprintf(p, sizeof p, "%s/c", save); CHECK(access(p, F_OK) != 0, "committed directory has no c");
    snprintf(p, sizeof p, "%s/d", save); CHECK(access(p, F_OK) != 0, "committed directory has no d");
    snprintf(p, sizeof p, "%s/a", save); CHECK(same(p, "good"), "committed a is still good");
    CHECK(write_save("save:/a", "ok2") == RES_OK && h_fs_Commit("save") == RES_OK, "the next transaction commits as usual");
    // 6c Cloning the work directory at mount fails: do not exit; mount the committed directory read-only instead. Reads work, writes fail, commits are no-ops, the committed version is unchanged, and the front end is notified once; the next normal mount works as before
    setenv("DM_TEST_FS_FAILAT", "mountclone:1", 1); g_nmnt = 0; nf0 = g_nfail;
    snprintf(p, sizeof p, "rm -rf '%s'", work); system(p);
    CHECK(h_fs_MountSave("save", NULL) == RES_OK && g_nfail == nf0 + 1, "mount returns success, front end notified once (actually %d times)", g_nfail - nf0);
    CHECK(read_fs("save:/a", got, sizeof got) && !strcmp(got, "ok2"), "the read-only mount reads the committed a=ok2 (read %s)", got);
    CHECK(write_save("save:/a", "zzz") != RES_OK, "writes fail");
    CHECK(h_fs_Commit("save") == RES_OK, "commit is a no-op");
    snprintf(p, sizeof p, "%s/a", save); CHECK(same(p, "ok2"), "committed a is still ok2");
    unsetenv("DM_TEST_FS_FAILAT"); g_nmnt = 0;
    CHECK(h_fs_MountSave("save", NULL) == RES_OK && write_save("save:/a", "ok3") == RES_OK && h_fs_Commit("save") == RES_OK, "remount without injection: transactional as usual, writing a=ok3 and committing succeed");
    snprintf(p, sizeof p, "%s/a", save); CHECK(same(p, "ok3"), "committed a = ok3");

    printf("⑦ backslash paths on a save\n");
    {   uint64_t h; DirectoryEntry de[4]; int64_t cnt = 0; int32_t t = -1;
        CHECK(h_fs_CreateDirectory("save:\\dir") == RES_OK && h_fs_CreateFile("save:\\dir\\f", 0) == RES_OK && write_save("save:\\dir\\f", "bs") == RES_OK, "create and write save:\\dir\\f");
        CHECK(read_fs("save:/dir/f", got, sizeof got) && !strcmp(got, "bs"), "it is save:/dir/f");
        CHECK(h_fs_RenameFile("save:\\dir\\f", "save:\\dir\\g") == RES_OK && h_fs_GetEntryType(&t, "save:/dir/g") == RES_OK && t == ENT_FILE, "rename by backslash path");
        h = 0; CHECK(h_fs_OpenDirectory(&h, "save:\\dir", DIRMODE_FILE) == RES_OK && h_fs_ReadDirectory(&cnt, de, h, 4) == RES_OK && cnt == 1 && !strcmp(de[0].name, "g"), "the directory lists g, not a name with backslashes (%s)", cnt ? de[0].name : "-"); h_fs_CloseDirectory(h);
    }

    printf("⑦b a rename between two mounts is refused before either is touched, as Horizon refuses it (ResultRenameToOtherFileSystem)\n");
    {   char rod[1100], tmpd[1100], q[1200]; int32_t t = -1;
        snprintf(rod, sizeof rod, "%s/rodir", root); mkdir(rod, 0755); snprintf(tmpd, sizeof tmpd, "%s/tmpst", root); mkdir(tmpd, 0755);
        CHECK(mount("rodir", rod, 1) == RES_OK && mount("tmpst", tmpd, 0) == RES_OK && mount_ex("dsave", save, 0, 1) == RES_OK && g_mnt[g_nmnt - 1].txn_root == g_mnt[0].txn_root,
              "mount a read-only folder, a writable one and a second name for the save (one transaction)");
        CHECK(h_fs_RenameFile("save:/dir/g", "rodir:/g") == RES_RENAME_OTHER_FS && h_fs_GetEntryType(&t, "save:/dir/g") == RES_OK, "a file into the read-only mount is refused, and stays");
        snprintf(q, sizeof q, "%s/g", rod); CHECK(access(q, F_OK) != 0, "nothing is written into the read-only folder");
        CHECK(h_fs_RenameDir("save:/dir", "tmpst:/dir") == RES_RENAME_OTHER_FS && h_fs_GetEntryType(&t, "save:/dir") == RES_OK && h_fs_GetEntryType(&t, "tmpst:/dir") != RES_OK,
              "a directory into another writable mount is refused, and stays");
        CHECK(h_fs_RenameFile("dsave:/dir/g", "save:/dir/h") == RES_RENAME_OTHER_FS && h_fs_GetEntryType(&t, "dsave:/dir/g") == RES_OK && h_fs_GetEntryType(&t, "save:/dir/h") != RES_OK,
              "between two names of one save too: two mounts on Horizon");
        CHECK(h_fs_RenameFile("dsave:/dir/g", "dsave:/dir/h") == RES_OK && h_fs_GetEntryType(&t, "save:/dir/h") == RES_OK, "on one mount the rename is made");
        CHECK(h_fs_CreateFile("tmpst:/a", 0) == RES_OK && h_fs_RenameFile("tmpst:/a", "tmpst:/b") == RES_OK && h_fs_GetEntryType(&t, "tmpst:/b") == RES_OK, "and on a plain writable mount");
    }

    printf("⑧ a save folder that cannot clone, and symlinks in recursive deletes\n");
    {   g_nmnt = 0; g_clone_enotsup = 1; int nf1 = g_nfail;
        CHECK(h_fs_MountSave("save", NULL) == RES_OK && g_mnt[0].ro && g_nfail == nf1 + 1, "clonefile ENOTSUP: the committed save mounts read-only and the front end is told once");
        CHECK(read_fs("save:/a", got, sizeof got) && !strcmp(got, "ok3"), "the committed save still reads (a = %s)", got);
        CHECK(write_save("save:/a", "lost") != RES_OK, "a write is refused");
        {   // Repeated writes to a read-only mount keep failing, while their log lines are capped at 8 + 1 suppression notice
            char logp[1200], line[1024]; snprintf(logp, sizeof logp, "%s/ro_log.txt", root);
            int saved_err = dup(STDERR_FILENO), logfd = open(logp, O_CREAT | O_TRUNC | O_WRONLY, 0644);
            int all_fail = 1, nlines = 0, nsup = 0;
            atomic_store(&g_ro_write_logs, 0);
            fflush(stderr); dup2(logfd, STDERR_FILENO); close(logfd);
            for (int k = 0; k < 20; k++) if (write_save("save:/a", "lost") != RES_FAIL) all_fail = 0;
            fflush(stderr); dup2(saved_err, STDERR_FILENO); close(saved_err);
            FILE *lf = fopen(logp, "r");
            while (lf && fgets(line, sizeof line, lf)) {
                if (strstr(line, "fs write to a read-only mount:")) nlines++;
                if (strstr(line, "(suppressing further messages)")) nsup++;
            }
            if (lf) fclose(lf);
            CHECK(all_fail && nlines == 9 && nsup == 1, "20 read-only writes all fail and emit 8 lines + 1 suppression notice (got %d lines, %d notice)", nlines, nsup);
        }
        snprintf(p, sizeof p, "%s/a", save); CHECK(same(p, "ok3"), "committed a is still ok3");
        g_clone_enotsup = 0; g_nmnt = 0;
        CHECK(h_fs_MountSave("save", NULL) == RES_OK && !g_mnt[0].ro, "with cloning back, the save mounts writable");
        char victim[1100], vf[1200], lnk[1200];
        snprintf(victim, sizeof victim, "%s/victim", root); mkdir(victim, 0755); snprintf(vf, sizeof vf, "%s/keep", victim); put(vf, "keep");
        CHECK(h_fs_CreateDirectory("save:/d") == RES_OK, "create save:/d");
        snprintf(lnk, sizeof lnk, "%s/d/lnk", work); CHECK(symlink(victim, lnk) == 0, "a symlink to a directory outside the save inside save:/d");
        CHECK(h_fs_DeleteDirRec("save:/d") == RES_OK && access(lnk, F_OK) && same(vf, "keep"), "DeleteDirectoryRecursively removes the symlink, not its target's files");
        CHECK(h_fs_CreateDirectory("save:/d") == RES_OK && symlink(victim, lnk) == 0, "the same again in a new save:/d");
        CHECK(h_fs_CleanDirRec("save:/d") == RES_OK && access(lnk, F_OK) && same(vf, "keep"), "CleanDirectoryRecursively removes the symlink, not its target's files");
        snprintf(lnk, sizeof lnk, "%s/lnk2", root); symlink(victim, lnk); errno = 0;
        CHECK(rm_tree(lnk) == -1 && errno == ENOTDIR && same(vf, "keep"), "rm_tree of a symlink to a directory refuses it (ENOTDIR) and leaves the target alone");
    }

    {   // Unmount releases a host save locally and an SDK-owned RAM disk in the SDK.
        CHECK(h_fs_IsMounted("save"), "the host holds save");
        h_fs_Unmount("cache"); CHECK(1, "Unmount with no SDK in the process is a no-op");
        t_guest_sym = sdk_sym; g_sdk_cache_mounted = 1;
        h_fs_Unmount("save");
        CHECK(!g_sdk_asked && !g_sdk_unmounts && !host_mounted("save"), "a host save is unmounted without asking the SDK");
        h_fs_Unmount("nowhere");
        CHECK(g_sdk_asked == 1 && !g_sdk_unmounts, "a name in neither table is a no-op (the SDK's Unmount would abort on it)");
        h_fs_Unmount(NULL);
        CHECK(g_sdk_asked == 1 && !g_sdk_unmounts, "a null name reaches no SDK call");
        h_fs_Unmount("cache");
        CHECK(g_sdk_unmounts == 1 && !g_sdk_cache_mounted, "an SDK-owned mount is released in the SDK");
        h_fs_Unmount("cache");
        CHECK(g_sdk_unmounts == 1, "unmounting it again does not reach the SDK's Unmount");
        g_sdk_cache_mounted = 1; g_sdk_no_is_mounted = 1; h_fs_Unmount("cache");
        CHECK(g_sdk_unmounts == 1 && g_sdk_cache_mounted, "an SDK without an IsMounted symbol: no blind Unmount");
        t_guest_sym = NULL;
        CHECK(h_fs_MountSave("save", NULL) == RES_OK, "the host can mount the save again under the released name");
    }

    printf("⑩ paths and handles on a mount in the SDK's own table (a RAM disk) go to the SDK\n");
    {   int32_t et = -1; uint64_t h = 0; size_t n = 0; int64_t sz = 0, cnt = 0; DirectoryEntry de[4]; char b[16] = {0}; int calls;
        CHECK(h_fs_GetEntryType(&et, "vtapi:/VoiceText") == RES_PATH_NOT_FOUND, "with no SDK in the process, a name the host does not hold is not found");
        t_guest_sym = vt_sym;
        CHECK(h_fs_IsMounted("vtapi") && h_fs_IsPathMounted("vtapi:/VoiceText") && !h_fs_IsMounted("nowhere"), "IsMounted and IsPathMounted answer from the SDK's table too");
        calls = g_vt_calls;
        CHECK(h_fs_GetEntryType(&et, "vtapi:/VoiceText") == RES_OK && et == ENT_DIR && g_vt_calls == calls + 1, "GetEntryType on the RAM disk is the SDK's");
        CHECK(h_fs_CreateDirectory("vtapi:/VoiceText/vt") == RES_OK && h_fs_CreateFile("vtapi:/VoiceText/vt/new", 4) == RES_OK && g_vt_calls == calls + 3, "CreateDirectory and CreateFile on the RAM disk are the SDK's");
        CHECK(h_fs_OpenFile(&h, "vtapi:/VoiceText/vt/vtpath.ini", MODE_READ | MODE_WRITE) == RES_OK && h == VT_FILE, "OpenFile on the RAM disk returns the SDK's handle as it is");
        CHECK(h_fs_GetFileSize(&sz, h) == RES_OK && sz == 3, "GetFileSize of an SDK handle is the SDK's");
        CHECK(h_fs_ReadFile(&n, h, 0, b, sizeof b) == RES_OK && n == 3 && !memcmp(b, "ini", 3), "ReadFile of an SDK handle reads the SDK's file");
        memset(b, 0, sizeof b);
        CHECK(h_fs_ReadFileExact(h, 1, b, 2) == RES_OK && !memcmp(b, "ni", 2), "the ReadFile overload without a byte count reads through it too");
        CHECK(h_fs_WriteFile(h, 0, "INI", 3, NULL) == RES_OK && h_fs_SetFileSize(h, 3) == RES_OK && h_fs_FlushFile(h) == RES_OK && h_fs_GetFileOpenMode(h) == (MODE_READ | MODE_WRITE), "WriteFile, SetFileSize, FlushFile and GetFileOpenMode of an SDK handle are the SDK's");
        calls = g_vt_calls; h_fs_CloseFile(h);
        CHECK(g_vt_closed == 1 && g_vt_calls == calls + 1, "CloseFile of an SDK handle closes it in the SDK");
        calls = g_vt_calls;
        CHECK(!sdk_handle_known(VT_FILE) && h_fs_GetFileSize(&sz, h) != RES_OK && g_vt_calls == calls, "a closed SDK handle is forgotten: the next call does not reach the SDK");
        CHECK(h_fs_OpenDirectory(&h, "vtapi:/VoiceText", DIRMODE_DIR | DIRMODE_FILE) == RES_OK && h == VT_DIR, "OpenDirectory on the RAM disk returns the SDK's handle");
        CHECK(h_fs_DirCount(&cnt, h) == RES_OK && cnt == 1 && h_fs_ReadDirectory(&cnt, de, h, 4) == RES_OK && cnt == 1 && !strcmp(de[0].name, "vt"), "GetDirectoryEntryCount and ReadDirectory of an SDK handle list the SDK's directory");
        calls = g_vt_calls; h_fs_CloseDirectory(h);
        CHECK(g_vt_dirs_closed == 1 && g_vt_calls == calls + 1 && !sdk_handle_known(VT_DIR), "CloseDirectory closes it in the SDK and forgets it");
        calls = g_vt_calls;
        CHECK(h_fs_RenameFile("vtapi:/VoiceText/vt/new", "vtapi:/VoiceText/vt/old") == RES_OK && h_fs_DeleteFile("vtapi:/VoiceText/vt/old") == RES_OK
              && h_fs_DeleteDirRec("vtapi:/VoiceText/vt") == RES_OK && h_fs_CleanDirRec("vtapi:/VoiceText") == RES_OK && h_fs_DeleteDir("vtapi:/VoiceText") == RES_OK && g_vt_calls == calls + 5,
              "RenameFile, DeleteFile and the directory deletes on the RAM disk are the SDK's");
        calls = g_vt_calls;
        CHECK(h_fs_RenameFile("vtapi:/VoiceText/vt/vtpath.ini", "save:/vtpath.ini") == RES_RENAME_OTHER_FS && g_vt_calls == calls, "a rename between the SDK's mount and the host's is refused as two mounts and reaches neither");
        calls = g_vt_calls; g_vt_mount_asks = 0;
        CHECK(h_fs_CreateFile("save:/vt", 0) == RES_OK && write_save("save:/vt", "x") == RES_OK && read_fs("save:/vt", b, sizeof b) && h_fs_GetEntryType(&et, "save:/vt") == RES_OK && g_vt_calls == calls && !g_vt_mount_asks,
              "the host's own mounts never ask the SDK");
        CHECK(h_fs_GetEntryType(&et, "nowhere:/x") == RES_PATH_NOT_FOUND && g_vt_calls == calls, "a name in neither table is still not found");
        t_guest_sym = NULL;
    }

    printf("⑨ saves named by a host before backslash paths\n");
    {   char old[1100], q[1300], r[1300]; struct stat ost; uint64_t h = 0; DirectoryEntry de[32]; int64_t cnt = 0;
        snprintf(old, sizeof old, "%s/oldsave", root); mkdir(old, 0755);
        setenv("DM_SAVE", old, 1);
#define OLD(rel) (snprintf(q, sizeof q, "%s/%s", old, rel), q)
        put(OLD("\\savedata0.bin"), "one");                               // save:\savedata0.bin
        put(OLD("\\sub\\deep.bin"), "deep");                              // save:\sub\deep.bin: one file in the root, its folder never made
        mkdir(OLD("\\dir"), 0755); put(OLD("\\dir/in"), "in");            // save:\dir then save:\dir/in: a folder, as the old host made it
        put(OLD("\\dir\\f"), "f");                                        // save:\dir\f: beside that folder, not in it
        mkdir(OLD("plain"), 0755); put(OLD("plain/\\x"), "x");            // deeper in an ordinary folder
        put(OLD("both.bin"), "new"); put(OLD("\\both.bin"), "old");       // the game wrote a new save under today's host: that one stays what it reads
        mkdir(OLD("m"), 0755); put(OLD("m/b"), "mb"); put(OLD("m/same"), "newer");
        mkdir(OLD("\\m"), 0755); put(OLD("\\m/a"), "ma"); put(OLD("\\m/same"), "older");   // a folder with both names: merged, a taken name kept
        put(OLD("foo"), "small"); put(OLD("\\Foo"), "big");               // differs only in case, which Horizon's paths tell apart
        put(OLD("\\..\\up"), "up");                                       // would leave the save
        put(OLD("keep"), "kept");
        g_nmnt = 0;
        CHECK(h_fs_MountSave("save", NULL) == RES_OK && !g_mnt[0].ro, "the save mounts");
        CHECK(read_fs("save:\\savedata0.bin", got, sizeof got) && !strcmp(got, "one") && read_fs("save:/savedata0.bin", got, sizeof got) && !strcmp(got, "one"), "save:\\savedata0.bin finds the old file");
        CHECK(same(OLD("savedata0.bin"), "one") && lstat(OLD("\\savedata0.bin"), &ost), "the committed save has the new name and not the old");
        CHECK(read_fs("save:\\sub\\deep.bin", got, sizeof got) && !strcmp(got, "deep"), "a file with its folder in its name gets the folder");
        CHECK(read_fs("save:/dir/in", got, sizeof got) && !strcmp(got, "in") && read_fs("save:/dir/f", got, sizeof got) && !strcmp(got, "f") && lstat(OLD("\\dir"), &ost), "a folder and a file that named it become one folder");
        CHECK(read_fs("save:/plain/x", got, sizeof got) && !strcmp(got, "x"), "a name deeper in the save");
        CHECK(read_fs("save:/both.bin", got, sizeof got) && !strcmp(got, "new") && same(OLD("\\both.bin"), "old"), "a taken name is not overwritten, and the old file stays");
        CHECK(read_fs("save:/m/a", got, sizeof got) && !strcmp(got, "ma") && read_fs("save:/m/b", got, sizeof got) && !strcmp(got, "mb") && read_fs("save:/m/same", got, sizeof got) && !strcmp(got, "newer") && same(OLD("\\m/same"), "older"), "folders merge, and a taken name in them stays too");
        CHECK(read_fs("save:/Foo", got, sizeof got) && !strcmp(got, "big") && read_fs("save:/foo", got, sizeof got) && !strcmp(got, "small"), "names that differ in case stay two files");
        snprintf(r, sizeof r, "%s/up", root); CHECK(same(OLD("\\..\\up"), "up") && lstat(r, &ost), "a name with .. stays where it is");
        CHECK(read_fs("save:/keep", got, sizeof got) && !strcmp(got, "kept"), "an ordinary name is untouched");
        CHECK(h_fs_OpenDirectory(&h, "save:/", DIRMODE_FILE) == RES_OK && h_fs_ReadDirectory(&cnt, de, h, 32) == RES_OK, "the root lists");
        int foo = 0, Foo = 0; for (int64_t i = 0; i < cnt; i++) { foo += !strcmp(de[i].name, "foo"); Foo += !strcmp(de[i].name, "Foo"); }
        CHECK(foo == 1 && Foo == 1, "the listing shows foo and Foo");
        CHECK(h_fs_DeleteFile("save:/savedata0.bin") == RES_OK && h_fs_Commit("save") == RES_OK, "the game erases the moved file and commits");
        g_nmnt = 0;
        CHECK(h_fs_MountSave("save", NULL) == RES_OK && h_fs_OpenFile(&h, "save:/savedata0.bin", MODE_READ) != RES_OK, "an erased file stays erased at the next mount");
        CHECK(read_fs("save:/both.bin", got, sizeof got) && !strcmp(got, "new") && read_fs("save:/m/a", got, sizeof got) && !strcmp(got, "ma"), "a second mount changes nothing else");
#undef OLD
        g_nmnt = 0;
    }

    printf("⑩ stale writable handles rejected after rollback\n");
    {   char s1[1100], s2[1100], f1[1200], f2[1200];
        snprintf(s1, sizeof s1, "%s/stale1", root); snprintf(s2, sizeof s2, "%s/stale2", root);
        mkdir(s1, 0755); mkdir(s2, 0755);
        unsetenv("DM_TEST_FS_FAIL"); unsetenv("DM_TEST_FS_FAILAT");
        setenv("DM_SAVE", s1, 1); g_nmnt = 0;
        CHECK(h_fs_MountSave("save", NULL) == RES_OK && mount_ex("save2", s2, 0, 1) == RES_OK, "mount two independent transactional saves");
        CHECK(h_fs_CreateFile("save:/stale", 0) == RES_OK && write_save("save:/stale", "orig") == RES_OK && h_fs_Commit("save") == RES_OK, "commit original bytes to save:/stale");
        CHECK(h_fs_CreateFile("save2:/peer", 0) == RES_OK && write_save("save2:/peer", "peer0") == RES_OK && h_fs_Commit("save2") == RES_OK, "commit original bytes to save2:/peer");
        uint64_t h = 0, h2 = 0, h_new = 0;
        CHECK(h_fs_OpenFile(&h, "save:/stale", MODE_WRITE) == RES_OK, "open writable handle on save:/stale");
        CHECK(h_fs_OpenFile(&h2, "save2:/peer", MODE_WRITE) == RES_OK, "open writable handle on unaffected save2:/peer");
        g_mode = 1; g_calls = 0;
        CHECK(h_fs_WriteFile(h, 0, "bad", 3, NULL) == RES_FAIL, "injected zero-byte write fails and taints save");
        g_mode = 0;
        CHECK(h_fs_Commit("save") == RES_FAIL, "commit rolls back save while handle h remains open");
        snprintf(f1, sizeof f1, "%s/stale", s1); snprintf(f2, sizeof f2, "%s/peer", s2);
        CHECK(same(f1, "orig"), "committed save:/stale remains orig after rollback");
        CHECK(h_fs_WriteFile(h, 0, "after", 5, NULL) == RES_FAIL, "WriteFile rejects stale handle after rollback");
        CHECK(h_fs_SetFileSize(h, 1) == RES_FAIL, "SetFileSize rejects stale handle after rollback");
        CHECK(h_fs_SetFileSize(h2, 5) == RES_OK && h_fs_WriteFile(h2, 0, "peer1", 5, NULL) == RES_OK, "unaffected second transaction handle still writes and resizes");
        h_fs_CloseFile(h2);
        CHECK(h_fs_Commit("save2") == RES_OK && same(f2, "peer1"), "unaffected second transaction commits peer1");
        h_fs_CloseFile(h);
        CHECK(h_fs_OpenFile(&h_new, "save:/stale", MODE_WRITE) == RES_OK, "close and reopen save:/stale (FD reuse)");
        CHECK(h_fs_SetFileSize(h_new, 8) == RES_OK && h_fs_WriteFile(h_new, 0, "replaced", 8, NULL) == RES_OK, "reopened handle writes replacement bytes");
        h_fs_CloseFile(h_new);
        CHECK(h_fs_Commit("save") == RES_OK && same(f1, "replaced"), "commit succeeds and on-disk save:/stale equals replaced");
        g_nmnt = 0;
    }

    printf("⑪ final save publication failure notifies the front end and stays retryable\n");
    {   char s3[1100], w3[1200], f3[1200], wf3[1200], neu[1200], tgt[1200];
        snprintf(s3, sizeof s3, "%s/pubfail", root); snprintf(w3, sizeof w3, "%s.work", s3);
        snprintf(f3, sizeof f3, "%s/slot", s3); snprintf(wf3, sizeof wf3, "%s/slot", w3);
        snprintf(neu, sizeof neu, "%s.new", s3); snprintf(tgt, sizeof tgt, "%s/pubtarget", root);
        mkdir(s3, 0755); mkdir(tgt, 0755);
        unsetenv("DM_TEST_FS_FAIL"); unsetenv("DM_TEST_FS_FAILAT");
        setenv("DM_SAVE", s3, 1); g_nmnt = 0;
        CHECK(h_fs_MountSave("save", NULL) == RES_OK, "mount transactional save for final-publish test");
        CHECK(h_fs_CreateFile("save:/slot", 0) == RES_OK && write_save("save:/slot", "base") == RES_OK && h_fs_Commit("save") == RES_OK, "commit initial base bytes");
        // Single-mount Commit: final clone ENOSPC notifies once with ENOSPC, preserves committed bytes and clean work tree, and retry publishes without another alert.
        CHECK(write_save("save:/slot", "edit1") == RES_OK, "write edit1 to working save");
        int nf0 = g_nfail; g_lasterr = 0; g_clone_err = ENOSPC;
        CHECK(h_fs_Commit("save") == RES_FAIL && g_nfail == nf0 + 1 && g_lasterr == ENOSPC,
              "Commit returns failure and notifies once with ENOSPC on final clone failure (count=%d errno=%d)", g_nfail - nf0, g_lasterr);
        CHECK(same(f3, "base") && same(wf3, "edit1") && access(neu, F_OK) != 0,
              "Commit failure keeps previous committed bytes, preserves clean work save, and leaves no .new");
        g_clone_err = 0;
        CHECK(h_fs_Commit("save") == RES_OK && g_nfail == nf0 + 1 && same(f3, "edit1"),
              "clearing fault and retrying Commit publishes edit1 without another alert");
        // Mount-list Commit: same contract through h_fs_CommitList.
        const char *list[] = {"save"};
        CHECK(write_save("save:/slot", "edit2") == RES_OK, "write edit2 to working save");
        nf0 = g_nfail; g_lasterr = 0; g_clone_err = ENOSPC;
        CHECK(h_fs_CommitList(list, 1) == RES_FAIL && g_nfail == nf0 + 1 && g_lasterr == ENOSPC,
              "CommitList returns failure and notifies once with ENOSPC on final clone failure (count=%d errno=%d)", g_nfail - nf0, g_lasterr);
        CHECK(same(f3, "edit1") && same(wf3, "edit2") && access(neu, F_OK) != 0,
              "CommitList failure keeps previous committed bytes, preserves clean work save, and leaves no .new");
        g_clone_err = 0;
        CHECK(h_fs_CommitList(list, 1) == RES_OK && g_nfail == nf0 + 1 && same(f3, "edit2"),
              "clearing fault and retrying CommitList publishes edit2 without another alert");
        // Stale .new cleanup failure (rm_tree refuses symlink to directory with ENOTDIR) also notifies with original errno and stays retryable.
        CHECK(write_save("save:/slot", "edit3") == RES_OK && symlink(tgt, neu) == 0, "stage edit3 with unremovable stale .new symlink");
        nf0 = g_nfail; g_lasterr = 0;
        CHECK(h_fs_Commit("save") == RES_FAIL && g_nfail == nf0 + 1 && g_lasterr == ENOTDIR && same(f3, "edit2") && same(wf3, "edit3"),
              "Commit notifies once with ENOTDIR when clearing stale .new fails and preserves committed/work saves");
        CHECK(unlink(neu) == 0 && h_fs_Commit("save") == RES_OK && g_nfail == nf0 + 1 && same(f3, "edit3"),
              "removing stale .new and retrying Commit publishes edit3 without another alert");
        g_nmnt = 0;
    }

    printf("⑫ SD card mount creates nested folder, serves read/write, and releases name on Unmount\n");
    {   char sd[1100], sdfile[1200], blocker[1100], got[64] = {0};
        snprintf(sd, sizeof sd, "%s/nested/sdmc", root);
        snprintf(sdfile, sizeof sdfile, "%s/mod.txt", sd);
        snprintf(blocker, sizeof blocker, "%s/sd_blocker", root);
        put(blocker, "not-a-dir");
        g_nmnt = 0;
        CHECK(h_fs_IsSdCardInserted() == 1, "IsSdCardInserted reports inserted");
        setenv("DM_SDCARD", blocker, 1);
        CHECK(h_fs_MountSdCard("sdmc") == RES_FAIL && !h_fs_IsMounted("sdmc"), "MountSdCard fails when DM_SDCARD is a regular file");
        setenv("DM_SDCARD", sd, 1);
        CHECK(h_fs_MountSdCard("sdmc") == RES_OK && h_fs_IsMounted("sdmc"), "MountSdCard creates missing nested DM_SDCARD and mounts it");
        CHECK(h_fs_CreateFile("sdmc:/mod.txt", 0) == RES_OK && write_save("sdmc:/mod.txt", "fast") == RES_OK, "write file on sdmc:");
        CHECK(same(sdfile, "fast") && read_fs("sdmc:/mod.txt", got, sizeof got) && !strcmp(got, "fast"), "read file back from sdmc:");
        h_fs_Unmount("sdmc");
        CHECK(!h_fs_IsMounted("sdmc"), "Unmount releases SD card mount name");
        CHECK(h_fs_MountSdCardDebug("sdmc") == RES_OK && h_fs_IsMounted("sdmc"), "MountSdCardForDebug remounts released name");
        h_fs_Unmount("sdmc");
        unsetenv("DM_SDCARD");
        g_nmnt = 0;
    }

    printf("⑬ host file opened on descriptor 0 works end-to-end and stays distinct from handle 0\n");
    {   char s4[1100], f4[1200], lp[1200];
        snprintf(s4, sizeof s4, "%s/fd0save", root);
        snprintf(f4, sizeof f4, "%s/data.bin", s4);
        snprintf(lp, sizeof lp, "%s/fd0.log", root);
        mkdir(s4, 0755);
        put(f4, "hello");
        fflush(NULL);
        pid_t pid = fork();
        if (!pid) {
            int bad = 0;
            if (g_fslog) fclose(g_fslog);
            g_fslog = NULL; g_fslog_ready = 0;
            setenv("DM_SAVE", s4, 1);
            setenv("DM_FSLOG", lp, 1);
            g_nmnt = 0;
            if (h_fs_MountSave("save", NULL) != RES_OK) _exit(1);
            close(STDIN_FILENO);
            if (fcntl(0, F_GETFD) != -1 || errno != EBADF) _exit(2);
            uint64_t h = 0; size_t got = 0; int64_t sz = -1; char buf[32] = {0};
            if (h_fs_OpenFile(&h, "save:/data.bin", MODE_READ | MODE_WRITE) != RES_OK) bad |= 1;
            if (!h || (h & 15) || fh_fd(FH_IN(h)) != 0) bad |= 2;
            if (h_fs_GetFileOpenMode(h) != (MODE_READ | MODE_WRITE) || h_fs_GetFileOpenMode(0) != 0) bad |= 4;
            if (h_fs_GetFileSize(&sz, h) != RES_OK || sz != 5) bad |= 8;
            if (h_fs_ReadFile(&got, h & ~7ull, 0, buf, sizeof buf) != RES_OK || got != 5 || memcmp(buf, "hello", 5)) bad |= 16;
            if (h_fs_SetFileSize(h, 8) != RES_OK || h_fs_WriteFile(h, 0, "fd0works", 8, NULL) != RES_OK) bad |= 32;
            if (h_fs_GetFileSize(&sz, h) != RES_OK || sz != 8 ||
                h_fs_ReadFile(&got, h, 0, buf, sizeof buf) != RES_OK || got != 8 || memcmp(buf, "fd0works", 8)) bad |= 64;
            got = 99;
            if (h_fs_ReadFile(&got, 0, 0, buf, 4) != RES_FAIL || got != 0 ||
                h_fs_WriteFile(0, 0, "x", 1, NULL) != RES_FAIL ||
                h_fs_GetFileSize(&sz, 0) != RES_FAIL ||
                h_fs_SetFileSize(0, 1) != RES_FAIL) bad |= 128;
            h_fs_CloseFile(0);
            if (fcntl(0, F_GETFD) == -1) bad |= 256;   // CloseFile(0) must not close fd 0
            h_fs_CloseFile(h);
            if (fcntl(0, F_GETFD) != -1 || errno != EBADF || h_fs_GetFileOpenMode(h) != 0) bad |= 512;
            if (h_fs_Commit("save") != RES_OK) bad |= 1024;
            if (g_fslog) fclose(g_fslog);
            _exit(bad ? 10 + __builtin_ctz((unsigned)bad) : 0);
        }
        int st = 0; waitpid(pid, &st, 0);
        CHECK(WIFEXITED(st) && WEXITSTATUS(st) == 0, "fd 0 open/read/write/size/close/commit all succeed (exit=%d)", WIFEXITED(st) ? WEXITSTATUS(st) : -1);
        CHECK(same(f4, "fd0works"), "committed file written through fd 0 has expected bytes");
        char logbuf[1024] = {0}; FILE *lf = fopen(lp, "r");
        if (lf) { fread(logbuf, 1, sizeof logbuf - 1, lf); fclose(lf); }
        CHECK(strstr(logbuf, "\tsave:/data.bin\t") != NULL, "DM_FSLOG records guest path for fd 0");
    }

    char cmd[1200]; snprintf(cmd, sizeof cmd, "rm -rf '%s'", root); system(cmd);
    printf("== %d checks, %d failed ==\n", checks, fails);
    return fails != 0;
}
