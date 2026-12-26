#!/usr/bin/env python3
# Provisional game profiles: the profile keys a game's own files decide, for a game without a hand-made profile in dm/games (scripts/build_ipa_from_nsp.py writes them).
# facts_of(ExeFS, RomFS) reads the code modules (dynamic symbols, sizes, SDK strings) and the RomFS file headers (a romfs_manifest.tsv from nx_extract --manifest, or a RomFS folder);
# guess(facts) turns the facts into profile keys, each with the reason written above it in game.tsv. Every rule was checked against the hand-made profiles; --check runs that comparison again.
# The alias / heap split of a game with virtual address memory that sets a heap needs its heap request:
# the NSP script's heap check boots it on the Mac until that request (heap_signals below), a few seconds. The keys no short run decides (tex_flush_upload,
# tex_dirty_upload, core_preempt, present_interval) keep their defaults for a developer: a minute's boot without input
# cannot tell the games that need them (Tears of the Kingdom) from those that only use what they answer (Breath of the Wild's flushed textures).
# Usage: profile_guess.py <ExeFS dir> <romfs_manifest.tsv | RomFS dir>   the facts and the guessed keys
#        profile_guess.py --check [<NSP root>]                        every profile in dm/games against its extraction under <NSP root> (default /Volumes/T7/nsp): where the guess differs
import collections, re, struct, sys, zipfile, zlib
from pathlib import Path
from typing import TypedDict

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / 'tools')); import npdm as _npdm, nso_syms   # NPDM reader; dynamic symbols, the host's hooks
from romfs import Path, os, open, is_image, source, reuse_descriptors
from romfs_image import ARTIFACTS   # a dump tool's files in a RomFS folder, not game files
sys.path.insert(0, str(HERE.parent / 'gfx/tools'))
from shader_binary import CTL_MAGIC, UE3_TAG, ue3_chunk_start, ue3_package

MAGICS = [(b'UnityFS\0', 'UnityFS'), (b'UnityWeb', 'UnityWeb'), (b'UnityRaw', 'UnityRaw'), (b'BNSH', 'BNSH'), (b'BAHS', 'BAHS'), (b'SARC', 'SARC'), (b'Yaz0', 'Yaz0'),
          (bytes.fromhex('28b52ffd'), 'zstd'), (b'FRES', 'bfres'), (b'BNTX', 'BNTX'), (b'BWAV', 'BWAV'), (b'FSAR', 'BFSAR'), (b'CPK ', 'CRI CPK'), (b'CRID', 'CRI USM'),
          (b'@UTF', 'CRI UTF'), (b'AKPK', 'Wwise pck'), (b'BKHD', 'Wwise bnk'), (b'FSB5', 'FMOD'), (b'\x89PNG', 'PNG'), (b'RIFF', 'RIFF'), (b'OggS', 'Ogg'), (b'PK\x03\x04', 'zip'), (b'NSO0', 'NSO'),
          (bytes.fromhex('03022307'), 'SPIR-V'), (b'@FSL', 'FSL shader'), (b'ONEPACK\0', 'Trinity pack'), (b'ARC\0', 'MT Framework ARC'), (b'SCNE', 'Bezel Engine archive'), (b'XNB', 'XNB'), (b'pkzl', 'PlatinumGames PKZ'),
          (b'KPKA', 'RE Engine PAK'), (struct.pack('<Q', 0x0A11DA1A), 'RenderDragon material'), (b'IDCL\x0c\0\0\0', 'id Tech IDCL')]
# More archives and shader files that dm/gfx/tools/shader_split.py takes by a constant at their start, for the survey only: no profile rule asks for one. A format it knows by something else is not here:
# a footer (Unreal paks, LSPK, RDHS), a file's name or an index beside it (CASC, Diesel, LINKDATA, Diablo III's packages), a tag shared with other files (Unreal Engine 3 packages) or a table's shape
SPLIT_READS = [(b'NCTT', 'Telltale ttarch2'), (b'ZCTT', 'Telltale ttarch2'), (b'HALLEYPK', 'Halley pack'), (b'\x05SER', 'id Tech RES'), (b'MDB1', 'Media.Vision MVGL'), (b'CRA.', 'Camelot CRA'), (b'VZIP', 'VZIP'),
               (b'PK\xff\xff', 'Avalanche Octane zip'), (b'arh1', 'Monolith ARH'), (b'arh2', 'Monolith ARH'), (b'HCPS', 'Monolith HCPS'), (b'xbc1', 'Monolith XBC1'), (b'scimitar\0', 'Anvil forge'), (b'PDAT', 'phx PDAT'),
               (b'RPF6', 'RAGE RPF6'), (b'BIG4', 'EA BIG4'), (b'EASF', 'EA EASF'), (b'NXSHADER', 'EA NXSHADER'), (b'chunkzip', 'EA chunkzip'), (b'\x00\xd1\xce\x01', 'Frostbite toc'), (b'kit!', 'KIT archive'),
               (b'WEST', 'Snowdrop SDF'), (b'BERG', 'Snowdrop SDF'), (bytes.fromhex('0dcff77f'), 'Falcom PKA'), (b'PKH\0', 'Shift PKH'), (b'IDRK0000', 'KTGL IDRK'), (b'PDRK0000', 'KTGL IDRK'), (b'SPKG', 'KTGL SPKG'),
               (b'2KPR\x01', 'Glacier RPKG'), (b'YCD\0\x08\0\0\0', 'YCD pack'), (b'IGA\x1a\r\0\0\0', 'Alchemy IGA'), (b'PARC\x02', 'Ryu Ga Gotoku PARC'), (b'BSA\0i\0\0\0', 'Creation Engine BSA'), (b'PPKG\x02\0\0\0', 'KT Engine PPKG'),
               (b'BPAK' + struct.pack('<3I', 1, 2, 1), 'Jade BPAK'), (bytes.fromhex('5824f3a9'), 'Next Level Games dict'), (bytes.fromhex('50ec12ba'), 'UbiArt IPK'), (b'FPUV', 'Vector Unit APF'), (b'bnd2', 'Criterion Bundle 2'),
               (b'RAHS', 'GIANTS SHARC'), (b'GDPC\x03\0\0\0', 'Godot PCK 3'), (b'RFRM', 'Retro Studios RFRM'), (b'VFS2', 'VFS2'), (b'VFS3', 'VFS3'), (b'GFLXPACK', 'Game Freak GFPAK'), (b'SRYK', 'Virtuos VBF'),
               (b'PACx403L', 'Hedgehog Engine PACx'), (b'PACx402L', 'Hedgehog Engine PACx'), (b'PACx405L', 'Hedgehog Engine PACx'), (b'MuxFDMR\x02', 'Sumo MuxFDMR'), (b'KPKl', 'Keen PAK'), (b'bKPK', 'Keen PAK'), (b'#EMZ', 'EMZ'),
               (b'PAK2\x01\0\x01\0', 'Super Evil Megacorp PAK2'), (b'BDF3', 'FromSoftware dvdbnd'), (b'BHD5', 'FromSoftware dvdbnd'), (b'DCX\0', 'FromSoftware DCX'), (struct.pack('<Q', 0xABCDEF9876543210), 'Smash Ultimate data.arc'),
               (b'-==--==--==--==-', 'Unreal IoStore TOC'), (b'BMSG', 'Unreal Engine 3 shader cache'), (b'FZLC', 'REDengine 3 shader cache'), (b'CPCK', 'CryEngine CPCK'), (b'CIVBSF\0\0', 'Firaxis CIVBSF'),
               (b'SHADERS\0', 'DrinkBox shaders'), (b'GPUCODEONLY\0', 'Anvil shader data'), (b'SBIN\x71\0\0\0', 'Anvil shader data'), (b'SHN!', 'Shin\'en SHN'), (b'RYHP', 'PhyreEngine'), (b'MSHD', 'MercurySteam MSHD'),
               (b'HBH1', 'Level-5 HBH1'), (b'NNDXDHSC', 'Level-5 NNDXDHSC'), (b'NXSD', 'NXSD shader')]
HEADERS = MAGICS + SPLIT_READS
PACKED = {'UnityFS', 'UnityWeb', 'Yaz0', 'zstd', 'BWAV', 'CRI CPK', 'CRI USM', 'Wwise pck', 'FMOD', 'PNG', 'Ogg', 'zip', 'Trinity pack', 'MT Framework ARC', 'Bezel Engine archive', 'PlatinumGames PKZ', 'RE Engine PAK'}   # file headers of compressed / media formats (zip_store)
# Unreal by its name, which every Unreal 4 / 5 main here has; 'UE4' alone is no marker: it is a build path in Octopath Traveler II's main, and four bytes of machine code in Unreal 5 mains and in PRAGMATA's
# (RE Engine), whose DLSS module also has a 'UE4 generic plugin' string. RE Engine by its via.render.* type names (PRAGMATA's main: 1,925)
# IL2CPP by the metadata file every IL2CPP player opens: Unity 2022's main (Ace Attorney Investigations Collection) has no il2cpp_ API names, Engage's 2020.3 has both
MARKERS = [(b'nvnBootstrapLoader', 'NVN'), (b'vkCreateInstance', 'Vulkan'), (b'eglGetProcAddress', 'EGL / OpenGL'), (b'global-metadata.dat', 'Unity IL2CPP'), (b'UnityEngine', 'Unity'),
           (b'sead::', 'Nintendo sead'), (b'agl::', 'Nintendo agl'), (b'gsys::', 'Nintendo gsys'), (b'Unreal', 'Unreal'), (b'via.render.', 'RE Engine'), (b'Havok', 'Havok'), (b'CRIWARE', 'CRIWARE'), (b'Wwise', 'Wwise'),
           (b'MonoGame.Framework', 'MonoGame'), (b'FMOD mixer', 'FMOD')]
GLSLC_MAGIC = b'\x91\x68\x86\x19'   # GLSLC compiler outputs (shader_split.py glslc_shaders)
GL_SRC = rb'\0#version [0-9]'      # a GLSL source string as dm/gfx/tools/gl_shaders.py takes it from main (Balatro's main has none, only glslang's messages that start with '#version:')
GL_ENTRY = rb'\bvoid\s+main\s*\('  # a whole shader has its entry point (gl_shaders.py GL_ENTRY): DOOM 3's main holds two prefixes its renderer puts before the GLSL it generates at run time


