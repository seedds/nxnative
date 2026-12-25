// Async-signal-safe fault resurrection worker for punched NvPkg guest pages.
#pragma once
#include <CoreFoundation/CoreFoundation.h>
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

void nvn_resurrect_ensure_started(void);
int nvn_resurrect_from_fault(uintptr_t page_addr, int is_write);
int nvn_resurrect_pages_from_fault(uintptr_t page_addr, size_t npages, int is_write);
void nvn_resurrect_stats(uint64_t *count, uint64_t *read_faults, uint64_t *write_faults, uint64_t *ns_total);
uint64_t nvn_resurrect_calls(void); // Worker requests. The counts in nvn_resurrect_stats are pages.

// Implemented in nvn_mtl.m (weak fallback in nvn_resurrect.m for non-Metal unit tests).
int nvn_mtl_readback_tex_sync(CFTypeRef tex_cf, uint64_t up_gen, unsigned level, unsigned layer,
                              uint32_t w, uint32_t h, uint32_t slices, size_t pitch,
                              uint32_t rows, uint32_t bh, uint8_t *dst_lin, size_t dst_bytes);

#ifdef __cplusplus
}
#endif
