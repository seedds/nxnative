// Write-protect dirty-page tracking for guest memory (nvn_dirty.c)
#pragma once
#include <stddef.h>
#include <stdint.h>

void nvn_dirty_add_range(const void *mem, size_t size);           // Register a memory pool as a tracked range (the page-fault hook and the host pre-write hook are registered when the host loads)
void nvn_dirty_stat(int *live, int *peak, int *cap);                // number of registered memory pools, peak, tracking table capacity (for the memory readout line)
void nvn_dirty_remove_range(const void *mem);                     // Pool destruction: restore protected pages to writable and mark invalid
void nvn_dirty_open(const void *addr, size_t len);                 // Make the covered protected pages writable, not counted as written, and hold off protection until nvn_dirty_close: around making a zero-copy buffer the GPU writes through
void nvn_dirty_close(void);                                        // Protect them again; those whose bytes changed meanwhile count as written
void nvn_dirty_open_stats(uint64_t *opened, uint64_t *changed);    // Cumulative: pages nvn_dirty_open opened, and those of them that changed while open
int nvn_dirty_tracked(const void *addr, size_t len);
void nvn_dirty_protect(const void *addr, size_t len);              // Set the covered pages read-only
void nvn_dirty_protect_sparse(const void *addr, size_t len);       // The same, for the pages behind a placement sparse tile or whole-uploaded sparse texture: a later write to one moves nvn_dirty_sparse_writes
uint64_t nvn_dirty_sparse_writes(void);                            // Writes so far to pages protected that way (plus shadow copy updates via nvn_dirty_note_sparse_write)
uint64_t nvn_dirty_sparse_phys_writes(void);                       // Writes so far to physical pages armed with WATCH_SPARSE (excludes shadow copy updates)
uint64_t nvn_dirty_sparse_log_now(void);                           // Current sequence number of the WATCH_SPARSE dirty-page ring
int nvn_dirty_sparse_log_take(uint64_t *cursor, uintptr_t *pages, size_t max_pages);   // Host-page-aligned physical addresses written while WATCH_SPARSE was set since *cursor; 0 = none, >0 = count, -1 = overflow/in-flight (caller falls back to full scan)
void nvn_dirty_note_sparse_write(void);                            // Record a write to sparse-backed storage that did not fault on a watched page (shadow copy update)
void nvn_dirty_protect_shadow(const void *addr, size_t len);       // The same, for physical pages behind a misaligned sparse shadow copy: a later write moves nvn_dirty_shadow_writes
uint64_t nvn_dirty_shadow_writes(void);                            // Writes so far to pages protected for shadow copies
uint64_t nvn_dirty_log_now(void);                                  // Current sequence number of the dirty-page ring
int nvn_dirty_log_take(uint64_t *cursor, uintptr_t *pages, size_t max_pages);   // Host-page-aligned addresses stamped since *cursor; 0 = none, >0 = count, -1 = overflow/in-flight (caller falls back to full scan)
uint64_t nvn_dirty_adds(void);                                     // Total tracked-range registrations so far (detects new pools / range reuse)
int nvn_dirty_add_take(uint64_t *cursor, uintptr_t (*ranges)[2], size_t max_ranges);   // Newly registered [base, end) ranges since *cursor; 0 = none, >0 = count, -1 = overflow (caller falls back to full scan)
void nvn_dirty_own_thread(void);                                   // The calling thread is the one that replays submissions
uint64_t nvn_dirty_own_writes(void);                               // CPU and GPU writes noted by the replay thread: the ones in order with what it replays
void nvn_dirty_gpu_written(uintptr_t addr, size_t len);             // Replayed or completed buffer writes bypass CPU page protection
void nvn_dirty_touch(void);                                        // Moves the generation as a write does, with no page written: whoever remembers "nothing written since" by it asks its pages again
uint64_t nvn_dirty_now(void);                                      // Current generation: take the content's stamp before nvn_dirty_protect and before reading it
uint64_t nvn_dirty_span_gen(const void *span);                     // Per-range generation for one kept handle (nvn_dirty_span): moves on stamps/retirement/reuse of that range and on nvn_dirty_touch; 0 when span is NULL
int nvn_dirty_since(const void *addr, size_t len, uint64_t stamp); // Covered pages were written after the stamp -> 1
const void *nvn_dirty_span(const void *addr, size_t len);          // The tracked range holding the span (a handle to keep; NULL = untracked)
int nvn_dirty_since_cached(const void **span, const void *addr, size_t len, uint64_t stamp);   // nvn_dirty_since keeping the last range found in *span
int nvn_dirty_since_span(const void *span, const void *addr, size_t len, uint64_t stamp);   // nvn_dirty_since through a kept handle (rechecked, scanned again only if it no longer holds the span)
// Pages of [addr, addr+len) written after the stamp that hold no byte of the ranges ex[0..nex) (a host write the caller accounts for): how many, the first one's address in *first
// (when not NULL); SIZE_MAX when the span is untracked
size_t nvn_dirty_since_except(const void *span, const void *addr, size_t len, uint64_t stamp, const uintptr_t (*ex)[2], int nex, uintptr_t *first);
void nvn_dirty_stats(uint64_t *faults, uint64_t *preps);           // Cumulative: number of page faults triggered by game writes, number of pages unprotected before host writes
void nvn_dirty_mp_stats(uint64_t *calls, uint64_t *pages, uint64_t *ns);   // Cumulative: this module's mprotect call count, pages covered, time spent
void nvn_dirty_describe(const void *addr, const void *span, char *out, size_t n);   // Diagnostic: every live range over the host page at addr (state, generation, registration; span = the caller's kept range) and the kernel's protection of it
void nvn_dirty_slot_stats(int *live, int *used_slots, uint64_t *adds_total); // Currently live slots, slot table high-water mark, total number of registrations

// Guest page punching & resurrection hooks (nvn_resurrect.m registers them at load; dirty-only unit tests leave them NULL).
void nvn_dirty_set_resurrect_hooks(int (*resurrect_page)(uintptr_t page_addr, int is_write),
                                   int (*reclaim_punch)(uintptr_t lo, size_t len));
void nvn_dirty_set_resurrect_range_hook(int (*resurrect_range)(uintptr_t page_addr, size_t npages, int is_write));
// Native read fault: only the first page is required. Return the number restored, never crossing into another texture.
enum { NVN_DIRTY_READ_WINDOW = 32 };
void nvn_dirty_set_resurrect_read_hook(int (*read_fault)(uintptr_t page_addr, size_t max_pages));
int nvn_dirty_punch_pages(uintptr_t lo, uintptr_t hi);   // Transition exclusive interior PG_PROT pages [lo, hi) -> PG_PUNCHED; returns 0 or -1
uint64_t nvn_dirty_punched_pages(void);                  // Current count of PG_PUNCHED pages across all ranges
