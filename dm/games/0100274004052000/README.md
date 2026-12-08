# PAYDAY 2 (`0100274004052000`)

Display 1.1.0 with update `v65536` merged, SDK 3.5.1, Starbreeze's Diesel engine on NVN. Modules `main`, `subsdk0` and `sdk`; the compiled programs are not in `main` but in Diesel record-store banks under `assets/`. Brought up on the Mac: the title screen (`PRESS [L] + [R] TO START`) at 30.0 fps (frame time p50 33.33 ms) with 31 draws per frame, no crash and no red line, from a precompiled shader library that leaves nothing to translate at run time. Not played past the title screen, and no IPA is built.

## Bring-up

```sh
scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --work-dir <work folder> \
    --title-id 0100274004052000 --platform mac --no-heap-check --progress lines
cd <work folder>/run && DM_ROMFS=<work folder>/extract/v65536/RomFS.img \
    DM_SAVE=<work folder>/run/save DM_TEMP=<work folder>/run/temp \
    DM_MSL_DIR=<work folder>/shader/cache \
    DM_NVN_SHMAP=<work folder>/profile/0100274004052000/shader_map.tsv \
    DM_NVN_SHOT=1800:shot.png <work folder>/tools/dmhost <work folder>/patched_v65536
```

- The shader split reads **7 Diesel banks** (6 in `stream_default_1.bundle`, 1 in `stream_default_0.bundle`): 4,034 program placements, **1,534 distinct programs (767 vertex, 767 pixel), 0 rejected**. All 1,534 are `memcmp`-equal to a Mac run's `DM_NVN_SHDUMP` capture, control section (cut to `ctl_len`) and code area: **1,534/1,534 exact, 0 differing, 0 missing**. The reader is [Diesel record-store program banks](../../../docs/reference/shaders.md#diesel-record-store-program-banks).
- The Mac shader build: `shaders 1534: ok 1534` (chain `74966e9badf7`, library inputs `5d254bb846c0`), 0 failures; the pipeline prebuild built 767 pairs / 767 bases, 0 failed.
- The boot (`DM_WINDOW` unset): `>>> nnMain`; `power up to frame 1800: … (30.0 fps)`; `translation up to frame 1800: … 31 draws per frame`; 0 runtime shader translations, 0 `[RED]` lines and 0 crashes. The screenshot at frame 1800 is the title screen with its logo, banknote art and `PRESS [L] + [R] TO START` prompt.
- The provisional profile's memory layout ran the title screen unchanged; no rewriter patch and no host change is keyed to this game.

## Found on this game

- **Shaders:** the game keeps its compiled programs in Diesel `.bundle` record-store banks: [Diesel record-store program banks](../../../docs/reference/shaders.md#diesel-record-store-program-banks).

## What it needs

| Setting | Where | Why |
|---|---|---|
| 5 GB block: `mem_reserve 0x140000000`, `mem_alias 0x118000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000`; `sys_resource 0x1000000` | [`game.tsv`](game.tsv) | the NPDM declares 16 MB of system resource (virtual address memory) and `main` sets a heap: a 5 GB block with a large alias region |
| `modules main subsdk0 sdk` | [`game.tsv`](game.tsv) | every module `main` imports from |
| `shader_groups /assets/=assets …` | [`game.tsv`](game.tsv) | names the split's sources in the shader map |

## Open

- Not played past the title screen: no menu, no heist, no save.
- No IPA; iOS is untested.
- No compute programs are in the banks (the split finds none), so a compute path is untested.
- The two control words the bank's variants differ in (`0x778`, `0x7D0`) are unexplained.
