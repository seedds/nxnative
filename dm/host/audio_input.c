#include "audio_input.h"
#include <math.h>
#include <pthread.h>
#include <sched.h>
#include <stdarg.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

enum { INPUT_MAX = 8, INPUT_CLOSED = 0, INPUT_STOPPED = 1, INPUT_STARTED = 2, INPUT_MAX_FRAMES = 96000 };

// The host points this at its log (hle_audio.c) so DM_MIC_LOG lines land in the same file as the rest of the
// host's; unit tests and the standalone capture test leave it null and read stderr.
void (*dm_audio_input_log)(const char *line);

static void input_log(const char *format, ...) {
    char line[1024];
    va_list ap; va_start(ap, format);
    vsnprintf(line, sizeof line, format, ap);
    va_end(ap);
    if (dm_audio_input_log) { dm_audio_input_log(line); return; }
    flockfile(stderr); fprintf(stderr, "[dm] %s\n", line); funlockfile(stderr);
}

// DM_MIC_LOG=1: one report a second per capture queue, with the device, the format, the queue and buffer sizes
// and the RMS/peak since the last report. Off (unset or any other value): two loads per read, no lines.
static int input_log_enabled(void) {
    static _Atomic int cached = -1;
    int value = atomic_load_explicit(&cached, memory_order_relaxed);
    if (value < 0) {
        const char *text = getenv("DM_MIC_LOG");
        value = text && !strcmp(text, "1");
        atomic_store_explicit(&cached, value, memory_order_relaxed);
    }
    return value;
}


struct dm_audio_input_stream {
    int16_t *samples;
    uint32_t capacity, sample_mask;
    _Atomic uint32_t head, tail;
    _Atomic uint32_t gain_bits, user_gain_bits;
    _Atomic uint64_t dropped, captured, read, read_requests, underruns, zero_fill;
    _Atomic uint64_t pre_squares, post_squares, level_samples;
    _Atomic uint32_t pre_peak, post_peak;
    _Atomic uint64_t last_report_ns;
    _Atomic uint32_t last_frames;
    _Atomic int state;
};

// DM_MIC_DUMP=<file>: the microphone as captured, 16-bit mono at the device's rate, for checking what a run
// heard (DM_MIC_LOG reports the numbers). One file for the whole capture, written from the device callback:
// a diagnostic, not a real-time path.
static FILE *input_dump;
static _Atomic int input_dump_wanted = -1;

static int input_dump_enabled(void) {
    int value = atomic_load_explicit(&input_dump_wanted, memory_order_relaxed);
    if (value < 0) {
        const char *path = getenv("DM_MIC_DUMP");
        value = path && *path;
        atomic_store_explicit(&input_dump_wanted, value, memory_order_relaxed);
    }
    return value;
}

static void input_dump_write(const float *mono, uint32_t frames) {
    static int tried;
    if (!tried) {
        tried = 1;
        const char *path = getenv("DM_MIC_DUMP");
        input_dump = path && *path ? fopen(path, "wb") : NULL;
        if (input_dump) input_log("audio input: DM_MIC_DUMP writes the microphone to %s (PCM16 mono, device rate)", path);
        else if (path && *path) input_log("[RED] audio input: DM_MIC_DUMP cannot open %s", path);
    }
    if (!input_dump) return;
    int16_t block[512];
    while (frames) {
        uint32_t n = frames > 512 ? 512 : frames;
        for (uint32_t i = 0; i < n; i++) {
            float value = mono[i];
            block[i] = value <= -1.0f ? INT16_MIN : value >= 1.0f ? INT16_MAX : (int16_t)(value * 32768.0f);
        }
        fwrite(block, sizeof *block, n, input_dump);
        mono += n; frames -= n;
    }
}


static _Atomic(dm_audio_input_stream *) input_streams[INPUT_MAX];
static _Atomic uint32_t input_writers;
static _Atomic int input_ready;
static pthread_mutex_t input_lock = PTHREAD_MUTEX_INITIALIZER;
static unsigned input_started_count;

// Resampler state belongs to the single AUHAL producer callback.
static double input_rate, input_next_output;
static uint64_t input_frame_index;
static float input_previous;
static int input_have_previous;

typedef struct {
    uint64_t samples, pre_squares, post_squares;
    uint32_t pre_peak, post_peak;
} input_level_window;

