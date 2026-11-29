// hle_audio.c unit test: the legacy AudioIn (audin) buffer queue on the host microphone.
// The host lists its one virtual input; all three opens succeed and answer the format the open accepted; appended
// buffers come back in append order, filled with PCM16 at the requested channel count, each exactly once and never
// past its declared size; a buffer that is not full yet waits (no partial release) until more frames arrive, and
// Stop/Flush release what was captured; the release event fires; and a machine with no input device (or DM_MIC=0)
// answers as before: an empty list and failed opens.
#include "../hle_audio.c"
#include <assert.h>
#include <time.h>
__thread _Atomic int dm_host_work;   // defined by the graphics host in a full build
uint64_t now_ns(void) { struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t); return (uint64_t)t.tv_sec * 1000000000ull + t.tv_nsec; }
static struct { const void *k; void *v; } om[8];
void *objmap_get(const void *k) { for (int i = 0; i < 8; i++) if (om[i].k == k) return om[i].v; return NULL; }
void objmap_put(const void *k, void *v) { for (int i = 0; i < 8; i++) if (!om[i].k) { om[i].k = k; om[i].v = v; return; } }
void *objmap_del(const void *k) { for (int i = 0; i < 8; i++) if (om[i].k == k) { om[i].k = 0; return om[i].v; } return NULL; }
static _Atomic int g_sig;
void hle_signal_system_event(void *g) { (void)g; atomic_fetch_add_explicit(&g_sig, 1, memory_order_seq_cst); }
void hle_bind_system_event(void *g, int autoclear) { (void)g; (void)autoclear; }
module_t *module_of(const void *p) { (void)p; return NULL; }
int dm_guest_as_contains(uintptr_t a) { (void)a; return 0; }
void dm_host_helper_qos(qos_class_t q) { (void)q; }

// A microphone is present with two channels; the test feeds PCM through the real capture core.
static int device_available = 1;
int dm_audio_input_platform_device_available(void) { return device_available; }
int dm_audio_input_platform_prepare(void) { return device_available ? 0 : -1; }
int dm_audio_input_platform_start(void) { return device_available ? 0 : -1; }
void dm_audio_input_platform_close(void) { }
int dm_audio_input_platform_failed(void) { return !device_available; }
int dm_audio_input_platform_route_changed(void) { return 0; }
void dm_audio_input_platform_info(char name[0x100], char uid[0x100], double *sample_rate, int *channels) {
    if (name) snprintf(name, 0x100, "BlackHole 2ch");
    if (uid) snprintf(uid, 0x100, "BlackHole2ch_UID");
    if (sample_rate) *sample_rate = 48000.0;
    if (channels) *channels = 2;
}

static void feed(const float *samples, uint32_t n, double rate) {
    const float *planes[] = { samples };
    dm_audio_input_process(planes, 1, n, rate);
}

// DM_MIC_LOG's lines, captured instead of printed: the host points dm_audio_input_log at its log file.
static char g_ain_log[8192];
static void capture_line(const char *line) { strlcat(g_ain_log, line, sizeof g_ain_log); strlcat(g_ain_log, "\n", sizeof g_ain_log); }

#define FAIL(...) do { printf("FAIL " __VA_ARGS__); puts(""); return 1; } while (0)

// The pump thread services every 5 ms while recording; poll the released queue for long enough.
static dm_ain_buffer *released_within(void *g, int ms) {
    uint64_t until = now_ns() + (uint64_t)ms * 1000000ull;
    dm_ain_buffer *b;
    while (now_ns() < until) {
        if ((b = h_ai_Released(g))) return b;
        usleep(2000);
    }
    return h_ai_Released(g);
}

static void params(uint8_t param[8], int rate, int channels) {
    memset(param, 0, 8);
    *(int32_t *)param = rate;
    *(uint16_t *)(param + 4) = (uint16_t)channels;
}