def gl_sources(img):
    """the GLSL sources gl_shaders.py takes from a main: '#version' strings (GL_SRC) that define an entry point"""
    return sum(1 for m in re.finditer(GL_SRC, img) if re.search(GL_ENTRY, img[m.start() + 1:img.find(b'\0', m.start() + 1, m.start() + 0x10000)]))


def gl_name_count(img, imports):
    """An EGL renderer's GL names can be C strings or UTF-16LE managed literals."""
    if 'eglCreateWindowSurface' not in imports: return 0
    return img.count(b'glShaderSource') + img.count('glShaderSource'.encode('utf-16-le'))


GL_FILES = ('.mvgl', '.vert', '.frag', '.glsl')   # formats detected from file names alone, including in the survey manifest
GL_FIXED_NAMES = ('glVertexPointer', 'glMatrixMode', 'glEnableClientState')


def gl_fixed_calls(img, imports):
    return any(name in imports or name.encode() + b'\0' in img or (name + '\0').encode('utf-16-le') in img for name in GL_FIXED_NAMES)


RO_LOOKUP = '_ZN2nn2ro12LookupSymbolEPmPKc'
VK_CREATE_NAMES = (b'\0vkCreateInstance\0', b'\0vkCreateDevice\0')
VK_DRAW_CMDS = (b'\0vkCmdDraw\0', b'\0vkCmdDrawIndexed\0', b'\0vkCmdDrawIndirect\0', b'\0vkCmdDrawIndexedIndirect\0')


def _vk_imports(imports):
    return {s for s in imports if re.match(r'vk[A-Z]', s)}


def named_vulkan(img, imports):
    """Whether main resolves Vulkan by name rather than importing its commands statically.

    Matches RenderDragon loading vkGetInstanceProcAddr through nn::ro::LookupSymbol (Minecraft), or a main that
    imports only vkGetInstanceProcAddr and names instance/device creation, graphics pipeline creation, and a core
    draw command (MARVEL Cosmic Invasion), while excluding unused SDL loaders (Balatro).
    """
    if not all(name in img for name in VK_CREATE_NAMES): return False
    vk = _vk_imports(imports)
    if RO_LOOKUP in imports and not vk:
        return b'\0vkGetInstanceProcAddr\0' in img
    return (vk == {'vkGetInstanceProcAddr'}
            and b'\0vkCreateGraphicsPipelines\0' in img
            and any(name in img for name in VK_DRAW_CMDS))


APP_POOL = 0xCD500000               # the application memory pool of a 4 GB Switch (3285 MiB), what every profile but Engage's reports
OUNCE_POOL = 0x240000000            # a Switch 2 game's (9 GB of 12 GB, not measured; Donkey Kong Bananza's heaps do not fit in a Switch 1 pool)
MiB = 1 << 20
SDK_VERSION = re.compile(rb'(?i)NintendoSDK_nnSdk-(?:[a-z]+_)?([0-9_]+)')   # SDK 12 spells it NintendoSdk_, SDK 16 NintendoSDK_; the Switch 2's SDKs name a variant (nnSdk-Generic_22_2_0, loader.c dm_sdk_major)
UNITY_VERSION = re.compile(rb'(?<![0-9.])(?:5\.[56]|(?:20[12][0-9]|6000)\.[0-9]+)\.[0-9]+[abfp][0-9]+(?![0-9.])')   # 5.5.0p1, 2021.3.16f1, 2017.1.2p4 (a patch release), 6000.0.58f2 (Unity 6)
# The Unity versions whose Shader objects dm/gfx/tools/unityfs.py has read: every registered game's (dm/tools/tests/test_docs.py compares the games table) and 2019.2 (Boomerang Fu 1.0,
# docs/reference/shaders.md). For the survey's text only: the reader goes by the serialized format and the Shader type hash, so a stripped file of a listed version can still have a hash it lacks
UNITY_READ = ('5.5', '5.6', '2017.1', '2017.2', '2017.4', '2018.1', '2018.2', '2018.3', '2018.4', '2019.1', '2019.2', '2019.3', '2019.4', '2020.1', '2020.2', '2020.3',
              '2021.2', '2021.3', '2022.3', '2023.2', '6000.0', '6000.1', '6000.3', '6000.4')


def glsl_sources(img):
    """Complete embedded GLSL strings, rather than a compiler's language preamble. Snowdrop ships a #version header with typedefs but no entry point, even when it uses only archived shaders.
    Three Houses embeds nine complete boot shaders. NRO callers that assemble shaders dynamically are detected separately by their glslcCompile import (build_sources)."""
    return sum(bool(re.search(GL_ENTRY, s)) for s in re.findall(rb'#version [^\0]*', img))


def glsl_text(head):
    """Whether a file's first bytes can be GLSL source: text, with no control byte. Turrican Anthology Vol. I's shaders/*.vert and *.frag are, and it hands them to glslcCompile. Skyward Sword HD's
    Shaders/Dummy.vert and Dummy.frag are AES-CTR ciphertext (7.99 bits per byte) that its main decrypts and compiles only when Shaders.arc.gz lacks a program, so their extension says nothing."""
    return bool(head) and not re.search(rb'[\x00-\x08\x0b\x0e-\x1f\x7f]', head)


def nso(path):
    """An NSO module: its three segments decompressed (the image without bss, dm/tools/nso.py), build ID, segment sizes and bss size; nso.Error (a ValueError) on a damaged file"""
    import nso
    m = nso.load(Path(path).read_bytes(), str(path))
    return bytes(m.image), m.build_id[:0x10].hex(), [sz for _, sz in m.segments], m.bss


def kind(m):   # a short name for what a module is: its NintendoSDK component, GLSLC, or the nn:: namespace most of its exports are in
    if m['comps']: return sorted(m['comps'])[0]
    if any(s.startswith('glslc') for s in m['exports']): return 'GLSLC'
    areas = collections.Counter(nso_syms.area(s) for s in m['exports'])
    return areas.most_common(1)[0][0] if areas else '?'


def _read_exact(f, n):
    """Read up to n bytes from an unbuffered binary stream, looping on short reads."""
    if n <= 0: return b''
    first = f.read(n)
    if not first or len(first) == n: return first
    out = bytearray(first)
    while len(out) < n:
        chunk = f.read(n - len(out))
        if not chunk: break
        out += chunk
    return bytes(out)


def _romfs_entries(romfs):   # (path, size, first 32 bytes, own) of every RomFS file: from a manifest or RomFS folder; own is False on sibling-program rows of a multi-program NUP manifest
    romfs = Path(romfs)
    if romfs.is_file() and not is_image(romfs):
        for line in romfs.read_text(errors='replace').splitlines():
            if line.startswith('#'): continue
            path, size, head, *scope = line.split('\t')
            yield path, int(size), bytes.fromhex(head), not (scope and scope[0])
        return
    with reuse_descriptors([str(romfs)]):
        for d, _, names in os.walk(romfs):
            for n in names:
                if os.fsencode(n) in ARTIFACTS: continue
                p = Path(d) / n
                with open(p, 'rb', buffering=0) as f: head = _read_exact(f, 32)
                yield '/' + str(p.relative_to(romfs)), p.stat().st_size, head, True


def romfs_files(romfs):   # (path, size, first 32 bytes) of every RomFS file: from nx_extract's manifest, or read from a RomFS folder
    for path, size, head, _ in _romfs_entries(romfs): yield path, size, head


def npdm(path):   # (system resource size, program ID) from main.npdm; a non-zero system resource means virtual address memory (Engage 16 MB); (0, None) without the file
    if not Path(path).exists(): return 0, None
    d = Path(path).read_bytes()
    try: pid = _npdm.program_id(d)
    except _npdm.Error: pid = None
    return _npdm.sys_resource(d), pid


def aarch64(path):   # main.npdm's flags (META +0xc) bit 0, Is64BitInstruction; clear = a 32-bit ARM program (Pikmin 3 Deluxe), which Apple silicon cannot run; True without the file
    if not Path(path).exists(): return True
    return _npdm.aarch64(Path(path).read_bytes())


