#include "../audio_input.c"
#include <assert.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static int device_available = 1, prepare_result, start_result, route_changed, render_failed;
static unsigned prepares, starts, closes, session_releases, listens, input_device_changes;

void dm_audio_input_platform_listen(void) { listens++; }
void dm_audio_input_device_changed(void) { input_device_changes++; }
int dm_audio_input_platform_device_available(void) { return device_available; }
int dm_audio_input_platform_prepare(void) { prepares++; return device_available ? prepare_result : -1; }
int dm_audio_input_platform_start(void) { starts++; return start_result; }
void dm_audio_input_platform_close(void) { closes++; render_failed = 0; }
void dm_audio_input_platform_session_release(void) { session_releases++; }
int dm_audio_input_platform_failed(void) { return render_failed; }
int dm_audio_input_platform_route_changed(void) { return route_changed || render_failed; }
void dm_audio_input_platform_info(char name[0x100], char uid[0x100], double *sample_rate, int *channels) {
    if (name) snprintf(name, 0x100, "synthetic input");
    if (uid) snprintf(uid, 0x100, "synthetic.uid");
    if (sample_rate) *sample_rate = 48000.0;
    if (channels) *channels = 1;
}

static void feed(const float *samples, uint32_t n, double rate) {
    const float *planes[] = { samples };
    dm_audio_input_process(planes, 1, n, rate);
}

static void test_fanout_and_polling(void) {
    float samples[12];
    for (int i = 0; i < 12; i++) samples[i] = i / 16.0f;
    dm_audio_input_stream *a = dm_audio_input_open(DM_AUDIO_INPUT_PCM16, 1, 48000, 8);
    dm_audio_input_stream *b = dm_audio_input_open(DM_AUDIO_INPUT_PCM16, 1, 48000, 8);
    assert(a && b && dm_audio_input_state(a) == 1 && dm_audio_input_capacity(a) == 8);
    assert(dm_audio_input_start(a) == 0 && dm_audio_input_start(b) == 0 && starts == 1);
    feed(samples, 12, 48000);
    assert(dm_audio_input_filled(a) == 8 && dm_audio_input_free(a) == 0);
    int16_t aa[8], bb[8];
    assert(dm_audio_input_read(a, aa, 8) == 8);
    assert(dm_audio_input_read(b, bb, 8) == 8);
    assert(memcmp(aa, bb, sizeof aa) == 0);
    for (int i = 0; i < 8; i++) assert(aa[i] == (int16_t)(samples[i] * 32768.0f));  // full queue drops newest frames
    dm_audio_input_purge(a);
    assert(dm_audio_input_filled(a) == 0);
    dm_audio_input_stop(a);
    assert(dm_audio_input_state(a) == 1);
    unsigned before = closes;
    dm_audio_input_stop(b);
    assert(dm_audio_input_state(b) == INPUT_STOPPED && closes == before + 1);
    dm_audio_input_close(a);
    dm_audio_input_close(b);
    assert(closes == before + 1);
}

static void test_conversion_and_gain(void) {
    const uint32_t input_frames = 44101;  // one second plus one source sample
    float *input = malloc(input_frames * sizeof *input);
    assert(input);
    for (uint32_t i = 0; i < input_frames; i++) input[i] = 0.25f;
    dm_audio_input_stream *s = dm_audio_input_open(DM_AUDIO_INPUT_PCM16, 1, 48000, 48064);
    assert(s && dm_audio_input_start(s) == 0);
    dm_audio_input_set_gain(s, 2.0f);
    feed(input, input_frames, 44100.0);
    int converted = dm_audio_input_filled(s);
    assert(converted == 48001);  // one second plus one source sample becomes one second plus one target sample
    assert(dm_audio_input_gain(s) == 2.0f);
    int16_t *output = malloc(48001 * sizeof *output);
    assert(output && dm_audio_input_read(s, output, 48001) == 48001);
    for (int i = 0; i < 48001; i++) assert(output[i] == 16384);
    dm_audio_input_close(s);
    free(output); free(input);
}

