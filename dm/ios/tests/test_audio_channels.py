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


if __name__ == "__main__":
    unittest.main()
