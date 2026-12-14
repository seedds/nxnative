// The session's end without the process's (dm_host_end, hle_lifecycle.c; a game framework's dm_game_end): after the graceful exit's order, this image is made dormant so the app
// that loaded it goes on, and a later session runs from another copy of the framework (another image, with its own statics). Nothing here starts the engine again.
// The image never runs again: every guest thread is paused as SetThreadActivity pauses it, with no resume (dm_threads_park); every subsystem that started a thread, timer,
// observer, device or socket stops it (dm_end_on); then every thread still running code of this image is suspended by Mach at a safe point (below) and stays so; the signal
// actions it installed go back to those it found (dm_sigaction_keep), and what holds memory is given back (DM_END_RELEASE: the graphics' buffers over guest memory, the GPU's
// allocations, pipelines, shaders and command memory; DM_END_UNMAP: the pools' storage outside guest memory, the modules' images; then guest memory). What stays: the image's
// code and statics, the suspended threads' stacks and thread-local storage, and what the graphics layer's caches still name in malloc (a session's state is not owned by one
// object that could let it all go); malloc keeps pages that freed blocks share with live ones.
// Callbacks into the image (blocks, timers, notifications, atexit) return at once from the start of the quiesce on (dm_dormant).
// A thread is suspended only where it cannot hold a lock another image or the app needs: stopped in a system call (its pc just past `svc #0x80`), with every frame of its
// stack in this image, in guest code, or in the system libraries that hold no process-wide lock across a wait (the kernel's, pthread's and the platform's; sleep calls of
// libc; libdispatch where this image's code waits in it (a semaphore, a group, dispatch_sync, dispatch_once), or where it calls this image's block on a root queue or a
// queue not the system's, holding only that queue meanwhile). Malloc, stdio, dyld, Objective-C and every other framework take locks the app and the next
// image share, and a thread frozen inside one would hang them. Suspension, not a wait, is what makes it safe to unmap guest memory under the guest threads' stacks.
#include "dm.h"
#include "hle.h"
#include <dispatch/dispatch.h>
#include <dlfcn.h>
#include <mach/mach.h>
#include <pthread.h>
#include <signal.h>
#include <stdatomic.h>
#include <string.h>
#include <unistd.h>

pthread_t pthread_main_thread_np(void);   // libpthread; pthread.h declares it only for the full Darwin C level

static _Atomic int g_dormant;
int dm_dormant(void) { return atomic_load_explicit(&g_dormant, memory_order_acquire); }

// ---- stops registered by the subsystems ----
enum { END_MAX = 96 };
static struct { const char *what; void (*fn)(void); int stage; } g_end[END_MAX];
static int g_nend;
static pthread_mutex_t g_end_mu = PTHREAD_MUTEX_INITIALIZER;
void dm_end_on(int stage, const char *what, void (*fn)(void)) {
    pthread_mutex_lock(&g_end_mu);
    int dup = 0;
    for (int i = 0; i < g_nend; i++) if (g_end[i].fn == fn) dup = 1;
    if (!dup && g_nend < END_MAX) g_end[g_nend++] = (typeof(g_end[0])){what, fn, stage};
    else if (!dup) LOG("[RED] the end: no room to register the stop of %s; the end falls back to exiting if it keeps running", what);
    pthread_mutex_unlock(&g_end_mu);
}
void dm_memstat_log(const char *when);   // memstat.m
int dm_end_check_seconds(void);
static void end_run(int stage) {   // in reverse order of registration, as atexit
    pthread_mutex_lock(&g_end_mu); int n = g_nend; pthread_mutex_unlock(&g_end_mu);
    for (int i = n - 1; i >= 0; i--) {
        if (g_end[i].stage != stage) continue;
        uint64_t t0 = now_ns();
        g_end[i].fn();
        uint64_t ms = (now_ns() - t0) / 1000000;
        if (ms >= 50) LOG("the end: stopping %s took %llu ms", g_end[i].what, (unsigned long long)ms);
        if (stage >= DM_END_RELEASE && dm_end_check_seconds()) { char w[128]; snprintf(w, sizeof w, "after %s", g_end[i].what); dm_memstat_log(w); }   // the Mac's check: each piece's share
    }
}