static void test_microphone_gain_preserves_headroom(void) {
    assert(unsetenv("DM_MIC_GAIN") == 0);
    assert(input_user_gain() == 1.0f);
    assert(setenv("DM_MIC_GAIN", "bad", 1) == 0);
    assert(input_user_gain() == 1.0f);
    assert(setenv("DM_MIC_GAIN", "0.5", 1) == 0);
    assert(input_user_gain() == 1.0f);
    assert(setenv("DM_MIC_GAIN", "4", 1) == 0);
    enum { FRAMES = 480 };
    float samples[FRAMES];
    const float amplitude = 0.05011872f;  // -26 dBFS peak
    for (int i = 0; i < FRAMES; i++) samples[i] = amplitude * sinf((float)(2.0 * 3.141592653589793 * 1000.0 * i / 48000.0));
    dm_audio_input_stream *s = dm_audio_input_open(DM_AUDIO_INPUT_PCM16, 1, 48000, FRAMES);
    assert(s && dm_audio_input_start(s) == 0);
    feed(samples, FRAMES, 48000.0);
    int16_t output[FRAMES];
    assert(dm_audio_input_read(s, output, FRAMES) == FRAMES);
    double squares = 0.0; int peak = 0;
    for (int i = 0; i < FRAMES; i++) {
        int value = output[i]; int magnitude = value < 0 ? -value : value;
        if (magnitude > peak) peak = magnitude;
        squares += (double)value * value;
    }
    double peak_level = (double)peak / 32768.0;
    double rms_level = sqrt(squares / FRAMES) / 32768.0;
    assert(peak_level > 0.19 && peak_level < 0.21);  // -26 dBFS + 12 dB = about -14 dBFS peak
    assert(rms_level > 0.14 && rms_level < 0.15);
    dm_audio_input_close(s);

    assert(setenv("DM_MIC_GAIN", "8", 1) == 0);
    const float loud = 0.4f;
    dm_audio_input_stream *limited = dm_audio_input_open(DM_AUDIO_INPUT_PCM16, 1, 48000, 8);
    assert(limited && dm_audio_input_start(limited) == 0);
    feed(&loud, 1, 48000.0);
    assert(dm_audio_input_read(limited, output, 1) == 1);
    assert(output[0] < INT16_MAX && output[0] > 32000);  // soft limiter stays in range without hard clipping
    dm_audio_input_close(limited);
    assert(unsetenv("DM_MIC_GAIN") == 0);
}

static void test_rollover(void) {
    enum { CAPACITY = 4800, BEFORE_WRAP = 1000 };
    dm_audio_input_stream *s = dm_audio_input_open(DM_AUDIO_INPUT_PCM16, 1, 48000, CAPACITY);
    assert(s && dm_audio_input_start(s) == 0 && dm_audio_input_capacity(s) == CAPACITY);
    uint32_t cursor = UINT32_MAX - BEFORE_WRAP + 1;
    atomic_store(&s->head, cursor);
    atomic_store(&s->tail, cursor);
    float samples[CAPACITY + 1];
    for (int i = 0; i <= CAPACITY; i++) samples[i] = i < BEFORE_WRAP ? 0.125f : 0.25f;
    feed(samples, CAPACITY + 1, 48000);
    assert(dm_audio_input_filled(s) == CAPACITY && dm_audio_input_free(s) == 0);
    int16_t out[CAPACITY];
    assert(dm_audio_input_read(s, out, CAPACITY) == CAPACITY);
    for (int i = 0; i < CAPACITY; i++) assert(out[i] == (int16_t)(samples[i] * 32768.0f));
    assert(dm_audio_input_filled(s) == 0);
    dm_audio_input_close(s);
}

