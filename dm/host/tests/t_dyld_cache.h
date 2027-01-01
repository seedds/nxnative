// The dyld shared cache as the kernel maps it into this process, for the tests of memstat.m's "system" class (t_crash_diag, t_memstat). How much address space the
// cache takes depends on the OS: about 6 GB of submaps on an M2 Max with macOS 26.6, about 55 GB of span where the class was written (fd64dd0a5). So the tests take
// their floor from here, not from a constant: the top-level submaps, in bytes and in the whole MiB that dm_memstat_dump_regions writes for each region of at least
// 1 MiB, and whether dyld's own shared-cache base (TASK_DYLD_INFO) lies in one of them, which makes them the cache.
#pragma once
#include <mach-o/dyld_images.h>
#include <mach/mach.h>
#include <stdint.h>

typedef struct { uint64_t bytes, mib_rows; int base_in; } t_dyld_cache_t;

static t_dyld_cache_t t_dyld_cache(void) {
    t_dyld_cache_t c = {0, 0, 0};
    uint64_t base = 0;
    task_dyld_info_data_t di; mach_msg_type_number_t dn = TASK_DYLD_INFO_COUNT;
    if (task_info(mach_task_self(), TASK_DYLD_INFO, (task_info_t)&di, &dn) == KERN_SUCCESS && di.all_image_info_addr)
        base = ((const struct dyld_all_image_infos *)(uintptr_t)di.all_image_info_addr)->sharedCacheBaseAddress;
    for (vm_address_t a = 0;;) {
        natural_t depth = 0; vm_size_t sz = 0;
        vm_region_submap_info_data_64_t in; mach_msg_type_number_t cnt = VM_REGION_SUBMAP_INFO_COUNT_64;
        if (vm_region_recurse_64(mach_task_self(), &a, &sz, &depth, (vm_region_recurse_info_t)&in, &cnt) != KERN_SUCCESS || !sz) break;
        if (in.is_submap) {
            c.bytes += sz;
            if (sz >= (1u << 20)) c.mib_rows += sz >> 20;
            if (base && base >= a && base - a < sz) c.base_in = 1;
        }
        if (sz > UINT64_MAX - (uint64_t)a) break;
        a += sz;
    }
    return c;
}
