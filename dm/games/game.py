#!/usr/bin/env python3
# Game profiles: dm/games/<base game title ID>/game.tsv (key <TAB> values..., lines starting with # are comments) + the shader tables (and patches.py, the rewriter's patches of the game's builds) in the same folder. The shader tools, the host build, iOS packaging and the NSP script take each game's constants from here.
# Usage: game.py list (list all profiles); game.py <id> <key> [<default>] (print that key's value, for shell; without a default a missing key is an error); game.py header <id> <out.h> (generate the host's game_profile.h);
#   game.py modules <id> <folder of rewritten modules> (the modules to load from it: the build row of its main's build, else the profile's modules);
#   game.py pso-gpus (resolve iOS offline pipeline archive GPU architectures from DM_PSO_GPUS; default none);
#   game.py dir <id> (print the profile folder); game.py link <id> <link> (point a symlink at the profile folder: make cannot take paths with spaces)
#   From Python: import game; g = game.load() (takes DM_GAME; there is no default game: unset is an error that lists the profiles); game.by_title(title ID); g.get / g.words / g.int / g.builds() / g.table(file name)
# DM_GAMES_DIR (folders separated by os.pathsep: ':', ';' on Windows, where ':' is part of a drive letter; a JSON array of path strings when any folder holds os.pathsep or starts with '[',
#   or a single existing folder path even when it holds os.pathsep, e.g. a macOS folder whose Finder name holds '/') adds profile folders outside the repository, searched after dm/games:
#   the NSP script writes a provisional profile for a game without one into
#   <NSP folder>/<id>_build/profile/<id>/ and points DM_GAMES_DIR at <id>_build/profile, so the shader tools, the host build and build_ipa.sh all find it.
#   DM_GAMES_FIRST=1 searches DM_GAMES_DIR before dm/games (the NSP script's --provisional: a provisional profile for a game that has one in dm/games, to test the guesses)
import gzip, json, os, re, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
GZIP_MAGIC = b'\x1f\x8b'
MANIFEST_NAMES = ('pso_manifest.tsv.gz', 'pso_manifest.tsv')
GPU_LIST_RE = re.compile(r'(applegpu_)?g[A-Za-z0-9]+(,(applegpu_)?g[A-Za-z0-9]+)*')


def valid_gpu_list(value, *, allow_none=False):
    """Whether value is a comma-separated list of Apple GPU architectures (e.g. g19p or applegpu_g18p,g19p), optionally 'none'."""
    if allow_none and value == 'none': return True
    return bool(GPU_LIST_RE.fullmatch(value))


def ios_pso_gpus(explicit=None, *, explicit_name='--gpu / PSO_GPUS'):
    """Resolve the iOS offline pipeline archive GPU list.

    Returns the validated explicit GPU list (--gpu / PSO_GPUS / DM_PSO_GPUS when set, including '' or 'none'),
    or 'none' when unset (no offline archive bundled; the device builds its bases on first start).
    """
    if explicit is None:
        return 'none'
    ex = explicit.strip()
    if ex and not valid_gpu_list(ex, allow_none=True):
        raise ValueError(f'{explicit_name} takes GPU architectures such as g18p,g17p, or none: {ex}')
    return ex


def gzip_bytes(data):
    """Deterministic gzip (level 6, mtime=0) so appending rows leaves the compressed prefix stable for git deltas."""
    if isinstance(data, str): data = data.encode('utf-8')
    return gzip.compress(data, compresslevel=6, mtime=0)


class Game:
    def __init__(self, d):
        self.dir = Path(d).resolve(); self.id = self.dir.name; self.rows = []
        for line in (self.dir / 'game.tsv').read_text(encoding='utf-8').splitlines():
            if not line.strip() or line.lstrip().startswith('#'): continue
            c = line.split('\t'); self.rows.append((c[0].strip(), [v.strip() for v in c[1:]]))

    def values(self, key):   # every row of this key (keys such as build repeat)
        return [v for k, v in self.rows if k == key]

    def get(self, key, default=None):
        r = self.values(key)
        if r: return '\t'.join(r[0])
        if default is None: raise KeyError(f'{self.dir / "game.tsv"} has no key {key}')
        return default

    def words(self, key, default=None): return self.get(key, default).split()
    def int(self, key): return int(self.get(key), 0)
    def table(self, name): return self.dir / name

    def manifest(self):
        """The profile's prewarm seed list: prefer pso_manifest.tsv.gz when present, else pso_manifest.tsv, defaulting to .tsv.gz."""
        for name in MANIFEST_NAMES:
            p = self.dir / name
            if p.is_file(): return p
        return self.dir / MANIFEST_NAMES[0]

    @property
    def title_id(self): return int(self.get('title_id'), 16)

    def builds(self):
        """{version: {'display': display version, module name: build ID, ...}}"""
        out = {}
        for ver, disp, *mods in self.values('build'):
            out[ver] = dict([('display', disp)] + [tuple(m.split('=', 1)) for m in mods])
        return out

    def build_modules(self):
        """{main build ID: [modules]} for each build row with a main: the modules that build has, in the load order of modules (Mario Kart World: the base game's main subsdk0 sdk,
        1.8.0's main subsdk0 subsdk1 sdk). A row may name modules the profile does not load (Hades' subsdk0 and subsdk1): they stay unloaded"""
        order, out = self.words('modules'), {}
        for b in self.builds().values():
            if 'main' in b: out[b['main']] = [m for m in order if m in b]
        return out

    def modules_in(self, folder):   # the modules of the profile a version's ExeFS (or its rewritten modules' folder) holds, in load order: a game's versions may differ in modules
        folder = Path(folder)
        return [m for m in self.words('modules', 'main') if (folder / m).is_file() or (folder / f'{m}.patched.bin').is_file()]

    def pairs(self, key):   # "a=b c=d" → [(a, b), (c, d)]
        return [tuple(w.split('=', 1)) for w in self.words(key)]