static uint32_t float_bits(float f) { uint32_t u; memcpy(&u, &f, sizeof u); return u; }
static float bits_float(uint32_t u) { float f; memcpy(&f, &u, sizeof f); return f; }

static float input_user_gain(void) {
    const char *text = getenv("DM_MIC_GAIN");
    if (!text || !*text) return 1.0f;
    char *end = NULL;
    float gain = strtof(text, &end);
    return end != text && !*end && isfinite(gain) && gain >= 1.0f && gain <= 8.0f ? gain : 1.0f;
}

static uint64_t monotonic_ns(void) {
    struct timespec ts;
    if (clock_gettime(CLOCK_MONOTONIC, &ts)) return 0;
    return (uint64_t)ts.tv_sec * 1000000000ull + (uint64_t)ts.tv_nsec;
}

static void level_add(input_level_window *w, float before, float after) {
    double a = fabs((double)before), b = fabs((double)after);
    uint32_t ap = a >= 4294.0 ? UINT32_MAX : (uint32_t)(a * 1000000.0);
    uint32_t bp = b >= 4294.0 ? UINT32_MAX : (uint32_t)(b * 1000000.0);
    uint64_t asq = a >= 4294.0 ? UINT64_MAX / 4 : (uint64_t)(a * a * 1000000.0);
    uint64_t bsq = b >= 4294.0 ? UINT64_MAX / 4 : (uint64_t)(b * b * 1000000.0);
    w->samples++;
    w->pre_squares += asq;
    w->post_squares += bsq;
    if (ap > w->pre_peak) w->pre_peak = ap;
    if (bp > w->post_peak) w->post_peak = bp;
}

static void atomic_max_u32(_Atomic uint32_t *target, uint32_t value) {
    uint32_t old = atomic_load_explicit(target, memory_order_relaxed);
    while (old < value && !atomic_compare_exchange_weak_explicit(target, &old, value, memory_order_relaxed, memory_order_relaxed)) { }
}

static float soft_limit(float value) {
    if (!isfinite(value)) return 0.0f;
    float magnitude = fabsf(value);
    if (magnitude <= 0.98f) return value;
    float excess = magnitude - 0.98f;
    float limited = 0.98f + 0.02f * excess / (excess + 0.02f);
    return copysignf(limited, value);
}

static float dbfs(uint32_t peak, uint64_t squares, uint64_t samples, int rms) {
    double level = rms ? (samples ? sqrt((double)squares / 1000000.0 / (double)samples) : 0.0) : (double)peak / 1000000.0;
    return level > 0.0 ? (float)(20.0 * log10(level)) : -120.0f;
}

int dm_audio_input_available(void) {
    const char *enabled = getenv("DM_MIC");
    if (enabled && !strcmp(enabled, "0")) return 0;   // DM_MIC=0: the host before microphones (A/B); unset means on when a device exists
    return dm_audio_input_platform_device_available();
}

void dm_audio_input_device_name(char out[DM_AUDIO_INPUT_NAME_SIZE]) {
    memset(out, 0, DM_AUDIO_INPUT_NAME_SIZE);
    memcpy(out, DM_AUDIO_INPUT_DEVICE, sizeof DM_AUDIO_INPUT_DEVICE);
}

dm_audio_input_stream *dm_audio_input_open(int format, int channels, int rate, int capacity_frames) {
    if (format != DM_AUDIO_INPUT_PCM16 || channels != DM_AUDIO_INPUT_CHANNELS || rate != DM_AUDIO_INPUT_RATE ||
        capacity_frames <= 0 || capacity_frames > INPUT_MAX_FRAMES || !dm_audio_input_available()) return NULL;

    pthread_mutex_lock(&input_lock);
    int free_slot = -1;
    for (int i = 0; i < INPUT_MAX; i++) if (!atomic_load_explicit(&input_streams[i], memory_order_relaxed)) { free_slot = i; break; }
    if (free_slot < 0) { pthread_mutex_unlock(&input_lock); return NULL; }

    // Cursor arithmetic wraps at 2^32. Power-of-two storage keeps the slot sequence continuous across that wrap.
    // The stream still exposes and enforces the exact capacity the game requested.
    uint32_t storage = 1;
    while (storage < (uint32_t)capacity_frames) storage <<= 1;
    dm_audio_input_stream *s = calloc(1, sizeof *s);
    if (s) s->samples = calloc(storage, sizeof *s->samples);
    if (!s || !s->samples) {
        free(s);
        pthread_mutex_unlock(&input_lock);
        return NULL;
    }
    s->capacity = (uint32_t)capacity_frames;
    s->sample_mask = storage - 1;
    atomic_init(&s->head, 0); atomic_init(&s->tail, 0);
    atomic_init(&s->gain_bits, float_bits(1.0f));
    atomic_init(&s->user_gain_bits, float_bits(input_user_gain()));
    atomic_init(&s->dropped, 0); atomic_init(&s->captured, 0); atomic_init(&s->read, 0); atomic_init(&s->read_requests, 0); atomic_init(&s->underruns, 0); atomic_init(&s->zero_fill, 0);
    atomic_init(&s->pre_squares, 0); atomic_init(&s->post_squares, 0); atomic_init(&s->level_samples, 0);
    atomic_init(&s->pre_peak, 0); atomic_init(&s->post_peak, 0); atomic_init(&s->last_report_ns, 0);
    atomic_init(&s->last_frames, 0);
    atomic_init(&s->state, INPUT_STOPPED);
    atomic_store_explicit(&input_streams[free_slot], s, memory_order_seq_cst);
    pthread_mutex_unlock(&input_lock);
    return s;
}

