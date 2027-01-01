// Pipeline archive container and OS-compatibility validator: nvn_arch_file.h documents the contract.
// Pure Foundation + Mach-O/POSIX: no Metal device, locks, or renderer state.
#import "nvn_arch_file.h"
#include <TargetConditionals.h>
#include <fcntl.h>
#include <libkern/OSByteOrder.h>
#include <mach-o/fat.h>
#include <mach-o/loader.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

static void arch_reads_add(arch_reads *rd, uint64_t off, uint64_t len) {
    if (rd && len && rd->n < 64) {
        rd->off[rd->n] = off;
        rd->len[rd->n++] = len;
    }
}

// Metal opens a pipeline archive only when a GPU slice's LC_BUILD_VERSION matches the running platform and OS major version, with minos <= running OS version (verified on macOS 27.3.1:
// 27.0/27.2/27.3 open; 26.0, 27.3.2 and 27.4 fail with "deployment target ... is not compatible with current OS"; iPadOS 26.7 refuses 27.0 archives, issue #3561).
static int arch_os_match(uint32_t platform, uint32_t minos) {
    NSOperatingSystemVersion os = NSProcessInfo.processInfo.operatingSystemVersion;
    if (os.majorVersion <= 0) return 1;
#if TARGET_OS_IPHONE && !TARGET_OS_SIMULATOR
    if (NSProcessInfo.processInfo.isiOSAppOnMac) return 1;
    const uint32_t host_plat = PLATFORM_IOS;
#elif TARGET_OS_SIMULATOR
    const uint32_t host_plat = PLATFORM_IOSSIMULATOR;
#else
    const uint32_t host_plat = PLATFORM_MACOS;
#endif
    if (platform && platform != host_plat) return 0;
    if (!minos) return 1;
    uint32_t os_maj = (uint32_t)os.majorVersion;
    uint32_t os_min = os.minorVersion < 0 ? 0 : (uint32_t)MIN(os.minorVersion, 255);
    uint32_t os_pat = os.patchVersion < 0 ? 0 : (uint32_t)MIN(os.patchVersion, 255);
    uint32_t os_ver = (os_maj << 16) | (os_min << 8) | os_pat;
    return (minos >> 16) == os_maj && minos <= os_ver;
}

NSError *arch_os_error(const arch_reads *rd) {
    const char *pn = rd->bad_plat == PLATFORM_IOS ? "iOS" : rd->bad_plat == PLATFORM_MACOS ? "macOS" : "platform";
    NSOperatingSystemVersion os = NSProcessInfo.processInfo.operatingSystemVersion;
    NSString *msg = [NSString stringWithFormat:@"deployment target %s %u.%u.%u in archive is not compatible with current OS %ld.%ld.%ld",
                     pn, rd->bad_minos >> 16, (rd->bad_minos >> 8) & 0xff, rd->bad_minos & 0xff,
                     (long)os.majorVersion, (long)os.minorVersion, (long)os.patchVersion];
    return [NSError errorWithDomain:@"dm.nvn.pso" code:1 userInfo:@{NSLocalizedDescriptionKey: msg}];
}

// Metal's loader crashes on malformed containers rather than returning an error. Check the GPU image's load commands and referenced file ranges, including every slice of a
// universal archive, before giving it to Metal. Also records whether the slice's LC_BUILD_VERSION matches the running OS (slices with no LC_BUILD_VERSION stay compatible).
static int arch_macho_ok(int fd, uint64_t off, uint64_t size, arch_reads *rd, int *slice_os_ok) {
    struct mach_header_64 h;
    if (size < sizeof h || pread(fd, &h, sizeof h, (off_t)off) != sizeof h || h.magic != MH_MAGIC_64 || h.filetype != MH_GPU_EXECUTE ||
        !h.ncmds || h.sizeofcmds > size - sizeof h || h.ncmds > h.sizeofcmds / sizeof(struct load_command)) return 0;
    uint64_t pos = sizeof h, end = pos + h.sizeofcmds; int pipeline = 0, os_ok = 1;
    for (uint32_t i = 0; i < h.ncmds; i++) {
        struct load_command lc;
        if (end - pos < sizeof lc || pread(fd, &lc, sizeof lc, (off_t)(off + pos)) != sizeof lc || lc.cmdsize < sizeof lc || lc.cmdsize > end - pos) return 0;
        if (lc.cmd == LC_SEGMENT_64) {
            struct segment_command_64 s;
            if (lc.cmdsize < sizeof s || pread(fd, &s, sizeof s, (off_t)(off + pos)) != sizeof s || s.fileoff > size || s.filesize > size - s.fileoff ||
                s.nsects > (lc.cmdsize - sizeof s) / sizeof(struct section_64)) return 0;
            // what the open reads: every segment but __TEXT (the pipelines' records, __AIR_DATA), and in __TEXT the libraries (__metallib); the GPU code is read when a pipeline is taken
            if (strncmp(s.segname, "__TEXT", sizeof s.segname)) arch_reads_add(rd, off + s.fileoff, s.filesize);
            else for (uint32_t j = 0; rd && j < s.nsects; j++) {
                struct section_64 sc;
                if (pread(fd, &sc, sizeof sc, (off_t)(off + pos + sizeof s + j * sizeof sc)) != sizeof sc) return 0;
                if (!strncmp(sc.sectname, "__metallib", sizeof sc.sectname) && sc.offset <= size && sc.size <= size - sc.offset) arch_reads_add(rd, off + sc.offset, sc.size);
                else if (sc.size) {
                    if (!strncmp(sc.sectname, "__compute", sizeof sc.sectname)) rd->kinds |= ARCH_KIND_COMPUTE;
                    else if (!strncmp(sc.sectname, "__vertex", sizeof sc.sectname) || !strncmp(sc.sectname, "__fragment", sizeof sc.sectname) ||
                             !strncmp(sc.sectname, "__mesh", sizeof sc.sectname) || !strncmp(sc.sectname, "__object", sizeof sc.sectname)) rd->kinds |= ARCH_KIND_RENDER;
                }
            }
        } else if (lc.cmd == LC_NOTE) {
            struct note_command n;
            if (lc.cmdsize < sizeof n || pread(fd, &n, sizeof n, (off_t)(off + pos)) != sizeof n || n.offset > size || n.size > size - n.offset) return 0;
            if (n.size && !memcmp(n.data_owner, "AIR_PIPELINE", sizeof "AIR_PIPELINE")) pipeline = 1;
        } else if (lc.cmd == LC_BUILD_VERSION) {
            struct build_version_command bv;
            if (lc.cmdsize < sizeof bv || pread(fd, &bv, sizeof bv, (off_t)(off + pos)) != sizeof bv) return 0;
            if (!arch_os_match(bv.platform, bv.minos)) {
                os_ok = 0;
                if (rd && !rd->bad_plat && !rd->bad_minos) { rd->bad_plat = bv.platform; rd->bad_minos = bv.minos; }
            }
        }
        pos += lc.cmdsize;
    }
    if (slice_os_ok) *slice_os_ok = os_ok;
    return pos == end && pipeline;
}

