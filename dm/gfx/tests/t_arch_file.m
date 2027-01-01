// Standalone unit test for nvn_arch_file.m (linked without nvn_mtl.m or Metal).
// Covers container validation (single Mach-O, FAT_MAGIC, FAT_MAGIC_64, serializer 0xcbfebabe + MTLB),
// read-range and __TEXT stage-kind extraction, malformed/truncated rejections, and LC_BUILD_VERSION OS rules.
#import "../nvn/nvn_arch_file.h"
#include <fcntl.h>
#include <libkern/OSByteOrder.h>
#include <mach-o/fat.h>
#include <mach-o/loader.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

static int checks, failed;
#define CHECK(label, cond) do { checks++; if (!(cond)) { failed++; fprintf(stderr, "FAIL: %s (line %d)\n", label, __LINE__); } } while (0)

static uint32_t pack_ver(NSInteger maj, NSInteger min, NSInteger pat) {
    return ((uint32_t)maj << 16) | ((uint32_t)MIN(MAX(min, 0), 255) << 8) | (uint32_t)MIN(MAX(pat, 0), 255);
}

static NSData *make_macho_slice(uint32_t platform, uint32_t minos, int with_bv, int with_note,
                                const char *sect1, const char *sect2, int with_air_data) {
    NSMutableData *cmds = [NSMutableData data];
    uint32_t ncmds = 0;

    if (with_note) {
        struct note_command note = {0};
        note.cmd = LC_NOTE;
        note.cmdsize = sizeof note;
        memcpy(note.data_owner, "AIR_PIPELINE", sizeof "AIR_PIPELINE");
        note.size = 1;
        [cmds appendBytes:&note length:sizeof note];
        ncmds++;
    }
    if (with_bv) {
        struct build_version_command bv = {0};
        bv.cmd = LC_BUILD_VERSION;
        bv.cmdsize = sizeof bv;
        bv.platform = platform;
        bv.minos = minos;
        [cmds appendBytes:&bv length:sizeof bv];
        ncmds++;
    }

    uint32_t nsects = (sect1 != NULL) + (sect2 != NULL);
    uint64_t text_seg_pos = 0, air_seg_pos = 0;
    if (nsects) {
        text_seg_pos = cmds.length;
        struct segment_command_64 seg = {0};
        seg.cmd = LC_SEGMENT_64;
        seg.cmdsize = (uint32_t)(sizeof seg + nsects * sizeof(struct section_64));
        strncpy(seg.segname, "__TEXT", sizeof seg.segname);
        seg.nsects = nsects;
        [cmds appendBytes:&seg length:sizeof seg];
        const char *names[2] = {sect1, sect2};
        for (int i = 0; i < 2; i++) {
            if (!names[i]) continue;
            struct section_64 sc = {0};
            strncpy(sc.sectname, names[i], sizeof sc.sectname);
            strncpy(sc.segname, "__TEXT", sizeof sc.segname);
            sc.size = 32;
            [cmds appendBytes:&sc length:sizeof sc];
        }
        ncmds++;
    }
    if (with_air_data) {
        air_seg_pos = cmds.length;
        struct segment_command_64 seg = {0};
        seg.cmd = LC_SEGMENT_64;
        seg.cmdsize = sizeof seg;
        strncpy(seg.segname, "__AIR_DATA", sizeof seg.segname);
        seg.filesize = 64;
        [cmds appendBytes:&seg length:sizeof seg];
        ncmds++;
    }

    uint32_t payload_off = (uint32_t)(sizeof(struct mach_header_64) + cmds.length);
    uint8_t *cb = cmds.mutableBytes;
    if (with_note) {
        struct note_command *note = (struct note_command *)cb;
        note->offset = payload_off;
    }
    uint32_t cur = payload_off + 16;
    if (nsects) {
        struct segment_command_64 *seg = (struct segment_command_64 *)(cb + text_seg_pos);
        seg->fileoff = cur;
        seg->filesize = nsects * 32;
        struct section_64 *sc = (struct section_64 *)(seg + 1);
        for (uint32_t i = 0; i < nsects; i++) {
            sc[i].offset = cur + i * 32;
        }
        cur += nsects * 32;
    }
    if (with_air_data) {
        struct segment_command_64 *seg = (struct segment_command_64 *)(cb + air_seg_pos);
        seg->fileoff = cur;
        cur += 64;
    }

    struct mach_header_64 h = {0};
    h.magic = MH_MAGIC_64;
    h.filetype = MH_GPU_EXECUTE;
    h.ncmds = ncmds;
    h.sizeofcmds = (uint32_t)cmds.length;

    NSMutableData *out = [NSMutableData dataWithCapacity:cur];
    [out appendBytes:&h length:sizeof h];
    [out appendData:cmds];
    if (out.length < cur) [out increaseLengthBy:cur - out.length];
    return out;
}