static void input_close_capture_locked(void) {
    atomic_store_explicit(&input_ready, 0, memory_order_release);
    dm_audio_input_platform_close();  // joins the callback before resetting its resampler
    input_rate = 0;
    input_have_previous = 0;
}

static int input_start_capture_locked(void) {
    input_close_capture_locked();
    if (dm_audio_input_platform_prepare() || dm_audio_input_platform_start()) {
        dm_audio_input_platform_close();
        return -1;
    }
    atomic_store_explicit(&input_ready, 1, memory_order_release);
    return 0;
}

// The route listener runs on its own control queue. Preserve the streams and their start requests
// through a missing device or failed reopen, so a later device event or Start can bring them back.
void dm_audio_input_route_changed(void) {
    pthread_mutex_lock(&input_lock);
    if (input_started_count && dm_audio_input_platform_route_changed()) input_start_capture_locked();
    pthread_mutex_unlock(&input_lock);
}

static void input_stop_locked(dm_audio_input_stream *s) {
    if (atomic_load_explicit(&s->state, memory_order_relaxed) != INPUT_STARTED) return;
    atomic_store_explicit(&s->state, INPUT_STOPPED, memory_order_release);
    if (!--input_started_count) input_close_capture_locked();
}

void dm_audio_input_close(dm_audio_input_stream *s) {
    if (!s) return;
    pthread_mutex_lock(&input_lock);
    input_stop_locked(s);
    for (int i = 0; i < INPUT_MAX; i++) {
        if (atomic_load_explicit(&input_streams[i], memory_order_relaxed) == s) {
            atomic_store_explicit(&input_streams[i], NULL, memory_order_seq_cst);
            break;
        }
    }
    pthread_mutex_unlock(&input_lock);

    // A callback that has sampled the old slot must finish. A callback entering after the
    // count is observed at zero can only see the cleared slot (the writer-count and slot atomics are seq_cst).
    while (atomic_load_explicit(&input_writers, memory_order_seq_cst)) sched_yield();
    free(s->samples);
    free(s);
}

int dm_audio_input_start(dm_audio_input_stream *s) {
    if (!s) return -1;
    pthread_mutex_lock(&input_lock);
    int was_started = atomic_load_explicit(&s->state, memory_order_relaxed) == INPUT_STARTED;
    if (!was_started) atomic_store_explicit(&s->state, INPUT_STARTED, memory_order_release);
    int result = 0;
    if (!atomic_load_explicit(&input_ready, memory_order_acquire) || dm_audio_input_platform_failed())
        result = input_start_capture_locked();
    if (!was_started) {
        if (result) atomic_store_explicit(&s->state, INPUT_STOPPED, memory_order_release);
        else input_started_count++;
    }
    pthread_mutex_unlock(&input_lock);
    return result;
}

void dm_audio_input_stop(dm_audio_input_stream *s) {
    if (!s) return;
    pthread_mutex_lock(&input_lock);
    input_stop_locked(s);
    pthread_mutex_unlock(&input_lock);
}

void dm_audio_input_purge(dm_audio_input_stream *s) {
    if (!s) return;
    uint32_t tail = atomic_load_explicit(&s->tail, memory_order_acquire);
    atomic_store_explicit(&s->head, tail, memory_order_release);
}

