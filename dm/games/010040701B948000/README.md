# STAR WARS: Battlefront Classic Collection (`010040701B948000`)

Update 1.0.4 (`v262144`), Nintendo SDK 16.2.0. The collection's launcher loads Battlefront I and Battlefront II from separate NROs and uses the REI renderer on Vulkan.

## What it needs

| Setting | Where | Why |
|---|---|---|
| `modules main sdk` | [`game.tsv`](game.tsv) | The host supplies Vulkan. The build collects `Battlefront1.nro`, `Battlefront2.nro` and `SDL.nro`, all registered by `BattlefrontLauncher.nrr`. |
| `sys_resource 0x0` | `game.tsv` | The NPDM declares zero bytes of system resource. The game uses `SetHeapSize`. |
| `pad_layout full` | `game.tsv` | Both games use the right stick for aiming. |
| `op_mode handheld` | `game.tsv` | Click either **Play** button on the Mac. The host delivers the click as Switch touchscreen input. |

## Mac verification

- On an Apple M4 Pro with macOS 27.2.1 and Xcode 27.2, the full 1.0.4 extraction yielded 1,359 unique shaders. All compiled to Metal.
- Both **Play** buttons loaded their respective game modules. Battlefront I and Battlefront II rendered their title screens and reached Aspyr's first-run license agreement without a red line. Match gameplay remains unverified.
- Battlefront II presented about 48 fps in a window on the MacBook Pro's fixed 47.95 Hz display mode. With `DM_FULLSCREEN=1`, the host's [fullscreen display matching](../../../docs/reference/frame-rate.md#fullscreen-switches-the-screen-to-a-rate-the-frame-rate-divides) selected 120 Hz for the session. After loading, Battlefront II presented 300 frames in 5.00 s. Exiting restored the previous display mode.
- In Battlefront II, the player created a save on the Mac. The log recorded a writable mount and a successful commit after two writes, and the slot was present in the committed save folder. Loading it after a restart remains unverified.
- In a fresh Mac session, Battlefront I also created and committed its own save. The Battlefront II slot remained in the committed save folder.
- The development host opened a visible game window. The standalone Mac bundle passed `codesign --verify --strict`, but macOS held its ad-hoc launcher before startup on this machine. The unsigned iOS build completed with separate RomFS. Device testing remains open.

## Found on this game

- [Vulkan shaders in UCFB archives](../../../docs/reference/rendering.md#vulkan-shaders-in-ucfb-archives) gives the launcher and both games their shaders at build time.
- [Vulkan upload row pitch hint and REI staging rows](../../../docs/reference/rendering.md#vulkan-upload-row-pitch-hint-and-rei-staging-rows) restores the launcher logos and buttons.
- [`VK_EXT_4444_formats`](../../../docs/reference/rendering.md#vk_ext_4444_formats-and-the-4444-packs) gives the REI font atlas the correct alpha channel.
- [`VK_EXT_extended_dynamic_state`](../../../docs/reference/rendering.md#vk_ext_extended_dynamic_state) supplies `vkCmdBindVertexBuffers2EXT` on the REI draw path.
- [The game's own account save](../../../docs/reference/services.md#a-read-only-mount-of-the-games-own-save-data) resolves `ApplicationId` 0 to the calling application.
- [A save mount name reused after Unmount](../../../docs/reference/services.md#a-save-mount-name-reused-after-unmount) lets Battlefront II switch `savedata` to writable before creating a save slot.
