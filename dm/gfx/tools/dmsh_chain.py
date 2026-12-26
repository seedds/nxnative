#!/usr/bin/env python3
# Translation chain version of the B shader library: one version for every game, which the host is compiled with (dm/gfx/nvn/dmsh_chain.h). The build result must be determined by source alone.
# Chain version V = first 12 digits of the sha256 of the contents of the following in-repo files + the translation options: this script, dmsh_build.py, dmsh_fetch.py (readable-tile version), dmsh_vin.py (shadow vertex inputs), dmsh_pull.py and dmsh_pull.metal (pulling vertex inputs),
# dmsh_geometry.py, dmsh_facts.py, dmsh_rewrite.py, dmsh_reflect.py and dmsh_entry.py (a shader's MSL rewrites, reflection and entry points), the library ABI dm/gfx/nvn/dmsh_abi.h with its reader dmsh_abi.py, the dmsh_xlate sources (Program.cs, csproj), the iOS compile convention ios_metal.py, the Mac host's minimum macOS dm/mac/min_os.mk (MAC_MIN), and the tool lock dmsh_chain.lock (measured fingerprints of the native translator, which holds the Ryujinx shader library / spirv-cross / metal compiler).
# A game's own inputs are not part of V: its profile's shader tables and nvn_* / shader_* keys are in each shader's cache key (dmsh_build.py shader_key), so a change rebuilds the shaders it affects,
# and their digest (inputs below) stamps the library: <cache dir>/b-<V>/inputs.tsv says which game and which inputs it was built from. c1_full.tsv / cb_extent.tsv name V and that digest in their
# header (dm/tools/shader_lib.py table_head), and the host takes them only when both match its library; build_ipa.sh packs a library only when its digest is the profile's.
# The build (dmsh_build.py) writes into <cache dir>/b-<V>/ and the reflection json records chain = V; at compile time the host takes V from dm/gfx/nvn/dmsh_chain.h, loads only from b-<V>/ and verifies each json.
# Usage: dmsh_chain.py                    print V (default options)
#       dmsh_chain.py --header            rewrite dm/gfx/nvn/dmsh_chain.h (run after changing any file listed above, and commit it with the change)
#       dmsh_chain.py --inputs            print the digest of the current game profile's inputs (DM_GAME), as b-<V>/inputs.tsv records it
#       dmsh_chain.py --xlate-source-sha  print the digest of dmsh_xlate's own sources and vendored Ryujinx inputs (stamped into dmsh_xlate by native_tools.sh)
#       (checking the tools against dmsh_chain.lock, and rewriting it, is tool_lock.py's: the checks decide no output, so they are outside V and the shaders' cache keys)
# Environment: XLATE_DEBUG / XLATE_REDUCED (same meaning as in dmsh_build.py, default 1 / 1), DMSH_SCONST (dmsh_wide.constant_reads, default fp; non-default options yield a different V, which the host will not load)
from typing import Any
import gzip, os, sys, ast, hashlib
from pathlib import Path
DM_ROOT = os.environ.get('DM_ROOT') or os.path.expanduser('~/dm-work')   # Workspace root (game files, build outputs and run artifacts are all under it)
HERE = os.path.dirname(os.path.abspath(__file__)); GFX = os.path.dirname(HERE); HOME = os.path.expanduser('~')
FILES = ['tools/dmsh_chain.py', 'tools/c1_guard.py', 'tools/dmsh_build.py', 'tools/dmsh_atomic.py', 'tools/dmsh_wide.py', 'tools/dmsh_fetch.py', 'tools/dmsh_vin.py', 'tools/dmsh_pull.py', 'tools/dmsh_pull.metal', 'tools/dmsh_alpha.py', 'tools/dmsh_logic.py', 'tools/dmsh_side.py', 'tools/dmsh_rewrite.py', 'tools/dmsh_reflect.py', 'tools/dmsh_entry.py', 'tools/dmsh_geometry.py', 'tools/dmsh_tess.py', 'tools/dmsh_mesh.py', 'tools/dmsh_pvm.py', 'tools/dmsh_meshstage.py', 'tools/dmsh_facts.py', 'tools/dmsh_ampere.py', 'tools/dmsh_metalwa.py', 'nvn/dmsh_abi.h', 'tools/dmsh_abi.py', 'tools/dmsh_xlate/Program.cs', 'tools/dmsh_xlate/dmsh_xlate.csproj', '../ios/tools/ios_metal.py', 'tools/dmsh_chain.lock']
# This target-specific lowering lives in the vendored translator. Include its
# sources as well as the rebuilt translator's fingerprint; no old shader cache can bypass it.
FILES += ['../third_party/ryujinx/src/Ryujinx.Graphics.Shader/' + f for f in (
    'Instructions/InstEmitAluHelper.cs', 'Instructions/InstEmitMemory.cs', 'Instructions/InstEmitSurface.cs', 'Instructions/InstEmitTexture.cs', 'IntermediateRepresentation/TextureFlags.cs', 'IntermediateRepresentation/TextureOperation.cs',
    'Translation/TranslationFlags.cs', 'Translation/HostCapabilities.cs', 'Translation/ResourceManager.cs',
    'Translation/Transforms/GeometryToCompute.cs', 'Translation/ResourceReservations.cs', 'Translation/TranslatorContext.cs', 'Translation/Translator.cs', 'Translation/EmitterContext.cs', 'Translation/ShaderDefinitions.cs', 'CodeGen/Spirv/Instructions.cs',
    'StructuredIr/ShaderProperties.cs', 'StructuredIr/AstOperand.cs', 'StructuredIr/AstOptimizer.cs', 'StructuredIr/StructuredProgram.cs', 'StructuredIr/FirstStoreHoist.cs',
    'Constants.cs', 'ShaderProgramInfo.cs', 'TextureDescriptor.cs',
    'Translation/Optimizations/BindlessElimination.cs', 'Translation/Optimizations/Optimizer.cs',
    'Translation/Optimizations/GlobalToStorage.cs', 'Translation/Optimizations/GlobalToStorage.UnifiedGmem.cs', 'CodeGen/Spirv/SpirvGenerator.cs')]