int dm_audio_input_state(const dm_audio_input_stream *s) {
    if (!s) return INPUT_CLOSED;
    int state = atomic_load_explicit(&s->state, memory_order_acquire);
    if (state == INPUT_STARTED && (!atomic_load_explicit(&input_ready, memory_order_acquire) || dm_audio_input_platform_failed())) return INPUT_STOPPED;
    return state;
}

int dm_audio_input_capacity(const dm_audio_input_stream *s) { return s ? (int)s->capacity : 0; }

static void input_report_if_due(dm_audio_input_stream *s) {
    if (!input_log_enabled()) return;
    uint64_t now = monotonic_ns(), last = atomic_load_explicit(&s->last_report_ns, memory_order_relaxed);
    if (!now || now - last < 1000000000ull || !atomic_compare_exchange_strong_explicit(&s->last_report_ns, &last, now, memory_order_relaxed, memory_order_relaxed)) return;
    char name[0x100] = "unknown", uid[0x100] = "unknown";
    double rate = 0.0; int channels = 0;
    dm_audio_input_platform_info(name, uid, &rate, &channels);
    uint64_t captured = atomic_exchange_explicit(&s->captured, 0, memory_order_relaxed);
    uint64_t read = atomic_exchange_explicit(&s->read, 0, memory_order_relaxed);
    uint64_t requests = atomic_exchange_explicit(&s->read_requests, 0, memory_order_relaxed);
    uint64_t underruns = atomic_exchange_explicit(&s->underruns, 0, memory_order_relaxed);
    uint64_t zero = atomic_exchange_explicit(&s->zero_fill, 0, memory_order_relaxed);
    uint64_t dropped = atomic_exchange_explicit(&s->dropped, 0, memory_order_relaxed);
    uint64_t samples = atomic_exchange_explicit(&s->level_samples, 0, memory_order_relaxed);
    uint64_t pre_squares = atomic_exchange_explicit(&s->pre_squares, 0, memory_order_relaxed);
    uint64_t post_squares = atomic_exchange_explicit(&s->post_squares, 0, memory_order_relaxed);
    uint32_t pre_peak = atomic_exchange_explicit(&s->pre_peak, 0, memory_order_relaxed);
    uint32_t post_peak = atomic_exchange_explicit(&s->post_peak, 0, memory_order_relaxed);
    uint32_t tail = atomic_load_explicit(&s->tail, memory_order_acquire);
    uint32_t head = atomic_load_explicit(&s->head, memory_order_acquire);
    uint32_t queued = tail - head; if (queued > s->capacity) queued = s->capacity;
    float user_gain = bits_float(atomic_load_explicit(&s->user_gain_bits, memory_order_relaxed));
    float game_gain = bits_float(atomic_load_explicit(&s->gain_bits, memory_order_relaxed));
    input_log("audio input: device=\"%s\" uid=\"%s\" device_rate=%.0f device_channels=%d stream=PCM16 mono %d Hz; queue=%u frames (%u bytes), filled=%u, last_read=%u frames, reads=%llu; captured=%llu read=%llu underruns=%llu zero_fill=%llu dropped=%llu; gain=%.2fx game_gain=%.2fx; pre_peak=%.1f pre_rms=%.1f post_peak=%.1f post_rms=%.1f dBFS",
              name, uid, rate, channels, DM_AUDIO_INPUT_RATE,
              s->capacity, s->capacity * (uint32_t)sizeof(int16_t), queued, atomic_load_explicit(&s->last_frames, memory_order_relaxed), (unsigned long long)requests,
              (unsigned long long)captured, (unsigned long long)read, (unsigned long long)underruns,
              (unsigned long long)zero, (unsigned long long)dropped,
              user_gain, game_gain, dbfs(pre_peak, pre_squares, samples, 0), dbfs(pre_peak, pre_squares, samples, 1),
              dbfs(post_peak, post_squares, samples, 0), dbfs(post_peak, post_squares, samples, 1));
}

int dm_audio_input_filled(const dm_audio_input_stream *s) {
    if (!s || dm_audio_input_state(s) != INPUT_STARTED) return 0;
    uint32_t tail = atomic_load_explicit(&s->tail, memory_order_acquire);
    uint32_t head = atomic_load_explicit(&s->head, memory_order_acquire);
    uint32_t n = tail - head;
    input_report_if_due((dm_audio_input_stream *)s);
    return n > s->capacity ? (int)s->capacity : (int)n;
}

