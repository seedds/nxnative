# Taiko no Tatsujin: Rhythm Festival, Japanese release (`0100BCA0135A0000`)

The [profile](game.tsv) registers Switch update 7.0.0 (`v2097152`) over the base cartridge image. It uses Unity 2020.3.26f1 IL2CPP, CRIWARE, Nintendo SDK 13.3.2 and NVN. The host loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`. `subsdk0` and `sdk` are the same builds as the [US release](../01006B0016AD6000/README.md); `main` differs (`d907a35c…`). The profile's memory, file and graphics settings are the US profile's.

## Shaders

All 1,305 stages from `Data/` and `main` compiled for the Mac with no failures.

## Mac verification

The Mac app built from this profile ran from a fresh save on an M3 Pro MacBook Pro (macOS 27.2.1), with audio muted (`DM_AUDIO_MUTE=1`). The game started in English (`en-US`, from the Mac's language).

1. After the Joy-Con strap notice, press L+R (Q+E on the default Mac keyboard map) on the title.
2. Accept the End User License Agreement and Privacy Policy.
3. The Data Analysis Policy prompt enables Accept and Decline only after the policy has been opened once. Open it, press B, then choose either. The run declined, and the game set Network Functions Usage to hide.
4. Press Plus to skip the Chapter 1 dialogue, confirm the Pro Controller preset and press Plus to end the button tutorial.

This starts **Donderful Everyday** on Easy. The chart ran to the results screen while idle. The song's `AudioOut` (#2) logged zero underruns across 30,000 device callbacks. The run logged zero `[RED]` lines and exited cleanly.

## Open

- Japanese text (`DM_LANG=ja`), DLC playback, online play and iOS remain unverified.
