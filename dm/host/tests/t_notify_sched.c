// A blocking notification thread yields its guest core and can be suspended
// with its guest context available while it is waiting for a message.
#include "../dm.h"
#include <assert.h>
#include <signal.h>
#include <stdatomic.h>
#include <unistd.h>
static void *test_guest_sym(const char *name);
#define guest_sym test_guest_sym
#include "../hle_thread.c"
#ifndef HLE_OE_SOURCE
#define HLE_OE_SOURCE "../hle_oe.c"
#endif
#include HLE_OE_SOURCE
#undef guest_sym
void dm_host_shutdown_then(const char *why, void (*then)(void *), void *arg) { (void)why; (void)then; (void)arg; }   // oe::ExecuteProgram: not exercised here
void dm_host_shutdown(const char *why) { (void)why; }
void dm_hid_opmode_changed(void) {}   // hle_hid.c: the npads follow the mode; not exercised here
void dm_touch_mode_change(void) {}   // hle_touch.c: the touches forget what the game could not see; not exercised here
unsigned dm_account_pushed_users(void) { return 0; }
int front_fullscreen_handoff(void) { return -1; }
int save_sync_choice_used(void) { return 0; }
int dm_sdk_ounce(void) { return 0; }   // loader.c and hle_vi.c (oe::GetDefaultDisplayResolution); not exercised here
int dm_vi_docked_res(int *w, int *h) { (void)w; (void)h; return 0; }
static _Atomic int waiting, resumed;
static uint32_t message;
static thr_t *notifier;
typedef struct { uint32_t write, read; } test_event;
static uint32_t create_event(void *p, int mode, int interprocess) {
    assert(mode == 1 && interprocess);
    uint64_t r[32] = {0};
    assert(svc_thread(0x45, r) && !r[0]);
    *(test_event *)p = (test_event){(uint32_t)r[1], (uint32_t)r[2]};
    return 0;
}
static uint32_t writable_event(const void *p) { return ((const test_event *)p)->write; }
static void wait_event(void *p) {
    test_event *event = p;
    uint64_t r[100] = {0, (uint64_t)&event->read, 1, (uint64_t)-1, [19] = 0x1234, [99] = 0x5678};
    // The SDK's inter-process SystemEvent wait enters WaitSynchronization
    // through a gate frame, then consumes the signal for an auto-clear event.
    thr_svc_enter(r, 0x100);
    atomic_fetch_add(&waiting, 1);
    assert(svc_thread(0x18, r) && !r[0]);
    thr_svc_leave();
    r[0] = event->read;
    assert(svc_thread(0x17, r));
}
static void *test_guest_sym(const char *name) {
    if (!strcmp(name, "_ZN2nn2os17CreateSystemEventEPNS0_15SystemEventTypeENS0_14EventClearModeEb")) return create_event;
    if (!strcmp(name, "_ZN2nn2os30GetWritableHandleOfSystemEventEPKNS0_15SystemEventTypeE")) return writable_event;
    if (!strcmp(name, "_ZN2nn2os15WaitSystemEventEPNS0_15SystemEventTypeE")) return wait_event;
    return NULL;
}
void dm_audio_suspend(int on) { (void)on; }
void guest_clock_freeze_for(int reason, int on) { (void)reason; (void)on; }
void dm_gfx_suspend(int on) { (void)on; }
void dm_gfx_quit_begin(void) {}
static void timeout(int sig) { (void)sig; const char message[] = "[RED] notification scheduler test timed out\n"; write(2, message, sizeof message - 1); _exit(99); }
static void notify(uint64_t unused) {
    (void)unused;
    // Exercise the real gate's deferred QoS update after a priority change before StartThread.
    uint64_t regs[32] = {0}; thr_svc_enter(regs, 0); thr_svc_leave();
    g_lock();
    assert(cur()->host_work == &dm_host_work && cur()->mport == pthread_mach_thread_np(pthread_self()));
    assert(!atomic_load(&cur()->qos_pending));
    g_unlock();
    message=h_oe_PopMsg();
    g_lock();
    assert(cur()->native_wait == 0 && thr_runnable(cur()));
    g_unlock();
    atomic_store(&resumed, 1);
}
// The real thread_main registers the pthread and waits for StartThread. Only
// the assembly transition to a guest stack is replaced by this C entry point.
void dm_thread_enter(uint64_t entry, uint64_t arg, uint64_t sp) {
    (void)sp;
    ((void (*)(uint64_t))entry)(arg);
    uint64_t r[32] = {0}; svc_thread(0x0A, r);
    abort();
}
static void until_waiting(int count) {
    while (atomic_load(&waiting) < count) sched_yield();
    for (;;) {
        g_lock();
        int blocked = notifier->wkind == 4;
        if (blocked) assert(!thr_runnable(notifier) && !notifier->nhand);
        g_unlock();
        if (blocked) return;
        sched_yield();
    }
}
int main(int argc, char **argv) {
    (void)argv;
    signal(SIGALRM,timeout);alarm(10);
    unsetenv("DM_OE_SCRIPT");
    setenv("DM_PREEMPT", argc > 1 ? "1" : "0", 1);
    svc_thread_main_init();
    thr_t *self=cur();self->mask=1;self->core=0;self->prio=44;
    uint64_t r[32] = {0, (uint64_t)notify, 0, 0, 28, 0};
    assert(svc_thread(0x08, r) && r[0] == 0);
    uint32_t handle = (uint32_t)r[1];
    g_lock(); notifier = h_get(handle, O_THREAD); g_unlock();
    r[0] = handle; r[1] = 26;
    assert(svc_thread(0x0D, r) && r[0] == 0);
    r[1] = handle;
    assert(svc_thread(0x0C, r) && r[0] == 0 && r[1] == 26);
    r[0] = handle;
    // A notifier waiting on an empty queue must yield to its same-core starter.
    assert(svc_thread(0x09, r) && r[0] == 0);
    until_waiting(1);
    dm_yield_to_core_peers(0);
    dm_yield_to_core_peers(1);
    // An event signal without a queued message must send the notifier back to sleep.
    hle_signal_system_event(g_mq_ev);
    until_waiting(2);
    dm_yield_to_core_peers(0);
    dm_yield_to_core_peers(1);
    r[0] = handle; r[1] = 1;
    assert(svc_thread(0x32, r) && !r[0]);
    hz_ctx_t context;
    r[0] = (uint64_t)&context; r[1] = handle;
    assert(svc_thread(0x33, r) && !r[0]);
    assert(context.r[19] == 0x1234 && context.sp == 0x5678 && context.pc == 0x100);
    h_oe_SetFocusMode(2);
    dm_focus_set(2);
    assert(!atomic_load(&resumed));
    r[0] = handle; r[1] = 0;
    assert(svc_thread(0x32, r) && !r[0]);
    r[1] = (uint64_t)&handle; r[2] = 1; r[3] = (uint64_t)-1;
    assert(svc_thread(0x18, r) && r[0] == 0);
    assert(atomic_load(&resumed) && message == 15);
    r[0] = handle; assert(svc_thread(0x16, r) && r[0] == 0);
    puts("thread registration, deferred QoS, start/exit, notification wait, pause/context and delivery passed");
    return 0;
}