static void test_opt_in_and_start_failure(void) {
    unsetenv("DM_MIC");
    assert(!dm_audio_input_available() && !dm_audio_input_open(DM_AUDIO_INPUT_PCM16, 1, 48000, 8));
    assert(setenv("DM_MIC", "0", 1) == 0);
    assert(!dm_audio_input_available());
    assert(setenv("DM_MIC", "1", 1) == 0);
    device_available = 0;
    assert(!dm_audio_input_available() && !dm_audio_input_open(DM_AUDIO_INPUT_PCM16, 1, 48000, 8));

    device_available = 1;
    prepare_result = -1;
    unsigned before = prepares;
    dm_audio_input_stream *s = dm_audio_input_open(DM_AUDIO_INPUT_PCM16, 1, 48000, 8);
    assert(s && prepares == before);  // Open allocates a queue. Start takes the device.
    assert(dm_audio_input_start(s) != 0 && prepares == before + 1);
    assert(dm_audio_input_state(s) == INPUT_STOPPED);
    prepare_result = 0;
    start_result = -1;
    assert(dm_audio_input_start(s) != 0 && dm_audio_input_state(s) == INPUT_STOPPED);
    start_result = 0;
    assert(dm_audio_input_start(s) == 0 && dm_audio_input_state(s) == INPUT_STARTED);
    dm_audio_input_close(s);
}

static void test_route_recovery(void) {
    dm_audio_input_stream *a = dm_audio_input_open(DM_AUDIO_INPUT_PCM16, 1, 48000, 8);
    dm_audio_input_stream *b = dm_audio_input_open(DM_AUDIO_INPUT_PCM16, 1, 48000, 8);
    assert(a && b && dm_audio_input_start(a) == 0 && dm_audio_input_start(b) == 0);

    unsigned before = starts;
    dm_audio_input_route_changed();  // a different device on the bus changed
    assert(starts == before);
    route_changed = 1;
    dm_audio_input_route_changed();
    assert(starts == before + 1 && dm_audio_input_state(a) == INPUT_STARTED);

    device_available = 0;
    dm_audio_input_route_changed();
    assert(!dm_audio_input_available() && dm_audio_input_state(a) == INPUT_STOPPED && dm_audio_input_state(b) == INPUT_STOPPED);
    int16_t output[2] = {123, 123};
    assert(dm_audio_input_read(a, output, 2) == 0 && output[0] == 0 && output[1] == 0);
    dm_audio_input_stop(b);   // a stop during the outage cancels its pending restart
    device_available = 1;
    dm_audio_input_route_changed();
    route_changed = 0;
    assert(starts == before + 2 && dm_audio_input_state(a) == INPUT_STARTED && dm_audio_input_state(b) == INPUT_STOPPED);
    float signal[2] = {0.5f, -0.5f};
    feed(signal, 2, 48000);
    assert(dm_audio_input_read(a, output, 2) == 2 && output[0] == 16384 && output[1] == -16384);
    assert(dm_audio_input_filled(b) == 0);

    render_failed = 1;
    assert(dm_audio_input_state(a) == INPUT_STOPPED);
    assert(dm_audio_input_start(a) == 0 && starts == before + 3 && dm_audio_input_state(a) == INPUT_STARTED);
    dm_audio_input_close(a);
    dm_audio_input_close(b);
    dm_audio_input_route_changed();
    assert(starts == before + 3);
}

static _Atomic int notify_calls;
static void on_notify(void *ctx) {
    assert(ctx == &notify_calls);
    atomic_fetch_add_explicit(&notify_calls, 1, memory_order_relaxed);
}

static void test_notify_hook(void) {
    atomic_store(&notify_calls, 0);
    dm_audio_input_stream *s = dm_audio_input_open(DM_AUDIO_INPUT_PCM16, 1, 48000, 16);
    assert(s && dm_audio_input_start(s) == 0);
    dm_audio_input_set_notify(s, on_notify, &notify_calls);
    float two[2] = {0.25f, -0.25f};
    feed(two, 2, 48000.0);
    assert(atomic_load(&notify_calls) == 1);
    dm_audio_input_set_notify(s, NULL, NULL);
    feed(two, 2, 48000.0);
    assert(atomic_load(&notify_calls) == 1);
    dm_audio_input_close(s);
}

