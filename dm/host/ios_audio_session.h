// Pure-C iOS AVAudioSession category/options and input-format policy shared by
// front_ios.m, audio_input_ios.m, and host-side unit tests (test_audio_channels.py).
#pragma once

enum {
    DM_IOS_AUDIO_OPT_MIX                = 1u << 0,
    DM_IOS_AUDIO_OPT_DEFAULT_SPEAKER    = 1u << 1,
    DM_IOS_AUDIO_OPT_ALLOW_BT_A2DP      = 1u << 2,
    DM_IOS_AUDIO_OPT_ALLOW_AIRPLAY      = 1u << 3,
    DM_IOS_AUDIO_OPT_OVERRIDE_MUTED_MIC = 1u << 4,
};

typedef struct {
    int play_and_record;   // 0: AVAudioSessionCategoryPlayback, 1: AVAudioSessionCategoryPlayAndRecord
    unsigned options;      // bitmask of DM_IOS_AUDIO_OPT_*
} dm_ios_audio_session_plan;

// Stay in Playback whenever microphone capture is inactive so speaker routing,
// Bluetooth A2DP output quality, HDMI surround, and audio mixing stay untouched.
// Under PlayAndRecord, default to the main speaker on iPhone, keep Bluetooth A2DP
// stereo output (instead of dropping to mono HFP), keep AirPlay enabled for TV
// scenes, and opt out of hardware-muted-mic interruptions (e.g. closed iPad Folio).
static inline dm_ios_audio_session_plan dm_ios_audio_session_plan_for(int mic_active, int muted) {
    dm_ios_audio_session_plan p = {0};
    if (muted) p.options |= DM_IOS_AUDIO_OPT_MIX;
    if (mic_active) {
        p.play_and_record = 1;
        p.options |= DM_IOS_AUDIO_OPT_DEFAULT_SPEAKER |
                     DM_IOS_AUDIO_OPT_ALLOW_BT_A2DP |
                     DM_IOS_AUDIO_OPT_ALLOW_AIRPLAY |
                     DM_IOS_AUDIO_OPT_OVERRIDE_MUTED_MIC;
    }
    return p;
}

static inline double dm_ios_audio_input_rate(double sample_rate) {
    return sample_rate == sample_rate && sample_rate >= 8000.0 && sample_rate <= 192000.0 ? sample_rate : 48000.0;
}

static inline int dm_ios_audio_input_channels(long channels) {
    return channels < 1 ? 1 : channels > 8 ? 8 : (int)channels;
}

// Filter AVAudioSessionRouteChangeNotification for microphone capture:
// - CategoryChange comes from our own Playback <-> PlayAndRecord and mute switches; never treat it as
//   a hardware input change (otherwise starting/stopping capture signals AcquireAudioInputDeviceNotification).
// - RouteConfigurationChange fires on output channel-count updates (e.g. HDMI 6ch -> 2ch); only react when
//   input ports actually moved or an active capture unit's rate/channels/port changed.
// - All other reasons (NewDeviceAvailable, OldDeviceUnavailable, Override, WakeFromSleep, etc.) are handled
//   so hot-plug notifications still arrive while the session is idle in Playback (where currentRoute.inputs is empty).
static inline int dm_ios_audio_input_route_should_handle(
    int is_category_change, int is_config_change, int same_inputs, int active_capture_changed) {
    if (is_category_change) return 0;
    if (is_config_change && same_inputs && !active_capture_changed) return 0;
    return 1;
}