def parse_games_dir(value):
    """Parse a DM_GAMES_DIR string into profile-root Paths.
    Accepts a JSON array of path strings (used when any entry holds os.pathsep or starts with '['), a single existing directory path even when it holds os.pathsep
    (Finder shows ':' in a name as '/'), or the usual os.pathsep-separated list."""
    if not value: return []
    if value.startswith('['):
        try:
            items = json.loads(value)
        except ValueError:
            items = None
        if isinstance(items, list) and all(isinstance(p, str) for p in items):
            return [Path(p) for p in items if p]
    if os.pathsep in value and Path(value).is_dir():
        return [Path(value)]
    return [Path(p) for p in value.split(os.pathsep) if p]


def join_games_dir(dirs):
    """Format profile-root directories for DM_GAMES_DIR, preserving order and dropping blanks and duplicates.
    Uses os.pathsep when every entry is plain; switches to a JSON array when any entry holds os.pathsep or starts with '['."""
    out = []
    for d in dirs:
        s = str(d) if d else ''
        if s and s not in out: out.append(s)
    if not out: return ''
    if any(os.pathsep in s or s.startswith('[') for s in out):
        return json.dumps(out)
    return os.pathsep.join(out)


def extra_dirs(env=None):   # profile folders outside the repository (DM_GAMES_DIR), searched after dm/games
    return parse_games_dir((os.environ if env is None else env).get('DM_GAMES_DIR', ''))


def search_dirs():   # dm/games, then DM_GAMES_DIR; DM_GAMES_FIRST=1 the other way round
    return extra_dirs() + [HERE] if os.environ.get('DM_GAMES_FIRST') else [HERE] + extra_dirs()


def find_dir(name):   # the profile folder of a title ID (the first of search_dirs that has it); a path is taken as is
    if os.sep in str(name): return Path(name)
    return next((d / name for d in search_dirs() if (d / name / 'game.tsv').exists()), HERE / name)


def load(name=None):
    name = name or os.environ.get('DM_GAME')
    if not name:   # there is no default game
        have = ', '.join(f'{g.id} ({g.get("name", "")})' for g in all_games())
        raise SystemExit(f'[RED] DM_GAME is not set: pick a game profile by base game title ID: {have}')
    d = find_dir(name)
    if not (d / 'game.tsv').exists():   # profile folders are named after the base game's title ID (the old names smbw / fe_engage are gone)
        have = ', '.join(f'{g.id} ({g.get("name", "")})' for g in all_games())
        raise SystemExit(f'[RED] no game profile {d / "game.tsv"} (DM_GAME / GAME take the base game title ID: {have})')
    return Game(d)


def all_games(skip=()):   # skip: profile folders left out (the NSP script's own provisional and derived profiles, which it never takes as registered ones)
    out, seen, skip = [], set(), {Path(d).resolve() for d in skip}
    for root in search_dirs():
        if not root.is_dir() or root.resolve() in skip: continue
        for d in sorted(root.iterdir()):
            if (d / 'game.tsv').exists() and d.name not in seen: seen.add(d.name); out.append(Game(d))
    return out


def by_title(tid, skip=()):
    return next((g for g in all_games(skip) if g.title_id == tid), None)


def by_build(main_id, skip=()):   # the profile whose build rows register this main build ID (a release of the same build under another title ID: the NSP script's same_build)
    return next((g for g in all_games(skip) if any(b.get('main') == main_id for b in g.builds().values())), None)


# The upscaler network (NDSR), by where the shader map found each key: the compute shaders of an NDSR pack (shader_split.py ndsr_shaders: a source ending in #NDSR@<offset>), whatever
# ships it. The pack is a library several engines carry under their own names: agl's agl_ndsr.pck (Donkey Kong Bananza, Splatoon Raiders, Mario Kart World, Nintendo Switch Sports Resort)
# and its siblings agl_ndsr_vr.pck and agl_ndsr_vr_light.pck (Ocarina of Time), Kirby Air Riders' and Fast Fusion's .ndsr files (the same 20 networks), Star Fox's nested in a VIPR container
# (Splatoon Raiders' 20), and the pack inside nn::ndve's movie file. Being named only lets the host read a shader's colour from its code; one whose colour it does not know, or a dispatch
# it cannot draw, runs as the game's (nvn_mtl.m up_mfx_color, up_mfx_encode)
UPSCALER_SOURCE = re.compile(r'#NDSR@0x[0-9a-f]+$')


