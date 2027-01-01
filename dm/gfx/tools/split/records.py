"""Layer 0 shader keying, worker payload spooling, deduplication, pairing, and package writing."""
import collections
import hashlib
import io
import struct
import time

from romfs import open, os
from shader_binary import CTL_MAGIC, ctl_len, nvn2_ctl, red

STAGES = ['vs', 'hs', 'ds', 'gs', 'ps', 'cs']
STAGE_NAME = {
    'vs': 'vertex', 'hs': 'hull', 'ds': 'domain', 'gs': 'geometry',
    'ps': 'pixel', 'cs': 'compute', 'ts': 'task', 'ms': 'mesh', 'rt': 'raytracing',
}   # shader_map.tsv column 3
MODS_SOURCE = '/mods/'

GROUPS: list[tuple[str, str]] = []
KEY_SKIP: tuple[int, int] = (0, 0)

SpoolRef = collections.namedtuple('SpoolRef', 'path off nctl ncode digest is_nvn2 pix_reads')
SPOOL_DIR: str | None = None
_SPOOL_FH = None
_SPOOL_PATH: str | None = None
_PIXEL_READS = None


def configure_profile(groups, key_skip):
    """Set the active game profile's source group rules and control-section key-skip range."""
    global GROUPS, KEY_SKIP
    GROUPS = list(groups)
    KEY_SKIP = tuple(key_skip)


def configure_spool(spool_dir: str | None):
    """Set the worker spool directory used to keep large shader payloads out of worker IPC."""
    global SPOOL_DIR
    SPOOL_DIR = spool_dir


def key_ctl(ctl):
    """The control bytes in the key: ctl_len of them, with the profile's shader_key_skip range as zeros (the host's keys_hash does the same). Batman: Arkham Knight's engine shares one control section
    among shaders whose sections differ only in GLSLC's compile information (+0x778..+0x791, +0x7d0..+0x7e7; its shader_key_skip 0x770+0x78): masked, its 24,721 sections are 5,615"""
    c = ctl[:ctl_len(ctl)]
    if nvn2_ctl(ctl): return c[:0x30] + bytes(4) + c[0x34:]
    return c[:KEY_SKIP[0]] + bytes(KEY_SKIP[1]) + c[KEY_SKIP[0] + KEY_SKIP[1]:] if KEY_SKIP[1] and KEY_SKIP[0] + KEY_SKIP[1] <= len(c) else c


def skey(ctl, code):
    return hashlib.sha256(key_ctl(ctl) + code).hexdigest()[:16]


def _spool_close():
    global _SPOOL_FH, _SPOOL_PATH
    if _SPOOL_FH is not None:
        _SPOOL_FH.close()
        _SPOOL_FH = None
        _SPOOL_PATH = None


def _spool_digest(ctl, code):
    return hashlib.sha256(struct.pack('<II', len(ctl), len(code)) + ctl + code).digest()


def _spool_put(where, st, ctl, code):
    global _SPOOL_FH, _SPOOL_PATH, _PIXEL_READS
    if SPOOL_DIR is None: return where, st, ctl, code
    if _SPOOL_FH is None:
        spool_path = os.path.join(SPOOL_DIR, f'w{os.getpid()}_{time.monotonic_ns()}.bin')
        _SPOOL_PATH = spool_path
        _SPOOL_FH = io.open(spool_path, 'wb')
    fh = _SPOOL_FH
    off = fh.tell()
    fh.write(ctl)
    fh.write(code)
    is_nvn2 = bool(nvn2_ctl(ctl))
    pix_reads = None
    if st == 'ps':
        if _PIXEL_READS is None:
            from dmsh_meshstage import pixel_reads as _PIXEL_READS
        pix_reads = frozenset(_PIXEL_READS(code if is_nvn2 else code[0x30:]))
    return where, st, SpoolRef(_SPOOL_PATH, off, len(ctl), len(code), _spool_digest(ctl, code), is_nvn2, pix_reads), None


def _load_payload(ctl_or_ref, code, cache=None):
    if not isinstance(ctl_or_ref, SpoolRef): return ctl_or_ref, code
    if _SPOOL_FH is not None and ctl_or_ref.path == _SPOOL_PATH:
        _SPOOL_FH.flush()
    if cache is not None:
        fh = cache.get(ctl_or_ref.path)
        if fh is None:
            fh = cache[ctl_or_ref.path] = io.open(ctl_or_ref.path, 'rb')
        fh.seek(ctl_or_ref.off)
        return fh.read(ctl_or_ref.nctl), fh.read(ctl_or_ref.ncode)
    with io.open(ctl_or_ref.path, 'rb') as fh:
        fh.seek(ctl_or_ref.off)
        return fh.read(ctl_or_ref.nctl), fh.read(ctl_or_ref.ncode)


