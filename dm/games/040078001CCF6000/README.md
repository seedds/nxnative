# STREET FIGHTER 6 (`040078001CCF6000`)

The Switch 2 release of STREET FIGHTER 6. The [profile](game.tsv) registers build 1.0.17 (`v0`). The game runs on Capcom's RE Engine on Nintendo SDK 20 and NVN2. Modules `main` and `sdk`; `subsdk0` and `subsdk1` are C libraries `main` takes nothing from that the host does not supply.

## What it needs

| Setting | Why |
|---|---|
| `modules main sdk` | `main` imports only from `sdk`. |
| `sys_resource 0x1400000`, `mem_reserve 0x140000000`, `mem_alias 0x118000000`, `mem_stack 0x10000000`, `app_pool 0x240000000` | The NPDM declares 20 MiB of system resource. In its first 15 s the game's regions reach alias +37.91 GB, which a Mac build's 128 GB alias region holds; an iPhone build checks again. |
| `depth_mode zero` | The game calls `nvnDeviceSetDepthMode` with near = 0 before its first pipelines. |
| `shader_groups re_chunk=sdf` | The shaders are SDF definitions in the KPKA PAKs, in a fifth SDF layout ("STREET FIGHTER 6's form" in [SDF definitions in RE Engine PAKs](../../../docs/reference/shaders.md#sdf-definitions-in-re-engine-paks)). |
| `shader_no_opt 13bdfe72a271949b df2c9e8e1f79287d 9b7d5e02a9edbc16` | Three pixel shaders Apple's GPU compiler for the M3 and later cannot encode after `-O1` ("A shader Apple's GPU compiler encodes only without the front end's optimizer" in the shader reference). Without them the three pipelines are left out of the archive and fail again in play. |

No rewriter cuts or host workarounds are needed.

## Files

- Packed from a NUP holding the game at 1.0.17 and 9 add-ons (costumes); the host reports indices 1–9 as owned.
- Shaders: 78,835 from 1,442 SDF files. The offline pipeline archive for the Mac is 27.2 GB, with no pipeline left out.

## Mac verification

- Apple M4 Pro (macOS 27.3.1, Xcode 27.3), Mac app.
- Several sessions from the title into matches: 60 fps (frame time p50 16.7 ms, p95 16.8–17.4 ms), about 5.4–8.3 GB resident (2.2–4.0 GB GPU allocated), no red line, clean exit.

## Open

- The game starts in Japanese though the host gives `en-US` from `GetDesiredLanguage`; the game's own language options switch it.
- An IPA and iPhone / iPad.
