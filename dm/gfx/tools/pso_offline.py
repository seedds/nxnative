#!/usr/bin/env python3
# The pipeline archive made offline: the base of every shader pair, as the host's pipeline prebuild makes it on the device (pre_desc / pre_pair in dm/gfx/nvn/nvn_mtl.m), compiled on the Mac
# by metal-tt into one Metal 4 pipeline archive per GPU architecture, so an iPhone takes the bases from the app bundle instead of compiling them on its first start.
# The host matches libraries by content, so the archive serves the libraries the app ships (msl/b-<chain>); measurements are in dm/games/01007EF00011E000/README.md.
# Per pair (vertex key, pixel key) of the profile's shader_pairs.tsv and pso_pairs.tsv, read in that order with repeated lines dropped, as the host reads them:
#   · the vertex shader's pulling library <key>_bp (a vertex shader without stage inputs: its own <key>_b), entry `entry`, or `entry_z` for the near = 0 depth mode, from its reflection
#     <key>_b.json: the pulling library's under `pull` there (vertex_entry); the pixel shader's <key>_b, entry `entry` (main0); no vertex descriptor, one sample, every colour
#     attachment unspecialized
#   · left out as the host leaves them out (to the draws): a reflection of another chain version or none, a vertex shader with stage inputs and no pulling library, a vertex library that
#     writes the layer (its reflection's layer_out, dmsh_entry.py layer_out: its pipelines take an input primitive class), a pixel shader that reads the primitive ID (its reflection's
#     raster.primitive_id: the host builds its pipelines whole, since through a base every primitive reads 0), a missing library or entry point
#   · a function that declares function constants is specialized as the host's prebuild specializes it (pre_fn in nvn_mtl.m): the border colour corrections' dm_border_off set (true:
#     off), the specialization the draws that bind no sampler with a twin share (fn_off). metal-tt specializes a <key>_b or <key>_bp function, cut by dmsh_side.cut or not, and the host
#     finds that base by its specialized descriptor (checked on Ocarina of Time's libraries, macOS 27.2, metal-tt 32023); one that is not its library's first function, as a near = 0
#     game's <key>_bp main0_z, from a library of its own (needs_cut). It cannot lower a function unspecialized ("cannot lower module
#     with unresolved function constants"), and failed with "cannot find private metadata" on a side library (<key>_bx), which no base uses. A pair whose functions declare any other
#     constant is left to the device (rest_pairs.tsv), as before (HOST_CONSTANTS)
# And a compute pipeline per compute shader, which depends on its function alone (the host makes it from the function, cps_new in nvn_mtl.m; the threadgroup size is the dispatch's):
# the C rows of the profile's prewarm list (pso_manifest.tsv, recorded, in order), then every compute shader of its shader map (shader_map.tsv, stage compute), so a game whose list
# names none (a provisional profile) still has them; per shader <key>_b, entry `entry`. Left out as the host would not find them: a reflection of another chain version or none, a
# missing library or entry point, a function with a function constant other than HOST_CONSTANTS (the host builds that pipeline through the MTLDevice). One with the border corrections'
# constant is specialized as for the bases, as the host's common dispatch and its prewarm take it (cps_new_b)
# Output folder (what the app bundles as pso/, the host's DM_PSO_BUNDLE):
#   <arch>.mtl4a     one archive per GPU architecture (applegpu_g18p = A19 / A19 Pro) when it fits in one file; the host opens the one named after its device's architecture
#   <arch>-part-<NN>-of-<MM>.mtl4a   when the groups exceed one file (PART_OBJECT_BYTES, PART_BYTES, PART_PIPELINES: metal-pack's 32-bit AIR_OBJECT / section_64 offsets wrap at 4 GiB),
#                    every file carries its number and total, 01 to MM; the host opens them all and takes none of the archive's bases for granted when one is missing or does not open
#   prebuilt.tsv     what the archives cover, in the host's stamp format (pso_prebuild): chain version, depth mode, the pair lists' size and SHA-256. The host skips its prebuild when
#                    it matches and a probe of a few bases finds them in the archive
#   rest_pairs.tsv   the pairs the device still builds (only when there are any): those whose functions declare other constants, and those whose base metal-tt cannot compile
#                    (compile_isolating: found by halving the group that failed, left out of the archive with a red line each, so one such base no longer costs the whole archive)
#   archive.tsv      what was built: architectures, OS minimum, toolchain, bases, compute pipelines, prewarm files (for people and logs; the host does not read it)
#   <arch>-prewarm-<NN>.mtl4a, <arch>-prewarm-<NN>.keys, prewarm.tsv   with --prewarm-host: the prewarm lists' R and M rows' pipelines, one file per flush period of the host's
#                    prebuild tool with its index, and the tool's stamp (prewarm_host, below); the host opens them with the archive (pso_bundle_open_prewarm)
# Each archive is made again only when its compiler inputs change (key.<arch> in the work folder): the complete pipeline configuration without library locations,
# the referenced libraries' bytes, architecture, platform, minimum OS and metal-tt version. Chain/profile stamps are validated and refreshed independently.
# More bases than --batch-size are compiled in groups (batches.<arch>/<index>/ in the work folder, each cached by its own inputs, --base-jobs at a time) and merged in order with metal-pack: one metal-tt on
# Super Mario Odyssey's 32,864 bases runs an 8 GB Mac out of paging space (docs/reference/shaders.md, Bounded groups for the offline pipeline compiler). The output is the same single file,
# or uniformly numbered parts past PART_OBJECT_BYTES / PART_BYTES / PART_PIPELINES (docs/reference/shaders.md, A merged pipeline archive Metal cannot look up).
# With compute pipelines, they and the bases are separate groups (batches.<arch>/c<index>/ and <index>/) merged the same way, so new pairs leave the compute pipelines compiled, and the
# reverse. The compute groups are small (COMPUTE_BATCH) and run --jobs at a time: one metal-tt keeps about three cores busy.
# Usage: pso_offline.py --msl <b-<chain> folder> --out <folder> --work <folder> [--game <id>] [--pairs <shader_pairs.tsv> [--pairs <pso_pairs.tsv>]] [--gpu g18p[,g17p]]
#          [--depth gl|zero] [--platform ios|macos] [--os-min 27.0] [--script-only] [--batch-size N] [--shader-map <shader_map.tsv>] [--manifest <pso_manifest.tsv>] [--no-compute] [--jobs N] [--base-jobs N]
#          [--prewarm-host <Mac dmhost>]
#   --game: the profile (DM_GAMES_DIR as for game.py) whose shader_pairs.tsv and pso_pairs.tsv are the pairs, whose shader_map.tsv and pso_manifest.tsv name the compute shaders, and
#   whose depth_mode key the depth mode, unless --pairs / --shader-map / --manifest / --depth say; --no-compute: bases only; --jobs: metal-tt runs at a time for compute groups;
#   --base-jobs: metal-tt runs at a time for base groups;
#   --gpu: architectures, with or without the applegpu_ prefix (default g18p); --depth: the game's NVN depth mode (gl = near -w, NVN's default; zero = near 0, which the game sets
#   with nvnDeviceSetDepthMode: the host knows it only at run time, so the profile says it; a wrong one costs the device its own prebuild, as without the archive);
#   --os-min: the archives' system (default: for iOS the SDK's major version, e.g. 27.0; for macOS the major version this Mac runs, since the Mac app is built for the Mac that builds it).
#   A device opens only an archive of its own major version (macOS 27.2 refused archives made for 26.0 and 26.6 and opened those for 27.0 and 27.2), and builds the bases itself
#   otherwise: the SDK's version on a Mac whose system is older than its Xcode's SDK (macOS 26.6 with Xcode 27.1) left that Mac without them (GitHub issue #673)
import argparse, concurrent.futures, contextlib, ctypes, errno, filecmp, gzip, hashlib, json, os, shutil, struct, subprocess, sys, tempfile, threading, time
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', 'tools'))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import romfs, shader_lib   # the libraries may be one file (shader_lib.py), read in place; metal-tt alone needs files of its own (real_libraries)
import dmsh_abi as abi, dmsh_side
import native_c   # nvn_arch_trim.c, the host's own trimmer (trim_archive)
import vol_space   # the space metal-tt may write, with what APFS frees on demand

_PRINT_LOCK = threading.Lock()


def _say(msg):
    """Write one newline-terminated line atomically so concurrent compute workers never interleave stdout."""
    with _PRINT_LOCK:
        sys.stdout.write(msg + '\n')
        sys.stdout.flush()

# The function constants the host sets on a base or compute pipeline (nvn_mtl.m pre_fn / fn_load), by name: (index, bool or uint value). dm_border_off, dm_sparse_off and dm_sb_fits are true (almost no
# draw or dispatch binds a border twin, a sparse virtual-pool storage buffer, or a non-fitting c[0] storage buffer; shaders with SBUFU / SBUFQ do not declare dm_sb_fits); dm_bz_fc and dm_rop_fc are BLEND_FC_DYNAMIC (0x80000000) so one pulling base in the pair archive serves
# every blend and ROP state as hybrid stand-ins (hybrid_get), while steady-state pipelines specialize exact per-pipeline words (compiling dm_blend0 away at 0/0 and constant-folding per output
# otherwise); dm_mwa3_fc is false by default (matching nvn_mtl.m mwa_on: opt-in via DM_NVN_METALWA=1 after issue #3405). A pair whose functions declare another constant is left to the device (rest_pairs.tsv)
def mwa_on(platform, osmin):
    """Whether the target OS uses KK3's ballot rewrite by default (nvn_mtl.m mwa_on): off by default until a macOS 26 / iOS-verified lowering is established (issue #3405)."""
    return False


def rop_f16_for(platform):
    """The value of DM_NVN_ROP_F16 the prebuild tool runs with: the target's answer, not this Mac's. nvn_mtl.m rop_f16_need probes whether the GPU converts float colours into 16-bit
    float targets toward zero; where it does not, pixel shaders writing such a target round themselves, which sets the ROP rounding function constant (DMSH_BLEND_ROUND_FC) to include DMSH_ROUND_F16.
    Apple M4 Pro / M5 Pro / M6 Macs convert toward zero and iPhones and iPads do not (iPhone 17 Pro Max, iPad Pro M4, the Duo's A20 Pro), so a prewarm made with the Mac's own probe
    held the other variant of every base drawn into R16F / RG16F / RGBA16F, and the device compiled them (Ocarina of Time on the Duo: 59 of 60 logged misses). None: the Mac app,
    which runs on Macs like the one building"""
    return '1' if platform == 'ios' else None


def host_constants(platform='ios', osmin=None):
    return {'dm_border_off': (abi.BORDER_FC, True), 'dm_bz_fc': (abi.BLEND_ZERO_FC, abi.BLEND_FC_DYNAMIC), 'dm_rop_fc': (abi.BLEND_ROUND_FC, abi.BLEND_FC_DYNAMIC),
            'dm_pool_mark_off': (abi.POOL_MARK_FC, False), 'dm_sparse_off': (abi.SPARSE_OFF_FC, True), 'dm_sb_fits': (abi.SB_FITS_FC, 0xFFFFFFFF), 'dm_gmem_wide': (abi.GMEM_WIDE_FC, False), 'dm_mwa3_fc': (abi.MWA_FC, mwa_on(platform, osmin))}


HOST_CONSTANTS = host_constants()

def _physical_memory():
    """Physical memory in bytes, or 0 when sysconf does not report it."""
    try:
        ps, pages = os.sysconf('SC_PAGE_SIZE'), os.sysconf('SC_PHYS_PAGES')
        return ps * pages if ps > 0 and pages > 0 else 0
    except (AttributeError, OSError, ValueError):
        return 0