int dm_audio_input_free(const dm_audio_input_stream *s) {
    if (!s) return 0;
    int filled = dm_audio_input_filled(s);
    return s->capacity - filled;
}

int dm_audio_input_read(dm_audio_input_stream *s, void *dst, int frames) {
    if (!s || !dst || frames <= 0) return 0;
    if (frames > (int)s->capacity) frames = (int)s->capacity;
    atomic_store_explicit(&s->last_frames, (uint32_t)frames, memory_order_relaxed);
    memset(dst, 0, (size_t)frames * sizeof(int16_t));
    if (dm_audio_input_state(s) != INPUT_STARTED) return 0;
    uint32_t head = atomic_load_explicit(&s->head, memory_order_relaxed);
    uint32_t tail = atomic_load_explicit(&s->tail, memory_order_acquire);
    uint32_t available = tail - head;
    uint32_t n = available < (uint32_t)frames ? available : (uint32_t)frames;
    int16_t *out = dst;
    uint32_t slot = head & s->sample_mask;
    uint32_t first = s->sample_mask + 1 - slot;
    if (first > n) first = n;
    memcpy(out, s->samples + slot, first * sizeof *out);
    memcpy(out + first, s->samples, (n - first) * sizeof *out);
    atomic_store_explicit(&s->head, head + n, memory_order_release);
    atomic_fetch_add_explicit(&s->read_requests, 1, memory_order_relaxed);
    atomic_fetch_add_explicit(&s->read, n, memory_order_relaxed);
    atomic_fetch_add_explicit(&s->zero_fill, (uint32_t)frames - n, memory_order_relaxed);
    if (n < (uint32_t)frames) atomic_fetch_add_explicit(&s->underruns, 1, memory_order_relaxed);
    input_report_if_due(s);
    return (int)n;
}

float dm_audio_input_gain(const dm_audio_input_stream *s) {
    return s ? bits_float(atomic_load_explicit(&s->gain_bits, memory_order_relaxed)) : 1.0f;
}

void dm_audio_input_set_gain(dm_audio_input_stream *s, float gain) {
    if (!s) return;
    if (!(gain >= 0.0f)) gain = 0.0f;
    if (gain > 8.0f) gain = 8.0f;
    atomic_store_explicit(&s->gain_bits, float_bits(gain), memory_order_relaxed);
}

static void input_push_sample(float value, dm_audio_input_stream *const *streams, input_level_window *levels) {
    if (!(value == value)) value = 0.0f;
    for (int i = 0; i < INPUT_MAX; i++) {
        dm_audio_input_stream *s = streams[i];
        if (!s || atomic_load_explicit(&s->state, memory_order_relaxed) != INPUT_STARTED) continue;
        float user_gain = bits_float(atomic_load_explicit(&s->user_gain_bits, memory_order_relaxed));
        float game_gain = bits_float(atomic_load_explicit(&s->gain_bits, memory_order_relaxed));
        float gain = user_gain * game_gain;
        if (gain > 8.0f) gain = 8.0f;
        float sample = soft_limit(value * gain);
        level_add(&levels[i], value, sample);
        uint32_t tail = atomic_load_explicit(&s->tail, memory_order_relaxed);
        uint32_t head = atomic_load_explicit(&s->head, memory_order_acquire);
        atomic_fetch_add_explicit(&s->captured, 1, memory_order_relaxed);
        if (tail - head >= s->capacity) { atomic_fetch_add_explicit(&s->dropped, 1, memory_order_relaxed); continue; }
        int16_t pcm = sample <= -1.0f ? INT16_MIN : sample >= 1.0f ? INT16_MAX : (int16_t)(sample * 32768.0f);
        s->samples[tail & s->sample_mask] = pcm;
        atomic_store_explicit(&s->tail, tail + 1, memory_order_release);
    }
}

