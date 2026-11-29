#ifndef DM_AUDIO_INPUT_H
#define DM_AUDIO_INPUT_H

#include <TargetConditionals.h>
#include <stdint.h>

typedef struct dm_audio_input_stream dm_audio_input_stream;

enum { DM_AUDIO_INPUT_PCM16 = 2, DM_AUDIO_INPUT_CHANNELS = 1, DM_AUDIO_INPUT_RATE = 48000, DM_AUDIO_INPUT_NAME_SIZE = 0x100 };

#define DM_AUDIO_INPUT_DEVICE "AudioVirtualInput"

// Platform hooks. The iOS host intentionally keeps the existing no-input behavior.
#if TARGET_OS_OSX
int dm_audio_input_platform_device_available(void); // Checks hardware and granted permission without prompting.
int dm_audio_input_platform_prepare(void);     // Prepares capture only when launcher permission is granted; never prompts.
int dm_audio_input_platform_start(void);
void dm_audio_input_platform_close(void);
int dm_audio_input_platform_failed(void);
int dm_audio_input_platform_route_changed(void);
void dm_audio_input_platform_info(char name[0x100], char uid[0x100], double *sample_rate, int *channels);
#else
static inline int dm_audio_input_platform_device_available(void) { return 0; }
static inline int dm_audio_input_platform_prepare(void) { return -1; }
static inline int dm_audio_input_platform_start(void) { return -1; }
static inline void dm_audio_input_platform_close(void) { }
static inline int dm_audio_input_platform_failed(void) { return 1; }
static inline int dm_audio_input_platform_route_changed(void) { return 0; }
static inline void dm_audio_input_platform_info(char name[0x100], char uid[0x100], double *sample_rate, int *channels) {
    (void)name; (void)uid; (void)sample_rate; (void)channels;
}
#endif

int dm_audio_input_available(void);
void dm_audio_input_device_name(char out[DM_AUDIO_INPUT_NAME_SIZE]);
dm_audio_input_stream *dm_audio_input_open(int format, int channels, int rate, int capacity_frames);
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

// ---- nn::audio::AudioIn, the legacy audin service ----
// The game appends AudioInBuffer descriptors and takes them back filled. The descriptor is the SDK's own
// five-word object (hle.h asserts aout_buf's offsets; AudioInBuffer has the same layout). One capture queue
// per AudioIn pulls from the same microphone capture the SDK 21 streams read, so both APIs can be open at once.
// The capture core is mono: an AudioIn that opened with more channels gets the same signal on each (a
// microphone is one point source), and every returned data size stays within what the buffer declared.
typedef struct { void *next; void *ptr; uint64_t cap, size, offset; } dm_ain_buffer;
typedef struct dm_audio_in dm_audio_in;

dm_audio_in *dm_audio_in_open(int format, int channels, int rate);
void dm_audio_in_close(dm_audio_in *in);
int dm_audio_in_start(dm_audio_in *in);                 // 0 started, -1 no device / not allowed
int dm_audio_in_stop(dm_audio_in *in);                  // buffers released with the frames captured so far
int dm_audio_in_state(const dm_audio_in *in);           // 0 started, 1 stopped, 2 closed
int dm_audio_in_channels(const dm_audio_in *in);
int dm_audio_in_append(dm_audio_in *in, dm_ain_buffer *buffer);   // bool: 0 when the queue is full
dm_ain_buffer *dm_audio_in_released(dm_audio_in *in);
int dm_audio_in_flush(dm_audio_in *in);                 // release every pending buffer, partial data kept
int dm_audio_in_service(dm_audio_in *in);               // move captured frames into pending buffers; buffers completed
int dm_audio_in_buffer_count(const dm_audio_in *in);    // appended and not yet released
int dm_audio_in_contains(const dm_audio_in *in, const dm_ain_buffer *buffer);
float dm_audio_in_gain(const dm_audio_in *in);
void dm_audio_in_set_gain(dm_audio_in *in, float gain);

// DM_MIC_LOG reports go through here: the host sets it to its own log sink once (hle_audio.c). Unset, lines
// go to stderr, which is what the standalone capture test reads.
extern void (*dm_audio_input_log)(const char *line);


// The platform callback supplies planar Float32 samples at the device sample rate.
// Conversion and fan-out use preallocated queues and do not take locks.
void dm_audio_input_process(const float *const *channels, int channel_count, uint32_t frames, double sample_rate);
void dm_audio_input_route_changed(void);

#endif
