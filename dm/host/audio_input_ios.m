#include "audio_input.h"
#if TARGET_OS_IPHONE
#include "hle.h"
#include "ios_audio_session.h"
#import <AVFAudio/AVFAudio.h>
#include <AudioToolbox/AudioToolbox.h>
#include <dispatch/dispatch.h>
#include <pthread.h>
#include <sched.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

enum { INPUT_CHANNEL_MAX = 8, INPUT_MIN_MAX_FRAMES = 4096 };

typedef struct {
    AudioUnit unit;
    AudioStreamBasicDescription format;
    AudioBufferList *buffers;
    float *planes[INPUT_CHANNEL_MAX];
    UInt32 max_frames;
    int channel_count;
    char name[0x100], uid[0x100], port_type[0x100];
    _Atomic int running, failed;
    _Atomic uint32_t callbacks;
} input_device;

static input_device g_input;
static pthread_mutex_t g_input_lock = PTHREAD_MUTEX_INITIALIZER;

static AVAudioSessionCategoryOptions session_options_from_mask(unsigned mask) {
    AVAudioSessionCategoryOptions opts = 0;
    if (mask & DM_IOS_AUDIO_OPT_MIX) opts |= AVAudioSessionCategoryOptionMixWithOthers;
    if (mask & DM_IOS_AUDIO_OPT_DEFAULT_SPEAKER) opts |= AVAudioSessionCategoryOptionDefaultToSpeaker;
    if (mask & DM_IOS_AUDIO_OPT_ALLOW_BT_A2DP) opts |= AVAudioSessionCategoryOptionAllowBluetoothA2DP;
    if (mask & DM_IOS_AUDIO_OPT_ALLOW_AIRPLAY) opts |= AVAudioSessionCategoryOptionAllowAirPlay;
    if (mask & DM_IOS_AUDIO_OPT_OVERRIDE_MUTED_MIC) opts |= AVAudioSessionCategoryOptionOverrideMutedMicrophoneInterruption;
    return opts;
}

// Weak fallback for engine-hosting iOS apps that do not link front_ios.m.
// Bundled apps override this strongly in front_ios.m so category changes serialize
// with output channels, mute toggles, interruptions, and backgrounding.
__attribute__((weak)) int dm_ios_audio_session_set_input(int active) {
    AVAudioSession *s = AVAudioSession.sharedInstance;
    NSError *e = nil;
    dm_ios_audio_session_plan plan = dm_ios_audio_session_plan_for(active, dm_audio_muted());
    AVAudioSessionCategory cat = plan.play_and_record ? AVAudioSessionCategoryPlayAndRecord : AVAudioSessionCategoryPlayback;
    AVAudioSessionCategoryOptions opts = session_options_from_mask(plan.options);
    if (![s setCategory:cat mode:AVAudioSessionModeDefault options:opts error:&e]) {
        LOG("[RED] audio input: AVAudioSession category failed: %s", e.localizedDescription.UTF8String);
        return -1;
    }
    [s setPreferredSampleRate:48000 error:nil];
    [s setPreferredIOBufferDuration:0.005 error:nil];
    if (![s setActive:YES error:&e]) {
        LOG("[RED] audio input: AVAudioSession activation failed: %s", e.localizedDescription.UTF8String);
        return -1;
    }
    return 0;
}

static void copy_ns(NSString *s, char out[0x100], const char *fallback) {
    const char *utf8 = s.UTF8String;
    strlcpy(out, utf8 && *utf8 ? utf8 : fallback, 0x100);
}

static void current_route_snapshot(char name[0x100], char uid[0x100], char port_type[0x100], double *rate, int *channels, int *has_port) {
    AVAudioSession *session = AVAudioSession.sharedInstance;
    AVAudioSessionPortDescription *port = session.currentRoute.inputs.firstObject;
    if (has_port) *has_port = port != nil;
    if (name) copy_ns(port.portName, name, "Unknown input device");
    if (uid) copy_ns(port.UID, uid, "unknown");
    if (port_type) copy_ns(port.portType, port_type, "unknown");
    if (rate) *rate = dm_ios_audio_input_rate(session.sampleRate);
    if (channels) *channels = dm_ios_audio_input_channels(session.inputNumberOfChannels);
}

int dm_audio_input_platform_device_available(void) {
    if (AVAudioApplication.sharedInstance.recordPermission != AVAudioApplicationRecordPermissionGranted) return 0;
    return AVAudioSession.sharedInstance.isInputAvailable ? 1 : 0;
}

int dm_audio_input_platform_failed(void) { return atomic_load_explicit(&g_input.failed, memory_order_acquire); }

