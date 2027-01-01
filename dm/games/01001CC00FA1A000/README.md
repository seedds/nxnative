# Hatsune Miku: Project DIVA Mega Mix (`01001CC00FA1A000`)

The registered build is update 1.0.6 (`v393216`, Western release). It uses Sega's Project DIVA engine, Nintendo SDK 8.3.2, `NintendoSDK_movie`, and NVN. The host loads `main`, `subsdk0` (GLSLC), `subsdk1` (`NintendoSDK_movie`), and `sdk`. `subsdk2` is a byte-identical copy of `sdk` (`0444aea83c4abc8f12a7ac7ba5c0dd3a`) and is not loaded.

## What it needs

- **Memory:** `main.npdm` declares no system resource (`sys_resource 0x0`). `main` never calls `nn::os::SetMemoryHeapSize`: its arenas and 1,224 MB NVN pool live in `main`'s 2.97 GiB (3,037.1 MB) `.bss`, so the profile uses the 256 MB heap region (`mem_reserve 0x40000000`). On tight iOS memory limits, the host's general [file-backed `.bss` mapping](../../../docs/reference/memory.md#giant-module-bss-stayed-anonymous-when-guest-files-were-active) covers this `.bss` when `DM_GUEST_FILE` activates.
- **Graphics and shaders:** the game keeps NVN's default GL depth convention (`near = -w`) and sets a lower-left window origin (`GL`). `shader_split.py` extracts 808 shaders (404 vertex, 404 pixel, 404 variation pairs) from the `.bnsh` files under `/shader/`. All 808 compiled for the Mac host with 0 unresolved bindings, 0 driver-bank reads, and 0 losses; pipeline prebuild built 400 of 404 pair bases (4 left to draws) and all 183 prewarm lines from `pso_manifest.tsv.gz` with 0 failures.
- **Controls:** Arcade Mode uses the D-pad, face buttons, and L/R shoulder buttons for notes and slides (`pad_layout full`).
- **Frame rate:** the game presents natively at interval 1 (60 fps) and requires no frame-rate patch.

## Mac validation

Build with `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac` and run the command it prints. On a fresh save, wait through the startup notices, press A (J on the Mac) at the title screen and autosave notice, dismiss the Tap Play popup (Right, then A), and select **Rhythm Game** -> **Arcade Mode** to enter the `Ievan Polkka` tutorial (hold `+` to skip to Song Select).

Verified on an Apple M6 (`Mac18,5`, macOS 27.3 `26C62`, Apple metal version `32023.928` / `metalfe-32023.928.1`) at 1280×720 windowed with `DM_AUDIO=1` and `DM_METAL_HUD=1`:

- Rendered the startup warnings, opening H.264/AAC attract movie, title screen, autosave (`pl.dat` and `sys.dat`), main menu, loading screen, and `Ievan Polkka` 3D tutorial with zero `[RED]` diagnostics, zero `UNIMPL` calls, and zero missing shaders (`DM_NVN_SHDUMP`).
- **Frame rate:** held 59.6–60.0 fps across steady 300-frame windows through menus and the 3D tutorial (`frame time p50 16.66–16.67 ms`, `p95 16.76–16.82 ms`; GPU `p50 1.44–1.67 ms`, `p95 1.66–2.53 ms`).
- **Audio:** 26,000 device callbacks (48 kHz, 240 frames per callback; `audren` render time 0.02 ms mean / 0.04 ms max) with 0 underruns and 0.0 ms zero-padded.
- **Memory:** stable at 3,781–3,907 MB resident and 844–921 MB GPU allocated across 7,800 frames, with 0 deferred-release growth.
- **DLC:** all 26 supplied DLC entries (indices 1–20, 24, and 33–37) were recognized and mounted at startup.
- **Movies (2026-12-25, Mac headless with `DM_AUDIO=1`):** after fixing the CPU video output port limit and empty-EOS timestamp, the 1920×1080 30 fps SEGA logo movie completed EOS (`136 packets in, 136 frames out`, average `2.10 ms/packet`) and transitioned cleanly into the 1280×720 60 fps *Catch the Wave* opening movie, which decoded and rendered smoothly past 21.8 s (`10.00 s of pictures in 10.00 s (60 pictures a second)`, frame time `p50 16.66–16.68 ms`, 0 movie `[RED]` lines, 0 audio underruns).

## Found on this game

- [CPU-mode video exposes four output indices over 16 internal slots](../../../docs/reference/movies.md#cpu-mode-video-exposes-four-output-indices-over-16-internal-slots) (`#4163`: exposing 16 outputs to CPU-mode clients deadlocked `MovieVideoPolling` ↔ `MovieVideoOutput` at `list.size() = 17 > 7` after ~24–26 frames).
- [Empty video end-of-stream output keeps the last picture's timestamp](../../../docs/reference/movies.md#empty-video-end-of-stream-output-keeps-the-last-pictures-timestamp) (`#4163`: forwarding Mega Mix's `0` EOS input timestamp caused `MovieReceiveInput`'s backward list walk at `main+0x6fbdf4` to spin forever on the sentinel's `+0x18 == 1` field).

## Open

- Full 3D song PV stages beyond the tutorial, Mix Mode, DLC song playback, and on-device iOS testing (including the file-backed `.bss` path) await validation.
- Final Mac `.app` and iOS `.ipa` packages were skipped.
