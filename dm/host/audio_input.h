#ifndef DM_AUDIO_INPUT_H
#define DM_AUDIO_INPUT_H

#include <TargetConditionals.h>
#include <stdint.h>

typedef struct dm_audio_input_stream dm_audio_input_stream;

enum { DM_AUDIO_INPUT_PCM16 = 2, DM_AUDIO_INPUT_CHANNELS = 1, DM_AUDIO_INPUT_RATE = 48000, DM_AUDIO_INPUT_NAME_SIZE = 0x100 };
enum { DM_AUDIO_INPUT_CLOSED = 0, DM_AUDIO_INPUT_STOPPED = 1, DM_AUDIO_INPUT_STARTED = 2 };

#define DM_AUDIO_INPUT_DEVICE "AudioVirtualInput"

// Platform hooks (audio_input_mac.m on macOS, audio_input_ios.m on iOS).
#if TARGET_OS_OSX || TARGET_OS_IPHONE
void dm_audio_input_platform_listen(void);     // Starts observing host input device changes without prompting or opening capture.
int dm_audio_input_platform_device_available(void); // Checks hardware and granted permission without prompting.
int dm_audio_input_platform_prepare(void);     // Prepares capture only when launcher permission is granted; never prompts.
int dm_audio_input_platform_start(void);
void dm_audio_input_platform_close(void);
void dm_audio_input_platform_session_release(void); // Releases platform recording session state once no live streams remain started.
int dm_audio_input_platform_failed(void);
int dm_audio_input_platform_route_changed(void);
void dm_audio_input_platform_info(char name[0x100], char uid[0x100], double *sample_rate, int *channels);
#else
static inline void dm_audio_input_platform_listen(void) { }
static inline int dm_audio_input_platform_device_available(void) { return 0; }
static inline int dm_audio_input_platform_prepare(void) { return -1; }
static inline int dm_audio_input_platform_start(void) { return -1; }
static inline void dm_audio_input_platform_close(void) { }
static inline void dm_audio_input_platform_session_release(void) { }
static inline int dm_audio_input_platform_failed(void) { return 1; }
static inline int dm_audio_input_platform_route_changed(void) { return 0; }
static inline void dm_audio_input_platform_info(char name[0x100], char uid[0x100], double *sample_rate, int *channels) {
    (void)name; (void)uid; (void)sample_rate; (void)channels;
}
#endif

#if TARGET_OS_IPHONE
int dm_ios_audio_session_set_input(int active);   // front_ios.m (weak fallback in audio_input_ios.m): switch AVAudioSession between Playback and PlayAndRecord
#endif

int dm_audio_input_available(void);
void dm_audio_input_device_name(char out[DM_AUDIO_INPUT_NAME_SIZE]);
dm_audio_input_stream *dm_audio_input_open(int format, int channels, int rate, int capacity_frames);
dm_audio_input_stream *dm_audio_input_open_muted(int format, int channels, int rate, int capacity_frames);   // a stream with no capture behind it (a muted built-in microphone)
void dm_audio_input_close(dm_audio_input_stream *stream);
int dm_audio_input_start(dm_audio_input_stream *stream);
void dm_audio_input_stop(dm_audio_input_stream *stream);
void dm_audio_input_purge(dm_audio_input_stream *stream);
int dm_audio_input_state(const dm_audio_input_stream *stream);
int dm_audio_input_capacity(const dm_audio_input_stream *stream);
int dm_audio_input_filled(const dm_audio_input_stream *stream);
int dm_audio_input_free(const dm_audio_input_stream *stream);
int dm_audio_input_read(dm_audio_input_stream *stream, void *dst, int frames);
float dm_audio_input_gain(const dm_audio_input_stream *stream);
void dm_audio_input_set_gain(dm_audio_input_stream *stream, float gain);

// Optional lock-free wakeup invoked once per capture callback after new frames are published to stream.
// Passing NULL detaches and waits for any in-flight callback to finish before returning.
typedef void (*dm_audio_input_notify_fn)(void *ctx);
void dm_audio_input_set_notify(dm_audio_input_stream *stream, dm_audio_input_notify_fn fn, void *ctx);

// The platform callback supplies planar Float32 samples at the device sample rate.
// Conversion and fan-out use preallocated queues and do not take locks.
void dm_audio_input_process(const float *const *channels, int channel_count, uint32_t frames, double sample_rate);
void dm_audio_input_route_changed(void);
void dm_audio_input_suspend(int on);
void dm_audio_input_reset(void);
void dm_audio_input_watch(void);
void dm_audio_input_device_changed(void);

#endif
