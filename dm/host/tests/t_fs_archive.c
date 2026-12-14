// Archive members of mod folders (hle_fs.c vf_open, arh1.h): synthetic ARH1 indexes and archives testing:
//   - ARH1 encryption, trie lookup (including whole-path empty remainder), non-sequential IDs, and bounds validation
//   - overlay replacement, first-folder precedence, case-insensitive member matching, empty mod file skip, loose RomFS file skip
//   - trailing-slash overlay paths, symlinked mod files, whole-file override suppression for both .arh and .ard
//   - MountAddOnContent with DM_AOC_OVERLAY_<n> precedence over DM_ROMFS_OVERLAY and deterministic ordering across indices
//   - bounded negative cache under >100 missing and >80 non-ARH1 probes (no 64-entry abort)
//   - bounded LRU archive cache eviction with >VF_CACHE_MAX simultaneous open archives and bounded mod-file FD cache
//   - Unmount invalidation, open-handle survival across Unmount, handle-generation rejection after CloseFile, and remount refresh
// Expectations are written by hand.
#include "../hle_fs.c"
#include <ftw.h>

struct dm_flags g_flag;
uint64_t g_t0_ns;
uint64_t now_ns(void) { return 0; }
void dm_guest_write_prepare(void *a, size_t n) { (void)a; (void)n; }

static int fails;
#define CHECK(c, ...) do { if (!(c)) { fails++; fprintf(stderr, "FAIL %s:%d: ", __FILE__, __LINE__); fprintf(stderr, __VA_ARGS__); fputc('\n', stderr); } } while (0)

static void put(const char *dir, const char *name, const void *d, size_t n) {
    char p[1200]; snprintf(p, sizeof p, "%s/%s", dir, name);
    FILE *f = fopen(p, "wb");
    if (!f) { fprintf(stderr, "t_fs_archive: cannot write %s\n", p); exit(1); }
    if (n && fwrite(d, 1, n, f) != n) { fprintf(stderr, "t_fs_archive: short write %s\n", p); fclose(f); exit(1); }
    fclose(f);
}
static int rm_tree_entry(const char *p, const struct stat *st, int type, struct FTW *w) { (void)st; (void)type; (void)w; return remove(p); }
static void put32(uint8_t *p, uint32_t v) { memcpy(p, &v, 4); }
static void put64(uint8_t *p, uint64_t v) { memcpy(p, &v, 8); }

