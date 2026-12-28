#!/usr/bin/env python3
# Pack a self-contained, double-clickable Mac app of a game (the NSP script's --platform mac-app): the launcher (dm/mac/launcher.c, linked here with its settings window,
# dm/mac/Launcher.swift, and the iOS launcher's model and rows) as CFBundleExecutable, the Mac host beside it,
# and in Contents/Resources and Contents/PlugIns what the IPA carries (dm/ios/tools/build_ipa.sh): romfs.img (the RomFS image), control.nacp (the game's control data, handed to the host as DM_CONTROL_NACP), msl/<b-chain.img | vk | gl> (the Mac shader libraries, named as in the IPA),
# aoc/<index>/ (DLC), pso/ (an NVN game's pipeline archive made offline for this Mac's GPU, dm/gfx/tools/pso_offline.py: the launcher hands it to the host as DM_PSO_BUNDLE),
# and dm/ (the rewritten modules and their rewriter tables, nro.tsv, the profile's shader_map.tsv / pso_manifest.tsv / c1_full.tsv / cb_extent.tsv / shader_pairs.tsv / pso_pairs.tsv, font/, env.txt,
# launcher.json: the game's launcher settings, dm/games/settings.py, which the settings window and Mac front ends show),
# plus AppIcon.icns from the game's icon (sips, iconutil) and the Info.plist keys the launcher reads (DMTitleID, DMRomfsMarker, DMLanguage).
# romfs.img, msl, aoc, pso and romfs_programs sit directly in signed data bundles under Contents/PlugIns (see Data bundles below), with no symlinks in Contents/Resources, so a pack that changes only the host signs in a second and apps stay intact on SMB shares.
# The large folders are APFS clones (cp -c) when the app is on the same APFS volume as the build, so they take no space; plain copies otherwise.
# Signing: the new data bundles, the inner host, then the bundle (codesign --force --sign <identity>; '-' = ad-hoc), without the hardened runtime: the host maps the game's code executable, which the hardened
# runtime refuses without entitlements, and so the app cannot be notarized. The bundle is stripped of its "._name" files first: on exFAT (an external drive for the build or the app) every
# file's extended attributes live in such a file beside it, and codesign reads each one as a code object that is not signed, which fails the whole bundle.
# Usage: pack_app.py <out.app> --host <dmhost> --patched <dir> --romfs <image or dir> --msl <dir> --tables <profile dir> --font <dir> --title-id <id> --name <name> [options]
#   Reuses <out.app> while <out.app>.key matches, and otherwise each of its data bundles that still matches; writes <out.app>.partial and swaps it in at the end. Prints "step: ..." and "app: <path>[, reused (inputs unchanged)]".
#   A pack that fails leaves no <out.app>.key; the last one is then <out.app>.key.replaced, from which the next pack takes the data bundles of the app still in place.
#   --key <file> keeps that record elsewhere (the NSP script: in the build folder, so the apps' folder holds only apps); a record beside the app from before moves there.
import argparse, concurrent.futures, contextlib, ctypes, errno, hashlib, json, os, plistlib, re, shutil, stat, subprocess, sys, tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / 'tools'))
import nso_syms
import romfs as rfs
import shader_lib
import vol_space   # the space a build may write, with what APFS frees on demand
MODULE_FILES = ('*.bin', '*.tr.idx', '*.fixups.tsv', '*.gates.tsv', '*.cuts.tsv', '*.obs.tsv', '*.changed.tsv', '*.exefs.tsv', 'nro.tsv')   # what the host reads from the module folder: ARM64 (*.patched.bin + tables; build_ipa.sh copies the same tables but changed.tsv: the iPhone's cheats never write code) or ARM32 (*.bin, *.tr.bin, *.tr.idx, *.fixups.tsv)
ARM32_MODULE_EXTS = ('bin', 'tr.bin', 'tr.idx', 'fixups.tsv')   # arm32_xlate outputs required by loader.c map_image32
MSL_FILES = ('*.metallib', '*.json', '*.tsv')   # what the host reads from msl/ (not the Mac build's .metal sources or _b_build.json); an NVN game's b-<chain> goes in as one file of them (shader_lib.py)
# read beside DM_NVN_SHMAP; any of them may be absent (a Vulkan or GL game has no c1_full.tsv). The shader pairs are the pipeline prebuild's (nvn_mtl.m pso_prebuild): without them the
# app makes no pulling bases, a hybrid draw has no stand-in and a new pipeline compiles on the submit thread (build_ipa.sh copies them into the IPA the same way)
TABLES = ('shader_map.tsv', 'c1_full.tsv', 'cb_extent.tsv', 'shader_pairs.tsv', 'pso_pairs.tsv')
MANIFEST_TABLES = ('pso_manifest.tsv.gz', 'pso_manifest.tsv')   # prefer the compressed seed list when both exist
RUNTIME_TABLES = ('game.tsv', 'shader_facts.tsv', 'bf_want.tsv')
PSO_FILES = ('*.mtl4a', '*.keys', 'prebuilt.tsv', 'rest_pairs.tsv', 'archive.tsv', 'prewarm.tsv')   # what the app takes of pso_offline.py's output folder
EXE = 'nxnative'   # the launcher's file name (Contents/MacOS/nxnative)
ICON_SIZES = (16, 32, 128, 256, 512)
DETRITUS = ('.DS_Store',)   # Finder leftovers beside the AppleDouble "._name" files, see detritus() and strip_detritus()


def step(msg): print(f'step: {msg}', flush=True)


def detritus(name):   # a volume without native extended attributes (exFAT, an external drive) keeps each file's attributes in a "._name" file beside it: not an input, and not something the bundle may carry
    return name.startswith('._') or name in DETRITUS


def run(cmd):
    r = subprocess.run([str(c) for c in cmd], capture_output=True, text=True)
    if r.returncode: raise SystemExit(f'{Path(str(cmd[0])).name} failed ({r.returncode}): {(r.stderr or r.stdout).strip()[-1500:]}')
    return r.stdout


def first_file(d):
    for root, _, files in os.walk(d):
        if files: return Path(root) / files[0]
    return None


def can_clone(src, dst_dir):   # whether src (a file such as a RomFS image, or a folder's first file) can be cloned into dst_dir (the same APFS volume)
    f = src if src.is_file() else first_file(src)   # os.walk of a file yields nothing
    if f is None: return False
    t = dst_dir / '.clone_test'
    try:
        if t.exists(): t.unlink()
        return ctypes.CDLL(None, use_errno=True).clonefile(str(f).encode(), str(t).encode(), 0) == 0
    finally:
        if t.exists(): t.unlink()


def tree_bytes(d):
    if d.is_file(): return d.stat().st_size
    return sum((Path(r) / f).stat().st_size for r, _, fs in os.walk(d) for f in fs)


def copy(srcs, dst, clone):   # cp -R of each source to dst (a new path for one folder, an existing folder for files); -c clones, -X keeps a copy's extended attributes out of the app (cp rejects -c -X together)
    cmd = ['/bin/cp', '-R'] + (['-c'] if clone else ['-X'])
    pointer = ctypes.sizeof(ctypes.c_void_p)
    def arg_bytes(p): return len(os.fsencode(p)) + 1 + pointer
    # exec's limit includes encoded strings, NULs and argv/envp pointers. Reserve 2 KiB for alignment and platform overhead (as POSIX xargs does).
    env_bytes = sum(arg_bytes(f'{k}={v}') for k, v in os.environ.items()) + pointer
    budget = os.sysconf('SC_ARG_MAX') - env_bytes - sum(arg_bytes(p) for p in cmd + [dst]) - pointer - 2048
    batch, used = [], 0
    for src in srcs:
        size = arg_bytes(src)
        if size > budget: raise SystemExit(f'copy arguments exceed ARG_MAX for {src}')
        if batch and used + size > budget:
            run(cmd + batch + [dst]); batch, used = [], 0
        batch.append(src); used += size
    if batch: run(cmd + batch + [dst])


def min_os(host):   # the host's deployment target (LC_BUILD_VERSION minos): the launcher is built for the same and Info.plist says it
    m = re.search(r'cmd LC_BUILD_VERSION.*?minos (\S+)', run(['otool', '-l', host]), re.S)
    return m.group(1) if m else '14.0'