int dm_audio_input_platform_route_changed(void) {
    if (!dm_audio_input_platform_device_available()) return 1;
    char uid[0x100], port_type[0x100];
    double rate = 0.0;
    int channels = 0, has_port = 0;
    current_route_snapshot(NULL, uid, port_type, &rate, &channels, &has_port);
    pthread_mutex_lock(&g_input_lock);
    int changed = !g_input.unit || dm_audio_input_platform_failed() || !has_port ||
                  strcmp(g_input.uid, uid) != 0 || strcmp(g_input.port_type, port_type) != 0 ||
                  g_input.format.mSampleRate != rate || g_input.channel_count != channels;
    pthread_mutex_unlock(&g_input_lock);
    return changed;
}

static void input_cleanup_locked(void) {
    if (!g_input.unit) return;
    if (atomic_exchange_explicit(&g_input.running, 0, memory_order_acq_rel)) AudioOutputUnitStop(g_input.unit);
    while (atomic_load_explicit(&g_input.callbacks, memory_order_acquire)) sched_yield();
    AudioUnitUninitialize(g_input.unit);
    AudioComponentInstanceDispose(g_input.unit);
    for (int i = 0; i < INPUT_CHANNEL_MAX; i++) { free(g_input.planes[i]); g_input.planes[i] = NULL; }
    free(g_input.buffers); g_input.buffers = NULL;
    g_input.unit = NULL; g_input.channel_count = 0; g_input.max_frames = 0;
    memset(g_input.name, 0, sizeof g_input.name);
    memset(g_input.uid, 0, sizeof g_input.uid);
    memset(g_input.port_type, 0, sizeof g_input.port_type);
    memset(&g_input.format, 0, sizeof g_input.format);
    atomic_store_explicit(&g_input.failed, 0, memory_order_release);
}

static OSStatus input_proc(void *ctx, AudioUnitRenderActionFlags *flags, const AudioTimeStamp *time, UInt32 bus, UInt32 frames, AudioBufferList *io) {
    (void)bus; (void)io;
    input_device *d = ctx;
    atomic_fetch_add_explicit(&d->callbacks, 1, memory_order_acquire);
    if (!atomic_load_explicit(&d->running, memory_order_acquire) || atomic_load_explicit(&d->failed, memory_order_acquire)) {
        atomic_fetch_sub_explicit(&d->callbacks, 1, memory_order_release);
        return noErr;
    }
    if (!d->buffers || frames > d->max_frames) {
        atomic_store_explicit(&d->failed, 1, memory_order_release);
        atomic_fetch_sub_explicit(&d->callbacks, 1, memory_order_release);
        return kAudio_ParamError;
    }
    for (int i = 0; i < d->channel_count; i++) {
        d->buffers->mBuffers[i].mData = d->planes[i];
        d->buffers->mBuffers[i].mDataByteSize = frames * sizeof(float);
    }
    OSStatus status = AudioUnitRender(d->unit, flags, time, 1, frames, d->buffers);
    if (status != noErr) {
        atomic_store_explicit(&d->failed, 1, memory_order_release);
        atomic_fetch_sub_explicit(&d->callbacks, 1, memory_order_release);
        return status;
    }
    const float *planes[INPUT_CHANNEL_MAX];
    for (int i = 0; i < d->channel_count; i++) {
        planes[i] = d->buffers->mBuffers[i].mData;
        if (!planes[i]) {
            atomic_store_explicit(&d->failed, 1, memory_order_release);
            atomic_fetch_sub_explicit(&d->callbacks, 1, memory_order_release);
            return kAudio_ParamError;
        }
    }
    dm_audio_input_process(planes, d->channel_count, frames, d->format.mSampleRate);
    atomic_fetch_sub_explicit(&d->callbacks, 1, memory_order_release);
    return noErr;
}

static int input_active_route_changed(void) {
    char uid[0x100], port_type[0x100];
    double rate = 0.0;
    int channels = 0, has_port = 0;
    int available = dm_audio_input_platform_device_available();
    if (available) current_route_snapshot(NULL, uid, port_type, &rate, &channels, &has_port);
    pthread_mutex_lock(&g_input_lock);
    int changed = 0;
    if (g_input.unit) {
        changed = !available || dm_audio_input_platform_failed() || !has_port ||
                  strcmp(g_input.uid, uid) != 0 || strcmp(g_input.port_type, port_type) != 0 ||
                  g_input.format.mSampleRate != rate || g_input.channel_count != channels;
    }
    pthread_mutex_unlock(&g_input_lock);
    return changed;
}

