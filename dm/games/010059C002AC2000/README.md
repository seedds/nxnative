# Minecraft: Story Mode - The Complete Adventure (`010059C002AC2000`)

Version 1.0.0 uses Telltale Tool, FMOD, SDK 0.12.17 and NVN. See [the profile](game.tsv) for all five module IDs. The first thread required [legacy stack placement](../../../docs/reference/memory.md#sdk-0-hardcodes-36-bit-address-space-bounds). The game checks [NVN 52.32](../../../docs/reference/nvn-objects.md#older-nvn-minor-versions-from-the-sdk) during device initialization. The Mac build compiled 246 vertex and 2,449 pixel shaders. Episode 8 and save reload were exercised on M6. Other episodes and iOS have not been fully tested.

## Mac camera reprojection

The full-size depth resolve (`3482cd1039164e18_b`) reads the scene depth before the HUD clears it. Its 768-byte fragment uniform block supplies current and previous view-projection rows 0–3 and 26–29, inverse view rows 18–20, projection scales 10–11, lens parameters at row 5 and depth conversion coefficients at row 34. Consecutive camera captures confirmed the previous matrix. Match the current frame, shader and 1280×720 R32Float output instead of a fixed texture number.

The dedicated Metal kernel converts normalized distance to device depth and projects each point into the previous camera. It does not estimate optical flow. This fallback describes camera motion only. Native motion is used where the game supplies it. No jitter is injected.

With MetalFX Temporal and Apple interpolation enabled, the scaler reconstructs real frames at 2560×1440. The interpolator uses two such frames and 1280×720 depth and motion with a 2× motion scale. Generated frames bypass spatial upscaling. The host resets history after camera discontinuities and falls back to real frames if camera or depth data is missing. No custom frame synthesis fallback is used for this title.

The 60 to 120 fps path requires a 60 fps target, a fixed display with native and active refresh at 120 Hz, and a real-frame hold of exactly two 120 Hz display-link ticks (allowing the nanosecond truncation of the hold). The display link checks the match again before showing a queued generated frame. Otherwise the game can keep Temporal and its real-frame history without allocating interpolation output or encoding synthesis. This experiment retains the existing default frame-generation cadence for other titles.

## Velocity before motion blur

In Episode 8 the velocity draws bind fragment programs `77cfb6906929b4c8_b` and `b991e72f5ed02399_b`. The post-processing pass `8986e286e641bd18_b` reads the resulting RGBA8 texture. Its serial changes and the same allocation has other uses. Do not sample it at presentation.

The Mac packer builds two auxiliary libraries from the exact matching translated sources in the local shader cache (dm/tools/mc_velocity.py). The original fragment output and discard are preserved. A second RG16Float output stores (previous NDC minus current NDC) times (640,360) before the game's blur gain, bias and quantization. The measured gain in fragment uniform row 39.w varied between samples (0.980392, 1.04167, 1.19048). The primary shader reads register 0 and the second reads register 1. Do not invert a constant gain.

A clear sentinel distinguishes uncovered pixels from stationary geometry. Use current-frame finite vectors in range for both MetalFX effects. If a shader variant is missing or a frame lacks a velocity pass, use camera reprojection. The readback counters sample every 16th pixel in both axes. These counts indicate input availability, not motion accuracy. With the debug layer enabled, an Episode 8 checkpoint run had zero velocity hits over 9,720 scene frames. In an arena run 1,741 of the first 3,120 eligible frames had the MRT. The pass turned off for a dialogue and returned later. Independent bone motion and transparent surfaces have not been validated.

## Independent Velocity and Motion Blur

For v0 main build c030115577de4703e8bdcf85eccf440f, GameRender::RenderFrame stores the camera decision at sp+0x44. Two separate tests consume it. The first (main+0x7179b8) gates the inlined Velocity pass and the second (main+0x718184) gates T3PostEffectUtil::Draw(0xe). The loader checks the build and instruction layout before modifying the private mapped copy. It always schedules velocity in eligible views. This preserves the camera update, the scene's depth and object eligibility rules, and the game's original color output.

The Mac launcher's Motion Blur choice sets DM_MCSM_MOTION_BLUR. The default game leaves the second test intact. 0 skips the composite and 1 requests the composite with the game's existing strength. It does not set all cameras to a fixed shutter speed. Generating vectors can cost additional draw calls even with blur disabled.

The earlier coverage measurements above predate this change. With Metal API Validation on M6, the Episode 8 stairs route reported 2,280/2,280 eligible scene frames with velocity for Off and 1,680/1,680 for On. Sampled passes showed the blur shader in 0/10 and 7/7 respectively. These counters describe eligible scene frames, not coverage of every pixel or episode.


## Scene layers, history and motion coverage

For the 1.0.0 render path, snapshot the 1280x720 scene at the end of the 1cf4311bc510ccfc pass before overlays. Match the final f6ce12f9ec10fbc3 copy and reproduce its tone curve from fragment constant block 0, row 18. The difference against the game composite selects late UI and subtitle pixels. After scaling and interpolation, restore those pixels to separate display surfaces, never into either history. This also selects late full-screen fades and cannot separate content already baked into the scene. Semi-transparent text retains the game's original background mix.

The R8Unorm reactive mask measures scene color residual against the previous clean scene at the reprojected coordinate. Off-screen samples and history resets are fully reactive. This is a per-pixel heuristic, not a material ID. History resets include frame/depth discontinuity, layer changes, mismatched previous camera, or a camera jump over 30 degrees, 2 scene units, or a projection scale ratio outside [0.8,1.25]. Camera jump detection is heuristic. Vertical FOV comes from twice the arctangent of reciprocal projection Y scale.

Four Episode 8 runs with 35 sampled frames contained 4,841 draws of 1f1fc74b58f0c75e and 62 of a7c91f78c85017c2. The former reads position and the latter adds UV. Both transform a single position with object and camera history. Neither reads a separate previous skinned position or two skin palettes. This supports rigid part motion but does not demonstrate independently deforming skin velocity. Check animated residuals before assuming per-bone coverage.

The M6 Metal validation run with the arena save logged 19 layer status samples and 13 camera jump detections. The offline t_framegen temporal fixture checks removal from history and restoration on both pictures, mask binding, and positive and negative camera transitions.

## CPU skinning history (Mac v0)

The earlier single-position finding describes the stock vertex programs. The two additional velocity pairs now consume the previous frame's CPU-skinned positions in vertex slot 12. They leave the stock varyings and RGBA8 blur output intact. The RG16Float attachment uses the previous local position, the game's current and relative world transforms, and the previous camera projection. Bone weights and animation blending are already applied by the game. No optical flow is used.

The Switch build's SubmitCPUVertexJobs at main+0x7b026c calls UpdateMeshBuffer and stores its destination at main+0x7b0390. Traces correlate that destination with the memcpy source in GFXPlatform::UpdateBuffer (main+0x11aec0), then with the position stream of the velocity draw. At F1582, 60 captured draws matched all three stages. CreateBuffer uses a three-element ring with 0x38-byte handle spacing. Group consecutive equal-size NVN buffer initializations by that convention and invalidate the generation when any member is finalized. This is a build-specific inference, not an engine-provided entity ID.

The replay thread keeps two bounded banks of packed float3 positions (8 MiB each). Only consecutive frames of a matching generation with equal vertex counts are paired. The previous positions are copied into submission-owned GPU arena storage. Reject ambiguous addresses, invisible/reappearing or recycled meshes, unsupported layouts, and pending buffer writes. The observed eligible layout is stream 0, RGB32F at offset 0, stride 20, direct indexed, zero base vertex and one instance. Other draws retain the normal motion path. This does not guarantee every face, LOD or animation in every episode uses this layout.

Run mc_skin_probe.m against the primary local -vs and -ps libraries. The left triangle has an expected (+8,-9) pixel displacement, the right stays still, and the original blur target must match with and without history.