def upscaler_keys(g):
    """the game's own upscaler shaders, from its shader map (shader_split.py's source column): sorted 16-digit keys, none without a map"""
    p = g.table('shader_map.tsv')
    if not p.exists(): return []
    keys = set()
    for line in p.read_text(encoding='utf-8').splitlines():
        c = line.split('\t')
        if len(c) >= 5 and c[2] == 'compute' and UPSCALER_SOURCE.search(c[4]) and re.fullmatch(r'[0-9a-f]{16}', c[3]): keys.add(c[3])
    return sorted(keys)


HEX16_RE = re.compile(r'[0-9A-Fa-f]{16}')


def _parse_hex16(raw, gid, key):
    s = raw.strip()
    if s.startswith(('0x', '0X')):
        s = s[2:]
    if not HEX16_RE.fullmatch(s):
        sys.exit(f'{gid}: {key} must be 16 hex digits: {raw}')
    return s.upper()


def _check_tsv_str(val, gid, key):
    if any(ch in val for ch in ('\t', '\n', '\r')):
        sys.exit(f'{gid}: {key} cannot contain tabs or newlines: {val!r}')
    return val


def resolve_profile(g):
    """Validate and resolve a game profile into one Python representation shared by profile_tsv, settings.py, and header."""
    pid_str = g.id
    if not HEX16_RE.fullmatch(pid_str):
        sys.exit(f'{g.id}: profile ID must be 16 hex digits: {pid_str}')
    title_id = _parse_hex16(g.get('title_id'), g.id, 'title_id')
    program_id_hex = _parse_hex16(g.get('program_id'), g.id, 'program_id')
    program_id = int(program_id_hex, 16)
    name = _check_tsv_str(g.get('name'), g.id, 'name')
    if not name.strip():
        sys.exit(f'{g.id}: name must not be empty')
    mods = g.words('modules')
    if not mods:
        sys.exit(f'{g.id}: modules must list at least one module')
    display_versions = [(b['main'], _check_tsv_str(b['display'], g.id, 'build display version'))
                        for b in g.builds().values() if 'main' in b]
    pi = g.get('present_interval', 'game')   # present interval: game = as the game sets it (as on the Switch), display = one frame per display tick
    if pi not in ('game', 'display'): sys.exit(f'{g.id}: present_interval must be game or display: {pi}')
    ft = g.get('fps_target', '0')   # frame rate cap of the rewriter's frame step (FRAME_STEP in the profile's patches.py: Tears of the Kingdom 1.4.3, Breath of the Wild 1.9.0) or of the engine's own frame limit (hle_fpslock.c): 0 = the game's own step, 30 / 60
    if ft not in ('0', '30', '60'): sys.exit(f'{g.id}: fps_target must be 0, 30 or 60: {ft}')
    fm = g.get('fps_max', '60')   # the highest rate fps_target and the player's Frame rate may take: 120 only for a game checked at that speed (hle_nvn.c fps_high)
    if fm not in ('60', '120'): sys.exit(f'{g.id}: fps_max must be 60 or 120: {fm}')
    fh = g.get('fps_hold', 'on')   # whether the frame step may hold a frame longer than the cap's vsyncs when frames come late (hle_nvn.c fstep_tick): on / off
    if fh not in ('on', 'off'): sys.exit(f'{g.id}: fps_hold must be on or off: {fh}')
    utp = g.get('ue_texture_pool', '0')   # Unreal's r.Streaming.PoolSize in MB, raised to this on the Mac (hle_uecvar.c; DM_UE_TEXTURE_POOL overrides, and turns it on for iOS): 0 = the game's own pool
    if not utp.isdigit(): sys.exit(f"{g.id}: ue_texture_pool must be megabytes (0 = the game's own pool): {utp}")
    ufc = g.get('ue_fps_cvar', 't.MaxFPS')   # the Unreal console variable the host writes fps_target into (hle_fpslock.c; found by name by the rewriter, ue_cvar.py NAMES): a game's own frame limit its settings apply to t.MaxFPS
    if not re.fullmatch(r'[A-Za-z][A-Za-z0-9_.]{0,30}', ufc): sys.exit(f'{g.id}: ue_fps_cvar must be a console variable name: {ufc}')
    ps = g.get('present_snap', 'off')   # present snapshots by default (nvn_mtl.m mtl_snap_on; DM_PRESENT_SNAP and the iOS launcher's Frame buffering override it): on / off
    if ps not in ('on', 'off'): sys.exit(f'{g.id}: present_snap must be on or off: {ps}')
    if g.get('pso_mtl4', ''): print(f'{g.id}: pso_mtl4 is ignored: Metal 4 pipelines run by default for every NVN game on Mac and iOS (DM_PSO_MTL4=0 turns them off)', file=sys.stderr)
    if g.get('pso_gpu', ''): print(f'{g.id}: pso_gpu is ignored: iOS offline pipeline archives are selected by --gpu / DM_PSO_GPUS (default none)', file=sys.stderr)
    if g.get('enc_thread', ''): print(f'{g.id}: enc_thread is ignored: Metal encoding runs on its own thread for every game (DM_NVN_ENC_THREAD=0 turns it off)', file=sys.stderr)   # a profile written before the key went (a build folder's derived one)
    cp = g.get('core_preempt', 'off')   # same-core preemption approximation (hle_thread.c): on / off
    if cp not in ('on', 'off'): sys.exit(f'{g.id}: core_preempt must be on or off: {cp}')
    ck = g.get('clock_poll', 'off')   # a loop that only reads the clock sleeps between its reads (hle_thread.c dm_clock_poll): on / off
    if ck not in ('on', 'off'): sys.exit(f'{g.id}: clock_poll must be on or off: {ck}')
    if g.get('alloc_big_align', ''): print(f'{g.id}: alloc_big_align is ignored: the host aligns StandardAllocator blocks of 64 KB or more to 64 KB for every game', file=sys.stderr)
    sf = g.get('shared_font', 'bfttf')   # what the shared-font address points at (hle_sdk16.c): bfttf = 8-byte header + TTF, ttf = the TTF alone
    if sf not in ('bfttf', 'ttf'): sys.exit(f'{g.id}: shared_font must be bfttf or ttf: {sf}')
    pl = g.get('pad_layout', 'simple')   # the virtual gamepad's first layout (DmGamepad.m; afterwards whatever the player switched to in game is kept): simple = 2D, full = 3D (D-pad, right stick, L3 / R3),
    if pl not in ('simple', 'full', 'touch'): sys.exit(f'{g.id}: pad_layout must be simple, full or touch: {pl}')   # touch = Tap (no control: every touch goes to the game's touch screen)
    sks = g.get('shader_key_skip', '')   # control-section bytes the shader keys hash as zeros, <offset>+<length> (hle_nvn.c keys_hash, shader_split.py key_ctl; Batman: Arkham Knight: GLSLC's compile information, 0x770+0x78)
    m = re.fullmatch(r'(0x[0-9a-fA-F]+|\d+)\+(0x[0-9a-fA-F]+|\d+)', sks) if sks else None
    if sks and (not m or not 0x30 <= int(m[1], 0) or not 0 < int(m[2], 0) or int(m[1], 0) + int(m[2], 0) > 0x880 or (int(m[1], 0) < 0x760 and int(m[1], 0) + int(m[2], 0) > 0x700)):   # not over +0x700..+0x75f, the code area and compute fields the tools read
        sys.exit(f'{g.id}: shader_key_skip takes <offset>+<length> within the first 0x880 bytes of the control section, past its header (+0x30) and clear of +0x700..+0x75f: {sks}')
    sko, skl = (int(m[1], 0), int(m[2], 0)) if m else (0, 0)
    if g.get('render_cond', ''): print(f'{g.id}: render_cond is ignored: the host evaluates NVN conditional rendering for every game', file=sys.stderr)   # a profile written before the key went (a build folder's derived one)
    if g.get('tex_flush_upload', ''): print(f'{g.id}: tex_flush_upload is ignored: host flush upload is on for every game with GPU-write checks', file=sys.stderr)
    if g.get('tex_copy_staging', ''): print(f'{g.id}: tex_copy_staging is ignored: submit-time buffer-to-texture snapshots cover CPU staging', file=sys.stderr)
    if g.get('tex_dirty_upload', ''): print(f'{g.id}: tex_dirty_upload is ignored: host dirty-page texture upload is on for every game (DM_NVN_DIRTY_UPLOAD=0 turns it off)', file=sys.stderr)
    iw = g.get('invalidate_wait', 'off')   # InvalidateMappedRange waits for overlapping queued GPU writes (nvn_queue.inc; DM_NVN_INVALIDATE_WAIT overrides): on / off
    if iw not in ('on', 'off'): sys.exit(f'{g.id}: invalidate_wait must be on or off: {iw}')
    if g.get('tex_dyn_slots', ''): print(f'{g.id}: tex_dyn_slots is ignored: the translator proves dynamic c2 buffer-texture slot arrays per shader', file=sys.stderr)   # a profile written before the key went (a build folder's derived one)
    if g.get('vconv_range', ''): print(f'{g.id}: vconv_range is ignored: CPU vertex conversion runs only over the vertices each draw reads for every game (DM_NVN_VCONV_RANGE=0 turns it off)', file=sys.stderr)
    if g.get('mem_map_limit', ''): print(f'{g.id}: mem_map_limit is ignored: MapPhysicalMemory enforces the application pool for every game', file=sys.stderr)
    m39 = g.get('mem_39bit', 'off')   # the game keeps tags at bit 39 and above of its pointers: the Mac keeps the guest block below 2^39 (hle_svc.c)
    if m39 not in ('on', 'off'): sys.exit(f'{g.id}: mem_39bit must be on or off: {m39}')
    sp = g.words('snowdrop_pools', '')   # Snowdrop's large, 512 KB and 64 KB page ranges in MB when the alias region cannot hold 12 GB (hle_svc.c snowdrop_pools; under 4 GB in all)
    if sp:
        try:
            sp_mb = tuple(int(x, 0) for x in sp)
            if len(sp_mb) != 3 or min(sp_mb) <= 0 or sum(sp_mb) >= 4096: raise ValueError
        except ValueError:
            sys.exit(f'{g.id}: snowdrop_pools takes the large, 512 KB and 64 KB ranges in MB, under 4 GB in all: {" ".join(sp)}')
    else:
        sp_mb = (2048, 512, 1280)
    ups = upscaler_keys(g)   # the game's own upscaler shaders, which DM_UPSCALER=metalfx (the launcher's Game's upscaler) replaces with MetalFX's spatial scaler (nvn_mtl.m up_mfx_encode)
    if g.get('draw_barriers', ''): print(f"{g.id}: draw_barriers is ignored: draw passes are ordered by the game's own barriers for every game (DM_NVN_BARRIER=full turns it off)", file=sys.stderr)
    om = g.get('op_mode', 'console')   # the operation mode reported at start (hle_oe.c dm_opmode; DM_OPMODE overrides): console = docked, handheld = touch screen in use (Super Mario Galaxy's pointer)
    if om not in ('console', 'handheld'): sys.exit(f'{g.id}: op_mode must be console or handheld: {om}')
    if pl == 'touch' and om != 'handheld': sys.exit(f'{g.id}: pad_layout touch needs op_mode handheld (the touch screen reaches the game only in handheld mode)')
    pm = g.get('perf_mode', 'follow')   # the performance mode reported (hle_oe.c): follow = the operation mode's (Boost docked, Normal handheld), boost = Boost always
    if pm not in ('follow', 'boost'): sys.exit(f'{g.id}: perf_mode must be follow or boost: {pm}')
    dmo = g.get('depth_mode', 'gl')   # the NVN depth mode the game sets, for the pipeline archive made offline (dm/gfx/tools/pso_offline.py; the host follows the game at run time): gl / zero
    if dmo not in ('gl', 'zero'): sys.exit(f'{g.id}: depth_mode must be gl or zero: {dmo}')
    api = g.get('device_api', '55.15')   # the NVN API major.minor version nvnDeviceGetInteger reports (hle_nvn.c)
    if not re.fullmatch(r'\d+\.\d+', api): sys.exit(f'{g.id}: device_api must be major.minor: {api}')
    scov = g.words('shader_covers', '')   # additional registered builds verified to be covered by shader_versions' committed tables (Hades II v655360, FIFA 23 v196608)
    if scov:
        builds, sv = g.builds(), set(g.words('shader_versions', ''))
        if bad := [v for v in scov if v not in builds]: sys.exit(f'{g.id}: shader_covers names unregistered build(s): {" ".join(bad)}')
        if dup := [v for v in scov if v in sv]: sys.exit(f'{g.id}: shader_covers repeats shader_versions: {" ".join(dup)}')
    has_sf = bool(g.get('shared_font', ''))
    has_api = bool(g.get('device_api', ''))
    return {
        'id': pid_str,
        'title_id': title_id,
        'name': name,
        'program_id': program_id,
        'modules': mods,
        'build_modules': g.build_modules(),
        'display_versions': display_versions,
        'romfs_marker': _check_tsv_str(g.get('romfs_marker'), g.id, 'romfs_marker'),
        'mem_reserve': g.int('mem_reserve'),
        'mem_alias': g.int('mem_alias'),
        'mem_alias_align': int(g.get('mem_alias_align', '0'), 0),
        'mem_stack': g.int('mem_stack'),
        'app_pool': g.int('app_pool'),
        'mem_used': int(g.get('mem_used', '0x4000000'), 0),
        'sys_resource': int(g.get('sys_resource', '0x2000000'), 0),
        'args': _check_tsv_str(g.get('game_args', ''), g.id, 'game_args'),
        'env': _check_tsv_str(g.get('game_env', ''), g.id, 'game_env'),
        'launch_param': _check_tsv_str(g.get('launch_param', ''), g.id, 'launch_param'),
        'mem_39bit': int(m39 == 'on'),
        'stdalloc_cap': int(g.get('stdalloc_cap', '0'), 0),
        'snowdrop_large': sp_mb[0] << 20,
        'snowdrop_512k': sp_mb[1] << 20,
        'snowdrop_64k': sp_mb[2] << 20,
        'present_display': int(pi == 'display'),
        'core_preempt': int(cp == 'on'),
        'clock_poll': int(ck == 'on'),
        'fps_target': int(ft),
        'fps_max': int(fm),
        'fps_hold': int(fh == 'on'),
        'ue_texture_pool': int(utp),
        'ue_fps_cvar': ufc,
        'present_snap': int(ps == 'on'),
        'shared_font_ttf': int(sf == 'ttf') if has_sf else None,
        'pad_layout': ('simple', 'full', 'touch').index(pl),
        'opmode': int(om == 'console'),
        'perf_boost': int(pm == 'boost'),
        'shader_key_skip_off': sko,
        'shader_key_skip_len': skl,
        'invalidate_wait': int(iw == 'on'),
        'upscaler_keys': ','.join(ups),
        'upscaler_n': len(ups),
        'nvn_api_major': int(api.split('.')[0]) if has_api else None,
        'nvn_api_minor': int(api.split('.')[1]) if has_api else None,
    }