static BOOL same_inputs(NSArray<AVAudioSessionPortDescription *> *previous, NSArray<AVAudioSessionPortDescription *> *current) {
    if (previous.count != current.count) return NO;
    for (NSUInteger i = 0; i < current.count; i++) {
        AVAudioSessionPortDescription *a = previous[i], *b = current[i];
        if (![a.UID isEqualToString:b.UID] || ![a.portType isEqualToString:b.portType]) return NO;
    }
    return YES;
}

static void input_listen(void) {
    static dispatch_once_t once;
    dispatch_once(&once, ^{
        dispatch_queue_t queue = dispatch_queue_create("org.nxnative.audio-input.route", DISPATCH_QUEUE_SERIAL);
        [NSNotificationCenter.defaultCenter addObserverForName:AVAudioSessionRouteChangeNotification
                                                        object:nil
                                                         queue:nil
                                                    usingBlock:^(NSNotification *n) {
            NSUInteger reason = [n.userInfo[AVAudioSessionRouteChangeReasonKey] unsignedIntegerValue];
            int is_cat = reason == AVAudioSessionRouteChangeReasonCategoryChange;
            int is_cfg = reason == AVAudioSessionRouteChangeReasonRouteConfigurationChange;
            if (is_cat) return;
            AVAudioSessionRouteDescription *previous = n.userInfo[AVAudioSessionRouteChangePreviousRouteKey];
            int unchanged_inputs = previous ? same_inputs(previous.inputs, AVAudioSession.sharedInstance.currentRoute.inputs) : 0;
            dispatch_async(queue, ^{
                int active_changed = is_cfg && unchanged_inputs ? input_active_route_changed() : 0;
                if (!dm_ios_audio_input_route_should_handle(is_cat, is_cfg, unchanged_inputs, active_changed)) return;
                dm_audio_input_route_changed();
            });
        }];
    });
}

void dm_audio_input_platform_listen(void) { input_listen(); }

static int input_prepare_locked(void) {
    if (g_input.unit) return !atomic_load_explicit(&g_input.failed, memory_order_acquire);
    if (atomic_load_explicit(&g_input.failed, memory_order_acquire)) return 0;
    if (!dm_audio_input_platform_device_available()) return 0;
    if (dm_ios_audio_session_set_input(1) != 0) return 0;

    char name[0x100], uid[0x100], port_type[0x100];
    double sample_rate = 48000.0;
    int channels = 1, has_port = 0;
    current_route_snapshot(name, uid, port_type, &sample_rate, &channels, &has_port);
    if (!has_port) {
        LOG("[RED] audio input: no active iOS input port after PlayAndRecord activation");
        return 0;
    }

    AudioComponentDescription desc = { kAudioUnitType_Output, kAudioUnitSubType_RemoteIO, kAudioUnitManufacturer_Apple, 0, 0 };
    AudioComponent component = AudioComponentFindNext(NULL, &desc);
    if (!component) return 0;
    AudioUnit unit = NULL;
    OSStatus status = AudioComponentInstanceNew(component, &unit);
    UInt32 enabled = 1, disabled = 0;
    if (status == noErr) status = AudioUnitSetProperty(unit, kAudioOutputUnitProperty_EnableIO, kAudioUnitScope_Input, 1, &enabled, sizeof enabled);
    if (status == noErr) status = AudioUnitSetProperty(unit, kAudioOutputUnitProperty_EnableIO, kAudioUnitScope_Output, 0, &disabled, sizeof disabled);

    AudioStreamBasicDescription client = {0};
    client.mSampleRate = sample_rate;
    client.mFormatID = kAudioFormatLinearPCM;
    client.mFormatFlags = kAudioFormatFlagIsFloat | kAudioFormatFlagIsPacked | kAudioFormatFlagIsNonInterleaved;
    client.mBytesPerPacket = sizeof(float); client.mFramesPerPacket = 1; client.mBytesPerFrame = sizeof(float);
    client.mChannelsPerFrame = (UInt32)channels; client.mBitsPerChannel = 32;
    if (status == noErr) status = AudioUnitSetProperty(unit, kAudioUnitProperty_StreamFormat, kAudioUnitScope_Output, 1, &client, sizeof client);

    // Raise the slice limit above RemoteIO's default 1156 frames so Bluetooth/USB routes or
    // buffer duration growth never fail AudioUnitRender with kAudioUnitErr_TooManyFramesToProcess.
    UInt32 want_max = INPUT_MIN_MAX_FRAMES;
    if (status == noErr) AudioUnitSetProperty(unit, kAudioUnitProperty_MaximumFramesPerSlice, kAudioUnitScope_Global, 0, &want_max, sizeof want_max);

    AURenderCallbackStruct callback = { input_proc, &g_input };
    if (status == noErr) status = AudioUnitSetProperty(unit, kAudioOutputUnitProperty_SetInputCallback, kAudioUnitScope_Global, 0, &callback, sizeof callback);
    if (status == noErr) status = AudioUnitInitialize(unit);
    UInt32 max_frames = 0, size = sizeof max_frames;
    if (status == noErr) status = AudioUnitGetProperty(unit, kAudioUnitProperty_MaximumFramesPerSlice, kAudioUnitScope_Global, 0, &max_frames, &size);
    if (status != noErr) {
        LOG("[RED] audio input: RemoteIO prepare failed (%d)", (int)status);
        if (unit) { AudioUnitUninitialize(unit); AudioComponentInstanceDispose(unit); }
        return 0;
    }
    if (max_frames < INPUT_MIN_MAX_FRAMES) max_frames = INPUT_MIN_MAX_FRAMES;

    AudioBufferList *buffers = calloc(1, sizeof(AudioBufferList) + ((size_t)channels - 1) * sizeof(AudioBuffer));
    if (!buffers) { AudioUnitUninitialize(unit); AudioComponentInstanceDispose(unit); return 0; }
    buffers->mNumberBuffers = (UInt32)channels;
    float *planes[INPUT_CHANNEL_MAX] = {0};
    for (int i = 0; i < channels; i++) {
        planes[i] = calloc(max_frames, sizeof(float));
        if (!planes[i]) { status = kAudio_MemFullError; break; }
        buffers->mBuffers[i].mNumberChannels = 1;
        buffers->mBuffers[i].mDataByteSize = max_frames * sizeof(float);
        buffers->mBuffers[i].mData = planes[i];
    }
    if (status != noErr) {
        for (int i = 0; i < INPUT_CHANNEL_MAX; i++) free(planes[i]);
        free(buffers); AudioUnitUninitialize(unit); AudioComponentInstanceDispose(unit); return 0;
    }

    g_input.unit = unit; g_input.format = client; g_input.buffers = buffers;
    g_input.max_frames = max_frames; g_input.channel_count = channels;
    strlcpy(g_input.name, name, sizeof g_input.name);
    strlcpy(g_input.uid, uid, sizeof g_input.uid);
    strlcpy(g_input.port_type, port_type, sizeof g_input.port_type);
    for (int i = 0; i < INPUT_CHANNEL_MAX; i++) g_input.planes[i] = planes[i];
    atomic_store_explicit(&g_input.failed, 0, memory_order_release);
    fprintf(stderr, "[dm] audio input: opened device=\"%s\" port=\"%s\" uid=\"%s\" rate=%.0f channels=%d\n",
            g_input.name, g_input.port_type, g_input.uid, client.mSampleRate, channels);
    return 1;
}