// ---- signal actions put back ----
static struct { int sig; struct sigaction old; } g_sig[32];
static int g_nsig;
static pthread_mutex_t g_sig_mu = PTHREAD_MUTEX_INITIALIZER;
int dm_sigaction_keep(int sig, const struct sigaction *sa) {
    struct sigaction old;
    int rc = sigaction(sig, sa, &old);
    if (rc) return rc;
    pthread_mutex_lock(&g_sig_mu);
    int seen = 0;
    for (int i = 0; i < g_nsig; i++) if (g_sig[i].sig == sig) seen = 1;
    if (!seen && g_nsig < (int)(sizeof g_sig / sizeof *g_sig)) { g_sig[g_nsig].sig = sig; g_sig[g_nsig].old = old; g_nsig++; }
    pthread_mutex_unlock(&g_sig_mu);
    return 0;
}
static void signals_restore(void) {
    pthread_mutex_lock(&g_sig_mu);
    for (int i = g_nsig - 1; i >= 0; i--) sigaction(g_sig[i].sig, &g_sig[i].old, NULL);
    g_nsig = 0;
    pthread_mutex_unlock(&g_sig_mu);
    alarm(0);   // DM_WATCH's alarm (crash.c): SIGALRM's action is the default again, which would end the process
}

// ---- safe-point suspension ----
static const void *g_image;   // this image's Mach header
static const void *image_base(void) {
    if (!g_image) { Dl_info i; if (dladdr((const void *)image_base, &i)) g_image = i.dli_fbase; }
    return g_image;
}
static uintptr_t strip_pac(uintptr_t p) {
#if defined(__aarch64__)
    register uintptr_t x30 __asm__("x30") = p;
    __asm__("hint #7" : "+r"(x30));   // xpaclri: a no-op without pointer authentication
    return x30;
#else
    return p;
#endif
}
static int read_mem(uintptr_t a, void *out, size_t bytes) {   // without a fault where nothing is mapped
    vm_size_t got = 0;
    return vm_read_overwrite(mach_task_self(), (vm_address_t)a, bytes, (vm_address_t)out, &got) == KERN_SUCCESS && got == bytes;
}
static const char *base_name(const char *path) { const char *s = path ? strrchr(path, '/') : NULL; return s ? s + 1 : path ? path : "?"; }
static int on_open_queue(mach_port_t th) {   // a root queue, or one of this image's (or the app's): libdispatch holds only that queue while it calls the block, never a system one
    thread_identifier_info_data_t id; mach_msg_type_number_t n = THREAD_IDENTIFIER_INFO_COUNT;
    if (thread_info(th, THREAD_IDENTIFIER_INFO, (thread_info_t)&id, &n) != KERN_SUCCESS || !id.dispatch_qaddr) return 0;
    uint64_t q = 0;
    if (!read_mem((uintptr_t)id.dispatch_qaddr, &q, sizeof q) || !q) return 0;
    const char *label = dispatch_queue_get_label((dispatch_queue_t)(uintptr_t)q);
    return label && (!strncmp(label, "com.apple.root.", 15) || strncmp(label, "com.apple.", 10));
}
enum { F_OURS = 1, F_SYSTEM = 0, F_LOCKS = -1, F_UNKNOWN = 2 };
typedef struct { int ours, locks, root; const char *lock_lib, *lock_sym, *our_sym; } walk_t;   // root: on a root queue or one not the system's
static int frame_kind(uintptr_t pc, walk_t *w, int inner) {   // inner: below this image's innermost frame (what its code called)
    if (module_of((const void *)pc)) return F_OURS;   // guest code
    Dl_info i;
    if (!dladdr((const void *)pc, &i) || !i.dli_fbase) return F_UNKNOWN;
    if (i.dli_fbase == image_base()) { if (!w->our_sym) w->our_sym = i.dli_sname; return F_OURS; }
    const char *lib = base_name(i.dli_fname);
    if (!strcmp(lib, "libsystem_kernel.dylib") || !strcmp(lib, "libsystem_pthread.dylib") || !strcmp(lib, "libsystem_platform.dylib")) return F_SYSTEM;
    if (!strcmp(lib, "libsystem_c.dylib") && i.dli_sname && (!strcmp(i.dli_sname, "nanosleep") || !strcmp(i.dli_sname, "usleep") || !strcmp(i.dli_sname, "sleep") || !strcmp(i.dli_sname, "pause")))
        return F_SYSTEM;
    if (!strcmp(lib, "libdispatch.dylib") && (inner || w->root)) return F_SYSTEM;
    w->lock_lib = lib; w->lock_sym = i.dli_sname;
    return F_LOCKS;
}
// Holding th suspended: whether it runs code of this image, and whether where it stands is safe to keep it
static void walk(mach_port_t th, walk_t *w, int *in_trap) {
    memset(w, 0, sizeof *w); *in_trap = 0;
    arm_thread_state64_t st; mach_msg_type_number_t n = ARM_THREAD_STATE64_COUNT;
    if (thread_get_state(th, ARM_THREAD_STATE64, (thread_state_t)&st, &n) != KERN_SUCCESS) return;
    w->root = on_open_queue(th);
    uintptr_t pc = strip_pac((uintptr_t)arm_thread_state64_get_pc(st)), lr = strip_pac((uintptr_t)arm_thread_state64_get_lr(st)), fp = (uintptr_t)arm_thread_state64_get_fp(st);
    uint32_t insn;
    if (pc >= 4 && read_mem(pc - 4, &insn, sizeof insn)) *in_trap = insn == 0xd4001001u;   // svc #0x80 just before the pc
    uintptr_t frames[2] = {pc, lr};
    for (int k = 0; k < 2; k++) {
        int c = frame_kind(frames[k], w, !w->ours);
        if (c == F_OURS) w->ours = 1; else if (c == F_LOCKS) w->locks = 1;
    }
    for (int depth = 0; fp && !(fp & 7) && depth < 256; depth++) {
        uint64_t rec[2];
        if (!read_mem(fp, rec, sizeof rec)) break;
        uintptr_t ret = strip_pac((uintptr_t)rec[1]);
        if (!ret) break;
        int c = frame_kind(ret, w, !w->ours);
        if (c == F_OURS) w->ours = 1; else if (c == F_LOCKS) w->locks = 1;
        if ((uintptr_t)rec[0] <= fp) break;
        fp = (uintptr_t)rec[0];
    }
}
static void thread_label(mach_port_t th, const walk_t *w, char *out, size_t cap) {
    pthread_t pt = pthread_from_mach_thread_np(th); char name[64] = "";
    if (pt) pthread_getname_np(pt, name, sizeof name);
    snprintf(out, cap, "%s%s%s", *name ? name : "(unnamed)", w->our_sym ? " in " : "", w->our_sym ? w->our_sym : "");
}
static mach_port_t g_held[1024]; static int g_nheld;   // suspended for good (send rights kept)
static int held(mach_port_t th) { for (int i = 0; i < g_nheld; i++) if (g_held[i] == th) return 1; return 0; }
// One pass over the task's threads: suspends each thread of this image at a safe point. Returns how many of them still run; with report, logs each
static int sweep_pass(int report, int *host_new) {
    thread_act_array_t ths; mach_msg_type_number_t nt = 0;
    if (task_threads(mach_task_self(), &ths, &nt) != KERN_SUCCESS) return -1;
    mach_port_t self = mach_thread_self(), main_th = pthread_mach_thread_np(pthread_main_thread_np());
    int left = 0;
    for (mach_msg_type_number_t i = 0; i < nt; i++) {
        mach_port_t th = ths[i];
        if (th == self || th == main_th || held(th)) { mach_port_deallocate(mach_task_self(), th); continue; }
        if (thread_suspend(th) != KERN_SUCCESS) { mach_port_deallocate(mach_task_self(), th); continue; }
        walk_t w; int trap;
        walk(th, &w, &trap);
        if (!w.ours) { thread_resume(th); mach_port_deallocate(mach_task_self(), th); continue; }
        if (trap && !w.locks && g_nheld < (int)(sizeof g_held / sizeof *g_held)) { g_held[g_nheld++] = th; if (host_new) ++*host_new; continue; }
        if (report) {
            char label[160]; thread_label(th, &w, label, sizeof label);
            LOG("[RED] the end: thread %s still runs: %s%s%s%s", label, trap ? "" : "not in a system call", !trap && w.locks ? ", " : "",
                w.locks ? "inside " : "", w.locks ? w.lock_lib : "");
        }
        thread_resume(th); mach_port_deallocate(mach_task_self(), th);
        left++;
    }
    vm_deallocate(mach_task_self(), (vm_address_t)ths, nt * sizeof *ths);
    mach_port_deallocate(mach_task_self(), self);
    return left;
}
// Until two passes in a row leave nothing running (a thread may start another before it is held), or the deadline. 0 when every thread of the image is held
int dm_threads_park(uint64_t deadline_ns, int report);   // hle_thread.c
static int sweep(uint64_t deadline_ns) {
    int clean = 0, held_now = 0;
    for (;;) {
        dm_threads_park(0, 0);   // a guest thread that left host code since is signalled again, and one started meanwhile is asked to pause
        int left = sweep_pass(0, &held_now);
        if (left < 0) { LOG("[RED] the end: cannot list the threads"); return -1; }
        clean = left ? 0 : clean + 1;
        if (clean >= 2) break;
        if (now_ns() >= deadline_ns) { sweep_pass(1, NULL); return -1; }
        usleep(left ? 1000 : 20000);
    }
    LOG("the end: %d threads of the session suspended for good", g_nheld);
    return 0;
}