// The index: root node 0 (next 0), '/' → node 47 (next 128), 'a' → 225 ("b", file 0), 'c' → 227 ("d", file 1), 'd' → 228 (next 256), '/' → 303 (next 384), 'e' → 485
// ("f", file 2), 'g' → 487 (no characters left: the trie spells the whole path, file 3)
static size_t make_arh(uint8_t *d, uint32_t key) {
    enum { ND = 512, NS = 24 };
    int32_t dict[ND * 2]; for (int i = 0; i < ND; i++) { dict[2 * i] = -1; dict[2 * i + 1] = -1; }   // free nodes
    uint8_t strings[NS + 1] = { 0 };   // 25 bytes: 6 whole words encrypted, the last byte a plain partial word
    strings[1] = 'b'; put32(strings + 3, 0);     // "b" + ID 0 at 1
    strings[7] = 'd'; put32(strings + 9, 1);     // "d" + ID 1 at 7
    strings[13] = 'f'; put32(strings + 15, 2);   // "f" + ID 2 at 13
    put32(strings + 20, 3);                      // "" + ID 3 at 19
    dict[0] = 0; dict[1] = -1;
    dict[2 * 47] = 128; dict[2 * 47 + 1] = 0;
    dict[2 * (128 ^ 'a')] = -1; dict[2 * (128 ^ 'a') + 1] = 47;
    dict[2 * (128 ^ 'c')] = -7; dict[2 * (128 ^ 'c') + 1] = 47;
    dict[2 * (128 ^ 'd')] = 256; dict[2 * (128 ^ 'd') + 1] = 47;
    dict[2 * (256 ^ '/')] = 384; dict[2 * (256 ^ '/') + 1] = 128 ^ 'd';
    dict[2 * (384 ^ 'e')] = -13; dict[2 * (384 ^ 'e') + 1] = 256 ^ '/';
    dict[2 * (384 ^ 'g')] = -19; dict[2 * (384 ^ 'g') + 1] = 256 ^ '/';
    size_t so = ARH1_HEADER, sn = sizeof strings, no = (so + sn + 3) & ~3u, nn = sizeof dict, fo = no + nn;
    memset(d, 0, fo + 4 * ARH1_ENTRY);
    memcpy(d, "arh1", 4); put32(d + 4, (uint32_t)sn); put32(d + 8, ND); put32(d + 12, (uint32_t)so); put32(d + 16, (uint32_t)sn);
    put32(d + 20, (uint32_t)no); put32(d + 24, (uint32_t)nn); put32(d + 28, (uint32_t)fo); put32(d + 32, 4); put32(d + 36, key);
    uint32_t k = key ^ 0xF3F35353u;
    memcpy(d + so, strings, sn); for (size_t i = 0; i + 4 <= sn; i += 4) put32(d + so + i, arh1_u32(d + so + i) ^ k);
    memcpy(d + no, dict, nn); for (size_t i = 0; i < nn; i += 4) put32(d + no + i, arh1_u32(d + no + i) ^ k);
    // members: /ab at 0 (4 bytes, XBC1-wrapped: flags 2, expanded 9), /cd at 16 (4 bytes, as is), /d/ef at 20 (3 bytes, hidden flag kept), /d/g at 16 (2 bytes)
    uint8_t *e = d + fo;
    put64(e, 0); put32(e + 8, 4); put32(e + 12, 9); put32(e + 16, 2); put32(e + 20, 0);
    put64(e + 24, 16); put32(e + 32, 4); put32(e + 36, 0); put32(e + 40, 0); put32(e + 44, 1);
    put64(e + 48, 20); put32(e + 56, 3); put32(e + 60, 0); put32(e + 64, 1); put32(e + 68, 2);
    put64(e + 72, 16); put32(e + 80, 2); put32(e + 84, 0); put32(e + 88, 0); put32(e + 92, 3);
    return fo + 4 * ARH1_ENTRY;
}

static size_t read_all(const char *path, uint8_t *buf, size_t cap, int64_t *size) {
    uint64_t h = 0; size_t got = 0;
    if (h_fs_OpenFile(&h, path, MODE_READ) != RES_OK) return (size_t)-1;
    if (h_fs_GetFileSize(size, h) != RES_OK || h_fs_ReadFile(&got, h, 0, buf, cap) != RES_OK) got = (size_t)-1;
    h_fs_CloseFile(h); return got;
}

