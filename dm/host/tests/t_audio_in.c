// hle_audio.c unit test: opt-in legacy nn::audio::AudioIn (audin) over the shared host microphone capture core.
// Covers: opt-in gating (DM_MIC unset / 0 / no device), ListAudioIns, all four Open*AudioIn overloads and guest fields,
// parameter validation, event-driven FIFO capture (mono and stereo), data_size / data_offset / odd-sized buffers,
// short reads, FlushAudioInBuffers (bool), StopAudioIn, duplicate & full in-flight queue bounds, and repeated CloseAudioIn.
#include "../hle_audio.c"
#include <assert.h>
#include <time.h>

__thread _Atomic int dm_host_work;
uint64_t now_ns(void) { struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t); return (uint64_t)t.tv_sec * 1000000000ull + (uint64_t)t.tv_nsec; }

static struct { const void *k; void *v; } om[16];
void *objmap_get(const void *k) { for (int i = 0; i < 16; i++) if (om[i].k == k) return om[i].v; return NULL; }
void objmap_put(const void *k, void *v) { for (int i = 0; i < 16; i++) if (!om[i].k) { om[i].k = k; om[i].v = v; return; } }
void *objmap_del(const void *k) { for (int i = 0; i < 16; i++) if (om[i].k == k) { om[i].k = 0; return om[i].v; } return NULL; }

static _Atomic int g_sig;
static _Atomic int g_bound;
static _Atomic int g_destroyed;
static _Atomic int g_last_autoclear;
void hle_signal_system_event(void *g) { (void)g; atomic_fetch_add_explicit(&g_sig, 1, memory_order_seq_cst); }
int hle_signal_bound_system_event(void *g) { hle_signal_system_event(g); return 1; }
void hle_bind_system_event(void *g, int autoclear) {
    (void)g;
    atomic_store_explicit(&g_last_autoclear, autoclear, memory_order_seq_cst);
    atomic_fetch_add_explicit(&g_bound, 1, memory_order_seq_cst);
}
void hle_destroy_system_event(void *g) { (void)g; atomic_fetch_add_explicit(&g_destroyed, 1, memory_order_seq_cst); }
module_t *module_of(const void *p) { (void)p; return NULL; }
int dm_guest_as_contains(uintptr_t a) { (void)a; return 0; }
void dm_host_helper_qos(qos_class_t q) { (void)q; }
void dm_audio_device_changed(void) { }
void dm_audio_input_device_changed(void) { }

static _Atomic int device_available = 1;
void dm_audio_input_platform_listen(void) { }
int dm_audio_input_platform_device_available(void) { return atomic_load_explicit(&device_available, memory_order_acquire); }
int dm_audio_input_platform_prepare(void) { return dm_audio_input_platform_device_available() ? 0 : -1; }
int dm_audio_input_platform_start(void) { return dm_audio_input_platform_device_available() ? 0 : -1; }
void dm_audio_input_platform_close(void) { }
void dm_audio_input_platform_session_release(void) { }
int dm_audio_input_platform_failed(void) { return !dm_audio_input_platform_device_available(); }
int dm_audio_input_platform_route_changed(void) { return 0; }
void dm_audio_input_platform_info(char name[0x100], char uid[0x100], double *sample_rate, int *channels) {
    if (name) snprintf(name, 0x100, "synthetic input");
    if (uid) snprintf(uid, 0x100, "synthetic.uid");
    if (sample_rate) *sample_rate = 48000.0;
    if (channels) *channels = 4;   // multi-channel interface: default channelCount=0 must still open cleanly
}

static void feed(const float *samples, uint32_t n, double rate) {
    const float *planes[] = { samples };
    dm_audio_input_process(planes, 1, n, rate);
}

static int wait_for_signals(int above, int ms) {
    uint64_t until = now_ns() + (uint64_t)ms * 1000000ull;
    while (now_ns() < until) {
        if (atomic_load_explicit(&g_sig, memory_order_acquire) > above) return 1;
        usleep(1000);
    }
    return atomic_load_explicit(&g_sig, memory_order_acquire) > above;
}

static void set_params(uint8_t p[8], int rate, int ch) {
    h_ai_InitParam(p);
    *(int32_t *)p = rate;
    *(uint16_t *)(p + 4) = (uint16_t)ch;
}