_TSV_HEX_KEYS = frozenset({
    'mem_reserve', 'mem_alias', 'mem_alias_align', 'mem_stack', 'app_pool',
    'mem_used', 'sys_resource', 'stdalloc_cap', 'snowdrop_large', 'snowdrop_512k',
    'snowdrop_64k', 'shader_key_skip_off', 'shader_key_skip_len',
})

_TSV_SCALAR_KEYS = (
    'romfs_marker', 'mem_reserve', 'mem_alias', 'mem_alias_align',
    'mem_stack', 'app_pool', 'mem_used', 'sys_resource',
    'args', 'env', 'launch_param', 'mem_39bit', 'stdalloc_cap',
    'snowdrop_large', 'snowdrop_512k', 'snowdrop_64k', 'present_display',
    'core_preempt', 'clock_poll', 'fps_target', 'fps_max', 'fps_hold',
    'ue_texture_pool', 'ue_fps_cvar', 'present_snap', 'pad_layout',
    'opmode', 'perf_boost', 'shader_key_skip_off', 'shader_key_skip_len',
    'invalidate_wait', 'upscaler_keys', 'upscaler_n',
)


def profile_tsv_one(g, program=0):
    """Flat runtime game_profile.tsv section for one program, built directly from resolve_profile(g)."""
    p = resolve_profile(g)
    L = [f'[program {program}]',
         f'id\t{p["id"]}',
         f'title_id\t{p["title_id"]}',
         f'name\t{p["name"]}',
         f'program_id\t0x{p["program_id"]:016X}',
         f'modules\t{" ".join(p["modules"])}']
    for bid, ms in p['build_modules'].items():
        L.append(f'build_module\t{bid}\t{" ".join(ms)}')
    for bid, disp in p['display_versions']:
        L.append(f'display_version\t{bid}\t{disp}')
    for key in _TSV_SCALAR_KEYS:
        v = p[key]
        L.append(f'{key}\t{v:#x}' if key in _TSV_HEX_KEYS else f'{key}\t{v}')
    if p['shared_font_ttf'] is not None:
        L.append(f'shared_font_ttf\t{p["shared_font_ttf"]}')
    if p['nvn_api_major'] is not None:
        L.append(f'nvn_api_major\t{p["nvn_api_major"]}')
        L.append(f'nvn_api_minor\t{p["nvn_api_minor"]}')
    return '\n'.join(L)