static NSString *write_file(NSString *dir, NSString *name, NSData *data) {
    NSString *p = [dir stringByAppendingPathComponent:name];
    if (![data writeToFile:p atomically:YES]) abort();
    return p;
}

static NSData *make_fat(uint32_t magic_host, NSArray<NSData *> *slices, int wide) {
    uint32_t n = (uint32_t)slices.count;
    struct fat_header fh = {.magic = OSSwapHostToBigInt32(magic_host), .nfat_arch = OSSwapHostToBigInt32(n)};
    uint64_t ent = wide ? sizeof(struct fat_arch_64) : sizeof(struct fat_arch);
    uint64_t off = sizeof fh + (uint64_t)n * ent;
    NSMutableData *out = [NSMutableData data];
    [out appendBytes:&fh length:sizeof fh];
    for (NSData *s in slices) {
        if (wide) {
            struct fat_arch_64 a = {.offset = OSSwapHostToBigInt64(off), .size = OSSwapHostToBigInt64(s.length)};
            [out appendBytes:&a length:sizeof a];
        } else {
            struct fat_arch a = {.offset = OSSwapHostToBigInt32((uint32_t)off), .size = OSSwapHostToBigInt32((uint32_t)s.length)};
            [out appendBytes:&a length:sizeof a];
        }
        off += s.length;
    }
    for (NSData *s in slices) [out appendData:s];
    return out;
}

static NSData *make_mtlb(int corrupt_section) {
    uint64_t lib[11] = {0};
    uint32_t magic = 0x424c544d;   // MTLB
    memcpy(&lib[0], &magic, sizeof magic);
    uint64_t total = sizeof lib + 32;
    lib[2] = total;
    for (int j = 3; j < 11; j += 2) {
        lib[j] = sizeof lib;
        lib[j + 1] = corrupt_section ? 64 : 16;
    }
    NSMutableData *d = [NSMutableData dataWithLength:total];
    memcpy(d.mutableBytes, lib, sizeof lib);
    return d;
}

