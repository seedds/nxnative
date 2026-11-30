# The Elder Scrolls V: Skyrim (`01000A10041EA000`)

Update 1.1.404.0 (`v393216`) over the base game. Bethesda's Creation Engine uses Havok, Bink movies and NVN on SDK 14.3.0. The modules are `main` and `sdk`. The merged RomFS is 12.4 GiB and contains 89 BSA archives, game and add-on data, and the Bink startup movie.

## What it needs

| Setting | Why |
| --- | --- |
| `mem_alias 0x200000000`, `mem_reserve 0x228000000` | The boot reserves through alias +6.92 GiB and the opening carriage scene reaches +7.11 GiB. Forcing the profile's 8 GiB alias on the Mac passes both. With 5.375 GiB of alias space in a 6 GiB guest block, the game crashes on a null pointer at `main+0xc02e54` before presenting. The Mac defaults to the console's 64 GiB alias region. |
| `sys_resource 0x800000` | The NPDM declares 8 MiB of system resource and the game maps its memory itself. |
| `depth_mode zero` | The game selects near-zero depth through `nvnDeviceSetDepthMode` at boot. |

The SDK rewriter applies its existing rules to `2aef2cff…`.

### Havok startup thread registration

Skyrim starts `AsyncFileIOThread` and `InputThread` before installing its Havok thread listener. If their entry notifications arrive after installation, both take slots in Havok's 16-entry memory-router table. `SaveLoad thread` then traps with `Too many threads` in `hkFreeListMemorySystem.cpp` at `main+0x10a1d7c` on the update and `main+0xf74578` on the base game. A passing boot can leave both helpers outside the table. Both helpers can run on any guest application core. Same-core preemption orders pinned peers.

The rewriter excludes those two startup singleton objects from this listener's entry and exit notifications. This works around a timing dependency in Skyrim's thread startup code. It preserves the helpers' normal execution and the other thread listeners. The Skyrim profile matches the complete listener, game startup and input initializer functions and derives both singleton addresses from the matched code. All three functions must match before it applies the guard. The base game (1.0.12.517175) and update 1.1.404.0 use different implementations. The update rewrites byte-identically when only its build ID changes.

## Mac validation

All 23,133 update shaders compiled with Xcode 27.2 (27B52). On Apple M6 with macOS 27.2.1, four of ten update launches tracing Havok registration hit the unpatched race. Delaying only the two helper threads at guest entry reproduced the trap on both versions. With the same delays and the matched guard, both helpers took the guard and the game continued on both versions. ARM64 instruction checks exercised both helpers and other objects on entry and exit.

A 60-second windowed run of the update with the matched guard, the Metal HUD and the 8 GiB alias region reached the title menu, the controller notice, and the opening carriage scene from a new save. The run logged zero missing shaders and zero crashes. In the carriage scene, frames 1201–1500 had a median frame time of 33.34 ms and a p95 of 34.08 ms at 1600×900.

The base game built with its own 23,133 Mac shaders using a derived profile. Its 60-second windowed smoke check showed the controller notice and logged zero missing shaders and zero crashes. Its mapped regions reached +7.75 GiB of the 8 GiB alias region during the run.

In the Mac window, press J for A to open the title menu, select **New**, then acknowledge the controller notice. For the same brief smoke route from a fresh save, use `DM_KEYS=11:A,14:A,17:A`.

## Frame rate

The game initializes its NVN window with present interval 2. The profile uses `present_interval display` and `fps_target 60` to pace the game at one 60 Hz presentation tick per frame. Select **Frame rate → 30 fps** to restore the two-tick cadence. This setting follows the game profile across builds. See [A present interval that is the game's only limit](../../../docs/reference/frame-rate.md#a-present-interval-that-is-the-games-only-limit-in-display-mode).

On Apple M6 with macOS 27.2.1 and update 1.1.404.0, the opening carriage scene at 1600×900 went from 33.34 ms median frame time (p95 33.76 ms) to 16.67 ms (p95 16.95 ms). These are 300-frame windows from the last seconds of the 85-second runs. Both runs used the same inputs. One-second screenshots of the opening showed a median one-second lead at 60 fps at both ends of the comparison. The update's `iFPSClamp` defaults to zero, and Havok's default `fMaxTime` is 1/60 s.

The same settings on the base game reached 16.66 ms median and 17.08 ms p95 in the opening during a 55-second Mac check. The base and update frame-rate runs had zero missing shaders and zero crashes.

The rebuilt Mac app started at the launcher's 60 fps default and reached the carriage scene with a median of 16.68 ms and a p95 of 17.78 ms (frames 2101–2400). Both packages include the 30 fps launcher option.

## Found on this game

- [Creation Engine FXP shaders in BSA archives](../../../docs/reference/shaders.md#creation-engine-fxp-shaders-in-bsa-archives). The split finds 23,080 keys in `Data/Skyrim - Shaders.bsa` and 53 in `main`. The archive supplies 24 of the 30 keys requested in the first 15 seconds of the instrumented boot. The executable supplies the other six.
- [Linear textures whose rows overlap](../../../docs/reference/nvn-objects.md#linear-textures-whose-rows-overlap).

## Open

- The unsigned iOS IPA and all 23,133 iOS shaders built with Xcode 27.2. The IPA uses `--romfs separate` and the matching `RomFS.img`. Its `DM_ENTITLEMENTS` plist requests Increased Memory Limit and [Extended Virtual Addressing](https://developer.apple.com/documentation/bundleresources/entitlements/com.apple.developer.kernel.extended-virtual-addressing). Device signing must grant extended addressing for the 8.625 GiB guest reservation. Device boot and gameplay remain untested.
- Later gameplay remains untested on both versions.