FILES += ['tools/' + f for f in ('dmsh_rt.py', 'dmsh_rt_build.py', 'dmsh_rt_compile.py', 'shader_split.py', 'shader_binary.py', 'dmsh_wrap.py', 'visual_concepts.py', 'spelunky_assets.py', 'halley_pack.py', 'vfs3.py', 'drp.py', 'parc.py', 'iga.py', 'diesel_bundle.py')]
FILES += ['../tools/decomp.py']
FILES += ['../third_party/ryujinx/src/Ryujinx.Graphics.Shader/' + f for f in (
    'IGpuAccessor.cs', 'Decoders/DecoderAmpere.cs', 'Instructions/InstEmitAmpere.cs',
    'Instructions/InstEmitAmpereAlu.cs', 'Instructions/InstEmitAmpereMem.cs',
    'Instructions/InstEmitAmpereTensor.cs', 'Instructions/InstEmitFloatArithmetic.cs',
    'IntermediateRepresentation/Instruction.cs', 'StructuredIr/InstructionInfo.cs',
    'StructuredIr/GotoElimination.cs', 'CodeGen/Spirv/CodeGenContext.cs', 'CodeGen/Spirv/Declarations.cs',
    'CodeGen/Spirv/RayQuery.cs', 'Translation/NativeFunctionState.cs',
    'Translation/RayTracingControlFlow.cs', 'Translation/RayTracingDriver.cs',
    'Translation/RayTracingHitContext.cs', 'Translation/RayTracingProgram.cs', 'Translation/RayTracingSurfaces.cs')]
FILES += ['../third_party/ryujinx/src/Spv.Generator/Autogenerated/CoreGrammar.cs']
FILES += ['../mac/min_os.mk']   # MAC_MIN below
# The Mac libraries are compiled for the Mac host's minimum macOS (dm/mac/min_os.mk), as the host's own Metal libraries are (dm/host/Makefile MSL_MIN_macosx). The deployment target
# sets the Metal language version: with none the compiler takes the build Mac's system, so one source compiled on macOS 27 and failed on macOS 26 (a reference parameter with no address
# space, which the newer language accepts: GitHub issue #2272), and a library made on the newer system names a language version the older one does not load. The NVN chain
# (MAC_METAL below), vk_shaders.py and gl_shaders.py pass this flag on every Mac compile; the iPhone's is ios_metal.py's
# Read when asked (MAC_MIN, MAC_MIN_FLAG, MAC_METAL below), not at import: an import needs only the inventory (FILES), which pr_areas.py and the tests read without min_os.mk
def mac_min():
    with open(os.path.join(GFX, '../mac/min_os.mk')) as f: return f.read().split('MACOS_MIN := ')[1].split()[0]