void dm_audio_input_process(const float *const *channels, int channel_count, uint32_t frames, double sample_rate) {
    if (!frames || !channels || channel_count < 1 || channel_count > 8 || !(sample_rate >= 8000.0 && sample_rate <= 192000.0)) return;
    for (int c = 0; c < channel_count; c++) if (!channels[c]) return;
    if (input_dump_enabled()) {
        float block[512];
        uint32_t off = 0;
        while (off < frames) {
            uint32_t n = frames - off > 512 ? 512 : frames - off;
            for (uint32_t i = 0; i < n; i++) {
                float mono = 0.0f;
                for (int c = 0; c < channel_count; c++) mono += channels[c][off + i];
                block[i] = mono / (float)channel_count;
            }
            input_dump_write(block, n);
            off += n;
        }
    }
    atomic_fetch_add_explicit(&input_writers, 1, memory_order_seq_cst);
    dm_audio_input_stream *streams[INPUT_MAX];
    input_level_window levels[INPUT_MAX] = {0};
    for (int i = 0; i < INPUT_MAX; i++) streams[i] = atomic_load_explicit(&input_streams[i], memory_order_seq_cst);
    if (input_rate != sample_rate) {
        input_rate = sample_rate; input_next_output = 0; input_frame_index = 0; input_previous = 0; input_have_previous = 0;
    }
    double step = sample_rate / DM_AUDIO_INPUT_RATE;
    for (uint32_t i = 0; i < frames; i++) {
        float mono = 0.0f;
        for (int c = 0; c < channel_count; c++) mono += channels[c][i];
        mono /= (float)channel_count;
        if (!input_have_previous) {
            input_push_sample(mono, streams, levels);
            input_previous = mono; input_have_previous = 1; input_frame_index = 1; input_next_output = step;
            continue;
        }
        uint64_t t = input_frame_index++;
        while (input_next_output <= (double)t) {
            double fraction = input_next_output - (double)(t - 1);
            if (fraction >= 0.0) input_push_sample(input_previous + (mono - input_previous) * (float)fraction, streams, levels);
            input_next_output += step;
        }
        input_previous = mono;
    }
    for (int i = 0; i < INPUT_MAX; i++) {
        dm_audio_input_stream *s = streams[i];
        if (!s || !levels[i].samples) continue;
        atomic_fetch_add_explicit(&s->level_samples, levels[i].samples, memory_order_relaxed);
        atomic_fetch_add_explicit(&s->pre_squares, levels[i].pre_squares, memory_order_relaxed);
        atomic_fetch_add_explicit(&s->post_squares, levels[i].post_squares, memory_order_relaxed);
        atomic_max_u32(&s->pre_peak, levels[i].pre_peak);
        atomic_max_u32(&s->post_peak, levels[i].post_peak);
    }
    atomic_fetch_sub_explicit(&input_writers, 1, memory_order_seq_cst);
}

// ---- nn::audio::AudioIn (the legacy audin service) ----
// The game appends AudioInBuffer descriptors; the host fills them in append order from a capture queue and
// gives each back once, with data_size set to the frames written (never more than the buffer declared; a
// partial buffer only when the game stops or flushes capture). One queue per AudioIn, all fed by the same
// microphone capture the SDK 21 input streams read.
enum { AIN_QUEUE = 32, AIN_STREAM_FRAMES = 8192 };
enum { AIN_STARTED = 0, AIN_STOPPED = 1, AIN_CLOSED = 2 };

struct dm_audio_in {
    dm_audio_input_stream *stream;
    pthread_mutex_t lock;
    int channels;
    _Atomic int state;
    dm_ain_buffer *pending[AIN_QUEUE];
    uint32_t pending_head, pending_tail;
    dm_ain_buffer *released[AIN_QUEUE];
    uint32_t released_head, released_tail;
    uint32_t filled;                    // bytes written into pending[pending_head]
    uint64_t appended, completed, flushed, refused;
    uint64_t level_samples, level_squares;
    uint32_t level_peak;
    uint32_t last_capacity, last_size;
    _Atomic uint64_t last_report_ns;
};

static double ain_dbfs(double level) { return level > 0.0 ? 20.0 * log10(level) : -120.0; }

// Under the lock: hand the head buffer back with the bytes captured so far.
static void ain_complete_locked(dm_audio_in *in) {
    dm_ain_buffer *b = in->pending[in->pending_head & (AIN_QUEUE - 1)];
    b->size = in->filled;
    b->offset = 0;
    in->last_size = in->filled;
    in->released[in->released_tail & (AIN_QUEUE - 1)] = b;
    in->released_tail++;
    in->pending_head++;
    in->filled = 0;
    in->completed++;
}

