// hle_audio.c unit test (silent sink): SDK 21's OutputStream on the host's AudioOut. A write of interleaved float frames becomes one 16-bit interleaved block,
// the free frame count is the capacity less the frames queued, played blocks come back (the release event fires) and the count recovers; a purge after a stop
// drops what was queued, and so does one while it plays, once the consumer has finished its copy; the states are 0 not open, 1 stopped, 2 started. The default
// virtual device's properties name it, and the overload without flags opens too.
#include <dispatch/dispatch.h>
#include <stdatomic.h>
#include <stdlib.h>
#include <string.h>
// purge_while_playing holds the consumer as it copies one block, where the system can preempt it too, and keeps the blocks the host frees meanwhile
static const char no_src;
static _Atomic(const void *) held_src = &no_src;
static dispatch_semaphore_t copy_entered, copy_go;
static void *test_memcpy(void *d, const void *s, size_t n) {
    const void *want = s;
    if (atomic_compare_exchange_strong(&held_src, &want, &no_src)) {
        dispatch_semaphore_signal(copy_entered); dispatch_semaphore_wait(copy_go, DISPATCH_TIME_FOREVER);
    }
    return memcpy(d, s, n);
}
static _Atomic int keep_freed, nfreed;
static void *freed[32];
static void test_free(void *p) {
    if (!atomic_load(&keep_freed)) { free(p); return; }
    int i = atomic_fetch_add(&nfreed, 1);
    if (i < 32) freed[i] = p;
}
#undef memcpy
#define memcpy test_memcpy
#define free test_free
#include "../hle_audio.c"
#undef free
#undef memcpy
#include <time.h>
__thread _Atomic int dm_host_work;   // defined by the graphics host in a full build
uint64_t now_ns(void) { struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t); return (uint64_t)t.tv_sec * 1000000000ull + t.tv_nsec; }
static struct { const void *k; void *v; } om[8];
void *objmap_get(const void *k) { for (int i = 0; i < 8; i++) if (om[i].k == k) return om[i].v; return NULL; }
void objmap_put(const void *k, void *v) { for (int i = 0; i < 8; i++) if (!om[i].k) { om[i].k = k; om[i].v = v; return; } }
void *objmap_del(const void *k) { for (int i = 0; i < 8; i++) if (om[i].k == k) { om[i].k = 0; return om[i].v; } return NULL; }
static _Atomic int release_signals;
static int bound_signals;
void hle_signal_system_event(void *g) { (void)g; atomic_fetch_add(&release_signals, 1); }
int hle_signal_bound_system_event(void *g) { (void)g; bound_signals++; return 1; }
void hle_bind_system_event(void *g, int autoclear) { (void)g; (void)autoclear; }
void hle_destroy_system_event(void *g) { (void)g; }
module_t *module_of(const void *p) { (void)p; return NULL; }
int dm_guest_as_contains(uintptr_t a) { (void)a; return 0; }
void dm_host_helper_qos(qos_class_t q) { (void)q; }