def profile_tsv(g):
    """Runtime game_profile.tsv for a single- or multi-program profile (read by dm/host/game_profile.c)."""
    progs = [(0, g)] + [(int(n), load(i)) for n, i in g.pairs('programs')] if g.get('programs', '') else [(0, g)]
    hdr = f'# Generated by dm/games/game.py from {", ".join(f"{n} ({pg.id})" for n, pg in progs)}; do not edit'
    return '\n'.join([hdr, *(profile_tsv_one(pg, n) for n, pg in progs), ''])


def _c_quote(s):
    return '"' + s.replace('\\', '\\\\').replace('"', '\\"') + '"'


def _header_macros(p):
    """Ordered (macro_name, c_expr, c_type) entries for header_one() / header_multi() from resolve_profile()."""
    q = _c_quote
    u64 = lambda v: (f'{v:#x}ull', 'uint64_t ')
    i32 = lambda v: (str(v), 'int ')
    sval = lambda v: (q(v), 'const char *')
    out = [
        ('DM_GAME_ID', *sval(p['id'])),
        ('DM_GAME_TITLE_ID', *sval(p['title_id'])),
        ('DM_GAME_NAME', *sval(p['name'])),
        ('DM_GAME_PROGRAM_ID', f'0x{p["program_id"]:016X}ull', 'uint64_t '),
        ('DM_GAME_NMOD', *i32(len(p['modules']))),
        ('DM_GAME_ROMFS_MARKER', *sval(p['romfs_marker'])),
        ('DM_GAME_MEM_RESERVE', *u64(p['mem_reserve'])),
        ('DM_GAME_MEM_ALIAS', *u64(p['mem_alias'])),
        ('DM_GAME_MEM_ALIAS_ALIGN', *u64(p['mem_alias_align'])),
        ('DM_GAME_MEM_STACK', *u64(p['mem_stack'])),
        ('DM_GAME_APP_POOL', *u64(p['app_pool'])),
        ('DM_GAME_MEM_USED', *u64(p['mem_used'])),
        ('DM_GAME_SYS_RESOURCE', *u64(p['sys_resource'])),
        ('DM_GAME_ARGS', *sval(p['args'])),
        ('DM_GAME_ENV', *sval(p['env'])),
        ('DM_GAME_LAUNCH_PARAM', *sval(p['launch_param'])),
        ('DM_GAME_MEM_39BIT', *i32(p['mem_39bit'])),
        ('DM_GAME_STDALLOC_CAP', *u64(p['stdalloc_cap'])),
        ('DM_GAME_SNOWDROP_LARGE', *u64(p['snowdrop_large'])),
        ('DM_GAME_SNOWDROP_512K', *u64(p['snowdrop_512k'])),
        ('DM_GAME_SNOWDROP_64K', *u64(p['snowdrop_64k'])),
        ('DM_GAME_PRESENT_DISPLAY', *i32(p['present_display'])),
        ('DM_GAME_CORE_PREEMPT', *i32(p['core_preempt'])),
        ('DM_GAME_CLOCK_POLL', *i32(p['clock_poll'])),
        ('DM_GAME_FPS_TARGET', *i32(p['fps_target'])),
        ('DM_GAME_FPS_MAX', *i32(p['fps_max'])),
        ('DM_GAME_FPS_HOLD', *i32(p['fps_hold'])),
        ('DM_GAME_UE_TEXTURE_POOL', *i32(p['ue_texture_pool'])),
        ('DM_GAME_UE_FPS_CVAR', *sval(p['ue_fps_cvar'])),
        ('DM_GAME_PRESENT_SNAP', *i32(p['present_snap'])),
    ]
    if p['shared_font_ttf'] is not None:
        out.append(('DM_GAME_SHARED_FONT_TTF', *i32(p['shared_font_ttf'])))
    out += [
        ('DM_GAME_PAD_LAYOUT', *i32(p['pad_layout'])),
        ('DM_GAME_OPMODE', *i32(p['opmode'])),
        ('DM_GAME_PERF_BOOST', *i32(p['perf_boost'])),
        ('DM_GAME_SHADER_KEY_SKIP_OFF', f'{p["shader_key_skip_off"]:#x}', 'int '),
        ('DM_GAME_SHADER_KEY_SKIP_LEN', f'{p["shader_key_skip_len"]:#x}', 'int '),
        ('DM_GAME_INVALIDATE_WAIT', *i32(p['invalidate_wait'])),
        ('DM_GAME_UPSCALER_KEYS', *sval(p['upscaler_keys'])),
        ('DM_GAME_UPSCALER_N', *i32(p['upscaler_n'])),
    ]
    if p['nvn_api_major'] is not None:
        out += [
            ('DM_GAME_NVN_API_MAJOR', *i32(p['nvn_api_major'])),
            ('DM_GAME_NVN_API_MINOR', *i32(p['nvn_api_minor'])),
        ]
    return out


