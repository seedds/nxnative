# Phoenix Wright: Ace Attorney Trilogy (`0100CB000A142000`)

Update 1.1.0 (`v196608`) uses Nintendo SDK 5.5.0 and Unity 2017.4.8f1 IL2CPP with FMOD. The [game profile](game.tsv) loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`. The standard 4 GiB layout for a game with no NPDM system resource fits the 3.14 GiB boot heap in its 3.25 GiB heap region. The game sets NVN near depth to zero at startup, which the profile uses for offline pipeline builds.

The existing Unity reader splits the shaders from the UnityFS bundles and the player resources under `Data/`, plus four GLSLC outputs in `main`. All 21,768 unique stages built for the Mac (12 compute, 9,726 pixel and 12,030 vertex), with zero unresolved shader bindings.

## Mac playtest

On first launch, use Down and A to select **Back** on the privacy notice, then A to dismiss the update notes. The optional **Details** link uses the host's offline web applet stub. Choose **New Game**, then **Play this game** under the first Phoenix Wright: Ace Attorney title. On the Mac keyboard, J is A and the arrow keys move the selection.

Two short development-host runs on an Apple M6 with macOS 27.2.1 (26B131) and Xcode 27.2 (27B52) covered the first-run notices, trilogy and game selection menus, and the opening dialogue of the first case. The game rendered at 1920 × 1080, with a median frame time of 16.67 ms in the opening-case run. Stereo output contained non-silent 48 kHz PCM. The host committed the scratch system save and reopened it on the second run. Both runs ended cleanly with zero `[RED]` lines.

## Open

The base version and later gameplay remain untested. Final macOS and iOS builds and iOS device testing were skipped.