def _base_jobs_default(cpus=None, mem_bytes=None):
    """Default metal-tt runs at a time for groups of bases: each keeps about three cores busy and can take >2 GiB (BATCH), so cap at a third of the logical CPUs and one per 6 GiB of
    physical memory (keeping 8 GiB Macs at 1 and 16 GiB Macs at 2)."""
    c = (os.cpu_count() if cpus is None else cpus) or 3
    m = _physical_memory() if mem_bytes is None else mem_bytes
    return max(1, min(c // 3, m // (6 << 30)))


BATCH = 1000   # bases per metal-tt run: Odyssey's largest compiler lifetime footprint at this size was 2.065 GiB on an 8 GB M2
MAX_FAILED = 8   # minimum per-group failure cap before a run counts as failed (isolate / _fail_limits)
COMPUTE_BATCH = 16   # compute pipelines per metal-tt run, JOBS runs at a time: one metal-tt keeps about 2-3 cores busy: Star Fox's 233 took 268 s in 16 groups against 453 s in one run (M5 Pro, background priority, a loaded Mac)
JOBS = max(1, (os.cpu_count() or 2) // 2)
BASE_JOBS = _base_jobs_default()
# The most one archive file holds (parts_of). A metal-tt / metal-pack archive is a 64-bit Mach-O whose __AIR_DATA comes first, then __TEXT (__reflection, __vertex, __fragment / __compute,
# __descriptor, and __metallib last). Two 4 GiB limits apply:
# 1. AIR_OBJECT records (36 bytes each) store 32-bit file offsets to __reflection and the shader code sections, and Mach-O section_64.offset is uint32_t (max 4 GiB): once everything
#    before __metallib crosses 4 GiB, those offsets wrap modulo 4 GiB and Metal fails lookups ("Internal error during archive lookup").
# 2. Apple's Metal 3 MTLBinaryArchive used by MTL4CompilerTaskOptions.lookupArchives (AGX::Metal4To3ConversionUtility::convertBinaryArchives) opens files >= 4 GiB without error,
#    but silently misses any AIR_METALLIB record at file offset >= 4 GiB (macOS 27.3, Metal 32023.928, #4007), causing g_comp4 to fall back to a full MTLCompilerService XPC compile
#    (reproduced locally on M4 Pro: 0.30 ms hit at 3.94 GiB vs 44.5 ms XPC miss at 4.06 GiB; direct MTL4Archive hits at 6.7 ms). Compute batches pack after render batches, so any
#    single-part archive >= 4 GiB (e.g. Ocarina of Time's 4.27 GiB file) places its compute AIR_METALLIB entries past 4 GiB.
# Each part stays well below all ceilings: 3 GiB of pre-__metallib bytes, 3.5 GiB of total batch pieces (leaving 512 MiB headroom below the hard 4 GiB limit checked by macho_offsets_ok),
# and 64,000 pipelines. An archive within those limits stays a single <arch>.mtl4a file.
PART_OBJECT_BYTES = 3 << 30
PART_BYTES = 7 << 29
ARCHIVE_MAX_BYTES = 1 << 32
PART_PIPELINES = 64000
ARCH_TRIM = Path(__file__).resolve().parents[1] / 'nvn' / 'nvn_arch_trim.c'
COLOUR = ('pixel_format', 'write_mask', 'blending_state', 'alpha_blend_operation', 'rgb_blend_operation', 'destination_alpha_blend_factor', 'destination_rgb_blend_factor',
          'source_alpha_blend_factor', 'source_rgb_blend_factor')


def arch_name(a):   # 'g18p' → 'applegpu_g18p'
    a = a.strip()
    return a if a.startswith('applegpu_') else f'applegpu_{a}'


def pair_text(paths):
    """The pair lists as the host reads them: their bytes one after the other (shader_pairs.tsv, then pso_pairs.tsv when it exists)"""
    return b''.join(Path(p).read_bytes() for p in paths if p and Path(p).is_file())


def read_pairs(text):
    """(vertex key, pixel key) per line, in order, without empty lines, comments, # cover padding sections and repeated lines (pso_prebuild's reading)"""
    seen, out, cover = set(), [], False
    for line in text.decode('utf-8').split('\n'):
        if not line: continue
        if line.startswith('#'):
            if line.startswith('# cover') and (len(line) == 7 or line[7] in ':\t '): cover = True
            elif line.startswith('# kind:'): cover = False
            continue
        if cover or line in seen: continue
        seen.add(line); c = line.split('\t')
        if len(c) >= 2: out.append((c[0], c[1]))
    return out


def read_pairs_files(paths):
    """read_pairs across files independently so a # cover section in one file never hides a headerless later file."""
    seen, out = set(), []
    for p in paths:
        if not p or not Path(p).is_file(): continue
        for row in read_pairs(Path(p).read_bytes()):
            if row not in seen: seen.add(row); out.append(row)
    return out


def read_manifest_text(path):
    """Read a prewarm manifest that may be plain UTF-8 or gzip-compressed."""
    raw = Path(path).read_bytes()
    if raw.startswith(b'\x1f\x8b'): raw = gzip.decompress(raw)
    return raw.decode('utf-8')


def read_manifest_computes(manifests):
    """The compute shaders named by C rows in the prewarm lists (<key>_b)."""
    out = set()
    for path in manifests or ():
        if not path or not Path(path).is_file(): continue
        for line in read_manifest_text(path).split('\n'):
            c = line.rstrip('\r').split('\t')
            if len(c) >= 2 and c[0] == 'C' and c[1]: out.add(c[1])
    return out


def compute_parts(c):
    """Unpack a compute pipeline item (lib, entry) or (lib, entry, 'pool_mark_off') -> (lib, entry, pool_mark_off)."""
    return c[0], c[1], len(c) > 2 and c[2] == 'pool_mark_off'


def read_computes(maps, manifests):
    """The compute shaders by the library the host loads each from (<key>_b, as shader_load names it): the prewarm lists' C rows in their order, then the shader maps' rows of stage
    compute (column 3; the key is column 4, as shmap_load reads it), each once. Missing files are skipped"""
    out = {}
    for path, kind in [*((p, 'C') for p in manifests or ()), *((p, 'map') for p in maps or ())]:
        if not path or not Path(path).is_file(): continue
        text = read_manifest_text(path) if kind == 'C' else Path(path).read_text(encoding='utf-8')
        for line in text.split('\n'):
            c = line.rstrip('\r').split('\t')
            if kind == 'C' and len(c) >= 2 and c[0] == 'C' and c[1]: out.setdefault(c[1], None)
            elif kind == 'map' and len(c) > 3 and c[2] == 'compute' and c[3]: out.setdefault(c[3] + '_b', None)
    return list(out)


def stamp(chain, zero, text):
    """The host's prebuild stamp (pso_prebuild in nvn_mtl.m): chain version, depth mode, and the pair lists' length in bytes and SHA-256 (first 16 hex digits)"""
    return f'chain\t{chain}\ndepth\t{"near=0" if zero else "near=-w"}\npairs\t{len(text)}\t{hashlib.sha256(text).hexdigest()[:16]}\n'


def functions(path):
    """{entry name: declares function constants} of a .metallib (constants). Raises ValueError on a file it cannot read"""
    return {k: bool(v) for k, v in constants(path).items()}


def _constant_names(cnst):
    """The names in a CNST tag: a 16-bit count, then per constant its name (NUL-terminated), a type byte, a 16-bit index and a byte"""
    n, p, out = struct.unpack_from('<H', cnst, 0)[0], 2, []
    for _ in range(n):
        end = cnst.index(b'\0', p); out.append(cnst[p:end].decode()); p = end + 1 + 4
    if p > len(cnst): raise ValueError('a truncated CNST tag')
    return tuple(out)


def constants(path):
    """{entry name: the names of the function constants it declares, a tuple, empty for none} of a .metallib, from its header: the function list (NAME tags) and each function's public
    metadata (a CNST tag lists its constants). Raises ValueError on a file it cannot read"""
    with romfs.open(path, 'rb') as f: b = f.read(1 << 20)
    if b[:4] != b'MTLB' or len(b) < 0x58: raise ValueError(f'{path}: not a Metal library')
    fo, _, po, ps = struct.unpack_from('<QQQQ', b, 0x18)
    def tags(p, end):
        t = {}
        while p + 4 <= end:
            tag = b[p:p + 4]; p += 4
            if tag == b'ENDT': return t
            n = struct.unpack_from('<H', b, p)[0]; p += 2; t[tag] = b[p:p + n]; p += n
        raise ValueError(f'{path}: unterminated tag list')
    try:
        count = struct.unpack_from('<I', b, fo)[0]; p = fo + 4; names = []
        for _ in range(count):   # each entry: its size (counting the size field), then tags
            size = struct.unpack_from('<I', b, p)[0]; names.append(tags(p + 4, p + size)[b'NAME'].rstrip(b'\0').decode()); p += size
        consts, p = [], po
        for _ in range(count):   # each entry: its size (not counting the size field), then tags
            size = struct.unpack_from('<I', b, p)[0]; t = tags(p + 4, p + 4 + size); consts.append(_constant_names(t[b'CNST']) if b'CNST' in t else ()); p += 4 + size
        if p != po + ps: raise ValueError(f'{path}: public metadata does not match the function list')
    except (struct.error, KeyError, UnicodeDecodeError) as e: raise ValueError(f'{path}: unreadable function list ({e})') from e
    return dict(zip(names, consts))


def vertex_entry(vj, zero):
    """The entry point a base takes from a vertex shader's library, by its reflection vj: the shader's own (`entry`, or `entry_z` for the near = 0 depth mode) in <key>_b, and in a
    pulling library <key>_bp the name the reflection's `pull` gives that entry point (dmsh_pull.py), which is the shader's own where `pull` names none. As the host takes it
    (nvn_mtl.m: side_entry in shader_load and pre_desc)"""
    z = bool(zero and vj.get('entry_z')); own = vj['entry_z'] if z else vj.get('entry')
    pull = vj.get('pull')
    name = pull.get('entry_z' if z else 'entry') if isinstance(pull, dict) else None
    return name if isinstance(name, str) and name else own


def plan(lib_dir, chain, pairs, zero):
    """The bases the archive holds: [(vertex library, vertex entry, pixel library, pixel entry)], the pairs left to the device (function constants), and counts of the pairs left out"""
    lib_dir = romfs.Path(lib_dir); js, fns = {}, {}
    def refl(key):
        if key not in js:
            try: js[key] = json.loads((lib_dir / f'{key}_b.json').read_bytes())
            except (OSError, ValueError): js[key] = None
        return js[key]
    def fn(lib):
        if lib not in fns:
            try: fns[lib] = constants(lib_dir / f'{lib}.metallib')
            except (OSError, ValueError): fns[lib] = None
        return fns[lib]
    bases, rest, seen, left = [], [], set(), dict.fromkeys(('reflection', 'mesh', 'stage inputs', 'library', 'layer', 'primitive ID', 'entry'), 0)
    for vk, fk in pairs:
        vj, fj = refl(vk), refl(fk)
        if not vj or not fj or vj.get('chain') != chain or fj.get('chain') != chain: left['reflection'] += 1; continue
        if vj.get('mesh_stage'): left['mesh'] += 1; continue   # a mesh shader's pair (shader_split.py var_pairs, for its padding): its pipelines are mesh pipelines, built at the draw (nvn_geometry.inc mtk_pso)
        ventry = vertex_entry(vj, zero); fentry = fj.get('entry') or 'main0'
        pull = isinstance(vj.get('pull'), dict)
        if not pull and vj.get('vertex_inputs'): left['stage inputs'] += 1; continue
        if vj.get('layer_out'): left['layer'] += 1; continue
        if (fj.get('raster') or {}).get('primitive_id'): left['primitive ID'] += 1; continue
        vl, fl = vk + ('_bp' if pull else '_b'), fk + '_b'
        vf, ff = fn(vl), fn(fl)
        if vf is None or ff is None: left['library'] += 1; continue
        if ventry not in vf or fentry not in ff: left['entry'] += 1; continue
        if any(c not in HOST_CONSTANTS for c in vf[ventry] + ff[fentry]): rest.append((vk, fk)); continue   # script specializes HOST_CONSTANTS as the host does
        entries = [fentry]
        early = fj.get('entry_early')
        if early in ff and all(c in HOST_CONSTANTS for c in ff[early]):
            entries.append(early)
        for entry in entries:
            b = (vl, ventry, fl, entry)
            if b not in seen: seen.add(b); bases.append(b)
    return bases, rest, left


def plan_compute(lib_dir, chain, shaders, pool_mark_off_shaders=None):
    """The compute pipelines the archive holds, [(library, entry)] (plus (library, entry, 'pool_mark_off') for manifest C shaders declaring dm_pool_mark_off): each of shaders (<key>_b)
    with its reflection's entry; and counts of the shaders left out as the host would not find their pipeline (reflection, library, entry point, function constants)"""
    lib_dir = romfs.Path(lib_dir); pipes, seen = [], set(); left = dict.fromkeys(('reflection', 'library', 'entry', 'constants'), 0)
    for pc in shaders:
        try: j = json.loads((lib_dir / f'{pc}.json').read_bytes())
        except (OSError, ValueError): j = None
        if not isinstance(j, dict) or j.get('chain') != chain or j.get('stage', 'cs') != 'cs': left['reflection'] += 1; continue
        entry = j.get('entry') or 'main0'
        try: fs = constants(lib_dir / f'{pc}.metallib')
        except (OSError, ValueError): left['library'] += 1; continue
        if entry not in fs: left['entry'] += 1; continue
        if any(c not in HOST_CONSTANTS for c in fs[entry]): left['constants'] += 1; continue   # script specializes HOST_CONSTANTS, as cps_new looks the pipeline up
        if (pc, entry) not in seen: seen.add((pc, entry)); pipes.append((pc, entry))
        if pool_mark_off_shaders and pc in pool_mark_off_shaders and 'dm_pool_mark_off' in fs[entry]:
            pm_item = (pc, entry, 'pool_mark_off')
            if pm_item not in seen: seen.add(pm_item); pipes.append(pm_item)
    return pipes, left


# metal-tt specializes only a library's first function: the second's (Nintendo Switch Sports Resort's pulling libraries <key>_bp, entry main0_z for its near = 0 depth mode, behind
# main0, with the border corrections' constant) fails in applegpu-nt with "cannot find private metadata at offset '8'" (the second function's entry), while
# main0 of the same library specialized compiles (metal-tt 32023.922, macOS 27.2). So such a function is specialized from a library of its own, cut from its library (dmsh_side.cut,
# the bytes metallib --function-name gives): the archive serves the host's lookup through the whole library, as the base is found by its function, not by its library file
# (checked: an archive made from main0_z cut alone gives the host's specialized descriptor of main0_z in the whole library, and not main0)
def needs_cut(declared, entry):   # declared: constants() of the function's library
    return bool(declared.get(entry)) and next(iter(declared), entry) != entry


def cut_name(lib, entry): return f'{lib}@{entry}'


def cut_entries(lib_dir, bases, computes=()):
    """The functions script specializes from a library of their own (needs_cut): {(library, entry)}"""
    want, found = {(lib, e) for vl, ve, fl, fe in bases for lib, e in ((vl, ve), (fl, fe))} | {(c[0], c[1]) for c in computes}, set()
    declared = {}
    for lib, entry in want:
        if lib not in declared:
            try: declared[lib] = constants(romfs.Path(lib_dir) / f'{lib}.metallib')
            except (OSError, ValueError): declared[lib] = {}
        if needs_cut(declared[lib], entry): found.add((lib, entry))
    return found


def variant_constants(cmap, *, sparse_false=False, pool_mark_off=False):
    """Copy of cmap with dm_sparse_off=False and/or dm_pool_mark_off=True when requested."""
    if not sparse_false and not pool_mark_off: return cmap
    out = dict(cmap)
    if sparse_false and out.get('dm_sparse_off') == (abi.SPARSE_OFF_FC, True):
        out['dm_sparse_off'] = (abi.SPARSE_OFF_FC, False)
    if pool_mark_off and 'dm_pool_mark_off' in out:
        out['dm_pool_mark_off'] = (abi.POOL_MARK_FC, True)
    return out


def script(lib_dir, bases, computes=(), constants_map=None, sparse_off_false=None):
    """A Metal 4 pipelines script (metal4-pipelines-script(5), the .mtl4-json format metal-tt reads) with one render pipeline descriptor per base, and one compute pipeline descriptor per
    compute pipeline (library, entry[, 'pool_mark_off']) that names the function alone, as the host's lookup does (cps_bundle in nvn_mtl.m: no threadgroup size, no indirect command buffers).
    A function that declares constants is named through its specialization by constants_map (default HOST_CONSTANTS; a pair with other constants is not among the bases: plan), from a
    library of its own when it is not its library's first function (needs_cut). Items in sparse_off_false (('b', base) or ('c', compute)) specialize dm_sparse_off = False instead."""
    cmap = HOST_CONSTANTS if constants_map is None else constants_map
    has_sp_toggle = cmap.get('dm_sparse_off') == (abi.SPARSE_OFF_FC, True)
    libs, fns, specs, declared, pipes = {}, {}, {}, {}, []
    def fd(lib, entry, use_sparse_false=False, use_pool_mark_off=False):
        if lib not in declared:
            try: declared[lib] = constants(romfs.Path(lib_dir) / f'{lib}.metallib')
            except (OSError, ValueError): declared[lib] = {}   # plan read every base's libraries; one it could not read is not among them
        cs = declared[lib].get(entry, ())
        source = cut_name(lib, entry) if needs_cut(declared[lib], entry) else lib   # see needs_cut
        if source not in libs: libs[source] = {'label': source, 'path': str(Path(lib_dir).resolve() / f'{source}.metallib')}
        label = f'{lib}.{entry}'
        if label not in fns: fns[label] = {'label': label, 'library': f'lib:{source}', 'name': entry}
        if not cs: return f'fnd:{label}'
        sp = use_sparse_false and has_sp_toggle and 'dm_sparse_off' in cs
        pm = use_pool_mark_off and 'dm_pool_mark_off' in cs
        skey = (label, sp, pm)
        slabel = f'{label}.host' + ('.pm' if pm else '') + ('.sp' if sp else '')
        use_cmap = variant_constants(cmap, sparse_false=sp, pool_mark_off=pm)
        if skey not in specs:
            specs[skey] = {'label': slabel, 'function_descriptor': f'fnd:{label}',
                           'constant_values': [{'id_type': 'FunctionConstantIndex', 'id': {'data': i}, 'value_type': 'ConstantBool' if isinstance(v, bool) else 'ConstantUInt', 'value': {'data': v}}
                                               for i, v in sorted(use_cmap[c] for c in cs if c in use_cmap)]}
        return f'fnd:{slabel}'
    for b in bases:
        vl, ve, fl, fe = b
        sp = bool(sparse_off_false and ('b', b) in sparse_off_false)
        pipes.append({'vertex_function_descriptor': fd(vl, ve, sp), 'fragment_function_descriptor': fd(fl, fe, sp),
                      'color_attachments': [dict.fromkeys(COLOUR, 'Unspecialized') for _ in range(8)]})
    descriptors = {'render_pipeline_descriptors': pipes}
    if computes:
        descriptors['compute_pipeline_descriptors'] = [
            {'compute_function_descriptor': fd(lib, entry, bool(sparse_off_false and ('c', c) in sparse_off_false), pm)}
            for c in computes for lib, entry, pm in (compute_parts(c),)]   # none: the script of bases alone, as before
    functions_ = {'library_function_descriptors': list(fns.values())}
    if specs: functions_['specialized_function_descriptors'] = list(specs.values())   # none: the script as before, so other games' archive keys hold
    return {'libraries': list(libs.values()), 'function_descriptors': functions_, 'pipeline_descriptors': descriptors}


def write_script(path, configuration):
    """Stream the script to disk beside the previous one (<name>.partial, written again by the next run if this one is killed), which it replaces only when the two differ: an unchanged file keeps its time"""
    part = path.with_name(path.name + '.partial')
    try:
        with part.open('w', encoding='utf-8', newline='\n') as out: json.dump(configuration, out, indent=1)
        if not path.is_file() or not filecmp.cmp(path, part, shallow=False): os.replace(part, path)
    finally: part.unlink(missing_ok=True)


_ARCH_VD_EMPTY = struct.pack('<Q', 1) + struct.pack('<6Q', 0, 0, 0, 0, 1, 1) * 31
_ARCH_R_FIXED = struct.pack('<10Q', 1, 0, 0, 1, 1, 0, 0, 0, 0, 0) + struct.pack('<9Q', 263, 16, 2, 19, 19, 5, 19, 19, 5) * 8 + struct.pack('<2Q', 0, 0)
_ARCH_C_FIXED = struct.pack('<9Q', 0, 0, 0, 0, 0, 0, 0, 0, 0)


def _akb_u(h, v): h.update(struct.pack('<Q', v & 0xFFFFFFFFFFFFFFFF))


def _akb_s(h, s):
    b = (s or '').encode('utf-8')
    h.update(struct.pack('<Q', len(b)))
    if b: h.update(b)


def _akb_fn3(h, lib_tag, entry, consts):
    if consts:
        _akb_u(h, 3); _akb_u(h, len(consts))
        for idx, val in consts:
            _akb_u(h, idx)
            if isinstance(val, bool): _akb_u(h, 1); _akb_u(h, 1 if val else 0)
            else: _akb_u(h, 3); _akb_u(h, val & 0xFFFFFFFF)
        _akb_s(h, '')
    _akb_u(h, 1); _akb_s(h, lib_tag); _akb_s(h, entry)


def bundle_keys3(lib_dir, bases, computes=(), constants_map=None, tags=None, declared=None, sparse_off_false=None):
    """Canonical DMPSOIX3 uint64 keys matching nvn_mtl.m arch_key3() for pair bases and compute pipelines (using original <lib>.metallib bytes even when needs_cut compiled a cut copy).
    Items in sparse_off_false (('b', base) or ('c', compute)) are hashed with dm_sparse_off = False to match the archived fallback descriptor."""
    cmap = HOST_CONSTANTS if constants_map is None else constants_map
    if tags is None:
        tags = {name: d[:16].hex() for name, d in _library_digests(lib_dir, bases, computes).items()}
    if declared is None: declared = {}
    def fn_consts(lib, entry, use_sparse_false=False, use_pool_mark_off=False):
        if lib not in declared:
            try: declared[lib] = constants(romfs.Path(lib_dir) / f'{lib}.metallib')
            except (OSError, ValueError): declared[lib] = {}
        use_cmap = variant_constants(cmap, sparse_false=use_sparse_false, pool_mark_off=use_pool_mark_off)
        return sorted(use_cmap[c] for c in declared[lib].get(entry, ()) if c in use_cmap)
    out = []
    for b in bases:
        vl, ve, fl, fe = b
        sp = bool(sparse_off_false and ('b', b) in sparse_off_false)
        h = hashlib.sha256()
        _akb_u(h, ord('R'))
        _akb_fn3(h, tags[vl], ve, fn_consts(vl, ve, sp))
        _akb_fn3(h, tags[fl], fe, fn_consts(fl, fe, sp))
        h.update(_ARCH_VD_EMPTY); h.update(_ARCH_R_FIXED)
        v = struct.unpack('<Q', h.digest()[:8])[0]
        out.append(v or 1)
    for c in computes:
        cl, ce, pm = compute_parts(c)
        sp = bool(sparse_off_false and ('c', c) in sparse_off_false)
        h = hashlib.sha256()
        _akb_u(h, ord('C'))
        _akb_fn3(h, tags[cl], ce, fn_consts(cl, ce, sp, pm))
        h.update(_ARCH_C_FIXED)
        v = struct.unpack('<Q', h.digest()[:8])[0]
        out.append(v or 1)
    return out


def write_keys3(path, keys):
    """Write a complete DMPSOIX3 .keys index beside a bundled archive file, keeping its mtime when unchanged."""
    data = b'DMPSOIX3' + struct.pack(f'<II{len(keys)}Q', 1, len(keys), *keys)
    try:
        if path.read_bytes() == data: return
    except OSError: pass
    tmp = path.with_name(path.name + '.tmp')
    tmp.write_bytes(data); os.replace(tmp, path)


def write_changed(path, text):
    """text into path, unless the file holds it already: an unchanged file keeps its times, which the Mac app's packer keys this folder's files by (dm/mac/pack_app.py), so a run that
    found every archive reused does not make the app's pipeline archive bundle anew (5.2 GB signed again for Ocarina of Time)"""
    try:
        if path.read_text() == text: return
    except (OSError, ValueError): pass
    path.write_text(text)


def run_key(a, archs, text, osmin):
    """What a run reads, by name and time, for the run that finds nothing to do: the library's one file (its place, size and time), the pair lists, the compute shaders, the chain
    version, depth mode, architectures, platform and minimum OS, the compiler, the group size and these tools' code. archive_key reads every library the bases name (and plan every
    reflection) to say the same of an unchanged library: 26 s of each build of Ocarina of Time (33,365 bases, a 10.7 GB library) that changed nothing. None for a library in a
    folder, whose files have each their own time, and when the compiler cannot be asked: such a run goes through archive_key as before"""
    image = shader_lib.image_of(a.msl)
    if os.path.isdir(shader_lib.folder_of(a.msl)) or not os.path.isfile(image): return None
    try: tv = tool_version(a.platform)
    except SystemExit: return None
    st = os.stat(image)
    here = Path(__file__).resolve().parents[2]   # dm/: this file, and what it imported from the repository (the library readers, the cut, the ABI and its header, the profile reader)
    loaded = [Path(f).resolve() for f in (getattr(m, '__file__', None) for m in list(sys.modules.values())) if f]
    code = sorted({str(f) for f in loaded if f.is_relative_to(here)} | {str(Path(abi.HEADER).resolve())})
    # Replacement and same-sized writes can preserve mtime. As in romfs._resolve, inode and ctime make those go through the content-based archive_key instead of reusing stale GPU code.
    inputs = {'format': 2, 'image': [os.path.realpath(image), st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns], 'pairs': hashlib.sha256(text).hexdigest(),
              'computes': None if a.no_compute else read_computes(a.shader_map, a.manifest),
              'manifest_computes': None if a.no_compute else sorted(read_manifest_computes(a.manifest)), 'depth': a.depth, 'archs': archs, 'platform': a.platform, 'os_min': osmin, 'toolchain': tv,
              'batch': a.batch_size, 'parts': [a.part_pipelines or PART_PIPELINES, PART_BYTES, PART_OBJECT_BYTES], 'code': [[os.path.relpath(f, here), hashlib.sha256(Path(f).read_bytes()).hexdigest()] for f in code]}
    return hashlib.sha256(json.dumps(inputs, sort_keys=True).encode()).hexdigest()


def outputs(out, work, archs):
    """What a run left: each file of the output folder that is its own (not the prewarm pipelines, and not AppleDouble detritus) by size and time, and each architecture's key"""
    files = {f.name: [f.stat().st_size, f.stat().st_mtime_ns] for f in sorted(out.iterdir()) if f.is_file() and not f.name.startswith('._') and '-prewarm-' not in f.name and f.name != 'prewarm.tsv'}
    return {'files': files, 'keys': {arch: (work / f'key.{arch}').read_text() if (work / f'key.{arch}').is_file() else None for arch in archs}}


def run_reused(work, key, out, archs, most=0, trim=''):
    """Whether the last run had this key (run_key) and its outputs are as it left them → the note to print for each architecture, or None"""
    try: last = json.loads((work / 'run.key').read_text())
    except (OSError, ValueError): return None
    try:
        if not key or not isinstance(last, dict) or last.get('key') != key or last.get('outputs') != outputs(out, work, archs): return None
        files = {arch: published_parts(out, work, arch, most, trim=trim) for arch in archs}
        if any(k is None for k in last['outputs']['keys'].values()) or not all(files.values()): return None
        if not all(f.with_suffix('.keys').is_file() for flist in files.values() for f in flist): return None
        return [f'pso_offline: {arch}: reused ({files_note(files[arch])}), the library and the lists as at the last run' for arch in archs]
    except (OSError, KeyError, TypeError, AttributeError): return None


def _library_digests(lib_dir, bases, computes=()):
    """Map sorted library stem -> SHA-256 digest bytes of the original <lib>.metallib bytes (read on 8 threads)."""
    def digest(name):
        lib = hashlib.sha256()
        with romfs.open(os.path.join(lib_dir, f'{name}.metallib'), 'rb') as f:
            while chunk := f.read(1 << 20): lib.update(chunk)
        return lib.digest()
    names = sorted({lib for vl, _, fl, _ in bases for lib in (vl, fl)} | {c[0] for c in computes})
    if not names: return {}
    with concurrent.futures.ThreadPoolExecutor(8) as pool:   # the libraries read and hashed on a few threads, their digests taken in order: the same key
        return dict(zip(names, pool.map(digest, names)))


def library_digest(lib_dir, bases, computes=(), digests=None):
    """The bytes metal-tt consumes: a profile/chain stamp does not change when the same shaders are rebuilt by another Metal compiler."""
    names = sorted({lib for vl, _, fl, _ in bases for lib in (vl, fl)} | {c[0] for c in computes})
    if digests is None: digests = _library_digests(lib_dir, bases, computes)
    h = hashlib.sha256()
    for name in names: h.update(name.encode() + b'\0'); h.update(digests[name])
    return h.hexdigest()


def space_needed(bases):   # what metal-tt is let start with, an estimate: its temporary files (TMPDIR, one .airp per base) and the archive (about 41 KB per base at 15,767 bases); Cruis'n Blast's 33,858 bases failed with 366 MB free
    return max(2 << 30, bases * (96 << 10))


def clear_temporaries(work):   # what a failed or killed metal-tt leaves in its TMPDIR (the work folder)
    for pat in ('translate-*', '*.airp', 'multiple-functions-input-*.metallib', 'specialize-*.metallib', 'function-constants-specialization-*.airc', 'applegpu-nt-*.out'):
        for f in work.glob(pat):
            shutil.rmtree(f) if f.is_dir() else f.unlink(missing_ok=True)


def archive_key(configuration, libraries, arch, platform, osmin, toolchain):
    """Identity of metal-tt's inputs, independent of chain labels and library locations.

    The generated configuration includes all entry points and pipeline settings; the
    library digest covers every referenced file's name and bytes. Only absolute
    library paths are replaced: moving identical inputs cannot change the GPU code.
    Version this format if a future input is not represented here. Legacy keys miss
    once; runtime stamps are rewritten even when the compiled archive is reused.
    """
    config = dict(configuration, libraries=[dict(lib, path=lib['label'] + '.metallib') for lib in configuration['libraries']])
    inputs = {'format': 1, 'configuration': config, 'libraries': libraries,
              'arch': arch, 'platform': platform, 'os_min': osmin, 'toolchain': toolchain}
    digest = hashlib.sha256()
    for chunk in json.JSONEncoder(sort_keys=True, separators=(',', ':')).iterencode(inputs):
        digest.update(chunk.encode())
    return digest.hexdigest()


def sdk(platform):
    return 'iphoneos' if platform == 'ios' else 'macosx'


def tool_version(platform):
    r = subprocess.run(['xcrun', '-sdk', sdk(platform), 'metal-tt', '-version'], capture_output=True, text=True)
    if r.returncode: raise SystemExit(f'[RED] pso_offline: metal-tt is not available ({(r.stderr or r.stdout).strip()}); install the Metal toolchain: xcodebuild -downloadComponent MetalToolchain')
    return r.stdout.strip().splitlines()[0]


def os_min_default(platform):
    cmd = ['sw_vers', '-productVersion'] if platform == 'macos' else ['xcrun', '-sdk', sdk(platform), '--show-sdk-version']
    v = subprocess.run(cmd, capture_output=True, text=True, check=True).stdout.strip()
    return v.split('.')[0] + '.0'


def compile_archive(js, part, work, arch, platform, osmin, count):
    """One compiler invocation, with its temporaries on the work volume. Never publish a failed output."""
    part.unlink(missing_ok=True)
    clear_temporaries(work)
    need, free = space_needed(count), vol_space.free_bytes(work)
    if free < need: sys.exit(f'[RED] pso_offline: {free / 2**30:.1f} GB free on the volume of {work}, metal-tt needs about {need / 2**30:.0f} GB for {count} bases: free some space and run again')
    cmd = ['xcrun', '-sdk', sdk(platform), 'metal-tt', '-arch', arch, f'-{platform}-version-min', osmin, str(js), '-o', str(part)]
    log_path = work / f'metal-tt.{arch}.log'
    with log_path.open('w') as log:
        r = subprocess.run(cmd, stdout=log, stderr=subprocess.STDOUT, env=dict(os.environ, TMPDIR=str(work)))
    if r.returncode or not part.is_file() or not part.stat().st_size:
        free = vol_space.raw_free_bytes(work)   # what was really left as it failed, not what APFS could still free
        clear_temporaries(work); part.unlink(missing_ok=True)
        text = f'[RED] pso_offline: metal-tt failed for {arch} (exit {r.returncode})'
        if free < 1 << 30: sys.exit(f'{text} ({free / 2**30:.1f} GB free on the volume of {work} when it failed: likely out of disk space): {log_path.read_text()[-2000:]}')
        raise CompileFailed(f'{text}: {log_path.read_text()[-2000:]}')   # with room on the volume: the caller looks for the pipelines it stops on (compile_isolating)


class CompileFailed(Exception): pass


def pair_of(base):   # a base's pair as the pair lists name it: its libraries are <vertex key>_bp or _b and <pixel key>_b
    return base[0].rsplit('_', 1)[0], base[2].rsplit('_', 1)[0]


SPARSE_FALLBACK_TAG = '# sparse-fallback-v1'


def failed_file(work, arch): return Path(work) / f'failed.{arch}.tsv'


def sparse_fallback_file(work, arch): return Path(work) / f'sparse_fallback.{arch}.tsv'


def read_failed(work, arch):
    """The pipelines a compile left out (compile_isolating), kept beside its key so that a reused archive still names them: ([base], [compute pipeline])"""
    f = failed_file(work, arch); bases, computes = [], []
    if not f.is_file(): return bases, computes
    for ln in f.read_text().splitlines():
        if not ln or ln.startswith('#'): continue
        row = ln.split('\t')
        (bases if row[0] == 'base' else computes).append(tuple(row[1:]))
    return bases, computes


def failed_needs_sparse_retry(work, arch):
    """True when a cached batch/archive failed before dm_sparse_off fallback existed and should be retried once without invalidating clean cached batches."""
    f = failed_file(work, arch)
    if not f.is_file(): return False
    lines = f.read_text().splitlines()
    return bool(lines) and lines[0] != SPARSE_FALLBACK_TAG


def write_failed(work, arch, bases, computes):
    f = failed_file(work, arch)
    if bases or computes:
        f.write_text(SPARSE_FALLBACK_TAG + '\n' + ''.join('\t'.join(('base', *b)) + '\n' for b in bases) + ''.join('\t'.join(('compute', *c)) + '\n' for c in computes))
    else: f.unlink(missing_ok=True)


def read_sparse_fallback(work, arch):
    """The pipelines compiled with dm_sparse_off = False after a dm_sparse_off = True compiler crash: set of ('b', base) / ('c', compute)."""
    f = sparse_fallback_file(work, arch); items = set()
    if not f.is_file(): return items
    for ln in f.read_text().splitlines():
        if not ln or ln.startswith('#'): continue
        row = ln.split('\t')
        if row[0] == 'base' and len(row) == 5: items.add(('b', tuple(row[1:])))
        elif row[0] == 'compute' and len(row) in (3, 4): items.add(('c', tuple(row[1:])))
    return items


def write_sparse_fallback(work, arch, items):
    f = sparse_fallback_file(work, arch)
    if not items: f.unlink(missing_ok=True); return
    rows = sorted(('base', *x) if k == 'b' else ('compute', *x) for k, x in items)
    f.write_text(''.join('\t'.join(r) + '\n' for r in rows))


def _base_fns(b): return ((b[0], b[1]), (b[2], b[3]))


def _record_batch_outcome(bases, failed_bases, known_bad, ever_clean):
    """Update cross-batch function failure tracking from one batch's outcome: any function that compiled cleanly in at least one base is removed from known_bad; any function seen
    only in failed bases is added so later batches pre-test its bases alone before running a full-batch compile."""
    bad_set = set(failed_bases)
    clean_fns = {fn for b in bases if b not in bad_set for fn in _base_fns(b)}
    ever_clean |= clean_fns
    known_bad -= clean_fns
    if bad_set:
        fail_fns = {fn for b in bad_set for fn in _base_fns(b)}
        known_bad |= fail_fns - ever_clean


def pack_pieces(pieces, dst, work, arch, platform):
    """Combine one or more compiled archive pieces into dst (moving a single piece directly, else merging with metal-pack). Raises IsolateFailed on merge failure."""
    if len(pieces) == 1:
        os.replace(pieces[0], dst)
        return
    log_path = work / f'metal-pack.{arch}.log'
    with log_path.open('a') as log:
        r = subprocess.run(['xcrun', '-sdk', sdk(platform), 'metal-pack', '-nthreads', '1', *map(str, pieces), '-o', str(dst)],
                           stdout=log, stderr=subprocess.STDOUT, env=dict(os.environ, TMPDIR=str(work)))
    if r.returncode or not dst.is_file() or not dst.stat().st_size:
        dst.unlink(missing_ok=True)
        raise IsolateFailed(f'[RED] pso_offline: metal-pack failed for {arch} (exit {r.returncode}): {log_path.read_text()[-2000:]}')


def _item_fns(item):
    kind, x = item
    return _base_fns(x) if kind == 'b' else ((x[0], x[1]),)


def compile_isolating(lib_dir, bases, computes, js, part, work, arch, platform, osmin, known_bad=None, ever_clean=None, sparse_fallbacks=None, sparse_bad_fns=None):
    """compile_archive on the bases and compute pipelines; when metal-tt fails with room on the volume, the pipelines it cannot compile are found and left out, and the rest
    compiled. → (bases left out, compute pipelines left out), with their reason printed as each is isolated. One pipeline the GPU compiler stops on ends the whole run (PRAGMATA's pixel
    shader c4ac3ca598cea32e, or its Apple9 g15/g16 RAGreedy SplitEditor crashes), which cost the app its archive. Found by halving: batch libraries are staged
    once, each clean half's archive is kept and merged with metal-pack instead of recompiling clean pipelines, and bases referencing a function that failed alone earlier (within the same
    batch or in an earlier batch, known_bad) are verified alone before compiling further subtrees so repeated shaders skip redundant crashes and bisections. When a single isolated
    pipeline fails under dm_sparse_off = true, retry it once with dm_sparse_off = false (semantically identical on non-sparse draws; works around Apple LLVM RegisterCoalescer crashes,
    GitHub issue #4112) and merge the recovered piece into the archive, recording recovered items in sparse_fallbacks and their sparse-declaring functions in sparse_bad_fns. A single
    pipeline is tried alone before it is named, and a run in which nothing compiles, a failure does not repeat alone, or too many pipelines fail (_fail_limits) is the tool's failure
    and stops as before"""
    cmap = host_constants(platform, osmin)
    can_sparse_fb = cmap.get('dm_sparse_off') == (abi.SPARSE_OFF_FC, True)
    iso_dir = Path(work) / f'isolate.{arch}'
    shutil.rmtree(iso_dir, ignore_errors=True)
    real_dir = real_libraries(lib_dir, bases, work, computes)
    declared_cache = {}
    def fn_has_sparse(lib, entry):
        if lib not in declared_cache:
            try: declared_cache[lib] = constants(romfs.Path(lib_dir) / f'{lib}.metallib')
            except (OSError, ValueError): declared_cache[lib] = {}
        return 'dm_sparse_off' in declared_cache[lib].get(entry, ())
    def item_has_sparse(item):
        return can_sparse_fb and any(fn_has_sparse(lib, entry) for lib, entry in _item_fns(item))
    items = [('b', b) for b in bases] + [('c', c) for c in computes]
    fallback_items = set()
    if sparse_bad_fns and can_sparse_fb:
        for it in items:
            if any(fn in sparse_bad_fns for fn in _item_fns(it)) and item_has_sparse(it):
                fallback_items.add(it)
    piece_n = [0]
    def item_desc(item):
        kind, x = item
        return f'the base of {" + ".join(pair_of(x))} ({x[0]}.{x[1]}, {x[2]}.{x[3]})' if kind == 'b' else f'the compute pipeline of {x[0]}.{x[1]}' + (' (dm_pool_mark_off=true)' if len(x) > 2 else '')
    def run(sub, extra_sparse=None):
        sp = fallback_items if not extra_sparse else (fallback_items | extra_sparse)
        sb, sc = [x for k, x in sub if k == 'b'], [x for k, x in sub if k == 'c']
        cfg = script(real_dir, sb, sc, cmap, sparse_off_false=sp) if sp else script(real_dir, sb, sc, cmap)
        write_script(js, cfg)
        try: compile_archive(js, part, work, arch, platform, osmin, len(sub)); return None
        except CompileFailed as e: return str(e)
    def recover(item, why):
        if item in fallback_items or not item_has_sparse(item): return why
        why2 = run([item], extra_sparse={item})
        if why2 is not None: return why2
        fallback_items.add(item)
        if sparse_bad_fns is not None:
            ec = ever_clean if ever_clean is not None else set()
            sparse_bad_fns.update(fn for fn in _item_fns(item) if fn_has_sparse(*fn) and fn not in ec)
        _say(f'pso_offline: {arch}: compiled {item_desc(item)} with dm_sparse_off=false after compiler failure ({compiler_line(why)})')
        return None
    def save_piece():
        iso_dir.mkdir(parents=True, exist_ok=True)
        dst = iso_dir / f'{piece_n[0]:05d}.mtl4a'; piece_n[0] += 1
        os.replace(part, dst)
        return dst
    def report_bad(item, why):
        _say(f'[RED] pso_offline: {arch}: metal-tt cannot compile {item_desc(item)} ({compiler_line(why)}): left out of the archive, the device builds it')
    try:
        bad = isolate(
            items, run,
            on_start=lambda n: _say(f'pso_offline: {arch}: metal-tt failed on {n} pipelines, isolating ...'),
            on_bad=report_bad,
            recover=recover,
            save_piece=save_piece,
            merge_pieces=lambda ps: pack_pieces(ps, part, work, arch, platform),
            item_fns=lambda it: _base_fns(it[1]) if it[0] == 'b' else (),
            known_bad=known_bad,
            ever_clean=ever_clean,
        )
    except IsolateFailed as e: sys.exit(str(e))
    finally:
        shutil.rmtree(iso_dir, ignore_errors=True)
        clear_real_libraries(work)
    bad_items = {it for it, _ in bad}
    bad_bases = [x for (k, x), _ in bad if k == 'b']
    bad_computes = [x for (k, x), _ in bad if k == 'c']
    if sparse_fallbacks is not None:
        sparse_fallbacks.update(it for it in fallback_items if it not in bad_items)
    if known_bad is not None and ever_clean is not None:
        clean_bases = [b for b in bases if ('b', b) not in bad_items and ('b', b) not in fallback_items]
        _record_batch_outcome(clean_bases + bad_bases, bad_bases, known_bad, ever_clean)
    return bad_bases, bad_computes


class IsolateFailed(Exception): pass


def compiler_line(why):   # metal-tt's own line of a failure, without compile_archive's lead
    lines = why.splitlines()
    return next((ln for ln in lines if 'ERROR' in ln or 'error' in ln), lines[-1] if lines else '').split('): ', 1)[-1].strip()[:200]


def _fail_limits(count, max_failed=None, max_total=None):
    """Per-group failure caps for isolate(): unexpected (bisected) failures allow at least MAX_FAILED and up to 5% of large groups (50 per 1,000), while total failures including
    pre-tested known-bad repeats allow up to 25% of large groups (250 per 1,000) so clustered shader crashes do not discard healthy batches while systemic breakage still aborts."""
    mf = max(MAX_FAILED, count // 20) if max_failed is None else max_failed
    mt = max(mf, count // 4) if max_total is None else max_total
    return mf, mt


def isolate(items, run, *, on_start=None, on_bad=None, recover=None, save_piece=None, merge_pieces=None, max_failed=None, max_total=None, item_fns=None, known_bad=None, ever_clean=None):
    """The items run(items) cannot compile, [(item, why)], found by halving; run returns None when its items compiled, else why not. A half that compiles is clean, so the other holds
    a failure; a single item is tried alone before it is named. When recover(item, why) is given, a single failing item is offered to recover before being recorded bad; returning None
    means recover compiled that item (leaving its output ready for save_piece when merge_pieces is used). When save_piece and merge_pieces are given, each clean half's archive is kept
    and merged at the end instead of recompiling all clean items; otherwise the last run is of every item but those. When item_fns is given, functions seen only in failed items are
    tracked in known_bad (excluding ever_clean) both across and within a group so later items referencing them are pre-tested alone instead of repeating crashes and bisections. Raises
    IsolateFailed, its text saying why, when the failure does not repeat on one item alone, when more than max_failed bisected or max_total total items fail, or when nothing compiles
    (metal-tt itself, not a pipeline)"""
    mf, mt = _fail_limits(len(items), max_failed, max_total)
    kb = known_bad if known_bad is not None else set()
    ec = ever_clean if ever_clean is not None else set()
    bad, bisect_bad = [], [0]
    pieces, compiled, recovered = [], [False], [0]

    def mark_clean(indices):
        if not item_fns: return
        fns = {fn for i in indices for fn in item_fns(items[i])}
        ec.update(fns)
        kb.difference_update(fns)

    def try_recover(i, why):
        if not recover or recover(items[i], why) is not None:
            return False
        compiled[0] = True
        recovered[0] += 1
        if save_piece: pieces.append(save_piece())
        return True

    def record_bad(i, why, *, from_known=False, lead=None):
        bad.append((i, why))
        if on_bad: on_bad(items[i], why)
        if item_fns:
            kb.update(fn for fn in item_fns(items[i]) if fn not in ec)
        if not from_known:
            bisect_bad[0] += 1
            if bisect_bad[0] > mf:
                raise IsolateFailed((lead or why) + f'\n[RED] pso_offline: more than {mf} pipelines of one group fail')
        if len(bad) > mt:
            raise IsolateFailed((lead or why) + f'\n[RED] pso_offline: more than {mt} pipelines of one group fail')

    def pretest(indices, lead=None):
        if not item_fns or not kb: return indices
        kept = []
        for i in indices:
            fns = item_fns(items[i])
            if any(fn in kb for fn in fns):
                why = run([items[i]])
                if why is None:
                    kept.append(i)
                    ec.update(fns)
                    kb.difference_update(fns)
                elif not try_recover(i, why):
                    record_bad(i, why, from_known=True, lead=lead)
            else:
                kept.append(i)
        return kept

    remaining = pretest(list(range(len(items))))
    if not remaining:
        if compiled[0]:
            if merge_pieces: merge_pieces(pieces)
            elif recovered[0]:
                out = {i for i, _ in bad}
                again = run([x for i, x in enumerate(items) if i not in out])
                if again is not None: raise IsolateFailed(again)
            return [(items[i], why) for i, why in bad]
        raise IsolateFailed(bad[0][1] if bad else '[RED] pso_offline: metal-tt failed: no pipeline to compile')
    first = run([items[i] for i in remaining])
    if first is None:
        mark_clean(remaining)
        if pieces:
            if save_piece: pieces.append(save_piece())
            if merge_pieces: merge_pieces(pieces)
        elif not merge_pieces and recovered[0]:
            out = {i for i, _ in bad}
            again = run([x for i, x in enumerate(items) if i not in out])
            if again is not None: raise IsolateFailed(again)
        return [(items[i], why) for i, why in bad]
    if len(remaining) == 1:
        if try_recover(remaining[0], first):
            if merge_pieces: merge_pieces(pieces)
            return [(items[i], why) for i, why in bad]
        raise IsolateFailed(first)
    if on_start: on_start(len(remaining))

    def keep(indices):
        compiled[0] = True
        if save_piece: pieces.append(save_piece())
        mark_clean(indices)

    def search(sub, why, tested=False):   # sub (indices) fails as a whole; tested=True when run([items[i] for i in sub]) already failed
        if len(sub) == 1:
            if not tested:
                why = run([items[sub[0]]])
                if why is None: raise IsolateFailed(first + '\n[RED] pso_offline: the failure does not repeat on one pipeline alone')
            if not try_recover(sub[0], why):
                record_bad(sub[0], why, from_known=False, lead=first)
            return
        mid = len(sub) // 2
        left_sub, right_sub = sub[:mid], sub[mid:]
        left = run([items[i] for i in left_sub])
        if left is None:
            keep(left_sub)
            search(right_sub, why, tested=False)   # the failure is in the other half
            return
        search(left_sub, left, tested=True)
        if len(right_sub) == 1:
            i = right_sub[0]
            known = bool(item_fns and kb and any(fn in kb for fn in item_fns(items[i])))
            right = run([items[i]])
            if right is None: keep(right_sub)
            elif not try_recover(i, right): record_bad(i, right, from_known=known, lead=first)
            return
        right_cand = pretest(right_sub, lead=first)
        if not right_cand: return
        right = run([items[i] for i in right_cand])
        if right is None: keep(right_cand)
        else: search(right_cand, right, tested=True)

    search(remaining, first, tested=True)
    if not compiled[0]: raise IsolateFailed(first)
    if merge_pieces:
        merge_pieces(pieces)
    else:
        out = {i for i, _ in bad}
        again = run([x for i, x in enumerate(items) if i not in out])   # not empty: something compiled
        if again is not None: raise IsolateFailed(again)
    return [(items[i], why) for i, why in bad]


def publish(src, dst):
    """Move src to dst atomically, also across volumes: on EXDEV copies data beside dst as <name>.partial (no copy2/chflags), replaces dst, then removes src."""
    src, dst = Path(src), Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    try: os.replace(src, dst); return
    except OSError as e:
        if e.errno != errno.EXDEV: raise
    part = dst.with_name(dst.name + '.partial')
    try: shutil.copyfile(src, part); os.replace(part, dst)
    except BaseException: part.unlink(missing_ok=True); raise
    src.unlink(missing_ok=True)


def local_scratch_root(need=0):
    """A local folder for metal-tt / metal-pack scratch: WORK (the NSP script's scratch folder for its child tools), else the system's temporary folder,
    the first not on vol_space.SLOW_SCRATCH_FS with at least need free bytes, or None."""
    for root in ((os.environ.get('WORK') or '').strip(), tempfile.gettempdir()):
        if root and Path(root).is_dir() and vol_space.fs_type(root) not in vol_space.SLOW_SCRATCH_FS and vol_space.free_bytes(root) >= need:
            return Path(root)
    return None


class Scratch:
    """Lazy per-step local scratch for a work folder on vol_space.SLOW_SCRATCH_FS (network SMB/NFS, FSKit exFAT/FAT).

    Persistent caches (run.key, key.<arch>, batches.<arch>/, prewarm/) stay in --work so warm builds copy nothing and every completed batch is immediately durable.
    Only active metal-tt and metal-pack steps allocate a bounded temporary subdir under WORK (else the system's temporary folder) and remove it as soon as the step ends.
    With --work on an SMB share, metal-tt, air-tt and applegpu-nt hung in kernel state U paging files there (Mario Kart World; docs/reference/packing.md)."""
    def __init__(self, work):
        self.work = Path(work)
        self.fs = vol_space.fs_type(self.work)
        self.slow = self.fs in vol_space.SLOW_SCRATCH_FS
        self._lock = threading.Lock()
        self._root = None
        self._warned = False

    def __enter__(self): return self
    def __exit__(self, *_): self.close()

    def close(self):
        with self._lock:
            root, self._root = self._root, None
        if root is not None: shutil.rmtree(root, ignore_errors=True)

    def sub(self, name, need=0):
        """A fresh local subdir for one compile or merge step needing `need` bytes, or None when work is already local or no local volume has room."""
        if not self.slow: return None
        with self._lock:
            if self._root is not None:
                if vol_space.free_bytes(self._root) >= need:
                    d = self._root / name; shutil.rmtree(d, ignore_errors=True); d.mkdir(parents=True)
                    return d
                if not self._warned:
                    self._warned = True
                    _say(f'[RED] pso_offline: local scratch ({self._root}) has less than {need / 2**30:.1f} GB free: {name} runs on {self.fs} ({self.work}) and may hang on a network share')
                return None
            base = local_scratch_root(need)
            if base is None:
                if not self._warned:
                    self._warned = True
                    _say(f'[RED] pso_offline: {self.work} is on {self.fs} and neither WORK nor {tempfile.gettempdir()} has {need / 2**30:.1f} GB free for local scratch: metal-tt works on {self.fs} and may hang on a network share')
                return None
            self._root = Path(tempfile.mkdtemp(prefix='pso_offline-', dir=base))
            _say(f'pso_offline: {self.work} is on {self.fs}: compiler scratch runs locally ({self._root})')
            d = self._root / name; d.mkdir(parents=True)
            return d


def real_libraries(lib_dir, bases, work, computes=()):
    """Where metal-tt finds the bases' libraries: it takes file paths, so the libraries of one file, libraries on a slow/network volume (vol_space.SLOW_SCRATCH_FS),
    and the functions specialized from a library of their own (needs_cut) get a temporary folder of what this compile reads, which clear_real_libraries removes after it:
    a local folder's library is linked there, one of a single file or a slow/network folder copied. An archive whose key still holds compiles nothing and gets none"""
    cuts = cut_entries(lib_dir, bases, computes)
    folder = os.path.isdir(lib_dir)
    slow_lib = folder and vol_space.fs_type(lib_dir) in vol_space.SLOW_SCRATCH_FS
    if folder and not cuts and not slow_lib: return lib_dir
    real = Path(work) / 'libraries'; shutil.rmtree(real, ignore_errors=True); real.mkdir(parents=True)
    for name in sorted({lib for vl, _, fl, _ in bases for lib in (vl, fl)} | {c[0] for c in computes}):
        if folder and not slow_lib: (real / f'{name}.metallib').symlink_to(Path(lib_dir).resolve() / f'{name}.metallib'); continue
        with romfs.open(os.path.join(lib_dir, f'{name}.metallib'), 'rb') as f, open(real / f'{name}.metallib', 'wb') as o: shutil.copyfileobj(f, o)
    for lib, entry in sorted(cuts):   # a function specialized from a library of its own (needs_cut)
        (real / f'{cut_name(lib, entry)}.metallib').write_bytes(dmsh_side.cut((real / f'{lib}.metallib').read_bytes(), {entry})[1])
    return real


def clear_real_libraries(work): shutil.rmtree(Path(work) / 'libraries', ignore_errors=True)


def compile_batch(lib_dir, bases, work, arch, platform, osmin, toolchain, computes=(), scratch=None, known_bad=None, ever_clean=None, sparse_bad_fns=None, digests=None):
    """Cache one bounded group by its actual libraries and descriptors; also used for an isolated pilot. The pipelines it left out are in read_failed(work, arch)"""
    work.mkdir(parents=True, exist_ok=True)
    configuration = script(lib_dir, bases, computes, host_constants(platform, osmin))
    js = work / 'bases.mtl4-json'
    key = archive_key(configuration, library_digest(lib_dir, bases, computes, digests=digests), arch, platform, osmin, toolchain)
    del configuration
    dst, kf = work / f'{arch}.mtl4a', work / f'key.{arch}'
    if dst.is_file() and dst.stat().st_size and kf.is_file() and kf.read_text().strip() == key and not failed_needs_sparse_retry(work, arch):
        return dst, True
    kf.unlink(missing_ok=True)
    run_work = scratch.sub(f'batch-{arch}-{work.name}', space_needed(len(bases) + len(computes))) if scratch else None
    try:
        cdir = run_work or work
        cjs = cdir / 'bases.mtl4-json' if run_work else js
        part = cdir / f'{arch}.mtl4a.partial'
        sparse_fb = set()
        fb, fc = compile_isolating(lib_dir, bases, computes, cjs, part, cdir, arch, platform, osmin,
                                   known_bad=known_bad, ever_clean=ever_clean, sparse_fallbacks=sparse_fb, sparse_bad_fns=sparse_bad_fns)
        write_failed(work, arch, fb, fc)
        write_sparse_fallback(work, arch, sparse_fb)
        publish(part, dst); kf.write_text(key + '\n')
    finally:
        if run_work is not None: shutil.rmtree(run_work, ignore_errors=True)
    return dst, False


def groups_of(bases, computes, batch_size, compute_size=COMPUTE_BATCH):
    """The groups compile_batches compiles, [(folder name, bases, compute pipelines)]: the bases in groups of batch_size (00001, ...), then the compute pipelines in groups of compute_size
    of their own (c00001, ...), so that a change to either leaves the other's groups as they are. 0: one group of each"""
    groups = []
    for prefix, items, size in (('', bases, batch_size), ('c', computes, compute_size)):
        size = size or len(items) or 1
        for index, start in enumerate(range(0, len(items), size), 1):
            group = items[start:start + size]
            groups.append((f'{prefix}{index:05d}', group if not prefix else [], group if prefix else []))
    return groups


def part_name(arch, n, total=1):   # file n (from 1) of an archive in total files: <arch>.mtl4a when total == 1, else <arch>-part-01-of-<total>.mtl4a ... -part-<total>-of-<total>.mtl4a;
    # every part carries the count so any missing file (including part 1 or part 2 of 2) is detected and older hosts never partially open part 1 (nvn_mtl.m arch_plan / pso_bundle_open)
    return f'{arch}.mtl4a' if total == 1 else f'{arch}-part-{n:02d}-of-{total:02d}.mtl4a'


def pre_metallib_bytes(path):
    """Bytes before __TEXT,__metallib in a metal-tt / metal-pack 64-bit Mach-O archive (the region addressed by 32-bit AIR_OBJECT and section_64 offsets, max 4 GiB).
    Falls back to file size for non-Mach-O inputs (such as synthetic unit-test files)."""
    size = path.stat().st_size
    try:
        with path.open('rb') as f:
            hdr = f.read(32)
            if len(hdr) < 32: return size
            magic, _, _, _, ncmds, sizeofcmds, _, _ = struct.unpack('<IIIIIIII', hdr)
            if magic != 0xFEEDFACF or sizeofcmds > size - 32: return size
            cmds = f.read(sizeofcmds)
        pos = 0
        for _ in range(ncmds):
            if pos + 8 > len(cmds): break
            cmd, cmdsize = struct.unpack_from('<II', cmds, pos)
            if cmdsize < 8 or pos + cmdsize > len(cmds): break
            if cmd == 0x19 and cmdsize >= 72:   # LC_SEGMENT_64
                segname, _, _, _, _, _, _, nsects, _ = struct.unpack_from('<16sQQQQIIII', cmds, pos + 8)
                if segname.rstrip(b'\0') == b'__TEXT':
                    spos = pos + 72
                    for _ in range(nsects):
                        if spos + 80 > pos + cmdsize: break
                        sectname, _, _, _, offset = struct.unpack_from('<16s16sQQI', cmds, spos)
                        if sectname.rstrip(b'\0') == b'__metallib': return offset
                        spos += 80
            pos += cmdsize
    except OSError:
        pass
    return size


def macho_offsets_ok(path):
    """Whether total file size is under 4 GiB (ARCHIVE_MAX_BYTES, required for MTLBinaryArchive / lookupArchives AIR_METALLIB offsets) and every __TEXT section's 32-bit section_64.offset
    matches its 64-bit file offset (detects a 4 GiB uint32_t wrap in metal-pack output); size is checked even on non-Mach-O inputs."""
    try:
        size = path.stat().st_size
        if size >= ARCHIVE_MAX_BYTES: return False
        with path.open('rb') as f:
            hdr = f.read(32)
            if len(hdr) < 32: return True
            magic, _, _, _, ncmds, sizeofcmds, _, _ = struct.unpack('<IIIIIIII', hdr)
            if magic != 0xFEEDFACF or sizeofcmds > size - 32: return True
            cmds = f.read(sizeofcmds)
        pos = 0
        for _ in range(ncmds):
            if pos + 8 > len(cmds): break
            cmd, cmdsize = struct.unpack_from('<II', cmds, pos)
            if cmdsize < 8 or pos + cmdsize > len(cmds): break
            if cmd == 0x19 and cmdsize >= 72:   # LC_SEGMENT_64
                segname, vmaddr, _, fileoff, _, _, _, nsects, _ = struct.unpack_from('<16sQQQQIIII', cmds, pos + 8)
                if segname.rstrip(b'\0') == b'__TEXT':
                    spos = pos + 72
                    for _ in range(nsects):
                        if spos + 80 > pos + cmdsize: break
                        _, _, addr, _, offset = struct.unpack_from('<16s16sQQI', cmds, spos)
                        if addr - vmaddr + fileoff != offset: return False
                        spos += 80
            pos += cmdsize
    except OSError:
        return False
    return True


def trim_state(platform):
    """What a published archive depends on besides its pipelines: '' when it stays whole, else the trimmer's digest. The reuse records hold it, so turning the switch or fixing the
    trimmer publishes again from the cached groups, which stay whole (metal-pack refuses trimmed ones). The Mac's archives only: no iPhone has opened a trimmed one yet (nvn_mtl.m
    arch_trim_on has the same condition)"""
    if platform != 'macos' or os.environ.get('DM_PSO_ARCH_TRIM') == '0': return ''
    return 'trim-' + hashlib.sha256(ARCH_TRIM.read_bytes()).hexdigest()[:12]


def trim_archive(src, dst, platform):
    """Whether dst now holds src, an archive about to be published, without its shader bitcode, which no lookup reads and is half of it (dm/gfx/nvn/nvn_arch_trim.c, what the host does to
    the files it writes; src may be dst). Not when src is not exactly as that code expects: the whole one is published then"""
    if not trim_state(platform): return False
    if src != dst and dst.is_file() and dst.stat().st_size > 0 and dst.stat().st_mtime_ns >= src.stat().st_mtime_ns: return True
    lib = native_c.load(ARCH_TRIM)
    if lib is None: return False
    lib.arch_trim.argtypes = (ctypes.c_char_p, ctypes.c_char_p)
    lib.arch_trim.restype = ctypes.c_char_p
    tmp = dst.with_name(dst.name + '.tmp')
    why = lib.arch_trim(os.fsencode(src), os.fsencode(tmp))
    if not why and not macho_offsets_ok(tmp): why = b'the copy has wrong offsets'
    if why:
        tmp.unlink(missing_ok=True); _say(f'pso_offline: {src.name} keeps its shader bitcode ({why.decode()})')
        return False
    os.replace(tmp, dst)
    return True


def parts_of(pieces, counts, most=0):
    """The groups' pieces (in group order) in runs of at most PART_OBJECT_BYTES of pre-__metallib bytes, PART_BYTES of piece bytes, and PART_PIPELINES (most, when given) of
    pipelines (counts, one per piece), one file each; a piece larger than a part has one of its own"""
    chunks, size, obj, n, most = [], 0, 0, 0, most or PART_PIPELINES
    for p, c in zip(pieces, counts):
        b, ob = p.stat().st_size, pre_metallib_bytes(p)
        if not chunks or size + b > PART_BYTES or obj + ob > PART_OBJECT_BYTES or n + c > most:
            chunks.append([]); size = obj = n = 0
        chunks[-1].append(p); size += b; obj += ob; n += c
    return chunks


def parts_record(work, arch): return work / f'parts.{arch}'


def parts_text(n, most=0, trim=''):   # parts.<arch>: how many files, by which limits, trimmed by which trimmer (trim_state)
    return '\t'.join([str(n), str(most or PART_PIPELINES), str(PART_BYTES), str(PART_OBJECT_BYTES), *filter(None, [trim])]) + '\n'


def published_parts(out, work, arch, most=0, legacy_pipelines=None, trim=''):
    """The archive's files as the last run published them (parts.<arch> in the work folder), [] when one is missing, an extra file sits beside them, the limits or the trim changed,
    or a pre-parts single file exceeds any limit (merged again from the cached groups). legacy_pipelines is passed only by main() (not run_reused) to allow reusing a pre-parts single file."""
    single = out / part_name(arch, 1)
    extra = [f for f in out.glob(f'{arch}-part-*.mtl4a') if f.is_file()]
    try: n, *limits = parts_record(work, arch).read_text().split()
    except OSError:
        if legacy_pipelines is None or most or extra or trim or legacy_pipelines > PART_PIPELINES: return []
        if not single.is_file() or single.stat().st_size > PART_BYTES or pre_metallib_bytes(single) > PART_OBJECT_BYTES or not macho_offsets_ok(single): return []
        return [single]
    if not n.isdigit() or int(n) < 1 or parts_text(n, most, trim).split()[1:] != limits: return []
    total = int(n)
    files = [out / part_name(arch, i, total) for i in range(1, total + 1)]
    if total == 1 and extra: return []
    if total > 1 and (single.is_file() or {f.name for f in extra} != {f.name for f in files}): return []
    return files if all(f.is_file() for f in files) else []


def files_note(files):   # '820 MB', or '16012 MB in 4 files'
    return f'{sum(f.stat().st_size for f in files) / 2**20:.0f} MB' + (f' in {len(files)} files' if len(files) > 1 else '')


def compile_batches(lib_dir, bases, work, part, arch, platform, osmin, toolchain, batch_size, computes=(), jobs=1, compute_size=COMPUTE_BATCH, part_pipelines=0, scratch=None, sparse_fallbacks=None, base_jobs=1, digests=None):
    """Limit compiler input size, then combine every completed group into the usual single archive, or into one file per part (parts_of) when the groups exceed a part; returns
    (failed_bases, failed_computes, partials, chunk_items) where partials holds [part] for one file or part_name(arch, 1..total, total) + '.partial' beside it for the caller to publish.

    This bounds input count, not memory: a single pipeline can still exceed Apple's compiler resources.
    On M2, merged archives passed archive-only lookups of two synthetic pipelines and all 32,864 Odyssey bases.
    Other workloads and compiler versions can have different resource use.
    The groups of bases run base_jobs at a time, the compute groups, small, jobs at a time, each in its own folder (its TMPDIR).
    """
    groups = groups_of(bases, computes, batch_size, compute_size); total = len(groups); names = {name for name, _, _ in groups}
    known_bad, ever_clean, sparse_bad_fns = set(), set(), set()   # cross-batch failure and dm_sparse_off fallback tracking for base batches
    sparse_fb_all, fb_lock = set(), threading.Lock()   # base groups run on several threads: each starts from a snapshot of what finished ones learned and merges its outcome on completion
    stopped = threading.Event()   # a group failed: unstarted groups exit before running metal-tt
    for old in [*(work / f'batches.{arch}').glob('[0-9]*'), *(work / f'batches.{arch}').glob('c[0-9]*')]:   # the groups of a longer list than this one
        if old.name not in names: shutil.rmtree(old)
    def one(kind, index, kind_total, name, group, cgroup):
        if stopped.is_set(): raise concurrent.futures.CancelledError(name)
        _say(f'pso_offline: {arch}: {kind} batch {index}/{kind_total}: {f"{len(group)} bases" if group else f"{len(cgroup)} compute pipelines"}, compiling or checking cache')
        with fb_lock: kb, ec, sbf = (set(known_bad), set(ever_clean), set(sparse_bad_fns)) if group else (None, None, None)
        bdir = work / f'batches.{arch}' / name
        try: piece, reused = compile_batch(lib_dir, group, bdir, arch, platform, osmin, toolchain, cgroup, scratch=scratch, known_bad=kb, ever_clean=ec, sparse_bad_fns=sbf, digests=digests)
        except BaseException:
            stopped.set(); raise
        _say(f'pso_offline: {arch}: {kind} batch {index}/{kind_total}: ready ({"reused" if reused else "compiled"})')
        fb, fc = read_failed(bdir, arch)
        sfb = read_sparse_fallback(bdir, arch)
        reused_sparse = set()
        if reused and group and sfb:
            checked = {}
            for k, b in sfb:
                if k != 'b': continue
                for lib, entry in _base_fns(b):
                    if lib not in checked:
                        try: checked[lib] = constants(romfs.Path(lib_dir) / f'{lib}.metallib')
                        except (OSError, ValueError): checked[lib] = {}
                    if 'dm_sparse_off' in checked[lib].get(entry, ()): reused_sparse.add((lib, entry))
        with fb_lock:
            sparse_fb_all.update(sfb)
            if group:
                sfb_bases = {x for k, x in sfb if k == 'b'}
                _record_batch_outcome([b for b in group if b not in sfb_bases], fb, known_bad, ever_clean)
                sparse_bad_fns.update(reused_sparse if reused else (sbf or ()))
                sparse_bad_fns.difference_update(ever_clean)
        return piece, fb, fc
    def run_pool(kind, work_groups, workers):
        if not work_groups: return []
        with concurrent.futures.ThreadPoolExecutor(max(1, workers)) as pool:   # a failed group stops unstarted ones; pieces and failures stay in group order
            futures = [pool.submit(one, kind, i, len(work_groups), *g) for i, g in enumerate(work_groups, 1)]
            results, first_err, cancelled_err = [], None, None
            try:
                for f in futures:
                    try: results.append(f.result())
                    except concurrent.futures.CancelledError as e:
                        if cancelled_err is None: cancelled_err = e
                    except BaseException as e:
                        if first_err is None: first_err = e
            except BaseException:
                stopped.set(); raise
            if first_err is not None: raise first_err
            if cancelled_err is not None: raise cancelled_err
            return results
    base_groups, compute_groups = [g for g in groups if g[1]], [g for g in groups if not g[1]]
    results = run_pool('render', base_groups, base_jobs) + run_pool('compute', compute_groups, jobs)
    pieces = [p for p, _, _ in results]
    failed = ([b for _, fb, _ in results for b in fb], [c for _, _, fc in results for c in fc])
    if sparse_fallbacks is not None: sparse_fallbacks.update(sparse_fb_all)
    all_groups = base_groups + compute_groups
    chunks = parts_of(pieces, [len(g[1]) + len(g[2]) for g in all_groups], part_pipelines)
    failed_b, failed_c = set(failed[0]), set(failed[1])
    chunk_items, pos = [], 0
    for chunk in chunks:
        c_bases, c_computes = [], []
        for _, gb, gc in all_groups[pos:pos + len(chunk)]:
            c_bases.extend(b for b in gb if b not in failed_b)
            c_computes.extend(c for c in gc if c not in failed_c)
        chunk_items.append((c_bases, c_computes)); pos += len(chunk)
    outs = [part] if len(chunks) == 1 else [part.with_name(part_name(arch, n, len(chunks)) + '.partial') for n in range(1, len(chunks) + 1)]
    for p in outs: p.unlink(missing_ok=True)
    need, free = max(2 << 30, sum(p.stat().st_size for p in pieces)), vol_space.free_bytes(work)
    if free < need: sys.exit(f'[RED] pso_offline: {free / 2**30:.1f} GB free before merging; need at least {need / 2**30:.1f} GB')
    print(f'pso_offline: {arch}: merging {total} batches' + (f' into {len(chunks)} files, at most {PART_OBJECT_BYTES / 2**30:g} GiB code/data, {PART_BYTES / 2**30:g} GiB total, and {part_pipelines or PART_PIPELINES} pipelines each'
                                                         if len(chunks) > 1 else ''), flush=True)
    log_path = work / f'metal-pack.{arch}.log'; log_path.unlink(missing_ok=True)
    try:
        for ci, (chunk, dst) in enumerate(zip(chunks, outs)):
            chunk_bytes = sum(p.stat().st_size for p in chunk)
            mdir = scratch.sub(f'merge-{arch}-{ci:02d}', chunk_bytes + max(2 << 30, chunk_bytes)) if scratch else None
            try:
                if mdir is not None:
                    staged = mdir / 'in'; staged.mkdir()
                    inputs = []
                    for pi, p in enumerate(chunk):
                        sp = staged / f'{pi:05d}.mtl4a'; shutil.copyfile(p, sp); inputs.append(sp)
                    out_path, tmp_dir, mlog = mdir / dst.name, mdir, mdir / f'metal-pack.{arch}.log'
                else:
                    staged, inputs, out_path, tmp_dir, mlog = None, chunk, dst, work, log_path
                cmd = ['xcrun', '-sdk', sdk(platform), 'metal-pack', '-nthreads', '1', *map(str, inputs), '-o', str(out_path)]
                with mlog.open('a') as log:   # every file's merge, so a failed one keeps the lines of those before it
                    r = subprocess.run(cmd, stdout=log, stderr=subprocess.STDOUT, env=dict(os.environ, TMPDIR=str(tmp_dir)))
                if mdir is not None and mlog.is_file():
                    with log_path.open('ab') as dst_log: dst_log.write(mlog.read_bytes())
                if r.returncode or not out_path.is_file() or not out_path.stat().st_size:
                    sys.exit(f'[RED] pso_offline: metal-pack failed for {arch} (exit {r.returncode}): {log_path.read_text()[-2000:]}')
                if not macho_offsets_ok(out_path):
                    sz = out_path.stat().st_size
                    sys.exit(f'[RED] pso_offline: metal-pack output for {arch} exceeded 32-bit archive offset limits ({sz / 2**30:.2f} GiB)')
                if staged is not None: shutil.rmtree(staged, ignore_errors=True)
                if mdir is not None: shutil.copyfile(out_path, dst)
            finally:
                if mdir is not None: shutil.rmtree(mdir, ignore_errors=True)
    except BaseException:
        for p in outs: p.unlink(missing_ok=True)
        raise
    return (*failed, outs, chunk_items)


# The prewarm lists' pipelines (--prewarm-host): the R rows' bases, which have a vertex layout, and the M rows' native task / mesh pipelines (metal-tt takes a mesh pipeline descriptor
# as it takes a render one; pso_offline.py's own plan leaves the mesh pairs out, as they have no base). The pair archive above holds neither, so a device built every listed one
# itself at its first start's prepare step, and kept it in its own archive, which it refuses after an OS update (iPhone 17, iOS 27.2.1: 121 files "not usable"). A base with a vertex
# layout depends on the descriptor pso_desc makes from a row's pipeline key and the shader's reflection, which only the host knows, so the host exports them without compiling any
# pipeline (nvn_mtl.m mtl_pso_prebuild_tool with DM_PSO_PREBUILD=export): it writes prewarm_export.json (the descriptors grouped by shader pair with each pipeline's arch_key and library
# SHA-256 digests) and prewarm.tsv in seconds. pso_offline.py then splits those descriptors into sequential batches of --batch-size, caches each batch by content hash (descriptor JSON,
# referenced library SHA-256s, arch, platform, os_min, toolchain), compiles only missing or changed batches with metal-tt (for both macOS and iOS), and writes an exact DMPSOIX2 .keys
# index of only the pipelines that compiled beside each <arch>-prewarm-<NN>.mtl4a. A host rebuild that does not change descriptors re-exports in seconds and compiles 0 batches;
# appending rows to pso_manifest.tsv compiles only the new tail batch(es); changing a shader recompiles only the batch(es) referencing it. An optimization: a failure leaves the device
# to build them, as without the files
PREWARM_TABLES = ('shader_map.tsv', 'c1_full.tsv', 'cb_extent.tsv')   # what the host reads beside its shader map, less the pair lists and the prewarm list
PREWARM_ROWS = ('R\t', 'M\t')   # the rows the prewarm files hold
PIPELINE_KINDS = ('render_pipeline_descriptors', 'mesh_render_pipeline_descriptors', 'tile_render_pipeline_descriptors', 'compute_pipeline_descriptors')
PIPELINE_FN_FIELDS = ('vertex_function_descriptor', 'fragment_function_descriptor', 'object_function_descriptor', 'mesh_function_descriptor',
                      'tile_function_descriptor', 'compute_function_descriptor')


class PrewarmFailed(Exception): pass


def prewarm_rows(manifests):
    """The prewarm lists' R and M rows, each line once, in order, as the text of a list: what the host's exporter resolves here"""
    seen, out = set(), []
    for path in manifests or ():
        if not path or not Path(path).is_file(): continue
        for line in read_manifest_text(path).split('\n'):
            line = line.rstrip('\r')
            if line.startswith(PREWARM_ROWS) and line not in seen: seen.add(line); out.append(line)
    return ''.join(f'{line}\n' for line in out)


def prewarm_tables(shader_map):
    """The tables the host's exporter reads, the shader map first: those of PREWARM_TABLES beside it"""
    m = Path(shader_map)
    return [m.with_name(n) for n in PREWARM_TABLES if m.with_name(n).is_file()] if m.is_file() and m.name == 'shader_map.tsv' else []


def library_stamp(lib_dir, digests=None):
    """Keep run_key's cheap stamp for a packed image. A loose file can change in place with the same size and times, even ctime within one filesystem tick.
    Reuse the pair build's digests for libraries it read from this folder. When it read an image, a loose override with the same name has its own bytes."""
    source = Path(str(lib_dir)).resolve(); folder = Path(shader_lib.folder_of(source))
    rows = []
    if source.is_file():
        st = source.stat(); rows.append([str(source), st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns])
        digests = None
    if folder.is_dir():
        for p in sorted(folder.iterdir()):
            if p.suffix not in shader_lib.APP_SUFFIXES or not p.is_file(): continue
            digest = digests.get(p.stem) if digests and p.suffix == '.metallib' else None
            if digest is None:
                with p.open('rb') as f: digest = hashlib.file_digest(f, 'sha256').digest()
            rows.append([str(p), digest.hex()])
    return json.dumps(rows).encode()


def prewarm_host_key(host, rows, tables, lib_dir, zero, os_build='', mwa=True, rop_f16=None, digests=None):
    h = hashlib.sha256()
    for part in (b'prewarm-export-1', Path(host).read_bytes(), rows.encode(), *(Path(t).read_bytes() for t in tables), library_stamp(lib_dir, digests), b'zero' if zero else b'gl', os_build.encode(), b'mwa=1' if mwa else b'mwa=0', f'rop_f16={rop_f16}'.encode()):
        h.update(hashlib.sha256(part).digest())
    return h.hexdigest()


def prewarm_export(host, lib_dir, shader_map, rows, work, zero, mwa=True, rop_f16=None, digests=None):
    """Run the host's descriptor exporter (DM_PSO_PREBUILD=export) on rows -> (export folder, reused). The folder holds prewarm_export.json and prewarm.tsv; staged in export.new and
    swapped on success so a failed run never wipes a prior export. Raises PrewarmFailed"""
    host = Path(host).resolve(); lib_dir = shader_lib.view(Path(str(lib_dir)).resolve())
    pw = Path(work).resolve() / 'prewarm'; tables, made, staging = pw / 'tables', pw / 'export', pw / 'export.new'
    srcs = prewarm_tables(shader_map)
    if not srcs: raise PrewarmFailed(f'no shader map at {shader_map}')
    key = prewarm_host_key(host, rows, srcs, lib_dir, zero, '', mwa, rop_f16, digests=digests)
    if (made / 'key').is_file() and (made / 'key').read_text().strip() == key and (made / 'prewarm_export.json').is_file():
        return made, True
    shutil.rmtree(staging, ignore_errors=True); staging.mkdir(parents=True)
    shutil.rmtree(tables, ignore_errors=True); tables.mkdir(parents=True)
    for s in srcs: shutil.copyfile(s, tables / s.name)
    (pw / 'rows.tsv').write_text(rows)
    env = {k: v for k, v in os.environ.items() if not k.startswith(('DM_', 'MTL_')) or k == 'DM_PSO_PREBUILD_THREADS'}   # the profile's lists alone, not a player's (DM_SAVE, DM_PSO_USER), no capture layer
    env.update(DM_PSO_PREBUILD='export', DM_PSO_ARCHIVE='off', DM_PSO_PREBUILD_OUT=str(staging), DM_PSO_BUNDLE='off', DM_PSO_MANIFEST=str(pw / 'rows.tsv'),
               DM_MSL_DIR=str(Path(str(lib_dir)).parent), DM_NVN_SHMAP=str(tables / 'shader_map.tsv'), DM_NVN_METALWA='1' if mwa else '0')
    if zero: env['DM_PSO_PREBUILD_DEPTH'] = 'zero'
    if rop_f16 is not None: env['DM_NVN_ROP_F16'] = rop_f16   # the target's 16-bit float rounding, not this Mac's probe (rop_f16_for)
    log = pw / 'host.log'
    try:
        with log.open('w') as f: r = subprocess.run([str(host)], stdout=f, stderr=subprocess.STDOUT, env=env, cwd=str(pw))
    except OSError as e:
        shutil.rmtree(staging, ignore_errors=True)
        raise PrewarmFailed(f'cannot run the prewarm host {host}: {e}') from e
    text = log.read_text(errors='replace') if log.is_file() else ''
    if r.returncode or not (staging / 'prewarm_export.json').is_file():
        shutil.rmtree(staging, ignore_errors=True)
        raise PrewarmFailed(f'the host\'s prebuild exporter failed (exit {r.returncode}; {log}): ' +
                            '\n'.join(ln for ln in text.splitlines() if 'prebuild' in ln or '[RED]' in ln)[-1500:])
    for ln in text.splitlines():
        if 'pipeline prebuild: exported ' in ln: print('pso_offline: prewarm: ' + ln.split('pipeline prebuild: ', 1)[1], flush=True)
    (staging / 'key').write_text(key + '\n')
    shutil.rmtree(made, ignore_errors=True)
    os.replace(staging, made)
    return made, False


def script_libraries(scripts, lib_dir, real):
    """Point the libraries the pipelines scripts name at files for metal-tt. Each library is identified by the SHA-256 of its bytes (label); when path names a relative .metallib filename
    (written by DM_PSO_PREBUILD=export) it is opened directly in lib_dir and verified against label, falling back to scanning lib_dir only for any unresolved libraries. A specialized function
    that is not its library's first gets a library of its own (needs_cut). Returns real, or raises LookupError naming a library not found"""
    want, hints, data = set(), {}, {}
    for js in scripts:
        data[js] = json.loads(Path(js).read_text())
        for lib in data[js].get('libraries', []):
            p = lib.get('path', '')
            if Path(p).is_file() and vol_space.fs_type(p) not in vol_space.SLOW_SCRATCH_FS: continue
            h = lib['label'].upper(); want.add(h)
            if p and not p.startswith('_Path_not_available') and '/' not in p and '\\' not in p: hints.setdefault(h, p)
    real = Path(real); shutil.rmtree(real, ignore_errors=True); real.mkdir(parents=True)
    found = {}
    for h, fname in hints.items():
        try:
            with romfs.open(os.path.join(str(lib_dir), fname), 'rb') as fh: b = fh.read()
        except OSError: continue
        if hashlib.sha256(b).hexdigest().upper() == h:
            (real / f'{h}.metallib').write_bytes(b); found[h] = real / f'{h}.metallib'
    if len(found) < len(want):
        for root, _, files in romfs.walk(str(lib_dir)):
            for f in files:
                if not f.endswith('.metallib') or len(found) == len(want): continue
                with romfs.open(os.path.join(root, f), 'rb') as fh: b = fh.read()
                h = hashlib.sha256(b).hexdigest().upper()
                if h in want and h not in found: (real / f'{h}.metallib').write_bytes(b); found[h] = real / f'{h}.metallib'
    missing = want - set(found)
    if missing: raise LookupError(f'{len(missing)} of the libraries the prewarm scripts name are not in {lib_dir} (one is {sorted(missing)[0]})')
    cuts = {}
    for js, d in data.items():
        for lib in d.get('libraries', []):
            if lib['label'].upper() in found: lib['path'] = str(found[lib['label'].upper()])
        fds = d.get('function_descriptors', {})
        spec = {s['function_descriptor'].removeprefix('fnd:') for s in fds.get('specialized_function_descriptors', [])}
        for fn in fds.get('library_function_descriptors', []):
            h = fn.get('library', '').removeprefix('lib:').upper()
            # metal-tt specializes only a library's first function ("cannot find private metadata at offset '8'" for a later one, as main0_z behind main0 of a depth_mode zero game's
            # <key>_bp): such a function is specialized from a library of its own, cut from its library (needs_cut; reference: Specialized second functions in the offline pipeline archive)
            if fn['label'] not in spec or h not in found: continue
            if h not in cuts:
                try: cuts[h] = constants(found[h])
                except (OSError, ValueError): cuts[h] = {}
            if not needs_cut(cuts[h], fn['name']): continue
            cut = cut_name(h, fn['name']); path = real / f'{cut}.metallib'
            if not path.exists(): path.write_bytes(dmsh_side.cut(found[h].read_bytes(), {fn['name']})[1])
            if not any(lib['label'] == cut for lib in d['libraries']): d['libraries'].append({'label': cut, 'path': str(path)})
            fn['library'] = cut
        Path(js).write_text(json.dumps(d, indent=1))
    return real


def _prewarm_sparse_fallback(config, desc):
    """If desc references any specialized function descriptor setting dm_sparse_off (abi.SPARSE_OFF_FC) = True, return (fb_desc, extra_sfns) with it flipped to False; else None."""
    sfns = config.get('function_descriptors', {}).get('specialized_function_descriptors') or []
    by_label = {s['label']: s for s in sfns}
    fb_desc, extra_sfns, changed = dict(desc), [], False
    for fld in PIPELINE_FN_FIELDS:
        ref = desc.get(fld)
        if not ref or not ref.startswith('fnd:'): continue
        label = ref[4:]
        sd = by_label.get(label)
        if not sd: continue
        cvs, hit = [], False
        for cv in sd.get('constant_values', ()):
            if (cv.get('id_type') == 'FunctionConstantIndex' and (cv.get('id') or {}).get('data') == abi.SPARSE_OFF_FC and
                    cv.get('value_type') == 'ConstantBool' and (cv.get('value') or {}).get('data') is True):
                cvs.append({**cv, 'value': {'data': False}})
                hit = True
            else:
                cvs.append(cv)
        if not hit: continue
        sp_label = f'{label}.sp'
        extra_sfns.append({**sd, 'label': sp_label, 'constant_values': cvs})
        fb_desc[fld] = f'fnd:{sp_label}'
        changed = True
    return (fb_desc, extra_sfns) if changed else None


def _script_with_extra_sfns(config, extra_sfns, pd):
    fds = dict(config.get('function_descriptors', {}))
    existing = list(fds.get('specialized_function_descriptors') or ())
    seen = {s['label'] for s in existing}
    fds['specialized_function_descriptors'] = existing + [s for s in extra_sfns if s['label'] not in seen]
    return dict(config, function_descriptors=fds, pipeline_descriptors=pd)


def compile_script(config, dst, work, arch, platform, osmin, batch_size):
    """A pipelines script (its libraries' paths real) into the archive dst, in groups of at most batch_size pipelines (0: one) merged with metal-pack, as compile_batches bounds the bases;
    a pipeline metal-tt cannot compile is left out (isolate). → [(kind, its descriptor, why)] left out. Raises PrewarmFailed (nothing published)"""
    items = [(k, d) for k in PIPELINE_KINDS for d in config.get('pipeline_descriptors', {}).get(k, [])]
    if not items: raise PrewarmFailed('a script without pipelines')
    size = batch_size or len(items); work = Path(work); shutil.rmtree(work, ignore_errors=True); work.mkdir(parents=True)
    pieces, bad = [], []
    for gi, start in enumerate(range(0, len(items), size)):
        gdir = work / f'{gi:05d}'; gdir.mkdir(); js, part = gdir / 'pipelines.mtl4-json', gdir / f'{arch}.mtl4a'
        def run(sub, js=js, part=part, gdir=gdir):
            pd = {}
            for k, d in sub: pd.setdefault(k, []).append(d)
            write_script(js, dict(config, pipeline_descriptors=pd))
            try: compile_archive(js, part, gdir, arch, platform, osmin, len(sub)); return None
            except CompileFailed as e: return str(e)
        def recover(item, why, js=js, part=part, gdir=gdir):
            k, d = item
            fb = _prewarm_sparse_fallback(config, d)
            if not fb: return why
            fb_desc, extra_sfns = fb
            write_script(js, _script_with_extra_sfns(config, extra_sfns, {k: [fb_desc]}))
            try: compile_archive(js, part, gdir, arch, platform, osmin, 1)
            except CompileFailed as e: return str(e)
            print(f'pso_offline: {arch}: compiled a pipeline ({k}) with dm_sparse_off=false after compiler failure ({compiler_line(why)})', flush=True)
            return None
        iso_dir, piece_n = gdir / 'iso', [0]
        def save_piece(iso_dir=iso_dir, piece_n=piece_n, part=part):
            iso_dir.mkdir(parents=True, exist_ok=True)
            p = iso_dir / f'{piece_n[0]:05d}.mtl4a'; piece_n[0] += 1
            os.replace(part, p)
            return p
        try:
            bad += [(k, d, why) for (k, d), why in isolate(
                items[start:start + size], run,
                on_start=lambda n: print(f'pso_offline: {arch}: metal-tt failed on {n} pipelines, isolating ...', flush=True),
                recover=recover,
                save_piece=save_piece,
                merge_pieces=lambda ps, part=part, gdir=gdir: pack_pieces(ps, part, gdir, arch, platform),
            )]
        except IsolateFailed as e: shutil.rmtree(work, ignore_errors=True); raise PrewarmFailed(str(e)[-2000:]) from e
        finally: shutil.rmtree(iso_dir, ignore_errors=True)
        pieces.append(part)
    part = Path(str(dst) + '.partial'); part.unlink(missing_ok=True)
    if len(pieces) == 1: os.replace(pieces[0], part)
    else:
        log_path = work / f'metal-pack.{arch}.log'
        with log_path.open('w') as log:
            r = subprocess.run(['xcrun', '-sdk', sdk(platform), 'metal-pack', '-nthreads', '1', *map(str, pieces), '-o', str(part)], stdout=log, stderr=subprocess.STDOUT, env=dict(os.environ, TMPDIR=str(work)))
        if r.returncode or not part.is_file() or not part.stat().st_size:
            part.unlink(missing_ok=True); text = log_path.read_text()[-2000:]; shutil.rmtree(work, ignore_errors=True)
            raise PrewarmFailed(f'metal-pack failed for {arch} (exit {r.returncode}): {text}')
    os.replace(part, dst); shutil.rmtree(work, ignore_errors=True)
    return bad


def prewarm_positions(entries):
    """The Metal script groups descriptors by kind. A cached omission keeps its position within that kind even when the host interleaves kinds differently."""
    counts = {}
    for e in entries:
        kind = e['kind']; i = counts.get(kind, 0); counts[kind] = i + 1
        yield i, e


def prewarm_omissions(path):
    """An older nonempty .failed file only names kinds or predates dm_sparse_off fallback. Recompile that batch once to learn exact omissions or recover fallback pipelines."""
    if not path.is_file(): return None
    lines = path.read_text().splitlines()
    if lines and lines[0] != SPARSE_FALLBACK_TAG:
        return None
    rows = []
    for line in lines:
        if not line or line.startswith('#'): continue
        fields = line.split('\t', 2)
        if len(fields) != 3 or not fields[0].isdigit(): return None
        rows.append((int(fields[0]), fields[1], fields[2]))
    return rows


def prewarm_sparse_fallbacks(path):
    """Cached prewarm pipelines in a batch that compiled with dm_sparse_off = False: set of (pos_within_kind, kind)."""
    if not path.is_file(): return set()
    rows = set()
    for line in path.read_text().splitlines():
        if not line or line.startswith('#'): continue
        fields = line.split('\t', 1)
        if len(fields) == 2 and fields[0].isdigit(): rows.add((int(fields[0]), fields[1]))
    return rows


def write_bytes_changed(path, data):
    """Write data atomically only when the file does not already hold the exact bytes."""
    if path.is_file() and path.read_bytes() == data: return
    part = path.with_name(path.name + '.partial')
    try: part.write_bytes(data); os.replace(part, path)
    except BaseException: part.unlink(missing_ok=True); raise


def update_prewarm_keys(path, entries):
    """Host lookup keys can change independently of the Metal script. Keep an unchanged index in place for the app packers."""
    keys = [key for e in entries if (key := int(e.get('key') or '0', 16))]
    if not keys:
        path.unlink(missing_ok=True)
        return
    # For bundled prewarm, a complete index covers every published entry. The host skips unlisted pipelines left in a reused archive.
    write_bytes_changed(path, b'DMPSOIX2' + struct.pack(f'<II{len(keys)}Q', len(keys) == len(entries), len(keys), *keys))


def prewarm_batch_script(libs_by_label, lfns_by_label, sfns_by_label, entries):
    """Build a self-contained metal4-pipelines-script dict holding only the libraries and function descriptors referenced by entries"""
    used_libs, used_lfns, used_sfns = {}, {}, {}
    def add_fn(ref):
        if not ref: return
        label = ref.removeprefix('fnd:')
        if label in sfns_by_label:
            if label not in used_sfns:
                sd = sfns_by_label[label]; add_fn(sd.get('function_descriptor', '')); used_sfns[label] = sd
            return
        if label in lfns_by_label and label not in used_lfns:
            ld = lfns_by_label[label]; used_lfns[label] = ld
            lh = ld.get('library', '').removeprefix('lib:')
            if lh in libs_by_label and lh not in used_libs: used_libs[lh] = dict(libs_by_label[lh])
    pd = {}
    for e in entries:
        d = e['desc']
        for fld in PIPELINE_FN_FIELDS:
            if fld in d: add_fn(d[fld])
        pd.setdefault(e['kind'], []).append(d)
    fds = {'library_function_descriptors': list(used_lfns.values())}
    if used_sfns: fds['specialized_function_descriptors'] = list(used_sfns.values())
    return {'libraries': list(used_libs.values()), 'function_descriptors': fds, 'pipeline_descriptors': pd}


def prewarm_batch_key(config, arch, platform, osmin, toolchain):
    """Content-addressed cache key for one prewarm batch: library labels are already SHA-256 digests of the .metallib bytes, so path hints are stripped"""
    canon = dict(config, libraries=[{'label': lib['label'].upper(), 'path': lib['label'].upper() + '.metallib'} for lib in config['libraries']])
    inputs = {'format': 1, 'config': canon, 'arch': arch, 'platform': platform, 'os_min': osmin, 'toolchain': toolchain}
    h = hashlib.sha256(b'prewarm-batch-1')
    encoder = json.JSONEncoder(sort_keys=True, separators=(',', ':'))
    if sum(map(len, config['pipeline_descriptors'].values())) <= BATCH:
        h.update(encoder.encode(inputs).encode())
    else:   # --batch-size 0 can put a whole game in one script
        for chunk in encoder.iterencode(inputs): h.update(chunk.encode())
    return h.hexdigest()


def prewarm_maps(doc):
    fds = doc.get('function_descriptors', {})
    def labels(group): return {d['label']: d for d in group}
    return labels(doc.get('libraries', [])), labels(fds.get('library_function_descriptors', [])), labels(fds.get('specialized_function_descriptors', []))


def prewarm_member_digest(maps, entry, target):
    libs, lfns, sfns = maps
    return bytes.fromhex(prewarm_batch_key(prewarm_batch_script(libs, lfns, sfns, [entry]), *target))


def prewarm_index(path, size):
    try: data = path.read_bytes()
    except OSError: return ()
    if len(data) != 16 + 8 * size or not data.startswith(b'DMPSOIX2' + struct.pack('<II', 1, size)): return ()
    keys = struct.unpack_from(f'<{size}Q', data, 16)
    return keys if len(set(keys)) == size else ()


def prewarm_complete_archive(folder, key):
    # A sparse fallback compiled a different descriptor under a different lookup key.
    base = folder / key[:24]
    try:
        return (base.with_suffix('.mtl4a').stat().st_size > 0 and base.with_suffix('.key').read_text().strip() == key
                and base.with_suffix('.failed').stat().st_size == 0 and not base.with_suffix('.sparse').exists())
    except (OSError, UnicodeError): return False


def prewarm_minimum(size):
    """Retain at least 90% of the original archive across successive updates."""
    return (9 * size + 9) // 10


def prewarm_members_valid(path, bkey, keys):
    """True when path already holds a checksummed .members record for bkey and keys in order."""
    try: data = path.read_bytes()
    except OSError: return False
    if len(data) != 64 + 40 * len(keys) or data[32:64].hex() != bkey or hashlib.sha256(data[32:]).digest() != data[:32]:
        return False
    return tuple(k for k, _ in struct.iter_unpack('<Q32s', data[64:])) == tuple(keys)


def prewarm_members_bytes(bkey, keys, batch, maps, target):
    """Bind each key in a clean full batch to its individual compiler inputs and the verified archive digest."""
    body = bytearray.fromhex(bkey)
    for k, e in zip(keys, batch):
        body.extend(struct.pack('<Q32s', k, prewarm_member_digest(maps, e, target)))
    return hashlib.sha256(body).digest() + bytes(body)


def prewarm_subset(path, pending, size, maps, target):
    try: data = path.read_bytes()
    except OSError: return None
    if len(data) != 64 + 40 * size or hashlib.sha256(data[32:]).digest() != data[:32]: return None
    key = data[32:64].hex()
    if not prewarm_complete_archive(path.parent, key): return None
    # Bound the number of unreferenced pipelines retained in each original archive.
    members = [(k, h) for k, h in struct.iter_unpack('<Q32s', data[64:]) if k in pending]
    if len(members) < prewarm_minimum(size): return None
    keep = [k for k, h in members if prewarm_member_digest(maps, pending[k], target) == h]
    if len(keep) >= prewarm_minimum(size): return keep, key, data


def prewarm_batches(entries, size, out, archs, pw, maps, target):
    """Prefer intact full batches. A partially retained archive must also prove each surviving member's compilation inputs."""
    pending = {int(e['key'], 16): e for e in entries if e.get('key')}
    if len(pending) != len(entries):
        return [(entries[i:i + size], None) for i in range(0, len(entries), size)]
    batches, candidates = [], []
    # Also take the published indexes of builds from before the work folder kept them in batch order.
    for arch in archs:
        for folder, pattern in ((pw / arch, 'batch-*.keys'), (out, f'{arch}-prewarm-*.keys')):
            for path in sorted(folder.glob(pattern), key=lambda p: (len(p.name), p.name)):
                keys = prewarm_index(path, size)
                if keys and all(k in pending for k in keys):
                    batches.append(([pending.pop(k) for k in keys], None))
                elif target and folder != out:
                    # Reserve the old position. Moving a later full batch ahead of a subset
                    # on an unchanged build would make the app packer copy both again.
                    candidates.append((len(batches), path.with_suffix('.members')))
                    batches.append(None)
    for i, path in candidates:
        subset = prewarm_subset(path, pending, size, maps, target)
        if subset:
            keys, key, data = subset
            batches[i] = ([pending.pop(k) for k in keys], (key, data))
    tail = list(pending.values())
    return [b for b in batches if b] + [(tail[i:i + size], None) for i in range(0, len(tail), size)]


def compile_prewarm_batch(config, entries, dst, work, arch, platform, osmin, lib_dir, sparse_out=None):
    """Compile one bounded prewarm batch with metal-tt (isolating any pipeline metal-tt refuses, retrying dm_sparse_off = true failures with false) and return its omissions"""
    work = Path(work); shutil.rmtree(work, ignore_errors=True); work.mkdir(parents=True)
    try:
        js_in = work / 'batch.mtl4-json'; write_script(js_in, config)
        script_libraries([js_in], lib_dir, work / 'libraries')
        resolved = json.loads(js_in.read_text())
        items = [(i, e['kind'], e['desc']) for i, e in prewarm_positions(entries)]
        js_run, part = work / 'run.mtl4-json', work / f'{arch}.mtl4a'
        def run(sub):
            pd = {}
            for _, k, d in sub: pd.setdefault(k, []).append(d)
            write_script(js_run, dict(resolved, pipeline_descriptors=pd))
            try: compile_archive(js_run, part, work, arch, platform, osmin, len(sub)); return None
            except CompileFailed as e: return str(e)
        def recover(item, why):
            pos, kind, desc = item
            fb = _prewarm_sparse_fallback(resolved, desc)
            if not fb: return why
            fb_desc, extra_sfns = fb
            write_script(js_run, _script_with_extra_sfns(resolved, extra_sfns, {kind: [fb_desc]}))
            try: compile_archive(js_run, part, work, arch, platform, osmin, 1)
            except CompileFailed as e: return str(e)
            if sparse_out is not None: sparse_out.add((pos, kind))
            print(f'pso_offline: prewarm: {arch}: compiled a pipeline ({kind}) with dm_sparse_off=false after compiler failure ({compiler_line(why)})', flush=True)
            return None
        iso_dir, piece_n = work / 'iso', [0]
        def save_piece():
            iso_dir.mkdir(parents=True, exist_ok=True)
            p = iso_dir / f'{piece_n[0]:05d}.mtl4a'; piece_n[0] += 1
            os.replace(part, p)
            return p
        try:
            bad = isolate(
                items, run,
                on_start=lambda n: print(f'pso_offline: prewarm: {arch}: metal-tt failed on {n} pipelines, isolating ...', flush=True),
                recover=recover,
                save_piece=save_piece,
                merge_pieces=lambda ps: pack_pieces(ps, part, work, arch, platform),
            )
        except IsolateFailed as e: raise PrewarmFailed(str(e)[-2000:]) from e
        publish(part, dst)
        return [(i, kind, compiler_line(why)) for (i, kind, _), why in bad]
    except (LookupError, OSError, ValueError) as e:
        raise PrewarmFailed(str(e)) from e
    finally:
        shutil.rmtree(work, ignore_errors=True)


def prewarm_compile(export_dir, out, archs, platform, osmin, toolchain, work, lib_dir, batch_size, scratch=None):
    """Compile prewarm_export.json in sequential content-addressed cached metal-tt batches for each arch in archs and publish <arch>-prewarm-<NN>.mtl4a + .keys + prewarm.tsv into out.
    → ({arch: files}, [(arch, batch name, kind, why)] of pipelines left out). Raises PrewarmFailed when no arch succeeds (or on iOS when any arch fails)"""
    pw, out, export_dir = Path(work) / 'prewarm', Path(out), Path(export_dir)
    target = (archs[0], platform, osmin, toolchain) if len(archs) == 1 and batch_size and platform == 'macos' else None
    doc = json.loads((export_dir / 'prewarm_export.json').read_bytes())
    entries = doc.get('pipelines') or []
    if not entries: raise PrewarmFailed('the prebuild exporter produced 0 pipelines')
    maps = prewarm_maps(doc)
    size = batch_size or len(entries)
    batches = prewarm_batches(entries, size, out, archs, pw, maps, target)
    batch_cfgs = [None if subset else prewarm_batch_script(*maps, b) for b, subset in batches]
    total = len(batches)
    files, failed, publish = {}, [], {}
    for arch in archs:
        arch_dir = pw / arch; arch_dir.mkdir(parents=True, exist_ok=True)
        used_stems, arch_files, arch_failed, arch_publish, arch_ok = set(), [], [], {}, True
        for bi, ((batch, subset), cfg) in enumerate(zip(batches, batch_cfgs), 1):
            bkey = subset[0] if subset else prewarm_batch_key(cfg, arch, platform, osmin, toolchain)
            stem = bkey[:24]; used_stems.add(stem)
            cache, cfailed, csparse, ckf = arch_dir / f'{stem}.mtl4a', arch_dir / f'{stem}.failed', arch_dir / f'{stem}.sparse', arch_dir / f'{stem}.key'
            omitted, sparse_fb = ([] if subset else None), set()
            if not subset and cache.is_file() and cache.stat().st_size and ckf.is_file() and ckf.read_text().strip() == bkey:
                omitted = prewarm_omissions(cfailed)
                if omitted is not None: sparse_fb = prewarm_sparse_fallbacks(csparse)
            if omitted is not None:
                print(f'pso_offline: prewarm: {arch}: batch {bi}/{total}: ready (reused)', flush=True)
            else:
                ckf.unlink(missing_ok=True); cache.unlink(missing_ok=True); cfailed.unlink(missing_ok=True); csparse.unlink(missing_ok=True)
                print(f'pso_offline: prewarm: {arch}: batch {bi}/{total}: {len(batch)} pipelines, compiling ...', flush=True); t0 = time.time()
                try:
                    bwork = (scratch.sub(f'prewarm-{arch}-{stem}', space_needed(len(batch))) if scratch else None) or (arch_dir / f'{stem}.work')
                    omitted = compile_prewarm_batch(cfg, batch, cache, bwork, arch, platform, osmin, lib_dir, sparse_out=sparse_fb)
                except PrewarmFailed as e:
                    cache.unlink(missing_ok=True); cfailed.unlink(missing_ok=True); csparse.unlink(missing_ok=True)
                    if platform != 'macos' or len(archs) == 1: raise
                    print(f'[RED] pso_offline: prewarm: {arch}: batch {bi}/{total} failed ({e}); that GPU builds those pipelines on its first start', flush=True)
                    arch_ok = False; break
                cfailed.write_text((SPARSE_FALLBACK_TAG + '\n' if omitted else '') + ''.join(f'{i}\t{kind}\t{why}\n' for i, kind, why in omitted))
                if sparse_fb: csparse.write_text(''.join(f'{i}\t{kind}\n' for i, kind in sorted(sparse_fb)))
                else: csparse.unlink(missing_ok=True)
                ckf.write_text(bkey + '\n')
                print(f'pso_offline: prewarm: {arch}: batch {bi}/{total}: ready (compiled, {cache.stat().st_size / 2**20:.0f} MB in {time.time() - t0:.0f} s'
                      + (f', {len(omitted)} left out' if omitted else '')
                      + (f', {len(sparse_fb)} dm_sparse_off=false' if sparse_fb else '') + ')', flush=True)
            # Two groups may share a Metal binary but have different host keys.
            ckeys = arch_dir / f'batch-{bi - 1:02d}.keys'; used_stems.add(ckeys.stem)
            update_prewarm_keys(ckeys, batch)
            members = ckeys.with_suffix('.members')
            if subset:
                write_bytes_changed(members, subset[1])
            elif target and len(batch) == size and not omitted and not sparse_fb:
                keys = [int(e['key'], 16) for e in batch if e.get('key')]
                if len(keys) == size and len(set(keys)) == size:
                    if not prewarm_members_valid(members, bkey, keys):
                        write_bytes_changed(members, prewarm_members_bytes(bkey, keys, batch, maps, target))
                else: members.unlink(missing_ok=True)
            else:
                members.unlink(missing_ok=True)
            if omitted or sparse_fb:   # retain the full group for the next build, publish only the actual compiled descriptors' keys
                skipped = {(i, kind) for i, kind, _ in omitted}
                ckeys = arch_dir / f'kept-{bi - 1:02d}.keys'; used_stems.add(ckeys.stem)
                kept = []
                for i, e in prewarm_positions(batch):
                    if (i, e['kind']) in skipped: continue
                    if (i, e['kind']) in sparse_fb:
                        kept.append(dict(e, key=e.get('sparse_fallback_key') or ''))
                    else:
                        kept.append(e)
                update_prewarm_keys(ckeys, kept)
            name = f'{arch}-prewarm-{bi - 1:02d}'
            cut = arch_dir / f'{stem}.{trim_state(platform)}'   # the trimmed copy is published, the cached batch stays whole
            arch_publish[f'{name}.mtl4a'] = cut if trim_archive(cache, cut, platform) else cache
            for old in arch_dir.glob(f'{stem}.trim*'):
                if old != arch_publish[f'{name}.mtl4a']: old.unlink()
            if ckeys.is_file(): arch_publish[f'{name}.keys'] = ckeys
            arch_files.append(out / f'{name}.mtl4a')
            arch_failed += [(arch, f'prewarm-{bi - 1:02d}', kind, why) for _, kind, why in omitted]
        if arch_ok:
            publish.update(arch_publish); files[arch] = arch_files; failed += arch_failed
            for p in arch_dir.iterdir():
                if p.is_file() and p.stem not in used_stems: p.unlink(missing_ok=True)
    if not files: raise PrewarmFailed('no prewarm archives compiled for any requested GPU')
    for arch in [p.name for p in pw.iterdir() if p.is_dir() and p.name.startswith('applegpu_')] if pw.is_dir() else ():   # architectures no longer asked for
        if arch not in archs: shutil.rmtree(pw / arch)
    if (export_dir / 'prewarm.tsv').is_file():
        stamp_lines = [ln for ln in (export_dir / 'prewarm.tsv').read_text().splitlines() if not ln.startswith('files\t')]
        stamp_lines.append(f'files\t{total}')
        stamp_path = export_dir / 'prewarm.published.tsv'
        write_changed(stamp_path, '\n'.join(stamp_lines) + '\n')
        publish['prewarm.tsv'] = stamp_path
    publish_prewarm(out, publish)
    return files, failed


def publish_prewarm(out, sources):
    """Publish only changed prewarm files. Both app packers key their inputs by file identity, including ctime: replacing an unchanged link or copy repacks every archive"""
    out = Path(out); pending = dict(sources)
    for old in [*out.glob('*-prewarm-*'), out / 'prewarm.tsv']:
        src = pending.get(old.name)
        if src and old.is_file() and (os.path.samefile(src, old) or (src.stat().st_size == old.stat().st_size and filecmp.cmp(src, old, shallow=False))): del pending[old.name]
        else: old.unlink(missing_ok=True)
    for name, src in pending.items():
        try: os.link(src, out / name)
        except OSError:
            dst = out / name; part = dst.with_name(dst.name + '.partial')
            try: shutil.copyfile(src, part); os.replace(part, dst)
            except BaseException: part.unlink(missing_ok=True); raise


def clear_prewarm(out):
    out = Path(out)
    if not out.is_dir(): return
    for f in out.glob('*-prewarm-*'): f.unlink()
    (out / 'prewarm.tsv').unlink(missing_ok=True)


def update_prewarm(a, lib_dir, out, work, archs, zero, scratch=None, digests=None):
    """Validate and publish prewarm archives for both iOS and macOS, even when the pair archive uses its fast path; clears stale prewarm files whenever --prewarm-host is omitted or unused"""
    rows = prewarm_rows(a.manifest) if a.prewarm_host else ''
    prewarm = 'none (no --prewarm-host)' if not a.prewarm_host else 'none (the prewarm lists have no R or M rows)'
    if rows and not Path(a.prewarm_host).is_file(): prewarm = f'none (no host at {a.prewarm_host})'; print(f'[RED] pso_offline: prewarm: no host at {a.prewarm_host}: the device builds the prewarm lists\' pipelines')
    if rows and Path(a.prewarm_host).is_file():
        try:
            t1 = time.time(); n = rows.count('\n'); print(f'pso_offline: prewarm: {n} R and M rows, exporting descriptors ...', flush=True)
            osmin = a.os_min or os_min_default(a.platform)
            export_dir, reused = prewarm_export(a.prewarm_host, lib_dir, a.shader_map[0] if a.shader_map else '', rows, work, zero, mwa_on(a.platform, osmin), rop_f16=rop_f16_for(a.platform), digests=digests)
            if reused: print('pso_offline: prewarm: exported descriptors reused (inputs unchanged)')
            tv = tool_version(a.platform)
            files, pfailed = prewarm_compile(export_dir, out, archs, a.platform, osmin, tv, work, lib_dir, a.batch_size, scratch=scratch)
            size = sum(f.stat().st_size for fs in files.values() for f in fs)
            prewarm = f'{sum(map(len, files.values()))} files ({size / 2**20:.0f} MB) from {n} rows, {len(pfailed)} pipelines left out (metal-tt could not compile them: left to the device)'
            for arch, name, kind, why in pfailed: print(f'[RED] pso_offline: prewarm: {arch}: metal-tt cannot compile a pipeline of {name} ({kind}: {why}): left out, the device builds it', flush=True)
            print(f'pso_offline: prewarm: {prewarm}, {time.time() - t1:.0f} s', flush=True)
        except (PrewarmFailed, OSError) as e:
            clear_prewarm(out); prewarm = 'none (failed)'
            print(f'[RED] pso_offline: prewarm: {e}\n[RED] pso_offline: prewarm: the app has no prewarm files; the device builds the prewarm lists\' pipelines at its first start', flush=True)
    else: clear_prewarm(out)
    return prewarm


def save_run(work, quick, out, archs):
    if quick:
        with contextlib.suppress(OSError): (work / 'run.key').write_text(json.dumps({'key': quick, 'outputs': outputs(out, work, archs)}, sort_keys=True) + '\n')


def main(argv=None):
    ap = argparse.ArgumentParser(description='Build the pipeline archive of a game\'s shader pairs offline (metal-tt)')
    ap.add_argument('--msl', required=True, help='the shader libraries, b-<chain version> (with their reflection <key>_b.json)')
    ap.add_argument('--game', help='the game profile: its pair lists and depth_mode key')
    ap.add_argument('--pairs', action='append', help='shader_pairs.tsv, then pso_pairs.tsv (missing files are skipped; default: the profile\'s)')
    ap.add_argument('--out', required=True, help='the folder the app bundles (archives and stamp)')
    ap.add_argument('--work', required=True, help='the script, keys and logs')
    ap.add_argument('--gpu', default='g18p', help='GPU architectures, comma-separated (default g18p)')
    ap.add_argument('--depth', choices=('gl', 'zero'), help='the game\'s NVN depth mode (default: the profile\'s depth_mode, else gl: near = -w)')
    ap.add_argument('--platform', choices=('ios', 'macos'), default='ios')
    ap.add_argument('--os-min', help='minimum OS of the archives (default: iOS, the SDK\'s major version; macOS, this Mac\'s)')
    ap.add_argument('--script-only', action='store_true', help='write the script and the stamp, run no metal-tt')
    ap.add_argument('--batch-size', type=int, default=BATCH, help=f'compile sequential groups of at most N bases and merge with metal-pack, when there are more (default {BATCH}; 0: one compiler invocation)')
    ap.add_argument('--part-pipelines', type=int, default=0, help=f'at most N pipelines in one archive file, the groups past it in more files (default {PART_PIPELINES}; and {PART_OBJECT_BYTES / 2**30:g} GiB code/data, {PART_BYTES / 2**30:g} GiB total)')
    ap.add_argument('--shader-map', action='append', help='shader_map.tsv: its compute shaders get pipelines (default: the profile\'s)')
    ap.add_argument('--manifest', action='append', help='pso_manifest.tsv: its C rows first (default: the profile\'s)')
    ap.add_argument('--no-compute', action='store_true', help='no compute pipelines, the bases alone')
    ap.add_argument('--jobs', type=int, default=JOBS, help=f'metal-tt runs at a time for the compute pipelines (default {JOBS}, half the logical CPUs)')
    ap.add_argument('--base-jobs', type=int, default=BASE_JOBS, help=f'metal-tt runs at a time for the groups of bases (default {BASE_JOBS}: a third of the logical CPUs, at most one per 6 GiB of memory)')
    ap.add_argument('--prewarm-host', help='a Mac host built from this checkout for this profile (make -C dm/host GAME=<id>): its prebuild tool makes the prewarm lists\' R and M rows\' '
                                           'pipelines from these libraries, and metal-tt compiles them for each --gpu (<arch>-prewarm-<NN>.mtl4a with its index); without it there are none')
    a = ap.parse_args(argv)
    if a.batch_size < 0: ap.error('--batch-size must be zero or positive')
    if a.part_pipelines < 0: ap.error('--part-pipelines must be zero or positive')
    if a.game:
        sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'games')); import game
        g = game.load(a.game)
        a.pairs = a.pairs or [str(g.table('shader_pairs.tsv')), str(g.table('pso_pairs.tsv'))]
        a.shader_map = a.shader_map or [str(g.table('shader_map.tsv'))]; a.manifest = a.manifest or [str(g.manifest())]
        a.depth = a.depth or g.get('depth_mode', 'gl')
        if a.depth not in ('gl', 'zero'): sys.exit(f'[RED] pso_offline: {g.id}: depth_mode must be gl or zero: {a.depth}')
    if not a.pairs: sys.exit('[RED] pso_offline: no pair lists (--pairs or --game)')
    a.depth = a.depth or 'gl'
    lib_dir, out, work = shader_lib.view(a.msl), Path(a.out), Path(a.work)
    with Scratch(work) as scratch:
        return build(a, lib_dir, out, work, scratch)


def build(a, lib_dir, out, work, scratch):
    """main's run, keeping persistent caches in work while compiler scratch runs locally when work is on vol_space.SLOW_SCRATCH_FS"""
    chain = shader_lib.name_of(lib_dir)[2:] if shader_lib.name_of(lib_dir).startswith('b-') else sys.exit(f'[RED] pso_offline: {lib_dir} is not a b-<chain version> folder')
    archs = sorted({arch_name(x) for x in a.gpu.split(',') if x.strip()})
    if not archs: sys.exit('[RED] pso_offline: no GPU architecture (--gpu)')
    text = pair_text(a.pairs)
    if not text: sys.exit(f'[RED] pso_offline: no pair list ({", ".join(a.pairs)})')
    zero = a.depth == 'zero'
    t0 = time.time()
    osmin = a.os_min or (None if a.script_only and a.platform == 'ios' else os_min_default(a.platform))
    quick = None if a.script_only else run_key(a, archs, text, osmin)
    if quick and (notes := run_reused(work, quick, out, archs, a.part_pipelines, trim_state(a.platform))):
        print('\n'.join(notes))
        prewarm = update_prewarm(a, lib_dir, out, work, archs, zero, scratch=scratch)
        if prewarm is not None:
            text = (out / 'archive.tsv').read_text()
            write_changed(out / 'archive.tsv', ''.join(ln + '\n' for ln in text.splitlines() if not ln.startswith('prewarm\t')) + f'prewarm\t{prewarm}\n')
        save_run(work, quick, out, archs)
        return 0
    (work / 'run.key').unlink(missing_ok=True)   # written again at the end of a run that succeeds
    pairs = read_pairs_files(a.pairs)
    bases, rest, left = plan(lib_dir, chain, pairs, zero)
    shaders = [] if a.no_compute else read_computes(a.shader_map, a.manifest)
    manifest_computes = set() if a.no_compute else read_manifest_computes(a.manifest)
    computes, cleft = plan_compute(lib_dir, chain, shaders, pool_mark_off_shaders=manifest_computes)
    work.mkdir(parents=True, exist_ok=True); out.mkdir(parents=True, exist_ok=True)
    js = work / 'bases.mtl4-json'   # metal-tt takes the format from the extension: .mtl4-json is Metal 4's (.mtlp-json is the Metal 3 format)
    cmap = host_constants(a.platform, osmin)
    configuration = script(lib_dir, bases, computes, cmap)
    write_script(js, configuration)
    st = stamp(chain, zero, text)
    print(f'pso_offline: {len(pairs)} pairs: {len(bases)} bases, {len(rest)} left to the device (function constants), left out as the host leaves them: '
          + ', '.join(f'{k} {v}' for k, v in left.items()) + f' ({time.time() - t0:.1f} s)')
    if shaders: print(f'pso_offline: {len(shaders)} compute shaders: {len(computes)} compute pipelines, left out: '
                      + ', '.join(f'{k} {v}' for k, v in cleft.items()))
    if a.script_only: write_changed(out / 'prebuilt.tsv', st); return 0
    if pairs and not bases and not rest: sys.exit('[RED] pso_offline: no base to build')   # pairs, but the host would leave out every one: wrong or missing libraries
    if not pairs and not computes: print('pso_offline: no prebuild pairs or compute shaders: nothing to build, no archive')   # a profile whose split found no prebuild pair (GitHub issue #338) or only padding covers
    elif not pairs: print('pso_offline: no prebuild pairs (only padding covers or header); building compute pipelines only')
    gpus = archs   # the prewarm files' architectures, also when there is no pair archive
    if not bases and not computes: archs = []   # no pair, or every eligible pair needs device specialization, and no compute pipeline; clear old archives and still write the stamp and the remainder list
    tv = tool_version(a.platform) if bases or computes else 'not used (function constants only)'
    lib_digests = _library_digests(lib_dir, bases, computes)
    libraries = library_digest(lib_dir, bases, computes, digests=lib_digests)
    keys = {arch: archive_key(configuration, libraries, arch, a.platform, osmin, tv) for arch in archs}
    del configuration   # the compiler reads the script from disk
    failed_bases, failed_computes = [], []   # what metal-tt could not compile for some architecture (compile_isolating): those pairs go to the device with rest
    lib_tags = {name: d[:16].hex() for name, d in lib_digests.items()} if archs else {}
    declared_cache = {}
    published = {}   # each architecture's archive files
    trim, groups = trim_state(a.platform), groups_of(bases, computes, a.batch_size) if a.batch_size else []
    for arch, key in keys.items():
        dst, kf = out / part_name(arch, 1), work / f'key.{arch}'
        files = published_parts(out, work, arch, a.part_pipelines, legacy_pipelines=len(bases) + len(computes), trim=trim)
        current = kf.is_file() and kf.read_text().strip() == key and not failed_needs_sparse_retry(work, arch)
        if files and current:
            fb, fc = read_failed(work, arch)
            sparse_fb = read_sparse_fallback(work, arch)
            if len(files) == 1 and not files[0].with_suffix('.keys').is_file():
                fb_set, fc_set = set(fb), set(fc)
                write_keys3(files[0].with_suffix('.keys'), bundle_keys3(lib_dir, [b for b in bases if b not in fb_set], [c for c in computes if c not in fc_set], cmap, lib_tags, declared_cache, sparse_off_false=sparse_fb or None))
            if all(f.with_suffix('.keys').is_file() for f in files):
                if not parts_record(work, arch).is_file():
                    parts_record(work, arch).write_text(parts_text(len(files), a.part_pipelines, trim))
                published[arch] = files
                print(f'pso_offline: {arch}: reused ({files_note(files)})')
                failed_bases += fb; failed_computes += fc; continue
        if trim and current and len(groups) == 1 and published_parts(out, work, arch, a.part_pipelines):   # a whole archive of one group, from before that group was cached: it is its piece
            piece = work / f'batches.{arch}' / groups[0][0] / f'{arch}.mtl4a'
            publish(dst, piece); (piece.parent / kf.name).write_text(key + '\n')
            for f in (failed_file(work, arch), sparse_fallback_file(work, arch)):
                if f.is_file(): shutil.copyfile(f, piece.parent / f.name)
                else: (piece.parent / f.name).unlink(missing_ok=True)
        kf.unlink(missing_ok=True); parts_record(work, arch).unlink(missing_ok=True)
        for f in [dst, *out.glob(f'{arch}-part-*.mtl4a')]:
            f.unlink(missing_ok=True); f.with_suffix('.keys').unlink(missing_ok=True)
        part = work / f'{arch}.mtl4a.partial'
        for f in [part, *work.glob(f'{arch}-part-*.mtl4a.partial')]: f.unlink(missing_ok=True)
        t1 = time.time(); print(f'pso_offline: {arch}: metal-tt, {len(bases)} bases, {len(computes)} compute pipelines (minutes) ...', flush=True)
        run_work = None
        sparse_fb = set()
        try:
            if len(groups) > 1:
                fb, fc, partials, chunk_items = compile_batches(lib_dir, bases, work, part, arch, a.platform, osmin, tv, a.batch_size, computes, a.jobs, part_pipelines=a.part_pipelines, scratch=scratch, sparse_fallbacks=sparse_fb, base_jobs=a.base_jobs, digests=lib_digests)
            else:
                if groups and a.platform == 'macos':   # cached as a group of several is, whole, so a change of the trim runs no metal-tt
                    piece, _ = compile_batch(lib_dir, bases, work / f'batches.{arch}' / groups[0][0], arch, a.platform, osmin, tv, computes, scratch=scratch, digests=lib_digests)
                    (fb, fc), sparse_fb = read_failed(piece.parent, arch), read_sparse_fallback(piece.parent, arch)
                    cpart = part; shutil.copyfile(piece, cpart)
                else:
                    run_work = scratch.sub(f'single-{arch}', space_needed(len(bases) + len(computes)))
                    cdir = run_work or work
                    cjs = cdir / 'bases.mtl4-json' if run_work else js
                    cpart = cdir / f'{arch}.mtl4a.partial'
                    fb, fc = compile_isolating(lib_dir, bases, computes, cjs, cpart, cdir, arch, a.platform, osmin, sparse_fallbacks=sparse_fb)
                partials = [cpart]
                fb_set, fc_set = set(fb), set(fc)
                chunk_items = [([b for b in bases if b not in fb_set], [c for c in computes if c not in fc_set])]
            write_failed(work, arch, fb, fc); write_sparse_fallback(work, arch, sparse_fb); failed_bases += fb; failed_computes += fc
            total = len(partials)
            published[arch] = [out / part_name(arch, n, total) for n in range(1, total + 1)]
            for src, target, (cb, cc) in zip(partials, published[arch], chunk_items):
                trim_archive(src, src, a.platform)
                publish(src, target)
                write_keys3(target.with_suffix('.keys'), bundle_keys3(lib_dir, cb, cc, cmap, lib_tags, declared_cache, sparse_off_false=sparse_fb or None))
            parts_record(work, arch).write_text(parts_text(total, a.part_pipelines, trim)); kf.write_text(key + '\n')
        finally:
            if run_work is not None: shutil.rmtree(run_work, ignore_errors=True)
        print(f'pso_offline: {arch}: {files_note(published[arch])} in {time.time() - t1:.0f} s')
    keep = {f.name for files in published.values() for f in files}
    for f in out.glob('*.mtl4a'):   # a prewarm-only build has no pair archives, but still has the requested target GPUs; keep their files for publication to reuse
        if f.name.startswith('._'): continue
        if not (f.stem.split('-prewarm-')[0] in gpus if '-prewarm-' in f.name else f.name in keep):
            f.unlink(); f.with_suffix('.keys').unlink(missing_ok=True)
    for f in out.glob('*.keys'):
        if f.name.startswith('._') or '-prewarm-' in f.name: continue
        if f.with_suffix('.mtl4a').name not in keep: f.unlink()
    write_changed(out / 'prebuilt.tsv', st)
    prewarm = update_prewarm(a, lib_dir, out, work, gpus, zero, scratch=scratch, digests=lib_digests)
    rest = list(dict.fromkeys([*rest, *map(pair_of, failed_bases)]))   # the pairs the device still builds: those with function constants, then those metal-tt failed on
    rp = out / 'rest_pairs.tsv'
    if rest: write_changed(rp, ''.join(f'{v}\t{f}\n' for v, f in rest))
    else: rp.unlink(missing_ok=True)
    write_changed(out / 'archive.tsv', f'# the pipeline archive made offline (dm/gfx/tools/pso_offline.py); the host reads prebuilt.tsv, not this file\narch\t{" ".join(archs)}\n'
                                     f'platform\t{a.platform}\t{osmin}\ntoolchain\t{tv}\nbases\t{len(bases)}\nrest\t{len(rest)}\ncompute\t{len(computes)}\n'
                                     f'failed\t{len(set(failed_bases))} bases, {len(set(failed_computes))} compute pipelines (metal-tt could not compile them: left to the device)\n'
                                     + (f'files\t{" ".join(f"{arch} {len(files)}" for arch, files in sorted(published.items()))}\n' if any(len(f) > 1 for f in published.values()) else '')
                                     + (f'prewarm\t{prewarm}\n' if prewarm is not None else ''))
    save_run(work, quick, out, archs)
    return 0


if __name__ == '__main__':
    sys.exit(main())