// ---- the quiesce ----
void dm_memstat_log(const char *when);   // memstat.m
void dm_guest_memory_release(void);   // hle_svc.c
enum { PARK_MS = 300 };   // a guest thread pauses within microseconds in guest code or an SVC; one still running past this waits in host code
int dm_host_quiesce(uint64_t deadline_ns) {
    atomic_store_explicit(&g_dormant, 1, memory_order_release);
    uint64_t t0 = now_ns();
    end_run(DM_END_WAKE);
    uint64_t park_by = now_ns() + PARK_MS * 1000000ull;
    int stuck = dm_threads_park(park_by < deadline_ns ? park_by : deadline_ns, 1);
    if (stuck) LOG("the end: %d guest threads not paused in %d ms; the safe-point sweep takes them where they wait", stuck, PARK_MS);
    end_run(DM_END_STOP);
    if (sweep(deadline_ns)) return -1;
    signals_restore();
    if (dm_end_check_seconds()) dm_memstat_log("before the release");
    end_run(DM_END_RELEASE);
    end_run(DM_END_UNMAP);
    dm_guest_memory_release();
    LOG("the end: the image is dormant (%.3f s)", (now_ns() - t0) / 1e9);
    dm_memstat_log("after the end");
    return 0;
}

// ---- DM_END_CHECK=<seconds> (the Mac's check of the end: a SIGTERM ends the session as dm_game_end does) ----
// After the end, watches the process for that long: each thread that used CPU meanwhile (main, suspended or not), the footprint, then exits with 0
int dm_end_check_seconds(void) {
    static int s = -1;
    if (s < 0) { const char *e = getenv("DM_END_CHECK"); s = e && *e ? atoi(e) : 0; if (s < 0) s = 0; }
    return s;
}
typedef struct { uint64_t id, cpu_us; int suspended; char name[64]; } thr_cpu_t;
static int thr_cpu_list(thr_cpu_t *out, int cap) {
    thread_act_array_t ths; mach_msg_type_number_t nt = 0; int n = 0;
    if (task_threads(mach_task_self(), &ths, &nt) != KERN_SUCCESS) return 0;
    for (mach_msg_type_number_t i = 0; i < nt; i++) {
        thread_basic_info_data_t b; mach_msg_type_number_t bn = THREAD_BASIC_INFO_COUNT;
        thread_identifier_info_data_t id; mach_msg_type_number_t in = THREAD_IDENTIFIER_INFO_COUNT;
        if (n < cap && thread_info(ths[i], THREAD_BASIC_INFO, (thread_info_t)&b, &bn) == KERN_SUCCESS &&
            thread_info(ths[i], THREAD_IDENTIFIER_INFO, (thread_info_t)&id, &in) == KERN_SUCCESS) {
            thr_cpu_t *t = &out[n++];
            t->id = id.thread_id; t->suspended = b.suspend_count > 0;
            t->cpu_us = (uint64_t)(b.user_time.seconds + b.system_time.seconds) * 1000000 + b.user_time.microseconds + b.system_time.microseconds;
            t->name[0] = 0;
            pthread_t pt = pthread_from_mach_thread_np(ths[i]);
            if (ths[i] == pthread_mach_thread_np(pthread_main_thread_np())) snprintf(t->name, sizeof t->name, "main");
            else if (pt) pthread_getname_np(pt, t->name, sizeof t->name);
        }
        mach_port_deallocate(mach_task_self(), ths[i]);
    }
    vm_deallocate(mach_task_self(), (vm_address_t)ths, nt * sizeof *ths);
    return n;
}
void dm_end_check(void *arg) {
    (void)arg;
    enum { CAP = 2048 };
    static thr_cpu_t a[CAP], b[CAP];
    int s = dm_end_check_seconds(), na = thr_cpu_list(a, CAP), suspended = 0;
    for (int i = 0; i < na; i++) suspended += a[i].suspended;
    LOG("end check: %d threads, %d of them suspended; watching %d s", na, suspended, s);
    // The GPU's pages that the release marked empty leave the footprint over the next seconds, not at once: the footprint 1 s and 3 s after the end says how soon the room is there
    int slept = 0;
    for (int at = 1; at <= 3 && at < s; at += 2) { sleep((unsigned)(at - slept)); slept = at; char w[32]; snprintf(w, sizeof w, "%d s after the end", at); dm_memstat_log(w); }
    sleep((unsigned)(s - slept));
    int nb = thr_cpu_list(b, CAP), busy = 0; uint64_t total = 0;
    for (int j = 0; j < nb; j++) {
        uint64_t before = 0; int known = 0;
        for (int i = 0; i < na; i++) if (a[i].id == b[j].id) { before = a[i].cpu_us; known = 1; break; }
        uint64_t used = b[j].cpu_us - before; total += used;
        if (used >= 1000 && b[j].id != 0) {
            busy++;
            LOG("end check: thread %llu '%s'%s%s used %.1f ms of CPU", (unsigned long long)b[j].id, b[j].name, b[j].suspended ? " (suspended)" : "", known ? "" : " (new)", used / 1e3);
        }
    }
    LOG("end check: %d threads used CPU in %d s, %.1f ms in all", busy, s, total / 1e3);
    dm_memstat_log("end check");
    _exit(0);
}