def header(g):
    """game_profile.h of a profile: one profile's constants, or with the key programs (a multi-program application packed as one game: Super Mario 3D All-Stars) a table of its programs' profiles"""
    return header_multi([(0, g)] + [(int(n), load(i)) for n, i in g.pairs('programs')]) if g.get('programs', '') else header_one(g)


def header_multi(progs):
    """One host over the programs of a multi-program application: every program's constants in one table, dm_games, and DM_GAME_* macros that read the entry of the running program
    (dm_game_cur, main.c: DM_PROGRAM, program 0 without it). progs: [(program index, profile)], program 0 first. A host switches programs by starting again (hle_oe.c), so the entry never changes in a run"""
    q = _c_quote
    rows, keys, types = [], [], {}
    for n, g in progs:
        p = resolve_profile(g)
        d = {}
        for k, expr, typ in _header_macros(p):
            d[k] = expr
            if k not in keys:
                keys.append(k); types[k] = typ
            elif types[k] != typ:
                sys.exit(f'{k}: different types among the programs')
        arrs = {
            'DM_GAME_MODULES': [q(m) for m in p['modules']],
            'DM_GAME_BUILD_MODULES': [x for bid, ms in p['build_modules'].items() for x in (q(bid), q(' '.join(ms)))],
            'DM_GAME_DISPLAY_VERSIONS': [x for bid, disp in p['display_versions'] for x in (q(bid), q(disp))],
        }
        rows.append((n, g, d, arrs))
    for k in ('DM_GAME_SHARED_FONT_TTF', 'DM_GAME_NVN_API_MAJOR', 'DM_GAME_NVN_API_MINOR'):
        if k in keys: sys.exit(f'{k}: a key behind this macro (shared_font, device_api) is tested by the preprocessor and cannot differ per program; not supported with programs')
    arr_names = ('DM_GAME_MODULES', 'DM_GAME_BUILD_MODULES', 'DM_GAME_DISPLAY_VERSIONS')
    fld = lambda k: k[len('DM_GAME_'):].lower()
    sz = {k: max(len(arrs[k]) for _, _, _, arrs in rows) for k in arr_names}
    L = [f'// Generated by dm/games/game.py from the profiles of programs {", ".join(f"{n} ({g.id})" for n, g, _, _ in rows)}; do not edit', '#pragma once', '#include <stdint.h>', '#include <stddef.h>', '#define DM_GAME_MULTI 1',
         'typedef struct { int program; ' + ' '.join(f'{types[k]}{fld(k)};' for k in keys) + ' ' + ' '.join(f'const char *{fld(k)}[{sz[k] or 1}];' for k in arr_names) + ' } dm_game_t;']
    ents = []
    for n, g, d, arrs in rows:
        ents.append('    {' + f'.program = {n}, ' + ', '.join(f'.{fld(k)} = {d[k]}' for k in keys if k in d) + ', ' + ', '.join(f'.{fld(k)} = {{{", ".join(arrs[k])}}}' for k in arr_names) + '},')
    L += ['static const dm_game_t dm_games[] __attribute__((unused)) = {', *ents, '};',
          'const dm_game_t *dm_game_cur(void);   // main.c: the entry of the program DM_PROGRAM names']
    L += [f'#define {k} (dm_game_cur()->{fld(k)})' for k in keys]
    L += [f'#define {k} {{' + ', '.join(f'dm_game_cur()->{fld(k)}[{i}]' for i in range(sz[k])) + '}' for k in arr_names]
    return '\n'.join(L + [''])