def launcher_sources():   # units the launcher compiles, and the headers those units include from this tree. The reuse key takes this list, so a header cannot drop out of it while the link still uses the unit
    host = HERE.parent / 'host'
    return [HERE / 'launcher.c', host / 'romfs_image.h', host / 'input_map.h', host / 'dm_input.h', host / 'save_sync.c', host / 'save_sync.h', host / 'save_sync_apple.m',
            host / 'hle_account_users.c', host / 'account_users.h',
            host / 'session_events.c', host / 'session_events.h', host / 'lan_discovery.m', host / 'dm_lan_peers.h', host / 'net_socket.h']


def swift_sources():
    return [HERE / n for n in ('Launcher.swift','LauncherSettings.swift','LauncherRow.swift','SaveSyncReport.swift')]


def build_launcher(out, minos, clang, swiftc, sdk):   # launcher.c's main, the host's cloud-save / session-event code and LAN discovery, linked by swiftc with the settings window (no Swift main: -parse-as-library)
    units = [src for src in launcher_sources() if src.suffix in ('.c', '.m')]
    with tempfile.TemporaryDirectory(dir=out.parents[3]) as t:
        objs = [Path(t) / f'{src.stem}.o' for src in units]
        for obj, src in zip(objs, units):
            extra = ['-fobjc-arc'] if src.suffix == '.m' else []
            run([clang, '-isysroot', sdk, '-arch', 'arm64', f'-mmacosx-version-min={minos}', '-O2', '-Wall', *extra, '-I', HERE.parent / 'host', '-c', '-o', obj, src])
        run([swiftc, '-sdk', sdk, '-target', f'arm64-apple-macos{minos}', '-O', '-swift-version', '5', '-parse-as-library', '-module-cache-path', Path(t) / 'module-cache',
             '-o', out, *swift_sources(), *objs, '-framework', 'CoreFoundation', '-framework', 'Foundation', '-framework', 'AppKit', '-framework', 'SwiftUI', '-framework', 'AVFAudio', '-framework', 'CoreAudio', '-framework', 'Network'])


def icon_png(jpg, png, *ops, src=None):
    """A step of the app icon, by sips: the icon, or src (an earlier step's PNG), as a PNG after ops (-c h w crops to the centre, -z h w scales). An icon it cannot convert
    stops the pack naming that icon, with sips' first message line. sips exits 0 without writing anything for a file it does not take as an image (an empty one), so its
    output is checked too: iconutil would fail next, on the temporary iconset, naming neither the icon nor sips"""
    try: r = subprocess.run(['sips', '-s', 'format', 'png', *map(str, ops), str(src or jpg), '--out', str(png)], capture_output=True, text=True)
    except OSError as e: said = str(e)
    else:
        if not r.returncode and png.is_file() and png.stat().st_size > 0: return
        said = next(iter(((r.stderr or '').strip() or (r.stdout or '').strip()).splitlines()), f'exit code {r.returncode}')
    raise SystemExit(f'sips: cannot convert the icon {jpg} ({said}): --icon (the NSP script\'s --icon / ICON) names another image, a JPEG or PNG')


def make_icns(jpg, out):   # the icon at every size an .icns holds: the game's own (a 256x256 JPEG) or any image --icon gives, such as a front end's cover for a dump (box
    # art is taller than wide), cut to its centre square first when not square: sips -z alone stretches it, and sips applies -z before -c in one call. Converting to full.png
    # first keeps bad-icon errors in icon_png naming jpg.
    with tempfile.TemporaryDirectory(dir=out.parent) as t:
        s = Path(t) / 'AppIcon.iconset'; s.mkdir()
        full = Path(t) / 'full.png'; icon_png(jpg, full)
        dims = [int(v) for v in re.findall(r'pixel(?:Width|Height): (\d+)', run(['sips', '-g', 'pixelWidth', '-g', 'pixelHeight', full]))]
        if len(dims) == 2 and dims[0] != dims[1] and min(dims) > 0:
            side = min(dims)
            src = Path(t) / 'square.png'
            icon_png(jpg, src, '-c', side, side, src=full)
        else:
            src = full
        for n in ICON_SIZES:
            for k, suffix in ((1, ''), (2, '@2x')):
                icon_png(jpg, s / f'icon_{n}x{n}{suffix}.png', '-z', n * k, n * k, src=src)
        run(['iconutil', '-c', 'icns', s, '-o', out])


def settings_rules(listed):   # DMSettings: what the launcher accepts as each setting's saved choice (docs/frontends.md, Saved choices)
    rules = []
    for s in listed:
        if s['kind'] == 'range': rules.append({'env': s['env'], 'min': float(s['min']), 'max': float(s['max'])})
        elif s['kind'] == 'choice': rules.append({'env': s['env'], 'values': [o[0] for o in s['options']]})
        elif s['kind'] == 'toggle': rules.append({'env': s['env'], 'values': [s.get('on', '1'), s.get('off', '0')]})
    return rules


RESONANCE_BUNDLE = 'org.nxnative.oot.resonance.fresh'
ASCENSION_BUNDLE = 'org.nxnative.oot.ascension.rc'
ASCENSION_PREFLIGHT_BUNDLE = 'org.nxnative.oot.ascension.preflight'
ASCENSION_FINAL_BUNDLE = 'org.nxnative.oot.ascension.final'
ASCENSION_FRAMEGEN_BUNDLE = 'org.nxnative.oot.ascension.framegen.hdr'
ASCENSION_ASPECT_BUNDLE = 'org.nxnative.oot.ascension.framegen.aspect20261114'
ASCENSION_LATEST_BUNDLE = 'org.nxnative.oot.ascension.framegen.latest20261115'   # Ascension on upstream 23790f8d: every Ascension launcher row, as the aspect build