// DM_MIC_LOG's AudioIn half: the device and format, the buffer sizes and the RMS/peak of the frames handed to
// the game since the last report.
static void ain_report_if_due(dm_audio_in *in) {
    if (!input_log_enabled()) return;
    uint64_t now = monotonic_ns(), last = atomic_load_explicit(&in->last_report_ns, memory_order_relaxed);
    if (!now || now - last < 1000000000ull || !atomic_compare_exchange_strong_explicit(&in->last_report_ns, &last, now, memory_order_relaxed, memory_order_relaxed)) return;
    char name[0x100] = "unknown";
    double rate = 0.0; int device_channels = 0;
    dm_audio_input_platform_info(name, NULL, &rate, &device_channels);
    pthread_mutex_lock(&in->lock);
    uint32_t pending = in->pending_tail - in->pending_head;
    uint32_t released = in->released_tail - in->released_head;
    uint64_t appended = in->appended, completed = in->completed, flushed = in->flushed, refused = in->refused;
    uint64_t samples = in->level_samples, squares = in->level_squares;
    uint32_t peak = in->level_peak, capacity = in->last_capacity, size = in->last_size;
    in->appended = in->completed = in->flushed = in->refused = 0;
    in->level_samples = in->level_squares = 0;
    in->level_peak = 0;
    pthread_mutex_unlock(&in->lock);
    double rms = samples ? sqrt((double)squares / (double)samples) : 0.0;
    input_log("audio in: device=\"%s\" device_rate=%.0f device_channels=%d stream=PCM16 %d ch %d Hz; buffers: last=%u frames (%u bytes, %u filled) pending=%u released=%u appended=%llu completed=%llu flushed=%llu refused=%llu; rms=%.1f peak=%.1f dBFS",
              name, rate, device_channels, in->channels, DM_AUDIO_INPUT_RATE,
              capacity / ((uint32_t)in->channels * (uint32_t)sizeof(int16_t)), capacity, size,
              pending, released, (unsigned long long)appended, (unsigned long long)completed,
              (unsigned long long)flushed, (unsigned long long)refused,
              ain_dbfs(rms / 32768.0), ain_dbfs((double)peak / 32768.0));
}

dm_audio_in *dm_audio_in_open(int format, int channels, int rate) {
    if (format != DM_AUDIO_INPUT_PCM16 || (channels != 1 && channels != 2) || rate != DM_AUDIO_INPUT_RATE) return NULL;
    if (!dm_audio_input_available()) return NULL;
    dm_audio_input_stream *stream = dm_audio_input_open(DM_AUDIO_INPUT_PCM16, 1, DM_AUDIO_INPUT_RATE, AIN_STREAM_FRAMES);
    if (!stream) return NULL;
    dm_audio_in *in = calloc(1, sizeof *in);
    if (!in) { dm_audio_input_close(stream); return NULL; }
    pthread_mutex_init(&in->lock, NULL);
    in->stream = stream;
    in->channels = channels;
    atomic_init(&in->state, AIN_STOPPED);
    atomic_init(&in->last_report_ns, 0);
    return in;
}

void dm_audio_in_close(dm_audio_in *in) {
    if (!in) return;
    dm_audio_in_stop(in);
    dm_audio_input_close(in->stream);
    pthread_mutex_destroy(&in->lock);
    free(in);
}

int dm_audio_in_start(dm_audio_in *in) {
    if (!in) return -1;
    if (dm_audio_input_start(in->stream)) return -1;
    atomic_store_explicit(&in->state, AIN_STARTED, memory_order_release);
    return 0;
}

int dm_audio_in_stop(dm_audio_in *in) {
    if (!in) return 0;
    atomic_store_explicit(&in->state, AIN_STOPPED, memory_order_release);
    dm_audio_input_stop(in->stream);
    return dm_audio_in_flush(in);
}

int dm_audio_in_state(const dm_audio_in *in) {
    if (!in) return AIN_CLOSED;
    if (atomic_load_explicit(&in->state, memory_order_acquire) != AIN_STARTED) return AIN_STOPPED;
    return dm_audio_input_state(in->stream) == INPUT_STARTED ? AIN_STARTED : AIN_STOPPED;
}

int dm_audio_in_channels(const dm_audio_in *in) { return in ? in->channels : 0; }

