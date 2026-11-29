// Real CoreAudio, no mocks: the host's legacy AudioIn (audin) on the default Mac input device. Lists the device,
// opens 48 kHz stereo, appends 100 ms buffers and prints what comes back with its RMS and peak; run with
// t_mic_tone playing into the same device to see the microphone path pick the tone up. Not part of `run`.
// usage: t_audio_in_live [seconds]
#include "../hle_audio.c"
#include <assert.h>
#include <time.h>
__thread _Atomic int dm_host_work;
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

int main(int argc, char **argv) {
    setenv("DM_MIC", "1", 1);
    int seconds = argc > 1 ? atoi(argv[1]) : 5;
    char info[0x100] = {0};
    int count = h_ai_List(info, 1);
    printf("ListAudioIns: %d device(s), first \"%s\"\n", count, info);
    if (!count) return 2;
    uint8_t param[8] = {0}; *(int32_t *)param = 48000; *(uint16_t *)(param + 4) = 2;
    char object[0x40] = {0}, event[64];
    Result result = h_ai_Open(object, event, info, param);
    printf("OpenAudioIn: %#x, channels %d, rate %d, format %d, state %d\n", result, h_ai_Ch(object), h_ai_Rate(object), h_ai_Fmt(object), h_ai_State(object));
    if (result) return 1;
    result = h_ai_Start(object);
    printf("StartAudioIn: %#x, state %d\n", result, h_ai_State(object));
    if (result) { h_ai_Close(object); return 1; }
    enum { FRAMES = 4800 };
    static int16_t pcm[FRAMES * 2];
    double loudest = 0.0;
    for (int i = 0; i < seconds * 10; i++) {
        dm_ain_buffer buffer = {.ptr = pcm, .cap = sizeof pcm};
        if (!h_ai_Append(object, &buffer)) { puts("AppendAudioInBuffer refused"); break; }
        dm_ain_buffer *released = NULL;
        uint64_t until = now_ns() + 1000000000ull;
        while (now_ns() < until && !(released = h_ai_Released(object))) usleep(2000);
        if (!released) { puts("no buffer released within 1 s"); break; }
        double squares = 0.0; int peak = 0;
        const int16_t *samples = released->ptr;
        size_t n = released->size / sizeof *samples;
        for (size_t k = 0; k < n; k++) { int v = samples[k]; squares += (double)v * v; if (abs(v) > peak) peak = abs(v); }
        double rms = n ? sqrt(squares / (double)n) / 32768.0 : 0.0;
        if (rms > loudest) loudest = rms;
        printf("buffer %d: %llu bytes (%zu frames), rms %.1f dBFS, peak %.1f dBFS, events %d\n",
               i, (unsigned long long)released->size, n / 2,
               rms > 0.0 ? 20.0 * log10(rms) : -120.0, peak ? 20.0 * log10(peak / 32768.0) : -120.0,
               atomic_load(&g_sig));
    }
    printf("loudest block: %.1f dBFS\n", loudest > 0.0 ? 20.0 * log10(loudest) : -120.0);
    h_ai_Close(object);
    return 0;
}

void dm_audio_device_changed(void) {}   // renderer notification delivery is checked by t_audren_work
