# Settings

The screen before the game starts shows the settings the game supports. A setting that only matters while another is on appears under it and disappears when that one is turned off. Tap **Play** to start; the app remembers your choices for the next start. All settings are on one scrollable screen, under **Game**, **Controls** and **Performance**. Tap a menu or move a slider there; no settings page needs opening. **Upscaling** is in **Game**, beside **Console mode**. A Mac app shows the same settings in a [window of its own](#the-mac-settings-window).

- [Tested defaults](#tested-defaults)
- [Game](#game): [Frame rate](#frame-rate), [Frame generation](#frame-generation), [Render scale](#render-scale), [Console mode](#console-mode), [TV resolution](#tv-resolution), [Upscaling](#upscaling), [Game's upscaler](#games-upscaler), [HDR](#hdr), [Screen filter](#screen-filter), [Texture filtering](#texture-filtering), [Game language](#game-language), [Mute sound](#mute-sound), [Custom viewport](#custom-viewport), [Rotation](#rotation), [Frame-rate counter](#frame-rate-counter)
- [Controls](#controls): [Touch feedback](#touch-feedback), [Menu button](#menu-button), [Game rumble](#game-rumble), [Rumble strength](#rumble-strength), [Rumble cutoff](#rumble-cutoff), [Press a button to join](#press-a-button-to-join), [Buttons by letter](#buttons-by-letter), [Keyboard mode](#keyboard-mode), [Controllers in the background](#controllers-in-the-background)
- [Performance](#performance): [Frame buffering](#frame-buffering), [Metal 4 pipelines](#metal-4-pipelines), [Pipeline prebuild](#pipeline-prebuild), [Encode thread](#encode-thread), [Hold frames when late](#hold-frames-when-late), [Performance HUD](#performance-hud), [Reset to tested defaults](#reset-to-tested-defaults)
- [The Mac settings window](#the-mac-settings-window): [Display mode](#display-mode), [Pause when the game window loses focus](#pause-when-the-game-window-loses-focus), [Keep the game window on top](#keep-the-game-window-on-top)
- [In-game menu](#in-game-menu)
- [TV](#tv)
- [Settings in a file](#settings-in-a-file)

## Tested defaults

Each game comes with the settings it was tested with: its profile in this repository says, for example, that Breath of the Wild runs with Frame buffering on, because that held a steady 60 fps on an iPhone 17 Pro Max. Those are the defaults the settings screen shows the first time.

When you change a setting and tap **Play**, the app keeps your choice, also when a later build of the app ships other defaults. A setting you leave at its default is not stored: it follows the defaults of the build you have, so a newer build's tested settings reach you without doing anything. **Reset to tested defaults** at the bottom sets every setting back to its default, and **Play** then forgets your choices, so the game's defaults apply again. For testing, a line in `Documents/env.txt` overrides any setting ([Settings in a file](#settings-in-a-file)).

A Mac app carries the same list (`Contents/Resources/dm/launcher.json`), without the iPhone's own Frame-rate counter and Touch feedback, for a front end that starts the app with the chosen values ([Front ends](frontends.md)).

## Game

### Frame rate

Games whose speed the app controls (Breath of the Wild, Tears of the Kingdom and a few others) offer **30 fps** or **60 fps**. 60 is smoother; 30 is what the Switch ran and uses less power, so the phone stays cooler and the battery lasts longer. The game runs at real speed either way.

On a Mac, a game checked at that speed (Fire Emblem Fortune's Weave, Mario & Luigi: Brothership, TowerFall) also offers **120 fps**. It needs a screen that shows 120 Hz, and uses more GPU and power. When frames do not fit, during movies, or on a slower screen, the game drops to 60 for a while, so it keeps its real speed. If you see the frame rate move between 60 and 120 and would rather it stayed still, choose 60. TowerFall keeps aiming at 120 through late frames instead (its **Hold frames when late** is off), because its game time follows the clock.

Ocarina of Time also offers **40 fps**, on the iPhone and the Mac. Each frame stays on screen for 25 ms, three refreshes of a 120 Hz screen, so motion is smoother than 30 and costs less than 60. It needs a screen that runs at 120 Hz (ProMotion): on a 60 Hz screen, in Low Power Mode, while the phone is hot, and during movies, the game runs at 30 instead (or 60 for 60-picture movies), at real speed.

### Frame generation

Offered with **30 fps**, for games drawn with NVN. The game draws 30 frames a second and the screen shows 60: between each two of the game's frames, the host synthesizes the halfway picture and shows it on the first 60 Hz tick, followed by the game's own picture on the next tick. Motion looks like 60 fps for roughly the CPU/GPU work and heat of 30.

- **Cost:** a few milliseconds of GPU time per generated frame, and half a frame (about 16.7 ms) more display delay than real 60 fps. Fast motion or parallax can smear or show edge artifacts.
- **When frames drop**, generation pauses and shows the game's own frames until three consecutive presents arrive on time, avoiding flicker between generated and held pictures.
- **When to use it:** when 60 fps drops frames or makes the device hot, and 30 looks too choppy.

### Dynamic resolution

Off, the default, keeps the 3D picture at full size. On lets the game lower its resolution when frames run heavy and raise it again when they fit, as on the Switch: steadier frame rate, at times a softer picture. Only games whose resolution control the app can hold offer it (NieR:Automata, Ocarina of Time).

### Render scale

The size of the 3D picture, from 50 to 100 %. Below 100 % the size is fixed there and the game's own dynamic resolution is off; 100 % keeps the game's own. Lower can be lighter on the GPU but is blurrier; the HUD and text keep their sharpness. Only games the app can scale offer it.

Hades II goes up to 300 %: it renders its whole picture, the HUD and text included, at 1280x720 docked and handheld, and above 100 % it renders larger instead of being scaled up: 150 % is 1920x1080, 200 % 2560x1440, 300 % 3840x2160. Sharper on a large screen or window, at more GPU time (about 2.5 times the GPU time at 200 % on an Apple M6); on a small screen the difference is slight. [Its note](../dm/games/0100A00019DE0000/README.md#rendering) has the measurements.

### Console mode

**Docked** renders at the Switch's TV resolution, **Handheld** at its lower handheld resolution, which is lighter on the phone and can give a higher frame rate.

### TV resolution

Switch 2 games that query the display's resolution, while **Docked**. The output resolution the game is told its TV takes, as on a Switch 2 under System Settings › TV Output › Resolution: **Automatic**, the default, picks the largest of 720p, 1080p, 1440p and 4K that the screen holds; the others fix it there, all 16:9. Games that size their rendering from this query render fewer pixels at a lower tier (for example, Fire Emblem Fortune's Weave renders 960×540 into 1920×1080 at 1080p instead of 1280×720 into 2560×1440 at 1440p). Handheld mode keeps the Switch 2's own 1080p screen.

### Upscaling

A game that renders below the screen's resolution is scaled up to the screen. **Standard**, the default, scales smoothly; **MetalFX** uses Apple's MetalFX upscaler, which sharpens edges and text as it scales.

```mermaid
flowchart LR
    G["Game's picture<br/>handheld 1280x720<br/>docked 1920x1080"] --> S{Upscaling}
    S -->|Standard| B["Smooth scaling"]
    S -->|MetalFX| M["MetalFX: sharper edges and text"]
    B --> D["Screen<br/>2868x1320 on an iPhone 17 Pro Max"]
    M --> D
```

Breath of the Wild renders 1280x720 in handheld mode. Docked it renders its world at 900p and scales that to 1080p itself, before the app sees the picture. MetalFX works in either mode: handheld saves the most GPU time and heat, docked looks sharper than smooth scaling. Rendering at the screen's resolution stays the sharpest picture, where the GPU can afford it.

- **When to change it:** turn it on if the picture looks soft and the device has GPU time to spare: on a Mac, or on an iPhone in handheld mode at 30 fps. For long sessions at 60 fps on an iPhone leave it at Standard.
- **Cost:** more GPU time each frame, which can increase heat on an iPhone. [Breath of the Wild's measurements](../dm/games/01007EF00011E000/README.md#upscaling-current) cover Mac and iPhone; the matching iPhone Standard run and MetalFX's share of the thermal cost remain unmeasured. Nothing changes while the game's picture is as large as the screen. Unsupported devices and sizes use Standard scaling.
- **On the Mac:** choose **MetalFX** under **Upscaling** in the [settings window](#the-mac-settings-window)'s Advanced settings, or set `DM_PRESENT_UPSCALE=metalfx` in its `env.txt` (off by default). It helps in a large window or on a 4K screen.

### Game's upscaler

Shown only for games that upscale their own picture with a network of their own before the app sees it: agl's NDSR network, in Donkey Kong Bananza and Splatoon Raiders. **Game's own**, the default, keeps the game's upscaler. **MetalFX** replaces it with Apple's MetalFX spatial scaler: the same input and output sizes, at a fraction of the GPU time, but Apple's scaler's picture rather than the game's.

```mermaid
flowchart LR
    R["Game's render<br/>e.g. 960x540"] --> U{Game's upscaler}
    U -->|Game's own| N["The game's network<br/>3.5-5 ms on an M1"]
    U -->|MetalFX| M["MetalFX spatial scaler<br/>about 1 ms on an M1"]
    N --> O["Game's output, e.g. 1920x1080<br/>then the game draws its HUD"]
    M --> O
```

- **When to change it:** when the game falls short of its frame rate in busy scenes because of GPU time: Donkey Kong Bananza's upscaler is the largest single piece of a heavy frame on an M1 (3.5-5 ms of about 24 in handheld mode). Compare the look side by side before keeping it.
- **Cost:** none in GPU time (it saves 2.5-4 ms a frame in that case); the picture is Apple's scaler's rather than the game's. Frames where the game renders at its output size are not upscaled and keep the game's shader either way. Devices without MetalFX keep the game's upscaler.
- **Not the same as [Upscaling](#upscaling):** that one scales the finished picture, HUD included, to the screen; this one replaces the game's own step inside the frame. Both can be on.

### HDR

For a screen that shows HDR (Apple calls it EDR: a MacBook Pro's or an iPad Pro's XDR screen, an iPhone's, an HDR monitor). **Off**, the default, is the usual picture.

- **BT.2446:** every game is told the screen is SDR, renders its usual picture, and the app brightens it (the BT.2446 Method A inverse tone map). The whole picture gets brighter, not only the highlights: white goes as bright as the screen allows, and mid tones rise with it. On a MacBook Pro's XDR screen at a low brightness setting (room for about 15 times the usual white), a mid grey goes from 0.18 to about 0.8 to 0.9 of the usual white, and white menus and text are as bright as the brightest highlight. No grey gets darker than with Off.
- **Game's HDR:** a Switch 2 game that renders HDR (Ocarina of Time) is told the screen has HDR and shows its own HDR picture: highlights brighter than white, while its menus and text stay at the screen's usual white. A game that cannot render HDR (it never asks whether the display has it) runs as BT.2446. For such a game the settings screen (iPhone and Mac) does not list Game's HDR, and a Game's HDR choice saved earlier goes back to Off. `DM_HDR=2` in `env.txt` still fixes the row, as any `env.txt` value does, and runs as BT.2446; the row then shows no value.
- **Brightness** follows the screen's brightness setting. With BT.2446, white goes to the top of the room the screen has above its usual white at that setting and mid tones rise with it, so less room gives less, and with no room left the picture is the same as with Off. With Game's HDR, a game that renders HDR keeps its menus and text at the screen's usual white, and its highlights go as far above it as the screen has room for. At a low brightness setting there is more room above white than at full brightness.
- **On a screen without HDR** nothing changes: the picture is the same as with Off. Moving the window to such a screen goes back to SDR within about a second, and back to the chosen mode on an HDR screen.
- **While you play (Mac):** Window › HDR switches between Off, BT.2446 and Game's HDR at once, and **Next HDR Mode** (⌃⌘H) steps through them. The current mode is ticked. Game's HDR is greyed out for a game that cannot render HDR, and both HDR modes and Next HDR Mode while the window is on a screen without HDR (your choice stays and comes back on an HDR screen). The choice is kept for the next start, as the settings window keeps it.
- **Cost:** bright pictures use more of the screen's power, which matters on a battery; the GPU time is a fraction of a millisecond.

### Screen filter

Post-processing filter applied in the present pass for every game (NVN, Vulkan and OpenGL, SDR and HDR). **Off**, the default, leaves the picture unchanged.

- **Sharp Pixel:** crisp pixel-art scaling with 1-screen-pixel anti-aliased transitions (bit-exact nearest at integer scales, shimmer-free at fractional scales; bypasses MetalFX spatial smoothing while active).
- **CAS Sharpen:** 5-tap Contrast Adaptive Sharpening that sharpens soft 3D edges without halos or ringing.
- **CRT Scanlines:** curved CRT glass distortion with rounded corner bezel, luminance-dependent scanlines, phosphor halation glow, subtle edge RGB convergence and Trinitron aperture-grille mask.
- **CRT Flat (PVM):** flat broadcast monitor scanlines, crisp Trinitron aperture grille and studio phosphor glow without screen curvature.
- **LCD Grid:** handheld dot-matrix pixel grid with R/G/B subpixel columns aligned to the game's logical pixels.
- **Game Boy DMG:** 4-shade olive-green dot-matrix palette with ordered 2x2 dithering and classic reflective LCD dot borders.
- **GBA SP:** authentic warm handheld LCD color response with a fine pixel grid.
- **VHS Retro:** analog tape look with horizontally smeared Y/C chroma bleed, warm lifted blacks, 240-line scanlines and subtle tape grain.
- **Vibrance:** OLED-style selective saturation and contrast boost while leaving neutral whites and greys untouched.
- **Warm Cinema:** 35mm split-tone film grade with golden highlights, cool teal shadows and soft vignette.
- **Noir (B&W):** high-contrast Rec.709 cinema monochrome with vignette.
- **While you play:** switch presets live without restarting from **Window › Screen Filter** (or cycle with **⌥⌘F**) on the Mac, or from **Screen filter** in the iPhone and iPad in-game menu. Your choice is saved for the next start; `DM_PRESENT_FILTER` in `env.txt` or the launch environment takes precedence.

### Texture filtering

Mac (NVN games). Sets a minimum anisotropic filtering level (**2x** to **16x**) on mipmapped linear surface samplers while leaving lookup, pixel-art, shadow-comparison, reduction and single-LOD samplers unchanged. Textures without mip levels (colour grading tables, atlases, render targets) are still read with the game's own sampler. **Game default**, the default, keeps the game's own sampler settings.

### Game language

The game's own languages. The app was packed with one of them; pick another here without repacking. A game packed from a dump or a NUP may come without its list: every language is offered then, with a note, and a game that lacks the one you pick may show another.

### Mute sound

Off by default. Silences the game's audio while keeping the game running at normal pace. Toggle it while playing from **Window › Mute Sound** (⌘⇧M) on the Mac or **Mute sound** in the iPhone and iPad in-game menu (which also lets other apps' music or podcasts keep playing). Your choice is remembered for the next start; `DM_AUDIO_MUTE` in `env.txt` or the launch environment still takes precedence.

### Custom viewport

iPhone and iPad, off by default. Turn **Custom viewport** on to size the landscape picture from 60 % to 100 % of Fit in 5 percentage point steps (**Picture size**) and move it through the available space in 25 percentage point steps (**Horizontal position** and **Vertical position**). Zero centers the picture; negative values move it left or up, and positive values move it right or down. If the picture already spans an axis, it stays fixed on that axis. Custom viewport preserves the picture's aspect ratio (no cropping or stretching) and keeps the virtual controls at the screen edges so you can move the picture clear of them. In handheld mode, a touch outside the custom picture still works on virtual controls but cannot start a game touch.

Turn it on under **Advanced settings** on the start screen or in the in-game gear menu. The three adjustment rows appear while **Custom viewport** is on; in the gear menu, each pick applies at once and is saved for the next launch. Portrait, tabletop and external TV displays keep their fitted layouts. [Render scale](#render-scale) independently controls the game's 3D render resolution where the profile supports it.

### Rotation

iPhone and iPad. **Automatic**, the default, turns with the device as before: landscape either way on an iPhone, any way on an iPad. **Landscape** stays in landscape, either way up. **Portrait** stays upright, with the picture above the touch controls (or centred when a controller is connected). The screen turns as soon as you pick it, on the settings screen or in the in-game menu.

### Frame-rate counter

Shows the frames per second at the top left.

## Controls

**Microphone.** Apps that support microphone input have this switch off by default. Turn it on and press Play to grant microphone access. The first enabled launch can ask even if the settings screen is hidden. On Mac, choose an input device while the switch is on; on iPhone and iPad, capture follows the active system input route (built-in mic, wired headset, or USB-C mic). Microphone gain is under Advanced settings.

### LAN play

**Off by default.** Enable **LAN play** on each device and allow local network access when prompted. Open the game's own LAN menu to create or join a room. Discovery uses Wi-Fi. For Ethernet, enter peer addresses on each device.

If another nxnative player is missing, enter their local IPv4 address under **Players on this network** (under Advanced settings on Mac). Separate multiple addresses with commas. Players on the same Wi-Fi find each other without addresses: each game serves a small HTTP page that says which game and protocol it runs, advertises it as `_http._tcp`, and adds another player only after that page answers. Players of two different games find each other too when the games can play together over local wireless (their control data list the same local communication ID). Discovery uses Wi-Fi only. Each manual address must belong to a subnet directly connected to the device. Apple's local network privacy rules ([TN3179](https://developer.apple.com/documentation/technotes/tn3179-understanding-local-network-privacy)) allow only Bonjour types listed in the host app's `NSBonjourServices`; nxnative's apps and stock LiveContainer both list `_http._tcp`.

Every install gives **User 1** the same local account ID, so in games that tell LAN players apart by account ID (such as EA SPORTS FC 26), two devices on User 1 can end up controlling the same player. Add and choose a different [User](#user) on each device (for example, User 1 on one device and User 2 on the next, or `DM_USER=2` in `env.txt`).

### Touch feedback

A light tap from the phone when you press an on-screen button.

### Menu button

iPhone and iPad. Controls the gear that opens the [in-game menu](#in-game-menu). **Dimmed** (default) dims the gear to 25% opacity after three idle seconds; touching the gear restores full opacity, which stays while its menu is open or while you drag it. **Auto-hide** fades the gear completely out after three idle seconds (ideal when playing with a controller): touch the screen anywhere to bring it back without opening the menu, then tap it. **Off** hides the gear completely and gives its touch area back to the game or controls. The setting is only on the start screen so you cannot lock yourself out during play; to change it, fully close the app and use **Menu button** in **Controls** on the start screen. **Reset to tested defaults** also returns a moved gear to the top centre when you tap **Play**.

### Game rumble

The game's vibration, on the phone or on a connected controller.

### Rumble strength

How strong the game's vibration is, from 0 to 1600 %, in steps of 50 %. A game written for the Switch 2's controllers can send very quiet vibration: Ocarina of Time feels right at about 1200 % on a Switch Pro Controller. At these levels a Switch game's ordinary rumble is at full strength all the time.

### Rumble cutoff

A controller's vibration weaker than this stays off, and the rest is spread over the full range. Off (0 %) by default. A controller with rotating motors can rumble all the time in a game that sends a quiet texture: Mario Kart 8 Deluxe needs about 45 % to rumble only on crashes and drifts. The phone's own vibration is not affected.

### Press a button to join

Off by default: each controller is a player as soon as it connects, in the order the system lists them. On: a controller becomes a player only when you press one of its buttons, as the lowest player free, so the players choose their order and how many play. That press also reaches the game. When a game asks for more players than have joined, a prompt over the game waits for the others to press a button; B closes it.

### Buttons by letter

Off by default: the face buttons work by position, as on a Switch controller, where A is the right-hand button, B the bottom one, X the top one and Y the left one, so on an Xbox controller the right-hand B presses the game's A. On: a controller lettered as an Xbox controller is (A bottom, B right, X left, Y top) presses the game's button of the letter it shows, so the game's prompts match the letters: an Xbox or PlayStation controller (cross as A, circle as B, square as X, triangle as Y), a controller read as raw HID or wired USB Xbox One / Xbox 360 on the Mac, Steam's virtual controller and Valve's Steam Controller. Nintendo's controllers already have the Switch's letters in the Switch's places and do not change. Do not also swap A and B or X and Y in the Mac's Game Controllers settings: the two swaps undo each other.

### Keyboard mode

Mac only. **Shared** (the default): all keyboards and the first controller play as one player. **Separate**: all keyboards share one separate player slot and join on their first mapped key press (with a controller already connected, the controller takes player 1 and the keyboard takes player 2). **Per keyboard**: each physical keyboard joins as its own player on its first mapped key press. Turn on **Press a button to join** alongside either mode to let keyboards and controllers claim player slots in press order. Per keyboard requires macOS **Input Monitoring** access for the app; macOS applies that permission the next time the app starts, and until then the keyboard plays in Separate mode. In an `env.txt`: `DM_KBD_PLAYER=separate` (Separate), `DM_KBD_PLAYER=each` (Per keyboard), or `DM_KBD_PLAYER=own` (the keyboard holds player 1 from start, controllers from player 2 on).

### Controllers in the background

Mac only, off by default: when the game window is no longer in front (you click another app or a window on another screen), the game lets go of the controllers as well as the keyboard and the mouse, so nothing stays pressed. On: controllers keep playing the game while another window is in front, for a guide or a chat beside it, and the game stays in focus so it does not pause while you play (set `DM_FOCUS_KEEP=0` if you still want it to pause out of focus); the keyboard and the mouse still reach the game only while its window is in front. Minimizing the game or an open dialog (a name entry, the user picker) still lets go of the controllers. In an `env.txt`: `DM_PAD_BACKGROUND=1`.

### Left / Right stick dead zone

**Default** uses each controller's built-in dead zone (10 % for Apple GameController pads, 12 % for raw HID / USB Xbox / Steam Controller pads, 7 % for Switch 1 Pro / Joy-Con HID, and the controller's own calibrated dead zone for Switch 2 pads). Choose a percentage up to 50 % to stop a worn or drifting stick from moving at rest while rescaling the remaining travel to full tilt, or **Off** (`0`) to pass sticks without a host dead zone. Applies to physical controllers only (including Joy-Cons); keyboard, touch and scripted input are unchanged.

### Switch 2 controllers

**Off** by default. On, the game takes Joy-Con 2 and Pro Controller 2 over Bluetooth: hold the small Sync button on one during the game, until its player lights sweep, to pair it. On the Mac it pairs with this Mac, and after that a press of any of its buttons connects it ([Switch 2 controllers](playing.md#switch-2-controllers-mac)); macOS asks for Bluetooth access the first time, and again after the app is packed again. On iPhone and iPad it is used without pairing, so hold Sync again after each start of the game ([on iPhone and iPad](playing.md#switch-2-controllers-iphone-and-ipad)); iOS asks for Bluetooth access the first time. In an `env.txt`: `DM_SW2=1`.

## Performance

These settings change how the app hands frames to the screen and how it prepares the GPU's work. The game's tested defaults are a good start; change them when a game stutters, runs hot, or you want less latency.

### Frame buffering

Each finished frame is copied into a buffer of two images that the screen shows from, so the game can start its next frame at once instead of waiting for the screen to give its image back.

```mermaid
sequenceDiagram
    participant Game as Game (CPU)
    participant GPU
    participant Screen
    Note over Game,Screen: Frame buffering off
    Game->>GPU: frame 1
    GPU->>Screen: frame 1, shown at the next refresh
    Note over GPU: idle until the screen gives the image back
    Screen-->>Game: image free again
    Game->>GPU: frame 2
    Note over Game,Screen: Frame buffering on
    Game->>GPU: frame 1, then a copy into the buffer
    Note over Game: image free once copied
    Game->>GPU: frame 2
    GPU->>Screen: frame 1 from the buffer, at the next refresh
    Note over GPU: keeps working: frame 2 while frame 1 is on screen
```

Without it the GPU idles between frames, and iOS reads that idle time as room to spare: it lowers the GPU's clock, and the frames take longer still. On an iPhone 17 Pro Max, Breath of the Wild fell to 30 fps without frame buffering and held 60 with it.

- **When to change it:** turn it off if you notice the controls lag behind and the game holds its frame rate without it.
- **Cost:** up to one frame more latency between your input and the screen (about 28 ms more on an iPhone 17 Pro Max), and two more frame-sized images in memory.

### Metal 4 pipelines

Before the GPU can draw something, the app has to build a *pipeline* for it: the game's shaders compiled for the iPhone's GPU, with the drawing settings. Building one takes tens of milliseconds, so a scene full of new ones stutters. With Metal 4 pipelines the app keeps what it built in a pipeline archive on the phone, and builds most pipelines in a few microseconds from a shared base.

```mermaid
flowchart TD
    start([Game starts]) --> prepare["Prepare, before the first frame:<br/>build what the archive<br/>and the prewarm lists name"]
    prepare --> pre{"Prebuild done for<br/>this game version?"}
    pre -->|no: first start,<br/>game or app update| prebuild["Pipeline prebuild:<br/>a stand-in for every shader pair<br/>(Preparing pipelines, a few minutes, once)"]
    prebuild --> archive
    pre -->|yes| draw
    draw{"A draw needs<br/>a pipeline"}
    draw -->|built already| ok[Draw]
    draw -->|never seen| stand{"Stand-in for its<br/>shader pair?"}
    stand -->|yes| hybrid["Draw with the stand-in<br/>(hybrid pipeline)"]
    hybrid --> bg[Build the real pipeline<br/>in the background]
    stand -->|no| wait["Build it now:<br/>the game waits, a stutter"]
    bg --> archive[(Pipeline archive<br/>and prewarm list)]
    wait --> archive
    archive -.->|next start| prepare
```

At start, before the game's first frame, the app prepares what it already knows: the pipelines in the archive and those the prewarm lists name (one comes with the game, one grows on the phone as you play); with a warm archive that takes well under a second. A pipeline never seen before is drawn meanwhile with a stand-in for its pair of shaders, a *hybrid* pipeline that reads the draw's vertices in a general way and draws the same picture, while the real pipeline is built in the background and archived for the next start.

- **When to change it:** turn it off only if a game crashes or runs out of memory with it.
- **Cost:** memory for the archive while the game runs, and storage on the phone.

### Pipeline prebuild

Builds a stand-in for every pair of shaders the game has (15,767 for Breath of the Wild) and puts them into the pipeline archive, so that a scene you have never seen has a stand-in for each of its draws instead of a stutter. It runs before the game's first frame, behind a **Preparing pipelines** screen: the first start waits a few minutes for it, once, and so does the first start after a game update or an app update that brings new shaders. Every other start skips it. It needs Metal 4 pipelines, and its row shows only while that option is on.

Built in the background while playing instead, the stand-ins took an iPhone 17 Pro Max's GPU from about 13 to 15–18 ms a frame in Breath of the Wild, so the app does the work up front.

- **When to change it:** turn it off if you don't want to wait at that first start.
- **Cost:** on, a wait of a few minutes once. Off, no wait, but a pipeline seen for the first time makes the game stall briefly while it is built, until the archive holds it.

### Startup shader limit

Caps how many shaders and pipelines from the prewarm lists are prepared before the first frame behind the **Preparing shaders** screen when **Metal 4 pipelines** or the pipeline archive is off (`MTLDevice` path). Defaults to **No limit** (`0`). Even with **No limit**, live launches on that path prepare your device's own list (`pso_user.tsv`) first, stop early under OS memory pressure or low memory headroom, and promote skipped shaders built during play into your device's list for the next launch. Choosing a lower limit (such as `6000`) adds a fixed row cap on top of that guard. With **Metal 4 pipelines** and a writable pipeline archive, startup only checks the archive index and compiles missing rows to disk without holding pipelines in memory, so this limit is not needed and does not cap archive compilation. Any custom integer can also be set with `DM_PSO_WARM_MAX=<n>` in `env.txt`.

- **When to change it:** set a limit (for example `6000`) on tighter-memory devices when a large community prewarm list makes startup slow or pushes the app into out-of-memory crashes.
- **Cost:** lowering the limit shortens startup and uses less upfront memory, at the cost of compiling skipped shaders while playing (stutters until your device's list grows).

### Encode thread

The app turns the game's graphics commands into Metal commands on a thread of its own instead of the game's submitting thread, so the game's thread can go on sooner (in Breath of the Wild about 4 ms per frame instead of 8; in Donkey Kong Bananza's heavy checkpoint save on M1 Max, 49.85 → 56.75 fps). Frame buffering needs it for games that present their frames from another thread than the one that draws them. It is on by default on both iPhone and Mac.

- **When to change it:** leave it on unless a game misbehaves with it; turning it off is a diagnostic step.

### Hold frames when late

For games whose frame rate the app controls ([Frame rate](#frame-rate)). With 60 fps chosen, each frame is meant to stay on screen for one refresh. When a frame comes late, the app can either slow the game down to 30 fps for a while, or keep 60 and show late frames as they come.

```mermaid
flowchart LR
    subgraph on["Hold frames when late: on"]
        direction LR
        a60["60 fps:<br/>each frame shown<br/>for 1 refresh"] -->|3 late frames in a row| a30["30 fps:<br/>each frame shown<br/>for 2 refreshes"]
        a30 -->|frames fit again| a60
    end
    subgraph off["Hold frames when late: off"]
        direction LR
        b60["60 fps:<br/>each frame shown<br/>for 1 refresh"] -->|a late frame| late["shown one<br/>refresh later"]
        late --> b60
    end
```

- **On** (the default for most games): an even 30 fps (or 20) in heavy scenes instead of a mix of 30 and 60.
- **Off:** the game keeps aiming at the chosen rate (60 or 120); a late frame is shown at the next refresh and the next one goes on as usual, so heavy scenes look less even but stay closer to the target on average. At 120 fps, games that step by their target frame rate run in slow motion when frames come late, so leave this **On** there if you notice slowdowns.
- **When to change it:** turn it off if the game often falls to 30 fps although it is only slightly late.

### Performance HUD

Apple's performance overlay shows frame rate, frame and GPU times, and memory. It helps compare settings. Leave it off for play. On iPhone and iPad, switch it on, press **Play** to save the choice, then quit and reopen the app. The saved choice enables the HUD at launch. Switching it off before **Play** hides it for that session and saves the off choice.

### Reset to tested defaults

Sets every setting back to the game's tested default; **Play** then forgets your choices, so those defaults apply, and those of later builds too ([Tested defaults](#tested-defaults)). Settings fixed by `Documents/env.txt` stay as the file says.

## The Mac settings window

A Mac app ([A Mac app](development.md#a-mac-app)) shows its settings in a Switch-style window before the game starts, sharing its card layout, controls and defaults with the iPhone and iPad launcher. The main page shows the game's icon tile, name, publisher (from `control.nacp`), version and **Play** (`Return`) over the most used settings (**Frame rate**, **Render scale**, **Console mode**, **Game language**, **Display mode**, **Game rumble**, **LAN play**, **Microphone** when the game uses it), **User**, **Cloud saves** and any prewarm controls. **Render scale** shows the picture's size in pixels beside the percentage for the chosen **Console mode**, when the game's profile has it (Breath of the Wild: 1600 × 900 docked, 1280 × 720 handheld at 100 %). Choices of two or three short options sit side by side with a sliding thumb; longer choices use a menu, and a setting's explanation is behind an ⓘ button after its name. Every changed setting highlights its row symbol in the accent colour, and sliders and multi-option menus show a **Reset** link. Infrequent settings, LAN peer addresses, active `env.txt` overrides (with **Show in Finder**) and **Reset to Tested Defaults** live in a secondary **Advanced settings** navigation page (`Esc` or ⌘[ returns to the main page) whose row shows how many advanced settings differ from the tested defaults. **Frame-rate counter**, **Rotation** and **Touch feedback** are only on the iPhone and iPad.

Click **Play** (or press Return) to start the game. ⌘Q or closing the window ends the app without the game; ⌘H hides the window and ⌘M minimizes it. The window opens centred with a fixed width, keeps a margin from the screen's top and bottom edges, refits to the display it moves to, and keeps one fixed height when navigating into **Advanced settings**. The app remembers your choices for that game, and a game started without the window, from a front end or with the window turned off, uses them too ([Saved choices](frontends.md#saved-choices)). A setting fixed by an `env.txt` or by the program that started the app is shown greyed out.

Turn off **Show this window at launch** (the checkbox on the main page's last line) to start the game at once with your choices. Hold Option while the app opens to see the window again (a note under the checkbox says so once it is off). `DM_LAUNCHER=0` in the app's `env.txt` (`~/Library/Application Support/nxnative/<title ID>/env.txt`) or in its environment, or opening it with `open <app> --args --no-launcher`, also skips the window; your choices still apply. `DM_SAVED_CHOICES=0` starts with the tested defaults instead.

### Display mode

**Window** or **Fullscreen**: how the game's window opens. ⌃⌘F or the green button changes it while you play. In an `env.txt`: `DM_FULLSCREEN=1` or `0`.

### Pause when the game window loses focus

On the Mac, this option pauses the game, graphics, and audio while another window has focus or the game is minimized. The game resumes when its window is active again. Off by default. In `env.txt`, set `DM_PAUSE_ON_FOCUS_LOSS=1`. `DM_FOCUS_KEEP=1` (including scripted runs and `DM_PAD_BACKGROUND=1`, unless overridden with `DM_FOCUS_KEEP=0`) takes precedence.

During play, **Window › Pause When Unfocused** toggles this setting for the current session.

### Keep the game window on top

On the Mac, the game's window stays above other apps' windows, on its own Space. Fullscreen still works: at start with **Display mode**, with the green button and with ⌃⌘F. Off by default. In `env.txt`, set `DM_WINDOW_TOP=1`.

During play, **Window › Keep on Top** toggles this setting for the current session.

### User

On both Mac and iPhone/iPad, **User** picks which local user plays when the game starts (up to 8 users, stored in `<DM_SAVE>.users`). Each user keeps separate account save data (`save/` for User 1, `save_user2/` through `save_user8/` beside it for Users 2–8), separate save backups, and separate cloud sync, while device saves stay console-wide just as on a Switch. **Add User…** registers a new local user with an optional nickname (up to 32 UTF-8 bytes) and **Rename…** updates the active user's nickname (leaving it blank restores `Player` / `Player N`); on the Mac, **Show Save in Finder** opens the active user's save folder. Users added or renamed here are the same Horizon accounts seen by in-game user pickers (`ShowUserSelector` / `ListAllUsers`), so two players can keep separate single-player saves and also join each other in local co-op. Quit the game before switching users. In an `env.txt`: `DM_USER=<1..8>` fixes the preselected user for that launch (and `DM_NICK=<name>` overrides User 1's nickname).

### Cloud saves folder

**Choose Folder…** in the **Cloud saves** row picks the iCloud Drive folder the game's save is synced through, the one the iPhone app chose in its launcher's **Cloud saves**, or the game's own folder inside it, named after its title ID ([Cloud saves](#cloud-saves)); with a folder chosen, **Change…** opens a menu to pick another folder, show it in Finder, or **Turn Off Cloud Saves**. Off by default. macOS may ask once whether the app may open iCloud Drive; if the game log says `this app may not open iCloud Drive`, allow it in System Settings › Privacy & Security › Files and Folders. In an `env.txt`: `DM_SAVE_SYNC=<folder>`, or `DM_SAVE_SYNC=icloud` for iCloud Drive › nxnative Saves; the window then shows it fixed.

## Cloud saves

The Mac app and the iPhone app of one game can share a save through iCloud Drive. Choose the same iCloud Drive folder on both: **Cloud saves** › **Choose Folder…** in the Mac settings window, and **Cloud saves** in the iPhone launcher (any folder, for instance one named **nxnative Saves**). User 1 keeps `<title ID>/save.dmsync` there (holding User 1's account save and any shared device save); Users 2–8 each keep their own `<title ID>/save_user<N>.dmsync` (holding that user's account save), so switching users never overwrites another user's cloud save.

When the game starts, it brings the save from iCloud Drive in if only that one changed since the last sync; a few seconds after the game saves, it sends its save if only this one changed. The iPhone app also sends when it goes to the background, and the Mac app once the game has quit. If you played on both without the save getting across in between, **Play** asks which save to keep: each with its date and size, since the newer one is not always the one with more progress (a new game saved a minute later is newer). The one you don't pick is kept, as below. Without the settings screen (the Mac's `DM_LAUNCHER=0`), the newer save wins.

A save that is replaced, on the device or in iCloud Drive, is kept first, beside the save in a folder named after it with `-backups` (on the iPhone `save-backups` in the Files app, under the app's name; on the Mac `~/Library/Application Support/nxnative/<title ID>/save-backups`): `<date> local` holds this device's save, `<date> cloud` the one that was in iCloud Drive. The newest 10 of each kind stay, and older ones are removed; other folders you put there are left alone. The same folder also holds the copies taken at each start ([Save backups](#save-backups)).

iCloud Drive takes a moment to carry a file from one device to the other. Quit the game on one device and give it a few seconds before you start it on the other. **Play** waits for the save in iCloud Drive to download, with **Play Without It** to go on at once; without a connection, or when it has not come in a minute, it says so and offers this device's save or another try. The game then plays on with the save it has and sends it later. If the save in iCloud Drive changed meanwhile, the game sends nothing that session, and the next start decides between the two as above. The game log says what came in and what went out (lines starting with `save sync:`).

## Save backups

Each time the game starts, with or without cloud saves, the save it starts from is cloned to `<date> start` in the same `-backups` folder as above (on the iPhone `save-backups` in the Files app, under the app's name; on the Mac `~/Library/Application Support/nxnative/<title ID>/save-backups`), before the game can write to it. A save the game breaks or a mod then costs at most the session since that start: quit the game and copy the `save` folder (and `save_device`, when there is one) from the backup over the save. A copy is made only when the save changed since the newest one, so starting again without playing adds none, and a first start with no save makes none. Up to 10 start copies stay within a 256 MB total size budget (always keeping at least the newest 1), apart from the 10 `local` and 10 `cloud` backups cloud saves keep, so start copies never push those out. On the iPhone and iPad, `save-backups` is excluded from iCloud and Finder device backups so older copies do not use iCloud backup space (the live `save` folder stays backed up). Set `DM_SAVE_BACKUPS=0` in `env.txt` or the environment to turn start copies off. If a copy cannot be made, the log says so (a line starting with `[RED] save backup:`) and the game starts as usual.

## In-game menu

On the iPhone and iPad the gear starts at the top centre of the touch controls. Tap it to open the menu or drag it within the safe area; dropping it near the top centre snaps it back to the default slot, and dropping it where it would overlap a touch control returns it to its previous position. The app remembers the position per game and temporarily uses the top centre if that spot would overlap a control in the current layout. [Menu button](#menu-button) controls its visibility, including when a controller is connected.

The menu holds **Console mode**, **Mute sound**, **Custom viewport** (with **Picture size**, **Horizontal position** and **Vertical position** while on), **Rotation** and the **Frame-rate counter**, then **Tap** (no controls and every touch to the game, in handheld mode), **Touch controls** (**Size**, **Opacity**, **Swap A/B and X/Y**, **Left stick** / **D-pad** / **Right stick** / **L3 / R3** toggles, and **Reset** when changed; hidden in Tap, while a physical controller is connected, or while hidden by physical keyboard use), **Touch feedback** and **Game rumble**: the settings that take effect at once. A choice or range opens to show its options, the current one ticked. The menu's text keeps one size whatever the system text size, so it stays short over the game. A change is remembered as on the settings screen, which shows it at the next start (and **Reset to tested defaults** followed by **Play** clears touch-control customizations too); a setting `Documents/env.txt` fixes is shown, not changed. The other settings need the game to start again, so they are only on the settings screen: close the app fully and open it again.

Console mode changes as on a Switch put in or taken out of its dock. While a TV shows the game it stays **Docked**, and the mode you pick applies when the TV is disconnected. **Docked** removes the Tap layout, as a docked Switch reads no touch screen.

## Prewarm contributions

Apps packed with a contribution inbox show **Contribute prewarm lists automatically** in settings. It is on by default. Turn it off there or in the iPhone and iPad's in-game gear menu. When the game starts, and when the iPhone or iPad app becomes active again, the app checks the game's `pso_user.tsv`; when it has changed, it downloads the latest prewarm list from GitHub, compares it, and sends only added rows with the game title ID and version to the nxnative inbox (skipping the upload when none are new). The upload runs in the background, and maintainers review the lists before using them. [Prewarm lists](development.md#prewarm-lists)

## TV

Connect a TV or monitor by cable, or start Screen Mirroring to an Apple TV or AirPlay TV. The game fills it in 16:9 at up to 1080p and switches to **Docked**; the iPhone or iPad keeps the controls. Disconnect to bring the game back to the device in its earlier mode. AirPlay adds some delay; a cable has almost none.

## Settings in a file

A line like `DM_PRESENT_SNAP=0` in `Documents/env.txt` (in the Files app, under the app's name) sets a setting from the file: the settings screen shows it greyed out, and the file wins over your choice and the game's default. Fully close and reopen the app after editing the file. The variables:

| Setting | Variable | Values |
|---|---|---|
| Frame rate | `DM_FPS_TARGET` | `30`, `40` (Ocarina of Time, a 120 Hz screen), `60`, `120` (games with `fps_max 120`) |
| Render scale | `DM_RENDER_SCALE` | `0.5` to `1.0` (Hades II: to `3.0`) |
| Console mode | `DM_OPMODE` | `1` docked, `0` handheld |
| TV resolution | `DM_DISPLAY_RES` | `auto`, `720`, `1080`, `1440`, `2160` (docked Switch 2 games: what `vi` and `oe` report as the TV) |
| Game language | `DM_LANG` | a language code, such as `ja` |
| Mute sound | `DM_AUDIO_MUTE` | `1` muted, `0` unmuted |
| Display mode (Mac) | `DM_FULLSCREEN` | `1` fullscreen, `0` a window |
| Pause when the game window loses focus (Mac) | `DM_PAUSE_ON_FOCUS_LOSS` | `1` on, `0` off |
| Keep the game window on top (Mac) | `DM_WINDOW_TOP` | `1` on, `0` off |
| Screen (Mac) | `DM_SCREEN` | the screen the window opens and goes fullscreen on: its display ID (`NSScreenNumber`), `#<n>` for its 0-based index in macOS's screen list (`#0` the main one), or a part of its name, any case (`DELL`); unset, macOS places it |
| Cloud saves folder (Mac) | `DM_SAVE_SYNC` | a folder; `icloud`: iCloud Drive › nxnative Saves; `0`: off |
| Start save backups | `DM_SAVE_BACKUPS` | `0`: off (on by default: keeps up to 10 / 256 MB in `<save>-backups/<date> start`) |
| Custom viewport (iPhone and iPad) | `DM_VIEWPORT_CUSTOM` | `1` enables the custom landscape viewport settings, `0` centered Fit (default) |
| Picture size | `DM_VIEWPORT_SCALE` | `0.60` to `1.00` of Fit, default `1.00` |
| Picture position | `DM_VIEWPORT_X`, `DM_VIEWPORT_Y` | `-1.00` to `1.00` of the travel from center to the edge on each axis, default `0` |
| Rotation (iPhone and iPad) | `DM_ROTATION` | `auto` as the device turns, `landscape`, `portrait` |
| Frame-rate counter | `DM_SHOW_FPS` | `1`, `0` |
| Touch feedback | `DM_TOUCH_HAPTICS` | `1`, `0` |
| Menu button (iPhone and iPad) | `DM_MENU_BUTTON` | `dim` (default), `fade` hidden until a touch, `off` |
| Game rumble | `DM_RUMBLE` | `1`, `0` |
| Rumble strength | `DM_RUMBLE_GAIN` | `0` to `16` |
| Rumble cutoff | `DM_RUMBLE_MIN` | `0` to `0.9` |
| Press a button to join | `DM_PAD_PRESS_TO_JOIN` | `1`, `0` |
| Buttons by letter | `DM_PAD_LETTERS` | `1`, `0` |
| Keyboard mode (Mac) | `DM_KBD_PLAYER` | `default` (Shared), `separate` (Separate), `each` (Per keyboard), `own` |
| Controllers in the background (Mac) | `DM_PAD_BACKGROUND` | `1`, `0` |
| Left / Right stick dead zone | `DM_STICK_DEADZONE_L`, `DM_STICK_DEADZONE_R` | `default` (backend default), `0` (off), or a whole percent `1` to `50` |
| LAN play | `DM_NETWORK` | `lan`, `off` |
| Players on this network | `DM_LAN_PEERS` | comma-separated IPv4 addresses on this LAN (`lan` only) |
| Upscaling | `DM_PRESENT_UPSCALE` | `off`, `metalfx` |
| Game's upscaler | `DM_UPSCALER` | `game`, `metalfx` |
| HDR | `DM_HDR` | `0` Off, `1` BT.2446, `2` Game's HDR |
| Screen filter | `DM_PRESENT_FILTER` | `off`, `sharp`, `cas`, `crt`, `crt_flat`, `lcd`, `dmg`, `gba`, `vhs`, `vibrance`, `warm`, `mono` |
| Texture filtering (Mac, NVN) | `DM_NVN_ANISO` | `0` game default, or `2` to `16` |
| Frame buffering | `DM_PRESENT_SNAP` | `1`, `0` |
| Metal 4 pipelines | `DM_PSO_MTL4` | `1`, `0` |
| Pipeline prebuild | `DM_PSO_PREBUILD` | `1`, `0` |
| Startup shader limit | `DM_PSO_WARM_MAX` | `0` no limit (default), or a positive row cap (launcher offers `3000` to `30000`) |
| Encode thread | `DM_NVN_ENC_THREAD` | `1`, `0` |
| Hold frames when late | `DM_FPS_HOLD` | `on`, `off` |
| Performance HUD | `DM_METAL_HUD` | `1`, `0` |

`DM_LAUNCHER=0` skips the settings screen; the choices you saved there still apply. `DM_SAVED_CHOICES=0` starts with the tested defaults and keeps your saved choices for later. How the settings are listed for each game: [dm/games/settings.tsv](../dm/games/settings.tsv).
