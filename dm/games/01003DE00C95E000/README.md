# Mary Skelter 2 (`01003DE00C95E000`)

The [profile](game.tsv) covers update 1.0.4 (`v262144`) on Nintendo SDK 6.5.0. The game runs on the NSP script's provisional profile. This profile keeps its settings and adds the depth mode. No rewriter patch and no host change is needed.

- GLSLC (`subsdk0`) is not loaded: `main` takes nothing from it that the host does not supply. The split finds 4,117 shaders.
- The game sets NVN's near depth to zero (`[nvn] depth mode near=0`), which the provisional build tested did not record. `depth_mode zero` makes pipelines built ahead of the run use the same vertex entry point as the game.
- The [prewarm list](pso_manifest.tsv.gz) holds 122 render pipelines: 107 from the prewarm inbox and 15 more from the Mac runs below.

## Mac verification

Two five-minute runs of the Mac app on an Apple M5 Max with macOS 27.0.1, both with the default Metal 4 pipelines and an empty pipeline archive on the device. They covered loading a save, walking around two areas and several battles; the first also a map change and saving, the second a gallery movie. Picture, sound and controller input were right in both, the median frame time was 16.7 ms (60 fps), the audio did not underrun, and the host exited with 0. The second run loaded the save the first one wrote.

| | Provisional profile | This profile, with the 96 pipelines the first run recorded |
|---|---|---|
| Pipeline bases in the app's prewarm archive | none | 75 |
| Pipeline bases compiled during the run | 141 | 4 |
| Long frames in which pipelines were built | 16, up to 106 ms | 4, up to 43 ms |

The two runs did not follow the same route, so the last two rows are not an exact comparison. The list has since taken in the four pipelines the second run compiled and the inbox rows; the combined list has not been run.

## Open

- While a save loads, several frames take about 1.0 s each, with either profile. The host builds no pipeline in them and the audio does not underrun. The cause is unknown.
- `[RED] stage 1 cb5` and `cb6 has no uniform buffer bound` for shader `1b67bb546e6b27e5_b`, once each in the first run and not in the second. The slots read as zero ([An unbound uniform slot reads the zero bank](../../../docs/reference/rendering.md#an-unbound-uniform-slot-reads-the-zero-bank)). No wrong picture was seen; whether the shader uses them is not checked.
- Later areas, iPhone and iPad, the add-on content and the base version (`v0`) are untested.
