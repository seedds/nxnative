// The memory behind a texture buffer's 2D rows (nvn_mtl.m tbuf_as_2d) when the last row ends past the pool's buffer; used by nvn_mtl.m and tests/t_tbuf2d.m
#pragma once
#import <Metal/Metal.h>
#include <mach/mach.h>
#include <stdint.h>
#include <sys/mman.h>
#include <unistd.h>
// A buffer over the same pages as [off, end of src), followed by zero pages up to need bytes from off; *at is where off lies in it. The pages are mapped a second time, not copied, so what
// the CPU or the GPU writes to the pool is read here too. For reading only. nil when src has no page-aligned CPU mapping (private storage) or the system refuses one
static inline id<MTLBuffer> nvn_rows_alias(id<MTLDevice> dev, id<MTLBuffer> src, size_t off, size_t need, size_t *at) {
    if (!dev || !src || !need || !at || src.storageMode == MTLStorageModePrivate || off >= src.length) return nil;
    size_t pg = (size_t)getpagesize(), lo = off & ~(pg - 1), rel = off - lo;
    if (rel > SIZE_MAX - need || rel + need > SIZE_MAX - (pg - 1) || src.length - lo > SIZE_MAX - (pg - 1)) return nil;
    size_t real = (src.length - lo + pg - 1) & ~(pg - 1), len = (rel + need + pg - 1) & ~(pg - 1);
    uintptr_t from = (uintptr_t)src.contents;
    if (!from || from % pg) return nil;
    if (real > len) real = len;
    vm_address_t base = 0, to; vm_prot_t cur = 0, max = 0;
    if (vm_allocate(mach_task_self(), &base, len, VM_FLAGS_ANYWHERE) != KERN_SUCCESS) return nil;
    to = base;
    id<MTLBuffer> b = nil;
    // Writable, as the pool's own pages may be write-protected by the dirty tracker, which this mapping leaves alone
    if (vm_remap(mach_task_self(), &to, real, 0, VM_FLAGS_FIXED | VM_FLAGS_OVERWRITE, mach_task_self(), (vm_address_t)(from + lo), FALSE, &cur, &max, VM_INHERIT_NONE) == KERN_SUCCESS
        && !mprotect((void *)base, len, PROT_READ | PROT_WRITE))
        b = [dev newBufferWithBytesNoCopy:(void *)base length:len options:src.resourceOptions deallocator:^(void *p, NSUInteger n) { vm_deallocate(mach_task_self(), (vm_address_t)p, n); }];
    if (!b) { vm_deallocate(mach_task_self(), base, len); return nil; }
    *at = rel;
    return b;
}
