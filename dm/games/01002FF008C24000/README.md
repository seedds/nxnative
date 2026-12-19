# Ring Fit Adventure (`01002FF008C24000`)

Switch update 1.2.0 (`v327680`), Nintendo SDK 9.3.0 and NVN API 53.313. The game uses Nintendo's sead, agl and gsys. The host loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`. The NPDM declares no system resource. The game set a 3.14 GiB process heap during `nninitStartup` on the Mac.

## Mac boot

The development host played the Suit-Up Guide and reached the animated 3D gym from a fresh save. At 1920 × 1080 on an Apple M6 Mac mini running macOS 27.2.1 (26B131) with Xcode 27.2 (27B52), the guide displayed 61.7 fps and the gym displayed 60.5 fps in separate 20-second samples. The median presented interval was 16.67 ms in both. Exercise gameplay FPS is unknown.

Use the NSP script with `--platform mac --seen-shaders` for this boot route. Launch its command with `DM_METAL_HUD=1`. Return sends Plus and skips the guide after it starts. The offline split found 13,745 stages. The registered profile's 191 recorded keys built 1,103 stages including linked partners. The partial library logged the expected missing stamp and `c1_full.tsv` diagnostics. The registered run reached the gym with no missing shader messages and exited cleanly. CoreAudio's first callback sample had underruns that cleared in later samples.

## Found on this game