def same_shader(a, b):
    """Two copies of one key hold the same shader: the code areas are equal, and so are the control sections up to their own length (control +0x20). Pokémon Legends: Z-A's UI layout archives
    (__ArchiveShader.bnsh inside the .truiv packs) give 104 KB control sections whose stage descriptor length runs 456 bytes past their own length, and those trailing bytes differ between copies"""
    (ca, ka), (cb, kb) = a, b
    if isinstance(ca, SpoolRef) and isinstance(cb, SpoolRef) and ca.digest == cb.digest:
        return True
    if isinstance(ca, SpoolRef): ca, ka = _load_payload(ca, ka)
    if isinstance(cb, SpoolRef): cb, kb = _load_payload(cb, kb)
    if any(nvn2_ctl(c) and len(c) > 0x56 and c[0x56] == 8 for c in (ca, cb)):
        # RT entries, continuations and resources are serialized after the
        # standard key's first 0x48 control bytes. Equal keys/code can still have
        # different execution semantics. Mask only the declared section length,
        # as the runtime key does; never discard conflicting RT metadata.
        return ka == kb and ca[:0x30] + bytes(4) + ca[0x34:] == cb[:0x30] + bytes(4) + cb[0x34:]
    n = struct.unpack_from('<I', ca, 0x20)[0] if len(ca) >= 0x24 else len(ca)
    n = n if 0x760 <= n <= min(len(ca), len(cb)) else max(len(ca), len(cb))
    if nvn2_ctl(ca): return ka == kb and key_ctl(ca) == key_ctl(cb)
    o, ln = KEY_SKIP
    if ln and o + ln <= n: ca, cb = ca[:o] + ca[o + ln:n], cb[:o] + cb[o + ln:n]; n = n - ln   # shader_key_skip: the bytes the key leaves out may differ
    return ka == kb and ca[:n] == cb[:n]


def _source_tier(where):
    if where.startswith('/glslc_play/'): return 3
    if where.startswith(MODS_SOURCE): return 2
    if where.startswith(('/aoc/', '/program/')): return 1
    return 0


def merge_keys(results, registered: dict[tuple[str, str], str] | None = None):
    """Merge checked copies, keeping a verified registered source when available.

    The game's copy takes precedence over DLC, DLC over RomFS mods, and play captures cannot take an existing key.
    Otherwise keep the first copy unless the registered key, stage and source occur in the scan.
    """
    keys, preferred, pairs = {}, {}, set()
    for _, uniq, pr, _ in results:
        pairs |= pr
        for key, v in uniq.items():
            if key not in keys:
                keys[key] = v
                continue
            old = keys[key]
            if not same_shader(old[2:4], v[2:4]): red(f'key {key} is the same but the control section or code area differs ({v[0]} / {old[0]})')
            if _source_tier(v[0]) < _source_tier(old[0]):
                keys[key] = v
            elif registered and v[0] != old[0] and registered.get((key, STAGE_NAME[v[1]])) == v[0]:
                preferred.setdefault(key, v)
    # Choose after checking all copies and resolving ownership, so a preferred
    # occurrence cannot mask a conflicting copy or override game/DLC/mod precedence.
    for key, v in preferred.items():
        old = keys[key]
        if v[1] == old[1] and not v[0].startswith('/glslc_play/') and _source_tier(v[0]) == _source_tier(old[0]) and v[0].startswith('/aoc/') == old[0].startswith('/aoc/'):
            keys[key] = v
    per_src = collections.Counter(group(shader[0]) for shader in keys.values())
    return keys, pairs, per_src


def group(label):
    """source group (second half of the package file name)"""
    if label.startswith('main'): return 'main'
    for k, g in GROUPS:   # the profile's shader_groups, first match wins
        if k in label: return g
    return 'other'


def pixel_input_cover(shaders):
    """{pixel key: (control section, code area)} → a deterministic greedy cover of their generic inputs; ties take the smaller key."""
    from dmsh_meshstage import pixel_reads
    ins = {k: set(ctl.pix_reads) if isinstance(ctl, SpoolRef) else set(pixel_reads(code if nvn2_ctl(ctl) else code[0x30:])) for k, (ctl, code) in shaders.items()}
    left, cover = set().union(*ins.values()) if ins else set(), []
    while left:
        k = min(ins, key=lambda k: (-len(ins[k] & left), k)); cover.append(k); left -= ins[k]
    return cover