static int arch_container_ok(int fd, uint64_t size, arch_reads *rd) {
    struct fat_header h;
    if (size < sizeof h || pread(fd, &h, sizeof h, 0) != sizeof h) return 0;
    if (h.magic == MH_MAGIC_64) {
        int os_ok = 1;
        if (!arch_macho_ok(fd, 0, size, rd, &os_ok)) return 0;
        if (!os_ok && rd) rd->os_bad = 1;
        return 1;
    }
    // The serializer's 0xcbfebabe wrapper uses fat_arch entries and includes a Metal library slice beside the GPU images.
    int metal = h.magic == OSSwapBigToHostInt32(0xcbfebabe), wide = h.magic == OSSwapBigToHostInt32(FAT_MAGIC_64);
    if (!metal && !wide && h.magic != OSSwapBigToHostInt32(FAT_MAGIC)) return 0;
    uint32_t n = OSSwapBigToHostInt32(h.nfat_arch); uint64_t ent = wide ? sizeof(struct fat_arch_64) : sizeof(struct fat_arch);
    if (!n || n > (size - sizeof h) / ent) return 0;
    uint64_t table = sizeof h + n * ent; int gpu = 0, any_os_ok = 0;
    for (uint32_t i = 0; i < n; i++) {
        uint64_t off, len;
        if (wide) {
            struct fat_arch_64 a; if (pread(fd, &a, sizeof a, (off_t)(sizeof h + i * ent)) != sizeof a) return 0;
            off = OSSwapBigToHostInt64(a.offset); len = OSSwapBigToHostInt64(a.size);
        } else {
            struct fat_arch a; if (pread(fd, &a, sizeof a, (off_t)(sizeof h + i * ent)) != sizeof a) return 0;
            off = OSSwapBigToHostInt32(a.offset); len = OSSwapBigToHostInt32(a.size);
        }
        if (off < table || off > size || len > size - off) return 0;
        uint32_t magic;
        if (len < sizeof magic || pread(fd, &magic, sizeof magic, (off_t)off) != sizeof magic) return 0;
        if (metal && magic == 0x424c544d) {   // MTLB: its header declares the full slice length and four section ranges
            uint64_t lib[11];
            if (len < sizeof lib || pread(fd, lib, sizeof lib, (off_t)off) != sizeof lib || lib[2] != len) return 0;
            for (int j = 3; j < 11; j += 2) if (lib[j] > len || lib[j + 1] > len - lib[j]) return 0;
        } else {
            int os_ok = 1;
            if (!arch_macho_ok(fd, off, len, rd, &os_ok)) return 0;
            gpu = 1; if (os_ok) any_os_ok = 1;
        }
    }
    if (gpu && !any_os_ok && rd) rd->os_bad = 1;
    return gpu;
}

uint64_t arch_file_size(NSString *path, arch_reads *rd) {   // validated file size, or 0; rd: what the open reads, or NULL
    int fd = open(path.fileSystemRepresentation, O_RDONLY); if (fd < 0) return 0;
    struct stat st; int ok = !fstat(fd, &st) && S_ISREG(st.st_mode) && st.st_size > 0 && arch_container_ok(fd, (uint64_t)st.st_size, rd);
    close(fd); return ok ? (uint64_t)st.st_size : 0;
}