int dm_audio_input_platform_prepare(void) {
    input_listen();
    pthread_mutex_lock(&g_input_lock);
    int ok = input_prepare_locked();
    pthread_mutex_unlock(&g_input_lock);
    return ok ? 0 : -1;
}

int dm_audio_input_platform_start(void) {
    pthread_mutex_lock(&g_input_lock);
    int ok = g_input.unit && !atomic_load_explicit(&g_input.failed, memory_order_acquire);
    if (ok && !atomic_load_explicit(&g_input.running, memory_order_relaxed)) {
        atomic_store_explicit(&g_input.running, 1, memory_order_release);
        OSStatus status = AudioOutputUnitStart(g_input.unit);
        if (status != noErr) {
            atomic_store_explicit(&g_input.running, 0, memory_order_release);
            atomic_store_explicit(&g_input.failed, 1, memory_order_release);
            LOG("[RED] audio input: RemoteIO start failed (%d)", (int)status);
            ok = 0;
        }
    }
    pthread_mutex_unlock(&g_input_lock);
    return ok ? 0 : -1;
}

void dm_audio_input_platform_close(void) {
    pthread_mutex_lock(&g_input_lock);
    input_cleanup_locked();
    pthread_mutex_unlock(&g_input_lock);
}

void dm_audio_input_platform_session_release(void) {
    (void)dm_ios_audio_session_set_input(0);
}

void dm_audio_input_platform_info(char name[0x100], char uid[0x100], double *sample_rate, int *channels) {
    pthread_mutex_lock(&g_input_lock);
    if (name) strlcpy(name, g_input.name[0] ? g_input.name : "unknown", 0x100);
    if (uid) strlcpy(uid, g_input.uid[0] ? g_input.uid : "unknown", 0x100);
    if (sample_rate) *sample_rate = g_input.format.mSampleRate;
    if (channels) *channels = g_input.channel_count;
    pthread_mutex_unlock(&g_input_lock);
}
#else
typedef int dm_audio_input_ios_unused;
#endif
