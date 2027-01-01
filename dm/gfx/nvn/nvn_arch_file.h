// Pipeline archive container and OS-compatibility validator (nvn_arch_file.m).
// Inspects Mach-O / universal / serializer archive files before Metal opens them (Metal's loader crashes on malformed containers rather than returning an error), collects
// the file ranges Metal reads at open time, records which stage kinds (__TEXT sections) are present, and checks LC_BUILD_VERSION against the running OS.
#pragma once
#import <Foundation/Foundation.h>
#include <stdint.h>

// Stage kinds present in an archive's Mach-O __TEXT sections. Zero (untagged or unrecognized sections) fails safe to both.
enum { ARCH_KIND_RENDER = 1, ARCH_KIND_COMPUTE = 2 };

// The ranges of an archive file that Metal reads when it opens it (arch_open) and the pipeline stage kinds present in its __TEXT sections:
// rd collects them while the container is checked; rd == NULL only checks structural validity.
typedef struct {
    uint64_t off[64], len[64];
    int n;
    uint8_t kinds;
    uint8_t os_bad;
    uint32_t bad_plat, bad_minos;
} arch_reads;

// Validated file size in bytes, or 0 if missing/malformed. A structurally valid archive for an incompatible OS still returns its size and sets rd->os_bad = 1.
uint64_t arch_file_size(NSString *path, arch_reads *rd);

// Human-readable error describing an incompatible LC_BUILD_VERSION recorded in rd (when rd->os_bad is set).
NSError *arch_os_error(const arch_reads *rd);