int main(void) {
    char root[] = "/tmp/t_fs_archive.XXXXXX"; if (!mkdtemp(root)) { perror("mkdtemp"); return 1; }
    char base[1100], ov1[1100], ov2[1100], ov3[1100], sub[1200];
    snprintf(base, sizeof base, "%s/base", root); snprintf(ov1, sizeof ov1, "%s/ov1", root); snprintf(ov2, sizeof ov2, "%s/ov2", root); snprintf(ov3, sizeof ov3, "%s/ov3", root);
    mkdir(base, 0755); mkdir(ov1, 0755); mkdir(ov2, 0755); mkdir(ov3, 0755);
    snprintf(sub, sizeof sub, "%s/D", ov1); mkdir(sub, 0755);
    static uint8_t arh[16384]; size_t an = make_arh(arh, 0x12345678);
    const uint8_t ard[23] = { 'x','b','c','1', 0,0,0,0,0,0,0,0,0,0,0,0, 'C','D','C','D', 'E','F','G' };
    put(base, "bf.arh", arh, an); put(base, "bf.ard", ard, sizeof ard); put(base, "loose", "base", 4);
    put(ov1, "ab", "MOD-AB-1", 8); put(sub, "EF", "mod-ef", 6); put(ov1, "nothere", "?", 1); put(ov1, "loose", "over", 4);
    put(ov2, "ab", "MOD-AB-2!", 9);
    put(ov3, "zz", "?", 1);
    put(ov2, "cd", "", 0);   // an empty file (an entry an archive tool could not unpack): left out, /cd stays the game's

    {   // 1. parser alone (including non-sequential IDs and bounds)
        arh1_t a;
        if (arh1_open(arh, an, &a)) { fprintf(stderr, "t_fs_archive: the synthetic ARH1 index does not open\n"); return 1; }
        CHECK(arh1_find(&a, "/ab") == 0 && arh1_find(&a, "/cd") == 1 && arh1_find(&a, "/d/ef") == 2 && arh1_find(&a, "/d/g") == 3, "members found: %lld %lld %lld %lld", (long long)arh1_find(&a, "/ab"), (long long)arh1_find(&a, "/cd"), (long long)arh1_find(&a, "/d/ef"), (long long)arh1_find(&a, "/d/g"));
        CHECK(arh1_find(&a, "/a") < 0 && arh1_find(&a, "/abc") < 0 && arh1_find(&a, "/xb") < 0 && arh1_find(&a, "/d") < 0 && arh1_find(&a, "/d/e") < 0 && arh1_find(&a, "/d/") < 0 && arh1_find(&a, "/d/gg") < 0 && arh1_find(&a, "") < 0, "other paths are not members");
        CHECK(arh1_entry_index(&a, arh, 2) == 2 && arh1_entry_index(&a, arh, 99) == -1, "entry index lookup");
        arh1_free(&a);
        uint8_t bad[64] = "arh2"; CHECK(arh1_open(bad, sizeof bad, &a) == -1, "not ARH1"); arh1_free(&a);
        memcpy(bad, arh, 48); put32(bad + 28, 60); CHECK(arh1_open(bad, sizeof bad, &a) == -1, "a file table past the end is refused"); arh1_free(&a);
    }

    // 2. core archive virtualization (plain, no-match overlay, multi-folder overlay with trailing slash)
    char ov_spec[2400]; snprintf(ov_spec, sizeof ov_spec, "%s/:%s/", ov1, ov2);   // trailing slashes must still match "/ab"
    CHECK(mount_impl("plain", base, 1, 0, 0, 1, NULL, NO_SYNC) == RES_OK &&
          mount_impl("mod", base, 1, 0, 0, 1, ov_spec, NO_SYNC) == RES_OK &&
          mount_impl("none", base, 1, 0, 0, 1, ov3, NO_SYNC) == RES_OK, "mount base three times");

    static uint8_t buf[32768]; int64_t size = 0;
    CHECK(read_all("plain:/bf.arh", buf, sizeof buf, &size) == an && !memcmp(buf, arh, an), "without mod folders the index is the game's");
    CHECK(read_all("none:/bf.arh", buf, sizeof buf, &size) == an && !memcmp(buf, arh, an), "mod folders with no member leave the index as it was");
    CHECK(read_all("none:/bf.ard", buf, sizeof buf, &size) == sizeof ard && size == sizeof ard, "and the archive");

    CHECK(read_all("mod:/bf.arh", buf, sizeof buf, &size) == an && size == (int64_t)an, "the index with mod files has the game's size");
    arh1_t a;
    if (arh1_open(buf, an, &a)) { fprintf(stderr, "t_fs_archive: the index with mod files is not ARH1 any more\n"); return 1; }
    uint8_t *e0 = arh1_entry(&a, buf, 0), *e1 = arh1_entry(&a, buf, 1), *e2 = arh1_entry(&a, buf, 2); uint64_t o0, o2;
    if (!e0 || !e1 || !e2) { fprintf(stderr, "t_fs_archive: the index with mod files lacks a member\n"); arh1_free(&a); return 1; }
    memcpy(&o0, e0, 8); memcpy(&o2, e2, 8);
    CHECK(o0 == 32 && arh1_u32(e0 + 8) == 8 && arh1_u32(e0 + 12) == 0 && arh1_u32(e0 + 16) == 0, "/ab: the first folder's 8 bytes at 32, stored as is (offset %llu size %u)", (unsigned long long)o0, arh1_u32(e0 + 8));
    CHECK(o2 == 48 && arh1_u32(e2 + 8) == 6 && arh1_u32(e2 + 16) == 1, "/d/ef from D/EF at 48, hidden flag kept (offset %llu)", (unsigned long long)o2);
    CHECK(!memcmp(e1, arh + a.table + ARH1_ENTRY, ARH1_ENTRY), "/cd unchanged");
    arh1_free(&a);

    CHECK(read_all("mod:/bf.ard", buf, sizeof buf, &size) == 54 && size == 54, "the archive grows to 54 bytes (%lld)", (long long)size);
    static const uint8_t pad[9] = { 0 };
    CHECK(!memcmp(buf, ard, sizeof ard) && !memcmp(buf + 23, pad, 9) && !memcmp(buf + 32, "MOD-AB-1", 8) && !memcmp(buf + 40, pad, 8) && !memcmp(buf + 48, "mod-ef", 6), "game bytes, zeros, then the mod files");
    {   // segment reads, EOF clamp, open mode, write refusal, and post-close generation rejection
        uint64_t h = 0; size_t got = 0; int64_t sz2 = 0;
        CHECK(h_fs_OpenFile(&h, "mod:/bf.ard", MODE_READ) == RES_OK && h_fs_ReadFile(&got, h, 20, buf, 16) == RES_OK && got == 16 && !memcmp(buf, "EFG", 3) && !memcmp(buf + 12, "MOD-", 4), "a read across segments");
        CHECK(h_fs_ReadFile(&got, h, 50, buf, 100) == RES_OK && got == 4 && !memcmp(buf, "d-ef", 4), "a read past the end stops there");
        CHECK(h_fs_GetFileOpenMode(h) == MODE_READ, "read-only");
        h_fs_CloseFile(h);
        CHECK(h_fs_ReadFile(&got, h, 0, buf, 4) != RES_OK && h_fs_GetFileSize(&sz2, h) != RES_OK && h_fs_GetFileOpenMode(h) == 0, "closed VF handle is rejected");
        CHECK(h_fs_OpenFile(&h, "mod:/bf.ard", MODE_WRITE) != RES_OK, "a write open is refused");
    }
    CHECK(read_all("mod:/loose", buf, sizeof buf, &size) == 4 && !memcmp(buf, "over", 4), "a loose RomFS file still comes from the overlay");

    {   // 3. symlinked mod file and whole-file override suppression
        char ovsym[1100], ovwhole[1100], target[1200], linkp[1200];
        snprintf(ovsym, sizeof ovsym, "%s/ovsym", root); mkdir(ovsym, 0755);
        snprintf(target, sizeof target, "%s/symtarget", root); put(root, "symtarget", "SYMLINK!", 8);
        snprintf(linkp, sizeof linkp, "%s/ab", ovsym); CHECK(!symlink(target, linkp), "create mod symlink");
        CHECK(mount_impl("sym", base, 1, 0, 0, 1, ovsym, NO_SYNC) == RES_OK, "mount with symlink overlay");
        CHECK(read_all("sym:/bf.ard", buf, sizeof buf, &size) == 40 && !memcmp(buf + 32, "SYMLINK!", 8), "symlinked mod file is packed into archive");

        snprintf(ovwhole, sizeof ovwhole, "%s/ovwhole", root); mkdir(ovwhole, 0755);
        put(ovwhole, "bf.arh", "WHOLE-ARH", 9); put(ovwhole, "ab", "IGNORED", 7);
        CHECK(mount_impl("whole", base, 1, 0, 0, 1, ovwhole, NO_SYNC) == RES_OK, "mount with whole-file .arh override");
        CHECK(read_all("whole:/bf.arh", buf, sizeof buf, &size) == 9 && !memcmp(buf, "WHOLE-ARH", 9), "whole-file .arh comes from overlay");
        CHECK(read_all("whole:/bf.ard", buf, sizeof buf, &size) == (int64_t)sizeof ard && !memcmp(buf, ard, sizeof ard), "partner .ard stays unvirtualized when .arh is overridden whole");
    }

    {   // 4. MountAddOnContent + DM_AOC_OVERLAY_<n>, cross-mount precedence, Unmount invalidation & open-handle survival
        char aocroot[1100], aoc1[1200];
        snprintf(aocroot, sizeof aocroot, "%s/aoc", root); mkdir(aocroot, 0755);
        snprintf(aoc1, sizeof aoc1, "%s/1", aocroot); mkdir(aoc1, 0755);
        put(aoc1, "bf.arh", arh, an); put(aoc1, "bf.ard", ard, sizeof ard);
        setenv("DM_AOC_DIR", aocroot, 1);
        setenv("DM_ROMFS_OVERLAY", ov2, 1);
        CHECK(h_fs_MountAoc("dlc", 1, NULL, 0) == RES_OK, "MountAddOnContent index 1 without DM_AOC_OVERLAY_1");
        CHECK(read_all("dlc:/bf.ard", buf, sizeof buf, &size) == 41 && !memcmp(buf + 32, "MOD-AB-2!", 9), "DM_ROMFS_OVERLAY replaces member of add-on archive (%lld bytes)", (long long)size);
        h_fs_Unmount("dlc");

        setenv("DM_AOC_OVERLAY_1", ov1, 1);
        CHECK(h_fs_MountAoc("dlc", 1, NULL, 0) == RES_OK, "remount DLC index 1 with DM_AOC_OVERLAY_1");
        uint64_t pinned = 0; size_t got = 0;
        CHECK(h_fs_OpenFile(&pinned, "dlc:/bf.ard", MODE_READ) == RES_OK, "open DLC archive handle");
        CHECK(h_fs_ReadFile(&got, pinned, 32, buf, 8) == RES_OK && got == 8 && !memcmp(buf, "MOD-AB-1", 8), "DM_AOC_OVERLAY_1 beats DM_ROMFS_OVERLAY");
        h_fs_Unmount("dlc");   // invalidates cache for dlc, but open handle stays valid until closed
        CHECK(h_fs_ReadFile(&got, pinned, 32, buf, 8) == RES_OK && got == 8 && !memcmp(buf, "MOD-AB-1", 8), "open VF handle survives Unmount via refcount");
        h_fs_CloseFile(pinned);

        unsetenv("DM_AOC_OVERLAY_1");
        CHECK(h_fs_MountAoc("dlc", 1, NULL, 0) == RES_OK, "remount DLC index 1 after clearing DM_AOC_OVERLAY_1");
        CHECK(read_all("dlc:/bf.ard", buf, sizeof buf, &size) == 41 && !memcmp(buf + 32, "MOD-AB-2!", 9), "remount after Unmount refreshes archive instead of using stale cache");
        h_fs_Unmount("dlc");
        unsetenv("DM_ROMFS_OVERLAY");
        unsetenv("DM_AOC_DIR");
    }

    {   // 5. Probe flood (>100 missing + >80 non-ARH1) must never abort and must keep caches bounded
        char flood[1100]; snprintf(flood, sizeof flood, "%s/flood", root); mkdir(flood, 0755);
        for (int i = 0; i < 85; i++) {
            char na[64], nd[64];
            snprintf(na, sizeof na, "junk%03d.arh", i); snprintf(nd, sizeof nd, "junk%03d.ard", i);
            put(flood, na, "NOT-AN-ARH1-FILE-WITH-MORE-THAN-48-BYTES-OF-PADDING-DATA", 56);
            put(flood, nd, "DATA", 4);
        }
        CHECK(mount_impl("flood", flood, 1, 0, 1, 1, ov1, NO_SYNC) == RES_OK, "mount flood directory");
        for (int i = 0; i < 110; i++) {
            char p[128]; uint64_t h = 0;
            snprintf(p, sizeof p, "flood:/missing%03d.arh", i);
            CHECK(h_fs_OpenFile(&h, p, MODE_READ) == RES_PATH_NOT_FOUND, "missing probe %d returns not found", i);
        }
        for (int i = 0; i < 85; i++) {
            char p[128]; int64_t sz = 0;
            snprintf(p, sizeof p, "flood:/junk%03d.arh", i);
            CHECK(read_all(p, buf, sizeof buf, &sz) == 56 && sz == 56, "non-ARH1 probe %d opens normally", i);
        }
        int ncache = 0, nneg = 0, nopen = 0, nmod_fds = 0;
        vf_stats(&ncache, &nneg, &nopen, &nmod_fds);
        CHECK(ncache <= VF_CACHE_MAX && nneg <= VF_NEG_MAX && nopen == 0, "after 195 probes: ncache=%d<=%d nneg=%d<=%d nopen=%d", ncache, VF_CACHE_MAX, nneg, VF_NEG_MAX, nopen);
        h_fs_Unmount("flood");
    }

    {   // 6. Cache eviction + bounded mod FD cache: 24 distinct modded archives held open simultaneously (> VF_CACHE_MAX and > VF_MOD_FD_MAX)
        enum { NARC = 24 };
        char many[1100], manyov[1100];
        snprintf(many, sizeof many, "%s/many", root); mkdir(many, 0755);
        snprintf(manyov, sizeof manyov, "%s/manyov", root); mkdir(manyov, 0755);
        for (int i = 0; i < NARC; i++) {
            char subd[1200], subov[1200], payload[16];
            snprintf(subd, sizeof subd, "%s/a%02d", many, i); mkdir(subd, 0755);
            snprintf(subov, sizeof subov, "%s/a%02d", manyov, i); mkdir(subov, 0755);
            put(subd, "bf.arh", arh, an); put(subd, "bf.ard", ard, sizeof ard);
            snprintf(payload, sizeof payload, "MOD-%04d", i);
            put(subov, "ab", payload, 8);
        }
        CHECK(mount_impl("many", many, 1, 0, 1, 1, manyov, NO_SYNC) == RES_OK, "mount 24 modded archives");
        uint64_t hs[NARC] = { 0 };
        for (int i = 0; i < NARC; i++) {
            char p[128]; snprintf(p, sizeof p, "many:/a%02d/bf.ard", i);
            CHECK(h_fs_OpenFile(&hs[i], p, MODE_READ) == RES_OK, "open archive %d", i);
        }
        int ncache = 0, nneg = 0, nopen = 0, nmod_fds = 0;
        vf_stats(&ncache, &nneg, &nopen, &nmod_fds);
        CHECK(ncache == VF_CACHE_MAX && nopen == NARC, "24 open archives bounded to %d cached entries (got ncache=%d nopen=%d)", VF_CACHE_MAX, ncache, nopen);
        for (int i = 0; i < NARC; i++) {
            char exp[16]; size_t got = 0;
            snprintf(exp, sizeof exp, "MOD-%04d", i);
            CHECK(h_fs_ReadFile(&got, hs[i], 32, buf, 8) == RES_OK && got == 8 && !memcmp(buf, exp, 8), "evicted/live handle %d reads %s", i, exp);
        }
        vf_stats(&ncache, &nneg, &nopen, &nmod_fds);
        CHECK(nmod_fds <= VF_MOD_FD_MAX, "mod FD cache stays bounded (%d <= %d)", nmod_fds, VF_MOD_FD_MAX);
        for (int i = 0; i < NARC; i++) h_fs_CloseFile(hs[i]);
        h_fs_Unmount("many");
        vf_stats(&ncache, &nneg, &nopen, &nmod_fds);
        CHECK(nopen == 0 && nmod_fds == 0, "after CloseFile + Unmount: nopen=%d nmod_fds=%d", nopen, nmod_fds);
    }

    if (nftw(root, rm_tree_entry, 16, FTW_DEPTH | FTW_PHYS)) fprintf(stderr, "t_fs_archive: %s left behind\n", root);
    if (fails) { fprintf(stderr, "t_fs_archive: %d failed\n", fails); return 1; }
    printf("t_fs_archive: ok\n");
    return 0;
}