- [NVN1 primitive drawer and font programs](../../../docs/reference/shaders.md#nvn1-primitive-drawer-and-font-programs). Four keys observed at boot matched the loose files `System/PrimitiveRenderer/primitive_drawer_nvn_shader.bin` and `System/Font/nvn_font_shader_jis1_mipmap.bin` by control and code bytes. The regular font file `System/Font/nvn_font_shader_jis1.bin` uses the same layout.
- [Physical Ring-Con over the original right Joy-Con](../../../docs/reference/services.md#physical-ring-con-over-the-original-right-joy-con).
- [Dual assignment on the other half of a split Joy-Con pair](../../../docs/reference/services.md#dual-assignment-on-the-other-half-of-a-split-joy-con-pair).
- [A split Joy-Con's rest query used the physical player slot](../../../docs/reference/services.md#a-split-joy-cons-rest-query-used-the-physical-player-slot).
- [Original Joy-Con IR pulse records](../../../docs/reference/services.md#original-joy-con-ir-pulse-records).
- [Re-enabling a disabled Ring-Con](../../../docs/reference/services.md#re-enabling-a-disabled-ring-con).

## Physical Ring-Con bring-up

Physical tests on an Apple M4 Mac mini running macOS 27.2.1 with Xcode 27.2
used an original left/right Joy-Con pair and a Ring-Con. The tester confirmed
exercise gameplay and subsequently confirmed that the repeated Suit-Up Guide /
Ring-Con-disconnected problem was resolved. The game is 1.2.0, main build ID
`b0a94a27a8ea158cf81fc9b83e9366e6`, SDK build ID
`230994acc1eb0f13878dd155361beff3`. The hardware-tested app was built from
`43ff3b7906a5ae50da814c356bb4013a167a0115` plus this adaptation.

The game reads actual Ring-Con firmware (44), factory/user calibration replies
and force samples. A standalone squeeze/pull capture measured raw force values
2944 through 3711; guest probes confirmed successful sample reads with advancing
sampling numbers. The standalone probe did not write calibration or firmware.
Gameplay also sends accessory command `0x10011a04`; its semantics still need
review before making a broader claim about stored-calibration writes.

Two input problems blocked setup. IMU mode 3 fed non-raw gyro bytes to the raw
decoder; the 3, 2, 1 transition restored near-zero angular velocity at rest while
accessory polling continued. The split pair's other npad reported dual assignment
but a JoyLeft style, so the game repeatedly disconnected npad 1
(`main+0xfd6f4`) and showed only the gym background. Consistent assignment and
connected-side reporting ends this loop. The right Joy-Con stays single on npad
0; the left is a left-only JoyDual on npad 1.

An early play session reached 45,300 presented frames (about 12.5 minutes at
60 fps). Its final timing windows reported 16.67 ms median frame interval and
on-screen p99, with no dropped frames in those windows. Earlier windows contained
drops, so this is not a hitch-free-session claim. Logged force values ranged
from 1356 to 4119. Individual exercise modes and calibration steps were not
separately reported by the tester.

## Running response investigation

The tester reported delayed running response. The split left-leg sensor's rest
query read the wrong source while its state query returned moving samples. The
[rest-query fix](../../../docs/reference/services.md#a-split-joy-cons-rest-query-used-the-physical-player-slot)
is in the tested app. A controlled before/after physical response comparison
remains pending.

The game uses the six-axis state API, whose added playout delay is zero;
`DM_IMU_DELAY` affects a different API. In 258 sparse left Joy-Con diagnostic
samples, reconstructed sample time to callback arrival ranged from 0.0 to
14.6 ms (median 5.1 ms); this is not the entire physical transport delay. Five
300-frame adventure windows had present-to-screen medians of 63.3-63.7 ms,
16.67 ms on-screen p99 and no drops. Other windows reached about 80 ms and had
drops. These are display-pipeline measurements, not motion-to-screen latency.
`DM_PRESENT_LINK=0` remains an untested candidate based on the
[fixed-rate display-link finding](../../../docs/reference/frame-rate.md#fixed-rate-display-link-delay-remains-at-latency-1).

## IR thumb measurement adaptation

The requested IR feature is the post-exercise thumb heart-rate measurement.
`main+0x1565e0c` starts hand-analysis mode 1; SDK 9.3 maps it to Tera plugin mode
5. At `main+0x1565e94` the game requests up to 16 states with prefix 2, bit count
2 and minimum sampling 0; the SDK caps this to five. The game feeds each raw
300-byte payload to its own pulse decoder. No estimated or placeholder heart
rates are supplied.

A standalone physical probe received 518 mode-`0x0d` packets in 7.998 seconds
from a right Joy-Con with MCU 9.32. Byte 52 is a rolling sequence, not a fragment
index. A production-backend ASan/UBSan probe completed two IR start/stop cycles
with 94 distinct records each. Force samples stopped during IR ownership and
resumed afterward. An uncached firmware-query test also read 9.32 and restored
ordinary input before a subsequent Ring-Con capture/restore cycle.

The first in-game attempt returned to the installation guide before
`RunHandAnalysis` was called: disabling the Ring-Con invalidated its still-live
SDK handle, and re-enabling did not wake its MCU. The
[re-enable fix](../../../docs/reference/services.md#re-enabling-a-disabled-ring-con)
retains connection identity separately from MCU readiness. A physical
reproduction failed on the first re-enable before the fix and passed three
consecutive cycles afterward. Two mixed tests captured 161 and 168 IR records,
then restored real force samples when enabling during capture and after stop.

The revised app completed two actual in-game IR captures with 1,575 and 1,076
records. Ring-Con initialization and polling resumed after both. The tester
confirmed the disconnection symptom was fixed, but did not explicitly confirm a
displayed heart-rate value. The first stop had subcommand `0x25` and `0x22`
timeouts and an approximately 4.66-second stall; subsequent Ring-Con
initialization recovered. The second stop restored the transport successfully.
The cause of the intermittent stop timeout remains open. A later web-page flow
reported missing `dmweb://doc/manifest.json` and a no-frame watchdog warning;
that session is not a clean full-game regression pass.

The [service entry](../../../docs/reference/services.md#original-joy-con-ir-pulse-records)
describes ownership, SDK records and unsupported processor paths. Targeted HID,
Joy-Con, bus, IR, service and production bus-state-machine tests passed; the
682-check HID suite and bus state-machine tests also passed under ASan/UBSan.
The test app passed strict recursive code-signature verification. After rebasing onto `924c55ab992f`, the full
`regress.py check --games 01002FF008C24000` against that upstream revision
passed all 13,745 shader stages with unchanged MSL and no new interface failures
(chain `7752ec7001b4`). There is no smoke route, so this harness result does not
cover gameplay; physical gameplay testing remains on the earlier app described
above.

## Open

- Verify a displayed heart-rate result and continued exercise, investigate the
  intermittent IR-stop timeout, and map nonzero ambient-noise thresholds.
- Document repeatable leg-strap motion, Ring-Con orientation, strength
  calibration, individual exercise modes, and reconnect/relaunch tests beyond
  the tester's playable report. Other games remain unchecked.
- iOS, Joy-Con 2 accessories, other IR processor modes and direct IRS
  shared-memory clients are not implemented. See
  [Nintendo's control guide](https://www.nintendo.com/en-gb/Support/Purchases-Subscriptions/Games/How-Do-I-Control-the-Game-Ring-Fit-Adventure--1664664.html).
