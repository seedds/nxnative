# Super Mario Party (`010036B0034E4000`)

The [game profile](game.tsv) registers Switch update 1.1.0 (`v131072`) over the base NSP. It uses NintendoWare Bezel Engine 1.21.1 on NVN with Nintendo SDK 9.4.0. The standard rewriter handled `main`, the two `subsdk` modules, `sdk`, and all 20 registered NROs under `nro/NX_Master`.

## Profile and shaders

- The NPDM declares no system resource memory. Startup requests a 3.14 GiB heap in the standard 4 GiB address layout.
- The game sets NVN near depth to zero and switches window origin to upper left. The profile records the depth mode for offline pipeline builds.
- The shared shader split reads the Bezel Engine archives and the three outputs the game's own GLSLC compiler produces at startup. The Mac builds produced all 11,201 shaders on chains `cb83384d4e4b` and `a9991526bbf5` with Metal `32023.922`. The build generates the shader tables from the game files.

## On the Mac

The development host ran in docked mode with the Metal HUD and audio enabled on an Apple M6, macOS 27.2.1 (26B131), and Xcode 27.2 (27B52). The smoke runs covered player setup, the intro, the title, character selection, a save commit and movement at the Party Plaza entrance. The host logged no runtime `[RED]` diagnostics. A warm 300-frame sample at the plaza had a 16.67 ms median and 16.68 ms p95. With pipeline prebuild skipped, the first cutscene draw took up to 2.98 seconds while compiling pipelines. One run logged two startup audio underruns and the following samples logged zero.

For a development build, use `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac`. Add `DM_METAL_HUD=1` to the printed launch command. The game asks for a single Joy-Con per player in horizontal hold. Once horizontal hold is set, whole-controller **L**/**R** (Mac keyboard **Q**/**E**, **[**/**]**, touch gamepad **L**/**R**, or an extended pad / lone iOS Joy-Con's shoulders) act as **SL** and **SR**, **A** (**J**) confirms, and **WASD** / left stick move. On a real Joy-Con read natively, use the rail buttons labelled SL and SR. [Controls on an emulated single Joy-Con](../../../docs/reference/services.md#controls-on-an-emulated-single-joy-con)

## Open

- The base NSP alone, boards, minigames, motion controls, and multiplayer remain untested. Final Mac and iOS packages were skipped, and there was no iOS device test (including touch **L**+**R** and lone Joy-Con **SL**+**SR** at the title screen).

## Found on this game

- [Store-first compare-exchange loops](../../../docs/reference/rewriter.md#store-first-compare-exchange-loops) on 1.0.0.
- [Console motion sensor initialization before controller selection](../../../docs/reference/services.md#console-motion-sensor-initialization-before-controller-selection) on the 1.0.0 launch build.