# The Mac compile of a game's shaders (dmsh_build.py; the iPhone's is ios_metal.py METAL). It is here, not in dmsh_build.py, which runs a build when imported, so tests compile with it
# -fpreserve-invariance: vertex positions are marked [[invariant]], but without this flag Metal does not promise that two different shaders compute the same expression to the same value; on Maxwell the same multiply-adds always agree.
# Super Mario Odyssey draws a depth pre-pass with alRenderDepthOnly, then the G-buffer with another vertex shader and depth test less-or-equal: a hair off and the test failed, leaving those pixels with old content (Cap Kingdom's ground in 32x32 blocks)
# -O1: the front end's -O2 (CorrelatedValuePropagation, then SimplifyCFG) folds the translated shaders' repeated tests of one value into switches whose cases jump past their own join.
# Apple's GPU backend then exceeds its control-flow ID budget ("Max Unstruct ID 758 ... exceeds supported limit", a note, not an error) and falls back to a slower lowering:
# Odyssey's alRenderMaterialUber took 25 minutes and 17.3 MB of GPU code, 31 s and 1.3 MB at -O1. Ordinary shaders come out within a few percent either way (the backend optimizes again)
# -fwrapv: signed integer overflow wraps, as SPIR-V's integer arithmetic and the Switch's GPUs do; in MSL it is undefined, and the front end folds around it. Ocarina of Time's mesh shader
# 35785cddc971290c sign-extends a packed 16-bit vertex field as a = w * 65536, then (a >> 31) << 16 | uint(a) >> 16; without the flag the compiler took the sign bits from bits 15-30 of w,
# so the lightmap / probe UV's x came out far too large and models drawn with mesh shaders took their ambient light from the wrong texels (the bright band on the Deku Tree's walls).
# The flag also drops inbounds from pointer arithmetic (Metal's clang has no -fwrapv-pointer) and keeps loop bounds that may wrap (test_dmsh_wrapv.py)
# -fmetal-math-mode=relaxed: as the iOS libraries (dm/ios/tools/ios_metal.py). The translated shaders write Maxwell's NaN and infinity behaviour as explicit selects and multiplies by an infinity
# constant; the default fast mode lets the GPU compiler assume neither exists and folds them away (Godzilla: Destroy All Monsters Melee Remastered's tonemap pass drew black)
# -mmacosx-version-min: the deployment target, above
def mac_metal(): return ['xcrun', '-sdk', 'macosx', 'metal', '-c', '-O1', f'-mmacosx-version-min={mac_min()}', '-fpreserve-invariance', '-fwrapv', '-fmetal-math-mode=relaxed']
def __getattr__(name) -> Any:   # MAC_MIN, MAC_MIN_FLAG and MAC_METAL as the module's constants (PEP 562), each read from min_os.mk when used
    if name == 'MAC_MIN': return mac_min()
    if name == 'MAC_MIN_FLAG': return f'-mmacosx-version-min={mac_min()}'
    if name == 'MAC_METAL': return mac_metal()
    raise AttributeError(f'module {__name__!r} has no attribute {name!r}')
# The MSL that spirv-cross writes for every shader of the chain (dmsh_build.py XC; tests convert with MSL_VERSION too). 3.2 is what both deployment targets compile (macOS 26.6, iOS 18) and the
# first version in which spirv-cross writes a memory barrier as the fence it is: OpMemoryBarrier (MEMBAR.CTA, .GL / .SYS) becomes atomic_thread_fence at threadgroup or device scope, with no
# execution barrier, and OpControlBarrier (BAR.SYNC) is always written. Below 3.2 it wrote both MEMBARs as one threadgroup_barrier, an execution barrier, and left out a BAR.SYNC that
# directly followed one (spirv_msl.cpp, OpControlBarrier): a fence made of that line ordered memory and no longer waited for the group (GitHub issue #2786). 3.1's texture atomics follow
MSL_VERSION = '30200'
CROSS_MSL = ['--msl', '--msl-version', MSL_VERSION, '--msl-argument-buffers', '--msl-texture-buffer-native']
INPUT_TABLES = ['shader_facts.tsv', 'shader_map.tsv', 'shader_map.tsv.conflicts.tsv', 'shader_pairs.tsv', 'pso_pairs.tsv', 'bf_want.tsv', 'geo_mesh.tsv', 'geo_pairs.tsv']   # in the game profile folder
LOCK = os.path.join(HERE, 'dmsh_chain.lock'); HEADER = os.path.join(GFX, 'nvn/dmsh_chain.h')
STAMP = 'inputs.tsv'   # in the library directory b-<V>/
# the translator defaults to the in-repo build that matches the lock file (dm/tools/native_tools.sh; a rebuild has another fingerprint)
XLATE_DIR = os.path.dirname(os.environ.get('XLATE', os.path.join(HERE, 'dmsh_xlate_bin/dmsh_xlate')))
# spirv-cross likewise: the in-repo build (spirv_cross_bin/build.sh, a pinned upstream commit) that matches the lock file, not the one on PATH, so every Mac converts with the same build
SPIRV_CROSS = os.environ.get('SPIRV_CROSS', os.path.join(HERE, 'spirv_cross_bin/spirv-cross'))