def header_one(g):
    """the host's game_profile.h: the profile constants the host uses, as macros (thin renderer over resolve_profile)"""
    p, q = resolve_profile(g), _c_quote
    src = f'dm/games/{g.id}' if g.dir.parent == HERE else str(g.dir)
    mods = ', '.join(map(q, p['modules']))
    bmods = ', '.join('{' + q(bid) + ', ' + q(' '.join(ms)) + '}' for bid, ms in p['build_modules'].items()) or '{0}'
    vers = ', '.join('{' + q(bid) + ', ' + q(disp) + '}' for bid, disp in p['display_versions'])
    L = [f'// Generated by dm/games/game.py from {src}/game.tsv; do not edit', '#pragma once']
    for k, expr, _ in _header_macros(p):
        if k == 'DM_GAME_NMOD':
            L.append(f'#define DM_GAME_MODULES {{{mods}}}')
            L.append(f'#define {k} {expr}')
            L.append(f'#define DM_GAME_BUILD_MODULES {bmods}')
        elif k == 'DM_GAME_PRESENT_DISPLAY':
            L.append(f'#define DM_GAME_DISPLAY_VERSIONS {vers}')
            L.append(f'#define {k} {expr}')
        else:
            L.append(f'#define {k} {expr}')
    L.append('')
    return '\n'.join(L)