def launcher_settings(a):
    data = json.loads(Path(a.settings).read_text(encoding='utf-8'))
    if a.bundle_id in (RESONANCE_BUNDLE, ASCENSION_BUNDLE, ASCENSION_PREFLIGHT_BUNDLE, ASCENSION_FINAL_BUNDLE, ASCENSION_FRAMEGEN_BUNDLE, ASCENSION_ASPECT_BUNDLE, ASCENSION_LATEST_BUNDLE):
        # Repackaging can use an already customized launcher.json as its input.
        data['settings'] = [s for s in data['settings'] if s['env'] not in
                            ('DM_HDR', 'DM_EXPERIMENTAL_HDR', 'DM_PRESENT_SHARPEN')]
        defaults = {'DM_FPS_TARGET': '30', 'DM_OPMODE': '1', 'DM_FULLSCREEN': '1'}
        for setting in data['settings']:
            if setting['env'] in defaults:
                setting['default'] = defaults[setting['env']]
        data['settings'].insert(3, {'env': 'DM_EXPERIMENTAL_HDR', 'kind': 'toggle',
            'section': 'Game', 'label': 'HDR', 'default': '1', 'level': 'basic', 'on': '1', 'off': '0',
            'note': 'Docked mode uses HDR on supported displays. The game supplies HDR to the Metal display pipeline.'})
        data['settings'].append({'env': 'DM_PRESENT_SHARPEN', 'kind': 'range',
            'section': 'Game', 'label': 'Extra sharpening', 'default': '0',
            'min': 0, 'max': 1, 'step': 0.05, 'needs': 'DM_EXPERIMENTAL_HDR=0',
            'note': 'Applies to SDR presentation. The default adds no sharpening.'})
    if a.bundle_id in (ASCENSION_BUNDLE, ASCENSION_PREFLIGHT_BUNDLE, ASCENSION_FINAL_BUNDLE, ASCENSION_FRAMEGEN_BUNDLE, ASCENSION_ASPECT_BUNDLE, ASCENSION_LATEST_BUNDLE):
        data['settings'] = [s for s in data['settings'] if s['env'] not in
                            ('DM_UPSCALER', 'DM_GFX_SCALE')]
        data['settings'].insert(3, {'env': 'DM_GFX_SCALE', 'kind': 'choice',
            'section': 'Game', 'label': 'Graphics quality', 'default': '0', 'level': 'basic',
            'options': [['0', 'Quality'], ['1', 'Performance']],
            'note': 'Independent of Docked or Handheld. Docked scene targets are 1920×1080 in Quality and 1536×864 in Performance. Applied at launch.'})
        for setting in data['settings']:
            if setting['env'] == 'DM_NVN_ENC_THREAD':
                setting['default'] = '1'
            if setting['env'] == 'DM_PRESENT_UPSCALE':
                setting['label'] = 'Presentation upscaling'
                setting.pop('needs', None)
                setting['options'] = [['off', 'Standard'], ['metalfx', 'MetalFX Spatial']]
    if a.bundle_id in (ASCENSION_FINAL_BUNDLE, ASCENSION_FRAMEGEN_BUNDLE, ASCENSION_ASPECT_BUNDLE, ASCENSION_LATEST_BUNDLE):
        data['settings'] = [s for s in data['settings'] if s['env'] != 'DM_UPSCALER_SHARPNESS']
        data['settings'].extend([
            {'env': 'DM_UPSCALER', 'kind': 'choice', 'section': 'Game',
             'label': 'Scene reconstruction', 'default': 'game', 'level': 'basic',
             'options': [['game', 'Game’s own (NDSR)'], ['metalfx', 'MetalFX Spatial']],
             'note': 'Applies to compatible scene passes. See Diagnostics for the effective scaler.'},
            {'env': 'DM_UPSCALER_SHARPNESS', 'kind': 'range', 'section': 'Game',
             'label': 'MetalFX reconstruction sharpness', 'default': '0.7',
             'min': 0, 'max': 1, 'step': 0.05, 'needs': 'DM_UPSCALER=metalfx',
             'note': 'Blends between the source and the reconstructed scene.'},
        ])
    if a.bundle_id in (ASCENSION_FRAMEGEN_BUNDLE, ASCENSION_ASPECT_BUNDLE, ASCENSION_LATEST_BUNDLE):
        data['settings'] = [s for s in data['settings'] if s['env'] != 'DM_FRAMEGEN']
        data['settings'].append({'env': 'DM_FRAMEGEN', 'kind': 'choice',
            'section': 'Performance', 'label': 'Frame Generation (Experimental)',
            'default': '0', 'level': 'basic', 'options': [['0', 'Off'], ['1', 'On']],
            'note': 'Applied at launch. Requires MetalFX scene reconstruction, a validated colour path and measured display/GPU headroom. HDR uses the game’s own colour transform. Experimental; skips infeasible frames.'})
        data['settings'] = [s for s in data['settings'] if s['env'] != 'DM_FG_METHOD']
        data['settings'].append({'env': 'DM_FG_METHOD', 'kind': 'choice', 'section': 'Performance', 'label': 'Interpolation method', 'default': 'metalfx', 'level': 'basic', 'needs': 'DM_FRAMEGEN=1', 'options': [['metalfx', 'MetalFX'], ['auto', 'Automatic'], ['project', 'Motion Projection']], 'note': 'Experimental. Automatic uses projection in SDR and MetalFX in HDR at startup. Requires 30 FPS, Original or Match Display, and MetalFX upscaling. Insufficient headroom skips generation.'})
    if a.bundle_id in (ASCENSION_ASPECT_BUNDLE, ASCENSION_LATEST_BUNDLE):
        data['settings'] = [s for s in data['settings'] if s['env'] != 'DM_SCREEN_ASPECT']
        data['settings'].append({'env': 'DM_SCREEN_ASPECT', 'kind': 'choice',
            'section': 'Game', 'label': 'Aspect Ratio', 'default': '0', 'level': 'basic',
            'options': [['0', 'Original 16:9'], ['auto', 'Match Display / Window']],
            'note': 'Uses the unobscured game window at launch. Supported taller shapes show more above and below; target dimensions are rounded by the game. Unsupported shapes retain Original 16:9. Relaunch after resizing or switching displays to match the new shape. Frame Generation checks the scene and projection against the selected shape each frame.'})
    if a.bundle_id == ASCENSION_LATEST_BUNDLE:
        for row in data['settings']:
            if row['env'] == 'DM_FPS_TARGET':
                row['note'] = '40 fps is for 120 Hz displays. Use 30 fps on a 60 Hz TV.'
            if row['env'] == 'DM_RENDER_SCALE':
                row['note'] = 'A fixed scale below 100% overrides dynamic resolution.'
    return data


def info_plist(a, minos, icon):
    # LSSupportsGameMode off: macOS's Game Mode holds the GPU at its lowest clock while it is busy (docs/reference/frame-rate.md, macOS Game Mode holds the GPU at its lowest clock)
    p = {'CFBundleName': a.name, 'CFBundleDisplayName': a.name, 'CFBundleIdentifier': a.bundle_id or f'org.nxnative.{a.title_id.lower()}',
         'CFBundleVersion': a.version or '1.0', 'CFBundleShortVersionString': a.version or '1.0', 'CFBundlePackageType': 'APPL', 'CFBundleExecutable': EXE,
         'CFBundleInfoDictionaryVersion': '6.0', 'LSMinimumSystemVersion': minos, 'LSArchitecturePriority': ['arm64'], 'NSHighResolutionCapable': True,
         'NSBluetoothAlwaysUsageDescription': 'Connect Switch 2 Joy-Con and Pro Controllers over Bluetooth.',
         'NSLocalNetworkUsageDescription': 'Finds other players on this Wi-Fi for local play.',
         'NSBonjourServices': ['_http._tcp'],   # lan_discovery.m: HTTP discovery on Wi-Fi (dm_lan_peers.h)
         'LSApplicationCategoryType': a.category or 'public.app-category.games', 'LSSupportsGameMode': False, 'DMTitleID': a.title_id.upper(), 'DMRomfsMarker': a.marker or '', 'DMLanguage': a.lang or 'en-US', 'DMSaveSyncChoice': 1,
         # the launcher's commands for a front end (launcher.c; docs/frontends.md): an app without the key starts the game whatever it is given, so a front end asks only an app that lists one
         'DMLauncherCommands': ['update-prewarm']}
    if a.bundle_id == ASCENSION_LATEST_BUNDLE:
        p.update(DMSaveSyncChoice=True, CFBundleShortVersionString='2.0', CFBundleVersion='18', NSMotionUsageDescription='Check AirPods motion for spatial audio and center the sound field.', LSSupportsGameMode=True, DMAscensionProfile='ascension')
        p.pop('DMLauncherCommands', None)
    if icon: p['CFBundleIconFile'] = 'AppIcon'
    if a.bundle_id != ASCENSION_LATEST_BUNDLE and getattr(a, 'prewarm_upload_url', None) and Path(a.msl).name not in ('vk', 'gl'):
        p['DMPrewarmUploadURL'] = a.prewarm_upload_url
    if a.settings:
        listed = launcher_settings(a)['settings']
        p['DMSettings'] = settings_rules(listed)
        lang = next((s['default'] for s in listed if s['env'] == 'DM_LANG'), None)
        if lang: p['DMLanguage'] = lang   # the Game language row's default: --lang, or the game's first language when it lacks that one (settings.py), with or without the window
    return p