int main(void) { @autoreleasepool {
    char tmp[] = "/tmp/t_arch_file.XXXXXX";
    if (!mkdtemp(tmp)) abort();
    NSString *root = @(tmp);

    // 1. Missing, directory, empty, bad-magic, and missing-AIR_PIPELINE files all return 0.
    CHECK("missing file returns 0", arch_file_size([root stringByAppendingPathComponent:@"missing.mtl4a"], NULL) == 0);
    CHECK("directory returns 0", arch_file_size(root, NULL) == 0);
    CHECK("empty file returns 0", arch_file_size(write_file(root, @"empty.mtl4a", [NSData data]), NULL) == 0);
    CHECK("garbage magic returns 0", arch_file_size(write_file(root, @"junk.mtl4a", [@"not a macho file at all" dataUsingEncoding:NSUTF8StringEncoding]), NULL) == 0);
    NSData *no_note = make_macho_slice(0, 0, 0, 0, "__vertex", NULL, 0);
    CHECK("Mach-O without AIR_PIPELINE note returns 0", arch_file_size(write_file(root, @"nonote.mtl4a", no_note), NULL) == 0);

    // 2. Valid single Mach-O: NULL metadata, render+compute stage kinds, and __metallib + __AIR_DATA read ranges.
    NSData *render_d = make_macho_slice(0, 0, 0, 1, "__vertex", "__metallib", 1);
    NSString *render_p = write_file(root, @"render.mtl4a", render_d);
    CHECK("valid render Mach-O with rd == NULL returns exact size", arch_file_size(render_p, NULL) == render_d.length);
    arch_reads rd = {0};
    CHECK("valid render Mach-O populates kinds and read ranges",
          arch_file_size(render_p, &rd) == render_d.length && rd.kinds == ARCH_KIND_RENDER && !rd.os_bad && rd.n == 2 && rd.len[0] == 32 && rd.len[1] == 64);

    NSData *comp_d = make_macho_slice(0, 0, 0, 1, "__compute", NULL, 0);
    memset(&rd, 0, sizeof rd);
    CHECK("compute-only Mach-O sets ARCH_KIND_COMPUTE only",
          arch_file_size(write_file(root, @"comp.mtl4a", comp_d), &rd) == comp_d.length && rd.kinds == ARCH_KIND_COMPUTE && rd.n == 0);

    NSData *mesh_d = make_macho_slice(0, 0, 0, 1, "__mesh", "__compute", 0);
    memset(&rd, 0, sizeof rd);
    CHECK("mesh + compute Mach-O sets both stage kinds",
          arch_file_size(write_file(root, @"mesh.mtl4a", mesh_d), &rd) == mesh_d.length && rd.kinds == (ARCH_KIND_RENDER | ARCH_KIND_COMPUTE));

    // 3. Universal FAT_MAGIC_64 and serializer 0xcbfebabe (with valid and malformed MTLB slices).
    NSData *fat64 = make_fat(FAT_MAGIC_64, @[render_d, comp_d], 1);
    memset(&rd, 0, sizeof rd);
    CHECK("FAT_MAGIC_64 combines stage kinds across slices",
          arch_file_size(write_file(root, @"fat64.mtl4a", fat64), &rd) == fat64.length && rd.kinds == (ARCH_KIND_RENDER | ARCH_KIND_COMPUTE) && !rd.os_bad);

    NSData *ser_ok = make_fat(0xcbfebabe, @[make_mtlb(0), render_d], 0);
    memset(&rd, 0, sizeof rd);
    CHECK("0xcbfebabe serializer wrapper with valid MTLB + GPU slice succeeds",
          arch_file_size(write_file(root, @"ser_ok.mtl4a", ser_ok), &rd) == ser_ok.length && rd.kinds == ARCH_KIND_RENDER && !rd.os_bad);

    NSData *ser_bad_mtlb = make_fat(0xcbfebabe, @[make_mtlb(1), render_d], 0);
    CHECK("0xcbfebabe wrapper with out-of-bounds MTLB section returns 0",
          arch_file_size(write_file(root, @"ser_bad.mtl4a", ser_bad_mtlb), NULL) == 0);

    NSData *mtlb_only = make_fat(0xcbfebabe, @[make_mtlb(0)], 0);
    CHECK("0xcbfebabe wrapper with no GPU slice returns 0",
          arch_file_size(write_file(root, @"mtlb_only.mtl4a", mtlb_only), NULL) == 0);

    // 4. LC_BUILD_VERSION OS compatibility rules and arch_os_error formatting.
    NSOperatingSystemVersion os = NSProcessInfo.processInfo.operatingSystemVersion;
    const uint32_t host_plat = PLATFORM_MACOS;
    NSData *ok0 = make_macho_slice(host_plat, pack_ver(os.majorVersion, 0, 0), 1, 1, NULL, NULL, 0);
    NSData *ok_exact = make_macho_slice(host_plat, pack_ver(os.majorVersion, os.minorVersion, os.patchVersion), 1, 1, NULL, NULL, 0);
    NSData *bad_old = make_macho_slice(host_plat, pack_ver(os.majorVersion - 1, 0, 0), 1, 1, NULL, NULL, 0);
    NSData *bad_new = make_macho_slice(host_plat, pack_ver(os.majorVersion + 1, 0, 0), 1, 1, NULL, NULL, 0);
    NSData *bad_min = make_macho_slice(host_plat, pack_ver(os.majorVersion, os.minorVersion + 1, 0), 1, 1, NULL, NULL, 0);
    NSData *bad_pat = make_macho_slice(host_plat, pack_ver(os.majorVersion, os.minorVersion, os.patchVersion + 1), 1, 1, NULL, NULL, 0);
    NSData *bad_plat = make_macho_slice(PLATFORM_IOS, pack_ver(os.majorVersion, 0, 0), 1, 1, NULL, NULL, 0);

    memset(&rd, 0, sizeof rd);
    CHECK("OS major.0.0 is compatible", arch_file_size(write_file(root, @"ok0.mtl4a", ok0), &rd) == ok0.length && !rd.os_bad);
    memset(&rd, 0, sizeof rd);
    CHECK("OS exact version is compatible", arch_file_size(write_file(root, @"ok_exact.mtl4a", ok_exact), &rd) == ok_exact.length && !rd.os_bad);
    memset(&rd, 0, sizeof rd);
    CHECK("older major keeps size and sets os_bad", arch_file_size(write_file(root, @"bad_old.mtl4a", bad_old), &rd) == bad_old.length && rd.os_bad);
    memset(&rd, 0, sizeof rd);
    CHECK("newer major keeps size and sets os_bad", arch_file_size(write_file(root, @"bad_new.mtl4a", bad_new), &rd) == bad_new.length && rd.os_bad);
    NSError *err = arch_os_error(&rd);
    CHECK("arch_os_error describes incompatible deployment target",
          err != nil && [err.domain isEqualToString:@"dm.nvn.pso"] && [err.localizedDescription containsString:@"not compatible with current OS"]);
    if (os.minorVersion < 255) {
        memset(&rd, 0, sizeof rd);
        CHECK("newer minor sets os_bad", arch_file_size(write_file(root, @"bad_min.mtl4a", bad_min), &rd) == bad_min.length && rd.os_bad);
    }
    if (os.patchVersion < 255) {
        memset(&rd, 0, sizeof rd);
        CHECK("newer patch sets os_bad", arch_file_size(write_file(root, @"bad_pat.mtl4a", bad_pat), &rd) == bad_pat.length && rd.os_bad);
    }
    memset(&rd, 0, sizeof rd);
    CHECK("wrong platform (iOS) sets os_bad", arch_file_size(write_file(root, @"bad_plat.mtl4a", bad_plat), &rd) == bad_plat.length && rd.os_bad && rd.bad_plat == PLATFORM_IOS);

    NSData *fat_mix = make_fat(FAT_MAGIC, @[bad_new, ok0], 0);
    memset(&rd, 0, sizeof rd);
    CHECK("fat archive with one compatible slice stays compatible", arch_file_size(write_file(root, @"fat_mix.mtl4a", fat_mix), &rd) == fat_mix.length && !rd.os_bad);

    NSData *fat_bad = make_fat(FAT_MAGIC, @[bad_new, bad_plat], 0);
    memset(&rd, 0, sizeof rd);
    CHECK("fat archive with all incompatible slices sets os_bad", arch_file_size(write_file(root, @"fat_bad.mtl4a", fat_bad), &rd) == fat_bad.length && rd.os_bad);

    [NSFileManager.defaultManager removeItemAtPath:root error:nil];
    printf("t_arch_file: %d checks, %d failed\n", checks, failed);
    return failed != 0;
} }