static void test_watch_and_device_notifications(void) {
    unsigned l0 = listens, c0 = input_device_changes;
    dm_audio_input_watch();
    assert(listens == l0 + 1);
    assert(setenv("DM_MIC", "1", 1) == 0);
    dm_audio_input_route_changed();
    assert(input_device_changes == c0 + 1);
    assert(setenv("DM_MIC", "0", 1) == 0);
    dm_audio_input_route_changed();
    assert(input_device_changes == c0 + 1);
    assert(unsetenv("DM_MIC") == 0);
    dm_audio_input_route_changed();
    assert(input_device_changes == c0 + 1);
    assert(setenv("DM_MIC", "1", 1) == 0);
}

static void test_muted_stream(void) {
    assert(setenv("DM_MIC", "0", 1) == 0);
    device_available = 0;
    render_failed = 1;
    unsigned p0 = prepares, s0 = starts, c0 = closes;

    assert(!dm_audio_input_open_muted(0, 1, 48000, 16));
    assert(!dm_audio_input_open_muted(DM_AUDIO_INPUT_PCM16, 2, 48000, 16));
    assert(!dm_audio_input_open_muted(DM_AUDIO_INPUT_PCM16, 1, 44100, 16));
    assert(!dm_audio_input_open_muted(DM_AUDIO_INPUT_PCM16, 1, 48000, 0));

    dm_audio_input_stream *m = dm_audio_input_open_muted(DM_AUDIO_INPUT_PCM16, 1, 48000, 16);
    assert(m && m->samples == NULL);
    assert(dm_audio_input_state(m) == INPUT_STOPPED && dm_audio_input_capacity(m) == 16);
    assert(dm_audio_input_start(m) == 0 && dm_audio_input_state(m) == INPUT_STARTED);
    assert(prepares == p0 && starts == s0 && closes == c0);   // never touches platform capture
    dm_audio_input_set_gain(m, 2.5f);
    assert(dm_audio_input_gain(m) == 2.5f);

    float two[2] = {0.25f, -0.25f};
    feed(two, 2, 48000.0);
    int16_t out[4] = {123, 123, 123, 123};
    assert(dm_audio_input_filled(m) == 0 && dm_audio_input_free(m) == 16);
    assert(dm_audio_input_read(m, out, 4) == 0 && out[0] == 0 && out[3] == 0);
    assert(atomic_load(&m->underruns) == 0 && atomic_load(&m->read_requests) == 0);
    dm_audio_input_purge(m);
    dm_audio_input_stop(m);
    assert(dm_audio_input_state(m) == INPUT_STOPPED && closes == c0);

    // Coexistence with a live capture stream: muted stream never takes a capture slot, never fills, and never closes live capture.
    assert(setenv("DM_MIC", "1", 1) == 0);
    device_available = 1;
    render_failed = 0;
    dm_audio_input_stream *extra[INPUT_MAX + 2];
    for (int i = 0; i < INPUT_MAX + 2; i++) {
        extra[i] = dm_audio_input_open_muted(DM_AUDIO_INPUT_PCM16, 1, 48000, 8);
        assert(extra[i]);
    }
    dm_audio_input_stream *live = dm_audio_input_open(DM_AUDIO_INPUT_PCM16, 1, 48000, 16);
    assert(live && dm_audio_input_start(live) == 0 && starts == s0 + 1);
    assert(dm_audio_input_start(m) == 0 && starts == s0 + 1);
    atomic_store(&notify_calls, 0);
    dm_audio_input_set_notify(m, on_notify, &notify_calls);
    feed(two, 2, 48000.0);
    assert(dm_audio_input_filled(live) == 2 && dm_audio_input_filled(m) == 0 && atomic_load(&notify_calls) == 0);
    unsigned c_before = closes;
    dm_audio_input_close(m);
    assert(closes == c_before && dm_audio_input_state(live) == INPUT_STARTED);
    dm_audio_input_close(live);
    assert(closes == c_before + 1);
    for (int i = 0; i < INPUT_MAX + 2; i++) dm_audio_input_close(extra[i]);
}