def source_commit():   # DMCommit: the checkout that packed the app (scripts/bug_report.py reads it), full hash, +dirty with uncommitted changes to tracked files; falls back to .nxnative-commit in bundled GUI payloads
    repo = HERE.parent.parent
    try:
        head = subprocess.run(['git', '-C', repo, 'rev-parse', 'HEAD'], capture_output=True, text=True, check=True).stdout.strip()
        dirty = subprocess.run(['git', '-C', repo, 'status', '--porcelain', '--untracked-files=no'], capture_output=True, text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        stamp = repo / '.nxnative-commit'
        return stamp.read_text(encoding='utf-8').strip() or None if stamp.is_file() else None
    return head + ('+dirty' if dirty else '') if head else None


def strip_detritus(app):   # the "._name" files a copy from or onto an exFAT volume leaves in the bundle: codesign reads each one as a code object and refuses the bundle ("code object is not signed at all")
    for parent, _, files in os.walk(app):
        for n in files:
            if detritus(n):
                try: (Path(parent) / n).unlink()
                except OSError: pass   # a ._ file the volume maps to the attributes of the file it belongs to: gone with them


def sign(app, identity, codesign, nested=()):   # the new data bundles and the inner host first, then the bundle (its resources and the launcher); no --options runtime (see the top)
    strip_detritus(app)   # before codesign reads the bundle, so that a build folder or an output folder on exFAT is not a signing failure
    def refused(e): return any(s in str(e) for s in ('detritus', '._', 'not signed at all'))   # Finder information or resource forks on copied files, "._name" files
    def first(target):   # → None when signed, else why not
        try: run([codesign, '--force', '--sign', identity, target])
        except SystemExit as e: return e
    # The new data bundles at once: codesign reads a bundle on one core, at about 180 MB/s, and each bundle is its own (Ocarina of Time's shader libraries and pipeline archive, the
    # two a build after a chain change makes anew: 70 s one after the other, 38 s together, the same signatures). One it refuses is signed again below, alone, after the others
    with concurrent.futures.ThreadPoolExecutor(max(1, len(nested))) as pool: failed = [(t, e) for t, e in zip(nested, pool.map(first, nested)) if e]
    for target, e in (*failed, (app / 'Contents/MacOS/dmhost', None), (app, None)):
        e = e or first(target)
        if e is None: continue
        if not refused(e): raise e
        subprocess.run(['xattr', '-cr', str(app)], capture_output=True)   # Finder information or resource forks on copied files: codesign refuses them
        strip_detritus(app)
        run([codesign, '--force', '--sign', identity, target])
    strip_detritus(app)   # codesign sets an attribute on what it signs, which is a "._name" file again on exFAT: the signature still verifies without it, and a later --force would refuse it


# Data bundles: the game's large files, RomFS (24 GB for Ocarina of Time), shader libraries, pipeline archive and DLC, each in a code bundle of its own in Contents/PlugIns
# (<name>.bundle: an Info.plist and the files in Contents/Resources, no executable), read directly by the launcher, programs.tsv and bug_report.py (no symlinks in Contents/Resources,
# which macOS SMB can expose as 1,067-byte XSym files). The app's signature seals a nested bundle by its code directory hash alone and does not read its files again, so a pack that changes only the host (the usual one)
# signs in about a second instead of reading every byte of the game again: on a USB SSD codesign read 38 GB at about 80 MB/s, 7-8 minutes a pack (M1 Pro, Ocarina of Time, PR #2673).
# A bundle of the app being replaced is cloned with its signature when the last pack made it from the same inputs and its files are as that pack left them (both recorded in
# <out.app>.key): the app's seal holds the bundle by its code hash only, so a file changed in it since would go into the new app unseen (codesign --verify --deep finds it, by reading it
# all). Otherwise it is filled and signed anew. The other programs of a game of several programs have their RomFS in bundles of their own, their libraries in ShaderLibraries.
# "As that pack left them" is each entry's mode, size and times. macOS moves the change time of the files of a bundle cloned from the app being replaced, a second to a minute after
# the pack (seen on macOS 27.2, APFS, as Spotlight takes in the new app; not in a folder Spotlight skips), though not of those that are clones of the build folder's files (the RomFS
# image, the pipeline archive). So a pack that reused a bundle left a record the next pack never matched, and every second pack signed all of the game again (Ocarina of Time, 36 GB:
# 8 s, 220 s, 8 s, 220 s for four packs that changed one small file each). A file whose change time alone differs is therefore read and compared with the SHA-256 the last pack
# recorded for it (seals): the one its bundle's signature holds (CodeResources, which codesign wrote from the bytes it read), and their own for the few small files that names none. Its bytes are
# then the ones packed (the shader libraries' 6.7 GB: 3 s); a file with no recorded digest, or with other bytes, makes the bundle anew as before. The build folder's large files are
# taken the same way (as_packed, the record's sources): the system moves their change times too
DATA_FORMAT = 'nxnative data bundle 1'
SEAL_READ = 1 << 20   # a data bundle's files that its signature does not name are read for their digest when the key is written, up to this size


PROGRAM_ROMFS = 'romfs_programs'   # beside the RomFS: <index>.img of each other program of the application (pack_nup.PROGRAMS)


def data_bundle(contents, name): return contents / 'PlugIns' / f'{name}.bundle'


def data_reused(old_app, previous, name, key, dst):
    """Clone the bundle <name> of the app being replaced to dst when the last pack (previous: its <out.app>.key) made it from these inputs (key) and its files are as that pack left
    them → True"""
    if not old_app or not isinstance(previous, dict) or not isinstance(previous.get('data'), dict) or previous['data'].get(name) != key or not isinstance(previous.get('app'), list): return False
    b = data_bundle(old_app / 'Contents', name); top = str(b.relative_to(old_app))
    want = {r[0]: r[1:] for r in previous['app'] if isinstance(r, list) and r and isinstance(r[0], str) and (r[0] == top or r[0].startswith(top + '/'))}
    try:
        have = {(top if r[0] == '.' else f'{top}/{r[0]}'): r[1:] for r in inventory(b)}
        if not want or not as_recorded(want, have, old_app, previous.get('seals')): return False   # a file changed, added or removed since
    except OSError: return False
    dst.parent.mkdir(parents=True, exist_ok=True)
    copy([b], dst, can_clone(b / 'Contents/Info.plist', dst.parent))
    return True


def data_shell(dst, name, bundle_id):
    """An empty data bundle at dst, its files to go into dst/Contents/Resources"""
    (dst / 'Contents/Resources').mkdir(parents=True)
    (dst / 'Contents/Info.plist').write_bytes(plistlib.dumps({'CFBundleIdentifier': f'{bundle_id}.data.{name.lower()}', 'CFBundleName': name, 'CFBundlePackageType': 'BNDL',
                                                             'CFBundleInfoDictionaryVersion': '6.0'}))


def digest(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as f:
        for b in iter(lambda: f.read(1 << 20), b''): h.update(b)
    return h.hexdigest()


def file_row(p, by_stat=False):
    """A selected file in the reuse keys: its mode, its link target, and its content's digest, or for a large file its size and times (a write changes its ctime, which nothing sets back)"""
    st = p.stat()
    return [str(p), st.st_mode, *([st.st_size, st.st_mtime_ns, st.st_ctime_ns] if by_stat else [digest(p)]), os.readlink(p) if p.is_symlink() else None]


def inventory(root):
    """Stat trees avoid reading multi-GB game data, and detect changes to executable modes in the app."""
    def walk_error(e): raise e
    paths = [root]
    for parent, dirs, files in (os.walk(root, onerror=walk_error) if root.is_dir() else []):
        paths.extend(Path(parent) / n for n in dirs + files)
    rows = []
    for p in sorted(paths):
        s = p.lstat()
        rows.append([str(p.relative_to(root)), s.st_mode, s.st_size, s.st_mtime_ns, s.st_ctime_ns,
                     os.readlink(p) if stat.S_ISLNK(s.st_mode) else ''])
    return rows


def seals(app):
    """{path in the app: the SHA-256 of its bytes} for the files of the app's data bundles, which a later pack compares a file with when only its change time moved (see Data bundles): the
    digest its bundle's signature records for it (CodeResources files2, hash2: the SHA-256 codesign took of the bytes it sealed), and for a file the signature does not name its own,
    read here, when it is no larger than SEAL_READ. A larger such file gets none, and is then reused only with its times as recorded"""
    out = {}
    plugins = app / 'Contents/PlugIns'
    for b in sorted(plugins.glob('*.bundle')) if plugins.is_dir() else []:
        try: signed = plistlib.loads((b / 'Contents/_CodeSignature/CodeResources').read_bytes()).get('files2', {})
        except Exception: signed = {}   # not signed by codesign, or a list this cannot read: the small files' own digests only
        for parent, _, files in os.walk(b):
            for n in files:
                p = Path(parent) / n; st = p.lstat()
                if not stat.S_ISREG(st.st_mode): continue
                rule = signed.get(str(p.relative_to(b / 'Contents')))
                if isinstance(rule, dict) and isinstance(rule.get('hash2'), bytes): out[str(p.relative_to(app))] = rule['hash2'].hex()   # no file is read for it: a RomFS in a folder is 100,000 files and more
                elif st.st_size <= SEAL_READ: out[str(p.relative_to(app))] = digest(p)   # what the signature does not name: the bundle's Info.plist and the signature's own files
    return out


def as_recorded(want, have, root, sealed):
    """Whether what is under root is as the last pack left it. want, have: {path under root: the rest of its inventory row}, recorded then and read now. An entry that differs is a
    change, but for a file whose change time alone moved (macOS's doing for a cloned bundle's files, see Data bundles) and whose bytes still have the SHA-256 recorded for it then
    (sealed: {path: digest}, None for a key from before it)"""
    if want.keys() != have.keys(): return False
    for path, row in have.items():
        was = want[path]
        if list(row) == list(was): continue
        if not stat.S_ISREG(row[0]) or list(row[:3]) != list(was[:3]) or list(row[4:]) != list(was[4:]): return False   # anything but the change time
        if not isinstance(sealed, dict) or not sealed.get(path) or digest(Path(root) / path) != sealed[path]: return False
    return True


def as_packed(row, record, moved):
    """A large input's row for the keys (its path or '.', mode, size, modification time, change time, link): the row the last pack took (record: {'row', 'ctime', 'sha256'} from
    <out.app>.key's sources) when the change time alone differs from it and the file's bytes are the recorded ones, else the row as it is. macOS moves the change time of the build
    folder's large files too, minutes to hours after they were written (Ocarina of Time's 10.7 GB library image, 6 minutes after its build), and a pack keyed by it made the shader
    libraries' bundle again, 50 s, in a build that changed nothing. A change time seen before (record's ctime) is taken without reading the file; a new one is read once. moved
    gets the change time the file has now ({path: change time}), for the record"""
    was = record.get('row') if isinstance(record, dict) else None
    if not (isinstance(was, list) and len(was) == len(row) == 6 and was[:4] == row[:4] and was[5] == row[5] and was[4] != row[4]): return row
    if record.get('ctime') != row[4]:
        try:
            if not record.get('sha256') or digest(row[0]) != record['sha256']: return row
        except OSError: return row
    moved[row[0]] = row[4]
    return was


def is_chain_library(msl): return shader_lib.name_of(msl).startswith('b-')   # not a Vulkan or GL game's vk / gl, one Metal library with its table


def msl_inputs(msl):
    """The input files of the shader libraries, which the reuse key follows: the library's one file, or the folder's files that go in. [] when no library is among them"""
    if is_chain_library(msl) and str(shader_lib.view(msl)).endswith('.img'): return [Path(shader_lib.image_of(msl))] if shader_lib.has_app_library(msl) else []
    files = sorted(p for pat in MSL_FILES for p in Path(msl).glob(pat) if p.is_file() and p.name != '_b_build.json' and not detritus(p.name))
    return files if any(p.suffix == '.metallib' for p in files) else []


def copy_msl(msl, msls, dst, clone):
    """The shader libraries to dst, msl/<their name> in the app: an NVN game's as the one file dst.img, of what the host reads. Writing it costs the space of a copy, not a clone, as it leaves out the Mac build's sources"""
    if is_chain_library(msl): shader_lib.subset(msl, f'{dst}.img'); return
    dst.mkdir(parents=True); copy(msls, dst, clone)


def supplemental_gl(msl, tables):
    if not is_chain_library(msl) or not (Path(tables) / 'gl_capture.tsv').is_file(): return []
    gl = Path(msl).parent / 'gl'
    files = [gl / 'gl_shaders.metallib', gl / 'gl_shaders.tsv']
    if not all(p.is_file() for p in files): raise SystemExit(f'no supplemental GL shader library and table at {gl}')
    return files


def selected_inputs(a):
    """Resolve once: these same lists supply both the reuse key and the copies."""
    for name in ('patched', 'romfs', 'msl', 'tables', 'font', 'aoc', 'pso'):
        p = getattr(a, name)
        if p and not (rfs.Path(p).is_dir() if name == 'romfs' else shader_lib.exists(p) if name == 'msl' else Path(p).is_dir()): raise SystemExit(f'no {name} directory at {p}')
    if a.marker and not (rfs.Path(a.romfs) / a.marker).exists(): raise SystemExit(f'no RomFS at {a.romfs} (missing {a.marker})')
    patched = Path(a.patched)
    mods = sorted({p for pat in MODULE_FILES for p in patched.glob(pat) if not detritus(p.name)})
    arm64 = [p for p in mods if p.name.endswith('.patched.bin')]
    arm32 = sorted({
        p.name.removesuffix('.tr.bin') if p.name.endswith('.tr.bin') else
        p.name.removesuffix('.tr.idx') if p.name.endswith('.tr.idx') else
        p.name.removesuffix('.bin')
        for p in mods if p.name.endswith(('.tr.bin', '.tr.idx')) or (p.name.endswith('.bin') and not p.name.endswith('.patched.bin'))
    } | {
        p.name.removesuffix('.fixups.tsv')
        for p in mods if p.name.endswith('.fixups.tsv') and p.is_file() and re.search(rb'^# ARCH\s+(?:0x)?32\b', p.read_bytes(), re.M)
    })
    if not arm64 and not arm32: raise SystemExit(f'no rewritten module in {a.patched}')
    if arm64 and arm32: raise SystemExit(f'mixed ARM64 and ARM32 modules in {a.patched}')
    for p in arm64:
        if not p.with_name(p.name.removesuffix('.patched.bin') + '.fixups.tsv').is_file():
            raise SystemExit(f'no rewriter fixups for {p}')
    for stem in arm32:
        missing = [f'{stem}.{ext}' for ext in ARM32_MODULE_EXTS if not (patched / f'{stem}.{ext}').is_file()]
        if missing:
            raise SystemExit(f'incomplete translated module {stem} in {a.patched} (missing {", ".join(missing)})')
    msls = msl_inputs(a.msl) if a.msl else []
    if a.msl and not msls: raise SystemExit(f'no shader libraries at {a.msl}')
    pso = sorted({p for pat in PSO_FILES for p in Path(a.pso).glob(pat) if not detritus(p.name)}) if a.pso else []
    if a.pso and (not any(p.suffix == '.mtl4a' for p in pso) or not (Path(a.pso) / 'prebuilt.tsv').is_file()):
        raise SystemExit(f'no pipeline archive with its prebuilt.tsv in {a.pso}')
    tables = [Path(a.tables) / n for n in TABLES if (Path(a.tables) / n).is_file()]
    manifest = next((Path(a.tables) / n for n in MANIFEST_TABLES if (Path(a.tables) / n).is_file()), None)
    if manifest: tables.append(manifest)
    pairs = Path(a.pso_pairs) if a.pso_pairs and not any(p.name == 'pso_pairs.tsv' for p in tables) else None
    fonts = sorted(p for p in Path(a.font).glob('*.ttf') if not detritus(p.name))
    files = [Path(a.host)] + mods + msls + pso + tables + fonts + ([pairs] if pairs else [])
    files += [Path(p) for p in (a.env_file, a.settings, a.icon, a.control_nacp) if p]
    for p in files:
        if not p.is_file(): raise SystemExit(f'no input file at {p}')
    return mods, msls, pso, tables, pairs, fonts, files


def replace_app(tmp, out):
    if out.exists():
        # RENAME_SWAP exchanges complete directories atomically; a failed swap leaves the old app at out.
        swap = ctypes.CDLL(None, use_errno=True).renamex_np
        swap.argtypes = (ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint)
        swap.restype = ctypes.c_int
        if swap(os.fsencode(tmp), os.fsencode(out), 2):
            err = ctypes.get_errno()
            if err not in (errno.ENOTSUP, errno.EOPNOTSUPP): raise OSError(err, os.strerror(err), str(out))
            swap_by_moves(tmp, out)   # a volume without RENAME_SWAP (Mac OS Extended, Journaled: [Errno 45])
    else:
        tmp.rename(out)


def swap_by_moves(tmp, out):
    """The state RENAME_SWAP leaves, made with plain renames in out's folder: the new app at out and the old one at tmp. The old app moves aside, the new one moves in, and the old one
    takes tmp's place. A step that fails undoes the ones before it, so out is the old app again (or still) and tmp the new one. Unlike the swap this is not atomic: a process killed between
    the first two renames leaves no app at out and the old one at <out>.old, a fixed name (as <out>.partial is) so that the next replacement clears what was left there."""
    aside = out.with_name(out.name + '.old')
    shutil.rmtree(aside, ignore_errors=True)
    out.rename(aside)
    try:
        tmp.rename(out)
    except BaseException:
        aside.rename(out)
        raise
    try:
        aside.rename(tmp)
    except BaseException:
        out.rename(tmp); aside.rename(out)
        raise


def adopt_key(beside, key_file):
    """Move the reuse record (and its set-aside copy) from beside the app, where a pack without --key left it, to key_file, unless key_file has one: without it the next pack
    would reuse none of the app's data bundles and sign them all again. shutil.move: the build folder and the app may be on different volumes"""
    if beside == key_file: return
    key_file.parent.mkdir(parents=True, exist_ok=True)
    for old, new in ((beside, key_file), (beside.with_name(beside.name + '.replaced'), key_file.with_name(key_file.name + '.replaced'))):
        if old.is_file():
            if new.exists(): old.unlink()
            else: shutil.move(old, new)


def write_key(key_file, value):   # whole or not at all
    key_tmp = key_file.with_name(key_file.name + '.partial')
    try:
        key_tmp.write_text(json.dumps(value, sort_keys=True) + '\n')
        key_tmp.replace(key_file)
    finally:
        key_tmp.unlink(missing_ok=True)


def runtime_sources():
    """Files used by the shader source worker, located as they are in a checkout."""
    gfx = HERE.parent / 'gfx'
    tools = gfx / 'tools'
    sys.path.insert(0, str(tools))
    import dmsh_chain
    files = {(gfx / name).resolve() for name in dmsh_chain.FILES}
    files.update(p.resolve() for p in dmsh_chain.xlate_source_files(gfx))
    files.update(tools.glob('dmsh_*.py'))
    files.update(tools / name for name in ('shader_regressions.py', 'tool_lock.py', 'uepak.py',
                                           'spirv_cross_bin/spirv-cross', 'spirv_cross_bin/LICENSE',
                                           'dmsh_xlate_bin/dmsh_xlate'))
    files.update(p for p in (tools / 'spirv_cross_bin/LICENSES').iterdir() if p.is_file())
    files.update(HERE.parent / 'tools' / name for name in ('aes.py', 'nso.py', 'nso_syms.py', 'romfs.py', 'romfs_image.py',
                                                          'shader_cache.py', 'shader_lib.py'))
    files.update(HERE.parent / 'games' / name for name in ('game.py', 'profile_guess.py'))
    files.add(HERE.parent / 'third_party/ryujinx/LICENSE.txt')
    files.add(Path(dmsh_chain.HEADER))
    return sorted(files)


def copy_runtime(python, sources, destination):
    portable = destination / 'python'
    shutil.copytree(python, portable, symlinks=True, ignore=shutil.ignore_patterns('__pycache__', 'site-packages'))
    prefix = run([portable / 'bin/python3', '-B', '-E', '-c', 'import sys; print(sys.base_prefix)']).strip()
    if Path(prefix).resolve() != portable.resolve():
        raise SystemExit(f'the runtime Python must be relocatable: copied interpreter resolved its base to {prefix}')
    repo = HERE.parent.parent
    for source in sources:
        copy_path = destination / source.relative_to(repo)
        copy_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(source, copy_path)


def pack(a):
    out = Path(a.out).resolve()
    if out.suffix != '.app': raise SystemExit(f'the output must end in .app: {out}')
    key_file = Path(a.key).resolve() if getattr(a, 'key', None) else out.with_name(out.name + '.key')
    set_aside = key_file.with_name(key_file.name + '.replaced')
    adopt_key(out.with_name(out.name + '.key'), key_file)
    try:
        previous = json.loads(key_file.read_text())
    except (OSError, ValueError): previous = None
    try: left = None if previous is not None else json.loads(set_aside.read_text())   # the record of the last pack that finished, set aside by one that did not (aside)
    except (OSError, ValueError): left = None
    last = next((r['sources'] for r in (previous, left) if isinstance(r, dict) and isinstance(r.get('sources'), dict)), {})   # the large inputs as the last pack took them
    moved = {}
    def aside():
        """No failed attempt may leave a valid reuse key: the record goes aside, where only the data bundles are taken from it. A pack that stops before it replaces the app (while it
        signs, for a game of Ocarina of Time's size: minutes) leaves the app the record describes, and the next pack cloned none of its bundles without one: all 36 GB signed again.
        A bundle is taken from it as from the key, when its inputs are the same and its files are as recorded or have the recorded bytes (data_reused)"""
        with contextlib.suppress(OSError):
            if key_file.is_file(): os.replace(key_file, set_aside)
    try:
        a = argparse.Namespace(**vars(a))
        for name in ('out', 'host', 'patched', 'romfs', 'msl', 'tables', 'font', 'aoc', 'pso', 'pso_pairs', 'env_file', 'settings', 'icon', 'html', 'control_nacp'):
            if getattr(a, name): setattr(a, name, str(Path(getattr(a, name)).resolve()))
        mods, msls, pso, tables, pairs, fonts, files = selected_inputs(a)
        gls = supplemental_gl(a.msl, a.tables)
        files += gls
        runtime_python = getattr(a, 'runtime_python', None)
        runtime = []
        if runtime_python:
            runtime_python = Path(runtime_python).resolve()
            if not is_chain_library(Path(a.msl)) or not (runtime_python / 'bin/python3').is_file():
                raise SystemExit('--runtime-python requires NVN shader libraries and a relocatable Python with bin/python3')
            if a.program:
                raise SystemExit('the bundled shader compiler currently supports single-program apps')
            runtime = runtime_sources()
            runtime_tables = [Path(a.tables) / name for name in RUNTIME_TABLES if (Path(a.tables) / name).is_file()]
            if len(set(p.name for p in runtime_tables) & {'game.tsv', 'shader_facts.tsv'}) != 2:
                raise SystemExit('the bundled shader compiler requires game.tsv and shader_facts.tsv')
            tables += runtime_tables
            files += runtime_tables + runtime
        # --program: the other programs of a game of several programs (index, rewritten modules, RomFS, shader libraries, tables, offline pages; tab-separated), which go in beside the first's as one app
        programs = []
        for row in a.program or []:
            n, patched, prom, pmsl, ptab, phtml = row.split('\t')
            pa = argparse.Namespace(**{**vars(a), 'patched': patched, 'romfs': prom, 'msl': pmsl, 'tables': ptab, 'pso': None, 'pso_pairs': None, 'aoc': None, 'marker': None})
            pmods, pmsls, _, ptables, _, _, pfiles = selected_inputs(pa)
            pgls = supplemental_gl(pmsl, ptab)
            programs.append((n, Path(prom), pmsl, Path(phtml), pmods, pmsls, ptables, pgls)); files += pfiles + pgls
        clang = Path(run(['xcrun', '--find', 'clang']).strip()).resolve()
        swiftc = Path(run(['xcrun', '--find', 'swiftc']).strip())   # not resolved: the driver is a link to swift-frontend, which acts by its name
        sdk = Path(run(['xcrun', '--sdk', 'macosx', '--show-sdk-path']).strip()).resolve()
        if not clang.is_file() or not swiftc.is_file() or not sdk.is_dir(): raise SystemExit(f'no compiler or SDK at {clang}, {swiftc}, {sdk}')
        codesign = shutil.which('codesign')
        if not codesign: raise SystemExit('codesign is not available')
        codesign = Path(codesign).resolve()
        minos = min_os(a.host)
        sources = [Path(__file__).resolve(), *launcher_sources(), HERE.parent / 'tools/romfs.py', HERE.parent / 'tools/nso_syms.py'] + swift_sources()
        large = {*msls, *pso, *(p for x in programs for p in x[5])}   # the shader libraries and pipeline archives (13.5 GB for Ocarina of Time): by stat, as the RomFS trees below
        def tree(p):   # a folder's entries; a RomFS image's one row as a large file's (as_packed)
            rows = inventory(Path(p))
            return [['.', *as_packed([p, *rows[0][1:]], last.get(p), moved)[1:]]] if Path(p).is_file() and len(rows) == 1 else rows
        romfs_rows = tree(a.romfs)
        commit = source_commit()   # The reuse key and Info.plist name the same checkout snapshot.
        # where the record is kept (--key) is not an input of the app
        inputs = {'options': {k: v for k, v in vars(a).items() if k != 'key'}, 'source_commit': commit, 'files': [as_packed(file_row(p, True), last.get(str(p)), moved) if p in large else file_row(p) for p in files + sources],
                  'trees': [(p, romfs_rows if p == a.romfs else inventory(Path(p))) for p in (a.romfs, a.aoc, a.html, str(Path(a.romfs).parent / PROGRAM_ROMFS), *(str(x[1]) for x in programs), *(str(x[3]) for x in programs)) if p and Path(p).exists()],
                  'runtime_python': inventory(runtime_python) if runtime_python else None,
                  'tools': [[str(c), c.stat().st_mode, c.stat().st_size, c.stat().st_mtime_ns, c.stat().st_ctime_ns, run([c, '--version']).strip()] for c in (clang, swiftc)] + [
                            str(sdk), run(['xcrun', '--sdk', 'macosx', '--show-sdk-version']).strip(),
                            str(codesign), codesign.stat().st_mode, digest(codesign), minos]}
        if a.bundle_id == ASCENSION_LATEST_BUNDLE and os.environ.get('ASCENSION_UPDATE_FROM'):
            prior = Path(os.environ['ASCENSION_UPDATE_FROM']) / 'Contents'
            inputs['previous_app'] = digest(prior / '_CodeSignature/CodeResources')
        key = hashlib.sha256(json.dumps(inputs, sort_keys=True).encode()).hexdigest()
        if out.is_dir() and isinstance(previous, dict) and previous.get('inputs') == key and isinstance(previous.get('app'), list):
            now = inventory(out)
            rows = lambda inv: {r[0]: r[1:] for r in inv if isinstance(r, list) and r and isinstance(r[0], str)}
            if previous['app'] == now or (len(rows(previous['app'])) == len(previous['app']) and as_recorded(rows(previous['app']), rows(now), out, previous.get('seals'))):
                if previous['app'] != now or any(last[k].get('ctime') != v for k, v in moved.items()):   # change times macOS moved (see Data bundles, as_packed), the bytes as packed: recorded, so that the next pack reads none of them again
                    with contextlib.suppress(OSError): write_key(key_file, dict(previous, app=now, sources={k: dict(v, ctime=moved[k]) if k in moved else v for k, v in last.items()}))
                print(f'app: {out}, reused (inputs unchanged)', flush=True)
                return
    except BaseException:
        aside(); key_file.unlink(missing_ok=True)
        raise
    aside(); key_file.unlink(missing_ok=True)
    if previous is None: previous = left
    tmp = out.with_name(out.name + '.partial')
    shutil.rmtree(tmp, ignore_errors=True)
    c = tmp / 'Contents'; mac, res = c / 'MacOS', c / 'Resources'; dm = res / 'dm'
    for d in (mac, dm / 'font'): d.mkdir(parents=True)
    romfs, msl, aoc = Path(a.romfs), Path(a.msl), Path(a.aoc) if a.aoc else None
    # each source is probed on its own, as they may lie on different volumes; cp -c copies what it cannot clone, so a probe decides only the free-space check and the step line
    sib = romfs.parent / PROGRAM_ROMFS   # the RomFS of the application's other programs, beside this one's where the host mounts them by program index (hle_fs.c; scripts/pack_nup.py)
    trees, lists = {'romfs': romfs, 'aoc': aoc, 'programs': sib if sib.is_dir() else None}, {'mods': mods, 'msl': msls, 'gl': gls, 'pso': pso}
    clone = {k: bool(d) and can_clone(d, res) for k, d in trees.items()} | {k: bool(ps) and can_clone(ps[0], res) for k, ps in lists.items()}
    if is_chain_library(msl): clone['msl'] = False   # copy_msl writes it, which the free-space check below counts
    need = sum(tree_bytes(d) for k, d in trees.items() if d and not clone[k]) + sum(p.stat().st_size for k, ps in lists.items() if not clone[k] for p in ps)
    if need:
        free = vol_space.free_bytes(res)
        if need + (1 << 30) > free: raise SystemExit(f'the app needs {need / 2**30:.1f} GB on the volume of {out.parent} (no APFS clones from the build there) and {free / 2**30:.1f} GB are free')
    icon = bool(a.icon)
    if icon: step('icon'); make_icns(a.icon, res / 'AppIcon.icns')   # convert before compiling the launcher or copying multi-GB game files so an unreadable icon fails at once
    step(f'launcher and host ({"clones" if clone["romfs"] else "copies"} of the game files)')
    build_launcher(mac / EXE, minos, clang, swiftc, sdk)
    shutil.copy(a.host, mac / 'dmhost')   # data and mode, not the build's extended attributes (copy2 would carry them into the app)
    copy(mods, dm, clone['mods'])
    if tables: copy(tables, dm, False)
    if runtime:
        step('bundled NVN shader compiler')
        copy_runtime(runtime_python, runtime, res / 'nvn-compiler')
    if pairs: shutil.copyfile(pairs, dm / 'pso_pairs.tsv')   # the split's copy, for a profile without the table
    if fonts: copy(fonts, dm / 'font', False)
    if a.env_file: shutil.copyfile(a.env_file, dm / 'env.txt')
    if a.settings: (dm / 'launcher.json').write_text(json.dumps(launcher_settings(a), ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    if a.control_nacp: shutil.copyfile(a.control_nacp, res / 'control.nacp')
    msl_name = a.msl_name or shader_lib.name_of(msl)
    old_app = out if out.is_dir() else None
    took = {f[0]: f[1:] for f in inputs['files']}   # what the app's key took of each selected file
    common = [DATA_FORMAT, a.sign, str(codesign), digest(codesign), a.bundle_id or a.title_id]
    data, fresh = {}, []   # each data bundle's key, for <out.app>.key; the bundles filled in this pack, signed below
    def place(name, top, label, inputs, fill):   # one item's files: into its data bundle (made, or cloned from the old app)
        b = data_bundle(c, name)
        data[name] = hashlib.sha256(json.dumps(common + [name, top, inputs], sort_keys=True).encode()).hexdigest()
        if data_reused(old_app, previous, name, data[name], b): step(f'{label} (reused, signed)')
        else:
            step(label); data_shell(b, name, a.bundle_id or f'org.nxnative.{a.title_id.lower()}'); (b / 'Contents/Resources' / top).parent.mkdir(parents=True, exist_ok=True)
            fill(b / 'Contents/Resources' / top); fresh.append(b)
    image = msls[0] if is_chain_library(msl) and len(msls) == 1 and msls[0].suffix == '.img' else None   # an NVN game's library as one file: the app's is another file, cut from it
    read = {}   # its SHA-256, for the record (as_packed): read on a thread of its own while the app's file is written
    def fill_msl(d):   # the libraries of every program: msl/<library>, msl/p<N>/<library>
        with concurrent.futures.ThreadPoolExecutor(1) as pool:
            whole = pool.submit(digest, image) if image else None
            d.mkdir(parents=True)
            if msls: copy_msl(msl, msls, d / msl_name, clone['msl'])
            if whole: read[str(image)] = whole.result()
        if gls: copy_msl(gls[0].parent, gls, d / 'gl', clone['gl'])
        for n, _, pmsl, _, _, pmsls, _, pgls in programs:
            program_dir = d / f'p{n}'
            program_dir.mkdir()
            if pmsls: copy_msl(pmsl, pmsls, program_dir / shader_lib.name_of(pmsl), can_clone(pmsls[0], res))
            if pgls: copy_msl(pgls[0].parent, pgls, program_dir / 'gl', can_clone(pgls[0], res))
    lib_code = [digest(Path(shader_lib.__file__)), digest(Path(rfs.__file__))]   # what writes a chain library's one file
    program_lib_keys = [(n, shader_lib.name_of(pmsl), [took[str(p)] for p in pmsls + pgls]) for n, _, pmsl, _, _, pmsls, _, pgls in programs]
    place('ShaderLibraries', 'msl', 'shader libraries', [lib_code, msl_name, [took[str(p)] for p in msls + gls], program_lib_keys], fill_msl)
    if aoc: place('AddOnContent', 'aoc', 'add-on content', inventory(aoc), lambda d: copy([aoc], d, clone['aoc']))
    if pso: place('PipelineArchive', 'pso', 'pipeline archive', [took[str(p)] for p in pso], lambda d: (d.mkdir(parents=True), copy(pso, d, clone['pso'])))
    rtop = 'romfs.img' if romfs.is_file() else 'romfs'
    place('GameData', rtop, 'game files', romfs_rows, lambda d: copy([romfs], d, clone['romfs']))
    has_html = bool(a.html and Path(a.html).is_dir())
    if has_html: copy([Path(a.html)], res / 'html', False)   # the offline pages (passed as DM_HTML by the launcher and programs.tsv)
    if trees['programs']: place('GameDataPrograms', PROGRAM_ROMFS, 'other programs\' game files', inventory(sib), lambda d: copy([sib], d, clone['programs']))
    # The other programs: p<N>/ (RomFS in the data bundle GameData<N>, offline pages in Resources/p<N>/html), msl/p<N>/<library> (in ShaderLibraries), dm/p<N>/ (modules, tables), and the table of them all, which the
    # launcher makes DM_PROGRAMS (launcher.c, hle_oe.c): @R@ Resources, @C@ Contents, @S@ the app's Application Support folder
    def bundle_ref(name, top): return f'@C@/PlugIns/{name}.bundle/Contents/Resources/{top}'
    if programs:
        rows = ['# The programs of this game (dm/mac/pack_app.py; hle_oe.c DM_PROGRAMS)',
                '\t'.join(['0', 'exe=@C@/MacOS/dmhost', 'arg=@R@/dm', 'cwd=@S@',
                           f'DM_ROMFS={bundle_ref("GameData", rtop)}', f'DM_MSL_DIR={bundle_ref("ShaderLibraries", "msl")}'] +
                          (['DM_NVN_SHMAP=@R@/dm/shader_map.tsv'] if (dm / 'shader_map.tsv').is_file() else []) +
                          ([f'DM_PSO_BUNDLE={bundle_ref("PipelineArchive", "pso")}'] if pso else []) +
                          (['DM_HTML=@R@/html'] if has_html else []))]
        for n, prom, pmsl, phtml, pmods, _, ptables, _ in programs:
            pdm, ptop = dm / f'p{n}', f'p{n}/{"romfs.img" if prom.is_file() else "romfs"}'
            pdm.mkdir(parents=True); copy(pmods, pdm, can_clone(pmods[0], res)); copy(ptables, pdm, False)
            place(f'GameData{n}', ptop, f'program {n} game files', inventory(prom), lambda d, prom=prom: copy([prom], d, can_clone(prom, res)))
            has_phtml = phtml.is_dir()
            if has_phtml: (res / f'p{n}').mkdir(parents=True, exist_ok=True); copy([phtml], res / f'p{n}/html', False)
            rows.append('\t'.join([n, 'exe=@C@/MacOS/dmhost', f'arg=@R@/dm/p{n}', 'cwd=@S@',
                                   f'DM_ROMFS={bundle_ref(f"GameData{n}", ptop)}', f'DM_MSL_DIR={bundle_ref("ShaderLibraries", f"msl/p{n}")}'] +
                                  ([f'DM_NVN_SHMAP=@R@/dm/p{n}/shader_map.tsv'] if (pdm / 'shader_map.tsv').is_file() else []) +
                                  ([f'DM_HTML=@R@/p{n}/html'] if has_phtml else []) +
                                  [f'DM_PROGRAM={n}']))
        (dm / 'programs.tsv').write_text('\n'.join(rows) + '\n')
    info = info_plist(a, minos, icon)
    if a.bundle_id == ASCENSION_LATEST_BUNDLE:
        if a.title_id.upper() != '0400486024DEC000':
            raise SystemExit('Ascension requires its matching title ID')
        import ascension_scene
        ascension_scene.generate(romfs, res / 'AscensionScene')
        reference = os.environ.get('ASCENSION_UPDATE_FROM')
        if reference:
            # Check the actual signed bundle identities before signing replacements.
            old = Path(reference) / 'Contents'
            def read_ids(contents):
                return {b.name: plistlib.loads((b / 'Contents/Info.plist').read_bytes())['CFBundleIdentifier']
                        for b in (contents / 'PlugIns').glob('*.bundle')}
            original = plistlib.loads((old / 'Info.plist').read_bytes())
            if any(info[k] != original[k] for k in ('CFBundleIdentifier', 'DMTitleID')) or read_ids(old) != read_ids(c):
                raise SystemExit('Ascension update stopped because the application or data bundle IDs changed')
            if original.get('CFBundleIconName') == original.get('CFBundleIconFile') == 'Ocarina of Time':
                for filename in ('Assets.car', 'Ocarina of Time.icns'):
                    shutil.copyfile(old / 'Resources' / filename, res / filename)
                (res / 'AppIcon.icns').unlink(missing_ok=True)
                info.update(CFBundleIconName='Ocarina of Time', CFBundleIconFile='Ocarina of Time')
    info['DMModuleFiles'] = [p.name for p in mods]
    if nso_syms.audio_input_capable(mods + [module for program in programs for module in program[4]]):
        info['NSMicrophoneUsageDescription'] = f'{a.name} uses the microphone for in-game audio input.'
    if commit: info['DMCommit'] = commit
    if msl_name.startswith('b-'): info['DMChain'] = msl_name[2:]   # the library chain the app carries (a Vulkan or GL game's vk / gl has none)
    (c / 'Info.plist').write_bytes(plistlib.dumps(info))
    (c / 'PkgInfo').write_text('APPL????')
    step(f'signing ({"ad-hoc" if a.sign == "-" else a.sign})'); sign(tmp, a.sign, codesign, fresh)   # a new data bundle is read whole once; the app's signature then takes its hash
    had_old = out.exists()
    replace_app(tmp, out)
    # The large inputs as the keys took them, each with the SHA-256 of its bytes where one is known (as_packed): the app's copy's for a clone (the RomFS image, the pipeline
    # archive's files), the library image's read above, or kept from the last record when its bundle was cloned
    sealed, sources = seals(out), {}
    def note(path, row, sha):
        if sha: sources[str(path)] = {'row': row, 'ctime': moved.get(str(path), row[4]), 'sha256': sha}
    bundled = lambda name, rel: sealed.get(str(data_bundle(Path('Contents'), name) / 'Contents/Resources' / rel))
    if romfs.is_file(): note(romfs, [str(romfs), *romfs_rows[0][1:]], bundled('GameData', rtop))
    for f in pso: note(f, [str(f), *took[str(f)]], bundled('PipelineArchive', f'pso/{f.name}'))
    if image: note(image, [str(image), *took[str(image)]], read.get(str(image)) or (last.get(str(image)) or {}).get('sha256'))
    try: write_key(key_file, {'inputs': key, 'data': data, 'app': inventory(out), 'seals': sealed, 'sources': sources})
    except BaseException:
        if had_old: replace_app(tmp, out)
        else: out.rename(tmp)
        raise
    set_aside.unlink(missing_ok=True)
    shutil.rmtree(tmp, ignore_errors=True)   # the old app after a successful swap
    print(f'app: {out}', flush=True)


def parse(argv):
    ap = argparse.ArgumentParser(prog='pack_app.py', description='Pack a self-contained Mac app of a game')
    ap.add_argument('out', help='the app (<name>.app)')
    ap.add_argument('--host', required=True, help='the Mac host built for the profile')
    ap.add_argument('--patched', required=True, help='the rewritten modules (patch_nso.py output)')
    ap.add_argument('--romfs', required=True, help='the RomFS of the packed version')
    ap.add_argument('--msl', required=True, help='the Mac shader libraries: <shader>/cache/b-<chain>, <shader>/vk or gl, or an empty argument for a shaderless program')
    ap.add_argument('--msl-name', help='its folder name in the app (default: its own)')
    ap.add_argument('--tables', required=True, help='the game profile folder (shader_map.tsv and the tables beside it)')
    ap.add_argument('--runtime-python', help='bundle the NVN shader compiler with this relocatable Python installation')
    ap.add_argument('--font', required=True, help='the folder of the shared-font stand-ins (nintendo_ext.ttf)')
    ap.add_argument('--aoc', help='the DLC RomFS images or folders by index')
    ap.add_argument('--pso', help='the pipeline archive made offline for this Mac (pso_offline.py --platform macos output: <arch>.mtl4a, prebuilt.tsv)')
    ap.add_argument('--pso-pairs', help='pso_pairs.tsv for a profile that has none (the shader split\'s copy)')
    ap.add_argument('--html', help='the offline HTML pages (nx_extract --html; Resources/html, handed to the host as DM_HTML)')
    ap.add_argument('--program', action='append', help='another program of a game of several programs: index, rewritten modules, RomFS, Mac shader libraries, tables, offline pages (tab-separated)')
    ap.add_argument('--control-nacp', help='the game\'s control data (control.nacp; Resources/control.nacp, handed to the host as DM_CONTROL_NACP)')
    ap.add_argument('--env-file', help='environment switches baked in (Resources/dm/env.txt)')
    ap.add_argument('--settings', help='the game\'s launcher settings (dm/games/settings.py output; Resources/dm/launcher.json, which the Mac front end reads)')
    ap.add_argument('--title-id', required=True); ap.add_argument('--name', required=True)
    endpoint = HERE.parent / 'services/prewarm-inbox/endpoint.txt'
    ap.add_argument('--prewarm-upload-url', default=os.environ.get('DM_PREWARM_UPLOAD_URL',
                    endpoint.read_text(encoding='utf-8').strip() if endpoint.is_file() else None))
    ap.add_argument('--version'); ap.add_argument('--bundle-id'); ap.add_argument('--category'); ap.add_argument('--lang'); ap.add_argument('--marker', help='the profile\'s romfs_marker')
    ap.add_argument('--icon', help='the game icon (icon.jpg from the control data)')
    ap.add_argument('--sign', default='-', help='codesign identity (default: - = ad-hoc)')
    ap.add_argument('--key', help='the reuse record (default: <out.app>.key beside the app); one beside the app from an earlier pack moves here')
    return ap.parse_args(argv)


if __name__ == '__main__':
    pack(parse(sys.argv[1:]))
