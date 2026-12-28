#!/usr/bin/env python3
# Unsigned IPA or a device-ready Xcode project straight from the NSPs: identify the game (title ID → game profile dm/games/<id>/) → extract (nx_extract) → rewrite the code modules (patch_nso.py)
#   → (a game that compiles shaders at run time: capture them, by booting it in the Mac host for a few seconds; an Unreal game: decode its shaders with its own Oodle, the same way)
#   → split out the shaders and check them against the profile's tables (shader_split.py) (a Vulkan game without SPIR-V files, Super Mario Galaxy, boots the same way to capture the SPIR-V shaders it generates;
#   a game with Trinity packs, Pokémon Legends: Z-A, has them decoded for the split by its own Oodle decoder, run in the Mac host's tool mode)
#   → iOS shader libraries (dmsh_build.py) → build_ipa.sh. A Vulkan game (main imports Vulkan, not NVN: Hades) skips the NVN shader steps: vk_shaders.py translates its SPIR-V shaders instead.
#   The game files and recorded runtime captures determine the shader steps (dm/games/profile_guess.py shader_sources). A game with no matching profile is surveyed (<NSP folder>/<title ID>_survey/survey.md), then gets a provisional profile guessed from
#   the survey (<build folder>/profile/<title ID>/, the build folder being <NSP folder>/<title ID>_build unless --work-dir names another; outside the repository, found through DM_GAMES_DIR) and a best-effort IPA that may not boot; SURVEY_ONLY / --survey-only stops after the survey.
# PLATFORM = 'mac' / --platform mac is a development option (the Mac is the development host, not a platform for players): the same steps up to the shaders, but only the Mac's
#   (the shader build without IOSOUT, a Vulkan or GL game's libraries without --ios), then the Mac host for the profile and the button-icon font; no iOS shaders, Xcode project or IPA.
#   The extracted files are kept whatever KEEP_EXTRACTED says (the game runs from them), and the last line is the command that runs the game in the Mac host, its save in <id>_build/run/save.
# PLATFORM = 'mac-app' / --platform mac-app: everything 'mac' builds, then a self-contained, double-clickable Mac app of the game (dm/mac/pack_app.py) in the NSP folder, <game name>.app (OUT_IPA / -o
#   names another path): the launcher dm/mac/launcher.c, the Mac host, the RomFS (APFS clones on the build's volume), the Mac shader libraries, the DLC and the rewritten modules inside it; the save
#   in ~/Library/Application Support/nxnative/<title ID>/, the log in ~/Library/Logs/nxnative/<title ID>.log. Signed ad-hoc, or with MAC_SIGN / --mac-sign; no hardened runtime, no notarization.
# SEEN_SHADERS / --seen-shaders, with PLATFORM 'mac' or 'mac-app': only the shaders the profile's shader_seen.tsv lists and the last runs' logs reported missing, in minutes instead of hours; the rest do not draw (build_shaders).
# Two ways to run it: open this file in Spyder and press F5 (it uses the values under "Settings" below; an empty NSP folder or prod.keys is asked for at run time);
#   or in a terminal: python3 scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> [options] (values given on the command line override "Settings", -h lists every option;
#   without keyboard input a missing value is not asked for but reported as an error; exit code 0 on success, 1 on error, 130 when interrupted, 143 when stopped by SIGTERM, 129 when the terminal closed (SIGHUP)). Command-line options entered in Spyder's run configuration work the same way.
# Uses only three things: this repository, a folder holding one game's NSPs (the base game, with or without an update; DLC NSPs, when present, are packed too and unlock the add-on content already in the game), and prod.keys.
#   Instead of NSPs, the folder may hold the game's files as a dump (base/, updates/<version>/, dlc/; scripts/pack_dump.py lists the layout): that needs no prod.keys. A game with no profile is surveyed from those files. A dump may include extracted Control metadata (control/ or control/Acd_1/); otherwise the name comes from the profile (a provisional one takes the folder's name), and the app has no icon unless --icon / ICON gives it one (--fallback-icon / FALLBACK_ICON: only when the game has none); a Mac app rebuilt in place keeps the icon it had.
#   Or the folder may hold the game in NUP containers (.nup files: base game, updates and DLC, together or in files of their own; scripts/pack_nup.py), or one .nup file may be given in its place: it needs no prod.keys, like a dump; a game with no profile is surveyed from the container's files (the selected version's code modules and RomFS file headers),
#   and its RomFS images are written straight from it; the name, display version and icon come from the NACP and icon it carries, else as for a dump (its name record is a packer's label, not the game's). A Mac app without any other icon uses the NxNative icon.
#   An existing build folder (holding extract/v*/ExeFS and RomFS.img, with no package, NUP or dump beside them) is an input too: it needs no prod.keys, is also the work folder (--work-dir must be omitted or match it), keeps extract/ untouched in place, and reuses existing aoc/*.img files. The repository's profile is still preferred when one exists; a build-local provisional profile is reused only when the repository has none.
#   The newest version in the folder is packed. A version the profile registers (when its shader tables cover it and every version in shader_versions is in the folder) is built from the profile as it is; any other
#   version (the base game alone, another update, a registered update with its own shaders) from a profile derived from it in <build folder>/profile: the same settings, and the version's own shaders (derive_profile).
# Every intermediate file is under the build folder, <id>_build/ in the NSP folder unless --work-dir / WORK_DIR names another: extract/ (the extracted game files, kept for the next build unless KEEP_EXTRACTED / --no-keep-extracted), aoc/ (one RomFS image per DLC index), tools/ (the Mac host for a run-time shader capture), patched_*/, shader/ (shader package and caches, kept so the next build is fast), logs/ (each step's full output), tmp/, ipa/. NSZ / XCZ inputs are decompressed on demand with nsz -D into a temporary folder under the build folder (pip install nsz, or an nsz 5.0 or later executable on PATH) and deleted once extraction finishes; extract/, html/ and aoc/ key on the compressed source packages so warm rebuilds skip decompression. The finished IPA also goes beside the build folder by default (the NSP folder, without --work-dir).
# The DLC, the rewrite, the shader split and the iOS (or Vulkan) shaders are reused when all their inputs are as at their last successful run (the game files, the tools, the profile, Xcode and the in-repo spirv-cross: fingerprint() keys beside their output);
#   the iOS shaders' inputs are the shader package's content and the chain's own tools, so a split that runs again and writes the same package leaves them reused.
#   The chain version header dm/gfx/nvn/dmsh_chain.h (one version for every game) is written again when a chain change was committed without it (chain_header: it follows from the source alone),
#   so a run may leave it changed. The c1 / uniform extent tables (c1_full.tsv, cb_extent.tsv) are not in the repository: the iOS shader step's dmsh_build.py makes them in the profile folder from
#   this build's shaders, where git ignores them, and a reused step makes them again when they do not name its libraries' stamp (chain_tables).
# The shader translator is the in-repo dm/gfx/tools/dmsh_xlate_bin/dmsh_xlate and the extractor the in-repo dm/tools/nx_extract_bin/nx_extract: native universal executables (dm/tools/native_tools.sh), so no .NET is needed and an Intel Mac runs them too (the translator's fingerprint must match dmsh_chain.lock: a rebuild has another one and dmsh_build refuses it). SPIRV-Cross is the in-repo dm/gfx/tools/spirv_cross_bin and must match the lock too.
# The shader libraries are built through dm/gfx/tools/own_compilers.py. The Metal compiler must meet the minimum (Xcode 27.0 / 32023.920) and is tested with the recommended lock (Xcode 27.2):
# another compiler at or above the minimum proceeds with a note; an older compiler stops an NVN game's build before its shader steps, unless ALLOW_OTHER_METAL / --allow-other-metal. Issue #242 reported corruption with another compiler; the cause is still unconfirmed.
# Python 3.12+ is required for bounded archive mappings inside images. The Python running this file needs lz4, capstone 5.x, fonttools and zbic (and backports.zstd before Python 3.14); also needed: Xcode, xcodegen, zstd. SPIRV-Cross is the in-repo build. A first run takes 2 (Metroid Dread) to 10 minutes (Breath of the Wild: 5 of them the shader split), longer when shader libraries must be compiled; a repeat run with unchanged inputs takes about 20 s (Metroid Dread), mostly packing the IPA. Key values are never printed.
# The console shows one line per stage ([k/n] stage, with a bar, done/total, percent, elapsed time and ETA where the work can be counted); the tools' own output goes only to logs/ (PROGRESS / --progress). --progress json writes newline-delimited JSON events to stdout.
import ast, collections, contextlib, ctypes, errno, getpass, gzip, hashlib, importlib.util, json, os, re, shlex, shutil, signal, struct, subprocess, sys, tempfile, threading, time, types, zlib
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "dm/games"))
import game as gamemod   # game profiles and shared iOS PSO GPU selection
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "dm/tools"))
import romfs as rfs
import romfs_image
from tool_inputs import layer_tool_files, missing_rewrite_outputs, python_tool_files, rewrite_outputs_complete, rewriter_tool_files, shader_split_files
import basil_defaults
import feral_defaults
import gro_defaults
import ini_defaults
import kt_defaults
import ue3_defaults
import proc_group   # a tool's run in a process group of its own, stopped whole
import run_saves   # cloud saves off for the build's host runs (tool_env, the prebuild)
import exefs_patch   # ExeFS code patches of mods (IPS, IPS32, pchtxt) baked into modules before rewriting
import nso   # the code module loader: nso.Error is a damaged module (its file cut short or not what its header says)
import tree_tar   # one file in place of a build's folders of many small files
import shader_lib   # the shader libraries as one file, read in place
import shader_cache   # the compile cache as one file, read in place
import vol_space   # the space a build may write, with what APFS frees on demand
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "dm/gfx/tools"))
import dmsh_mtlcache   # drop_host_lines: the Metal tool version text without the build Mac's lines
import own_compilers   # the minimum SDK/Xcode and recommended Xcode
sys.path.insert(0, str(Path(__file__).resolve().parent))
import pack_dump   # a folder of a game's files instead of NSPs
import pack_nup   # a game in a NUP container instead of NSPs

# ---- Settings ----
NSP_DIR = ''                            # folder holding the NSPs or NUPs, or the game's .nup file (empty = ask at run time)
PROD_KEYS = ''                          # path of prod.keys (empty = ask at run time)
PACKAGE = ''                            # version packed into the IPA (empty = the newest in the folder; Mario 'v327680' i.e. 1.2.1, or 'v0')
TITLE_ID = ''                           # the game to pack when the folder holds several, e.g. a cartridge dump with two games: '0100FD8022DAA000' (empty = the folder's one game)
WORK_DIR = ''                           # the game's build folder (empty = <title ID>_build in the NSP folder, or under BUILD_ROOT); the extracted files, shader cache and temporary files live there, and the IPA (or app) goes beside it unless OUT_IPA names it
BUILD_ROOT = ''                         # one folder for every game's build folders, in place of the NSP folder: <this>/<title ID>_build; the survey goes there too (empty = the NSP folder; WORK_DIR overrides it)
OUT_IPA = ''                            # output IPA (empty = <the profile's ipa> in the NSP folder); with PLATFORM 'mac-app' the output app (empty = <game name>.app in the NSP folder); an existing folder (not an .app) = that name in that folder
APP_NAME = ''                           # app name on the home screen (empty = the game name in the base NSP)
BUNDLE_ID = ''                          # the app's bundle ID (empty = saved per-game Xcode ID, else org.nxnative.<base game title ID in lowercase>)
ICON = ''                               # the app icon, a JPEG or PNG of any size (empty = the game's icon from its control data; a dump or NUP may have none)
FALLBACK_ICON = ''                      # a JPEG or PNG only when ICON is empty and the game has no icon (empty = keep the existing Mac app's icon, then use NxNative's for a Mac app from a NUP)
ROMFS = 'bundle'                        # 'bundle' = the game files go into the IPA (or the Xcode app), as always; 'separate' = they stay out (DM_COPY_ROMFS=NO): the IPA is small, and its rebuilds do not pack or send the RomFS again.
                                        #   Copy it to the phone once per game version with the scripts/push_romfs.sh command printed at the end (the app checks that the image is the one it was built for)
SHADER_FILES = False                    # True = an NVN game's shader library goes into the IPA as its separate files, for install tools that cannot copy a large file (AltServer: 2 GiB; the game files
                                        #   then need ROMFS 'separate' too). False = the library is one file, which installs faster and other install tools take whatever its size
PREPARE_XCODE = False                   # prepare a per-game Xcode project and add it to the workspace instead of packing an IPA; requires KEEP_EXTRACTED
PLATFORM = 'ios'                        # 'ios' = the IPA (or the Xcode project); 'mac-app' = a double-clickable Mac app of the game; 'mac' = development: build only what running the game on this Mac needs (Mac shaders, the Mac host), no iOS shaders,
                                        #   Xcode project or IPA; keeps the extracted files and prints the command that runs the game (needs Apple silicon)
MAC_SIGN = ''                            # PLATFORM 'mac-app': the codesign identity for the app, e.g. 'Developer ID Application: <name> (<team>)' (empty = ad-hoc); never with the hardened runtime
TEAM_ID = ''                            # optional Apple team ID; empty = DM_TEAM_ID environment, saved Xcode selection, or select in Xcode
XCODE_WORKSPACE = ''                    # shared .xcworkspace (empty = NxNative.xcworkspace beside the game's NSP folder)
LANGUAGE = ''                           # game language, a code or a name: 'ja', 'fr', 'de', 'es', 'zh-Hans', 'zh-Hant', 'ko', 'Japanese', ... (empty = English); it must be one the game supports (the console line lists them);
                                        #   DM_LANG=<code> in the app's Documents/env.txt changes it without a rebuild
KEEP_EXTRACTED = True                   # keep the extracted game files after the IPA is built (saves extraction next time; as big as the game files); False deletes them
DM_ENV_FILE = ''                        # optional: environment switches for a diagnostic build (one KEY=VALUE per line)
EXEFS_PATCHES = ''                      # optional: colon-separated folders of Atmosphère/IPSwitch ExeFS code patches (*.ips, *.pchtxt) baked into modules before rewriting (first folder wins)
SEEN_SHADERS = False                    # PLATFORM 'mac' / 'mac-app': build only the shaders the profile's playtests used (shader_seen.tsv) and those the last runs' logs reported missing, not the whole map; areas the list does not cover draw without the rest until this runs again
PREBAKE = True                          # PLATFORM 'mac-app', NVN games: also make the prewarm list's pipelines here, on this Mac (the host's prebuild tool, DM_PSO_PREBUILD=tool), and bundle them with the app after the pipeline archive,
                                        #   so the app's first start builds none (Ocarina of Time, 40,000-line list: about 6,400 bases, 450-475 s on an M5 Max); minutes to hours when its inputs changed, about 1.3 GB more app for that game; False = the app builds them on its first start
PSO_GPUS = ''                           # NVN games: GPU architectures the app gets the shader pairs' pipeline bases for, made on this Mac (metal-tt, comma-separated: 'g18p' = A19 / A19 Pro of the iPhone 17 family;
                                        #   another device's name is in its log when the app has none for it), so the device does not build them on its first start; each adds about 650 MB to the app (Breath of the Wild) and minutes to a first build;
                                        #   empty or 'none' on iOS = no archive (the device builds its bases on its first start);
                                        #   PLATFORM 'mac-app': the Mac app's archive (Resources/pso), empty = this Mac's GPU (e.g. 'g14s' for an M2 Max), 'none' = the app builds its bases on its first start
SHOW_FPS = True                         # True shows the game's frame rate on the iPhone (frames on screen per second, top left); DM_SHOW_FPS=0 / 1 in the app's Documents/env.txt changes it without a rebuild
MOTION = True                           # True passes a gyro controller's motion (on iOS also the phone's own) to games that read it; False builds with DM_MOTION=0, for when motion misbehaves (DM_MOTION=1 in the app's Documents/env.txt turns it back on without a rebuild)
SURVEY_ONLY = False                     # a game with no profile in dm/games: only write the survey, no provisional profile and no IPA
PROFILE_OUT = ''                        # where a provisional profile goes (empty = <build folder>/profile, i.e. <NSP folder>/<title ID>_build/profile unless WORK_DIR is set; the profile is <this>/<title ID>/)
PROGRAM_INDEX = 0                       # a multi-program application (Super Mario 3D All-Stars: a launcher and one program per game): which program to pack, 0 = the application's own; its title ID is the application's + the index.
                                        #   A game of several programs (its profile's key programs) is packed as one from program 0: this setting packs one of them alone, for bring-up.
                                        #   A NUP holding several programs (a Switch 2 Edition of a Switch 1 game) packs its highest program unless this or --program names another; the other programs' RomFS go beside it
ALLOW_DAMAGED = False                   # a damaged NSP (files failing the NCA's hash check: an incomplete copy or a broken download), or files whose bytes do not start as their names promise (a .zs that is no zstd stream: a NUP or a dump has no hashes), stop the build; True writes those files as read and goes on
ALLOW_SHADER_REGRESSIONS = False        # shaders that translated in this game's previous build and fail with the current translation chain stop the build (logs/shader_regressions.log lists them);
                                        #   True packs the app without them
ALLOW_OTHER_METAL = False               # an NVN game's shaders require at least the minimum Metal compiler (Xcode 27.0 / 32023.920; recommended/tested in dm/gfx/tools/dmsh_chain.lock: Xcode 27.2);
                                        #   an older compiler stops the build, as its shaders can render wrong pictures (GitHub issue #242). True builds them with this Mac's Metal compiler anyway
PROVISIONAL = False                     # build from a provisional profile even when dm/games has one for the game (to test the guesses; the profile goes to PROFILE_OUT / <build folder>/profile)
HEAP_CHECK = True                       # a provisional profile whose game has virtual address memory and sets a heap: boot it on the Mac until its heap request (a few seconds) to size the heap region; with virtual address memory, the address region check too (also for a derived profile)
HEAP_CHECK_SECS = 30                    # the longest heap check (it stops at the first heap request, or HEAP_CHECK_NNMAIN_SECS into nnMain without one)
HEAP_CHECK_NNMAIN_SECS = 5
HEAP_CHECK_ROUNDS = 3                   # boots of the heap check: each fix of the heap region lets the next boot reach the checks behind it
REGION_CHECK_NNMAIN_SECS = 15           # the address region check: the regions a game takes in nninitStartup and its first seconds in nnMain

PROGRESS = 'auto'                       # stage lines on the console: 'bar' (one line per stage, redrawn in place), 'lines' (a plain line every BEAT seconds), 'off' (only each stage's start and end); 'auto' = bar in a terminal or Spyder, lines when the output goes to a file; 'json' = one JSON event per line, for a program that shows the build
BEAT = 30                               # seconds between progress lines in 'lines' mode
TOOL_PATHS = ['/opt/homebrew/bin', '/usr/local/bin']   # searched after the caller's PATH (tool_env): GUI apps such as Spyder do not get the shell's PATH


class BuildError(Exception):
    pass


class Arm32Error(BuildError):
    pass


def clock():
    return time.strftime('%H:%M:%S')


def say(msg):
    PROG.say(f'[{clock()}] {msg}')


def hms(s):   # seconds → m:ss, or h:mm:ss from an hour on
    s = int(s); h, m = divmod(s // 60, 60)
    return f'{h}:{m:02d}:{s % 60:02d}' if h else f'{m}:{s % 60:02d}'


def size_unit(v):   # (unit, divisor) for a byte count
    return next(((u, d) for u, d in (('GB', 2**30), ('MB', 2**20)) if v >= d), ('KB', 2**10))


def amount(v, unit=''):   # a count, or a byte size when unit is 'B'
    if unit == 'B':
        u, d = size_unit(v); return f'{v / d:.1f} {u}'
    return f'{v:,}' + (f' {unit}' if unit else '')


# ---- Progress on the console ----
class Progress:
    """The console view of the build: one line per stage, "[k/n] stage · step", with a bar, done/total, percent, elapsed time and ETA when the work can be counted, else a spinner and the elapsed time.
    Modes: bar = the line is redrawn in place (a terminal, Spyder's console) and replaced by a ✓ line when the stage ends; lines = a plain line when a stage or step starts, every BEAT seconds and at the end
    (for output piped to a file); off = only each stage's start and end lines. Counters come from set(), or from a poll function that runs in a thread of its own (it may walk a big folder) and returns set()'s arguments.
    Messages go through say(), which prints them above the live line. json (for a program that shows the build) = one JSON object per stdout line instead: the events stage, step, progress, stage_end, say, shaders_stale and game;
    a count change goes out at most every JSON_INTERVAL seconds (the ticker sends one held back), any other change at once"""
    SPIN, BLOCKS, POLL, JSON_INTERVAL = '⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏', ' ▏▎▍▌▋▊▉', 1.0, 0.5

    def __init__(self, mode='off'):
        self.mode, self.lock, self.k, self.n, self.cur, self.shown, self.ticker, self.tstop = mode, threading.RLock(), 0, 0, None, 0, None, None

    def plan(self, n):   # the next n stages are numbered 1..n
        with self.lock: self.k, self.n = 0, n

    def add(self, n):   # n more stages than planned (one that turns out to be needed: a provisional profile's heap check)
        with self.lock: self.n += n

    def stage(self, name, poll=None, step='', **kw):
        """Start the next stage, ending the current one. kw: set()'s arguments"""
        with self.lock:
            self.end()
            self.k += 1; now = time.time()
            self.cur = types.SimpleNamespace(name=name, step=step, unit='', total=None, done=None, est=False, note='', t0=now, hist=collections.deque(), beat=now, pstop=None, jlast=None, jstate=None)
            if self.mode == 'json':
                self._json({'ev': 'stage', 'k': self.k, 'n': self.n, 'name': name, 'step': step, 't': round(now, 3)})
            elif self.mode != 'bar': self._out(f'[{clock()}] [{self.k}/{self.n}] {name}' + (f' · {step}' if step else '') + ' …')
            self.set(**kw)
            if self.mode != 'off' and not self.ticker:
                self.tstop = stop = threading.Event()
                self.ticker = threading.Thread(target=self._tick, args=(stop,), daemon=True); self.ticker.start()
        if poll: self.watch(poll)

    def watch(self, poll):
        """Call poll() over and over until the stage ends or watch() is called again (None: stop); poll returns set()'s arguments, or None to leave the line as it is"""
        with self.lock:
            st = self.cur
            if not st: return
            if st.pstop: st.pstop.set()
            st.pstop = stop = threading.Event()
        if poll: threading.Thread(target=self._poll, args=(st, poll, stop), daemon=True).start()

    def set(self, done=None, total=None, step=None, unit=None, est=None, note=None):
        """done / total: the count of the current step (unit 'B' = bytes); est: total is an estimate (shown with ~); note: shown after the count;
        step: the step within the stage (a new step starts with no count and restarts the ETA)"""
        with self.lock:
            st = self.cur
            if not st: return
            if step is not None and step != st.step:
                st.step, st.done, st.total, st.unit, st.est, st.note, st.beat = step, None, None, '', False, '', time.time(); st.hist.clear()
                if self.mode == 'lines': self._out(f'[{clock()}] [{self.k}/{self.n}] {st.name} · {step} …')
                if self.mode == 'json': self._json({'ev': 'step', 'k': self.k, 'name': st.name, 'step': step})
            if unit is not None: st.unit = unit
            if total is not None: st.total = total
            if est is not None: st.est = est
            if note is not None: st.note = note
            if done is not None:
                st.done = done; now = time.time(); st.hist.append((now, done))
                while len(st.hist) > 2 and st.hist[1][0] < now - 60: st.hist.popleft()   # the ETA follows the rate of the last minute
            if self.mode == 'json': self._json_progress(st)

    def _json_progress(self, st, force=False):   # a progress event when anything changed; a count change alone waits JSON_INTERVAL unless forced (the caller holds the lock)
        state = (st.step, st.total, st.unit, st.est, st.note, st.done)
        if state == st.jstate: return
        now = time.monotonic()
        if not force and st.jstate is not None and state[:-1] == st.jstate[:-1] and now - st.jlast < self.JSON_INTERVAL: return
        st.jlast, st.jstate = now, state
        self._json({'ev': 'progress', 'k': self.k, 'name': st.name, 'step': st.step, 'done': st.done, 'total': st.total,
                    'unit': st.unit, 'est': st.est, 'note': st.note,
                    'frac': min(st.done / st.total, 0.99) if st.total and st.done is not None else None,
                    'eta': self._eta(st), 'elapsed': round(time.time() - st.t0, 3)})

    def _json(self, obj):   # one JSON object per stdout line (a message's newlines are escaped)
        obj.setdefault('t', round(time.time(), 3))
        print(json.dumps(obj, ensure_ascii=False, allow_nan=False), flush=True)

    def end(self, summary='', ok=True, warn=False):
        """End the current stage with a ✓ (or ✗) line: its elapsed time and a summary. warn: it finished without what it makes (a ⚠ line; the JSON event has ok true and warn true)"""
        with self.lock:
            st, self.cur = self.cur, None
            if not st: return
            if st.pstop: st.pstop.set()
            if self.mode == 'json':
                self._json_progress(st, force=True)   # the last count, if it was held back
                self._json({'ev': 'stage_end', 'k': self.k, 'name': st.name, 'ok': ok, 'summary': summary, 'elapsed': round(time.time() - st.t0, 3), **({'warn': True} if warn else {})})
                return
            self._out(f'[{clock()}] {"⚠" if warn else "✓" if ok else "✗"} [{self.k}/{self.n}] {st.name} ({hms(time.time() - st.t0)})' + (f': {summary}' if summary else ''))

    def event(self, ev, **fields):   # a build event beside the stage lines (json mode only: the human modes get the message that goes with it from say())
        with self.lock:
            if self.mode == 'json': self._json({'ev': ev, **fields})

    def say(self, msg):
        with self.lock:
            if self.mode == 'json': self._json({'ev': 'say', 'msg': msg})
            else: self._out(msg)

    def close(self, ok=True):   # end the current stage and stop the ticker (the mode stays: a message after it is still JSON in json mode)
        with self.lock:
            self.end(ok=ok)
            if self.tstop: self.tstop.set()
            self.ticker = self.tstop = None

    def _count(self, st, unit=True):   # "1.9/~5.0 GB", "1,203/19,592 shaders", "2,301 files" (no total); '' without a count
        if st.done is None: return ''
        if not st.total: return amount(st.done, st.unit)
        t = '~' if st.est else ''
        if st.unit == 'B':
            u, d = size_unit(st.total); return f'{st.done / d:.1f}/{t}{st.total / d:.1f} {u}'
        return f'{st.done:,}/{t}{st.total:,}' + (f' {st.unit}' if unit and st.unit else '')

    def _eta(self, st):   # seconds left at the rate of the last minute; None while unknown
        if not st.total or len(st.hist) < 2: return None
        (t1, d1), (t2, d2) = st.hist[0], st.hist[-1]
        if t2 - t1 < 3 or d2 <= d1: return None
        return max(st.total - st.done, 0) * (t2 - t1) / (d2 - d1)

    def _fields(self, st):   # (head, fraction done or None, count, note, times)
        head = f'[{self.k}/{self.n}] {st.name}' + (f' · {st.step}' if st.step else '')
        frac = min(st.done / st.total, 0.99) if st.total and st.done is not None else None   # 100 % only when the stage ends
        eta = self._eta(st)
        return head, frac, self._count(st), st.note, hms(time.time() - st.t0) + (f' · ETA {hms(eta)}' if eta is not None else '')

    def _line(self, st, width):
        head, frac, count, note, times = self._fields(st)
        head = f'{self.SPIN[int(time.time() * 8) % len(self.SPIN)]} {head}'
        pct = f'{frac * 100:.0f}%' if frac is not None else ''
        for note in (note, ''):   # a narrow console loses the note first, then the bar, then the unit
            rest = '  '.join(x for x in (' · '.join(x for x in (count, note) if x), times) if x)
            barw = min(20, width - len(f'{head}  {pct:>4}  {rest}') - 3)   # the bar takes what the console's width leaves, up to 20 cells; none below 8
            if frac is None or barw >= 8: break
        if frac is not None and barw >= 8:
            cells = frac * barw; full = int(cells); part = int((cells - full) * 8)
            pct = ('█' * full + (self.BLOCKS[part] if part else '')).ljust(barw, '░') + f' {pct:>4}'
        line = '  '.join(x for x in (head, pct, rest) if x)
        if len(line) >= width and st.unit and st.unit != 'B':
            rest = '  '.join(x for x in (self._count(st, unit=False), times) if x)
            line = '  '.join(x for x in (head, pct, rest) if x)
        return line[:width - 1]

    def _out(self, text):   # a whole line above the live one (the caller holds the lock)
        if self.shown: sys.stdout.write('\r' + ' ' * self.shown + '\r'); self.shown = 0
        print(text, flush=True)
        if self.mode == 'bar' and self.cur: self._draw()

    def _draw(self):
        line = self._line(self.cur, shutil.get_terminal_size((80, 24)).columns)   # Spyder has no size to ask, and a line that wraps there cannot be redrawn: 80 columns
        sys.stdout.write('\r' + line + ' ' * max(self.shown - len(line), 0)); sys.stdout.flush()
        self.shown = len(line)

    def _tick(self, stop):
        while not stop.wait(0.25 if self.mode == 'bar' and not in_ipython() else 1):   # Spyder's console gets fewer redraws
            with self.lock:
                if stop.is_set(): return   # close() stopped this ticker while it waited for the lock
                st = self.cur
                if not st: continue
                try:
                    if self.mode == 'bar': self._draw()
                    elif self.mode == 'json': self._json_progress(st)   # a count that set() held back
                    elif self.mode == 'lines' and time.time() - st.beat >= BEAT:
                        st.beat = time.time(); head, frac, count, note, times = self._fields(st)
                        self._out(f'[{clock()}] {head}: ' + ', '.join(x for x in (f'{frac * 100:.0f}%' if frac is not None else '', count, note, times) if x))
                except Exception: pass   # progress never stops the build, and one bad line does not stop the next

    def _poll(self, st, poll, stop):
        while not stop.is_set():
            t, step = time.time(), st.step
            try: r = poll()
            except Exception: r = None   # progress never stops the build
            with self.lock:   # a count read for a step that ended meanwhile is dropped
                if r and self.cur is st and not stop.is_set() and ('step' in r or st.step == step): self.set(**r)
            stop.wait(max(self.POLL, (time.time() - t) * 5))   # a slow poll (a walk over tens of thousands of files) runs less often


PROG = Progress()


def progress_mode(want):   # auto: redraw in a terminal or in Spyder (IPython handles \r), plain lines when the output goes to a file or a pipe
    if want in ('bar', 'lines', 'off', 'json'): return want
    if want != 'auto': raise BuildError(f'PROGRESS / --progress must be auto, bar, lines, json or off: {want}')
    return 'bar' if in_ipython() or (sys.stdout and sys.stdout.isatty()) else 'lines'


def tree_size(d):   # (files, bytes) under d; (0, 0) when it does not exist yet
    n = b = 0; todo = [str(d)]
    while todo:
        try: it = rfs.os.scandir(todo.pop())
        except OSError: continue
        with it:
            for e in it:
                try:
                    if e.is_dir(follow_symlinks=False): todo.append(e.path)
                    else: n += 1; b += e.stat(follow_symlinks=False).st_size
                except OSError: pass
    return n, b


def in_ipython():   # Spyder (and Jupyter) run this file inside IPython: input works there, and sys.exit must not be called (it piles an error onto the console)
    import builtins
    return hasattr(builtins, '__IPYTHON__')


LANG_NEAR = {'en-US': 'en-GB', 'en-GB': 'en-US', 'fr': 'fr-CA', 'fr-CA': 'fr', 'es': 'es-419', 'es-419': 'es', 'pt': 'pt-BR', 'pt-BR': 'pt'}   # the same language for another region


def language_code(s):
    """A game language as typed (a code such as ja / zh-Hans, any case, _ for -, or its name such as Japanese) → its language code (nacp.LANGUAGES); None when it is none of them"""
    k = s.strip().lower().replace('_', '-')
    for c, n in nacp.LANGUAGES:
        if k in (c.lower(), n.lower()): return c
    return {'en': 'en-US', 'english': 'en-US', 'zh-cn': 'zh-Hans', 'zh-tw': 'zh-Hant'}.get(k)   # the settings' older codes for Chinese


def game_language(want, asked, have):
    """The language code to pack: want when the game supports it, else the same language for another region (en-GB for en-US, es for es-419, ...); have: the game's languages (empty: unknown, want as is).
    A language the game lacks stops the build when it was asked for; English, the default, then falls back to the game's first language"""
    if not have or want in have: return want
    if LANG_NEAR.get(want) in have: return LANG_NEAR[want]
    if asked: raise BuildError(f'the game has no {want} ({dict(nacp.LANGUAGES)[want]}); its languages: {language_list(have)} (--language / LANGUAGE)')
    return have[0]


def languages_control(*dirs):
    """The control.nacp that lists the game's languages: the first of the folders' (the packed version's, then the base game's) that lists any, else the first one's path. An update, a NUP's
    especially, may carry no control data: the language check and the launcher settings (of the Mac app and the IPA) then read the base game's, the same file"""
    paths = [d / 'control.nacp' for d in dirs]
    return next((p for p in paths if nacp.languages(p)), paths[0])


def language_list(codes):
    names = dict(nacp.LANGUAGES)
    return ', '.join(f'{c} ({names[c]})' for c in codes)


def ask(prompt, what):   # what: what is missing, for the error message
    if PROG.mode == 'json': raise BuildError(f'{what} not given: JSON mode does not prompt; give it on the command line (-h for usage)')
    if not in_ipython() and not (sys.stdin and sys.stdin.isatty()):
        raise BuildError(f'{what} not given and there is no keyboard input to ask for it: give it on the command line (-h for usage)')
    s = input(prompt).strip().strip('"').strip("'").replace('\\ ', ' ')   # dragged-in paths come quoted or with escaped spaces
    return os.path.expanduser(s)


def run(cmd, log, env=None, cwd=None, on_line=None, ok=(), fatal=True):
    """Run a subprocess with all its output written to log (the console shows the stage line instead: the shader build alone emits tens of thousands of compiler warnings);
    stop on a non-zero exit not in ok, printing the log's last lines. on_line: called with every output line (build_ipa.sh's own step lines move its stages on).
    fatal False: such an exit only prints those lines and returns its code (the caller ends the stage and goes on without what the command makes).
    The command and everything it starts run in a process group of their own (proc_group): an interrupt, a SIGTERM (cli) or an error here (a log that cannot be written)
    stops the whole group, not only the command; a process of the group still running proc_group.DRAIN s after the command's own exit is stopped, and the step fails
    as for an exit code (what it writes may be incomplete; the code is 1 when the command's own was 0)"""
    cmd = [str(c) for c in cmd]
    log.parent.mkdir(parents=True, exist_ok=True)
    tail = collections.deque(maxlen=40)
    with open(log, 'w') as f, proc_group.Group(cmd, env=env, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as g:
        for line in g.lines():
            f.write(line); tail.append(line)
            if on_line:
                try: on_line(line.rstrip('\n'))
                except Exception: pass   # progress never stops the build (an interrupt raised in it does)
        rc = g.finish()
    bad = rc and rc not in ok
    if bad or g.stragglers:
        tool = Path(cmd[1] if cmd[0] in (sys.executable, 'bash') else cmd[0]).name
        why = f'{tool} exit code {rc}' if bad else f'{tool} exited, but {proc_group.describe(g.stragglers)} still ran {g.drain:g} s later and was stopped: what it writes may be incomplete'
        if fatal: PROG.end(ok=False)
        PROG.say(f'---- last lines of {log} ----\n' + ''.join(tail).rstrip('\n'))
        if not fatal:
            if not bad: PROG.say(f'[RED] {why}')
            return rc if bad else 1
        raise BuildError(f'{why} (full output: {log})')
    return 0


def build_id(nso):
    with open(nso, 'rb') as f:
        f.seek(0x40); return f.read(16).hex()


def _gone(func, path, exc):   # shutil.rmtree's onexc hook (Python 3.12+, the script's floor)
    if not (isinstance(exc, OSError) and exc.errno == errno.ENOENT): raise exc   # anything but "already gone" is a real failure


OBSOLETE = 'obsolete'   # <build folder>/obsolete: what a build or a run of the game no longer uses, in one folder to delete (retire, empty_obsolete)
STAMP = re.compile(r'\d{4}-\d{2}-\d{2} \d{6}')   # the start of the build or run that retired an entry, as its folder there is named: <date> <HHMMSS> <what>
BUILD_STARTED = None   # this build's start, so named (cli)
BUILD_FOLDERS = set()   # the build folders this build used (main), whose obsolete folders it empties once it succeeds


def obsolete_stamp(): return time.strftime('%Y-%m-%d %H%M%S')


def retire(work, p):
    """p, under the build folder work, no longer used: moved into work/obsolete/<this build's start> build/ at its place in the build folder (a rename, at once however large), so that
    what a build left behind is one folder to look at or delete; the next successful build empties it (empty_obsolete). On another volume (a move would be a copy) it is deleted"""
    p = Path(p); rel = p.relative_to(work) if p.is_relative_to(work) else Path(p.name)
    dest = work / OBSOLETE / f'{BUILD_STARTED or obsolete_stamp()} build' / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists() or dest.is_symlink(): rmtree(dest)
    try: os.rename(p, dest)
    except OSError as e:
        if e.errno != errno.EXDEV: raise
        rmtree(p)


def empty_obsolete(work):
    """After a successful build: the obsolete folder's entries of earlier builds and runs go (those this build retired stay until the next one, so the previous chain's files can still be
    taken back), and one line says what is left. A run of the game retires what its pipeline archive no longer uses there too (DM_OBSOLETE, mac_run)"""
    root = work / OBSOLETE
    if not root.is_dir(): return
    for e in list(root.iterdir()):
        m = STAMP.match(e.name)
        if m and BUILD_STARTED and m.group(0) >= BUILD_STARTED: continue
        try: rmtree(e)
        except OSError as x: say(f'[RED] could not remove {e}: {x}')
    size = tree_size(root)[1]
    if size: say(f'no longer used: {amount(size, "B")} in {root}, removed after the next successful build (deleting the folder now costs nothing)')
    else:
        with contextlib.suppress(OSError): root.rmdir()


def rmtree(p):
    """Make p gone. An entry that vanishes between the listing and its unlink is the goal reached, not an error: on an exFAT / FAT drive macOS keeps each AppleDouble `._x` beside `x`
    and drops it when `x` is deleted, so the walk's later unlink of `._x` raised FileNotFoundError and left the folder half deleted"""
    if p.is_symlink() or p.is_file(): p.unlink()
    elif p.exists(): shutil.rmtree(p, onexc=_gone)   # Python 3.13 and later pass these by themselves


NX_EXTRACT = 'dm/tools/nx_extract_bin/nx_extract'   # the committed native executable (dm/tools/native_tools.sh), built from dm/tools/nx_extract
FIRST_START_S = 300   # macOS Gatekeeper / XProtect first-launch scanning on a freshly copied native executable can exceed 60 s before execve returns


def nx_extract_source_sha(repo):   # the same convention as nx_extract --source-sha: the sha256 of Program.cs and nx_extract.csproj, in that order, first 16 digits
    return hashlib.sha256(b''.join((repo / 'dm/tools/nx_extract' / f).read_bytes() for f in ('Program.cs', 'nx_extract.csproj'))).hexdigest()[:16]


def extraction_key(repo, what, packages, *rest):
    """The key of an output nx_extract wrote (extract, extract_html, extract_aoc): what it is, nx_extract's identity (its source sha, which find_nx_extract checked the executable
    carries), each package's name, size and time, and the rest (its options). A stage that reused its output only because the output existed kept what an older nx_extract or another
    copy of the game had written: Super Smash Bros. Ultimate 13.0.5's offline pages, 1,641 of their 2,798 files left out before a5c7234e, stayed in every later build (PR #1545), and an
    image packed with --allow-damaged stayed after a good copy of the same file replaced the damaged one. A copy has the same name and size, so the time counts"""
    return fingerprint(what, nx_extract_source_sha(repo), [(p.name, st.st_size, st.st_mtime_ns) for p in packages if p for st in (p.stat(),)], *rest)


def find_nx_extract(repo, env):
    """The committed nx_extract, a native executable (no .NET needed, GitHub issue #1853), once it has shown that it runs and that it was built from the in-repo source: after an edit
    to Program.cs the old executable would extract with the old code"""
    nx = repo / NX_EXTRACT
    try: r = subprocess.run([str(nx), '--source-sha'], capture_output=True, text=True, env=env, timeout=FIRST_START_S, errors='replace')
    except (OSError, subprocess.SubprocessError) as e: raise BuildError(f'nx_extract does not start ({e}): {nx}') from e
    got, want = r.stdout.strip(), nx_extract_source_sha(repo)
    if r.returncode or not got: raise BuildError(f'nx_extract does not run ({(r.stderr.strip().splitlines() or [f"exit code {r.returncode}"])[0]}): {nx}')
    if got != want: raise BuildError(f'nx_extract was not built from the in-repo source (embedded {got} / in repo {want}): rebuild it with dm/tools/native_tools.sh nx_extract')
    return nx


def swap_in(tmp, dst):
    """Publish the finished output tmp (a sibling of dst, so the same volume) as dst. dst is always the whole old output, the whole new one, or absent; never half deleted, which a
    reuse check could take for a finished output: the old one is renamed aside first (<dst>.old.partial: as every unfinished folder, a name the build ignores), the new one renamed in,
    and only then the old one deleted. Recoverable, not atomic: two renames. What stops it before the new one is in (a failure, an interrupt or SIGTERM, also between the two
    renames) puts the old one back, judged by what is on the disk rather than by which step ran; if that rename fails too, BuildError says where the old output is kept. An aside
    folder an earlier run left is put back when nothing is in place (a hard kill between the renames: the old output, whole) and deleted only when the new output went in (the old
    one's remains, cut short while being deleted)"""
    old = dst.with_name(dst.name + '.old.partial')
    here, aside = (lambda: dst.is_symlink() or dst.exists()), (lambda: old.is_symlink() or old.exists())
    if aside():
        if here(): rmtree(old)
        else: old.rename(dst)
    if not here(): tmp.rename(dst); return
    try:
        dst.rename(old)
        tmp.rename(dst)
    except BaseException as e:
        if aside() and not here():
            try: old.rename(dst)
            except OSError as back: raise BuildError(f'publishing {dst} failed ({e!r}), and the old output could not be put back ({back}): it is kept in {old}') from e
        raise
    rmtree(old)


def free_gb(p): return vol_space.free_bytes(p) / 2**30


def tool_env(environ=os.environ):
    """The environment the build's tools run in: the caller's PATH first, so the tools it selects (a venv's python3, mise's zstd) are the ones that run,
    then TOOL_PATHS for the tools it lacks (a GUI app such as Spyder gets only the system PATH, or none). Cloud saves are off (run_saves.cloud_off): the build's host runs
    (captures, checks, the prebuild) play on scratch saves, and one inherited from the shell would pull the player's cloud save into them and send theirs over it."""
    return run_saves.cloud_off(dict(environ, PATH=os.pathsep.join([environ.get('PATH') or '/usr/bin:/bin:/usr/sbin:/sbin'] + TOOL_PATHS)))


# ---- NSP identification ----
def is_package(path):   # what nx_extract's OpenNsp opens: an XCI / XCZ by the card header's magic at 0x100, else a PFS0 (NSP, NSZ)
    with open(path, 'rb') as f: h = f.read(0x104)
    return h[:4] == b'PFS0' or h[0x100:] == b'HEAD'


KEYS_RED = r'^\[RED\] (.*prod\.keys has no .*|.*no title key for rights ID .*)$'   # nx_extract's line for keys that cannot open a package (exit code 6)


@contextlib.contextmanager
def package_reader(repo, keys, env):
    """Yield a reader of the packages under the keys, with a temporary folder for its logs (the work folder is named after the title ID, which is what is being looked for):
    reader.contents(paths) and reader.check_keys(fam)"""
    with tempfile.TemporaryDirectory(prefix='title_probe_') as t:
        work, nx = Path(t), []
        class Reader:
            @staticmethod
            def contents(paths):
                """Every package's content metas in one run (`nx_extract <keys> --contents <package>...`): {path: [(type, title ID, version)]}, or {path: why} for a package that cannot
                be read or holds none. A package's title ID and version are what its content metas say, never its file name. Keys that cannot open the meta NCAs stop here, with
                nx_extract's line; any other failure of the run stops with its output"""
                paths = list(paths)
                if not paths: return {}
                if not nx: nx.append(find_nx_extract(repo, env))
                log = work / 'logs/contents.log'
                try: run([nx[0], keys, '--contents', *paths], log, env=env, ok=(5,))
                except BuildError as e:
                    text = log.read_text(errors='replace') if log.exists() else ''
                    m = re.search(KEYS_RED, text, re.M)
                    if m: raise BuildError(m.group(1)) from e
                    tail = '\n'.join(text.splitlines()[-20:])
                    raise BuildError(f'the packages\' content metas could not be read ({e}):\n{tail}') from e
                out, cur = {}, None
                for line in log.read_text(errors='replace').splitlines():
                    if m := re.match(r'package (\d+) ', line): cur = paths[int(m[1])]; out[cur] = []
                    elif cur is not None and (m := re.match(r'content (\w+) ([0-9a-f]{16}) (\d+)$', line)): out[cur].append((m[1], int(m[2], 16), int(m[3])))
                    elif cur is not None and line.startswith('[RED] '): out[cur] = line.split(': ', 1)[-1]
                if len(out) != len(paths): raise BuildError(f'nx_extract --contents listed {len(out)} of {len(paths)} packages')
                return out

            @staticmethod
            def check_keys(fam):
                """Stop when the keys cannot open the game's packages (`nx_extract <keys> --keys <package>...`: every NCA's header, an NSZ's too), before nsz -D, the survey and the
                extraction, which need the same keys and would stop minutes later. Keys older than the game lack its master key: the message names that key and the firmware it came with.
                Any other failure of the check is left to those steps, which report it themselves"""
                if not nx: nx.append(find_nx_extract(repo, env))
                log = work / 'logs/keys.log'
                paths = list(dict.fromkeys([fam['base'], *(p for _, p in fam['updates']), *(p for _, _, p in fam['dlc'])]))   # a merged package is the base game, the update and DLC: checked once
                try: run([nx[0], keys, '--keys', *paths], log, env=env, ok=(6,))
                except BuildError: return
                m = re.search(KEYS_RED, log.read_text(errors='replace'), re.M)
                if m: raise BuildError(m.group(1))
        yield Reader


def name_version(path):   # the [v<N>] tag of a file name: only checked against the version the package's content meta gives (scan_nsps)
    m = re.search(r'\[v(\d+)\]', path.name)
    return int(m.group(1)) if m else None


COMPRESSED = {'.nsz': '.nsp', '.xcz': '.xci'}   # nsz's compressed NSP / XCI and what nsz -D makes of them
PACKAGE_SUFFIXES = ('.nsp', '.xci', '.nsz', '.xcz')


def files_with_suffix(folder, *suffixes):
    """The files of folder whose extension is one of suffixes in any letter case (`Game [id].NSP` from a download or a card dump): Path.glob('*.nsp') compares case-sensitively on every
    POSIX system, a case-insensitive Mac volume included. An AppleDouble file does not count: on an exFAT / FAT drive macOS keeps a file's extended attributes (a download's quarantine
    flag) in `._<name>`, one beside each game file"""
    return sorted(p for p in folder.iterdir() if p.suffix.lower() in suffixes and not p.name.startswith('._') and p.is_file())


def extract_flags(app):   # nx_extract's options shared by its extraction calls: the application to read (--app), the program of a multi-program application and a damaged NSP.
    # With PROGRAM_INDEX, app is that program's title ID (set in main): its application is app - PROGRAM_INDEX, whose one Application content meta lists every program's NCAs
    return (['--app', f'{app - PROGRAM_INDEX:016x}'] + ([f'--program={app:016x}'] if PROGRAM_INDEX else [])
            + (['--allow-damaged'] if ALLOW_DAMAGED else []))


def parse_program_list(text, app):
    """Other programs of application app from `nx_extract --list` output: {index: {'tid': tid, 'in_base': bool, 'in_update': bool}} for every Program NCA with tid != app and (tid & ~0xFFF) == app."""
    out = {}
    for line in text.splitlines():
        m = re.match(r'^(base|update) Program ([0-9a-fA-F]{16})$', line.strip())
        if not m: continue
        where, tid = m.group(1), int(m.group(2), 16)
        if tid == app or (tid & ~0xFFF) != app: continue
        idx = tid - app
        entry = out.setdefault(idx, {'tid': tid, 'in_base': False, 'in_update': False})
        entry['in_base' if where == 'base' else 'in_update'] = True
    return dict(sorted(out.items()))


def list_nsp_programs(nx, keys, base, upd, app, log, env):
    """Program NCAs besides program 0 in base (and upd when given) for application app via `nx_extract --list` (headers only; no extraction)."""
    run([nx, keys, base, upd or '-', '-', '--app', f'{app:016x}', '--list'], log, env=env)
    return parse_program_list(log.read_text(errors='replace'), app)


def discover_sibling_programs(fam, app, base, upd, nx, keys, log, env, *, repo=None, cache_dir=None, nsz=None):
    """Sibling programs (index > 0) of multi-program application app in fam: {index: {'tid', 'in_base', 'in_update'}}. Empty for single-program packages, dumps, existing builds, and Switch 2 Edition NUPs.
    When repo and cache_dir are given, the result is kept in cache_dir/programs.key while nx_extract and the source packages are unchanged, so warm rebuilds of provisional NSZ builds never decompress."""
    if fam.get('dump') or fam.get('extracted'): return {}
    if fam.get('nup'):
        n = fam['nup']
        if not getattr(n, 'multi_program', False): return {}
        return {idx: {'tid': pid, 'in_base': sbase is not None, 'in_update': bool(svers)}
                for idx, (pid, sbase, svers) in sorted(n.siblings.items()) if idx > 0}
    memo, key = None, None
    if repo is not None and cache_dir is not None:
        memo = Path(cache_dir) / 'programs.key'
        try: key = extraction_key(repo, 'programs', (base, upd), f'{app:016x}')
        except OSError: key = None
        if key is not None:
            try:
                k, _, text = memo.read_text().partition('\n')
                if k == key: return {int(i): v for i, v in json.loads(text).items()}
            except (OSError, ValueError, TypeError, AttributeError): pass
    b, u = nsz.ensure(base, upd, logs=Path(log).parent) if nsz is not None else (base, upd)
    out = list_nsp_programs(nx, keys, b, u, app, log, env)
    if memo is not None and key is not None:
        with contextlib.suppress(OSError):
            atomic_text(memo, key + '\n' + json.dumps(out) + '\n')
    return out


def scan_nsps(nsp_dir, contents_of, want=None):
    """Group by game: {application title ID: {'base': path, 'base_version': N, 'updates': [(version, path)], 'dlc': [(title ID, version, path)]}}. Every package's title IDs and
    versions are those of its content metas, contents_of(paths) -> {path: [(type, title ID, version)] or why it has none} (package_reader), never its file name: a [v<N>] tag that says otherwise is
    reported and ignored (GitHub issue #1629). A merged package (several content metas: base game + update + DLC in one NSP, a cartridge dump with its update) counts as each of
    them: nx_extract takes the base game's, the update's or a DLC's NCAs from it by content meta type and title ID (--app). An NSZ / XCZ is listed as it is (its meta NCAs are not
    compressed) and converted on demand (NszDecompressor). want: the game to pack when the folder holds several (--title-id / TITLE_ID: a cartridge dump with two games,
    Super Mario Galaxy + Super Mario Galaxy 2)"""
    fams = {}
    def add(p, tid, version):
        low = tid & 0xFFF   # base …000, update …800, DLC = base + 0x1000 + index
        app = tid if low == 0 else tid & ~0xFFF if low == 0x800 else (tid & ~0xFFF) - 0x1000
        f = fams.setdefault(app, {'base': None, 'base_version': 0, 'updates': [], 'dlc': []})
        if low == 0: f['base'], f['base_version'] = p, version
        elif low == 0x800: f['updates'].append((version, p))
        else: f['dlc'].append((tid, version, p))
    packages, listing = [], files_with_suffix(nsp_dir, *PACKAGE_SUFFIXES)   # a base game may be a cartridge dump (.xci: Monster Hunter Rise); nx_extract reads its secure partition
    for p in listing:
        if p.stat().st_size == 0:   # an empty file left by an incomplete download (the Zelda BotW folder holds a 0-byte DLC NSP next to the complete (1).nsp)
            say(f'skipping an empty file: {p.name}'); continue
        if not is_package(p):   # a failed download saved under the game's name, a file cut off before its header: nx_extract would stop on it
            say(f'skipping {p.name}: neither an NSP (PFS0) nor an XCI (HEAD at 0x100)'); continue
        beside = next((q for q in listing if q.suffix.lower() == COMPRESSED.get(p.suffix.lower()) and q.stem.lower() == p.stem.lower()), None)   # from the listing: `Game.NSP` is beside `Game.nsz` on a case-sensitive volume too
        if beside: say(f'skipping {p.name}: {beside.name} is beside it'); continue
        packages.append(p)
    metas = contents_of(packages)
    kinds = {'Application': 'base game', 'Patch': 'update', 'AddOnContent': 'DLC'}
    for p in packages:
        m = metas.get(p, [])
        cs = [] if isinstance(m, str) else [(t, i, v) for t, i, v in m if t in kinds]
        if not cs:   # nx_extract could not read it (a damaged file), or it holds something else (a delta update): it cannot be packed either
            why = f'its content meta could not be read: {m}' if isinstance(m, str) else 'no base game, update or DLC content meta' + (f' ({", ".join(t for t, _, _ in m)})' if m else '')
            say(f'[RED] skipping {p.name}: {why}'); continue
        if len(cs) > 1: say(f'{p.name} holds several titles: ' + ', '.join(f'{kinds[t]} {i:016X} v{v}' for t, i, v in cs))
        elif (tag := name_version(p)) is not None and tag != cs[0][2]:
            say(f'{p.name}: its name says v{tag}, its content meta v{cs[0][2]}, which is the version it is taken for')
        for t, i, v in cs: add(p, i, v)
    if not fams: raise BuildError(f'no game package with a readable content meta in {nsp_dir}')
    games = ', '.join(f'{t:016X}' for t in fams)
    if want is not None and want not in fams: raise BuildError(f'no game {want:016X} (--title-id / TITLE_ID) in {nsp_dir}, which holds {games}')
    if want is None and len(fams) > 1: raise BuildError(f'more than one game in the folder: {games}; keep one game per folder, or name the one to pack with --title-id / TITLE_ID (a cartridge dump that holds two games)')
    app = want if want is not None else next(iter(fams))
    fam = fams[app]
    if fam['base'] is None: raise BuildError(f'no base game NSP found in {nsp_dir} (title ID {app:016X})')
    return app, fam


NSZ_MAIN = "import sys; sys.argv[0] = 'nsz'; from nsz import main; main()"   # the nsz tool of the Python running this file (Spyder does not have its bin folder on PATH)


NSZ_EXECUTABLES = ('nsz', 'nsz-cli-macos-arm64')   # a standalone nsz on PATH: an installed console script, or the macOS release binary


def nsz_command(env):
    """The nsz to run: the nsz package of the Python running this file, else a standalone nsz executable on the build's PATH that takes --keys (nsz 5.0 and later; a standalone
    nsz looks for its keys beside its own file, where this script cannot put them, and 4.6.1 has no --keys)"""
    if importlib.util.find_spec('nsz') is not None: return [sys.executable, '-c', NSZ_MAIN]
    failures = []
    for name in NSZ_EXECUTABLES:
        exe = shutil.which(name, path=env.get('PATH'))
        if not exe: continue
        exe = str(Path(exe).absolute())   # conversion runs in another cwd; PATH entries can be relative
        try: help_result = subprocess.run([exe, '--help'], capture_output=True, text=True, errors='replace', timeout=FIRST_START_S, env=env)
        except (OSError, subprocess.SubprocessError) as e:
            failures.append(f'{exe}: --help failed ({e})'); continue
        if help_result.returncode:
            failures.append(f'{exe}: --help exited {help_result.returncode}'); continue
        if '--keys' in help_result.stdout: return [exe]
        failures.append(f'{exe}: no --keys option (update to nsz 5.0 or later)')
    detail = f'; checked: {"; ".join(failures)}' if failures else ''
    raise BuildError(f'NSZ / XCZ files need the nsz tool in the current Python ({sys.executable}: pip install nsz) or an nsz 5.0 or later executable on PATH ({" or ".join(NSZ_EXECUTABLES)}){detail}')


def nsz_source(p, tmp):
    """The path of p to give nsz -D. nsz takes only a lowercase extension (anything else it skips and exits 0 with no output) and resolves a symlink before looking, so a name in capitals
    goes as a hard link with a lowercase extension in tmp, or as a copy where there can be none (another volume, exFAT). The limit is nsz's own, in its PathTools.isCompressedGame"""
    src = p.resolve()
    if p.suffix == p.suffix.lower(): return src
    (tmp / 'source').mkdir()
    lower = tmp / 'source' / (p.stem + p.suffix.lower())
    try: os.link(src, lower)
    except OSError: shutil.copyfile(src, lower)
    return lower.resolve()


def is_compressed_package(p):
    return p is not None and Path(p).suffix.lower() in COMPRESSED


class NszDecompressor:
    """On-demand NSZ / XCZ decompressor for one build run.
    Converts each compressed package at most once with nsz -D into a temporary folder under the build folder (<work>/nsp.partial/), reuses converted files across extraction stages
    and sibling programs in the same run, and deletes the temporary folder on close() (after extraction, or on error/exit). Output caches (extract.key, html.key, aoc.key) are keyed
    on the compressed source packages, so warm rebuilds never run nsz. nsz -D prints an NCA hash mismatch but goes on and exits 0: nx_extract's hash check catches a damaged file (ALLOW_DAMAGED)."""

    def __init__(self, work, keys, env):
        self.work = Path(work).absolute()
        self.keys = Path(keys)
        self.env = env
        self.conv = {}
        self._nsz = None
        self._keys_opt = []
        self._out = None
        self._created_parent = False

    def set_work(self, work):
        """Point at the resolved build folder before any conversion has run (e.g. after alias lookup selects g.id)."""
        if self._out is None:
            self.work = Path(work).absolute()

    def _convert(self, p, logs=None):
        src = Path(p)
        k = src.resolve()
        if k in self.conv and self.conv[k].is_file():
            return self.conv[k]
        if self._nsz is None:
            self._nsz = nsz_command(self.env)
            self._keys_opt = ['--keys', self.keys.resolve()] if self._nsz[0] != sys.executable else []   # a standalone nsz looks for keys beside itself, not in cwd: it takes them by --keys (nsz_command)
        if self._out is None:
            self._created_parent = not self.work.exists()
            self._out = self.work / 'nsp.partial'
            rmtree(self._out)
            self._out.mkdir(parents=True)
        dst = self._out / (src.stem + COMPRESSED[src.suffix.lower()])
        tmp = self._out / 'working'
        log = (Path(logs) if logs is not None else self.work / 'logs') / f'nsz_{src.stem}.log'
        rmtree(tmp); tmp.mkdir(parents=True)
        try:
            # nsz 4.6.1 loads keys.txt beside argv[0] at import time; with argv[0] = 'nsz' that is cwd. That release has no --keys option.
            try: (tmp / 'keys.txt').symlink_to(self.keys.resolve())
            except OSError: shutil.copyfile(self.keys, tmp / 'keys.txt')   # Windows without Developer Mode or filesystems without symlinks: a copy in the scratch folder, removed with it
            run([*self._nsz, *self._keys_opt, '-D', '-o', tmp, nsz_source(src, tmp)], log, env=self.env, cwd=tmp)
            if not (tmp / dst.name).is_file(): raise BuildError(f'nsz made no {dst.name} (full output: {log})')
            swap_in(tmp / dst.name, dst)
        finally:
            rmtree(tmp)
        self.conv[k] = dst
        return dst

    def ensure(self, *paths, logs=None):
        """Return each path in paths with any compressed NSZ / XCZ converted on demand (at most once per source file per run)."""
        todo = list(dict.fromkeys(
            Path(p) for p in paths
            if is_compressed_package(p) and not (Path(p).resolve() in self.conv and self.conv[Path(p).resolve()].is_file())
        ))
        if todo:
            own_stage = not isinstance(getattr(PROG, 'cur', None), types.SimpleNamespace)
            if own_stage:
                PROG.add(1); PROG.stage('decompress NSZ', done=0, total=len(todo))
            for i, p in enumerate(todo):
                if own_stage: PROG.set(done=i, step=p.name)
                else: PROG.set(step=f'decompressing {p.name}')
                self._convert(p, logs=logs)
            if own_stage:
                PROG.end(f'{len(todo)} converted')
        return tuple(self.conv[Path(p).resolve()] if is_compressed_package(p) else p for p in paths)

    def resolve(self, p, logs=None):
        return self.ensure(p, logs=logs)[0]

    def close(self):
        self.conv.clear()
        if self._out is not None:
            rmtree(self._out)
            if self._created_parent:
                with contextlib.suppress(OSError):
                    self.work.rmdir()
            self._out = None
            self._created_parent = False


def clean_legacy_nsp_dir(work, *, remove_partial=True):
    """Remove stale nsp.partial and any legacy <work>/nsp/ conversions kept by older builds (only files paired with a .key stamp and partial dirs)."""
    if remove_partial:
        rmtree(work / 'nsp.partial')
    legacy = work / 'nsp'
    if legacy.is_symlink() or not legacy.is_dir(): return
    for entry in list(legacy.iterdir()):
        if entry.name == 'partial' or entry.name.endswith('.old.partial'):
            rmtree(entry)
        elif entry.name.endswith(('.nsp.key', '.xci.key')) and entry.is_file():
            paired = entry.with_name(entry.name.removesuffix('.key'))
            if paired.is_file(): paired.unlink(missing_ok=True)
            entry.unlink(missing_ok=True)
    with contextlib.suppress(OSError):
        legacy.rmdir()


def vnum(ver):   # 'v655360' → 655360
    return int(ver[1:])


def nsp_versions(fam):
    """The versions the folder holds: {version: its update package, or None for the base game alone}, each by the version its content meta gives (scan_nsps). The base game is
    v<its own version>: v0 for most, v65536 for a base game the eShop serves at 1.1.0 (Castlevania: Belmont's Curse), which has the 1.1.0 builds. A NUP or a dump folder gives its
    updates' versions itself and its base game as v0; a NUP may have no base game"""
    out = {f'v{fam.get("base_version", 0)}': None} if fam['base'] is not None else {}
    for v, p in fam['updates']: out[f'v{v}'] = p
    return out


def input_version(have, requested):
    version = requested or max(have, key=vnum)
    if version not in have:
        raise BuildError(f"requested version {version} is not in the input folder; available: {', '.join(sorted(have, key=vnum))}")
    return version


def pick_nsps(fam, have, versions):
    """For each version to extract, (base game, update or None): the base game's own version (v0 for most) = the base game alone, v<N> = the base game + the update with version
    number N (nsp_versions). A NUP may have no base game: (None, update)"""
    if fam['base'] is not None: say(f'base: {fam["base"].name}' + (f' (v{fam["base_version"]})' if fam.get('base_version') else ''))
    out = {}
    for ver in versions:
        if ver not in have: raise BuildError(f'no NSP for update {ver} (the game profile needs these versions: {", ".join(versions)})')
        if have[ver]: say(f'extracted {ver}: {have[ver]}' if fam.get('extracted') else f'update {ver}: {have[ver].name}')
        out[ver] = (fam['base'], have[ver])
    return out


def extract_bytes(picks, clones):
    """What the extraction writes, estimated from the NSPs' sizes. Later versions clone the base game's RomFS when the base is extracted alone and the volume supports clones:
    then each NSP counts once (by path: two NSPs can have the same size). Otherwise every version is a full copy of the base game with its update.
    Compressed packages (NSZ / XCZ) also need temporary space for their decompressed copy during extraction."""
    uniq = {p for b, u in picks.values() for p in (b, u) if p}
    tmp = sum(p.stat().st_size for p in uniq if is_compressed_package(p))
    if clones and any(u is None for _, u in picks.values()): return sum(p.stat().st_size for p in uniq) + tmp
    return sum(b.stat().st_size + (u.stat().st_size if u and u != b else 0) for b, u in picks.values()) + tmp   # a merged package is both: counted once


def can_clone(d):   # whether this volume supports APFS clones (nx_extract uses them to save space; without them it writes full copies)
    a, b = d / '.clone_test', d / '.clone_test2'
    try:
        a.write_bytes(b'x'); rmtree(b)
        return ctypes.CDLL(None, use_errno=True).clonefile(str(a).encode(), str(b).encode(), 0) == 0
    finally:
        rmtree(a); rmtree(b)


# ---- Survey of a new game (when no game profile matches) ----
def same_build(nsp_dir, app, fam, keys, repo, env, skip=(), home=None, nsz=None):
    """A title ID no profile has may be a known build under another title ID (a regional release: Advance Wars 1+2: Re-Boot Camp's main 320a1774… under 0100300012FFF000 as well as
    0100300012F2A000, GitHub issue #114): main's build ID of the base game with its newest update, then of the base game alone, against every profile's build rows (game.py by_build).
    Only the code modules are extracted (a RomFS manifest, no game files written). skip: profile folders left out (own_profile_folders). Returns (profile, version, main build ID) or None"""
    import game as gamemod   # dm/games (main put it on the path)
    work = (nsp_dir.parent if fam.get('extracted') else (home or nsp_dir)) / f'{app:016X}_survey'; logs = work / 'logs'
    files = fam.get('nup') or fam.get('dump') or fam.get('extracted')   # a NUP's, dump's or existing build's code modules are read directly, not by nx_extract
    PROG.plan(1); PROG.stage('build ID lookup', step='reading the code modules')
    nx = None if files else find_nx_extract(repo, env)
    ups = sorted(fam['updates'], key=lambda u: u[0] or 0)
    targets = list(reversed(ups)) if fam.get('extracted') else ([ups[-1]] if ups else []) + ([(0, None)] if fam['base'] is not None else [])
    for v, upd in targets:
        PROG.set(step=f'main of {"the base game" if upd is None else "update v" + str(v)}')
        if fam.get('extracted'):
            assert upd is not None   # every target from scan_existing_build is a version folder
            main = upd / 'ExeFS/main'
        else:
            tmp = work / 'exefs.partial'; rmtree(tmp)
            if files: code_modules(fam, upd or fam['base'], tmp / 'ExeFS')
            else:
                try:
                    b, u = nsz.ensure(fam['base'], upd, logs=logs) if nsz is not None else (fam['base'], upd)
                    run([nx, keys, b, u or '-', tmp, '--manifest'] + extract_flags(app), logs / 'exefs.log',
                        ok=(4,) if upd is None else ())   # 4: the base alone has no readable main (sparse or the requested program ships only in an update)
                except BuildError:
                    # The base game alone is only a second guess: a base ExeFS that fails its hash check (Pokémon Violet Rev 4) is not used when an update supplies the code
                    if upd is not None or not ups: raise
                    say('[RED] the base game alone could not be read for the build ID lookup; the update supplies the code, so the survey goes on')
                    rmtree(tmp); continue
            main = tmp / 'ExeFS/main'
        bid = build_id(main) if main.exists() else None
        g = gamemod.by_build(bid, skip) if bid else None
        if not fam.get('extracted'): rmtree(tmp)
        if g:
            ver = next(ver for ver, b in g.builds().items() if b.get('main') == bid)
            PROG.end(f'main {bid} is game profile {g.id}\'s {ver}'); return g, ver, bid
    PROG.end('no profile registers its main build'); return None


def code_modules(fam, k, dst):   # the ExeFS of a NUP package or a dump's version folder into dst; nothing for a version folder with no code of its own
    if fam.get('dump'):
        if pack_dump.has_code(k): pack_dump.exefs(k / 'exefs', dst)
        return
    if k.exefs == pack_nup.NO_DIR: return
    try: pack_nup.exefs(k, dst)
    except pack_nup.Error as e: raise BuildError(str(e)) from e


def package_size(fam, k):   # (name, bytes) of a package for the survey report: an NSP file, a NUP package (its files' size), a dump's folder, or an existing build's version folder
    if fam.get('nup'): return k.name, k.nup.tree_bytes(k.root)
    if fam.get('dump'): return k.name, sum(tree_size(d)[1] for d in (k / 'exefs', k / 'romfs')) or tree_size(k)[1]
    if fam.get('extracted'): return k.name, (k / 'RomFS.img').stat().st_size + tree_size(k / 'ExeFS')[1]
    return k.name, k.stat().st_size


MANIFEST_HEAD = '# path\tbytes\tfirst 32 bytes (hex)\n'   # nx_extract --manifest's header
NON_SHADER_MAGICS = frozenset({'bfres', 'BNTX', 'BWAV', 'BFSAR', 'CRI USM', 'CRI UTF', 'Wwise pck', 'Wwise bnk', 'FMOD', 'PNG', 'RIFF', 'Ogg', 'NSO'})   # media / non-shader formats excluded from the zero-shader error's file table


def _md_cell(s):   # safe inside a Markdown `code` table cell: valid UTF-8, single line, no pipe or backtick
    return ''.join(c if 0x20 <= ord(c) != 0x7F and c not in '|`' else '.' for c in s.encode(errors='replace').decode())


def unknown_headers(files, most, known):
    """A Markdown table of the (path, size, first bytes) files whose header is not in known (a list of profile_guess.py) and whose name is not one the survey goes by: grouped by first four
    bytes and extension, the largest groups first, those after the first most in one last row; [] without any. The name and the first 16 bytes are the format tag a new shader reader starts
    from; no more of a file is shown"""
    groups, magics, names = {}, tuple(m for m, _ in known), (*pg.GL_FILES, '.nro', '.nrr')
    for path, size, head in files:
        ext = os.path.splitext(path)[1].lower()
        if not head or ext in names or head.startswith(magics): continue
        n, total, big = groups.get((head[:4], ext), (0, 0, (-1, '', b'')))
        groups[head[:4], ext] = n + 1, total + size, max(big, (size, path, head[:16]))
    rows = sorted(groups.values(), key=lambda g: (-g[1], g[2][1])); rest = rows[most:]
    L = ['| files | size | largest file | first 16 bytes | as text |', '|---|---|---|---|---|'] if rows else []
    for n, total, (_, path, head) in rows[:most]:
        text = ''.join(chr(c) if 0x20 <= c < 0x7F and c not in b'|`' else '.' for c in head)
        L.append(f'| {n:,} | {amount(total, "B")} | `{_md_cell(path)}` | `{head.hex(" ", -4)}` | `{text}` |')
    if rest: L.append(f'| {sum(g[0] for g in rest):,} | {amount(sum(g[1] for g in rest), "B")} | in {len(rest):,} smaller groups | | |')
    return L


def survey_extracted(src, out):
    """An existing build's version folder (extract/v*/) as survey_nup leaves a NUP package's, reading ExeFS and RomFS.img in place. Returns the files listed"""
    out.mkdir(parents=True)
    shutil.copytree(src / 'ExeFS', out / 'ExeFS')
    rows, seen = [], set()
    def walk(rom, scope=''):
        with rfs.reuse_descriptors([rom]):
            for p, size, head in pg.romfs_files(rom):
                if p in seen: continue
                seen.add(p)
                rows.append(f'{p}\t{size}\t{head.hex()}' + (f'\t{scope}\n' if scope else '\n'))
                if p.lower().endswith('.nro'):
                    o = out / 'romfs_nro' / p.lstrip('/'); o.parent.mkdir(parents=True, exist_ok=True)
                    with rfs.open(rom / p.lstrip('/'), 'rb') as f: o.write_bytes(f.read())
    walk(rfs.source(src))
    progs = src / pack_nup.PROGRAMS
    if progs.is_dir():
        for img in files_with_suffix(progs, '.img'):
            walk(rfs.Path(img), f'program:{img.stem}')
    for name in ('control.nacp', 'icon.jpg'):
        if (src / name).is_file(): shutil.copyfile(src / name, out / name)
    (out / 'romfs_manifest.tsv').write_text(MANIFEST_HEAD + ''.join(rows))
    return len(rows)


def survey_dump(src, out, under=None, siblings=None):
    """A dump's version folder as survey_nup leaves a NUP package's, including extracted Control metadata and any layered or sibling RomFS when present. Returns the files listed"""
    if not pack_dump.is_version(src): raise BuildError(f'{src}: no exefs/main.npdm and romfs')
    out.mkdir(parents=True)
    pack_dump.exefs(src / 'exefs', out / 'ExeFS')
    rows, seen = [], set()
    def add_root(root, scope=''):
        for p, size, head in pg.romfs_files(root):
            if p in seen: continue
            seen.add(p); rows.append(f'{p}\t{size}\t{head.hex()}' + (f'\t{scope}\n' if scope else '\n'))
            if p.lower().endswith('.nro'):
                o = out / 'romfs_nro' / p.lstrip('/'); o.parent.mkdir(parents=True, exist_ok=True)
                pack_dump.clone(root / p.lstrip('/'), o)
    add_root(src / 'romfs')
    if under is not None: add_root(under)
    for idx, sdir in sorted((siblings or {}).items()): add_root(sdir, f'program:{idx}')
    pack_dump.copy_control(src, out)
    (out / 'romfs_manifest.tsv').write_text(MANIFEST_HEAD + ''.join(rows))
    return len(rows)


def survey_nup(n, k, base, out):
    """A NUP package's files as nx_extract --manifest leaves an NSP's for the survey, without writing the RomFS: out/ExeFS, out/romfs_manifest.tsv (path, size and first 32 bytes of every
    RomFS file, then the other programs' files it lacks, tagged program:<index> in an optional fourth column so romfs_marker stays in the packed program's own RomFS), out/romfs_nro (the NRO
    modules, whole: their imports decide the graphics API and the modules) and the package's control data, else its base game's. Returns the files listed"""
    try:
        pack_nup.require_code(k)
        out.mkdir(parents=True)
        pack_nup.exefs(k, out / 'ExeFS')
    except pack_nup.Error as e: raise BuildError(str(e)) from e
    rows, seen = [], set()
    def walk(ks, scope=''):
        for p, (c, i) in pack_nup.files(pack_nup.tree(ks), b'/'):
            p = os.fsdecode(p)
            if p in seen: continue   # a path the program's own RomFS has
            seen.add(p); rows.append(f'{p}\t{c.files[i][1]}\t{c.head(i).hex()}' + (f'\t{scope}\n' if scope else '\n'))
            if p.lower().endswith('.nro'):
                o = out / 'romfs_nro' / p.lstrip('/'); o.parent.mkdir(parents=True, exist_ok=True)
                with open(o, 'wb') as f: c.copy(i, f)
    try:
        walk(pack_nup.romfs_of(k, base))
        for idx, ks in pack_nup.sibling_romfs(n, k).items(): walk(ks, f'program:{idx}')   # then the other programs' RomFS, which this one mounts by program index (a Switch 2 Edition's game data is its Switch 1 program's)
        pack_nup.control(k, out, pack_nup.app_package(n) if base is None else base, say=say)   # what an update lacks, from its base game (or the metadata record)
    except pack_nup.Error as e: raise BuildError(str(e)) from e
    (out / 'romfs_manifest.tsv').write_text(MANIFEST_HEAD + ''.join(rows))
    return len(rows)


def check_aarch64(exefs, what, hint=''):   # main.npdm's 64-bit instruction flag (pg.aarch64): a clear one means A32 code and 32-bit dynamic tables, which the survey and the rewriter cannot read (LNPANDY/NX2Apple#116)
    if pg.aarch64(Path(exefs) / 'main.npdm'): return
    raise Arm32Error(f'{what} is a 32-bit ARM program (main.npdm: the 64-bit instruction flag is clear): '
                     f'Apple silicon cannot run 32-bit ARM code, and this repository runs a game\'s own AArch64 code, so it cannot be ported{hint}')


def check_versions_aarch64(dirs, logs, g, name):   # every extracted version of a game that has a profile; names the version and the registered ones that can be packed instead
    if getattr(g, 'get', lambda *_: '')('arch', '') == '32': return   # 32-bit ARM profile (AOT translated via arm32_xlate)
    for ver, d in dirs.items():
        xlog = logs / f'extract_{ver}.log'
        dv = re.search(r'display version ([^\r\n]+)', xlog.read_text(errors='replace')) if xlog.is_file() else None
        other = [f'{v} {b["display"]}' for v, b in g.builds().items() if v != ver]
        check_aarch64(d / 'ExeFS', f'{name} {ver}{f" ({dv.group(1).strip()})" if dv else ""}',
                      f'; game profile {g.id} registers {", ".join(other)}: pack {"that version" if len(other) == 1 else "one of those versions"} (-p / PACKAGE) with its update in the folder' if other else '')


def survey(nsp_dir, app, fam, keys, repo, py, env, home=None, nsz=None, requested=None):
    have = nsp_versions(fam)
    version = input_version(have, requested)
    upd = have[version]
    nup, dump, existing = fam.get('nup'), fam.get('dump'), fam.get('extracted')
    work = (nsp_dir.parent if existing else (home or nsp_dir)) / f'{app:016X}_survey'; logs, ex = work / 'logs', work / 'extract'
    say(f'no game profile for {app:016X}: surveying first')
    files = nup or dump or existing   # read the selected version's files directly, without nx_extract
    PROG.plan(3)   # the manifest, the code modules (reading them, then the rewrite-site census), the imports
    if not files: nx = find_nx_extract(repo, env)
    tmp = work / 'extract.partial'; rmtree(tmp)
    def listed():   # files in the manifest so far
        try: return {'done': (tmp / 'romfs_manifest.tsv').read_bytes().count(b'\n'), 'unit': 'files'}
        except OSError: return None
    PROG.stage('survey: RomFS manifest', poll=None if files else listed)
    say(f'extracting the code modules and a RomFS manifest (no game files written) → {ex}')
    if files:
        n = (survey_nup(nup, upd or fam['base'], fam['base'], tmp) if nup else
             survey_extracted(upd or fam['base'], tmp) if existing else
             survey_dump(upd or fam['base'], tmp, under=fam.get('under'), siblings=fam.get('sibling_romfs')))
        say(f'  {n:,} RomFS files listed')
    else:
        b, u = nsz.ensure(fam['base'], upd, logs=logs) if nsz is not None else (fam['base'], upd)
        run([nx, keys, b, u or '-', tmp, '--manifest'] + extract_flags(app), logs / 'extract.log')
    swap_in(tmp, ex)
    PROG.stage('survey: code modules', step='reading')
    dv = nacp.display_version(ex / 'control.nacp')
    if not dv:
        if nup: dv = pack_nup.display_label(upd or fam['base'])
        elif not files:
            m = re.search(r'display version ([^\r\n]+)', (logs / 'extract.log').read_text(errors='replace'))
            dv = m.group(1).strip() if m else ''
    title = nacp.name(ex / 'control.nacp') or (nsp_dir.name if dump else '')
    check_aarch64(ex / 'ExeFS', f'{title or "?"} ({app:016X})')
    F = pg.facts_of(ex / 'ExeFS', ex / 'romfs_manifest.tsv'); mods, rom = F['mods'], F['romfs']   # dm/games/profile_guess.py: what the code modules and the RomFS show
    R = [f'# Survey: {title or "?"} ({app:016X})', '', f'- display version: {dv or "?"}']
    used = ' (used for this survey)'
    if fam['base'] is not None:
        name, b = package_size(fam, fam['base'])
        R.append(f'- base: `{name}` ({b / 2**30:.2f} GB){used if upd is None else ""}')
    else:
        R.append('- base: none (the update is the whole game)')
    for v, p in sorted(fam['updates'], key=lambda u: u[0] or 0):
        name, b = package_size(fam, p)
        R.append(f'- update: `{name}` (v{v}, {b / 2**30:.2f} GB){used if p is upd and v == vnum(version) else ""}')
    for _, _, p in fam['dlc']:
        name, b = package_size(fam, p)
        gb = b / 2**30
        R.append(f'- DLC: `{name}` ({gb * 2**20:.0f} KB{", licence only, no content" if gb < 1 / 1024 else ""})')

    # Code modules
    R += ['', '## Code modules', '', '| module | what | build ID | text / ro / data (MB) | bss (MB) |', '|---|---|---|---|---|']
    R += [f'| {n} | {m["kind"]} | `{m["bid"]}` | ' + ' / '.join(f'{z / 2**20:.1f}' for z in m['sizes']) + f' | {m["bss"] / 2**20:.1f} |' for n, m in mods.items()]
    if F['program'] is not None: R.append(f'\n- main.npdm program ID: `{F["program"]:016X}`')
    if (ex / 'ExeFS/main.npdm').exists(): R.append(f'- system resource: {F["sysres"] / 2**20:.0f} MB')
    R.append(f'- SDK: {", ".join(sorted(F["sdkver"])) or "?"} (Mario: 16_2_0 / 16_2_12)')
    R.append('- SDK components: ' + (', '.join(sorted(F['comps'])) or '—'))
    if F['unity']: R.append('- Unity: ' + ', '.join(sorted(F['unity'])))
    R.append('- engine and API markers: ' + ('; '.join(f'{k} ({", ".join(v)})' for k, v in F['markers'].items()) or '—'))
    extra = [n for n in mods if n not in ('main', 'sdk', 'rtld')]

    # RomFS manifest
    R += ['', f'## RomFS: {rom["n"]} files, {rom["bytes"] / 2**30:.2f} GB', '', '| top level | files | GB |', '|---|---|---|']
    R += [f'| {t} | {n} | {rom["topb"][t] / 2**30:.2f} |' for t, n in rom['tops'].most_common(20)]
    R += ['', '| header magic | files | GB |', '|---|---|---|'] + [f'| {m} | {n} | {rom["magb"][m] / 2**30:.2f} |' for m, n in rom['mags'].most_common()]
    if unknown := unknown_headers(pg.romfs_files(ex / 'romfs_manifest.tsv'), 15, pg.MAGICS):
        R += ['', 'Files with any other header, by first four bytes and extension, the largest groups first (shader_split.py reads some of these formats too, Unreal paks and Telltale archives among them):', ''] + unknown
    R += ['', 'extensions: ' + ', '.join(f'`{e}` {n}' for e, n in rom['exts'].most_common(20))]

    # Rewrite-site census and SDK surface
    R += ['', '## Rewrite-site census (insn_census.py)', '', '```']
    census = [ex / 'ExeFS' / n for n in mods if n != 'rtld']   # rtld is replaced by the host
    for i, m in enumerate(census):
        PROG.set(step=f'rewrite sites in {m.name}', done=i, total=len(census), unit='modules')
        run([py, repo / 'dm/tools/insn_census.py', m], logs / f'census_{m.name}.log', env=env)
        R += (logs / f'census_{m.name}.log').read_text(errors='replace').rstrip().splitlines()
    R += ['```', '', '## Imports vs host hooks (nso_syms.py)', '', '```']
    PROG.stage('survey: imports vs host hooks')
    run([py, repo / 'dm/tools/nso_syms.py', repo / 'dm/host', '-', ex / 'ExeFS'], logs / 'nso_syms.log', env=env)
    PROG.end()
    R += (logs / 'nso_syms.log').read_text(errors='replace').rstrip().splitlines() + ['```']

    # What it means for a port
    G = pg.guess(F)   # the provisional profile's keys (write_profile writes the same)
    keep = G['modules'][0].split()   # how the build will get the shaders (decided again from the extraction at build time; the survey has only a RomFS manifest, so Unreal paks are guessed from main's markers)
    nros = {p.name: p for p in sorted((ex / 'romfs_nro').rglob('*.nro')) if not p.name.startswith('._') and p.is_file()}   # skip AppleDouble sidecars and .nro folders (The Binding of Isaac: Afterbirth+). The manifest pass writes the NROs (their imports decide the API and the modules: Portal 2's main is SDL with EGL, its Source engine NROs draw with NVN)
    nro_add = pg.nro_modules(ex / 'ExeFS', nros, keep) if nros else {}
    S = pg.shader_sources(mods['main']['imports'], F['glsl_src'], [m for m in sorted({*keep, *nro_add}, key=pg.load_order) if 'glslcCompile' in mods[m]['exports']],
                          rom['mags']['SPIR-V'] + rom['mags']['FSL shader'] + rom['mags']['RenderDragon material'],
                          rom['exts'].get('.pak', 0) if 'Unreal' in F.get('main_markers', set()) else 0, rom['mags']['Trinity pack'], gl_names=F.get('gl_names', 0),
                          gl_src=F.get('gl_src', 0), gl_files=sum(rom['exts'].get(e, 0) for e in pg.GL_FILES), oodle_pkz=rom['mags']['PlatinumGames PKZ'],   # the manifest has no name tables: every PKZ counts
                          nro_imports=frozenset(pg.romfs_nro_imports(ex / 'romfs_nro')), gl_fixed_calls=F.get('gl_fixed_calls', False), vk_named=F.get('named_vulkan', False))
    vulkan, gl = S['graphics'][0] == 'vulkan', S['graphics'][0] == 'gl'
    notes = []
    if not vulkan and not gl and 'nvnBootstrapLoader' not in mods['main']['imports']: notes.append('main imports neither nvnBootstrapLoader nor Vulkan functions nor OpenGL through EGL: the host implements only NVN, Vulkan and OpenGL')
    if vulkan: notes.append(f'{S["graphics"][1]}; the NVN shader steps are skipped' + (', and its shaders are captured by booting it on the Mac (no SPIR-V file in the RomFS)' if S['vk_capture'][0] else ''))
    if S['gl_fixed'][0]: notes.append(f'{S["graphics"][1]}; {S["gl_fixed"][1]}')
    elif gl: notes.append(f'{S["graphics"][1]}; gl_shaders.py translates GLSL from the RomFS and main'
                        + ('. The build checks extracted .vs / .fs files for standalone shaders before deciding whether to capture on the Mac' if S['gl_capture'][0] else ''))
    notes += [S[k][1] for k in ('glslc_capture',) if S[k][0]]
    if S['ue_decode'][0]:   # the manifest has no pak indexes, so both kinds are named; the build tells them apart by the footer's version and the index (uepak.py inline_shaders)
        notes.append(f'{rom["exts"].get(".pak", 0)} Unreal pak(s): version 11 paks keep the shaders compressed in shader code archives (Octopath Traveler 0), decoded by booting the game on the Mac; '
                     'legacy paks (version 4, DRAGON QUEST XI S) and version 11 paks without shader code archives (OCTOPATH TRAVELER II) keep them inline in the cooked packages, which the shader split reads file by file')
    if extra: notes.append('modules besides main / sdk: {}; the provisional profile loads {} (load order main, subsdk*, sdk)'.format(", ".join(f'{n} ({mods[n]["kind"]})' for n in extra), G["modules"][0])
                           + ('; the build adds {}: the NROs import from {}'.format(', '.join(nro_add), 'it' if len(nro_add) == 1 else 'them') if nro_add else ''))
    unity = rom['mags']['UnityFS'] or 'Unity IL2CPP' in F['markers']
    if unity:
        lines = {v: v.rsplit('.', 1)[0] for v in sorted(F['unity'])}   # 2018.4.31f1 is Unity 2018.4
        new = ', '.join(v for v, line in lines.items() if line not in pg.UNITY_READ)
        if lines and not new: seen = f'it has read Unity {", ".join(dict.fromkeys(lines.values()))} before'
        else: seen = (f'it has not read Unity {new} yet' if new else 'main names no Unity version') + f' (read so far: {", ".join(pg.UNITY_READ)}): check first that the bundles or unityfs.py (KNOWN_TREES) have a type tree for its Shader objects'
        notes.append(f'Unity: the shaders are Shader objects in UnityFS bundles, data.unity3d and the player\'s own serialized files (.assets), which shader_split.py reads through unityfs.py; {seen}')
    if F['glslc']: notes.append(f'main has {F["glslc"]} GLSLC compiler output magics (0x19866891): shader_split.py takes those that are whole outputs (13 Sentinels and the KTGL games compile their shaders into main; Unity\'s player has 11 of its own)')
    if rom['mags']['Trinity pack']: notes.append('Trinity packs (Game Freak, arc/data.trpfs with its index data.trpfd): the shaders are BNSH inside Oodle Mermaid streams; shader_split.py decodes them with the game\'s own OodleLZ_Decompress in the Mac host, which dm/host/hle_oodle.c finds by the library\'s name string')
    elif rom['mags']['PlatinumGames PKZ']: notes.append('PlatinumGames PKZ archives (pkzl; Bayonetta 3): DAT archives inside, compressed per entry (OodleKraken, ZStandard or None); the shaders are shader objects (VSO / PSO / CSO …) in DATs, which shader_split.py reads (pkz_entries, pg_shader), Oodle Kraken through the game\'s own streaming decoder in the Mac host (dm/host/hle_oodle.c)')
    elif rom['mags']['RE Engine PAK']: notes.append('RE Engine PAK archives (KPKA; Capcom: Monster Hunter Rise, Ghost Trick, PRAGMATA): file names only as hashes, entries zstd / deflate, PRAGMATA\'s large ones in a block table; the shaders are SDF definitions inside them, which kpka.py reads')
    elif rom['mags']['id Tech IDCL']: notes.append('id Tech .resources archives (IDCL version 12/13): the split checks the directory for render programs and decodes their compressed entries with the game\'s Oodle decoder')
    elif rom['mags']['MT Framework ARC']: notes.append('MT Framework ARC archives (Capcom, The Great Ace Attorney Chronicles): the shaders are in a shader package (SPK) inside one of them, which shader_split.py reads (mtarc_members, mtspk_shaders)')
    elif rom['mags']['Bezel Engine archive']: notes.append('NintendoWare Bezel Engine archives (.bea, magic SCNE; Big Brain Academy: Brain vs. Brain): every entry is a zstd frame, and the shaders are BNSH in their .bfsha entries, which shader_split.py reads (bea_members)')
    elif rom['mags']['CRI CPK'] and not F['glslc']: notes.append('CRI CPK archives (Bayonetta 2; Vanillaware\'s and Atlus\'s games keep their shaders elsewhere): files compressed one by one with CRILAYLA; shader_split.py decodes every entry (dm/gfx/tools/cpk.py, cpk_jobs) and scans it as a loose file (Bayonetta 2: BNSH files in PlatinumGames DAT archives)')
    elif rom['mags']['XNB'] and 'MonoGame' in F['markers']: notes.append('MonoGame (XNB content): the shaders are MonoGame effects (MGFX version 8, NVN control sections and code areas, or MonoGame 3.0\'s version 5, whole GLSLC outputs) in the XNB files EffectReader reads, in .mgfxo files and SpriteBatch\'s in main, which shader_split.py reads (mgfx_effect; Celeste, Bastion), a compressed XNB (MonoGame\'s LZX or LZ4, Stardew Valley) after decompressing it (xnb_decompress)')
    elif not (rom['mags']['BNSH'] or rom['mags']['BAHS']) and not unity and not S['ue_decode'][0] and not vulkan and not gl and not F['glslc']:   # no note above says where they are; a run-time GLSLC capture is no answer, it holds only some (9 of Three Houses' 1,364)
        notes.append('no BNSH / BAHS at the top level: the shaders are inside compressed or other containers or in main; shader_split.py checks its other archive readers and main, and they need locating only if the split finds none')
    major = {v.split('_')[0] for v in F['sdkver']}
    if not major: notes.append('no SDK version string found')
    elif major != {'16'}: notes.append(f'SDK {"/".join(sorted(major))}, not Mario\'s 16: NVN object sizes, API version and service layouts differ by SDK (the host was converted from D2R\'s SDK 12 to SDK 16 sizes); check them one by one per docs/reference/nvn-objects.md')
    if any(l.split()[:1] == ['nn::ro'] for l in R):
        nro, nrr = rom['exts']['.nro'], rom['exts']['.nrr']
        # NRR files register NROs by hash; with none loose the NROs are inside an archive (Super Smash Bros. Ultimate: 14 NRRs, 98 NROs in data.arc, whose exports main imports)
        notes.append(f'imports nn::ro (loads NRO modules at run time): the RomFS has {nro} .nro files and {nrr} .nrr files; registered NROs are collected and rewritten beside the other modules'
                     + (' (look inside archives for the registered modules)' if nrr and not nro else '') + ' and embedded in the iOS app (gen_embed.py)')
    if fam['dlc']: notes.append('DLC present: it is extracted into the IPA and the host reports the indices as owned and mounts them; check that the host hooks every aoc / fs add-on content call main imports')
    R += ['', '## What it means for a port', ''] + [f'- {n}' for n in notes or ['—']]
    R += ['', '## Provisional profile keys (dm/games/profile_guess.py)', '', 'What the game files decide; a game with virtual address memory that sets a heap gets a heap check on the Mac (scripts/build_ipa_from_nsp.py heap_check).', '', '```']
    R += [f'{k}\t{v}' + (f'\t# {why}' if why else '') for k, (v, why) in G.items()] + ['```']
    R += ['', 'Next steps: docs/agents (02 survey, 03 bring-up, symptoms.md for each failure).']
    (work / 'survey.md').write_text('\n'.join(R) + '\n')
    for n in notes: say(n)
    say(f'survey report: {work / "survey.md"}')
    return {'F': F, 'name': title, 'display': dv or '?', 'version': version}


# ---- Provisional profile (a game with no profile in dm/games) ----
def ipa_name(name, app):   # "The Legend of Zelda: Link's Awakening" → TheLegendOfZeldaLinksAwakening.ipa: ASCII words joined, apostrophes dropped; the title ID when nothing ASCII is left
    words = re.findall(r'[A-Za-z0-9]+', name.replace("'", '').replace('’', ''))
    words = [w.capitalize() if w.isupper() and len(w) > 1 else w[:1].upper() + w[1:] for w in words]
    return (''.join(words)[:48] or f'{app:016X}') + '.ipa'


EMPTY_TABLES = {   # the shader tables before (or, for a Vulkan game, instead of) a shader split: the profile inputs' digest (dmsh_chain.py inputs) and build_ipa.sh read them
    'shader_map.tsv': '# kind: evidence  provisional profile: filled by the shader split (a Vulkan game\'s SPIR-V shaders go through the Vulkan layer and leave it empty)\npackage\tindex\tstage\tdm_ctl_sha16\tsource\n',
    'shader_facts.tsv': '# Answer table for translation queries (generated by dm/gfx/tools/shader_split.py, do not edit): key <TAB> fact JSON. Provisional profile: filled by the shader split\n',
    'shader_pairs.tsv': '# kind: evidence  vertex / pixel shader pairs within BNSH variations (generated by dm/gfx/tools/shader_split.py, do not edit): vertex key <TAB> pixel key\n',
    'pso_manifest.tsv': '# Prewarm seed list (shipped in the app, next to shader_map.tsv). Rows: R<TAB>render pipeline key (pso_skey hex) / C<TAB>compute shader key / M<TAB>task shader key or -<TAB>native task / mesh pipeline key (pso_skey hex: the mesh shader in the vertex place) / G<TAB>vertex key<TAB>geometry key.\n'
                        '# Provisional profile: empty until recorded on the Mac (DM_PSO_MANIFEST=off DM_PSO_RECORD).\n'}


def work_dir(args):   # the build folder --work-dir / WORK_DIR names, used as given; None = the default, <title ID>_build in the NSP folder
    w = args.work_dir or WORK_DIR
    return Path(os.path.expanduser(w)).resolve() if w else None


def build_root(args):
    """The shared parent folder --build-root / BUILD_ROOT names (None when omitted or overridden by --work-dir / WORK_DIR, including an existing build folder used as input).
    The root must exist: a drive that is not connected leaves its /Volumes path missing, and the build folder is not made on the startup disk."""
    if work_dir(args): return None
    root = getattr(args, 'build_root', None) or BUILD_ROOT
    if not root: return None
    p = Path(os.path.expanduser(root)).resolve()
    if not p.is_dir(): raise BuildError(f'no such folder (--build-root / BUILD_ROOT): {p} (is its drive connected?)')
    return p


def out_target(args):
    """-o / OUT_IPA as (file, folder): a path ending in / or an existing folder that is not an .app names the folder the IPA (or app) goes into under its default name, and must
    exist (as --build-root); any other path (including a .app with a trailing / from shell completion) is the IPA or app itself. (None, None) without -o / OUT_IPA"""
    o = args.out or OUT_IPA
    if not o: return None, None
    p = Path(os.path.expanduser(o))
    if p.suffix.lower() != '.app' and (o.endswith(('/', os.sep)) or p.is_dir()):
        if not p.is_dir(): raise BuildError(f'no such folder (-o / OUT_IPA): {p} (is its drive connected?)')
        return None, p.resolve()
    return p.resolve(), None


def build_folder(args, nsp_dir, gid):
    """The build folder of the game profile gid: --work-dir / WORK_DIR as given, else <NSP folder or --build-root>/<gid>_build. A program packed with the application's first (in_programs, Super
    Mario 3D All-Stars' games) gets <work dir>/programs/<gid>_build under --work-dir, as it gets its own <gid>_build without: in the one folder each program's extract/<version>/RomFS.img
    replaced the one before, and the package took the last program's image for the first's ("missing RomFS marker", docs/reference/packing.md)"""
    work = work_dir(args)
    if not work: return (build_root(args) or nsp_dir) / f'{gid}_build'
    return work / 'programs' / f'{gid}_build' if getattr(args, 'in_programs', None) is not None else work


def _path_inside(child, parent):
    """Whether child resolves to parent or a path inside parent."""
    if child is None or parent is None: return False
    try:
        Path(child).resolve().relative_to(Path(parent).resolve())
        return True
    except (OSError, ValueError):
        return False


def _entry_present(path):
    """Whether path exists on disk, including as a broken symlink."""
    return path.exists() or path.is_symlink()


def cleanable_build_folder(work, *, explicit_work=None, existing=False, prepare_xcode=False, romfs_mode='bundle', raw_input=None, out_ipa=None):
    """Return work when a front end may safely delete it after the build, else None.
    Withheld for explicit --work-dir, existing-build inputs, Xcode projects (current or prior), separate RomFS builds
    (whose RomFS.img must stay for push_romfs.sh), inputs or outputs inside work, and workspaces with CLI Mac play data (<work>/run/)."""
    if explicit_work is not None or existing or prepare_xcode or romfs_mode == 'separate': return None
    w = Path(work)
    if _path_inside(raw_input, w) or _path_inside(out_ipa, w): return None
    if _entry_present(w / 'run') or _entry_present(w / 'xcode/DmIOS.xcodeproj'): return None
    return w


SCRATCH_PREFIX = 'nxnative-work-'   # task-owned subdirectories created inside a caller-provided WORK root


def sweep_scratch_work(root):
    """Remove stale task-owned scratch folders left in a caller-provided WORK root by dead builds.
    Only folders named SCRATCH_PREFIX* carrying a regular pid file whose process is gone are removed:
    live builds (including an outer multi-program main() in this process), symlinks, and caller-owned entries stay untouched."""
    try: entries = list(root.iterdir())
    except OSError: return
    for d in entries:
        if not d.name.startswith(SCRATCH_PREFIX) or d.is_symlink() or not d.is_dir(): continue
        pid_file = d / 'pid'
        if pid_file.is_symlink() or not pid_file.is_file(): continue
        try: pid = int(pid_file.read_text().strip())
        except (OSError, ValueError): continue
        if pid <= 0: continue
        try: os.kill(pid, 0); continue   # live process (including this one)
        except ProcessLookupError: pass
        except OSError: continue
        try: rmtree(d)
        except OSError: pass


@contextlib.contextmanager
def scratch_work(default_dir, gid, environ=None):
    """Yield the WORK directory for child shader tools.
    Without a non-blank WORK in the caller's environment, yield default_dir (<build>/tmp) unchanged.
    With one, resolve it, sweep dead-PID folders from earlier hard-killed runs, create a per-run task-owned
    subdirectory inside it, and remove only that subdirectory on exit (normal, error, or signal)."""
    raw = ((os.environ if environ is None else environ).get('WORK') or '').strip()
    if not raw:
        yield default_dir
        return
    root = Path(os.path.expanduser(raw)).resolve()
    try:
        if root.exists() and not root.is_dir():
            raise BuildError(f'WORK is not a folder: {root}')
        root.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise BuildError(f'cannot use WORK scratch folder {root}: {e}') from e
    sweep_scratch_work(root)
    own = None
    try:
        own = Path(tempfile.mkdtemp(prefix=f'{SCRATCH_PREFIX}{gid}-', dir=root))
        (own / 'pid').write_text(f'{os.getpid()}\n')
    except OSError as e:
        if own is not None:
            try: rmtree(own)
            except OSError: pass
        raise BuildError(f'cannot create scratch folder in WORK ({root}): {e}') from e
    say(f'scratch folder (WORK): {own}')
    try:
        yield own
    finally:
        try: rmtree(own)
        except OSError: pass


SLOW_SCRATCH_FS = vol_space.SLOW_SCRATCH_FS   # file systems where per-shader small-file churn is slow or fragile (FSKit user-space exFAT/FAT, network SMB/NFS)
SCRATCH_GB = 4   # the free space the system's temporary folder needs to take WORK: Metroid Prime 4 Beyond's 260,000 shaders had at most about 700 MB there at once


def scratch_environ(tmp, environ=None):
    """The environment scratch_work reads for the build folder's tmp/: the caller's, or, when it sets no WORK and tmp/ is on a volume SLOW_SCRATCH_FS names, one with WORK at the system's
    temporary folder, which scratch_work gives a folder of this run's that it removes at the end. The shader steps make and delete per-shader scratch and in-flight staging files there
    (dmsh_build.py's batches, SPIR-V, MSL, AIR and in-flight outputs; the Vulkan and GL steps' TMPDIR), which on an exFAT drive kept fskitd and the kernel busy. tmp/ stays when the
    system's temporary folder is itself on a slow file system or has less than SCRATCH_GB free."""
    environ = os.environ if environ is None else environ
    if (environ.get('WORK') or '').strip(): return environ
    fs = vol_space.fs_type(tmp)
    if fs not in SLOW_SCRATCH_FS: return environ
    root = Path(tempfile.gettempdir())
    root_fs = vol_space.fs_type(root)
    if root_fs in SLOW_SCRATCH_FS:
        say(f'the build folder is on a {fs} drive, where the shader steps\' small files are slow, and {root} is on {root_fs} too: they stay in {tmp}')
        return environ
    if free_gb(root) < SCRATCH_GB:
        say(f'the build folder is on a {fs} drive, where the shader steps\' small files are slow, but {root} has less than {SCRATCH_GB} GB free: they stay in {tmp}')
        return environ
    return dict(environ, WORK=str(root))


def own_profile_folders(args, nsp_dir, app):
    """The folders this script writes a game's provisional and derived profiles to (profile_folder's choices: <NSP folder>/<title ID>_build/profile, <work dir>/profile, --profile-out),
    found without copying anything. A profile there is this script's own output, never a registered one, also when DM_GAMES_DIR reaches it (the bring-up recipe the script prints,
    a derived build's DM_GAMES_FIRST, the first program of a multi-program game putting its folder on it): main leaves these folders out of the lookup, so a provisional profile is
    packed as provisional (its tables taken from the split, its heap check) and a derived one is derived again from its registered profile, never onto itself (Chained Echoes)"""
    out = [nsp_dir / f'{app:016X}_build' / 'profile']
    if root := build_root(args): out.append(root / f'{app:016X}_build' / 'profile')
    if work := work_dir(args): out.append(work / 'profile')
    if args.profile_out or PROFILE_OUT: out.append(Path(os.path.expanduser(args.profile_out or PROFILE_OUT)))
    return {p.resolve() for p in out}


def profile_folder(args, nsp_dir, app):
    """Where the provisional (or derived) profile goes: --profile-out / PROFILE_OUT, else <build folder>/profile, the build folder being --work-dir / WORK_DIR or <NSP folder or --build-root>/<title ID>_build.
    A build folder of its own that has no profile yet gets a copy of the one in the default place (kept there), so a game surveyed before --work-dir is not surveyed again."""
    if args.profile_out or PROFILE_OUT: return Path(os.path.expanduser(args.profile_out or PROFILE_OUT)).resolve()
    old = (build_root(args) or nsp_dir) / f'{app:016X}_build' / 'profile'
    work = work_dir(args)
    if not work: return old
    new = work / 'profile'
    if new != old.resolve() and old.is_dir() and not new.exists():
        say(f'copying the profile from {old} to {new} (the original stays)')
        new.parent.mkdir(parents=True, exist_ok=True); shutil.copytree(old, new, symlinks=True)
    return new


def write_profile(pdir, app, f, program_of=None):
    """A provisional game.tsv (+ the empty tables) from the survey, in pdir (outside the repository). An existing game.tsv is kept, so it can be edited by hand; delete it to regenerate.
    The keys the game files decide come from dm/games/profile_guess.py (each written under its reason): the modules to load, the memory partition, engine presets; the rest keeps game.py's
    defaults until the heap check (below) or a developer sets it. What the files show at every build is not written: the graphics API and the shader sources (shader_sources), the shared-font
    layout and the NVN API version (the host reads the SDK version)"""
    pdir.mkdir(parents=True, exist_ok=True)
    if (pdir / 'game.tsv').exists():
        say(f'reusing the provisional profile: {pdir / "game.tsv"} (delete it to regenerate from the survey)')
        return
    F = f['F']; G, R = pg.guess(F), F['romfs']
    groups, seen = [], {'main', 'other'}
    for d, _ in R['dirs'].most_common(24):   # shader package groups by RomFS top-level folder (this only names the package files; anything else goes to "other")
        g = re.sub(r'[^a-z0-9]', '', d.lower())[:16] or 'g'
        while g in seen: g += 'x'
        seen.add(g); groups.append(f'/{d}/={g}')
    # stored in the IPA uncompressed: file types that are mostly compressed already (Yaz0 / zstd / zip / media headers; Super Mario Odyssey's 3.8 GB of .szs took the zip 1 h 40 min to deflate again)
    # and big files (mostly compressed formats without a known header)
    store = sorted(e for e, b in R['extb'].items() if e and R['exts'][e] and (b / R['exts'][e] >= 1 << 20 or 2 * R['extc'][e] >= R['exts'][e]))
    name = f['name'] or f'{app:016X}'
    mods = G['modules'][0].split()
    T = '\t'
    def key(k, default=None):   # a key with the reason profile_guess.py gives for it above it; None when neither the guess nor a default has one
        v, why = G[k] if k in G else (default, '')
        return [] if v is None else ([f'# {why}'] if why else []) + [f'{k}{T}{v}']
    prog_of = [f'# a program of {program_of:016X}, packed with it', f'program_of{T}{program_of:016X}'] if program_of is not None else []
    # shader_note is a shader input (dmsh_chain.profile_rows, and the shader map's header): it reads as a registered profile's does, so moving this profile into dm/games keeps every shader's cache key.
    # Super Mario RPG: "(provisional profile)" in this note scheduled all 82,032 libraries again, about 1.5 h, for identical shaders. The comment below says what this file is
    L = ['# Provisional game profile (generated by scripts/build_ipa_from_nsp.py from the survey with dm/games/profile_guess.py, not checked by hand)',
         f'# {name}, SDK {F["sdk"] or "?"}, survey {f["survey"]}', '',
         '# ---- Identity ----', f'title_id{T}{app:016X}', f'program_id{T}{(F["program"] or app):016X}', '',
         '# ---- App ----', *prog_of, f'name{T}{name}', f'ipa{T}{ipa_name(name, app)}', f'app_category{T}public.app-category.games', *key('pad_layout'), *key('op_mode'), '',
         '# ---- Versions ----', T.join(['build', f['version'], f['display']] + [f'{m}={F["mods"][m]["bid"]}' for m in mods]), f'package{T}{f["version"]}', f'shader_versions{T}{f["version"]}', '',
         '# ---- Files ----', *key('modules'), f'romfs_marker{T}{R["biggest"][1]}', f'zip_store{T}{":".join(store + [".metallib"])}', '',
         '# ---- Memory ----', *key('mem_reserve'), *key('mem_alias'), *key('mem_stack'), *key('app_pool'), *key('sys_resource'), '',
         '# ---- Shader split ----', *key('shader_groups', " ".join(groups) or "/=romfs"), f'shader_note{T}{name} shaders']
    (pdir / 'game.tsv').write_text('\n'.join(L) + '\n', encoding='utf-8')
    for n, text in EMPTY_TABLES.items(): (pdir / n).write_text(text)
    say(f'wrote a provisional game profile: {pdir / "game.tsv"}')
    for k in ('modules', 'mem_reserve', 'op_mode'):
        if k in G and G[k][1]: say(f'  {k} {G[k][0]}: {G[k][1]}')


# ---- Derived profile (a version the game's profile was not brought up on) ----
DERIVED_SHADER_TABLES = {'shader_map.tsv', 'shader_facts.tsv', 'shader_pairs.tsv', 'pso_pairs.tsv', 'geo_pairs.tsv', 'c1_full.tsv', 'cb_extent.tsv'}
DERIVED_SKIP = DERIVED_SHADER_TABLES | {'game.tsv', 'vk_capture.tsv', 'gl_capture.tsv', 'patches.py'}


def derived_key(profile_dir):
    return profile_dir.with_name(profile_dir.name + '.derived.key')


def derived_split_key(profile_dir):   # the split's inputs among a derived profile's (derive_profile): a match keeps the tables it wrote
    return profile_dir.with_name(profile_dir.name + '.derived.split.key')


def frame_step_builds(path, table='FRAME_STEP'):   # the keys of a table of a patches.py (FRAME_STEP: build IDs; MATCH_FRAME_STEP: module names), read without running the file (empty: no table)
    try:
        for n in ast.parse(path.read_text(encoding='utf-8')).body:
            if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == table for t in n.targets) and isinstance(n.value, ast.Dict):
                return {k.value for k in n.value.keys if isinstance(k, ast.Constant)}
    except (OSError, UnicodeError, SyntaxError): pass
    return set()


def prewarm_text(p):   # a prewarm list, gzipped or plain; None with a red line when it is damaged: it only saves compiles during play, so it never stops a build
    try:
        raw = p.read_bytes()
        return (gzip.decompress(raw) if raw.startswith(gamemod.GZIP_MAGIC) else raw).decode('utf-8')
    except (OSError, EOFError, zlib.error, UnicodeDecodeError) as e:
        say(f'[RED] the prewarm list {p} cannot be read, its rows are left out: {e}'); return None


def merge_prewarm_lists(own, more, title):
    """The prewarm list own (text) with the rows of the list more it lacks below its own, each list in its order (the host builds in that order, first use first); own itself when it
    lacks none. Rows are the same as the apps compare them (PrewarmUpload.swift canonicalRowDigest): an R or M row recorded before the pipeline key grew is the longer row less its zeros"""
    def same(row): return row.rstrip('0') if row.startswith(('R\t', 'M\t')) else row
    seen, new = {same(r) for r in own.splitlines()}, []
    for r in more.splitlines():
        if r and not r.startswith('#') and same(r) not in seen: seen.add(same(r)); new.append(r)
    if not new: return own
    return (own if not own or own.endswith('\n') else own + '\n') + f'# From the list of title {title}.\n' + '\n'.join(new) + '\n'


def derive_profile(g, pdir, ver, d, mods, app=None, shader_only=False, *, nup_label=''):
    """The game's profile for a version it was not brought up on (the folder has no update, another update, files of other builds, or a registered build under another title ID: app),
    in pdir (outside the repository, where a provisional profile goes): its keys as they are, with this version's build row, package and shader versions, and app's title ID and
    main.npdm's program ID when app is not the profile's title. The shader tables, the chain header and the run-time capture list are
    left out: the build makes them again from this version's own files, as for a provisional profile. The hand-written tables (the prewarm list, shader_facts_manual.tsv) are copied:
    they name shaders by content key. When app is not the profile's title, the rows players recorded under app's title (dm/games/<app>/pso_manifest.tsv.gz, where the importer files what an
    app sends) go below the profile's own. A folder derived from the same inputs (the files copied and the game.tsv written, kept in <pdir>.derived.key) is kept as it is, with what later
    stages wrote into it (the heap check, the region check, the split's tables), so their own reuse holds. shader_only preserves the registered game.tsv rows and OpenGL capture list:
    only the generated shader tables change (patch_nso.py still loads the source profile's patches.py). The modules are the profile's that this version ships and those main imports from that the list leaves out. A profile with frame step stubs (FRAME_STEP) and no function-matched ones (MATCH_FRAME_STEP) for other builds only gets fps_target 0 for this version:
    its main has no state page, so a cap of 30 or 60 would present every vsync while the game steps 1/30 s per frame (double speed). Returns the version's display version"""
    if pdir.resolve() == g.dir.resolve():   # the delete below would take the files the copy reads; main never takes this script's own profiles as registered ones (own_profile_folders)
        raise BuildError(f'game profile {g.id} would be derived onto its own folder {g.dir}')
    src = sorted(p for p in g.dir.iterdir() if p.is_file() and (p.name not in DERIVED_SKIP or shader_only and p.name == 'gl_capture.tsv'))
    # The display version: the package's control data, else the one the profile registers for this main build. A NUP update or a dump carries no control data, and the game asks
    # the host for the version by its main's build ID (hle_sdk16.c GetDisplayVersion, the build rows): a row with ? is what the game then shows (Super Mario Bros. Wonder 1.2.1
    # from an update-only NUP: "Ver. ?" on its title screen, though the profile registers that build as 1.2.1). An unregistered NUP build can use its own numeric label.
    main = d / 'ExeFS/main'; bid = build_id(main) if main.exists() else None
    known = next((b['display'] for b in g.builds().values() if bid and b.get('main') == bid and b.get('display') not in (None, '', '?')), None)
    T, disp = '\t', nacp.display_version(d / 'control.nacp') or known or nup_label or '?'
    add = pg.main_modules(d / 'ExeFS', mods) if not shader_only and (d / 'ExeFS/main').exists() else {}   # a module's slot can change between versions: what main imports and the profile's list leaves out (Absolum 1.2.1's movie module). The host loads what the row names
    mods = sorted({*mods, *add}, key=pg.load_order) if add else mods
    row = T.join(['build', ver, disp] + [f'{m}={build_id(d / "ExeFS" / m)}' for m in mods if (d / 'ExeFS' / m).exists()])
    # the header names the profile by its ID, not its folder: the text is part of the derived key, so the same profile in another checkout keeps the derived folder and the split
    out, put = [f'# Derived from game profile {g.id} by scripts/build_ipa_from_nsp.py for {ver} ({disp}), a version that profile was not brought up on:',
                '# its keys as they are, this version\'s build row, and shader tables made from this version\'s own files'], False
    if shader_only: out = [f'# Derived shader tables from game profile {g.id}; registered module builds and settings are preserved.']
    ids = {}
    if app is not None and app != g.title_id:   # the host reports the program ID and answers save data queries for it (hle_svc.c, hle_fs.c)
        ids = {'title_id': f'title_id{T}{app:016X}', 'program_id': f'program_id{T}{(pg.npdm(d / "ExeFS/main.npdm")[1] or app):016X}'}
        out.insert(1, f'# under title ID {app:016X}, not the profile\'s {g.title_id:016X}')
    stubs = frame_step_builds(g.dir / 'patches.py')
    # a frame step placed by its functions (MATCH_FRAME_STEP) may serve this main; whether it does is known only when the rewrite matches it, and where it does not the main
    # has no state page and the host keeps the game's own present interval anyway (fps_present_cap: a cap needs a frame step or an engine limit the host writes)
    matched = 'main' in frame_step_builds(g.dir / 'patches.py', 'MATCH_FRAME_STEP')
    own_step = shader_only or not stubs or matched or not (d / 'ExeFS/main').exists() or build_id(d / 'ExeFS/main') in stubs
    for line in (g.dir / 'game.tsv').read_text(encoding='utf-8').splitlines():
        if not own_step and line.split(T, 1)[0] == 'fps_target' and line.partition(T)[2].strip() != '0':
            out += ['# the profile has frame step stubs for other builds only: this version\'s main has none, so it keeps the game\'s own step', f'fps_target{T}0']; continue
        if line.split(T, 1)[0] in ids: out.append(ids[line.split(T, 1)[0]]); continue
        if not shader_only and ids and line.split(T, 1)[0] == 'romfs_marker':
            # A matched main can ship different resource names in another region (Persona 5 Royal: ALL_USEU.CPK / ALL_ASIA.CPK).
            # Keep a valid inherited marker; otherwise choose an actual file, as provisional profiles do. Empty RomFS still fails packing.
            rom, marker = rfs.source(d), line.partition(T)[2].strip()
            if marker and not (rom / marker).exists():
                found = max(((st.st_size, name) for name, st in files_under(rom) if (rom / name).is_file()), default=None)
                if found: out.append(f'romfs_marker{T}{found[1]}'); continue
        if not shader_only and line.split(T, 1)[0] == 'modules' and (d / 'ExeFS').is_dir():
            want = line.partition(T)[2].split(); have = [m for m in want if (d / 'ExeFS' / m).exists()]
            if add: have = sorted({*have, *add}, key=pg.load_order)
            if have != want:   # a module this version does not ship (Mario Kart World 1.0.0 has no subsdk1, the C library module of 1.8.0): left in, the rewrite stopped on the missing file
                if gone := [m for m in want if m not in have]: out.append(f'# this version ships no {" ".join(gone)}')
                if add: out.append('# main imports from ' + ', '.join(f'{m} ({k})' for m, k in add.items()) + ', which the profile does not list')
                out.append(f'modules{T}{" ".join(have)}'); continue
        if not shader_only and line.split(T, 1)[0] in ('build', 'package', 'shader_versions', 'shader_covers'):
            if not put: out += [row, f'package{T}{ver}', f'shader_versions{T}{ver}']; put = True
            continue
        out.append(line)
    text, kf, skf = '\n'.join(out) + '\n', derived_key(pdir), derived_split_key(pdir)   # beside the profile, not in it: no tool reads them as tables
    tlist = gamemod.HERE / f'{app:016X}' / gamemod.MANIFEST_NAMES[0] if ids else None   # the prewarm list of app's own title
    if tlist and not tlist.is_file(): tlist = None
    key = fingerprint(('files', src + ([tlist] if tlist else [])), text)
    # What the split reads of the derived profile besides the tables it writes (split_profile_inputs): game.tsv's settings and the registered tables of SPLIT_TABLES the folder
    # copies (the hand-written facts). When only other copied files changed (the game's note, the prewarm list, geo_mesh.tsv), the copies are made again and
    # the tables the split and the shader step wrote are kept, so the split's reuse holds: wiping them made the split run again on unchanged game files
    skey = fingerprint(('files', [p for p in src if p.name in SPLIT_TABLES]), text)
    def rows(text):   # the same whitespace and comment rules as game.Game
        return [tuple(c.strip() for c in l.split(T)) for l in text.splitlines() if l.strip() and not l.lstrip().startswith('#')]
    def game_kept():   # game.tsv holds the rows written for these inputs (later stages may have added their own)
        expected = collections.Counter(rows(text)); keys = {r[0] for r in expected}
        try: kept = collections.Counter(r for r in rows((pdir / 'game.tsv').read_text(encoding='utf-8')) if r[0] in keys)
        except (OSError, UnicodeError): kept = None
        return kept == expected
    def add_title_list(p):   # below the rows of the profile's list just copied; a damaged list gives none and the other stands
        more = prewarm_text(p)
        if more is None: return
        own = prewarm_text(g.manifest()) if g.manifest().is_file() else None
        merged = more if own is None else merge_prewarm_lists(own, more, f'{app:016X}')
        if merged == own: return
        for n in gamemod.MANIFEST_NAMES: (pdir / n).unlink(missing_ok=True)
        (pdir / gamemod.MANIFEST_NAMES[0]).write_bytes(gamemod.gzip_bytes(merged))
    def copy_in(keep):   # the copies of src, made again; the folder's other files go, but for game.tsv and keep
        for p in pdir.iterdir():
            if p.name != 'game.tsv' and not keep(p): rmtree(p)
        for p in src: shutil.copyfile(p, pdir / p.name)
        if tlist: add_title_list(tlist)
        kf.write_text(f'{key}\n'); skf.write_text(f'{skey}\n')
    why = 'no folder yet' if not (pdir / 'game.tsv').is_file() else 'game.tsv changed since' if not game_kept() else None
    if not why:
        if reused(kf, key) is not None: return disp
        if reused(skf, skey) is not None:   # keep generated shader tables and refresh copied profile files
            copy_in(lambda p: p.name in DERIVED_SHADER_TABLES or (not shader_only and p.name == 'gl_capture.tsv'))
            say(f'derived profile {pdir}: copied files changed, the split\'s tables kept'); return disp
        why = 'no split key' if not skf.is_file() else 'the split\'s inputs changed'
    say(f'derived profile {pdir}: made again ({why})')
    rmtree(kf); rmtree(skf); pdir.mkdir(parents=True, exist_ok=True)
    atomic_text(pdir / 'game.tsv', text)
    copy_in(lambda p: False)
    return disp


# ---- Stage reuse: a stage whose inputs are all as at its last successful run keeps its output ----
def files_under(d):   # (relative path, stat) of every file under d, sorted; [] when it does not exist
    out, todo = [], [str(d)]
    while todo:
        try: it = rfs.os.scandir(todo.pop())
        except OSError: continue
        with it:
            for e in it:
                if e.is_dir(follow_symlinks=False): todo.append(e.path)
                else: out.append((os.path.relpath(e.path, d), e.stat(follow_symlinks=False)))
    return sorted(out, key=lambda x: x[0])


def fingerprint(*items, env=None):
    """sha256 over a stage's inputs. Items: ('files', paths) = names and content (a missing file counts too); ('tree', folder) = relative path and size of every file under it
    (a RomFS: check_build pins its version, so names and sizes stand for its content); ('stat', folder) = relative path, size and mtime of every file under it (extracted or provisional game files, too large to read for a key);
    ('cmd', argv) = a tool's version output (run with env), without InstalledDir; ('tool', argv) = a Metal tool's, without the lines that describe the machine, not the tool
    (dmsh_mtlcache.drop_host_lines: InstalledDir and Target), so another macOS or another Mac with the same Metal and SDK keeps the key, as the per-shader keys do; anything else = its repr"""
    h = hashlib.sha256()
    for it in items:
        kind, v = it if isinstance(it, tuple) and len(it) == 2 and it[0] in ('files', 'tree', 'stat', 'cmd', 'tool') else ('repr', it)
        h.update(f'\0{kind}\0'.encode())
        if kind == 'files':
            for p in map(rfs.Path, v):
                h.update(p.name.encode() + b'\0')
                try:
                    fh = hashlib.sha256()
                    with rfs.open(p, 'rb') as f:
                        while chunk := f.read(1 << 20): fh.update(chunk)
                except OSError: h.update(b'missing')
                else: h.update(fh.digest())
        elif kind in ('tree', 'stat'):
            for rel, st in files_under(v): h.update(f'{rel}\0{st.st_size}\0{st.st_mtime_ns if kind == "stat" else ""}\n'.encode())
        elif kind in ('cmd', 'tool'):
            try:
                r = subprocess.run(v, env=env, capture_output=True, text=True, timeout=120)
                # metal --version ends with InstalledDir:, the Metal toolchain cryptex mount whose suffix changes at each boot; 'tool' drops Target too, as dmsh_mtlcache.compiler_id does
                out = r.stdout + r.stderr
                h.update((dmsh_mtlcache.drop_host_lines(out) if kind == 'tool' else re.sub(r'(?m)^InstalledDir:.*\n?', '', out)).encode())
            except (OSError, subprocess.TimeoutExpired): h.update(b'missing')
        else: h.update(repr(v).encode())
    return h.hexdigest()


def reused(keyfile, key):   # the note the stage's last successful run wrote beside its key ('' when none), or None when the key differs or is missing
    try: k, _, note = keyfile.read_text().partition('\n')
    except OSError: return None
    return note.strip() if k == key else None


def last_note(keyfile):   # the note beside the stage's last key, whether that key still holds or not
    try: return keyfile.read_text().partition('\n')[2].strip()
    except OSError: return ''


def translator_key(xlate):   # the translator by its bytes alone: a checkout that rewrites the same bytes (a commit switched and back) gives them a new mtime, and each worktree has its own path; either rebuilt every shader
    return ('files', [xlate])


PROFILE_LOADER = 'dm/games/game.py'   # the shader tools read the profile through it: their keys take the values it returns, not its bytes, which a new launcher setting changes too
DECODER = 'dm/host/hle_oodle.c'   # what finds and calls the game's own decoder in the Mac host and reports its answers


def without_loader(repo, files): return [p for p in files if p != repo / PROFILE_LOADER]


def chain_files(repo):   # what the iOS shaders run: not the split's readers (shader_split.py, unityfs.py, uepak.py); shader_profile_key has the profile's values
    return without_loader(repo, python_tool_files(repo, 'dm/gfx/tools/dmsh_build.py', ('dm/gfx/tools', 'dm/ios/tools', 'dm/games'))) + [repo / 'dm/gfx/tools/dmsh_chain.lock']


SPLIT_TABLES = ('shader_facts_manual.tsv', 'shader_map.tsv', 'shader_facts.tsv', 'shader_pairs.tsv', 'pso_pairs.tsv', 'geo_pairs.tsv')   # the profile tables the split reads or is checked against (derive_profile keys on them too)


def image_stat(path):   # size and modification time of a packed .img: not st_ino or st_ctime_ns, which a copy that kept its times has afresh
    st = os.stat(path)
    return [st.st_size, st.st_mtime_ns]


def dlc_inputs(dlc_roms):
    """Fingerprint inputs for optional DLC roots: DLC has no registered module build to pin its contents,
    so include each root's name, entry stats, and (for packed .img files) its size and modification time."""
    out = []
    for r in dlc_roms:
        out.extend((('dlc', Path(r).name), ('stat', r)))
        if os.path.isfile(r):
            out.append(('dlc-image', image_stat(r)))
    return out


def split_profile_settings(g):
    return [g.id, [g.words('modules', 'main'), g.pairs('shader_groups') if g.values('shader_groups') else None, g.get('shader_note', ''), g.get('shader_key_skip', '')]]


def split_profile_inputs(g):   # shader_split.py's GAME reads, as the loader returns them, plus the tables the packer checks or writes; renderer settings, notes and translation tables are not extraction inputs
    return [*split_profile_settings(g), ('files', [g.table(n) for n in SPLIT_TABLES])]


SPLIT_SIDE_TABLES = ('pso_pairs.tsv', 'geo_pairs.tsv')   # split tables a profile may leave out: the split's copy then stays beside the shader package, where dmsh_build.py reads it


def side_table(g, pkg, name):   # the profile's table, else the split's copy beside the package
    return g.table(name) if g.table(name).is_file() else pkg.with_name(name)


def split_output_key(pkg, g, pkg_key=None):   # detect deleted/edited packages and supplemental pairs before reusing a successful split
    if pkg_key is None: pkg_key = package_key(pkg)
    return fingerprint(pkg_key, ('files', [pkg.with_name(n) for n in SPLIT_SIDE_TABLES if not g.table(n).is_file()]))


def package_key(pkg):   # the shader package's content (file names and bytes): what the iOS shaders are built from
    fs = [rel for rel, _ in files_under(pkg)]
    return fingerprint(fs, ('files', [pkg / f for f in fs]))


def profile_files(g):   # every file of the game profile (game.tsv and its tables) but the c1 / uniform extent tables, which the iOS shader step makes (chain_tables): no step reads them,
    out = {name for name, _, _ in CHAIN_TABLES} | {'patches.py'}   # and the rewriter's patches, which only the rewrite step reads (patch_files)
    return sorted(p for p in g.dir.iterdir() if p.is_file() and p.name not in out)


# ---- Steps ----
def check_capstone():   # patch_nso.py checks the same, but only at the rewrite step, after the extraction
    import capstone
    if capstone.cs_version()[0] != 5:   # the rewriter uses Capstone 5's names (CS_ARCH_ARM64, ARM64_OP_*), which Capstone 6 renamed
        cmd = shlex.join([sys.executable, '-m', 'pip', 'install', 'capstone>=5,<6'])
        raise BuildError(f'Capstone {capstone.__version__} is unsupported; the rewriter requires Capstone 5.x. Run: {cmd}')


def check_prereqs(env, xlate, mac=False):   # mac: a Mac-only build (PLATFORM 'mac'), which needs no xcodegen and compiles shaders only for macOS
    missing = [m for m in ('lz4.block', 'capstone', 'fontTools', 'zbic') if not _importable(m)] + ([] if _importable('compression.zstd') or _importable('backports.zstd') else ['backports.zstd'])   # zstd: built in from Python 3.14. zbic: a system 22.0.0+ module's segments, which only the rewrite reads, after the whole game is unpacked
    if missing: raise BuildError(f'the current Python ({sys.executable}) is missing modules: {", ".join(missing)} (pip install lz4 "capstone>=5,<6" fonttools zbic backports.zstd; backports.zstd only before Python 3.14)')
    check_capstone()
    tools = {'xcodebuild': 'Xcode', 'xcodegen': 'brew install xcodegen', 'zstd': 'brew install zstd', 'make': 'Xcode', 'glslangValidator': 'brew install glslang'}   # glslang: an OpenGL game's shaders, checked before its capture
    if mac: del tools['xcodegen']
    gone = [f'{t} ({how})' for t, how in tools.items() if not shutil.which(t, path=env['PATH'])]
    if gone: raise BuildError('tools not found: ' + ', '.join(gone))
    sdk_out = None if mac else check_ios_sdk(env)   # before the Metal check, whose message would blame the Metal toolchain
    mtl_sdk = 'macosx' if mac else 'iphoneos'
    check_sdk_version(env, mtl_sdk, sdk_out)   # --allow-other-metal only takes another Metal compiler: an older SDK still cannot compile the host
    mtl = subprocess.run(['xcrun', '-sdk', mtl_sdk, 'metal', '--version'], capture_output=True, text=True, env=env)   # Xcode 26 and later install the Metal toolchain separately
    if mtl.returncode:
        mtl = subprocess.run(['xcrun', '--kill-cache', '-sdk', mtl_sdk, 'metal', '--version'], capture_output=True, text=True, env=env)
    if mtl.returncode: raise BuildError(f'the Metal compiler does not run ({(mtl.stderr.strip().splitlines() or ["no output"])[-1]}): install it with xcodebuild -downloadComponent MetalToolchain')
    if not xlate.exists(): raise BuildError(f'the shader translator is missing from the repository: {xlate}')
    check_translator(xlate, env)
    sc = env.get('SPIRV_CROSS', str(xlate.parent.parent / 'spirv_cross_bin/spirv-cross'))
    if not shutil.which(sc, path=env.get('PATH')): raise BuildError(f'spirv-cross is missing or not executable: {sc}')


def check_ios_sdk(env):   # the iOS platform is a separate download in Xcode's Components; xcodebuild, the Metal toolchain and the macOS SDK can be there without it
    r = subprocess.run(['xcrun', '--sdk', 'iphoneos', '--show-sdk-version'], capture_output=True, text=True, env=env)
    if r.returncode == 0: return r.stdout
    dev = subprocess.run(['xcode-select', '-p'], capture_output=True, text=True, env=env).stdout.strip()
    if 'CommandLineTools' in dev: raise BuildError(f'the selected developer folder is the Command Line Tools ({dev}), which have no iOS SDK: select Xcode with sudo xcode-select -s /Applications/Xcode.app')
    raise BuildError('the iOS SDK is not installed: install the iOS platform in Xcode → Settings → Components, or with xcodebuild -downloadPlatform iOS')


def check_sdk_version(env, sdk, version=None):
    """The host uses MetalFX properties an older Xcode's SDK does not declare, and its compile is one of the last steps: stop before the extraction. An unreadable version goes on."""
    if version is None:
        r = subprocess.run(['xcrun', '--sdk', sdk, '--show-sdk-version'], capture_output=True, text=True, env=env)
        version = r.stdout if r.returncode == 0 else ''
    found = re.match(r'(\d+)(?:\.(\d+))?', version.strip())
    if not found: return
    need = tuple(int(p) for p in own_compilers.MIN_SDK_VERSION.split('.'))
    if (int(found.group(1)), int(found.group(2) or 0)) >= need: return
    raise BuildError(f"the selected Xcode is too old (its {sdk} SDK is {found.group(0)}): nxnative needs Xcode {own_compilers.MIN_XCODE_VERSION} or later (recommended: {own_compilers.XCODE_VERSION}), "
                     'from https://developer.apple.com/download/all/. With several installed, select it with sudo xcode-select -s <its .app>')


def check_translator(xlate, env):
    """The shader translator is a committed native executable (dm/tools/native_tools.sh, universal): one short run of `--source-sha`, which translates nothing, shows before the extraction
    that it starts (not missing, executable, not held back by macOS), where dmsh_build.py would stop at the shader step (tool_lock.py xlate_embedded reports the same failure there)"""
    try: r = subprocess.run([str(xlate), '--source-sha'], capture_output=True, text=True, env=env, timeout=FIRST_START_S, errors='replace')
    except (OSError, subprocess.SubprocessError) as e: raise BuildError(f'the shader translator does not start ({e}): {xlate}') from e
    if r.returncode == 0 and r.stdout.strip(): return
    why = (r.stderr.strip().splitlines() or r.stdout.strip().splitlines() or [f'exit code {r.returncode}'])[0]
    raise BuildError(f'the shader translator does not run ({why}): {xlate} is the committed native executable; check out the repository again if it is missing or damaged')


def check_native_python():
    # An x86_64 Python (an Intel Homebrew in /usr/local) runs under Rosetta on Apple silicon, and the tools it starts run as x86_64 too: make and clang build the Mac host, which runs
    # the game's own arm64 code, for x86_64, and every universal tool runs translated. sysctl.proc_translated is 1 under Rosetta, 0 or missing otherwise
    if sys.platform != 'darwin' or subprocess.run(['sysctl', '-n', 'sysctl.proc_translated'], capture_output=True, text=True).stdout.strip() != '1': return
    raise BuildError(f'this Python ({sys.executable}) is an Intel one running under Rosetta, and the tools it starts would run as Intel code too: run the script with an arm64 Python (/usr/bin/python3, or Homebrew\'s in /opt/homebrew)')


def _importable(m):
    try: __import__(m); return True
    except ImportError: return False


def extracted(log):   # (files, bytes) from the summary lines nx_extract wrote to log ("<dir>: N files X MB, ..." for ExeFS + RomFS; older logs have "| N files X MB"); None without them
    try: rows = re.findall(r'[:|] (\d+) files ([\d.]+) MB', log.read_text(errors='replace'))
    except OSError: return None
    return (sum(int(n) for n, _ in rows), int(sum(float(mb) for _, mb in rows) * 2**20)) if rows else None


def extract(nx, keys, ex, name, base, upd, logs, app, repo, nsz=None):
    """One version of the packages (base, and upd when it has an update) → <ex>/<name>/: ExeFS/ and RomFS.img. The build IDs are checked by the caller (build_mismatch); app: the application
    read from the packages (--app). Reused while its key (<name>/extract.key, extraction_key: nx_extract, the source packages, the options) is that of the extraction that made it; a folder with no
    key, from a build before the key, a NUP or a dump folder, is extracted again once. The image must be a valid one (its index checked), not hold the profile's RomFS marker: the
    key names what made it, and that marker is the registered profile's, read before a derived profile can take one from another edition's files (Persona 5 Royal's Asian title has
    CPK/ALL_ASIA.CPK, not the registered CPK/ALL_USEU.CPK: every build extracted its whole package again)"""
    dst, log = ex / name, logs / f'extract_{name}.log'
    kf, key = dst / 'extract.key', extraction_key(repo, 'program', (base, upd), extract_flags(app))
    try: reusable = (dst / 'ExeFS' / 'main').exists() and (dst / 'RomFS.img').is_file() and not (dst / 'RomFS').exists() and rfs.source(dst).is_dir()
    except (OSError, ValueError, struct.error): reusable = False
    if reusable and (note := reused(kf, key)) is not None:
        PROG.stage(f'extract {name}')
        say(f'reusing the extracted {name}: {dst}')
        PROG.end(f'{note}, reused (inputs unchanged)' if note else 'reused')
        return dst
    b, u = nsz.ensure(base, upd, logs=logs) if nsz is not None else (base, upd)
    tmp = ex / (name + '.partial'); rmtree(tmp)
    last = extracted(log)   # the last extraction of this version (its log is about to be overwritten) has the exact size; without one, the NSPs' size is the estimate
    def poll():
        n, b_sz = tree_size(tmp); return {'done': b_sz, 'note': f'{n:,} files'}
    PROG.stage(f'extract {name}', poll=poll, unit='B', total=last[1] if last else b.stat().st_size + (u.stat().st_size if u and u != b else 0), est=not last)
    run([nx, keys, b, u or '-', tmp, '--romfs-image'] + extract_flags(app), log)
    swap_in(tmp, dst)   # the old folder goes whole, its key and offline pages with it
    n, b_sz = extracted(log) or (0, 0)
    kf.write_text(f'{key}\n{n:,} files, {amount(b_sz, "B")}\n')
    PROG.end(f'{n:,} files, {amount(b_sz, "B")}')
    return dst


def extract_html(nx, keys, dst, base, upd, logs, app, repo, nsz=None):
    """The offline HTML pages of the packed program (its HtmlDocument NCAs, which the web applet shows: the pause menu of Super Mario 3D All-Stars' games) → <dst>/html/html<n>/, beside the
    RomFS, where the host looks for them (hle_web.c). A program without any has an empty folder. Reused while its key (html.key beside it, extraction_key) is that of the extraction
    that made the folder; a folder with no key, from a build before the key, is read again once (Super Smash Bros. Ultimate 13.0.5: 4.5 s)"""
    out, tmp, kf = dst / 'html', dst / 'html.partial', dst / 'html.key'
    key = extraction_key(repo, 'html pages', (base, upd), extract_flags(app))
    if out.is_dir() and reused(kf, key) is not None: return
    b, u = nsz.ensure(base, upd, logs=logs) if nsz is not None else (base, upd)
    rmtree(kf); rmtree(tmp); tmp.mkdir(parents=True)
    run([nx, keys, b, u or '-', tmp, '--html'] + extract_flags(app), logs / f'extract_html_{dst.name}.log')
    swap_in(tmp, out)
    kf.write_text(f'{key}\n')


def dump_folder(folder):   # a folder of the game's files (pack_dump.py), with no game package beside them: NSPs in the folder are what the player asked for
    return pack_dump.is_dump(folder) and not files_with_suffix(folder, *PACKAGE_SUFFIXES)


def existing_build_folder(folder):
    """Whether folder looks like an NSP-script build folder (extract/v* with ExeFS/main.npdm or RomFS.img, and no game packages beside it), including a damaged one scan_existing_build should diagnose."""
    if not folder.is_dir() or files_with_suffix(folder, *PACKAGE_SUFFIXES): return False
    try:
        return any(p.is_dir() and re.fullmatch(r'v(?:0|[1-9]\d*)', p.name)
                   and ((p / 'ExeFS/main.npdm').is_file() or (p / 'RomFS.img').is_file())
                   for p in (folder / 'extract').iterdir())
    except OSError: return False


def scan_existing_build(folder, want=None):
    """An existing <title ID>_build as a package family, using extract/v*/ directly without copying its game data."""
    versions, tids = [], set()
    try: entries = sorted((folder / 'extract').iterdir(), key=lambda p: p.name)
    except OSError as e: raise BuildError(f'{folder}: no extract/v* folders: {e}') from e
    for game in entries:
        if not game.is_dir() or not re.fullmatch(r'v(?:0|[1-9]\d*)', game.name): continue
        exefs, image = game / 'ExeFS', game / 'RomFS.img'
        if not (exefs / 'main').is_file() or not (exefs / 'main.npdm').is_file():
            raise BuildError(f'{game}: no ExeFS/main and ExeFS/main.npdm')
        try: rfs.Image(image)
        except (OSError, ValueError, struct.error) as e: raise BuildError(f'{game}: no valid RomFS.img ({e})') from e
        progs = game / pack_nup.PROGRAMS
        if progs.is_dir():
            for sib in files_with_suffix(progs, '.img'):
                try: rfs.Image(sib)
                except (OSError, ValueError, struct.error) as e: raise BuildError(f'{sib}: invalid sibling RomFS image ({e})') from e
        try: tid = pack_dump.program_id(exefs / 'main.npdm')
        except (OSError, pack_dump.Error) as e: raise BuildError(str(e)) from e
        tids.add(tid); versions.append((int(game.name[1:]), game))
    if not versions: raise BuildError(f'{folder}: no extract/v* with ExeFS and a valid RomFS.img')
    if len(tids) != 1: raise BuildError(f'{folder}: extracted versions have different title IDs: {", ".join(f"{t:016X}" for t in sorted(tids))}')
    versions.sort(key=lambda x: x[0])
    app = tids.pop()
    if want is not None and want != app: raise BuildError(f'no game {want:016X} (--title-id / TITLE_ID) in {folder}, which holds {app:016X}')
    return app, {'base': None, 'updates': versions, 'dlc': [], 'extracted': True}


def nup_files(path):   # the NUPs to pack: path when it is a .nup file, else every .nup in the folder when no game package is beside them (a game's base, updates and DLC may be in containers of their own)
    if path.is_file():
        if not pack_nup.is_nup(path): raise BuildError(f'not a folder or a NUP file: {path}')
        return [path]
    if files_with_suffix(path, *PACKAGE_SUFFIXES): return []
    return [p for p in files_with_suffix(path, '.nup') if pack_nup.is_nup(p)]


def profile_key(app, key):   # a key of the program's profile, '' without the key or the profile
    try: g = gamemod.load(f'{app:016X}')
    except SystemExit: return ''   # no profile for this program
    v = g.get(key, '') if g is not None else ''
    return v if isinstance(v, str) else ''


def profile_program_of(app):   # the title ID a profile's program_of names (the program its game starts in), None without one
    v = profile_key(app, 'program_of')
    return int(v, 16) if re.fullmatch(r'[0-9A-Fa-f]{16}', v) else None


def profile_programs(app_or_g):   # the program IDs a profile's programs key packs into its app (takes a Game or a title ID)
    raw = app_or_g.get('programs', '') if hasattr(app_or_g, 'get') else profile_key(app_or_g, 'programs')
    return {int(t, 16) for t in re.findall(r'\d+=([0-9A-Fa-f]{16})', raw if isinstance(raw, str) else '')}


def scan_nup(paths, want=None, program=None, packed_with=None):
    """A game's NUPs as scan_nsps gives a folder of NSPs, with their packages for the NSPs: (title ID, {'base', 'updates', 'dlc', 'nup': the open pack_nup.Game}). program: of an application of several
    programs, the index of the one to pack (default: the highest, or the sibling a Switch 2 program's profile_program_of names unless want asks for this program); the title ID is its program ID.
    want: --title-id, that program's ID or the application's. packed_with: the program whose app this one goes into (in_programs). A sibling packed into the same app as a program of its own
    (the profile's programs, or packed_with) gets no copy of its RomFS beside this one's (DM_PROGRAMS already resolves sibling MountRom)"""
    n = None
    try:
        n = pack_nup.Game(*paths)
        app, base, vers, dlc = pack_nup.scan(n, program)
        if program is None and want != app and (first := profile_program_of(app)) is not None:   # a profile's program_of names the program the game starts in: a sibling in these NUPs is packed first
            index = next((i for i, (pid, _, _) in n.siblings.items() if pid == first), None)
            if index is not None: app, base, vers, dlc = pack_nup.scan(n, index)
        own = profile_programs(app) | ({packed_with} if packed_with is not None else set())
        n.apart = {i for i, (pid, _, _) in n.siblings.items() if pid in own}
    except (pack_nup.Error, OSError) as e:
        if n is not None: n.close()
        raise BuildError(str(e) + ('; the NUPs of a folder are read as one game: keep one game per folder, or give the .nup file to pack in place of the folder' if len(paths) > 1 else '')) from e
    if want is not None and want not in (app, n.application):
        n.close()
        raise BuildError(f'no game {want:016X} (--title-id / TITLE_ID) in {n.path}, which holds {app:016X}')
    return app, {'base': base, 'updates': sorted(vers.items()), 'dlc': [(tid, None, k) for tid, k in sorted(dlc.items())], 'nup': n}


def extract_nup(ex, name, k, base, app, n, total=None):   # one version of a NUP (k: its base or an update package) into the layout extract makes; the code modules and the image are kept while unchanged
    dst = ex / name; part = dst / 'RomFS.img.part'
    def poll():
        try: return {'done': part.stat().st_size}
        except OSError: return None
    try:
        PROG.stage(f'unpack {name}', poll=poll, unit='B', total=pack_nup.romfs_bytes(n, k, base) if total is None else total, est=True)
        how = pack_nup.pack_version(n, k, base, app, dst, say=lambda s: None, step=lambda s: PROG.set(step=s), note=say)
    except pack_nup.Error as e: raise BuildError(str(e)) from e
    PROG.end(amount((dst / 'RomFS.img').stat().st_size, 'B') + {'kept': ', reused (inputs unchanged)', 'verified': ', reused (image checked)'}.get(how, ''))
    return dst


def build_sources(repo, game, mods, *, captured_gl=False, graphics=''):
    """How an extraction's shaders are got (profile_guess.py build_sources, from its ExeFS and RomFS and the modules the profile loads), kept beside its RomFS image as RomFS.img.sources
    while the image (its size and time, as check_formats takes it), the code modules, the module list, the capture evidence and the readers are the same: it reads the head of every file of the RomFS,
    several times over, which was 19 s of every build of Ocarina of Time (186,583 files), the builds that reuse every stage included. A RomFS in a folder is read each time"""
    exefs, img, memo = game / 'ExeFS', game / 'RomFS.img', game / 'RomFS.img.sources'
    key = None
    if img.is_file():
        st = img.stat()
        key = fingerprint('sources 1', f'{st.st_size} {st.st_mtime_ns}', ('files', sorted(p for p in exefs.iterdir() if p.is_file())), list(mods), str(captured_gl), graphics,
                          ('files', python_tool_files(repo, 'dm/games/profile_guess.py', ('dm/games', 'dm/tools', 'dm/gfx/tools'))))
        try:
            k, _, text = memo.read_text().partition('\n')
            if k == key: return {name: tuple(v) for name, v in json.loads(text).items()}
        except (OSError, ValueError, AttributeError, TypeError): pass
    src = pg.build_sources(exefs, rfs.source(game), mods, captured_gl=captured_gl, graphics=graphics)
    try: text = json.dumps(src) if key and json.loads(json.dumps(src)) == {name: list(v) for name, v in src.items()} else None   # only what reads back as it was
    except (TypeError, ValueError): text = None   # a value JSON cannot hold: found again each time
    with contextlib.suppress(OSError):
        if key and text: atomic_text(memo, key + '\n' + text + '\n')
        elif key: memo.unlink(missing_ok=True)
    return src


def dlc_decoder_sources(repo, work, game, dlc_roms):
    """Decoder-backed NVN archive sources across dlc_roms (profile_guess.py decoder_sources), kept in work/aoc.sources while every DLC root is an image file with unchanged
    path, size and time, ExeFS/main is unchanged, and the readers are the same. Directory-backed DLC roots are read each time."""
    if not dlc_roms:
        return {'oodle_packs': (False, ''), 'ue_legacy': (False, '')}
    main, memo, key = game / 'ExeFS/main', work / 'aoc.sources', None
    if all(r.is_file() for r in dlc_roms):
        imgs = [(str(r), st.st_size, st.st_mtime_ns) for r in dlc_roms for st in (r.stat(),)]
        key = fingerprint('dlc-sources 1', imgs, ('files', [main]) if main.is_file() else None,
                          ('files', python_tool_files(repo, 'dm/games/profile_guess.py', ('dm/games', 'dm/tools', 'dm/gfx/tools'))))
        try:
            k, _, text = memo.read_text().partition('\n')
            if k == key: return {name: tuple(v) for name, v in json.loads(text).items()}
        except (OSError, ValueError, AttributeError, TypeError): pass
    src = pg.decoder_sources(dlc_roms, mains=[main] if main.is_file() else ())
    try: text = json.dumps(src) if key and json.loads(json.dumps(src)) == {name: list(v) for name, v in src.items()} else None
    except (TypeError, ValueError): text = None
    with contextlib.suppress(OSError):
        if key and text: atomic_text(memo, key + '\n' + text + '\n')
        elif key: memo.unlink(missing_ok=True)
    return src


def _parse_formats_stamp(lines, ident):
    if not lines or lines[0] != ident:
        return None
    bad = []
    for ln in lines[1:]:
        cols = ln.split('\t')
        if len(cols) != 3 or not cols[1].isdigit():
            return None
        try: bytes.fromhex(cols[2])
        except ValueError: return None
        bad.append(cols)
    return bad


def check_formats(dirs):
    """Each extracted image's files whose bytes do not start as their names promise (romfs_image.format_mismatches: a .zs file that is not a zstd stream) stop the build, as a damaged
    NSP does: a NUP or a dump folder carries no NCA hashes, so this is where its damage shows. ALLOW_DAMAGED lists them and goes on. A NUP of Ocarina of Time held three .zs
    textures beginning with 12,288 zero bytes; the game asked for one again on every pass of its background loader (412% CPU on the Mac; PR #1530). The result is kept beside
    the image (RomFS.img.formats) with its file identity, so an unchanged image is not read again (Ocarina of Time: 102,185 .zs files, 16 s from a USB SSD)"""
    for ver, img in ((ver, img) for ver, d in dirs.items() for img in [d / 'RomFS.img', *sorted((d / pack_nup.PROGRAMS).glob('*.img'))]):   # the other programs' RomFS too
        stamp = img.with_name(img.name + '.formats')
        if img.parent.name == pack_nup.PROGRAMS: ver = f'{ver} program {img.stem}'
        before = romfs_image.file_identity(img)
        ident = json.dumps(before)
        try: lines = stamp.read_text().splitlines()
        except OSError: lines = []
        bad = _parse_formats_stamp(lines, ident)
        if bad is None:
            PROG.add(1); PROG.stage(f'check {ver} files', step='reading file heads', unit='files')
            bad = [(p, str(size), head.hex()) for p, size, head in romfs_image.format_mismatches(img, lambda done, total: PROG.set(done=done, total=total))]
            try: after = romfs_image.file_identity(img)
            except OSError: after = None
            if after != before:
                PROG.end(ok=False)
                raise BuildError(f'{ver}: RomFS image changed while checking file formats: {img}')
            atomic_text(stamp, '\n'.join([ident] + ['\t'.join(b) for b in bad]) + '\n')
            PROG.end(f'{len(bad)} damaged' if bad else 'ok')
        if not bad: continue
        rows = '\n'.join(f'  {p} ({int(size):,} bytes, starts {head or "(nothing)"})' for p, size, head in bad[:20]) + (f'\n  … {len(bad) - 20} more' if len(bad) > 20 else '')
        msg = f'{ver}: {len(bad)} file(s) whose bytes do not start as their names promise (a .zs file that is not a zstd stream), so the game files are damaged:\n{rows}'
        if not ALLOW_DAMAGED: raise BuildError(f'{msg}\nPack again from a good copy of the game (--allow-damaged packs these files as they are)')
        say(f'[RED] {msg}\npacked as they are (--allow-damaged)')


def scan_dump(dump, want=None, package='', program=None, packed_with=None):
    """Select the program of the version to pack; the dump's DLC belongs to the base application.
    For a KaiDump of a Switch 2 Edition (pack_dump.programs: game_switch1/ and game_switch2/), default program selection matches scan_nup:
    the Switch 2 program by default, or program 0 when its profile's program_of names program 0 (unless --program or --title-id asks for the Switch 2 program).
    A Switch 2 program with program_of (or packed_with) matching program 0 lays its RomFS over program 0's (under); other Switch 2 programs keep program 0 beside them in romfs_programs/."""
    try:
        app, vers, dlc = pack_dump.scan(dump)
        progs = pack_dump.programs(dump)
        if progs:
            if program is None:
                sel = max(progs)
                pid = pack_dump.program_id(progs[sel] / 'exefs/main.npdm')
                if want != pid and (first := profile_program_of(pid)) is not None:
                    match = next((i for i, p in sorted(progs.items()) if pack_dump.program_id(p / 'exefs/main.npdm') == first), None)
                    if match is not None: sel, pid = match, first
            else:
                if program not in progs: raise BuildError(f'{dump} holds no program {program}')
                sel = program
                pid = pack_dump.program_id(progs[sel] / 'exefs/main.npdm')
            if package and package != 'v0':
                raise BuildError('the version to pack (-p / PACKAGE) is not in the folder, which holds v0')
            if want is not None and want not in (app, pid):
                raise BuildError(f'no game {want:016X} (--title-id / TITLE_ID) in {dump}, which holds {pid:016X}')
            _, aoc_base = pack_dump.identities(dump, app, vers)
            fam = {'base': progs[sel], 'updates': [], 'dlc': [(tid, None, roms) for tid, roms in dlc.items()], 'dump': True, 'aoc_base': aoc_base}
            if sel != 0:
                if packed_with == app or profile_program_of(pid) == app: fam['under'] = progs[0] / 'romfs'
                else: fam['sibling_romfs'] = {0: progs[0] / 'romfs'}
            return pid, fam
        base = pack_dump.base_of(dump)
        versions = {f'v{v}': src for v, src in vers.items()}
        if base is not None: versions.setdefault('v0', base)
        selected = package or max(versions, key=vnum)
        if selected not in versions: raise BuildError(f'the version to pack (-p / PACKAGE) is not in the folder, which holds {", ".join(sorted(versions, key=vnum))}')
        pid = pack_dump.version_program_id(versions[selected], app)
        _, aoc_base = pack_dump.identities(dump, app, vers)
        if base is not None and pid != app: base = None
        updates = [(v, src) for v, src in sorted(vers.items())
                   if not pack_dump.has_code(src) or pack_dump.version_program_id(src, app) == pid]
    except pack_dump.Error as e: raise BuildError(str(e)) from e
    if want is not None and want not in (app, pid): raise BuildError(f'no game {want:016X} (--title-id / TITLE_ID) in {dump}, which holds {pid:016X}')
    return pid, {'base': base, 'updates': updates, 'dlc': [(tid, None, roms) for tid, roms in dlc.items()], 'dump': True, 'aoc_base': aoc_base}


def extract_dump(ex, name, src, app, total=None, under=None, siblings=None):   # one version of a dump folder (src: base/, updates/<version>/, or game_switch*/) into the layout extract makes; the code modules and the image are kept while unchanged
    dst = ex / name; part = dst / 'RomFS.img.part'
    def poll():
        try: return {'done': part.stat().st_size}
        except OSError: return None
    if total is None:
        total = (pack_dump.layered_size(under, src / 'romfs') if under is not None else tree_size(src / 'romfs')[1]) + sum(tree_size(d)[1] for d in (siblings or {}).values())
    PROG.stage(f'pack {name}', poll=poll, unit='B', total=total, est=True)
    try: pack_dump.pack_version(src, app, dst, say=lambda s: None, under=under, siblings=siblings)
    except pack_dump.Error as e: raise BuildError(str(e)) from e
    PROG.end(amount((dst / 'RomFS.img').stat().st_size, 'B'))
    return dst


TRINITY_SCRIPT = Path('script/lua/bin/release/main/main.blua')
TRINITY_DESCRIPTOR = Path('arc/data.trpfd')


def trinity_refresh_matched(patched):
    match_log = patched / 'main.match.tsv'
    if not match_log.is_file():
        return False
    for line in match_log.read_text().splitlines():
        fields = line.split('\t')
        if len(fields) >= 3 and fields[:2] == ['patch', 'Trinity 60 fps refresh rate'] and fields[2].startswith('0x'):
            return True
    return False


def stage_upgrade_split(game, app, dlc_roms):
    """Reconstruct the native two-program layout for single-program Switch 2 Edition NUPs that flatten program 0's Switch 1 RomFS into program 1's RomFS.img while leaving the upgrade
    add-on separate in aoc/. Without modifying RomFS.img, clone it to romfs_programs/0.img (APFS copy-on-write) and build a minimal RomFS.upgrade_stub.img so program 1 mounts
    conorig: (program 0) and aocup: (the upgrade add-on). Returns (stub, keep_base_shaders), or (None, False) when nothing needs splitting:
    - System/Version.txt + .nrr/*.nrr (Breath of the Wild 04007EF00011E001): .nrr-only stub; split_shaders uses the stub so Switch 1's unused NVN1 shaders are skipped.
    - System/AddressTable + System/RegionLangMask.txt (Super Mario Bros. Wonder 040015100B514001): System/RegionLangMask.txt-only stub; split_shaders keeps the flattened image
      because the Switch 2 profile's Effect, Lib and Layout shader tables include archives from program 0."""
    if not (app & 0xfff) or not dlc_roms:
        return None, False
    source = rfs.source(game)
    if not rfs.is_image(source):
        return None, False
    prog0 = game / pack_nup.PROGRAMS / '0.img'
    staged_mark = prog0.with_name('0.img.staged')
    if prog0.exists() and not staged_mark.is_file():
        return None, False

    stub_tag = stub_files = label = None
    keep_base_shaders = False
    if ((source / 'System/Version.txt').is_file()
            and not (source / 'System/AoCUpgradeVersion.txt').is_file()
            and not (source / 'Model/TexH.sbyml').is_file()
            and (source / '.nrr').is_dir()):
        nrrs = sorted(p for p in (source / '.nrr').iterdir() if p.is_file() and p.name.endswith('.nrr'))
        if nrrs and any((rfs.Path(d) / 'System/AoCUpgradeVersion.txt').is_file() for d in dlc_roms):
            stub_tag = 'upgrade-stub-v1'
            stub_files = [(f'.nrr/{p.name}', p.read_bytes()) for p in nrrs]
            label = '.nrr-only'
    elif ((source / 'System/AddressTable').is_dir()
            and (source / 'System/RegionLangMask.txt').is_file()
            and not (source / 'System/AocUpgradeVersion.txt').is_file()):
        def has_separate_upgrade_tables(d):
            root = rfs.Path(d)
            if not (root / 'System/AocUpgradeVersion.txt').is_file():
                return False
            return any(
                p.is_file() and not (source / sub / p.name).is_file()
                for sub in ('System/AddressTable', 'System/HeapSize')
                if (root / sub).is_dir()
                for p in (root / sub).iterdir()
            )
        if any(has_separate_upgrade_tables(d) for d in dlc_roms):
            stub_tag = 'upgrade-stub-v2'
            stub_files = [('System/RegionLangMask.txt', (source / 'System/RegionLangMask.txt').read_bytes())]
            keep_base_shaders = True
            label = 'System/RegionLangMask.txt-only'
    if stub_files is None:
        return None, False

    source_id = romfs_image.file_identity(source)
    prog0.parent.mkdir(parents=True, exist_ok=True)
    if not (prog0.is_file() and reused(staged_mark, fingerprint(source_id, romfs_image.file_identity(prog0))) is not None):
        part = prog0.with_name('0.img.part')
        part.unlink(missing_ok=True)
        pack_dump.clone(Path(source), part)
        os.replace(part, prog0)
        staged_mark.write_text(f'{fingerprint(source_id, romfs_image.file_identity(prog0))}\n')

    stub = game / 'RomFS.upgrade_stub.img'
    stub_key = stub.with_suffix('.key')
    key_in = fingerprint(stub_tag, source_id, [(rel, hashlib.sha256(b).hexdigest()) for rel, b in stub_files])
    if not (stub.is_file() and reused(stub_key, fingerprint(key_in, romfs_image.file_identity(stub))) is not None):
        with tempfile.TemporaryDirectory(prefix='upgrade-stub-', dir=game) as tmp:
            root = Path(tmp) / 'romfs'
            for rel, data in stub_files:
                dst = root / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_bytes(data)
            part = Path(tmp) / stub.name
            romfs_image.pack(root, part)
            os.replace(part, stub)
        stub_key.write_text(f'{fingerprint(key_in, romfs_image.file_identity(stub))}\n')
    say(f'Switch 2 Edition upgrade pack: staged flattened base RomFS as {pack_nup.PROGRAMS}/0.img and {label} program {app & 0xfff} stub ({stub.name})')
    return rfs.Path(stub), keep_base_shaders


def packed_romfs(repo, game, app, *, trinity_overlay=None, source=None):
    source = rfs.source(game) if source is None else source
    profile = repo / 'dm/games' / f'{app:016X}'
    defaults = profile / 'romfs_defaults'
    files = sorted(p for p in defaults.rglob('*') if p.is_file())
    # REDengine 3 Switch 2 startup reads bin/commandline.txt. Some dumps have the original options at the root instead.
    commandline = Path('bin/commandline.txt')
    redengine_layout = (not (source / commandline).exists() and not (defaults / commandline).is_file()
                        and (source / commandline.name).is_file()
                        and (source / 'bin/gameconf.cfg').is_file() and (source / 'content/content0/shaderswitch2.cache').is_file()
                        and rfs.is_image(source))
    trinity_scripts = (trinity_overlay is not None and rfs.is_image(source)
                       and (source / 'arc/data.trpfs').is_file() and (source / TRINITY_DESCRIPTOR).is_file()
                       and not (source / TRINITY_SCRIPT).exists()
                       and not (source / 'config/trinity_config/data.trowc').exists())
    for name, adapter, path in (('feral_defaults.tsv', feral_defaults, feral_defaults.PATH),
                                ('kt_defaults.tsv', kt_defaults, kt_defaults.PATH),
                                ('ini_defaults.tsv', ini_defaults, None),
                                ('basil_defaults.tsv', basil_defaults, None),
                                ('ue3_defaults.tsv', ue3_defaults, None),
                                ('gro_defaults.tsv', gro_defaults, None)):
        rules = profile / name
        if rules.is_file():
            break
    else:
        if not files and not redengine_layout and not trinity_scripts:
            return source
        adapter, path = None, None
    # The title can have a provisional profile. Keep its native defaults with the title's build inputs in the repository.
    dst = game / 'RomFS.defaults.img'
    stamp = dst.with_suffix('.key')
    source_id = romfs_image.file_identity(source)
    relpaths = [p.relative_to(defaults) for p in files]
    input_files = [Path(romfs_image.__file__), *files]
    if adapter is not None:
        if adapter.__file__ is None:
            raise BuildError(f'{adapter.__name__} has no source file to fingerprint')
        input_files.extend((rules, Path(adapter.__file__)))
    generated_paths = [commandline.as_posix()] if redengine_layout else []
    if trinity_scripts:
        input_files.extend(repo / 'dm/gfx/tools' / name for name in ('trinity_steps.py', 'shader_split.py'))
        generated_paths.extend(p.as_posix() for p in (TRINITY_DESCRIPTOR, TRINITY_SCRIPT))
    inputs = fingerprint(source_id, [p.as_posix() for p in relpaths] + generated_paths, ('files', input_files))
    if dst.is_file() and reused(stamp, fingerprint(inputs, romfs_image.file_identity(dst))) is not None:
        return rfs.Path(dst)

    count, paths, changes, additions, script_changes = 0, [], [], [], []
    try:
        image = rfs.Image(source)
        if trinity_scripts and trinity_overlay is not None:
            with tempfile.TemporaryDirectory(prefix='trinity-steps-', dir=game) as tmp:
                overlay = Path(tmp)
                trinity_overlay(source, overlay)
                if (overlay / TRINITY_SCRIPT).is_file():
                    script_changes.append((image.find(TRINITY_DESCRIPTOR.as_posix()), (overlay / TRINITY_DESCRIPTOR).read_bytes()))
                    additions.append((TRINITY_SCRIPT, (overlay / TRINITY_SCRIPT).read_bytes()))
        if redengine_layout:
            additions.append((commandline, (source / commandline.name).read_bytes()))
        if adapter is not None:
            settings = [line.split('\t') for line in rules.read_text().splitlines() if line.strip() and not line.startswith('#')]
        if adapter is gro_defaults:
            relative, data = gro_defaults.build_overlay(source, settings)
            if data:
                path = relative.as_posix()
                image.find(relative.parent.as_posix())
                try:
                    key = image.find(path)
                except FileNotFoundError:
                    additions.append((relative, data))
                else:
                    entry = image.entry(key)
                    if entry[-2:] != (1, 0) or entry[1] != len(data) or (source / path).read_bytes() != data:
                        raise ValueError(f'{path} already exists with different contents')
        elif adapter is not None:
            count = len(settings) - (path is None)
            if adapter is ue3_defaults:
                paths = ue3_defaults.archive_paths(source, settings)
            elif adapter is ini_defaults:
                paths = [ini_defaults.config_path(settings)]
            else:
                paths = [path if path is not None else basil_defaults.archive_path(settings)]
            for path in paths:
                key = image.find(path)
                if image.entry(key)[-2:] != (1, 0):
                    raise ValueError('the game specification is not an intact file')
                data = (source / path).read_bytes()
                updated = adapter.apply(data, settings)
                if updated != data:
                    changes.append((key, updated))
        for file, relative in zip(files, relpaths):
            try:
                image.find(relative.as_posix())
            except FileNotFoundError:
                image.find(relative.parent.as_posix())
                additions.append((relative, file.read_bytes()))
    except (FileNotFoundError, NotADirectoryError, ValueError) as error:
        say(f'[RED] Cannot set native defaults in {path or profile.name} ({error}). Using the original game image.')
        return source
    if not changes and not additions and not script_changes:
        return source
    with tempfile.TemporaryDirectory(prefix='romfs-defaults-', dir=game) as tmp:
        staged = Path(tmp) / dst.name
        pack_dump.clone(source, staged)
        if romfs_image.file_identity(source) != source_id:
            raise BuildError(f'RomFS changed while preparing game defaults: {source}')
        for key, updated in changes + script_changes:
            romfs_image.replace_file(rfs.Image(staged), key, updated)
        for relative, data in additions:
            image = rfs.Image(staged)
            if relative == TRINITY_SCRIPT and trinity_scripts:
                for directory in reversed(relative.parents):
                    try:
                        image.find(directory.as_posix())
                    except FileNotFoundError:
                        romfs_image.add_directory(image, image.find(directory.parent.as_posix()), directory.name)
                        image = rfs.Image(staged)
            parent = image.find(relative.parent.as_posix())
            romfs_image.add_file(image, parent, relative.name, data)
        os.replace(staged, dst)
    atomic_text(stamp, fingerprint(inputs, romfs_image.file_identity(dst)) + '\n')
    if changes:
        location = paths[0] if len(paths) == 1 else f'{len(paths)} config archives'
        say(f'game defaults: applied {count} native settings in {location}')
    for relative, _ in additions:
        say(f'game defaults: added {relative.as_posix()}')
    return rfs.Path(dst)


def stage_external_dlc(work, source):
    """Pack only the selected directory's current images, in a separate tree from the NSP, dump and NUP extraction cache."""
    dst = work / 'external-dlc'
    tmp = dst.with_suffix('.partial')
    out = dst / 'aoc'
    if any(source.is_relative_to(p.resolve()) for p in (dst, tmp, dst.with_suffix('.old.partial'))):
        raise BuildError(f'--aoc-dir must be outside the DLC staging area: {source}')

    def snapshot(paths):
        return [(p.name, romfs_image.file_identity(p)) for p in paths]

    PROG.stage('stage external DLC', step='checking inputs')
    try:
        images = files_with_suffix(source, '.img')
        inputs = snapshot(images)
        if out.is_dir() and reused(dst / 'inputs.key', fingerprint(source, inputs, snapshot(sorted(out.iterdir())))) is not None:
            PROG.end(f'{len(images)} DLC, reused (inputs unchanged)')
            return out if images else None

        PROG.set(step='copying images')
        rmtree(tmp)
        staged = tmp / 'aoc'
        try:
            staged.mkdir(parents=True)
            for image in images:
                index = image.stem
                if not re.fullmatch(r'[1-9][0-9]{0,3}', index) or int(index) > 2000:
                    raise BuildError(f'--aoc-dir needs images named <index>.img with indices 1 to 2000: {image}')
                target = staged / (index + '.img')
                if target.exists(): raise BuildError(f'--aoc-dir has more than one image for DLC index {index}: {source}')
                shutil.copyfile(image, target)
                try: rfs.Image(target)
                except ValueError as e: raise BuildError(f'invalid RomFS image (--aoc-dir): {image}') from e
            if inputs != snapshot(files_with_suffix(source, '.img')):
                raise BuildError(f'DLC images changed while copying; rebuild when --aoc-dir is stable: {source}')
            (tmp / 'inputs.key').write_text(fingerprint(source, inputs, snapshot(sorted(staged.iterdir()))) + '\n')
            swap_in(tmp, dst)
        finally:
            rmtree(tmp)
    except OSError as e:
        raise BuildError(f'cannot stage DLC from --aoc-dir {source}: {e}') from e
    PROG.end(f'{len(images)} DLC')
    return out if images else None


def extract_aoc(nx, keys, repo, work, app, fam, logs, nsz=None):
    """DLC NSPs in the folder → <id>_build/aoc/<index>.img (the RomFS of each one's data NCA; index = title ID − base − 0x1000, base the application's title ID even for one of its programs,
    app + N, whose DLC are the application's). The host reports these indices as owned and mounts them (DM_AOC_DIR).
    Returns None without DLC. Reused when the DLC NSPs (names, sizes and times) and nx_extract are as at the last extraction (extraction_key) (Monster Hunter Rise: 250 DLC, 30 s),
    and aoc/ holds the files that extraction wrote (names, sizes and times): a NUP or a dump folder packs its DLC into the same aoc/"""
    if fam.get('extracted'):
        out = work / 'aoc'
        if not out.is_dir(): return None
        imgs = files_with_suffix(out, '.img')
        if not imgs: return None
        for img in imgs:
            try: rfs.Image(img)
            except (OSError, ValueError, struct.error) as e: raise BuildError(f'{img}: invalid DLC RomFS image ({e})') from e
        return out
    if not fam['dlc']:
        # Source inputs no longer carry DLC: retire any cached extraction so later repacks, bench.py and regress.py do not mount removed DLC.
        for stale in ('aoc', 'aoc.key', 'aoc.partial', 'aoc.old.partial', 'aoc.sources'):
            rmtree(work / stale)
        return None
    if fam.get('nup'):
        rmtree(work / 'aoc.key')
        PROG.stage('unpack DLC', step='unpacking')
        try: pack_nup.pack_dlc(fam['nup'], app, {tid: k for tid, _, k in fam['dlc']}, work / 'aoc', say=lambda s: None)
        except pack_nup.Error as e: raise BuildError(str(e)) from e
        PROG.end(f'{len(fam["dlc"])} DLC')
        return work / 'aoc'
    if fam.get('dump'):
        rmtree(work / 'aoc.key')
        PROG.stage('pack DLC', step='packing')
        try: pack_dump.pack_dlc(app, {tid: roms for tid, _, roms in fam['dlc']}, work / 'aoc', say=lambda s: None, aoc_base=fam.get('aoc_base'))
        except pack_dump.Error as e: raise BuildError(str(e)) from e
        PROG.end(f'{len(fam["dlc"])} DLC')
        return work / 'aoc'
    tmp, dst = work / 'aoc.partial', work / 'aoc'; rmtree(tmp)
    best = {}   # when one DLC comes in several copies, take the highest version, and the largest of equal versions
    for tid, ver, p in fam['dlc']:
        k = (ver or 0, p.stat().st_size)
        if tid not in best or k > best[tid][0]: best[tid] = (k, p)
    PROG.stage('extract DLC')
    kf = work / 'aoc.key'
    key = extraction_key(repo, 'dlc', [p for _, (_, p) in sorted(best.items())], sorted(best))
    base = app & ~0xFFF   # a program (--program N, or one a launcher's build packs) is app + N: its DLC are numbered from the application, as the game asks for them
    if base != app: key = fingerprint(key, 'indices from the application')   # a program's aoc/ numbered from its own title ID before is made again
    if dst.is_dir() and (note := reused(kf, fingerprint(key, ('stat', dst)))) is not None:
        PROG.end(f'{note}, reused (inputs unchanged)'); return dst
    rmtree(kf)
    for i, (tid, (_, p)) in enumerate(sorted(best.items())):
        idx = tid - base - 0x1000
        src = nsz.resolve(p, logs=logs) if nsz is not None else p
        PROG.set(step='extracting', done=i, total=len(best), unit='DLC')
        say(f'DLC index {idx}: {p.name}')
        run([nx, keys, '--aoc', src, tmp / f'{idx}.img', '--romfs-image', f'{tid:016x}'], logs / f'aoc_{idx}.log')   # the DLC by its content meta's title ID: a merged package holds several
    swap_in(tmp, dst)
    kf.write_text(f'{fingerprint(key, ("stat", dst))}\n{len(best)} DLC\n')
    PROG.end(f'{len(best)} DLC')
    return dst


def build_mismatch(d, name, g):   # the modules of an extraction whose build ID is not the one the profile's build row of that version registers ([] = the registered build)
    want = g.builds().get(name)
    if want is None: return [f'{name} has no build row']
    return [f'{m} {build_id(d / "ExeFS" / m)} (registered {bid})' for m, bid in want.items() if m != 'display' and build_id(d / 'ExeFS' / m) != bid]


def patch_files(repo, exe_dir, mods, game_id=None):
    """The patch files that name one of the modules' builds (dm/tools/sdk_patches.py, dm/games/*/patches.py): patch_nso.py loads them all but applies only those of a module's
    build ID. The selected game's file also counts for unknown builds: it may supply MATCH_CUTS. Another game's rules do not change this game's rewrite. sdk_patches.py always counts:
    its MATCH_CUTS are SDK-wide and apply to builds it does not name, as engine_patches.py's (engine-wide) do. The patches.py of profiles in DM_GAMES_DIR (a provisional profile's) count too, as patch_nso.py loads them"""
    ids = {build_id(exe_dir / m) for m in mods}
    selected = Path(game_id).name if game_id else None
    extra = [p for d in gamemod.extra_dirs() for p in sorted(d.glob('*/patches.py'))]
    shared = [repo / 'dm/tools/sdk_patches.py', repo / 'dm/tools/engine_patches.py']   # their MATCH_CUTS apply to every game's module of a kind
    files = {}
    for p in shared + sorted((repo / 'dm/games').glob('*/patches.py')) + extra: files.setdefault(p.resolve(), p)
    return [p for p in files.values()
            if p in shared or p.parent.name == selected or any(i in p.read_text(errors='replace') for i in ids)]


def _nrr_files(romfs):
    out = []
    for dp, _, fs in rfs.walk(romfs):
        for name in fs:
            if not name.endswith('.nrr'): continue
            p = rfs.Path(dp) / name
            if p.is_file(): out.append(p)
    return sorted(out)


def resolve_exefs_patches(cli_dirs, setting_spec='', env_spec: str | None = None):
    """Resolve and validate ExeFS code patch folders in priority order (CLI > setting > DM_EXEFS_PATCHES).

    Returns a colon-separated string of resolved folder paths, or '' when none are configured."""
    raw = []
    if cli_dirs:
        for item in cli_dirs:
            raw.extend(exefs_patch.split_dirs(item))
    else:
        raw.extend(exefs_patch.split_dirs(setting_spec or env_spec))
    resolved = []
    for item in raw:
        p = Path(item).expanduser().resolve()
        if not p.is_dir():
            raise BuildError(f'--exefs-patches / DM_EXEFS_PATCHES folder does not exist: {p}')
        resolved.append(str(p))
    return ':'.join(resolved)


def resolve_romfs_overlays(cli_dirs):
    """RomFS mod folders (--romfs-overlay), each a RomFS root as DM_ROMFS_OVERLAY names one, in priority order (the first wins).

    Returns a colon-separated string of resolved folder paths, or '' when none are given."""
    resolved = []
    for item in cli_dirs or []:
        for d in exefs_patch.split_dirs(item):
            p = Path(d).expanduser().resolve()
            if not p.is_dir():
                raise BuildError(f'--romfs-overlay folder does not exist: {p}')
            resolved.append(str(p))
    return ':'.join(resolved)


def warn_unmatched_exefs_patches(exefs_spec, patched_dirs, exe_dirs=()):
    """Emit a [RED] warning when --exefs-patches / DM_EXEFS_PATCHES matched zero modules across the build."""
    if not exefs_spec:
        return False
    if any(any(Path(d).glob('*.exefs.tsv')) for d in patched_dirs if d and Path(d).is_dir()):
        return False
    bids = []
    for ed in exe_dirs:
        main_nso = Path(ed) / 'main'
        if main_nso.is_file():
            try:
                bids.append(build_id(main_nso)[:16].upper())
            except OSError:
                pass
    bid_note = f' (main build ID: {", ".join(bids)})' if bids else ''
    say(f'[RED] ExeFS code patches ({exefs_spec}) matched no module in this build{bid_note}: check that the folder holds .ips/.pchtxt files for this game version')
    return True


def collect_nros(py, repo, romfs, dst, env, logs, dlc_roms=()):
    """The NROs a game registers in NRR files (RomFS *.nrr) and loads at run time with nn::ro, found by their SHA-256 as loose files or inside the RomFS's or DLC's archives (dm/tools/nro_collect.py):
    {module name: NRO path}, {} for a game without NRRs. The host maps their rewritten copies at start and loads one when the game asks (loader.c "NRO modules"; Super Smash Bros. Ultimate:
    98 in data.arc). Reused while the NRRs, RomFS/DLC trees and collection tools are unchanged"""
    nrrs = _nrr_files(romfs) + [p for d in dlc_roms for p in _nrr_files(rfs.Path(d))]   # Super Smash Bros. Ultimate keeps them in a folder named .nrr
    kf = dst.with_name(dst.name + '.key')
    if not nrrs:
        rmtree(dst); rmtree(kf)   # an update can remove its NRRs: do not carry the previous manifest into the rewrite
        return {}
    key = fingerprint(('files', nrrs + [repo / f for f in ('dm/tools/nro_collect.py', 'dm/tools/decomp.py', 'dm/tools/nso_syms.py', 'dm/gfx/tools/smash_arc.py', 'dm/tools/romfs.py',
                                                           'dm/tools/hovercraft.py')]), ('tree', romfs), *dlc_inputs(dlc_roms))
    if not ((dst / 'nro.tsv').is_file() and reused(kf, key) is not None):
        tmp = dst.with_name(dst.name + '.partial'); rmtree(tmp)
        PROG.set(step=f'finding the NROs {len(nrrs)} NRR files register')
        cmd = [py, repo / 'dm/tools/nro_collect.py', romfs, tmp, '--missing-ok']
        for d in dlc_roms:
            cmd += ['--extra', d]
        run(cmd, logs / 'nro_collect.log', env=env)
        rmtree(kf); swap_in(tmp, dst); kf.write_text(f'{key}\n')
    # rows named 'refused' are online SDKs the host never loads (Epic Online Services): listed for the host's log, not rewritten
    return {l.split('\t')[0]: dst / (l.split('\t')[0] + '.nro') for l in (dst / 'nro.tsv').read_text().splitlines() if l and not l.startswith('#') and not l.startswith('refused\t')}


def provisional_modules(g, exe_dir, nros):
    """modules of a provisional profile once the NROs are collected, and the build row of this ExeFS's main: the subsdks the NROs import from, which the survey could not see
    (dm/games/profile_guess.py nro_modules; Portal's movie module and GLSLC), go into modules, and that row names every module of modules this ExeFS has, with its build ID.
    The host loads the modules of the row for main's build (game.py build_modules, main.c profile_modules): a module in modules alone stayed unloaded (Mario Golf: Super Rush's movie
    module, black at its opening movie, PR #2215). The row is completed on every build, not only when a module is added, so a profile written before is repaired; another version's
    row (a provisional profile is reused for the versions packed from its folder) is left as it is. Returns the profile, reloaded"""
    add = pg.nro_modules(exe_dir, nros, g.words('modules')) if nros else {}
    mods = sorted(set(g.words('modules')) | set(add), key=pg.load_order)
    ex = Path(exe_dir); bid = build_id(ex / 'main') if (ex / 'main').is_file() else None
    def row(lines):   # the row of this main's build, completed
        out = []
        for line in lines:
            c = [x.strip() for x in line.split('\t')]
            if c[0] == 'build' and len(c) >= 3 and f'main={bid}' in c[3:]:
                have = {x.split('=', 1)[0] for x in c[3:]}
                if miss := [m for m in mods if m not in have and (ex / m).is_file()]:
                    say(f'build {c[1]}: the row gains {" ".join(miss)}, which modules lists (the host loads what the row names)')
                    line = '\t'.join(c + [f'{m}={build_id(ex / m)}' for m in miss])
            out.append(line)
        return out
    why = ', '.join(f'{m} ({k})' for m, k in add.items())
    if add: say(f'modules {" ".join(mods)}: the NROs the game loads import from {why}')
    return set_keys(g, {'modules': (' '.join(mods), f'the NROs the game loads at run time import from {why}, which main does not')} if add else {}, 'After the NRO collection', edit=row)


def ensure_arm32_xlate(repo, dst_dir, logs):
    """Compile dm/tools/arm32_xlate.c on demand into dst_dir/arm32_xlate and reuse when inputs match."""
    src = repo / 'dm/tools/arm32_xlate.c'
    hdr = repo / 'dm/host/arm32.h'
    exe = dst_dir / 'arm32_xlate'
    kf = dst_dir / 'arm32_xlate.key'
    key = fingerprint(('files', [src, hdr]))
    if exe.is_file() and reused(kf, key) is not None:
        return exe
    dst_dir.mkdir(parents=True, exist_ok=True)
    tmp = dst_dir / 'arm32_xlate.partial'
    run(['clang', '-O2', '-Wall', '-Wextra', '-Wno-unused-function', f'-I{repo / "dm/host"}', str(src), '-o', str(tmp)], logs / 'build_arm32_xlate.log')
    tmp.replace(exe)
    kf.write_text(f'{key}\n')
    return exe


def rewrite(py, repo, exe_dir, out, env, logs, g, provisional=False, *, romfs=None, dlc_roms=()):
    """patch_nso.py (or arm32_xlate for 32-bit ARM titles) on every code module, each with its log, as many at once as the Mac has cores.
    The modules are the profile's and the NROs the game registers (collect_nros; nro.tsv beside them lists those); a provisional profile first gets the subsdks those NROs import from, and its build row every module it lists (provisional_modules).
    Reused when the modules, rewriter/translator and inputs are unchanged. Returns the profile"""
    import capstone
    try: workers = int(env['DM_REWRITE_J']) if env.get('DM_REWRITE_J') else None
    except ValueError: raise BuildError('DM_REWRITE_J must be a positive integer') from None
    if workers is not None and workers < 1: raise BuildError('DM_REWRITE_J must be a positive integer')
    PROG.stage('rewrite', step='checking the inputs')
    is_arm32 = 'pg' in globals() and not pg.aarch64(exe_dir / 'main.npdm')
    nro_dir = out.with_name('nro_' + out.name.removeprefix('patched_'))
    nros = {} if is_arm32 else collect_nros(py, repo, romfs if romfs is not None else rfs.source(exe_dir.parent), nro_dir, env, logs, dlc_roms=dlc_roms)
    if provisional and not is_arm32: g = provisional_modules(g, exe_dir, nros)
    mods = g.modules_in(exe_dir)   # a version may lack a module of the profile another version has (game.py build_modules)
    manifest = nro_dir / 'nro.tsv'
    src = {m: exe_dir / m for m in mods} | nros
    names = list(src)
    kf = out.with_name(out.name + '.key')
    if is_arm32:
        key = fingerprint(('files', [repo / 'dm/tools/arm32_xlate.c', repo / 'dm/tools/arm32_thumb.py', repo / 'dm/host/arm32.h'] + list(src.values())), names, 'arm32')
        if rewrite_outputs_complete(out, names, False, arm32=True) and reused(kf, key) is not None:
            PROG.end(f'{", ".join(mods)} (arm32), reused (inputs unchanged)')
            return g
        xlate = ensure_arm32_xlate(repo, out.parent, logs)
        tmp = out.with_name(out.name + '.partial'); rmtree(tmp); tmp.mkdir(parents=True); logs.mkdir(parents=True, exist_ok=True)
        PROG.set(step=', '.join(mods) + ' (arm32)', done=0, total=len(names), unit='modules')
        cores = max(2, os.cpu_count() or 4)
        try:
            proc_group.run_parallel(
                names, cores,
                lambda m: [py, str(repo / "dm/tools/arm32_thumb.py"), str(xlate), str(src[m]), str(tmp / m)],
                lambda m: logs / f'rewrite_{m}.log',
                env=env, tool='arm32_xlate',
                on_done=lambda done: PROG.set(done=done),
            )
        except proc_group.ParallelError as e:
            PROG.end(ok=False)
            with open(e.log, errors='replace') as lf: tail = ''.join(collections.deque(lf, maxlen=40)).rstrip('\n')
            PROG.say(f'---- last lines of {e.log} ----\n' + tail)
            raise BuildError(f'arm32_xlate exit code {e.returncode} on {e.item} (full output: {e.log})') from None
        missing = missing_rewrite_outputs(tmp, names, False, arm32=True)
        if missing:
            PROG.end(ok=False)
            raise BuildError(f'arm32_xlate finished without expected outputs: {", ".join(missing)}')
        rmtree(kf); swap_in(tmp, out); kf.write_text(f'{key}\n')
        PROG.end(', '.join(mods) + ' (arm32)')
        return g
    # the repository profile's build rows decide which builds the rewriter treats as the game's own (SDK-wide function patches skip those), so they are inputs too
    try: own = [l for l in (repo / 'dm/games' / Path(env.get('DM_GAME') or '-').name / 'game.tsv').read_text(encoding='utf-8').splitlines() if l.startswith('build\t')]
    except OSError: own = []
    exefs_files, exefs_entries = exefs_patch.folder_fingerprint_inputs(env.get('DM_EXEFS_PATCHES'))
    key = fingerprint(('files', rewriter_tool_files(repo, patch_files(repo, exe_dir, mods, env.get('DM_GAME'))) + list(src.values()) + ([manifest] if manifest.is_file() else [])), names, capstone.__version__,
                      {k: env.get(k) for k in ('DM_PATCH_FRONT', 'DM_GAME', 'DM_EXEFS_PATCHES')}, own,
                      ('files', exefs_files), exefs_entries)
    if rewrite_outputs_complete(out, names, manifest.is_file()) and reused(kf, key) is not None:
        PROG.end(f'{", ".join(mods)}{f" and {len(nros)} NROs" if nros else ""}, reused (inputs unchanged)')
        return g
    tmp = out.with_name(out.name + '.partial'); rmtree(tmp); tmp.mkdir(parents=True); logs.mkdir(parents=True, exist_ok=True)
    if manifest.is_file(): shutil.copyfile(manifest, tmp / 'nro.tsv')   # refused-only manifests preserve the game's offline registration path too
    PROG.set(step=', '.join(mods) + (f' and {len(nros)} NROs' if nros else ''), done=0, total=len(names), unit='modules')
    cores = max(2, os.cpu_count() or 4)
    jobs = max(1, min(cores, 2 * cores // max(1, len(names))))   # patch_nso.py workers per module, so parallel rewrites don't oversubscribe
    rewrite_env = dict(env, DM_REWRITE_J=str(workers if workers is not None else jobs))
    try:
        proc_group.run_parallel(
            names, cores,
            lambda m: [str(py), str(repo / 'dm/tools/patch_nso.py'), str(src[m]), str(tmp), m],
            lambda m: logs / f'rewrite_{m}.log',
            env=rewrite_env, tool='patch_nso.py',
            on_done=lambda done: PROG.set(done=done),
        )
    except proc_group.ParallelError as e:
        PROG.end(ok=False)
        with open(e.log, errors='replace') as lf: tail = ''.join(collections.deque(lf, maxlen=40)).rstrip('\n')
        PROG.say(f'---- last lines of {e.log} ----\n' + tail)
        why = (f'patch_nso.py exit code {e.returncode} on {e.item}' if e.returncode
               else f'patch_nso.py exited on {e.item}, but {proc_group.describe(e.stragglers)} still ran {e.drain:g} s later and was stopped: what it writes may be incomplete')
        raise BuildError(f'{why} (full output: {e.log})') from None
    missing = missing_rewrite_outputs(tmp, names, manifest.is_file())
    if missing:
        PROG.end(ok=False)
        raise BuildError(f'patch_nso.py finished without expected outputs: {", ".join(missing)}')
    rmtree(kf); swap_in(tmp, out); kf.write_text(f'{key}\n')
    PROG.end(', '.join(mods) + (f' and {len(nros)} NROs' if nros else ''))
    return g


NRO_CAPTURE_SECS = 120   # Mario Tennis Fever's boot stub decodes its 24.7 MB NRO in under a second, with a cold file cache far less than this


def capture_shmap(g, rd):   # a readable shader map for a build-time Mac host boot: the profile's when present, else an empty map in the run folder (registered profiles without committed tables)
    p = g.table('shader_map.tsv')
    if p.is_file(): return p
    p = rd / 'shader_map.tsv'; p.write_text(EMPTY_TABLES['shader_map.tsv'])
    return p


def capture_nro(py, repo, exe_dir, out, nro_dir, env, logs, g, provisional, *, romfs=None, aoc=None, dlc_roms=()):
    """An NRO its NRR registers and no file holds (nro_collect.py's missing.tsv): the game decodes it at run time, so boot the rewritten modules with DM_NRO_CAPTURE (dm/host/hle_ro.c), which writes the image
    of the first LoadModule the host has no rewritten copy of, by its SHA-256, and ends the run. That image joins the collected NROs, kept for the next build as they are, and the rewrite runs again with it.
    Mario Tennis Fever: main is a boot stub, and the game's code is one NRO in main's data segment. Returns the profile"""
    missing = nro_dir / 'missing.tsv'
    work = out.parent
    cap, rd, log = nro_dir / 'capture.partial', work / 'tmp/nro_run', logs / 'nro_capture.log'
    noted = set()
    while True:
        if not missing.is_file(): return g
        missing_hashes = dict(l.split('\t') for l in missing.read_text().splitlines() if l)
        optional = set(g.words('nro_optional', ''))
        want = {h: name for h, name in missing_hashes.items() if h not in optional}
        for h in sorted((optional & missing_hashes.keys()) - noted):
            noted.add(h)
            say(f'optional NRO {missing_hashes[h]} ({h[:16]}…) is absent from the supplied files')
        if not want: return g
        PROG.add(2); PROG.stage('NRO capture', step='building the Mac host')   # and the rewrite again
        host = build_mac_host(repo, work / 'tools/dmhost', env, logs, g)
        rmtree(cap); rmtree(rd); cap.mkdir(parents=True)
        for d in ('save', 'temp'): (rd / d).mkdir(parents=True)
        PROG.set(step='booting the game')
        say(f'{len(want)} registered NRO(s) in no file: booting the game in the Mac host to capture what it decodes at run time')
        henv = dict(env, DM_ROMFS=str(romfs if romfs is not None else rfs.source(exe_dir.parent)), DM_SAVE=str(rd / 'save'), DM_TEMP=str(rd / 'temp'), DM_MSL_DIR=str(rd / 'msl'), DM_NVN_SHMAP=str(capture_shmap(g, rd)), DM_NRO_CAPTURE=str(cap))
        if aoc: henv['DM_AOC_DIR'] = str(aoc)
        boot_mac(host, out, henv, rd, log, NRO_CAPTURE_SECS, lambda: bool(files_with_suffix(cap, '.nro')))
        got = files_with_suffix(cap, '.nro')   # not cap.glob: on an exFAT drive the AppleDouble `._<sha>.nro` beside the capture sorts first
        if not got or got[0].stem not in missing_hashes:
            PROG.end(ok=False)
            with open(log, errors='replace') as f: tail = ''.join(collections.deque(f, maxlen=40)).rstrip('\n')
            PROG.say(f'---- last lines of {log} ----\n' + tail)
            raise BuildError(f'the game loaded none of the {len(want)} NRO(s) its NRR registers and no file holds, first {next(iter(want))} (host output: {log})')
        sha = got[0].stem; manifest = nro_dir / 'nro.tsv'
        rows = [l for l in manifest.read_text().splitlines() if l]
        name = f'nro{sum(1 for l in rows if not l.startswith(("#", "refused")))}'
        shutil.move(got[0], nro_dir / f'{name}.nro')
        manifest.write_text('\n'.join(rows + [f'{name}\t{sha}\t{(nro_dir / f"{name}.nro").stat().st_size}\t{missing_hashes.pop(sha)}\tcapture']) + '\n')
        missing.write_text(''.join(f'{h}\t{n}\n' for h, n in missing_hashes.items()))
        rmtree(cap); rmtree(rd)
        PROG.end(f'{name}, {(nro_dir / f"{name}.nro").stat().st_size / 2**20:.1f} MB')
        g = rewrite(py, repo, exe_dir, out, env, logs, g, provisional, romfs=romfs, dlc_roms=dlc_roms)


def captured_nros(patched):   # the folder of the NROs of a build that captured some (capture_nro): the shader split reads them, as it reads main, and the file table of Camelot's archive is in one
    d = patched.with_name('nro_' + patched.name.removeprefix('patched_'))
    try: return d if any(l.endswith('\tcapture') for l in (d / 'nro.tsv').read_text().splitlines()) else None
    except OSError: return None


GLSLC_SECS = 30   # the longest capture run: Three Houses compiles its 9 shaders within 1.2 s of boot, and the run stops as soon as every file the profile names is there
GLSLC_KEYS = '5:A*7/4'   # A every 4 s from 5 s on during the capture run (DM_KEYS): Crash Team Racing Nitro-Fueled compiles its two run-time programs only once its title screen has had a
# button press (0 in 200 s without input, both 3 s after the first A); the run keeps its own save and temporary storage, so whatever the presses choose is thrown away with them


def glslc_wanted(g):   # the capture files the profile's shader map was built from (column 5: /glslc_capture/<name>#GLSLC@…); None when the map names no captures
    try: t = g.table('shader_map.tsv').read_text(errors='replace')
    except OSError: return None
    return set(re.findall(r'/glslc_capture/([0-9a-f]{16}\.glslc)#', t)) or None


def glslc_done(d):   # capture files written whole: a GLSLC output (magic 0x19866891) holds its own length at +0x44
    out = set()
    try: names = [n for n in os.listdir(d) if n.endswith('.glslc')]
    except OSError: return out
    for n in names:
        try: b = (d / n).read_bytes()
        except OSError: continue
        if len(b) >= 0x48 and b[:4] == b'\x91\x68\x86\x19' and struct.unpack_from('<I', b, 0x44)[0] == len(b): out.add(n)
    return out


def apple_silicon():
    """On macOS an arm64 process already proves Apple silicon, without spawning sysctl (a Seatbelt sandbox may refuse hw.optional.arm64 with "Operation not permitted").
    For x86_64 Python, hw.optional.arm64 is 1 under Rosetta on Apple silicon (so check_native_python() names Rosetta) and missing on an Intel Mac"""
    if sys.platform != 'darwin': return False
    if os.uname().machine == 'arm64': return True
    return subprocess.run(['sysctl', '-n', 'hw.optional.arm64'], capture_output=True, text=True).stdout.strip() == '1'


HOST_DIRS = ('dm/host', 'dm/gfx', 'dm/gfx/nvn', 'dm/gfx/nvn/include', 'dm/gfx/tex', 'dm/gfx/vk', 'dm/gfx/gl')   # the folders the host's compile lines take their sources and headers from (dm/host/Makefile SRC, GFX)


def build_mac_host(repo, out, env, logs, g):
    """The universal Mac host into out (dm/host/gen/dmhost, one shared object tree for all games) plus this profile's runtime game_profile.tsv beside it.
    Reused when the compile lines and their inputs (the source files of HOST_DIRS, the chain header dm/gfx/nvn/dmsh_chain.h among them, host_msl_gen.h, arm32_bridges_gen.h,
    libvpx, dav1d, opus, spirv_cross and third-party headers, the compiler and macOS SDK) match the last build and out is still the program it wrote. Profile-only edits update game_profile.tsv without recompiling the host."""
    if not apple_silicon(): raise BuildError('this step boots the game in the Mac host, which runs the game\'s own arm64 code natively: it needs a Mac with Apple silicon, and this Mac has an Intel processor')
    host = repo / 'dm/host'
    run(['make', '-s', f'GAME={g.id}', 'game_profile', 'host_headers', 'gen/vpx/libvpx.a', 'gen/dav1d/libdav1d.a', 'gen/opus/libopus.a', 'gen/spirv_cross/libspirv_cross.a'], logs / 'mac_host_make.log', env=env, cwd=host)
    built = host / 'gen/dmhost'
    dry = subprocess.run(['make', '-n', '-B', 'CCACHE=', 'gen/dmhost'], env=env, cwd=host, capture_output=True, text=True)
    cmd = [l for l in dry.stdout.splitlines() if l.startswith('clang') and (' -o gen/obj/' in l or ' -o gen/dmhost ' in l)]   # the host's compiles and its link, not the libraries'
    if not any(' -o gen/dmhost ' in l for l in cmd): raise BuildError(f'make -n gave no link line for the Mac host: {dry.stderr.strip()[-500:]}')
    kf, tp = out.with_name(out.name + '.key'), repo / 'dm/third_party'
    srcs = [p for d in HOST_DIRS for p in sorted((repo / d).iterdir()) if p.is_file() and p.suffix in ('.c', '.m', '.mm', '.cpp', '.h', '.hpp', '.S', '.inc')]
    tp_hdrs = [tp / d / rel for d in ('vulkan-headers/include', 'libvpx/vpx', 'dav1d/include', 'opus/include') for rel, _ in files_under(tp / d)]
    if (tp / 'spirv-cross').is_dir():
        tp_hdrs += [p for p in sorted((tp / 'spirv-cross').iterdir()) if p.is_file() and p.suffix in ('.h', '.hpp')]
    base_key = fingerprint(cmd, ('files', [host / 'gen/msl-macosx/host_msl_gen.h', host / 'gen/arm32_bridges_gen.h', host / 'gen/vpx/libvpx.a', host / 'gen/dav1d/libdav1d.a', host / 'gen/opus/libopus.a', host / 'gen/spirv_cross/libspirv_cross.a', tp / 'stb_vorbis/stb_vorbis.c', *tp_hdrs]), ('files', srcs),
                           [p.relative_to(tp).as_posix() for p in tp_hdrs], ('cmd', ['clang', '--version']), ('cmd', ['xcrun', '--show-sdk-build-version']), env=env)
    def key(): return fingerprint(base_key, ('files', [out]))
    def sync_profile():
        src_prof = host / f'gen/{g.id}/game_profile.tsv'
        if src_prof.is_file():
            dst_prof = out.with_name('game_profile.tsv')
            out.parent.mkdir(parents=True, exist_ok=True)
            data = src_prof.read_bytes()
            if not (dst_prof.is_file() and dst_prof.read_bytes() == data):
                tmp = dst_prof.with_name(dst_prof.name + '.partial')
                tmp.write_bytes(data); os.replace(tmp, dst_prof)
    if out.is_file() and reused(kf, key()) is not None:
        sync_profile()
        return out
    rmtree(kf); out.parent.mkdir(parents=True, exist_ok=True)
    run(['make', '-s', 'gen/dmhost'], logs / 'mac_host_build.log', env=env, cwd=host)
    part, dsym = out.with_name(out.name + '.partial'), Path(f'{out}.dSYM')
    shutil.copy2(built, part); os.replace(part, out)
    rmtree(dsym)
    if Path(f'{built}.dSYM').is_dir(): shutil.copytree(f'{built}.dSYM', dsym)   # crash reports and lldb read it beside the program
    sync_profile()
    kf.write_text(f'{key()}\n')
    return out


def boot_mac(host, patched, henv, rd, log, secs, done=lambda: False, *, group=False):
    """Boot the game in the Mac host (headless and silent: no DM_WINDOW, no DM_AUDIO) with its output in log, until done() says so, the host exits, or secs pass;
    then SIGTERM (the host's graceful exit), a kill 5 s later. Returns the host's exit code, None when it was still running"""
    t0 = time.time()
    with open(log, 'w') as f, contextlib.ExitStack() as stack:
        args = [str(host), str(patched)]
        run_group = stack.enter_context(proc_group.Group(args, env=henv, cwd=rd, stdout=f, stderr=subprocess.STDOUT)) if group else None
        p = run_group.p if run_group else subprocess.Popen(args, env=henv, cwd=rd, stdout=f, stderr=subprocess.STDOUT)
        try:
            while not done() and p.poll() is None and time.time() - t0 < secs: time.sleep(0.25)
        finally:
            rc = p.poll()
            if run_group:
                run_group.stop()
            elif rc is None:
                p.terminate()
                try: p.wait(5)
                except subprocess.TimeoutExpired: p.kill(); p.wait()
    return rc


def host_stopped(log, rc, secs):   # a capture run whose host stopped by itself before the capture was complete: the game crashed or gave up, and the IPA will too (a provisional profile's IPA is still built)
    with open(log, errors='replace') as f: tail = ''.join(collections.deque(f, maxlen=12)).rstrip('\n')
    PROG.say(f'[RED] the game stopped after {secs:.0f} s in the Mac host (exit {rc}): its shaders are incomplete and the IPA will not get further; ---- last lines of {log} ----\n'
             + tail)


def gl_capture_keys(d):
    """Sorted non-empty GL capture filenames (<16 hex>.vert / .frag) in d."""
    out = []
    for k in sorted(capture_done(d, 'gl')):
        try:
            if (d / k).stat().st_size > 0: out.append(k)
        except OSError: pass
    return out


def record_gl_capture(g, cap, reason='during GLSLC boot'):
    """Record captured non-empty GLSL stage filenames into a provisional or derived profile's gl_capture.tsv."""
    keys = gl_capture_keys(cap)
    if not keys: return []
    atomic_text(g.dir / 'gl_capture.tsv',
                f'# GLSL shader stages captured {reason} (scripts/build_ipa_from_nsp.py)\n'
                '# <key>.vert / <key>.frag, key = sha256(GLSL)[:16]\n'
                + '\n'.join(keys) + '\n')
    return keys


def glslc_log_saw_gl_shaders(log):
    """True when a glslc_capture.log recorded non-empty OpenGL shaders missing from the library."""
    try: text = Path(log).read_text(errors='replace')
    except OSError: return False
    return bool(re.search(r'\[gl\] \[RED\] (?:vertex|fragment) shader [0-9a-f]{16} \([1-9]\d* bytes of GLSL\) is not in the library', text))


def _finish_glslc_gl_capture(gl_cap, d, g):
    keys = gl_capture_keys(gl_cap)
    if not keys:
        rmtree(gl_cap)
        return []
    keep = set(keys)
    for p in list(gl_cap.iterdir()):
        if p.name not in keep: rmtree(p)
    swap_in(gl_cap, d / 'gl_capture')
    record_gl_capture(g, d / 'gl_capture')
    say(f'captured {len(keys)} supplemental GLSL shader{"s" if len(keys) != 1 else ""} during GLSLC boot → {d / "gl_capture"}')
    return keys


def capture_glslc(repo, dirs, pkg_ver, patched, work, env, logs, g, *, capture_gl=False):
    """A game that compiles some shaders at run time with its own GLSLC (Fire Emblem: Three Houses; profile_guess.py shader_sources), so no game file holds them. The game boots in the Mac host
    (headless and silent) with DM_GLSLC_CAPTURE (dm/host/hle_glslc.c), which writes each output to <version dir>/glslc_capture, where shader_split.py reads them; the outputs are the same on every run.
    dirs: {shader version: its extraction}; a folder that already holds every file the profile's shader map names is reused.
    The source/import heuristic can also detect a compiler used only on cache misses. With no output captured in a surviving boot, return the submitted shader keys for
    verification against the offline split (check_glslc_coverage). Known capture files remain required. This proves coverage of the observed boot only, not later gameplay.
    When capture_gl is set (a provisional or derived profile with no gl_capture.tsv yet), DM_GL_CAPTURE runs alongside DM_GLSLC_CAPTURE so hybrid NVN+OpenGL games (Carbon Engine, SWD3engine)
    capture their startup GLSL stages in the same boot without affecting NVN-only games."""
    want = glslc_wanted(g)
    todo = [v for v, d in dirs.items() if not (glslc_done(d / 'glslc_capture') >= want if want else glslc_done(d / 'glslc_capture'))]
    PROG.stage('GLSLC capture')
    if not todo:
        say(f'reusing the captured run-time shaders: {", ".join(str(d / "glslc_capture") for d in dirs.values())}')
        PROG.end('reused'); return
    if todo != [pkg_ver]: raise BuildError(f'the run-time shader capture runs the packed version {pkg_ver}\'s code; {", ".join(v for v in todo if v != pkg_ver)} needs a capture of its own')
    secs, keys, keyboard = GLSLC_SECS, GLSLC_KEYS, ''
    route = g.get('glslc_capture_route', '')
    if route:
        duration, _, input_steps = route.partition('\t')
        keys, _, keyboard = input_steps.partition('\t')
        if not duration.isdecimal() or int(duration) < 1 or not keys:
            raise BuildError(f'{g.id}: glslc_capture_route needs seconds, DM_KEYS and optional keyboard text in separate columns')
        secs = int(duration)
    PROG.set(step='building the Mac host')
    host = build_mac_host(repo, work / 'tools/dmhost', env, logs, g)
    d = dirs[pkg_ver]; cap, rd, log = d / 'glslc_capture.partial', work / 'tmp/glslc_run', logs / 'glslc_capture.log'
    gl_cap = (d / 'gl_capture.partial') if capture_gl else None
    rmtree(cap); rmtree(rd)
    if gl_cap is not None: rmtree(gl_cap); gl_cap.mkdir(parents=True)
    for s in ('save', 'temp'): (rd / s).mkdir(parents=True)
    # Only builds with no required captures can prove offline coverage. An empty map exposes submitted keys even if a previous split knows them.
    shmap = g.table('shader_map.tsv')
    if not want:
        shmap = rd / 'shader_map.tsv'
        shmap.write_text('# GLSLC capture: observe submitted shaders\n')
    # everything the run writes stays in <id>_build (DM_ROOT is already there): a fresh save and temporary storage, no shader libraries yet, the observation map (the host looks beside itself by default)
    henv = dict(env, DM_ROMFS=str(rfs.source(d)), DM_SAVE=str(rd / 'save'), DM_TEMP=str(rd / 'temp'), DM_MSL_DIR=str(rd / 'msl'), DM_NVN_SHMAP=str(shmap), DM_GLSLC_CAPTURE=str(cap), DM_KEYS=keys)
    if gl_cap is not None: henv['DM_GL_CAPTURE'] = str(gl_cap)
    if keyboard: henv['DM_KBD'] = keyboard
    PROG.set(step='booting the game', done=0, total=len(want) if want else None, unit='shaders')
    say(f'booting the game in the Mac host to capture the shaders it compiles at run time → {d / "glslc_capture"}')
    t0 = time.time()
    def done():   # every file the profile names is there (Three Houses: within its first frames)
        got = glslc_done(cap); PROG.set(done=len(got & want if want else got))
        return bool(want and got >= want)
    try:
        rc = boot_mac(host, patched, henv, rd, log, secs, done)
        got = glslc_done(cap)
        if rc is not None and not (want and got >= want): host_stopped(log, rc, time.time() - t0)
        if not route and not want and not got and rc is None and not any(cap.glob('*.glslc')):
            text = log.read_text(errors='replace')
            observed = set(re.findall(r'\[RED\] shader ([0-9a-f]{16}) is not in the shader map', text))
            if observed and '[RED] glslc:' not in text:
                if gl_cap is not None: _finish_glslc_gl_capture(gl_cap, d, g)
                rmtree(cap); rmtree(rd)
                PROG.end(f'no run-time outputs captured, {len(observed)} submitted shader keys to check against the offline split')
                say('the GLSL/import heuristic can also select a compiler used only on cache misses. The build continues only if the offline split covers every shader observed in this boot. Later gameplay is unverified')
                return observed
        if not got or (want and not got >= want):
            PROG.end(ok=False)
            with open(log, errors='replace') as f: tail = ''.join(collections.deque(f, maxlen=40)).rstrip('\n')
            PROG.say(f'---- last lines of {log} ----\n' + tail)
            raise BuildError(f'captured only {len(got)} run-time shaders'
                             + (f', the profile needs {len(want)}' if want else '') + f' (host output: {log})')
        if want and got - want: say(f'[RED] captured files the profile\'s shader map does not name: {", ".join(sorted(got - want))}')
        if gl_cap is not None: _finish_glslc_gl_capture(gl_cap, d, g)
        swap_in(cap, d / 'glslc_capture'); rmtree(rd)
        PROG.end(f'{len(got)} shaders in {hms(time.time() - t0)}')
    finally:
        if gl_cap is not None and gl_cap.exists(): rmtree(gl_cap)


def check_glslc_coverage(observed, g):
    """Require the offline split to supply every shader observed during a surviving boot with no runtime outputs."""
    if not observed: raise BuildError('no submitted shader keys to validate after the empty GLSLC capture')
    missing = observed - shader_keys(g)
    if missing: raise BuildError(f'no run-time GLSLC outputs and {len(missing)} observed shaders absent from the offline split: {", ".join(sorted(missing))}')
    say(f'the offline split covers all {len(observed)} shaders observed during the GLSLC capture boot (later gameplay unverified)')


UE_DECODE_SECS = 300   # the longest Oodle decode run: Octopath Traveler 0's 10,596 shaders take about 10 s, the boot up to nnMain included


def _ue_file_id(path):
    try: return romfs_image.file_identity(path)
    except OSError: return 'missing'


def _ue_decoder_key(repo):
    tools = python_tool_files(repo, 'dm/gfx/tools/uepak.py', ('dm/gfx/tools', 'dm/tools'))
    oodle = repo / DECODER
    return fingerprint(('files', tools + ([oodle] if oodle.is_file() else [])))


def _ue_romfs_sig(src, uepak):
    if rfs.is_image(src):
        return {'kind': 'image', 'image': _ue_file_id(src)}
    files = {}
    src_path = Path(src)
    if src_path.is_dir():
        for dp, _, fs in os.walk(src_path):
            for name in fs:
                if name.endswith(('.pak', '.utoc', '.ucas')):
                    p = Path(dp) / name
                    rel = p.relative_to(src_path).as_posix()
                    files[rel] = _ue_file_id(p)
                    if name.endswith('.utoc'):
                        for up in uepak.toc_ucas_paths(p):
                            upath = Path(up)
                            urel = upath.relative_to(src_path).as_posix()
                            files.setdefault(urel, _ue_file_id(upath))
        for p in src_path.iterdir():
            if p.name.startswith('Manifest_') and p.name.endswith('.txt') and p.is_file():
                files[p.relative_to(src_path).as_posix()] = _ue_file_id(p)
    return {'kind': 'loose', 'files': [[k, files[k]] for k in sorted(files)]}


def _dlc_ue_tag(root):
    p = Path(root)
    return p.name.removesuffix('.img') if rfs.is_image(p) else p.name


def _dlc_has_ue_archives(dlc_roms, main_nso, repo):
    if not dlc_roms:
        return False
    sys.path.insert(0, str(repo / 'dm/gfx/tools')); import uepak
    mains = [str(main_nso)] if main_nso and Path(main_nso).is_file() else []
    for root in dlc_roms:
        s = str(root)
        if not any(f.endswith(('.pak', '.utoc')) for _, _, fs in rfs.walk(s) for f in fs):
            continue
        if uepak.io_shader_tocs(s) or uepak.unreal_paks(s, inline=False, mains=mains):
            return True
    return False


def ue_stamp(d, repo=None):
    """Identity of an extraction's Unreal shader decode inputs: containing RomFS.img identity when packed, or participating pak/TOC/UCAS/Manifest identities when loose,
    plus the source ExeFS/main used to select keys and the versions of the applicable decoder inputs."""
    r = Path(repo) if repo is not None else Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(r / 'dm/gfx/tools')); import uepak
    d = Path(d)
    payload = {
        'romfs': _ue_romfs_sig(rfs.source(d), uepak),
        'main': _ue_file_id(d / 'ExeFS/main'),
        'decoder': _ue_decoder_key(r),
    }
    return 'ue-archives-v3\n' + json.dumps(payload, separators=(',', ':'), sort_keys=True) + '\n'


def ue_aoc_stamp(dlc_roms, main_nso, repo=None):
    """Identity of DLC Unreal shader decode inputs: each DLC root (image or directory), ExeFS/main used for keys, and the decoder tools."""
    r = Path(repo) if repo is not None else Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(r / 'dm/gfx/tools')); import uepak
    payload = {
        'dlc': [[_dlc_ue_tag(p), _ue_romfs_sig(p, uepak)] for p in dlc_roms],
        'main': _ue_file_id(main_nso),
        'decoder': _ue_decoder_key(r),
    }
    return 'ue-aoc-archives-v1\n' + json.dumps(payload, separators=(',', ':'), sort_keys=True) + '\n'


def decode_ue_shaders(repo, dirs, pkg_ver, patched, work, env, logs, g, dlc_roms=(), main_nso=None, base_romfs=None):
    """A game with Unreal paks (Octopath Traveler 0): Unreal Engine keeps its shaders in the shader code archives of its paks, each shader Oodle-compressed, and only the game's own Oodle
    decodes them. dm/gfx/tools/uepak.py takes the archives out of the paks (the pak index is AES-encrypted with a key from main) and writes one Oodle job; the game's code decodes it in the Mac host
    (DM_OODLE_JOB, dm/host/hle_oodle.c: right before nnMain, then the host exits), and the decoded archives go to <version dir>/ue_shaders (and <work>/aoc_ue_shaders/<dlc id>/ for DLC paks,
    Pinball FX), where shader_split.py reads them.
    The job runs the packed version's code (Oodle's format does not change between builds). Unreal Engine 4.26 and later compress shaders with LZ4 by default (DRAGON QUEST VII Reimagined),
    which uepak.py decodes itself, as it does with Zlib in version 1 archives. Unreal Engine 5.6 (FINAL FANTASY RESONANCE) keeps its shader libraries in the IoStore container instead, two layers
    of Oodle (container blocks, then each shader group): uepak.py reads them through the game's Oodle in the host's tool mode (uepak.OodleHost), with no boot. A folder whose stamp matches its inputs is reused"""
    sys.path.insert(0, str(repo / 'dm/gfx/tools')); import uepak
    dlc_roms = tuple(dlc_roms)
    main_path = Path(main_nso) if main_nso is not None else dirs[pkg_ver] / 'ExeFS/main'
    base_src = Path(base_romfs) if base_romfs is not None else rfs.source(dirs[pkg_ver])
    stamps = {v: ue_stamp(d, repo) for v, d in dirs.items()}
    todo = {}
    for v, d in dirs.items():
        sf = d / 'ue_shaders/stamp'
        try: ok = sf.is_file() and sf.read_text() == stamps[v]
        except OSError: ok = False
        if not ok: todo[v] = d
    aoc_out = work / 'aoc_ue_shaders'
    aoc_stamp, aoc_todo = None, False
    if dlc_roms:
        aoc_stamp = ue_aoc_stamp(dlc_roms, main_path, repo)
        sf = aoc_out / 'stamp'
        try: ok = sf.is_file() and sf.read_text() == aoc_stamp
        except OSError: ok = False
        aoc_todo = not ok
    elif aoc_out.exists():
        rmtree(aoc_out)
    PROG.stage('UE shader decode')
    if not todo and not aoc_todo:
        reused_dirs = [str(d / 'ue_shaders') for d in dirs.values()] + ([str(aoc_out)] if dlc_roms and aoc_out.is_dir() else [])
        say(f'reusing the decoded shader archives: {", ".join(reused_dirs)}')
        PROG.end('reused'); return
    t0, total, host = time.time(), 0, None
    def decode_root(src_romfs, root_main, jd, rd, log, label):
        nonlocal host
        rmtree(jd); rmtree(rd)
        for s in ('save', 'temp'): (rd / s).mkdir(parents=True)
        dec = None
        io_tocs = bool(uepak.io_shader_tocs(str(src_romfs)))
        try:
            need_dec = io_tocs or uepak.pak_archives_need_decoder(str(src_romfs), [str(root_main)])
        except ValueError as e:
            raise BuildError(str(e)) from e
        if need_dec:
            if not host:
                PROG.set(step='building the Mac host')
                host = build_mac_host(repo, work / 'tools/dmhost', env, logs, g)
            dec = uepak.OodleHost(host, patched, env)
        PROG.set(step=f'{label}: shader archives out of the paks' + (' and IoStore containers' if io_tocs else ''))
        try: listing, n = uepak.job(str(src_romfs), str(root_main), str(jd), decode=dec)
        except ValueError as e: raise BuildError(str(e)) from e   # a damaged pak, archive or main (uepak's errors name it)
        finally:
            if dec: dec.close()
        return listing, n
    def run_oodle(jd, rd, log, label, n):
        nonlocal host
        if not host:
            PROG.set(step='building the Mac host')
            host = build_mac_host(repo, work / 'tools/dmhost', env, logs, g)
        PROG.set(step=f'{label}: decoding {n:,} shaders in the Mac host')
        henv = dict(env, DM_ROMFS=str(base_src), DM_SAVE=str(rd / 'save'), DM_TEMP=str(rd / 'temp'), DM_MSL_DIR=str(rd / 'msl'), DM_OODLE_JOB=str(jd / 'oodle.job'))
        rc = boot_mac(host, patched, henv, rd, log, UE_DECODE_SECS)
        if rc != 0 or not (jd / 'oodle.job.out').exists():
            PROG.end(ok=False)
            PROG.say(f'---- last lines of {log} ----\n' + ''.join(collections.deque(open(log, errors='replace'), maxlen=20)).rstrip('\n'))
            raise BuildError(f'the Oodle decode run stopped with exit {rc} (host output: {log})')
    for v, d in todo.items():
        before = stamps[v]
        jd, rd, log = work / f'tmp/ue_job_{v}', work / 'tmp/ue_run', logs / f'ue_decode_{v}.log'
        listing, n = decode_root(rfs.source(d), d / 'ExeFS/main', jd, rd, log, v)
        if not listing: raise BuildError(f'the RomFS has Unreal paks, but none under {rfs.source(d)} holds a shader code archive: where the shaders are has to be found first')
        say(f'{v}: ' + '; '.join(f'{x["name"]} {x["shaders"]:,} shaders' + (f' ({x["compression"]})' if x.get('compression') else '') for x in listing)
            + (f'; decoding {n:,} with the game\'s Oodle in the Mac host' if n else ''))
        if n:   # Oodle-compressed shaders (Octopath Traveler 0); LZ4 ones (Unreal Engine 4.26 and later by default) are decoded by uepak.py already
            run_oodle(jd, rd, log, v, n)
        out = d / 'ue_shaders.partial'; rmtree(out)
        uepak.finish(str(jd), str(out)); (out / 'stamp').write_text(before)
        if ue_stamp(d, repo) != before:
            rmtree(out); rmtree(jd); rmtree(rd)
            PROG.end(ok=False)
            raise BuildError(f'{v}: Unreal shader inputs changed while decoding; run again when inputs are stable')
        swap_in(out, d / 'ue_shaders'); rmtree(jd); rmtree(rd); total += sum(x['shaders'] for x in listing)
    if aoc_todo:
        aoc_partial = work / 'aoc_ue_shaders.partial'; rmtree(aoc_partial); aoc_partial.mkdir(parents=True)
        aoc_dlcs, aoc_archives, aoc_shaders, aoc_oodle = 0, 0, 0, 0
        for r in dlc_roms:
            s = str(r)
            if not any(f.endswith(('.pak', '.utoc')) for _, _, fs in rfs.walk(s) for f in fs):
                continue
            if not (uepak.io_shader_tocs(s) or uepak.unreal_paks(s, inline=False, mains=[str(main_path)])):
                continue
            dlc_id = _dlc_ue_tag(r)
            jd, rd, log = work / f'tmp/ue_job_aoc_{dlc_id}', work / 'tmp/ue_run', logs / f'ue_decode_aoc_{dlc_id}.log'
            listing, n = decode_root(r, main_path, jd, rd, log, f'DLC {dlc_id}')
            if listing:
                if n: run_oodle(jd, rd, log, f'DLC {dlc_id}', n)
                uepak.finish(str(jd), str(aoc_partial / dlc_id))
                aoc_dlcs += 1; aoc_archives += len(listing); aoc_shaders += sum(x['shaders'] for x in listing); aoc_oodle += n
            rmtree(jd); rmtree(rd)
        if aoc_archives:
            say(f'DLC: {aoc_archives:,} shader archive(s), {aoc_shaders:,} shaders across {aoc_dlcs} DLC'
                + (f' ({aoc_oodle:,} decoded with Oodle)' if aoc_oodle else ''))
        (aoc_partial / 'stamp').write_text(aoc_stamp)
        if ue_aoc_stamp(dlc_roms, main_path, repo) != aoc_stamp:
            rmtree(aoc_partial)
            PROG.end(ok=False)
            raise BuildError('DLC: Unreal shader inputs changed while decoding; run again when inputs are stable')
        swap_in(aoc_partial, aoc_out); total += aoc_shaders
    PROG.end(f'{total:,} shaders in {hms(time.time() - t0)}')


CAPTURE_SECS = 120   # the longest run-time shader capture: Super Mario Galaxy creates its 3,089 Vulkan modules within 6 s of its first one (about 15 s after boot on an M4 Pro)
# Run-time shader captures, by graphics API: the host's switch, the profile's table of the keys a capture must hold, and a capture file's name → its key (None: not a whole file;
# the host writes each under a temporary name and renames it). Vulkan: <16 hex>.spv (dm/gfx/vk/hle_vk.m); GL: <16 hex>.vert / .frag (dm/gfx/gl/hle_gl.m sh_capture)
CAPTURES = {'vk': dict(name='Vulkan', env='DM_VK_CAPTURE', table='vk_capture.tsv', what='SPIR-V shaders it generates', key=lambda n: n[:-4] if n.endswith('.spv') and len(n) == 20 else None),
            'gl': dict(name='GL', env='DM_GL_CAPTURE', table='gl_capture.tsv', what='GLSL shaders it puts together',
                       key=lambda n: n if re.fullmatch(r'[0-9a-f]{16}\.(vert|frag)', n) else None)}


def capture_wanted(g, api):   # the keys the profile's capture table lists; None without the table (a provisional profile)
    try: keys = {l.strip() for l in g.table(CAPTURES[api]['table']).read_text().splitlines() if l.strip() and not l.startswith('#')}
    except OSError: return None
    return keys or None


def capture_done(d, api):   # keys of the whole files in a capture folder
    try: names = os.listdir(d)
    except OSError: return set()
    return {k for k in map(CAPTURES[api]['key'], names) if k}


def gl_table_only_main(tsv):
    """True when gl_shaders.tsv exists and every translated row came from main's embedded strings (no RomFS or capture path)."""
    p = Path(tsv)
    if not p.is_file(): return False
    for line in p.read_text(errors='replace').splitlines():
        if not line or line.startswith('#'): continue
        parts = line.split('\t')
        if len(parts) >= 4 and parts[3].startswith('/'): return False
    return True


JIT_ROUTE_SECS = 130   # how long the JIT capture's route (the profile's jit_route) runs
JIT_SECS = 90   # the longest JIT boot capture: Super Mario 64 asks for its 14.2 MB of boot code 3 s after start and for its first run-time blocks within 10 s


def uses_jit(exefs):   # main imports nn::jit (Super Mario 64 of Super Mario 3D All-Stars: its N64 code through the game's JIT plugin, dm/host/hle_jit.c)
    if not (exefs / 'main').is_file(): return False
    return any(n.startswith('_ZN2nn3jit20CreateJitEnvironment') and not defined for n, defined, _ in pg.nso_syms.dynsyms(pg.nso(exefs / 'main')[0]))


def jit_stamp(patched, g):   # what captures depend on: the size of every rewritten module (the image's layout) and the profile's request keys
    sizes = sorted((f.name, f.stat().st_size) for f in Path(patched).glob('*.patched.bin'))
    stamp = {'modules': sizes, 'jit_key_data': g.get('jit_key_data', ''), 'jit_out_code': g.get('jit_out_code', ''), 'jit_route': g.get('jit_route', '')}
    if boot_route := g.get('jit_boot_route', ''): stamp['jit_boot_route'] = boot_route
    return json.dumps(stamp)


def prepare_jit_capture(caps, patched, g):
    """Ensure <version dir>/jit_capture matches the current rewritten modules and request keys.
    Clears everything if modules or request keys changed; clears only boot1/boot2 or route when only their routes changed, preserving play captures."""
    stamp = jit_stamp(patched, g); sf = caps / 'stamp.json'
    if caps.exists():
        old_txt = sf.read_text() if sf.exists() else None
        if old_txt != stamp:
            try: old, want = json.loads(old_txt) if old_txt is not None else None, json.loads(stamp)
            except ValueError: old, want = None, None
            base_keys = ('modules', 'jit_key_data', 'jit_out_code')
            if not isinstance(old, dict) or not isinstance(want, dict) or any(old.get(k) != want.get(k) for k in base_keys):
                say(f'[RED] {caps}: made with other rewritten modules or request keys; cleared (play captures included: play the game on the Mac again for them)')
                rmtree(caps)
            else:
                if old.get('jit_boot_route', '') != want.get('jit_boot_route', ''):
                    for name in ('boot1', 'boot2'): rmtree(caps / name)
                if old.get('jit_route', '') != want.get('jit_route', ''):
                    rmtree(caps / 'route')
    caps.mkdir(parents=True, exist_ok=True); sf.write_text(stamp)
    return caps


def jit_boot_done(part):
    """boot_mac's done() for a JIT capture into the folder part: the boot code (the largest request) and nothing new for 10 s"""
    last = {'n': 0, 't': time.time()}
    def done():
        fs = list(part.glob('*.jit')); n = len(fs)
        if n != last['n']: last['n'], last['t'] = n, time.time()
        return bool(fs and max(f.stat().st_size for f in fs) > 1 << 20 and time.time() - last['t'] > 10)
    return done


def capture_jit(py, repo, d, patched, work, env, logs, g):
    """A game that generates code at run time through nn::jit (uses_jit): the iPhone runs no such code, so it serves the plugin's output from an image built here (dm/tools/jit_capture.py,
    hle_jit.c). The game boots twice in the Mac host (headless and silent) with DM_JIT_CAPTURE, each run into a folder of its own under <version dir>/jit_capture (boot1, boot2): two runs in
    different layouts tell which output words are host addresses. The profile can play a boot route in both runs to reach the game's first JIT request. Every other folder there is added too: the captures of play on the Mac (the Mac run command writes them to
    jit_capture/play), since some code is made only when the game reaches it, and a request the image lacks stops the iPhone there. A capture folder made with other rewritten modules or
    request keys is cleared (jit_capture/stamp.json). The image goes beside the RomFS (<version dir>/jit), where build_ipa.sh takes it"""
    PROG.stage('JIT capture')
    caps, out = d / 'jit_capture', d / 'jit'
    prepare_jit_capture(caps, patched, g)
    host = None
    boot_route = g.get('jit_boot_route', '')
    route = g.get('jit_route', '')   # a third run plays this DM_KEYS route from a fresh save: what the game compiles past its boot (Super Mario 64: its file select's overlay blocks); a request the image lacks stops the iPhone
    for name in ('boot1', 'boot2') + (('route',) if route else ()):
        c = caps / name
        if any(c.glob('*.jit')): continue
        if host is None: PROG.set(step='building the Mac host'); host = build_mac_host(repo, work / 'tools/dmhost', env, logs, g)
        part, rd, log = caps / f'{name}.partial', work / 'tmp/jit_run', logs / f'jit_{name}.log'
        rmtree(part); rmtree(rd); part.mkdir(parents=True)
        for x in ('save', 'temp', 'msl'): (rd / x).mkdir(parents=True)
        henv = dict(env, DM_ROMFS=str(rfs.source(d)), DM_SAVE=str(rd / 'save'), DM_TEMP=str(rd / 'temp'), DM_MSL_DIR=str(d.parent.parent / 'shader'), DM_NVN_SHMAP=str(capture_shmap(g, rd)), DM_JIT_CAPTURE=str(part))
        keys = route if name == 'route' else boot_route
        if keys: henv['DM_KEYS'] = keys
        PROG.set(step=f'booting the game ({name})')
        say(f'booting the game in the Mac host to capture the code its JIT plugin makes ({name}) → {c}')
        t0 = time.time(); rc = boot_mac(host, patched, henv, rd, log, *((JIT_ROUTE_SECS, lambda: False) if name == 'route' else (JIT_SECS, jit_boot_done(part))))
        if not any(f.stat().st_size > 1 << 20 for f in part.glob('*.jit')):
            if rc is not None: host_stopped(log, rc, time.time() - t0)
            raise BuildError(f'the JIT capture ({name}) holds no boot code (host output: {log})')
        swap_in(part, c); rmtree(rd)
    PROG.set(step='image')
    tmp = d / 'jit.partial'; rmtree(tmp)
    run([py, repo / 'dm/tools/jit_capture.py', '--profile', g.id] + sorted(str(x) for x in caps.iterdir() if x.is_dir() and not x.name.endswith('.partial')) + [tmp], logs / 'jit_capture.log', env=env)
    lines = (logs / 'jit_capture.log').read_text(errors='replace').strip().splitlines()
    for ln in lines:   # captures it cannot place are left out of the image, which is built all the same (exit 0): only these lines say so. A failure's are in the log's last lines, which run prints
        if ln.startswith('[RED] '): say(ln)
    swap_in(tmp, out)
    PROG.end(lines[-1][:120])
    return out


def capture_shaders(repo, d, patched, work, env, logs, g, api, msl=None, aoc=None, default_keys=''):
    """Shaders no game file holds, made at run time: a Vulkan game without SPIR-V files (Super Mario Galaxy: Hagi's GX shaders, from its pipeline database) or an OpenGL game whose GLSL is put
    together at run time (Balatro: LÖVE adds its header and its built-in code to each of the game's shader files, in Lua). The game boots in the Mac host (headless and silent, starting with
    no packed shader library) with DM_VK_CAPTURE or DM_GL_CAPTURE. GL compiles any missing stage before handing control back to the game. Both save the sources to <version dir>/vk_capture
    or gl_capture, where the packer's translators read them together with the RomFS. The run stops once every key the profile's capture table lists is there; without the table, once none has
    been added for 20 s. A folder that already holds every listed key is reused. A game whose renderer makes a shader only when it first draws with it (id Tech 4's BFG renderer,
    DOOM 3: each render program converted to GLSL on first use) has the run call the renderer's own finders for every render program instead (idtech4_programs.py, DM_GL_RENDERPROGS)"""
    C = CAPTURES[api]; want, out = capture_wanted(g, api), d / f'{api}_capture'
    PROG.stage(f'{C["name"]} shader capture')
    if want and capture_done(out, api) >= want:
        say(f'reusing the captured run-time shaders: {out}'); PROG.end('reused'); return out
    if api == 'gl': require_glslang(env)
    PROG.set(step='building the Mac host')
    host = build_mac_host(repo, work / 'tools/dmhost', env, logs, g)
    cap, rd, log = d / f'{api}_capture.partial', work / f'tmp/{api}_run', logs / f'{api}_capture.log'
    rmtree(cap); rmtree(rd); cap.mkdir(parents=True)
    for x in ('save', 'temp', 'msl'): (rd / x).mkdir(parents=True)
    # Everything the run writes stays in <id>_build, including the temporary GL compiler outputs.
    henv = dict(env, DM_ROMFS=str(rfs.source(d)), DM_SAVE=str(rd / 'save'), DM_TEMP=str(rd / 'temp'), DM_MSL_DIR=str(msl or rd / 'msl'), **{C['env']: str(cap)})
    if route := g.get(f'{api}_capture_route', '') or default_keys: henv['DM_KEYS'] = route
    if msl: henv['DM_NVN_SHMAP'] = str(g.table('shader_map.tsv'))
    if aoc: henv['DM_AOC_DIR'] = str(aoc)
    if api == 'gl':   # id Tech 4's BFG renderer: every render program converted by the game itself (exit 1: main has no such renderer)
        henv.update(DM_GL_CAPTURE_COMPILER=str(repo / 'dm/gfx/tools/gl_shaders.py'), DM_GL_CAPTURE_PYTHON=sys.executable)
        job = rd / 'renderprogs.job'
        r = subprocess.run([sys.executable, str(repo / 'dm/gfx/tools/idtech4_programs.py'), str(d / 'ExeFS/main'), str(rfs.source(d)), str(job)], capture_output=True, text=True)
        if r.returncode == 0: henv['DM_GL_RENDERPROGS'] = str(job); say(f'id Tech 4 render programs: {r.stdout.strip()}')
        elif r.returncode != 1: raise BuildError(f'idtech4_programs.py failed: {(r.stdout + r.stderr).strip()[-400:]}')
    PROG.set(step='booting the game', done=0, total=len(want) if want else None, unit='shaders')
    say(f'booting the game in the Mac host to capture the {C["what"]} at run time → {out}')
    t0 = time.time(); last = {'n': 0, 't': t0}
    def done():   # every listed key is there; without the table, none has been added for 20 s
        got = capture_done(cap, api); n = len(got & want if want else got); PROG.set(done=n)
        if n != last['n']: last['n'], last['t'] = n, time.time()
        return bool((want and got >= want) or (not want and n and time.time() - last['t'] > 20
                                             and (api != 'gl' or not any(cap.glob('*.tmp')))))
    rc = boot_mac(host, patched, henv, rd, log, CAPTURE_SECS, done, group=(api == 'gl'))
    got = capture_done(cap, api)
    if api == 'gl':
        pending = list(cap.glob('*.tmp'))
        if pending and not want: raise BuildError(f'GL capture stopped during shader compilation (host output: {log})')
        for p in pending: p.unlink()
    if rc is not None and not (want and got >= want): host_stopped(log, rc, time.time() - t0)
    if not got or (want and not got >= want):
        PROG.end(ok=False)
        PROG.say(f'---- last lines of {log} ----\n' + ''.join(collections.deque(open(log, errors='replace'), maxlen=40)).rstrip('\n'))
        raise BuildError(f'captured only {len(got)} run-time shaders'
                         + (f', the profile needs {len(want)}' if want else '') + f' (host output: {log})')
    if want and got - want: say(f'[RED] captured shaders the profile\'s {C["table"]} does not list: {len(got - want)}')
    swap_in(cap, out); rmtree(rd)
    PROG.end(f'{len(got)} shaders in {hms(time.time() - t0)}')
    return out


# ---- A provisional profile after the rewrite: the heap check ----
def atomic_text(path, text):
    f = tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, prefix=f'.{path.name}.', delete=False)
    try:
        with f: f.write(text)
        os.replace(f.name, path)
    finally: Path(f.name).unlink(missing_ok=True)


def set_keys(g, changes, section, edit=None):
    """Write keys into a provisional game.tsv, each under its reason, in a section of their own at the end; earlier rows of the same keys (and the reason line right above one) go,
    and a key whose value is None only goes. edit: a function of the file's lines that changes other rows in the same write. Returns the profile reloaded (the file is written only when it changes)"""
    p = g.dir / 'game.tsv'; old = p.read_text(encoding='utf-8').splitlines(); out = []
    for line in (edit(old) if edit else old):
        if line.split('\t', 1)[0] in changes:
            if out and out[-1].startswith('# ') and not out[-1].startswith('# ----'): out.pop()
            continue
        out.append(line)
    put = {k: vw for k, vw in changes.items() if vw[0] is not None}
    if put: out += ['', f'# ---- {section} ----'] + [x for k, (v, why) in put.items() for x in ([f'# {why}'] if why else []) + [f'{k}\t{v}']]
    if out != old: atomic_text(p, '\n'.join(out) + '\n')
    return type(g)(g.dir)


def provisional_prep(py, repo, env, logs, g):
    """What a provisional profile needs before a Mac host can be built for it: the shader tables (empty until a shader split fills them; an older provisional profile may lack some),
    which the host and build_ipa.sh read. A repository manifest-only folder (dm/games/<id>/pso_manifest.tsv.gz) seeds the provisional profile when it has no recorded rows yet."""
    repo_manifest = repo / 'dm/games' / g.id / 'pso_manifest.tsv.gz'
    if repo_manifest.is_file() and g.dir.resolve() != repo_manifest.parent.resolve() and not g.table('pso_manifest.tsv.gz').is_file():
        plain = g.table('pso_manifest.tsv')
        if not plain.is_file() or not any(l.strip() and not l.lstrip().startswith('#') for l in plain.read_text(encoding='utf-8', errors='replace').splitlines()):
            shutil.copyfile(repo_manifest, g.table('pso_manifest.tsv.gz'))
            plain.unlink(missing_ok=True)
    for n, text in EMPTY_TABLES.items():
        if n == 'pso_manifest.tsv' and g.table('pso_manifest.tsv.gz').is_file(): continue
        if not g.table(n).exists(): g.table(n).write_text(text)


CHAIN_H = 'dm/gfx/nvn/dmsh_chain.h'   # the chain version the host is compiled with, one for every game


def chain_of(repo):   # the chain version dm/gfx/nvn/dmsh_chain.h holds (None when it has none)
    try: m = re.search(r'#define DMSH_CHAIN "(.*)"', (repo / CHAIN_H).read_text())
    except OSError: return None
    return m.group(1) if m else None


def chain_header(py, repo, env, logs):
    """The chain version header, written again when it no longer holds the version the source tree gives (a chain change committed without dmsh_chain.py --header): dmsh_build.py stops
    on a stale one, and the host and build_ipa.sh read it. The version follows from the source alone (dmsh_chain.py), one for every game (GitHub issue #78: Breath of the Wild after bb585cd)"""
    r = subprocess.run([str(py), str(repo / 'dm/gfx/tools/dmsh_chain.py')], env=env, capture_output=True, text=True)
    if r.returncode or not r.stdout.split(): raise BuildError(f'dmsh_chain.py exit code {r.returncode}: {(r.stderr.strip() or "no version")[-500:]}')
    want, have = r.stdout.split()[-1], chain_of(repo)
    if have == want: return
    run([py, repo / 'dm/gfx/tools/dmsh_chain.py', '--header'], logs / 'dmsh_chain.log', env=env)
    say(f'chain version header rewritten: {repo / CHAIN_H} held {have or "no version"}, the source tree gives {want}')


CHAIN_TABLES = (('c1_full.tsv', 'c1_guard.py', 'c1 guard'), ('cb_extent.tsv', 'cb_extent.py', 'uniform read extents'))   # made from the shader build's Mac outputs: the host takes each only when its header names its library's stamp


def lib_head(lib):
    """What c1_full.tsv / cb_extent.tsv start with to be taken beside the library directory lib (shader_lib.table_head): its chain version and the profile inputs its stamp (inputs.tsv,
    written by a full dmsh_build.py run) names. None when it has no stamp"""
    stamp = shader_lib.read_stamp(lib)
    return f'# chain {shader_lib.name_of(lib)} inputs {stamp["inputs"]}' if stamp.get('inputs') else None


def chain_tables(py, repo, sh, env, logs, g, chain):
    """c1_full.tsv (c1_guard.py: shaders whose c1 reads are not proven bounded) and cb_extent.tsv (cb_extent.py: how far each shader reads into its uniform blocks) from the Mac outputs of the
    shader build (sh/cache/b-<chain>/), into the profile folder. They are not in the repository (git ignores them): they follow from the shaders this Mac built, so every pack makes its own.
    A full dmsh_build.py run makes both; this makes those missing or not naming the library's stamp again, which the host would ignore (every c1 its own 64 KiB, whole uniform bindings
    copied; GitHub issue #78). True when both name it; False when the library has no stamp (no full build's Mac outputs to make them from)"""
    lib = sh / 'cache' / f'b-{chain}'
    want = lib_head(lib)
    if not want: return False
    for name, tool, step in CHAIN_TABLES:
        p = g.table(name)
        try: head = p.read_text(errors='replace').partition('\n')[0]
        except OSError: head = ''
        if head == want or head.startswith(want + ' '): continue
        PROG.set(step=step)
        run([py, repo / 'dm/gfx/tools' / tool, lib, p], logs / f'{tool[:-3]}.log', env=dict(env, DMSH_TABLE_MEMO=str(sh / 'cache')))   # the shader build's memo (c1_guard.py)
        say(f'{name} ' + (f'named {" ".join(head.split()[2:5])}' if head.startswith('# chain ') else 'names no library' if head else 'missing') + f': made for {want[2:]} ({p})')
    return True


HEAP_UNSEEN = ('the host stopped before', 'no nnMain within')   # how a heap check's boot ended when it says nothing about the game's heap; such a boot is always the check's last


def heap_checked(g):
    """The heap check's stamp in the profile ("# heap check: ..."): its result is kept and later runs skip it, unless its last boot stopped before it showed the game's heap (HEAP_UNSEEN).
    That is no result: a later host or rewrite may get further, and the profile still has its guessed heap region (GitHub issues #4157 and #3782: exit 0 in nninitStartup)"""
    return any(l.startswith('# heap check: ') and not any(x in l for x in HEAP_UNSEEN) for l in (g.dir / 'game.tsv').read_text(encoding='utf-8').splitlines())


def heap_check(repo, d, patched, work, env, logs, g):
    """The heap check of a provisional profile whose game has virtual address memory (an NPDM system resource) and sets a heap (dm/games/profile_guess.py heap_check_needed):
    its heap request decides the alias / heap split of the guest block, and only a run shows it (Wonder asks for 1.44 GB, Tears of the Kingdom for 2.09 GB, which Engage's split
    has no room for). The game boots in the Mac host (headless and silent, no shader libraries) until its first heap request is answered or fails, or until it has run
    HEAP_CHECK_NNMAIN_SECS in nnMain without one (Engage sets none): a few seconds. A boot that resized the heap region (mem_alias / mem_reserve) is followed by another on the new
    layout, up to HEAP_CHECK_ROUNDS, since the checks behind the request (the app pool's) run only once it fits. The keys go into the profile (profile_guess.py heap_signals), which is stamped
    with how each boot ended; the next build checks again when the last one stopped early (heap_checked)"""
    PROG.stage('heap check')
    host, rd, log = work / 'tools/dmhost', work / 'tmp/heap_run', logs / 'heap_check.log'
    # Up to HEAP_CHECK_ROUNDS boots: a heap request that did not fit the heap region stops the first one there (mem_alias / mem_reserve set), and only the next boot reaches the app pool
    # check behind it (Pokémon FireRed / LeafGreen 2026 and MIO: Memories in Orbit, GitHub issue #941, were refused there until the host charged the used memory it reports, hle_svc.c used_beside_heap)
    set_all, hows, t0 = {}, [], time.time()
    for rnd in range(HEAP_CHECK_ROUNDS):
        PROG.set(step='building the Mac host'); build_mac_host(repo, host, env, logs, g)
        rmtree(rd)
        for x in ('save', 'temp', 'msl'): (rd / x).mkdir(parents=True)
        # a fresh save and temporary storage, no shader libraries (only the heap request matters), the profile's shader map, and the profile's alias region: the keys are for that layout, which is the iPhone's, not the Mac's 64 GB
        henv = dict(env, DM_ROMFS=str(rfs.source(d)), DM_SAVE=str(rd / 'save'), DM_TEMP=str(rd / 'temp'), DM_MSL_DIR=str(rd / 'msl'), DM_NVN_SHMAP=str(g.table('shader_map.tsv')), DM_ALIAS_SIZE=g.get('mem_alias'))
        PROG.set(step='booting the game')
        seen = {}
        def done(seen=seen):   # the first heap request answered (or refused for good), or nnMain running for a while without one
            try: text = log.read_text(errors='replace')
            except OSError: return False
            if 'SetHeapSize OOM' in text or '[mem] heap ' in text: return True
            if '>>> nnMain' in text: seen.setdefault('nnmain', time.time())
            return time.time() - seen.get('nnmain', time.time()) > HEAP_CHECK_NNMAIN_SECS
        rc = boot_mac(host, patched, henv, rd, log, HEAP_CHECK_SECS, done)
        text = log.read_text(errors='replace'); rmtree(rd)
        sig = {k: v for k, v in pg.heap_signals(text, g).items() if g.get(k, '') != v[0]} | pg.depth_signal(text, g)   # the boot often passes the game's depth mode call too
        for k, (v, why) in sig.items(): say(f'heap check: {k} {v}: {why}')
        m = re.search(r'\[mem\] heap ([0-9.]+ GB)', text)
        how = ('the heap request did not fit' if 'SetHeapSize OOM' in text else 'the heap did not fit the app pool less used memory' if re.search(r'\[mem\] SetHeapSize \S+ > app pool \S+ less used memory', text)
               else f'heap {m.group(1)}' if m
               else f'the host stopped before {"the end of the check window" if ">>> nnMain" in text else "nnMain"} (exit {rc})' if rc is not None
               else 'no heap set' if '>>> nnMain' in text else 'no nnMain within the time limit')
        hows.append(how)
        if sig:   # the region check judged the layout as it was: when an earlier build ran it, it runs again
            g = set_keys(g, sig, 'Heap check on the Mac', edit=lambda lines: [l for l in lines if not l.startswith('# address regions: ')]); set_all.update(sig)
        if not sig.keys() & {'mem_alias', 'mem_reserve'}: break   # the heap region as it was: another boot would stop where this one did
    how = ', then '.join(hows)
    p = g.dir / 'game.tsv'; stamp = f'# heap check: {time.strftime("%Y-%m-%d")}, {how}' + (f'; set {", ".join(set_all)}' if set_all else '')
    old = p.read_text(encoding='utf-8'); new, n = re.subn(r'(?m)^# heap check: .*$', lambda _: stamp, old)   # in place of the stamp of a check that stopped early
    atomic_text(p, new if n else f'{old}\n{stamp}\n')
    unseen = not heap_checked(g)
    if unseen or (not m and '>>> nnMain' not in text and 'SetHeapSize OOM' not in text):   # stopped before any heap request, or at one the pool refused: worth a look before the IPA is tried
        PROG.say(f'[RED] heap check: {how}{": the next build checks again" if unseen else ""}; ---- last lines of {log} ----\n' + ''.join(collections.deque(open(log, errors='replace'), maxlen=20)).rstrip('\n'))
    PROG.end(f'{how} in {hms(time.time() - t0)}' + (f'; set {", ".join(set_all)}' if set_all else ''), warn=unseen)
    return type(g)(g.dir)


def rewrite_id(patched):   # the rewrite's key (rewrite: what the rewritten modules were made from), short; '' before a rewrite
    try: return patched.with_name(patched.name + '.key').read_text().partition('\n')[0][:12]
    except OSError: return ''


def region_checked(g, patched, mac_only=False):
    """The region check's stamp in the profile ("# address regions: ... (rewrite <id>)"): later runs of the same rewrite skip it (a new cut checks again). A stamp ending "(rewrite <id>, Mac only)" is that of
    a Mac-only build whose verdict depended on the Mac's larger alias region: it answers for Mac-only builds alone, so a build with an IPA still boots the game and reports the iPhone layout (GitHub issue #2860)"""
    rid = rewrite_id(patched)
    ends = (f'(rewrite {rid})', f'(rewrite {rid}, Mac only)') if mac_only else (f'(rewrite {rid})',)
    return any(l.startswith('# address regions: ') and l.endswith(ends) for l in (g.dir / 'game.tsv').read_text(encoding='utf-8').splitlines())


CHECKED_CAP = 'from the address region check'   # the reason line of a stdalloc_cap the region check set (checked_cap): a later check works it out again


def checked_cap(g):   # the profile's stdalloc_cap row is the one an earlier region check set
    lines = (g.dir / 'game.tsv').read_text(encoding='utf-8').splitlines()
    return any(l.startswith('stdalloc_cap\t') and i and lines[i - 1].startswith(f'# {CHECKED_CAP}') for i, l in enumerate(lines))


def region_check(repo, d, patched, work, env, logs, g, mac_only=False, *, aoc=None):
    """The address region check of a provisional or derived profile whose game has virtual address memory: the game boots in the Mac host (headless and silent, no shader libraries) with the
    Mac host's console-sized alias region (64 GB for Switch 1, 128 GB for Switch 2), so whatever it reserves fits, until it has run REGION_CHECK_NNMAIN_SECS in nnMain. The host's region table (DM_REGIONS, from the
    observation gates the rewriter places in the sdk) says which regions the game took, where each request returns to in the game, through which SDK API and how much of it it used, and where they reach
    against the profile's alias region (profile_guess.py region_verdict). A red line when they reach past it: on an iPhone a region would fail. mac_only (a build that makes no IPA): when the regions pass the
    iPhone layout, region_verdict evaluates them directly against the alias region this run had (and stays red with the stop reason if the boot exited early or never reached nnMain), and the stamp is marked
    Mac only so an iPhone build checks again (region_checked). The one fix it makes: when the
    regions made after a StandardAllocator region need more room than the host's cap leaves them, it sets stdalloc_cap (profile_guess.py stdalloc_room), unless the profile sets one
    by hand, which it checks instead (Absolum: 2.56 GB from its first seconds; 2.5 and 2.72 GB both play). Others are reported, not changed: the fix depends on who lays the region out. A derived profile gets it too: its build has none of the registered builds' fixed-address cuts, only the function-matched ones
    (Super Smash Bros. Ultimate 13.0.1, GitHub issue #375), so a region those cuts shrank shows here before the IPA aborts on an iPhone. The profile is stamped"""
    PROG.stage('address regions')
    host, rd, log, table = work / 'tools/dmhost', work / 'tmp/region_run', logs / 'region_check.log', logs / 'regions.tsv'
    PROG.set(step='building the Mac host'); build_mac_host(repo, host, env, logs, g)
    rmtree(rd); table.unlink(missing_ok=True)
    for x in ('save', 'temp', 'msl'): (rd / x).mkdir(parents=True)
    henv = dict(env, DM_ROMFS=str(rfs.source(d)), DM_SAVE=str(rd / 'save'), DM_TEMP=str(rd / 'temp'), DM_MSL_DIR=str(rd / 'msl'), DM_NVN_SHMAP=str(g.table('shader_map.tsv')),
                DM_KEEP_ALIAS_CUTS='1', DM_REGIONS=str(table))
    if aoc: henv['DM_AOC_DIR'] = str(aoc)
    henv.pop('DM_ALIAS_SIZE', None)   # let the Mac host supply its console-sized alias region (64 GB Switch 1, 128 GB Switch 2)
    PROG.set(step='booting the game')
    t0, seen = time.time(), {}
    def done():
        try: text = log.read_text(errors='replace')
        except OSError: return False
        if '>>> nnMain' in text: seen.setdefault('nnmain', time.time())
        return time.time() - seen.get('nnmain', time.time()) > REGION_CHECK_NNMAIN_SECS
    rc = boot_mac(host, patched, henv, rd, log, HEAP_CHECK_SECS + REGION_CHECK_NNMAIN_SECS, done)
    rmtree(rd)
    try: ran = log.read_text(errors='replace')
    except OSError: ran = ''
    depth = pg.depth_signal(ran, g)   # before the shader steps and the prebuild, which take the mode from the profile
    if depth:
        g = set_keys(g, depth, 'Address region check')
        for k, (v, why) in depth.items(): say(f'address regions: {k} {v}: {why}')
    try: rows = table.read_text(errors='replace')
    except OSError: rows = ''
    import nso_syms
    alias, syms = int(g.get('mem_alias'), 0), nso_syms.defined(nso_syms.load(d / 'ExeFS/sdk')) if (d / 'ExeFS/sdk').exists() else {}
    have = 0 if checked_cap(g) else int(g.get('stdalloc_cap', '0'), 0)   # a value set by hand (or the registered profile's) stays; one an earlier check wrote is worked out again
    if not have and rows:
        need = pg.stdalloc_cap_needed(pg.region_rows(rows, syms), alias)
        if need != (int(g.get('stdalloc_cap', '0'), 0) or None):
            g = set_keys(g, {'stdalloc_cap': (f'{need:#x}' if need else None, f'{CHECKED_CAP}: the regions made after the StandardAllocator region need more room than the 256 MB the host leaves them')}, 'Address region check')
            say(f'address regions: stdalloc_cap {need:#x} ({need / 2**30:.2f} GB) set in {g.dir / "game.tsv"}' if need else 'address regions: the stdalloc_cap an earlier check set is no longer needed: removed')
        have = need or 0
    reached = '>>> nnMain' in ran
    stopped = (f'the host stopped before the end of the check window (exit {rc})' if rc is not None and reached else
               f'the host stopped before nnMain (exit {rc})' if rc is not None else
               'the host never reached nnMain within the time limit' if not reached else None)
    try: unreal = pg.unreal_region_sites((patched / 'main.fixups.tsv').read_text(errors='replace'))   # Unreal's engine region: the host sizes it on the iPhone layout
    except OSError: unreal = set()
    found, mac_stamp = pg.region_verdict(rows, alias, syms, REGION_CHECK_NNMAIN_SECS, have, mac_only=mac_only, stopped=stopped, host_sized=unreal)
    if not rows: how = 'no region table (the sdk has no region gates)' if rc is None or reached else f'the host stopped before nnMain (exit {rc})'
    elif not found: how = 'no address regions'
    else: how = found[-1][1]
    for red, text in found: say(('[RED] ' if red else '') + 'address regions: ' + text)
    p = g.dir / 'game.tsv'; old = [l for l in p.read_text(encoding='utf-8').rstrip('\n').split('\n') if not l.startswith('# address regions: ')]
    atomic_text(p, '\n'.join(old).rstrip('\n') + f'\n\n# address regions: {time.strftime("%Y-%m-%d")}, {how} (rewrite {rewrite_id(patched)}{", Mac only" if mac_stamp else ""})\n')
    PROG.end(f'{how} in {hms(time.time() - t0)}', ok=not any(red for red, _ in found))
    return type(g)(g.dir)


def data_rows(b):   # a table's data rows (without # comment lines: the header changes with the shader_split.py version, not with the game files)
    return [l for l in b.splitlines() if not l.startswith(b'#')]


def table_difference(name, profile, split):
    """How a split table differs from the profile's, for the build error: the row counts on each side and the first such row of each. Rows are compared as sets of lines, so one row added early does not read as every later row changed."""
    a, b = collections.Counter(data_rows(profile)), collections.Counter(data_rows(split))
    only_profile, only_split = list((a - b).elements()), list((b - a).elements())
    if not only_profile and not only_split: return f'{name}: the same rows in another order'
    out = [f'{name}: {len(only_profile):,} row(s) only in the profile, {len(only_split):,} only in the split']
    if only_profile: out.append('  profile: ' + only_profile[0].decode(errors='replace'))
    if only_split: out.append('  split:   ' + only_split[0].decode(errors='replace'))
    return '\n'.join(out)


GLSLC_PLAY_SOURCE = '/glslc_play/'
MODS_SOURCE = '/mods/'


def optional_shader_change(g, tables):
    """A different DLC, mod or gameplay capture union, with the registered game shaders and facts unchanged. Package indices may move when an optional shader is removed."""
    def rows(path):
        out = {}
        for line in path.read_text().splitlines():
            if not line.strip() or line.startswith(('#', 'package\t')): continue
            c = line.split('\t')
            if len(c) != 5 or not c[0].endswith('.bin') or c[3] in out: return None
            out[c[3]] = (c[0], c[2], c[4])
        return out
    try:
        old, new = rows(g.table('shader_map.tsv')), rows(tables / 'shader_map.tsv')
        if old is None or new is None: return False
        prefixes = ('/aoc/', MODS_SOURCE, GLSLC_PLAY_SOURCE)
        before = {k: v for k, v in old.items() if v[2].startswith(prefixes)}
        after = {k: v for k, v in new.items() if v[2].startswith(prefixes)}
        if {k: v for k, v in old.items() if k not in before} != {k: v for k, v in new.items() if k not in after}: return False
        optional = before.keys() | after.keys()
        def facts(path):
            out, seen = [], set()
            for line in path.read_text().splitlines():
                if not line.strip() or line.startswith('#'): continue
                c = line.split('\t', 1)
                if len(c) != 2 or c[0] in seen: raise ValueError('invalid facts')
                seen.add(c[0])
                if c[0] not in optional: out.append(line)
            return out
        if facts(g.table('shader_facts.tsv')) != facts(tables / 'shader_facts.tsv'): return False
        if before != after: return True
        # Two captures (or two revisions of a mod) can supply the same stages in different combinations. The map may then be identical while pairs change.
        pair_keys = {k.encode() for k, v in before.items() if v[2].startswith((GLSLC_PLAY_SOURCE, MODS_SOURCE))}
        if not pair_keys: return False
        changed = set()
        for name in ('shader_pairs.tsv', 'pso_pairs.tsv'):
            profile = g.table(name)
            if name == 'pso_pairs.tsv' and not profile.is_file(): continue
            changed.update(set(data_rows(profile.read_bytes())) ^ set(data_rows((tables / name).read_bytes())))
        return bool(changed) and all(len(pair := row.split(b'\t')) == 2 and pair_keys.intersection(pair) for row in changed)
    except (OSError, UnicodeError, ValueError): return False


def compute_reader_additions(g, tables, split_log):
    """Only newly decoded Unity ComputeShader kernels, preserving every registered shader, fact and evidence pair.
    Called for registered module builds only. Package indices may move when the new kernels sort among old entries;
    package/stage/source identity may not. Actual reader key/source records in the split log prove each addition's origin."""
    def rows(path):
        out = {}
        for line in path.read_text().splitlines():
            if not line.strip() or line.startswith(('#', 'package\t')): continue
            c = line.split('\t')
            if len(c) != 5 or not c[0].endswith('.bin') or not c[1].isdigit() or c[3] in out: raise ValueError('invalid shader map')
            out[c[3]] = (c[0], c[2], c[4])
        return out
    def facts(path):
        out = {}
        for line in path.read_text().splitlines():
            if not line.strip() or line.startswith('#'): continue
            c = line.split('\t', 1)
            if len(c) != 2 or c[0] in out: raise ValueError('invalid shader facts')
            out[c[0]] = c[1]
        return out
    try:
        old, new = rows(g.table('shader_map.tsv')), rows(tables / 'shader_map.tsv')
        added = new.keys() - old.keys()
        if not added or any(new.get(k) != v for k, v in old.items()): return False
        evidence = set()
        for line in split_log.splitlines():
            if line.startswith('unity compute source: '):
                record = json.loads(line.removeprefix('unity compute source: '))
                if not isinstance(record, list) or len(record) != 2 or not all(isinstance(v, str) for v in record): return False
                evidence.add(tuple(record))
        if any(new[k][1] != 'compute' or (k, new[k][2]) not in evidence for k in added): return False
        before, after = facts(g.table('shader_facts.tsv')), facts(tables / 'shader_facts.tsv')
        if after.keys() - before.keys() != added or any(after.get(k) != v for k, v in before.items()): return False
        if data_rows(g.table('shader_pairs.tsv').read_bytes()) != data_rows((tables / 'shader_pairs.tsv').read_bytes()): return False
        pso = g.table('pso_pairs.tsv')
        if pso.is_file():
            # New supplemental pass covers may accompany the reader, but no registered pair can disappear.
            old_pairs, new_pairs = set(data_rows(pso.read_bytes())), set(data_rows((tables / 'pso_pairs.tsv').read_bytes()))
            if not old_pairs <= new_pairs: return False
            for line in new_pairs - old_pairs:
                if not line.strip(): continue
                pair = line.decode().split('\t')
                if len(pair) != 2 or old.get(pair[0], ('', '', ''))[1] != 'vertex' or old.get(pair[1], ('', '', ''))[1] != 'pixel': return False
        geo = g.table('geo_pairs.tsv')   # a registered vertex / geometry pair (its mesh library, dmsh_chain.mesh_pairs) cannot disappear either
        if geo.is_file() and not set(data_rows(geo.read_bytes())) <= set(data_rows((tables / 'geo_pairs.tsv').read_bytes())): return False
        return True
    except (OSError, UnicodeError, ValueError): return False


def _mod_scan_has_unread(note):
    m = re.search(r'\bunread: (\d+)', note)
    return bool(m and int(m.group(1)) > 0)


def scan_mod_shaders(py, repo, roms, mains, dlc_roms, mods, pkg, env, logs, inputs, g, use_host=None):
    """Pre-scan RomFS mod folders via shader_split.py --check-mods and return a content digest when they hold shaders
    (or Unity files needing game bundle type trees), or None when they hold none. Keying the main split on that digest
    means shaderless mods and edits to non-shader mod files leave the split and shader libraries cached."""
    kf = pkg.with_name(pkg.name + '.mods.key')
    mod_stats = [x for i, folder in enumerate(mods) for x in (('mod', i), ('stat', Path(folder)))]
    host = []
    def ensure_host():
        nonlocal env
        if use_host and not host:
            host_input, env = use_host()
            host.extend(host_input)
        return host
    last_host = ensure_host() if _mod_scan_has_unread(last_note(kf)) else []
    key = fingerprint(*inputs, *mod_stats, *split_profile_settings(g), *last_host)
    cached = reused(kf, key) if key else None
    if cached is None:
        ensure_host()
        rmtree(kf)
        PROG.set(step='reading the mod folders')
        pkg.parent.mkdir(parents=True, exist_ok=True)
        log = logs / 'mod_shaders.log'
        lists = [json.dumps(list(map(str, paths))) for paths in (roms, mains, mods)]
        cmd = [py, repo / 'dm/gfx/tools/shader_split.py', '--check-mods', *lists]
        if dlc_roms: cmd += ['--dlc', json.dumps(list(map(str, dlc_roms)))]
        if run(cmd, log, env=env, fatal=False):
            say(f'the mod folders could not be read for shaders, the build goes on without them (see {log})')
            return None
        lines = re.findall(r'^mod shaders: .*$', log.read_text(errors='replace'), re.M)
        if not lines:
            say(f'the mod folders could not be read for shaders, the build goes on without them (see {log})')
            return None
        cached = lines[-1]
        if key:
            write_key = fingerprint(*inputs, *mod_stats, *split_profile_settings(g), *(host if _mod_scan_has_unread(cached) else []))
            kf.write_text(f'{write_key}\n{cached}\n')
    m = re.search(r'; digest: ([0-9a-f]+)$', cached)
    say(cached[:m.start()] if m else cached)
    return m.group(1) if m else None


def split_shaders(py, repo, roms, mains, pkg, env, logs, g, provisional=False, oodle=None, dlc_roms=(), derive_dlc=None, derive_compute=None, glslc_play=(), write_tables=None, mods=(), modules=None):
    """The shader split into pkg, writing the tables into the profile when write_tables is True (the default for provisional/derived profiles and registered profiles without committed shader tables)
    or checking them against the profile's committed tables otherwise. The package is reused when the extractor and the modules it imports, the profile settings and tables it reads or is checked against,
    the DLC RomFS roots, each version's modules, RomFS (paths and sizes) and run-time capture, and the package's own contents are as at the last successful split. Returns the package's content key, the shader build's input (a damaged copy, ALLOW_DAMAGED, is keyed by its RomFS files' times and its damage list, so only the same extraction reuses it): a split that runs
    again because a reader of another engine changed writes the same package, and the iOS shaders stay reused.
    oodle: for decoder-backed packs, builds or reuses the Mac host and returns DM_OODLE_HOST / DM_OODLE_MODULES. The decoder is the game's own code, so what it decodes follows from the rewritten modules
    (the folder modules) and DECODER, and the host is built only for a split that runs. A host that stops or cannot run the decoder makes its files unreadable instead: a split that left files out is reused only
    with the same host, byte for byte, so a host fix reads them again. Both macOS and iOS builds share this extraction cache."""
    names = ('shader_map.tsv', 'shader_facts.tsv', 'shader_pairs.tsv')
    write_tables = bool(provisional) if write_tables is None else bool(write_tables)
    PROG.stage('shader split', step='checking the inputs')   # then the count of files and archive ranges scanned (shader_split.py's progress lines); the package and tables come at the end
    kf, outputkf = pkg.with_name(pkg.name + '.key'), pkg.with_name(pkg.name + '.outputs.key')
    inputs = [('files', without_loader(repo, shader_split_files(repo))), bool(provisional), bool(write_tables), 'split-v3']
    sib_roms = []
    for r, m in zip(roms, mains):
        inputs += [('files', [m] + [m.parent / n for n in g.modules_in(m.parent) if n != 'main']), ('stat' if provisional or ALLOW_DAMAGED else 'tree', r)]
        if ALLOW_DAMAGED: inputs += [('files', [rfs.Path(r).with_name('RomFS.img.formats')])]   # check_formats' list of the damaged files
        progs = Path(r).parent / pack_nup.PROGRAMS
        if progs.is_dir():
            for sib in files_with_suffix(progs, '.img'):
                if not sib.with_name(sib.name + '.staged').is_file() and sib not in sib_roms:
                    sib_roms.append(sib)
                    inputs += [('stat' if provisional or ALLOW_DAMAGED else 'tree', sib)]
        for setting, folder, pattern in (('DM_GLSLC_CAPTURE', 'glslc_capture', '*.glslc'), ('DM_UE_SHADERS', 'ue_shaders', '*.ushaderbytecode')):
            capture = Path(env.get(setting) or r.parent / folder)
            inputs += [('stat', capture) if provisional else ('files', sorted(capture.glob(pattern)))]   # its files, not where it is: the same build reached through a moved folder or a link keeps its split
    if env.get('DM_NRO_DIR'): inputs += [('files', sorted(p for p in Path(env['DM_NRO_DIR']).glob('*.nro') if not p.name.startswith('._')))]   # NROs captured from a boot (capture_nro), not their AppleDouble files
    play_files = []
    for folder in dict.fromkeys(Path(d).expanduser().resolve() for d in glslc_play):
        if not folder.is_dir(): raise BuildError(f'no such GLSLC capture folder (--glslc-play): {folder}')
        play_files.extend(p for p in sorted(folder.glob('*.glslc')) if p.is_file() and re.fullmatch(r'[0-9a-f]{16}\.glslc', p.name))
    if play_files: inputs += ['glslc_play', ('files', play_files)]
    inputs += dlc_inputs(dlc_roms)
    if dlc_roms and env.get('DM_AOC_UE_SHADERS'):
        aoc_ue = Path(env['DM_AOC_UE_SHADERS'])
        if aoc_ue.is_dir():
            aoc_files = sorted(p for p in aoc_ue.glob('*/*.ushaderbytecode') if not p.name.startswith('._'))
            inputs += [('stat', aoc_ue)] if provisional else ['aoc_ue', [(p.parent.name, p.name) for p in aoc_files], ('files', aoc_files)]
    if oodle:
        if modules is None: raise ValueError('split_shaders requires modules when oodle is set')
        inputs += [('files', [repo / DECODER]), ('modules', package_key(modules))]
    host = []   # the host's bytes as an input, once it is built
    def use_host():
        nonlocal env
        if oodle and not host:
            PROG.set(step='building the Mac host for the game\'s own decoder')
            env = dict(env, **oodle()); host.append(('files', [Path(env['DM_OODLE_HOST'])]))
        return host, env
    mod_digest = scan_mod_shaders(py, repo, roms, mains, dlc_roms, mods, pkg, env, logs, inputs, g, use_host=use_host) if mods else None
    if mod_digest: inputs += [('mods', mod_digest)]
    last_host = use_host()[0] if 'unreadable' in last_note(kf) else []   # the last split's key has the host when it left files out; a wrong guess only splits again
    # A damaged copy (ALLOW_DAMAGED) is reused too, but only as the same extraction: a repaired copy keeps every path and size, all 'tree' sees, so its RomFS is keyed by 'stat' (the
    # files' times, which an extraction writes again; inside RomFS.img, the image's) and by the damage list. Its key was None before, which kept the shader step from reusing as well:
    # Ocarina of Time's three damaged textures cost every build the split and all 42,848 shaders restored from the cache, about eleven minutes
    key = fingerprint(*inputs, *split_profile_inputs(g), *last_host)
    registered_map = '' if write_tables else str(g.table('shader_map.tsv'))
    dlckf, dlckey = pkg.with_name(pkg.name + '.dlc.key'), None
    cskf, cskey, promoted = pkg.with_name(pkg.name + '.compute.key'), None, None
    def promote(derive, kind):
        nonlocal g, provisional, write_tables, env, promoted
        g, provisional, write_tables, promoted = derive(), True, True, kind; inputs[1] = True; inputs[2] = True
        env = dict(env, DM_GAMES_DIR=gamemod.join_games_dir([g.dir.parent, *gamemod.extra_dirs(env)]), DM_GAMES_FIRST='1')
    if not write_tables and derive_dlc:
        dlckey = fingerprint(key, ('files', [Path(__file__)])) if key else None   # proof pins the comparison code as well as the registered tables and every split input
        if dlckey and reused(dlckf, dlckey) is not None:
            promote(derive_dlc, 'dlc')
            key = fingerprint(*inputs, *split_profile_inputs(g), *last_host)
    if not write_tables and derive_compute:
        cskey = fingerprint(key, ('files', [Path(__file__)])) if key else None
        if cskey and reused(cskf, cskey) is not None:
            promote(derive_compute, 'compute')
            key = fingerprint(*inputs, *split_profile_inputs(g), *last_host)
    have_tables = all(g.table(n).is_file() for n in names) if write_tables else True
    have_pairs = all(side_table(g, pkg, n).is_file() for n in SPLIT_SIDE_TABLES)   # a split from before geo_pairs.tsv runs again once
    if key and pkg.is_dir() and have_tables and have_pairs and (note := reused(kf, key)) is not None:
        pkg_key = package_key(pkg)
        if reused(outputkf, split_output_key(pkg, g, pkg_key)) is not None:
            PROG.end(f'{note}, reused (inputs unchanged)'); return pkg_key
    use_host()
    PROG.set(step='splitting')
    tmp = pkg.with_name(pkg.name + '.partial'); rmtree(tmp); (tmp / 'tables').mkdir(parents=True)
    def counted(ln):   # shader_split.py's 'progress: <done>/<total>'
        if m := re.fullmatch(r'progress: (\d+)/(\d+)', ln): PROG.set(done=int(m[1]), total=int(m[2]), unit='files')
    extra = [json.dumps(list(map(str, dlc_roms)))] if dlc_roms or play_files else []
    if play_files:
        manifest = tmp / 'glslc_play.json'
        manifest.write_text(json.dumps([str(p) for p in play_files]))
        extra.append(str(manifest))
    flags = (['--json-paths']
             + (['--sibling-roms', json.dumps(list(map(str, sib_roms)))] if sib_roms else [])
             + (['--mods', json.dumps(list(map(str, mods)))] if mod_digest else []))
    run([py, repo / 'dm/gfx/tools/shader_split.py', *flags, json.dumps(list(map(str, roms))), json.dumps(list(map(str, mains))), tmp / 'pkg'] + [tmp / 'tables' / n for n in names + ('pso_pairs.tsv',)] + extra,
        logs / 'shader_split.log', env=dict(env, DM_SPLIT_REGISTERED_MAP=registered_map), on_line=counted)
    text = (logs / 'shader_split.log').read_text(errors='replace')
    m = re.search(r'shaders: (\d+) \(', text)
    bad = re.search(r'^\[RED\] (\d+) file\(s\) could not be read.*$', text, re.M)   # the split leaves out a file no reader reads (its own red line per file in the log) and goes on
    if bad and not provisional and not ALLOW_DAMAGED:   # --allow-damaged still has to pass every registered shader-table comparison below
        raise BuildError(f'{bad.group(0).removeprefix("[RED] ")}; some game files could not be read (each file in {logs / "shader_split.log"})')
    if bad: say(f'{bad.group(0)}; the IPA goes without them (each file in {logs / "shader_split.log"})')
    if m and m.group(1) == '0':   # dmsh_build.py would make no library, and the iOS shader step stop with no word of why
        media = [(magic, name) for magic, name in pg.MAGICS if name in NON_SHADER_MAGICS]
        unknown = unknown_headers((f for r in (*roms, *sib_roms, *dlc_roms) for f in pg.romfs_files(r)), 5, media)   # keep shader/archive headers too: the split found nothing in them. Here too: a registered profile has no survey, and a report often holds only this error
        raise BuildError('\n'.join(['the shader split found no shaders in main or the RomFS: the game keeps them in a form shader_split.py does not read; locate them (docs/agents) and add a reader']
                                   + (['The largest files of no common media format, by first four bytes and extension:'] + unknown if unknown else [])))
    # pso_pairs.tsv (supplemental BAHS variations and legacy Unity pass-input covers): checked like the others where the profile has one; else kept beside the
    # package, where dmsh_build.py reads it too, so padding and the pipeline prebuild use the same pairs
    if not write_tables and derive_dlc and optional_shader_change(g, tmp / 'tables'):
        promote(derive_dlc, 'dlc')
    if not write_tables and derive_compute and compute_reader_additions(g, tmp / 'tables', text):
        promote(derive_compute, 'compute')
    # geo_pairs.tsv (vertex / geometry pairs of shader variations, which get mesh libraries: dmsh_chain.mesh_pairs) the same way: shader_split.py writes it beside shader_pairs.tsv
    for n in SPLIT_SIDE_TABLES:
        if write_tables or g.table(n).is_file(): names += (n,)
        else: shutil.copyfile(tmp / 'tables' / n, pkg.with_name(n))
    if write_tables:   # working / provisional profile takes the tables as they come
        for n in names: shutil.copyfile(tmp / 'tables' / n, g.table(n))
    else:
        # Data rows byte-identical to the profile's = the same game files the tables were built from; if not, stop (the profile's tables are left alone). Only data rows are compared: the header of Engage's profile tables was written by an older shader_split
        diff = [n for n in names if data_rows((tmp / 'tables' / n).read_bytes()) != data_rows(g.table(n).read_bytes())]
        if diff:
            rows = '\n'.join(table_difference(n, g.table(n).read_bytes(), (tmp / 'tables' / n).read_bytes()) for n in diff)
            raise BuildError(f'the split shader tables differ from game profile {g.id}\'s:\n{rows}\nEither these game files are not the versions the profile registers, or shader_split.py now reads them differently and the profile\'s tables were not split again (the split\'s tables: {tmp / "tables"})')
    rmtree(kf); rmtree(outputkf); swap_in(tmp / 'pkg', pkg); rmtree(tmp)
    note = (f'{int(m.group(1)):,} shaders' if m else '') + (f', {bad.group(1)} file(s) unreadable' if bad else '')
    pkg_key = None
    if key:   # an own profile's tables are outputs too; the next split checks the profile after they were written
        key = fingerprint(*inputs, *split_profile_inputs(g), *(host if bad else []))
        pkg_key = package_key(pkg)
        outputkf.write_text(split_output_key(pkg, g, pkg_key) + '\n')
        kf.write_text(f'{key}\n{note}\n')
    if promoted == 'dlc' and dlckey: dlckf.write_text(f'{dlckey}\nOptional shader content\n')
    else: rmtree(dlckf)
    if promoted == 'compute' and cskey: cskf.write_text(f'{cskey}\nNewly decoded compute kernels\n')
    else: rmtree(cskf)
    PROG.end(note)
    return pkg_key


def shader_keys(g, source_prefix=''):   # the shaders dmsh_build.py builds, shared by progress and the stale-library event
    keys = set()
    for ln in g.table('shader_map.tsv').read_text(errors='replace').splitlines():
        c = ln.rstrip('\n').split('\t')
        if len(c) > 4 and c[0].endswith('.bin') and c[4].startswith(source_prefix): keys.add(c[3])
    return keys


SHADER_MISSING = re.compile(r'\[RED\] (?:shader ([0-9a-f]{16}) \([^)]*\) failed to load:|failed to load shader ([0-9a-f]{16})_b:)')   # what the host logs for a shader its library lacks (nvn_mtl.m)


def seen_listed(g):   # the keys of the profile's shader_seen.tsv
    return set(re.findall(r'^[0-9a-f]{16}\b', g.table('shader_seen.tsv').read_text(errors='replace'), re.M))


def seen_logs(work, app):   # the logs a --seen-shaders build reads: the run command's, the app's and the one before it (only opening the app and quitting in its settings window starts a new log)
    logs = Path(os.path.expanduser('~/Library/Logs/nxnative'))
    return work / 'run/host.log', logs / f'{app:016X}.log', logs / f'{app:016X}.prev.log'


def seen_lists(work, app):   # the keys the hosts themselves kept of what their library lacked (DM_NVN_MISSING_KEYS, nvn_mtl.m shader_missing_note): the run command's and the app's. A log is gone after two more starts; these stay, and hold each key once
    return work / 'run/shader_missing.txt', Path(os.path.expanduser('~/Library/Application Support/nxnative')) / f'{app:016X}' / 'shader_missing.txt'


def seen_keys(g, sh, logs, lists=()):
    """The keys of a partial Mac library: the profile's shader_seen.tsv, those of the last partial build (sh/partial-keys.txt), those the logs report missing and those the hosts kept (lists, seen_lists). The file keeps what earlier runs added, as a
    shader that loads no longer shows in the next log. Imported play captures also go in on the first rebuild. Only keys of the shader map go in: a list or a log of another game version may name others, and the builder knows only the map's. No key at all stops
    the build, as the builder takes no keys for the whole map. Returns the keys, sorted"""
    listed, known, done = seen_listed(g), shader_keys(g), sh / 'partial-keys.txt'
    try: earlier = set(done.read_text().split())
    except OSError: earlier = set()
    found = set()
    for log in logs:
        try: found.update(a or b for a, b in SHADER_MISSING.findall(log.read_text(errors='replace')))
        except OSError: pass
    for kept in lists:   # a whole line of 16 digits: a line a stopped host left half written is no key
        try: found.update(re.findall(r'^[0-9a-f]{16}$', kept.read_text(errors='replace'), re.M))
        except OSError: pass
    played = shader_keys(g, GLSLC_PLAY_SOURCE)
    modded = shader_keys(g, MODS_SOURCE)
    keys = sorted((listed | earlier | found | played | modded) & known)
    if not keys: raise BuildError(f'none of the {len(listed):,} shaders in {g.table("shader_seen.tsv")} is in this version\'s shader map: build the whole map, without --seen-shaders')
    sh.mkdir(parents=True, exist_ok=True); atomic_text(done, ''.join(k + '\n' for k in keys))
    extra = len(set(keys) - listed - played - modded)
    new = len(played - listed)
    new_mods = len(modded - listed - played)
    say(f'partial shader library: {len(keys):,} of {len(known):,} shaders ({len(listed & known):,} from the profile\'s playtests' + (f', {extra:,} that earlier runs reported missing' if extra else '')
        + (f', {new:,} from gameplay captures' if new else '')
        + (f', {new_mods:,} from mods' if new_mods else '')
        + '); the rest will not draw, so areas the list does not cover draw incomplete until this script runs again')
    return keys


class ShaderWatch:
    """Progress of dmsh_build.py, from the small JSON file it rewrites at most every half second and on every phase change (DMSH_PROGRESS): the cache check over every key, the compile
    (plus any RT or mesh libraries), writing the library image(s), and, in a full build, the c1 guard and uniform read extent tables. It used to be read from the files dmsh_build.py
    wrote, one per shader output, which it no longer leaves on disk"""
    def __init__(self, path): self.path = path

    def __call__(self):
        try: p = json.loads(self.path.read_text())
        except (OSError, ValueError): return None
        step = p.get('step') or 'compiling'
        cached, misses = p.get('cached', 0), p.get('misses')
        if step == 'cache check':
            return {'step': step, 'done': p['done'], 'total': p['total'], 'unit': 'shaders', 'note': f'{cached:,} cached'}
        if step == 'compiling':
            return {'step': step, 'done': p.get('done', 0), 'total': p.get('total', 0), 'unit': 'shaders', 'note': f'{misses:,} not cached' if misses else ''}
        out = {'step': step}
        if 'done' in p: out['done'] = p['done']
        if 'total' in p: out['total'] = p['total']
        if p.get('unit'): out['unit'] = p['unit']
        if p.get('bytes'): out['note'] = amount(p['bytes'], 'B')
        elif p.get('note'): out['note'] = p['note']
        return out


def spirv_cross(repo, env=None):   # resolve the same selection the shader tools run, including an executable name on PATH
    env = os.environ if env is None else env
    selected = env.get('SPIRV_CROSS', str(repo / 'dm/gfx/tools/spirv_cross_bin/spirv-cross'))
    return Path(shutil.which(selected, path=env.get('PATH')) or selected)


def toolchain(repo, env=None):   # Metal is a separate Xcode download: its version and SDK must invalidate reuse too
    return (('cmd', ['xcodebuild', '-version']), ('files', [spirv_cross(repo, env)]),
            *(('tool', ['xcrun', '-sdk', sdk, *args]) for sdk in ('macosx', 'iphoneos')   # 'tool': without the machine's lines (InstalledDir, Target), as the per-shader keys take it
              for args in (['metal', '--version'], ['metallib', '--version'], ['--show-sdk-version'], ['--show-sdk-build-version'])))


def prune_stale_chains(sh, chain):
    """Remove the shader libraries of other chain versions, and their keys, once the build for this one succeeded: sh/cache/b-<old> (Mac), sh/ios/b-<old> (iOS), sh/ios/b-<old>.key and sh/mac-b-<old>.key.
    A chain change translates every shader again into a new b-<chain>/, so each upstream update left another 2 GB for Breath of the Wild (two old folders: 4.4 GB). The host and the packers read only
    b-<chain>/, shader_regressions.py compares this build with the one before it (already done, and the next chain change compares with this one), and the Metal compile cache (metallib/ in sh/cache/cas-<chain>.db, keyed by the MSL)
    holds what the old libraries compiled. Called only after the libraries, their tables and the key are in place, so a stopped or failed build keeps the old ones. Only names of the exact form
    b-<12 hex digits> go (the key files with .key, the Mac's with a mac- prefix), never another entry. A removal that fails is a [RED] line, not an error: the build is done, and the next one tries
    again. Returns the chain versions removed"""
    def listing(d, pat): return [d / n for n in (os.listdir(d) if d.is_dir() else []) if re.fullmatch(pat, n) and n not in (f'b-{chain}', f'b-{chain}.img', f'b-{chain}.key', f'mac-b-{chain}.key')]
    old = [p for d in (sh / 'cache', sh / 'ios') for p in listing(d, r'b-[0-9a-f]{12}') if p.is_dir()]
    old += [p for d, pat in ((sh / 'ios', r'b-[0-9a-f]{12}\.key'), (sh, r'mac-b-[0-9a-f]{12}\.key'), (sh / 'cache', r'b-[0-9a-f]{12}\.img(\.part)?'), (sh / 'ios', r'b-[0-9a-f]{12}\.img(\.part)?')) for p in listing(d, pat) if p.is_file()]
    gone, size = [], 0
    for p in old:
        try: n = tree_size(p)[1] if p.is_dir() else p.stat().st_size; retire(sh.parent, p)
        except OSError as e: say(f'[RED] could not remove old shader libraries {p}: {e}'); continue
        gone.append(p); size += n
    if not gone: return []
    names = sorted({re.sub(r'\.(key|img(\.part)?)$', '', p.name).removeprefix('mac-') for p in gone})
    say(f'removed old shader libraries {", ".join(names)} ({amount(size, "B")}) to {OBSOLETE}/')
    return names


def prune_shader_cache(sh, chain):
    """Remove the compile cache entries the current chain's last full build did not use, with prune_stale_chains and under the same conditions (issue #1033). Returns the number of shaders removed.
    The other generations of sh/cache go whole (shader_cache.drop_generations): the files of older chains (cas-<chain>.db, a development build's too) and cas.db, the one file of every chain from
    before them, once a target this build compiled nothing for has taken the newest of their Metal compiles. Ocarina of Time's cas.db held about seven chains' compiles: 52 GB, 10 GB of them in use.
    In the chain's own file, the per-shader entries (shader/<digest>) the build did not list go: a shader's digest covers the profile's inputs too, so an edit of the shader map within one chain
    leaves old ones. The digests in use are listed by dmsh_build.py's full build in b-<chain>/_b_cas.txt beside the Mac outputs (every full build writes them); index/ cannot tell, since a cache
    hit does not rewrite it. No list (libraries from before the list): no entry goes. An entry newer than the list stays. Removals that fail are one [RED] line, as for the libraries.
    Logs the space of the sources and reflection: an entry's libraries are the Metal compiles'"""
    folder = sh / 'cache'
    shader_cache.drop_generations(folder, chain, say, remove=lambda p: retire(sh.parent, p))
    used = shader_lib.view(folder / f'b-{chain}') / '_b_cas.txt'
    try: keep, since = set(used.read_text().split()), used.stat().st_mtime
    except OSError: return 0
    if not shader_cache.exists(shader_cache.chain_file(folder, chain)): return 0
    store = shader_cache.Store(shader_cache.chain_file(folder, chain), say)
    try: n, size = store.prune_shaders(keep, since)
    finally: store.close()
    if n: say(f'removed old shader cache entries: {n:,} ({amount(size, "B")})')
    return n


def shader_profile_key(py, repo, env, g):
    """The profile's part of the shader step's key: the game and the digest of its shader inputs (dmsh_chain.py --inputs: the shader tables, geo_mesh.tsv, geo_pairs.tsv, bf_want.tsv and the
    nvn_* / shader_* keys), which the libraries' stamp records and every per-shader cache key already assumes are all a shader build reads of the profile. Hashing every profile file
    instead restored every library from the cache and rewrote the image after an edit of the game's note or prewarm list. Without the digest: every file and the loader"""
    r = subprocess.run([str(py), str(repo / 'dm/gfx/tools/dmsh_chain.py'), '--inputs'], env=env, capture_output=True, text=True)
    words = r.stdout.split() if r.returncode == 0 else []
    if words: return ('shader inputs', g.id, words[-1])
    say(f'[RED] dmsh_chain.py --inputs gave no digest ({(r.stderr.strip().splitlines() or ["exit code " + str(r.returncode)])[-1]}): the shader step is keyed on every profile file, so any profile edit rebuilds it')
    return ('files', profile_files(g) + [repo / PROFILE_LOADER])


def stale_shaders(py, repo, env, lib_dirs, chain, g):
    """Why cached shader libraries cannot be reused by the build that starts: (reason, old, new, count) or None. 'chain': library folders b-<V> of another translation chain (lib_dirs: the
    selected targets' cache folders) have libraries without a completed current build; old is those folders' names, new b-<chain>. A full build writes its stamp only at the end,
    so a partial current-chain output must not hide the old libraries. 'inputs': the current chain's stamp names different profile inputs (dmsh_chain.py --inputs).
    count: base libraries scheduled, once per current shader key and selected target, including cache restores, never copies retained in older chains"""
    cur = [d / f'b-{chain}' for d in lib_dirs]
    cached = [d for d in cur if shader_lib.has_library(d)]
    other = []
    for root, d in zip(lib_dirs, cur):
        if d in cached and lib_head(d): continue
        other.extend(old for old in sorted({Path(shader_lib.folder_of(p)) for p in root.glob('b-*')}) if old.name != d.name and shader_lib.has_library(old))
    if other: return ('chain', ', '.join(sorted({d.name for d in other})), f'b-{chain}', len(shader_keys(g)) * len(lib_dirs))
    if not cached: return None
    r = subprocess.run([str(py), str(repo / 'dm/gfx/tools/dmsh_chain.py'), '--inputs'], env=env, capture_output=True, text=True)
    new = r.stdout.split()[-1] if r.returncode == 0 and r.stdout.split() else None
    for d in cached:
        have = lib_head(d)   # '# chain b-<V> inputs <digest>', None without a stamp
        if new and have and have.split()[-1] != new: return ('inputs', have.split()[-1], new, len(shader_keys(g)) * len(lib_dirs))
    return None


def pack_libraries(sh, chain, pull=None):
    """Each finished library folder as one file, which the host and the tools read in place (shader_lib.py). pull False: nothing reads the iPhone's pulling libraries (ios_wants_pulling), which stay out of its
    image, so the IPA packs that file as it is and reuses it. A build that wants them again compiles them"""
    def report(step):
        last = 0.0
        def on_progress(done, total, size):
            nonlocal last
            now = time.monotonic()
            if done and done < total and now - last < 0.5: return
            last = now
            PROG.set(step=step, done=done, total=total, unit='files', note=amount(size, 'B') if size else '')
        return on_progress
    shader_lib.pack(sh / 'cache' / f'b-{chain}', say, on_progress=report('writing the Mac library image'))
    shader_lib.pack(sh / 'ios' / f'b-{chain}', say, leave_out=pull is False, on_progress=report('writing the iOS library image'))


def ios_gpus(gpu_option):
    """The GPU architectures of the iPhone's pipeline archive, as build_ipa.sh gets them (DM_PSO_GPUS): --gpu / PSO_GPUS, else none (the device builds the bases on its first start)."""
    try:
        return gamemod.ios_pso_gpus((gpu_option or '').strip() or None)
    except ValueError as e:
        raise BuildError(str(e)) from None


def ios_wants_pulling(g, gpus, prepare_xcode, env):
    """Keep the libraries the device's prebuild and hybrid pipelines need (Metal 4 pipelines are on by default on iOS).
    IOS_PULL=0 opts out, except for an offline archive or Xcode project, which always takes them (as build_ipa.sh does)."""
    if prepare_xcode or (gpus != 'none' and g.table('shader_pairs.tsv').is_file()): return True
    return (env.get('IOS_PULL') or '1') == '1'


def build_shaders(py, repo, sh, xlate, env, logs, g, pkg_key=None, mac=False, seen=None, pull=None):
    """The iOS shader libraries (dmsh_build.py, which also builds the Mac's into sh/cache when the build wants them), or with mac only the Mac's (a Mac-only build: no IOSOUT). Returns the folder the host takes
    them from. Reused when the shader package (pkg_key, its content; None never reuses) and the chain's tools, the translator's bytes, profile and compilers are as at the last successful build:
    dmsh_build.py would only restore every shader from its cache (63,000 for Breath of the Wild: about 100 s). The key of the iOS libraries is sh/ios/b-<chain>.key, that of the Mac's
    sh/mac-b-<chain>.key (not in sh/cache, whose b-* entries dmsh_build.py reads as library folders). Each target writes only its own key (an iOS build that keeps a Mac build's libraries, both); either is taken only
    while the Mac sources and reflection carry a full build's stamp (inputs.tsv) for c1_full.tsv and cb_extent.tsv to name (chain_tables).
    Switching targets translates again (the per-shader keys include the iOS compile convention); the Metal compile cache (dmsh_mtlcache.py) reuses previously compiled MSL for that target.
    After success the libraries of other chain versions and the cache entries this chain's build did not use are removed (prune_stale_chains, prune_shader_cache), the libraries become one file each,
    b-<chain>.img beside the folder's name, read in place (shader_lib.py), and the compile cache is one file per chain, sh/cache/cas-<chain>.db (shader_cache.py), read in place and into which a cache folder from before it moves: a reused step touches none of their files.
    seen (--seen-shaders, a Mac-only build): only those keys, into sh/partial/b-<chain>, emptied first, with its key inside; the full build's libraries, its key and the cache are left as they are, and the
    per-shader cache (DMSH_CAS) is the full build's, so a later full build reuses this work. It gets no stamp and no c1_full.tsv or cb_extent.tsv, on purpose: beside a stamp the host would take the tables'
    silence on a shader the partial build never saw as proof it is safe (no chain_tables, no shader_regressions, no pruning; the host logs the missing stamp in red at each start)
    pull: an iPhone build's ios_wants_pulling. False neither compiles the pulling libraries nor keeps them in its image; True does not reuse an image without them"""
    ios, log = sh / 'ios', logs / 'dmsh_build.log'
    PROG.stage('Mac shaders' if mac else 'iOS shaders')
    chain = chain_of(repo)
    cache = sh / 'cache'
    misplaced = sh / 'partial-cache.db'
    if cache.is_file():
        # A fresh partial build used this path as a database when the cache directory did not exist.
        shader_cache.Store(cache, say).close()   # fold a stopped build's WAL into the file before moving it
        cache.rename(misplaced)
    cache.mkdir(parents=True, exist_ok=True)   # DMSH_CAS treats an absent path as a database file
    if misplaced.is_file():
        misplaced.rename(cache / shader_cache.LEGACY)
    shader_cache.adopt(cache / 'cas', shader_cache.chain_file(cache, chain), say)
    out = sh / 'partial' if seen else sh / 'cache' if mac else ios
    mac_lib, ios_lib = sh / 'cache' / f'b-{chain}', ios / f'b-{chain}'
    libs, kf, kmac = out / f'b-{chain}', ios / f'b-{chain}.key', out / 'key' if seen else sh / f'mac-b-{chain}.key'
    pso_pairs, geo_pairs = (side_table(g, sh / 'pkg', n) for n in SPLIT_SIDE_TABLES)   # the split's copies are shader inputs too (vs_pad, dmsh_chain.mesh_pairs)
    if pkg_key:
        PROG.set(step='checking the inputs')
        key = fingerprint(pkg_key, ('files', chain_files(repo)), translator_key(xlate), shader_profile_key(py, repo, env, g), ('files', [pso_pairs, geo_pairs]), *toolchain(repo, env),
                          {k: env.get(k) for k in ('XLATE_DEBUG', 'XLATE_REDUCED')}, *((seen,) if seen else ()), env=env)
        # Each target checks only its own key; a full iOS reuse also checks that the shared Mac outputs (reflection/tables) match the iOS library.
        note = reused(kmac if (seen or mac) else kf, key)
        shared_ok = seen or mac or (
            lib_head(ios_lib) is not None and lib_head(ios_lib) == lib_head(mac_lib)
            and (not kmac.is_file() or reused(kmac, key) is not None)
        )
        # the libraries are the last build's, so are tables that name their stamp; a missing or stale one is made from that build's Mac outputs, and without them the step runs again
        lost_pull = pull and not mac and not seen and shader_lib.left_out_pulling(libs)   # includes an image built before pulling libraries were kept by default
        if lost_pull: say('the app now needs the pulling vertex libraries, which this image left out: building them')
        if shader_lib.has_library(libs) and note is not None and not lost_pull and shared_ok and (seen or chain_tables(py, repo, sh, env, logs, g, chain)):
            if not seen: prune_stale_chains(sh, chain); prune_shader_cache(sh, chain); pack_libraries(sh, chain, None if mac else pull)   # folders from before this become the one file here
            PROG.end(f'{note}, reused (inputs unchanged)'); return out
    else: key = None
    rmtree(kmac)
    if not seen and (not mac or key is None or reused(kf, key) is None): rmtree(kf)
    if seen: rmtree(out)   # what a run leaves is what it built; its keys are in partial-keys.txt
    # The Metal work follows from what the build produces: an iPhone build needs only the iOS libraries (the macOS
    # metallibs are about half of the compile and never enter the IPA), a Mac build only the Mac's, and a build that
    # wants both compiles both. The Mac sources and reflection are written either way (c1_full / cb_extent come from them).
    # An iPhone build of a folder that holds this chain's Mac libraries (a --platform mac build, whose run command takes
    # them from there) builds them again too: a full dmsh_build.py run removes every output of the folder first, so that
    # a stale key keeps no old library, and restores only the targets it builds. The Metal compile cache gives back every
    # library whose MSL was compiled before.
    keep_mac = not mac and shader_lib.has_library(sh / 'cache' / f'b-{chain}')
    benv = dict(env, XLATE=str(xlate), IOSOUT=str(ios), DMSH_TARGETS='mac' if mac else 'mac,ios' if keep_mac else 'ios')
    if ALLOW_OTHER_METAL: benv['DM_ALLOW_OTHER_METAL'] = '1'
    if mac: del benv['IOSOUT']   # dmsh_build.py builds the iOS libraries only with IOSOUT
    elif pull is False: benv['DMSH_IOS_PULL'] = '0'   # nothing in this app reads them
    if seen: benv['DMSH_CAS'] = str(cache)   # the full build's folder: this chain's file there
    benv['DMSH_TABLE_MEMO'] = str(sh / 'cache')   # c1_guard.py / cb_extent.py keep each shader's answer there: a build that restores every shader makes the tables in seconds
    prog = sh / 'progress.json'; rmtree(prog); benv['DMSH_PROGRESS'] = str(prog)   # dmsh_build.py's progress (ShaderWatch)
    try: PROG.watch(ShaderWatch(prog))
    except Exception: pass   # progress never stops the build
    try: stale = None if seen else stale_shaders(py, repo, env, [sh / 'cache'] if mac else [sh / 'cache', ios] if keep_mac else [ios], chain, g)
    except Exception: stale = None   # a note never stops the build
    if stale:
        reason, old, new, n = stale
        PROG.event('shaders_stale', reason=reason, old=old, new=new, count=n)
        say(f'[NOTE] cached shader libraries cannot be reused ({old} -> {new}): ' + ('the translation chain changed' if reason == 'chain' else 'the game profile\'s shader inputs changed')
            + f'; {n:,} base libraries scheduled (including cache restores; later builds reuse as before)')
    if mac and not seen and g.table('shader_seen.tsv').is_file():
        say(f'building the whole shader map, {len(shader_keys(g)):,} shaders: hours for a large one the first time. --seen-shaders builds only the {len(seen_listed(g)):,} the profile\'s playtests used, in minutes; areas they do not cover then draw incomplete')
    if not seen:   # the run's folder replaces the library: a stopped build keeps no old shaders under the same chain, as dmsh_build.py removes a folder's
        shader_lib.remove_image(sh / 'cache' / f'b-{chain}')
        if not mac: shader_lib.remove_image(ios / f'b-{chain}')
    run([py, repo / 'dm/gfx/tools/own_compilers.py', sh / 'pkg', out if seen else sh / 'cache', *(seen or ())], log, env=benv)
    PROG.watch(None)
    if not seen and not chain_tables(py, repo, sh, env, logs, g, chain): raise BuildError(f'no stamped Mac shader outputs in {sh / "cache" / f"b-{chain}"} (inputs.tsv): dmsh_build.py did not finish a full build')
    what = 'Mac' if mac else 'iOS'
    n = sum(1 for _ in shader_lib.view(libs).glob('*_b.metallib')) if shader_lib.exists(libs) else 0   # the image dmsh_build.py writes (a folder from an older chain)
    if n == 0: raise BuildError(f'no {what} shader libraries in {libs}')
    say(f'{n} {what} shader libraries ({libs})')
    if keep_mac: say(f'{sum(1 for _ in shader_lib.view(sh / "cache" / f"b-{chain}").glob("*_b.metallib"))} Mac shader libraries kept for the Mac run command ({sh / "cache" / f"b-{chain}"})')
    t = log.read_text(errors='replace')
    if own := re.search(r'^note: (built with this Mac\'s compilers.*)$', t, re.M): say(own.group(1))
    if lost := re.search(r'^\[RED\] lost without failing: .*$', t, re.M): say(f'{lost.group(0)}; each is named in {log}, and the build goes on: a shader the game never reaches costs nothing')
    m = re.search(r'shaders (\d+): ok (\d+)', t)
    note = summary = ''
    if m:
        total, ok = int(m.group(1)), int(m.group(2))
        failed = f'; {total - ok:,} failed, reasons at the end of {log}' if ok < total else ''
        note = f'{ok:,} of {total:,} shaders ready{failed}'
        summary = f'{ok:,} of {total:,} shaders ready' + shader_cache_note(t) + failed
    if not seen:
        PROG.set(step='checking for regressions')
        shader_regressions(py, repo, sh / 'cache', chain, logs)   # before the key: a stopped build is checked again on the next run
    if key:
        for k in (kmac,) if mac else (kf, kmac) if keep_mac else (kf,): k.write_text(f'{key}\n{note}\n')
    if not seen:   # last: a build that stopped before here keeps the old libraries and cache entries
        PROG.set(step='pruning old libraries and cache entries')
        prune_stale_chains(sh, chain); prune_shader_cache(sh, chain); pack_libraries(sh, chain, None if mac else pull)
        if mac: rmtree(sh / 'partial')   # the whole library replaces a partial one; partial-keys.txt stays
    PROG.end(summary)
    return out


def shader_cache_note(log):
    """What dmsh_build.py's log says of its two caches, for the step's last line. "From the cache" counts the per-shader cache, whose keys cover the translator and translation code,
    so a translator or code change reads 0 there even when the Metal cache, keyed by the MSL, compiles almost nothing: without its count that line reads as if every library had been compiled again"""
    hit = re.search(r'shader cache: hit (\d+)', log)
    metal = [(int(a), int(b)) for line in re.findall(r'^Metal cache: (.*)$', log, re.M) for a, b in re.findall(r'(\d+) reused, (\d+) compiled', line)]
    mtl_reused, mtl_compiled = sum(a for a, _ in metal), sum(b for _, b in metal)
    parts = ([f'{int(hit.group(1)):,} from the cache'] if hit else []) + ([f'Metal libraries: {mtl_reused:,} reused, {mtl_compiled:,} compiled'] if mtl_reused or mtl_compiled else [])
    return f' ({"; ".join(parts)})' if parts else ''


def check_metal(py, repo, env):
    """An NVN game's shaders require at least the minimum Metal compiler (Xcode 27.0 / 32023.920) and are tested with the recommended one (dmsh_chain.lock, Xcode 27.2):
    checked before the shader steps, so a Mac below the minimum stops in seconds instead of after the shader split (unless ALLOW_OTHER_METAL). Compilers at or above the minimum that differ from the lock proceed with a note. Issue #242 reported corruption with an untested compiler; its role remains unconfirmed"""
    if ALLOW_OTHER_METAL: return   # the shader step says which compiler it used (own_compilers.py's note line)
    r = subprocess.run([py, str(repo / 'dm/gfx/tools/own_compilers.py'), '--check-metal'], capture_output=True, text=True, env=env, errors='replace')
    if r.returncode == 0:
        if note := r.stdout.strip(): say(note)
        return
    msg = (r.stdout.strip() or r.stderr.strip() or f'own_compilers.py --check-metal exit code {r.returncode}').removeprefix('[RED] ')
    raise BuildError(msg.replace('set DM_ALLOW_OTHER_METAL=1 (the NSP script\'s --allow-other-metal)', 'ALLOW_OTHER_METAL = True (--allow-other-metal)'))


def shader_regressions(py, repo, lib_dir, chain, logs):
    """dm/gfx/tools/shader_regressions.py on the Mac libraries (dmsh_build.py writes its build report there in an iOS build too): shaders that translated in this game's previous build
    and fail with this chain stop the build, unless ALLOW_SHADER_REGRESSIONS. The chain is one for every game, so a change can break a game its author never ran (GitHub issue #272)"""
    log = logs / 'shader_regressions.log'
    if not (shader_lib.view(lib_dir / f'b-{chain}') / '_b_build.json').is_file(): return   # a full dmsh_build.py run always writes it
    r = subprocess.run([py, str(repo / 'dm/gfx/tools/shader_regressions.py'), str(lib_dir), chain], capture_output=True, text=True, errors='replace')
    log.write_text(r.stdout + r.stderr)
    if r.returncode == 0: return
    if r.returncode != 1: raise BuildError(f'shader_regressions.py exit code {r.returncode} (full output: {log})')
    lines = r.stdout.splitlines()
    prev = re.search(r'against (b-\w+)', r.stdout)
    msg = f'{len(lines) - 1} shaders that translated in {prev.group(1) if prev else "the previous build"} fail in b-{chain}: a change to the translation chain broke them'
    PROG.say('\n'.join(lines[1:11]) + (f'\n... {len(lines) - 11} more in {log}' if len(lines) > 11 else ''))
    if ALLOW_SHADER_REGRESSIONS: say(f'[RED] {msg}; going on (ALLOW_SHADER_REGRESSIONS)'); return
    raise BuildError(f'{msg} (list: {log}). Please report it at https://github.com/seedds/nxnative/issues with that list; '
                     'ALLOW_SHADER_REGRESSIONS = True (--allow-shader-regressions) packs the app without those shaders')


GL_SHADER_EXTS = ('.vert', '.frag', '.glsl', '.vs', '.fs')


def _load_mvgl(repo):
    path = Path(repo) / 'dm/gfx/tools/mvgl.py'
    spec = importlib.util.spec_from_file_location('_dm_mvgl', path)
    if spec is None or spec.loader is None:
        raise ImportError(f'Cannot load {path}')
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def layer_shader_content(root, api, repo=None):
    """Content-sensitive digest of shader inputs inside a loose directory (relative path + bytes),
    scoped to the inputs vk_shaders.py or gl_shaders.py read so non-shader assets and audio archives are not hashed."""
    h = hashlib.sha256()
    if api == 'vk':
        import vk_shaders
        for rel, _ in files_under(root):
            vk_shaders.update_content_digest(h, rel, os.path.join(os.fspath(root), rel))
        return h.hexdigest()
    mvgl_mod = None
    for rel, _ in files_under(root):
        p = os.path.join(os.fspath(root), rel)
        low = rel.lower()
        if api == 'gl':
            if low.endswith(GL_SHADER_EXTS):
                try:
                    fh = hashlib.sha256()
                    with open(p, 'rb') as f:
                        while chunk := f.read(1 << 20): fh.update(chunk)
                except OSError:
                    h.update(f'err\0{rel}\0'.encode())
                else:
                    h.update(f'gl\0{rel}\0'.encode()); h.update(fh.digest())
            elif os.path.basename(low) == 'game.win':
                import gl_shaders
                for source, stage, index in gl_shaders.gamemaker_sources(p):
                    h.update(f'gl\0{rel}\0{stage}\0{index}\0'.encode())
                    h.update(hashlib.sha256(source).digest())
            elif low.endswith('.bar'):
                import gl_shaders
                for source, stage, nm in gl_shaders.crab_sources(p):
                    h.update(f'crab\0{rel}\0{stage}\0{nm}\0'.encode())
                    h.update(hashlib.sha256(source).digest())
            elif low.endswith('.mvgl') and repo is not None:
                if mvgl_mod is None: mvgl_mod = _load_mvgl(repo)
                try: a = mvgl_mod.Archive(p)
                except (OSError, ValueError): continue
                for nm in sorted(a.files):
                    if not nm.endswith('.shad'): continue
                    h.update(f'mvgl\0{rel}\0{nm}\0'.encode())
                    h.update(hashlib.sha256(a.read(nm)).digest())
    return h.hexdigest()


def layer_root_inputs(roots, dlc_roms, provisional, api=None, repo=None):
    """Fingerprint inputs for Vulkan/GL shader roots: packed base images include their size and modification time (as dlc_inputs does),
    loose roots and captures include a content-sensitive shader digest alongside tree/stat, explicit files stay content-keyed."""
    out = []
    for r in roots:
        if rfs.isdir(r):
            out.append(('stat' if provisional else 'tree', r))
            if os.path.isfile(r):
                out.append(('romfs-image', image_stat(r)))
            elif api in ('vk', 'gl'):
                out.append(('shader-content', api, layer_shader_content(r, api, repo)))
        else:
            out.append(('files', [r]))
    return out + dlc_inputs(dlc_roms)


def layer_shaders(py, repo, api, name, roots, sh, key, logs, env, mac, options=(), mac_out=None):
    """What build_vk_shaders and build_gl_shaders share: dm/gfx/tools/<api>_shaders.py on the roots → sh/<api>/ for the Mac and, unless mac (a Mac-only build), sh/ios/<api>/ for the iPhone.
    Returns the folder the host (DM_MSL_DIR) or build_ipa.sh (MSL_IOS) takes the libraries from. key: the inputs' fingerprint (None never reuses). Each target checks only its own
    stamp and complete outputs (<api>_shaders.metallib and <api>_shaders.tsv; sh/<api>.key for the Mac, sh/ios/<api>.key for iOS), and a dual-target run verifies both expected
    target outputs before publishing each stamp.
    Otherwise the old output is deleted first, so a failed run leaves nothing for build_ipa.sh or the host to pick up; the translator's temporary files go to WORK (the build folder's tmp/, or the system's temporary folder when that is on an exFAT or FAT drive: scratch_environ)"""
    mac_out = mac_out or sh
    ios = sh / 'ios'; out = mac_out if mac else ios
    kf, kmac, log = ios / f'{api}.key', mac_out / f'{api}.key', logs / f'{api}_shaders.log'
    def products(d):
        return (d / api / f'{api}_shaders.metallib', d / api / f'{api}_shaders.tsv')
    def complete(d):
        return all(p.is_file() for p in products(d))
    def require_complete(d, target):
        missing = [p.name for p in products(d) if not p.is_file()]
        if missing: raise BuildError(f'no {target} {name} shader output ({", ".join(missing)}) in {d / api}')
    stamp = kmac if mac else kf
    note = reused(stamp, key) if key and complete(out) else None
    if note is not None:
        PROG.end(f'{note}, reused (inputs unchanged)'); return out
    PROG.set(step='translating')
    rmtree(kmac); rmtree(mac_out / api)
    if not mac: rmtree(kf); rmtree(ios / api)
    run([py, repo / f'dm/gfx/tools/{api}_shaders.py', *roots, mac_out, *options] + ([] if mac else ['--ios', ios]), log, env=dict(env, TMPDIR=env['WORK']))
    if mac:
        require_complete(mac_out, 'Mac')
    else:
        require_complete(ios, 'iOS')
        require_complete(mac_out, 'Mac')
    log_text = log.read_text(errors='replace')
    def summary_note(sdk, target):
        m = re.search(rf'{sdk}: (\d+)[^\n]*', log_text)
        if not m: return ''
        f = re.search(r'; (\d+) failed\b', m.group(0))
        failed = f'; {int(f.group(1)):,} failed, reasons in {log}' if f and int(f.group(1)) else ''
        return f'{int(m.group(1)):,} shaders for {target}{failed}'
    mac_note = summary_note('macosx', 'the Mac')
    ios_note = summary_note('iphoneos', 'the Mac and iOS')
    note = mac_note if mac else ios_note
    if key:
        kmac.write_text(f'{key}\n{mac_note}\n')
        if not mac: kf.write_text(f'{key}\n{ios_note}\n')
    PROG.end(note)
    return out


EMPTY_SHA256 = hashlib.sha256().hexdigest()


def layer_mod_roots(mods, api, repo=None):
    """RomFS mod folders that contain Vulkan or GL shaders, plus their content digests.
    Shaderless mods leave the cache key and shader build untouched."""
    active, mod_inputs = [], []
    for folder in mods:
        digest = layer_shader_content(folder, api, repo)
        if digest != EMPTY_SHA256:
            active.append(folder)
            mod_inputs.append(('mod-shader-content', api, digest))
    return active, mod_inputs


def build_vk_shaders(py, repo, roots, sh, env, logs, g, reuse=True, mac=False, provisional=False, dlc_roms=(), mods=()):
    """A Vulkan game's SPIR-V shaders (roots: the RomFS, NSO, and a run-time capture folder; dlc_roms: optional DLC roots; mods: optional RomFS overlay folders) → one Metal library each for the Mac (sh/vk/) and the iPhone (sh/ios/vk/, what build_ipa.sh takes from MSL_IOS;
    not with mac), replacing the NVN split and chain build (layer_shaders). Reused when the roots, DLC roots, shader-bearing mods, vk_shaders.py's tool inputs and the compilers are as at the last successful run (reuse False: never)"""
    PROG.stage('Vulkan shaders', step='checking the inputs')
    mod_roots, mod_inputs = layer_mod_roots(mods, 'vk', repo) if mods else ([], [])
    key = fingerprint(*layer_root_inputs(roots, dlc_roms, provisional, api='vk', repo=repo), *mod_inputs,
                      ('files', layer_tool_files(repo, 'vk')), *toolchain(repo, env), ('cmd', ['spirv-opt', '--version']), env=env) if reuse else None
    return layer_shaders(py, repo, 'vk', 'Vulkan', [*roots, *dlc_roms, *mod_roots], sh, key, logs, env, mac)


def require_glslang(env):
    if not shutil.which('glslangValidator', path=env['PATH']): raise BuildError('glslangValidator not found (brew install glslang): it compiles an OpenGL game\'s GLSL shaders')


def build_gl_shaders(py, repo, roots, sh, env, logs, g, reuse=True, mac=False, provisional=False, fixed=False, mac_out=None, dlc_roms=(), mods=()):
    """An OpenGL game's GLSL sources (roots: the RomFS, main, a run-time capture folder; dlc_roms: optional DLC roots; mods: optional RomFS overlay folders) → one Metal library each for the Mac (sh/gl/) and the iPhone (sh/ios/gl/, what build_ipa.sh takes from MSL_IOS;
    not with mac), replacing the NVN split and chain build, as build_vk_shaders does for a Vulkan game; glslang (glslangValidator) compiles the GLSL to SPIR-V for spirv-cross"""
    PROG.stage('GL shaders', step='checking the inputs')
    if not fixed: require_glslang(env)
    compiler = ('option', 'fixed-function') if fixed else ('cmd', ['glslangValidator', '--version'])
    mod_roots, mod_inputs = layer_mod_roots(mods, 'gl', repo) if (mods and not fixed) else ([], [])
    key = fingerprint(*layer_root_inputs(roots, dlc_roms, provisional, api='gl', repo=repo), *mod_inputs,
                      ('files', layer_tool_files(repo, 'gl')), *toolchain(repo, env), compiler, env=env) if reuse else None
    return layer_shaders(py, repo, 'gl', 'GL', [*roots, *dlc_roms, *mod_roots], sh, key, logs, env, mac, ('--fixed-function',) if fixed else (), mac_out=mac_out)


class PsoLines:
    """Progress of pso_offline.py (both mac_pso and IpaWatch): render and compute batch counts
    ("<arch>: render|compute batch i/n: ready (...)", counting ready lines because compute batches finish in any order),
    "<arch>: merging n batches" (metal-pack), and "prewarm: ..." batch counts and steps. Returns True when the line was handled"""
    BATCH = re.compile(r'^pso_offline: (\w+): (?:(render|compute) )?batch \d+/(\d+): (ready)?')
    MERGE = re.compile(r'^pso_offline: (\w+): merging (\d+) batches')
    PREWARM_BATCH = re.compile(r'^pso_offline: prewarm: (\w+): batch \d+/(\d+): (ready)?')

    def __init__(self): self.ready = collections.Counter()

    def _batch(self, step, total, ready):
        if not ready and step in self.ready: return
        self.ready[step] += bool(ready)
        PROG.set(step=step, done=self.ready[step], total=total, unit='batches')

    def __call__(self, line):
        if m := self.BATCH.match(line):
            arch, kind, total, ready = m.group(1), m.group(2), int(m.group(3)), m.group(4)
            step = f'{arch.removeprefix("applegpu_")}: {kind}' if kind else f'{arch}: compiling'
            self._batch(step, total, ready)
            return True
        if m := self.MERGE.match(line):
            PROG.set(step=f'{m.group(1)}: merging {int(m.group(2)):,} batches (metal-pack)')
            return True
        if m := self.PREWARM_BATCH.match(line):
            self._batch(f'prewarm ({m.group(1)})', int(m.group(2)), m.group(3))
            return True
        if line.startswith('pso_offline: prewarm:'):
            PROG.set(step=line.removeprefix('pso_offline: ').strip())
            return True
        return False


class IpaWatch:
    """Progress of build_ipa.sh, from its step lines ("[time] generate Gen/ …", "xcodebuild …", "pack IPA …", then pack_ipa.py's "pack: N entries, X bytes") and the files it writes:
    the CompileC lines in xcodebuild's build.log (one per source file: Gen/src, Gen/main/main.c, Gen/embed.S and the app's Sources), then the bytes of the archive pack_ipa.py is
    writing (<IPA>.partial, renamed at the end). Its two halves are the stages "app build" and "IPA pack" """
    XCODE = {'CompileC': 'compiling', 'Ld': 'linking', 'CpResource': 'copying resources', 'CompileAssetCatalogVariant': 'asset catalog', 'ProcessInfoPlistFile': 'Info.plist'}

    def __init__(self, repo, w, out_ipa):
        self.ios, self.o, self.part = repo / 'dm/ios', w / 'build/ios/pkg', out_ipa.with_name(out_ipa.name + '.partial')
        self.last = out_ipa.stat().st_size if out_ipa.is_file() else None   # the last IPA's size: the expected size of the new archive
        self.kept = 0
        self.pso = PsoLines()
        self.state, self.t, self.off, self.compiled, self.what, self.total, self.most, self.lock = None, 0, 0, 0, '', None, 0, threading.Lock()

    def line(self, line):   # a line of build_ipa.sh's output
        s = re.sub(r'^\[[\d:]+\] ', '', line)
        with self.lock:   # a poll sees a step change whole
            if s.startswith('generate Gen/'): self.state = 'gen'; PROG.set(step='generating sources')
            elif s.startswith('[RED] pipeline archive:'): say(s)   # the build goes on without one, and only this says so
            elif s.startswith('pipeline archive for'): PROG.set(step='pipeline archive (metal-tt)')
            elif self.pso(s): pass
            elif s.startswith('xcodebuild'):
                units = len(os.listdir(self.ios / 'Gen/src')) + 2 + sum(1 for p in (self.ios / 'Sources').iterdir() if p.suffix in ('.c', '.m'))   # + Gen/main/main.c and Gen/embed.S
                self.state, self.t = 'xcode', time.time(); PROG.set(step='xcodebuild', done=0, total=units, unit='files', est=True)   # an incremental build compiles fewer
            elif s.startswith('pack IPA'):
                try: self._poll()   # the rest of build.log (xcodebuild writes it in big blocks)
                except OSError: pass
                PROG.end(f'{self.compiled:,} file{"" if self.compiled == 1 else "s"} compiled')
                self.state, self.total, self.most = 'list', None, 0; PROG.stage('IPA pack', poll=self.poll, step='listing the files')
            elif self.state == 'list' and (m := re.match(r'pack: (\d+) entries, (\d+) bytes', s)):   # the files' bytes: the archive's size when nothing deflates, else the last IPA's size is closer
                self.state, self.total = 'keep', self.last or int(m.group(2)); PROG.set(step='packing', unit='B', note=f'{int(m.group(1)):,} entries')
            elif self.state == 'keep' and (m := re.match(r'pack: keeping (\d+) bytes', s)):
                self.kept = int(m.group(1)); self.state = 'pack'; self.most = 0; self.total = max(0, self.total - self.kept)

    def poll(self):   # from the poll thread
        with self.lock: return self._poll()

    def _poll(self):
        state = self.state
        if state == 'xcode':
            log = self.o / 'build.log'
            if log.stat().st_mtime < self.t - 1: return None   # still the last build's log
            if log.stat().st_size < self.off: self.off = self.compiled = 0
            with open(log, 'rb') as f: f.seek(self.off); chunk = f.read()
            chunk = chunk[:chunk.rfind(b'\n') + 1]; self.off += len(chunk)
            for ln in chunk.split(b'\n'):
                w = ln.split(b' ', 1)[0].decode(errors='replace')
                if w == 'CompileC': self.compiled += 1
                self.what = self.XCODE.get(w, self.what)
            r = {'done': self.compiled, 'note': self.what}
        elif state == 'pack':
            try: self.most = max(self.most, self.part.stat().st_size - self.kept)   # never backwards: the archive is renamed at the end
            except OSError: pass
            r = {'done': self.most, 'total': self.total, 'est': True}
        else: return None
        return r


def env_file_pairs(path):   # an environment file's switches (one KEY=VALUE per line, # starts a comment), read as the iOS app reads them (dm/ios/Sources/main.m)
    out = {}
    try: text = Path(os.path.expanduser(path)).read_text(errors='replace')
    except OSError as e: raise BuildError(f'cannot read the environment file (--env-file / DM_ENV_FILE): {e}') from e
    for ln in text.splitlines():
        k, eq, v = ln.strip().partition('=')
        if k.strip() and eq and not k.startswith('#'): out[k.strip()] = v
    return out


def build_env_file(work, env_file, motion):
    """The environment file the build bakes in (the iOS app's bundled dm/env.txt, the Mac app's, the Mac run command's switches): the --env-file / DM_ENV_FILE one as it is, or, for a build
    without motion (MOTION / --no-motion), its switches plus DM_MOTION=0 in <id>_build/build_env.txt"""
    if motion: return env_file
    pairs = env_file_pairs(env_file) if env_file else {}
    pairs['DM_MOTION'] = '0'
    f = work / 'build_env.txt'
    f.write_text(''.join(f'{k}={v}\n' for k, v in pairs.items()))
    return str(f)


def prepare_acnh_ios_variant(work, package, game, patched, speedfix, env):
    from prepare_acnh_60 import PACING, prepare_payload

    out = work / f'acnh-speedfix-{package}'
    PROG.add(1); PROG.stage('prepare Animal Crossing 60 fps')
    with tempfile.TemporaryDirectory(dir=work, prefix='.acnh-speedfix-') as tmp:
        staged = Path(tmp) / 'variant'
        try:
            prepare_payload(game, patched, speedfix, staged, env)
        except (OSError, ValueError, subprocess.CalledProcessError) as error:
            raise BuildError(f'Animal Crossing 60 fps: {error}') from error
        (staged / 'env.txt').write_text(''.join(f'{key}={value}\n' for key, value in PACING.items()))
        swap_in(staged, out)
    PROG.end(str(out))
    return out


def mac_host(py, repo, work, env, logs, g):
    """The stage "Mac host" of a Mac-only build or a Mac app (PLATFORM 'mac', 'mac-app'): the Mac host for the profile (build_mac_host, into <id>_build/tools/dmhost, where the run-time captures
    build it too; DM_GAMES_DIR / DM_GAMES_FIRST in env pick a provisional or derived profile) and the button-icon font the host gives a game for the Nintendo extension shared font
    and the shared-font stand-ins (make_shared_fonts.py: one per type, into <id>_build/font, made again when the tools or the source font changed). Returns (host, font folder)"""
    PROG.stage('Mac host', step='building')
    host = build_mac_host(repo, work / 'tools/dmhost', env, logs, g)
    PROG.set(step='shared fonts')
    font, kf = work / 'font', work / 'font.key'
    src = Path(os.environ.get('STD_FONT') or '/System/Library/Fonts/Supplemental/Arial Unicode.ttf')
    st = src.stat() if src.is_file() else None
    key = fingerprint(('files', [repo / 'dm/tools/make_shared_fonts.py', repo / 'dm/tools/make_ext_font.py']), ('font', str(src), st and st.st_size, st and int(st.st_mtime)))
    if not ((font / 'korean.ttf').is_file() and reused(kf, key) is not None):
        rmtree(kf); rmtree(font); font.mkdir(parents=True, exist_ok=True)
        run([py, repo / 'dm/tools/make_shared_fonts.py', font, src], logs / 'make_shared_fonts.log', env=env)
        kf.write_text(f'{key}\n')
    PROG.end(str(host))
    return host, font


def mac_run(work, game, patched, host, font, msl, aoc, gfx, lang, env, logs, g, env_file='', partial=False, parts=None, jit=False, nvn_runtime=None, romfs=None, program_index=None, romfs_overlay=''):
    """The command that runs the game in a window with sound after a Mac-only build (PLATFORM 'mac'; docs/development.md, Build by hand (Mac), step 5): its save and temporary storage in
    <id>_build/run (kept from run to run), the extracted RomFS, the Mac shader libraries (msl), the DLC, the profile's shader map (a host outside dm/host does not find it beside itself;
    c1_full.tsv and cb_extent.tsv are read beside it), the game language, and the switches of an environment file (DM_ENV_FILE / --env-file). partial (--seen-shaders): the pipeline bases go into an
    archive of their own, as the prebuild's stamp does not name the library (the whole library would find its bases done), and the command keeps its log, which the next partial build reads.
    parts: a dict that gets the command's parts (a multi-program application's programs.tsv, mac_programs). jit: what the game's nn::jit plugin makes in play goes to jit_capture/play, for the iPhone's image (capture_jit)"""
    rd = work / 'run'
    for d in ('save', 'temp'): (rd / d).mkdir(parents=True, exist_ok=True)
    renv = {'DM_ROOT': work, 'DM_ROMFS': romfs or rfs.source(game), 'DM_SAVE': rd / 'save', 'DM_TEMP': rd / 'temp', 'DM_MSL_DIR': msl, 'DM_FONT_DIR': font, 'DM_OBSOLETE': work / OBSOLETE}   # the pipeline archive's unused files go there
    if aoc: renv['DM_AOC_DIR'] = aoc
    if gfx == 'nvn': renv['DM_NVN_SHMAP'] = g.table('shader_map.tsv')
    if nvn_runtime:
        renv['DM_NVN_RUNTIME_PYTHON'], renv['DM_NVN_RUNTIME_COMPILER'] = nvn_runtime
    if partial:
        renv['DM_PSO_ARCHIVE'] = rd / 'pso_archive_partial'
        (rd / 'pso_archive_partial/prebuilt.tsv').unlink(missing_ok=True)   # the keys may have grown: the prebuild walks the pairs again, and skips what the archive holds
    if jit:
        play = prepare_jit_capture(game / 'jit_capture', patched, g) / 'play'
        play.mkdir(parents=True, exist_ok=True); renv['DM_JIT_CAPTURE'] = play
    prog_idx = PROGRAM_INDEX if program_index is None else program_index
    if prog_idx and (program_index is not None or g.get('program_of', '')): renv['DM_PROGRAM'] = prog_idx   # the host over the application's programs runs this one (main.c dm_game_cur)
    renv.update(DM_LANG=lang, DM_WINDOW=1, DM_AUDIO=1)
    if env_file: renv.update(env_file_pairs(env_file))
    if romfs_overlay:
        existing_ov = str(renv.get('DM_ROMFS_OVERLAY', '')).strip(':')
        renv['DM_ROMFS_OVERLAY'] = f'{existing_ov}:{romfs_overlay}' if existing_ov else romfs_overlay
    if gfx == 'nvn' and g.table('shader_pairs.tsv').is_file():
        if not g.table('pso_pairs.tsv').is_file() and (work / 'shader/pso_pairs.tsv').is_file(): renv['DM_PSO_PAIRS'] = work / 'shader/pso_pairs.tsv'   # split_shaders' copy
        # The pipeline prebuild (docs/development.md, Hybrid pipelines): the pulling base of every shader pair into run/pso_archive, so the first run's draws have stand-ins instead
        # of waiting for the Metal compiler. The host's tool mode skips it when pso_archive/prebuilt.tsv matches (chain version, depth mode, pair list): Breath of the Wild's
        # 12,755 pairs took about 3 minutes on an M2 Max the first time. Then the prewarm lists' pipelines (the profile's and run/save's pso_user.tsv), so the first run's prepare
        # step finds them in the archive (seconds once they are there). It takes the depth mode from the profile's depth_mode key (default gl, NVN's); with a wrong one the game builds its bases again in the app
        PROG.add(1); PROG.stage('Pipeline prebuild', step='building')
        penv = run_saves.cloud_off(dict(env, **{k: str(v) for k, v in renv.items()}, DM_PSO_PREBUILD='tool'))   # the environment file's DM_SAVE_SYNC is for the player's runs
        if g.get('depth_mode', 'gl') == 'zero': penv['DM_PSO_PREBUILD_DEPTH'] = 'zero'   # a game that sets the near = 0 depth mode (the profile says so: the host learns it only at run time, which for a provisional or derived profile includes its check boots)
        run([host], logs / 'pso_prebuild.log', env=penv, cwd=rd)
        PROG.end()
    if partial: renv['DM_NVN_MISSING_KEYS'] = rd / 'shader_missing.txt'   # for the play runs only, so set after the prebuild above: what that tool loads is not what the game asked for
    q = lambda v: shlex.quote(str(v))
    if parts is not None: parts.update(env=renv, host=host, arg=patched, cwd=rd)
    return f'cd {q(rd)} && ' + ' '.join(f'{k}={q(v)}' for k, v in renv.items()) + f' {q(host)} {q(patched)}' + (f' 2>&1 | tee {q(rd / "host.log")}' if partial else '')


def games_dir_first(env, pdir):
    """Prepend pdir to DM_GAMES_DIR in both os.environ and env so game.py, patch_nso.py, the shader tools, make and build_ipa.sh find the profile."""
    os.environ['DM_GAMES_DIR'] = env['DM_GAMES_DIR'] = gamemod.join_games_dir([pdir, *gamemod.extra_dirs(), *gamemod.extra_dirs(env)])


def merge_games_dir(env, dirs):
    """Ensure every profile root in dirs is on both os.environ and env DM_GAMES_DIR (and keep DM_GAMES_FIRST in sync)."""
    joined = gamemod.join_games_dir([*gamemod.extra_dirs(env), *(p for p in dirs if p), *gamemod.extra_dirs()])
    if joined: os.environ['DM_GAMES_DIR'] = env['DM_GAMES_DIR'] = joined
    if os.environ.get('DM_GAMES_FIRST'): env['DM_GAMES_FIRST'] = os.environ['DM_GAMES_FIRST']


def finalize_provisional_programs(g, runs, provisional):
    """Record discovered AArch64 sibling programs in program 0's provisional game.tsv before building the combined multi-program host."""
    if not (provisional and runs) or g.get('programs', ''): return g
    val = ' '.join(f'{n}={runs[n].get("profile") or format(runs[n]["tid"], "016X")}' for n in sorted(runs))
    g = set_keys(g, {'programs': (val, 'discovered AArch64 programs of this multi-program application')}, 'Programs')
    say(f'provisional profile programs: {val}')
    return g


def _sibling_present(idx, pid, fam, nsp_dir):
    """Whether an optional Switch 2 sibling (idx, pid) listed in a Switch 1 profile's programs key is present in this build's input."""
    if fam is None: return True   # caller did not pass fam (unit tests)
    if (n := fam.get('nup')) is not None:
        return idx in n.siblings and n.siblings[idx][0] == pid
    if fam.get('dump') and nsp_dir is not None:
        src = pack_dump.programs(nsp_dir).get(idx)
        return src is not None and pack_dump.program_id(src / 'exefs/main.npdm') == pid
    return False


def other_programs(args, g, first=None, *, provisional=False, discovered=None, app=None, base_version=0, parent_romfs=None, fam=None, nsp_dir=None, nsz=None):
    """A game of several programs (the profile's key programs, Super Mario 3D All-Stars, or sibling programs discovered for a provisional profile) is one package: its first program's
    build packs each of the others, each from its own profile into its own build folder (main with in_programs: it stops where the package would be made, and returns what the package takes).
    A Switch 2 sibling (0400...) listed in a Switch 1 profile's programs key (a Switch 2 Edition whose game starts in program 0) is packed only when the input actually carries it, so standalone
    Switch 1 inputs keep building as a single-program app. {program index: that}, empty for a game of one program"""
    global PROGRAM_INDEX
    if getattr(args, 'in_programs', None) is not None: return {}
    if g.get('programs', ''):
        base_tid = app if app is not None else g.title_id
        targets, auto = [], False
        for n, ref in g.pairs('programs'):
            idx = int(n)
            pid = int(ref, 16) if re.fullmatch(r'[0-9A-Fa-f]{16}', ref) else None
            if base_tid >> 56 == 0x01 and pid is not None and pid >> 56 == 0x04 and not _sibling_present(idx, pid, fam, nsp_dir):
                continue
            targets.append((idx, None))
        if not targets: return {}
    elif provisional and discovered:
        targets, auto = [(int(n), info) for n, info in sorted(discovered.items())], True
    else:
        return {}
    runs, saved = {}, PROGRAM_INDEX
    try:
        for n, info in targets:
            say(f'==== program {n}')
            sub = types.SimpleNamespace(**vars(args))
            sub.program = n
            sub.expect_title_id = None
            sub.in_programs = dict(first or {}, program_of=app if app is not None else g.title_id, **({'nsz': nsz} if nsz is not None else {}))
            sub.parent_romfs = parent_romfs
            sub.glslc_play = None   # captures were supplied for the selected program
            sub.romfs_overlay = None   # packed once by program 0's app build (or passed once in program 0's Mac run command)
            if provisional: sub.profile_out = str(g.dir.parent)   # share program 0's profile root so one DM_GAMES_DIR reaches all provisional profiles
            if auto and info and info.get('in_base') and not info.get('in_update'):
                sub.package = f'v{base_version}'   # sibling exists only in the base NSP (not patched by the update)
            try: runs[n] = main(sub)
            except Arm32Error as e:
                if not auto: raise
                say(f'program {n}: skipping 32-bit ARM sibling ({e})')
    finally:
        PROGRAM_INDEX = saved
    return runs


def write_mac_programs(first, runs):
    """Write programs.tsv beside program 0's run folder for DM_PROGRAMS (hle_oe.c) from finalized program 0 and child mac_run parts. Returns the file, or None for a game of one program"""
    if not runs: return None
    all_runs = {0: first, **runs}
    tsv = Path(first['cwd']).parent / 'programs.tsv'
    rows = ['# The programs of this multi-program application on the Mac (build_ipa_from_nsp.py): index, the host (exe), rewritten modules (arg), run folder (cwd) and environment; DM_PROGRAMS names this file (hle_oe.c)']
    for n, r in all_runs.items():
        kv = {k: v for k, v in r['env'].items() if k not in ('DM_WINDOW', 'DM_AUDIO')}   # the run command's own switches, which every program inherits
        kv['DM_SAVE'] = first['env']['DM_SAVE']
        if n: kv['DM_PROGRAM'] = n
        rows.append('\t'.join([str(n), f'exe={first["host"]}', f'arg={r["arg"]}', f'cwd={r["cwd"]}'] + [f'{k}={v}' for k, v in kv.items()]))
    tsv.write_text('\n'.join(rows) + '\n')
    return tsv


def mac_programs(args, g, first):
    """A Mac build of a game of several programs writes programs.tsv, which DM_PROGRAMS names: one host over all of them (game.py header_multi), and oe::ExecuteProgram ends the running program and
    starts the host again on the named one (hle_oe.c). As on Horizon the programs share one save. Returns the file, or None for a game of one program"""
    runs = other_programs(args, g, first)
    return write_mac_programs(first, runs)


MTL_ARCH_M = '''#import <Metal/Metal.h>
int main(void) { @autoreleasepool { id<MTLDevice> d = MTLCreateSystemDefaultDevice(); if (!d) return 1; printf("%s\\n", d.architecture.name.UTF8String); return 0; } }
'''


def mac_gpu_arch(work, env, logs):
    """This Mac's GPU architecture as Metal names it (MTLDevice.architecture, e.g. applegpu_g14s for an M2 Max): the archive file the host opens in an app's pso/ (pso_bundle_open)"""
    src, exe = work / 'tools/mtl_arch.m', work / 'tools/mtl_arch'
    if not (exe.is_file() and src.is_file() and src.read_text() == MTL_ARCH_M):
        src.parent.mkdir(parents=True, exist_ok=True); src.write_text(MTL_ARCH_M)
        run(['xcrun', 'clang', '-fobjc-arc', '-framework', 'Metal', '-framework', 'Foundation', src, '-o', exe], logs / 'mtl_arch.log', env=env)
    r = subprocess.run([str(exe)], capture_output=True, text=True)
    arch = r.stdout.strip()
    if r.returncode or not re.fullmatch(r'applegpu_\w+', arch): raise BuildError(f'cannot tell this Mac\'s GPU architecture ({(r.stderr or r.stdout).strip() or r.returncode}); --gpu names it, none builds the app without a pipeline archive')
    return arch


def has_mtl4a(pso):
    """Whether a pipeline archive folder holds any .mtl4a file (pair/compute archive or prewarm archive), ignoring AppleDouble files."""
    return pso.is_dir() and any(f.is_file() and not f.name.startswith('._') for f in pso.glob('*.mtl4a'))


def mac_pso(py, repo, work, lib, g, gpus, env, logs, host=None):
    """PLATFORM 'mac-app', an NVN game with shader pairs: its pipeline archive and optional prewarm pipelines made offline for this Mac's GPU (dm/gfx/tools/pso_offline.py --platform macos,
    with --prewarm-host when --prebake is on), which the app carries as Resources/pso and the launcher hands to the host as DM_PSO_BUNDLE, as the iOS app does (docs/development.md,
    The pipeline archive made offline). gpus: --gpu / PSO_GPUS (empty: this Mac's GPU; none: no archive, the app builds what it needs on its first start). Made again only when its inputs
    change (pso_offline.py's cache). Returns the folder when it holds at least one .mtl4a archive with prebuilt.tsv, or None"""
    if gpus == 'none': say('pipeline archive: none (--gpu none): the app builds the pipeline bases on its first start'); return None
    if gpus and not gamemod.valid_gpu_list(gpus): raise BuildError(f'--gpu / PSO_GPUS takes GPU architectures such as g14s, or none: {gpus}')
    try: here = mac_gpu_arch(work, env, logs)
    except BuildError:
        if not gpus: raise
        here = None
    if gpus and here and here not in {x if x.startswith('applegpu_') else 'applegpu_' + x for x in gpus.split(',')}:   # PSO_GPUS is shared with the IPA (g18p is an iPhone's)
        say(f'pipeline archive: --gpu / PSO_GPUS ({gpus}) does not name this Mac\'s GPU ({here}): on this Mac the app builds its pipeline bases on its first start (empty = this Mac\'s GPU)')
    arch = gpus or here
    PROG.add(1); PROG.stage('Pipeline archive', step=f'{arch} (metal-tt, minutes when its inputs changed)')
    out = work / 'pso/mac'
    cmd = [py, repo / 'dm/gfx/tools/pso_offline.py', '--game', g.id, '--msl', lib, '--out', out, '--work', work / 'pso/mac-work', '--gpu', arch, '--platform', 'macos']
    if not g.table('pso_pairs.tsv').is_file() and (work / 'shader/pso_pairs.tsv').is_file():   # the split's copy, as the app gets it (--pso-pairs)
        cmd += ['--pairs', g.table('shader_pairs.tsv'), '--pairs', work / 'shader/pso_pairs.tsv']
    if host: cmd += ['--prewarm-host', host]
    pso_lines = PsoLines()
    def pso_line(ln):
        if ln.startswith('[RED]'): say(ln)
        else: pso_lines(ln)
    if run(cmd, logs / 'pso_offline_mac.log', env=env, fatal=False, on_line=pso_line):   # an optimization: the app builds the bases on its first start without it
        shutil.rmtree(out, ignore_errors=True)
        PROG.end('failed, the app is packed without one', warn=True)
        say(f'[RED] pipeline archive: pso_offline.py failed (see {logs / "pso_offline_mac.log"}); the app is packed without one and builds its pipeline bases on its first start (--gpu none skips this step)')
        return None
    if not has_mtl4a(out) or not (out / 'prebuilt.tsv').is_file():
        PROG.end('no archive to bundle')
        say('pipeline archive: none (no shader pair, compute shader, or prewarm pipeline to bundle): the app builds what it needs on its first start')
        return None
    PROG.end(f'{arch}, {amount(sum(f.stat().st_size for f in out.iterdir() if f.is_file() and not f.name.startswith("._")), "B")}')
    return out


def mac_app_name(name):   # the app's file name: the game name with the characters Finder shows otherwise (':' and '/') as ' - '
    return re.sub(r'\s*[:/]\s*', ' - ', name).strip(' .-') or 'nxnative'


def extracted_app_name(requested, configured, game, base, profile_name='', edition=None):
    """The display name, with a profile fallback for inputs whose extraction has no control metadata. edition: edition_control's folder, whose name comes before the packed program's"""
    return (requested or configured or (nacp.name(edition / 'control.nacp') if edition else '') or nacp.name(game / 'control.nacp') or nacp.name(base / 'control.nacp')
            or profile_name)


def edition_control(work, app, fam, dump_dir=None, g=None):
    """A Switch 1 program packed with its Switch 2 program into one app (the profile's programs: a Nintendo Switch 2 Edition whose game starts in the Switch 1 program, Super Mario Party
    Jamboree) is shown with the Switch 2 program's name and icon, as the Switch 2 home menu shows it. That program's control data → work/edition_control (control.nacp, icon.jpg; from a
    NUP, an update's missing metadata falls back to its own base package, and an icon it lacks comes from the application's records without taking program 0's Switch 1 NACP). The bundle ID
    stays the packed program's. Returns the folder, or None for any other game"""
    s2 = sorted(pid for pid in profile_programs(g if g is not None else app) if pid >> 56 == 0x04)
    if app >> 56 != 0x01 or not s2: return None
    out = work / 'edition_control'
    shutil.rmtree(out, ignore_errors=True)
    if (n := fam.get('nup')) is not None:
        idx = next((i for i, (pid, _, _) in sorted(n.siblings.items()) if pid == s2[0]), None)
        if idx is None: return None
        k, sbase = pack_nup.sibling_package(n, idx)
        if k is None: return None
        app_pkg = pack_nup.app_package(n)
        fallback = sbase if sbase is not None else (app_pkg if app_pkg.nup.tree_bytes(app_pkg.root) == 0 else None)
        out.mkdir(parents=True)
        pack_nup.control(k, out, fallback, app_pkg, say=lambda s: None)
    elif dump_dir is not None:
        src = next((p for p in pack_dump.programs(dump_dir).values() if pack_dump.program_id(p / 'exefs/main.npdm') == s2[0]), None)
        if src is None: return None
        out.mkdir(parents=True)
        pack_dump.copy_control(src, out)
    else: return None
    return out if (out / 'control.nacp').is_file() else None


def mac_shader_library(repo, msl, gfx):
    if gfx == 'none': return ''
    if gfx == 'nvn': return msl / f'b-{chain_of(repo)}'
    return msl / {'vulkan': 'vk', 'gl': 'gl'}[gfx]


def mac_app(py, repo, out, app, work, game, patched, host, font, msl, aoc, gfx, lang, g, name, version, bundle_id, icon, sign, env, logs, env_file='', gpus='', programs=None, control=None, prebake=False, runtime_python=None, romfs=None, romfs_overlay=''):
    """The last stage of PLATFORM 'mac-app': pack the Mac app (dm/mac/pack_app.py) from what a Mac-only build made: the Mac host and font (mac_host), the packed version's RomFS and rewritten
    modules, the Mac shader libraries (msl: <shader>/cache, whose b-<chain> goes in, or a Vulkan or GL game's <shader>, whose vk / gl goes in), the DLC, the profile's tables (with the shader pairs
    the pipeline prebuild reads), the pipeline archive made offline for this Mac (mac_pso; gpus: --gpu / PSO_GPUS; prebake: --prewarm-host), the launcher settings and an environment file.
    The save and the log go to the player's Library, keyed by the folder's title ID (app); a new app replaces the old one only when it is complete. programs: a game of several programs, the others' files
    (other_programs), which go in beside the first's as one app. control: the control.nacp that lists the game's languages (languages_control), by default the packed version's"""
    lib = mac_shader_library(repo, msl, gfx)
    pso = mac_pso(py, repo, work, lib, g, gpus, env, logs, host=host if prebake else None) if gfx == 'nvn' and g.table('shader_pairs.tsv').is_file() else None   # a stage of its own, before the app's
    PROG.stage('Mac app', step='starting')
    # The launcher settings the IPA carries (dm/games/settings.py), without the iPhone's own switches: the app's settings window and Mac front ends show them (docs/frontends.md)
    settings = work / 'app/launcher.json'; settings.parent.mkdir(parents=True, exist_ok=True)
    settings_gfx = 'nvn' if gfx == 'none' and any(r['gfx'] == 'nvn' for r in (programs or {}).values()) else gfx
    run([py, repo / 'dm/games/settings.py', g.id, patched, control or game / 'control.nacp', settings,
         *(r['patched'] for r in (programs or {}).values())], logs / 'mac_settings.log', env=dict(env, GFXAPI=settings_gfx, SETTINGS_PLATFORM='mac', DM_LANG=lang))
    cmd = [py, repo / 'dm/mac/pack_app.py', out, '--host', host, '--patched', patched, '--romfs', romfs or rfs.source(game), '--msl', lib, '--tables', g.table('shader_map.tsv').parent,
           '--font', font, '--title-id', f'{app:016X}', '--name', name, '--bundle-id', bundle_id, '--lang', lang, '--sign', sign or '-',
           '--key', work / 'app' / f'{Path(out).name}.key']   # the reuse record in the build folder, not beside the app: the apps' folder holds only apps
    split_pairs = work / 'shader/pso_pairs.tsv'   # the split's copy of pso_pairs.tsv, for a profile without the table (as mac_run's DM_PSO_PAIRS)
    for opt, v in (('--version', version), ('--category', g.get('app_category')), ('--marker', g.get('romfs_marker')), ('--aoc', aoc), ('--icon', icon),
                   ('--pso', pso), ('--pso-pairs', split_pairs if gfx == 'nvn' and not g.table('pso_pairs.tsv').is_file() and split_pairs.is_file() else None),
                   ('--env-file', Path(os.path.expanduser(env_file)).resolve() if env_file else None), ('--settings', settings), ('--runtime-python', runtime_python),
                   ('--control-nacp', next((p for p in (control, game / 'control.nacp') if p and Path(p).is_file()), None))):
        if v: cmd += [opt, v]
    for ov in exefs_patch.split_dirs(romfs_overlay): cmd += ['--romfs-overlay', ov]
    for n, r in (programs or {}).items(): cmd += ['--program', f'{n}\t{r["patched"]}\t{r["romfs"]}\t{r["msl"]}\t{r["tables"]}\t{r["html"]}']
    if (game / 'html').is_dir(): cmd += ['--html', game / 'html']
    unchanged = False
    def line(ln):
        nonlocal unchanged
        if ln.startswith('step: '): PROG.set(step=ln[6:].strip())
        if ln.startswith('app: ') and ln.endswith(', reused (inputs unchanged)'): unchanged = True
    run(cmd, logs / 'mac_app.log', env=env, on_line=line)
    if not (out / 'Contents/MacOS/dmhost').is_file(): raise BuildError(f'no app at {out}')
    PROG.end(f'{out.name}, ' + ('reused (inputs unchanged)' if unchanged else amount(tree_size(out)[1], 'B')))


def last_build_path(app):
    """Per-title machine-local record of the last Mac app build's source input and options, shared between Terminal runs and the GUI."""
    return Path(os.path.expanduser('~/Library/Application Support/nxnative')) / f'{app:016X}' / 'last_build.json'


def save_last_build(app, input_path, *, keys=None, work_dir_path=None, build_root_path=None, build_folder=None, aoc_dir=None,
                    icon_path=None, fallback_icon_path=None, app_name='', bundle_id='', package_version='', title_id='', language='',
                    exefs_patches='', romfs_overlay='', seen_shaders=False, prebake=True, motion=True, keep_extracted=False, allow_damaged=False,
                    allow_other_metal=False, allow_shader_regressions=False, program=None):
    """Write the last Mac app build's config atomically to Application Support (never inside the .app bundle). Best-effort: never fails a build."""
    payload = {
        'inputPath': str(input_path),
        'keysPath': str(keys) if keys else '',
        'platform': 'mac-app',
        'outputPath': '',
        'workDir': str(work_dir_path) if work_dir_path else '',
        'buildRoot': str(build_root_path) if build_root_path else '',
        'aocDir': str(aoc_dir) if aoc_dir else '',
        'iconPath': str(icon_path) if icon_path else '',
        'fallbackIconPath': str(fallback_icon_path) if fallback_icon_path else '',
        'appName': app_name or '',
        'bundleID': bundle_id or '',
        'packageVersion': package_version or '',
        'titleID': title_id or '',
        'language': language or '',
        'exefsPatchesDir': exefs_patches or '',
        'romfsOverlayDir': romfs_overlay or '',
        'seenShadersOnly': bool(seen_shaders),
        'prebakePipelines': bool(prebake),
        'enableMotion': bool(motion),
        'keepExtracted': bool(keep_extracted),
        'allowDamaged': bool(allow_damaged),
        'allowOtherMetal': bool(allow_other_metal),
        'allowShaderRegressions': bool(allow_shader_regressions),
    }
    if program is not None and not isinstance(program, bool):
        payload['program'] = int(program)
    if build_folder:
        payload['buildFolder'] = str(build_folder)
    path = last_build_path(app)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix('.json.tmp')
        tmp.write_text(json.dumps(payload, indent=2, sort_keys=True) + '\n', encoding='utf-8')
        os.replace(tmp, path)
    except OSError:
        pass


def find_repo(here):   # this file lives in the repository's scripts/; walk up to the level that has dm/tools/nx_extract/Program.cs
    for d in here.parents:
        if (d / 'dm/tools/nx_extract/Program.cs').exists(): return d
    raise BuildError(f'cannot find the repository root above {here} (no dm/tools/nx_extract)')


def parse_args(argv):
    """Command-line options: when given they override "Settings"; F5 in Spyder passes none, so "Settings" is used as is. -h shows the help"""
    import argparse
    ap = argparse.ArgumentParser(prog='build_ipa_from_nsp.py',
        description='Build an unsigned IPA or prepare an Xcode project from a game\'s NSPs; a game with no profile is surveyed and gets a provisional profile.',
        epilog='example: python3 scripts/build_ipa_from_nsp.py ~/nsp/"Super Mario Bros Wonder" -k ~/keys/prod.keys')
    ap.add_argument('nsp_dir', nargs='?', help='folder holding one game\'s NSPs, its files as a dump (scripts/pack_dump.py lists the layout), an existing build folder with extract/v*/, or its NUP containers (.nup files; one file may be given itself) (default: the NSP_DIR setting, else asked)')
    ap.add_argument('-k', '--keys', help='path of prod.keys, not needed for a dump folder, NUP or existing build folder (default: the PROD_KEYS setting, else asked)')
    ap.add_argument('--aoc-dir', metavar='DIR', help='directory of DLC RomFS images named <index>.img (1 to 2000), for a NUP or dump folder without embedded DLC')
    ap.add_argument('--title-id', help='the game to pack when the folder holds several (a cartridge dump with two games): its title ID, 16 hex digits (default: the TITLE_ID setting)')
    ap.add_argument('--expect-title-id', help='require the resolved program title ID to equal this 16-hex-digit ID before building (used by in-place app rebuilds)')
    ap.add_argument('-p', '--package', help='version packed into the IPA, e.g. v327680 / v0 (default: the newest in the folder)')
    ap.add_argument('-o', '--out', help='output IPA, or app with --platform mac-app (default: <the profile\'s ipa>, or <game name>.app, in the NSP folder); an existing folder that is not an .app, or a path ending in /, puts that default name in that folder')
    ap.add_argument('--app-name', help='app name on the home screen (default: the game name in the base NSP)')
    ap.add_argument('--bundle-id', help='the app\'s bundle ID (default: saved Xcode ID when preparing again, else org.nxnative.<base game title ID in lowercase>)')
    ap.add_argument('--romfs', choices=('bundle', 'separate'), help='bundle = the game files go into the IPA (default: the ROMFS setting, bundle); separate = they stay out of the IPA and the Xcode app: the build is small and fast, and the RomFS image '
                    'is copied to the phone once per game version with the scripts/push_romfs.sh command printed at the end (the app refuses an image of another version)')
    ap.add_argument('--shader-files', action=argparse.BooleanOptionalAction, help='an NVN game\'s shader library goes into the IPA as its separate files, not as one file, for install tools that cannot copy '
                    'a large file (AltServer: 2 GiB; the game files then need --romfs separate too) (default: the SHADER_FILES setting, off)')
    ap.add_argument('--prepare-xcode', action='store_true', help='prepare a per-game Xcode project and add it to the shared workspace instead of packing an IPA (requires keeping extracted files)')
    ap.add_argument('--acnh-speedfix', type=Path, metavar='DIR', help='opt in to Animal Crossing 60 fps on iOS using a checkout of tmouh/acnh-60fps v1.4.6')
    ap.add_argument('--romfs-overlay', action='append', metavar='DIR', help='mod folder(s) of game files (each a RomFS root, as DM_ROMFS_OVERLAY takes one) layered over the game\'s RomFS, in priority order: the first wins (repeatable or :-separated; packed into the iPhone or Mac app, or set in the Mac run command); their shaders are built beside the game\'s')
    ap.add_argument('--exefs-patches', action='append', metavar='DIR', help='folder(s) of Atmosphère/IPSwitch ExeFS code patches (*.ips, *.pchtxt) to bake into modules before rewriting, in priority order (repeatable or :-separated; default: EXEFS_PATCHES / DM_EXEFS_PATCHES)')
    ap.add_argument('--platform', choices=('ios', 'mac', 'mac-app'), help='ios = the IPA (or the Xcode project); mac = for development: build only what running the game on this Mac needs (the Mac shaders and the Mac host, '
                    'no iOS shaders, Xcode project or IPA), keep the extracted files and print the command that runs the game; mac-app = what mac builds, then a self-contained, double-clickable '
                    'Mac app of the game (default: <game name>.app in the NSP folder, -o names another) (default: the PLATFORM setting, ios)')
    ap.add_argument('--icon', help='the app icon, a JPEG or PNG of any size (default: the ICON setting, else the game\'s icon from its control data; a dump or NUP may have none)')
    ap.add_argument('--fallback-icon', help='the app icon only when --icon / ICON is not given and the game has none of its own (a dump or NUP without one), a JPEG or PNG of any size: a game with its own icon '
                    'keeps it, so a front end can pass a stand-in without knowing what the game carries (default: FALLBACK_ICON, then the existing Mac app\'s icon, then NxNative\'s for a Mac app from a NUP)')
    ap.add_argument('--mac-sign', help='--platform mac-app: the codesign identity for the app, e.g. "Developer ID Application: <name> (<team>)" (default: the MAC_SIGN setting, else ad-hoc)')
    ap.add_argument('--team-id', help='Apple developer team ID (default: TEAM_ID setting, DM_TEAM_ID environment, or saved Xcode selection)')
    ap.add_argument('--xcode-workspace', help='workspace collecting prepared games (default: NxNative.xcworkspace beside the NSP folder; use with --prepare-xcode)')
    ap.add_argument('-l', '--language', help='game language, a code or a name: ja, fr, de, es, it, nl, pt, ru, ko, zh-Hans, zh-Hant, en-GB, fr-CA, es-419, pt-BR, pl, th, Japanese, ... (default: the LANGUAGE setting, else English); '
                    'it must be one the game supports, which the console lists')
    ap.add_argument('--keep-extracted', action=argparse.BooleanOptionalAction, help='keep the extracted game files after the IPA is built, for the next build (default: the KEEP_EXTRACTED setting, on)')
    ap.add_argument('--work-dir', help='the game\'s build folder, used as it is (default: the WORK_DIR setting, else <title ID>_build in the NSP folder); the extracted files, shader cache and temporary files live there, and the IPA or Mac app defaults to the folder holding it')
    ap.add_argument('--build-root', metavar='DIR', help='one folder for every game\'s build folders, in place of the NSP folder: DIR/<title ID>_build '
                    '(default: the BUILD_ROOT setting, else the NSP folder); the survey goes there too, and the IPA or app beside the build folder unless -o names it; --work-dir overrides it')
    ap.add_argument('--env-file', help='environment switches for a diagnostic build (one KEY=VALUE per line)')
    ap.add_argument('--gpu', help='NVN games: GPU architectures the app gets its pipeline archive for, made on this Mac with metal-tt, comma-separated: g18p (A19 / A19 Pro), or the name a device\'s log gives when the app has no archive for its GPU; '
                    'none = no archive, the device builds the bases on its first start (default on iOS: the PSO_GPUS setting, else none). '
                    'With --platform mac-app: the Mac app\'s archive, by default for this Mac\'s GPU (none: the app builds the bases on its first start)')
    ap.add_argument('--prebake', action=argparse.BooleanOptionalAction, help='--platform mac-app, NVN games: also make the pipelines of the prewarm list (pso_manifest.tsv) here on this Mac with the host\'s prebuild tool, '
                    'and bundle them with the app after the pipeline archive, so its first start builds none (Ocarina of Time: about 6,400 bases, 450-475 s on an M5 Max at the first start); minutes to hours when its inputs changed and '
                    'about 1.3 GB more app for such a list, made again only when its inputs change; needs the pipeline archive for this Mac\'s GPU; the other GPUs --gpu names get theirs from the host\'s pipelines scripts through metal-tt; '
                    '--no-prebake: the app builds them on its first start (default: the PREBAKE setting, on)')
    ap.add_argument('--seen-shaders', action=argparse.BooleanOptionalAction, help='--platform mac or mac-app: build only the shaders the profile\'s playtests used (its shader_seen.tsv) and those the last runs\' logs reported missing, not the whole map: '
                    'minutes instead of hours, but areas the list does not cover draw without the rest until this runs again (default: the SEEN_SHADERS setting, off)')
    ap.add_argument('--glslc-play', action='append', metavar='DIR', help='NVN games: add outputs saved with DM_GLSLC_CAPTURE while playing this version of the game. May be repeated.')
    ap.add_argument('--nvn-runtime', action='store_true', help='With --platform mac, translate NVN1 vertex and pixel shaders missing from the shader map on first use.')
    ap.add_argument('--nvn-runtime-python', metavar='DIR', help='With --platform mac-app, experiment with first-use NVN1 translation and this relocatable Python installation.')
    ap.add_argument('--show-fps', action=argparse.BooleanOptionalAction, help='show the game\'s frame rate on the iPhone, frames on screen per second at the top left (default: the SHOW_FPS setting, on)')
    ap.add_argument('--motion', action=argparse.BooleanOptionalAction, help='pass a gyro controller\'s motion (on iOS also the phone\'s own) to games that read it; --no-motion builds with DM_MOTION=0, for when motion misbehaves (default: the MOTION setting, on)')
    ap.add_argument('--survey-only', action='store_true', help='a game with no profile: only the survey, no provisional profile and no IPA')
    ap.add_argument('--program', type=int, default=None, help='a multi-program application (Super Mario 3D All-Stars): pack program N of the NSPs as a game of its own, title ID = the application\'s + N (default: the PROGRAM_INDEX setting, 0; a game whose profile lists programs packs them all as one from program 0: this is for bring-up). A NUP of several programs (a Switch 2 Edition of a Switch 1 game): program N, title ID = its program ID (default: the highest), with the other programs\' RomFS beside its own')
    ap.add_argument('--allow-damaged', action='store_true', help='a damaged NSP (files failing the NCA hash check), or files whose bytes do not start as their names promise (a .zs file that is no zstd stream): write them as read and go on instead of stopping')
    ap.add_argument('--allow-shader-regressions', action='store_true', help='shaders that translated in the game\'s previous build and fail with the current translation chain: '
                    'pack the app without them instead of stopping')
    ap.add_argument('--allow-other-metal', action='store_true', help='an NVN game: build its shaders with this Mac\'s Metal compiler even when it is below the minimum '
                    '(Xcode 27.0 / 32023.920; recommended/tested in dm/gfx/tools/dmsh_chain.lock: Xcode 27.2) instead of stopping; such shaders can render wrong pictures')
    ap.add_argument('--profile-out', help='where the provisional profile goes (default: <build folder>/profile: <NSP folder>/<title ID>_build/profile, or under --work-dir)')
    ap.add_argument('--provisional', action='store_true', help='build from a provisional profile even when dm/games has one for the game (tests the guesses)')
    ap.add_argument('--no-heap-check', action='store_true', help='a provisional profile: skip the heap check and the address region check on the Mac (the alias / heap split stays a guess); a derived profile: skip the address region check')
    ap.add_argument('--progress', choices=('auto', 'bar', 'lines', 'json', 'off'), help='stage lines on the console: bar = one line per stage, redrawn in place; lines = a plain line every BEAT seconds; json = newline-delimited JSON events (no prompts); off = only each stage\'s start and end '
                    '(default: the PROGRESS setting; auto = bar in a terminal or Spyder, lines when the output goes to a file or a pipe)')
    return ap.parse_args(argv)


def icon_file(value, option):
    """The image an icon option or setting names, None when it is empty. Checked when the build starts, not after the extraction: build_ipa.sh would only log a missing one"""
    if not value: return None
    p = Path(os.path.expanduser(value)).resolve()
    if not p.is_file(): raise BuildError(f'no such icon file ({option}): {p}')
    return p


def kept_icon(app, work):
    """The icon of the Mac app a build is about to replace, as a PNG in the work folder, for a game with no icon of its own (a dump, a NUP without one) when no icon option is given:
    a rebuild from a terminal then keeps the icon the app had, as one from a front end does (it passes the old icon as --fallback-icon). None when there is no such app or icon"""
    import plistlib
    from xml.parsers.expat import ExpatError
    try:
        with open(app / 'Contents/Info.plist', 'rb') as f: info = plistlib.load(f)
    except (OSError, ValueError, ExpatError): return None
    name = info.get('CFBundleIconFile') if isinstance(info, dict) else None
    if not isinstance(name, str) or not name or Path(name).name != name: return None
    res = app / 'Contents/Resources'
    src = res / name if (res / name).is_file() else res / (name if name.endswith('.icns') else name + '.icns')
    if not src.is_file(): return None
    out = work / 'kept-icon.png'
    out.unlink(missing_ok=True)
    try: r = subprocess.run(['sips', '-s', 'format', 'png', str(src), '--out', str(out)], capture_output=True)
    except OSError: return None
    return out if r.returncode == 0 and out.is_file() else None


def nxnative_icon(repo, work, env):
    """Render the GUI's artwork for an otherwise iconless Mac app from a NUP. Keep it out of the extracted control data."""
    out = work / 'app/nxnative.png'
    log = work / 'logs/make_icon.log'
    try:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.unlink(missing_ok=True)
        rc = run(['xcrun', '--sdk', 'macosx', 'swift', repo / 'dm/mac/make_icon.swift', out], log, env=env, fatal=False)
        if not rc and out.is_file() and out.stat().st_size: return out
        say(f'[RED] could not render the NxNative icon (see {log})')
    except OSError as e:
        say(f'[RED] could not render the NxNative icon: {e}')
    return None


def app_icon(given, spare, *dirs):
    """The image the app is given, and whether it is the fallback: --icon / ICON (given), else the game icon from the control data (English, icon.jpg; in dirs, the packed version's
    first, then the base game's), which a dump or NUP may lack, else --fallback-icon / FALLBACK_ICON (spare), which never replaces a game's own. None without any"""
    own = next((d / 'icon.jpg' for d in dirs if (d / 'icon.jpg').exists()), None)
    return given or own or spare, bool(spare and not (given or own))


def app_version_of(game, base, g, pkg_ver, nup_label='', *, nup_base=None):
    """Prefer the packed version's NACP or registered version, then fall back to base control data or the selected NUP label."""
    if version := nacp.version(game / 'control.nacp'): return version
    if version := nacp.bundle_version(g.builds().get(pkg_ver, {}).get('display', '')): return version
    if nup_base is not None:
        # The base NUP package can carry a NACP even when the build extracts only the update.
        version = nacp.version_data(nup_base.meta().get(pack_nup.T_NACP, b''))
    elif base is not None and base != game:
        version = nacp.version(base / 'control.nacp')
    return version or nup_label


def say_game(app, name, version, bundle_id, out, icon, build=None):
    """Which game the app is, once its name, version and bundle ID are settled (before the shader stages): the event game for a front end (json mode; the base game's title ID as DMTitleID has it,
    out = the IPA or Mac app, None for an Xcode project; icon = the selected image, including a retained or generated Mac app icon, or None without one;
    build = the game's build folder, which a front end may offer to delete for space: the next build makes it again), then the message for people"""
    PROG.event('game', title_id=f'{app:016X}', name=name, version=version, bundle_id=bundle_id, out=str(out) if out else None, icon=str(icon) if icon else None,
               build=str(build) if build else None)
    say(f'app name: {name}; version: {version}; bundle ID: {bundle_id}' + (f'; app: {out}' if out and out.suffix == '.app' else ''))


def say_push_romfs(image, bundle_id):
    """The command that puts a --romfs separate build's game files on the phone. The image is the extraction's RomFS.img, which stays where it is while the game files are unchanged (the extraction is reused),
    so the command is needed once per game and version, and again only when the image changed: the app compares its identity (size and a hash of the index) with the one it was built for and says so when it differs"""
    say('the game files are not in this build. Copy them to the phone once, with the app installed (it is needed again only when the image changed, a new game version or another extraction):')
    PROG.say(f'  scripts/push_romfs.sh <device UDID> {bundle_id} "{image}"')
    # the file on disk, as build_ipa.sh's [ -f "$ROMFS" ] decides whether romfs.id is written: rfs.source() is a romfs.Path, whose is_dir() is True for an image's root (GitHub issue #530)
    if not os.path.isfile(image): say('[RED] the extraction holds a RomFS folder, not an image: this build carries no identity for it, and push_romfs.sh packs the folder first (delete extract/ and build again for an image)')


def report_fix_coverage(patched, mods, reg):
    """What the modules of builds the profile does not register kept of their registered builds' cuts: the rewriter's <module>.match.tsv (patch_nso.py) lists the cuts of those
    builds and each function patch's result; a game patch not applied, or registered cuts with no function patch at all, is a red line (the game may stop where they were needed).
    SDK-wide patches (sdk_patches.py) are listed as applied or not, without red: a module of a game without virtual address memory needs none"""
    for m in mods:
        try: rows = [l.split('\t') for l in (patched / f'{m}.match.tsv').read_text().splitlines() if l and not l.startswith('#')]
        except OSError: continue
        known = [r[1:] for r in rows if r[0] == 'registered' and len(r) == 4]
        tried = [r[1:] for r in rows if r[0] == 'patch' and len(r) == 4]
        sdk = [r[1:] for r in rows if r[0] == 'sdk' and len(r) == 4]
        lost = '; '.join(f'{disp} ({bid[:8]}…) has {n} cuts' for bid, disp, n in known)
        if sdk:
            applied, absent = [n for n, offs, _ in sdk if offs != '-'], [n for n, offs, _ in sdk if offs == '-']
            say(f'{m}: SDK-wide patches' + (f' applied: {", ".join(map(repr, applied))}' if applied else '') + ('; ' if applied and absent else '')
                + (f' with no reviewed implementation in this build, so not applied: {", ".join(map(repr, absent))}' if absent else ''))
        if not tried:
            if known and not any(offs != '-' for _, offs, _ in sdk):
                say(f'[RED] {m}: no function patch carries the registered builds\' fixes to this build ({lost}), and the game may stop where they were needed; see {reg.dir / "README.md"}')
            continue
        missing = [(name, why) for name, offs, why in tried if offs == '-']
        if missing: say(f'[RED] {m}: function patches not applied, and the game may stop where they were needed: ' + '; '.join(f'{name!r} ({why})' for name, why in missing)
                        + (f' (registered: {lost})' if lost else ''))
        if len(missing) < len(tried): say(f'{m}: function patches applied: ' + ', '.join(repr(name) for name, offs, _ in tried if offs != '-'))


def build_modules_match(got, want):
    """Whether a derived build row's module build IDs match the registered row, ignoring the display string (which control.nacp may spell differently)."""
    return (want is not None
            and {m: b for m, b in got.items() if m != 'display'} == {m: b for m, b in want.items() if m != 'display'})


def profile_derivation_reason(g, pkg_ver, have, alias=None, app=None):
    """Why packing pkg_ver from registered profile g needs a derived profile, or False when the profile covers it directly.
    When committed shader tables exist, they cover shader_versions plus any extra registered builds explicitly verified in shader_covers: registering a build whose shaders differ
    (Mario Kart World 1.8.0 beside v0) must derive its own shaders even when shader_versions is present in the folder, rather than silently packing v0's shaders.
    When the repository profile carries no committed shader_map.tsv, any registered build splits its own shaders directly from the packed version."""
    builds, need = g.builds(), g.words('shader_versions')
    covered = set(need) | set(g.words('shader_covers', ''))
    if pkg_ver not in builds:
        registered_builds = ', '.join(f'{v} {b["display"]}' for v, b in builds.items())
        return f'{pkg_ver} is not a version game profile {g.id} registers ({registered_builds})'
    if g.table('shader_map.tsv').is_file():
        if pkg_ver not in covered:
            covered_list = ', '.join(sorted(covered, key=vnum))
            return f'game profile {g.id}\'s shader tables cover {covered_list}, not {pkg_ver}'
        if not all(v in have for v in need):
            return f'the folder has no {", ".join(v for v in need if v not in have)}, whose files game profile {g.id}\'s shader tables were made from'
    if alias:
        tid = app if app is not None else g.title_id
        return f'title {tid:016X} is not game profile {g.id}\'s title {g.title_id:016X}'
    return False


def report_profile_status(g, reg, pkg_ver, derived, provisional, artifact='IPA', patched=None):
    """Keep build-specific warnings visible for the IPA, the Xcode project and a Mac-only build"""
    disp = g.builds()[pkg_ver]['display'] if derived else ''
    if derived:   # unknown builds do not inherit fixed addresses; opt-in function matches are reported by the rewriter
        known = {(m, b) for row in reg.builds().values() for m, b in row.items() if m != 'display'}
        other = [m for m, b in g.builds()[pkg_ver].items() if m != 'display' and (m, b) not in known]
        registered_builds = ", ".join(f'{v} {b["display"]}' for v, b in reg.builds().items())
        # Compare the packed version's module build IDs, not the whole build table: a derived profile keeps only pkg_ver's row, so multi-build profiles never matched reg.builds()
        if g.title_id == reg.title_id and build_modules_match(g.builds()[pkg_ver], reg.builds().get(pkg_ver)):
            say(f'this {artifact} uses the registered {pkg_ver} ({disp}) builds and every fix for them, with derived shader tables ({derived})')
        elif g.title_id != reg.title_id and not other and pkg_ver in reg.builds():   # a registered build under another title ID (same_build): every fix applies
            say(f'this {artifact} is game profile {reg.id}\'s {pkg_ver} ({disp}) under title ID {g.title_id:016X}: its settings and every fix for its builds, with shaders split from this title\'s own files')
        else: say(f'[RED] this {artifact} uses {pkg_ver} ({disp}), which game profile {reg.id} was not brought up on ({registered_builds}): '
            'its settings, with this version\'s own shaders' + (f'; {", ".join(other)} {"is a build" if len(other) == 1 else "are builds"} the profile does not register, so the fixes made for '
            'the registered builds\' fixed addresses do not apply there; opt-in function patches apply only on a verified code match (see rewrite logs), and the game may not run as well' if other else '; every module is a registered build'))
        if other and patched: report_fix_coverage(patched, other, reg)
    if provisional:
        say(f'[RED] this {artifact} was built from a provisional game profile and the game may not boot: {g.dir}')
        say(f'  bring-up on the Mac: DM_GAMES_DIR="{g.dir.parent}" make -C dm/host GAME={g.id} dmhost, see docs/agents')


def provisional_version(have, builds, requested, profile_root):
    """Select from actual inputs; a stale survey fails without deleting user data."""
    version = input_version(have, requested)
    if version not in builds:
        raise BuildError(f"cached provisional profile describes {', '.join(builds)}, but inputs select {version}. "
                         f"Preserving the existing profile at {profile_root}. Use --profile-out with a new empty folder "
                         "to survey this update, or explicitly select an available registered version with --package. "
                         "Refusing to silently pack an older version")
    return version


def reconcile_provisional_marker(g, rom):
    """Validate a provisional profile's romfs_marker against the packed program's own RomFS.
    Keep any existing marker (including hand-edited ones); replace a missing marker (such as a sibling program's file
    saved before 2cc4cda2) in place with the packed program's largest file, or clear it when its own RomFS is empty,
    preserving all other settings in game.tsv."""
    marker = g.get('romfs_marker')
    if not marker or (rom / marker).exists():
        return g
    found = max(((st.st_size, name) for name, st in files_under(rom) if (rom / name).is_file()), default=None)
    replacement = found[1] if found else ''
    p = g.dir / 'game.tsv'
    out, put = [], False
    for line in p.read_text(encoding='utf-8').splitlines():
        if not line.lstrip().startswith('#') and line.split('\t', 1)[0].strip() == 'romfs_marker':
            if not put:
                out.append(f'romfs_marker\t{replacement}')
                put = True
            continue
        out.append(line)
    if not put:
        out.append(f'romfs_marker\t{replacement}')
    atomic_text(p, '\n'.join(out) + '\n')
    if replacement:
        say(f'provisional profile romfs_marker {marker!r} is not in this program\'s RomFS: updated to {replacement!r}')
    else:
        say(f'provisional profile romfs_marker {marker!r} is not in this program\'s empty RomFS: cleared')
    return type(g)(g.dir)


def main(args=None):
    with contextlib.ExitStack() as cleanup:
        return _main(args, cleanup)


def _main(args, cleanup):
    args = args or parse_args([])
    PROG.mode = progress_mode(args.progress or PROGRESS)
    global ALLOW_DAMAGED; ALLOW_DAMAGED = args.allow_damaged or ALLOW_DAMAGED
    global PROGRAM_INDEX; PROGRAM_INDEX = args.program if args.program is not None else PROGRAM_INDEX
    if PROGRAM_INDEX < 0: raise BuildError(f'--program / PROGRAM_INDEX must be a non-negative integer: {PROGRAM_INDEX}')
    explicit_program = PROGRAM_INDEX if args.program is not None or PROGRAM_INDEX else None
    global ALLOW_SHADER_REGRESSIONS; ALLOW_SHADER_REGRESSIONS = args.allow_shader_regressions or ALLOW_SHADER_REGRESSIONS
    global ALLOW_OTHER_METAL; ALLOW_OTHER_METAL = args.allow_other_metal or ALLOW_OTHER_METAL
    here = Path(globals().get('__file__') or sys.argv[0]).resolve()
    if sys.version_info < (3, 12): raise BuildError('Direct RomFS image builds require Python 3.12 or newer')
    repo = find_repo(here)
    prepare_xcode = args.prepare_xcode or PREPARE_XCODE
    platform = args.platform or PLATFORM
    if platform not in ('ios', 'mac', 'mac-app'): raise BuildError(f'PLATFORM / --platform must be ios, mac or mac-app: {platform}')
    mac = platform in ('mac', 'mac-app')   # the Mac's shaders and host only: no iOS shaders, Xcode project or IPA (mac_run prints the command; mac-app packs a Mac app, mac_app)
    mac_pack = platform == 'mac-app'
    speedfix = getattr(args, 'acnh_speedfix', None)
    if speedfix is not None:
        if mac: raise BuildError('--acnh-speedfix needs --platform ios. Use scripts/prepare_acnh_60.py for the Mac.')
        speedfix = speedfix.expanduser().resolve()
        if not speedfix.is_dir(): raise BuildError(f'--acnh-speedfix checkout does not exist: {speedfix}')
    romfs_overlay = getattr(args, 'romfs_overlay', None)
    seen_shaders = SEEN_SHADERS if args.seen_shaders is None else args.seen_shaders
    if seen_shaders and not mac: raise BuildError('--seen-shaders / SEEN_SHADERS builds a partial library of Mac shaders: it needs --platform mac or mac-app')
    if args.mac_sign and not mac_pack: raise BuildError('--mac-sign signs the Mac app: it needs --platform mac-app')
    if args.prebake and not mac_pack: raise BuildError('--prebake makes the Mac app\'s prewarm pipelines: it needs --platform mac-app')
    if mac and prepare_xcode: raise BuildError(f'--prepare-xcode makes an iPhone project: it cannot be combined with --platform {platform}')
    if mac and not apple_silicon(): raise BuildError(f'--platform {platform} runs the game in the Mac host, which runs the game\'s own arm64 code natively: it needs a Mac with Apple silicon, and this Mac has an Intel processor')
    check_native_python()
    keep = KEEP_EXTRACTED if args.keep_extracted is None else args.keep_extracted
    if mac and not keep: say('keeping the extracted game files all the same: the game runs from them on the Mac' + (' and the app is made of clones of them' if mac_pack else '')); keep = True
    if prepare_xcode and not keep: raise BuildError('--prepare-xcode requires --keep-extracted: Xcode builds from the extracted files')
    if args.xcode_workspace and not prepare_xcode: raise BuildError('--xcode-workspace requires --prepare-xcode')
    romfs_mode = args.romfs or ROMFS
    if romfs_mode not in ('bundle', 'separate'): raise BuildError(f'ROMFS / --romfs must be bundle or separate: {romfs_mode}')
    if romfs_mode == 'separate' and mac: raise BuildError(f'--romfs separate keeps the game files off the iPhone app: it cannot be combined with --platform {platform}, which runs from the extracted files')
    if romfs_mode == 'separate' and not keep: raise BuildError('--romfs separate requires --keep-extracted: the image must remain available for the one-time transfer to the phone')
    shader_files = SHADER_FILES if args.shader_files is None else args.shader_files
    if shader_files and (mac or prepare_xcode): raise BuildError('SHADER_FILES / --shader-files shapes the IPA for install tools that cannot copy a large file: it cannot be combined with ' + (f'--platform {platform}' if mac else '--prepare-xcode, which Xcode installs'))
    gpu_opt = (args.gpu or PSO_GPUS).strip()
    if gpu_opt and not gamemod.valid_gpu_list(gpu_opt, allow_none=True):
        raise BuildError(f'--gpu / PSO_GPUS takes GPU architectures such as g18p,g17p, or none: {gpu_opt}')
    raw_input = Path(os.path.expanduser(args.nsp_dir or NSP_DIR or ask('NSP folder: ', 'the NSP folder'))).resolve()
    nsp_dir = raw_input
    if not nsp_dir.exists(): raise BuildError(f'not a folder: {nsp_dir}')
    nup = nup_files(nsp_dir)   # a NUP file given in place of the folder: its folder is the NSP folder (the build folder and the IPA go there)
    aoc_dir = None
    if args.aoc_dir is not None:
        aoc_dir = Path(args.aoc_dir).expanduser().resolve()
        if not aoc_dir.is_dir(): raise BuildError(f'no such DLC image directory (--aoc-dir): {aoc_dir}')
    if nsp_dir.is_file(): nsp_dir = nsp_dir.parent
    dump = 'nup' if nup else 'folder' if dump_folder(nsp_dir) else None   # their files are not encrypted, so they need no keys
    if aoc_dir is not None and not dump: raise BuildError('--aoc-dir requires a NUP without embedded DLC, or a dump folder without DLC of its own')
    existing = False if dump else existing_build_folder(nsp_dir)
    explicit_work = work_dir(args)
    if existing:
        requested_work = explicit_work
        if requested_work is not None and requested_work != nsp_dir:
            raise BuildError(f'{nsp_dir} is already the work folder; --work-dir must be omitted or name the same folder, not {requested_work}')
        args = types.SimpleNamespace(**vars(args))
        args.work_dir = str(nsp_dir)
        explicit_work = None
        if not keep:
            say('keeping the extracted game files all the same: this build folder is the game input')
            keep = True
    root = build_root(args)
    if root: say(f'build folders in {root} (--build-root / BUILD_ROOT)')
    home = root or nsp_dir
    global NSP_FOLDER; NSP_FOLDER = home
    out_file, out_dir = out_target(args)
    keys = None if (dump or existing) else Path(os.path.expanduser(args.keys or PROD_KEYS or ask('path of prod.keys: ', 'prod.keys (-k)'))).resolve()
    if keys and not keys.is_file(): raise BuildError(f'no such file: {keys}')
    user_icon = icon_file(args.icon or ICON, '--icon / ICON'); spare_icon = icon_file(args.fallback_icon or FALLBACK_ICON, '--fallback-icon / FALLBACK_ICON')
    if str(repo / 'dm/games') not in sys.path: sys.path.insert(0, str(repo / 'dm/games'))
    global pg; import profile_guess as pg   # dm/games: a provisional profile's keys from the game files and from the heap check
    sys.path.insert(0, str(repo / 'dm/tools')); global nacp; import nacp   # the game name in the NSP's control data
    lang_in = args.language or LANGUAGE   # checked against the game's languages once its control data is extracted
    want_lang = language_code(lang_in) if lang_in else 'en-US'
    if not want_lang: raise BuildError(f'unknown game language {lang_in!r}; give one of {language_list([c for c, _ in nacp.LANGUAGES])}, by code or by name')
    env = tool_env()
    env.setdefault('USER', getpass.getuser())   # xcodegen fails without USER (Couldn't find current username)
    env.setdefault('J', str(os.cpu_count() or 8))   # shader_split.py's and dmsh_build.py's workers (their default is 8)
    py = sys.executable
    env['DM_PYTHON'] = py
    exefs_spec = resolve_exefs_patches(getattr(args, 'exefs_patches', None), EXEFS_PATCHES, env.get('DM_EXEFS_PATCHES'))
    if exefs_spec:
        env['DM_EXEFS_PATCHES'] = exefs_spec
        say(f'ExeFS code patches: {exefs_spec}')
    else:
        env.pop('DM_EXEFS_PATCHES', None)
    overlay_spec = resolve_romfs_overlays(romfs_overlay)
    if overlay_spec: say(f'RomFS overlay folders: {overlay_spec}' if mac and not mac_pack else f'mod folders packed into the app: {overlay_spec}')
    want = args.title_id or TITLE_ID
    requested = args.package or PACKAGE
    if want and not re.fullmatch(r'[0-9A-Fa-f]{16}', want): raise BuildError(f'--title-id / TITLE_ID takes a title ID, 16 hex digits: {want}')
    expect_raw = (getattr(args, 'expect_title_id', None) or '').strip()
    if expect_raw and not re.fullmatch(r'[0-9A-Fa-f]{16}', expect_raw): raise BuildError(f'--expect-title-id takes a title ID, 16 hex digits: {expect_raw}')
    expect_tid = int(expect_raw, 16) if expect_raw else None
    if PROGRAM_INDEX and (existing or (dump == 'folder' and PROGRAM_INDEX not in pack_dump.programs(nsp_dir))):
        raise BuildError(f'--program / PROGRAM_INDEX picks a program from a multi-program application\'s NSPs or NUP; {"an existing build folder" if existing else "a dump folder"} is read as one program\'s files')
    in_progs = getattr(args, 'in_programs', None)
    packed_with = in_progs.get('program_of') if isinstance(in_progs, dict) else None
    nsz, parent_nsz = None, None
    if nup:
        app, fam = scan_nup(nup, int(want, 16) if want else None, explicit_program, packed_with)
        if expect_tid is not None and app != expect_tid:
            fam['nup'].close()
            raise BuildError(f'selected program title ID {app:016X} does not match expected {expect_tid:016X} (--expect-title-id)')
        if aoc_dir is not None and fam['dlc']:
            fam['nup'].close()
            raise BuildError(f'--aoc-dir requires a NUP without embedded DLC: {fam["nup"].name} lists {len(fam["dlc"])} DLC')
        say(f'{"a NUP" if len(nup) == 1 else f"{len(nup)} NUPs"}: {fam["nup"].name}, {app:016X}, {len(fam["updates"])} update(s), {len(fam["dlc"])} DLC')
        if fam['nup'].siblings:
            if getattr(fam['nup'], 'multi_program', False):
                say(f'program {app & 0xFFF} of multi-program application {fam["nup"].application:016X}; sibling program(s) '
                    + ', '.join(f'{i} ({pid:016X})' for i, (pid, _, _) in sorted(fam['nup'].siblings.items())))
            else:
                apart = getattr(fam['nup'], 'apart', set())
                def listed(want_apart): return ', '.join(f'{i} ({pid:016X})' for i, (pid, _, _) in sorted(fam['nup'].siblings.items()) if (i in apart) == want_apart)
                say(f'program {app & 0xFFF} of application {fam["nup"].application:016X}'
                    + (f'; the RomFS of its program(s) {listed(False)} go beside its own ({pack_nup.PROGRAMS}/)' if len(apart) < len(fam['nup'].siblings) else '')
                    + (f'; its program(s) {listed(True)} go into the app as programs of their own, with their own RomFS' if apart else '') + ', --program picks another')
        if fam['base'] is None: say(pack_nup.NO_BASE)
    elif dump:
        app, fam = scan_dump(nsp_dir, int(want, 16) if want else None, requested, explicit_program, packed_with)
        if expect_tid is not None and app != expect_tid:
            raise BuildError(f'selected program title ID {app:016X} does not match expected {expect_tid:016X} (--expect-title-id)')
        if aoc_dir is not None and fam['dlc']:
            raise BuildError(f'--aoc-dir requires a dump folder without DLC of its own: {nsp_dir}/dlc')
        say(f'a dump folder: {app:016X}, {len(fam["updates"])} update(s), {len(fam["dlc"])} DLC')
    elif existing:
        app, fam = scan_existing_build(nsp_dir, int(want, 16) if want else None)
        if expect_tid is not None and app != expect_tid:
            raise BuildError(f'selected program title ID {app:016X} does not match expected {expect_tid:016X} (--expect-title-id)')
        say(f'an existing build folder: {app:016X}, {len(fam["updates"])} extracted version(s)')
    else:
        with package_reader(repo, keys, env) as packages:
            app, fam = scan_nsps(nsp_dir, packages.contents, int(want, 16) if want else None)
            packages.check_keys(fam)
        if PROGRAM_INDEX:   # one program of a multi-program application, packed as a game of its own: its title ID names the profile and the build folder
            app += PROGRAM_INDEX; say(f'program {PROGRAM_INDEX} of the application: title ID {app:016X}')
        if expect_tid is not None and app != expect_tid:
            raise BuildError(f'selected program title ID {app:016X} does not match expected {expect_tid:016X} (--expect-title-id)')
        parent_nsz = in_progs.get('nsz') if isinstance(in_progs, dict) else None
        if parent_nsz is not None:
            nsz = parent_nsz
        else:
            nsz_work = work_dir(args) or (root / f'{app:016X}_build' if root else nsp_dir.absolute() / f'{app:016X}_build')
            nsz = NszDecompressor(nsz_work, keys, env)
            cleanup.callback(nsz.close)
    force =args.provisional or PROVISIONAL   # a provisional profile even when dm/games has one (testing the guesses)
    own = own_profile_folders(args, nsp_dir, app)   # this script's own provisional and derived profiles: never taken as registered ones, wherever DM_GAMES_DIR puts them
    g, provisional, shadowed = None if force else gamemod.by_title(app, own), False, False
    alias = None if force or g else same_build(nsp_dir, app, fam, keys, repo, env, own, **({'home': root} if root else {}), **({'nsz': nsz} if nsz is not None else {}))   # a known build under another title ID: packed from a profile derived from that build's
    if alias:
        g = alias[0]; say(f'no game profile for {app:016X}, but its main build {alias[2]} is game profile {g.id}\'s {alias[1]} ({g.get("name", "")}) under another title ID')
    if g is None:   # no game profile: survey, then (unless --survey-only) a provisional profile outside the repository and a best-effort IPA
        missing = [m for m in ('lz4.block', 'capstone') if not _importable(m)]
        if missing: raise BuildError(f'the current Python ({sys.executable}) is missing modules: {", ".join(missing)}')
        check_capstone()
        pdir = profile_folder(args, nsp_dir, app)
        if not (args.survey_only or SURVEY_ONLY): rmtree(derived_key(pdir / f'{app:016X}')); rmtree(derived_split_key(pdir / f'{app:016X}'))
        if (pdir / f'{app:016X}' / 'game.tsv').exists() and not (args.survey_only or SURVEY_ONLY):
            say(f'no game profile for {app:016X}: reusing the provisional profile from the last run (delete it to survey again)')
        else:
            survey_options = {}
            if root: survey_options['home'] = root
            if nsz is not None: survey_options['nsz'] = nsz
            if requested: survey_options['requested'] = requested
            facts = survey(nsp_dir, app, fam, keys, repo, py, env, **survey_options)
            if args.survey_only or SURVEY_ONLY: return
            facts['survey'] = str((nsp_dir.parent if existing else home) / f'{app:016X}_survey' / 'survey.md')
            write_profile(pdir / f'{app:016X}', app, facts, program_of=(getattr(args, 'in_programs', None) or {}).get('program_of'))
        # the profile folder joins the search path of game.py, which the shader tools, make and build_ipa.sh all use (DM_GAMES_DIR)
        games_dir_first(env, pdir)
        if force and gamemod.by_title(app, own):   # dm/games has the game too: every tool (game.py, make, build_ipa.sh) takes the provisional profile first (DM_GAMES_FIRST)
            os.environ['DM_GAMES_FIRST'] = env['DM_GAMES_FIRST'] = '1'; shadowed = True
        g, provisional = gamemod.load(f'{app:016X}'), True
        say('[RED] provisional game profile: values guessed from the survey, the game may not boot; bring it up per docs/agents after packing')
    say(f'game profile: {g.id}{" (provisional: " + str(g.dir) + ")" if provisional else ""}')
    if speedfix is not None:
        from prepare_acnh_60 import GAME as ACNH
        if app != int(ACNH, 16) or g.id != ACNH:
            raise BuildError('--acnh-speedfix is for Animal Crossing: New Horizons')
    if seen_shaders and not g.table('shader_seen.tsv').is_file(): raise BuildError(f'--seen-shaders: game profile {g.id} has no list of the shaders its playtests used ({g.table("shader_seen.tsv")}): build the whole map, without this option')
    builds, need = g.builds(), g.words('shader_versions')
    have, derived = nsp_versions(fam), False
    if provisional:   # Do not silently pin a cached survey to an older input version.
        pkg_ver = provisional_version(have, builds, requested, g.dir.parent)
    else:   # the newest version in the folder, or the one asked for. The profile is used as it is for a version it registers when its shader tables cover it and every version they were made from is there;
        # any other version (no update, another update, a registered update with its own shaders) is packed from a profile derived from it (derive_profile), with its own shaders
        pkg_ver = requested or max(have, key=vnum)
        if pkg_ver not in have: raise BuildError(f'the version to pack (-p / PACKAGE) is not in the folder, which holds {", ".join(sorted(have, key=vnum))}')
        derived = profile_derivation_reason(g, pkg_ver, have, alias=alias, app=app)
        if derived: say(f'{derived}: packing {pkg_ver} from a profile derived from it')
    has_committed_map = g.table('shader_map.tsv').is_file()
    versions = [pkg_ver] if (derived or not has_committed_map) else need + ([pkg_ver] if pkg_ver not in need else [])
    work = build_folder(args, nsp_dir, g.id); BUILD_FOLDERS.add(work)
    if nsz is not None and parent_nsz is None: nsz.set_work(work)
    out_home = out_dir or work.parent   # by default next to the build folder (the NSP folder, beside the NSPs and <id>_build/, unless --work-dir or --build-root moved it)
    out_ipa = out_file or out_home / g.get('ipa')
    if shadowed and not out_file: out_ipa = out_ipa.with_name(out_ipa.stem + '-provisional.ipa')   # never over the IPA of the game's real profile
    if speedfix is not None and not out_file:
        out_ipa = out_ipa.with_name(out_ipa.stem + '-60fps.ipa')
    if mac_pack and out_file and out_ipa.suffix != '.app': raise BuildError(f'the Mac app (-o / OUT_IPA) must end in .app: {out_ipa}')
    project = work / 'xcode/DmIOS.xcodeproj'
    workspace = Path(os.path.expanduser(args.xcode_workspace or XCODE_WORKSPACE)).resolve() if (args.xcode_workspace or XCODE_WORKSPACE) else nsp_dir.parent / 'NxNative.xcworkspace'
    if prepare_xcode and workspace.suffix != '.xcworkspace': raise BuildError('--xcode-workspace must end in .xcworkspace')
    saved_signing = {}
    if prepare_xcode:
        sys.path.insert(0, str(repo / 'dm/ios/tools')); import xcode_projects
        try:
            saved_signing = xcode_projects.signing_settings(project)
            # Preserve the user's selections when migrating the earlier single generated project.
            legacy_config = repo / 'dm/ios/Gen/dm.xcconfig'
            if not saved_signing and legacy_config.exists() and f'/gen/{g.id}/' in legacy_config.read_text():
                saved_signing = xcode_projects.signing_settings(repo / 'dm/ios/DmIOS.xcodeproj')
        except ValueError as e: raise BuildError(str(e)) from e
    say('Mac app: the Mac shaders and the Mac host, packed into a Mac app; no iOS shaders, Xcode project or IPA' if mac_pack else 'Mac-only build for development: the Mac shaders and the Mac host, no iOS shaders, Xcode project or IPA' if mac else f'Xcode project: {project}' if prepare_xcode else f'output IPA: {out_ipa}')
    say(f'work folder (extracted game files in extract/, {"kept for the next build" if keep else "deleted after the IPA is built"}): {work}')
    xlate = repo / 'dm/gfx/tools/dmsh_xlate_bin/dmsh_xlate'
    # DM_GAME picks the profile; DM_ROOT points at <id>_build and WORK defaults to <id>_build/tmp unless caller WORK directs scratch elsewhere, or the system's temporary folder when
    # <id>_build is on an exFAT or FAT drive (scratch_environ)
    work_tmp = cleanup.enter_context(scratch_work(work / 'tmp', g.id, scratch_environ(work / 'tmp')))
    env.update(DM_GAME=g.id, DM_ROOT=str(work), WORK=str(work_tmp))
    logs = work / 'logs'
    check_prereqs(env, xlate, mac)
    picks = pick_nsps(fam, have, versions)
    nup_label = pack_nup.display_label(picks[pkg_ver][1] or picks[pkg_ver][0]) if nup else ''

    ex = work / 'extract'; ex.mkdir(parents=True, exist_ok=True); (work / 'tmp').mkdir(exist_ok=True)
    parent_romfs = getattr(args, 'parent_romfs', None)
    if parent_romfs is not None:
        # Capture and other build-time boots run before the combined app's programs.tsv exists.
        # A child can already mount program 0's RomFS through the host's standard lookup.
        programs_file = work_tmp / 'programs.tsv'
        programs_file.write_text(f'0\tDM_ROMFS={parent_romfs}\n', encoding='utf-8')
        env['DM_PROGRAMS'] = str(programs_file)
    dump_under, dump_sibs = fam.get('under'), fam.get('sibling_romfs')
    romfs_sizes = ({} if existing else {ver: pack_nup.romfs_bytes(fam['nup'], u or b, b) for ver, (b, u) in picks.items()} if nup else
                   {ver: (pack_dump.layered_size(dump_under, (u or b) / 'romfs') if dump_under is not None else tree_size((u or b) / 'romfs')[1])
                    + sum(tree_size(d)[1] for d in (dump_sibs or {}).values()) for ver, (b, u) in picks.items()} if dump else {})
    gb = (0 if existing else sum(romfs_sizes.values()) if (nup or dump) else extract_bytes(picks, False)) / 2**30 + 6   # every merged image is complete, including on APFS; shader cache + slack
    if free_gb(work) < gb and not all((ex / v).exists() for v in versions): raise BuildError(f'less than {gb:.0f} GB free on the volume of {work}')
    heapck = provisional and HEAP_CHECK and not args.no_heap_check and not heap_checked(g)   # the heap check, when the game needs one (until one has seen the game's heap: it stamps the profile)
    PROG.plan((0 if existing else len(versions)) + bool(fam['dlc'] or aoc_dir) + 4 - (prepare_xcode or (mac and not mac_pack)))   # prepare Xcode (a Mac-only build: the Mac host) replaces app build + IPA pack with one stage (a Mac app: Mac host + Mac app)
    nx = None if (dump or existing) else find_nx_extract(repo, env)
    dirs = {}
    dump_extra = {**({'under': dump_under} if dump_under is not None else {}), **({'siblings': dump_sibs} if dump_sibs else {})}
    for ver in versions:   # each merged version streams directly into its own image
        b, u = picks[ver]
        dirs[ver] = ((u or b) if existing else extract_nup(ex, ver, u or b, b, app, fam['nup'], total=romfs_sizes[ver]) if nup else
                     extract_dump(ex, ver, u or b, app, total=romfs_sizes[ver], **dump_extra) if dump else
                     extract(nx, keys, ex, ver, b, u, logs, app, repo, **({'nsz': nsz} if nsz is not None else {})))
        if not nup and not dump and not existing: extract_html(nx, keys, dirs[ver], b, u, logs, app, repo, **({'nsz': nsz} if nsz is not None else {}))
    check_formats(dirs)
    check_versions_aarch64(dirs, logs, g, nacp.name(dirs[versions[0]] / 'control.nacp') or f'{app:016X}')   # before build_mismatch, derive_profile and build_sources read the modules
    bad = [] if derived else [f'{v}: {x}' for v in versions for x in build_mismatch(dirs[v], v, g)]   # every module's build ID must be the one the profile registers for its version
    if bad and provisional: raise BuildError(f'not the builds provisional game profile {g.id} registers: {"; ".join(bad)}')
    if bad:   # files of other builds under a registered version's tag: packed like any other version
        derived = f'not the builds game profile {g.id} registers: {"; ".join(bad)}'
        say(f'{derived}: packing {pkg_ver} from a profile derived from it')
        versions, dirs = [pkg_ver], {pkg_ver: dirs[pkg_ver]}
    reg = g   # the profile as registered (a derived build reports what it lacks against it)
    if derived:   # the derived profile goes where a provisional one would, and every tool (game.py, make, build_ipa.sh) takes it first (DM_GAMES_FIRST)
        pdir = profile_folder(args, nsp_dir, app)
        disp = derive_profile(g, pdir / g.id, pkg_ver, dirs[pkg_ver], g.words('modules'), app, nup_label=nup_label)
        games_dir_first(env, pdir)
        os.environ['DM_GAMES_FIRST'] = env['DM_GAMES_FIRST'] = '1'
        g = gamemod.load(g.id)
        say(f'derived game profile for {pkg_ver} ({disp}): {g.dir}')
    sv = versions if (derived or not has_committed_map) else need   # the versions whose files the shaders come from
    game = dirs[pkg_ver]
    if provisional: g = reconcile_provisional_marker(g, rfs.source(game))
    # The packed files and any recorded shader capture identify the renderer and the shaders it makes at run time.
    gl_want, vk_want = capture_wanted(g, 'gl'), capture_wanted(g, 'vk')
    graphics = g.get('graphics', '')
    if graphics not in ('', 'vulkan', 'nvn', 'gl'):
        raise BuildError(f'{g.id}: graphics must be vulkan, nvn or gl: {graphics}')
    src = build_sources(repo, game, g.modules_in(game / 'ExeFS'), captured_gl=bool(gl_want and not vk_want), graphics=graphics)
    gfx = 'none' if g.get('shaderless', 'off') == 'on' and not derived else src['graphics'][0]
    play = getattr(args, 'glslc_play', None) or ()
    if play and gfx != 'nvn': raise BuildError('--glslc-play requires an NVN game')
    use_nvn_runtime = getattr(args, 'nvn_runtime', False)
    if use_nvn_runtime and (platform != 'mac' or gfx not in ('nvn', 'none')):
        raise BuildError('--nvn-runtime requires --platform mac and an NVN game')
    runtime_python = getattr(args, 'nvn_runtime_python', None)
    if runtime_python and (platform != 'mac-app' or gfx != 'nvn'):
        raise BuildError('--nvn-runtime-python requires --platform mac-app and an NVN game')
    glslc = gfx == 'nvn' and src['glslc_capture'][0]   # shaders the game compiles at run time, captured in the Mac host (capture_glslc)
    vkcap = gfx == 'vulkan' and (src['vk_capture'][0] or bool(vk_want))   # SPIR-V shaders the game generates at run time, captured in the Mac host (capture_shaders)
    glcap = gfx == 'gl' and not src.get('gl_fixed', (False,))[0] and (src['gl_capture'][0] or bool(gl_want))
    nvn_gl = gfx == 'nvn' and bool(gl_want)   # NVN presents, with run-time GLSL for a second renderer in the same program
    uedec = gfx == 'nvn' and src['ue_decode'][0]   # Unreal Engine shaders, Oodle-compressed in the paks' shader code archives, decoded in the Mac host (decode_ue_shaders)
    if gfx == 'vulkan': say(f'Vulkan game ({src["graphics"][1]}): vk_shaders.py translates the shaders instead of the NVN shader chain')
    if gfx == 'gl': say(f'OpenGL game ({src["graphics"][1]}): gl_shaders.py translates the shaders instead of the NVN shader chain')
    if seen_shaders and gfx not in ('nvn', 'none'): raise BuildError(f'--seen-shaders is for NVN games: this one is {gfx}, whose shaders build whole in minutes')
    if gfx == 'nvn': check_metal(py, repo, env)   # before the captures and the shader split, which take minutes
    for on, k in ((glslc, 'glslc_capture'), (vkcap, 'vk_capture'), (glcap, 'gl_capture'), (uedec, 'ue_decode'), (gfx == 'nvn' and src['oodle_packs'][0], 'oodle_packs'), (gfx == 'nvn' and src['ue_legacy'][0], 'ue_legacy')):
        if on: say(src[k][1])
    PROG.add(glslc + vkcap + glcap + uedec + (gfx == 'nvn') + 2 * nvn_gl)
    aoc = stage_external_dlc(work, aoc_dir) if aoc_dir is not None else extract_aoc(nx, keys, repo, work, app, fam, logs, **({'nsz': nsz} if nsz is not None else {}))
    def finish_nsz():
        if nsz is not None and parent_nsz is None:
            nsz.close()
        if not dump and not existing:
            clean_legacy_nsp_dir(work, remove_partial=(parent_nsz is None))
    if parent_nsz is not None:
        if not dump and not existing: clean_legacy_nsp_dir(work, remove_partial=False)
    elif not provisional and not g.get('programs', ''):
        finish_nsz()
    dlc_roms = sorted(p for p in aoc.iterdir() if not p.name.startswith('._') and (p.is_dir() or p.suffix.lower() == '.img')) if aoc else []
    upgrade_stub, keep_base_shaders = stage_upgrade_split(game, app, dlc_roms)
    game_romfs = upgrade_stub or rfs.source(game)
    split_romfs = rfs.source(game) if keep_base_shaders else game_romfs   # Wonder's flattened image stays what the shader split reads (Effect, Lib and Layout archives from program 0)
    if provisional and upgrade_stub is not None:
        g = reconcile_provisional_marker(g, game_romfs)
    base = next((dirs[v] for v in versions if picks[v][1] is None), dirs[versions[0]])   # the folder the base game was extracted to alone
    # the app name comes from the packed version's control data, else the base's, and the bundle ID from the title ID; a setting / the command line overrides them
    edition = edition_control(work, app, fam, nsp_dir if dump == 'folder' else None, g=g) if getattr(args, 'in_programs', None) is None else None
    app_name = extracted_app_name(args.app_name, APP_NAME, game, base, g.get('name') if (dump or existing) else '', edition)   # a dump, NUP or existing build may have no NACP
    if not app_name and not (mac and not mac_pack):
        if existing: raise BuildError(f'no game name in {base / "control.nacp"} or the game profile: give --app-name')
        raise BuildError(f'no game name in the base extraction ({base / "control.nacp"}; an older extraction did not save it: delete extract/ and run again, or give --app-name)')
    bundle_id = args.bundle_id or BUNDLE_ID or saved_signing.get('PRODUCT_BUNDLE_IDENTIFIER') or f'org.nxnative.{app:016x}'
    team_id = args.team_id or TEAM_ID or env.get('DM_TEAM_ID') or saved_signing.get('DEVELOPMENT_TEAM') or '0000000000'
    if prepare_xcode:
        try: xcode_projects.check_bundle_id(workspace, project, bundle_id)
        except ValueError as e: raise BuildError(str(e)) from e
    app_version = app_version_of(game, None if nup else base, g, pkg_ver, nup_label, nup_base=fam['base'] if nup else None)
    if mac_pack and not out_file: out_ipa = out_home / f'{mac_app_name(app_name)}{"-provisional" if shadowed else ""}.app'
    icon_dirs = (*([edition] if edition else []), game, base)
    icon, stand_in = app_icon(user_icon, spare_icon, *icon_dirs)
    disposable_work = cleanable_build_folder(
        work, explicit_work=explicit_work, existing=existing, prepare_xcode=prepare_xcode,
        romfs_mode=romfs_mode, raw_input=raw_input, out_ipa=None if prepare_xcode else out_ipa,
    )
    if (not mac or mac_pack) and in_progs is None:   # an app is made, once: a program packed with the application's first (in_programs) is part of its app
        if stand_in: say(f'no game icon: the app takes the fallback icon {spare_icon} (--fallback-icon / FALLBACK_ICON)')
        if mac_pack and not icon:
            if out_ipa.is_dir():
                icon = kept_icon(out_ipa, work)
                if icon: say(f'no game icon: the app keeps the icon it has ({out_ipa.name})')
            if nup and not icon:
                icon = nxnative_icon(repo, work, env)
                if icon: say('no game icon: the NUP carries none; the app uses the NxNative icon')
        say_game(app, app_name, app_version or '1.0', bundle_id, None if prepare_xcode else out_ipa, icon, disposable_work)
    # the game language: Horizon gives the game one of the languages its control data lists (the packed version's, which an update may extend), so the one packed must be among them
    control = languages_control(game, base)
    have = nacp.languages(control)
    lang = game_language(want_lang, bool(lang_in), have)
    say(f'game language: {lang} ({dict(nacp.LANGUAGES)[lang]})' + (f', the game has no {want_lang}' if lang != want_lang else '')
        + (f'; the game\'s languages: {" ".join(have)}' if have else '; the control data lists no languages (not checked)') + (' (DM_LANG=<code> in the run command changes it)' if mac else ' (DM_LANG=<code> in the app\'s Documents/env.txt changes it)'))

    patched = work / f'patched_{pkg_ver}'
    g = rewrite(py, repo, game / 'ExeFS', patched, env, logs, g, provisional, romfs=game_romfs, dlc_roms=dlc_roms)
    chain_header(py, repo, env, logs)   # before any host is built
    if provisional or derived:   # (provisional) the heap check runs before any host boot (NRO capture, region check, shaders); both checks only change keys the host is built with, not the rewrite
        provisional_prep(py, repo, env, logs, g)
        if provisional and heapck and pg.heap_check_needed(game / 'ExeFS'):
            if apple_silicon(): PROG.add(1); g = heap_check(repo, game, patched, work, env, logs, g)
            else: say('no heap check: it boots the game in the Mac host, which needs a Mac with Apple silicon; the profile keeps its guessed heap keys')
    nro_dir = patched.with_name('nro_' + patched.name.removeprefix('patched_'))
    g = capture_nro(py, repo, game / 'ExeFS', patched, nro_dir, env, logs, g, provisional, romfs=game_romfs, aoc=aoc, dlc_roms=dlc_roms)
    if exefs_spec and getattr(args, 'in_programs', None) is None and not g.get('programs', ''):
        warn_unmatched_exefs_patches(exefs_spec, [patched], [game / 'ExeFS'])
    ios_variant = prepare_acnh_ios_variant(work, pkg_ver, game, patched, speedfix, env) if speedfix is not None else None
    if nd := captured_nros(patched): env = dict(env, DM_NRO_DIR=str(nd))
    if (provisional or derived) and HEAP_CHECK and not args.no_heap_check and pg.has_va(game / 'ExeFS') and not region_checked(g, patched, mac) and apple_silicon():   # where its address regions reach (a derived build too: the registered builds' cuts do not reach it)
        PROG.add(1); g = region_check(repo, game, patched, work, env, logs, g, mac, aoc=aoc)
    observed_glslc = capture_glslc(repo, {v: dirs[v] for v in sv}, pkg_ver, patched, work, env, logs, g,
                                   capture_gl=bool((provisional or derived) and not gl_want)) if glslc else None
    if glslc and not nvn_gl and (provisional or derived):
        gl_want = capture_wanted(g, 'gl')
        if gl_want or glslc_log_saw_gl_shaders(logs / 'glslc_capture.log'):
            nvn_gl = True
            PROG.add(2)
    dlc_uedec = not uedec and gfx == 'nvn' and _dlc_has_ue_archives(dlc_roms, game / 'ExeFS/main', repo)
    if dlc_uedec: PROG.add(1)
    if uedec or dlc_uedec:
        decode_ue_shaders(repo, {v: dirs[v] for v in sv} if uedec else {}, pkg_ver, patched, work, env, logs, g,
                          dlc_roms=dlc_roms, main_nso=game / 'ExeFS/main', base_romfs=rfs.source(dirs[pkg_ver]))
        if dlc_roms and (work / 'aoc_ue_shaders').is_dir():
            env = dict(env, DM_AOC_UE_SHADERS=str(work / 'aoc_ue_shaders'))
    sh = work / 'shader'
    overlay_mods = exefs_patch.split_dirs(overlay_spec)
    if gfx == 'none':
        ios = sh
        say('shaderless program: no game shader library')
    elif gfx == 'vulkan':   # the packed version's merged RomFS holds the SPIR-V files the game loads; a capture holds those it generates. A damaged copy (ALLOW_DAMAGED) is keyed by its files' times, as split_shaders keys it
        cap = capture_shaders(repo, game, patched, work, env, logs, g, 'vk') if vkcap else None
        ios = build_vk_shaders(py, repo, [rfs.source(game), game / 'ExeFS/main'] + ([cap] if cap else []), sh, env, logs, g, mac=mac, provisional=bool(provisional or derived or ALLOW_DAMAGED), dlc_roms=dlc_roms, mods=overlay_mods)
    elif gfx == 'gl':   # the GLSL sources in the packed version's archives and in its main (the game compiles them at run time; the host finds each by the hash of its text), and a capture of those it puts together
        cap = capture_shaders(repo, game, patched, work, env, logs, g, 'gl') if glcap else None
        roots = [rfs.source(game), game / 'ExeFS/main'] + ([cap] if cap else [])
        fixed, prov = src['gl_fixed'][0], bool(provisional or derived or ALLOW_DAMAGED)
        gl_mods = () if fixed else overlay_mods
        try:
            ios = build_gl_shaders(py, repo, roots, sh, env, logs, g, mac=mac, provisional=prov, fixed=fixed, dlc_roms=dlc_roms, mods=gl_mods)
        except BuildError:
            if cap or fixed or not apple_silicon(): raise
            say('offline GLSL files did not translate standalone: capturing run-time GL shaders on the Mac')
            PROG.add(1)
            cap = capture_shaders(repo, game, patched, work, env, logs, g, 'gl')
            ios = build_gl_shaders(py, repo, roots + [cap], sh, env, logs, g, mac=mac, provisional=prov, fixed=fixed, dlc_roms=dlc_roms, mods=gl_mods)
        else:
            if not cap and not fixed and apple_silicon() and gl_table_only_main(ios / 'gl/gl_shaders.tsv'):
                say('only embedded main shaders translated offline (no RomFS GLSL translated standalone): capturing run-time GL shaders on the Mac')
                PROG.add(1)
                cap = capture_shaders(repo, game, patched, work, env, logs, g, 'gl')
                ios = build_gl_shaders(py, repo, roots + [cap], sh, env, logs, g, mac=mac, provisional=prov, fixed=fixed, dlc_roms=dlc_roms, mods=gl_mods)
    else:
        # Decoder-backed archives (Trinity, PKZ, GFPAK, UE3, Frostbite, TT Games DAT, Anvil / Scimitar .forge, legacy Unreal paks):
        # the split decodes them with the packed version's own decoder (Oodle, LZ5), in the Mac host built for the profile.
        # Check DLC roots too when the program's own RomFS had none (The Ezio Collection's Brotherhood and Revelations keep their .forge files in DLC).
        needs_oodle = src['oodle_packs'][0] or src['ue_legacy'][0]
        if not needs_oodle and dlc_roms:
            dlc_src = dlc_decoder_sources(repo, work, game, dlc_roms)
            for k in ('oodle_packs', 'ue_legacy'):
                if dlc_src[k][0]:
                    say(f'DLC: {dlc_src[k][1]}')
                    needs_oodle = True
        oodle = (lambda: {'DM_OODLE_HOST': str(build_mac_host(repo, work / 'tools/dmhost', env, logs, g)), 'DM_OODLE_MODULES': str(patched)}) if needs_oodle else None
        own = bool(provisional or derived)   # the shader tables come from this build's split (the profile's are checked otherwise)
        write_tables = own
        if not own and not g.table('shader_map.tsv').is_file():
            # Registered profile with no committed shader tables: materialize a shader-only working profile in <work>/profile/<id>
            # while keeping derived=False so registered build status and strict unreadable-file checks remain in effect.
            pdir = Path(os.path.expanduser(args.profile_out or PROFILE_OUT)).resolve() if (args.profile_out or PROFILE_OUT) else work / 'profile'
            derive_profile(g, pdir / g.id, pkg_ver, game, g.words('modules'), app, shader_only=True)
            games_dir_first(env, pdir)
            os.environ['DM_GAMES_FIRST'] = env['DM_GAMES_FIRST'] = '1'
            g = gamemod.load(g.id)
            write_tables = True
        def derive_shader_tables(reason):   # called only after the optional-content or additive-compute comparison passed
            nonlocal g, derived
            assert g is not None
            derived = reason
            pdir = Path(os.path.expanduser(args.profile_out or PROFILE_OUT)).resolve() if (args.profile_out or PROFILE_OUT) else work / 'profile'
            derive_profile(g, pdir / g.id, pkg_ver, game, g.words('modules'), app, shader_only=True)
            games_dir_first(env, pdir)
            os.environ['DM_GAMES_FIRST'] = env['DM_GAMES_FIRST'] = '1'
            g = gamemod.load(g.id)
            say(f'{derived}: using a shader-only derived profile at {g.dir}; registered module fixes are preserved')
            return g
        derive_dlc = (lambda: derive_shader_tables('the optional shader content differs from the registered tables (DLC, mods or gameplay captures)')) if not write_tables else None
        derive_compute = (lambda: derive_shader_tables('the reader decoded additional compute kernels from this registered build')) if not write_tables else None
        pkey = split_shaders(py, repo, [split_romfs if v == pkg_ver else rfs.source(dirs[v]) for v in sv], [dirs[v] / 'ExeFS/main' for v in sv], sh / 'pkg', env, logs, g, own, oodle, dlc_roms, derive_dlc, derive_compute, glslc_play=play, write_tables=write_tables, mods=overlay_mods, modules=patched)
        if observed_glslc is not None: check_glslc_coverage(observed_glslc, g)
        seen = seen_keys(g, sh, seen_logs(work, app), seen_lists(work, app)) if seen_shaders else None
        ios = build_shaders(py, repo, sh, xlate, env, logs, g, pkey, mac, seen, None if mac else ios_wants_pulling(g, ios_gpus(gpu_opt), prepare_xcode, env))
        if nvn_gl:
            mac_out = ios if mac else sh / 'cache'
            # The generated list can outlive its capture folder. Reaching the listed stages can still need the default button presses.
            cap = capture_shaders(repo, game, patched, work, env, logs, g, 'gl', msl=mac_out, aoc=aoc,
                                  default_keys=GLSLC_KEYS if own else '')
            if own and not gl_want:
                if not record_gl_capture(g, cap, 'at run time'):
                    raise BuildError(f'captured only empty GLSL shaders in {cap}')
            build_gl_shaders(py, repo, [cap], sh, env, logs, g, mac=mac, mac_out=mac_out)
    motion = MOTION if args.motion is None else args.motion
    jit = uses_jit(game / 'ExeFS')
    if jit and not mac and not mac_pack: capture_jit(py, repo, game, patched, work, env, logs, g)   # the iPhone runs no code made at run time: it serves the plugin's output from an image
    env_file = build_env_file(work, args.env_file or DM_ENV_FILE, motion)
    def make_trinity_overlay(source, overlay):
        assert oodle is not None
        log = logs / 'trinity_steps.log'
        if run([py, repo / 'dm/gfx/tools/trinity_steps.py', source, overlay], log, env=dict(env, **oodle()), fatal=False):
            raise ValueError(f'could not prepare the Trinity movement script (see {log})')
    trinity_overlay = make_trinity_overlay if gfx == 'nvn' and oodle and trinity_refresh_matched(patched) else None
    romfs = packed_romfs(repo, game, app, trinity_overlay=trinity_overlay, source=game_romfs)
    if not motion: say('motion (gyro): off, DM_MOTION=0 is built in (on the iPhone, DM_MOTION=1 in the app\'s Documents/env.txt turns it back on)')
    discovered = {}
    if provisional and not PROGRAM_INDEX and getattr(args, 'in_programs', None) is None and not g.get('programs', ''):
        b, u = picks[pkg_ver]
        discovered = discover_sibling_programs(fam, app, b, u, nx, keys, logs / f'programs_list_{pkg_ver}.log', env,
                                               **({'repo': repo, 'cache_dir': game, 'nsz': nsz} if nsz is not None else {}))
        if discovered:
            say('multi-program application: discovered sibling program(s) ' + ', '.join(f'{i} ({d["tid"]:016X})' for i, d in discovered.items()))
    if mac_pack:   # a Mac app: the other programs (so their profiles are finalized), then the combined Mac host, then the app
        if getattr(args, 'in_programs', None) is not None:   # a program of the game: the app its first program's build packs takes these
            rmtree(work / 'tmp'); return {'tid': app, 'profile': g.id, 'profile_dir': g.dir.parent, 'patched': patched, 'romfs': romfs, 'msl': mac_shader_library(repo, ios, gfx), 'tables': g.table('shader_map.tsv').parent, 'html': game / 'html', 'gfx': gfx}
        programs = other_programs(args, g, provisional=provisional, discovered=discovered, app=app, base_version=fam.get('base_version', 0), parent_romfs=romfs, fam=fam, nsp_dir=nsp_dir, nsz=nsz)
        finish_nsz()
        if exefs_spec and g.get('programs', ''):
            warn_unmatched_exefs_patches(exefs_spec, [patched] + [r['patched'] for r in programs.values()], [game / 'ExeFS'])
        g = finalize_provisional_programs(g, programs, provisional)
        merge_games_dir(env, [r.get('profile_dir') for r in programs.values()])
        host, font = mac_host(py, repo, work, env, logs, g)
        if not icon: say(f'no game icon: the {"NUP" if nup else "existing build" if existing else "dump"} carries none; the app\'s icon will be blank; --icon / ICON or --fallback-icon / FALLBACK_ICON gives it one' if (dump or existing) else '[RED] no game icon in the extraction (an older extraction did not save it: delete extract/ and run again); the app\'s icon will be blank')
        prebake = PREBAKE if args.prebake is None else args.prebake
        mac_app(py, repo, out_ipa, app, work, game, patched, host, font, ios, aoc, gfx, lang, g, app_name, app_version, bundle_id, icon, args.mac_sign or MAC_SIGN, env, logs, env_file,
                gpu_opt, programs, control, prebake, runtime_python=runtime_python, romfs=romfs, romfs_overlay=overlay_spec)
        if (out_ipa / 'Contents/MacOS/dmhost').is_file():
            save_last_build(
                app, raw_input, keys=keys, work_dir_path=explicit_work, build_root_path=root,
                build_folder=disposable_work,
                aoc_dir=aoc_dir, icon_path=user_icon, fallback_icon_path=spare_icon,
                app_name=args.app_name or APP_NAME, bundle_id=args.bundle_id or BUNDLE_ID,
                package_version=requested, title_id=want, language=lang_in,
                exefs_patches=exefs_spec, romfs_overlay=overlay_spec, seen_shaders=seen_shaders, prebake=prebake, motion=motion,
                keep_extracted=KEEP_EXTRACTED if args.keep_extracted is None else args.keep_extracted,
                allow_damaged=ALLOW_DAMAGED, allow_other_metal=ALLOW_OTHER_METAL,
                allow_shader_regressions=ALLOW_SHADER_REGRESSIONS, program=explicit_program,
            )
        rmtree(work / 'tmp')
        say(f'done: {out_ipa} ({tree_size(out_ipa)[1] / 2**30:.1f} GB); '
            f'open it from Finder. Its save is in ~/Library/Application Support/nxnative/{app:016X}/, its log in ~/Library/Logs/nxnative/{app:016X}.log')
        if seen_shaders: say('a partial shader library: where a shader is missing, the log says so in red and the draw goes without it. Run this script again with --seen-shaders to add what the log names, or without it for the whole map')
        report_profile_status(g, reg, pkg_ver, derived, provisional, 'Mac app', patched)
        return
    if mac:   # a Mac-only build ends with the Mac host and the command that runs the game
        nvn_runtime = (py, repo / 'dm/gfx/tools/dmsh_live.py') if use_nvn_runtime and gfx == 'nvn' else None
        if getattr(args, 'in_programs', None) is not None:   # a program packed with the application's first: finalized here, run command built after the combined host
            rmtree(work / 'tmp')
            return {'tid': app, 'profile': g.id, 'profile_dir': g.dir.parent, 'work': work, 'game': game, 'patched': patched, 'msl': ios, 'aoc': aoc, 'gfx': gfx, 'lang': lang,
                    'env': dict(env), 'logs': logs, 'g': g, 'env_file': env_file, 'partial': seen_shaders and gfx == 'nvn', 'jit': jit, 'nvn_runtime': nvn_runtime, 'romfs': romfs}
        child_runs = {} if PROGRAM_INDEX else other_programs(args, g, provisional=provisional, discovered=discovered, app=app, base_version=fam.get('base_version', 0), parent_romfs=romfs, fam=fam, nsp_dir=nsp_dir, nsz=nsz)
        finish_nsz()
        if exefs_spec and g.get('programs', ''):
            warn_unmatched_exefs_patches(exefs_spec, [patched] + [r['patched'] for r in child_runs.values()], [game / 'ExeFS'])
        g = finalize_provisional_programs(g, child_runs, provisional)
        merge_games_dir(env, [r.get('profile_dir') for r in child_runs.values()])
        host, font = mac_host(py, repo, work, env, logs, g)
        parts = {'font': font}
        cmd = mac_run(work, game, patched, host, font, ios, aoc, gfx, lang, env, logs, g, env_file, partial=seen_shaders and gfx == 'nvn', parts=parts, jit=jit, nvn_runtime=nvn_runtime, romfs=romfs, romfs_overlay=overlay_spec)
        rmtree(work / 'tmp')
        child_parts = {}
        for n, r in sorted(child_runs.items()):
            cp = {'font': font}
            mac_run(r['work'], r['game'], r['patched'], host, font, r['msl'], r['aoc'], r['gfx'], r['lang'], r['env'], r['logs'], r['g'], r['env_file'],
                    partial=r['partial'], parts=cp, jit=r['jit'], nvn_runtime=r['nvn_runtime'], romfs=r['romfs'], program_index=n)
            child_parts[n] = cp
        programs = write_mac_programs(parts, child_parts)
        if programs: cmd = cmd.replace(' && ', f' && DM_PROGRAMS={shlex.quote(str(programs))} ', 1)
        say(f'done: the game runs on the Mac with this command (its save in {work / "run/save"}, kept from run to run; DM_WINDOW=1 opens a window, DM_AUDIO=1 plays sound):')
        PROG.say(cmd)
        if seen_shaders: say(f'a partial shader library: where a shader is missing, the log says so in red and the draw goes without it. Run this script again with --seen-shaders to add what {work / "run/host.log"} names, or without it for the whole map')
        report_profile_status(g, reg, pkg_ver, derived, provisional, 'Mac build', patched)
        return

    if getattr(args, 'in_programs', None) is not None:   # a program of the game: the app its first program's build packs takes these
        rmtree(work / 'tmp'); return {'tid': app, 'profile': g.id, 'profile_dir': g.dir.parent, 'row': (PROGRAM_INDEX, g.id, patched, romfs, ios, gfx), 'ex': ex, 'keep': keep}
    programs = other_programs(args, g, provisional=provisional, discovered=discovered, app=app, base_version=fam.get('base_version', 0), parent_romfs=romfs, fam=fam, nsp_dir=nsp_dir, nsz=nsz)
    finish_nsz()
    if exefs_spec and g.get('programs', ''):
        warn_unmatched_exefs_patches(exefs_spec, [patched] + [r['row'][2] for r in programs.values()], [game / 'ExeFS'])
    g = finalize_provisional_programs(g, programs, provisional)
    merge_games_dir(env, [r.get('profile_dir') for r in programs.values()])
    if programs and romfs_mode == 'separate': raise BuildError('a game of several programs keeps its files in the app (ROMFS / --romfs bundle): Documents holds one RomFS image, one program\'s')
    if not prepare_xcode and free_gb(out_ipa.parent) < 5: raise BuildError(f'less than 5 GB free on the volume of {out_ipa.parent}')
    say('preparing the Xcode project' if prepare_xcode else f'building the IPA → {out_ipa}')
    ipa_work = work / ('ipa-speedfix' if ios_variant else 'ipa')
    ipa_env = dict(env, GAME=g.id, W=str(ipa_work), PATCHED=str(patched), ROMFS=str(romfs), MSL_IOS=str(ios), GFXAPI=gfx, DM_PYTHON=py, DM_DISPLAY_NAME=app_name, DM_BUNDLE_ID=bundle_id, AOC=str(aoc or ''), DM_XCODE_DERIVED_DATA=str(work / 'xcode-derived-data'), DM_TEAM_ID=team_id, DM_LANG=lang, CONTROL=str(control))
    if ios_variant:
        ipa_env.update(DM_IOS_VARIANT=str(ios_variant), PATCHED=str(ios_variant / 'patched'))
    if overlay_spec: ipa_env['DM_IOS_ROMFS_OVERLAY'] = overlay_spec   # build_ipa.sh packs them as <App>/mods/<NNN>, which main.m layers over the RomFS
    else: ipa_env.pop('DM_IOS_ROMFS_OVERLAY', None)
    ipa_env.pop('FONT_PY', None)
    if prepare_xcode: ipa_env['DM_XCODE_PROJECT_DIR'] = str(project.parent)
    separate = romfs_mode == 'separate'
    if separate: ipa_env['DM_COPY_ROMFS'] = 'NO'; say('game files: separate (DM_COPY_ROMFS=NO), left out of the app; the image stays at ' + str(romfs))
    if shader_files: ipa_env['DM_SHADER_FILES'] = '1'; say('shader library: its separate files (DM_SHADER_FILES=1), for install tools that cannot copy a large file')
    if app_version: ipa_env['DM_APP_VERSION'] = app_version
    if icon: ipa_env['DM_ICON'] = str(icon); say(f'app icon: {icon}')   # app icon (found above)
    else: say(f'no game icon: the {"NUP" if nup else "existing build" if existing else "dump"} carries none; the home-screen icon will be blank; --icon / ICON or --fallback-icon / FALLBACK_ICON gives it one' if (dump or existing) else '[RED] no game icon in the extraction (an older extraction did not save it: delete extract/ and run again); the home-screen icon will be blank')
    if env_file: ipa_env['DM_ENV_FILE'] = str(Path(os.path.expanduser(env_file)).resolve())
    show_fps = SHOW_FPS if args.show_fps is None else args.show_fps
    ipa_env['DM_SHOW_FPS'] = '1' if show_fps else '0'
    gpus = ios_gpus(gpu_opt)
    ipa_env['DM_PSO_GPUS'] = gpus
    if gfx == 'nvn':
        ios_min = ipa_env.get('DM_PSO_IOS_MIN', '').strip()
        os_note = f', target iOS {ios_min}' if ios_min else ', target iOS SDK major (set DM_PSO_IOS_MIN=<major>.0 for another iOS/iPadOS major version)'
        say(f'pipeline archive: {"none, the device builds the bases on its first start (--gpu g18p builds one)" if gpus == "none" else gpus + f" (made on this Mac with metal-tt{os_note}; omit --gpu or pass --gpu none to leave it out)"}')
    if show_fps: say('frame-rate counter: on (DM_SHOW_FPS=0 in the app\'s Documents/env.txt turns it off)')
    if programs:   # one app holding every program of the game (build_ipa.sh PROGRAMS_TSV)
        tsv = work / 'ipa_programs.tsv'; ipa_env['PROGRAMS_TSV'] = str(tsv)
        rows = [(0, g.id, patched, romfs, ios, gfx)] + [programs[n]['row'] for n in sorted(programs)]
        tsv.write_text('# program\tprofile\trewritten modules\tRomFS\tiOS shaders\tgraphics API (build_ipa.sh PROGRAMS_TSV)\n' + ''.join('\t'.join(map(str, r)) + '\n' for r in rows))
        say(f'one app holding programs {", ".join(str(r[0]) for r in rows)}')
    if prepare_xcode:
        PROG.stage('prepare Xcode')
        ipa_env['DM_RESOURCE_AOC_CHECKSUM'] = 'YES' if aoc_dir is not None else 'NO'
        run(['bash', repo / 'dm/ios/tools/build_ipa.sh', '--prepare-xcode'], logs / 'prepare_xcode.log', env=ipa_env)
        try: xcode_projects.register_project(workspace, project, app_name, workspace.with_name(workspace.stem + '-derived-data'))
        except ValueError as e: raise BuildError(str(e)) from e
        PROG.end()
        rmtree(work / 'tmp')
        say(f'ready: {workspace}')
        say(f'game project: {project}')
        say(f'Xcode derived data: {work / "xcode-derived-data"}')
        if separate: say_push_romfs(romfs, bundle_id)
        say('choose the game scheme in Xcode, select your Team and iPhone or iPad, then Run (Release)')
        report_profile_status(g, reg, pkg_ver, derived, provisional, 'Xcode project', patched)
        return
    watch = IpaWatch(repo, ipa_work, out_ipa)
    PROG.stage('app build', poll=watch.poll, step='starting')   # build_ipa.sh's "pack IPA" line starts the stage "IPA pack"
    xcode_data = ipa_work / 'build/ios/pkg/dd'   # one file between builds (tree_tar.py); the app in it goes into the IPA, so it is packed after
    tree_tar.unpack(xcode_data, say)
    run(['bash', repo / 'dm/ios/tools/build_ipa.sh', out_ipa], logs / 'build_ipa.log', env=ipa_env, on_line=watch.line)
    if not out_ipa.is_file(): raise BuildError(f'no IPA at {out_ipa}')
    if xcode_data.is_dir():
        PROG.watch(None)
        PROG.set(step='packing Xcode derived data')
    tree_tar.pack(xcode_data, say)
    PROG.end(f'{out_ipa.name}, {amount(out_ipa.stat().st_size, "B")}')
    rmtree(work / 'tmp')
    if not keep and not existing:
        for d in [ex] + [r['ex'] for r in programs.values()]: say(f'deleting the extracted game files: {d}'); rmtree(d)
    say(f'done: {out_ipa} ({out_ipa.stat().st_size / 2**30:.1f} GB)')
    if separate: say_push_romfs(romfs, bundle_id)
    report_profile_status(g, reg, pkg_ver, derived, provisional, patched=patched)


NSP_FOLDER = None   # main's: the folder whose work folders cli tidies after a build that succeeded


class Stopped(BaseException):   # a SIGTERM or SIGHUP, raised by cli's handler: not an Exception, so no `except Exception` on the way keeps it from cli
    def __init__(self, sig=signal.SIGTERM): super().__init__(sig); self.sig = sig


def _sigterm(sig, frame): raise Stopped(sig)


STOPS = (signal.SIGTERM, signal.SIGHUP)   # the signals cli turns into Stopped


def cli(argv):   # returns the exit code: 0 done, 1 error, 130 interrupted, 143 stopped by SIGTERM, 129 by SIGHUP
    # main points DM_GAMES_DIR (and DM_GAMES_FIRST) at this run's provisional or derived profile for its tools. Spyder runs the next F5 in the same process, where the game lookup
    # (game.py by_title) then found that profile and took it for a registered one: ASTRAL CHAIN's second run skipped every provisional step and stopped with no dmsh_chain.h
    environ = dict(os.environ)
    # A SIGTERM (a front end's cancel) ends the build as an interrupt does: the running tool's process group stopped (run), the stage line ended, exit code 143. So does a SIGHUP
    # (the terminal closed): the shell sends it to its job, which the tool's group, a session of its own (proc_group), is not in, and its default action ended this script
    # with no cleanup and left the tool running. The handlers are cli's only while it runs, and in the main thread only (Python's rule): Spyder's kernel, which runs the next
    # F5 in the same process, gets its own back
    main_thread = threading.current_thread() is threading.main_thread()
    saved = {s: signal.signal(s, _sigterm) for s in STOPS} if main_thread else {}
    global BUILD_STARTED
    BUILD_STARTED = obsolete_stamp(); BUILD_FOLDERS.clear()
    try:
        main(parse_args(argv))
        for w in sorted(BUILD_FOLDERS): empty_obsolete(w)
        if NSP_FOLDER:   # a developer's work folder, which a player's NSP folder does not have (tree_tar.py)
            for w in NSP_FOLDER.glob('*-work'):
                if re.fullmatch(r'[0-9A-Fa-f]{16}-work', w.name): tree_tar.pack_quiet(w, say)
    except (BuildError, nso.Error, pack_nup.Error) as e:   # a damaged module, read in this process (the survey, the heap and region checks), or a NUP's version it cannot pack (no RomFS, read for the disk check before extraction) stops the build the same way
        PROG.close(ok=False); PROG.say(f'[RED] {e}'); return 1
    except KeyboardInterrupt:
        PROG.close(ok=False); PROG.say('[RED] interrupted'); return 130
    except Stopped as e:
        PROG.close(ok=False); PROG.say(f'[RED] stopped ({signal.Signals(e.sig).name})'); return 128 + int(e.sig)
    except Exception as e:   # an unexpected error: end the stage line before the traceback (which goes to stderr; json mode also sends the error as a message)
        PROG.close(ok=False)
        if PROG.mode == 'json': PROG.say(f'[RED] {type(e).__name__}: {e}')
        raise
    finally:
        for s, h in saved.items(): signal.signal(s, signal.SIG_DFL if h is None else h)   # first: a SIGTERM or SIGHUP in this cleanup is the caller's again (None: one not set from Python)
        PROG.close(ok=False)   # stop the ticker
        for k in os.environ.keys() - environ.keys(): del os.environ[k]
        os.environ.update(environ)
    return 0


if __name__ == '__main__':
    code = cli(sys.argv[1:])
    if not in_ipython(): sys.exit(code)   # give an exit code in a terminal; do not exit in Spyder (keeps the console clean)