SINGLE_STAGE = ('#GLSLC@', '#VIPER', '#CIVBSF@', '#UE', '#MTSPK@', '#MGFX@', '#NLG', '#PGSO', '#RAW@', '#TFXO@', '#NEEDLE@', '#SNOWDROP@', '#PHYRE@', '#SUMO@', '#NVNSH@', '#D3@', '#SHAD@', '#NXSHADER@', '#NXSD@', '#NXSH@', '#SHDR#', '#TIGER@', '#SCIMITAR:', '#ANVIL_NVN2@', '#RDHS4@', '#RDHS5@', '#FXP@', '#PFX@', '#LIQUID@', '#HBH1@', '#NNDXDHSC', '#SDC@', '#BPAK@', '#NVN@', '#CPCK')   # sources whose every shader is a program of one stage: GLSLC outputs, CryEngine's CPCK caches (one stage per entry; Crysis 2 Remastered's HDR final-scene and stars pipelines did not link without the cover), Unreal's shader records, MT Framework's shader package (BNSH variations, Unity programs, MSHD and SDF pair theirs);
# Unreal Engine 3's shader caches (ue3_shaders, '#UE3@'); MonoGame's effects, whose passes may name no vertex shader and keep the one bound (Celeste: 10 of its 13 effects draw through SpriteBatch's vertex shader, which is in main); Next Level Games'
# archives (Luigi's Mansion 3 makes 5,317 programs of one stage each at boot); PlatinumGames' shader objects (Bayonetta 3: one stage each, pg_shader); control sections loose in main
# (Advance Wars 1+2: Re-Boot Camp's Bink shaders, raw_shaders), which no file pairs; YEBIS's effect file (tfxo_shaders); and Sumo's Ninty_NX descriptors and NVNsh records, one stage
# each (Team Sonic Racing: 2,116 vertex and 2,399 pixel programs, sumo_shaders); Blizzard's: Diablo III's SNO assets (d3cpk_shaders) and Diablo II: Resurrected's SHAD containers, a file per stage
# whose permutations the game binds per draw (shad_shaders); and Scimitar's material templates (forge_shaders v25/v27/v31): Assassin's Creed II binds its vertex and pixel
# programs apart (BindProgram stage bits) and pairs them at draw time, so without the cover 8 pairs failed to link, the Ubisoft logo movie's among them (a black screen with its sound)


def separable_pairs(keys, paired=()):
    """Single-stage programs (13 Sentinels: each GLSLC output becomes a program with one stage, and BindProgram's stage bits combine vertex and pixel programs per draw; Unreal combines its shaders per draw
    from the pipeline state; Bayonetta 2 / Bayonetta / Hades II: single-stage BNSH files) have their real pairs only at draw time. vs_pad uses only the union of the locations the paired pixel shaders read,
    so every single-stage vertex shader is paired with a "cover": the fewest pixel shaders whose read locations together equal those of all pixel shaders (greedy, ties go to the smaller key); padded that
    way, a vertex shader links with any pixel shader.
    All pairs would be 376 × 375 rows; the cover needs a few rows × 376.
    For BNSH sources, an unpaired pixel shader cannot draw alone on NVN and proves separable BNSH binding, so unpaired BNSH vertex shaders take a cover of the unpaired BNSH pixel shaders; a multi-stage
    BNSH game has no unpaired BNSH pixel shaders, leaving its depth-only vertex variations untouched. No single-stage vertex shader, no cover"""
    paired_vs = {v for v, _ in paired}
    paired_ps = {p for _, p in paired}
    single = [v for v in keys if keys[v][1] == 'vs' and any(s in keys[v][0] for s in SINGLE_STAGE) and '#var' not in keys[v][0]
              and not (not keys[v][0].startswith('main') and '#NXSH@' in keys[v][0] and v in paired_vs)]   # '#var': multi-stage GLSLC; MVGL <stem>_vp/_fp pairs carry real pairs while embedded main and unpaired MVGL NXSH shaders stay single-stage
    sp, cover = set(), []
    if single:
        cover = pixel_input_cover({k: (v[2], v[3]) for k, v in keys.items() if v[1] == 'ps'})
        sp = {(v, p) for v in single for p in cover}
    by_var = collections.defaultdict(set)
    for k, v in keys.items():
        if '#BNSH@' in v[0] and '#var' in v[0]: by_var[v[0]].add((v[1], k))
    for st_keys in by_var.values():
        stages = {st for st, _ in st_keys}
        if 'ps' in stages and ('vs' in stages or 'ms' in stages):
            paired_vs |= {k for st, k in st_keys if st == 'vs'}
            paired_ps |= {k for st, k in st_keys if st == 'ps'}
    single_set = set(single)
    bnsh_vs = [k for k, v in keys.items() if v[1] == 'vs' and '#BNSH@' in v[0] and k not in paired_vs and k not in single_set]
    bnsh_ps = {k: (v[2], v[3]) for k, v in keys.items() if v[1] == 'ps' and '#BNSH@' in v[0] and k not in paired_ps}
    if bnsh_vs and bnsh_ps:
        bnsh_cover = pixel_input_cover(bnsh_ps)
        sp |= {(v, p) for v in bnsh_vs for p in bnsh_cover}
        cover = list(dict.fromkeys([*cover, *bnsh_cover]))
    return sp, cover


