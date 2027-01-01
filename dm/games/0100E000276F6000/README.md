# The Wolf Among Us Remastered (`0100E000276F6000`)

Nintendo Switch update 1.0.1 (`v65536`) uses Telltale Tool, Nintendo SDK 22.2.5, NVN and FMOD. The host loads `main`, the Nintendo movie module (`subsdk0`) and `sdk`. The standard 4 GiB layout fits the 3.14 GiB heap request in its 3.25 GiB heap region. The game selects NVN depth near = 0 and a one-tick present interval.

## Mac validation

The Mac development build split and compiled all 4,761 shaders (754 vertex, 3,984 pixel and 23 compute) with shader chain `b1ae71a6f159`. The existing reader handles the effect pack in `Fables_nx_base_Shaders.ttarch2`. The title uses the shared rewriter and host. [Telltale effect packs](../../../docs/reference/shaders.md#telltale-effect-packs-in-ttarch2-archives)

On an Apple M6 (`Mac18,5`), macOS 27.2.1 (`26B131`) and Xcode 27.2 (`27B52`), the development host reached the title screen and Episode 1's opening taxi scene in a window with sound and the Metal HUD on. The boot and opening run produced no `[RED]` lines, crashes or reported audio underruns. From a fresh save, press A at the title screen, choose **Maybe Later** at the Telltale account prompt, then choose **Play** and **Start Episode 1**.

## Frame rate

The game uses its original pacing. It presented at 59.9 fps over 10 seconds on Chapter Select (599 frames) and 59.8 fps over five seconds in the opening taxi scene after loading (299 frames). Median on-screen interval was 16.67 ms in both samples. Including the taxi scene's first-use work, the nine-second window averaged 58.2 fps and included a 272 ms frame while the host built pipelines and uploaded textures. The Switch swap chain was 1280 × 720 and the Mac drawable was 2560 × 1440.

## Found on this game

- [Exit request handling section (`MSG_EXIT` / `LockExit`)](../../../docs/reference/services.md#exit-request-handling-section-msg_exit--lockexit): Episode 1 buffers autosaves and checkpoints in RAM (`SaveFileSystem`, 9 files) without writing to `save:` until `AppletMessage 4` (`ExitRequest`, `main+0x68f134`) arrives. On Mac, a clean quit flushed and committed all 9 files in 0.46 s and the next launch loaded all 9 files from `save:/`; on iOS, use **Quit Game** in the in-game gear menu rather than swiping the app away.

## Open

- Later gameplay, online features, the base release, and iPhone verification of the iOS **Quit Game** flush await validation.
- Final Mac and iOS builds and iPhone testing were skipped.