#define FAIL(...) do { printf("FAIL audio-in: " __VA_ARGS__); puts(""); return 1; } while (0)

int main(void) {
    uint8_t param[8];
    set_params(param, 48000, 2);
    char info[0x100];

    // 1. Opt-in gating: DM_MIC unset or 0, or no permitted device, keeps the pre-microphone behavior.
    assert(unsetenv("DM_MIC") == 0);
    assert(unsetenv("DM_MIC_GAIN") == 0);
    uint32_t guest[16] = {0};
    char ev[64] = {0};
    if (h_ai_List(info, 1) != 0) FAIL("ListAudioIns non-zero with DM_MIC unset");
    if (h_ai_Open(guest, ev, DM_AUDIO_INPUT_DEVICE, param) == RES_OK || guest[0] || objmap_get(guest))
        FAIL("OpenAudioIn succeeded with DM_MIC unset");
    if (h_ai_OpenNoEv(guest, DM_AUDIO_INPUT_DEVICE, param) == RES_OK ||
        h_ai_OpenDef(guest, ev, param) == RES_OK ||
        h_ai_OpenDefNoEv(guest, param) == RES_OK)
        FAIL("an AudioIn open succeeded with DM_MIC unset");
    if (h_ai_Start(guest) == RES_OK || h_ai_State(guest) != STATE_STOPPED ||
        h_ai_BufCount(guest) != 0 || h_ai_Flush(guest) || h_ai_Released(guest))
        FAIL("unopened AudioIn helpers misbehaved");
    assert(setenv("DM_MIC", "0", 1) == 0);
    if (h_ai_List(info, 1) != 0 || h_ai_OpenDef(guest, ev, param) == RES_OK) FAIL("DM_MIC=0 listed or opened");
    assert(setenv("DM_MIC", "1", 1) == 0);
    atomic_store(&device_available, 0);
    if (h_ai_List(info, 1) != 0 || h_ai_OpenDef(guest, ev, param) == RES_OK) FAIL("no-device listed or opened");
    atomic_store(&device_available, 1);

    // 2. Device listing, parameter validation, and all four opens.
    memset(info, 0xee, sizeof info);
    if (h_ai_List(info, 1) != 1 || strcmp(info, DM_AUDIO_INPUT_DEVICE) || info[0x40]) FAIL("ListAudioIns output");
    if (h_ai_List(info, 0) != 0 || h_ai_List(NULL, 1) != 0) FAIL("ListAudioIns invalid args");

    uint8_t bad_rate[8], bad_ch[8], def_ch[8], mono_param[8];
    set_params(bad_rate, 44100, 2);
    set_params(bad_ch, 48000, 3);
    set_params(def_ch, 0, 0);
    set_params(mono_param, 48000, 1);
    if (h_ai_OpenDef(guest, ev, bad_rate) != 0x699u || objmap_get(guest)) FAIL("44.1 kHz did not fail with 0x699");
    if (h_ai_OpenDef(guest, ev, bad_ch) == RES_OK || objmap_get(guest)) FAIL("3-channel open succeeded");
    if (h_ai_Open(guest, ev, "NoSuchDevice", param) == RES_OK || objmap_get(guest)) FAIL("unknown device name opened");

    // Default channelCount=0 must succeed (2 ch) even when hardware has 4 channels.
    if (h_ai_Open(guest, ev, DM_AUDIO_INPUT_DEVICE, def_ch) != RES_OK) FAIL("OpenAudioIn default params");
    if (guest[0] != RATE || guest[1] != 2 || guest[2] != FMT_PCM16 || guest[3] != STATE_STOPPED)
        FAIL("guest AudioIn fields: %u %u %u %u", guest[0], guest[1], guest[2], guest[3]);
    if (h_ai_Rate(guest) != RATE || h_ai_Ch(guest) != 2 || h_ai_Fmt(guest) != FMT_PCM16 ||
        h_ai_State(guest) != STATE_STOPPED || strcmp(h_ai_Name(guest), DM_AUDIO_INPUT_DEVICE))
        FAIL("AudioIn format/name getters");
    if (atomic_load(&g_bound) != 1) FAIL("OpenAudioIn did not bind release event");

    uint32_t g_noev[16] = {0}, g_def[16] = {0}, g_def0[16] = {0};
    if (h_ai_OpenNoEv(g_noev, DM_AUDIO_INPUT_DEVICE, mono_param) != RES_OK || h_ai_Ch(g_noev) != 1) FAIL("OpenAudioIn no-ev mono");
    if (h_ai_OpenDef(g_def, ev, param) != RES_OK || h_ai_Ch(g_def) != 2) FAIL("OpenDefaultAudioIn");
    if (h_ai_OpenDefNoEv(g_def0, def_ch) != RES_OK || h_ai_Ch(g_def0) != 2) FAIL("OpenDefaultAudioIn no-ev");
    h_ai_Close(g_def);
    h_ai_Close(g_def0);

    // 3. Stereo event-driven capture: FIFO order, exact samples, event fires without polling sleep, next untouched.
    if (h_ai_Start(guest) != RES_OK || h_ai_State(guest) != STATE_STARTED || guest[3] != STATE_STARTED) FAIL("StartAudioIn");
    enum { FRAMES = 4, CH = 2 };
    int16_t data[3][FRAMES * CH];
    int sentinel = 0;
    aout_buf bufs[3] = {
        {.next = &sentinel, .ptr = data[0], .cap = sizeof data[0]},
        {.next = &sentinel, .ptr = data[1], .cap = sizeof data[1]},
        {.next = &sentinel, .ptr = data[2], .cap = sizeof data[2]},
    };
    for (int i = 0; i < 3; i++) if (!h_ai_Append(guest, &bufs[i])) FAIL("append %d", i);
    if (h_ai_Append(guest, &bufs[0])) FAIL("duplicate append accepted");
    if (h_ai_BufCount(guest) != 3) FAIL("buffer count after append: %u", h_ai_BufCount(guest));

    float samples[FRAMES * 3];
    for (int i = 0; i < FRAMES * 3; i++) samples[i] = (float)(i + 1) / 32.0f;
    int sig_before = atomic_load(&g_sig);
    feed(samples, FRAMES * 3, 48000.0);
    if (!wait_for_signals(sig_before, 1000)) FAIL("event-driven worker did not signal release event");
    for (int i = 0; i < 3; i++) {
        aout_buf *r = h_ai_Released(guest);
        if (r != &bufs[i]) FAIL("release order %d: got %p want %p", i, (void *)r, (void *)&bufs[i]);
        if (r->size != sizeof data[0] || r->next != &sentinel) FAIL("released metadata %d", i);
        for (int f = 0; f < FRAMES; f++) {
            int want = (int)(samples[i * FRAMES + f] * 32768.0f);
            for (int c = 0; c < CH; c++)
                if (abs((int)data[i][f * CH + c] - want) > 1) FAIL("stereo sample %d/%d/%d: %d != %d", i, f, c, data[i][f * CH + c], want);
        }
    }
    if (h_ai_Released(guest) || h_ai_BufCount(guest) != 0) FAIL("extra released buffer or non-zero count");

    // 4. Mono capture on g_noev (polling path without event); feed fans out to both started streams.
    if (h_ai_Start(g_noev) != RES_OK) FAIL("StartAudioIn mono");
    int16_t mono_pcm[4] = {0};
    aout_buf mb = {.ptr = mono_pcm, .cap = sizeof mono_pcm, .size = sizeof mono_pcm};
    if (!h_ai_Append(g_noev, &mb)) FAIL("append mono");
    float m4[4] = {0.25f, -0.25f, 0.5f, -0.5f};
    feed(m4, 4, 48000.0);
    if (h_ai_Released(g_noev) != &mb || mb.size != sizeof mono_pcm) FAIL("mono release");
    if (mono_pcm[0] != 8192 || mono_pcm[1] != -8192 || mono_pcm[2] != 16384 || mono_pcm[3] != -16384)
        FAIL("mono samples: %d %d %d %d", mono_pcm[0], mono_pcm[1], mono_pcm[2], mono_pcm[3]);
    h_ai_Close(g_noev);

    // 5. data_size and data_offset (page-aligned cap with smaller requested data_size at non-zero offset).
    // guest's stream received m4 from step 4's fan-out, so appending ob drains those 4 frames immediately.
    int16_t aligned[32];
    for (int i = 0; i < 32; i++) aligned[i] = 0x5555;
    aout_buf ob = {.ptr = aligned, .cap = sizeof aligned, .size = 4 * CH * sizeof(int16_t), .offset = 8};
    if (!h_ai_Append(guest, &ob)) FAIL("append offset/data_size buffer");
    if (h_ai_Released(guest) != &ob || ob.size != 16 || ob.offset != 8) FAIL("offset/data_size release: size=%llu off=%llu", (unsigned long long)ob.size, (unsigned long long)ob.offset);
    for (int i = 0; i < 4; i++) if (aligned[i] != 0x5555) FAIL("wrote before data_offset");
    if (aligned[4] != 8192 || aligned[5] != 8192 || aligned[6] != -8192 || aligned[7] != -8192 ||
        aligned[8] != 16384 || aligned[9] != 16384 || aligned[10] != -16384 || aligned[11] != -16384) FAIL("offset samples wrong");
    for (int i = 12; i < 32; i++) if (aligned[i] != 0x5555) FAIL("wrote past data_size");

    float four[4] = {0.25f, 0.25f, -0.25f, -0.25f};

    // 6. Odd capacity with size=0 rounds down to whole frames (30 bytes -> 7 stereo frames = 28 bytes).
    int16_t odd[16];
    memset(odd, 0x5a, sizeof odd);
    aout_buf oddb = {.ptr = odd, .cap = 30, .size = 0};
    if (!h_ai_Append(guest, &oddb)) FAIL("append odd buffer");
    float seven[7] = {0.5f, 0.5f, 0.5f, 0.5f, 0.5f, 0.5f, 0.5f};
    feed(seven, 7, 48000.0);
    if (h_ai_Released(guest) != &oddb || oddb.size != 28) FAIL("odd buffer size %llu != 28", (unsigned long long)oddb.size);
    if (odd[14] != 0x5a5a) FAIL("odd buffer wrote past frame boundary");

    // 7. Short read waits; FlushAudioInBuffers returns bool and preserves started state.
    if (h_ai_Flush(guest)) FAIL("FlushAudioInBuffers returned true with nothing pending");
    int16_t p1[10 * CH], p2[10 * CH];
    aout_buf pb1 = {.ptr = p1, .cap = sizeof p1}, pb2 = {.ptr = p2, .cap = sizeof p2};
    if (!h_ai_Append(guest, &pb1) || !h_ai_Append(guest, &pb2)) FAIL("append short buffers");
    if (!h_ai_Contains(guest, &pb1) || !h_ai_Contains(guest, &pb2)) FAIL("ContainsAudioInBuffer pending");
    float three[3] = {0.25f, -0.25f, 0.5f};
    feed(three, 3, 48000.0);
    if (h_ai_Released(guest)) FAIL("short buffer released early");
    sig_before = atomic_load(&g_sig);
    if (!h_ai_Flush(guest)) FAIL("FlushAudioInBuffers returned false with pending buffers");
    if (h_ai_State(guest) != STATE_STARTED) FAIL("FlushAudioInBuffers stopped the input");
    if (atomic_load(&g_sig) <= sig_before) FAIL("FlushAudioInBuffers did not signal event");
    if (!h_ai_Contains(guest, &pb1)) FAIL("ContainsAudioInBuffer false while in released queue");
    aout_buf *r1 = h_ai_Released(guest), *r2 = h_ai_Released(guest);
    if (r1 != &pb1 || pb1.size != 3 * CH * sizeof(int16_t) || r2 != &pb2 || pb2.size != 0)
        FAIL("flush sizes: %llu, %llu", (unsigned long long)pb1.size, (unsigned long long)pb2.size);
    if (h_ai_Contains(guest, &pb1) || h_ai_Contains(guest, &pb2)) FAIL("ContainsAudioInBuffer true after release");

    // 8. Total in-flight bound (pending + released <= AIN_QMAX) so flush/stop never drops or overflows.
    int16_t qdata[AIN_QMAX + 1][2];
    aout_buf qbufs[AIN_QMAX + 1];
    for (int i = 0; i <= AIN_QMAX; i++) {
        qbufs[i] = (aout_buf){.ptr = qdata[i], .cap = sizeof qdata[i], .size = sizeof qdata[i]};
    }
    for (int i = 0; i < AIN_QMAX; i++) if (!h_ai_Append(guest, &qbufs[i])) FAIL("queue fill %d", i);
    if (h_ai_Append(guest, &qbufs[AIN_QMAX])) FAIL("queue accepted %d+1 buffers", AIN_QMAX);
    // Complete first 16 without draining released; queue must still be full (16 released + 16 pending = 32).
    float sixteen[16] = {0};
    feed(sixteen, 16, 48000.0);
    if (h_ai_BufCount(guest) != AIN_QMAX - 16) FAIL("bufcount after half fill: %u", h_ai_BufCount(guest));
    if (h_ai_Append(guest, &qbufs[AIN_QMAX])) FAIL("append accepted when pending+released == AIN_QMAX");
    // Stop must flush all 16 remaining pending buffers without losing any.
    sig_before = atomic_load(&g_sig);
    h_ai_Stop(guest);
    if (h_ai_State(guest) != STATE_STOPPED || guest[3] != STATE_STOPPED) FAIL("StopAudioIn state");
    if (atomic_load(&g_sig) <= sig_before) FAIL("StopAudioIn did not signal event");
    for (int i = 0; i < AIN_QMAX; i++) {
        aout_buf *r = h_ai_Released(guest);
        if (r != &qbufs[i]) FAIL("stop drain %d: got %p want %p", i, (void *)r, (void *)&qbufs[i]);
    }
    if (h_ai_Released(guest)) FAIL("extra buffer after full drain");

    // 9. CloseAudioIn teardown and repeated open/close cycles (clean under ASan/TSan).
    h_ai_Close(guest);
    if (objmap_get(guest) || guest[3] != STATE_STOPPED) FAIL("CloseAudioIn left state open");
    for (int i = 0; i < 8; i++) {
        memset(guest, 0, sizeof guest);
        if (h_ai_OpenDef(guest, ev, param) != RES_OK || h_ai_Start(guest) != RES_OK) FAIL("cycle %d open/start", i);
        feed(four, 4, 48000.0);
        h_ai_Close(guest);
    }

    // 10. SDK 20+/21/22 InputStream: virtual device helpers, event-based OpenInputStream (threshold, AutoClear, DestroySystemEvent on Close),
    // PCM16/float + mono/stereo reads, and stream names.
    char dev_name[DM_AUDIO_INPUT_NAME_SIZE];
    vdev_props vprops;
    os_format fmt_pcm16_1 = {OS_PCM16, 1, RATE};
    os_format fmt_pcm16_2 = {OS_PCM16, 2, RATE};
    os_format fmt_float_1 = {OS_FLOAT, 1, RATE};
    os_format fmt_float_2 = {OS_FLOAT, 2, RATE};
    os_format fmt_bad_rate = {OS_PCM16, 1, 44100};
    os_format fmt_bad_ch = {OS_PCM16, 3, RATE};
    os_format fmt_bad_fmt = {99, 1, RATE};
    uint64_t is_g1[8] = {0}, is_g2[8] = {0}, is_g3[8] = {0}, is_g4[8] = {0};
    char is_ev[64] = {0};

    // Muted mode when DM_MIC is off: RawAudioIn is always listed, queryable, and opens muted without capture.
    assert(setenv("DM_MIC", "0", 1) == 0);
    char vlist[2][DM_AUDIO_INPUT_NAME_SIZE];
    memset(vlist, 0xaa, sizeof vlist);
    if (h_is_List(vlist, 2) != 1 || strcmp(vlist[0], VDEV_IN) || vlist[0][0x40]) FAIL("ListVirtualInputDevices with DM_MIC=0");
    if (h_is_List(vlist, 0) != 0 || h_is_List(NULL, 2) != 0) FAIL("ListVirtualInputDevices invalid args");
    memset(dev_name, 0xaa, sizeof dev_name);
    h_is_DefaultDev(dev_name);
    if (strcmp(dev_name, VDEV_IN) || dev_name[0x40]) FAIL("GetDefaultVirtualInputDevice with DM_MIC=0");
    memset(dev_name, 0xaa, sizeof dev_name);
    h_is_RawDevice(dev_name);
    if (strcmp(dev_name, VDEV_IN) || dev_name[0x40]) FAIL("GetTrueRawAudioInputDevice with DM_MIC=0");
    memset(&vprops, 0xbb, sizeof vprops);
    if (h_is_Props(&vprops, VDEV_IN) != RES_OK || strcmp(vprops.name, VDEV_IN) || vprops.min_ns != OS_MIN_NS || vprops.word_108 != 0)
        FAIL("GetVirtualInputDeviceProperties(RawAudioIn) with DM_MIC=0");
    if (h_is_Props(&vprops, DM_AUDIO_INPUT_DEVICE) == RES_OK || h_is_Props(&vprops, "OtherDevice") == RES_OK)
        FAIL("GetVirtualInputDeviceProperties accepted unknown device with DM_MIC=0");
    if (!h_is_FmtSupported(VDEV_IN, &fmt_pcm16_1) ||
        !h_is_FmtSupported(VDEV_IN, &fmt_pcm16_2) ||
        !h_is_FmtSupported(VDEV_IN, &fmt_float_1) ||
        !h_is_FmtSupported(VDEV_IN, &fmt_float_2))
        FAIL("IsVirtualInputDeviceStreamFormatSupported(RawAudioIn) rejected valid format with DM_MIC=0");
    if (h_is_FmtSupported(VDEV_IN, &fmt_bad_rate) ||
        h_is_FmtSupported(VDEV_IN, &fmt_bad_ch) ||
        h_is_FmtSupported(VDEV_IN, &fmt_bad_fmt) ||
        h_is_FmtSupported(DM_AUDIO_INPUT_DEVICE, &fmt_pcm16_1) ||
        h_is_FmtSupported("OtherDevice", &fmt_pcm16_1))
        FAIL("IsVirtualInputDeviceStreamFormatSupported accepted invalid input with DM_MIC=0");

    // Polling muted RawAudioIn: opens, starts, never fills, zeroes read buffer, stops, closes.
    if (h_is_Open(is_g1, NULL, 0, VDEV_IN, &fmt_pcm16_2, 16) != RES_OK || h_is_Start(is_g1) != RES_OK || h_is_State(is_g1) != DM_AUDIO_INPUT_STARTED)
        FAIL("muted RawAudioIn open/start");
    feed(four, 4, 48000.0);
    int16_t muted_pcm[8];
    memset(muted_pcm, 0x77, sizeof muted_pcm);
    if (h_is_Filled(is_g1) != 0 || h_is_Free(is_g1) != 16 || h_is_Read(is_g1, muted_pcm, 4) != 0) FAIL("muted RawAudioIn filled");
    for (int i = 0; i < 8; i++) if (muted_pcm[i] != 0) FAIL("muted RawAudioIn read did not zero buffer");
    h_is_Stop(is_g1);
    if (h_is_State(is_g1) != DM_AUDIO_INPUT_STOPPED) FAIL("muted RawAudioIn stop");
    h_is_Close(is_g1);

    // Event-based muted RawAudioIn: binds/destroys SystemEvent, never signals on feed.
    int mb0 = atomic_load(&g_bound), md0 = atomic_load(&g_destroyed), ms0 = atomic_load(&g_sig);
    if (h_is_OpenEv(is_g1, is_ev, NULL, 0, VDEV_IN, &fmt_pcm16_1, 16, 4) != RES_OK || h_is_Start(is_g1) != RES_OK)
        FAIL("muted RawAudioIn event open/start");
    if (atomic_load(&g_bound) != mb0 + 1 || atomic_load(&g_last_autoclear) != 1) FAIL("muted RawAudioIn event did not bind AutoClear");
    feed(four, 4, 48000.0);
    usleep(20000);
    if (atomic_load(&g_sig) != ms0 || h_is_Filled(is_g1) != 0) FAIL("muted RawAudioIn event fired or filled");
    h_is_Close(is_g1);
    if (atomic_load(&g_destroyed) != md0 + 1) FAIL("muted RawAudioIn event close did not destroy SystemEvent");
    if (h_is_Open(is_g1, NULL, 0, "OtherDevice", &fmt_pcm16_2, 16) == RES_OK ||
        h_is_OpenEv(is_g1, is_ev, NULL, 0, DM_AUDIO_INPUT_DEVICE, &fmt_pcm16_1, 16, 4) == RES_OK)
        FAIL("unknown device opened with DM_MIC=0");

    // Enabled: virtual device discovery, properties, and format checks on RawAudioIn.
    assert(setenv("DM_MIC", "1", 1) == 0);
    memset(vlist, 0xaa, sizeof vlist);
    if (h_is_List(vlist, 2) != 1 || strcmp(vlist[0], VDEV_IN)) FAIL("ListVirtualInputDevices with DM_MIC=1");
    if (h_is_List(vlist, 1) != 1 || strcmp(vlist[0], VDEV_IN)) FAIL("ListVirtualInputDevices with room for one");
    memset(dev_name, 0xaa, sizeof dev_name);
    h_is_DefaultDev(dev_name);
    if (strcmp(dev_name, VDEV_IN) || dev_name[0x40]) FAIL("GetDefaultVirtualInputDevice output");
    memset(dev_name, 0xaa, sizeof dev_name);
    h_is_RawDevice(dev_name);
    if (strcmp(dev_name, VDEV_IN) || dev_name[0x40]) FAIL("GetTrueRawAudioInputDevice output");
    memset(&vprops, 0xbb, sizeof vprops);
    if (h_is_Props(&vprops, VDEV_IN) != RES_OK || strcmp(vprops.name, VDEV_IN) || vprops.min_ns != OS_MIN_NS || vprops.word_108 != 0)
        FAIL("GetVirtualInputDeviceProperties output");
    if (h_is_Props(&vprops, "OtherDevice") == RES_OK) FAIL("GetVirtualInputDeviceProperties accepted unknown device");
    if (!h_is_FmtSupported(VDEV_IN, &fmt_pcm16_1) ||
        !h_is_FmtSupported(VDEV_IN, &fmt_pcm16_2) ||
        !h_is_FmtSupported(VDEV_IN, &fmt_float_1) ||
        !h_is_FmtSupported(VDEV_IN, &fmt_float_2))
        FAIL("IsVirtualInputDeviceStreamFormatSupported rejected supported format");
    if (h_is_FmtSupported(VDEV_IN, &fmt_bad_rate) ||
        h_is_FmtSupported(VDEV_IN, &fmt_bad_ch) ||
        h_is_FmtSupported(VDEV_IN, &fmt_bad_fmt) ||
        h_is_FmtSupported("OtherDevice", &fmt_pcm16_1))
        FAIL("IsVirtualInputDeviceStreamFormatSupported accepted invalid input");

    // Event-based OpenInputStream validation and threshold signaling.
    if (h_is_OpenEv(is_g1, NULL, NULL, 0, VDEV_IN, &fmt_pcm16_1, 16, 4) == RES_OK) FAIL("OpenInputStream(event) accepted NULL event");
    if (h_is_OpenEv(is_g1, is_ev, NULL, 0, VDEV_IN, &fmt_pcm16_1, 16, -1) == RES_OK) FAIL("OpenInputStream(event) accepted negative threshold");
    if (h_is_OpenEv(is_g1, is_ev, NULL, 0, VDEV_IN, &fmt_pcm16_1, 16, 17) == RES_OK) FAIL("OpenInputStream(event) accepted threshold > capacity");

    int b0 = atomic_load(&g_bound), d0 = atomic_load(&g_destroyed);
    if (h_is_OpenEv(is_g1, is_ev, NULL, 0, VDEV_IN, &fmt_pcm16_1, 16, 6) != RES_OK) FAIL("OpenInputStream(event) mono PCM16");
    if (atomic_load(&g_bound) != b0 + 1 || atomic_load(&g_last_autoclear) != 1) FAIL("OpenInputStream(event) did not bind AutoClear event");
    if (h_is_Open(is_g2, NULL, 0, VDEV_IN, &fmt_pcm16_2, 16) != RES_OK) FAIL("OpenInputStream stereo PCM16");
    if (h_is_Open(is_g3, NULL, 0, VDEV_IN, &fmt_float_1, 16) != RES_OK) FAIL("OpenInputStream mono float");
    if (h_is_Open(is_g4, NULL, 0, VDEV_IN, &fmt_float_2, 16) != RES_OK) FAIL("OpenInputStream stereo float");

    os_format got_f = h_is_Format(is_g4);
    if (got_f.format != OS_FLOAT || got_f.channels != 2 || got_f.rate != RATE) FAIL("GetInputStreamFormat mismatch");

    // Stream names (default empty, set/get, truncation at 63 chars).
    char sname[ISTREAM_NAME];
    memset(sname, 0x55, sizeof sname);
    h_is_GetName(sname, is_g1);
    if (sname[0] != '\0') FAIL("default InputStreamName not empty");
    h_is_SetName(is_g1, "NoiseReductionMic");
    h_is_GetName(sname, is_g1);
    if (strcmp(sname, "NoiseReductionMic")) FAIL("GetInputStreamName mismatch: %s", sname);
    char long_name[80];
    memset(long_name, 'X', sizeof long_name);
    h_is_SetName(is_g1, long_name);
    h_is_GetName(sname, is_g1);
    if (strlen(sname) != ISTREAM_NAME - 1 || sname[ISTREAM_NAME - 1] != '\0') FAIL("long InputStreamName not truncated");

    if (h_is_Start(is_g1) != RES_OK || h_is_Start(is_g2) != RES_OK || h_is_Start(is_g3) != RES_OK || h_is_Start(is_g4) != RES_OK)
        FAIL("StartInputStream failed");

    // Feed 3 frames (< threshold 6): event must not fire yet.
    int sig0 = atomic_load(&g_sig);
    float f3[3] = {0.25f, -0.25f, 0.5f};
    feed(f3, 3, 48000.0);
    usleep(20000);
    if (atomic_load(&g_sig) != sig0) FAIL("event fired below threshold (filled=3 < 6)");

    // Feed 3 more frames (filled=6 >= threshold 6): event must fire.
    float f3b[3] = {-0.5f, 0.125f, -0.125f};
    feed(f3b, 3, 48000.0);
    if (!wait_for_signals(sig0, 1000)) FAIL("event did not fire once filled >= threshold");

    int16_t r_p1[8], r_p2[16];
    float r_f1[8], r_f2[16];
    memset(r_p1, 0x77, sizeof r_p1); memset(r_p2, 0x77, sizeof r_p2);
    memset(r_f1, 0x77, sizeof r_f1); memset(r_f2, 0x77, sizeof r_f2);
    if (h_is_Read(is_g1, r_p1, 8) != 6 || h_is_Read(is_g2, r_p2, 8) != 6 ||
        h_is_Read(is_g3, r_f1, 8) != 6 || h_is_Read(is_g4, r_f2, 8) != 6)
        FAIL("InputStream read frame count mismatch");
    if (r_p1[0] != 8192 || r_p1[1] != -8192 || r_p1[2] != 16384 || r_p1[6] != 0 || r_p1[7] != 0) FAIL("mono PCM16 read mismatch");
    if (r_p2[0] != 8192 || r_p2[1] != 8192 || r_p2[2] != -8192 || r_p2[3] != -8192 || r_p2[12] != 0 || r_p2[15] != 0) FAIL("stereo PCM16 read mismatch");
    if (r_f1[0] != 0.25f || r_f1[1] != -0.25f || r_f1[2] != 0.5f || r_f1[6] != 0.0f || r_f1[7] != 0.0f) FAIL("mono float read mismatch");
    if (r_f2[0] != 0.25f || r_f2[1] != 0.25f || r_f2[2] != -0.25f || r_f2[3] != -0.25f || r_f2[12] != 0.0f || r_f2[15] != 0.0f) FAIL("stereo float read mismatch");

    // CloseInputStream destroys the event-based stream's SystemEvent, and leaves polling streams alone.
    h_is_Close(is_g2); h_is_Close(is_g3); h_is_Close(is_g4);
    if (atomic_load(&g_destroyed) != d0) FAIL("polling CloseInputStream destroyed an event");
    h_is_Close(is_g1);
    if (atomic_load(&g_destroyed) != d0 + 1) FAIL("event-based CloseInputStream did not destroy SystemEvent");

    // Repeated event-based open/start/feed/close cycles (clean under ASan/TSan).
    for (int i = 0; i < 8; i++) {
        if (h_is_OpenEv(is_g1, is_ev, NULL, 0, VDEV_IN, &fmt_float_1, 16, 4) != RES_OK || h_is_Start(is_g1) != RES_OK)
            FAIL("InputStream event cycle %d open/start", i);
        feed(four, 4, 48000.0);
        h_is_Close(is_g1);
    }
    if (atomic_load(&g_destroyed) != d0 + 9) FAIL("event-based cycle destroy count");

    puts("audio in & input stream: opt-in, opens, event-driven FIFO/threshold, formats, names, flush, stop and queue bounds: PASS");
    return 0;
}
