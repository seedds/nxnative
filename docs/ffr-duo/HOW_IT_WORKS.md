# How the FFR Duo shape works

For reverse engineers. Every address is an offset into `main` of FINAL FANTASY RESONANCE v65536 (build ID `84e182f72ee1da4f477804bd05b54c15`, Unreal Engine 5.6.1, arm64) after relocation, as the rewriter and `DM_PROBE=main:<off>` use them. The code is [`dm/games/0100606026F12000/patches.py`](../../dm/games/0100606026F12000/patches.py). The short version is in the game note, [Screen shape](../../dm/games/0100606026F12000/README.md#screen-shape-dm_screen_aspect).

Tags: **VERIFIED** means seen in a disassembly, a probe log or a screenshot. **GUESS** means inferred. **VENDOR** means a claim from the PC mod's source or README, as read by an agent.

## The goal and the shape of the answer

On the Duo's inner screen (about 1.43:1) a 16:9 game shows bars above and below. The aim is a 1920x1344 frame (0.7:1 height to width): the same horizontal view, more above and below, the HUD at the real edges, and movies left at 16:9.

The host side already existed for Breath of the Wild. `DM_SCREEN_ASPECT=1.43` makes the host lay out and present a 1920x1344 picture (`dm/host/loader.c`, `mtl_present_screen`). FFR's 16:9 had **four independent causes**. Each one alone was enough to keep the bars:

| # | Cause | Symptom while it was the last one left | Fix |
|---|---|---|---|
| 1 | The render size comes from the **`r.SetRes` cvar sink**, not from the code first patched | `WindowInitialize ... first 1920x1080`, 132-row bars | stub at the sink: Y = X·H/W |
| 2 | The camera's **`bConstrainAspectRatio`** letterboxes inside the taller frame | 3D in an 868-row band, UI shrunk to 0.8 | stubs in the projection: ignore the flag, Maintain-X FOV |
| 3 | The **host** squashed the 1920x1344 frame into 16:9 | logo 0.8x as tall, 132-row bars | `loader.c`: report the shape without a state page |
| 4 | The **movie widget** is full screen, so the movie stretched 1.244x; the 3D showed dimly behind it | stretched movie, then a dim scene in the strips | stubs: anchor the widget to a 16:9 band, world rendering off while it lives |

## The gate: the window-size globals

Every stub is gated. It first runs the instruction it replaced. It changes anything only when the picture is **taller than 16:9**, tested on Unreal's own window-size globals:

- **The globals:** width `0x77c61a8`, height `0x77c61b0` (u32 in bss; GOT entries `0x7768de0` / `0x7768de8`). VERIFIED.
- **Startup defaults:** 1280x720, written at `main+0x13408` (`mov w8,#0x500`) and `main+0x13414` (`mov w8,#0x2d0`).
- **The command line overrides them:** `strncmp(arg,"-ResX=",6)` → `atoi` → store at `main+0x13568`, and `-ResY=` at `main+0x13594`.
- **Who puts a tall size there:** only the host. Under `DM_SCREEN_ASPECT` (a number from 1.3 to below 1.77), `dm/host/main.c` adds the profile's `screen_aspect_args` (`-ResX=1920 -ResY=%u`, with `%u` = 1920/aspect rounded to a multiple of the profile's `screen_aspect_step`, 2 for this game: 1342 at 1.43, 1350 at 1.422, the shape `auto` reads off the Duo's inner screen). VERIFIED, `t143.log`: `game arguments for the screen shape 1.430: -ResX=1920 -ResY=1344`. It adds them when the guest starts, just before `SetHostArgc`, not while the host loads: see [The iOS startup order](#the-ios-startup-order).
- **Why step 2 and not 48:** the host's other screen-shape games (BOTW, ACNH) size layouts in steps and keep 48 rows. This game takes any height from `-ResY=`, so the picture can have the window's own shape. At 48, 1.422 would give 1344 rows, a picture 0.5 % wider than the window.
- **At 16:9** the globals hold 1280x720, then the `r.SetRes` size 1920x1080. VERIFIED, `s169.log`. So every stub takes the original path.

The check is five instructions plus a branch. `tall(ra, rb)` in `patches.py`:

```
adrp xB, 0x77c6000
ldr  wA, [xB, #0x1a8]          ; W
ldr  wB, [xB, #0x1b0]          ; H
add  wA, wA, wA, lsl #3        ; 9*W
cmp  wA, wB, lsl #4            ; 9*W vs 16*H
b.hs not_tall                  ; not taller than 16:9 -> original path
```

- **Why these globals and not a host state page** (BOTW's method): FFR has no frame-step state page (no `MATCH_FRAME_STEP`), so a stub's `ctx.state` is 0. The window-size globals are the engine's own record of the size. They are set before any rendering, and the sink stub keeps them tall (see 1).
- **Pitfall** (VERIFIED, run r143): the check leaves `9*W` in `wA`. The first sink stub divided by it as if it were `W` and computed Y = 149. The gate then turned itself off: `WindowInitialize ... first 1920x149`, then a centred 1080 picture. Fixed before the runs below: the sink multiplies by 9 as well.

## 1. Size: the `r.SetRes` sink (`main+0x33a751c`)

**Finding (VERIFIED by probe, round 4):**
- The window-size writer `main+0x5250f0` received `x1=0x780 x2=0x438` (1920x1080) at frame 5, called from `main+0x33a75ec`.
- Round 3's candidates, the game-side resolution switch `main+0x417735c` and `SetScreenResolution` `main+0x2bf5938`, were **never hit**. Patching their `movk #0x438` constants (round 3) changed nothing.

The size comes from the `FSystemResolution` cvar sink for `r.SetRes` at `main+0x33a74b0`:
- It parses the string (`main+0x33a6940`) into X `[x29+0x1c]`, Y `[x29+0x18]` and a window mode.
- It stores `GSystemResolution` (`0x8c29440`: X, +4 Y, +8 mode).
- It calls the window listeners through `vtable+0x68` at `main+0x33a75e8` → `main+0x5250f0`, which writes the window-size globals.
- Where the "1920x1080" string itself is set: not traced. GUESS: the Switch device-profile ini.

**Stub at `main+0x33a751c`** (original `e80f40b9` = `ldr w8,[sp,#0xc]`):

```
ldr  w8, [sp,#0xc]             ; original
<tall w10,w11 -> back>
cbz  w10, back                 ; W = 0: leave it
ldr  w12, [x29,#0x1c]          ; X
mul  w12, w12, w11             ; X*H
add  w12, w12, w12, lsl #3     ; 9*X*H
udiv w12, w12, w10             ; / 9*W  ->  X*H/W
str  w12, [x29,#0x18]          ; Y
back: b 0x33a7520
```

- **Why this design:** the parsed Y becomes 1344 for X = 1920. The listeners then write 1920x1344 back into the same globals, so the gate stays on for the rest of the run. Everything downstream (RHI viewport, render targets, `WindowInitialize`) follows naturally.
- After the fix (VERIFIED): the probe shows `x1=0x780 x2=0x540`, and the log shows `WindowInitialize ... first 1920x1344` (`d143.log`).

## 2. Camera: `bConstrainAspectRatio` in the projection

With the size fixed, the 3D still sat in an 868-row band (rows 238-1106) and the UI shrank to 0.8 (`d143_*.png`). The player camera's `FMinimalViewInfo` asks for a constrained 16:9 aspect. Unreal letterboxes that *inside* the taller viewport.

**Finding the offset without symbols** (`tools/find_prop.py`, VERIFIED):
1. Find the reflection name string `bConstrainAspectRatio`.
2. Find the 8-byte pointers to it: the `FPropertyParamsBase` entry `0x6aaa378`, with outer size `0x8a0` and the bit setter `0x1f5c988`.
3. Disassemble the setter: it reads/writes **`+0x68` bit 0**.
4. Same method for the others: `AspectRatio +0x5c`, `bOverrideAspectRatioAxisConstraint +0x64`, `AspectRatioAxisConstraint +0x60`.
5. `tools/scan_bit.py main 0x68 0` lists every `ldrb wN,[xM,#0x68]` followed by `tbz/tbnz wN,#0`.
6. The one in the projection path is `FMinimalViewInfo::CalculateProjectionMatrixGivenViewRectangle` at `main+0x293213c`. Its call chain: `main+0x293292c` ← `ULocalPlayer::GetProjectionData` `main+0x2d893a4`, with `CalculateViewExtents` at `main+0x32aa078`.

**Stub at `main+0x293218c`** (original `e8020037` = `tbnz w8,#0,0x29321e8`, the constrained path):

```
tbz  w8, #0, go                ; not constrained: continue as written
<tall w11,w12 -> con>          ; constrained and tall: fall through to go (ignore the flag)
go:  b 0x2932190
con: b 0x29321e8               ; constrained and 16:9: the original target
```

**Stub at `main+0x29321b4`** (original `aa028b1a` = `csel w10,w21,w11,eq`, the axis constraint):

```
csel w10, w21, w11, eq         ; original
<tall w11,w12 -> back>
mov  w10, #1                   ; EAspectRatioAxisConstraint::AspectRatio_MaintainXFOV
back: b 0x29321b8
```

- **Why Maintain-X:** the game passes 0 (Maintain-Y). With Y kept, a taller frame would be a horizontal crop. With X kept, the 16:9 sides stay put and the extra height shows more of the scene (Vert+), as BOTW's projection does.
- `x11`/`x12` are dead after both sites (VERIFIED by disassembly).
- **Result** (VERIFIED, probe `q143.log`): the view rect is (0,0)-(1920,1344) and the viewport `GetSizeXY` is 0x780 x 0x540. The 3D is undistorted (the round moon, the logo 540 vs 545 px tall).

## 3. Host: present the 1920x1344 texture whole (`dm/host/loader.c`)

With 1 and 2 in place, the game's frame was 1920x1344. The present pass still fitted it into the default 16:9 layer: the logo was 0.8x as tall and the bars came back (`e143_1400.png`).

- **Cause:** `dm_fps_state_apply` returned early when the build has no frame-step state page, before it called `mtl_present_screen()`.
- **Fix:** in that early return, under `DM_SCREEN_ASPECT` (1.3 ≤ a < 1.77) and a profile with `screen_aspect on`, call `mtl_present_screen(1920, <the same height main.c passes>)` (1920/a in steps of `screen_aspect_step`).
- `present_shape` applies the shape only to a texture of that shape (within 1%), so a 16:9 texture is unaffected.
- **Reach:** BOTW and OoT install a state page (`MATCH_FRAME_STEP`), so the branch does not run for them (VERIFIED in code). A BOTW Mac regression run shows CHANGED by timing only (see [VERIFICATION.md](VERIFICATION.md)).

## 4. Movies: a 16:9 band with black strips

FFR plays its CRI Mana movies in a **UMG widget**:
- `CreateMovieScreen` (UFunction exec `main+0x3fa6354` → native `main+0x4383f38`) creates the widget.
- It keeps it at `this+0x30` (`m_pMovieScreen`) and calls `UUserWidget::AddToViewport(widget, 0)` (`main+0x25671e0`).
- The default viewport anchors are (0,0)-(1,1). UMG lays out in the 1344-tall viewport, so the movie stretched 1.244x vertically. VERIFIED: correlation 0.949 with the 16:9 frame resized, against 0.625 centred.
- The projection fix does not touch it: a widget is not a 3D plane.

**Stub at `main+0x4384004`** (original `601a40f9` = `ldr x0,[x19,#0x30]`, right after `bl AddToViewport`), when tall and the widget is non-null:
1. **Band:** `UUserWidget::SetAnchorsInViewport` (native `main+0x257152c`; its exec `main+0x25714a4` shows FAnchors passed as four doubles in d0..d3) with (0, 0.0982)-(1, 0.9018).
   - The band height is (9/16)/0.7 = 0.8036 of the frame, centred. Anchors are fractions, so the stub needs no pixel size.
   - The doubles are built with `movz/movk x9` and `fmov dN,x9`.
2. **Black strips:** world rendering off. The stub repeats the inlined native of `UGameplayStatics::SetEnableWorldRendering(false)` (exec `main+0x2be56c4`, native `main+0x2be5778`):
   - `GEngine` (`0x8c29430`) → `GetWorldFromContextObject(widget, 1)` (`main+0x33b7ff8`) → `UWorld::GetGameViewport` (`main+0x3318d90`);
   - then set bit 1 of `+0x6c` (`bDisableWorldRendering`).
   - Each call is followed by a `cbz` to skip on null.

Without step 2, the strips showed the dim scene behind (round 5, mean 6-10). With it they are pure black (max 0). VERIFIED, `t143_2300`.

**Stub at `main+0x4384044`** in `RemoveMovieScreen` (original `7f1a00f9` = `str xzr,[x19,#0x30]`; exec `main+0x3fa63d4` → native `main+0x4384018`): when tall, it clears bit 1 again (world rendering back on).

### BeginPlay safety net (`main+0x331a678`)

`RemoveMovieScreen` skips its body when `m_pMovieScreen` is null or pending kill (`main+0x438402c` `cbz`, `+0x4384034` `tbnz #30`). The native end-of-movie path (`main+0x42764d0..`) reaches it only past five validity checks. A movie dropped some other way, for example by level travel, could leave `bDisableWorldRendering` set on the persistent `UGameViewportClient`: black 3D until the next movie ends.

- **The net:** `UWorld::BeginPlay` (`main+0x331a660`, called from `LoadMap` `main+0x33be104` and from `main+0x3321fb4`) is hooked at `mov x19,x0` (`f30300aa`). x0 is the world, x30 is saved, and the next instruction is a call, so x0-x17 are free.
- When tall: `GetGameViewport(world)`, then clear `+0x6c` bit 1. Then `mov x0,x19` and continue at `main+0x331a67c`.
- **Was it needed?** Not on any path reached so far. A held-Minus skip and a load during a movie both re-enabled the 3D through the native path, with and without the net (runs mv9 / mv9n and mv10c / mv10n, identical frames). VERIFIED. It stays as insurance (GUESS that it matters for some later movie).
- The game's own loading screen also writes this bit (`main+0x3cce180`). It hides with the bit clear, so the two do not fight (from the hook-site search notes).

## The launcher capability

```python
CAPABILITIES = {'84e182f72ee1da4f477804bd05b54c15': ('SCREEN_ASPECT',)}
```

This is metadata only: the patched code is byte-identical with and without it (VERIFIED, `cmp`). It makes `main.fixups.tsv` carry `# SCREEN_ASPECT 1`. The launcher's *Picture shape* row (`dm/games/settings.tsv`, condition `fixups:SCREEN_ASPECT`) shows only then. Games with a frame step declare it through `ctx.capabilities`; FFR has none.

## The iOS startup order

Found on the phone (VERIFIED by its log: 1280x720, then 1920x1080, with *Picture shape* set). On iOS the host starts loading the game in the app's `main()`, in the background (`dm_host_preload_start`), before the launcher's **Play** puts its choices, *Picture shape* included, into the environment; `auto` is resolved to the window's ratio then too (`front_ios.m`). The first version built the `-ResX/-ResY` arguments during that load, so `DM_SCREEN_ASPECT` was not set yet and nothing was added. The arguments are now added in `guest_main`, right before `SetHostArgc` / `SetHostArgv` and `nninitStartup`, which run after Play. On the Mac the environment is complete from the start, so no Mac run could show the bug. After the fix the phone shows the taller picture with no bars (owner's playtest, in progress).

## UI: why no DPI work was needed

- **Expected risk:** UE's default DPI rule scales by the shortest side. 1080 → 1344 would have grown the UI 1.244x and overflowed the sides.
- **What happened** (VERIFIED): dialogs are the same pixel size as at 16:9 (947 px tall), and the logo is 540 vs 545 px. Edge-anchored widgets sit at the real edges:
  - the copyright at the bottom-left;
  - "L R Switch Page" and "B Back" at the bottom-right;
  - the minimap at the top-right;
  - HP/MP at the bottom-right;
  - the turn bar at the top.
- GUESS on why: the game's DPI curve or `ApplicationScale` follows the width, or is flat at 1080-1344.
- So no `ApplicationScale` or DPI-curve stub was needed on any screen seen.

## Comparison with the PC mod (TLin-Y/SteamAnyAspectRatioMods, `FFRS_ARFix.cpp`)

The PC mod targets wider and taller PC monitors. All PC-side statements below are VENDOR.

| Concern | PC mod (VENDOR) | This Switch port |
|---|---|---|
| Size | `r.SetRes WxH` from its ini | the same cvar's **sink** is patched (no console on Switch); the size is derived from the window globals the host sets |
| Finding fields | runtime reflection lookup of `FOV`, `AspectRatio`, `bConstrainAspectRatio`, `OffCenterProjectionOffset`, then an x64 pattern scan for the projection's `test byte [..],bit` | the same reflection names read **statically** from `main` (`find_prop.py`), then an arm64 `ldrb; tbz/tbnz` scan (`scan_bit.py`) |
| Projection | hook: clear the constrain bit and the axis override, force Maintain-X FOV, FOV × max(1, screen/16:9) for wider screens | two branch stubs: skip the constrain test, force Maintain-X. A taller screen keeps FOV ×1 (Vert+), so no FOV scaling |
| UI | `ApplicationScale` + `[HUD] Layout=Edges/Centered` | nothing needed (anchors already follow the 1344 viewport at the same scale) |
| Movies | tracks `HandleManaComponentStatusChanged` / `PlayerDestroyed`; while a Mana player is active it leaves the UI-layer projection alone and resets the UI scale | the Switch movie is a viewport **widget**, so the stub re-anchors the widget to a 16:9 band and turns world rendering off/on around it |
| Scope | 16:9 is the PC game's default; the mod is opt-in | gated on the host's `DM_SCREEN_ASPECT`; 16:9 runs the original code |

## Comparison with Breath of the Wild's screen shape

| | BOTW (`01007EF00011E000`) | FFR |
|---|---|---|
| Engine | Nintendo's sead / ui2d (`Pane`), fixed 1280x720 layout | Unreal 5.6, UMG/Slate with anchors |
| How the game learns the shape | a host **state page** (`+0x48..+0x9c`: 1920x1344 output, 1280x896 layout space), read by the stubs | the **window-size globals**, filled from `-ResX/-ResY` game arguments the host adds; no state page |
| 3D | `sead::PerspectiveProjection` fovy widened by k = (16/9)/ratio, plus the camera getters and `doUpdateMatrix` (shadows and culling) | Unreal's own Maintain-X FOV, picked in the projection; nothing else to widen |
| HUD | `duo_calc` in `Pane::Calculate`: edge rules + 95 hand-listed widgets, stretch rules, capture and copy fixes | free: UMG anchors (0 stubs) |
| Movies | n/a in its stubs | widget band + world rendering off/on |
| Size of the patch | large (C stub `duo_anchor.c` + many sites) | 6 small branch stubs in `patches.py` + 1 host change |

The big difference is the UI. A fixed-layout 2D UI needs per-widget rules. A UMG UI anchored to the viewport mostly comes for free once the viewport itself is the right size.

## Porting to another Unreal Engine game

The method should carry to other UE 4.2x / 5.x Switch titles (GUESS; it was done once). Use the tools in [tools/](tools/README.md).

1. **Find where the size enters.**
   - Run the game with `DM_SCREEN_ASPECT=1.43`. If the log still says `WindowInitialize ... 1920x1080`, the size comes from somewhere you have not patched.
   - Do not trust `movk #0x438` constants: there are many (`scan1080.py`), and FFR's obvious one never ran.
   - Instead, find the stores to the window-size globals (`scan_glob.py`; find the globals from the `-ResX=` / `-ResY=` string users at startup).
   - Probe the writer (`DM_PROBE=main:<writer>`) to get the size arguments and the caller (`x30`).
   - In UE that caller is usually the `r.SetRes` sink (`FSystemResolution`), which then calls the listeners.
2. **Gate on something only your host sets.**
   - A host state page if the game has a frame step.
   - Otherwise the window globals via `screen_aspect_args`. Test `16*H > 9*W`.
   - Mind which register the test leaves holding what.
3. **Patch the sink** so Y follows the window globals' ratio. Then check `WindowInitialize` and the screenshot size.
4. **Find `bConstrainAspectRatio` by reflection** (`find_prop.py main bConstrainAspectRatio AspectRatio bOverrideAspectRatioAxisConstraint AspectRatioAxisConstraint`).
   - From the bit setter, get the field offset and the bit.
   - `scan_bit.py main <off> <bit>` finds the `ldrb/tbz` tests.
   - Keep the one inside the projection-matrix function; its caller chain goes to `ULocalPlayer::GetProjectionData`.
   - Skip that test when tall, and force `MaintainXFOV` (value 1) at the axis `csel`.
5. **Check the host present.** If the frame is the right size but squashed, the present still uses 16:9. FFR needed the `loader.c` change because it has no state page; a game with one already reports its shape.
6. **Movies and full-screen widgets.**
   - Find the code that adds the movie widget (`AddToViewport` callers near the movie component's UFunctions; the reflection names `CreateMovieScreen`, `HandleManaComponent*` and the like are plain ASCII).
   - Re-anchor that widget to the 16:9 band with `SetAnchorsInViewport`.
   - Blank the 3D with `bDisableWorldRendering` (`UGameViewportClient+0x6c` bit 1 in UE 5.6; GUESS that the offset differs by version) and restore it on removal, plus a `UWorld::BeginPlay` net.
7. **Judge with numbers and with eyes.**
   - `bars.py` for dark rows, `stretch.py` to tell stretched from centred, a contact sheet (`sheet.py`) against the same frames at 16:9.
   - Every claim needs a frame.

Where a game draws its UI at a fixed resolution and scales it (rather than UMG anchors), expect BOTW-style per-widget work instead of step 6 alone.
