# Shadowrun Returns (`0100371013B3E000`)

Shadowrun Returns 1.3.0 is Switch update `v196608` over the base game. It uses Unity 2020.3.25f1 IL2CPP, FMOD, Nintendo SDK 13.3.2 and NVN 55.15. The [profile](game.tsv) loads `main`, `NintendoSDK_movie` (`subsdk0`) and `sdk`.

## Found on this game

- The game selects near-zero NVN depth at boot. The profile uses that depth mode for offline pipelines. The standard split and translation built all 5,069 Mac shader stages from Unity assets and `main` with zero unresolved binding slots.
- The NPDM declares 16 MiB of system resource. Unity reserves 3.14 GiB with `nn::mem::StandardAllocator::Initialize` at startup and takes more regions as it loads the first scene. With a 4.375 GiB alias region, it exhausted the address space and received a null pool pointer. The store at `main+0x8752d8` faulted at `0xffffe0`, the 16 MiB pool size minus 32 bytes. The same scene loaded with the normal 64 GiB Mac alias region, where live reservations reached +4.75 GiB.
- The profile's 2.5 GiB `stdalloc_cap` works around the smaller iOS virtual address space through the existing host allocator hook. It preserves the Switch application pool and leaves room for Unity's later reservations. With the 4.375 GiB layout enforced on Mac, the opening apartment loaded and live reservations reached +4.13 GiB. See [Measuring address regions and commits](../../../docs/reference/memory.md#measuring-address-regions-and-commits).

## Mac check

On 2026-12-04, the development host on an Apple M6 Mac mini (macOS 27.2.1, Xcode 27.2) reached character creation, wrote an autosave, and loaded the opening apartment in **Down and Out**. The game presented a 1920×1080 image to a 1280×720 drawable.

The initial run exited cleanly with zero red diagnostics and zero Core Audio underruns in the reported callback windows. Combat, later missions and iOS device validation remain open. Final Mac and iOS builds were skipped.

## Frame rate

The profile defaults to 60 FPS. The shared Unity limiter finds `QualitySettings.vSyncCount` and `Application.targetFrameRate` through the engine's internal-call table in the supplied base game (1.0.0) and update (1.3.0). On 1.3.0 the host changes the quality level's count from two to one and presents every display tick. [Unity frame-rate settings](../../../docs/reference/frame-rate.md#unitys-vsynccount-and-targetframerate-found-through-the-internal-call-table).

On the same M6 Mac mini, the display link took **60.0 FPS** at the main menu (1.3 seconds) and in the opening apartment (7 seconds), against **30.0 FPS** in both scenes with `DM_FPS_TARGET=0`. The median display-link interval went from 33.33 to 16.67 ms. From copies of the same save, a 0.65-second left-stick hold ended at the same spot relative to three room landmarks at both rates. Both runs used the 4.375 GiB alias layout and exited cleanly. Metal supplied no actual display timestamps for the samples. The base release was checked offline for limiter recognition.

## Running on the Mac

Pass the NSP folder to [`scripts/build_ipa_from_nsp.py`](../../../scripts/build_ipa_from_nsp.py) with `--platform mac`. Add `DM_METAL_HUD=1` to the printed launch command to show the Metal HUD. Start **New Game** with **A** (**J** on the Mac keyboard), launch **The Dead Man's Switch**, and finish character creation. Press **A** at the **Down and Out** introduction to enter the apartment.