int dm_audio_in_append(dm_audio_in *in, dm_ain_buffer *buffer) {
    if (!in || !buffer || !buffer->ptr || !buffer->cap) return 0;
    pthread_mutex_lock(&in->lock);
    int ok = in->pending_tail - in->pending_head < AIN_QUEUE;
    if (ok) {
        in->pending[in->pending_tail & (AIN_QUEUE - 1)] = buffer;
        in->pending_tail++;
        in->last_capacity = (uint32_t)buffer->cap;
        in->appended++;
    } else in->refused++;
    pthread_mutex_unlock(&in->lock);
    return ok;
}

dm_ain_buffer *dm_audio_in_released(dm_audio_in *in) {
    if (!in) return NULL;
    dm_ain_buffer *buffer = NULL;
    pthread_mutex_lock(&in->lock);
    if (in->released_head != in->released_tail) {
        buffer = in->released[in->released_head & (AIN_QUEUE - 1)];
        in->released_head++;
    }
    pthread_mutex_unlock(&in->lock);
    return buffer;
}

int dm_audio_in_flush(dm_audio_in *in) {
    if (!in) return 0;
    int released = 0;
    pthread_mutex_lock(&in->lock);
    while (in->pending_head != in->pending_tail && in->released_tail - in->released_head < AIN_QUEUE) {
        ain_complete_locked(in);
        in->flushed++;
        released++;
    }
    pthread_mutex_unlock(&in->lock);
    return released;
}

int dm_audio_in_service(dm_audio_in *in) {
    if (!in) return 0;
    int completed = 0;
    pthread_mutex_lock(&in->lock);
    if (atomic_load_explicit(&in->state, memory_order_acquire) == AIN_STARTED) {
        uint32_t frame_bytes = (uint32_t)in->channels * (uint32_t)sizeof(int16_t);
        int16_t mono[512];
        while (in->pending_head != in->pending_tail && in->released_tail - in->released_head < AIN_QUEUE) {
            dm_ain_buffer *buffer = in->pending[in->pending_head & (AIN_QUEUE - 1)];
            uint64_t capacity_frames = buffer->cap / frame_bytes;
            uint64_t done_frames = in->filled / frame_bytes;
            if (done_frames >= capacity_frames) { ain_complete_locked(in); completed++; continue; }
            int available = dm_audio_input_filled(in->stream);
            if (available <= 0) break;
            uint64_t want = capacity_frames - done_frames;
            if (want > (uint64_t)available) want = (uint64_t)available;
            if (want > 512) want = 512;
            int got = dm_audio_input_read(in->stream, mono, (int)want);
            if (got <= 0) break;
            int16_t *dst = (int16_t *)((uint8_t *)buffer->ptr + in->filled);
            for (int i = 0; i < got; i++) {
                int16_t value = mono[i];
                for (int c = 0; c < in->channels; c++) *dst++ = value;
                in->level_samples++;
                in->level_squares += (uint64_t)((int32_t)value * (int32_t)value);
                uint32_t magnitude = value < 0 ? (uint32_t)-(int32_t)value : (uint32_t)value;
                if (magnitude > in->level_peak) in->level_peak = magnitude;
            }
            in->filled += (uint32_t)got * frame_bytes;
        }
    }
    pthread_mutex_unlock(&in->lock);
    ain_report_if_due(in);
    return completed;
}

int dm_audio_in_buffer_count(const dm_audio_in *in) {
    if (!in) return 0;
    dm_audio_in *writable = (dm_audio_in *)in;
    pthread_mutex_lock(&writable->lock);
    uint32_t count = writable->pending_tail - writable->pending_head;
    pthread_mutex_unlock(&writable->lock);
    return (int)count;
}

int dm_audio_in_contains(const dm_audio_in *in, const dm_ain_buffer *buffer) {
    if (!in || !buffer) return 0;
    dm_audio_in *writable = (dm_audio_in *)in;
    int found = 0;
    pthread_mutex_lock(&writable->lock);
    for (uint32_t i = writable->pending_head; i != writable->pending_tail && !found; i++)
        if (writable->pending[i & (AIN_QUEUE - 1)] == buffer) found = 1;
    for (uint32_t i = writable->released_head; i != writable->released_tail && !found; i++)
        if (writable->released[i & (AIN_QUEUE - 1)] == buffer) found = 1;
    pthread_mutex_unlock(&writable->lock);
    return found;
}

float dm_audio_in_gain(const dm_audio_in *in) { return in ? dm_audio_input_gain(in->stream) : 1.0f; }
void dm_audio_in_set_gain(dm_audio_in *in, float gain) { if (in) dm_audio_input_set_gain(in->stream, gain); }
