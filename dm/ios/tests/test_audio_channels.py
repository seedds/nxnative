"""iOS AVAudioSession channel selection policy (ios_audio_channels.h)."""
import pathlib
import subprocess
import tempfile
import unittest


class IosAudioChannelsTests(unittest.TestCase):
    def test_channel_plan_policy(self):
        header = pathlib.Path(__file__).resolve().parents[1] / "Sources/ios_audio_channels.h"
        source = r'''
#include <assert.h>
#include <stddef.h>
#include "ios_audio_channels.h"

int main(void) {
    dm_ios_audio_channel_plan p;

    // Inactive / unknown route maximum: do not call setPreferredOutputNumberOfChannels.
    p = dm_ios_audio_channel_plan_for(0, 0, 0, NULL);
    assert(p.want == 0 && !p.set_preferred && !p.capped && !p.from_env && !p.invalid_env);
    p = dm_ios_audio_channel_plan_for(-1, 2, 0, "6");
    assert(p.want == 0 && !p.set_preferred && !p.capped && p.from_env && !p.invalid_env);

    // Mono route (e.g. Bluetooth HFP): clamp to 1 channel so stereo default never asks for 2.
    p = dm_ios_audio_channel_plan_for(1, 1, 0, NULL);
    assert(p.want == 1 && !p.set_preferred && !p.capped && !p.from_env && !p.invalid_env);
    p = dm_ios_audio_channel_plan_for(1, 2, 0, NULL);
    assert(p.want == 1 && p.set_preferred && !p.capped);
    p = dm_ios_audio_channel_plan_for(1, 1, 0, "6");
    assert(p.want == 1 && !p.set_preferred && !p.capped && p.from_env);

    // Standard stereo speaker / headset route: no unnecessary preference call when already 2 ch.
    p = dm_ios_audio_channel_plan_for(2, 2, 0, NULL);
    assert(p.want == 2 && !p.set_preferred && !p.capped && !p.from_env && !p.invalid_env);
    p = dm_ios_audio_channel_plan_for(2, 6, 6, NULL);
    assert(p.want == 2 && p.set_preferred && !p.capped);
    p = dm_ios_audio_channel_plan_for(2, 2, 0, "6");
    assert(p.want == 2 && !p.set_preferred && !p.capped && p.from_env);

    // 4-channel route: host only supports stereo or 5.1, so negotiate 2 channels.
    p = dm_ios_audio_channel_plan_for(4, 4, 0, "6");
    assert(p.want == 2 && p.set_preferred && !p.capped && p.from_env);
    p = dm_ios_audio_channel_plan_for(4, 2, 2, "6");
    assert(p.want == 2 && !p.set_preferred && !p.capped);

    // HDMI 8-channel EDID with default stereo policy: explicitly request 2 when session is at 6 ch,
    // pin once if preferred != 2, and stop calling on repeat notifications once both are 2.
    p = dm_ios_audio_channel_plan_for(8, 6, 0, NULL);
    assert(p.want == 2 && p.set_preferred && p.capped && !p.from_env && !p.invalid_env);
    p = dm_ios_audio_channel_plan_for(8, 2, 0, NULL);
    assert(p.want == 2 && p.set_preferred && p.capped && !p.from_env && !p.invalid_env);
    p = dm_ios_audio_channel_plan_for(8, 2, 2, NULL);
    assert(p.want == 2 && !p.set_preferred && p.capped && !p.from_env && !p.invalid_env);

    // Explicit stereo via DM_AUDIO_CHANNELS=2, and empty string treated as unset.
    p = dm_ios_audio_channel_plan_for(8, 6, 0, "2");
    assert(p.want == 2 && p.set_preferred && p.capped && p.from_env && !p.invalid_env);
    p = dm_ios_audio_channel_plan_for(8, 6, 0, "");
    assert(p.want == 2 && p.set_preferred && p.capped && !p.from_env && !p.invalid_env);

    // Opt-in 5.1 via 6, 0, or auto; idempotent once current and preferred are both 6.
    const char *surround[] = {"6", "0", "auto"};
    for (unsigned i = 0; i < sizeof surround / sizeof *surround; i++) {
        p = dm_ios_audio_channel_plan_for(8, 2, 0, surround[i]);
        assert(p.want == 6 && p.set_preferred && !p.capped && p.from_env && !p.invalid_env);
        p = dm_ios_audio_channel_plan_for(8, 6, 0, surround[i]);
        assert(p.want == 6 && p.set_preferred && !p.capped && p.from_env && !p.invalid_env);
        p = dm_ios_audio_channel_plan_for(6, 6, 6, surround[i]);
        assert(p.want == 6 && !p.set_preferred && !p.capped && p.from_env && !p.invalid_env);
    }

    // Invalid DM_AUDIO_CHANNELS values never silently enable 6 channels; fall back to stereo.
    const char *bad[] = {"1", "3", "4", "8", "-1", "abc", "2 ", "0x6"};
    for (unsigned i = 0; i < sizeof bad / sizeof *bad; i++) {
        p = dm_ios_audio_channel_plan_for(8, 6, 0, bad[i]);
        assert(p.want == 2 && p.set_preferred && p.capped && !p.from_env && p.invalid_env);
    }
    return 0;
}
'''
        with tempfile.TemporaryDirectory() as tmp:
            c = pathlib.Path(tmp) / "test.c"
            exe = pathlib.Path(tmp) / "test"
            c.write_text(source)
            subprocess.run(["cc", "-Wall", "-Wextra", "-Werror", "-I", str(header.parent), str(c), "-o", str(exe)], check=True)
            subprocess.run([str(exe)], check=True)

    def test_audio_session_policy_and_input_format(self):
        host_dir = pathlib.Path(__file__).resolve().parents[2] / "host"
        source = r'''
#include <assert.h>
#include <math.h>
#include "ios_audio_session.h"

int main(void) {
    dm_ios_audio_session_plan p;
    const unsigned mic_opts = DM_IOS_AUDIO_OPT_DEFAULT_SPEAKER |
                              DM_IOS_AUDIO_OPT_ALLOW_BT_A2DP |
                              DM_IOS_AUDIO_OPT_ALLOW_AIRPLAY |
                              DM_IOS_AUDIO_OPT_OVERRIDE_MUTED_MIC;

    // Mic inactive: stay strictly in Playback (MixWithOthers only while muted).
    p = dm_ios_audio_session_plan_for(0, 0);
    assert(!p.play_and_record && p.options == 0);
    p = dm_ios_audio_session_plan_for(0, 1);
    assert(!p.play_and_record && p.options == DM_IOS_AUDIO_OPT_MIX);

    // Mic active: PlayAndRecord with speaker, A2DP, AirPlay, hardware-mute override, plus MixWithOthers when muted.
    p = dm_ios_audio_session_plan_for(1, 0);
    assert(p.play_and_record && p.options == mic_opts);
    p = dm_ios_audio_session_plan_for(1, 1);
    assert(p.play_and_record && p.options == (mic_opts | DM_IOS_AUDIO_OPT_MIX));

    // Hardware input sample-rate and channel sanitization.
    assert(dm_ios_audio_input_rate(48000.0) == 48000.0);
    assert(dm_ios_audio_input_rate(44100.0) == 44100.0);
    assert(dm_ios_audio_input_rate(16000.0) == 16000.0);
    assert(dm_ios_audio_input_rate(0.0) == 48000.0);
    assert(dm_ios_audio_input_rate(-48000.0) == 48000.0);
    assert(dm_ios_audio_input_rate(4000.0) == 48000.0);
    assert(dm_ios_audio_input_rate(384000.0) == 48000.0);
    assert(dm_ios_audio_input_rate(NAN) == 48000.0);

    assert(dm_ios_audio_input_channels(-2) == 1);
    assert(dm_ios_audio_input_channels(0) == 1);
    assert(dm_ios_audio_input_channels(1) == 1);
    assert(dm_ios_audio_input_channels(2) == 2);
    assert(dm_ios_audio_input_channels(8) == 8);
    assert(dm_ios_audio_input_channels(16) == 8);

    // Input route-change notification filter policy.
    assert(!dm_ios_audio_input_route_should_handle(1, 0, 0, 0)); // CategoryChange ignored even if inputs differ (Playback <-> PlayAndRecord)
    assert(!dm_ios_audio_input_route_should_handle(1, 0, 1, 1));
    assert(!dm_ios_audio_input_route_should_handle(0, 1, 1, 0)); // Output-only RouteConfigurationChange ignored
    assert(dm_ios_audio_input_route_should_handle(0, 1, 1, 1));  // RouteConfigurationChange that changes active capture rate/channels handled
    assert(dm_ios_audio_input_route_should_handle(0, 1, 0, 0));  // RouteConfigurationChange with changed input port handled
    assert(dm_ios_audio_input_route_should_handle(0, 0, 1, 0));  // Hardware plug/unplug handled even while idle in Playback
    return 0;
}
'''
        with tempfile.TemporaryDirectory() as tmp:
            c = pathlib.Path(tmp) / "test_session.c"
            exe = pathlib.Path(tmp) / "test_session"
            c.write_text(source)
            subprocess.run(["cc", "-Wall", "-Wextra", "-Werror", "-I", str(host_dir), str(c), "-o", str(exe)], check=True)
            subprocess.run([str(exe)], check=True)


if __name__ == "__main__":
    unittest.main()