static void test_suspend_reset_and_session_release(void) {
    assert(setenv("DM_MIC", "1", 1) == 0);
    device_available = 1;
    prepare_result = 0;
    start_result = 0;
    route_changed = 0;
    render_failed = 0;

    // Failed first start releases the platform recording session.
    unsigned rel0 = session_releases;
    prepare_result = -1;
    dm_audio_input_stream *a = dm_audio_input_open(DM_AUDIO_INPUT_PCM16, 1, 48000, 16);
    dm_audio_input_stream *b = dm_audio_input_open(DM_AUDIO_INPUT_PCM16, 1, 48000, 16);
    assert(a && b);
    assert(dm_audio_input_start(a) != 0 && session_releases == rel0 + 1);
    prepare_result = 0;
    assert(dm_audio_input_start(a) == 0 && dm_audio_input_state(a) == INPUT_STARTED);

    // Route change reopens capture without releasing the recording session.
    unsigned st0 = starts, cl0 = closes;
    rel0 = session_releases;
    route_changed = 1;
    dm_audio_input_route_changed();
    route_changed = 0;
    assert(closes == cl0 + 1 && starts == st0 + 1 && session_releases == rel0);

    // Suspend closes hardware, preserves stream start intent, and does not release session or reopen on route change.
    cl0 = closes; st0 = starts;
    dm_audio_input_suspend(1);
    assert(closes == cl0 + 1 && dm_audio_input_state(a) == INPUT_STOPPED && session_releases == rel0);
    route_changed = 1;
    dm_audio_input_route_changed();
    route_changed = 0;
    assert(starts == st0);
    // Starting another stream while suspended succeeds lazily and starts on resume.
    assert(dm_audio_input_start(b) == 0 && starts == st0 && dm_audio_input_state(b) == INPUT_STOPPED);
    dm_audio_input_reset();
    assert(starts == st0);

    // Resume restarts capture once for both streams.
    dm_audio_input_suspend(0);
    assert(starts == st0 + 1 && dm_audio_input_state(a) == INPUT_STARTED && dm_audio_input_state(b) == INPUT_STARTED);

    // Media services reset rebuilds active capture without dropping the recording session.
    cl0 = closes; st0 = starts;
    dm_audio_input_reset();
    assert(closes == cl0 + 1 && starts == st0 + 1 && session_releases == rel0);

    // Retry on repeated suspend(0) recovers from a failed capture (e.g. deferred session activation on foreground).
    render_failed = 1;
    assert(dm_audio_input_state(a) == INPUT_STOPPED);
    dm_audio_input_suspend(0);
    assert(starts == st0 + 2 && dm_audio_input_state(a) == INPUT_STARTED);

    // Stopping one of two streams keeps capture and session alive; stopping the last closes and releases session.
    dm_audio_input_stop(a);
    assert(session_releases == rel0 && dm_audio_input_state(b) == INPUT_STARTED);
    dm_audio_input_stop(b);
    assert(session_releases == rel0 + 1 && dm_audio_input_state(b) == INPUT_STOPPED);

    // Reset while stopped does not start capture.
    st0 = starts;
    dm_audio_input_reset();
    assert(starts == st0);

    dm_audio_input_close(a);
    dm_audio_input_close(b);
}

int main(void) {
    assert(setenv("DM_MIC", "1", 1) == 0);
    assert(unsetenv("DM_MIC_GAIN") == 0);
    test_fanout_and_polling();
    test_conversion_and_gain();
    test_microphone_gain_preserves_headroom();
    test_rollover();
    test_opt_in_and_start_failure();
    test_route_recovery();
    test_notify_hook();
    test_watch_and_device_notifications();
    test_muted_stream();
    test_suspend_reset_and_session_release();
    puts("audio input queues, rollover, conversion, opt-in, notify, muted, suspend/reset and route recovery: PASS");
    return 0;
}