#define FAIL(...) do { printf("FAIL " __VA_ARGS__); puts(""); return 1; } while (0)
static int signaled(dispatch_semaphore_t s, int ms) { return !dispatch_semaphore_wait(s, dispatch_time(DISPATCH_TIME_NOW, ms * 1000000ll)); }
static int freed_times(const void *p) { int n = 0; for (int i = 0; i < 32 && i < atomic_load(&nfreed); i++) n += freed[i] == p; return n; }
enum { PERIOD = 240 };   // 5 ms, what a device callback asks for
typedef struct { aout *a; int16_t out[2 * PERIOD]; } callback;
static void *device_callback(void *p) {
    callback *c = p; AudioBufferList bl = {.mNumberBuffers = 1, .mBuffers = {{2, sizeof c->out, c->out}}};
    au_render(c->a, NULL, NULL, 0, PERIOD, &bl);
    return NULL;
}
static dispatch_semaphore_t purged;
static void *purge(void *g) { h_os_Purge(g); dispatch_semaphore_signal(purged); return NULL; }
// PurgeOutputStream on a started stream, with the silent sink (device 0) or the AudioUnit's callback (1) copying a block. The purge frees the blocks: until the copy ends it must
// free none. Afterwards every block is freed once, none plays again, the same consumer goes on without a restart and the next write plays from its first sample.
static int purge_while_playing(int device) {
    enum { BLOCKS = 3, CAP = 4800 };
    const char *who = device ? "device callback" : "silent sink";
    static char streams[2][0x350]; char *g = streams[device];
    int32_t fmt[3] = {OS_PCM16, 2, RATE};
    int16_t pcm[2 * PERIOD]; const oblock *block[BLOCKS];
    if (h_os_Open(g, NULL, NULL, 0, VDEV_OUT, fmt, CAP, 0, 0)) FAIL("purge while playing: open");
    aout *a = ao(os_of(g)->key);
    copy_entered = dispatch_semaphore_create(0); copy_go = dispatch_semaphore_create(0); purged = dispatch_semaphore_create(0);
    if (device) {   // the watchdog hands the queue to the AudioUnit after its first callback
        if (h_os_Start(g)) FAIL("purge while playing: start");
        pthread_mutex_lock(&g_aos_lock);
        a->start_phase = AU_WAIT_CALLBACK; atomic_store(&a->cb_n, a->wd_n + 1);
        au_watchdog_output(a, now_ns(), 0);
        pthread_mutex_unlock(&g_aos_lock);
        if (a->backend != BK_AU) FAIL("purge while playing: the device has not taken over");
    }
    for (int i = 0; i < BLOCKS; i++) {
        for (int j = 0; j < 2 * PERIOD; j++) pcm[j] = (int16_t)(1000 * (i + 1));
        if (h_os_Write(g, pcm, PERIOD) != PERIOD) FAIL("purge while playing: write %d", i);
        block[i] = (oblock *)a->q[i];
    }
    atomic_store(&nfreed, 0); atomic_store(&keep_freed, 1);
    atomic_store(&held_src, block[0]->pcm);
    callback c = {.a = a}, next = {.a = a};
    pthread_t callback_th, purge_th;
    if (device) pthread_create(&callback_th, NULL, device_callback, &c);
    else if (h_os_Start(g)) FAIL("purge while playing: start");
    if (!signaled(copy_entered, 5000)) FAIL("purge while playing: the %s has not reached the first block", who);
    pthread_create(&purge_th, NULL, purge, g);
    int early = signaled(purged, 100), early_freed = atomic_load(&nfreed);
    dispatch_semaphore_signal(copy_go);
    if (device) pthread_join(callback_th, NULL);
    pthread_join(purge_th, NULL);
    int failed = 0;
    if (early || early_freed) { failed = 1; printf("FAIL purge while playing: %d blocks freed while the %s was copying the first\n", early_freed, who); }
    if (device) {
        device_callback(&next);
        if (next.out[0]) { failed = 1; printf("FAIL purge while playing: the callback after the purge plays %d, a sample of a purged block\n", next.out[0]); }
        if (a->backend != BK_AU) { failed = 1; puts("FAIL purge while playing: the purge took the queue from the device"); }
    } else usleep(20000);   // the sink's next periods: on the queue the purge left
    int left = CAP - h_os_Free(g);
    if (left) { failed = 1; printf("FAIL purge while playing: %d frames queued after it (%s)\n", left, who); }
    for (int i = 0; i < BLOCKS; i++) {
        int n = freed_times(block[i]);
        if (n != 1) { failed = 1; printf("FAIL purge while playing: block %d freed %d times (%s)\n", i, n, who); }
    }
    if (failed) return 1;   // the queue is corrupt: nothing to close
    for (int i = 0; i < BLOCKS; i++) free(freed[i]);
    atomic_store(&keep_freed, 0);
    if (h_os_State(g) != OS_STARTED || h_au_State(os_of(g)->key) != STATE_STARTED) FAIL("purge while playing: the stream stopped (%s)", who);
    for (int j = 0; j < 2 * PERIOD; j++) pcm[j] = (int16_t)(j + 1);
    if (h_os_Write(g, pcm, PERIOD) != PERIOD) FAIL("purge while playing: write after the purge");
    if (device) {
        device_callback(&next);
        if (memcmp(next.out, pcm, sizeof pcm)) FAIL("purge while playing: the next write starts at sample %d", next.out[0] - 1);
    }
    uint64_t t0 = now_ns();
    while (h_os_Free(g) != CAP && now_ns() - t0 < 5000000000ull) usleep(1000);
    if (h_os_Free(g) != CAP) FAIL("purge while playing: the next write does not play (%s)", who);
    dm_audio_pause(1);   // paused, nothing consumes: a purge still drops the frames and must not start a consumer
    if (h_os_Write(g, pcm, PERIOD) != PERIOD) FAIL("purge while paused: write");
    h_os_Purge(g);
    if (h_os_Free(g) != CAP || a->backend != BK_NONE) FAIL("purge while paused: %d frames queued, backend %d", CAP - h_os_Free(g), a->backend);
    dm_audio_pause(0);
    h_os_Close(g);
    dispatch_release(copy_entered); dispatch_release(copy_go); dispatch_release(purged);
    return 0;
}
int main(void) {
    enum { CAP = 4800, FRAMES = 960 };   // capacity 100 ms, writes of 20 ms
    static char stream[0x350], ev[64];
    char name[0x100];
    h_os_DefaultDev(name);
    if (!name[0]) FAIL("no default virtual device name");
    char names[3 * VDEV_NAME];
    memset(names, 'x', sizeof names);
    if (h_os_List(names, 0) != 0 || h_os_List(names, 2) != 1 ||
        strcmp(names, name) || names[VDEV_NAME] != '\0' || names[2 * VDEV_NAME] != 'x') FAIL("virtual output device list");
    if (h_os_State(stream) != OS_NONE) FAIL("state of a stream never opened");
    int32_t fmt[3] = {OS_FLOAT, 2, 48000};
    if (h_os_FmtSupported(name, fmt) || !h_os_FmtSupported("AudioExternalOutput", fmt)) FAIL("virtual output format support");
    if (h_os_Open(stream, ev, NULL, 0, name, fmt, CAP, CAP - FRAMES, 0)) FAIL("open");
    const os_format *opened_format = h_os_Format(stream);
    if (opened_format->format != fmt[0] || opened_format->channels != fmt[1] || opened_format->rate != fmt[2]) FAIL("open stream format");
    if (h_os_State(stream) != OS_STOPPED || h_os_Free(stream) != CAP) FAIL("after open: state %d, free %d", h_os_State(stream), h_os_Free(stream));
    // the properties of the host's one virtual output device (Nintendo Switch Sports Resort reads them before each open, main+0x5eda90): its name, the shortest stream
    // as a duration and the unidentified word; any other name is no device of the host's
    vdev_props p; memset(&p, 0xee, sizeof p);
    if (sizeof p != 0x110 || h_os_Props(&p, name) || strcmp(p.name, name) || p.min_ns != OS_MIN_NS || p.word_108 != 0)
        FAIL("properties: size %zu, name %.16s, shortest %lld ns, +0x108 %u", sizeof p, p.name, (long long)p.min_ns, p.word_108);
    if (!h_os_Props(&p, "AudioExternalOutput")) FAIL("properties of a device the host does not have");
    char nf[0x350] = {0};   // the overload without flags (Nintendo Switch Sports Resort, main+0x5edb34)
    if (h_os_OpenNoFlags(nf, ev, NULL, 0, name, fmt, CAP, CAP - FRAMES) || h_os_State(nf) != OS_STOPPED || h_os_Free(nf) != CAP) FAIL("open without flags");   // NOLINT(clang-analyzer-core.StackAddressEscape): the host keeps the stream only while it is open, and it is closed below before this returns
    h_os_Close(nf);
    if (h_os_State(nf) != OS_NONE) FAIL("state after closing the stream opened without flags");
    if (h_os_OpenPoll(nf, NULL, 0, name, fmt, CAP) || h_os_State(nf) != OS_STOPPED || ao(os_of(nf)->key)->event) FAIL("polling open without flags");
    h_os_Close(nf);
    // Starting a stream with free room fires its event synchronously (eFootball Kick-Off! waits on its three 6-channel streams before writing).
    if (h_os_Open(nf, ev, NULL, 0, name, fmt, CAP, CAP - FRAMES, 0) || h_os_Start(nf)) FAIL("open and start an empty stream");
    if (bound_signals != 1) FAIL("empty stream start fired %d synchronous events (expected 1)", bound_signals);
    if (h_os_Start(nf) || bound_signals != 1) FAIL("redundant start fired an extra event (%d)", bound_signals);
    h_os_Stop(nf); h_os_Close(nf);
    char m0[0x350] = {0}, m1[0x350] = {0};
    void *const pair[2] = {m0, m1};
    if (h_os_Open(m0, ev, NULL, 0, name, fmt, CAP, CAP - FRAMES, 0) || h_os_Open(m1, ev, NULL, 0, name, fmt, CAP, CAP - FRAMES, 0) || h_os_StartN(pair, 2))
        FAIL("open and start two empty streams");
    if (bound_signals != 3) FAIL("StartOutputStreams on two empty streams fired %d events (expected 3 total)", bound_signals);
    h_os_Stop(m0); h_os_Close(m0); h_os_Stop(m1); h_os_Close(m1);
    bound_signals = 0; atomic_store(&release_signals, 0);
    int32_t f32[3] = {OS_PCM16, 2, 32000};
    if (h_os_FmtSupported(name, f32)) FAIL("32 kHz format rejected");
    char s32[0x350] = {0};
    enum { CAP32 = 3200, FRAMES32 = 640 };   // 100 ms capacity, 20 ms blocks at 32 kHz
    if (h_os_Open(s32, NULL, NULL, 0, name, f32, CAP32, 0, 0) || h_os_Format(s32)->rate != 32000) FAIL("32 kHz open");
    static int16_t pcm32[2 * FRAMES32];
    for (int i = 0; i < CAP32 / FRAMES32; i++) if (h_os_Write(s32, pcm32, FRAMES32) != FRAMES32) FAIL("32 kHz write %d", i);
    if (h_os_Start(s32)) FAIL("32 kHz start");
    uint64_t t32 = now_ns();
    while (h_os_Free(s32) != CAP32 && now_ns() - t32 < 5000000000ull) usleep(2000);
    uint64_t ms32 = (now_ns() - t32) / 1000000;
    if (h_os_Free(s32) != CAP32 || ms32 < 60) FAIL("32 kHz 100 ms played in %llu ms (free %d)", (unsigned long long)ms32, h_os_Free(s32));
    h_os_Close(s32);
    int32_t bad[3] = {OS_FLOAT, 2, 12345};
    if (!h_os_FmtSupported(name, bad)) FAIL("unsupported 12345 Hz format reported as supported");
    char other[0x350] = {0};
    if (!h_os_Open(other, NULL, NULL, 0, name, bad, CAP, 0, 0) || h_os_State(other) != OS_NONE) FAIL("an unsupported 12345 Hz stream opened");

    // interleaved float, as the game writes it (Xenoblade Chronicles 2's Switch 2 program; read as planar, all its sound came out an octave low): the block keeps the order, scaled to 16 bits and clamped
    static float pcm[2 * FRAMES];
    for (int i = 0; i < FRAMES; i++) { pcm[2 * i] = (float)i / FRAMES; pcm[2 * i + 1] = i == 1 ? 2.0f : -0.5f; }
    if (h_os_Write(stream, pcm, FRAMES) != FRAMES) FAIL("write");
    if (h_os_Free(stream) != CAP - FRAMES) FAIL("free after one write: %d", h_os_Free(stream));
    ostream *o = os_of(stream); aout *a = ao(o->key);
    oblock *k = (oblock *)a->q[0];
    if (k->b.size != FRAMES * 2 * 2 || k->pcm[0] != 0 || k->pcm[1] != -16383 || k->pcm[3] != 32767 || k->pcm[2 * 480] != (int16_t)(0.5f * 32767.0f))
        FAIL("block layout: size %llu, %d %d %d %d", (unsigned long long)k->b.size, k->pcm[0], k->pcm[1], k->pcm[3], k->pcm[960]);
    for (int i = 1; i < CAP / FRAMES; i++) if (h_os_Write(stream, pcm, FRAMES) != FRAMES) FAIL("write %d", i);
    if (h_os_Free(stream) != 0 || h_os_Write(stream, pcm, FRAMES) != 0) FAIL("a full stream took more frames");

    // started, the silent sink plays the 100 ms in real time: a full stream does not fire at start, then the frames come back and the event fires
    if (h_os_Start(stream) || h_os_State(stream) != OS_STARTED) FAIL("start");
    if (bound_signals) FAIL("starting a full stream fired its event (%d)", bound_signals);
    uint64_t t0 = now_ns();
    while (h_os_Free(stream) != CAP && now_ns() - t0 < 5000000000ull) usleep(2000);
    uint64_t ms = (now_ns() - t0) / 1000000;
    if (h_os_Free(stream) != CAP) FAIL("frames not played back in 5 s: free %d", h_os_Free(stream));
    if (ms < 60) FAIL("100 ms of frames played in %llu ms", (unsigned long long)ms);
    // Reclaim can see the released frames before the notify thread signals. Keep the same deadline and measure playback alone above.
    while (!atomic_load(&release_signals) && now_ns() - t0 < 5000000000ull) usleep(2000);
    if (!atomic_load(&release_signals)) FAIL("no release event");

    // stopped with frames queued, a purge drops them
    for (int i = 0; i < 2; i++) if (h_os_Write(stream, pcm, FRAMES) != FRAMES) FAIL("write after playing");
    h_os_Stop(stream);
    if (h_os_State(stream) != OS_STOPPED) FAIL("stop");
    h_os_Purge(stream);
    if (h_os_Free(stream) != CAP) FAIL("purge left %d frames queued", CAP - h_os_Free(stream));

    // Reclaim must not re-signal synchronously. The worker can still deliver release notifications from Stop and pull.
    for (int i = 0; i < 2; i++) if (h_os_Write(stream, pcm, FRAMES) != FRAMES) FAIL("write for reclaim test %d", i);
    atomic_store(&a->state, STATE_STARTED);
    static int16_t played[2 * FRAMES * 2];
    pull(a, (uint8_t *)played, sizeof played);
    if (h_os_Free(stream) != CAP) FAIL("os_reclaim did not reclaim both blocks");
    if (bound_signals) FAIL("os_reclaim emitted a synchronous re-signal");
    atomic_store(&a->state, STATE_STOPPED);

    h_os_Close(stream);
    if (h_os_State(stream) != OS_NONE) FAIL("state after close");
    int purge_failed = purge_while_playing(0); purge_failed |= purge_while_playing(1);
    if (purge_failed) return 1;
    printf("OutputStream: 100 ms played in %llu ms, %d release events\n", (unsigned long long)ms, atomic_load(&release_signals));
    return 0;
}

void dm_audio_device_changed(void) {}   // renderer notification delivery is checked by t_audren_work
