# Ticket to Ride (`010081D01E246000`)

Switch update 1.10.0 (`v655360`), Unity 6000.0.60f1 IL2CPP with Addressables and FMOD, Nintendo SDK 20.5.19, NVN 55.15. The [game profile](game.tsv) loads `main`, `subsdk0` (NintendoSDK_movie), and `sdk`. The SDK and movie module builds are shared with [BALL x PIT](../010086A022444000/README.md).

## What it needs

- The NPDM declares 16 MiB of system resource. Unity reserves and maps memory itself within the profile's 4.375 GiB alias region. The existing [SDK node-area rule](../../../docs/reference/memory.md#the-sdks-address-region-node-area) matched by function fingerprint. The tutorial reached about +2.51 GiB of alias space with the profile's limit enforced. The optional `ALLOC_BUCKET` matcher skipped its cut because the name reference used a different register. The tested route fit with Unity's original reservation.
- The game sets NVN depth to near = 0. The profile uses that mode for offline pipeline bases.
- The standard shader split found 16,069 stages in Unity data and `main`, including 186 unique stages from the supplied Nordic, India, and San Francisco DLC images. All stages compiled for the Mac, with zero unresolved binding slots. The development pipeline prebuild built 7,982 of 7,995 pairs, with 13 left to the draws and no failures.

## Mac testing

On Apple M6 with macOS 27.2.1 and Xcode 27.2 (27B52), a fresh save reached the title and loaded the USA tutorial. Two destination tickets were selected and confirmed, and play advanced to the first turn. Over 3,001 board frames, median frame time was 16.67 ms and p95 was 16.79 ms. The stereo output produced non-silent 48 kHz PCM with zero underruns after startup. The host reported DLC indices 1, 3, and 5 and committed saves. No crash, missing shader, or red diagnostic appeared in the rendered run.

From the title screen, press A (J on the Mac) to start, choose **New Game**, and accept the tutorial. After **Objective and Tickets**, select two tickets with the D-pad and A, then move down to the checkmark and confirm.

## Open

- Full matches, save reload, DLC gameplay, online modes, the base-only package, and iOS remain untested. Final Mac and iOS packages were skipped.
