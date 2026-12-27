// Host-initiated guest threads (host background work that calls the game's own allocator / locks, such as the movie player's, needs a complete SDK thread context).
// Approach: on a guest thread (e.g. before guest_main enters nnMain) call the SDK's nn::os::CreateThread / StartThread directly, with a host function as the entry --
// the thread is created by the SDK, so ThreadType, thread handle and TLS slots are all in place, and the game's malloc / nn::os locks work as usual (the lock tag word holds this thread's guest handle).
// Constraints: must be called on a guest thread (SDK thread creation goes through the SVC gate); not exposed to the game.
#include "hle.h"
#include <stdatomic.h>
typedef int (*create_fn)(void *tt, void (*fn)(void *), void *arg, void *stack, size_t size, int prio);
typedef void (*tt_fn)(void *tt);
static void *need(const char *n) { void *p = guest_sym(n); if (!p) die("host guest thread: missing symbol %s", n); return p; }
// an entry shim: first register the thread as host-created (hle_thread.c dm_yield_to_core_peers does not wait for them), then run fn
typedef struct { void (*fn)(void *); void *arg; int prio; } spawn_arg;
typedef struct { _Alignas(16) uint8_t tt[0x200]; void *stack_alloc; pthread_t host_pt; int is_host_pt; void *ls; } host_thread;   // ls: lockstep's thread object (dm_thread_spawn_host)
void dm_thread_mark_host(void);
void dm_thread_register_host(int prio);
void *dm_thread_spawn_host(void *(*fn)(void *), void *arg, int prio, pthread_t *pt);
void dm_thread_host_done(void);
void dm_thread_host_join(void *ls);
// Lockstep (hle_thread.c); a test that includes this file without it runs without lockstep
#ifndef DM_THREAD_IMPL
__attribute__((weak)) void *dm_thread_spawn_host(void *(*fn)(void *), void *arg, int prio, pthread_t *pt) { (void)fn; (void)arg; (void)prio; (void)pt; return NULL; }
__attribute__((weak)) void dm_thread_host_done(void) {}
__attribute__((weak)) void dm_thread_host_join(void *ls) { (void)ls; }
#endif
static void spawn_tramp(void *p) { spawn_arg a = *(spawn_arg *)p; free(p); dm_thread_mark_host(); a.fn(a.arg); }
static void *host_pt_tramp(void *p) {
    spawn_arg a = *(spawn_arg *)p; free(p);
    if (g_is_arm32) {
        dm_thread_register_host(a.prio);
        uint32_t stk = arm32_alloc_aux(64 << 10, 16);
        arm32_thread_init(stk + (64 << 10));
    }
    a.fn(a.arg);
    dm_thread_host_done();   // lockstep: hands the turn on
    return NULL;
}
void *dm_guest_thread_spawn(void (*fn)(void *), void *arg, int prio, size_t stack_size) {
    spawn_arg *sa = malloc(sizeof *sa); if (!sa) die("host guest thread: allocation failed"); sa->fn = fn; sa->arg = arg; sa->prio = prio;
    host_thread *t = calloc(1, sizeof *t);                       // ThreadType is first, 0x1c0 bytes with headroom
    if (!t) die("host guest thread: allocation failed");
    if (g_is_arm32) {
        t->is_host_pt = 1;
        // lockstep: queued for its turn here, on the spawning thread's, with a host stack at a fixed address (dm_thread_spawn_host)
        if (!(t->ls = dm_thread_spawn_host(host_pt_tramp, sa, prio, &t->host_pt)) && pthread_create(&t->host_pt, NULL, host_pt_tramp, sa) != 0) die("host guest thread: pthread_create failed");
        return t;
    }
    fn = spawn_tramp; arg = sa;
    stack_size = (stack_size + 0xfff) & ~(size_t)0xfff;
    // CreateThread borrows this range through MapMemory. Host malloc has no
    // guest backing/state (the audio worker failed here in Tears of the Kingdom).
    // Use SDK malloc, retaining the raw pointer until DestroyThread copies back.
    t->stack_alloc = ((void *(*)(size_t))need("malloc"))(stack_size + 0xfff);
    if (!t->stack_alloc) die("host guest thread: stack allocation failed");
    void *stack = (void *)(((uintptr_t)t->stack_alloc + 0xfff) & ~(uintptr_t)0xfff);
    int rc = ((create_fn)need("_ZN2nn2os12CreateThreadEPNS0_10ThreadTypeEPFvPvES3_S3_mi"))(t->tt, fn, arg, stack, stack_size, prio);
    if (rc) die("host guest thread: CreateThread failed %#x", rc);
    ((tt_fn)need("_ZN2nn2os11StartThreadEPNS0_10ThreadTypeE"))(t->tt);
    return t;
}
void dm_guest_thread_join(void *tt) {
    host_thread *t = tt;
    if (t->is_host_pt) {
        if (t->ls) dm_thread_host_join(t->ls);   // lockstep: waits for the thread's end on the guest clock, handing the turn on
        pthread_join(t->host_pt, NULL); free(t); return; }
    ((tt_fn)need("_ZN2nn2os10WaitThreadEPNS0_10ThreadTypeE"))(tt);
    ((tt_fn)need("_ZN2nn2os13DestroyThreadEPNS0_10ThreadTypeE"))(tt);
    ((void (*)(void *))need("free"))(t->stack_alloc);
    free(t);
}