def facts_of(exefs, romfs):
    """What the profile rules (and the survey report) need from a game's code modules and RomFS"""
    exefs = Path(exefs)
    F = {'mods': {}, 'ounce': False, 'markers': {}, 'sdkver': set(), 'comps': set(), 'unity': set(), 'glslc': 0, 'glsl_src': 0, 'gl_names': 0, 'gl_src': 0, 'sysres': 0, 'program': None}
    for p in sorted(exefs.iterdir()):
        with open(p, 'rb') as f:
            if f.read(4) != b'NSO0': continue
        img, bid, szs, bss = nso(p)
        syms = nso_syms.dynsyms(img)
        end = ((((len(img) + bss + 0x3FFF) & ~0x3FFF) + 0x4000 + 0xFFFF) & ~0xFFFF)   # where patch_nso.py would append the patch area (NEAR_PATCH_OFF)
        m = F['mods'][p.name] = {'bid': bid, 'sizes': szs, 'bss': bss, 'far': end > 0x7000000,   # far: the patch area goes before the base (patch_nso.py FAR), the bss counts as used memory (hle_svc.c big_bss_bytes)
                                 'imports': {s for s, defined, _ in syms if not defined}, 'exports': {s for s, defined, bind in syms if defined and bind in (1, 2)},
                                 'comps': {c.decode().rsplit('-', 1)[0] for c in re.findall(rb'NintendoSDK_(?!nnSdk)\w+-[0-9_]+', img)}}
        F['sdkver'] |= {v.decode() for v in SDK_VERSION.findall(img)}
        if (p.name == 'sdk' or re.fullmatch(r'subsdk\d+', p.name)) and b'spec: Ounce' in img: F['ounce'] = True   # built for the Switch 2 (loader.c dm_sdk_ounce)
        F['comps'] |= {c.decode() for c in re.findall(rb'SDK MW\+Nintendo\+([\w]+-[0-9_]+)', img)}
        for pat, name in MARKERS:
            if pat in img: F['markers'].setdefault(name, []).append(p.name)
        if p.name == 'main':
            F['unity'] = {v.decode() for v in UNITY_VERSION.findall(img)}
            F['glslc'], F['glsl_src'], F['gl_names'] = img.count(GLSLC_MAGIC), glsl_sources(img), gl_name_count(img, m['imports'])
            F['gl_src'] = gl_sources(img)
            F['gl_fixed_calls'] = gl_fixed_calls(img, m['imports'])
            F['named_vulkan'] = named_vulkan(img, m['imports'])
            F['main_markers'] = {name for pat, name in MARKERS if pat in img}
        m['kind'] = {'main': 'the game', 'sdk': 'nnSdk', 'rtld': 'rtld'}.get(p.name) or kind(m)
    F['sysres'], F['program'] = npdm(exefs / 'main.npdm')
    major = {v.split('_')[0] for v in F['sdkver']}
    F['sdk'] = min((int(v) for v in major if v.isdigit()), default=0)

    # RomFS: counts by top level (two levels: Unity keeps everything under Data/), extension and header magic
    R = F['romfs'] = {'n': 0, 'bytes': 0, 'tops': collections.Counter(), 'topb': collections.Counter(), 'exts': collections.Counter(), 'extb': collections.Counter(), 'extc': collections.Counter(),
                      'mags': collections.Counter(), 'magb': collections.Counter(), 'dirs': collections.Counter(), 'biggest': (0, ''), 'root': set()}
    for path, size, h, own in _romfs_entries(romfs):
        R['n'] += 1; R['bytes'] += size
        parts = path.strip('/').split('/')
        top = '/'.join(parts[:2]) if len(parts) > 2 else parts[0] if len(parts) > 1 else '(root)'
        R['tops'][top] += 1; R['topb'][top] += size
        ext = os.path.splitext(path)[1].lower()
        R['exts'][ext or '(none)'] += 1; R['extb'][ext] += size
        if len(parts) > 1: R['dirs'][parts[0]] += 1
        else: R['root'].add(parts[0])
        if own: R['biggest'] = max(R['biggest'], (size, path.strip('/')))
        mag = next((n for m, n in HEADERS if h.startswith(m)), None)
        if mag: R['mags'][mag] += 1; R['magb'][mag] += size
        if mag in PACKED: R['extc'][ext] += 1
    return F


# ---- Rules ----
def host_hooks():   # the host's own functions for imports, leaving out the HLE_FORCE wrappers that still call the module's function
    return nso_syms.host_hooks(str(HERE.parent / 'host'), forced=False)