def uniq_keys(found, registered: dict[tuple[str, str], str] | None = None):
    """Keep the first checked copy, or an equivalent occurrence from the registered map.

    Source labels order package records. A registered label can be kept only
    if that exact key, stage and source occur in this scan. Check every copy
    against the first before selecting one for the package.
    """
    uniq, preferred = {}, {}
    for shader in found:
        where, st, ctl, code = shader
        key = skey(ctl, code)
        first = uniq.setdefault(key, shader)
        if first is shader: continue
        if not same_shader(first[2:4], (ctl, code)): red(f'key {key} is the same but the control section or code area differs ({where})')
        if registered and st == first[1] and where != first[0] and registered.get((key, STAGE_NAME[st])) == where:
            preferred.setdefault(key, shader)
    uniq.update(preferred)
    return uniq


def write_packages(pkg, keys):
    """Stream sorted shader records directly into <stage>_<group>.bin without buffering whole packages in memory."""
    os.makedirs(pkg, exist_ok=True)
    for f in os.listdir(pkg):
        if f.endswith('.bin'): os.unlink(os.path.join(pkg, f))
    counts = collections.Counter(); rows = []; facts = {}; stat = collections.Counter()
    active_grp = None; writers = {}; spool_fhs = {}; written = []

    def close_writers():
        for fh in writers.values(): fh.close()
        writers.clear()
        for fh in spool_fhs.values(): fh.close()
        spool_fhs.clear()

    try:
        for key in sorted(keys, key=lambda k: (group(keys[k][0]), keys[k][0], k)):   # the same input gives byte-identical output
            where, st, raw_ctl, raw_code = keys[key]
            ctl, code = _load_payload(raw_ctl, raw_code, spool_fhs)
            grp = group(where)
            if grp != active_grp:
                close_writers()
                active_grp = grp
            name = f'{st}_{grp}.bin'
            rec = bytearray(b'BTCDBTCD' + bytes.fromhex(key) + bytes(0x28)); struct.pack_into('<2I', rec, 0x28, len(ctl), len(code)); rec += code + ctl
            if rec.find(CTL_MAGIC, 0x38) != 0x38 + len(code): red(f'key {key}: the control magic appears in the code area, dmsh_build would split the record wrongly')
            if rec.count(b'BTCDBTCD') != 1: red(f'key {key}: the record separator appears inside the record')
            if st == 'cs':
                # NVN2: the thread group at +0x58 (32 1 1 in Donkey Kong Bananza's effects); shared memory taken from +0x64, not yet seen nonzero (unverified)
                at = (0x58, 0x64) if nvn2_ctl(ctl) else (0x748, 0x754)
                x, y, z = struct.unpack_from('<3I', ctl, at[0]); sh = struct.unpack_from('<I', ctl, at[1])[0]
                if not x * y * z: red(f'compute shader {key}: control +{at[0]:#x} thread group is 0 ({where})')
                facts[key] = {'local': [x, y, z], 'shared': (sh + 15) // 16 * 16}
            fh = writers.get(name)
            if fh is None:
                path = os.path.join(pkg, name)
                fh = open(path, 'wb')
                writers[name] = fh
                written.append(path)
            fh.write(rec)
            rows.append((name, counts[name], STAGE_NAME[st], key, where)); counts[name] += 1; stat[st] += 1
    except BaseException:
        close_writers()
        for path in written:
            try: os.unlink(path)
            except OSError: pass
        raise
    else:
        close_writers()
    return rows, facts, stat


def unreadable_why(e, name):
    why = str(e).removeprefix('[RED] ') if isinstance(e, SystemExit) else f'{type(e).__name__}: {e}'
    return why if why.lstrip('/').startswith(name.lstrip('/')) else f'{name}: {why}'   # most red lines name the file already