if __name__ == '__main__':
    a = sys.argv[1:]
    if a == ['list']:
        for g in all_games(): print(f'{g.id}\t{g.title_id:016X}\t{g.get("name", "")}')
    elif len(a) == 3 and a[0] == 'header':
        out, text = Path(a[2]), header(load(a[1])); out.parent.mkdir(parents=True, exist_ok=True)
        if not (out.exists() and out.read_text() == text):   # written only when it changes: make runs this every time (the profile folder can change under the same GAME), and an unchanged header must not rebuild the host
            tmp = out.with_name(out.name + '.tmp'); tmp.write_text(text); tmp.replace(out)
    elif len(a) == 3 and a[0] == 'profile':
        out, text = Path(a[2]), profile_tsv(load(a[1])); out.parent.mkdir(parents=True, exist_ok=True)
        if not (out.exists() and out.read_text() == text):
            tmp = out.with_name(out.name + '.tmp'); tmp.write_text(text); tmp.replace(out)
    elif len(a) == 3 and a[0] == 'modules':   # the modules to load from a folder of rewritten modules: its main build's row, else all the profile's (main.c profile_modules)
        g, bid = load(a[1]), re.search(r'^# BUILD_ID\s+(\w+)', (Path(a[2]) / 'main.fixups.tsv').read_text(errors='replace'), re.M)
        print(' '.join(g.build_modules().get(bid.group(1) if bid else '', g.words('modules'))))
    elif a == ['pso-gpus']:   # iOS offline pipeline archive GPU architectures (build_ipa.sh)
        try:
            print(ios_pso_gpus(os.environ['DM_PSO_GPUS'] if 'DM_PSO_GPUS' in os.environ else None,
                               explicit_name='DM_PSO_GPUS'))
        except ValueError as e:
            sys.exit(str(e))
    elif len(a) == 2 and a[0] == 'dir':
        print(load(a[1]).dir)
    elif len(a) == 3 and a[0] == 'link':   # link → the profile folder (replaced when it points elsewhere)
        d, ln = load(a[1]).dir, Path(a[2]); ln.parent.mkdir(parents=True, exist_ok=True)
        if not (ln.is_symlink() and Path(os.readlink(ln)) == d):
            if ln.is_symlink() or ln.exists(): ln.unlink()
            ln.symlink_to(d)
    elif len(a) in (2, 3):
        print(load(a[0]).get(*a[1:]))
    else:
        sys.exit(__doc__ or 'usage: game.py list | game.py <id> <key> [<default>] | game.py header <id> <out.h> | game.py modules <id> <rewritten modules> | game.py pso-gpus | game.py dir <id> | game.py link <id> <link>')