def guess(F, hooks=None):
    """{key: (value, reason)} for the keys the files decide, in profile order; keys left out keep game.py's defaults"""
    G, mods, R = {}, F['mods'], F['romfs']
    imp = mods['main']['imports']
    hooks = host_hooks() if hooks is None else hooks
    preset = engine(F)

    # Code modules: a subsdk main takes nothing from (nothing the host does not supply itself) is not loaded: NVIDIA's OpenGL / Vulkan drivers and the Vulkan loader under a Vulkan game
    # (the host's Vulkan layer answers main's vk* calls, and a loaded driver would take them first), GLSLC and nn::pcm under Super Mario Galaxy. The movie modules stay.
    # NVIDIA's OpenGL and Vulkan drivers are never loaded: they program the GPU through NvRm, which the host does not have. Absolum (FNA3D on NVN) imports EGL for SDL3's GL support, never used
    keep, drop = [], []
    for name in sorted((m for m in mods if m != 'rtld'), key=load_order):
        if name in ('main', 'sdk') or ((imp & mods[name]['exports']) - hooks and mods[name]['kind'] not in GPU_DRIVERS): keep.append(name)
        else: drop.append(f'{name} ({mods[name]["kind"]})')
    G['modules'] = (' '.join(keep), f'not loaded, main takes nothing from them the host does not supply: {", ".join(drop)}' if drop else 'every module main imports from')


    # Memory: the guest block is 256 MB in front + heap region + stack region + alias region (hle_svc.c mem_init)
    giant = sum(m['bss'] for n, m in mods.items() if n in keep and m['far'])
    heap_api = HEAP_API in imp
    pool = OUNCE_POOL if F.get('ounce') else APP_POOL
    if F['sysres']:   # virtual address memory: Engage's 5 GB block. With a heap, the heap check moves the alias / heap split once it sees the heap the game asks for (Wonder, Tears of the Kingdom);
        # without one the game maps everything in the alias region itself (Hollow Knight: Silksong's Unity 6 through AllocateAddressRegion / AllocateMemoryPages, 1.5 GB in its first room;
        # Absolum's and Pokémon Legends: Z-A's StandardAllocator), which a 256 MB alias region cannot hold
        mem = (0x140000000, 0x118000000, pool, f'the NPDM declares {F["sysres"] // MiB} MB of system resource (virtual address memory) and main ' +
               ('sets a heap: a 5 GB block with a large alias region; the heap check sizes the heap region from the heap the game asks for' if heap_api else
                'never sets a heap: a 5 GB block with a 4.375 GB alias region, where the game maps its memory itself'))
    else:
        heap = max(0x10000000, -(-(pool - 64 * MiB - giant) // 0x10000000) * 0x10000000) if heap_api else 0x10000000
        mem = (0x30000000 + heap, 0x10000000, pool,
               ('main sets a heap of at most the pool − 64 MB' + (f' − {giant // MiB} MB of bss (counted as used memory)' if giant else '') + f': a {heap // MiB} MB heap region')
               if heap_api else 'main never sets a heap (its memory is its own bss): a 256 MB heap region')
    G['mem_reserve'] = (f'{mem[0]:#x}', mem[3]); G['mem_alias'] = (f'{mem[1]:#x}', ''); G['mem_stack'] = ('0x10000000', ''); G['app_pool'] = (f'{mem[2]:#X}'.replace('0X', '0x'), 'the sdk is built for the Switch 2 (spec: Ounce): its 9 GB pool' if F.get('ounce') else '')
    G['sys_resource'] = (f'{F["sysres"]:#x}', f'the NPDM declares {F["sysres"] // MiB} MB of system resource' + ('' if F['sysres'] else
                         ': IsVirtualAddressMemoryEnabled is false, as on Horizon (Big Brain Academy: Brain vs. Brain sets a heap only then)'))

    if 'Unreal' in F.get('main_markers', set()) and R['exts'].get('.pak') and 'nvnBootstrapLoader' in imp:
        G['shader_groups'] = ('ShaderArchive-Global-=global ShaderArchive-=game', 'the decoded shader code archives: the engine\'s global shaders and the game\'s material shaders')
    if 'RE Engine' in F.get('main_markers', set()) and R['mags'].get('RE Engine PAK'):
        G['shader_groups'] = ('re_chunk=sdf', 'RE Engine: the shaders are SDF definitions inside the KPKA PAKs (kpka.py), as in Monster Hunter Rise\'s and PRAGMATA\'s profiles')
    # Unreal takes the layout above with no rule of its own: the rewriter cuts FMallocBinned3 in any Unreal 4 / 5 main (dm/tools/ue_malloc.py) and gives the 62 GB engine region what the
    # alias region has room for (dm/tools/ue_region.py), 4.06 GB in the 5 GB block. A 64 GB alias region here gained the Mac nothing (it reserves the Switch's 64 GB anyway) and an iPhone
    # refused it at launch (Dispatch, GitHub issue #2278: docs/reference/memory.md, Provisional Unreal profiles asked an iPhone for 64 GB)
    G.update(preset)
    return G


HEAP_API = '_ZN2nn2os17SetMemoryHeapSizeEm'
GPU_DRIVERS = {'NintendoSDK_OpenGL', 'NintendoSDK_Vulkan'}


def load_order(m):   # the modules' load order on Horizon: main, the subsdks by number, sdk
    return (m != 'main', m == 'sdk', int(m[6:]) if m.startswith('subsdk') and m[6:].isdigit() else 0)


def nro_modules(exefs, nros, modules, hooks=None):
    """The subsdks a provisional profile leaves out (main takes nothing from them) that the NROs the game loads at run time import from, {module: kind}: guess() sees only main's
    imports, and the NROs are in the RomFS, which the survey does not extract. Portal (Source engine, 28 NROs) plays its movies in video_nx.nro through NintendoSDK_movie (subsdk2)
    and initializes GLSLC (subsdk0) from materialsystem.nro and video_nx.nro; left out, movie::Extractor's constructor was a stub and the first movie crashed.
    A symbol a loaded module or another NRO defines, or the host supplies, needs nothing; NVIDIA's GPU drivers stay out as in guess()"""
    want, have = set(), set()
    for p in nros.values():
        for s, defined, bind in nso_syms.dynsyms(Path(p).read_bytes()):
            if not defined: want.add(s)
            elif bind in (1, 2): have.add(s)
    return modules_supplying(exefs, want - have, modules, hooks)


def main_modules(exefs, modules, hooks=None):
    """The subsdks a hand-written list leaves out that main imports from, {module: kind}: a module's slot is not fixed across a game's versions. Absolum's movie module is subsdk2 in 1.1.2, where
    subsdk0 is NVIDIA's Vulkan driver, and subsdk0 in 1.2.1: a profile derived from 1.1.2's list left it out, and movie::Extractor's constructor was a stub (issue #1211). Reads nothing with no other module there"""
    exefs = Path(exefs)
    if not nso_files(exefs, skip=modules): return {}
    want = {s for s, defined, _ in nso_syms.dynsyms(nso(exefs / 'main')[0]) if not defined}
    return modules_supplying(exefs, want, modules, hooks)


def nso_files(exefs, skip=()):   # the code modules in a folder, in name order
    out = []
    for p in sorted(Path(exefs).iterdir()):
        if p.name in skip or p.name == 'rtld' or not p.is_file(): continue
        with open(p, 'rb') as f:
            if f.read(4) == b'NSO0': out.append(p)
    return out


def modules_supplying(exefs, want, modules, hooks=None):   # the modules left out of the list that export a symbol of want which no listed module and no host hook supplies, {module: kind}, in load order; never a GPU driver
    hooks = host_hooks() if hooks is None else hooks
    exp = {}
    for p in nso_files(exefs):
        img = nso(p)[0]
        exp[p.name] = {'exports': {s for s, defined, bind in nso_syms.dynsyms(img) if defined and bind in (1, 2)},
                       'comps': {c.decode().rsplit('-', 1)[0] for c in re.findall(rb'NintendoSDK_(?!nnSdk)\w+-[0-9_]+', img)}}
    have = set(hooks)
    for m in modules: have |= exp.get(m, {}).get('exports', set())
    want = want - have
    return {m: kind(e) for m, e in sorted(exp.items(), key=lambda x: load_order(x[0]))
            if m not in modules and want & e['exports'] and kind(e) not in GPU_DRIVERS}


# ---- Shader sources: decided at each build from the game files and any recorded runtime capture ----
def shader_sources(imports, glsl_src, glslc_mods, spirv, unreal_paks, trinity_packs=0, legacy_paks=0, gl_names=0, gl_src=0, gl_files=0, oodle_pkz=0, nro_imports=frozenset(), oodle_gfpak=0, oodle_ue3=0, frostbite=False, romfs_glsl=0, oodle_ttdat=0, gl_fixed_calls=False, vk_named=False, anvil_forges=0, visual_concepts=False, packaged_glslc=False, oodle_idcl=0, oodle_dcx=0, oodle_drp=0, oodle_sdf=0, oodle_zip=0, *, captured_gl=False, vk_gro_cache=False, embedded_nvn=False, graphics=''):
    """{name: (value, reason)}: graphics (vulkan when main names Vulkan through nn::ro or vkGetInstanceProcAddr with render commands, or imports Vulkan without nvnBootstrapLoader, including loader-only games with SPIR-V and no EGL or NVN NROs;
    gl when main imports eglCreateWindowSurface and has GLSL or fixed-function evidence; else nvn), vk_capture (collects shaders from games with no packaged SPIR-V or with a Serious Engine cache), gl_capture (an OpenGL game with no
    GLSL source where gl_shaders.py looks, gl_src strings in main and gl_files files in the RomFS: it puts its shaders together at run time, LÖVE from its Lua), glslc_capture (main holds GLSL sources and calls glslcCompile in a module the game loads: it compiles some shaders at run time), ue_decode (prepare shared Unreal shader code
    archives for the split), oodle_packs (Trinity packs, oodle_pkz PlatinumGames PKZ archives, oodle_gfpak Game Freak GFPAK archives with Oodle Kraken entries, oodle_ue3 Unreal Engine 3 packages with Oodle chunks
    or frostbite Frostbite superbundles, whose cas files are Oodle Leviathan, or oodle_ttdat TT Games CC4 DAT archives, or anvil_forges Anvil forges:
    Oodle-compressed file by file, which the shader split decodes with the game's own decoder in the Mac host's tool mode), ue_legacy (Unreal paks whose shaders are inline in the cooked packages:
    legacy paks, version 4, which the shader split reads through the game's own decoder the same way, and version 11 paks without shader code archives, Zlib, read by uepak.py itself).
    unreal_paks counts the shared shader archive sources selected for preparation, legacy_paks the paks with inline shaders (uepak.inline_shaders). Checked against every profile: Hades and Super Mario Galaxy Vulkan, Galaxy alone with no SPIR-V file, Three Houses alone compiling
    shaders (13 Sentinels holds 106 GLSL sources but does not import glslcCompile; Captain Toad: Treasure Tracker imports it with agl's GLSL sources, but no module defines it), Octopath Traveler 0
    alone with version 11 Unreal paks, DRAGON QUEST XI S alone with legacy ones (OCTOPATH TRAVELER II's version 11 pak has inline shaders too), Pokémon Legends: Z-A alone with Trinity packs, Digimon Story Cyber Sleuth and Balatro alone with OpenGL (of the 23 games
    extracted; Hades and both Galaxies import 99 or 100 Vulkan functions, Balatro only vkGetInstanceProcAddr), Balatro alone composing its GLSL.
    nro_imports: what the NROs the game loads at run time import. Portal's main is SDL with its EGL backend (it names glShaderSource for SDL's GL renderer) and renders nothing: its Source engine
    NROs draw with NVN (materialsystem.nro and video_nx.nro import nvnBootstrapLoader) and call glslcCompile; the GLSLC outputs it ships (nxcontent/nvsb in game.zip) are read by the split"""
    if graphics not in ('', 'vulkan', 'nvn', 'gl'):
        raise ValueError(f'graphics must be vulkan, nvn or gl: {graphics}')
    nro_nvn = 'nvnBootstrapLoader' in nro_imports
    vk = len(_vk_imports(imports) - {'vkGetInstanceProcAddr'})
    # Re:ZERO loads Vulkan through this function and ships SPIR-V. Balatro imports the same loader through SDL and draws through EGL.
    has_egl = 'eglCreateWindowSurface' in imports
    vk_loader = 'vkGetInstanceProcAddr' in imports and bool(spirv) and not has_egl and not nro_nvn
    # A build can link both renderer loaders (Unrailed!). Captured GLSL resolves a name-only Vulkan match when there is no SPIR-V evidence.
    gl_observed = vk_named and captured_gl and has_egl and not (vk or spirv or nro_nvn or 'nvnBootstrapLoader' in imports)
    vulkan = bool(vk or vk_loader or (vk_named and not nro_nvn and not gl_observed)) and 'nvnBootstrapLoader' not in imports
    # A main that imports nvnBootstrapLoader and compiles its own GLSL with GLSLC draws with NVN even when it also imports EGL and names glShaderSource: Rayman 30th Anniversary
    # Edition (Digital Eclipse, SDK 20) links both paths, never calls EGL on the Mac, and compiles the GLSL in its .shader files with subsdk2's glslcCompile; taken for OpenGL, it
    # got no GLSLC capture and drew nothing (black screen, sound and input working)
    own_glslc = 'nvnBootstrapLoader' in imports and 'glslcCompile' in imports and bool(glsl_src) and bool(glslc_mods)
    egl = not vulkan and not nro_nvn and has_egl
    legacy_gl = egl and gl_fixed_calls and 'nvnBootstrapLoader' not in imports
    shader_gl = bool(gl_names or gl_observed or (legacy_gl and (gl_src or gl_files or 'glShaderSource' in nro_imports)))
    # DOOM + DOOM II links EGL, Vulkan and NVN. It draws with NVN and loads GLSLC binaries from its Switch archive.
    packaged_nvn = egl and 'nvnBootstrapLoader' in imports and packaged_glslc and not (gl_src or gl_files)
    # A captured EGL launcher can hand off to NVN in the same executable (The Journey Down).
    # The packer builds the recorded GL capture alongside the NVN split.
    mixed = egl and captured_gl and 'nvnBootstrapLoader' in imports and embedded_nvn
    gl_fixed = legacy_gl and not shader_gl
    gl = gl_fixed or (egl and shader_gl and not (own_glslc or packaged_nvn or mixed))
    if graphics:   # explicit profile selection for binaries that link multiple complete graphics backends and ship multiple shader sets (Mewgenics: SDL_GPU NVN2 + Vulkan)
        vulkan = graphics == 'vulkan'
        gl = graphics == 'gl'
        gl_fixed = gl and gl_fixed_calls and not (gl_names or gl_src or gl_files or 'glShaderSource' in nro_imports)
    nro_glslc = not vulkan and not gl and 'glslcCompile' in nro_imports and bool(glslc_mods)
    vk_reason = (f'main imports {vk} Vulkan functions' if vk else
                 'main imports vkGetInstanceProcAddr and names Vulkan render commands' if vk_named and 'vkGetInstanceProcAddr' in imports else
                 'main looks up Vulkan through nn::ro::LookupSymbol' if vk_named else
                 f'main imports only vkGetInstanceProcAddr, no EGL or NVN loader, and the RomFS holds {spirv} SPIR-V files')
    gfx_val = ((graphics, f'profile selects {graphics} (multiple graphics backends linked)') if graphics else
               ('vulkan', vk_reason + ": the host's Vulkan layer (dm/gfx/vk/hle_vk.m)") if vulkan else
               ('gl', 'the profile records GLSL captured at run time through EGL') if gl_observed else
               ('gl', 'main imports EGL and names OpenGL fixed-function calls, with no GLSL found') if gl_fixed else
               ('gl', 'EGL and GLSL evidence select the host\'s OpenGL shader path (dm/gfx/gl/hle_gl.m)') if gl else
               ('nvn', 'the NROs the game loads import nvnBootstrapLoader' if nro_nvn and 'nvnBootstrapLoader' not in imports else
                       'main names NVN presentation and embeds GLSLC outputs alongside captured GL shaders' if mixed else
                       'main imports nvnBootstrapLoader and the RomFS ships compiled GLSLC shaders' if packaged_nvn else
                       'main imports nvnBootstrapLoader and compiles its GLSL with GLSLC; its EGL and glShaderSource are left unused (Rayman 30th Anniversary Edition)' if own_glslc and 'eglCreateWindowSurface' in imports and gl_names else
                       'main imports nvnBootstrapLoader'))
    return {'graphics': gfx_val,
            'vk_capture': (vulkan and (not spirv or vk_gro_cache),
                           'the Serious Engine cache is supplemented by SPIR-V captured at boot' if vk_gro_cache else
                           'no SPIR-V file in the RomFS: the game generates its shaders at run time (Super Mario Galaxy), captured by booting it on the Mac'),
            'gl_fixed': (gl_fixed, 'the host provides the fixed pipeline and the GL shader table is empty'),
            'gl_capture': (gl and not gl_fixed and not gl_files, 'no standalone GLSL shader files in the RomFS: the game may assemble its shaders at run time (LÖVE: Balatro), captured by booting it on the Mac'),
            'glslc_capture': (not vulkan and not gl and bool(glsl_src or romfs_glsl) and 'glslcCompile' in imports and bool(glslc_mods) or nro_glslc,
                              f'the NROs the game loads call glslcCompile in {", ".join(glslc_mods)}: shaders compiled at run time (Portal), captured by booting it on the Mac' if nro_glslc and not ((glsl_src or romfs_glsl) and 'glslcCompile' in imports) else
                              f'found GLSL in {romfs_glsl} RomFS file{"s" if romfs_glsl != 1 else ""} and a glslcCompile import from {", ".join(glslc_mods) or "no loaded module"}. Capturing shaders at boot on the Mac' if romfs_glsl and not glsl_src else
                              f'main holds {glsl_src} GLSL sources and calls glslcCompile in {", ".join(glslc_mods) or "no module it loads"}: shaders compiled at run time (Fire Emblem: Three Houses), captured by booting it on the Mac'),
            'ue_decode': (not vulkan and not gl and bool(unreal_paks), f'{unreal_paks} Unreal source(s) selected for shared shader archive preparation'),
            'oodle_packs': (not vulkan and not gl and bool(trinity_packs or oodle_pkz or oodle_gfpak or oodle_ue3 or frostbite or oodle_ttdat or anvil_forges or visual_concepts or oodle_idcl or oodle_dcx or oodle_drp or oodle_sdf or oodle_zip), (f'{trinity_packs} Trinity pack file(s) (ONEPACK, arc/data.trpfs: Pokémon Legends: Z-A)' if trinity_packs else
                            'Frostbite superbundles (Data/layout.toc, cas files: EA SPORTS FC 27), the shaders in their CompiledBytecode resources' if frostbite else
                            f'{oodle_pkz} PlatinumGames PKZ archive(s) with Oodle Kraken entries (Bayonetta 3)' if oodle_pkz else
                            f'{oodle_gfpak} Game Freak GFPAK archive(s) with Oodle Kraken entries (Pokémon Legends: Arceus)' if oodle_gfpak else
                            f'{oodle_ttdat} TT Games CC4 DAT archive(s) with .nnx_shaders members (Skywalker Saga)' if oodle_ttdat else
                            f'{anvil_forges} Anvil forge(s) (scimitar: Immortals Fenyx Rising, Assassin\'s Creed: The Ezio Collection), the shaders in their resources' if anvil_forges else
                            'Visual Concepts numbered stores (NBA 2K26), with shader entries in local ZIP records' if visual_concepts else
                            f'{oodle_idcl} id Tech .resources archive(s) with compressed render programs' if oodle_idcl else
                            f'{oodle_drp} Bandai Namco DRP archives (New Pokémon Snap)' if oodle_drp else
                            f'{oodle_dcx} FromSoftware DCX shader bundle(s) with Oodle Kraken (KRAK)' if oodle_dcx else
                            f'{oodle_sdf} Snowdrop WEST v43+ SDF archive(s) (Star Wars Outlaws)' if oodle_sdf else
                            f'{oodle_zip} Oodle-compressed ZIP archive(s) (method 15)' if oodle_zip else
                            f'{oodle_ue3} Unreal Engine 3 package(s) with Oodle-compressed chunks (Batman: Arkham Knight, its combined shader cache among them)') + ', Oodle-compressed: the shader split decodes them with the game\'s own decoder in the Mac host (dm/host/hle_oodle.c DM_OODLE_SERVE)'),
            'ue_legacy': (not vulkan and not gl and bool(legacy_paks), f'{legacy_paks} Unreal pak(s) with the shaders inline in the cooked packages (legacy, version 4, UE 4.18: DRAGON QUEST XI S, LZ5, decoded by the game\'s own decoder in the Mac host, dm/host/hle_oodle.c DM_OODLE_SERVE; '
                          'version 11 without shader code archives, UE 4.27: OCTOPATH TRAVELER II, Zlib, or with the cooked packages in an IoStore container beside it: Mario & Luigi: Brothership, Oodle): the shader split reads them file by file')}


def romfs_nro_imports(romfs):   # the names the loose NROs in a RomFS import (the modules a game loads at run time with nn::ro: Portal's 28 Source engine modules in nro/)
    out = set()
    for d, _, names in os.walk(romfs):
        for n in names:
            if n.endswith('.nro'):
                b = Path(d, n).read_bytes()
                if b[0x10:0x14] == b'NRO0': out |= {s for s, defined, _ in nso_syms.dynsyms(b) if not defined}
    return out


def ue3_oodle_package(h, ext=''):
    """True when the prefix of a UE3 package (shader_split.py ue3_package) starts its first compressed chunk with an Oodle block (0x8c), for 32-bit or 64-bit chunk headers"""
    if not ue3_package(h, ext): return False
    i = ue3_chunk_start(h)
    if i < 0 or i + 16 > len(h): return False
    word, fmt = (8, '<QQQ') if h[i:i + 8] == UE3_TAG + bytes(4) else (4, '<III')
    if i + 4 * word > len(h): return False
    bs, _, us = struct.unpack_from(fmt, h, i + word)
    if not bs or not us: return False
    nb = (us + bs - 1) // bs
    off = i + 4 * word + 2 * word * nb
    if off >= len(h): return False
    c0, u0 = struct.unpack_from('<QQ' if word == 8 else '<II', h, i + 4 * word)
    return c0 != u0 and h[off:off + 1] == b'\x8c'


def romfs_glsl_files(romfs):
    """Count text .vert / .frag / .vs / .fs files and Lua scripts containing GLSL for run-time compilation."""
    n = 0
    for d, _, names in os.walk(romfs):
        for name in names:
            low = name.lower()
            if low.endswith(('.vert', '.frag')):
                with open(Path(d) / name, 'rb') as f: n += glsl_text(f.read(4096))
            elif low.endswith(('.vs', '.fs')):
                # Plain text .vs / .fs files with GLSL (#version or void main(); The Binding of Isaac: Afterbirth+'s resources/shaders/*.vs, *.fs).
                with open(Path(d) / name, 'rb') as f: head = f.read(4096)
                if glsl_text(head) and (b'#version' in head or re.search(GL_ENTRY, head)): n += 1
            elif low.endswith('.lua'):
                # Visionaire supplies #version separately. Look for a shader entry point and an output in the script.
                with open(Path(d) / name, 'rb') as f: script = f.read(1 << 20)
                if (b'gl_Position' in script or b'gl_FragColor' in script) and glsl_text(script) and re.search(GL_ENTRY, script): n += 1
    return n


def has_packaged_glslc(romfs):
    """Recognize compiled NVN shaders among loose files and ordinary ZIP members."""
    with reuse_descriptors([str(romfs)]):
        for directory, _, names in os.walk(romfs):
            for name in names:
                with open(Path(directory) / name, 'rb') as source:
                    magic = source.read(4)
                    if magic == GLSLC_MAGIC: return True
                    if magic != b'PK\x03\x04': continue
                    try:
                        with zipfile.ZipFile(source) as archive:
                            for member in archive.infolist():
                                if not member.filename.lower().endswith('.glslc'): continue
                                with archive.open(member) as shader:
                                    if shader.read(4) == GLSLC_MAGIC: return True
                    except (zipfile.BadZipFile, RuntimeError, zlib.error, NotImplementedError):
                        continue   # the shader split reports unreadable archives if selected
    return False


class DecoderArchives(TypedDict):
    trinity_packs: int
    legacy_paks: int
    oodle_pkz: int
    oodle_gfpak: int
    oodle_ue3: int
    frostbite: bool
    oodle_ttdat: int
    anvil_forges: int
    visual_concepts: bool
    oodle_idcl: int
    oodle_dcx: int
    oodle_drp: int
    oodle_sdf: int
    oodle_zip: int


def _zip_has_oodle(f, head):
    """True when a ZIP archive begins with Oodle-compressed members (method 15, stepping past any empty directory entries)."""
    if len(head) < 30 or head[:4] != b'PK\x03\x04': return False
    h = head
    pos = 0
    for _ in range(16):
        method = struct.unpack_from('<H', h, 8)[0]
        if method == 15: return True
        csz, usz, nlen, xlen = struct.unpack_from('<IIHH', h, 18)
        if method != 0 or csz != 0 or usz != 0: return False
        pos += 30 + nlen + xlen
        f.seek(pos); h = _read_exact(f, 30)
        if len(h) < 30 or h[:4] != b'PK\x03\x04': return False
    return False


def decoder_archives(roots, mains=()) -> DecoderArchives:
    """Count decoder-backed NVN archives across one or more RomFS roots (directories or .img images), in one walk per root."""
    gfx_tools = str(HERE.parent / 'gfx/tools')
    if gfx_tools not in sys.path: sys.path.insert(0, gfx_tools)
    import drp, forge, frostbite, idcl, ttdat, uepak, visual_concepts
    trinity = oodle_pkz = oodle_gfpak = oodle_ue3 = oodle_ttdat = anvil_forges = legacy_paks = oodle_idcl = oodle_dcx = oodle_drp = oodle_sdf = oodle_zip = 0
    is_frostbite = vc_stores = False
    for root in roots:
        has_pak = False
        with reuse_descriptors([str(root)]):
            for d, _, names in os.walk(root):
                for n in names:
                    path = os.path.join(d, n)
                    with open(path, 'rb', buffering=0) as f:
                        head = _read_exact(f, 0x20)
                        if d == str(root) and n == '0A' and head.startswith(visual_concepts.INDEX): vc_stores = True
                        if n.endswith('.trpfs'):
                            trinity += head[:8] == b'ONEPACK\0'
                        elif n.endswith('.pkz') and head[:4] == b'pkzl' and len(head) >= 0x1c:
                            cnt, eo, nl = struct.unpack_from('<III', head, 0x10)
                            f.seek(eo + 0x20 * cnt)
                            oodle_pkz += b'OodleKraken\0' in _read_exact(f, nl)
                        elif n.lower().endswith('.drp') and head.startswith(drp.PACK_MAGIC):
                            oodle_drp += 1
                        elif n.endswith('.gfpak') and head[:8] == b'GFLXPACK' and len(head) >= 0x20:
                            cnt, _, tab = struct.unpack_from('<IIQ', head, 0x10)
                            f.seek(tab)
                            t = _read_exact(f, 0x18 * cnt)   # the file table: 0x18 bytes per file, u16 compression at +2 (shader_split.py gfpak_members)
                            oodle_gfpak += any(struct.unpack_from('<H', t, 0x18 * i + 2)[0] == 3 for i in range(len(t) // 0x18))
                        elif n.endswith('.forge') and len(head) >= 13 and forge.is_forge(head):
                            version = forge.version(head)
                            anvil_forges += version in forge.KNOWN_VERSIONS and version != forge.SCIMITAR_LZO_VERSION   # v27 decodes LZO1X directly
                        elif n.endswith('.pak'):
                            has_pak = True
                        elif n.lower().endswith(('.shaderbnd.dcx', '.shaderbdlebnd.dcx')) and len(head) == 0x20 and head[:4] == b'DCX\0':
                            oodle_dcx += _read_exact(f, 0x0c)[0x08:0x0c] == b'KRAK'
                        elif n.endswith('.sdftoc') and len(head) >= 8 and head[:4] == b'WEST' and struct.unpack_from('<I', head, 4)[0] >= 0x2b:
                            oodle_sdf += 1
                        if head[:4] == b'PK\x03\x04' and _zip_has_oodle(f, head):
                            oodle_zip += 1
                        if head[:4] == UE3_TAG:
                            if len(head) == 0x20: head += _read_exact(f, 0x1000 - len(head))
                            oodle_ue3 += ue3_oodle_package(head, os.path.splitext(n)[1])
                    if head.startswith(idcl.MAGIC):
                        oodle_idcl += idcl.needs_oodle(path)
                    if n.lower().endswith('.dat'):
                        oodle_ttdat += ttdat.needs_oodle(path)
            if has_pak:
                legacy_paks += len(uepak.unreal_paks(str(root), inline=True, mains=mains))
            if not is_frostbite and frostbite.is_frostbite(str(root)):
                is_frostbite = True
    return {'trinity_packs': trinity, 'legacy_paks': legacy_paks, 'oodle_pkz': oodle_pkz, 'oodle_gfpak': oodle_gfpak,
            'oodle_ue3': oodle_ue3, 'frostbite': is_frostbite, 'oodle_ttdat': oodle_ttdat, 'anvil_forges': anvil_forges, 'visual_concepts': vc_stores,
            'oodle_idcl': oodle_idcl, 'oodle_dcx': oodle_dcx, 'oodle_drp': oodle_drp, 'oodle_sdf': oodle_sdf, 'oodle_zip': oodle_zip}


def decoder_sources(roots, mains=()):
    """Decoder-backed NVN archive sources across one or more RomFS roots (directories or .img images): {'oodle_packs': (bool, reason), 'ue_legacy': (bool, reason)}."""
    sources = shader_sources((), 0, (), 0, 0, **decoder_archives(roots, mains=mains))
    return {'oodle_packs': sources['oodle_packs'], 'ue_legacy': sources['ue_legacy']}


def embedded_glslc(main):
    """An NVN compiler output in main must contain a control section within its declared size."""
    for match in re.finditer(re.escape(GLSLC_MAGIC), main):
        h = match.start()
        if h + 0x48 > len(main): break
        size = struct.unpack_from('<I', main, h + 0x44)[0]
        if 0x760 < size <= len(main) - h and main.find(CTL_MAGIC, h + 0x48, h + size) >= 0: return True
    return False


def build_sources(exefs, romfs, modules, *, captured_gl=False, graphics=''):
    """shader_sources from an extraction (its ExeFS and RomFS folders) and the modules the profile loads"""
    if graphics not in ('', 'vulkan', 'nvn', 'gl'):
        raise ValueError(f'graphics must be vulkan, nvn or gl: {graphics}')
    exefs = Path(exefs); main = nso(exefs / 'main')[0]
    imports = {s for s, defined, _ in nso_syms.dynsyms(main) if not defined}; glsl_src = glsl_sources(main); gl_names = gl_name_count(main, imports); gl_src = gl_sources(main)
    fixed_calls = gl_fixed_calls(main, imports)
    nro_imp = romfs_nro_imports(romfs)
    defines = lambda m: (exefs / m).exists() and any(s == 'glslcCompile' and defined for s, defined, _ in nso_syms.dynsyms(nso(exefs / m)[0]))
    # GLSL source files in the RomFS that the game compiles itself with GLSLC (Turrican Anthology Vol. I: shaders/*.vert / *.frag, no GLSL string in main)
    romfs_glsl = romfs_glsl_files(romfs) if 'glslcCompile' in imports and not glsl_src else 0
    glslc_mods = [m for m in modules if m != 'main' and (glsl_src or romfs_glsl) and 'glslcCompile' in imports and defines(m)]
    if 'glslcCompile' in nro_imp:   # an NRO compiles (Portal's materialsystem.nro): the GLSLC module is one nro_modules adds to a provisional profile, so any of the ExeFS's counts
        glslc_mods = sorted({*glslc_mods, *(p.name for p in exefs.iterdir() if p.name.startswith('subsdk') and defines(p.name))}, key=load_order)
    spirv, vk_gro_cache, vk_named = 0, False, named_vulkan(main, imports)
    vk_imports = _vk_imports(imports)
    gfx_tools = str(HERE.parent / 'gfx/tools')
    if gfx_tools not in sys.path: sys.path.insert(0, gfx_tools)
    import uepak
    if graphics == 'vulkan' or ('nvnBootstrapLoader' not in imports and (vk_named or vk_imports)):
        import vk_shaders
        kinds = collections.Counter(kind for _, kind in vk_shaders.spirv_inputs(str(romfs)))
        spirv = sum(kinds.values())
        vk_gro_cache = bool(kinds['gro'])
        if not spirv and (vk_named or vk_imports - {'vkGetInstanceProcAddr'}):
            spirv = int(next(vk_shaders.bgfx_modules(main), None) is not None)
    gl_files = 0
    if gl_names or fixed_calls:
        from gl_shaders import crab_sources, is_standalone_glsl, paired_sources, text_of
        for d, _, names in os.walk(romfs):
            for n in names:
                low = n.lower()
                if low.endswith(('.mvgl', '.vert', '.frag')): gl_files += 1
                elif low.endswith('.glsl'):
                    with open(os.path.join(d, n), 'rb') as f: gl_files += is_standalone_glsl(text_of(f.read()))
                elif low.endswith('.bar'):
                    gl_files += int(next(crab_sources(os.path.join(d, n)), None) is not None)
            gl_files += len(paired_sources(d, names))
    dec = decoder_archives([romfs], mains=[exefs / 'main'])
    shared = len(uepak.unreal_paks(str(romfs), inline=False, mains=[exefs / 'main'])) + len(uepak.io_shader_tocs(str(romfs)))
    ambiguous_gl = gl_names and not (gl_src or gl_files) and 'nvnBootstrapLoader' in imports and 'nvnBootstrapLoader' not in nro_imp
    return shader_sources(imports, glsl_src, glslc_mods, spirv, shared,
                          gl_names=gl_names, gl_src=gl_src, gl_files=gl_files, nro_imports=nro_imp,
                          romfs_glsl=romfs_glsl, gl_fixed_calls=fixed_calls, vk_named=vk_named,
                          packaged_glslc=bool(ambiguous_gl and has_packaged_glslc(romfs)), captured_gl=captured_gl,
                          embedded_nvn=captured_gl and b'\0nvnQueuePresentTexture\0' in main and embedded_glslc(main),
                          vk_gro_cache=vk_gro_cache, graphics=graphics, **dec)


def va_heap(sysres, imports):   # virtual address memory (an NPDM system resource) and a heap: the alias / heap split is a starting point the heap check corrects (Wonder, Tears of the Kingdom; Engage's pool is its own measurement)
    return bool(sysres) and HEAP_API in imports


def heap_check_needed(exefs):   # va_heap from an extraction's ExeFS (the NSP script may reuse a provisional profile without surveying again)
    img = nso(Path(exefs) / 'main')[0]
    return va_heap(npdm(Path(exefs) / 'main.npdm')[0], {s for s, defined, _ in nso_syms.dynsyms(img) if not defined})


def has_va(exefs):   # virtual address memory (an NPDM system resource): the game takes its memory as address regions of the alias region, which the region check measures
    return bool(npdm(Path(exefs) / 'main.npdm')[0])


def demangle(name):   # a nested Itanium name's parts (_ZN2nn3mem17StandardAllocator10InitializeEPvmb → nn::mem::StandardAllocator::Initialize); others as they are
    m = re.match(r'_ZN(.*?)E', name)
    if not m: return name
    parts, t = [], m.group(1)
    while (d := re.match(r'(\d+)', t)):
        n = int(d.group(1)); parts.append(t[d.end():d.end() + n]); t = t[d.end() + n:]
    return '::'.join(parts) or name


def region_rows(table, sdk_syms=None):
    """The rows of the host's address region table (DM_REGIONS, hle_svc.c "Address regions"), each with the SDK API its request came through (api: sdk_syms, the sdk's
    nso_syms.defined; None when unknown)"""
    rows = []
    for l in table.splitlines():
        c = l.split('\t')
        if l.startswith('#') or len(c) != 7: continue
        rows.append(dict(off=int(c[0], 0), size=int(c[1], 0), who=c[2], mapped=int(c[3], 0), end=None if c[5] == '-' else int(c[5], 0), via=int(c[6], 0)))
    for r in rows:
        r['api'] = next((demangle(name) for name, (a, n) in (sdk_syms or {}).items() if r['via'] and a <= r['via'] < a + max(n, 4)), None)
    return rows


def stdalloc_room(rows, r, alias):
    """For a StandardAllocator region r past the alias region: (later, need). later = the size of the regions made after it that fit the alias region by themselves; need = the
    stdalloc_cap that leaves them room and the same 256 MB the host's own cap leaves for regions the check does not see (made later in play), in the host's 32 MB steps, or None when
    that is not even what r mapped in the run"""
    later = sum(x['size'] for x in rows if x['off'] > r['off'] and x['size'] <= alias - NODE_AREA)
    room = (alias - r['off'] - later - STDALLOC_LATER) & ~0x1ffffff
    return later, room if room > max(r['mapped'], 0x2000000) else None


def stdalloc_cap_needed(rows, alias):   # the stdalloc_cap the regions need (the smallest when several StandardAllocator regions need one), or None when the host's own cap does
    need = [stdalloc_room(rows, r, alias) for r in rows if r['api'] and 'StandardAllocator' in r['api'] and r['off'] + r['size'] > alias]
    caps = [n for later, n in need if later > STDALLOC_LATER and n]
    return min(caps) if caps else None


def table_alias(table):   # the alias region the run had, from the first line of its table (hle_svc.c "# alias region <size>; ..."); 0 when it does not say
    m = re.match(r'# alias region (0x[0-9a-fA-F]+);', table)
    return int(m.group(1), 16) if m else 0


def unreal_region_sites(fixups):
    """The return addresses of the Unreal engine region requests the rewrite gated, from main.fixups.tsv (# UE_REGION_RET <hex>, written by patch_nso.py from ue_region.find),
    named as the host's region table formats them (main+0x14394 for Minecraft Dungeons II)"""
    return {f'main+{int(m.group(1), 16):#x}' for m in re.finditer(r'^# UE_REGION_RET\s+(0x[0-9a-fA-F]+)\b', fixups, re.M)}


def region_verdict(table, alias, sdk_syms=None, secs=15, cap=0, mac_only=False, stopped=None, host_sized=()):
    """([(red, text)], mac_verdict) from the host's address region table (DM_REGIONS, hle_svc.c "Address regions") of a run with a Switch-sized alias region, against the profile's alias
    region (the layout an iPhone runs): where the regions reach, and for each of 256 MB or more where the request returns to in the game (the first return address outside the
    sdk: the function that asked, or its caller when it tail-called the SDK API), through which SDK API (sdk_syms: the sdk's nso_syms.defined) and how much of it the game used.
    The run covers the game's first secs seconds in nnMain: what it takes later in play is not in the table, so a reach within the alias region is a lower bound. Where a region stands depends on who lays it out, not on where it is used (Pokémon Legends: Z-A's StandardAllocator puts its 3.15 GB
    startup block at the top of its region). One the SDK's StandardAllocator lays out the host makes fit at run time (hle_svc.c "StandardAllocator's address space": what the alias
    region has room for, less 256 MB for the regions made after it); when those need more, the profile key stdalloc_cap (cap: the profile's, 0 when it sets none) sets the size,
    which this computes from them (stdalloc_room; Absolum: its .NET garbage collector's region). One the game's own allocator takes with nn::os::AllocateAddressRegion works
    smaller only if that allocator places nothing by fixed offsets (memory.md, A 62 GB page allocator behind nu::VirtualAllocHook). host_sized: the return addresses of the
    requests the rewriter gates so the host sizes them as StandardAllocator's (Unreal's engine region, dm/tools/ue_region.py, read from main.fixups.tsv by unreal_region_sites); those fit
    as long as the alias region has room for them, the regions made after them need no more than the 256 MB the host leaves, and what the run opened of them fits the size the host gives.
    mac_only (a build that makes no iPhone app): when the regions pass the iPhone layout, judge them directly against the alias region the Mac run actually had (table_alias:
    64 GB for Switch 1, 128 GB for Switch 2; Minecraft Dungeons: 37 GB through nn::os::AllocateAddressRegion, GitHub issue #2860). A boot that stopped early or never reached
    nnMain (stopped: reason string) stays red with that reason, because a refused request leaves no row in the table; a reach past the run's alias region or a table that does
    not name its size stays red too. mac_verdict is True whenever the verdict depended on mac_only (so an iPhone build must check again); a clean check that fits the iPhone
    layout too returns mac_verdict=False so its stamp answers for both"""
    rows = region_rows(table, sdk_syms)
    if not rows: return [], False
    gb = lambda n: f'{n / 2**30:.2f} GB'
    out, red, own = [], [], []
    std_capped = ue_capped = False
    for r in sorted((r for r in rows if r['size'] >= 0x10000000), key=lambda r: r['off']):
        api = r['api']
        use = 'not used yet' if r['end'] is None else f'opened up to +{gb(r["end"])}'
        line = f'{gb(r["size"])} at alias +{gb(r["off"])}' + (f' through {api}' if api else '') + f', returning to {r["who"]}: {gb(r["mapped"])} mapped, {use}'
        if r['off'] + r['size'] <= alias: out.append((False, line)); continue
        if r['who'] in host_sized:
            ue_capped = True
            # Unreal's engine region: the host gives it what the alias region has room for at run time (hle_svc.c "Unreal's engine region"); no profile key sets that size
            later = sum(x['size'] for x in rows if x['off'] > r['off'] and x['size'] <= alias - NODE_AREA)
            room = (alias - r['off'] - STDALLOC_LATER) & ~0x1ffffff if alias > r['off'] + STDALLOC_LATER else 0
            used = max(r['mapped'], r['end'] or 0)
            if not room:
                red.append(f'the {gb(alias)} alias region leaves the region returning to {r["who"]} no room')
                note = "; on the iPhone layout the alias region leaves it no room (Unreal's engine region)"
            else:
                if later > STDALLOC_LATER:
                    red.append(f'the regions made after the one returning to {r["who"]} take {gb(later)}, more than the {gb(STDALLOC_LATER)} the host leaves them')
                if used > room:
                    red.append(f'the run opened {gb(used)} of the region returning to {r["who"]}, more than the {gb(room)} the host gives it on the iPhone layout')
                note = f"; on the iPhone layout the host gives it {gb(room)}, what the alias region has room for (Unreal's engine region)"
            out.append((False, line + note))
        elif api and 'StandardAllocator' in api:
            std_capped = True
            # placed after it, they need room past its end on the iPhone (one too big by itself is reported as such)
            later, need = stdalloc_room(rows, r, alias); note = ''
            if cap and r['off'] + cap + later <= alias: note = f'; the profile\'s stdalloc_cap gives it {gb(cap)}, which leaves the {gb(later)} of regions made after it room'
            elif cap: red.append(f'the profile\'s stdalloc_cap {cap:#x} leaves the {gb(later)} of regions made after the one returning to {r["who"]} too little room' + (f': stdalloc_cap {need:#x} ({gb(need)})' if need else ''))
            elif later <= STDALLOC_LATER: note = f'; on the iPhone layout the host gives it {gb((alias - r["off"] - STDALLOC_LATER) & ~0x1ffffff)}, what the alias region has room for'
            elif need: red.append(f'the regions made after the one returning to {r["who"]} take {gb(later)}, more than the {gb(STDALLOC_LATER)} the host leaves them: stdalloc_cap {need:#x} ({gb(need)})')
            else: red.append(f'the regions made after the one returning to {r["who"]} take {gb(later)}, which leaves it no room')
            out.append((False, line + note))
        else:
            out.append((False, line))
            if r['size'] > alias - NODE_AREA: own.append(r)   # too big by itself; a smaller one placed after a capped StandardAllocator region moves down with it
    red += [f'the request returning to {r["who"]} takes {gb(r["size"])}' + (f' through {r["api"]}' if r['api'] else '') + ': a smaller one works only if its allocator places nothing by fixed offsets' for r in own]
    reach = max(r['off'] + r['size'] for r in rows)
    where = f'in its first {secs} s in nnMain the game\'s regions reach alias +{gb(reach)}'
    if not red and reach > alias and not (std_capped or ue_capped): red.append('no single region is too big, but together they need more room than the alias region has')
    if red and mac_only:
        run_alias = table_alias(table)
        if not run_alias:
            out.append((True, f'{where}, past the profile\'s {gb(alias)} alias region, the iPhone layout (the region table did not name this Mac-only build\'s alias region): ' + '; '.join(red) + ' (docs/reference/memory.md, Virtual address memory and the alias region)'))
        elif reach > run_alias:
            what = f'the game\'s regions reach alias +{gb(reach)}, past this Mac-only build\'s {gb(run_alias)} alias region, and {stopped}' if stopped else f'{where}, past this Mac-only build\'s {gb(run_alias)} alias region'
            out.append((True, f'{what} (docs/reference/memory.md, The Mac\'s alias region is the Switch\'s 64 GB)'))
        elif stopped:
            out.append((True, f'the game\'s regions reach alias +{gb(reach)}, within this Mac-only build\'s {gb(run_alias)} alias region, but {stopped}: a refused request leaves no row in the table (past the profile\'s {gb(alias)} iPhone layout; a build for an iPhone checks again)'))
        else:
            out.append((False, f'{where}, within this Mac-only build\'s {gb(run_alias)} alias region (what it takes later in play is not measured here; past the profile\'s {gb(alias)} iPhone layout; a build for an iPhone checks again)'))
        return out, True
    if red: out.append((True, f'{where}, past the profile\'s {gb(alias)} alias region, the iPhone layout: ' + '; '.join(red) + ' (docs/reference/memory.md, Virtual address memory and the alias region)'))
    elif reach > alias:
        which = ("StandardAllocator regions and Unreal's engine region" if std_capped and ue_capped else
                 "Unreal's engine region" if ue_capped else
                 'StandardAllocator regions')
        out.append((False, f'{where}, past the profile\'s {gb(alias)} alias region only by {which}, which the host makes fit (what it takes later in play is not measured here)'))
    else: out.append((False, f'{where}, within the profile\'s {gb(alias)} alias region (what it takes later in play is not measured here)'))
    return out, False


def region_findings(table, alias, sdk_syms=None, secs=15, cap=0, mac_only=False, stopped=None, host_sized=()):
    return region_verdict(table, alias, sdk_syms, secs, cap, mac_only=mac_only, stopped=stopped, host_sized=host_sized)[0]


STDALLOC_LATER = 0x10000000   # the room the host leaves after a StandardAllocator region (hle_svc.c STDALLOC_LATER)
NODE_AREA = 0x3e00000         # the SDK's node area at the start of the alias region, with the SDK-wide cut (sdk_patches.py)


def engine(F):   # keys that follow from the engine rather than from a general signal
    if 'hagi.config' in F['romfs']['root']:   # NERD's Hagi Wii layer: the pointer is the touch screen in handheld mode (docked it is the Joy-Con gyro, which the host does not have)
        return {'op_mode': ('handheld', 'Hagi (hagi.config): the Wii pointer is the touch screen in handheld mode'), 'pad_layout': ('full', 'Hagi: a 3D game pad (D-pad, right stick)')}
    return {}


# ---- The heap check (scripts/build_ipa_from_nsp.py heap_check): host log lines → profile keys ----
def depth_signal(log, g):
    """{'depth_mode': (value, reason)} when a check boot's host log shows the game setting a depth mode the profile does not say; g is the profile the run used. Only the game's own calls count
    (hle_nvn.c nvnDeviceSetDepthMode, the last one): the [nvn-mtl] lines also report the host's reset to GL at device init. No call means unknown, not GL: the boot may have stopped before the
    game's NVN setup, so the profile stays as it is. Super Mario RPG sets near = 0 within seconds, and its 24 minute prebuild at the default mode gave an archive where 0 of 34 lookups hit"""
    calls = re.findall(r'\[nvn\] depth mode near=(0|-w)(?![\w-])', log)
    if not calls: return {}
    seen = 'zero' if calls[-1] == '0' else 'gl'
    if seen == g.get('depth_mode', 'gl'): return {}
    return {'depth_mode': (seen, f'the game calls nvnDeviceSetDepthMode with near = {"0" if seen == "zero" else "-w"} in the check boot: the pipeline bases made before it runs are made for that mode')}


def heap_signals(log, g):
    """{key: (value, reason)} from a heap-check run's host log (hle_svc.c SetHeapSize); g is the profile the run used"""
    out = {}
    req = [int(x, 16) for x in re.findall(r'SetHeapSize OOM: req (0x[0-9a-f]+)', log)]
    if req:   # the heap region is too small: give it the request (rounded up to 128 MB) and the alias region the rest of the block (Tears of the Kingdom: 0x86000000 → its 0x98000000)
        reserve, stack = int(g.get('mem_reserve'), 0), int(g.get('mem_stack'), 0)
        heap = -(-max(req) // 0x8000000) * 0x8000000
        alias = reserve - 0x10000000 - stack - heap
        if alias >= 0x40000000: out['mem_alias'] = (f'{alias:#x}', f'the game asked for a {max(req) / 2**30:.2f} GB heap: a {heap / 2**30:.3f} GB heap region')
        else:   # not even 1 GB left for the alias region: the block grows around the alias region the profile has (at least 1 GB), which mem_reserve alone leaves as it is, so the heap
            # region gets the whole request. Sized for a 1 GB alias region, the Switch 2 guess of 4.375 GB left Ocarina of Time 0xb8000000 of the 0x18ce00000 it asked for (issue #1361).
            # Past the block an iPhone can reserve there is nothing to gain from a smaller alias region, and the Mac's layout is the same either way: its alias region is the Switch's 64 GB
            keep = max(int(g.get('mem_alias'), 0), 0x40000000)
            out['mem_reserve'] = (f'{0x10000000 + keep + stack + heap:#x}', f'the game asked for a {max(req) / 2**30:.2f} GB heap')
    top = [float(x) for x in re.findall(r'\[mem\] alias region mapped up to \+([0-9.]+) GB', log)]
    alias = int(g.get('mem_alias'), 0) / 2**30
    if (not req and '[mem] heap ' not in log and int(g.get('sys_resource', '0'), 0) and top and max(top) > alias - 0.25
            and int(g.get('app_pool'), 0) > HEAP_CHECK_STDALLOC and not int(g.get('stdalloc_cap', '0'), 0)):
        # no heap, and the alias region nearly full within seconds: nninitStartup handed pool − used to StandardAllocator as one address region and the game reserves regions of its own
        # beside it (Unity 2020 / 2022: Ace Attorney Investigations Collection, Brain Memory Training Academy, Patrick's Parabox, Monster Train 2, AI: THE SOMNIUM FILES - nirvanA Initiative,
        # whose heap check reached +4.26 GB of 4.38 in 5 s with the 3.2 GB pool); Unity 2018.3 maps only in StandardAllocator's region (Raging Loop keeps the hardware pool).
        # What has to shrink is that region, not the pool: the game also reads the pool as the machine's memory (Unity's SystemInfo.systemMemorySize; Pokémon Friends saves its Low
        # graphics at 2048 MB or less and then renders its 3D at 672x378, issue #2830). The host's allocator gate gives the region stdalloc_cap (hle_svc.c "StandardAllocator's address
        # space"), so the pool stays the hardware's and the region about what a 1 GB pool gave it (pool − used), as Sonic Superstars' hand-set 1.5 GB does
        out['stdalloc_cap'] = (f'{HEAP_CHECK_STDALLOC:#x}', f'no heap set and the alias region used up to +{max(top):.2f} GB of {alias:.2f} GB in the heap check: 1 GB of address space for StandardAllocator, '
                               'so its region leaves the game room for its own, while the pool the game reads as its memory stays the hardware\'s')
    return out


HEAP_CHECK_STDALLOC = 0x40000000   # a starting point, not a measured minimum: Advance Wars 1+2: Re-Boot Camp needed a 2 GB pool


# ---- Checking the rules against the hand-made profiles ----
DEFAULTS = {'op_mode': 'console', 'pad_layout': 'simple'}
NO_SIGNAL = {'pad_layout', 'op_mode'}   # no static signal outside the engine presets; the player switches the pad layout in game, DM_OPMODE in env.txt sets the mode


def find_extraction(root, g):   # (ExeFS, RomFS manifest or folder) for a profile: its survey, else a work folder's extraction of the packed version
    for d in sorted(Path(root).iterdir()):
        s = d / f'{g.id}_survey/extract'
        if (s / 'ExeFS').is_dir() and (s / 'romfs_manifest.tsv').exists(): return s / 'ExeFS', s / 'romfs_manifest.tsv'
    for data in (f'{g.id}-work/data', f'{g.id}_build/extract'):   # the by-hand work layout (docs/development.md), then the NSP script's (<NSP folder>/<id>_build/extract/<version>): either holds what --check needs
        for d in sorted(Path(root).iterdir()):
            base = d / data
            for v in [g.get('package', '')] + sorted(x.name for x in base.glob('v*')):
                w = base / v
                if (w / 'ExeFS').is_dir() and source(w).is_dir(): return w / 'ExeFS', source(w)
    return None


def loose_nros(root, g, ex):   # {name: path} of the loose NROs in a profile's RomFS: the extraction's own folder, else an NSP script extraction of the packed version beside its survey
    roms = [Path(ex[1])] if Path(ex[1]).is_dir() else [source(d / f'{g.id}_build/extract' / g.get('package', '')) for d in sorted(Path(root).iterdir())]
    rom = next((r for r in roms if r.is_dir()), None)
    return {p.name: p for p in sorted(rom.rglob('*.nro')) if p.is_file()} if rom else {}


def check(root):
    sys.path.insert(0, str(HERE)); import game
    hooks, bad = host_hooks(), 0
    for g in game.all_games():
        if g.dir.parent != HERE: continue
        ex = find_extraction(root, g)
        if not ex: print(f'{g.id} {g.get("name")}: no extraction under {root}'); continue
        F = facts_of(*ex); G = guess(F, hooks)
        nros = loose_nros(root, g, ex)   # what the NSP script adds once the rewrite stage has collected the NROs (a survey's RomFS manifest has none to read)
        if nros and (add := nro_modules(ex[0], nros, G['modules'][0].split(), hooks)):
            G['modules'] = (' '.join(sorted({*G['modules'][0].split(), *add}, key=load_order)), '')
        diff, unknown, later = [], [], []
        for k in list(DEFAULTS) + ['modules', 'mem_reserve', 'mem_alias', 'mem_stack', 'app_pool']:
            want, got = g.get(k, DEFAULTS.get(k, '')), G.get(k, (DEFAULTS.get(k, ''),))[0]
            if k.startswith('mem_') or k == 'app_pool': want, got = int(want, 0), int(got, 0)
            if want == got: continue
            if k in ('mem_alias', 'app_pool') and F['sysres']: later.append((k, got, want))
            elif k in NO_SIGNAL and k not in G: unknown.append((k, got, want))
            else: diff.append((k, got, want))
        fmt = lambda v: f'{v:#x}' if isinstance(v, int) else v
        print(f'{g.id} {g.get("name")}: ' + ('ok' if not diff else 'DIFF ' + '; '.join(f'{k} {fmt(got)} (profile {fmt(want)})' for k, got, want in diff))
              + (' | heap check / measured: ' + ', '.join(f'{k} {fmt(got)} (profile {fmt(want)})' for k, got, want in later) if later else '')
              + (' | no signal: ' + ', '.join(f'{k} {fmt(want)}' for k, _, want in unknown) if unknown else ''))
        bad += bool(diff)
    return bad


if __name__ == '__main__':
    a = sys.argv[1:]
    if a[:1] == ['--check']:
        sys.exit(1 if check(a[1] if len(a) > 1 else '/Volumes/T7/nsp') else 0)
    if len(a) != 2: sys.exit(__doc__ or 'usage: profile_guess.py <ExeFS dir> <romfs_manifest.tsv | RomFS dir> | profile_guess.py --check [<NSP root>]')
    import nso as loader   # dm/tools/nso.py (nso here is this file's own reader)
    try: F = facts_of(*a)
    except loader.Error as e: sys.exit(f'[RED] {e}')
    for n, m in F['mods'].items():
        print(f'{n}: {m["kind"]}, build {m["bid"]}, bss {m["bss"] / MiB:.1f} MB{" (far)" if m["far"] else ""}, {len(m["imports"])} imports, {len(m["exports"])} exports')
    print(f'SDK {F["sdk"]}, system resource {F["sysres"] // MiB} MB, GLSLC outputs in main {F["glslc"]}, GLSL sources {F["glsl_src"]}, SPIR-V files {F["romfs"]["mags"]["SPIR-V"]}')
    for k, (v, why) in guess(F).items(): print(f'{k}\t{v}' + (f'\t# {why}' if why else ''))
