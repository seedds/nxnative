// iOS AVAudioSession output channel selection (front_ios.m):
// Default to stereo (2 channels, clamped to route_max for mono routes) because iOS has no
// HDMI speaker-layout setting or query API (supportedOutputChannelLayouts is empty for HDMI),
// and many USB-C HDMI adapters and TVs advertise 6-8 channels in EDID while only playing 2-ch LPCM.
// DM_AUDIO_CHANNELS overrides the policy: "2" forces stereo, "6" / "0" / "auto" allows 6 channels
// on routes with route_max >= 6, and any other non-empty value falls back to stereo.
#pragma once
#include <string.h>

typedef struct {
    long want;           // preferred channel count to apply (0 when route_max <= 0)
    int set_preferred;   // whether to call setPreferredOutputNumberOfChannels:want
    int capped;          // route can do >= 6 channels, but policy chose stereo (2)
    int from_env;        // policy came from a valid DM_AUDIO_CHANNELS value
    int invalid_env;     // DM_AUDIO_CHANNELS was non-empty and not recognized
} dm_ios_audio_channel_plan;

static inline dm_ios_audio_channel_plan dm_ios_audio_channel_plan_for(
    long route_max, long current_channels, long preferred_channels, const char *env) {
    dm_ios_audio_channel_plan p = {0};
    int allow_surround = 0;
    if (env && *env) {
        if (!strcmp(env, "2")) {
            p.from_env = 1;
        } else if (!strcmp(env, "6") || !strcmp(env, "0") || !strcmp(env, "auto")) {
            allow_surround = 1;
            p.from_env = 1;
        } else {
            p.invalid_env = 1;
        }
    }
    if (route_max <= 0) return p;
    if (allow_surround && route_max >= 6) {
        p.want = 6;
    } else {
        p.want = route_max < 2 ? route_max : 2;
        if (route_max >= 6) p.capped = 1;
    }
    // Always request when the session's active channel count differs (HDMI routes can open at 6 ch
    // even when preferredOutputNumberOfChannels was never raised), and pin multichannel routes once
    // while avoiding redundant calls on plain stereo/mono routes or repeat notifications.
    p.set_preferred = current_channels != p.want || (route_max > 2 && preferred_channels != p.want);
    return p;
}