def storage_constant_mode():
    return os.environ.get('DMSH_SCONST', 'fp')

def options():
    return 'debug=%s reduced=%s sconst=%s' % (os.environ.get('XLATE_DEBUG', '1') != '0', os.environ.get('XLATE_REDUCED', '1') == '1', storage_constant_mode())

def version():
    h = hashlib.sha256()
    for f in FILES:
        h.update(f.encode() + b'\0' + open(os.path.join(GFX, f), 'rb').read() + b'\0')
    h.update(options().encode())
    return h.hexdigest()[:12]

def code_form(source, blank=()):
    """The part of a Python source that can change what it computes, as bytes: the AST dump (comments, blank lines, formatting and line numbers are not in it) without docstrings, and with the bodies of
    the functions named in `blank` replaced by `pass` (dmsh_build.py: the rule functions, which have their own per-shader fingerprints). Anything else, a constant, a string literal that is not a
    docstring, a default argument, a decorator, changes it. ast.dump's text differs between Python versions, so the version is part of the form: two Macs with different Pythons just do not share a cache"""
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            if getattr(node, 'name', None) in blank: node.body = [ast.Pass()]
            elif node.body and isinstance(node.body[0], ast.Expr) and isinstance(node.body[0].value, ast.Constant) and isinstance(node.body[0].value.value, str):
                node.body = node.body[1:] or [ast.Pass()]
    return ('python %d.%d\0' % sys.version_info[:2]).encode() + ast.dump(tree).encode()

def load_game():   # the current game profile (DM_GAME), only for what needs one: the version itself does not
    sys.path.insert(0, os.path.join(GFX, '../games')); import game
    return game.load()

def profile_rows(g):   # the profile keys that change how a shader is built (nvn_*, shader_*)
    return ''.join(f'{k}\t{chr(9).join(v)}\n' for k, v in g.rows if k.startswith(('nvn_', 'shader_'))).encode()
PER_SHADER_KEYS = ('shader_no_opt',)   # keys that name shaders: each counts only in the keys of the shaders it names (dmsh_build.py shader_key)
def shared_rows(g):   # the profile keys that change how every shader is built: profile_rows without PER_SHADER_KEYS
    return ''.join(f'{k}\t{chr(9).join(v)}\n' for k, v in g.rows if k.startswith(('nvn_', 'shader_')) and k not in PER_SHADER_KEYS).encode()

def manifest_path(g):
    gz = g.table('pso_manifest.tsv.gz')
    return gz if gz.exists() else g.table('pso_manifest.tsv')

def table_pairs(p, kind=None):
    """{(vertex key, geometry key)} of a pair table: geo_mesh.tsv's or geo_pairs.tsv's rows (kind None), or the G rows of a pipeline record (kind 'G'); a missing table has none"""
    out = set()
    if not p.exists(): return out
    raw = p.read_bytes()
    text = (gzip.decompress(raw) if raw.startswith(b'\x1f\x8b') else raw).decode('utf-8')
    for ln in text.splitlines():
        c = ln.split('\t') if kind else ln.split()
        if kind: c = c[1:] if c[:1] == [kind] else []
        elif not ln.strip() or ln.startswith('#'): continue
        if len(c) >= 2 and c[0] and c[1]: out.add((c[0][:16], c[1][:16]))
    return out

def mesh_pairs(g, package=None):
    """The vertex / geometry pairs that may get a mesh library (dmsh_mesh.py; dmsh_build.py builds one where the geometry shader has a lean passthrough kernel): every pair of a shader
    variation, which the split writes (geo_pairs.tsv: the profile's, else the split's copy beside the package, as pso_pairs.tsv), those the game drew with a lean geometry kernel and no
    mesh library, which the host writes to the pipeline record as G rows (pso_manifest.tsv.gz / pso_manifest.tsv; nvn_geometry.inc geo_mesh_fn), and the hand-written geo_mesh.tsv, for pairs no variation
    names (NieR:Automata's separate programs)"""
    geo = g.table('geo_pairs.tsv')
    if not geo.exists() and package: geo = Path(package).resolve().with_name('geo_pairs.tsv')
    return asked_mesh_pairs(g) | table_pairs(geo)