int main(void) {
    assert(setenv("DM_MIC", "1", 1) == 0);
    assert(setenv("DM_MIC_LOG", "1", 1) == 0);   // the reports are captured below, not printed
    dm_audio_input_log = capture_line;
    uint8_t param[8], high[8];
    params(param, 48000, 2);
    params(high, 44100, 2);

    // The list holds one name; opens answer 48 kHz, the requested channels, PCM16, stopped.
    char info[0x100];
    memset(info, 0xee, sizeof info);
    if (h_ai_List(info, 1) != 1 || strcmp(info, DM_AUDIO_INPUT_DEVICE) || info[0x40]) FAIL("ListAudioIns: count/name");
    if (h_ai_List(info, 0) != 0) FAIL("ListAudioIns accepted a zero-length array");
    char g[0x40] = {0}, ev[64];
    if (h_ai_Open(g, ev, DM_AUDIO_INPUT_DEVICE, param) != RES_OK) FAIL("OpenAudioIn");
    if (*(uint32_t *)g != RATE || ((uint32_t *)g)[1] != 2 || ((uint32_t *)g)[2] != FMT_PCM16 || ((uint32_t *)g)[3] != AIN_STOPPED)
        FAIL("the guest AudioIn fields: %u %u %u %u", ((uint32_t *)g)[0], ((uint32_t *)g)[1], ((uint32_t *)g)[2], ((uint32_t *)g)[3]);
    if (h_ai_Ch(g) != 2 || h_ai_Rate(g) != RATE || h_ai_Fmt(g) != FMT_PCM16 || h_ai_State(g) != AIN_STOPPED) FAIL("the format getters");
    if (h_ai_Start(g) != RES_OK || h_ai_State(g) != AIN_STARTED) FAIL("StartAudioIn");
    // The other two opens succeed too (no event, and the default device).
    char noev[0x40] = {0}, def[0x40] = {0};
    if (h_ai_OpenNoEv(noev, DM_AUDIO_INPUT_DEVICE, param) != RES_OK || h_ai_Ch(noev) != 2) FAIL("OpenAudioIn without an event");
    if (h_ai_OpenDef(def, ev, param) != RES_OK || h_ai_State(def) != AIN_STOPPED) FAIL("OpenDefaultAudioIn");
    h_ai_Close(noev); h_ai_Close(def);

    // Order: three 4-frame buffers, 12 frames of capture, each back once in append order.
    enum { FRAMES = 4, CH = 2 };
    int16_t data[3][FRAMES * CH];
    dm_ain_buffer buffers[3] = {
        {.ptr = data[0], .cap = sizeof data[0]}, {.ptr = data[1], .cap = sizeof data[1]}, {.ptr = data[2], .cap = sizeof data[2]}
    };
    for (int i = 0; i < 3; i++) if (!h_ai_Append(g, &buffers[i])) FAIL("append %d", i);
    if (h_ai_BufCount(g) != 3) FAIL("buffer count after appends: %u", h_ai_BufCount(g));
    float samples[FRAMES * 3];
    for (int i = 0; i < FRAMES * 3; i++) samples[i] = (float)(i + 1) / 32.0f;
    int signals = atomic_load(&g_sig);
    feed(samples, FRAMES * 3, 48000);
    for (int i = 0; i < 3; i++) {
        dm_ain_buffer *b = released_within(g, 3000);
        if (b != &buffers[i]) FAIL("released buffer %d is %p, want %p (append order)", i, (void *)b, (void *)&buffers[i]);
        if (b->size != sizeof data[0]) FAIL("buffer %d: data size %llu, want %zu", i, (unsigned long long)b->size, sizeof data[0]);
        for (int f = 0; f < FRAMES; f++) {
            int expected = (int)(samples[i * FRAMES + f] * 32768.0f);
            for (int c = 0; c < CH; c++)
                if (abs((int)data[i][f * CH + c] - expected) > 1) FAIL("buffer %d frame %d channel %d: %d, want %d", i, f, c, data[i][f * CH + c], expected);
        }
    }
    if (h_ai_Released(g)) FAIL("the same buffer came back twice, or a fourth one");
    if (atomic_load(&g_sig) <= signals) FAIL("the release event never fired");
    if (h_ai_BufCount(g) != 0) FAIL("buffer count after release: %u", h_ai_BufCount(g));

    // DM_MIC_LOG=1: one line a second with the device and format, the buffer size and a non-silent RMS. The
    // first report came before these buffers were appended, so wait for the next one.
    usleep(1200000);
    if (!strstr(g_ain_log, "audio in: device=\"BlackHole 2ch\" device_rate=48000 device_channels=2 stream=PCM16 2 ch 48000 Hz"))
        FAIL("the AudioIn report's device and format: %s", g_ain_log);
    if (!strstr(g_ain_log, "last=4 frames (16 bytes, 16 filled)")) FAIL("the AudioIn report's buffer size");
    const char *report = strstr(g_ain_log, "last=4 frames (16 bytes, 16 filled)");
    const char *rms = report ? strstr(report, "rms=") : NULL;
    if (!rms || !strncmp(rms, "rms=-120.0", 10)) FAIL("the AudioIn report's RMS: %.160s", report ? report : "");
    if (!strstr(g_ain_log, "audio input: device=\"BlackHole 2ch\"") || !strstr(g_ain_log, "queue=8192 frames (16384 bytes)"))
        FAIL("the capture queue report's device and queue");

    // Short read: a 10-frame buffer takes 3 frames and stays pending (not released early, no zero tail).
    int16_t partial[10 * CH];
    dm_ain_buffer pb = {.ptr = partial, .cap = sizeof partial};
    if (!h_ai_Append(g, &pb) || !h_ai_Contains(g, &pb)) FAIL("append the partial buffer");
    float three[3] = {0.25f, -0.25f, 0.5f};
    feed(three, 3, 48000);
    usleep(30000);
    if (h_ai_Released(g)) FAIL("a buffer came back before it was full");
    if (h_ai_BufCount(g) != 1) FAIL("the partial buffer left the pending queue");
    float rest[7];
    for (int i = 0; i < 7; i++) rest[i] = 0.125f;
    feed(rest, 7, 48000);
    dm_ain_buffer *b = released_within(g, 3000);
    if (b != &pb || pb.size != sizeof partial) FAIL("the filled buffer: %p, data size %llu", (void *)b, (unsigned long long)pb.size);
    if (partial[0] != 8192 || partial[1] != 8192 || partial[2] != -8192 || partial[4] != 16384) FAIL("the partial buffer's samples: %d %d %d %d", partial[0], partial[1], partial[2], partial[4]);
    if (h_ai_Contains(g, &pb)) FAIL("a released buffer is still reported contained");

    // A buffer whose size is not a whole number of frames: 30 bytes at two channels is 7 frames, and 7 frames is
    // all it gets (28 bytes), never the 8th frame that would not fit.
    int16_t odd[16];
    dm_ain_buffer ob = {.ptr = odd, .cap = 30};
    if (!h_ai_Append(g, &ob)) FAIL("append the odd-sized buffer");
    float seven[7] = {0.5f, 0.5f, 0.5f, 0.5f, 0.5f, 0.5f, 0.5f};
    feed(seven, 7, 48000);
    b = released_within(g, 3000);
    if (b != &ob || ob.size != 28) FAIL("the odd-sized buffer: %p, data size %llu (want 28 <= 30)", (void *)b, (unsigned long long)ob.size);

    // Stop releases what a pending buffer captured (a short buffer), and the event fires for it.
    int16_t tail[100];
    dm_ain_buffer tb = {.ptr = tail, .cap = sizeof tail};
    if (!h_ai_Append(g, &tb)) FAIL("append before stop");
    float five[5] = {0.5f, 0.5f, 0.5f, 0.5f, 0.5f};
    feed(five, 5, 48000);
    usleep(30000);
    signals = atomic_load(&g_sig);
    h_ai_Stop(g);
    if (h_ai_State(g) != AIN_STOPPED) FAIL("state after StopAudioIn");
    b = h_ai_Released(g);
    if (b != &tb || tb.size != 5 * CH * 2) FAIL("Stop did not release the pending buffer with its 5 frames: %p, %llu", (void *)b, (unsigned long long)tb.size);
    if (atomic_load(&g_sig) <= signals) FAIL("StopAudioIn did not signal the release event");
    h_ai_Close(g);
    if (objmap_get(g)) FAIL("CloseAudioIn left the host object open");

    // No device, then DM_MIC=0: the list is empty and every open fails, as before microphones.
    device_available = 0;
    char gone[0x40] = {0};
    if (h_ai_List(info, 1) != 0 || h_ai_Open(gone, ev, DM_AUDIO_INPUT_DEVICE, param) == RES_OK || objmap_get(gone))
        FAIL("a machine with no input device still listed or opened one");
    device_available = 1;
    if (setenv("DM_MIC", "0", 1)) FAIL("setenv");
    memset(gone, 0, sizeof gone);
    if (h_ai_List(info, 1) != 0 || h_ai_Open(gone, ev, DM_AUDIO_INPUT_DEVICE, param) == RES_OK || objmap_get(gone))
        FAIL("DM_MIC=0 still listed or opened an input");
    if (setenv("DM_MIC", "1", 1)) FAIL("setenv");

    // A rate audin does not take fails with the SDK's invalid-sample-rate result.
    char bad[0x40] = {0};
    if (h_ai_Open(bad, NULL, DM_AUDIO_INPUT_DEVICE, high) == RES_OK || objmap_get(bad)) FAIL("a 44.1 kHz AudioIn opened");

    puts("audio in: list, the three opens, buffer order, short reads, size limit, stop flush and release event: PASS");
    return 0;
}

void dm_audio_device_changed(void) {}   // renderer notification delivery is checked by t_audren_work