def asked_mesh_pairs(g):
    """The pairs drawn (the pipeline record's G rows) or named by hand (geo_mesh.tsv): those whose mesh library failing is a red line; a variation pair no one drew only counts"""
    return table_pairs(manifest_path(g), 'G') | table_pairs(g.table('geo_mesh.tsv'))

def inputs(g):
    """Digest of a game profile's inputs to its shader library: the shader tables (a missing one counts as such) and the nvn_* / shader_* keys. Of the pipeline record only its G rows
    (mesh_pairs), and only when it has any: a profile whose record has none keeps its digest, and recording other pipelines again changes nothing"""
    h = hashlib.sha256()
    for f in INPUT_TABLES:
        p = g.table(f)
        h.update(f'game/{f}'.encode() + b'\0' + (p.read_bytes() if p.exists() else b'missing') + b'\0')
    rec = table_pairs(manifest_path(g), 'G')
    if rec: h.update(b'game/pso_manifest.tsv G\0' + ''.join(f'{v}\t{k}\n' for v, k in sorted(rec)).encode() + b'\0')
    h.update(profile_rows(g))
    return h.hexdigest()[:12]

def write_stamp(lib, game_id, digest):   # read back by shader_lib.read_stamp (a library folder or its image)
    tmp = os.path.join(lib, STAMP + '.tmp')
    with open(tmp, 'w') as f: f.write(f'# the game and the profile inputs this library was built from (dm/gfx/tools/dmsh_chain.py inputs)\ngame\t{game_id}\ninputs\t{digest}\n')
    os.replace(tmp, os.path.join(lib, STAMP))

XLATE_RYU_SUFFIXES = ('.cs', '.csproj', '.glsl', '.props')

def xlate_source_files(gfx_dir=None):
    """All in-repo source files compiled into dmsh_xlate, sorted by POSIX path relative to dm/."""
    gfx = Path(gfx_dir) if gfx_dir is not None else Path(GFX)
    dm_dir = gfx.parent
    files = [gfx / 'tools/dmsh_xlate/Program.cs', gfx / 'tools/dmsh_xlate/dmsh_xlate.csproj']
    ryu = dm_dir / 'third_party/ryujinx'
    if ryu.is_dir():
        for root, dirs, names in os.walk(ryu):
            dirs[:] = sorted(d for d in dirs if d not in ('bin', 'obj') and not d.startswith('.'))
            for name in sorted(names):
                if name.startswith('.') or not name.endswith(XLATE_RYU_SUFFIXES):
                    continue
                files.append(Path(root) / name)
    return sorted(files, key=lambda p: p.relative_to(dm_dir).as_posix())

def xlate_source_sha(gfx_dir=None):   # stamped into dmsh_xlate by native_tools.sh (dmsh_xlate --source-sha): Program.cs, dmsh_xlate.csproj and all compiled dm/third_party/ryujinx inputs
    gfx = Path(gfx_dir) if gfx_dir is not None else Path(GFX)
    dm_dir = gfx.parent
    h = hashlib.sha256()
    for p in xlate_source_files(gfx):
        h.update(p.relative_to(dm_dir).as_posix().encode() + b'\0' + p.read_bytes() + b'\0')
    return h.hexdigest()[:16]

def header_text(v):
    return (f'// Generated file (dm/gfx/tools/dmsh_chain.py --header): the B shader library translation chain version this source tree expects (default options), one for every game;\n'
            f'// the host loads only <library dir>/b-<V>/. Run dmsh_chain.py --header after changing the chain\'s tools and commit this file with the change\n'
            f'#define DMSH_CHAIN "{v}"\n')

if __name__ == '__main__':
    a = sys.argv[1:]
    if a == ['--header']:
        open(HEADER, 'w').write(header_text(version()))
        print(version())
    elif a == ['--inputs']: print(inputs(load_game()))
    elif a == ['--xlate-source-sha']: print(xlate_source_sha())
    elif not a: print(version())
    else: sys.exit(__doc__ if __doc__ else 'usage: see the file header')
